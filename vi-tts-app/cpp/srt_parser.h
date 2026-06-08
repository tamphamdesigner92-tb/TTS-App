/*
 * srt_parser.h — Public API cho Vi-TTS SRT Parser
 *
 * Compile thành shared library (.dll / .so) và gọi từ Python qua ctypes.
 * Xử lý UTF-8, UTF-8 BOM, UTF-16 LE/BE — hỗ trợ đầy đủ tiếng Việt.
 */

#pragma once

#include <stddef.h>

/* ── Export macro ──────────────────────────────────────────────────────────── */
#ifdef _WIN32
#   define SRT_API  __declspec(dllexport)
#   define SRT_CALL __cdecl
#else
#   define SRT_API  __attribute__((visibility("default")))
#   define SRT_CALL
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* ── Constants ──────────────────────────────────────────────────────────────── */
#define SRT_MAX_TEXT      2048   /* bytes UTF-8 cho một câu subtitle           */
#define SRT_MAX_ENCODING    64   /* bytes cho tên encoding                     */

/* ── Structs ────────────────────────────────────────────────────────────────── */

/**
 * Một entry subtitle đã được parse và lọc.
 * Layout phải khớp CHÍNH XÁC với ctypes.Structure trong srt_processor.py.
 *
 *   offset  0: srt_index  (int,       4 bytes)
 *   offset  4: seq        (int,       4 bytes)
 *   offset  8: start_ms   (long long, 8 bytes)
 *   offset 16: end_ms     (long long, 8 bytes)
 *   offset 24: text       (char[2048])
 *   offset 2072: raw_text (char[2048])
 *   total: 4120 bytes
 */
typedef struct {
    int       srt_index;              /* index gốc trong file .srt (1-based)   */
    int       seq;                    /* thứ tự sau lọc, bắt đầu từ 1          */
    long long start_ms;               /* timestamp bắt đầu (milliseconds)      */
    long long end_ms;                 /* timestamp kết thúc (milliseconds)      */
    char      text    [SRT_MAX_TEXT]; /* text đã làm sạch (UTF-8) → đưa vào TTS*/
    char      raw_text[SRT_MAX_TEXT]; /* text gốc trước khi làm sạch           */
} SrtEntry;

/**
 * Thống kê sau một lần parse.
 *
 *   offset  0: total_blocks  (int,       4 bytes)
 *   offset  4: skipped_music (int,       4 bytes)
 *   offset  8: skipped_empty (int,       4 bytes)
 *   offset 12: encoding      (char[64])
 *   total: 76 bytes
 */
typedef struct {
    int  total_blocks;                /* tổng số block tìm thấy trong file     */
    int  skipped_music;               /* số block bị skip do [ÂM NHẠC], ...    */
    int  skipped_empty;               /* số block bị skip do trống/parse lỗi  */
    char encoding[SRT_MAX_ENCODING];  /* encoding đã dùng để đọc file          */
} ParseStats;

/* ── Public API ──────────────────────────────────────────────────────────────── */

/**
 * Parse một file .srt.
 *
 * @param filepath     Đường dẫn file .srt (UTF-8 encoded path).
 * @param entries      Mảng SrtEntry do caller cấp phát.
 * @param max_entries  Số phần tử tối đa mảng entries có thể chứa.
 * @param stats        Con trỏ ParseStats để ghi thống kê (có thể NULL).
 * @return             Số entry hợp lệ đã ghi (>= 0), hoặc -1 nếu lỗi.
 *                     Khi trả về -1, gọi srt_last_error() để lấy thông báo lỗi.
 */
SRT_API int SRT_CALL srt_parse(
    const char* filepath,
    SrtEntry*   entries,
    int         max_entries,
    ParseStats* stats
);

/**
 * Kiểm tra một chuỗi UTF-8 có phải marker âm nhạc/hiệu ứng âm thanh không.
 *
 * @param text  Chuỗi UTF-8 kết thúc bằng null.
 * @return      1 nếu nên bỏ qua, 0 nếu là text bình thường.
 */
SRT_API int SRT_CALL srt_is_music_marker(const char* text);

/**
 * Lấy thông báo lỗi gần nhất (thread-local).
 *
 * @return  Chuỗi UTF-8 kết thúc bằng null mô tả lỗi cuối cùng.
 */
SRT_API const char* SRT_CALL srt_last_error(void);

#ifdef __cplusplus
}
#endif
