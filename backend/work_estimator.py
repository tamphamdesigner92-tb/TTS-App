"""Estimate TTS work and build deadline-aware file plans."""

from __future__ import annotations

import json
import math
import statistics
from datetime import datetime, timedelta
from heapq import heapify, heapreplace
from pathlib import Path
from typing import Iterable


DEFAULT_WORKER_SECONDS_PER_SENTENCE = 6.8
MIN_VALID_SENTENCES = 20
DEFAULT_SAFETY_SECONDS = 60
DEFAULT_COUNTDOWN_SECONDS = 30


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _report_sample(report: dict) -> dict | None:
    summary = report.get("summary") or {}
    generated = int(summary.get("generated_sentences") or 0)
    duration = float(report.get("duration_seconds") or 0)
    parallel = max(1, int(report.get("parallel_files") or 1))
    if report.get("status") != "done" or generated < MIN_VALID_SENTENCES or duration <= 0:
        return None
    return {
        "model": report.get("tts_model_id"),
        "voice_mode": report.get("voice_mode"),
        "worker_seconds": duration * parallel / generated,
    }


def load_speed_profile(reports_dir: Path, model_id: str, voice_mode: str) -> dict:
    samples = []
    for path in sorted(reports_dir.glob("tts_report_*.json")):
        try:
            sample = _report_sample(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        if sample:
            samples.append(sample)

    exact = [
        sample["worker_seconds"]
        for sample in samples
        if sample["model"] == model_id and sample["voice_mode"] == voice_mode
    ]
    same_model = [
        sample["worker_seconds"]
        for sample in samples
        if sample["model"] == model_id
    ]
    values = exact or same_model or [sample["worker_seconds"] for sample in samples]
    source = "model_voice_history" if exact else "model_history" if same_model else "all_history"

    if not values:
        values = [DEFAULT_WORKER_SECONDS_PER_SENTENCE]
        source = "fallback"

    median = statistics.median(values)
    p75 = _percentile(values, 0.75)
    conservative = max(p75, median * 1.18)
    return {
        "worker_seconds_per_sentence": conservative,
        "median_worker_seconds": median,
        "p75_worker_seconds": p75,
        "sample_count": len(values) if source != "fallback" else 0,
        "source": source,
    }


def resolve_target_datetime(target_time: str, now: datetime) -> datetime:
    try:
        hour_text, minute_text = target_time.split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("target_time phai co dinh dang HH:mm.") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("target_time phai la gio hop le trong ngay.")

    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _eligible_files(files: Iterable[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    pending = []
    completed = []
    invalid = []
    for item in files:
        if item.get("completed"):
            completed.append(item)
        elif item.get("scan_error") or int(item.get("pending_entries") or 0) <= 0:
            invalid.append(item)
        else:
            pending.append(item)
    return pending, completed, invalid


def _schedule_seconds(files: Iterable[dict], parallel: int, worker_seconds: float) -> float:
    lanes = [0.0] * parallel
    heapify(lanes)
    for item in files:
        duration = max(0, int(item.get("pending_entries") or 0)) * worker_seconds
        heapreplace(lanes, lanes[0] + duration)
    return max(lanes, default=0.0)


def estimate_work(
    files: Iterable[dict],
    reports_dir: Path,
    model_id: str,
    voice_mode: str,
    parallel_files: int,
) -> dict:
    selected = list(files)
    pending, completed, invalid = _eligible_files(selected)
    profile = load_speed_profile(reports_dir, model_id, voice_mode)
    parallel = max(1, int(parallel_files or 1))
    estimated_seconds = _schedule_seconds(
        pending,
        parallel,
        profile["worker_seconds_per_sentence"],
    )
    pending_entries = sum(int(item.get("pending_entries") or 0) for item in pending)
    uncertainty = 0.12 if profile["sample_count"] >= 3 else 0.25
    return {
        "selected_files": len(selected),
        "pending_files": len(pending),
        "skipped_completed_files": len(completed),
        "invalid_files": len(invalid),
        "pending_sentences": pending_entries,
        "parallel_files": parallel,
        "estimated_seconds": round(estimated_seconds),
        "estimated_min_seconds": round(estimated_seconds * (1 - uncertainty)),
        "estimated_max_seconds": round(estimated_seconds * (1 + uncertainty)),
        "worker_seconds_per_sentence": round(profile["worker_seconds_per_sentence"], 3),
        "history_samples": profile["sample_count"],
        "estimate_source": profile["source"],
    }


def plan_work_until(
    files: Iterable[dict],
    reports_dir: Path,
    model_id: str,
    voice_mode: str,
    parallel_files: int,
    now: datetime,
    target_at: datetime,
    mandatory_paths: Iterable[str] = (),
    force_first: bool = True,
    safety_seconds: int = DEFAULT_SAFETY_SECONDS,
    countdown_seconds: int = DEFAULT_COUNTDOWN_SECONDS,
) -> dict:
    all_files = list(files)
    pending, completed, invalid = _eligible_files(all_files)
    mandatory = set(mandatory_paths)
    parallel = max(1, int(parallel_files or 1))
    profile = load_speed_profile(reports_dir, model_id, voice_mode)
    worker_seconds = profile["worker_seconds_per_sentence"]
    budget = max(
        0.0,
        (target_at - now).total_seconds() - max(0, safety_seconds) - max(0, countdown_seconds),
    )

    planned = []
    deferred = []
    for item in pending:
        candidate = planned + [item]
        candidate_seconds = _schedule_seconds(candidate, parallel, worker_seconds)
        required = item.get("path") in mandatory
        first_override = force_first and not planned
        if required or first_override or candidate_seconds <= budget:
            planned.append(item)
        else:
            deferred.append(item)

    estimated_seconds = _schedule_seconds(planned, parallel, worker_seconds)
    estimated_completion_at = now + timedelta(seconds=estimated_seconds)
    effective_shutdown_at = estimated_completion_at + timedelta(seconds=countdown_seconds)
    late = effective_shutdown_at > target_at
    warning = None
    if late:
        warning = "File đang chạy hoặc file đầu tiên có thể làm giờ tắt máy bị lùi."

    return {
        "status": "planned",
        "enabled": True,
        "target_at": target_at.isoformat(timespec="seconds"),
        "estimated_completion_at": estimated_completion_at.isoformat(timespec="seconds"),
        "effective_shutdown_at": effective_shutdown_at.isoformat(timespec="seconds"),
        "planned_paths": [item["path"] for item in planned],
        "deferred_paths": [item["path"] for item in deferred],
        "planned_files": len(planned),
        "planned_sentences": sum(int(item.get("pending_entries") or 0) for item in planned),
        "deferred_files": len(deferred),
        "skipped_completed_files": len(completed),
        "invalid_files": len(invalid),
        "parallel_files": parallel,
        "estimated_seconds": round(estimated_seconds),
        "worker_seconds_per_sentence": round(worker_seconds, 3),
        "history_samples": profile["sample_count"],
        "estimate_source": profile["source"],
        "safety_seconds": safety_seconds,
        "countdown_seconds": countdown_seconds,
        "will_miss_target": late,
        "warning": warning,
    }
