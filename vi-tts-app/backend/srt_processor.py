"""
srt_processor.py — Parse file .srt, lọc [ÂM NHẠC], chuẩn bị text cho TTS.

Chiến lược 2 tầng:
  1. Thử load srt_parser.dll / libsrt_parser.so (C++ module — nhanh hơn)
  2. Nếu DLL chưa có hoặc load lỗi → tự động fallback Python thuần
     (interface hoàn toàn giống nhau, không ảnh hưởng code gọi)

Public API (không thay đổi dù dùng C++ hay Python):
  parse_srt(filepath)  → ParseResult
  clean_text(text)     → str
  is_music_marker(text)→ bool
  get_output_path(srt_path, seq) → Path
"""

import re
import ctypes
import logging
import platform
from pathlib import Path
from dataclasses import dataclass
from typing import List, Optional, Tuple

import config

logger = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════════════════════
#  DATA CLASSES  (dùng chung cho cả C++ và Python backend)
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class SrtEntry:
    """Một câu (subtitle block) từ file .srt sau khi đã lọc."""
    srt_index:   int
    seq:         int
    start_ms:    int
    end_ms:      int
    text:        str
    raw_text:    str

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def start_str(self) -> str:
        return _ms_to_timestamp(self.start_ms)

    @property
    def end_str(self) -> str:
        return _ms_to_timestamp(self.end_ms)


@dataclass
class ParseResult:
    """Kết quả parse một file .srt."""
    filepath:      str
    entries:       List[SrtEntry]
    total_blocks:  int
    skipped_music: int
    skipped_empty: int
    encoding:      str
    backend:       str          # "cpp" hoặc "python"

    @property
    def entry_count(self) -> int:
        return len(self.entries)


# ══════════════════════════════════════════════════════════════════════════════
#  C++ CTYPES BINDINGS
# ══════════════════════════════════════════════════════════════════════════════

# Layout khớp CHÍNH XÁC với struct SrtEntry trong srt_parser.h
class _CSrtEntry(ctypes.Structure):
    _fields_ = [
        ("srt_index", ctypes.c_int),
        ("seq",       ctypes.c_int),
        ("start_ms",  ctypes.c_longlong),
        ("end_ms",    ctypes.c_longlong),
        ("text",      ctypes.c_char * 2048),
        ("raw_text",  ctypes.c_char * 2048),
    ]


# Layout khớp với struct ParseStats trong srt_parser.h
class _CParseStats(ctypes.Structure):
    _fields_ = [
        ("total_blocks",  ctypes.c_int),
        ("skipped_music", ctypes.c_int),
        ("skipped_empty", ctypes.c_int),
        ("encoding",      ctypes.c_char * 64),
    ]


def _find_dll_path() -> Optional[Path]:
    """Tìm file .dll / .so của C++ SRT parser."""
    backend_dir = Path(__file__).parent

    if platform.system() == "Windows":
        candidates = [
            backend_dir / "srt_parser.dll",
            backend_dir.parent / "cpp" / "build" / "srt_parser.dll",
            backend_dir.parent / "cpp" / "_cmake_build" / "Release" / "srt_parser.dll",
            backend_dir.parent / "cpp" / "_cmake_build" / "srt_parser.dll",
        ]
    else:
        candidates = [
            backend_dir / "libsrt_parser.so",
            backend_dir / "srt_parser.so",
            backend_dir.parent / "cpp" / "build" / "srt_parser.so",
            backend_dir.parent / "cpp" / "build" / "libsrt_parser.so",
        ]

    for p in candidates:
        if p.exists():
            return p
    return None


def _load_cpp_lib() -> Optional[ctypes.CDLL]:
    """
    Thử load C++ shared library.
    Trả về CDLL object nếu thành công, None nếu thất bại.
    """
    dll_path = _find_dll_path()
    if dll_path is None:
        logger.info(
            "Không tìm thấy C++ srt_parser DLL — dùng Python parser. "
            "(Build DLL: cd cpp && build.bat, sau đó copy build/srt_parser.dll vào backend/)"
        )
        return None

    try:
        lib = ctypes.CDLL(str(dll_path))

        # Khai báo signature cho srt_parse
        lib.srt_parse.restype  = ctypes.c_int
        lib.srt_parse.argtypes = [
            ctypes.c_char_p,                     # filepath
            ctypes.POINTER(_CSrtEntry),           # entries
            ctypes.c_int,                         # max_entries
            ctypes.POINTER(_CParseStats),         # stats (nullable)
        ]

        # Khai báo srt_is_music_marker
        lib.srt_is_music_marker.restype  = ctypes.c_int
        lib.srt_is_music_marker.argtypes = [ctypes.c_char_p]

        # Khai báo srt_last_error
        lib.srt_last_error.restype  = ctypes.c_char_p
        lib.srt_last_error.argtypes = []

        logger.info(f"✓ C++ SRT Parser loaded: {dll_path}")
        return lib

    except Exception as e:
        logger.warning(f"Load C++ DLL thất bại ({dll_path}): {e} — fallback Python")
        return None


# Thử load DLL một lần khi module được import
_cpp_lib: Optional[ctypes.CDLL] = _load_cpp_lib()
_BACKEND = "cpp" if _cpp_lib is not None else "python"
logger.info(f"SRT Parser backend: {_BACKEND.upper()}")


# ══════════════════════════════════════════════════════════════════════════════
#  PUBLIC API — gọi C++ nếu có DLL, ngược lại dùng Python
# ══════════════════════════════════════════════════════════════════════════════

MAX_ENTRIES = 50_000   # giới hạn an toàn cho mảng C++


def parse_srt(filepath: str) -> ParseResult:
    """
    Parse toàn bộ file .srt.

    Tự động chọn backend C++ hoặc Python dựa trên DLL có sẵn không.
    Interface giống nhau hoàn toàn.

    Args:
        filepath: Đường dẫn đến file .srt.

    Returns:
        ParseResult với danh sách SrtEntry đã lọc.
    """
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy file: {filepath}")

    if _cpp_lib is not None:
        result = _parse_srt_cpp(str(path))
    else:
        result = _parse_srt_python(str(path))
    return _filter_entries_without_letters(result)


def clean_text(text: str) -> str:
    """Làm sạch text: bỏ HTML tags, format tags, chuẩn hoá khoảng trắng."""
    if _cpp_lib is not None:
        # Dùng C++ để làm sạch — gián tiếp qua parse (đơn giản hơn)
        pass
    # Python implementation dùng trực tiếp
    return _clean_text_python(text)


def is_music_marker(text: str) -> bool:
    """
    Kiểm tra text có phải marker âm nhạc không.
    Dùng C++ lib nếu có, ngược lại dùng Python.
    """
    if _cpp_lib is not None:
        return bool(_cpp_lib.srt_is_music_marker(text.encode("utf-8")))
    return _is_music_marker_python(text)


def get_output_path(srt_path: str, seq: int) -> Path:
    """
    Tạo đường dẫn file WAV output.

    Ví dụ:
        /movies/PhimA/PhimA.srt + seq=42  →  /movies/PhimA/PhimA_042.wav
    """
    srt = Path(srt_path)
    return srt.parent / config.OUTPUT_SUBDIR / f"{srt.stem}_{seq:03d}.wav"


# ══════════════════════════════════════════════════════════════════════════════
#  C++ BACKEND IMPLEMENTATION
# ══════════════════════════════════════════════════════════════════════════════

def _parse_srt_cpp(filepath: str) -> ParseResult:
    """Gọi C++ library để parse file .srt."""

    # Cấp phát mảng SrtEntry
    entries_array = (_CSrtEntry * MAX_ENTRIES)()
    stats         = _CParseStats()

    count = _cpp_lib.srt_parse(
        filepath.encode("utf-8"),
        entries_array,
        MAX_ENTRIES,
        ctypes.byref(stats),
    )

    if count < 0:
        err_bytes = _cpp_lib.srt_last_error()
        err_msg   = err_bytes.decode("utf-8", errors="replace") if err_bytes else "Unknown C++ error"
        raise RuntimeError(f"C++ srt_parse lỗi: {err_msg}")

    # Chuyển từ C struct sang Python dataclass
    py_entries: List[SrtEntry] = []
    for i in range(count):
        ce = entries_array[i]
        py_entries.append(SrtEntry(
            srt_index = ce.srt_index,
            seq       = ce.seq,
            start_ms  = ce.start_ms,
            end_ms    = ce.end_ms,
            text      = ce.text.decode("utf-8", errors="replace"),
            raw_text  = ce.raw_text.decode("utf-8", errors="replace"),
        ))

    encoding = stats.encoding.decode("utf-8", errors="replace")

    result = ParseResult(
        filepath      = filepath,
        entries       = py_entries,
        total_blocks  = stats.total_blocks,
        skipped_music = stats.skipped_music,
        skipped_empty = stats.skipped_empty,
        encoding      = encoding,
        backend       = "cpp",
    )

    logger.info(
        f"[C++][{Path(filepath).name}] {result.entry_count} câu, "
        f"skip {stats.skipped_music} nhạc, {stats.skipped_empty} trống | {encoding}"
    )
    return result


# ══════════════════════════════════════════════════════════════════════════════
#  PYTHON FALLBACK IMPLEMENTATION
# ══════════════════════════════════════════════════════════════════════════════

_SKIP_PATTERNS: List[re.Pattern] = [
    re.compile(r'^\[ÂM\s+NHẠC\]$',    re.IGNORECASE),
    re.compile(r'^\[NHẠC\]$',          re.IGNORECASE),
    re.compile(r'^\[MUSIC\]$',         re.IGNORECASE),
    re.compile(r'^\[.*NHẠC.*\]$',      re.IGNORECASE),
    re.compile(r'^♪.*♪$'),
    re.compile(r'^\[♪.*\]$'),
    re.compile(r'^\(ÂM\s+NHẠC\)$',    re.IGNORECASE),
    re.compile(r'^\[TIẾNG\s+NHẠC\]$', re.IGNORECASE),
    re.compile(r'^\[.*\]$'),
]

_HTML_TAG_RE   = re.compile(r'<[^>]+>')
_FORMAT_TAG_RE = re.compile(r'\{[^}]+\}')
_MULTI_SPACE   = re.compile(r'\s{2,}')
_LEADING_DIALOGUE_MARKER_RE = re.compile(r'^\s*(?:>>\s*)+')


def _clean_text_python(text: str) -> str:
    text = _HTML_TAG_RE.sub('', text)
    text = _FORMAT_TAG_RE.sub('', text)
    text = _LEADING_DIALOGUE_MARKER_RE.sub('', text)
    text = _MULTI_SPACE.sub(' ', text)
    return text.strip()


def _is_music_marker_python(text: str) -> bool:
    stripped = text.strip()
    for pattern in _SKIP_PATTERNS:
        if pattern.match(stripped):
            return True
    return False


def _contains_letter(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


def _filter_entries_without_letters(result: ParseResult) -> ParseResult:
    entries: List[SrtEntry] = []
    skipped_no_letters = 0

    for entry in result.entries:
        if not _contains_letter(entry.text):
            skipped_no_letters += 1
            continue
        entries.append(SrtEntry(
            srt_index=entry.srt_index,
            seq=len(entries) + 1,
            start_ms=entry.start_ms,
            end_ms=entry.end_ms,
            text=entry.text,
            raw_text=entry.raw_text,
        ))

    if skipped_no_letters == 0:
        return result

    logger.info(
        "[%s] skip %s cau khong co chu cai",
        Path(result.filepath).name,
        skipped_no_letters,
    )
    return ParseResult(
        filepath=result.filepath,
        entries=entries,
        total_blocks=result.total_blocks,
        skipped_music=result.skipped_music,
        skipped_empty=result.skipped_empty + skipped_no_letters,
        encoding=result.encoding,
        backend=result.backend,
    )


def _read_srt_file(path: Path) -> Tuple[str, str]:
    for encoding in ('utf-8-sig', 'utf-8', 'utf-16', 'latin-1', 'cp1258'):
        try:
            return path.read_text(encoding=encoding), encoding
        except (UnicodeDecodeError, LookupError):
            continue
    content = path.read_bytes().decode('utf-8', errors='replace')
    return content, 'utf-8 (replace)'


def _timestamp_to_ms(ts: str) -> int:
    ts = ts.strip().replace('.', ',')
    main, ms_str = (ts.split(',', 1) + ['0'])[:2]
    ms = int(ms_str)
    parts = main.split(':')
    h = int(parts[0]) if len(parts) >= 1 else 0
    m = int(parts[1]) if len(parts) >= 2 else 0
    s = int(parts[2]) if len(parts) >= 3 else 0
    return h * 3_600_000 + m * 60_000 + s * 1_000 + ms


def _parse_block_python(block_str: str):
    lines = [ln.strip() for ln in block_str.strip().split('\n') if ln.strip()]
    if len(lines) < 3:
        return None
    try:
        srt_index = int(lines[0])
    except ValueError:
        return None
    ts_match = re.match(
        r'(\d{1,2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{3})',
        lines[1]
    )
    if not ts_match:
        return None
    raw_text = ' '.join(lines[2:])
    return (
        srt_index,
        _timestamp_to_ms(ts_match.group(1)),
        _timestamp_to_ms(ts_match.group(2)),
        raw_text,
    )


def _parse_srt_python(filepath: str) -> ParseResult:
    path = Path(filepath)
    content, encoding = _read_srt_file(path)
    content = content.replace('\r\n', '\n').replace('\r', '\n')
    raw_blocks = re.split(r'\n{2,}', content.strip())

    entries: List[SrtEntry] = []
    skipped_music = 0
    skipped_empty = 0
    seq = 0

    for block_str in raw_blocks:
        block_result = _parse_block_python(block_str)
        if block_result is None:
            skipped_empty += 1
            continue
        srt_index, start_ms, end_ms, raw_text = block_result
        cleaned = _clean_text_python(raw_text)
        if not cleaned:
            skipped_empty += 1
            continue
        if _is_music_marker_python(cleaned):
            skipped_music += 1
            continue
        seq += 1
        entries.append(SrtEntry(
            srt_index=srt_index, seq=seq,
            start_ms=start_ms, end_ms=end_ms,
            text=cleaned, raw_text=raw_text,
        ))

    result = ParseResult(
        filepath=filepath, entries=entries,
        total_blocks=len(raw_blocks),
        skipped_music=skipped_music, skipped_empty=skipped_empty,
        encoding=encoding, backend="python",
    )
    logger.info(
        f"[PY][{path.name}] {result.entry_count} câu, "
        f"skip {skipped_music} nhạc, {skipped_empty} trống | {encoding}"
    )
    return result


# ══════════════════════════════════════════════════════════════════════════════
#  UTILITIES
# ══════════════════════════════════════════════════════════════════════════════

def _ms_to_timestamp(ms: int) -> str:
    h  = ms // 3_600_000; ms %= 3_600_000
    m  = ms // 60_000;    ms %= 60_000
    s  = ms // 1_000;     ms %= 1_000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def reload_cpp_lib() -> bool:
    """
    Thử load lại C++ DLL (dùng sau khi build xong DLL lần đầu).
    Trả về True nếu load thành công.
    """
    global _cpp_lib, _BACKEND
    _cpp_lib = _load_cpp_lib()
    _BACKEND = "cpp" if _cpp_lib is not None else "python"
    logger.info(f"Reload SRT Parser backend: {_BACKEND.upper()}")
    return _cpp_lib is not None
