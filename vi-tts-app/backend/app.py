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
import logging
import signal
import threading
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
from audio_merger  import merge_srt_audio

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
            "errors"        : [],
            "log"           : [],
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

    def snapshot(self) -> Dict:
        """Tráº£ vá» báº£n copy cá»§a progress Ä‘á»ƒ gá»­i qua socket."""
        with self._lock:
            return dict(self.progress)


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
                    all_files.append(f)
                    seen_paths.add(f["path"])
        except Exception as e:
            errors.append({"folder": folder, "error": str(e)})
            logger.warning(f"Lá»—i quÃ©t '{folder}': {e}")

    state.scanned_files = all_files
    logger.info(f"QuÃ©t xong: {len(all_files)} file .srt")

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
    return jsonify({"voice_mode": config.VOICE_MODE})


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

    if not tts_engine.is_loaded:
        return jsonify({"error": "Model chÆ°a Ä‘Æ°á»£c load. Gá»i /api/model/load trÆ°á»›c."}), 400

    data           = request.get_json(force=True) or {}
    selected_paths = data.get("paths")    # None = táº¥t cáº£
    ref_audio      = data.get("ref_audio") or None
    ref_text       = data.get("ref_text")  or None

    # XÃ¡c Ä‘á»‹nh danh sÃ¡ch file cáº§n xá»­ lÃ½
    if selected_paths:
        path_set = set(selected_paths)
        files_to_process = [f for f in state.scanned_files if f["path"] in path_set]
    else:
        files_to_process = list(state.scanned_files)

    if not files_to_process:
        return jsonify({"error": "KhÃ´ng cÃ³ file nÃ o Ä‘á»ƒ xá»­ lÃ½. HÃ£y scan folder trÆ°á»›c."}), 400

    # Khá»Ÿi táº¡o state
    state.stop_event.clear()
    state.reset_progress()
    state.progress.update({
        "status"     : "generating",
        "files_total": len(files_to_process),
    })
    state.generation_running = True

    # Cháº¡y trong thread riÃªng Ä‘á»ƒ khÃ´ng block HTTP response
    t = threading.Thread(
        target = _generation_worker,
        args   = (files_to_process, ref_audio, ref_text),
        daemon = True,
        name   = "TTS-GenerationWorker",
    )
    state.generation_thread = t
    t.start()

    logger.info(f"Báº¯t Ä‘áº§u generation: {len(files_to_process)} file .srt")
    return jsonify({"status": "started", "files_count": len(files_to_process)})


@app.route("/api/generate/stop", methods=["POST"])
def stop_generation():
    """YÃªu cáº§u dá»«ng generation sau cÃ¢u hiá»‡n táº¡i."""
    if not state.generation_running:
        return jsonify({"status": "not_running"})

    state.stop_event.set()
    state.log("â¹ YÃªu cáº§u dá»«ng tá»« ngÆ°á»i dÃ¹ng. Äá»£i cÃ¢u hiá»‡n táº¡i xá»­ lÃ½ xong...", "warning")
    _push_progress()
    return jsonify({"status": "stop_requested"})


@app.route("/api/generate/status", methods=["GET"])
def generation_status():
    """Láº¥y tráº¡ng thÃ¡i hiá»‡n táº¡i cá»§a tiáº¿n trÃ¬nh generation (REST polling fallback)."""
    return jsonify(state.snapshot())


# â”€â”€â”€ Background Worker â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _generation_worker(
    files     : List[Dict],
    ref_audio : Optional[str],
    ref_text  : Optional[str],
):
    """
    Worker cháº¡y trong thread ná»n.
    Xá»­ lÃ½ tá»«ng file .srt â†’ parse â†’ TTS tá»«ng cÃ¢u â†’ lÆ°u WAV.
    Gá»­i progress qua WebSocket sau má»—i cÃ¢u.
    """
    total_generated = 0
    total_failed    = 0

    try:
        for file_idx, srt_info in enumerate(files):

            # â”€â”€ Kiá»ƒm tra stop â”€â”€
            if state.stop_event.is_set():
                state.log("â¹ ÄÃ£ dá»«ng theo yÃªu cáº§u.", "warning")
                break

            srt_path = srt_info["path"]
            srt_name = srt_info["name"]

            state.progress.update({
                "current_file"  : srt_name,
                "current_seq"   : 0,
                "total_entries" : 0,
            })
            state.log(f"ðŸ“‚ [{file_idx+1}/{len(files)}] Äang xá»­ lÃ½: {srt_info['relative_path']}")
            _push_progress()

            # â”€â”€ Parse SRT â”€â”€
            try:
                result = parse_srt(srt_path)
            except Exception as e:
                msg = f"  âœ— KhÃ´ng parse Ä‘Æ°á»£c {srt_name}: {e}"
                state.progress["errors"].append(msg)
                state.log(msg, "error")
                _push_progress()
                continue

            if result.entry_count == 0:
                state.log(f"  âš  KhÃ´ng cÃ³ cÃ¢u há»£p lá»‡ trong {srt_name}.", "warning")
                state.progress["files_done"] = file_idx + 1
                _push_progress()
                continue

            state.progress["total_entries"] = result.entry_count
            state.log(
                f"  â„¹ {result.entry_count} cÃ¢u, "
                f"bá» qua {result.skipped_music} [Ã‚M NHáº C]"
            )
            _push_progress()

            # â”€â”€ Tá»•ng há»£p tá»«ng cÃ¢u â”€â”€
            for entry in result.entries:

                if state.stop_event.is_set():
                    break

                state.progress["current_seq"] = entry.seq

                preview = entry.text[:55] + "â€¦" if len(entry.text) > 55 else entry.text
                state.log(f"  ðŸ”Š [{entry.seq:03d}/{result.entry_count:03d}] {preview}")
                _push_progress()

                output_path = get_output_path(srt_path, entry.seq)

                try:
                    audio, sr = tts_engine.synthesize(
                        text      = entry.text,
                        ref_audio = ref_audio,
                        ref_text  = ref_text,
                    )
                    tts_engine.save_wav(audio, sr, str(output_path))

                    duration = round(len(audio) / sr, 2)
                    state.log(f"    âœ“ {output_path.name}  ({duration}s)")
                    total_generated += 1

                except Exception as e:
                    msg = f"    âœ— Lá»—i cÃ¢u {entry.seq} â€” {e}"
                    state.progress["errors"].append(msg)
                    state.log(msg, "error")
                    total_failed += 1

                state.progress.update({
                    "total_generated": total_generated,
                    "total_failed"   : total_failed,
                })
                _push_progress()

            # â”€â”€ Xong 1 file â”€â”€
            if not state.stop_event.is_set():
                try:
                    merge_info = merge_srt_audio(srt_path, result.entries)
                    state.log(
                        f"  ðŸ”— GhÃ©p full audio: {Path(merge_info['output_path']).name} "
                        f"({merge_info['duration_s']}s)"
                    )
                    if merge_info["deleted_count"]:
                        state.log(f"    ðŸ§¹ ÄÃ£ xÃ³a {merge_info['deleted_count']} WAV cÃ¢u nhá».")
                    if merge_info["delete_error_count"]:
                        state.log(
                            f"    âš  KhÃ´ng xÃ³a Ä‘Æ°á»£c {merge_info['delete_error_count']} WAV cÃ¢u nhá».",
                            "warning",
                        )
                    if merge_info["missing_count"]:
                        state.log(
                            f"    âš  Thiáº¿u {merge_info['missing_count']} WAV cÃ¢u khi ghÃ©p.",
                            "warning",
                        )
                    if merge_info["trimmed_count"]:
                        state.log(
                            f"    âš  Trim {merge_info['trimmed_count']} cÃ¢u dÃ i hÆ¡n timestamp.",
                            "warning",
                        )
                except Exception as e:
                    msg = f"    âœ— Lá»—i ghÃ©p full audio cho {srt_name}: {e}"
                    state.progress["errors"].append(msg)
                    state.log(msg, "error")
                    total_failed += 1
                state.progress.update({
                    "total_failed": total_failed,
                })
                _push_progress()

            state.progress["files_done"] = file_idx + 1
            state.log(f"  âœ… Xong: {srt_name}")
            _push_progress()

        # â”€â”€ Káº¿t thÃºc toÃ n bá»™ â”€â”€
        final_status = "stopped" if state.stop_event.is_set() else "done"
        state.progress["status"] = final_status
        state.log(
            f"\nðŸ HoÃ n táº¥t ({final_status}). "
            f"ÄÃ£ táº¡o: {total_generated} file, Lá»—i: {total_failed}."
        )
        socketio.emit("generation_done", {
            "status"   : final_status,
            "generated": total_generated,
            "failed"   : total_failed,
        })

    except Exception as e:
        logger.exception(f"Lá»—i nghiÃªm trá»ng trong generation worker: {e}")
        state.progress["status"] = "error"
        state.progress["errors"].append(str(e))
        socketio.emit("generation_done", {"status": "error", "error": str(e)})

    finally:
        state.generation_running = False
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
