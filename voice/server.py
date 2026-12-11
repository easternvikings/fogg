#!/usr/bin/env python3
"""Local streaming TTS server for fogg (Kokoro-82M).

Endpoints on localhost:
  GET  /health   200 JSON when ready or in GPU-idle standby (503 during initial load/error)
  POST /stream   chunked raw 16-bit signed LE mono PCM (audio/pcm)
  POST /speak    complete 16-bit WAV (audio/wav) for batch callers
  POST /cancel   abort any in-flight synthesis
  POST /warmup   non-blocking pre-warm of the GPU worker
  POST /unload   immediately unload the GPU worker if idle
  POST /config   live-update idle_unload_s without restarting

By default, runs as a lightweight pure-Python HTTP supervisor that spawns a
child `--worker` process holding PyTorch/CUDA. After `idle_unload_s` seconds
of inactivity, the child worker exits so NVIDIA GPUs release the CUDA context
and drop to P8 idle power; the next request (or `/warmup`) reloads it on demand.
"""

import argparse
import hashlib
import http.client
import http.server
import importlib.util
import io
import json
import logging
import os
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import wave
from typing import Any, Iterator

np: Any = None


def _np() -> Any:
    global np
    if np is None:
        import numpy as _numpy
        np = _numpy
    return np

log = logging.getLogger("fogg.voice")

DEFAULT_BACKEND = "kokoro"
DEFAULT_VOICE_BACKEND_PREF = "auto"
DEFAULT_MODEL = "hexgrad/Kokoro-82M"
DEFAULT_ONNX_MODEL_NAME = "kokoro-v1.0.int8.onnx"
DEFAULT_ONNX_VOICES_NAME = "voices-v1.0.bin"
DEFAULT_ONNX_RELEASE_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
DEFAULT_ONNX_SHA256 = {
    DEFAULT_ONNX_MODEL_NAME: "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    DEFAULT_ONNX_VOICES_NAME: "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
DEFAULT_SPEAKER = "af_bella"
DEFAULT_LANGUAGE = "English"
DEFAULT_SPEED = 1.1
DEFAULT_TRIM_SILENCE = True
DEFAULT_MAX_PAUSE_MS = 70.0
DEFAULT_IDLE_UNLOAD_S = 300.0


def default_onnx_dir() -> str:
    env_dir = str(os.environ.get("FOGG_VOICE_ONNX_DIR") or "").strip()
    if env_dir:
        return os.path.expanduser(env_dir)
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(xdg_data, "fogg", "models", "kokoro-onnx")


def normalize_voice_backend(raw: str | None) -> str:
    s = str(raw or "").strip().lower().replace("_", "-")
    if s in ("", "auto"):
        return "auto"
    if s in ("onnx", "kokoro-onnx", "cpu", "fast"):
        return "onnx"
    if s in ("pytorch", "torch", "kokoro", "cuda", "gpu"):
        return "pytorch"
    return "auto"


def resolve_voice_backend(requested: str | None = "auto") -> str:
    """Resolve 'auto' | 'onnx' | 'pytorch' to a concrete engine ('onnx' or 'pytorch')."""
    pref = normalize_voice_backend(requested)
    if pref == "onnx":
        return "onnx"
    if pref == "pytorch":
        return "pytorch"
    if importlib.util.find_spec("kokoro_onnx") is not None:
        return "onnx"
    return "pytorch"


def _hf_hub_cache_dir() -> str:
    for env_key in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        val = str(os.environ.get(env_key) or "").strip()
        if val:
            return os.path.expanduser(val)
    hf_home = str(os.environ.get("HF_HOME") or "").strip()
    if hf_home:
        return os.path.join(os.path.expanduser(hf_home), "hub")
    return os.path.expanduser("~/.cache/huggingface/hub")


def _hf_model_cached(model_id: str, speaker: str | None = None) -> bool:
    """Return True when the HuggingFace snapshot for `model_id` (and default voice) is already cached locally."""
    repo = str(model_id or DEFAULT_MODEL).strip()
    if not repo or "/" not in repo:
        return False
    snap_root = os.path.join(_hf_hub_cache_dir(), f"models--{repo.replace('/', '--')}", "snapshots")
    if not os.path.isdir(snap_root):
        return False
    try:
        snaps = [os.path.join(snap_root, d) for d in os.listdir(snap_root)]
    except OSError:
        return False
    voices = [p.strip() for p in str(speaker or "").split(",") if p.strip() and not p.strip().endswith(".pt")]
    for snap in snaps:
        if not os.path.isdir(snap):
            continue
        if not os.path.isfile(os.path.join(snap, "config.json")):
            continue
        try:
            entries = os.listdir(snap)
        except OSError:
            continue
        has_weights = any(fn.endswith((".pth", ".safetensors", ".bin")) for fn in entries)
        if not has_weights:
            continue
        if voices:
            vdir = os.path.join(snap, "voices")
            if not all(os.path.isfile(os.path.join(vdir, f"{v}.pt")) for v in voices):
                continue
        return True
    return False


def _download_file_atomic(url: str, dst_path: str, timeout: float = 120.0, sha256: str = "") -> str:
    parent = os.path.dirname(os.path.abspath(dst_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{dst_path}.{os.getpid()}.part"
    expected_sha = str(sha256 or "").strip().lower()
    hasher = hashlib.sha256() if expected_sha else None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "fogg-voice/1.0"})
        done = 0
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                if hasher is not None:
                    hasher.update(chunk)
                done += len(chunk)
        if done == 0:
            raise RuntimeError(f"Downloaded empty file for {os.path.basename(dst_path)}")
        if hasher is not None:
            got_sha = hasher.hexdigest().lower()
            if got_sha != expected_sha:
                raise RuntimeError(
                    f"Checksum mismatch for {os.path.basename(dst_path)}: expected {expected_sha}, got {got_sha}"
                )
        os.replace(tmp_path, dst_path)
        return dst_path
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _split_onnx_chunks(text: str) -> list[str]:
    """Split text into natural sentence/clause chunks for low-latency streaming synthesis."""
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return []
    raw_sents = re.findall(r".+?(?:[.!?…]+[\"'”’)\]]*(?:\s+|$)|$)", s, flags=re.S)
    chunks: list[str] = []
    held = ""
    for part in raw_sents:
        p = part.strip()
        if not p:
            continue
        held = f"{held} {p}".strip() if held else p
        if len(held) < 12:
            continue
        # For a long single sentence with a natural clause boundary, emit opening clause early for low TTFA.
        if len(held) >= 48:
            m = re.search(r"[,;:—–]+[\"'”’)\]]*\s+", held)
            if m and m.end() >= 20 and (len(held) - m.end()) >= 14:
                chunks.append(held[:m.end()].strip())
                held = held[m.end():].strip()
        if held:
            chunks.append(held)
            held = ""
    if held:
        if chunks and len(held) < 10:
            chunks[-1] = f"{chunks[-1]} {held}".strip()
        else:
            chunks.append(held)
    return chunks or [s]

KOKORO_LANG_PREFIXES = frozenset("ab")
KOKORO_LANG_MAP = {
    "a": "a", "en": "a", "en-us": "a", "en_us": "a", "english": "a", "american": "a", "american english": "a",
    "b": "b", "en-gb": "b", "en_gb": "b", "british": "b", "british english": "b",
}
_KOKORO_VOICE_PART_RE = re.compile(r"^[ab][fm]_[a-z0-9_]+$", re.IGNORECASE)
_ESPEAK_INITIALIZED = False


def is_kokoro_voice(name: str | None) -> bool:
    s = str(name or "").strip()
    if not s:
        return False
    if s.endswith(".pt"):
        return True
    parts = [p.strip() for p in s.split(",") if p.strip()]
    return bool(parts) and all(bool(_KOKORO_VOICE_PART_RE.match(p)) for p in parts)


def resolve_kokoro_voice(speaker: str | None, default_voice: str = DEFAULT_SPEAKER) -> str:
    if is_kokoro_voice(speaker):
        return ",".join(p.strip() for p in str(speaker).split(",") if p.strip())
    return default_voice if is_kokoro_voice(default_voice) else DEFAULT_SPEAKER


def kokoro_lang_code(voice: str | None, language: str | None = None) -> str:
    if is_kokoro_voice(voice):
        first = str(voice).split(",")[0].strip().lower()
        if not first.endswith(".pt") and len(first) >= 3 and first[0] in KOKORO_LANG_PREFIXES:
            return first[0]
    if language:
        return KOKORO_LANG_MAP.get(str(language).strip().lower(), "a")
    return "a"


def _init_espeak_loader() -> None:
    global _ESPEAK_INITIALIZED
    if _ESPEAK_INITIALIZED:
        return
    try:
        import espeakng_loader
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
        EspeakWrapper.set_library(espeakng_loader.get_library_path())
        EspeakWrapper.set_data_path(espeakng_loader.get_data_path())
    except Exception as e:
        log.debug("espeakng-loader not active (%s); using system espeak if available", e)
    _ESPEAK_INITIALIZED = True


def float_to_pcm16(audio: Any) -> bytes:
    arr = _np().asarray(audio, dtype=_np().float32).reshape(-1)
    if arr.size == 0:
        return b""
    _np().clip(arr, -1.0, 1.0, out=arr)
    return (arr * 32767.0).astype("<i2").tobytes()


class StreamingSilenceTrimmer:
    """Streaming silence trimmer and internal pause compressor with raised-cosine fades."""

    def __init__(
        self, sample_rate: int = 24000, max_pause_ms: float = DEFAULT_MAX_PAUSE_MS,
        threshold: float = 0.006, frame_ms: float = 10.0, fade_ms: float = 5.0, trim_edges: bool = True,
    ) -> None:
        self.sr = max(1, int(sample_rate))
        self.frame_len = max(1, int(round(self.sr * frame_ms / 1000.0)))
        self.max_pause_frames = max(0, int(round(max(0.0, float(max_pause_ms)) / frame_ms)))
        self.fade_len = min(self.frame_len, max(1, int(round(self.sr * fade_ms / 1000.0))))
        self.threshold = float(threshold)
        self.trim_edges = bool(trim_edges)
        self._buf = _np().empty(0, dtype=_np().float32)
        self._started = False
        self._preroll: Any = None
        self._pending_silence: list[Any] = []
        self._resume_preroll: Any = None
        self._dropped_silence = False
        self._last_tail: Any = None

    def _is_speech(self, frame: Any) -> bool:
        return float(_np().sqrt(_np().mean(frame * frame))) >= self.threshold

    def _fade(self, frame: Any, fade_out: bool = False) -> Any:
        n_mod = _np()
        out = frame.copy()
        n = min(self.fade_len, len(out))
        ramp = 0.5 * (1.0 + (n_mod.cos(n_mod.linspace(0.0, n_mod.pi, n, dtype=n_mod.float32)) if fade_out else -n_mod.cos(n_mod.linspace(0.0, n_mod.pi, n, dtype=n_mod.float32))))
        if fade_out:
            out[-n:] *= ramp
        else:
            out[:n] *= ramp
        return out

    def process(self, audio: Any) -> Any:
        n_mod = _np()
        arr = n_mod.asarray(audio, dtype=n_mod.float32).reshape(-1)
        if arr.size == 0:
            return n_mod.empty(0, dtype=n_mod.float32)
        if self._buf.size:
            arr = n_mod.concatenate((self._buf, arr))
        n_frames = len(arr) // self.frame_len
        self._buf = arr[n_frames * self.frame_len:].copy()
        if n_frames == 0:
            return n_mod.empty(0, dtype=n_mod.float32)

        out: list[Any] = []
        keep_leading = max(0, self.max_pause_frames - 1)
        for i in range(n_frames):
            frame = arr[i * self.frame_len:(i + 1) * self.frame_len]
            speech = self._is_speech(frame)
            if not self._started:
                if not speech and self.trim_edges:
                    self._preroll = frame
                    continue
                self._started = True
                if self._preroll is not None:
                    out.extend((self._fade(self._preroll), frame))
                    self._preroll = None
                else:
                    out.append(self._fade(frame) if self.trim_edges else frame)
                self._last_tail = frame[-self.fade_len:].copy()
            elif speech:
                if self._pending_silence or self._resume_preroll is not None or self._dropped_silence:
                    if self._dropped_silence:
                        if self._pending_silence:
                            self._pending_silence[-1] = self._fade(self._pending_silence[-1], fade_out=True)
                            out.extend(self._pending_silence)
                        if self._resume_preroll is not None and self.max_pause_frames > 0:
                            out.extend((self._fade(self._resume_preroll), frame))
                        elif self._last_tail is not None and len(self._last_tail) == self.fade_len:
                            blended = frame.copy()
                            w_in = 0.5 * (1.0 - n_mod.cos(n_mod.linspace(0.0, n_mod.pi, self.fade_len, dtype=n_mod.float32)))
                            blended[:self.fade_len] = self._last_tail * (1.0 - w_in) + frame[:self.fade_len] * w_in
                            out.append(blended)
                        else:
                            out.append(self._fade(frame))
                    else:
                        out.extend(self._pending_silence)
                        if self._resume_preroll is not None:
                            out.append(self._resume_preroll)
                        out.append(frame)
                    self._pending_silence = []
                    self._resume_preroll = None
                    self._dropped_silence = False
                else:
                    out.append(frame)
                self._last_tail = frame[-self.fade_len:].copy()
            else:
                if self.max_pause_frames == 0:
                    self._resume_preroll, self._dropped_silence = frame, True
                elif len(self._pending_silence) < keep_leading:
                    self._pending_silence.append(frame)
                elif self._resume_preroll is None:
                    self._resume_preroll = frame
                else:
                    self._resume_preroll, self._dropped_silence = frame, True
        return n_mod.concatenate(out) if out else n_mod.empty(0, dtype=n_mod.float32)

    def finish(self) -> Any:
        n_mod = _np()
        out: list[Any] = []
        if self._started:
            tail = self._pending_silence[0] if self._pending_silence else (
                self._resume_preroll if self._resume_preroll is not None else (
                    self._buf if (self._buf.size and self._is_speech(self._buf)) else None
                )
            )
            if tail is not None:
                out.append(self._fade(tail, fade_out=True))
        else:
            if self._preroll is not None:
                out.append(self._preroll)
            if self._buf.size:
                out.append(self._buf)
        self._buf = n_mod.empty(0, dtype=n_mod.float32)
        self._pending_silence = []
        self._resume_preroll = self._preroll = None
        return n_mod.concatenate(out) if out else n_mod.empty(0, dtype=n_mod.float32)


class KokoroVoiceEngine:
    """Local Kokoro-82M TTS engine using native neural duration speed control."""

    backend_name = DEFAULT_BACKEND

    def __init__(
        self, model_id: str = DEFAULT_MODEL, device: str = "cuda",
        speaker: str = DEFAULT_SPEAKER, language: str = DEFAULT_LANGUAGE,
        speed: float = DEFAULT_SPEED, trim_silence: bool = DEFAULT_TRIM_SILENCE,
        max_pause_ms: float = DEFAULT_MAX_PAUSE_MS, warmup: bool = True,
    ) -> None:
        self.model_id = model_id or DEFAULT_MODEL
        self.device = device
        self.speaker = resolve_kokoro_voice(speaker, DEFAULT_SPEAKER)
        self.language = language or DEFAULT_LANGUAGE
        self.speed = max(0.5, min(2.5, float(speed)))
        self.trim_silence = bool(trim_silence)
        self.max_pause_ms = max(0.0, float(max_pause_ms))
        self.do_warmup = warmup
        self.sample_rate: int = 24000
        self.status: str = "loading"
        self.error: str = ""
        self.cpu_fallback: bool = False
        self.cuda_error: str = ""
        self.ready = threading.Event()
        self._gpu_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._cancels: set[threading.Event] = set()
        self.kmodel: Any = None
        self._pipelines: dict[str, Any] = {}

    def _begin_cancel(self, preempt: bool) -> threading.Event:
        cancel = threading.Event()
        with self._cancel_lock:
            if preempt:
                for ev in self._cancels:
                    ev.set()
            self._cancels.add(cancel)
        return cancel

    def _end_cancel(self, cancel: threading.Event) -> None:
        with self._cancel_lock:
            self._cancels.discard(cancel)

    def cancel_active(self) -> None:
        with self._cancel_lock:
            for ev in self._cancels:
                ev.set()

    def _get_pipeline(self, lang_code: str) -> Any:
        pipe = self._pipelines.get(lang_code)
        if pipe is None:
            from kokoro import KPipeline
            pipe = KPipeline(lang_code=lang_code, repo_id=self.model_id, model=self.kmodel)
            self._pipelines[lang_code] = pipe
        return pipe

    def _load_on_device(self, torch_mod: Any, KModel: Any, lang_code: str, auto_offline: bool) -> Any:
        try:
            self.kmodel = KModel(repo_id=self.model_id).to(self.device).eval()
            pipe = self._get_pipeline(lang_code)
            pipe.load_voice(self.speaker)
        except Exception as exc:
            if auto_offline or os.environ.get("HF_HUB_OFFLINE") == "1":
                log.warning("Offline Kokoro cache miss (%s); retrying online...", exc)
                os.environ.pop("HF_HUB_OFFLINE", None)
                try:
                    import huggingface_hub.constants as _hf_const
                    _hf_const.HF_HUB_OFFLINE = False
                except Exception:
                    pass
                self._pipelines.clear()
                self.kmodel = KModel(repo_id=self.model_id).to(self.device).eval()
                pipe = self._get_pipeline(lang_code)
                pipe.load_voice(self.speaker)
            else:
                raise
        if self.do_warmup:
            self.status = "warming"
            t1 = time.monotonic()
            with torch_mod.inference_mode():
                for res in pipe("Hello.", voice=self.speaker, speed=self.speed):
                    _ = getattr(res, "audio", None)
            if str(self.device).startswith("cuda"):
                try:
                    if torch_mod.cuda.is_available():
                        torch_mod.cuda.synchronize()
                except Exception:
                    raise
            log.info("Kokoro warmup finished in %.2fs (sample_rate=%d)", time.monotonic() - t1, self.sample_rate)
        return pipe

    def load(self) -> None:
        _init_espeak_loader()
        auto_offline = False
        if "HF_HUB_OFFLINE" not in os.environ and _hf_model_cached(self.model_id, self.speaker):
            os.environ["HF_HUB_OFFLINE"] = "1"
            auto_offline = True

        import torch
        torch.set_grad_enabled(False)
        from kokoro import KModel

        if str(self.device).startswith("cuda"):
            try:
                cuda_ok = bool(torch.cuda.is_available())
            except Exception as exc:
                log.warning("CUDA availability check failed for Kokoro (%s); falling back to CPU", exc)
                cuda_ok = False
                self.cpu_fallback = True
                self.cuda_error = str(exc)
            if not cuda_ok:
                log.warning("CUDA requested for Kokoro but not available; falling back to CPU")
                self.device = "cpu"
        t0 = time.monotonic()
        log.info("Loading Kokoro (%s) on %s...", self.model_id, self.device)
        lang_code = kokoro_lang_code(self.speaker, self.language)
        try:
            self._load_on_device(torch, KModel, lang_code, auto_offline)
        except Exception as exc:
            if str(self.device).startswith("cuda"):
                log.warning(
                    "Kokoro CUDA load/warmup failed (%s); falling back to CPU",
                    exc,
                )
                self.cuda_error = str(exc)
                self.cpu_fallback = True
                self.device = "cpu"
                self.kmodel = None
                self._pipelines.clear()
                try:
                    if hasattr(torch, "cuda") and hasattr(torch.cuda, "empty_cache"):
                        torch.cuda.empty_cache()
                except Exception:
                    pass
                self._load_on_device(torch, KModel, lang_code, False)
            else:
                raise
        log.info(
            "Loaded Kokoro %s (voice=%s, lang=%s, device=%s) in %.2fs",
            self.model_id, self.speaker, lang_code, self.device, time.monotonic() - t0,
        )

        self.status = "ready"
        self.ready.set()

    def _generate_raw(self, text: str, *, voice: str, lang_code: str, speed: float) -> Iterator[Any]:
        import torch
        n_mod = _np()
        gen = self._get_pipeline(lang_code)(text, voice=voice, speed=speed)
        try:
            with torch.inference_mode():
                for item in gen:
                    audio = getattr(item, "audio", None)
                    if audio is None and isinstance(item, tuple) and len(item) >= 3:
                        audio = item[2]
                    if audio is None:
                        continue
                    arr = audio.detach().cpu().numpy() if hasattr(audio, "detach") else n_mod.asarray(audio, dtype=n_mod.float32)
                    arr = n_mod.asarray(arr, dtype=n_mod.float32).reshape(-1)
                    if arr.size:
                        yield arr
        finally:
            try:
                gen.close()
            except Exception:
                pass

    def stream_pcm(
        self, text: str, *, speaker: str | None = None, language: str | None = None,
        speed: float | None = None, trim_silence: bool | None = None,
        max_pause_ms: float | None = None, preempt: bool = False,
    ) -> Iterator[tuple[bytes, int]]:
        if not self.ready.is_set():
            raise RuntimeError(f"Kokoro voice engine not ready ({self.status})")
        spd = self.speed if speed is None else max(0.5, min(2.5, float(speed)))
        do_trim = self.trim_silence if trim_silence is None else bool(trim_silence)
        pause_ms = self.max_pause_ms if max_pause_ms is None else max(0.0, float(max_pause_ms))
        voice = resolve_kokoro_voice(speaker, self.speaker)
        lang_code = kokoro_lang_code(voice, language or self.language)

        cancel = self._begin_cancel(preempt)
        try:
            with self._gpu_lock:
                if cancel.is_set():
                    return
                t0, first_ms, total_bytes, sr = time.monotonic(), None, 0, self.sample_rate
                trimmer = StreamingSilenceTrimmer(sample_rate=sr, max_pause_ms=pause_ms) if do_trim else None
                emit_samples = max(1200, int(sr * 0.20))
                gen = self._generate_raw(text, voice=voice, lang_code=lang_code, speed=spd)
                try:
                    for audio_chunk in gen:
                        if cancel.is_set():
                            break
                        proc = trimmer.process(audio_chunk) if trimmer is not None else audio_chunk
                        for pos in range(0, len(proc), emit_samples):
                            if cancel.is_set():
                                break
                            pcm = float_to_pcm16(proc[pos:pos + emit_samples])
                            if pcm:
                                if first_ms is None:
                                    first_ms = int((time.monotonic() - t0) * 1000)
                                total_bytes += len(pcm)
                                yield pcm, sr
                    if not cancel.is_set() and trimmer is not None:
                        pcm = float_to_pcm16(trimmer.finish())
                        if pcm:
                            if first_ms is None:
                                first_ms = int((time.monotonic() - t0) * 1000)
                            total_bytes += len(pcm)
                            yield pcm, sr
                finally:
                    try:
                        gen.close()
                    except Exception:
                        pass
                    log.info(
                        "synthesized %d chars -> %.2fs audio (backend=kokoro, voice=%s, native_speed=%.2fx, trim=%s, ttfa=%s ms, total=%d ms, cancelled=%s)",
                        len(text), total_bytes / (sr * 2) if sr else 0.0, voice, spd, do_trim,
                        first_ms if first_ms is not None else "-", int((time.monotonic() - t0) * 1000), cancel.is_set(),
                    )
        finally:
            self._end_cancel(cancel)

    def health(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "ready": self.ready.is_set(),
            "status": self.status,
            "error": self.error,
            "backend": self.backend_name,
            "native_speed": True,
            "model": self.model_id,
            "model_type": "kokoro",
            "speaker": self.speaker,
            "language": self.language,
            "sample_rate": self.sample_rate,
            "speed": self.speed,
            "trim_silence": self.trim_silence,
            "max_pause_ms": self.max_pause_ms,
        }
        if self.cpu_fallback:
            info["device"] = self.device
            info["cpu_fallback"] = True
        return info


def resolve_onnx_files(model_id: str | None = None, onnx_dir: str | None = None) -> tuple[str, str]:
    """Return `(model_path, voices_path)` for `KokoroOnnxVoiceEngine`."""
    base_dir = os.path.expanduser(str(onnx_dir or default_onnx_dir()))
    raw_model = str(model_id or "").strip()
    if raw_model.endswith(".onnx"):
        exp = os.path.expanduser(raw_model)
        model_path = exp if os.path.isabs(exp) else os.path.join(base_dir, exp)
        voices_path = os.path.join(os.path.dirname(model_path), DEFAULT_ONNX_VOICES_NAME)
        return model_path, voices_path
    int8_path = os.path.join(base_dir, DEFAULT_ONNX_MODEL_NAME)
    fp32_path = os.path.join(base_dir, "kokoro-v1.0.onnx")
    if os.path.isfile(int8_path):
        model_path = int8_path
    elif os.path.isfile(fp32_path):
        model_path = fp32_path
    else:
        model_path = int8_path
    return model_path, os.path.join(base_dir, DEFAULT_ONNX_VOICES_NAME)


def ensure_onnx_models(model_path: str, voices_path: str) -> tuple[str, str]:
    """Ensure the Kokoro ONNX model and voices archive exist locally, downloading if absent."""
    if not os.path.isfile(model_path):
        fname = os.path.basename(model_path)
        url = f"{DEFAULT_ONNX_RELEASE_BASE}/{fname}"
        log.info("Downloading Kokoro ONNX model (%s)...", fname)
        _download_file_atomic(url, model_path, sha256=DEFAULT_ONNX_SHA256.get(fname, ""))
    if not os.path.isfile(voices_path):
        fname = os.path.basename(voices_path)
        url = f"{DEFAULT_ONNX_RELEASE_BASE}/{fname}"
        log.info("Downloading Kokoro ONNX voices (%s)...", fname)
        _download_file_atomic(url, voices_path, sha256=DEFAULT_ONNX_SHA256.get(fname, ""))
    return model_path, voices_path


class KokoroOnnxVoiceEngine:
    """Ultra-light CPU Kokoro-82M TTS engine backed by `kokoro-onnx` + ONNX Runtime.

    Matches the exact `stream_pcm()`, `cancel_active()`, `health()`, native speed,
    voice-speaker, and `StreamingSilenceTrimmer` contract of `KokoroVoiceEngine`
    with <0.5s cold load, ~380 MiB RSS, and 0 MiB GPU VRAM.
    """

    backend_name = "kokoro-onnx"

    def __init__(
        self, model_id: str = DEFAULT_MODEL, device: str = "cpu",
        speaker: str = DEFAULT_SPEAKER, language: str = DEFAULT_LANGUAGE,
        speed: float = DEFAULT_SPEED, trim_silence: bool = DEFAULT_TRIM_SILENCE,
        max_pause_ms: float = DEFAULT_MAX_PAUSE_MS, warmup: bool = True,
        onnx_dir: str = "", threads: int = 0,
    ) -> None:
        self.model_id = model_id or DEFAULT_MODEL
        self.device = "cpu"
        self.onnx_dir = os.path.expanduser(str(onnx_dir or default_onnx_dir()))
        self.model_path, self.voices_path = resolve_onnx_files(self.model_id, self.onnx_dir)
        self.threads = int(threads) if threads and int(threads) > 0 else min(8, max(2, (os.cpu_count() or 4) // 2))
        self.speaker = resolve_kokoro_voice(speaker, DEFAULT_SPEAKER)
        self.language = language or DEFAULT_LANGUAGE
        self.speed = max(0.5, min(2.5, float(speed)))
        self.trim_silence = bool(trim_silence)
        self.max_pause_ms = max(0.0, float(max_pause_ms))
        self.do_warmup = warmup
        self.sample_rate: int = 24000
        self.status: str = "loading"
        self.error: str = ""
        self.cpu_fallback: bool = False
        self.cuda_error: str = ""
        self.ready = threading.Event()
        self._synth_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._cancels: set[threading.Event] = set()
        self.kokoro: Any = None
        self._available_voices: set[str] = set()

    def _begin_cancel(self, preempt: bool) -> threading.Event:
        cancel = threading.Event()
        with self._cancel_lock:
            if preempt:
                for ev in self._cancels:
                    ev.set()
            self._cancels.add(cancel)
        return cancel

    def _end_cancel(self, cancel: threading.Event) -> None:
        with self._cancel_lock:
            self._cancels.discard(cancel)

    def cancel_active(self) -> None:
        with self._cancel_lock:
            for ev in self._cancels:
                ev.set()

    @staticmethod
    def _onnx_lang(lang_code: str) -> str:
        return "en-gb" if str(lang_code or "").lower() == "b" else "en-us"

    def _resolve_voice_style(self, voice: str) -> Any:
        parts = [p.strip() for p in str(voice or "").split(",") if p.strip() and not p.strip().endswith(".pt")]
        if not parts:
            parts = [DEFAULT_SPEAKER]
        valid = [p for p in parts if not self._available_voices or p in self._available_voices]
        if not valid:
            fallback = DEFAULT_SPEAKER if (not self._available_voices or DEFAULT_SPEAKER in self._available_voices) else sorted(self._available_voices)[0]
            return fallback
        if len(valid) == 1:
            return valid[0]
        styles = [_np().asarray(self.kokoro.get_voice_style(v), dtype=_np().float32) for v in valid]
        return _np().mean(styles, axis=0)

    def load(self) -> None:
        t0 = time.monotonic()
        import onnxruntime as ort
        from kokoro_onnx import EspeakConfig, Kokoro

        ensure_onnx_models(self.model_path, self.voices_path)
        espeak_cfg = None
        try:
            import espeakng_loader
            espeak_cfg = EspeakConfig(
                lib_path=espeakng_loader.get_library_path(),
                data_path=espeakng_loader.get_data_path(),
            )
        except Exception as e:
            log.debug("espeakng-loader not active for kokoro-onnx (%s); using system espeak", e)

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = self.threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        log.info("Loading Kokoro ONNX (%s, threads=%d) on CPU...", os.path.basename(self.model_path), self.threads)
        sess = ort.InferenceSession(self.model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.kokoro = Kokoro.from_session(sess, self.voices_path, espeak_config=espeak_cfg)
        try:
            self._available_voices = set(self.kokoro.get_voices())
        except Exception:
            self._available_voices = set()
        log.info("Loaded Kokoro ONNX %s (voice=%s) in %.2fs", os.path.basename(self.model_path), self.speaker, time.monotonic() - t0)

        self.status = "ready"
        self.ready.set()

    def _generate_raw(self, text: str, *, voice: str, lang_code: str, speed: float, cancel: threading.Event | None = None) -> Iterator[Any]:
        n_mod = _np()
        onnx_lang = self._onnx_lang(lang_code)
        onnx_speed = max(0.5, min(2.0, float(speed)))
        voice_style = self._resolve_voice_style(voice)
        for chunk in _split_onnx_chunks(text):
            if cancel is not None and cancel.is_set():
                break
            try:
                audio, sr = self.kokoro.create(chunk, voice=voice_style, speed=onnx_speed, lang=onnx_lang, trim=False)
            except ValueError:
                continue
            if sr:
                self.sample_rate = int(sr)
            arr = n_mod.asarray(audio, dtype=n_mod.float32).reshape(-1)
            if arr.size:
                yield arr

    def stream_pcm(
        self, text: str, *, speaker: str | None = None, language: str | None = None,
        speed: float | None = None, trim_silence: bool | None = None,
        max_pause_ms: float | None = None, preempt: bool = False,
    ) -> Iterator[tuple[bytes, int]]:
        if not self.ready.is_set():
            raise RuntimeError(f"Kokoro ONNX voice engine not ready ({self.status})")
        spd = self.speed if speed is None else max(0.5, min(2.5, float(speed)))
        do_trim = self.trim_silence if trim_silence is None else bool(trim_silence)
        pause_ms = self.max_pause_ms if max_pause_ms is None else max(0.0, float(max_pause_ms))
        voice = resolve_kokoro_voice(speaker, self.speaker)
        lang_code = kokoro_lang_code(voice, language or self.language)

        cancel = self._begin_cancel(preempt)
        try:
            with self._synth_lock:
                if cancel.is_set():
                    return
                t0, first_ms, total_bytes, sr = time.monotonic(), None, 0, self.sample_rate
                trimmer = StreamingSilenceTrimmer(sample_rate=sr, max_pause_ms=pause_ms) if do_trim else None
                emit_samples = max(1200, int(sr * 0.20))
                gen = self._generate_raw(text, voice=voice, lang_code=lang_code, speed=spd, cancel=cancel)
                try:
                    for audio_chunk in gen:
                        if cancel.is_set():
                            break
                        proc = trimmer.process(audio_chunk) if trimmer is not None else audio_chunk
                        for pos in range(0, len(proc), emit_samples):
                            if cancel.is_set():
                                break
                            pcm = float_to_pcm16(proc[pos:pos + emit_samples])
                            if pcm:
                                if first_ms is None:
                                    first_ms = int((time.monotonic() - t0) * 1000)
                                total_bytes += len(pcm)
                                yield pcm, sr
                    if not cancel.is_set() and trimmer is not None:
                        pcm = float_to_pcm16(trimmer.finish())
                        if pcm:
                            if first_ms is None:
                                first_ms = int((time.monotonic() - t0) * 1000)
                            total_bytes += len(pcm)
                            yield pcm, sr
                finally:
                    try:
                        gen.close()
                    except Exception:
                        pass
                    log.info(
                        "synthesized %d chars -> %.2fs audio (backend=kokoro-onnx, voice=%s, native_speed=%.2fx, trim=%s, ttfa=%s ms, total=%d ms, cancelled=%s)",
                        len(text), total_bytes / (sr * 2) if sr else 0.0, voice, spd, do_trim,
                        first_ms if first_ms is not None else "-", int((time.monotonic() - t0) * 1000), cancel.is_set(),
                    )
        finally:
            self._end_cancel(cancel)

    def health(self) -> dict[str, Any]:
        return {
            "ready": self.ready.is_set(),
            "status": self.status,
            "error": self.error,
            "backend": self.backend_name,
            "native_speed": True,
            "model": os.path.basename(self.model_path),
            "model_type": "kokoro-onnx",
            "speaker": self.speaker,
            "language": self.language,
            "sample_rate": self.sample_rate,
            "speed": self.speed,
            "trim_silence": self.trim_silence,
            "max_pause_ms": self.max_pause_ms,
        }


_OPT_SPECS: tuple[tuple[str, str, Any], ...] = (
    ("speaker", "X-Voice-Speaker", str),
    ("language", "X-Voice-Language", str),
    ("speed", "X-Voice-Speed", float),
    ("max_pause_ms", "X-Voice-Max-Pause-Ms", float),
    ("trim_silence", "X-Voice-Trim-Silence", lambda v: str(v).strip().lower() in ("1", "true", "yes", "on")),
    ("preempt", "X-Voice-Preempt", lambda v: str(v).strip().lower() in ("1", "true", "yes")),
)


def _enable_tcp_nodelay(sock: Any) -> None:
    if sock is None:
        return
    try:
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


class _NoDelayHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        _enable_tcp_nodelay(self.sock)


def make_handler(engine: Any):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            _enable_tcp_nodelay(self.connection)

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - " + fmt, self.address_string(), *args)

        def _want_keep_alive(self) -> bool:
            conn_hdr = (self.headers.get("Connection") or "").strip().lower()
            if conn_hdr == "close":
                return False
            if self.request_version == "HTTP/1.0":
                return conn_hdr == "keep-alive"
            return True

        def _send_json(self, code: int, payload: dict[str, Any], *, keep_alive: bool | None = None) -> None:
            if keep_alive is None:
                keep_alive = self._want_keep_alive()
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive" if keep_alive else "close")
                self.end_headers()
                self.wfile.write(body)
                if not keep_alive:
                    self.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _parse_request(self) -> tuple[str, dict[str, Any]]:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            opts: dict[str, Any] = {}
            for key, hdr, conv in _OPT_SPECS:
                val = self.headers.get(hdr)
                if val is not None and (conv is not str or val.strip()):
                    opts[key] = conv(val.strip() if isinstance(val, str) else val)
                if key in qs and qs[key]:
                    opts[key] = conv(qs[key][0])
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            if "application/json" in (self.headers.get("Content-Type") or "").lower():
                obj = json.loads(raw.decode("utf-8") or "{}")
                text = str(obj.get("text") or "").strip()
                for key, _, _ in _OPT_SPECS:
                    if key in obj and obj[key] is not None:
                        opts[key] = obj[key]
            else:
                text = raw.decode("utf-8", errors="replace").strip()
            return text, opts

        def _stream_kw(self, opts: dict[str, Any]) -> dict[str, Any]:
            kw = {k: opts.get(k) for k, _, _ in _OPT_SPECS}
            kw["preempt"] = bool(opts.get("preempt", False))
            return kw

        def do_GET(self) -> None:
            if urllib.parse.urlsplit(self.path).path in ("/health", "/"):
                info = engine.health()
                self._send_json(200 if info["ready"] else 503, info)
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/cancel":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if 0 < length <= 65536:
                    self.rfile.read(length)
                engine.cancel_active()
                self._send_json(200, {"cancelled": True}, keep_alive=(0 <= length <= 65536 and self._want_keep_alive()))
                return
            if path not in ("/stream", "/speak"):
                self._send_json(404, {"error": "not found"}, keep_alive=False)
                return
            if not engine.ready.is_set():
                self._send_json(503, engine.health(), keep_alive=False)
                return
            try:
                text, opts = self._parse_request()
            except Exception as e:
                self._send_json(400, {"error": f"bad request: {e}"}, keep_alive=False)
                return
            if not text:
                self._send_json(400, {"error": "empty text"})
                return
            (self._handle_stream if path == "/stream" else self._handle_speak)(text, opts)

        def _handle_stream(self, text: str, opts: dict[str, Any]) -> None:
            headers_sent = False
            keep_alive = self._want_keep_alive()
            try:
                for pcm, sr in engine.stream_pcm(text, **self._stream_kw(opts)):
                    if not headers_sent:
                        self.send_response(200)
                        self.send_header("Content-Type", f"audio/pcm; rate={sr}; channels=1; format=s16le")
                        self.send_header("X-Sample-Rate", str(sr))
                        self.send_header("X-Channels", "1")
                        self.send_header("X-Sample-Width", "2")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Connection", "keep-alive" if keep_alive else "close")
                        self.end_headers()
                        if not keep_alive:
                            self.close_connection = True
                        headers_sent = True
                    self.wfile.write(f"{len(pcm):x}\r\n".encode("ascii") + pcm + b"\r\n")
                    self.wfile.flush()
                if headers_sent:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                else:
                    self._send_json(500, {"error": "no audio generated"}, keep_alive=keep_alive)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                log.info("Client disconnected mid-stream (barge-in); stopping generation")
            except Exception as e:
                log.exception("Stream synthesis error")
                if not headers_sent:
                    self._send_json(500, {"error": str(e)}, keep_alive=keep_alive)
                else:
                    self.close_connection = True

        def _handle_speak(self, text: str, opts: dict[str, Any]) -> None:
            keep_alive = self._want_keep_alive()
            chunks, sr = [], engine.sample_rate
            try:
                for pcm, sr in engine.stream_pcm(text, **self._stream_kw(opts)):
                    chunks.append(pcm)
            except Exception as e:
                log.exception("WAV synthesis error")
                self._send_json(500, {"error": str(e)}, keep_alive=keep_alive)
                return
            if not chunks:
                self._send_json(500, {"error": "no audio generated"}, keep_alive=keep_alive)
                return
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sr)
                w.writeframes(b"".join(chunks))
            data = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "keep-alive" if keep_alive else "close")
            self.end_headers()
            if not keep_alive:
                self.close_connection = True
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    return Handler


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _append_model_log(log_file: str, component: str, message: str) -> None:
    log.info("%s", message)
    if not log_file:
        return
    try:
        parent = os.path.dirname(os.path.abspath(log_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(f"{ts} [{component}] {message}\n")
    except OSError:
        pass


def _read_idle_unload_from_config(config_path: str, section: str, default: float = DEFAULT_IDLE_UNLOAD_S) -> float:
    if not config_path or not os.path.isfile(config_path):
        return max(0.0, float(default))
    try:
        with open(config_path, "rb") as fh:
            cfg = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return max(0.0, float(default))
    sec_tbl = cfg.get(section)
    if isinstance(sec_tbl, dict) and "idle_unload_s" in sec_tbl:
        try:
            return max(0.0, float(sec_tbl["idle_unload_s"]))
        except (TypeError, ValueError):
            pass
    sp_tbl = cfg.get("speech")
    if isinstance(sp_tbl, dict) and "idle_unload_s" in sp_tbl:
        try:
            return max(0.0, float(sp_tbl["idle_unload_s"]))
        except (TypeError, ValueError):
            pass
    return max(0.0, float(default))


def _terminate_proc(proc: Any, timeout: float = 5.0) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        else:
            proc.wait(timeout=0.5)
    except Exception:
        pass


def _start_parent_watchdog(parent_pid: int, on_parent_gone: Any) -> None:
    """Exit the worker cleanly if the supervisor process dies unexpectedly (even SIGKILL)."""
    if parent_pid <= 1:
        return

    def _watch() -> None:
        while True:
            time.sleep(1.0)
            if os.getppid() != parent_pid:
                log.info("Supervisor pid=%d is gone; shutting down Kokoro worker...", parent_pid)
                on_parent_gone()
                return

    threading.Thread(target=_watch, name="fogg-parent-watch", daemon=True).start()


def _http_get_json(port: int, path: str, timeout: float = 1.0) -> tuple[int, dict[str, Any] | None]:
    conn = _NoDelayHTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Connection": "close"})
        resp = conn.getresponse()
        raw = resp.read(16384)
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            data = None
        return resp.status, data if isinstance(data, dict) else None
    finally:
        conn.close()


class VoiceWorkerSupervisor:
    """Supervises a child Kokoro `--worker` process so CUDA contexts are fully
    released on idle by terminating the worker, and reloaded on demand."""

    def __init__(
        self,
        args: argparse.Namespace,
        *,
        idle_unload_s: float = DEFAULT_IDLE_UNLOAD_S,
        explicit_idle_override: bool = False,
        keep_resident: bool | None = None,
        config_path: str = "",
        log_file: str = "",
        load_timeout_s: float = 120.0,
        spawn_fn: Any = None,
        worker_health_fn: Any = None,
        poll_interval_s: float = 0.25,
    ) -> None:
        self.args = args
        self._cond = threading.Condition()
        self._pool_lock = threading.Lock()
        self._worker_conns: list[tuple[int, int, http.client.HTTPConnection]] = []
        self._max_pool_size: int = 4
        self._state: str = "standby"
        self._ever_ready: bool = bool(getattr(args, "lazy", False))
        self._has_loaded_once: bool = False
        self._proc: Any = None
        self._worker_port: int = 0
        self._generation: int = 0
        self._active_requests: int = 0
        self._last_activity: float = time.monotonic()
        self._idle_unload_s: float = max(0.0, float(idle_unload_s))
        self._explicit_idle_override: bool = bool(explicit_idle_override)
        self._config_path: str = str(config_path or "")
        self._config_mtime_ns: int = self._stat_config_mtime()
        self._log_file: str = str(log_file or "")
        self._load_timeout_s: float = max(2.0, float(load_timeout_s))
        self._poll_interval_s: float = max(0.02, float(poll_interval_s))
        self._spawn_fn = spawn_fn
        self._worker_health_fn = worker_health_fn
        self._error: str = ""
        self._cpu_fallback: bool = False
        self._force_online: bool = False
        self._warmup_after_unload: bool = False
        self._stop_requested: bool = False
        self._reaper_thread: threading.Thread | None = None
        resolved_bk = resolve_voice_backend(getattr(args, "backend", DEFAULT_VOICE_BACKEND_PREF))
        self._resolved_backend: str = resolved_bk
        # Keep CPU kokoro-onnx resident by default (~380 MiB RSS, 0 MiB VRAM) so users
        # avoid 0.5-1.5s cold reloads after idle periods, while honoring explicit
        # --idle-unload-s overrides and manual /unload calls.
        self._keep_resident: bool = (
            ((self._resolved_backend == "onnx") and not self._explicit_idle_override)
            if keep_resident is None
            else bool(keep_resident)
        )
        self._cached_health: dict[str, Any] = {
            "backend": "kokoro-onnx" if resolved_bk == "onnx" else DEFAULT_BACKEND,
            "native_speed": True,
            "model": (os.path.basename(resolve_onnx_files(args.model, getattr(args, "onnx_dir", ""))[0])
                      if resolved_bk == "onnx" else (args.model or DEFAULT_MODEL)),
            "model_type": "kokoro-onnx" if resolved_bk == "onnx" else "kokoro",
            "speaker": resolve_kokoro_voice(args.speaker, DEFAULT_SPEAKER),
            "language": args.language or DEFAULT_LANGUAGE,
            "sample_rate": 24000,
            "speed": max(0.5, min(2.5, float(args.speed))),
            "trim_silence": bool(args.trim_silence),
            "max_pause_ms": max(0.0, float(args.max_pause_ms)),
            "device": "cpu" if resolved_bk == "onnx" else str(args.device or "cuda"),
        }

    def _stat_config_mtime(self) -> int:
        if not self._config_path:
            return 0
        try:
            return os.stat(self._config_path).st_mtime_ns
        except OSError:
            return 0

    def _sync_config_if_changed(self) -> None:
        if self._explicit_idle_override or not self._config_path:
            return
        mt = self._stat_config_mtime()
        if mt and mt != self._config_mtime_ns:
            self._config_mtime_ns = mt
            new_val = _read_idle_unload_from_config(self._config_path, "voice", self._idle_unload_s)
            with self._cond:
                if abs(new_val - self._idle_unload_s) > 1e-6:
                    self._idle_unload_s = new_val
                    _append_model_log(
                        self._log_file, "voice",
                        f"Updated Kokoro TTS idle unload timeout to {int(round(new_val))}s from config"
                        if new_val > 0 else "Disabled Kokoro TTS idle unload (never) from config",
                    )
                    self._cond.notify_all()

    def start(self, *, eager: bool = True) -> None:
        self._reaper_thread = threading.Thread(target=self._reaper_loop, name="fogg-voice-reaper", daemon=True)
        self._reaper_thread.start()
        if eager:
            self.trigger_warmup(reason="startup")

    def _clear_worker_pool(self) -> None:
        with self._pool_lock:
            stale, self._worker_conns = self._worker_conns, []
        for _, _, conn in stale:
            try:
                conn.close()
            except Exception:
                pass

    def borrow_worker_conn(self, port: int, gen: int, timeout: float = 120.0) -> tuple[http.client.HTTPConnection, bool]:
        stale: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None
        with self._pool_lock:
            remaining: list[tuple[int, int, http.client.HTTPConnection]] = []
            for p, g, c in self._worker_conns:
                if p == port and g == gen:
                    remaining.append((p, g, c))
                else:
                    stale.append(c)
            while remaining and chosen is None:
                _, _, cand = remaining.pop()
                sock = getattr(cand, "sock", None)
                if sock is None:
                    stale.append(cand)
                    continue
                try:
                    # An idle HTTP/1.1 connection must not have pending unread bytes or EOF.
                    rlist, _, _ = select.select([sock], [], [], 0.0)
                    if rlist:
                        stale.append(cand)
                        continue
                except (OSError, ValueError):
                    stale.append(cand)
                    continue
                chosen = cand
            self._worker_conns = remaining
        for c in stale:
            try:
                c.close()
            except Exception:
                pass
        if chosen is not None:
            chosen.timeout = timeout
            try:
                if chosen.sock is not None:
                    chosen.sock.settimeout(timeout)
            except OSError:
                pass
            return chosen, True
        return _NoDelayHTTPConnection("127.0.0.1", port, timeout=timeout), False

    def return_worker_conn(self, port: int, gen: int, conn: http.client.HTTPConnection) -> None:
        with self._cond:
            ok = (not self._stop_requested) and self._state == "ready" and self._worker_port == port and self._generation == gen
        if not ok or getattr(conn, "sock", None) is None:
            try:
                conn.close()
            except Exception:
                pass
            return
        with self._pool_lock:
            if len(self._worker_conns) < self._max_pool_size:
                self._worker_conns.append((port, gen, conn))
                return
        try:
            conn.close()
        except Exception:
            pass

    def stop(self) -> None:
        proc = None
        with self._cond:
            self._stop_requested = True
            self._state = "stopped"
            proc, self._proc = self._proc, None
            self._worker_port = 0
            self._cond.notify_all()
        self._clear_worker_pool()
        if proc is not None:
            pid = getattr(proc, "pid", None)
            _terminate_proc(proc)
            _append_model_log(self._log_file, "voice", f"Stopped Kokoro TTS worker on shutdown (pid={pid})")
        if self._reaper_thread is not None and self._reaper_thread.is_alive():
            self._reaper_thread.join(timeout=2.0)

    def set_idle_unload_s(self, seconds: float, *, source: str = "api") -> float:
        val = max(0.0, float(seconds))
        with self._cond:
            self._idle_unload_s = val
            self._config_mtime_ns = self._stat_config_mtime()
            self._cond.notify_all()
        desc = f"{int(round(val))}s" if val > 0 else "never"
        _append_model_log(self._log_file, "voice", f"Set Kokoro TTS idle unload timeout to {desc} (source={source})")
        return val

    def _build_worker_argv(self, ready_fd: int) -> list[str]:
        a = self.args
        argv = [
            sys.executable, os.path.abspath(__file__),
            "--worker",
            "--parent-pid", str(os.getpid()),
            "--host", "127.0.0.1",
            "--port", "0",
            "--ready-fd", str(ready_fd),
            "--backend", str(getattr(a, "backend", DEFAULT_VOICE_BACKEND_PREF) or DEFAULT_VOICE_BACKEND_PREF),
            "--model", a.model or DEFAULT_MODEL,
            "--speaker", a.speaker or DEFAULT_SPEAKER,
            "--language", a.language or DEFAULT_LANGUAGE,
            "--speed", f"{float(a.speed):.4g}",
            "--max-pause-ms", f"{float(a.max_pause_ms):.4g}",
            "--trim-silence" if a.trim_silence else "--no-trim-silence",
            "--device", a.device or "cuda",
        ]
        onnx_dir = str(getattr(a, "onnx_dir", "") or "").strip()
        if onnx_dir:
            argv.extend(["--onnx-dir", onnx_dir])
        if a.no_warmup:
            argv.append("--no-warmup")
        if a.verbose:
            argv.append("--verbose")
        return argv

    def _spawn_default_worker(self) -> tuple[subprocess.Popen, int]:
        r_fd, w_fd = os.pipe()
        env = dict(os.environ)
        # Skip HuggingFace network HEAD checks whenever models are already cached (or loaded once).
        if self._resolved_backend == "pytorch" and not self._force_online:
            if (self._has_loaded_once and not self._error) or _hf_model_cached(self.args.model, self.args.speaker):
                env.setdefault("HF_HUB_OFFLINE", "1")
        elif self._force_online:
            env.pop("HF_HUB_OFFLINE", None)
        try:
            argv = self._build_worker_argv(w_fd)
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                pass_fds=(w_fd,),
                env=env,
            )
        except Exception:
            os.close(r_fd)
            os.close(w_fd)
            raise
        os.close(w_fd)
        buf = b""
        deadline = time.monotonic() + min(15.0, self._load_timeout_s)
        try:
            while time.monotonic() < deadline:
                if b"\n" in buf:
                    break
                if proc.poll() is not None:
                    raise RuntimeError(f"Kokoro worker exited before binding port (code={proc.returncode})")
                ready, _, _ = select.select([r_fd], [], [], 0.1)
                if ready:
                    chunk = os.read(r_fd, 256)
                    if not chunk:
                        break
                    buf += chunk
        finally:
            try:
                os.close(r_fd)
            except OSError:
                pass
        line = buf.decode("utf-8", errors="replace").strip().splitlines()
        if not line or not line[0].isdigit():
            _terminate_proc(proc)
            raise RuntimeError("Kokoro worker did not report listening port")
        return proc, int(line[0])

    def _check_worker_health(self, port: int) -> tuple[int, dict[str, Any] | None]:
        if self._worker_health_fn is not None:
            return self._worker_health_fn(port)
        return _http_get_json(port, "/health", timeout=1.0)

    def _start_loader_locked(self, reason: str) -> None:
        self._state = "loading"
        self._error = ""
        self._generation += 1
        gen = self._generation
        threading.Thread(
            target=self._load_worker,
            args=(gen, reason),
            name=f"fogg-voice-load-{gen}",
            daemon=True,
        ).start()

    def _start_worker_once(self, gen: int) -> tuple[Any, int, dict[str, Any]]:
        proc = None
        try:
            if self._spawn_fn is not None:
                proc, port = self._spawn_fn(self.args)
            else:
                proc, port = self._spawn_default_worker()

            deadline = time.monotonic() + self._load_timeout_s
            info: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                with self._cond:
                    if self._stop_requested or self._generation != gen:
                        _terminate_proc(proc)
                        return None, 0, {}
                if proc.poll() is not None:
                    raise RuntimeError(f"Kokoro worker exited during load (code={proc.returncode})")
                try:
                    code, data = self._check_worker_health(port)
                except OSError:
                    code, data = 0, None
                if code == 200 and isinstance(data, dict) and data.get("ready"):
                    info = data
                    break
                if isinstance(data, dict) and data.get("status") == "error":
                    raise RuntimeError(str(data.get("error") or "Kokoro worker load error"))
                time.sleep(min(0.03, self._poll_interval_s))
            if info is None:
                raise TimeoutError(f"Kokoro worker did not become ready within {self._load_timeout_s:.0f}s")
            return proc, port, info
        except Exception:
            _terminate_proc(proc)
            raise

    def _load_worker(self, gen: int, reason: str) -> None:
        t0 = time.monotonic()
        _append_model_log(
            self._log_file, "voice",
            f"Loading Kokoro TTS worker ({self._cached_health['model']} on {self._cached_health['device']}, reason={reason})...",
        )
        proc = None
        try:
            try:
                proc, port, info = self._start_worker_once(gen)
            except Exception as first_exc:
                with self._cond:
                    cancelled = self._stop_requested or self._generation != gen
                can_cpu_retry = (
                    not cancelled
                    and not self._cpu_fallback
                    and self._resolved_backend == "pytorch"
                    and str(getattr(self.args, "device", "cuda") or "cuda").startswith("cuda")
                )
                if not can_cpu_retry:
                    raise
                _append_model_log(
                    self._log_file, "voice",
                    f"Kokoro CUDA worker failed ({first_exc}); retrying on CPU...",
                )
                self.args.device = "cpu"
                self._cpu_fallback = True
                self._cached_health["device"] = "cpu"
                proc, port, info = self._start_worker_once(gen)

            if proc is None:
                return

            elapsed = time.monotonic() - t0
            pid = getattr(proc, "pid", None)
            with self._cond:
                if self._stop_requested or self._generation != gen:
                    _terminate_proc(proc)
                    return
                self._proc = proc
                self._worker_port = port
                self._state = "ready"
                self._ever_ready = True
                self._has_loaded_once = True
                self._force_online = False
                self._error = ""
                self._last_activity = time.monotonic()
                for k in ("backend", "native_speed", "model", "model_type", "device", "cpu_fallback", "speaker", "language", "sample_rate", "speed", "trim_silence", "max_pause_ms"):
                    if k in info:
                        self._cached_health[k] = info[k]
                if self._cpu_fallback:
                    self._cached_health["cpu_fallback"] = True
                    self._cached_health["device"] = "cpu"
                self._cond.notify_all()
            _append_model_log(
                self._log_file, "voice",
                f"Kokoro TTS worker ready in {elapsed:.2f}s (pid={pid}, port={port}, backend={self._cached_health.get('backend')}, device={self._cached_health.get('device')}, reason={reason})",
            )
        except Exception as exc:
            _terminate_proc(proc)
            err_msg = str(exc)
            with self._cond:
                if self._generation == gen and not self._stop_requested:
                    self._proc = None
                    self._worker_port = 0
                    self._state = "error"
                    self._error = err_msg
                    self._cond.notify_all()
            _append_model_log(self._log_file, "voice", f"Kokoro TTS worker failed to load: {err_msg}")

    def _finish_unload(self, proc: Any, reason: str, idle_s: float | None = None) -> None:
        self._clear_worker_pool()
        pid = getattr(proc, "pid", None)
        extra = f" after {idle_s:.0f}s idle" if idle_s is not None else f" (reason={reason})"
        uses_cuda = self._cached_health.get("backend") != "kokoro-onnx" and str(self.args.device or "cuda").startswith("cuda")
        ctx_note = "releasing CUDA context" if uses_cuda else "freeing memory"
        done_note = "CUDA context released" if uses_cuda else "memory freed"
        _append_model_log(self._log_file, "voice", f"Unloading Kokoro TTS worker{extra} ({ctx_note}, pid={pid})")
        _terminate_proc(proc)
        _append_model_log(self._log_file, "voice", f"Unloaded Kokoro TTS worker (pid={pid}, {done_note})")
        with self._cond:
            if self._stop_requested:
                self._state = "stopped"
                self._cond.notify_all()
                return
            self._state = "standby"
            want_warm = self._warmup_after_unload
            self._warmup_after_unload = False
            if want_warm or self._active_requests > 0:
                self._start_loader_locked("warmup" if want_warm else "request")
            self._cond.notify_all()

    def _reaper_loop(self) -> None:
        while True:
            self._sync_config_if_changed()
            proc_to_stop = None
            worker_exited = False
            idle_elapsed = 0.0
            with self._cond:
                if self._stop_requested:
                    return
                if self._state == "ready" and self._proc is not None and self._proc.poll() is not None:
                    pid = getattr(self._proc, "pid", None)
                    self._proc = None
                    self._worker_port = 0
                    self._state = "standby"
                    _append_model_log(self._log_file, "voice", f"Kokoro TTS worker exited unexpectedly (pid={pid}); returning to standby")
                    self._cond.notify_all()
                    worker_exited = True
                else:
                    wait_s = self._poll_interval_s
                    if (
                        self._state == "ready"
                        and not self._keep_resident
                        and self._idle_unload_s > 0
                        and self._active_requests == 0
                    ):
                        idle_elapsed = time.monotonic() - self._last_activity
                        remaining = self._idle_unload_s - idle_elapsed
                        if remaining <= 0:
                            proc_to_stop, self._proc = self._proc, None
                            self._worker_port = 0
                            self._state = "unloading"
                            self._cond.notify_all()
                        else:
                            wait_s = min(self._poll_interval_s, max(0.02, remaining))
                    if proc_to_stop is None:
                        self._cond.wait(timeout=wait_s)
                        continue
            if worker_exited:
                self._clear_worker_pool()
                continue
            self._finish_unload(proc_to_stop, reason="idle", idle_s=idle_elapsed)

    def trigger_warmup(self, reason: str = "warmup") -> dict[str, Any]:
        with self._cond:
            if self._stop_requested:
                return self._health_locked()
            self._last_activity = time.monotonic()
            if self._state == "ready" and self._proc is not None and self._proc.poll() is not None:
                self._proc = None
                self._worker_port = 0
                self._state = "standby"
            if self._state in ("standby", "error"):
                self._start_loader_locked(reason)
            elif self._state == "unloading":
                self._warmup_after_unload = True
            return self._health_locked()

    def unload_now(self, reason: str = "manual") -> dict[str, Any]:
        proc_to_stop = None
        with self._cond:
            if self._state != "ready" or self._proc is None:
                return {"unloaded": False, "state": self._state, "loaded": self._state == "ready"}
            if self._active_requests > 0:
                return {"unloaded": False, "busy": True, "state": self._state, "loaded": True}
            proc_to_stop, self._proc = self._proc, None
            self._worker_port = 0
            self._state = "unloading"
            self._cond.notify_all()
        self._finish_unload(proc_to_stop, reason=reason)
        return {"unloaded": True, "state": "standby", "loaded": False}

    def acquire_worker(self, reason: str = "request", timeout_s: float | None = None) -> tuple[int, int]:
        deadline = time.monotonic() + (self._load_timeout_s if timeout_s is None else max(1.0, float(timeout_s)))
        with self._cond:
            self._active_requests += 1
            self._last_activity = time.monotonic()
            try:
                while True:
                    if self._stop_requested:
                        raise RuntimeError("Voice server shutting down")
                    if self._state == "ready":
                        if self._proc is not None and self._proc.poll() is not None:
                            self._proc = None
                            self._worker_port = 0
                            self._state = "standby"
                        else:
                            return self._worker_port, self._generation
                    if self._state in ("standby", "error"):
                        self._start_loader_locked(reason)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Timed out waiting for Kokoro voice worker to load")
                    self._cond.wait(timeout=min(0.5, remaining))
                    if self._state == "error":
                        raise RuntimeError(self._error or "Kokoro voice worker failed to load")
            except BaseException:
                self._active_requests = max(0, self._active_requests - 1)
                self._last_activity = time.monotonic()
                self._cond.notify_all()
                raise

    def release_worker(self) -> None:
        with self._cond:
            self._active_requests = max(0, self._active_requests - 1)
            self._last_activity = time.monotonic()
            self._cond.notify_all()

    def mark_worker_crashed(self, generation: int) -> None:
        proc = None
        with self._cond:
            if self._generation == generation and self._state == "ready":
                proc, self._proc = self._proc, None
                self._worker_port = 0
                self._state = "standby"
                self._cond.notify_all()
        self._clear_worker_pool()
        if proc is not None:
            _terminate_proc(proc)

    def cancel_active(self) -> None:
        with self._cond:
            port = self._worker_port if self._state == "ready" else 0
        if port <= 0:
            return
        try:
            conn = _NoDelayHTTPConnection("127.0.0.1", port, timeout=1.0)
            try:
                conn.request("POST", "/cancel", body=b"", headers={"Content-Length": "0", "Connection": "close"})
                conn.getresponse().read()
            finally:
                conn.close()
        except OSError:
            pass

    def _health_locked(self) -> dict[str, Any]:
        if self._state == "ready" and self._proc is not None and self._proc.poll() is not None:
            self._proc = None
            self._worker_port = 0
            self._state = "standby"
        loaded = self._state == "ready"
        ready = loaded or (self._ever_ready and self._state in ("standby", "loading", "unloading"))
        return {
            **self._cached_health,
            "ready": ready,
            "loaded": loaded,
            "warming": self._state == "loading",
            "status": self._state,
            "error": self._error,
            "idle_unload_s": self._idle_unload_s,
            "keep_resident": self._keep_resident,
            "active_requests": self._active_requests,
        }

    def health(self) -> dict[str, Any]:
        with self._cond:
            return self._health_locked()


def make_proxy_handler(supervisor: VoiceWorkerSupervisor):
    class ProxyHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            _enable_tcp_nodelay(self.connection)

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - " + fmt, self.address_string(), *args)

        def _want_keep_alive(self) -> bool:
            conn_hdr = (self.headers.get("Connection") or "").strip().lower()
            if conn_hdr == "close":
                return False
            if self.request_version == "HTTP/1.0":
                return conn_hdr == "keep-alive"
            return True

        def _send_json(self, code: int, payload: dict[str, Any], *, keep_alive: bool | None = None) -> None:
            if keep_alive is None:
                keep_alive = self._want_keep_alive()
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive" if keep_alive else "close")
                self.end_headers()
                self.wfile.write(body)
                if not keep_alive:
                    self.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/health", "/"):
                info = supervisor.health()
                self._send_json(200 if info["ready"] else 503, info)
            else:
                self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            keep_alive = self._want_keep_alive()
            if path in ("/cancel", "/warmup", "/unload"):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if 0 < length <= 65536:
                    self.rfile.read(length)
                can_ka = keep_alive and (0 <= length <= 65536)
                if path == "/cancel":
                    supervisor.cancel_active()
                    self._send_json(200, {"cancelled": True}, keep_alive=can_ka)
                elif path == "/warmup":
                    self._send_json(200, supervisor.trigger_warmup(reason="warmup"), keep_alive=can_ka)
                else:
                    self._send_json(200, supervisor.unload_now(reason="manual"), keep_alive=can_ka)
                return
            if path == "/config":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(data, dict) or "idle_unload_s" not in data:
                        self._send_json(400, {"error": "missing idle_unload_s"}, keep_alive=keep_alive)
                        return
                    val = supervisor.set_idle_unload_s(float(data["idle_unload_s"]), source="api")
                except Exception as e:
                    self._send_json(400, {"error": f"bad config: {e}"}, keep_alive=False)
                    return
                self._send_json(200, {"idle_unload_s": val}, keep_alive=keep_alive)
                return
            if path not in ("/stream", "/speak"):
                self._send_json(404, {"error": "not found"}, keep_alive=False)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length < 0 or length > 8 * 1024 * 1024:
                self._send_json(400, {"error": "invalid content length"}, keep_alive=False)
                return
            body = self.rfile.read(length) if length > 0 else b""
            fwd_headers = {
                "Content-Type": self.headers.get("Content-Type") or "text/plain; charset=utf-8",
                "Content-Length": str(len(body)),
                "Connection": "keep-alive",
            }
            for _, hdr, _ in _OPT_SPECS:
                val = self.headers.get(hdr)
                if val is not None:
                    fwd_headers[hdr] = val
            self._proxy_synthesis(path, body, fwd_headers, keep_alive=keep_alive)

        def _proxy_synthesis(
            self,
            route: str,
            body: bytes,
            fwd_headers: dict[str, str],
            *,
            keep_alive: bool = False,
        ) -> None:
            for attempt in range(2):
                try:
                    worker_port, gen = supervisor.acquire_worker(reason="request")
                except Exception as e:
                    self._send_json(503, {"error": str(e), **supervisor.health()}, keep_alive=keep_alive)
                    return
                headers_sent = False
                reusable = False
                conn: http.client.HTTPConnection | None = None
                try:
                    conn, reused = supervisor.borrow_worker_conn(worker_port, gen, timeout=120)
                    try:
                        conn.request("POST", self.path, body=body, headers=fwd_headers)
                        resp = conn.getresponse()
                    except (OSError, http.client.HTTPException):
                        if not reused:
                            raise
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = _NoDelayHTTPConnection("127.0.0.1", worker_port, timeout=120)
                        conn.request("POST", self.path, body=body, headers=fwd_headers)
                        resp = conn.getresponse()
                    if resp.status != 200:
                        err_body = resp.read()
                        reusable = (not resp.will_close) and resp.isclosed()
                        ctype = resp.getheader("Content-Type") or "application/json"
                        self.send_response(resp.status)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(err_body)))
                        self.send_header("Connection", "keep-alive" if keep_alive else "close")
                        self.end_headers()
                        if not keep_alive:
                            self.close_connection = True
                        headers_sent = True
                        self.wfile.write(err_body)
                        return
                    if route == "/stream":
                        self.send_response(200)
                        for h in ("Content-Type", "X-Sample-Rate", "X-Channels", "X-Sample-Width"):
                            hv = resp.getheader(h)
                            if hv is not None:
                                self.send_header(h, hv)
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Connection", "keep-alive" if keep_alive else "close")
                        self.end_headers()
                        if not keep_alive:
                            self.close_connection = True
                        headers_sent = True
                        while True:
                            chunk = resp.read1(16384)
                            if not chunk:
                                break
                            self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                            self.wfile.flush()
                        reusable = (not resp.will_close) and resp.isclosed()
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    else:
                        data = resp.read()
                        reusable = (not resp.will_close) and resp.isclosed()
                        self.send_response(200)
                        self.send_header("Content-Type", resp.getheader("Content-Type") or "audio/wav")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Connection", "keep-alive" if keep_alive else "close")
                        self.end_headers()
                        if not keep_alive:
                            self.close_connection = True
                        headers_sent = True
                        self.wfile.write(data)
                    return
                except (BrokenPipeError, ConnectionResetError) as e:
                    if headers_sent:
                        self.close_connection = True
                        log.info("Client disconnected mid-stream (barge-in); closing worker stream")
                        return
                    if attempt == 0:
                        supervisor.mark_worker_crashed(gen)
                        continue
                    self._send_json(502, {"error": f"Voice worker disconnected: {e}"}, keep_alive=False)
                    return
                except (OSError, http.client.HTTPException) as e:
                    if not headers_sent and attempt == 0:
                        supervisor.mark_worker_crashed(gen)
                        continue
                    log.exception("Voice worker proxy error")
                    if not headers_sent:
                        self._send_json(502, {"error": f"Voice worker failed: {e}"}, keep_alive=False)
                    else:
                        self.close_connection = True
                    return
                finally:
                    if conn is not None:
                        if reusable:
                            supervisor.return_worker_conn(worker_port, gen, conn)
                        else:
                            try:
                                conn.close()
                            except Exception:
                                pass
                    supervisor.release_worker()

    return ProxyHandler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(description="Local streaming TTS server for Fogg (Kokoro-82M)")
    p.add_argument("--host", default=env("FOGG_VOICE_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(env("FOGG_VOICE_PORT", "8177")))
    p.add_argument("--backend", default=env("FOGG_VOICE_BACKEND", DEFAULT_VOICE_BACKEND_PREF),
                   help="TTS backend: auto (prefers kokoro-onnx if installed), onnx, or pytorch")
    p.add_argument("--onnx-dir", default=env("FOGG_VOICE_ONNX_DIR", ""),
                   help="Directory for Kokoro ONNX model and voices archive")
    p.add_argument("--model", default=env("FOGG_VOICE_MODEL", DEFAULT_MODEL))
    p.add_argument("--speaker", default=env("FOGG_VOICE_SPEAKER", DEFAULT_SPEAKER))
    p.add_argument("--language", default=env("FOGG_VOICE_LANGUAGE", DEFAULT_LANGUAGE))
    p.add_argument("--speed", type=float, default=float(env("FOGG_VOICE_SPEED", str(DEFAULT_SPEED))))
    p.add_argument("--trim-silence", action=argparse.BooleanOptionalAction,
                   default=env("FOGG_VOICE_TRIM_SILENCE", "1").lower() not in ("0", "false", "no", "off"))
    p.add_argument("--max-pause-ms", type=float, default=float(env("FOGG_VOICE_MAX_PAUSE_MS", str(DEFAULT_MAX_PAUSE_MS))))
    p.add_argument("--device", default=env("FOGG_VOICE_DEVICE", "cuda"))
    p.add_argument("--idle-unload-s", type=float, default=None,
                   help="Seconds of inactivity before unloading Kokoro worker (0 = never; defaults to config/300s)")
    p.add_argument("--config", default=env("FOGG_CONFIG", ""),
                   help="Optional Fogg config.toml path for reading/watching speech.idle_unload_s")
    p.add_argument("--log-file", default=env("FOGG_MODEL_LOG", ""),
                   help="Optional runtime log file for load/unload events")
    p.add_argument("--lazy", action="store_true", help="Start in standby and load Kokoro on first request/warmup")
    p.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--ready-fd", type=int, default=-1, help=argparse.SUPPRESS)
    p.add_argument("--no-warmup", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def build_engine(args: argparse.Namespace) -> KokoroVoiceEngine | KokoroOnnxVoiceEngine:
    backend = resolve_voice_backend(getattr(args, "backend", DEFAULT_VOICE_BACKEND_PREF))
    if backend == "onnx":
        return KokoroOnnxVoiceEngine(
            model_id=args.model or DEFAULT_MODEL,
            device="cpu",
            speaker=args.speaker,
            language=args.language,
            speed=args.speed,
            trim_silence=args.trim_silence,
            max_pause_ms=args.max_pause_ms,
            warmup=not args.no_warmup,
            onnx_dir=getattr(args, "onnx_dir", "") or "",
        )
    return KokoroVoiceEngine(
        model_id=args.model or DEFAULT_MODEL,
        device=args.device,
        speaker=args.speaker,
        language=args.language,
        speed=args.speed,
        trim_silence=args.trim_silence,
        max_pause_ms=args.max_pause_ms,
        warmup=not args.no_warmup,
    )


def _run_worker(args: argparse.Namespace) -> int:
    engine = build_engine(args)
    server = ReusableThreadingHTTPServer((args.host, args.port), make_handler(engine))
    actual_port = server.server_address[1]
    if args.ready_fd >= 0:
        try:
            os.write(args.ready_fd, f"{actual_port}\n".encode("ascii"))
        finally:
            try:
                os.close(args.ready_fd)
            except OSError:
                pass
    log.info("Kokoro worker listening on http://%s:%d (loading Kokoro-82M in background...)", args.host, actual_port)

    def _load_worker() -> None:
        try:
            engine.load()
        except Exception as e:
            engine.status, engine.error = "error", str(e)
            log.exception("Failed to load Kokoro voice engine")

    threading.Thread(target=_load_worker, daemon=True).start()
    shutdown = lambda *_: (log.info("Shutting down Kokoro worker..."), threading.Thread(target=server.shutdown, daemon=True).start())
    _start_parent_watchdog(args.parent_pid, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if args.worker:
        return _run_worker(args)

    cfg_path = args.config or os.path.expanduser("~/.config/fogg/config.toml")
    explicit_idle = args.idle_unload_s is not None
    if explicit_idle:
        idle_s = max(0.0, float(args.idle_unload_s))
    else:
        env_idle = os.environ.get("FOGG_VOICE_IDLE_UNLOAD_S")
        if env_idle is not None and env_idle.strip():
            idle_s = max(0.0, float(env_idle))
            explicit_idle = True
        else:
            idle_s = _read_idle_unload_from_config(cfg_path, "voice", DEFAULT_IDLE_UNLOAD_S)

    supervisor = VoiceWorkerSupervisor(
        args,
        idle_unload_s=idle_s,
        explicit_idle_override=explicit_idle,
        config_path=cfg_path if os.path.isfile(cfg_path) else args.config,
        log_file=args.log_file,
    )
    server = ReusableThreadingHTTPServer((args.host, args.port), make_proxy_handler(supervisor))
    desc = "resident" if supervisor._keep_resident else (f"{int(round(idle_s))}s" if idle_s > 0 else "never")
    log.info("Listening on http://%s:%d (Kokoro supervisor, idle_unload=%s)", args.host, args.port, desc)
    supervisor.start(eager=not args.lazy)
    shutdown = lambda *_: (log.info("Shutting down voice server..."), threading.Thread(target=server.shutdown, daemon=True).start())
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        supervisor.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
