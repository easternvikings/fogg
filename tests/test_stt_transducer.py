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
        self.assertEqual(shipped["subtitles"]["transducer_final_model"], "off")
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
            self.assertEqual(fogg.resolve_transducer_final_dir("", dirs=(td,)), "")
            self.assertEqual(fogg.resolve_transducer_final_dir(None, dirs=(td,)), "")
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

    def _make_state(self, *, auth_token="", idle_unload_s=0.0, two_pass=False, stream_ttl_s=60.0,
                    keep_primary_resident=None, final_text="PipeWire runs cleanly under Omarchy?"):
        rec = _FakeOnlineRecognizer()
        tokens = {"\u2581Om", "arch", "y", "\u2581F", "ogg", "\u2581Pipe", "Wire", "\u2581Way", "land"}
        load_count = {"n": 0, "final_n": 0}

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

        final_rec = _FakeOfflineRecognizer(text=final_text) if two_pass else None

        def final_factory(_st):
            load_count["final_n"] += 1
            return final_rec

        state = self.srv._TransducerState(
            model_dir="/fake/model",
            auth_token=auth_token,
            idle_unload_s=idle_unload_s,
            poll_interval_s=0.03,
            stream_ttl_s=stream_ttl_s,
            keep_primary_resident=keep_primary_resident,
            recognizer_factory=rec_factory,
            punct_factory=punct_factory,
            final_recognizer_factory=final_factory if two_pass else None,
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
        # Non-resident (e.g. GPU) mode performs full idle unload to standby and reloads cleanly.
        state, rec, final_rec, load_count = self._make_state(
            idle_unload_s=0.18, two_pass=True, keep_primary_resident=False,
        )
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
            # 2-pass finalizer output replaces raw streaming text on finish AND skips Pass-1 tail flush
            self.assertEqual(final, "PipeWire runs cleanly under Omarchy?")
            self.assertEqual(final_rec.calls, 1)
            self.assertFalse(rec.created_streams[0].finished, "Pass-1 flush must be skipped when 2-pass succeeds")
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

    def test_cpu_resident_keeps_kroko_warm_and_unloads_only_finalizer(self):
        # 1. Single-pass CPU Kroko stays resident across idle timeout (0 ms cold start).
        state_1p, _, _, lc1 = self._make_state(idle_unload_s=0.12, two_pass=False)
        try:
            time.sleep(0.28)
            h1 = state_1p.health()
            self.assertEqual(h1["state"], "ready")
            self.assertTrue(h1["loaded"])
            self.assertEqual(lc1["n"], 1)
            # Manual unload still unloads on explicit request
            u = state_1p.unload_now(reason="manual")
            self.assertTrue(u["unloaded"])
            self.assertEqual(state_1p.health()["state"], "standby")
        finally:
            state_1p.stop()

        # 2. 2-pass CPU mode unloads ONLY _final_recognizer on idle while keeping Kroko hot.
        state_2p, _, final_rec, lc2 = self._make_state(idle_unload_s=0.12, two_pass=True)
        try:
            # Wait for initial background finalizer load
            state_2p._wait_final_ready(timeout_s=2.0)
            self.assertTrue(state_2p.health()["final_loaded"])
            self.assertEqual(lc2["final_n"], 1)

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if not state_2p.health()["final_loaded"]:
                    break
                time.sleep(0.03)
            h_idle = state_2p.health()
            self.assertEqual(h_idle["state"], "ready")
            self.assertTrue(h_idle["loaded"], "CPU Kroko primary model must remain resident")
            self.assertFalse(h_idle["final_loaded"], "Heavy 2-pass finalizer should idle-unload")

            # Next stream reloads ONLY the 2-pass finalizer without reloading Kroko
            meta = state_2p.create_stream(sample_rate=16000)
            res = state_2p.finish_stream(meta["stream_id"], b"\x01\x02" * 2560)
            self.assertEqual(res["text"], "PipeWire runs cleanly under Omarchy?")
            self.assertEqual(lc2["n"], 1)
            self.assertEqual(lc2["final_n"], 2)
            self.assertEqual(final_rec.calls, 1)
        finally:
            state_2p.stop()

    def test_kroko_dynamic_tail_pad_recovers_short_and_boundary_utterances(self):
        """Simulate Kroko Zipformer's 1.44s first-decode / 1.28s step chunk cadence."""
        class _FakeKrokoRecognizer:
            FIRST_CHUNK = 23040   # 1.44 s @ 16 kHz (128 frames + 16 pad)
            STEP_CHUNK = 20480    # 1.28 s @ 16 kHz (128 frames)

            def __init__(self, speech_samples, first_text, full_text):
                self.speech_samples = speech_samples
                self.first_text = first_text
                self.full_text = full_text
                self.decodes = 0
                self.decoded_to = {}

            def create_stream(self, hotwords=None):
                st = _FakeOnlineStream(hotwords=hotwords or "")
                self.decoded_to[id(st)] = 0
                return st

            def _next_boundary(self, decoded):
                return self.FIRST_CHUNK if decoded == 0 else decoded + self.STEP_CHUNK

            def is_ready(self, stream):
                return stream.total_samples >= self._next_boundary(self.decoded_to[id(stream)])

            def decode_stream(self, stream):
                self.decodes += 1
                self.decoded_to[id(stream)] = self._next_boundary(self.decoded_to[id(stream)])

            def get_result(self, stream):
                d = self.decoded_to[id(stream)]
                if d == 0:
                    return ""
                # Full text is emitted once the stream has decoded past speech + 0.16s lookahead
                if d >= self.speech_samples + 2560:
                    return self.full_text
                return self.first_text

        # Case 1: 0.48s short clip ("you are good") — previously dropped to "" under fixed 0.90s pad!
        short_n = int(0.48 * 16000)
        rec_short = _FakeKrokoRecognizer(short_n, "", "you are good")
        st_short = self.srv._TransducerState(
            model_dir="/fake/kroko",
            recognizer_factory=lambda _s: (rec_short, {"name": "kroko", "supports_hotwords": False}),
            punct_factory=lambda _s: (lambda s: s.capitalize() + "."),
        )
        st_short.load(reason="test")
        sid = st_short.create_stream(sample_rate=16000)["stream_id"]
        st_short.feed_chunk(sid, b"\x10\x04" * short_n)
        self.assertEqual(rec_short.decodes, 0)
        res_short = st_short.finish_stream(sid, b"")
        self.assertEqual(rec_short.decodes, 1, "Dynamic pad must trigger exact 1 decode for 0.48s clip")
        self.assertEqual(res_short["text"], "You are good.")

        # Case 2: 1.45s boundary clip — decode #1 ran at 1.44s leaving 0.01s + final word "check".
        # Fixed 0.90s pad failed to reach 1.44+1.28=2.72s and dropped "check"; dynamic pad recovers it!
        b_n = int(1.45 * 16000)
        rec_bound = _FakeKrokoRecognizer(b_n, "Prep your gear for a sound", "Prep your gear for a sound check")
        st_bound = self.srv._TransducerState(
            model_dir="/fake/kroko",
            recognizer_factory=lambda _s: (rec_bound, {"name": "kroko", "supports_hotwords": False}),
            punct_factory=lambda _s: (lambda s: s.capitalize() + "."),
        )
        st_bound.load(reason="test")
        sid2 = st_bound.create_stream(sample_rate=16000)["stream_id"]
        partial = st_bound.feed_chunk(sid2, b"\x10\x04" * b_n)["text"]
        self.assertEqual(partial, "Prep your gear for a sound")
        self.assertEqual(rec_bound.decodes, 1)
        res_bound = st_bound.finish_stream(sid2, b"")
        self.assertEqual(rec_bound.decodes, 2, "Must run exact 1 final flush decode across 1.28s boundary")
        self.assertEqual(res_bound["text"], "Prep your gear for a sound check.")

        # Case 3: 1.20s clip (0.24s shy of 1.44s) — stops at 0.32s min pad, exact 1 decode (no double decode).
        mid_n = int(1.20 * 16000)
        rec_mid = _FakeKrokoRecognizer(mid_n, "", "Quick test")
        st_mid = self.srv._TransducerState(
            model_dir="/fake/kroko",
            recognizer_factory=lambda _s: (rec_mid, {"name": "kroko", "supports_hotwords": False}),
            punct_factory=lambda _s: (lambda s: s + "."),
        )
        st_mid.load(reason="test")
        sid3 = st_mid.create_stream(sample_rate=16000)["stream_id"]
        st_mid.feed_chunk(sid3, b"\x10\x04" * mid_n)
        res_mid = st_mid.finish_stream(sid3, b"")
        self.assertEqual(rec_mid.decodes, 1, "Must stop padding once is_ready() fires once")
        self.assertEqual(res_mid["text"], "Quick test.")

    def test_two_pass_skips_silence_falls_back_when_empty_and_lazy_loads_finalizer(self):
        # 1. Pure silence skips 2-pass finalizer completely (0 calls, instant empty return).
        state_s, rec_s, final_s, _ = self._make_state(two_pass=True)
        try:
            state_s._wait_final_ready(timeout_s=2.0)
            sid = state_s.create_stream(sample_rate=16000)["stream_id"]
            res = state_s.finish_stream(sid, b"\x00\x00" * 4800)
            self.assertEqual(res["text"], "")
            self.assertEqual(final_s.calls, 0)
            self.assertFalse(res["two_pass"])
        finally:
            state_s.stop()

        # 2. When 2-pass returns empty on real speech, falls back to Pass-1 flush + OnlinePunct.
        state_fb, rec_fb, final_fb, _ = self._make_state(two_pass=True, final_text="")
        try:
            state_fb._wait_final_ready(timeout_s=2.0)
            sid = state_fb.create_stream(sample_rate=16000)["stream_id"]
            res = state_fb.finish_stream(sid, b"\x01\x02" * 2560)
            self.assertEqual(final_fb.calls, 1)
            self.assertFalse(res["two_pass"])
            self.assertTrue(rec_fb.created_streams[0].finished)
            self.assertEqual(res["text"], "Pipewire runs cleanly under Omarchy.")
        finally:
            state_fb.stop()

        # 3. Lazy background finalizer load: load() returns ready BEFORE slow finalizer completes.
        release_final = threading.Event()
        final_lazy = _FakeOfflineRecognizer(text="Lazy final ready.")

        def slow_final(_st):
            release_final.wait(timeout=2.0)
            return final_lazy

        state_l = self.srv._TransducerState(
            model_dir="/fake/kroko",
            recognizer_factory=lambda _s: (_FakeOnlineRecognizer(), {"name": "kroko", "supports_hotwords": False}),
            final_recognizer_factory=slow_final,
        )
        try:
            t0 = time.monotonic()
            state_l.load(reason="test")
            self.assertLess(time.monotonic() - t0, 0.5, "load() must not block on slow 2-pass finalizer")
            h = state_l.health()
            self.assertTrue(h["loaded"])
            self.assertTrue(h["two_pass"])
            self.assertFalse(h["final_loaded"])
            self.assertTrue(h["final_warming"])
            sid = state_l.create_stream(sample_rate=16000)["stream_id"]
            release_final.set()
            res = state_l.finish_stream(sid, b"\x01\x02" * 2560)
            self.assertEqual(res["text"], "Lazy final ready.")
            self.assertTrue(res["two_pass"])
        finally:
            release_final.set()
            state_l.stop()

    def test_stt_proxy_keep_alive_and_local_http_client_reuse(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class _FakeChild(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, fmt, *args):
                return
            def do_GET(self):
                raw = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(n)
                raw = b'{"text":"hello keepalive"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        child = HTTPServer(("127.0.0.1", 0), _FakeChild)
        child_port = child.server_address[1]
        threading.Thread(target=child.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()

        class _FakeProc:
            pid = 99999
            def poll(self):
                return None
            def terminate(self):
                pass
            def wait(self, timeout=None):
                return 0

        sup = self.srv.WhisperServerSupervisor(
            ["whisper-server", "-m", "fake.bin"],
            idle_unload_s=0.0,
            spawn_fn=lambda _argv: (_FakeProc(), child_port),
            health_fn=lambda _p: True,
        )
        sup.start(eager=True)
        proxy_handler_cls = self.srv._make_proxy_handler(sup)
        client_ports = []

        class _TrackingProxy(proxy_handler_cls):
            def setup(self):
                super().setup()
                client_ports.append(self.client_address[1])

        proxy = self.srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), _TrackingProxy)
        proxy_port = proxy.server_address[1]
        threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{proxy_port}/inference"
            http_client = fogg._LocalHTTPClient(url, timeout=3.0)
            try:
                t1 = fogg.whisper_infer_url(url, b"\x01\x02" * 800, http_conn=http_client)
                t2 = fogg.whisper_infer_url(url, b"\x01\x02" * 800, http_conn=http_client)
            finally:
                http_client.close()
            self.assertEqual(t1, "hello keepalive")
            self.assertEqual(t2, "hello keepalive")
            self.assertEqual(len(client_ports), 1, "Two consecutive Whisper polls must reuse one keep-alive socket")
        finally:
            proxy.shutdown()
            proxy.server_close()
            sup.stop()
            child.shutdown()
            child.server_close()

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
        self.assertEqual(states[3], {"state": "done", "mode": "dictate", "kind": "lock", "text": "", "hold": fogg.DICTATE_LOCK_IN_MS})
        self.assertEqual(fogg.DICTATE_LOCK_IN_MS, 280)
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
                    "readonly property bool polishing:", 'm.kind === "polish"',
                    "if (isLock && caption.length === 0)", "root.polishing"):
            self.assertIn(sym, qml)
        self.assertNotIn("lockFlashAnim", qml)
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

    def test_on_partial_false_triggers_dynamic_bubble_fallback_on_shared_spark(self):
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
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()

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

        calls = []

        def failing_on_partial(text, settled=False):
            calls.append(text)
            return len(calls) == 1  # Succeeds once, then returns False mid-stream!

        shared_spark = fogg.Spark()
        try:
            fogg.write("recording", "951")
            cfg = {"subtitles": {
                "enabled": True, "backend": "transducer",
                "url": f"http://127.0.0.1:{port}/inference",
                "transducer_chunk_ms": 80, "device": "@DEFAULT_SOURCE@",
            }}
            with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc):
                live = fogg.LiveSubtitles(
                    cfg, "951", emit_partials=False, mode="dictate",
                    on_partial=failing_on_partial, spark=shared_spark,
                    endpoint=f"http://127.0.0.1:{port}/inference", streaming=True, loaded=True,
                )
                self.assertTrue(live.start())
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    if any(m.get("state") == "partial" and m.get("text") for m in self.overlay_srv.messages):
                        break
                    time.sleep(0.02)
                live.finalize()

            self.assertGreaterEqual(len(calls), 2)
            partials = [m for m in self.overlay_srv.messages if m.get("state") == "partial" and m.get("text")]
            self.assertTrue(partials, "Returning False from on_partial must dynamically enable bubble partials")
            self.assertEqual(partials[0].get("mode"), "dictate")
            # Shared Spark socket must NOT be closed by LiveSubtitles
            self.assertIsNotNone(shared_spark.sock)
        finally:
            shared_spark.close()
            stop_feed.set()
            feeder.join(timeout=1.0)
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_pipeline_fast_paths_endpoint_info_warming_cb_eof_drain_noise_guard_and_aec_norm(self):
        # 1. subtitles_endpoint_info() and transducer subtitles_settings() NEVER invoke detect_gpu_info()
        cfg_t = {"subtitles": {"backend": "transducer", "url": "http://127.0.0.1:9992/inference"}}
        stream_standby = {
            "_http_status": 200, "status": "ok", "service": "fogg-stt",
            "backend": "sherpa-onnx", "streaming": True, "loaded": False,
        }
        with mock.patch.object(fogg, "detect_gpu_info", side_effect=AssertionError("must not probe GPU")), \
             mock.patch.object(fogg, "_stt_http_health_info", return_value=stream_standby):
            ss = fogg.subtitles_settings(cfg_t)
            self.assertFalse(ss["gpu_ready"])
            self.assertEqual(ss["transducer_final_model"], "")
            info = fogg.subtitles_endpoint_info(cfg_t)
            self.assertEqual(info, {"endpoint": "http://127.0.0.1:9992/inference", "streaming": True, "loaded": False})

        # 2. LiveSubtitles reuses passed endpoint/streaming without re-probing, emits warming_cb(True/False),
        #    passes >=12s timeout to client.start(), and cleanly drains trailing pipe bytes before EOF.
        srv = _load_stt_server_module()
        received_bytes = []

        class _ByteCountingRec(_FakeOnlineRecognizer):
            def create_stream(self, hotwords=None):
                st = super().create_stream(hotwords=hotwords)
                return st

        rec = _ByteCountingRec(words=("Final", "syllable", "saved"))
        state = srv._TransducerState(
            model_dir="/fake",
            recognizer_factory=lambda _s: (rec, {"name": "kroko", "supports_hotwords": False}),
            punct_factory=lambda _s: (lambda s: s + "."),
        )
        state.load(reason="test")
        httpd = srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), srv._make_transducer_handler(state))
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()

        r_fd, w_fd = os.pipe()
        quiet_tone = array.array("h", (int(120 * math.sin(2 * math.pi * 800 * i / 16000)) for i in range(320))).tobytes()
        trailing_burst = array.array("h", (int(200 * math.sin(2 * math.pi * 800 * i / 16000)) for i in range(640))).tobytes()

        def on_terminate():
            # Simulate parec flushing its final buffered bytes right before closing pipe on SIGTERM
            try:
                os.write(w_fd, trailing_burst)
                os.close(w_fd)
            except OSError:
                pass

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc.terminate.side_effect = on_terminate
        fake_proc.wait.return_value = 0

        warming_events = []
        start_timeouts = []
        orig_start = fogg.TransducerStreamClient.start

        def spy_start(self_c, *a, **kw):
            start_timeouts.append(kw.get("timeout"))
            return orig_start(self_c, *a, **kw)

        try:
            fogg.write("recording", "952")
            ep_url = f"http://127.0.0.1:{port}/inference"
            cfg = {"subtitles": {"backend": "transducer", "transducer_chunk_ms": 80, "device": fogg.AEC_SOURCE}}
            with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc), \
                 mock.patch.object(fogg, "subtitles_endpoint_info", side_effect=AssertionError("must reuse endpoint")), \
                 mock.patch.object(fogg, "_endpoint_health_info", side_effect=AssertionError("must not re-probe health")), \
                 mock.patch.object(fogg.TransducerStreamClient, "start", spy_start):
                live = fogg.LiveSubtitles(
                    cfg, "952", emit_partials=False, mode="dictate",
                    endpoint=ep_url, streaming=True, loaded=False,
                    warming_cb=warming_events.append,
                )
                self.assertTrue(live.start())
                for _ in range(5):
                    os.write(w_fd, quiet_tone)
                time.sleep(0.08)
                final_txt = live.finalize()

            self.assertEqual(warming_events, [True, False])
            self.assertTrue(start_timeouts and start_timeouts[0] >= 12.0)
            self.assertEqual(final_txt, "Final syllable saved.")
            # Verify all 5*640 + 1280 = 4480 bytes were drained (trailing burst after terminate wasn't dropped!)
            self.assertEqual(live._total_bytes, len(quiet_tone) * 5 + len(trailing_burst))
            # Verify quiet AEC streaming audio was smoothly amplified without clipping
            boosted = live._normalize_stream_chunk(quiet_tone)
            in_arr = array.array("h"); in_arr.frombytes(quiet_tone)
            out_arr = array.array("h"); out_arr.frombytes(boosted)
            self.assertGreater(max(abs(x) for x in out_arr), max(abs(x) for x in in_arr) * 4)
            self.assertLessEqual(max(abs(x) for x in out_arr), 32767)
            # Dead silence stays un-amplified
            zeros = b"\x00\x00" * 320
            self.assertEqual(live._normalize_stream_chunk(zeros), zeros)
        finally:
            try:
                os.close(w_fd)
            except OSError:
                pass
            httpd.shutdown()
            httpd.server_close()
            state.stop()

        # 3. Initial earcon transient guard in _chunk_is_loud()
        live_g = fogg.LiveSubtitles({"subtitles": {"backend": "transducer"}}, "953")
        live_g._use_norm = False
        # Opening 20ms earcon bleed spike (rms=0.02) must NOT inflate noise_floor above 0.004
        live_g._chunk_is_loud(0.02)
        self.assertLessEqual(live_g._noise_floor, 0.004)
        # Quiet room frame drops floor further, then soft speech (0.006) is cleanly detected as loud
        live_g._chunk_is_loud(0.001)
        self.assertTrue(live_g._chunk_is_loud(0.006))

        # 4. aec_device fast-skips pactl when 99-fogg-echo-cancel.conf is absent
        with tempfile.TemporaryDirectory() as empty_cfg:
            with mock.patch("subprocess.run", side_effect=AssertionError("must not spawn pactl without AEC conf")):
                self.assertEqual(fogg.aec_device(config_home=empty_cfg), "@DEFAULT_SOURCE@")
            pw_dir = os.path.join(empty_cfg, "pipewire", "pipewire.conf.d")
            os.makedirs(pw_dir)
            open(os.path.join(pw_dir, fogg.AEC_CONF_NAME), "w").close()
            fake_r = types.SimpleNamespace(stdout=f"42\t{fogg.AEC_SOURCE}\tPipeWire\n")
            with mock.patch("subprocess.run", return_value=fake_r) as m_run:
                self.assertEqual(fogg.aec_device(config_home=empty_cfg), fogg.AEC_SOURCE)
                m_run.assert_called_once()

        # 5. _fogg_is_hot_keypress includes _dictate_worker, and _active_orb_tour_state skips import when absent
        self.assertTrue(fogg._fogg_is_hot_keypress(["_dictate_worker", "12345"]))
        self.assertFalse(fogg._fogg_is_hot_keypress(["_dictate_worker"]))
        with mock.patch.object(fogg, "setup_wizard_ipc", side_effect=AssertionError("must not import wizard")):
            self.assertIsNone(fogg._active_orb_tour_state())

        # 6. wake_whisper_url reuses CPU transducer socket even when idle_unload_s > 0
        cfg_wake = {"speech": {"idle_unload_s": 300}, "subtitles": {"backend": "transducer"}}
        with mock.patch.object(fogg, "_tcp_open", return_value=False), \
             mock.patch.object(fogg, "_stt_transducer_healthy", return_value=True):
            self.assertEqual(fogg.wake_whisper_url(cfg_wake, {"reuse_stt": True}), fogg.stt_transducer_endpoint_url())


class TestM1HardeningAndTransducerAlignment(unittest.TestCase):
    """Offline regression tests for M1 SHA-256 verification, tar.bz2 hardening, uninstall, and auto alignment."""

    @staticmethod
    def _make_tar_bz2(entries):
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
            for item in entries:
                name = item["name"]
                kind = item.get("type", tarfile.REGTYPE)
                ti = tarfile.TarInfo(name)
                ti.type = kind
                ti.mode = item.get("mode", 0o755 if kind == tarfile.DIRTYPE else 0o644)
                if kind == tarfile.REGTYPE:
                    data = item.get("data", b"ok")
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))
                else:
                    if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                        ti.linkname = item.get("linkname", "/etc/passwd")
                    elif kind in (tarfile.CHRTYPE, tarfile.BLKTYPE):
                        ti.devmajor = 1
                        ti.devminor = 3
                    tf.addfile(ti)
        return buf.getvalue()

    @staticmethod
    def _mock_urlopen_bytes(payload):
        import io

        class _FakeResp(io.BytesIO):
            headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()
                return False

        return mock.patch("urllib.request.urlopen", side_effect=lambda *a, **kw: _FakeResp(payload))

    def test_download_file_sha256_pass_mismatch_and_empty_cleanup(self):
        import hashlib

        payload = b"fogg-model-bytes-123456"
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "model.bin")
            with self._mock_urlopen_bytes(payload):
                fogg._download_file("https://example.invalid/model.bin", dest, label="test-model", sha256=digest.upper())
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), payload)
            self.assertFalse(os.path.lexists(dest + ".part"))

            bad_dest = os.path.join(td, "bad.bin")
            with self._mock_urlopen_bytes(payload):
                with self.assertRaises(fogg.Problem) as ctx:
                    fogg._download_file("https://example.invalid/bad.bin", bad_dest, label="bad-model", sha256="0" * 64)
            self.assertIn("Checksum mismatch", str(ctx.exception))
            self.assertFalse(os.path.lexists(bad_dest))
            self.assertFalse(os.path.lexists(bad_dest + ".part"))

            empty_dest = os.path.join(td, "empty.bin")
            with self._mock_urlopen_bytes(b""):
                with self.assertRaises(fogg.Problem) as ctx_empty:
                    fogg._download_file("https://example.invalid/empty.bin", empty_dest, label="empty-model", sha256=digest)
            self.assertIn("empty", str(ctx_empty.exception).lower())
            self.assertFalse(os.path.lexists(empty_dest))
            self.assertFalse(os.path.lexists(empty_dest + ".part"))

    def test_download_and_extract_tar_bz2_hardening_and_dot_slash_layout(self):
        import hashlib
        import tarfile

        # 1. Standard layout + SHA-256 verification + atomic staging cleanup
        exp_dir = "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06"
        good_archive = self._make_tar_bz2([
            {"name": exp_dir, "type": tarfile.DIRTYPE},
            {"name": f"{exp_dir}/encoder.onnx", "data": b"enc-bytes"},
            {"name": f"{exp_dir}/tokens.txt", "data": b"tok\n"},
        ])
        good_sha = hashlib.sha256(good_archive).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            with self._mock_urlopen_bytes(good_archive):
                out_dir = fogg._download_and_extract_tar_bz2(
                    "https://example.invalid/kroko.tar.bz2", td, exp_dir, sha256=good_sha
                )
            self.assertEqual(out_dir, os.path.join(td, exp_dir))
            self.assertTrue(os.path.isfile(os.path.join(out_dir, "encoder.onnx")))
            self.assertEqual(os.listdir(td), [exp_dir])

        # 2. Leading "./" layout (OnlinePunctuation release archive)
        punct_dir = "sherpa-onnx-online-punct-en-2024-08-06"
        punct_archive = self._make_tar_bz2([
            {"name": f"./{punct_dir}", "type": tarfile.DIRTYPE},
            {"name": f"./{punct_dir}/model.int8.onnx", "data": b"punct-bytes"},
            {"name": f"./{punct_dir}/bpe.vocab", "data": b"a\n"},
        ])
        punct_sha = hashlib.sha256(punct_archive).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            with self._mock_urlopen_bytes(punct_archive):
                out_punct = fogg._download_and_extract_tar_bz2(
                    "https://example.invalid/punct.tar.bz2", td, punct_dir, sha256=punct_sha
                )
            self.assertTrue(os.path.isfile(os.path.join(out_punct, "model.int8.onnx")))
            self.assertEqual(os.listdir(td), [punct_dir])

        # 3. SHA-256 mismatch leaves dest_parent completely clean
        with tempfile.TemporaryDirectory() as td:
            with self._mock_urlopen_bytes(good_archive):
                with self.assertRaises(fogg.Problem):
                    fogg._download_and_extract_tar_bz2(
                        "https://example.invalid/kroko.tar.bz2", td, exp_dir, sha256="f" * 64
                    )
            self.assertEqual(os.listdir(td), [])

        # 4. Reject symlinks, hardlinks, devices, FIFOs, traversal, absolute/backslash/outside paths, special modes,
        #    and ensure partial staging cleanup leaves dest_parent empty.
        bad_cases = [
            ("symlink", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/ok.txt", "data": b"1"}, {"name": f"{exp_dir}/link", "type": tarfile.SYMTYPE, "linkname": "/etc/passwd"}]),
            ("hardlink", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/hard", "type": tarfile.LNKTYPE, "linkname": f"{exp_dir}/ok.txt"}]),
            ("chrdev", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/dev", "type": tarfile.CHRTYPE}]),
            ("blkdev", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/blk", "type": tarfile.BLKTYPE}]),
            ("fifo", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/pipe", "type": tarfile.FIFOTYPE}]),
            ("dotdot", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/../evil.txt", "data": b"x"}]),
            ("abs_path", [{"name": f"/{exp_dir}/evil.txt", "data": b"x"}]),
            ("backslash", [{"name": f"{exp_dir}\\evil.txt", "data": b"x"}]),
            ("outside_dir", [{"name": "other-dir/evil.txt", "data": b"x"}]),
            ("bare_file", [{"name": "evil.txt", "data": b"x"}]),
            ("setuid", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/bin", "data": b"x", "mode": 0o4755}]),
            ("setgid", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/bin", "data": b"x", "mode": 0o2755}]),
            ("sticky", [{"name": exp_dir, "type": tarfile.DIRTYPE}, {"name": f"{exp_dir}/bin", "data": b"x", "mode": 0o1755}]),
        ]
        for label, entries in bad_cases:
            raw_archive = self._make_tar_bz2(entries)
            with tempfile.TemporaryDirectory() as td:
                with self._mock_urlopen_bytes(raw_archive):
                    with self.assertRaises(fogg.Problem, msg=f"expected rejection for {label}"):
                        fogg._download_and_extract_tar_bz2(
                            f"https://example.invalid/{label}.tar.bz2", td, exp_dir
                        )
                self.assertEqual(os.listdir(td), [], f"leftover staging artifacts for {label}: {os.listdir(td)}")

        # 5. URL basename matching expected_dir_name must not collide with extracted directory
        with tempfile.TemporaryDirectory() as td:
            with self._mock_urlopen_bytes(good_archive):
                out_same = fogg._download_and_extract_tar_bz2(
                    f"https://example.invalid/{exp_dir}", td, exp_dir, sha256=good_sha
                )
            self.assertEqual(out_same, os.path.join(td, exp_dir))
            self.assertTrue(os.path.isfile(os.path.join(out_same, "encoder.onnx")))
            self.assertEqual(os.listdir(td), [exp_dir])

        # 6. Corrupt/truncated tar.bz2 (even with matching SHA-256) raises Problem and leaves dest_parent clean
        corrupt_bz = b"BZh91AY&SY-truncated-corrupt-stream"
        corrupt_sha = hashlib.sha256(corrupt_bz).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            with self._mock_urlopen_bytes(corrupt_bz):
                with self.assertRaises(fogg.Problem):
                    fogg._download_and_extract_tar_bz2(
                        "https://example.invalid/corrupt.tar.bz2", td, exp_dir, sha256=corrupt_sha
                    )
            self.assertEqual(os.listdir(td), [])

    def test_install_transducer_stt_passes_pinned_sha256_digests(self):
        for digest in (
            fogg.STT_TRANSDUCER_DEFAULT_SHA256,
            fogg.STT_TRANSDUCER_PUNCT_SHA256,
            fogg.STT_TRANSDUCER_FINAL_SHA256,
        ):
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

        with tempfile.TemporaryDirectory() as td:
            py_fake = os.path.join(td, "stt-transducer-venv", "bin", "python")
            os.makedirs(os.path.dirname(py_fake), exist_ok=True)
            open(py_fake, "w").close()
            calls = []

            def fake_extract(url, dest_parent, expected_dir_name, *, label="", sha256=""):
                calls.append((url, expected_dir_name, sha256))
                out = os.path.join(dest_parent, expected_dir_name)
                os.makedirs(out, exist_ok=True)
                return out

            with mock.patch.object(fogg, "DATA_DIR", td), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value="/usr/bin/uv"), \
                 mock.patch.object(fogg, "_run_userspace_stt_step"), \
                 mock.patch.object(fogg, "resolve_transducer_model_dir", return_value=""), \
                 mock.patch.object(fogg, "resolve_transducer_punct_dir", return_value=""), \
                 mock.patch.object(fogg, "resolve_transducer_final_dir", return_value=""), \
                 mock.patch.object(fogg, "_download_and_extract_tar_bz2", side_effect=fake_extract):
                fogg.install_transducer_stt({"subtitles": {"backend": "transducer", "transducer_final_model": "auto"}}, download_models=True)

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][2], fogg.STT_TRANSDUCER_DEFAULT_SHA256)
        self.assertEqual(calls[1][2], fogg.STT_TRANSDUCER_PUNCT_SHA256)
        self.assertEqual(calls[2][2], fogg.STT_TRANSDUCER_FINAL_SHA256)

    def test_cmd_subtitles_auto_without_whisper_server_uses_transducer_and_hw_summary(self):
        cfg_auto = {"subtitles": {"backend": "auto"}}
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("shutil.which", return_value=None), \
                 mock.patch.object(fogg, "stt_userspace_installed", return_value=False), \
                 mock.patch.object(fogg, "install_transducer_stt", return_value="/tmp/py") as m_it, \
                 mock.patch.object(fogg, "install_stt") as m_iw:
                rc = fogg.cmd_subtitles(cfg_auto, ["install", "--no-start"])
            self.assertEqual(rc, 0)
            m_it.assert_called_once_with(cfg_auto, download_models=True)
            m_iw.assert_not_called()

            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("shutil.which", return_value=None), \
                 mock.patch.object(fogg, "stt_userspace_installed", return_value=False), \
                 mock.patch.object(fogg, "_transducer_ready_to_start", return_value=True), \
                 mock.patch.object(fogg, "start_transducer_stt", return_value="unix:///tmp/stt-transducer.sock") as m_st, \
                 mock.patch.object(fogg, "_stt_server_argv", side_effect=AssertionError("must not invoke whisper argv")):
                rc2 = fogg.cmd_subtitles(cfg_auto, ["start"])
            self.assertEqual(rc2, 0)
            m_st.assert_called_once()

        # _stt_hw_summary avoids GPU probing on transducer and formats 1-pass, 2-pass, live info, and whisper
        with mock.patch.object(fogg, "detect_gpu_vram_mb", side_effect=AssertionError("no GPU probe for transducer")):
            s1 = fogg._stt_hw_summary({
                "backend": "transducer",
                "transducer_model": "/models/kroko-2025",
                "transducer_final_model": "",
                "threads": 4,
            })
            self.assertIn("kroko-2025, streaming Transducer", s1)
            self.assertIn("4 threads", s1)

            s2 = fogg._stt_hw_summary({
                "backend": "transducer",
                "transducer_model": "/models/kroko-2025",
                "transducer_final_model": "/models/parakeet-v2",
                "threads": 4,
            })
            self.assertIn("2-pass kroko-2025 -> parakeet-v2", s2)

            s_live = fogg._stt_hw_summary(
                {"backend": "transducer"},
                info={"streaming": True, "two_pass": False, "model": "kroko-live", "provider": "cpu"},
            )
            self.assertEqual(s_live, "kroko-live, streaming Transducer · CPU")

        with mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
             mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=False):
            s_w = fogg._stt_hw_summary({
                "backend": "whisper",
                "model": "/models/ggml-base.en.bin",
                "model_spec": "auto",
                "gpu": True,
                "threads": 4,
            })
            self.assertEqual(s_w, "ggml-base.en.bin, auto · CPU (4 threads)")

    def test_uninstall_sh_transducer_socket_service_and_purge(self):
        import socketserver
        import subprocess
        from http.server import BaseHTTPRequestHandler

        uninstall_path = os.path.join(HERE, "uninstall.sh")
        self.assertEqual(subprocess.run(["bash", "-n", uninstall_path]).returncode, 0)
        help_res = subprocess.run(["bash", uninstall_path, "-h"], capture_output=True, text=True, check=True)
        self.assertIn("--purge", help_res.stdout)
        with open(uninstall_path, encoding="utf-8") as fh:
            script_txt = fh.read()
        self.assertIn("/run/user/", script_txt)

        def _spawn_unix_stt(sock_path, expected_token):
            hits = []
            stop_evt = threading.Event()

            class _Handler(BaseHTTPRequestHandler):
                def address_string(self):
                    return "unix"

                def log_message(self, *args):
                    pass

                def do_POST(self):
                    auth = self.headers.get("Authorization", "")
                    if self.path == "/shutdown" and auth == f"Bearer {expected_token}":
                        hits.append(auth)
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(b'{"ok":true}')
                        threading.Thread(target=lambda: (srv.shutdown(), stop_evt.set()), daemon=True).start()
                    else:
                        self.send_response(403)
                        self.end_headers()

            class _UnixHTTP(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
                daemon_threads = True

            srv = _UnixHTTP(sock_path, _Handler)
            os.chmod(sock_path, 0o600)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            return srv, hits, stop_evt

        # 1. Valid tokens: both stt.sock and stt-transducer.sock receive authenticated POST /shutdown,
        #    sockets + tokens are unlinked, fogg-voice-install.service is stopped/reset-failed,
        #    and --purge deletes stt-transducer-venv.
        with tempfile.TemporaryDirectory() as td:
            home = os.path.join(td, "home")
            xdg_run = os.path.join(td, "run")
            fogg_run = os.path.join(xdg_run, "fogg")
            bin_dir = os.path.join(td, "bin")
            for d in (home, fogg_run, bin_dir):
                os.makedirs(d, mode=0o700, exist_ok=True)
            trans_venv = os.path.join(home, ".local", "share", "fogg", "stt-transducer-venv")
            os.makedirs(os.path.join(trans_venv, "bin"), exist_ok=True)
            open(os.path.join(trans_venv, "bin", "python"), "w").close()

            sys_log = os.path.join(td, "systemctl.log")
            sys_stub = os.path.join(bin_dir, "systemctl")
            with open(sys_stub, "w", encoding="utf-8") as fh:
                fh.write(f'#!/bin/sh\necho "$*" >> "{sys_log}"\nexit 0\n')
            os.chmod(sys_stub, 0o755)

            sock_w = os.path.join(fogg_run, "stt.sock")
            tok_w = os.path.join(fogg_run, "stt.token")
            sock_t = os.path.join(fogg_run, "stt-transducer.sock")
            tok_t = os.path.join(fogg_run, "stt-transducer.token")
            for p, val in ((tok_w, "tok-whisper"), (tok_t, "tok-transducer")):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(val)
                os.chmod(p, 0o600)

            srv_w, hits_w, evt_w = _spawn_unix_stt(sock_w, "tok-whisper")
            srv_t, hits_t, evt_t = _spawn_unix_stt(sock_t, "tok-transducer")
            try:
                env = {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "HOME": home,
                    "XDG_RUNTIME_DIR": xdg_run,
                }
                res = subprocess.run(["bash", uninstall_path, "--purge"], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertTrue(evt_w.wait(timeout=2.0))
                self.assertTrue(evt_t.wait(timeout=2.0))
                self.assertEqual(hits_w, ["Bearer tok-whisper"])
                self.assertEqual(hits_t, ["Bearer tok-transducer"])
                self.assertFalse(os.path.lexists(sock_w))
                self.assertFalse(os.path.lexists(tok_w))
                self.assertFalse(os.path.lexists(sock_t))
                self.assertFalse(os.path.lexists(tok_t))
                self.assertFalse(os.path.exists(trans_venv))
                with open(sys_log, encoding="utf-8") as fh:
                    scalls = fh.read()
                self.assertIn("--user stop fogg-voice-install.service", scalls)
                self.assertIn("--user reset-failed fogg-voice-install.service", scalls)
            finally:
                srv_w.server_close()
                srv_t.server_close()

        # 2. Fail-closed: wrong token on stt-transducer.token leaves live server + socket + token intact.
        with tempfile.TemporaryDirectory() as td:
            home = os.path.join(td, "home")
            xdg_run = os.path.join(td, "run")
            fogg_run = os.path.join(xdg_run, "fogg")
            bin_dir = os.path.join(td, "bin")
            for d in (home, fogg_run, bin_dir):
                os.makedirs(d, mode=0o700, exist_ok=True)
            sys_stub = os.path.join(bin_dir, "systemctl")
            with open(sys_stub, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(sys_stub, 0o755)
            sock_t = os.path.join(fogg_run, "stt-transducer.sock")
            tok_t = os.path.join(fogg_run, "stt-transducer.token")
            with open(tok_t, "w", encoding="utf-8") as fh:
                fh.write("wrong-token")
            os.chmod(tok_t, 0o600)
            srv_t, hits_t, _ = _spawn_unix_stt(sock_t, "real-token")
            try:
                env = {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "HOME": home,
                    "XDG_RUNTIME_DIR": xdg_run,
                }
                res = subprocess.run(["bash", uninstall_path], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(hits_t, [])
                self.assertTrue(os.path.lexists(sock_t))
                self.assertTrue(os.path.lexists(tok_t))
            finally:
                srv_t.shutdown()
                srv_t.server_close()

        # 3. Non-HTTP garbage from stt.sock (BadStatusLine) does not abort stopping stt-transducer.sock.
        with tempfile.TemporaryDirectory() as td:
            home = os.path.join(td, "home")
            xdg_run = os.path.join(td, "run")
            fogg_run = os.path.join(xdg_run, "fogg")
            bin_dir = os.path.join(td, "bin")
            for d in (home, fogg_run, bin_dir):
                os.makedirs(d, mode=0o700, exist_ok=True)
            sys_stub = os.path.join(bin_dir, "systemctl")
            with open(sys_stub, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(sys_stub, 0o755)
            sock_w = os.path.join(fogg_run, "stt.sock")
            tok_w = os.path.join(fogg_run, "stt.token")
            sock_t = os.path.join(fogg_run, "stt-transducer.sock")
            tok_t = os.path.join(fogg_run, "stt-transducer.token")
            for p, val in ((tok_w, "tok-whisper"), (tok_t, "tok-transducer")):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(val)
                os.chmod(p, 0o600)

            class _GarbageHandler(socketserver.BaseRequestHandler):
                def handle(self):
                    try:
                        self.request.recv(1024)
                        self.request.sendall(b"NOT_HTTP_GARBAGE\r\n\r\n")
                    except OSError:
                        pass

            class _GarbageUnix(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
                daemon_threads = True

            srv_g = _GarbageUnix(sock_w, _GarbageHandler)
            os.chmod(sock_w, 0o600)
            threading.Thread(target=srv_g.serve_forever, daemon=True).start()
            srv_t, hits_t, evt_t = _spawn_unix_stt(sock_t, "tok-transducer")
            try:
                env = {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "HOME": home,
                    "XDG_RUNTIME_DIR": xdg_run,
                }
                res = subprocess.run(["bash", uninstall_path], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertTrue(evt_t.wait(timeout=2.0))
                self.assertEqual(hits_t, ["Bearer tok-transducer"])
                self.assertFalse(os.path.lexists(sock_t))
                self.assertFalse(os.path.lexists(tok_t))
                # Fail-closed: still-listening stt.sock retains socket + token
                self.assertTrue(os.path.lexists(sock_w))
                self.assertTrue(os.path.lexists(tok_w))
            finally:
                srv_g.shutdown()
                srv_g.server_close()
                srv_t.server_close()

        # 4. Embedded newline in stt.token (ValueError from HTTPConnection.putheader) fails closed
        #    without aborting shutdown/cleanup of stt-transducer.{sock,token}.
        with tempfile.TemporaryDirectory() as td:
            home = os.path.join(td, "home")
            xdg_run = os.path.join(td, "run")
            fogg_run = os.path.join(xdg_run, "fogg")
            bin_dir = os.path.join(td, "bin")
            for d in (home, fogg_run, bin_dir):
                os.makedirs(d, mode=0o700, exist_ok=True)
            sys_stub = os.path.join(bin_dir, "systemctl")
            with open(sys_stub, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(sys_stub, 0o755)
            sock_w = os.path.join(fogg_run, "stt.sock")
            tok_w = os.path.join(fogg_run, "stt.token")
            sock_t = os.path.join(fogg_run, "stt-transducer.sock")
            tok_t = os.path.join(fogg_run, "stt-transducer.token")
            for p, val in ((tok_w, "tok1\ntok2\n"), (tok_t, "tok-transducer")):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(val)
                os.chmod(p, 0o600)

            srv_w, hits_w, _ = _spawn_unix_stt(sock_w, "real-whisper-token")
            srv_t, hits_t, evt_t = _spawn_unix_stt(sock_t, "tok-transducer")
            try:
                env = {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "HOME": home,
                    "XDG_RUNTIME_DIR": xdg_run,
                }
                res = subprocess.run(["bash", uninstall_path], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertNotIn("Traceback", res.stderr)
                self.assertNotIn("ValueError", res.stderr)
                self.assertTrue(evt_t.wait(timeout=2.0))
                self.assertEqual(hits_t, ["Bearer tok-transducer"])
                self.assertEqual(hits_w, [])
                self.assertFalse(os.path.lexists(sock_t))
                self.assertFalse(os.path.lexists(tok_t))
                # Fail-closed: still-listening stt.sock retains socket + token
                self.assertTrue(os.path.lexists(sock_w))
                self.assertTrue(os.path.lexists(tok_w))
            finally:
                srv_w.shutdown()
                srv_w.server_close()
                srv_t.server_close()

    def test_transducer_final_model_explicit_path_validation(self):
        with tempfile.TemporaryDirectory() as td:
            kdir = os.path.join(td, "kroko")
            os.makedirs(kdir)
            for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
                open(os.path.join(kdir, name), "wb").close()

            pkdir = os.path.join(td, "parakeet-int8")
            os.makedirs(pkdir)
            for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
                open(os.path.join(pkdir, name), "wb").close()

            missing_final = os.path.join(td, "does_not_exist_parakeet")
            incomplete_final = os.path.join(td, "incomplete_parakeet")
            os.makedirs(incomplete_final)
            open(os.path.join(incomplete_final, "tokens.txt"), "w").close()

            with mock.patch.object(fogg, "stt_transducer_installed", return_value=True), \
                 mock.patch.object(fogg, "stt_transducer_python", return_value=os.path.join(td, "py")), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
                 mock.patch.object(fogg, "voice_health", return_value=None), \
                 mock.patch.object(fogg, "voice_runtime_installed", return_value=False), \
                 mock.patch.object(fogg, "overlay_send", return_value=False), \
                 mock.patch.object(fogg, "_svc_active", return_value=False), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0):
                open(os.path.join(td, "py"), "w").close()
                # Nonexistent final model path -> not ready, exists=False, argv rejects
                cfg_missing = {"subtitles": {"backend": "transducer", "transducer_model": kdir, "transducer_final_model": missing_final}}
                ss_missing = fogg.subtitles_settings(cfg_missing)
                self.assertFalse(fogg._transducer_ready_to_start(ss_missing))
                self.assertFalse(fogg.system_readiness(cfg_missing)["transducer_final_model_exists"])
                with self.assertRaises(fogg.Problem):
                    fogg._transducer_server_argv(cfg_missing)

                # Incomplete final model dir -> not ready, exists=False
                cfg_incomplete = {"subtitles": {"backend": "transducer", "transducer_model": kdir, "transducer_final_model": incomplete_final}}
                ss_incomplete = fogg.subtitles_settings(cfg_incomplete)
                self.assertFalse(fogg._transducer_ready_to_start(ss_incomplete))
                self.assertFalse(fogg.system_readiness(cfg_incomplete)["transducer_final_model_exists"])

                # "off" -> ready (single-pass), want_final=False, exists=False
                cfg_off = {"subtitles": {"backend": "transducer", "transducer_model": kdir, "transducer_final_model": "off"}}
                ss_off = fogg.subtitles_settings(cfg_off)
                self.assertTrue(fogg._transducer_ready_to_start(ss_off))
                rd_off = fogg.system_readiness(cfg_off)
                self.assertFalse(rd_off["transducer_want_final"])
                self.assertFalse(rd_off["transducer_final_model_exists"])

                # Valid 2-pass Parakeet-TDT INT8 dir -> ready, exists=True
                cfg_ok = {"subtitles": {"backend": "transducer", "transducer_model": kdir, "transducer_final_model": pkdir}}
                ss_ok = fogg.subtitles_settings(cfg_ok)
                self.assertTrue(fogg._transducer_ready_to_start(ss_ok))
                rd_ok = fogg.system_readiness(cfg_ok)
                self.assertTrue(rd_ok["transducer_want_final"])
                self.assertTrue(rd_ok["transducer_final_model_exists"])

    def test_transducer_idle_and_manual_unload_trim_native_heap(self):
        """Idle 2-pass finalizer unload and manual unload must call _trim_native_heap()."""
        stt_srv = _load_stt_server_module()

        class _FakeRec:
            pass

        class _FakeFinal:
            pass

        with mock.patch.object(stt_srv, "_trim_native_heap", wraps=stt_srv._trim_native_heap) as m_trim:
            state = stt_srv._TransducerState(
                "/tmp/fake-kroko",
                final_model_dir="/tmp/fake-parakeet",
                provider="cpu",
                idle_unload_s=0.06,
                poll_interval_s=0.02,
                keep_primary_resident=True,
                recognizer_factory=lambda _s: (_FakeRec(), {"name": "fake-kroko", "supports_hotwords": False}),
                final_recognizer_factory=lambda _s: _FakeFinal(),
            )
            state.start(eager=True)
            try:
                # Wait for initial primary + 2-pass finalizer load, then idle finalizer unload.
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if m_trim.call_count >= 1 and state._final_recognizer is None and state._recognizer is not None:
                        break
                    time.sleep(0.02)
                self.assertGreaterEqual(m_trim.call_count, 1)
                self.assertIsNone(state._final_recognizer)
                self.assertIsNotNone(state._recognizer)

                # Manual full unload also trims native heap.
                before = m_trim.call_count
                res = state.unload_now(reason="test")
                self.assertTrue(res["unloaded"])
                self.assertGreater(m_trim.call_count, before)
            finally:
                state.stop()


if __name__ == "__main__":
    unittest.main()
