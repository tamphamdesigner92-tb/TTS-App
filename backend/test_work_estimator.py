import json
from datetime import datetime, timedelta, timezone

import pytest

from work_estimator import (
    estimate_work,
    load_speed_profile,
    plan_work_until,
    resolve_target_datetime,
)


def _write_report(path, *, model="vieneu_v2", voice="quality", parallel=2, sentences=100, seconds=300):
    path.write_text(json.dumps({
        "status": "done",
        "tts_model_id": model,
        "voice_mode": voice,
        "parallel_files": parallel,
        "duration_seconds": seconds,
        "summary": {"generated_sentences": sentences},
    }), encoding="utf-8")


def _file(name, entries, **extra):
    return {
        "path": name,
        "name": name,
        "pending_entries": entries,
        "completed": False,
        "scan_error": None,
        **extra,
    }


def test_speed_profile_uses_conservative_matching_history(tmp_path):
    _write_report(tmp_path / "tts_report_1.json", seconds=300)
    _write_report(tmp_path / "tts_report_2.json", seconds=400)
    _write_report(tmp_path / "tts_report_3.json", voice="fast", seconds=100)

    profile = load_speed_profile(tmp_path, "vieneu_v2", "quality")

    assert profile["sample_count"] == 2
    assert profile["worker_seconds_per_sentence"] >= profile["p75_worker_seconds"]
    assert profile["worker_seconds_per_sentence"] >= profile["median_worker_seconds"] * 1.18


def test_estimate_preserves_order_across_lanes(tmp_path):
    files = [_file("a.srt", 100), _file("b.srt", 50), _file("c.srt", 25)]

    result = estimate_work(files, tmp_path, "vieneu_v2", "quality", parallel_files=2)

    assert result["pending_files"] == 3
    assert result["pending_sentences"] == 175
    assert result["estimated_seconds"] > 0


def test_target_time_that_has_passed_resolves_to_tomorrow():
    now = datetime(2026, 6, 21, 22, 0, tzinfo=timezone(timedelta(hours=7)))

    target = resolve_target_datetime("21:30", now)

    assert target.date() == (now + timedelta(days=1)).date()
    assert (target.hour, target.minute) == (21, 30)


def test_plan_selects_longest_prefix_that_fits(tmp_path):
    now = datetime(2026, 6, 21, 10, 0, tzinfo=timezone.utc)
    files = [_file("a.srt", 10), _file("b.srt", 10), _file("c.srt", 100)]
    target = now + timedelta(seconds=300)

    result = plan_work_until(
        files, tmp_path, "vieneu_v2", "quality", 1, now, target,
        safety_seconds=60, countdown_seconds=30,
    )

    assert result["planned_paths"] == ["a.srt", "b.srt"]
    assert result["deferred_paths"] == ["c.srt"]


def test_plan_skips_completed_and_invalid_files(tmp_path):
    now = datetime.now(timezone.utc)
    files = [
        _file("done.srt", 0, completed=True),
        _file("empty.srt", 0),
        _file("bad.srt", 0, scan_error="bad"),
        _file("ok.srt", 5),
    ]

    result = plan_work_until(files, tmp_path, "vieneu_v2", "quality", 1, now, now + timedelta(hours=1))

    assert result["planned_paths"] == ["ok.srt"]
    assert result["skipped_completed_files"] == 1
    assert result["invalid_files"] == 2


def test_first_file_is_forced_and_marks_late(tmp_path):
    now = datetime.now(timezone.utc)
    result = plan_work_until(
        [_file("large.srt", 100)],
        tmp_path,
        "vieneu_v2",
        "quality",
        1,
        now,
        now + timedelta(seconds=60),
    )

    assert result["planned_paths"] == ["large.srt"]
    assert result["will_miss_target"] is True


def test_mandatory_active_file_remains_when_deadline_moves_earlier(tmp_path):
    now = datetime.now(timezone.utc)
    result = plan_work_until(
        [_file("active.srt", 100), _file("queued.srt", 10)],
        tmp_path,
        "vieneu_v2",
        "quality",
        1,
        now,
        now + timedelta(seconds=60),
        mandatory_paths=["active.srt"],
        force_first=False,
    )

    assert result["planned_paths"] == ["active.srt"]
    assert result["deferred_paths"] == ["queued.srt"]


def test_invalid_target_time_is_rejected():
    with pytest.raises(ValueError):
        resolve_target_datetime("25:10", datetime.now(timezone.utc))
