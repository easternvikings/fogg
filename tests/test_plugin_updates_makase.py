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


if __name__ == "__main__":
    unittest.main()
