import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tests._helpers import HERE, fogg


class StandaloneCompatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-standalone-test-")
        self.addCleanup(self.tmp.cleanup)

    def _make_exec(self, name, content="#!/bin/sh\nexit 0\n"):
        p = os.path.join(self.tmp.name, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(p, 0o755)
        return p

    def test_distro_detection_and_pkg_hints(self):
        cases = [
            ("ID=arch\nNAME=\"Arch Linux\"\n", "arch", False, False),
            ("ID=cachyos\nID_LIKE=arch\nNAME=\"CachyOS\"\n", "cachyos", False, False),
            ("ID=endeavouros\nID_LIKE=arch\nNAME=\"EndeavourOS\"\n", "endeavouros", False, False),
            ("ID=nixos\nNAME=\"NixOS\"\n", "nixos", False, True),
            ("ID=omarchy\nNAME=\"Omarchy\"\n", "omarchy", True, False),
        ]
        for raw, expected_id, exp_omarchy, exp_nixos in cases:
            osr = os.path.join(self.tmp.name, f"os-release-{expected_id}")
            with open(osr, "w", encoding="utf-8") as fh:
                fh.write(raw)
            with mock.patch.dict(os.environ, {}, clear=False), \
                 mock.patch("shutil.which", return_value=None), \
                 mock.patch("os.path.isdir", return_value=False):
                os.environ.pop("FOGG_DISTRO", None)
                self.assertEqual(fogg.detect_distro(osr), expected_id)
                self.assertEqual(fogg.is_omarchy(osr), exp_omarchy)
                self.assertEqual(fogg.is_nixos(osr), exp_nixos)

        # FOGG_DISTRO override and pkg_install_hint across distros.
        with mock.patch.dict(os.environ, {"FOGG_DISTRO": "nixos"}), \
             mock.patch("shutil.which", return_value=None):
            self.assertTrue(fogg.is_nixos())
            self.assertFalse(fogg.is_omarchy())
            hint = fogg.pkg_install_hint("wtype")
            self.assertIn("NixOS", hint)
            self.assertIn("wtype", hint)
            with self.assertRaises(fogg.Problem) as ctx:
                fogg._install_arch_package("wtype")
            self.assertIn("NixOS", str(ctx.exception))

        with mock.patch.dict(os.environ, {"FOGG_DISTRO": "arch"}):
            with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("pacman", "paru") else None):
                self.assertEqual(fogg.pkg_install_hint("wtype"), "sudo pacman -S wtype")
                self.assertEqual(fogg.pkg_install_hint("quickshell", aur=True), "paru -S quickshell")
            with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("pacman", "yay") else None):
                self.assertEqual(fogg.pkg_install_hint("quickshell", aur=True), "yay -S quickshell")

        with mock.patch.dict(os.environ, {"FOGG_DISTRO": "omarchy"}):
            with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/omarchy-pkg-add" if c == "omarchy-pkg-add" else None):
                self.assertEqual(fogg.pkg_install_hint("wtype"), "omarchy-pkg-add wtype")

    def test_env_python_and_bin_hooks_bypass_uv(self):
        fake_py = self._make_exec("nix-python", "#!/bin/sh\nexit 0\n")
        fake_bin = self._make_exec("nix-fogg", "#!/bin/sh\nexit 0\n")
        fake_qs = self._make_exec("nix-qs", "#!/bin/sh\nexit 0\n")

        with mock.patch.dict(os.environ, {
            "FOGG_BIN": fake_bin,
            "FOGG_QUICKSHELL_BIN": fake_qs,
            "FOGG_STT_TRANSDUCER_PYTHON": fake_py,
            "FOGG_STT_PYTHON": fake_py,
            "FOGG_VOICE_PYTHON": fake_py,
        }):
            self.assertEqual(fogg.fogg_executable(), fake_bin)
            self.assertEqual(fogg.find_quickshell_bin(), fake_qs)
            self.assertEqual(fogg.stt_transducer_python(), fake_py)
            self.assertEqual(fogg.stt_userspace_python(), fake_py)
            self.assertTrue(fogg.stt_transducer_installed())
            self.assertTrue(fogg.stt_userspace_installed())

            # install_transducer_stt skips uv and only verifies the pre-provisioned python.
            calls = []
            with mock.patch.object(fogg, "_run_userspace_stt_step", side_effect=lambda cmd, *a, **kw: calls.append(cmd)):
                out_py = fogg.install_transducer_stt({}, download_models=False)
            self.assertEqual(out_py, fake_py)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], fake_py)
            self.assertIn("sherpa_onnx", calls[0][-1])

            # install_userspace_stt skips uv too.
            calls.clear()
            with mock.patch.object(fogg, "_run_userspace_stt_step", side_effect=lambda cmd, *a, **kw: calls.append(cmd)):
                out_py = fogg.install_userspace_stt()
            self.assertEqual(out_py, fake_py)
            self.assertEqual(len(calls), 1)
            self.assertIn("faster_whisper", calls[0][-1])

            # voice_settings & install_voice respect FOGG_VOICE_PYTHON and bypass uv.
            vs = fogg.voice_settings({})
            self.assertEqual(vs["python"], fake_py)
            with mock.patch.object(fogg, "_run_install_step", side_effect=AssertionError("must not run uv/pip")), \
                 mock.patch.object(fogg, "set_voice_persisted"):
                rc = fogg.install_voice({}, start=False)
            self.assertEqual(rc, 0)

        # Fallback: find_quickshell_bin finds `quickshell` when `qs` is absent.
        with mock.patch.dict(os.environ, {"FOGG_QUICKSHELL_BIN": ""}), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/quickshell" if c == "quickshell" else None):
            self.assertEqual(fogg.find_quickshell_bin(), "quickshell")

    def test_install_and_start_unit_preserves_readonly_nix_store_symlink(self):
        unit_file = os.path.join(self.tmp.name, "systemd", "fogg-tray.service")
        os.makedirs(os.path.dirname(unit_file), exist_ok=True)
        # Simulate a read-only managed unit file (chmod 0444 in a read-only mode or EROFS).
        with open(unit_file, "w", encoding="utf-8") as fh:
            fh.write("[Unit]\nDescription=Nix managed\n")
        os.chmod(unit_file, 0o444)
        self.addCleanup(lambda: os.chmod(unit_file, 0o644) if os.path.exists(unit_file) else None)

        systemctl_calls = []

        def _fake_systemctl(*args, **_kw):
            systemctl_calls.append(args)
            if args[:2] == ("enable", "--now"):
                return mock.MagicMock(returncode=1, stderr="Read-only unit", stdout="")
            return mock.MagicMock(returncode=0, stderr="", stdout="")

        with mock.patch.object(fogg, "_systemctl", side_effect=_fake_systemctl):
            fogg._install_and_start_unit("fogg-tray.service", unit_file, "desc", "/bin/true")

        # Unit contents must remain untouched and fallback to `systemctl --user start` must run.
        with open(unit_file, "r", encoding="utf-8") as fh:
            self.assertIn("Nix managed", fh.read())
        self.assertIn(("daemon-reload",), systemctl_calls)
        self.assertIn(("start", "fogg-tray.service"), systemctl_calls)

    def test_standalone_hyprland_conf_install_dedup_readonly_and_remove(self):
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb

        hypr_dir = os.path.join(self.tmp.name, "hypr-conf")
        os.makedirs(hypr_dir, exist_ok=True)
        lua_path = os.path.join(hypr_dir, "bindings.lua")
        main_lua = os.path.join(hypr_dir, "hyprland.lua")
        fogg_lua = os.path.join(hypr_dir, "fogg.lua")
        fogg_conf = os.path.join(hypr_dir, "fogg.conf")
        main_conf = os.path.join(hypr_dir, "hyprland.conf")
        with open(main_conf, "w", encoding="utf-8") as fh:
            fh.write("monitor = , preferred, auto, 1\n")

        with mock.patch.object(ui_onb, "HYPR_BINDINGS_PATH", os.path.join(hypr_dir, "bindings.conf")):
            res = ui_onb.install_hyprland_binding(
                reload_hypr=False,
                lua_path=lua_path,
                fogg_conf_path=fogg_conf,
                hypr_conf_path=main_conf,
                fogg_lua_path=fogg_lua,
                hypr_lua_path=main_lua,
            )
            self.assertTrue(res["installed"])
            self.assertFalse(res["already_present"])
            self.assertEqual(res["path"], fogg_conf)
            self.assertEqual(res["dialect"], "conf")
            self.assertTrue(res["source_added"])
            self.assertTrue(os.path.isfile(fogg_conf))
            with open(main_conf, "r", encoding="utf-8") as fh:
                mc = fh.read()
            self.assertIn("monitor = , preferred, auto, 1", mc)
            self.assertIn("# >>> fogg", mc)
            self.assertIn(f"source = {fogg_conf}", mc)

            # Second install is idempotent and does not duplicate source line.
            res2 = ui_onb.install_hyprland_binding(
                reload_hypr=False,
                lua_path=lua_path,
                fogg_conf_path=fogg_conf,
                hypr_conf_path=main_conf,
                fogg_lua_path=fogg_lua,
                hypr_lua_path=main_lua,
            )
            self.assertTrue(res2["already_present"])
            self.assertFalse(res2["source_added"])
            with open(main_conf, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read().count("source ="), 1)

            # Removal cleans both hyprland.conf and removes empty fogg.conf without harming user config.
            rem = ui_onb.remove_hyprland_binding(
                reload_hypr=False,
                lua_path=lua_path,
                fogg_conf_path=fogg_conf,
                hypr_conf_path=main_conf,
                fogg_lua_path=fogg_lua,
                hypr_lua_path=main_lua,
            )
            self.assertTrue(rem["removed"])
            self.assertFalse(os.path.exists(fogg_conf))
            with open(main_conf, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "monitor = , preferred, auto, 1\n")

            # Read-only hyprland.conf (e.g. NixOS Home Manager) skips source write gracefully.
            os.chmod(main_conf, 0o444)
            self.addCleanup(lambda: os.chmod(main_conf, 0o644) if os.path.exists(main_conf) else None)
            res_ro = ui_onb.install_hyprland_binding(
                reload_hypr=False,
                lua_path=lua_path,
                fogg_conf_path=fogg_conf,
                hypr_conf_path=main_conf,
                fogg_lua_path=fogg_lua,
                hypr_lua_path=main_lua,
            )
            self.assertTrue(res_ro["installed"])
            self.assertTrue(res_ro["source_skipped"])
            self.assertIn("source =", res_ro["source_hint"])

    def test_standalone_hyprland_057_lua_install_diagnose_repair_and_remove(self):
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb

        hypr_dir = os.path.join(self.tmp.name, "hypr-lua")
        os.makedirs(hypr_dir, exist_ok=True)
        lua_path = os.path.join(hypr_dir, "bindings.lua")
        main_lua = os.path.join(hypr_dir, "hyprland.lua")
        fogg_lua = os.path.join(hypr_dir, "fogg.lua")
        fogg_conf = os.path.join(hypr_dir, "fogg.conf")
        main_conf = os.path.join(hypr_dir, "hyprland.conf")
        with open(main_lua, "w", encoding="utf-8") as fh:
            fh.write('hl.opt("general:gaps_in", 5)\n')

        with mock.patch.object(ui_onb, "HYPR_BINDINGS_PATH", os.path.join(hypr_dir, "bindings.conf")):
            res = ui_onb.install_hyprland_binding(
                reload_hypr=False,
                lua_path=lua_path,
                fogg_conf_path=fogg_conf,
                hypr_conf_path=main_conf,
                fogg_lua_path=fogg_lua,
                hypr_lua_path=main_lua,
            )
            self.assertTrue(res["installed"])
            self.assertEqual(res["path"], fogg_lua)
            self.assertEqual(res["dialect"], "lua")
            self.assertTrue(res["source_added"])
            with open(fogg_lua, "r", encoding="utf-8") as fh:
                fl_txt = fh.read()
            self.assertIn("hl.bind(", fl_txt)
            self.assertIn("hl.dsp.exec_cmd(", fl_txt)
            self.assertNotIn("o.bind_hold", fl_txt)
            with open(main_lua, "r", encoding="utf-8") as fh:
                ml_txt = fh.read()
            self.assertIn('require("fogg")', ml_txt)
            self.assertIn('hl.opt("general:gaps_in", 5)', ml_txt)

            # Standalone fogg.lua must NOT trigger false-positive broken bindings when ~/.local/bin/fogg exists
            # and /usr/bin/fogg does not exist (the ./install.sh --standalone layout).
            standalone_home = os.path.join(self.tmp.name, "standalone-home")
            local_fogg = self._make_exec(os.path.join("standalone-home", ".local", "bin", "fogg"))
            with mock.patch("shutil.which", return_value=None):
                broken_ok = fogg.diagnose_hyprland_fogg_bindings(fogg_lua_path=fogg_lua, home_dir=standalone_home)
            self.assertEqual(broken_ok, [], msg=f"unexpected false-positive broken bind for {local_fogg}: {broken_ok}")

            # Diagnose & repair broken path in fogg.lua keeps pure standalone hl.bind syntax.
            with open(fogg_lua, "w", encoding="utf-8") as fh:
                fh.write('-- >>> fogg\nlocal fogg_bin = "/nonexistent/stale/fogg"\nhl.bind("ALT + Alt_R", hl.dsp.exec_cmd(fogg_bin .. " down"), {})\n-- <<< fogg\n')
            broken = fogg.diagnose_hyprland_fogg_bindings(fogg_lua_path=fogg_lua)
            self.assertEqual(len(broken), 1)
            rep = ui_onb.repair_broken_hyprland_binding(broken, reload_hypr=False)
            self.assertTrue(rep["repaired"])
            with open(fogg_lua, "r", encoding="utf-8") as fh:
                repaired_txt = fh.read()
            self.assertIn("hl.bind(", repaired_txt)
            self.assertNotIn("o.bind_hold", repaired_txt)

            # Remove cleans hyprland.lua and unlinks empty fogg.lua.
            rem = ui_onb.remove_hyprland_binding(
                reload_hypr=False,
                lua_path=lua_path,
                fogg_conf_path=fogg_conf,
                hypr_conf_path=main_conf,
                fogg_lua_path=fogg_lua,
                hypr_lua_path=main_lua,
            )
            self.assertTrue(rem["removed"])
            self.assertFalse(os.path.exists(fogg_lua))
            with open(main_lua, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), 'hl.opt("general:gaps_in", 5)\n')

    def test_standalone_route_and_hyprlua_fallbacks(self):
        # When omarchy-* binaries are absent, _resolve_standalone_argv translates them cleanly.
        avail = {"wpctl", "playerctl", "xdg-open", "kitty", "hyprlock", "gtk-launch"}
        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in avail else None):
            self.assertEqual(
                fogg._resolve_standalone_argv(["omarchy-audio-output-volume", "raise"]),
                ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"],
            )
            self.assertEqual(
                fogg._resolve_standalone_argv(["omarchy-audio-output-volume", "mute-toggle"]),
                ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
            )
            self.assertEqual(
                fogg._resolve_standalone_argv(["omarchy-shell", "media", "playPause"]),
                ["playerctl", "play-pause"],
            )
            self.assertEqual(
                fogg._resolve_standalone_argv(["omarchy-launch-browser", "https://example.com"]),
                ["xdg-open", "https://example.com"],
            )
            self.assertEqual(
                fogg._resolve_standalone_argv(["omarchy-launch-terminal", "bash", "-c", "ls"]),
                ["kitty", "--", "bash", "-c", "ls"],
            )
            self.assertEqual(
                fogg._resolve_standalone_argv(["omarchy-system-lock"]),
                ["hyprlock"],
            )
            self.assertEqual(
                fogg._resolve_standalone_argv(["uwsm-app", "--", "firefox.desktop"]),
                ["gtk-launch", "firefox.desktop"],
            )

        # Read-only resolution (ensure_dirs=False, used by cmd_check) must not create ~/Pictures.
        fake_home = os.path.join(self.tmp.name, "no-pics-home")
        os.makedirs(fake_home, exist_ok=True)
        with mock.patch.dict(os.environ, {"HOME": fake_home}), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/grim" if c == "grim" else None):
            cmd = fogg._resolve_standalone_argv(["omarchy-capture-screenshot", "fullscreen"])
            self.assertEqual(cmd[0], "grim")
            self.assertFalse(os.path.exists(os.path.join(fake_home, "Pictures")))
            cmd2 = fogg._resolve_standalone_argv(["omarchy-capture-screenshot", "fullscreen"], ensure_dirs=True)
            self.assertEqual(cmd2[0], "grim")
            self.assertTrue(os.path.isdir(os.path.join(fake_home, "Pictures")))

        # start_background_voice_install honors FOGG_BIN wrapper when set.
        fake_bin = self._make_exec("bg-nix-fogg", "#!/bin/sh\nexit 0\n")
        with mock.patch.dict(os.environ, {"FOGG_BIN": fake_bin}), \
             mock.patch.object(fogg, "is_voice_installing", return_value=False), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/systemd-run" if c == "systemd-run" else None), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0)) as m_srun:
            self.assertTrue(fogg.start_background_voice_install())
            self.assertIn(fake_bin, m_srun.call_args[0][0])

        # When omarchy-* binary IS present, original argv is preserved untouched.
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/omarchy-audio-output-volume" if c == "omarchy-audio-output-volume" else None):
            orig = ["omarchy-audio-output-volume", "raise"]
            self.assertEqual(fogg._resolve_standalone_argv(orig), orig)

        # Hyprlua dispatcher translations try standalone Hyprland 0.57+ Lua first, then legacy Hyprlang.
        self.assertEqual(
            fogg._hyprlua_dispatch_fallbacks("o.workspaces.focus(3)"),
            [["hl.dsp.focus({ workspace = 3 })"], ["workspace", "3"]],
        )
        self.assertEqual(fogg._hyprlua_dispatch_fallback("hl.dsp.window.close()"), ["killactive", ""])
        self.assertEqual(fogg._hyprlua_dispatch_fallback('hl.dsp.window.fullscreen({ mode = "fullscreen" })'), ["fullscreen", "0"])
        self.assertEqual(fogg._hyprlua_dispatch_fallback('hl.dsp.window.float({ action = "toggle" })'), ["togglefloating", ""])
        self.assertEqual(fogg._hyprlua_dispatch_fallback('hl.dsp.focus({ window = "address:0x1234" })'), ["focuswindow", "address:0x1234"])

        # run_command on Hyprland 0.57+ Lua falls back from o.workspaces.focus(2) -> hl.dsp.focus({ workspace = 2 }).
        ipc_seen = []

        def _fake_ipc_057(cmd, timeout=1.5):
            ipc_seen.append(cmd)
            if "o.workspaces.focus" in cmd:
                return "error: attempt to index a nil value (global 'o')"
            if "hl.dsp.focus({ workspace = 2 })" in cmd:
                return "ok"
            return "error"

        with mock.patch.object(fogg, "_hypr_ipc", side_effect=_fake_ipc_057):
            fogg.run_command(["hyprctl", "dispatch", "o.workspaces.focus(2)"])
        self.assertEqual(ipc_seen, [
            "dispatch o.workspaces.focus(2)",
            "dispatch hl.dsp.focus({ workspace = 2 })",
        ])

        # run_command on legacy Hyprland <0.57 falls through to `dispatch workspace 2`.
        ipc_legacy = []

        def _fake_ipc_legacy(cmd, timeout=1.5):
            ipc_legacy.append(cmd)
            if cmd == "dispatch workspace 2":
                return "ok"
            return "Invalid dispatcher"

        with mock.patch.object(fogg, "_hypr_ipc", side_effect=_fake_ipc_legacy):
            fogg.run_command(["hyprctl", "dispatch", "o.workspaces.focus(2)"])
        self.assertEqual(ipc_legacy, [
            "dispatch o.workspaces.focus(2)",
            "dispatch hl.dsp.focus({ workspace = 2 })",
            "dispatch workspace 2",
        ])

        # open_command falls back to gtk-launch when uwsm-app is absent, and emits hl.dsp.focus (with focuswindow fallback in run_command).
        with mock.patch.dict(os.environ, {"FOGG_DISTRO": "arch"}), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/gtk-launch" if c == "gtk-launch" else None), \
             mock.patch.object(fogg, "_hypr_json", return_value=[]):
            cmd = fogg.open_command({"id": "firefox.desktop", "path": "/usr/share/applications/firefox.desktop", "wmclass": "firefox"})
            self.assertEqual(cmd, ["gtk-launch", "firefox.desktop"])

        with mock.patch.dict(os.environ, {"FOGG_DISTRO": "arch"}), \
             mock.patch.object(fogg, "_hypr_json", return_value=[{"class": "firefox", "address": "0xabc"}]):
            cmd = fogg.open_command({"id": "firefox.desktop", "wmclass": "firefox"})
            self.assertEqual(cmd, ["hyprctl", "dispatch", 'hl.dsp.focus({ window = "address:0xabc" })'])

    def test_device_run_standalone_dnd_brightness_bluetooth_fallbacks(self):
        # 1. makoctl DND fallback when omarchy-shell is absent.
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/makoctl" if c == "makoctl" else None), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="default\ndo-not-disturb\n", stderr="")) as m_run:
            r_st = fogg.device_run({}, "dnd", action="status")
            self.assertIn("on", r_st["answer"].lower())
            r_on = fogg.device_run({}, "dnd", action="on")
            self.assertIn("Do not disturb on", r_on["label"])
            self.assertEqual(m_run.call_args_list[-1][0][0], ["makoctl", "mode", "-a", "do-not-disturb"])

        # 2. swaync-client DND fallback.
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/swaync-client" if c == "swaync-client" else None), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="true\n", stderr="")):
            self.assertIn("on", fogg.device_run({}, "dnd", action="status")["answer"].lower())

        # 3. dunstctl DND fallback.
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/dunstctl" if c == "dunstctl" else None), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="false\n", stderr="")):
            self.assertIn("off", fogg.device_run({}, "dnd", action="status")["answer"].lower())

        # 4. No notification daemon -> clean Problem (never FileNotFoundError).
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.device_run({}, "dnd", action="status")
            self.assertIn("notification daemon", str(ctx.exception).lower())

        # 5. brightnessctl fallback.
        def _bctl_run(argv, **_kw):
            if argv == ["brightnessctl", "get"]:
                return mock.MagicMock(returncode=0, stdout="50\n", stderr="")
            if argv == ["brightnessctl", "max"]:
                return mock.MagicMock(returncode=0, stdout="100\n", stderr="")
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/brightnessctl" if c == "brightnessctl" else None), \
             mock.patch("subprocess.run", side_effect=_bctl_run):
            self.assertIn("50%", fogg.device_run({}, "brightness", action="status")["answer"])
            self.assertIn("Brightness", fogg.device_run({}, "brightness", action="up", target="10")["label"])

        # 6. bluetoothctl fallback.
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/bluetoothctl" if c == "bluetoothctl" else None), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="", stderr="")) as m_bt:
            r_bt = fogg.device_run({}, "bluetooth", action="on")
            self.assertIn("Bluetooth on", r_bt["label"])
            self.assertEqual(m_bt.call_args[0][0], ["bluetoothctl", "power", "on"])

    def test_cmd_check_passes_on_standalone_arch_without_omarchy_bins(self):
        cfg = {
            "_path": "/tmp/cfg.toml",
            "voice": {"enabled": False},
            "subtitles": {"enabled": False},
            "vision": {"enabled": False},
            "route": [
                {"name": "volume", "run": ["omarchy-audio-output-volume", "{change}"]},
                {"name": "open_url", "run": ["omarchy-launch-browser", "{url}"]},
                {"name": "reminder", "run": ["omarchy-reminder", "{minutes}", "{message}"]},
            ],
        }
        avail = {"wtype", "wpctl", "xdg-open"}
        buf = io.StringIO()
        fake_client = mock.MagicMock(provider="gemini")
        fake_client.check.return_value = (True, "Gemini ready", "")
        with mock.patch.dict(os.environ, {"FOGG_DISTRO": "arch", "HYPRLAND_INSTANCE_SIGNATURE": ""}), \
             mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in avail else None), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="unix:///tmp/stt.sock"), \
             mock.patch.object(fogg, "stt_health", return_value={"streaming": True, "model": "kroko"}), \
             mock.patch.object(fogg, "model_client", return_value=fake_client), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]), \
             mock.patch.object(fogg, "resolve_primary_keys", return_value={"talk_bound": True, "talk": "Right Alt", "dictate_bound": False, "dictate": ""}), \
             mock.patch.object(fogg, "aec_status", return_value={"aec_active": False, "stereo_ref": False}), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             redirect_stdout(buf):
            rc = fogg.cmd_check(cfg)
        out = buf.getvalue()
        self.assertEqual(rc, 0, msg=out)
        self.assertIn("route volume: wpctl (standalone fallback)", out)
        self.assertIn("route open_url: xdg-open (standalone fallback)", out)
        self.assertIn("optional on standalone Hyprland", out)

    def test_uninstall_script_cleans_standalone_hyprland_files(self):
        fake_home = os.path.join(self.tmp.name, "fake-home")
        hypr_dir = os.path.join(fake_home, ".config", "hypr")
        os.makedirs(hypr_dir, exist_ok=True)
        # Populate both Hyprland 0.57+ Lua and legacy .conf standalone files.
        with open(os.path.join(hypr_dir, "fogg.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- >>> fogg\nhl.bind(\"ALT + Alt_R\", hl.dsp.exec_cmd(\"fogg down\"), {})\n-- <<< fogg\n")
        with open(os.path.join(hypr_dir, "hyprland.lua"), "w", encoding="utf-8") as fh:
            fh.write('hl.opt("general:border_size", 2)\n\n-- >>> fogg\nrequire("fogg")\n-- <<< fogg\n')
        with open(os.path.join(hypr_dir, "fogg.conf"), "w", encoding="utf-8") as fh:
            fh.write("# >>> fogg\nbindi = ALT, Alt_R, exec, fogg down\n# <<< fogg\n")
        with open(os.path.join(hypr_dir, "hyprland.conf"), "w", encoding="utf-8") as fh:
            fh.write("monitor=,preferred,auto,1\n\n# >>> fogg\nsource = ~/.config/hypr/fogg.conf\n# <<< fogg\n")

        env = dict(os.environ)
        env["HOME"] = fake_home
        env["XDG_CONFIG_HOME"] = os.path.join(fake_home, ".config")
        env["XDG_STATE_HOME"] = os.path.join(fake_home, ".local", "state")
        env["XDG_RUNTIME_DIR"] = os.path.join(self.tmp.name, "fake-run")
        # Stub out systemctl/hyprctl so host systemd/Hyprland are never touched.
        stub_dir = os.path.join(self.tmp.name, "stub-bin")
        for tool in ("systemctl", "hyprctl"):
            self._make_exec(os.path.join("stub-bin", tool))
        env["PATH"] = stub_dir + os.pathsep + env.get("PATH", "")

        r = subprocess.run(["bash", os.path.join(HERE, "uninstall.sh")], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        self.assertFalse(os.path.exists(os.path.join(hypr_dir, "fogg.lua")))
        self.assertFalse(os.path.exists(os.path.join(hypr_dir, "fogg.conf")))
        with open(os.path.join(hypr_dir, "hyprland.lua"), "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), 'hl.opt("general:border_size", 2)\n')
        with open(os.path.join(hypr_dir, "hyprland.conf"), "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "monitor=,preferred,auto,1\n")


if __name__ == "__main__":
    unittest.main()
