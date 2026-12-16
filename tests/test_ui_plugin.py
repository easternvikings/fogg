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


class TestSettingsAndTray(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "config")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src:
            self.orig_text = src.read()
        with open(self.cfg_path, "w", encoding="utf-8") as dst:
            dst.write(self.orig_text)

        self.patchers = [
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_patch_toml_preserves_comments_multiline_prompt_and_routes(self):
        import tomllib
        orig_parsed = tomllib.loads(self.orig_text)

        fogg.update_config({
            ("voice", "speed"): 1.65,
            ("voice", "trim_silence"): False,
            ("voice", "max_pause_ms"): 80,
            ("voice", "speaker"): "af_bella",
            ("sounds", "volume"): 0.75,
            ("overlay", "colors"): ["#112233", "#445566", "#778899", "#aabbcc"],
            ("model.claude", "effort"): "medium",
            ("wake", "words"): ["fogg", "fog", "hey fogg"],
            ("wake", "gpu"): False,
        }, path=self.cfg_path)

        with open(self.cfg_path, encoding="utf-8") as f:
            updated_text = f.read()
        parsed = tomllib.loads(updated_text)

        self.assertEqual(parsed["voice"]["speed"], 1.65)
        self.assertIs(parsed["voice"]["trim_silence"], False)
        self.assertEqual(parsed["voice"]["max_pause_ms"], 80)
        self.assertEqual(parsed["voice"]["speaker"], "af_bella")
        self.assertEqual(parsed["sounds"]["volume"], 0.75)
        self.assertEqual(parsed["overlay"]["colors"], ["#112233", "#445566", "#778899", "#aabbcc"])
        self.assertEqual(parsed["model"]["claude"]["effort"], "medium")
        self.assertEqual(parsed["wake"]["words"], ["fogg", "fog", "hey fogg"])
        self.assertIs(parsed["wake"]["gpu"], False)

        # Inline comments, multiline prompt, routes, and [self_improve] stay intact.
        self.assertIn("# of the system volume, 0 to 1", updated_text)
        self.assertEqual(parsed["model"]["prompt"], orig_parsed["model"]["prompt"])
        self.assertEqual(len(parsed["route"]), len(orig_parsed["route"]))
        self.assertIs(parsed["self_improve"]["enabled"], False)

    def test_setting_clamping_and_runtime_state_sync(self):
        self.assertEqual(fogg.normalize_setting("voice", "speed", 0.1), 0.5)
        self.assertEqual(fogg.normalize_setting("voice", "speed", 9.9), 2.5)
        self.assertEqual(fogg.normalize_setting("voice", "speed", 1.456), 1.46)
        self.assertEqual(fogg.normalize_setting("voice", "max_pause_ms", -50), 0)
        self.assertEqual(fogg.normalize_setting("voice", "max_pause_ms", 5000), 1000)
        self.assertEqual(fogg.normalize_setting("voice", "timeout_s", 0), 1)
        self.assertEqual(fogg.normalize_setting("sounds", "volume", 1.8), 1.0)
        self.assertEqual(fogg.normalize_setting("sounds", "volume", -0.5), 0.0)
        self.assertEqual(fogg.normalize_setting("wake", "barge_in", "auto"), "auto")
        self.assertIs(fogg.normalize_setting("wake", "barge_in", "true"), True)
        self.assertIs(fogg.normalize_setting("wake", "barge_in", "false"), False)
        self.assertEqual(fogg.normalize_setting("wake", "words", "fogg, fog,  "), ["fogg", "fog"])

        # Pre-existing runtime state files must stay in sync with apply_setting.
        fogg.set_voice(True)
        fogg.set_subtitles(True)
        fogg.apply_setting("voice", "enabled", False)
        fogg.apply_setting("subtitles", "enabled", False)
        cfg = fogg.load_config()
        self.assertFalse(fogg.voice_enabled(cfg))
        self.assertFalse(fogg.subtitles_enabled(cfg))

        # Without FOGG_CONFIG, user_config_path writes to CONFIG_DIR and never repo config.toml.
        fresh_dir = os.path.join(self.tmp.name, "fresh_cfg")
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(fogg, "CONFIG_DIR", fresh_dir):
            os.environ.pop("FOGG_CONFIG", None)
            target = fogg.user_config_path(create=True)
            self.assertEqual(target, os.path.join(fresh_dir, "config.toml"))
            self.assertTrue(os.path.isfile(target))
            self.assertNotEqual(os.path.realpath(target), os.path.realpath(os.path.join(HERE, "config.toml")))

    def test_cli_config_tray_and_settings_entrypoints(self):
        buf = io.StringIO()
        with mock.patch("sys.stdout", new=buf):
            self.assertEqual(fogg.main(["config", "path"]), 0)
            self.assertEqual(fogg.main(["config", "set", "voice.speed", "1.85"]), 0)
            self.assertEqual(fogg.main(["config", "get", "voice.speed"]), 0)
            self.assertEqual(fogg.main(["config", "set", "voice.speed", "9.0"]), 0)
        lines = [ln.strip() for ln in buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(lines[0], self.cfg_path)
        self.assertEqual(lines[1], "voice.speed = 1.85")
        self.assertEqual(lines[2], "1.85")
        self.assertEqual(lines[3], "voice.speed = 2.5")

        # Tray start/status write unit file and call systemctl --user.
        unit_file = os.path.join(self.tmp.name, "fogg-tray.service")
        fake_proc = mock.Mock(returncode=0, stdout="active\n", stderr="")
        with mock.patch.object(fogg, "_tray_unit_path", return_value=unit_file), \
             mock.patch("subprocess.run", return_value=fake_proc) as m_run, \
             mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(fogg.main(["tray", "start"]), 0)
            self.assertEqual(fogg.main(["tray", "status"]), 0)
        self.assertTrue(os.path.isfile(unit_file))
        with open(unit_file, encoding="utf-8") as f:
            unit_txt = f.read()
        self.assertIn("fogg tray run", unit_txt)
        self.assertTrue(any("fogg-tray.service" in c.args[0] for c in m_run.call_args_list))

        # Settings CLI execs ui/settings.py with forwarded args.
        with mock.patch("os.execv") as m_exec:
            fogg.cmd_settings(["--page", "voice"])
        m_exec.assert_called_once()
        exec_argv = m_exec.call_args.args[1]
        self.assertTrue(exec_argv[1].endswith(os.path.join("ui", "settings.py")))
        self.assertEqual(exec_argv[2:], ["--page", "voice"])

    def test_tray_icon_menu_and_theme_css(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import settings as ui_settings
        from ui import tray as ui_tray

        px_on = ui_tray.render_spark_icon(32, voice_on=True, wake_on=False)
        px_off = ui_tray.render_spark_icon(32, voice_on=False, wake_on=False)
        px_wake = ui_tray.render_spark_icon(32, voice_on=True, wake_on=True)
        self.assertEqual(len(px_on), 32 * 32 * 4)
        self.assertNotEqual(px_on, px_off)
        self.assertNotEqual(px_on, px_wake)

        state = {"voice_on": True, "subtitles_on": False, "wake_on": True, "speed": 1.75}
        menu = ui_tray.build_menu_spec(state)
        labels = [m.get("label") for m in menu if m.get("label")]
        # Minimal quick menu: live toggles first, Settings… & Quit Tray at the bottom, no maintenance clutter.
        self.assertEqual(labels, [
            "Voice Output",
            "Live Subtitles",
            "Wake Word",
            "Voice Speed (1.75x)",
            "Settings…",
            "Quit Tray",
        ])
        speed_sub = next(m for m in menu if m.get("children-display") == "submenu")
        self.assertIn("1.75x", speed_sub["label"])
        checked = [c["action"] for c in speed_sub["children"] if c["toggle-state"] == 1]
        self.assertEqual(checked, ["speed:1.75"])

        # Settings page consolidation & legacy alias resolution.
        self.assertEqual([p[0] for p in ui_settings.SETTINGS_PAGES], ["voice", "listening", "model", "overlay", "system"])
        self.assertEqual(ui_settings.resolve_page_id("audio"), "voice")
        self.assertEqual(ui_settings.resolve_page_id("wake"), "listening")
        self.assertEqual(ui_settings.resolve_page_id("vocabulary"), "listening")
        self.assertEqual(ui_settings.resolve_page_id("safety"), "model")
        self.assertEqual(ui_settings.resolve_page_id("harness"), "model")
        self.assertEqual(ui_settings.resolve_page_id("conversation"), "model")
        self.assertEqual(ui_settings.resolve_page_id("evolve"), "system")
        self.assertEqual(ui_settings.resolve_page_id("preferences"), "system")
        self.assertEqual(ui_settings.format_services_summary(True, True, False, True), "Voice · STT · Overlay running")
        self.assertEqual(ui_settings.format_services_summary(True, True, True, True), "All 4 services running")
        self.assertEqual(ui_settings.format_services_summary(False, False, False, False), "No background services running")
        self.assertEqual(ui_settings.format_services_summary(False, True, False, False), "STT running")
        self.assertEqual(
            ui_settings.format_services_summary(True, True, False, True, stt_label="Transducer"),
            "Voice · Transducer · Overlay running",
        )

        title, desc = ui_tray.format_tooltip(state)
        self.assertEqual(title, "Fogg")
        self.assertIn("1.75x", desc)
        self.assertIn("Subtitles: Off", desc)
        self.assertIn("Wake: On", desc)

        theme_file = os.path.join(self.tmp.name, "colors.toml")
        with open(theme_file, "w", encoding="utf-8") as f:
            f.write('mode = "dark"\naccent = "#ff55aa"\nbackground = "#101218"\n')
        theme = ui_settings.read_omarchy_theme(theme_file)
        self.assertEqual(theme["accent"], "#ff55aa")
        css = ui_settings.build_theme_css(theme)
        self.assertIn("@define-color accent_bg_color #ff55aa;", css)
        self.assertIn("@define-color window_bg_color #101218;", css)

    def test_monochrome_tray_icon_theme_adaptation_and_controls(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui as ui_pkg
        from ui import tray as ui_tray

        # Single plain-circle symbolic SVG exists, uses currentColor, and no separate muted SVG icon is shipped.
        expected_names = {
            (True, False): "fogg-symbolic",
            (False, False): "fogg-symbolic",
            (True, True): "fogg-symbolic",
            (False, True): "fogg-symbolic",
        }
        for (voice_on, wake_on), name in expected_names.items():
            self.assertEqual(ui_tray.symbolic_icon_name(voice_on, wake_on), name)
            svg_path = os.path.join(ui_tray.ICONS_DIR, f"{name}.svg")
            self.assertTrue(os.path.isfile(svg_path), f"Missing {svg_path}")
            with open(svg_path, encoding="utf-8") as f:
                svg = f.read()
            self.assertIn('fill="currentColor"', svg)
            self.assertIn("http://www.w3.org/2000/svg", svg)
            self.assertNotIn("<mask", svg)
            self.assertNotIn("<use", svg)
        self.assertFalse(os.path.exists(os.path.join(ui_tray.ICONS_DIR, "fogg-muted-symbolic.svg")))

        # Monochrome rasterization stays a plain circle regardless of voice/wake state and adapts RGB to Omarchy theme color.
        dark_fg = "#cacccc"
        light_fg = "#4c4f69"
        px_def = ui_tray.render_monochrome_icon(32, color=dark_fg, voice_on=True, wake_on=False)
        px_mut = ui_tray.render_monochrome_icon(32, color=dark_fg, voice_on=False, wake_on=False)
        px_wake = ui_tray.render_monochrome_icon(32, color=dark_fg, voice_on=True, wake_on=True)
        px_light = ui_tray.render_monochrome_icon(32, color=light_fg, voice_on=True, wake_on=False)
        for buf in (px_def, px_mut, px_wake, px_light):
            self.assertEqual(len(buf), 32 * 32 * 4)
        self.assertEqual(px_def, px_wake)
        self.assertEqual(px_def, px_mut)
        self.assertNotEqual(px_def, px_light)

        # Every opaque/semi-opaque pixel uses the requested theme foreground RGB.
        light_rgbs = {
            (px_light[i + 1], px_light[i + 2], px_light[i + 3])
            for i in range(0, len(px_light), 4)
            if px_light[i] > 0
        }
        self.assertEqual(light_rgbs, {(0x4C, 0x4F, 0x69)})

        # Pure-Python fallback also renders the same plain circle and matches theme RGB.
        fb = ui_tray._render_monochrome_fallback(48, (0x12, 0x34, 0x56), voice_on=True, wake_on=True)
        fb_mut = ui_tray._render_monochrome_fallback(48, (0x12, 0x34, 0x56), voice_on=False, wake_on=False)
        self.assertEqual(len(fb), 48 * 48 * 4)
        self.assertEqual(fb, fb_mut)
        fb_rgbs = {(fb[i + 1], fb[i + 2], fb[i + 3]) for i in range(0, len(fb), 4) if fb[i] > 0}
        self.assertEqual(fb_rgbs, {(0x12, 0x34, 0x56)})

        # Verify plain-circle geometry on both SVG and fallback (filled inside r=11.5, transparent outside).
        svg_act48 = ui_tray.render_monochrome_icon(48, color=dark_fg, voice_on=True)
        svg_mut48 = ui_tray.render_monochrome_icon(48, color=dark_fg, voice_on=False)
        self.assertEqual(svg_act48, svg_mut48)
        alpha_at = lambda buf, vx, vy: buf[(int(vy / 24.0 * 48) * 48 + int(vx / 24.0 * 48)) * 4]
        for buf in (svg_act48, fb):
            self.assertGreater(alpha_at(buf, 12.0, 12.0), 200)
            self.assertGreater(alpha_at(buf, 4.0, 12.0), 200)
            self.assertGreater(alpha_at(buf, 16.0, 8.0), 200)
            self.assertGreater(alpha_at(buf, 8.0, 16.0), 200)
            self.assertGreater(alpha_at(buf, 6.0, 6.0), 200)
            self.assertGreater(alpha_at(buf, 18.0, 18.0), 200)
            self.assertEqual(alpha_at(buf, 2.0, 2.0), 0)
            self.assertEqual(alpha_at(buf, 22.0, 22.0), 0)

        # Bar foreground helper prefers shell.toml [bar].text, falling back to colors.toml foreground.
        shell_toml = os.path.join(self.tmp.name, "shell.toml")
        colors_toml = os.path.join(self.tmp.name, "colors.toml")
        with open(colors_toml, "w", encoding="utf-8") as f:
            f.write('foreground = "#aabbcc"\n')
        self.assertEqual(ui_pkg.read_omarchy_bar_foreground(shell_toml, colors_toml), "#aabbcc")
        with open(shell_toml, "w", encoding="utf-8") as f:
            f.write('[bar]\ntext = "#112233"\n')
        self.assertEqual(ui_pkg.read_omarchy_bar_foreground(shell_toml, colors_toml), "#112233")

        # Voice/config setting & tray_icon action toggle cleanly between monochrome and color.
        self.assertEqual(fogg.normalize_setting("overlay", "tray_icon", "mono"), "monochrome")
        self.assertEqual(fogg.normalize_setting("overlay", "tray_icon", "colour"), "color")
        cfg = fogg.load_config()
        self.assertEqual(cfg.get("overlay", {}).get("tray_icon"), "monochrome")
        res_status = fogg.tray_icon_run(cfg, style="status")
        self.assertIn("monochrome", res_status["answer"].lower())
        res_color = fogg.tray_icon_run(cfg, style="color")
        self.assertIn("color", res_color["answer"].lower())
        self.assertEqual(cfg["overlay"]["tray_icon"], "color")
        res_toggle = fogg.tray_icon_run(cfg, style="toggle")
        self.assertIn("monochrome", res_toggle["answer"].lower())
        self.assertEqual(cfg["overlay"]["tray_icon"], "monochrome")

        # Route is wired in default config.toml and BarWidget.qml uses only the plain-circle SVG (no muted variant).
        self.assertTrue(any(r.get("name") == "tray_icon" and r.get("action") == "tray_icon" for r in cfg.get("route", [])))
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as f:
            bar_qml = f.read()
        self.assertIn("fogg-symbolic.svg", bar_qml)
        self.assertNotIn("fogg-muted-symbolic.svg", bar_qml)
        self.assertIn("MultiEffect", bar_qml)


class TestPluginReadinessUX(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        self.overlay_events = []
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", lambda state, **kw: self.overlay_events.append((state, kw)) or True),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_streaming_stt_clauses_live_overlay_and_harness_deltas(self):
        # 1) Clause-level streaming flushes long opening clauses early when enabled.
        s_on = fogg.AnswerStream(stream_clauses=True)
        payload = (
            '{"route": "answer", "args": {"text": '
            '"I found three outdated caches in your home directory, and you can safely remove them."}}'
        )
        first_pieces = []
        for ch in payload:
            got = s_on.feed(ch)
            if got:
                first_pieces.extend(got)
        self.assertEqual(len(first_pieces), 2)
        self.assertTrue(first_pieces[0].strip().endswith(","))
        self.assertEqual("".join(first_pieces), s_on.text)

        s_off = fogg.AnswerStream(stream_clauses=False)
        off_pieces = []
        for ch in payload:
            off_pieces.extend(s_off.feed(ch))
        self.assertEqual(len(off_pieces), 1)

        # 2) LiveSubtitles.finalize() reuses fresh partial with 0 extra HTTP calls,
        #    and runs one final pass when fresh audio arrived after last partial.
        cfg = {
            "subtitles": {"enabled": True, "url": "http://127.0.0.1:8179/inference", "min_audio_ms": 160, "hint": "Fogg."},
            "vocabulary": {"enabled": True, "include_apps": False, "words": ["Omarchy"], "replacements": {"omarchi": "Omarchy"}},
        }
        ls = fogg.LiveSubtitles(cfg, "sess1", emit_partials=False)
        ls._endpoint = ("http://127.0.0.1:8179/inference", False)
        ls._pcm = bytearray(b"\x01\x00" * 4000)
        ls._total_bytes = len(ls._pcm)
        ls._last_inferred_total = len(ls._pcm)
        ls.last_text = "open omarchi"
        with mock.patch.object(fogg, "whisper_infer_url") as m_inf:
            out = ls.finalize()
        m_inf.assert_not_called()
        self.assertEqual(out, "open Omarchy")

        ls._pcm.extend(b"\x02\x00" * 4000)
        ls._total_bytes = len(ls._pcm)
        with mock.patch.object(fogg, "whisper_infer_url", return_value="submit to omarchi") as m_inf2:
            out2 = ls.finalize()
        m_inf2.assert_called_once()
        self.assertEqual(out2, "submit to Omarchy")

        # 3) finish() with preheard routes streaming transcript directly.
        fogg.write("recording", "999")
        cfg_fin = {
            "voice": {"enabled": False},
            "speech": {"stream": True, "stream_replies": True},
            "vocabulary": {"enabled": True, "include_apps": False, "replacements": {"omarchi": "Omarchy"}},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }
        with mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "handle", return_value={"did": []}) as m_handle:
            fogg.finish(cfg_fin, session="999", preheard="check omarchi")
        self.assertEqual(m_handle.call_args.args[1], "check Omarchy")
        self.assertTrue(m_handle.call_args.kwargs["facts"].get("stream_stt"))

        # 4) handle() streams reply tokens live to overlay even when voice is muted.
        self.overlay_events.clear()
        def fake_decide(_cfg, _routes, _heard, _win, _brain, _hist, stop=None, on_delta=None):
            if on_delta:
                for tok in ('{"route": "answer", "args": {"text": "Hello ', 'streaming ', 'world."}}'):
                    on_delta(tok)
                    time.sleep(0.05)
            return [("answer", {"text": "Hello streaming world."})], {"model_ms": 50}

        with mock.patch.object(fogg, "decide", side_effect=fake_decide):
            fogg.handle(cfg_fin, "hi", window={"class": "foot", "title": "~"})
        stream_msgs = [kw["text"] for st, kw in self.overlay_events if st == "streaming"]
        self.assertTrue(stream_msgs, "expected live streaming overlay updates")
        self.assertIn("Hello streaming world.", stream_msgs[-1])

        # 5) _harness_run_claude streams text deltas via --include-partial-messages.
        script = os.path.join(self.tmp.name, "fake_claude_harness_stream.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "assert '--include-partial-messages' in sys.argv\n"
                "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
                "'delta': {'type': 'text_delta', 'text': 'All '}}}), flush=True)\n"
                "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
                "'delta': {'type': 'text_delta', 'text': 'good.'}}}), flush=True)\n"
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "'result': 'All good.', 'session_id': 's-1', 'num_turns': 1}), flush=True)\n"
            )
        os.chmod(script, 0o755)
        cfg_h = {
            "model": {"provider": "claude", "claude": {"command": [script], "model": "opus", "effort": "low"}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 10},
        }
        h_deltas = []
        res_h = fogg.harness_run(cfg_h, task="check status", on_delta=h_deltas.append)
        self.assertEqual(res_h["answer"], "All good.")
        self.assertEqual("".join(h_deltas), "All good.")

    def test_custom_vocabulary_hints_replacements_toml_and_cli(self):
        cfg = {
            "vocabulary": {
                "enabled": True,
                "include_apps": True,
                "words": ["Omarchy", "Hyprland", "Alex", "T3 Code"],
                "replacements": {
                    "omarchi": "Omarchy",
                    "o marchi": "Omarchy",
                    "hyperland": "Hyprland",
                },
            },
            "subtitles": {"hint": "Fogg."},
            "model": {"prompt": "You are fogg."},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }
        fake_apps = [
            {"id": "obsidian.desktop", "name": "Obsidian", "generic": "Notes", "extra": ""},
            {"id": "ghostty.desktop", "name": "Ghostty", "generic": "Terminal", "extra": ""},
        ]
        with mock.patch.object(fogg, "desktop_apps", return_value=fake_apps):
            hint = fogg.build_stt_hint(cfg, "Fogg.", max_chars=220)
            instr = fogg.instructions(cfg, fogg.routes_of(cfg))
        self.assertIn("Omarchy", hint)
        self.assertIn("Hyprland", hint)
        self.assertIn("Obsidian", hint)
        self.assertLessEqual(len(hint), 220)
        self.assertIn("Custom vocabulary", instr)
        self.assertIn("T3 Code", instr)

        # Deterministic replacements + word boundaries + canonical casing.
        self.assertEqual(
            fogg.apply_vocabulary(cfg, "submit o marchi plugin on hyperland for alex using t3 code"),
            "submit Omarchy plugin on Hyprland for Alex using T3 Code",
        )
        # Disabled vocabulary leaves text untouched.
        cfg_off = {**cfg, "vocabulary": {**cfg["vocabulary"], "enabled": False}}
        self.assertEqual(fogg.apply_vocabulary(cfg_off, "omarchi"), "omarchi")

        # TOML dict patching preserves comments and parses cleanly.
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('# top comment\n[vocabulary]\nenabled = true\nwords = ["Omarchy"]\nreplacements = { "omarchi" = "Omarchy" }\n')
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["add", "PipeWire", "Wayland"]), 0)
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["replace", "pipe wire", "PipeWire"]), 0)
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["test", "check pipe wire on omarchi"]), 0)
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["unreplace", "omarchi"]), 0)
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["remove", "Wayland"]), 0)
            updated = fogg.load_config()
        self.assertIn("PipeWire", updated["vocabulary"]["words"])
        self.assertNotIn("Wayland", updated["vocabulary"]["words"])
        self.assertEqual(updated["vocabulary"]["replacements"], {"pipe wire": "PipeWire"})
        self.assertIn("Output: check PipeWire on Omarchy", buf.getvalue())
        with open(self.cfg_path, encoding="utf-8") as f:
            self.assertIn("# top comment", f.read())

    def test_spoken_yes_confirmation_gate_routes_harness_and_followup(self):
        cfg = {
            "voice": {"enabled": False},
            "safety": {
                "confirm_destructive": True,
                "confirm_timeout_s": 30,
                "confirm_routes": ["lock"],
                "confirm_actions": ["window:close"],
            },
            "harness": {"enabled": True, "cwd": self.tmp.name, "confirm_destructive": True},
            "route": [
                {"name": "lock", "run": ["echo", "locked"], "label": "Locked"},
                {"name": "window", "run": ["echo", "{action}"], "args": {"action": {"map": {"close": "close", "float": "float"}}}},
                {"name": "terminal", "run": ["echo", "{command}"], "args": {"command": "cmd"}},
                {"name": "harness", "action": "harness", "args": {"task": "task"}},
                {"name": "answer", "action": "answer", "args": {"text": "reply"}},
            ],
        }
        routes = fogg.routes_of(cfg)

        # Risk classification covers risky routes, actions, destructive terminal commands, and destructive harness tasks.
        self.assertIsNotNone(fogg.classify_risky_action(cfg, routes["lock"], {}, "lock screen"))
        self.assertIsNotNone(fogg.classify_risky_action(cfg, routes["window"], {"action": "close"}, "close window", {"class": "chromium"}))
        self.assertIsNone(fogg.classify_risky_action(cfg, routes["window"], {"action": "float"}, "float window"))
        self.assertIsNotNone(fogg.classify_risky_action(cfg, routes["terminal"], {"command": "rm -rf ~/Downloads/old"}, "delete old"))
        self.assertIsNone(fogg.classify_risky_action(cfg, routes["terminal"], {"command": "ls -la"}, "list files"))
        self.assertIsNotNone(fogg.classify_risky_action(cfg, routes["harness"], {"task": "Delete the screenshot file /tmp/a.png"}, "now delete it"))
        self.assertIsNone(fogg.classify_risky_action(cfg, routes["harness"], {"task": "Check disk usage with df -h"}, "check disk space"))

        # Reply classifier handles yes / no / wake-prefixed / unrelated speech.
        self.assertEqual(fogg.classify_confirmation_reply("Yes.", ["fogg"]), "yes")
        self.assertEqual(fogg.classify_confirmation_reply("Fogg, go ahead", ["fogg"]), "yes")
        self.assertEqual(fogg.classify_confirmation_reply("No, cancel", ["fogg"]), "no")
        self.assertEqual(fogg.classify_confirmation_reply("never mind", ["fogg"]), "no")
        self.assertEqual(fogg.classify_confirmation_reply("what time is it", ["fogg"]), "other")

        # End-to-end 1: risky command pauses for confirmation -> "yes" executes immediately without calling decide() again.
        ran_cmds = []
        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran_cmds.append(argv)), \
             mock.patch.object(fogg, "decide", return_value=([("lock", {})], {"model_ms": 40})):
            ev1 = fogg.handle(cfg, "lock the computer", window={"class": "foot", "title": "~"})
        self.assertEqual(ran_cmds, [])
        self.assertTrue(ev1.get("confirmation_pending"))
        self.assertIsNotNone(fogg.load_pending_confirmation(cfg))

        # Follow-up outcome triggers amber confirmation listening window.
        fo = fogg.followup_outcome(cfg, ev1)
        self.assertEqual(fo["mode"], "confirm")
        self.assertTrue(fo["confirm"])
        win_s, clear_ms, label = fogg.followup_window_s(cfg, fo)
        self.assertEqual(win_s, 30.0)
        self.assertEqual(label, "Say yes to confirm")

        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran_cmds.append(argv)), \
             mock.patch.object(fogg, "decide", side_effect=AssertionError("should not call model on 'yes'")):
            ev2 = fogg.handle(cfg, "yes", window={"class": "foot", "title": "~"})
        self.assertEqual(ran_cmds, [["echo", "locked"]])
        self.assertTrue(ev2.get("confirmed_action"))
        self.assertIsNone(fogg.load_pending_confirmation(cfg))

        # End-to-end 2: risky command -> "no" cancels cleanly with zero model call.
        ran_cmds.clear()
        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran_cmds.append(argv)), \
             mock.patch.object(fogg, "decide", return_value=([("window", {"action": "close"})], {"model_ms": 30})):
            fogg.handle(cfg, "close this window", window={"class": "chromium", "title": "Docs"})
        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran_cmds.append(argv)), \
             mock.patch.object(fogg, "decide", side_effect=AssertionError("should not call model on 'no'")):
            ev_no = fogg.handle(cfg, "no cancel", window={"class": "chromium", "title": "Docs"})
        self.assertEqual(ran_cmds, [])
        self.assertTrue(ev_no.get("confirmation_cancelled"))
        self.assertIsNone(fogg.load_pending_confirmation(cfg))

        # End-to-end 3: unrelated speech abandons pending confirmation and routes normally.
        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran_cmds.append(argv)), \
             mock.patch.object(fogg, "decide", return_value=([("lock", {})], {"model_ms": 20})):
            fogg.handle(cfg, "lock screen", window={"class": "foot", "title": "~"})
        with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Noon."})], {"model_ms": 20})):
            ev_other = fogg.handle(cfg, "what time is it", window={"class": "foot", "title": "~"})
        self.assertEqual(ran_cmds, [])
        self.assertTrue(ev_other.get("confirmation_abandoned"))
        self.assertIsNone(fogg.load_pending_confirmation(cfg))

        # OpenAI harness shell executor blocks destructive commands unless confirmed=True.
        blocked = fogg._harness_openai_exec_tool(cfg, "shell", {"command": "rm -rf /tmp/nonexistent-fogg-test"}, self.tmp.name, confirmed=False)
        self.assertIn("CONFIRMATION_REQUIRED", blocked)

    def test_harness_confirmation_only_on_deletions_and_single_yes(self):
        cfg = {
            "voice": {"enabled": False},
            "safety": {
                "confirm_destructive": True,
                "confirm_timeout_s": 30,
                "confirm_routes": ["lock"],
                "confirm_actions": ["window:close"],
            },
            "harness": {"enabled": True, "cwd": self.tmp.name, "confirm_destructive": True},
            "route": [
                {"name": "harness", "action": "harness", "args": {"task": "task", "new_session": {"optional": True}}},
                {"name": "answer", "action": "answer", "args": {"text": "reply"}},
            ],
        }
        harness_route = fogg.routes_of(cfg)["harness"]

        # Normal file/note edits, writes, reformats, text cleanup, and non-deletion commands must NOT ask to confirm.
        non_deleting = [
            (
                "Reformat the Obsidian note 'fogg launching' so it matches the same formatting as the original selected text and rewrite the note body with proper markdown.",
                "And make it the same format that you have. Make it the same format.",
            ),
            ("Save the selected text as a new note in the Obsidian vault.", "save the selected text in Obsidian"),
            ("Edit ~/.config/fogg/config.toml and update voice speed.", "change voice speed in config"),
            ("Remove the extra blank lines from the Obsidian note.", "remove the blank lines from this note"),
            ("Remove unused imports in main.py and format the code.", "clean up unused imports"),
            ("Delete the last line in the note.", "delete that line"),
            ("Restart pipewire with systemctl --user restart pipewire.", "restart pipewire"),
            ("Run sudo pacman -Syu to update packages.", "update the system"),
        ]
        for task, heard in non_deleting:
            self.assertIsNone(
                fogg.classify_risky_action(cfg, harness_route, {"task": task}, heard),
                f"unexpected confirmation for non-deletion task: {task!r} / {heard!r}",
            )

        # Actual deletions of files, notes, folders, and data MUST still ask to confirm.
        deleting = [
            ("Delete the Obsidian note 'fogg launching'.", "delete the fogg launching note"),
            ("Remove ~/Downloads/old-backup.tar.gz.", "remove old backup"),
            ("Delete all files in ~/Downloads/tmp.", "delete all files in tmp"),
            ("Wipe the cache directory.", "wipe the cache folder"),
            ("Drop table sessions in the local sqlite database.", "drop the sessions table"),
            ("Run rm -rf /tmp/scratch-dir.", "delete scratch dir"),
            ("Move the old screenshot file to trash.", "trash that screenshot"),
            ("Delete the screenshot file /tmp/a.png", "now delete it"),
        ]
        for task, heard in deleting:
            self.assertIsNotNone(
                fogg.classify_risky_action(cfg, harness_route, {"task": task}, heard),
                f"expected confirmation for deletion task: {task!r} / {heard!r}",
            )

        # Longer spoken yes/no replies must classify properly without hitting a short token cap.
        self.assertEqual(
            fogg.classify_confirmation_reply("Yes, make it the same format as when I copied it.", ["fogg"]),
            "yes",
        )
        self.assertEqual(
            fogg.classify_confirmation_reply("Yes, go ahead and delete that note for me.", ["fogg"]),
            "yes",
        )
        self.assertEqual(
            fogg.classify_confirmation_reply("Yeah, delete all three files in Downloads please.", ["fogg"]),
            "yes",
        )
        self.assertEqual(
            fogg.classify_confirmation_reply("Go ahead and delete it now.", ["fogg"]),
            "yes",
        )
        self.assertEqual(
            fogg.classify_confirmation_reply("No, don't delete that file, keep it.", ["fogg"]),
            "no",
        )
        self.assertEqual(
            fogg.classify_confirmation_reply("Yes, wait, don't do it.", ["fogg"]),
            "other",
        )
        self.assertEqual(
            fogg.classify_confirmation_reply("Yes, what time is it?", ["fogg"]),
            "other",
        )

        # End-to-end 1: pending deletion confirmation + multi-word "Yes, ..." runs immediately with confirmed=True.
        harness_calls = []
        def fake_harness(c, task, heard="", window=None, history="", new_session=False,
                         stop=None, on_progress=None, on_delta=None, confirmed=False):
            harness_calls.append({"task": task, "heard": heard, "confirmed": confirmed})
            return {"answer": "Deleted the note.", "silent": False, "tools": [], "session_id": "s1"}

        with mock.patch.object(fogg, "harness_run", side_effect=fake_harness), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "Delete the Obsidian note 'fogg launching'"})], {"model_ms": 20})):
            ev1 = fogg.handle(cfg, "delete the fogg launching note", window={"class": "md.obsidian.Obsidian", "title": "fogg launching"})
        self.assertTrue(ev1.get("confirmation_pending"))
        self.assertEqual(harness_calls, [])

        with mock.patch.object(fogg, "harness_run", side_effect=fake_harness), \
             mock.patch.object(fogg, "decide", side_effect=AssertionError("should not re-route on 'yes'")):
            ev2 = fogg.handle(cfg, "Yes, go ahead and delete that note for me.", window={"class": "md.obsidian.Obsidian", "title": "fogg launching"})
        self.assertTrue(ev2.get("confirmed_action"))
        self.assertFalse(ev2.get("confirmation_pending"))
        self.assertEqual(len(harness_calls), 1)
        self.assertTrue(harness_calls[0]["confirmed"])

        # End-to-end 2: a generic "yes" to a chat-history question (with no saved pending_confirm.json)
        # MUST NOT bypass risk checks for a newly selected action; consent must bind to the exact saved action.
        harness_calls.clear()
        fogg.clear_pending_confirmation()
        fogg.log_event(
            heard="clean up Downloads",
            window={"class": "foot", "title": "~"},
            did=[{
                "route": "harness",
                "args": {"task": "Inspect and clean up temporary files in Downloads"},
                "answer": "That will permanently delete 3 files in Downloads. Want me to go ahead?",
            }],
        )
        with mock.patch.object(fogg, "harness_run", side_effect=fake_harness), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "Delete the 3 files in Downloads", "new_session": "no"})], {"model_ms": 20})):
            ev3 = fogg.handle(cfg, "Yes, delete them.", window={"class": "foot", "title": "~"})
        self.assertTrue(ev3.get("confirmation_pending"))
        self.assertEqual(harness_calls, [])

        with mock.patch.object(fogg, "harness_run", side_effect=fake_harness), \
             mock.patch.object(fogg, "decide", side_effect=AssertionError("should not re-route on pending confirmation")):
            ev4 = fogg.handle(cfg, "yes", window={"class": "foot", "title": "~"})
        self.assertTrue(ev4.get("confirmed_action"))
        self.assertFalse(ev4.get("confirmation_pending"))
        self.assertEqual(len(harness_calls), 1)
        self.assertTrue(harness_calls[0]["confirmed"])

        # Harness shell executor only blocks actual deletion commands (not regular edits/writes), and allows when confirmed=True.
        out_non_del = fogg._harness_openai_exec_tool(cfg, "shell", {"command": "echo ok"}, self.tmp.name, confirmed=False)
        self.assertNotIn("CONFIRMATION_REQUIRED", out_non_del)
        out_del_confirmed = fogg._harness_openai_exec_tool(cfg, "shell", {"command": "rm -f /tmp/nonexistent-fogg-test-xyz"}, self.tmp.name, confirmed=True)
        self.assertNotIn("CONFIRMATION_REQUIRED", out_del_confirmed)

    def test_onboarding_wizard_cli_and_ui_helpers(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb
        from ui import tray as ui_tray

        self.assertFalse(fogg.onboarding_completed())
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('[model]\nprovider = "claude"\n[voice]\nenabled = true\nspeed = 1.25\n[speech]\ntimeout_s = 60\n')
        # Minimal CLI setup only prompts for provider + model, then points users to real Fogg voice usage.
        answers = iter(["claude", "sonnet"])
        out_lines = []
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            rc = fogg.run_onboarding_cli(fogg.load_config(), input_fn=lambda _p: next(answers, ""), output_fn=out_lines.append)
            saved_cfg = fogg.load_config()
        self.assertEqual(rc, 0)
        self.assertTrue(fogg.onboarding_completed())
        self.assertEqual(saved_cfg["model"]["claude"]["model"], "sonnet")
        joined_out = "\n".join(out_lines)
        self.assertIn("speak faster", joined_out)
        self.assertIn("turn on the wake word", joined_out)

        fogg.reset_onboarding()
        self.assertFalse(fogg.onboarding_completed())

        # Pure helpers in ui/onboarding.py
        updates = ui_onb.collect_onboarding_updates({
            "provider": "claude",
            "claude_model": "opus",
        })
        self.assertEqual(updates[("model", "provider")], "claude")
        self.assertEqual(updates[("model.claude", "model")], "opus")
        rows = ui_onb.summarize_readiness({
            "overlay": True,
            "stt_ready": False,
            "whisper_server": False,
            "whisper_model_exists": False,
            "whisper_model_recommended": "ggml-base.en.bin",
            "whisper_model_mb": 141,
            "voice_ready": False,
            "voice_runtime_installed": False,
            "wtype": True,
            "grim": True,
        })
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(set(by_id.keys()), {"stt", "overlay", "voice", "aec", "tools"})
        self.assertNotIn("voxtype", " ".join(r["title"].lower() for r in rows))
        self.assertEqual(by_id["stt"]["action_label"], "Install")
        self.assertEqual(by_id["stt"]["argv"][-2:], ["subtitles", "install"])
        self.assertTrue(by_id["stt"]["required"])
        self.assertEqual(by_id["voice"]["action_label"], "Install")
        self.assertEqual(by_id["voice"]["argv"][-2:], ["voice", "install"])
        self.assertFalse(by_id["voice"]["required"])

        rows_model_missing = ui_onb.summarize_readiness({
            "overlay": True,
            "stt_ready": False,
            "whisper_server": True,
            "whisper_model_exists": False,
            "whisper_model_recommended": "ggml-base.en.bin",
            "whisper_model_mb": 141,
            "voice_ready": False,
            "voice_runtime_installed": True,
            "wtype": True,
        })
        by_id2 = {r["id"]: r for r in rows_model_missing}
        self.assertEqual(by_id2["stt"]["action_label"], "Download")
        self.assertEqual(by_id2["voice"]["action_label"], "Start")
        self.assertEqual(by_id2["voice"]["argv"][-2:], ["voice", "start"])

        rows_stt_ready = ui_onb.summarize_readiness({"overlay": True, "stt_ready": True, "voice_ready": True, "wtype": True})
        self.assertTrue(next(r for r in rows_stt_ready if r["id"] == "stt")["ok"])
        self.assertIn("fogg down", ui_onb.hyprland_binding_snippet())

        # Tray menu keeps Setup Wizard in Settings menu rather than cluttering the quick menu.
        menu = ui_tray.build_menu_spec({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25})
        labels = [m.get("label") for m in menu if m.get("label")]
        self.assertIn("Settings…", labels)
        self.assertNotIn("Setup Wizard…", labels)


class TestOmarchyPluginReadiness(unittest.TestCase):
    """Verify Omarchy marketplace packaging, modular file limits, and status CLI."""

    def test_manifest_license_preview_and_entry_points(self):
        manifest_path = os.path.join(HERE, "manifest.json")
        self.assertTrue(os.path.isfile(manifest_path))
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["schemaVersion"], 1)
        self.assertEqual(manifest["id"], "easternvikings.fogg")
        self.assertEqual(manifest["author"], "Eastern Vikings")
        self.assertEqual(manifest["license"], "MIT")
        self.assertEqual(manifest["kinds"], ["service", "bar-widget"])
        import re as _re
        svc_ep = manifest["entryPoints"]["service"]
        bar_ep = manifest["entryPoints"]["barWidget"]
        self.assertRegex(svc_ep, r"^ui-[0-9a-f]{8}/Service\.qml$")
        self.assertRegex(bar_ep, r"^ui-[0-9a-f]{8}/BarWidget\.qml$")
        self.assertEqual(os.path.dirname(svc_ep), os.path.dirname(bar_ep))
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bw = fh.read()
        with open(os.path.join(HERE, bar_ep), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), bw)
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh, \
             open(os.path.join(HERE, svc_ep), encoding="utf-8") as bf:
            self.assertEqual(bf.read(), fh.read())
        self.assertIn(f'moduleName: "{manifest["id"]}"', bw)
        self.assertIn(f'serviceFor("{manifest["id"]}")', bw)
        self.assertIn(manifest["barWidget"]["defaultSection"], ("left", "centerBegin", "centerEnd", "tray", "right"))
        for ep in manifest["entryPoints"].values():
            self.assertTrue(os.path.isfile(os.path.join(HERE, ep)), ep)
        self.assertTrue(os.path.isfile(os.path.join(HERE, "LICENSE")))
        self.assertTrue(os.path.isfile(os.path.join(HERE, "preview.png")))
        self.assertTrue(os.path.isfile(os.path.join(HERE, "uninstall.sh")))

    def test_no_symlinks_and_all_source_files_under_scan_limit(self):
        max_bytes = 256 * 1024
        for dirpath, dirnames, filenames in os.walk(HERE):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".pytest_cache")]
            for name in list(dirnames) + list(filenames):
                full = os.path.join(dirpath, name)
                self.assertFalse(os.path.islink(full), f"Symlink not allowed in plugin folder: {full}")
            rel_dir = os.path.relpath(dirpath, HERE)
            if rel_dir.split(os.sep)[0] in ("tests", "docs"):
                continue
            for name in filenames:
                if name.endswith((".png", ".jpg", ".jpeg", ".webp", ".avif", ".qsb")):
                    continue
                full = os.path.join(dirpath, name)
                self.assertLessEqual(os.path.getsize(full), max_bytes, f"File exceeds 256 KiB scan limit: {full}")

    def test_status_snapshot_and_cmd_status_json(self):
        cfg = {
            "voice": {"enabled": True, "speed": 1.5, "speaker": "af_heart"},
            "wake": {"word": "fogg"},
            "subtitles": {"enabled": False},
            "audio": {"pause_other": True},
            "model": {"provider": "claude", "claude": {"model": "haiku"}},
        }
        with mock.patch.object(fogg, "_svc_active", side_effect=lambda u: u == fogg.WAKE_UNIT), \
             mock.patch.object(fogg, "ensure_stt_ready_background", return_value=False), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "onboarding_completed", return_value=True), \
             mock.patch.object(fogg, "recent_replies", return_value=[{"text": "Hello from fogg"}, {"text": "Second reply"}]), \
             mock.patch.object(fogg, "latest_bug_report", return_value={"id": "bug-42"}), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Left Alt", "Right Alt"]):
            snap = fogg.status_snapshot(cfg)
            self.assertTrue(snap["wake_active"])
            self.assertEqual(snap["wake_word"], "Fogg")
            self.assertTrue(snap["voice_enabled"])
            self.assertEqual(snap["voice_speed"], 1.5)
            self.assertEqual(snap["voice_name"], "af_heart")
            self.assertGreaterEqual(len(snap["voice_speakers"]), 10)
            self.assertEqual(snap["voice_speakers"][0]["id"], "af_bella")
            self.assertEqual(snap["model_provider"], "claude")
            self.assertEqual(snap["model_id"], "haiku")
            self.assertGreaterEqual(len(snap["providers"]), 4)
            self.assertTrue(any(p["id"] == "claude" and p["active"] and p["ready"] for p in snap["providers"]))
            self.assertFalse(snap["subtitles_enabled"])
            self.assertTrue(snap["pause_other"])
            self.assertNotIn("duck_enabled", snap)
            self.assertTrue(snap["overlay_live"])
            self.assertTrue(snap["has_last_reply"])
            self.assertEqual(snap["last_reply"], "Hello from fogg")
            self.assertEqual(snap["recent_replies"], ["Hello from fogg", "Second reply"])
            self.assertTrue(snap["has_open_bug"])
            self.assertEqual(snap["open_bug_id"], "bug-42")
            self.assertEqual(snap["activation_keys"], ["Left Alt", "Right Alt"])
            self.assertEqual(snap["activation_key"], "Left Alt")
            self.assertEqual(snap["tap_ms"], 250)
            self.assertEqual(snap["double_ms"], 400)

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_status(cfg, ["--json"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["last_reply"], "Hello from fogg")
            self.assertEqual(parsed["voice_speed"], 1.5)
            self.assertEqual(parsed["recent_replies"], ["Hello from fogg", "Second reply"])
            self.assertEqual(parsed["model_provider"], "claude")
            self.assertEqual(parsed["activation_keys"], ["Left Alt", "Right Alt"])
            self.assertEqual(parsed["activation_key"], "Left Alt")
            self.assertGreaterEqual(len(parsed["providers"]), 4)
            self.assertGreaterEqual(len(parsed["voice_speakers"]), 10)

        # Hyprland activation key detection filters release/non-talk binds and formats chords cleanly.
        fake_binds = [
            {"modmask": 8, "key": "Alt_R", "release": False, "dispatcher": "__lua", "arg": "371",
             "description": "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)"},
            {"modmask": 8, "key": "Alt_R", "release": True, "dispatcher": "__lua", "arg": "372",
             "description": "Fogg: Right Alt released"},
            {"modmask": 8, "key": "Alt_L", "release": False, "dispatcher": "exec", "arg": "/usr/bin/fogg down",
             "description": ""},
            {"modmask": 77, "key": "SPACE", "release": False, "dispatcher": "__lua", "arg": "265",
             "description": "fogg: speak to the computer (tap: latch, hold: push-to-talk)"},
            {"modmask": 64, "key": "F", "release": False, "dispatcher": "exec", "arg": "/usr/bin/fogg settings",
             "description": "Fogg: Open settings"},
            {"modmask": 64, "key": "M", "release": False, "dispatcher": "exec", "arg": "/usr/bin/fogg voice toggle",
             "description": "Fogg: Mute voice"},
        ]
        with mock.patch.object(fogg, "_hypr_json", return_value=fake_binds):
            self.assertEqual(fogg.detect_activation_keys(), ["Left Alt", "Right Alt", "Super+Ctrl+Alt+Shift+Space"])
        with mock.patch.object(fogg, "_hypr_json", return_value=[]):
            self.assertEqual(fogg.detect_activation_keys(), [])

    def test_bar_widget_visual_panel_and_safety(self):
        import re
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()

        # Uses native Omarchy visual panel + bar icon kit, inline sub-views, and panel-switch contract.
        for token in (
            "BarIconButton",
            "KeyboardPanel",
            "PanelKeyCatcher",
            "PanelSectionHeader",
            "PanelSeparator",
            "PanelActionButton",
            "CursorSurface",
            "ControlTile",
            "SpeedPill",
            "ReplyRow",
            "repliesCopyHint",
            "FooterTile",
            "SubViewHeader",
            "ProviderPill",
            "ModelPresetRow",
            "KeycapPill",
            "ChoiceRow",
            "activationStrip",
            "keysView",
            "function enterModelView()",
            "function enterKeysView()",
            "function enterMainView()",
            "function triggerSetActivePress(",
            "function triggerSetDoubleTapAction(",
            "function open()",
            "function close()",
            "function closeForPopoutSwitch()",
            "function switchPanel(",
        ):
            self.assertIn(token, bar_qml, f"Missing expected panel token in BarWidget.qml: {token}")

        # Voice speaker picker, Setup footer button, and surrounding helper text are removed from the bar widget.
        for removed in (
            "speakerChip",
            "enterVoiceView",
            "voiceView",
            "SpeakerRow",
            "FilterPill",
            "triggerOpenSetup",
            '"Setup"',
            'id: "setup"',
            "Click to copy",
            "push-to-talk",
            "Within ",
            "enabledControlsCount",
        ):
            self.assertNotIn(removed, bar_qml, f"Unexpected removed token left in BarWidget.qml: {removed}")

        # Plugin UI safety: every Text block explicitly enforces PlainText format.
        text_blocks = list(re.finditer(r"\bText\s*\{", bar_qml))
        self.assertGreater(len(text_blocks), 14)
        for m in text_blocks:
            depth, end = 0, m.start()
            for idx in range(m.end() - 1, len(bar_qml)):
                ch = bar_qml[idx]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = idx + 1
                        break
            snippet = bar_qml[m.start():end]
            self.assertIn("textFormat: Text.PlainText", snippet, f"Text block missing PlainText:\n{snippet}")

        # Service exposes speed, model, activation key, recent replies, test voice, and copy helpers, defaulting to Bella.
        self.assertIn('"af_bella"', svc_qml)
        self.assertNotIn("openSetup", svc_qml)
        for token in (
            "voiceSpeed",
            "setVoiceSpeed",
            "providers",
            "modelProvider",
            "modelId",
            "setModel",
            "activationKeys",
            "activationKey",
            "setActivePress",
            "setDoubleTapAction",
            "tapMs",
            "doubleMs",
            "recentReplies",
            "copyReply",
            "testVoice",
            "openBugId",
            "readonly property alias mode: sparkOverlay.mode",
            "readonly property alias isDictate: sparkOverlay.isDictate",
            "readonly property alias latched: sparkOverlay.latched",
            "readonly property alias polishing: sparkOverlay.polishing",
        ):
            self.assertIn(token, svc_qml, f"Missing expected service helper in Service.qml: {token}")

        # Service skips redundant status/history subprocess polls on dictation done/idle.
        self.assertIn('if (sparkOverlay.isDictate && phase !== "error")', svc_qml)

        # Phase 2 history route telemetry: Service preserves route_via/semantic_ms/alias_name;
        # BarWidget renders Instant pill, formatLatencyMs(), and hover PanelToolTip breakdown.
        for token in ("route_via", "semantic_ms", "semantic_score", "alias_name", "fast_path", "model_ms"):
            self.assertIn(token, svc_qml, f"Missing history telemetry token in Service.qml: {token}")
        for token in ("formatLatencyMs", '"Instant"', "route_via", "semantic_ms", "alias_name", "PanelToolTip"):
            self.assertIn(token, bar_qml, f"Missing history metadata UI token in BarWidget.qml: {token}")

        # BarWidget distinguishes Dictating/Finalizing status and separates Dictate vs Agent hero buttons.
        for token in (
            "readonly property bool isDictate:",
            "readonly property bool isDictatingActive:",
            "readonly property bool isAgentActive:",
            '"Dictating"',
            '"Finalizing…"',
            "active: root.isDictatingActive",
            "active: root.isAgentActive",
        ):
            self.assertIn(token, bar_qml, f"Missing expected dictation state token in BarWidget.qml: {token}")

    def test_shipped_dictation_audio_typing_defaults_and_settings_wording(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertEqual(shipped["subtitles"]["transducer_final_model"], "off")
        self.assertEqual(shipped["typing"]["delay_ms"], 0)
        self.assertIs(shipped["sounds"]["enabled"], False)
        self.assertIs(shipped["sounds"]["dictation"], False)
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertIn("Subtle cues for dictation, wake word, and errors", settings_src)

    def test_t3_code_status_omits_sudo_pacman_fallback(self):
        cfg = {"self_improve": {"enabled": False, "repo": HERE}}
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/pacman" if c == "pacman" else None):
            st = fogg.t3_code_status(cfg)
        self.assertEqual(st["install_command"], [])
        self.assertEqual(st["install_hint"], fogg.T3_CODE_URL)

    def test_install_script_never_mutates_omarchy_shell_json(self):
        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            script = fh.read()
        self.assertNotIn("os.replace(tmp, p)", script)
        self.assertNotIn("omarchy.tray", script)

    def test_install_script_requires_local_checkout_and_avoids_remote_git_exec(self):
        import subprocess
        with open(os.path.join(HERE, "pkgbuild", "PKGBUILD"), encoding="utf-8") as fh:
            pb = fh.read()
        self.assertIn('install -Dm755 "$src/install.sh" "$dest/install.sh"', pb)

        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            script = fh.read()
        self.assertNotIn("git clone", script)
        self.assertNotIn("git -C", script)
        self.assertNotIn("curl ", script)

        with tempfile.TemporaryDirectory(prefix="fogg-inst-", dir="/tmp") as td:
            r = subprocess.run(
                ["bash", "-s", "--", "--no-init"],
                input=script,
                text=True,
                capture_output=True,
                env={"HOME": td, "PATH": "/usr/bin:/bin"},
                timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("omarchy plugin add https://github.com/easternvikings/fogg --enable", r.stderr)

    def test_install_sh_links_and_enables_easternvikings_fogg(self):
        import shutil
        import socket
        import subprocess
        with tempfile.TemporaryDirectory(prefix="fogg-install-") as td:
            home = os.path.join(td, "home")
            pkg_dir = os.path.join(td, "pkg-fogg")
            fake_bin = os.path.join(td, "bin")
            run_dir = os.path.join(td, "run")
            log_file = os.path.join(td, "calls.log")
            plugin_parent = os.path.join(home, ".config", "omarchy", "plugins")
            os.makedirs(pkg_dir)
            os.makedirs(fake_bin)
            os.makedirs(os.path.join(run_dir, "fogg"))
            os.makedirs(plugin_parent)
            os.makedirs(os.path.join(home, ".config", "fogg"))

            shutil.copy2(os.path.join(HERE, "install.sh"), os.path.join(pkg_dir, "install.sh"))
            with open(os.path.join(pkg_dir, "fogg"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 0\n")
            os.chmod(os.path.join(pkg_dir, "fogg"), 0o755)
            with open(os.path.join(pkg_dir, "manifest.json"), "w", encoding="utf-8") as fh:
                fh.write('{"id":"easternvikings.fogg"}\n')
            with open(os.path.join(pkg_dir, "config.toml"), "w", encoding="utf-8") as fh:
                fh.write('[model]\nprovider = "local"\n')
            with open(os.path.join(home, ".config", "fogg", "config.toml"), "w", encoding="utf-8") as fh:
                fh.write('[model]\nprovider = "local"\n')

            omarchy_stub = (
                "#!/bin/sh\n"
                f'echo "omarchy $*" >> "{log_file}"\n'
                "exit 0\n"
            )
            shell_stub = f'#!/bin/sh\necho "omarchy-shell $*" >> "{log_file}"\nexit 0\n'
            for name, body in (
                ("omarchy", omarchy_stub),
                ("omarchy-shell", shell_stub),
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
            try:
                sock.bind(os.path.join(run_dir, "fogg", "overlay.sock"))
                env = {
                    "HOME": home,
                    "XDG_CONFIG_HOME": os.path.join(home, ".config"),
                    "XDG_RUNTIME_DIR": run_dir,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                }
                r = subprocess.run(
                    [os.path.join(pkg_dir, "install.sh"), "--no-init"],
                    text=True,
                    capture_output=True,
                    env=env,
                    timeout=15,
                )
            finally:
                sock.close()

            self.assertEqual(r.returncode, 0, f"stderr:\n{r.stderr}\nstdout:\n{r.stdout}")
            self.assertTrue(os.path.lexists(os.path.join(plugin_parent, "easternvikings.fogg")))
            with open(log_file, encoding="utf-8") as fh:
                calls = fh.read()
            self.assertIn("omarchy plugin enable easternvikings.fogg", calls)
            self.assertIn("Omarchy plugin easternvikings.fogg is active", r.stdout)

    def test_dev_auto_sandbox_and_prod_package_isolation(self):
        import subprocess
        with tempfile.TemporaryDirectory(prefix="fogg-env-test-") as td:
            prod_dir = os.path.join(td, "usr-lib-fogg")
            dev_dir = os.path.join(td, "dev-checkout")
            os.makedirs(prod_dir)
            os.makedirs(dev_dir)
            with open(os.path.join(prod_dir, "fogg"), "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\n")
            base_env = {
                "XDG_RUNTIME_DIR": os.path.join(td, "run"),
                "XDG_CONFIG_HOME": os.path.join(td, "cfg"),
                "XDG_STATE_HOME": os.path.join(td, "state"),
            }

            # Running from installed prod_dir uses prod paths and unit prefix.
            p_prod = fogg.resolve_runtime_paths(prod_dir, prod_dir=prod_dir, env=base_env)
            self.assertEqual(p_prod["env"], "prod")
            self.assertFalse(p_prod["is_dev"])
            self.assertEqual(p_prod["unit_prefix"], "fogg-")
            self.assertTrue(p_prod["config_dir"].endswith("/fogg"))
            self.assertTrue(p_prod["run_dir"].endswith("/fogg"))

            # Running from dev_dir while prod_dir is installed auto-sandboxes into fogg-dev.
            p_dev = fogg.resolve_runtime_paths(dev_dir, prod_dir=prod_dir, env=base_env)
            self.assertEqual(p_dev["env"], "dev")
            self.assertTrue(p_dev["is_dev"])
            self.assertEqual(p_dev["unit_prefix"], "fogg-dev-")
            self.assertTrue(p_dev["config_dir"].endswith("/fogg-dev"))
            self.assertTrue(p_dev["state_dir"].endswith("/fogg-dev"))
            self.assertTrue(p_dev["run_dir"].endswith("/fogg-dev"))

            # Explicit FOGG_ENV overrides auto-detection in either direction.
            p_force_prod = fogg.resolve_runtime_paths(dev_dir, prod_dir=prod_dir, env={**base_env, "FOGG_ENV": "prod"})
            self.assertFalse(p_force_prod["is_dev"])
            self.assertEqual(p_force_prod["unit_prefix"], "fogg-")

            missing_prod = os.path.join(td, "not-installed")
            p_no_pkg = fogg.resolve_runtime_paths(dev_dir, prod_dir=missing_prod, env=base_env)
            self.assertFalse(p_no_pkg["is_dev"])
            p_force_dev = fogg.resolve_runtime_paths(dev_dir, prod_dir=missing_prod, env={**base_env, "FOGG_ENV": "dev"})
            self.assertTrue(p_force_dev["is_dev"])

            # Explicit FOGG_*_DIR overrides still work on top of dev sandbox.
            custom_cfg = os.path.join(td, "custom-cfg")
            p_custom = fogg.resolve_runtime_paths(
                dev_dir, prod_dir=prod_dir, env={**base_env, "FOGG_CONFIG_DIR": custom_cfg},
            )
            self.assertTrue(p_custom["is_dev"])
            self.assertEqual(p_custom["config_dir"], custom_cfg)

            # Real subprocess check: ./fogg config path auto-sandboxes into fogg-dev (or fogg-dev-<hash> in a worktree).
            sub_env = {
                **os.environ,
                **base_env,
                "FOGG_PROD_DIR": prod_dir,
            }
            for k in ("FOGG_ENV", "FOGG_CONFIG", "FOGG_CONFIG_DIR", "FOGG_STATE_DIR", "FOGG_RUNTIME_DIR", "FOGG_DEV_PROFILE"):
                sub_env.pop(k, None)
            r = subprocess.run(
                [os.path.join(HERE, "fogg"), "config", "path"],
                capture_output=True, text=True, env=sub_env, timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            expected_profile = fogg.resolve_runtime_paths(HERE, prod_dir=prod_dir, env=base_env)["profile"]
            self.assertEqual(r.stdout.strip(), os.path.join(td, "cfg", expected_profile, "config.toml"))

    def test_config_sync_worktree_dispatch_packaging_and_settings_env_formatter(self):
        import tomllib
        from ui import settings as ui_settings

        # Legacy deploy route is removed; evolve & learn remain when self_improve is enabled.
        cfg_on = {"self_improve": {"enabled": True}, "route": []}
        with mock.patch.object(fogg, "self_improve_enabled", return_value=True):
            routes = fogg.routes_of(cfg_on)
            self.assertNotIn("deploy", routes)
            self.assertIn("evolve", routes)
            self.assertIn("learn", routes)

        # Evolve prompt directs agents to dev worktree + explicit bin/install promotion.
        prompt = fogg.build_evolve_prompt(cfg_on, "add feature")
        self.assertIn("bin/install", prompt)
        self.assertIn("fogg announce", prompt)
        self.assertNotIn("fogg deploy", prompt)

        # evolve_send_to_t3 passes --worktree <branch> when targeting a git repo with worktree=True.
        with tempfile.TemporaryDirectory(prefix="fogg-wt-dispatch-") as td:
            os.makedirs(os.path.join(td, ".git"))
            with open(os.path.join(td, ".git", "HEAD"), "w", encoding="utf-8") as fh:
                fh.write("ref: refs/heads/master\n")
            self.assertEqual(fogg._git_default_branch(td), "master")
            started_argvs = []

            def fake_run(argv, **kw):
                started_argvs.append(argv)
                if "start" in argv:
                    return mock.MagicMock(returncode=0, stdout=json.dumps({"threadId": "thr-wt-1"}), stderr="")
                return mock.MagicMock(returncode=1, stdout="", stderr="")

            cfg_wt = {
                "self_improve": {
                    "enabled": True, "repo": td, "worktree": True,
                    "t3_command": ["/usr/bin/t3"], "thread_mode": "per_request",
                }
            }
            with mock.patch("subprocess.run", side_effect=fake_run):
                res = fogg.evolve_send_to_t3(cfg_wt, {"request": "Test feature", "heard": "Test feature"})
            self.assertTrue(res["ok"])
            start_cmd = next(a for a in started_argvs if "start" in a)
            self.assertIn("--worktree", start_cmd)
            self.assertEqual(start_cmd[start_cmd.index("--worktree") + 1], "master")

        # sync_config_defaults strips obsolete self_improve live/auto_promote keys and adds worktree default.
        with tempfile.TemporaryDirectory(prefix="fogg-cfg-sync-") as td:
            user_cfg = os.path.join(td, "config.toml")
            with open(user_cfg, "w", encoding="utf-8") as fh:
                fh.write(
                    '[voice]\nspeed = 1.4\n\n'
                    '[self_improve]\nenabled = true\nrepo = "/tmp/my-repo"\n'
                    'live_dir = "/tmp/live"\nlive_branch = "live"\nauto_promote = true\n'
                )
            changes = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), user_cfg)
            self.assertIn("-self_improve.live_dir", changes)
            self.assertIn("-self_improve.live_branch", changes)
            self.assertIn("-self_improve.auto_promote", changes)
            self.assertIn("self_improve.worktree", changes)
            with open(user_cfg, "rb") as fh:
                parsed = tomllib.load(fh)
            self.assertEqual(parsed["voice"]["speed"], 1.4)
            self.assertEqual(parsed["self_improve"]["repo"], "/tmp/my-repo")
            self.assertTrue(parsed["self_improve"]["worktree"])
            self.assertNotIn("live_dir", parsed["self_improve"])
            self.assertNotIn("auto_promote", parsed["self_improve"])

        # Settings UI runtime environment formatter
        fmt_prod = ui_settings.format_runtime_env_summary({
            "is_dev_sandbox": False, "install_dir": "/usr/lib/fogg", "config_dir": "/home/u/.config/fogg",
        })
        self.assertEqual(fmt_prod["badge"], "Prod")
        self.assertIn("/usr/lib/fogg", fmt_prod["subtitle"])

        fmt_dev = ui_settings.format_runtime_env_summary({
            "is_dev_sandbox": True, "install_dir": "/home/u/Work/fogg", "config_dir": "/home/u/.config/fogg-dev",
        })
        self.assertEqual(fmt_dev["badge"], "Dev Sandbox")
        self.assertIn("fogg-dev", fmt_dev["subtitle"])

        # Arch PKGBUILD & bin/install release script exist and target /usr/lib/fogg + /usr/bin/fogg.
        pkgbuild_path = os.path.join(HERE, "pkgbuild", "PKGBUILD")
        install_bin = os.path.join(HERE, "bin", "install")
        self.assertTrue(os.path.isfile(pkgbuild_path))
        self.assertTrue(os.path.isfile(install_bin))
        self.assertTrue(os.access(install_bin, os.X_OK))
        with open(pkgbuild_path, encoding="utf-8") as fh:
            pb = fh.read()
        self.assertIn("pkgname=fogg", pb)
        self.assertIn("/usr/lib/fogg", pb)
        self.assertIn("/usr/bin/fogg", pb)
        with open(install_bin, encoding="utf-8") as fh:
            inst = fh.read()
        self.assertIn("qml_fingerprint", inst)
        self.assertIn("omarchy-restart-shell", inst)

if __name__ == "__main__":
    unittest.main()
