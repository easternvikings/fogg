"""Offline regression tests for Tier 1 Core/PTT latency optimizations."""

import inspect
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests._helpers import FakeOverlayServer, HERE, fogg


class TestTier1PttOptimizations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-t1-ptt-")
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_path = os.path.join(self.tmp.name, "config.toml")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as fh:
            with open(self.cfg_path, "w", encoding="utf-8") as out:
                out.write(fh.read())
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.server = FakeOverlayServer(self.sock_path)
        self.addCleanup(self.server.close)
        self._patches = [
            mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}),
            mock.patch.multiple(
                fogg,
                RUN=self.run_dir,
                STATE_DIR=self.state_dir,
                SOCK=self.sock_path,
                LOG=self.log_path,
                _mpris_pause_playing=mock.MagicMock(return_value=[]),
                _mpris_resume=mock.MagicMock(),
            ),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    def _cfg(self, include_routes=True, voice_enabled=False):
        cfg = fogg.load_config(include_routes=include_routes)
        cfg.setdefault("voice", {})["enabled"] = voice_enabled
        cfg.setdefault("keys", {}).update({
            "tap_ms": 250,
            "double_ms": 400,
            "active_press": "deactivate",
            "double_tap_action": "off",
        })
        return cfg

    # 1. `_worker` hot-loading -------------------------------------------------

    def test_worker_hot_keypress_classification_and_cold_skip_on_stale_session(self):
        self.assertTrue(fogg._fogg_is_hot_keypress(["_worker", "12345"]))
        self.assertTrue(fogg._fogg_is_hot_keypress(["_dictate_worker", "12345"]))
        self.assertFalse(fogg._fogg_is_hot_keypress(["_worker"]))
        self.assertFalse(fogg._fogg_is_hot_keypress(["_worker", "1", "2"]))

        check_code = (
            f"import sys\n"
            f"p = {os.path.join(HERE, 'fogg')!r}\n"
            f"sys.argv = [p, '_worker', 'no-such-session']\n"
            f"ns = {{'__file__': p, '__name__': '__main__'}}\n"
            f"try:\n"
            f"    exec(compile(open(p).read(), p, 'exec'), ns)\n"
            f"except SystemExit as e:\n"
            f"    assert e.code == 0, e.code\n"
            f"loaded = set(ns['_FOGG_LOADED_PARTS'])\n"
            f"assert 'router.py' not in loaded and 'skills.py' not in loaded and 'harness_cli.py' not in loaded and 'evolve_logs.py' not in loaded, loaded\n"
        )
        env = dict(os.environ, FOGG_CONFIG=self.cfg_path, FOGG_RUN=self.run_dir, FOGG_STATE=self.state_dir)
        p = subprocess.run([sys.executable, "-c", check_code], env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr or p.stdout)

    def test_cmd_worker_loads_cold_parts_after_live_start_and_before_when_wizard_active(self):
        # Case A: no setup_wizard.json -> live.start() runs FIRST, then sync main-thread cold load + live.cfg reload.
        events = []
        sess = "901001"
        cfg_light = self._cfg(include_routes=False)
        cfg_full = self._cfg(include_routes=True)
        worker_tid = [None]
        seen_live = []

        class _FakeLive:
            def __init__(self, c, s, **kw):
                self.cfg = c
                self.last_text = ""
                self.final_ok = True
                seen_live.append(self)

            def start(self):
                events.append(("live.start", threading.get_ident(), self.cfg.get("_routes_loaded")))
                return True

            def stop(self):
                return ""

            def finalize(self):
                return ""

        def _fake_ensure():
            events.append(("ensure_all_parts", threading.get_ident()))

        def _fake_load_cfg(include_routes=True):
            events.append(("load_config", include_routes, threading.get_ident()))
            return cfg_full

        fogg.write("recording", sess)
        fogg.write("release", sess)
        with mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "_fogg_ensure_all_parts", side_effect=_fake_ensure), \
             mock.patch.object(fogg, "load_config", side_effect=_fake_load_cfg), \
             mock.patch.object(fogg, "finish", side_effect=lambda *a, **k: fogg.remove("recording")), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"):
            worker_tid[0] = threading.get_ident()
            rc = fogg.cmd_worker(cfg_light, sess)
        self.assertEqual(rc, 0)
        self.assertEqual([e[0] for e in events[:3]], ["live.start", "ensure_all_parts", "load_config"])
        self.assertEqual(events[0][2], False)
        self.assertEqual(events[1][1], worker_tid[0])
        self.assertEqual(events[2][1], True)
        self.assertEqual(events[2][2], worker_tid[0])
        self.assertIs(seen_live[0].cfg, cfg_full)

        # Case B: setup_wizard.json exists -> cold load + full config BEFORE live.start().
        events.clear()
        seen_live.clear()
        with open(os.path.join(self.run_dir, "setup_wizard.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        sess2 = "901002"
        fogg.write("recording", sess2)
        fogg.write("release", sess2)
        with mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "_fogg_ensure_all_parts", side_effect=_fake_ensure), \
             mock.patch.object(fogg, "load_config", side_effect=_fake_load_cfg), \
             mock.patch.object(fogg, "finish", side_effect=lambda *a, **k: fogg.remove("recording")), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"):
            rc2 = fogg.cmd_worker(cfg_light, sess2)
        self.assertEqual(rc2, 0)
        self.assertEqual([e[0] for e in events[:3]], ["ensure_all_parts", "load_config", "live.start"])
        self.assertEqual(events[2][2], True)

    # 2. `after_start()` & `RUN/cmd_ep` endpoint caching -----------------------

    def test_start_recording_caches_cmd_ep_and_worker_reuses_without_systemctl_prewarm(self):
        cfg = self._cfg(voice_enabled=True)
        cfg["voice"]["url"] = "http://127.0.0.1:18999/stream"
        sess = "902001"
        ep_info = {"endpoint": "unix:///tmp/fake-stt.sock", "streaming": True, "loaded": True}

        with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "subtitles_endpoint_info", return_value=ep_info) as m_info, \
             mock.patch.object(fogg, "prewarm_endpoint_now", return_value=True) as m_prewarm:
            fogg.start_recording(sess, cfg=cfg)
        m_info.assert_called_once_with(cfg)
        m_prewarm.assert_called_once_with("unix:///tmp/fake-stt.sock")

        cached = fogg._read_json(fogg.path("cmd_ep"), default={})
        self.assertEqual(cached.get("session"), sess)
        self.assertEqual(cached.get("endpoint"), "unix:///tmp/fake-stt.sock")
        self.assertIs(cached.get("streaming"), True)
        self.assertIs(cached.get("loaded"), True)
        self.assertIn("ts", cached)

        # Freshness check rejects stale (>10s) and mismatched sessions.
        self.assertEqual(fogg._read_fresh_cmd_ep(sess), ("unix:///tmp/fake-stt.sock", True, True))
        self.assertEqual(fogg._read_fresh_cmd_ep("other-sess"), (None, None, None))
        fogg._write_json_atomic(fogg.path("cmd_ep"), {**cached, "ts": time.time() - 15.0})
        self.assertEqual(fogg._read_fresh_cmd_ep(sess), (None, None, None))

        # Restore fresh cache and verify cmd_worker passes endpoint/streaming/loaded to LiveSubtitles,
        # skips prewarm_voice_models(stt=True), and uses prewarm_endpoint_now for TTS with zero systemctl calls.
        fogg._write_json_atomic(fogg.path("cmd_ep"), {**cached, "ts": time.time()})
        captured_kw = {}

        class _CaptureLive:
            def __init__(self, c, s, **kw):
                captured_kw.update(kw)
                self.cfg = c
                self.last_text = ""
                self.final_ok = True

            def start(self):
                return True

            def stop(self):
                return ""

            def finalize(self):
                return ""

        fogg.write("release", sess)
        with mock.patch.object(fogg, "LiveSubtitles", _CaptureLive), \
             mock.patch.object(fogg, "prewarm_voice_models", side_effect=AssertionError("must not call prewarm_voice_models")), \
             mock.patch.object(fogg, "_systemctl", side_effect=AssertionError("must not spawn systemctl")), \
             mock.patch.object(fogg, "prewarm_endpoint_now", return_value=True) as m_tts_warm, \
             mock.patch.object(fogg, "finish", side_effect=lambda *a, **k: fogg.remove("recording")), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"):
            self.assertEqual(fogg.cmd_worker(cfg, sess), 0)

        self.assertEqual(captured_kw.get("endpoint"), "unix:///tmp/fake-stt.sock")
        self.assertIs(captured_kw.get("streaming"), True)
        self.assertIs(captured_kw.get("loaded"), True)
        self.assertIsInstance(captured_kw.get("spark"), fogg.Spark)
        m_tts_warm.assert_called_once_with("http://127.0.0.1:18999/stream")
        self.assertFalse(os.path.exists(fogg.path("cmd_ep")))

        # Error in start_recording clears any stale cmd_ep.
        fogg._write_json_atomic(fogg.path("cmd_ep"), cached)
        with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "subtitles_endpoint_info", return_value={"endpoint": None, "streaming": False, "loaded": False}), \
             mock.patch.object(fogg, "ensure_stt_ready_background"), \
             mock.patch.object(fogg, "read_stt_install_progress", return_value={"active": False}):
            with self.assertRaises(fogg.Problem):
                fogg.start_recording("902002", cfg=cfg)
        self.assertFalse(os.path.exists(fogg.path("cmd_ep")))

    def test_after_start_spawns_worker_before_overlay_listening(self):
        cfg = self._cfg()
        sess = "902100"
        fogg.write("recording", sess)
        order = []

        with mock.patch.object(fogg, "spawn", side_effect=lambda argv, *_a, **_k: order.append(("spawn", argv))), \
             mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: order.append(("overlay", st)) or True):
            fogg.after_start(cfg, sess)

        self.assertEqual(len(order), 2)
        self.assertEqual(order[0][0], "spawn")
        self.assertEqual(order[0][1][-2:], ["_worker", sess])
        self.assertEqual(order[1], ("overlay", "listening"))

    # 3. Async `ready_brain()` in `cmd_worker` ---------------------------------

    def test_async_ready_brain_skips_short_holds_never_blocks_fast_path_and_closes_nowait(self):
        cfg = self._cfg()
        routes = fogg.routes_of(cfg)

        # A: Short fast-path release (<250ms) never invokes ready_brain at all.
        sess = "903001"
        fogg.write("recording", sess)

        class _FastLive:
            def __init__(self, *a, **kw):
                self.cfg = cfg
                self.last_text = "volume up"
                self.final_ok = True

            def start(self):
                return True

            def stop(self):
                return self.last_text

            def finalize(self):
                return self.last_text

        fogg.write("release", sess)
        with mock.patch.object(fogg, "LiveSubtitles", _FastLive), \
             mock.patch.object(fogg, "ready_brain", side_effect=AssertionError("must not warm on fast-path")), \
             mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"):
            self.assertEqual(fogg.cmd_worker(cfg, sess), 0)

        # B: Slow in-flight ready_brain does NOT block fast-path decide(); late brain closes with wait=False.
        unblock = threading.Event()
        late_closed = threading.Event()
        close_waits = []

        class _StubBrain:
            def close(self, wait=False):
                close_waits.append(wait)
                late_closed.set()

        def _slow_ready():
            unblock.wait(timeout=2.0)
            return _StubBrain()

        db = fogg._DeferredBrain()
        db.start(_slow_ready)
        t0 = time.monotonic()
        calls, facts = fogg.decide(cfg, routes, "pause", {}, brain=db)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.2, "fast-path must not wait for in-flight ready_brain")
        self.assertEqual(calls, [("media", {"action": "play_pause"})])
        self.assertTrue(facts.get("fast_path"))
        unblock.set()
        self.assertTrue(late_closed.wait(timeout=1.0))
        self.assertEqual(close_waits, [False])

        # C: Non-fast-path partial kicks off async ready_brain; cancelling worker closes unused handle with wait=False.
        close_waits.clear()
        warmed = threading.Event()

        class _SlowPartialLive:
            def __init__(self, *a, **kw):
                self.cfg = cfg
                self.last_text = "what is the capital of norway"
                self.final_ok = True

            def start(self):
                return True

            def stop(self):
                return ""

            def finalize(self):
                return ""

        def _make_stub_brain(_c, _r):
            warmed.set()
            return _StubBrain()

        sess2 = "903002"
        fogg.write("recording", sess2)
        with mock.patch.object(fogg, "LiveSubtitles", _SlowPartialLive), \
             mock.patch.object(fogg, "ready_brain", side_effect=_make_stub_brain), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"):
            wt = threading.Thread(target=fogg.cmd_worker, args=(cfg, sess2), daemon=True)
            wt.start()
            self.assertTrue(warmed.wait(timeout=1.0))
            time.sleep(0.03)
            fogg.remove("recording")
            fogg._signal_worker(sess2)
            wt.join(timeout=2.0)
        self.assertEqual(close_waits, [False])

        # D: Backward compatibility with pre-created brain passed directly to handle().
        pre_brain = mock.MagicMock()
        with mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "focused_window", return_value={}):
            fogg.handle(cfg, "volume up", brain=pre_brain)
        pre_brain.close.assert_called_once()

    # 4. `SIGUSR1` instant wake & `audio_defer_thread` -------------------------

    def test_sigusr1_signal_worker_and_release_poll_and_audio_defer_overlap(self):
        sess = "904001"
        # Missing/stale PID never crashes.
        fogg.remove("worker")
        self.assertFalse(fogg._signal_worker(sess))
        fogg.write("worker", f"999999999 {sess}")
        self.assertFalse(fogg._signal_worker(sess))

        # Valid PID sends SIGUSR1.
        fogg.write("worker", f"424242 {sess}")
        with mock.patch("os.kill") as m_kill:
            self.assertTrue(fogg._signal_worker(sess))
            m_kill.assert_called_once_with(424242, signal.SIGUSR1)

        # release() calls _signal_worker and polls at 5ms.
        fogg.write("recording", sess)
        sleep_args = []
        poll_n = [0]

        def _fake_sleep(dt):
            sleep_args.append(dt)
            poll_n[0] += 1
            if poll_n[0] >= 2:
                fogg.write("claimed", sess)

        with mock.patch.object(fogg, "worker_alive", return_value=True), \
             mock.patch.object(fogg, "_signal_worker", return_value=True) as m_sig, \
             mock.patch("time.sleep", side_effect=_fake_sleep), \
             mock.patch.object(fogg, "finish") as m_fin:
            fogg.release(self._cfg())
        m_sig.assert_called_once_with(sess)
        self.assertEqual(sleep_args, [0.005, 0.005])
        m_fin.assert_not_called()

        # audio_defer_thread does NOT block before live.finalize(), but IS synced before finish()/finally audio_release.
        cfg = self._cfg()
        cfg["keys"]["double_tap_action"] = "mute_voice"
        sess2 = "904002"
        fogg.write("recording", sess2)
        defer_release_gate = threading.Event()
        defer_exited = threading.Event()
        finalize_saw_defer_alive = []
        finish_saw_defer_alive = []

        def _slow_defer(_cfg, _sess, stop_ev):
            def _run():
                stop_ev.wait(timeout=1.0)
                defer_release_gate.wait(timeout=1.0)
                defer_exited.set()

            t = threading.Thread(target=_run, daemon=True)
            t.start()
            return t

        holder_thread = [None]

        def _wrap_defer(c, s, ev):
            t = _slow_defer(c, s, ev)
            holder_thread[0] = t
            return t

        class _OverlapLive:
            def __init__(self, *a, **kw):
                self.cfg = cfg
                self.last_text = "mute"
                self.final_ok = True

            def start(self):
                return True

            def stop(self):
                return ""

            def finalize(self):
                # At finalize() entry, defer thread MUST still be alive (no pre-finalize join!).
                finalize_saw_defer_alive.append(bool(holder_thread[0] and holder_thread[0].is_alive()))
                defer_release_gate.set()
                return "mute"

        def _check_finish(*a, **kw):
            finish_saw_defer_alive.append(bool(holder_thread[0] and holder_thread[0].is_alive()))
            fogg.remove("recording")

        fogg.write("release", sess2)
        with mock.patch.object(fogg, "LiveSubtitles", _OverlapLive), \
             mock.patch.object(fogg, "_start_deferred_key_audio_hold", side_effect=_wrap_defer), \
             mock.patch.object(fogg, "finish", side_effect=_check_finish), \
             mock.patch.object(fogg, "audio_release"):
            self.assertEqual(fogg.cmd_worker(cfg, sess2), 0)

        self.assertEqual(finalize_saw_defer_alive, [True], "audio_defer_thread must NOT block before live.finalize()")
        self.assertEqual(finish_saw_defer_alive, [False], "audio_defer_thread must be synced before finish()")
        self.assertTrue(defer_exited.is_set())

    # 5. Persistent shared `Spark()` & `state_changed` flag --------------------

    def test_shared_spark_single_connection_dedupes_thinking_respects_mock_and_state_changed(self):
        cfg = self._cfg()
        sess = "905001"
        fogg.write("recording", sess)
        fogg.write("release", sess)
        self.server.messages.clear()
        conns_before = self.server.connections

        class _SparkLive:
            def __init__(self, c, s, **kw):
                self.cfg = c
                self.spark = kw.get("spark")
                self.last_text = "volume up"
                self.final_ok = True

            def start(self):
                if self.spark is not None:
                    self.spark.send({"state": "level", "level": 0.2})
                return True

            def stop(self):
                return ""

            def finalize(self):
                return "volume up"

        with mock.patch.object(fogg, "LiveSubtitles", _SparkLive), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "volume_run", return_value={"kind": "action", "label": "Volume · +5%", "silent": True}), \
             mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"):
            self.assertEqual(fogg.cmd_worker(cfg, sess), 0)

        # Wait briefly for FakeOverlayServer's reader thread to drain the AF_UNIX socket on slower CI VMs.
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and not any(m.get("state") == "idle" for m in self.server.messages):
            time.sleep(0.01)

        # Entire turn (level + idle + close) used ONE persistent Spark connection with ZERO release-time
        # `thinking` flash on fast-path! `volume` is silent (OSD-backed) -> idle with state_changed=False.
        self.assertEqual(self.server.connections - conns_before, 1)
        thinking_msgs = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertEqual(thinking_msgs, [], f"fast-path must emit zero thinking flash, got {thinking_msgs}")
        done_msgs = [m for m in self.server.messages if m.get("state") == "done"]
        self.assertEqual(done_msgs, [])
        idle_msgs = [m for m in self.server.messages if m.get("state") == "idle"]
        self.assertEqual(len(idle_msgs), 1)
        self.assertIs(idle_msgs[0].get("state_changed"), False)
        self.assertIs(idle_msgs[0].get("fast"), True)

        # Mocked `fogg.overlay` intercepts calls even when a Spark is passed (_ORIG_OVERLAY guard),
        # and fast-path `handle()` emits ZERO "thinking" flash events.
        mock_events = []
        sp = fogg.Spark()
        try:
            with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: mock_events.append((st, kw)) or True), \
                 mock.patch.object(fogg, "focused_window", return_value={}), \
                 mock.patch.object(fogg, "volume_run", return_value={"kind": "action", "label": "Volume · +5%", "silent": True}):
                fogg.handle(cfg, "volume up", spark=sp)
        finally:
            sp.close()
        self.assertFalse(any(st == "thinking" for st, _ in mock_events))
        self.assertTrue(any(st == "idle" and kw.get("state_changed") is False for st, kw in mock_events))

        # Verify state_changed=False for stateless routes and True for state-mutating routes.
        stateless_cases = [
            ("volume", {"change": "up"}),
            ("media", {"action": "next"}),
            ("workspace", {"number": "2"}),
            ("window", {"action": "fullscreen"}),
            ("answer", {"text": "42."}),
            ("ignore", {}),
        ]
        for rname, rargs in stateless_cases:
            ev_list = []
            with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: ev_list.append((st, kw)) or True), \
                 mock.patch.object(fogg, "focused_window", return_value={}), \
                 mock.patch.object(fogg, "volume_run", return_value={"kind": "action", "label": "Volume · +5%", "silent": True}), \
                 mock.patch.object(fogg, "run_command"), \
                 mock.patch.object(fogg, "decide", return_value=([(rname, rargs)], {"model_ms": 1})):
                fogg.handle(cfg, "test cmd")
            finals = [(st, kw) for st, kw in ev_list if st in ("done", "idle")]
            self.assertTrue(finals, rname)
            self.assertIs(finals[-1][1].get("state_changed"), False, f"{rname} should have state_changed=False")

        mutating_cases = [
            ("notes", {"op": "add", "text": "buy milk"}),
            ("voice", {"state": "off"}),
            ("task", {"op": "list"}),
            ("memory", {"op": "status"}),
            ("timer", {"op": "status"}),
            ("wake_word", {"state": "on"}),
        ]
        for rname, rargs in mutating_cases:
            ev_list = []
            with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: ev_list.append((st, kw)) or True), \
                 mock.patch.object(fogg, "focused_window", return_value={}), \
                 mock.patch.object(fogg, "run_command"), \
                 mock.patch.object(fogg, "perform", return_value={"kind": "action", "label": "Updated"}), \
                 mock.patch.object(fogg, "decide", return_value=([(rname, rargs)], {"model_ms": 1})):
                fogg.handle(cfg, "mutate cmd")
            finals = [(st, kw) for st, kw in ev_list if st in ("done", "idle")]
            self.assertTrue(finals, rname)
            self.assertIs(finals[-1][1].get("state_changed"), True, f"{rname} should have state_changed=True")

    # 6. `recent_exchanges()` tail-read & deferring past fast-path -------------

    def test_recent_exchanges_64k_tail_read_and_deferred_past_fast_path(self):
        now_s = time.strftime("%Y-%m-%d %H:%M:%S")
        # Write >150 KiB of older entries with multi-byte UTF-8 characters across the 64 KiB boundary.
        with open(self.log_path, "w", encoding="utf-8") as fh:
            for i in range(600):
                fh.write(json.dumps({
                    "time": now_s,
                    "heard": f"old turn {i} — café naïve " + ("x" * 240),
                    "did": [{"route": "answer", "args": {"text": f"reply {i}"}}],
                }, ensure_ascii=False) + "\n")
            fh.write(json.dumps({
                "time": now_s,
                "heard": "tail penultimate",
                "did": [{"route": "answer", "args": {"text": "Want me to proceed?"}}],
            }) + "\n")
            fh.write(json.dumps({
                "time": now_s,
                "heard": "tail latest",
                "did": [{"route": "answer", "args": {"text": "Should I delete the temp file?"}}],
            }) + "\n")
        self.assertGreater(os.path.getsize(self.log_path), 140_000)

        out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 2}})
        self.assertIn("tail penultimate", out)
        self.assertIn("tail latest", out)
        self.assertNotIn("old turn 0", out)

        # Fast-path turn in handle() must NOT call recent_exchanges().
        cfg = self._cfg()
        with mock.patch.object(fogg, "recent_exchanges", side_effect=AssertionError("must not read log on fast-path")), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "run_command"):
            ev = fogg.handle(cfg, "volume up")
        self.assertTrue(ev.get("fast_path"))

        # "yes" after a recent assistant question loads recent_exchanges() for routing,
        # but MUST NOT bypass risk checks for a newly selected action without a saved pending confirmation.
        seen_confirmed = []
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "decide", return_value=([("lock", {})], {"model_ms": 5})) as m_dec, \
             mock.patch.object(fogg, "perform", side_effect=lambda *a, **kw: (seen_confirmed.append(kw.get("confirmed")), {"kind": "action", "label": "Locked"})[1]):
            ev_q = fogg.handle(cfg, "yes")
        self.assertTrue(ev_q.get("confirmation_pending"))
        self.assertEqual(seen_confirmed, [])
        self.assertIn("Should I delete the temp file?", m_dec.call_args[0][5])

    # 7. `run_command(argv)` `_hypr_ipc` & launcher fast-poll ------------------

    def test_run_command_single_arg_hypr_ipc_and_launcher_fast_poll(self):
        # Strictly 1-arg signature preserved.
        params = list(inspect.signature(fogg.run_command).parameters.values())
        self.assertEqual([p.name for p in params], ["argv"])

        # Intercepts hyprctl dispatch via _hypr_ipc without spawning Popen.
        with mock.patch.object(fogg, "_hypr_ipc", return_value="ok\n") as m_ipc, \
             mock.patch("subprocess.Popen", side_effect=AssertionError("must not spawn hyprctl")):
            fogg.run_command(["hyprctl", "dispatch", "o.workspaces.focus(3)"])
        m_ipc.assert_called_once_with("dispatch o.workspaces.focus(3)")

        # Non-"ok" IPC response raises Problem("hyprctl failed").
        with mock.patch.object(fogg, "_hypr_ipc", return_value="Invalid dispatcher"):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.run_command(["/usr/bin/hyprctl", "dispatch", "badcmd"])
        self.assertEqual(str(ctx.exception), "hyprctl failed")

        # Fallback to Popen when _hypr_ipc returns None (e.g. FOGG_NO_HYPR_SOCKET=1).
        fake_p = mock.MagicMock()
        fake_p.wait.return_value = 0
        with mock.patch.object(fogg, "_hypr_ipc", return_value=None), \
             mock.patch("subprocess.Popen", return_value=fake_p) as m_popen:
            fogg.run_command(["hyprctl", "dispatch", "fullscreen", "0"])
        m_popen.assert_called_once()
        fake_p.wait.assert_called_once_with(timeout=0.8)

        # Fire-and-forget launchers & Omarchy toggles use 0.03s fast-fail poll; sync/other commands keep 0.8s.
        for fast_cmd in (
            ["uwsm-app", "--", "firefox.desktop"],
            ["/usr/bin/omarchy-launch-browser", "https://example.com"],
            ["omarchy-launch-terminal", "bash"],
            ["omarchy-agent-prompt", "fix bug"],
            ["omarchy-audio-output-volume", "raise"],
            ["omarchy-toggle-nightlight"],
            ["omarchy-theme-set", "tokyo-night"],
        ):
            fp = mock.MagicMock()
            fp.wait.side_effect = subprocess.TimeoutExpired(fast_cmd, 0.03)
            with mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), \
                 mock.patch("subprocess.Popen", return_value=fp):
                fogg.run_command(fast_cmd)
            fp.wait.assert_called_once_with(timeout=0.03)

        for normal_cmd in (
            ["omarchy-shell", "media", "playPause"],
            ["fogg", "wake", "on"],
            ["omarchy-reminder", "5", "tea"],
            ["omarchy-capture-screenshot", "smart"],
            ["omarchy-system-lock"],
        ):
            np = mock.MagicMock()
            np.wait.return_value = 0
            with mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), \
                 mock.patch("subprocess.Popen", return_value=np):
                fogg.run_command(normal_cmd)
            np.wait.assert_called_once_with(timeout=0.8)

    # 8. Cross-boundary regressions (handoff >3s & early worker crash) ---------

    def test_finish_acquires_turn_hold_before_clearing_recording_so_over_3s_handoff_skips_probes(self):
        cfg = self._cfg()
        cfg["audio"] = {"pause_other": True, "resume": True, "ignore": []}
        sess = "908001"
        fogg.write("recording", sess)

        # Simulate a 5s-old active `fogg-key` hold (older than _audio_prune's 3s no-recording cutoff,
        # but well within the 30s turn_handoff window).
        five_s_ago = time.time() - 5.0
        fogg._audio_save({
            "holders": {"fogg-key": {"pid": 0, "at": five_s_ago}},
            "mpris": ["org.mpris.MediaPlayer2.spotify"],
            "audible": True,
            "paused_at": five_s_ago,
        })

        with mock.patch.object(fogg, "worker_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", side_effect=AssertionError("must skip redundant pactl probe")) as m_other, \
             mock.patch.object(fogg, "_mpris_pause_playing", side_effect=AssertionError("must skip redundant busctl probe")) as m_pause, \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "listener_alive", return_value=False):
            fogg.finish(cfg, session=sess, preheard="volume up")

        m_other.assert_not_called()
        m_pause.assert_not_called()
        self.assertEqual(fogg.read("recording"), "")

    def test_cmd_worker_early_exception_loads_cold_parts_before_crash_recovery(self):
        cfg_light = self._cfg(include_routes=False)
        sess = "908002"
        fogg.write("recording", sess)
        events = []

        def _ensure():
            events.append("ensure")

        def _recover(c, exc, by_voice=False):
            events.append(("recover", str(exc)))

        with mock.patch.object(fogg, "LiveSubtitles", side_effect=RuntimeError("early mic crash")), \
             mock.patch.object(fogg, "_fogg_ensure_all_parts", side_effect=_ensure), \
             mock.patch.object(fogg, "_recover_from_crash", side_effect=_recover), \
             mock.patch.object(fogg, "audio_release"):
            rc = fogg.cmd_worker(cfg_light, sess)

        self.assertEqual(rc, 0)
        self.assertEqual(events, ["ensure", ("recover", "early mic crash")])
        self.assertEqual(fogg.read("recording"), "")


if __name__ == "__main__":
    unittest.main()
