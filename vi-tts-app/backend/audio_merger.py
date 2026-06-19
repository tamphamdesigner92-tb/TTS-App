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
    timing_mode: str | None = None,
    placements: dict[int, dict] | None = None,
) -> dict:
    entry_list = list(entries)
    mode = timing_mode or config.TIMING_MODE
    if mode not in config.VALID_TIMING_MODES:
        mode = "auto_fit"
    placement_by_seq = placements or {}
    output_path = get_merged_output_path(srt_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    missing = [
        str(get_output_path(srt_path, entry.seq))
        for entry in entry_list
        if not get_output_path(srt_path, entry.seq).exists()
    ]
    if require_all and missing:
        raise FileNotFoundError(f"Missing {len(missing)} generated WAV files before merge.")

    timeline_samples = _timeline_length_samples(
        srt_path,
        entry_list,
        sample_rate,
        mode,
        placement_by_seq,
    )
    if timeline_samples <= 0:
        raise ValueError("No generated WAV files found to merge.")

    canvas = np.zeros(timeline_samples, dtype=np.float32)
    merged_count = 0
    trimmed = []
    shifted_count = 0
    max_shift_ms = 0
    auto_fit_metrics = _auto_fit_metrics(placement_by_seq.values()) if mode == "auto_fit" else {}
    auto_fit_count = int(auto_fit_metrics.get("auto_fit_count", 0))
    max_speed_factor = float(auto_fit_metrics.get("max_speed_factor", 1.0))
    propagated_shift_count = int(auto_fit_metrics.get("propagated_shift_count", 0))
    max_propagated_shift_ms = int(auto_fit_metrics.get("max_propagated_shift_ms", 0))
    overflow_count = int(auto_fit_metrics.get("overflow_count", 0))
    max_overflow_ms = int(auto_fit_metrics.get("max_overflow_ms", 0))
    over_cap_trimmed_count = 0
    cursor = 0

    for entry in entry_list:
        wav_path = get_output_path(srt_path, entry.seq)
        if not wav_path.exists():
            continue

        audio, sr = _read_wav_mono(wav_path)
        if sr != sample_rate:
            audio = _resample_linear(audio, sr, sample_rate)

        if mode == "fixed_duration":
            max_len = max(0, _ms_to_samples(entry.duration_ms, sample_rate))
            if max_len and len(audio) > max_len:
                audio = _fade_tail(audio[:max_len], sample_rate)
                trimmed.append(entry.seq)
            start = _ms_to_samples(entry.start_ms, sample_rate)
        elif mode == "auto_fit":
            placement = placement_by_seq.get(entry.seq) or {}
            start_ms = _as_int(placement.get("actual_start_ms"), entry.start_ms)
            start = _ms_to_samples(start_ms, sample_rate)
        else:
            original_start = _ms_to_samples(entry.start_ms, sample_rate)
            start = max(original_start, cursor)
            shift_ms = _samples_to_ms(start - original_start, sample_rate)
            if shift_ms > 0:
                shifted_count += 1
                max_shift_ms = max(max_shift_ms, shift_ms)

        end = start + len(audio)
        if end > len(canvas):
            canvas = np.pad(canvas, (0, end - len(canvas)))

        canvas[start:end] += audio
        if mode == "dynamic_shift":
            cursor = end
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
        "timing_mode": mode,
        "merged_count": merged_count,
        "missing_count": len(missing),
        "trimmed_count": len(trimmed),
        "shifted_count": shifted_count,
        "max_shift_ms": max_shift_ms,
        "auto_fit_count": auto_fit_count,
        "max_speed_factor": max_speed_factor,
        "over_cap_trimmed_count": over_cap_trimmed_count,
        "propagated_shift_count": propagated_shift_count,
        "max_propagated_shift_ms": max_propagated_shift_ms,
        "overflow_count": overflow_count,
        "max_overflow_ms": max_overflow_ms,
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


def _timeline_length_samples(
    srt_path: str,
    entries: list[SrtEntry],
    sample_rate: int,
    timing_mode: str = "dynamic_shift",
    placements: dict[int, dict] | None = None,
) -> int:
    max_samples = 0
    cursor = 0
    placement_by_seq = placements or {}
    for entry in entries:
        wav_path = get_output_path(srt_path, entry.seq)
        end_from_srt = _ms_to_samples(entry.end_ms, sample_rate)
        max_samples = max(max_samples, end_from_srt)
        if wav_path.exists():
            try:
                import soundfile as sf

                info = sf.info(str(wav_path))
                entry_len = int(info.frames)
                if timing_mode == "fixed_duration":
                    entry_len = min(entry_len, _ms_to_samples(entry.duration_ms, sample_rate))
                    start = _ms_to_samples(entry.start_ms, sample_rate)
                elif timing_mode == "auto_fit":
                    placement = placement_by_seq.get(entry.seq) or {}
                    start_ms = _as_int(placement.get("actual_start_ms"), entry.start_ms)
                    start = _ms_to_samples(start_ms, sample_rate)
                else:
                    start = max(_ms_to_samples(entry.start_ms, sample_rate), cursor)
                    cursor = start + entry_len
                max_samples = max(max_samples, start + entry_len)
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


def _samples_to_ms(value_samples: int, sample_rate: int) -> int:
    return int(round((max(0, value_samples) / float(sample_rate)) * 1000.0))


def _as_int(value, default: int) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return int(default)


def _auto_fit_metrics(placements: Iterable[dict]) -> dict:
    auto_fit_count = 0
    max_speed_factor = 1.0
    propagated_shift_count = 0
    max_propagated_shift_ms = 0
    overflow_count = 0
    max_overflow_ms = 0

    for placement in placements:
        if placement.get("fit_applied"):
            auto_fit_count += 1
        try:
            max_speed_factor = max(max_speed_factor, float(placement.get("effective_speed_factor") or 1.0))
        except (TypeError, ValueError):
            pass
        shift_ms = _as_int(placement.get("shift_ms"), 0)
        if shift_ms > 0:
            propagated_shift_count += 1
            max_propagated_shift_ms = max(max_propagated_shift_ms, shift_ms)
        overflow_ms = _as_int(placement.get("overflow_ms"), 0)
        if overflow_ms > 0:
            overflow_count += 1
            max_overflow_ms = max(max_overflow_ms, overflow_ms)

    return {
        "auto_fit_count": auto_fit_count,
        "max_speed_factor": round(max_speed_factor, 3),
        "propagated_shift_count": propagated_shift_count,
        "max_propagated_shift_ms": max_propagated_shift_ms,
        "overflow_count": overflow_count,
        "max_overflow_ms": max_overflow_ms,
    }
