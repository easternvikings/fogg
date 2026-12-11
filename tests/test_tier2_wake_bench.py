#!/usr/bin/env python3
"""Offline unit tests for Tier 2 Wake-Word/Talkback streaming, background poller,
early fast-path endpointing, and extended `tests/bench.py` offline/arena suites."""

import array
import http.server
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import (  # noqa: E402
    FakeOverlayServer,
    HERE,
    fogg,
)


def _tone_frames(n_frames, amp, freq_hz=800.0):
    total = int(n_frames) * fogg.FRAME
    return array.array(
        "h",
        (int(amp * math.sin(2.0 * math.pi * freq_hz * i / fogg.RATE)) for i in range(total)),
    ).tobytes()


class _FakeTransducerHTTPServer:
    """In-process loopback HTTP/1.1 keep-alive server implementing Fogg's STT endpoints:
    `/health`, `/inference`, `/stream/start`, `/stream/chunk`, `/stream/finish`, `/stream/cancel`.
    """

    def __init__(
        self,
        *,
        streaming=True,
        inference_texts=None,
        chunk_text_fn=None,
        finish_texts=None,
        fail_start_after=None,
        fail_chunk=False,
        fail_finish=False,
    ):
        self.streaming = bool(streaming)
        self._inference_iter = iter(inference_texts or [])
        self._chunk_text_fn = chunk_text_fn
        self._finish_iter = iter(finish_texts or [])
        self.fail_start_after = fail_start_after
        self.fail_chunk = bool(fail_chunk)
        self.fail_finish = bool(fail_finish)
        self.lock = threading.Lock()
        self.stream_starts = 0
        self.stream_chunks = []
        self.stream_finishes = []
        self.stream_cancels = 0
        self.inference_calls = 0
        self.active_streams = {}
        self._next_id = 0

        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _send_json(self, code, payload, close=False):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if close:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                else:
                    self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                p = urllib.parse.urlsplit(self.path).path
                if p == "/health":
                    self._send_json(
                        200,
                        {"service": "fogg-stt", "status": "ok", "streaming": parent.streaming, "loaded": True, "provider": "cpu"},
                        close=True,
                    )
                    return
                self._send_json(404, {"error": "not found"}, close=True)

            def do_POST(self):
                clen = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(clen) if clen > 0 else b""
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)
                sid = (qs.get("id") or [""])[0]

                if path == "/inference":
                    with parent.lock:
                        parent.inference_calls += 1
                        txt = next(parent._inference_iter, "")
                    self._send_json(200, {"text": txt}, close=True)
                    return

                if path == "/stream/start":
                    with parent.lock:
                        if parent.fail_start_after is not None and parent.stream_starts >= parent.fail_start_after:
                            self._send_json(500, {"error": "injected start failure"}, close=True)
                            return
                        parent.stream_starts += 1
                        parent._next_id += 1
                        new_sid = f"s-{parent._next_id}"
                        parent.active_streams[new_sid] = bytearray()
                    self._send_json(200, {"stream_id": new_sid, "hotwords_active": True, "two_pass": False})
                    return

                if path == "/stream/chunk":
                    with parent.lock:
                        if parent.fail_chunk:
                            self._send_json(500, {"error": "injected chunk failure"}, close=True)
                            return
                        buf = parent.active_streams.get(sid)
                        if buf is None:
                            self._send_json(404, {"error": "unknown stream"}, close=True)
                            return
                        buf.extend(body)
                        total_bytes = len(buf)
                        parent.stream_chunks.append((sid, len(body)))
                        fn = parent._chunk_text_fn
                    txt = fn(sid, total_bytes) if callable(fn) else ""
                    self._send_json(200, {"text": txt})
                    return

                if path == "/stream/finish":
                    with parent.lock:
                        buf = parent.active_streams.pop(sid, bytearray())
                        buf.extend(body)
                        total_bytes = len(buf)
                        if parent.fail_finish:
                            self._send_json(500, {"error": "injected finish failure"}, close=True)
                            return
                        parent.stream_finishes.append((sid, total_bytes))
                        txt = next(parent._finish_iter, "")
                    self._send_json(200, {"text": txt}, close=True)
                    return

                if path == "/stream/cancel":
                    with parent.lock:
                        parent.active_streams.pop(sid, None)
                        parent.stream_cancels += 1
                    self._send_json(200, {"cancelled": True}, close=True)
                    return

                self._send_json(404, {"error": "unknown path"}, close=True)

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/inference"
        self._thread = threading.Thread(target=self._srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=1.0)


class TestTier2WakeStreaming(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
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

    def test_wake_stream_session_incremental_chunks_and_finish_over_real_loopback_http(self):
        srv = _FakeTransducerHTTPServer(
            streaming=True,
            chunk_text_fn=lambda _sid, total: "Fogg open" if total >= 5120 else "",
            finish_texts=["Fogg, open firefox"],
        )
        self.addCleanup(srv.close)

        sess = fogg.WakeStreamSession(srv.url, {}, device="@DEFAULT_SOURCE@", chunk_ms=160, timeout=2.0)
        self.assertTrue(sess.start(_tone_frames(6, 500)))  # 180 ms -> triggers first 160 ms chunk
        # Feed 12 more 30 ms frames (360 ms -> 2 more chunks)
        for _ in range(12):
            self.assertTrue(sess.feed(_tone_frames(1, 500)))
        deadline = time.monotonic() + 2.0
        while sess.latest()[0] != "Fogg open" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(sess.latest()[0], "Fogg open")
        self.assertFalse(sess.failed)

        final_txt, ok = sess.finish(timeout=2.0)
        self.assertTrue(ok)
        self.assertEqual(final_txt, "Fogg, open firefox")
        self.assertEqual(srv.stream_starts, 1)
        self.assertGreaterEqual(len(srv.stream_chunks), 1)
        self.assertEqual(len(srv.stream_finishes), 1)
        self.assertEqual(srv.inference_calls, 0)

    def test_wake_stream_session_error_and_cancel_cleanup(self):
        # Mid-stream chunk HTTP 500 -> marks failed and finish() returns ("", False) for fallback.
        srv_err = _FakeTransducerHTTPServer(streaming=True, fail_chunk=True)
        self.addCleanup(srv_err.close)
        sess = fogg.WakeStreamSession(srv_err.url, {}, chunk_ms=160, timeout=2.0)
        self.assertTrue(sess.start(_tone_frames(8, 500)))
        deadline = time.monotonic() + 2.0
        while not sess.failed and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(sess.failed)
        self.assertEqual(sess.finish(timeout=2.0), ("", False))

        # Cancel sends `/stream/cancel` cleanly and removes server stream state.
        srv_ok = _FakeTransducerHTTPServer(streaming=True)
        self.addCleanup(srv_ok.close)
        sess2 = fogg.WakeStreamSession(srv_ok.url, {}, chunk_ms=160, timeout=2.0)
        self.assertTrue(sess2.start(_tone_frames(6, 500)))
        deadline = time.monotonic() + 2.0
        while srv_ok.stream_starts < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        sess2.cancel()
        self.assertEqual(srv_ok.stream_cancels, 1)
        self.assertEqual(srv_ok.active_streams, {})

    def test_wake_stream_session_inflight_send_chunk_during_finish_and_cancel_timeout(self):
        """When `finish()` or `cancel()` times out while `_pump()` is mid-`send_chunk()`,
        neither caller touches the unlocked client concurrently and `_pump()` cancels
        and closes the stream cleanly on exit with zero leaked sockets/streams."""
        for mode in ("finish", "cancel"):
            with self.subTest(mode=mode):
                in_chunk = threading.Event()
                release_chunk = threading.Event()
                concurrent_violation = []
                events = []

                class _TrackedClient:
                    def __init__(self, endpoint_url, *, timeout=4.0, token_path=None):
                        self.stream_id = ""
                        self._active_calls = 0
                        self._lock = threading.Lock()

                    def _enter(self, name):
                        with self._lock:
                            self._active_calls += 1
                            if self._active_calls > 1:
                                concurrent_violation.append(name)
                            events.append(name)

                    def _leave(self):
                        with self._lock:
                            self._active_calls -= 1

                    def start(self, *, sample_rate=16000, hotwords=None, timeout=None):
                        self._enter("start")
                        self.stream_id = "s-slow"
                        self._leave()
                        return True

                    def send_chunk(self, pcm_bytes):
                        self._enter("send_chunk")
                        in_chunk.set()
                        release_chunk.wait(timeout=2.0)
                        self._leave()
                        return "partial"

                    def finish(self, pcm_bytes=b"", *, timeout=None):
                        self._enter("finish")
                        self.stream_id = ""
                        self._leave()
                        return "final"

                    def cancel(self):
                        self._enter("cancel")
                        self.stream_id = ""
                        self._leave()

                    def close(self):
                        events.append("close")

                with mock.patch.object(fogg, "TransducerStreamClient", _TrackedClient):
                    sess = fogg.WakeStreamSession("http://127.0.0.1:9999/inference", {}, chunk_ms=160, timeout=2.0)
                    self.assertTrue(sess.start(_tone_frames(8, 500)))
                    self.assertTrue(in_chunk.wait(timeout=1.5), "pump never entered send_chunk")
                    if mode == "finish":
                        self.assertEqual(sess.finish(timeout=1.0, _join_timeout=0.05), ("", False))
                        self.assertTrue(sess.failed)
                    else:
                        sess.cancel(_join_timeout=0.05)
                    # While send_chunk is still blocked, cancel must NOT have fired concurrently!
                    self.assertNotIn("cancel", events)
                    self.assertEqual(concurrent_violation, [])
                    release_chunk.set()
                    sess._thread.join(timeout=1.5)

                self.assertFalse(sess._thread.is_alive())
                self.assertEqual(concurrent_violation, [])
                self.assertIn("cancel", events)
                self.assertIsNone(sess._client)

    def test_wake_endpoint_streaming_capability_and_mock_guards(self):
        srv_stream = _FakeTransducerHTTPServer(streaming=True)
        self.addCleanup(srv_stream.close)
        srv_whisper = _FakeTransducerHTTPServer(streaming=False)
        self.addCleanup(srv_whisper.close)

        self.assertTrue(fogg._wake_endpoint_supports_streaming(srv_stream.url, {}, check_whisper_text=True))
        self.assertFalse(fogg._wake_endpoint_supports_streaming(srv_whisper.url, {}, check_whisper_text=True))
        # Explicit Whisper backend disables streaming even if endpoint advertises it.
        self.assertFalse(
            fogg._wake_endpoint_supports_streaming(srv_stream.url, {"subtitles": {"backend": "whisper"}})
        )
        # Monkeypatched whisper_text or whisper_infer_url preserves test stubs (never hits /stream/*).
        with mock.patch.object(fogg, "whisper_text", return_value="stub"):
            self.assertFalse(fogg._wake_endpoint_supports_streaming(srv_stream.url, {}, check_whisper_text=True))
        with mock.patch.object(fogg, "whisper_infer_url", return_value="stub"):
            self.assertFalse(fogg._wake_endpoint_supports_streaming(srv_stream.url, {}, check_whisper_text=False))

    def test_cmd_listen_streams_awake_and_follow_and_falls_back_on_stream_error(self):
        # 3 turns over a real loopback HTTP server:
        # Turn 1: `heard` -> `/inference` detects wake word -> `awake` streams `/stream/*` & finalizes!
        # Turn 2: `follow` -> `awake` streams `/stream/*` & finalizes with ZERO `/inference` calls!
        # Turn 3: `follow` -> `/stream/start` returns 500 -> seamless fallback to `/inference`!
        srv = _FakeTransducerHTTPServer(
            streaming=True,
            inference_texts=[
                "Fogg, open",          # Turn 1 heard wake check (still talking!)
                "fallback transcript", # Turn 3 fallback (partial_worker)
                "fallback transcript", # Turn 3 fallback (final hear(seg))
            ],
            chunk_text_fn=lambda sid, total: (
                "Fogg, open firefox" if sid == "s-1" and total >= 5120 else
                "volume down" if sid == "s-2" and total >= 5120 else ""
            ),
            finish_texts=[
                "Fogg, open firefox",  # Turn 1 /stream/finish
                "volume down",         # Turn 2 /stream/finish
            ],
            fail_start_after=2,        # 3rd stream start returns HTTP 500
        )
        self.addCleanup(srv.close)

        # Frame layout (30ms/frame; check_s=0.45s=15f; pause_s=0.30s=10f; converse_s=3.0s).
        audio = (
            _tone_frames(8, 2)       # baseline silence
            + _tone_frames(18, 90)   # Turn 1: wake check at ~15f while loud, continues into awake
            + _tone_frames(10, 90)   # more speech in awake -> streamed over /stream/chunk
            + _tone_frames(13, 2)    # 0.39s pause -> /stream/finish commits Turn 1
            + _tone_frames(8, 2)     # silence inside follow window
            + _tone_frames(16, 90)   # Turn 2 in follow -> straight to awake, streamed!
            + _tone_frames(13, 2)    # 0.39s pause -> /stream/finish commits Turn 2
            + _tone_frames(8, 2)     # silence inside follow window
            + _tone_frames(16, 90)   # Turn 3 in follow -> /stream/start fails -> /inference fallback!
            + _tone_frames(13, 2)    # 0.39s pause -> commits Turn 3 via fallback
            + _tone_frames(10, 2)
        )
        base_io = io.BytesIO(audio)
        turn_busy = threading.Event()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(80):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None

        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Ok."}}]}
            finally:
                turn_busy.clear()

        cfg = fogg.load_config()
        cfg["wake"].update({
            "device": fogg.AEC_SOURCE,
            "check_s": 0.45,
            "pause_s": 0.30,
            "unfinished_s": 0.0,
            "converse_s": 3.0,
            "ask_s": 3.0,
        })
        cfg["speech"]["stream"] = True
        cfg["subtitles"]["enabled"] = True
        cfg["subtitles"]["transducer_chunk_ms"] = 160
        cfg["overlay"]["show_heard"] = True

        with mock.patch.object(fogg, "wake_whisper_url", return_value=srv.url), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["open firefox", "volume down", "fallback transcript"])
        self.assertEqual(srv.stream_starts, 2)
        self.assertEqual(len(srv.stream_finishes), 2)
        self.assertGreaterEqual(len(srv.stream_chunks), 2)
        # Turn 1 wake-check + Turn 3 stream-error fallback used /inference (Turn 2 used 0!).
        self.assertGreaterEqual(srv.inference_calls, 2)
        self.assertLessEqual(srv.inference_calls, 3)

    def test_cmd_reply_talkback_streams_and_falls_back_on_finish_error(self):
        # 1) Happy path: Talkback streams over /stream/* with ZERO /inference calls.
        srv_ok = _FakeTransducerHTTPServer(
            streaming=True,
            chunk_text_fn=lambda _sid, total: "Chromium" if total >= 5120 else "",
            finish_texts=["Chromium"],
        )
        self.addCleanup(srv_ok.close)

        # 2) Fallback path: /stream/finish returns HTTP 500 -> Talkback falls back to /inference cleanly.
        srv_fb = _FakeTransducerHTTPServer(
            streaming=True,
            inference_texts=["Yes please"],
            fail_finish=True,
        )
        self.addCleanup(srv_fb.close)

        class FakeProc:
            def __init__(self, data):
                self.stdout = io.BytesIO(data)
                self._rc = None
            def poll(self):
                return self._rc
            def terminate(self):
                self._rc = 0
            def kill(self):
                self._rc = -9
            def wait(self, timeout=None):
                self._rc = 0
                return 0

        cfg = fogg.load_config()
        cfg["speech"]["talkback"] = True
        cfg["speech"]["stream"] = True
        cfg["wake"]["pause_s"] = 0.30
        cfg["wake"]["unfinished_s"] = 0.0
        cfg["wake"]["device"] = "@DEFAULT_SOURCE@"

        for srv, expected in ((srv_ok, "Chromium"), (srv_fb, "Yes please")):
            sid = f"reply-stream-{srv.port}"
            audio = _tone_frames(8, 4) + _tone_frames(18, 4500) + _tone_frames(13, 4)
            handled = []

            def fake_handle(_cfg, heard, **_kw):
                handled.append(heard)
                return {"heard": heard, "spoken": False, "did": [{"route": "stay", "args": {"state": "off"}}]}

            with mock.patch.object(fogg, "listener_alive", return_value=False), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value=srv.url), \
                 mock.patch.object(fogg, "ready_brain", return_value=None), \
                 mock.patch.object(fogg, "handle", side_effect=fake_handle), \
                 mock.patch.object(fogg, "other_audio_playing", return_value=False), \
                 mock.patch.object(fogg, "audio_hold", return_value=True), \
                 mock.patch.object(fogg, "audio_release", return_value=True), \
                 mock.patch("subprocess.Popen", return_value=FakeProc(audio)):
                fogg.write("reply_listen", sid)
                fogg.write("followup", "6.00")
                fogg.write("reply_handoff.json", json.dumps({
                    "session": sid, "window_s": 6.0, "total_s": 6.0, "clear_ms": 0,
                    "label": "Listening", "text": "Which browser?", "kind": "answer",
                    "heard": "close browser", "confirm": False, "spoken": True,
                    "keep_audio": False, "bug_id": "", "at": time.time(),
                }))
                rc = fogg.cmd_reply(cfg, sid)
            self.assertEqual(rc, 0)
            self.assertEqual(handled, [expected])

        self.assertEqual(srv_ok.stream_starts, 1)
        self.assertEqual(len(srv_ok.stream_finishes), 1)
        self.assertEqual(srv_ok.inference_calls, 0)
        self.assertEqual(srv_fb.stream_starts, 1)
        self.assertEqual(srv_fb.inference_calls, 1)


class TestTier2WakePollerAndEndpointing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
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

    def test_wake_audio_poller_non_blocking_cadence_and_shutdown(self):
        hp_calls = []
        media_calls = []
        state = {"hp": True, "media": False}

        def slow_hp():
            hp_calls.append(time.monotonic())
            time.sleep(0.12)
            return state["hp"]

        def slow_media(_cfg):
            media_calls.append(time.monotonic())
            time.sleep(0.12)
            return state["media"]

        poller = fogg._WakeAudioPoller(
            lambda: {},
            initial_headphones=False,
            hp_interval_s=0.05,
            media_interval_s=0.05,
            hp_fn=slow_hp,
            media_fn=slow_media,
        )
        poller.start()
        try:
            self.assertTrue(poller.alive())
            # Cached reads are O(1) non-blocking even while 120ms probe runs on background thread.
            t0 = time.perf_counter()
            _ = poller.headphones()
            _ = poller.media_playing()
            self.assertLess((time.perf_counter() - t0) * 1000.0, 5.0)

            poller.request_headphones_refresh()
            deadline = time.monotonic() + 1.5
            while not poller.headphones() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(poller.headphones())
            self.assertGreaterEqual(len(hp_calls), 1)
            # Media probe stays idle until follow mode activates!
            self.assertEqual(len(media_calls), 0)

            state["media"] = True
            poller.set_follow_active(True)
            deadline = time.monotonic() + 1.5
            while not poller.media_playing() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(poller.media_playing())
            self.assertGreaterEqual(len(media_calls), 1)

            poller.set_follow_active(False)
        finally:
            poller.stop(timeout=1.0)

        self.assertFalse(poller.alive())

    def test_cmd_listen_frame_loop_never_blocks_on_slow_pactl_and_cleans_up_poller(self):
        hp_calls = []
        media_calls = []

        def slow_hp():
            hp_calls.append(time.monotonic())
            time.sleep(0.20)
            return False

        def slow_media(_cfg=None):
            media_calls.append(time.monotonic())
            time.sleep(0.20)
            return False

        slow_hp._fogg_allow_bg_poll = True
        slow_media._fogg_allow_bg_poll = True

        # 90 quiet frames (~2.7s simulated audio, hits n%15 6 times -> would block 1.2s if synchronous).
        audio = _tone_frames(90, 2)
        fake_source = mock.MagicMock()
        fake_source.stdout = io.BytesIO(audio)
        fake_source.poll.return_value = None

        cfg = fogg.load_config()
        cfg["wake"]["device"] = fogg.AEC_SOURCE
        cfg["speech"]["stream"] = False
        cfg["subtitles"]["enabled"] = False

        t0 = time.monotonic()
        with mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:1/inference"), \
             mock.patch.object(fogg, "output_is_headphones", slow_hp), \
             mock.patch.object(fogg, "other_audio_playing", slow_media), \
             mock.patch.object(fogg, "whisper_text", return_value=""), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, ["-n"])
        elapsed = time.monotonic() - t0
        # 1 initial wake_settings() call takes ~0.20s; the 90-frame loop itself adds <0.35s total!
        self.assertLess(elapsed, 0.8)
        # No leaked poller threads remain alive after cmd_listen returns.
        poller_threads = [t for t in threading.enumerate() if t.name == "fogg-wake-poller" and t.is_alive()]
        self.assertEqual(poller_threads, [])

    def test_early_fast_path_endpointing_unit_matrix(self):
        cfg = fogg.load_config()
        routes = fogg.routes_of(cfg)
        pat = fogg.wake_pattern(["fogg", "fog"])

        # Below Kroko's 1.44s boundary -> NEVER commits early at 0.35s.
        self.assertFalse(fogg._wake_early_fast_path_ready(
            cfg, routes, "Fogg, mute", pat, audio_s=1.43, quiet_s=0.36, pause_s=0.60,
        ))
        # Below 0.35s silence -> NEVER commits early.
        self.assertFalse(fogg._wake_early_fast_path_ready(
            cfg, routes, "Fogg, mute", pat, audio_s=1.50, quiet_s=0.33, pause_s=0.60,
        ))
        # Past 1.44s AND >= 0.35s silence AND fast-path match -> commits early!
        self.assertTrue(fogg._wake_early_fast_path_ready(
            cfg, routes, "Fogg, turn the volume down", pat, audio_s=1.44, quiet_s=0.36, pause_s=0.60,
        ))
        # Non-fast-path question -> stays on normal 0.60s pause_s.
        self.assertFalse(fogg._wake_early_fast_path_ready(
            cfg, routes, "Fogg, what time is it?", pat, audio_s=1.80, quiet_s=0.36, pause_s=0.60,
        ))
        # Unfinished phrase -> never commits early.
        self.assertFalse(fogg._wake_early_fast_path_ready(
            cfg, routes, "Fogg, mute and", pat, audio_s=1.80, quiet_s=0.36, pause_s=0.60,
        ))
        # Confirmation window -> never commits early.
        self.assertFalse(fogg._wake_early_fast_path_ready(
            cfg, routes, "mute", pat, audio_s=1.80, quiet_s=0.36, pause_s=0.60, confirm=True,
        ))
        # Wake word alone (empty rest) -> never commits early.
        self.assertFalse(fogg._wake_early_fast_path_ready(
            cfg, routes, "Fogg", pat, audio_s=1.80, quiet_s=0.36, pause_s=0.60,
        ))

    def test_cmd_listen_early_035s_commit_fires_only_past_144s_and_fast_path_match(self):
        cfg = fogg.load_config()
        cfg["wake"].update({
            "device": fogg.AEC_SOURCE,
            "check_s": 0.45,
            "pause_s": 0.60,
            "unfinished_s": 0.0,
            "converse_s": 0,
            "ask_s": 0,
        })
        cfg["speech"]["stream"] = True
        cfg["speech"]["fast_path"] = True
        cfg["subtitles"]["enabled"] = False
        cfg["overlay"]["show_heard"] = False

        def _run_case(loud_frames, quiet_frames, transcript):
            srv = _FakeTransducerHTTPServer(
                streaming=True,
                inference_texts=[transcript],
                chunk_text_fn=lambda _sid, total: transcript if total >= 5120 else "",
                finish_texts=[transcript],
            )
            self.addCleanup(srv.close)
            # 10 quiet baseline frames + loud_frames + quiet_frames (strictly < 0.60s = 20 frames!), then EOF.
            audio = _tone_frames(10, 2) + _tone_frames(loud_frames, 90) + _tone_frames(quiet_frames, 2)
            base_io = io.BytesIO(audio)
            handled = []
            done_evt = threading.Event()

            class Paced:
                def read(self, n):
                    time.sleep(0.002)
                    return base_io.read(n)

            fake_source = mock.MagicMock()
            fake_source.stdout = Paced()
            fake_source.poll.return_value = None

            def fake_handle(_c, text, **_kw):
                handled.append(text)
                done_evt.set()
                return {"heard": text, "spoken": False, "did": [{"route": "volume", "args": {"change": "down"}}]}

            with mock.patch.object(fogg, "wake_whisper_url", return_value=srv.url), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False), \
                 mock.patch.object(fogg, "other_audio_playing", return_value=False), \
                 mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
                 mock.patch.object(fogg, "ready_brain", return_value=None), \
                 mock.patch.object(fogg, "handle", side_effect=fake_handle), \
                 mock.patch.object(fogg, "cue"), \
                 mock.patch.object(fogg, "audio_hold"), \
                 mock.patch.object(fogg, "audio_release"), \
                 mock.patch.object(fogg, "load_config", return_value=cfg), \
                 mock.patch("subprocess.Popen", return_value=fake_source), \
                 mock.patch("sys.stderr", new=io.StringIO()):
                fogg.cmd_listen(cfg, ["-n"])
                done_evt.wait(timeout=0.5)
            return handled

        # Case A: 42 loud frames + 14 quiet frames = 1.68s total (>1.44s), quiet=0.42s (>=0.35s, <0.60s), fast-path -> COMMITS EARLY!
        self.assertEqual(_run_case(42, 14, "Fogg, turn the volume down"), ["turn the volume down"])
        # Case B: 18 loud frames + 14 quiet frames = 0.96s total (<1.44s), quiet=0.42s (<0.60s), fast-path -> DOES NOT commit early!
        self.assertEqual(_run_case(18, 14, "Fogg, mute"), [])
        # Case C: 42 loud frames + 14 quiet frames = 1.68s total (>1.44s), quiet=0.42s (<0.60s), NON-fast-path -> DOES NOT commit early!
        self.assertEqual(_run_case(42, 14, "Fogg, what time is it?"), [])


class TestTier2BenchPy(unittest.TestCase):
    def test_bench_py_all_offline_smoke_exits_zero_and_passes_all_suites(self):
        bench_path = os.path.join(HERE, "tests", "bench.py")
        r = subprocess.run(
            [sys.executable, bench_path, "--all-offline", "--runs", "2"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, f"bench.py --all-offline failed:\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}")
        out = r.stdout
        self.assertIn("=== Offline Benchmark Summary ===", out)
        for suite in ("cold-start", "fast-path", "cache", "prompt", "e2e-mock"):
            self.assertRegex(out, rf"(?m)^{suite}\s+PASS\b", f"Suite {suite} did not PASS:\n{out}")
        self.assertIn("wizard_imported=False", out)
        self.assertIn("fp=0", out)
        self.assertIn("invariant=True", out)

    def test_bench_py_live_models_arena_and_ttft_delta_offline(self):
        bench_path = os.path.join(HERE, "tests", "bench.py")
        loader = importlib.machinery.SourceFileLoader("fogg_bench_mod", bench_path)
        spec = importlib.util.spec_from_loader("fogg_bench_mod", loader)
        bench = importlib.util.module_from_spec(spec)
        loader.exec_module(bench)

        seen_models = []
        seen_fallbacks = []

        class _FakeBrain:
            def __init__(self, model_name):
                self.model_name = model_name

            def ask(self, _prompt, on_delta=None):
                time.sleep(0.01)
                if on_delta:
                    on_delta('{"route": "volume", ')
                time.sleep(0.01)
                if on_delta:
                    on_delta('"args": {"change": "down"}}')
                return ('{"route": "volume", "args": {"change": "down"}}', {"tokens": [2200, 14]})

            def close(self, wait=True):
                pass

        def fake_ready_brain(cfg, routes, settle=0.0):
            m = cfg["model"]["claude"]["model"]
            seen_models.append(m)
            seen_fallbacks.append(cfg["model"].get("fallback"))
            return _FakeBrain(m)

        tmp, sb = bench._make_offline_sandbox()
        self.addCleanup(tmp.cleanup)
        sandbox_fogg = bench._load_fogg(sb)
        buf = io.StringIO()
        with mock.patch.object(bench, "_load_fogg", return_value=sandbox_fogg), \
             mock.patch.object(sandbox_fogg, "ready_brain", side_effect=fake_ready_brain), \
             mock.patch("sys.stdout", buf):
            rc = bench.main(["turn the volume down", "--models", "opus,sonnet,haiku", "--runs", "1"])

        self.assertEqual(rc, 0)
        self.assertEqual(seen_models, ["opus", "sonnet", "haiku"])
        self.assertEqual(seen_fallbacks, ["off", "off", "off"])
        out = buf.getvalue()
        self.assertIn("ttft=", out)
        self.assertIn("gen=", out)
        self.assertIn("=== Claude Model Arena Summary ===", out)
        for m in ("opus", "sonnet", "haiku"):
            self.assertIn(m, out)

        # ready_brain returning None handles unavailability cleanly without AttributeError.
        buf_none = io.StringIO()
        with mock.patch.object(bench, "_load_fogg", return_value=sandbox_fogg), \
             mock.patch.object(sandbox_fogg, "ready_brain", return_value=None), \
             mock.patch("sys.stdout", buf_none):
            self.assertEqual(bench.main(["turn the volume down", "--models", "haiku", "--runs", "1"]), 0)
            self.assertEqual(bench.main(["turn the volume down", "--runs", "1"]), 0)
        self.assertIn("ready_brain returned None", buf_none.getvalue())


if __name__ == "__main__":
    unittest.main()
