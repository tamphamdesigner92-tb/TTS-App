"""
file_scanner.py — Quét đệ quy thư mục, tìm tất cả file .srt
"""

import os
import logging
import re
from pathlib import Path
from typing import List, Dict

import config

logger = logging.getLogger(__name__)


def scan_for_srt_files(root_path: str) -> List[Dict]:
    """
    Quét đệ quy một thư mục và trả về danh sách metadata
    của tất cả file .srt tìm được.

    Args:
        root_path: Đường dẫn thư mục gốc cần quét.

    Returns:
        Danh sách dict, mỗi dict chứa thông tin một file .srt.

    Raises:
        FileNotFoundError: Nếu đường dẫn không tồn tại.
        NotADirectoryError: Nếu đường dẫn không phải thư mục.
    """
    root = Path(root_path).resolve()

    if not root.exists():
        raise FileNotFoundError(f"Thư mục không tồn tại: {root_path}")
    if not root.is_dir():
        raise NotADirectoryError(f"Không phải thư mục: {root_path}")

    results: List[Dict] = []

    # rglob("*.srt") đệ quy xuống tất cả thư mục con
    for srt_file in sorted(root.rglob("*.srt")):
        try:
            stat = srt_file.stat()
            results.append(_build_file_info(srt_file, root, stat))
        except OSError as e:
            logger.warning(f"Không thể đọc thông tin file {srt_file}: {e}")

    logger.info(f"Quét xong: tìm thấy {len(results)} file .srt trong '{root}'")
    return results


def _build_file_info(srt_file: Path, root: Path, stat: os.stat_result) -> Dict:
    """Tạo dict metadata cho một file .srt."""
    try:
        rel_path = srt_file.relative_to(root)
    except ValueError:
        rel_path = srt_file

    # Xác định các file output WAV đã tồn tại (từ lần chạy trước)
    existing_wavs = _count_existing_wavs(srt_file)
    full_audio_path = _full_audio_path(srt_file)
    completed = full_audio_path.exists() and full_audio_path.stat().st_size > 0

    return {
        "path":          str(srt_file),
        "name":          srt_file.name,
        "stem":          srt_file.stem,          # tên không có .srt
        "parent":        str(srt_file.parent),
        "relative_path": str(rel_path),
        "size_bytes":    stat.st_size,
        "existing_wavs": existing_wavs,           # số WAV đã được tạo trước
        "completed":     completed,
        "full_audio_path": str(full_audio_path) if completed else "",
    }


def _count_existing_wavs(srt_file: Path) -> int:
    """Đếm số file WAV đã được tạo ra từ file .srt này."""
    stem = srt_file.stem
    parent = srt_file.parent / config.OUTPUT_SUBDIR
    if not parent.exists():
        return 0
    # Tìm file theo pattern: <stem>_001.wav, <stem>_002.wav, ...
    pattern = re.compile(rf"^{re.escape(stem)}_\d{{3}}\.wav$", re.IGNORECASE)
    return sum(1 for wav in parent.glob(f"{stem}_*.wav") if pattern.match(wav.name))


def _full_audio_path(srt_file: Path) -> Path:
    return srt_file.parent / config.OUTPUT_SUBDIR / f"{srt_file.stem}{config.MERGED_OUTPUT_SUFFIX}.wav"


def validate_folder(path: str) -> Dict:
    """
    Kiểm tra đường dẫn thư mục có hợp lệ không.

    Returns:
        Dict {"valid": bool, "error": str|None, "resolved": str}
    """
    try:
        p = Path(path).resolve()
        if not p.exists():
            return {"valid": False, "error": "Thư mục không tồn tại", "resolved": str(p)}
        if not p.is_dir():
            return {"valid": False, "error": "Không phải thư mục", "resolved": str(p)}
        # Kiểm tra quyền đọc
        if not os.access(p, os.R_OK):
            return {"valid": False, "error": "Không có quyền đọc thư mục", "resolved": str(p)}
        return {"valid": True, "error": None, "resolved": str(p)}
    except Exception as e:
        return {"valid": False, "error": str(e), "resolved": path}
