"""
Merge generated sentence WAV files into one timeline-aligned WAV per SRT file.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable

import numpy as np

import config
from srt_processor import SrtEntry, get_output_path

logger = logging.getLogger(__name__)


def get_merged_output_path(srt_path: str) -> Path:
    srt = Path(srt_path)
    return srt.parent / config.OUTPUT_SUBDIR / f"{srt.stem}{config.MERGED_OUTPUT_SUFFIX}.wav"


def merge_srt_audio(
    srt_path: str,
    entries: Iterable[SrtEntry],
    sample_rate: int = config.SAMPLE_RATE,
    require_all: bool = True,
    cleanup_sentence_wavs: bool = True,
) -> dict:
    entry_list = list(entries)
    output_path = get_merged_output_path(srt_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    missing = [
        str(get_output_path(srt_path, entry.seq))
        for entry in entry_list
        if not get_output_path(srt_path, entry.seq).exists()
    ]
    if require_all and missing:
        raise FileNotFoundError(f"Missing {len(missing)} generated WAV files before merge.")

    timeline_samples = _timeline_length_samples(srt_path, entry_list, sample_rate)
    if timeline_samples <= 0:
        raise ValueError("No generated WAV files found to merge.")

    canvas = np.zeros(timeline_samples, dtype=np.float32)
    merged_count = 0
    trimmed = []

    for entry in entry_list:
        wav_path = get_output_path(srt_path, entry.seq)
        if not wav_path.exists():
            continue

        audio, sr = _read_wav_mono(wav_path)
        if sr != sample_rate:
            audio = _resample_linear(audio, sr, sample_rate)

        max_len = max(0, _ms_to_samples(entry.duration_ms, sample_rate))
        if max_len and len(audio) > max_len:
            audio = _fade_tail(audio[:max_len], sample_rate)
            trimmed.append(entry.seq)

        start = _ms_to_samples(entry.start_ms, sample_rate)
        end = start + len(audio)
        if end > len(canvas):
            canvas = np.pad(canvas, (0, end - len(canvas)))

        canvas[start:end] += audio
        merged_count += 1

    if merged_count == 0:
        raise ValueError("No generated WAV files found to merge.")

    peak = float(np.max(np.abs(canvas))) if canvas.size else 0.0
    if peak > 1.0:
        canvas = canvas / peak

    import soundfile as sf

    sf.write(str(output_path), canvas, sample_rate, format="WAV", subtype="PCM_16")
    logger.info("Merged %s sentence WAV files into %s", merged_count, output_path)

    deleted, delete_errors = [], []
    if cleanup_sentence_wavs and not missing and output_path.exists():
        deleted, delete_errors = _delete_sentence_wavs(srt_path, entry_list)

    return {
        "output_path": str(output_path),
        "merged_count": merged_count,
        "missing_count": len(missing),
        "trimmed_count": len(trimmed),
        "deleted_count": len(deleted),
        "delete_error_count": len(delete_errors),
        "missing": missing,
        "trimmed": trimmed,
        "deleted": deleted,
        "delete_errors": delete_errors,
        "duration_s": round(len(canvas) / sample_rate, 2),
        "sample_rate": sample_rate,
    }


def _delete_sentence_wavs(srt_path: str, entries: list[SrtEntry]) -> tuple[list[str], list[dict]]:
    deleted = []
    errors = []

    for entry in entries:
        wav_path = get_output_path(srt_path, entry.seq)
        try:
            if wav_path.exists():
                wav_path.unlink()
                deleted.append(str(wav_path))
        except OSError as exc:
            logger.warning("Could not delete sentence WAV after merge: %s (%s)", wav_path, exc)
            errors.append({"path": str(wav_path), "error": str(exc)})

    return deleted, errors


def _timeline_length_samples(srt_path: str, entries: list[SrtEntry], sample_rate: int) -> int:
    max_samples = 0
    for entry in entries:
        wav_path = get_output_path(srt_path, entry.seq)
        end_from_srt = _ms_to_samples(entry.end_ms, sample_rate)
        max_samples = max(max_samples, end_from_srt)
        if wav_path.exists():
            try:
                import soundfile as sf

                info = sf.info(str(wav_path))
                entry_len = min(
                    int(info.frames),
                    _ms_to_samples(entry.duration_ms, sample_rate),
                )
                max_samples = max(max_samples, _ms_to_samples(entry.start_ms, sample_rate) + entry_len)
            except Exception:
                logger.warning("Could not inspect WAV before merge: %s", wav_path)
    return max_samples


def _read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf

    audio, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if audio.ndim == 2:
        audio = np.mean(audio, axis=1)
    return np.asarray(audio, dtype=np.float32), int(sr)


def _resample_linear(audio: np.ndarray, source_sr: int, target_sr: int) -> np.ndarray:
    if source_sr == target_sr or len(audio) == 0:
        return audio.astype(np.float32, copy=False)
    duration = len(audio) / float(source_sr)
    target_len = max(1, int(round(duration * target_sr)))
    source_x = np.linspace(0.0, duration, num=len(audio), endpoint=False)
    target_x = np.linspace(0.0, duration, num=target_len, endpoint=False)
    return np.interp(target_x, source_x, audio).astype(np.float32)


def _fade_tail(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    if len(audio) == 0:
        return audio
    fade_len = min(len(audio), max(1, int(sample_rate * 0.02)))
    audio = audio.copy()
    audio[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
    return audio


def _ms_to_samples(value_ms: int, sample_rate: int) -> int:
    return int(round((max(0, value_ms) / 1000.0) * sample_rate))
