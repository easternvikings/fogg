#!/usr/bin/env python3
"""Minimal local Whisper HTTP server for Fogg zero-setup standard installation.

Implements the same `POST /inference` (multipart/form-data) + `GET /health`
contract used by `whisper-server` (`whisper_infer_url` in `fogg_core/audio.py`),
running purely in user space via `faster-whisper` (`~/.local/share/fogg/stt-venv`).

When started with `--socket` and `--token-file`, listens exclusively on a
private owner-only (`0600`) Unix domain socket and authenticates every request
with `Authorization: Bearer <token>`, including graceful `POST /shutdown`.
"""

import argparse
from email.parser import BytesParser
from email.policy import default as email_default_policy
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import signal
import socketserver
import stat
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


class _STTState:
    def __init__(self, model_name: str, device: str, compute_type: str, cache_dir: str, threads: int, auth_token: str = ""):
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

        def log_message(self, fmt, *args):
            return

        def address_string(self):
            return "unix"

        def _send_json(self, status: int, payload: dict):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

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
                self._send_json(code, {
                    "status": "ok" if state.ready else ("error" if state.error else "loading"),
                    "ready": state.ready,
                    "service": "fogg-stt",
                    "backend": "faster-whisper",
                    "model": state.model_name,
                    "error": state.error,
                })
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            route = self.path.split("?", 1)[0]
            if route == "/shutdown":
                self._send_json(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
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
    ap.add_argument("--socket", default="", help="Private owner-only Unix domain socket path")
    ap.add_argument("--token-file", default="", help="Owner-only (0600) bearer token file")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8179)
    ap.add_argument("--model", default="base.en")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--compute-type", default="int8")
    ap.add_argument("--threads", type=int, default=min(6, max(2, (os.cpu_count() or 4) // 2)))
    ap.add_argument("--cache-dir", default=os.path.expanduser("~/.local/share/fogg/models/faster-whisper"))
    args = ap.parse_args(argv)

    auth_token = _read_auth_token(args.token_file)
    state = _STTState(args.model, args.device, args.compute_type, args.cache_dir, max(1, args.threads), auth_token=auth_token)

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
