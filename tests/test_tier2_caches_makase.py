#!/usr/bin/env python3
"""Offline unit tests for Tier 2 stat-fingerprinted disk caches, Makase bridge optimizations,
Tap-Latch early fast-path endpointing, and Tier 3 [model.local] KV prefix caching."""

import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import HERE, FakeOverlayServer, fogg  # noqa: E402

if HERE not in sys.path:
    sys.path.insert(0, HERE)
import providers  # noqa: E402
from voice import stt_server  # noqa: E402


def _fake_json_resp(payload):
    raw = json.dumps(payload).encode("utf-8")

    class _R:
        headers = {"Content-Type": "application/json"}

        def read(self):
            return raw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    return _R()


def _http_err(code, body_text="Bad Request"):
    return urllib.error.HTTPError(
        url="http://127.0.0.1:8080/v1/chat/completions",
        code=code,
        msg="Error",
        hdrs={},
        fp=io.BytesIO(body_text.encode("utf-8")),
    )


class TestDesktopAppsDiskCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.xdg_dir = os.path.join(self.tmp.name, "xdg")
        self.app_dir = os.path.join(self.xdg_dir, "applications")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.app_dir, exist_ok=True)
        with open(os.path.join(self.app_dir, "alpha.desktop"), "w", encoding="utf-8") as fh:
            fh.write("[Desktop Entry]\nType=Application\nName=AlphaApp\nGenericName=Demo\n")
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.xdg_dir, "XDG_DATA_DIRS": self.xdg_dir}),
        ]
        for p in self.patchers:
            p.start()
        fogg._DESKTOP_APPS_CACHE["key"] = None
        fogg._DESKTOP_APPS_CACHE["apps"] = None

    def tearDown(self):
        fogg._DESKTOP_APPS_CACHE["key"] = None
        fogg._DESKTOP_APPS_CACHE["apps"] = None
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_l2_disk_cache_hit_across_fresh_process_and_mtime_invalidation(self):
        cache_path = os.path.join(self.run_dir, "desktop_apps.json")
        self.assertFalse(os.path.exists(cache_path))

        # Cold scan writes RUN/desktop_apps.json with 0600 permissions.
        first = fogg.desktop_apps()
        self.assertEqual([a["name"] for a in first], ["AlphaApp"])
        self.assertTrue(os.path.isfile(cache_path))
        self.assertEqual(stat.S_IMODE(os.stat(cache_path).st_mode), 0o600)

        # Simulate a brand-new PTT worker process by clearing L1 in-memory cache.
        fogg._DESKTOP_APPS_CACHE["key"] = None
        fogg._DESKTOP_APPS_CACHE["apps"] = None
        with mock.patch("os.listdir", side_effect=AssertionError("L2 disk cache must avoid os.listdir")):
            second = fogg.desktop_apps()
        self.assertEqual([a["name"] for a in second], ["AlphaApp"])
        self.assertEqual(second[0]["id"], "alpha.desktop")

        # Mutate directory contents + bump mtime -> invalidates L1 and L2.
        with open(os.path.join(self.app_dir, "beta.desktop"), "w", encoding="utf-8") as fh:
            fh.write("[Desktop Entry]\nType=Application\nName=BetaApp\n")
        st = os.stat(self.app_dir)
        os.utime(self.app_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))

        third = fogg.desktop_apps()
        self.assertEqual([a["name"] for a in third], ["AlphaApp", "BetaApp"])

        # L2 cache file was updated to reflect BetaApp as well.
        with open(cache_path, encoding="utf-8") as fh:
            disk = json.load(fh)
        self.assertEqual([a["name"] for a in disk["apps"]], ["AlphaApp", "BetaApp"])

    def test_corrupt_disk_cache_heals_gracefully(self):
        cache_path = os.path.join(self.run_dir, "desktop_apps.json")
        with open(cache_path, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        apps = fogg.desktop_apps()
        self.assertEqual([a["name"] for a in apps], ["AlphaApp"])
        with open(cache_path, encoding="utf-8") as fh:
            disk = json.load(fh)
        self.assertEqual(disk["v"], 1)
        self.assertEqual(len(disk["apps"]), 1)


class TestTransducerHotwordsMemoization(unittest.TestCase):
    def _make_state(self):
        class _FakeStream:
            def __init__(self, hotwords=""):
                self.hotwords = hotwords

        class _FakeRec:
            def __init__(self):
                self.streams = []

            def create_stream(self, hotwords=None):
                st = _FakeStream(hotwords=hotwords or "")
                self.streams.append(st)
                return st

        rec = _FakeRec()
        tokens = {"\u2581Om", "arch", "y", "\u2581Fogg", "\u2581Way", "land"}
        for idx in range(25):
            tokens.add(f"\u2581term{idx}")
        state = stt_server._TransducerState(
            model_dir="fake-model",
            provider="cpu",
            idle_unload_s=0.0,
            recognizer_factory=lambda _s: (
                rec,
                {"name": "fake-kroko", "supports_hotwords": True, "token_set": set(tokens), "has_lower": True},
            ),
        )
        return state, rec

    def test_bpe_hotwords_memoized_bounded_lru_and_cleared_on_unload_reload(self):
        state, rec = self._make_state()
        state.load(reason="test")
        try:
            real_encode = stt_server._encode_hotwords_bpe
            with mock.patch.object(stt_server, "_encode_hotwords_bpe", side_effect=real_encode) as m_enc:
                r1 = state.create_stream(hotwords=["Omarchy", "Fogg"])
                r2 = state.create_stream(hotwords=["Omarchy", "Fogg"])
                self.assertTrue(r1["hotwords_active"])
                self.assertTrue(r2["hotwords_active"])
                self.assertEqual(m_enc.call_count, 1)
                self.assertEqual(rec.streams[0].hotwords, rec.streams[1].hotwords)

                # Fill past max 16 entries -> bounded LRU evicts oldest, keeps refreshed entry.
                for idx in range(18):
                    state.create_stream(hotwords=[f"term{idx}"])
                    if idx == 5:
                        # Refresh ("Omarchy", "Fogg") so it stays hot in LRU.
                        state.create_stream(hotwords=["Omarchy", "Fogg"])
                self.assertLessEqual(len(state._hotwords_cache), 16)
                self.assertIn(("Omarchy", "Fogg"), state._hotwords_cache)
                # Evicted oldest term0 should be absent while newest term17 is present.
                self.assertNotIn(("term0",), state._hotwords_cache)
                self.assertIn(("term17",), state._hotwords_cache)

                # Clear active streams so unload_now succeeds, then verify cache clears & re-encodes on reload.
                with state._cond:
                    state._streams.clear()
                u = state.unload_now(reason="test")
                self.assertTrue(u["unloaded"])
                self.assertEqual(len(state._hotwords_cache), 0)

                calls_before_reload = m_enc.call_count
                r3 = state.create_stream(hotwords=["Omarchy", "Fogg"])
                self.assertTrue(r3["hotwords_active"])
                self.assertEqual(m_enc.call_count, calls_before_reload + 1)
        finally:
            state.stop()


class TestProviderReadyDiskCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.usage_dir = os.path.join(self.tmp.name, "usage")
        self.bin_dir = os.path.join(self.tmp.name, "bin")
        for d in (self.run_dir, self.cfg_dir, self.usage_dir, self.bin_dir):
            os.makedirs(d, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            fh.write('[model]\nprovider = "claude"\n')
        self.fake_agy = os.path.join(self.bin_dir, "agy")
        with open(self.fake_agy, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(self.fake_agy, 0o755)
        self.clean_env = {
            "HOME": self.tmp.name,
            "PATH": self.bin_dir,
            "FOGG_CONFIG": self.cfg_path,
            "FOGG_OMARCHY_AGENTS_DIR": self.usage_dir,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_provider_ready_cache_hit_mtime_ttl_env_invalidation_and_mock_bypass(self):
        cfg = {"model": {"provider": "claude", "fallback": "auto"}}
        cache_path = providers.provider_ready_cache_path(self.run_dir)
        with mock.patch.dict(os.environ, self.clean_env, clear=True):
            cands1 = providers.fallback_candidates(cfg, "claude", self.cfg_dir, probe_local=False, run_dir=self.run_dir)
            self.assertEqual(cands1, ["antigravity"])
            self.assertTrue(os.path.isfile(cache_path))
            self.assertEqual(stat.S_IMODE(os.stat(cache_path).st_mode), 0o600)
            with open(cache_path, encoding="utf-8") as fh:
                disk1 = json.load(fh)
            self.assertEqual(disk1["v"], 1)
            self.assertTrue(disk1["cli_ready"]["antigravity"])
            self.assertFalse(disk1["key_ready"]["gemini"])

            # Warm hit avoids re-probing provider_key_status and preserves cached timestamp.
            with mock.patch.object(providers, "provider_key_status", side_effect=AssertionError("must hit cache")):
                cands2 = providers.fallback_candidates(
                    cfg, "claude", self.cfg_dir, probe_local=False, run_dir=self.run_dir,
                )
            self.assertEqual(cands2, ["antigravity"])
            with open(cache_path, encoding="utf-8") as fh:
                disk2 = json.load(fh)
            self.assertEqual(disk2["ts"], disk1["ts"])

            # Writing a Gemini key file updates keys_dir mtime -> invalidates cache immediately.
            providers.write_provider_key_file(self.cfg_dir, "gemini", "AIzaSyTier2CacheTestKey123456")
            cands3 = providers.fallback_candidates(cfg, "claude", self.cfg_dir, probe_local=False, run_dir=self.run_dir)
            self.assertEqual(cands3, ["antigravity", "gemini"])
            with open(cache_path, encoding="utf-8") as fh:
                disk3 = json.load(fh)
            self.assertTrue(disk3["key_ready"]["gemini"])
            self.assertNotEqual(disk3["fp"], disk1["fp"])

            # Bumping config.toml mtime invalidates cache and refreshes timestamp.
            st = os.stat(self.cfg_path)
            os.utime(self.cfg_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            snap4 = providers._load_or_build_provider_ready(cfg, self.cfg_dir, self.run_dir, now=disk3["ts"] + 1.0)
            self.assertIsNotNone(snap4)
            self.assertNotEqual(snap4["fp"], disk3["fp"])
            self.assertEqual(snap4["ts"], disk3["ts"] + 1.0)

            # Expiring the 30s TTL forces refresh.
            snap5 = providers._load_or_build_provider_ready(cfg, self.cfg_dir, self.run_dir, now=snap4["ts"] + 31.0)
            self.assertIsNotNone(snap5)
            self.assertEqual(snap5["ts"], snap4["ts"] + 31.0)

            # Monkeypatching shutil.which or omarchy_agents_summary bypasses the disk cache automatically.
            with mock.patch("shutil.which", return_value=None):
                self.assertIsNone(providers._load_or_build_provider_ready(cfg, self.cfg_dir, self.run_dir))
                cands_mocked = providers.fallback_candidates(
                    cfg, "claude", self.cfg_dir, probe_local=False, run_dir=self.run_dir,
                )
                self.assertEqual(cands_mocked, ["gemini"])
            with mock.patch.object(providers, "omarchy_agents_summary", return_value={}):
                self.assertIsNone(providers._load_or_build_provider_ready(cfg, self.cfg_dir, self.run_dir))


class TestMakaseOptimizationsAndFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "config")
        for d in (self.run_dir, self.state_dir, self.cfg_dir):
            os.makedirs(d, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src:
            with open(self.cfg_path, "w", encoding="utf-8") as dst:
                dst.write(src.read())
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}, clear=False),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_maybe_warm_makase_keyword_gating_and_60s_throttle(self):
        cfg = fogg.load_config()
        spawned = []

        def fake_popen(argv, **kwargs):
            spawned.append((list(argv), kwargs))
            return mock.Mock()

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            # Non-desktop commands never trigger `makase warm`.
            for non_match in ("", "open firefox", "volume up", "what is the capital of France", "pause music"):
                self.assertFalse(fogg.maybe_warm_makase(cfg, non_match), non_match)
            self.assertEqual(spawned, [])

            # Desktop-setting partial spawns detached `makase warm` and records timestamp.
            self.assertTrue(fogg.maybe_warm_makase(cfg, "move the top bar to the bottom"))
            self.assertEqual(len(spawned), 1)
            self.assertEqual(spawned[0][0], ["/usr/local/bin/makase", "warm"])
            self.assertTrue(spawned[0][1].get("start_new_session"))
            ts_path = fogg.makase_warm_ts_path()
            self.assertTrue(os.path.isfile(ts_path))

            # Second matching partial within 60s is throttled.
            self.assertFalse(fogg.maybe_warm_makase(cfg, "switch theme to gruvbox"))
            self.assertEqual(len(spawned), 1)

            # Once >60s old, another desktop keyword partial warms again.
            with open(ts_path, "w", encoding="utf-8") as fh:
                fh.write(f"{time.time() - 65.0:.3f}\n")
            self.assertTrue(fogg.maybe_warm_makase(cfg, "change wallpaper"))
            self.assertEqual(len(spawned), 2)

        # Disabled Makase never spawns.
        cfg_off = dict(cfg, makase={"enabled": False})
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.Popen", side_effect=AssertionError("disabled makase must not warm")):
            self.assertFalse(fogg.maybe_warm_makase(cfg_off, "switch theme to nord"))

    def test_makase_pre_apply_overlay_feedback_before_apply(self):
        cfg = fogg.load_config()
        cfg.setdefault("makase", {})["auto_apply_safe"] = True
        cfg["makase"]["allow_auto_apply"] = True
        events_order = []

        def fake_overlay(state, **kwargs):
            events_order.append(("overlay", state, kwargs.get("text")))
            return True

        def fake_run(cmd, **kwargs):
            events_order.append(("exec", list(cmd)))
            if cmd[1] == "ask":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "proposal",
                        "id": "plan42",
                        "tier": "apply",
                        "summary": "Move the bar to the bottom",
                        "replaces": None,
                    }) + "\n",
                    stderr="",
                )
            if cmd[1] == "apply":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "applied",
                        "summary": "Move the bar to the bottom",
                        "undoable": True,
                    }) + "\n",
                    stderr="",
                )
            raise AssertionError(cmd)

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch.object(fogg, "overlay", side_effect=fake_overlay), \
             mock.patch("subprocess.run", side_effect=fake_run):
            res = fogg.makase_run(cfg, op="ask", request="move top bar to bottom")

        self.assertEqual(res["makase_event"], "applied")
        self.assertEqual(
            events_order,
            [
                ("exec", ["/usr/local/bin/makase", "ask"]),
                ("overlay", "thinking", "Applying · Move the bar to the bottom"),
                ("exec", ["/usr/local/bin/makase", "apply", "plan42"]),
            ],
        )

    def test_makase_direct_route_fallback_matrix_and_specific_question_preserved(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        win = {"class": "foot", "title": "term"}

        # 1) Verify _makase_fallback_eligible flags on makase_run().
        for ev_payload, expect_fb in (
            ({"event": "handoff", "reason": "Makase only changes desktop settings."}, True),
            ({"event": "setup", "need": "model"}, True),
            ({"event": "error", "message": "Could not plan"}, True),
            ({"event": "question", "text": "What would you like to change?"}, True),
            ({"event": "question", "text": ""}, True),
            ({"event": "question", "text": "Which theme?"}, False),
        ):
            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=json.dumps(ev_payload) + "\n", stderr="")):
                res = fogg.makase_run(cfg, op="ask", request="change something")
            self.assertEqual(bool(res.get("_makase_fallback_eligible")), expect_fb, ev_payload)

        # 2) In handle(), direct fast-path Makase returning handoff/setup/error/generic question
        #    re-runs recent_exchanges() and retries decide(..., skip_fast_path=True).
        for ev_payload in (
            {"event": "handoff", "reason": "Makase only changes desktop settings."},
            {"event": "setup", "need": "model"},
            {"event": "error", "message": "Makase internal error"},
            {"event": "question", "text": "What would you like to change?"},
        ):
            decide_calls = []

            def fake_decide(c, r, h, w, br, hist, stop=None, on_delta=None, skip_fast_path=False):
                decide_calls.append({"heard": h, "history": hist, "skip_fast_path": skip_fast_path})
                if not skip_fast_path:
                    return [("makase", {"op": "ask", "request": h})], {"fast_path": True, "model_ms": 0}
                return [("answer", {"text": "Handled by LLM router."})], {"model_ms": 42}

            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=json.dumps(ev_payload) + "\n", stderr="")), \
                 mock.patch.object(fogg, "recent_exchanges", return_value="User: prior turn") as m_hist, \
                 mock.patch.object(fogg, "decide", side_effect=fake_decide), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "log_event"), \
                 mock.patch.object(fogg, "record_last_reply"):
                ev = fogg.handle(cfg, "makase tweak something", window=win)

            self.assertEqual(len(decide_calls), 2, ev_payload)
            self.assertTrue(decide_calls[1]["skip_fast_path"], ev_payload)
            self.assertEqual(decide_calls[1]["history"], "User: prior turn")
            self.assertGreaterEqual(m_hist.call_count, 2)
            self.assertTrue(ev.get("makase_fallback"), ev_payload)
            self.assertNotIn("fast_path", ev)
            self.assertEqual(ev["did"][0]["route"], "answer")
            self.assertEqual(ev["did"][0]["args"]["text"], "Handled by LLM router.")

        # 3) Specific Makase disambiguation question ("Which theme?") does NOT trigger LLM fallback.
        decide_calls_q = []

        def fake_decide_q(c, r, h, w, br, hist, stop=None, on_delta=None, skip_fast_path=False):
            decide_calls_q.append(skip_fast_path)
            return [("makase", {"op": "ask", "request": h})], {"fast_path": True, "model_ms": 0}

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", return_value=mock.Mock(
                 returncode=0, stdout=json.dumps({"event": "question", "text": "Which theme?"}) + "\n", stderr="",
             )), \
             mock.patch.object(fogg, "decide", side_effect=fake_decide_q), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev_q = fogg.handle(cfg, "switch desktop theme", window=win)

        self.assertEqual(decide_calls_q, [False])
        self.assertEqual(ev_q["did"][0]["answer"], "Which theme?")
        self.assertFalse(ev_q.get("makase_fallback", False))

        # 4) Non-fast-path LLM-routed Makase handoff does NOT loop back to LLM router.
        decide_calls_llm = []

        def fake_decide_llm(c, r, h, w, br, hist, stop=None, on_delta=None, skip_fast_path=False):
            decide_calls_llm.append(skip_fast_path)
            return [("makase", {"op": "ask", "request": h})], {"model_ms": 50}

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", return_value=mock.Mock(
                 returncode=0, stdout=json.dumps({"event": "handoff", "reason": "Makase only changes desktop settings."}) + "\n", stderr="",
             )), \
             mock.patch.object(fogg, "decide", side_effect=fake_decide_llm), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev_llm = fogg.handle(cfg, "do something", window=win)

        self.assertEqual(decide_calls_llm, [False])
        self.assertEqual(ev_llm["did"][0]["makase_event"], "handoff")

        # 5) Legacy mocked `decide` without `skip_fast_path` parameter works without TypeError.
        legacy_called = []

        def legacy_decide(c, r, h, w, br, hist, stop=None, on_delta=None):
            legacy_called.append(h)
            return [("answer", {"text": "Legacy decide ok."})], {"model_ms": 15}

        with mock.patch.object(fogg, "decide", side_effect=legacy_decide), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev_leg = fogg.handle(cfg, "pause", window=win, skip_fast_path=True)
        self.assertEqual(legacy_called, ["pause"])
        self.assertEqual(ev_leg["did"][0]["args"]["text"], "Legacy decide ok.")

        # 6) Real `match_local_fast_path` -> Makase handoff -> falls back to LLM router (`decide`).
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", return_value=mock.Mock(
                 returncode=0, stdout=json.dumps({"event": "handoff", "reason": "Not a desktop setting."}) + "\n", stderr="",
             )), \
             mock.patch.object(fogg, "match_local_fast_path", side_effect=[
                 [("makase", {"op": "ask", "request": "makase write a script"})],
                 None,
             ]), \
             mock.patch.object(fogg, "model_client") as m_client, \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            fake_cli = mock.Mock()
            fake_cli.provider = "openai"
            fake_cli.route.return_value = ('{"route": "answer", "args": {"text": "LLM handled it."}}', {"provider": "openai", "model_ms": 30})
            m_client.return_value = fake_cli
            ev_e2e = fogg.handle(cfg, "makase write a script", window=win)
        self.assertTrue(ev_e2e.get("makase_fallback"))
        self.assertEqual(ev_e2e["did"][0]["route"], "answer")
        self.assertEqual(ev_e2e["did"][0]["args"]["text"], "LLM handled it.")
        self.assertEqual(fake_cli.route.call_count, 1)


class TestTapLatchEarlyFastPathEndpointing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.run_dir, exist_ok=True)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "SOCK", self.sock_path),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_keys_settings_tightened_latch_defaults(self):
        ks = fogg.keys_settings({})
        self.assertEqual(ks["latch_grace_s"], 0.8)
        self.assertEqual(ks["latch_gather_s"], 1.2)

    def test_tap_latch_fast_path_commits_early_and_resets_if_speech_resumes(self):
        cfg = fogg.load_config()
        cfg["keys"].update({
            "tap_ms": 250,
            "double_ms": 400,
            "active_press": "deactivate",
            "latch_grace_s": 1.2,
            "latch_gather_s": 2.0,
        })
        sess = "fp-latch-1"
        clock = [500_000]
        fogg.write("recording", sess)
        fogg.write("latched", sess)
        fogg.write("last_tap", 500_000)

        live_state = {"text": "", "silence": 0.0, "has_speech": False}

        class _FakeLive:
            def __init__(self, *args, **kwargs):
                self.final_ok = True

            @property
            def last_text(self):
                return live_state["text"]

            def start(self):
                return True

            def alive(self):
                return True

            def has_speech(self):
                return live_state["has_speech"]

            def silence_seconds(self):
                return live_state["silence"]

            def stop(self):
                return self.last_text

            def finalize(self):
                self.final_ok = True
                return self.last_text

        fin_calls = []

        def fake_finish(c, brain, s, draft="", preheard="", from_latch=False, **_kw):
            fin_calls.append({"preheard": preheard, "from_latch": from_latch, "at": time.monotonic()})
            fogg.remove("recording")

        warm_seen = []
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "subtitles_enabled", return_value=True), \
             mock.patch.object(fogg, "maybe_warm_makase", side_effect=lambda c, t: warm_seen.append(t)), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "finish", side_effect=fake_finish):
            t = threading.Thread(target=fogg.cmd_worker, args=(cfg, sess), daemon=True)
            t.start()
            clock[0] += 450
            deadline = time.monotonic() + 1.5
            while not any(m.get("state") == "latched" for m in self.server.messages) and time.monotonic() < deadline:
                time.sleep(0.01)

            # Fast-path partial while still actively speaking (silence=0.0) must NOT auto-send.
            live_state.update(text="pause", has_speech=True, silence=0.0)
            time.sleep(0.28)
            self.assertEqual(fin_calls, [])
            self.assertIn("pause", warm_seen)

            # Start shortened gather at 0.30s silence (wait=0.50s), then resume speaking -> cancels gather!
            live_state["silence"] = 0.30
            deadline = time.monotonic() + 1.0
            while not any(m.get("gather_ms", 0) > 0 for m in self.server.messages if m.get("state") == "latched") and time.monotonic() < deadline:
                time.sleep(0.01)
            live_state["silence"] = 0.0
            deadline = time.monotonic() + 1.0
            while not any(m.get("gather_ms") == 0 for m in self.server.messages if m.get("state") == "latched") and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(fin_calls, [])

            # Kroko decodes "pause" after 0.90s silence -> shortened wait max(0.20, 0.80 - 0.90) = 0.20s!
            t_pause = time.monotonic()
            live_state["silence"] = 0.90
            t.join(timeout=1.5)

        self.assertEqual(len(fin_calls), 1)
        self.assertTrue(fin_calls[0]["from_latch"])
        self.assertEqual(fin_calls[0]["preheard"], "pause")
        elapsed = fin_calls[0]["at"] - t_pause
        self.assertGreaterEqual(elapsed, 0.17)
        self.assertLess(elapsed, 0.75, f"expected ~0.20s fast-path commit, got {elapsed:.2f}s")
        gather_msgs = [m for m in self.server.messages if m.get("state") == "latched" and m.get("gather_ms", 0) > 0]
        self.assertGreaterEqual(len(gather_msgs), 2)
        self.assertLessEqual(gather_msgs[-1]["gather_ms"], 250)

    def test_tap_latch_unfinished_utterance_extends_gather(self):
        cfg = fogg.load_config()
        cfg["keys"].update({
            "tap_ms": 250,
            "double_ms": 400,
            "active_press": "deactivate",
            "latch_grace_s": 0.8,
            "latch_gather_s": 1.2,
        })
        sess = "unfin-latch-1"
        clock = [600_000]
        fogg.write("recording", sess)
        fogg.write("latched", sess)
        fogg.write("last_tap", 600_000)

        live_state = {"text": "search for the", "silence": 2.15, "has_speech": True}

        class _FakeLive:
            def __init__(self, *args, **kwargs):
                self.final_ok = True

            @property
            def last_text(self):
                return live_state["text"]

            def start(self):
                return True

            def alive(self):
                return True

            def has_speech(self):
                return live_state["has_speech"]

            def silence_seconds(self):
                return live_state["silence"]

            def stop(self):
                return self.last_text

            def finalize(self):
                return self.last_text

        fin_calls = []

        def fake_finish(c, brain, s, draft="", preheard="", from_latch=False, **_kw):
            fin_calls.append({"preheard": preheard, "from_latch": from_latch})
            fogg.remove("recording")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "subtitles_enabled", return_value=True), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "finish", side_effect=fake_finish):
            t = threading.Thread(target=fogg.cmd_worker, args=(cfg, sess), daemon=True)
            t.start()
            clock[0] += 450
            deadline = time.monotonic() + 1.5
            while not any(m.get("gather_ms", 0) > 0 for m in self.server.messages if m.get("state") == "latched") and time.monotonic() < deadline:
                time.sleep(0.01)

            # At 2.15s (> 0.8 + 1.2 = 2.0s, < 0.8 + 1.8 = 2.6s), unfinished text must NOT auto-send yet.
            time.sleep(0.08)
            self.assertEqual(fin_calls, [])
            gather_msgs = [m for m in self.server.messages if m.get("state") == "latched" and m.get("gather_ms", 0) > 0]
            self.assertEqual(gather_msgs[0]["gather_total_ms"], 1800)

            # Past extended gather (2.65s) -> auto-sends cleanly.
            live_state["silence"] = 2.65
            t.join(timeout=1.5)

        self.assertEqual(len(fin_calls), 1)
        self.assertEqual(fin_calls[0]["preheard"], "search for the")


class TestLocalModelCachePromptAndThinkSuppression(unittest.TestCase):
    def test_local_cache_prompt_default_disable_and_400_422_retry(self):
        # 1) Default [model.local] sends cache_prompt=True.
        seen_bodies = []

        def fake_ok(req, timeout=None):
            seen_bodies.append(json.loads(req.data.decode("utf-8")))
            return _fake_json_resp({"choices": [{"message": {"content": '{"route": "answer", "args": {"text": "ok"}}'}}]})

        cfg_local = {"model": {"provider": "local", "local": {"endpoint": "http://127.0.0.1:8080/v1", "model": "qwen"}}}
        client = providers.ModelClient(cfg_local, allow_fallback=False)
        with mock.patch("urllib.request.urlopen", side_effect=fake_ok):
            text, _ = client.chat([{"role": "user", "content": "hi"}], system_prompt="sys", json_mode=True)
        self.assertIn("ok", text)
        self.assertIs(seen_bodies[0].get("cache_prompt"), True)
        self.assertEqual(seen_bodies[0].get("response_format"), {"type": "json_object"})

        # 2) Explicit cache_prompt=False omits cache_prompt.
        seen_bodies.clear()
        cfg_no_cp = {"model": {"provider": "local", "local": {"endpoint": "http://127.0.0.1:8080/v1", "model": "qwen", "cache_prompt": False}}}
        client_off = providers.ModelClient(cfg_no_cp, allow_fallback=False)
        with mock.patch("urllib.request.urlopen", side_effect=fake_ok):
            client_off.chat([{"role": "user", "content": "hi"}], system_prompt="sys", json_mode=True)
        self.assertNotIn("cache_prompt", seen_bodies[0])

        # 3) HTTP 400 and HTTP 422 on non-llama.cpp local server retry cleanly without cache_prompt
        #    while preserving response_format.
        for status_code in (400, 422):
            attempts = []

            def fake_reject_cp(req, timeout=None, _code=status_code):
                body = json.loads(req.data.decode("utf-8"))
                attempts.append(body)
                if "cache_prompt" in body:
                    raise _http_err(_code, "unknown field cache_prompt")
                return _fake_json_resp({"choices": [{"message": {"content": '{"route": "answer", "args": {"text": "retried"}}'}}]})

            with mock.patch("urllib.request.urlopen", side_effect=fake_reject_cp):
                out, _ = client.chat([{"role": "user", "content": "hi"}], system_prompt="sys", json_mode=True)
            self.assertIn("retried", out)
            self.assertEqual(len(attempts), 2)
            self.assertIs(attempts[0].get("cache_prompt"), True)
            self.assertNotIn("cache_prompt", attempts[1])
            self.assertEqual(attempts[1].get("response_format"), {"type": "json_object"})

        # 4) Optional stop_think_prefix & zero_think_suffix on [model.local].
        seen_think = []

        def fake_think(req, timeout=None):
            seen_think.append(json.loads(req.data.decode("utf-8")))
            return _fake_json_resp({"choices": [{"message": {"content": '{"route": "answer", "args": {"text": "fast"}}'}}]})

        cfg_think = {
            "model": {
                "provider": "local",
                "local": {
                    "endpoint": "http://127.0.0.1:8080/v1",
                    "model": "qwen3",
                    "stop_think_prefix": True,
                    "zero_think_suffix": "/no_think",
                },
            }
        }
        client_t = providers.ModelClient(cfg_think, allow_fallback=False)
        with mock.patch("urllib.request.urlopen", side_effect=fake_think):
            client_t.chat([{"role": "user", "content": "fullscreen"}], system_prompt="STATIC_SYS", json_mode=True)
        msgs = seen_think[0]["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": "STATIC_SYS"})
        self.assertEqual(msgs[1], {"role": "user", "content": "fullscreen\n/no_think"})
        self.assertEqual(msgs[2], {"role": "assistant", "content": "<think>\n\n</think>\n\n"})

        # 5) Non-local OpenAI provider never injects cache_prompt.
        seen_oai = []

        def fake_oai(req, timeout=None):
            seen_oai.append(json.loads(req.data.decode("utf-8")))
            return _fake_json_resp({"choices": [{"message": {"content": '{"route": "answer", "args": {"text": "ok"}}'}}]})

        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "gpt-4.1-mini", "api_key": "sk-test-123456"}}}
        client_oai = providers.ModelClient(cfg_oai, allow_fallback=False)
        with mock.patch("urllib.request.urlopen", side_effect=fake_oai):
            client_oai.chat([{"role": "user", "content": "hi"}], system_prompt="sys", json_mode=True)
        self.assertNotIn("cache_prompt", seen_oai[0])


if __name__ == "__main__":
    unittest.main()
