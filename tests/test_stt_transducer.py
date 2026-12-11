#!/usr/bin/env python3
"""Offline unit tests for Fogg's streaming Transducer STT backend, hotword biasing,
endpoint selection, Whisper fallback, and idle-unload lifecycle (stdlib only)."""

import array
import importlib.util
import json
import math
import os
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import FakeOverlayServer, HERE, fogg  # noqa: E402


def _load_stt_server_module():
    spec = importlib.util.spec_from_file_location(
        "fogg_stt_server_transducer_test",
        os.path.join(HERE, "voice", "stt_server.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeOnlineStream:
    def __init__(self, hotwords=""):
        self.hotwords = hotwords
        self.chunks = []
        self.total_samples = 0
        self.finished = False

    def accept_waveform(self, sr, samples):
        n = len(samples)
        self.chunks.append((sr, n))
        self.total_samples += n

    def input_finished(self):
        self.finished = True


class _FakeOnlineRecognizer:
    """Deterministic fake transducer that emits words progressively as PCM arrives."""

    def __init__(self, words=("Pipewire", "runs", "cleanly", "under", "Omarchy")):
        self.words = list(words)
        self.created_streams = []
        self._pending_decode = {}

    def create_stream(self, hotwords=None):
        st = _FakeOnlineStream(hotwords=hotwords or "")
        self.created_streams.append(st)
        self._pending_decode[id(st)] = 0
        return st

    def is_ready(self, stream):
        # Ready once per ~160ms chunk not yet decoded
        decoded = self._pending_decode.get(id(stream), 0)
        return (stream.total_samples - decoded) >= 1600

    def decode_stream(self, stream):
        self._pending_decode[id(stream)] = stream.total_samples

    def get_result(self, stream):
        decoded = self._pending_decode.get(id(stream), 0)
        if decoded <= 0:
            return ""
        # Map decoded audio frames monotonically to words (1 word per ~2000 samples)
        n_words = min(len(self.words), max(1, decoded // 2000))
        if stream.finished:
            n_words = len(self.words)
        return " ".join(self.words[:n_words])


class _FakeOfflineStream:
    def __init__(self):
        self.total_samples = 0
        self.result = types.SimpleNamespace(text="")

    def accept_waveform(self, sr, samples):
        self.total_samples += len(samples)


class _FakeOfflineRecognizer:
    def __init__(self, text="PipeWire runs cleanly under Omarchy?"):
        self.text = text
        self.calls = 0

    def create_stream(self):
        return _FakeOfflineStream()

    def decode_stream(self, stream):
        self.calls += 1
        stream.result = types.SimpleNamespace(text=self.text)


class TestTransducerHelpers(unittest.TestCase):
    def setUp(self):
        self.srv = _load_stt_server_module()

    def test_discover_transducer_files_prefers_int8_and_detects_model_type(self):
        with tempfile.TemporaryDirectory() as td:
            zdir = os.path.join(td, "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06")
            os.makedirs(zdir)
            for name in ("encoder.onnx", "encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
                open(os.path.join(zdir, name), "wb").close()
            spec = self.srv._discover_transducer_files(zdir)
            self.assertTrue(spec["encoder"].endswith("encoder.int8.onnx"))
            self.assertTrue(spec["decoder"].endswith("decoder.onnx"))
            self.assertEqual(spec["model_type"], "")
            self.assertTrue(spec["supports_hotwords"])

            ndir = os.path.join(td, "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-480ms-int8")
            os.makedirs(ndir)
            for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
                open(os.path.join(ndir, name), "wb").close()
            nspec = self.srv._discover_transducer_files(ndir)
            self.assertEqual(nspec["model_type"], "nemo_transducer")
            self.assertFalse(nspec["supports_hotwords"])

    def test_encode_hotwords_bpe_handles_mixed_case_and_uppercase_tokens(self):
        # Mixed-case Kroko-style tokens
        mixed = {"\u2581Om", "arch", "y", "\u2581om", "\u2581F", "ogg", "\u2581f", "\u2581Way", "land", "\u2581way"}
        hw_mixed = self.srv._encode_hotwords_bpe(["Omarchy", "Fogg", "T3 Code"], mixed, True)
        self.assertIn("\u2581Om arch y", hw_mixed)
        self.assertIn("\u2581om arch y", hw_mixed)
        self.assertIn("\u2581F ogg", hw_mixed)
        # Word containing unsupported digit ('3') is skipped cleanly instead of failing.
        self.assertNotIn("3", hw_mixed)

        # Uppercase-only Zipformer tokens
        upper = {"\u2581FO", "GG", "\u2581WAY", "LAND"}
        hw_upper = self.srv._encode_hotwords_bpe(["Fogg", "Wayland"], upper, False)
        self.assertEqual(hw_upper, "\u2581FO GG/\u2581WAY LAND")

    def test_apply_terminal_punctuation_preserves_native_casing(self):
        def fake_punct(s):
            if s.startswith("why "):
                return s.capitalize() + "?"
            return s.capitalize() + "."

        # Natively cased Kroko output missing trailing '?' gets '?' without mangling 'TypeScript' or 'Omarchy'
        self.assertEqual(
            self.srv._apply_terminal_punctuation("Why did TypeScript fail on Omarchy", fake_punct),
            "Why did TypeScript fail on Omarchy?",
        )
        # Already terminated output is left untouched
        self.assertEqual(
            self.srv._apply_terminal_punctuation("Looks green to me.", fake_punct),
            "Looks green to me.",
        )
        # Uncased output (e.g. FastConformer) gets full punctuation & capitalization
        self.assertEqual(
            self.srv._apply_terminal_punctuation("open the config file", fake_punct),
            "Open the config file.",
        )

    def test_config_normalization_and_hotword_builder(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertEqual(shipped["subtitles"]["backend"], "transducer")
        self.assertEqual(shipped["subtitles"]["transducer_model"], "auto")
        self.assertEqual(shipped["subtitles"]["transducer_final_model"], "auto")
        self.assertEqual(shipped["vocabulary"]["replacements"].get("amarchy"), "Omarchy")

        self.assertEqual(fogg.normalize_setting("subtitles", "backend", "sherpa-onnx"), "transducer")
        self.assertEqual(fogg.normalize_setting("subtitles", "backend", "whisper-server"), "whisper")
        self.assertEqual(fogg.normalize_setting("subtitles", "backend", "auto"), "auto")
        self.assertEqual(fogg.normalize_setting("subtitles", "transducer_chunk_ms", 160), 160)
        self.assertEqual(fogg.normalize_setting("subtitles", "transducer_chunk_ms", 20), 60)
        self.assertEqual(fogg.normalize_setting("subtitles", "hotwords_score", 2.5), 2.5)

        cfg = {
            "vocabulary": {
                "enabled": True,
                "include_apps": False,
                "words": ["Fogg", "Omarchy", "Wayland"],
                "replacements": {"pipe wire": "PipeWire", "omarchi": "Omarchy"},
            }
        }
        hw = fogg.build_stt_hotwords(cfg)
        self.assertEqual(hw, ["Fogg", "Omarchy", "Wayland", "PipeWire"])

    def test_resolve_transducer_final_dir_auto_off_and_explicit(self):
        with tempfile.TemporaryDirectory() as td:
            pk = os.path.join(td, "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")
            os.makedirs(pk)
            for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
                open(os.path.join(pk, name), "wb").close()
            self.assertEqual(fogg.resolve_transducer_final_dir("auto", dirs=(td,)), pk)
            self.assertEqual(fogg.resolve_transducer_final_dir("", dirs=(td,)), pk)
            self.assertEqual(fogg.resolve_transducer_final_dir("off", dirs=(td,)), "")
            self.assertEqual(fogg.resolve_transducer_final_dir("/custom/parakeet", dirs=(td,)), "/custom/parakeet")


class TestTransducerServerAndClient(unittest.TestCase):
    def setUp(self):
        self.srv = _load_stt_server_module()
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, mode=0o700)
        os.makedirs(self.state_dir, mode=0o700)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.overlay_srv = FakeOverlayServer(self.sock_path)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
            LOG=os.path.join(self.state_dir, "log.jsonl"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.overlay_srv.close()
        self.tmp.cleanup()

    def _make_state(self, *, auth_token="", idle_unload_s=0.0, two_pass=False, stream_ttl_s=60.0):
        rec = _FakeOnlineRecognizer()
        tokens = {"\u2581Om", "arch", "y", "\u2581F", "ogg", "\u2581Pipe", "Wire", "\u2581Way", "land"}
        load_count = {"n": 0}

        def rec_factory(_st):
            load_count["n"] += 1
            return rec, {
                "name": "fake-kroko-zipformer",
                "supports_hotwords": True,
                "token_set": tokens,
                "has_lower": True,
            }

        def punct_factory(_st):
            return lambda s: s.capitalize() + "."

        final_rec = _FakeOfflineRecognizer() if two_pass else None
        state = self.srv._TransducerState(
            model_dir="/fake/model",
            auth_token=auth_token,
            idle_unload_s=idle_unload_s,
            poll_interval_s=0.03,
            stream_ttl_s=stream_ttl_s,
            recognizer_factory=rec_factory,
            punct_factory=punct_factory,
            final_recognizer_factory=(lambda _st: final_rec) if two_pass else None,
        )
        state.start(eager=False)
        state.load(reason="test")
        return state, rec, final_rec, load_count

    def test_unix_socket_streaming_hotwords_keepalive_and_auth(self):
        sock_fp = fogg._stt_transducer_socket_path()
        tok = "transducer-secret-token-xyz"
        fogg._write_stt_token(tok, token_path=fogg._stt_transducer_token_path())
        state, rec, _, _ = self._make_state(auth_token=tok)
        httpd = self.srv._ThreadingUnixHTTPServer(sock_fp, self.srv._make_transducer_handler(state))
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        th.start()
        try:
            st = os.lstat(sock_fp)
            self.assertTrue(stat.S_ISSOCK(st.st_mode))
            self.assertEqual(st.st_mode & 0o077, 0)

            # Unauthenticated request rejected with 401
            code, _ = fogg._unix_http_request(sock_fp, "GET", "/health", timeout=2.0, token="wrong")
            self.assertEqual(code, 401)

            # Health advertises streaming + hotwords
            info = fogg._stt_transducer_health_info(timeout=2.0)
            self.assertIsNotNone(info)
            self.assertTrue(info["streaming"])
            self.assertTrue(info["hotwords"])
            self.assertEqual(info["backend"], "sherpa-onnx")

            # Persistent keep-alive stream over Unix socket with [vocabulary] hotwords
            ep = fogg.stt_transducer_endpoint_url()
            client = fogg.TransducerStreamClient(ep, timeout=3.0)
            self.assertTrue(client.start(sample_rate=16000, hotwords=["Omarchy", "Fogg", "Wayland"]))
            self.assertTrue(client.hotwords_active)
            self.assertEqual(len(rec.created_streams), 1)
            self.assertIn("\u2581Om arch y", rec.created_streams[0].hotwords)

            chunk = b"\x01\x02" * 2560  # 160 ms @ 16 kHz
            p1 = client.send_chunk(chunk)
            p2 = client.send_chunk(chunk)
            p3 = client.send_chunk(chunk)
            self.assertTrue(p1)
            self.assertTrue(p2.startswith(p1))
            self.assertGreaterEqual(len(p3.split()), len(p1.split()))

            final_text = client.finish(b"")
            self.assertEqual(final_text, "Pipewire runs cleanly under Omarchy.")
            self.assertTrue(rec.created_streams[0].finished)
            self.assertEqual(state.health()["active_streams"], 0)

            # Backward-compatible one-shot /inference still works on the same socket
            one_shot = fogg.whisper_infer_url(ep, chunk * 2, hint="Vocabulary: Omarchy, Fogg.", timeout=3.0)
            self.assertEqual(one_shot, "Pipewire runs cleanly under Omarchy.")
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_two_pass_finalizer_and_idle_unload_reload(self):
        state, _, final_rec, load_count = self._make_state(idle_unload_s=0.18, two_pass=True)
        httpd = self.srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), self.srv._make_transducer_handler(state))
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        th.start()
        try:
            url = f"http://127.0.0.1:{port}/inference"
            client = fogg.TransducerStreamClient(url, timeout=3.0)
            self.assertTrue(client.start(sample_rate=16000, hotwords=["Omarchy"]))
            self.assertTrue(client.two_pass)
            part = client.send_chunk(b"\x01\x02" * 2560)
            self.assertTrue(part)
            final = client.finish()
            # 2-pass finalizer output replaces raw streaming text on finish
            self.assertEqual(final, "PipeWire runs cleanly under Omarchy?")
            self.assertEqual(final_rec.calls, 1)
            self.assertEqual(state.health()["final_model"], "2-pass-final")

            # Wait for idle unload -> enters standby while staying ready=True
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                if state.health()["state"] == "standby":
                    break
                time.sleep(0.03)
            h_idle = state.health()
            self.assertEqual(h_idle["state"], "standby")
            self.assertFalse(h_idle["loaded"])
            self.assertTrue(h_idle["ready"])

            # Next stream transparently reloads the model
            client2 = fogg.TransducerStreamClient(url, timeout=3.0)
            self.assertTrue(client2.start(sample_rate=16000))
            client2.cancel()
            self.assertEqual(load_count["n"], 2)
            self.assertTrue(state.health()["loaded"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_live_subtitles_incremental_streaming_and_vocabulary_biasing(self):
        state, rec, _, _ = self._make_state()
        httpd = self.srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), self.srv._make_transducer_handler(state))
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        th.start()

        r_fd, w_fd = os.pipe()
        tone = array.array("h", (int(5000 * math.sin(2 * math.pi * 1000 * i / 16000)) for i in range(640))).tobytes()
        stop_feed = threading.Event()

        def feed():
            try:
                while not stop_feed.is_set():
                    os.write(w_fd, tone)
                    time.sleep(0.02)
            except OSError:
                pass
            finally:
                try:
                    os.close(w_fd)
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc.terminate.side_effect = stop_feed.set
        fake_proc.wait.return_value = 0

        try:
            fogg.write("recording", "901")
            cfg = {
                "subtitles": {
                    "enabled": True,
                    "backend": "transducer",
                    "url": f"http://127.0.0.1:{port}/inference",
                    "transducer_chunk_ms": 80,
                    "device": "@DEFAULT_SOURCE@",
                },
                "vocabulary": {
                    "enabled": True,
                    "include_apps": False,
                    "words": ["Omarchy", "PipeWire"],
                    "replacements": {"pipewire": "PipeWire"},
                },
            }
            with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc), \
                 mock.patch.object(fogg, "whisper_infer_url", side_effect=AssertionError("Streaming mode must not call /inference")):
                live = fogg.LiveSubtitles(cfg, "901", mode="dictate")
                self.assertTrue(live.start())
                self.assertTrue(live._streaming_mode)
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    partials = [m["text"] for m in self.overlay_srv.messages if m.get("state") == "partial"]
                    if len(partials) >= 2:
                        break
                    time.sleep(0.02)
                final_text = live.finalize()

            partials = [m["text"] for m in self.overlay_srv.messages if m.get("state") == "partial"]
            self.assertGreaterEqual(len(partials), 2)
            # Monotonic prefix growth + canonical vocabulary casing applied
            self.assertTrue(partials[0].startswith("PipeWire"))
            self.assertTrue(partials[-1].startswith(partials[0]))
            self.assertTrue(live.final_ok)
            self.assertEqual(final_text, "PipeWire runs cleanly under Omarchy.")
            self.assertEqual(len(rec.created_streams), 1)
            self.assertIn("\u2581Om arch y", rec.created_streams[0].hotwords)
        finally:
            stop_feed.set()
            feeder.join(timeout=1.0)
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_endpoint_selection_and_whisper_fallback(self):
        # 1. backend='transducer' prefers streaming transducer socket over Whisper HTTP
        cfg_t = {"subtitles": {"backend": "transducer", "url": "http://127.0.0.1:9991/inference"}}
        whisper_health = {"_http_status": 200, "status": "ok", "service": "fogg-stt", "backend": "whisper-server"}
        stream_health = {"_http_status": 200, "status": "ok", "service": "fogg-stt", "backend": "sherpa-onnx", "streaming": True}

        with mock.patch.object(fogg, "_stt_http_health_info", return_value=whisper_health), \
             mock.patch.object(fogg, "_stt_transducer_healthy", return_value=True), \
             mock.patch.object(fogg, "_stt_unix_health_info", return_value=None):
            self.assertEqual(fogg.subtitles_endpoint(cfg_t), fogg.stt_transducer_endpoint_url())

        # 2. backend='transducer' prefers streaming HTTP when HTTP itself is streaming
        with mock.patch.object(fogg, "_stt_http_health_info", return_value=stream_health), \
             mock.patch.object(fogg, "_stt_transducer_healthy", return_value=True):
            self.assertEqual(fogg.subtitles_endpoint(cfg_t), "http://127.0.0.1:9991/inference")

        # 3. backend='transducer' gracefully falls back to Whisper when no streaming server is running
        with mock.patch.object(fogg, "_stt_http_health_info", return_value=whisper_health), \
             mock.patch.object(fogg, "_stt_transducer_healthy", return_value=False), \
             mock.patch.object(fogg, "_stt_unix_health_info", return_value=None):
            self.assertEqual(fogg.subtitles_endpoint(cfg_t), "http://127.0.0.1:9991/inference")

        # 4. backend='whisper' skips transducer-only socket and picks Whisper
        cfg_w = {"subtitles": {"backend": "whisper", "url": "http://127.0.0.1:9991/inference"}}
        with mock.patch.object(fogg, "_stt_http_healthy", return_value=False), \
             mock.patch.object(fogg, "_stt_transducer_healthy", return_value=True), \
             mock.patch.object(fogg, "_stt_unix_healthy", return_value=True):
            self.assertEqual(fogg.subtitles_endpoint(cfg_w), fogg.stt_userspace_endpoint_url())

        # 5. backend='auto' uses transducer socket when no native HTTP server is active
        cfg_a = {"subtitles": {"backend": "auto"}}
        with mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "_stt_http_healthy", return_value=False), \
             mock.patch.object(fogg, "_stt_transducer_healthy", return_value=True), \
             mock.patch.object(fogg, "_stt_unix_healthy", return_value=True):
            self.assertEqual(fogg.subtitles_endpoint(cfg_a), fogg.stt_transducer_endpoint_url())

    def test_stt_server_argv_emits_two_pass_transducer_unit_command(self):
        with tempfile.TemporaryDirectory() as td:
            py_fake = os.path.join(td, "python")
            open(py_fake, "w").close()
            kdir = os.path.join(td, "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06")
            pkdir = os.path.join(td, "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")
            os.makedirs(kdir)
            os.makedirs(pkdir)
            for d in (kdir, pkdir):
                for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
                    open(os.path.join(d, name), "wb").close()
            cfg = {"subtitles": {
                "backend": "transducer",
                "transducer_model": kdir,
                "transducer_final_model": pkdir,
                "transducer_punct_model": "off",
                "host": "127.0.0.1",
                "port": 8179,
            }}
            with mock.patch.object(fogg, "stt_transducer_python", return_value=py_fake):
                argv, _ = fogg._stt_server_argv(cfg)
            self.assertEqual(argv[0], py_fake)
            self.assertIn("--backend", argv)
            self.assertEqual(argv[argv.index("--backend") + 1], "transducer")
            self.assertEqual(argv[argv.index("--model-dir") + 1], kdir)
            self.assertEqual(argv[argv.index("--final-model-dir") + 1], pkdir)

    def test_ensure_stt_ready_uses_two_pass_transducer_when_selected(self):
        cfg = {"subtitles": {"backend": "transducer", "transducer_final_model": "auto"}}
        ep_val = fogg.stt_transducer_endpoint_url()
        with mock.patch.object(fogg, "subtitles_endpoint", return_value=None), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=False), \
             mock.patch.object(fogg, "install_transducer_stt") as m_inst, \
             mock.patch.object(fogg, "start_transducer_stt", return_value=ep_val) as m_start, \
             mock.patch.object(fogg, "install_userspace_stt") as m_fw:
            got = fogg.ensure_stt_ready(cfg)
        self.assertEqual(got, ep_val)
        m_inst.assert_called_once()
        m_start.assert_called_once()
        m_fw.assert_not_called()


class TestLiveCursorTyping(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, mode=0o700)
        os.makedirs(self.state_dir, mode=0o700)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.overlay_srv = FakeOverlayServer(self.sock_path)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
            LOG=os.path.join(self.state_dir, "log.jsonl"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.overlay_srv.close()
        self.tmp.cleanup()

    def test_stable_prefix_and_cursor_diff_helpers(self):
        # Holds back trailing in-progress token until word completes or speech settles
        self.assertEqual(fogg._stable_live_prefix("PipeW", settled=False), "")
        self.assertEqual(fogg._stable_live_prefix("PipeWire echo", settled=False), "PipeWire")
        self.assertEqual(fogg._stable_live_prefix("PipeWire echo Cancellation", settled=False), "PipeWire echo")
        self.assertEqual(fogg._stable_live_prefix("Hello.", settled=False), "Hello.")
        self.assertEqual(fogg._stable_live_prefix("PipeW", settled=True), "PipeW")

        # Pure monotonic append -> 0 backspaces
        self.assertEqual(
            fogg._compute_cursor_diff("PipeWire echo", "PipeWire echo runs cleanly"),
            (0, " runs cleanly"),
        )
        # 2-pass Parakeet polish on capitalization + terminal period -> minimal BackSpaces + suffix
        bs, suf = fogg._compute_cursor_diff(
            "PipeWire echo Cancellation runs cleanly",
            "PipeWire echo cancellation runs cleanly.",
        )
        self.assertEqual(bs, len("Cancellation runs cleanly"))
        self.assertEqual(suf, "cancellation runs cleanly.")

        # Huge backtrack beyond cap never tears up earlier sentences; appends only new tail
        emitted = "First sentence is very long and already sitting cleanly in the user text box right now"
        target = "First sentence was revised way back at the start and already sitting cleanly in the user text box right now and more."
        bs_big, suf_big = fogg._compute_cursor_diff(emitted, target, max_backspaces=32)
        self.assertEqual(bs_big, 0)
        self.assertEqual(suf_big, " and more.")

    def test_live_cursor_typer_streams_minimal_deltas_for_both_hold_and_tap_and_guards_focus(self):
        target = {"address": "0xabc", "xwayland": False, "class": "chromium", "title": "Docs"}
        calls = []

        def fake_delta(cfg, text="", *, backspaces=0, target=None, clear_mods=False):
            calls.append((backspaces, text, clear_mods))

        typer = fogg.LiveCursorTyper({}, target, key_is_modifier=True)

        # While Left Alt is physically held down (push-to-talk), live typing STILL runs
        # directly into the focused text box and passes clear_mods=True!
        now = fogg.now_ms()
        fogg.write("dictate_down_at", now)
        fogg.write("dictate_up_at", now - 500)
        with mock.patch.object(fogg, "type_text_delta", side_effect=fake_delta):
            self.assertTrue(typer.feed("PipeWire echo Cancellation"))
        self.assertEqual(calls, [(0, "PipeWire echo", True)])

        # Once Left Alt is released (tap-to-latch, >120ms ago), live typing continues with clear_mods=False!
        fogg.write("dictate_up_at", now - 200)
        fogg.write("dictate_down_at", now - 260)
        with mock.patch.object(fogg, "type_text_delta", side_effect=fake_delta):
            self.assertTrue(typer.feed("PipeWire echo Cancellation runs cleanly"))
            # 2-pass finalize fixes "Cancellation" -> "cancellation" and adds trailing "."
            with mock.patch.object(fogg, "key_released"):
                typer.finalize("PipeWire echo cancellation runs cleanly.", trailing="")
        self.assertEqual(calls[1], (0, " Cancellation runs", False))
        # Finalize sends exact diff from "PipeWire echo Cancellation runs" -> "PipeWire echo cancellation runs cleanly."
        self.assertEqual(calls[2], (len("Cancellation runs"), "cancellation runs cleanly.", False))
        self.assertEqual(typer.emitted, "PipeWire echo cancellation runs cleanly.")

        # Focus moved away -> disables live typing immediately without crashing
        typer2 = fogg.LiveCursorTyper({}, target, key_is_modifier=False)
        with mock.patch.object(fogg, "focused_window", return_value={"address": "0xOTHER", "xwayland": False}):
            self.assertFalse(typer2.feed("Hello world there"))
            self.assertTrue(typer2.disabled)

    def _overlay_states(self, want, timeout=2.0):
        """Overlay messages (pings and the transport's "close" left out), once `want` have arrived."""
        deadline = time.monotonic() + timeout
        while True:
            got = [{k: v for k, v in m.items() if k != "close"}
                   for m in list(self.overlay_srv.messages) if m.get("state") != "ping"]
            if len(got) >= want or time.monotonic() >= deadline:
                return got
            time.sleep(0.01)

    def test_live_typing_is_forward_only_and_ticks_the_orb_as_words_land(self):
        # Pure appends pass through; a rewrite behind the cursor adds only the words past it.
        self.assertEqual(fogg._forward_only_suffix("", "Echo"), "Echo")
        self.assertEqual(fogg._forward_only_suffix("Echo", "Echo runs"), " runs")
        self.assertEqual(fogg._forward_only_suffix("Echo Cancel", "Echo Cancellation"), "lation")
        self.assertEqual(fogg._forward_only_suffix("the Cancellation", "the cancellation runs"), " runs")
        self.assertEqual(fogg._forward_only_suffix("Hello world", "Hello"), "")
        self.assertEqual(fogg._forward_only_suffix("Hello world", "Hello word"), "")

        target = {"address": "0xabc", "xwayland": False}
        calls = []
        typer = fogg.LiveCursorTyper({}, target, key_is_modifier=False)

        def fake_delta(cfg, text="", *, backspaces=0, target=None, clear_mods=False):
            calls.append((backspaces, text))

        with mock.patch.object(fogg, "type_text_delta", side_effect=fake_delta):
            # Word #1 lands as soon as word #2 begins; nothing is typed for a lone partial word.
            self.assertTrue(typer.feed("Ech"))
            self.assertEqual(calls, [])
            self.assertTrue(typer.feed("Echo Cancellation runs"))
            # The recognizer recased a word already typed: the cursor still only moves forward.
            self.assertTrue(typer.feed("Echo cancellation runs cleanly now"))
            # A shorter hypothesis types nothing, even once speech has settled.
            self.assertTrue(typer.feed("Echo cancellation", settled=True))
            self.assertTrue(typer.feed("Echo cancellation runs cleanly now", settled=True))
            live_calls = list(calls)
            pulses = self._overlay_states(3)
            typer.close()
            # Parakeet's polish, casing included, is one minimal diff on release.
            with mock.patch.object(fogg, "key_released"):
                typer.finalize("Echo cancellation runs cleanly now.")

        self.assertEqual(live_calls, [(0, "Echo Cancellation"), (0, " runs cleanly"), (0, " now")])
        self.assertEqual(calls[-1], (len("Cancellation runs cleanly now"), "cancellation runs cleanly now."))
        self.assertEqual(typer.emitted, "Echo cancellation runs cleanly now.")
        # One text-free pulse per landing, and none for the feeds that typed nothing or for finalize().
        self.assertEqual(pulses, [{"state": "typed", "mode": "dictate"}] * 3)
        self.assertEqual(self._overlay_states(4, timeout=0.15), pulses)

    def test_dictate_worker_lifecycle_latched_typed_polish_then_text_free_lock_in(self):
        session = "424242"
        target = {"address": "0xabc", "xwayland": False, "class": "foot", "title": "notes"}
        cfg = {"dictation": {"enabled": True, "output": "type", "live_type": True, "trailing": ""},
               "keys": {"tap_ms": 250, "double_ms": 400}}
        made, order, typed = [], [], []
        real_overlay = fogg.overlay

        class FakeLive:
            def __init__(self, _cfg, _session, **kw):
                self.kw, self.final_ok = kw, False
                made.append(self)

            def start(self):
                return True

            def stop(self, **_kw):
                return ""

            def finalize(self):
                order.append("finalize")
                self.final_ok = True
                return "Hello brave new world."

        def spy_overlay(state, **fields):
            order.append(state)
            return real_overlay(state, **fields)

        def fake_delta(_cfg, text="", *, backspaces=0, target=None, clear_mods=False):
            order.append("type")
            typed.append((backspaces, text))

        fogg.write("recording", session)
        fogg.write("rec_kind", "dictate")
        fogg.write("dictate_target", json.dumps(target))
        fogg.write("dictate_pressed", fogg.now_ms())
        with mock.patch.object(fogg, "LiveSubtitles", FakeLive), \
             mock.patch.object(fogg, "overlay", side_effect=spy_overlay), \
             mock.patch.object(fogg, "type_text_delta", side_effect=fake_delta), \
             mock.patch.object(fogg, "prewarm_voice_models"), \
             mock.patch.object(fogg, "_start_deferred_dictate_audio_hold", return_value=None), \
             mock.patch.object(fogg, "_dictation_key_uses_modifier", return_value=False), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "key_released"):
            worker = threading.Thread(target=fogg.cmd_dictate_worker, args=(cfg, session), daemon=True)
            worker.start()
            deadline = time.monotonic() + 2.0
            while not made and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(made)
            live = made[0]
            # Live typing owns the display: the overlay is never asked for a transcript bubble.
            self.assertFalse(live.kw["emit_partials"])
            self.assertTrue(live.kw["emit_levels"])
            self.assertEqual(live.kw["mode"], "dictate")

            # Tap-to-latch: the orb is told at once, so it can show the hands-free pose.
            fogg.write("latched", session)
            self.assertEqual(self._overlay_states(1), [{"state": "latched", "mode": "dictate", "latched": True}])

            # Words land while speaking: forward-only keystrokes, and a pulse for the orb.
            self.assertTrue(live.kw["on_partial"]("Hello brave new", settled=False))
            self.assertEqual(typed, [(0, "Hello brave")])
            self.assertEqual(self._overlay_states(2)[1], {"state": "typed", "mode": "dictate"})
            # The fake overlay serves one connection at a time: free the pulse line for what follows.
            live.kw["on_partial"].__self__.close()

            fogg.write("release", f"{session} latch")
            worker.join(timeout=4.0)
            self.assertFalse(worker.is_alive())

        # The orb gathers the instant the key is up, before the second pass and the final diff.
        self.assertEqual(order, ["type", "thinking", "finalize", "type", "done"])
        self.assertEqual(typed[-1], (0, " new world."))
        states = self._overlay_states(4)
        self.assertEqual([m["state"] for m in states], ["latched", "typed", "thinking", "done"])
        self.assertEqual(states[2], {"state": "thinking", "mode": "dictate", "kind": "polish"})
        # Lock-in: a burst with no text, so no bubble; the overlay dissolves or restores a task itself.
        self.assertEqual(states[3], {"state": "done", "mode": "dictate", "text": "", "hold": fogg.DICTATE_LOCK_IN_MS})
        self.assertEqual(fogg.DICTATE_LOCK_IN_MS, 260)
        for m in states:
            self.assertNotIn(m["state"], ("idle", "partial"))
            self.assertFalse(m.get("text"))
            self.assertNotIn("full_text", m)
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("latched"), "")
        with open(os.path.join(self.state_dir, "log.jsonl"), encoding="utf-8") as fh:
            raw_log = fh.read()
        self.assertNotIn("brave", raw_log)
        self.assertEqual(json.loads(raw_log.strip().splitlines()[-1])["words"], 4)

    def test_dictation_orb_choreography_contract(self):
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as fh:
            frag = fh.read()
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        # Words landing are a ring through the one bead (`tick`), nothing drawn beside it.
        for sym in ("float tick;", "float tickAt(", "TICK_HALO", "vec4 holdA = vec4("):
            self.assertIn(sym, frag)
        for sym in ('m.state === "typed"', "function dictateTick()", "property real tick: 0",
                    "readonly property bool polishing:", 'm.kind === "polish"', "id: lockFlashAnim",
                    "root.polishing"):
            self.assertIn(sym, qml)
        # A latched dictation takes the hands-free bloom like a latched fogg turn does.
        self.assertIn('property real poise: (root.phase === "listening" && root.latched) ? 1 : 0', qml)
        # Dictation's polish is the gathering pinwheel, not the thinking ring; ticks honour reduced motion.
        self.assertIn('property real thinkPhase: root.phase === "thinking" && !root.polishing ? 1 : 0', qml)
        tick_fn = qml[qml.index("function dictateTick()"):]
        self.assertIn("if (!reduceMotion)", tick_fn[:tick_fn.index("}")])
        self.assertIn("spark.tick = reduced ? 0 :", qml)

    def test_wayland_virtual_keyboard_avoids_escape_keycode_and_preserves_spaces(self):
        import socket
        import struct

        # 1. Keymap uses real DomCode typing keycodes (BackSpace=14, space=57, printable=2..53)
        #    and NEVER touches KEY_ESC=1, KEY_TAB=15, modifiers, XF86AudioMicMute=190,
        #    XF86Touchpad*=191-193, or DomCode::NONE=240.
        forbidden = {
            1, 15, 29, 42, 54, 56, 97, 100, 125, 126,
            183, 184, 185, 186, 187, 188, 189, 190, 191, 192, 193, 194, 195,
            196, 197, 198, 199, 240,
        }
        self.assertTrue(forbidden.isdisjoint(set(fogg._SAFE_EVDEV_KEYCODES)))
        km_bytes, char_map = fogg._build_virtual_keymap(["\b", " ", "H", "i", "ą"])
        self.assertTrue(forbidden.isdisjoint(set(char_map.values())))
        self.assertEqual(char_map["\b"], 14)
        self.assertEqual(char_map[" "], 57)
        self.assertIn(b"{[ BackSpace ]}", km_bytes)
        self.assertIn(b"{[ space ]}", km_bytes)
        self.assertIn(b"{[ U0105 ]}", km_bytes)
        self.assertIn(b'include "complete"', km_bytes)
        self.assertTrue(km_bytes.endswith(b"\x00"))

        # 2. Wire protocol test against a fake AF_UNIX Wayland compositor
        wl_path = os.path.join(self.run_dir, "wayland-fake")
        srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv_sock.bind(wl_path)
        srv_sock.listen(1)

        events = {"keymaps": [], "keys": [], "modifiers_called": False, "destroyed": False}

        def _pack_str(s):
            b = s.encode("utf-8") + b"\x00"
            return struct.pack("<I", len(b)) + b + (b"\x00" * ((-len(b)) % 4))

        def _wl_msg(obj, op, payload=b""):
            return struct.pack("<II", obj, ((8 + len(payload)) << 16) | op) + payload

        def serve():
            conn, _ = srv_sock.accept()
            conn.settimeout(2.0)
            buf = bytearray()
            vk_id = None
            vkm_id = None
            reg_id = None
            try:
                while True:
                    data, anc, _flags, _addr = conn.recvmsg(4096, socket.CMSG_SPACE(16))
                    for c_lvl, c_type, c_data in anc:
                        if c_lvl == socket.SOL_SOCKET and c_type == socket.SCM_RIGHTS:
                            fds = array.array("i")
                            fds.frombytes(c_data[: (len(c_data) // fds.itemsize) * fds.itemsize])
                            for fd in fds:
                                try:
                                    os.lseek(fd, 0, os.SEEK_SET)
                                    events["keymaps"].append(os.read(fd, 65536))
                                finally:
                                    os.close(fd)
                    if not data:
                        break
                    buf.extend(data)
                    while len(buf) >= 8:
                        obj, size_op = struct.unpack_from("<II", buf, 0)
                        size, op = size_op >> 16, size_op & 0xFFFF
                        if len(buf) < size:
                            break
                        body = bytes(buf[8:size])
                        del buf[:size]
                        if obj == 1 and op == 1:  # get_registry
                            reg_id = struct.unpack_from("<I", body, 0)[0]
                            conn.sendall(
                                _wl_msg(reg_id, 0, struct.pack("<I", 1) + _pack_str("wl_seat") + struct.pack("<I", 5))
                                + _wl_msg(reg_id, 0, struct.pack("<I", 2) + _pack_str("zwp_virtual_keyboard_manager_v1") + struct.pack("<I", 1))
                            )
                        elif obj == 1 and op == 0:  # sync
                            cb_id = struct.unpack_from("<I", body, 0)[0]
                            conn.sendall(_wl_msg(cb_id, 0, struct.pack("<I", 1)))
                        elif obj == reg_id and op == 0:  # bind
                            g_name, slen = struct.unpack_from("<II", body, 0)
                            iface = body[8:8 + slen - 1].decode("utf-8")
                            off = 8 + slen + ((-slen) % 4)
                            _ver, new_id = struct.unpack_from("<II", body, off)
                            if iface == "zwp_virtual_keyboard_manager_v1":
                                vkm_id = new_id
                        elif obj == vkm_id and op == 0:  # create_virtual_keyboard
                            _seat_id, vk_id = struct.unpack_from("<II", body, 0)
                        elif obj == vk_id and op == 1:  # key
                            _t, kc, st = struct.unpack_from("<III", body, 0)
                            events["keys"].append((kc, st))
                        elif obj == vk_id and op == 2:  # modifiers
                            events["modifiers_called"] = True
                        elif obj == vk_id and op == 3:  # destroy
                            events["destroyed"] = True
            finally:
                conn.close()
                srv_sock.close()

        th = threading.Thread(target=serve, daemon=True)
        th.start()

        env = dict(os.environ)
        env.pop("FOGG_NO_WAYLAND_VK", None)
        env["WAYLAND_DISPLAY"] = wl_path
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(fogg, "_clear_client_modifiers", return_value=True) as m_clear:
            ok = fogg._wayland_virtual_type(" hi", backspaces=2, delay_ms=0, clear_mods=True)
        th.join(timeout=2.0)

        self.assertTrue(ok)
        m_clear.assert_called_once()
        self.assertFalse(events["modifiers_called"], "Must never call modifiers() so held physical Alt isn't merged")
        self.assertTrue(events["destroyed"])
        self.assertEqual(len(events["keymaps"]), 1)
        # 2 BackSpaces + 3 chars (" ", "h", "i") = 5 press+release pairs = 10 key events
        self.assertEqual(len(events["keys"]), 10)
        # No keycode may ever be evdev 1 (KEY_ESC)
        self.assertTrue(all(kc != 1 for kc, _st in events["keys"]))

    def test_live_subtitles_suppresses_overlay_bubble_when_live_typing_active(self):
        srv = _load_stt_server_module()
        rec = _FakeOnlineRecognizer(words=("PipeWire", "runs", "cleanly", "under", "Omarchy"))
        state = srv._TransducerState(
            model_dir="/fake",
            recognizer_factory=lambda _s: (rec, {"name": "fake-kroko", "supports_hotwords": False}),
            punct_factory=lambda _s: (lambda s: s + "."),
        )
        state.start(eager=False)
        state.load(reason="test")
        httpd = srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), srv._make_transducer_handler(state))
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        th.start()

        r_fd, w_fd = os.pipe()
        tone = array.array("h", (int(5000 * math.sin(2 * math.pi * 1000 * i / 16000)) for i in range(640))).tobytes()
        stop_feed = threading.Event()

        def feed():
            try:
                while not stop_feed.is_set():
                    os.write(w_fd, tone)
                    time.sleep(0.02)
            except OSError:
                pass
            finally:
                try:
                    os.close(w_fd)
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc.terminate.side_effect = stop_feed.set
        fake_proc.wait.return_value = 0

        target = {"address": "0x123", "xwayland": False}
        typed_deltas = []
        typer = fogg.LiveCursorTyper({}, target, key_is_modifier=False)

        try:
            fogg.write("recording", "950")
            cfg = {
                "subtitles": {
                    "enabled": True,
                    "backend": "transducer",
                    "url": f"http://127.0.0.1:{port}/inference",
                    "transducer_chunk_ms": 80,
                    "device": "@DEFAULT_SOURCE@",
                },
            }
            with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc), \
                 mock.patch.object(fogg, "type_text_delta", side_effect=lambda c, t="", backspaces=0, target=None, clear_mods=False: typed_deltas.append((backspaces, t))):
                live = fogg.LiveSubtitles(cfg, "950", mode="dictate", on_partial=typer.feed)
                self.assertTrue(live.start())
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline and not typed_deltas:
                    time.sleep(0.02)
                final_text = live.finalize()

            # Words were streamed straight to cursor deltas, and floating Spark bubble stayed suppressed
            self.assertTrue(typed_deltas)
            self.assertEqual(typed_deltas[0][0], 0)
            self.assertTrue(typer.emitted.startswith("PipeWire"))
            non_empty_partials = [m["text"] for m in self.overlay_srv.messages if m.get("state") == "partial" and m.get("text")]
            self.assertEqual(non_empty_partials, [])
            self.assertEqual(final_text, "PipeWire runs cleanly under Omarchy.")
        finally:
            stop_feed.set()
            feeder.join(timeout=1.0)
            httpd.shutdown()
            httpd.server_close()
            state.stop()


if __name__ == "__main__":
    unittest.main()
