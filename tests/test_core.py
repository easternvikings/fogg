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


class TestConfigAndRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp_state = tempfile.TemporaryDirectory()
        self.state_patcher = mock.patch.object(fogg, "STATE_DIR", self.tmp_state.name)
        self.state_patcher.start()

    def tearDown(self):
        self.state_patcher.stop()
        self.tmp_state.cleanup()

    def test_module_paths_are_sandboxed_from_live_desktop(self):
        sandbox_root = os.path.realpath(_TEST_SANDBOX.name)
        for attr in ("RUNTIME", "RUN", "CONFIG_DIR", "SOCK", "LOG"):
            val = os.path.realpath(getattr(fogg, attr))
            self.assertTrue(
                val.startswith(sandbox_root + os.sep),
                f"fogg.{attr} ({val}) must stay inside test sandbox ({sandbox_root})",
            )

    def test_repo_config_loads_and_routes(self):
        repo_cfg = os.path.join(HERE, "config.toml")
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": repo_cfg}):
            cfg = fogg.load_config()
            self.assertEqual(cfg["_path"], repo_cfg)
            self.assertFalse(fogg.self_improve_enabled(cfg))
            routes = fogg.routes_of(cfg)
            self.assertIn("answer", routes)
            self.assertIn("web_search", routes)
            self.assertIn("stay", routes)
            self.assertIn("followup_window", routes)
            self.assertIn("caption_bubble", routes)
            self.assertIn("barge_in", routes)
            self.assertIn("media_check", routes)
            self.assertNotIn("audio_duck", routes)
            self.assertIn("music_player", routes)
            self.assertIn("voice", routes)
            self.assertIn("logs", routes)
            self.assertIn("vision", routes)
            self.assertIn("clipboard", routes)
            self.assertIn("web_answer", routes)
            self.assertIn("windows", routes)
            self.assertIn("watch", routes)
            self.assertIn("device", routes)
            self.assertIn("notes", routes)
            self.assertIn("timer", routes)
            self.assertIn("model", routes)
            self.assertIn("harness", routes)
            self.assertIn("task", routes)
            self.assertIn("memory", routes)
            self.assertIn("bug_report", routes)
            self.assertIn("setup_wizard", routes)
            self.assertIn("tray_icon", routes)
            self.assertIn("audio_enhance", routes)
            self.assertIn("dictation", routes)
            self.assertIn("talkback", routes)
            self.assertIn("open_folder", routes)
            self.assertIn("desktop", routes)
            self.assertIn("gpu_idle_timeout", routes)
            self.assertNotIn("evolve", routes)
            self.assertNotIn("learn", routes)
            self.assertEqual(len(routes), 48)

    def test_routes_d_dropins_append_override_and_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.toml")
            routes_d = os.path.join(tmp, "routes.d")
            os.makedirs(routes_d)
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('[[route]]\nname = "keep"\naction = "none"\n'
                        '[[route]]\nname = "replace_me"\ndescription = "old"\naction = "none"\n'
                        '[[route]]\nname = "disable_me"\naction = "none"\n')
            with open(os.path.join(routes_d, "10-custom.toml"), "w", encoding="utf-8") as f:
                f.write('[[route]]\nname = "added"\ndescription = "from drop-in"\naction = "none"\n'
                        '[[route]]\nname = "replace_me"\ndescription = "new"\naction = "none"\n'
                        '[[route]]\nname = "disable_me"\nenabled = false\n')
            with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
                cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertEqual(list(routes), ["keep", "replace_me", "added"])
            self.assertEqual(routes["replace_me"]["description"], "new")
            self.assertEqual(len(cfg["_routes_d"]), 1)

            # Invalid drop-in raises Problem.
            with open(os.path.join(routes_d, "20-bad.toml"), "w", encoding="utf-8") as f:
                f.write("[[route\nbroken = ")
            with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
                with self.assertRaises(fogg.Problem):
                    fogg.load_config()

    def test_disabled_routes_are_skipped(self):
        cfg = {
            "route": [
                {"name": "one", "action": "none"},
                {"name": "two", "action": "none", "enabled": False},
                {"name": "three", "action": "none", "enabled": True},
            ]
        }
        self.assertEqual(list(fogg.routes_of(cfg)), ["one", "three"])

    def test_invalid_toml_raises_problem(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("[model\nbroken = ")
            bad_path = f.name
        try:
            with mock.patch.dict(os.environ, {"FOGG_CONFIG": bad_path}):
                with self.assertRaises(fogg.Problem):
                    fogg.load_config()
        finally:
            os.unlink(bad_path)

    def test_arg_specs_normalizes_short_and_long_forms(self):
        route = {
            "name": "demo",
            "args": {
                "text": "some text",
                "count": {"description": "how many", "type": "integer", "optional": True},
            },
        }
        specs = fogg.arg_specs(route)
        self.assertEqual(specs["text"], {"description": "some text"})
        self.assertEqual(specs["count"]["type"], "integer")
        self.assertTrue(specs["count"]["optional"])

    def test_provider_and_openai_settings_legacy_support(self):
        self.assertEqual(fogg.provider_of({}), "claude")
        self.assertEqual(fogg.provider_of({"model": {"provider": "openai"}}), "openai")
        self.assertEqual(fogg.provider_of({"model": {"endpoint": "http://127.0.0.1:8080/v1"}}), "openai")
        legacy = {"model": {"endpoint": "http://localhost:8080/v1", "model": "local"}}
        self.assertEqual(fogg.openai_settings(legacy)["model"], "local")
        modern = {"model": {"provider": "openai", "openai": {"model": "m2"}}}
        self.assertEqual(fogg.openai_settings(modern)["model"], "m2")

    def test_wake_settings_defaults_and_overrides(self):
        with mock.patch.object(fogg, "aec_device", return_value="fogg-echo-cancel-source"), \
             mock.patch("os.path.exists", return_value=True):
            auto_cpu = fogg.wake_settings({})
        self.assertFalse(auto_cpu["enabled"])
        self.assertFalse(fogg.wake_enabled({}))
        self.assertTrue(fogg.wake_enabled({"wake": {"enabled": True}}))
        self.assertTrue(auto_cpu["model"].endswith("ggml-base.en.bin"))
        self.assertFalse(auto_cpu["gpu"])
        self.assertEqual(auto_cpu["threads"], 8)
        self.assertEqual(auto_cpu["device"], "fogg-echo-cancel-source")
        self.assertIn("--device=fogg-echo-cancel-source", auto_cpu["source"])
        self.assertEqual(auto_cpu["vad_threshold"], 0.35)
        self.assertEqual(auto_cpu["min_level"], 0.0003)
        self.assertEqual(auto_cpu["check_s"], 0.65)
        self.assertEqual(auto_cpu["max_check_s"], 4.5)
        self.assertIn("Assistant name: Fogg", auto_cpu["hint"])
        # A short pause is enough, a longer one after a sentence left hanging;
        # speaking over fogg's voice only with the echo-cancelled microphone.
        self.assertEqual(auto_cpu["pause_s"], 0.6)
        self.assertEqual(auto_cpu["unfinished_s"], 1.6)
        self.assertTrue(auto_cpu["barge_in"])

        with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False), \
             mock.patch("os.path.exists", return_value=False), \
             mock.patch("os.path.isfile", return_value=False):
            fallback = fogg.wake_settings({})
        self.assertTrue(fallback["model"].endswith("ggml-base.en.bin"))
        self.assertFalse(fallback["gpu"])
        self.assertEqual(fallback["threads"], 8)
        self.assertEqual(fallback["device"], "@DEFAULT_SOURCE@")
        self.assertEqual(fallback["min_level"], 0.001)
        self.assertFalse(fallback["barge_in"])
        self.assertEqual(fallback["barge_x"], 3.6)
        with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
             mock.patch.object(fogg, "output_is_headphones", return_value=True), \
             mock.patch("os.path.exists", return_value=False):
            hp_auto = fogg.wake_settings({})
        self.assertTrue(hp_auto["barge_in"])
        self.assertTrue(hp_auto["headphones"])
        self.assertEqual(hp_auto["barge_x"], 1.6)
        self.assertTrue(fogg.wake_settings({"wake": {"device": "my-mic", "barge_in": True}})["barge_in"])
        self.assertFalse(fogg.wake_settings({"wake": {"device": fogg.AEC_SOURCE, "barge_in": False}})["barge_in"])

        custom = fogg.wake_settings({"wake": {"gpu": False, "threads": 6, "vad_threshold": 0.65, "max_check_s": 3.5, "device": "my-mic"}})
        self.assertFalse(custom["gpu"])
        self.assertEqual(custom["threads"], 6)
        self.assertEqual(custom["vad_threshold"], 0.65)
        self.assertEqual(custom["max_check_s"], 3.5)
        self.assertIn("--device=my-mic", custom["source"])


class TestStaleHush(unittest.TestCase):
    """A leftover hush=stop must not silence every later reply."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(fogg, "RUN", self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_stop_older_than_turn_is_ignored_and_cleared(self):
        fogg.write("hush", "stop")
        old = time.time() - 30
        os.utime(fogg.path("hush"), (old, old))
        self.assertEqual(fogg.read_hush(fogg.now_ms()), "")
        self.assertFalse(os.path.exists(fogg.path("hush")))

    def test_stop_written_during_turn_counts(self):
        began = fogg.now_ms() - 1000
        fogg.write("hush", "stop")
        self.assertEqual(fogg.read_hush(began), "stop")

    def test_mute_while_silent_leaves_no_stop_and_unmute_clears_one(self):
        with mock.patch.object(fogg, "apply_setting"), \
             mock.patch.object(fogg, "speaking_now", return_value=False):
            fogg.set_voice_persisted(False, {})
            self.assertEqual(fogg.read("hush"), "")
            fogg.write("hush", "stop")
            fogg.set_voice_persisted(True, {})
            self.assertEqual(fogg.read("hush"), "")

    def test_mute_while_speaking_stops_the_voice(self):
        with mock.patch.object(fogg, "apply_setting"), \
             mock.patch.object(fogg, "speaking_now", return_value=True):
            fogg.set_voice_persisted(False, {})
            self.assertEqual(fogg.read("hush"), "stop")


class TestParseReply(unittest.TestCase):
    ROUTES = {"volume": {}, "answer": {}, "nightlight": {}, "web_search": {}}

    def test_plain_json_and_bare_route(self):
        self.assertEqual(
            fogg.parse_reply('{"route": "volume", "args": {"change": "down"}}', self.ROUTES),
            [("volume", {"change": "down"})],
        )
        self.assertEqual(
            fogg.parse_reply('{"route": "nightlight"}', self.ROUTES),
            [("nightlight", {})],
        )

    def test_code_fences_think_blocks_and_prose(self):
        text = '<think>User wants volume down.</think>\nSure:\n```json\n{"route": "volume", "args": {"change": "down"}}\n```'
        self.assertEqual(fogg.parse_reply(text, self.ROUTES), [("volume", {"change": "down"})])

    def test_steps_and_unknown_routes_filtered(self):
        text = json.dumps(
            {
                "steps": [
                    {"route": "volume", "args": {"change": "mute"}},
                    {"route": "nonexistent", "args": {"x": 1}},
                    {"route": "answer", "args": {"text": "Canberra."}},
                ]
            }
        )
        self.assertEqual(
            fogg.parse_reply(text, self.ROUTES),
            [("volume", {"change": "mute"}), ("answer", {"text": "Canberra."})],
        )

    def test_malformed_args_and_garbage(self):
        self.assertEqual(fogg.parse_reply('{"route": "nightlight", "args": "oops"}', self.ROUTES), [("nightlight", {})])
        self.assertEqual(fogg.parse_reply("not json at all", self.ROUTES), [])
        self.assertEqual(fogg.parse_reply("", self.ROUTES), [])


class TestResolveArgsAndFill(unittest.TestCase):
    def test_resolve_required_optional_integer_and_map(self):
        route = {
            "name": "test_route",
            "args": {
                "change": {"map": {"up": "raise", "down": "lower"}},
                "steps": {"type": "integer"},
                "note": {"description": "extra", "optional": True},
            },
        }
        values, shown = fogg.resolve_args(route, {"change": "UP", "steps": "3.0"})
        self.assertEqual(values, {"change": "raise", "steps": "3", "note": ""})
        self.assertEqual(shown, {"change": "UP", "steps": "3", "note": ""})

        with self.assertRaises(fogg.Problem):
            fogg.resolve_args(route, {"change": "sideways", "steps": 1})
        with self.assertRaises(fogg.Problem):
            fogg.resolve_args(route, {"change": "up", "steps": "three"})
        with self.assertRaises(fogg.Problem):
            fogg.resolve_args(route, {"change": "up"})

    def test_fill_placeholders_and_url_encoding(self):
        out = fogg.fill(
            "https://duckduckgo.com/?q={query|url}&raw={query}&all={heard}&keep={other}",
            {"query": "flights to Berlin & Munich"},
            "search for flights",
        )
        self.assertEqual(
            out,
            "https://duckduckgo.com/?q=flights%20to%20Berlin%20%26%20Munich&raw=flights to Berlin & Munich&all=search for flights&keep={other}",
        )


class TestFindApp(unittest.TestCase):
    APPS = [
        {"id": "obsidian.desktop", "name": "Obsidian", "wmclass": "obsidian", "extra": "notes markdown"},
        {"id": "omacalc.desktop", "name": "Omacalc", "wmclass": "omacalc", "extra": "calculator math"},
        {"id": "chromium.desktop", "name": "Chromium", "wmclass": "chromium", "extra": "web browser"},
        {"id": "chromium-dev.desktop", "name": "Chromium Dev", "wmclass": "chromium", "extra": "browser"},
    ]

    def test_matching_precedence_and_fuzzy(self):
        self.assertEqual(fogg.find_app(self.APPS, "obsidian")["id"], "obsidian.desktop")
        self.assertEqual(fogg.find_app(self.APPS, "Chrom")["id"], "chromium.desktop")
        self.assertEqual(fogg.find_app(self.APPS, "calculator")["id"], "omacalc.desktop")
        self.assertEqual(fogg.find_app(self.APPS, "obsidan")["id"], "obsidian.desktop")
        self.assertIsNone(fogg.find_app(self.APPS, ""))
        self.assertIsNone(fogg.find_app(self.APPS, "zzzz-not-installed"))

    def test_route_menu_includes_generic_names(self):
        menu = fogg.route_menu(
            {"open_app": {"action": "launch", "description": "Open app", "args": {"name": "its name"}}},
            [
                {"name": "Omacalc", "generic": "Calculator"},
                {"name": "Print Settings", "generic": "Print Settings"},
                {"name": "Obsidian", "generic": ""},
            ],
        )
        self.assertIn("Omacalc (Calculator)", menu)
        self.assertIn("Print Settings", menu)
        self.assertNotIn("Print Settings (Print Settings)", menu)
        self.assertIn("Obsidian", menu)


class TestContextMemoryAndNote(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            LOG=self.log_path,
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_recent_exchanges_filters_expired_and_caps_turns(self):
        now = time.time()
        entries = [
            {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 500)), "heard": "old", "did": [{"route": "answer", "args": {"text": "old"}}]},
            {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 30)), "heard": "marathon?", "did": [{"route": "answer", "args": {"text": "42.2 km."}}]},
            {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 10)), "heard": "mute", "did": [{"route": "volume", "args": {"change": "mute"}}]},
        ]
        with open(self.log_path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

        out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 4}})
        self.assertNotIn("old", out)
        self.assertIn("you said: 42.2 km.", out)
        self.assertIn('you did: volume {"change": "mute"}', out)
        self.assertEqual(fogg.recent_exchanges({"conversation": {"memory_s": 0}}), "")

    def test_cmd_note_and_question_context(self):
        self.assertEqual(fogg.cmd_note(["--for", "60", "Quiz is active."]), 0)
        self.assertEqual(fogg.going_on(), "Quiz is active.")

        fogg.write("stay")
        q = fogg.question("first", {"class": "foot", "title": "~"}, history="- 5 s ago the user said: start")
        self.assertIn("Earlier, already dealt with:", q)
        self.assertIn("You are staying:", q)
        self.assertIn("Going on: Quiz is active.", q)
        self.assertIn("Focused window: foot | ~", q)
        self.assertIn("Heard: first", q)

        # Clear note.
        self.assertEqual(fogg.cmd_note([]), 0)
        self.assertEqual(fogg.going_on(), "")

        # Expired note ignored.
        fogg.write("note", json.dumps({"text": "stale", "until": time.time() - 10}))
        self.assertEqual(fogg.going_on(), "")

        # Invalid --for fails cleanly.
        with mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(fogg.cmd_note(["--for", "not-a-number", "hi"]), 1)


class TestPerformAndDryCLI(unittest.TestCase):
    def test_perform_dry_actions(self):
        cfg = {"typing": {"append": " "}}

        r_ans = fogg.perform(cfg, {"name": "answer", "action": "answer", "args": {"text": "t"}}, {"text": "42"}, "q", dry=True)
        self.assertEqual(r_ans, {"label": "42", "kind": "answer"})

        r_type = fogg.perform(cfg, {"name": "type", "action": "type", "args": {"text": {"optional": True}}}, {}, "hello", dry=True)
        self.assertEqual(r_type["typed"], "hello ")

        r_run = fogg.perform(
            cfg,
            {"name": "web_search", "args": {"query": "q"}, "run": ["browser", "https://example.com/?q={query|url}"], "label": "Searching · {query}"},
            {"query": "a b"},
            "search a b",
            dry=True,
        )
        self.assertEqual(r_run["command"], ["browser", "https://example.com/?q=a%20b"])
        self.assertEqual(r_run["label"], "Searching · a b")

        r_none = fogg.perform(cfg, {"name": "ignore", "action": "none"}, {}, "uh", dry=True)
        self.assertEqual(r_none["kind"], "none")

        r_stay = fogg.perform(cfg, {"name": "stay", "action": "stay", "args": {"state": {"map": {"on": "on", "off": "off"}}}}, {"state": "on"}, "stay", dry=True)
        self.assertIn("Staying", r_stay["label"])

        # Long label is truncated to 90 chars.
        long_q = "x" * 120
        r_long = fogg.perform(cfg, {"name": "web_search", "args": {"query": "q"}, "run": ["echo", "{query}"], "label": "Search {query}"}, {"query": long_q}, long_q, dry=True)
        self.assertLessEqual(len(r_long["label"]), 90)
        self.assertTrue(r_long["label"].endswith("…"))

    def test_cmd_do_dry_and_invalid_route(self):
        cfg = {
            "route": [
                {
                    "name": "volume",
                    "run": ["omarchy-audio-output-volume", "{change}"],
                    "label": "Volume · {change}",
                    "args": {"change": {"map": {"down": "lower"}}},
                }
            ]
        }
        buf = io.StringIO()
        with mock.patch("sys.stdout", new=buf):
            code = fogg.cmd_do(cfg, ["-n", "volume", "change=down"])
        self.assertEqual(code, 0)
        self.assertIn("lower", buf.getvalue())

        with mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(fogg.cmd_do(cfg, ["-n", "unknown"]), 1)


class TestHelpLayout(unittest.TestCase):
    def test_top_level_help_sections_alignment_and_width(self):
        import re
        plain = fogg.format_help(color=False)
        colored = fogg.format_help(color=True)
        self.assertEqual(plain, re.sub(r"\x1b\[[0-9;]*m", "", colored))
        self.assertIn("Fogg — voice layer for Omarchy & Hyprland", plain)
        for heading in ("Usage:", "Core:", "Setup & Config:", "Voice & Services:",
                        "Diagnostics:", "Skills & Agent:", "Overlay & Scripting:"):
            self.assertIn(heading, plain)
        for line in plain.splitlines():
            self.assertLessEqual(len(line), 80, f"Help line exceeds 80 cols: {line!r}")

    def test_help_covers_every_public_command_in_main(self):
        import ast
        with open(os.path.join(HERE, "fogg_core", "harness_cli.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        public_cmds = set()
        for node in ast.walk(main_fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id in ("no_cfg", "dispatch") and isinstance(node.value, ast.Dict):
                    for k in node.value.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str) and not k.value.startswith("_"):
                            public_cmds.add(k.value)
        self.assertTrue(public_cmds)
        missing = sorted(public_cmds - set(fogg._HELP_INDEX))
        self.assertEqual(missing, [], f"Commands missing from HELP_SECTIONS: {missing}")

    def test_main_help_subcommand_flags_and_aliases(self):
        import contextlib
        for argv in ([], ["-h"], ["--help"], ["help"], ["help", "--help"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fogg.main(argv)
            self.assertEqual(rc, 0)
            self.assertIn("Usage:", buf.getvalue())
            self.assertIn("Core:", buf.getvalue())

        for argv, expected in (
            (["help", "voice"], "fogg voice"),
            (["voice", "--help"], "fogg voice"),
            (["device", "-h"], "fogg device audio"),
            (["help", "setup"], "fogg tutorial"),
            (["help", "unmute"], "fogg mute"),
            (["up", "--help"], "fogg down | up"),
            (["show", "--help"], "--heard"),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fogg.main(argv)
            self.assertEqual(rc, 0)
            self.assertIn(expected, buf.getvalue())

    def test_unknown_command_suggests_close_match_without_wall(self):
        import contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = fogg.main(["help", "statsu"])
        self.assertEqual(rc, 1)
        out = err.getvalue()
        self.assertIn("Unknown command: statsu", out)
        self.assertIn("Did you mean: status?", out)
        self.assertLessEqual(len(out.splitlines()), 4)


class TestThreeTierMemory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-mem-")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patches = [
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", self.log_path),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_tier1_working_state_overwrite_side_command_immunity_and_auto_archive(self):
        cfg = {
            "conversation": {"memory_s": 180, "turns": 4},
            "memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 2700},
        }
        s1 = fogg.memory_update_slot(
            cfg,
            goal="Fix blurry external monitor scaling in Hyprland",
            cwd="/home/teo/.config/hypr",
            provider="claude",
            session_id="sid-1",
            files_touched=["monitors.conf"],
            tools=["Read: Reading monitors.conf…", "Bash: hyprctl monitors"],
            findings=["DP-2 is 3840x2160 at scale 1.5"],
            next_step="Switch DP-2 to scale 2",
            last_answer="DP-2 is currently at scale 1.5. Want me to switch it to 2?",
        )
        self.assertEqual(s1["status"], "waiting_user")
        slot_id = s1["id"]

        # Repeated overwrites on the same slot stay strictly bounded (no append clog).
        for i in range(15):
            s_upd = fogg.memory_update_slot(
                cfg,
                slot_id=slot_id,
                tools=[f"Bash: step {i}"],
                files_touched=[f"file_{i}.conf"],
                findings=[f"finding {i} " + ("x" * 160)],
                last_answer=f"Checked step {i}.",
            )
        self.assertLessEqual(len(s_upd["files_touched"]), 8)
        self.assertLessEqual(len(s_upd["recent_actions"]), 6)
        self.assertLessEqual(len(s_upd["findings"]), 6)
        rendered = fogg.memory_harness_context(cfg, s_upd)
        self.assertLessEqual(len(rendered), 1200)

        # Simulate 5 quick side-commands pushing earlier exchanges out of the 4-turn rolling window.
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(self.log_path, "w", encoding="utf-8") as fh:
            for k in range(5):
                fh.write(json.dumps({
                    "time": now_str,
                    "heard": f"quick command {k}",
                    "did": [{"route": "answer", "args": {"text": f"ok {k}"}}],
                }) + "\n")
        hist = fogg.recent_exchanges(cfg)
        self.assertNotIn("blurry external monitor", hist)

        # Router prompt STILL sees the active working task despite 5 side-commands.
        q = fogg.question("yeah switch it to 2", {"class": "foot", "title": "~"}, history=hist, cfg=cfg)
        self.assertIn("Active tasks", q)
        self.assertIn("Fix blurry external monitor scaling", q)
        self.assertIn(slot_id, q)

        # Marking status="done" archives the slot into Tier 3 SQLite FTS5 and removes it from Tier 1.
        fogg.memory_update_slot(
            cfg, slot_id=slot_id,
            state_hint={"status": "done", "findings": ["Switched DP-2 to scale 2"]},
            last_answer="Switched DP-2 to scale 2.",
        )
        self.assertEqual(fogg.memory_working_slots(cfg), [])
        self.assertEqual(fogg.memory_router_context(cfg), "")
        hits = fogg.memory_search(cfg, "Hyprland monitor scaling")
        self.assertEqual(len(hits), 1)
        self.assertIn("Fix blurry external monitor scaling", hits[0]["goal"])
        self.assertIn("Switched DP-2 to scale 2", hits[0]["summary"])

    def test_tier1_ttl_expiry_auto_archives(self):
        cfg = {"memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 60}}
        slot = fogg.memory_update_slot(cfg, goal="Debug PipeWire echo cancel", last_answer="Checking nodes.")
        # Backdate updated_at past TTL.
        data = fogg._memory_load_raw()
        data["slots"][0]["updated_at"] = time.time() - 120
        fogg._memory_save_raw(data)

        self.assertEqual(fogg.memory_working_slots(cfg), [])
        hits = fogg.memory_search(cfg, "PipeWire echo")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["task_id"], slot["id"])

    def test_delta_gate_strips_fogg_state_tag_across_chunks(self):
        emitted = []
        gate = fogg._HarnessDeltaGate(emitted.append)
        chunks = [
            "DP-2 is at scale 1.5, ",
            "and x < 5 looks fine.<fogg",
            "-state>{\"status\":\"waiting_user\",\"findings\":[\"scale 1.5\"],\"next_step\":\"confirm 2\"}</fogg",
            "-state>",
        ]
        for ch in chunks:
            gate.feed(ch)
        gate.flush()
        out = "".join(emitted)
        self.assertEqual(out, "DP-2 is at scale 1.5, and x < 5 looks fine.")
        self.assertNotIn("fogg-state", out)
        self.assertNotIn("waiting_user", out)

        # Also test direct extractor including truncated unclosed footer.
        clean, st = fogg.memory_extract_state_tag(
            "Switched to scale 2.\n<fogg-state>{\"status\":\"done\",\"findings\":[\"scale=2\"]}</fogg-state>"
        )
        self.assertEqual(clean, "Switched to scale 2.")
        self.assertEqual(st["status"], "done")
        clean2, st2 = fogg.memory_extract_state_tag("Checking logs.<fogg-state>{\"status\":\"paus")
        self.assertEqual(clean2, "Checking logs.")
        self.assertIsNone(st2)

    def test_claude_resume_rollover_on_turn_cap_and_failed_resume(self):
        import sys
        # Fake Claude CLI echoes whether --resume was passed and whether working state was injected.
        fake_claude = (
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "prompt = json.loads(sys.stdin.readline())['message']['content'] if '--input-format' in args else args[-1]\n"
            "resumed = '--resume' in args\n"
            "sid = args[args.index('--resume') + 1] if resumed else f'fresh-{len(prompt) % 97}'\n"
            "if sid == 'broken-sid':\n"
            "    print(json.dumps({'type':'result','subtype':'error','is_error':True,'result':'session expired'}), flush=True)\n"
            "    sys.exit(0)\n"
            "has_state = 'Active task working state' in prompt\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':sid}), flush=True)\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Read','input':{'file_path':'/etc/monitors.conf'}}]}}), flush=True)\n"
            "reply = f'resumed={resumed} has_state={has_state}'\n"
            "if not resumed and not has_state:\n"
            "    reply += '<fogg-state>{\"status\":\"in_progress\",\"findings\":[\"DP-2 is 1.5\"],\"next_step\":\"set scale 2\"}</fogg-state>'\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':reply,'session_id':sid,'num_turns':1}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 15, "session_ttl_s": 600},
            "memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 2700, "session_max_turns": 2},
            "voice": {"enabled": False},
        }

        # Turn 1: fresh start, emits <fogg-state> which is stripped from spoken answer and stored in Tier 1.
        r1 = fogg.harness_run(cfg, "inspect monitor scaling")
        self.assertEqual(r1["answer"], "resumed=False has_state=False")
        slots = fogg.memory_working_slots(cfg)
        self.assertEqual(len(slots), 1)
        self.assertIn("/etc/monitors.conf", slots[0]["files_touched"])
        self.assertIn("DP-2 is 1.5", slots[0]["findings"])
        self.assertEqual(slots[0]["session_turns"], 1)

        # Turn 2: resumes live Claude session (no redundant working-state re-injection).
        r2 = fogg.harness_run(cfg, "check xwayland too")
        self.assertEqual(r2["answer"], "resumed=True has_state=False")
        slots = fogg.memory_working_slots(cfg)
        self.assertEqual(slots[0]["session_turns"], 2)

        # Turn 3: hits session_max_turns=2 -> rolls over to fresh Claude session WITH compact working state!
        r3 = fogg.harness_run(cfg, "now switch DP-2 to 2")
        self.assertEqual(r3["answer"], "resumed=False has_state=True")
        slots = fogg.memory_working_slots(cfg)
        self.assertEqual(slots[0]["session_turns"], 1)

        # Failed --resume also rolls over WITH compact working state instead of starting blind.
        fogg._harness_save_session("broken-sid", self.tmp.name)
        r4 = fogg.harness_run(cfg, "verify scaling")
        self.assertEqual(r4["answer"], "resumed=False has_state=True")

    def test_concurrent_slots_stay_isolated_and_do_not_clobber(self):
        cfg = {"memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 2700}}
        a = fogg.memory_update_slot(
            cfg, slot_id="task-aaa", goal="Fix Bluetooth headphones",
            session_id="sid-a", findings=["bluez paired"], last_answer="Restarting bluetooth.",
        )
        b = fogg.memory_update_slot(
            cfg, slot_id="task-bbb", goal="Diagnose Steam shader cache",
            session_id="sid-b", findings=["Proton 9 log"], last_answer="Checking shader log.",
        )
        self.assertEqual(a["id"], "task-aaa")
        self.assertEqual(b["id"], "task-bbb")
        slot_a = fogg.memory_get_slot(cfg, "task-aaa")
        slot_b = fogg.memory_get_slot(cfg, "task-bbb")
        self.assertEqual(slot_a["session_id"], "sid-a")
        self.assertEqual(slot_b["session_id"], "sid-b")
        self.assertIn("bluez paired", slot_a["findings"])
        self.assertIn("Proton 9 log", slot_b["findings"])

    def test_tier2_learned_rules_cap_dedupe_and_replace(self):
        rules_path = os.path.join(self.cfg_dir, "learned.md")
        cfg = {
            "self_improve": {"rules_path": rules_path},
            "memory": {"max_learned_rules": 3, "max_learned_chars": 250},
        }
        fogg.learned_apply(cfg, "add", "Use Bun for JS projects")
        fogg.learned_apply(cfg, "add", "use bun for js projects")  # case-insensitive dedupe
        self.assertEqual(len(fogg.learned_rules(cfg)), 1)

        fogg.learned_apply(cfg, "add", "Keep replies under one sentence")
        fogg.learned_apply(cfg, "add", "Prefer ripgrep over grep")
        fogg.learned_apply(cfg, "add", "Always check journalctl first")
        rules = fogg.learned_rules(cfg)
        self.assertEqual(len(rules), 3)
        self.assertNotIn("Use Bun for JS projects", rules)  # oldest evicted at cap

        fogg.learned_apply(cfg, "replace", "ripgrep => Prefer rg and fd")
        rules = fogg.learned_rules(cfg)
        self.assertIn("Prefer rg and fd", rules)
        self.assertFalse(any("ripgrep" in r for r in rules))

    def test_tier3_fts5_search_pruning_cli_and_voice_route(self):
        cfg = {"memory": {"enabled": True, "archive_max_entries": 3, "archive_retention_days": 30}}
        fogg.memory_archive_entry(
            cfg, task_id="t1", goal="Fix nginx reverse proxy 502",
            summary="Increased upstream buffer in /etc/nginx/nginx.conf", files=["/etc/nginx/nginx.conf"],
        )
        fogg.memory_archive_entry(
            cfg, task_id="t2", goal="Fix Bluetooth A2DP dropout",
            summary="Restarted wireplumber and switched codec to LDAC", files=["wireplumber.conf"],
        )
        fogg.memory_archive_entry(
            cfg, task_id="t3", goal="Tune Hyprland monitors.conf scaling",
            summary="Set DP-2 scale to 2.0", files=["monitors.conf"],
        )
        # Punctuation / hyphenated tokens must not trigger FTS5 syntax error.
        hits = fogg.memory_search(cfg, "monitors.conf -f scaling?")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["task_id"], "t3")

        # Inserting a 4th entry prunes the oldest (max_entries=3).
        fogg.memory_archive_entry(cfg, task_id="t4", goal="Clean pacman cache", summary="Ran paccache -r")
        self.assertEqual(fogg.memory_archive_count(), 3)
        self.assertEqual(fogg.memory_search(cfg, "nginx reverse proxy"), [])

        # Voice route handler covers status, search, and drop.
        fogg.memory_update_slot(cfg, goal="Check Tailscale exit node", last_answer="Checking nodes.")
        res_st = fogg.memory_run(cfg, op="status")
        self.assertIn("Tailscale exit node", res_st["label"])
        res_q = fogg.memory_run(cfg, op="search", query="Bluetooth LDAC")
        self.assertIn("Bluetooth A2DP", res_q["label"])
        res_d = fogg.memory_run(cfg, op="drop", target="latest")
        self.assertIn("Dropped task", res_d["label"])
        self.assertEqual(fogg.memory_working_slots(cfg), [])

        # CLI status --json and search work cleanly.
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = fogg.cmd_memory(cfg, ["status", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["archive_count"], 3)
        self.assertEqual(parsed["working_count"], 0)

    def test_memory_archive_and_state_enforce_private_permissions_and_upgrade(self):
        import sqlite3
        import stat
        cfg = {"memory": {"enabled": True}}
        state_dir = os.path.join(self.tmp.name, "private-state")
        with mock.patch.object(fogg, "STATE_DIR", state_dir):
            # 1. Fresh creation: archive dir is 0700, DB + live WAL/SHM sidecars + working_tasks.json are 0600.
            self.assertTrue(fogg.memory_archive_entry(cfg, task_id="p1", goal="Secret local path", summary="Edited /home/u/.ssh/config"))
            db_path = fogg.memory_db_path()
            # Keep a reader open so WAL/SHM sidecars remain materialized for permission assertions.
            holder = sqlite3.connect(db_path)
            try:
                holder.execute("SELECT COUNT(*) FROM entries").fetchone()
                self.assertTrue(fogg.memory_archive_entry(cfg, task_id="p2", goal="Second secret", summary="Checked ~/work/private"))
                self.assertEqual(stat.S_IMODE(os.stat(state_dir).st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(os.stat(db_path).st_mode), 0o600)
                self.assertTrue(os.path.exists(f"{db_path}-wal"))
                self.assertTrue(os.path.exists(f"{db_path}-shm"))
                self.assertEqual(stat.S_IMODE(os.stat(f"{db_path}-wal").st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(f"{db_path}-shm").st_mode), 0o600)

                # 2. Upgrade path: loosen dir, DB, sidecars, journal, and working_tasks.json to 0755/0644,
                #    then verify read/write paths tighten all of them back to 0700/0600.
                fogg.memory_update_slot(cfg, goal="Active private task", last_answer="Working on it.")
                wpath = fogg.memory_working_path()
                jpath = f"{db_path}-journal"
                with open(jpath, "wb") as fh:
                    fh.write(b"")
                os.chmod(state_dir, 0o755)
                for fp in (db_path, f"{db_path}-wal", f"{db_path}-shm", jpath, wpath):
                    os.chmod(fp, 0o644)

                hits = fogg.memory_search(cfg, "Secret")
                self.assertGreaterEqual(len(hits), 1)
                self.assertEqual(len(fogg.memory_working_slots(cfg)), 1)

                self.assertEqual(stat.S_IMODE(os.stat(state_dir).st_mode), 0o700)
                for fp in (db_path, f"{db_path}-wal", f"{db_path}-shm", jpath, wpath):
                    self.assertEqual(stat.S_IMODE(os.stat(fp).st_mode), 0o600, f"expected 0600 on {fp}")
            finally:
                holder.close()

            # 3. Symlink safety: refuse to open or chmod a symlinked memory.db target.
            decoy_dir = os.path.join(self.tmp.name, "decoy")
            os.makedirs(decoy_dir, mode=0o755)
            decoy_file = os.path.join(decoy_dir, "target.txt")
            with open(decoy_file, "w", encoding="utf-8") as fh:
                fh.write("untouched")
            os.chmod(decoy_file, 0o644)
            sym_state = os.path.join(self.tmp.name, "sym-state")
            os.makedirs(sym_state, mode=0o755)
            os.symlink(decoy_file, os.path.join(sym_state, "memory.db"))
            with mock.patch.object(fogg, "STATE_DIR", sym_state):
                self.assertFalse(fogg.memory_archive_entry(cfg, task_id="s1", goal="Nope", summary="Blocked"))
            self.assertEqual(stat.S_IMODE(os.stat(decoy_file).st_mode), 0o644)

    def test_tool_loop_continuation_after_max_steps(self):
        seen_prompts = []

        class FakeClient:
            def __init__(self, replies):
                self._it = iter(replies)

            def chat(self, messages, **_kw):
                seen_prompts.append(messages[0]["content"])
                return next(self._it), {}

        cfg = {
            "model": {"provider": "openai"},
            "harness": {"enabled": True, "provider": "openai", "cwd": self.tmp.name, "max_steps": 1, "permission_mode": "bypassPermissions"},
            "memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 2700},
        }
        # Turn 1 hits max_steps=1 after reading a file.
        sample = os.path.join(self.tmp.name, "notes.txt")
        with open(sample, "w", encoding="utf-8") as fh:
            fh.write("alpha=1\n")
        c1 = FakeClient([json.dumps({"tool": "read_file", "args": {"path": sample}})])
        with mock.patch.object(fogg, "model_client", return_value=c1):
            r1 = fogg.harness_run(cfg, "inspect notes.txt and summarize")
        self.assertIn("ran out of steps", r1["answer"])
        slots = fogg.memory_working_slots(cfg)
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0]["status"], "paused")
        self.assertIn(sample, slots[0]["files_touched"])

        # Turn 2 ("continue") receives Tier 1 working state so non-Claude tool loop remembers where it left off!
        c2 = FakeClient([json.dumps({"answer": "notes.txt sets alpha to 1.", "state": {"status": "done"}})])
        with mock.patch.object(fogg, "model_client", return_value=c2):
            r2 = fogg.harness_run(cfg, "continue")
        self.assertEqual(r2["answer"], "notes.txt sets alpha to 1.")
        self.assertIn("Active task working state", seen_prompts[-1])
        self.assertIn(sample, seen_prompts[-1])
        # Marked done -> evicted from Tier 1 and archived in Tier 3.
        self.assertEqual(fogg.memory_working_slots(cfg), [])
        self.assertEqual(len(fogg.memory_search(cfg, "notes.txt")), 1)


class BrandCapitalizationTests(unittest.TestCase):
    """Verify product name 'Fogg' is capitalized across user-facing surfaces and config migration."""

    def test_user_facing_brand_capitalization(self):
        import json
        import tomllib
        import ui.onboarding_wizard as ow
        import ui.tray as ui_tray

        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["id"], "easternvikings.fogg")
        self.assertEqual(manifest["name"], "Fogg: Voice Layer for Omarchy")
        self.assertEqual(manifest["barWidget"]["displayName"], "Fogg")

        with open(os.path.join(HERE, "pipewire", "99-fogg-echo-cancel.conf"), encoding="utf-8") as fh:
            pw_aec = fh.read()
        self.assertIn('node.name = "fogg-echo-cancel-source"', pw_aec)
        self.assertIn('node.description = "Fogg Microphone (Echo Cancelled)"', pw_aec)

        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        self.assertIn("You are Fogg,", cfg["model"]["prompt"])
        self.assertNotIn("You are fogg,", cfg["model"]["prompt"])
        self.assertEqual(cfg["self_improve"]["thread_title"], "Fogg · Self-Evolution")
        for r in cfg.get("route", []):
            desc = str(r.get("description") or "")
            self.assertNotRegex(desc, r"(?<![`~/.a-zA-Z0-9_-])fogg(?![a-zA-Z0-9_.-])")

        for prompt_text in (
            fogg.core_behavior_prompt(),
            fogg.VISION_PROMPT,
            fogg.VISION_DRAFT_PROMPT,
            fogg.CLIPBOARD_ASK_PROMPT,
            fogg.CLIPBOARD_TRANSFORM_PROMPT,
            fogg.WEB_ANSWER_PROMPT,
            fogg.HARNESS_BASE_PROMPT,
            fogg.SELF_IMPROVE_PROMPT,
            fogg.LOGS_SUMMARY_PROMPT,
        ):
            self.assertIn("Fogg", prompt_text)
            self.assertNotIn("You are fogg", prompt_text)

        title, _ = ui_tray.format_tooltip({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25})
        self.assertEqual(title, "Fogg")
        self.assertIn("Fogg", ow.SETUP_ITEM_BY_ID["wake"].active_prompt)

    def test_sync_config_defaults_migrates_brand_casing_safely(self):
        import tomllib

        with tempfile.TemporaryDirectory(prefix="fogg-brand-") as td:
            dst_path = os.path.join(td, "config.toml")
            with open(dst_path, "w", encoding="utf-8") as fh:
                fh.write(
                    '[model]\nprovider = "claude"\n'
                    'prompt = """\nYou are fogg, the voice layer.\n'
                    '- Start with "fogg", keep `~/.config/fogg/config.toml` and `fogg deploy` intact.\n"""\n\n'
                    '[self_improve]\nthread_title = "fogg · Self-Evolution"\n\n'
                    '[audio]\npause_other = false\n\n'
                    '[[route]]\nname = "voice"\n'
                    'description = "Mute fogg or check fogg\'s voice (see `fogg voice status` or easternvikings.fogg)."\n'
                    'action = "voice"\n\n'
                    '[[route]]\nname = "ignore"\ndescription = "Do nothing."\naction = "none"\n'
                )

            added = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_path)
            self.assertIn("brand.Fogg", added)
            with open(dst_path, "rb") as fh:
                parsed = tomllib.load(fh)
            self.assertIn("You are Fogg, the voice layer.", parsed["model"]["prompt"])
            self.assertIn('Start with "Fogg"', parsed["model"]["prompt"])
            self.assertIn("`~/.config/fogg/config.toml`", parsed["model"]["prompt"])
            self.assertIn("`fogg deploy`", parsed["model"]["prompt"])
            self.assertEqual(parsed["self_improve"]["thread_title"], "Fogg · Self-Evolution")
            self.assertFalse(parsed["audio"]["pause_other"])
            voice_route = next(r for r in parsed["route"] if r["name"] == "voice")
            self.assertEqual(
                voice_route["description"],
                "Mute Fogg or check Fogg's voice (see `fogg voice status` or easternvikings.fogg).",
            )
            # Idempotent on second sync
            self.assertEqual(fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_path), [])


class TestCopyFoggReplies(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")

    def test_recent_replies_and_last_reply_extraction(self):
        with mock.patch.multiple(fogg, STATE_DIR=self.state_dir, LOG=self.log_path, RUN=self.run_dir):
            self.assertEqual(fogg.recent_replies(), [])
            self.assertEqual(fogg.last_reply(), "")

            fogg.log_event(heard="what is 6 times 7", did=[{"route": "answer", "args": {"text": "42."}}])
            fogg.log_event(heard="volume down", did=[{"route": "volume", "args": {"change": "down"}}])
            fogg.log_event(heard="check weather", did=[{"route": "web_answer", "args": {"query": "weather"}, "answer": "Berlin, 5°C."}])
            # Repeated identical reply is deduped consecutively.
            fogg.log_event(heard="repeat weather", did=[{"route": "answer", "args": {"text": "Berlin, 5°C."}}])
            # Copying action does NOT overwrite last_reply.
            fogg.log_event(heard="copy that", did=[{"route": "clipboard", "args": {"mode": "copy", "source": "last_reply"}, "copied": "Berlin, 5°C."}])

            items = fogg.recent_replies(limit=5)
            self.assertEqual([i["text"] for i in items], ["Berlin, 5°C.", "42."])
            self.assertEqual(fogg.last_reply(1), "Berlin, 5°C.")
            self.assertEqual(fogg.last_reply(2), "42.")
            self.assertEqual(fogg.last_reply(3), "")

            # Newer unlogged show/speak reply via last_reply.json takes precedence.
            time.sleep(0.02)
            fogg.record_last_reply("Shown directly on spark.", source="show")
            self.assertEqual(fogg.last_reply(1), "Shown directly on spark.")
            self.assertEqual([i["text"] for i in fogg.recent_replies(limit=3)],
                             ["Shown directly on spark.", "Berlin, 5°C.", "42."])

    def test_clipboard_voice_copy_last_reply_verbatim_and_transform(self):
        with mock.patch.multiple(fogg, STATE_DIR=self.state_dir, LOG=self.log_path, RUN=self.run_dir):
            # Empty history raises helpful Problem.
            with self.assertRaises(fogg.Problem):
                fogg.clipboard_run({}, mode="copy", source="last_reply")

            fogg.log_event(heard="disk usage command", did=[
                {"route": "answer", "args": {"text": "Run df -h to check disk usage."}}
            ])

            copied = []
            with mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
                 mock.patch.object(fogg, "read_clipboard", side_effect=AssertionError("should not read system clipboard")), \
                 mock.patch.object(fogg, "ask_text", side_effect=AssertionError("should not call LLM for verbatim copy")):
                # Explicit source="last_reply"
                res1 = fogg.clipboard_run({}, mode="copy", source="last_reply")
                self.assertEqual(res1["label"], "Copied")
                self.assertEqual(res1["copied"], "Run df -h to check disk usage.")
                self.assertEqual(res1["clipboard_source"], "last_reply")

                # Auto-detected from natural speech ("copy that", "copy what you just said")
                res2 = fogg.clipboard_run({}, mode="copy", source="auto", heard="Fogg, copy that")
                self.assertEqual(res2["copied"], "Run df -h to check disk usage.")
                res3 = fogg.clipboard_run({}, mode="copy", source="auto", heard="copy what you just said", task="copy what you just said")
                self.assertEqual(res3["copied"], "Run df -h to check disk usage.")
                # Bare mode="copy" with no text/task
                res4 = fogg.clipboard_run({}, mode="copy")
                self.assertEqual(res4["copied"], "Run df -h to check disk usage.")

            self.assertEqual(copied, ["Run df -h to check disk usage."] * 4)

            # Dry run reports last_reply without touching clipboard.
            dry = fogg.clipboard_run({}, mode="copy", source="last_reply", dry=True)
            self.assertIn("last reply", dry["label"])
            self.assertEqual(dry["clipboard_source"], "last_reply")

            # Transformation of fogg's last reply ("copy just the command from what you said")
            with mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
                 mock.patch.object(fogg, "ask_text", return_value=("`df -h`", {})) as m_ask:
                res_tr = fogg.clipboard_run({}, mode="copy", source="auto",
                                            heard="copy just the command from what you just said",
                                            task="extract just the command")
            m_ask.assert_called_once()
            self.assertIn("Run df -h to check disk usage.", m_ask.call_args[0][2])
            self.assertEqual(res_tr["copied"], "`df -h`")
            self.assertEqual(res_tr["clipboard_source"], "last_reply")

            # External selection/clipboard copy MUST NOT be hijacked as last_reply.
            self.assertFalse(fogg._wants_last_reply("fix the grammar of this selection and copy it", "fix grammar"))
            self.assertFalse(fogg._wants_last_reply("rewrite my clipboard and copy it", "rewrite"))
            self.assertFalse(fogg._wants_last_reply("summarize the transcript in my clipboard", "summarize"))
            self.assertFalse(fogg._wants_last_reply("translate the highlighted caption", "translate"))
            self.assertTrue(fogg._wants_last_reply("put what you just said on my clipboard", ""))
            self.assertTrue(fogg._wants_last_reply("copy the transcription", "copy the transcription"))
            self.assertTrue(fogg._wants_last_reply("copy the subtitle", ""))

    def test_clipboard_voice_copy_transcription_and_last_heard(self):
        with mock.patch.multiple(fogg, STATE_DIR=self.state_dir, LOG=self.log_path, RUN=self.run_dir):
            # When nothing has been heard or replied yet, last_heard raises Problem.
            with self.assertRaises(fogg.Problem):
                fogg.clipboard_run({}, mode="copy", source="last_heard")

            # User spoke something without a reply yet: "copy the transcription" falls back to last_heard.
            fogg.log_event(heard="open firefox on workspace two", did=[{"route": "app", "args": {"name": "firefox"}}])
            copied = []
            with mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
                 mock.patch.object(fogg, "ask_text", side_effect=AssertionError("should not call LLM")):
                res_fb = fogg.clipboard_run({}, mode="copy", source="auto",
                                            heard="copy the transcription", task="copy the transcription")
                self.assertEqual(res_fb["copied"], "open firefox on workspace two")
                self.assertEqual(res_fb["clipboard_source"], "last_heard")

            # After fogg replies, "copy the transcription" copies fogg's reply,
            # while "copy what I just said" / "copy my transcription" copies the user's spoken transcript.
            fogg.log_event(heard="what is the capital of France", did=[
                {"route": "answer", "args": {"text": "Paris."}}
            ])
            fogg.log_event(heard="(fogg upgrade complete)", did=[])

            with mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
                 mock.patch.object(fogg, "read_clipboard", side_effect=AssertionError("should not read clipboard")), \
                 mock.patch.object(fogg, "ask_text", side_effect=AssertionError("should not call LLM")):
                res_tr = fogg.clipboard_run({}, mode="copy", source="auto",
                                            heard="Fogg, copy the transcription", task="copy the transcription")
                self.assertEqual(res_tr["copied"], "Paris.")
                self.assertEqual(res_tr["clipboard_source"], "last_reply")

                res_sub = fogg.clipboard_run({}, mode="copy", source="auto", heard="copy the subtitle")
                self.assertEqual(res_sub["copied"], "Paris.")
                self.assertEqual(res_sub["clipboard_source"], "last_reply")

                res_h1 = fogg.clipboard_run({}, mode="copy", source="auto",
                                            heard="copy what I just said", task="copy what I just said")
                self.assertEqual(res_h1["copied"], "what is the capital of France")
                self.assertEqual(res_h1["clipboard_source"], "last_heard")

                res_h2 = fogg.clipboard_run({}, mode="copy", source="auto",
                                            heard="copy my transcription", task="copy my transcription")
                self.assertEqual(res_h2["copied"], "what is the capital of France")
                self.assertEqual(res_h2["clipboard_source"], "last_heard")

                res_h3 = fogg.clipboard_run({}, mode="copy", source="last_heard")
                self.assertEqual(res_h3["copied"], "what is the capital of France")
                self.assertEqual(res_h3["clipboard_source"], "last_heard")

            # Dry run reports last_heard cleanly.
            dry_h = fogg.clipboard_run({}, mode="copy", source="last_heard", dry=True)
            self.assertIn("last transcription", dry_h["label"])
            self.assertEqual(dry_h["clipboard_source"], "last_heard")

            # CLI `fogg copy --heard` works too.
            out_buf = io.StringIO()
            with mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
                 mock.patch("sys.stdout", out_buf):
                self.assertEqual(fogg.main(["copy", "--heard", "--print", "--quiet"]), 0)
                self.assertEqual(fogg.main(["copy", "--heard", "--list"]), 0)
            self.assertEqual(copied[-1], "what is the capital of France")
            self.assertIn("open firefox on workspace two", out_buf.getvalue())

    def test_cli_copy_and_clipboard_last(self):
        with mock.patch.multiple(fogg, STATE_DIR=self.state_dir, LOG=self.log_path, RUN=self.run_dir):
            # Fails cleanly when nothing recorded yet.
            err_buf = io.StringIO()
            with mock.patch("sys.stderr", err_buf):
                rc_empty = fogg.cmd_copy([])
            self.assertEqual(rc_empty, 1)
            self.assertIn("No replies", err_buf.getvalue())

            fogg.log_event(heard="first", did=[{"route": "answer", "args": {"text": "First reply."}}])
            fogg.log_event(heard="second", did=[{"route": "answer", "args": {"text": "Second reply."}}])

            copied, overlays = [], []
            out_buf = io.StringIO()
            with mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
                 mock.patch.object(fogg, "overlay", side_effect=lambda s, **kw: overlays.append((s, kw))), \
                 mock.patch("sys.stdout", out_buf):
                self.assertEqual(fogg.main(["copy"]), 0)
                self.assertEqual(fogg.main(["copy", "2", "--print", "--quiet"]), 0)
                self.assertEqual(fogg.cmd_clipboard({}, ["last", "--print", "--quiet"]), 0)
                self.assertEqual(fogg.main(["copy", "--list"]), 0)

            self.assertEqual(copied, ["Second reply.", "First reply.", "Second reply."])
            self.assertEqual(len(overlays), 1)
            self.assertEqual(overlays[0][0], "done")
            self.assertEqual(overlays[0][1].get("text"), "Copied")
            printed = out_buf.getvalue()
            self.assertIn("First reply.", printed)
            self.assertIn("1. ", printed)
            self.assertIn("2. ", printed)

    def test_tray_menu_copy_last_and_recent_replies(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import tray as ui_tray

        empty_menu = ui_tray.build_menu_spec({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25})
        self.assertFalse(any(m.get("action") == "copy_reply:0" for m in empty_menu))
        self.assertFalse(any(m.get("label") == "Recent Replies" for m in empty_menu))

        one_reply_menu = ui_tray.build_menu_spec({
            "voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25,
            "recent_replies": ["Berlin, 5°C."],
        })
        self.assertTrue(any(m.get("action") == "copy_reply:0" for m in one_reply_menu))
        self.assertFalse(any(m.get("label") == "Recent Replies" for m in one_reply_menu))

        menu = ui_tray.build_menu_spec({
            "voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25,
            "recent_replies": ["Run df -h to check disk usage.", "Berlin, 5°C."],
        })
        copy_item = next(m for m in menu if m.get("action") == "copy_reply:0")
        self.assertTrue(copy_item.get("enabled", True))
        self.assertIn("Run df -h", copy_item["label"])
        recent_sub = next(m for m in menu if m.get("label") == "Recent Replies")
        self.assertEqual([c["action"] for c in recent_sub["children"]], ["copy_reply:0", "copy_reply:1"])
        # Copy Last Reply and Recent Replies sit directly adjacent in the menu.
        copy_idx = menu.index(copy_item)
        recent_idx = menu.index(recent_sub)
        self.assertEqual(recent_idx, copy_idx + 1)

    def test_overlay_qml_click_to_copy_animation_and_config_route(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        self.assertIn("item: bubble.interactive ? bubble : null", qml)
        self.assertIn("id: selectableEdit", qml)
        self.assertIn("selectByMouse: true", qml)
        self.assertNotIn("id: copyBtn", qml)
        self.assertNotIn("id: copyMouse", qml)
        self.assertIn("id: bubbleMouse", qml)
        self.assertIn("id: saidMouse", qml)
        self.assertIn("id: copyPulseAnim", qml)
        self.assertIn("id: copyFlashAnim", qml)
        self.assertIn("property bool copiedFeedback", qml)
        self.assertNotIn("id: copiedToast", qml)
        self.assertNotIn("Copied selection", qml)
        self.assertNotIn('"Copied"', qml)
        self.assertIn("wl-copy", qml)
        self.assertIn("hideDeferred", qml)
        self.assertIn("id: editPointer", qml)
        self.assertIn("property string fullCaption", qml)
        self.assertIn("m.full_text", qml)
        self.assertIn("if (moved < dragThreshold)", qml)
        self.assertLess(qml.index("if (moved < dragThreshold)"), qml.index("else if (selectableEdit.selectedText.length > 0)"))

        with open(os.path.join(HERE, "config.toml"), "rb") as f:
            import tomllib
            cfg = tomllib.load(f)
        routes = fogg.routes_of(cfg)
        clip = routes["clipboard"]
        vals, _ = fogg.resolve_args(clip, {"mode": "copy", "source": "last_reply"})
        self.assertEqual(vals["source"], "last_reply")
        vals_h, _ = fogg.resolve_args(clip, {"mode": "copy", "source": "last_heard"})
        self.assertEqual(vals_h["source"], "last_heard")
        self.assertIn("copy the transcription", clip["description"])


    def test_overlay_command_block_styling_and_thinking_kind(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        self.assertIn("readonly property bool isCommand:", qml)
        self.assertIn("readonly property bool runningCommand:", qml)
        self.assertIn("readonly property bool matrixActive:", qml)
        self.assertIn("property string matrixCommand:", qml)
        self.assertIn("function formatCommand(t)", qml)
        self.assertIn("id: matrixRain", qml)
        self.assertIn("id: commandPrefix", qml)
        self.assertIn("readonly property string displayCaption: root.isCommand ? root.commandDisplayText : root.caption", qml)
        self.assertIn('said = m.state !== "thinking" && typeof m.heard === "string" && m.heard !== (m.text || "") ? m.heard : "";', qml)
        self.assertIn("visible: root.said.length > 0 && !root.isCommand", qml)
        self.assertIn("visible: bubble.displayCaption.length > 0", qml)
        self.assertNotIn("id: orbHit", qml)
        self.assertNotIn("id: commandPeek", qml)
        self.assertNotIn("id: commandPill", qml)
        self.assertNotIn("id: commandBox", qml)
        self.assertNotIn("id: commandCursor", qml)
        self.assertNotIn('text: "$"', qml)
        self.assertIn('kind = m.kind || "heard";', qml)
        self.assertIn("quietNotice", qml)

        # Running commands/actions emit overlay("thinking", ..., kind="command") while transcription stays default heard.
        events = []
        fake_overlay = lambda state, **kw: events.append((state, kw)) or True
        cfg = {
            "overlay": {"show_heard": True},
            "harness": {"enabled": True, "cwd": "/tmp"},
            "web": {"enabled": True},
            "logs": {"enabled": True},
            "vision": {"enabled": True, "default_scope": "window"},
        }
        with mock.patch.object(fogg, "overlay", fake_overlay), \
             mock.patch.object(fogg, "read", return_value=""), \
             mock.patch.object(fogg, "harness_run", side_effect=lambda *a, **kw: (kw["on_progress"]("Running: df -h"), {"answer": "120 GB free.", "tools": [], "session_id": ""})[1]):
            fogg.perform(cfg, {"name": "harness", "action": "harness", "args": {"task": "task"}},
                         {"task": "check disk"}, "check disk")
        thinking_cmds = [kw for st, kw in events if st == "thinking"]
        self.assertEqual(len(thinking_cmds), 2)
        self.assertEqual(thinking_cmds[0]["text"], "Working on it…")
        self.assertEqual(thinking_cmds[0]["kind"], "command")
        self.assertEqual(thinking_cmds[0]["heard"], "check disk")
        self.assertEqual(thinking_cmds[1]["text"], "Running: df -h")
        self.assertEqual(thinking_cmds[1]["kind"], "command")

        events.clear()
        with mock.patch.object(fogg, "overlay", fake_overlay), \
             mock.patch.object(fogg, "web_lookup", return_value=("12°C", {"source": "web"})):
            fogg.perform(cfg, {"name": "web", "action": "web_answer", "args": {"query": "q"}},
                         {"query": "weather"}, "what is the weather")
        self.assertTrue(any(st == "thinking" and kw.get("kind") == "command" for st, kw in events))


class TestBuiltinCoreBehaviorAndMemoryClear(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        self.patchers = [
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_core_behavior_baked_in_across_all_providers_with_empty_memory(self):
        cfg = {
            "self_improve": {"enabled": False},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}],
        }
        self.assertEqual(fogg.learned_rules(cfg), [])
        # Applies even in production mode with self_improve off and empty learned.md.
        with mock.patch.dict(os.environ, {"FOGG_PRODUCTION": "1"}):
            instr = fogg.instructions(cfg, fogg.routes_of(cfg))
            harness_prompt = fogg._harness_system_prompt(cfg)
        for rule in fogg.CORE_BEHAVIOR_RULES:
            self.assertIn(rule, instr)
            self.assertIn(rule, harness_prompt)

        # Every supported provider receives the built-in core behavior rules intact.
        import providers as prov_mod
        for prov in ("claude", "anthropic", "gemini", "openai", "openrouter", "local"):
            tuned = prov_mod.tune_routing_prompt(prov, instr, {"model": {"provider": prov}})
            for rule in fogg.CORE_BEHAVIOR_RULES:
                self.assertIn(rule, tuned, f"provider {prov} missing baked-in rule")

        # Secondary LLM paths (logs, vision, clipboard ask, web lookup) also receive built-in rules.
        seen_sys = []

        def fake_ask(_cfg, sys_prompt, _user_prompt, **kw):
            seen_sys.append(sys_prompt)
            return "Short answer.", {}

        with mock.patch.object(fogg, "ask_text", side_effect=fake_ask):
            fogg.summarize_logs(cfg, {"sources": ["fogg"], "since": "1h", "text": "err"}, "check logs")
            fogg.ask_vision(cfg, {"data": b"img", "media_type": "image/jpeg", "scope": "window"}, "what is this?")
            with mock.patch.object(fogg, "read_clipboard", return_value=("hello world", "clipboard")):
                fogg.clipboard_run(cfg, mode="ask", source="clipboard", task="summarize")
        self.assertEqual(len(seen_sys), 3)
        for sp in seen_sys:
            for rule in fogg.CORE_BEHAVIOR_RULES:
                self.assertIn(rule, sp)

        web_sys = []

        def fake_web_claude(_cfg, _ws, sys_prompt, _user_prompt, **kw):
            web_sys.append(sys_prompt)
            return "42.", {"source": "claude_web"}

        with mock.patch.object(fogg, "_web_lookup_claude", side_effect=fake_web_claude):
            fogg.web_lookup({"model": {"provider": "claude"}, "web": {"enabled": True}}, "test query", kind="web")
        self.assertEqual(len(web_sys), 1)
        for rule in fogg.CORE_BEHAVIOR_RULES:
            self.assertIn(rule, web_sys[0])

        # Evolve prompts stay minimal rather than repeating static boilerplate on every turn.
        ev_prompt = fogg.build_evolve_prompt(cfg, "Add feature", "Add feature")
        self.assertIn("Add feature", ev_prompt)
        self.assertNotIn("## Instructions", ev_prompt)

    def test_voice_learn_list_and_clear_memory_and_cli_clear(self):
        cfg = {
            "self_improve": {"enabled": True},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}],
        }
        routes = fogg.routes_of(cfg)
        self.assertIn("clear your memory", routes["learn"]["description"].lower())
        self.assertIn("list", routes["learn"]["args"]["op"]["map"])

        # Add rules, list by voice, then clear by voice.
        fogg.perform(cfg, routes["learn"], {"op": "add", "rule": "Prefer metric units", "reply": "Noted."}, "prefer metric")
        self.assertEqual(fogg.learned_rules(cfg), ["Prefer metric units"])

        res_list = fogg.perform(cfg, routes["learn"], {"op": "list"}, "what is in your memory?")
        self.assertEqual(res_list["kind"], "answer")
        self.assertIn("Prefer metric units", res_list["answer"])

        res_clear = fogg.perform(cfg, routes["learn"], {"op": "clear"}, "clear your memory")
        self.assertEqual(res_clear["kind"], "answer")
        self.assertEqual(fogg.learned_rules(cfg), [])
        self.assertEqual(res_clear["learned"]["cleared"], 1)

        # Clearing when already empty reports cleanly.
        res_empty = fogg.perform(cfg, routes["learn"], {"op": "clear"}, "clear learned preferences")
        self.assertIn("already empty", res_empty["answer"].lower())
        res_list_empty = fogg.perform(cfg, routes["learn"], {"op": "list"}, "what is in your memory?")
        self.assertIn("no learned preferences", res_list_empty["answer"].lower())

        # CLI `fogg evolve clear` clears learned rules cleanly.
        fogg.learned_apply(cfg, "add", "Temporary rule")
        self.assertEqual(len(fogg.learned_rules(cfg)), 1)
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            self.assertEqual(fogg.cmd_evolve(cfg, ["clear"]), 0)
        self.assertEqual(fogg.learned_rules(cfg), [])

    def test_already_open_or_focused_app_and_window_reports_briefly(self):
        fake_app = {"id": "obsidian.desktop", "name": "Obsidian", "wmclass": "obsidian"}
        launch_route = {"name": "open_app", "action": "launch", "args": {"name": "its name"},
                        "label": "Opening {name}", "silent": True}

        # When Obsidian is already focused, say it's already open instead of silently reopening.
        with mock.patch.object(fogg, "desktop_apps", return_value=[fake_app]), \
             mock.patch.object(fogg, "open_command") as m_open, \
             mock.patch.object(fogg, "run_command") as m_run:
            res = fogg.perform({}, launch_route, {"name": "Obsidian"}, "open obsidian",
                               window={"class": "obsidian", "title": "Vault - Obsidian", "address": "0x1"})
        self.assertEqual(res["kind"], "answer")
        self.assertEqual(res["answer"], "Obsidian is already open.")
        self.assertFalse(res.get("silent"))
        m_open.assert_not_called()
        m_run.assert_not_called()

        # windows_run(focus) on already-focused window says it's already open without dispatching.
        clients = [
            {"address": "0x3", "class": "com.t3tools.T3Code", "title": "fogg / Thread",
             "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 0, "mapped": True},
        ]
        with mock.patch.object(fogg, "_hypr_clients", return_value=clients), \
             mock.patch.object(fogg, "_hypr_dispatch") as m_disp:
            r_same = fogg.windows_run({}, op="focus", query="t3 code", window={"address": "0x3"})
        self.assertEqual(r_same["kind"], "answer")
        self.assertIn("already open", r_same["answer"].lower())
        m_disp.assert_not_called()

        # device_run(settings) when fogg Settings is already focused with no page target says it's already open.
        with mock.patch.object(fogg, "spawn") as m_spawn:
            r_set_same = fogg.device_run({}, "settings", window={"class": "dev.fogg.Settings"})
        self.assertEqual(r_set_same["kind"], "answer")
        self.assertEqual(r_set_same["answer"], "Fogg Settings is already open.")
        m_spawn.assert_not_called()

        # Settings UI exposes Built-in Core Behavior section and Clear All action.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertIn("Built-in Core Behavior", settings_src)
        self.assertIn("_on_clear_learned_rules", settings_src)

if __name__ == "__main__":
    unittest.main()
