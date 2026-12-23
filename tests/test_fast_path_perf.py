import copy
import io
import json
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _load_fogg():
    mod = sys.modules.get("fogg_test_mod")
    if mod is not None:
        return mod
    loader = importlib.machinery.SourceFileLoader("fogg_test_mod", os.path.join(HERE, "fogg"))
    spec = importlib.util.spec_from_loader("fogg_test_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["fogg_test_mod"] = mod
    loader.exec_module(mod)
    return mod


fogg = _load_fogg()


def _shipped_cfg():
    with open(os.path.join(HERE, "config.toml"), "rb") as fh:
        return tomllib.load(fh)


_FAKE_APPS = [
    {"id": "firefox.desktop", "name": "Firefox", "generic": "Web Browser", "extra": "web"},
    {"id": "obsidian.desktop", "name": "Obsidian", "generic": "Notes", "extra": "markdown"},
    {"id": "com.obsproject.Studio.desktop", "name": "OBS Studio", "generic": "Recorder", "extra": "obs"},
    {"id": "google-chrome.desktop", "name": "Google Chrome", "generic": "Web Browser", "extra": "browser"},
    {"id": "Google Maps.desktop", "name": "Google Maps", "generic": "", "extra": ""},
    {"id": "t3code.desktop", "name": "T3 Code", "generic": "", "extra": ""},
    {"id": "code.desktop", "name": "VS Code", "generic": "Code Editor", "extra": ""},
    {"id": "fogg-settings.desktop", "name": "Fogg Settings", "generic": "Voice Layer Settings", "extra": ""},
    {"id": "fogg-tutorial.desktop", "name": "Fogg Tutorial", "generic": "Voice Layer Quickstart", "extra": ""},
    {"id": "omarchy-agent-codex.desktop", "name": "Codex", "generic": "", "extra": ""},
]

_FAKE_CLIENTS = [
    {
        "address": "0x1001",
        "class": "firefox",
        "initialClass": "firefox",
        "title": "Claude Sonnet 4.5 - Dark Mode Guide - Mozilla Firefox",
        "mapped": True,
        "workspace": {"id": 1, "name": "1"},
    },
    {
        "address": "0x1002",
        "class": "com.mitchellh.ghostty",
        "initialClass": "com.mitchellh.ghostty",
        "title": "nvim main.py",
        "mapped": True,
        "workspace": {"id": 2, "name": "2"},
    },
]


_FAKE_THEMES = [
    {"slug": "tokyo-night", "name": "Tokyo Night", "norm": "tokyo night", "compact": "tokyonight"},
    {"slug": "catppuccin", "name": "Catppuccin", "norm": "catppuccin", "compact": "catppuccin"},
    {"slug": "catppuccin-latte", "name": "Catppuccin Latte", "norm": "catppuccin latte", "compact": "catppuccinlatte"},
    {"slug": "gruvbox", "name": "Gruvbox", "norm": "gruvbox", "compact": "gruvbox"},
]

_FAKE_FONTS = [
    "Adwaita Mono",
    "iA Writer Mono S",
    "JetBrainsMono Nerd Font",
    "Liberation Mono",
]


class TestFastPathPositiveMatrix(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)

    def _assert_fp(self, phrase, expected_route, expected_args, *, routes=None):
        rt = self.routes if routes is None else routes
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            got = fogg.match_local_fast_path(self.cfg, rt, phrase)
        self.assertEqual(got, [(expected_route, expected_args)], f"mismatch for {phrase!r}")
        # Every emitted (route, args) pair MUST pass resolve_args() against real config.toml!
        values, _shown = fogg.resolve_args(rt[expected_route], expected_args)
        self.assertIsInstance(values, dict)

    def test_open_app_exact_and_unambiguous_prefix(self):
        self._assert_fp("open firefox", "open_app", {"name": "Firefox"})
        self._assert_fp("launch Obsidian", "open_app", {"name": "Obsidian"})
        self._assert_fp("start obs", "open_app", {"name": "OBS Studio"})
        self._assert_fp("Hey Fogg, open VS Code", "open_app", {"name": "VS Code"})
        self._assert_fp("open t3code", "open_app", {"name": "T3 Code"})

    def test_window_routes(self):
        for phrase, action in (
            ("fullscreen", "fullscreen"),
            ("toggle fullscreen", "fullscreen"),
            ("float", "float"),
            ("float window", "float"),
            ("toggle float", "float"),
            ("close window", "close"),
            ("close this window", "close"),
        ):
            self._assert_fp(phrase, "window", {"action": action})

    def test_windows_routes(self):
        self._assert_fp("list windows", "windows", {"op": "list"})
        self._assert_fp("switch to firefox", "windows", {"op": "focus", "query": "firefox"})
        self._assert_fp("focus ghostty", "windows", {"op": "focus", "query": "ghostty"})
        self._assert_fp("switch to Obsidian", "windows", {"op": "focus", "query": "Obsidian"})
        self._assert_fp("move window to workspace 3", "windows", {"op": "move", "workspace": "3"})
        self._assert_fp("move this window to workspace five", "windows", {"op": "move", "workspace": "5"})

    def test_device_routes_and_exact_config_enums(self):
        cases = (
            ("brightness up", {"control": "brightness", "action": "up"}),
            ("brighter", {"control": "brightness", "action": "up"}),
            ("brightness down", {"control": "brightness", "action": "down"}),
            ("dimmer", {"control": "brightness", "action": "down"}),
            ("brightness 50%", {"control": "brightness", "action": "set", "target": "50%"}),
            ("Fogg, set brightness to 75%", {"control": "brightness", "action": "set", "target": "75%"}),
            ("mute mic", {"control": "mic", "action": "off"}),
            ("mute microphone", {"control": "mic", "action": "off"}),
            ("unmute mic", {"control": "mic", "action": "on"}),
            ("unmute microphone", {"control": "mic", "action": "on"}),
            ("toggle mic", {"control": "mic", "action": "toggle"}),
            ("do not disturb on", {"control": "dnd", "action": "on"}),
            ("do not disturb off", {"control": "dnd", "action": "off"}),
            ("do not disturb toggle", {"control": "dnd", "action": "toggle"}),
            ("dismiss notifications", {"control": "dnd", "action": "dismiss"}),
            ("bluetooth on", {"control": "bluetooth", "action": "on"}),
            ("bluetooth off", {"control": "bluetooth", "action": "off"}),
            ("switch audio", {"control": "audio_output", "action": "switch"}),
            ("switch to headphones", {"control": "audio_output", "action": "switch", "target": "headphones"}),
            ("switch to speakers", {"control": "audio_output", "action": "switch", "target": "speakers"}),
            ("open settings", {"control": "settings", "action": "panel"}),
            ("open chat history", {"control": "history", "action": "panel"}),
            ("open wifi panel", {"control": "network", "action": "panel"}),
            ("open bluetooth panel", {"control": "bluetooth", "action": "panel"}),
            ("open audio panel", {"control": "audio_output", "action": "panel"}),
            ("open power panel", {"control": "power", "action": "panel"}),
        )
        for phrase, expected in cases:
            self._assert_fp(phrase, "device", expected)

    def test_nightlight_and_screenshot(self):
        self._assert_fp("night light", "nightlight", {"state": "toggle"})
        self._assert_fp("toggle night light", "nightlight", {"state": "toggle"})
        self._assert_fp("night light on", "nightlight", {"state": "on"})
        self._assert_fp("night light off", "nightlight", {"state": "off"})
        self._assert_fp("screenshot", "screenshot", {"what": "smart"})
        self._assert_fp("take a screenshot", "screenshot", {"what": "smart"})
        self._assert_fp("fullscreen screenshot", "screenshot", {"what": "fullscreen"})
        self._assert_fp("region screenshot", "screenshot", {"what": "region"})

    def test_timer_notes_and_pre_stripped_payloads(self):
        self._assert_fp("set a timer for 5 minutes", "timer", {"op": "start", "duration": "5 minutes"})
        self._assert_fp("set timer for 1.5 minutes for tea", "timer", {"op": "start", "duration": "1.5 minutes", "label": "tea"})
        self._assert_fp("set a timer for 30s for check 10.0.0.42", "timer", {"op": "start", "duration": "30s", "label": "check 10.0.0.42"})
        self._assert_fp("5 minute timer", "timer", {"op": "start", "duration": "5 minute"})
        self._assert_fp("30s timer", "timer", {"op": "start", "duration": "30s"})
        self._assert_fp("cancel timer", "timer", {"op": "cancel"})
        self._assert_fp("stop timer", "timer", {"op": "cancel"})
        self._assert_fp("timer status", "timer", {"op": "status"})

        # Pre-stripped payload preserves IP dots, %, contractions, and casing (up to 14 words).
        self._assert_fp(
            "Hey Fogg, note server IP is 10.0.0.42 at 50% load!",
            "notes",
            {"op": "add", "text": "server IP is 10.0.0.42 at 50% load"},
        )
        self._assert_fp(
            "take a note don't deploy to 10.0.0.42 until smoke tests pass.",
            "notes",
            {"op": "add", "text": "don't deploy to 10.0.0.42 until smoke tests pass"},
        )
        self._assert_fp("list notes", "notes", {"op": "list"})
        self._assert_fp("read notes", "notes", {"op": "list"})
        self._assert_fp("delete last note", "notes", {"op": "delete", "query": "last"})

    def test_task_stay_talkback_wake_word_clipboard_model(self):
        self._assert_fp("list tasks", "task", {"op": "list"})
        self._assert_fp("running tasks", "task", {"op": "list"})
        self._assert_fp("task status", "task", {"op": "list"})
        self._assert_fp("cancel task 1", "task", {"op": "cancel", "target": "1"})
        self._assert_fp("stop task all", "task", {"op": "cancel", "target": "all"})
        self._assert_fp("switch to task 2", "task", {"op": "focus", "target": "2"})
        self._assert_fp("open task 1 in t3", "task", {"op": "open", "target": "1"})

        self._assert_fp("stay with me", "stay", {"state": "on"})
        self._assert_fp("that's all", "stay", {"state": "off"})
        self._assert_fp("Hey Fogg, that’s all.", "stay", {"state": "off"})
        self._assert_fp("talkback on", "talkback", {"state": "on"})
        self._assert_fp("talkback off", "talkback", {"state": "off"})
        self._assert_fp("wake word on", "wake_word", {"state": "on"})
        self._assert_fp("wake word off", "wake_word", {"state": "off"})
        self._assert_fp("copy that", "clipboard", {"mode": "copy", "source": "last_reply"})
        self._assert_fp("copy last reply", "clipboard", {"mode": "copy", "source": "last_reply"})
        self._assert_fp("copy what i said", "clipboard", {"mode": "copy", "source": "last_heard"})

        self._assert_fp("use haiku", "model", {"op": "switch", "model": "haiku"})
        self._assert_fp("use sonnet", "model", {"op": "switch", "model": "sonnet"})
        self._assert_fp("use opus", "model", {"op": "switch", "model": "opus"})
        self._assert_fp("use flash", "model", {"op": "switch", "model": "flash"})
        self._assert_fp("use codex", "model", {"op": "switch", "provider": "codex"})
        self._assert_fp("use local", "model", {"op": "switch", "provider": "local"})

    def test_native_omarchy_desktop_fast_path(self):
        cases = (
            ("switch theme to Tokyo Night", {"target": "theme", "op": "set", "value": "tokyo-night"}),
            ("switch omarchy theme to catppuccin-latte", {"target": "theme", "op": "set", "value": "catppuccin-latte"}),
            ("change desktop theme to Tokyo", {"target": "theme", "op": "set", "value": "tokyo-night"}),
            ("switch system theme to gruvbox", {"target": "theme", "op": "set", "value": "gruvbox"}),
            ("next theme", {"target": "theme", "op": "next"}),
            ("random theme", {"target": "theme", "op": "random"}),
            ("undo theme", {"target": "theme", "op": "undo"}),
            ("previous theme", {"target": "theme", "op": "undo"}),
            ("list themes", {"target": "theme", "op": "list"}),
            ("change desktop wallpaper", {"target": "wallpaper", "op": "next"}),
            ("next wallpaper", {"target": "wallpaper", "op": "next"}),
            ("move top bar to bottom", {"target": "bar", "op": "position", "value": "bottom"}),
            ("move status bar to top", {"target": "bar", "op": "position", "value": "top"}),
            ("hide the waybar", {"target": "bar", "op": "hide"}),
            ("toggle status bar", {"target": "bar", "op": "toggle"}),
            ("show omarchy bar", {"target": "bar", "op": "show"}),
            ("make top bar glassy", {"target": "bar", "op": "background", "value": "glassy"}),
            ("set desktop font to JetBrains Mono", {"target": "font", "op": "set", "value": "JetBrainsMono Nerd Font"}),
            ("set system font to Adwaita Mono", {"target": "font", "op": "set", "value": "Adwaita Mono"}),
            ("toggle animations", {"target": "animations", "op": "toggle"}),
            ("turn off hyprland animations", {"target": "animations", "op": "off"}),
            ("stay awake", {"target": "idle", "op": "on"}),
            ("allow idle", {"target": "idle", "op": "off"}),
            ("toggle screensaver", {"target": "screensaver", "op": "toggle"}),
            ("disable touchpad", {"target": "touchpad", "op": "off"}),
        )
        for phrase, expected_args in cases:
            self._assert_fp(phrase, "desktop", expected_args)

        # Disabled when `desktop` route is absent.
        no_desktop = {k: v for k, v in self.routes.items() if k != "desktop"}
        self.assertIsNone(fogg.match_local_fast_path(self.cfg, no_desktop, "move top bar to bottom"))

        # Unknown theme/font names must NOT fast-path (defer cleanly to LLM).
        with mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, "switch theme to nonexistent"))
            self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, "set desktop font to Comic Sans"))

    def test_overlay_style_voice_fast_path(self):
        cases = (
            ("use nestled cradle", {"op": "set", "style": "cradle"}),
            ("switch to nestle cradle", {"op": "set", "style": "cradle"}),
            ("nestled cradle", {"op": "set", "style": "cradle"}),
            ("use fog ribbon", {"op": "set", "style": "fog"}),
            ("fog ribbon", {"op": "set", "style": "fog"}),
            ("use fog ribbon for dictation", {"op": "set", "style": "fog", "target": "dictation"}),
            ("use fog for dictation", {"op": "set", "style": "fog", "target": "dictation"}),
            ("dictation style fog", {"op": "set", "style": "fog", "target": "dictation"}),
            ("use cradle", {"op": "set", "style": "cradle"}),
            ("use silk ribbon", {"op": "set", "style": "silk"}),
            ("switch to silk ribbon", {"op": "set", "style": "silk"}),
            ("silk ribbon", {"op": "set", "style": "silk"}),
            ("switch overlay to silk", {"op": "set", "style": "silk"}),
            ("change design to silk ribbon", {"op": "set", "style": "silk"}),
            ("set overlay style to orb", {"op": "set", "style": "orb"}),
            ("use original orb", {"op": "set", "style": "orb"}),
            ("switch to classic orb", {"op": "set", "style": "orb"}),
            ("original orb", {"op": "set", "style": "orb"}),
            ("next overlay style", {"op": "next"}),
            ("change overlay design", {"op": "next"}),
            ("previous overlay style", {"op": "prev"}),
            ("list overlay styles", {"op": "list"}),
            ("overlay styles", {"op": "list"}),
            ("dictation style silk", {"op": "set", "style": "silk", "target": "dictation"}),
            ("set dictation design to silk ribbon", {"op": "set", "style": "silk", "target": "dictation"}),
            ("use silk for dictation", {"op": "set", "style": "silk", "target": "dictation"}),
            ("change dictation style to orb", {"op": "set", "style": "orb", "target": "dictation"}),
            ("dictation style same as overlay", {"op": "set", "style": "same", "target": "dictation"}),
            ("dictation style", {"op": "list", "target": "dictation"}),
        )
        for phrase, expected_args in cases:
            got = fogg.match_local_fast_path(self.cfg, self.routes, phrase)
            self.assertEqual(got, [("overlay_style", expected_args)], f"mismatch for {phrase!r}")
            values, _shown = fogg.resolve_args(fogg._overlay_style_route_spec(), expected_args)
            self.assertIsInstance(values, dict)

        # Bare ambiguous coding words must NOT hijack overlay style.
        for neg in ("change style", "use silk", "use orb", "ribbon", "set style to bold", "switch overlay to neon"):
            self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, neg), f"false positive for {neg!r}")

    def test_route_presence_gating(self):
        # Removing a route from `routes` disables its fast-path cleanly.
        minimal = {"answer": self.routes["answer"]}
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS):
            for phrase in ("fullscreen", "open firefox", "brightness up", "night light", "screenshot", "note hello"):
                self.assertIsNone(fogg.match_local_fast_path(self.cfg, minimal, phrase))


class TestFastPathNegativesSafetyAndDecide(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)

    def test_adversarial_negative_matrix_never_false_positives(self):
        negatives = (
            # Open questions & non-allowlisted question heads
            "fullscreen?",
            "what is a closure?",
            "how do I fix this CSS gap?",
            "can you explain why the build failed?",
            "what's the volume of a sphere?",
            "do I have any timers",
            "should I close this window",
            "how do I change the theme",
            "where is my note",
            # Unsafe / non-chainable conjunctions & multi-clause
            "lock screen and open firefox",
            "close window and mute",
            "mute and write a haiku",
            "fullscreen then close window",
            "brightness up or down",
            "mute mic if talking",
            "note buy milk and eggs",
            "mute and volume up and pause",
            # open_app exclusions & ambiguous prefixes
            "open tutorial",
            "open a new tab",
            "open this file",
            "open google",
            "open nonexistentapp",
            "launch settings",
            # Weather future/forecast/advice exclusions
            "forecast for tomorrow",
            "will it rain next week",
            "do I need an umbrella",
            "weather this weekend",
            "hourly weather in Oslo",
            # Local search exclusions (must NOT hijack web_search)
            "search in repo for foo",
            "search in files for bar",
            "search for config in this repo",
            "search my notes for milk",
            # windows non-matching / ambiguous (must NOT hijack arbitrary words in window titles!)
            "switch to dark mode",
            "switch to sonnet",
            "switch to main",
            "focus main",
            "focus on the bug",
            "move window to workspace 11",
            # timer invalid durations
            "set a timer for pasta",
            "set a timer for 5",
            "set a timer for 999 hours",
            "pasta timer",
            # brightness out-of-range
            "brightness 0%",
            "brightness 250%",
            # Bare CSS / coding terms MUST NOT hit desktop controls!
            "make the border rounded",
            "increase the gap",
            "decrease the gap",
            "set border radius to 8",
            "change the opacity to 0.5",
            "add blur to the card",
            "set font to monospace",
            "change font size to 14",
            "hide the sidebar",
            "move the navbar to bottom",
            "toggle bar",
            "change theme to dark in vscode",
            "change theme to dark of site",
            "round the corners",
            # Remarks / word cap exceeded
            "note",
            "take a note",
            "copy this code snippet",
            "use python",
            "this is way too many words for a normal fast path command",
            "note " + " ".join(f"w{i}" for i in range(15)),
        )
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            for phrase in negatives:
                hit = fogg.match_local_fast_path(self.cfg, self.routes, phrase)
                self.assertIsNone(hit, f"FALSE POSITIVE on {phrase!r}: {hit!r}")

    def test_window_close_and_lock_still_enforce_confirmation(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            with mock.patch.multiple(
                fogg,
                RUN=run_dir,
                STATE_DIR=state_dir,
                LOG=os.path.join(state_dir, "log.jsonl"),
                overlay=mock.MagicMock(),
                model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
            ):
                res = fogg.handle(
                    self.cfg,
                    "close window",
                    dry=True,
                    window={"class": "firefox", "title": "Docs"},
                )
        self.assertTrue(res["fast_path"])
        self.assertEqual(res["model_ms"], 0)
        self.assertEqual(len(res["did"]), 1)
        self.assertEqual(res["did"][0]["route"], "window")
        self.assertEqual(res["did"][0]["args"], {"action": "close"})
        self.assertTrue(res["did"][0].get("needs_confirmation"))
        self.assertIn("yes", res["did"][0].get("confirm_prompt", "").lower())

        # `lock` is also still guarded by classify_risky_action().
        lock_risk = fogg.classify_risky_action(self.cfg, self.routes["lock"], {}, "lock computer")
        self.assertIsNotNone(lock_risk)
        self.assertEqual(lock_risk["reason"], "route:lock")

    def test_decide_skip_fast_path_bypasses_local_matcher(self):
        fake_client = mock.MagicMock()
        fake_client.provider = "claude"
        fake_client.route.return_value = (
            '{"route":"answer","args":{"text":"Handled by LLM."}}',
            {"provider": "claude", "model": "opus"},
        )
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir), \
                 mock.patch.object(fogg, "model_client", return_value=fake_client):
                # Default skip_fast_path=False hits fast-path and skips LLM.
                calls_fp, facts_fp = fogg.decide(self.cfg, self.routes, "move top bar to bottom", {})
                self.assertEqual(calls_fp, [("desktop", {"target": "bar", "op": "position", "value": "bottom"})])
                self.assertTrue(facts_fp["fast_path"])
                fake_client.route.assert_not_called()

                # skip_fast_path=True bypasses match_local_fast_path() and goes to LLM router.
                calls_llm, facts_llm = fogg.decide(
                    self.cfg, self.routes, "move top bar to bottom", {}, skip_fast_path=True
                )
                self.assertEqual(calls_llm, [("answer", {"text": "Handled by LLM."})])
                self.assertFalse(facts_llm.get("fast_path", False))
                fake_client.route.assert_called_once()

    def test_fast_path_never_imports_onboarding_wizard_and_stays_sub_millisecond(self):
        sys.modules.pop("ui.onboarding_wizard", None)
        samples = [
            "fullscreen", "brightness 50%", "mute mic", "do not disturb on",
            "night light", "screenshot", "5 minute timer", "note server is 10.0.0.42",
            "list tasks", "stay with me", "that's all", "copy that", "use haiku",
            "next theme", "move top bar to bottom", "hide the top bar",
            "make the border rounded", "increase the gap", "what time is it?",
        ]
        times_ms = []
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            for phrase in samples * 3:
                t0 = time.perf_counter()
                fogg.match_local_fast_path(self.cfg, self.routes, phrase)
                times_ms.append((time.perf_counter() - t0) * 1000.0)
        self.assertNotIn("ui.onboarding_wizard", sys.modules)
        times_ms.sort()
        p95 = times_ms[int(len(times_ms) * 0.95)]
        self.assertLess(p95, 5.0, f"fast-path p95 too slow: {p95:.2f}ms")


class TestPromptDietAndConfigDefaults(unittest.TestCase):
    def test_shipped_config_stays_on_opus_and_updates_latch_defaults(self):
        cfg = _shipped_cfg()
        self.assertEqual(cfg["model"]["provider"], "claude")
        self.assertEqual(cfg["model"]["claude"]["model"], "opus")
        self.assertEqual(cfg["keys"]["latch_grace_s"], 0.8)
        self.assertEqual(cfg["keys"]["latch_gather_s"], 1.2)

    def test_prompt_diet_size_app_omission_core_rules_and_static_prefix_invariance(self):
        cfg = _shipped_cfg()
        routes = fogg.routes_of(cfg)

        sentinel_apps = [{"name": "ZzzUniqueAppSentinel", "generic": "CustomWidget", "id": "zzz.desktop"}]
        with mock.patch.object(fogg, "desktop_apps", return_value=sentinel_apps):
            prompt1 = fogg.instructions(cfg, routes)
            prompt2 = fogg.instructions(cfg, routes)

        # Static prefix strictly byte-identical across turns.
        self.assertEqual(prompt1, prompt2)
        # Shipped KISS router prompt stays compact (<= 4,500 chars) and groups routes to 15.
        self.assertLessEqual(len(prompt1), 4500, f"instructions() too large: {len(prompt1)} chars")
        self.assertEqual(len(fogg._build_prompt_routes(routes)), 15)
        # Shipped KISS harness prompt also stays compact (<= 2,800 chars).
        harness_p = fogg._harness_system_prompt(cfg)
        self.assertLessEqual(len(harness_p), 2800, f"_harness_system_prompt() too large: {len(harness_p)} chars")
        # Apps are NOT injected by instructions(), while direct route_menu(routes, apps) still renders them.
        self.assertNotIn("ZzzUniqueAppSentinel", prompt1)
        direct_menu = fogg.route_menu(routes, sentinel_apps)
        self.assertIn("ZzzUniqueAppSentinel (CustomWidget)", direct_menu)
        # All CORE_BEHAVIOR_RULES remain verbatim.
        for rule in fogg.CORE_BEHAVIOR_RULES:
            self.assertIn(rule, prompt1)

    def test_kiss_grouped_route_expansion_and_custom_route_passthrough(self):
        cfg = _shipped_cfg()
        routes = fogg.routes_of(cfg)

        cases = [
            # open group
            ('{"route":"open","args":{"kind":"app","target":"Firefox"}}', [("open_app", {"name": "Firefox"})]),
            ('{"route":"open","args":{"kind":"folder","target":"Downloads"}}', [("open_folder", {"path": "Downloads"})]),
            ('{"route":"open","args":{"kind":"url","target":"https://example.com"}}', [("open_url", {"url": "https://example.com"})]),
            ('{"route":"open","args":{"kind":"search","target":"rust borrow checker"}}', [("web_search", {"query": "rust borrow checker"})]),
            ('{"route":"open","args":{"kind":"terminal","target":"htop"}}', [("terminal", {"command": "htop"})]),
            # media group (playback + volume + legacy flat pass-through)
            ('{"route":"media","args":{"op":"next"}}', [("media", {"action": "next"})]),
            ('{"route":"media","args":{"op":"prev"}}', [("media", {"action": "previous"})]),
            ('{"route":"media","args":{"op":"vol_set","value":"40"}}', [("volume", {"change": "set", "value": "40"})]),
            ('{"route":"media","args":{"op":"mute"}}', [("volume", {"change": "mute"})]),
            ('{"route":"media","args":{"action":"play_pause"}}', [("media", {"action": "play_pause"})]),
            # window group (workspace + focused window + Hyprland windows)
            ('{"route":"window","args":{"op":"workspace","workspace":3}}', [("workspace", {"number": 3})]),
            ('{"route":"window","args":{"op":"close"}}', [("window", {"action": "close"})]),
            ('{"route":"window","args":{"op":"fullscreen"}}', [("window", {"action": "fullscreen"})]),
            ('{"route":"window","args":{"op":"focus","target":"Spotify"}}', [("windows", {"op": "focus", "query": "Spotify"})]),
            ('{"route":"window","args":{"op":"move","target":"Firefox","workspace":2}}', [("windows", {"op": "move", "query": "Firefox", "workspace": 2})]),
            # desktop group (desktop + device + nightlight + lock + screenshot)
            ('{"route":"desktop","args":{"target":"lock"}}', [("lock", {})]),
            ('{"route":"desktop","args":{"target":"nightlight","op":"on"}}', [("nightlight", {"state": "on"})]),
            ('{"route":"desktop","args":{"target":"screenshot","op":"region"}}', [("screenshot", {"what": "region"})]),
            ('{"route":"desktop","args":{"target":"bluetooth","op":"panel"}}', [("device", {"control": "bluetooth", "action": "panel"})]),
            ('{"route":"desktop","args":{"target":"theme","op":"set","value":"catppuccin"}}', [("desktop", {"target": "theme", "op": "set", "value": "catppuccin"})]),
            # remind group (timer + reminder + watch + notes)
            ('{"route":"remind","args":{"kind":"timer","op":"start","duration":"5m","text":"tea"}}', [("timer", {"op": "start", "duration": "5m", "label": "tea"})]),
            ('{"route":"remind","args":{"kind":"reminder","duration":"10m","text":"stretch"}}', [("reminder", {"minutes": "10", "message": "stretch"})]),
            ('{"route":"remind","args":{"kind":"watch","target":":3000"}}', [("watch", {"op": "start", "kind": "port", "target": "3000"})]),
            ('{"route":"remind","args":{"kind":"note","op":"add","text":"buy milk","tag":"home"}}', [("notes", {"op": "add", "text": "buy milk", "tag": "home"})]),
            # fogg settings group
            ('{"route":"fogg","args":{"setting":"voice","op":"speed","value":"faster"}}', [("voice", {"speed": "faster"})]),
            ('{"route":"fogg","args":{"setting":"wake_word","op":"on"}}', [("wake_word", {"state": "on"})]),
            ('{"route":"fogg","args":{"setting":"model","op":"switch","value":"harness claude sonnet"}}', [("model", {"op": "switch", "target": "harness", "provider": "claude", "model": "sonnet"})]),
            ('{"route":"fogg","args":{"setting":"music_player","op":"set","value":"spotify"}}', [("music_player", {"op": "set", "player": "spotify"})]),
            ('{"route":"fogg","args":{"setting":"memory","op":"search","value":"pipewire"}}', [("memory", {"op": "search", "query": "pipewire"})]),
            ('{"route":"fogg","args":{"setting":"setup_wizard","op":"open"}}', [("setup_wizard", {"command": "open"})]),
            # legacy flat routes remain accepted
            ('{"route":"volume","args":{"change":"up"}}', [("volume", {"change": "up"})]),
            ('{"route":"lock"}', [("lock", {})]),
        ]
        for raw_json, expected in cases:
            got = fogg.parse_reply(raw_json, routes)
            self.assertEqual(got, expected, f"Failed for {raw_json}")

        # Safety confirmation rules still match expanded grouped routes (lock, window:close, desktop:idle).
        lock_call = fogg.parse_reply('{"route":"desktop","args":{"target":"lock"}}', routes)[0]
        self.assertTrue(fogg.classify_risky_action(cfg, routes[lock_call[0]], lock_call[1], "lock screen"))
        close_call = fogg.parse_reply('{"route":"window","args":{"op":"close"}}', routes)[0]
        self.assertTrue(fogg.classify_risky_action(cfg, routes[close_call[0]], close_call[1], "close window"))
        idle_call = fogg.parse_reply('{"route":"desktop","args":{"target":"idle","op":"on"}}', routes)[0]
        self.assertTrue(fogg.classify_risky_action(cfg, routes[idle_call[0]], idle_call[1], "stay awake on"))

        # Custom routes from routes.d/*.toml pass through into instructions() untouched.
        custom_routes = {**routes, "deploy_blog": {"name": "deploy_blog", "description": "Deploy blog", "args": {"env": "prod"}}}
        custom_prompt = fogg.instructions(cfg, custom_routes)
        self.assertIn("- deploy_blog(", custom_prompt)

    def test_compact_formatting_shrinks_legacy_bloated_configs_without_mutating_routes(self):
        cfg = _shipped_cfg()
        routes = fogg.routes_of(cfg)
        # Snapshot alias count before instructions().
        orig_task_map = dict(routes["task"]["args"]["op"]["map"])
        bloated = {
            k: {
                **v,
                "description": str(v.get("description") or "")
                + " Legacy verbose explanation repeating usage examples and extra guidance." * 3,
            }
            for k, v in routes.items()
        }
        raw_len = len(fogg.route_menu(bloated, []))
        compact_prompt = fogg.instructions(cfg, bloated)
        self.assertLess(len(compact_prompt), raw_len)
        # Live routes dict is never mutated: resolve_args still accepts enum aliases like "stop"/"status".
        self.assertEqual(routes["task"]["args"]["op"]["map"], orig_task_map)
        vals, _ = fogg.resolve_args(routes["task"], {"op": "stop", "target": "1"})
        self.assertEqual(vals["op"], "cancel")


class TestDynamicUserFoldersAndOpenFolder(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        self.xdg_cfg = os.path.join(self.home, ".config")
        self.ext_dir = os.path.join(self.tmp.name, "external", "Screen Clips")
        for d in (
            os.path.join(self.home, "Downloads"),
            os.path.join(self.home, "Vaizdo įrašai"),
            os.path.join(self.home, "Pictures", "Screenshots"),
            os.path.join(self.home, "Documents", "Obsidian Vault"),
            os.path.join(self.home, "Work", "fogg"),
            os.path.join(self.home, "Work", "pola"),
            os.path.join(self.home, "models", "pola"),
            os.path.join(self.home, "Work", "node_modules"),
            os.path.join(self.home, ".secret"),
            os.path.join(self.xdg_cfg, "gtk-3.0"),
            self.ext_dir,
        ):
            os.makedirs(d, exist_ok=True)
        with open(os.path.join(self.xdg_cfg, "user-dirs.dirs"), "w", encoding="utf-8") as fh:
            fh.write(
                'XDG_DESKTOP_DIR="$HOME/"\n'
                'XDG_DOWNLOAD_DIR="$HOME/Downloads"\n'
                'XDG_VIDEOS_DIR="$HOME/Vaizdo įrašai"\n'
                'XDG_PICTURES_DIR="$HOME/Pictures"\n'
                'XDG_DOCUMENTS_DIR="$HOME/Documents"\n'
            )
        with open(os.path.join(self.xdg_cfg, "gtk-3.0", "bookmarks"), "w", encoding="utf-8") as fh:
            fh.write(f"file://{self.ext_dir.replace(' ', '%20')} My Clips\n")
        self._env = mock.patch.dict(os.environ, {"HOME": self.home, "XDG_CONFIG_HOME": self.xdg_cfg})
        self._env.start()
        self.addCleanup(self._env.stop)
        fogg._USER_FOLDERS_CACHE.update(key=None, top_dirs=(), folders=None)

    def test_user_folders_discovers_xdg_locale_bookmarks_home_and_invalidates_cache(self):
        folders = fogg.user_folders()
        by_path = {f["path"]: f for f in folders}
        self.assertIn(self.home, by_path)
        self.assertIn(os.path.join(self.home, "Vaizdo įrašai"), by_path)
        self.assertIn(os.path.join(self.home, "Downloads"), by_path)
        self.assertIn(os.path.join(self.home, "Work", "fogg"), by_path)
        self.assertIn(os.path.join(self.home, "Pictures", "Screenshots"), by_path)
        self.assertIn(self.ext_dir, by_path)
        # Hidden dirs and noisy build dirs are skipped.
        self.assertNotIn(os.path.join(self.home, ".secret"), by_path)
        self.assertNotIn(os.path.join(self.home, "Work", "node_modules"), by_path)
        # Disabled XDG_DESKTOP_DIR="$HOME/" must NOT alias "desktop" to $HOME.
        self.assertNotIn("desktop", by_path[self.home]["aliases"])
        # Localized XDG dir carries both its actual name and XDG role aliases.
        v_entry = by_path[os.path.join(self.home, "Vaizdo įrašai")]
        self.assertIn("vaizdo įrašai", v_entry["aliases"])
        self.assertIn("videos", v_entry["aliases"])
        self.assertIn("video", v_entry["aliases"])
        # Bookmark custom label is preserved.
        self.assertIn("my clips", by_path[self.ext_dir]["aliases"])

        # Adding a brand-new folder in $HOME invalidates the stat cache automatically.
        new_dir = os.path.join(self.home, "Podcasts")
        os.makedirs(new_dir)
        os.utime(self.home, (time.time() + 2, time.time() + 2))
        refreshed = {f["path"]: f for f in fogg.user_folders()}
        self.assertIn(new_dir, refreshed)

    def test_fast_path_folder_matching_precedence_and_negatives(self):
        videos_p = os.path.join(self.home, "Vaizdo įrašai")
        downloads_p = os.path.join(self.home, "Downloads")
        work_p = os.path.join(self.home, "Work")
        fogg_p = os.path.join(self.home, "Work", "fogg")
        shots_p = os.path.join(self.home, "Pictures", "Screenshots")
        vault_p = os.path.join(self.home, "Documents", "Obsidian Vault")

        positives = (
            ("Open the videos folder.", videos_p),
            ("Hey Fogg, open my video folder", videos_p),
            ("open vaizdo įrašai folder", videos_p),
            ("open folder downloads", downloads_p),
            ("go to the downloads directory", downloads_p),
            ("show me the screenshots folder", shots_p),
            ("open screenshot folder", shots_p),
            ("open the fogg folder", fogg_p),
            ("open obsidian vault folder", vault_p),
            ("open my clips folder", self.ext_dir),
            ("open home folder", self.home),
            ("open current folder", "current"),
            ("open this folder", "current"),
            ("open ~/Downloads", downloads_p),
            ("open ~/downloads", downloads_p),
            ("open ~", self.home),
            # Bare top-level/XDG/bookmark names (when no desktop app matches).
            ("open videos", videos_p),
            ("open the videos", videos_p),
            ("open my downloads", downloads_p),
            ("open work", work_p),
            ("open work/fogg", fogg_p),
        )
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS):
            for phrase, expected_path in positives:
                hit = fogg.match_local_fast_path(self.cfg, self.routes, phrase)
                self.assertEqual(hit, [("open_folder", {"path": expected_path})], f"failed for {phrase!r}")

            # Desktop apps still win on bare `open <app>` even when a folder has a similar name.
            self.assertEqual(
                fogg.match_local_fast_path(self.cfg, self.routes, "open obsidian"),
                [("open_app", {"name": "Obsidian"})],
            )

            # Explicit URLs hit open_url (not open_folder).
            self.assertEqual(
                fogg.match_local_fast_path(self.cfg, self.routes, "open https://example.com"),
                [("open_url", {"url": "https://example.com"})],
            )

            # Ambiguous depth-2 (`pola` in both Work and models), bare depth-2 (`open fogg`),
            # bare `open home`, unknown folders, and excluded phrases must NOT fast-path.
            for neg in (
                "open the pola folder",
                "open fogg",
                "open home",
                "open the nonexistent folder",
                "open tutorial",
                "open this file",
            ):
                self.assertIsNone(
                    fogg.match_local_fast_path(self.cfg, self.routes, neg),
                    f"unexpected fast-path match for {neg!r}",
                )

    def test_open_folder_command_mimeapps_and_fallbacks(self):
        fake_mime = os.path.join(self.xdg_cfg, "mimeapps.list")
        with open(fake_mime, "w", encoding="utf-8") as fh:
            fh.write("[Default Applications]\ninode/directory=folio.desktop\n")
        fake_apps = [{"id": "folio.desktop", "name": "Files", "generic": "File Manager", "extra": ""}]
        with mock.patch.object(fogg, "desktop_apps", return_value=fake_apps), \
             mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("uwsm-app", "folio") else None):
            cmd = fogg.open_folder_command(self.home)
        self.assertEqual(cmd, ["uwsm-app", "--", "folio.desktop", self.home])

        # Without uwsm-app, falls back cleanly to xdg-open.
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None):
            self.assertEqual(fogg.open_folder_command(self.home), ["xdg-open", self.home])

    def test_handle_open_folder_fast_path_legacy_routes_question_and_harness_prompt(self):
        videos_p = os.path.join(self.home, "Vaizdo įrašai")
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            with mock.patch.multiple(
                fogg,
                RUN=run_dir,
                STATE_DIR=state_dir,
                LOG=os.path.join(state_dir, "log.jsonl"),
                overlay=mock.MagicMock(),
                model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
            ), mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
                 mock.patch.object(fogg, "open_folder_command", return_value=["uwsm-app", "--", "folio.desktop", videos_p]):
                res = fogg.handle(self.cfg, "Open the videos folder.", dry=True, window={"class": "foot", "title": "~"})
                # Privacy default: question() MUST NOT leak local folder or bookmark names
                # to the model unless `[model] send_folder_names = true` is explicitly opted in.
                q_default = fogg.question("what time is it?", {"class": "foot", "title": "~"}, cfg=self.cfg)
                q_none_cfg = fogg.question("can you open my stuff?", {"class": "foot", "title": "~"}, cfg=None)
                q_legacy = fogg.question("what time is it?", {"class": "foot", "title": "~"}, cfg={"model": {"provider": "claude"}})
                opt_in_cfg = {**self.cfg, "model": {**self.cfg.get("model", {}), "send_folder_names": True}}
                q_opt_in = fogg.question("can you open my stuff?", {"class": "foot", "title": "~"}, cfg=opt_in_cfg)
            self.assertTrue(res["fast_path"])
            self.assertEqual(res["model_ms"], 0)
            self.assertEqual(res["did"][0]["route"], "open_folder")
            self.assertEqual(res["did"][0]["command"], ["uwsm-app", "--", "folio.desktop", videos_p])
            self.assertTrue(res["did"][0]["silent"])
            self.assertFalse(self.cfg["model"].get("send_folder_names", True))
            self.assertIn(("model", "send_folder_names"), fogg.SETTING_RULES)
            for q_off in (q_default, q_none_cfg, q_legacy):
                self.assertNotIn("User folders:", q_off)
                self.assertNotIn("Vaizdo įrašai", q_off)
                self.assertNotIn("My Clips", q_off)
            self.assertIn("User folders:", q_opt_in)
            self.assertIn("Vaizdo įrašai", q_opt_in)
            self.assertIn("My Clips", q_opt_in)

            # End-to-end decide(): unrelated model-routed requests send zero folder/bookmark names by default.
            seen_prompts = []
            fake_client = mock.MagicMock()
            fake_client.provider = "claude"
            def _fake_route(sys_p, user_p, **kw):
                seen_prompts.append((sys_p, user_p))
                return '{"route":"answer","args":{"text":"Hi."}}', {"provider": "claude", "model": "opus"}
            fake_client.route.side_effect = _fake_route
            with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir), \
                 mock.patch.object(fogg, "model_client", return_value=fake_client):
                fogg.decide(self.cfg, self.routes, "tell me a joke", {"class": "foot", "title": "~"})
                fogg.decide(opt_in_cfg, self.routes, "can you open my recordings folder", {"class": "foot", "title": "~"})
            self.assertEqual(len(seen_prompts), 2)
            self.assertNotIn("User folders:", seen_prompts[0][1])
            self.assertNotIn("Vaizdo įrašai", seen_prompts[0][1])
            self.assertNotIn("My Clips", seen_prompts[0][1])
            self.assertIn("User folders:", seen_prompts[1][1])
            self.assertIn("Vaizdo įrašai", seen_prompts[1][1])
            self.assertIn("My Clips", seen_prompts[1][1])

            # Strict boolean opt-in: quoted strings (e.g. `send_folder_names = "false"`, `"true"`)
            # and non-bool truthy values loaded from manually edited TOML MUST NOT send folder names.
            with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir):
                for bad_raw in ("false", "true", "no", "0", 1, ["true"], None):
                    bad_cfg = {**self.cfg, "model": {**self.cfg.get("model", {}), "send_folder_names": bad_raw}}
                    self.assertFalse(fogg._send_folder_names_enabled(bad_cfg), f"must reject {bad_raw!r}")
                    q_bad = fogg.question("what time is it?", {"class": "foot", "title": "~"}, cfg=bad_cfg)
                    self.assertNotIn("User folders:", q_bad)
                    self.assertNotIn("Vaizdo įrašai", q_bad)
                    self.assertNotIn("My Clips", q_bad)

            # End-to-end TOML load_config() + decide() with quoted `send_folder_names = "false"`.
            quoted_toml = os.path.join(td, "quoted.toml")
            with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as sf:
                raw_toml = sf.read().replace("send_folder_names = false", 'send_folder_names = "false"', 1)
            with open(quoted_toml, "w", encoding="utf-8") as df:
                df.write(raw_toml)
            with mock.patch.dict(os.environ, {"FOGG_CONFIG": quoted_toml}):
                loaded_quoted = fogg.load_config()
            self.assertEqual(loaded_quoted["model"]["send_folder_names"], "false")
            self.assertFalse(fogg._send_folder_names_enabled(loaded_quoted))
            seen_prompts.clear()
            with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir), \
                 mock.patch.object(fogg, "model_client", return_value=fake_client):
                fogg.decide(loaded_quoted, self.routes, "tell me a joke", {"class": "foot", "title": "~"})
            self.assertEqual(len(seen_prompts), 1)
            self.assertNotIn("User folders:", seen_prompts[0][1])
            self.assertNotIn("Vaizdo įrašai", seen_prompts[0][1])
            self.assertNotIn("My Clips", seen_prompts[0][1])

        # Ambiguous depth-2 raises a clear spoken Problem when LLM routes open_folder.
        with self.assertRaises(fogg.Problem) as ctx:
            fogg.find_folder(fogg.user_folders(), "pola", strict=False)
        self.assertIn("Work/pola", str(ctx.exception))
        self.assertIn("models/pola", str(ctx.exception))

        # Legacy config lacking `open_folder` auto-registers it when `open_app` is present,
        # and respects explicit `enabled = false`.
        legacy_cfg = {"route": [{"name": "open_app", "action": "launch", "args": {"name": "app"}}]}
        self.assertIn("open_folder", fogg.routes_of(legacy_cfg))
        disabled_cfg = {
            "route": [
                {"name": "open_app", "action": "launch", "args": {"name": "app"}},
                {"name": "open_folder", "enabled": False},
            ]
        }
        self.assertNotIn("open_folder", fogg.routes_of(disabled_cfg))

        # sync_config_defaults adds `route.open_folder` to legacy configs on upgrade.
        shipped_path = os.path.join(HERE, "config.toml")
        with open(shipped_path, encoding="utf-8") as fh:
            shipped_txt = fh.read()
        legacy_txt = shipped_txt.replace(
            '[[route]]\nname = "open_folder"\n'
            'description = "Open a folder in the file manager (user XDG/home/bookmarked folder, path, or \'current\')."\n'
            'args = { path = "folder or path" }\n'
            'action = "open_folder"\n'
            'label = "Opening {name}"\n'
            'silent = true\n\n',
            "",
        )
        legacy_path = os.path.join(self.tmp.name, "legacy.toml")
        with open(legacy_path, "w", encoding="utf-8") as fh:
            fh.write(legacy_txt)
        added = fogg.sync_config_defaults(shipped_path, legacy_path)
        self.assertIn("route.open_folder", added)

        # Harness prompt explicitly guards against the `nautilus` + `setsid -f cmd1 || cmd2` trap.
        self.assertIn("folio", fogg.HARNESS_BASE_PROMPT)
        self.assertIn("setsid -f", fogg.HARNESS_BASE_PROMPT)


class TestStage1ClosedDeterministicQueries(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)

    def _match(self, phrase):
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            return fogg.match_local_fast_path(self.cfg, self.routes, phrase)

    def test_time_date_and_world_clock_routing_and_execution(self):
        for phrase in ("what time is it?", "what's the time", "current time", "Hey Fogg, what time is it now?"):
            self.assertEqual(self._match(phrase), [("local_query", {"kind": "time"})], phrase)
        for phrase in ("what's the date?", "what day is it today?", "today's date"):
            self.assertEqual(self._match(phrase), [("local_query", {"kind": "date"})], phrase)
        self.assertEqual(self._match("time in tokyo"), [("local_query", {"kind": "tz", "target": "tokyo"})])
        self.assertEqual(self._match("What time is it in New York?"), [("local_query", {"kind": "tz", "target": "New York"})])
        # Coding/nonsense and unknown-city "time in X" must NOT misfire as world clock.
        for neg in (
            "time in seconds", "time in python", "time in ms", "time in unix",
            "what time is it in Milan?", "what time is it in minecraft?",
            "what is the time in bed?", "time in traffic",
        ):
            self.assertIsNone(self._match(neg), f"false positive for {neg!r}")
        self.assertEqual(self._match("time in Europe/Vilnius"), [("local_query", {"kind": "tz", "target": "Europe/Vilnius"})])

        t_res = fogg.local_query_run(self.cfg, kind="time")
        self.assertRegex(t_res["answer"], r"^\d{2}:\d{2}\.$")
        d_res = fogg.local_query_run(self.cfg, kind="date")
        self.assertIn(",", d_res["answer"])
        tz_res = fogg.local_query_run(self.cfg, kind="tz", target="tokyo")
        self.assertIn("Tokyo", tz_res["answer"])
        self.assertRegex(tz_res["answer"], r"\d{2}:\d{2}")
        utc_res = fogg.local_query_run(self.cfg, kind="tz", target="utc")
        self.assertIn("UTC", utc_res["answer"])
        with self.assertRaises(fogg.Problem):
            fogg.local_query_run(self.cfg, kind="tz", target="Atlantis")

    def test_battery_routing_mocked_sysfs_and_ac_fallback(self):
        for phrase in ("battery", "battery level", "how much battery is left?", "is it charging?"):
            self.assertEqual(self._match(phrase), [("local_query", {"kind": "battery"})], phrase)

        with tempfile.TemporaryDirectory() as td:
            bat0 = os.path.join(td, "BAT0")
            os.makedirs(bat0)
            with open(os.path.join(bat0, "capacity"), "w", encoding="utf-8") as fh:
                fh.write("83\n")
            with open(os.path.join(bat0, "status"), "w", encoding="utf-8") as fh:
                fh.write("Discharging\n")

            orig_listdir = os.listdir
            orig_isfile = os.path.isfile
            orig_open = open
            def _map(p):
                if isinstance(p, str) and p.startswith("/sys/class/power_supply"):
                    return td + p[len("/sys/class/power_supply"):]
                return p
            with mock.patch("os.listdir", side_effect=lambda p: orig_listdir(_map(p))), \
                 mock.patch("os.path.isfile", side_effect=lambda p: orig_isfile(_map(p))), \
                 mock.patch("builtins.open", side_effect=lambda p, *a, **kw: orig_open(_map(p), *a, **kw)):
                res = fogg.local_query_run(self.cfg, kind="battery")
            self.assertEqual(res["answer"], "Battery 83%, discharging.")

            # AC-only desktop (no BAT* entries).
            empty_td = os.path.join(td, "empty")
            os.makedirs(empty_td)
            with mock.patch("os.listdir", side_effect=lambda p: [] if p == "/sys/class/power_supply" else orig_listdir(p)):
                ac_res = fogg.local_query_run(self.cfg, kind="battery")
            self.assertEqual(ac_res["answer"], "On AC power, no battery.")

    def test_safe_ast_math_routing_evaluation_and_injection_rejection(self):
        self.assertEqual(self._match("15% of 240"), [("local_query", {"kind": "math", "expr": "15% of 240"})])
        self.assertEqual(self._match("what's 24 * 17?"), [("local_query", {"kind": "math", "expr": "24 * 17"})])
        self.assertEqual(self._match("120 divided by 4"), [("local_query", {"kind": "math", "expr": "120 / 4"})])
        self.assertEqual(self._match("what is 2 to the power of 10?"), [("local_query", {"kind": "math", "expr": "2 ** 10"})])
        # Dates, semver, leading-zero ints, and implicit paren multiplication must NOT match math.
        for bad_q in ("2026-12-16", "2024/05/12", "1.2.9", "08 + 09", "(1+2)(3+4)"):
            self.assertIsNone(self._match(bad_q), f"math false positive on {bad_q!r}")
        self.assertEqual(self._match("0.5 * 4"), [("local_query", {"kind": "math", "expr": "0.5 * 4"})])
        self.assertEqual(self._match("(12 + 8) * 3"), [("local_query", {"kind": "math", "expr": "(12 + 8) * 3"})])

        self.assertEqual(fogg.local_query_run(self.cfg, kind="math", expr="15% of 240")["answer"], "36.")
        self.assertEqual(fogg.local_query_run(self.cfg, kind="math", expr="24 * 17")["answer"], "408.")
        self.assertEqual(fogg.local_query_run(self.cfg, kind="math", expr="120 / 4")["answer"], "30.")
        self.assertEqual(fogg.local_query_run(self.cfg, kind="math", expr="2 ** 10")["answer"], "1024.")

        # Division by zero, negative power of 0, overflow, exponent cap, and code-injection MUST raise Problem.
        for bad in (
            "10 / 0",
            "10 // 0",
            "10 % 0",
            "0 ** -1",
            "10000 ** 100",
            "(-1) ** 0.5",
            "2 ** 101",
            "10000000000 ** 3",
            "__import__('os').system('echo pwned')",
            "open('/etc/passwd').read()",
            "eval('1+1')",
            "'a' + 'b'",
            "True + 1",
        ):
            with self.assertRaises(fogg.Problem, msg=f"must reject {bad!r}"):
                fogg._safe_eval_math(bad)

    def test_unit_conversions_and_fx_cache_hit_plus_offline_fallback(self):
        self.assertEqual(
            self._match("72 fahrenheit to celsius"),
            [("local_query", {"kind": "unit", "expr": "72 fahrenheit to celsius"})],
        )
        self.assertEqual(
            self._match("how many km in 10 miles?"),
            [("local_query", {"kind": "unit", "expr": "10 miles to km"})],
        )
        self.assertEqual(
            self._match("convert 5 kg to lb"),
            [("local_query", {"kind": "unit", "expr": "5 kg to lb"})],
        )
        self.assertEqual(
            self._match("2 gb in mb"),
            [("local_query", {"kind": "unit", "expr": "2 gb to mb"})],
        )
        self.assertEqual(
            self._match("$100 to eur"),
            [("local_query", {"kind": "unit", "expr": "100 usd to eur"})],
        )

        # Physical & data conversions (offline), including singular "degree celsius" and ambiguous-currency exclusion.
        self.assertIn("22.2°C", fogg.local_query_run(self.cfg, kind="unit", expr="72 fahrenheit to celsius")["answer"])
        self.assertEqual(
            fogg.local_query_run(self.cfg, kind="unit", expr="1 degree celsius to fahrenheit")["answer"],
            "1°C is 33.8°F.",
        )
        self.assertIsNone(self._match("100 krone to eur"))
        self.assertIn("212°F", fogg.local_query_run(self.cfg, kind="unit", expr="100 celsius to fahrenheit")["answer"])
        self.assertIn("16.09 km", fogg.local_query_run(self.cfg, kind="unit", expr="10 miles to km")["answer"])
        self.assertIn("11.02 lb", fogg.local_query_run(self.cfg, kind="unit", expr="5 kg to lb")["answer"])
        self.assertIn("2048 MB", fogg.local_query_run(self.cfg, kind="unit", expr="2 gb to mb")["answer"])

        # FX cache hit (0 network calls) and offline fallback when cache is absent & network fails.
        with tempfile.TemporaryDirectory() as td:
            fx_path = os.path.join(td, "fx_cache.json")
            with open(fx_path, "w", encoding="utf-8") as fh:
                json.dump({"ts": time.time(), "base": "EUR", "rates": {"EUR": 1.0, "USD": 1.10}}, fh)
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("urllib.request.urlopen", side_effect=AssertionError("FX cache hit must not hit network")):
                fx_hit = fogg.local_query_run(self.cfg, kind="unit", expr="110 usd to eur")
            self.assertEqual(fx_hit["answer"], "110 USD is 100.00 EUR.")

            os.unlink(fx_path)
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
                fx_off = fogg.local_query_run(self.cfg, kind="unit", expr="100 usd to eur")
            self.assertEqual(fx_off["answer"], "Currency rates are unavailable offline.")

    def test_system_status_fogg_status_desktop_status_and_now_playing(self):
        status_cases = (
            ("what is the volume?", "volume"),
            ("what is the brightness?", "brightness"),
            ("is my mic muted?", "mic"),
            ("is do not disturb on?", "dnd"),
            ("is bluetooth on?", "bluetooth"),
            ("is night light on?", "nightlight"),
            ("what's the power profile?", "power_profile"),
            ("how much ram is free?", "ram"),
            ("how much disk space is left?", "disk"),
            ("what's my local ip?", "ip"),
        )
        for phrase, tgt in status_cases:
            self.assertEqual(self._match(phrase), [("local_query", {"kind": "system_status", "target": tgt})], phrase)

        self.assertEqual(self._match("what's playing?"), [("local_query", {"kind": "now_playing"})])
        self.assertEqual(self._match("which model are you using?"), [("model", {"op": "status"})])
        self.assertEqual(self._match("are you muted?"), [("voice", {"state": "status"})])
        self.assertEqual(self._match("what's the current theme?"), [("desktop", {"target": "theme", "op": "status"})])
        self.assertEqual(self._match("what font is this?"), [("desktop", {"target": "font", "op": "status"})])

        # Verify local_query_run delegates cleanly across targets without hitting external tools.
        with mock.patch.object(fogg, "_default_sink_state", return_value=(0.65, False, "wpctl")):
            self.assertEqual(fogg.local_query_run(self.cfg, kind="system_status", target="volume")["answer"], "Volume 65%.")
        with mock.patch.object(fogg, "_nightlight_status", return_value=(True, 4000)):
            self.assertEqual(fogg.local_query_run(self.cfg, kind="system_status", target="nightlight")["answer"], "Night light is on.")
        with mock.patch.object(fogg, "device_run", return_value={"kind": "answer", "answer": "Power profile: performance."}) as m_dev:
            res_p = fogg.local_query_run(self.cfg, kind="system_status", target="power_profile")
            self.assertEqual(res_p["answer"], "Power profile: performance.")
            m_dev.assert_called_once_with(self.cfg, control="power", action="status", dry=False)

        # RAM and disk read live kernel stats directly (<1ms).
        ram_res = fogg.local_query_run(self.cfg, kind="system_status", target="ram")
        self.assertIn("RAM:", ram_res["answer"])
        disk_res = fogg.local_query_run(self.cfg, kind="system_status", target="disk")
        self.assertIn("Disk:", disk_res["answer"])

        # IP reads local interface address via mocked UDP socket.
        fake_sock = mock.MagicMock()
        fake_sock.getsockname.return_value = ("192.168.1.42", 0)
        with mock.patch("socket.socket", return_value=fake_sock):
            ip_res = fogg.local_query_run(self.cfg, kind="system_status", target="ip")
        self.assertEqual(ip_res["answer"], "Local IP is 192.168.1.42.")

        # now_playing via mocked playerctl.
        fake_proc = mock.MagicMock(returncode=0, stdout="Playing\tTime\tPink Floyd\n")
        with mock.patch("shutil.which", return_value="/usr/bin/playerctl"), \
             mock.patch("subprocess.run", return_value=fake_proc):
            np_res = fogg.local_query_run(self.cfg, kind="now_playing")
        self.assertEqual(np_res["answer"], "Playing Time by Pink Floyd.")

    def test_weather_positives_and_strict_future_forecast_exclusions(self):
        hit_local = self._match("what's the weather?")
        self.assertEqual(hit_local[0][0], "web_answer")
        self.assertEqual(hit_local[0][1]["kind"], "weather")
        self.assertNotIn("location", hit_local[0][1])

        hit_oslo = self._match("tell me the weather in Oslo")
        self.assertEqual(hit_oslo[0][0], "web_answer")
        self.assertEqual(hit_oslo[0][1]["kind"], "weather")
        self.assertEqual(hit_oslo[0][1]["location"], "Oslo")

        hit_rain = self._match("is it raining?")
        self.assertEqual(hit_rain[0][0], "web_answer")
        self.assertEqual(hit_rain[0][1]["kind"], "weather")

        # Forecast / future / advice queries MUST return None so LLM handles them.
        for neg in (
            "forecast for tomorrow",
            "will it rain next week",
            "do I need an umbrella",
            "what's the weather tomorrow in Oslo?",
            "hourly weather",
            "weather this weekend",
        ):
            self.assertIsNone(self._match(neg), f"weather false positive on {neg!r}")


class TestStage2ImperativeUpgradesAndChaining(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)

    def _match(self, phrase, *, has_running_tasks=False):
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            return fogg.match_local_fast_path(self.cfg, self.routes, phrase, has_running_tasks=has_running_tasks)

    def test_leading_and_trailing_wake_word_stripping_and_polite_wrappers(self):
        self.assertEqual(self._match("Never mind, fogg."), [("ignore", {})])
        self.assertEqual(self._match("Volume up, fog!"), [("volume", {"change": "up"})])
        self.assertEqual(self._match("Hey Fogg, mute please"), [("volume", {"change": "mute"})])
        # Object uses of wake word are preserved.
        self.assertEqual(self._match("mute fogg"), [("voice", {"state": "off"})])
        self.assertEqual(self._match("fog ribbon"), [("overlay_style", {"op": "set", "style": "fog"})])
        self.assertIsNone(self._match("open fogg"))

        # Polite wrappers (including polite `?`).
        self.assertEqual(self._match("can you mute"), [("volume", {"change": "mute"})])
        self.assertEqual(self._match("can you mute?"), [("volume", {"change": "mute"})])
        self.assertEqual(self._match("please open firefox"), [("open_app", {"name": "Firefox"})])
        self.assertEqual(self._match("could you open firefox?"), [("open_app", {"name": "Firefox"})])
        self.assertEqual(self._match("open firefox please"), [("open_app", {"name": "Firefox"})])

        # Read-only `check <control>` routes to local_query status (NEVER mutates!), while
        # query-only wrappers (`check`, `tell me`, `show me`) MUST NOT trigger Stage 2 mutating imperatives!
        self.assertEqual(
            self._match("check night light"),
            [("local_query", {"kind": "system_status", "target": "nightlight"})],
        )
        for neg in (
            "check mute",
            "tell me mute",
            "check screenshot",
            "show me screenshot",
            "check battery saver",
            "check performance mode",
            "check lock screen",
            "check close window",
        ):
            self.assertIsNone(self._match(neg), f"query wrapper leaked into mutating imperative: {neg!r}")

    def test_volume_exact_percent_clamp_deltas_and_idempotent_mute_unmute(self):
        self.assertEqual(self._match("volume 40%"), [("volume", {"change": "set", "value": "40%"})])
        self.assertEqual(self._match("set volume to 120%"), [("volume", {"change": "set", "value": "100%"})])
        self.assertEqual(self._match("volume half"), [("volume", {"change": "set", "value": "50%"})])
        self.assertEqual(self._match("max volume"), [("volume", {"change": "set", "value": "100%"})])
        self.assertEqual(self._match("volume up 15%"), [("volume", {"change": "up", "value": "15%"})])
        self.assertEqual(self._match("louder by 10"), [("volume", {"change": "up", "value": "10%"})])
        self.assertEqual(self._match("volume down 20%"), [("volume", {"change": "down", "value": "20%"})])
        self.assertEqual(self._match("mute"), [("volume", {"change": "mute"})])
        self.assertEqual(self._match("unmute"), [("volume", {"change": "unmute"})])

        # Verify volume_run executes idempotent wpctl commands and clamps >100% to 100%.
        seen_cmds = []
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/wpctl" if c == "wpctl" else None), \
             mock.patch.object(fogg, "_run_checked", side_effect=lambda argv, *a, **kw: seen_cmds.append(argv)), \
             mock.patch.object(fogg, "_default_sink_state", return_value=(0.5, False, "wpctl")), \
             mock.patch.object(fogg, "_notify_system_ui_async"):
            r_set = fogg.volume_run(self.cfg, change="set", value="135%")
            r_up = fogg.volume_run(self.cfg, change="up", value="15%")
            r_mute = fogg.volume_run(self.cfg, change="mute")
            r_unmute = fogg.volume_run(self.cfg, change="unmute")
        self.assertTrue(r_set["silent"])
        self.assertEqual(r_set["label"], "Volume · 100%")
        self.assertEqual(seen_cmds[0], ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "100%"])
        self.assertEqual(seen_cmds[1], ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "15%+"])
        self.assertEqual(seen_cmds[2], ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"])
        self.assertEqual(seen_cmds[3], ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"])
        self.assertTrue(r_up["silent"] and r_mute["silent"] and r_unmute["silent"])

    def test_brightness_deltas_idempotent_nightlight_and_power_profiles(self):
        self.assertEqual(
            self._match("brightness up 10%"),
            [("device", {"control": "brightness", "action": "up", "target": "10%"})],
        )
        self.assertEqual(
            self._match("dimmer by 15%"),
            [("device", {"control": "brightness", "action": "down", "target": "15%"})],
        )
        self.assertEqual(
            self._match("performance mode"),
            [("device", {"control": "power", "action": "set", "target": "performance"})],
        )
        self.assertEqual(
            self._match("balanced mode"),
            [("device", {"control": "power", "action": "set", "target": "balanced"})],
        )
        self.assertEqual(
            self._match("power saver mode"),
            [("device", {"control": "power", "action": "set", "target": "power-saver"})],
        )

        # Idempotent nightlight_run: no-op when already in desired state, toggles when differing.
        with mock.patch.object(fogg, "_nightlight_status", return_value=(True, 4000)), \
             mock.patch.object(fogg, "run_command") as m_run:
            r_same = fogg.nightlight_run(self.cfg, state="on")
            self.assertTrue(r_same["silent"])
            m_run.assert_not_called()

            r_off = fogg.nightlight_run(self.cfg, state="off")
            self.assertTrue(r_off["silent"])
            m_run.assert_called_once_with(["omarchy-toggle-nightlight"])

        with mock.patch.object(fogg, "_nightlight_status", return_value=(False, None)), \
             mock.patch.object(fogg, "run_command") as m_run:
            r_toggle = fogg.nightlight_run(self.cfg, state="toggle")
            self.assertTrue(r_toggle["silent"])
            m_run.assert_called_once_with(["omarchy-toggle-nightlight"])

    def test_lock_fast_path_still_requires_confirmation(self):
        self.assertEqual(self._match("lock screen"), [("lock", {})])
        self.assertEqual(self._match("lock computer"), [("lock", {})])
        risk = fogg.classify_risky_action(self.cfg, self.routes["lock"], {}, "lock screen")
        self.assertIsNotNone(risk)
        self.assertEqual(risk["reason"], "route:lock")

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            with mock.patch.multiple(
                fogg,
                RUN=run_dir,
                STATE_DIR=state_dir,
                LOG=os.path.join(state_dir, "log.jsonl"),
                overlay=mock.MagicMock(),
                model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
                run_command=mock.MagicMock(side_effect=AssertionError("lock must NOT execute unconfirmed")),
            ):
                res = fogg.handle(self.cfg, "lock screen", dry=False, window={"class": "foot", "title": "~"})
        self.assertTrue(res["fast_path"])
        self.assertTrue(res["did"][0].get("needs_confirmation"))

    def test_reminder_web_search_and_open_url_precedence(self):
        self.assertEqual(
            self._match("remind me in 10 minutes to check the oven and turn off the stove"),
            [("reminder", {"minutes": "10", "message": "check the oven and turn off the stove"})],
        )
        self.assertEqual(
            self._match("remind me in half an hour to stretch"),
            [("reminder", {"minutes": "30", "message": "stretch"})],
        )
        self.assertEqual(
            self._match("google python asyncio and aiohttp"),
            [("web_search", {"query": "python asyncio and aiohttp"})],
        )
        self.assertEqual(
            self._match("search the web for hyprland window rules"),
            [("web_search", {"query": "hyprland window rules"})],
        )
        # Local repo/files/code/notes searches MUST NOT fast-path to web_search.
        for neg in ("search in repo for foo", "search in files for bar", "search for token in this repo", "search my notes for milk"):
            self.assertIsNone(self._match(neg), f"local search leaked to web_search: {neg!r}")

        # Explicit URL/domain + known sites + app precedence.
        self.assertEqual(self._match("open https://example.com"), [("open_url", {"url": "https://example.com"})])
        self.assertEqual(self._match("open github.com/easternvikings/fogg"), [("open_url", {"url": "https://github.com/easternvikings/fogg"})])
        self.assertEqual(self._match("open youtube"), [("open_url", {"url": "https://youtube.com"})])
        self.assertEqual(self._match("open hacker news"), [("open_url", {"url": "https://news.ycombinator.com"})])
        # App precedence: if a desktop app named "YouTube" is installed, `open youtube` launches the app!
        apps_with_yt = _FAKE_APPS + [{"id": "youtube.desktop", "name": "YouTube", "generic": "Web App", "extra": ""}]
        with mock.patch.object(fogg, "desktop_apps", return_value=apps_with_yt), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS):
            self.assertEqual(
                fogg.match_local_fast_path(self.cfg, self.routes, "open youtube"),
                [("open_app", {"name": "YouTube"})],
            )

    def test_safe_two_clause_chaining_and_unsafe_rejections(self):
        self.assertEqual(
            self._match("mute audio and open firefox"),
            [("volume", {"change": "mute"}), ("open_app", {"name": "Firefox"})],
        )
        self.assertEqual(
            self._match("brightness down and night light on"),
            [("device", {"control": "brightness", "action": "down"}), ("nightlight", {"state": "on"})],
        )
        self.assertEqual(
            self._match("volume down then pause"),
            [("volume", {"change": "down"}), ("media", {"action": "play_pause"})],
        )
        # Unsafe / destructive / non-imperative chains MUST return None.
        for neg in (
            "lock screen and open firefox",
            "close window and mute",
            "mute and write a haiku",
            "stay awake and mute",
            "mute and what time is it",
            "mute and volume up and pause",
        ):
            self.assertIsNone(self._match(neg), f"unsafe chain accepted: {neg!r}")


class TestStreamingPartialFastPathGuard(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)

    def test_blocks_dangling_prefix_and_extendable_partials_allows_complete_imperatives(self):
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            for blocked in (
                "",
                "mute and",
                "volume up to",
                "open",
                "set",
                "google cats",
                "mute,",
                "volume up...",
                "what time is it",
                "what's the weather",
                "note buy milk",
                "5 minute timer",
                "remind me in 5 minutes to call",
            ):
                self.assertFalse(
                    fogg.is_safe_partial_fast_path(self.cfg, self.routes, blocked),
                    f"partial should be blocked: {blocked!r}",
                )
            for allowed in (
                "mute",
                "pause",
                "volume up",
                "open firefox",
                "brightness down",
                "mute audio and open firefox",
            ):
                self.assertTrue(
                    fogg.is_safe_partial_fast_path(self.cfg, self.routes, allowed),
                    f"complete imperative should be allowed: {allowed!r}",
                )


class TestZeroStutterCacheWeatherHistoryAndAudit(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.cfg.setdefault("voice", {})["enabled"] = False
        self.cfg.setdefault("sounds", {})["enabled"] = False

    def test_fast_path_handle_emits_zero_thinking_overlay_events(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)

            # 1) Silent fast-path (`volume up`) -> zero "thinking", dismisses to "idle".
            ev_vol = []
            with mock.patch.multiple(
                fogg,
                RUN=run_dir,
                STATE_DIR=state_dir,
                LOG=os.path.join(state_dir, "log.jsonl"),
                overlay=mock.MagicMock(side_effect=lambda st, **kw: ev_vol.append((st, kw)) or True),
                model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
                volume_run=mock.MagicMock(return_value={"kind": "action", "label": "Volume · +5%", "silent": True}),
            ):
                res_vol = fogg.handle(self.cfg, "volume up", dry=False, window={"class": "foot", "title": "~"})
            self.assertTrue(res_vol["fast_path"])
            self.assertFalse(any(st == "thinking" for st, _ in ev_vol), f"unexpected thinking: {ev_vol}")
            self.assertEqual(ev_vol[-1][0], "idle")

            # 2) Answer fast-path (`15% of 240`) -> zero "thinking", emits "done" with "36.".
            ev_math = []
            with mock.patch.multiple(
                fogg,
                RUN=run_dir,
                STATE_DIR=state_dir,
                LOG=os.path.join(state_dir, "log.jsonl"),
                overlay=mock.MagicMock(side_effect=lambda st, **kw: ev_math.append((st, kw)) or True),
                model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
            ):
                res_math = fogg.handle(self.cfg, "what's 15% of 240?", dry=False, window={"class": "foot", "title": "~"})
            self.assertTrue(res_math["fast_path"])
            self.assertEqual(res_math["did"][0]["answer"], "36.")
            self.assertFalse(any(st == "thinking" for st, _ in ev_math), f"unexpected thinking: {ev_math}")
            self.assertTrue(any(st == "done" and "36." in str(kw.get("text") or "") for st, kw in ev_math))

    def test_apply_vocabulary_cache_speedup_and_mutation_safety(self):
        fogg._VOCAB_REGEX_CACHE.clear()
        cfg = {
            "vocabulary": {
                "enabled": True,
                "include_repo": False,
                "words": ["Hyprland", "Quickshell", "Omarchy", "PipeWire", "Wayland"],
                "replacements": {
                    "hyper land": "Hyprland",
                    "quick shell": "Quickshell",
                    "o marky": "Omarchy",
                    "pipe wire": "PipeWire",
                },
            }
        }
        text = "open hyper land and quick shell on o marky with pipe wire"
        expected = "open Hyprland and Quickshell on Omarchy with PipeWire"
        self.assertEqual(fogg.apply_vocabulary(cfg, text), expected)

        # Warm cached calls stay sub-millisecond.
        t0 = time.perf_counter()
        for _ in range(100):
            self.assertEqual(fogg.apply_vocabulary(cfg, text), expected)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms / 100.0, 1.0, f"apply_vocabulary too slow: {elapsed_ms / 100.0:.3f}ms/call")

        # Mutation safety: editing cfg replacements takes effect immediately without stale cache bleed.
        cfg_mut = {
            "vocabulary": {
                **cfg["vocabulary"],
                "replacements": {**cfg["vocabulary"]["replacements"], "hyper land": "HyprlandV2"},
            }
        }
        self.assertIn("HyprlandV2", fogg.apply_vocabulary(cfg_mut, text))
        self.assertEqual(fogg.apply_vocabulary(cfg, text), expected)

    def test_weather_swr_cache_fresh_hit_and_stale_background_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = os.path.join(td, "weather_cache.json")
            # 1) Fresh cache hit: <5ms, 0 HTTP calls.
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "geo": {},
                    "wx": {"oslo": {"text": "In Oslo, it's 14 degrees and sunny.", "ts": time.time()}},
                }, fh)
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("urllib.request.urlopen", side_effect=AssertionError("fresh weather hit must not call network")):
                t0 = time.perf_counter()
                ans = fogg._weather_lookup("Oslo")
                dt_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(ans, "In Oslo, it's 14 degrees and sunny.")
            self.assertLess(dt_ms, 5.0, f"fresh weather hit too slow: {dt_ms:.2f}ms")

            # 2) Stale-while-revalidate: returns stale value instantly AND triggers background refresh.
            stale_ts = time.time() - (fogg._WEATHER_FRESH_TTL_S + 120.0)
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "geo": {},
                    "wx": {"oslo": {"text": "In Oslo, it's 14 degrees and sunny.", "ts": stale_ts}},
                }, fh)
            refreshed = threading.Event()
            def _fake_fetch_live(loc, timeout=4.0, state_dir=None):
                fogg._weather_cache_update(
                    wx_key=fogg._weather_norm_key(loc),
                    wx_text="In Oslo, it's 16 degrees and clear.",
                    state_dir=state_dir,
                )
                refreshed.set()
                return "In Oslo, it's 16 degrees and clear."

            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch.object(fogg, "_weather_fetch_live", side_effect=_fake_fetch_live):
                t0 = time.perf_counter()
                stale_ans = fogg._weather_lookup("Oslo")
                swr_ms = (time.perf_counter() - t0) * 1000.0
                self.assertTrue(refreshed.wait(timeout=2.0), "background SWR refresh did not run")
                fresh_txt, is_fresh = fogg._weather_cache_peek("Oslo", state_dir=td)
            self.assertEqual(stale_ans, "In Oslo, it's 14 degrees and sunny.")
            self.assertLess(swr_ms, 20.0)
            self.assertTrue(is_fresh)
            self.assertEqual(fresh_txt, "In Oslo, it's 16 degrees and clear.")

    def test_conversation_history_and_audit_fast_path_cli(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "log.jsonl")
            entries = [
                # Fast-path turn
                {"time": "2026-12-16 10:00:00", "heard": "volume up", "fast_path": True, "model_ms": 0,
                 "did": [{"route": "volume", "args": {"change": "up"}}]},
                # Historical LLM turn that current fast-path now covers ("what time is it?")
                {"time": "2026-12-16 10:01:00", "heard": "what time is it?", "fast_path": False, "model_ms": 1200,
                 "did": [{"route": "answer", "args": {"text": "It is 10:01."}}]},
                # Historical LLM turn that still genuinely needs LLM
                {"time": "2026-12-16 10:02:00", "heard": "what is a closure?", "model_ms": 2400,
                 "did": [{"route": "answer", "args": {"text": "A closure captures outer scope."}}]},
                # Legacy entry with `fast: true` and no `model_ms`
                {"time": "2026-12-16 10:03:00", "heard": "mute", "fast": True,
                 "did": [{"route": "volume", "args": {"change": "mute"}}]},
                # Dictation turn (excluded from command_turns in audit)
                {"time": "2026-12-16 10:04:00", "mode": "dictate", "heard": "hello world", "did": []},
            ]
            with open(log_path, "w", encoding="utf-8") as fh:
                for ev in entries:
                    fh.write(json.dumps(ev) + "\n")

            # conversation_history() emits fast_path and model_ms on every turn.
            with mock.patch.object(fogg, "LOG", log_path):
                hist = fogg.conversation_history(limit=10)
            by_heard = {t["heard"]: t for t in hist}
            self.assertIs(by_heard["volume up"]["fast_path"], True)
            self.assertEqual(by_heard["volume up"]["model_ms"], 0)
            self.assertIs(by_heard["what time is it?"]["fast_path"], False)
            self.assertEqual(by_heard["what time is it?"]["model_ms"], 1200)
            self.assertIs(by_heard["what is a closure?"]["fast_path"], False)
            self.assertEqual(by_heard["what is a closure?"]["model_ms"], 2400)
            self.assertIs(by_heard["mute"]["fast_path"], True)
            self.assertEqual(by_heard["mute"]["model_ms"], 0)

            # audit_fast_path() computes hit rate, latency stats, and replay leaked turns.
            rep = fogg.audit_fast_path(log_path=log_path, cfg=self.cfg)
            self.assertEqual(rep["total_entries"], 5)
            self.assertEqual(rep["dictation_turns"], 1)
            self.assertEqual(rep["command_turns"], 4)
            self.assertEqual(rep["fast_path_hits"], 2)
            self.assertEqual(rep["fast_path_rate"], 0.5)
            self.assertEqual(rep["llm_latency_ms"]["count"], 2)
            self.assertEqual(rep["llm_latency_ms"]["max"], 2400)
            self.assertEqual(rep["replay_newly_covered"], 1)
            self.assertEqual(rep["replay_saved_s"], 1.2)
            self.assertEqual([m["heard"] for m in rep["missed_examples"]], ["what is a closure?"])

            # CLI wiring: `fogg audit --json --log ...` via main() and help index.
            self.assertIn("audit", fogg._HELP_INDEX)
            buf = io.StringIO()
            with mock.patch.object(fogg, "load_config", return_value=self.cfg), \
                 mock.patch.object(fogg, "audio_recover", side_effect=AssertionError("audit must not run audio_recover")), \
                 mock.patch("sys.stdout", buf):
                rc = fogg.main(["audit", "--json", "--log", log_path])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["fast_path_hits"], 2)
            self.assertEqual(parsed["replay_newly_covered"], 1)


class TestPhase2QuickWins(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.cfg.setdefault("voice", {})["enabled"] = False
        self.cfg.setdefault("sounds", {})["enabled"] = False
        self.routes = fogg.routes_of(self.cfg)

    def _match(self, phrase):
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            return fogg.match_local_fast_path(self.cfg, self.routes, phrase)

    def test_uptime_volume_turn_put_and_check_control_status(self):
        for phrase in ("uptime", "system uptime", "check uptime"):
            self.assertEqual(
                self._match(phrase),
                [("local_query", {"kind": "system_status", "target": "uptime"})],
                phrase,
            )
        self.assertEqual(self._match("turn the volume to 50%"), [("volume", {"change": "set", "value": "50%"})])
        self.assertEqual(self._match("put sound at 30%"), [("volume", {"change": "set", "value": "30%"})])
        for phrase, target in (
            ("check night light", "nightlight"),
            ("check volume", "volume"),
            ("check brightness", "brightness"),
            ("check mic", "mic"),
            ("check bluetooth", "bluetooth"),
            ("check power profile", "power_profile"),
        ):
            self.assertEqual(
                self._match(phrase),
                [("local_query", {"kind": "system_status", "target": target})],
                phrase,
            )
        for neg in ("check mute", "check screenshot", "check lock screen", "check close window"):
            self.assertIsNone(self._match(neg), f"mutating check should not fast-path: {neg!r}")

    def test_spoken_self_correction_bailout(self):
        for phrase in (
            "google flights to Paris, wait no, Rome",
            "google python asyncio, i mean trio",
            "remind me in 5 minutes to email Bob, actually Alice",
            "note call Dave, scratch that, call Eve",
            "define ephemeral, wait no, ethereal",
        ):
            self.assertIsNone(self._match(phrase), f"self-correction should fall through to LLM: {phrase!r}")

    def test_gratitude_and_stt_noise_silent_ignore_cancel_dissolve(self):
        for phrase in ("thank you", "thanks", "I", "uh", "um", "a", "la la la"):
            self.assertEqual(self._match(phrase), [("ignore", {})], phrase)
            # Blocked from early partial commit so "I ..." or "thanks for ..." isn't cut off mid-sentence.
            self.assertFalse(fogg.is_safe_partial_fast_path(self.cfg, self.routes, phrase), phrase)

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            for phrase in ("thank you", "I"):
                events = []
                with mock.patch.multiple(
                    fogg,
                    RUN=run_dir,
                    STATE_DIR=state_dir,
                    LOG=os.path.join(state_dir, "log.jsonl"),
                    overlay=mock.MagicMock(side_effect=lambda st, **kw: events.append((st, kw)) or True),
                    model_client=mock.MagicMock(side_effect=AssertionError("LLM must not be called")),
                ):
                    res = fogg.handle(self.cfg, phrase, dry=False, window={"class": "foot", "title": "~"})
                self.assertTrue(res["fast_path"])
                self.assertEqual(res["did"][0]["route"], "ignore")
                self.assertFalse(any(st == "thinking" for st, _ in events), events)
                self.assertEqual(events[-1][0], "idle")
                self.assertEqual(events[-1][1].get("reason"), "cancel")
                self.assertIs(events[-1][1].get("state_changed"), False)


class TestPhase2Tier15SemanticRouter(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.routes = fogg.routes_of(self.cfg)

    def _match_ex(self, phrase, *, cfg=None, has_running_tasks=False):
        eff_cfg = self.cfg if cfg is None else cfg
        with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS), \
             mock.patch.object(fogg, "_hypr_clients", return_value=_FAKE_CLIENTS), \
             mock.patch.object(fogg, "omarchy_themes", return_value=_FAKE_THEMES), \
             mock.patch.object(fogg, "omarchy_fonts", return_value=_FAKE_FONTS):
            return fogg.match_local_fast_path_ex(eff_cfg, self.routes, phrase, has_running_tasks=has_running_tasks)

    def test_semantic_positive_paraphrases_metadata_and_opt_out(self):
        cases = (
            ("are you muted or something", [("voice", {"state": "status"})]),
            ("open a browser tab on github", [("open_url", {"url": "https://github.com"})]),
            ("start the video recording software", [("open_app", {"name": "OBS Studio"})]),
            ("it's way too loud right now", [("volume", {"change": "down"})]),
            ("how's it looking outside right now", [("web_answer", {"kind": "weather", "query": "how's it looking outside right now"})]),
        )
        for phrase, expected in cases:
            calls, meta = self._match_ex(phrase)
            self.assertEqual(calls, expected, f"semantic mismatch for {phrase!r}")
            self.assertEqual(meta["route_via"], "semantic", f"expected semantic route_via for {phrase!r}: {meta}")
            self.assertGreaterEqual(meta["semantic_score"], 0.62)
            self.assertGreaterEqual(meta["semantic_margin"], 0.10)
            self.assertLess(meta["semantic_ms"], 15.0)
            # Partial guard MUST NEVER trigger Tier 1.5 semantic routing prematurely.
            with mock.patch.object(fogg, "desktop_apps", return_value=_FAKE_APPS):
                self.assertFalse(fogg.is_safe_partial_fast_path(self.cfg, self.routes, phrase), phrase)

        # Weather paraphrase ("what's the temperature outside" hits Stage 1 or semantic weather).
        wx_calls, _wx_meta = self._match_ex("what's the temperature outside")
        self.assertEqual(wx_calls[0][0], "web_answer")
        self.assertEqual(wx_calls[0][1]["kind"], "weather")

        # `semantic_fast_path = false` cleanly disables Tier 1.5.
        off_cfg = {**self.cfg, "speech": {**self.cfg.get("speech", {}), "semantic_fast_path": False}}
        calls_off, meta_off = self._match_ex("start the video recording software", cfg=off_cfg)
        self.assertIsNone(calls_off)
        self.assertIsNone(meta_off)

    def test_semantic_adversarial_negatives_zero_false_positives(self):
        negatives = (
            "what is a closure in javascript?",
            "how do I fix this CSS grid gap?",
            "can you explain why the build failed?",
            "refactor the volume_run function in python",
            "write a bash script to delete old logs",
            "make the border radius 12px on the modal",
            "why is my docker container crashing on startup?",
            "delete all files in the temp folder",
            "close every window and shut down the system",
            "check my git diff for any merge conflicts",
            "compare react hooks with solid signals",
            "help me debug this segfault in C++",
            "set font size to 14 in tailwind config",
            "my headphones sound crackling when compiling rust",
        )
        for phrase in negatives:
            calls, meta = self._match_ex(phrase)
            self.assertIsNone(calls, f"SEMANTIC FALSE POSITIVE on {phrase!r}: {calls!r} ({meta!r})")


class TestPhase2FastHardwareProbes(unittest.TestCase):
    def setUp(self):
        fogg._SPEC_CACHE.clear()

    def test_read_power_profile_fast_sysfs_busctl_and_fallback(self):
        # 1) Laptop sysfs (<0.2ms, 0 subprocesses).
        with mock.patch("builtins.open", mock.mock_open(read_data="balanced\n")), \
             mock.patch("subprocess.run", side_effect=AssertionError("sysfs hit must not spawn subprocess")):
            self.assertEqual(fogg._read_power_profile_fast(use_cache=False), "balanced")

        # 2) busctl D-Bus property when sysfs is missing (desktop).
        fake_bus = mock.Mock(returncode=0, stdout='s "performance"\n', stderr="")
        with mock.patch("builtins.open", side_effect=FileNotFoundError), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/busctl" if c == "busctl" else None), \
             mock.patch("subprocess.run", return_value=fake_bus) as m_run:
            self.assertEqual(fogg._read_power_profile_fast(use_cache=False), "performance")
        self.assertEqual(m_run.call_args[0][0][0], "busctl")

        # 3) powerprofilesctl fallback when both sysfs and busctl are unavailable.
        fake_pp = mock.Mock(returncode=0, stdout="power-saver\n", stderr="")
        with mock.patch("builtins.open", side_effect=FileNotFoundError), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/powerprofilesctl" if c == "powerprofilesctl" else None), \
             mock.patch("subprocess.run", return_value=fake_pp) as m_run:
            self.assertEqual(fogg._read_power_profile_fast(use_cache=False), "power-saver")
        self.assertEqual(m_run.call_args[0][0], ["powerprofilesctl", "get"])

    def test_read_brightness_fast_internal_edp_sysfs_vs_desktop_ddc_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            bl = os.path.join(td, "intel_backlight")
            os.makedirs(bl)
            with open(os.path.join(bl, "max_brightness"), "w", encoding="utf-8") as fh:
                fh.write("1000\n")
            with open(os.path.join(bl, "actual_brightness"), "w", encoding="utf-8") as fh:
                fh.write("750\n")

            orig_listdir = os.listdir
            orig_open = open
            def _map(p):
                if isinstance(p, str) and p.startswith("/sys/class/backlight"):
                    return td + p[len("/sys/class/backlight"):]
                return p

            # Internal eDP monitor -> direct sysfs 75%, 0 subprocesses.
            edp_json = json.dumps([{"name": "eDP-1", "focused": True}])
            with mock.patch.object(fogg, "_hypr_ipc", return_value=edp_json), \
                 mock.patch("os.listdir", side_effect=lambda p: orig_listdir(_map(p))), \
                 mock.patch("builtins.open", side_effect=lambda p, *a, **kw: orig_open(_map(p), *a, **kw)), \
                 mock.patch("subprocess.run", side_effect=AssertionError("eDP sysfs must not spawn subprocess")):
                self.assertEqual(fogg._read_brightness_fast(use_cache=False), "75%")

            # External desktop DP monitor -> skips internal sysfs and falls back to omarchy-brightness-display.
            dp_json = json.dumps([{"name": "DP-1", "focused": True}])
            fake_ddc = mock.Mock(returncode=0, stdout="60%\n", stderr="")
            with mock.patch.object(fogg, "_hypr_ipc", return_value=dp_json), \
                 mock.patch("os.listdir", side_effect=lambda p: orig_listdir(_map(p))), \
                 mock.patch("builtins.open", side_effect=lambda p, *a, **kw: orig_open(_map(p), *a, **kw)), \
                 mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/omarchy-brightness-display" if c == "omarchy-brightness-display" else None), \
                 mock.patch("subprocess.run", return_value=fake_ddc) as m_ddc:
                self.assertEqual(fogg._read_brightness_fast(use_cache=False), "60%")
            self.assertEqual(m_ddc.call_args[0][0], ["omarchy-brightness-display", "--no-osd"])


class TestPhase2UndoStackAndAliases(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.cfg.setdefault("voice", {})["enabled"] = False
        self.cfg.setdefault("sounds", {})["enabled"] = False
        self.routes = fogg.routes_of(self.cfg)

    def test_undo_routing_guards_single_compound_expiry_and_ddc_brightness(self):
        # Trigger phrases & strict non-collisions.
        for phrase in ("undo that", "undo last command", "revert that", "take that back"):
            self.assertEqual(fogg.match_local_fast_path(self.cfg, self.routes, phrase), [("undo", {"scope": "last"})], phrase)
        # Bare `undo` MUST NOT hijack editor undo; `undo theme` stays desktop theme undo.
        self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, "undo"))
        self.assertEqual(
            fogg.match_local_fast_path(self.cfg, self.routes, "undo theme"),
            [("desktop", {"target": "theme", "op": "undo"})],
        )

        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            with mock.patch.multiple(
                fogg,
                RUN=run_dir,
                STATE_DIR=state_dir,
                LOG=os.path.join(state_dir, "log.jsonl"),
                overlay=mock.MagicMock(),
            ):
                # 1) Empty stack -> "Nothing recent to undo."
                self.assertEqual(fogg.undo_run(self.cfg)["answer"], "Nothing recent to undo.")

                # 2) Single undo (volume) + compound 2-clause chain (`volume` + `nightlight`) in reverse order!
                order = []
                with mock.patch.object(fogg, "_default_sink_state", return_value=(0.45, False, "wpctl")), \
                     mock.patch.object(fogg, "_nightlight_status", return_value=(False, None)), \
                     mock.patch.object(fogg, "volume_run", side_effect=lambda c, **kw: (order.append(("vol", kw)), {"kind": "action", "label": "Volume", "silent": True})[1]), \
                     mock.patch.object(fogg, "nightlight_run", side_effect=lambda c, **kw: (order.append(("nl", kw)), {"kind": "action", "label": "Night light", "silent": True})[1]):
                    ev_chain = fogg.handle(self.cfg, "mute and night light on", dry=False, window={"class": "foot", "title": "~"})
                    self.assertTrue(ev_chain["fast_path"])
                    order.clear()
                    ev_undo = fogg.handle(self.cfg, "undo that", dry=False, window={"class": "foot", "title": "~"})
                self.assertTrue(ev_undo["fast_path"])
                # Reverse order: nightlight restored to off FIRST, then volume restored to 45% + unmuted.
                self.assertEqual(order[0][0], "nl")
                self.assertEqual(order[0][1].get("state"), "off")
                self.assertEqual(order[1][0], "vol")
                self.assertEqual(order[1][1].get("change"), "set")
                self.assertEqual(order[1][1].get("value"), "45%")

                # 3) 30s TTL expiry -> "Nothing recent to undo."
                fogg._undo_save_frames([{"ts": time.time() - 45.0, "label": "stale", "steps": [{"kind": "nightlight", "state": "off"}]}])
                self.assertEqual(fogg.undo_run(self.cfg)["answer"], "Nothing recent to undo.")

                # 4) DDC brightness 0ms inverse-delta undo (when internal sysfs is absent).
                fogg._undo_save_frames([{
                    "ts": time.time(),
                    "label": "brightness up",
                    "steps": [{"kind": "brightness_delta", "op": "down", "amount": "10%"}],
                }])
                with mock.patch.object(fogg, "device_run", return_value={"kind": "action", "label": "Brightness", "silent": True}) as m_dev:
                    r_ddc = fogg.undo_run(self.cfg)
                m_dev.assert_called_once_with(self.cfg, control="brightness", action="down", target="10%")
                self.assertIn("Undid", r_ddc["label"])

    def test_aliases_single_multistep_routes_d_merge_recursion_error_and_upfront_confirmation(self):
        cfg_al = {
            **self.cfg,
            "aliases": {
                "focus mode": ["mute", "do not disturb on"],
                "quick mute": "mute",
                "recursive alias": "quick mute",
                "broken alias": ["mute", "xyzzy nonexistent step"],
                "bedtime": ["mute", "lock screen"],
                "night sleep": ["mute", "sleep computer"],
            },
        }
        routes = fogg.routes_of(cfg_al)

        # Single & multi-step expansion with `route_via="alias"` and `alias_name`.
        c1, m1 = fogg.match_local_fast_path_ex(cfg_al, routes, "quick mute")
        self.assertEqual(c1, [("volume", {"change": "mute"})])
        self.assertEqual(m1, {"route_via": "alias", "alias_name": "quick mute"})

        c2, m2 = fogg.match_local_fast_path_ex(cfg_al, routes, "focus mode")
        self.assertEqual(c2, [("volume", {"change": "mute"}), ("device", {"control": "dnd", "action": "on"})])
        self.assertEqual(m2, {"route_via": "alias", "alias_name": "focus mode"})

        # Depth=1 no-recursion & invalid step -> `alias_error` -> raises Problem.
        c_rec, _ = fogg.match_local_fast_path_ex(cfg_al, routes, "recursive alias")
        self.assertEqual(c_rec[0][0], "local_query")
        self.assertEqual(c_rec[0][1]["kind"], "alias_error")
        with self.assertRaises(fogg.Problem):
            fogg.local_query_run(cfg_al, **c_rec[0][1])

        c_bad, _ = fogg.match_local_fast_path_ex(cfg_al, routes, "broken alias")
        self.assertEqual(c_bad[0][1]["kind"], "alias_error")
        with self.assertRaises(fogg.Problem):
            fogg.local_query_run(cfg_al, **c_bad[0][1])

        # `routes.d/*.toml` merges `[aliases]` into `load_config()`.
        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "config.toml")
            rd_dir = os.path.join(td, "routes.d")
            os.makedirs(rd_dir)
            with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as sf:
                base_toml = sf.read()
            with open(cfg_path, "w", encoding="utf-8") as df:
                df.write(base_toml + '\n[aliases]\n"base alias" = "mute"\n')
            with open(os.path.join(rd_dir, "10-custom.toml"), "w", encoding="utf-8") as af:
                af.write('[aliases]\n"dropin alias" = ["mute", "night light on"]\n')
            with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
                loaded = fogg.load_config()
            self.assertIn("base alias", loaded.get("aliases", {}))
            self.assertIn("dropin alias", loaded.get("aliases", {}))

        # Upfront confirmation scan: alias with safe step 0 + risky step 1 (`lock` / `sleep`)
        # MUST prompt ONCE before step 0 and NEVER half-execute step 0!
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            state_dir = os.path.join(td, "state")
            os.makedirs(run_dir)
            os.makedirs(state_dir)
            for phrase in ("bedtime", "night sleep"):
                ran_steps = []
                with mock.patch.multiple(
                    fogg,
                    RUN=run_dir,
                    STATE_DIR=state_dir,
                    LOG=os.path.join(state_dir, "log.jsonl"),
                    overlay=mock.MagicMock(),
                    volume_run=mock.MagicMock(side_effect=lambda *a, **kw: (ran_steps.append("vol"), {"kind": "action", "label": "Volume", "silent": True})[1]),
                    run_command=mock.MagicMock(side_effect=lambda argv: ran_steps.append(argv)),
                ):
                    ev1 = fogg.handle(cfg_al, phrase, dry=False, window={"class": "foot", "title": "~"})
                    self.assertTrue(ev1.get("confirmation_pending"), phrase)
                    self.assertEqual(ran_steps, [], f"alias {phrase!r} half-executed before confirmation!")
                    self.assertIn(phrase, ev1["did"][0].get("confirm_prompt", "").lower())
                    # Saying "yes" runs ALL steps cleanly.
                    ev2 = fogg.handle(cfg_al, "yes", dry=False, window={"class": "foot", "title": "~"})
                    self.assertTrue(ev2.get("confirmed_action"), phrase)
                    self.assertEqual(len(ran_steps), 2, f"alias {phrase!r} should run both steps on yes: {ran_steps}")


class TestPhase2OmarchySystemActionsDefineWikiAndPrefetch(unittest.TestCase):
    def setUp(self):
        self.cfg = _shipped_cfg()
        self.cfg.setdefault("voice", {})["enabled"] = False
        self.cfg.setdefault("sounds", {})["enabled"] = False
        self.routes = fogg.routes_of(self.cfg)

    def test_system_action_routing_execution_and_confirmation_gates(self):
        # Sleep -> `systemctl suspend` (NEVER `omarchy-system-sleep-lock`) + confirmation gate even on legacy configs!
        self.assertEqual(fogg.match_local_fast_path(self.cfg, self.routes, "sleep computer"), [("system_action", {"kind": "sleep"})])
        self.assertEqual(fogg.match_local_fast_path(self.cfg, self.routes, "suspend system"), [("system_action", {"kind": "sleep"})])
        # `"go to sleep"` MUST NOT trigger `system_action:sleep` (reserved for wake_word via LLM)!
        self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, "go to sleep"))

        legacy_cfg = {"harness": {"confirm_destructive": True}}
        sa_spec = fogg._system_action_route_spec()
        sleep_risk = fogg.classify_risky_action(legacy_cfg, sa_spec, {"kind": "sleep"}, "sleep computer")
        self.assertIsNotNone(sleep_risk)
        self.assertEqual(sleep_risk["reason"], "action:system_action:sleep")
        shell_risk = fogg.classify_risky_action(legacy_cfg, sa_spec, {"kind": "restart", "target": "shell"}, "restart shell")
        self.assertIsNotNone(shell_risk)
        self.assertEqual(shell_risk["reason"], "action:system_action:restart_shell")
        # Non-destructive restarts do NOT require confirmation.
        self.assertIsNone(fogg.classify_risky_action(legacy_cfg, sa_spec, {"kind": "restart", "target": "audio"}, "restart audio"))

        # Defense-in-depth inside system_action_run + exact command verification.
        with self.assertRaises(fogg.Problem):
            fogg.system_action_run(self.cfg, kind="sleep", dry=False, confirmed=False)
        ran = []
        with mock.patch.object(fogg, "run_command", side_effect=lambda argv: ran.append(argv)), \
             mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"):
            fogg.system_action_run(self.cfg, kind="sleep", dry=False, confirmed=True)
            fogg.system_action_run(self.cfg, kind="restart", target="audio")
            fogg.system_action_run(self.cfg, kind="restart", target="bluetooth")
            fogg.system_action_run(self.cfg, kind="restart", target="wifi")
            fogg.system_action_run(self.cfg, kind="capture", target="ocr")
            fogg.system_action_run(self.cfg, kind="capture", target="qr")
            fogg.system_action_run(self.cfg, kind="capture", target="record")
            fogg.system_action_run(self.cfg, kind="capture", target="record_stop")
            fogg.system_action_run(self.cfg, kind="menu", target="clipboard")
            fogg.system_action_run(self.cfg, kind="menu", target="emoji")
            fogg.system_action_run(self.cfg, kind="dock", op="position", value="left")
            fogg.system_action_run(self.cfg, kind="text_size", op="set", value="14")
        self.assertEqual(ran[0], ["systemctl", "suspend"])
        self.assertFalse(any("omarchy-system-sleep-lock" in cmd for cmd in ran))
        self.assertIn(["omarchy-restart-audio"], ran)
        self.assertIn(["omarchy-restart-bluetooth"], ran)
        self.assertIn(["omarchy-restart-wifi"], ran)
        self.assertIn(["omarchy-capture-text"], ran)
        self.assertIn(["omarchy-capture-qr"], ran)
        self.assertIn(["omarchy-capture-screenrecording"], ran)
        self.assertIn(["omarchy-capture-screenrecording", "--stop-recording"], ran)
        self.assertIn(["omarchy-menu-clipboard"], ran)
        self.assertIn(["omarchy-menu-emoji"], ran)
        self.assertIn(["omarchy-dock", "position", "left"], ran)
        self.assertIn(["omarchy-display-text-size", "14"], ran)

        # Anchored display text_size vs bare `"font size"` / `"bigger text"` negatives.
        self.assertEqual(
            fogg.match_local_fast_path(self.cfg, self.routes, "set display text size to 14"),
            [("system_action", {"kind": "text_size", "op": "set", "value": "14"})],
        )
        for neg in ("font size 14", "bigger font size", "set font size to 16", "restart"):
            self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, neg), neg)

    def test_define_wiki_cache_fallback_and_coding_rejections(self):
        self.assertEqual(
            fogg.match_local_fast_path(self.cfg, self.routes, "define ephemeral"),
            [("local_query", {"kind": "define", "target": "ephemeral"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(self.cfg, self.routes, "wiki PipeWire"),
            [("local_query", {"kind": "wiki", "target": "PipeWire"})],
        )
        # Coding syntax & programming questions MUST NOT hijack define/wiki.
        for neg in (
            "define foo_bar",
            "define std::vector",
            "what does async mean in python?",
            "what does flex mean in css?",
            "what is a closure?",
            "who is Linus Torvalds?",
        ):
            self.assertIsNone(fogg.match_local_fast_path(self.cfg, self.routes, neg), neg)

        with tempfile.TemporaryDirectory() as td:
            # 1) Cache hit (0 network).
            fogg._lookup_cache_put("define", "ephemeral", "ephemeral (adjective): Lasting for a very short time.", state_dir=td)
            fogg._lookup_cache_put("wiki", "pipewire", "PipeWire is a server for handling audio and video streams on Linux.", state_dir=td)
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("urllib.request.urlopen", side_effect=AssertionError("cache hit must not hit network")):
                r_def = fogg.local_query_run(self.cfg, kind="define", target="ephemeral")
                r_wiki = fogg.local_query_run(self.cfg, kind="wiki", target="PipeWire")
            self.assertIn("Lasting for a very short time", r_def["answer"])
            self.assertIn("PipeWire is a server", r_wiki["answer"])

            # 2) Timeout / disambiguation falls back seamlessly to `web_lookup`.
            disambig = io.BytesIO(json.dumps({"type": "disambiguation", "extract": "Mercury may refer to:"}).encode())
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("urllib.request.urlopen", side_effect=TimeoutError("1.2s timeout")), \
                 mock.patch.object(fogg, "web_lookup", return_value=("Fallback definition.", {"source": "web"})) as m_web:
                r_fb = fogg.local_query_run(self.cfg, kind="define", target="serendipity")
            self.assertEqual(r_fb["answer"], "Fallback definition.")
            m_web.assert_called_once()

            class _Resp:
                def __enter__(self): return disambig
                def __exit__(self, *a): return False
            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch("urllib.request.urlopen", return_value=_Resp()), \
                 mock.patch.object(fogg, "web_lookup", return_value=("Mercury is the closest planet.", {"source": "web"})) as m_web2:
                r_dis = fogg.local_query_run(self.cfg, kind="wiki", target="Mercury")
            self.assertEqual(r_dis["answer"], "Mercury is the closest planet.")
            m_web2.assert_called_once()

    def test_speculative_prefetch_local_only_no_network_and_dedupe(self):
        fogg._SPEC_SEEN.clear()
        fogg._SPEC_CACHE.clear()
        local_cfg = copy.deepcopy(self.cfg)
        local_cfg.setdefault("model", {})["provider"] = "local"
        with tempfile.TemporaryDirectory() as td:
            ran_evt = threading.Event()
            calls = []

            def _fake_brightness(use_cache=True):
                calls.append(("brightness", use_cache))
                ran_evt.set()
                return "72%"

            with mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch.object(fogg, "_read_brightness_fast", side_effect=_fake_brightness), \
                 mock.patch.object(fogg, "_weather_fetch_live", side_effect=AssertionError("speculative weather network forbidden")), \
                 mock.patch.object(fogg, "_define_lookup", side_effect=AssertionError("speculative define network forbidden")), \
                 mock.patch.object(fogg, "_wiki_lookup", side_effect=AssertionError("speculative wiki network forbidden")), \
                 mock.patch("urllib.request.urlopen", side_effect=AssertionError("speculative prefetch must never hit network")):
                # External-service partials MUST NEVER prefetch before submission (cloud or local mode).
                for cfg_case in (self.cfg, local_cfg):
                    for ext_partial in (
                        "weather in",
                        "weather in Tokyo",
                        "what's the weather",
                        "define ephemeral",
                        "wiki PipeWire",
                    ):
                        self.assertFalse(
                            fogg.maybe_speculative_prefetch(cfg_case, self.routes, ext_partial, session_id="s1"),
                            ext_partial,
                        )
                        fogg._maybe_wake_speculative_prefetch(
                            cfg_case, self.routes, f"fogg {ext_partial}", fogg.wake_pattern(cfg_case), session_id="w1",
                        )
                # Mutating commands MUST NOT prefetch.
                self.assertFalse(fogg.maybe_speculative_prefetch(self.cfg, self.routes, "mute", session_id="s1"))
                self.assertFalse(fogg.maybe_speculative_prefetch(self.cfg, self.routes, "lock screen", session_id="s1"))
                # Strictly on-device local hardware probe triggers ONCE per session (second identical call deduped).
                self.assertTrue(fogg.maybe_speculative_prefetch(self.cfg, self.routes, "what is the brightness", session_id="s1"))
                self.assertFalse(fogg.maybe_speculative_prefetch(self.cfg, self.routes, "what is the brightness", session_id="s1"))
                self.assertTrue(ran_evt.wait(timeout=2.0))
            self.assertEqual(calls, [("brightness", False)])

    def test_web_disabled_blocks_define_wiki_and_weather_network(self):
        cfg_off = copy.deepcopy(self.cfg)
        cfg_off.setdefault("web", {})["enabled"] = False
        for phrase in ("define ephemeral", "wiki PipeWire", "weather in Tokyo"):
            self.assertIsNone(fogg.match_local_fast_path(cfg_off, self.routes, phrase), phrase)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("web disabled must not hit network")):
            with self.assertRaises(fogg.Problem):
                fogg.local_query_run(cfg_off, kind="define", target="ephemeral")
            with self.assertRaises(fogg.Problem):
                fogg.local_query_run(cfg_off, kind="wiki", target="PipeWire")

    def test_history_and_audit_route_via_telemetry(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "log.jsonl")
            entries = [
                {"time": "2026-12-16 12:00:00", "heard": "volume up", "fast_path": True, "route_via": "fast_path",
                 "model_ms": 0, "did": [{"route": "volume", "args": {"change": "up"}}]},
                {"time": "2026-12-16 12:01:00", "heard": "it's way too loud right now", "fast_path": True,
                 "route_via": "semantic", "semantic_ms": 2.4, "semantic_score": 0.81, "model_ms": 0,
                 "did": [{"route": "volume", "args": {"change": "down"}}]},
                {"time": "2026-12-16 12:02:00", "heard": "focus mode", "fast_path": True,
                 "route_via": "alias", "alias_name": "focus mode", "model_ms": 0,
                 "did": [{"route": "volume", "args": {"change": "mute"}}]},
                {"time": "2026-12-16 12:03:00", "heard": "what is a closure?", "fast_path": False,
                 "route_via": "llm", "model_ms": 1800,
                 "did": [{"route": "answer", "args": {"text": "A closure captures outer scope."}}]},
            ]
            with open(log_path, "w", encoding="utf-8") as fh:
                for ev in entries:
                    fh.write(json.dumps(ev) + "\n")
            with mock.patch.object(fogg, "LOG", log_path):
                hist = fogg.conversation_history(limit=10)
            by_h = {t["heard"]: t for t in hist}
            self.assertEqual(by_h["it's way too loud right now"]["route_via"], "semantic")
            self.assertEqual(by_h["it's way too loud right now"]["semantic_ms"], 2)
            self.assertEqual(by_h["it's way too loud right now"]["semantic_score"], 0.81)
            self.assertEqual(by_h["focus mode"]["route_via"], "alias")
            self.assertEqual(by_h["focus mode"]["alias_name"], "focus mode")

            rep = fogg.audit_fast_path(log_path=log_path, cfg=self.cfg)
            self.assertEqual(rep["route_via_counts"].get("fast_path"), 1)
            self.assertEqual(rep["route_via_counts"].get("semantic"), 1)
            self.assertEqual(rep["route_via_counts"].get("alias"), 1)
            self.assertEqual(rep["route_via_counts"].get("llm"), 1)


if __name__ == "__main__":
    unittest.main()
