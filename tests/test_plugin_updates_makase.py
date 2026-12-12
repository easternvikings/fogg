#!/usr/bin/env python3
"""Offline unit tests for live QML reload bundle, daily release update checks, and optional Makase bridge."""

import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import HERE, fogg  # noqa: E402


class TestLiveQmlBundleAndUpdates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "config")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src:
            with open(self.cfg_path, "w", encoding="utf-8") as dst:
                dst.write(src.read())
        self.patchers = [
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}, clear=False),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_qml_bundle_structure_and_relative_paths(self):
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        svc_ep = manifest["entryPoints"]["service"]
        bar_ep = manifest["entryPoints"]["barWidget"]
        m = re.fullmatch(r"(ui-[0-9a-f]{8})/Service\.qml", svc_ep)
        self.assertIsNotNone(m, svc_ep)
        bundle = m.group(1)
        self.assertEqual(bar_ep, f"{bundle}/BarWidget.qml")

        for rel in (
            "Service.qml",
            "BarWidget.qml",
            "overlay/SparkOverlay.qml",
            "overlay/Soundcheck.qml",
            "overlay/spark.frag.qsb",
        ):
            src = os.path.join(HERE, rel)
            dst = os.path.join(HERE, bundle, rel)
            self.assertTrue(os.path.isfile(dst), dst)
            self.assertFalse(os.path.islink(dst), dst)
            with open(src, "rb") as sf, open(dst, "rb") as df:
                self.assertEqual(sf.read(), df.read(), f"Drift in {bundle}/{rel}")

        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_txt = fh.read()
        self.assertIn("ui-[0-9a-f]{6,}", svc_txt)
        self.assertIn("updateCheckProcess", svc_txt)
        self.assertIn('"updates", "check", "--quiet", "--if-due"', svc_txt)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_txt = fh.read()
        self.assertIn("pluginAssetPrefix", bar_txt)
        self.assertIn('root.pluginAssetPrefix + "assets/icons/"', bar_txt)

    def test_parse_semver_and_daily_update_check_notifies_once(self):
        self.assertEqual(fogg._parse_semver("v1.2.3"), (1, 2, 3))
        self.assertEqual(fogg._parse_semver("1.0.3"), (1, 0, 3))
        self.assertIsNone(fogg._parse_semver("v1.2.3-rc1"))
        self.assertIsNone(fogg._parse_semver("latest"))

        cfg = fogg.load_config()
        ls_out = (
            "aaa\trefs/tags/v0.9.0\n"
            "bbb\trefs/tags/v1.0.3\n"
            "ccc\trefs/tags/v9.4.1\n"
            "ddd\trefs/tags/v9.5.0-beta.1\n"
        )
        fake_git = mock.Mock(returncode=0, stdout=ls_out, stderr="")
        fake_notify = mock.Mock(returncode=0, stdout="", stderr="")

        def _fake_run(cmd, **kwargs):
            if cmd[0] == "git" and "ls-remote" in cmd:
                return fake_git
            if "notify-send" in cmd[0]:
                return fake_notify
            return mock.Mock(returncode=0, stdout="https://github.com/easternvikings/fogg\n", stderr="")

        env_clean = {k: v for k, v in os.environ.items() if k != "FOGG_DEV_PROFILE"}
        with mock.patch.dict(os.environ, env_clean, clear=True), \
             mock.patch("subprocess.run", side_effect=_fake_run) as m_run, \
             mock.patch("shutil.which", return_value="/usr/bin/notify-send"):
            res1 = fogg.check_plugin_updates(cfg, force=False, notify=True, if_due=True)
            self.assertTrue(res1["checked"])
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["latest"], "9.4.1")
            self.assertTrue(res1["available"])
            self.assertTrue(res1["notified_now"])

            # State file is private (0600)
            st_mode = stat.S_IMODE(os.stat(fogg.updates_state_path()).st_mode)
            self.assertEqual(st_mode, 0o600)

            # Second due check within 24h is skipped
            res2 = fogg.check_plugin_updates(cfg, force=False, notify=True, if_due=True)
            self.assertFalse(res2["checked"])
            self.assertEqual(res2["skipped"], "fresh")

            # Forced re-check for same version does NOT notify a second time
            res3 = fogg.check_plugin_updates(cfg, force=True, notify=True, if_due=False)
            self.assertTrue(res3["checked"])
            self.assertFalse(res3["notified_now"])
            notify_calls = [c for c in m_run.call_args_list if "notify-send" in c.args[0][0]]
            self.assertEqual(len(notify_calls), 1)

    def test_updates_opt_out_and_dev_sandbox_skip_and_cli(self):
        cfg = fogg.load_config()
        with mock.patch.dict(os.environ, {"FOGG_DEV_PROFILE": "fogg-dev-abc"}, clear=False):
            res_dev = fogg.check_plugin_updates(cfg, force=False, notify=True, if_due=True)
            self.assertFalse(res_dev["checked"])
            self.assertEqual(res_dev["skipped"], "dev_sandbox")

        buf = io.StringIO()
        with mock.patch("sys.stdout", new=buf):
            self.assertEqual(fogg.main(["updates", "off"]), 0)
            self.assertEqual(fogg.main(["updates", "status"]), 0)
            self.assertEqual(fogg.main(["updates", "on"]), 0)
        out = buf.getvalue()
        self.assertIn("disabled", out)
        self.assertIn("daily update check: off", out)
        self.assertIn("enabled", out)

        cfg_off = fogg.load_config()
        cfg_off["updates"]["check"] = False
        env_clean = {k: v for k, v in os.environ.items() if k != "FOGG_DEV_PROFILE"}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            res_off = fogg.check_plugin_updates(cfg_off, force=False, notify=True, if_due=True)
            self.assertFalse(res_off["checked"])
            self.assertEqual(res_off["skipped"], "disabled")


class TestOptionalMakaseBridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "config")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src:
            with open(self.cfg_path, "w", encoding="utf-8") as dst:
                dst.write(src.read())
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}, clear=False),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_route_only_injected_when_makase_installed_and_enabled(self):
        cfg = fogg.load_config()
        with mock.patch.object(fogg, "makase_binary", return_value=""):
            self.assertFalse(fogg.makase_available(cfg))
            self.assertNotIn("makase", fogg.routes_of(cfg))

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"):
            self.assertTrue(fogg.makase_available(cfg))
            self.assertIn("makase", fogg.routes_of(cfg))
            cfg_off = dict(cfg, makase={"enabled": False})
            self.assertFalse(fogg.makase_available(cfg_off))
            self.assertNotIn("makase", fogg.routes_of(cfg_off))

    def test_safe_apply_uses_stdin_records_undo_and_enables_fast_path_undo(self):
        cfg = fogg.load_config()
        self.assertFalse(fogg.makase_settings(cfg)["auto_apply_safe"])
        calls_seen = []

        def _fake_run(cmd, **kwargs):
            calls_seen.append((list(cmd), kwargs.get("input")))
            if cmd[1] == "ask":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "proposal",
                        "id": "abc12345",
                        "tier": "apply",
                        "summary": "Move the bar to the bottom",
                        "detail": "omarchy bar position bottom",
                        "replaces": None,
                        "changed": False,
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
            if cmd[1] == "undo":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "undone",
                        "summary": "Move the bar to the bottom",
                    }) + "\n",
                    stderr="",
                )
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_run):
            routes = fogg.routes_of(cfg)
            # Before any Makase apply, bare "undo" does NOT match fast-path
            self.assertIsNone(fogg.match_local_fast_path(cfg, routes, "undo that"))

            # Default config (auto_apply_safe = False) requires confirmation even for tier="apply".
            res_default = fogg.makase_run(cfg, op="ask", request="move the bar to the bottom")
            self.assertEqual(res_default["makase_event"], "proposal")
            self.assertEqual(res_default["makase_plan_id"], "abc12345")
            self.assertTrue(res_default.get("makase_confirm"))
            self.assertEqual(len(calls_seen), 1)

            # Opting into both auto_apply_safe = True and allow_auto_apply = True allows non-sensitive tier="apply" plans.
            calls_seen.clear()
            cfg.setdefault("makase", {})["auto_apply_safe"] = True
            cfg["makase"]["allow_auto_apply"] = True
            res = fogg.makase_run(cfg, op="ask", request="move the bar to the bottom")
            self.assertEqual(res["makase_event"], "applied")
            self.assertTrue(res["makase_undoable"])
            self.assertIn("Move the bar to the bottom", res["label"])
            self.assertIn("Say undo to revert", res["label"])

            # Request passed strictly on stdin, never on argv!
            self.assertEqual(calls_seen[0][0], ["/usr/local/bin/makase", "ask"])
            self.assertEqual(calls_seen[0][1], "move the bar to the bottom\n")
            self.assertEqual(calls_seen[1][0], ["/usr/local/bin/makase", "apply", "abc12345"])

            # Now bare "undo that" hits <20ms local fast-path!
            self.assertTrue(fogg.makase_has_recent_undo())
            self.assertEqual(
                fogg.match_local_fast_path(cfg, routes, "undo that"),
                [("makase", {"op": "undo"})],
            )

            # Undo executes and clears recent undo marker
            res_u = fogg.makase_run(cfg, op="undo")
            self.assertEqual(res_u["makase_event"], "undone")
            self.assertIn("Undid: Move the bar to the bottom", res_u["label"])
            self.assertFalse(fogg.makase_has_recent_undo())
            self.assertIsNone(fogg.match_local_fast_path(cfg, routes, "undo that"))

    def test_confirm_tier_and_replaces_and_toctou_use_fogg_confirmation_flow(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        apply_calls = []

        def _fake_run(cmd, **kwargs):
            if cmd[1] == "ask":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "proposal",
                        "id": "risky999",
                        "tier": "confirm",
                        "summary": "Set default browser to Firefox",
                        "replaces": None,
                        "changed": False,
                    }) + "\n",
                    stderr="",
                )
            if cmd[1] == "apply":
                apply_calls.append(cmd[2])
                if len(apply_calls) == 1:
                    # Simulate TOCTOU change on first apply -> must re-confirm!
                    return mock.Mock(
                        returncode=0,
                        stdout=json.dumps({
                            "event": "proposal",
                            "id": "risky999",
                            "tier": "confirm",
                            "summary": "Set default browser to Firefox",
                            "replaces": "Replaces Chromium",
                            "changed": True,
                        }) + "\n",
                        stderr="",
                    )
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "applied",
                        "summary": "Set default browser to Firefox",
                        "undoable": False,
                    }) + "\n",
                    stderr="",
                )
            raise AssertionError(cmd)

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_run), \
             mock.patch.object(fogg, "decide", return_value=([("makase", {"op": "ask", "request": "make firefox my browser"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            win = {"class": "foot", "title": "term"}
            # Turn 1: risky proposal -> asks confirmation, does NOT apply
            ev1 = fogg.handle(cfg, "make firefox my browser", window=win)
            self.assertTrue(ev1.get("confirmation_pending"))
            self.assertEqual(apply_calls, [])
            pending = fogg.load_pending_confirmation(cfg)
            self.assertIsNotNone(pending)
            self.assertEqual(pending["calls"], [["makase", {"op": "apply", "plan_id": "risky999"}]])

            # Turn 2: user says "yes" -> TOCTOU proposal comes back -> re-prompts confirmation!
            ev2 = fogg.handle(cfg, "yes", window=win)
            self.assertEqual(apply_calls, ["risky999"])
            self.assertTrue(ev2.get("confirmation_pending"))
            self.assertIn("Desktop state changed", ev2["did"][0]["confirm_prompt"])
            self.assertIn("Replaces Chromium", ev2["did"][0]["confirm_prompt"])

            # Turn 3: user says "yes" again -> applied!
            ev3 = fogg.handle(cfg, "yes", window=win)
            self.assertEqual(apply_calls, ["risky999", "risky999"])
            self.assertFalse(ev3.get("confirmation_pending", False))
            self.assertEqual(ev3["did"][0]["makase_event"], "applied")

    def test_makase_question_handoff_setup_and_cli_status(self):
        cfg = fogg.load_config()
        for ev_payload, expected_substr in (
            ({"event": "question", "text": "Which theme?"}, "Which theme?"),
            ({"event": "handoff", "reason": "Makase does not run shell commands."}, "shell commands"),
            ({"event": "setup", "need": "model", "bytes": 105000000}, "makase setup"),
        ):
            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=json.dumps(ev_payload) + "\n", stderr="")):
                res = fogg.makase_run(cfg, op="ask", request="do something")
                self.assertIn(expected_substr, res["label"])

        buf = io.StringIO()
        with mock.patch.object(fogg, "makase_binary", return_value=""), \
             mock.patch("sys.stdout", new=buf):
            self.assertEqual(fogg.main(["makase", "status"]), 0)
        self.assertIn("inactive", buf.getvalue())

    def test_makase_route_spec_excludes_apply_and_plan_id_and_keeps_prompt_budget(self):
        spec = fogg.makase_route_spec()
        self.assertEqual(spec["args"]["op"]["map"], {"ask": "ask", "undo": "undo"})
        self.assertNotIn("apply", spec["args"]["op"]["map"])
        self.assertNotIn("plan_id", spec["args"])

        cfg = fogg.load_config()
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"):
            routes = fogg.routes_of(cfg)
            self.assertIn("makase", routes)
            self.assertNotIn("apply", routes["makase"]["args"]["op"]["map"])
            self.assertNotIn("plan_id", routes["makase"]["args"])
            prompt = fogg.instructions(cfg, routes)
            self.assertLessEqual(len(prompt), 9600)

    def test_router_parse_reply_drops_makase_apply_and_strips_plan_id(self):
        cfg = fogg.load_config()
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"):
            routes = fogg.routes_of(cfg)

        self.assertEqual(
            fogg.parse_reply(json.dumps({"route": "makase", "args": {"op": "apply", "plan_id": "evil1"}}), routes),
            [],
        )
        self.assertEqual(
            fogg.parse_reply(json.dumps({"route": "makase", "args": {"op": "APPLY", "plan_id": "evil2"}}), routes),
            [],
        )
        self.assertEqual(
            fogg.parse_reply(
                json.dumps({"route": "makase", "args": {"op": "ask", "request": "dark theme", "plan_id": "forged"}}),
                routes,
            ),
            [("makase", {"op": "ask", "request": "dark theme"})],
        )
        self.assertEqual(
            fogg.parse_reply(json.dumps({"route": "makase", "args": {"plan_id": "forged"}}), routes),
            [("makase", {})],
        )

    def test_handle_and_perform_reject_router_injected_makase_apply(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        win = {"class": "foot", "title": "term"}

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=AssertionError("subprocess.run must not be called")), \
             mock.patch.object(fogg, "decide", return_value=([("makase", {"op": "apply", "plan_id": "evil9"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev = fogg.handle(cfg, "apply evil plan", window=win)
        self.assertTrue(ev["did"][0].get("error"))

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=AssertionError("subprocess.run must not be called")):
            with self.assertRaises(fogg.Problem):
                fogg.perform(cfg, fogg.makase_route_spec(), {"op": "apply", "plan_id": "evil9"}, "do", confirmed=False)
            with self.assertRaises(fogg.Problem):
                fogg.perform(
                    cfg,
                    fogg._makase_internal_apply_route_spec(),
                    {"op": "apply", "plan_id": "evil9"},
                    "do",
                    confirmed=True,
                )
            with mock.patch.object(fogg, "load_config", return_value=cfg):
                with self.assertRaises(fogg.Problem):
                    fogg.cmd_do(cfg, ["makase", "op=apply", "plan_id=evil9"])

    def test_makase_run_apply_fail_closed_and_single_use_replay_protection(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        win = {"class": "foot", "title": "term"}

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=AssertionError("subprocess.run must not be called")):
            # Missing confirmation
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="p1", confirmed=False)
            # Missing approved_plan_id
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="p1", confirmed=True)
            # Mismatched approved_plan_id
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="p1", confirmed=True, approved_plan_id="p2")
            # Missing makase_pending.json even when approved_plan_id matches
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="p1", confirmed=True, approved_plan_id="p1")
            # Empty op with plan_id must NEVER infer "apply"
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.makase_run(cfg, op="", plan_id="p1")
            self.assertIn("Tell me what desktop setting to change", str(ctx.exception))

        # Valid 2-turn approval consumes pending plan atomically; replay fails.
        apply_calls = []

        def _fake_run(cmd, **kwargs):
            if cmd[1] == "ask":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "proposal",
                        "id": "once123",
                        "tier": "confirm",
                        "summary": "Bind Super+K to kitty",
                        "replaces": None,
                    }) + "\n",
                    stderr="",
                )
            if cmd[1] == "apply":
                apply_calls.append(cmd[2])
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"event": "applied", "summary": "Bind Super+K to kitty", "undoable": True}) + "\n",
                    stderr="",
                )
            raise AssertionError(cmd)

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_run), \
             mock.patch.object(fogg, "decide", return_value=([("makase", {"op": "ask", "request": "bind super k to kitty"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev1 = fogg.handle(cfg, "bind super k to kitty", window=win)
            self.assertTrue(ev1.get("confirmation_pending"))
            ev2 = fogg.handle(cfg, "yes", window=win)
            self.assertEqual(ev2["did"][0]["makase_event"], "applied")
            self.assertEqual(apply_calls, ["once123"])
            # Replay of makase_run(op="apply") or second "yes" must not re-apply
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="once123", confirmed=True, approved_plan_id="once123")
            self.assertFalse(os.path.exists(fogg.makase_pending_path()))
            self.assertFalse(os.path.exists(fogg.pending_confirm_path()))

    def test_history_question_and_confirmed_flag_do_not_bypass_makase_confirmation(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        cfg.setdefault("makase", {})["auto_apply_safe"] = True
        cfg["makase"]["allow_auto_apply"] = True
        win = {"class": "foot", "title": "term"}
        apply_calls = []

        def _fake_run(cmd, **kwargs):
            if cmd[1] == "ask":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({
                        "event": "proposal",
                        "id": "kb777",
                        "tier": "confirm",
                        "summary": "Change keybinding for terminal",
                        "replaces": None,
                    }) + "\n",
                    stderr="",
                )
            if cmd[1] == "apply":
                apply_calls.append(cmd[2])
            raise AssertionError(f"Unexpected cmd: {cmd}")

        hist_with_q = "- [2026-12-12 00:00:00] (window: foot) heard: \"change theme\" | you said: \"Which theme?\""
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_run), \
             mock.patch.object(fogg, "recent_exchanges", return_value=hist_with_q), \
             mock.patch.object(fogg, "decide", return_value=([("makase", {"op": "ask", "request": "change keybinding"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev = fogg.handle(cfg, "yes", window=win)
            self.assertTrue(ev.get("confirmation_pending"))
            self.assertEqual(apply_calls, [])

            # Even handle(..., confirmed=True) must NOT auto-apply a new proposal.
            fogg.clear_pending_confirmation()
            ev_conf = fogg.handle(cfg, "change keybinding", window=win, confirmed=True)
            self.assertTrue(ev_conf.get("confirmation_pending"))
            self.assertEqual(apply_calls, [])

    def test_sensitive_keybinding_and_autostart_proposals_always_confirm_even_with_auto_apply_safe(self):
        cfg = fogg.load_config()
        self.assertFalse(fogg.makase_settings({})["auto_apply_safe"])
        cfg.setdefault("makase", {})["auto_apply_safe"] = True
        cfg["makase"]["allow_auto_apply"] = True

        sensitive_cases = (
            ("bind super plus k to kitty", {"event": "proposal", "id": "s1", "tier": "apply", "summary": "Add keybinding Super+K -> kitty", "replaces": None}),
            ("add slack to autostart", {"event": "proposal", "id": "s2", "tier": "apply", "summary": "Enable autostart for Slack", "replaces": None}),
            ("tweak workspace switcher", {"event": "proposal", "id": "s3", "tier": "apply", "summary": "Update config", "file": "~/.config/hypr/bindings.conf", "replaces": None}),
            ("run helper on login", {"event": "proposal", "id": "s4", "tier": "apply", "summary": "Add exec-once entry in autostart.conf", "replaces": None}),
            ("adjust desktop setting", {"event": "proposal", "id": "s5", "tier": "apply", "summary": "Update desktop option", "sensitive": True, "replaces": None}),
        )
        for req_text, payload in sensitive_cases:
            seen_cmds = []

            def _fake_run(cmd, _p=payload, _seen=seen_cmds, **kwargs):
                _seen.append(list(cmd))
                if cmd[1] == "ask":
                    return mock.Mock(returncode=0, stdout=json.dumps(_p) + "\n", stderr="")
                raise AssertionError(f"Sensitive proposal must NOT auto-apply: {cmd}")

            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", side_effect=_fake_run):
                res = fogg.makase_run(cfg, op="ask", request=req_text)
            self.assertEqual(res["makase_event"], "proposal", req_text)
            self.assertEqual(res["makase_plan_id"], payload["id"], req_text)
            self.assertTrue(res.get("makase_confirm"), req_text)
            self.assertEqual(len(seen_cmds), 1, req_text)

    def test_pending_files_permissions_nofollow_expiry_and_cancel_cleanup(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        win = {"class": "foot", "title": "term"}

        # Save proposal -> verify 0o700 dir and 0o600 files
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", return_value=mock.Mock(
                 returncode=0,
                 stdout=json.dumps({"event": "proposal", "id": "perm1", "tier": "confirm", "summary": "Bind Super+T"}) + "\n",
                 stderr="",
             )), \
             mock.patch.object(fogg, "decide", return_value=([("makase", {"op": "ask", "request": "bind super t"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            fogg.handle(cfg, "bind super t", window=win)

        self.assertEqual(stat.S_IMODE(os.lstat(self.run_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(fogg.pending_confirm_path()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(fogg.makase_pending_path()).st_mode), 0o600)

        # Saying "no" clears both pending files
        with mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev_no = fogg.handle(cfg, "no", window=win)
        self.assertTrue(ev_no.get("confirmation_cancelled"))
        self.assertFalse(os.path.exists(fogg.pending_confirm_path()))
        self.assertFalse(os.path.exists(fogg.makase_pending_path()))

        # Unrelated reply ("other") also clears both pending files
        fogg._makase_save_pending(cfg, "perm2", summary="Bind Super+U")
        fogg.save_pending_confirmation(
            cfg,
            [("makase", {"op": "apply", "plan_id": "perm2"})],
            "bind super u",
            win,
            {"plan_id": "perm2", "summary": "Bind Super+U", "prompt": "Say yes", "reason": "makase_confirm"},
        )
        with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "3 PM"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev_other = fogg.handle(cfg, "what time is it", window=win)
        self.assertTrue(ev_other.get("confirmation_abandoned"))
        self.assertFalse(os.path.exists(fogg.pending_confirm_path()))
        self.assertFalse(os.path.exists(fogg.makase_pending_path()))

        # Symlinked pending_confirm.json and makase_pending.json are rejected (O_NOFOLLOW)
        decoy = os.path.join(self.tmp.name, "decoy.json")
        with open(decoy, "w", encoding="utf-8") as fh:
            json.dump({
                "plan_id": "sym1",
                "calls": [["makase", {"op": "apply", "plan_id": "sym1"}]],
                "expires_at": time.time() + 120,
                "reason": "makase_confirm",
                "prompt": "p",
                "summary": "s",
            }, fh)
        os.chmod(decoy, 0o600)
        os.symlink(decoy, fogg.pending_confirm_path())
        self.assertIsNone(fogg.load_pending_confirmation(cfg))
        os.symlink(decoy, fogg.makase_pending_path())
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"):
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="sym1", confirmed=True, approved_plan_id="sym1")
        try:
            os.unlink(fogg.makase_pending_path())
        except OSError:
            pass

        # Expired makase_pending.json is rejected
        fogg._makase_save_pending(cfg, "exp1", summary="Expired")
        with open(fogg.makase_pending_path(), "r+", encoding="utf-8") as fh:
            d = json.load(fh)
            d["expires_at"] = time.time() - 5
            fh.seek(0)
            json.dump(d, fh)
            fh.truncate()
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"):
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="exp1", confirmed=True, approved_plan_id="exp1")

        # clear_pending_confirmation() and expired pending_confirm.json clear both files
        fogg._makase_save_pending(cfg, "clr1", summary="Bind")
        fogg.save_pending_confirmation(
            cfg,
            [("makase", {"op": "apply", "plan_id": "clr1"})],
            "bind",
            win,
            {"plan_id": "clr1", "summary": "Bind", "prompt": "Say yes", "reason": "makase_confirm"},
        )
        fogg.clear_pending_confirmation()
        self.assertFalse(os.path.exists(fogg.pending_confirm_path()))
        self.assertFalse(os.path.exists(fogg.makase_pending_path()))

        fogg._makase_save_pending(cfg, "exp_pc", summary="Bind")
        fogg.save_pending_confirmation(
            cfg,
            [("makase", {"op": "apply", "plan_id": "exp_pc"})],
            "bind",
            win,
            {"plan_id": "exp_pc", "summary": "Bind", "prompt": "Say yes", "reason": "makase_confirm"},
        )
        with open(fogg.pending_confirm_path(), "r+", encoding="utf-8") as fh:
            d = json.load(fh)
            d["expires_at"] = time.time() - 5
            fh.seek(0)
            json.dump(d, fh)
            fh.truncate()
        self.assertIsNone(fogg.load_pending_confirmation(cfg))
        self.assertFalse(os.path.exists(fogg.pending_confirm_path()))
        self.assertFalse(os.path.exists(fogg.makase_pending_path()))

        # Forged pending_confirm.json with non-makase_confirm reason cannot trigger makase apply
        fogg._makase_save_pending(cfg, "forge1", summary="Bind")
        fogg.save_pending_confirmation(
            cfg,
            [("makase", {"op": "apply", "plan_id": "forge1"})],
            "lock",
            win,
            {"summary": "Lock", "prompt": "Lock?", "reason": "route:lock"},
        )
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=AssertionError("Forged reason must not apply")), \
             mock.patch.object(fogg, "decide", return_value=([("ignore", {})], {"model_ms": 1})), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "record_last_reply"):
            ev_forge = fogg.handle(cfg, "yes", window=win)
        self.assertEqual(ev_forge["did"][0]["route"], "ignore")
        self.assertFalse(os.path.exists(fogg.makase_pending_path()))

    def test_cli_makase_apply_succeeds_and_clears_matching_voice_pending(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        win = {"class": "foot", "title": "term"}
        run_cmds = []

        def _fake_run(cmd, **kwargs):
            run_cmds.append(list(cmd))
            if cmd[1] == "ask":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"event": "proposal", "id": "cli123", "tier": "confirm", "summary": "Bind Super+B"}) + "\n",
                    stderr="",
                )
            if cmd[1] == "apply":
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"event": "applied", "summary": "Bind Super+B", "undoable": True}) + "\n",
                    stderr="",
                )
            raise AssertionError(cmd)

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_run):
            # Dry-run CLI apply must not invoke subprocess
            buf_dry = io.StringIO()
            with mock.patch("sys.stdout", new=buf_dry):
                self.assertEqual(fogg.main(["makase", "apply", "-n", "cli123"]), 0)
            self.assertIn("Would apply Makase plan cli123", buf_dry.getvalue())
            self.assertEqual(run_cmds, [])

            # CLI ask prints Plan ID for proposals
            buf_ask = io.StringIO()
            with mock.patch("sys.stdout", new=buf_ask):
                self.assertEqual(fogg.main(["makase", "ask", "bind super b"]), 0)
            self.assertIn("Plan ID: cli123", buf_ask.getvalue())

            # Voice handle creates pending_confirm + makase_pending for cli123
            with mock.patch.object(fogg, "decide", return_value=([("makase", {"op": "ask", "request": "bind super b"})], {"model_ms": 5})), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "log_event"), \
                 mock.patch.object(fogg, "record_last_reply"):
                fogg.handle(cfg, "bind super b", window=win)
            self.assertTrue(os.path.exists(fogg.pending_confirm_path()))
            self.assertTrue(os.path.exists(fogg.makase_pending_path()))

            # CLI apply applies directly and clears matching voice pending files
            buf_apply = io.StringIO()
            with mock.patch("sys.stdout", new=buf_apply):
                self.assertEqual(fogg.main(["makase", "apply", "cli123"]), 0)
            self.assertIn("Bind Super+B", buf_apply.getvalue())
            self.assertFalse(os.path.exists(fogg.pending_confirm_path()))
            self.assertFalse(os.path.exists(fogg.makase_pending_path()))

    def test_makase_consume_pending_rejects_symlinked_run_dir(self):
        cfg = fogg.load_config()
        real_run = os.path.join(self.tmp.name, "real_run")
        os.makedirs(real_run, mode=0o700, exist_ok=True)
        sym_run = os.path.join(self.tmp.name, "sym_run")
        os.symlink(real_run, sym_run)

        with mock.patch.object(fogg, "RUN", real_run):
            fogg._makase_save_pending(cfg, "symdir1", summary="Move bar")
        target_pending = os.path.join(real_run, "makase_pending.json")
        self.assertTrue(os.path.exists(target_pending))

        with mock.patch.object(fogg, "RUN", sym_run), \
             mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=AssertionError("Must not invoke makase through symlinked RUN")):
            self.assertIsNone(fogg._makase_consume_pending("symdir1"))
            self.assertTrue(os.path.exists(target_pending))
            with self.assertRaises(fogg.Problem):
                fogg.makase_run(cfg, op="apply", plan_id="symdir1", confirmed=True, approved_plan_id="symdir1")
            self.assertTrue(os.path.exists(target_pending))
            fogg._makase_clear_pending("symdir1")
            self.assertTrue(os.path.exists(target_pending))

    def test_sensitive_proposal_hyprland_bind_variants_snake_case_and_path_no_false_positives(self):
        cfg = fogg.load_config()
        cfg.setdefault("makase", {})["auto_apply_safe"] = True
        cfg["makase"]["allow_auto_apply"] = True

        adv_cases = (
            ("set bindd shortcut", {"event": "proposal", "id": "a1", "tier": "apply", "summary": "Add bindd rule", "replaces": None}),
            ("add bindm drag", {"event": "proposal", "id": "a2", "tier": "apply", "summary": "Configure bindm mouse drag", "replaces": None}),
            ("add bindl lock action", {"event": "proposal", "id": "a3", "tier": "apply", "summary": "Set bindl on lid close", "replaces": None}),
            ("update binde repeat", {"event": "proposal", "id": "a4", "tier": "apply", "summary": "Add binde volume key", "replaces": None}),
            ("update bindr release", {"event": "proposal", "id": "a5", "tier": "apply", "summary": "Add bindr trigger", "replaces": None}),
            ("adjust key_binding", {"event": "proposal", "id": "a6", "tier": "apply", "category": "key_binding", "summary": "Update setting", "replaces": None}),
            ("enable autostart_app", {"event": "proposal", "id": "a7", "tier": "apply", "category": "autostart_app", "summary": "Enable app", "replaces": None}),
            ("tweak desktop", {"event": "proposal", "id": "a8", "tier": "apply", "summary": "Edit config", "path": "~/.config/hypr/bindings.conf", "replaces": None}),
            ("tweak login", {"event": "proposal", "id": "a9", "tier": "apply", "summary": "Edit config", "path": "~/.config/hypr/autostart.conf", "replaces": None}),
        )
        for req_text, payload in adv_cases:
            self.assertTrue(fogg._makase_is_sensitive_proposal(req_text, req_text, payload), req_text)
            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", side_effect=lambda cmd, _p=payload, **kw: (
                     mock.Mock(returncode=0, stdout=json.dumps(_p) + "\n", stderr="")
                     if cmd[1] == "ask"
                     else (_ for _ in ()).throw(AssertionError(f"Sensitive proposal must NOT auto-apply: {cmd}"))
                 )):
                res = fogg.makase_run(cfg, op="ask", request=req_text)
            self.assertEqual(res["makase_event"], "proposal", req_text)
            self.assertEqual(res["makase_plan_id"], payload["id"], req_text)
            self.assertTrue(res.get("makase_confirm"), req_text)

        harmless_cases = (
            ("switch theme to tokyo night", {"summary": "Set theme to Tokyo Night", "detail": "omarchy theme set tokyo-night", "path": "~/.config/omarchy/current/theme"}),
            ("set font to jetbrains mono", {"summary": "Change font size and family", "category": "font"}),
            ("next wallpaper", {"summary": "Cycle wallpaper", "category": "wallpaper"}),
            ("set gaps to 8", {"summary": "Adjust window gaps and border", "category": "gaps"}),
            ("move bar to bottom", {"summary": "Move bar and dock position", "category": "bar"}),
            ("adjust blur opacity rounding", {"summary": "Enable blur, opacity 0.95, rounding 10", "category": "appearance"}),
        )
        for req_text, ev in harmless_cases:
            self.assertFalse(fogg._makase_is_sensitive_proposal(req_text, req_text, ev), req_text)

    def test_makase_shipped_defaults_normalize_setting_and_cli_opt_in_messaging(self):
        import tomllib
        from contextlib import redirect_stdout

        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertIs(shipped["makase"]["auto_apply_safe"], False)
        self.assertIs(shipped["makase"]["allow_auto_apply"], False)
        ms_shipped = fogg.makase_settings(shipped)
        self.assertFalse(ms_shipped["auto_apply_safe"])
        self.assertFalse(ms_shipped["requested_auto_apply_safe"])
        self.assertFalse(ms_shipped["allow_auto_apply"])
        self.assertFalse(ms_shipped["auto_apply_blocked"])
        self.assertFalse(ms_shipped["auto_apply_effective"])

        self.assertIs(fogg.normalize_setting("makase", "allow_auto_apply", "true"), True)
        self.assertIs(fogg.normalize_setting("makase", "allow_auto_apply", "false"), False)
        with self.assertRaises(fogg.Problem):
            fogg.normalize_setting("makase", "allow_auto_apply", "maybe")

        # Blocked state in `fogg makase status`
        buf_blocked = io.StringIO()
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             redirect_stdout(buf_blocked):
            rc = fogg.cmd_makase({"makase": {"enabled": "auto", "auto_apply_safe": True, "allow_auto_apply": False}}, ["status"])
        self.assertEqual(rc, 0)
        out_blocked = buf_blocked.getvalue()
        self.assertIn("auto_apply=off", out_blocked)
        self.assertIn("auto_apply_safe=true requires makase.allow_auto_apply = true", out_blocked)
        self.assertIn("allow_auto_apply=False", out_blocked)

        # Opted-in state in `fogg makase status`
        buf_on = io.StringIO()
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             redirect_stdout(buf_on):
            rc = fogg.cmd_makase({"makase": {"enabled": "auto", "auto_apply_safe": True, "allow_auto_apply": True}}, ["status"])
        self.assertEqual(rc, 0)
        out_on = buf_on.getvalue()
        self.assertIn("auto_apply=on", out_on)
        self.assertIn("auto_apply_safe=True", out_on)
        self.assertIn("allow_auto_apply=True", out_on)

        # `fogg config set makase.auto_apply_safe true` warns until allow_auto_apply is true
        buf_set1 = io.StringIO()
        with redirect_stdout(buf_set1):
            self.assertEqual(fogg.main(["config", "set", "makase.auto_apply_safe", "true"]), 0)
        self.assertIn(
            "Note: auto_apply_safe stays inactive until you also opt in with: fogg config set makase.allow_auto_apply true",
            buf_set1.getvalue(),
        )
        self.assertEqual(fogg.main(["config", "set", "makase.allow_auto_apply", "true"]), 0)
        buf_set2 = io.StringIO()
        with redirect_stdout(buf_set2):
            self.assertEqual(fogg.main(["config", "set", "makase.auto_apply_safe", "true"]), 0)
        self.assertNotIn("stays inactive", buf_set2.getvalue())

    def test_legacy_auto_apply_safe_without_allow_auto_apply_and_install_sh_upgrade_always_confirms(self):
        import shutil
        import socket
        import tomllib

        harmless_proposal = {
            "event": "proposal",
            "id": "leg123",
            "tier": "apply",
            "summary": "Move the bar to the bottom",
            "detail": "omarchy bar position bottom",
            "replaces": None,
            "changed": False,
        }

        def _fake_ask_only(cmd, **kwargs):
            if cmd[1] == "ask":
                return mock.Mock(returncode=0, stdout=json.dumps(harmless_proposal) + "\n", stderr="")
            raise AssertionError(f"Legacy/non-opted-in config must NEVER auto-apply: {cmd}")

        # 1) Legacy config (auto_apply_safe=True, missing allow_auto_apply) and non-bool truthy values fail closed.
        for bad_allow in (None, False, "true", "yes", 1):
            m_cfg = {"enabled": "auto", "auto_apply_safe": True}
            if bad_allow is not None:
                m_cfg["allow_auto_apply"] = bad_allow
            cfg_case = {"makase": m_cfg}
            ms = fogg.makase_settings(cfg_case)
            self.assertFalse(ms["allow_auto_apply"], repr(bad_allow))
            self.assertFalse(ms["auto_apply_safe"], repr(bad_allow))
            self.assertFalse(ms["auto_apply_effective"], repr(bad_allow))
            self.assertTrue(ms["auto_apply_blocked"], repr(bad_allow))
            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", side_effect=_fake_ask_only):
                res = fogg.makase_run(cfg_case, op="ask", request="move bar to bottom")
            self.assertEqual(res["makase_event"], "proposal")
            self.assertTrue(res.get("makase_confirm"))

        for bad_safe in ("true", 1):
            cfg_bad_safe = {"makase": {"enabled": "auto", "auto_apply_safe": bad_safe, "allow_auto_apply": True}}
            ms = fogg.makase_settings(cfg_bad_safe)
            self.assertFalse(ms["auto_apply_safe"], repr(bad_safe))
            self.assertFalse(ms["auto_apply_effective"], repr(bad_safe))
            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", side_effect=_fake_ask_only):
                res = fogg.makase_run(cfg_bad_safe, op="ask", request="move bar to bottom")
            self.assertEqual(res["makase_event"], "proposal")
            self.assertTrue(res.get("makase_confirm"))

        # 2) Offline `install.sh --no-init` simulation with retained legacy v1.1.0 config.toml.
        with tempfile.TemporaryDirectory(prefix="fogg-upg-") as td:
            home = os.path.join(td, "home")
            pkg_dir = os.path.join(td, "pkg-fogg")
            fake_bin = os.path.join(td, "bin")
            run_dir = os.path.join(td, "r")
            plugin_parent = os.path.join(home, ".config", "omarchy", "plugins")
            user_cfg_dir = os.path.join(home, ".config", "fogg")
            user_cfg_path = os.path.join(user_cfg_dir, "config.toml")
            os.makedirs(pkg_dir)
            os.makedirs(fake_bin)
            os.makedirs(os.path.join(run_dir, "fogg"))
            os.makedirs(plugin_parent)
            os.makedirs(user_cfg_dir)

            shutil.copy2(os.path.join(HERE, "install.sh"), os.path.join(pkg_dir, "install.sh"))
            shutil.copy2(os.path.join(HERE, "config.toml"), os.path.join(pkg_dir, "config.toml"))
            with open(os.path.join(pkg_dir, "fogg"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(os.path.join(pkg_dir, "fogg"), 0o755)
            with open(os.path.join(pkg_dir, "manifest.json"), "w", encoding="utf-8") as fh:
                fh.write('{"id":"easternvikings.fogg"}\n')
            with open(user_cfg_path, "w", encoding="utf-8") as fh:
                fh.write('[model]\nprovider = "local"\n\n[makase]\nenabled = "auto"\nauto_apply_safe = true\ntimeout_s = 12\n')

            for name, body in (
                ("omarchy", "#!/bin/sh\nexit 0\n"),
                ("omarchy-shell", "#!/bin/sh\nexit 0\n"),
                ("omarchy-plugin-list", '#!/bin/sh\necho \'[{"id":"easternvikings.fogg","enabled":true}]\'\n'),
                ("systemctl", "#!/bin/sh\nexit 1\n"),
                ("wtype", "#!/bin/sh\nexit 0\n"),
                ("jq", "#!/bin/sh\ncat >/dev/null\nexit 0\n"),
            ):
                p = os.path.join(fake_bin, name)
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(body)
                os.chmod(p, 0o755)

            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            prev_cwd = os.getcwd()
            try:
                os.chdir(os.path.join(run_dir, "fogg"))
                sock.bind("overlay.sock")
                os.chdir(prev_cwd)
                r = subprocess.run(
                    [os.path.join(pkg_dir, "install.sh"), "--no-init"],
                    text=True,
                    capture_output=True,
                    env={
                        "HOME": home,
                        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
                        "XDG_RUNTIME_DIR": run_dir,
                        "PATH": f"{fake_bin}:/usr/bin:/bin",
                    },
                    timeout=15,
                )
            finally:
                os.chdir(prev_cwd)
                sock.close()

            self.assertEqual(r.returncode, 0, f"stderr:\n{r.stderr}\nstdout:\n{r.stdout}")
            self.assertIn("Kept your config:", r.stdout)
            with open(user_cfg_path, "rb") as fh:
                retained = tomllib.load(fh)
            self.assertIs(retained["makase"]["auto_apply_safe"], True)
            self.assertNotIn("allow_auto_apply", retained["makase"])

            with mock.patch.dict(os.environ, {"FOGG_CONFIG": user_cfg_path}, clear=False), \
                 mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", side_effect=_fake_ask_only):
                loaded = fogg.load_config()
                ms_loaded = fogg.makase_settings(loaded)
                self.assertFalse(ms_loaded["allow_auto_apply"])
                self.assertFalse(ms_loaded["auto_apply_safe"])
                self.assertTrue(ms_loaded["auto_apply_blocked"])
                res_upg = fogg.makase_run(loaded, op="ask", request="move bar to bottom")
            self.assertEqual(res_upg["makase_event"], "proposal")
            self.assertEqual(res_upg["makase_plan_id"], "leg123")
            self.assertTrue(res_upg.get("makase_confirm"))

    def test_makase_gating_matrix_and_sync_config_defaults_preservation(self):
        import tomllib

        harmless_proposal = {
            "event": "proposal",
            "id": "mat100",
            "tier": "apply",
            "summary": "Move the bar to the bottom",
            "detail": "omarchy bar position bottom",
            "replaces": None,
            "changed": False,
        }

        def _fake_ask_only(cmd, **kwargs):
            if cmd[1] == "ask":
                return mock.Mock(returncode=0, stdout=json.dumps(harmless_proposal) + "\n", stderr="")
            raise AssertionError(f"Must require confirmation and not auto-apply: {cmd}")

        # (b1) auto_apply_safe=True AND allow_auto_apply=False -> requires confirmation
        cfg_blocked = {"makase": {"enabled": "auto", "auto_apply_safe": True, "allow_auto_apply": False}}
        self.assertTrue(fogg.makase_settings(cfg_blocked)["auto_apply_blocked"])
        self.assertFalse(fogg.makase_settings(cfg_blocked)["auto_apply_effective"])
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_ask_only):
            res_b = fogg.makase_run(cfg_blocked, op="ask", request="move bar to bottom")
        self.assertTrue(res_b.get("makase_confirm"))

        # (b2) allow_auto_apply=True alone (auto_apply_safe=False) -> requires confirmation
        cfg_opt_only = {"makase": {"enabled": "auto", "auto_apply_safe": False, "allow_auto_apply": True}}
        self.assertFalse(fogg.makase_settings(cfg_opt_only)["auto_apply_blocked"])
        self.assertFalse(fogg.makase_settings(cfg_opt_only)["auto_apply_effective"])
        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_ask_only):
            res_o = fogg.makase_run(cfg_opt_only, op="ask", request="move bar to bottom")
        self.assertTrue(res_o.get("makase_confirm"))

        # (b3) sync_config_defaults() on legacy config inserts allow_auto_apply=false without flipping it true
        legacy_path = os.path.join(self.cfg_dir, "legacy_sync.toml")
        with open(legacy_path, "w", encoding="utf-8") as fh:
            fh.write('[makase]\nenabled = "auto"\nauto_apply_safe = true\ntimeout_s = 12\n')
        added = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), legacy_path)
        self.assertIn("makase.allow_auto_apply", added)
        self.assertEqual(fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), legacy_path), [])
        with open(legacy_path, "rb") as fh:
            synced = tomllib.load(fh)
        self.assertIs(synced["makase"]["auto_apply_safe"], True)
        self.assertIs(synced["makase"]["allow_auto_apply"], False)
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": legacy_path}, clear=False), \
             mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_ask_only):
            loaded_sync = fogg.load_config()
            res_sync = fogg.makase_run(loaded_sync, op="ask", request="move bar to bottom")
        self.assertTrue(res_sync.get("makase_confirm"))

        # (c) Explicit dual opt-in allows harmless tier="apply" without replaces, but still enforces
        #     replaces, non-apply tier, and _makase_is_sensitive_proposal().
        cfg_opt_in = {"makase": {"enabled": "auto", "auto_apply_safe": True, "allow_auto_apply": True}}
        self.assertTrue(fogg.makase_settings(cfg_opt_in)["auto_apply_effective"])
        apply_seen = []

        def _fake_opt_in_apply(cmd, **kwargs):
            if cmd[1] == "ask":
                return mock.Mock(returncode=0, stdout=json.dumps(harmless_proposal) + "\n", stderr="")
            if cmd[1] == "apply":
                apply_seen.append(cmd[2])
                return mock.Mock(
                    returncode=0,
                    stdout=json.dumps({"event": "applied", "summary": "Move the bar to the bottom", "undoable": True}) + "\n",
                    stderr="",
                )
            raise AssertionError(cmd)

        with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
             mock.patch("subprocess.run", side_effect=_fake_opt_in_apply):
            res_ok = fogg.makase_run(cfg_opt_in, op="ask", request="move bar to bottom")
        self.assertEqual(res_ok["makase_event"], "applied")
        self.assertEqual(apply_seen, ["mat100"])

        non_auto_cases = (
            ("move bar to bottom", {"event": "proposal", "id": "rep1", "tier": "apply", "summary": "Move bar", "replaces": "Existing bar config"}),
            ("move bar to bottom", {"event": "proposal", "id": "cnf1", "tier": "confirm", "summary": "Move bar", "replaces": None}),
            ("add bindd shortcut", {"event": "proposal", "id": "sen1", "tier": "apply", "summary": "Add bindd rule", "replaces": None}),
            ("edit hyprland", {"event": "proposal", "id": "sen2", "tier": "apply", "summary": "Tweak option", "path": "~/.config/hypr/hyprland.conf", "replaces": None}),
            ("run on login", {"event": "proposal", "id": "sen3", "tier": "apply", "summary": "Add exec-once rule", "replaces": None}),
            ("enable autostart", {"event": "proposal", "id": "sen4", "tier": "apply", "summary": "Enable autostart app", "replaces": None}),
            ("tweak option", {"event": "proposal", "id": "sen5", "tier": "apply", "summary": "Tweak option", "sensitive": True, "replaces": None}),
        )
        for req_txt, payload in non_auto_cases:
            with mock.patch.object(fogg, "makase_binary", return_value="/usr/local/bin/makase"), \
                 mock.patch("subprocess.run", side_effect=lambda cmd, _p=payload, **kw: (
                     mock.Mock(returncode=0, stdout=json.dumps(_p) + "\n", stderr="")
                     if cmd[1] == "ask"
                     else (_ for _ in ()).throw(AssertionError(f"Must require confirmation for {payload['id']}: {cmd}"))
                 )):
                res_no = fogg.makase_run(cfg_opt_in, op="ask", request=req_txt)
            self.assertEqual(res_no["makase_event"], "proposal", payload["id"])
            self.assertEqual(res_no["makase_plan_id"], payload["id"], payload["id"])
            self.assertTrue(res_no.get("makase_confirm"), payload["id"])


if __name__ == "__main__":
    unittest.main()
