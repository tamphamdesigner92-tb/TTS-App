"""
Thread-safe wrapper for the local Vi-F5-TTS model.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import math
import importlib.machinery
from pathlib import Path
from typing import Optional, Tuple

import numpy as np

import config

logger = logging.getLogger(__name__)


class ViF5TTSEngine:
    """Singleton-style wrapper used by the Flask app."""

    def __init__(self):
        self._model = None
        self._model_lock = threading.Lock()
        self._inference_semaphore = threading.BoundedSemaphore(config.TTS_PARALLEL_FILES)
        self._parallel_inference_limit = config.TTS_PARALLEL_FILES
        self.is_loaded = False
        self.preferred_device = config.DEVICE
        self.device = "cpu"
        self.load_error: Optional[str] = None
        self.gpu_available = False
        self.gpu_preflight_status = "not_run"
        self.gpu_error: Optional[str] = None
        self.tts_model_id = config.ACTIVE_TTS_MODEL

    def load(self) -> bool:
        """Load the model once, preferring CUDA only after an isolated preflight."""
        with self._model_lock:
            if self.is_loaded:
                logger.info("Model is already loaded; skipping.")
                return True

            model_info = config.get_tts_model()
            self.tts_model_id = model_info["id"]
            if not model_info.get("available"):
                self.load_error = f"{model_info['label']} is not available: {model_info['description']}"
                logger.error(self.load_error)
                return False

            self.preferred_device = config.DEVICE
            self.device = self._resolve_runtime_device(self.preferred_device) if model_info.get("backend") == "f5_tts" else self._resolve_device(self.preferred_device)
            logger.info("Using TTS device: %s (preferred: %s)", self.device, self.preferred_device)

            try:
                self._model = self._load_backend_model(model_info)

                self.is_loaded = True
                self.load_error = None
                self.tts_model_id = model_info["id"]
                logger.info("%s loaded successfully.", model_info["label"])
                return True
            except Exception as exc:
                self.load_error = str(exc)
                logger.exception("Model load failed: %s", exc)
                return False

    def synthesize(
        self,
        text: str,
        ref_audio: Optional[str] = None,
        ref_text: Optional[str] = None,
        duration_s: Optional[float] = None,
    ) -> Tuple[np.ndarray, int]:
        """Synthesize Vietnamese speech from text."""
        if not self.is_loaded:
            raise RuntimeError("Model is not loaded. Call engine.load() first.")
        if not text or not text.strip():
            raise ValueError("Text must not be empty.")

        backend = config.get_tts_model().get("backend")
        if config.VOICE_MODE == "fast":
            active_ref_audio = config.DEFAULT_REF_AUDIO
            active_ref_text = config.DEFAULT_REF_TEXT
        else:
            active_ref_audio = ref_audio or config.DEFAULT_REF_AUDIO
            active_ref_text = ref_text or config.DEFAULT_REF_TEXT

        if backend in {"f5_tts", "vieneu_tts", "vits"}:
            self._validate_ref_audio(active_ref_audio)
        preset = self._voice_preset()

        with self._inference_semaphore:
            try:
                return self._synthesize_backend(
                    text=text.strip(),
                    ref_audio=active_ref_audio,
                    ref_text=active_ref_text,
                    preset=preset,
                    duration_s=duration_s,
                )
            except Exception as exc:
                preview = text[:60] + "..." if len(text) > 60 else text
                logger.error("Synthesis failed for '%s': %s", preview, exc)
                raise

    def save_wav(self, audio: np.ndarray, sample_rate: int, output_path: str) -> None:
        """Save audio as WAV and create the output directory if needed."""
        import soundfile as sf

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), audio, sample_rate, format="WAV", subtype="PCM_16")
        logger.debug("Saved %s (%.2fs)", out, len(audio) / sample_rate)

    def fit_audio_to_duration(
        self,
        audio: np.ndarray,
        sample_rate: int,
        target_duration_s: float,
        trim_over_cap: bool = True,
    ) -> tuple[np.ndarray, dict]:
        """Speed up long utterances to fit an SRT duration."""
        audio = np.asarray(audio, dtype=np.float32)
        target_duration = max(0.0, float(target_duration_s))
        target_samples = int(round(target_duration * sample_rate))
        original_samples = len(audio)
        original_duration = original_samples / float(sample_rate) if sample_rate else 0.0
        info = {
            "applied": False,
            "method": "none",
            "original_duration_s": round(original_duration, 3),
            "target_duration_s": round(target_duration, 3),
            "speed_factor": 1.0,
            "effective_speed_factor": 1.0,
            "over_cap_trimmed": False,
            "final_duration_s": round(original_duration, 3),
        }

        if original_samples == 0:
            return audio, info

        if target_samples > 0 and original_samples <= target_samples:
            return audio, info

        max_speed = max(1.0, float(config.AUTO_FIT_MAX_SPEED))
        if target_samples <= 0:
            required_speed = max_speed
            over_cap = True
        else:
            required_speed = original_samples / float(target_samples)
            over_cap = required_speed > max_speed
        effective_speed = min(required_speed, max_speed)
        info.update({
            "applied": True,
            "speed_factor": round(required_speed, 3),
            "effective_speed_factor": round(effective_speed, 3),
        })

        fitted = self._speed_up_audio(audio, sample_rate, effective_speed)
        if trim_over_cap and target_samples > 0 and len(fitted) > target_samples:
            fitted = self._fade_tail(fitted[:target_samples], sample_rate)
            info["over_cap_trimmed"] = over_cap

        info["method"] = getattr(self, "_last_fit_method", "fallback")
        info["final_duration_s"] = round(len(fitted) / float(sample_rate), 3)
        return fitted.astype(np.float32, copy=False), info

    def _speed_up_audio(self, audio: np.ndarray, sample_rate: int, speed_factor: float) -> np.ndarray:
        if speed_factor <= 1.001:
            self._last_fit_method = "none"
            return audio

        if shutil.which("ffmpeg"):
            try:
                stretched = self._speed_up_audio_ffmpeg(audio, sample_rate, speed_factor)
                self._last_fit_method = "ffmpeg"
                return stretched
            except Exception as exc:
                logger.warning("FFmpeg auto-fit failed; using scipy fallback: %s", exc)

        self._last_fit_method = "scipy_resample"
        target_len = max(1, int(round(len(audio) / speed_factor)))
        from scipy.signal import resample

        return resample(audio, target_len).astype(np.float32)

    def _speed_up_audio_ffmpeg(self, audio: np.ndarray, sample_rate: int, speed_factor: float) -> np.ndarray:
        import soundfile as sf

        with tempfile.TemporaryDirectory(prefix="vi_tts_fit_") as tmp:
            tmp_dir = Path(tmp)
            in_path = tmp_dir / "input.wav"
            out_path = tmp_dir / "output.wav"
            sf.write(str(in_path), audio, sample_rate, format="WAV", subtype="PCM_16")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(in_path),
                    "-filter:a",
                    f"atempo={speed_factor:.6f}",
                    str(out_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            fitted, sr = sf.read(str(out_path), dtype="float32", always_2d=False)
            if getattr(fitted, "ndim", 1) == 2:
                fitted = np.mean(fitted, axis=1)
            if int(sr) != int(sample_rate):
                fitted = self._resample_linear(np.asarray(fitted, dtype=np.float32), int(sr), int(sample_rate))
            return np.asarray(fitted, dtype=np.float32)

    @staticmethod
    def _fade_tail(audio: np.ndarray, sample_rate: int) -> np.ndarray:
        if len(audio) == 0:
            return audio
        fade_len = min(len(audio), max(1, int(sample_rate * 0.02)))
        audio = audio.copy()
        audio[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
        return audio

    @staticmethod
    def _resample_linear(audio: np.ndarray, source_sr: int, target_sr: int) -> np.ndarray:
        if source_sr == target_sr or len(audio) == 0:
            return audio.astype(np.float32, copy=False)
        duration = len(audio) / float(source_sr)
        target_len = max(1, int(round(duration * target_sr)))
        source_x = np.linspace(0.0, duration, num=len(audio), endpoint=False)
        target_x = np.linspace(0.0, duration, num=target_len, endpoint=False)
        return np.interp(target_x, source_x, audio).astype(np.float32)

    def unload(self) -> None:
        """Unload the current model so another model can be selected."""
        with self._model_lock:
            self._model = None
            self.is_loaded = False
            self.load_error = None
            self.device = "cpu"
            self.gpu_available = False
            self.gpu_preflight_status = "not_run"
            self.gpu_error = None
            self.tts_model_id = config.ACTIVE_TTS_MODEL
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass

    def set_parallel_inference_limit(self, limit: int) -> None:
        """Set the maximum number of concurrent inference calls."""
        limit = max(1, int(limit or 1))
        if limit == self._parallel_inference_limit:
            return
        self._inference_semaphore = threading.BoundedSemaphore(limit)
        self._parallel_inference_limit = limit

    def configure_parallelism(self, requested_limit: int) -> int:
        """Configure safe inference concurrency for the active TTS backend."""
        requested_limit = max(1, int(requested_limit or 1))
        backend = config.get_tts_model().get("backend")
        limit = requested_limit
        if backend == "vieneu_tts":
            limit = 1
            if requested_limit > 1:
                logger.warning("VieNeu-TTS is not thread-safe; inference concurrency forced to 1.")
        elif self.device != "cuda":
            limit = 1
        self.set_parallel_inference_limit(limit)
        return limit

    def get_status(self) -> dict:
        """Return model and runtime status for the frontend."""
        model_info = config.get_tts_model()
        return {
            "loaded": self.is_loaded,
            "device": self.device,
            "preferred_device": self.preferred_device,
            "active_device": self.device,
            "gpu_available": self.gpu_available,
            "gpu_preflight_status": self.gpu_preflight_status,
            "gpu_error": self.gpu_error,
            "parallel_inference_limit": self._parallel_inference_limit,
            "voice_mode": config.VOICE_MODE,
            "voice_preset": self._voice_preset(),
            "timing_mode": config.TIMING_MODE,
            "auto_fit_max_speed": config.AUTO_FIT_MAX_SPEED,
            "auto_fit_max_gap_seconds": config.AUTO_FIT_MAX_GAP_SECONDS,
            "tail_silence_seconds": config.TAIL_SILENCE_SECONDS,
            "tts_model_id": config.ACTIVE_TTS_MODEL,
            "tts_model_label": model_info["label"],
            "tts_model_backend": model_info["backend"],
            "tts_model_available": model_info["available"],
            "tts_models": config.list_tts_models(),
            "ckpt_file": config.MODEL_CHECKPOINT,
            "model_name": config.MODEL_NAME,
            "ref_audio": config.DEFAULT_REF_AUDIO,
            "ref_exists": os.path.exists(config.DEFAULT_REF_AUDIO),
            "error": self.load_error,
        }

    def _load_backend_model(self, model_info: dict):
        backend = model_info.get("backend")
        if backend == "f5_tts":
            try:
                from librosa.filters import mel as _librosa_mel_fn  # noqa: F401
                from f5_tts.api import F5TTS
            except ImportError as exc:
                raise ImportError("Package 'f5-tts' is not installed. Run: pip install f5-tts") from exc
            except OSError as exc:
                raise OSError(f"Could not import F5-TTS native dependencies: {exc}") from exc

            ckpt_file = self._resolve_checkpoint()
            vocab_file = self._resolve_vocab()
            logger.info("Loading model from: %s", ckpt_file or "(F5-TTS default)")
            return F5TTS(
                model=config.MODEL_NAME,
                ckpt_file=ckpt_file,
                vocab_file=vocab_file,
                device=self.device,
            )

        if backend == "vieneu_tts":
            from vieneu import Vieneu

            device = "cuda" if self.device == "cuda" else "cpu"
            logger.info("Loading VieNeu-TTS mode=%s device=%s", config.VIENEU_MODE, device)
            kwargs = {"emotion": config.VIENEU_EMOTION}
            if config.VIENEU_MODE == "standard":
                kwargs.update({
                    "backbone_repo": config.VIENEU_BACKBONE_REPO,
                    "backbone_device": device,
                    "codec_device": "cpu",
                    "gguf_filename": config.VIENEU_GGUF_FILENAME,
                })
            return Vieneu(mode=config.VIENEU_MODE, **kwargs)

        if backend == "vits":
            from valtec_tts import ZeroShotTTS, TTS

            device = self.device if self.device in {"cuda", "cpu"} else "auto"
            if config.VALTEC_MODE == "multispeaker":
                logger.info("Loading Valtec multi-speaker TTS on %s", device)
                return TTS(device=device)
            logger.info("Loading Valtec zero-shot TTS on %s", device)
            paths = self._resolve_valtec_zeroshot_paths()
            if paths:
                return ZeroShotTTS(
                    checkpoint_path=str(paths["checkpoint"]),
                    config_path=str(paths["config"]),
                    device=device,
                )
            return ZeroShotTTS(device=device)

        raise RuntimeError(f"Unsupported TTS backend: {backend}")

    def _synthesize_backend(
        self,
        text: str,
        ref_audio: str,
        ref_text: str,
        preset: dict,
        duration_s: Optional[float] = None,
    ) -> Tuple[np.ndarray, int]:
        backend = config.get_tts_model().get("backend")
        if backend == "f5_tts":
            wav, sr, _ = self._model.infer(
                ref_file=ref_audio,
                ref_text=ref_text,
                gen_text=text,
                target_rms=config.TARGET_RMS,
                cross_fade_duration=config.CROSS_FADE_DURATION,
                cfg_strength=preset["cfg_strength"],
                nfe_step=preset["nfe_step"],
                speed=preset["speed"],
                fix_duration=duration_s if config.TIMING_MODE == "fixed_duration" else None,
            )
            return np.asarray(wav, dtype=np.float32), int(sr)

        if backend == "vieneu_tts":
            self._install_audio_io_shim()
            voice = None
            try:
                voice = self._model.get_preset_voice()
            except Exception:
                voice = None
            wav = self._model.infer(
                text=text,
                voice=voice,
                max_chars=256,
                silence_p=config.TAIL_SILENCE_SECONDS,
                temperature=0.8 if config.VOICE_MODE == "quality" else 0.7,
                top_k=50,
            )
            sample_rate = int(getattr(self._model, "sample_rate", config.SAMPLE_RATE))
            wav = np.asarray(wav, dtype=np.float32)
            tail_samples = max(0, int(round(sample_rate * config.TAIL_SILENCE_SECONDS)))
            if tail_samples:
                wav = np.concatenate([wav, np.zeros(tail_samples, dtype=np.float32)])
            return wav, sample_rate

        if backend == "vits":
            self._install_audio_io_shim()
            if config.VALTEC_MODE == "multispeaker":
                wav, sr = self._model.synthesize(text=text, speed=preset["speed"])
            else:
                wav, sr = self._model.synthesize(
                    text=text,
                    reference_audio=ref_audio,
                    length_scale=preset["speed"],
                )
            return np.asarray(wav, dtype=np.float32), int(sr)

        raise RuntimeError(f"Unsupported TTS backend: {backend}")

    @staticmethod
    def _install_audio_io_shim() -> None:
        """Avoid importing librosa.core on this Windows env; Valtec only needs load/resample."""
        existing = sys.modules.get("librosa")
        if existing is not None and hasattr(existing, "load") and hasattr(existing, "resample"):
            return

        def _load(path, sr=None, mono=True):
            import soundfile as sf

            audio, source_sr = sf.read(str(path), dtype="float32", always_2d=False)
            if getattr(audio, "ndim", 1) == 2 and mono:
                audio = np.mean(audio, axis=1)
            if sr is not None and int(source_sr) != int(sr):
                audio = _resample(audio, orig_sr=int(source_sr), target_sr=int(sr))
                source_sr = sr
            return np.asarray(audio, dtype=np.float32), int(source_sr)

        def _resample(y, orig_sr, target_sr, **_kwargs):
            from scipy.signal import resample_poly

            if int(orig_sr) == int(target_sr):
                return np.asarray(y, dtype=np.float32)
            divisor = math.gcd(int(orig_sr), int(target_sr))
            up = int(target_sr) // divisor
            down = int(orig_sr) // divisor
            return resample_poly(np.asarray(y, dtype=np.float32), up, down).astype(np.float32)

        shim = types.ModuleType("librosa")
        shim.__spec__ = importlib.machinery.ModuleSpec("librosa", loader=None)
        shim.__path__ = []
        shim.load = _load
        shim.resample = _resample
        filters = types.ModuleType("librosa.filters")
        filters.__spec__ = importlib.machinery.ModuleSpec("librosa.filters", loader=None)
        filters.mel = ViF5TTSEngine._mel_filterbank
        shim.filters = filters
        sys.modules["librosa"] = shim
        sys.modules["librosa.filters"] = filters

    @staticmethod
    def _mel_filterbank(sr, n_fft, n_mels=128, fmin=0.0, fmax=None, **_kwargs):
        fmax = float(fmax) if fmax is not None else float(sr) / 2.0
        fmin = float(fmin)

        def hz_to_mel(freq):
            return 2595.0 * np.log10(1.0 + np.asarray(freq) / 700.0)

        def mel_to_hz(mels):
            return 700.0 * (10.0 ** (np.asarray(mels) / 2595.0) - 1.0)

        mel_points = np.linspace(hz_to_mel(fmin), hz_to_mel(fmax), int(n_mels) + 2)
        hz_points = mel_to_hz(mel_points)
        bins = np.floor((int(n_fft) + 1) * hz_points / float(sr)).astype(int)
        bins = np.clip(bins, 0, int(n_fft) // 2)

        basis = np.zeros((int(n_mels), int(n_fft) // 2 + 1), dtype=np.float32)
        for i in range(int(n_mels)):
            left, center, right = bins[i], bins[i + 1], bins[i + 2]
            if center > left:
                basis[i, left:center] = (np.arange(left, center) - left) / float(center - left)
            if right > center:
                basis[i, center:right] = (right - np.arange(center, right)) / float(right - center)
        return basis

    @staticmethod
    def _voice_preset() -> dict:
        nfe_step = config.QUALITY_NFE_STEP if config.VOICE_MODE == "quality" else config.NFE_STEP
        return {
            "mode": config.VOICE_MODE,
            "nfe_step": nfe_step,
            "cfg_strength": config.CFG_STRENGTH,
            "speed": config.SPEED,
            "expected_slowdown": round(nfe_step / config.NFE_STEP, 2) if config.NFE_STEP else None,
        }

    def _resolve_runtime_device(self, requested: str) -> str:
        requested = (requested or "cpu").lower()
        if requested != "cuda":
            self.gpu_preflight_status = "not_requested"
            return self._resolve_device(requested)

        if config.GPU_PREFLIGHT_ENABLED:
            self.gpu_preflight_status = "running"
            ok, error = self._run_gpu_preflight()
            if ok:
                self.gpu_available = True
                self.gpu_preflight_status = "passed"
                self.gpu_error = None
                return "cuda"

            self.gpu_available = False
            self.gpu_preflight_status = "failed"
            self.gpu_error = error or "GPU preflight failed."
            logger.warning("GPU preflight failed; falling back to CPU. %s", self.gpu_error)
            return "cpu"

        try:
            import torch
        except ImportError:
            self.gpu_available = False
            self.gpu_preflight_status = "unavailable"
            self.gpu_error = "PyTorch is not installed."
            return "cpu"

        self.gpu_available = bool(torch.cuda.is_available())
        if not self.gpu_available:
            self.gpu_preflight_status = "unavailable"
            self.gpu_error = "CUDA is not available to PyTorch."
            logger.warning("%s Falling back to CPU.", self.gpu_error)
            return "cpu"

        self.gpu_preflight_status = "skipped"
        self.gpu_error = None
        return "cuda"

    def _run_gpu_preflight(self) -> tuple[bool, Optional[str]]:
        code = """
import gc
import os
os.environ.setdefault("NUMBA_DISABLE_JIT", "1")
import config
from librosa.filters import mel as _librosa_mel_fn
from f5_tts.api import F5TTS
model = F5TTS(
    model=config.MODEL_NAME,
    ckpt_file=config.MODEL_CHECKPOINT,
    vocab_file=config.MODEL_VOCAB,
    device="cuda",
)
del model
gc.collect()
try:
    import torch
    torch.cuda.empty_cache()
except Exception:
    pass
print("GPU_PREFLIGHT_OK")
"""
        env = os.environ.copy()
        env["TTS_DEVICE"] = "cuda"
        env.setdefault("NUMBA_DISABLE_JIT", "1")
        env.setdefault("NUMBA_CACHE_DIR", str(config.NUMBA_CACHE_DIR))

        try:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(config.BASE_DIR),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=config.GPU_PREFLIGHT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            return False, f"GPU preflight timed out after {config.GPU_PREFLIGHT_TIMEOUT}s: {exc}"
        except Exception as exc:
            return False, f"GPU preflight could not start: {exc}"

        if proc.returncode == 0 and "GPU_PREFLIGHT_OK" in (proc.stdout or ""):
            return True, None

        output = self._compact_process_output(proc.stdout, proc.stderr)
        return False, f"exit={proc.returncode}; {output}"

    @staticmethod
    def _compact_process_output(stdout: Optional[str], stderr: Optional[str]) -> str:
        combined = "\n".join(part for part in (stdout, stderr) if part)
        combined = combined.strip()
        if not combined:
            return "no subprocess output"
        return combined[-1600:]

    @staticmethod
    def _resolve_device(requested: str) -> str:
        if requested == "cuda":
            try:
                import torch

                if torch.cuda.is_available():
                    return "cuda"
            except ImportError:
                pass
            logger.warning("CUDA is not available; falling back to CPU.")
        if requested == "mps":
            try:
                import torch

                if torch.backends.mps.is_available():
                    return "mps"
            except (ImportError, AttributeError):
                pass
            logger.warning("MPS is not available; falling back to CPU.")
        return "cpu"

    @staticmethod
    def _resolve_checkpoint() -> str:
        ckpt = config.MODEL_CHECKPOINT
        if ckpt and os.path.isfile(ckpt):
            logger.info("Using local checkpoint: %s", ckpt)
            return ckpt
        logger.info("Checkpoint not found at '%s'; using F5-TTS default.", ckpt)
        return ""

    @staticmethod
    def _resolve_vocab() -> str:
        vocab = config.MODEL_VOCAB
        if vocab and os.path.isfile(vocab):
            return vocab
        return ""

    @staticmethod
    def _resolve_valtec_zeroshot_paths() -> Optional[dict]:
        local_appdata = os.environ.get("LOCALAPPDATA")
        if not local_appdata:
            return None

        base = Path(local_appdata) / "valtec_tts" / "models" / "zeroshot-vietnamese"
        candidates = [
            base,
            base / "pretrained" / "zeroshot",
        ]
        for folder in candidates:
            config_path = folder / "config.json"
            checkpoints = sorted(folder.glob("G_*.pth")) if folder.exists() else []
            if config_path.exists() and checkpoints:
                return {"config": config_path, "checkpoint": checkpoints[-1]}
        return None

    @staticmethod
    def _validate_ref_audio(path: str) -> None:
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"Reference audio not found: '{path}'. "
                "Set DEFAULT_REF_AUDIO to an existing WAV file."
            )


engine = ViF5TTSEngine()
