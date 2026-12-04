#!/usr/bin/env python3
"""Local streaming TTS server for fogg (Kokoro-82M).

Endpoints on localhost:
  GET  /health   200 JSON once loaded & warmed up (503 while starting or on error)
  POST /stream   chunked raw 16-bit signed LE mono PCM (audio/pcm)
  POST /speak    complete 16-bit WAV (audio/wav) for batch callers
  POST /cancel   abort any in-flight synthesis
"""

import argparse
import http.server
import io
import json
import logging
import os
import re
import signal
import threading
import time
import urllib.parse
import wave
from typing import Any, Iterator

import numpy as np

log = logging.getLogger("fogg.voice")

DEFAULT_BACKEND = "kokoro"
DEFAULT_MODEL = "hexgrad/Kokoro-82M"
DEFAULT_SPEAKER = "af_bella"
DEFAULT_LANGUAGE = "English"
DEFAULT_SPEED = 1.25
DEFAULT_TRIM_SILENCE = True
DEFAULT_MAX_PAUSE_MS = 35.0

KOKORO_LANG_PREFIXES = frozenset("abefhijpz")
KOKORO_LANG_MAP = {
    "a": "a", "en": "a", "en-us": "a", "en_us": "a", "english": "a", "american": "a", "american english": "a",
    "b": "b", "en-gb": "b", "en_gb": "b", "british": "b", "british english": "b",
    "e": "e", "es": "e", "spanish": "e",
    "f": "f", "fr": "f", "fr-fr": "f", "french": "f",
    "h": "h", "hi": "h", "hindi": "h",
    "i": "i", "it": "i", "italian": "i",
    "j": "j", "ja": "j", "japanese": "j",
    "p": "p", "pt": "p", "pt-br": "p", "portuguese": "p",
    "z": "z", "zh": "z", "chinese": "z", "mandarin": "z",
}
_KOKORO_VOICE_PART_RE = re.compile(r"^[abefhijpz][fm]_[a-z0-9_]+$", re.IGNORECASE)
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


def float_to_pcm16(audio: np.ndarray) -> bytes:
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return b""
    np.clip(arr, -1.0, 1.0, out=arr)
    return (arr * 32767.0).astype("<i2").tobytes()


class StreamingSilenceTrimmer:
    """Streaming silence trimmer and internal pause compressor with raised-cosine fades."""

    def __init__(
        self, sample_rate: int = 24000, max_pause_ms: float = DEFAULT_MAX_PAUSE_MS,
        threshold: float = 0.014, frame_ms: float = 10.0, fade_ms: float = 5.0, trim_edges: bool = True,
    ) -> None:
        self.sr = max(1, int(sample_rate))
        self.frame_len = max(1, int(round(self.sr * frame_ms / 1000.0)))
        self.max_pause_frames = max(0, int(round(max(0.0, float(max_pause_ms)) / frame_ms)))
        self.fade_len = min(self.frame_len, max(1, int(round(self.sr * fade_ms / 1000.0))))
        self.threshold = float(threshold)
        self.trim_edges = bool(trim_edges)
        self._buf = np.empty(0, dtype=np.float32)
        self._started = False
        self._preroll: np.ndarray | None = None
        self._pending_silence: list[np.ndarray] = []
        self._resume_preroll: np.ndarray | None = None
        self._dropped_silence = False
        self._last_tail: np.ndarray | None = None

    def _is_speech(self, frame: np.ndarray) -> bool:
        return float(np.sqrt(np.mean(frame * frame))) >= self.threshold

    def _fade(self, frame: np.ndarray, fade_out: bool = False) -> np.ndarray:
        out = frame.copy()
        n = min(self.fade_len, len(out))
        ramp = 0.5 * (1.0 + (np.cos(np.linspace(0.0, np.pi, n, dtype=np.float32)) if fade_out else -np.cos(np.linspace(0.0, np.pi, n, dtype=np.float32))))
        if fade_out:
            out[-n:] *= ramp
        else:
            out[:n] *= ramp
        return out

    def process(self, audio: np.ndarray) -> np.ndarray:
        arr = np.asarray(audio, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return np.empty(0, dtype=np.float32)
        if self._buf.size:
            arr = np.concatenate((self._buf, arr))
        n_frames = len(arr) // self.frame_len
        self._buf = arr[n_frames * self.frame_len:].copy()
        if n_frames == 0:
            return np.empty(0, dtype=np.float32)

        out: list[np.ndarray] = []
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
                            w_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, self.fade_len, dtype=np.float32)))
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
        return np.concatenate(out) if out else np.empty(0, dtype=np.float32)

    def finish(self) -> np.ndarray:
        out: list[np.ndarray] = []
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
        self._buf = np.empty(0, dtype=np.float32)
        self._pending_silence = []
        self._resume_preroll = self._preroll = None
        return np.concatenate(out) if out else np.empty(0, dtype=np.float32)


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
        self.ready = threading.Event()
        self._gpu_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._cancels: set[threading.Event] = set()
        self.last_cancelled: bool = False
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

    def load(self) -> None:
        _init_espeak_loader()
        import torch
        from kokoro import KModel

        if self.device == "cuda" and not torch.cuda.is_available():
            log.warning("CUDA requested for Kokoro but not available; falling back to CPU")
            self.device = "cpu"
        t0 = time.monotonic()
        log.info("Loading Kokoro (%s) on %s...", self.model_id, self.device)
        self.kmodel = KModel(repo_id=self.model_id).to(self.device).eval()
        lang_code = kokoro_lang_code(self.speaker, self.language)
        pipe = self._get_pipeline(lang_code)
        pipe.load_voice(self.speaker)
        log.info("Loaded Kokoro %s (voice=%s, lang=%s) in %.2fs", self.model_id, self.speaker, lang_code, time.monotonic() - t0)

        if self.do_warmup:
            self.status = "warming"
            t1 = time.monotonic()
            for res in pipe("Hello.", voice=self.speaker, speed=self.speed):
                _ = getattr(res, "audio", None)
            if self.device == "cuda" and torch.cuda.is_available():
                torch.cuda.synchronize()
            log.info("Kokoro warmup finished in %.2fs (sample_rate=%d)", time.monotonic() - t1, self.sample_rate)

        self.status = "ready"
        self.ready.set()

    def _generate_raw(self, text: str, *, voice: str, lang_code: str, speed: float) -> Iterator[np.ndarray]:
        gen = self._get_pipeline(lang_code)(text, voice=voice, speed=speed)
        try:
            for item in gen:
                audio = getattr(item, "audio", None)
                if audio is None and isinstance(item, tuple) and len(item) >= 3:
                    audio = item[2]
                if audio is None:
                    continue
                arr = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio, dtype=np.float32)
                arr = np.asarray(arr, dtype=np.float32).reshape(-1)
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
                    self.last_cancelled = True
                    return
                self.last_cancelled = False
                t0, first_ms, total_bytes, sr = time.monotonic(), None, 0, self.sample_rate
                trimmer = StreamingSilenceTrimmer(sample_rate=sr, max_pause_ms=pause_ms, threshold=0.006) if do_trim else None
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
                    self.last_cancelled = cancel.is_set()
                    log.info(
                        "synthesized %d chars -> %.2fs audio (backend=kokoro, voice=%s, native_speed=%.2fx, trim=%s, ttfa=%s ms, total=%d ms, cancelled=%s)",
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
            "model": self.model_id,
            "model_type": "kokoro",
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


def make_handler(engine: Any):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - " + fmt, self.address_string(), *args)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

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
                engine.cancel_active()
                self._send_json(200, {"cancelled": True})
                return
            if path not in ("/stream", "/speak"):
                self._send_json(404, {"error": "not found"})
                return
            if not engine.ready.is_set():
                self._send_json(503, engine.health())
                return
            try:
                text, opts = self._parse_request()
            except Exception as e:
                self._send_json(400, {"error": f"bad request: {e}"})
                return
            if not text:
                self._send_json(400, {"error": "empty text"})
                return
            (self._handle_stream if path == "/stream" else self._handle_speak)(text, opts)

        def _handle_stream(self, text: str, opts: dict[str, Any]) -> None:
            headers_sent = False
            try:
                for pcm, sr in engine.stream_pcm(text, **self._stream_kw(opts)):
                    if not headers_sent:
                        self.send_response(200)
                        self.send_header("Content-Type", f"audio/pcm; rate={sr}; channels=1; format=s16le")
                        self.send_header("X-Sample-Rate", str(sr))
                        self.send_header("X-Channels", "1")
                        self.send_header("X-Sample-Width", "2")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        headers_sent = True
                    self.wfile.write(f"{len(pcm):x}\r\n".encode("ascii") + pcm + b"\r\n")
                    self.wfile.flush()
                if headers_sent:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                else:
                    self._send_json(500, {"error": "no audio generated"})
            except (BrokenPipeError, ConnectionResetError):
                log.info("Client disconnected mid-stream (barge-in); stopping generation")
            except Exception as e:
                log.exception("Stream synthesis error")
                if not headers_sent:
                    self._send_json(500, {"error": str(e)})

        def _handle_speak(self, text: str, opts: dict[str, Any]) -> None:
            chunks, sr = [], engine.sample_rate
            try:
                for pcm, sr in engine.stream_pcm(text, **self._stream_kw(opts)):
                    chunks.append(pcm)
            except Exception as e:
                log.exception("WAV synthesis error")
                self._send_json(500, {"error": str(e)})
                return
            if not chunks:
                self._send_json(500, {"error": "no audio generated"})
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
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(description="Local streaming TTS server for Fogg (Kokoro-82M)")
    p.add_argument("--host", default=env("FOGG_VOICE_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(env("FOGG_VOICE_PORT", "8177")))
    p.add_argument("--model", default=env("FOGG_VOICE_MODEL", DEFAULT_MODEL))
    p.add_argument("--speaker", default=env("FOGG_VOICE_SPEAKER", DEFAULT_SPEAKER))
    p.add_argument("--language", default=env("FOGG_VOICE_LANGUAGE", DEFAULT_LANGUAGE))
    p.add_argument("--speed", type=float, default=float(env("FOGG_VOICE_SPEED", str(DEFAULT_SPEED))))
    p.add_argument("--trim-silence", action=argparse.BooleanOptionalAction,
                   default=env("FOGG_VOICE_TRIM_SILENCE", "1").lower() not in ("0", "false", "no", "off"))
    p.add_argument("--max-pause-ms", type=float, default=float(env("FOGG_VOICE_MAX_PAUSE_MS", str(DEFAULT_MAX_PAUSE_MS))))
    p.add_argument("--device", default=env("FOGG_VOICE_DEVICE", "cuda"))
    p.add_argument("--no-warmup", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def build_engine(args: argparse.Namespace) -> KokoroVoiceEngine:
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


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    engine = build_engine(args)
    server = ReusableThreadingHTTPServer((args.host, args.port), make_handler(engine))
    log.info("Listening on http://%s:%d (loading Kokoro-82M in background...)", args.host, args.port)

    def _load_worker() -> None:
        try:
            engine.load()
        except Exception as e:
            engine.status, engine.error = "error", str(e)
            log.exception("Failed to load Kokoro voice engine")

    threading.Thread(target=_load_worker, daemon=True).start()
    shutdown = lambda *_: (log.info("Shutting down voice server..."), threading.Thread(target=server.shutdown, daemon=True).start())
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
