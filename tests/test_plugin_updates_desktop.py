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
            self.assertEqual(
                fogg.desktop_run({}, target="idle", op="on")["command"],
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

        legacy_path = os.path.join(self.tmp.name, "legacy.toml")
        with open(legacy_path, "w", encoding="utf-8") as fh:
            fh.write(legacy_txt)

        changes = fogg.sync_config_defaults(shipped_path, legacy_path)
        self.assertIn("-makase.enabled", changes)
        self.assertIn("-makase.auto_apply_safe", changes)
        self.assertIn("-makase.allow_auto_apply", changes)
        self.assertIn("-makase.timeout_s", changes)
        self.assertIn("route.desktop", changes)

        with open(legacy_path, encoding="utf-8") as fh:
            cleaned = fh.read()
        self.assertNotIn("[makase]", cleaned)
        # Idempotent second sync.
        self.assertEqual(fogg.sync_config_defaults(shipped_path, legacy_path), [])

        # Legacy config with `device` auto-registers `desktop`, respecting `enabled = false`.
        min_cfg = {"route": [{"name": "device", "action": "device"}]}
        self.assertIn("desktop", fogg.routes_of(min_cfg))
        off_cfg = {"route": [{"name": "device", "action": "device"}, {"name": "desktop", "enabled": False}]}
        self.assertNotIn("desktop", fogg.routes_of(off_cfg))


if __name__ == "__main__":
    unittest.main()
