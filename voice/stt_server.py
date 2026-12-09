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
from email.parser import BytesParser
from email.policy import default as email_default_policy
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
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
import wave

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    from faster_whisper import WhisperModel
except ImportError:  # pragma: no cover
    WhisperModel = None  # type: ignore[assignment]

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

    def transcribe(self, wav_bytes: bytes, prompt: str = "", temperature: float = 0.0, language: str = "en") -> str:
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
            if route == "/warmup":
                self._send_json(200, {"status": "ok" if state.ready else "loading", "ready": state.ready, "loaded": state.ready})
                return
            if route == "/config":
                self._send_json(200, {"idle_unload_s": 0})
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
            else:
                file_bytes, prompt, temperature, language = body, "", 0.0, "en"
            if not file_bytes:
                self._send_json(400, {"error": "missing audio file"})
                return
            try:
                text = state.transcribe(file_bytes, prompt=prompt, temperature=temperature, language=language)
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
            "error": self._error,
        }

    def health(self) -> dict:
        with self._cond:
            return self._health_locked()


def _make_proxy_handler(supervisor: WhisperServerSupervisor):
    class STTProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "fogg-stt-proxy whisper.cpp"

        def log_message(self, fmt, *args):
            return

        def _send_json(self, status: int, payload: dict):
            raw = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            route = self.path.split("?", 1)[0].rstrip("/")
            if route in ("", "/health"):
                info = supervisor.health()
                self._send_json(200 if info["ready"] else 503, info)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            route = self.path.split("?", 1)[0]
            if route == "/shutdown":
                self._send_json(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if route == "/warmup":
                self._send_json(200, supervisor.trigger_warmup(reason="warmup"))
                return
            if route == "/unload":
                self._send_json(200, supervisor.unload_now(reason="manual"))
                return
            if route == "/config":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(data, dict) or "idle_unload_s" not in data:
                        self._send_json(400, {"error": "missing idle_unload_s"})
                        return
                    val = supervisor.set_idle_unload_s(float(data["idle_unload_s"]), source="api")
                except Exception as exc:
                    self._send_json(400, {"error": f"bad config: {exc}"})
                    return
                self._send_json(200, {"idle_unload_s": val})
                return
            if route not in ("/inference", "/v1/audio/transcriptions"):
                self._send_json(404, {"error": "not found"})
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
                    self._send_json(503, {"error": str(exc)})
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
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(resp_body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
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

    ap = argparse.ArgumentParser(description="Fogg local Whisper HTTP server & idle-unloading proxy")
    ap.add_argument("--proxy-whisper", action="store_true", help="Supervise native whisper-server passed after `--`")
    ap.add_argument("--idle-unload-s", type=float, default=None,
                    help="Seconds of inactivity before unloading whisper-server (0 = never; defaults to config/300s)")
    ap.add_argument("--config", default=os.environ.get("FOGG_CONFIG", ""),
                    help="Optional Fogg config.toml path for reading/watching speech.idle_unload_s")
    ap.add_argument("--log-file", default=os.environ.get("FOGG_MODEL_LOG", ""),
                    help="Optional runtime log file for load/unload events")
    ap.add_argument("--lazy", action="store_true", help="Start in standby and load whisper-server on first request/warmup")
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

    if WhisperModel is None or np is None:
        raise RuntimeError("faster-whisper and numpy are required for user-space STT mode")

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
