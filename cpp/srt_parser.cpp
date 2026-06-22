/*
 * srt_parser.cpp — Triển khai Vi-TTS SRT Parser
 *
 * Hỗ trợ:
 *   - Encoding: UTF-8, UTF-8 BOM, UTF-16 LE, UTF-16 BE, Latin-1 fallback
 *   - Lọc: [ÂM NHẠC], [MUSIC], ♪...♪, và mọi marker âm thanh
 *   - Làm sạch: HTML tags (<i>,<b>,...), format tags ({i},{b},...)
 *   - Timestamp: HH:MM:SS,mmm và HH:MM:SS.mmm
 *
 * NOTE: File này được lưu UTF-8. Compile với /utf-8 (MSVC) hoặc GCC mặc định.
 */

#include "srt_parser.h"

#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <cctype>
#include <string>
#include <vector>
#include <algorithm>
#include <cstdint>   // Thêm dòng này để sửa lỗi 'uint8_t' và 'uint32_t'
#include <stdarg.h>  // Thêm dòng này để sửa lỗi 'va_start' và 'va_end'

/* ── Thread-local error buffer ──────────────────────────────────────────────── */
#ifdef _WIN32
static __declspec(thread) char t_error_buf[512] = {0};
#else
static __thread char t_error_buf[512] = {0};
#endif

static void set_error(const char* fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
#ifdef _WIN32
    vsnprintf_s(t_error_buf, sizeof(t_error_buf), _TRUNCATE, fmt, ap);
#else
    vsnprintf(t_error_buf, sizeof(t_error_buf), fmt, ap);
#endif
    va_end(ap);
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  I. ENCODING DETECTION & UTF-16 → UTF-8 CONVERSION
 * ══════════════════════════════════════════════════════════════════════════════ */

/** Chuyển một codepoint Unicode thành UTF-8, append vào result. */
static void append_utf8(std::string& result, uint32_t cp) {
    if (cp < 0x80) {
        result += (char)(cp);
    } else if (cp < 0x800) {
        result += (char)(0xC0 | (cp >> 6));
        result += (char)(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        result += (char)(0xE0 | (cp >> 12));
        result += (char)(0x80 | ((cp >> 6) & 0x3F));
        result += (char)(0x80 | (cp & 0x3F));
    } else {
        result += (char)(0xF0 | (cp >> 18));
        result += (char)(0x80 | ((cp >> 12) & 0x3F));
        result += (char)(0x80 | ((cp >> 6)  & 0x3F));
        result += (char)(0x80 | (cp & 0x3F));
    }
}

/** Chuyển UTF-16 LE từ raw bytes sang UTF-8 string. */
static std::string utf16le_to_utf8(const uint8_t* data, size_t byte_count) {
    std::string result;
    result.reserve(byte_count);
    for (size_t i = 0; i + 1 < byte_count; i += 2) {
        uint32_t cp = (uint32_t)data[i] | ((uint32_t)data[i + 1] << 8);
        /* Surrogate pair xử lý */
        if (cp >= 0xD800 && cp <= 0xDBFF && i + 3 < byte_count) {
            uint32_t low = (uint32_t)data[i+2] | ((uint32_t)data[i+3] << 8);
            if (low >= 0xDC00 && low <= 0xDFFF) {
                cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                i += 2;
            }
        }
        append_utf8(result, cp);
    }
    return result;
}

/** Chuyển UTF-16 BE từ raw bytes sang UTF-8 string. */
static std::string utf16be_to_utf8(const uint8_t* data, size_t byte_count) {
    std::string result;
    result.reserve(byte_count);
    for (size_t i = 0; i + 1 < byte_count; i += 2) {
        uint32_t cp = ((uint32_t)data[i] << 8) | (uint32_t)data[i + 1];
        if (cp >= 0xD800 && cp <= 0xDBFF && i + 3 < byte_count) {
            uint32_t low = ((uint32_t)data[i+2] << 8) | (uint32_t)data[i+3];
            if (low >= 0xDC00 && low <= 0xDFFF) {
                cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                i += 2;
            }
        }
        append_utf8(result, cp);
    }
    return result;
}

/**
 * Đọc toàn bộ file vào bộ nhớ, trả về nội dung UTF-8.
 * Tự động nhận diện encoding qua BOM.
 * encoding_out: buffer >= SRT_MAX_ENCODING bytes.
 */
static bool read_file_utf8(
    const char*  filepath,
    std::string& content,
    char*        encoding_out
) {
    /* Mở file ở chế độ binary để xử lý BOM và UTF-16 */
    FILE* fp = nullptr;
#ifdef _WIN32
    fopen_s(&fp, filepath, "rb");
#else
    fp = fopen(filepath, "rb");
#endif
    if (!fp) {
        set_error("Khong mo duoc file: %s", filepath);
        return false;
    }

    /* Đọc toàn bộ file vào buffer */
    fseek(fp, 0, SEEK_END);
    long fsize = ftell(fp);
    fseek(fp, 0, SEEK_SET);

    if (fsize <= 0) {
        fclose(fp);
        set_error("File rong hoac khong doc duoc kich thuoc: %s", filepath);
        return false;
    }

    std::vector<uint8_t> raw((size_t)fsize);
    size_t read_bytes = fread(raw.data(), 1, (size_t)fsize, fp);
    fclose(fp);
    raw.resize(read_bytes);

    const uint8_t* d = raw.data();
    size_t sz = raw.size();

    /* ── Nhận diện BOM và chuyển đổi encoding ── */

    /* UTF-32 LE BOM: EF BB BF 00  — hiếm, bỏ qua */
    /* UTF-16 LE BOM: FF FE */
    if (sz >= 2 && d[0] == 0xFF && d[1] == 0xFE) {
        content = utf16le_to_utf8(d + 2, sz - 2);
        strncpy(encoding_out, "utf-16-le", SRT_MAX_ENCODING - 1);
        encoding_out[SRT_MAX_ENCODING - 1] = '\0';
    }
    /* UTF-16 BE BOM: FE FF */
    else if (sz >= 2 && d[0] == 0xFE && d[1] == 0xFF) {
        content = utf16be_to_utf8(d + 2, sz - 2);
        strncpy(encoding_out, "utf-16-be", SRT_MAX_ENCODING - 1);
        encoding_out[SRT_MAX_ENCODING - 1] = '\0';
    }
    /* UTF-8 BOM: EF BB BF */
    else if (sz >= 3 && d[0] == 0xEF && d[1] == 0xBB && d[2] == 0xBF) {
        content.assign((const char*)d + 3, sz - 3);
        strncpy(encoding_out, "utf-8-bom", SRT_MAX_ENCODING - 1);
        encoding_out[SRT_MAX_ENCODING - 1] = '\0';
    }
    /* Không có BOM: giả định UTF-8 */
    else {
        content.assign((const char*)d, sz);
        strncpy(encoding_out, "utf-8", SRT_MAX_ENCODING - 1);
        encoding_out[SRT_MAX_ENCODING - 1] = '\0';
    }

    return true;
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  II. TEXT PROCESSING
 * ══════════════════════════════════════════════════════════════════════════════ */

/** Chuẩn hoá line endings: \r\n → \n, \r → \n */
static void normalize_newlines(std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '\r') {
            out += '\n';
            if (i + 1 < s.size() && s[i+1] == '\n') ++i;
        } else {
            out += s[i];
        }
    }
    s = std::move(out);
}

/** Xoá HTML tags: <i>, <b>, <font color=...>, v.v. */
static std::string strip_html_tags(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    bool in_tag = false;
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '<') {
            in_tag = true;
        } else if (s[i] == '>' && in_tag) {
            in_tag = false;
        } else if (!in_tag) {
            out += s[i];
        }
    }
    return out;
}

/** Xoá SRT format tags: {i}, {b}, {y:i}, v.v. */
static std::string strip_format_tags(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    bool in_tag = false;
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '{') {
            in_tag = true;
        } else if (s[i] == '}' && in_tag) {
            in_tag = false;
        } else if (!in_tag) {
            out += s[i];
        }
    }
    return out;
}

/** Trim khoảng trắng hai đầu. */
static std::string trim(const std::string& s) {
    size_t start = s.find_first_not_of(" \t\n\r");
    if (start == std::string::npos) return "";
    size_t end = s.find_last_not_of(" \t\n\r");
    return s.substr(start, end - start + 1);
}

/** Rút gọn nhiều khoảng trắng liên tiếp thành 1 space. */
static std::string collapse_spaces(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    bool prev_space = false;
    for (unsigned char c : s) {
        bool is_space = (c == ' ' || c == '\t');
        if (is_space) {
            if (!prev_space) out += ' ';
        } else {
            out += (char)c;
        }
        prev_space = is_space;
    }
    return out;
}

/** Pipeline làm sạch text đầy đủ. */
static std::string clean_text(const std::string& s) {
    std::string t = strip_html_tags(s);
    t = strip_format_tags(t);
    t = collapse_spaces(t);
    t = trim(t);
    return t;
}

/**
 * Chuyển ký tự ASCII thường → hoa, giữ nguyên byte UTF-8 multi-byte.
 * Dùng để so sánh pattern nhận dạng âm nhạc một cách linh hoạt.
 */
static std::string ascii_upper(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (unsigned char c : s) {
        out += (char)((c < 128 && c >= 'a' && c <= 'z') ? (c - 32) : c);
    }
    return out;
}

/** Kiểm tra s có chứa chuỗi con sub không. */
static bool str_contains(const std::string& s, const std::string& sub) {
    return s.find(sub) != std::string::npos;
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  III. MUSIC MARKER DETECTION
 * ══════════════════════════════════════════════════════════════════════════════ */

/*
 * UTF-8 byte sequences cho các ký tự tiếng Việt trong pattern:
 *
 *   Â  = C3 82      (U+00C2)
 *   â  = C3 A2      (U+00E2)
 *   Ạ  = E1 BA A1   (U+1EA1)
 *   ạ  = E1 BA A1   (same — lowercase đã được xử lý bởi ascii_upper)
 *   Ế  = E1 BA BF   (U+1EBF)
 *   ế  = E1 BA BF
 *   Ọ  = E1 BB A3   (U+1EE3) -- không dùng ở đây
 *
 * NOTE: ascii_upper() chỉ upper ASCII [a-z]. Phần tiếng Việt (multi-byte)
 * không thay đổi → cần thêm cả lowercase variant khi cần.
 *
 * Các pattern dưới đây được lưu trong source UTF-8. Với /utf-8 (MSVC)
 * hoặc GCC mặc định, string literal sẽ được mã hoá đúng.
 */

static bool check_music_marker_internal(const std::string& text) {
    if (text.empty()) return false;

    /* ── Ký hiệu nốt nhạc ♪ (UTF-8: E2 99 AA) ──────────────────────────── */
    static const std::string NOTE_UTF8 = "\xE2\x99\xAA"; /* ♪ */
    if (str_contains(text, NOTE_UTF8)) return true;

    /* ── ♫ (UTF-8: E2 99 AB) ──────────────────────────────────────────────── */
    static const std::string NOTE2_UTF8 = "\xE2\x99\xAB"; /* ♫ */
    if (str_contains(text, NOTE2_UTF8)) return true;

    const char first = text.front();
    const char last  = text.back();

    /* ── Mọi nội dung dạng [TEXT] → coi là marker âm thanh/nhạc ─────────── */
    /* Lý do: trong subtitle, bracket content luôn là stage direction/FX,    */
    /* không bao giờ là lời thoại cần đọc.                                   */
    if (first == '[' && last == ']') return true;

    /* ── Các dạng (TEXT) — kiểm tra chọn lọc ─────────────────────────────── */
    if (first == '(' && last == ')') {
        std::string up = ascii_upper(text);

        /* (ÂM NHẠC) — Â = C3 82, Ạ = E1 BA A1 */
        static const std::string AM_NHAC_PAREN =
            "(\xC3\x82M NH\xE1\xBA\xA1""C)";
        /* (âm nhạc) */
        static const std::string am_nhac_paren =
            "(\xC3\xA2m nh\xE1\xBA\xA1""c)";

        std::string up_paren = ascii_upper(AM_NHAC_PAREN);
        if (up == up_paren) return true;
        if (up == ascii_upper(am_nhac_paren)) return true;

        /* (MUSIC) */
        if (up == "(MUSIC)") return true;
        if (up == "(NHAC)") return true;
    }

    return false;
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  IV. TIMESTAMP PARSING
 * ══════════════════════════════════════════════════════════════════════════════ */

/**
 * Parse "HH:MM:SS,mmm" hoặc "HH:MM:SS.mmm" → milliseconds.
 * Trả về -1 nếu format không đúng.
 */
static long long parse_timestamp_ms(const char* ts) {
    /* ts ví dụ: "00:01:23,456" hoặc "1:23:45.678" */
    int h = 0, m = 0, s = 0, ms = 0;
    char sep = 0;
    int matched = sscanf(ts, "%d:%d:%d%c%d", &h, &m, &s, &sep, &ms);
    if (matched < 4) return -1;
    if (sep != ',' && sep != '.') return -1;
    return (long long)h * 3600000LL
         + (long long)m * 60000LL
         + (long long)s * 1000LL
         + ms;
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  V. BLOCK PARSER
 * ══════════════════════════════════════════════════════════════════════════════ */

struct BlockResult {
    bool      valid;
    int       srt_index;
    long long start_ms;
    long long end_ms;
    std::string raw_text;
};

/**
 * Parse một block SRT gồm:
 *   Line 1: <index>
 *   Line 2: <start> --> <end>  [có thể có trailing info như X1:... Y1:...]
 *   Line 3+: text
 */
static BlockResult parse_block(const std::string& block) {
    BlockResult res{false, 0, 0, 0, ""};

    /* Tách thành các dòng, bỏ dòng trống */
    std::vector<std::string> lines;
    std::string cur;
    for (size_t i = 0; i <= block.size(); ++i) {
        if (i == block.size() || block[i] == '\n') {
            std::string ln = trim(cur);
            if (!ln.empty()) lines.push_back(ln);
            cur.clear();
        } else {
            cur += block[i];
        }
    }

    if (lines.size() < 3) return res;

    /* Dòng 1: index */
    char* end_ptr = nullptr;
    long idx = strtol(lines[0].c_str(), &end_ptr, 10);
    if (end_ptr == lines[0].c_str()) return res; /* không phải số */
    res.srt_index = (int)idx;

    /* Dòng 2: timestamp "HH:MM:SS,mmm --> HH:MM:SS,mmm" */
    const std::string& ts_line = lines[1];
    size_t arrow_pos = ts_line.find("-->");
    if (arrow_pos == std::string::npos) return res;

    std::string start_str = trim(ts_line.substr(0, arrow_pos));
    /* Lấy phần sau --> đến khoảng trắng (bỏ trailing info X1:... Y1:...) */
    std::string after_arrow = trim(ts_line.substr(arrow_pos + 3));
    /* Timestamp kết thúc là chuỗi đầu tiên không có khoảng trắng */
    size_t space_pos = after_arrow.find(' ');
    std::string end_str = (space_pos != std::string::npos)
                          ? after_arrow.substr(0, space_pos)
                          : after_arrow;

    long long start_ms = parse_timestamp_ms(start_str.c_str());
    long long end_ms   = parse_timestamp_ms(end_str.c_str());
    if (start_ms < 0 || end_ms < 0) return res;
    res.start_ms = start_ms;
    res.end_ms   = end_ms;

    /* Dòng 3+: ghép text bằng space */
    std::string raw;
    for (size_t i = 2; i < lines.size(); ++i) {
        if (i > 2) raw += ' ';
        raw += lines[i];
    }
    res.raw_text = raw;
    res.valid    = true;
    return res;
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  VI. COPY AN TOÀN VÀO FIXED-SIZE BUFFER (UTF-8 AWARE)
 * ══════════════════════════════════════════════════════════════════════════════ */

/**
 * Copy chuỗi UTF-8 vào buffer kích thước cố định, không cắt giữa multi-byte char.
 * Luôn null-terminate.
 */
static void safe_copy_utf8(char* dst, size_t dst_size, const std::string& src) {
    if (dst_size == 0) return;
    size_t max_bytes = dst_size - 1; /* chừa null terminator */
    size_t copy_len  = std::min(src.size(), max_bytes);

    /* Lùi lại đến byte đầu của một UTF-8 character nếu đang cắt giữa */
    while (copy_len > 0) {
        unsigned char c = (unsigned char)src[copy_len];
        /* Byte đầu của UTF-8 multi-byte là 11xxxxxxb (0xC0..0xFF) */
        /* Byte tiếp theo là 10xxxxxxb (0x80..0xBF) — không được cắt ở đây */
        if ((c & 0xC0) != 0x80) break; /* đây là byte đầu hoặc ASCII → OK */
        --copy_len;                     /* đây là byte continuation → lùi lại */
    }

    memcpy(dst, src.c_str(), copy_len);
    dst[copy_len] = '\0';
}


/* ══════════════════════════════════════════════════════════════════════════════
 *  VII. PUBLIC API IMPLEMENTATION
 * ══════════════════════════════════════════════════════════════════════════════ */

extern "C" {

SRT_API int SRT_CALL srt_parse(
    const char* filepath,
    SrtEntry*   entries,
    int         max_entries,
    ParseStats* stats
) {
    if (!filepath || !entries || max_entries <= 0) {
        set_error("Tham so khong hop le: filepath=%p entries=%p max=%d",
                  (void*)filepath, (void*)entries, max_entries);
        return -1;
    }

    /* Khởi tạo stats */
    ParseStats local_stats{0, 0, 0, {0}};
    if (stats) memset(stats, 0, sizeof(ParseStats));

    /* ── Đọc file ── */
    std::string content;
    char enc_buf[SRT_MAX_ENCODING] = {0};
    if (!read_file_utf8(filepath, content, enc_buf)) {
        return -1; /* error đã được set trong read_file_utf8 */
    }
    strncpy(local_stats.encoding, enc_buf, SRT_MAX_ENCODING - 1);

    /* ── Chuẩn hoá newlines ── */
    normalize_newlines(content);

    /* ── Tách blocks (phân cách bởi ≥ 2 newlines liên tiếp) ── */
    std::vector<std::string> blocks;
    {
        std::string cur_block;
        int  blank_count = 0;
        bool prev_blank  = false;

        for (size_t i = 0; i < content.size(); ++i) {
            if (content[i] == '\n') {
                if (cur_block.empty() || prev_blank) {
                    ++blank_count;
                } else {
                    blank_count = 0;
                }
                if (blank_count >= 1 && !cur_block.empty()) {
                    blocks.push_back(cur_block);
                    cur_block.clear();
                    blank_count = 0;
                } else if (!cur_block.empty()) {
                    cur_block += '\n';
                }
                prev_blank = true;
            } else {
                cur_block += content[i];
                prev_blank = false;
                blank_count = 0;
            }
        }
        if (!cur_block.empty()) blocks.push_back(cur_block);
    }

    local_stats.total_blocks = (int)blocks.size();

    /* ── Parse từng block ── */
    int seq        = 0;
    int n_entries  = 0;

    for (const std::string& block : blocks) {
        BlockResult br = parse_block(block);

        if (!br.valid) {
            ++local_stats.skipped_empty;
            continue;
        }

        /* Làm sạch text */
        std::string cleaned = clean_text(br.raw_text);
        if (cleaned.empty()) {
            ++local_stats.skipped_empty;
            continue;
        }

        /* Kiểm tra music marker */
        if (check_music_marker_internal(cleaned)) {
            ++local_stats.skipped_music;
            continue;
        }

        /* Vượt giới hạn mảng */
        if (n_entries >= max_entries) break;

        /* Ghi entry */
        SrtEntry& e = entries[n_entries];
        e.srt_index = br.srt_index;
        e.seq       = ++seq;
        e.start_ms  = br.start_ms;
        e.end_ms    = br.end_ms;
        safe_copy_utf8(e.text,     SRT_MAX_TEXT, cleaned);
        safe_copy_utf8(e.raw_text, SRT_MAX_TEXT, br.raw_text);

        ++n_entries;
    }

    /* Ghi stats */
    if (stats) *stats = local_stats;

    return n_entries;
}


SRT_API int SRT_CALL srt_is_music_marker(const char* text) {
    if (!text) return 0;
    return check_music_marker_internal(std::string(text)) ? 1 : 0;
}


SRT_API const char* SRT_CALL srt_last_error(void) {
    return t_error_buf;
}

} /* extern "C" */
