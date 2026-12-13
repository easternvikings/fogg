#!/usr/bin/env python3
"""Offline unit tests for live QML reload bundle, daily release update checks, and native Omarchy desktop controls."""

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
            "overlay/HudOverlay.qml",
            "overlay/Soundcheck.qml",
            "overlay/spark.frag.qsb",
            "overlay/fogg_ribbon.frag.qsb",
            "overlay/silk_ribbon.frag.qsb",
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
        self.assertIn("function runPluginUpdate()", svc_txt)
        self.assertIn("function dismissPluginUpdate()", svc_txt)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_txt = fh.read()
        self.assertIn("pluginAssetPrefix", bar_txt)
        self.assertIn('root.pluginAssetPrefix + "assets/icons/"', bar_txt)
        self.assertIn("updateAvailable", bar_txt)
        self.assertIn("triggerPluginUpdate", bar_txt)
        self.assertIn("triggerDismissUpdate", bar_txt)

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
        def _which_notify_only(name):
            return "/usr/bin/notify-send" if name == "notify-send" else None

        with mock.patch.dict(os.environ, env_clean, clear=True), \
             mock.patch("subprocess.run", side_effect=_fake_run) as m_run, \
             mock.patch.object(fogg, "_fetch_remote_releases", return_value=None), \
             mock.patch("shutil.which", side_effect=_which_notify_only):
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

    def test_release_hooks_omarchy_action_quiet_and_skipped_versions(self):
        # 1. Slug & hook sanitization helpers
        self.assertEqual(fogg._github_repo_slug("https://github.com/easternvikings/fogg"), "easternvikings/fogg")
        self.assertEqual(fogg._github_repo_slug("https://github.com/easternvikings/fogg.git"), "easternvikings/fogg")
        self.assertEqual(fogg._github_repo_slug("git@github.com:easternvikings/fogg.git"), "easternvikings/fogg")
        self.assertEqual(fogg._github_repo_slug("ssh://git@github.com/easternvikings/fogg.git"), "easternvikings/fogg")
        self.assertEqual(fogg._github_repo_slug("https://gitlab.com/easternvikings/fogg"), "")
        self.assertEqual(fogg._github_repo_slug("https://github.com/a/.."), "")
        self.assertEqual(
            fogg._sanitize_release_hook("  <b>Unlock</b> your PC\n\twith your voice!  "),
            "bUnlock/b your PC with your voice!",
        )
        self.assertTrue(fogg._sanitize_release_hook("x" * 240).endswith("…"))
        self.assertLessEqual(len(fogg._sanitize_release_hook("x" * 240)), fogg._UPDATE_HOOK_MAX_LEN)

        # 2. _fetch_remote_releases fetches exact raw.githubusercontent.com tag URL & caps size
        payload = json.dumps({
            "schemaVersion": 1,
            "releases": {
                "9.4.0": {"hook": "Unlock your PC with your voice."},
                "9.4.1": {"hook": "", "notify": False},
            },
        }).encode("utf-8")

        class _FakeResp:
            def __init__(self, data):
                self._data = data
            def read(self, n=-1):
                return self._data if n < 0 else self._data[:n]
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        seen_urls = []
        def _fake_urlopen(req, timeout=5):
            seen_urls.append(req.full_url)
            return _FakeResp(payload)

        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            rels = fogg._fetch_remote_releases("git@github.com:easternvikings/fogg.git", "v9.4.1")
        self.assertEqual(
            seen_urls,
            ["https://raw.githubusercontent.com/easternvikings/fogg/refs/tags/v9.4.1/releases.json"],
        )
        self.assertEqual(rels["9.4.0"], {"hook": "Unlock your PC with your voice.", "notify": True})
        self.assertEqual(rels["9.4.1"], {"hook": "", "notify": False})

        # 3. Skipped feature release + quiet hotfix still notifies once with the feature hook via Omarchy action button
        cfg = fogg.load_config()
        ls_out = "aaa\trefs/tags/v9.4.0\nbbb\trefs/tags/v9.4.1\n"
        captured_cmds = []

        def _fake_run(cmd, **kwargs):
            captured_cmds.append(cmd)
            if cmd[0] == "git" and "ls-remote" in cmd:
                return mock.Mock(returncode=0, stdout=ls_out, stderr="")
            if cmd[0] == "git" and "get-url" in cmd:
                return mock.Mock(returncode=0, stdout="https://github.com/easternvikings/fogg\n", stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        def _which_omarchy(name):
            if name == "omarchy-notification-send":
                return "/usr/bin/omarchy-notification-send"
            if name == "omarchy-launch-floating-terminal-with-presentation":
                return "/usr/bin/omarchy-launch-floating-terminal-with-presentation"
            return None

        env_clean = {k: v for k, v in os.environ.items() if k != "FOGG_DEV_PROFILE"}
        with mock.patch.dict(os.environ, env_clean, clear=True), \
             mock.patch("subprocess.run", side_effect=_fake_run), \
             mock.patch("shutil.which", side_effect=_which_omarchy), \
             mock.patch.object(fogg, "_fetch_remote_releases", return_value=rels):
            res = fogg.check_plugin_updates(cfg, force=True, notify=True, if_due=False)
            self.assertTrue(res["available"])
            self.assertEqual(res["latest"], "9.4.1")
            self.assertEqual(res["hook"], "Unlock your PC with your voice.")
            self.assertEqual(res["hook_version"], "9.4.0")
            self.assertTrue(res["notified_now"])
            self.assertFalse(res["quiet_release"])

            notify_cmds = [c for c in captured_cmds if c[0] == "/usr/bin/omarchy-notification-send"]
            self.assertEqual(len(notify_cmds), 1)
            nc = notify_cmds[0]
            self.assertIn("Fogg v9.4.1 is out", nc)
            self.assertTrue(any("Unlock your PC with your voice." in a for a in nc))
            self.assertIn("--action", nc)
            self.assertIn("Update now", nc)
            self.assertIn("omarchy-launch-floating-terminal-with-presentation", nc)
            self.assertEqual(nc[-4:], ["omarchy", "plugin", "update", "easternvikings.fogg"])

            # Cached summary exposes update + hook without network
            summary = fogg.cached_plugin_update_summary()
            self.assertTrue(summary["update_available"])
            self.assertEqual(summary["update_latest"], "9.4.1")
            self.assertEqual(summary["update_hook"], "Unlock your PC with your voice.")

            # Dismiss hides the widget banner until a newer hooked version ships
            buf_dis = io.StringIO()
            with mock.patch("sys.stdout", new=buf_dis):
                self.assertEqual(fogg.main(["updates", "dismiss"]), 0)
            self.assertIn("Dismissed update banner", buf_dis.getvalue())
            summary_dis = fogg.cached_plugin_update_summary()
            self.assertFalse(summary_dis["update_available"])
            self.assertEqual(summary_dis["update_hook"], "")

            # Subsequent quiet patch 9.4.2 does NOT re-nag or un-dismiss since 9.4.0 hook was already shown
            ls_out = "aaa\trefs/tags/v9.4.0\nbbb\trefs/tags/v9.4.1\nccc\trefs/tags/v9.4.2\n"
            res_patch = fogg.check_plugin_updates(cfg, force=True, notify=True, if_due=False)
            self.assertTrue(res_patch["available"])
            self.assertFalse(res_patch["notified_now"])
            self.assertFalse(fogg.cached_plugin_update_summary()["update_available"])

            # A newer hooked release (9.5.0) brings the widget banner back automatically
            ls_out = "aaa\trefs/tags/v9.4.0\nbbb\trefs/tags/v9.5.0\n"
            rels_next = dict(rels)
            rels_next["9.5.0"] = {"hook": "Voice barge-in over speakers.", "notify": True}
            with mock.patch.object(fogg, "_fetch_remote_releases", return_value=rels_next):
                res_next = fogg.check_plugin_updates(cfg, force=True, notify=True, if_due=False)
            self.assertTrue(res_next["notified_now"])
            summary_next = fogg.cached_plugin_update_summary()
            self.assertTrue(summary_next["update_available"])
            self.assertEqual(summary_next["update_latest"], "9.5.0")
            self.assertEqual(summary_next["update_hook"], "Voice barge-in over speakers.")

            # CLI status & preview display the hook
            buf = io.StringIO()
            with mock.patch("sys.stdout", new=buf):
                self.assertEqual(fogg.main(["updates", "status"]), 0)
                self.assertEqual(fogg.main(["updates", "preview", "--version", "9.5.0", "Voice", "unlock", "demo"]), 0)
            out = buf.getvalue()
            self.assertIn("What's new: Voice barge-in over speakers.", out)
            self.assertIn("Sent preview notification for Fogg v9.5.0.", out)
            self.assertIn("Hook: Voice unlock demo", out)

        # 4. Pure quiet maintenance release (no hooked versions in (current, latest]) stays silent in toast AND widget
        os.remove(fogg.updates_state_path())
        quiet_only = {"9.4.1": {"hook": "", "notify": False}}
        captured_cmds.clear()
        with mock.patch.dict(os.environ, env_clean, clear=True), \
             mock.patch("subprocess.run", side_effect=_fake_run), \
             mock.patch("shutil.which", side_effect=_which_omarchy), \
             mock.patch.object(fogg, "_fetch_remote_releases", return_value=quiet_only):
            res_q = fogg.check_plugin_updates(cfg, force=True, notify=True, if_due=False)
            self.assertTrue(res_q["available"])
            self.assertTrue(res_q["quiet_release"])
            self.assertFalse(res_q["notified_now"])
            self.assertEqual([c for c in captured_cmds if c[0] == "/usr/bin/omarchy-notification-send"], [])
            self.assertFalse(fogg.cached_plugin_update_summary()["update_available"])

    def test_bin_release_hook_authoring_and_validation(self):
        import importlib.machinery
        import importlib.util

        rel_script = os.path.join(HERE, "bin", "release")
        loader = importlib.machinery.SourceFileLoader("fogg_bin_release", rel_script)
        spec = importlib.util.spec_from_loader("fogg_bin_release", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        self.assertEqual(mod.parse_args(["--hook", "Unlock your PC with your voice."])["hook"], "Unlock your PC with your voice.")
        self.assertTrue(mod.parse_args(["--quiet-release", "--skip-check"])["quiet_release"])
        with self.assertRaises(ValueError):
            mod.parse_args(["--hook", "Hi", "--quiet-release"])

        rel_file = os.path.join(self.tmp.name, "releases.json")
        data = mod.load_releases_file(rel_file)
        data["releases"]["1.2.3"] = {"hook": "Older"}
        data["releases"]["1.3.0"] = {"hook": "Unlock your PC with your voice."}
        data["releases"]["1.2.4"] = {"hook": "", "notify": False}
        mod.save_releases_file(rel_file, data)

        with open(rel_file, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["schemaVersion"], 1)
        self.assertEqual(list(saved["releases"].keys()), ["1.3.0", "1.2.4", "1.2.3"])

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


class TestNativeOmarchyDesktopControls(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        self.xdg_cfg = os.path.join(self.home, ".config")
        self.xdg_state = os.path.join(self.home, ".local", "state")
        self.omarchy_path = os.path.join(self.tmp.name, "omarchy")
        self.run_dir = os.path.join(self.tmp.name, "run")
        for d in (
            os.path.join(self.xdg_cfg, "omarchy", "themes", "custom-nord"),
            os.path.join(self.omarchy_path, "themes", "tokyo-night"),
            os.path.join(self.omarchy_path, "themes", "gruvbox"),
            os.path.join(self.omarchy_path, "themes", "catppuccin"),
            os.path.join(self.omarchy_path, "themes", "catppuccin-latte"),
            os.path.join(self.omarchy_path, "themes", "hardware-only"),
            os.path.join(self.xdg_state, "omarchy", "current"),
            self.run_dir,
        ):
            os.makedirs(d, exist_ok=True)
        # Mark `hardware-only` with a `hardware` sentinel so it is excluded unless omarchy-theme-available says ok.
        with open(os.path.join(self.omarchy_path, "themes", "hardware-only", "hardware"), "w", encoding="utf-8") as fh:
            fh.write("special\n")
        with open(os.path.join(self.xdg_state, "omarchy", "current", "theme.name"), "w", encoding="utf-8") as fh:
            fh.write("gruvbox\n")

        self.patchers = [
            mock.patch.dict(
                os.environ,
                {
                    "HOME": self.home,
                    "XDG_CONFIG_HOME": self.xdg_cfg,
                    "XDG_STATE_HOME": self.xdg_state,
                    "OMARCHY_PATH": self.omarchy_path,
                },
            ),
            mock.patch.object(fogg, "RUN", self.run_dir),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)
        fogg._OMARCHY_THEMES_CACHE.update(key=None, themes=None)
        fogg._OMARCHY_FONTS_CACHE.update(key=None, ts=0.0, fonts=None)

    def test_dynamic_theme_discovery_cache_invalidation_and_matching(self):
        with mock.patch("shutil.which", return_value=None):
            themes = fogg.omarchy_themes()
        slugs = [t["slug"] for t in themes]
        self.assertIn("tokyo-night", slugs)
        self.assertIn("custom-nord", slugs)
        self.assertNotIn("hardware-only", slugs)

        self.assertEqual(fogg.find_omarchy_theme(themes, "Tokyo Night", strict=True)["slug"], "tokyo-night")
        self.assertEqual(fogg.find_omarchy_theme(themes, "tokyo", strict=True)["slug"], "tokyo-night")
        self.assertEqual(fogg.find_omarchy_theme(themes, "catppuccin", strict=True)["slug"], "catppuccin")
        self.assertEqual(fogg.find_omarchy_theme(themes, "tokyo knight", strict=False)["slug"], "tokyo-night")
        self.assertIsNone(fogg.find_omarchy_theme(themes, "nonexistent", strict=True))

        # Adding a new user theme invalidates the stat cache automatically.
        new_theme = os.path.join(self.xdg_cfg, "omarchy", "themes", "rose-pine")
        os.makedirs(new_theme)
        user_themes_dir = os.path.join(self.xdg_cfg, "omarchy", "themes")
        os.utime(user_themes_dir, (time.time() + 2, time.time() + 2))
        with mock.patch("shutil.which", return_value=None):
            refreshed = [t["slug"] for t in fogg.omarchy_themes()]
        self.assertIn("rose-pine", refreshed)

    def test_theme_set_next_random_undo_list_and_status(self):
        ran = []
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran.append(argv)):
            res_set = fogg.desktop_run({}, target="theme", op="set", value="Tokyo Night")
            self.assertEqual(res_set["command"], ["omarchy-theme-set", "tokyo-night"])
            self.assertTrue(res_set["silent"])
            # Previous theme (`gruvbox`) was saved for 1-step undo.
            self.assertEqual(fogg._desktop_read_prev_theme(), "gruvbox")

            # Simulate current theme now being `tokyo-night`, then undo back to `gruvbox`.
            with open(os.path.join(self.xdg_state, "omarchy", "current", "theme.name"), "w", encoding="utf-8") as fh:
                fh.write("tokyo-night\n")
            res_undo = fogg.desktop_run({}, target="theme", op="undo")
            self.assertEqual(res_undo["command"], ["omarchy-theme-set", "gruvbox"])

            res_next = fogg.desktop_run({}, target="theme", op="next")
            self.assertEqual(res_next["command"][0], "omarchy-theme-set")
            self.assertNotEqual(res_next["command"][1], "tokyo-night")

            res_rand = fogg.desktop_run({}, target="theme", op="random")
            self.assertEqual(res_rand["command"][0], "omarchy-theme-set")
            self.assertNotEqual(res_rand["command"][1], "tokyo-night")

            res_status = fogg.desktop_run({}, target="theme", op="status")
            self.assertIn("Tokyo Night", res_status["answer"])
            res_list = fogg.desktop_run({}, target="theme", op="list")
            self.assertIn("themes installed", res_list["answer"])

    def test_wallpaper_font_bar_polarity_and_toggles(self):
        ran = []
        fake_fonts = ["Adwaita Mono", "JetBrainsMono Nerd Font", "Liberation Mono"]
        with mock.patch.object(fogg, "omarchy_fonts", return_value=fake_fonts), \
             mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran.append(argv)):
            self.assertEqual(
                fogg.desktop_run({}, target="wallpaper", op="next")["command"],
                ["omarchy-theme-bg-next"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="font", op="set", value="JetBrains Mono")["command"],
                ["omarchy-font-set", "JetBrainsMono Nerd Font"],
            )
            # Critical bar polarity: `omarchy-toggle-bar on` hides; `off` shows.
            self.assertEqual(
                fogg.desktop_run({}, target="bar", op="hide")["command"],
                ["omarchy-toggle-bar", "on"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="bar", op="show")["command"],
                ["omarchy-toggle-bar", "off"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="bar", op="toggle")["command"],
                ["omarchy-toggle-bar", "toggle"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="bar", op="position", value="bottom")["command"],
                ["omarchy-bar", "position", "bottom"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="bar", op="background", value="transparent")["command"],
                ["omarchy-bar", "background", "glassy"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="animations", op="off")["command"],
                ["omarchy-toggle-animations", "off"],
            )
            with self.assertRaises(fogg.Problem):
                fogg.desktop_run({}, target="idle", op="on")
            self.assertEqual(
                fogg.desktop_run({}, target="idle", op="on", confirmed=True)["command"],
                ["omarchy-toggle-idle", "stay-awake"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="idle", op="off")["command"],
                ["omarchy-toggle-idle", "allow-idle"],
            )
            self.assertEqual(
                fogg.desktop_run({}, target="screensaver", op="toggle")["command"],
                ["omarchy-toggle-screensaver"],
            )
            with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/omarchy-device-touchpad" if c == "omarchy-device-touchpad" else None):
                self.assertEqual(
                    fogg.desktop_run({}, target="touchpad", op="off")["command"],
                    ["omarchy-device-touchpad", "off"],
                )

    def test_sync_config_defaults_strips_legacy_makase_and_adds_desktop_route(self):
        shipped_path = os.path.join(HERE, "config.toml")
        with open(shipped_path, encoding="utf-8") as fh:
            shipped_txt = fh.read()
        legacy_txt = shipped_txt.replace(
            '[updates]\n',
            '[makase]\nenabled = "auto"\nauto_apply_safe = true\nallow_auto_apply = false\ntimeout_s = 12\n\n[updates]\n',
            1,
        )
        # Drop shipped `desktop` route to simulate an older user config.
        idx = legacy_txt.index('[[route]]\nname = "desktop"')
        nxt = legacy_txt.index('[[route]]\nname = "notes"')
        legacy_txt = legacy_txt[:idx] + legacy_txt[nxt:]

        # Embed an inline provider API key and mark legacy config owner-only (0600) inside
        # a traversable (0755) directory under a normal 022 umask to verify migration never
        # widens permissions of either config.toml or config.toml.bak.
        legacy_txt = legacy_txt.replace(
            'api_key_env = "OPENAI_API_KEY"\n',
            'api_key_env = "OPENAI_API_KEY"\napi_key = "sk-legacy-inline-secret"\n',
            1,
        )
        trav_dir = os.path.join(self.tmp.name, "traversable-cfg")
        os.makedirs(trav_dir, mode=0o755, exist_ok=True)
        os.chmod(trav_dir, 0o755)
        legacy_path = os.path.join(trav_dir, "legacy.toml")
        with open(legacy_path, "w", encoding="utf-8") as fh:
            fh.write(legacy_txt)
        os.chmod(legacy_path, 0o600)

        old_umask = os.umask(0o022)
        try:
            changes = fogg.sync_config_defaults(shipped_path, legacy_path)
        finally:
            os.umask(old_umask)
        self.assertIn("-makase.enabled", changes)
        self.assertIn("-makase.auto_apply_safe", changes)
        self.assertIn("-makase.allow_auto_apply", changes)
        self.assertIn("-makase.timeout_s", changes)
        self.assertIn("route.desktop", changes)
        self.assertEqual(stat.S_IMODE(os.stat(legacy_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(legacy_path + ".bak").st_mode), 0o600)
        self.assertFalse(os.path.exists(legacy_path + ".part"))

        with open(legacy_path, encoding="utf-8") as fh:
            cleaned = fh.read()
        self.assertNotIn("[makase]", cleaned)
        self.assertIn('api_key = "sk-legacy-inline-secret"', cleaned)
        # Idempotent second sync.
        self.assertEqual(fogg.sync_config_defaults(shipped_path, legacy_path), [])

        # Legacy config with `device` auto-registers `desktop`, respecting `enabled = false`.
        min_cfg = {"route": [{"name": "device", "action": "device"}]}
        self.assertIn("desktop", fogg.routes_of(min_cfg))
        off_cfg = {"route": [{"name": "device", "action": "device"}, {"name": "desktop", "enabled": False}]}
        self.assertNotIn("desktop", fogg.routes_of(off_cfg))

    def test_desktop_idle_stay_awake_requires_confirmation_and_toggle_fails_closed(self):
        state_dir = os.path.join(self.tmp.name, "fogg-state")
        os.makedirs(state_dir, exist_ok=True)
        shipped_cfg = fogg.load_config(os.path.join(HERE, "config.toml"))
        shipped_cfg["voice"] = {"enabled": False}
        self.assertIn("desktop:idle", fogg.safety_settings(shipped_cfg)["confirm_actions"])
        self.assertIn("desktop:idle", fogg.safety_settings({})["confirm_actions"])

        # Legacy retained config predating `desktop:idle` in confirm_actions MUST still require confirmation.
        legacy_cfg = {
            **shipped_cfg,
            "safety": {
                "confirm_destructive": True,
                "confirm_timeout_s": 30,
                "confirm_routes": ["lock"],
                "confirm_actions": ["window:close"],
            },
        }
        route = fogg.routes_of(shipped_cfg)["desktop"]

        fake_on = mock.Mock(returncode=0, stdout='{"enabled":true}\n', stderr="")
        fake_off = mock.Mock(returncode=0, stdout='{"enabled":false}\n', stderr="")

        for cfg in (shipped_cfg, legacy_cfg):
            # Explicit Stay Awake enablement always requires confirmation.
            for args in (
                {"target": "idle", "op": "on"},
                {"target": "idle", "op": "show"},
                {"target": "idle", "op": "set", "value": "stay-awake"},
                {"target": "idle", "op": "off", "value": "stay-awake"},
            ):
                risk = fogg.classify_risky_action(cfg, route, args, "stay awake")
                self.assertIsNotNone(risk, f"expected confirmation for {args!r}")
                self.assertEqual(risk["reason"], "action:desktop:idle")

            # Read-only status and explicit allow-idle never require confirmation.
            self.assertIsNone(fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "status"}, "idle status"))
            self.assertIsNone(fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "off"}, "allow idle"))
            self.assertIsNone(fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "hide"}, "allow idle"))
            self.assertIsNone(
                fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "set", "value": "allow-idle"}, "allow idle")
            )

            # Toggle requires confirmation when Stay Awake is OFF or unreadable (fail closed),
            # and does NOT require confirmation when Stay Awake is already ON.
            with mock.patch("subprocess.run", return_value=fake_off):
                risk_off = fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "toggle"}, "toggle idle")
                self.assertIsNotNone(risk_off)
                self.assertEqual(risk_off["reason"], "action:desktop:idle")
                self.assertIsNotNone(fogg.classify_risky_action(cfg, route, {"target": "idle"}, "toggle idle"))
            with mock.patch("subprocess.run", side_effect=FileNotFoundError("no binary")):
                risk_err = fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "toggle"}, "toggle idle")
                self.assertIsNotNone(risk_err)
                self.assertEqual(risk_err["reason"], "action:desktop:idle")
            with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="err")):
                self.assertIsNotNone(fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "toggle"}, "toggle idle"))
            with mock.patch("subprocess.run", return_value=fake_on):
                self.assertIsNone(fogg.classify_risky_action(cfg, route, {"target": "idle", "op": "toggle"}, "toggle idle"))

        # Defense-in-depth in desktop_run(): fails closed unconfirmed; pins `allow-idle` when toggling off.
        ran = []
        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran.append(argv)):
            with mock.patch("subprocess.run", return_value=fake_off):
                with self.assertRaises(fogg.Problem):
                    fogg.desktop_run(legacy_cfg, target="idle", op="toggle")
            with mock.patch("subprocess.run", side_effect=FileNotFoundError("no binary")):
                with self.assertRaises(fogg.Problem):
                    fogg.desktop_run(legacy_cfg, target="idle", op="toggle")
            self.assertEqual(ran, [])

            # When Stay Awake is currently ON, unconfirmed toggle pins explicit `allow-idle` (no blind toggle).
            with mock.patch("subprocess.run", return_value=fake_on):
                res_off = fogg.desktop_run(legacy_cfg, target="idle", op="toggle")
            self.assertEqual(res_off["command"], ["omarchy-toggle-idle", "allow-idle"])
            self.assertEqual(ran, [["omarchy-toggle-idle", "allow-idle"]])

            # Explicit opt-out (`confirm_destructive = false`) permits unconfirmed Stay Awake.
            opt_out = {**legacy_cfg, "safety": {**legacy_cfg["safety"], "confirm_destructive": False}}
            res_opt = fogg.desktop_run(opt_out, target="idle", op="on")
            self.assertEqual(res_opt["command"], ["omarchy-toggle-idle", "stay-awake"])

        # End-to-end handle() flow: fast-path "stay awake" -> pending confirmation -> "yes" executes.
        ran.clear()
        with mock.patch.multiple(
            fogg,
            STATE_DIR=state_dir,
            LOG=os.path.join(state_dir, "log.jsonl"),
            overlay=mock.MagicMock(),
            run_command=mock.MagicMock(side_effect=lambda argv: ran.append(argv)),
            model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
        ):
            ev1 = fogg.handle(legacy_cfg, "stay awake", window={"class": "foot", "title": "~"})
            self.assertTrue(ev1.get("confirmation_pending"))
            self.assertTrue(ev1["did"][0].get("needs_confirmation"))
            self.assertEqual(ev1["did"][0].get("confirm_reason"), "action:desktop:idle")
            self.assertEqual(ran, [])

            ev2 = fogg.handle(legacy_cfg, "yes", window={"class": "foot", "title": "~"})
            self.assertTrue(ev2.get("confirmed_action"))
            self.assertEqual(ran, [["omarchy-toggle-idle", "stay-awake"]])

            # Fast-path "toggle stay awake" when OFF pauses for confirmation; "no" cancels cleanly.
            ran.clear()
            with mock.patch("subprocess.run", return_value=fake_off):
                ev_tog_off = fogg.handle(legacy_cfg, "toggle stay awake", window={"class": "foot", "title": "~"})
            self.assertTrue(ev_tog_off.get("confirmation_pending"))
            self.assertEqual(ran, [])
            ev_no = fogg.handle(legacy_cfg, "no cancel", window={"class": "foot", "title": "~"})
            self.assertTrue(ev_no.get("confirmation_cancelled"))
            self.assertEqual(ran, [])

            # Fast-path "toggle stay awake" when ON turns Stay Awake off directly with explicit `allow-idle`.
            with mock.patch("subprocess.run", return_value=fake_on):
                ev_tog_on = fogg.handle(legacy_cfg, "toggle stay awake", window={"class": "foot", "title": "~"})
            self.assertFalse(ev_tog_on.get("confirmation_pending"))
            self.assertEqual(ran, [["omarchy-toggle-idle", "allow-idle"]])

            # Fast-path "allow idle" executes directly without confirmation.
            ran.clear()
            ev_allow = fogg.handle(legacy_cfg, "allow idle", window={"class": "foot", "title": "~"})
            self.assertFalse(ev_allow.get("confirmation_pending"))
            self.assertEqual(ran, [["omarchy-toggle-idle", "allow-idle"]])

            # An unrelated prior question + "yes" MUST NOT bypass desktop:idle confirmation.
            ran.clear()
            fogg.clear_pending_confirmation()
            fogg.log_event(
                heard="check calendar",
                window={"class": "foot", "title": "~"},
                did=[{"route": "answer", "args": {"text": "Want me to list tomorrow too?"}, "answer": "Want me to list tomorrow too?"}],
            )
            with mock.patch.object(
                fogg,
                "decide",
                return_value=([("desktop", {"target": "idle", "op": "on"})], {"model_ms": 15}),
            ):
                ev_bypass = fogg.handle(legacy_cfg, "yes", window={"class": "foot", "title": "~"})
            self.assertTrue(ev_bypass.get("confirmation_pending"))
            self.assertEqual(ran, [])

    def test_mixed_action_batch_scopes_confirmation_to_shown_action_only(self):
        state_dir = os.path.join(self.tmp.name, "fogg-state-mixed")
        os.makedirs(state_dir, exist_ok=True)
        cfg = fogg.load_config(os.path.join(HERE, "config.toml"))
        cfg["voice"] = {"enabled": False}
        cfg["harness"] = {"enabled": True, "cwd": self.tmp.name, "confirm_destructive": True}
        win = {"class": "firefox", "title": "Docs"}
        fake_off = mock.Mock(returncode=0, stdout='{"enabled":false}\n', stderr="")

        ran = []
        with mock.patch.multiple(
            fogg,
            STATE_DIR=state_dir,
            LOG=os.path.join(state_dir, "log.jsonl"),
            overlay=mock.MagicMock(),
            run_command=mock.MagicMock(side_effect=lambda argv: ran.append(argv)),
        ):
            # 1) Mixed batch [window:close, desktop:idle(on)]:
            #    Turn 1 prompts ONLY for window:close; nothing executes.
            mixed = [("window", {"action": "close"}), ("desktop", {"target": "idle", "op": "on"})]
            with mock.patch.object(fogg, "decide", return_value=(mixed, {"model_ms": 20})):
                ev1 = fogg.handle(cfg, "close window and stay awake", window=win)
            self.assertTrue(ev1.get("confirmation_pending"))
            self.assertEqual(ev1["did"][0].get("confirm_reason"), "action:window:close")
            self.assertEqual(ran, [])

            #    Turn 2 ("yes") executes ONLY window:close, then independently rechecks
            #    desktop:idle and prompts for Stay Awake without executing it.
            with mock.patch.object(fogg, "decide", side_effect=AssertionError("should not re-route on 'yes'")):
                ev2 = fogg.handle(cfg, "yes", window=win)
            self.assertEqual(len(ran), 1)
            self.assertNotIn("omarchy-toggle-idle", ran[0])
            self.assertTrue(ev2.get("confirmation_pending"))
            self.assertEqual(len(ev2["did"]), 2)
            self.assertEqual(ev2["did"][0]["route"], "window")
            self.assertEqual(ev2["did"][1]["route"], "desktop")
            self.assertTrue(ev2["did"][1].get("needs_confirmation"))
            self.assertEqual(ev2["did"][1].get("confirm_reason"), "action:desktop:idle")
            fo2 = fogg.followup_outcome(cfg, ev2)
            self.assertEqual(fo2["mode"], "confirm")
            self.assertIn("stay awake", fo2["text"].lower())

            #    Turn 3 ("no") cancels the remaining Stay Awake action; idle locking stays enabled.
            ev3_no = fogg.handle(cfg, "no cancel", window=win)
            self.assertTrue(ev3_no.get("confirmation_cancelled"))
            self.assertEqual(len(ran), 1)
            self.assertIsNone(fogg.load_pending_confirmation(cfg))

            #    Repeating Turn 1 -> "yes" -> "yes" runs Stay Awake only after its own confirmation.
            ran.clear()
            with mock.patch.object(fogg, "decide", return_value=(mixed, {"model_ms": 20})):
                fogg.handle(cfg, "close window and stay awake", window=win)
            fogg.handle(cfg, "yes", window=win)
            self.assertEqual(len(ran), 1)
            ev3_yes = fogg.handle(cfg, "yes", window=win)
            self.assertTrue(ev3_yes.get("confirmed_action"))
            self.assertFalse(ev3_yes.get("confirmation_pending"))
            self.assertEqual(ran[-1], ["omarchy-toggle-idle", "stay-awake"])

            # 2) Mixed batch with safe intermediate action: [window:close, bar:hide, idle:toggle(off)].
            #    Confirming window:close runs window:close + safe bar:hide, then stops before idle:toggle.
            ran.clear()
            three_step = [
                ("window", {"action": "close"}),
                ("desktop", {"target": "bar", "op": "hide"}),
                ("desktop", {"target": "idle", "op": "toggle"}),
            ]
            with mock.patch.object(fogg, "decide", return_value=(three_step, {"model_ms": 20})):
                fogg.handle(cfg, "close window hide bar and toggle idle", window=win)
            with mock.patch("subprocess.run", return_value=fake_off):
                ev_mid = fogg.handle(cfg, "yes", window=win)
            self.assertTrue(ev_mid.get("confirmation_pending"))
            self.assertEqual(ev_mid["did"][-1].get("confirm_reason"), "action:desktop:idle")
            self.assertEqual(ran[-1], ["omarchy-toggle-bar", "on"])
            self.assertFalse(any(cmd[0] == "omarchy-toggle-idle" for cmd in ran))
            fogg.clear_pending_confirmation()

            # 3) If pending head route disappeared before reply, confirmation must NOT shift to index 1.
            ran.clear()
            fogg.save_pending_confirmation(
                cfg,
                [("removed_route", {}), ("desktop", {"target": "idle", "op": "on"})],
                "removed then stay awake",
                win,
                {"reason": "route:removed_route", "summary": "Removed", "prompt": "Removed? Say yes."},
            )
            with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Nothing to confirm."})], {"model_ms": 5})):
                fogg.handle(cfg, "yes", window=win)
            self.assertEqual(ran, [])

            # 4) Generic "yes" after a chat-history question (with no saved pending confirmation)
            #    MUST NOT bypass risk checks for ANY newly selected action (neither head harness nor trailing desktop:idle).
            ran.clear()
            harness_calls = []
            fogg.clear_pending_confirmation()
            fogg.log_event(
                heard="clean Downloads",
                window=win,
                did=[{"route": "harness", "args": {"task": "Clean Downloads"}, "answer": "Delete 2 files. Want me to go ahead?"}],
            )
            with mock.patch.object(
                fogg,
                "harness_run",
                side_effect=lambda *a, **kw: (harness_calls.append(kw.get("confirmed")), {"answer": "Deleted.", "silent": False, "tools": [], "session_id": "s1"})[1],
            ), mock.patch.object(
                fogg,
                "decide",
                return_value=(
                    [("harness", {"task": "Delete 2 files in Downloads"}), ("desktop", {"target": "idle", "op": "on"})],
                    {"model_ms": 15},
                ),
            ):
                ev_hist = fogg.handle(cfg, "yes", window=win)
            self.assertTrue(ev_hist.get("confirmation_pending"))
            self.assertEqual(ev_hist["did"][0].get("confirm_reason"), "destructive_harness")
            self.assertEqual(harness_calls, [])
            self.assertEqual(ran, [])

            # Confirming that saved pending harness action executes ONLY harness and prompts independently for desktop:idle.
            with mock.patch.object(
                fogg,
                "harness_run",
                side_effect=lambda *a, **kw: (harness_calls.append(kw.get("confirmed")), {"answer": "Deleted.", "silent": False, "tools": [], "session_id": "s1"})[1],
            ), mock.patch.object(fogg, "decide", side_effect=AssertionError("should not re-route on 'yes'")):
                ev_hist_confirm = fogg.handle(cfg, "yes", window=win)
            self.assertEqual(harness_calls, [True])
            self.assertTrue(ev_hist_confirm.get("confirmation_pending"))
            self.assertEqual(ev_hist_confirm["did"][-1].get("confirm_reason"), "action:desktop:idle")
            self.assertEqual(ran, [])


if __name__ == "__main__":
    unittest.main()
