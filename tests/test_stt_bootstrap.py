"""Offline unit tests for zero-setup user-space STT auto-provisioning and HTTP contract."""

import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
import urllib.request
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_fogg_module():
    """Load the `fogg` script as a module (cached) in isolated dev sandbox."""
    if "fogg_test_mod" in sys.modules:
        return sys.modules["fogg_test_mod"]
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

        def transcribe(self, audio, **kwargs):
            seg = types.SimpleNamespace(text="fix bluetooth now")
            return [seg], types.SimpleNamespace(language="en")

    fake_fw.WhisperModel = _FakeModel

    mod = types.ModuleType("fogg_stt_server_test")
    mod.__file__ = os.path.join(ROOT, "voice", "stt_server.py")
    with mock.patch.dict(sys.modules, {"numpy": fake_np, "faster_whisper": fake_fw}):
        with open(mod.__file__, encoding="utf-8") as fh:
            code = compile(fh.read(), mod.__file__, "exec")
        exec(code, mod.__dict__)
    return mod


class TestUserspaceSTTServer(unittest.TestCase):
    def test_health_and_inference_contract(self):
        srv_mod = _load_stt_server_module()
        fogg = _load_fogg_module()

        state = srv_mod._STTState("base.en", "cpu", "int8", tempfile.gettempdir(), 2)
        state.load()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv_mod._make_handler(state))
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                health = json.loads(r.read().decode("utf-8"))
            self.assertTrue(health["ready"])
            self.assertEqual(health["backend"], "faster-whisper")
            self.assertEqual(health["model"], "base.en")

            # Verify exact round-trip with Fogg's own `whisper_infer_url`.
            pcm = b"\x00\x01" * 1600
            text = fogg.whisper_infer_url(
                f"http://127.0.0.1:{port}/inference",
                pcm,
                hint="Omarchy",
                timeout=3.0,
            )
            self.assertEqual(text, "fix bluetooth now")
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

    def test_install_userspace_stt_uses_pinned_uv_packages(self):
        fogg = _load_fogg_module()
        calls = []
        with tempfile.TemporaryDirectory() as td:
            venv_dir = os.path.join(td, "stt-venv")
            py_path = os.path.join(venv_dir, "bin", "python")

            def _fake_step(argv, err_prefix, **kwargs):
                calls.append(list(argv))
                if len(argv) >= 2 and argv[1] == "venv":
                    os.makedirs(os.path.dirname(py_path), exist_ok=True)
                    with open(py_path, "w", encoding="utf-8") as fh:
                        fh.write("#!/bin/sh\n")

            with mock.patch.object(fogg, "stt_userspace_venv_dir", return_value=venv_dir), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value="/usr/bin/uv"), \
                 mock.patch.object(fogg, "_run_userspace_stt_step", side_effect=_fake_step):
                got = fogg.install_userspace_stt()
            self.assertEqual(got, py_path)
            self.assertEqual(calls[0][:4], ["/usr/bin/uv", "venv", "--python", "3.12"])
            self.assertEqual(calls[1][:4], ["/usr/bin/uv", "pip", "install", "--python"])
            for pkg in fogg.STT_UV_PACKAGES:
                self.assertIn("==", pkg)
                self.assertIn(pkg, calls[1])

    def test_status_snapshot_does_not_require_optional_hotkeys_or_flag_installing(self):
        fogg = _load_fogg_module()
        with mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "stt_userspace_running", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=None), \
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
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


if __name__ == "__main__":
    unittest.main()
