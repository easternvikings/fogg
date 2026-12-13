#!/usr/bin/env python3
"""Minimal local Whisper HTTP server & idle-unloading proxy for Fogg.

Implements the `POST /inference` (multipart/form-data) + `GET /health`
contract used by `whisper-server` (`whisper_infer_url` in `fogg_core/audio.py`).

Two modes:
1. Default user-space mode: runs `faster-whisper` (`~/.local/share/fogg/stt-venv`),
   optionally on a private owner-only (`0600`) Unix domain socket with bearer auth.
2. `--proxy-whisper` mode (pure Python stdlib, zero CUDA context): supervises a
   native `whisper-server` child process on an ephemeral localhost port, stopping
   it after `idle_unload_s` seconds of inactivity so NVIDIA GPUs release CUDA and
   drop to P8 idle power, and reloading it on demand (or via `POST /warmup`).
"""

import argparse
from collections import deque
import concurrent.futures
from email.parser import BytesParser
from email.policy import default as email_default_policy
import gc
import glob
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import ipaddress
import json
import logging
import math
import os
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
import tomllib
import unicodedata
import urllib.parse
import uuid
import wave

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    from faster_whisper import WhisperModel
except ImportError:  # pragma: no cover
    WhisperModel = None  # type: ignore[assignment]

try:
    import sherpa_onnx
except ImportError:  # pragma: no cover
    sherpa_onnx = None  # type: ignore[assignment]

log = logging.getLogger("fogg.stt")
DEFAULT_IDLE_UNLOAD_S = 300.0


def _parse_multipart(content_type: str, body: bytes):
    """Parse multipart/form-data without deprecated `cgi`. Returns (fields, file_bytes)."""
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = BytesParser(policy=email_default_policy).parsebytes(header + body)
    fields: dict[str, str] = {}
    file_bytes = b""
    if not msg.is_multipart():
        return fields, file_bytes
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        if name == "file":
            file_bytes = payload
        else:
            fields[name] = payload.decode("utf-8", errors="replace")
    return fields, file_bytes


def _wav_to_audio_input(wav_bytes: bytes):
    """Fast-path 16 kHz mono s16le WAV directly to float32 numpy; otherwise pass BytesIO."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if wf.getnchannels() == 1 and wf.getsampwidth() == 2 and wf.getframerate() == 16000:
                raw = wf.readframes(wf.getnframes())
                if not raw:
                    return np.zeros(0, dtype=np.float32)
                return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        pass
    return io.BytesIO(wav_bytes)


def _read_auth_token(token_file: str) -> str:
    if not token_file:
        return os.environ.get("FOGG_STT_TOKEN", "").strip()
    st = os.lstat(token_file)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
        raise RuntimeError(f"Refusing insecure token file: {token_file}")
    with open(token_file, encoding="utf-8") as fh:
        tok = fh.read().strip()
    if not tok:
        raise RuntimeError(f"Empty token file: {token_file}")
    return tok


_DEFAULT_SPEAKER_MODEL_FILENAME = "wespeaker_en_voxceleb_resnet34_LM.onnx"
_UNLOCK_SPEECH_ABS_FLOOR = 0.003
_UNLOCK_FRAME_MS = 20


def _is_local_client(client_address) -> bool:
    """Return True for Unix domain sockets or loopback TCP addresses (127.0.0.0/8, ::1)."""
    if not isinstance(client_address, tuple) or not client_address:
        return True
    host = str(client_address[0] or "").strip()
    if not host or host == "unix":
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        if getattr(ip, "ipv4_mapped", None) is not None:
            ip = ip.ipv4_mapped
        return bool(ip.is_loopback)
    except ValueError:
        return host == "localhost"


def _read_body_into_bytearray(rfile, length: int) -> bytearray:
    buf = bytearray(max(0, length))
    if length <= 0:
        return buf
    readinto = getattr(rfile, "readinto", None)
    if callable(readinto):
        view = memoryview(buf)
        got = 0
        try:
            while got < length:
                n = readinto(view[got:])
                if not n:
                    break
                got += n
        finally:
            view.release()
        if got < length:
            del buf[got:]
        return buf
    data = rfile.read(length) or b""
    buf[:len(data)] = data
    if len(data) < length:
        del buf[len(data):]
    return buf


def _zero_bytearray(buf) -> None:
    if isinstance(buf, bytearray) and buf:
        buf[:] = bytes(len(buf))
        buf.clear()


def _zero_samples(samples) -> None:
    if samples is None:
        return
    if np is not None and isinstance(samples, np.ndarray):
        samples.fill(0.0)
    elif isinstance(samples, list):
        samples.clear()


def _normalize_unlock_transcript(text: str) -> str:
    """Minimal unlock normalization: NFKC, lowercase, strip punctuation, collapse whitespace."""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    out: list[str] = []
    for ch in s:
        if ch in ("'", "\u2019", "\u2018", "`"):
            continue
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("P", "S"):
            out.append(" ")
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _compute_speech_ms(samples, sample_rate: int = 16000) -> int:
    """Compute energy/VAD-based active speech duration in milliseconds."""
    n = len(samples)
    sr = max(8000, int(sample_rate or 16000))
    if n <= 0:
        return 0
    frame_len = max(1, int(round(sr * (_UNLOCK_FRAME_MS / 1000.0))))
    frame_rms: list[float] = []
    frame_sizes: list[int] = []
    if np is not None and isinstance(samples, np.ndarray):
        full = (n // frame_len) * frame_len
        if full > 0:
            blocks = samples[:full].reshape(-1, frame_len)
            rms_vals = np.sqrt(np.mean(blocks * blocks, axis=1))
            frame_rms.extend(float(v) for v in rms_vals)
            frame_sizes.extend([frame_len] * len(rms_vals))
        if n > full:
            tail = samples[full:]
            frame_rms.append(float(np.sqrt(np.mean(tail * tail))))
            frame_sizes.append(n - full)
    else:
        for i in range(0, n, frame_len):
            chunk = samples[i:i + frame_len]
            m = len(chunk)
            if m <= 0:
                continue
            frame_rms.append((sum(float(x) * float(x) for x in chunk) / m) ** 0.5)
            frame_sizes.append(m)
    if not frame_rms:
        return 0
    peak_rms = max(frame_rms)
    if peak_rms < _UNLOCK_SPEECH_ABS_FLOOR:
        return 0
    sorted_rms = sorted(frame_rms)
    noise_floor = sorted_rms[len(sorted_rms) // 5]
    if peak_rms > noise_floor * 2.5:
        threshold = max(_UNLOCK_SPEECH_ABS_FLOOR, noise_floor * 2.0, peak_rms * 0.10)
    else:
        threshold = max(_UNLOCK_SPEECH_ABS_FLOOR, peak_rms * 0.15)
    speech_samples = sum(sz for r, sz in zip(frame_rms, frame_sizes) if r >= threshold)
    duration_ms = int(round(n * 1000.0 / sr))
    return min(duration_ms, int(round(speech_samples * 1000.0 / sr)))


def _decode_wav_to_pcm_bytearray(wav_data: bytes | bytearray) -> tuple[bytearray, int]:
    try:
        with wave.open(io.BytesIO(wav_data), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate() or 16000
            if ch != 1 or sw != 2:
                raise ValueError("wav must be 16-bit mono PCM")
            frames = wf.readframes(wf.getnframes())
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"invalid wav audio: {exc}") from exc
    if len(frames) < 2:
        raise ValueError("empty audio")
    return bytearray(frames), max(8000, min(48000, int(sr)))


def _parse_unlock_audio(
    content_type: str,
    raw_buf: bytearray,
    default_sample_rate: int = 16000,
) -> tuple[bytearray, int]:
    """Parse `/unlock/extract` body (raw PCM, WAV, or multipart `file`) into `(pcm_bytearray, sample_rate)`."""
    if not raw_buf:
        raise ValueError("empty audio")
    ctype = str(content_type or "").lower()
    sr = max(8000, min(48000, int(default_sample_rate or 16000)))
    if "multipart/form-data" in ctype:
        fields, file_bytes = _parse_multipart(content_type, bytes(raw_buf))
        if not file_bytes:
            raise ValueError("empty audio")
        if "sample_rate" in fields:
            try:
                sr = max(8000, min(48000, int(fields["sample_rate"])))
            except ValueError:
                pass
        if len(file_bytes) >= 12 and file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WAVE":
            return _decode_wav_to_pcm_bytearray(file_bytes)
        if len(file_bytes) < 2:
            raise ValueError("empty audio")
        return bytearray(file_bytes), sr
    is_wav_hdr = len(raw_buf) >= 12 and raw_buf[:4] == b"RIFF" and raw_buf[8:12] == b"WAVE"
    if "audio/wav" in ctype or "audio/x-wav" in ctype or "audio/wave" in ctype or is_wav_hdr:
        return _decode_wav_to_pcm_bytearray(raw_buf)
    if len(raw_buf) < 2:
        raise ValueError("empty audio")
    return raw_buf, sr


def _is_regular_file(path: str) -> bool:
    """Return True iff `path` is an existing regular file and NOT a symlink."""
    if not path:
        return False
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _discover_default_speaker_model(config_path: str = "") -> str:
    """Locate a configured or installed WeSpeaker ONNX file on demand (never downloads)."""
    env_spk = os.environ.get("FOGG_SPEAKER_MODEL", "").strip()
    if env_spk:
        cand = os.path.expanduser(env_spk)
        return cand if _is_regular_file(cand) else ""
    if config_path and _is_regular_file(config_path):
        try:
            with open(config_path, "rb") as fh:
                cfg = tomllib.load(fh)
            for section in ("unlock", "subtitles"):
                tbl = cfg.get(section)
                if isinstance(tbl, dict):
                    raw = str(tbl.get("speaker_model") or "").strip()
                    if raw and raw.lower() != "auto":
                        p = os.path.expanduser(raw)
                        cand = os.path.join(p, _DEFAULT_SPEAKER_MODEL_FILENAME) if os.path.isdir(p) else p
                        return cand if _is_regular_file(cand) else ""
        except (OSError, tomllib.TOMLDecodeError):
            pass
    env_models = os.environ.get("FOGG_MODELS_DIR", "").strip()
    if env_models:
        root = os.path.expanduser(env_models)
        for cand in (
            os.path.join(root, "sherpa-onnx", "speaker", _DEFAULT_SPEAKER_MODEL_FILENAME),
            os.path.join(root, "speaker", _DEFAULT_SPEAKER_MODEL_FILENAME),
            os.path.join(root, _DEFAULT_SPEAKER_MODEL_FILENAME),
        ):
            if _is_regular_file(cand):
                return cand
        return ""
    candidates: list[str] = []
    env_data = os.environ.get("FOGG_DATA_DIR", "").strip()
    if env_data:
        candidates.append(os.path.join(os.path.expanduser(env_data), "models", "sherpa-onnx", "speaker", _DEFAULT_SPEAKER_MODEL_FILENAME))
    candidates.append(os.path.expanduser(f"~/.local/share/fogg/models/sherpa-onnx/speaker/{_DEFAULT_SPEAKER_MODEL_FILENAME}"))
    for cand in candidates:
        if _is_regular_file(cand):
            return cand
    return ""


class _SpeakerExtractor:
    """Lazy-loaded CPU `sherpa_onnx.SpeakerEmbeddingExtractor` with warmup & idle unload."""

    def __init__(
        self,
        model_path: str = "",
        *,
        threads: int = 4,
        config_path: str = "",
        log_file: str = "",
        auto_discover: bool = False,
        extractor_factory=None,
    ) -> None:
        self._explicit_model_path = os.path.expanduser(str(model_path or "").strip())
        self.threads = min(4, max(2, int(threads or 2)))
        self._config_path = str(config_path or "")
        self._log_file = str(log_file or "")
        self._auto_discover = bool(auto_discover)
        self._factory = extractor_factory

        self._cond = threading.Condition()
        self._infer_lock = threading.Lock()
        self._extractor = None
        self._loaded_path = ""
        self._loading = False
        self._generation = 0
        self._error = ""
        self._stop_requested = False

    def resolve_path(self) -> str:
        if self._explicit_model_path:
            return self._explicit_model_path
        if self._auto_discover:
            return _discover_default_speaker_model(self._config_path)
        return ""

    def is_configured(self) -> bool:
        if self._factory is not None:
            return True
        p = self.resolve_path()
        return bool(_is_regular_file(p) and sherpa_onnx is not None)

    def is_loaded(self) -> bool:
        with self._cond:
            return self._extractor is not None

    def health_fields(self) -> dict:
        p = self.resolve_path()
        with self._cond:
            loaded = self._extractor is not None
            warming = self._loading
            err = self._error
            model_path = self._loaded_path or p
        if model_path:
            model_name = os.path.basename(model_path)
        elif self._factory is not None:
            model_name = "speaker-custom"
        else:
            model_name = ""
        available = loaded or (self._factory is not None) or bool(_is_regular_file(p) and sherpa_onnx is not None)
        return {
            "speaker_ready": bool(available and not err),
            "speaker_loaded": loaded,
            "speaker_warming": warming,
            "speaker_model": model_name,
        }

    def _build_default_extractor(self, model_path: str):
        if sherpa_onnx is None:
            raise LookupError("sherpa-onnx is required for speaker embedding extraction")
        if model_path and os.path.islink(model_path):
            raise LookupError("refusing symlink speaker model")
        if not _is_regular_file(model_path):
            raise LookupError("speaker model not found")
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=model_path,
            num_threads=self.threads,
            debug=False,
            provider="cpu",
        )
        if hasattr(cfg, "validate") and not cfg.validate():
            raise RuntimeError(f"invalid speaker model: {os.path.basename(model_path)}")
        return sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def ensure_loaded(self, reason: str = "unlock"):
        with self._cond:
            if self._stop_requested:
                raise RuntimeError("speaker extractor stopping")
            if self._extractor is not None:
                return self._extractor
            if self._loading:
                while self._loading and not self._stop_requested:
                    self._cond.wait(timeout=0.2)
                if self._extractor is not None:
                    return self._extractor
                raise RuntimeError(self._error or "speaker extractor failed to load")
            self._loading = True
            self._error = ""
            self._generation += 1
            gen = self._generation
            self._cond.notify_all()

        t0 = time.monotonic()
        model_path = ""
        try:
            if self._factory is not None:
                model_path = self.resolve_path()
                ext = self._factory(self)
            else:
                model_path = self.resolve_path()
                if not model_path:
                    raise LookupError("speaker model not configured")
                if os.path.islink(model_path):
                    raise LookupError("refusing symlink speaker model")
                if not _is_regular_file(model_path):
                    raise LookupError("speaker model not found")
                ext = self._build_default_extractor(model_path)
            elapsed = time.monotonic() - t0
            with self._cond:
                if self._stop_requested or self._generation != gen:
                    self._loading = False
                    self._cond.notify_all()
                    raise RuntimeError("speaker extractor unloaded")
                self._extractor = ext
                self._loaded_path = model_path
                self._error = ""
                self._loading = False
                self._cond.notify_all()
            mname = os.path.basename(model_path) if model_path else "speaker-custom"
            _append_model_log(
                self._log_file,
                f"Speaker extractor ready in {elapsed:.2f}s (model={mname}, threads={self.threads}, provider=cpu, reason={reason})",
            )
            return ext
        except Exception as exc:
            err = str(exc)
            with self._cond:
                if self._generation == gen:
                    self._extractor = None
                    self._loading = False
                    self._error = "" if isinstance(exc, LookupError) else err
                    self._cond.notify_all()
            if not isinstance(exc, LookupError):
                _append_model_log(self._log_file, f"Speaker extractor failed to load: {err}")
            raise

    def warm(self, reason: str = "warmup") -> bool:
        if not self.is_configured():
            return False
        with self._cond:
            if self._stop_requested or self._extractor is not None or self._loading:
                return False

        def _bg():
            try:
                self.ensure_loaded(reason=reason)
            except Exception:
                pass

        threading.Thread(target=_bg, name="fogg-speaker-warmup", daemon=True).start()
        return True

    def extract(self, samples, sample_rate: int = 16000) -> list[float]:
        ext = self.ensure_loaded(reason="unlock")
        with self._infer_lock:
            stream = ext.create_stream()
            stream.accept_waveform(sample_rate, samples)
            stream.input_finished()
            if hasattr(ext, "is_ready") and not ext.is_ready(stream):
                return []
            raw = ext.compute(stream)
        emb = [float(x) for x in raw]
        if not emb or not all(math.isfinite(x) for x in emb):
            raise RuntimeError("invalid speaker embedding output")
        return emb

    def unload(self, reason: str = "idle", idle_s: float | None = None) -> bool:
        with self._cond:
            if self._extractor is None:
                return False
            model_name = os.path.basename(self._loaded_path) if self._loaded_path else "speaker"
            self._extractor = None
            self._loading = False
            self._generation += 1
            self._cond.notify_all()
        extra = f" after {idle_s:.0f}s idle" if idle_s is not None else f" (reason={reason})"
        _append_model_log(self._log_file, f"Unloaded speaker extractor{extra} ({model_name})")
        return True

    def stop(self) -> None:
        with self._cond:
            self._stop_requested = True
            self._extractor = None
            self._loading = False
            self._generation += 1
            self._cond.notify_all()


def _handle_unlock_extract_request(handler, state, qs: dict) -> None:
    """Shared localhost + buffer-zeroing handler for `POST /unlock/extract`."""
    if not _is_local_client(handler.client_address):
        handler._send_json(403, {"ok": False, "error": "localhost only"})
        return
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if length == 0:
        handler._send_json(400, {"ok": False, "error": "empty audio"})
        return
    if length < 0 or length > 32 * 1024 * 1024:
        handler._send_json(400, {"ok": False, "error": "invalid content length"})
        return
    raw_buf = _read_body_into_bytearray(handler.rfile, length)
    pcm_buf = None
    try:
        sr_q = 16000
        if "sample_rate" in qs:
            try:
                sr_q = int(qs["sample_rate"][0])
            except (ValueError, IndexError):
                sr_q = 16000
        ctype = handler.headers.get("Content-Type") or ""
        pcm_buf, sr = _parse_unlock_audio(ctype, raw_buf, default_sample_rate=sr_q)
        res = state.unlock_extract(pcm_buf, sample_rate=sr)
    except ValueError as exc:
        handler._send_json(400, {"ok": False, "error": str(exc)})
        return
    except LookupError as exc:
        handler._send_json(503, {"ok": False, "error": str(exc)})
        return
    except Exception as exc:
        handler._send_json(500, {"ok": False, "error": str(exc)})
        return
    finally:
        _zero_bytearray(pcm_buf)
        _zero_bytearray(raw_buf)
    handler._send_json(200, res)


class _STTState:
    def __init__(
        self,
        model_name: str,
        device: str,
        compute_type: str,
        cache_dir: str,
        threads: int,
        auth_token: str = "",
        *,
        speaker_model: str = "",
        auto_discover_speaker: bool = False,
        config_path: str = "",
        log_file: str = "",
        speaker_factory=None,
    ):
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.cache_dir = cache_dir
        self.threads = threads
        self.auth_token = auth_token
        self.model: WhisperModel | None = None
        self.error: str = ""
        self.ready = False
        self.infer_lock = threading.Lock()
        self._speaker = _SpeakerExtractor(
            speaker_model,
            threads=min(4, max(2, int(threads or 2))),
            config_path=config_path,
            log_file=log_file,
            auto_discover=auto_discover_speaker,
            extractor_factory=speaker_factory,
        )
        self._unlock_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="fogg-unlock",
        )

    def stop(self) -> None:
        self._speaker.stop()
        self._unlock_pool.shutdown(wait=False)

    def speaker_health(self) -> dict:
        return self._speaker.health_fields()

    def warm_speaker(self, reason: str = "warmup") -> bool:
        return self._speaker.warm(reason=reason)

    def load(self):
        os.makedirs(self.cache_dir, exist_ok=True)
        try:
            self.model = WhisperModel(
                self.model_name,
                device=self.device,
                compute_type=self.compute_type,
                cpu_threads=self.threads,
                download_root=self.cache_dir,
            )
            self.ready = True
        except Exception as exc:
            self.error = str(exc)
            raise

    def transcribe(
        self,
        wav_bytes: bytes,
        prompt: str = "",
        temperature: float = 0.0,
        language: str = "en",
        temperature_inc: float = 0.2,
    ) -> str:
        if not self.ready or self.model is None:
            raise RuntimeError(self.error or "Model still loading")
        audio = _wav_to_audio_input(wav_bytes)
        if isinstance(audio, np.ndarray) and audio.size == 0:
            return ""
        base_temp = max(0.0, min(1.0, float(temperature)))
        step = max(0.0, float(temperature_inc))
        if step > 0.0 and base_temp < 1.0:
            temps = []
            cur = base_temp
            while cur <= 1.0001 and len(temps) < 8:
                temps.append(round(min(1.0, cur), 4))
                cur += step
            temp_arg: float | tuple[float, ...] = tuple(temps) if len(temps) > 1 else base_temp
        else:
            temp_arg = base_temp
        kwargs = {
            "beam_size": 1,
            "best_of": 1,
            "temperature": temp_arg,
            "compression_ratio_threshold": 2.4,
            "log_prob_threshold": -1.0,
            "no_speech_threshold": 0.6,
            "vad_filter": True,
            "condition_on_previous_text": False,
        }
        lang = (language or "en").strip().lower()
        if self.model_name.endswith(".en"):
            kwargs["language"] = "en"
        elif lang and lang != "auto":
            kwargs["language"] = lang
        if prompt:
            kwargs["initial_prompt"] = prompt
        with self.infer_lock:
            segments, _ = self.model.transcribe(audio, **kwargs)
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return " ".join(parts).strip()

    def _transcribe_raw_samples(self, samples) -> str:
        if not self.ready or self.model is None:
            raise RuntimeError(self.error or "Model still loading")
        kwargs = {
            "beam_size": 1,
            "best_of": 1,
            "temperature": 0.0,
            "compression_ratio_threshold": 2.4,
            "log_prob_threshold": -1.0,
            "no_speech_threshold": 0.6,
            "vad_filter": False,
            "condition_on_previous_text": False,
        }
        if self.model_name.endswith(".en"):
            kwargs["language"] = "en"
        with self.infer_lock:
            segments, _ = self.model.transcribe(samples, **kwargs)
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return " ".join(parts).strip()

    def unlock_extract(self, pcm_buf: bytearray, sample_rate: int = 16000) -> dict:
        t0 = time.monotonic()
        sr = max(8000, min(48000, int(sample_rate or 16000)))
        samples = None
        try:
            usable = (len(pcm_buf) // 2) * 2
            if usable <= 0:
                raise ValueError("empty audio")
            if not self._speaker.is_configured():
                p = self._speaker.resolve_path()
                if p and os.path.islink(p):
                    raise LookupError("refusing symlink speaker model")
                raise LookupError("speaker model not found" if p else "speaker model not configured")
            if not self.ready or self.model is None:
                raise LookupError(self.error or "STT model still loading")
            samples = _pcm16_to_float32(pcm_buf)
            _zero_bytearray(pcm_buf)
            duration_ms = int(round(len(samples) * 1000.0 / sr))
            speech_ms = _compute_speech_ms(samples, sr)
            if speech_ms <= 0:
                return {
                    "ok": True,
                    "transcript": "",
                    "embedding": [],
                    "dim": 0,
                    "duration_ms": duration_ms,
                    "speech_ms": 0,
                    "silence": True,
                    "elapsed_ms": int(round((time.monotonic() - t0) * 1000.0)),
                }
            fut_stt = self._unlock_pool.submit(self._transcribe_raw_samples, samples)
            fut_spk = self._unlock_pool.submit(self._speaker.extract, samples, sr)
            concurrent.futures.wait((fut_stt, fut_spk))
            raw_text = fut_stt.result()
            embedding = fut_spk.result()
            transcript = _normalize_unlock_transcript(raw_text)
            return {
                "ok": True,
                "transcript": transcript,
                "embedding": embedding,
                "dim": len(embedding),
                "duration_ms": duration_ms,
                "speech_ms": speech_ms,
                "silence": False,
                "elapsed_ms": int(round((time.monotonic() - t0) * 1000.0)),
            }
        finally:
            _zero_samples(samples)
            _zero_bytearray(pcm_buf)


class _ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        parent = os.path.dirname(os.path.abspath(self.server_address))
        os.makedirs(parent, mode=0o700, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
        if os.path.lexists(self.server_address):
            os.unlink(self.server_address)
        old_umask = os.umask(0o177)
        try:
            super().server_bind()
            os.chmod(self.server_address, 0o600)
        finally:
            os.umask(old_umask)


def _make_handler(state: _STTState):
    class STTHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            try:
                if self.connection.family in (socket.AF_INET, socket.AF_INET6):
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        def log_message(self, fmt, *args):
            return

        def address_string(self):
            return "unix"

        def _send_json(self, status: int, payload: dict):
            raw = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _authorized(self) -> bool:
            if not state.auth_token:
                return True
            auth = (self.headers.get("Authorization") or "").strip()
            if not auth.startswith("Bearer "):
                return False
            provided = auth[7:].strip()
            return bool(provided) and hmac.compare_digest(provided, state.auth_token)

        def do_GET(self):
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            if self.path.rstrip("/") in ("", "/health"):
                code = 200 if state.ready else 503
                payload = {
                    "status": "ok" if state.ready else ("error" if state.error else "loading"),
                    "ready": state.ready,
                    "service": "fogg-stt",
                    "backend": "faster-whisper",
                    "model": state.model_name,
                    "error": state.error,
                }
                payload.update(state.speaker_health())
                self._send_json(code, payload)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path
            if not self._authorized():
                if route in ("/voice/extract", "/unlock/extract"):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                else:
                    self._send_json(401, {"error": "unauthorized"})
                return
            if route == "/shutdown":
                self._send_json(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if route == "/warmup":
                state.warm_speaker(reason="warmup")
                payload = {"status": "ok" if state.ready else "loading", "ready": state.ready, "loaded": state.ready}
                payload.update(state.speaker_health())
                self._send_json(200, payload)
                return
            if route == "/config":
                self._send_json(200, {"idle_unload_s": 0})
                return
            if route in ("/voice/extract", "/unlock/extract"):
                _handle_unlock_extract_request(self, state, urllib.parse.parse_qs(parsed.query))
                return
            if route not in ("/inference", "/v1/audio/transcriptions"):
                self._send_json(404, {"error": "not found"})
                return
            if not state.ready:
                self._send_json(503, {"error": state.error or "loading"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 32 * 1024 * 1024:
                self._send_json(400, {"error": "invalid content length"})
                return
            body = self.rfile.read(length)
            ctype = self.headers.get("Content-Type") or ""
            if "multipart/form-data" in ctype:
                fields, file_bytes = _parse_multipart(ctype, body)
                prompt = fields.get("prompt", "")
                language = fields.get("language", "en").strip() or "en"
                try:
                    temperature = float(fields.get("temperature", "0.0"))
                except ValueError:
                    temperature = 0.0
                try:
                    temperature_inc = float(fields.get("temperature_inc", "0.2"))
                except ValueError:
                    temperature_inc = 0.2
            else:
                file_bytes, prompt, temperature, temperature_inc, language = body, "", 0.0, 0.2, "en"
            if not file_bytes:
                self._send_json(400, {"error": "missing audio file"})
                return
            try:
                text = state.transcribe(
                    file_bytes,
                    prompt=prompt,
                    temperature=temperature,
                    language=language,
                    temperature_inc=temperature_inc,
                )
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return
            self._send_json(200, {"text": text})

    return STTHandler


def _append_model_log(log_file: str, message: str) -> None:
    log.info("%s", message)
    if not log_file:
        return
    try:
        parent = os.path.dirname(os.path.abspath(log_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(f"{ts} [stt] {message}\n")
    except OSError:
        pass


def _read_idle_unload_from_config(config_path: str, default: float = DEFAULT_IDLE_UNLOAD_S) -> float:
    if not config_path or not os.path.isfile(config_path):
        return max(0.0, float(default))
    try:
        with open(config_path, "rb") as fh:
            cfg = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return max(0.0, float(default))
    sub_tbl = cfg.get("subtitles")
    if isinstance(sub_tbl, dict) and "idle_unload_s" in sub_tbl:
        try:
            return max(0.0, float(sub_tbl["idle_unload_s"]))
        except (TypeError, ValueError):
            pass
    sp_tbl = cfg.get("speech")
    if isinstance(sp_tbl, dict) and "idle_unload_s" in sp_tbl:
        try:
            return max(0.0, float(sp_tbl["idle_unload_s"]))
        except (TypeError, ValueError):
            pass
    return max(0.0, float(default))


def _terminate_proc(proc, timeout: float = 5.0) -> None:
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


def _strip_host_port_args(argv: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("--host", "--port"):
            i += 2
            continue
        if tok.startswith("--host=") or tok.startswith("--port="):
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def _extract_model_name(argv: list[str]) -> str:
    for i, tok in enumerate(argv):
        if tok in ("-m", "--model") and i + 1 < len(argv):
            return os.path.basename(argv[i + 1])
        if tok.startswith("--model="):
            return os.path.basename(tok.split("=", 1)[1])
    return "whisper"


def _pick_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _whisper_child_health(port: int, timeout: float = 0.8) -> bool:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/health", headers={"Connection": "close"})
        resp = conn.getresponse()
        raw = resp.read(4096)
        if resp.status != 200:
            return False
        if not raw:
            return True
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(data, dict) and "status" in data:
                return data.get("status") == "ok"
        except ValueError:
            pass
        return True
    finally:
        conn.close()


def _cpu_fallback_argv(base_argv: list[str]) -> list[str]:
    """Return a copy of whisper-server argv forced to CPU with tuned thread count."""
    out = list(base_argv)
    if "--no-gpu" not in out:
        out.append("--no-gpu")
    has_threads = False
    for idx, tok in enumerate(out):
        if tok in ("-t", "--threads") and idx + 1 < len(out):
            try:
                if int(out[idx + 1]) > 0:
                    has_threads = True
            except ValueError:
                pass
        elif tok.startswith("--threads="):
            try:
                if int(tok.split("=", 1)[1]) > 0:
                    has_threads = True
            except ValueError:
                pass
    if not has_threads:
        threads = min(8, max(2, (os.cpu_count() or 4) // 2))
        out.extend(["-t", str(threads)])
    return out


class WhisperServerSupervisor:
    """Supervises a native `whisper-server` child process with idle GPU unloading."""

    def __init__(
        self,
        whisper_argv: list[str],
        *,
        idle_unload_s: float = DEFAULT_IDLE_UNLOAD_S,
        explicit_idle_override: bool = False,
        config_path: str = "",
        log_file: str = "",
        lazy: bool = False,
        load_timeout_s: float = 60.0,
        spawn_fn=None,
        health_fn=None,
        poll_interval_s: float = 0.25,
    ) -> None:
        if not whisper_argv:
            raise ValueError("whisper_argv must not be empty")
        self._base_argv = _strip_host_port_args(list(whisper_argv))
        self._model_name = _extract_model_name(self._base_argv)
        self._uses_gpu = "--no-gpu" not in self._base_argv
        self._cpu_fallback = False
        self._gpu_error = ""
        self._cond = threading.Condition()
        self._state = "standby"
        self._ever_ready = bool(lazy)
        self._proc = None
        self._worker_port = 0
        self._generation = 0
        self._active_requests = 0
        self._last_activity = time.monotonic()
        self._idle_unload_s = max(0.0, float(idle_unload_s))
        self._explicit_idle_override = bool(explicit_idle_override)
        self._config_path = str(config_path or "")
        self._config_mtime_ns = self._stat_config_mtime()
        self._log_file = str(log_file or "")
        self._load_timeout_s = max(2.0, float(load_timeout_s))
        self._poll_interval_s = max(0.02, float(poll_interval_s))
        self._spawn_fn = spawn_fn
        self._health_fn = health_fn
        self._error = ""
        self._warmup_after_unload = False
        self._stop_requested = False
        self._reaper_thread: threading.Thread | None = None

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
            new_val = _read_idle_unload_from_config(self._config_path, self._idle_unload_s)
            with self._cond:
                if abs(new_val - self._idle_unload_s) > 1e-6:
                    self._idle_unload_s = new_val
                    _append_model_log(
                        self._log_file,
                        f"Updated whisper-server idle unload timeout to {int(round(new_val))}s from config"
                        if new_val > 0 else "Disabled whisper-server idle unload (never) from config",
                    )
                    self._cond.notify_all()

    def start(self, *, eager: bool = True) -> None:
        self._reaper_thread = threading.Thread(target=self._reaper_loop, name="fogg-stt-reaper", daemon=True)
        self._reaper_thread.start()
        if eager:
            self.trigger_warmup(reason="startup")

    def stop(self) -> None:
        proc = None
        with self._cond:
            self._stop_requested = True
            self._state = "stopped"
            proc, self._proc = self._proc, None
            self._worker_port = 0
            self._cond.notify_all()
        if proc is not None:
            pid = getattr(proc, "pid", None)
            _terminate_proc(proc)
            _append_model_log(self._log_file, f"Stopped whisper-server on shutdown (pid={pid})")
        if self._reaper_thread is not None and self._reaper_thread.is_alive():
            self._reaper_thread.join(timeout=2.0)

    def set_idle_unload_s(self, seconds: float, *, source: str = "api") -> float:
        val = max(0.0, float(seconds))
        with self._cond:
            self._idle_unload_s = val
            self._config_mtime_ns = self._stat_config_mtime()
            self._cond.notify_all()
        desc = f"{int(round(val))}s" if val > 0 else "never"
        _append_model_log(self._log_file, f"Set whisper-server idle unload timeout to {desc} (source={source})")
        return val

    def _spawn_default_child(self, base_argv: list[str] | None = None) -> tuple[subprocess.Popen, int, deque]:
        port = _pick_ephemeral_port()
        src = self._base_argv if base_argv is None else base_argv
        argv = [src[0], "--host", "127.0.0.1", "--port", str(port), *src[1:]]
        tail: deque[str] = deque(maxlen=25)
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        def _drain():
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if line:
                        tail.append(line)
            except OSError:
                pass

        threading.Thread(target=_drain, name="fogg-stt-drain", daemon=True).start()
        return proc, port, tail

    def _check_child_health(self, port: int) -> bool:
        if self._health_fn is not None:
            return bool(self._health_fn(port))
        return _whisper_child_health(port)

    def _start_loader_locked(self, reason: str) -> None:
        self._state = "loading"
        self._error = ""
        self._generation += 1
        gen = self._generation
        threading.Thread(
            target=self._load_worker,
            args=(gen, reason),
            name=f"fogg-stt-load-{gen}",
            daemon=True,
        ).start()

    def _start_child_once(self, gen: int, argv_to_use: list[str]) -> tuple[object | None, int]:
        proc = None
        try:
            tail: deque[str] = deque(maxlen=25)
            if self._spawn_fn is not None:
                proc, port = self._spawn_fn(list(argv_to_use))
            else:
                proc, port, tail = self._spawn_default_child(argv_to_use)

            deadline = time.monotonic() + self._load_timeout_s
            ok = False
            while time.monotonic() < deadline:
                with self._cond:
                    if self._stop_requested or self._generation != gen:
                        _terminate_proc(proc)
                        return None, 0
                if proc.poll() is not None:
                    detail = tail[-1][:180] if tail else f"exit code {proc.returncode}"
                    raise RuntimeError(f"whisper-server exited during load ({detail})")
                try:
                    if self._check_child_health(port):
                        ok = True
                        break
                except OSError:
                    pass
                time.sleep(min(0.1, self._poll_interval_s))
            if not ok:
                raise TimeoutError(f"whisper-server did not become ready within {self._load_timeout_s:.0f}s")
            return proc, port
        except Exception:
            _terminate_proc(proc)
            raise

    def _load_worker(self, gen: int, reason: str) -> None:
        t0 = time.monotonic()
        with self._cond:
            argv_to_use = list(self._base_argv)
            try_gpu = self._uses_gpu
        hw = "GPU" if try_gpu else "CPU"
        _append_model_log(self._log_file, f"Loading whisper-server ({self._model_name} on {hw}, reason={reason})...")
        proc = None
        port = 0
        fell_back_to_cpu = False
        gpu_err = ""
        try:
            try:
                proc, port = self._start_child_once(gen, argv_to_use)
            except Exception as first_exc:
                with self._cond:
                    cancelled = self._stop_requested or self._generation != gen
                if cancelled or not try_gpu:
                    raise
                gpu_err = str(first_exc)
                cpu_argv = _cpu_fallback_argv(argv_to_use)
                _append_model_log(
                    self._log_file,
                    f"whisper-server failed on GPU ({gpu_err}); retrying on CPU with --no-gpu...",
                )
                try:
                    proc, port = self._start_child_once(gen, cpu_argv)
                except Exception as cpu_exc:
                    raise RuntimeError(f"GPU failed ({gpu_err}); CPU fallback failed ({cpu_exc})") from cpu_exc
                argv_to_use = cpu_argv
                fell_back_to_cpu = True

            if proc is None:
                return

            elapsed = time.monotonic() - t0
            pid = getattr(proc, "pid", None)
            with self._cond:
                if self._stop_requested or self._generation != gen:
                    _terminate_proc(proc)
                    return
                if fell_back_to_cpu:
                    self._base_argv = list(argv_to_use)
                    self._uses_gpu = False
                    self._cpu_fallback = True
                    self._gpu_error = gpu_err
                self._proc = proc
                self._worker_port = port
                self._state = "ready"
                self._ever_ready = True
                self._error = ""
                self._last_activity = time.monotonic()
                self._cond.notify_all()
            mode_note = "CPU fallback" if fell_back_to_cpu else ("GPU" if self._uses_gpu else "CPU")
            _append_model_log(
                self._log_file,
                f"whisper-server ready in {elapsed:.2f}s (pid={pid}, port={port}, model={self._model_name}, hw={mode_note}, reason={reason})",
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
            _append_model_log(self._log_file, f"whisper-server failed to load: {err_msg}")

    def _finish_unload(self, proc, reason: str, idle_s: float | None = None) -> None:
        pid = getattr(proc, "pid", None)
        extra = f" after {idle_s:.0f}s idle" if idle_s is not None else f" (reason={reason})"
        ctx_note = "releasing CUDA context" if self._uses_gpu else "freeing memory"
        _append_model_log(self._log_file, f"Unloading whisper-server{extra} ({ctx_note}, pid={pid})")
        _terminate_proc(proc)
        done_note = "CUDA context released" if self._uses_gpu else "memory freed"
        _append_model_log(self._log_file, f"Unloaded whisper-server (pid={pid}, {done_note})")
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
            idle_elapsed = 0.0
            with self._cond:
                if self._stop_requested:
                    return
                if self._state == "ready" and self._proc is not None and self._proc.poll() is not None:
                    pid = getattr(self._proc, "pid", None)
                    self._proc = None
                    self._worker_port = 0
                    self._state = "standby"
                    _append_model_log(self._log_file, f"whisper-server exited unexpectedly (pid={pid}); returning to standby")
                    self._cond.notify_all()
                    continue
                wait_s = self._poll_interval_s
                if self._state == "ready" and self._idle_unload_s > 0 and self._active_requests == 0:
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
            self._finish_unload(proc_to_stop, reason="idle", idle_s=idle_elapsed)

    def trigger_warmup(self, reason: str = "warmup") -> dict:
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

    def unload_now(self, reason: str = "manual") -> dict:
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
                        raise RuntimeError("STT proxy shutting down")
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
                        raise TimeoutError("Timed out waiting for whisper-server to load")
                    self._cond.wait(timeout=min(0.5, remaining))
                    if self._state == "error":
                        raise RuntimeError(self._error or "whisper-server failed to load")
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
        if proc is not None:
            _terminate_proc(proc)

    def _health_locked(self) -> dict:
        if self._state == "ready" and self._proc is not None and self._proc.poll() is not None:
            self._proc = None
            self._worker_port = 0
            self._state = "standby"
        loaded = self._state == "ready"
        ready = loaded or (self._ever_ready and self._state in ("standby", "loading", "unloading"))
        return {
            "status": "ok" if ready else ("error" if self._state == "error" else "loading"),
            "ready": ready,
            "loaded": loaded,
            "warming": self._state == "loading",
            "state": self._state,
            "service": "fogg-stt",
            "backend": "whisper-server",
            "model": self._model_name,
            "gpu": self._uses_gpu,
            "cpu_fallback": self._cpu_fallback,
            "idle_unload_s": self._idle_unload_s,
            "active_requests": self._active_requests,
            "speaker_ready": False,
            "speaker_loaded": False,
            "speaker_model": "",
            "error": self._error,
        }

    def health(self) -> dict:
        with self._cond:
            return self._health_locked()


def _make_proxy_handler(supervisor: WhisperServerSupervisor):
    class STTProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "fogg-stt-proxy whisper.cpp"

        def setup(self):
            super().setup()
            try:
                if self.connection.family in (socket.AF_INET, socket.AF_INET6):
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        def log_message(self, fmt, *args):
            return

        def _want_keep_alive(self) -> bool:
            conn_hdr = (self.headers.get("Connection") or "").strip().lower()
            if conn_hdr == "close":
                return False
            return True

        def _send_json(self, status: int, payload: dict, *, keep_alive: bool = False):
            raw = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "keep-alive" if keep_alive else "close")
                self.end_headers()
                self.wfile.write(raw)
                if not keep_alive:
                    self.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def do_GET(self):
            keep_alive = self._want_keep_alive()
            route = self.path.split("?", 1)[0].rstrip("/")
            if route in ("", "/health"):
                info = supervisor.health()
                self._send_json(200 if info["ready"] else 503, info, keep_alive=keep_alive)
                return
            self._send_json(404, {"error": "not found"}, keep_alive=keep_alive)

        def do_POST(self):
            keep_alive = self._want_keep_alive()
            route = self.path.split("?", 1)[0]
            if route == "/shutdown":
                self._send_json(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if route == "/warmup":
                self._send_json(200, supervisor.trigger_warmup(reason="warmup"), keep_alive=keep_alive)
                return
            if route == "/unload":
                self._send_json(200, supervisor.unload_now(reason="manual"), keep_alive=keep_alive)
                return
            if route == "/config":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(data, dict) or "idle_unload_s" not in data:
                        self._send_json(400, {"error": "missing idle_unload_s"}, keep_alive=keep_alive)
                        return
                    val = supervisor.set_idle_unload_s(float(data["idle_unload_s"]), source="api")
                except Exception as exc:
                    self._send_json(400, {"error": f"bad config: {exc}"}, keep_alive=keep_alive)
                    return
                self._send_json(200, {"idle_unload_s": val}, keep_alive=keep_alive)
                return
            if route in ("/voice/extract", "/unlock/extract"):
                self._send_json(503, {"ok": False, "error": "speaker model not configured"}, keep_alive=keep_alive)
                return
            if route not in ("/inference", "/v1/audio/transcriptions"):
                self._send_json(404, {"error": "not found"}, keep_alive=keep_alive)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 32 * 1024 * 1024:
                self._send_json(400, {"error": "invalid content length"})
                return
            body = self.rfile.read(length)
            ctype = self.headers.get("Content-Type") or "application/octet-stream"
            fwd_headers = {
                "Content-Type": ctype,
                "Content-Length": str(len(body)),
                "Connection": "close",
            }
            for attempt in range(2):
                try:
                    worker_port, gen = supervisor.acquire_worker(reason="request")
                except Exception as exc:
                    self._send_json(503, {"error": str(exc)}, keep_alive=keep_alive)
                    return
                conn = None
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", worker_port, timeout=120)
                    conn.request("POST", "/inference", body=body, headers=fwd_headers)
                    resp = conn.getresponse()
                    resp_body = resp.read()
                    resp_ctype = resp.getheader("Content-Type") or "application/json"
                    self.send_response(resp.status)
                    self.send_header("Content-Type", resp_ctype)
                    self.send_header("Content-Length", str(len(resp_body)))
                    self.send_header("Connection", "keep-alive" if keep_alive else "close")
                    self.end_headers()
                    if not keep_alive:
                        self.close_connection = True
                    try:
                        self.wfile.write(resp_body)
                    except (BrokenPipeError, ConnectionResetError):
                        self.close_connection = True
                    return
                except (OSError, http.client.HTTPException) as exc:
                    if attempt == 0:
                        supervisor.mark_worker_crashed(gen)
                        continue
                    self._send_json(502, {"error": f"whisper-server proxy failed: {exc}"})
                    return
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                    supervisor.release_worker()

    return STTProxyHandler


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


# ------------------------------------------- streaming Transducer backend --
#
# True incremental streaming ASR via `sherpa-onnx` (Zipformer-Transducer /
# FastConformer-Transducer INT8 ONNX), with optional lightweight OnlinePunctuation
# terminal polish (~7 MB) or optional 2-pass offline TDT finalizer, per-stream
# BPE hotword biasing, persistent HTTP/1.1 keep-alive streaming endpoints, and
# automatic idle memory unloading.

DEFAULT_TRANSDUCER_TAIL_PAD_S = 0.90
DEFAULT_TRANSDUCER_TAIL_PAD_MIN_S = 0.32
DEFAULT_TRANSDUCER_TAIL_PAD_STEP_S = 0.16
DEFAULT_TRANSDUCER_TAIL_PAD_MAX_S = 1.45
DEFAULT_SILENCE_RMS_THRESHOLD = 0.0008
DEFAULT_TRANSDUCER_STREAM_TTL_S = 60.0
DEFAULT_HOTWORDS_SCORE = 2.0


def _pcm16_to_float32(raw_bytes: bytes | bytearray):
    """Convert raw 16 kHz mono s16le PCM bytes/bytearray to normalized [-1, 1] float32 samples."""
    n_bytes = (len(raw_bytes) // 2) * 2
    if n_bytes <= 0:
        return np.zeros(0, dtype=np.float32) if np is not None else []
    clipped = memoryview(raw_bytes)[:n_bytes]
    try:
        if np is not None:
            return np.frombuffer(clipped, dtype=np.int16).astype(np.float32) / 32768.0
        import array
        arr = array.array("h")
        arr.frombytes(clipped)
        return [x / 32768.0 for x in arr]
    finally:
        clipped.release()


def _samples_rms(samples) -> float:
    """Compute normalized RMS amplitude of float32 samples."""
    n = len(samples)
    if n <= 0:
        return 0.0
    if np is not None and isinstance(samples, np.ndarray):
        return float(np.sqrt(np.mean(samples * samples)))
    return float((sum(float(x) * float(x) for x in samples) / n) ** 0.5)


def _pick_onnx_file(model_dir: str, stem: str) -> str:
    """Prefer `<stem>*.int8.onnx` in `model_dir`, falling back to `<stem>*.onnx`."""
    int8_hits = sorted(glob.glob(os.path.join(model_dir, f"{stem}*.int8.onnx")))
    if int8_hits:
        return int8_hits[0]
    all_hits = sorted(glob.glob(os.path.join(model_dir, f"{stem}*.onnx")))
    if all_hits:
        return all_hits[0]
    return ""


def _discover_transducer_files(model_dir: str) -> dict:
    """Locate encoder/decoder/joiner ONNX + tokens.txt inside a sherpa-onnx model directory."""
    root = os.path.expanduser(str(model_dir or "").strip())
    if not root or not os.path.isdir(root):
        raise FileNotFoundError(f"Transducer model directory not found: {model_dir!r}")
    encoder = _pick_onnx_file(root, "encoder")
    decoder = _pick_onnx_file(root, "decoder")
    joiner = _pick_onnx_file(root, "joiner")
    tokens = os.path.join(root, "tokens.txt")
    missing = [name for name, fp in (
        ("encoder*.onnx", encoder),
        ("decoder*.onnx", decoder),
        ("joiner*.onnx", joiner),
        ("tokens.txt", tokens if os.path.isfile(tokens) else ""),
    ) if not fp]
    if missing:
        raise FileNotFoundError(f"Incomplete transducer model in {root}: missing {', '.join(missing)}")
    low_name = os.path.basename(os.path.abspath(root)).lower()
    is_nemo = any(k in low_name for k in ("nemo", "fast-conformer", "fastconformer", "nemotron", "parakeet"))
    model_type = "nemo_transducer" if is_nemo else ""
    # sherpa-onnx's OnlineRecognizerTransducerNeMoImpl currently supports greedy_search only;
    # Zipformer / standard transducers support modified_beam_search + dynamic per-stream hotwords.
    supports_hotwords = not is_nemo
    return {
        "dir": root,
        "name": os.path.basename(os.path.abspath(root)),
        "encoder": encoder,
        "decoder": decoder,
        "joiner": joiner,
        "tokens": tokens,
        "model_type": model_type,
        "supports_hotwords": supports_hotwords,
    }


def _discover_punct_files(punct_dir: str) -> dict | None:
    """Locate optional OnlinePunctuation int8 model + bpe.vocab in `punct_dir`."""
    root = os.path.expanduser(str(punct_dir or "").strip())
    if not root or not os.path.isdir(root):
        return None
    model = _pick_onnx_file(root, "model")
    vocab = os.path.join(root, "bpe.vocab")
    if model and os.path.isfile(vocab):
        return {"dir": root, "model": model, "vocab": vocab}
    return None


def _load_token_set(tokens_path: str) -> tuple[set[str], bool]:
    """Read `tokens.txt` into `(token_symbols, has_lowercase)` for zero-dependency BPE encoding."""
    toks: set[str] = set()
    try:
        with open(tokens_path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.strip().split()
                if len(parts) >= 2:
                    toks.add(parts[0])
    except OSError:
        return set(), False
    has_lower = any(any(c.islower() for c in t) for t in toks if not t.startswith("<"))
    return toks, has_lower


def _encode_hotwords_bpe(words: list[str] | tuple[str, ...], token_set: set[str], has_lowercase: bool) -> str:
    """Encode custom vocabulary phrases into sherpa-onnx `/`-delimited BPE token sequences.

    Pure-Python greedy longest-match against `tokens.txt` (zero `sentencepiece` dependency).
    Words with symbols absent from `tokens.txt` (e.g. digits in letter-only BPE models)
    are safely skipped so stream creation never fails.
    """
    if not words or not token_set:
        return ""
    lines: list[str] = []
    seen: set[str] = set()
    for raw in words:
        w = " ".join(str(raw or "").split()).strip()
        if not w or len(w) > 48:
            continue
        variants = [w]
        if has_lowercase and w.lower() != w:
            variants.append(w.lower())
        for cand in variants:
            pieces: list[str] = []
            ok = True
            for part in cand.split():
                s = "\u2581" + (part if has_lowercase else part.upper())
                i = 0
                while i < len(s):
                    best = None
                    for j in range(len(s), i, -1):
                        sub = s[i:j]
                        if sub in token_set:
                            best = sub
                            break
                    if best is None:
                        ok = False
                        break
                    pieces.append(best)
                    i += len(best)
                if not ok:
                    break
            if ok and pieces:
                encoded = " ".join(pieces)
                if encoded not in seen:
                    seen.add(encoded)
                    lines.append(encoded)
    return "/".join(lines)


def _extract_hotwords_from_prompt(prompt: str) -> list[str]:
    """Extract custom vocabulary terms from a Fogg `prompt` hint string for `/inference` biasing."""
    s = str(prompt or "").strip()
    if not s:
        return []
    low = s.lower()
    idx = low.find("vocabulary:")
    tail = s[idx + len("vocabulary:"):] if idx >= 0 else s
    terms: list[str] = []
    seen: set[str] = set()
    for raw in tail.replace(".", ",").split(","):
        t = " ".join(raw.split()).strip()
        if t and len(t) <= 40 and t.lower() not in seen:
            seen.add(t.lower())
            terms.append(t)
    return terms[:40]


def _apply_terminal_punctuation(raw_text: str, punct_fn) -> str:
    """Apply lightweight punctuation polish while preserving native casing/punctuation when present.

    - For uncased/unpunctuated models (e.g. FastConformer / LibriSpeech Zipformer): runs full
      `punct_fn(raw_text.lower())` for casing + punctuation.
    - For natively cased/punctuated models (e.g. Kroko Zipformer): keeps native casing and
      mid-sentence punctuation intact, borrowing terminal `.` / `?` / `!` from `punct_fn`
      only when missing at the end of the utterance.
    """
    text = " ".join((raw_text or "").split()).strip()
    if not text or punct_fn is None:
        return text
    has_mixed_case = any(c.islower() for c in text) and any(c.isupper() for c in text)
    has_internal_punct = any(c in ",.?!" for c in text)
    try:
        if has_mixed_case or has_internal_punct:
            if text[-1] in ".?!":
                return text
            polished = str(punct_fn(text.lower()) or "").strip()
            term = polished[-1] if (polished and polished[-1] in ".?!") else "."
            return text + term
        polished = str(punct_fn(text.lower()) or "").strip()
        return polished or text
    except Exception:
        return text


class _ActiveTransducerStream:
    __slots__ = ("stream_id", "stream", "sample_rate", "hotwords_active", "last_text", "max_rms", "created_at", "updated_at", "pcm_chunks")

    def __init__(self, stream_id: str, stream, sample_rate: int, hotwords_active: bool, collect_pcm: bool):
        now = time.monotonic()
        self.stream_id = stream_id
        self.stream = stream
        self.sample_rate = sample_rate
        self.hotwords_active = hotwords_active
        self.last_text = ""
        self.max_rms = 0.0
        self.created_at = now
        self.updated_at = now
        self.pcm_chunks: list[bytes] | None = [] if collect_pcm else None


class _TransducerState:
    """Stateful streaming Transducer engine with per-stream hotwords and idle unloading."""

    def __init__(
        self,
        model_dir: str,
        *,
        punct_dir: str = "",
        final_model_dir: str = "",
        speaker_model: str = "",
        auto_discover_speaker: bool = False,
        provider: str = "cpu",
        threads: int = 4,
        decoding_method: str = "auto",
        hotwords_score: float = DEFAULT_HOTWORDS_SCORE,
        tail_pad_s: float = DEFAULT_TRANSDUCER_TAIL_PAD_S,
        idle_unload_s: float = DEFAULT_IDLE_UNLOAD_S,
        explicit_idle_override: bool = False,
        config_path: str = "",
        log_file: str = "",
        auth_token: str = "",
        lazy: bool = False,
        poll_interval_s: float = 0.5,
        stream_ttl_s: float = DEFAULT_TRANSDUCER_STREAM_TTL_S,
        keep_primary_resident: bool | None = None,
        recognizer_factory=None,
        punct_factory=None,
        final_recognizer_factory=None,
        speaker_factory=None,
    ) -> None:
        self.model_dir = str(model_dir or "").strip()
        self.punct_dir = str(punct_dir or "").strip()
        self.final_model_dir = str(final_model_dir or "").strip()
        self.speaker_model = str(speaker_model or "").strip()
        self.provider = str(provider or "cpu").strip().lower() or "cpu"
        self.threads = max(1, int(threads))
        self.decoding_method = str(decoding_method or "auto").strip().lower() or "auto"
        self.hotwords_score = max(0.1, float(hotwords_score))
        self.tail_pad_s = max(0.0, min(2.0, float(tail_pad_s)))
        self.auth_token = auth_token
        self._idle_unload_s = max(0.0, float(idle_unload_s))
        self._explicit_idle_override = bool(explicit_idle_override)
        # Keep lightweight CPU streaming model (~75 MB Kroko) resident across idle periods
        # so users never suffer multi-second cold-reload stalls; on GPU or when 2-pass is
        # enabled, idle unload still frees VRAM or the heavy 2-pass finalizer.
        self._keep_primary_resident = (
            (self.provider == "cpu") if keep_primary_resident is None else bool(keep_primary_resident)
        )
        self._config_path = str(config_path or "")
        self._config_mtime_ns = self._stat_config_mtime()
        self._log_file = str(log_file or "")
        self._poll_interval_s = max(0.02, float(poll_interval_s))
        self._stream_ttl_s = max(2.0, float(stream_ttl_s))
        self._recognizer_factory = recognizer_factory
        self._punct_factory = punct_factory
        self._final_recognizer_factory = final_recognizer_factory
        self._two_pass_configured = bool(self._final_recognizer_factory is not None or self.final_model_dir)
        self._speaker = _SpeakerExtractor(
            self.speaker_model,
            threads=min(4, max(2, self.threads)),
            config_path=self._config_path,
            log_file=self._log_file,
            auto_discover=auto_discover_speaker,
            extractor_factory=speaker_factory,
        )
        self._unlock_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="fogg-unlock",
        )

        self._cond = threading.Condition()
        self._infer_lock = threading.Lock()
        self._state = "standby"
        self._ever_ready = bool(lazy)
        self._error = ""
        self._model_name = os.path.basename(os.path.abspath(os.path.expanduser(self.model_dir))) if self.model_dir else "transducer"
        self._final_model_name = (
            os.path.basename(os.path.abspath(os.path.expanduser(self.final_model_dir)))
            if self.final_model_dir
            else ("2-pass-final" if self._final_recognizer_factory is not None else "")
        )
        self._supports_hotwords = False
        self._token_set: set[str] = set()
        self._tokens_has_lower = False
        self._hotwords_cache: dict[tuple[str, ...], str] = {}
        self._hotwords_cache_max = 16
        self._recognizer = None
        self._punct = None
        self._final_recognizer = None
        self._final_loading = False
        self._final_generation = 0
        self._streams: dict[str, _ActiveTransducerStream] = {}
        self._active_requests = 0
        self._last_activity = time.monotonic()
        self._stop_requested = False
        self._reaper_thread: threading.Thread | None = None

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
            new_val = _read_idle_unload_from_config(self._config_path, self._idle_unload_s)
            with self._cond:
                if abs(new_val - self._idle_unload_s) > 1e-6:
                    self._idle_unload_s = new_val
                    self._cond.notify_all()

    def _build_default_recognizer(self, spec: dict, use_beam: bool):
        if sherpa_onnx is None:
            raise RuntimeError("sherpa-onnx is required for transducer STT mode")
        kwargs = {
            "tokens": spec["tokens"],
            "encoder": spec["encoder"],
            "decoder": spec["decoder"],
            "joiner": spec["joiner"],
            "num_threads": self.threads,
            "sample_rate": 16000,
            "feature_dim": 80,
            "provider": self.provider,
            "enable_endpoint_detection": False,
            "decoding_method": "modified_beam_search" if use_beam else "greedy_search",
        }
        if spec["model_type"]:
            kwargs["model_type"] = spec["model_type"]
        if use_beam:
            kwargs["max_active_paths"] = 4
            kwargs["hotwords_score"] = self.hotwords_score
        return sherpa_onnx.OnlineRecognizer.from_transducer(**kwargs)

    def _build_default_punct(self, pspec: dict):
        if sherpa_onnx is None:
            return None
        cfg = sherpa_onnx.OnlinePunctuationConfig(
            model_config=sherpa_onnx.OnlinePunctuationModelConfig(
                cnn_bilstm=pspec["model"],
                bpe_vocab=pspec["vocab"],
                num_threads=min(2, self.threads),
                provider="cpu",
            )
        )
        return sherpa_onnx.OnlinePunctuation(cfg)

    def _build_default_final_recognizer(self, fspec: dict):
        if sherpa_onnx is None:
            return None
        return sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=fspec["encoder"],
            decoder=fspec["decoder"],
            joiner=fspec["joiner"],
            tokens=fspec["tokens"],
            num_threads=self.threads,
            sample_rate=16000,
            feature_dim=80,
            decoding_method="greedy_search",
            model_type=fspec["model_type"] or "transducer",
            provider=self.provider,
        )

    def _start_final_loader_locked(self, reason: str) -> bool:
        """Lazy-load the optional 2-pass finalizer in a background thread after Pass 1 is ready."""
        if (
            not self._two_pass_configured
            or self._stop_requested
            or self._final_recognizer is not None
            or self._final_loading
        ):
            return False
        self._final_loading = True
        self._final_generation += 1
        gen = self._final_generation
        threading.Thread(
            target=self._load_final_worker,
            args=(gen, reason),
            name=f"fogg-transducer-final-load-{gen}",
            daemon=True,
        ).start()
        return True

    def _load_final_worker(self, gen: int, reason: str) -> None:
        t0 = time.monotonic()
        try:
            final_rec = None
            final_name = self._final_model_name
            if self._final_recognizer_factory is not None:
                final_rec = self._final_recognizer_factory(self)
                final_name = final_name or "2-pass-final"
            elif self.final_model_dir:
                fspec = _discover_transducer_files(self.final_model_dir)
                final_rec = self._build_default_final_recognizer(fspec)
                final_name = fspec["name"]
            elapsed = time.monotonic() - t0
            with self._cond:
                if self._stop_requested or self._final_generation != gen:
                    self._final_loading = False
                    self._cond.notify_all()
                    return
                self._final_recognizer = final_rec
                if final_name:
                    self._final_model_name = final_name
                self._final_loading = False
                self._cond.notify_all()
            if final_rec is not None:
                _append_model_log(
                    self._log_file,
                    f"2-pass finalizer ready in {elapsed:.2f}s (model={final_name}, provider={self.provider}, reason={reason})",
                )
        except Exception as exc:
            with self._cond:
                if self._final_generation == gen:
                    self._final_loading = False
                    self._cond.notify_all()
            _append_model_log(self._log_file, f"2-pass finalizer failed to load (falling back to single-pass): {exc}")

    def _wait_final_ready(self, timeout_s: float = 15.0):
        """Return loaded 2-pass finalizer, waiting briefly if a background load is already in flight."""
        deadline = time.monotonic() + max(0.1, float(timeout_s))
        with self._cond:
            while self._final_loading and not self._stop_requested:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(timeout=min(0.15, rem))
            return self._final_recognizer

    def load(self, reason: str = "startup") -> None:
        with self._cond:
            if self._stop_requested:
                raise RuntimeError("Transducer server stopping")
            if self._state == "ready" and self._recognizer is not None:
                self._last_activity = time.monotonic()
                if self._two_pass_configured and self._final_recognizer is None:
                    self._start_final_loader_locked(reason)
                return
            if self._state == "loading":
                while self._state == "loading" and not self._stop_requested:
                    self._cond.wait(timeout=0.2)
                if self._state == "ready" and self._recognizer is not None:
                    return
                raise RuntimeError(self._error or "Transducer model failed to load")
            self._state = "loading"
            self._error = ""
            self._cond.notify_all()

        t0 = time.monotonic()
        _append_model_log(self._log_file, f"Loading streaming transducer ({self._model_name} on {self.provider}, reason={reason})...")
        try:
            if self._recognizer_factory is not None:
                rec, meta = self._recognizer_factory(self)
                spec = {
                    "name": meta.get("name", self._model_name),
                    "supports_hotwords": bool(meta.get("supports_hotwords", True)),
                    "tokens": meta.get("tokens", ""),
                }
                token_set = set(meta.get("token_set", set()))
                has_lower = bool(meta.get("has_lower", True))
                if not token_set and spec["tokens"] and os.path.isfile(spec["tokens"]):
                    token_set, has_lower = _load_token_set(spec["tokens"])
            else:
                spec = _discover_transducer_files(self.model_dir)
                token_set, has_lower = _load_token_set(spec["tokens"])
                want_beam = (
                    spec["supports_hotwords"]
                    and self.decoding_method in ("auto", "modified_beam_search")
                )
                rec = self._build_default_recognizer(spec, use_beam=want_beam)

            punct = None
            if self._punct_factory is not None:
                punct = self._punct_factory(self)
            elif self.punct_dir:
                pspec = _discover_punct_files(self.punct_dir)
                if pspec is not None:
                    punct = self._build_default_punct(pspec)

            elapsed = time.monotonic() - t0
            with self._cond:
                if self._stop_requested:
                    self._state = "stopped"
                    self._cond.notify_all()
                    return
                self._recognizer = rec
                self._punct = punct
                self._model_name = spec["name"]
                self._supports_hotwords = bool(spec["supports_hotwords"] and self.decoding_method != "greedy_search")
                self._token_set = token_set
                self._tokens_has_lower = has_lower
                self._hotwords_cache.clear()
                self._state = "ready"
                self._ever_ready = True
                self._error = ""
                self._last_activity = time.monotonic()
                if self._two_pass_configured and self._final_recognizer is None:
                    self._start_final_loader_locked(reason)
                self._cond.notify_all()
            _append_model_log(
                self._log_file,
                f"Streaming transducer ready in {elapsed:.2f}s (model={self._model_name}, provider={self.provider}, "
                f"hotwords={self._supports_hotwords}, punct={punct is not None}, two_pass={self._two_pass_configured})",
            )
        except Exception as exc:
            err = str(exc)
            with self._cond:
                self._recognizer = None
                self._punct = None
                self._final_recognizer = None
                self._final_loading = False
                self._hotwords_cache.clear()
                self._state = "error"
                self._error = err
                self._cond.notify_all()
            _append_model_log(self._log_file, f"Streaming transducer failed to load: {err}")
            raise

    def start(self, *, eager: bool = True) -> None:
        self._reaper_thread = threading.Thread(target=self._reaper_loop, name="fogg-transducer-reaper", daemon=True)
        self._reaper_thread.start()
        if eager:
            self.trigger_warmup(reason="startup", warm_speaker=False)

    def stop(self) -> None:
        with self._cond:
            self._stop_requested = True
            self._state = "stopped"
            self._streams.clear()
            self._hotwords_cache.clear()
            self._recognizer = None
            self._punct = None
            self._final_recognizer = None
            self._final_loading = False
            self._final_generation += 1
            self._cond.notify_all()
        self._speaker.stop()
        self._unlock_pool.shutdown(wait=False)
        if self._reaper_thread is not None and self._reaper_thread.is_alive():
            self._reaper_thread.join(timeout=2.0)

    def trigger_warmup(self, reason: str = "warmup", *, warm_speaker: bool | None = None) -> dict:
        need_load = False
        want_speaker = (reason == "warmup") if warm_speaker is None else bool(warm_speaker)
        with self._cond:
            if self._stop_requested:
                return self._health_locked()
            self._last_activity = time.monotonic()
            if self._state in ("standby", "error"):
                need_load = True
            elif self._state == "ready" and self._two_pass_configured and self._final_recognizer is None:
                self._start_final_loader_locked(reason)
            info = self._health_locked()
        if want_speaker:
            self._speaker.warm(reason=reason)
        if need_load:
            def _bg():
                try:
                    self.load(reason=reason)
                except Exception:
                    pass
            threading.Thread(target=_bg, name="fogg-transducer-warmup", daemon=True).start()
        if need_load or want_speaker:
            with self._cond:
                return self._health_locked()
        return info

    def set_idle_unload_s(self, seconds: float, *, source: str = "api") -> float:
        val = max(0.0, float(seconds))
        with self._cond:
            self._idle_unload_s = val
            self._config_mtime_ns = self._stat_config_mtime()
            self._cond.notify_all()
        desc = f"{int(round(val))}s" if val > 0 else "never"
        _append_model_log(self._log_file, f"Set transducer idle unload timeout to {desc} (source={source})")
        return val

    def unload_now(self, reason: str = "manual") -> dict:
        with self._cond:
            if self._active_requests > 0 or self._streams:
                return {"unloaded": False, "busy": True, "state": self._state, "loaded": self._state == "ready"}
            stt_loaded = self._state == "ready" and self._recognizer is not None
            spk_loaded = self._speaker.is_loaded()
            if not stt_loaded and not spk_loaded:
                return {"unloaded": False, "state": self._state, "loaded": False}
            if stt_loaded:
                self._state = "unloading"
                self._recognizer = None
                self._punct = None
                self._final_recognizer = None
                self._final_loading = False
                self._final_generation += 1
                self._hotwords_cache.clear()
                self._cond.notify_all()
        if spk_loaded:
            self._speaker.unload(reason=reason)
        gc.collect()
        if stt_loaded:
            _append_model_log(self._log_file, f"Unloaded streaming transducer ({self._model_name}, reason={reason})")
            with self._cond:
                if not self._stop_requested:
                    self._state = "standby"
                self._cond.notify_all()
        return {"unloaded": True, "state": "standby" if stt_loaded else self._state, "loaded": False}

    def _reaper_loop(self) -> None:
        while True:
            self._sync_config_if_changed()
            do_unload = ""
            unload_speaker = False
            idle_elapsed = 0.0
            with self._cond:
                if self._stop_requested:
                    return
                now = time.monotonic()
                stale = [
                    sid for sid, st in self._streams.items()
                    if (now - st.updated_at) > self._stream_ttl_s
                ]
                for sid in stale:
                    self._streams.pop(sid, None)
                wait_s = self._poll_interval_s
                spk_loaded = self._speaker.is_loaded()
                if (
                    self._idle_unload_s > 0
                    and self._active_requests == 0
                    and not self._streams
                ):
                    idle_elapsed = now - self._last_activity
                    remaining = self._idle_unload_s - idle_elapsed
                    if self._state == "ready":
                        if self._keep_primary_resident:
                            # Keep lightweight CPU streaming recognizer resident forever;
                            # idle-unload only the heavy optional 2-pass finalizer and speaker extractor.
                            if self._final_recognizer is not None or spk_loaded:
                                if remaining <= 0:
                                    if self._final_recognizer is not None:
                                        do_unload = "final_only"
                                        self._final_recognizer = None
                                        self._final_loading = False
                                        self._final_generation += 1
                                    if spk_loaded:
                                        unload_speaker = True
                                    self._cond.notify_all()
                                else:
                                    wait_s = min(self._poll_interval_s, max(0.02, remaining))
                        else:
                            if remaining <= 0:
                                do_unload = "full"
                                unload_speaker = spk_loaded
                                self._state = "unloading"
                                self._recognizer = None
                                self._punct = None
                                self._final_recognizer = None
                                self._final_loading = False
                                self._final_generation += 1
                                self._hotwords_cache.clear()
                                self._cond.notify_all()
                            else:
                                wait_s = min(self._poll_interval_s, max(0.02, remaining))
                    elif spk_loaded:
                        if remaining <= 0:
                            unload_speaker = True
                        else:
                            wait_s = min(self._poll_interval_s, max(0.02, remaining))
                if not do_unload and not unload_speaker:
                    self._cond.wait(timeout=wait_s)
                    continue
            if unload_speaker:
                self._speaker.unload(reason="idle", idle_s=idle_elapsed)
            gc.collect()
            if do_unload == "final_only":
                _append_model_log(
                    self._log_file,
                    f"Unloaded 2-pass finalizer after {idle_elapsed:.0f}s idle ({self._final_model_name}; keeping {self._model_name} resident)",
                )
            elif do_unload == "full":
                _append_model_log(
                    self._log_file,
                    f"Unloaded streaming transducer after {idle_elapsed:.0f}s idle ({self._model_name})",
                )
                with self._cond:
                    if not self._stop_requested:
                        self._state = "standby"
                    self._cond.notify_all()

    def _ensure_ready(self, reason: str = "request") -> None:
        with self._cond:
            loaded = self._state == "ready" and self._recognizer is not None
        if not loaded:
            self.load(reason=reason)

    def _begin_request(self) -> None:
        with self._cond:
            self._active_requests += 1
            self._last_activity = time.monotonic()

    def _end_request(self) -> None:
        with self._cond:
            self._active_requests = max(0, self._active_requests - 1)
            self._last_activity = time.monotonic()
            self._cond.notify_all()

    def _punct_callable(self):
        p = self._punct
        if p is None:
            return None
        if callable(p):
            return p
        fn = getattr(p, "add_punctuation_with_case", None)
        return fn if callable(fn) else None

    def _encode_hotwords_cached(self, hotwords: list[str] | tuple[str, ...]) -> str:
        key = tuple(str(w or "") for w in hotwords)
        if not key:
            return ""
        with self._cond:
            cached = self._hotwords_cache.get(key)
            if cached is not None:
                del self._hotwords_cache[key]
                self._hotwords_cache[key] = cached
                return cached
            token_set = self._token_set
            has_lower = self._tokens_has_lower
        if not token_set:
            return ""
        encoded = _encode_hotwords_bpe(key, token_set, has_lower)
        with self._cond:
            if self._token_set is token_set and self._tokens_has_lower == has_lower:
                self._hotwords_cache[key] = encoded
                while len(self._hotwords_cache) > self._hotwords_cache_max:
                    self._hotwords_cache.pop(next(iter(self._hotwords_cache)), None)
        return encoded

    def create_stream(
        self,
        *,
        sample_rate: int = 16000,
        hotwords: list[str] | None = None,
    ) -> dict:
        self._begin_request()
        try:
            self._ensure_ready(reason="stream")
            sr = max(8000, min(48000, int(sample_rate or 16000)))
            hw_encoded = ""
            if hotwords and self._supports_hotwords and self._token_set:
                hw_encoded = self._encode_hotwords_cached(hotwords)
            with self._infer_lock:
                rec = self._recognizer
                if rec is None:
                    raise RuntimeError("Transducer model unloaded")
                stream = rec.create_stream(hotwords=hw_encoded) if hw_encoded else rec.create_stream()
            sid = uuid.uuid4().hex
            entry = _ActiveTransducerStream(
                sid, stream, sr, bool(hw_encoded),
                collect_pcm=self._two_pass_configured,
            )
            with self._cond:
                self._streams[sid] = entry
                self._last_activity = time.monotonic()
                if self._two_pass_configured and self._final_recognizer is None:
                    # Reload 2-pass finalizer asynchronously while the user speaks.
                    self._start_final_loader_locked("stream")
            return {
                "stream_id": sid,
                "sample_rate": sr,
                "hotwords_active": bool(hw_encoded),
                "two_pass": self._two_pass_configured,
            }
        finally:
            self._end_request()

    def feed_chunk(self, stream_id: str, pcm_bytes: bytes) -> dict:
        self._begin_request()
        try:
            with self._cond:
                entry = self._streams.get(stream_id)
                if entry is None:
                    raise KeyError(f"Unknown stream id: {stream_id}")
                rec = self._recognizer
                if rec is None:
                    raise RuntimeError("Transducer model unloaded")
            if entry.pcm_chunks is not None and pcm_bytes:
                entry.pcm_chunks.append(pcm_bytes)
            samples = _pcm16_to_float32(pcm_bytes)
            if len(samples) > 0:
                rms = _samples_rms(samples)
                if rms > entry.max_rms:
                    entry.max_rms = rms
            with self._infer_lock:
                if len(samples) > 0:
                    entry.stream.accept_waveform(entry.sample_rate, samples)
                while rec.is_ready(entry.stream):
                    rec.decode_stream(entry.stream)
                text = str(rec.get_result(entry.stream) or "").strip()
                is_ep = bool(rec.is_endpoint(entry.stream)) if hasattr(rec, "is_endpoint") else False
            entry.last_text = text
            entry.updated_at = time.monotonic()
            return {"text": text, "is_endpoint": is_ep}
        finally:
            self._end_request()

    def _flush_stream_samples_locked(self, rec, stream, sample_rate: int, samples=None) -> str:
        """Feed optional samples, apply dynamic tail silence padding, finish, and return raw text."""
        if samples is not None and len(samples) > 0:
            stream.accept_waveform(sample_rate, samples)
        while rec.is_ready(stream):
            rec.decode_stream(stream)

        if self.tail_pad_s > 0.0:
            min_pad_s = min(DEFAULT_TRANSDUCER_TAIL_PAD_MIN_S, self.tail_pad_s)
            max_pad_s = max(DEFAULT_TRANSDUCER_TAIL_PAD_MAX_S, self.tail_pad_s)
            step_s = DEFAULT_TRANSDUCER_TAIL_PAD_STEP_S
            min_n = int(round(sample_rate * min_pad_s))
            if min_n > 0:
                zeros = np.zeros(min_n, dtype=np.float32) if np is not None else [0.0] * min_n
                stream.accept_waveform(sample_rate, zeros)
            padded_s = min_pad_s
            while not rec.is_ready(stream) and padded_s < max_pad_s - 1e-6:
                inc_s = min(step_s, max_pad_s - padded_s)
                inc_n = int(round(sample_rate * inc_s))
                if inc_n <= 0:
                    break
                zeros = np.zeros(inc_n, dtype=np.float32) if np is not None else [0.0] * inc_n
                stream.accept_waveform(sample_rate, zeros)
                padded_s += inc_s

        stream.input_finished()
        while rec.is_ready(stream):
            rec.decode_stream(stream)
        return str(rec.get_result(stream) or "").strip()

    def _flush_online_stream_locked(self, rec, entry: _ActiveTransducerStream, pcm_bytes: bytes = b"") -> str:
        """Flush trailing PCM and dynamic tail silence so the streaming transducer runs one final decode."""
        samples = _pcm16_to_float32(pcm_bytes) if pcm_bytes else None
        return self._flush_stream_samples_locked(rec, entry.stream, entry.sample_rate, samples)

    def finish_stream(self, stream_id: str, pcm_bytes: bytes = b"") -> dict:
        self._begin_request()
        try:
            with self._cond:
                entry = self._streams.pop(stream_id, None)
                if entry is None:
                    raise KeyError(f"Unknown stream id: {stream_id}")
                rec = self._recognizer
                punct_fn = self._punct_callable()
                two_pass_cfg = self._two_pass_configured
                if rec is None:
                    raise RuntimeError("Transducer model unloaded")

            if entry.pcm_chunks is not None and pcm_bytes:
                entry.pcm_chunks.append(pcm_bytes)
            trailing_samples = _pcm16_to_float32(pcm_bytes) if pcm_bytes else None
            if trailing_samples is not None and len(trailing_samples) > 0:
                t_rms = _samples_rms(trailing_samples)
                if t_rms > entry.max_rms:
                    entry.max_rms = t_rms

            # Fast-path pure silence (muted/dead mic or silent tap): skip both 2-pass and Kroko tail flush.
            if not entry.last_text and entry.max_rms < DEFAULT_SILENCE_RMS_THRESHOLD:
                return {"text": "", "raw_text": "", "two_pass": False}

            final_rec = self._wait_final_ready(timeout_s=15.0) if two_pass_cfg else None
            two_pass_used = False
            raw_text = entry.last_text
            final_text = ""

            # In 2-pass mode, run the offline finalizer FIRST so we don't waste 30-40ms
            # on a Pass-1 tail flush whose text would immediately be discarded.
            # Skip the offline finalizer completely on pure silence (low RMS & no Pass-1 speech).
            if final_rec is not None and entry.pcm_chunks:
                full_pcm = b"".join(entry.pcm_chunks)
                full_samples = _pcm16_to_float32(full_pcm)
                if len(full_samples) > 0:
                    if not entry.last_text and _samples_rms(full_samples) < DEFAULT_SILENCE_RMS_THRESHOLD:
                        return {"text": "", "raw_text": "", "two_pass": False}
                    with self._infer_lock:
                        f_stream = final_rec.create_stream()
                        f_stream.accept_waveform(entry.sample_rate, full_samples)
                        final_rec.decode_stream(f_stream)
                        cand = str(getattr(getattr(f_stream, "result", None), "text", "") or "").strip()
                    if cand:
                        final_text = cand
                        two_pass_used = True

            if not two_pass_used:
                with self._infer_lock:
                    raw_text = self._flush_online_stream_locked(rec, entry, pcm_bytes)
                    final_text = raw_text
                    if final_text and punct_fn is not None:
                        final_text = _apply_terminal_punctuation(final_text, punct_fn)

            return {"text": final_text, "raw_text": raw_text, "two_pass": two_pass_used}
        finally:
            self._end_request()

    def cancel_stream(self, stream_id: str) -> dict:
        with self._cond:
            removed = self._streams.pop(stream_id, None) is not None
            self._last_activity = time.monotonic()
            self._cond.notify_all()
        return {"cancelled": removed}

    def transcribe(
        self,
        wav_bytes: bytes,
        prompt: str = "",
        temperature: float = 0.0,
        language: str = "en",
        temperature_inc: float = 0.2,
    ) -> str:
        """Backward-compatible one-shot WAV transcription for `/inference` callers (e.g. wake word)."""
        pcm_raw = b""
        sr = 16000
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                sr = wf.getframerate() or 16000
                if wf.getnchannels() == 1 and wf.getsampwidth() == 2:
                    pcm_raw = wf.readframes(wf.getnframes())
        except Exception:
            pcm_raw = wav_bytes
        if not pcm_raw:
            return ""
        hotwords = _extract_hotwords_from_prompt(prompt) if prompt else None
        meta = self.create_stream(sample_rate=sr, hotwords=hotwords)
        sid = meta["stream_id"]
        try:
            res = self.finish_stream(sid, pcm_raw)
            return str(res.get("text") or "").strip()
        except BaseException:
            self.cancel_stream(sid)
            raise

    def _transcribe_raw_unlock_samples(self, samples, sample_rate: int) -> str:
        """Run RAW local STT with zero hotwords and zero OnlinePunct/2-pass post-processing."""
        self._ensure_ready(reason="unlock")
        with self._infer_lock:
            rec = self._recognizer
            if rec is None:
                raise RuntimeError("Transducer model unloaded")
            stream = rec.create_stream()
            return self._flush_stream_samples_locked(rec, stream, sample_rate, samples)

    def unlock_extract(self, pcm_buf: bytearray, sample_rate: int = 16000) -> dict:
        """Extract raw normalized STT transcript + speaker embedding in parallel for voice unlock."""
        t0 = time.monotonic()
        sr = max(8000, min(48000, int(sample_rate or 16000)))
        samples = None
        self._begin_request()
        try:
            usable = (len(pcm_buf) // 2) * 2
            if usable <= 0:
                raise ValueError("empty audio")
            if not self._speaker.is_configured():
                p = self._speaker.resolve_path()
                if p and os.path.islink(p):
                    raise LookupError("refusing symlink speaker model")
                raise LookupError("speaker model not found" if p else "speaker model not configured")
            samples = _pcm16_to_float32(pcm_buf)
            _zero_bytearray(pcm_buf)
            duration_ms = int(round(len(samples) * 1000.0 / sr))
            speech_ms = _compute_speech_ms(samples, sr)
            if speech_ms <= 0:
                return {
                    "ok": True,
                    "transcript": "",
                    "embedding": [],
                    "dim": 0,
                    "duration_ms": duration_ms,
                    "speech_ms": 0,
                    "silence": True,
                    "elapsed_ms": int(round((time.monotonic() - t0) * 1000.0)),
                }
            fut_stt = self._unlock_pool.submit(self._transcribe_raw_unlock_samples, samples, sr)
            fut_spk = self._unlock_pool.submit(self._speaker.extract, samples, sr)
            concurrent.futures.wait((fut_stt, fut_spk))
            raw_text = fut_stt.result()
            embedding = fut_spk.result()
            transcript = _normalize_unlock_transcript(raw_text)
            return {
                "ok": True,
                "transcript": transcript,
                "embedding": embedding,
                "dim": len(embedding),
                "duration_ms": duration_ms,
                "speech_ms": speech_ms,
                "silence": False,
                "elapsed_ms": int(round((time.monotonic() - t0) * 1000.0)),
            }
        finally:
            _zero_samples(samples)
            _zero_bytearray(pcm_buf)
            self._end_request()

    def _health_locked(self) -> dict:
        loaded = self._state == "ready" and self._recognizer is not None
        ready = loaded or (self._ever_ready and self._state in ("standby", "loading", "unloading"))
        spk = self._speaker.health_fields()
        return {
            "status": "ok" if ready else ("error" if self._state == "error" else "loading"),
            "ready": ready,
            "loaded": loaded,
            "warming": self._state == "loading",
            "state": self._state,
            "service": "fogg-stt",
            "backend": "sherpa-onnx",
            "streaming": True,
            "hotwords": self._supports_hotwords,
            "two_pass": self._two_pass_configured,
            "final_loaded": self._final_recognizer is not None,
            "final_warming": self._final_loading,
            "model": self._model_name,
            "final_model": self._final_model_name,
            "speaker_ready": spk["speaker_ready"],
            "speaker_loaded": spk["speaker_loaded"],
            "speaker_warming": spk["speaker_warming"],
            "speaker_model": spk["speaker_model"],
            "provider": self.provider,
            "idle_unload_s": self._idle_unload_s,
            "active_streams": len(self._streams),
            "active_requests": self._active_requests,
            "error": self._error,
        }

    def health(self) -> dict:
        with self._cond:
            return self._health_locked()


def _make_transducer_handler(state: _TransducerState):
    class TransducerSTTHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "fogg-stt-transducer"

        def setup(self):
            super().setup()
            try:
                if self.connection.family in (socket.AF_INET, socket.AF_INET6):
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        def log_message(self, fmt, *args):
            return

        def address_string(self):
            return "unix" if not isinstance(self.client_address, tuple) else str(self.client_address[0])

        def _send_json(self, status: int, payload: dict, *, keep_alive: bool = False):
            raw = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "keep-alive" if keep_alive else "close")
                self.end_headers()
                self.wfile.write(raw)
                if not keep_alive:
                    self.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _authorized(self) -> bool:
            if not state.auth_token:
                return True
            auth = (self.headers.get("Authorization") or "").strip()
            if not auth.startswith("Bearer "):
                return False
            provided = auth[7:].strip()
            return bool(provided) and hmac.compare_digest(provided, state.auth_token)

        def _want_keep_alive(self) -> bool:
            conn_hdr = (self.headers.get("Connection") or "").strip().lower()
            if conn_hdr == "close":
                return False
            return True

        def do_GET(self):
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            route = self.path.split("?", 1)[0].rstrip("/")
            if route in ("", "/health"):
                info = state.health()
                self._send_json(200 if info["ready"] else 503, info)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            keep_alive = self._want_keep_alive()
            if not self._authorized():
                if route in ("/voice/extract", "/unlock/extract"):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                else:
                    self._send_json(401, {"error": "unauthorized"})
                return

            if route == "/shutdown":
                self._send_json(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if route == "/warmup":
                self._send_json(200, state.trigger_warmup(reason="warmup"))
                return
            if route == "/unload":
                self._send_json(200, state.unload_now(reason="manual"))
                return
            if route == "/config":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(data, dict) or "idle_unload_s" not in data:
                        self._send_json(400, {"error": "missing idle_unload_s"})
                        return
                    val = state.set_idle_unload_s(float(data["idle_unload_s"]), source="api")
                except Exception as exc:
                    self._send_json(400, {"error": f"bad config: {exc}"})
                    return
                self._send_json(200, {"idle_unload_s": val})
                return

            if route in ("/voice/extract", "/unlock/extract"):
                _handle_unlock_extract_request(self, state, qs)
                return

            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 32 * 1024 * 1024:
                self._send_json(400, {"error": "invalid content length"})
                return
            body = self.rfile.read(length) if length > 0 else b""

            if route == "/stream/start":
                try:
                    data = json.loads(body.decode("utf-8") or "{}") if body else {}
                    if not isinstance(data, dict):
                        data = {}
                    sr = int(data.get("sample_rate") or 16000)
                    raw_hw = data.get("hotwords")
                    hotwords = [str(w) for w in raw_hw] if isinstance(raw_hw, list) else None
                    res = state.create_stream(sample_rate=sr, hotwords=hotwords)
                except Exception as exc:
                    self._send_json(503, {"error": str(exc)})
                    return
                self._send_json(200, res, keep_alive=keep_alive)
                return

            if route in ("/stream/chunk", "/stream/finish", "/stream/cancel"):
                sid = (qs.get("id") or [""])[0].strip()
                if not sid:
                    self._send_json(400, {"error": "missing stream id"}, keep_alive=keep_alive)
                    return
                try:
                    if route == "/stream/chunk":
                        res = state.feed_chunk(sid, body)
                    elif route == "/stream/finish":
                        res = state.finish_stream(sid, body)
                    else:
                        res = state.cancel_stream(sid)
                except KeyError as exc:
                    self._send_json(404, {"error": str(exc)}, keep_alive=keep_alive)
                    return
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                    return
                self._send_json(200, res, keep_alive=(keep_alive and route == "/stream/chunk"))
                return

            if route not in ("/inference", "/v1/audio/transcriptions"):
                self._send_json(404, {"error": "not found"})
                return
            if not body:
                self._send_json(400, {"error": "missing audio file"})
                return
            ctype = self.headers.get("Content-Type") or ""
            if "multipart/form-data" in ctype:
                fields, file_bytes = _parse_multipart(ctype, body)
                prompt = fields.get("prompt", "")
                language = fields.get("language", "en").strip() or "en"
            else:
                file_bytes, prompt, language = body, "", "en"
            if not file_bytes:
                self._send_json(400, {"error": "missing audio file"})
                return
            try:
                text = state.transcribe(file_bytes, prompt=prompt, language=language)
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return
            self._send_json(200, {"text": text})

    return TransducerSTTHandler


def _run_transducer_server(args) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if sherpa_onnx is None:
        raise RuntimeError("sherpa-onnx is required for --backend transducer")
    cfg_path = args.config or os.path.expanduser("~/.config/fogg/config.toml")
    explicit_idle = args.idle_unload_s is not None
    if explicit_idle:
        idle_s = max(0.0, float(args.idle_unload_s))
    else:
        env_idle = os.environ.get("FOGG_STT_IDLE_UNLOAD_S")
        if env_idle is not None and env_idle.strip():
            idle_s = max(0.0, float(env_idle))
            explicit_idle = True
        else:
            idle_s = _read_idle_unload_from_config(cfg_path, DEFAULT_IDLE_UNLOAD_S)

    auth_token = _read_auth_token(args.token_file)
    state = _TransducerState(
        args.model_dir,
        punct_dir=args.punct_dir,
        final_model_dir=args.final_model_dir,
        speaker_model=args.speaker_model,
        auto_discover_speaker=not bool(args.speaker_model),
        provider=args.provider,
        threads=max(1, args.threads),
        hotwords_score=args.hotwords_score,
        tail_pad_s=args.tail_pad_s,
        idle_unload_s=idle_s,
        explicit_idle_override=explicit_idle,
        config_path=cfg_path if os.path.isfile(cfg_path) else args.config,
        log_file=args.log_file,
        auth_token=auth_token,
        lazy=args.lazy,
    )

    if args.socket:
        httpd = _ThreadingUnixHTTPServer(args.socket, _make_transducer_handler(state))
        where = f"unix://{args.socket}"
    else:
        httpd = _ReusableThreadingHTTPServer((args.host, args.port), _make_transducer_handler(state))
        where = f"http://{args.host}:{args.port}/inference"

    def _shutdown(_signum, _frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    desc = f"{int(round(idle_s))}s" if idle_s > 0 else "never"
    log.info("Fogg streaming Transducer STT listening on %s (idle_unload=%s)", where, desc)
    state.start(eager=not args.lazy)
    try:
        httpd.serve_forever(poll_interval=0.1)
    finally:
        state.stop()
        httpd.server_close()
        if args.socket:
            try:
                if os.path.lexists(args.socket):
                    os.unlink(args.socket)
            except OSError:
                pass
    h = state.health()
    if h.get("error") and not h.get("ready"):
        return 1
    return 0


def _run_proxy_whisper(args, whisper_argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    cfg_path = args.config or os.path.expanduser("~/.config/fogg/config.toml")
    explicit_idle = args.idle_unload_s is not None
    if explicit_idle:
        idle_s = max(0.0, float(args.idle_unload_s))
    else:
        env_idle = os.environ.get("FOGG_STT_IDLE_UNLOAD_S")
        if env_idle is not None and env_idle.strip():
            idle_s = max(0.0, float(env_idle))
            explicit_idle = True
        else:
            idle_s = _read_idle_unload_from_config(cfg_path, DEFAULT_IDLE_UNLOAD_S)

    supervisor = WhisperServerSupervisor(
        whisper_argv,
        idle_unload_s=idle_s,
        explicit_idle_override=explicit_idle,
        config_path=cfg_path if os.path.isfile(cfg_path) else args.config,
        log_file=args.log_file,
        lazy=args.lazy,
    )
    httpd = _ReusableThreadingHTTPServer((args.host, args.port), _make_proxy_handler(supervisor))
    desc = f"{int(round(idle_s))}s" if idle_s > 0 else "never"
    log.info("Fogg STT proxy listening on http://%s:%d/inference (idle_unload=%s)", args.host, args.port, desc)
    supervisor.start(eager=not args.lazy)

    def _shutdown(_signum, _frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        httpd.serve_forever(poll_interval=0.1)
    finally:
        supervisor.stop()
        httpd.server_close()
    return 0


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    whisper_argv: list[str] = []
    if "--" in raw_argv:
        sep = raw_argv.index("--")
        whisper_argv = raw_argv[sep + 1:]
        raw_argv = raw_argv[:sep]

    ap = argparse.ArgumentParser(description="Fogg local STT HTTP server & idle-unloading proxy")
    ap.add_argument("--proxy-whisper", action="store_true", help="Supervise native whisper-server passed after `--`")
    ap.add_argument("--backend", choices=("faster-whisper", "transducer"), default="faster-whisper",
                    help="Local STT engine when not using --proxy-whisper")
    ap.add_argument("--model-dir", default="",
                    help="Path to sherpa-onnx streaming transducer model directory (for --backend transducer)")
    ap.add_argument("--punct-dir", default="",
                    help="Optional path to sherpa-onnx OnlinePunctuation model directory")
    ap.add_argument("--final-model-dir", default="",
                    help="Optional path to offline 2-pass transducer/TDT model directory (e.g. Parakeet-TDT INT8)")
    ap.add_argument("--speaker-model", default="",
                    help="Optional path to sherpa-onnx speaker embedding ONNX model (e.g. wespeaker_en_voxceleb_resnet34_LM.onnx)")
    ap.add_argument("--provider", default="cpu", help="ONNX Runtime execution provider (cpu, cuda, coreml)")
    ap.add_argument("--hotwords-score", type=float, default=DEFAULT_HOTWORDS_SCORE,
                    help="Biasing score for [vocabulary] hotwords under modified_beam_search")
    ap.add_argument("--tail-pad-s", type=float, default=DEFAULT_TRANSDUCER_TAIL_PAD_S,
                    help="Trailing silence padding (seconds) appended on stream finalize to flush lookahead")
    ap.add_argument("--idle-unload-s", type=float, default=None,
                    help="Seconds of inactivity before unloading model (0 = never; defaults to config/300s)")
    ap.add_argument("--config", default=os.environ.get("FOGG_CONFIG", ""),
                    help="Optional Fogg config.toml path for reading/watching speech.idle_unload_s")
    ap.add_argument("--log-file", default=os.environ.get("FOGG_MODEL_LOG", ""),
                    help="Optional runtime log file for load/unload events")
    ap.add_argument("--lazy", action="store_true", help="Start in standby and load model on first request/warmup")
    ap.add_argument("--socket", default="", help="Private owner-only Unix domain socket path")
    ap.add_argument("--token-file", default="", help="Owner-only (0600) bearer token file")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8179)
    ap.add_argument("--model", default="base.en")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--compute-type", default="int8")
    ap.add_argument("--threads", type=int, default=min(6, max(2, (os.cpu_count() or 4) // 2)))
    ap.add_argument("--cache-dir", default=os.path.expanduser("~/.local/share/fogg/models/faster-whisper"))
    args = ap.parse_args(raw_argv)

    if args.proxy_whisper:
        if not whisper_argv:
            ap.error("--proxy-whisper requires the whisper-server command after `--`")
        return _run_proxy_whisper(args, whisper_argv)

    if args.backend == "transducer":
        if not args.model_dir:
            ap.error("--backend transducer requires --model-dir")
        return _run_transducer_server(args)

    if WhisperModel is None or np is None:
        raise RuntimeError("faster-whisper and numpy are required for user-space STT mode")

    auth_token = _read_auth_token(args.token_file)
    cfg_path = args.config or os.path.expanduser("~/.config/fogg/config.toml")
    state = _STTState(
        args.model,
        args.device,
        args.compute_type,
        args.cache_dir,
        max(1, args.threads),
        auth_token=auth_token,
        speaker_model=args.speaker_model,
        auto_discover_speaker=not bool(args.speaker_model),
        config_path=cfg_path if os.path.isfile(cfg_path) else args.config,
        log_file=args.log_file,
    )

    # Bind the private control socket BEFORE loading the model so authenticated
    # POST /shutdown works immediately even during model warmup (GET /health
    # reports HTTP 503 loading until ready, then HTTP 200 ready: true).
    if args.socket:
        httpd = _ThreadingUnixHTTPServer(args.socket, _make_handler(state))
        where = f"unix://{args.socket}"
    else:
        ThreadingHTTPServer.allow_reuse_address = True
        httpd = ThreadingHTTPServer((args.host, args.port), _make_handler(state))
        where = f"http://{args.host}:{args.port}/inference"

    def _shutdown(_signum, _frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    def _warmup():
        try:
            state.load()
            print(f"Fogg user-space STT ready on {where} ({args.model}, {args.device}/{args.compute_type})", flush=True)
        except Exception:
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    loader = threading.Thread(target=_warmup, daemon=True)
    loader.start()

    try:
        httpd.serve_forever(poll_interval=0.1)
    finally:
        state.stop()
        httpd.server_close()
        if args.socket:
            try:
                if os.path.lexists(args.socket):
                    os.unlink(args.socket)
            except OSError:
                pass
    if state.error and not state.ready:
        return 1
    if loader.is_alive():
        os._exit(0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
