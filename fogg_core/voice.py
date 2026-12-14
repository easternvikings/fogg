# ------------------------------------------------------------------ voice --
#
# Spoken voice for fogg's own `answer` replies. Uses either a streaming HTTP
# TTS server (such as the bundled local Kokoro-82M daemon returning chunked
# 16-bit PCM, or any endpoint returning audio/wav) or a local command
# (e.g. Piper), playing through the same spark & barge-in path as `fogg speak`.
# If TTS fails or is unavailable, replies degrade gracefully to text-only subtitles.

VOICE_UNIT = f"{_UNIT_PREFIX}voice.service"
DEFAULT_VOICE_BACKEND = "auto"
DEFAULT_VOICE_MODEL = "hexgrad/Kokoro-82M"
DEFAULT_VOICE_SPEAKER = "af_bella"
DEFAULT_VOICE_SPEED = 1.1
DEFAULT_VOICE_TRIM_SILENCE = True
DEFAULT_VOICE_MAX_PAUSE_MS = 70.0


def voice_state_path():
    return os.path.join(STATE_DIR, "voice")


def voice_enabled(cfg):
    v = cfg.get("voice") if isinstance(cfg, dict) else None
    has_cfg_val = isinstance(v, dict) and "enabled" in v
    cfg_val = bool(v["enabled"]) if has_cfg_val else False
    state_path = voice_state_path()
    cfg_path = cfg.get("_path") if isinstance(cfg, dict) else None
    if has_cfg_val and isinstance(cfg_path, str) and cfg_path:
        try:
            if os.path.exists(state_path) and os.path.getmtime(cfg_path) > os.path.getmtime(state_path) + 0.05:
                return cfg_val
        except OSError:
            pass
    return _read_toggle(state_path, cfg_val)


def set_voice(on):
    _write_toggle(voice_state_path(), on)


def voice_settings(cfg):
    import urllib.parse
    v = cfg.get("voice", {})
    url = str(v.get("url") or "").strip()
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and url == "http://127.0.0.1:8177/stream":
        url = f"http://127.0.0.1:{DEFAULT_VOICE_PORT}/stream"
    parsed = urllib.parse.urlsplit(url) if url else None
    host = (parsed.hostname if parsed and parsed.hostname else None) or str(v.get("host") or "127.0.0.1")
    default_port = DEFAULT_VOICE_PORT if IS_DEV_SANDBOX else 8177
    raw_port = v.get("port")
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and raw_port in (None, 8177, "8177"):
        raw_port = default_port
    port = (parsed.port if parsed and parsed.port else None) or int(raw_port if raw_port is not None else default_port)
    default_idle = speech_settings(cfg)["idle_unload_s"]
    try:
        idle_s = max(0, min(86400, int(round(float(v.get("idle_unload_s", default_idle))))))
    except (TypeError, ValueError):
        idle_s = default_idle
    try:
        backend = _parse_voice_backend(v.get("backend", DEFAULT_VOICE_BACKEND))
    except Problem:
        backend = DEFAULT_VOICE_BACKEND
    default_py = os.path.join(DATA_DIR, "voice-venv", "bin", "python")
    env_voice_py = str(os.environ.get("FOGG_VOICE_PYTHON") or "").strip()
    if env_voice_py:
        exp_env_py = os.path.expanduser(env_voice_py)
        if os.path.isfile(exp_env_py) and os.access(exp_env_py, os.X_OK):
            default_py = exp_env_py
    raw_py = str(v.get("python") or "").strip()
    prod_default_py = os.path.expanduser("~/.local/share/fogg/voice-venv/bin/python")
    if IS_DEV_SANDBOX and (not raw_py or os.path.expanduser(raw_py) == prod_default_py):
        py_bin = default_py
    elif env_voice_py and (not raw_py or os.path.expanduser(raw_py) == prod_default_py):
        py_bin = default_py
    else:
        py_bin = os.path.expanduser(raw_py or default_py)
    return {
        "url": url,
        "command": v.get("command"),
        "host": host,
        "port": port,
        "backend": backend,
        "onnx_dir": os.path.expanduser(str(v.get("onnx_dir") or "")).strip() if v.get("onnx_dir") else "",
        "model": str(v.get("model") or DEFAULT_VOICE_MODEL).strip() or DEFAULT_VOICE_MODEL,
        "speaker": str(v.get("speaker") or DEFAULT_VOICE_SPEAKER).strip() or DEFAULT_VOICE_SPEAKER,
        "speed": max(0.5, min(2.5, float(v.get("speed", DEFAULT_VOICE_SPEED)))),
        "volume": max(0.0, min(1.0, float(v.get("volume", 1.0)))),
        "trim_silence": bool(v.get("trim_silence", DEFAULT_VOICE_TRIM_SILENCE)),
        "max_pause_ms": max(0.0, float(v.get("max_pause_ms", DEFAULT_VOICE_MAX_PAUSE_MS))),
        "device": str(v.get("device") or "cuda"),
        "timeout_s": float(v.get("timeout_s", 20)),
        "idle_unload_s": idle_s,
        "python": py_bin,
    }


def voice_is_streaming(cfg):
    return bool((cfg.get("voice") or {}).get("url"))


def voice_headers(cfg, preempt=False):
    v = cfg.get("voice", {})
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    val = v.get("speaker")
    if val is not None and str(val).strip():
        clean = str(val).strip().encode("ascii", "ignore").decode("ascii")
        if clean:
            headers["X-Voice-Speaker"] = clean
    if "speed" in v and v["speed"] is not None:
        headers["X-Voice-Speed"] = f"{max(0.5, min(2.5, float(v['speed']))):.3g}"
    if "trim_silence" in v:
        headers["X-Voice-Trim-Silence"] = "1" if v["trim_silence"] else "0"
    if "max_pause_ms" in v and v["max_pause_ms"] is not None:
        headers["X-Voice-Max-Pause-Ms"] = f"{max(0.0, float(v['max_pause_ms'])):.3g}"
    if preempt:
        headers["X-Voice-Preempt"] = "1"
    return headers


def voice_health(cfg, timeout=1.5):
    """Query GET /health on the configured voice HTTP server. Returns parsed
    JSON dict (even on 503 while loading/warming), or None when unreachable."""
    import json
    import urllib.error
    import urllib.parse
    import urllib.request
    vs = voice_settings(cfg)
    if not vs["url"] or not _external_http_voice_allowed(cfg, vs["url"]):
        return None
    p = urllib.parse.urlsplit(vs["url"])
    if p.scheme not in ("http", "https") or not p.netloc:
        return None
    health_url = f"{p.scheme}://{p.netloc}/health"
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", errors="replace"))
        except Exception:
            return {"ready": False, "status": f"http {e.code}"}
    except Exception:
        return None


def _parse_pcm_params(resp):
    import re
    ctype = resp.getheader("Content-Type") or ""
    rate = int(resp.getheader("X-Sample-Rate") or 0)
    channels = int(resp.getheader("X-Channels") or 0)
    width = int(resp.getheader("X-Sample-Width") or 2)
    if not rate:
        m = re.search(r"rate=(\d+)", ctype)
        rate = int(m.group(1)) if m else 24000
    if not channels:
        m = re.search(r"channels=(\d+)", ctype)
        channels = int(m.group(1)) if m else 1
    return rate, channels, width


def synthesize(cfg, text, wav_path):
    """Turn `text` into a 16-bit WAV file at `wav_path` using [voice]."""
    import subprocess
    import urllib.request
    import wave
    v = cfg.get("voice", {})
    timeout = float(v.get("timeout_s", 15))
    if v.get("url"):
        req = urllib.request.Request(
            v["url"], data=text.encode("utf-8"),
            headers=voice_headers(cfg),
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "audio/pcm" in ctype:
                    rate, channels, width = _parse_pcm_params(r)
                else:
                    rate = channels = width = 0
        except Exception as e:
            raise Problem(f"Voice server failed: {e}") from None
        if not data:
            raise Problem("Voice server returned empty audio")
        if rate:
            with wave.open(wav_path, "wb") as w:
                w.setnchannels(channels)
                w.setsampwidth(width)
                w.setframerate(rate)
                w.writeframes(data)
        else:
            with open(wav_path, "wb") as f:
                f.write(data)
        return wav_path
    cmd = v.get("command")
    if not cmd:
        raise Problem("No voice command or URL configured under [voice]")
    raw = [cmd] if isinstance(cmd, str) else list(cmd)
    uses_text = any("{text}" in part for part in raw)
    uses_wav = any("{wav}" in part for part in raw)
    argv = expand([part.replace("{wav}", wav_path).replace("{text}", text) for part in raw])
    try:
        r = subprocess.run(
            argv,
            input=None if uses_text else (text + "\n").encode("utf-8"),
            capture_output=True, timeout=timeout,
        )
    except FileNotFoundError:
        raise Problem(f"Voice command not found: {argv[0]}") from None
    except subprocess.TimeoutExpired:
        raise Problem("Voice synthesis took too long") from None
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace").strip().splitlines()
        raise Problem(f"Voice failed: {(err or ['non-zero exit'])[-1][:120]}")
    if not uses_wav:
        with open(wav_path, "wb") as f:
            f.write(r.stdout)
    if not os.path.exists(wav_path) or os.path.getsize(wav_path) == 0:
        raise Problem("Voice command produced no audio")
    return wav_path


def _find_audio_player():
    import shutil
    return next((p for p in ("pw-play", "paplay") if shutil.which(p)), None)


def _player_argv(player, *, raw=False, rate=24000, channels=1, source="-", volume=1.0):
    """`volume` is Fogg's own voice level (`voice.volume`), a fraction of the system volume."""
    quieter = volume < 0.995
    if player == "pw-play":
        extra = ["--raw", "--rate", str(rate), "--channels", str(channels), "--format", "s16", "--latency", "30ms"] if raw else []
        if quieter:
            extra += ["--volume", f"{max(0.0, volume):.2f}"]
        return ["pw-play", *extra, "-P", FOGG_PW_PROPS, source]
    extra = ["--raw", f"--rate={rate}", f"--channels={channels}", "--format=s16le"] if raw else []
    if quieter:
        extra.append(f"--volume={int(round(65536 * max(0.0, volume)))}")
    return ["paplay", *extra, "--property=application.id=fogg", "--property=application.name=Fogg", source]


def _wait_hush_pause(spark, get_said, stop_fn):
    """Pause playback while wake listener checks a sound over fogg's voice.
    Returns True if playback must abort/stop, False to resume."""
    spark.send({"state": "level", "level": 0, "said": get_said()})
    waited = last_ka = time.monotonic()
    while read("hush") == "pause" and time.monotonic() - waited < 8:
        if stop_fn():
            return True
        if time.monotonic() - last_ka >= 1.0:
            spark.send({"state": "level", "level": 0, "said": get_said()})
            last_ka = time.monotonic()
        time.sleep(FRAME_S)
    return stop_fn() or read("hush") == "stop"


def _cut_to_word(text, pos):
    end = min(max(0, pos), len(text))
    while end < len(text) and not text[end].isspace():
        end += 1
    return text[:end].strip()


class _SentenceAudio:
    """In-flight PCM buffer for a single streamed sentence."""

    def __init__(self, text, lit, index):
        import threading
        self.text, self.lit, self.index = text, lit, index
        self.rate, self.channels = 24000, 1
        self.pcm, self.error = bytearray(), None
        self.lock = threading.Lock()
        self.first_byte = threading.Event()
        self.done = threading.Event()

    def append(self, chunk):
        with self.lock:
            self.pcm.extend(chunk)
        self.first_byte.set()

    def length(self):
        with self.lock:
            return len(self.pcm)

    def slice(self, start, end):
        with self.lock:
            return bytes(self.pcm[start:end])

    def snapshot(self):
        with self.lock:
            return bytes(self.pcm)


class VoiceStream:
    """Streams sentences over HTTP (chunked PCM or WAV) directly into a single
    low-latency PipeWire player with orb motion, word highlighting, and barge-in."""

    def __init__(self, cfg, heard=None, dry=False, hold_audio=False, kind="answer", bug_id=None,
                 show_overlay=True, on_level=None, on_progress=None, extra_overlay=None, end_hold_ms=1500,
                 allow_barge_in=None):
        import queue
        import threading
        self.cfg, self.heard, self.dry, self.hold_audio = cfg, heard, dry, bool(hold_audio)
        self.kind = str(kind or "answer").strip() or "answer"
        self.allow_barge_in = (not dry and self.kind == "answer") if allow_barge_in is None else bool(allow_barge_in)
        self.bug_id = str(bug_id or "").strip() or None
        self.show_overlay = bool(show_overlay)
        self.on_level = on_level
        self.on_progress = on_progress
        self.extra_overlay = dict(extra_overlay) if isinstance(extra_overlay, dict) else {}
        self.end_hold_ms = max(200, int(end_hold_ms or 1500))
        self._t0, self._began = time.monotonic(), now_ms()
        self._lock, self._conn_lock = threading.Lock(), threading.Lock()
        self._fetch_q, self._play_q = queue.Queue(), queue.Queue()
        self._aborted = threading.Event()
        self._barged = threading.Event()
        self._finished, self._count, self._total_chars, self._said = False, 0, 0, 0
        self._display_text, self._shown_text, self._first_error, self._active_conn = "", "", None, None
        self._keepalive_conn, self._keepalive_target = None, None
        self._facts = {"spoken": True}
        self._fetcher = threading.Thread(target=self._fetch_loop, daemon=True)
        self._player_thread = threading.Thread(target=self._play_loop, daemon=True)
        self._fetcher.start()
        self._player_thread.start()

    def push(self, piece, full_text=None):
        if not piece or not piece.strip():
            return
        with self._lock:
            if self._finished or self._aborted.is_set():
                return
            start, end = self._total_chars, self._total_chars + len(piece)
            self._total_chars = end
            self._display_text = full_text if (full_text and len(full_text) >= end) else (self._display_text + piece)
            item = _SentenceAudio(piece, (start, end), self._count)
            self._count += 1
        self._fetch_q.put(item)
        self._play_q.put(item)

    def finish(self, final_text=None):
        with self._lock:
            if self._finished:
                return
            self._finished = True
            if final_text:
                self._display_text = final_text
        self._fetch_q.put(None)
        self._play_q.put(None)

    def abort(self):
        self._aborted.set()
        self._close_active_conn()
        self.finish()
        self._player_thread.join(timeout=2)
        self._fetcher.join(timeout=1)

    @property
    def failed(self):
        return self._first_error is not None or "voice_error" in self._facts

    @property
    def barged_in(self):
        return self._barged.is_set() or bool(self._facts.get("barged_in"))

    @property
    def shown_text(self):
        with self._lock:
            return self._shown_text

    def wait(self):
        self.finish()
        self._player_thread.join()
        self._fetcher.join(timeout=1)
        if self._first_error is not None:
            raise Problem(str(self._first_error))
        return dict(self._facts)

    def _display(self):
        with self._lock:
            return self._display_text

    def _close_active_conn(self):
        with self._conn_lock:
            conn, self._active_conn = self._active_conn, None
            kconn, self._keepalive_conn = self._keepalive_conn, None
            self._keepalive_target = None
        for c in (conn, kconn):
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass

    @staticmethod
    def _make_tts_conn(parsed, timeout):
        import http.client
        import socket

        base = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection

        class _NoDelayTTSConnection(base):
            def connect(self_c):
                super().connect()
                try:
                    if self_c.sock is not None and self_c.sock.family in (socket.AF_INET, socket.AF_INET6):
                        self_c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass

        return _NoDelayTTSConnection(parsed.hostname, parsed.port, timeout=timeout)

    def _fetch_one(self, item):
        import http.client
        import io
        import urllib.parse
        import wave
        vs = voice_settings(self.cfg)
        if not vs["url"]:
            item.error = Problem("No voice URL configured under [voice]")
            item.done.set()
            return
        parsed = urllib.parse.urlsplit(vs["url"])
        target = (parsed.scheme, parsed.hostname, parsed.port)
        stale_conn = None
        with self._conn_lock:
            if self._keepalive_conn is not None and self._keepalive_target == target:
                conn, reused = self._keepalive_conn, True
                self._keepalive_conn = None
                self._keepalive_target = None
            else:
                stale_conn, self._keepalive_conn = self._keepalive_conn, None
                self._keepalive_target = None
                conn, reused = self._make_tts_conn(parsed, vs["timeout_s"]), False
            self._active_conn = conn
        if stale_conn is not None:
            try:
                stale_conn.close()
            except Exception:
                pass
        keep_conn = False
        try:
            body = item.text.strip().encode("utf-8")
            headers = {**voice_headers(self.cfg, preempt=(item.index == 0)),
                       "Content-Length": str(len(body)), "Connection": "keep-alive"}
            path_q = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
            try:
                conn.request("POST", path_q, body=body, headers=headers)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException):
                if not reused or self._aborted.is_set():
                    raise
                try:
                    conn.close()
                except Exception:
                    pass
                conn = self._make_tts_conn(parsed, vs["timeout_s"])
                with self._conn_lock:
                    self._active_conn = conn
                conn.request("POST", path_q, body=body, headers=headers)
                resp = conn.getresponse()
            if resp.status != 200:
                detail = resp.read(200).decode("utf-8", errors="replace").strip()
                item.error = Problem(f"Voice server HTTP {resp.status}: {detail}" if detail else f"Voice server HTTP {resp.status}")
                return
            if "audio/pcm" in (resp.getheader("Content-Type") or "").lower():
                rate, channels, width = _parse_pcm_params(resp)
                if width != 2:
                    item.error = Problem("Voice stream must be 16-bit PCM")
                    return
                item.rate, item.channels = rate, channels
                fb, carry = channels * 2, b""
                while not self._aborted.is_set():
                    chunk = resp.read1(16384)
                    if not chunk:
                        break
                    chunk = carry + chunk
                    rem = len(chunk) % fb
                    carry, chunk = (chunk[-rem:], chunk[:-rem]) if rem else (b"", chunk)
                    if chunk:
                        item.append(chunk)
                if item.length() == 0 and not self._aborted.is_set():
                    item.error = Problem("Voice server returned empty audio")
                elif not self._aborted.is_set() and not resp.will_close and resp.isclosed():
                    keep_conn = True
            else:
                data = resp.read()
                if not data:
                    item.error = Problem("Voice server returned empty audio")
                    return
                with wave.open(io.BytesIO(data), "rb") as w:
                    if w.getsampwidth() != 2:
                        item.error = Problem("Voice server must return 16-bit WAV")
                        return
                    item.rate, item.channels = w.getframerate(), w.getnchannels()
                    pcm = w.readframes(w.getnframes())
                if pcm:
                    item.append(pcm)
                    if not self._aborted.is_set() and not resp.will_close and resp.isclosed():
                        keep_conn = True
                else:
                    item.error = Problem("Voice server returned empty audio")
        except Exception as e:
            if not self._aborted.is_set():
                item.error = Problem(f"Voice server failed: {e}")
        finally:
            to_close = None
            with self._conn_lock:
                self._active_conn = None
                if keep_conn and not self._aborted.is_set() and getattr(conn, "sock", None) is not None:
                    self._keepalive_conn = conn
                    self._keepalive_target = target
                else:
                    to_close = conn
            if to_close is not None:
                try:
                    to_close.close()
                except Exception:
                    pass
            item.done.set()

    def _fetch_loop(self):
        try:
            while (item := self._fetch_q.get()) is not None:
                if self._aborted.is_set():
                    item.done.set()
                else:
                    self._fetch_one(item)
        finally:
            self._close_active_conn()

    def _play_loop(self):
        import queue
        import subprocess
        import threading
        player_bin = _find_audio_player()
        if not player_bin and not self.dry:
            self._first_error = Problem("Neither pw-play nor paplay is installed")
            self._aborted.set()
            self._close_active_conn()
            return

        spark, proc, proc_fmt, barge_monitor = Spark(), None, None, None
        barge_lock = threading.Lock()
        barge_cancel = threading.Event()
        barge_thread = None
        barge_started = False
        started_ui = barged = held_audio = False
        last_disp = ""
        cps = 15.0 * max(1.0, voice_settings(self.cfg)["speed"])
        theirs = lambda: (
            read_ms("down_at") >= self._began
            or read_ms("dictate_down_at") >= self._began
        )

        def start_barge_in_async():
            nonlocal barge_thread
            if barge_cancel.is_set() or self._aborted.is_set():
                return

            def _barge_worker():
                nonlocal barge_monitor
                if barge_cancel.is_set() or self._aborted.is_set():
                    return
                try:
                    mon = start_playback_barge_in(self.cfg)
                except Exception:
                    return
                if mon is None:
                    return
                stop_now = False
                with barge_lock:
                    if barge_cancel.is_set() or self._aborted.is_set():
                        stop_now = True
                    else:
                        barge_monitor = mon
                if stop_now:
                    try:
                        mon.stop(force=True)
                    except Exception:
                        pass

            barge_thread = threading.Thread(target=_barge_worker, name="fogg-barge-init", daemon=True)
            barge_thread.start()

        def kill_player():
            nonlocal proc, proc_fmt
            if proc is not None:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except OSError:
                    pass
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=0.5)
                        except subprocess.TimeoutExpired:
                            pass
            proc = proc_fmt = None

        def ensure_player(rate, channels):
            nonlocal proc, proc_fmt
            if self.dry or (proc is not None and proc_fmt == (rate, channels) and proc.poll() is None):
                return proc
            kill_player()
            proc = subprocess.Popen(_player_argv(player_bin, raw=True, rate=rate, channels=channels,
                                                 volume=voice_settings(self.cfg)["volume"]),
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc_fmt = (rate, channels)
            return proc

        try:
            first_item = self._play_q.get()
            if first_item is not None and not self._aborted.is_set():
                streamed_disp = ""
                while not first_item.first_byte.is_set() and not first_item.done.is_set():
                    if self._aborted.is_set() or theirs() or (not self.dry and read_hush(self._began) == "stop"):
                        barged = True
                        self._barged.set()
                        break
                    # Surface reply text immediately as "streaming" (never "speaking"
                    # and never writing RUN/speaking until byte 1 succeeds) and
                    # pre-spawn pw-play (24kHz mono s16) in parallel with TTS synthesis.
                    if self.show_overlay:
                        disp_now = self._display()
                        if disp_now and disp_now != streamed_disp:
                            smsg = {"state": "streaming", "text": disp_now, "style": style_of(self.cfg)}
                            if self.heard:
                                smsg["heard"] = self.heard
                            if self.bug_id:
                                smsg["bug_id"] = self.bug_id
                            if spark.send(smsg):
                                streamed_disp = disp_now
                                with self._lock:
                                    self._shown_text = disp_now
                    if not self.dry and proc is None:
                        ensure_player(first_item.rate, first_item.channels)
                    first_item.first_byte.wait(timeout=FRAME_S)
                if barged:
                    self._aborted.set()
                    self._close_active_conn()
                    kill_player()
                elif first_item.error is not None or first_item.length() == 0:
                    self._first_error = first_item.error or Problem("Voice server returned empty audio")
                    self._aborted.set()
                    self._close_active_conn()
                    kill_player()
                else:
                    started_ui = True
                    self._facts["voice_ms"] = int((time.monotonic() - self._t0) * 1000)
                    last_disp = disp = self._display()
                    msg = {"state": "speaking", "text": disp, "kind": "answer", "style": style_of(self.cfg), "said": 0, "hold": max(30000, self.end_hold_ms)}
                    if self.extra_overlay:
                        msg.update(self.extra_overlay)
                    if self.heard:
                        msg["heard"] = self.heard
                    if self.bug_id:
                        msg["bug_id"] = self.bug_id
                    if self.show_overlay:
                        if not spark.send(msg) and overlay_start():
                            spark.send(msg)
                        with self._lock:
                            self._shown_text = disp
                    if not self.dry:
                        if self.hold_audio:
                            audio_hold(self.cfg, "fogg-speak", pid=os.getpid())
                            held_audio = True
                        remove("hush")
                        write("speaking", f"{os.getpid()} {self.kind}\n{disp}")

                    rate, channels = first_item.rate, first_item.channels
                    frame_bytes = channels * 2
                    bytes_per_s = rate * frame_bytes
                    step = int(rate * FRAME_S) * frame_bytes
                    ensure_player(rate, channels)

                    segments = [{"item": first_item, "start_s": 0.0, "written": 0, "end_s": None}]
                    write_idx = play_idx = 0
                    stream_written_s = stream_played_s = 0.0
                    stream_base = time.monotonic() + (0.025 if not self.dry else 0.0)
                    queue_done, top, last_keepalive = False, 0.16, time.monotonic()

                    while True:
                        if self._aborted.is_set() or theirs():
                            barged = True
                            self._barged.set()
                            break
                        hush = "" if self.dry else read("hush")
                        if hush == "stop":
                            barged = True
                            self._barged.set()
                            break
                        if hush == "pause":
                            kill_player()
                            if _wait_hush_pause(spark, lambda: self._said, lambda: self._aborted.is_set() or theirs()):
                                barged = True
                                self._barged.set()
                                break
                            remove("hush")
                            active_idx = min(play_idx, len(segments) - 1)
                            aseg = segments[active_idx]
                            resume_s = phrase_start(aseg["item"].snapshot(), rate, channels,
                                                    max(0.0, stream_played_s - (aseg["start_s"] or 0.0)), top)
                            aseg.update(start_s=0.0, written=int(resume_s * rate) * frame_bytes, end_s=None)
                            for later in segments[active_idx + 1:]:
                                later.update(start_s=None, written=0, end_s=None)
                            write_idx = play_idx = active_idx
                            stream_written_s = stream_played_s = aseg["written"] / bytes_per_s
                            ensure_player(rate, channels)
                            stream_base = time.monotonic() + 0.025 - stream_played_s
                            continue

                        while not queue_done:
                            try:
                                nxt = self._play_q.get_nowait()
                            except queue.Empty:
                                break
                            if nxt is None:
                                queue_done = True
                            else:
                                segments.append({"item": nxt, "start_s": None, "written": 0, "end_s": None})

                        lead_target_s = stream_played_s + 0.12
                        while write_idx < len(segments) and stream_written_s < lead_target_s:
                            wseg = segments[write_idx]
                            witem = wseg["item"]
                            if not witem.first_byte.is_set() and not witem.done.is_set():
                                break
                            if witem.error is not None or (witem.done.is_set() and witem.length() == 0):
                                self._facts["voice_error"] = str(witem.error or Problem("Voice server returned empty audio"))
                                del segments[write_idx:]
                                queue_done = True
                                break
                            if wseg["start_s"] is None:
                                if (witem.rate, witem.channels) != (rate, channels):
                                    if stream_played_s < stream_written_s - 0.005:
                                        break
                                    rate, channels = witem.rate, witem.channels
                                    frame_bytes, bytes_per_s = channels * 2, rate * channels * 2
                                    step = int(rate * FRAME_S) * frame_bytes
                                    ensure_player(rate, channels)
                                wseg["start_s"] = stream_written_s
                            avail = witem.length()
                            want_bytes = int(max(0.0, lead_target_s - stream_written_s) * bytes_per_s) // frame_bytes * frame_bytes
                            if want_bytes < frame_bytes and not (witem.done.is_set() and wseg["written"] >= avail):
                                break
                            take_end = min(avail, wseg["written"] + want_bytes)
                            if take_end > wseg["written"]:
                                chunk = witem.slice(wseg["written"], take_end)
                                if not self.dry and proc is not None and proc.stdin is not None:
                                    try:
                                        proc.stdin.write(chunk)
                                        proc.stdin.flush()
                                    except OSError:
                                        self._facts["voice_error"] = f"{player_bin} stopped"
                                        queue_done = True
                                        break
                                wseg["written"] = take_end
                                stream_written_s += len(chunk) / bytes_per_s
                                if not barge_started and not self.dry and self.allow_barge_in:
                                    barge_started = True
                                    start_barge_in_async()
                            if witem.done.is_set() and wseg["written"] >= avail:
                                wseg["end_s"] = stream_written_s
                                write_idx += 1
                            else:
                                break

                        now_s = max(0.0, time.monotonic() - stream_base)
                        more_pending = (not queue_done) or (write_idx < len(segments))
                        if now_s > stream_written_s and more_pending:
                            stream_played_s = stream_written_s
                            stream_base = time.monotonic() - stream_played_s
                        else:
                            stream_played_s = min(now_s, stream_written_s)

                        while (play_idx < write_idx and segments[play_idx]["end_s"] is not None
                               and stream_played_s >= segments[play_idx]["end_s"] - 0.002):
                            self._said = max(self._said, segments[play_idx]["item"].lit[1])
                            play_idx += 1

                        if queue_done and write_idx >= len(segments) and stream_played_s >= stream_written_s - 0.005:
                            if segments:
                                self._said = max(self._said, segments[-1]["item"].lit[1])
                            break

                        if stream_played_s >= stream_written_s - 0.005 and more_pending:
                            now_t = time.monotonic()
                            if now_t - last_keepalive >= 1.0:
                                spark.send({"state": "level", "level": 0, "said": self._said})
                                last_keepalive = now_t
                            if write_idx < len(segments):
                                segments[write_idx]["item"].first_byte.wait(timeout=FRAME_S)
                            else:
                                try:
                                    nxt = self._play_q.get(timeout=FRAME_S)
                                except queue.Empty:
                                    nxt = False
                                if nxt is None:
                                    queue_done = True
                                elif nxt is not False:
                                    segments.append({"item": nxt, "start_s": None, "written": 0, "end_s": None})
                            stream_base = time.monotonic() - stream_played_s
                            continue

                        pseg = segments[min(play_idx, len(segments) - 1)]
                        pitem = pseg["item"]
                        local_s = max(0.0, stream_played_s - (pseg["start_s"] or 0.0))
                        pos = int(local_s * rate) * frame_bytes
                        window = pitem.slice(pos, pos + step)
                        rms = frame_levels(window, 0)[0] if len(window) >= frame_bytes else 0.0
                        top = max(top, rms)
                        lit_start, lit_end = pitem.lit
                        avail_p = pitem.length()
                        est_dur = (avail_p / bytes_per_s) if pitem.done.is_set() else max(avail_p / bytes_per_s, len(pitem.text.strip()) / cps, 0.25)
                        frac = min(1.0 if pitem.done.is_set() else 0.95, local_s / max(est_dur, 0.05))
                        self._said = max(self._said, lit_start + int((lit_end - lit_start) * frac))

                        disp = self._display()
                        norm_lvl = round(min(1.0, (rms / max(top, 0.01)) ** 0.75), 3)
                        if self.on_level is not None:
                            try:
                                self.on_level(norm_lvl)
                            except Exception:
                                pass
                        if self.on_progress is not None:
                            try:
                                self.on_progress(self._said, disp)
                            except Exception:
                                pass
                        if self._aborted.is_set() or theirs() or (not self.dry and read("hush") == "stop"):
                            barged = True
                            self._barged.set()
                            break
                        lvl_msg = {"state": "level", "level": norm_lvl, "said": self._said}
                        if disp != last_disp:
                            lvl_msg["text"] = last_disp = disp
                            if not self.dry:
                                write("speaking", f"{os.getpid()} {self.kind}\n{disp}")
                        if self.show_overlay:
                            spark.send(lvl_msg)
                            if "text" in lvl_msg:
                                with self._lock:
                                    self._shown_text = disp
                        last_keepalive = time.monotonic()
                        time.sleep(FRAME_S)

                    if barged:
                        self._barged.set()
                        self._aborted.set()
                        self._close_active_conn()

            if barged:
                self._barged.set()
                kill_player()
                self._facts.update(barged_in=True, said=_cut_to_word(self._display(), self._said))
            elif started_ui:
                if proc is not None:
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                    proc = proc_fmt = None
                disp = self._display()
                if "voice_error" in self._facts:
                    if self.show_overlay:
                        overlay("done", text=disp, kind="answer", heard=self.heard,
                                hold=reading_ms(self.cfg, disp[self._said:]), bug_id=self.bug_id)
                else:
                    self._said = len(disp)
                    if self.on_progress is not None:
                        try:
                            self.on_progress(self._said, disp)
                        except Exception:
                            pass
                    end_msg = {"state": "speaking", "text": disp, "kind": "answer", "style": style_of(self.cfg), "said": self._said, "hold": self.end_hold_ms}
                    if self.extra_overlay:
                        for k, v in self.extra_overlay.items():
                            if k != "progress":
                                end_msg[k] = v
                    if self.heard:
                        end_msg["heard"] = self.heard
                    if self.bug_id:
                        end_msg["bug_id"] = self.bug_id
                    if self.show_overlay:
                        spark.send(end_msg)
        finally:
            kill_player()
            barge_cancel.set()
            if barge_thread is not None and barge_thread.is_alive():
                barge_thread.join(timeout=1.0)
            with barge_lock:
                mon, barge_monitor = barge_monitor, None
            if mon is not None:
                mon.stop(force=bool(theirs() or read("recording")))
            if self.on_level is not None:
                try:
                    self.on_level(0.0)
                except Exception:
                    pass
            if held_audio:
                audio_release(self.cfg, "fogg-speak")
            if started_ui and not barged and self.show_overlay:
                spark.send({"state": "level", "level": 0, "said": self._said})
            spark.close()
            if _speaking_info()[0] == str(os.getpid()):
                remove("speaking")
                remove("hush")


def _voice_unit_path():
    return _unit_path(VOICE_UNIT)


def voice_runtime_installed(cfg):
    vs = voice_settings(cfg)
    server_script = os.path.join(HERE, "voice", "server.py")
    return os.path.isfile(server_script) and os.path.isfile(vs["python"])


def _find_uv_bin():
    import shutil
    found = shutil.which("uv")
    if found:
        return found
    for cand in (
        "~/.local/share/mise/shims/uv",
        "~/.local/bin/uv",
        "~/.cargo/bin/uv",
        "/usr/bin/uv",
    ):
        p = os.path.expanduser(cand)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _has_nvidia_gpu():
    """Return True when an active (non-D3cold-suspended) NVIDIA GPU is present."""
    info = detect_gpu_info()
    return bool(info.get("nvidia_active") and not info.get("nvidia_suspended"))


import contextvars as _voice_contextvars

_VOICE_STEP_META = _voice_contextvars.ContextVar("_VOICE_STEP_META", default=None)


def _voice_install_progress_path():
    return os.path.join(RUN, "voice_install_progress.json")


def _write_voice_install_progress(active, percent, stage="", label="", detail="", error="", *, pid=None):
    """Persist structured Kokoro voice install progress atomically for UI & overlay readers."""
    try:
        pct = max(0, min(100, int(round(float(percent)))))
    except (TypeError, ValueError):
        pct = 0
    now = int(time.time())
    prev = _read_json(_voice_install_progress_path(), default={})
    started = int(prev.get("started_at") or now) if (isinstance(prev, dict) and prev.get("active")) else now
    payload = {
        "active": bool(active),
        "percent": pct,
        "stage": str(stage or "").strip(),
        "label": str(label or "").strip(),
        "detail": str(detail or "").strip(),
        "error": str(error or "").strip(),
        "pid": os.getpid() if pid is None else int(pid),
        "started_at": started,
        "updated_at": now,
    }
    try:
        _write_json_atomic(_voice_install_progress_path(), payload)
    except OSError:
        pass
    return payload


def read_voice_install_progress():
    """Return normalized live Kokoro install progress dict (safe even when no install ran)."""
    installing = bool(is_voice_installing())
    raw = _read_json(_voice_install_progress_path(), default={})
    data = raw if isinstance(raw, dict) else {}
    if installing and data.get("active") is False and str(data.get("stage") or "").strip() in ("ready", "error"):
        dpid = int(data.get("pid") or 0)
        updated_at = int(data.get("updated_at") or 0)
        if dpid > 0 and os.path.exists(f"/proc/{dpid}") and abs(int(time.time()) - updated_at) <= 30:
            installing = False
    if installing:
        pct = int(data.get("percent") or 4)
        pct = max(2, min(99, pct))
        stage = str(data.get("stage") or "installing").strip() or "installing"
        label = str(data.get("label") or "Installing local Kokoro voice…").strip() or "Installing local Kokoro voice…"
        detail = str(data.get("detail") or "").strip()
        return {
            "active": True,
            "percent": pct,
            "stage": stage,
            "label": label,
            "detail": detail,
            "error": "",
        }
    if data.get("active"):
        # Stale active marker from an exited process.
        _write_voice_install_progress(False, 0, stage="", label="", detail="", error=str(data.get("error") or ""))
        return {"active": False, "percent": 0, "stage": "", "label": "", "detail": "", "error": str(data.get("error") or "")}
    stage = str(data.get("stage") or "").strip()
    pct = max(0, min(100, int(data.get("percent") or 0))) if stage == "ready" else 0
    return {
        "active": False,
        "percent": pct,
        "stage": stage,
        "label": str(data.get("label") or "").strip(),
        "detail": str(data.get("detail") or "").strip(),
        "error": str(data.get("error") or "").strip(),
    }


_ANSI_ESCAPE_RE = None


def _parse_install_progress_line(line):
    """Extract (fraction 0..1 or None, compact detail) from uv/pip/venv output lines."""
    import re
    global _ANSI_ESCAPE_RE
    if _ANSI_ESCAPE_RE is None:
        _ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
    clean = _ANSI_ESCAPE_RE.sub("", str(line or "")).replace("\r", " ")
    clean = " ".join(clean.split()).strip()
    if not clean:
        return None, ""

    unit_scale = {
        "b": 1.0, "kb": 1e3, "kib": 1024.0,
        "mb": 1e6, "mib": 1024.0 ** 2,
        "gb": 1e9, "gib": 1024.0 ** 3,
    }
    m_bytes = re.search(
        r"(\d+(?:\.\d+)?)\s*(GiB|MiB|KiB|GB|MB|KB|B)\s*/\s*(\d+(?:\.\d+)?)\s*(GiB|MiB|KiB|GB|MB|KB|B)",
        clean,
        re.IGNORECASE,
    )
    if m_bytes:
        done_v, done_u, tot_v, tot_u = m_bytes.groups()
        try:
            done_b = float(done_v) * unit_scale[done_u.lower()]
            tot_b = float(tot_v) * unit_scale[tot_u.lower()]
            if tot_b > 0:
                frac = max(0.0, min(1.0, done_b / tot_b))
                m_pkg = re.match(r"^(?:Downloading\s+)?([A-Za-z0-9._-]+)", clean)
                pkg = m_pkg.group(1) if (m_pkg and not m_pkg.group(1)[0].isdigit()) else ""
                size_txt = f"{done_v} {done_u} / {tot_v} {tot_u}"
                return frac, f"{pkg} ({size_txt})" if pkg else size_txt
        except (ValueError, KeyError):
            pass

    m_pct = re.search(r"\b(\d{1,3})%", clean)
    if m_pct:
        pct_val = max(0, min(100, int(m_pct.group(1))))
        m_pkg = re.search(r"(?:Downloading|Installing|Building|Unpacking)\s+([A-Za-z0-9._-]+)", clean, re.IGNORECASE)
        detail = f"{m_pkg.group(0)}" if m_pkg else clean[:64]
        return pct_val / 100.0, detail

    m_cnt = re.search(r"\b(Downloading|Prepared|Installed|Downloading packages|Building)\s+(\d+)\s*/\s*(\d+)\b", clean, re.IGNORECASE)
    if m_cnt:
        verb, cur_n, tot_n = m_cnt.group(1), int(m_cnt.group(2)), int(m_cnt.group(3))
        if tot_n > 0:
            return max(0.0, min(1.0, cur_n / tot_n)), f"{verb} {cur_n}/{tot_n}"

    low = clean.lower()
    if low.startswith("resolved ") and "package" in low:
        return 0.16, clean[:64]
    if low.startswith("prepared ") and "package" in low:
        return 0.82, clean[:64]
    if low.startswith("installed ") and "package" in low:
        return 0.96, clean[:64]
    if low.startswith("downloading ") or low.startswith("collecting "):
        return None, clean[:64]
    if low.startswith("installing collected packages"):
        return 0.86, "Installing packages…"
    if low.startswith("using cpython") or low.startswith("creating virtual environment"):
        return 0.45, clean[:64]
    return None, ""


def _run_install_step(argv, err_prefix):
    import math
    import select
    import subprocess
    meta = _VOICE_STEP_META.get()
    if not isinstance(meta, dict):
        r = subprocess.run(argv, capture_output=True, text=True)
        if r.returncode != 0:
            lines = [ln.strip() for ln in (r.stderr or r.stdout or "").splitlines() if ln.strip()]
            detail = lines[-1][:180] if lines else f"exit {r.returncode}"
            raise Problem(f"{err_prefix}: {detail}")
        return

    pct_start = float(meta.get("pct_start", 0))
    pct_end = float(meta.get("pct_end", 100))
    span = max(1.0, pct_end - pct_start)
    stage = str(meta.get("stage") or "installing")
    label = str(meta.get("label") or "Installing…")
    expected_s = max(3.0, float(meta.get("expected_s", 25.0)))

    best_pct = pct_start
    last_detail = ""
    last_write = 0.0
    t0 = time.monotonic()

    def _emit(pct_val, detail_txt="", force=False):
        nonlocal best_pct, last_detail, last_write
        pct_clamped = max(best_pct, min(pct_end, float(pct_val)))
        det = detail_txt or last_detail
        now_t = time.monotonic()
        if force or int(pct_clamped) > int(best_pct) or det != last_detail or (now_t - last_write) >= 1.5:
            best_pct = pct_clamped
            last_detail = det
            last_write = now_t
            _write_voice_install_progress(True, pct_clamped, stage=stage, label=label, detail=det)

    _emit(pct_start, "", force=True)

    env = {**os.environ, "NO_COLOR": "1", "CLICOLOR": "0", "COLUMNS": "100", "UV_NO_PROGRESS": "0"}
    master_fd = slave_fd = None
    try:
        import pty
        master_fd, slave_fd = pty.openpty()
    except Exception:
        master_fd = slave_fd = None

    tail_lines = []
    buf = ""

    def _consume_text(chunk_str):
        nonlocal buf
        buf += chunk_str.replace("\r", "\n")
        parts = buf.split("\n")
        buf = parts.pop()
        for raw_ln in parts:
            s = raw_ln.strip()
            if not s:
                continue
            tail_lines.append(s)
            if len(tail_lines) > 30:
                del tail_lines[:-30]
            frac, det = _parse_install_progress_line(s)
            if frac is not None:
                _emit(pct_start + span * frac, det)
            elif det:
                _emit(best_pct, det)

    if master_fd is not None and slave_fd is not None:
        try:
            proc = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=slave_fd, stderr=slave_fd, env=env,
            )
        finally:
            try:
                os.close(slave_fd)
            except OSError:
                pass
        try:
            while True:
                ready, _, _ = select.select([master_fd], [], [], 0.35)
                if ready:
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        if proc.poll() is not None:
                            break
                    else:
                        _consume_text(chunk.decode("utf-8", errors="replace"))
                else:
                    if proc.poll() is not None:
                        break
                    elapsed = time.monotonic() - t0
                    creep = pct_start + span * 0.85 * (1.0 - math.exp(-elapsed / expected_s))
                    _emit(creep, last_detail)
            proc.wait()
        finally:
            try:
                os.close(master_fd)
            except OSError:
                pass
        if buf.strip():
            _consume_text("\n")
        rc = proc.returncode
    else:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, env=env,
        )
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        while True:
            ready, _, _ = select.select([fd], [], [], 0.35)
            if ready:
                chunk = os.read(fd, 4096)
                if not chunk:
                    if proc.poll() is not None:
                        break
                else:
                    _consume_text(chunk.decode("utf-8", errors="replace"))
            else:
                if proc.poll() is not None:
                    break
                elapsed = time.monotonic() - t0
                creep = pct_start + span * 0.85 * (1.0 - math.exp(-elapsed / expected_s))
                _emit(creep, last_detail)
        proc.wait()
        if buf.strip():
            _consume_text("\n")
        rc = proc.returncode

    if rc != 0:
        detail = tail_lines[-1][:180] if tail_lines else f"exit {rc}"
        raise Problem(f"{err_prefix}: {detail}")
    _emit(pct_end, last_detail, force=True)


def install_voice(cfg, *, start=True, backend=None):
    """Create the local Kokoro-82M Python venv and start fogg-voice.

    By default (`auto` / `onnx`), provisions the ultra-light `kokoro-onnx` CPU
    runtime (~2s install, 0 MiB VRAM, <0.7s cold load). Pass `backend="pytorch"`
    (or set `voice.backend = "pytorch"`) to install the PyTorch Kokoro runtime.
    """
    import shutil
    vs = voice_settings(cfg)
    req_backend = _parse_voice_backend(backend if backend is not None else vs.get("backend", "auto"))
    py_path = os.path.abspath(vs["python"])
    venv_dir = os.path.dirname(os.path.dirname(py_path)) if os.path.basename(os.path.dirname(py_path)) == "bin" else os.path.join(DATA_DIR, "voice-venv")
    uv_bin = _find_uv_bin()
    has_cuda = _has_nvidia_gpu()

    def _run_stage(argv, err_prefix, *, stage, label, pct_start, pct_end, expected_s):
        _write_voice_install_progress(True, pct_start, stage=stage, label=label)
        tok = _VOICE_STEP_META.set({
            "stage": stage,
            "label": label,
            "pct_start": pct_start,
            "pct_end": pct_end,
            "expected_s": expected_s,
        })
        try:
            _run_install_step(argv, err_prefix)
        finally:
            _VOICE_STEP_META.reset(tok)

    _write_voice_install_progress(True, 3, stage="starting", label="Preparing Kokoro voice runtime…")
    try:
        env_voice_py = str(os.environ.get("FOGG_VOICE_PYTHON") or "").strip()
        preprovisioned = bool(
            env_voice_py
            and os.path.abspath(os.path.expanduser(env_voice_py)) == py_path
            and os.path.isfile(py_path)
            and os.access(py_path, os.X_OK)
        )
        if not preprovisioned:
            os.makedirs(os.path.dirname(venv_dir), exist_ok=True)
            if not os.path.isfile(py_path):
                if uv_bin:
                    print("Creating Python 3.12 voice runtime…", flush=True)
                    try:
                        _run_stage(
                            [uv_bin, "venv", "--python", "3.12", venv_dir],
                            "Could not create voice venv",
                            stage="venv", label="Creating Python 3.12 runtime…",
                            pct_start=4, pct_end=15, expected_s=10.0,
                        )
                    except Problem as uv_exc:
                        py_exe, seen_ver = _find_compatible_python()
                        if py_exe:
                            print(f"uv could not fetch Python 3.12; falling back to {os.path.basename(py_exe)}…", flush=True)
                            _run_stage(
                                [py_exe, "-m", "venv", venv_dir],
                                "Could not create voice venv",
                                stage="venv", label=f"Creating {os.path.basename(py_exe)} runtime…",
                                pct_start=4, pct_end=15, expected_s=10.0,
                            )
                        elif seen_ver and seen_ver >= (3, 14):
                            raise Problem(_python_compat_error("Kokoro voice", seen_ver, uv_failed=True)) from uv_exc
                        else:
                            raise
                else:
                    py_exe, seen_ver = _find_compatible_python()
                    if not py_exe:
                        if seen_ver and seen_ver >= (3, 14):
                            raise Problem(_python_compat_error("Kokoro voice", seen_ver, uv_failed=False))
                        py_exe = next((shutil.which(c) for c in ("python3.12", "python3.11", "python3.13", "python3") if shutil.which(c)), sys.executable)
                    print(f"Creating voice runtime with {os.path.basename(py_exe)}…", flush=True)
                    _run_stage(
                        [py_exe, "-m", "venv", venv_dir],
                        "Could not create voice venv",
                        stage="venv", label=f"Creating {os.path.basename(py_exe)} runtime…",
                        pct_start=4, pct_end=15, expected_s=10.0,
                    )

            py_path = os.path.join(venv_dir, "bin", "python")
            if not os.path.isfile(py_path):
                raise Problem(f"Voice runtime python missing after venv creation: {py_path}")

            def _pip_install(args, label, *, stage, pct_start, pct_end, expected_s):
                print(f"Installing {label}…", flush=True)
                if uv_bin:
                    cmd = [uv_bin, "pip", "install", "--python", py_path, *args]
                else:
                    cmd = [py_path, "-m", "pip", "install", *args]
                _run_stage(
                    cmd, f"Could not install {label}",
                    stage=stage, label=f"Installing {label}…",
                    pct_start=pct_start, pct_end=pct_end, expected_s=expected_s,
                )

            if req_backend == "pytorch":
                if has_cuda:
                    _pip_install(["torch"], "PyTorch (CUDA)", stage="torch", pct_start=15, pct_end=56, expected_s=45.0)
                else:
                    _pip_install(
                        ["--index-url", "https://download.pytorch.org/whl/cpu", "torch"],
                        "PyTorch (CPU)",
                        stage="torch", pct_start=15, pct_end=56, expected_s=22.0,
                    )
                _pip_install(
                    [
                        "kokoro>=0.9.4",
                        "espeakng-loader",
                        "phonemizer-fork",
                        "numpy",
                        "https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl",
                    ],
                    "Kokoro-82M TTS",
                    stage="kokoro", pct_start=56, pct_end=84, expected_s=22.0,
                )
            else:
                _pip_install(
                    ["kokoro-onnx", "espeakng-loader", "numpy"],
                    "Kokoro ONNX TTS (CPU)",
                    stage="kokoro-onnx", pct_start=15, pct_end=84, expected_s=12.0,
                )

        if start:
            _write_voice_install_progress(True, 85, stage="start", label="Starting Kokoro voice server…")
            rc = cmd_voice(cfg, ["start"])
            set_voice_persisted(True, cfg)
            _write_voice_install_progress(False, 100, stage="ready", label="Local Kokoro voice ready")
            return rc
        set_voice_persisted(True, cfg)
        _write_voice_install_progress(False, 100, stage="ready", label="Local Kokoro voice installed")
        return 0
    except Exception as e:
        _write_voice_install_progress(False, 0, stage="error", label="Kokoro voice install failed", error=str(e))
        raise


def _voice_server_argv(cfg):
    import shlex
    vs = voice_settings(cfg)
    server_script = os.path.join(HERE, "voice", "server.py")
    if not os.path.exists(server_script):
        raise Problem(f"Voice server script not found: {server_script}")
    if not os.path.exists(vs["python"]):
        raise Problem(f"Voice runtime not installed ({vs['python']}) — run: fogg voice install")
    argv = [
        vs["python"], server_script,
        "--host", vs["host"], "--port", str(vs["port"]),
        "--backend", vs["backend"],
        "--model", vs["model"], "--speaker", vs["speaker"],
        "--speed", f"{vs['speed']:.3g}", "--max-pause-ms", f"{vs['max_pause_ms']:.3g}",
        "--trim-silence" if vs["trim_silence"] else "--no-trim-silence",
        "--device", vs["device"],
        "--config", user_config_path(create=False),
        "--log-file", os.path.join(STATE_DIR, "models.log"),
    ]
    if vs.get("onnx_dir"):
        argv.extend(["--onnx-dir", vs["onnx_dir"]])
    return argv, shlex.join(argv)


def _sync_voice_setting(on, cfg=None):
    """Update voice mute state, persist voice.enabled to config.toml, and stop speech when muting."""
    return set_voice_persisted(on, cfg)


def cmd_mute(cfg, argv):
    """fogg mute [on | off | toggle | status] — mute or unmute fogg's spoken voice."""
    what = (argv[0] if argv else "on").strip().lower()
    if what in ("on", "mute", "1", "true", "yes"):
        _sync_voice_setting(False, cfg)
        _overlay_voice_status(cfg, False)
        print("Voice: muted")
        return 0
    if what in ("off", "unmute", "0", "false", "no"):
        _sync_voice_setting(True, cfg)
        _overlay_voice_status(cfg, True)
        print("Voice: on")
        return 0
    if what == "toggle":
        new_on = not voice_enabled(cfg)
        _sync_voice_setting(new_on, cfg)
        _overlay_voice_status(cfg, new_on)
        print("Voice: on" if new_on else "Voice: muted")
        return 0
    if what == "status":
        print("Voice: on" if voice_enabled(cfg) else "Voice: muted")
        return 0
    print("Usage: fogg mute [on|off|toggle|status]", file=sys.stderr)
    return 1


def cmd_voice(cfg, argv):
    """fogg voice on | off | mute | unmute | toggle | install | start | stop | restart | status | test [-n] [TEXT...]"""
    show_osd = "--osd" in argv
    args = [a for a in argv if a != "--osd"]
    what = args[0] if args else "status"
    if what in ("on", "off"):
        want = what == "on"
        _sync_voice_setting(want, cfg)
        if show_osd:
            _overlay_voice_status(cfg, want)
        print(f"Voice: {what}")
    elif what in ("mute", "unmute", "toggle"):
        return cmd_mute(cfg, ["on" if what == "mute" else ("off" if what == "unmute" else "toggle")])
    elif what == "install":
        bk = None
        for idx, tok in enumerate(args[1:], start=1):
            if tok.startswith("--backend="):
                bk = tok.split("=", 1)[1].strip()
            elif tok == "--backend" and idx + 1 < len(args):
                bk = args[idx + 1].strip()
        return install_voice(cfg, start="--no-start" not in args, backend=bk)
    elif what in ("start", "restart"):
        vs = voice_settings(cfg)
        _, exec_cmd = _voice_server_argv(cfg)
        _install_and_start_unit(
            VOICE_UNIT, _voice_unit_path(), "Fogg voice: local streaming TTS server (Kokoro-82M)",
            exec_cmd, restart_sec=3, restart=(what == "restart"), err_label="voice server",
        )
        print("Starting Kokoro voice server…", flush=True)
        started_t = time.monotonic()
        deadline = started_t + 120
        track_prog = bool((_read_json(_voice_install_progress_path(), default={}) or {}).get("active"))
        while time.monotonic() < deadline:
            info = voice_health(cfg, timeout=1.0)
            if info and info.get("ready"):
                if track_prog:
                    _write_voice_install_progress(False, 100, stage="ready", label="Local Kokoro voice ready")
                bk = info.get("backend") or vs["backend"]
                print(f"Voice server ready: {bk} · {info.get('model')} (speaker: {info.get('speaker')}, {info.get('sample_rate')} Hz)")
                return 0
            if info and info.get("status") == "error":
                raise Problem(f"Voice server failed to start: {info.get('error')}")
            if track_prog:
                elapsed_s = time.monotonic() - started_t
                if info and info.get("status") == "warming":
                    _write_voice_install_progress(True, 96, stage="warming", label="Warming up Kokoro voice…")
                elif info and info.get("status") == "loading":
                    pct = min(95, 89 + int(elapsed_s / 3.0))
                    _write_voice_install_progress(True, pct, stage="loading", label="Downloading & loading Kokoro model…")
                else:
                    pct = min(89, 85 + int(elapsed_s / 2.0))
                    _write_voice_install_progress(True, pct, stage="start", label="Starting Kokoro voice server…")
            if info is None:
                st = _svc_state(VOICE_UNIT)
                if st == "failed" or (st == "inactive" and (time.monotonic() - started_t) > 2.0):
                    err = _unit_last_error(VOICE_UNIT)
                    raise Problem(f"Voice server failed: {err}" if err else f"Voice server failed (check: journalctl --user -u {VOICE_UNIT})")
            time.sleep(0.5)
        raise Problem(f"Voice server did not become ready in time (check: journalctl --user -u {VOICE_UNIT})")
    elif what == "stop":
        _systemctl("disable", "--now", VOICE_UNIT)
        print("Voice server stopped.")
    elif what == "unload":
        res = unload_voice_models_now(cfg, stt=False, tts=True).get("tts")
        if res and res.get("unloaded"):
            print("Unloaded Kokoro voice from GPU (standby).")
        elif res and res.get("busy"):
            print("Kokoro voice is busy; will unload after idle timeout.")
        else:
            print("Kokoro voice is already unloaded or not running.")
    elif what == "idle":
        rest = args[1:]
        if not rest:
            r = gpu_idle_timeout_run(cfg, op="status")
        elif rest[0].lower() in ("status", "get", "show", "check", "never", "off", "disable", "unload", "now"):
            op = "unload" if rest[0].lower() in ("unload", "now") else ("never" if rest[0].lower() in ("never", "off", "disable") else "status")
            r = gpu_idle_timeout_run(cfg, op=op)
        else:
            r = gpu_idle_timeout_run(cfg, op="set", duration=" ".join(rest))
        print(r.get("answer") or r.get("label") or "")
    elif what == "status":
        v = cfg.get("voice", {})
        backend = v.get("url") or (v.get("command")[0] if isinstance(v.get("command"), list) and v.get("command") else v.get("command") or "unconfigured")
        extra = ""
        if v.get("url"):
            info = voice_health(cfg, timeout=1.0)
            if info and info.get("ready"):
                bk = info.get("backend")
                if info.get("status") == "standby" or info.get("loaded") is False:
                    extra = f" · server standby (GPU idle · {(f'{bk}: ' if bk else '')}{info.get('model')})"
                else:
                    extra = f" · server ready ({(f'{bk}: ' if bk else '')}{info.get('model')}, speaker {info.get('speaker')})"
            elif info:
                extra = f" · server {info.get('status', 'starting')}"
            else:
                extra = " · server stopped"
        print(f'Voice: {"on" if voice_enabled(cfg) else "off"} ({backend}){extra}')
    elif what == "test":
        import tempfile
        rest = argv[1:]
        dry = bool(rest) and rest[0] in ("-n", "--dry-run")
        words = " ".join(rest[1:] if dry else rest).strip() or "Hello, this is Fogg."
        if voice_is_streaming(cfg):
            def _run_stream():
                vs = VoiceStream(cfg, dry=dry, allow_barge_in=False)
                for part in (sentences_of(words) or [words]):
                    vs.push(part, words)
                vs.finish(words)
                facts = vs.wait()
                if "voice_ms" in facts:
                    print(f"TTFA: {facts['voice_ms']} ms")
                return 2 if facts.get("barged_in") else 0
            if dry:
                return _run_stream()
            with audio_paused(cfg, "fogg-speak"):
                return _run_stream()
        fd, wav = tempfile.mkstemp(prefix="fogg-voice-", suffix=".wav", dir=RUN)
        os.close(fd)
        try:
            synthesize(cfg, words, wav)
            if dry:
                return speak_wav(cfg, wav, text=words, dry=True)
            with audio_paused(cfg, "fogg-speak"):
                return speak_wav(cfg, wav, text=words, dry=False)
        finally:
            try:
                os.unlink(wav)
            except OSError:
                pass
    else:
        print("Usage: fogg voice on|off|install|start|stop|restart|status|test [-n] [TEXT...]", file=sys.stderr)
        return 1
    return 0


def sentences_of(text):
    """`text` in the pieces it is spoken in: whole sentences, a very short one
    kept with the next. Joined, the pieces give the text back."""
    import re
    parts, held = [], ""
    for piece in re.findall(r".+?(?:[.!?…]+[\"'”’)\]]*\s+|$)", text, flags=re.S):
        held += piece
        if len(held.strip()) >= 12:
            parts.append(held)
            held = ""
    if held.strip():
        parts.append(held)
    elif held and parts:
        parts[-1] += held
    return parts


def speak_answer(cfg, answer, heard=None, bug_id=None):
    """Say an answer of fogg's own aloud, sentence by sentence: the first is
    heard as soon as it is made, and the rest are made while it plays. Returns
    facts for the log: spoken, voice_ms (until there was something to hear),
    and, when the user cut in, barged_in and `said`, the part that was heard.
    Raises Problem when not even the first sentence could be made."""
    parts = sentences_of(answer) or [answer]
    if voice_is_streaming(cfg):
        vs = VoiceStream(cfg, heard=heard, bug_id=bug_id)
        for part in parts:
            vs.push(part, answer)
        vs.finish(answer)
        return vs.wait()
    import queue
    import tempfile
    import threading
    ready, over, tidy = queue.Queue(), threading.Event(), threading.Lock()
    # A sentence still being made when fogg was last cut short may have been
    # left behind: clear away what is old.
    for name in os.listdir(RUN):
        if name.startswith(("fogg-voice-", "fogg-rest-")):
            try:
                if time.time() - os.path.getmtime(path(name)) > 120:
                    os.unlink(path(name))
            except OSError:
                pass

    def make():
        for part in parts:
            fd, wav = tempfile.mkstemp(prefix="fogg-voice-", suffix=".wav", dir=RUN)
            os.close(fd)
            try:
                synthesize(cfg, part.strip(), wav)
            except (Problem, OSError) as e:
                wav, part = "", e
            with tidy:
                if not wav:
                    ready.put(part)
                    return
                if over.is_set():   # nobody is waiting for it any more
                    os.unlink(wav)
                    return
                ready.put(wav)

    overlay("speaking", text=answer, kind="answer", heard=heard, style=style_of(cfg), hold=30000, said=0, bug_id=bug_id or None)
    t0 = time.monotonic()
    threading.Thread(target=make, daemon=True).start()
    facts, at = {"spoken": True}, 0
    barge_monitor = start_playback_barge_in(cfg)
    try:
        for i, part in enumerate(parts):
            wav = ready.get()
            if isinstance(wav, Exception):
                if i == 0:
                    raise Problem(str(wav))
                # The voice gave out part of the way: the rest is on screen.
                facts["voice_error"] = str(wav)
                overlay("done", text=answer, kind="answer", heard=heard,
                        hold=reading_ms(cfg, answer[at:]))
                break
            if i == 0:
                facts["voice_ms"] = int((time.monotonic() - t0) * 1000)
            told = {}
            try:
                code = speak_wav(cfg, wav, text=answer, heard=heard, lit=(at, at + len(part)),
                                 last=i == len(parts) - 1, told=told)
            finally:
                os.unlink(wav)
            if code == 2:
                facts.update(barged_in=True, said=_cut_to_word(answer, told.get("said", at)))
                break
            at += len(part)
    finally:
        if barge_monitor is not None:
            barge_monitor.stop(force=bool(read("recording")))
        with tidy:
            over.set()
            while not ready.empty():
                left = ready.get()
                if isinstance(left, str):
                    os.unlink(left)
    return facts


def phrase_start(pcm, rate, channels, at_s, top):
    """Where to take a recording up again after it was stopped at `at_s`
    seconds for a sound that turned out not to be words: the start of the
    phrase it was in, which is where the last short silence before that point
    ends (the very start, if there is none in the ten seconds before). What
    was said in the half second before the stop was under the sound, so the
    search begins there."""
    step = int(rate * FRAME_S) * channels * 2
    i = int(max(at_s - 0.45, 0) / FRAME_S)
    still, ends, first = 0, 0, max(0, i - int(10 / FRAME_S))
    while i > first:
        i -= 1
        if frame_levels(pcm[i * step:(i + 1) * step], 0)[0] < top * 0.12:
            if not still:
                ends = i + 1
            still += 1
        else:
            if still >= 5:   # 150 ms of quiet: a comma, or a breath
                return max(ends * FRAME_S - 0.06, 0.0)
            still = 0
    return 0.0 if first == 0 else max(at_s - 1.0, 0.0)


def speak_wav(cfg, file, text="", dry=False, heard=None, lit=None, last=True, told=None, kind="answer",
              extra_overlay=None, end_hold_ms=1500, stop=None):
    """Play a 16-bit WAV file, the spark moving with it. Returns 0 (finished) or 2 (barge-in).

    `extra_overlay` rides along on the spark's messages (the orb tour's step and gear),
    `end_hold_ms` is how long the line stays up once played, and `stop`, when it
    returns true, ends the playback like a barge-in."""
    import array
    import signal
    import subprocess
    import tempfile
    import threading
    import wave
    try:
        with wave.open(file, "rb") as w:
            width, rate, channels = w.getsampwidth(), w.getframerate(), w.getnchannels()
            pcm = w.readframes(w.getnframes())
    except (OSError, EOFError, wave.Error) as e:
        raise Problem(f"Cannot read {file}: {e}") from None
    if width != 2:
        raise Problem("fogg speak plays 16-bit WAV files")
    player = _find_audio_player()
    if not player and not dry:
        raise Problem("Neither pw-play nor paplay is installed")

    samples = array.array("h")
    samples.frombytes(pcm)
    top = max(max(samples, default=0), -min(samples, default=0), 1) / 32768 / 3
    step = int(rate * FRAME_S) * channels * 2
    seconds = len(pcm) / (rate * channels * 2)
    began = now_ms()
    lit = lit or (0, len(text))
    told = told if told is not None else {}
    told["said"] = lit[0]
    theirs = lambda: read_ms("down_at") >= began or read_ms("dictate_down_at") >= began
    if theirs():
        return 2

    spark, player_run, rest = Spark(), None, ""
    extra = dict(extra_overlay) if isinstance(extra_overlay, dict) else {}
    msg = {"state": "speaking", "text": text, "kind": "answer", "style": style_of(cfg), "said": lit[0], "hold": 30000,
           **extra}
    if heard:
        msg["heard"] = heard
    if not spark.send(msg) and overlay_start():
        spark.send(msg)

    def play(from_s):
        nonlocal player_run, rest
        if dry:
            return
        source = file
        if from_s > 0:
            if rest:
                os.unlink(rest)
            fd, rest = tempfile.mkstemp(prefix="fogg-rest-", suffix=".wav", dir=RUN)
            with os.fdopen(fd, "wb") as f, wave.open(f, "wb") as out:
                out.setnchannels(channels)
                out.setsampwidth(2)
                out.setframerate(rate)
                out.writeframes(pcm[int(from_s * rate) * channels * 2:])
            source = rest
        player_run = subprocess.Popen(_player_argv(player, source=source, volume=voice_settings(cfg)["volume"]),
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def quiet():
        nonlocal player_run
        if player_run and player_run.poll() is None:
            player_run.terminate()
        player_run = None

    main_t = threading.current_thread() is threading.main_thread()
    prev_term = signal.getsignal(signal.SIGTERM) if main_t else None
    if main_t:
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(143)))
    kind_tag = str(kind or "answer").strip() or "answer"
    barged = False
    try:
        if not dry:
            remove("hush")
            write("speaking", f"{os.getpid()} {kind_tag}\n{text}")
        play(0)
        offset, t0 = 0.0, time.monotonic() + 0.1
        while (at := offset + time.monotonic() - t0) < seconds:
            if theirs() or (stop is not None and stop()):
                barged = True
                return 2
            said = "" if dry else read("hush")
            if said == "stop":
                barged = True
                return 2
            if said == "pause":
                quiet()
                if _wait_hush_pause(spark, lambda: told["said"], theirs):
                    barged = True
                    return 2
                remove("hush")
                offset = phrase_start(pcm, rate, channels, at, top)
                play(offset)
                t0 = time.monotonic() + 0.1
                continue
            if player_run and player_run.poll() not in (None, 0):
                raise Problem(f"{player} could not play {file}")
            i = int(max(at, 0) / FRAME_S) * step
            rms = frame_levels(pcm[i:i + step], 0)[0] if i < len(pcm) else 0
            told["said"] = lit[0] + int((lit[1] - lit[0]) * min(1, max(at, 0) / seconds))
            spark.send({"state": "level", "level": round(min(1, (rms / top) ** 0.75), 3), "said": told["said"]})
            time.sleep(FRAME_S)
        told["said"] = lit[1]
        if player_run:
            try:
                player_run.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if last:
            # Without the progress bar: it may have moved on since, and the overlay keeps what it has.
            end_msg = {"state": "speaking", "text": text, "kind": "answer", "style": style_of(cfg), "said": told["said"],
                       "hold": max(200, int(end_hold_ms or 1500)), **{k: v for k, v in extra.items() if k != "progress"}}
            if heard:
                end_msg["heard"] = heard
            spark.send(end_msg)
        return 0
    finally:
        if main_t:
            signal.signal(signal.SIGTERM, prev_term)
        if not barged:
            spark.send({"state": "level", "level": 0, "said": told["said"]})
        spark.close()
        quiet()
        if rest:
            try:
                os.unlink(rest)
            except OSError:
                pass
        if _speaking_info()[0] == str(os.getpid()):
            remove("speaking")
            remove("hush")


# Short warm harmonic earcons for dictation, wake word, and errors.
# Each entry is a tuple of segments: (freqs_hz_tuple, duration_s, decay_tau_s, harmonic2_gain).
# Empty freqs_hz_tuple produces a clean silent gap.
FOGG_CUE_PW_PROPS = "application.id=fogg application.name=Fogg media.role=Notification"
CUE_CACHE_VERSION = "v2"
DICTATE_CUE_VOLUME_SCALE = 0.65

CUES = {
    "awake": (
        ((660.0,), 0.070, 0.028, 0.20),
        ((880.0,), 0.090, 0.036, 0.20),
    ),
    "done": (
        ((784.0,), 0.080, 0.030, 0.20),
    ),
    "error": (
        ((311.0,), 0.035, 0.016, 0.08),
        ((233.0,), 0.055, 0.024, 0.08),
    ),
    "dictate_start": (
        ((1320.0,), 0.028, 0.008, 0.20),
    ),
    "dictate_latch": (
        ((1175.0,), 0.016, 0.006, 0.20),
        ((1568.0,), 0.026, 0.009, 0.20),
    ),
    "dictate_done": (
        ((988.0, 1480.0), 0.038, 0.012, 0.20),
    ),
    "dictate_clipboard": (
        ((1047.0,), 0.018, 0.006, 0.20),
        ((), 0.012, 0.001, 0.0),
        ((1319.0,), 0.025, 0.009, 0.20),
    ),
}


def _synthesize_cue_pcm(segments, rate=48000):
    """Synthesize warm exponential-decay harmonic earcon PCM (16-bit signed mono)."""
    import array
    import math

    out = array.array("h")
    attack_n = max(1, int(rate * 0.002))
    tail_n = max(1, int(rate * 0.003))
    two_pi = 2.0 * math.pi
    for freqs, seconds, tau, h2 in segments:
        count = max(1, int(round(rate * seconds)))
        if not freqs:
            out.extend([0] * count)
            continue
        inv_tau = 1.0 / max(1e-4, float(tau))
        # Blend layered chord tones with primary fundamental weight, normalized to unity.
        weights = (0.65, 0.35) if len(freqs) == 2 else tuple(1.0 / len(freqs) for _ in freqs)
        norm = 1.0 / (1.0 + max(0.0, float(h2)))
        for i in range(count):
            t = i / rate
            att = 0.5 * (1.0 - math.cos(math.pi * i / attack_n)) if i < attack_n else 1.0
            rem = count - 1 - i
            tail = (rem / tail_n) if rem < tail_n else 1.0
            env = att * tail * math.exp(-t * inv_tau)
            sig = 0.0
            for hz, wt in zip(freqs, weights):
                ph = two_pi * hz * t
                sig += wt * (math.sin(ph) + h2 * math.sin(2.0 * ph))
            sample = int(round(32767.0 * 0.26 * env * sig * norm))
            out.append(max(-32767, min(32767, sample)))
    return out


def cue(cfg, name):
    """Play one of CUES with low latency, unless [sounds] says not to. Never fails."""
    import shutil
    import wave

    c = cfg.get("sounds", {}) if isinstance(cfg, dict) else {}
    if not c.get("enabled", False) or name not in CUES:
        return
    is_dictate = name.startswith("dictate_")
    if is_dictate and not c.get("dictation", False):
        return
    try:
        vol = max(0.0, min(1.0, float(c.get("volume", 0.5))))
        if is_dictate:
            vol *= DICTATE_CUE_VOLUME_SCALE
        if vol <= 0.0:
            return
        file, rate = path(f"cue-{CUE_CACHE_VERSION}-{name}.wav"), 48000
        if not os.path.exists(file):
            out = _synthesize_cue_pcm(CUES[name], rate=rate)
            tmp = f"{file}.{os.getpid()}.part"
            with wave.open(tmp, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(out.tobytes())
            os.replace(tmp, file)
        if shutil.which("pw-play"):
            vol_str = f"{round(vol, 3):g}"
            spawn(["pw-play", "--latency", "15ms", "--volume", vol_str, "-P", FOGG_CUE_PW_PROPS, file])
        elif shutil.which("paplay"):
            pa_vol = int(round(65536 * vol))
            spawn([
                "paplay",
                "--latency-msec=20",
                f"--volume={pa_vol}",
                "--property=application.id=fogg",
                "--property=application.name=Fogg",
                "--property=media.role=notification",
                file,
            ])
    except (OSError, ValueError):
        pass


