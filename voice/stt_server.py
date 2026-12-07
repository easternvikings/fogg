#!/usr/bin/env python3
"""Minimal local Whisper HTTP server for Fogg zero-setup standard installation.

Implements the same `POST /inference` (multipart/form-data) + `GET /health`
contract used by `whisper-server` (`whisper_infer_url` in `fogg_core/audio.py`),
running purely in user space via `faster-whisper` (`~/.local/share/fogg/stt-venv`).
"""

import argparse
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import signal
import sys
import threading
import wave

import numpy as np
from faster_whisper import WhisperModel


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


class _STTState:
    def __init__(self, model_name: str, device: str, compute_type: str, cache_dir: str, threads: int):
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self.cache_dir = cache_dir
        self.threads = threads
        self.model: WhisperModel | None = None
        self.error: str = ""
        self.ready = False
        self.infer_lock = threading.Lock()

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

    def transcribe(self, wav_bytes: bytes, prompt: str = "", temperature: float = 0.0) -> str:
        if not self.ready or self.model is None:
            raise RuntimeError(self.error or "Model still loading")
        audio = _wav_to_audio_input(wav_bytes)
        if isinstance(audio, np.ndarray) and audio.size == 0:
            return ""
        kwargs = {
            "beam_size": 1,
            "best_of": 1,
            "temperature": temperature,
            "vad_filter": True,
            "condition_on_previous_text": False,
        }
        if self.model_name.endswith(".en"):
            kwargs["language"] = "en"
        if prompt:
            kwargs["initial_prompt"] = prompt
        with self.infer_lock:
            segments, _ = self.model.transcribe(audio, **kwargs)
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return " ".join(parts).strip()


def _make_handler(state: _STTState):
    class STTHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def _send_json(self, status: int, payload: dict):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.rstrip("/") in ("", "/health"):
                code = 200 if state.ready else 503
                self._send_json(code, {
                    "status": "ok" if state.ready else ("error" if state.error else "loading"),
                    "ready": state.ready,
                    "backend": "faster-whisper",
                    "model": state.model_name,
                    "error": state.error,
                })
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            if self.path.split("?", 1)[0] not in ("/inference", "/v1/audio/transcriptions"):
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
                try:
                    temperature = float(fields.get("temperature", "0.0"))
                except ValueError:
                    temperature = 0.0
            else:
                file_bytes, prompt, temperature = body, "", 0.0
            if not file_bytes:
                self._send_json(400, {"error": "missing audio file"})
                return
            try:
                text = state.transcribe(file_bytes, prompt=prompt, temperature=temperature)
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
                return
            self._send_json(200, {"text": text})

    return STTHandler


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fogg user-space local Whisper HTTP server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8179)
    ap.add_argument("--model", default="base.en")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--compute-type", default="int8")
    ap.add_argument("--threads", type=int, default=min(6, max(2, (os.cpu_count() or 4) // 2)))
    ap.add_argument("--cache-dir", default=os.path.expanduser("~/.local/share/fogg/models/faster-whisper"))
    args = ap.parse_args(argv)

    state = _STTState(args.model, args.device, args.compute_type, args.cache_dir, max(1, args.threads))
    # Load model synchronously before binding so TCP readiness == inference readiness
    # (matching whisper-server behavior expected by `subtitles_endpoint`).
    state.load()

    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((args.host, args.port), _make_handler(state))

    def _shutdown(_signum, _frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print(f"Fogg user-space STT ready on http://{args.host}:{args.port}/inference ({args.model}, {args.device}/{args.compute_type})", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
