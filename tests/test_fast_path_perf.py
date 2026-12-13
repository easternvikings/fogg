import importlib.machinery
import importlib.util
import os
import sys
import tempfile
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
        for phrase in ("night light", "toggle night light", "night light on", "night light off"):
            self._assert_fp(phrase, "nightlight", {})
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
            # Questions & question heads
            "fullscreen?",
            "is bluetooth on",
            "can you open firefox",
            "what is the brightness",
            "do I have any timers",
            "should I close this window",
            "how do I change the theme",
            "where is my note",
            # Conjunctions / multi-clause
            "open firefox and mute",
            "fullscreen then close window",
            "brightness up or down",
            "mute mic if talking",
            "note buy milk and eggs",
            "move top bar to bottom and mute",
            # open_app exclusions & ambiguous prefixes
            "open tutorial",
            "open a new tab",
            "open this file",
            "open google",
            "open nonexistentapp",
            "open https://example.com",
            "launch settings",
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
        # Shipped prompt hits diet target (<= 9,600 chars).
        self.assertLessEqual(len(prompt1), 9600, f"instructions() too large: {len(prompt1)} chars")
        # Apps are NOT injected by instructions(), while direct route_menu(routes, apps) still renders them.
        self.assertNotIn("ZzzUniqueAppSentinel", prompt1)
        direct_menu = fogg.route_menu(routes, sentinel_apps)
        self.assertIn("ZzzUniqueAppSentinel (CustomWidget)", direct_menu)
        # All CORE_BEHAVIOR_RULES remain verbatim.
        for rule in fogg.CORE_BEHAVIOR_RULES:
            self.assertIn(rule, prompt1)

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

            # Ambiguous depth-2 (`pola` in both Work and models), bare depth-2 (`open fogg`),
            # bare `open home`, unknown folders, and excluded phrases must NOT fast-path.
            for neg in (
                "open the pola folder",
                "open fogg",
                "open home",
                "open the nonexistent folder",
                "open tutorial",
                "open this file",
                "open https://example.com",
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


if __name__ == "__main__":
    unittest.main()
