#!/usr/bin/env python3
"""Offline unit tests for Fogg (standard library only; no model, mic, or network)."""

import array
import importlib.machinery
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
from unittest import mock
import wave

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import (  # noqa: E402
    FakeOverlayServer,
    HERE,
    _STUB_BIN,
    _TEST_SANDBOX,
    fogg,
    load_fogg_module,
    make_wav,
)


class TestVoiceGuidedSetupWizard(unittest.TestCase):
    def setUp(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_setup_tracker_observes_real_fogg_usage(self):
        from ui import onboarding_wizard as ow

        tracker = ow.SetupTracker()
        self.assertEqual(ow.SETUP_ITEM_IDS, ("voice", "model", "music", "wake"))
        self.assertFalse(tracker.talk_key_verified)

        # Model error surfaces trace + model_error hint without marking anything done.
        r_err = tracker.feed(ow.normalize_entry({"heard": "use sonnet", "via": "key", "did": [], "error": "timeout"}))
        self.assertTrue(r_err["model_error"])
        self.assertEqual(r_err["trace"].status, "err")
        self.assertEqual(tracker.done, {})

        # Voice speed/speaker turn verifies talk key and ticks `voice`.
        r_voice = tracker.feed(ow.normalize_entry({
            "heard": "use Michael's voice",
            "via": "key",
            "did": [{"route": "voice", "args": {"speaker": "Michael"}}],
            "model_ms": 620,
        }))
        self.assertTrue(tracker.talk_key_verified)
        self.assertEqual(r_voice["completed"], ["voice"])
        self.assertIn("voice", tracker.done)
        self.assertEqual(r_voice["trace"].action, "voice · Michael")

        # Model turn ticks `model`.
        r_mod = tracker.feed(ow.normalize_entry({
            "heard": "use sonnet",
            "via": "key",
            "did": [{"route": "model", "args": {"op": "switch", "model": "sonnet"}}],
        }))
        self.assertEqual(r_mod["completed"], ["model"])

        # Turning wake word on updates wake_active and shifts prompt to trying hands-free "Fogg, ...".
        self.assertIn("turn on the wake word", tracker.prompt_for("wake"))
        r_wake_on = tracker.feed(ow.normalize_entry({
            "heard": "turn on the wake word",
            "via": "key",
            "did": [{"route": "wake_word", "args": {"state": "on"}}],
        }))
        self.assertTrue(tracker.wake_active)
        self.assertTrue(r_wake_on["wake_changed"])
        self.assertTrue(r_wake_on["refresh_readiness"])
        self.assertNotIn("wake", tracker.done)
        self.assertIn("Fogg,", tracker.prompt_for("wake"))

        # Hands-free wake turn configuring music player cross-credits BOTH `music` and `wake`!
        r_wake_music = tracker.feed(ow.normalize_entry({
            "heard": "use Spotify for music",
            "via": "wake",
            "wake": True,
            "did": [{"route": "music_player", "args": {"op": "set", "player": "spotify"}}],
        }))
        self.assertEqual(set(r_wake_music["completed"]), {"music", "wake"})
        self.assertIn("music", tracker.done)
        self.assertIn("wake", tracker.done)

        # Echo cancellation voice command triggers readiness refresh.
        r_aec = tracker.feed(ow.normalize_entry({
            "heard": "install echo cancellation",
            "via": "key",
            "did": [{"route": "audio_enhance", "args": {"target": "aec", "op": "install"}}],
        }))
        self.assertTrue(r_aec["refresh_readiness"])

        # Ignored entries (announce, ignore route) never mutate state.
        t_ign = ow.normalize_entry({"heard": "(fogg upgrade complete)", "announce": True, "did": [{"route": "answer"}]})
        self.assertTrue(t_ign.ignored)
        self.assertEqual(tracker.feed(t_ign), {})

    def test_log_tail_partial_truncation_and_missing(self):
        from ui import onboarding_wizard as ow

        log_path = os.path.join(self.tmp.name, "log.jsonl")
        tail = ow.LogTail(log_path, start_at_end=True)
        self.assertEqual(tail.poll(), [])

        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write('{"heard": "hello"')
        self.assertEqual(tail.poll(), [])
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(', "did": []}\n')
        items = tail.poll()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["heard"], "hello")

        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write('{"a":1}\n')
        self.assertEqual(tail.poll(), [{"a": 1}])

    def test_match_wizard_command_minimal_lifecycle_only(self):
        from ui import onboarding_wizard as ow

        self.assertEqual(ow.match_wizard_command("open setup"), ("open", ""))
        self.assertEqual(ow.match_wizard_command("fogg, close setup"), ("close", ""))
        self.assertEqual(ow.match_wizard_command("finish setup", wizard_focused=False), ("close", ""))
        self.assertEqual(ow.match_wizard_command("start services"), ("fix", ""))
        self.assertEqual(ow.match_wizard_command("bind talk key"), ("install_key", ""))
        self.assertEqual(ow.match_wizard_command("done", wizard_focused=True), ("close", ""))
        self.assertIsNone(ow.match_wizard_command("done", wizard_focused=False))

        # Real Fogg self-setup utterances must NEVER be hijacked by setup fast-path!
        for real_fogg_phrase in (
            "speak faster",
            "use Michael's voice",
            "use Sonnet",
            "use Spotify for music",
            "turn on the wake word",
            "turn on hands-free",
            "fogg, open settings",
            "fogg, open T3 Code",
            "next",
            "skip",
            "yes",
        ):
            self.assertIsNone(ow.match_wizard_command(real_fogg_phrase), real_fogg_phrase)

    def test_ipc_fast_path_binding_lua_and_minimal_css(self):
        from ui import onboarding as ui_onb
        from ui import onboarding_wizard as ow
        from ui import DEFAULT_THEME

        # 1. IPC state & command queue round-trip + stale-state check
        run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(run_dir)
        ipc = ow.WizardIPC(run_dir)
        self.assertFalse(ipc.is_alive())
        ipc.write_state({"done": ["voice"], "wake_active": False, "talk_key_verified": True})
        self.assertTrue(ipc.is_alive())
        self.assertFalse(ipc.is_alive(now_ms=int(time.time() * 1000) + 10_000))

        ctail = ipc.command_tail(start_at_end=False)
        ipc.append_command("close", source="voice")
        self.assertEqual(ctail.poll()[0]["command"], "close")

        # 2. Fast path in handle() handles explicit setup lifecycle without LLM (`decide` never called)
        cfg = {"wake": {"words": ["fogg", "fog"]}, "overlay": {"show_heard": True}, "voice": {"enabled": False}, "sounds": {"enabled": False}}
        with mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "STATE_DIR", self.tmp.name), \
             mock.patch.object(fogg, "LOG", os.path.join(self.tmp.name, "log.jsonl")), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "dev.fogg.Setup"}), \
             mock.patch.object(fogg, "routes_of", return_value={
                 "setup_wizard": {
                     "name": "setup_wizard",
                     "action": "setup_wizard",
                     "silent": True,
                     "args": {"command": {"map": {"close": "close", "open": "open"}}, "target": {"optional": True}},
                 }
             }), \
             mock.patch.object(fogg, "decide", side_effect=AssertionError("decide must not be called on fast path")):
            ev = fogg.handle(cfg, "fogg, close setup")
        self.assertTrue(ev.get("fast"))
        self.assertEqual(ev.get("model_ms"), 0)
        self.assertEqual(ctail.poll()[0]["command"], "close")

        # 3. setup_wizard_run when closed: `open` spawns setup, other commands answer politely
        ipc.clear_state()
        with mock.patch.object(fogg, "RUN", run_dir), mock.patch.object(fogg, "spawn") as m_spawn:
            r_closed = fogg.setup_wizard_run(cfg, command="close")
            self.assertIn("isn't open", r_closed["answer"])
            m_spawn.assert_not_called()
            r_open = fogg.setup_wizard_run(cfg, command="open")
            self.assertEqual(r_open["kind"], "action")
            m_spawn.assert_called_once()
            self.assertEqual(m_spawn.call_args[0][0][-1], "setup")

        # 4. Hyprland Lua + conf binding detection & idempotent install + modmask decode
        fake_binds = json.dumps([
            {"modmask": 77, "key": "SPACE", "release": False, "dispatcher": "__lua", "arg": "246",
             "description": "fogg: speak to the computer"},
        ])
        with mock.patch("shutil.which", return_value="/usr/bin/hyprctl"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=fake_binds)):
            self.assertEqual(ui_onb.detect_hyprland_talk_key(), ("Super", "Ctrl", "Alt", "Shift", "Space"))

        lua_snip = ui_onb.hyprland_lua_binding_snippet()
        self.assertIn("ALT + Alt_R", lua_snip)
        self.assertIn("ALT + Alt_L", lua_snip)
        conf_snip = ui_onb.hyprland_binding_snippet()
        self.assertIn("Alt_R", conf_snip)
        self.assertIn("Alt_L", conf_snip)
        alt_binds = json.dumps([
            {"modmask": 8, "key": "Alt_R", "release": False, "dispatcher": "__lua", "arg": "371",
             "description": "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)"},
            {"modmask": 8, "key": "Alt_L", "release": False, "dispatcher": "__lua", "arg": "373",
             "description": "Fogg: Left Alt talk key (tap: latch, hold: push-to-talk)"},
        ])
        import ui as ui_pkg
        with mock.patch("shutil.which", return_value="/usr/bin/hyprctl"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=alt_binds)):
            self.assertEqual(ui_onb.detect_hyprland_talk_key(), ("Right Alt",))
            hotkeys = ui_pkg.detect_hyprland_hotkeys()
            self.assertIn("Right Alt", hotkeys["talk"])
            self.assertIn("Left Alt", hotkeys["talk"])

        lua_file = os.path.join(self.tmp.name, "bindings.lua")
        with open(lua_file, "w", encoding="utf-8") as fh:
            fh.write("-- existing lua binds\n")
        res_lua = ui_onb.install_hyprland_binding(lua_file, reload_hypr=False)
        self.assertEqual(res_lua["dialect"], "lua")
        self.assertFalse(res_lua["already_present"])
        self.assertTrue(ui_onb.check_hyprland_binding(lua_file))
        self.assertTrue(ui_onb.install_hyprland_binding(lua_file, reload_hypr=False)["already_present"])

        conf_file = os.path.join(self.tmp.name, "bindings.conf")
        self.assertFalse(ui_onb.install_hyprland_binding(conf_file, reload_hypr=False)["already_present"])
        self.assertTrue(ui_onb.install_hyprland_binding(conf_file, reload_hypr=False)["already_present"])

        # 5. Compact setup dimensions, CSS dark/light, and no obsolete orb module
        self.assertLessEqual(ui_onb.SETUP_DEFAULT_SIZE[0], 560)
        self.assertIn(".fogg-setup-footer", ui_onb._setup_extra_css(DEFAULT_THEME))
        self.assertIn(".fogg-setup-footer", ui_onb._setup_extra_css({**DEFAULT_THEME, "mode": "light"}))
        self.assertFalse(os.path.exists(os.path.join(HERE, "ui", "onboarding_visuals.py")))

    def test_voice_route_speed_speaker_and_list(self):
        import tomllib
        cfg_path = os.path.join(self.tmp.name, "config.toml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write('[voice]\nenabled = true\nspeaker = "af_bella"\nspeed = 1.25\n')
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        voice_route = next(r for r in shipped["route"] if r["name"] == "voice")

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}), \
             mock.patch.object(fogg, "STATE_DIR", self.tmp.name):
            cfg = fogg.load_config()
            fogg.set_voice_persisted(True, cfg)

            # Speed faster & numeric speed
            r_fast = fogg.perform(cfg, voice_route, {"speed": "faster"}, "speak faster", dry=False)
            self.assertEqual(r_fast["kind"], "answer")
            self.assertAlmostEqual(cfg["voice"]["speed"], 1.4, places=2)
            self.assertIn("1.4x", r_fast["label"])

            r_num = fogg.perform(cfg, voice_route, {"speed": "1.6x"}, "set voice speed to 1.6", dry=False)
            self.assertAlmostEqual(cfg["voice"]["speed"], 1.6, places=2)
            self.assertIn("1.6x", r_num["label"])

            r_norm = fogg.perform(cfg, voice_route, {"speed": "normal"}, "normal speed", dry=False)
            self.assertAlmostEqual(cfg["voice"]["speed"], 1.0, places=2)

            # Speaker switch by spoken name updates cfg immediately & persists
            r_spk = fogg.perform(cfg, voice_route, {"speaker": "Michael's voice"}, "use Michael's voice", dry=False)
            self.assertEqual(cfg["voice"]["speaker"], "am_michael")
            self.assertIn("Michael", r_spk["label"])
            reloaded = fogg.load_config()
            self.assertEqual(reloaded["voice"]["speaker"], "am_michael")

            # List & status report speaker + speed cleanly
            r_list = fogg.perform(cfg, voice_route, {"state": "list"}, "list voices", dry=False)
            self.assertIn("Bella", r_list["label"])
            self.assertIn("Michael", r_list["label"])

            r_st = fogg.perform(cfg, voice_route, {"state": "status"}, "what voice are you using?", dry=False)
            self.assertIn("Michael", r_st["label"])
            self.assertIn("1x", r_st["label"])

            # Dry run does not mutate cfg
            r_dry = fogg.perform(cfg, voice_route, {"speaker": "Emma", "speed": "1.5"}, "use Emma at 1.5", dry=True)
            self.assertIn("Would switch", r_dry["label"])
            self.assertEqual(cfg["voice"]["speaker"], "am_michael")

            # Unknown speaker raises clean Problem
            with self.assertRaises(fogg.Problem):
                fogg.perform(cfg, voice_route, {"speaker": "NonexistentVoice99"}, "use nonexistent", dry=False)

    def test_sync_config_defaults_refreshes_builtin_setup_and_voice_routes(self):
        import tomllib
        dst_path = os.path.join(self.tmp.name, "user_config.toml")
        with open(dst_path, "w", encoding="utf-8") as fh:
            fh.write(
                '[model]\nprovider = "claude"\n\n'
                '[[route]]\nname = "wake_word"\n'
                'description = "Switch the wake word \'Fogg\' itself off or on, so that calling its name does nothing: \'turn off the wake word\', \'stop listening for your name\', \'go to sleep\'."\n'
                'run = ["fogg", "wake", "{state}"]\nlabel = "Wake word {state}"\n'
                '[route.args.state]\nmap = { on = "on", off = "off" }\n\n'
                '[[route]]\nname = "voice"\n'
                'description = "Turn Fogg\'s own spoken voice on or off: \'speak aloud\'."\n'
                'action = "voice"\n[route.args.state]\nmap = { on = "on", off = "off" }\n\n'
                '[[route]]\nname = "setup_wizard"\n'
                'description = "Open or voice-control Fogg\'s Setup Wizard."\n'
                'action = "setup_wizard"\nsilent = true\n'
                '[route.args.command]\nmap = { open = "open", next = "next", goto = "goto", close = "close" }\n\n'
                '[[route]]\nname = "ignore"\ndescription = "Do nothing."\naction = "none"\n'
            )
        added = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_path)
        self.assertIn("~route.voice", added)
        self.assertIn("~route.wake_word", added)
        self.assertIn("~route.setup_wizard", added)
        with open(dst_path, "rb") as fh:
            parsed = tomllib.load(fh)
        by_name = {r["name"]: r for r in parsed["route"]}
        self.assertIn("speed", by_name["voice"]["args"])
        self.assertIn("speaker", by_name["voice"]["args"])
        self.assertIn("turn on the wake word", by_name["wake_word"]["description"])
        self.assertNotIn("goto", by_name["setup_wizard"]["args"]["command"]["map"])
        # Idempotent on second sync
        self.assertEqual(fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_path), [])

    def test_plugin_auto_integration_and_first_run_setup_once(self):
        fake_home = os.path.join(self.tmp.name, "home")
        plugin_dir = os.path.join(fake_home, ".config", "omarchy", "plugins", "easternvikings.fogg")
        os.makedirs(plugin_dir, exist_ok=True)
        fake_fogg = os.path.join(plugin_dir, "fogg")
        with open(fake_fogg, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\n")
        with open(os.path.join(plugin_dir, "config.toml"), "w", encoding="utf-8") as fh:
            fh.write('[model]\nprovider = "claude"\n')

        # Auto-links ~/.local/bin/fogg, copies default config.toml, and creates desktop entries.
        changed = fogg.ensure_plugin_integration(
            here=plugin_dir,
            home=fake_home,
            system_bin=os.path.join(self.tmp.name, "nonexistent-usr-bin-fogg"),
        )
        self.assertTrue(changed)
        bin_link = os.path.join(fake_home, ".local", "bin", "fogg")
        self.assertTrue(os.path.islink(bin_link))
        self.assertEqual(os.path.realpath(bin_link), os.path.realpath(fake_fogg))
        self.assertTrue(os.path.isfile(os.path.join(fake_home, ".config", "fogg", "config.toml")))
        self.assertTrue(os.path.isfile(os.path.join(fake_home, ".local", "share", "applications", "fogg-tutorial.desktop")))

        # Second call is a clean no-op.
        self.assertFalse(fogg.ensure_plugin_integration(
            here=plugin_dir,
            home=fake_home,
            system_bin=os.path.join(self.tmp.name, "nonexistent-usr-bin-fogg"),
        ))

        # Skips when /usr/bin/fogg already exists (system package install).
        fake_sys = os.path.join(self.tmp.name, "sys-fogg")
        open(fake_sys, "w", encoding="utf-8").close()
        self.assertFalse(fogg.ensure_plugin_integration(here=plugin_dir, home=fake_home, system_bin=fake_sys))

        # `--first-run` does not interrupt an already-bound user, and only prompts once ever on fresh install.
        st_dir = os.path.join(self.tmp.name, "state-fr")
        run_dir = os.path.join(self.tmp.name, "run-fr")
        os.makedirs(st_dir)
        os.makedirs(run_dir)
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(fogg, "run_onboarding_cli") as m_cli:
            self.assertEqual(fogg.cmd_setup({}, ["--first-run", "--cli"]), 0)
            m_cli.assert_not_called()
            self.assertTrue(os.path.isfile(os.path.join(st_dir, "setup_prompted")))

        # After --reset, a fresh install with no talk key launches setup exactly once.
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=[]), \
             mock.patch.object(fogg, "run_onboarding_cli", return_value=0) as m_cli:
            fogg.cmd_setup({}, ["--reset"])
            self.assertFalse(os.path.exists(os.path.join(st_dir, "setup_prompted")))
            self.assertEqual(fogg.cmd_setup({}, ["--first-run", "--cli"]), 0)
            self.assertEqual(m_cli.call_count, 1)
            # Second call is suppressed by setup_prompted marker.
            self.assertEqual(fogg.cmd_setup({}, ["--first-run", "--cli"]), 0)
            self.assertEqual(m_cli.call_count, 1)

        # Headless `--first-run` (without `--cli`) never burns `setup_prompted` or blocks on CLI prompts.
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "", "DISPLAY": ""}, clear=False), \
             mock.patch.object(fogg, "run_onboarding_cli") as m_cli:
            fogg.cmd_setup({}, ["--reset"])
            self.assertEqual(fogg.cmd_setup({}, ["--first-run"]), 0)
            m_cli.assert_not_called()
            self.assertFalse(os.path.exists(os.path.join(st_dir, "setup_prompted")))

        # `notify_setup_needed_once` sends a single immediate desktop notification on a fresh
        # unprovisioned GUI install (never popping a delayed GTK wizard), and skips dev/headless/ready.
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "IS_DEV_SANDBOX", True), \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}, clear=False), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True) as m_notify:
            self.assertFalse(fogg.notify_setup_needed_once({"setup_needed": True, "setup_missing": ["Talk key"]}))
            m_notify.assert_not_called()

        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "IS_DEV_SANDBOX", False), \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "", "DISPLAY": ""}, clear=False), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True) as m_notify:
            self.assertFalse(fogg.notify_setup_needed_once({"setup_needed": True, "setup_missing": ["Talk key"]}))
            m_notify.assert_not_called()

        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "IS_DEV_SANDBOX", False), \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}, clear=False), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True) as m_notify:
            self.assertFalse(fogg.notify_setup_needed_once({"setup_needed": False, "setup_missing": []}))
            m_notify.assert_not_called()
            self.assertTrue(fogg.notify_setup_needed_once({
                "setup_needed": True,
                "setup_missing": ["Speech recognition", "Talk key"],
            }))
            m_notify.assert_called_once()
            self.assertIn("fogg init", m_notify.call_args[0][1])
            # Second call is suppressed by setup_notified marker.
            self.assertFalse(fogg.notify_setup_needed_once({"setup_needed": True, "setup_missing": ["Talk key"]}))
            self.assertEqual(m_notify.call_count, 1)

        # Service.qml & BarWidget.qml & manifest.json: no silent auto-popup, no keepLoaded stale cache,
        # honest Setup needed state, 1-click Finish setup, and Tutorial launcher.
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        self.assertIn('Qt.resolvedUrl("fogg")', svc_qml)
        self.assertIn("Qt.callLater(root.refreshStatus)", svc_qml)
        self.assertIn("onFoggBinChanged:", svc_qml)
        self.assertNotIn('setup", "--first-run"', svc_qml)
        self.assertIn("function runInit()", svc_qml)
        self.assertIn("function openTutorial()", svc_qml)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn('if (setupNeeded) return "Setup needed"', bar_qml)
        self.assertIn('text: "Finish setup"', bar_qml)
        self.assertIn('title: "Tutorial"', bar_qml)

        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertNotIn("keepLoaded", manifest)

    def test_fogg_init_fenced_bindings_provider_autodetect_and_tutorial_tracker(self):
        from ui import onboarding as ui_onb
        from ui import onboarding_wizard as ow

        # 1. Fenced Lua & conf bindings install cleanly and remove cleanly without touching user lines.
        lua_f = os.path.join(self.tmp.name, "bindings.lua")
        with open(lua_f, "w", encoding="utf-8") as fh:
            fh.write('-- user line\no.bind("SUPER + X", "Custom", "echo hi")\n')
        res = ui_onb.install_hyprland_binding(lua_f, reload_hypr=False)
        self.assertTrue(res["installed"])
        with open(lua_f, encoding="utf-8") as fh:
            after_add = fh.read()
        self.assertIn(ui_onb.FOGG_LUA_MARKER_START, after_add)
        self.assertIn(ui_onb.FOGG_LUA_MARKER_END, after_add)
        self.assertIn("SUPER + X", after_add)

        rem = ui_onb.remove_hyprland_binding(lua_f, reload_hypr=False)
        self.assertTrue(rem["removed"])
        with open(lua_f, encoding="utf-8") as fh:
            after_rem = fh.read()
        self.assertNotIn(ui_onb.FOGG_LUA_MARKER_START, after_rem)
        self.assertNotIn("Alt_R", after_rem)
        self.assertIn("SUPER + X", after_rem)

        # 2. detect_ready_provider auto-detects env API key when no CLI provider is signed in.
        cfg = {"model": {"provider": "claude", "gemini": {"api_key_env": "GEMINI_API_KEY"}}}
        with mock.patch.object(fogg, "cli_provider_auth_status", return_value={"installed": False, "logged_in": False}), \
             mock.patch.object(fogg, "_local_endpoint_reachable", return_value=False), \
             mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-gem-key-1234"}, clear=False):
            prov, detail = fogg.detect_ready_provider(cfg)
        self.assertEqual(prov, "gemini")
        self.assertIn("Gemini", detail)

        # 3. `fogg init` runs STT, confirms Right/Left Alt with default-Yes, auto-detects model,
        # starts background Kokoro voice, marks onboarding done, and opens Tutorial.
        st_dir = os.path.join(self.tmp.name, "state-init")
        run_dir = os.path.join(self.tmp.name, "run-init")
        os.makedirs(st_dir)
        os.makedirs(run_dir)
        prompts = []
        outputs = []
        answers = iter(["", ""])  # Enter = default Yes for keys, Enter = default Yes for background voice

        def fake_input(prompt):
            prompts.append(prompt)
            return next(answers, "")

        default_cfg = {
            "model": {"provider": "claude"},
            "subtitles": {"backend": "transducer", "transducer_final_model": "off", "model": "auto", "gpu": False},
            "voice": {"url": "http://127.0.0.1:8177/stream"},
        }
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=default_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=False), \
             mock.patch.object(fogg, "install_transducer_stt", return_value="/tmp/py") as m_trans, \
             mock.patch.object(fogg, "cmd_subtitles", return_value=0) as m_sub, \
             mock.patch.object(fogg, "install_stt") as m_stt, \
             mock.patch.object(fogg, "detect_activation_keys", return_value=[]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=False), \
             mock.patch.object(ui_onb, "install_hyprland_binding", return_value={"installed": True, "path": lua_f, "reload_error": ""}) as m_bind, \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code (claude.ai)")), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "voice_runtime_installed", return_value=False), \
             mock.patch.object(fogg, "start_background_voice_install", return_value=True) as m_bgv, \
             mock.patch.object(fogg, "_notify_desktop", return_value=True) as m_notif, \
             mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}, clear=False):
            rc = fogg.cmd_init({}, [], input_fn=fake_input, output_fn=outputs.append)

        self.assertEqual(rc, 0)
        m_trans.assert_called_once_with(default_cfg, download_models=True)
        m_sub.assert_called_once_with(default_cfg, ["start"])
        m_stt.assert_not_called()
        m_bind.assert_called_once()
        m_bgv.assert_called_once()
        m_notif.assert_called_once()
        m_spawn.assert_called_once()
        self.assertEqual(m_spawn.call_args[0][0][-1], "tutorial")
        self.assertTrue(any("Right Alt" in p and "[Y/n]" in p for p in prompts))
        self.assertTrue(any("Kokoro" in p and "[Y/n]" in p for p in prompts))

        # Declining keybinding ("n") does NOT touch Hyprland config and prints manual snippet.
        declined_out = []
        declined_ans = iter(["n", "n"])
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value={"model": {"provider": "claude"}, "subtitles": {"model": "auto", "gpu": False}, "voice": {"url": "http://127.0.0.1:8177/stream"}}), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=[]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=False), \
             mock.patch.object(ui_onb, "install_hyprland_binding") as m_bind_no, \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "voice_runtime_installed", return_value=False), \
             mock.patch.object(fogg, "start_background_voice_install") as m_bgv_no, \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc2 = fogg.cmd_init({}, ["--no-tutorial"], input_fn=lambda _p: next(declined_ans, "n"), output_fn=declined_out.append)
        self.assertEqual(rc2, 0)
        m_bind_no.assert_not_called()
        m_bgv_no.assert_not_called()
        self.assertTrue(any("Skipped keybinding" in ln for ln in declined_out))

        # 4. status_snapshot accurately reports setup_needed / setup_missing / stt_ready / voice_installing:
        # optional hotkeys never block setup, while an STT auto-provision error surfaces Speech recognition.
        with mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "stt_transducer_running", return_value=False), \
             mock.patch.object(fogg, "stt_userspace_running", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=[]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=[]), \
             mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]), \
             mock.patch.object(fogg, "read_stt_install_progress", return_value={
                 "active": False, "percent": 0, "stage": "error", "label": "Local STT setup failed",
                 "detail": "", "error": "offline", "updated_at": 1,
             }), \
             mock.patch.object(fogg, "is_voice_installing", return_value=True):
            snap_missing = fogg.status_snapshot({})
        self.assertFalse(snap_missing["stt_ready"])
        self.assertTrue(snap_missing["setup_needed"])
        self.assertEqual(snap_missing["setup_missing"], ["Speech recognition"])
        self.assertTrue(snap_missing["voice_installing"])

        # 5. TutorialTracker observes talk, control, dictation (from log.jsonl), mute, and customize live.
        tt = ow.TutorialTracker()
        self.assertEqual(ow.TUTORIAL_STEP_IDS, ("talk", "control", "dictate", "mute", "customize"))
        self.assertEqual(ow.match_wizard_command("open tutorial"), ("open", ""))
        self.assertEqual(ow.match_wizard_command("fogg, close tutorial"), ("close", ""))

        r1 = tt.feed(ow.normalize_entry({"heard": "what time is it", "via": "key", "did": [{"route": "answer", "args": {"text": "10:30"}}]}))
        self.assertIn("talk", r1["completed"])

        r2 = tt.feed(ow.normalize_entry({"heard": "turn volume up", "via": "key", "did": [{"route": "volume", "args": {"change": "up"}}]}))
        self.assertIn("control", r2["completed"])

        r3 = tt.feed(ow.normalize_entry({"mode": "dictate", "via": "dictate", "words": 5, "chars": 28, "output": "type"}))
        self.assertIn("dictate", r3["completed"])

        self.assertEqual(tt.mark_mute_toggled(True), ["mute"])

        r5 = tt.feed(ow.normalize_entry({"heard": "speak faster", "via": "key", "did": [{"route": "voice", "args": {"speed": "faster"}}]}))
        self.assertIn("customize", r5["completed"])
        self.assertEqual(tt.summary()["completed_count"], 5)

    def test_smooth_reinstall_init_and_check_contracts(self):
        from ui import onboarding as ui_onb

        st_dir = os.path.join(self.tmp.name, "state-smooth")
        run_dir = os.path.join(self.tmp.name, "run-smooth")
        os.makedirs(st_dir)
        os.makedirs(run_dir)
        fake_model = os.path.join(self.tmp.name, "ggml-base.en.bin")
        open(fake_model, "wb").close()
        base_cfg = {
            "model": {"provider": "claude"},
            "subtitles": {"enabled": True, "backend": "whisper", "model": fake_model, "gpu": False},
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
        }

        # 1. `fogg init` starts/installs native fogg-stt and does not re-prompt
        # when Kokoro is already installing in the background.
        out1 = []
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True) as m_ov, \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=base_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "install_stt", return_value=0) as m_stt, \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "is_voice_installing", return_value=True), \
             mock.patch.object(fogg, "start_background_voice_install") as m_bgv, \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc = fogg.cmd_init(base_cfg, ["--no-tutorial"], input_fn=lambda _p: "n", output_fn=out1.append)
        self.assertEqual(rc, 0)
        m_ov.assert_called_once()
        m_stt.assert_called_once()
        m_bgv.assert_not_called()
        self.assertTrue(any("installing in the background" in ln for ln in out1))

        # 2. If install_stt fails, `fogg init` surfaces the Problem clearly.
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=base_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "install_stt", side_effect=fogg.Problem("offline")), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            with self.assertRaises(fogg.Problem):
                fogg.cmd_init(base_cfg, ["--no-tutorial"], input_fn=lambda _p: "n", output_fn=lambda _s: None)

        # 3. `fogg init --ensure-services` starts already-installed STT & voice runtimes non-interactively.
        with mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
             mock.patch.object(fogg, "cmd_subtitles", return_value=0) as m_sub_start, \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "is_voice_installing", return_value=False), \
             mock.patch.object(fogg, "voice_runtime_installed", return_value=True), \
             mock.patch.object(fogg, "cmd_voice", return_value=0) as m_voice_start:
            rc3 = fogg.cmd_init(base_cfg, ["--ensure-services"])
        self.assertEqual(rc3, 0)
        m_sub_start.assert_called_once_with(base_cfg, ["start"])
        m_voice_start.assert_called_once_with(base_cfg, ["start"])

        # 4. `fogg check` treats background Kokoro install and inactive AEC (when wake is off) as ok.
        check_cfg = {
            "_path": os.path.join(self.tmp.name, "config.toml"),
            "route": [{"name": "answer", "action": "answer"}],
            "model": {"provider": "local", "local": {"endpoint": "http://127.0.0.1:11434/v1", "model": "qwen"}},
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
            "subtitles": {"enabled": True, "model": fake_model},
            "vision": {"enabled": False},
            "self_improve": {"enabled": False},
        }
        fake_client = mock.Mock(provider="local")
        fake_client.check.return_value = (True, "local model", "")
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), \
             mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": ""}, clear=False), \
             mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/wtype"), \
             mock.patch.object(fogg, "model_client", return_value=fake_client), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "is_voice_installing", return_value=True), \
             mock.patch.object(fogg, "aec_status", return_value={"aec_active": False, "stereo_ref": False}), \
             mock.patch.object(fogg, "_svc_active", return_value=False):
            chk_rc = fogg.cmd_check(check_cfg)
        self.assertEqual(chk_rc, 0, buf.getvalue())
        self.assertIn("installing Kokoro in background", buf.getvalue())
        self.assertIn("PipeWire echo cancellation (optional", buf.getvalue())

        # 5. Installer scripts auto-enable easternvikings.fogg, support --no-init / --ensure-services, and install wtype.
        with open(os.path.join(HERE, "bin", "install"), encoding="utf-8") as fh:
            bin_inst = fh.read()
        self.assertIn("PLUGIN_FRESHLY_ENABLED", bin_inst)
        self.assertIn("omarchy plugin enable easternvikings.fogg", bin_inst)
        self.assertIn("fogg init --ensure-services", bin_inst)
        self.assertIn("--no-init", bin_inst)
        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            user_inst = fh.read()
        self.assertIn("omarchy-pkg-add wtype", user_inst)
        self.assertIn("omarchy plugin enable easternvikings.fogg", user_inst)

    def test_orb_tour_live_kokoro_progress_and_default_alt_key_priority(self):
        from ui import onboarding as ui_onb
        from ui import onboarding_wizard as ow
        from ui import orb_tour as ui_tour

        # 1. Key detection prefers Right Alt (Fogg) and Left Alt (dictation) even when
        #    complex multi-modifier chords appear earlier in `hyprctl binds -j`.
        mixed_binds = json.dumps([
            {"modmask": 76, "key": "SPACE", "release": False, "dispatcher": "__lua", "arg": "261",
             "description": "Fogg: dictation (tap: latch, hold: push-to-talk)"},
            {"modmask": 77, "key": "SPACE", "release": False, "dispatcher": "__lua", "arg": "265",
             "description": "Fogg: speak to the computer (tap: latch, hold: push-to-talk)"},
            {"modmask": 8, "key": "Alt_R", "release": False, "dispatcher": "__lua", "arg": "371",
             "description": "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)"},
            {"modmask": 8, "key": "Alt_L", "release": False, "dispatcher": "__lua", "arg": "373",
             "description": "Fogg: Left Alt dictation (tap: latch, hold: push-to-talk)"},
        ])
        with mock.patch("shutil.which", return_value="/usr/bin/hyprctl"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout=mixed_binds)):
            self.assertEqual(ui_onb.detect_hyprland_talk_key(), ("Right Alt",))
            self.assertEqual(ui_onb.detect_hyprland_dictate_key(), ("Left Alt",))
            self.assertEqual(fogg.detect_activation_keys()[0], "Right Alt")
            self.assertEqual(fogg.detect_dictation_keys()[0], "Left Alt")

        # 2. Kokoro install progress line parser & live progress persistence/snapshot.
        frac1, det1 = fogg._parse_install_progress_line("\x1b[32mDownloading torch 425.0 MiB / 850.0 MiB\x1b[0m")
        self.assertAlmostEqual(frac1, 0.5, places=2)
        self.assertIn("425.0 MiB / 850.0 MiB", det1)
        frac2, det2 = fogg._parse_install_progress_line("Prepared 12/24 packages")
        self.assertAlmostEqual(frac2, 0.5, places=2)
        self.assertIn("12/24", det2)
        frac3, _ = fogg._parse_install_progress_line("Resolved 42 packages in 1.2s")
        self.assertGreater(frac3, 0.0)
        frac4, det4 = fogg._parse_install_progress_line("Downloading kokoro 64%")
        self.assertAlmostEqual(frac4, 0.64, places=2)
        self.assertIn("kokoro", det4)

        run_dir = os.path.join(self.tmp.name, "run-prog")
        os.makedirs(run_dir)
        with mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=["Left Alt"]):
            fogg._write_voice_install_progress(
                True, 38, stage="torch", label="Installing PyTorch (CUDA)…", detail="torch (320 / 850 MiB)",
            )
            vp = fogg.read_voice_install_progress()
            self.assertTrue(vp["active"])
            self.assertEqual(vp["percent"], 38)
            self.assertEqual(vp["stage"], "torch")
            snap = fogg.status_snapshot({})
            self.assertTrue(snap["voice_installing"])
            self.assertEqual(snap["voice_install_percent"], 38)
            self.assertIn("PyTorch", snap["voice_install_label"])
            self.assertIn("320 / 850 MiB", snap["voice_install_detail"])

        # 3. OrbTourGuide state machine: full 4-step flow, mute prompt, skip, and no-model adaptation.
        g = ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True)
        self.assertEqual(g.current_step_id, "talk")
        self.assertIn("Right Alt", g.current_prompt())
        self.assertEqual(g.current_header(), "Setup 1/4 · Talk to Fogg")

        r1 = g.feed_turn(ow.normalize_entry({"heard": "what time is it", "via": "key", "did": [{"route": "answer", "args": {"text": "10:30"}}]}))
        self.assertTrue(r1["advanced"])
        self.assertEqual(g.current_step_id, "dictate")
        self.assertIn("Left Alt", g.current_prompt())

        r3 = g.feed_turn(ow.normalize_entry({"mode": "dictate", "via": "dictate", "words": 4, "output": "type"}))
        self.assertTrue(r3["advanced"])
        self.assertEqual(g.current_step_id, "mute")

        r4_mute = g.feed_mute_toggle(True)
        self.assertTrue(r4_mute["matched_current"])
        self.assertTrue(r4_mute["awaiting_unmute"])
        self.assertFalse(r4_mute["advanced"])
        self.assertEqual(g.current_step_id, "mute")
        self.assertIn("unmute", g.current_prompt(voice_muted=True).lower())

        r4_unmute = g.feed_mute_toggle(False)
        self.assertTrue(r4_unmute["matched_current"])
        self.assertFalse(r4_unmute["awaiting_unmute"])
        self.assertTrue(r4_unmute["advanced"])
        self.assertEqual(g.current_step_id, "customize")
        self.assertIn("Voice muted", g.current_prompt(voice_muted=True))
        self.assertIn("enable talkback", g.current_prompt(voice_muted=False))
        self.assertIn("enable talkback", g.current_prompt(voice_muted=True))
        self.assertNotIn("Michael", g.current_prompt(voice_muted=False))
        self.assertNotIn("Michael", g.current_prompt(voice_muted=True))

        g_vf_prompt = ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True, voice_ready=True)
        for _ in range(3):
            g_vf_prompt.skip()
        self.assertEqual(g_vf_prompt.current_step_id, "customize")
        self.assertIn("enable talkback", g_vf_prompt.current_prompt(voice_muted=False))
        self.assertIn("enable talkback", g_vf_prompt.current_prompt(voice_muted=True))
        self.assertNotIn("Michael", g_vf_prompt.current_prompt(voice_muted=False))
        self.assertNotIn("Michael", g_vf_prompt.current_prompt(voice_muted=True))

        r5 = g.feed_turn(ow.normalize_entry({"heard": "enable talkback", "via": "key", "did": [{"route": "talkback", "args": {"state": "on"}}]}))
        self.assertTrue(r5["advanced"])
        self.assertTrue(r5["finished"])

        # No-model tour adapts cleanly and exposes Connect model button.
        g_nomod = ow.OrbTourGuide(model_ready=False)
        self.assertEqual(g_nomod.current_step_id, "dictate")
        self.assertEqual(g_nomod.current_tour_meta()["action_cmd"], "connect_model")
        self.assertTrue(g_nomod.skip())
        self.assertEqual(g_nomod.current_step_id, "connect_model")
        self.assertFalse(g_nomod.skip())
        self.assertTrue(g_nomod.finished)

        # Tour-active voice commands match skip/repeat/done only when tour_active=True.
        self.assertEqual(ow.match_wizard_command("skip", tour_active=True), ("skip", ""))
        self.assertEqual(ow.match_wizard_command("fogg, next step", tour_active=True), ("skip", ""))
        self.assertEqual(ow.match_wizard_command("repeat", tour_active=True), ("repeat", ""))
        self.assertEqual(ow.match_wizard_command("stop tutorial", tour_active=True), ("close", ""))
        self.assertIsNone(ow.match_wizard_command("next track", tour_active=True))

        # 4. Tour speech yields immediately on press/tap without triggering deactivate/barge-dismiss.
        with mock.patch.object(fogg, "speaking_now", return_value=True), \
             mock.patch.object(fogg, "speaking_kind", return_value="tour"), \
             mock.patch.object(fogg, "read", return_value=""), \
             mock.patch.object(fogg, "load_pending_confirmation", return_value=None):
            self.assertFalse(fogg._barge_hold_eligible_locked(False, True, cfg={}))
            self.assertFalse(fogg._fogg_is_active_locked(False, True, cfg={}))

        # 5. Live orb tour end-to-end with mocked overlay, live Kokoro progress bar, skip & close IPC.
        tour_run = os.path.join(self.tmp.name, "run-tour")
        tour_state = os.path.join(self.tmp.name, "state-tour")
        os.makedirs(tour_run)
        os.makedirs(tour_state)
        tour_log = os.path.join(tour_state, "log.jsonl")
        sent_msgs = []
        ipc_ctl = ow.WizardIPC(tour_run)

        def fake_overlay(state, **fields):
            sent_msgs.append({"state": state, **{k: v for k, v in fields.items() if v is not None}})
            return True

        def fake_overlay_send(msg):
            sent_msgs.append(dict(msg))
            return True

        def driver():
            for _ in range(40):
                if ipc_ctl.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.12)
            ipc_ctl.append_command("skip", "", source="voice")
            time.sleep(0.20)
            ipc_ctl.append_command("skip", "", source="voice")
            time.sleep(0.20)
            ipc_ctl.append_command("close", "", source="voice")

        drv = threading.Thread(target=driver, daemon=True)
        drv.start()
        with mock.patch.object(fogg, "RUN", tour_run), \
             mock.patch.object(fogg, "STATE_DIR", tour_state), \
             mock.patch.object(fogg, "LOG", tour_log), \
             mock.patch.object(fogg, "overlay", side_effect=fake_overlay), \
             mock.patch.object(fogg, "overlay_send", side_effect=fake_overlay_send), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": False}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": True}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", return_value={
                 "active": True, "percent": 45, "stage": "torch", "label": "Installing PyTorch…", "detail": "",
             }), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))):
            rc = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=5.0)
        drv.join(timeout=2.0)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(tour_state, "onboarding.json")))
        speaking_msgs = [m for m in sent_msgs if m.get("state") == "speaking"]
        self.assertGreaterEqual(len(speaking_msgs), 3)
        self.assertEqual(speaking_msgs[0].get("tour", {}).get("step"), "soundcheck")
        self.assertTrue(speaking_msgs[0].get("progress", {}).get("visible"))
        self.assertAlmostEqual(speaking_msgs[0].get("progress", {}).get("value"), 0.45, places=2)
        self.assertIn("Right Alt", speaking_msgs[1].get("text", ""))
        self.assertEqual(speaking_msgs[1].get("tour", {}).get("step"), "talk")
        self.assertEqual(speaking_msgs[2].get("tour", {}).get("step"), "dictate")

        # 6. `cmd_tutorial` defaults to orb tour (not GTK window) when GUI is available.
        with mock.patch.object(fogg, "RUN", tour_run), \
             mock.patch.object(fogg, "STATE_DIR", tour_state), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}, clear=False), \
             mock.patch.object(ui_tour, "run_orb_tour", return_value=0) as m_orb:
            rc_tut = fogg.cmd_tutorial({}, ["--foreground"])
        self.assertEqual(rc_tut, 0)
        m_orb.assert_called_once()

        # 7. QML contracts: SparkOverlay keeps Kokoro install status bar + visual tour step dots (no tourBar);
        #    BarWidget & Service expose Kokoro progress.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()
        self.assertIn('m.state === "progress"', ov_qml)
        self.assertIn('m.state === "tour"', ov_qml)
        self.assertIn("id: progressBox", ov_qml)
        self.assertIn("id: progressLabelTxt", ov_qml)
        self.assertIn("id: tourDots", ov_qml)
        self.assertNotIn("id: tourBar", ov_qml)
        self.assertNotIn("End setup", ov_qml)
        self.assertNotIn('text: "Report bug"', ov_qml)

        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        self.assertIn("property int voiceInstallPercent", svc_qml)
        self.assertIn("data.voice_install_percent", svc_qml)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn("id: voiceInstallCard", bar_qml)
        self.assertIn("voiceInstallPercent", bar_qml)

        # 8. Unified terminal orb banner, progress bar, primary key resolution, and aligned init data.
        banner_plain = fogg.render_orb_banner(color=False, version="0.1.0")
        self.assertIn("F O G G", banner_plain)
        self.assertIn("Voice layer for Omarchy & Hyprland", banner_plain)
        self.assertIn("✦", banner_plain)
        self.assertNotIn("\x1b[", banner_plain)
        banner_color = fogg.render_orb_banner(color=True)
        self.assertIn("\x1b[", banner_color)
        self.assertIn("42%", fogg._render_progress_bar(42, color=False))
        self.assertEqual(
            fogg._format_model_summary({"model": {"provider": "claude", "claude": {"model": "opus"}}}, "claude", "Claude Code (claude.ai)"),
            "Claude Code · opus (claude.ai)",
        )
        with mock.patch.object(fogg, "detect_activation_keys", return_value=["Super+Ctrl+Alt+Shift+Space", "Right Alt"]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=["Super+Ctrl+Alt+Space", "Left Alt"]):
            rk = fogg.resolve_primary_keys()
        self.assertEqual(rk["talk"], "Right Alt")
        self.assertEqual(rk["dictate"], "Left Alt")
        self.assertEqual(rk["talk_parts"], ("Right Alt",))
        self.assertEqual(rk["dictate_parts"], ("Left Alt",))

    def test_orb_tour_hides_kokoro_progress_bar_on_completion(self):
        import array
        import http.server
        from ui import onboarding_wizard as ow
        from ui import orb_tour as ui_tour

        # 1. Payload formatter hides the bar as soon as Kokoro finishes (never lingers at 100%).
        in_prog = ui_tour._format_voice_progress_payload({
            "active": True, "percent": 45, "stage": "torch", "label": "Installing PyTorch…", "detail": "",
        })
        self.assertTrue(in_prog["visible"])
        self.assertAlmostEqual(in_prog["value"], 0.45, places=2)
        self.assertFalse(in_prog["done"])
        for finished in (
            {"active": False, "percent": 100, "stage": "ready", "label": "Local Kokoro voice ready"},
            {"active": True, "percent": 100, "stage": "ready", "label": "Local Kokoro voice ready"},
            {"active": True, "percent": 99, "stage": "ready", "label": "Local Kokoro voice ready"},
            {"active": True, "percent": 100, "stage": "kokoro", "label": "Installing Kokoro…"},
            {"active": False, "percent": 0, "stage": "error", "error": "failed"},
            None,
        ):
            self.assertEqual(ui_tour._format_voice_progress_payload(finished), {"visible": False})

        # 2. Teardown race: live installer pid just wrote ready/100% before exiting.
        race_run = os.path.join(self.tmp.name, "run-race")
        os.makedirs(race_run)
        with mock.patch.object(fogg, "RUN", race_run), \
             mock.patch.object(fogg, "is_voice_installing", return_value=True):
            fogg._write_voice_install_progress(False, 100, stage="ready", label="Local Kokoro voice ready")
            vp_done = fogg.read_voice_install_progress()
        self.assertFalse(vp_done["active"])
        self.assertEqual(vp_done["stage"], "ready")
        self.assertEqual(vp_done["percent"], 100)

        # 3. End-to-end orb tour: Kokoro transitions from 45% installing -> 100% ready;
        #    progress bar disappears immediately and never lingers under the onboarding prompt.
        tour_run = os.path.join(self.tmp.name, "run-tour-done")
        tour_state = os.path.join(self.tmp.name, "state-tour-done")
        os.makedirs(tour_run)
        os.makedirs(tour_state)
        tour_log = os.path.join(tour_state, "log.jsonl")
        sent_msgs = []
        ipc_ctl = ow.WizardIPC(tour_run)
        prog_state = {
            "val": {"active": True, "percent": 45, "stage": "torch", "label": "Installing PyTorch…", "detail": ""},
            "ready": False,
        }

        def fake_overlay(state, **fields):
            sent_msgs.append({"state": state, **{k: v for k, v in fields.items() if v is not None}})
            return True

        def fake_overlay_send(msg):
            sent_msgs.append(dict(msg))
            return True

        def _wait(cond, timeout=2.0):
            dl = time.monotonic() + timeout
            while time.monotonic() < dl:
                if cond():
                    return True
                time.sleep(0.01)
            return cond()

        def driver():
            _wait(ipc_ctl.is_alive)
            _wait(lambda: len(sent_msgs) >= 1)
            ipc_ctl.append_command("skip", "", source="voice")
            _wait(lambda: any((m.get("tour") or {}).get("step") == "talk" for m in sent_msgs if m.get("state") == "speaking"))
            prog_state["val"] = {"active": False, "percent": 100, "stage": "ready", "label": "Local Kokoro voice ready", "detail": ""}
            prog_state["ready"] = True
            _wait(lambda: any("My local voice is ready!" in m.get("text", "") for m in sent_msgs if m.get("state") == "speaking"))
            ipc_ctl.append_command("close", "", source="cancel")

        drv = threading.Thread(target=driver, daemon=True)
        drv.start()
        with mock.patch.object(fogg, "RUN", tour_run), \
             mock.patch.object(fogg, "STATE_DIR", tour_state), \
             mock.patch.object(fogg, "LOG", tour_log), \
             mock.patch.object(fogg, "overlay", side_effect=fake_overlay), \
             mock.patch.object(fogg, "overlay_send", side_effect=fake_overlay_send), \
             mock.patch.object(fogg, "speak_wav", return_value=0), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": True, "url": ""}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": True}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", side_effect=lambda: dict(prog_state["val"])), \
             mock.patch.object(ui_tour, "_voice_ready_fast", side_effect=lambda _f, _c: prog_state["ready"]), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(ui_tour, "POLL_S", 0.015), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))):
            rc = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=5.0)
        drv.join(timeout=2.0)
        self.assertEqual(rc, 0)
        # Initial prompt showed the live 45% progress bar.
        speaking_msgs = [m for m in sent_msgs if m.get("state") == "speaking"]
        self.assertGreaterEqual(len(speaking_msgs), 2)
        self.assertTrue(speaking_msgs[0].get("progress", {}).get("visible"))
        # Once Kokoro finished, progress was explicitly hidden and never shown at 100% / done.
        hide_msgs = [m for m in sent_msgs if m.get("state") == "progress" and m.get("progress") == {"visible": False}]
        self.assertTrue(hide_msgs, f"expected immediate progress hide message, got {sent_msgs}")
        ready_speaking = [m for m in speaking_msgs if "My local voice is ready!" in m.get("text", "")]
        self.assertTrue(ready_speaking, f"expected ready prompt after Kokoro install, got {speaking_msgs}")
        self.assertEqual(ready_speaking[-1].get("progress"), {"visible": False})
        for m in sent_msgs:
            p = m.get("progress")
            if isinstance(p, dict) and p.get("visible"):
                self.assertFalse(p.get("done"), f"progress bar should never linger with done=True: {m}")
                self.assertLess(float(p.get("value", 0)), 1.0, f"progress bar should never linger at 100%: {m}")

        # 4. VoiceStream end_msg must not re-send stale `progress` from extra_overlay (which would
        #    resurrect a progress bar that was hidden while Fogg was speaking).
        rate = 24000
        pcm = array.array("h", [3000] * int(rate * 0.08)).tobytes()

        class TinyTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a):
                pass
            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                self.send_header("Content-Length", str(len(pcm)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(pcm)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TinyTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        spark_msgs = []

        class FakeSpark:
            def send(self, m):
                spark_msgs.append(dict(m))
                return True
            def close(self):
                pass

        try:
            with mock.patch.object(fogg, "Spark", FakeSpark):
                vs = fogg.VoiceStream(
                    {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream"}},
                    heard="Setup 1/5 · Talk to Fogg",
                    dry=True,
                    kind="tour",
                    extra_overlay={
                        "tour": {"active": True, "step": "talk"},
                        "progress": {"visible": True, "value": 0.5, "label": "Installing…", "done": False},
                    },
                )
                vs.push("Hello there.", "Hello there.")
                vs.finish("Hello there.")
                vs.wait()
            spk_msgs = [m for m in spark_msgs if m.get("state") == "speaking"]
            self.assertGreaterEqual(len(spk_msgs), 2)
            self.assertIn("progress", spk_msgs[0])
            self.assertEqual(spk_msgs[-1].get("tour"), {"active": True, "step": "talk"})
            self.assertNotIn("progress", spk_msgs[-1])
        finally:
            srv.shutdown()
            srv.server_close()

        # 5. SparkOverlay.qml hides progressBox on done === true or value >= 1.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()
        self.assertIn("p.done === true", ov_qml)
        self.assertIn("p.value >= 1", ov_qml)

    def test_orb_tour_soundcheck_opens_tour_while_kokoro_downloads(self):
        import subprocess
        from ui import onboarding_wizard as ow
        from ui import orb_tour as ui_tour

        idle_meta = {"mic": "idle", "speaker": "idle", "target": "mic"}

        # 1. Guide: the soundcheck is an extra first step only when asked for, and never before setup is done.
        self.assertEqual(ow.OrbTourGuide(model_ready=True).current_step_id, "talk")
        self.assertEqual(ow.OrbTourGuide(setup_needed=True, soundcheck=True).current_step_id, "setup_needed")
        g = ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True, soundcheck=True)
        self.assertEqual(g.step_ids, ("soundcheck", "talk", "dictate", "mute", "customize"))
        self.assertEqual(g.current_header(), "Setup 1/5 · Soundcheck")
        self.assertEqual(g.current_prompt(), "Prep your gear for a soundcheck.")
        self.assertEqual(g.current_prompt(voice_muted=True), "Prep your gear for a soundcheck.")
        self.assertEqual(g.current_tour_meta()["soundcheck"], idle_meta)
        self.assertEqual(g.state_snapshot()["step"], "soundcheck")

        # The arrow stays on the microphone while it is tested and when it fails, and a failure says what to check.
        self.assertFalse(g.set_gear("mic", "testing")["advanced"])
        self.assertEqual(g.gear_meta(), {"mic": "testing", "speaker": "idle", "target": "mic"})
        self.assertFalse(g.set_gear("mic", "fail")["advanced"])
        self.assertEqual(g.soundcheck_target, "mic")
        self.assertEqual(g.current_prompt(), ow.SOUNDCHECK_FAIL_PROMPTS["mic"])
        # Confirmed to work: the arrow turns to the speaker, and the line is the plain one again.
        self.assertFalse(g.set_gear("mic", "ok")["advanced"])
        self.assertEqual(g.gear_meta(), {"mic": "ok", "speaker": "idle", "target": "speaker"})
        self.assertEqual(g.current_prompt(), "Prep your gear for a soundcheck.")
        self.assertFalse(g.set_gear("speaker", "fail")["advanced"])
        self.assertEqual(g.current_prompt(), ow.SOUNDCHECK_FAIL_PROMPTS["speaker"])
        # Nonsense changes nothing.
        self.assertFalse(g.set_gear("headphones", "ok")["advanced"])
        self.assertFalse(g.set_gear("speaker", "great")["advanced"])
        self.assertEqual(g.gear["speaker"], "fail")
        # Both confirmed: the step is done and the tour moves on, with no gear on the next step.
        moved = g.set_gear("speaker", "ok")
        self.assertTrue(moved["advanced"])
        self.assertFalse(moved["finished"])
        self.assertEqual(g.current_step_id, "talk")
        self.assertIn("soundcheck", g.tracker.done)
        self.assertNotIn("soundcheck", g.current_tour_meta())
        self.assertEqual(g.current_header(), "Setup 2/5 · Talk to Fogg")

        # Either order works: speaker first leaves the arrow on the microphone.
        g_rev = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        self.assertFalse(g_rev.set_gear("speaker", "ok")["advanced"])
        self.assertEqual(g_rev.soundcheck_target, "mic")
        # A real turn through the talk key is a microphone that works; it is not yet the `talk` step.
        turn = ow.normalize_entry({"heard": "what time is it", "via": "key", "did": [{"route": "answer", "args": {"text": "10:30"}}]})
        r_turn = g_rev.feed_turn(turn)
        self.assertTrue(r_turn["advanced"])
        self.assertEqual(g_rev.current_step_id, "talk")
        self.assertNotIn("talk", g_rev.tracker.done)
        g_turn = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        self.assertFalse(g_turn.feed_turn(turn)["advanced"])
        self.assertEqual(g_turn.gear_meta(), {"mic": "ok", "speaker": "idle", "target": "speaker"})
        failed_turn = ow.normalize_entry({"heard": "what time is it", "via": "key", "error": "model down", "did": []})
        g_err = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_err.feed_turn(failed_turn)
        self.assertEqual(g_err.gear["mic"], "idle")
        # Skipping it goes straight to `talk`.
        g_skip = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        self.assertTrue(g_skip.skip())
        self.assertEqual(g_skip.current_step_id, "talk")
        self.assertIn("soundcheck", g_skip.skipped)

        # Kokoro finishing during the soundcheck upgrades what follows to the voice-first steps, in place.
        g_up = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        self.assertTrue(g_up.enable_voice_tuning())
        self.assertEqual(g_up.current_step_id, "soundcheck")
        self.assertEqual(g_up.step_ids[:2], ("soundcheck", "voice_tune"))
        g_up.set_gear("mic", "ok")
        self.assertTrue(g_up.set_gear("speaker", "ok")["advanced"])
        self.assertEqual(g_up.current_step_id, "voice_tune")
        g_on_talk = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_on_talk.skip()
        self.assertTrue(g_on_talk.enable_voice_tuning())
        self.assertEqual(g_on_talk.current_step_id, "voice_tune")
        g_late = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_late.skip()
        g_late.skip()
        self.assertFalse(g_late.enable_voice_tuning())
        self.assertEqual(g_late.current_step_id, "dictate")

        # Holding on a completed soundcheck while Kokoro finishes avoids flashing silent `talk`.
        g_hold = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_hold.set_gear("mic", "ok", wait_for_voice=True)
        r_wait = g_hold.set_gear("speaker", "ok", wait_for_voice=True)
        self.assertFalse(r_wait["advanced"])
        self.assertTrue(r_wait["waiting_for_voice"])
        self.assertTrue(g_hold.soundcheck_waiting)
        self.assertEqual(g_hold.current_step_id, "soundcheck")
        self.assertEqual(g_hold.current_prompt(), ow.SOUNDCHECK_SPEAKER_PROMPT)
        self.assertIn("soundcheck", g_hold.tracker.done)
        self.assertTrue(g_hold.enable_voice_tuning())
        r_rel = g_hold.release_soundcheck()
        self.assertTrue(r_rel["advanced"])
        self.assertFalse(g_hold.soundcheck_waiting)
        self.assertEqual(g_hold.current_step_id, "voice_tune")

        # If Kokoro fails/stops while holding, release falls back cleanly to `talk`.
        g_fb = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_fb.set_gear("mic", "ok", wait_for_voice=True)
        g_fb.set_gear("speaker", "ok", wait_for_voice=True)
        self.assertTrue(g_fb.release_soundcheck()["advanced"])
        self.assertEqual(g_fb.current_step_id, "talk")

        # Skipping out of a waiting soundcheck keeps soundcheck in `done` (not `skipped`).
        g_hold_skip = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_hold_skip.set_gear("mic", "ok", wait_for_voice=True)
        g_hold_skip.set_gear("speaker", "ok", wait_for_voice=True)
        self.assertTrue(g_hold_skip.skip())
        self.assertEqual(g_hold_skip.current_step_id, "talk")
        self.assertIn("soundcheck", g_hold_skip.tracker.done)
        self.assertNotIn("soundcheck", g_hold_skip.skipped)

        # Pressing the talk key while holding releases soundcheck and handles the turn.
        g_hold_turn = ow.OrbTourGuide(model_ready=True, soundcheck=True)
        g_hold_turn.set_gear("mic", "ok", wait_for_voice=True)
        g_hold_turn.set_gear("speaker", "ok", wait_for_voice=True)
        r_ht = g_hold_turn.feed_turn(turn)
        self.assertTrue(r_ht["advanced"])
        self.assertEqual(g_hold_turn.current_step_id, "dictate")

        # 2. The soundcheck opens the tour only while the local voice is still on its way.
        installing = {"active": True, "percent": 45, "stage": "torch", "label": "Installing PyTorch…", "detail": ""}
        ready = {"active": False, "percent": 100, "stage": "ready", "label": "Local Kokoro voice ready"}
        with mock.patch.object(fogg, "read_voice_install_progress", return_value=installing):
            self.assertTrue(ui_tour._soundcheck_wanted(fogg, {"voice_installing": True}, False))
            self.assertTrue(ui_tour._soundcheck_wanted(fogg, {}, False))
            self.assertFalse(ui_tour._soundcheck_wanted(fogg, {"voice_installing": True}, True))
        with mock.patch.object(fogg, "read_voice_install_progress", return_value=ready):
            self.assertFalse(ui_tour._soundcheck_wanted(fogg, {}, False))

        # 3. The voice gate: a room is not a voice, a dead microphone is nothing, a voice over the room is one.
        room = [0.00009, 0.00011, 0.00008, 0.00010, 0.00012, 0.00009] * 12
        gate = ui_tour._VoiceGate(0.0006)
        self.assertFalse(any(gate.feed(x) for x in room))
        gate = ui_tour._VoiceGate(0.002)
        self.assertFalse(any(gate.feed(0.0) for _ in range(150)))
        gate = ui_tour._VoiceGate(0.002)
        heard = [gate.feed(x) for x in room[:20] + [0.02] * 8]
        self.assertFalse(any(heard[:25]))
        self.assertTrue(heard[-1])
        # A steady hum well over the bar from the start is the room too: only what rises over it counts.
        gate = ui_tour._VoiceGate(0.002)
        self.assertFalse(any(gate.feed(0.01) for _ in range(150)))

        # 4. The microphone test itself, on a stand-in recorder: "ok" soon after a voice, "fail" on a quiet room.
        class FakeSpark:
            sent = []

            def send(self, msg):
                FakeSpark.sent.append(dict(msg))
                return True

            def close(self):
                pass

        def recorder(loud):
            def make(argv, **kw):
                self.assertEqual(argv[0], "parec")
                self.assertIn("--device=@DEFAULT_SOURCE@", argv)
                r, w = os.pipe()
                quiet = array.array("h", [0, 3, -2, 1] * 160).tobytes()
                voice = array.array(
                    "h", (int(9000 * math.sin(2 * math.pi * 1800 * i / 16000)) for i in range(640))
                ).tobytes()

                def feed():
                    try:
                        for i in range(200):
                            os.write(w, voice if (loud and i >= 4) else quiet)
                            time.sleep(0.004)
                    except OSError:
                        pass
                    finally:
                        try:
                            os.close(w)
                        except OSError:
                            pass

                threading.Thread(target=feed, daemon=True).start()
                proc = mock.MagicMock()
                proc.stdout = os.fdopen(r, "rb", buffering=0)
                return proc
            return make

        for loud, want in ((True, "ok"), (False, "fail")):
            FakeSpark.sent = []
            check = ui_tour._MicCheck(fogg)
            with mock.patch.object(subprocess, "Popen", side_effect=recorder(loud)), \
                 mock.patch.object(fogg, "Spark", FakeSpark), \
                 mock.patch.object(fogg, "best_mic_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch.object(ui_tour, "MIC_TEST_S", 0.5), \
                 mock.patch.object(ui_tour, "MIC_LINGER_S", 0.05):
                check.start({})
                for _ in range(100):
                    if not check.running:
                        break
                    time.sleep(0.02)
            self.assertFalse(check.running)
            self.assertEqual(check.take_outcome(), want)
            self.assertEqual(check.take_outcome(), "")
            # The orb moves with what the microphone hears.
            self.assertTrue(FakeSpark.sent)
            self.assertTrue(all(m["state"] == "level" and "rms" in m for m in FakeSpark.sent))
        # No recorder at all is a failed test, not a crash.
        check = ui_tour._MicCheck(fogg)
        with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError("parec")), \
             mock.patch.object(fogg, "best_mic_device", return_value="@DEFAULT_SOURCE@"):
            check.start({})
            for _ in range(100):
                if not check.running:
                    break
                time.sleep(0.02)
        self.assertEqual(check.take_outcome(), "fail")

        # 5. speak_wav carries the tour's step and gear on the spark's messages, holds the line as long
        #    as asked, never re-sends a progress bar that may have moved on, and stops when told to.
        wav = os.path.join(self.tmp.name, "clip.wav")
        make_wav(wav, frames=1600)
        extra = {"tour": {"active": True, "step": "soundcheck", "soundcheck": dict(idle_meta)},
                 "progress": {"visible": True, "value": 0.45}}
        FakeSpark.sent = []
        with mock.patch.object(fogg, "Spark", FakeSpark):
            rc_clip = fogg.speak_wav({}, wav, text="Prep your gear for a soundcheck.", dry=True, kind="tour",
                                     extra_overlay=extra, end_hold_ms=120000)
        self.assertEqual(rc_clip, 0)
        clip_msgs = [m for m in FakeSpark.sent if m.get("state") == "speaking"]
        self.assertEqual(len(clip_msgs), 2)
        self.assertEqual(clip_msgs[0]["tour"]["soundcheck"], idle_meta)
        self.assertEqual(clip_msgs[0]["progress"], {"visible": True, "value": 0.45})
        self.assertEqual(clip_msgs[1]["tour"]["step"], "soundcheck")
        self.assertEqual(clip_msgs[1]["hold"], 120000)
        self.assertNotIn("progress", clip_msgs[1])
        with mock.patch.object(fogg, "Spark", FakeSpark):
            self.assertEqual(fogg.speak_wav({}, wav, text="Prep", dry=True, stop=lambda: True), 2)

        # 6. End to end: the recorded line opens the tour, each click tests its gear, the arrow moves
        #    from the microphone to the speaker, and with both confirmed while Kokoro is still
        #    installing the tour holds cleanly on "You are good." until Kokoro finishes — then goes
        #    straight into `voice_tune` without ever flashing silent `talk`.
        tour_run = os.path.join(self.tmp.name, "run-soundcheck")
        tour_state = os.path.join(self.tmp.name, "state-soundcheck")
        os.makedirs(tour_run)
        os.makedirs(tour_state)
        sent_msgs = []
        clip_calls = []
        sink = {"muted": True}
        voice_state = {"installing": True, "ready": False}
        ipc_ctl = ow.WizardIPC(tour_run)

        def fake_overlay(state, **fields):
            sent_msgs.append({"state": state, **{k: v for k, v in fields.items() if v is not None}})
            return True

        def fake_overlay_send(msg):
            sent_msgs.append(dict(msg))
            return True

        def fake_speak_wav(cfg, file, text="", **kw):
            clip_calls.append({"file": file, "text": text, **kw})
            sent_msgs.append({"state": "speaking", "text": text, "clip": True, **(kw.get("extra_overlay") or {})})
            time.sleep(0.05)
            return 0

        class FakeMicCheck:
            def __init__(self, _fogg):
                self._until = 0.0
                self._outcome = ""

            @property
            def running(self):
                return time.monotonic() < self._until

            def start(self, _cfg):
                self._until = time.monotonic() + 0.04
                self._outcome = "ok"

            def stop(self):
                self._until = 0.0

            def take_outcome(self):
                out, self._outcome = self._outcome, ""
                return out

        def _wait_sc(cond, timeout=2.5):
            dl = time.monotonic() + timeout
            while time.monotonic() < dl:
                if cond():
                    return True
                time.sleep(0.01)
            return cond()

        def driver():
            _wait_sc(ipc_ctl.is_alive)
            _wait_sc(lambda: len(clip_calls) >= 1)
            ipc_ctl.append_command("test_speaker", "", source="cli")   # output muted: fails, arrow stays on the mic
            _wait_sc(lambda: any((m.get("tour") or {}).get("soundcheck", {}).get("speaker") == "fail" for m in sent_msgs))
            sink["muted"] = False
            ipc_ctl.append_command("test_mic", "", source="cli")
            _wait_sc(lambda: any((m.get("tour") or {}).get("soundcheck", {}).get("mic") == "ok" for m in sent_msgs))
            ipc_ctl.append_command("test_speaker", "", source="cli")
            _wait_sc(lambda: any((m.get("tour") or {}).get("soundcheck") == {"mic": "ok", "speaker": "ok", "target": ""} for m in sent_msgs))
            time.sleep(0.12)  # still holding on completed soundcheck while Kokoro finishes
            voice_state["installing"] = False
            voice_state["ready"] = True
            _wait_sc(lambda: any(m.get("state") == "speaking" and (m.get("tour") or {}).get("step") == "voice_tune" for m in sent_msgs))
            ipc_ctl.append_command("close", "", source="cancel")

        drv = threading.Thread(target=driver, daemon=True)
        drv.start()
        with mock.patch.object(fogg, "RUN", tour_run), \
             mock.patch.object(fogg, "STATE_DIR", tour_state), \
             mock.patch.object(fogg, "LOG", os.path.join(tour_state, "log.jsonl")), \
             mock.patch.object(fogg, "overlay", side_effect=fake_overlay), \
             mock.patch.object(fogg, "overlay_send", side_effect=fake_overlay_send), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": True, "url": ""}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": True}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", side_effect=lambda: dict(installing if voice_state["installing"] else ready)), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(fogg, "speak_wav", side_effect=fake_speak_wav), \
             mock.patch.object(fogg, "_default_sink_state", side_effect=lambda: (0.6, sink["muted"], "wpctl")), \
             mock.patch.object(ui_tour, "_MicCheck", FakeMicCheck), \
             mock.patch.object(ui_tour, "_voice_ready_fast", side_effect=lambda *_a, **_kw: voice_state["ready"]), \
             mock.patch.object(ui_tour, "GEAR_SETTLE_S", 0.05), \
             mock.patch.object(ui_tour, "POLL_S", 0.015), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))):
            rc = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=5.0)
        drv.join(timeout=3.0)
        self.assertEqual(rc, 0)

        # The opening line is the recording, with the arrow on the microphone and the download bar under it.
        self.assertEqual(len(clip_calls), 2, clip_calls)
        opening = clip_calls[0]
        self.assertEqual(opening["file"], ui_tour.SOUNDCHECK_CLIP)
        self.assertEqual(opening["text"], "Prep your gear for a soundcheck.")
        self.assertEqual(opening["kind"], "tour")
        self.assertEqual(opening["extra_overlay"]["tour"]["step"], "soundcheck")
        self.assertEqual(opening["extra_overlay"]["tour"]["soundcheck"], idle_meta)
        self.assertTrue(opening["extra_overlay"]["progress"]["visible"])
        self.assertTrue(callable(opening["stop"]))

        gear_seen = [(m["state"], m.get("text"), m["tour"]["soundcheck"]) for m in sent_msgs
                     if isinstance(m.get("tour"), dict) and "soundcheck" in m["tour"]]
        # A muted output fails the speaker without playing anything, and says what to check.
        self.assertIn(
            ("speaking", ow.SOUNDCHECK_FAIL_PROMPTS["speaker"], {"mic": "idle", "speaker": "fail", "target": "mic"}),
            gear_seen,
        )
        # The microphone test listens, with the orb on the tour's own levels.
        mic_listen = [m for m in sent_msgs if m.get("state") == "listening"]
        self.assertEqual(len(mic_listen), 1)
        self.assertEqual(mic_listen[0]["text"], "Say something…")
        self.assertEqual(mic_listen[0]["tour"]["soundcheck"]["mic"], "testing")
        # The speaker test plays the speaker recording ("You are good."), on an output that is neither muted nor at zero.
        self.assertEqual(clip_calls[1]["file"], ui_tour.SOUNDCHECK_SPEAKER_CLIP)
        self.assertEqual(clip_calls[1]["text"], "You are good.")
        self.assertEqual(clip_calls[1]["extra_overlay"]["tour"]["soundcheck"], {"mic": "ok", "speaker": "testing", "target": "speaker"})
        # In order: the speaker fails, the microphone is confirmed and the arrow turns, then both are lit.
        order = [g for _s, _t, g in gear_seen]
        i_fail = order.index({"mic": "idle", "speaker": "fail", "target": "mic"})
        i_mic = order.index({"mic": "ok", "speaker": "fail", "target": "speaker"})
        i_both = order.index({"mic": "ok", "speaker": "ok", "target": ""})
        self.assertLess(i_fail, i_mic)
        self.assertLess(i_mic, i_both)
        # Never flashes the silent `talk` prompt while waiting for Kokoro — goes straight into `voice_tune`.
        talk_msgs = [m for m in sent_msgs if m.get("state") == "speaking" and (m.get("tour") or {}).get("step") == "talk"]
        self.assertEqual(talk_msgs, [], sent_msgs)
        after = [m for m in sent_msgs if m.get("state") == "speaking" and (m.get("tour") or {}).get("step") == "voice_tune"]
        self.assertTrue(after, sent_msgs)
        self.assertIn("Hold Right Alt and say", after[0]["text"])
        self.assertNotIn("My local voice is ready!", after[0]["text"])
        self.assertNotIn("soundcheck", after[0]["tour"])
        both_lit = next(m for m in sent_msgs
                        if (m.get("tour") or {}).get("soundcheck") == {"mic": "ok", "speaker": "ok", "target": ""})
        self.assertEqual(both_lit["text"], "You are good.")
        self.assertLess(sent_msgs.index(both_lit), sent_msgs.index(after[0]))
        with open(os.path.join(tour_state, "onboarding.json"), encoding="utf-8") as fh:
            self.assertIn("soundcheck", json.load(fh)["tutorial"]["done"])

        # 6b. If Kokoro install fails while holding on completed soundcheck, fall back cleanly to `talk`.
        err_run = os.path.join(self.tmp.name, "run-soundcheck-err")
        err_state = os.path.join(self.tmp.name, "state-soundcheck-err")
        os.makedirs(err_run)
        os.makedirs(err_state)
        err_msgs = []
        err_voice = {"installing": True}
        ipc_err = ow.WizardIPC(err_run)
        err_prog = {"active": False, "percent": 0, "stage": "error", "label": "Kokoro install failed"}

        def err_driver():
            _wait_sc(ipc_err.is_alive)
            _wait_sc(lambda: len(clip_calls) >= 3)
            ipc_err.append_command("test_mic", "", source="cli")
            _wait_sc(lambda: any((m.get("tour") or {}).get("soundcheck", {}).get("mic") == "ok" for m in err_msgs))
            ipc_err.append_command("test_speaker", "", source="cli")
            _wait_sc(lambda: any((m.get("tour") or {}).get("soundcheck") == {"mic": "ok", "speaker": "ok", "target": ""} for m in err_msgs))
            err_voice["installing"] = False
            _wait_sc(lambda: any(m.get("state") == "speaking" and (m.get("tour") or {}).get("step") == "talk" for m in err_msgs))
            ipc_err.append_command("close", "", source="cancel")

        drv_err = threading.Thread(target=err_driver, daemon=True)
        drv_err.start()
        with mock.patch.object(fogg, "RUN", err_run), \
             mock.patch.object(fogg, "STATE_DIR", err_state), \
             mock.patch.object(fogg, "LOG", os.path.join(err_state, "log.jsonl")), \
             mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: err_msgs.append({"state": st, **kw}) or True), \
             mock.patch.object(fogg, "overlay_send", side_effect=lambda m: err_msgs.append(dict(m)) or True), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": True, "url": ""}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": True}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", side_effect=lambda: dict(installing if err_voice["installing"] else err_prog)), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(fogg, "speak_wav", side_effect=fake_speak_wav), \
             mock.patch.object(fogg, "_default_sink_state", return_value=(0.6, False, "wpctl")), \
             mock.patch.object(ui_tour, "_MicCheck", FakeMicCheck), \
             mock.patch.object(ui_tour, "_voice_ready_fast", return_value=False), \
             mock.patch.object(ui_tour, "GEAR_SETTLE_S", 0.05), \
             mock.patch.object(ui_tour, "POLL_S", 0.015), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))):
            rc_err = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=5.0)
        drv_err.join(timeout=3.0)
        self.assertEqual(rc_err, 0)
        fb_talk = [m for m in err_msgs if m.get("state") == "speaking" and (m.get("tour") or {}).get("step") == "talk"]
        self.assertTrue(fb_talk, err_msgs)

        # 7. The recordings ship with Fogg: short 16-bit mono WAVs that speak_wav can play.
        for clip_path, min_s, max_s in (
            (ui_tour.SOUNDCHECK_CLIP, 0.8, 3.0),
            (ui_tour.SOUNDCHECK_SPEAKER_CLIP, 0.3, 3.0),
        ):
            self.assertTrue(os.path.isfile(clip_path))
            self.assertTrue(clip_path.startswith(os.path.join(HERE, "assets") + os.sep))
            with wave.open(clip_path, "rb") as w:
                self.assertEqual((w.getsampwidth(), w.getnchannels()), (2, 1))
                self.assertTrue(min_s < w.getnframes() / w.getframerate() < max_s)
        with open(os.path.join(HERE, "pkgbuild", "PKGBUILD"), encoding="utf-8") as fh:
            self.assertIn("for dir in fogg_core ui overlay voice pipewire assets; do", fh.read())

        # 8. QML contracts: the overlay draws the soundcheck row from the tour's "soundcheck" and sends
        #    a click back as `fogg tutorial cmd test_mic|test_speaker`.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()
        self.assertIn("applyGear(t.soundcheck)", ov_qml)
        self.assertIn("id: gearRow", ov_qml)
        self.assertIn('onTest: what => root.tourCommand("test_" + what)', ov_qml)
        self.assertIn('Quickshell.execDetached([bin, "tutorial", "cmd", cmd])', ov_qml)
        self.assertIn("gearRow.visible ? gearRow.width : 0", ov_qml)
        with open(os.path.join(HERE, "overlay", "Soundcheck.qml"), encoding="utf-8") as fh:
            sc_qml = fh.read()
        self.assertIn('text: "click 2 test"', sc_qml)
        self.assertIn("signal test(string what)", sc_qml)
        self.assertIn('shown: check.target === "mic"', sc_qml)
        self.assertIn('shown: check.target === "speaker"', sc_qml)
        self.assertIn('onClicked: check.test("mic")', sc_qml)
        self.assertIn('onClicked: check.test("speaker")', sc_qml)
        # The row is laid across the orb's own four colours.
        for prop in ("property color c1", "property color c2", "property color c3", "property color c4"):
            self.assertIn(prop, sc_qml)
        self.assertNotIn("import Quickshell", sc_qml)

    def test_orb_tour_copy_and_dynamic_farewell_examples(self):
        from ui import onboarding_wizard as ow

        # 1. Soundcheck punctuation, filler cleanup, mute wording, and wake-word suffix.
        self.assertEqual(ow.SOUNDCHECK_PROMPT, "Prep your gear for a soundcheck.")
        self.assertEqual(ow.SOUNDCHECK_SPEAKER_PROMPT, "You are good.")

        all_steps = (*ow.ORB_TOUR_STEPS_FULL, *ow.ORB_TOUR_STEPS_VOICE_FIRST, *ow.ORB_TOUR_STEPS_NO_MODEL)
        self.assertNotIn("control", {st.id for st in all_steps})
        for st in all_steps:
            self.assertFalse(st.prompt.startswith(("Nice!", "Great.", "Got it!")), f"unexpected filler in {st.id}: {st.prompt}")
            if st.id == "voice_tune":
                self.assertEqual(
                    ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True, voice_ready=True).current_prompt(),
                    'Hi, I\'m Fogg. Hold Right Alt and say "speak slower", "longer pauses", or "sounds good" to continue. You can also ask "What\'s on the screen" and anything else you think of.',
                )
            if st.id == "mute":
                self.assertTrue(st.prompt.startswith("You got it!"), st.prompt)
            if st.id == "customize":
                self.assertIn('"enable talkback"', st.prompt)
                self.assertIn('"enable talkback"', st.muted_prompt)
                self.assertNotIn("wake word", st.prompt.lower())
                self.assertNotIn("wake word", st.muted_prompt.lower())
                self.assertNotIn("activate by voice", st.prompt.lower())
                self.assertNotIn("activate by voice", st.muted_prompt.lower())

        def _guide_at_customize():
            g = ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True, voice_ready=True)
            while g.current_step_id != "customize":
                g.skip()
            return g

        # 2. Choosing talkback on step 4 uses the concise farewell reminder.
        g_tb = _guide_at_customize()
        res_tb = g_tb.feed_turn(ow.normalize_entry({
            "heard": "enable talkback",
            "via": "key",
            "did": [{"route": "talkback", "args": {"state": "on"}}],
        }))
        self.assertTrue(res_tb["finished"])
        self.assertEqual(
            g_tb.farewell_text(completed=True),
            "You're all set! Remember - hold Right Alt to talk, Left Alt to dictate, and click the Fogg icon for settings.",
        )

        # 3. Choosing wake word on step 4 still adds a hands-free wake-word example if user asks for it.
        g_wk = _guide_at_customize()
        res_wk = g_wk.feed_turn(ow.normalize_entry({
            "heard": "turn on the wake word",
            "via": "key",
            "did": [{"route": "wake_word", "args": {"state": "on"}}],
        }))
        self.assertTrue(res_wk["finished"])
        fw_wk = g_wk.farewell_text(completed=True)
        self.assertTrue(fw_wk.startswith("You're all set!"))
        self.assertIn("Fogg, what time is it?", fw_wk)
        self.assertIn("Right Alt", fw_wk)
        self.assertIn("click the Fogg icon for settings.", fw_wk)

        # 4. Turning both on in one turn explains both in the farewell.
        g_both = _guide_at_customize()
        res_both = g_both.feed_turn(ow.normalize_entry({
            "heard": "enable talkback and turn on the wake word",
            "via": "key",
            "did": [
                {"route": "talkback", "args": {"state": "on"}},
                {"route": "wake_word", "args": {"state": "on"}},
            ],
        }))
        self.assertTrue(res_both["finished"])
        fw_both = g_both.farewell_text(completed=True)
        self.assertIn("Fogg, what time is it?", fw_both)
        self.assertIn("And in Tokyo?", fw_both)
        self.assertIn("click the Fogg icon for settings.", fw_both)

        # 5. Disabling or skipping keeps the same concise farewell reminder.
        g_off = _guide_at_customize()
        g_off.feed_turn(ow.normalize_entry({
            "heard": "disable talkback",
            "via": "key",
            "did": [{"route": "talkback", "args": {"state": "off"}}],
        }))
        self.assertEqual(
            g_off.farewell_text(completed=True),
            "You're all set! Remember - hold Right Alt to talk, Left Alt to dictate, and click the Fogg icon for settings.",
        )

        # 6. Spoken farewell acts like a usual Fogg message: VoiceStream uses end_hold_ms=1500
        #    and does not send a second long-held overlay("done") once speech succeeds.
        from ui import orb_tour as ui_tour
        vs_calls = []
        ov_calls = []

        class _FakeVS:
            def __init__(self, cfg, **kw):
                vs_calls.append(kw)
                self.err = kw.get("extra_overlay", {}).get("_test_err")
            def push(self, *_a):
                pass
            def finish(self, *_a):
                pass
            def wait(self):
                return {"spoken": True}
            def abort(self):
                pass

        spk = ui_tour._OrbSpeaker(fogg)
        with mock.patch.object(ui_tour, "_is_fogg_busy", return_value=False), \
             mock.patch.object(ui_tour, "_voice_ready_fast", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=True), \
             mock.patch.object(fogg, "VoiceStream", _FakeVS), \
             mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: ov_calls.append((st, kw)) or True):
            self.assertTrue(spk.show_or_speak(
                {},
                "You're all set!",
                header="",
                tour_meta={"active": False},
                progress={"visible": False},
                speak=True,
                hold_ms=9000,
                final_done=True,
            ))
            spk._thread.join(timeout=2.0)
        self.assertEqual(len(vs_calls), 1)
        self.assertEqual(vs_calls[0]["end_hold_ms"], 1500)
        self.assertEqual(ov_calls, [])

        # 7. Clicking the orb bead opens Fogg settings.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()
        self.assertIn("function openSettings()", ov_qml)
        self.assertIn('Quickshell.execDetached([bin, "settings"])', ov_qml)
        self.assertIn("id: orbSettingsHit", ov_qml)
        self.assertIn("shape: RegionShape.Ellipse", ov_qml)
        self.assertIn("root.openSettings()", ov_qml)

    def test_voice_pause_route_and_voice_first_onboarding(self):
        import tomllib
        from ui import onboarding_wizard as ow
        from ui import orb_tour as ui_tour

        # 1. Voice pause parser & voice_run live pause/speed updates + config sync route refresh.
        self.assertEqual(fogg._parse_voice_pause("longer", 70), (110, True))
        self.assertEqual(fogg._parse_voice_pause("shorter", 70), (35, True))
        self.assertEqual(fogg._parse_voice_pause("natural", 70), (150, True))
        self.assertEqual(fogg._parse_voice_pause("snappy", 70), (35, True))
        self.assertEqual(fogg._parse_voice_pause("default", 180), (70, True))
        self.assertEqual(fogg._parse_voice_pause("none", 70), (0, True))
        self.assertEqual(fogg._parse_voice_pause("untrimmed", 70), (70, False))
        self.assertEqual(fogg._parse_voice_pause("120ms", 70), (120, True))
        self.assertEqual(fogg._parse_voice_pause("0.15s", 70), (150, True))
        with self.assertRaises(fogg.Problem):
            fogg._parse_voice_pause("banana", 70)

        cfg_dir = os.path.join(self.tmp.name, "cfg-voice-pause")
        os.makedirs(cfg_dir)
        cfg_path = os.path.join(cfg_dir, "config.toml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(
                '[voice]\nenabled = true\nspeed = 1.1\ntrim_silence = true\nmax_pause_ms = 70\n\n'
                '[[route]]\nname = "voice"\n'
                'description = "Check or configure Fogg\'s own spoken voice: speed or speaker."\n'
                'action = "voice"\n'
                '[route.args.speed]\ndescription = "faster or slower"\noptional = true\n'
                '[route.args.speaker]\ndescription = "voice name"\noptional = true\n'
            )
        with mock.patch.object(fogg, "CONFIG_DIR", cfg_dir), \
             mock.patch.object(fogg, "STATE_DIR", cfg_dir):
            # sync_config_defaults refreshes older `voice` route blocks missing `pause`.
            changes = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), cfg_path)
            self.assertIn("~route.voice", changes)
            with open(cfg_path, "rb") as fh:
                synced = tomllib.load(fh)
            v_route = next(r for r in synced["route"] if r.get("name") == "voice")
            self.assertIn("pause", v_route["args"])

            # voice_run updates both speed & max_pause_ms in-place and on disk so headers reflect immediately.
            live_cfg = {"voice": {"enabled": True, "speed": 1.1, "trim_silence": True, "max_pause_ms": 70, "speaker": "af_bella"}}
            res = fogg.voice_run(live_cfg, speed="slower", pause="longer")
            self.assertIn("0.95x", res["answer"])
            self.assertIn("110ms pauses", res["answer"])
            self.assertAlmostEqual(live_cfg["voice"]["speed"], 0.95, places=2)
            self.assertEqual(live_cfg["voice"]["max_pause_ms"], 110)
            hdrs = fogg.voice_headers(live_cfg)
            self.assertEqual(hdrs["X-Voice-Speed"], "0.95")
            self.assertEqual(hdrs["X-Voice-Max-Pause-Ms"], "110")

            res_untrim = fogg.voice_run(live_cfg, pause="untrimmed")
            self.assertFalse(live_cfg["voice"]["trim_silence"])
            self.assertIn("natural pauses", res_untrim["answer"])
            self.assertEqual(fogg.voice_headers(live_cfg)["X-Voice-Trim-Silence"], "0")

            res_status = fogg.voice_run(live_cfg, state="status")
            self.assertIn("natural untrimmed pauses", res_status["answer"])

        # 2. OrbTourGuide starts directly on `voice_tune` when Kokoro is ready, lets the user
        #    tweak pace & pause repeatedly without auto-advancing or consuming `customize`, and
        #    advances cleanly when the user confirms ("sounds good" / skip).
        g_vf = ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True, voice_ready=True)
        self.assertEqual(g_vf.current_step_id, "voice_tune")
        self.assertEqual(g_vf.current_header(), "Setup 1/4 · Tune Fogg's voice")
        self.assertIn("longer pauses", g_vf.current_prompt())
        self.assertIn("sounds good", g_vf.current_prompt())

        t1 = g_vf.feed_turn(ow.normalize_entry({
            "heard": "speak slower and longer pauses", "via": "key",
            "did": [{"route": "voice", "args": {"speed": "slower", "pause": "longer"}}],
        }))
        self.assertFalse(t1["advanced"])
        self.assertTrue(t1["tuned"])
        self.assertTrue(t1["speak_prompt"])
        self.assertEqual(g_vf.current_step_id, "voice_tune")
        self.assertIn("How does this pace and pause feel?", g_vf.current_prompt())
        self.assertNotIn("customize", g_vf.tracker.done)

        # Second tweak stays on voice_tune too.
        t2 = g_vf.feed_turn(ow.normalize_entry({
            "heard": "make pauses 120ms", "via": "key",
            "did": [{"route": "voice", "args": {"pause": "120ms"}}],
        }))
        self.assertFalse(t2["advanced"])
        self.assertTrue(t2["tuned"])
        self.assertEqual(g_vf.current_step_id, "voice_tune")

        # Confirming via fast-path ("sounds good" -> skip) marks voice_tune done and moves to dictate.
        self.assertEqual(ow.match_wizard_command("sounds good", tour_active=True), ("skip", ""))
        self.assertEqual(ow.match_wizard_command("perfect", tour_active=True), ("skip", ""))
        self.assertIsNone(ow.match_wizard_command("sounds good", tour_active=False))
        self.assertTrue(g_vf.skip())
        self.assertIn("voice_tune", g_vf.tracker.done)
        self.assertNotIn("voice_tune", g_vf.skipped)
        self.assertEqual(g_vf.current_step_id, "dictate")

        # Long confirmation phrase routed as answer also advances cleanly from voice_tune.
        g_vf2 = ow.OrbTourGuide(model_ready=True, voice_ready=True)
        t_conf = g_vf2.feed_turn(ow.normalize_entry({
            "heard": "that sounds good let's move on now", "via": "key",
            "did": [{"route": "answer", "args": {"text": "Great!"}}],
        }))
        self.assertTrue(t_conf["advanced"])
        self.assertEqual(g_vf2.current_step_id, "dictate")

        # 3. Mid-tour upgrade: captions-only starts on `talk`, upgrades to `voice_tune` when Kokoro
        #    finishes before Step 1 completes, and does NOT yank back once past Step 1.
        g_up = ow.OrbTourGuide(model_ready=True, voice_ready=False)
        self.assertEqual(g_up.current_step_id, "talk")
        self.assertTrue(g_up.enable_voice_tuning())
        self.assertEqual(g_up.current_step_id, "voice_tune")

        g_past = ow.OrbTourGuide(model_ready=True, voice_ready=False)
        g_past.skip()
        self.assertEqual(g_past.current_step_id, "dictate")
        self.assertFalse(g_past.enable_voice_tuning())
        self.assertEqual(g_past.current_step_id, "dictate")

        # 4. End-to-end run_orb_tour starts directly on `voice_tune` when Kokoro is ready.
        vf_run = os.path.join(self.tmp.name, "run-tour-vf")
        vf_state = os.path.join(self.tmp.name, "state-tour-vf")
        os.makedirs(vf_run)
        os.makedirs(vf_state)
        vf_log = os.path.join(vf_state, "log.jsonl")
        vf_msgs = []
        ipc_vf = ow.WizardIPC(vf_run)

        def vf_driver():
            for _ in range(40):
                if ipc_vf.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.15)
            ipc_vf.append_command("skip", "", source="voice")
            time.sleep(0.18)
            ipc_vf.append_command("close", "", source="cancel")

        drv_vf = threading.Thread(target=vf_driver, daemon=True)
        drv_vf.start()
        with mock.patch.object(fogg, "RUN", vf_run), \
             mock.patch.object(fogg, "STATE_DIR", vf_state), \
             mock.patch.object(fogg, "LOG", vf_log), \
             mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: vf_msgs.append({"state": st, **kw}) or True), \
             mock.patch.object(fogg, "overlay_send", side_effect=lambda m: vf_msgs.append(dict(m)) or True), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": True, "url": ""}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": False}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", return_value={"active": False, "percent": 100, "stage": "ready"}), \
             mock.patch.object(ui_tour, "_voice_ready_fast", return_value=True), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))):
            rc_vf = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=5.0)
        drv_vf.join(timeout=2.0)
        self.assertEqual(rc_vf, 0)
        vf_spk = [m for m in vf_msgs if m.get("state") == "speaking"]
        self.assertGreaterEqual(len(vf_spk), 2)
        self.assertEqual(vf_spk[0].get("tour", {}).get("step"), "voice_tune")
        self.assertIn("longer pauses", vf_spk[0].get("text", ""))
        self.assertEqual(vf_spk[0].get("progress"), {"visible": False})
        self.assertEqual(vf_spk[1].get("tour", {}).get("step"), "dictate")

    def test_orb_tour_step1_voice_tune_advances_and_handles_busy_race(self):
        from ui import onboarding_wizard as ow
        from ui import orb_tour as ui_tour

        # 1. Voice-tune fast-path matches direct tweaks & Whisper's "Speaks lower." split, never unrelated phrases.
        self.assertEqual(ow.match_tour_voice_tune("Speaks lower."), {"speed": "slower"})
        self.assertEqual(ow.match_tour_voice_tune("Fogg, speak slower please"), {"speed": "slower"})
        self.assertEqual(
            ow.match_tour_voice_tune("speak slower and longer pauses"),
            {"speed": "slower", "pause": "longer"},
        )
        self.assertEqual(ow.match_tour_voice_tune("faster"), {"speed": "faster"})
        self.assertEqual(ow.match_tour_voice_tune("shorter pauses"), {"pause": "shorter"})
        self.assertIsNone(ow.match_tour_voice_tune("turn volume down"))
        self.assertIsNone(ow.match_tour_voice_tune("what time is it"))
        self.assertIsNone(ow.match_tour_voice_tune("slower and open firefox"))

        # 2. Natural confirmations advance on voice_tune without hijacking other steps.
        for phrase in ("feels good", "good", "better", "much better", "yes", "okay", "I like it", "next question", "proceed"):
            self.assertEqual(
                ow.match_wizard_command(phrase, tour_active=True, tour_step="voice_tune"),
                ("skip", ""),
                phrase,
            )
        self.assertIsNone(ow.match_wizard_command("yes", tour_active=True, tour_step="control"))
        self.assertIsNone(ow.match_wizard_command("good", tour_active=True, tour_step="dictate"))
        self.assertEqual(ow.match_wizard_command("next question", tour_active=True, tour_step="control"), ("skip", ""))
        self.assertEqual(ow.match_wizard_command("where were we", tour_active=True, tour_step="control"), ("repeat", ""))
        self.assertEqual(ow.match_wizard_command("back to setup", tour_active=True, tour_step="dictate"), ("repeat", ""))

        # Dictation, mute toggles, and voice mute on Step 1 never advance or mark future steps done.
        g_pos = ow.OrbTourGuide(model_ready=True, voice_ready=True)
        for off_raw in (
            {"mode": "dictate", "via": "dictate", "words": 5, "output": "type"},
            {"heard": "mute Fogg", "via": "key", "did": [{"route": "voice", "args": {"state": "off"}}]},
        ):
            r_off = g_pos.feed_turn(ow.normalize_entry(off_raw))
            self.assertFalse(r_off["advanced"])
            self.assertEqual(g_pos.current_step_id, "voice_tune")
        self.assertFalse(g_pos.feed_mute_toggle(False)["advanced"])
        self.assertEqual(g_pos.tracker.done, {})

        # Successfully executing a real command via the talk key on Step 1 (e.g. raising volume)
        # counts as a pass and advances cleanly to Step 2 without silently completing future steps.
        g_cmd = ow.OrbTourGuide(model_ready=True, voice_ready=True)
        r_vol = g_cmd.feed_turn(ow.normalize_entry({
            "heard": "Can you speak a little louder?",
            "via": "key",
            "did": [
                {"route": "volume", "args": {"change": "up"}},
                {"route": "answer", "args": {"text": "Turned the volume up."}},
            ],
        }))
        self.assertTrue(r_vol["advanced"])
        self.assertTrue(r_vol["matched_current"])
        self.assertEqual(g_cmd.current_step_id, "dictate")
        self.assertIn("voice_tune", g_cmd.tracker.done)
        self.assertNotIn("dictate", g_cmd.tracker.done)
        self.assertNotIn("customize", g_cmd.tracker.done)

        # Longer confirmation advances via feed_turn, while negations & questions do NOT advance.
        r_q = g_pos.feed_turn(ow.normalize_entry({
            "heard": "How do we progress to the next step?", "via": "key",
            "did": [{"route": "answer", "args": {"text": "Say sounds good."}}],
        }))
        self.assertFalse(r_q["advanced"])
        self.assertEqual(g_pos.current_step_id, "voice_tune")

        r_neg = g_pos.feed_turn(ow.normalize_entry({
            "heard": "No, it's not good, still too fast", "via": "key",
            "did": [{"route": "answer", "args": {"text": "Got it."}}],
        }))
        self.assertFalse(r_neg["advanced"])
        self.assertEqual(g_pos.current_step_id, "voice_tune")

        r_ok = g_pos.feed_turn(ow.normalize_entry({
            "heard": "Yeah that feels much better now", "via": "key",
            "did": [{"route": "answer", "args": {"text": "Awesome!"}}],
        }))
        self.assertTrue(r_ok["advanced"])
        self.assertEqual(g_pos.current_step_id, "dictate")

        # 3. Live tour context in question(), STT hint in build_stt_hint(), and fast-path routing in handle().
        tour_run = os.path.join(self.tmp.name, "run-tour-ctx")
        cfg_dir = os.path.join(self.tmp.name, "cfg-tour-ctx")
        os.makedirs(tour_run)
        os.makedirs(cfg_dir)
        ipc = ow.WizardIPC(tour_run)
        g_live = ow.OrbTourGuide(model_ready=True, voice_ready=True)
        ipc.write_state(g_live.state_snapshot())

        cfg = {
            "wake": {"words": ["fogg", "fog"]},
            "voice": {"enabled": True, "speed": 1.1, "trim_silence": True, "max_pause_ms": 70, "speaker": "af_bella"},
            "overlay": {"show_heard": True},
            "sounds": {"enabled": False},
            "vocabulary": {"enabled": True, "include_apps": False, "words": ["Fogg"], "replacements": {}},
        }
        with mock.patch.object(fogg, "RUN", tour_run), \
             mock.patch.object(fogg, "CONFIG_DIR", cfg_dir), \
             mock.patch.object(fogg, "STATE_DIR", cfg_dir), \
             mock.patch.object(fogg, "LOG", os.path.join(cfg_dir, "log.jsonl")):
            q_txt = fogg.question("Speaks lower.", {"class": "foot", "title": "fogg"})
            self.assertIn("Active orb setup tour (step 1/4, id=voice_tune)", q_txt)
            self.assertIn("Onboarding steps (Right Alt to talk, Left Alt to dictate):", q_txt)
            self.assertIn("[current] 1. Tune Fogg's voice", q_txt)
            self.assertIn("Mission #1 during setup:", q_txt)
            self.assertIn("off-topic", q_txt)
            self.assertIn("speaks lower", q_txt.lower())
            self.assertIn("`voice`", q_txt)

            stt_hint = fogg.build_stt_hint(cfg, "Fogg.", max_chars=220)
            self.assertIn("speak slower", stt_hint)
            self.assertIn("longer pauses", stt_hint)
            self.assertIn("sounds good", stt_hint)

            # "Speaks lower." during voice_tune routes directly to `voice` (never `volume` / LLM).
            routes = {
                "voice": {
                    "name": "voice",
                    "action": "voice",
                    "args": {"state": {"optional": True}, "speed": {"optional": True}, "pause": {"optional": True}, "speaker": {"optional": True}},
                },
                "volume": {"name": "volume", "run": ["true"], "args": {"change": {"map": {"down": "lower"}}}},
                "setup_wizard": {
                    "name": "setup_wizard",
                    "action": "setup_wizard",
                    "silent": True,
                    "args": {"command": {"map": {"skip": "skip", "close": "close"}}, "target": {"optional": True}},
                },
            }
            ov_calls = []
            with mock.patch.object(fogg, "routes_of", return_value=routes), \
                 mock.patch.object(fogg, "focused_window", return_value={"class": "foot"}), \
                 mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: ov_calls.append(st) or True), \
                 mock.patch.object(fogg, "voice_enabled", return_value=False), \
                 mock.patch.object(fogg, "decide", side_effect=AssertionError("decide should not run on voice_tune fast-path")):
                ev_tune = fogg.handle(cfg, "Speaks lower.")
            self.assertTrue(ev_tune.get("fast"))
            self.assertEqual(ev_tune["did"][0]["route"], "voice")
            self.assertEqual(ev_tune["did"][0]["args"], {"speed": "slower"})
            self.assertAlmostEqual(cfg["voice"]["speed"], 0.95, places=2)

            # Confirming with "Feels good." fast-paths to setup_wizard(skip) and does NOT flash overlay("idle").
            ov_calls.clear()
            ctail = ipc.command_tail(start_at_end=False)
            with mock.patch.object(fogg, "routes_of", return_value=routes), \
                 mock.patch.object(fogg, "focused_window", return_value={"class": "foot"}), \
                 mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: ov_calls.append(st) or True), \
                 mock.patch.object(fogg, "decide", side_effect=AssertionError("decide should not run on voice_tune confirm")):
                ev_skip = fogg.handle(cfg, "Feels good.")
            self.assertTrue(ev_skip.get("fast"))
            self.assertEqual(ev_skip["did"][0]["route"], "setup_wizard")
            self.assertEqual(ev_skip["did"][0]["args"], {"command": "skip"})
            self.assertNotIn("idle", ov_calls)
            self.assertEqual(ctail.poll()[-1]["command"], "skip")

            # After advancing to Step 2 (control), voice_tune STT hint terms drop off.
            g_live.skip()
            ipc.write_state(g_live.state_snapshot())
            self.assertNotIn("speak slower", fogg.build_stt_hint(cfg, "Fogg.", max_chars=220))

        # 4. _is_fogg_busy respects active answer reply window (reply_listen / reply_handoff.json).
        busy_run = os.path.join(self.tmp.name, "run-busy-reply")
        os.makedirs(busy_run)
        with mock.patch.object(fogg, "RUN", busy_run), \
             mock.patch.object(fogg, "speaking_now", return_value=False):
            self.assertFalse(ui_tour._is_fogg_busy(fogg))
            fogg.write("reply_listen", "rep-1")
            self.assertTrue(ui_tour._is_fogg_busy(fogg))
            fogg.remove("reply_listen")
            fogg.write("reply_handoff.json", "{}")
            self.assertTrue(ui_tour._is_fogg_busy(fogg))
            fogg.remove("reply_handoff.json")
            self.assertFalse(ui_tour._is_fogg_busy(fogg))

        # 5. End-to-end busy-race regression: voice "skip" arrives while `stage` is still set;
        #    run_orb_tour defers and presents Step 2 cleanly once `stage` clears (never drops Step 2).
        race_run = os.path.join(self.tmp.name, "run-tour-busy-race")
        race_state = os.path.join(self.tmp.name, "state-tour-busy-race")
        os.makedirs(race_run)
        os.makedirs(race_state)
        race_log = os.path.join(race_state, "log.jsonl")
        race_msgs = []
        ipc_race = ow.WizardIPC(race_run)

        def race_driver():
            for _ in range(40):
                if ipc_race.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.15)
            # Simulate Fogg voice turn still holding `stage` when setup_wizard.cmd is written.
            with open(os.path.join(race_run, "stage"), "w", encoding="utf-8") as fh:
                fh.write("deciding 999")
            ipc_race.append_command("skip", "", source="voice")
            time.sleep(0.18)
            try:
                os.unlink(os.path.join(race_run, "stage"))
            except OSError:
                pass
            time.sleep(0.35)
            ipc_race.append_command("close", "", source="cancel")

        drv_race = threading.Thread(target=race_driver, daemon=True)
        drv_race.start()
        with mock.patch.object(fogg, "RUN", race_run), \
             mock.patch.object(fogg, "STATE_DIR", race_state), \
             mock.patch.object(fogg, "LOG", race_log), \
             mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: race_msgs.append({"state": st, **kw}) or True), \
             mock.patch.object(fogg, "overlay_send", side_effect=lambda m: race_msgs.append(dict(m)) or True), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": True, "url": ""}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": False}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", return_value={"active": False, "percent": 100, "stage": "ready"}), \
             mock.patch.object(ui_tour, "_voice_ready_fast", return_value=True), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(ui_tour, "POLL_S", 0.015), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))):
            rc_race = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=5.0)
        drv_race.join(timeout=2.0)
        self.assertEqual(rc_race, 0)
        race_spk = [m for m in race_msgs if m.get("state") == "speaking"]
        self.assertGreaterEqual(len(race_spk), 2, f"expected Step 2 after stage cleared, got {race_spk}")
        self.assertEqual(race_spk[0].get("tour", {}).get("step"), "voice_tune")
        self.assertEqual(race_spk[1].get("tour", {}).get("step"), "dictate")

        # 6. Regression: Step 1 (`voice_tune`) advances to Step 2 (`dictate`), then an intervening turn (e.g.
        #    "What's on my screen?") finishes before Step 2's 1.4s delay elapses. Step 2 MUST
        #    still be spoken (`speak=True`), never downgraded to silent `speak=False`.
        s3_run = os.path.join(self.tmp.name, "run-tour-step3-speak")
        s3_state = os.path.join(self.tmp.name, "state-tour-step3-speak")
        os.makedirs(s3_run)
        os.makedirs(s3_state)
        s3_log = os.path.join(s3_state, "log.jsonl")
        open(s3_log, "w", encoding="utf-8").close()
        ipc_s3 = ow.WizardIPC(s3_run)
        speak_calls = []

        orig_show_or_speak = ui_tour._OrbSpeaker.show_or_speak

        def spy_show_or_speak(self_spk, cfg_arg, text, **kwargs):
            speak_calls.append({
                "step": (kwargs.get("tour_meta") or {}).get("step"),
                "speak": bool(kwargs.get("speak")),
                "text": text,
            })
            return orig_show_or_speak(self_spk, cfg_arg, text, **kwargs)

        def s3_driver():
            for _ in range(40):
                if ipc_s3.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.15)
            # Turn A: confirmation advances Step 1 (`voice_tune`) -> Step 2 (`dictate`) and schedules speak=True after 1.4s.
            with open(s3_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "heard": "Yeah that sounds good",
                    "via": "key",
                    "spoken": True,
                    "did": [{"route": "answer", "args": {"text": "Great!"}}],
                }) + "\n")
            time.sleep(0.30)
            # Turn B arrives before Step 2 was presented (within the 1.4s delay) — does NOT match `dictate`.
            with open(s3_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "heard": "What's on my screen?",
                    "via": "key",
                    "latched": True,
                    "spoken": True,
                    "did": [{"route": "vision", "args": {"scope": "window"}, "answer": "T3 Code."}],
                }) + "\n")
            # Wait for Step 2 (`dictate`) to be presented after Turn B's 1.4s read delay.
            deadline = time.monotonic() + 3.5
            while time.monotonic() < deadline:
                if any(c["step"] == "dictate" for c in speak_calls):
                    break
                time.sleep(0.05)
            ipc_s3.append_command("close", "", source="cancel")

        drv_s3 = threading.Thread(target=s3_driver, daemon=True)
        drv_s3.start()
        with mock.patch.object(fogg, "RUN", s3_run), \
             mock.patch.object(fogg, "STATE_DIR", s3_state), \
             mock.patch.object(fogg, "LOG", s3_log), \
             mock.patch.object(fogg, "overlay", return_value=True), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "load_config", return_value={"voice": {"enabled": True, "url": ""}, "overlay": {}}), \
             mock.patch.object(fogg, "voice_enabled", return_value=True), \
             mock.patch.object(fogg, "voice_is_streaming", return_value=False), \
             mock.patch.object(fogg, "status_snapshot", return_value={"setup_needed": False, "voice_installing": False}), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "read_voice_install_progress", return_value={"active": False, "percent": 100, "stage": "ready"}), \
             mock.patch.object(ui_tour, "_voice_ready_fast", return_value=True), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(ui_tour, "POLL_S", 0.015), \
             mock.patch.object(ui_tour, "_detect_tour_keys", return_value=(("Right Alt",), ("Left Alt",))), \
             mock.patch.object(ui_tour._OrbSpeaker, "show_or_speak", autospec=True, side_effect=spy_show_or_speak):
            rc_s3 = ui_tour.run_orb_tour(fogg_mod=fogg, max_idle_s=6.0)
        drv_s3.join(timeout=2.0)
        self.assertEqual(rc_s3, 0)
        dict_calls = [c for c in speak_calls if c["step"] == "dictate"]
        self.assertTrue(dict_calls, f"expected Step 3 (dictate) to be presented, got {speak_calls}")
        self.assertTrue(dict_calls[0]["speak"], f"Step 3 must be spoken (speak=True), got {dict_calls}")

    def test_broken_hyprland_bindings_detection_repair_and_installer_resilience(self):
        from ui import onboarding as ui_onb

        # 1. Generated Lua snippet auto-resolves fogg via PATH / /usr/bin/fogg / ~/.local/bin/fogg.
        lua_snip = ui_onb.hyprland_lua_binding_snippet()
        self.assertIn('o.cmd_present("fogg")', lua_snip)
        self.assertIn("/usr/bin/fogg", lua_snip)
        self.assertIn("/.local/bin/fogg", lua_snip)

        # 2. Detect missing hardcoded binary in bindings.lua while ignoring comments.
        missing_bin = os.path.join(self.tmp.name, "no-such-dir", "fogg")
        real_bin = os.path.join(self.tmp.name, "real-fogg")
        with open(real_bin, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(real_bin, 0o755)

        lua_path = os.path.join(self.tmp.name, "user-bindings.lua")
        with open(lua_path, "w", encoding="utf-8") as fh:
            fh.write(
                '-- local fogg = "/nonexistent/commented/fogg"\n'
                f'  local fogg = "{missing_bin}"\n'
                '  o.bind_hold("ALT + Alt_R", "Fogg: Right Alt talk key", fogg .. " down", "released", fogg .. " up")\n'
            )
        broken = fogg.diagnose_hyprland_fogg_bindings(lua_path=lua_path)
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0]["line"], 2)
        self.assertEqual(broken[0]["target"], missing_bin)
        self.assertEqual(broken[0]["var"], "fogg")
        self.assertFalse(broken[0]["in_fenced_block"])

        # 3. Repair replaces the broken user line with the resilient Lua expression (preserving indent)
        #    and leaves surrounding lines intact; after repair, diagnose reports healthy when fogg is on PATH.
        rep = ui_onb.repair_broken_hyprland_binding(broken, reload_hypr=False)
        self.assertTrue(rep["repaired"])
        with open(lua_path, encoding="utf-8") as fh:
            repaired_lua = fh.read()
        self.assertIn('  local fogg = (o.cmd_present and o.cmd_present("fogg"))', repaired_lua)
        self.assertIn('-- local fogg = "/nonexistent/commented/fogg"', repaired_lua)
        self.assertIn('fogg .. " down"', repaired_lua)
        with mock.patch("shutil.which", side_effect=lambda c: real_bin if c == "fogg" else None):
            self.assertEqual(fogg.diagnose_hyprland_fogg_bindings(lua_path=lua_path), [])

        # 4. Detect & repair broken bindings.conf entries too.
        conf_path = os.path.join(self.tmp.name, "user-bindings.conf")
        with open(conf_path, "w", encoding="utf-8") as fh:
            fh.write(
                "# bindi = ALT, Alt_R, exec, /ignored/fogg down\n"
                f"bindi  = ALT, Alt_R, exec, {missing_bin} down\n"
                f"bindri = ALT, Alt_R, exec, {missing_bin} up\n"
            )
        broken_conf = fogg.diagnose_hyprland_fogg_bindings(conf_path=conf_path)
        self.assertEqual(len(broken_conf), 1)
        self.assertEqual(broken_conf[0]["target"], missing_bin)
        self.assertEqual(broken_conf[0]["dialect"], "conf")

        # 5. status_snapshot flags setup_needed=True when talk key points to a missing binary
        #    (so `fogg setup` / orb tour won't tell users to press a dead Right Alt key).
        with open(lua_path, "w", encoding="utf-8") as fh:
            fh.write(
                f'local fogg = "{missing_bin}"\n'
                'o.bind_hold("ALT + Alt_R", "Fogg: Right Alt talk key", fogg .. " down", "rel", fogg .. " up")\n'
            )
        with mock.patch.object(fogg, "HYPR_BINDINGS_LUA", lua_path), \
             mock.patch.object(fogg, "_svc_active", return_value=True), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=["Left Alt"]):
            snap = fogg.status_snapshot({})
        self.assertTrue(snap["setup_needed"])
        self.assertEqual(len(snap["broken_key_bindings"]), 1)
        self.assertTrue(any(missing_bin in m for m in snap["setup_missing"]))

        # 6. `fogg check` fails with actionable fix when Hyprland talk key points to a missing binary.
        fake_model = os.path.join(self.tmp.name, "ggml-base.en.bin")
        open(fake_model, "wb").close()
        chk_cfg = {
            "_path": os.path.join(self.tmp.name, "config.toml"),
            "route": [{"name": "answer", "action": "answer"}],
            "model": {"provider": "local", "local": {"endpoint": "http://127.0.0.1:11434/v1", "model": "qwen"}},
            "voice": {"enabled": False},
            "subtitles": {"enabled": True, "model": fake_model},
            "vision": {"enabled": False},
            "self_improve": {"enabled": False},
        }
        fake_client = mock.Mock(provider="local")
        fake_client.check.return_value = (True, "local model", "")
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), \
             mock.patch.object(fogg, "HYPR_BINDINGS_LUA", lua_path), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/wtype"), \
             mock.patch.object(fogg, "model_client", return_value=fake_client), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "aec_status", return_value={"aec_active": False, "stereo_ref": False}), \
             mock.patch.object(fogg, "_svc_active", return_value=False):
            chk_rc = fogg.cmd_check(chk_cfg)
        self.assertEqual(chk_rc, 1)
        self.assertIn("FAIL Hyprland talk key", buf.getvalue())
        self.assertIn(missing_bin, buf.getvalue())

        # 7. `fogg init` detects broken binding and prompts to repair instead of skipping.
        init_out = []
        init_prompts = []

        def fake_in(p):
            init_prompts.append(p)
            return ""

        with mock.patch.object(fogg, "HYPR_BINDINGS_LUA", lua_path), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=chk_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=["Left Alt"]), \
             mock.patch.object(ui_onb, "repair_broken_hyprland_binding", return_value={"repaired": True, "paths": [lua_path], "reloaded": True, "reload_error": ""}) as m_rep, \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc_init = fogg.cmd_init(chk_cfg, ["--no-tutorial", "--no-voice"], input_fn=fake_in, output_fn=init_out.append)
        self.assertEqual(rc_init, 0)
        m_rep.assert_called_once()
        self.assertTrue(any("auto-resolve fogg" in p for p in init_prompts))

        # 8. install.sh uses canonical easternvikings URL and stops standalone units when Omarchy plugin is active.
        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            inst = fh.read()
        self.assertIn("https://github.com/easternvikings/fogg", inst)
        self.assertNotIn("Eastern-Vikings", inst)
        self.assertIn("systemctl --user disable --now fogg-overlay.service fogg-tray.service", inst)

    def test_init_ensure_services_status_and_readiness_transducer_alignment(self):
        from ui import onboarding as ui_onb

        st_dir = os.path.join(self.tmp.name, "state-trans")
        run_dir = os.path.join(self.tmp.name, "run-trans")
        os.makedirs(st_dir)
        os.makedirs(run_dir)
        trans_dir = os.path.join(self.tmp.name, "kroko")
        os.makedirs(trans_dir)
        for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
            open(os.path.join(trans_dir, name), "wb").close()

        cfg_trans = {
            "model": {"provider": "claude"},
            "subtitles": {"enabled": True, "backend": "transducer", "transducer_model": trans_dir, "transducer_final_model": "off"},
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
        }
        cfg_auto = {
            "model": {"provider": "claude"},
            "subtitles": {"enabled": True, "backend": "auto", "transducer_model": trans_dir, "transducer_final_model": "off"},
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
        }

        # 1. cmd_init with backend='transducer' already installed skips install_transducer_stt and starts directly
        out_cached = []
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=cfg_trans), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=True), \
             mock.patch.object(fogg, "install_transducer_stt") as m_inst_t, \
             mock.patch.object(fogg, "cmd_subtitles", return_value=0) as m_sub, \
             mock.patch.object(fogg, "install_stt") as m_inst_w, \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc = fogg.cmd_init(cfg_trans, ["--no-tutorial", "--no-voice"], input_fn=lambda _p: "n", output_fn=out_cached.append)
        self.assertEqual(rc, 0)
        m_inst_t.assert_not_called()
        m_sub.assert_called_once_with(cfg_trans, ["start"])
        m_inst_w.assert_not_called()
        self.assertTrue(any("starting streaming Transducer" in ln for ln in out_cached))

        # 2. cmd_init with backend='auto': uses transducer when whisper-server is absent, whisper when present
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=cfg_auto), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch("shutil.which", side_effect=lambda name: None if name == "whisper-server" else "/usr/bin/true"), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=False), \
             mock.patch.object(fogg, "install_transducer_stt", return_value="/tmp/py") as m_it_auto, \
             mock.patch.object(fogg, "cmd_subtitles", return_value=0) as m_sub_auto, \
             mock.patch.object(fogg, "install_stt") as m_iw_auto, \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc_auto_t = fogg.cmd_init(cfg_auto, ["--no-tutorial", "--no-voice"], input_fn=lambda _p: "n", output_fn=lambda _s: None)
        self.assertEqual(rc_auto_t, 0)
        m_it_auto.assert_called_once()
        m_sub_auto.assert_called_once_with(cfg_auto, ["start"])
        m_iw_auto.assert_not_called()

        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=cfg_auto), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
             mock.patch.object(fogg, "install_stt", return_value=0) as m_iw_auto2, \
             mock.patch.object(fogg, "install_transducer_stt") as m_it_auto2, \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc_auto_w = fogg.cmd_init(cfg_auto, ["--no-tutorial", "--no-voice"], input_fn=lambda _p: "n", output_fn=lambda _s: None)
        self.assertEqual(rc_auto_w, 0)
        m_iw_auto2.assert_called_once()
        m_it_auto2.assert_not_called()

        # 3. cmd_init --ensure-services starts installed transducer (and skips uninstalled)
        with mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=True), \
             mock.patch.object(fogg, "cmd_subtitles", return_value=0) as m_ens_t, \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}):
            self.assertEqual(fogg.cmd_init(cfg_trans, ["--ensure-services"]), 0)
        m_ens_t.assert_called_once_with(cfg_trans, ["start"])

        with mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=False), \
             mock.patch.object(fogg, "stt_userspace_installed", return_value=False), \
             mock.patch.object(fogg, "cmd_subtitles") as m_ens_no, \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}):
            self.assertEqual(fogg.cmd_init(cfg_trans, ["--ensure-services"]), 0)
        m_ens_no.assert_not_called()

        # 4. status_snapshot reports subtitles_active=True and stt_ready=True when stt_transducer_running() is True
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "stt_transducer_running", return_value=True), \
             mock.patch.object(fogg, "stt_userspace_running", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=[]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=[]), \
             mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]):
            snap_t = fogg.status_snapshot(cfg_trans)
        self.assertTrue(snap_t["subtitles_active"])
        self.assertTrue(snap_t["stt_ready"])

        # 5. system_readiness + ui_onb.summarize_readiness across transducer states & auto
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "detect_gpu_vram_mb", side_effect=AssertionError("no GPU probe for transducer")), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "voice_runtime_installed", return_value=False), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=False):
            r_uninst = fogg.system_readiness(cfg_trans)
        row_uninst = next(r for r in ui_onb.summarize_readiness(r_uninst) if r["id"] == "stt")
        self.assertEqual(row_uninst["action_label"], "Install")
        self.assertEqual(row_uninst["argv"][-2:], ["subtitles", "install"])
        self.assertIn("Transducer", row_uninst["detail"])
        self.assertNotIn("whisper-cpp", row_uninst["detail"])

        r_missing = dict(r_uninst, transducer_installed=True, transducer_model_exists=False)
        row_missing = next(r for r in ui_onb.summarize_readiness(r_missing) if r["id"] == "stt")
        self.assertEqual(row_missing["action_label"], "Download")

        r_stopped = dict(r_uninst, transducer_installed=True, transducer_model_exists=True)
        row_stopped = next(r for r in ui_onb.summarize_readiness(r_stopped) if r["id"] == "stt")
        self.assertEqual(row_stopped["action_label"], "Start")
        self.assertEqual(row_stopped["argv"][-2:], ["subtitles", "start"])

        r_ready = dict(r_stopped, stt_ready=True)
        row_ready = next(r for r in ui_onb.summarize_readiness(r_ready) if r["id"] == "stt")
        self.assertTrue(row_ready["ok"])
        self.assertIn("Ready · kroko", row_ready["detail"])

        # backend='auto' without whisper-server chooses transducer; with whisper-server chooses whisper
        r_auto_t = dict(r_uninst, stt_backend="auto", stt_effective_backend="transducer", whisper_server=False)
        self.assertIn("Transducer", next(r for r in ui_onb.summarize_readiness(r_auto_t) if r["id"] == "stt")["detail"])
        r_auto_w = dict(r_uninst, stt_backend="auto", stt_effective_backend="whisper", whisper_server=True, whisper_model_exists=False)
        self.assertEqual(next(r for r in ui_onb.summarize_readiness(r_auto_w) if r["id"] == "stt")["action_label"], "Download")

        # Explicit nonexistent transducer_final_model reports transducer_final_model_exists=False and Download action
        cfg_missing_final = {
            "model": {"provider": "claude"},
            "subtitles": {
                "enabled": True,
                "backend": "transducer",
                "transducer_model": trans_dir,
                "transducer_final_model": os.path.join(self.tmp.name, "missing-parakeet"),
            },
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
        }
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "detect_gpu_vram_mb", side_effect=AssertionError("no GPU probe for transducer")), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "voice_runtime_installed", return_value=False), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=True):
            r_missing_final = fogg.system_readiness(cfg_missing_final)
        self.assertTrue(r_missing_final["transducer_want_final"])
        self.assertFalse(r_missing_final["transducer_final_model_exists"])
        row_missing_final = next(r for r in ui_onb.summarize_readiness(r_missing_final) if r["id"] == "stt")
        self.assertEqual(row_missing_final["action_label"], "Download")
        self.assertIn("Model missing · missing-parakeet", row_missing_final["detail"])

if __name__ == "__main__":
    unittest.main()
