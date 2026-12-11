#!/usr/bin/env python3
"""Offline unit tests for Tier 1 TTS residency, VoiceStream latency, and QML refresh gating."""

import array
import http.client
import http.server
import importlib.util
import io
import json
import math
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import (  # noqa: E402
    FakeOverlayServer,
    HERE,
    fogg,
)


def _load_voice_server_mod():
    spec = importlib.util.spec_from_file_location("fogg_voice_server_t1", os.path.join(HERE, "voice", "server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_fake_pcm(duration_s=0.12, rate=24000):
    n = int(rate * duration_s)
    return array.array("h", (int(6000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(n))).tobytes()


class _FakeChildProc:
    def __init__(self, srv, thread, pid, on_terminate=None):
        self._srv = srv
        self._thread = thread
        self.pid = pid
        self.returncode = None
        self._on_terminate = on_terminate

    def poll(self):
        return self.returncode

    def terminate(self):
        if self.returncode is None:
            self.returncode = 0
            if self._on_terminate is not None:
                self._on_terminate()
            threading.Thread(target=self._srv.shutdown, daemon=True).start()

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        self._thread.join(timeout=timeout or 2.0)
        try:
            self._srv.server_close()
        except Exception:
            pass
        return self.returncode


class TestVoiceServerTier1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-t1-tts-srv-")
        self.vs_mod = _load_voice_server_mod()

    def tearDown(self):
        self.tmp.cleanup()

    def _make_worker_spawner(self, *, keep_alive=True, record_conns=None, record_nodelay=None):
        vs_mod = self.vs_mod
        stats = {"spawns": 0, "terminates": 0, "servers": [], "worker_socks": []}
        pcm_payload = _make_fake_pcm(0.04, 24000)

        class _FakeEngine:
            sample_rate = 24000

            def __init__(self):
                self.ready = threading.Event()
                self.ready.set()

            def health(self):
                return {
                    "ready": True,
                    "status": "ready",
                    "backend": "kokoro-onnx",
                    "model_type": "kokoro-onnx",
                    "device": "cpu",
                    "sample_rate": 24000,
                }

            def cancel_active(self):
                pass

            def stream_pcm(self, text, **_kw):
                yield f"PCM:{text}:".encode("utf-8") + pcm_payload[:32], 24000

        def fake_spawn(_args):
            stats["spawns"] += 1
            gen = stats["spawns"]
            eng = _FakeEngine()
            base_handler = vs_mod.make_handler(eng)

            class _ObservedHandler(base_handler):
                def setup(self):
                    super().setup()
                    if record_conns is not None:
                        record_conns.append((gen, self.connection.fileno()))
                    if record_nodelay is not None:
                        record_nodelay.append(
                            bool(self.connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
                        )
                    stats["worker_socks"].append(self.connection)

                def _want_keep_alive(self):
                    return keep_alive and super()._want_keep_alive()

            srv = vs_mod.ReusableThreadingHTTPServer(("127.0.0.1", 0), _ObservedHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            t.start()
            stats["servers"].append(srv)

            def _on_term():
                stats["terminates"] += 1

            return _FakeChildProc(srv, t, pid=41000 + gen, on_terminate=_on_term), port

        return fake_spawn, stats

    def _wait_loaded(self, sup, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if sup.health().get("loaded"):
                return True
            time.sleep(0.02)
        return False

    def _wait_standby(self, sup, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            h = sup.health()
            if not h.get("loaded") and h.get("status") == "standby":
                return True
            time.sleep(0.02)
        return False

    def test_kokoro_onnx_resident_by_default_and_honors_manual_and_explicit_unload(self):
        vs_mod = self.vs_mod
        log_file = os.path.join(self.tmp.name, "models.log")

        # 1) CPU kokoro-onnx stays resident by default even when idle_unload_s is short.
        spawner, stats = self._make_worker_spawner()
        args_onnx = vs_mod.parse_args(["--host", "127.0.0.1", "--port", "0", "--backend", "onnx"])
        sup_res = vs_mod.VoiceWorkerSupervisor(
            args_onnx,
            idle_unload_s=0.12,
            explicit_idle_override=False,
            log_file=log_file,
            spawn_fn=spawner,
            poll_interval_s=0.02,
        )
        self.assertTrue(sup_res._keep_resident)
        self.assertTrue(sup_res.health()["keep_resident"])
        sup_res.start(eager=True)
        try:
            self.assertTrue(self._wait_loaded(sup_res))
            time.sleep(0.26)
            self.assertTrue(sup_res.health()["loaded"], "CPU kokoro-onnx must remain resident on idle")
            self.assertEqual(stats["terminates"], 0)

            # Manual /unload still releases worker immediately.
            unloaded = sup_res.unload_now(reason="manual")
            self.assertTrue(unloaded["unloaded"])
            self.assertEqual(sup_res.health()["status"], "standby")
            self.assertEqual(stats["terminates"], 1)
        finally:
            sup_res.stop()

        # 2) Explicit --idle-unload-s override disables default residency on onnx.
        spawner2, stats2 = self._make_worker_spawner()
        args_override = vs_mod.parse_args(["--host", "127.0.0.1", "--port", "0", "--backend", "onnx", "--idle-unload-s", "0.12"])
        sup_ovr = vs_mod.VoiceWorkerSupervisor(
            args_override,
            idle_unload_s=0.12,
            explicit_idle_override=True,
            log_file=log_file,
            spawn_fn=spawner2,
            poll_interval_s=0.02,
        )
        self.assertFalse(sup_ovr._keep_resident)
        sup_ovr.start(eager=True)
        try:
            self.assertTrue(self._wait_loaded(sup_ovr))
            self.assertTrue(self._wait_standby(sup_ovr), "explicit_idle_override must still idle-unload")
            self.assertEqual(stats2["terminates"], 1)
        finally:
            sup_ovr.stop()

        # 3) PyTorch backend defaults to keep_resident=False and idle-unloads normally.
        spawner3, stats3 = self._make_worker_spawner()
        args_pt = vs_mod.parse_args(["--host", "127.0.0.1", "--port", "0", "--backend", "pytorch"])
        sup_pt = vs_mod.VoiceWorkerSupervisor(
            args_pt,
            idle_unload_s=0.12,
            explicit_idle_override=False,
            log_file=log_file,
            spawn_fn=spawner3,
            poll_interval_s=0.02,
        )
        self.assertFalse(sup_pt._keep_resident)
        sup_pt.start(eager=True)
        try:
            self.assertTrue(self._wait_loaded(sup_pt))
            self.assertTrue(self._wait_standby(sup_pt), "PyTorch backend must idle-unload by default")
            self.assertEqual(stats3["terminates"], 1)
        finally:
            sup_pt.stop()

        # 4) Explicit keep_resident=True overrides PyTorch default, and False overrides ONNX default.
        sup_force_on = vs_mod.VoiceWorkerSupervisor(args_pt, keep_resident=True)
        sup_force_off = vs_mod.VoiceWorkerSupervisor(args_onnx, keep_resident=False)
        self.assertTrue(sup_force_on._keep_resident)
        self.assertFalse(sup_force_off._keep_resident)

    def test_proxy_worker_tcp_nodelay_keepalive_reuse_and_stale_socket_retry(self):
        vs_mod = self.vs_mod
        worker_conns = []
        worker_nodelay = []
        proxy_nodelay = []
        spawner, stats = self._make_worker_spawner(
            keep_alive=True,
            record_conns=worker_conns,
            record_nodelay=worker_nodelay,
        )
        args = vs_mod.parse_args(["--host", "127.0.0.1", "--port", "0", "--backend", "onnx"])
        sup = vs_mod.VoiceWorkerSupervisor(
            args,
            idle_unload_s=0,
            spawn_fn=spawner,
            poll_interval_s=0.02,
        )
        base_proxy_handler = vs_mod.make_proxy_handler(sup)

        class _ObservedProxyHandler(base_proxy_handler):
            def setup(self):
                super().setup()
                proxy_nodelay.append(
                    bool(self.connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
                )

        proxy = vs_mod.ReusableThreadingHTTPServer(("127.0.0.1", 0), _ObservedProxyHandler)
        proxy_port = proxy.server_address[1]
        proxy_t = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        proxy_t.start()
        sup.start(eager=True)
        try:
            self.assertTrue(self._wait_loaded(sup))
            # Clear the initial health-check connection from worker_conns before measuring synthesis reuse.
            worker_conns.clear()

            # 3 sequential /stream requests + 1 /speak request through the proxy must reuse 1 worker TCP socket.
            for label in ("alpha", "beta", "gamma"):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{proxy_port}/stream",
                    data=label.encode("utf-8"),
                    headers={"Content-Type": "text/plain"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read()
                    self.assertIn(f"PCM:{label}:".encode("utf-8"), body)

            req_wav = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/speak",
                data=b"delta",
                headers={"Content-Type": "text/plain"},
                method="POST",
            )
            with urllib.request.urlopen(req_wav, timeout=4.0) as resp:
                self.assertEqual(resp.status, 200)
                wav_bytes = resp.read()
                self.assertTrue(wav_bytes.startswith(b"RIFF"))

            self.assertEqual(len(worker_conns), 1, f"expected 1 reused proxy->worker TCP conn, saw {worker_conns}")
            self.assertTrue(worker_nodelay and all(worker_nodelay), f"worker TCP_NODELAY not set: {worker_nodelay}")
            self.assertTrue(proxy_nodelay and all(proxy_nodelay), f"proxy TCP_NODELAY not set: {proxy_nodelay}")
            self.assertEqual(stats["spawns"], 1)

            # Force-close the idle pooled worker socket to simulate EOF/connection reset;
            # proxy must transparently open a fresh socket WITHOUT respawning the worker.
            for sock in list(stats["worker_socks"]):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
            time.sleep(0.03)

            req_retry = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/stream",
                data=b"epsilon",
                headers={"Content-Type": "text/plain"},
                method="POST",
            )
            with urllib.request.urlopen(req_retry, timeout=4.0) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(b"PCM:epsilon:", resp.read())
            self.assertEqual(stats["spawns"], 1, "stale keep-alive socket retry must not respawn worker")
            self.assertEqual(len(worker_conns), 2)
        finally:
            sup.stop()
            proxy.shutdown()
            proxy.server_close()


class TestVoiceStreamTier1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-t1-vs-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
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
        self.server.close()
        self.tmp.cleanup()

    def test_text_before_byte1_prespawn_pw_play_and_client_keepalive_nodelay(self):
        rate = 24000
        pcm = _make_fake_pcm(0.08, rate)
        allow_first_byte = threading.Event()
        first_req_seen = threading.Event()
        server_conns = []
        client_nodelay_seen = []

        class _SlowKeepAliveTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def setup(self):
                super().setup()
                server_conns.append(self.connection.fileno())

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(n)
                first_req_seen.set()
                allow_first_byte.wait(timeout=3.0)
                self.send_response(200)
                self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                self.send_header("X-Sample-Rate", str(rate))
                self.send_header("X-Channels", "1")
                self.send_header("X-Sample-Width", "2")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(f"{len(pcm):x}\r\n".encode("ascii") + pcm + b"\r\n0\r\n\r\n")
                self.wfile.flush()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowKeepAliveTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

        players = []
        popen_seen = threading.Event()
        orig_make_conn = fogg.VoiceStream._make_tts_conn

        def spy_make_conn(parsed, timeout):
            conn = orig_make_conn(parsed, timeout)
            orig_connect = conn.connect

            def wrapped_connect():
                orig_connect()
                if conn.sock is not None:
                    client_nodelay_seen.append(
                        bool(conn.sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
                    )

            conn.connect = wrapped_connect
            return conn

        def fake_popen(argv, **_kw):
            proc = mock.MagicMock()
            proc.poll.return_value = None
            proc.stdin = io.BytesIO()
            players.append((argv, proc))
            popen_seen.set()
            return proc

        try:
            cfg = {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream", "speaker": "af_bella"}}
            answer = "First sentence here. Second sentence follows."
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "start_playback_barge_in", return_value=None), \
                 mock.patch.object(fogg.VoiceStream, "_make_tts_conn", side_effect=spy_make_conn), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                vs = fogg.VoiceStream(cfg, heard="test prompt")
                for part in fogg.sentences_of(answer):
                    vs.push(part, answer)
                vs.finish(answer)

                self.assertTrue(first_req_seen.wait(timeout=2.0))
                # Wait for pre-byte-1 streaming UI and pre-spawned pw-play BEFORE releasing byte 1!
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    has_stream = any(m.get("state") == "streaming" for m in self.server.messages)
                    if has_stream and popen_seen.is_set():
                        break
                    time.sleep(0.01)

                pre_msgs = list(self.server.messages)
                pre_states = [m.get("state") for m in pre_msgs]
                self.assertIn("streaming", pre_states, f"expected streaming caption before byte 1, got {pre_msgs}")
                self.assertNotIn("speaking", pre_states, f"must NOT emit speaking before byte 1, got {pre_msgs}")
                self.assertEqual(fogg.read("speaking"), "", "must NOT write RUN/speaking before byte 1")
                self.assertEqual(len(players), 1, "pw-play should be pre-spawned during first_byte.wait()")
                self.assertIn("--rate", players[0][0])
                self.assertIn("24000", players[0][0])

                # Release TTS byte 1 and wait for full completion.
                allow_first_byte.set()
                facts = vs.wait()

            self.assertTrue(facts["spoken"])
            # Pre-spawned pw-play was reused for both sentences (still 1 Popen total).
            self.assertEqual(len(players), 1)
            # Both sentences reused 1 keep-alive TCP connection with TCP_NODELAY set.
            self.assertEqual(len(server_conns), 1, f"expected 1 reused client->TTS TCP conn, saw {server_conns}")
            self.assertTrue(client_nodelay_seen and all(client_nodelay_seen))
            post_states = [m.get("state") for m in self.server.messages]
            self.assertLess(post_states.index("streaming"), post_states.index("speaking"))
        finally:
            allow_first_byte.set()
            srv.shutdown()
            srv.server_close()

    def test_first_byte_error_cleans_up_prespawned_player_without_speaking_state(self):
        allow_err = threading.Event()
        req_seen = threading.Event()

        class _Delayed503TTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(n)
                req_seen.set()
                allow_err.wait(timeout=3.0)
                body = b'{"error":"tts down"}'
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Delayed503TTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

        spawned = []
        popen_seen = threading.Event()

        def fake_popen(argv, **_kw):
            proc = mock.MagicMock()
            proc.poll.return_value = None
            proc.stdin = io.BytesIO()
            spawned.append(proc)
            popen_seen.set()
            return proc

        try:
            cfg = {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream"}}
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "start_playback_barge_in") as m_barge, \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                vs = fogg.VoiceStream(cfg, heard="hi")
                vs.push("Hello world.", "Hello world.")
                vs.finish("Hello world.")

                self.assertTrue(req_seen.wait(timeout=2.0))
                self.assertTrue(popen_seen.wait(timeout=2.0))
                allow_err.set()
                with self.assertRaises(fogg.Problem):
                    vs.wait()

            m_barge.assert_not_called()
            self.assertEqual(fogg.read("speaking"), "")
            states = [m.get("state") for m in self.server.messages]
            self.assertIn("streaming", states)
            self.assertNotIn("speaking", states)
            self.assertEqual(len(spawned), 1)
            spawned[0].terminate.assert_called_once()
        finally:
            allow_err.set()
            srv.shutdown()
            srv.server_close()

    def test_async_barge_in_ordering_and_short_reply_cleanup(self):
        rate = 24000
        pcm = _make_fake_pcm(0.06, rate)

        class _FastTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                self.send_header("X-Sample-Rate", str(rate))
                self.send_header("X-Channels", "1")
                self.send_header("X-Sample-Width", "2")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(f"{len(pcm):x}\r\n".encode("ascii") + pcm + b"\r\n0\r\n\r\n")
                self.wfile.flush()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FastTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

        try:
            cfg = {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream"}}
            events = []
            first_write_t = [0.0]
            barge_called_t = [0.0]
            barge_thread_id = [0]
            player_thread_id = [0]
            speaking_at_barge = [""]
            stop_calls = []

            class _FakeMonitor:
                def stop(self, force=False):
                    stop_calls.append(force)

            class _SpyStdin:
                def __init__(self):
                    self.wrote_any = False

                def write(self, data):
                    if data and not self.wrote_any:
                        self.wrote_any = True
                        first_write_t[0] = time.monotonic()
                        player_thread_id[0] = threading.get_ident()
                        events.append("first_pcm_write")
                    return len(data)

                def flush(self):
                    pass

                def close(self):
                    pass

            def fake_popen(_argv, **_kw):
                proc = mock.MagicMock()
                proc.poll.return_value = None
                proc.stdin = _SpyStdin()
                events.append("spawn_player")
                return proc

            orig_write = fogg.write

            def spy_write(name, value=""):
                orig_write(name, value)
                if name == "speaking" and "write_speaking" not in events:
                    events.append("write_speaking")

            def slow_barge_in(_cfg):
                barge_called_t[0] = time.monotonic()
                barge_thread_id[0] = threading.get_ident()
                speaking_at_barge[0] = fogg.speaking_words()
                events.append("start_barge_in")
                # Outlive the 60ms reply so we verify finally: cancels/joins and calls mon.stop(force=True).
                time.sleep(0.16)
                return _FakeMonitor()

            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "write", side_effect=spy_write), \
                 mock.patch.object(fogg, "start_playback_barge_in", side_effect=slow_barge_in), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                facts = fogg.speak_answer(cfg, "Short test reply.")

            self.assertTrue(facts["spoken"])
            self.assertIn("write_speaking", events)
            self.assertIn("first_pcm_write", events)
            self.assertIn("start_barge_in", events)
            self.assertLess(events.index("write_speaking"), events.index("start_barge_in"))
            self.assertLess(events.index("first_pcm_write"), events.index("start_barge_in"))
            self.assertNotEqual(barge_thread_id[0], player_thread_id[0], "barge-in must start on helper thread")
            self.assertEqual(speaking_at_barge[0], "Short test reply.")
            self.assertEqual(stop_calls, [True], f"expected cancelled late monitor to be stopped with force=True, got {stop_calls}")

            # 2) When barge-in monitor finishes during playback, finally: stops it with force=False.
            stop_calls.clear()
            started_ev = threading.Event()

            def fast_barge_in(_cfg):
                started_ev.set()
                return _FakeMonitor()

            long_pcm = _make_fake_pcm(0.18, rate)
            # Reuse server by letting a quick monitor complete well before playback ends.
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "start_playback_barge_in", side_effect=fast_barge_in), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                facts2 = fogg.speak_answer(cfg, "First sentence here. Second sentence here.")
            self.assertTrue(facts2["spoken"])
            self.assertTrue(started_ev.is_set())
            self.assertEqual(stop_calls, [False], f"expected active monitor stopped with force=False, got {stop_calls}")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_barge_in_before_byte1_and_non_24khz_prespawn_replacement(self):
        # 1) Barge-in during first_byte.wait() reaps pre-spawned pw-play without emitting speaking.
        allow_resp = threading.Event()
        req_seen = threading.Event()

        class _Slow16kTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                text = self.rfile.read(n).decode("utf-8")
                req_seen.set()
                allow_resp.wait(timeout=3.0)
                if text == "BARGE":
                    return
                pcm16 = _make_fake_pcm(0.06, 16000)
                self.send_response(200)
                self.send_header("Content-Type", "audio/pcm; rate=16000; channels=1; format=s16le")
                self.send_header("X-Sample-Rate", "16000")
                self.send_header("X-Channels", "1")
                self.send_header("X-Sample-Width", "2")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(f"{len(pcm16):x}\r\n".encode("ascii") + pcm16 + b"\r\n0\r\n\r\n")
                self.wfile.flush()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Slow16kTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        try:
            cfg = {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream"}}
            spawned = []
            popen_seen = threading.Event()

            def fake_popen(argv, **_kw):
                proc = mock.MagicMock()
                proc.poll.return_value = None
                proc.stdin = io.BytesIO()
                spawned.append((argv, proc))
                popen_seen.set()
                return proc

            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "start_playback_barge_in") as m_barge, \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                vs = fogg.VoiceStream(cfg, heard="stop test")
                vs.push("BARGE", "BARGE")
                vs.finish("BARGE")
                self.assertTrue(req_seen.wait(timeout=2.0))
                self.assertTrue(popen_seen.wait(timeout=2.0))
                fogg.write("hush", "stop")
                facts = vs.wait()
            allow_resp.set()
            self.assertTrue(facts.get("barged_in"))
            m_barge.assert_not_called()
            self.assertEqual(len(spawned), 1)
            spawned[0][1].terminate.assert_called_once()
            self.assertNotIn("speaking", [m.get("state") for m in self.server.messages])

            # 2) If server returns 16kHz PCM after 24kHz pre-spawn, pre-spawned player is replaced cleanly.
            fogg.remove("hush")
            spawned.clear()
            req_seen.clear()
            popen_seen.clear()
            allow_resp.clear()
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "start_playback_barge_in", return_value=None), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                vs2 = fogg.VoiceStream(cfg, heard="rate change")
                vs2.push("Sixteen kilohertz audio.", "Sixteen kilohertz audio.")
                vs2.finish("Sixteen kilohertz audio.")
                self.assertTrue(req_seen.wait(timeout=2.0))
                self.assertTrue(popen_seen.wait(timeout=2.0))
                allow_resp.set()
                facts2 = vs2.wait()
            self.assertTrue(facts2["spoken"])
            self.assertEqual(len(spawned), 2)
            self.assertIn("24000", spawned[0][0])
            spawned[0][1].terminate.assert_called_once()
            self.assertIn("16000", spawned[1][0])
        finally:
            allow_resp.set()
            srv.shutdown()
            srv.server_close()


class TestQmlRefreshGatingTier1(unittest.TestCase):
    def test_spark_overlay_tracks_state_changed_and_service_gates_delayed_refresh(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)

        # SparkOverlay tracks lastTurnStateChanged defaulting to true when m.state_changed === undefined.
        self.assertIn("property bool lastTurnStateChanged: true", ov_qml)
        self.assertIn('m.state === "done" && m.state_changed !== undefined', ov_qml)
        self.assertIn('m.state === "idle" && m.state_changed !== undefined', ov_qml)

        # lastTurnStateChanged is assigned BEFORE phase transitions so onPhaseChanged sees the new value.
        done_assign = ov_qml.index('lastTurnStateChanged = (m.state === "done"')
        done_phase = ov_qml.index("phase = m.state;", done_assign)
        self.assertLess(done_assign, done_phase)

        idle_assign = ov_qml.index('lastTurnStateChanged = (m.state === "idle"')
        idle_phase = ov_qml.index('phase = "idle";', idle_assign)
        self.assertLess(idle_assign, idle_phase)

        # Service preserves dictation guard and skips delayedRefresh when lastTurnStateChanged === false
        # (while still refreshing on error, default/true, or active tasks/installs via needsFastPoll).
        self.assertIn('if (sparkOverlay.isDictate && phase !== "error")', svc_qml)
        self.assertIn(
            'if (phase === "error" || sparkOverlay.lastTurnStateChanged !== false || root.needsFastPoll)',
            svc_qml,
        )

        # Synced hashed ui-<hash>/ bundle matches root Service.qml and overlay/SparkOverlay.qml.
        svc_entry = manifest["entryPoints"]["service"]
        bundle_dir = os.path.dirname(os.path.join(HERE, svc_entry))
        with open(os.path.join(HERE, svc_entry), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), svc_qml)
        with open(os.path.join(bundle_dir, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), ov_qml)


if __name__ == "__main__":
    unittest.main()
