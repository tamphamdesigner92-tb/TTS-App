from datetime import datetime
from pathlib import Path
import threading
import time

import app as app_module


def _file(path: str, entries: int, **extra):
    return {
        "path": path,
        "name": Path(path).name,
        "relative_path": Path(path).name,
        "pending_entries": entries,
        "entry_count": entries,
        "completed": False,
        "scan_error": None,
        **extra,
    }


def _reset_state():
    state = app_module.state
    state.stop_event.clear()
    state.generation_running = False
    state.shutdown_after_done = False
    state.shutdown_target_time = None
    state.shutdown_target_at = None
    state.shutdown_deadline = None
    state.reset_generation_terminal_paths()
    state.reset_progress()
    state.set_shutdown_plan({"enabled": False, "status": "disabled"})


def test_shutdown_plan_endpoint_selects_paths_and_exposes_dates(monkeypatch, tmp_path):
    _reset_state()
    monkeypatch.setattr(app_module.config, "REPORTS_DIR", tmp_path)
    monkeypatch.setattr(app_module, "_is_srt_completed", lambda _path: False)
    app_module.state.scanned_files = [_file("a.srt", 5), _file("b.srt", 5)]

    client = app_module.app.test_client()
    response = client.post("/api/shutdown/plan", json={
        "enabled": True,
        "target_time": "23:59",
        "parallel_files": 1,
    })

    assert response.status_code == 200
    data = response.get_json()
    assert data["enabled"] is True
    assert data["target_at"]
    assert data["estimated_completion_at"]
    assert data["effective_shutdown_at"]
    assert data["planned_paths"] == ["a.srt", "b.srt"]


def test_disable_plan_clears_schedule(monkeypatch):
    _reset_state()
    monkeypatch.setattr(app_module, "_is_srt_completed", lambda _path: False)
    app_module.state.scanned_files = [_file("a.srt", 5)]
    client = app_module.app.test_client()
    client.post("/api/shutdown/plan", json={"enabled": True, "target_time": "23:59"})

    response = client.post("/api/shutdown/plan", json={"enabled": False})

    assert response.status_code == 200
    data = response.get_json()
    assert data["enabled"] is False
    assert data["status"] == "disabled"
    assert data["planned_paths"] == []


def test_manual_stop_cancels_shutdown_schedule(monkeypatch):
    _reset_state()
    app_module.state.generation_running = True
    app_module.state.shutdown_after_done = True
    app_module.state.shutdown_target_time = "23:59"
    app_module.state.set_shutdown_plan({"enabled": True, "status": "running"})
    monkeypatch.setattr(app_module, "_push_progress", lambda: None)
    client = app_module.app.test_client()

    response = client.post("/api/generate/stop", json={})

    assert response.status_code == 200
    assert app_module.state.stop_event.is_set()
    assert app_module.state.shutdown_after_done is False
    assert app_module.state.shutdown_snapshot()["status"] == "disabled"


def test_cleanup_partial_outputs_removes_sentence_and_full_audio(tmp_path, monkeypatch):
    srt_path = tmp_path / "lesson.srt"
    output_dir = tmp_path / "tts_output"
    output_dir.mkdir()
    sentence = output_dir / "lesson_001.wav"
    merged = output_dir / "lesson_full.wav"
    sentence.write_bytes(b"partial")
    merged.write_bytes(b"partial")

    class Entry:
        seq = 1

    monkeypatch.setattr(app_module, "get_output_path", lambda _path, _seq: sentence)
    monkeypatch.setattr(app_module, "get_merged_output_path", lambda _path: merged)

    result = app_module._cleanup_partial_outputs(str(srt_path), [Entry()])

    assert result["removed"] == 2
    assert not sentence.exists()
    assert not merged.exists()


def test_active_file_finishes_even_when_stop_is_requested(monkeypatch, tmp_path):
    _reset_state()
    srt_path = tmp_path / "lesson.srt"
    srt_path.write_text("test", encoding="utf-8")
    entries = [
        type("Entry", (), {"seq": 1, "text": "one", "duration_ms": 1000, "start_ms": 0, "end_ms": 1000})(),
        type("Entry", (), {"seq": 2, "text": "two", "duration_ms": 1000, "start_ms": 1000, "end_ms": 2000})(),
    ]
    result = type("Result", (), {"entries": entries, "entry_count": 2, "skipped_music": 0})()
    generated = []

    monkeypatch.setattr(app_module, "parse_srt", lambda _path: result)
    monkeypatch.setattr(app_module.config, "TIMING_MODE", "dynamic_shift")
    monkeypatch.setattr(app_module.tts_engine, "synthesize", lambda **kwargs: ([0.0] * 10, 10))
    monkeypatch.setattr(
        app_module.tts_engine,
        "save_wav",
        lambda _audio, _sr, output: (Path(output).parent.mkdir(parents=True, exist_ok=True), Path(output).write_bytes(b"wav"), generated.append(output)),
    )
    monkeypatch.setattr(app_module, "get_output_path", lambda _path, seq: tmp_path / f"lesson_{seq:03d}.wav")

    def fake_merge(_path, _entries, placements=None):
        merged = tmp_path / "lesson_full.wav"
        merged.write_bytes(b"full")
        return {
            "output_path": str(merged),
            "missing_count": 0,
            "auto_fit_count": 0,
            "max_speed_factor": 1.0,
            "propagated_shift_count": 0,
            "max_propagated_shift_ms": 0,
            "overflow_count": 0,
            "max_overflow_ms": 0,
            "deleted_count": 0,
            "delete_error_count": 0,
            "trimmed_count": 0,
            "shifted_count": 0,
            "duration_s": 2,
        }

    monkeypatch.setattr(app_module, "merge_srt_audio", fake_merge)
    app_module.state.stop_event.set()
    counts = {"generated": 0, "failed": 0}

    report = app_module._process_srt_file(
        0,
        1,
        _file(str(srt_path), 2),
        None,
        None,
        counts,
        threading.Lock(),
    )

    assert report["status"] == "done"
    assert len(generated) == 2
    assert counts["generated"] == 2


def test_countdown_starts_only_after_active_worker_finishes(monkeypatch):
    _reset_state()
    item = _file("active.srt", 1)
    app_module.state.shutdown_after_done = True
    app_module.state.shutdown_target_time = "23:59"
    app_module.state.shutdown_target_at = app_module._now_local()
    finished_at = []
    countdown_at = []

    def fake_refresh(*_args, **_kwargs):
        planned = [] if "active.srt" in app_module.state.get_generation_terminal_paths() else ["active.srt"]
        plan = {
            "enabled": True,
            "status": "running",
            "planned_paths": planned,
            "deferred_paths": [],
            "planned_files": len(planned),
            "skipped_completed_files": 0,
        }
        app_module.state.set_shutdown_plan(plan)
        return plan

    def fake_process(*_args, **_kwargs):
        time.sleep(0.05)
        finished_at.append(time.monotonic())
        return {
            "path": "active.srt",
            "relative_path": "active.srt",
            "status": "done",
            "generated_count": 1,
            "failed_count": 0,
        }

    monkeypatch.setattr(app_module, "_refresh_shutdown_plan", fake_refresh)
    monkeypatch.setattr(app_module, "_process_srt_file", fake_process)
    monkeypatch.setattr(app_module, "_write_generation_report", lambda _report: {"json_path": "x", "markdown_path": "x"})
    monkeypatch.setattr(app_module, "_start_shutdown_countdown", lambda _seconds: countdown_at.append(time.monotonic()))
    monkeypatch.setattr(app_module.socketio, "emit", lambda *_args, **_kwargs: None)

    app_module._generation_worker([item], None, None, [], 1)

    assert finished_at
    assert countdown_at
    assert countdown_at[0] >= finished_at[0]


def test_shutdown_countdown_uses_mocked_system_command(monkeypatch):
    _reset_state()
    calls = []
    monkeypatch.setattr(app_module, "_run_system_shutdown", lambda: calls.append("shutdown"))
    monkeypatch.setattr(app_module, "_push_progress", lambda: None)
    app_module.state.shutdown_cancel.clear()

    app_module._shutdown_countdown_worker(1)

    assert calls == ["shutdown"]
