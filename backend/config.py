"""
config.py — Cấu hình trung tâm cho Vi-TTS Studio
Chỉnh sửa file này để thay đổi model, thiết bị, và các tham số TTS.
"""

import os
import importlib.util
from pathlib import Path

# ─── Đường dẫn gốc ────────────────────────────────────────────────────────────
BASE_DIR     = Path(__file__).parent.resolve()
PROJECT_DIR  = BASE_DIR.parent
MODEL_DIR    = PROJECT_DIR / "models"
REF_DIR      = PROJECT_DIR / "reference"

# Tránh lỗi native llvmlite/numba trên một số máy Windows khi librosa được import
# gián tiếp bởi f5_tts.
NUMBA_CACHE_DIR = PROJECT_DIR / ".numba_cache"
NUMBA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("NUMBA_DISABLE_JIT", "1")
os.environ.setdefault("NUMBA_CACHE_DIR", str(NUMBA_CACHE_DIR))

# ─── Server ───────────────────────────────────────────────────────────────────
HOST  = "127.0.0.1"
PORT  = 5000
DEBUG = False

# ─── Thiết bị tính toán ───────────────────────────────────────────────────────
# "cuda" nếu có GPU NVIDIA (khuyến nghị)
# "mps"  nếu dùng Apple Silicon
# "cpu"  nếu không có GPU (chậm)
DEVICE = os.environ.get("TTS_DEVICE", "cuda")
GPU_PREFLIGHT_ENABLED = os.environ.get("TTS_GPU_PREFLIGHT", "1").lower() not in {"0", "false", "no"}
GPU_PREFLIGHT_TIMEOUT = int(os.environ.get("TTS_GPU_PREFLIGHT_TIMEOUT", "90"))

# Parallel TTS generation. Files can run in parallel, while sentences inside
# each .srt file stay sequential.
TTS_MAX_PARALLEL_FILES = max(1, int(os.environ.get("TTS_MAX_PARALLEL_FILES", "4")))
_default_parallel_files = 2 if DEVICE.lower() == "cuda" else 1
TTS_PARALLEL_FILES = max(
    1,
    min(
        TTS_MAX_PARALLEL_FILES,
        int(os.environ.get("TTS_PARALLEL_FILES", str(_default_parallel_files))),
    ),
)

# ─── Đường dẫn Model Vi-F5-TTS ────────────────────────────────────────────────
# Checkpoint .pt — bỏ trống ("") để dùng model mặc định từ HuggingFace
MODEL_NAME = os.environ.get("TTS_MODEL_NAME", "F5TTS_Base")
MODEL_CHECKPOINT = str(MODEL_DIR / os.environ.get("TTS_MODEL_CHECKPOINT", "model_last.pt"))

# Vocab file — bỏ trống ("") để dùng vocab mặc định
MODEL_VOCAB = str(MODEL_DIR / "vocab.txt")

# HuggingFace repo fallback khi checkpoint local chưa có
HF_REPO_ID = "dangvansam/vi-f5-tts"

# TTS model selector.
ACTIVE_TTS_MODEL = os.environ.get("TTS_ACTIVE_MODEL", "vieneu_v2")
VIENEU_MODE = os.environ.get("VIENEU_MODE", "standard")
VIENEU_EMOTION = os.environ.get("VIENEU_EMOTION", "natural")
VIENEU_BACKBONE_REPO = os.environ.get("VIENEU_BACKBONE_REPO", "pnnbao-ump/VieNeu-TTS-v2")
VIENEU_GGUF_FILENAME = os.environ.get("VIENEU_GGUF_FILENAME", "VieNeu-TTS-v2-Q4-K-M.gguf")
VALTEC_MODE = os.environ.get("VALTEC_MODE", "zeroshot")


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


TTS_MODELS = {
    "vi_f5": {
        "id": "vi_f5",
        "label": "Vi-F5-TTS",
        "backend": "f5_tts",
        "available": True,
        "description": "Local Vi-F5-TTS model, supports reference voice conditioning.",
    },
    "vieneu_v2": {
        "id": "vieneu_v2",
        "label": "VieNeu-TTS (v2)",
        "backend": "vieneu_tts",
        "available": _has_module("vieneu"),
        "description": "VieNeu-TTS v2 SDK. Downloads model assets on first load.",
    },
    "valtec_vits": {
        "id": "valtec_vits",
        "label": "Valtec-TTS / VITS",
        "backend": "vits",
        "available": _has_module("valtec_tts"),
        "description": "Valtec VITS zero-shot voice cloning. Downloads model assets on first load.",
    },
}


def get_tts_model(model_id: str | None = None) -> dict:
    return TTS_MODELS.get(model_id or ACTIVE_TTS_MODEL, TTS_MODELS["vi_f5"])


def list_tts_models() -> list[dict]:
    return list(TTS_MODELS.values())

# ─── Reference Audio (cho zero-shot voice cloning) ───────────────────────────
# Vi-F5-TTS cần 1 đoạn audio mẫu (3-10 giây) để clone giọng nói.
# Đặt file .wav vào thư mục reference/ và cập nhật 2 dòng dưới.
DEFAULT_REF_AUDIO = str(REF_DIR / "reference.wav")
DEFAULT_REF_TEXT  = "Dưới bóng hoàng hôn buông lơi bên triền đê vắng, những kỷ niệm xưa cũ cứ thế cuộn trào về, làm nhói buốt cả buồng tim gầy guộc."   # Nội dung transcript CHÍNH XÁC của reference.wav

# ─── Tham số chất lượng TTS ──────────────────────────────────────────────────
# Tăng NFE_STEP để chất lượng cao hơn (nhưng chậm hơn). Mặc định 32.
VOICE_MODE = os.environ.get("TTS_VOICE_MODE", "fast").lower()
TIMING_MODE = os.environ.get("TTS_TIMING_MODE", "auto_fit").lower()
VALID_TIMING_MODES = {"auto_fit", "dynamic_shift", "fixed_duration"}
if TIMING_MODE not in VALID_TIMING_MODES:
    TIMING_MODE = "auto_fit"
AUTO_FIT_MAX_SPEED = float(os.environ.get("TTS_AUTO_FIT_MAX_SPEED", "1.45"))
AUTO_FIT_MAX_GAP_SECONDS = float(os.environ.get("TTS_AUTO_FIT_MAX_GAP_SECONDS", "0.2"))
TAIL_SILENCE_SECONDS = float(os.environ.get("TTS_TAIL_SILENCE_SECONDS", "0.25"))

NFE_STEP            = 32
QUALITY_NFE_STEP    = int(os.environ.get("TTS_QUALITY_NFE_STEP", "48"))
# Classifier-free guidance: 2.0 là cân bằng tốt giữa chất lượng và đa dạng
CFG_STRENGTH        = 2.0
# Tốc độ giọng đọc: 1.0 = bình thường, 0.8 = chậm hơn, 1.2 = nhanh hơn
SPEED               = 1.0
# Âm lượng chuẩn hoá output
TARGET_RMS          = 0.1
# Cross-fade khi ghép đoạn dài (giây)
CROSS_FADE_DURATION = 0.15

# ─── Output Audio ─────────────────────────────────────────────────────────────
SAMPLE_RATE   = 24000   # Hz — F5-TTS xuất 24kHz
OUTPUT_FORMAT = "WAV"
OUTPUT_SUBDIR = "tts_output"
MERGED_OUTPUT_SUFFIX = "_full"
REPORTS_DIR = PROJECT_DIR / "reports"

# ─── Giới hạn xử lý ──────────────────────────────────────────────────────────
# Số câu tối đa preview khi xem trước file .srt
PREVIEW_LIMIT = 30
# Số dòng log giữ lại trong bộ nhớ
MAX_LOG_LINES = 300
