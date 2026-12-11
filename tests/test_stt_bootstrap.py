"""Offline unit tests for zero-setup user-space STT auto-provisioning, private auth socket, and verified teardown."""

import io
import json
import os
import stat
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_fogg_module():
    """Load the `fogg` script as a module (cached) in isolated dev sandbox."""
    if "fogg_test_mod" in sys.modules:
        return sys.modules["fogg_test_mod"]
    for k in (
        "FOGG_ENV",
        "FOGG_DEV_PROFILE",
        "FOGG_CONFIG",
        "FOGG_CONFIG_DIR",
        "FOGG_STATE_DIR",
        "FOGG_DATA_DIR",
        "FOGG_RUNTIME_DIR",
    ):
        os.environ.pop(k, None)
    mod = types.ModuleType("fogg_test_mod")
    mod.__file__ = os.path.join(ROOT, "fogg")
    with open(mod.__file__, encoding="utf-8") as fh:
        code = compile(fh.read(), mod.__file__, "exec")
    exec(code, mod.__dict__)
    sys.modules["fogg_test_mod"] = mod
    return mod


def _load_stt_server_module():
    """Load `voice/stt_server.py` with fake numpy + faster_whisper for offline testing."""
    fake_np = types.ModuleType("numpy")

    class _FakeArray(list):
        @property
        def size(self):
            return len(self)

        def astype(self, _dt):
            return _FakeArray(float(x) for x in self)

        def __truediv__(self, other):
            return _FakeArray(x / other for x in self)

    fake_np.ndarray = _FakeArray
    fake_np.int16 = "int16"
    fake_np.float32 = "float32"
    fake_np.zeros = lambda n, dtype=None: _FakeArray([0.0] * n)

    def _frombuffer(buf, dtype=None):
        import array
        arr = array.array("h")
        arr.frombytes(buf)
        return _FakeArray(arr)

    fake_np.frombuffer = _frombuffer

    fake_fw = types.ModuleType("faster_whisper")

    class _FakeModel:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs
            self.calls = []

        def transcribe(self, audio, **kwargs):
            self.calls.append(dict(kwargs))
            seg = types.SimpleNamespace(text="fix bluetooth now")
            return [seg], types.SimpleNamespace(language=kwargs.get("language", "en"))

    fake_fw.WhisperModel = _FakeModel

    mod = types.ModuleType("fogg_stt_server_test")
    mod.__file__ = os.path.join(ROOT, "voice", "stt_server.py")
    with mock.patch.dict(sys.modules, {"numpy": fake_np, "faster_whisper": fake_fw}):
        with open(mod.__file__, encoding="utf-8") as fh:
            code = compile(fh.read(), mod.__file__, "exec")
        exec(code, mod.__dict__)
    return mod


class TestUserspaceSTTServer(unittest.TestCase):
    def test_private_unix_socket_auth_inference_and_shutdown(self):
        srv_mod = _load_stt_server_module()
        fogg = _load_fogg_module()

        with tempfile.TemporaryDirectory() as td:
            os.chmod(td, 0o700)
            sock_path = os.path.join(td, "stt.sock")
            token = "test-secret-token-12345"
            state = srv_mod._STTState("base.en", "cpu", "int8", td, 2, auth_token=token)
            state.load()
            httpd = srv_mod._ThreadingUnixHTTPServer(sock_path, srv_mod._make_handler(state))
            th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                # Socket must be owner-only 0600.
                st = os.lstat(sock_path)
                self.assertTrue(stat.S_ISSOCK(st.st_mode))
                self.assertEqual(st.st_mode & 0o077, 0)

                # Missing or wrong token must be rejected with 401.
                code_no_tok, _ = fogg._unix_http_request(sock_path, "GET", "/health", timeout=2.0, token="")
                self.assertEqual(code_no_tok, 401)
                code_bad_tok, _ = fogg._unix_http_request(sock_path, "GET", "/health", timeout=2.0, token="wrong")
                self.assertEqual(code_bad_tok, 401)
                code_bad_shut, _ = fogg._unix_http_request(sock_path, "POST", "/shutdown", timeout=2.0, token="wrong")
                self.assertEqual(code_bad_shut, 401)

                with mock.patch.object(fogg, "RUN", td):
                    fogg._write_stt_token(token)
                    self.assertTrue(fogg._stt_unix_healthy(sock_path))
                    self.assertEqual(fogg.subtitles_endpoint({}), f"unix://{sock_path}")

                    # Round-trip inference over private authenticated Unix socket.
                    pcm = b"\x00\x01" * 1600
                    text = fogg.whisper_infer_url(
                        f"unix://{sock_path}",
                        pcm,
                        hint="Omarchy",
                        timeout=3.0,
                    )
                    self.assertEqual(text, "fix bluetooth now")

                    # Authenticated shutdown cleanly stops the server.
                    code_shut, _ = fogg._unix_http_request(sock_path, "POST", "/shutdown", timeout=2.0, token=token)
                    self.assertEqual(code_shut, 200)
                th.join(timeout=3.0)
                self.assertFalse(th.is_alive())
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_arbitrary_tcp_listener_is_rejected(self):
        fogg = _load_fogg_module()

        class _DummyHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                raw = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _DummyHandler)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td, \
                 mock.patch.object(fogg, "RUN", td):
                cfg = {"subtitles": {"url": f"http://127.0.0.1:{port}/inference"}}
                # Random TCP HTTP listener without whisper.cpp / fogg-stt identity must NOT be accepted.
                self.assertIsNone(fogg.subtitles_endpoint(cfg))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_wav_fast_path_decodes_16khz_mono(self):
        srv_mod = _load_stt_server_module()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00\x00\x40")
        out = srv_mod._wav_to_audio_input(buf.getvalue())
        self.assertIsInstance(out, list)
        self.assertEqual(len(out), 2)
        self.assertAlmostEqual(out[1], 16384 / 32768.0, places=4)


class TestUserspaceSTTBootstrap(unittest.TestCase):
    def test_model_name_mapping(self):
        fogg = _load_fogg_module()
        self.assertEqual(fogg._userspace_stt_model_name({"subtitles": {"model": "auto"}}), "base.en")
        self.assertEqual(fogg._userspace_stt_model_name({"subtitles": {"model": "ggml-small.en-q5_1.bin"}}), "small.en")
        self.assertEqual(fogg._userspace_stt_model_name({"subtitles": {"model": "tiny.en"}}), "tiny.en")

    def test_failed_package_install_does_not_mark_venv_ready_and_retry_repairs(self):
        fogg = _load_fogg_module()
        with tempfile.TemporaryDirectory() as td:
            venv_dir = os.path.join(td, "stt-venv")
            py_path = os.path.join(venv_dir, "bin", "python")

            # Attempt 1: venv creates bin/python, but package install fails.
            def _failing_step(argv, err_prefix, **kwargs):
                if len(argv) >= 2 and argv[1] == "venv":
                    os.makedirs(os.path.dirname(py_path), exist_ok=True)
                    with open(py_path, "w", encoding="utf-8") as fh:
                        fh.write("#!/bin/sh\n")
                    return
                if kwargs.get("stage") == "packages":
                    raise fogg.Problem("network dropped")

            with mock.patch.object(fogg, "stt_userspace_venv_dir", return_value=venv_dir), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value="/usr/bin/uv"), \
                 mock.patch.object(fogg, "_run_userspace_stt_step", side_effect=_failing_step):
                with self.assertRaises(fogg.Problem):
                    fogg.install_userspace_stt()
                # Python exists on disk, yet readiness MUST still be False.
                self.assertTrue(os.path.isfile(py_path))
                self.assertFalse(fogg.stt_userspace_installed())

            # Attempt 2: repair succeeds AND import verification passes -> now ready.
            calls = []

            def _repair_step(argv, err_prefix, **kwargs):
                calls.append((kwargs.get("stage"), list(argv)))

            with mock.patch.object(fogg, "stt_userspace_venv_dir", return_value=venv_dir), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value="/usr/bin/uv"), \
                 mock.patch.object(fogg, "_run_userspace_stt_step", side_effect=_repair_step):
                got = fogg.install_userspace_stt()
                self.assertEqual(got, py_path)
                self.assertTrue(fogg.stt_userspace_installed())

            stages = [s for s, _ in calls]
            self.assertEqual(stages, ["packages", "verify"])
            pkg_argv = calls[0][1]
            for pkg in fogg.STT_UV_PACKAGES:
                self.assertIn("==", pkg)
                self.assertIn(pkg, pkg_argv)
            self.assertEqual(calls[1][1], [py_path, "-c", "import faster_whisper, numpy"])

    def test_default_http_listener_rejected_without_explicit_selection(self):
        fogg = _load_fogg_module()
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(fogg, "RUN", td), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "_stt_http_healthy", return_value=True):
            # Default HTTP URL must NOT be auto-adopted even if an unauthenticated listener claims whisper.cpp!
            self.assertIsNone(fogg.subtitles_endpoint({"subtitles": {"url": fogg.DEFAULT_HTTP_STT_URL}}))
            # Explicit backend opt-in allows it.
            self.assertEqual(
                fogg.subtitles_endpoint({"subtitles": {"url": fogg.DEFAULT_HTTP_STT_URL, "backend": "http"}}),
                fogg.DEFAULT_HTTP_STT_URL,
            )

    def test_teardown_retains_credentials_until_shutdown_confirmed(self):
        srv_mod = _load_stt_server_module()
        fogg = _load_fogg_module()

        with tempfile.TemporaryDirectory() as td:
            os.chmod(td, 0o700)
            sock_path = os.path.join(td, "stt.sock")
            token = "real-server-token"
            # Server starts with ready=False (simulating model warmup) — /shutdown MUST still work.
            state = srv_mod._STTState("base.en", "cpu", "int8", td, 2, auth_token=token)
            httpd = srv_mod._ThreadingUnixHTTPServer(sock_path, srv_mod._make_handler(state))
            th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                with mock.patch.object(fogg, "RUN", td), \
                     mock.patch("os.kill") as m_kill:
                    # During warmup /health returns 503 (not ready yet).
                    code_h, _ = fogg._unix_http_request(sock_path, "GET", "/health", timeout=2.0, token=token)
                    self.assertEqual(code_h, 503)

                    # Wrong token -> shutdown fails -> MUST retain socket and token (fail closed).
                    fogg._write_stt_token("wrong-token")
                    self.assertFalse(fogg.stop_userspace_stt())
                    m_kill.assert_not_called()
                    self.assertTrue(os.path.lexists(sock_path))
                    self.assertTrue(os.path.exists(fogg._stt_token_path()))

                    # Correct token -> authenticated shutdown succeeds even during warmup -> cleans up state.
                    fogg._write_stt_token(token)
                    self.assertTrue(fogg.stop_userspace_stt())
                    m_kill.assert_not_called()
                    th.join(timeout=3.0)
                    self.assertFalse(th.is_alive())
                    self.assertFalse(os.path.exists(fogg._stt_token_path()))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_explicit_stop_persists_across_status_polls_until_user_starts_speech(self):
        fogg = _load_fogg_module()
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir, mode=0o700)
            os.makedirs(state_dir, mode=0o700)
            fake_proc = mock.MagicMock(pid=424242)
            with mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "STATE_DIR", state_dir), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value=None), \
                 mock.patch.object(fogg, "_systemctl"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc) as m_popen:
                # Explicit `fogg subtitles stop` records stopped state.
                self.assertEqual(fogg.cmd_subtitles({}, ["stop"]), 0)
                self.assertTrue(fogg.stt_explicitly_stopped())

                # Passive status poll must NOT restart STT.
                self.assertFalse(fogg.ensure_stt_ready_background({}, allow_dev=True, force=False))
                m_popen.assert_not_called()

                # Explicit user speech trigger (force=True) clears stopped state and starts STT.
                self.assertTrue(fogg.ensure_stt_ready_background({}, allow_dev=True, force=True))
                self.assertFalse(fogg.stt_explicitly_stopped())
                m_popen.assert_called_once()

    def test_status_snapshot_does_not_require_optional_hotkeys_or_flag_installing(self):
        fogg = _load_fogg_module()
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir, mode=0o700)
            os.makedirs(state_dir, mode=0o700)
            with mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "STATE_DIR", state_dir), \
                 mock.patch.object(fogg, "_svc_active", return_value=False), \
                 mock.patch.object(fogg, "stt_transducer_running", return_value=False), \
                 mock.patch.object(fogg, "stt_userspace_running", return_value=False), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value=None), \
                 mock.patch.object(fogg, "detect_activation_keys", return_value=[]), \
                 mock.patch.object(fogg, "detect_dictation_keys", return_value=[]), \
                 mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]), \
                 mock.patch.object(fogg, "read_stt_install_progress", return_value={
                     "active": True, "percent": 42, "stage": "packages",
                     "label": "Installing local Whisper…", "detail": "", "error": "", "updated_at": 1,
                 }), \
                 mock.patch.object(fogg, "read_voice_install_progress", return_value={
                     "active": False, "percent": 0, "stage": "", "label": "", "detail": "", "error": "",
                 }), \
                 mock.patch.object(fogg, "overlay_send", return_value=True):
                snap = fogg.status_snapshot({})
        self.assertFalse(snap["setup_needed"])
        self.assertEqual(snap["setup_missing"], [])
        self.assertTrue(snap["stt_installing"])
        self.assertEqual(snap["stt_install_percent"], 42)

    def test_multilingual_model_and_infer_url_pin_english_by_default(self):
        import io
        import wave

        srv_mod = _load_stt_server_module()
        fogg = _load_fogg_module()

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x01" * 1600)
        wav_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            # Multilingual model defaults to language="en" (skips per-chunk language detection).
            state = srv_mod._STTState("large-v3-turbo", "cpu", "int8", td, 2)
            state.load()
            self.assertEqual(state.transcribe(wav_bytes, prompt="Fogg."), "fix bluetooth now")
            self.assertEqual(state.model.calls[-1]["language"], "en")
            self.assertEqual(state.model.calls[-1]["initial_prompt"], "Fogg.")

            # Explicit language="auto" omits language on multilingual models, while .en stays pinned.
            state.transcribe(wav_bytes, language="auto")
            self.assertNotIn("language", state.model.calls[-1])

            en_state = srv_mod._STTState("base.en", "cpu", "int8", td, 2)
            en_state.load()
            en_state.transcribe(wav_bytes, language="auto")
            self.assertEqual(en_state.model.calls[-1]["language"], "en")

            # whisper_infer_url sends language=en in multipart form data over HTTP as well.
            seen_fields = {}

            class _CaptureHandler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    return

                def do_POST(self):
                    length = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(length)
                    fields, file_bytes = srv_mod._parse_multipart(self.headers.get("Content-Type") or "", body)
                    seen_fields.update(fields)
                    seen_fields["_has_file"] = bool(file_bytes)
                    raw = b'{"text":"hello world"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), _CaptureHandler)
            port = httpd.server_address[1]
            th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                text = fogg.whisper_infer_url(
                    f"http://127.0.0.1:{port}/inference",
                    b"\x00\x01" * 1600,
                    hint="Fogg.",
                    timeout=3.0,
                )
                self.assertEqual(text, "hello world")
                self.assertEqual(seen_fields.get("language"), "en")
                self.assertEqual(seen_fields.get("prompt"), "Fogg.")
                self.assertEqual(seen_fields.get("temperature"), "0")
                self.assertEqual(seen_fields.get("temperature_inc"), "0.2")
                self.assertTrue(seen_fields.get("_has_file"))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_faster_whisper_uses_temperature_fallback_schedule_by_default(self):
        srv_mod = _load_stt_server_module()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x01" * 1600)
        wav_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            state = srv_mod._STTState("base.en", "cpu", "int8", td, 2)
            state.load()
            state.transcribe(wav_bytes)
            call = state.model.calls[-1]
            self.assertEqual(call["temperature"], (0.0, 0.2, 0.4, 0.6, 0.8, 1.0))
            self.assertEqual(call["compression_ratio_threshold"], 2.4)
            self.assertEqual(call["log_prob_threshold"], -1.0)
            self.assertEqual(call["no_speech_threshold"], 0.6)

            # Disabling temperature_inc keeps scalar temperature.
            state.transcribe(wav_bytes, temperature=0.0, temperature_inc=0.0)
            self.assertEqual(state.model.calls[-1]["temperature"], 0.0)

    def test_native_http_stt_takes_precedence_over_userspace_unix_socket(self):
        fogg = _load_fogg_module()
        cfg = {"subtitles": {"url": "http://127.0.0.1:18179/inference"}}
        with mock.patch.object(fogg, "_svc_active", side_effect=lambda u: u == fogg.STT_UNIT), \
             mock.patch.object(fogg, "_stt_http_healthy", return_value=True), \
             mock.patch.object(
                 fogg,
                 "_stt_http_health_info",
                 return_value={"status": "ok", "state": "ready", "backend": "whisper-server", "_http_status": 200},
             ), \
             mock.patch.object(fogg, "_stt_unix_healthy", return_value=True), \
             mock.patch.object(
                 fogg,
                 "_stt_unix_health_info",
                 return_value={"status": "ok", "ready": True, "backend": "faster-whisper", "model": "base.en"},
             ):
            self.assertEqual(fogg.subtitles_endpoint(cfg), "http://127.0.0.1:18179/inference")
            self.assertEqual(fogg.stt_health(cfg)["backend"], "whisper-server")
            # Active native systemd STT unit must not trigger duplicate CPU faster-whisper provisioning.
            with mock.patch.object(fogg, "subtitles_endpoint", return_value=None), \
                 mock.patch("subprocess.Popen") as m_popen:
                self.assertFalse(fogg.ensure_stt_ready_background(cfg, allow_dev=True, force=True))
                m_popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
