"""
app.py â€” Vi-TTS Studio: Flask server chÃ­nh.

Cung cáº¥p:
  - REST API quáº£n lÃ½ folder, scan .srt, Ä‘iá»u khiá»ƒn TTS
  - WebSocket (flask-socketio) phÃ¡t progress real-time tá»›i frontend
  - Serve static frontend (HTML/CSS/JS) táº¡i /
"""

import sys
import os
import atexit
import json
import logging
import signal
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Optional

from flask import Flask, request, jsonify, send_from_directory
from flask_socketio import SocketIO, emit
from flask_cors import CORS

import config
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from file_scanner  import scan_for_srt_files, validate_folder
from srt_processor import parse_srt, get_output_path, reload_cpp_lib, _BACKEND
from tts_engine    import engine as tts_engine
from audio_merger  import merge_srt_audio, get_merged_output_path
from work_estimator import (
    DEFAULT_COUNTDOWN_SECONDS,
    estimate_work,
    plan_work_until,
    resolve_target_datetime,
)

# â”€â”€â”€ Logging â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
logging.basicConfig(
    level   = logging.INFO,
    format  = "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s",
    handlers = [
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            Path(__file__).parent / "tts_app.log",
            encoding="utf-8",
            mode="a"
        ),
    ],
)
logger = logging.getLogger(__name__)
PID_FILE = Path(__file__).parent / "server.pid"


def _write_pid_file() -> None:
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def _cleanup_server_runtime() -> None:
    try:
        state.shutdown_cancel.set()
        state.shutdown_deadline = None
    except Exception:
        pass
    try:
        tts_engine.unload()
    except Exception:
        pass
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


def _handle_exit_signal(signum, _frame):
    logger.info("Received signal %s, shutting down Vi-TTS Studio.", signum)
    _cleanup_server_runtime()
    raise SystemExit(0)


atexit.register(_cleanup_server_runtime)
for _sig_name in ("SIGINT", "SIGTERM"):
    if hasattr(signal, _sig_name):
        signal.signal(getattr(signal, _sig_name), _handle_exit_signal)


# â”€â”€â”€ Flask & SocketIO â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
FRONTEND_DIR = Path(__file__).parent.parent / "frontend"

app = Flask(
    __name__,
    static_folder   = str(FRONTEND_DIR),
    static_url_path = "",
)
CORS(app)

socketio = SocketIO(
    app,
    cors_allowed_origins = "*",
    async_mode           = "threading",   # thread OS thá»±c â†’ TTS khÃ´ng block WS
    logger               = False,
    engineio_logger      = False,
)


# â”€â”€â”€ Global Application State â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
class AppState:
    """Tráº¡ng thÃ¡i toÃ n cá»¥c cá»§a á»©ng dá»¥ng, thread-safe."""

    def __init__(self):
        self._lock              = threading.Lock()
        self.source_folders     : List[str]  = []
        self.scanned_files      : List[Dict] = []
        self.generation_running : bool       = False
        self.stop_event         = threading.Event()
        self.generation_thread  : Optional[threading.Thread] = None
        self.shutdown_after_done: bool       = False
        self.shutdown_cancel    = threading.Event()
        self.shutdown_thread    : Optional[threading.Thread] = None
        self.shutdown_deadline  : Optional[float] = None
        self.shutdown_target_time: Optional[str] = None
        self.shutdown_target_at : Optional[datetime] = None
        self.shutdown_plan      : Dict = {"enabled": False, "status": "disabled"}
        self.shutdown_plan_revision: int = 0
        self.generation_terminal_paths: set[str] = set()

        # Progress Ä‘Æ°á»£c chia sáº» vá»›i frontend qua WebSocket
        self.progress : Dict = self._default_progress()

    # â”€â”€ Progress helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    def _default_progress(self) -> Dict:
        return {
            "status"        : "idle",   # idle|loading|generating|done|stopped|error
            "current_file"  : "",
            "current_seq"   : 0,
            "total_entries" : 0,
            "files_done"    : 0,
            "files_total"   : 0,
            "total_generated": 0,
            "total_failed"  : 0,
            "total_skipped" : 0,
            "parallel_files": config.TTS_PARALLEL_FILES,
            "active_files"  : [],
            "errors"        : [],
            "log"           : [],
            "shutdown"      : self.shutdown_snapshot(),
        }

    def reset_progress(self):
        with self._lock:
            self.progress = self._default_progress()

    def set_status(self, status: str):
        with self._lock:
            self.progress["status"] = status

    def log(self, msg: str, level: str = "info"):
        """Ghi log vÃ o state vÃ  gá»­i lÃªn WebSocket ngay láº­p tá»©c."""
        entry = {"msg": msg, "level": level}
        with self._lock:
            self.progress["log"].append(entry)
            # Giá»¯ tá»‘i Ä‘a MAX_LOG_LINES dÃ²ng gáº§n nháº¥t
            if len(self.progress["log"]) > config.MAX_LOG_LINES:
                self.progress["log"].pop(0)
        getattr(logger, level, logger.info)(msg)

    def update_progress(self, **values):
        with self._lock:
            self.progress.update(values)

    def add_error(self, msg: str):
        with self._lock:
            self.progress["errors"].append(msg)

    def set_active_file(self, path: str, **values):
        with self._lock:
            active = list(self.progress.get("active_files") or [])
            found = False
            for item in active:
                if item.get("path") == path:
                    item.update(values)
                    found = True
                    break
            if not found:
                item = {"path": path}
                item.update(values)
                active.append(item)
            self.progress["active_files"] = active
            if active:
                first = active[0]
                self.progress["current_file"] = first.get("name", "")
                self.progress["current_seq"] = first.get("seq", 0)
                self.progress["total_entries"] = first.get("total_entries", 0)

    def remove_active_file(self, path: str):
        with self._lock:
            active = [
                item for item in (self.progress.get("active_files") or [])
                if item.get("path") != path
            ]
            self.progress["active_files"] = active
            if active:
                first = active[0]
                self.progress["current_file"] = first.get("name", "")
                self.progress["current_seq"] = first.get("seq", 0)
                self.progress["total_entries"] = first.get("total_entries", 0)
            else:
                self.progress["current_file"] = ""
                self.progress["current_seq"] = 0
                self.progress["total_entries"] = 0

    def snapshot(self) -> Dict:
        """Tráº£ vá» báº£n copy cá»§a progress Ä‘á»ƒ gá»­i qua socket."""
        with self._lock:
            snapshot = dict(self.progress)
            snapshot["active_files"] = [dict(item) for item in self.progress.get("active_files", [])]
            snapshot["shutdown"] = self.shutdown_snapshot()
            return snapshot

    def shutdown_snapshot(self) -> Dict:
        active = bool(
            self.shutdown_deadline
            and not self.shutdown_cancel.is_set()
            and time.time() < self.shutdown_deadline
        )
        remaining = max(0, int(round((self.shutdown_deadline or 0) - time.time()))) if active else 0
        snapshot = dict(self.shutdown_plan)
        snapshot.update({
            "enabled": self.shutdown_after_done,
            "countdown_active": active,
            "remaining_seconds": remaining,
            "deadline": self.shutdown_deadline,
            "target_time": self.shutdown_target_time,
            "revision": self.shutdown_plan_revision,
        })
        if active:
            snapshot["status"] = "countdown"
        return snapshot

    def set_shutdown_plan(self, plan: Dict):
        with self._lock:
            self.shutdown_plan = dict(plan)
            self.shutdown_plan_revision += 1

    def get_shutdown_plan(self) -> Dict:
        with self._lock:
            return dict(self.shutdown_plan)

    def reset_generation_terminal_paths(self):
        with self._lock:
            self.generation_terminal_paths = set()

    def add_generation_terminal_path(self, path: str):
        with self._lock:
            self.generation_terminal_paths.add(path)

    def get_generation_terminal_paths(self) -> set[str]:
        with self._lock:
            return set(self.generation_terminal_paths)


state = AppState()
_model_thread_lock = threading.Lock()
_model_load_thread: Optional[threading.Thread] = None


def _is_model_loading() -> bool:
    return _model_load_thread is not None and _model_load_thread.is_alive()


def _model_load_worker(reason: str = "manual"):
    state.set_status("loading")
    state.log(f"Äang load {config.get_tts_model()['label']} ({reason})...", "info")
    _push_progress()

    ok = tts_engine.load()

    if ok:
        state.log("Load model thÃ nh cÃ´ng.", "info")
        state.set_status("idle")
    else:
        state.log(tts_engine.load_error or "KhÃ´ng load Ä‘Æ°á»£c model.", "error")
        state.set_status("error")

    _push_progress()


def _start_model_load_background(reason: str = "manual") -> str:
    global _model_load_thread

    if tts_engine.is_loaded:
        return "already_loaded"

    with _model_thread_lock:
        if tts_engine.is_loaded:
            return "already_loaded"
        if _is_model_loading():
            return "loading"

        _model_load_thread = threading.Thread(
            target=_model_load_worker,
            args=(reason,),
            daemon=True,
            name="TTS-ModelLoader",
        )
        _model_load_thread.start()
        return "loading"


# â”€â”€â”€ WebSocket Events â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@socketio.on("connect")
def on_connect():
    logger.debug(f"Client káº¿t ná»‘i: {request.sid}")
    emit("status", state.snapshot())

@socketio.on("disconnect")
def on_disconnect():
    logger.debug(f"Client ngáº¯t káº¿t ná»‘i: {request.sid}")


def _push_progress():
    """Gá»­i snapshot progress tá»›i táº¥t cáº£ clients Ä‘ang káº¿t ná»‘i."""
    socketio.emit("progress", state.snapshot())


def _start_shutdown_countdown(delay_seconds: int = 30) -> str:
    if delay_seconds <= 0:
        delay_seconds = 30

    if state.shutdown_thread and state.shutdown_thread.is_alive():
        return "already_counting"

    state.shutdown_cancel.clear()
    state.shutdown_deadline = time.time() + delay_seconds
    state.shutdown_thread = threading.Thread(
        target=_shutdown_countdown_worker,
        args=(delay_seconds,),
        daemon=True,
        name="TTS-ShutdownCountdown",
    )
    state.shutdown_thread.start()
    state.log(f"Máy tính sẽ tự động tắt sau {delay_seconds} giây. Có thể hủy trong thời gian đếm ngược.", "warning")
    _push_progress()
    return "counting"


def _cancel_shutdown_countdown() -> str:
    if not state.shutdown_thread or not state.shutdown_thread.is_alive():
        state.shutdown_cancel.set()
        state.shutdown_deadline = None
        _push_progress()
        return "not_running"

    state.shutdown_cancel.set()
    state.shutdown_deadline = None
    state.log("Đã hủy tự động tắt máy.", "warning")
    _push_progress()
    return "cancelled"


def _shutdown_countdown_worker(delay_seconds: int) -> None:
    for remaining in range(delay_seconds, 0, -1):
        if state.shutdown_cancel.wait(timeout=1):
            state.shutdown_deadline = None
            _push_progress()
            return
        if remaining <= 10 or remaining % 5 == 0:
            _push_progress()

    if state.shutdown_cancel.is_set():
        state.shutdown_deadline = None
        _push_progress()
        return

    state.log("Đang gửi lệnh tắt máy tính...", "warning")
    _push_progress()
    try:
        _run_system_shutdown()
    except Exception as exc:
        state.shutdown_deadline = None
        state.log(f"Không thể tắt máy tự động: {exc}", "error")
        _push_progress()


def _run_system_shutdown() -> None:
    if sys.platform.startswith("win"):
        subprocess.Popen(["shutdown", "/s", "/t", "0"], close_fds=True)
    elif sys.platform == "darwin":
        subprocess.Popen(["osascript", "-e", 'tell app "System Events" to shut down'], close_fds=True)
    else:
        subprocess.Popen(["shutdown", "-h", "now"], close_fds=True)


def _is_srt_completed(srt_path: str) -> bool:
    full_audio = get_merged_output_path(srt_path)
    try:
        return full_audio.exists() and full_audio.stat().st_size > 0
    except OSError:
        return False


def _enrich_scanned_file(file_info: Dict) -> Dict:
    item = dict(file_info)
    item["completed"] = _is_srt_completed(item["path"])
    item["entry_count"] = 0
    item["pending_entries"] = 0
    item["scan_error"] = None
    try:
        result = parse_srt(item["path"])
        item["entry_count"] = result.entry_count
        item["pending_entries"] = 0 if item["completed"] else result.entry_count
    except Exception as exc:
        item["scan_error"] = str(exc)
        logger.warning("Khong the dem cau trong '%s': %s", item["path"], exc)
    return item


def _now_local() -> datetime:
    return datetime.now().astimezone()


def _resolve_parallel_files(value=None) -> int:
    if value is None:
        requested = config.TTS_PARALLEL_FILES
    else:
        try:
            requested = int(value)
        except (TypeError, ValueError):
            requested = config.TTS_PARALLEL_FILES
    return max(1, min(config.TTS_MAX_PARALLEL_FILES, requested))


def _planning_files() -> List[Dict]:
    terminal_paths = state.get_generation_terminal_paths()
    files = []
    for source in state.scanned_files:
        item = dict(source)
        item["completed"] = _is_srt_completed(item["path"])
        if item["path"] in terminal_paths and not item["completed"]:
            item["scan_error"] = item.get("scan_error") or "runtime_terminal"
            item["pending_entries"] = 0
        elif item["completed"]:
            item["pending_entries"] = 0
        files.append(item)
    return files


def _refresh_shutdown_plan(
    target_time: Optional[str] = None,
    parallel_files: Optional[int] = None,
) -> Dict:
    if not state.shutdown_after_done:
        disabled = {"enabled": False, "status": "disabled", "planned_paths": [], "deferred_paths": []}
        state.set_shutdown_plan(disabled)
        return disabled

    now = _now_local()
    parallel = _resolve_parallel_files(parallel_files)
    if target_time is not None:
        target_at = resolve_target_datetime(target_time, now)
        state.shutdown_target_time = target_time
        state.shutdown_target_at = target_at
    elif state.shutdown_target_at is not None:
        target_at = state.shutdown_target_at
    else:
        fallback = (now + timedelta(days=1)).strftime("%H:%M")
        state.shutdown_target_time = fallback
        state.shutdown_target_at = resolve_target_datetime(fallback, now)
        target_at = state.shutdown_target_at

    progress = state.snapshot()
    active_paths = [item.get("path") for item in progress.get("active_files", []) if item.get("path")]
    has_started = bool(active_paths or progress.get("files_done"))
    plan = plan_work_until(
        files=_planning_files(),
        reports_dir=config.REPORTS_DIR,
        model_id=config.ACTIVE_TTS_MODEL,
        voice_mode=config.VOICE_MODE,
        parallel_files=parallel,
        now=now,
        target_at=target_at,
        mandatory_paths=active_paths,
        force_first=not has_started,
    )
    if state.generation_running:
        plan["status"] = "waiting_active" if now >= target_at and active_paths else "running"
    state.set_shutdown_plan(plan)
    state.update_progress(
        files_total=int(progress.get("files_done") or 0) + plan.get("planned_files", 0),
        total_skipped=plan.get("skipped_completed_files", 0),
    )
    _push_progress()
    return state.shutdown_snapshot()


def _disable_shutdown_schedule(log_message: bool = False) -> Dict:
    _cancel_shutdown_countdown()
    state.shutdown_after_done = False
    state.shutdown_target_time = None
    state.shutdown_target_at = None
    state.set_shutdown_plan({
        "enabled": False,
        "status": "disabled",
        "planned_paths": [],
        "deferred_paths": [],
    })
    if log_message:
        state.log("Da huy lich tat may.", "warning")
    _push_progress()
    return state.shutdown_snapshot()


def _is_cuda_oom(exc: Exception) -> bool:
    text = str(exc).lower()
    return "cuda" in text and ("out of memory" in text or "oom" in text)


def _is_model_runtime_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "llama_decode returned -1" in text or "llama_decode" in text


def _make_report_path(start_time: datetime) -> Path:
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return config.REPORTS_DIR / f"tts_report_{start_time.strftime('%Y%m%d_%H%M%S')}"


def _write_generation_report(report: Dict) -> Dict:
    base_path = _make_report_path(report["started_at_dt"])
    public_report = dict(report)
    public_report.pop("started_at_dt", None)
    json_path = base_path.with_suffix(".json")
    md_path = base_path.with_suffix(".md")

    json_path.write_text(
        json.dumps(public_report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_path.write_text(_format_generation_report_markdown(public_report), encoding="utf-8")
    return {
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }


def _format_generation_report_markdown(report: Dict) -> str:
    summary = report.get("summary", {})
    shutdown = report.get("shutdown", {})
    lines = [
        "# Vi-TTS Studio Report",
        "",
        f"- Trạng thái: {report.get('status')}",
        f"- Bắt đầu: {report.get('started_at')}",
        f"- Kết thúc: {report.get('ended_at')}",
        f"- Thời lượng xử lý: {report.get('duration_seconds')} giây",
        f"- Model: {report.get('tts_model_label')} ({report.get('tts_model_id')})",
        f"- Voice mode: {report.get('voice_mode')}",
        f"- Timing mode: {report.get('timing_mode')}",
        f"- Số file xử lý: {summary.get('processed_files', 0)}",
        f"- Số file bỏ qua vì đã TTS: {summary.get('skipped_completed_files', 0)}",
        f"- Số câu đã tạo: {summary.get('generated_sentences', 0)}",
        f"- Số lỗi: {summary.get('failed_items', 0)}",
        f"- Tự động tắt máy: {'Có' if shutdown.get('enabled') else 'Không'}",
        f"- Thời điểm tắt máy dự kiến: {shutdown.get('scheduled_at') or 'Không có'}",
        "",
        "## File đã xử lý",
    ]

    files = report.get("files", [])
    if files:
        for item in files:
            lines.extend([
                f"- `{item.get('relative_path') or item.get('path')}`",
                f"  - Câu hợp lệ: {item.get('entry_count', 0)}",
                f"  - Câu đã tạo: {item.get('generated_count', 0)}",
                f"  - Output: `{item.get('output_path') or ''}`",
            ])
    else:
        lines.append("- Không có file nào cần xử lý.")

    lines.extend(["", "## File đã bỏ qua"])
    skipped = report.get("skipped_files", [])
    if skipped:
        for item in skipped:
            lines.append(f"- `{item.get('relative_path') or item.get('path')}` -> `{item.get('output_path')}`")
    else:
        lines.append("- Không có.")

    errors = report.get("errors", [])
    if errors:
        lines.extend(["", "## Lỗi"])
        lines.extend(f"- {error}" for error in errors)

    return "\n".join(lines) + "\n"


# â”€â”€â”€ Routes: Frontend â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/")
def index():
    return send_from_directory(str(FRONTEND_DIR), "index.html")

@app.route("/<path:filename>")
def static_files(filename):
    return send_from_directory(str(FRONTEND_DIR), filename)


# â”€â”€â”€ Routes: Health â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/health", methods=["GET"])
def health():
    status = tts_engine.get_status()
    status.update({
        "status"      : "ok",
        "model_loaded": tts_engine.is_loaded,
        "python_executable": sys.executable,
    })
    return jsonify(status)


# â”€â”€â”€ Routes: Folder Management â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/folders", methods=["GET"])
def get_folders():
    return jsonify({"folders": state.source_folders})


@app.route("/api/folders", methods=["POST"])
def add_folder():
    """ThÃªm má»™t thÆ° má»¥c nguá»“n vÃ o danh sÃ¡ch."""
    data = request.get_json(force=True) or {}
    raw_path = data.get("path", "").strip()

    if not raw_path:
        return jsonify({"error": "TrÆ°á»ng 'path' khÃ´ng Ä‘Æ°á»£c Ä‘á»ƒ trá»‘ng."}), 400

    check = validate_folder(raw_path)
    if not check["valid"]:
        return jsonify({"error": check["error"]}), 400

    resolved = check["resolved"]
    if resolved not in state.source_folders:
        state.source_folders.append(resolved)
        logger.info(f"ThÃªm folder: {resolved}")

    return jsonify({"folders": state.source_folders, "added": resolved})


@app.route("/api/folders/<int:idx>", methods=["DELETE"])
def remove_folder(idx: int):
    """XoÃ¡ thÆ° má»¥c nguá»“n theo index."""
    if not (0 <= idx < len(state.source_folders)):
        return jsonify({"error": "Index khÃ´ng há»£p lá»‡."}), 400

    removed = state.source_folders.pop(idx)
    # XoÃ¡ cÃ¡c file Ä‘Ã£ scan tá»« thÆ° má»¥c Ä‘Ã³
    state.scanned_files = [
        f for f in state.scanned_files
        if not f["path"].startswith(removed)
    ]
    logger.info(f"ÄÃ£ xoÃ¡ folder: {removed}")
    return jsonify({"folders": state.source_folders, "removed": removed})


# â”€â”€â”€ Routes: File Scanning â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/scan", methods=["POST"])
def scan_folders():
    """QuÃ©t táº¥t cáº£ thÆ° má»¥c nguá»“n, tÃ¬m file .srt."""
    if not state.source_folders:
        return jsonify({"error": "ChÆ°a cÃ³ thÆ° má»¥c nÃ o Ä‘Æ°á»£c thÃªm."}), 400

    all_files : List[Dict] = []
    errors    : List[Dict] = []
    seen_paths = set()

    for folder in state.source_folders:
        try:
            files = scan_for_srt_files(folder)
            for f in files:
                if f["path"] not in seen_paths:
                    all_files.append(_enrich_scanned_file(f))
                    seen_paths.add(f["path"])
        except Exception as e:
            errors.append({"folder": folder, "error": str(e)})
            logger.warning(f"Lá»—i quÃ©t '{folder}': {e}")

    state.scanned_files = all_files
    logger.info(f"QuÃ©t xong: {len(all_files)} file .srt")
    if state.shutdown_after_done:
        _refresh_shutdown_plan(parallel_files=state.get_shutdown_plan().get("parallel_files"))

    return jsonify({
        "files" : state.scanned_files,
        "count" : len(state.scanned_files),
        "errors": errors,
    })


@app.route("/api/files", methods=["GET"])
def get_files():
    """Tráº£ vá» danh sÃ¡ch file .srt Ä‘Ã£ scan."""
    return jsonify({
        "files": state.scanned_files,
        "count": len(state.scanned_files),
    })


@app.route("/api/estimate", methods=["POST"])
def estimate_generation():
    data = request.get_json(force=True) or {}
    selected_paths = data.get("paths")
    parallel_files = _resolve_parallel_files(data.get("parallel_files"))

    if selected_paths is None:
        files = list(state.scanned_files)
    else:
        path_set = set(selected_paths)
        files = [item for item in state.scanned_files if item["path"] in path_set]

    return jsonify(estimate_work(
        files=files,
        reports_dir=config.REPORTS_DIR,
        model_id=config.ACTIVE_TTS_MODEL,
        voice_mode=config.VOICE_MODE,
        parallel_files=parallel_files,
    ))


@app.route("/api/files/preview", methods=["POST"])
def preview_file():
    """Preview cÃ¡c entry Ä‘Ã£ parse cá»§a má»™t file .srt (tá»‘i Ä‘a PREVIEW_LIMIT cÃ¢u)."""
    data     = request.get_json(force=True) or {}
    srt_path = data.get("path", "").strip()

    if not srt_path or not os.path.isfile(srt_path):
        return jsonify({"error": "File khÃ´ng tá»“n táº¡i."}), 404

    try:
        result = parse_srt(srt_path)
        preview_entries = [
            {
                "srt_index": e.srt_index,
                "seq"      : e.seq,
                "start"    : e.start_str,
                "end"      : e.end_str,
                "text"     : e.text,
            }
            for e in result.entries[:config.PREVIEW_LIMIT]
        ]
        return jsonify({
            "path"         : srt_path,
            "total_entries": result.entry_count,
            "skipped_music": result.skipped_music,
            "encoding"     : result.encoding,
            "entries"      : preview_entries,
            "preview_limit": config.PREVIEW_LIMIT,
        })
    except Exception as e:
        logger.exception(f"Lá»—i preview '{srt_path}': {e}")
        return jsonify({"error": str(e)}), 500


# â”€â”€â”€ Routes: Model â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/model/status", methods=["GET"])
def model_status():
    status = tts_engine.get_status()
    status["loading"] = _is_model_loading()
    return jsonify(status)


@app.route("/api/model/load", methods=["POST"])
def load_model():
    """Load Vi-F5-TTS model (náº¿u chÆ°a load)."""
    status = _start_model_load_background("api")
    return jsonify({"status": status})


@app.route("/api/tts-models", methods=["GET"])
def get_tts_models():
    return jsonify({
        "active_model": config.ACTIVE_TTS_MODEL,
        "models": config.list_tts_models(),
    })


@app.route("/api/tts-models", methods=["POST"])
def set_tts_model():
    if state.generation_running:
        return jsonify({"error": "KhÃ´ng thá»ƒ Ä‘á»•i model TTS khi Ä‘ang generate."}), 409
    if _is_model_loading():
        return jsonify({"error": "KhÃ´ng thá»ƒ Ä‘á»•i model TTS khi model Ä‘ang load."}), 409

    data = request.get_json(force=True) or {}
    model_id = str(data.get("model_id", "")).strip()
    model_info = config.get_tts_model(model_id)
    if model_info["id"] != model_id:
        return jsonify({"error": "model_id khÃ´ng há»£p lá»‡."}), 400
    if not model_info.get("available"):
        return jsonify({"error": f"{model_info['label']} chÆ°a kháº£ dá»¥ng: {model_info['description']}"}), 400

    if config.ACTIVE_TTS_MODEL != model_id:
        config.ACTIVE_TTS_MODEL = model_id
        tts_engine.unload()
        state.log(f"ÄÃ£ chá»n model TTS: {model_info['label']}.", "info")
        if state.shutdown_after_done:
            _refresh_shutdown_plan()

    return jsonify({
        "active_model": config.ACTIVE_TTS_MODEL,
        "models": config.list_tts_models(),
        "status": tts_engine.get_status(),
    })


@app.route("/api/voice-mode", methods=["GET"])
def get_voice_mode():
    return jsonify({
        "voice_mode": config.VOICE_MODE,
        "modes": [
            {
                "value": "fast",
                "label": "Fast",
                "description": f"DÃ¹ng reference máº·c Ä‘á»‹nh, nfe_step={config.NFE_STEP}, Æ°u tiÃªn tá»‘c Ä‘á»™.",
            },
            {
                "value": "quality",
                "label": "Quality",
                "description": f"DÃ¹ng reference Ä‘ang cáº¥u hÃ¬nh, nfe_step={config.QUALITY_NFE_STEP}, cháº­m hÆ¡n khoáº£ng 50%.",
            },
        ],
    })


@app.route("/api/voice-mode", methods=["POST"])
def set_voice_mode():
    if state.generation_running:
        return jsonify({"error": "KhÃ´ng thá»ƒ Ä‘á»•i cháº¿ Ä‘á»™ voice khi Ä‘ang generate."}), 409

    data = request.get_json(force=True) or {}
    mode = str(data.get("voice_mode", "")).strip().lower()
    if mode not in {"fast", "quality"}:
        return jsonify({"error": "voice_mode khÃ´ng há»£p lá»‡. Chá»n 'fast' hoáº·c 'quality'."}), 400

    config.VOICE_MODE = mode
    logger.info("ÄÃ£ Ä‘á»•i voice mode: %s", mode)
    if state.shutdown_after_done:
        _refresh_shutdown_plan()
    return jsonify({"voice_mode": config.VOICE_MODE})


@app.route("/api/timing-mode", methods=["GET"])
def get_timing_mode():
    return jsonify({
        "timing_mode": config.TIMING_MODE,
        "auto_fit_max_speed": config.AUTO_FIT_MAX_SPEED,
        "auto_fit_max_gap_seconds": config.AUTO_FIT_MAX_GAP_SECONDS,
        "tail_silence_seconds": config.TAIL_SILENCE_SECONDS,
        "modes": [
            {
                "value": "auto_fit",
                "label": "Auto Fit",
                "description": "TÄƒng tá»‘c cÃ¢u dÃ i tá»‘i Ä‘a 1.45x; náº¿u váº«n tráº¡n timestamp thÃ¬ giá»¯ Ä‘á»§ cÃ¢u vÃ  Ä‘áº©y cÃ¢u sau lÃ¹i tá»‘i Ä‘a 0.2s gap.",
            },
            {
                "value": "dynamic_shift",
                "label": "Shift",
                "description": "KhÃ´ng cáº¯t cÃ¢u dÃ i; Ä‘áº©y cÃ¢u sau lÃ¹i Ä‘á»ƒ trÃ¡nh overlap.",
            },
            {
                "value": "fixed_duration",
                "label": "Fixed duration",
                "description": "Giá»¯ timestamp SRT gá»‘c vÃ  trim audio dÃ i hÆ¡n thá»i lÆ°á»£ng subtitle.",
            },
        ],
    })


@app.route("/api/timing-mode", methods=["POST"])
def set_timing_mode():
    if state.generation_running:
        return jsonify({"error": "KhÃ´ng thá»ƒ Ä‘á»•i timing mode khi Ä‘ang generate."}), 409

    data = request.get_json(force=True) or {}
    mode = str(data.get("timing_mode", "")).strip().lower()
    if mode not in config.VALID_TIMING_MODES:
        return jsonify({"error": "timing_mode khÃ´ng há»£p lá»‡. Chá»n 'auto_fit', 'dynamic_shift' hoáº·c 'fixed_duration'."}), 400

    config.TIMING_MODE = mode
    logger.info("ÄÃ£ Ä‘á»•i timing mode: %s", mode)
    return jsonify({
        "timing_mode": config.TIMING_MODE,
        "auto_fit_max_speed": config.AUTO_FIT_MAX_SPEED,
        "auto_fit_max_gap_seconds": config.AUTO_FIT_MAX_GAP_SECONDS,
        "tail_silence_seconds": config.TAIL_SILENCE_SECONDS,
    })


# â”€â”€â”€ Routes: SRT Parser â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/srt/backend", methods=["GET"])
def srt_backend():
    """Tráº£ vá» thÃ´ng tin backend SRT parser Ä‘ang dÃ¹ng (cpp hoáº·c python)."""
    from srt_processor import _BACKEND, _find_dll_path
    dll = _find_dll_path()
    return jsonify({
        "backend"    : _BACKEND,
        "dll_found"  : dll is not None,
        "dll_path"   : str(dll) if dll else None,
    })


@app.route("/api/srt/reload-lib", methods=["POST"])
def reload_srt_lib():
    """
    Thá»­ load láº¡i C++ SRT parser DLL.
    Gá»i sau khi Ä‘Ã£ build vÃ  copy srt_parser.dll vÃ o backend/.
    """
    ok = reload_cpp_lib()
    from srt_processor import _BACKEND
    return jsonify({
        "status" : "cpp" if ok else "python",
        "message": "C++ DLL loaded!" if ok else "DLL khÃ´ng tÃ¬m tháº¥y, váº«n dÃ¹ng Python parser.",
    })


# â”€â”€â”€ Routes: Reference Audio â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/reference", methods=["GET"])
def get_reference():
    return jsonify({
        "ref_audio": config.DEFAULT_REF_AUDIO,
        "ref_text" : config.DEFAULT_REF_TEXT,
        "exists"   : os.path.isfile(config.DEFAULT_REF_AUDIO),
        "voice_mode": config.VOICE_MODE,
    })


@app.route("/api/reference", methods=["POST"])
def set_reference():
    """Cáº­p nháº­t Ä‘Æ°á»ng dáº«n reference audio vÃ  transcript."""
    data      = request.get_json(force=True) or {}
    ref_audio = data.get("ref_audio", "").strip()
    ref_text  = data.get("ref_text",  "").strip()

    if ref_audio:
        if not os.path.isfile(ref_audio):
            return jsonify({"error": f"File khÃ´ng tá»“n táº¡i: {ref_audio}"}), 404
        config.DEFAULT_REF_AUDIO = ref_audio

    if ref_text:
        config.DEFAULT_REF_TEXT = ref_text

    return jsonify({
        "ref_audio": config.DEFAULT_REF_AUDIO,
        "ref_text" : config.DEFAULT_REF_TEXT,
        "exists"   : os.path.isfile(config.DEFAULT_REF_AUDIO),
        "voice_mode": config.VOICE_MODE,
    })


# â”€â”€â”€ Routes: TTS Test â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/test-tts", methods=["POST"])
def test_tts():
    """
    Tá»•ng há»£p má»™t cÃ¢u thá»­ nghiá»‡m vÃ  tráº£ vá» Ä‘Æ°á»ng dáº«n file WAV.
    DÃ¹ng Ä‘á»ƒ kiá»ƒm tra model vÃ  reference audio trÆ°á»›c khi cháº¡y batch.
    """
    if not tts_engine.is_loaded:
        return jsonify({"error": "Model chÆ°a Ä‘Æ°á»£c load."}), 400

    data      = request.get_json(force=True) or {}
    text      = data.get("text", "").strip()
    ref_audio = data.get("ref_audio") or None
    ref_text  = data.get("ref_text")  or None

    if not text:
        return jsonify({"error": "TrÆ°á»ng 'text' khÃ´ng Ä‘Æ°á»£c Ä‘á»ƒ trá»‘ng."}), 400

    try:
        audio, sr   = tts_engine.synthesize(text, ref_audio, ref_text)
        output_path = Path(__file__).parent / "test_output.wav"
        tts_engine.save_wav(audio, sr, str(output_path))

        return jsonify({
            "status"     : "ok",
            "output_path": str(output_path),
            "duration_s" : round(len(audio) / sr, 2),
            "sample_rate": sr,
        })
    except Exception as e:
        logger.exception(f"Test TTS tháº¥t báº¡i: {e}")
        return jsonify({"error": str(e)}), 500


# â”€â”€â”€ Routes: TTS Generation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/api/generate", methods=["POST"])
def start_generation():
    """
    Báº¯t Ä‘áº§u quÃ¡ trÃ¬nh táº¡o TTS batch cho danh sÃ¡ch file .srt.
    Body JSON (tÃ¹y chá»n):
        paths     : list[str]  â€” danh sÃ¡ch file .srt cá»¥ thá»ƒ (null = xá»­ lÃ½ táº¥t cáº£)
        ref_audio : str        â€” override reference audio
        ref_text  : str        â€” override reference text
    """
    if state.generation_running:
        return jsonify({"error": "Äang cÃ³ tiáº¿n trÃ¬nh cháº¡y. Dá»«ng trÆ°á»›c khi báº¯t Ä‘áº§u láº¡i."}), 409

    data           = request.get_json(force=True) or {}
    selected_paths = data.get("paths")    # None = táº¥t cáº£
    ref_audio      = data.get("ref_audio") or None
    ref_text       = data.get("ref_text")  or None
    shutdown_after_done = bool(data.get("shutdown_after_done", state.shutdown_after_done))
    parallel_files = _resolve_parallel_files(data.get("parallel_files"))

    if not state.scanned_files:
        return jsonify({"error": "Khong co file nao de xu ly. Hay scan folder truoc."}), 400

    if shutdown_after_done:
        state.shutdown_after_done = True
        if data.get("target_time"):
            _refresh_shutdown_plan(data.get("target_time"), parallel_files)
        elif not state.get_shutdown_plan().get("enabled"):
            _refresh_shutdown_plan(parallel_files=parallel_files)
        files_to_process = list(state.scanned_files)
    elif selected_paths:
        path_set = set(selected_paths)
        files_to_process = [f for f in state.scanned_files if f["path"] in path_set]
    else:
        files_to_process = list(state.scanned_files)

    if not files_to_process:
        return jsonify({"error": "KhÃ´ng cÃ³ file nÃ o Ä‘á»ƒ xá»­ lÃ½. HÃ£y scan folder trÆ°á»›c."}), 400

    skipped_completed = [f for f in files_to_process if _is_srt_completed(f["path"])]
    files_to_process = [
        f for f in files_to_process
        if not _is_srt_completed(f["path"])
        and not f.get("scan_error")
        and int(f.get("pending_entries") or 0) > 0
    ]

    planned_paths = set(state.get_shutdown_plan().get("planned_paths", [])) if shutdown_after_done else {
        item["path"] for item in files_to_process
    }
    if planned_paths and not tts_engine.is_loaded:
        return jsonify({"error": "Model chÆ°a Ä‘Æ°á»£c load. Gá»i /api/model/load trÆ°á»›c."}), 400

    # Khá»Ÿi táº¡o state
    _cancel_shutdown_countdown()
    state.stop_event.clear()
    state.shutdown_after_done = shutdown_after_done
    state.reset_generation_terminal_paths()
    state.reset_progress()
    state.update_progress(
        status="generating",
        files_total=len(planned_paths),
        total_skipped=len(skipped_completed),
        parallel_files=parallel_files,
    )
    state.generation_running = True
    if shutdown_after_done:
        _refresh_shutdown_plan(parallel_files=parallel_files)
    inference_limit = tts_engine.configure_parallelism(parallel_files)
    logger.info("Parallel files=%s, inference concurrency=%s", parallel_files, inference_limit)

    # Cháº¡y trong thread riÃªng Ä‘á»ƒ khÃ´ng block HTTP response
    t = threading.Thread(
        target = _generation_worker,
        args   = (files_to_process, ref_audio, ref_text, skipped_completed, parallel_files),
        daemon = True,
        name   = "TTS-GenerationWorker",
    )
    state.generation_thread = t
    t.start()

    logger.info(
        "Báº¯t Ä‘áº§u generation: %s file .srt, skip %s file Ä‘Ã£ hoÃ n thÃ nh",
        len(files_to_process),
        len(skipped_completed),
    )
    return jsonify({
        "status": "started",
        "files_count": len(planned_paths),
        "skipped_completed": len(skipped_completed),
        "shutdown_after_done": state.shutdown_after_done,
        "parallel_files": parallel_files,
        "shutdown": state.shutdown_snapshot(),
    })


@app.route("/api/generate/stop", methods=["POST"])
def stop_generation():
    """YÃªu cáº§u dá»«ng generation sau cÃ¢u hiá»‡n táº¡i."""
    if not state.generation_running:
        return jsonify({"status": "not_running"})

    state.stop_event.set()
    if state.shutdown_after_done:
        _disable_shutdown_schedule()
    state.log("Da yeu cau dung. Cac file dang chay se hoan tat truoc khi dung.", "warning")
    _push_progress()
    return jsonify({"status": "stop_requested"})


@app.route("/api/generate/status", methods=["GET"])
def generation_status():
    """Láº¥y tráº¡ng thÃ¡i hiá»‡n táº¡i cá»§a tiáº¿n trÃ¬nh generation (REST polling fallback)."""
    return jsonify(state.snapshot())


@app.route("/api/shutdown/status", methods=["GET"])
def shutdown_status():
    return jsonify(state.shutdown_snapshot())


@app.route("/api/shutdown/plan", methods=["POST"])
def set_shutdown_plan():
    data = request.get_json(force=True) or {}
    enabled = bool(data.get("enabled"))
    if not enabled:
        return jsonify(_disable_shutdown_schedule(log_message=True))

    target_time = str(data.get("target_time") or "").strip()
    if not target_time:
        return jsonify({"error": "target_time la bat buoc khi bat lich tat may."}), 400
    state.shutdown_after_done = True
    try:
        plan = _refresh_shutdown_plan(target_time, data.get("parallel_files"))
    except ValueError as exc:
        state.shutdown_after_done = False
        return jsonify({"error": str(exc)}), 400
    state.log(f"Da lap lich tat may luc {target_time}.", "accent")
    return jsonify(plan)


@app.route("/api/shutdown/settings", methods=["POST"])
def set_shutdown_settings():
    data = request.get_json(force=True) or {}
    enabled = bool(data.get("shutdown_after_done"))
    if not enabled:
        return jsonify(_disable_shutdown_schedule(log_message=True))
    state.shutdown_after_done = True
    target_time = str(data.get("target_time") or state.shutdown_target_time or "").strip() or None
    return jsonify(_refresh_shutdown_plan(target_time, data.get("parallel_files")))


@app.route("/api/shutdown/cancel", methods=["POST"])
def cancel_shutdown():
    snapshot = _disable_shutdown_schedule(log_message=True)
    return jsonify({
        "status": "cancelled",
        "shutdown": snapshot,
    })


# â”€â”€â”€ Background Worker â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _new_file_report(srt_info: Dict, started_at: datetime) -> Dict:
    srt_name = srt_info["name"]
    return {
        "path": srt_info["path"],
        "relative_path": srt_info.get("relative_path") or srt_name,
        "name": srt_name,
        "status": "processing",
        "started_at": started_at.isoformat(timespec="seconds"),
        "ended_at": None,
        "entry_count": 0,
        "generated_count": 0,
        "failed_count": 0,
        "skipped_music": 0,
        "output_path": "",
        "merge": None,
        "errors": [],
    }


def _increment_generation_totals(shared_counts: Dict, counts_lock: threading.Lock, generated: int = 0, failed: int = 0):
    with counts_lock:
        shared_counts["generated"] += generated
        shared_counts["failed"] += failed
        state.update_progress(
            total_generated=shared_counts["generated"],
            total_failed=shared_counts["failed"],
        )


def _cleanup_partial_outputs(srt_path: str, entries=None) -> Dict:
    removed = 0
    errors = []
    paths = []
    if entries is not None:
        paths.extend(get_output_path(srt_path, entry.seq) for entry in entries)
    else:
        srt = Path(srt_path)
        output_dir = get_merged_output_path(srt_path).parent
        paths.extend(output_dir.glob(f"{srt.stem}_*.wav"))
    paths.append(get_merged_output_path(srt_path))

    seen = set()
    for path in paths:
        path = Path(path)
        if path in seen:
            continue
        seen.add(path)
        try:
            if path.exists():
                path.unlink()
                removed += 1
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return {"removed": removed, "errors": errors}


def _process_srt_file(
    file_idx: int,
    total_files: int,
    srt_info: Dict,
    ref_audio: Optional[str],
    ref_text: Optional[str],
    shared_counts: Dict,
    counts_lock: threading.Lock,
) -> Dict:
    srt_path = srt_info["path"]
    srt_name = srt_info["name"]
    file_started_at = _now_local()
    file_generated = 0
    file_failed = 0
    file_report = _new_file_report(srt_info, file_started_at)
    prefix = f"[{srt_name}]"

    state.set_active_file(
        srt_path,
        name=srt_name,
        relative_path=srt_info.get("relative_path") or srt_name,
        seq=0,
        total_entries=0,
        generated_count=0,
        failed_count=0,
        status="parsing",
    )
    state.log(f"{prefix} File {file_idx + 1}/{total_files}: dang xu ly {srt_info.get('relative_path') or srt_name}")
    _push_progress()

    try:
        result = parse_srt(srt_path)
    except Exception as e:
        msg = f"{prefix} Khong parse duoc: {e}"
        state.add_error(msg)
        state.log(msg, "error")
        file_report["status"] = "parse_error"
        file_report["errors"].append(msg)
        file_report["ended_at"] = _now_local().isoformat(timespec="seconds")
        state.remove_active_file(srt_path)
        _push_progress()
        return file_report

    if result.entry_count == 0:
        state.log(f"{prefix} Khong co cau hop le.", "warning")
        file_report.update({
            "status": "empty",
            "entry_count": 0,
            "skipped_music": result.skipped_music,
            "ended_at": _now_local().isoformat(timespec="seconds"),
        })
        state.remove_active_file(srt_path)
        _push_progress()
        return file_report

    file_report["entry_count"] = result.entry_count
    file_report["skipped_music"] = result.skipped_music
    state.set_active_file(
        srt_path,
        seq=0,
        total_entries=result.entry_count,
        generated_count=0,
        failed_count=0,
        status="generating",
    )
    state.log(f"{prefix} {result.entry_count} cau, bo qua {result.skipped_music} music marker")
    _push_progress()

    auto_fit_count = 0
    max_speed_factor = 1.0
    propagated_shift_count = 0
    max_propagated_shift_ms = 0
    overflow_count = 0
    max_overflow_ms = 0
    auto_fit_placements: Dict[int, Dict] = {}
    propagated_start_ms: Optional[int] = None
    auto_fit_gap_ms = int(round(config.AUTO_FIT_MAX_GAP_SECONDS * 1000))

    for entry in result.entries:
        state.set_active_file(
            srt_path,
            seq=entry.seq,
            total_entries=result.entry_count,
            generated_count=file_generated,
            failed_count=file_failed,
            status="generating",
        )
        preview = entry.text[:55] + "..." if len(entry.text) > 55 else entry.text
        state.log(f"{prefix} [{entry.seq:03d}/{result.entry_count:03d}] {preview}")
        _push_progress()

        output_path = get_output_path(srt_path, entry.seq)

        try:
            audio, sr = tts_engine.synthesize(
                text=entry.text,
                ref_audio=ref_audio,
                ref_text=ref_text,
                duration_s=(entry.duration_ms / 1000.0) if config.TIMING_MODE == "fixed_duration" else None,
            )
            if config.TIMING_MODE == "auto_fit":
                original_duration_ms = int(round((len(audio) / float(sr)) * 1000.0)) if sr else 0
                actual_start_ms = entry.start_ms
                if propagated_start_ms is not None:
                    actual_start_ms = max(entry.start_ms, propagated_start_ms)
                shift_ms = max(0, actual_start_ms - entry.start_ms)
                available_s = (entry.end_ms - actual_start_ms) / 1000.0
                audio, fit_info = tts_engine.fit_audio_to_duration(
                    audio,
                    sr,
                    available_s,
                    trim_over_cap=False,
                )
                final_duration_ms = int(round((len(audio) / float(sr)) * 1000.0)) if sr else 0
                actual_end_ms = actual_start_ms + final_duration_ms
                overflow_ms = max(0, actual_end_ms - entry.end_ms)

                auto_fit_placements[entry.seq] = {
                    "seq": entry.seq,
                    "srt_start_ms": entry.start_ms,
                    "srt_end_ms": entry.end_ms,
                    "original_duration_s": round(original_duration_ms / 1000.0, 3),
                    "final_duration_s": round(final_duration_ms / 1000.0, 3),
                    "actual_start_ms": actual_start_ms,
                    "actual_end_ms": actual_end_ms,
                    "available_duration_s": round(max(0.0, available_s), 3),
                    "speed_factor": fit_info.get("speed_factor", 1.0),
                    "effective_speed_factor": fit_info.get("effective_speed_factor", 1.0),
                    "fit_applied": bool(fit_info.get("applied")),
                    "shift_ms": shift_ms,
                    "overflow_ms": overflow_ms,
                    "method": fit_info.get("method", "none"),
                }

                if fit_info["applied"]:
                    auto_fit_count += 1
                    max_speed_factor = max(max_speed_factor, float(fit_info["effective_speed_factor"]))
                if shift_ms > 0:
                    propagated_shift_count += 1
                    max_propagated_shift_ms = max(max_propagated_shift_ms, shift_ms)
                if overflow_ms > 0:
                    overflow_count += 1
                    max_overflow_ms = max(max_overflow_ms, overflow_ms)
                    propagated_start_ms = actual_end_ms + auto_fit_gap_ms
                else:
                    propagated_start_ms = None

                if fit_info["applied"] or shift_ms > 0 or overflow_ms > 0:
                    state.log(
                        f"{prefix} Auto-fit {fit_info['original_duration_s']}s -> "
                        f"{fit_info.get('final_duration_s', 0)}s, "
                        f"speed {fit_info['effective_speed_factor']}x, "
                        f"shift {shift_ms}ms, overflow {overflow_ms}ms "
                        f"({fit_info['method']})",
                        "warning" if overflow_ms else "accent",
                    )
            tts_engine.save_wav(audio, sr, str(output_path))

            duration = round(len(audio) / sr, 2)
            state.log(f"{prefix} OK {output_path.name} ({duration}s)")
            file_generated += 1
            _increment_generation_totals(shared_counts, counts_lock, generated=1)

        except Exception as e:
            msg = f"{prefix} Loi cau {entry.seq}: {e}"
            if _is_cuda_oom(e):
                msg = f"{msg}. CUDA OOM: giam TTS_PARALLEL_FILES xuong 1 neu loi lap lai."
            elif _is_model_runtime_error(e):
                msg = (
                    f"{msg}. Model runtime/thread-safety error: VieNeu inference da duoc serialize; "
                    "neu loi lap lai hay giam TTS_PARALLEL_FILES xuong 1."
                )
            state.add_error(msg)
            state.log(msg, "error")
            file_failed += 1
            file_report["errors"].append(msg)
            _increment_generation_totals(shared_counts, counts_lock, failed=1)

        state.set_active_file(
            srt_path,
            seq=entry.seq,
            total_entries=result.entry_count,
            generated_count=file_generated,
            failed_count=file_failed,
            status="generating",
        )
        _push_progress()

    if file_failed == 0:
        try:
            state.set_active_file(srt_path, status="merging")
            _push_progress()
            merge_info = merge_srt_audio(
                srt_path,
                result.entries,
                placements=auto_fit_placements if config.TIMING_MODE == "auto_fit" else None,
            )
            if merge_info.get("missing_count"):
                raise RuntimeError(f"Thieu {merge_info['missing_count']} WAV cau khi ghep.")
            merged_path = Path(merge_info.get("output_path") or "")
            if not merged_path.is_file() or merged_path.stat().st_size <= 0:
                raise RuntimeError("File full audio khong duoc tao hop le.")
            merge_info["auto_fit_count"] = max(auto_fit_count, int(merge_info.get("auto_fit_count") or 0))
            merge_info["max_speed_factor"] = max(round(max_speed_factor, 3), float(merge_info.get("max_speed_factor") or 1.0))
            merge_info["propagated_shift_count"] = max(propagated_shift_count, int(merge_info.get("propagated_shift_count") or 0))
            merge_info["max_propagated_shift_ms"] = max(max_propagated_shift_ms, int(merge_info.get("max_propagated_shift_ms") or 0))
            merge_info["overflow_count"] = max(overflow_count, int(merge_info.get("overflow_count") or 0))
            merge_info["max_overflow_ms"] = max(max_overflow_ms, int(merge_info.get("max_overflow_ms") or 0))
            state.log(f"{prefix} Ghep full audio: {Path(merge_info['output_path']).name} ({merge_info['duration_s']}s)")
            file_report["output_path"] = merge_info.get("output_path", "")
            file_report["merge"] = merge_info
            if config.TIMING_MODE == "auto_fit" and (
                merge_info["auto_fit_count"]
                or merge_info["propagated_shift_count"]
                or merge_info["overflow_count"]
            ):
                state.log(
                    f"{prefix} Auto-fit {merge_info['auto_fit_count']} cau, "
                    f"max speed {merge_info['max_speed_factor']}x, "
                    f"shift {merge_info['propagated_shift_count']} cau "
                    f"(max {merge_info['max_propagated_shift_ms']}ms), "
                    f"overflow {merge_info['overflow_count']} cau "
                    f"(max {merge_info['max_overflow_ms']}ms).",
                    "warning" if merge_info["overflow_count"] else "accent",
                )
            if merge_info["deleted_count"]:
                state.log(f"{prefix} Da xoa {merge_info['deleted_count']} WAV cau nho.")
            if merge_info["delete_error_count"]:
                state.log(f"{prefix} Khong xoa duoc {merge_info['delete_error_count']} WAV cau nho.", "warning")
            if merge_info["missing_count"]:
                state.log(f"{prefix} Thieu {merge_info['missing_count']} WAV cau khi ghep.", "warning")
            if merge_info["trimmed_count"]:
                state.log(f"{prefix} Trim {merge_info['trimmed_count']} cau dai hon timestamp.", "warning")
            if merge_info.get("shifted_count"):
                state.log(
                    f"{prefix} Da dich {merge_info['shifted_count']} cau, "
                    f"max shift {merge_info.get('max_shift_ms', 0)}ms.",
                    "warning",
                )
        except Exception as e:
            msg = f"{prefix} Loi ghep full audio: {e}"
            state.add_error(msg)
            state.log(msg, "error")
            file_failed += 1
            file_report["errors"].append(msg)
            _increment_generation_totals(shared_counts, counts_lock, failed=1)
            cleanup = _cleanup_partial_outputs(srt_path, result.entries)
            state.log(f"{prefix} Da xoa {cleanup['removed']} output tam sau loi.", "warning")
            if file_generated:
                _increment_generation_totals(shared_counts, counts_lock, generated=-file_generated)
                file_generated = 0
            for cleanup_error in cleanup["errors"]:
                state.log(f"{prefix} Khong xoa duoc output tam: {cleanup_error}", "error")
    else:
        cleanup = _cleanup_partial_outputs(srt_path, result.entries)
        state.log(f"{prefix} File co loi; da xoa {cleanup['removed']} output tam.", "warning")
        if file_generated:
            _increment_generation_totals(shared_counts, counts_lock, generated=-file_generated)
            file_generated = 0
        for cleanup_error in cleanup["errors"]:
            state.log(f"{prefix} Khong xoa duoc output tam: {cleanup_error}", "error")

    file_report["status"] = "error" if file_report["errors"] else "done"
    file_report["generated_count"] = file_generated
    file_report["failed_count"] = file_failed
    file_report["ended_at"] = _now_local().isoformat(timespec="seconds")
    state.remove_active_file(srt_path)
    state.log(f"{prefix} Xong: {file_report['status']}")
    _push_progress()
    return file_report


def _generation_worker(
    files     : List[Dict],
    ref_audio : Optional[str],
    ref_text  : Optional[str],
    skipped_completed: Optional[List[Dict]] = None,
    parallel_files: int = 1,
):
    """Run a bounded, deadline-aware queue without interrupting active files."""
    skipped_completed = skipped_completed or []
    parallel_files = _resolve_parallel_files(parallel_files)
    started_at = _now_local()
    file_reports: List[Dict] = []
    shared_counts = {"generated": 0, "failed": 0}
    counts_lock = threading.Lock()
    files_done = 0
    skipped_reports = [
        {
            "path": item.get("path"),
            "relative_path": item.get("relative_path") or item.get("name"),
            "output_path": str(get_merged_output_path(item.get("path", ""))),
            "reason": "completed_full_audio_exists",
        }
        for item in skipped_completed
    ]

    try:
        if skipped_reports:
            state.log(f"Bo qua {len(skipped_reports)} file da co full audio.", "accent")
            _push_progress()

        state.log(f"Chay song song toi da {parallel_files} file .srt.", "accent")
        _push_progress()
        submitted_paths = set()
        future_to_item = {}
        with ThreadPoolExecutor(max_workers=parallel_files, thread_name_prefix="TTS-SRT") as executor:
            while True:
                if state.shutdown_after_done:
                    plan = _refresh_shutdown_plan(parallel_files=parallel_files)
                    allowed_paths = set(plan.get("planned_paths", []))
                else:
                    allowed_paths = {item["path"] for item in files}

                if state.stop_event.is_set():
                    allowed_paths = set()

                while len(future_to_item) < parallel_files:
                    next_item = next(
                        (
                            (index, item)
                            for index, item in enumerate(files)
                            if item["path"] not in submitted_paths
                            and item["path"] in allowed_paths
                        ),
                        None,
                    )
                    if next_item is None:
                        break
                    file_idx, srt_info = next_item
                    submitted_paths.add(srt_info["path"])
                    future = executor.submit(
                        _process_srt_file,
                        file_idx,
                        len(files),
                        srt_info,
                        ref_audio,
                        ref_text,
                        shared_counts,
                        counts_lock,
                    )
                    future_to_item[future] = (file_idx, srt_info)

                if not future_to_item:
                    break

                completed_futures, _ = wait(
                    list(future_to_item),
                    timeout=1.0,
                    return_when=FIRST_COMPLETED,
                )
                if not completed_futures:
                    continue

                for future in completed_futures:
                    file_idx, srt_info = future_to_item.pop(future)
                    try:
                        file_report = future.result()
                    except Exception as exc:
                        msg = f"[{srt_info.get('name')}] Loi worker: {exc}"
                        logger.exception(msg)
                        state.add_error(msg)
                        state.log(msg, "error")
                        _increment_generation_totals(shared_counts, counts_lock, failed=1)
                        cleanup = _cleanup_partial_outputs(srt_info["path"])
                        state.log(
                            f"[{srt_info.get('name')}] Da xoa {cleanup['removed']} output tam sau loi worker.",
                            "warning",
                        )
                        file_report = _new_file_report(srt_info, started_at)
                        file_report.update({
                            "status": "error",
                            "ended_at": _now_local().isoformat(timespec="seconds"),
                            "failed_count": 1,
                            "errors": [msg],
                        })
                    file_reports.append(file_report)
                    state.add_generation_terminal_path(srt_info["path"])
                    files_done += 1
                    state.update_progress(files_done=files_done)
                    if state.shutdown_after_done:
                        _refresh_shutdown_plan(parallel_files=parallel_files)
                    _push_progress()

        final_status = "stopped" if state.stop_event.is_set() else "done"
        state.update_progress(status=final_status, active_files=[])
        ended_at = _now_local()
        shutdown_scheduled_at = None
        if final_status == "done" and state.shutdown_after_done:
            shutdown_scheduled_at = datetime.fromtimestamp(
                time.time() + DEFAULT_COUNTDOWN_SECONDS,
                tz=ended_at.tzinfo,
            ).isoformat(timespec="seconds")
        report = {
            "started_at_dt": started_at,
            "started_at": started_at.isoformat(timespec="seconds"),
            "ended_at": ended_at.isoformat(timespec="seconds"),
            "duration_seconds": round((ended_at - started_at).total_seconds(), 2),
            "status": final_status,
            "tts_model_id": config.ACTIVE_TTS_MODEL,
            "tts_model_label": config.get_tts_model()["label"],
            "voice_mode": config.VOICE_MODE,
            "timing_mode": config.TIMING_MODE,
            "parallel_files": parallel_files,
            "shutdown": {
                "enabled": bool(state.shutdown_after_done),
                "countdown_seconds": DEFAULT_COUNTDOWN_SECONDS if final_status == "done" and state.shutdown_after_done else 0,
                "scheduled_at": shutdown_scheduled_at,
                "target_at": state.shutdown_snapshot().get("target_at"),
            },
            "summary": {
                "processed_files": len(file_reports),
                "skipped_completed_files": len(skipped_reports),
                "generated_sentences": shared_counts["generated"],
                "failed_items": shared_counts["failed"],
            },
            "files": sorted(file_reports, key=lambda item: item.get("relative_path") or item.get("path") or ""),
            "skipped_files": skipped_reports,
            "errors": list(state.snapshot().get("errors", [])),
        }
        try:
            report_paths = _write_generation_report(report)
            state.log(f"Da tao bao cao: {Path(report_paths['markdown_path']).name}", "success")
            state.update_progress(report=report_paths)
        except Exception as report_exc:
            state.log(f"Khong the tao bao cao TTS: {report_exc}", "error")
        state.log(
            f"\nHoan tat ({final_status}). "
            f"Da tao: {shared_counts['generated']} cau, "
            f"Bo qua: {len(skipped_reports)}, Loi: {shared_counts['failed']}."
        )
        socketio.emit("generation_done", {
            "status": final_status,
            "generated": shared_counts["generated"],
            "failed": shared_counts["failed"],
        })
        if final_status == "done" and state.shutdown_after_done:
            _start_shutdown_countdown(DEFAULT_COUNTDOWN_SECONDS)

    except Exception as e:
        logger.exception(f"Loi nghiem trong trong generation worker: {e}")
        state.update_progress(status="error")
        state.add_error(str(e))
        socketio.emit("generation_done", {"status": "error", "error": str(e)})

    finally:
        state.generation_running = False
        state.update_progress(active_files=[], current_file="", current_seq=0, total_entries=0)
        _push_progress()


# â”€â”€â”€ Error Handlers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Endpoint khÃ´ng tá»“n táº¡i."}), 404

@app.errorhandler(500)
def internal_error(e):
    return jsonify({"error": "Lá»—i server ná»™i bá»™."}), 500


# â”€â”€â”€ Entry Point â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

if __name__ == "__main__":
    logger.info("=" * 60)
    logger.info("  Vi-TTS Studio â€” Local Web App")
    logger.info(f"  http://localhost:{config.PORT}")
    logger.info("=" * 60)

    _write_pid_file()
    _start_model_load_background("startup")

    try:
        socketio.run(
            app,
            host  = config.HOST,
            port  = config.PORT,
            debug = config.DEBUG,
            use_reloader = False,
        )
    finally:
        _cleanup_server_runtime()
