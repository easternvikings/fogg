#!/usr/bin/env python3
"""Offline unit tests for Tier 1 auxiliary/skills/memory/provider/audio latency fixes."""

import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import fogg  # noqa: E402


class WizardImportGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.run_dir, exist_ok=True)

    def test_match_live_wizard_fast_path_skips_import_when_state_file_missing(self):
        cfg = {"wake": {"words": ["fogg", "fog"]}}
        with mock.patch.object(fogg, "RUN", self.run_dir), \
             mock.patch.object(fogg, "_onboarding_wizard_mod", side_effect=AssertionError("must not import onboarding_wizard")), \
             mock.patch.object(fogg, "setup_wizard_ipc", side_effect=AssertionError("must not construct WizardIPC")):
            self.assertIsNone(fogg._match_live_wizard_fast_path(cfg, "skip"))
            self.assertIsNone(fogg._match_live_wizard_fast_path(cfg, "close setup", window={"class": "dev.fogg.Setup"}))

    def test_match_live_wizard_fast_path_matches_when_state_file_exists_and_alive(self):
        cfg = {"wake": {"words": ["fogg", "fog"]}}
        with mock.patch.object(fogg, "RUN", self.run_dir):
            ipc = fogg.setup_wizard_ipc()
            ipc.write_state({"mode": "orb_tour", "step": "voice_tune", "pid": os.getpid()})
            hit = fogg._match_live_wizard_fast_path(cfg, "skip", window={"class": "foot"})
            self.assertEqual(hit, ("skip", ""))


class SkillsIpcAndTailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_hypr_dispatch_prefers_ipc_and_tries_fallback_expr_on_error(self):
        seen_ipc = []

        def fake_ipc(cmd, timeout=1.5):
            seen_ipc.append(cmd)
            if "hl.dsp.focus" in cmd:
                return 'Invalid dispatcher, requested "hl.dsp.focus" does not exist'
            return "ok\n"

        with mock.patch.object(fogg, "_hypr_ipc", side_effect=fake_ipc), \
             mock.patch("subprocess.run", side_effect=AssertionError("must not spawn hyprctl when IPC succeeds")):
            ok = fogg._hypr_dispatch(
                'hl.dsp.focus({ window = "address:0x123" })',
                fallback=["dispatch", "focuswindow", "address:0x123"],
            )
        self.assertTrue(ok)
        self.assertEqual(
            seen_ipc,
            [
                'dispatch hl.dsp.focus({ window = "address:0x123" })',
                "dispatch focuswindow address:0x123",
            ],
        )

        # Returns False if all IPC replies are non-"ok".
        with mock.patch.object(fogg, "_hypr_ipc", return_value="Window not found"), \
             mock.patch("subprocess.run", side_effect=AssertionError("must not spawn hyprctl after live IPC reply")):
            self.assertFalse(fogg._hypr_dispatch(["dispatch", "closewindow", "address:0xdead"]))

    def test_hypr_dispatch_falls_back_to_subprocess_preserving_multi_arg_tokens(self):
        sub_calls = []

        def fake_run(argv, **kw):
            sub_calls.append(argv)
            if "hl.dsp.window.close()" in argv:
                return mock.MagicMock(returncode=0, stdout="Invalid dispatcher\n")
            return mock.MagicMock(returncode=0, stdout="ok\n")

        with mock.patch.object(fogg, "_hypr_ipc", return_value=None), \
             mock.patch("subprocess.run", side_effect=fake_run):
            self.assertTrue(fogg._hypr_dispatch(["dispatch", "focuswindow", "address:0xabc"]))
            self.assertTrue(fogg._hypr_dispatch(["dispatch", "closewindow", "address:0xdef"]))
            self.assertTrue(fogg._hypr_dispatch("hl.dsp.window.close()", fallback=["dispatch", "killactive", ""]))

        self.assertEqual(
            sub_calls,
            [
                ["hyprctl", "dispatch", "focuswindow", "address:0xabc"],
                ["hyprctl", "dispatch", "closewindow", "address:0xdef"],
                ["hyprctl", "dispatch", "hl.dsp.window.close()"],
                ["hyprctl", "dispatch", "killactive", ""],
            ],
        )

    def test_hypr_dispatch_over_real_unix_socket(self):
        sock_tmp = tempfile.TemporaryDirectory(prefix="fg-", dir="/tmp")
        self.addCleanup(sock_tmp.cleanup)
        runtime_dir = sock_tmp.name
        sig = "t1"
        sock_dir = os.path.join(runtime_dir, "hypr", sig)
        os.makedirs(sock_dir, exist_ok=True)
        sock_path = os.path.join(sock_dir, ".socket.sock")

        received = []
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(4)
        srv.settimeout(2.0)

        def serve_one():
            try:
                conn, _ = srv.accept()
                with conn:
                    data = conn.recv(4096).decode("utf-8", "replace")
                    received.append(data)
                    conn.sendall(b"ok")
            finally:
                srv.close()

        t = threading.Thread(target=serve_one, daemon=True)
        t.start()
        try:
            env = {k: v for k, v in os.environ.items() if k != "FOGG_NO_HYPR_SOCKET"}
            env["HYPRLAND_INSTANCE_SIGNATURE"] = sig
            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(fogg, "RUNTIME", runtime_dir), \
                 mock.patch("subprocess.run", side_effect=AssertionError("must use AF_UNIX socket directly")):
                self.assertTrue(fogg._hypr_dispatch(["dispatch", "closewindow", "address:0x77"]))
        finally:
            t.join(timeout=2.0)
        self.assertEqual(received, ["dispatch closewindow address:0x77"])

    def test_tail_lines_edge_cases_and_bounded_large_log_reads(self):
        missing = os.path.join(self.tmp.name, "missing.jsonl")
        self.assertEqual(fogg._tail_lines(missing, 10), [])

        empty = os.path.join(self.tmp.name, "empty.jsonl")
        with open(empty, "wb") as fh:
            fh.write(b"")
        self.assertEqual(fogg._tail_lines(empty, 10), [])

        # Multi-byte UTF-8, U+2028 line separator inside JSON, no trailing newline, tiny chunk_size=17.
        tricky = os.path.join(self.tmp.name, "tricky.jsonl")
        sample_lines = [
            json.dumps({"i": i, "txt": f"žodis… 🚀 line\u2028{i}"}, ensure_ascii=False)
            for i in range(12)
        ]
        with open(tricky, "wb") as fh:
            fh.write("\n".join(sample_lines).encode("utf-8"))
        self.assertEqual(fogg._tail_lines(tricky, 5, chunk_size=17), sample_lines[-5:])
        self.assertEqual(fogg._tail_lines(tricky, 50, chunk_size=17), sample_lines)

        # Large log.jsonl (>2 MB, 6,000 lines): recent_replies & conversation_history stay fast and exact.
        big_log = os.path.join(self.tmp.name, "log.jsonl")
        pad = "x" * 300
        with open(big_log, "w", encoding="utf-8") as fh:
            for i in range(6000):
                fh.write(json.dumps({
                    "time": f"2026-01-01 00:00:{i % 60:02d}",
                    "heard": f"question {i}",
                    "did": [{"route": "answer", "args": {"text": f"reply {i} {pad}"}}],
                }) + "\n")

        t0 = time.perf_counter()
        tail_400 = fogg._tail_lines(big_log, 400)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(len(tail_400), 400)
        self.assertEqual(json.loads(tail_400[0])["heard"], "question 5600")
        self.assertEqual(json.loads(tail_400[-1])["heard"], "question 5999")
        self.assertLess(elapsed_ms, 200.0)

        with mock.patch.object(fogg, "LOG", big_log), \
             mock.patch.object(fogg, "STATE_DIR", self.tmp.name):
            reps = fogg.recent_replies(limit=3)
            self.assertEqual([r["heard"] for r in reps], ["question 5999", "question 5998", "question 5997"])
            hist = fogg.conversation_history(limit=4)
            self.assertEqual([h["heard"] for h in hist], ["question 5996", "question 5997", "question 5998", "question 5999"])


class MemoryRouterReadOnlyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)

    def test_memory_router_context_is_strictly_readonly_on_expired_slots(self):
        cfg = {"memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 60}}
        now_t = time.time()
        with mock.patch.object(fogg, "STATE_DIR", self.state_dir), \
             mock.patch.object(fogg, "RUN", self.run_dir):
            # Missing working_tasks.json returns "" without acquiring memory.lock or touching SQLite.
            with mock.patch.object(fogg, "locked", side_effect=AssertionError("must not acquire lock when file missing")), \
                 mock.patch.object(fogg, "_memory_db_connect", side_effect=AssertionError("must not open SQLite")):
                self.assertEqual(fogg.memory_router_context(cfg), "")

            # Seed one active slot, one expired slot, and one done slot directly in working_tasks.json.
            fogg._memory_save_raw({
                "slots": [
                    {
                        "id": "act-1111",
                        "goal": "Refactor Hyprland IPC dispatch",
                        "status": "in_progress",
                        "next_step": "run unit tests",
                        "updated_at": now_t - 10,
                    },
                    {
                        "id": "exp-2222",
                        "goal": "Old expired WirePlumber debugging",
                        "status": "in_progress",
                        "next_step": "check logs",
                        "updated_at": now_t - 600,
                    },
                    {
                        "id": "don-3333",
                        "goal": "Already completed font tweak",
                        "status": "done",
                        "updated_at": now_t - 5,
                    },
                ],
                "last_slot_id": "act-1111",
                "focused_slot_id": "act-1111",
            })
            wpath = fogg.memory_working_path()
            with open(wpath, "rb") as fh:
                before_bytes = fh.read()

            # Routing context must filter expired/done in-memory with ZERO locks, writes, or SQLite opens.
            with mock.patch.object(fogg, "locked", side_effect=AssertionError("must not acquire write lock during routing")), \
                 mock.patch.object(fogg, "_memory_save_raw", side_effect=AssertionError("must not write working_tasks.json during routing")), \
                 mock.patch.object(fogg, "memory_archive_slot", side_effect=AssertionError("must not archive during routing")), \
                 mock.patch.object(fogg, "_memory_db_connect", side_effect=AssertionError("must not open SQLite during routing")):
                ctx = fogg.memory_router_context(cfg)

            self.assertIn("act-1111", ctx)
            self.assertIn("Refactor Hyprland IPC dispatch", ctx)
            self.assertNotIn("exp-2222", ctx)
            self.assertNotIn("don-3333", ctx)
            self.assertFalse(os.path.exists(fogg.memory_db_path()))
            with open(wpath, "rb") as fh:
                self.assertEqual(fh.read(), before_bytes)

            # Deferred archival still runs cleanly on write/prune path (memory_working_slots).
            active = fogg.memory_working_slots(cfg)
            self.assertEqual([s["id"] for s in active], ["act-1111"])
            self.assertTrue(os.path.exists(fogg.memory_db_path()))
            hits = fogg.memory_search(cfg, "WirePlumber debugging")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["task_id"], "exp-2222")

            # Schema version is persisted so subsequent connects skip DDL.
            conn = sqlite3.connect(fogg.memory_db_path())
            try:
                ver = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
            self.assertGreaterEqual(ver, 1)


class ProviderOrderingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        self.fp = fogg._providers()

    def _client(self, cfg, provider="claude"):
        return self.fp.ModelClient(
            cfg,
            provider=provider,
            config_dir=self.cfg_dir,
            run_dir=self.run_dir,
            claude_brain_factory=lambda *a, **kw: None,
            allow_fallback=True,
        )

    def test_single_omarchy_summary_and_skips_local_probe_when_primary_healthy(self):
        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "auto",
                "gemini": {"api_key": "AIzaSyTier1DedupeTestKey1234"},
            }
        }
        client = self._client(cfg, "claude")

        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(self.fp, "omarchy_agents_summary", return_value={}) as m_omap, \
             mock.patch.object(self.fp, "_local_endpoint_tcp_reachable", side_effect=AssertionError("must not TCP-probe local when primary is healthy")):
            order, primary_cd = client._ordered_attempt_providers()
        self.assertEqual(order, ["claude", "gemini"])
        self.assertIsNone(primary_cd)
        self.assertEqual(m_omap.call_count, 1)

        # effective_model_status also calls omarchy_agents_summary only once.
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(self.fp, "omarchy_agents_summary", return_value={}) as m_omap2:
            st = self.fp.effective_model_status(cfg, config_dir=self.cfg_dir, run_dir=self.run_dir, probe_local=False)
        self.assertEqual(st["provider"], "claude")
        self.assertEqual(m_omap2.call_count, 1)

    def test_fallback_off_skips_omarchy_summary_and_local_probe(self):
        cfg = {"model": {"provider": "claude", "fallback": "off"}}
        client = self._client(cfg, "claude")
        with mock.patch.object(self.fp, "omarchy_agents_summary", side_effect=AssertionError("must not scan omarchy usage when fallback=off")), \
             mock.patch.object(self.fp, "_local_endpoint_tcp_reachable", side_effect=AssertionError("must not probe local when fallback=off")):
            order, primary_cd = client._ordered_attempt_providers()
        self.assertEqual(order, ["claude"])
        self.assertIsNone(primary_cd)

    def test_local_probed_when_primary_paused(self):
        cfg = {"model": {"provider": "claude", "fallback": "auto"}}
        self.fp.record_provider_cooldown("claude", "You've hit your 5-hour limit", self.run_dir)
        client = self._client(cfg, "claude")
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(self.fp, "omarchy_agents_summary", return_value={}) as m_omap, \
             mock.patch.object(self.fp, "_local_endpoint_tcp_reachable", return_value=True) as m_tcp:
            order, primary_cd = client._ordered_attempt_providers()
        self.assertEqual(order, ["local", "claude"])
        self.assertIsNotNone(primary_cd)
        self.assertEqual(m_omap.call_count, 1)
        self.assertEqual(m_tcp.call_count, 1)

    def test_local_probed_lazily_on_primary_failure_and_preserves_fallback(self):
        cfg = {"model": {"provider": "claude", "fallback": "auto"}}
        client = self._client(cfg, "claude")
        attempted = []

        def fake_call(child, delta_cb, use_brain):
            attempted.append(child.provider)
            if child.provider == "claude":
                raise RuntimeError("You've hit your 5-hour limit")
            return '{"route": "answer", "args": {"text": "From local."}}', {}

        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(self.fp, "omarchy_agents_summary", return_value={}), \
             mock.patch.object(self.fp, "_local_endpoint_tcp_reachable", return_value=True) as m_tcp:
            text, facts = client._run_with_fallback(fake_call)

        self.assertEqual(attempted, ["claude", "local"])
        self.assertEqual(m_tcp.call_count, 1)
        self.assertIn("From local.", text)
        self.assertEqual(facts.get("provider"), "local")
        self.assertEqual(facts.get("fallback_from"), "claude")

    def test_local_inserted_before_paused_fallback_when_primary_fails(self):
        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "auto",
                "gemini": {"api_key": "AIzaSyTier1PausedFallback1234"},
            }
        }
        self.fp.record_provider_cooldown("gemini", "HTTP 429: rate limit", self.run_dir)
        client = self._client(cfg, "claude")
        attempted = []

        def fake_call(child, delta_cb, use_brain):
            attempted.append(child.provider)
            if child.provider == "claude":
                raise RuntimeError("You've hit your 5-hour limit")
            return '{"route": "answer", "args": {"text": "Healthy local beat paused gemini."}}', {}

        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(self.fp, "omarchy_agents_summary", return_value={}), \
             mock.patch.object(self.fp, "_local_endpoint_tcp_reachable", return_value=True) as m_tcp:
            text, facts = client._run_with_fallback(fake_call)

        self.assertEqual(attempted, ["claude", "local"])
        self.assertEqual(m_tcp.call_count, 1)
        self.assertIn("Healthy local beat paused gemini.", text)
        self.assertEqual(facts.get("provider"), "local")

    def test_local_primary_does_not_redundantly_probe_local(self):
        cfg = {"model": {"provider": "local", "fallback": "auto"}}
        client = self._client(cfg, "local")
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(self.fp, "omarchy_agents_summary", return_value={}), \
             mock.patch.object(self.fp, "_local_endpoint_tcp_reachable", side_effect=AssertionError("local is primary, not a fallback candidate")):
            order, primary_cd = client._ordered_attempt_providers()
        self.assertEqual(order, ["local"])
        self.assertIsNone(primary_cd)


class AudioHandoffAndMediaPollTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)

    def test_audio_hold_skips_probes_on_key_and_wake_handoff_under_30s(self):
        cfg = {"audio": {"pause_other": True, "resume": True}}
        with mock.patch.object(fogg, "RUN", self.run_dir), \
             mock.patch.object(fogg, "STATE_DIR", self.state_dir), \
             mock.patch.object(fogg, "worker_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True) as m_other, \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.spotify"]) as m_pause, \
             mock.patch.object(fogg, "_mpris_resume") as m_resume:
            # Keep `recording` active so _audio_prune retains fogg-key past 3s.
            fogg.write("recording", "1")
            self.assertTrue(fogg.audio_hold(cfg, "fogg-key"))
            self.assertEqual(m_other.call_count, 1)
            self.assertEqual(m_pause.call_count, 1)

            # Simulate 10s elapsed (>1s recent window, <30s handoff window).
            st = fogg._audio_load()
            st["paused_at"] = time.time() - 10.0
            st["holders"]["fogg-key"]["at"] = time.time() - 10.0
            fogg._audio_save(st)

            # Handoff fogg-key -> fogg-turn skips redundant pactl/busctl probes while keeping ref-count!
            self.assertTrue(fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid()))
            self.assertEqual(m_other.call_count, 1)
            self.assertEqual(m_pause.call_count, 1)

            # Releasing fogg-key does NOT resume while fogg-turn holds ref-count.
            self.assertFalse(fogg.audio_release(cfg, "fogg-key"))
            m_resume.assert_not_called()
            # Releasing fogg-turn resumes paused MPRIS player.
            self.assertTrue(fogg.audio_release(cfg, "fogg-turn"))
            m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.spotify"])

            # Same handoff works for fogg-wake -> fogg-turn at 15s age.
            m_other.reset_mock()
            m_pause.reset_mock()
            self.assertTrue(fogg.audio_hold(cfg, "fogg-wake", pid=os.getpid()))
            st = fogg._audio_load()
            st["paused_at"] = time.time() - 15.0
            st["holders"]["fogg-wake"]["at"] = time.time() - 15.0
            fogg._audio_save(st)

            self.assertTrue(fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid()))
            self.assertEqual(m_other.call_count, 1)
            self.assertEqual(m_pause.call_count, 1)

    def test_audio_hold_reprobes_after_30s_stay_and_for_non_handoff_holders(self):
        cfg = {"audio": {"pause_other": True, "resume": True}}
        with mock.patch.object(fogg, "RUN", self.run_dir), \
             mock.patch.object(fogg, "STATE_DIR", self.state_dir), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True) as m_other, \
             mock.patch.object(fogg, "_mpris_pause_playing", side_effect=[
                 ["org.mpris.MediaPlayer2.spotify"],
                 ["org.mpris.MediaPlayer2.mpv"],
                 [],
             ]) as m_pause:
            # Stay mode: fogg-wake held for 35s (>=30s) -> fogg-turn MUST re-probe to catch new players!
            fogg.write("stay", "1")
            self.assertTrue(fogg.audio_hold(cfg, "fogg-wake", pid=os.getpid()))
            st = fogg._audio_load()
            st["paused_at"] = time.time() - 35.0
            st["holders"]["fogg-wake"]["at"] = time.time() - 35.0
            fogg._audio_save(st)

            self.assertTrue(fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid()))
            self.assertEqual(m_other.call_count, 2)
            self.assertEqual(m_pause.call_count, 2)
            st_after = fogg._audio_load()
            self.assertIn("org.mpris.MediaPlayer2.spotify", st_after["mpris"])
            self.assertIn("org.mpris.MediaPlayer2.mpv", st_after["mpris"])

            # Non-handoff holder (fogg-say at 5s -> fogg-turn) MUST still re-probe.
            fogg._audio_save({
                "holders": {"fogg-say": {"pid": os.getpid(), "at": time.time() - 5.0}},
                "mpris": [],
                "paused_at": time.time() - 5.0,
                "audible": False,
            })
            self.assertTrue(fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid()))
            self.assertEqual(m_other.call_count, 3)
            self.assertEqual(m_pause.call_count, 3)

    def test_verify_media_playback_fast_40ms_polling_exits_early(self):
        cfg = {"audio": {"verify_playback": True, "ignore": []}}
        paused_p = {
            "bus": "org.mpris.MediaPlayer2.chromium.instance1",
            "name": "chromium.instance1",
            "pid": 1234,
            "comm": "chromium",
            "identity": "Chromium",
            "status": "Paused",
            "can_play": True,
            "title": "Song",
            "has_track": True,
            "backend": "busctl",
        }
        playing_p = {**paused_p, "status": "Playing"}
        sleeps = []

        # Case 1: Transitions to Playing on poll 1 (after 40ms) -> never sleeps 250ms!
        with mock.patch.object(fogg, "_mpris_list_players", side_effect=[[paused_p], [playing_p]]), \
             mock.patch.object(fogg, "_mpris_player_status", return_value="Playing"), \
             mock.patch.object(fogg, "_ensure_default_sink_audible", return_value=(True, [], "")), \
             mock.patch.object(fogg, "_ensure_player_streams_audible", return_value=(True, [], "")), \
             mock.patch("time.sleep", side_effect=lambda s: sleeps.append(round(s, 4))):
            res = fogg.verify_media_playback(cfg, settle_s=0.25)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "Playing")
        self.assertEqual(sleeps, [0.04])

        # Case 2: Targets paused player and exits retry poll on 2nd 40ms tick (80ms total retry wait).
        sleeps.clear()
        with mock.patch.object(fogg, "_mpris_list_players", return_value=[paused_p]), \
             mock.patch.object(fogg, "_mpris_player_play", return_value=True) as m_play, \
             mock.patch.object(fogg, "_mpris_player_status", side_effect=["Paused", "Playing", "Playing"]), \
             mock.patch.object(fogg, "_ensure_default_sink_audible", return_value=(True, [], "")), \
             mock.patch.object(fogg, "_ensure_player_streams_audible", return_value=(True, [], "")), \
             mock.patch("time.sleep", side_effect=lambda s: sleeps.append(round(s, 4))):
            res2 = fogg.verify_media_playback(cfg, settle_s=0.25)
        self.assertTrue(res2["ok"])
        self.assertEqual(m_play.call_count, 1)
        # Every single sleep is bounded to <= 40ms (no fixed 250ms sleep).
        self.assertTrue(all(s <= 0.04 for s in sleeps))
        # Initial list-poll caps at 0.25s + 2x 0.04s retry poll = 0.33s max (vs 0.50s fixed).
        self.assertAlmostEqual(sum(sleeps), 0.33, places=2)

        # Case 3: Never transitions to Playing with no-op sleep -> terminates cleanly without spinning!
        sleeps.clear()
        with mock.patch.object(fogg, "_mpris_list_players", return_value=[paused_p]), \
             mock.patch.object(fogg, "_mpris_player_play", return_value=True), \
             mock.patch.object(fogg, "_mpris_player_status", return_value="Paused"), \
             mock.patch.object(fogg, "_ensure_default_sink_audible", return_value=(True, [], "")), \
             mock.patch.object(fogg, "_ensure_player_streams_audible", return_value=(True, [], "")), \
             mock.patch("time.sleep", side_effect=lambda s: sleeps.append(round(s, 4))):
            res3 = fogg.verify_media_playback(cfg, settle_s=0.25)
        self.assertFalse(res3["ok"])
        self.assertIn("Could not start playback", res3["issue"])
        self.assertTrue(all(s <= 0.04 for s in sleeps))
        self.assertLessEqual(len(sleeps), 25)


if __name__ == "__main__":
    unittest.main()
