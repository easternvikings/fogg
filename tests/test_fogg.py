#!/usr/bin/env python3
"""Offline unit tests for fogg (standard library only; no model, mic, or network).

Run with:
    python3 -m unittest discover -s tests -v
"""

import array
import atexit
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
_TEST_SANDBOX = tempfile.TemporaryDirectory(prefix="fogg-test-sandbox-")
atexit.register(_TEST_SANDBOX.cleanup)

# No test may put a real Quickshell overlay on the desktop: whatever would launch
# `qs` (in this process or in a daemon it starts) gets this do-nothing stub.
_STUB_BIN = os.path.join(_TEST_SANDBOX.name, "bin")
os.makedirs(_STUB_BIN)
# Nor may one play a sound or open the microphone.
for _stub_name in ("qs", "omarchy", "omarchy-shell", "pw-play", "paplay", "parec"):
    _stub_path = os.path.join(_STUB_BIN, _stub_name)
    with open(_stub_path, "w", encoding="utf-8") as _stub:
        _stub.write("#!/bin/sh\nexit 0\n")
    os.chmod(_stub_path, 0o755)
os.environ["PATH"] = _STUB_BIN + os.pathsep + os.environ.get("PATH", "")


def load_fogg_module():
    loader = importlib.machinery.SourceFileLoader("fogg_mod", os.path.join(HERE, "fogg"))
    spec = importlib.util.spec_from_loader("fogg_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    # Sandbox all desktop/user paths at import time so no test can accidentally
    # emit popups to the live overlay socket or write to ~/.local/state/fogg/log.jsonl.
    sandbox_runtime = os.path.join(_TEST_SANDBOX.name, "runtime")
    mod.RUNTIME_ENV = "prod"
    mod.IS_DEV_SANDBOX = False
    mod._UNIT_PREFIX = "fogg-"
    mod.UNIT = "fogg-overlay.service"
    mod.TRAY_UNIT = "fogg-tray.service"
    mod.WAKE_UNIT = "fogg-listen.service"
    mod.VOICE_UNIT = "fogg-voice.service"
    mod.STT_UNIT = "fogg-stt.service"
    mod.RUNTIME = sandbox_runtime
    mod.RUN = os.path.join(sandbox_runtime, "fogg")
    mod.CONFIG_DIR = os.path.join(_TEST_SANDBOX.name, "config")
    mod.STATE_DIR = os.path.join(_TEST_SANDBOX.name, "state")
    os.makedirs(mod.RUN, exist_ok=True)
    os.makedirs(mod.CONFIG_DIR, exist_ok=True)
    os.makedirs(mod.STATE_DIR, exist_ok=True)
    mod.HEARD = os.path.join(mod.RUN, "heard.txt")
    mod.SOCK = os.path.join(mod.RUN, "overlay.sock")
    mod.LOG = os.path.join(mod.STATE_DIR, "log.jsonl")
    mod.VOXTYPE_STATE = os.path.join(sandbox_runtime, "voxtype", "state")
    mod.HYPR_BINDINGS_LUA = os.path.join(_TEST_SANDBOX.name, "hypr", "bindings.lua")
    mod.OMARCHY_PLUGINS_DIR = os.path.join(_TEST_SANDBOX.name, "omarchy-plugins")
    mod.HYPR_BINDINGS_CONF = os.path.join(_TEST_SANDBOX.name, "hypr", "bindings.conf")
    return mod


fogg = load_fogg_module()


def make_wav(path, frames=1600, rate=16000, sampwidth=2, channels=1, amp=8000):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sampwidth)
        w.setframerate(rate)
        if sampwidth == 2:
            samples = array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 440 * i / rate)) for i in range(frames * channels)),
            )
            w.writeframes(samples.tobytes())
        else:
            w.writeframes(bytes([128] * (frames * channels * sampwidth)))


class FakeOverlayServer:
    """Minimal AF_UNIX server mirroring overlay/shell.qml's JSON-line protocol."""

    def __init__(self, sock_path):
        self.sock_path = sock_path
        self.messages = []
        self.connections = 0
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(sock_path)
        self._sock.listen(16)
        self._sock.settimeout(0.1)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            self._handle(conn)

    def _handle(self, conn):
        buf = b""
        conn.settimeout(0.5)
        try:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    msg = json.loads(line.decode())
                    self.messages.append(msg)
                    if msg.get("close"):
                        return
        finally:
            conn.close()

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)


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
        for attr in ("RUNTIME", "RUN", "CONFIG_DIR", "HEARD", "SOCK", "LOG", "VOXTYPE_STATE"):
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
            self.assertIn("bug_report", routes)
            self.assertIn("setup_wizard", routes)
            self.assertIn("tray_icon", routes)
            self.assertIn("audio_enhance", routes)
            self.assertIn("dictation", routes)
            self.assertIn("talkback", routes)
            self.assertNotIn("evolve", routes)
            self.assertNotIn("learn", routes)
            self.assertEqual(len(routes), 43)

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
             mock.patch("os.path.exists", return_value=False):
            fallback = fogg.wake_settings({})
        self.assertTrue(fallback["model"].endswith("ggml-large-v3-turbo.bin"))
        self.assertTrue(fallback["gpu"])
        self.assertEqual(fallback["threads"], 0)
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


class TestWakeWordAndAudio(unittest.TestCase):
    def setUp(self):
        self.pattern = fogg.wake_pattern(fogg.wake_settings({})["words"])

    def test_wake_matches_variants_and_greetings(self):
        cases = [
            ("fogg, what time is it?", True, "what time is it?"),
            ("Hey fogg mute", True, "mute"),
            ("Okay, F.O.G.G., open obsidian", True, "open obsidian"),
            ("Hi Fog.", True, ""),
            ("Fog, turn it down", True, "turn it down"),
            ("Fogg.", True, ""),
        ]
        for text, want_woke, want_rest in cases:
            with self.subTest(text=text):
                self.assertEqual(fogg.split_wake(text, self.pattern), (want_woke, want_rest))

    def test_wake_rejects_false_positives(self):
        for text in (
            "Foggy morning",
            "Foghorn blast",
            "Fog-free mirror",
            "Fog's lifting",
            "Fog\u2019s rolling in",
            "open the fogg file",
            "hello there",
        ):
            with self.subTest(text=text):
                woke, _ = fogg.split_wake(text, self.pattern)
                self.assertFalse(woke, f"unexpected wake on {text!r}")

    def test_frame_levels_filters_rumble_and_tracks_last(self):
        zeros = b"\x00\x00" * 480
        self.assertEqual(fogg.frame_levels(zeros, 0), (0.0, 0.0, 0))

        # Low rumble (50 Hz) vs voice-band signal (1200 Hz) at equal amplitude.
        amp = 4000
        low = array.array("h", (int(amp * math.sin(2 * math.pi * 50 * i / 16000)) for i in range(480)))
        high = array.array("h", (int(amp * math.sin(2 * math.pi * 1200 * i / 16000)) for i in range(480)))
        plain_low, sharp_low, last_low = fogg.frame_levels(low.tobytes(), 0)
        plain_high, sharp_high, last_high = fogg.frame_levels(high.tobytes(), 0)

        self.assertAlmostEqual(plain_low, plain_high, delta=0.02)
        self.assertGreater(sharp_high, sharp_low * 4.0)
        self.assertEqual(last_low, low[-1])
        self.assertEqual(last_high, high[-1])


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


class TestOverlaySocketAndPrograms(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.run_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            SOCK=self.sock_path,
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_overlay_send_sets_close_and_returns_fast(self):
        t0 = time.monotonic()
        self.assertTrue(fogg.overlay("done", text="Saved", hold=1300))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.2)
        self.assertEqual(self.server.messages[-1], {"state": "done", "text": "Saved", "hold": 1300, "close": True})

    def test_spark_reuses_connection_and_closes_cleanly(self):
        spark = fogg.Spark()
        self.assertTrue(spark.send({"state": "listening"}))
        self.assertTrue(spark.send({"state": "level", "rms": 0.05}))
        self.assertTrue(spark.send({"state": "level", "rms": 0.08}))
        spark.close()
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.server.messages[0], {"state": "listening"})
        self.assertEqual(self.server.messages[-1], {"state": "ping", "close": True})

    def test_cmd_show_modes_and_validation(self):
        cfg = {"overlay": {"size": 180, "done_ms": 1300, "answer_ms_per_char": 55}}
        self.assertEqual(fogg.cmd_show(cfg, ["Hello", "world"]), 0)
        self.assertEqual(self.server.messages[-1]["state"], "speaking")
        self.assertEqual(self.server.messages[-1]["kind"], "answer")
        self.assertEqual(self.server.messages[-1]["text"], "Hello world")

        self.assertEqual(fogg.cmd_show(cfg, ["--heard", "--for", "5", "some words"]), 0)
        self.assertEqual(self.server.messages[-1]["state"], "thinking")
        self.assertEqual(self.server.messages[-1]["hold"], 5000)

        self.assertEqual(fogg.cmd_show(cfg, ["--error", "boom"]), 0)
        self.assertEqual(self.server.messages[-1]["state"], "error")

        with mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(fogg.cmd_show(cfg, []), 1)

    def test_cmd_speak_dry_run_barge_in_and_errors(self):
        wav16 = os.path.join(self.tmp.name, "clip.wav")
        make_wav(wav16, frames=1600, rate=16000, sampwidth=2)  # 0.1 s
        code = fogg.cmd_speak({}, ["-n", wav16, "Testing voice"])
        self.assertEqual(code, 0)
        states = [m["state"] for m in self.server.messages]
        self.assertEqual(states[0], "speaking")
        self.assertEqual(self.server.messages[0]["text"], "Testing voice")
        self.assertIn("level", states)
        self.assertEqual(self.server.messages[-2], {"state": "level", "level": 0, "said": len("Testing voice")})
        self.assertEqual(self.server.messages[-1], {"state": "ping", "close": True})

        # Talk key pressed right away -> barge-in returns 2.
        fogg.write("down_at", fogg.now_ms() + 5000)
        self.assertEqual(fogg.cmd_speak({}, ["-n", wav16, "Interrupted"]), 2)
        fogg.remove("down_at")

        # 8-bit WAV rejected.
        wav8 = os.path.join(self.tmp.name, "clip8.wav")
        make_wav(wav8, frames=400, rate=16000, sampwidth=1)
        with self.assertRaises(fogg.Problem):
            fogg.cmd_speak({}, ["-n", wav8])

        # Missing file rejected.
        with self.assertRaises(fogg.Problem):
            fogg.cmd_speak({}, ["-n", os.path.join(self.tmp.name, "missing.wav")])


class TestTurnTaking(unittest.TestCase):
    """Who has the floor: talking on, pressing again, speaking over fogg."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def logged(self):
        try:
            with open(self.log_path, encoding="utf-8") as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    ANSWER = {"route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}]}

    def test_sentences_of_keeps_the_text_and_short_openers(self):
        text = "Sure. It is 3.5 km from here, more or less. Shall I open a map?  "
        parts = fogg.sentences_of(text)
        self.assertEqual("".join(parts), text)
        self.assertEqual([p.strip() for p in parts],
                         ["Sure. It is 3.5 km from here, more or less.", "Shall I open a map?"])
        self.assertEqual(fogg.sentences_of("Yes."), ["Yes."])
        self.assertEqual(fogg.sentences_of(""), [])

    def test_unfinished_tells_a_breath_from_an_end(self):
        for text in ("search for the", "Search for the...", "open Firefox and", "play some,", "remind me because"):
            with self.subTest(text=text):
                self.assertTrue(fogg.unfinished(text))
        for text in ("what time is it", "turn it on", "What is that for?", "who should I talk to", "", "42."):
            with self.subTest(text=text):
                self.assertFalse(fogg.unfinished(text))

    def test_echo_of_knows_foggs_own_words(self):
        said = "It is about forty two kilometres, a bit over twenty six miles."
        self.assertTrue(fogg.echo_of("about forty two kilometres", said))
        self.assertTrue(fogg.echo_of("twenty six miles", said))
        self.assertFalse(fogg.echo_of("Okay, stop.", said))
        self.assertFalse(fogg.echo_of("kilometres", said))   # one word may be a question
        self.assertFalse(fogg.echo_of("and in nautical miles please", said))

    def test_phrase_start_goes_back_to_the_last_silence(self):
        rate = 16000
        tone = array.array("h", (int(8000 * math.sin(2 * math.pi * 300 * i / rate)) for i in range(rate)))
        pcm = (tone + array.array("h", [0] * int(rate * 0.3)) + tone).tobytes()
        self.assertAlmostEqual(fogg.phrase_start(pcm, rate, 1, 2.0, 8000 / 32768 / 3), 1.26, delta=0.04)
        self.assertEqual(fogg.phrase_start(pcm, rate, 1, 0.8, 8000 / 32768 / 3), 0.0)

    def test_recent_exchanges_says_where_an_answer_was_cut(self):
        entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 5)),
                 "heard": "tell me about the moon", "barged_in": True, "said": "The moon is",
                 "did": [{"route": "answer", "args": {"text": "The moon is far. Very far."}}]}
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 4}})
        self.assertIn("you said: The moon is far. Very far.", out)
        self.assertIn('the user cut in when you had got as far as: "The moon is"', out)

    def test_handle_taken_back_does_and_logs_nothing(self):
        asked = []

        def taken_back(final=False):
            asked.append(final)
            return final   # they spoke on just as the model's reply came in

        with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Forty two."})], {"model_ms": 5})):
            with self.assertRaises(fogg.TalkedOn):
                fogg.handle(self.ANSWER, "meaning", window={"class": "", "title": ""}, taken_back=taken_back)
            self.assertEqual(asked, [True])
            self.assertEqual(self.logged(), [])
            self.assertEqual([m["state"] for m in self.server.messages], ["thinking"])

            event = fogg.handle(self.ANSWER, "meaning", window={"class": "", "title": ""},
                               taken_back=lambda final=False: False)
        self.assertEqual(event["did"][0]["route"], "answer")
        last = self.server.messages[-1]
        self.assertEqual((last["state"], last["text"], last["heard"]), ("done", "Forty two.", "meaning"))

    def test_handle_keeps_the_spark_listening_when_the_key_is_down_again(self):
        fogg.write("recording", "999")
        with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Forty two."})], {})), \
             mock.patch.object(fogg, "speak_answer") as m_speak, \
             mock.patch.object(fogg, "voice_enabled", return_value=True):
            fogg.handle(self.ANSWER, "meaning", window={"class": "", "title": ""})
        m_speak.assert_not_called()
        last = self.server.messages[-1]
        self.assertEqual((last["state"], last["text"], last["kind"]), ("listening", "Forty two.", "answer"))

    def test_claude_stops_when_the_user_talks_on(self):
        import sys
        cfg = {"model": {"timeout_s": 10, "claude": {
            "command": [sys.executable, "-c", "import sys, time; sys.stdin.readline(); time.sleep(30)"]}}}
        brain = fogg.Claude(cfg, {})
        t0 = time.monotonic()
        with self.assertRaises(fogg.TalkedOn):
            fogg.decide(cfg, {}, "open the", {}, brain, stop=lambda: time.monotonic() - t0 > 0.2)
        self.assertLess(time.monotonic() - t0, 2)
        brain.proc.wait(timeout=3)   # stopped, not left to finish

    def test_finish_joins_what_was_said_before_the_second_press(self):
        fogg.write("recording", "200")
        fogg.write("carry", json.dumps({"text": "open the", "for": "200"}))
        with mock.patch.object(fogg, "heard_text", return_value="browser please"), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "", "title": "", "address": ""}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish({}, session="200")
        self.assertEqual(m_handle.call_args[0][1], "open the browser please")
        self.assertTrue(m_handle.call_args[1]["facts"]["joined"])
        self.assertEqual(fogg.read("carry"), "")
        self.assertEqual(fogg.read("stage"), "")   # nothing left to take back

        # Words waiting for another recording are not this one's.
        fogg.write("recording", "300")
        fogg.write("carry", json.dumps({"text": "stale words", "for": "250"}))
        with mock.patch.object(fogg, "heard_text", return_value="mute"), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish({}, session="300")
        self.assertEqual(m_handle.call_args[0][1], "mute")

    def test_finish_says_cancelled_or_heard_nothing(self):
        # Pressed again while fogg was deciding, and said nothing: taken back.
        fogg.write("recording", "200")
        fogg.write("carry", json.dumps({"text": "delete everything", "for": "200"}))
        with mock.patch.object(fogg, "heard_text", return_value=""), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish({}, session="200")
        m_handle.assert_not_called()
        last = self.server.messages[-1]
        self.assertEqual((last["state"], last["text"], last["quiet"]), ("done", "Cancelled", True))
        self.assertTrue(self.logged()[-1]["cancelled"])

        # A long press with nothing in it is answered; a slip of the finger is not.
        for held_ms, want in ((1500, "done"), (200, "idle")):
            session = str(fogg.now_ms() - held_ms)
            fogg.write("recording", session)
            with mock.patch.object(fogg, "heard_text", return_value=""), \
                 mock.patch.object(fogg, "focused_window", return_value={}):
                fogg.finish({}, session=session)
            self.assertEqual(self.server.messages[-1]["state"], want)
        self.assertEqual([m.get("text") for m in self.server.messages if m["state"] == "done"],
                         ["Cancelled", "Heard nothing"])

    def test_finish_keeps_the_words_when_the_key_goes_down_again(self):
        fogg.write("recording", "200")
        fogg.write("again", "200 260")
        with mock.patch.object(fogg, "heard_text", return_value="open the"), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle", side_effect=fogg.TalkedOn()):
            fogg.finish({}, session="200")
        self.assertEqual(json.loads(fogg.read("carry")), {"text": "open the", "for": "260"})
        self.assertEqual(fogg.read("again"), "")
        self.assertEqual(fogg.carried("260"), "open the")

    def test_pressed_again_is_settled_once(self):
        taken_back = fogg.pressed_again("200")
        self.assertFalse(taken_back())
        fogg.write("again", "200 260")
        self.assertTrue(taken_back())
        self.assertTrue(taken_back(final=True))
        fogg.remove("again")
        self.assertFalse(taken_back(final=True))
        self.assertEqual(fogg.read("stage"), "acting 200")   # too late to take back now

    def test_key_down_while_fogg_is_busy_still_records(self):
        started = []
        int_cfg = {"keys": {"active_press": "interrupt"}}
        with mock.patch.object(fogg, "start_recording", side_effect=started.append), \
             mock.patch.object(fogg, "after_start") as m_after, \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             fogg.locked("busy"):
            # The model has not answered: the user was not finished.
            fogg.write("stage", "deciding 111")
            self.assertEqual(fogg.cmd_down(int_cfg), 0)
            self.assertEqual(fogg.read("again"), f"111 {started[0]}")
            self.assertTrue(m_after.call_args[0][2])
            self.assertEqual(fogg.read("mode"), "started")
            # fogg is acting or speaking: a new utterance, nothing carried.
            fogg.remove("again")
            fogg.write("stage", "acting 111")
            self.assertEqual(fogg.cmd_down(int_cfg), 0)
            self.assertEqual(fogg.read("again"), "")
            self.assertFalse(m_after.call_args[0][2])
        self.assertEqual(len(started), 2)

    def _speak_with_listener(self, verdict):
        """Play 0.9 s with a pretend player while a pretend listener hears a
        sound over it, then gives its verdict. Returns (exit code, players started, told)."""
        wav = os.path.join(self.tmp.name, "clip.wav")
        make_wav(wav, frames=int(16000 * 0.9))
        players, told = [], {}

        def fake_popen(argv, **kw):
            proc = mock.MagicMock()
            proc.poll.return_value = None
            players.append(argv)
            return proc

        def listener():
            time.sleep(0.25)
            fogg.write("hush", "pause")
            time.sleep(0.25)
            fogg.write("hush", verdict)

        threading.Thread(target=listener, daemon=True).start()
        with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            code = fogg.speak_wav({}, wav, text="one two three four five six", told=told)
        return code, players, told

    def test_speaking_over_fogg_stops_it_and_a_cough_does_not(self):
        code, players, told = self._speak_with_listener("stop")
        self.assertEqual(code, 2)
        self.assertEqual(len(players), 1)
        self.assertLess(told["said"], len("one two three four five six"))
        self.assertEqual(fogg.read("speaking"), "")

        t0 = time.monotonic()
        code, players, told = self._speak_with_listener("go")
        self.assertEqual(code, 0)
        self.assertEqual(len(players), 2)                 # taken up again
        self.assertGreater(time.monotonic() - t0, 1.3)    # from the start of the phrase
        self.assertEqual(told["said"], len("one two three four five six"))
        self.assertEqual(fogg.read("hush"), "")

    def test_speak_answer_says_sentences_and_remembers_where_it_was_cut(self):
        script = (
            "import sys, wave; sys.stdin.read(); "
            "w = wave.open(sys.argv[1], 'wb'); w.setnchannels(1); w.setsampwidth(2); "
            "w.setframerate(16000); w.writeframes(b'\\x00\\x00' * 800); w.close()"
        )
        cfg = {"voice": {"command": ["python3", "-c", script, "{wav}"]}}
        answer = "The moon is far away. About 384 thousand kilometres. Want more?"
        calls = []

        def fake_speak(cfg, wav, text="", lit=None, last=True, told=None, **kw):
            calls.append((lit, last, os.path.exists(wav)))
            told["said"] = lit[1]
            return 0

        with mock.patch.object(fogg, "speak_wav", side_effect=fake_speak):
            facts = fogg.speak_answer(cfg, answer)
        self.assertEqual(facts["spoken"], True)
        self.assertNotIn("barged_in", facts)
        self.assertEqual([c[0] for c in calls], [(0, 22), (22, 53), (53, 63)])
        self.assertEqual([c[1] for c in calls], [False, False, True])
        self.assertTrue(all(c[2] for c in calls))

        def cut_in(cfg, wav, text="", lit=None, last=True, told=None, **kw):
            told["said"] = lit[0] + 8   # in the middle of "384"
            return 2 if lit[0] else 0

        with mock.patch.object(fogg, "speak_wav", side_effect=cut_in):
            facts = fogg.speak_answer(cfg, answer)
        self.assertTrue(facts["barged_in"])
        self.assertEqual(facts["said"], "The moon is far away. About 384")
        # The sentence that was still being made is thrown away when it is done.
        left = lambda: [f for f in os.listdir(self.run_dir) if f.startswith("fogg-voice-")]
        deadline = time.monotonic() + 3
        while left() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(left(), [])

    def test_cue_is_made_once_and_can_be_switched_off(self):
        with mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch("shutil.which", return_value="/usr/bin/pw-play"):
            fogg.cue({}, "awake")
            fogg.cue({"sounds": {"volume": 0.2}}, "awake")
            fogg.cue({"sounds": {"enabled": False}}, "awake")
            fogg.cue({}, "no-such-cue")
        self.assertEqual(m_spawn.call_count, 2)
        self.assertEqual(m_spawn.call_args[0][0][:3], ["pw-play", "--volume", "0.2"])
        with wave.open(os.path.join(self.run_dir, "cue-awake.wav"), "rb") as w:
            self.assertEqual((w.getsampwidth(), w.getnchannels()), (2, 1))
            self.assertAlmostEqual(w.getnframes() / w.getframerate(), 0.16, delta=0.01)

    def test_key_down_interrupts_in_flight_acting_turn_and_new_turn_answers(self):
        import sys
        # Turn 1 enters `acting` (a slow harness subprocess holding `busy`).
        # Pressing the talk key for Turn 2 must interrupt Turn 1 (without
        # carrying Turn 1's words), kill its subprocess, free `busy`, and let
        # Turn 2 answer immediately.
        fake_claude = (
            "import json, sys, time\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'s-slow'}), flush=True)\n"
            "time.sleep(30)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 25, "session_ttl_s": 0, "on_interrupt": "abort"},
            "voice": {"enabled": False},
            "route": [
                {"name": "harness", "action": "harness", "args": {"task": "task"}},
                {"name": "answer", "action": "answer", "args": {"text": "text"}},
            ],
        }
        in_acting = threading.Event()
        orig_write = fogg.write

        def watch_write(name, value=""):
            orig_write(name, value)
            if name == "stage" and str(value).startswith("acting "):
                in_acting.set()

        t1_done = threading.Event()
        t1_err = []

        def run_turn1():
            try:
                fogg.write("recording", "1000")
                with mock.patch.object(fogg, "write", side_effect=watch_write), \
                     mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
                     mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
                     mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "slow task"})], {"model_ms": 5})):
                    fogg.finish(cfg, session="1000", preheard="do a slow task")
            except BaseException as e:
                t1_err.append(e)
            finally:
                t1_done.set()

        th = threading.Thread(target=run_turn1, daemon=True)
        th.start()
        self.assertTrue(in_acting.wait(timeout=3), "turn 1 never entered acting stage")

        # User presses talk key while turn 1 is still stuck in harness.
        started_sessions = []

        def fake_start(sess):
            started_sessions.append(sess)
            fogg.write("recording", sess)

        with mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start") as m_after, \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"):
            self.assertEqual(fogg.cmd_down({**cfg, "keys": {"active_press": "interrupt"}}), 0)
        self.assertEqual(fogg.read("again"), "")
        self.assertFalse(m_after.call_args[0][2])  # carrying is False
        self.assertTrue(t1_done.wait(timeout=4), "turn 1 did not stop promptly on interrupt")
        self.assertEqual(t1_err, [])
        self.assertEqual(fogg.read("carry"), "")
        self.assertEqual(fogg.read("interrupt"), "")

        # Turn 2 now finishes cleanly and answers instead of getting stuck.
        s2 = started_sessions[0]
        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Yes, I'm here."})], {"model_ms": 5})):
            fogg.finish(cfg, session=s2, preheard="Did you get stuck?")
        last = self.server.messages[-1]
        self.assertEqual((last["state"], last["text"]), ("done", "Yes, I'm here."))
        logs = self.logged()
        self.assertTrue(any(e.get("interrupted") and e.get("heard") == "do a slow task" for e in logs))
        self.assertEqual(logs[-1]["heard"], "Did you get stuck?")

    def test_finish_busy_timeout_cancels_voxtype_and_shows_error_not_frozen_transcript(self):
        orig_locked = fogg.locked

        def fast_locked(name, wait=True):
            return orig_locked(name, wait=0.05 if name == "busy" and wait else wait)

        fogg.write("recording", "2000")
        with orig_locked("busy"), \
             mock.patch.object(fogg, "locked", side_effect=fast_locked), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "audio_release") as m_rel:
            fogg.finish({}, session="2000", preheard="Did you get stuck?")

        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        self.assertEqual(fogg.read("recording"), "")
        m_rel.assert_called_with({}, "fogg-key")
        last = self.server.messages[-1]
        self.assertEqual(last["state"], "error")
        self.assertIn("Still busy", last["text"])
        self.assertIn("Still busy", self.logged()[-1]["error"])

    def test_release_respects_worker_claim_and_cmd_cancel_interrupts_busy_turn(self):
        # Worker claiming release avoids release() calling finish() a second time.
        fogg.write("recording", "3000")
        fogg.write("claimed", "3000")
        with mock.patch.object(fogg, "worker_alive", return_value=True), \
             mock.patch.object(fogg, "finish") as m_finish:
            fogg.release({})
        m_finish.assert_not_called()

        # cmd_cancel interrupts an acting turn and stops speech cleanly.
        fogg.write("stage", "acting 3000")
        fogg.write("speaking", "12345 answer\nhello")
        with fogg.locked("busy"), \
             mock.patch.object(fogg, "voxtype"):
            self.assertEqual(fogg.cmd_cancel({}), 0)
        self.assertTrue(fogg._is_interrupted("3000"))
        self.assertFalse(fogg._is_interrupted("3001"))
        self.assertEqual(fogg.read("hush"), "stop")
        self.assertEqual(self.server.messages[-1]["state"], "idle")

        # Cutoff-based interrupt never kills a newer session.
        fogg._request_interrupt("", cutoff_ms=5000)
        self.assertTrue(fogg._is_interrupted("4999"))
        self.assertTrue(fogg._is_interrupted("wake-4999"))
        self.assertFalse(fogg._is_interrupted("5000"))
        self.assertFalse(fogg._is_interrupted("5001"))

    def test_cmd_worker_finally_cancels_orphaned_voxtype_recording(self):
        fogg.write("recording", "4000")
        cfg = {"voice": {"enabled": False}}
        with mock.patch.object(fogg, "subtitles_enabled", return_value=False), \
             mock.patch.object(fogg, "speech_settings", return_value={"stream": False}), \
             mock.patch.object(fogg, "routes_of", side_effect=RuntimeError("boom")), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "audio_release") as m_rel:
            rc = fogg.cmd_worker(cfg, "4000")
        self.assertEqual(rc, 0)
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        self.assertEqual(fogg.read("recording"), "")
        m_rel.assert_called_with(cfg, "fogg-key")
        self.assertTrue(any(m.get("state") in ("error", "done") for m in self.server.messages))

    def test_recent_exchanges_preserves_failure_reason_on_long_turns(self):
        long_heard = "please configure a complicated shortcut " * 15
        long_task = "inspect the entire desktop configuration and bind keys " * 15
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 5)),
            "heard": long_heard,
            "did": [{"route": "harness", "args": {"task": long_task},
                     "error": "Voice harness failed: Voice harness timed out after 120 s"}],
        }
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 4}})
        self.assertIn("(failed: Voice harness failed: Voice harness timed out after 120 s)", out)

    def test_http_providers_abort_promptly_on_stop_during_hung_request_or_stream(self):
        prov = fogg._providers()

        class StalledResp:
            headers = {"Content-Type": "text/event-stream"}

            def __init__(self, gate):
                self.gate = gate
                self.closed = threading.Event()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

            def close(self):
                self.closed.set()
                self.gate.set()

            def __iter__(self):
                yield b'data: {"choices":[{"delta":{"content":"hi"}}]}\n'
                self.gate.wait(timeout=10)

        # 1) Hung urlopen aborts within ~0.5s when stop() fires.
        gate1 = threading.Event()

        def hung_open(req, timeout=None):
            gate1.wait(timeout=10)
            return StalledResp(gate1)

        cfg = {"model": {"provider": "openai", "openai": {"endpoint": "http://127.0.0.1:9/v1", "model": "gpt-test", "api_key_env": ""}}}
        client = prov.ModelClient(cfg, talked_on_cls=fogg.TalkedOn)
        t0 = time.monotonic()
        with mock.patch("urllib.request.urlopen", side_effect=hung_open), \
             mock.patch.object(prov, "resolve_api_key", return_value=("k", "env")):
            with self.assertRaises(fogg.TalkedOn):
                client.chat([{"role": "user", "content": "hi"}], stop=lambda: time.monotonic() - t0 > 0.12)
        self.assertLess(time.monotonic() - t0, 1.5)
        gate1.set()

        # 2) Stalled mid-stream SSE aborts within ~0.5s and closes response.
        gate2 = threading.Event()
        stalled = StalledResp(gate2)
        deltas = []
        t1 = time.monotonic()
        with mock.patch("urllib.request.urlopen", return_value=stalled), \
             mock.patch.object(prov, "resolve_api_key", return_value=("k", "env")):
            with self.assertRaises(fogg.TalkedOn):
                client.chat([{"role": "user", "content": "hi"}],
                            on_delta=deltas.append,
                            stop=lambda: time.monotonic() - t1 > 0.12)
        self.assertLess(time.monotonic() - t1, 1.5)
        self.assertEqual(deltas, ["hi"])
        self.assertTrue(stalled.closed.is_set())

    def test_harness_openai_shell_tool_and_heard_text_abort_promptly_on_stop(self):
        # OpenAI/non-Claude harness shell tool kills sleeping subprocess promptly on stop.
        t0 = time.monotonic()
        with self.assertRaises(fogg.TalkedOn):
            fogg._harness_openai_exec_tool(
                {"safety": {"confirm_destructive": False}}, "shell",
                {"command": "sleep 30"}, self.tmp.name,
                stop=lambda: time.monotonic() - t0 > 0.15,
            )
        self.assertLess(time.monotonic() - t0, 2.0)

        # heard_text() aborts a stalled voxtype stop promptly and cancels recording.
        release_vox = threading.Event()
        vox_calls = []

        def fake_vox(*args, timeout=None):
            vox_calls.append(args)
            if args[:2] == ("record", "stop"):
                release_vox.wait(timeout=10)
            return mock.MagicMock(returncode=0)

        t1 = time.monotonic()
        with mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype", side_effect=fake_vox):
            with self.assertRaises(fogg.TalkedOn):
                fogg.heard_text({"speech": {"timeout_s": 30}}, stop=lambda: time.monotonic() - t1 > 0.12)
        release_vox.set()
        self.assertLess(time.monotonic() - t1, 1.5)
        self.assertIn(("record", "cancel"), vox_calls)

    def test_cmd_listen_self_heals_stale_recording_and_interrupts_acting_turn_by_wake_word(self):
        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            return array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            ).tobytes()

        # Seed a stale recording file (>5s old, no live worker) while voxtype is idle.
        fogg.write("recording", str(fogg.now_ms() - 10_000))

        acting_started = threading.Event()
        interrupted_first = threading.Event()
        turn2_done = threading.Event()
        handled = []

        def fake_handle(cfg, text, taken_back=None, **kwargs):
            handled.append(text)
            if len(handled) == 1:
                # Move past deciding into acting, then wait to be interrupted.
                self.assertFalse(taken_back(final=True))
                acting_started.set()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if taken_back(final=False):
                        interrupted_first.set()
                        raise fogg.TalkedOn()
                    time.sleep(0.02)
                return {"heard": text, "did": [{"route": "answer", "args": {"text": "too late"}}]}
            turn2_done.set()
            return {"heard": text, "did": [{"route": "answer", "args": {"text": "Stopped."}}]}

        # Staged audio stream so turn 1 deterministically enters acting before stage 2 plays.
        stage1 = tone_frames(10, 2) + tone_frames(25, 250) + tone_frames(26, 2)
        stage2 = (
            tone_frames(10, 2)
            + tone_frames(24, 250) + tone_frames(22, 2)  # non-wake chatter -> ignored
            + tone_frames(24, 250) + tone_frames(26, 2)  # "Fogg, cancel" -> interrupts!
            + tone_frames(10, 2)
        )

        class StagedStdout:
            def __init__(self):
                self.buf1 = io.BytesIO(stage1)
                self.buf2 = io.BytesIO(stage2)
                self.on_second = False

            def read(self, n):
                if not self.on_second:
                    chunk = self.buf1.read(n)
                    if chunk:
                        return chunk
                    acting_started.wait(timeout=3.0)
                    self.on_second = True
                chunk = self.buf2.read(n)
                if chunk:
                    return chunk
                turn2_done.wait(timeout=3.0)
                return b""

        transcripts = iter([
            "Fogg, slow task",      # wake check
            "Fogg, slow task",      # final turn 1
            "just chatting here",   # non-wake speech while acting -> ignored
            "Fogg, cancel",         # wake check while acting -> interrupts!
            "Fogg, cancel",         # final turn 2
        ])

        def fake_whisper(w, pcm, timeout=30):
            return next(transcripts, "")

        fake_source = mock.MagicMock()
        fake_source.stdout = StagedStdout()
        fake_source.poll.return_value = None

        cfg = {
            "wake": {
                "words": ["fogg", "fog"],
                "device": fogg.AEC_SOURCE,
                "loudness": 2.0,
                "min_level": 0.0003,
                "check_s": 0.65,
                "pause_s": 0.3,
                "unfinished_s": 0.0,
                "converse_s": 0,
                "ask_s": 0,
                "url": "http://127.0.0.1:1/inference",
            },
            "subtitles": {"enabled": False},
            "speech": {"stream": False},
            "overlay": {"show_heard": True, "done_ms": 300},
            "voice": {"enabled": False},
            "sounds": {"enabled": False},
            "audio": {"pause_other": False},
        }

        with mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:1/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=fake_whisper), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
             mock.patch("subprocess.Popen", return_value=fake_source):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(fogg.read("recording"), "")
        self.assertTrue(acting_started.is_set(), "turn 1 never entered acting")
        self.assertTrue(interrupted_first.is_set(), "wake word failed to interrupt acting turn")
        self.assertEqual(handled, ["slow task", "cancel"])


class TestWhisperAndWakeCLI(unittest.TestCase):
    def test_start_whisper_flags_for_gpu_cpu_threads_and_vad(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = os.path.join(tmp, "model.bin")
            vad = os.path.join(tmp, "vad.bin")
            open(model, "wb").close()
            open(vad, "wb").close()

            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            captured = []

            def fake_popen(argv, **kwargs):
                captured.append(argv)
                return fake_proc

            w = fogg.wake_settings({"wake": {"model": model, "vad_model": vad, "gpu": False, "threads": 6, "vad_threshold": 0.6, "device": "@DEFAULT_SOURCE@"}})
            with mock.patch.object(fogg, "STATE_DIR", tmp), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen), \
                 mock.patch("urllib.request.urlopen") as m_open:
                m_open.return_value.close.return_value = None
                fogg.start_whisper(w)

            argv = captured[0]
            self.assertIn("--no-gpu", argv)
            self.assertEqual(argv[argv.index("-t") + 1], "6")
            self.assertEqual(argv[argv.index("-bs") + 1], "1")
            self.assertEqual(argv[argv.index("-bo") + 1], "1")
            self.assertIn("--vad", argv)
            self.assertEqual(argv[argv.index("--vad-min-speech-duration-ms") + 1], "100")
            self.assertEqual(argv[argv.index("--vad-speech-pad-ms") + 1], "150")
            self.assertEqual(argv[argv.index("--vad-threshold") + 1], "0.6")

    def test_default_wake_hint_and_filler_prefixes(self):
        self.assertIn("Assistant name: Fogg", fogg.default_wake_hint(["fogg", "fog"]))
        self.assertIn("Assistant name: Nova", fogg.default_wake_hint(["nova"]))
        pat = fogg.wake_pattern(["fogg", "fog"])
        self.assertEqual(fogg.split_wake("Um, fogg, what time is it?", pat), (True, "what time is it?"))
        self.assertEqual(fogg.split_wake("Uh fog", pat), (True, ""))
        self.assertEqual(fogg.split_wake("the fog is thick", pat), (False, "the fog is thick"))

    def test_normalize_pcm_boosts_quiet_speech_and_preserves_silence_or_loud(self):
        # Pure silence stays silent.
        silence = b"\x00\x00" * 400
        self.assertEqual(fogg.normalize_pcm(silence), silence)

        # Tiny noise below min_peak stays untouched.
        tiny = array.array("h", [2, -2, 3, -3] * 100).tobytes()
        self.assertEqual(fogg.normalize_pcm(tiny), tiny)

        # Quiet AEC-attenuated speech (peak ~0.002 = amp 65) is boosted by max_gain (32x) -> ~2080.
        quiet = array.array("h", (int(65 * math.sin(2 * math.pi * 400 * i / 16000)) for i in range(400))).tobytes()
        boosted = fogg.normalize_pcm(quiet)
        out = array.array("h")
        out.frombytes(boosted)
        self.assertGreater(max(abs(x) for x in out), 1800)
        self.assertLessEqual(max(abs(x) for x in out), 2200)

        # Medium-quiet speech (peak ~0.05 = amp 1638) scales smoothly to target (~0.35 = amp 11468).
        med = array.array("h", (int(1638 * math.sin(2 * math.pi * 400 * i / 16000)) for i in range(400))).tobytes()
        boosted_med = fogg.normalize_pcm(med)
        out_med = array.array("h")
        out_med.frombytes(boosted_med)
        self.assertAlmostEqual(max(abs(x) for x in out_med) / 32768.0, 0.35, delta=0.02)

        # Already-loud speech (>= target) is untouched.
        loud = array.array("h", (int(16000 * math.sin(2 * math.pi * 400 * i / 16000)) for i in range(400))).tobytes()
        self.assertEqual(fogg.normalize_pcm(loud), loud)

    def test_wake_whisper_url_reuses_compatible_stt_and_respects_overrides(self):
        with mock.patch("os.path.exists", return_value=True), \
             mock.patch.object(fogg, "aec_device", return_value="fogg-echo-cancel-source"):
            cfg = {"subtitles": {"url": "http://127.0.0.1:8179/inference"}}
            w = fogg.wake_settings(cfg)
            with mock.patch.object(fogg, "_tcp_open", return_value=True):
                self.assertEqual(fogg.wake_whisper_url(cfg, w), "http://127.0.0.1:8179/inference")
            with mock.patch.object(fogg, "_tcp_open", return_value=False):
                self.assertIsNone(fogg.wake_whisper_url(cfg, w))

            # Explicit gpu=False disables shared GPU STT reuse.
            cfg_cpu = {"wake": {"gpu": False}, "subtitles": {"url": "http://127.0.0.1:8179/inference"}}
            w_cpu = fogg.wake_settings(cfg_cpu)
            with mock.patch.object(fogg, "_tcp_open", return_value=True):
                self.assertIsNone(fogg.wake_whisper_url(cfg_cpu, w_cpu))

            # Explicit wake.url is honored directly when reachable.
            cfg_url = {"wake": {"url": "http://127.0.0.1:9999/inference"}}
            w_url = fogg.wake_settings(cfg_url)
            with mock.patch.object(fogg, "_tcp_open", return_value=True):
                self.assertEqual(fogg.wake_whisper_url(cfg_url, w_url), "http://127.0.0.1:9999/inference")

    def test_cmd_listen_wakes_fast_on_quiet_aec_and_progressive_checks(self):
        # End-to-end offline simulation of cmd_listen with synthetic quiet AEC speech
        # (peak ~0.002, well below the legacy 0.004 cutoff) + progressive wake check.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir = os.path.join(tmp.name, "run")
        state_dir = os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        def tone_frames(n_frames, amp):
            out = bytearray()
            total = n_frames * fogg.FRAME
            samples = array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            )
            out.extend(samples.tobytes())
            return bytes(out)

        # 0.3s quiet room (amp=2 -> ~0.00004), then 1.0s quiet AEC speech (amp=80 -> ~0.002),
        # then 0.9s silence so pause_s (0.6s) fires, then EOF.
        audio_stream = tone_frames(10, 2) + tone_frames(34, 80) + tone_frames(30, 2)
        fake_source = mock.MagicMock()
        fake_source.stdout = io.BytesIO(audio_stream)
        fake_source.poll.return_value = None

        heard_calls = []

        def fake_whisper(w, pcm, timeout=30):
            dur_s = len(pcm) / (fogg.RATE * 2)
            heard_calls.append(round(dur_s, 2))
            # First quick check (0.65s) simulates mid-word cut; second progressive check matches!
            if len(heard_calls) == 1:
                return ""
            return "Fogg, what time is it?"

        handled = []
        done_evt = threading.Event()

        def fake_handle(cfg, text, **kwargs):
            handled.append(text)
            done_evt.set()
            return {"heard": text, "did": [{"route": "answer", "args": {"text": "Noon."}}]}

        cfg = {
            "wake": {"device": fogg.AEC_SOURCE, "pause_s": 0.6, "converse_s": 0},
            "subtitles": {"enabled": False, "url": "http://127.0.0.1:8179/inference"},
            "overlay": {"show_heard": False},
        }
        with mock.patch.multiple(
            fogg,
            RUN=run_dir,
            STATE_DIR=state_dir,
            SOCK=sock_path,
            VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state"),
        ), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "start_whisper") as m_start_whisper, \
             mock.patch.object(fogg, "whisper_text", side_effect=fake_whisper), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            # cmd_listen hits Problem("The microphone stopped") on EOF and returns 1.
            rc = fogg.cmd_listen(cfg, ["-n"])
            done_evt.wait(timeout=2.0)

        self.assertEqual(rc, 1)
        m_start_whisper.assert_not_called()
        # First check happened promptly near check_s (0.65s), well before legacy 1.5s.
        self.assertGreaterEqual(len(heard_calls), 2)
        self.assertLess(heard_calls[0], 0.9)
        self.assertEqual(handled, ["what time is it?"])
        states = [m.get("state") for m in overlay_srv.messages]
        self.assertIn("listening", states)
        self.assertIn("thinking", states)

    def test_cmd_wake_status_and_off(self):
        def fake_run(results):
            it = iter(results)
            return lambda argv, **kw: mock.MagicMock(returncode=0, stdout=next(it), stderr="")

        buf = io.StringIO()
        with mock.patch("subprocess.run", side_effect=fake_run(["inactive\n", "enabled\n"])), \
             mock.patch("sys.stdout", new=buf):
            self.assertEqual(fogg.cmd_wake(["status"]), 0)
        self.assertIn("enabled at login", buf.getvalue())

        # `fogg wake off` does not flash overlay when already inactive.
        with mock.patch("subprocess.run", side_effect=fake_run(["inactive\n", ""])), \
             mock.patch.object(fogg, "overlay") as m_overlay, \
             mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(fogg.cmd_wake(["off"]), 0)
        m_overlay.assert_not_called()

        # `fogg wake off` does flash overlay when active.
        with mock.patch("subprocess.run", side_effect=fake_run(["active\n", ""])), \
             mock.patch.object(fogg, "overlay") as m_overlay, \
             mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(fogg.cmd_wake(["off"]), 0)
        m_overlay.assert_called_once()

        # Shipped config defaults wake.enabled to false; `wake on` / `wake off` persist it.
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertIs(shipped["wake"]["enabled"], False)
        self.assertFalse(fogg.wake_enabled(shipped))

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write("[wake]\nenabled = false\n")
        cfg = {"wake": {"enabled": False}}
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            with mock.patch.object(fogg, "_install_and_start_unit"), \
                 mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(fogg.cmd_wake(["on"], cfg), 0)
            self.assertTrue(cfg["wake"]["enabled"])
            with open(cfg_path, "rb") as fh:
                self.assertIs(tomllib.load(fh)["wake"]["enabled"], True)

            with mock.patch("subprocess.run", side_effect=fake_run(["inactive\n", ""])), \
                 mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(fogg.cmd_wake(["off"], cfg), 0)
            self.assertFalse(cfg["wake"]["enabled"])
            with open(cfg_path, "rb") as fh:
                self.assertIs(tomllib.load(fh)["wake"]["enabled"], False)

    def test_followup_defaults_and_setting_rules(self):
        w = fogg.wake_settings({"wake": {"device": "@DEFAULT_SOURCE@"}})
        self.assertEqual(w["converse_s"], 10.0)
        self.assertEqual(w["ask_s"], 10.0)
        self.assertEqual(fogg.normalize_setting("wake", "converse_s", 10), 10)
        self.assertEqual(fogg.normalize_setting("wake", "converse_s", 300), 300)
        self.assertEqual(fogg.normalize_setting("wake", "converse_s", 999), 600)
        self.assertEqual(fogg.normalize_setting("wake", "ask_s", 600), 600)
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        self.assertEqual(cfg["wake"]["converse_s"], 10)
        self.assertEqual(cfg["wake"]["ask_s"], 10)

    def test_followup_outcome_and_window_calculation(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)

        # Default keep_caption=True: bubble persists for the full follow-up window (clear_ms == 0).
        self.assertTrue(cfg["overlay"]["keep_caption"])
        ev_ans = {"heard": "hi", "spoken": True, "did": [{"route": "answer", "args": {"text": "Hello."}}]}
        res = fogg.followup_outcome(cfg, ev_ans)
        self.assertEqual(res["mode"], "answer")
        self.assertEqual(res["text"], "Hello.")
        win, clear_ms, label = fogg.followup_window_s(cfg, res)
        self.assertEqual(win, 10.0)
        self.assertEqual(label, "Listening")
        self.assertEqual(clear_ms, 0)

        # Opt-out keep_caption=False: spoken answer auto-fades early with brief text linger clear_ms.
        cfg_fade = {**cfg, "overlay": {**cfg["overlay"], "keep_caption": False}}
        win_f, clear_f, _ = fogg.followup_window_s(cfg_fade, res)
        self.assertEqual(win_f, 10.0)
        self.assertGreaterEqual(clear_f, 3000)
        self.assertLess(clear_f, 10000)

        # Vision route now triggers the follow-up window too.
        ev_vis = {"heard": "what's this", "spoken": True,
                  "did": [{"route": "vision", "args": {"scope": "window"}, "answer": "A terminal."}]}
        res_vis = fogg.followup_outcome(cfg, ev_vis)
        self.assertEqual(res_vis["mode"], "answer")
        self.assertEqual(res_vis["text"], "A terminal.")
        win_vis, clear_vis, label_vis = fogg.followup_window_s(cfg, res_vis)
        self.assertEqual(win_vis, 10.0)
        self.assertEqual(clear_vis, 0)
        self.assertEqual(label_vis, "Listening")

        # Question reply uses max(converse_s, ask_s) so a lower ask_s never shrinks converse_s.
        cfg_q = {**cfg, "wake": {**cfg["wake"], "converse_s": 10, "ask_s": 6}}
        ev_q = {"heard": "open it", "spoken": True, "did": [{"route": "answer", "args": {"text": "Which file?"}}]}
        win_q, _, _ = fogg.followup_window_s(cfg_q, fogg.followup_outcome(cfg_q, ev_q))
        self.assertEqual(win_q, 10.0)
        cfg_q2 = {**cfg, "wake": {**cfg["wake"], "converse_s": 10, "ask_s": 45}}
        win_q2, _, _ = fogg.followup_window_s(cfg_q2, fogg.followup_outcome(cfg_q2, ev_q))
        self.assertEqual(win_q2, 45.0)

        # Unspoken answer adds reading time; persists by default (0), clears after reading_ms when keep_caption=False.
        ev_silent = {"heard": "hi", "spoken": False, "did": [{"route": "answer", "args": {"text": "Hello there."}}]}
        win_s, clear_s, _ = fogg.followup_window_s(cfg, fogg.followup_outcome(cfg, ev_silent))
        self.assertGreater(win_s, 10.0)
        self.assertEqual(clear_s, 0)
        _, clear_sf, _ = fogg.followup_window_s(cfg_fade, fogg.followup_outcome(cfg_fade, ev_silent))
        self.assertEqual(clear_sf, fogg.reading_ms(cfg_fade, "Hello there."))

        # Action route (e.g. screenshot) keeps label by default (0), clears after done_ms when keep_caption=False.
        ev_act = {"heard": "take a screenshot", "did": [{"route": "screenshot", "args": {"what": "smart"}}]}
        res_act = fogg.followup_outcome(cfg, ev_act)
        self.assertEqual(res_act["mode"], "action")
        self.assertEqual(res_act["text"], "Screenshot")
        win_act, clear_act, label_act = fogg.followup_window_s(cfg, res_act)
        self.assertEqual(win_act, 10.0)
        self.assertEqual(clear_act, 0)
        self.assertEqual(label_act, "Listening")
        _, clear_act_f, _ = fogg.followup_window_s(cfg_fade, res_act)
        self.assertEqual(clear_act_f, cfg_fade["overlay"]["done_ms"])

        # Explicit exit routes end the window immediately.
        for ev_end in (
            {"heard": "that's all", "did": [{"route": "stay", "args": {"state": "off"}}]},
            {"heard": "go to sleep", "did": [{"route": "wake_word", "args": {"state": "off"}}]},
            {"heard": "lock screen", "did": [{"route": "lock", "args": {}}]},
        ):
            r_end = fogg.followup_outcome(cfg, ev_end)
            self.assertEqual(r_end["mode"], "end")
            self.assertEqual(fogg.followup_window_s(cfg, r_end)[0], 0.0)

        # Ignore route classifies as ignore (caller preserves remaining window without resetting).
        ev_ign = {"heard": "cough", "did": [{"route": "ignore", "args": {}}]}
        self.assertEqual(fogg.followup_outcome(cfg, ev_ign)["mode"], "ignore")

        # converse_s = 0 disables automatic follow-up.
        cfg_off = {**cfg, "wake": {**cfg["wake"], "converse_s": 0, "ask_s": 0}}
        self.assertEqual(fogg.followup_window_s(cfg_off, res)[0], 0.0)
        self.assertEqual(fogg.followup_window_s(cfg_off, res_act)[0], 0.0)

        # Staying mode uses stay_s, "Staying" label, and keeps caption visible by default.
        win_stay, clear_stay, label_stay = fogg.followup_window_s(cfg, res, staying=True)
        self.assertEqual(win_stay, float(cfg["wake"]["stay_s"]))
        self.assertEqual(clear_stay, 0)
        self.assertEqual(label_stay, "Staying")
        _, clear_stay_f, _ = fogg.followup_window_s(cfg_fade, res, staying=True)
        self.assertGreaterEqual(clear_stay_f, 3000)

    def test_caption_bubble_voice_route(self):
        import shutil
        import tomllib
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertIn("caption_bubble", routes)
            route = routes["caption_bubble"]

            # Status reports default persistent mode.
            st = fogg.perform(cfg, route, {"mode": "status"}, "are subtitles persistent?")
            self.assertEqual(st["kind"], "answer")
            self.assertEqual(st["answer"], "Captions stay visible until Fogg hides.")

            # Dry-run does not modify config file or in-memory cfg.
            dry = fogg.perform(cfg, route, {"mode": "fade"}, "auto-fade subtitles", dry=True)
            self.assertEqual(dry["answer"], "Would auto-fade captions early.")
            self.assertTrue(cfg["overlay"]["keep_caption"])

            # Switching to fade persists to disk and updates live cfg immediately.
            res_fade = fogg.perform(cfg, route, {"mode": "fade"}, "auto-fade subtitles")
            self.assertEqual(res_fade["kind"], "answer")
            self.assertEqual(res_fade["answer"], "Captions will auto-fade early.")
            self.assertFalse(cfg["overlay"]["keep_caption"])
            with open(cfg_path, "rb") as fh:
                disk = tomllib.load(fh)
            self.assertFalse(disk["overlay"]["keep_caption"])

            # Immediate post-turn follow-up window applies the new auto-fade setting.
            ev_fade = {"heard": "auto-fade subtitles", "spoken": True,
                       "did": [{"route": "caption_bubble", "args": {"mode": "fade"}, "answer": res_fade["answer"]}]}
            _, clear_after_fade, _ = fogg.followup_window_s(cfg, fogg.followup_outcome(cfg, ev_fade))
            self.assertGreaterEqual(clear_after_fade, 3000)

            # Toggle flips back to persist and clears clear_ms immediately.
            res_tog = fogg.perform(cfg, route, {"mode": "toggle"}, "toggle persistent captions")
            self.assertEqual(res_tog["answer"], "Captions will stay visible while Fogg is on screen.")
            self.assertTrue(cfg["overlay"]["keep_caption"])
            ev_tog = {"heard": "toggle persistent captions", "spoken": True,
                      "did": [{"route": "caption_bubble", "args": {"mode": "toggle"}, "answer": res_tog["answer"]}]}
            _, clear_after_persist, _ = fogg.followup_window_s(cfg, fogg.followup_outcome(cfg, ev_tog))
            self.assertEqual(clear_after_persist, 0)

            # Status after persist.
            self.assertEqual(
                fogg.perform(cfg, route, {}, "caption bubble status")["answer"],
                "Captions stay visible until Fogg hides.",
            )

            # Direct helper rejects invalid mode cleanly.
            with self.assertRaises(fogg.Problem):
                fogg.caption_bubble_run(cfg, mode="bogus")

            # Full handle() turn executes voice command and speaks confirmation.
            with mock.patch.object(fogg, "RUN", tmp.name), \
                 mock.patch.object(fogg, "STATE_DIR", tmp.name), \
                 mock.patch.object(fogg, "decide", return_value=([("caption_bubble", {"mode": "fade"})], {"model_ms": 5})), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "cue"), \
                 mock.patch.object(fogg, "voice_enabled", return_value=False):
                ev = fogg.handle(cfg, "fade out subtitles early", facts={"wake": True}, window={"class": "foot", "title": "~"})
            self.assertEqual(ev["did"][0]["answer"], "Captions will auto-fade early.")
            self.assertFalse(cfg["overlay"]["keep_caption"])

    def test_followup_window_voice_route(self):
        import shutil
        import tomllib
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertIn("followup_window", routes)
            route = routes["followup_window"]

            # Status reports current 10s default.
            st = fogg.perform(cfg, route, {"op": "status"}, "how long do you keep listening?")
            self.assertEqual(st["kind"], "answer")
            self.assertEqual(st["answer"], "Follow-up window is 10 seconds.")

            # Dry-run does not alter config file or in-memory cfg.
            dry = fogg.perform(cfg, route, {"op": "set", "seconds": "12"}, "set follow-up to 12 seconds", dry=True)
            self.assertEqual(dry["answer"], "Would set follow-up window to 12 seconds.")
            self.assertEqual(cfg["wake"]["converse_s"], 10)

            # Set to 12 seconds persists to config.toml and updates live cfg in-place.
            res = fogg.perform(cfg, route, {"op": "set", "seconds": "12"}, "set follow-up window to 12 seconds")
            self.assertEqual(res["kind"], "answer")
            self.assertEqual(res["answer"], "Follow-up window set to 12 seconds.")
            self.assertEqual(cfg["wake"]["converse_s"], 12)
            self.assertEqual(cfg["wake"]["ask_s"], 12)
            with open(cfg_path, "rb") as fh:
                disk = tomllib.load(fh)
            self.assertEqual(disk["wake"]["converse_s"], 12)
            self.assertEqual(disk["wake"]["ask_s"], 12)

            # Immediate post-turn follow-up window reflects the newly set 12s right away.
            ev_set = {"heard": "set follow-up window to 12 seconds", "spoken": True,
                      "did": [{"route": "followup_window", "args": {"op": "set", "seconds": "12"}, "answer": res["answer"]}]}
            self.assertEqual(fogg.followup_window_s(cfg, fogg.followup_outcome(cfg, ev_set))[0], 12.0)

            # Duration string and relative adjustments work cleanly.
            res_dur = fogg.perform(cfg, route, {"op": "set", "seconds": "1 minute"}, "set follow-up to one minute")
            self.assertEqual(res_dur["answer"], "Follow-up window set to 1 minute.")
            self.assertEqual(cfg["wake"]["converse_s"], 60)

            res_dec = fogg.perform(cfg, route, {"op": "decrease", "seconds": "15"}, "reduce follow-up by 15 seconds")
            self.assertEqual(res_dec["answer"], "Follow-up window set to 45 seconds.")
            self.assertEqual(cfg["wake"]["converse_s"], 45)

            res_inc = fogg.perform(cfg, route, {"op": "increase"}, "increase follow-up window")
            self.assertEqual(res_inc["answer"], "Follow-up window set to 50 seconds.")
            self.assertEqual(cfg["wake"]["converse_s"], 50)

            # Clamps above 600s max.
            res_max = fogg.perform(cfg, route, {"op": "set", "seconds": "999"}, "set follow-up to 999 seconds")
            self.assertEqual(res_max["answer"], "Follow-up window set to 10 minutes.")
            self.assertEqual(cfg["wake"]["converse_s"], 600)

            # Turning off sets both to 0 and immediately ends post-turn follow-up.
            res_off = fogg.perform(cfg, route, {"op": "off"}, "turn off follow-up listening")
            self.assertEqual(res_off["answer"], "Follow-up listening turned off.")
            self.assertEqual(cfg["wake"]["converse_s"], 0)
            self.assertEqual(cfg["wake"]["ask_s"], 0)
            ev_off = {"heard": "turn off follow-up listening", "spoken": True,
                      "did": [{"route": "followup_window", "args": {"op": "off"}, "answer": res_off["answer"]}]}
            self.assertEqual(fogg.followup_window_s(cfg, fogg.followup_outcome(cfg, ev_off))[0], 0.0)
            self.assertEqual(fogg.perform(cfg, route, {"op": "status"}, "follow-up status")["answer"],
                             "Follow-up listening is off.")

            # Invalid / negative inputs raise Problem cleanly.
            with self.assertRaises(fogg.Problem):
                fogg.perform(cfg, route, {"op": "set"}, "set follow-up")
            with self.assertRaises(fogg.Problem):
                fogg.perform(cfg, route, {"op": "set", "seconds": "-5"}, "set follow-up to -5")

            # Full handle() turn executes voice command and speaks confirmation.
            with mock.patch.object(fogg, "RUN", tmp.name), \
                 mock.patch.object(fogg, "STATE_DIR", tmp.name), \
                 mock.patch.object(fogg, "decide", return_value=([("followup_window", {"op": "set", "seconds": "15"})], {"model_ms": 5})), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "cue"), \
                 mock.patch.object(fogg, "voice_enabled", return_value=False):
                ev = fogg.handle(cfg, "set follow-up window to 15 seconds", facts={"wake": True}, window={"class": "foot", "title": "~"})
            self.assertEqual(ev["did"][0]["answer"], "Follow-up window set to 15 seconds.")
            self.assertEqual(cfg["wake"]["converse_s"], 15)

    def test_question_followup_context_and_stay_off_clears_it(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(fogg, "RUN", tmp.name):
            q_plain = fogg.question("hello", {"class": "foot", "title": "~"})
            self.assertNotIn("Follow-up window:", q_plain)
            self.assertNotIn("You are staying:", q_plain)

            fogg.write("followup")
            q_fu = fogg.question("and in miles?", {"class": "foot", "title": "~"})
            self.assertIn("Follow-up window:", q_fu)
            self.assertNotIn("You are staying:", q_fu)

            # Explicit stay takes precedence when both exist.
            fogg.write("stay")
            q_stay = fogg.question("and in miles?", {"class": "foot", "title": "~"})
            self.assertIn("You are staying:", q_stay)
            self.assertNotIn("Follow-up window:", q_stay)

            # Turning stay off clears both stay and followup runtime markers.
            route = {"name": "stay", "action": "stay", "args": {"state": {"map": {"on": "on", "off": "off"}}}}
            fogg.perform({}, route, {"state": "off"}, "that's all", dry=False)
            self.assertFalse(os.path.exists(fogg.path("stay")))
            self.assertFalse(os.path.exists(fogg.path("followup")))

    def test_cmd_listen_followup_window_resets_and_expires(self):
        # End-to-end offline simulation of a multi-turn follow-up window:
        # 1) Wake word triggers Turn 1 -> enters follow-up window (1.2s in test).
        # 2) After 0.7s silence, Turn 2 speaks WITHOUT wake word -> accepted & resets window.
        # 3) After 0.7s silence (past original 1.2s, proving reset worked), Turn 3 runs an
        #    action (screenshot) WITHOUT wake word -> accepted & resets window again.
        # 4) Background speech triggers `ignore` -> preserves remaining window without resetting.
        # 5) Silence until expiry -> overlay goes idle, followup cleared, later speech needs wake word.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir = os.path.join(tmp.name, "run")
        state_dir = os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            samples = array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            )
            return samples.tobytes()

        # Frame counts (1 frame = 0.03s; pause_s = 0.3s = 10 frames; converse_s = 1.2s = 40 frames).
        audio_stream = (
            tone_frames(10, 2)     # 0.30s quiet baseline
            + tone_frames(24, 90)  # Turn 1: "Fogg, what time is it?"
            + tone_frames(14, 2)   # 0.42s pause -> triggers Turn 1
            + tone_frames(22, 2)   # 0.66s silence inside 1.2s follow-up window
            + tone_frames(14, 90)  # Turn 2 (NO wake word): "And in Tokyo?"
            + tone_frames(14, 2)   # 0.42s pause -> triggers Turn 2
            + tone_frames(22, 2)   # 0.66s silence inside reset 1.2s window
            + tone_frames(14, 90)  # Turn 3 (NO wake word): "Take a screenshot"
            + tone_frames(14, 2)   # 0.42s pause -> triggers Turn 3
            + tone_frames(12, 2)   # 0.36s silence inside reset window
            + tone_frames(12, 90)  # Turn 4 (background speech -> ignore)
            + tone_frames(14, 2)   # 0.42s pause -> triggers Turn 4
            + tone_frames(45, 2)   # 1.35s silence -> window expires -> idle
            + tone_frames(18, 90)  # Speech after expiry WITHOUT wake word -> ignored
            + tone_frames(25, 2)   # trailing silence -> EOF
        )
        fake_source = mock.MagicMock()
        fake_source.stdout = io.BytesIO(audio_stream)
        fake_source.poll.return_value = None

        transcripts = iter([
            "Fogg, what time is it?",  # heard wake-check for Turn 1
            "Fogg, what time is it?",  # final pause check for Turn 1
            "And in Tokyo?",           # Turn 2 (no wake word)
            "Take a screenshot",       # Turn 3 (no wake word)
            "pass the salt",           # Turn 4 (background speech -> ignore)
            "hello without wake word", # After expiry (check 1)
            "hello without wake word", # After expiry (check 2 if any)
        ])

        def fake_whisper(w, pcm, timeout=30):
            return next(transcripts, "")

        handled = []
        followup_during = []

        def fake_handle(cfg, text, **kwargs):
            handled.append(text)
            followup_during.append(os.path.exists(fogg.path("followup")))
            if text == "what time is it?":
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Noon."}}]}
            if text == "And in Tokyo?":
                return {"heard": text, "spoken": True, "did": [{"route": "vision", "args": {}, "answer": "7 PM."}]}
            if text == "Take a screenshot":
                return {"heard": text, "spoken": False, "did": [{"route": "screenshot", "args": {"what": "smart"}}]}
            if text == "pass the salt":
                return {"heard": text, "spoken": False, "did": [{"route": "ignore", "args": {}}]}
            return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Unexpected."}}]}

        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            base_cfg = tomllib.load(fh)
        cfg = {
            **base_cfg,
            "wake": {
                **base_cfg["wake"],
                "device": fogg.AEC_SOURCE,
                "pause_s": 0.3,
                "unfinished_s": 0.0,
                "converse_s": 1.2,
                "ask_s": 1.2,
                "check_s": 0.45,
            },
            "speech": {**base_cfg.get("speech", {}), "stream": False},
            "subtitles": {"enabled": False, "url": "http://127.0.0.1:8179/inference"},
            "overlay": {**base_cfg["overlay"], "show_heard": True, "done_ms": 500},
        }

        # Synchronize turns cleanly: wait briefly inside fake_source.stdout.read?
        # Even simpler: run take_turn's handle synchronously via a tiny delay? No, make
        # the stream pace gently ONLY while a turn thread is busy, by wrapping BytesIO.
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()

        def wrapped_handle(c, text, **kw):
            turn_busy.set()
            try:
                return fake_handle(c, text, **kw)
            finally:
                turn_busy.clear()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source.stdout = PacedStream()

        with mock.patch.multiple(
            fogg,
            RUN=run_dir,
            STATE_DIR=state_dir,
            SOCK=sock_path,
            VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state"),
        ), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=fake_whisper), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=wrapped_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            rc = fogg.cmd_listen(cfg, [])

        self.assertEqual(rc, 1)
        # Turns 1, 2, 3, and 4 were handled; speech after window expiry was NOT handled!
        self.assertEqual(handled, ["what time is it?", "And in Tokyo?", "Take a screenshot", "pass the salt"])
        # Turn 1 had no followup marker; Turns 2, 3, 4 saw the followup marker!
        self.assertEqual(followup_during, [False, True, True, True])
        # Runtime followup marker was cleaned up on expiry.
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup")))

        followup_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("followup")]
        # Turn 1 (answer), Turn 2 (vision answer), Turn 3 (screenshot action), Turn 4 (ignore resume).
        self.assertGreaterEqual(len(followup_msgs), 4)
        self.assertEqual(followup_msgs[0]["followup_label"], "Listening")
        self.assertEqual(followup_msgs[0]["text"], "Noon.")
        self.assertNotIn("clear", followup_msgs[0])
        self.assertEqual(followup_msgs[1]["text"], "7 PM.")
        self.assertNotIn("clear", followup_msgs[1])
        self.assertEqual(followup_msgs[2]["text"], "Screenshot")
        self.assertEqual(followup_msgs[2]["heard"], "Take a screenshot")
        self.assertNotIn("clear", followup_msgs[2])
        # Turn 4 (ignore) resumed with strictly LESS remaining time AND preserved the bubble!
        self.assertLess(followup_msgs[3]["followup_ms"], followup_msgs[3]["followup_total_ms"])
        self.assertEqual(followup_msgs[3]["text"], "Screenshot")
        self.assertEqual(followup_msgs[3]["heard"], "Take a screenshot")
        self.assertNotIn("clear", followup_msgs[3])
        # Expiry sent idle to the overlay.
        self.assertIn("idle", [m.get("state") for m in overlay_srv.messages])

    def test_cmd_listen_followup_ends_on_stay_off(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir = os.path.join(tmp.name, "run")
        state_dir = os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            samples = array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            )
            return samples.tobytes()

        audio_stream = (
            tone_frames(10, 2)
            + tone_frames(22, 90)  # Turn 1: "Fogg, hello"
            + tone_frames(14, 2)
            + tone_frames(10, 2)
            + tone_frames(14, 90)  # Turn 2 (no wake word): "That's all" -> stay off
            + tone_frames(14, 2)
            + tone_frames(10, 2)
            + tone_frames(18, 90)  # Speech right after stay off (no wake word) -> must be ignored!
            + tone_frames(25, 2)
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None

        transcripts = iter([
            "Fogg, hello",   # wake check for Turn 1
            "Fogg, hello",   # final pause for Turn 1
            "That's all",    # Turn 2 (no wake word) -> stay off
            "still listening?",
            "still listening?",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                if text == "hello":
                    return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Hi."}}]}
                return {"heard": text, "spoken": False, "did": [{"route": "stay", "args": {"state": "off"}}]}
            finally:
                turn_busy.clear()

        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            base_cfg = tomllib.load(fh)
        cfg = {
            **base_cfg,
            "wake": {**base_cfg["wake"], "device": fogg.AEC_SOURCE, "pause_s": 0.3,
                     "unfinished_s": 0.0, "converse_s": 60, "ask_s": 60, "check_s": 0.45},
            "speech": {**base_cfg.get("speech", {}), "stream": False},
            "subtitles": {"enabled": False, "url": "http://127.0.0.1:8179/inference"},
            "overlay": {**base_cfg["overlay"], "show_heard": True},
        }

        with mock.patch.multiple(
            fogg,
            RUN=run_dir,
            STATE_DIR=state_dir,
            SOCK=sock_path,
            VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state"),
        ), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["hello", "That's all"])
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup")))


class TestVoiceSupport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
            LOG=os.path.join(self.state_dir, "log.jsonl"),
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_voice_toggle_and_action(self):
        self.assertFalse(fogg.voice_enabled({"voice": {"enabled": False}}))
        self.assertTrue(fogg.voice_enabled({"voice": {"enabled": True}}))

        fogg.set_voice(True)
        self.assertTrue(fogg.voice_enabled({"voice": {"enabled": False}}))

        # Perform route action flips voice off.
        route = {"name": "voice", "action": "voice", "args": {"state": {"map": {"on": "on", "off": "off"}}}}
        res = fogg.perform({}, route, {"state": "off"}, "be quiet", dry=False)
        self.assertEqual(res["label"], "Voice off")
        self.assertFalse(fogg.voice_enabled({"voice": {"enabled": True}}))

    def test_synthesize_command_and_url(self):
        wav_out = os.path.join(self.tmp.name, "out.wav")
        # Command using {wav} and stdin.
        script = (
            "import sys, wave; txt = sys.stdin.read().strip(); "
            "assert txt == 'Hello voice'; "
            "w = wave.open(sys.argv[1], 'wb'); w.setnchannels(1); w.setsampwidth(2); "
            "w.setframerate(16000); w.writeframes(b'\\x00\\x00' * 800); w.close()"
        )
        cfg = {"voice": {"command": ["python3", "-c", script, "{wav}"]}}
        fogg.synthesize(cfg, "Hello voice", wav_out)
        self.assertGreater(os.path.getsize(wav_out), 44)

        # HTTP URL backend.
        with open(wav_out, "rb") as f:
            wav_bytes = f.read()
        wav_url_out = os.path.join(self.tmp.name, "url.wav")
        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value.read.return_value = wav_bytes
        with mock.patch("urllib.request.urlopen", return_value=fake_resp) as m_open:
            fogg.synthesize({"voice": {"url": "http://127.0.0.1:9999/speak"}}, "Hi", wav_url_out)
        with open(wav_url_out, "rb") as f:
            self.assertEqual(f.read(), wav_bytes)
        self.assertEqual(m_open.call_args[0][0].data, b"Hi")

        # Missing voice config raises Problem.
        with self.assertRaises(fogg.Problem):
            fogg.synthesize({}, "Hi", wav_url_out)

    def test_cmd_voice_cli_and_handle_fallback(self):
        script = (
            "import sys, wave; sys.stdin.read(); "
            "w = wave.open(sys.argv[1], 'wb'); w.setnchannels(1); w.setsampwidth(2); "
            "w.setframerate(16000); w.writeframes(b'\\x00\\x00' * 800); w.close()"
        )
        cfg = {
            "voice": {"enabled": True, "command": ["python3", "-c", script, "{wav}"]},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }
        buf = io.StringIO()
        with mock.patch("sys.stdout", new=buf):
            self.assertEqual(fogg.cmd_voice(cfg, ["on"]), 0)
            self.assertEqual(fogg.cmd_voice(cfg, ["status"]), 0)
            self.assertEqual(fogg.cmd_voice(cfg, ["test", "-n", "Testing"]), 0)
            self.assertEqual(fogg.cmd_voice(cfg, ["off"]), 0)
        self.assertIn("Voice: on", buf.getvalue())

        # When voice is on and TTS fails during handle(), gracefully fall back to done overlay.
        fogg.set_voice(True)
        bad_cfg = {
            "voice": {"enabled": True, "command": ["nonexistent-tts-bin-xyz", "{wav}"]},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }
        with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Forty two."})], {"model_ms": 100})):
            event = fogg.handle(bad_cfg, "meaning?", window={"class": "foot", "title": "~"})
        self.assertIn("voice_error", event)
        self.assertEqual(self.server.messages[-1]["state"], "done")
        self.assertEqual(self.server.messages[-1]["text"], "Forty two.")

    def test_answer_stream_incremental_sentences_escapes_and_non_answers(self):
        # Feed 1 character at a time with escapes, unicode, and short opener.
        payload = (
            '```json\n{"route": "answer", "args": {"text": '
            '"Sure. It is 3.5 km \\u2014 \\"close\\". Shall I open a map? Yes!"}}\n```'
        )
        stream = fogg.AnswerStream()
        emitted = []
        for ch in payload:
            emitted.extend(stream.feed(ch))
        self.assertTrue(stream.done)
        self.assertFalse(stream.aborted)
        self.assertEqual("".join(emitted), 'Sure. It is 3.5 km \u2014 "close". Shall I open a map? Yes!')
        self.assertEqual(
            [p.strip() for p in emitted],
            ['Sure. It is 3.5 km \u2014 "close".', "Shall I open a map?", "Yes!"],
        )

        # Surrogate pairs split across deltas decode properly.
        s2 = fogg.AnswerStream()
        out2 = []
        for part in ('{"route":"answer","args":{"text":"Hi \\ud8', '3d\\ude00 there."}}'):
            out2.extend(s2.feed(part))
        self.assertEqual("".join(out2), "Hi \U0001f600 there.")

        # Non-answer routes and multi-step replies abort cleanly without emitting.
        for non_answer in (
            '{"route": "volume", "args": {"change": "down"}}',
            '{"steps": [{"route": "answer", "args": {"text": "Hi."}}]}',
            '[{"route": "answer", "args": {"text": "Hi."}}]',
        ):
            s = fogg.AnswerStream()
            got = []
            for ch in non_answer:
                got.extend(s.feed(ch))
            self.assertTrue(s.aborted, non_answer)
            self.assertEqual(got, [])

    def test_voice_stream_chunked_pcm_single_player_and_barge_in(self):
        import http.server

        received = []
        rate = 24000
        # 0.15s tone chunk (7200 bytes at 24kHz s16 mono)
        tone = array.array("h", (int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(rate * 0.15)))).tobytes()

        class FakeTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                text = self.rfile.read(length).decode("utf-8")
                received.append((time.monotonic(), text, self.headers.get("X-Voice-Speaker")))
                if text == "FAIL":
                    self.send_response(500)
                    self.send_header("Content-Length", "4")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b"boom")
                    return
                self.send_response(200)
                self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                self.send_header("X-Sample-Rate", str(rate))
                self.send_header("X-Channels", "1")
                self.send_header("X-Sample-Width", "2")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                for _ in range(2):
                    try:
                        self.wfile.write(f"{len(tone):x}\r\n".encode() + tone + b"\r\n")
                        self.wfile.flush()
                    except OSError:
                        return
                    time.sleep(0.03)
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cfg = {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream", "speaker": "af_bella"}}
            players = []

            def fake_popen(argv, **kw):
                proc = mock.MagicMock()
                proc.poll.return_value = None
                proc.stdin = io.BytesIO()
                players.append(argv)
                return proc

            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                facts = fogg.speak_answer(cfg, "First sentence here. Second sentence here.")
            self.assertTrue(facts["spoken"])
            self.assertIn("voice_ms", facts)
            self.assertNotIn("barged_in", facts)
            # Both sentences streamed into ONE persistent pw-play --raw --latency 30ms process.
            self.assertEqual(len(players), 1)
            self.assertIn("--raw", players[0])
            self.assertIn("30ms", players[0])
            self.assertEqual([r[1] for r in received], ["First sentence here.", "Second sentence here."])
            self.assertEqual(received[0][2], "af_bella")

            # Barge-in via hush=stop aborts playback early and records partial `said`.
            def trigger_stop():
                time.sleep(0.12)
                fogg.write("hush", "stop")

            threading.Thread(target=trigger_stop, daemon=True).start()
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                facts2 = fogg.speak_answer(cfg, "One two three four five. Six seven eight nine ten.")
            self.assertTrue(facts2.get("barged_in"))
            self.assertTrue(len(facts2.get("said", "")) < len("One two three four five. Six seven eight nine ten."))

            # Server error on sentence 1 raises Problem.
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                with self.assertRaises(fogg.Problem):
                    fogg.speak_answer(cfg, "FAIL")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_handle_streams_claude_deltas_directly_to_voice(self):
        import http.server
        import sys

        tts_times = []
        rate = 24000
        tone = b"\x00\x00" * int(rate * 0.08)

        class FastTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                text = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
                tts_times.append((time.monotonic(), text))
                self.send_response(200)
                self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(f"{len(tone):x}\r\n".encode() + tone + b"\r\n0\r\n\r\n")
                self.wfile.flush()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FastTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        # Fake Claude CLI emitting sentence 1 immediately, sleeping 0.35s, then sentence 2 + result.
        fake_claude = (
            "import json, sys, time; sys.stdin.readline(); "
            "emit = lambda d: (print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':d}}}), flush=True)); "
            "emit('{\"route\": \"answer\", \"args\": {\"text\": \"First sentence arrives early. '); "
            "time.sleep(0.35); "
            "emit('Second sentence comes later.\"}}'); "
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'{\"route\": \"answer\", \"args\": {\"text\": \"First sentence arrives early. Second sentence comes later.\"}}'}), flush=True)"
        )
        cfg = {
            "model": {"provider": "claude", "timeout_s": 10, "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream"},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }
        try:
            import subprocess
            real_popen = subprocess.Popen

            def fake_popen(argv, **kw):
                if argv and os.path.basename(str(argv[0])) in ("pw-play", "paplay"):
                    proc = mock.MagicMock()
                    proc.poll.return_value = None
                    proc.stdin = io.BytesIO()
                    return proc
                return real_popen(argv, **kw)

            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                t0 = time.monotonic()
                event = fogg.handle(cfg, "tell me two things", window={"class": "foot", "title": "~"})
            self.assertTrue(event["spoken"])
            self.assertEqual([t[1] for t in tts_times], ["First sentence arrives early.", "Second sentence comes later."])
            # Sentence 1 hit TTS well before sentence 2 finished generating (~0.35s apart).
            self.assertGreater(tts_times[1][0] - tts_times[0][0], 0.2)
            self.assertLess(tts_times[0][0] - t0, 0.3)

            # If taken_back(final=True) is True when sentence 1 arrives, raise TalkedOn and never call TTS.
            tts_times.clear()
            with self.assertRaises(fogg.TalkedOn):
                fogg.handle(cfg, "wait", window={"class": "foot", "title": "~"},
                            taken_back=lambda final=False: final)
            self.assertEqual(tts_times, [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_voice_speed_trim_settings_headers_and_gapless_pipelining(self):
        import http.server
        import tomllib

        with open(os.path.join(HERE, "config.toml"), "rb") as f:
            repo_cfg = tomllib.load(f)
        vs = fogg.voice_settings(repo_cfg)
        self.assertEqual(vs["backend"], "kokoro")
        self.assertAlmostEqual(vs["speed"], 1.1, places=2)
        self.assertTrue(vs["trim_silence"])
        self.assertAlmostEqual(vs["max_pause_ms"], 70.0, places=1)
        ss = fogg.subtitles_settings(repo_cfg)
        self.assertLessEqual(ss["interval_ms"], 75)
        self.assertLessEqual(ss["min_audio_ms"], 160)

        hdrs = fogg.voice_headers(repo_cfg, preempt=True)
        self.assertEqual(hdrs, {
            "Content-Type": "text/plain; charset=utf-8",
            "X-Voice-Speaker": "af_bella",
            "X-Voice-Speed": "1.1",
            "X-Voice-Trim-Silence": "1",
            "X-Voice-Max-Pause-Ms": "70",
            "X-Voice-Preempt": "1",
        })

        # Gapless pipelining: sentence 2 bytes are written to pw-play before sentence 1
        # finishes playing out, and total bytes written equal sentence 1 + sentence 2.
        rate = 24000
        s1_pcm = array.array("h", [5000] * int(rate * 0.25)).tobytes()
        s2_pcm = array.array("h", [9000] * int(rate * 0.20)).tobytes()
        payloads = iter([s1_pcm, s2_pcm])

        class GaplessTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                pcm = next(payloads)
                self.send_response(200)
                self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                self.send_header("X-Sample-Rate", str(rate))
                self.send_header("X-Channels", "1")
                self.send_header("X-Sample-Width", "2")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(f"{len(pcm):x}\r\n".encode() + pcm + b"\r\n0\r\n\r\n")
                self.wfile.flush()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GaplessTTS)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        written_log = []
        buf = bytearray()

        class RecordingStdin:
            def write(self, b):
                buf.extend(b)
                written_log.append((time.monotonic(), len(buf)))
                return len(b)

            def flush(self):
                pass

            def close(self):
                pass

        try:
            cfg = {"voice": {"enabled": True, "url": f"http://127.0.0.1:{port}/stream", "speed": 1.2}}

            def fake_popen(argv, **kw):
                proc = mock.MagicMock()
                proc.poll.return_value = None
                proc.stdin = RecordingStdin()
                return proc

            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                facts = fogg.speak_answer(cfg, "First sentence here. Second sentence here.")
            self.assertTrue(facts["spoken"])
            self.assertEqual(bytes(buf), s1_pcm + s2_pcm)
            t_first_write = written_log[0][0]
            t_crossed_s2 = next(t for t, total in written_log if total > len(s1_pcm))
            # Sentence 2 started writing well before sentence 1's 0.25s audio ran out (~0.13s).
            self.assertLess(t_crossed_s2 - t_first_write, 0.22)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_voice_server_silence_trimmer(self):
        import subprocess
        import sys
        py = os.path.expanduser("~/.local/share/fogg/voice-venv/bin/python")
        if not os.path.exists(py):
            py = sys.executable
        check = subprocess.run([py, "-c", "import numpy"], capture_output=True)
        if check.returncode != 0:
            self.skipTest("numpy not available")
        script = f"""
import importlib.util, numpy as np
spec = importlib.util.spec_from_file_location("voice_server", {os.path.join(HERE, "voice", "server.py")!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

sr = 24000
t = np.arange(int(sr * 0.4), dtype=np.float32) / sr
tone = (0.4 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
lead = np.zeros(int(sr * 0.15), dtype=np.float32)
mid_pause = np.zeros(int(sr * 0.40), dtype=np.float32)
short_gap = np.zeros(int(sr * 0.03), dtype=np.float32)
trail = np.zeros(int(sr * 0.18), dtype=np.float32)
wave_in = np.concatenate([lead, tone, mid_pause, tone, short_gap, tone, trail])

trimmer = mod.StreamingSilenceTrimmer(sample_rate=sr, max_pause_ms=45.0)
parts = []
for i in range(0, len(wave_in), int(sr * 0.12)):
    out = trimmer.process(wave_in[i:i + int(sr * 0.12)])
    if out.size:
        parts.append(out)
tail = trimmer.finish()
if tail.size:
    parts.append(tail)
trimmed = np.concatenate(parts)
# Original ~1.96s; trimmed should remove ~140ms lead + ~350ms mid_pause + ~170ms trail (~0.66s saved)
assert len(trimmed) < len(wave_in) - int(sr * 0.55), f"not trimmed enough: {{len(trimmed)/sr:.3f}}s"
assert len(trimmed) > len(tone) * 3, f"speech clipped: {{len(trimmed)/sr:.3f}}s"
"""
        r = subprocess.run([py, "-c", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_kokoro_defaults_headers_argv_and_settings_ui(self):
        import tomllib
        from ui import settings as ui_settings

        with open(os.path.join(HERE, "config.toml"), "rb") as f:
            repo_cfg = tomllib.load(f)
        vs = fogg.voice_settings(repo_cfg)
        self.assertEqual(set(vs.keys()), {
            "url", "command", "host", "port", "backend", "model", "speaker",
            "speed", "volume", "trim_silence", "max_pause_ms", "device",
            "timeout_s", "python",
        })
        self.assertEqual(vs["backend"], "kokoro")
        self.assertEqual(vs["model"], "hexgrad/Kokoro-82M")
        self.assertEqual(vs["speaker"], "af_bella")

        hdrs = fogg.voice_headers(repo_cfg)
        self.assertEqual(hdrs["X-Voice-Speaker"], "af_bella")
        self.assertEqual(set(hdrs.keys()), {
            "Content-Type", "X-Voice-Speaker",
            "X-Voice-Speed", "X-Voice-Trim-Silence", "X-Voice-Max-Pause-Ms",
        })

        with mock.patch("os.path.exists", return_value=True):
            argv, _ = fogg._voice_server_argv(repo_cfg)
        self.assertEqual(argv[2:], [
            "--host", "127.0.0.1", "--port", "8177",
            "--model", "hexgrad/Kokoro-82M", "--speaker", "af_bella",
            "--speed", "1.1", "--max-pause-ms", "70", "--trim-silence", "--device", "cuda",
        ])

        # Settings UI exposes English Kokoro voices in (label, voice_id) pairs.
        self.assertTrue(ui_settings.VOICE_SPEAKERS)
        for label, vid in ui_settings.VOICE_SPEAKERS:
            self.assertIn("Kokoro", label)
            self.assertRegex(vid, r"^[ab][fm]_[a-z0-9_]+$")

    def test_ui_disable_scroll_wheel_strips_scroll_controllers(self):
        from ui import disable_scroll_wheel

        class FakeScrollCtrl:
            pass

        class FakeKeyCtrl:
            pass

        class FakeListModel:
            def __init__(self, items):
                self._items = list(items)

            def get_n_items(self):
                return len(self._items)

            def get_item(self, i):
                return self._items[i]

        class FakeWidget:
            def __init__(self, ctrls, children=()):
                self.ctrls = list(ctrls)
                self._children = list(children)
                for idx, ch in enumerate(self._children):
                    ch._next = self._children[idx + 1] if idx + 1 < len(self._children) else None
                self._next = None

            def observe_controllers(self):
                return FakeListModel(self.ctrls)

            def remove_controller(self, c):
                self.ctrls.remove(c)

            def get_first_child(self):
                return self._children[0] if self._children else None

            def get_next_sibling(self):
                return self._next

        class FakeGtk:
            EventControllerScroll = FakeScrollCtrl

        spin_btn = FakeWidget([FakeKeyCtrl(), FakeScrollCtrl()])
        other_child = FakeWidget([FakeKeyCtrl()])
        root = FakeWidget([FakeScrollCtrl(), FakeKeyCtrl()], children=[spin_btn, other_child])
        disable_scroll_wheel(root, FakeGtk)
        self.assertEqual([type(c) for c in root.ctrls], [FakeKeyCtrl])
        self.assertEqual([type(c) for c in spin_btn.ctrls], [FakeKeyCtrl])
        self.assertEqual([type(c) for c in other_child.ctrls], [FakeKeyCtrl])

        # Verify every Scale and SpinRow helper in Settings uses disable_scroll_wheel,
        # and minimal Setup has no unguarded SpinRow/Scale widgets.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertGreaterEqual(settings_src.count("disable_scroll_wheel("), 4)
        with open(os.path.join(HERE, "ui", "onboarding.py"), encoding="utf-8") as fh:
            onb_src = fh.read()
        self.assertNotIn("SpinRow(", onb_src)
        self.assertNotIn("Gtk.Scale(", onb_src)

    def test_reset_config_and_settings_reset_button(self):
        import tomllib
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_dir = os.path.join(tmp.name, "cfg")
        state_dir = os.path.join(tmp.name, "state")
        os.makedirs(cfg_dir)
        os.makedirs(state_dir)
        cfg_path = os.path.join(cfg_dir, "config.toml")
        learned_path = os.path.join(cfg_dir, "learned.md")
        keys_dir = os.path.join(cfg_dir, "keys")
        os.makedirs(keys_dir)
        key_file = os.path.join(keys_dir, "gemini.key")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write("[wake]\nenabled = true\nconverse_s = 42\n[voice]\nenabled = false\n[self_improve]\nenabled = true\n")
        with open(learned_path, "w", encoding="utf-8") as fh:
            fh.write("- Keep replies short.\n")
        with open(key_file, "w", encoding="utf-8") as fh:
            fh.write("secret-key\n")

        with mock.patch.multiple(fogg, CONFIG_DIR=cfg_dir, STATE_DIR=state_dir), \
             mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            # Refuses to overwrite the shipped repository config.toml.
            with self.assertRaises(fogg.Problem):
                fogg.reset_config(path=os.path.join(HERE, "config.toml"))

            # Reset restores shipped defaults, creates .bak backup, syncs flags, and preserves user extras.
            info = fogg.reset_config()
            self.assertEqual(info["path"], cfg_path)
            self.assertEqual(info["backup"], cfg_path + ".bak")
            self.assertTrue(os.path.isfile(cfg_path + ".bak"))
            with open(cfg_path + ".bak", encoding="utf-8") as fh:
                self.assertIn("converse_s = 42", fh.read())
            with open(cfg_path, "rb") as fh:
                restored = tomllib.load(fh)
            with open(os.path.join(HERE, "config.toml"), "rb") as fh:
                shipped = tomllib.load(fh)
            self.assertEqual(restored["wake"]["converse_s"], shipped["wake"]["converse_s"])
            self.assertFalse(fogg.wake_enabled(restored))
            self.assertTrue(fogg.voice_enabled(restored))
            self.assertFalse(fogg.self_improve_enabled(restored))
            self.assertTrue(os.path.isfile(learned_path))
            self.assertTrue(os.path.isfile(key_file))

            # CLI `fogg config reset` works cleanly and turns off the wake listener.
            out = io.StringIO()
            with mock.patch("sys.stdout", out), \
                 mock.patch.object(fogg, "_systemctl") as m_sys:
                rc = fogg.cmd_config(restored, ["reset"])
            self.assertEqual(rc, 0)
            self.assertIn("Reset", out.getvalue())
            m_sys.assert_called_once_with("disable", "--now", fogg.WAKE_UNIT)

        # Settings UI wires the Reset to Defaults button, confirmation dialog, and live reload.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertIn("Reset to Defaults…", settings_src)
        self.assertIn("Adw.AlertDialog(", settings_src)
        self.assertIn("self.fogg.reset_config()", settings_src)
        self.assertIn("_perform_reset_defaults", settings_src)

    def test_kokoro_engine_native_speed_and_error_handling(self):
        import subprocess
        import sys
        py = os.path.expanduser("~/.local/share/fogg/voice-venv/bin/python")
        if not os.path.exists(py):
            py = sys.executable
        check = subprocess.run([py, "-c", "import numpy"], capture_output=True)
        if check.returncode != 0:
            self.skipTest("numpy not available")
        script = f"""
import importlib.util, json, threading, urllib.error, urllib.request, numpy as np
spec = importlib.util.spec_from_file_location("voice_server", {os.path.join(HERE, "voice", "server.py")!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# Voice & language helpers safely resolve unknown speaker names to Kokoro default.
assert mod.DEFAULT_SPEAKER == "af_bella"
assert mod.is_kokoro_voice("af_heart")
assert mod.is_kokoro_voice("af_heart,af_bella")
assert not mod.is_kokoro_voice("UnknownSpeaker")
assert mod.resolve_kokoro_voice("UnknownSpeaker") == "af_bella"
assert mod.resolve_kokoro_voice("UnknownSpeaker", "af_heart") == "af_heart"
assert mod.resolve_kokoro_voice("am_michael", "af_heart") == "am_michael"
assert mod.kokoro_lang_code("bf_emma", "English") == "b"
assert mod.kokoro_lang_code("af_heart", "English") == "a"
assert mod.kokoro_lang_code("UnknownSpeaker", "British") == "b"
assert mod.kokoro_lang_code("UnknownSpeaker", "English") == "a"

# 1. KokoroVoiceEngine passes speed natively into KPipeline.
calls = []
sr = 24000
t = np.arange(int(sr * 0.25), dtype=np.float32) / sr
tone = (0.3 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)

class FakePipe:
    def __init__(self, mode="ok"):
        self.mode = mode
    def __call__(self, text, voice=None, speed=1.0):
        calls.append((text, voice, speed))
        if self.mode == "error":
            raise RuntimeError("kokoro synthesis boom")
        if self.mode == "empty":
            return
        yield (text, "ph", tone)

eng = mod.KokoroVoiceEngine(speaker="af_heart", speed=1.4, trim_silence=False, warmup=False)
eng._pipelines["a"] = FakePipe("ok")
eng.status = "ready"
eng.ready.set()

chunks = list(eng.stream_pcm("Fast natural speech.", speaker="UnknownSpeaker", speed=1.6))
assert chunks, "expected PCM chunks from KokoroVoiceEngine"
assert calls == [("Fast natural speech.", "af_heart", 1.6)], f"unexpected pipeline call: {{calls}}"
h = eng.health()
assert h["backend"] == "kokoro"
assert h["native_speed"] is True
assert set(h.keys()) == {{
    "ready", "status", "error", "backend", "native_speed", "model",
    "model_type", "speaker", "language", "sample_rate", "speed",
    "trim_silence", "max_pause_ms",
}}
total_bytes = sum(len(p) for p, _ in chunks)
assert total_bytes == len(tone) * 2

# 2. HTTP error codes when Kokoro is not ready (503) or fails / yields empty audio (500).
srv = mod.ReusableThreadingHTTPServer(("127.0.0.1", 0), mod.make_handler(eng))
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
try:
    eng.ready.clear()
    eng.status, eng.error = "error", "model load failed"
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{{port}}/health", timeout=2)
        raise AssertionError("expected 503 on /health")
    except urllib.error.HTTPError as e:
        assert e.code == 503
        body = json.loads(e.read().decode())
        assert body["status"] == "error" and "load failed" in body["error"]

    req = urllib.request.Request(f"http://127.0.0.1:{{port}}/stream", data=b"Hello")
    try:
        urllib.request.urlopen(req, timeout=2)
        raise AssertionError("expected 503 on /stream when not ready")
    except urllib.error.HTTPError as e:
        assert e.code == 503

    eng.ready.set()
    eng.status, eng.error = "ready", ""
    eng._pipelines["a"] = FakePipe("empty")
    for ep in ("/stream", "/speak"):
        req = urllib.request.Request(f"http://127.0.0.1:{{port}}{{ep}}", data=b"Hello")
        try:
            urllib.request.urlopen(req, timeout=2)
            raise AssertionError(f"expected 500 on empty {{ep}}")
        except urllib.error.HTTPError as e:
            assert e.code == 500

    eng._pipelines["a"] = FakePipe("error")
    req = urllib.request.Request(f"http://127.0.0.1:{{port}}/stream", data=b"Hello")
    try:
        urllib.request.urlopen(req, timeout=2)
        raise AssertionError("expected 500 on synthesis error")
    except urllib.error.HTTPError as e:
        assert e.code == 500
finally:
    srv.shutdown()
    srv.server_close()

# 3. CLI parser accepts Kokoro args only and builds KokoroVoiceEngine directly.
args = mod.parse_args(["--host", "127.0.0.1", "--port", "8177", "--speaker", "am_michael", "--speed", "1.1", "--no-warmup"])
built = mod.build_engine(args)
assert isinstance(built, mod.KokoroVoiceEngine)
assert built.speaker == "am_michael"
"""
        r = subprocess.run([py, "-c", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_kokoro_stream_failure_degrades_gracefully_to_text_subtitles(self):
        import http.server
        import io
        import json

        # Case 1: Kokoro server returns 503 (e.g. failed to load) -> handle() degrades to text-only subtitles.
        class FailingTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a):
                pass
            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.dumps({"error": "kokoro unavailable"}).encode()
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

        srv1 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FailingTTS)
        port1 = srv1.server_address[1]
        threading.Thread(target=srv1.serve_forever, daemon=True).start()
        try:
            fogg.set_voice(True)
            cfg = {
                "voice": {"enabled": True, "url": f"http://127.0.0.1:{port1}/stream"},
                "speech": {"stream_replies": True},
                "route": [{"name": "answer", "action": "answer", "args": {"text": "r"}}],
            }
            full_text = "First sentence here. Second sentence shown as text."

            def fake_decide(_cfg, _routes, _heard, _win, _brain, _hist, stop=None, on_delta=None):
                if on_delta:
                    on_delta('{"calls":[{"route":"answer","args":{"text":"First sentence here. ')
                    time.sleep(0.08)
                    on_delta('Second sentence shown as text."}}]}')
                return [("answer", {"text": full_text})], {"model_ms": 5}

            with mock.patch.object(fogg, "decide", side_effect=fake_decide):
                event = fogg.handle(cfg, "test kokoro down")
            self.assertIn("voice_error", event)
            done_msgs = [m for m in self.server.messages if m.get("state") == "done"]
            self.assertTrue(done_msgs, f"expected text-only done subtitle on Kokoro 503, got {self.server.messages}")
            self.assertEqual(done_msgs[-1]["text"], full_text)
        finally:
            srv1.shutdown()
            srv1.server_close()

        # Case 2: Kokoro succeeds on sentence 1, fails with 500 on sentence 2 -> full answer still shown as text.
        rate = 24000
        s1_pcm = array.array("h", [5000] * int(rate * 0.15)).tobytes()
        req_count = [0]

        class HalfFailingTTS(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a):
                pass
            def do_POST(self):
                _ = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                req_count[0] += 1
                if req_count[0] == 1:
                    self.send_response(200)
                    self.send_header("Content-Type", f"audio/pcm; rate={rate}; channels=1; format=s16le")
                    self.send_header("X-Sample-Rate", str(rate))
                    self.send_header("X-Channels", "1")
                    self.send_header("X-Sample-Width", "2")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(f"{len(s1_pcm):x}\r\n".encode() + s1_pcm + b"\r\n0\r\n\r\n")
                    self.wfile.flush()
                else:
                    body = json.dumps({"error": "kokoro mid-stream error"}).encode()
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)

        self.server.messages.clear()
        srv2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HalfFailingTTS)
        port2 = srv2.server_address[1]
        threading.Thread(target=srv2.serve_forever, daemon=True).start()
        try:
            cfg2 = {
                "voice": {"enabled": True, "url": f"http://127.0.0.1:{port2}/stream"},
                "speech": {"stream_replies": True},
                "route": [{"name": "answer", "action": "answer", "args": {"text": "r"}}],
            }
            full_text2 = "First part spoke fine. Second part failed. Third part still readable."

            def fake_decide2(_cfg, _routes, _heard, _win, _brain, _hist, stop=None, on_delta=None):
                if on_delta:
                    on_delta('{"calls":[{"route":"answer","args":{"text":"First part spoke fine. Second part failed. ')
                    time.sleep(0.15)
                    on_delta('Third part still readable."}}]}')
                return [("answer", {"text": full_text2})], {"model_ms": 5}

            def fake_popen(_argv, **kw):
                proc = mock.MagicMock()
                proc.poll.return_value = None
                proc.stdin = io.BytesIO()
                return proc

            with mock.patch.object(fogg, "decide", side_effect=fake_decide2), \
                 mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                event2 = fogg.handle(cfg2, "test kokoro mid-stream fail")
            self.assertIn("voice_error", event2)
            done_msgs2 = [m for m in self.server.messages if m.get("state") == "done"]
            self.assertTrue(done_msgs2, f"expected full text done subtitle on mid-stream Kokoro failure")
            self.assertEqual(done_msgs2[-1]["text"], full_text2)
        finally:
            srv2.shutdown()
            srv2.server_close()


class TestAudioPause(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
            LOG=os.path.join(self.state_dir, "log.jsonl"),
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_parse_sink_inputs_and_active_stream_filtering(self):
        sample = """Sink Input #10
\tCorked: no
\tMute: no
\tVolume: front-left: 65536 / 100% / 0.00 dB,   front-right: 49152 / 75% / -7.50 dB
\t        balance -0.25
\tProperties:
\t\tapplication.name = "Chromium"
\t\tapplication.process.binary = "chromium"
\t\tapplication.process.id = "127827"
\t\tmedia.class = "Stream/Output/Audio"
\t\tmodule-stream-restore.id = "sink-input-by-application-name:Chromium"
Sink Input #11
\tCorked: no
\tMute: no
\tVolume: front-left: 65536 / 100% / 0.00 dB
\t\tapplication.id = "fogg"
\t\tapplication.name = "fogg"
\t\tmedia.class = "Stream/Output/Audio"
Sink Input #12
\tCorked: no
\tMute: yes
\tVolume: front-left: 65536 / 100% / 0.00 dB
\t\tapplication.name = "Spotify"
Sink Input #13
\tCorked: yes
\tMute: no
\tVolume: front-left: 65536 / 100% / 0.00 dB
\t\tapplication.name = "mpv"
Sink Input #14
\tCorked: no
\tMute: no
\tVolume: front-left: 65536 / 100% / 0.00 dB
\t\tapplication.name = "Discord"
\t\tapplication.process.binary = "discord"
\t\tmedia.class = "Stream/Output/Audio"
"""
        mutating_calls = []

        def fake_run(argv, **kw):
            if argv[:3] == ["pactl", "list", "sink-inputs"]:
                return mock.MagicMock(returncode=0, stdout=sample)
            if argv[:2] in (["pactl", "set-sink-input-volume"], ["pactl", "set-sink-input-mute"]):
                mutating_calls.append(argv)
            return mock.MagicMock(returncode=0, stdout="")

        with mock.patch("shutil.which", return_value="/usr/bin/pactl"), \
             mock.patch("subprocess.run", side_effect=fake_run):
            items = fogg._active_sink_input_items(ignore=["discord"])
        self.assertEqual([it["id"] for it in items], [10])
        self.assertEqual(items[0]["volumes"], [65536, 49152])
        self.assertEqual(mutating_calls, [])

    def test_audio_hold_never_changes_app_volumes_and_pauses_mpris_only(self):
        vol_or_mute_calls = []

        def fake_run(argv, **kw):
            if argv[:2] in (["pactl", "set-sink-input-volume"], ["pactl", "set-sink-input-mute"]):
                vol_or_mute_calls.append(argv)
            return mock.MagicMock(returncode=0, stdout="")

        # When pause_other=False, audio_hold does nothing and leaves all apps untouched.
        cfg_off = {"audio": {"pause_other": False, "resume": True}}
        with mock.patch("shutil.which", return_value="/usr/bin/pactl"), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "_mpris_pause_playing") as m_pause:
            self.assertFalse(fogg.audio_hold(cfg_off, "fogg-turn", pid=os.getpid()))
            m_pause.assert_not_called()
        self.assertEqual(vol_or_mute_calls, [])

        # When pause_other=True, audio_hold only pauses/resumes MPRIS players and never alters volumes.
        cfg_on = {"audio": {"pause_other": True, "resume": True}}
        with mock.patch("shutil.which", return_value="/usr/bin/pactl"), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.spotify"]) as m_pause, \
             mock.patch.object(fogg, "_mpris_resume") as m_resume:
            self.assertTrue(fogg.audio_hold(cfg_on, "fogg-turn", pid=os.getpid()))
            m_pause.assert_called_once()
            self.assertTrue(fogg.audio_release(cfg_on, "fogg-turn"))
            m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.spotify"])
        self.assertEqual(vol_or_mute_calls, [])
        self.assertFalse(os.path.exists(fogg._audio_state_path()))

    def test_audio_pause_crash_error_and_timeout_recovery(self):
        cfg = {"audio": {"pause_other": True, "resume": True}}

        # 1. Crash recovery: dead PID in persisted state resumes paused MPRIS player.
        fogg._audio_save({
            "holders": {"fogg-turn": {"pid": 999999, "at": time.time()}},
            "mpris": ["org.mpris.MediaPlayer2.spotify"],
            "paused_at": time.time(),
            "audible": True,
        })
        with mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "_pid_alive", return_value=False):
            self.assertTrue(fogg.audio_recover(cfg))
        m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.spotify"])
        self.assertFalse(fogg.audio_has_saved_state())

        # 2. Error inside audio_paused context manager still resumes paused MPRIS player.
        with mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.mpv"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume:
            with self.assertRaises(RuntimeError):
                with fogg.audio_paused(cfg, "fogg-say"):
                    raise RuntimeError("boom")
        m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.mpv"])

        # 3. Timed-out fogg-key (voxtype idle > 10s) is pruned and resumed by audio_recover().
        fogg._audio_save({
            "holders": {"fogg-key": {"pid": 0, "at": time.time() - 30.0}},
            "mpris": ["org.mpris.MediaPlayer2.chromium"],
            "paused_at": time.time() - 30.0,
            "audible": True,
        })
        with mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"):
            self.assertTrue(fogg.audio_recover(cfg))
        m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.chromium"])

        # 4. Legacy audio_duck.json is cleaned up without touching stream volumes.
        legacy_duck = os.path.join(self.state_dir, "audio_duck.json")
        with open(legacy_duck, "w", encoding="utf-8") as fh:
            json.dump({"holders": {}, "mpris": [], "ducked": {"6090": {"id": 6090}}}, fh)
        with mock.patch("subprocess.run") as m_sub:
            self.assertFalse(fogg.audio_recover(cfg))
        m_sub.assert_not_called()
        self.assertFalse(os.path.exists(legacy_duck))

    def test_reference_counted_holders_overlap_and_resume(self):
        m_pause = mock.MagicMock(return_value=["org.mpris.MediaPlayer2.chromium.instance1"])
        m_resume = mock.MagicMock()
        cfg = {"audio": {"pause_other": True, "resume": True}}

        with mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "_mpris_pause_playing", m_pause), \
             mock.patch.object(fogg, "_mpris_resume", m_resume), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            # 1. Layer + Talk goes down -> pauses Chromium.
            fogg.audio_hold(cfg, "fogg-key")
            self.assertEqual(m_pause.call_count, 1)

            # 2. voxtype pre_recording fires immediately -> reuses hold without re-scanning.
            fogg.audio_hold(cfg, "dictation")
            self.assertEqual(m_pause.call_count, 1)
            self.assertEqual(m_spawn.call_count, 1)  # spawned _watch_dictation

            # 3. finish() takes over with fogg-turn; fogg-key & dictation release -> STILL held!
            fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid())
            self.assertFalse(fogg.audio_release(cfg, "fogg-key"))
            self.assertFalse(fogg.audio_release(cfg, "dictation"))
            m_resume.assert_not_called()

            # 4. Fogg finishes speaking and releases fogg-turn -> resumes!
            self.assertTrue(fogg.audio_release(cfg, "fogg-turn"))
            m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.chromium.instance1"])

    def test_resume_false_leaves_mpris_paused(self):
        cfg = {"audio": {"pause_other": True, "resume": False}}
        with mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.spotify"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume:
            fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid())
            fogg.audio_release(cfg, "fogg-turn")
        m_resume.assert_not_called()

    def test_media_play_pause_route_respects_already_paused_media(self):
        cfg = {
            "audio": {"pause_other": True, "resume": True},
            "route": [{
                "name": "media",
                "run": ["omarchy-shell", "media", "{action}"],
                "label": "Media · {action}",
                "args": {"action": {"map": {"play_pause": "playPause", "next": "next"}}},
            }],
        }
        with mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.chromium"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "run_command") as m_run, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            # Media was playing before user said "pause" -> drop MPRIS resume & skip toggle.
            with fogg.audio_paused(cfg, "fogg-say"):
                fogg.handle(cfg, "pause the music", window={"class": "", "title": ""})
            m_run.assert_not_called()
            m_resume.assert_not_called()

        # Media was NOT playing before user said "play" -> run toggle normally and verify playback!
        with mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=[]), \
             mock.patch.object(fogg, "_mpris_resume"), \
             mock.patch.object(fogg, "run_command") as m_run, \
             mock.patch.object(fogg, "verify_media_playback", return_value={"ok": True, "fixes": [], "issue": "", "player": "Chromium", "status": "Playing"}) as m_verify, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            with fogg.audio_paused(cfg, "fogg-say"):
                fogg.handle(cfg, "play music", window={"class": "", "title": ""})
            m_run.assert_called_once_with(["omarchy-shell", "media", "playPause"])
            m_verify.assert_called_once()

    def test_stale_pid_holder_is_pruned_on_status_and_release(self):
        cfg = {"audio": {"pause_other": True, "resume": True}}
        with mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.mpv"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "_pid_alive", return_value=False):
            fogg.audio_hold(cfg, "fogg-turn", pid=999999)
            self.assertTrue(fogg.audio_release(cfg, "other-holder"))
        m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.mpv"])

    def test_media_player_selection_skips_t3code_and_parses_metadata(self):
        meta_chromium = (
            'a{sv} 6 "mpris:artUrl" s "file:///tmp/x" "mpris:length" x 408001000 '
            '"mpris:trackid" o "/org/chromium/Track1" "xesam:album" s "" '
            '"xesam:artist" as 1 "FC Kahuna - Topic" "xesam:title" s "Hayling"'
        )
        meta_t3 = 'a{sv} 1 "mpris:length" x 0'
        parsed_c = fogg._parse_busctl_metadata(meta_chromium)
        parsed_t = fogg._parse_busctl_metadata(meta_t3)
        self.assertEqual(parsed_c["title"], "Hayling")
        self.assertTrue(parsed_c["has_track"])
        self.assertEqual(parsed_t["title"], "")
        self.assertFalse(parsed_t["has_track"])

        t3_player = {
            "bus": "org.mpris.MediaPlayer2.chromium.instance1076101",
            "name": "chromium.instance1076101",
            "pid": 1076101,
            "comm": "t3code",
            "identity": "t3code",
            "status": "Stopped",
            "can_play": False,
            "title": "",
            "has_track": False,
            "backend": "busctl",
        }
        chromium_player = {
            "bus": "org.mpris.MediaPlayer2.chromium.instance127612",
            "name": "chromium.instance127612",
            "pid": 127612,
            "comm": "chromium",
            "identity": "Chromium",
            "status": "Paused",
            "can_play": True,
            "title": "Hayling",
            "has_track": True,
            "backend": "busctl",
        }
        picked = fogg._pick_media_player([t3_player, chromium_player], window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertIsNotNone(picked)
        self.assertEqual(picked["bus"], chromium_player["bus"])
        # Even if T3 Code reports CanPlay=True without a track, Chromium with a track still wins.
        t3_playable = {**t3_player, "can_play": True, "status": "Paused"}
        self.assertEqual(fogg._pick_media_player([t3_playable, chromium_player])["bus"], chromium_player["bus"])
        # If ONLY bogus unplayable T3 Code exists, return None rather than targeting it.
        self.assertIsNone(fogg._pick_media_player([t3_player]))

    def test_verify_media_playback_auto_fixes_wrong_player_muted_sink_stream_and_repause(self):
        t3_player = {
            "bus": "org.mpris.MediaPlayer2.chromium.instance1076101",
            "name": "chromium.instance1076101",
            "pid": 1076101,
            "comm": "t3code",
            "identity": "t3code",
            "status": "Stopped",
            "can_play": False,
            "title": "",
            "has_track": False,
            "backend": "busctl",
        }
        chromium_player = {
            "bus": "org.mpris.MediaPlayer2.chromium.instance127612",
            "name": "chromium.instance127612",
            "pid": 127612,
            "comm": "chromium",
            "identity": "Chromium",
            "status": "Paused",
            "can_play": True,
            "title": "Hayling",
            "has_track": True,
            "backend": "busctl",
        }
        state = {
            "sink_muted": True,
            "sink_vol": 0.0,
            "stream_muted": True,
            "stream_vol": 0,
            "play_calls": 0,
            "status_seq": ["Paused", "Paused", "Playing"],
        }

        def fake_status(p):
            self.assertEqual(p["bus"], chromium_player["bus"])
            return state["status_seq"].pop(0) if state["status_seq"] else "Playing"

        def fake_play(p):
            self.assertEqual(p["bus"], chromium_player["bus"])
            state["play_calls"] += 1
            return True

        def fake_run(argv, **kw):
            if argv[:2] == ["wpctl", "get-volume"]:
                m = " [MUTED]" if state["sink_muted"] else ""
                return mock.MagicMock(returncode=0, stdout=f"Volume: {state['sink_vol']:.2f}{m}\n")
            if argv[:3] == ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@"]:
                state["sink_muted"] = argv[3] != "0"
                return mock.MagicMock(returncode=0, stdout="")
            if argv[:3] == ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@"]:
                state["sink_vol"] = float(argv[3])
                return mock.MagicMock(returncode=0, stdout="")
            if argv[:3] == ["pactl", "list", "sink-inputs"]:
                mute_s = "yes" if state["stream_muted"] else "no"
                out = (
                    f"Sink Input #42\n"
                    f"\tCorked: no\n"
                    f"\tMute: {mute_s}\n"
                    f"\tVolume: front-left: 0 / {state['stream_vol']}% / -inf dB, front-right: 0 / {state['stream_vol']}% / -inf dB\n"
                    f"\t\tapplication.name = \"Chromium\"\n"
                    f"\t\tapplication.process.binary = \"chromium\"\n"
                    f"\t\tmedia.class = \"Stream/Output/Audio\"\n"
                )
                return mock.MagicMock(returncode=0, stdout=out)
            if argv[:3] == ["pactl", "set-sink-input-mute", "42"]:
                state["stream_muted"] = argv[3] != "0"
                return mock.MagicMock(returncode=0, stdout="")
            if argv[:3] == ["pactl", "set-sink-input-volume", "42"]:
                state["stream_vol"] = int(argv[3].rstrip("%"))
                return mock.MagicMock(returncode=0, stdout="")
            return mock.MagicMock(returncode=0, stdout="")

        cfg = {"audio": {"verify_playback": True, "ignore": []}}
        with mock.patch.object(fogg, "_mpris_list_players", return_value=[t3_player, chromium_player]), \
             mock.patch.object(fogg, "_mpris_player_status", side_effect=fake_status), \
             mock.patch.object(fogg, "_mpris_player_play", side_effect=fake_play), \
             mock.patch("shutil.which", side_effect=lambda x: f"/usr/bin/{x}" if x in ("wpctl", "pactl") else None), \
             mock.patch("subprocess.run", side_effect=fake_run):
            res = fogg.verify_media_playback(cfg, window={"class": "chromium", "title": "Hayling - YouTube"}, settle_s=0)

        self.assertTrue(res["ok"])
        self.assertEqual(res["issue"], "")
        self.assertEqual(res["player"], "Chromium")
        self.assertEqual(res["status"], "Playing")
        self.assertEqual(state["play_calls"], 2)  # initial target + re-paused retry
        self.assertFalse(state["sink_muted"])
        self.assertGreater(state["sink_vol"], 0.0)
        self.assertFalse(state["stream_muted"])
        self.assertEqual(state["stream_vol"], 100)
        self.assertTrue(any("targeted Chromium" in f for f in res["fixes"]))
        self.assertTrue(any("unmuted default audio sink" in f for f in res["fixes"]))
        self.assertTrue(any("unmuted Chromium stream #42" in f for f in res["fixes"]))
        self.assertTrue(any("resumed Chromium" in f for f in res["fixes"]))

    def test_handle_media_verify_silent_when_fixed_and_reports_when_unfixable(self):
        cfg = {
            "audio": {"pause_other": True, "resume": True, "verify_playback": True},
            "voice": {"enabled": False},
            "route": [{
                "name": "media",
                "run": ["omarchy-shell", "media", "{action}"],
                "label": "Media · {action}",
                "args": {"action": {"map": {"play_pause": "playPause", "next": "next"}}},
            }],
        }
        # Fixed automatically -> no spoken answer (kind remains action, silent regarding fixes).
        with mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "verify_media_playback", return_value={"ok": True, "fixes": ["unmuted Chromium stream #42"], "issue": "", "player": "Chromium", "status": "Playing"}) as m_ver, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            ev = fogg.handle(cfg, "Place some music.", window={"class": "chromium", "title": "YouTube"})
        m_ver.assert_called_once()
        self.assertNotIn("answer", ev["did"][0])
        self.assertTrue(ev["did"][0]["media_verify"]["ok"])

        # Unfixable problem -> reports concisely via answer.
        with mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "verify_media_playback", return_value={"ok": False, "fixes": [], "issue": "Could not start playback in Chromium.", "player": "Chromium", "status": "Paused"}), \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            ev_bad = fogg.handle(cfg, "play music", window={"class": "chromium", "title": "YouTube"})
        self.assertEqual(ev_bad["did"][0]["answer"], "Could not start playback in Chromium.")

        # Disabled via config -> verify_media_playback is not called.
        cfg_off = {**cfg, "audio": {**cfg["audio"], "verify_playback": False}}
        with mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "verify_media_playback") as m_ver_off, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            fogg.handle(cfg_off, "play music", window={"class": "chromium", "title": "YouTube"})
        m_ver_off.assert_not_called()

        # Explicit pause intent -> verify_media_playback is not called.
        with mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "_mpris_list_players", return_value=[{"status": "Playing", "name": "chromium"}]), \
             mock.patch.object(fogg, "verify_media_playback") as m_ver_pause, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            fogg.handle(cfg, "pause the music", window={"class": "chromium", "title": "YouTube"})
        m_ver_pause.assert_not_called()

    def test_media_check_voice_route_and_cli(self):
        import shutil
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg = fogg.load_config()
            self.assertTrue(fogg.audio_settings(cfg)["verify_playback"])
            routes = fogg.routes_of(cfg)
            self.assertIn("media_check", routes)
            self.assertNotIn("audio_duck", routes)
            route = routes["media_check"]

            # Status reports on by default.
            st = fogg.perform(cfg, route, {"state": "status"}, "is playback check on?")
            self.assertEqual(st["kind"], "answer")
            self.assertIn("on", st["answer"].lower())

            # Toggle flips off and persists to config.toml.
            off = fogg.perform(cfg, route, {"state": "toggle"}, "toggle media check")
            self.assertIn("off", off["answer"].lower())
            self.assertFalse(fogg.audio_settings(fogg.load_config())["verify_playback"])

            # Turn back on via voice route.
            on = fogg.perform(cfg, route, {"state": "on"}, "enable playback check")
            self.assertIn("on", on["answer"].lower())
            self.assertTrue(fogg.audio_settings(fogg.load_config())["verify_playback"])

            # Dry run does not mutate config.
            dry = fogg.perform(cfg, route, {"state": "off"}, "turn off media check", dry=True)
            self.assertIn("Would turn", dry["answer"])
            self.assertTrue(fogg.audio_settings(fogg.load_config())["verify_playback"])

            # CLI `fogg audio verify off` works too.
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_audio(cfg, ["verify", "off"])
            self.assertEqual(rc, 0)
            self.assertIn("off", buf.getvalue().lower())
            self.assertFalse(fogg.audio_settings(fogg.load_config())["verify_playback"])

    def test_audio_ducking_removed_completely(self):
        import shutil
        import tomllib

        # No ducking helpers, routes, or browser bridge directory remain.
        for attr in (
            "audio_duck_run",
            "audio_sync_active_duck",
            "_sink_inputs_duck_active",
            "_sink_inputs_restore",
            "_browser_bridge_duck_active",
            "_mpris_volumes_duck_active",
            "browser_bridge_install",
            "_parse_duck_mode",
            "_parse_duck_level",
        ):
            self.assertFalse(hasattr(fogg, attr), f"Unexpected leftover ducking symbol: {attr}")
        self.assertFalse(os.path.exists(os.path.join(HERE, "browser")))

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg = fogg.load_config()
            s = fogg.audio_settings(cfg)
            self.assertTrue(s["pause_other"])
            self.assertTrue(s["followup_pause"])
            for key in ("duck", "duck_level", "duck_mode", "duck_fade_ms", "restore_fade_ms"):
                self.assertNotIn(key, s)
            self.assertNotIn("audio_duck", fogg.routes_of(cfg))

            # CLI `fogg audio duck` and `fogg audio bridge` are rejected; `fogg audio status` mentions no ducking.
            with mock.patch("sys.stderr", new=io.StringIO()):
                self.assertEqual(fogg.cmd_audio(cfg, ["duck", "status"]), 1)
                self.assertEqual(fogg.cmd_audio(cfg, ["bridge", "status"]), 1)
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(fogg.cmd_audio(cfg, ["status"]), 0)
            self.assertNotIn("duck", buf.getvalue().lower())

        # Settings UI and QML bar widget contain no ducking controls.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertNotIn("duck_level", settings_src)
        self.assertNotIn("duck_mode", settings_src)
        self.assertNotIn("Lower Volume of Other Audio", settings_src)
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_src = fh.read()
        self.assertNotIn("Audio ducking", bar_src)

        # sync_config_defaults strips legacy audio_duck route & ducking keys while migrating followup_duck.
        legacy_cfg = os.path.join(tmp.name, "legacy.toml")
        with open(legacy_cfg, "w", encoding="utf-8") as fh:
            fh.write(
                "[audio]\n"
                "pause_other = true\n"
                "resume = true\n"
                "duck = true\n"
                "duck_level = 25\n"
                "duck_mode = \"visible\"\n"
                "duck_fade_ms = 160\n"
                "restore_fade_ms = 500\n"
                "followup_duck = false\n\n"
                "[[route]]\n"
                "name = \"audio_duck\"\n"
                "description = \"Control ducking.\"\n"
                "action = \"audio_duck\"\n"
                "[route.args.op]\n"
                "map = { status = \"status\" }\n"
                "optional = true\n\n"
                "[[route]]\n"
                "name = \"ignore\"\n"
                "action = \"none\"\n"
            )
        changes = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), legacy_cfg)
        self.assertIn("-route.audio_duck", changes)
        self.assertIn("-audio.duck", changes)
        with open(legacy_cfg, "rb") as fh:
            parsed = tomllib.load(fh)
        for key in ("duck", "duck_level", "duck_mode", "duck_fade_ms", "restore_fade_ms", "followup_duck"):
            self.assertNotIn(key, parsed["audio"])
        self.assertFalse(parsed["audio"]["followup_pause"])
        self.assertNotIn("audio_duck", [r["name"] for r in parsed["route"]])

        # Legacy Chromium bridge cleanup removes Fogg manifest and extension entry while preserving others.
        cfg_home = os.path.join(tmp.name, "xdg_cfg")
        host_dir = os.path.join(cfg_home, "chromium", "NativeMessagingHosts")
        os.makedirs(host_dir, exist_ok=True)
        host_file = os.path.join(host_dir, "com.fogg.media_bridge.json")
        with open(host_file, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        flags_file = os.path.join(cfg_home, "chromium-flags.conf")
        with open(flags_file, "w", encoding="utf-8") as fh:
            fh.write("--ozone-platform=wayland\n--load-extension=/opt/keep-a,/home/u/.local/share/fogg/live/browser/chromium-extension,/opt/keep-b\n")
        self.assertTrue(fogg._cleanup_legacy_browser_bridge(config_home=cfg_home))
        self.assertFalse(os.path.exists(host_file))
        with open(flags_file, encoding="utf-8") as fh:
            cleaned_flags = fh.read()
        self.assertIn("--load-extension=/opt/keep-a,/opt/keep-b", cleaned_flags)
        self.assertNotIn("chromium-extension", cleaned_flags)


class TestLiveSubtitles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
            LOG=os.path.join(self.state_dir, "log.jsonl"),
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_subtitles_display_text_trims_to_trailing_words(self):
        self.assertEqual(fogg.subtitles_display_text("  hello   world  ", 40), "hello world")
        long_text = "one two three four five six seven eight nine ten eleven twelve"
        trimmed = fogg.subtitles_display_text(long_text, 28)
        self.assertTrue(trimmed.startswith("… "))
        self.assertTrue(trimmed.endswith("twelve"))
        self.assertLessEqual(len(trimmed), 28)

        short_msg = fogg.partial_overlay_msg("  hello   world  ", 40)
        self.assertEqual(short_msg, {"state": "partial", "text": "hello world"})
        long_msg = fogg.partial_overlay_msg(long_text, 28, mode="dictate")
        self.assertEqual(long_msg["state"], "partial")
        self.assertEqual(long_msg["text"], trimmed)
        self.assertEqual(long_msg["full_text"], long_text)
        self.assertEqual(long_msg["mode"], "dictate")

    def test_subtitles_endpoint_prefers_configured_then_wake(self):
        cfg = {"subtitles": {"url": "http://127.0.0.1:8179/inference", "backend": "http"}}
        with mock.patch.object(fogg, "_stt_unix_healthy", return_value=False), \
             mock.patch.object(fogg, "_svc_active", return_value=True), \
             mock.patch.object(fogg, "_stt_http_healthy", side_effect=lambda u, **kw: ":8179/" in u):
            self.assertEqual(fogg.subtitles_endpoint(cfg), "http://127.0.0.1:8179/inference")

        fogg.write("whisper_port", "45123")
        with mock.patch.object(fogg, "_stt_unix_healthy", return_value=False), \
             mock.patch.object(fogg, "_svc_active", return_value=True), \
             mock.patch.object(fogg, "_stt_http_healthy", side_effect=lambda u, **kw: ":45123/" in u):
            self.assertEqual(fogg.subtitles_endpoint(cfg), "http://127.0.0.1:45123/inference")

    def test_stt_server_argv_gpu_cpu_and_vad(self):
        model = os.path.join(self.tmp.name, "base.bin")
        vad = os.path.join(self.tmp.name, "vad.bin")
        open(model, "wb").close()
        open(vad, "wb").close()
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"):
            argv_gpu, _ = fogg._stt_server_argv({"subtitles": {"model": model, "vad_model": vad, "gpu": True}})
            argv_cpu, _ = fogg._stt_server_argv({"subtitles": {"model": model, "vad_model": vad, "gpu": False, "threads": 6}})
        self.assertNotIn("--no-gpu", argv_gpu)
        self.assertIn("-bs", argv_gpu)
        self.assertIn("--vad", argv_gpu)
        self.assertIn("--no-gpu", argv_cpu)
        self.assertEqual(argv_cpu[argv_cpu.index("-t") + 1], "6")

    def test_live_subtitles_streams_partial_messages_while_recording(self):
        import http.server

        replies = iter(["Explain how", "Explain how come Sample Game won't launch"])
        seen_posts = []

        class FakeWhisper(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "whisper.cpp"
            sys_version = ""

            def log_message(self, *a):
                pass

            def do_GET(self):
                out = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(out)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                seen_posts.append(len(body))
                txt = next(replies, "Explain how come Sample Game won't launch")
                out = json.dumps({"text": txt}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(out)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeWhisper)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        # Continuous voice-band audio stream (1200 Hz sine) via a pipe.
        r_fd, w_fd = os.pipe()
        tone = array.array("h", (int(6000 * math.sin(2 * math.pi * 1200 * i / 16000)) for i in range(480))).tobytes()
        stop_feed = threading.Event()

        def feed():
            try:
                while not stop_feed.is_set():
                    os.write(w_fd, tone)
                    time.sleep(0.02)
            except OSError:
                pass
            finally:
                try:
                    os.close(w_fd)
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc.terminate.side_effect = stop_feed.set
        fake_proc.wait.return_value = 0

        try:
            fogg.write("recording", "500")
            cfg = {"subtitles": {"enabled": True, "url": f"http://127.0.0.1:{port}/inference",
                                 "interval_ms": 80, "min_audio_ms": 150, "device": "@DEFAULT_SOURCE@"}}
            with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc):
                live = fogg.LiveSubtitles(cfg, "500")
                self.assertTrue(live.start())
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    partials = [m["text"] for m in self.server.messages if m.get("state") == "partial"]
                    if len(partials) >= 2:
                        break
                    time.sleep(0.03)
                draft = live.stop()
            partials = [m["text"] for m in self.server.messages if m.get("state") == "partial"]
            self.assertGreaterEqual(len(partials), 2)
            self.assertEqual(partials[0], "Explain how")
            self.assertEqual(partials[-1], "Explain how come Sample Game won't launch")
            self.assertEqual(draft, "Explain how come Sample Game won't launch")
            self.assertGreaterEqual(len(seen_posts), 2)
        finally:
            stop_feed.set()
            feeder.join(timeout=1)
            srv.shutdown()
            srv.server_close()

    def test_finish_keeps_live_draft_while_thinking(self):
        fogg.write("recording", "700")
        with mock.patch.object(fogg, "heard_text", return_value="final text"), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle"):
            fogg.finish({}, session="700", draft="live draft")
        thinking = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(thinking)
        self.assertEqual(thinking[0].get("text"), "live draft")


class TestSelfImproveAndAnnounce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_kill_switch_and_route_injection(self):
        cfg = {"route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}]}
        self.assertFalse(fogg.self_improve_enabled(cfg))
        self.assertEqual(list(fogg.routes_of(cfg)), ["answer"])

        # Enable via state toggle -> injects evolve & learn + prompt addendum.
        fogg.set_self_improve(True)
        self.assertTrue(fogg.self_improve_enabled(cfg))
        routes = fogg.routes_of(cfg)
        self.assertIn("evolve", routes)
        self.assertIn("learn", routes)
        prompt = fogg.instructions(cfg, routes)
        self.assertIn("Live self-improvement mode is ON", prompt)

        # FOGG_PRODUCTION=1 unconditionally disables self-improvement.
        with mock.patch.dict(os.environ, {"FOGG_PRODUCTION": "1"}):
            self.assertFalse(fogg.self_improve_enabled(cfg))
            self.assertNotIn("evolve", fogg.routes_of(cfg))
            self.assertNotIn("Live self-improvement mode is ON", fogg.instructions(cfg, fogg.routes_of(cfg)))

        # Disabling via toggle removes routes cleanly.
        fogg.set_self_improve(False)
        self.assertFalse(fogg.self_improve_enabled(cfg))
        self.assertNotIn("evolve", fogg.routes_of(cfg))

    def test_learned_rules_add_remove_clear_and_prompt_injection(self):
        cfg = {"self_improve": {"enabled": True},
               "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}]}
        fogg.learned_apply(cfg, "add", "Keep answers under two sentences")
        fogg.learned_apply(cfg, "add", "keep answers under two sentences")  # dedup
        fogg.learned_apply(cfg, "add", "Never suggest opening a terminal")
        self.assertEqual(fogg.learned_rules(cfg), [
            "Keep answers under two sentences",
            "Never suggest opening a terminal",
        ])
        prompt = fogg.instructions(cfg, fogg.routes_of(cfg))
        self.assertIn("Keep answers under two sentences", prompt)

        fogg.learned_apply(cfg, "remove", "terminal")
        self.assertEqual(fogg.learned_rules(cfg), ["Keep answers under two sentences"])
        fogg.learned_apply(cfg, "clear", "")
        self.assertEqual(fogg.learned_rules(cfg), [])

    def test_build_evolve_prompt_is_minimal_and_dispatch_reuses_t3_thread(self):
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        old_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3600))
        with open(self.log_path, "w", encoding="utf-8") as f:
            # Stale entry (older than memory_s) — should be filtered out.
            f.write(json.dumps({
                "time": old_str,
                "heard": "Old unrelated chat from an hour ago",
                "did": [{"route": "answer", "args": {"text": "Old answer"}}],
            }) + "\n")
            # Prior evolve dispatch — should never leak into a new T3 thread.
            f.write(json.dumps({
                "time": now_str,
                "heard": "Redesign the setup wizard",
                "did": [{"route": "evolve", "args": {"request": "Huge previous unrelated T3 spec"}}],
            }) + "\n")
            # Upgrade complete announcement — noise, should be skipped.
            f.write(json.dumps({
                "time": now_str,
                "heard": "(fogg upgrade complete)",
                "did": [{"route": "answer", "args": {"text": "Done upgrading"}}],
            }) + "\n")
            # Recent relevant failure — only included when opted in.
            f.write(json.dumps({
                "time": now_str,
                "heard": "Explain how come Sample Game doesn't launch",
                "window": {"class": "com.t3tools.T3Code", "title": "Work"},
                "did": [{"route": "answer", "args": {"text": "I can't see logs from here."}}],
            }) + "\n")
        cfg = {"self_improve": {"enabled": True, "repo": "/tmp/fake-fogg", "live_dir": "/tmp/fake-fogg-live",
                                "t3_command": ["/usr/bin/t3"],
                                "thread_mode": "persistent", "thread_title": "fogg · Self-Evolution"}}

        # Default prompt is minimal: clean task + 1-line fogg announce reminder, no dialogue-log bloat or boilerplate.
        prompt = fogg.build_evolve_prompt(cfg, "Add log reading capability", "You should be able to see logs.",
                                          window={"class": "foot", "title": "~"})
        self.assertIn("Add log reading capability", prompt)
        self.assertIn("fogg announce", prompt)
        self.assertNotIn("Explain how come Sample Game doesn't launch", prompt)
        self.assertNotIn("Huge previous unrelated T3 spec", prompt)
        self.assertNotIn("You should be able to see logs.", prompt)
        self.assertNotIn("## Instructions", prompt)

        # Follow-up prompt is literally just the task string.
        followup_prompt = fogg.build_evolve_prompt(cfg, "Also support Steam logs", "Also Steam logs", is_followup=True)
        self.assertEqual(followup_prompt, "Also support Steam logs")

        # Opt-in include_logs attaches only recent, non-evolve, non-announcement turns.
        with_logs = fogg.build_evolve_prompt(cfg, "Fix log lookup", "Fix that", include_logs=True)
        self.assertIn("## Recent Fogg log", with_logs)
        self.assertIn("Explain how come Sample Game doesn't launch", with_logs)
        self.assertNotIn("Old unrelated chat from an hour ago", with_logs)
        self.assertNotIn("Huge previous unrelated T3 spec", with_logs)
        self.assertNotIn("(fogg upgrade complete)", with_logs)

        # Bug reports never double-attach recent logs even when context_turns > 0.
        cfg_with_turns = {**cfg, "self_improve": {**cfg["self_improve"], "context_turns": 4}}
        bug_prompt = fogg.build_evolve_prompt(cfg_with_turns, "Fix crash report", "crash", is_bug_report=True)
        self.assertNotIn("## Recent Fogg log", bug_prompt)
        self.assertNotIn("Explain how come Sample Game doesn't launch", bug_prompt)

        calls = []

        def fake_run(argv, **kw):
            calls.append((argv, kw.get("input", "")))
            if "list" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps([
                    {"threadId": "old-1", "providerInstanceId": "anthropic", "model": "claude-sonnet-4-6"}
                ]), stderr="")
            if "start" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({
                    "threadId": "thr-123", "link": "https://app.t3.codes/threads/e/thr-123"
                }), stderr="")
            if "send" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({"threadId": "thr-123"}), stderr="")
            return mock.MagicMock(returncode=1, stdout="", stderr="unknown")

        with mock.patch("subprocess.run", side_effect=fake_run):
            res1 = fogg.evolve_send_to_t3(cfg, {"request": "Add log reading", "heard": "See logs"})
            res2 = fogg.evolve_send_to_t3(cfg, {"request": "Also Steam logs", "heard": "Steam logs"})
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["thread_id"], "thr-123")
        self.assertTrue(res2["ok"])
        self.assertEqual(calls[0][0][:4], ["/usr/bin/t3", "thread", "list", "--project"])
        self.assertEqual(calls[1][0][:4], ["/usr/bin/t3", "thread", "start", "--title"])
        self.assertIn("--provider", calls[1][0])
        self.assertIn("anthropic", calls[1][0])
        self.assertIn("claude-sonnet-4-6", calls[1][0])
        self.assertIn("fogg announce", calls[1][1])
        self.assertEqual(calls[2][0], ["/usr/bin/t3", "thread", "send", "--json", "thr-123", "-"])
        # Follow-up sent to existing thread is bare text with no announce footer or header.
        self.assertEqual(calls[2][1], "Also Steam logs")

        # If saved thread was deleted (send fails), falls back to start with full new-thread prompt.
        fallback_inputs = []

        def send_fails(argv, **kw):
            fallback_inputs.append((argv, kw.get("input", "")))
            if "list" in argv:
                return mock.MagicMock(returncode=0, stdout="[]", stderr="")
            if "send" in argv:
                return mock.MagicMock(returncode=1, stdout="", stderr="thread not found")
            return mock.MagicMock(returncode=0, stdout=json.dumps({"threadId": "thr-456"}), stderr="")

        with mock.patch("subprocess.run", side_effect=send_fails):
            res3 = fogg.evolve_send_to_t3(cfg, {"request": "Retry", "heard": "Retry"})
        self.assertTrue(res3["ok"])
        self.assertEqual(res3["thread_id"], "thr-456")
        start_call = next(inp for argv, inp in fallback_inputs if "start" in argv)
        self.assertIn("fogg announce", start_call)

    def test_evolve_recovers_model_from_archived_thread_and_cached_metadata(self):
        cfg = {"self_improve": {"enabled": True, "repo": "/tmp/fake-fogg", "live_dir": "/tmp/fake-fogg-live",
                                "t3_command": ["/usr/bin/t3"],
                                "thread_mode": "persistent", "thread_title": "fogg · Self-Evolution"}}
        # Reproduce archived persistent thread with no cached provider/model and no active threads in repo.
        fogg._evolve_save_thread({
            "thread_id": "mcp:archived-1",
            "link": "https://app.t3.codes/threads/e/mcp%3Aarchived-1",
            "repo": "/tmp/fake-fogg",
            "title": "fogg · Self-Evolution",
            "turns": 3,
        })
        calls = []

        def archived_then_show(argv, **kw):
            calls.append(argv)
            if "send" in argv:
                return mock.MagicMock(returncode=1, stdout="", stderr="Thread mcp:archived-1 is archived and cannot receive messages.")
            if "list" in argv:
                return mock.MagicMock(returncode=0, stdout="[]", stderr="")
            if "show" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({
                    "thread": {"threadId": "mcp:archived-1", "archived": True,
                               "providerInstanceId": "anthropic", "model": "claude-sonnet-4-6"}
                }), stderr="")
            if "start" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({
                    "threadId": "mcp:fresh-2", "link": "https://app.t3.codes/threads/e/mcp%3Afresh-2"
                }), stderr="")
            return mock.MagicMock(returncode=1, stdout="", stderr="unexpected")

        with mock.patch("subprocess.run", side_effect=archived_then_show):
            res = fogg.evolve_send_to_t3(cfg, {"request": "Fix orb", "heard": "Fix orb", "prompt": "p1"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["thread_id"], "mcp:fresh-2")
        start_argv = [c for c in calls if "start" in c][0]
        self.assertIn("--provider", start_argv)
        self.assertIn("anthropic", start_argv)
        self.assertIn("--model", start_argv)
        self.assertIn("claude-sonnet-4-6", start_argv)
        saved = fogg._evolve_load_thread()
        self.assertEqual(saved["provider"], "anthropic")
        self.assertEqual(saved["model"], "claude-sonnet-4-6")
        self.assertEqual(saved["turns"], 1)

        # Now suppose even `thread show` fails (thread deleted) -> falls back to cached provider/model.
        calls2 = []

        def deleted_uses_cache(argv, **kw):
            calls2.append(argv)
            if "send" in argv:
                return mock.MagicMock(returncode=1, stdout="", stderr="thread not found")
            if "list" in argv:
                return mock.MagicMock(returncode=0, stdout="[]", stderr="")
            if "show" in argv:
                return mock.MagicMock(returncode=1, stdout="", stderr="thread not found")
            if "start" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({"threadId": "mcp:fresh-3"}), stderr="")
            return mock.MagicMock(returncode=1, stdout="", stderr="unexpected")

        with mock.patch("subprocess.run", side_effect=deleted_uses_cache):
            res2 = fogg.evolve_send_to_t3(cfg, {"request": "Fix 2", "heard": "Fix 2", "prompt": "p2"})
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["thread_id"], "mcp:fresh-3")
        start_argv2 = [c for c in calls2 if "start" in c][0]
        self.assertIn("anthropic", start_argv2)
        self.assertIn("claude-sonnet-4-6", start_argv2)

    def test_evolve_starts_new_thread_when_requested_or_unrelated(self):
        self.assertTrue(fogg._wants_new_evolve_thread("create a new t3 thread for settings", ""))
        self.assertTrue(fogg._wants_new_evolve_thread("Build slider", "Add slider. Create this as a new T3 thread."))
        self.assertTrue(fogg._wants_new_evolve_thread("Add slider", "Add slider", explicit="yes"))
        self.assertFalse(fogg._wants_new_evolve_thread("Make it faster", "Raise speed", explicit="no"))
        self.assertFalse(fogg._wants_new_evolve_thread("Keep this in the same thread", "Same thread"))

        cfg = {"self_improve": {"enabled": True, "repo": "/tmp/fake-fogg", "live_dir": "/tmp/fake-fogg-live",
                                "t3_command": ["/usr/bin/t3"],
                                "thread_mode": "persistent", "thread_title": "fogg · Self-Evolution"}}
        fogg._evolve_save_thread({
            "thread_id": "mcp:existing-1",
            "link": "https://app.t3.codes/threads/e/mcp%3Aexisting-1",
            "repo": "/tmp/fake-fogg",
            "title": "fogg · Self-Evolution",
            "provider": "anthropic",
            "model": "claude-sonnet-4-6",
            "turns": 2,
        })

        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            if "list" in argv:
                return mock.MagicMock(returncode=0, stdout="[]", stderr="")
            if "show" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({
                    "thread": {"providerInstanceId": "anthropic", "model": "claude-sonnet-4-6"}
                }), stderr="")
            if "send" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({"threadId": "mcp:existing-1"}), stderr="")
            if "start" in argv:
                return mock.MagicMock(returncode=0, stdout=json.dumps({
                    "threadId": f"mcp:new-{len(calls)}",
                    "link": f"https://app.t3.codes/threads/e/mcp%3Anew-{len(calls)}",
                }), stderr="")
            return mock.MagicMock(returncode=1, stdout="", stderr="unexpected")

        # 1) Explicit new_thread=True with custom title skips `thread send` and starts a new thread.
        with mock.patch("subprocess.run", side_effect=fake_run):
            res1 = fogg.evolve_send_to_t3(cfg, {
                "request": "Add tray icon and settings slider",
                "heard": "create a new t3 thread for building a slider in the settings",
                "new_thread": True,
                "title": "fogg · Settings UI",
                "prompt": "p-new-1",
            })
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["new_thread"])
        self.assertNotEqual(res1["thread_id"], "mcp:existing-1")
        self.assertFalse(any("send" in c for c in calls))
        start1 = [c for c in calls if "start" in c][0]
        self.assertEqual(start1[start1.index("--title") + 1], "fogg · Settings UI")
        self.assertIn("claude-sonnet-4-6", start1)

        # 2) Even if new_thread is omitted, spoken/request phrase "new T3 thread" forces a fresh thread
        #    with a derived title rather than sending into the active thread.
        calls.clear()
        with mock.patch("subprocess.run", side_effect=fake_run):
            res2 = fogg.evolve_send_to_t3(cfg, {
                "request": "Build a theme switcher. Create this as a new T3 thread.",
                "heard": "make a new t3 thread for a theme switcher",
                "prompt": "p-new-2",
            })
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["new_thread"])
        self.assertFalse(any("send" in c for c in calls))
        start2 = [c for c in calls if "start" in c][0]
        self.assertEqual(start2[start2.index("--title") + 1], "Fogg · Build a theme switcher")

        # 3) Follow-up without new-thread intent reuses the newly active thread via `thread send`.
        calls.clear()
        with mock.patch("subprocess.run", side_effect=fake_run):
            res3 = fogg.evolve_send_to_t3(cfg, {
                "request": "Also add dark mode toggle to it",
                "heard": "add dark mode toggle too",
                "new_thread": False,
                "prompt": "p-followup",
            })
        self.assertTrue(res3["ok"])
        self.assertFalse(res3["new_thread"])
        self.assertTrue(any("send" in c for c in calls))
        self.assertFalse(any("start" in c for c in calls))

        # 4) perform(evolve) forwards new_thread & title to evolve_enqueue.
        routes = fogg.routes_of({"self_improve": {"enabled": True},
                                 "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}]})
        t3_ready = {
            "installed": True, "cli_installed": True, "cli_path": "/usr/bin/t3",
            "app_installed": True, "app_path": "/usr/bin/t3code", "running": True,
            "fallback_enabled": True, "fallback_terminal": "foot", "fallback_agent": "claude", "fallback_ready": True,
        }
        with mock.patch.object(fogg, "t3_code_status", return_value=t3_ready), \
             mock.patch.object(fogg, "evolve_enqueue") as m_enq:
            res_p = fogg.perform(
                {"self_improve": {"enabled": True}},
                routes["evolve"],
                {"request": "Build settings UI", "reply": "Starting new thread.", "new_thread": "yes", "title": "fogg · Settings"},
                "create a new t3 thread for settings",
                window={"class": "foot", "title": "~"},
            )
        self.assertTrue(res_p.get("evolve_new_thread"))
        m_enq.assert_called_once_with(
            {"self_improve": {"enabled": True}},
            request="Build settings UI",
            heard="create a new t3 thread for settings",
            window={"class": "foot", "title": "~"},
            new_thread=True,
            title="fogg · Settings",
            include_logs=False,
        )

        with mock.patch.object(fogg, "t3_code_status", return_value=t3_ready), \
             mock.patch.object(fogg, "evolve_enqueue") as m_enq_logs:
            res_logs = fogg.perform(
                {"self_improve": {"enabled": True}},
                routes["evolve"],
                {"request": "Fix failing route", "reply": "Sending.", "include_logs": "yes"},
                "fix why that just failed",
                window={"class": "foot", "title": "~"},
            )
        self.assertTrue(res_logs.get("evolve_include_logs"))
        m_enq_logs.assert_called_once_with(
            {"self_improve": {"enabled": True}},
            request="Fix failing route",
            heard="fix why that just failed",
            window={"class": "foot", "title": "~"},
            new_thread=False,
            title="",
            include_logs=True,
        )

    def test_concise_neutral_defaults_and_speaking_orb_keepalive(self):
        import tomllib
        # Built-in prompts and shipped config enforce short, neutral, to-the-point answers by default.
        with open(os.path.join(HERE, "config.toml"), "rb") as f:
            cfg = tomllib.load(f)
        base_prompt = cfg["model"]["prompt"].lower()
        self.assertIn("concise", base_prompt)
        self.assertIn("neutral", base_prompt)
        self.assertIn("only what was asked", base_prompt)
        ans_route = next(r for r in cfg["route"] if r["name"] == "answer")
        self.assertIn("neutral", ans_route["args"]["text"].lower())
        self.assertIn("neutral", fogg.LOGS_SUMMARY_PROMPT.lower())
        self.assertIn("only what was asked", fogg.LOGS_SUMMARY_PROMPT.lower())
        self.assertIn("neutral", fogg.HARNESS_BASE_PROMPT.lower())
        self.assertIn("only what was asked", fogg.HARNESS_BASE_PROMPT.lower())

        # shell.qml restarts stuckTimer on playback level heartbeats while speaking.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        self.assertIn('if (phase === "speaking" && stuckTimer.running)', qml)
        self.assertIn("stuckTimer.restart();", qml)

        # speak_wav keeps a 30s watchdog during playback and only sends hold=1500 after playback finishes (last=True).
        wav = os.path.join(self.tmp.name, "clip.wav")
        make_wav(wav, frames=1600, rate=16000, sampwidth=2)
        self.server.messages.clear()
        self.assertEqual(fogg.speak_wav({}, wav, text="Short answer.", dry=True, last=True), 0)
        speaking_msgs = [m for m in self.server.messages if m.get("state") == "speaking"]
        self.assertEqual(len(speaking_msgs), 2)
        self.assertEqual(speaking_msgs[0]["hold"], 30000)
        self.assertEqual(speaking_msgs[1]["hold"], 1500)
        self.assertEqual(speaking_msgs[1]["said"], len("Short answer."))

        self.server.messages.clear()
        self.assertEqual(fogg.speak_wav({}, wav, text="First sentence.", dry=True, last=False), 0)
        speaking_mid = [m for m in self.server.messages if m.get("state") == "speaking"]
        self.assertEqual(len(speaking_mid), 1)
        self.assertEqual(speaking_mid[0]["hold"], 30000)

    def test_perform_evolve_and_learn_and_cmd_announce(self):
        cfg = {"self_improve": {"enabled": True},
               "voice": {"enabled": False},
               "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}]}
        routes = fogg.routes_of(cfg)
        t3_ready = {
            "installed": True, "cli_installed": True, "cli_path": "/usr/bin/t3",
            "app_installed": True, "app_path": "/usr/bin/t3code", "running": True,
            "fallback_enabled": True, "fallback_terminal": "foot", "fallback_agent": "claude", "fallback_ready": True,
        }
        with mock.patch.object(fogg, "t3_code_status", return_value=t3_ready), \
             mock.patch.object(fogg, "evolve_enqueue") as m_enq:
            res = fogg.perform(cfg, routes["evolve"],
                               {"request": "Read logs", "reply": "Sending to T3 Code."},
                               "You should be able to see logs", window={"class": "foot", "title": "~"})
        m_enq.assert_called_once()
        self.assertEqual(res["kind"], "answer")
        self.assertEqual(res["label"], "Sending to T3 Code.")

        res_l = fogg.perform(cfg, routes["learn"],
                             {"op": "add", "rule": "Always be brief", "reply": "Noted."},
                             "Be brief")
        self.assertEqual(res_l["kind"], "answer")
        self.assertEqual(fogg.learned_rules(cfg), ["Always be brief"])

        # cmd_announce shows on overlay and logs to log.jsonl for follow-up memory.
        self.assertEqual(fogg.cmd_announce(cfg, ["Upgrade", "is", "live."]), 0)
        self.assertEqual(self.server.messages[-1]["state"], "done")
        self.assertEqual(self.server.messages[-1]["text"], "Upgrade is live.")
        with open(self.log_path, encoding="utf-8") as f:
            last = json.loads(f.readlines()[-1])
        self.assertTrue(last["announce"])
        self.assertEqual(last["did"][0]["args"]["text"], "Upgrade is live.")

    def test_evolve_terminal_fallback_when_t3_missing_or_dispatch_fails(self):
        cfg = {
            "self_improve": {
                "enabled": True,
                "repo": self.tmp.name,
                "t3_command": ["/nonexistent/t3"],
                "fallback": "terminal",
            }
        }
        fake_which = lambda name: {
            "foot": "/usr/bin/foot",
            "claude": "/usr/bin/claude",
        }.get(name)

        # 1) T3 CLI missing (FileNotFoundError) -> falls back to Foot + claude immediately.
        popen_calls = []

        def fake_popen(argv, **kw):
            popen_calls.append((argv, kw))
            return mock.MagicMock(pid=4242)

        with mock.patch("subprocess.run", side_effect=FileNotFoundError("No such file: /nonexistent/t3")), \
             mock.patch("shutil.which", side_effect=fake_which), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res = fogg.evolve_send_to_t3(cfg, {
                "request": "Add terminal fallback",
                "heard": "Add a terminal fallback",
                "prompt": "## Full Upgrade Prompt\nPlease add fallback.\n",
                "title": "fogg · Terminal fallback",
            })
        self.assertTrue(res["ok"])
        self.assertEqual(res["backend"], "terminal")
        self.assertEqual(res["terminal"], "foot")
        self.assertEqual(res["agent"], "claude")
        self.assertTrue(os.path.isfile(res["prompt_file"]))
        self.assertTrue(os.path.isfile(res["script_file"]))
        with open(res["prompt_file"], encoding="utf-8") as f:
            self.assertIn("Full Upgrade Prompt", f.read())
        with open(res["script_file"], encoding="utf-8") as f:
            script_txt = f.read()
        self.assertIn("/usr/bin/claude", script_txt)
        self.assertIn('"$PROMPT"', script_txt)
        self.assertEqual(popen_calls[0][0][:5], ["/usr/bin/foot", "-T", "fogg · Terminal fallback", "-D", self.tmp.name])
        self.assertEqual(popen_calls[0][0][-2:], ["bash", res["script_file"]])

        # 2) T3 CLI present but server not running (non-zero exit) -> falls back to terminal.
        popen_calls.clear()
        with mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=1, stdout="", stderr="connection refused")), \
             mock.patch("shutil.which", side_effect=fake_which), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res2 = fogg.evolve_send_to_t3(cfg, {
                "request": "Fix subtitles",
                "heard": "Fix subtitles",
                "prompt": "Fix subtitles prompt",
            })
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["backend"], "terminal")
        self.assertIn("connection refused", res2["t3_error"])
        self.assertEqual(len(popen_calls), 1)
        with open(fogg.evolve_log_path(), encoding="utf-8") as f:
            last_ev = json.loads(f.readlines()[-1])
        self.assertEqual(last_ev["backend"], "terminal")
        self.assertEqual(last_ev["terminal"], "foot")

        # 3) force_terminal=True skips T3 completely and supports custom terminal/agent overrides.
        custom_cfg = {
            "self_improve": {
                "enabled": True,
                "repo": self.tmp.name,
                "fallback": "terminal",
                "terminal_command": ["/usr/bin/foot", "--hold", "-e", "bash", "{script}"],
                "agent_command": ["/usr/bin/codex", "--prompt-file", "{prompt_file}"],
            }
        }
        popen_calls.clear()
        with mock.patch("subprocess.run", side_effect=AssertionError("should not call t3")), \
             mock.patch("shutil.which", side_effect=lambda n: n if n.startswith("/usr/bin/") else None), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res3 = fogg.evolve_send_to_t3(custom_cfg, {
                "request": "Direct terminal upgrade",
                "heard": "Direct terminal upgrade",
                "prompt": "Direct prompt",
                "force_terminal": True,
            })
        self.assertTrue(res3["ok"])
        self.assertEqual(popen_calls[0][0], ["/usr/bin/foot", "--hold", "-e", "bash", res3["script_file"]])
        with open(res3["script_file"], encoding="utf-8") as f:
            self.assertIn('/usr/bin/codex --prompt-file "$PROMPT_FILE"', f.read())

        # 4) No agent CLI installed -> fails cleanly without popping an empty shell.
        popen_calls.clear()
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("no t3")), \
             mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/foot" if n == "foot" else None), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res4 = fogg.evolve_send_to_t3(cfg, {"request": "Shell only", "heard": "Shell only", "prompt": "P"})
        self.assertFalse(res4["ok"])
        self.assertEqual(len(popen_calls), 0)
        self.assertIn("No coding agent CLI found", res4["error"])
        self.assertEqual(self.server.messages[-1]["state"], "error")

        # 5) fallback = "none" disables terminal fallback and surfaces an overlay error.
        no_fb_cfg = {**cfg, "self_improve": {**cfg["self_improve"], "fallback": "none"}}
        popen_calls.clear()
        with mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=1, stdout="", stderr="t3 down")), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res5 = fogg.evolve_send_to_t3(no_fb_cfg, {"request": "No fallback", "heard": "No fallback", "prompt": "P"})
        self.assertFalse(res5["ok"])
        self.assertEqual(len(popen_calls), 0)
        self.assertEqual(self.server.messages[-1]["state"], "error")

    def test_evolve_fallback_ux_replies_prompt_user_bins_and_upfront_warning(self):
        import io
        import stat
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui as fogg_ui

        cfg = {
            "self_improve": {"enabled": True, "repo": self.tmp.name, "t3_command": ["t3"], "fallback": "terminal"},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}],
        }
        routes = fogg.routes_of(cfg)

        # 1) Terminal fallback prompt omits misleading worktree & background announce instructions.
        t_prompt = fogg.build_evolve_prompt(cfg, "Fix bug", in_worktree=False, background=False)
        self.assertIn("dev checkout only", t_prompt)
        self.assertNotIn("dev worktree only", t_prompt)
        self.assertNotIn("fogg announce", t_prompt)

        # 2) Unexpected T3 failure -> terminal fallback shows overlay note and uses dev checkout prompt.
        popen_calls = []
        with mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=1, stdout="", stderr="t3 down")), \
             mock.patch("shutil.which", side_effect=lambda n: {"foot": "/usr/bin/foot", "claude": "/usr/bin/claude"}.get(n)), \
             mock.patch("subprocess.Popen", side_effect=lambda a, **kw: (popen_calls.append(a), mock.MagicMock(pid=99))[1]):
            res_fb = fogg.evolve_send_to_t3(cfg, {"request": "Tweak spark", "heard": "Tweak spark"})
        self.assertTrue(res_fb["ok"])
        self.assertEqual(self.server.messages[-1]["state"], "done")
        self.assertIn("T3 Code unavailable · opened in foot", self.server.messages[-1]["text"])
        with open(res_fb["prompt_file"], encoding="utf-8") as f:
            written = f.read()
        self.assertIn("dev checkout only", written)
        self.assertNotIn("fogg announce", written)

        # 3) _which_with_user_bins finds coding CLIs in user bin dirs even when not on PATH.
        extra_bin = os.path.join(self.tmp.name, "user_bin")
        os.makedirs(extra_bin)
        fake_codex = os.path.join(extra_bin, "codex")
        with open(fake_codex, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n")
        os.chmod(fake_codex, stat.S_IRWXU)
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}), \
             mock.patch.object(fogg, "_EXTRA_USER_BIN_DIRS", (extra_bin,)):
            self.assertEqual(fogg._which_with_user_bins("codex"), fake_codex)

        # 4) perform(evolve): accurate spoken replies for closed T3, missing T3, and missing CLI.
        base_st = {
            "installed": False, "cli_installed": False, "cli_path": "",
            "app_installed": False, "app_path": "", "running": False,
            "can_omarchy_install": False, "install_command": [], "install_hint": "https://t3.codes",
            "open_command": [], "url": "https://t3.codes",
            "fallback_enabled": True, "fallback_terminal": "foot", "fallback_agent": "claude", "fallback_ready": True,
        }
        with mock.patch.object(fogg, "t3_code_status", return_value={**base_st, "installed": True, "cli_installed": True, "running": False}), \
             mock.patch.object(fogg, "evolve_enqueue") as m_enq:
            r_closed = fogg.perform(cfg, routes["evolve"], {"request": "Fix X", "reply": "Sending to T3 Code."}, "fix X")
        self.assertIn("T3 Code isn't running", r_closed["label"])
        self.assertIn("foot", r_closed["label"])
        m_enq.assert_called_once()

        with mock.patch.object(fogg, "t3_code_status", return_value=base_st), \
             mock.patch.object(fogg, "evolve_enqueue") as m_enq2:
            r_not3 = fogg.perform(cfg, routes["evolve"], {"request": "Fix X", "reply": "Sending to T3 Code."}, "fix X")
        self.assertEqual(r_not3["label"], "Opening that upgrade in foot.")
        m_enq2.assert_called_once()

        no_cli_st = {**base_st, "fallback_agent": "", "fallback_ready": False}
        with mock.patch.object(fogg, "t3_code_status", return_value=no_cli_st), \
             mock.patch.object(fogg, "evolve_enqueue") as m_enq3:
            r_nocli = fogg.perform(cfg, routes["evolve"], {"request": "Fix X"}, "fix X")
        self.assertTrue(r_nocli.get("evolve_unavailable"))
        self.assertIn("coding CLI", r_nocli["label"])
        m_enq3.assert_not_called()

        # 5) t3_code_status, format_t3_status_summary, and `fogg evolve on` warn when no coding CLI is found.
        with mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/foot" if n == "foot" else None), \
             mock.patch("os.path.isfile", return_value=False):
            st_nocli = fogg.t3_code_status(cfg)
            sum_nocli = fogg_ui.format_t3_status_summary(st_nocli)
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_evolve(cfg, ["on"])
        self.assertEqual(rc, 0)
        self.assertFalse(st_nocli["fallback_ready"])
        self.assertIn("coding CLI", sum_nocli["subtitle"])
        self.assertIn("neither T3 Code nor a coding CLI", buf.getvalue())

    def test_t3_ws_rpc_loopback_handles_handshake_push_frames_and_exits(self):
        import base64
        import hashlib
        import socket
        import struct
        import threading

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)
        received = []
        auth_seen = []

        def _send_unmasked(conn, opcode, data_bytes):
            hdr = bytearray([0x80 | opcode])
            n = len(data_bytes)
            if n < 126:
                hdr.append(n)
            elif n < 65536:
                hdr.append(126)
                hdr += struct.pack("!H", n)
            else:
                hdr.append(127)
                hdr += struct.pack("!Q", n)
            conn.sendall(bytes(hdr) + data_bytes)

        def _recv_masked(conn):
            def exact(n):
                out = bytearray()
                while len(out) < n:
                    chunk = conn.recv(n - len(out))
                    if not chunk:
                        raise EOFError
                    out.extend(chunk)
                return bytes(out)
            b1, b2 = exact(2)
            op = b1 & 0x0F
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", exact(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", exact(8))[0]
            mask = exact(4) if (b2 & 0x80) else b""
            payload = exact(ln)
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            return op, payload

        def _worker():
            conn, _ = srv.accept()
            try:
                raw = b""
                while b"\r\n\r\n" not in raw:
                    raw += conn.recv(4096)
                text = raw.decode("utf-8", errors="replace")
                ws_key = ""
                for line in text.splitlines():
                    if line.lower().startswith("sec-websocket-key:"):
                        ws_key = line.split(":", 1)[1].strip()
                    elif line.lower().startswith("authorization:"):
                        auth_seen.append(line.split(":", 1)[1].strip())
                accept = base64.b64encode(
                    hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                ).decode()
                conn.sendall((
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode())
                # Read 2 requests, send an interleaved ping + push frame, then 2 Exit frames.
                for _ in range(2):
                    op, pl = _recv_masked(conn)
                    self.assertEqual(op, 1)
                    received.append(json.loads(pl.decode()))
                _send_unmasked(conn, 0x9, b"hi")  # Ping
                pong_op, pong_pl = _recv_masked(conn)
                self.assertEqual(pong_op, 0xA)
                self.assertEqual(pong_pl, b"hi")
                _send_unmasked(conn, 0x1, json.dumps({"_tag": "Push", "event": "noop"}).encode())
                for req in received:
                    _send_unmasked(conn, 0x1, json.dumps({
                        "_tag": "Exit",
                        "requestId": req["id"],
                        "exit": {"_tag": "Success", "value": {"echo": req["tag"]}},
                    }).encode())
            finally:
                conn.close()
                srv.close()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        exits = fogg._t3_ws_rpc(
            f"http://127.0.0.1:{port}",
            "secret-tok",
            [
                ("orchestration.getThreadProjection", {"threadId": "t-1"}),
                ("orchestration.dispatchCommand", {"type": "thread.stop", "threadId": "t-1"}),
            ],
            timeout=5.0,
        )
        t.join(timeout=5.0)
        self.assertEqual(auth_seen, ["Bearer secret-tok"])
        self.assertEqual([e["value"]["echo"] for e in exits], [
            "orchestration.getThreadProjection",
            "orchestration.dispatchCommand",
        ])

    def test_evolve_cancel_clears_queued_first_stops_active_revokes_token_and_guards_race(self):
        cfg = {
            "self_improve": {
                "enabled": True,
                "repo": self.tmp.name,
                "t3_command": ["t3"],
                "thread_mode": "persistent",
            },
            "voice": {"enabled": False},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}],
        }
        fogg._evolve_save_thread({
            "thread_id": "mcp:thread-active",
            "title": "Fogg · Pause media",
            "link": "https://app.t3.codes/threads/x/mcp%3Athread-active",
            "repo": self.tmp.name,
            "turns": 1,
        })

        cli_calls = []
        ws_calls = []

        def fake_run(argv, **kwargs):
            cli_calls.append(list(argv))
            if argv[:3] == ["t3", "thread", "list"]:
                return mock.MagicMock(returncode=0, stdout=json.dumps([{
                    "threadId": "mcp:thread-active",
                    "title": "Fogg · Pause media",
                    "status": "running",
                    "creationSource": "mcp",
                    "parentThreadId": None,
                    "link": "https://app.t3.codes/threads/x/mcp%3Athread-active",
                }]), stderr="")
            if argv[:4] == ["t3", "auth", "session", "issue"]:
                return mock.MagicMock(returncode=0, stdout=json.dumps({
                    "sessionId": "sess-123", "token": "tok-xyz",
                }), stderr="")
            if argv[:4] == ["t3", "auth", "session", "revoke"]:
                return mock.MagicMock(returncode=0, stdout="", stderr="")
            return mock.MagicMock(returncode=0, stdout="{}", stderr="")

        def fake_ws(origin, token, requests, timeout=8.0):
            ws_calls.append((origin, token, requests))
            out = []
            for tag, payload in requests:
                if tag == "orchestration.getThreadProjection":
                    out.append({
                        "_tag": "Success",
                        "value": {
                            "runs": [
                                {"id": "run:active:1", "status": "running"},
                                {"id": "run:queued:2", "status": "queued"},
                                {"id": "run:queued:3", "status": "queued"},
                            ]
                        },
                    })
                else:
                    out.append({"_tag": "Success", "value": {"sequence": 1}})
            return out

        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "_t3_ws_rpc", side_effect=fake_ws), \
             mock.patch.object(fogg, "_t3_server_origin", return_value="http://127.0.0.1:3773"):
            res = fogg.evolve_cancel(cfg)

        self.assertTrue(res["ok"])
        self.assertTrue(res["cancelled"])
        self.assertEqual(res["active_stopped"], 1)
        self.assertEqual(res["queued_cancelled"], 2)
        self.assertIn("2 queued messages", res["message"])
        # Verify queued-run.cancel commands are dispatched BEFORE thread.stop!
        dispatch_batch = ws_calls[1][2]
        dispatch_types = [p["type"] for _, p in dispatch_batch]
        self.assertEqual(dispatch_types, ["queued-run.cancel", "queued-run.cancel", "thread.stop"])
        self.assertEqual([p["runId"] for _, p in dispatch_batch[:2]], ["run:queued:2", "run:queued:3"])
        # Verify temporary session token was revoked.
        self.assertIn(["t3", "auth", "session", "revoke", "sess-123"], cli_calls)
        # Verify evolve.jsonl recorded the cancel.
        with open(fogg.evolve_log_path(), encoding="utf-8") as f:
            last_ev = json.loads(f.readlines()[-1])
        self.assertEqual(last_ev["action"], "cancel")
        self.assertEqual(last_ev["queued_cancelled"], 2)

        # Race protection: a stale payload queued before evolve_cancel must be skipped by evolve_send_to_t3.
        cancel_ts = fogg._evolve_cancel_at_ms()
        with mock.patch("subprocess.run", side_effect=AssertionError("stale send should not invoke t3")):
            skipped = fogg.evolve_send_to_t3(cfg, {
                "request": "Stale request", "heard": "Stale", "queued_at_ms": cancel_ts - 10,
            })
        self.assertTrue(skipped["ok"])
        self.assertTrue(skipped["skipped"])

    def test_evolve_cancel_idle_and_voice_cancel_guardrail_and_cli(self):
        cfg = {
            "self_improve": {
                "enabled": True,
                "repo": self.tmp.name,
                "t3_command": ["t3"],
                "thread_mode": "persistent",
            },
            "voice": {"enabled": False},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "t"}}],
        }
        routes = fogg.routes_of(cfg)

        # Guardrail catches accidental LLM cancel-as-request (never queues via evolve_enqueue!)
        self.assertTrue(fogg._is_evolve_cancel_intent(
            "Yes.",
            "Cancel the previous task about pausing media when the user talks to Fogg: stop work on it.",
        ))
        self.assertTrue(fogg._is_evolve_cancel_intent("stop it", "Stop the running T3 Code upgrade"))
        # Legitimate feature requests mentioning cancel/stop must NOT be misclassified.
        self.assertFalse(fogg._is_evolve_cancel_intent(
            "Add a cancel button", "Add a cancel command to stop running T3 Code tasks",
        ))
        self.assertFalse(fogg._is_evolve_cancel_intent(
            "Fix cancellation", "Fix T3 Code cancellation so it interrupts the active turn",
        ))
        self.assertFalse(fogg._is_evolve_cancel_intent(
            "Stop showing mute button", "Do not show the unmute button after muting voice",
        ))

        # 1) Explicit voice op='cancel' calls evolve_cancel directly and never evolve_enqueue.
        with mock.patch.object(fogg, "evolve_cancel", return_value={
            "ok": True, "cancelled": True, "active_stopped": 1, "queued_cancelled": 0,
            "threads": [{"thread_id": "mcp:t1"}], "message": "Stopped the running T3 Code upgrade.",
        }) as m_cancel, mock.patch.object(fogg, "evolve_enqueue") as m_enq:
            res = fogg.perform(cfg, routes["evolve"], {"op": "cancel"}, "Cancel that upgrade")
        m_cancel.assert_called_once_with(cfg, cancel_all=False)
        m_enq.assert_not_called()
        self.assertEqual(res["label"], "Stopped the running T3 Code upgrade.")
        self.assertEqual(res["evolve_op"], "cancel")

        # 2) Omitted op with cancel-the-previous-task request is intercepted by guardrail!
        with mock.patch.object(fogg, "evolve_cancel", return_value={
            "ok": True, "cancelled": True, "active_stopped": 1, "queued_cancelled": 1,
            "threads": [{"thread_id": "mcp:t1"}], "message": "Stopped the T3 Code upgrade and cleared 1 queued message.",
        }) as m_cancel2, mock.patch.object(fogg, "evolve_enqueue") as m_enq2:
            res2 = fogg.perform(cfg, routes["evolve"], {
                "request": "Cancel the previous task about pausing media when the user talks to Fogg.",
                "reply": "Cancelling that upgrade.",
                "new_thread": "no",
            }, "Yes.")
        m_cancel2.assert_called_once_with(cfg, cancel_all=False)
        m_enq2.assert_not_called()
        self.assertEqual(res2["label"], "Stopped the T3 Code upgrade and cleared 1 queued message.")

        # 3) Voice op='status' reports live T3 Code thread status.
        with mock.patch.object(fogg, "evolve_thread_status", return_value={
            "thread_id": "mcp:t1", "title": "Fogg · Fix subtitles", "status": "running",
            "active": True, "active_count": 1, "active_threads": [],
        }):
            res3 = fogg.perform(cfg, routes["evolve"], {"op": "status"}, "Is T3 Code still running?")
        self.assertIn("Fogg · Fix subtitles", res3["label"])

        # 4) Idle thread reports already finished cleanly without calling thread.stop.
        fogg._evolve_save_thread({"thread_id": "mcp:done-1", "title": "Fogg · Done", "repo": self.tmp.name})
        ws_idle_calls = []

        def fake_run_idle(argv, **kwargs):
            if argv[:3] == ["t3", "thread", "list"]:
                return mock.MagicMock(returncode=0, stdout=json.dumps([{
                    "threadId": "mcp:done-1", "title": "Fogg · Done", "status": "completed",
                    "creationSource": "mcp", "parentThreadId": None,
                }]), stderr="")
            if argv[:4] == ["t3", "auth", "session", "issue"]:
                return mock.MagicMock(returncode=0, stdout=json.dumps({"sessionId": "s2", "token": "t2"}), stderr="")
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        def fake_ws_idle(origin, token, requests, timeout=8.0):
            ws_idle_calls.append(requests)
            return [{"_tag": "Success", "value": {"runs": [{"id": "r1", "status": "completed"}]}}]

        with mock.patch("subprocess.run", side_effect=fake_run_idle), \
             mock.patch.object(fogg, "_t3_ws_rpc", side_effect=fake_ws_idle):
            idle_res = fogg.evolve_cancel(cfg)
        self.assertTrue(idle_res["ok"])
        self.assertFalse(idle_res["cancelled"])
        self.assertEqual(len(ws_idle_calls), 1)  # Only projection check; no thread.stop dispatched
        self.assertIn("already finished", idle_res["message"])

        # 5) CLI `fogg evolve cancel --all` dispatches with cancel_all=True.
        with mock.patch.object(fogg, "evolve_cancel", return_value={
            "ok": True, "cancelled": True, "active_stopped": 2, "queued_cancelled": 0,
            "threads": [], "message": "Stopped 2 running T3 Code upgrades.",
        }) as m_cli_cancel:
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_evolve(cfg, ["cancel", "--all"])
        self.assertEqual(rc, 0)
        m_cli_cancel.assert_called_once_with(cfg, thread_id="", cancel_all=True)
        self.assertIn("Stopped 2 running T3 Code upgrades.", buf.getvalue())

    def test_t3_code_status_recommendation_and_ui_helpers(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui as fogg_ui
        from ui import onboarding as ui_onb

        cfg = {"self_improve": {"enabled": False, "repo": self.tmp.name, "t3_command": ["t3"], "fallback": "terminal"}}
        # Missing T3 Code on Omarchy with Foot + Claude available.
        with mock.patch("shutil.which", side_effect=lambda n: {
            "omarchy-pkg-add": "/usr/share/omarchy/bin/omarchy-pkg-add",
            "foot": "/usr/bin/foot",
            "claude": "/usr/bin/claude",
        }.get(n)), mock.patch("os.path.isfile", return_value=False):
            st_missing = fogg.t3_code_status(cfg)
            rec = fogg.t3_code_recommendation(cfg, status=st_missing)
            kind, argv = fogg_ui.build_t3_action_argv(st_missing)
            summary = fogg_ui.format_t3_status_summary(st_missing)

        self.assertFalse(st_missing["installed"])
        self.assertEqual(st_missing["install_command"], ["omarchy-pkg-add", "t3code-bin"])
        self.assertEqual(st_missing["fallback_terminal"], "foot")
        self.assertEqual(st_missing["fallback_agent"], "claude")
        self.assertIn("T3 Code", rec["headline"])
        self.assertIn("foot + claude", rec["fallback_note"])
        self.assertEqual(len(rec["benefits"]), 4)
        self.assertEqual(kind, "install")
        self.assertEqual(argv[0], "/usr/bin/foot")
        self.assertIn("omarchy-pkg-add t3code-bin", argv[-1])
        self.assertEqual(summary["action_label"], "Install T3 Code")

        # Installed T3 Code -> action opens T3 Code directly.
        with mock.patch("shutil.which", side_effect=lambda n: {
            "t3": "/usr/bin/t3",
            "foot": "/usr/bin/foot",
            "claude": "/usr/bin/claude",
        }.get(n)):
            st_ok = fogg.t3_code_status(cfg)
            kind_ok, argv_ok = fogg_ui.build_t3_action_argv(st_ok)
            sum_ok = fogg_ui.format_t3_status_summary(st_ok)

        self.assertTrue(st_ok["installed"])
        self.assertEqual(kind_ok, "open")
        self.assertEqual(argv_ok, ["/usr/bin/t3", "app", self.tmp.name])
        self.assertEqual(sum_ok["action_label"], "Open T3 Code")


class TestLogInspectionAndVoiceHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_open_command_uses_full_path_for_spaced_desktop_filenames(self):
        with mock.patch("subprocess.run", return_value=mock.MagicMock(stdout="[]")):
            normal = fogg.open_command({"id": "chromium.desktop", "path": "/usr/share/applications/chromium.desktop", "wmclass": "chromium"})
            spaced = fogg.open_command({"id": "Sample Game Classic.desktop", "path": "/home/user/.local/share/applications/Sample Game Classic.desktop", "wmclass": ""})
        self.assertEqual(normal, ["uwsm-app", "--", "chromium.desktop"])
        self.assertEqual(spaced, ["uwsm-app", "--", "/home/user/.local/share/applications/Sample Game Classic.desktop"])

    def test_since_normalization_redaction_and_spoken_cleanup(self):
        self.assertEqual(fogg._normalize_since("15m"), "15 minutes ago")
        self.assertEqual(fogg._normalize_since("2 hours"), "2 hours ago")
        self.assertEqual(fogg._normalize_since("today"), "today")
        # Flag injection starting with '-' falls back safely.
        self.assertEqual(fogg._normalize_since("--exec=evil", default="30m"), "30 minutes ago")

        dirty = "Authorization: Bearer supersecret1234567890 api_key=my_secret_key_99 sk-abcdefghijklmnop1234"
        redacted = fogg._redact_log_text(dirty)
        self.assertNotIn("supersecret", redacted)
        self.assertNotIn("my_secret_key_99", redacted)
        self.assertNotIn("sk-abcdefghijklmnop1234", redacted)
        self.assertIn("[REDACTED]", redacted)

        cleaned = fogg._clean_spoken_text("Here is **bold** and `code`:\n- item one\n- item two")
        self.assertNotIn("**", cleaned)
        self.assertNotIn("`", cleaned)
        self.assertIn("bold", cleaned)
        self.assertIn("item one", cleaned)

    def test_compact_journal_output_trims_coredumps_and_ufw_noise(self):
        lines = [
            "2026-11-30T20:00:00+00:00 desktop kernel: [UFW BLOCK] SRC=192.0.2.1",
            "2026-11-30T20:01:00+00:00 desktop systemd-coredump[123]: Process 999 (samplegame) dumped core.",
            *[f"                                          #{i} 0x0000 frame_{i}" for i in range(20)],
            "2026-11-30T20:02:00+00:00 desktop kernel: [UFW BLOCK] SRC=192.0.2.2",
        ]
        comp = fogg._compact_journal_output("\n".join(lines), max_lines=50, drop_ufw=True)
        self.assertNotIn("[UFW BLOCK]", comp)
        self.assertIn("Process 999 (samplegame) dumped core.", comp)
        self.assertIn("#0 0x0000 frame_0", comp)
        self.assertIn("continuation lines omitted", comp)
        self.assertNotIn("frame_19", comp)

    def test_steam_app_matching_and_log_collection_with_budget(self):
        steam_dir = os.path.join(self.tmp.name, "Steam")
        sa_dir = os.path.join(steam_dir, "steamapps")
        logs_dir = os.path.join(steam_dir, "logs")
        os.makedirs(sa_dir)
        os.makedirs(logs_dir)
        with open(os.path.join(sa_dir, "appmanifest_12345.acf"), "w", encoding="utf-8") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"12345"\n\t"name"\t\t"Sample Game Classic"\n}\n')
        with open(os.path.join(logs_dir, "compat_log.txt"), "w", encoding="utf-8") as f:
            f.write("[2026-11-30 19:57:21] StartSession: appID 12345 Proton Experimental\n")
        with open(os.path.join(logs_dir, "gameprocess_log.txt"), "w", encoding="utf-8") as f:
            f.write("[2026-11-30 19:57:42] AppID 12345 no longer tracking PID 1001, exit code -1\n")

        matched = fogg._match_steam_apps("Sample Game", steam_dir)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["appid"], "12345")

        cfg = {"logs": {"steam_dir": steam_dir, "max_chars": 2500}}
        with mock.patch.object(fogg, "_run_journalctl", return_value=("", "", 0)):
            sources = fogg._infer_log_sources("auto", query="Sample Game", question_text="why didn't Sample Game launch?", cfg=cfg)
            self.assertEqual(sources, ["steam", "journal"])
            bundle = fogg.collect_logs(cfg, source="steam", query="Sample Game", since="30m")
        self.assertIn("AppID 12345 = Sample Game Classic", bundle["text"])
        self.assertIn("Proton Experimental", bundle["text"])
        self.assertIn("exit code -1", bundle["text"])
        self.assertLessEqual(len(bundle["text"]), 2500)

    def test_fogg_logs_collection_and_text_sentence_stream(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"time": "2026-11-30 20:44:12", "heard": "Sample Game",
                                "did": [{"route": "open_app", "args": {"name": "Sample Game Classic"}, "error": "uwsm-app failed"}]}) + "\n")
        with open(os.path.join(self.state_dir, "commands.log"), "w", encoding="utf-8") as f:
            f.write('Error: Invalid Desktop Entry ID "Sample Game Classic.desktop"\n')

        with mock.patch.object(fogg, "_run_journalctl", return_value=("2026-11-30T20:44:12+00:00 desktop fogg-voice: ready", "", 0)):
            bundle = fogg.collect_logs({}, source="fogg", query="Sample Game")
        self.assertIn("uwsm-app failed", bundle["text"])
        self.assertIn("Invalid Desktop Entry ID", bundle["text"])

        ts = fogg.TextSentenceStream()
        got = []
        for ch in "Sample Game failed to launch. The desktop ID had spaces.":
            got.extend(ts.feed(ch))
        got.extend(ts.finish())
        self.assertEqual([s.strip() for s in got], ["Sample Game failed to launch.", "The desktop ID had spaces."])

    def test_handle_logs_route_records_answer_for_followup_memory(self):
        cfg = {
            "voice": {"enabled": False},
            "conversation": {"memory_s": 180, "turns": 4},
            "route": [
                {"name": "logs", "action": "logs", "args": {
                    "source": {"map": {"auto": "auto", "steam": "steam", "fogg": "fogg"}, "optional": True},
                    "query": {"description": "keyword", "optional": True},
                    "since": {"description": "window", "optional": True},
                    "question": {"description": "question", "optional": True},
                }},
            ],
        }
        fake_bundle = {"sources": ["fogg"], "since": "1 hour ago", "query": "Sample Game",
                       "text": "=== fogg commands.log ===\nInvalid Desktop Entry ID", "sections": [], "empty": False}
        with mock.patch.object(fogg, "decide", return_value=([("logs", {"source": "fogg", "query": "Sample Game"})], {"model_ms": 50})), \
             mock.patch.object(fogg, "collect_logs", return_value=fake_bundle), \
             mock.patch.object(fogg, "ask_text", return_value=("uwsm-app rejected the Sample Game desktop file because its name has spaces.", {})):
            event = fogg.handle(cfg, "check why Sample Game failed", window={"class": "foot", "title": "~"})
        self.assertEqual(event["did"][0]["route"], "logs")
        self.assertIn("spaces", event["did"][0]["answer"])
        self.assertEqual(self.server.messages[-1]["state"], "done")
        self.assertIn("spaces", self.server.messages[-1]["text"])
        # Follow-up memory remembers what fogg answered from the logs.
        mem = fogg.recent_exchanges(cfg)
        self.assertIn("uwsm-app rejected the Sample Game desktop file", mem)

    def test_harness_claude_streams_progress_resumes_session_and_handles_barge_in(self):
        import sys
        # Fake Claude Code CLI emitting init, tool_use, and result stream-json lines.
        fake_claude = (
            "import json, sys, time\n"
            "args = sys.argv[1:]\n"
            "prompt = json.loads(sys.stdin.readline())['message']['content'] if '--input-format' in args else args[-1]\n"
            "resumed = '--resume' in args\n"
            "sid = args[args.index('--resume') + 1] if resumed else 'sess-abc-123'\n"
            "if sid == 'stale-sid':\n"
            "    print(json.dumps({'type':'result','subtype':'error','is_error':True,'result':'session not found'}), flush=True)\n"
            "    sys.exit(0)\n"
            "if 'SLEEP_TEST' in prompt:\n"
            "    print(json.dumps({'type':'system','subtype':'init','session_id':sid}), flush=True)\n"
            "    time.sleep(30)\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':sid}), flush=True)\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash','input':{'command':'df -h','description':'Checking disk space'}}]}}), flush=True)\n"
            "reply = 'Follow-up confirmed.' if resumed else 'You have 120 gigabytes free on root.'\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':reply,'session_id':sid,'num_turns':2}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 15, "session_ttl_s": 600},
            "voice": {"enabled": False},
            "route": [{"name": "harness", "action": "harness", "args": {"task": "task", "new_session": {"map": {"yes": "yes", "no": "no"}, "optional": True}}}],
        }
        progress = []
        res1 = fogg.harness_run(cfg, "check my disk space", on_progress=progress.append)
        self.assertEqual(res1["answer"], "You have 120 gigabytes free on root.")
        self.assertEqual(res1["session_id"], "sess-abc-123")
        self.assertEqual(progress, ["Checking disk space"])

        # Second turn automatically resumes sess-abc-123.
        res2 = fogg.harness_run(cfg, "and check home too")
        self.assertEqual(res2["answer"], "Follow-up confirmed.")

        # Stale saved session falls back cleanly to a fresh session.
        fogg._harness_save_session("stale-sid", self.tmp.name)
        res3 = fogg.harness_run(cfg, "retry fresh")
        self.assertEqual(res3["answer"], "You have 120 gigabytes free on root.")
        self.assertEqual(res3["session_id"], "sess-abc-123")

        # TalkedOn interrupts an in-flight harness process cleanly.
        t0 = time.monotonic()
        with self.assertRaises(fogg.TalkedOn):
            fogg.harness_run(cfg, "SLEEP_TEST", stop=lambda: time.monotonic() - t0 > 0.15)
        self.assertLess(time.monotonic() - t0, 2.5)

        # System prompt respects confirm_destructive toggle.
        self.assertIn("confirmation required", fogg._harness_system_prompt({"harness": {"confirm_destructive": True}}))
        self.assertNotIn("confirmation required", fogg._harness_system_prompt({"harness": {"confirm_destructive": False}}))

    def test_harness_openai_tool_loop_and_cli(self):
        import http.server
        step_replies = iter([
            json.dumps({"tool": "shell", "args": {"command": "echo hello-from-shell"}}),
            json.dumps({"answer": "The shell printed hello from shell."}),
        ])
        seen_messages = []

        class FakeOpenAI(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8"))
                seen_messages.append(body["messages"])
                content = next(step_replies)
                out = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cfg = {
                "model": {"provider": "openai", "openai": {"endpoint": f"http://127.0.0.1:{port}/v1", "model": "test"}},
                "harness": {"enabled": True, "cwd": self.tmp.name, "max_steps": 4},
            }
            res = fogg.harness_run(cfg, "run echo")
            self.assertEqual(res["answer"], "The shell printed hello from shell.")
            self.assertEqual(len(seen_messages), 2)
            self.assertIn("hello-from-shell", seen_messages[1][-1]["content"])

            buf = io.StringIO()
            with mock.patch("sys.stdout", new=buf):
                self.assertEqual(fogg.cmd_harness(cfg, ["status"]), 0)
                self.assertEqual(fogg.cmd_harness(cfg, ["run", "-n", "check", "files"]), 0)
                self.assertEqual(fogg.cmd_harness(cfg, ["log"]), 0)
                self.assertEqual(fogg.cmd_harness(cfg, ["reset"]), 0)
            out_txt = buf.getvalue()
            self.assertIn("Voice harness: on", out_txt)
            self.assertIn("Would run voice harness", out_txt)
            self.assertIn("Cleared saved voice harness session", out_txt)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_harness_claude_env_caps_bash_timeouts_and_unshadows_grep(self):
        # Default 120s harness caps Bash timeouts well below harness timeout and un-shadows grep.
        with mock.patch.dict(os.environ, {"BASH_DEFAULT_TIMEOUT_MS": "120000", "BASH_MAX_TIMEOUT_MS": "600000"}, clear=False):
            os.environ.pop("CLAUDE_ENV_FILE", None)
            env = fogg._harness_claude_env(120)
        self.assertEqual(env["BASH_DEFAULT_TIMEOUT_MS"], "25000")
        self.assertEqual(env["BASH_MAX_TIMEOUT_MS"], "60000")
        env_file = env.get("CLAUDE_ENV_FILE")
        self.assertTrue(env_file and os.path.isfile(env_file))
        with open(env_file, encoding="utf-8") as f:
            script = f.read()
        self.assertIn("unset -f grep", script)

        # Smaller caller-provided Bash timeouts and an existing CLAUDE_ENV_FILE are preserved.
        prev_env = os.path.join(self.tmp.name, "prev_env.sh")
        with open(prev_env, "w", encoding="utf-8") as f:
            f.write("export FOO=bar\n")
        with mock.patch.dict(os.environ, {"BASH_DEFAULT_TIMEOUT_MS": "15000", "CLAUDE_ENV_FILE": prev_env}, clear=False):
            env2 = fogg._harness_claude_env(120)
        self.assertEqual(env2["BASH_DEFAULT_TIMEOUT_MS"], "15000")
        with open(env2["CLAUDE_ENV_FILE"], encoding="utf-8") as f:
            script2 = f.read()
        self.assertIn(prev_env, script2)
        self.assertIn("unset -f grep", script2)

        # Prompt explicitly guides Claude away from backtracking regexes on huge/binary files.
        self.assertIn("asar", fogg.HARNESS_BASE_PROMPT)

    def test_iter_stream_json_idle_timeout_vs_active_progress_and_wait_heartbeat(self):
        import subprocess
        import sys

        # Active stream events reset idle_timeout so a lively process finishes past idle_timeout.
        active_script = (
            "import json, time\n"
            "for i in range(4):\n"
            "    time.sleep(0.15)\n"
            "    print(json.dumps({'type': 'tick', 'i': i}), flush=True)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", active_script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            events = list(fogg._iter_stream_json(proc, timeout=3.0, idle_timeout=0.4, poll_s=0.05))
            self.assertEqual([e["i"] for e in events], [0, 1, 2, 3])
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()

        # A silent/wedged process triggers idle_timeout early and invokes on_wait heartbeats while waiting.
        stall_script = (
            "import json, time\n"
            "print(json.dumps({'type': 'start'}), flush=True)\n"
            "time.sleep(5)\n"
        )
        waits = []
        proc2 = subprocess.Popen([sys.executable, "-c", stall_script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            with self.assertRaises(TimeoutError) as ctx:
                list(fogg._iter_stream_json(
                    proc2, timeout=5.0, idle_timeout=0.35, idle_timeout_msg="stalled cleanly",
                    poll_s=0.05, on_wait=lambda tot, idle: waits.append((tot, idle)), wait_interval_s=0.1,
                ))
            self.assertIn("stalled cleanly", str(ctx.exception))
            self.assertGreaterEqual(len(waits), 2)
        finally:
            proc2.kill()
            proc2.wait()
            proc2.stdout.close()

    def test_harness_intermediate_narration_resets_stream_before_final_answer(self):
        import sys

        # Simulate Claude emitting intermediate progress narration before calling another tool,
        # then emitting the real final answer: on_reset must fire so narration isn't glued onto the answer.
        fake_claude = (
            "import json, os\n"
            "assert int(os.environ.get('BASH_DEFAULT_TIMEOUT_MS', '0')) <= 25000\n"
            "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
            "'delta': {'type': 'text_delta', 'text': 'Checking T3 Code settings.'}}}), flush=True)\n"
            "print(json.dumps({'type': 'assistant', 'message': {'content': ["
            "{'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'echo ok', 'description': 'Checking keybindings'}}]}}), flush=True)\n"
            "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
            "'delta': {'type': 'text_delta', 'text': 'T3 Code has no archive shortcut.'}}}), flush=True)\n"
            "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
            "'result': 'T3 Code has no archive shortcut.', 'session_id': 's-reset', 'num_turns': 2}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 15, "session_ttl_s": 0},
            "voice": {"enabled": False},
        }
        ts = fogg.TextSentenceStream(stream_clauses=True)
        resets = []
        res = fogg.harness_run(
            cfg,
            "check archive shortcut",
            on_delta=ts.feed,
            on_reset=lambda: (resets.append(ts.text), ts.reset()),
        )
        self.assertEqual(res["answer"], "T3 Code has no archive shortcut.")
        self.assertEqual(resets, ["Checking T3 Code settings."])
        self.assertEqual(ts.text, "T3 Code has no archive shortcut.")

        # Timeout error message does not double the "Voice harness" prefix.
        stall_claude = "import time; time.sleep(5)"
        cfg_slow = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", stall_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 10, "session_ttl_s": 0},
            "voice": {"enabled": False},
        }
        with mock.patch.object(fogg, "harness_settings", return_value={
            **fogg.harness_settings(cfg_slow), "timeout_s": 0.3,
        }):
            with self.assertRaises(fogg.Problem) as err:
                fogg.harness_run(cfg_slow, "hang forever")
        self.assertNotIn("Voice harness failed: Voice harness", str(err.exception))
        self.assertIn("timed out", str(err.exception).lower())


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
        self.assertEqual(ui_settings.format_services_summary(True, True, False, True), "Voice · Whisper · Overlay running")
        self.assertEqual(ui_settings.format_services_summary(True, True, True, True), "All 4 services running")
        self.assertEqual(ui_settings.format_services_summary(False, False, False, False), "No background services running")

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


class TestScreenVision(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", lambda *a, **kw: None),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_vision_settings_geometry_clamping_and_scale(self):
        vs = fogg.vision_settings({})
        self.assertTrue(vs["enabled"])
        self.assertEqual(vs["default_scope"], "window")
        self.assertEqual(vs["format"], "jpeg")
        self.assertEqual(vs["quality"], 80)
        self.assertEqual(vs["max_dim"], 1568)

        self.assertEqual(fogg._normalize_vision_scope("focused"), "window")
        self.assertEqual(fogg._normalize_vision_scope("monitor"), "screen")
        self.assertEqual(fogg._normalize_vision_scope("desktop"), "all")
        self.assertEqual(fogg._normalize_vision_scope("", "screen"), "screen")

        # Scaled & rotated Hyprland monitors.
        mon0 = {"id": 0, "name": "HDMI-A-1", "width": 3840, "height": 2160,
                "x": 0, "y": 0, "scale": 1.6, "transform": 0, "focused": True}
        mon1 = {"id": 1, "name": "DP-1", "width": 2560, "height": 1440,
                "x": 2400, "y": 0, "scale": 1.0, "transform": 1, "focused": False}
        self.assertEqual(fogg._monitor_logical_rect(mon0), (0, 0, 2400, 1350, 1.6))
        self.assertEqual(fogg._monitor_logical_rect(mon1), (2400, 0, 1440, 2560, 1.0))

        # Floating window partially off-screen gets clamped to its monitor.
        clamped = fogg._clamp_rect_to_monitors(-40, 100, 1000, 700, [mon0, mon1], monitor_id=0)
        self.assertEqual(clamped, (0, 100, 960, 700, 1.6))
        # Completely off-screen window returns None.
        self.assertIsNone(fogg._clamp_rect_to_monitors(9000, 9000, 400, 300, [mon0]))

        # Small window skips downscaling; large 4K output downscales cleanly to max_dim.
        self.assertIsNone(fogg._vision_scale_factor(800, 1.6, 1568))
        self.assertAlmostEqual(fogg._vision_scale_factor(2400, 1.6, 1568), 0.653, places=3)

    def test_capture_screen_window_fallback_and_out_path(self):
        mon0 = {"id": 0, "name": "HDMI-A-1", "width": 3840, "height": 2160,
                "x": 0, "y": 0, "scale": 1.6, "transform": 0, "focused": True}
        win = {"class": "chromium", "title": "Docs", "address": "0x123",
               "at": [100, 120], "size": [1200, 800], "monitor": 0}
        seen_argvs = []

        def fake_run(argv, capture_output=False, timeout=None, **kw):
            seen_argvs.append(list(argv))
            res = mock.Mock(returncode=0, stdout=b"\xff\xd8\xffFAKEJPG", stderr=b"")
            if argv[-1] != "-":
                with open(argv[-1], "wb") as f:
                    f.write(b"\xff\xd8\xffFILEJPG")
                res.stdout = b""
            return res

        with mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "_hypr_active_window", return_value=win), \
             mock.patch.object(fogg, "_hypr_monitors", return_value=[mon0]), \
             mock.patch("subprocess.run", side_effect=fake_run):
            cap = fogg.capture_screen({}, scope="window")
        self.assertEqual(cap["scope"], "window")
        self.assertEqual(cap["media_type"], "image/jpeg")
        self.assertEqual(cap["data"], b"\xff\xd8\xffFAKEJPG")
        self.assertIn("-g", seen_argvs[0])
        self.assertIn("100,120 1200x800", seen_argvs[0])
        self.assertEqual(seen_argvs[0][-1], "-")

        # If grim -g fails on window, capture_screen falls back to focused monitor (-o).
        calls = []

        def fail_window_then_ok(argv, **kw):
            calls.append(list(argv))
            if "-g" in argv:
                return mock.Mock(returncode=1, stdout=b"", stderr=b"region outside output")
            return mock.Mock(returncode=0, stdout=b"\xff\xd8\xffMON", stderr=b"")

        with mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "_hypr_active_window", return_value=win), \
             mock.patch.object(fogg, "_hypr_monitors", return_value=[mon0]), \
             mock.patch("subprocess.run", side_effect=fail_window_then_ok):
            cap2 = fogg.capture_screen({}, scope="window")
        self.assertEqual(cap2["scope"], "screen")
        self.assertEqual(cap2["data"], b"\xff\xd8\xffMON")
        self.assertEqual(len(calls), 2)
        self.assertIn("-o", calls[1])
        self.assertIn("HDMI-A-1", calls[1])

        # Saving to out_path writes the file and returns its path.
        out_file = os.path.join(self.tmp.name, "shot.jpg")
        with mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "_hypr_active_window", return_value={}), \
             mock.patch.object(fogg, "_hypr_monitors", return_value=[mon0]), \
             mock.patch("subprocess.run", side_effect=fake_run):
            cap3 = fogg.capture_screen({}, scope="all", out_path=out_file)
        self.assertEqual(cap3["scope"], "all")
        self.assertEqual(cap3["path"], out_file)
        self.assertEqual(cap3["data"], b"\xff\xd8\xffFILEJPG")

        # Missing grim raises a clean Problem.
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(fogg.Problem):
                fogg.capture_screen({})

    def test_claude_and_openai_multimodal_image_payloads(self):
        import base64

        # 1) Claude stream-json sends base64 image block before text block.
        script = os.path.join(self.tmp.name, "fake_claude_vision.py")
        captured_in = os.path.join(self.tmp.name, "claude_in.json")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "line = sys.stdin.readline()\n"
                f"open({captured_in!r}, 'w', encoding='utf-8').write(line)\n"
                "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
                "'delta': {'type': 'text_delta', 'text': 'It shows a build error.'}}}), flush=True)\n"
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "'result': 'It shows a build error.', 'usage': {'input_tokens': 120, 'output_tokens': 6}}), flush=True)\n"
            )
        os.chmod(script, 0o755)
        cfg_claude = {
            "model": {"provider": "claude", "timeout_s": 10,
                      "claude": {"command": [script], "model": "opus", "effort": "low"}},
            "vision": {"enabled": True, "effort": "low"},
        }
        deltas = []
        cap = {"data": b"IMG_BYTES", "media_type": "image/jpeg", "scope": "window",
               "window": {"class": "foot", "title": "build"}}
        ans, _ = fogg.ask_vision(cfg_claude, cap, heard="what is this error?", on_delta=deltas.append)
        self.assertEqual(ans, "It shows a build error.")
        self.assertEqual("".join(deltas), "It shows a build error.")
        with open(captured_in, encoding="utf-8") as f:
            sent = json.loads(f.read())
        blocks = sent["message"]["content"]
        self.assertEqual(blocks[0]["type"], "image")
        self.assertEqual(blocks[0]["source"]["media_type"], "image/jpeg")
        self.assertEqual(blocks[0]["source"]["data"], base64.b64encode(b"IMG_BYTES").decode("ascii"))
        self.assertEqual(blocks[1]["type"], "text")
        self.assertIn("what is this error?", blocks[1]["text"])

        # 2) OpenAI-compatible provider sends image_url data URI in messages.
        posted = {}

        class FakeResp:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": "A terminal showing a syntax error."}}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 8},
                }).encode()

        def fake_urlopen(req, timeout=None):
            posted["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp()

        cfg_oai = {
            "model": {"provider": "openai", "openai": {"endpoint": "http://127.0.0.1:8080/v1", "model": "gpt-4o"}},
            "vision": {"enabled": True},
        }
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans2, _ = fogg.ask_vision(cfg_oai, cap, heard="what is this?")
        self.assertEqual(ans2, "A terminal showing a syntax error.")
        user_content = posted["body"]["messages"][1]["content"]
        self.assertIsInstance(user_content, list)
        self.assertEqual(user_content[0]["type"], "text")
        self.assertEqual(user_content[1]["type"], "image_url")
        expected_uri = "data:image/jpeg;base64," + base64.b64encode(b"IMG_BYTES").decode("ascii")
        self.assertEqual(user_content[1]["image_url"]["url"], expected_uri)

    def test_handle_vision_route_records_followup_memory_dry_and_cli(self):
        cfg = {
            "voice": {"enabled": False},
            "vision": {"enabled": True, "default_scope": "window"},
            "route": [
                {"name": "vision", "action": "vision", "args": {
                    "scope": {"map": {"window": "window", "screen": "screen", "all": "all"}, "optional": True},
                    "question": {"optional": True},
                }},
            ],
        }
        fake_cap = {
            "data": b"\xff\xd8\xffTEST",
            "media_type": "image/jpeg",
            "format": "jpeg",
            "scope": "window",
            "window": {"class": "chromium", "title": "Chart"},
            "output": "HDMI-A-1",
            "geometry": "10,10 800x600",
            "bytes": 8,
            "capture_ms": 42,
            "path": "",
        }
        with mock.patch.object(fogg, "decide", return_value=([("vision", {"scope": "window", "question": "what is this error"})], {"model_ms": 40})), \
             mock.patch.object(fogg, "capture_screen", return_value=fake_cap) as m_cap, \
             mock.patch.object(fogg, "ask_vision", return_value=("Missing semicolon on line 12.", {})):
            event = fogg.handle(cfg, "what is this error", window={"class": "chromium", "title": "Chart"})
        m_cap.assert_called_once()
        self.assertEqual(event["did"][0]["route"], "vision")
        self.assertEqual(event["did"][0]["answer"], "Missing semicolon on line 12.")
        self.assertEqual(event["did"][0]["vision_scope"], "window")
        self.assertEqual(event["did"][0]["vision_ms"], 42)
        self.assertIn("Missing semicolon on line 12.", fogg.recent_exchanges(cfg))

        # Dry run never calls capture_screen.
        with mock.patch.object(fogg, "capture_screen") as m_cap_dry:
            res_dry = fogg.perform(cfg, cfg["route"][0], {"scope": "screen", "question": "what's here"},
                                   "what's here", dry=True)
        m_cap_dry.assert_not_called()
        self.assertIn("Would look at screen", res_dry["label"])

        # Disabled vision raises Problem.
        with self.assertRaises(fogg.Problem):
            fogg.perform({"vision": {"enabled": False}}, cfg["route"][0], {}, "what's this")

        # OpenAI harness `see_screen` tool uses capture_screen + ask_vision.
        with mock.patch.object(fogg, "capture_screen", return_value=fake_cap), \
             mock.patch.object(fogg, "ask_vision", return_value=("Terminal shows 404.", {})):
            tool_out = fogg._harness_openai_exec_tool(cfg, "see_screen", {"scope": "window", "question": "check"}, self.tmp.name)
        self.assertEqual(tool_out, "Terminal shows 404.")
        self.assertEqual(fogg._format_tool_progress("see_screen", {"scope": "screen"}), "Looking at screen…")

        # CLI `fogg vision status`, `ask -n`, and `capture`.
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), \
             mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "capture_screen", return_value={**fake_cap, "path": os.path.join(self.run_dir, "vision-capture.jpg")}):
            self.assertEqual(fogg.cmd_vision(cfg, ["status"]), 0)
            self.assertEqual(fogg.cmd_vision(cfg, ["ask", "-n", "--scope", "screen", "what", "is", "this"]), 0)
            self.assertEqual(fogg.cmd_vision(cfg, ["capture"]), 0)
        out_txt = buf.getvalue()
        self.assertIn("Screen vision: on", out_txt)
        self.assertIn("Would capture screen", out_txt)
        self.assertIn("vision-capture.jpg", out_txt)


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

        # 3) finish() with preheard skips batch voxtype heard_text() and cancels recording.
        fogg.write("recording", "999")
        cfg_fin = {
            "voice": {"enabled": False},
            "speech": {"stream": True, "stream_replies": True},
            "vocabulary": {"enabled": True, "include_apps": False, "replacements": {"omarchi": "Omarchy"}},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }
        with mock.patch.object(fogg, "heard_text", side_effect=AssertionError("should not block on batch voxtype")), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "handle", return_value={"did": []}) as m_handle:
            fogg.finish(cfg_fin, session="999", preheard="check omarchi")
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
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

        # End-to-end 2: confirmation asked by the harness model directly (no pending_confirm.json) ->
        # user replies "Yes" -> executes with confirmed=True without a second "Confirm: ..." prompt.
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
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "Confirmed by user: delete the 3 files in Downloads", "new_session": "no"})], {"model_ms": 20})):
            ev3 = fogg.handle(cfg, "Yes, delete them.", window={"class": "foot", "title": "~"})
        self.assertFalse(ev3.get("confirmation_pending"))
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
            "voxtype": "",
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

        rows_vox_fallback = ui_onb.summarize_readiness({"voxtype": "idle", "overlay": True, "stt_ready": False, "voice_ready": True, "wtype": True})
        self.assertTrue(next(r for r in rows_vox_fallback if r["id"] == "stt")["ok"])
        self.assertIn("fogg down", ui_onb.hyprland_binding_snippet())

        # Tray menu keeps Setup Wizard in Settings menu rather than cluttering the quick menu.
        menu = ui_tray.build_menu_spec({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25})
        labels = [m.get("label") for m in menu if m.get("label")]
        self.assertIn("Settings…", labels)
        self.assertNotIn("Setup Wizard…", labels)


class TestAmbientNoiseAndMediaPlayback(unittest.TestCase):
    def _tone_frames(self, n_frames, amp):
        total = n_frames * fogg.FRAME
        samples = array.array(
            "h",
            (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
        )
        return samples.tobytes()

    def _base_listen_cfg(self, **wake_overrides):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            base_cfg = tomllib.load(fh)
        return {
            **base_cfg,
            "wake": {
                **base_cfg["wake"],
                "device": fogg.AEC_SOURCE,
                "pause_s": 0.3,
                "unfinished_s": 0.0,
                "converse_s": 20,
                "ask_s": 20,
                "stay_s": 60,
                "check_s": 0.45,
                **wake_overrides,
            },
            "speech": {**base_cfg.get("speech", {}), "stream": False},
            "subtitles": {"enabled": False, "url": "http://127.0.0.1:8179/inference"},
            "overlay": {**base_cfg["overlay"], "show_heard": True},
        }

    def test_whisper_hallucination_and_noise_transcript_filtering(self):
        for bad in (
            "",
            "...",
            "www.fema.gov",
            "www.fth.com.",
            "https://www.mooji.org",
            "Background music playing.",
            "Music playing.",
            "Thanks for watching.",
            "Subtitles by Amara.org",
            "God, God, God, God, God.",
            "you you you you",
        ):
            self.assertTrue(fogg.is_whisper_hallucination(bad), f"expected hallucination: {bad!r}")
            self.assertTrue(fogg.is_noise_transcript(bad, followup=False), f"expected noise: {bad!r}")
            self.assertTrue(fogg.is_noise_transcript(bad, followup=True), f"expected followup noise: {bad!r}")

        # Legitimate commands / URLs with verbs pass everywhere.
        for good in (
            "open www.fema.gov",
            "can you play some English punk?",
            "And in Tokyo?",
            "Take a screenshot",
            "Pause.",
            "Louder.",
            "Yes.",
            "No.",
            "That's all",
        ):
            self.assertFalse(fogg.is_whisper_hallucination(good), f"unexpected hallucination: {good!r}")
            self.assertFalse(fogg.is_noise_transcript(good, followup=True), f"unexpected followup noise: {good!r}")

        # Single filler/conjunction fragments rejected in un-waked follow-up mode.
        for frag in ("And", "And,", "End", "you", "Hm.", "Uh", "The"):
            self.assertTrue(fogg.is_noise_transcript(frag, followup=True, confirm=False), f"expected frag rejected: {frag!r}")
        # Confirmation replies still pass in confirm mode.
        for reply in ("Yes.", "No.", "Sure.", "Okay.", "Alright."):
            self.assertFalse(fogg.is_noise_transcript(reply, followup=True, confirm=True))

    def test_other_audio_playing_detects_active_streams_and_mpris(self):
        active_out = (
            "Sink Input #42\n"
            "\tCorked: no\n"
            "\tMute: no\n"
            "\tProperties:\n"
            "\t\tapplication.name = \"mpv\"\n"
            "\t\tmedia.class = \"Stream/Output/Audio\"\n"
        )
        muted_out = active_out.replace("Mute: no", "Mute: yes")

        with mock.patch("shutil.which", return_value="/usr/bin/pactl"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(stdout=active_out, returncode=0)):
            self.assertTrue(fogg.other_audio_playing({"audio": {"ignore": []}}))
            self.assertFalse(fogg.other_audio_playing({"audio": {"ignore": ["mpv"]}}))

        # Muted browser tab (Mute: yes) must return False even if MPRIS reports Playing!
        with mock.patch("shutil.which", return_value="/usr/bin/pactl"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(stdout=muted_out, returncode=0)), \
             mock.patch.object(fogg, "_mpris_any_playing", return_value=True):
            self.assertFalse(fogg.other_audio_playing({}))

        # When pactl is unavailable, fall back to MPRIS.
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "_mpris_any_playing", return_value=True):
            self.assertTrue(fogg.other_audio_playing({}))

        # audio_hold pauses playing MPRIS apps (when pause_other=True) and tracks audibility without changing volumes.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(fogg, "RUN", tmp.name), \
             mock.patch.object(fogg, "STATE_DIR", tmp.name), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.chromium.instance123"]) as m_pause:
            fogg.audio_hold({"audio": {"pause_other": True, "resume": True, "ignore": ["discord"]}}, "fogg-turn", pid=os.getpid())
            m_pause.assert_called_once_with(["discord"])
            # Muted Chromium tab was not audible -> audio_will_resume_mpris returns False.
            self.assertFalse(fogg.audio_will_resume_mpris({"audio": {"resume": True}}))

    def test_cmd_listen_followup_never_pauses_audio_on_ambient_noise_or_hallucinations(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(10, 2)
            + self._tone_frames(22, 90)   # Turn 1: "Fogg, what time is it?"
            + self._tone_frames(14, 2)
            + self._tone_frames(10, 2)
            + self._tone_frames(12, 90)   # Noise burst 1 -> "www.fema.gov"
            + self._tone_frames(14, 2)
            + self._tone_frames(10, 2)
            + self._tone_frames(12, 90)   # Noise burst 2 -> "Background music playing."
            + self._tone_frames(14, 2)
            + self._tone_frames(10, 2)
            + self._tone_frames(12, 90)   # Noise burst 3 -> "And"
            + self._tone_frames(14, 2)
            + self._tone_frames(10, 2)
            + self._tone_frames(12, 90)   # Noise burst 4 -> "End"
            + self._tone_frames(14, 2)
            + self._tone_frames(20, 2)
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, what time is it?",
            "Fogg, what time is it?",
            "www.fema.gov",
            "Background music playing.",
            "And",
            "End",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Noon."}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(unfinished_s=1.6)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold") as m_hold, \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        # Only Turn 1 was handled; hallucinations and single-word noise fragments never hit the LLM.
        self.assertEqual(handled, ["what time is it?"])
        # audio_hold was called ONLY ONCE (on Turn 1 wake_up), NEVER speculatively during follow-up noise!
        self.assertEqual(m_hold.call_count, 1)

    def test_cmd_listen_skips_followup_window_when_music_is_playing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(10, 2)
            + self._tone_frames(22, 90)   # Turn 1: "Fogg, play some English punk"
            + self._tone_frames(14, 2)
            + self._tone_frames(10, 2)
            + self._tone_frames(20, 90)   # Music bleed / lyrics without wake word
            + self._tone_frames(20, 2)
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()
        music_started = {"on": False}

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, play some English punk",
            "Fogg, play some English punk",
            "London calling to the faraway towns",
            "London calling to the faraway towns",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                music_started["on"] = True
                return {"heard": text, "spoken": True,
                        "did": [{"route": "harness", "args": {"task": "Play punk"}, "answer": "Playing English punk now."}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg()
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold") as m_hold, \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", side_effect=lambda c=None: music_started["on"]), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["play some English punk"])
        self.assertEqual(m_hold.call_count, 1)
        followup_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("followup")]
        self.assertEqual(followup_msgs, [])

    def test_cmd_listen_ends_followup_when_music_starts_playing_later(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(10, 2)
            + self._tone_frames(22, 90)   # Turn 1
            + self._tone_frames(14, 2)
            + self._tone_frames(8, 2)     # Enters follow-up while mpv is still buffering
            + self._tone_frames(16, 90)   # Music begins playing!
            + self._tone_frames(20, 2)
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()
        reads = {"n": 0}

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                reads["n"] += 1
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, play some English punk",
            "Fogg, play some English punk",
            "London calling",
            "London calling",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                return {"heard": text, "spoken": True,
                        "did": [{"route": "harness", "args": {"task": "Play punk"}, "answer": "Playing."}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg()
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold") as m_hold, \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", side_effect=lambda c=None: reads["n"] >= 50), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["play some English punk"])
        self.assertEqual(m_hold.call_count, 1)
        self.assertIn("idle", [m.get("state") for m in overlay_srv.messages])
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup")))

    def test_cmd_listen_closes_followup_after_two_consecutive_ignores(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(10, 2)
            + self._tone_frames(22, 90)   # Turn 1
            + self._tone_frames(14, 2)
            + self._tone_frames(8, 2)
            + self._tone_frames(12, 90)   # Ignore 1
            + self._tone_frames(14, 2)
            + self._tone_frames(8, 2)
            + self._tone_frames(12, 90)   # Ignore 2 -> ends automatic follow-up
            + self._tone_frames(14, 2)
            + self._tone_frames(8, 2)
            + self._tone_frames(14, 90)   # Speech after close (no wake word) -> must NOT be handled
            + self._tone_frames(20, 2)
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, hello",
            "Fogg, hello",
            "pass the salt please",
            "did you see that game",
            "should not trigger",
            "should not trigger",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                if text == "hello":
                    return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Hi."}}]}
                return {"heard": text, "spoken": False, "did": [{"route": "ignore", "args": {}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg()
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold") as m_hold, \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["hello", "pass the salt please", "did you see that game"])
        self.assertEqual(m_hold.call_count, 1)
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup")))

    def test_cmd_listen_staying_mode_with_music_requires_wake_word_and_never_pauses(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(10, 2)
            + self._tone_frames(22, 90)   # frames 10..32: Turn 1 ("Fogg, stay with me")
            + self._tone_frames(14, 2)    # frames 32..46: pause
            + self._tone_frames(8, 2)     # frames 46..54: Staying quiet
            + self._tone_frames(20, 90)   # frames 54..74: Music lyrics without wake word
            + self._tone_frames(20, 2)    # frames 74..94: over_s ends heard check
            + self._tone_frames(22, 90)   # frames 94..116: User says "Fogg, pause"
            + self._tone_frames(14, 2)    # frames 116..130: pause
            + self._tone_frames(20, 2)    # frames 130..150: trailing silence
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()
        music_on = {"playing": False}
        reads = {"n": 0}

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                reads["n"] += 1
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None

        def fake_whisper(w, pcm, timeout=30):
            pos = reads["n"]
            if pos < 50:
                return "Fogg, stay with me"
            if pos < 94:
                return "London calling to the faraway towns"
            return "Fogg, pause"

        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                if text == "stay with me":
                    fogg.write("stay")
                    music_on["playing"] = True
                    return {"heard": text, "spoken": False, "did": [{"route": "stay", "args": {"state": "on"}}]}
                music_on["playing"] = False
                return {"heard": text, "spoken": False, "did": [{"route": "media", "args": {"action": "play_pause"}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(over_s=0.35)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=fake_whisper), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold") as m_hold, \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", side_effect=lambda c=None: music_on["playing"]), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        # Lyrics without wake word were ignored; explicit "Fogg, pause" worked!
        self.assertEqual(handled, ["stay with me", "pause"])
        # audio_hold called ONLY on the two explicit wake words (never on Staying entry or music lyrics!).
        self.assertEqual(m_hold.call_count, 2)

    def test_finish_hands_off_followup_window_to_listener_when_alive(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._base_listen_cfg(converse_s=20, ask_s=20)
        ev_ans = {"heard": "Are you here?", "spoken": True,
                  "did": [{"route": "answer", "args": {"text": "I'm here."}}]}

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "handle", return_value=ev_ans), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "listener_alive", return_value=True):
            fogg.finish(cfg, preheard="Are you here?")

        with open(os.path.join(run_dir, "followup_handoff.json"), encoding="utf-8") as fh:
            ho = json.load(fh)
        self.assertEqual(ho["window_s"], 20.0)
        self.assertEqual(ho["clear_ms"], 0)
        self.assertEqual(ho["label"], "Listening")
        self.assertEqual(ho["text"], "I'm here.")
        self.assertEqual(ho["heard"], "Are you here?")
        self.assertTrue(os.path.exists(os.path.join(run_dir, "followup")))
        fu_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("followup")]
        self.assertEqual(len(fu_msgs), 1)
        self.assertEqual(fu_msgs[0]["followup_ms"], 20000)
        self.assertEqual(fu_msgs[0]["text"], "I'm here.")
        self.assertEqual(fu_msgs[0]["heard"], "Are you here?")
        self.assertNotIn("clear", fu_msgs[0])

        # When listener is not alive, no follow-up handoff is written.
        os.unlink(os.path.join(run_dir, "followup_handoff.json"))
        os.unlink(os.path.join(run_dir, "followup"))
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False):
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_ans))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

        # Conversational `answer` statements keep follow-up open even while background audio plays...
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True):
            self.assertTrue(fogg._handoff_followup_from_key(cfg, ev_ans))
        with open(os.path.join(run_dir, "followup_handoff.json"), encoding="utf-8") as fh:
            ho_bg = json.load(fh)
        self.assertTrue(ho_bg["expect_reply"])
        os.unlink(os.path.join(run_dir, "followup_handoff.json"))
        os.unlink(os.path.join(run_dir, "followup"))

        # ...while command routes (e.g. media / harness statements) still skip follow-up over playing audio...
        ev_cmd = {"heard": "Play music", "spoken": True,
                  "did": [{"route": "harness", "args": {"task": "Play music"}, "answer": "Playing."}]}
        ev_act = {"heard": "Volume up", "spoken": False,
                  "did": [{"route": "volume", "args": {"change": "up"}}]}
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True):
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_cmd))
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_act))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

        # ...and a harness question still stays open over playing audio!
        ev_q = {"heard": "Switch it", "spoken": True,
                "did": [{"route": "harness", "args": {"task": "Switch"}, "answer": "Switch what to what?"}]}
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True):
            self.assertTrue(fogg._handoff_followup_from_key(cfg, ev_q))
        self.assertTrue(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

        # Turning follow-up off via `followup_window` (converse_s = 0) still disables it for answers.
        os.unlink(os.path.join(run_dir, "followup_handoff.json"))
        os.unlink(os.path.join(run_dir, "followup"))
        cfg_off = self._base_listen_cfg(converse_s=0, ask_s=0)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False):
            self.assertFalse(fogg._handoff_followup_from_key(cfg_off, ev_ans))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

    def test_cmd_listen_consumes_talk_key_followup_handoff_and_accepts_reply(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        # Quiet idle frames (handoff injected at frame 6), then follow-up speech
        # WITHOUT wake word that lasts longer than the initial 0.45s window (proving
        # active speech pauses the follow-up countdown instead of disappearing mid-sentence!).
        audio_stream = (
            self._tone_frames(15, 2)      # quiet idle + handoff pickup
            + self._tone_frames(24, 90)   # 0.72s speech WITHOUT wake word (> 0.45s initial window)
            + self._tone_frames(14, 2)    # pause -> dispatches Turn
            + self._tone_frames(15, 2)    # trailing silence
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()
        reads = {"n": 0, "injected": False}

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                reads["n"] += 1
                if reads["n"] == 6 and not reads["injected"]:
                    reads["injected"] = True
                    fogg.write("followup_handoff.json", json.dumps({
                        "window_s": 0.45,
                        "clear_ms": 0,
                        "label": "Listening",
                        "text": "Switch what to what?",
                        "kind": "answer",
                        "heard": "",
                        "confirm": False,
                        "at": time.time(),
                    }))
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Done."}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(converse_s=20, ask_s=20)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", return_value="Switch to extra high effort"), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["Switch to extra high effort"])
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

    def test_cmd_listen_conversational_answer_stays_open_over_background_audio_and_after_tts(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        # Turn 1 wakes fogg, TTS plays for ~10 frames, then after deaf_until (10 frames)
        # the follow-up window starts and stays open even with background music playing.
        audio_stream = (
            self._tone_frames(10, 2)      # quiet baseline
            + self._tone_frames(22, 90)   # Turn 1: "Fogg, are you there?"
            + self._tone_frames(14, 2)    # pause -> triggers Turn 1
            + self._tone_frames(32, 2)    # TTS playback + deaf_until + silence inside 6s follow-up window
            + self._tone_frames(16, 90)   # Turn 2 WITHOUT wake word: "Okay, cool."
            + self._tone_frames(14, 2)    # pause -> triggers Turn 2
            + self._tone_frames(15, 2)    # trailing silence
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()
        speaking_frames = {"left": 0}
        fu_seen_during_tts = {"yes": False}

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                if speaking_frames["left"] > 0:
                    speaking_frames["left"] -= 1
                    if any(m.get("state") == "listening" and m.get("followup") for m in overlay_srv.messages):
                        fu_seen_during_tts["yes"] = True
                    if speaking_frames["left"] == 0:
                        fogg.remove("speaking")
                    return base_io.read(n)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, are you there?",
            "Fogg, are you there?",
            "Okay, cool.",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                if text == "are you there?":
                    # Simulate active TTS playback completing before handle() returns.
                    fogg.write("speaking", f"{os.getpid()} answer\nYes, I'm here.")
                    speaking_frames["left"] = 8
                    for _ in range(100):
                        if speaking_frames["left"] == 0:
                            break
                        time.sleep(0.003)
                    fogg.remove("speaking")
                    return {"heard": text, "spoken": True,
                            "did": [{"route": "answer", "args": {"text": "Yes, I'm here."}}]}
                return {"heard": text, "spoken": True,
                        "did": [{"route": "answer", "args": {"text": "Ready."}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(converse_s=6, ask_s=6)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertFalse(fu_seen_during_tts["yes"])
        self.assertEqual(handled, ["are you there?", "Okay, cool."])
        fu_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("followup")]
        self.assertGreaterEqual(len(fu_msgs), 1)
        self.assertEqual(fu_msgs[0]["followup_ms"], 6000)

    def test_cmd_listen_talk_key_handoff_recovers_from_heard_and_keeps_conversational_window_over_music(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        # Ambient sound pushes cmd_listen into phase="heard" before handoff arrives at frame 14;
        # handoff MUST still be consumed and accept a follow-up reply over playing music.
        audio_stream = (
            self._tone_frames(6, 2)       # baseline
            + self._tone_frames(8, 90)    # stray sound -> phase="heard"
            + self._tone_frames(10, 2)    # handoff injected at frame 14, picked up at frame 15
            + self._tone_frames(18, 90)   # user follow-up WITHOUT wake word
            + self._tone_frames(14, 2)    # pause -> dispatches Turn
            + self._tone_frames(15, 2)    # trailing silence
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()
        reads = {"n": 0, "injected": False}

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                reads["n"] += 1
                if reads["n"] == 14 and not reads["injected"]:
                    reads["injected"] = True
                    fogg.write("followup_handoff.json", json.dumps({
                        "window_s": 6.0,
                        "clear_ms": 0,
                        "label": "Listening",
                        "text": "Yes, I'm here.",
                        "kind": "answer",
                        "heard": "Are you there?",
                        "confirm": False,
                        "expect_reply": True,
                        "at": time.time(),
                    }))
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Got it."}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(converse_s=6, ask_s=6)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", return_value="Okay, cool"), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["Okay, cool"])
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

    def test_cmd_listen_conversational_followup_survives_single_ignore_with_music_playing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(10, 2)
            + self._tone_frames(22, 90)   # Turn 1: "Fogg, how are you?"
            + self._tone_frames(14, 2)    # pause -> conversational answer
            + self._tone_frames(8, 2)     # follow-up active
            + self._tone_frames(12, 90)   # 1 stray background phrase -> ignore
            + self._tone_frames(14, 2)    # pause -> ignore preserves follow-up
            + self._tone_frames(8, 2)     # still in follow-up
            + self._tone_frames(14, 90)   # User's real follow-up WITHOUT wake word
            + self._tone_frames(14, 2)    # pause -> handled!
            + self._tone_frames(15, 2)
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, how are you?",
            "Fogg, how are you?",
            "background lyric",
            "Glad to hear it",
        ])
        handled = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                if text == "how are you?":
                    return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Doing fine."}}]}
                if text == "background lyric":
                    return {"heard": text, "spoken": False, "did": [{"route": "ignore", "args": {}}]}
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Thanks."}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(converse_s=6, ask_s=6)
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["how are you?", "background lyric", "Glad to hear it"])


class TestDesktopSkills(unittest.TestCase):
    """Offline tests for clipboard, web lookup, windows, watchers, device controls,
    personal notes, spoken timers, and vision-to-draft handoff."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", lambda *a, **kw: None),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_clipboard_read_write_transform_and_cli(self):
        with mock.patch.object(fogg, "_wl_paste", side_effect=lambda primary=False: "highlighted text" if primary else "copied text"):
            txt, src = fogg.read_clipboard("auto", prefer_primary=True)
            self.assertEqual((txt, src), ("highlighted text", "selection"))
            txt2, src2 = fogg.read_clipboard("auto", prefer_primary=False)
            self.assertEqual((txt2, src2), ("copied text", "clipboard"))

        with mock.patch.object(fogg, "_wl_paste", side_effect=lambda primary=False: "only primary" if primary else ""):
            self.assertEqual(fogg.read_clipboard("auto"), ("only primary", "selection"))

        with mock.patch.object(fogg, "_wl_paste", return_value=""):
            with self.assertRaises(fogg.Problem):
                fogg.read_clipboard("auto")

        copied_vals = []
        typed_vals = []
        with mock.patch.object(fogg, "write_clipboard", side_effect=copied_vals.append), \
             mock.patch.object(fogg, "type_text", side_effect=lambda cfg, t, tgt=None: typed_vals.append(t)), \
             mock.patch.object(fogg, "read_clipboard", return_value=("teh quick brwon fox", "selection")), \
             mock.patch.object(fogg, "ask_text", return_value=("```text\nThe quick brown fox\n```", {})):
            r_lit = fogg.clipboard_run({}, mode="copy", text="hello world")
            self.assertEqual(r_lit["label"], "Copied")
            self.assertEqual(copied_vals[-1], "hello world")

            r_copy = fogg.clipboard_run({}, mode="copy", task="fix spelling")
            self.assertEqual(r_copy["copied"], "The quick brown fox")
            self.assertEqual(copied_vals[-1], "The quick brown fox")

            r_type = fogg.clipboard_run({}, mode="type", task="fix spelling")
            self.assertEqual(r_type["typed"], "The quick brown fox")
            self.assertEqual(typed_vals[-1], "The quick brown fox")

            r_read = fogg.clipboard_run({}, mode="read")
            self.assertEqual(r_read["answer"], "teh quick brwon fox")

        with mock.patch.object(fogg, "read_clipboard", return_value=("Bonjour le monde", "clipboard")), \
             mock.patch.object(fogg, "ask_text", return_value=("It means **Hello world**.", {})):
            r_ask = fogg.clipboard_run({}, mode="ask", task="translate to english")
            self.assertEqual(r_ask["answer"], "It means Hello world.")

        with mock.patch.object(fogg, "read_clipboard") as m_read:
            r_dry = fogg.clipboard_run({}, mode="ask", task="summarize", heard="summarize what I highlighted", dry=True)
        m_read.assert_not_called()
        self.assertIn("selection", r_dry["label"])

    def test_web_lookup_weather_claude_and_ddg_fallback(self):
        self.assertEqual(fogg._format_weather_text("Berlin  ·  Temp -4°C  ·  Wind ↗12km/h"),
                         "Berlin, -4°C, wind 12 km/h.")
        self.assertTrue(fogg._looks_like_weather("what is the weather?"))
        self.assertFalse(fogg._looks_like_weather("what is the weekly forecast?"))

        deltas = []
        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/share/omarchy/bin/{c}"), \
             mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="Berlin\n")), \
             mock.patch.object(fogg, "_open_meteo_weather", return_value="Berlin: overcast, 5°C, wind 10 km/h."):
            ans, meta = fogg.web_lookup({}, "what's the weather?", on_delta=deltas.append)
        self.assertEqual(ans, "Berlin: overcast, 5°C, wind 10 km/h.")
        self.assertEqual(meta["source"], "weather")
        self.assertEqual(deltas, ["Berlin: overcast, 5°C, wind 10 km/h."])

        raw = "Bitcoin is around $95,000.\n\nSources:\n- [CoinGecko](https://coingecko.com)"
        self.assertEqual(fogg._clean_web_spoken(raw), "Bitcoin is around $95,000.")
        cited = "Bitcoin is around $95,000 ([coingecko.com](https://coingecko.com/btc))."
        self.assertEqual(fogg._clean_web_spoken(cited), "Bitcoin is around $95,000.")

        script = os.path.join(self.tmp.name, "fake_claude_web.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "assert 'WebSearch,WebFetch' in sys.argv\n"
                "assert '--allowed-tools' in sys.argv\n"
                "assert 'dontAsk' in sys.argv\n"
                "assert 'bypassPermissions' not in sys.argv\n"
                "assert '--allow-dangerously-skip-permissions' not in sys.argv\n"
                "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
                "'delta': {'type': 'text_delta', 'text': 'Python 3.14 is the latest release.'}}}), flush=True)\n"
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "'result': 'Python 3.14 is the latest release.\\n\\nSources:\\n- [Python](https://python.org)'}), flush=True)\n"
            )
        os.chmod(script, 0o755)
        cfg_claude = {
            "model": {"provider": "claude", "claude": {"command": [script]}},
            "web": {"enabled": True, "model": "haiku", "timeout_s": 10},
        }
        streamed = []
        ans2, meta2 = fogg.web_lookup(cfg_claude, "latest python version", on_delta=streamed.append)
        self.assertEqual(ans2, "Python 3.14 is the latest release.")
        self.assertEqual(meta2["source"], "claude_web")
        self.assertEqual("".join(streamed), "Python 3.14 is the latest release.")

        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "local"}}, "web": {"enabled": True}}
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False), \
             mock.patch.object(fogg, "_ddg_search", return_value=["Mars has two moons: Phobos and Deimos."]), \
             mock.patch.object(fogg, "ask_text", return_value=("Mars has two moons.", {})):
            ans3, meta3 = fogg.web_lookup(cfg_oai, "how many moons does mars have")
        self.assertEqual(ans3, "Mars has two moons.")
        self.assertEqual(meta3["source"], "ddg")

    def test_windows_matching_focus_move_list_close_and_safety(self):
        clients = [
            {"address": "0x1", "class": "foot", "title": "user@desktop:~", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 2, "mapped": True},
            {"address": "0x2", "class": "chromium", "title": "What Goes On - YouTube - Chromium", "workspace": {"id": 2, "name": "2"}, "focusHistoryID": 1, "mapped": True},
            {"address": "0x3", "class": "com.t3tools.T3Code", "title": "fogg / Thread", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 0, "mapped": True},
        ]
        self.assertEqual(fogg.find_window(clients, "t3 code")["address"], "0x3")
        self.assertEqual(fogg.find_window(clients, "youtube")["address"], "0x2")
        self.assertEqual(fogg.find_window(clients, "terminal")["address"], "0x1")

        dispatches = []
        with mock.patch.object(fogg, "_hypr_clients", return_value=clients), \
             mock.patch.object(fogg, "_hypr_dispatch", side_effect=lambda cmd, fallback=None: (dispatches.append(cmd), True)[1]), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x3"}):
            r_list = fogg.windows_run({}, op="list", query="youtube")
            self.assertIn("workspace 2", r_list["answer"])
            r_all = fogg.windows_run({}, op="list")
            self.assertIn("3 open windows", r_all["answer"])
            r_focus = fogg.windows_run({}, op="focus", query="youtube")
            self.assertEqual(r_focus["window_address"], "0x2")
            self.assertTrue(any("0x2" in str(d) for d in dispatches))
            r_move = fogg.windows_run({}, op="move", workspace=4, silent=True)
            self.assertEqual(r_move["label"], "Moved to workspace 4")
            self.assertIn("o.workspaces.move_window(4, false)", dispatches)
            r_close = fogg.windows_run({}, op="close", query="foot")
            self.assertEqual(r_close["window_address"], "0x1")

        risk = fogg.classify_risky_action({}, {"name": "windows", "action": "windows"},
                                          {"op": "close", "query": "Chromium"}, "close chromium")
        self.assertIsNotNone(risk)
        self.assertIn("Close Chromium", risk["prompt"])

    def test_watchers_start_evaluate_list_and_cancel(self):
        self.assertEqual(fogg._parse_host_port("3000"), ("127.0.0.1", 3000))
        self.assertEqual(fogg._parse_host_port("localhost:8080"), ("localhost", 8080))

        with mock.patch.object(fogg, "_tcp_open", return_value=True):
            met, msg = fogg._watcher_condition_met({"kind": "port", "host": "127.0.0.1", "port": 3000, "when": "up"}, {})
            self.assertTrue(met)
            self.assertIn("3000 is up", msg)

        target_file = os.path.join(self.tmp.name, "download.bin")
        met0, _ = fogg._watcher_condition_met({"kind": "file", "target": target_file, "when": "exists", "label": "download.bin"}, {})
        self.assertFalse(met0)
        with open(target_file, "wb") as f:
            f.write(b"done")
        met1, msg1 = fogg._watcher_condition_met({"kind": "file", "target": target_file, "when": "exists", "label": "download.bin"}, {})
        self.assertTrue(met1)
        self.assertIn("download.bin", msg1)

        with mock.patch.object(fogg, "_pid_alive", return_value=False):
            met2, msg2 = fogg._watcher_condition_met({"kind": "process", "pids": [99999], "when": "exit", "label": "cargo"}, {})
            self.assertTrue(met2)
            self.assertEqual(msg2, "cargo finished.")

        fake_proc = mock.Mock(pid=424242)
        with mock.patch.object(fogg, "_find_matching_pids", return_value=[12345]), \
             mock.patch.object(fogg, "spawn", return_value=fake_proc), \
             mock.patch.object(fogg, "_pid_alive", side_effect=lambda p: p == 424242), \
             mock.patch("os.kill") as m_kill:
            r_start = fogg.watch_run({}, op="start", kind="process", target="cargo")
            self.assertIn("Watching cargo", r_start["answer"])
            r_list = fogg.watch_run({}, op="list")
            self.assertIn("cargo", r_list["answer"])
            r_cancel = fogg.watch_run({}, op="cancel", target="cargo")
            self.assertIn("Stopped watching cargo", r_cancel["answer"])
            m_kill.assert_called_once()

    def test_device_controls_audio_mic_brightness_dnd_bluetooth(self):
        sinks = [
            {"index": "61", "name": "alsa_hdmi", "description": "HDMI Monitor Audio", "ports": ["HDMI"], "default": False},
            {"index": "66", "name": "alsa_analog", "description": "Ryzen Analog Stereo", "ports": ["Headphones"], "default": True},
        ]
        self.assertEqual(fogg._match_audio_sink(sinks, "hdmi")["name"], "alsa_hdmi")
        self.assertEqual(fogg._match_audio_sink(sinks, "headphones")["name"], "alsa_analog")

        bt_devs = [{"mac": "11:22:33:44:55:66", "name": "Keychron K2"}, {"mac": "AA:BB:CC:DD:EE:FF", "name": "Sony WH-1000XM5"}]
        self.assertEqual(fogg._match_bluetooth_device(bt_devs, "keychron")["mac"], "11:22:33:44:55:66")
        self.assertEqual(fogg._match_bluetooth_device(bt_devs, "sony")["mac"], "AA:BB:CC:DD:EE:FF")

        ran = []

        def fake_run(argv, **kw):
            ran.append(list(argv))
            if argv[:2] == ["omarchy-shell", "notifications"] and argv[2] == "isDnd":
                return mock.Mock(returncode=0, stdout="on\n", stderr="")
            if argv[:2] == ["wpctl", "get-volume"]:
                return mock.Mock(returncode=0, stdout="Volume: 0.94 [MUTED]\n", stderr="")
            return mock.Mock(returncode=0, stdout="65%\n", stderr="")

        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), \
             mock.patch.object(fogg, "_list_audio_sinks", return_value=(sinks, "alsa_analog")), \
             mock.patch.object(fogg, "_list_bluetooth_devices", return_value=bt_devs), \
             mock.patch("subprocess.run", side_effect=fake_run):
            r1 = fogg.device_run({}, "audio_output", target="hdmi")
            self.assertIn("HDMI Monitor Audio", r1["label"])
            r2 = fogg.device_run({}, "mic", action="mute")
            self.assertEqual(r2["label"], "Mic muted")
            r3 = fogg.device_run({}, "brightness", action="down", target="15")
            self.assertEqual(r3["label"], "Brightness · 15%-")
            r4 = fogg.device_run({}, "dnd", action="on")
            self.assertEqual(r4["label"], "Do not disturb on")
            r5 = fogg.device_run({}, "dnd", action="status")
            self.assertEqual(r5["answer"], "Do not disturb is on.")
            r6 = fogg.device_run({}, "bluetooth", action="connect", target="keychron")
            self.assertIn("Connected Keychron K2", r6["label"])

        self.assertTrue(any(c[:2] == ["omarchy-audio-output-set-default", "61"] for c in ran))
        self.assertTrue(any(c == ["omarchy-brightness-display", "15%-"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "notifications", "setDnd", "on"] for c in ran))
        self.assertTrue(any(c == ["omarchy-bluetooth-device", "connect", "11:22:33:44:55:66"] for c in ran))

    def test_system_wide_ui_reflection_osd_panels_and_prompts(self):
        ran = []
        spawned = []

        def fake_run(argv, **kw):
            ran.append(list(argv))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, **kw: spawned.append(list(argv))):
            # Mic mute/unmute & Bluetooth power reflect via OSD + top-bar indicator refresh.
            fogg.device_run({}, "mic", action="mute")
            fogg.device_run({}, "bluetooth", action="off")
            # Opening live desktop panels & fogg Settings pages by voice.
            p_aud = fogg.device_run({}, "audio_output", action="panel")
            self.assertEqual(p_aud["label"], "Audio panel")
            p_net = fogg.device_run({}, "network", action="panel")
            self.assertEqual(p_net["label"], "Network panel")
            p_set = fogg.device_run({}, "settings", target="preferences")
            self.assertEqual(p_set["label"], "Fogg Settings · evolve")
            p_dry = fogg.device_run({}, "audio_output", action="panel", dry=True)
            self.assertIn("Would open audio panel", p_dry["label"])

        self.assertTrue(any(c[:3] == ["omarchy-osd", "-i", "microphone-muted"] for c in ran))
        self.assertTrue(any(c[:3] == ["omarchy-osd", "-i", "bluetooth"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "-q", "omarchy.indicators", "refresh"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "shell", "toggle", "omarchy.audio"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "shell", "toggle", "omarchy.network"] for c in ran))
        self.assertTrue(any(a[-3:] == ["settings", "--page", "evolve"] for a in spawned))

        # Auto-unmuting the default sink via verify_media_playback reflects in desktop OSD.
        osd_calls = []
        sink_states = iter([(0.40, True, "wpctl"), (0.40, False, "wpctl")])
        with mock.patch.object(fogg, "_default_sink_state", side_effect=lambda: next(sink_states)), \
             mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(fogg, "_notify_system_ui", side_effect=lambda **kw: osd_calls.append(kw)):
            ok, fixes, issue = fogg._ensure_default_sink_audible()
        self.assertTrue(ok)
        self.assertEqual(issue, "")
        self.assertIn("unmuted default audio sink", fixes)
        self.assertEqual(len(osd_calls), 1)
        self.assertEqual(osd_calls[0]["icon"], "volume-medium")
        self.assertTrue(osd_calls[0]["refresh_indicators"])

        # System-wide UI-first principle is baked into the harness prompt (not repeated in every evolve prompt).
        self.assertIn("User-visible, adjustable changes (system-wide)", fogg.HARNESS_BASE_PROMPT)
        ev_prompt = fogg.build_evolve_prompt({}, "test upgrade", "test spoken")
        self.assertIn("test upgrade", ev_prompt)
        self.assertNotIn("## Instructions", ev_prompt)

    def test_notes_and_spoken_timers(self):
        r1 = fogg.notes_run({}, op="add", text="Staging IP is 10.0.0.42", tag="work")
        self.assertEqual(r1["answer"], "Noted.")
        fogg.notes_run({}, op="add", text="Buy coffee beans")
        r_find = fogg.notes_run({}, op="search", query="staging")
        self.assertEqual(r_find["answer"], "Staging IP is 10.0.0.42.")
        r_list = fogg.notes_run({}, op="list")
        self.assertIn("2 notes", r_list["answer"])
        r_del = fogg.notes_run({}, op="delete", query="coffee")
        self.assertEqual(r_del["answer"], "Deleted note.")
        r_clr = fogg.notes_run({}, op="clear")
        self.assertEqual(r_clr["answer"], "Cleared all notes.")
        self.assertEqual(fogg.notes_run({}, op="list")["answer"], "You have no saved notes.")

        self.assertEqual(fogg.parse_duration_s("30s"), 30)
        self.assertEqual(fogg.parse_duration_s("5 minutes"), 300)
        self.assertEqual(fogg.parse_duration_s("1h 15m"), 4500)
        self.assertEqual(fogg.parse_duration_s("half a minute"), 30)
        self.assertEqual(fogg.format_duration(90), "1 minute 30 seconds")
        with self.assertRaises(fogg.Problem):
            fogg.parse_duration_s("not a duration")

        fake_proc = mock.Mock(pid=515151)
        with mock.patch.object(fogg, "spawn", return_value=fake_proc), \
             mock.patch.object(fogg, "_pid_alive", side_effect=lambda p: p == 515151), \
             mock.patch("os.kill") as m_kill:
            t_start = fogg.timer_run({}, op="start", duration="5m", label="pasta")
            self.assertEqual(t_start["answer"], "Pasta timer set for 5 minutes.")
            t_stat = fogg.timer_run({}, op="status")
            self.assertIn("pasta:", t_stat["answer"])
            t_can = fogg.timer_run({}, op="cancel", label="pasta")
            self.assertEqual(t_can["answer"], "Cancelled pasta timer.")
            m_kill.assert_called_once()

    def test_vision_to_draft_copy_and_type_handoff(self):
        route = {
            "name": "vision",
            "action": "vision",
            "args": {
                "scope": {"map": {"window": "window", "screen": "screen", "all": "all"}, "optional": True},
                "question": {"optional": True},
                "output": {"map": {"answer": "answer", "copy": "copy", "type": "type"}, "optional": True},
            },
        }
        fake_cap = {
            "data": b"\xff\xd8\xffSHOT",
            "media_type": "image/jpeg",
            "format": "jpeg",
            "scope": "window",
            "window": {"class": "chromium", "title": "Email"},
            "output": "HDMI-A-1",
            "geometry": "0,0 800x600",
            "bytes": 8,
            "capture_ms": 20,
            "path": "",
        }
        copied, typed = [], []
        with mock.patch.object(fogg, "capture_screen", return_value=fake_cap), \
             mock.patch.object(fogg, "ask_text", return_value=("Sounds good, see you at 3.", {})), \
             mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
             mock.patch.object(fogg, "type_text", side_effect=lambda cfg, t, tgt=None: typed.append(t)):
            r_copy = fogg.perform({}, route, {"question": "draft a reply", "output": "copy"}, "draft a reply and copy it")
            self.assertEqual(r_copy["label"], "Copied")
            self.assertEqual(r_copy["vision_output"], "copy")
            self.assertEqual(copied, ["Sounds good, see you at 3."])

            r_type = fogg.perform({}, route, {"question": "draft a reply", "output": "type"}, "type a reply to this")
            self.assertEqual(r_type["label"], "Typed")
            self.assertEqual(r_type["vision_output"], "type")
            self.assertEqual(typed, ["Sounds good, see you at 3."])

        with mock.patch.object(fogg, "capture_screen") as m_cap:
            r_dry = fogg.perform({}, route, {"question": "reply", "output": "copy"}, "draft and copy", dry=True)
        m_cap.assert_not_called()
        self.assertIn("copy draft to clipboard", r_dry["label"])

    def test_followup_overlay_counts_down_inside_the_spark(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as f:
            frag = f.read()
        # Follow-up countdown lives inside the spark shader (60fps Nightfall), no external ring or 10Hz timer.
        self.assertNotIn("id: followupRing", qml)
        self.assertNotIn("id: followupTimer", qml)
        self.assertIn("root.followupProgress", qml)
        self.assertIn("readonly property bool followupCounting", qml)
        self.assertIn("property real wane", qml)
        self.assertIn("property real dusk", qml)
        self.assertIn("property real ask", qml)
        # Shader exposes wane, dusk, and ask uniforms before vec4 c1 (valid std140 layout).
        c1_pos = frag.index("vec4 c1;")
        for uniform_decl in ("float wane;", "float dusk;", "float ask;"):
            self.assertIn(uniform_decl, frag)
            self.assertLess(frag.index(uniform_decl), c1_pos)
        # Countdown seconds pill / text UI stays absent; bubble only shows when speech caption or said is present.
        self.assertNotIn("formatCountdown", qml)
        self.assertNotIn("id: followupRow", qml)
        self.assertNotIn("followupLabel", qml)
        self.assertIn("readonly property bool wanted: hasSpeech && root.phase !== \"idle\"", qml)
        self.assertIn("(root.caption.length > 0 || root.said.length > 0)", qml)

    def test_overlay_timeout_quiet_fade_out(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as f:
            spark_frag = f.read()
        with open(os.path.join(HERE, "fogg_core", "wake.py"), encoding="utf-8") as f:
            wake_src = f.read()
        with open(os.path.join(HERE, "fogg_core", "core.py"), encoding="utf-8") as f:
            core_src = f.read()

        # Minimal opacity fade only: no extra wisp shader or sunrise mist effect.
        self.assertFalse(os.path.exists(os.path.join(HERE, "overlay", "wisp.frag")))
        self.assertFalse(os.path.exists(os.path.join(HERE, "overlay", "wisp.frag.qsb")))
        self.assertNotIn("float mist;", spark_frag)
        self.assertNotIn("wisp.frag.qsb", qml)

        # SparkOverlay.qml drives a smooth 60fps fade-out for orb and bubble on timeout, skipping cancel,
        # and starts fading the orb smoothly at the 75% mark of the follow-up countdown so it finishes at 0.
        self.assertIn("property bool fadingOut:", qml)
        self.assertIn("property real fadeOut:", qml)
        self.assertIn("readonly property real fadeAlpha:", qml)
        self.assertIn("property real countdownFade:", qml)
        self.assertIn("readonly property real countdownAlpha:", qml)
        self.assertIn("(1 - root.followupProgress - 0.75) / 0.25", qml)
        self.assertIn("function beginFadeOut()", qml)
        self.assertIn("opacity: root.presence * root.fadeAlpha * countdownAlpha", qml)
        self.assertIn("opacity: wanted ? 1 : (fadeShowing ? root.fadeAlpha : 0)", qml)
        self.assertIn('m.reason === "timeout"', qml)
        self.assertIn('m.reason === "cancel"', qml)

        # Python wake timeout and explicit cancel tag idle transitions accordingly.
        self.assertIn('spark.send({"state": "idle", "reason": "timeout"})', wake_src)
        self.assertIn('overlay("idle", reason="cancel")', core_src)

    def test_silent_completion_helpers_and_delta_gate(self):
        self.assertTrue(fogg._is_silent_reply("[SILENT]"))
        self.assertTrue(fogg._is_silent_reply("  [silent]. "))
        self.assertTrue(fogg._is_silent_reply("<SILENT>"))
        self.assertTrue(fogg._is_silent_reply(""))
        self.assertFalse(fogg._is_silent_reply("Silent"))
        self.assertFalse(fogg._is_silent_reply("Done."))
        self.assertFalse(fogg._is_silent_reply("Opened Obsidian, but the vault was missing."))

        self.assertTrue(fogg._is_bare_ack_reply("Done."))
        self.assertTrue(fogg._is_bare_ack_reply("done"))
        self.assertTrue(fogg._is_bare_ack_reply("Opened!"))
        self.assertFalse(fogg._is_bare_ack_reply("Done, saved 3 notes."))
        self.assertFalse(fogg._is_bare_ack_reply(""))

        # Delta gate holds back [SILENT] completely and never emits.
        out_silent = []
        g1 = fogg._HarnessDeltaGate(out_silent.append)
        for tok in ("[", "SIL", "ENT", "]"):
            g1.feed(tok)
        self.assertEqual(out_silent, [])

        # Delta gate holds bare "Done." until explicitly flushed.
        out_done = []
        g2 = fogg._HarnessDeltaGate(out_done.append)
        for tok in ("Done", "."):
            g2.feed(tok)
        self.assertEqual(out_done, [])
        g2.flush()
        self.assertEqual("".join(out_done), "Done.")

        # Delta gate passes real answers through as soon as they diverge.
        out_real = []
        g3 = fogg._HarnessDeltaGate(out_real.append)
        for tok in ("Done", ", I also updated ", "two files."):
            g3.feed(tok)
        self.assertEqual("".join(out_real), "Done, I also updated two files.")

        # Visible window change detection.
        w1 = {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}}
        w2 = {"address": "0x2", "class": "md.obsidian.Obsidian", "workspace": 1, "addrs": {"0x1", "0x2"}}
        self.assertFalse(fogg._visible_window_changed(w1, dict(w1)))
        self.assertTrue(fogg._visible_window_changed(w1, w2))

    def test_harness_silent_completion_and_visible_window_safety_net(self):
        import http.server
        import sys
        # Fake Claude CLI that can return [SILENT] or bare "Done." depending on task.
        fake_claude = (
            "import json, sys\n"
            "prompt = json.loads(sys.stdin.readline())['message']['content'] if '--input-format' in sys.argv else sys.argv[-1]\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'sid-vis'}), flush=True)\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash','input':{'command':'xdg-open obsidian://open'}}]}}), flush=True)\n"
            "if 'Task: OPEN_SILENT' in prompt:\n"
            "    for tok in ('[', 'SILENT', ']'):\n"
            "        print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':tok}}}), flush=True)\n"
            "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'[SILENT]','session_id':'sid-vis','num_turns':2}), flush=True)\n"
            "elif 'Task: OPEN_CAVEAT' in prompt:\n"
            "    msg = 'Opened the note, but it is read-only.'\n"
            "    for tok in ('Opened', ' the note, but it is read-only.'):\n"
            "        print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':tok}}}), flush=True)\n"
            "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':msg,'session_id':'sid-vis','num_turns':2}), flush=True)\n"
            "else:\n"
            "    for tok in ('Done', '.'):\n"
            "        print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':tok}}}), flush=True)\n"
            "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'Done.','session_id':'sid-vis','num_turns':2}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 15, "session_ttl_s": 600},
            "voice": {"enabled": False},
            "speech": {"stream_replies": True, "stream_clauses": True},
            "overlay": {"show_heard": True, "done_ms": 1300},
            "route": [{"name": "harness", "action": "harness", "args": {"task": "task", "new_session": {"map": {"yes": "yes", "no": "no"}, "optional": True}}}],
        }
        sys_p = fogg._harness_system_prompt(cfg)
        self.assertIn("[SILENT]", sys_p)
        self.assertIn("caveat", sys_p)
        self.assertIn("partial failure", sys_p)

        # 1) Explicit [SILENT] from Claude harness: no streaming text, no spoken reply, spark dismisses to idle.
        overlay_events = []
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "OPEN_SILENT note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue, \
             mock.patch.object(fogg, "_window_snapshot", return_value={"address": "0x1", "class": "t3", "workspace": 1, "addrs": {"0x1"}}):
            ev = fogg.handle(cfg, "open it", facts={"wake": True}, window={"class": "t3", "title": "fogg"})
        self.assertTrue(ev["did"][0].get("silent"))
        self.assertNotIn("answer", ev["did"][0])
        self.assertEqual(overlay_events[-1][0], "idle")
        self.assertFalse(any(st == "streaming" for st, _ in overlay_events))
        self.assertFalse(any(st == "done" for st, _ in overlay_events))
        m_cue.assert_not_called()

        # 2) Bare "Done." + visible window change: suppressed silently without flashing or speaking.
        overlay_events.clear()
        snaps = iter([
            {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}},
            {"address": "0x2", "class": "md.obsidian.Obsidian", "workspace": 1, "addrs": {"0x1", "0x2"}},
        ])
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "OPEN_OBS note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue2, \
             mock.patch.object(fogg, "_window_snapshot", side_effect=lambda: next(snaps)):
            ev2 = fogg.handle(cfg, "open it", facts={"wake": True}, window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertTrue(ev2["did"][0].get("silent"))
        self.assertEqual(overlay_events[-1][0], "idle")
        self.assertFalse(any(st in ("streaming", "done") for st, _ in overlay_events))
        m_cue2.assert_not_called()

        # 3) Bare "Done." with NO visible window change (background save): kept and delivered normally.
        overlay_events.clear()
        same_snap = {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}}
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "SAVE_BG note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue3, \
             mock.patch.object(fogg, "_window_snapshot", return_value=same_snap):
            ev3 = fogg.handle(cfg, "save this in obsidian", facts={"wake": True}, window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertFalse(ev3["did"][0].get("silent"))
        self.assertEqual(ev3["did"][0].get("answer"), "Done.")
        self.assertEqual(overlay_events[-1][0], "done")
        self.assertEqual(overlay_events[-1][1].get("text"), "Done.")
        m_cue3.assert_called_once()

        # 3b) Visible window change WITH a caveat/important detail: NOT suppressed — delivered normally.
        overlay_events.clear()
        snaps_cav = iter([
            {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}},
            {"address": "0x2", "class": "md.obsidian.Obsidian", "workspace": 1, "addrs": {"0x1", "0x2"}},
        ])
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "OPEN_CAVEAT note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue_cav, \
             mock.patch.object(fogg, "_window_snapshot", side_effect=lambda: next(snaps_cav)):
            ev_cav = fogg.handle(cfg, "open it", facts={"wake": True}, window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertFalse(ev_cav["did"][0].get("silent"))
        self.assertEqual(ev_cav["did"][0].get("answer"), "Opened the note, but it is read-only.")
        self.assertEqual(overlay_events[-1][0], "done")
        self.assertEqual(overlay_events[-1][1].get("text"), "Opened the note, but it is read-only.")
        m_cue_cav.assert_called_once()

        # 4) OpenAI harness {"silent": true} completes silently.
        replies = iter([
            json.dumps({"tool": "shell", "args": {"command": "true"}}),
            json.dumps({"silent": True}),
        ])

        class FakeOpenAISilent(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                out = json.dumps({"choices": [{"message": {"content": next(replies)}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAISilent)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cfg_oai = {
                "model": {"provider": "openai", "openai": {"endpoint": f"http://127.0.0.1:{srv.server_address[1]}/v1", "model": "test"}},
                "harness": {"enabled": True, "cwd": self.tmp.name, "max_steps": 4},
            }
            res_oai = fogg.harness_run(cfg_oai, "open obsidian")
            self.assertTrue(res_oai["silent"])
            self.assertEqual(res_oai["answer"], "")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_visible_routes_dismiss_silently_and_skip_followup_window(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        cfg["voice"] = {"enabled": False}

        # Visible routes in config.toml are marked silent, while non-visible ones are not.
        routes = fogg.routes_of(cfg)
        for rname in ("open_app", "open_url", "web_search", "terminal", "workspace", "window", "type"):
            self.assertTrue(routes[rname].get("silent"), f"expected {rname} to be silent")
        for rname in ("screenshot", "volume", "reminder", "notes", "timer", "answer"):
            self.assertFalse(routes[rname].get("silent"), f"expected {rname} NOT to be silent")

        # handle() on open_app dismisses immediately to idle with no done caption or cue.
        overlay_events = []
        fake_app = {"id": "obsidian.desktop", "name": "Obsidian", "wmclass": "obsidian"}
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("open_app", {"name": "Obsidian"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "desktop_apps", return_value=[fake_app]), \
             mock.patch.object(fogg, "open_command", return_value=["uwsm-app", "--", "obsidian.desktop"]), \
             mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "cue") as m_cue:
            ev_open = fogg.handle(cfg, "open obsidian", facts={"wake": True}, window={"class": "foot", "title": "~"})
        self.assertTrue(ev_open["did"][0].get("silent"))
        self.assertEqual(overlay_events[-1][0], "idle")
        self.assertFalse(any(st == "done" for st, _ in overlay_events))
        m_cue.assert_not_called()

        # followup_outcome classifies silent turns as "silent" with 0s window and clears stale followup.
        res_open = fogg.followup_outcome(cfg, ev_open)
        self.assertEqual(res_open["mode"], "silent")
        self.assertEqual(fogg.followup_window_s(cfg, res_open)[0], 0.0)

        ev_h_silent = {"heard": "open it", "did": [{"route": "harness", "args": {"task": "open note"}, "silent": True}]}
        res_hs = fogg.followup_outcome(cfg, ev_h_silent)
        self.assertEqual(res_hs["mode"], "silent")
        self.assertEqual(fogg.followup_window_s(cfg, res_hs)[0], 0.0)

        fogg.write("followup")
        with mock.patch.object(fogg, "listener_alive", return_value=True):
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_h_silent))
        self.assertFalse(os.path.exists(fogg.path("followup")))

        # Non-visible harness reply still opens normal follow-up window.
        ev_h_ans = {"heard": "save note", "spoken": True,
                    "did": [{"route": "harness", "args": {"task": "save note"}, "answer": "Done."}]}
        res_ha = fogg.followup_outcome(cfg, ev_h_ans)
        self.assertEqual(res_ha["mode"], "answer")
        self.assertEqual(res_ha["text"], "Done.")
        self.assertEqual(fogg.followup_window_s(cfg, res_ha)[0], 10.0)


class TestProviderAgnosticModelLayer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        self.patchers = [
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "HEARD", os.path.join(self.run_dir, "heard.txt")),
            mock.patch.object(fogg, "SOCK", os.path.join(self.run_dir, "overlay.sock")),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "VOXTYPE_STATE", os.path.join(self.run_dir, "voxtype_state")),
            mock.patch.object(fogg, "overlay", lambda *a, **kw: False),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def _fake_json_resp(payload):
        class FakeResp:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        return FakeResp()

    @staticmethod
    def _fake_sse_resp(lines):
        class FakeSSE:
            headers = {"Content-Type": "text/event-stream"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                for line in lines:
                    yield (line + "\n").encode("utf-8")

        return FakeSSE()

    def test_provider_aliases_settings_and_secure_api_key_precedence(self):
        p = fogg._providers()
        self.assertEqual(fogg.normalize_provider("google"), "gemini")
        self.assertEqual(fogg.normalize_provider("claude-api"), "anthropic")
        self.assertEqual(fogg.normalize_provider("ollama"), "local")
        self.assertEqual(fogg.normalize_provider("unknown_xyz", default="claude"), "claude")

        # Save key securely with 0600 permissions.
        key_path = fogg.set_provider_api_key("gemini", "AIzaSyTestSecretKey1234567890")
        self.assertTrue(os.path.isfile(key_path))
        mode = os.stat(key_path).st_mode & 0o777
        self.assertEqual(mode, 0o600)

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaEnvKey9999999999999999999"}, clear=False):
            # Saved key file takes precedence over env var.
            val, src = fogg.get_provider_api_key({}, "gemini")
            self.assertEqual(val, "AIzaSyTestSecretKey1234567890")
            self.assertEqual(src, "saved")
            ks = fogg.provider_key_status({}, "gemini")
            self.assertTrue(ks["configured"])
            self.assertIn("••••", ks["masked"])
            self.assertNotIn("TestSecret", ks["masked"])

            # Deleting saved key falls back cleanly to GEMINI_API_KEY env var.
            fogg.set_provider_api_key("gemini", "")
            self.assertFalse(os.path.exists(key_path))
            val2, src2 = fogg.get_provider_api_key({}, "gemini")
            self.assertEqual(val2, "AIzaEnvKey9999999999999999999")
            self.assertEqual(src2, "env:GEMINI_API_KEY")

        # Fallback env var GOOGLE_API_KEY works when GEMINI_API_KEY is unset.
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "AIzaGoogleFallback1234567890"}, clear=False):
            val3, src3 = fogg.get_provider_api_key({}, "gemini")
            self.assertEqual(val3, "AIzaGoogleFallback1234567890")
            self.assertEqual(src3, "env:GOOGLE_API_KEY")

        # Prompt tuning includes provider formatting note and custom prompt_suffix.
        tuned = p.tune_routing_prompt("gemini", "Base prompt.", {"model": {"gemini": {"prompt_suffix": "Prefer concise answers."}}})
        self.assertIn("Base prompt.", tuned)
        self.assertIn('"route"', tuned)
        self.assertIn("Prefer concise answers.", tuned)

        # Log redaction scrubs Gemini AIza keys and x-goog-api-key headers.
        redacted = fogg._redact_log_text("x-goog-api-key: AIzaSySecretKey123456789012345")
        self.assertNotIn("AIzaSySecretKey", redacted)

    def test_anthropic_api_routing_streaming_and_vision(self):
        import base64
        fogg.set_provider_api_key("anthropic", "sk-ant-test-key-1234567890")
        cfg = {
            "model": {
                "provider": "anthropic",
                "anthropic": {"model": "claude-opus-4-5", "max_tokens": 512},
            },
            "vision": {"enabled": True},
        }
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append((req.full_url, dict(req.header_items()), json.loads(req.data.decode("utf-8"))))
            if captured[-1][2].get("stream"):
                return self._fake_sse_resp([
                    'data: {"type": "message_start", "message": {"usage": {"input_tokens": 55}}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "{\\"route\\": \\"answer\\", "}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "\\"args\\": {\\"text\\": \\"Forty-two.\\"}}"}}',
                    'data: {"type": "message_delta", "usage": {"output_tokens": 12}}',
                ])
            return self._fake_json_resp({
                "content": [{"type": "text", "text": "A chart showing upward growth."}],
                "usage": {"input_tokens": 80, "output_tokens": 7},
            })

        deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls, facts = fogg.decide(cfg, routes, "what is six times seven", {}, on_delta=deltas.append)
        self.assertEqual(calls, [("answer", {"text": "Forty-two."})])
        self.assertEqual(facts.get("tokens"), [55, 12])
        self.assertTrue(captured[0][0].endswith("/messages"))
        self.assertEqual(captured[0][1].get("X-api-key"), "sk-ant-test-key-1234567890")
        self.assertEqual(captured[0][1].get("Anthropic-version"), "2023-06-01")
        self.assertIn("system", captured[0][2])
        self.assertEqual(captured[0][2]["model"], "claude-opus-4-5")

        # Multimodal vision through Anthropic Messages API sends base64 image block.
        cap = {"data": b"PNGDATA", "media_type": "image/png", "scope": "window", "window": {"class": "foot", "title": "term"}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans, _ = fogg.ask_vision(cfg, cap, heard="what is this?")
        self.assertEqual(ans, "A chart showing upward growth.")
        img_block = captured[1][2]["messages"][0]["content"][0]
        self.assertEqual(img_block["type"], "image")
        self.assertEqual(img_block["source"]["media_type"], "image/png")
        self.assertEqual(img_block["source"]["data"], base64.b64encode(b"PNGDATA").decode("ascii"))

    def test_gemini_routing_streaming_vision_web_grounding_and_400_retry(self):
        import base64
        import urllib.error
        fogg.set_provider_api_key("gemini", "AIzaSyGeminiTestKey9876543210")
        cfg = {
            "model": {
                "provider": "gemini",
                "gemini": {"model": "gemini-2.5-flash", "effort": "low"},
            },
            "vision": {"enabled": True},
            "web": {"enabled": True},
        }
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        reqs = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            reqs.append((req.full_url, dict(req.header_items()), body))
            if "streamGenerateContent" in req.full_url:
                return self._fake_sse_resp([
                    'data: {"candidates": [{"content": {"parts": [{"text": "internal thought", "thought": true}]}}]}',
                    'data: {"candidates": [{"content": {"parts": [{"text": "{\\"route\\": \\"answer\\", \\"args\\": {\\"text\\": \\"Paris.\\"}}"}]}}], "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 9}}',
                ])
            if body.get("tools"):
                return self._fake_json_resp({
                    "candidates": [{"content": {"parts": [{"text": "Bitcoin is around 95000 dollars."}]}}],
                    "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 8},
                })
            return self._fake_json_resp({
                "candidates": [{"content": {"parts": [{"text": "It is a terminal window."}]}}],
                "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 6},
            })

        # 1) Streaming routing with responseMimeType=application/json + thought part filtered out.
        deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls, facts = fogg.decide(cfg, routes, "capital of France", {}, on_delta=deltas.append)
        self.assertEqual(calls, [("answer", {"text": "Paris."})])
        self.assertEqual(facts.get("tokens"), [40, 9])
        self.assertNotIn("AIzaSy", reqs[0][0])  # Key must stay in header, never URL.
        self.assertEqual(reqs[0][1].get("X-goog-api-key"), "AIzaSyGeminiTestKey9876543210")
        self.assertEqual(reqs[0][2]["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(reqs[0][2]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})
        self.assertNotIn("internal thought", "".join(deltas))

        # 2) Vision sends inlineData image block.
        cap = {"data": b"JPGDATA", "media_type": "image/jpeg", "scope": "window", "window": {"class": "foot", "title": "t"}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans, _ = fogg.ask_vision(cfg, cap, heard="what is shown?")
        self.assertEqual(ans, "It is a terminal window.")
        part0 = reqs[1][2]["contents"][0]["parts"][0]
        self.assertEqual(part0["inlineData"]["mimeType"], "image/jpeg")
        self.assertEqual(part0["inlineData"]["data"], base64.b64encode(b"JPGDATA").decode("ascii"))

        # 3) Web lookup uses native Gemini Google Search grounding.
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            web_ans, web_meta = fogg.web_lookup(cfg, "what is Bitcoin at?")
        self.assertEqual(web_ans, "Bitcoin is around 95000 dollars.")
        self.assertEqual(web_meta.get("source"), "gemini_search")
        self.assertEqual(reqs[2][2]["tools"], [{"google_search": {}}])

        # 4) Graceful HTTP 400 retry strips unsupported thinkingConfig automatically.
        attempts = []

        def fake_400_then_ok(req, timeout=None):
            b = json.loads(req.data.decode("utf-8"))
            attempts.append(b)
            if len(attempts) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error": {"message": "thinkingBudget not supported"}}'),
                )
            return self._fake_json_resp({
                "candidates": [{"content": {"parts": [{"text": '{"route": "answer", "args": {"text": "Recovered."}}'}]}}],
            })

        with mock.patch("urllib.request.urlopen", side_effect=fake_400_then_ok):
            calls_retry, _ = fogg.decide(cfg, routes, "hello", {})
        self.assertEqual(calls_retry, [("answer", {"text": "Recovered."})])
        self.assertEqual(len(attempts), 2)
        self.assertIn("thinkingConfig", attempts[0]["generationConfig"])
        self.assertNotIn("thinkingConfig", attempts[1]["generationConfig"])

    def test_openai_reasoning_openrouter_local_and_harness_on_gemini(self):
        fogg.set_provider_api_key("openai", "sk-openai-test-1234567890")
        fogg.set_provider_api_key("openrouter", "sk-or-test-1234567890")
        fogg.set_provider_api_key("gemini", "AIzaSyGeminiHarnessKey12345678")
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        seen = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            seen.append((req.full_url, dict(req.header_items()), body))
            return self._fake_json_resp({
                "choices": [{"message": {"content": '{"route": "answer", "args": {"text": "OK."}}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            })

        # OpenAI reasoning model uses max_completion_tokens + reasoning_effort and omits temperature.
        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "o4-mini", "effort": "low"}}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls, _ = fogg.decide(cfg_oai, routes, "hi", {})
        self.assertEqual(calls, [("answer", {"text": "OK."})])
        self.assertIn("max_completion_tokens", seen[0][2])
        self.assertNotIn("temperature", seen[0][2])
        self.assertEqual(seen[0][2]["reasoning_effort"], "low")
        self.assertEqual(seen[0][2]["response_format"], {"type": "json_object"})

        # OpenRouter sends HTTP-Referer and X-Title headers.
        cfg_or = {"model": {"provider": "openrouter", "openrouter": {"model": "google/gemini-2.5-flash"}}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls_or, _ = fogg.decide(cfg_or, routes, "hi", {})
        self.assertEqual(calls_or, [("answer", {"text": "OK."})])
        self.assertEqual(seen[1][1].get("X-title"), "Fogg")
        self.assertIn("Http-referer", seen[1][1])

        # Provider-agnostic voice harness tool loop works seamlessly on Gemini.
        cfg_gem_h = {
            "model": {"provider": "gemini", "gemini": {"model": "gemini-2.5-flash"}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "max_steps": 4},
        }
        step_replies = iter([
            {"candidates": [{"content": {"parts": [{"text": '{"tool": "shell", "args": {"command": "echo hello_from_gemini"}}'}]}}]},
            {"candidates": [{"content": {"parts": [{"text": '{"answer": "It printed hello from gemini."}'}]}}]},
        ])
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=None: self._fake_json_resp(next(step_replies))):
            res = fogg.harness_run(cfg_gem_h, "run echo")
        self.assertEqual(res["answer"], "It printed hello from gemini.")
        self.assertEqual(len(res["tools"]), 1)

    def test_cli_model_command_and_ui_provider_helpers(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb
        from ui import settings as ui_settings

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('[model]\nprovider = "claude"\n[model.claude]\nmodel = "opus"\n[model.gemini]\nmodel = "gemini-2.5-flash"\n')

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_model(fogg.load_config(), ["use", "gemini", "gemini-2.5-pro"])
            self.assertEqual(rc, 0)
            self.assertIn("Google Gemini", buf.getvalue())
            cfg2 = fogg.load_config()
            self.assertEqual(fogg.provider_of(cfg2), "gemini")
            self.assertEqual(cfg2["model"]["gemini"]["model"], "gemini-2.5-pro")

            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc2 = fogg.cmd_model(cfg2, ["key", "set", "gemini", "AIzaSyCliTestKey1234567890"])
            self.assertEqual(rc2, 0)
            self.assertNotIn("CliTestKey", buf2.getvalue())  # Masked in stdout!
            self.assertEqual(fogg.get_provider_api_key(cfg2, "gemini")[0], "AIzaSyCliTestKey1234567890")

            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                rc3 = fogg.cmd_model(cfg2, ["list"])
            self.assertEqual(rc3, 0)
            self.assertIn("* gemini", buf3.getvalue())

            fogg.cmd_model(cfg2, ["key", "clear", "gemini"])
            self.assertFalse(os.path.exists(fogg.provider_key_file("gemini")))

        # Settings & Onboarding UI helpers expose all 6 providers and clean key status badges.
        opts = ui_settings.provider_combo_options(include_inherit=False)
        self.assertEqual([pid for _, pid in opts], ["claude", "anthropic", "gemini", "openai", "openrouter", "local"])
        inh = ui_settings.provider_combo_options(include_inherit=True)
        self.assertEqual(inh[0][1], "")
        badge_saved, _ = ui_settings.format_key_status({"configured": True, "source": "saved", "masked": "AIza••••1234"})
        self.assertIn("Saved", badge_saved)
        badge_env, _ = ui_settings.format_key_status({"configured": True, "source": "env:GEMINI_API_KEY", "masked": "AIza••••1234"})
        self.assertIn("GEMINI_API_KEY", badge_env)

        onb_updates = ui_onb.collect_onboarding_updates({
            "provider": "gemini",
            "model_id": "gemini-2.5-pro",
            "model_effort": "low",
            "model_endpoint": "https://generativelanguage.googleapis.com/v1beta",
            "voice_enabled": True,
        })
        self.assertEqual(onb_updates[("model", "provider")], "gemini")
        self.assertEqual(onb_updates[("model.gemini", "model")], "gemini-2.5-pro")
        self.assertEqual(onb_updates[("model.gemini", "effort")], "low")

    def test_native_web_search_anthropic_openai_openrouter_and_local_fallback(self):
        import urllib.error
        fogg.set_provider_api_key("anthropic", "sk-ant-web-test-1234567890")
        fogg.set_provider_api_key("openai", "sk-oai-web-test-1234567890")
        fogg.set_provider_api_key("openrouter", "sk-or-web-test-1234567890")

        # 1) Anthropic native web_search_20250305 (non-streaming skips pre-search preamble).
        ant_reqs = []

        def fake_ant(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            ant_reqs.append((req.full_url, body))
            if body.get("stream"):
                return self._fake_sse_resp([
                    'data: {"type": "message_start", "message": {"usage": {"input_tokens": 35}}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Linux 6.18 "}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "is out."}}',
                    'data: {"type": "message_delta", "usage": {"output_tokens": 6}}',
                ])
            return self._fake_json_resp({
                "content": [
                    {"type": "text", "text": "Let me check that."},
                    {"type": "server_tool_use", "name": "web_search", "input": {"query": "latest linux kernel"}},
                    {"type": "web_search_tool_result", "content": []},
                    {"type": "text", "text": "Linux 6.18 is the latest stable kernel."},
                ],
                "usage": {"input_tokens": 40, "output_tokens": 11},
            })

        cfg_ant = {"model": {"provider": "anthropic"}, "web": {"enabled": True}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_ant):
            ans_ant, meta_ant = fogg.web_lookup(cfg_ant, "latest linux kernel")
        self.assertEqual(ans_ant, "Linux 6.18 is the latest stable kernel.")
        self.assertEqual(meta_ant.get("source"), "anthropic_search")
        self.assertEqual(ant_reqs[0][1]["tools"][0]["type"], "web_search_20250305")
        self.assertEqual(ant_reqs[0][1]["tools"][0]["name"], "web_search")

        ant_deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_ant):
            ans_ant_s, meta_ant_s = fogg.web_lookup(cfg_ant, "latest linux kernel", on_delta=ant_deltas.append)
        self.assertEqual(ans_ant_s, "Linux 6.18 is out.")
        self.assertEqual("".join(ant_deltas), "Linux 6.18 is out.")
        self.assertEqual(meta_ant_s.get("tokens"), [35, 6])

        # 2) OpenAI native Responses API web_search (streaming SSE + 400 retry stripping search_context_size).
        oai_reqs = []

        def fake_oai_stream(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            oai_reqs.append((req.full_url, body))
            return self._fake_sse_resp([
                'data: {"type": "response.created", "response": {"id": "resp_1"}}',
                'data: {"type": "response.output_text.delta", "delta": "Bitcoin is around $95,000 "}',
                'data: {"type": "response.output_text.delta", "delta": "([coingecko.com](https://coingecko.com))."}',
                'data: {"type": "response.completed", "response": {"usage": {"input_tokens": 50, "output_tokens": 14}}}',
            ])

        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "gpt-4.1-mini"}}, "web": {"enabled": True}}
        oai_deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_oai_stream):
            ans_oai, meta_oai = fogg.web_lookup(cfg_oai, "bitcoin price", on_delta=oai_deltas.append)
        self.assertEqual(ans_oai, "Bitcoin is around $95,000.")
        self.assertEqual(meta_oai.get("source"), "openai_search")
        self.assertEqual(meta_oai.get("tokens"), [50, 14])
        self.assertTrue(oai_reqs[0][0].endswith("/responses"))
        self.assertEqual(oai_reqs[0][1]["tools"], [{"type": "web_search", "search_context_size": "low"}])
        self.assertTrue(oai_reqs[0][1]["stream"])

        oai_retry_reqs = []

        def fake_oai_400_then_ok(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            oai_retry_reqs.append(body)
            if len(oai_retry_reqs) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error": {"message": "search_context_size unsupported"}}'),
                )
            return self._fake_json_resp({
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "ETH is $3,200."}]}],
                "usage": {"input_tokens": 22, "output_tokens": 7},
            })

        with mock.patch("urllib.request.urlopen", side_effect=fake_oai_400_then_ok):
            ans_oai2, meta_oai2 = fogg.web_lookup(cfg_oai, "eth price")
        self.assertEqual(ans_oai2, "ETH is $3,200.")
        self.assertEqual(meta_oai2.get("source"), "openai_search")
        self.assertEqual(len(oai_retry_reqs), 2)
        self.assertEqual(oai_retry_reqs[1]["tools"], [{"type": "web_search"}])

        # 3) OpenRouter native openrouter:web_search server tool + fallback to plugins=[{id: web}].
        or_reqs = []

        def fake_or_400_then_plugin(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            or_reqs.append((req.full_url, body))
            if len(or_reqs) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error": {"message": "server tool unsupported for model"}}'),
                )
            return self._fake_json_resp({
                "choices": [{"message": {"content": "Arsenal won 2-1."}}],
                "usage": {"prompt_tokens": 28, "completion_tokens": 6},
            })

        cfg_or = {"model": {"provider": "openrouter", "openrouter": {"model": "anthropic/claude-sonnet-4.5"}}, "web": {"enabled": True}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_or_400_then_plugin):
            ans_or, meta_or = fogg.web_lookup(cfg_or, "who won the Arsenal match")
        self.assertEqual(ans_or, "Arsenal won 2-1.")
        self.assertEqual(meta_or.get("source"), "openrouter_search")
        self.assertEqual(len(or_reqs), 2)
        self.assertEqual(or_reqs[0][1]["tools"][0]["type"], "openrouter:web_search")
        self.assertNotIn("tools", or_reqs[1][1])
        self.assertEqual(or_reqs[1][1]["plugins"], [{"id": "web", "max_results": 5}])

        # 4) Local provider returns None from web_search and cleanly falls back to DDG.
        cfg_local = {"model": {"provider": "local", "local": {"model": "llama3.2"}}, "web": {"enabled": True}}
        with mock.patch.object(fogg, "_ddg_search", return_value=["Tokyo is the capital of Japan."]), \
             mock.patch.object(fogg, "ask_text", return_value=("Tokyo.", {})):
            ans_loc, meta_loc = fogg.web_lookup(cfg_local, "capital of Japan")
        self.assertEqual(ans_loc, "Tokyo.")
        self.assertEqual(meta_loc.get("source"), "ddg")

    def test_voice_model_route_status_list_and_live_switch(self):
        import providers as prov_mod

        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src, \
                open(self.cfg_path, "w", encoding="utf-8") as dst:
            dst.write(src.read())

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertIn("model", routes)
            self.assertEqual(routes["model"]["action"], "model")

            # Resolver handles spoken provider aliases, model-only aliases, combined inputs, custom IDs, and unknown names.
            r1 = prov_mod.resolve_provider_and_model(cfg, provider="Open AI", config_dir=self.cfg_dir)
            self.assertEqual((r1["ok"], r1["provider"]), (True, "openai"))
            r2 = prov_mod.resolve_provider_and_model(cfg, model="Opus 5.5", config_dir=self.cfg_dir)
            self.assertEqual((r2["ok"], r2["provider"], r2["model"]), (True, "claude", "opus"))
            r3 = prov_mod.resolve_provider_and_model(cfg, model="sonnet", config_dir=self.cfg_dir)
            self.assertEqual((r3["ok"], r3["provider"], r3["model"]), (True, "claude", "sonnet"))
            r4 = prov_mod.resolve_provider_and_model(cfg, provider="openai gpt-4.1", config_dir=self.cfg_dir)
            self.assertEqual((r4["ok"], r4["provider"], r4["model"]), (True, "openai", "gpt-4.1"))
            r5 = prov_mod.resolve_provider_and_model(cfg, provider="gemini", model="gemini-4-neon", config_dir=self.cfg_dir)
            self.assertEqual((r5["ok"], r5["provider"], r5["model"]), (True, "gemini", "gemini-4-neon"))
            r6 = prov_mod.resolve_provider_and_model(cfg, provider="claude", model="claude-opus-4-5-20251101", config_dir=self.cfg_dir)
            self.assertEqual((r6["ok"], r6["provider"], r6["model"]), (True, "claude", "claude-opus-4-5-20251101"))
            r7 = prov_mod.resolve_provider_and_model(cfg, model="Neon", config_dir=self.cfg_dir)
            self.assertFalse(r7["ok"])
            self.assertEqual(r7["error"], "unknown")

            # 1) Status & list via voice route.
            cfg["voice"] = {"enabled": False}
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "status"})], {"model_ms": 10})):
                ev_status = fogg.handle(cfg, "what model are you using?")
            self.assertIn("Claude Code", ev_status["did"][0]["answer"])
            self.assertIn("opus", ev_status["did"][0]["answer"])

            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "list"})], {"model_ms": 10})):
                ev_list = fogg.handle(cfg, "list available providers")
            list_ans = ev_list["did"][0]["answer"]
            self.assertIn("Claude Code", list_ans)
            self.assertIn("Gemini", list_ans)
            self.assertIn("Local", list_ans)

            # 2) Dry run never modifies config.toml.
            dry_res = fogg.model_run(cfg, op="switch", model="sonnet", dry=True)
            self.assertIn("Would switch", dry_res["label"])
            self.assertEqual(fogg.provider_default_model(fogg.load_config(), "claude"), "opus")

            # 3) Live voice switch to Sonnet updates config.toml and confirms concisely.
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "model": "sonnet"})], {"model_ms": 10})):
                ev_sonnet = fogg.handle(cfg, "switch to sonnet")
            self.assertTrue(ev_sonnet["did"][0].get("model_switched"))
            self.assertIn("Switched to Claude Code with sonnet", ev_sonnet["did"][0]["answer"])
            cfg2 = fogg.load_config()
            cfg2["voice"] = {"enabled": False}
            self.assertEqual(fogg.provider_of(cfg2), "claude")
            self.assertEqual(fogg.provider_default_model(cfg2, "claude"), "sonnet")

            # 4) Switching to a provider missing its API key refuses cleanly so voice control is never bricked.
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
                with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "provider": "gemini"})], {"model_ms": 10})):
                    ev_nokey = fogg.handle(cfg2, "switch to Gemini")
            self.assertFalse(ev_nokey["did"][0].get("model_switched"))
            self.assertIn("no API key", ev_nokey["did"][0]["answer"])
            self.assertEqual(fogg.provider_of(fogg.load_config()), "claude")

            # 5) Once API key is set, switching to Gemini 2.5 Pro updates config.toml live.
            fogg.set_provider_api_key("gemini", "AIzaSyVoiceSwitchTestKey123456")
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "model": "Gemini 2.5 Pro"})], {"model_ms": 10})):
                ev_gem = fogg.handle(cfg2, "switch to Gemini 2.5 Pro")
            self.assertTrue(ev_gem["did"][0].get("model_switched"))
            self.assertIn("Switched to Gemini with gemini-2.5-pro", ev_gem["did"][0]["answer"])
            cfg3 = fogg.load_config()
            cfg3["voice"] = {"enabled": False}
            self.assertEqual(fogg.provider_of(cfg3), "gemini")
            self.assertEqual(fogg.provider_default_model(cfg3, "gemini"), "gemini-2.5-pro")

            # 6) Switching back by spoken model alias "Opus 5.5" switches back to Claude Code + opus.
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "model": "Opus 5.5"})], {"model_ms": 10})):
                ev_opus = fogg.handle(cfg3, "use Opus 5.5")
            self.assertTrue(ev_opus["did"][0].get("model_switched"))
            cfg4 = fogg.load_config()
            cfg4["voice"] = {"enabled": False}
            self.assertEqual(fogg.provider_of(cfg4), "claude")
            self.assertEqual(fogg.provider_default_model(cfg4, "claude"), "opus")

            # 7) Unknown provider/model like "Neon" keeps active config intact and lists available providers.
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "provider": "Neon"})], {"model_ms": 10})):
                ev_unk = fogg.handle(cfg4, "switch to Neon")
            self.assertFalse(ev_unk["did"][0].get("model_switched"))
            self.assertIn("Neon", ev_unk["did"][0]["answer"])
            self.assertIn("Claude Code", ev_unk["did"][0]["answer"])
            self.assertEqual(fogg.provider_of(fogg.load_config()), "claude")

    def test_speaking_info_and_kind_tagging(self):
        # Supports both tagged "{pid} {kind}\n{words}" and legacy "{pid}\n{words}".
        fogg.write("speaking", f"{os.getpid()} answer\nHello world.")
        self.assertTrue(fogg.speaking_now())
        self.assertEqual(fogg.speaking_kind(), "answer")
        self.assertEqual(fogg.speaking_words(), "Hello world.")

        fogg.write("speaking", f"{os.getpid()} recording\nExternal audio.")
        self.assertTrue(fogg.speaking_now())
        self.assertEqual(fogg.speaking_kind(), "recording")
        self.assertEqual(fogg.speaking_words(), "External audio.")

        fogg.write("speaking", f"{os.getpid()}\nLegacy text.")
        self.assertTrue(fogg.speaking_now())
        self.assertEqual(fogg.speaking_kind(), "")
        self.assertEqual(fogg.speaking_words(), "Legacy text.")
        fogg.remove("speaking")
        self.assertFalse(fogg.speaking_now())

    def test_barge_in_voice_route_and_cli(self):
        import shutil
        import tomllib
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertIn("barge_in", routes)
            route = routes["barge_in"]

            # Status reports auto with AEC when echo-cancelled source is present.
            with mock.patch.object(fogg, "aec_device", return_value=fogg.AEC_SOURCE), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False):
                st = fogg.perform(cfg, route, {"state": "status"}, "is interruption on?")
                self.assertEqual(st["kind"], "answer")
                self.assertIn("auto with echo cancellation", st["answer"])

            # Status reports auto with headphones when no AEC is present but headphones are active.
            with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=True):
                st_hp = fogg.perform(cfg, route, {"state": "status"}, "is interruption on?")
                self.assertIn("auto with headphones", st_hp["answer"])

            # Status reports off when auto and neither AEC nor headphones are detected.
            with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False):
                st_no_aec = fogg.perform(cfg, route, {"state": "status"}, "is barge-in on?")
                self.assertIn("no echo-cancelled mic", st_no_aec["answer"])

            # Dry-run does not modify config on disk or in memory.
            dry = fogg.perform(cfg, route, {"state": "off"}, "turn off interruption", dry=True)
            self.assertEqual(dry["answer"], "Would turn voice interruption off.")
            self.assertEqual(cfg["wake"]["barge_in"], "auto")

            # Turning off persists to disk and updates live cfg.
            res_off = fogg.perform(cfg, route, {"state": "off"}, "turn off barge-in")
            self.assertEqual(res_off["answer"], "Voice interruption turned off.")
            self.assertIs(cfg["wake"]["barge_in"], False)
            with open(cfg_path, "rb") as fh:
                self.assertIs(tomllib.load(fh)["wake"]["barge_in"], False)
            self.assertEqual(fogg.perform(cfg, route, {}, "barge-in status")["answer"], "Voice interruption is off.")

            # Toggle flips from off -> on (True).
            res_tog = fogg.perform(cfg, route, {"state": "toggle"}, "toggle interruption")
            self.assertEqual(res_tog["answer"], "Voice interruption turned on.")
            self.assertIs(cfg["wake"]["barge_in"], True)
            self.assertEqual(fogg.perform(cfg, route, {"state": "status"}, "status")["answer"], "Voice interruption is on.")

            # Auto mode persists cleanly.
            res_auto = fogg.perform(cfg, route, {"state": "auto"}, "set barge-in to auto")
            self.assertEqual(res_auto["answer"], "Voice interruption set to auto.")
            self.assertEqual(cfg["wake"]["barge_in"], "auto")

            # CLI `fogg wake barge-in off|status` works.
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = fogg.cmd_wake(["barge-in", "off"], cfg)
            self.assertEqual(rc, 0)
            self.assertIn("Voice interruption turned off.", out.getvalue())
            self.assertIs(cfg["wake"]["barge_in"], False)

            # Invalid state raises Problem.
            with self.assertRaises(fogg.Problem):
                fogg.barge_in_run(cfg, state="bogus")

            # Full handle() turn executes voice command.
            with mock.patch.object(fogg, "RUN", tmp.name), \
                 mock.patch.object(fogg, "STATE_DIR", tmp.name), \
                 mock.patch.object(fogg, "decide", return_value=([("barge_in", {"state": "on"})], {"model_ms": 5})), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "cue"), \
                 mock.patch.object(fogg, "voice_enabled", return_value=False):
                ev = fogg.handle(cfg, "let me interrupt you", facts={"wake": True}, window={"class": "foot", "title": "~"})
            self.assertEqual(ev["did"][0]["answer"], "Voice interruption turned on.")
            self.assertIs(cfg["wake"]["barge_in"], True)

    def test_cmd_listen_barge_in_over_talk_key_answer_echo_and_recording(self):
        # End-to-end offline simulation of barge-in inside cmd_listen():
        # 1) Talk-key answer playing (speaking kind='answer', turn=None): user speaks WITHOUT
        #    wake word ("What do you think?") -> hush='pause' then 'stop', overlay switches to
        #    listening + immediate partial, and handle() receives the interrupting utterance.
        # 2) Speaker echo over fogg's answer (stops immediately on pause, matches speaking words):
        #    rejected -> hush='go', handle() is NOT called.
        # 3) User speaks in silence AFTER pause, even repeating words from fogg's question
        #    ("switch to lowering") -> accepted -> hush='stop', handle() receives it.
        # 4) External `fogg speak` recording (speaking kind='recording'): speaking without wake
        #    word is rejected (hush='go'), while speaking with wake word ("Fogg, stop") stops it.
        # 5) barge_in=False ignores speech over fogg's voice completely (no hush written).
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir = os.path.join(tmp.name, "run")
        state_dir = os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            return array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            ).tobytes()

        def run_scenario(cfg_wake, speaking_content, audio_bytes, transcripts, *, expect_clear_on_stop=True,
                         headphones=False, pending_confirm=False):
            hush_history = []
            handled = []
            orig_write = fogg.write

            def spy_write(name, text=""):
                if name == "hush":
                    hush_history.append(str(text))
                    if str(text) == "stop" and expect_clear_on_stop:
                        # Simulate the speaking process exiting promptly on hush=stop.
                        fogg.remove("speaking")
                return orig_write(name, text)

            it = iter(transcripts)

            def fake_whisper(w, pcm, timeout=30):
                return next(it, "")

            def fake_handle(cfg, text, **kwargs):
                handled.append(text)
                return {"heard": text, "spoken": False, "did": [{"route": "answer", "args": {"text": "Ok."}}]}

            fake_source = mock.MagicMock()
            fake_source.stdout = io.BytesIO(audio_bytes)
            fake_source.poll.return_value = None

            cfg = {
                "wake": {
                    "words": ["fogg", "fog"],
                    "device": fogg.AEC_SOURCE,
                    "loudness": 2.0,
                    "min_level": 0.0003,
                    "check_s": 0.65,
                    "pause_s": 0.3,
                    "unfinished_s": 0.0,
                    "converse_s": 0,
                    "ask_s": 0,
                    "barge_in": "auto",
                    "barge_x": 1.8,
                    "url": "http://127.0.0.1:1/inference",
                    **cfg_wake,
                },
                "subtitles": {"enabled": True, "max_chars": 280, "interval_ms": 500, "min_audio_ms": 500},
                "speech": {"stream": False},
                "overlay": {"show_heard": True, "done_ms": 300},
                "voice": {"enabled": False},
                "sounds": {"enabled": False},
                "audio": {"pause_other": False},
            }

            overlay_srv.messages.clear()
            with mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "STATE_DIR", state_dir), \
                 mock.patch.object(fogg, "SOCK", sock_path), \
                 mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:1/inference"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=headphones), \
                 mock.patch.object(fogg, "whisper_text", side_effect=fake_whisper), \
                 mock.patch.object(fogg, "handle", side_effect=fake_handle), \
                 mock.patch.object(fogg, "ready_brain", return_value=None), \
                 mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
                 mock.patch.object(fogg, "audio_hold"), \
                 mock.patch.object(fogg, "audio_release"), \
                 mock.patch.object(fogg, "other_audio_playing", return_value=False), \
                 mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
                 mock.patch.object(fogg, "write", side_effect=spy_write), \
                 mock.patch("subprocess.Popen", return_value=fake_source):
                if pending_confirm:
                    fogg.save_pending_confirmation(
                        cfg, [("lock", {})], "lock computer", {},
                        {"prompt": "Lock computer? Say yes to confirm.", "summary": "lock", "reason": "lock"},
                    )
                else:
                    fogg.clear_pending_confirmation()
                orig_write("speaking", speaking_content)
                orig_write("hush", "")
                fogg.remove("hush")
                rc = fogg.cmd_listen(cfg, [])
                fogg.clear_pending_confirmation()
                fogg.remove("speaking")
                fogg.remove("hush")
            time.sleep(0.08)
            return rc, hush_history, handled, list(overlay_srv.messages)

        pid = os.getpid()

        # 1) Talk-key answer interrupted without wake word.
        audio_talk_key = (
            tone_frames(6, 2)      # quiet start -> detects speaking
            + tone_frames(18, 200) # user speaks "What do you think?" over TTS
            + tone_frames(20, 2)   # pause -> confirms barge-in & submits turn
        )
        rc, hushes, handled, msgs = run_scenario(
            {}, f"{pid} answer\nShould I fix it, switch to lowering, or remove auto-mute?",
            audio_talk_key, ["What do you think?", "What do you think?"],
        )
        self.assertEqual(rc, 1)  # EOF on fake mic
        self.assertEqual(hushes[:2], ["pause", "stop"])
        self.assertEqual(handled, ["What do you think?"])
        self.assertTrue(any(m.get("state") == "partial" and "What do you think?" in m.get("text", "") for m in msgs))

        # 2) Brief echo that stops immediately upon pause is rejected and resumes TTS (hush='go').
        audio_echo = (
            tone_frames(6, 2)
            + tone_frames(8, 200)  # triggers hush='pause' on frame 7, then stops immediately (echo gone)
            + tone_frames(18, 2)   # quiet after pause -> echo_of() rejects it
        )
        _, hushes_e, handled_e, _ = run_scenario(
            {}, f"{pid} answer\nThe quick brown fox jumps over the lazy dog.",
            audio_echo, ["quick brown fox jumps"],
        )
        self.assertEqual(hushes_e, ["pause", "go"])
        self.assertEqual(handled_e, [])

        # 3) User speaking continuously AFTER pause (loud_after_pause >= 4) repeating a phrase
        #    from fogg's question is accepted (NOT falsely rejected as echo).
        audio_repeat = (
            tone_frames(6, 2)
            + tone_frames(20, 200) # stays loud well past hush='pause' + 5 frames
            + tone_frames(20, 2)
        )
        _, hushes_r, handled_r, _ = run_scenario(
            {}, f"{pid} answer\nShould I fix it, switch to lowering, or remove auto-mute?",
            audio_repeat, ["switch to lowering", "switch to lowering"],
        )
        self.assertEqual(hushes_r[:2], ["pause", "stop"])
        self.assertEqual(handled_r, ["switch to lowering"])

        # 4) External recording requires wake word: without wake word -> hush='go'; with wake word -> hush='stop'.
        _, hushes_rec_no, handled_rec_no, _ = run_scenario(
            {}, f"{pid} recording\nExternal audio playing.",
            audio_talk_key, ["hello there"],
        )
        self.assertEqual(hushes_rec_no, ["pause", "go"])
        self.assertEqual(handled_rec_no, [])

        _, hushes_rec_yes, handled_rec_yes, _ = run_scenario(
            {}, f"{pid} recording\nExternal audio playing.",
            audio_talk_key, ["Fogg, stop that", "Fogg, stop that"],
        )
        self.assertEqual(hushes_rec_yes[:2], ["pause", "stop"])
        self.assertEqual(handled_rec_yes, ["stop that"])

        # 5) barge_in=False disables interruption cleanly.
        _, hushes_off, handled_off, _ = run_scenario(
            {"barge_in": False}, f"{pid} answer\nLong spoken answer.",
            audio_talk_key, ["What do you think?", "What do you think?"],
        )
        self.assertEqual(hushes_off, [])
        self.assertEqual(handled_off, [])

        # 6) Garbled AEC echo (non-matching Whisper output like "Park." / "My dog.")
        #    that stops as soon as fogg pauses playback is rejected as echo without
        #    triggering a self-interruption loop, raises the adaptive echo floor so
        #    a repeat echo at the same level doesn't even pause TTS again, and still
        #    lets a louder real speaker barge in cleanly.
        audio_garbled_echo_then_human = (
            tone_frames(6, 2)
            + tone_frames(8, 200)   # 1st echo burst -> pauses, vanishes immediately -> hush='go', learns echo floor
            + tone_frames(18, 2)
            + tone_frames(12, 200)  # 2nd echo burst at same level -> ignored completely (no pause!)
            + tone_frames(12, 2)
            + tone_frames(20, 500)  # real human louder than echo floor, keeps talking past pause -> hush='stop'
            + tone_frames(20, 2)
        )
        _, hushes_ge, handled_ge, _ = run_scenario(
            {}, f"{pid} answer\nBarge-in stops me whenever it hears speech or noise over my voice.",
            audio_garbled_echo_then_human,
            ["Stop that now.", "Stop that now."],
        )
        self.assertEqual(hushes_ge, ["pause", "go", "pause", "stop"])
        self.assertEqual(handled_ge, ["Stop that now."])

        # 7) Short reply finishing naturally while hushed from echo (loud_after_pause == 0)
        #    must NOT promote the captured echo into phase='awake' or trigger handle().
        orig_write = fogg.write
        hush_short = []
        handled_short = []
        short_frames = [0]

        def short_spy_write(name, text=""):
            if name == "hush":
                hush_short.append(str(text))
                if str(text) == "pause":
                    # Simulate short TTS clip finishing right after pause fires.
                    fogg.remove("speaking")
            return orig_write(name, text)

        audio_short_echo = (
            tone_frames(6, 2)
            + tone_frames(8, 200)   # triggers hush='pause', then speaking exits immediately
            + tone_frames(30, 2)    # quiet after TTS ends
        )
        fake_src_short = mock.MagicMock()
        fake_src_short.stdout = io.BytesIO(audio_short_echo)
        fake_src_short.poll.return_value = None
        cfg_short = {
            "wake": {
                "words": ["fogg", "fog"],
                "device": fogg.AEC_SOURCE,
                "loudness": 2.0,
                "min_level": 0.0003,
                "check_s": 0.65,
                "pause_s": 0.3,
                "unfinished_s": 0.0,
                "converse_s": 0,
                "ask_s": 0,
                "barge_in": "auto",
                "barge_x": 1.8,
                "url": "http://127.0.0.1:1/inference",
            },
            "subtitles": {"enabled": True, "max_chars": 280, "interval_ms": 500, "min_audio_ms": 500},
            "speech": {"stream": False},
            "overlay": {"show_heard": True, "done_ms": 300},
            "voice": {"enabled": False},
            "sounds": {"enabled": False},
            "audio": {"pause_other": False},
        }
        with mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "STATE_DIR", state_dir), \
             mock.patch.object(fogg, "SOCK", sock_path), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:1/inference"), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False), \
             mock.patch.object(fogg, "whisper_text", return_value="All right."), \
             mock.patch.object(fogg, "handle", side_effect=lambda *a, **k: handled_short.append(a[1])), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
             mock.patch.object(fogg, "write", side_effect=short_spy_write), \
             mock.patch("subprocess.Popen", return_value=fake_src_short):
            orig_write("speaking", f"{pid} answer\nAnytime.")
            fogg.remove("hush")
            fogg.cmd_listen(cfg_short, [])
            fogg.remove("speaking")
            fogg.remove("hush")
        self.assertEqual(hush_short, ["pause"])
        self.assertEqual(handled_short, [])

        # 8) On headphones without AEC, barge_in='auto' is active, triggers faster (~120 ms),
        #    accepts crisp short replies ("Yes") without dropping them as echo, and preserves
        #    Fogg's reply text in the listening overlay message.
        audio_short_hp = (
            tone_frames(6, 2)
            + tone_frames(6, 200)   # 180ms crisp "Yes" (ends during drain window)
            + tone_frames(20, 2)
        )
        _, hushes_hp, handled_hp, msgs_hp = run_scenario(
            {"device": "@DEFAULT_SOURCE@"},
            f"{pid} answer\nRun the second test?",
            audio_short_hp,
            ["Yes", "Yes"],
            headphones=True,
        )
        self.assertEqual(hushes_hp[:2], ["pause", "stop"])
        self.assertEqual(handled_hp, ["Yes"])
        self.assertTrue(any(
            m.get("state") == "listening" and m.get("text") == "Run the second test?" and m.get("kind") == "answer"
            for m in msgs_hp
        ))

        # 9) Over AEC speakers while a safety confirmation is pending, a crisp short "Yes"
        #    is rescued instead of dropped as echo, while garbled echo ("Park.") is still rejected.
        audio_short_confirm = (
            tone_frames(6, 2)
            + tone_frames(8, 200)   # 240ms crisp "Yes"
            + tone_frames(20, 2)
        )
        _, hushes_cy, handled_cy, _ = run_scenario(
            {}, f"{pid} answer\nLock computer? Say yes to confirm.",
            audio_short_confirm, ["Yes", "Yes"],
            headphones=False, pending_confirm=True,
        )
        self.assertEqual(hushes_cy[:2], ["pause", "stop"])
        self.assertEqual(handled_cy, ["Yes"])

        _, hushes_ce, handled_ce, _ = run_scenario(
            {}, f"{pid} answer\nLock computer? Say yes to confirm.",
            audio_short_confirm, ["Park."],
            headphones=False, pending_confirm=True,
        )
        self.assertEqual(hushes_ce, ["pause", "go"])
        self.assertEqual(handled_ce, [])

    def test_sink_looks_like_headphones_classification(self):
        self.assertFalse(fogg._sink_looks_like_headphones({
            "name": "alsa_output.pci-0000_30_00.6.analog-stereo",
            "description": "Ryzen HD Audio Controller Analog Stereo",
            "active_port": "analog-output-lineout",
            "properties": {"device.icon_name": "audio-card-analog"},
        }))
        self.assertFalse(fogg._sink_looks_like_headphones({
            "name": "alsa_output.pci-0000_10_00.1.hdmi-stereo",
            "description": "GA102 HDMI [LEN P27u-10]",
            "active_port": "hdmi-output-0",
            "properties": {"device.icon_name": "audio-card-analog"},
        }))
        self.assertTrue(fogg._sink_looks_like_headphones({
            "name": "alsa_output.pci-0000_30_00.6.analog-stereo",
            "description": "Ryzen HD Audio Controller Analog Stereo",
            "active_port": "analog-output-headphones",
            "properties": {"device.icon_name": "audio-card-analog"},
        }))
        self.assertTrue(fogg._sink_looks_like_headphones({
            "name": "bluez_output.AA_BB_CC.1",
            "description": "WH-1000XM5",
            "active_port": "headphone-output",
            "properties": {"device.form_factor": "headphone"},
        }))
        self.assertFalse(fogg._sink_looks_like_headphones({
            "name": "bluez_output.11_22_33.1",
            "description": "JBL Flip Speaker",
            "active_port": "speaker-output",
            "properties": {"device.form_factor": "speaker"},
        }))
        self.assertTrue(fogg._sink_looks_like_headphones({
            "name": "alsa_output.usb-HyperX_Cloud-00.analog-stereo",
            "description": "HyperX Cloud Headset",
            "active_port": "analog-output",
            "properties": {"device.form_factor": "headset"},
        }))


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


class TestCrashRecoveryAndBugReporting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def _cfg(self):
        return {
            "voice": {"enabled": False},
            "overlay": {"show_heard": True, "done_ms": 1300},
            "safety": {"confirm_timeout_s": 30},
            "harness": {"enabled": True, "cwd": self.tmp.name},
            "route": [
                {"name": "harness", "action": "harness", "args": {"task": "task"}},
                {"name": "launch", "action": "launch", "args": {"name": "name"}},
                {"name": "bug_report", "action": "bug_report", "args": {
                    "op": {"optional": True}, "notes": {"optional": True},
                    "target": {"optional": True}, "bug_id": {"optional": True},
                }},
            ],
        }

    def test_timeout_speaks_gracefully_records_bug_and_voice_yes_or_t3_reports_it(self):
        cfg = self._cfg()
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "do slow thing"})], {"model_ms": 20})), \
             mock.patch.object(fogg, "harness_run", side_effect=fogg.Problem("Voice harness timed out after 120 s")):
            ev = fogg.handle(cfg, "set archive shortcut on T3 Code", window={"class": "t3code", "title": "T3"})

        self.assertTrue(ev.get("bug_report_offer"))
        self.assertTrue(ev.get("confirmation_pending"))
        bid = ev.get("bug_report_id")
        self.assertTrue(bid.startswith("bug-"))
        rep = fogg.latest_bug_report(only_open=True)
        self.assertEqual(rep["id"], bid)
        self.assertEqual(rep["kind"], "timeout")

        # Follow-up stays armed as a confirm turn carrying bug_id for the overlay button.
        out = fogg.followup_outcome(cfg, ev)
        self.assertEqual(out["mode"], "confirm")
        self.assertTrue(out["confirm"])
        self.assertEqual(out["bug_id"], bid)
        self.assertIn("timed out", out["text"].lower())

        # Overlay message includes the friendly message and clickable bug_id.
        last_msg = self.server.messages[-1]
        self.assertEqual(last_msg["bug_id"], bid)
        self.assertIn("timed out", last_msg["text"].lower())

        # Saying "report it" with self_improve off opens a pre-filled redacted GitHub issue directly (1-click, no GTK window).
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            ev_yes = fogg.handle(cfg, "report it", window={"class": "t3code", "title": "T3"})
        m_spawn.assert_called_once()
        launched = m_spawn.call_args[0][0]
        self.assertEqual(launched[0], "/usr/bin/xdg-open")
        self.assertIn("/issues/new?", launched[1])
        self.assertIn("Voice+harness+timed+out", launched[1])
        self.assertTrue(ev_yes["did"][0].get("silent"))
        self.assertEqual(ev_yes["did"][0].get("bug_report_action"), "github")
        self.assertEqual(fogg.latest_bug_report()["status"], "reported")
        self.assertIsNone(fogg.latest_bug_report(only_open=True))

        # Re-arm offer with self_improve enabled -> saying "report it" auto-routes straight to T3 Code.
        cfg_si = {**cfg, "self_improve": {"enabled": True, "repo": self.tmp.name}}
        rep_si = fogg.record_bug_report(
            cfg_si, kind="timeout", error="Voice harness timed out after 120 s",
            error_type="TimeoutError", heard="retry", route="harness",
        )
        fogg._deliver_failure_gracefully(cfg_si, {"heard": "retry"}, rep_si, "That timed out. Want to report it?")
        with mock.patch.object(fogg, "evolve_enqueue", return_value="/tmp/p.json") as m_ev:
            ev_si = fogg.handle(cfg_si, "report it", window={"class": "t3code", "title": "T3"})
        m_ev.assert_called_once()
        self.assertIn("T3 Code", ev_si["did"][0]["answer"])
        self.assertEqual(ev_si["did"][0].get("bug_report_action"), "t3")
        self.assertEqual(fogg.latest_bug_report()["status"], "reported")
        self.assertIsNone(fogg.latest_bug_report(only_open=True))

        # Re-arm offer with self_improve off and explicitly say "send it to T3 Code" -> dispatches straight to evolve_enqueue.
        rep_t3 = fogg.record_bug_report(
            cfg, kind="timeout", error="Voice harness timed out after 120 s",
            error_type="TimeoutError", heard="retry", route="harness",
        )
        fogg._deliver_failure_gracefully(cfg, {"heard": "retry"}, rep_t3, "That timed out. Want to report it?")
        with mock.patch.object(fogg, "evolve_enqueue", return_value="/tmp/p.json") as m_ev:
            ev_t3 = fogg.handle(cfg, "send it to T3 Code", window={"class": "t3code", "title": "T3"})
        m_ev.assert_called_once()
        self.assertIn("T3 Code", ev_t3["did"][0]["answer"])
        self.assertEqual(fogg.latest_bug_report()["status"], "reported")
        self.assertIsNone(fogg.latest_bug_report(only_open=True))

    def test_unhandled_crash_in_handle_and_finish_never_crashes_and_redacts_secrets(self):
        cfg = self._cfg()
        secret = "sk-ant-supersecretkey1234567890"
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "explode"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "harness_run", side_effect=KeyError(f"boom {secret}")):
            ev = fogg.handle(cfg, "do something", window={"class": "foot", "title": "~"})

        self.assertTrue(ev.get("bug_report_offer"))
        rep = fogg.latest_bug_report()
        self.assertEqual(rep["kind"], "bug")
        self.assertEqual(rep["error_type"], "KeyError")
        self.assertNotIn(secret, rep["error"])
        self.assertNotIn(secret, rep["traceback"])
        self.assertIn("[REDACTED]", rep["error"])
        self.assertIn("hit a bug", ev["bug_report_prompt"].lower())

        # Saying "no" dismisses politely with "Okay.".
        ev_no = fogg.handle(cfg, "no", window={"class": "foot", "title": "~"})
        self.assertTrue(ev_no.get("confirmation_cancelled"))
        self.assertEqual(self.server.messages[-1]["text"], "Okay.")

        # Unexpected crash inside finish() is caught cleanly (never raises out of finish).
        fogg.write("recording", "9999")
        with mock.patch.object(fogg, "handle", side_effect=RuntimeError("unexpected finish boom")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "can_reply_listen", return_value=False):
            fogg.finish(cfg, session="9999", preheard="crash finish")
        rep2 = fogg.latest_bug_report()
        self.assertEqual(rep2["kind"], "bug")
        self.assertIn("unexpected finish boom", rep2["error"])

        # Ordinary user-facing Problem (missing app) does NOT record a bug report or nag.
        fogg.clear_bug_reports()
        with mock.patch.object(fogg, "decide", return_value=([("launch", {"name": "no-such-app"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "desktop_apps", return_value=[]):
            ev_user = fogg.handle(cfg, "open no-such-app", window={"class": "foot", "title": "~"})
        self.assertFalse(ev_user.get("bug_report_offer"))
        self.assertIsNone(fogg.latest_bug_report())
        self.assertEqual(self.server.messages[-1]["state"], "error")

    def test_bug_report_cli_ui_helpers_tray_and_overlay(self):
        import sys
        import tomllib
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import tray as ui_tray

        # Simplified 1-click bug reporting drops the legacy GTK form window.
        self.assertFalse(os.path.exists(os.path.join(HERE, "ui", "bug_report.py")))

        cfg = self._cfg()
        rep = fogg.record_bug_report(
            cfg, kind="timeout", error="Voice harness timed out after 120 s",
            error_type="TimeoutError", heard="bind archive key", route="harness",
        )
        md = fogg.format_bug_report_markdown(rep, notes="Happened twice on T3 Code")
        self.assertIn("Happened twice on T3 Code", md)
        gh_url = fogg.build_github_issue_url(rep, notes="Happened twice on T3 Code")
        self.assertIn("/issues/new?", gh_url)
        self.assertIn("Voice+harness+timed+out", gh_url)

        # Auto-select T3 falls back cleanly to GitHub if T3 submit fails.
        cfg_si = {**cfg, "self_improve": {"enabled": True, "repo": self.tmp.name}}
        with mock.patch.object(fogg, "submit_bug_to_t3", side_effect=fogg.Problem("t3 unavailable")), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn") as m_fb:
            res_fb = fogg.bug_report_run(cfg_si, op="open", bug_id=rep["id"])
        m_fb.assert_called_once()
        self.assertEqual(res_fb.get("bug_report_action"), "github")

        # CLI open --bug ID / list / show / copy / clear / help.
        copied = []
        opened = []
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, *a, **kw: opened.append(argv)), \
             mock.patch.object(fogg, "write_clipboard", side_effect=copied.append):
            self.assertEqual(fogg.cmd_bug(["--help"]), 0)
            self.assertEqual(fogg.cmd_bug(["open", "--bug", rep["id"]]), 0)
            self.assertEqual(fogg.cmd_bug(["list"]), 0)
            self.assertEqual(fogg.cmd_bug(["show", rep["id"]]), 0)
            self.assertEqual(fogg.cmd_bug(["copy", rep["id"]]), 0)
            self.assertEqual(fogg.cmd_bug(["clear"]), 0)
        out_txt = buf.getvalue()
        self.assertIn("Usage: fogg bug", out_txt)
        self.assertIn(rep["id"], out_txt)
        self.assertTrue(opened and "/issues/new?" in opened[0][1])
        self.assertTrue(copied and "Voice harness timed out" in copied[0])
        self.assertIsNone(fogg.latest_bug_report())

        # Tray menu only surfaces Report Last Bug contextually when an open bug exists.
        m_clean = ui_tray.build_menu_spec({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25, "has_open_bug": False})
        m_bug = ui_tray.build_menu_spec({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25, "has_open_bug": True})
        self.assertFalse(any(x.get("action") == "bug_report" for x in m_clean))
        self.assertEqual(next(x for x in m_bug if x.get("action") == "bug_report")["label"], "Report Last Bug")

        # Overlay QML wires bugId, Report bug button, and openBugReport; config.toml defines bug_report route.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        self.assertIn("property string bugId", qml)
        self.assertIn("id: reportBtn", qml)
        self.assertIn("openBugReport()", qml)

        with open(os.path.join(HERE, "config.toml"), "rb") as f:
            cfg_toml = tomllib.load(f)
        self.assertIn("bug_report", fogg.routes_of(cfg_toml))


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

        # 2. detect_ready_provider auto-detects env API key when Claude is not signed in.
        cfg = {"model": {"provider": "claude", "gemini": {"api_key_env": "GEMINI_API_KEY"}}}
        with mock.patch.object(fogg, "claude_auth_status", return_value={"installed": False, "logged_in": False}), \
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

        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value={"model": {"provider": "claude"}, "subtitles": {"model": "auto", "gpu": False}, "voice": {"url": "http://127.0.0.1:8177/stream"}}), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
             mock.patch.object(fogg, "install_stt", return_value=0) as m_stt, \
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
        m_stt.assert_called_once()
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
             mock.patch.object(fogg, "stt_userspace_running", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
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
            "subtitles": {"enabled": True, "model": fake_model, "gpu": False},
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
        }

        # 1. `fogg init` starts/installs native fogg-stt even when voxtype is installed,
        # and does not re-prompt when Kokoro is already installing in the background.
        out1 = []
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True) as m_ov, \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=base_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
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

        # 2. If install_stt fails while voxtype is available, `fogg init` degrades gracefully.
        out2 = []
        with mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=os.path.join(self.tmp.name, "config.toml")), \
             mock.patch.object(fogg, "load_config", return_value=base_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=""), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "install_stt", side_effect=fogg.Problem("offline")), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc2 = fogg.cmd_init(base_cfg, ["--no-tutorial"], input_fn=lambda _p: "n", output_fn=out2.append)
        self.assertEqual(rc2, 0)
        self.assertTrue(any("voxtype: idle" in ln for ln in out2))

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
             mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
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

        # 5. Installer scripts auto-enable easternvikings.fogg, migrate legacy suns.fogg, support --no-init / --ensure-services, and install wtype.
        with open(os.path.join(HERE, "bin", "install"), encoding="utf-8") as fh:
            bin_inst = fh.read()
        self.assertIn("PLUGIN_FRESHLY_ENABLED", bin_inst)
        self.assertIn("omarchy plugin enable easternvikings.fogg", bin_inst)
        self.assertIn("PLUGIN_MIGRATED", bin_inst)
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
            self.assertFalse(fogg._barge_hold_eligible_locked("idle", False, True, cfg={}))
            self.assertFalse(fogg._fogg_is_active_locked("idle", False, True, cfg={}))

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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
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

        def driver():
            for _ in range(40):
                if ipc_ctl.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.10)
            ipc_ctl.append_command("skip", "", source="voice")
            time.sleep(0.20)
            prog_state["val"] = {"active": False, "percent": 100, "stage": "ready", "label": "Local Kokoro voice ready", "detail": ""}
            prog_state["ready"] = True
            time.sleep(0.95)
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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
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
        threading.Thread(target=srv.serve_forever, daemon=True).start()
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
                self._until = time.monotonic() + 0.15
                self._outcome = "ok"

            def stop(self):
                self._until = 0.0

            def take_outcome(self):
                out, self._outcome = self._outcome, ""
                return out

        def driver():
            for _ in range(40):
                if ipc_ctl.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.30)
            ipc_ctl.append_command("test_speaker", "", source="cli")   # output muted: fails, arrow stays on the mic
            time.sleep(0.35)
            sink["muted"] = False
            ipc_ctl.append_command("test_mic", "", source="cli")
            time.sleep(0.55)
            ipc_ctl.append_command("test_speaker", "", source="cli")
            time.sleep(0.45)  # still holding on completed soundcheck while Kokoro finishes
            voice_state["installing"] = False
            voice_state["ready"] = True
            time.sleep(0.95)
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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(fogg, "speak_wav", side_effect=fake_speak_wav), \
             mock.patch.object(fogg, "_default_sink_state", side_effect=lambda: (0.6, sink["muted"], "wpctl")), \
             mock.patch.object(ui_tour, "_MicCheck", FakeMicCheck), \
             mock.patch.object(ui_tour, "_voice_ready_fast", side_effect=lambda *_a, **_kw: voice_state["ready"]), \
             mock.patch.object(ui_tour, "GEAR_SETTLE_S", 0.15), \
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
        self.assertTrue(mic_listen[0]["native_levels"])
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
            for _ in range(40):
                if ipc_err.is_alive():
                    break
                time.sleep(0.03)
            time.sleep(0.25)
            ipc_err.append_command("test_mic", "", source="cli")
            time.sleep(0.45)
            ipc_err.append_command("test_speaker", "", source="cli")
            time.sleep(0.35)
            err_voice["installing"] = False
            time.sleep(0.95)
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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(fogg, "speak_wav", side_effect=fake_speak_wav), \
             mock.patch.object(fogg, "_default_sink_state", return_value=(0.6, False, "wpctl")), \
             mock.patch.object(ui_tour, "_MicCheck", FakeMicCheck), \
             mock.patch.object(ui_tour, "_voice_ready_fast", return_value=False), \
             mock.patch.object(ui_tour, "GEAR_SETTLE_S", 0.15), \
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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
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
             mock.patch.object(fogg, "speaking_now", return_value=False), \
             mock.patch.object(fogg, "voxtype_state", return_value=""):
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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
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
             mock.patch.object(fogg, "voxtype_state", return_value=""), \
             mock.patch.object(fogg, "speaking_now", return_value=False), \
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
        self.assertEqual(manifest["entryPoints"]["service"], "Service.qml")
        self.assertEqual(manifest["entryPoints"]["barWidget"], "BarWidget.qml")
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bw = fh.read()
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
            snippet = bar_qml[m.start():m.start() + 320]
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
        ):
            self.assertIn(token, svc_qml, f"Missing expected service helper in Service.qml: {token}")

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

    def test_install_sh_migrates_legacy_suns_fogg_to_easternvikings_fogg(self):
        import shutil
        import socket
        import subprocess
        with tempfile.TemporaryDirectory(prefix="fogg-migrate-") as td:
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
            legacy_link = os.path.join(plugin_parent, "suns.fogg")
            os.symlink(pkg_dir, legacy_link)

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
                ("jq", "#!/bin/sh\nexit 0\n"),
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
            self.assertFalse(os.path.lexists(legacy_link))
            self.assertTrue(os.path.lexists(os.path.join(plugin_parent, "easternvikings.fogg")))
            with open(log_file, encoding="utf-8") as fh:
                calls = fh.read()
            self.assertIn("omarchy-shell shell setPluginEnabled suns.fogg false", calls)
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

            # Real subprocess check: ./fogg config path auto-sandboxes to fogg-dev when prod_dir exists.
            sub_env = {
                **os.environ,
                **base_env,
                "FOGG_PROD_DIR": prod_dir,
            }
            for k in ("FOGG_ENV", "FOGG_CONFIG", "FOGG_CONFIG_DIR", "FOGG_STATE_DIR", "FOGG_RUNTIME_DIR"):
                sub_env.pop(k, None)
            r = subprocess.run(
                [os.path.join(HERE, "fogg"), "config", "path"],
                capture_output=True, text=True, env=sub_env, timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), os.path.join(td, "cfg", "fogg-dev", "config.toml"))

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


class TestHarnessMissingTaskRegression(unittest.TestCase):
    """Regression tests for `harness: no task given` when the router omits or misshapes `args`."""

    HARNESS_ROUTES = {
        "harness": {
            "name": "harness",
            "action": "harness",
            "args": {
                "task": {"description": "complete task description"},
                "new_session": {"map": {"yes": "yes", "no": "no"}, "optional": True},
            },
        },
        "web_answer": {
            "name": "web_answer",
            "action": "web_answer",
            "args": {
                "query": {"description": "question"},
                "kind": {"map": {"auto": "auto", "weather": "weather", "web": "web"}, "optional": True},
            },
        },
        "nightlight": {"name": "nightlight"},
    }

    def test_parse_reply_recovers_flat_alias_string_synonym_and_later_json(self):
        # 1) Flat top-level keys instead of nested "args"
        self.assertEqual(
            fogg.parse_reply(
                '{"route": "harness", "task": "Play Brian Jonestown Massacre on YouTube", "new_session": "no"}',
                self.HARNESS_ROUTES,
            ),
            [("harness", {"task": "Play Brian Jonestown Massacre on YouTube", "new_session": "no"})],
        )
        # 2) Alias wrapper keys ("arguments" / "params")
        self.assertEqual(
            fogg.parse_reply(
                '{"route": "harness", "arguments": {"task": "Play Brian Jonestown Massacre"}}',
                self.HARNESS_ROUTES,
            ),
            [("harness", {"task": "Play Brian Jonestown Massacre"})],
        )
        # 3) JSON-encoded string "args"
        self.assertEqual(
            fogg.parse_reply(
                json.dumps({"route": "harness", "args": json.dumps({"task": "Play music"})}),
                self.HARNESS_ROUTES,
            ),
            [("harness", {"task": "Play music"})],
        )
        # 4) Plain string "args" maps to sole required arg; bare route still ignores stray string
        self.assertEqual(
            fogg.parse_reply('{"route": "harness", "args": "Play Brian Jonestown Massacre"}', self.HARNESS_ROUTES),
            [("harness", {"task": "Play Brian Jonestown Massacre"})],
        )
        self.assertEqual(
            fogg.parse_reply('{"route": "nightlight", "args": "oops"}', self.HARNESS_ROUTES),
            [("nightlight", {})],
        )
        # 5) Synonym keys inside args or top-level
        self.assertEqual(
            fogg.parse_reply('{"route": "harness", "args": {"prompt": "Check why YouTube is muted"}}', self.HARNESS_ROUTES),
            [("harness", {"task": "Check why YouTube is muted"})],
        )
        self.assertEqual(
            fogg.parse_reply('{"route": "harness", "command": "Check why YouTube is muted"}', self.HARNESS_ROUTES),
            [("harness", {"task": "Check why YouTube is muted"})],
        )
        # 6) Prefers a later complete JSON object over an earlier incomplete one
        self.assertEqual(
            fogg.parse_reply(
                'Use {"route": "harness"} -> {"route": "harness", "args": {"task": "Play Brian Jonestown Massacre"}}',
                self.HARNESS_ROUTES,
            ),
            [("harness", {"task": "Play Brian Jonestown Massacre"})],
        )

    def test_handle_falls_back_to_heard_when_harness_task_omitted(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "log.jsonl")
            prev = {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "heard": "Brian Jonestown Massacre",
                "did": [{"route": "answer", "args": {"text": "The Brian Jonestown Massacre, the band. What would you like about them?"}}],
            }
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(prev) + "\n")

            cfg = {
                "harness": {"enabled": True, "cwd": td, "confirm_destructive": True},
                "conversation": {"memory_s": 180, "turns": 4},
                "overlay": {"show_heard": True},
                "voice": {"enabled": False},
                "sounds": {"enabled": False},
                "route": [self.HARNESS_ROUTES["harness"]],
            }
            seen = {}

            def fake_harness_run(_cfg, task, heard="", window=None, history="", **_kw):
                seen.update(task=task, heard=heard, history=history)
                return {"answer": "", "silent": True, "tools": ["Bash"], "session_id": "s1"}

            with mock.patch.object(fogg, "RUN", td), \
                 mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch.object(fogg, "LOG", log_path), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "teo@oma:~"}), \
                 mock.patch.object(fogg, "decide", return_value=([("harness", {})], {"model_ms": 25})), \
                 mock.patch.object(fogg, "harness_run", side_effect=fake_harness_run):
                ev = fogg.handle(cfg, "Play them, Play them.")

            self.assertEqual(seen["task"], "Play them, Play them.")
            self.assertEqual(seen["heard"], "Play them, Play them.")
            self.assertIn("Brian Jonestown Massacre", seen["history"])
            self.assertEqual(len(ev["did"]), 1)
            self.assertNotIn("error", ev["did"][0])
            self.assertFalse(ev.get("bug_report_offer"))
            self.assertEqual(ev["did"][0]["harness_task"], "Play them, Play them.")
            self.assertEqual(ev["did"][0]["args"].get("task"), "Play them, Play them.")

            # Truly empty task + empty heard still raises the missing-arg Problem.
            with self.assertRaisesRegex(fogg.Problem, "harness: no task given"):
                fogg.perform(cfg, self.HARNESS_ROUTES["harness"], {}, "")

            # Safety classification still catches destructive tasks passed via synonym keys.
            risk = fogg.classify_risky_action(
                cfg, self.HARNESS_ROUTES["harness"], {"prompt": "delete all files in ~/Notes"}, "do it"
            )
            self.assertIsNotNone(risk)
            self.assertEqual(risk["reason"], "destructive_harness")

    def test_decide_logs_model_said_when_required_arg_missing(self):
        cfg = {"model": {"provider": "claude"}, "fallback": {"route": ""}}
        fake_client = mock.MagicMock()
        fake_client.route.return_value = ('{"route": "harness", "args": {}}', {"tokens": [100, 10]})
        with mock.patch.object(fogg, "model_client", return_value=fake_client), \
             mock.patch.object(fogg, "instructions", return_value="sys"):
            calls, facts = fogg.decide(cfg, self.HARNESS_ROUTES, "Play them.", {})
        self.assertEqual(calls, [("harness", {})])
        self.assertIn("model_said", facts)
        self.assertIn("harness", facts["model_said"])

        fake_client.route.return_value = ('{"route": "harness", "args": {"task": "Play X"}}', {"tokens": [100, 15]})
        with mock.patch.object(fogg, "model_client", return_value=fake_client), \
             mock.patch.object(fogg, "instructions", return_value="sys"):
            calls_ok, facts_ok = fogg.decide(cfg, self.HARNESS_ROUTES, "Play X", {})
        self.assertEqual(calls_ok, [("harness", {"task": "Play X"})])
        self.assertNotIn("model_said", facts_ok)


class TestDefaultMusicPlayer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmp.name, "config.toml")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            fh.write('[model]\nprovider = "claude"\n[audio]\npause_other = true\nmusic_player = "youtube"\n')

    def tearDown(self):
        self.tmp.cleanup()

    def test_normalization_specs_and_availability(self):
        self.assertEqual(fogg.normalize_music_player("YouTube"), "youtube")
        self.assertEqual(fogg.normalize_music_player("yt"), "youtube")
        self.assertEqual(fogg.normalize_music_player("YouTube Music"), "youtube_music")
        self.assertEqual(fogg.normalize_music_player("ytmusic"), "youtube_music")
        self.assertEqual(fogg.normalize_music_player("cliamp"), "cliamp")
        self.assertEqual(fogg.normalize_music_player("clamp"), "cliamp")
        self.assertEqual(fogg.normalize_music_player("cli-amp"), "cliamp")
        self.assertEqual(fogg.normalize_music_player("Spotify"), "spotify")
        self.assertEqual(fogg.normalize_music_player("sound cloud"), "soundcloud")
        self.assertEqual(fogg.normalize_music_player("automatic"), "auto")
        self.assertEqual(fogg.normalize_music_player("Bandcamp"), "Bandcamp")
        self.assertEqual(fogg.normalize_music_player("", default="youtube"), "youtube")
        with self.assertRaises(fogg.Problem):
            fogg.normalize_music_player("", default="")
        with self.assertRaises(fogg.Problem):
            fogg.normalize_music_player("bad\nplayer")

        self.assertEqual(fogg.music_player_label("youtube_music"), "YouTube Music")
        self.assertEqual(fogg.music_player_label("cliamp"), "cliamp")
        self.assertEqual(fogg.music_player_label("Bandcamp"), "Bandcamp")
        self.assertEqual(fogg.audio_settings({})["music_player"], "youtube")

        plist = {
            p["id"]: p
            for p in fogg.music_player_list(
                {"audio": {"music_player": "cliamp"}},
                installed_bins={"cliamp"},
                desktop_names={"youtube"},
            )
        }
        self.assertTrue(plist["cliamp"]["active"])
        self.assertEqual(plist["cliamp"]["badge"], "Installed")
        self.assertEqual(plist["youtube"]["badge"], "Web app")
        self.assertEqual(plist["mpv"]["badge"], "Not installed")
        self.assertFalse(plist["mpv"]["ready"])
        self.assertEqual(plist["auto"]["badge"], "Flexible")

    def test_voice_route_cli_persistence_and_prompts(self):
        import io
        import tomllib
        from contextlib import redirect_stdout

        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            repo_cfg = tomllib.load(fh)
        routes = fogg.routes_of(repo_cfg)
        self.assertIn("music_player", routes)
        self.assertIn("music_player", fogg.FOLLOWUP_ANSWER_ACTIONS)
        self.assertIn("music_player", fogg.FOLLOWUP_CONVERSATIONAL_ACTIONS)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            cfg = fogg.load_config()

            # Status
            r_status = fogg.perform(cfg, routes["music_player"], {"op": "status"}, "what is my default music player?")
            self.assertEqual(r_status["answer"], "Default music player is YouTube.")

            # List
            r_list = fogg.perform(cfg, routes["music_player"], {"op": "list"}, "list music players")
            self.assertIn("YouTube", r_list["answer"])
            self.assertIn("cliamp", r_list["answer"])
            self.assertIn("Spotify", r_list["answer"])

            # Dry run does not modify config
            r_dry = fogg.perform(cfg, routes["music_player"], {"op": "set", "player": "cliamp"}, "use cliamp", dry=True)
            self.assertIn("Would set default music player to cliamp", r_dry["answer"])
            self.assertEqual(fogg.load_config()["audio"]["music_player"], "youtube")

            # Real switch persists to config.toml (NOT learned.md)
            r_set = fogg.perform(cfg, routes["music_player"], {"op": "set", "player": "cliamp"}, "use cliamp for music")
            self.assertEqual(r_set["answer"], "Default music player set to cliamp.")
            self.assertEqual(fogg.load_config()["audio"]["music_player"], "cliamp")

            # Custom player works by voice too
            r_custom = fogg.perform(cfg, routes["music_player"], {"op": "set", "player": "Bandcamp"}, "use Bandcamp for music")
            self.assertEqual(r_custom["answer"], "Default music player set to Bandcamp.")
            self.assertEqual(fogg.load_config()["audio"]["music_player"], "Bandcamp")

            # Direct player passed as op works
            r_direct = fogg.music_player_run(cfg, op="YouTube Music")
            self.assertEqual(r_direct["answer"], "Default music player set to YouTube Music.")
            self.assertEqual(fogg.load_config()["audio"]["music_player"], "youtube_music")

            # Missing player on set raises Problem
            with self.assertRaises(fogg.Problem):
                fogg.music_player_run(cfg, op="set", player="")

            # CLI: `fogg audio music ...`
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = fogg.cmd_audio(cfg, ["music", "spotify"])
            self.assertEqual(rc, 0)
            self.assertIn("Spotify", buf.getvalue())
            self.assertEqual(fogg.load_config()["audio"]["music_player"], "spotify")

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = fogg.cmd_audio(cfg, ["music"])
            self.assertEqual(rc2, 0)
            self.assertIn("Default music player is Spotify.", buf2.getvalue())

            # Router instructions and harness prompt reflect the setting even with self_improve disabled.
            fresh_cfg = fogg.load_config()
            fresh_cfg["self_improve"] = {"enabled": False}
            with mock.patch.object(fogg, "learned_rules", return_value=[]):
                router_sys = fogg.instructions(fresh_cfg, routes)
                harness_sys = fogg._harness_system_prompt(fresh_cfg)
            self.assertIn("Default music player: Spotify", router_sys)
            self.assertIn("Default music player: Spotify", harness_sys)
            self.assertIn("open.spotify.com", harness_sys)

    def test_sync_config_defaults_adds_music_player_setting_and_route(self):
        import tomllib

        dst_path = os.path.join(self.tmp.name, "user_config.toml")
        with open(dst_path, "w", encoding="utf-8") as fh:
            fh.write(
                '[model]\nprovider = "claude"\n\n'
                '[audio]\npause_other = false\nresume = false\n\n'
                '[[route]]\nname = "answer"\naction = "answer"\n\n'
                '[[route]]\nname = "ignore"\naction = "none"\n'
            )

        added = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_path)
        self.assertIn("audio.music_player", added)
        self.assertIn("route.music_player", added)

        with open(dst_path, "rb") as fh:
            parsed = tomllib.load(fh)
        # User overrides preserved
        self.assertFalse(parsed["audio"]["pause_other"])
        self.assertFalse(parsed["audio"]["resume"])
        # New setting and route added
        self.assertEqual(parsed["audio"]["music_player"], "youtube")
        route_names = [r["name"] for r in parsed["route"]]
        self.assertIn("music_player", route_names)
        # Catch-all `ignore` remains last
        self.assertEqual(route_names[-1], "ignore")

        # Idempotent on second sync
        added_again = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_path)
        self.assertEqual(added_again, [])

    def test_wizard_and_settings_helpers_for_music_step(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding_wizard as ow
        from ui import settings as ui_settings

        self.assertEqual(ow.pretty_did_label([{"route": "music_player", "args": {"op": "set", "player": "cliamp"}}]), "music player · cliamp")
        self.assertIn("music", ow.SETUP_ITEM_IDS)
        tracker = ow.SetupTracker()
        self.assertIn("Spotify", tracker.prompt_for("music"))
        res = tracker.feed(ow.normalize_entry({
            "heard": "use cliamp for music",
            "via": "key",
            "did": [{"route": "music_player", "args": {"op": "set", "player": "cliamp"}}],
        }))
        self.assertEqual(res["completed"], ["music"])

        self.assertEqual(ui_settings.resolve_page_id("music"), "voice")
        self.assertEqual(ui_settings.resolve_page_id("music_player"), "voice")
        opts = dict((pid, lbl) for lbl, pid in ui_settings.music_player_combo_options(fogg))
        self.assertIn("youtube", opts)
        self.assertIn("cliamp", opts)
        self.assertIn("spotify", opts)
        self.assertIn("auto", opts)
        self.assertIn("__custom__", opts)

        res_dev = fogg.device_run({}, "settings", target="music", dry=True)
        self.assertIn("voice", res_dev["label"])

    def test_settings_responsive_layout_invariants(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import settings as ui_settings
        import ui as ui_pkg

        # Minimum window dimensions allow narrow/tiled screens & high scaling; breakpoint collapses sidebar.
        min_w, min_h = ui_settings.SETTINGS_MIN_SIZE
        def_w, def_h = ui_settings.SETTINGS_DEFAULT_SIZE
        self.assertLessEqual(min_w, 360)
        self.assertLessEqual(min_h, 400)
        self.assertGreaterEqual(def_w, min_w)
        self.assertGreaterEqual(def_h, min_h)
        self.assertIn("max-width:", ui_settings.SETTINGS_COLLAPSE_BREAKPOINT)

        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            src = fh.read()

        # Responsive split-view breakpoint, non-homogeneous stack, and wrapping helpers.
        self.assertIn("Adw.Breakpoint.new(", src)
        self.assertIn('bp.add_setter(self._split, "collapsed", True)', src)
        self.assertIn("hhomogeneous=False", src)
        self.assertIn("vhomogeneous=False", src)
        self.assertIn("Pango.WrapMode.WORD_CHAR", src)
        self.assertIn("Adw.WrapBox(", src)
        self.assertIn("_dropdown_row(", src)
        self.assertIn("_input_row(", src)
        self.assertIn("_status_action_row(", src)

        # No fixed line-count truncation on rules, and no unescaped ampersand in Dev Repo row title.
        self.assertNotIn("set_title_lines(3)", src)
        self.assertNotIn("set_title_lines(4)", src)
        self.assertNotIn('title="Dev Repo & Live Worktree"', src)
        self.assertIn('"Runtime Environment"', src)
        self.assertIn('"Dev Repository"', src)

        # Theme CSS uses relative em font sizing so badges/pills scale cleanly with DPI/text scale.
        css = ui_pkg.build_theme_css(ui_pkg.DEFAULT_THEME)
        self.assertIn(".fogg-value-pill", css)
        self.assertIn("font-size: 0.85em;", css)
        self.assertIn("font-size: 1.15em;", css)

    def test_settings_floating_mute_and_hotkeys(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import ui as ui_pkg
        from ui import settings as ui_settings

        # Shortcut formatting & parsing helpers.
        markup = ui_settings.format_title_with_shortcut("Voice & Audio", "Ctrl+1")
        self.assertIn("Voice &amp; Audio", markup)
        self.assertIn("[Ctrl+1]", markup)
        multi = ui_settings.format_title_with_shortcut("Mute Microphone", ("Ctrl+Shift+M", "Mic Mute Key"))
        self.assertIn("[Ctrl+Shift+M]", multi)
        self.assertIn("[Mic Mute Key]", multi)
        self.assertEqual(ui_settings.parse_shortcut_spec("Ctrl+Shift+M"), (frozenset({"ctrl", "shift"}), "m"))
        self.assertEqual(ui_settings.parse_shortcut_spec("Alt+1"), (frozenset({"alt"}), "1"))
        self.assertIsNone(ui_settings.parse_shortcut_spec(""))

        # Every page has a Ctrl+N shortcut and page aliases include mute/mic/hotkeys.
        for pid, _title, _icon in ui_settings.SETTINGS_PAGES:
            self.assertIn(pid, ui_settings.PAGE_SHORTCUTS)
        self.assertEqual(ui_settings.resolve_page_id("mute"), "voice")
        self.assertEqual(ui_settings.resolve_page_id("mic"), "listening")
        self.assertEqual(ui_settings.resolve_page_id("hotkeys"), "overlay")

        # Hyprland chord formatting drops redundant self-modifier (e.g. ALT + Alt_R -> Right Alt).
        self.assertEqual(ui_pkg._format_hypr_chord(8, "Alt_R"), "Right Alt")
        self.assertEqual(ui_pkg._format_hypr_chord(77, "SPACE"), "Super+Ctrl+Alt+Shift+Space")
        self.assertEqual(ui_pkg._format_hypr_chord(0, "XF86AudioMicMute"), "Mic Mute Key")
        self.assertEqual(ui_pkg._format_hypr_chord(0, "XF86AudioMute"), "Mute Key")

        # Settings window wires floating/centering, mute controls, and keyboard shortcuts.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("float_center_on_hyprland", src)
        self.assertIn("self._mute_btn", src)
        self.assertIn("self._sys_mute_switch", src)
        self.assertIn("self._mic_mute_switch", src)
        self.assertIn("self._bind_keyboard_shortcuts()", src)
        self.assertGreaterEqual(src.count("shortcut="), 40)

        # CLI `fogg mute` / `fogg voice mute|unmute|toggle` persist and toggle cleanly.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_dir = os.path.join(tmp.name, "cfg")
        state_dir = os.path.join(tmp.name, "state")
        run_dir = os.path.join(tmp.name, "run")
        os.makedirs(cfg_dir)
        os.makedirs(state_dir)
        os.makedirs(run_dir)
        cfg_path = os.path.join(cfg_dir, "config.toml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write("[voice]\nenabled = true\n")
        with mock.patch.multiple(fogg, CONFIG_DIR=cfg_dir, STATE_DIR=state_dir, RUN=run_dir), \
             mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}), \
             mock.patch.object(fogg, "_overlay_voice_status"):
            cfg = fogg.load_config()
            self.assertTrue(fogg.voice_enabled(cfg))
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(fogg.cmd_mute(cfg, ["on"]), 0)
            self.assertIn("muted", out.getvalue().lower())
            self.assertFalse(fogg.voice_enabled(cfg))
            out2 = io.StringIO()
            with mock.patch("sys.stdout", out2):
                self.assertEqual(fogg.cmd_mute(cfg, ["toggle"]), 0)
            self.assertTrue(fogg.voice_enabled(cfg))
            out3 = io.StringIO()
            with mock.patch("sys.stdout", out3):
                self.assertEqual(fogg.cmd_voice(cfg, ["mute"]), 0)
            self.assertFalse(fogg.voice_enabled(cfg))
            out4 = io.StringIO()
            with mock.patch("sys.stdout", out4):
                self.assertEqual(fogg.cmd_voice(cfg, ["unmute"]), 0)
            self.assertTrue(fogg.voice_enabled(cfg))


class TestBackgroundMusicOptimization(unittest.TestCase):
    _tone_frames = TestAmbientNoiseAndMediaPlayback._tone_frames
    _base_listen_cfg = TestAmbientNoiseAndMediaPlayback._base_listen_cfg

    def test_pipewire_stereo_aec_install_status_and_legacy_denoise_cleanup(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pw_dir = os.path.join(tmp.name, "pipewire", "pipewire.conf.d")
        os.makedirs(pw_dir, exist_ok=True)
        legacy_dn = os.path.join(pw_dir, "99-fogg-denoise.conf")
        with open(legacy_dn, "w", encoding="utf-8") as fh:
            fh.write("# legacy denoise config\n")

        res_aec = fogg.install_pipewire_audio_configs(restart=False, config_home=tmp.name)
        with open(res_aec["aec_conf"], encoding="utf-8") as fh:
            aec_txt = fh.read()
        self.assertIn("audio.position = [ FL FR ]", aec_txt)
        self.assertIn("webrtc.noise_suppression = true", aec_txt)
        self.assertNotIn("webrtc.extended_filter", aec_txt)
        # Legacy DeepFilterNet drop-in is automatically cleaned up.
        self.assertFalse(os.path.exists(legacy_dn))

        fake_sources = "37\tfogg-echo-cancel-source\tPipeWire\tfloat32le 1ch 16000Hz\tRUNNING\n"
        fake_links = (
            "fogg-echo-cancel-monitor:input_FL\n"
            "  |<- alsa_output.analog-stereo:monitor_FL\n"
            "fogg-echo-cancel-monitor:input_FR\n"
            "  |<- alsa_output.analog-stereo:monitor_FR\n"
        )
        def fake_sub(argv, **kw):
            if argv[:2] == ["pactl", "list"]:
                return mock.MagicMock(returncode=0, stdout=fake_sources)
            if argv[:2] == ["pw-link", "-l"]:
                return mock.MagicMock(returncode=0, stdout=fake_links)
            return mock.MagicMock(returncode=0, stdout="")

        with mock.patch("subprocess.run", side_effect=fake_sub):
            st = fogg.aec_status(config_home=tmp.name)
            self.assertTrue(st["aec_active"])
            self.assertTrue(st["stereo_ref"])
            self.assertEqual(st["active_source"], fogg.AEC_SOURCE)
            self.assertEqual(fogg.best_mic_device({}), fogg.AEC_SOURCE)
            ans = fogg.audio_enhance_run({}, target="aec", op="status")["answer"]
            self.assertIn("stereo", ans.lower())

    def test_split_wake_allow_mid_handles_leading_music_hallucinations_and_rejects_prose(self):
        pat = fogg.wake_pattern(["fogg", "fog"])
        self.assertEqual(fogg.split_wake("www.fema.gov. Fogg, pause the music", pat, allow_mid=True), (True, "pause the music"))
        self.assertEqual(fogg.split_wake("www.fema.gov Fogg turn it down", pat, allow_mid=True), (True, "turn it down"))
        self.assertEqual(fogg.split_wake("Background music playing. Hey Fogg, what time is it?", pat, allow_mid=True), (True, "what time is it?"))
        self.assertEqual(fogg.split_wake("some lyrics here hey fogg stop", pat, allow_mid=True), (True, "stop"))
        # Casual prose mentions of 'fog' mid-sentence must NOT wake fogg!
        self.assertEqual(fogg.split_wake("I walked through the fog today", pat, allow_mid=True), (False, "I walked through the fog today"))
        self.assertEqual(fogg.split_wake("The fog is thick outside", pat, allow_mid=True), (False, "The fog is thick outside"))

    def test_push_to_talk_subtitles_defaults_to_auto_aec_and_normalizes(self):
        ss = fogg.subtitles_settings({})
        self.assertEqual(ss["device"], "auto")
        # Quiet PCM passed through LiveSubtitles with AEC gets normalized before Whisper.
        quiet_pcm = array.array("h", [150, -150] * 320).tobytes()
        normed = fogg.normalize_pcm(quiet_pcm)
        self.assertNotEqual(normed, quiet_pcm)

    def test_cmd_listen_holds_paused_mpris_media_through_conversational_followup_then_resumes(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        audio_stream = (
            self._tone_frames(8, 2)       # silence
            + self._tone_frames(22, 90)   # Turn 1: "Fogg, what is two plus two?"
            + self._tone_frames(14, 2)    # pause -> triggers Turn 1 (asks a question)
            + self._tone_frames(10, 2)    # brief wait in follow-up (media stays paused!)
            + self._tone_frames(18, 90)   # Turn 2 follow-up: "And times three?"
            + self._tone_frames(14, 2)    # pause -> triggers Turn 2
            + self._tone_frames(45, 2)    # follow-up expires -> resumes media
        )
        base_io = io.BytesIO(audio_stream)
        turn_busy = threading.Event()

        class PacedStream:
            def read(self, n):
                time.sleep(0.002)
                for _ in range(50):
                    if not turn_busy.is_set():
                        break
                    time.sleep(0.002)
                return base_io.read(n)

        fake_source = mock.MagicMock()
        fake_source.stdout = PacedStream()
        fake_source.poll.return_value = None
        transcripts = iter([
            "Fogg, what is two plus two?",
            "Fogg, what is two plus two?",
            "And times three?",
        ])
        handled = []
        hold_events = []

        def fake_handle(c, text, **kw):
            turn_busy.set()
            try:
                handled.append(text)
                if len(handled) == 1:
                    return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Four. Anything else?"}}]}
                return {"heard": text, "spoken": True, "did": [{"route": "answer", "args": {"text": "Twelve."}}]}
            finally:
                turn_busy.clear()

        cfg = self._base_listen_cfg(converse_s=0.9, ask_s=0.9)
        cfg["audio"] = {"pause_other": True, "resume": True, "followup_pause": True}

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "whisper_text", side_effect=lambda w, pcm, timeout=30: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "audio_hold", side_effect=lambda *a, **kw: hold_events.append(("hold", len(handled)))) as m_hold, \
             mock.patch.object(fogg, "audio_release", side_effect=lambda *a, **kw: hold_events.append(("release", len(handled)))) as m_rel, \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch("subprocess.Popen", return_value=fake_source), \
             mock.patch("sys.stderr", new=io.StringIO()):
            fogg.cmd_listen(cfg, [])

        self.assertEqual(handled, ["what is two plus two?", "And times three?"])
        # Held on wake before Turn 1, and NOT released between Turn 1 and Turn 2!
        self.assertEqual(m_hold.call_count, 1)
        releases_between = [ev for ev in hold_events if ev == ("release", 1)]
        self.assertEqual(releases_between, [])
        # Released once follow-up ends after Turn 2.
        self.assertGreaterEqual(m_rel.call_count, 1)

    def test_finish_keeps_paused_media_held_for_conversational_followup_handoff(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._base_listen_cfg(converse_s=10, ask_s=10)
        cfg["audio"] = {"pause_other": True, "resume": True, "followup_pause": True}
        ev_ans = {"heard": "What's the weather?", "spoken": True,
                  "did": [{"route": "answer", "args": {"text": "18 degrees and sunny."}}]}
        holds = []
        releases = []

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "handle", return_value=ev_ans), \
             mock.patch.object(fogg, "audio_hold", side_effect=lambda c, h, **kw: holds.append(h)), \
             mock.patch.object(fogg, "audio_release", side_effect=lambda c, h, **kw: releases.append(h)), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "listener_alive", return_value=True):
            fogg.finish(cfg, preheard="What's the weather?")

        # Hold was handed off to `fogg-wake` BEFORE `fogg-turn` released so music never resumes mid-conversation!
        self.assertIn("fogg-wake", holds)
        self.assertIn("fogg-turn", releases)
        with open(os.path.join(run_dir, "followup_handoff.json"), encoding="utf-8") as fh:
            ho = json.load(fh)
        self.assertTrue(ho["keep_audio"])
        self.assertTrue(ho["expect_reply"])


class ActivationKeyAndMuteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.config_dir = os.path.join(self.tmp.name, "config")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.config_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.config_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
            VOXTYPE_STATE=os.path.join(self.run_dir, "voxtype_state"),
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def _cfg(self, **key_overrides):
        keys = {
            "tap_ms": 250,
            "double_ms": 400,
            "active_press": "deactivate",
            "double_tap_action": "mute_voice",
            "double_tap": [],
        }
        keys.update(key_overrides)
        return {
            "keys": keys,
            "voice": {"enabled": True},
            "overlay": {"size": 180, "done_ms": 1300},
        }

    def test_press_while_active_deactivates_across_all_active_states(self):
        cfg = self._cfg()
        # 1a. Active latched recording -> 2nd press finishes via release(latched=True)
        #     (submits if spoken, or silently cancels inside finish() if nothing was said).
        fogg.write("recording", "1000")
        fogg.write("latched", "1000")
        with mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "release") as m_rel, \
             mock.patch.object(fogg, "start_recording") as m_start:
            self.assertEqual(fogg.cmd_down(cfg), 0)
        m_rel.assert_called_once_with(cfg, latched=True)
        m_vox.assert_not_called()
        m_start.assert_not_called()
        self.assertEqual(fogg.read("mode"), "ignore")

        # 1b. Already-releasing/claimed recording (quick 2-tap cancel while finalizing) -> deactivates immediately.
        fogg.write("recording", "1000")
        fogg.write("claimed", "1000")
        with mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "release") as m_rel, \
             mock.patch.object(fogg, "start_recording") as m_start, \
             mock.patch.object(fogg, "audio_release") as m_audio_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        m_rel.assert_not_called()
        m_start.assert_not_called()
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(fogg.read("interrupt"), "1000")
        self.assertEqual(fogg.read("mode"), "deactivated")
        self.assertTrue(fogg.read_ms("cancel_at") > 0)
        self.assertEqual(self.server.messages[-1]["state"], "idle")
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")
        self.assertGreaterEqual(m_audio_rel.call_count, 1)
        fogg.remove("claimed")
        fogg.remove("interrupt")

        # 2. Speaking -> quick tap (< tap_ms) stops voice, cancels silent buffer, and dismisses cleanly.
        fogg.remove("mode")
        fogg.remove("last_tap")
        fogg.write("speaking", f"{os.getpid()} answer\nHello world")
        clock = [40_000]
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)) as m_start, \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype") as m_vox:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(fogg.read("hush"), "stop")
            self.assertEqual(fogg.read("mode"), "barge_hold")
            clock[0] += 80  # quick tap (< tap_ms)
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_start.assert_called_once()
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(self.server.messages[-1]["state"], "idle")
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")
        self.assertEqual(fogg.read_ms("last_tap"), 40_080)
        fogg.remove("speaking")
        fogg.remove("hush")

        # 3. Busy (thinking/acting) -> interrupts and deactivates without starting recording.
        fogg.remove("mode")
        fogg.remove("last_tap")
        fogg.write("stage", "acting 2000")
        with fogg.locked("busy"), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording") as m_start:
            self.assertEqual(fogg.cmd_down(cfg), 0)
        m_start.assert_not_called()
        self.assertEqual(fogg.read("interrupt"), "2000")
        self.assertEqual(fogg.read("hush"), "stop")
        fogg.remove("stage")
        fogg.remove("interrupt")
        fogg.remove("hush")

        # 4. Wake-word awake -> immediately deactivates on press without starting recording.
        fogg.remove("mode")
        fogg.remove("last_tap")
        fogg.write("awake", "1")
        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording") as m_start:
            self.assertEqual(fogg.cmd_down(cfg), 0)
        m_start.assert_not_called()
        self.assertEqual(fogg.read("awake"), "")
        self.assertEqual(fogg.read("mode"), "deactivated")

        # 5. Follow-up / staying / handoff -> quick tap clears markers, cancels silent buffer, and writes cancel_at.
        for marker in ("followup", "stay", "followup_handoff.json"):
            fogg.remove("mode")
            fogg.remove("last_tap")
            fogg.write(marker, "1")
            clock[0] += 1000
            with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
                 mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
                 mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
                 mock.patch.object(fogg, "after_start"), \
                 mock.patch.object(fogg, "voxtype") as m_vox:
                self.assertEqual(fogg.cmd_down(cfg), 0)
                self.assertEqual(fogg.read(marker), "")
                self.assertEqual(fogg.read("mode"), "barge_hold")
                clock[0] += 70
                self.assertEqual(fogg.cmd_up(cfg), 0)
            m_vox.assert_called_once_with("record", "cancel", timeout=5)
            self.assertEqual(fogg.read("recording"), "")
            self.assertEqual(self.server.messages[-1]["state"], "idle")

    def test_stale_stage_file_never_blocks_activation_and_finish_cleans_stage(self):
        cfg = self._cfg()
        # 1. finish() with empty session still cleans up `stage` and `stage_heard`.
        with mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "handle", return_value={"heard": "hello", "did": [{"route": "answer", "args": {"text": "Hi."}}]}), \
             mock.patch.object(fogg, "listener_alive", return_value=False):
            fogg.finish(cfg, preheard="hello")
        self.assertEqual(fogg.read("stage"), "")
        self.assertEqual(fogg.read("stage_heard"), "")

        # 2. A stale `stage` file left on disk while `busy` is unlocked must be pruned and NOT block activation.
        fogg.write("stage", "deciding ")
        fogg.write("stage_heard", "stale text")
        started = []
        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: (started.append(s), fogg.write("recording", s))), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
        self.assertEqual(len(started), 1)
        self.assertEqual(fogg.read("mode"), "started")
        self.assertEqual(fogg.read("stage"), "")
        self.assertEqual(fogg.read("stage_heard"), "")

    def test_push_to_talk_hold_and_release_still_submits(self):
        cfg = self._cfg()
        clock = [10_000]
        started = []

        def fake_start(sess):
            started.append(sess)
            fogg.write("recording", sess)

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(len(started), 1)
            clock[0] += 800  # held >= tap_ms (250)
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_rel.assert_called_once_with(cfg)
        self.assertEqual(fogg.read_ms("last_tap"), 0)

    def test_double_tap_from_idle_mutes_and_unmutes_voice_with_visible_ui(self):
        cfg = self._cfg()
        fogg.set_voice_persisted(True, cfg)
        clock = [50_000]

        def fake_start(sess):
            fogg.write("recording", sess)

        # First double-tap: mutes spoken voice.
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype") as m_vox:
            # Tap 1 down & up (< tap_ms)
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
            self.assertEqual(fogg.read_ms("last_tap"), 50_080)
            # Tap 2 down within double_ms (140ms < 400ms)
            clock[0] += 140
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)

        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        self.assertFalse(fogg.voice_enabled(cfg))
        self.assertFalse(cfg["voice"]["enabled"])
        self.assertEqual(fogg.read("recording"), "")
        last = self.server.messages[-1]
        self.assertEqual(last["state"], "done")
        self.assertEqual(last["text"], "Voice muted")
        self.assertTrue(last["voice_muted"])
        self.assertNotIn("voice_toggle", last)
        self.assertTrue(last["style"]["voice_muted"])

        # Second double-tap: unmutes spoken voice.
        clock[0] += 1000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
            clock[0] += 120
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)

        self.assertTrue(fogg.voice_enabled(cfg))
        self.assertTrue(cfg["voice"]["enabled"])
        last = self.server.messages[-1]
        self.assertEqual(last["state"], "done")
        self.assertEqual(last["text"], "Voice unmuted")
        self.assertFalse(last["voice_muted"])
        self.assertNotIn("voice_toggle", last)
        self.assertFalse(last["style"]["voice_muted"])

        # SparkOverlay shows a passive icon-only muted badge under the orb when muted,
        # without surrounding helper text or mute buttons, while keeping voiceMuted synced for Service.qml.
        with open(os.path.join(fogg.HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        self.assertIn("id: voiceMuteBadge", qml)
        self.assertNotIn("id: voiceMuteLabel", qml)
        self.assertNotIn('text: "Fogg muted"', qml)
        self.assertNotIn("Voice muted · Unmute", qml)
        self.assertNotIn("voiceToggleBtn", qml)
        self.assertNotIn("toggleVoiceMute", qml)
        self.assertIn("property bool voiceMuted:", qml)
        self.assertIn("property bool voiceStateKnown:", qml)

    def test_double_tap_while_speaking_stops_and_mutes_without_recording(self):
        cfg = self._cfg()
        fogg.set_voice_persisted(True, cfg)
        fogg.write("speaking", f"{os.getpid()} answer\nTalking now")
        clock = [90_000]
        started = []

        def fake_start(sess):
            started.append(sess)
            fogg.write("recording", sess)

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            # Tap 1 stops speaking immediately; quick release (< tap_ms) cancels silent buffer and sets last_tap.
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(fogg.read("mode"), "barge_hold")
            self.assertEqual(fogg.read("hush"), "stop")
            fogg.remove("speaking")
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)
            self.assertEqual(fogg.read_ms("last_tap"), 90_070)
            self.assertEqual(fogg.read("recording"), "")
            # Tap 2 within double_ms triggers mute without starting a second recording or pausing audio.
            clock[0] += 130
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)

        self.assertEqual(len(started), 1)  # only Tap 1's cancelled silent buffer, never Tap 2
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        m_hold.assert_not_called()
        self.assertFalse(fogg.voice_enabled(cfg))
        last = self.server.messages[-1]
        self.assertEqual(last["text"], "Voice muted")
        self.assertNotIn("voice_toggle", last)

    def test_hold_while_speaking_cuts_in_preserves_reply_confirmation_and_submits(self):
        cfg = self._cfg(tap_ms=250, double_ms=400, active_press="deactivate")
        reply = "Three tests failed: alpha, beta, and gamma."
        fogg.write("speaking", f"{os.getpid()} answer\n{reply}")
        fogg.save_pending_confirmation(
            cfg,
            [("window", {"action": "close"})],
            "close firefox",
            {"class": "firefox", "title": "Docs"},
            {"prompt": "Close Firefox? Say yes to confirm.", "summary": "close Firefox", "reason": "window:close"},
        )
        clock = [100_000]
        started = []

        def fake_start(sess):
            started.append(sess)
            fogg.write("recording", sess)

        # Media was already paused by the speaking turn -> barge-hold carries fogg-key seamlessly.
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "spawn"), \
             mock.patch.object(fogg, "audio_has_saved_state", return_value=True), \
             mock.patch.object(fogg, "audio_hold") as m_hold, \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(len(started), 1)
            sess = started[0]
            self.assertEqual(fogg.read("hush"), "stop")
            self.assertEqual(fogg.read("mode"), "barge_hold")
            # Pending confirmation stays intact while holding to respond.
            self.assertIsNotNone(fogg.load_pending_confirmation(cfg))
            # Already-paused media gets handed over to fogg-key immediately (no glitch-resume).
            m_hold.assert_called_once_with(cfg, "fogg-key")
            # Overlay snapped the full reply text bright (said == len(reply)) without flashing listening yet.
            snap_msg = self.server.messages[-1]
            self.assertEqual(snap_msg["state"], "speaking")
            self.assertEqual(snap_msg["text"], reply)
            self.assertEqual(snap_msg["said"], len(reply))

            # Before tap_ms: worker waits in barge_hold.
            ks = fogg.keys_settings(cfg)
            barge_txt, barge_confirm = fogg._read_barge_reply(sess)
            self.assertEqual(barge_txt, reply)
            self.assertTrue(barge_confirm)
            clock[0] += 100
            self.assertEqual(fogg._maybe_promote_barge_hold(cfg, sess, ks, reply_ctx=barge_txt, confirm=barge_confirm), "wait")
            self.assertEqual(fogg.read("mode"), "barge_hold")

            # Once held >= tap_ms: promotes to listening while keeping Fogg's reply on screen!
            clock[0] += 160
            self.assertEqual(fogg._maybe_promote_barge_hold(cfg, sess, ks, reply_ctx=barge_txt, confirm=barge_confirm), "promoted")
            self.assertEqual(fogg.read("mode"), "started")
            listen_msg = self.server.messages[-1]
            self.assertEqual(listen_msg["state"], "listening")
            self.assertEqual(listen_msg["text"], reply)
            self.assertEqual(listen_msg["kind"], "answer")
            self.assertTrue(listen_msg["confirm"])

            # Releasing submits the push-to-talk reply and keeps pending_confirmation for handle().
            clock[0] += 600
            self.assertEqual(fogg.cmd_up(cfg), 0)

        m_rel.assert_called_once_with(cfg)
        self.assertIsNotNone(fogg.load_pending_confirmation(cfg))
        self.assertEqual(fogg.read_ms("last_tap"), 0)

    def test_hold_while_speaking_submits_even_if_released_before_worker_promotes(self):
        cfg = self._cfg(tap_ms=250, double_ms=400, active_press="deactivate")
        fogg.write("speaking", f"{os.getpid()} answer\nShort reply")
        clock = [110_000]

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(fogg.read("mode"), "barge_hold")
            clock[0] += 300  # >= tap_ms without calling _maybe_promote_barge_hold
            self.assertEqual(fogg.cmd_up(cfg), 0)

        m_rel.assert_called_once_with(cfg)
        self.assertEqual(fogg.read_ms("last_tap"), 0)

    def test_hold_vs_tap_during_followup_and_pending_confirmation(self):
        cfg = self._cfg(tap_ms=250, double_ms=400, active_press="deactivate")
        clock = [115_000]

        # 1. Hold during pending confirmation preserves confirmation and submits reply.
        fogg.save_pending_confirmation(
            cfg,
            [("lock", {})],
            "lock the screen",
            {},
            {"prompt": "Lock the computer? Say yes to confirm.", "summary": "lock", "reason": "lock"},
        )
        fogg.write("followup", "10.0")
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "spawn"), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            self.assertEqual(fogg.read("mode"), "barge_hold")
            txt, conf = fogg._read_barge_reply(sess)
            self.assertEqual(txt, "Lock the computer? Say yes to confirm.")
            self.assertTrue(conf)
            clock[0] += 400
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_rel.assert_called_once_with(cfg)
        self.assertIsNotNone(fogg.load_pending_confirmation(cfg))

        # 2. Quick tap during pending confirmation cancels recording, clears confirmation, and dismisses.
        fogg.remove("recording")
        clock[0] += 1000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype") as m_vox:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        self.assertIsNone(fogg.load_pending_confirmation(cfg))
        self.assertEqual(self.server.messages[-1]["state"], "idle")

    def test_live_subtitles_defer_emit_buffers_until_enabled_and_finalizes_full_audio(self):
        cfg = {
            **self._cfg(),
            "subtitles": {
                "enabled": True,
                "url": "http://127.0.0.1:8179/inference",
                "interval_ms": 50,
                "min_audio_ms": 120,
                "max_chars": 280,
                "timeout_s": 2.0,
            },
        }
        sess = "defer-sess-1"
        fogg.write("recording", sess)

        class _FakeProc:
            def __init__(self, pcm):
                self._buf = io.BytesIO(pcm)
                self.stdout = self._buf
                self._done = False
            def poll(self):
                return 0 if self._done else None
            def terminate(self):
                self._done = True
            def wait(self, timeout=None):
                self._done = True
                return 0
            def kill(self):
                self._done = True

        pcm = b"\x10\x00" * (fogg.RATE // 4)  # 250ms of audio (> min_audio_ms)
        with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "best_mic_device", return_value="@DEFAULT_SOURCE@"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch("subprocess.Popen", return_value=_FakeProc(pcm)), \
             mock.patch.object(fogg, "whisper_infer_url", return_value="Yes do that"):
            live = fogg.LiveSubtitles(cfg, sess, emit_partials=True, defer_emit=True)
            self.assertTrue(live.start())
            deadline = time.monotonic() + 1.5
            while not live.last_text and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(live.last_text, "Yes do that")
            # While deferred, zero partial frames were sent to the overlay.
            self.assertEqual([m for m in self.server.messages if m.get("state") == "partial"], [])
            # Enabling partials flushes the already-buffered text right away.
            live.enable_partials()
            deadline = time.monotonic() + 1.5
            while not any(m.get("state") == "partial" for m in self.server.messages) and time.monotonic() < deadline:
                time.sleep(0.02)
            partials = [m["text"] for m in self.server.messages if m.get("state") == "partial"]
            self.assertEqual(partials[-1], "Yes do that")
            final = live.finalize()
            self.assertEqual(final, "Yes do that")

    def test_read_ahead_barge_in_memory_and_overlay_reference_promotion(self):
        cfg = self._cfg()
        answer = "Three tests failed: alpha, beta, and gamma."

        # 1. Non-streaming speak_answer barge-in marks displayed_in_full=True.
        ev_full = {"heard": "which tests failed"}
        with mock.patch.object(fogg, "speak_answer", return_value={"spoken": True, "barged_in": True, "said": "Three tests"}):
            fogg._deliver_answer(cfg, ev_full, answer, "which tests failed")
        self.assertTrue(ev_full.get("barged_in"))
        self.assertTrue(ev_full.get("displayed_in_full"))

        # 2. Streaming VoiceStream barge-in sets displayed_in_full ONLY when full text had reached overlay.
        class _FakeVS:
            def __init__(self, shown):
                self.show_overlay = True
                self.shown_text = shown
            def finish(self, text):
                pass
            def wait(self):
                return {"spoken": True, "barged_in": True, "said": "Three tests"}

        ev_stream_full = {"heard": "which tests failed"}
        fogg._deliver_answer(cfg, ev_stream_full, answer, "which tests failed", voice_stream=_FakeVS(answer))
        self.assertTrue(ev_stream_full.get("displayed_in_full"))

        ev_stream_partial = {"heard": "which tests failed"}
        fogg._deliver_answer(cfg, ev_stream_partial, answer, "which tests failed", voice_stream=_FakeVS("Three tests"))
        self.assertNotIn("displayed_in_full", ev_stream_partial)

        # 3. recent_exchanges() distinguishes full on-screen display from mid-generation cut-in.
        now_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 5))
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "time": now_s, "heard": "which tests failed",
                "barged_in": True, "displayed_in_full": True, "said": "Three tests",
                "did": [{"route": "answer", "args": {"text": answer}}],
            }) + "\n")
        out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 4}})
        self.assertIn("shown in full on screen; the user cut voice playback off early", out)
        self.assertNotIn("when you had got as far as", out)

        # 4. SparkOverlay promotes an active answer caption into the compact `said` reference on live partials.
        with open(os.path.join(fogg.HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        self.assertIn('if (kind === "answer" && caption.length > 0)', qml)
        self.assertIn("said = caption;", qml)

    def test_double_tap_command_and_off_modes(self):
        # Custom command mode
        cfg_cmd = self._cfg(double_tap_action="command", double_tap=["echo", "hi"])
        fogg.set_voice_persisted(True, cfg_cmd)
        clock = [120_000]
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype"), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            self.assertEqual(fogg.cmd_down(cfg_cmd), 0)
            clock[0] += 60
            self.assertEqual(fogg.cmd_up(cfg_cmd), 0)
            clock[0] += 120
            self.assertEqual(fogg.cmd_down(cfg_cmd), 0)
        m_spawn.assert_called_once_with(["echo", "hi"])
        self.assertTrue(fogg.voice_enabled(cfg_cmd))  # voice untouched

        # Disabled double-tap mode: 2nd tap deactivates instead of muting
        cfg_off = self._cfg(double_tap_action="off")
        clock[0] += 2000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype"):
            self.assertEqual(fogg.cmd_down(cfg_off), 0)
            clock[0] += 60
            self.assertEqual(fogg.cmd_up(cfg_off), 0)
            clock[0] += 120
            self.assertEqual(fogg.cmd_down(cfg_off), 0)
        self.assertTrue(fogg.voice_enabled(cfg_off))
        self.assertEqual(self.server.messages[-1]["state"], "idle")

    def test_cmd_toggle_deactivate_and_double_tap_mute(self):
        cfg = self._cfg()
        fogg.set_voice_persisted(True, cfg)
        clock = [200_000]

        def fake_start(sess):
            fogg.write("recording", sess)

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype") as m_vox:
            # 1st press when idle -> activates
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
            self.assertTrue(bool(fogg.read("recording")))
            # 2nd press after double_ms -> deactivates (toggle off)
            clock[0] += 1000
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
            self.assertEqual(fogg.read("recording"), "")
            self.assertEqual(self.server.messages[-1]["state"], "idle")
            # 3rd press within double_ms of deactivation -> mutes voice!
            clock[0] += 150
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
        self.assertFalse(fogg.voice_enabled(cfg))
        self.assertEqual(self.server.messages[-1]["text"], "Voice muted")
        self.assertGreaterEqual(m_vox.call_count, 1)

    def test_double_tap_mute_does_not_pause_other_audio_but_hold_and_latch_do(self):
        import threading

        cfg = self._cfg(tap_ms=250, double_ms=400, double_tap_action="mute_voice")
        fogg.set_voice_persisted(True, cfg)
        clock = [300_000]

        def fake_start(sess):
            fogg.write("recording", sess)

        # 1. Double-tap via cmd_down/cmd_up to mute AND unmute must never call audio_hold.
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype"), \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            # Double-tap 1: mute
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            stop_ev = threading.Event()
            t = fogg._start_deferred_key_audio_hold(cfg, sess, stop_ev)
            self.assertIsNotNone(t)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
            clock[0] += 150
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)
            t.join(timeout=1.0)
            self.assertFalse(fogg.voice_enabled(cfg))

            # Double-tap 2: unmute
            clock[0] += 1000
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess2 = fogg.read("recording")
            stop_ev2 = threading.Event()
            t2 = fogg._start_deferred_key_audio_hold(cfg, sess2, stop_ev2)
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)
            clock[0] += 140
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)
            t2.join(timeout=1.0)
            self.assertTrue(fogg.voice_enabled(cfg))

        m_hold.assert_not_called()

        # 2. Double-tap via cmd_toggle also never calls audio_hold.
        clock[0] += 2000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype"), \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
            clock[0] += 160
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
        self.assertFalse(fogg.voice_enabled(cfg))
        m_hold.assert_not_called()

        # 3. Push-to-talk hold (>= tap_ms) acquires audio_hold once tap_ms elapses.
        clock[0] += 2000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            ks = fogg.keys_settings(cfg)
            self.assertEqual(fogg._key_audio_hold_ready_locked(ks, sess, clock[0] + 100), "wait")
            self.assertEqual(fogg._key_audio_hold_ready_locked(ks, sess, clock[0] + 250), "ready")
            stop_ev = threading.Event()
            clock[0] += 260
            t = fogg._start_deferred_key_audio_hold(cfg, sess, stop_ev)
            t.join(timeout=1.0)
            m_hold.assert_called_once_with(cfg, "fogg-key")
        fogg.remove("recording")
        fogg.remove("mode")

        # 4. Single tap-to-latch acquires audio_hold once double_ms elapses without a second tap.
        clock[0] += 2000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
            ks = fogg.keys_settings(cfg)
            self.assertEqual(fogg._key_audio_hold_ready_locked(ks, sess, clock[0] + 200), "wait")
            self.assertEqual(fogg._key_audio_hold_ready_locked(ks, sess, clock[0] + 400), "ready")
            clock[0] += 420
            stop_ev = threading.Event()
            t = fogg._start_deferred_key_audio_hold(cfg, sess, stop_ev)
            t.join(timeout=1.0)
            m_hold.assert_called_once_with(cfg, "fogg-key")
        fogg.remove("recording")
        fogg.remove("last_tap")

        # 5. When double-tap is disabled, cmd_down acquires audio_hold immediately.
        cfg_off = self._cfg(double_tap_action="off")
        clock[0] += 2000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            self.assertEqual(fogg.cmd_down(cfg_off), 0)
            m_hold.assert_called_once_with(cfg_off, "fogg-key")
        fogg.remove("recording")
        fogg.remove("mode")

    def test_activation_key_and_voice_routes_and_cli(self):
        cfg = self._cfg()
        # Shipped config.toml defaults & route presence
        import tomllib
        with open(os.path.join(fogg.HERE, "config.toml"), "rb") as f:
            shipped = tomllib.load(f)
        self.assertEqual(shipped["keys"]["active_press"], "deactivate")
        self.assertEqual(shipped["keys"]["double_tap_action"], "mute_voice")
        route_names = {r["name"] for r in shipped.get("route", [])}
        self.assertIn("activation_key", route_names)

        # Voice route: status & toggle
        fogg.set_voice_persisted(True, cfg)
        voice_route = next(r for r in shipped["route"] if r["name"] == "voice")
        res_st = fogg.perform(cfg, voice_route, {"state": "status"}, "is voice muted?", dry=False)
        self.assertEqual(res_st["kind"], "answer")
        self.assertIn("on", res_st["label"].lower())
        res_tg = fogg.perform(cfg, voice_route, {"state": "toggle"}, "toggle voice", dry=False)
        self.assertEqual(res_tg["label"], "Voice off")
        self.assertFalse(fogg.voice_enabled(cfg))
        self.assertTrue(res_tg["voice_toggle"])

        # activation_key route: status, active_press, double_tap, double_ms, tap_ms, dry-run
        ak_route = next(r for r in shipped["route"] if r["name"] == "activation_key")
        res = fogg.perform(cfg, ak_route, {"op": "status"}, "what does the activation button do?", dry=False)
        self.assertIn("deactivates Fogg", res["label"])
        self.assertIn("mutes or unmutes", res["label"])

        res_dry = fogg.perform(cfg, ak_route, {"op": "active_press", "value": "interrupt"}, "set active press to interrupt", dry=True)
        self.assertIn("Would set", res_dry["label"])
        self.assertEqual(cfg["keys"]["active_press"], "deactivate")

        res_ap = fogg.perform(cfg, ak_route, {"op": "active_press", "value": "interrupt"}, "set active press to interrupt", dry=False)
        self.assertEqual(cfg["keys"]["active_press"], "interrupt")
        self.assertIn("interrupts", res_ap["label"])

        res_dt = fogg.perform(cfg, ak_route, {"op": "double_tap", "value": "off"}, "disable double tap", dry=False)
        self.assertEqual(cfg["keys"]["double_tap_action"], "off")
        self.assertIn("disabled", res_dt["label"].lower())

        res_ms = fogg.perform(cfg, ak_route, {"op": "double_ms", "value": "550ms"}, "set double tap window to 550ms", dry=False)
        self.assertEqual(cfg["keys"]["double_ms"], 550)
        self.assertIn("550", res_ms["label"])

        res_tap = fogg.perform(cfg, ak_route, {"op": "tap_ms", "value": "300"}, "set tap threshold to 300", dry=False)
        self.assertEqual(cfg["keys"]["tap_ms"], 300)
        self.assertIn("300", res_tap["label"])

        # CLI `fogg keys` & `fogg voice toggle` & status_snapshot
        buf = io.StringIO()
        with mock.patch("sys.stdout", new=buf):
            self.assertEqual(fogg.cmd_keys(cfg, ["active-press", "deactivate"]), 0)
            self.assertEqual(fogg.cmd_keys(cfg, ["double-tap", "mute_voice"]), 0)
            self.assertEqual(fogg.cmd_voice(cfg, ["on", "--osd"]), 0)
        self.assertEqual(cfg["keys"]["active_press"], "deactivate")
        self.assertEqual(cfg["keys"]["double_tap_action"], "mute_voice")
        self.assertTrue(fogg.voice_enabled(cfg))
        self.assertEqual(self.server.messages[-1]["text"], "Voice unmuted")

        with mock.patch.object(fogg, "_svc_active", return_value=False):
            snap = fogg.status_snapshot(cfg)
        self.assertEqual(snap["active_press"], "deactivate")
        self.assertEqual(snap["double_tap_action"], "mute_voice")

        # UI settings page aliases
        import ui.settings as ui_settings
        self.assertEqual(ui_settings.resolve_page_id("activation"), "overlay")
        self.assertEqual(ui_settings.resolve_page_id("button"), "overlay")
        self.assertEqual(ui_settings.resolve_page_id("keys"), "overlay")

    def test_smart_hybrid_latched_submits_spoken_and_silently_cancels_empty(self):
        cfg = self._cfg(tap_ms=250, double_ms=400, active_press="deactivate")
        clock = [500_000]

        def fake_start(sess):
            fogg.write("recording", sess)

        # 1. Quick tap (< tap_ms) latches recording and sets `latched`; 2nd tap after double_ms calls release(latched=True).
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            self.assertEqual(fogg.read("latched"), "")
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
        self.assertEqual(fogg.read("latched"), sess)
        self.assertEqual(fogg.read_ms("last_tap"), 500_080)

        clock[0] += 1500
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_rel.assert_called_once_with(cfg, latched=True)

        # 2. finish(from_latch=True) with speech submits to handle() and does not set last_tap.
        fogg.remove("last_tap")
        fogg.remove("cancel_at")
        fogg.write("recording", "500001")
        fogg.write("latched", "500001")
        with mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "handle", return_value={"heard": "check disk space", "did": [{"route": "answer", "args": {"text": "634 GB free."}}]}) as m_handle:
            fogg.finish(cfg, session="500001", preheard="check disk space", from_latch=True)
        m_handle.assert_called_once()
        self.assertEqual(m_handle.call_args[0][1], "check disk space")
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(fogg.read_ms("last_tap"), 0)

        # 3. finish(from_latch=True) with stream-confirmed silence cancels immediately without
        #    flashing 'thinking', calling heard_text(), or showing 'Heard nothing'.
        self.server.messages.clear()
        fogg.remove("last_tap")
        fogg.remove("cancel_at")
        fogg.write("recording", "500002")
        fogg.write("latched", "500002")
        with mock.patch.object(fogg, "now_ms", return_value=505_000), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "heard_text") as m_heard, \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish(cfg, session="500002", preheard="", from_latch=True, stream_confirmed_empty=True)
        m_vox.assert_called_once_with("record", "cancel", timeout=5)
        m_heard.assert_not_called()
        m_handle.assert_not_called()
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(fogg.read_ms("cancel_at"), 505_000)
        self.assertEqual(fogg.read_ms("last_tap"), 505_000)
        self.assertEqual([m["state"] for m in self.server.messages], ["idle"])
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")

        # 4. finish(from_latch=True) with batch STT fallback returning empty cancels silently (no 'Heard nothing').
        self.server.messages.clear()
        fogg.remove("last_tap")
        fogg.remove("cancel_at")
        fogg.write("recording", "500003")
        fogg.write("latched", "500003")
        with mock.patch.object(fogg, "now_ms", return_value=508_000), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "heard_text", return_value=""), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish(cfg, session="500003", preheard="", from_latch=True, stream_confirmed_empty=False)
        m_handle.assert_not_called()
        self.assertEqual(fogg.read_ms("cancel_at"), 508_000)
        self.assertEqual(fogg.read_ms("last_tap"), 508_000)
        self.assertEqual(self.server.messages[-1]["state"], "idle")
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")
        self.assertFalse(any(m.get("text") == "Heard nothing" for m in self.server.messages))

        # 5. finish(from_latch=True) with batch STT fallback returning speech submits normally.
        fogg.write("recording", "500004")
        fogg.write("latched", "500004")
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "heard_text", return_value="open browser"), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "handle", return_value={"heard": "open browser", "did": []}) as m_handle:
            fogg.finish(cfg, session="500004", preheard="", from_latch=True, stream_confirmed_empty=False)
        m_handle.assert_called_once()
        self.assertEqual(m_handle.call_args[0][1], "open browser")

        # 6. cmd_toggle sets `latched` on start, and 2nd press while recording calls release(latched=True).
        clock[0] = 520_000
        fogg.remove("recording")
        fogg.remove("latched")
        fogg.remove("last_tap")
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
            t_sess = fogg.read("recording")
        self.assertEqual(fogg.read("latched"), t_sess)
        clock[0] += 1000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
        m_rel.assert_called_once_with(cfg, latched=True)

        # 7. Duplicate cmd_down within 120ms while holding (multi-bound chord) keeps active hold intact.
        clock[0] = 530_000
        fogg.remove("recording")
        fogg.remove("latched")
        fogg.remove("last_tap")
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            hold_sess = fogg.read("recording")
        clock[0] += 25
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
        m_vox.assert_not_called()
        m_rel.assert_not_called()
        self.assertEqual(fogg.read("recording"), hold_sess)
        self.assertEqual(fogg.read("mode"), "started")
        fogg.remove("recording")
        fogg.remove("mode")

        # 8. LiveSubtitles.finalize() sets final_ok=True on clean empty inference and False on STT error.
        sub_cfg = {
            **cfg,
            "subtitles": {
                "enabled": True,
                "url": "http://127.0.0.1:8179/inference",
                "interval_ms": 50,
                "min_audio_ms": 120,
                "max_chars": 280,
                "timeout_s": 2.0,
            },
        }
        pcm = b"\x01\x00" * (fogg.RATE // 4)
        live_ok = fogg.LiveSubtitles(sub_cfg, "s-empty", emit_partials=False)
        live_ok._endpoint = ("http://127.0.0.1:8179/inference", False)
        live_ok._pcm = bytearray(pcm)
        live_ok._total_bytes = len(pcm)
        with mock.patch.object(fogg, "whisper_infer_url", return_value=""):
            self.assertEqual(live_ok.finalize(), "")
        self.assertTrue(live_ok.final_ok)

        live_err = fogg.LiveSubtitles(sub_cfg, "s-err", emit_partials=False)
        live_err._endpoint = ("http://127.0.0.1:8179/inference", False)
        live_err._pcm = bytearray(pcm)
        live_err._total_bytes = len(pcm)
        with mock.patch.object(fogg, "whisper_infer_url", side_effect=OSError("down")):
            self.assertEqual(live_err.finalize(), "")
        self.assertFalse(live_err.final_ok)

        # 9. SparkOverlay.qml tracks latched state cleanly without rendering info buttons under the orb
        #    and without stealing keyboard focus.
        with open(os.path.join(fogg.HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        self.assertIn("property bool latched: false", qml)
        self.assertIn('if (m.state === "latched")', qml)
        self.assertNotIn("id: latchBar", qml)
        self.assertNotIn("Listening · Tap to send", qml)
        self.assertIn("WlrKeyboardFocus.None", qml)

    def test_worker_emits_latched_ui_after_double_tap_window_and_finalizes_latch(self):
        import threading

        cfg = self._cfg(tap_ms=250, double_ms=400, active_press="deactivate")
        sess = "600001"
        clock = [600_000]
        fogg.write("recording", sess)
        fogg.write("latched", sess)
        fogg.write("last_tap", 600_000)

        class _FakeLive:
            def __init__(self, *args, **kwargs):
                self.last_text = ""
                self.final_ok = True
            def start(self):
                return True
            def stop(self):
                return self.last_text
            def finalize(self):
                self.final_ok = True
                return ""

        fin_calls = []

        def fake_finish(c, brain, s, draft="", preheard="", from_latch=False, stream_confirmed_empty=False):
            fin_calls.append({
                "session": s, "draft": draft, "preheard": preheard,
                "from_latch": from_latch, "stream_confirmed_empty": stream_confirmed_empty,
            })
            fogg.remove("recording")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="recording"), \
             mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "subtitles_enabled", return_value=True), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "finish", side_effect=fake_finish):
            t = threading.Thread(target=fogg.cmd_worker, args=(cfg, sess), daemon=True)
            t.start()
            # Before double_ms elapses, latched pill must NOT flash.
            time.sleep(0.06)
            self.assertFalse(any(m.get("state") == "latched" for m in self.server.messages))
            # Once double_ms elapses, latched pill is sent once.
            clock[0] += 450
            deadline = time.monotonic() + 1.5
            while not any(m.get("state") == "latched" for m in self.server.messages) and time.monotonic() < deadline:
                time.sleep(0.01)
            latched_msgs = [m for m in self.server.messages if m.get("state") == "latched"]
            self.assertEqual(len(latched_msgs), 1)
            self.assertTrue(latched_msgs[0]["latched"])
            # Trigger latched release and verify worker passes from_latch & stream_confirmed_empty.
            fogg.write("release", f"{sess} latch")
            t.join(timeout=2.0)
        self.assertEqual(len(fin_calls), 1)
        self.assertTrue(fin_calls[0]["from_latch"])
        self.assertTrue(fin_calls[0]["stream_confirmed_empty"])
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(fogg.read("release"), "")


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
        self.assertEqual(manifest["name"], "Fogg")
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


class TestBackgroundHarnessTasks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-bgtask-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patches = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "SOCK", self.sock_path),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "HEARD", os.path.join(self.run_dir, "heard.txt")),
            mock.patch.object(fogg, "VOXTYPE_STATE", os.path.join(self.run_dir, "voxtype_state")),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        try:
            fogg.task_cancel("all")
        except Exception:
            pass
        for p in reversed(self.patches):
            p.stop()
        self.server.close()
        self.tmp.cleanup()

    def _logged(self):
        try:
            with open(fogg.LOG, encoding="utf-8") as fh:
                return [json.loads(line) for line in fh if line.strip()]
        except OSError:
            return []

    def test_background_handoff_keeps_command_running_and_new_turn_answers(self):
        import sys
        marker = os.path.join(self.tmp.name, "finished.marker")
        fake_claude = (
            "import json, sys, time\n"
            f"marker = {marker!r}\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'s-bg'}), flush=True)\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash','input':{'command':'pytest'}}]}}), flush=True)\n"
            "time.sleep(1.2)\n"
            "with open(marker, 'w') as fh:\n"
            "    fh.write('done')\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'Build finished cleanly.','session_id':'s-bg','num_turns':1}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 25, "session_ttl_s": 0, "on_interrupt": "background"},
            "keys": {"active_press": "deactivate", "double_tap_action": "off"},
            "voice": {"enabled": False},
            "route": [
                {"name": "harness", "action": "harness", "args": {"task": "task"}},
                {"name": "task", "action": "task", "args": {"op": {"optional": True}, "target": {"optional": True}, "value": {"optional": True}}},
                {"name": "answer", "action": "answer", "args": {"text": "text"}},
            ],
        }

        t1_done = threading.Event()
        t1_err = []

        def run_turn1():
            try:
                fogg.write("recording", "1000")
                with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
                     mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
                     mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "run pytest"})], {"model_ms": 5})):
                    fogg.finish(cfg, session="1000", preheard="run pytest")
            except BaseException as e:
                t1_err.append(e)
            finally:
                t1_done.set()

        th = threading.Thread(target=run_turn1, daemon=True)
        th.start()

        deadline = time.monotonic() + 5.0
        while not (fogg.read("stage").startswith("acting ") and fogg._has_foreground_task()) and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(fogg._has_foreground_task(), "foreground task never registered")

        # Option 1 UX: even with active_press='deactivate', pressing the key while a foreground
        # harness command runs backgrounds it and starts recording immediately in one press.
        started_sessions = []

        def fake_start(sess):
            started_sessions.append(sess)
            fogg.write("recording", sess)

        with mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"):
            self.assertEqual(fogg.cmd_down(cfg), 0)

        self.assertEqual(len(started_sessions), 1, "expected immediate recording in 1 press")
        self.assertTrue(t1_done.wait(timeout=4), "turn 1 did not release busy promptly on background handoff")
        self.assertEqual(t1_err, [])

        # Prior task must still be alive in background mode while Turn 2 runs.
        bg_tasks = fogg.tasks_list()
        self.assertEqual(len(bg_tasks), 1)
        self.assertEqual(bg_tasks[0]["mode"], "background")

        # Router prompt context sees the running background task.
        q = fogg.question("what's the weather?", {"class": "foot", "title": "~"})
        self.assertIn("Running background tasks:", q)
        self.assertIn("run pytest", q)

        # Turn 2 answers immediately without disturbing the background task.
        s2 = started_sessions[0]
        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Sunny and 20 degrees."})], {"model_ms": 5})):
            fogg.finish(cfg, session=s2, preheard="what's the weather?")

        # Wait for the backgrounded Turn 1 command to complete on its own.
        end_wait = time.monotonic() + 6.0
        while (not os.path.exists(marker) or fogg.tasks_list()) and time.monotonic() < end_wait:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(marker), "backgrounded command was aborted instead of finishing")
        self.assertEqual(fogg.tasks_list(), [])
        # Give background announcement a moment to log.
        ann_wait = time.monotonic() + 3.0
        while not any(e.get("background_task") for e in self._logged()) and time.monotonic() < ann_wait:
            time.sleep(0.05)
        logs = self._logged()
        self.assertTrue(any(e.get("backgrounded") and e.get("heard") == "run pytest" for e in logs))
        self.assertTrue(any(e.get("background_task") and e.get("heard") == "run pytest" for e in logs))

    def test_cmd_cancel_hard_aborts_foreground_task_even_in_background_mode(self):
        import sys
        marker = os.path.join(self.tmp.name, "should_not_exist.marker")
        fake_claude = (
            "import json, time\n"
            f"marker = {marker!r}\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'s-abort'}), flush=True)\n"
            "time.sleep(20)\n"
            "open(marker, 'w').write('bad')\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 25, "session_ttl_s": 0, "on_interrupt": "background"},
            "voice": {"enabled": False},
            "route": [{"name": "harness", "action": "harness", "args": {"task": "task"}}],
        }
        t_done = threading.Event()

        def run_turn():
            try:
                fogg.write("recording", "2000")
                with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
                     mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
                     mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "hang"})], {"model_ms": 5})):
                    fogg.finish(cfg, session="2000", preheard="hang")
            finally:
                t_done.set()

        threading.Thread(target=run_turn, daemon=True).start()
        deadline = time.monotonic() + 5.0
        while not fogg._has_foreground_task() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(fogg._has_foreground_task())

        with mock.patch.object(fogg, "voxtype_state", return_value="idle"):
            self.assertEqual(fogg.cmd_cancel(cfg), 0)
        self.assertTrue(t_done.wait(timeout=4), "cmd_cancel did not abort foreground task promptly")
        self.assertEqual(fogg.tasks_list(), [])
        self.assertFalse(os.path.exists(marker))

    def test_task_route_settings_cli_snapshot_and_tray(self):
        import importlib
        import subprocess
        import sys

        # Setting validation
        self.assertEqual(fogg.normalize_setting("harness", "on_interrupt", "bg"), "background")
        self.assertEqual(fogg.normalize_setting("harness", "on_interrupt", "kill"), "abort")
        self.assertEqual(fogg.normalize_setting("harness", "max_concurrent", "9"), 5)
        self.assertEqual(fogg.normalize_setting("harness", "max_concurrent", "0"), 1)
        with self.assertRaises(fogg.Problem):
            fogg.normalize_setting("harness", "on_interrupt", "bogus")

        # Seed a real sleeping process in tasks.json so _pid_alive is True.
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            fogg._tasks_save([{
                "id": "abc12345",
                "pid": sleeper.pid,
                "task": "compile release build",
                "heard": "compile release build",
                "label": "compile release build",
                "mode": "background",
                "progress": "Running cargo build",
                "started_at": time.time() - 12,
            }])
            cfg_path = os.path.join(self.cfg_dir, "config.toml")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write('[harness]\non_interrupt = "background"\nmax_concurrent = 1\n')
            with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
                cfg = fogg.load_config()
                res_list = fogg.task_run(cfg, op="list")
                self.assertIn("compile release build", res_list["label"])
                self.assertIn("Running cargo build", res_list["label"])

                # Status snapshot includes running tasks & interrupt mode.
                with mock.patch.object(fogg, "_svc_active", return_value=False), \
                     mock.patch.object(fogg, "overlay_send", return_value=True):
                    snap = fogg.status_snapshot(cfg)
                self.assertEqual(snap["running_task_count"], 1)
                self.assertEqual(snap["running_tasks"][0]["id"], "abc12345")
                self.assertEqual(snap["harness_on_interrupt"], "background")

                # Tray menu & tooltip expose Active Tasks.
                ui_tray = importlib.import_module("ui.tray")
                menu = ui_tray.build_menu_spec({
                    "voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25,
                    "running_tasks": snap["running_tasks"],
                })
                task_node = next((m for m in menu if str(m.get("label", "")).startswith("Active Tasks")), None)
                self.assertIsNotNone(task_node)
                self.assertEqual(task_node["children"][0]["action"], "cancel_task:abc12345")
                _, tip = ui_tray.format_tooltip({
                    "voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25,
                    "running_tasks": snap["running_tasks"],
                })
                self.assertIn("1 task", tip)

                # Max concurrent enforcement
                with self.assertRaises(fogg.Problem) as cm:
                    fogg.harness_start_and_wait(cfg, "second task")
                self.assertIn("Already running 1 tasks", str(cm.exception))

                # Mode switching via voice route
                res_m1 = fogg.task_run(cfg, op="mode", value="abort")
                self.assertIn("abort", res_m1["label"].lower())
                self.assertEqual(cfg["harness"]["on_interrupt"], "abort")
                res_m2 = fogg.task_run(cfg, op="mode", value="toggle")
                self.assertIn("background", res_m2["label"].lower())
                self.assertEqual(cfg["harness"]["on_interrupt"], "background")

                # Cancel via voice route terminates sleeper cleanly
                res_c = fogg.task_run(cfg, op="cancel", target="release")
                self.assertIn("Cancelled compile release build", res_c["label"])
                self.assertEqual(fogg.tasks_list(), [])
                sleeper.wait(timeout=3)
        finally:
            if sleeper.poll() is None:
                sleeper.kill()
                sleeper.wait()


class TestOverlaySingleInstance(unittest.TestCase):
    """One overlay to a socket: a second one binding it leaves the first frozen
    on whatever it was showing, with the rest of the turn going elsewhere."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-overlay-claim-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.run_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.pidfile = os.path.join(self.run_dir, "overlay.pid")
        self.patcher = mock.patch.multiple(fogg, RUN=self.run_dir, SOCK=self.sock_path)
        self.patcher.start()
        self.procs = []

    def tearDown(self):
        self.patcher.stop()
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        self.tmp.cleanup()

    def _fake_overlay_process(self):
        import subprocess
        import sys
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "overlay"])
        self.procs.append(p)
        deadline = time.monotonic() + 5.0
        while not fogg._is_overlay_process(p.pid) and time.monotonic() < deadline:
            time.sleep(0.01)
        return p

    def test_overlay_binds_the_runtime_dir_of_its_own_install(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        with open(os.path.join(HERE, "overlay", "shell.qml"), encoding="utf-8") as f:
            shell = f.read()
        # A checkout's overlay takes its socket from FOGG_RUNTIME_DIR, not the live one.
        self.assertIn('readonly property string runDir: Quickshell.env("FOGG_RUNTIME_DIR")', qml)
        # By itself it checks the socket before binding it, and leaves if it is taken.
        self.assertIn("prepareSocket: true", shell)
        self.assertIn("standalone: true", shell)
        self.assertIn("if (root.standalone)\n                    Qt.quit();", qml)

    def test_cmd_overlay_passes_its_runtime_dir_and_starts_quickshell(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(fogg, "load_config", return_value={}), \
             mock.patch.object(fogg.os, "execvp") as m_exec:
            os.environ.pop("FOGG_RUNTIME_DIR", None)
            fogg.cmd_overlay()
            self.assertEqual(os.environ["FOGG_RUNTIME_DIR"], self.run_dir)
        m_exec.assert_called_once_with("qs", ["qs", "-p", os.path.join(HERE, "overlay")])
        with open(self.pidfile) as f:
            self.assertEqual(int(f.read()), os.getpid())

    def test_cmd_overlay_gives_way_to_an_overlay_that_answers(self):
        server = FakeOverlayServer(self.sock_path)
        try:
            with mock.patch.object(fogg.os, "execvp") as m_exec:
                self.assertEqual(fogg.cmd_overlay(), 0)
            m_exec.assert_not_called()
            # The live overlay keeps its socket, and still hears what is sent.
            self.assertTrue(fogg.overlay("done", text="Still here"))
            self.assertEqual(server.messages[-1]["text"], "Still here")
        finally:
            server.close()

    def test_claim_clears_a_dead_socket_and_a_dead_owner(self):
        dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        dead.bind(self.sock_path)
        dead.close()
        with open(self.pidfile, "w") as f:
            f.write("999999999")
        self.assertTrue(fogg.overlay_claim())
        self.assertFalse(os.path.exists(self.sock_path))
        with open(self.pidfile) as f:
            self.assertEqual(int(f.read()), os.getpid())

    def test_claim_gives_way_to_an_overlay_still_coming_up(self):
        p = self._fake_overlay_process()
        with open(self.pidfile, "w") as f:
            f.write(str(p.pid))
        self.assertFalse(fogg.overlay_claim())
        self.assertIsNone(p.poll())
        with open(self.pidfile) as f:
            self.assertEqual(int(f.read()), p.pid)

    def test_claim_replaces_an_overlay_that_lost_its_socket(self):
        p = self._fake_overlay_process()
        with open(self.pidfile, "w") as f:
            f.write(str(p.pid))
        long_ago = time.time() - fogg.OVERLAY_BOOT_S - 5
        os.utime(self.pidfile, (long_ago, long_ago))
        self.assertTrue(fogg.overlay_claim())
        self.assertIsNotNone(p.wait(timeout=5))
        with open(self.pidfile) as f:
            self.assertEqual(int(f.read()), os.getpid())

    def test_claim_leaves_alone_a_process_that_is_not_an_overlay(self):
        import subprocess
        import sys
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.procs.append(p)
        with open(self.pidfile, "w") as f:
            f.write(str(p.pid))
        long_ago = time.time() - fogg.OVERLAY_BOOT_S - 5
        os.utime(self.pidfile, (long_ago, long_ago))
        self.assertTrue(fogg.overlay_claim())
        self.assertIsNone(p.poll())

    def test_start_does_not_leave_an_unreachable_overlay_behind(self):
        child = mock.Mock()
        child.poll.return_value = None
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1)), \
             mock.patch.object(fogg, "spawn", return_value=child) as m_spawn, \
             mock.patch.object(fogg, "_overlay_answers", return_value=False):
            self.assertFalse(fogg.overlay_start())
        m_spawn.assert_called_once()
        child.terminate.assert_called_once()

    def test_start_restarts_a_unit_that_is_up_but_unreachable(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv[2])
            return mock.Mock(returncode=0)

        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch.object(fogg, "_overlay_answers", side_effect=[False, True]):
            self.assertTrue(fogg.overlay_start())
        self.assertEqual(calls, ["cat", "start", "restart"])
        m_spawn.assert_not_called()

    def test_start_is_a_no_op_when_an_overlay_answers(self):
        server = FakeOverlayServer(self.sock_path)
        try:
            with mock.patch("subprocess.run") as m_run, mock.patch.object(fogg, "spawn") as m_spawn:
                self.assertTrue(fogg.overlay_start())
            m_run.assert_not_called()
            m_spawn.assert_not_called()
        finally:
            server.close()


class VoiceVolumeSliderTests(unittest.TestCase):
    def setUp(self):
        import shutil
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), self.cfg_path)
        self._env = mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self.tmp.cleanup()

    def test_voice_volume_reaches_player_status_and_widget(self):
        self.assertNotIn("--volume", fogg._player_argv("pw-play", raw=True))
        argv = fogg._player_argv("pw-play", raw=True, volume=0.4)
        self.assertEqual(argv[argv.index("--volume") + 1], "0.40")
        self.assertEqual(argv[-1], "-")
        self.assertIn("--volume=32768", fogg._player_argv("paplay", volume=0.5))
        self.assertFalse(any(a.startswith("--volume") for a in fogg._player_argv("paplay")))

        cfg = fogg.load_config()
        self.assertEqual(fogg.voice_settings(cfg)["volume"], 1.0)
        self.assertEqual(fogg.voice_settings({"voice": {"volume": 7}})["volume"], 1.0)
        self.assertEqual(fogg.voice_settings({"voice": {"volume": -1}})["volume"], 0.0)

        with mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(fogg.cmd_config(cfg, ["set", "voice.volume", "0.35"]), 0)
        cfg = fogg.load_config()
        self.assertEqual(fogg.voice_settings(cfg)["volume"], 0.35)
        with mock.patch.object(fogg, "_svc_active", return_value=False):
            self.assertEqual(fogg.status_snapshot(cfg)["voice_volume"], 0.35)

        with open(os.path.join(HERE, "fogg_core", "voice.py"), encoding="utf-8") as fh:
            voice_src = fh.read()
        self.assertEqual(voice_src.count("volume=voice_settings("), 2, "both playback paths must pass voice.volume")

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        self.assertEqual(bar_qml.count("PanelSlider {"), 1)
        self.assertIn("onReleased: function(v) { root.triggerSetVolume(v) }", bar_qml)
        self.assertIn('{ kind: "volume", id: "voice" }', bar_qml)
        self.assertIn('runAction(["config", "set", "voice.volume", String(num)])', svc_qml)
        self.assertIn("data.voice_volume", svc_qml)


class OpusOptimizationTests(unittest.TestCase):
    def test_claude_cli_env_lean_defaults_and_overrides(self):
        env_st = fogg._claude_cli_env(single_turn=True, base_env={})
        self.assertEqual(env_st["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], "1")

        # Multi-step harness keeps repo CLAUDE.md and background tasks enabled.
        env_h = fogg._claude_cli_env(single_turn=False, base_env={})
        self.assertEqual(env_h["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        self.assertEqual(env_h["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertNotIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS", env_h)
        self.assertNotIn("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", env_h)

        # Explicit caller env overrides are preserved.
        env_ov = fogg._claude_cli_env(single_turn=True, base_env={"DISABLE_NON_ESSENTIAL_MODEL_CALLS": "0"})
        self.assertEqual(env_ov["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "0")

        # _harness_claude_env inherits common lean vars without disabling CLAUDE.md.
        with mock.patch.dict(os.environ, {}, clear=True):
            henv = fogg._harness_claude_env(60)
        self.assertEqual(henv["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        self.assertEqual(henv["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertNotIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS", henv)

    def test_desktop_apps_cache_and_mtime_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "applications")
            os.makedirs(app_dir)
            with open(os.path.join(app_dir, "alpha.desktop"), "w", encoding="utf-8") as fh:
                fh.write("[Desktop Entry]\nType=Application\nName=AlphaApp\n")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp, "XDG_DATA_DIRS": tmp}):
                fogg._DESKTOP_APPS_CACHE["key"] = None
                fogg._DESKTOP_APPS_CACHE["apps"] = None
                first = fogg.desktop_apps()
                self.assertEqual([a["name"] for a in first], ["AlphaApp"])
                # Second call hits cache without re-reading directory entries.
                with mock.patch("os.listdir", side_effect=AssertionError("should use cache")):
                    second = fogg.desktop_apps()
                self.assertEqual([a["name"] for a in second], ["AlphaApp"])
                # Adding a new .desktop file changes dir mtime and invalidates cache.
                new_path = os.path.join(app_dir, "beta.desktop")
                with open(new_path, "w", encoding="utf-8") as fh:
                    fh.write("[Desktop Entry]\nType=Application\nName=BetaApp\n")
                st = os.stat(app_dir)
                os.utime(app_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                third = fogg.desktop_apps()
                self.assertEqual([a["name"] for a in third], ["AlphaApp", "BetaApp"])


class TestDictationMode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as fh:
            with open(self.cfg_path, "w", encoding="utf-8") as out:
                out.write(fh.read())
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            SOCK=self.sock_path,
            HEARD=os.path.join(self.run_dir, "heard.txt"),
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.cfg_dir,
            LOG=self.log_path,
        )
        self.patcher.start()
        self.env_patcher = mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path})
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_dictation_settings_and_normalization(self):
        ds = fogg.dictation_settings({})
        self.assertTrue(ds["enabled"])
        self.assertEqual(set(ds.keys()), {"enabled", "output", "trailing", "max_seconds"})
        self.assertEqual(ds["output"], "type")
        self.assertEqual(ds["trailing"], "")
        self.assertEqual(ds["max_seconds"], 300)

        self.assertEqual(fogg.normalize_setting("dictation", "output", "copy"), "clipboard")
        self.assertEqual(fogg.normalize_setting("dictation", "trailing", "space"), " ")
        self.assertEqual(fogg.normalize_setting("dictation", "trailing", "enter"), "\n")
        self.assertEqual(fogg.normalize_setting("dictation", "trailing", "none"), "")

    def test_sync_config_defaults_strips_lithuanian_and_language_keys(self):
        import tomllib
        legacy = os.path.join(self.tmp.name, "legacy_lang.toml")
        with open(legacy, "w", encoding="utf-8") as fh:
            fh.write(
                '[dictation]\n'
                'enabled = true\n'
                'language = "lt"\n'
                'languages = ["en", "lt"]\n'
                'output = "type"\n'
                'trailing = ""\n'
                'max_seconds = 300\n\n'
                '[subtitles]\n'
                'url = "http://127.0.0.1:8179/inference"\n'
                'lt_url = "http://127.0.0.1:8178/v1/audio/transcriptions"\n'
                'language = "en"\n\n'
                '[wake]\n'
                'language = "en"\n\n'
                '[voice]\n'
                'language = "English"\n\n'
                '[[route]]\n'
                'name = "dictation"\n'
                'description = "Check or configure Fogg\'s plain speech-to-text dictation mode: switch language (\'switch dictation to Lithuanian/English\')."\n'
                'action = "dictation"\n'
                '[route.args.op]\n'
                'map = { status = "status", language = "language", output = "output", on = "on", off = "off" }\n'
                'optional = true\n'
            )
        changes = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), legacy)
        for key in ("-dictation.language", "-dictation.languages", "-subtitles.lt_url",
                    "-subtitles.language", "-wake.language", "-voice.language", "~route.dictation"):
            self.assertIn(key, changes)
        with open(legacy, "rb") as fh:
            parsed = tomllib.load(fh)
        self.assertNotIn("language", parsed["dictation"])
        self.assertNotIn("languages", parsed["dictation"])
        self.assertNotIn("lt_url", parsed["subtitles"])
        self.assertNotIn("language", parsed["subtitles"])
        self.assertNotIn("language", parsed["wake"])
        self.assertNotIn("language", parsed["voice"])
        dict_route = next(r for r in parsed["route"] if r.get("name") == "dictation")
        self.assertNotIn("language", dict_route["args"]["op"]["map"])
        self.assertNotIn("lithuanian", dict_route["description"].lower())

    def test_detect_activation_vs_dictation_keys_separated(self):
        fake_binds = [
            {"modmask": 8, "key": "Alt_R", "release": False, "arg": "/usr/bin/fogg down",
             "description": "Fogg: Right Alt talk key"},
            {"modmask": 8, "key": "Alt_L", "release": False, "arg": "/usr/bin/fogg dictate down",
             "description": "Fogg: Left Alt dictation"},
            {"modmask": 8, "key": "Alt_L", "release": True, "arg": "/usr/bin/fogg dictate up",
             "description": "Fogg: Left Alt released"},
        ]
        with mock.patch.object(fogg, "_hypr_json", return_value=fake_binds):
            self.assertEqual(fogg.detect_activation_keys(), ["Right Alt"])
            self.assertEqual(fogg.detect_dictation_keys(), ["Left Alt"])

    def test_dictate_hold_types_without_llm_and_logs_privately(self):
        cfg = {"dictation": {"enabled": True, "output": "type", "trailing": ""},
               "keys": {"tap_ms": 250, "double_ms": 400}}
        clock = [100_000]
        target_win = {"address": "0xabc", "class": "foot", "title": "term"}
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value=target_win), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
            sess = fogg.read("recording")
            self.assertTrue(sess)
            self.assertEqual(fogg.read("rec_kind"), "dictate")
            self.assertEqual(fogg.read("rec_backend"), "native")
            m_spawn.assert_called_once()
            self.assertIn("_dictate_worker", m_spawn.call_args[0][0])

        listening = [m for m in self.server.messages if m.get("state") == "listening"]
        self.assertTrue(listening)
        self.assertEqual(listening[-1].get("mode"), "dictate")
        self.assertNotIn("lang", listening[-1])

        # Finish with a spoken transcript -> types directly, never calls decide(), never logs raw text.
        typed = []
        with mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append((t, target))), \
             mock.patch.object(fogg, "decide", side_effect=AssertionError("LLM must not run for dictation")):
            fogg._finish_dictation(cfg, session=sess, text="secret password one two", started_ms=100_000)

        self.assertEqual(typed, [("secret password one two", target_win)])
        done = [m for m in self.server.messages if m.get("state") == "done"]
        self.assertTrue(done)
        self.assertEqual(done[-1].get("mode"), "dictate")
        self.assertEqual(done[-1].get("kind"), "heard")
        self.assertEqual(done[-1].get("full_text"), "secret password one two")
        self.assertNotIn("lang", done[-1])

        # Verify privacy: raw dictated words must not appear anywhere in log.jsonl.
        with open(self.log_path, encoding="utf-8") as fh:
            raw_log = fh.read()
        self.assertNotIn("secret", raw_log)
        entry = json.loads(raw_log.strip().splitlines()[-1])
        self.assertEqual(entry["mode"], "dictate")
        self.assertEqual(entry["words"], 4)
        self.assertNotIn("lang", entry)
        self.assertEqual(entry["output"], "type")

    def test_dictate_latch_alt_tab_guard_and_second_tap_finishes(self):
        cfg = fogg.load_config()
        cfg["keys"]["tap_ms"] = 250
        cfg["keys"]["double_ms"] = 400
        clock = [200_000]

        # 1. Quick tap where focus moved (Alt+Tab) -> silently cancels instead of latching.
        win_state = [{"address": "0x111"}]
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", side_effect=lambda: dict(win_state[0])), \
             mock.patch.object(fogg, "spawn"):
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
            clock[0] += 90
            win_state[0] = {"address": "0x222"}  # Alt+Tab switched window
            self.assertEqual(fogg.cmd_dictate_up(cfg), 0)
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("latched"), "")

        # 2. Normal short tap (same window) -> latches; second tap finishes latched dictation cleanly.
        clock[0] += 1000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x222"}), \
             mock.patch.object(fogg, "spawn"):
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
            sess = fogg.read("recording")
            clock[0] += 80
            self.assertEqual(fogg.cmd_dictate_up(cfg), 0)
            self.assertEqual(fogg.read("latched"), sess)

            clock[0] += 120  # second tap finishes latched session (cancels silently with empty speech)
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)

        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(self.server.messages[-1].get("state"), "idle")

    def test_cross_key_preemption_between_dictate_and_fogg(self):
        cfg = fogg.load_config()
        clock = [300_000]
        # Start dictation on Left Alt, then press Right Alt (Fogg) -> drops dictation and starts Fogg.
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x1"}), \
             mock.patch.object(fogg, "spawn"):
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
            self.assertEqual(fogg.read("rec_kind"), "dictate")

        started = []
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0] + 500), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: (started.append(s), fogg.write("recording", s))), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
        self.assertEqual(len(started), 1)
        self.assertEqual(fogg.read("rec_kind"), "")
        # Releasing Left Alt while Fogg owns recording must NOT touch Fogg's recording.
        self.assertEqual(fogg.cmd_dictate_up(cfg), 0)
        self.assertEqual(fogg.read("recording"), started[0])

    def test_dictation_live_subtitles_streams_levels_and_mode(self):
        import http.server

        class FakeWhisper(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "whisper.cpp"
            sys_version = ""
            def log_message(self, *a):
                pass
            def do_GET(self):
                out = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(out)
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                out = json.dumps({"text": "hello cursor"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(out)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeWhisper)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        r_fd, w_fd = os.pipe()
        tone = array.array("h", (int(8000 * math.sin(2 * math.pi * 880 * i / 16000)) for i in range(640))).tobytes()
        stop_feed = threading.Event()

        def feed():
            try:
                while not stop_feed.is_set():
                    os.write(w_fd, tone)
                    time.sleep(0.02)
            except OSError:
                pass
            finally:
                try:
                    os.close(w_fd)
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc.terminate.side_effect = stop_feed.set
        fake_proc.wait.return_value = 0

        try:
            fogg.write("recording", "999")
            cfg = {"subtitles": {"enabled": True, "url": f"http://127.0.0.1:{port}/inference",
                                 "interval_ms": 60, "min_audio_ms": 140, "device": "@DEFAULT_SOURCE@"}}
            with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc):
                live = fogg.LiveSubtitles(cfg, "999", emit_partials=True, emit_levels=True,
                                          mode="dictate", hint_override="")
                self.assertTrue(live.start())
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    partials = [m for m in self.server.messages if m.get("state") == "partial"]
                    levels = [m for m in self.server.messages if m.get("state") == "level"]
                    if partials and levels:
                        break
                    time.sleep(0.03)
                final = live.finalize()
            self.assertEqual(final, "hello cursor")
            partials = [m for m in self.server.messages if m.get("state") == "partial"]
            levels = [m for m in self.server.messages if m.get("state") == "level"]
            self.assertTrue(partials)
            self.assertEqual(partials[-1].get("mode"), "dictate")
            self.assertNotIn("lang", partials[-1])
            self.assertTrue(levels)
            self.assertGreater(levels[0].get("rms", 0), 0.05)
        finally:
            stop_feed.set()
            feeder.join(timeout=1)
            srv.shutdown()
            srv.server_close()

    def test_dictation_voice_route_and_log_formatting(self):
        cfg = fogg.load_config()
        res = fogg.dictation_run(cfg, op="output", value="clipboard", dry=False)
        self.assertIn("clipboard", res["label"].lower())
        self.assertEqual(cfg["dictation"]["output"], "clipboard")

        fogg.log_event(mode="dictate", words=7, chars=38, output="type", heard_ms=42)
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            self.assertEqual(fogg.cmd_log(["5"]), 0)
        self.assertIn("[dictate]", buf.getvalue())
        self.assertIn("7 words -> type", buf.getvalue())

    def test_dictation_overlay_and_widget_contracts(self):
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as fh:
            frag = fh.read()
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn("float dictate;", frag)
        # Dictation is fogg's own orb with the colour taken out, nothing drawn in its place.
        self.assertIn("rgb = mix(rgb, ICE * grey, dictate);", frag)
        self.assertEqual(frag.count("dictate"), 2)
        self.assertIn('property real dictate: root.isDictate ? 1 : 0', ov_qml)
        self.assertNotIn('id: dictatePill', ov_qml)
        self.assertNotIn('id: latchBar', ov_qml)
        self.assertIn('running: root.phase === "listening" && !root.isDictate', ov_qml)
        self.assertIn("data.dictation_keys", svc_qml)
        for text in (ov_qml, svc_qml, bar_qml):
            self.assertNotIn("Lietuvi", text)
            self.assertNotIn("dictationLanguage", text)
            self.assertNotIn("toggleDictationLanguage", text)

    def test_hardware_aware_stt_model_selection_and_pacing(self):
        with tempfile.TemporaryDirectory() as mdir:
            for name in ("ggml-tiny.en.bin", "ggml-base.en.bin", "ggml-small.en.bin",
                         "ggml-large-v3-turbo-q5_0.bin", "ggml-large-v3-turbo.bin", "ggml-silero-vad.bin"):
                open(os.path.join(mdir, name), "wb").close()

            # High-VRAM GPU (>= 6 GB) -> full large-v3-turbo + 180 ms live partial pacing.
            m_high = fogg.resolve_stt_model("auto", gpu=True, vram_mb=12288, dirs=(mdir,))
            self.assertEqual(os.path.basename(m_high), "ggml-large-v3-turbo.bin")
            self.assertEqual(fogg._effective_stt_interval_ms({"interval_ms": 75, "gpu": True, "model": m_high}, vram_mb=12288), 180)

            # Mid-VRAM GPU (2-6 GB) -> quantized turbo-q5_0 (~574 MB) instead of full 1.6 GB model.
            m_mid = fogg.resolve_stt_model("auto", gpu=True, vram_mb=4096, dirs=(mdir,))
            self.assertEqual(os.path.basename(m_mid), "ggml-large-v3-turbo-q5_0.bin")

            # CPU-only (0 MB VRAM) or gpu=False -> lightweight base.en + 350 ms pacing so laptops don't peg CPU.
            m_cpu = fogg.resolve_stt_model("auto", gpu=True, vram_mb=0, dirs=(mdir,))
            self.assertEqual(os.path.basename(m_cpu), "ggml-base.en.bin")
            self.assertEqual(fogg._effective_stt_interval_ms({"interval_ms": 75, "gpu": True, "model": m_cpu}, vram_mb=0), 350)
            m_nogpu = fogg.resolve_stt_model("auto", gpu=False, vram_mb=24564, dirs=(mdir,))
            self.assertEqual(os.path.basename(m_nogpu), "ggml-base.en.bin")

            # Explicit model path and explicit slow interval_ms (>100) are always honored verbatim.
            explicit = os.path.join(mdir, "ggml-small.en.bin")
            self.assertEqual(fogg.resolve_stt_model(explicit, gpu=True, vram_mb=24564, dirs=(mdir,)), explicit)
            self.assertEqual(fogg._effective_stt_interval_ms({"interval_ms": 250, "gpu": True, "model": m_high}, vram_mb=24564), 250)

            # _stt_server_argv on a CPU-only machine with model='auto' automatically adds --no-gpu and -t.
            with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(mdir,)):
                argv_cpu_auto, _ = fogg._stt_server_argv({"subtitles": {"model": "auto", "gpu": True}})
            self.assertIn("--no-gpu", argv_cpu_auto)
            self.assertIn("-t", argv_cpu_auto)
            self.assertTrue(argv_cpu_auto[argv_cpu_auto.index("-m") + 1].endswith("ggml-base.en.bin"))

            # On a high-VRAM GPU with model='auto', keeps GPU enabled and selects large-v3-turbo.
            with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=24564), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(mdir,)):
                argv_gpu_auto, _ = fogg._stt_server_argv({"subtitles": {"model": "auto", "gpu": True}})
            self.assertNotIn("--no-gpu", argv_gpu_auto)
            self.assertTrue(argv_gpu_auto[argv_gpu_auto.index("-m") + 1].endswith("ggml-large-v3-turbo.bin"))

    def test_onboarding_installers_claude_auth_and_fail_fast(self):
        from ui import onboarding as ui_onb

        # 1. Hardware-matched STT model recommendation
        self.assertEqual(fogg.recommended_stt_model(gpu=True, vram_mb=0)[0], "ggml-base.en.bin")
        self.assertEqual(fogg.recommended_stt_model(gpu=True, vram_mb=4096)[0], "ggml-large-v3-turbo-q5_0.bin")
        self.assertEqual(fogg.recommended_stt_model(gpu=True, vram_mb=12288)[0], "ggml-large-v3-turbo.bin")

        # 2. Claude auth detection distinguishes missing CLI, logged out, and logged in
        with mock.patch("shutil.which", return_value=None):
            st = fogg.claude_auth_status({})
        self.assertFalse(st["installed"])
        self.assertFalse(st["logged_in"])

        with mock.patch("shutil.which", return_value="/usr/bin/claude"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout='{"loggedIn": false}', stderr="")):
            st = fogg.claude_auth_status({})
        self.assertTrue(st["installed"])
        self.assertFalse(st["logged_in"])

        with mock.patch("shutil.which", return_value="/usr/bin/claude"), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout='{"loggedIn": true, "authMethod": "claude.ai"}', stderr="")):
            st = fogg.claude_auth_status({})
        self.assertTrue(st["installed"])
        self.assertTrue(st["logged_in"])
        self.assertEqual(st["auth_method"], "claude.ai")

        # 3. install_stt installs whisper-cpp, downloads model + VAD, and starts fogg-stt
        with tempfile.TemporaryDirectory() as home:
            which_state = {"installed": False}
            def fake_which(name):
                if name == "whisper-server":
                    return "/usr/bin/whisper-server" if which_state["installed"] else None
                return None
            def fake_pkg(pkg, title=""):
                self.assertEqual(pkg, "whisper-cpp")
                which_state["installed"] = True
            downloaded = []
            def fake_dl(url, dest, label=""):
                downloaded.append((url, dest))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(b"ggml")
            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch("shutil.which", side_effect=fake_which), \
                 mock.patch.object(fogg, "_install_arch_package", side_effect=fake_pkg), \
                 mock.patch.object(fogg, "_download_file", side_effect=fake_dl), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(os.path.join(home, ".local/share/fogg/models"),)), \
                 mock.patch.object(fogg, "cmd_subtitles", return_value=0) as m_start:
                rc = fogg.install_stt({"subtitles": {"model": "auto", "gpu": True}}, start=True)
            self.assertEqual(rc, 0)
            self.assertTrue(any(d.endswith("ggml-base.en.bin") for _, d in downloaded))
            self.assertTrue(any(d.endswith("ggml-silero-vad.bin") for _, d in downloaded))
            m_start.assert_called_once_with({"subtitles": {"model": "auto", "gpu": True}}, ["start"])

        # 4. cmd_subtitles start fails fast when systemd unit enters failed state
        with mock.patch.object(fogg, "_stt_server_argv", return_value=(["whisper-server"], "whisper-server")), \
             mock.patch.object(fogg, "_install_and_start_unit"), \
             mock.patch.object(fogg, "_tcp_open", return_value=False), \
             mock.patch.object(fogg, "_svc_state", return_value="failed"), \
             mock.patch.object(fogg, "_unit_last_error", return_value="missing shared lib"):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.cmd_subtitles({}, ["start"])
        self.assertIn("missing shared lib", str(ctx.exception))

        # 5. install_voice uses CPU torch index on VM/CPU, creates venv via uv, and unmutes voice
        with tempfile.TemporaryDirectory() as home:
            steps = []
            cfg_dir = os.path.join(home, ".config", "fogg")
            st_dir = os.path.join(home, ".local", "state", "fogg")
            os.makedirs(cfg_dir, exist_ok=True)
            os.makedirs(st_dir, exist_ok=True)
            py_target = os.path.join(home, ".local/share/fogg/voice-venv/bin/python")
            def fake_step(argv, err_prefix):
                steps.append(argv)
                if len(argv) >= 2 and argv[1] == "venv":
                    os.makedirs(os.path.dirname(py_target), exist_ok=True)
                    open(py_target, "w", encoding="utf-8").close()
            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch.object(fogg, "CONFIG_DIR", cfg_dir), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value="/usr/bin/uv"), \
                 mock.patch.object(fogg, "_has_nvidia_gpu", return_value=False), \
                 mock.patch.object(fogg, "_run_install_step", side_effect=fake_step), \
                 mock.patch.object(fogg, "cmd_voice", return_value=0) as m_vstart:
                fogg.set_voice_persisted(False)
                self.assertFalse(fogg.voice_enabled(fogg.load_config()))
                rc = fogg.install_voice({"voice": {"python": py_target}}, start=True)
                self.assertTrue(fogg.voice_enabled(fogg.load_config()))
            self.assertEqual(rc, 0)
            self.assertEqual(steps[0][:4], ["/usr/bin/uv", "venv", "--python", "3.12"])
            self.assertTrue(any("whl/cpu" in " ".join(s) for s in steps))
            self.assertTrue(any("kokoro>=0.9.4" in s for s in steps))
            m_vstart.assert_called_once()

        # 6. cmd_voice start fails fast when systemd unit enters failed state
        with mock.patch.object(fogg, "_voice_server_argv", return_value=(["python"], "python")), \
             mock.patch.object(fogg, "_install_and_start_unit"), \
             mock.patch.object(fogg, "voice_health", return_value=None), \
             mock.patch.object(fogg, "_svc_state", return_value="failed"), \
             mock.patch.object(fogg, "_unit_last_error", return_value="ModuleNotFoundError: kokoro"):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.cmd_voice({}, ["start"])
        self.assertIn("ModuleNotFoundError: kokoro", str(ctx.exception))

        # 7. install_hyprland_binding reports reload_error when hyprctl reload fails
        with tempfile.TemporaryDirectory() as td:
            lua_f = os.path.join(td, "bindings.lua")
            with mock.patch("shutil.which", return_value="/usr/bin/hyprctl"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=1, stdout="", stderr="invalid config")):
                res = ui_onb.install_hyprland_binding(lua_f, reload_hypr=True)
            self.assertFalse(res["reloaded"])
            self.assertIn("invalid config", res["reload_error"])


class VoxTypeSuppressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.vt_dir = os.path.join(self.tmp.name, "voxtype")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.vt_dir, exist_ok=True)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patches = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "SOCK", self.sock_path),
            mock.patch.object(fogg, "HEARD", os.path.join(self.run_dir, "heard.txt")),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "VOXTYPE_STATE", os.path.join(self.vt_dir, "state")),
            mock.patch.object(fogg, "_VOXTYPE_OSD_SETTLE_S", 0.0),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.server.close()
        self.tmp.cleanup()

    def _cfg(self, stream=True, active_press="deactivate"):
        return {
            "speech": {"stream": stream, "timeout_s": 30},
            "keys": {"tap_ms": 250, "double_ms": 400, "active_press": active_press, "double_tap_action": "mute_voice"},
            "audio": {"pause_other": False},
            "voice": {"enabled": False},
            "overlay": {"show_heard": True},
        }

    def test_native_stream_recording_prefers_native_even_when_voxtype_is_running(self):
        cfg = self._cfg(stream=True)
        clock = [700_000]

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            self.assertTrue(sess)
            self.assertEqual(fogg.read("rec_backend"), "native")
            self.assertFalse(fogg.recording_uses_voxtype())
            m_vox.assert_not_called()
            m_spawn.assert_called_once()
            listening = [m for m in self.server.messages if m.get("state") == "listening"]
            self.assertTrue(listening and listening[-1].get("native_levels") is True)

            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
            self.assertEqual(fogg.read("latched"), sess)

            clock[0] += 1000
            with mock.patch.object(fogg, "release") as m_rel:
                self.assertEqual(fogg.cmd_down(cfg), 0)
            m_rel.assert_called_once_with(cfg, latched=True)
            m_vox.assert_not_called()

            self.server.messages.clear()
            with mock.patch.object(fogg, "heard_text") as m_heard, \
                 mock.patch.object(fogg, "handle") as m_handle:
                fogg.finish(cfg, session=sess, preheard="", from_latch=True, stream_confirmed_empty=False)
            m_vox.assert_not_called()
            m_heard.assert_not_called()
            m_handle.assert_not_called()
            self.assertEqual(fogg.read("recording"), "")
            self.assertEqual(fogg.read("rec_backend"), "")
            self.assertEqual(self.server.messages[-1]["state"], "idle")
            self.assertEqual(self.server.messages[-1].get("reason"), "cancel")

    def test_barge_hold_quick_tap_dismiss_and_cancel_never_touch_voxtype(self):
        cfg = self._cfg(stream=True, active_press="deactivate")
        clock = [800_000]
        fogg.write("followup", "1")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "voxtype") as m_vox, \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "spawn"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(fogg.read("mode"), "barge_hold")
            self.assertEqual(fogg.read("rec_backend"), "native")
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)

        m_vox.assert_not_called()
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("rec_backend"), "")
        self.assertEqual(self.server.messages[-1]["state"], "idle")
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")

        fogg.write("recording", "800500")
        fogg.write("rec_backend", "native")
        with mock.patch.object(fogg, "voxtype") as m_vox:
            self.assertEqual(fogg.cmd_cancel(cfg), 0)
        m_vox.assert_not_called()
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("rec_backend"), "")

    def test_voxtype_fallback_pre_suppresses_osd_before_record_start_and_cleans_up_on_error(self):
        cfg = self._cfg(stream=False)
        marker = os.path.join(self.vt_dir, "osd_suppressed")
        saw_marker_before_start = []

        def fake_vox(*args, **kwargs):
            saw_marker_before_start.append(os.path.exists(marker))
            return mock.Mock(returncode=0, stderr="")

        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "voxtype", side_effect=fake_vox):
            fogg.start_recording("820001", cfg=cfg)

        self.assertEqual(saw_marker_before_start, [True])
        self.assertEqual(fogg.read("rec_backend"), "voxtype")
        self.assertTrue(os.path.exists(marker))

        os.unlink(marker)
        with mock.patch.object(fogg, "voxtype", return_value=mock.Mock(returncode=1, stderr="daemon busy")), \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"):
            with self.assertRaises(fogg.Problem):
                fogg.start_recording("820002", cfg=cfg)
        self.assertFalse(os.path.exists(marker))

    def test_audio_prune_keeps_native_key_hold_while_worker_alive(self):
        fogg.write("recording", "840001")
        fogg.write("rec_backend", "native")
        state = {"holders": {"fogg-key": {"pid": 0, "at": time.time() - 25.0}}}
        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "worker_alive", return_value=True):
            fogg._audio_prune(state)
        self.assertIn("fogg-key", state["holders"])

        with mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             mock.patch.object(fogg, "worker_alive", return_value=False):
            fogg._audio_prune(state)
        self.assertNotIn("fogg-key", state["holders"])

    def test_spark_overlay_skips_voxtype_audio_bridge_for_native_levels(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        self.assertIn("property bool nativeLevels: false", qml)
        self.assertIn("nativeLevels = Boolean(m.native_levels || m.followup);", qml)
        self.assertIn('running: root.phase === "listening" && !root.isDictate && !root.nativeLevels', qml)


class TestLiveWorkVisibility(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-live-work-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        for d in (self.run_dir, self.state_dir, self.cfg_dir):
            os.makedirs(d, exist_ok=True)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=os.path.join(self.run_dir, "overlay.sock"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_iter_stream_json_on_wait_fires_during_continuous_events(self):
        import subprocess
        import sys
        # Continuous stream events every 40ms must NOT starve on_wait heartbeats.
        script = (
            "import json, time\n"
            "for i in range(10):\n"
            "    print(json.dumps({'type': 'tick', 'i': i}), flush=True)\n"
            "    time.sleep(0.04)\n"
        )
        waits = []
        proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            events = list(fogg._iter_stream_json(
                proc, timeout=3.0, idle_timeout=1.0, poll_s=0.05,
                on_wait=lambda tot, idle: waits.append((tot, idle)),
                wait_interval_s=0.1,
            ))
            self.assertEqual(len(events), 10)
            self.assertGreaterEqual(len(waits), 2)
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()

    def test_harness_live_phases_bash_summary_and_active_timeouts(self):
        import sys
        self.assertEqual(
            fogg._format_tool_progress("Bash", {"command": 'cd /tmp; S="ssh -p 2222 a@127.0.0.1"; $S uname -a'}),
            "Running command over SSH…",
        )
        self.assertEqual(
            fogg._format_tool_progress("Bash", {"command": "sleep 20; echo done"}),
            "Waiting 20s…",
        )
        self.assertEqual(
            fogg._format_tool_progress("Bash", {"command": "cd ~/Work/fogg && timeout 10 git status --short"}),
            "Running: git status --short",
        )
        self.assertEqual(fogg._harness_claude_timeouts(120), (90.0, 600.0))
        self.assertEqual(fogg._harness_claude_timeouts(15), (15.0, 15.0))
        self.assertIn("description", fogg.HARNESS_BASE_PROMPT)

        # Multi-phase Claude stream emits thinking, tool_use, analyzing result, and next-step thinking.
        fake_claude = (
            "import json\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'sid-live'}), flush=True)\n"
            "print(json.dumps({'type':'stream_event','event':{'type':'content_block_start','content_block':{'type':'thinking'}}}), flush=True)\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash','input':{'command':'ls','description':'Inspecting VM'}}]}}), flush=True)\n"
            "print(json.dumps({'type':'user','message':{'role':'user','content':[{'type':'tool_result','content':'ok'}]}}), flush=True)\n"
            "print(json.dumps({'type':'stream_event','event':{'type':'content_block_start','content_block':{'type':'thinking'}}}), flush=True)\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'All set.','session_id':'sid-live','num_turns':2}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 15, "session_ttl_s": 600},
            "voice": {"enabled": False},
        }
        prog = []
        res = fogg.harness_run(cfg, "check vm", on_progress=prog.append)
        self.assertEqual(res["answer"], "All set.")
        self.assertEqual(prog, ["Thinking…", "Inspecting VM", "Analyzing result…", "Thinking next step…"])

    def test_harness_permission_mode_defaults_validation_and_bypass_opt_in(self):
        import io
        import sys
        import tomllib
        from contextlib import redirect_stdout

        # 1) Shipped config.toml defaults to approval-preserving mode without bypass opt-in.
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertEqual(shipped["harness"]["permission_mode"], "manual")
        self.assertIs(shipped["harness"]["allow_bypass_permissions"], False)
        hs_shipped = fogg.harness_settings(shipped)
        self.assertEqual(hs_shipped["permission_mode"], "manual")
        self.assertFalse(hs_shipped["allow_bypass_permissions"])
        self.assertFalse(hs_shipped["bypass_blocked"])

        # 2) Missing or invalid permission_mode falls back conservatively to "manual".
        self.assertEqual(fogg.harness_settings({})["permission_mode"], "manual")
        self.assertEqual(fogg.harness_settings({"harness": {"permission_mode": ""}})["permission_mode"], "manual")
        self.assertEqual(fogg.harness_settings({"harness": {"permission_mode": "notARealMode"}})["permission_mode"], "manual")

        # 3) Setting validation rejects invalid permission_mode and parses allow_bypass_permissions.
        for valid_mode in ("manual", "dontAsk", "plan", "acceptEdits", "auto", "bypassPermissions"):
            self.assertEqual(fogg.normalize_setting("harness", "permission_mode", valid_mode), valid_mode)
        with self.assertRaises(fogg.Problem):
            fogg.normalize_setting("harness", "permission_mode", "bogus")
        self.assertIs(fogg.normalize_setting("harness", "allow_bypass_permissions", "true"), True)
        self.assertIs(fogg.normalize_setting("harness", "allow_bypass_permissions", "false"), False)

        # 4) bypassPermissions requires separate explicit boolean opt-in (allow_bypass_permissions = True).
        for bad_opt_in in (None, False, "true", 1):
            h_cfg = {"permission_mode": "bypassPermissions"}
            if bad_opt_in is not None:
                h_cfg["allow_bypass_permissions"] = bad_opt_in
            hs = fogg.harness_settings({"harness": h_cfg})
            self.assertEqual(hs["permission_mode"], "manual", f"unexpected bypass for opt-in {bad_opt_in!r}")
            self.assertFalse(hs["allow_bypass_permissions"])
            self.assertTrue(hs["bypass_blocked"])

        # allow_bypass_permissions = True alone does not switch mode away from manual.
        hs_opt_only = fogg.harness_settings({"harness": {"allow_bypass_permissions": True}})
        self.assertEqual(hs_opt_only["permission_mode"], "manual")
        self.assertTrue(hs_opt_only["allow_bypass_permissions"])
        self.assertFalse(hs_opt_only["bypass_blocked"])

        # Both permission_mode = "bypassPermissions" AND allow_bypass_permissions = True enables bypass.
        hs_bypass = fogg.harness_settings({
            "harness": {"permission_mode": "bypassPermissions", "allow_bypass_permissions": True},
        })
        self.assertEqual(hs_bypass["permission_mode"], "bypassPermissions")
        self.assertTrue(hs_bypass["allow_bypass_permissions"])
        self.assertFalse(hs_bypass["bypass_blocked"])

        # 5) _harness_run_claude passes conservative argv by default and gates --allow-dangerously-skip-permissions.
        captured_argvs = []
        fake_claude = (
            "import json, sys\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,"
            "'result':json.dumps(sys.argv[1:]),'session_id':'sid-perm','num_turns':1}), flush=True)\n"
        )

        def run_with_harness(h_cfg):
            cfg_run = {
                "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
                "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 10, **h_cfg},
            }
            res_run = fogg._harness_run_claude(cfg_run, "say hi")
            argv = json.loads(res_run["answer"])
            captured_argvs.append(argv)
            return argv

        argv_default = run_with_harness({})
        self.assertEqual(argv_default[argv_default.index("--permission-mode") + 1], "manual")
        self.assertNotIn("--allow-dangerously-skip-permissions", argv_default)

        argv_invalid = run_with_harness({"permission_mode": "invalidMode"})
        self.assertEqual(argv_invalid[argv_invalid.index("--permission-mode") + 1], "manual")
        self.assertNotIn("--allow-dangerously-skip-permissions", argv_invalid)

        argv_blocked = run_with_harness({"permission_mode": "bypassPermissions"})
        self.assertEqual(argv_blocked[argv_blocked.index("--permission-mode") + 1], "manual")
        self.assertNotIn("--allow-dangerously-skip-permissions", argv_blocked)

        argv_allowed = run_with_harness({"permission_mode": "bypassPermissions", "allow_bypass_permissions": True})
        self.assertEqual(argv_allowed[argv_allowed.index("--permission-mode") + 1], "bypassPermissions")
        self.assertIn("--allow-dangerously-skip-permissions", argv_allowed)

        # 6) cmd_harness status reports when bypassPermissions is blocked pending opt-in.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = fogg.cmd_harness({"harness": {"permission_mode": "bypassPermissions"}}, ["status"])
        self.assertEqual(rc, 0)
        self.assertIn("mode=manual (bypassPermissions requires harness.allow_bypass_permissions = true)", buf.getvalue())

    def test_harness_stdio_approval_card_protocol_and_ui_helpers(self):
        import subprocess
        import sys
        import ui.approval as approval_ui

        # 1) ui.approval pure-Python helpers work headlessly, escape controls, and fail closed.
        norm = approval_ui.normalize_request({
            "tool_name": "Bash",
            "description": "Run check",
            "command": "echo hi\x1b[31m\x00",
            "heard": "run check",
            "timeout_s": 999,
        })
        self.assertEqual(norm["tool_name"], "Bash")
        self.assertIn("\u241b", norm["detail"])
        self.assertIn("\u2400", norm["detail"])
        self.assertEqual(norm["timeout_s"], 300.0)
        self.assertTrue(norm["allow_task_option"])

        norm_destr = approval_ui.normalize_request({
            "tool_name": "Bash",
            "detail": "rm -rf /tmp/foo",
            "destructive": True,
            "allow_task_option": True,
        })
        self.assertTrue(norm_destr["destructive"])
        self.assertFalse(norm_destr["allow_task_option"])

        self.assertEqual(json.loads(approval_ui.format_decision("allow", "ok"))["decision"], "allow")
        self.assertEqual(json.loads(approval_ui.format_decision("bogus", "nope"))["decision"], "deny")
        self.assertIn(".fogg-approval-warning", approval_ui.build_approval_css({}, destructive=True))
        self.assertIn(".fogg-approval-allow", approval_ui.build_approval_css({"mode": "light"}, destructive=False))

        # Running ui/approval.py with invalid JSON / bad args fails closed to deny.
        r_bad = subprocess.run(
            [sys.executable, os.path.join(HERE, "ui", "approval.py")],
            input="not json", text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(r_bad.returncode, 0)
        self.assertEqual(json.loads(r_bad.stdout.strip())["decision"], "deny")

        # 2) _harness_build_approval_payload flags deletion commands as destructive and disables task-wide allow.
        cfg_base = {"safety": {"confirm_destructive": True}, "harness": {"confirm_destructive": True}}
        p_safe = fogg._harness_build_approval_payload(
            cfg_base,
            {"tool_name": "Bash", "input": {"command": "playerctl pause", "description": "Pause music"}},
            cwd="/home/teo", heard="pause music",
        )
        self.assertFalse(p_safe["destructive"])
        self.assertTrue(p_safe["allow_task_option"])
        self.assertEqual(p_safe["detail"], "playerctl pause")
        self.assertEqual(p_safe["heard"], "pause music")

        p_del = fogg._harness_build_approval_payload(
            cfg_base,
            {"tool_name": "Bash", "input": {"command": "rm -rf ~/Downloads/old"}},
            cwd="/home/teo", heard="delete old downloads",
        )
        self.assertTrue(p_del["destructive"])
        self.assertFalse(p_del["allow_task_option"])

        # 3) _harness_handle_control_request: allow_task caches non-destructive calls, still prompts destructive.
        sent = []
        prompts = []
        state = {"task_approved": False}

        def fake_prompt(payload, **_kw):
            prompts.append(payload)
            return {"decision": "allow_task" if not payload["destructive"] else "deny", "reason": "test"}

        ev1 = {
            "type": "control_request", "request_id": "req-1",
            "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "playerctl pause"}},
        }
        res1 = fogg._harness_handle_control_request(cfg_base, ev1, sent.append, state=state, prompt_fn=fake_prompt)
        self.assertEqual(res1, "allow_task")
        self.assertTrue(state["task_approved"])
        self.assertEqual(sent[-1]["response"]["response"]["behavior"], "allow")
        self.assertEqual(len(prompts), 1)

        # Second non-destructive call in same task reuses task approval without re-prompting.
        ev2 = {
            "type": "control_request", "request_id": "req-2",
            "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "playerctl status"}},
        }
        res2 = fogg._harness_handle_control_request(cfg_base, ev2, sent.append, state=state, prompt_fn=fake_prompt)
        self.assertEqual(res2, "allow_task_cached")
        self.assertEqual(len(prompts), 1)
        self.assertEqual(sent[-1]["response"]["response"]["behavior"], "allow")

        # Destructive call STILL prompts even after allow_task!
        ev3 = {
            "type": "control_request", "request_id": "req-3",
            "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "rm -rf /tmp/x"}},
        }
        res3 = fogg._harness_handle_control_request(cfg_base, ev3, sent.append, state=state, prompt_fn=fake_prompt)
        self.assertEqual(res3, "deny")
        self.assertEqual(len(prompts), 2)
        self.assertEqual(sent[-1]["response"]["response"]["behavior"], "deny")

        # Unknown control_request subtype fails closed to deny without prompting.
        ev_unk = {"type": "control_request", "request_id": "req-4", "request": {"subtype": "unknown_op"}}
        res_unk = fogg._harness_handle_control_request(cfg_base, ev_unk, sent.append, state=state, prompt_fn=fake_prompt)
        self.assertEqual(res_unk, "deny")
        self.assertEqual(sent[-1]["response"]["response"]["behavior"], "deny")

        # 4) End-to-end bidirectional stdio control_request / control_response in _harness_run_claude.
        fake_stdio_claude = (
            "import json, sys\n"
            "assert '--permission-prompt-tool' in sys.argv and 'stdio' in sys.argv\n"
            "assert '--input-format' in sys.argv and 'stream-json' in sys.argv\n"
            "first = json.loads(sys.stdin.readline())\n"
            "assert first['type'] == 'user'\n"
            "print(json.dumps({'type':'control_request','request_id':'r-99','request':{'subtype':'can_use_tool',"
            "'tool_name':'Bash','input':{'command':'echo approved_ok','description':'Echo test'}}}), flush=True)\n"
            "reply = json.loads(sys.stdin.readline())\n"
            "beh = reply['response']['response']['behavior']\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,"
            "'result':f'beh={beh}','session_id':'sid-stdio','num_turns':1}), flush=True)\n"
        )
        cfg_stdio = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_stdio_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 10},
        }
        with mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=True), \
             mock.patch.object(fogg, "_harness_prompt_approval", return_value={"decision": "allow", "reason": "ok"}):
            out_allow = fogg._harness_run_claude(cfg_stdio, "echo test", heard="echo test")
        self.assertEqual(out_allow["answer"], "beh=allow")

        with mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=True), \
             mock.patch.object(fogg, "_harness_prompt_approval", return_value={"decision": "deny", "reason": "nope"}):
            out_deny = fogg._harness_run_claude(cfg_stdio, "echo test", heard="echo test")
        self.assertEqual(out_deny["answer"], "beh=deny")

        # 5) Headless (no GUI) and dontAsk mode fall back to --permission-prompts none.
        fake_argv_claude = (
            "import json, sys\n"
            "print(json.dumps({'type':'result','subtype':'success','is_error':False,"
            "'result':json.dumps(sys.argv[1:]),'session_id':'sid-hl','num_turns':1}), flush=True)\n"
        )
        cfg_hl = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_argv_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 10},
        }
        with mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=False):
            argv_hl = json.loads(fogg._harness_run_claude(cfg_hl, "hi")["answer"])
        self.assertIn("--permission-prompts", argv_hl)
        self.assertNotIn("--permission-prompt-tool", argv_hl)

        cfg_dontask = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_argv_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 10, "permission_mode": "dontAsk"},
        }
        with mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=True):
            argv_da = json.loads(fogg._harness_run_claude(cfg_dontask, "hi")["answer"])
        self.assertIn("--permission-prompts", argv_da)
        self.assertNotIn("--permission-prompt-tool", argv_da)

    def test_task_notify_ui_includes_live_progress_and_qml_wires_live_status(self):
        sent = []
        active = {
            "id": "t1234567",
            "label": "Reinstall Fogg on VM",
            "progress": "Inspecting VM SSH access",
            "started_at": time.time() - 15,
            "mode": "background",
        }
        with mock.patch.object(fogg, "overlay_send", side_effect=lambda m: sent.append(m) or True):
            fogg._task_notify_ui(1, active=active)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["state"], "tasks_changed")
        self.assertEqual(sent[0]["count"], 1)
        self.assertEqual(sent[0]["label"], "Reinstall Fogg on VM")
        self.assertEqual(sent[0]["progress"], "Inspecting VM SSH access")
        self.assertGreaterEqual(sent[0]["elapsed_s"], 14)

        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            overlay_qml = fh.read()
        self.assertIn("id: thinkingTimer", overlay_qml)
        self.assertNotIn("id: thinkingStatusRow", overlay_qml)
        self.assertNotIn("showThinkingStatus", overlay_qml)
        self.assertNotIn("Transcribing", overlay_qml)
        self.assertNotIn("Understanding", overlay_qml)
        self.assertIn("id: commandElapsedLbl", overlay_qml)
        self.assertIn("signal taskProgressChanged", overlay_qml)

        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            service_qml = fh.read()
        self.assertIn("onTaskProgressChanged:", service_qml)
        self.assertIn("property string activeTaskProgress:", service_qml)
        self.assertNotIn("sparkOverlay.status", service_qml)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn("readonly property bool isWorking:", bar_qml)
        self.assertIn("readonly property string liveWorkStep:", bar_qml)
        self.assertNotIn("thinkingStatus", bar_qml)

        with open(os.path.join(HERE, "fogg_core", "core.py"), encoding="utf-8") as fh:
            core_py = fh.read()
        self.assertNotIn('status="Transcribing', core_py)
        self.assertNotIn('status="Understanding', core_py)

        with open(os.path.join(HERE, "bin", "install"), encoding="utf-8") as fh:
            install_sh = fh.read()
        self.assertIn("OMARCHY_SHELL_HOSTING", install_sh)
        self.assertIn("omarchy-shell hosts the overlay", install_sh)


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


class TestAnswerReplyWindow(unittest.TestCase):
    @staticmethod
    def _tone_frames(count, amp, freq_hz=440.0):
        import math
        import struct
        out = bytearray()
        total = count * fogg.FRAME
        for i in range(total):
            s = int(max(-32767, min(32767, amp * math.sin(2.0 * math.pi * freq_hz * i / fogg.RATE))))
            out += struct.pack("<h", s)
        return bytes(out)

    @staticmethod
    def _cfg(talkback=True, reply_window_s=6, converse_s=10, ask_s=10):
        return {
            "speech": {
                "timeout_s": 60,
                "stream": True,
                "stream_replies": False,
                "stream_clauses": False,
                "talkback": talkback,
                "reply_window_s": reply_window_s,
            },
            "wake": {
                "words": ["fogg", "fog"],
                "device": "@DEFAULT_SOURCE@",
                "loudness": 2.0,
                "min_level": 0.001,
                "pause_s": 0.24,
                "unfinished_s": 0.0,
                "converse_s": converse_s,
                "ask_s": ask_s,
                "stay_s": 60,
            },
            "subtitles": {
                "enabled": False,
                "url": "http://127.0.0.1:8179/inference",
                "hint": "Fogg.",
                "interval_ms": 75,
                "min_audio_ms": 160,
                "max_chars": 280,
                "timeout_s": 4.0,
            },
            "safety": {"confirm_destructive": True, "confirm_timeout_s": 30},
            "audio": {"pause_other": True, "resume": True, "followup_pause": True},
            "overlay": {"show_heard": True, "keep_caption": True, "done_ms": 1300},
            "route": [
                {"name": "answer", "action": "answer", "args": {"text": "text"}},
                {"name": "harness", "action": "harness", "args": {"task": "task"}},
                {"name": "talkback", "action": "talkback", "args": {"state": {"optional": True}, "seconds": {"optional": True}}},
                {"name": "stay", "action": "stay", "args": {"state": {"map": {"on": "on", "off": "off"}}}},
                {"name": "ignore", "action": "none", "args": {}},
            ],
        }

    def test_reply_listen_defaults_settings_and_ui_wiring(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertIs(shipped["speech"]["talkback"], False)
        self.assertNotIn("reply_listen", shipped["speech"])
        self.assertEqual(shipped["speech"]["reply_window_s"], 6)

        sp_default = fogg.speech_settings({})
        self.assertIs(sp_default["talkback"], False)
        self.assertIs(sp_default["reply_listen"], False)
        self.assertEqual(sp_default["reply_window_s"], 6)

        sp_on = fogg.speech_settings({"speech": {"talkback": True, "reply_window_s": 12}})
        self.assertIs(sp_on["talkback"], True)
        self.assertEqual(sp_on["reply_window_s"], 12)

        self.assertIs(fogg.normalize_setting("speech", "talkback", "off"), False)
        self.assertIs(fogg.normalize_setting("speech", "talkback", "on"), True)
        self.assertEqual(fogg.normalize_setting("speech", "reply_window_s", 6), 6)
        self.assertEqual(fogg.normalize_setting("speech", "reply_window_s", 0), 1)
        self.assertEqual(fogg.normalize_setting("speech", "reply_window_s", 999), 60)

        # Settings UI, Service.qml, and BarWidget.qml wire Talkback disabled by default.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_py = fh.read()
        self.assertIn('"Talkback"', settings_py)
        self.assertIn('"speech", "talkback", False', settings_py)
        self.assertIn("Talkback Window (s)", settings_py)
        self.assertIn('"speech", "reply_window_s"', settings_py)

        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        self.assertIn("property bool talkbackEnabled: false", svc_qml)
        self.assertIn("property int talkbackWindowSec: 6", svc_qml)
        self.assertIn("function toggleTalkback()", svc_qml)
        self.assertIn("function setTalkbackWindow(", svc_qml)
        self.assertIn("data.talkback_enabled", svc_qml)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn('title: "Talkback"', bar_qml)
        self.assertIn("talkbackEnabled", bar_qml)
        self.assertIn("triggerToggleTalkback", bar_qml)
        self.assertIn("stepTalkbackWindow", bar_qml)
        self.assertIn("showStepper: true", bar_qml)
        self.assertIn("id: talkBindLabel", bar_qml)
        self.assertIn("id: dictateBindLabel", bar_qml)

        # Config sync adds speech.talkback = false + route.talkback and strips legacy speech.reply_listen.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dst_cfg = os.path.join(tmp.name, "config.toml")
        with open(dst_cfg, "w", encoding="utf-8") as fh:
            fh.write('[speech]\nreply_listen = true\nreply_window_s = 6\n\n[[route]]\nname = "ignore"\naction = "none"\n')
        changes = fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), dst_cfg)
        self.assertIn("speech.talkback", changes)
        self.assertIn("-speech.reply_listen", changes)
        self.assertIn("route.talkback", changes)
        with open(dst_cfg, "rb") as fh:
            synced = tomllib.load(fh)
        self.assertIs(synced["speech"]["talkback"], False)
        self.assertNotIn("reply_listen", synced["speech"])

        # Voice route (`talkback_run`) and CLI (`cmd_talkback`) toggle & persist speech.talkback.
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": dst_cfg}):
            live_cfg = fogg.load_config()
            r_st = fogg.talkback_run(live_cfg, state="status")
            self.assertIn("off", r_st["answer"].lower())
            r_on = fogg.talkback_run(live_cfg, state="on")
            self.assertIn("on", r_on["answer"].lower())
            self.assertIn("6 seconds", r_on["answer"])
            self.assertIs(live_cfg["speech"]["talkback"], True)
            with open(dst_cfg, "rb") as fh:
                self.assertIs(tomllib.load(fh)["speech"]["talkback"], True)
            snap = fogg.status_snapshot(live_cfg)
            self.assertIs(snap["talkback_enabled"], True)
            self.assertEqual(snap["talkback_window_s"], 6)

            r_off = fogg.talkback_run(live_cfg, state="off")
            self.assertIn("off", r_off["answer"].lower())
            self.assertIs(live_cfg["speech"]["talkback"], False)

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(fogg.cmd_talkback(live_cfg, ["on"]), 0)
            self.assertIs(live_cfg["speech"]["talkback"], True)
            self.assertIn("Talkback on", buf.getvalue())

    def test_answer_reply_window_classification_and_settings_toggle(self):
        self.assertTrue(fogg._reply_asks_question("Which browser did you want?"))
        self.assertTrue(fogg._reply_asks_question('Did you mean "Firefox"?'))
        self.assertTrue(fogg._reply_asks_question('Did you say "yes?"'))
        self.assertFalse(fogg._reply_asks_question("It's 5:30 PM."))
        self.assertFalse(fogg._reply_asks_question("https://example.com?a=1"))
        self.assertFalse(fogg._reply_asks_question("?"))

        cfg = self._cfg(talkback=True, reply_window_s=6, converse_s=0, ask_s=0)
        ev_stmt = {"heard": "time", "spoken": True, "did": [{"route": "answer", "args": {"text": "It is 5 PM."}}]}
        ev_q = {"heard": "open it", "spoken": True, "did": [{"route": "answer", "args": {"text": "Which browser?"}}]}
        ev_q_muted = {"heard": "open it", "spoken": False, "did": [{"route": "answer", "args": {"text": "Which browser?"}}]}
        ev_conf = {
            "heard": "close window", "spoken": True, "confirmation_pending": True, "confirm_timeout_s": 30,
            "did": [{"route": "harness", "args": {"task": "close"}, "confirm_prompt": "Close Chromium? Say yes to confirm."}],
        }

        # With Talkback enabled, ANY spoken/displayed reply (statement, question, or confirmation) opens the 6s window.
        fo_stmt = fogg.followup_outcome(cfg, ev_stmt)
        self.assertFalse(fo_stmt["awaiting_answer"])
        win_s, clear_s, lbl_s = fogg.answer_reply_window_s(cfg, fo_stmt)
        self.assertEqual(win_s, 6.0)
        self.assertEqual(clear_s, 0)
        self.assertEqual(lbl_s, "Listening")

        fo_q = fogg.followup_outcome(cfg, ev_q)
        self.assertTrue(fo_q["awaiting_answer"])
        win_q, clear_q, lbl_q = fogg.answer_reply_window_s(cfg, fo_q)
        self.assertEqual(win_q, 6.0)
        self.assertEqual(clear_q, 0)
        self.assertEqual(lbl_q, "Listening")

        # Unspoken/muted reply adds reading time before the 6s talkback window runs out.
        fo_qm = fogg.followup_outcome(cfg, ev_q_muted)
        win_qm, _, _ = fogg.answer_reply_window_s(cfg, fo_qm)
        self.assertGreater(win_qm, 6.0)

        # Confirmation prompt gets the 6s active voice window.
        fo_conf = fogg.followup_outcome(cfg, ev_conf)
        self.assertTrue(fo_conf["awaiting_answer"])
        self.assertTrue(fo_conf["confirm"])
        win_c, clear_c, lbl_c = fogg.answer_reply_window_s(cfg, fo_conf)
        self.assertEqual(win_c, 6.0)
        self.assertEqual(clear_c, 0)
        self.assertEqual(lbl_c, "Say yes to confirm")

        # Even with wake converse_s=0 & ask_s=0, answers still get 6s while Talkback is enabled.
        self.assertEqual(fogg.followup_window_s(cfg, fo_stmt)[0], 6.0)
        self.assertEqual(fogg.followup_window_s(cfg, fo_q)[0], 6.0)

        # With Talkback disabled (default), standalone talkback window is off for statements, questions, and confirmations.
        cfg_off = self._cfg(talkback=False, reply_window_s=6, converse_s=0, ask_s=0)
        self.assertEqual(fogg.answer_reply_window_s(cfg_off, fo_stmt)[0], 0.0)
        self.assertEqual(fogg.answer_reply_window_s(cfg_off, fo_q)[0], 0.0)
        self.assertEqual(fogg.answer_reply_window_s(cfg_off, fo_conf)[0], 0.0)
        self.assertEqual(fogg.followup_window_s(cfg_off, fo_stmt)[0], 0.0)
        self.assertEqual(fogg.followup_window_s(cfg_off, fo_q)[0], 0.0)

    def test_handoff_spawns_6s_reply_window_when_wake_off_and_skips_when_disabled(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._cfg(talkback=True, reply_window_s=6)
        ev_stmt = {"heard": "hi", "spoken": True, "did": [{"route": "answer", "args": {"text": "Hello."}}]}
        ev_q = {"heard": "open it", "spoken": True, "did": [{"route": "answer", "args": {"text": "Which browser?"}}]}
        ev_conf = {
            "heard": "close window", "spoken": True, "confirmation_pending": True, "confirm_timeout_s": 30,
            "did": [{"route": "harness", "args": {"task": "close"}, "confirm_prompt": "Close Chromium? Say yes to confirm."}],
        }

        spawned = []
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "can_reply_listen", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, log=None: spawned.append((argv, log))):
            # With Talkback enabled, spoken statement spawns `fogg _reply` and arms the 6s window.
            self.assertTrue(fogg._handoff_followup_from_key(cfg, ev_stmt))
            self.assertEqual(len(spawned), 1)
            self.assertEqual(spawned[0][0][1], "_reply")
            self.assertTrue(os.path.exists(os.path.join(run_dir, "reply_handoff.json")))
            self.assertTrue(os.path.exists(os.path.join(run_dir, "followup")))
            deadline = time.monotonic() + 2.0
            while len(overlay_srv.messages) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(overlay_srv.messages[-1]["state"], "listening")
            self.assertTrue(overlay_srv.messages[-1]["followup"])
            self.assertEqual(overlay_srv.messages[-1]["followup_ms"], 6000)
            self.assertEqual(overlay_srv.messages[-1]["followup_total_ms"], 6000)
            self.assertEqual(overlay_srv.messages[-1]["text"], "Hello.")

            # Question reply also spawns `fogg _reply` with 6s window.
            self.assertTrue(fogg._handoff_followup_from_key(cfg, ev_q))
            self.assertEqual(len(spawned), 2)

            # Confirmation prompt spawns `fogg _reply` with confirm=True and 6s window.
            self.assertTrue(fogg._handoff_followup_from_key(cfg, ev_conf))
            self.assertEqual(len(spawned), 3)
            deadline = time.monotonic() + 2.0
            while len(overlay_srv.messages) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(overlay_srv.messages[-1]["confirm"])
            self.assertEqual(overlay_srv.messages[-1]["followup_ms"], 6000)

            # Disabling speech.talkback prevents spawning for statements, questions, and confirmations.
            cfg_off = self._cfg(talkback=False, reply_window_s=6)
            self.assertFalse(fogg._handoff_followup_from_key(cfg_off, ev_stmt))
            self.assertFalse(fogg._handoff_followup_from_key(cfg_off, ev_q))
            self.assertFalse(fogg._handoff_followup_from_key(cfg_off, ev_conf))
            self.assertEqual(len(spawned), 3)

    def test_cmd_reply_accepts_spoken_answer_and_chains_second_question(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._cfg(talkback=True, reply_window_s=6)
        sid = "reply-1001"
        audio_turn1 = self._tone_frames(10, 5) + self._tone_frames(12, 4500) + self._tone_frames(12, 5)
        audio_turn2 = self._tone_frames(10, 5) + self._tone_frames(10, 4500) + self._tone_frames(12, 5)
        audio_turn3 = self._tone_frames(10, 5) + self._tone_frames(10, 4500) + self._tone_frames(12, 5)
        streams = [io.BytesIO(audio_turn1), io.BytesIO(audio_turn2), io.BytesIO(audio_turn3)]

        class FakeProc:
            def __init__(self, bio):
                self.stdout = bio
                self._rc = None

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def kill(self):
                self._rc = -9

            def wait(self, timeout=None):
                self._rc = 0
                return 0

        handled = []
        heard_seq = ["Chromium", "Yes", "That's all"]

        def fake_whisper(*_a, **_kw):
            return heard_seq[min(len(handled), len(heard_seq) - 1)]

        def fake_handle(_cfg, heard, **kwargs):
            handled.append((heard, kwargs.get("facts")))
            if heard == "Chromium":
                return {
                    "heard": heard, "spoken": True, "confirmation_pending": True, "confirm_timeout_s": 30,
                    "did": [{"route": "harness", "args": {"task": "close Chromium"},
                             "confirm_prompt": "Close Chromium? Say yes to confirm."}],
                }
            if heard == "Yes":
                return {
                    "heard": heard, "spoken": True,
                    "did": [{"route": "answer", "args": {"text": "Closed Chromium."}}],
                }
            return {
                "heard": heard, "spoken": False,
                "did": [{"route": "stay", "args": {"state": "off"}}],
            }

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "whisper_infer_url", side_effect=fake_whisper), \
             mock.patch.object(fogg, "handle", side_effect=fake_handle), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_hold", return_value=True), \
             mock.patch.object(fogg, "audio_release", return_value=True), \
             mock.patch("subprocess.Popen", side_effect=lambda *a, **kw: FakeProc(streams.pop(0))):
            fogg.write("reply_listen", sid)
            fogg.write("followup", "6.00")
            fogg.write("reply_handoff.json", json.dumps({
                "session": sid, "window_s": 6.0, "total_s": 6.0, "clear_ms": 0,
                "label": "Listening", "text": "Which browser?", "kind": "answer",
                "heard": "close browser", "confirm": False, "spoken": True,
                "keep_audio": False, "bug_id": "", "at": time.time(),
            }))
            rc = fogg.cmd_reply(cfg, sid)

        self.assertEqual(rc, 0)
        self.assertEqual([h[0] for h in handled], ["Chromium", "Yes", "That's all"])
        self.assertEqual(handled[0][1], {"via": "reply"})
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup")))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "reply_listen")))
        # Chained second window sent a confirmation follow-up message, and third chained after the statement reply.
        conf_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("confirm")]
        self.assertEqual(len(conf_msgs), 1)
        self.assertEqual(conf_msgs[0]["followup_ms"], 6000)
        stmt_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("text") == "Closed Chromium."]
        self.assertEqual(len(stmt_msgs), 1)
        self.assertEqual(stmt_msgs[0]["followup_ms"], 6000)

    def test_cmd_reply_timeout_fades_out_clears_confirm_and_releases_audio(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._cfg(talkback=True, reply_window_s=6)
        sid = "reply-2002"
        # Steady quiet room frames exceeding a 0.45s window -> clean timeout.
        quiet_audio = self._tone_frames(25, 4)

        class FakeProc:
            def __init__(self, bio):
                self.stdout = bio
                self._rc = None

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def kill(self):
                self._rc = -9

            def wait(self, timeout=None):
                self._rc = 0
                return 0

        releases = []
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "audio_hold", return_value=True), \
             mock.patch.object(fogg, "audio_release", side_effect=lambda _c, h: releases.append(h)), \
             mock.patch("subprocess.Popen", return_value=FakeProc(io.BytesIO(quiet_audio))):
            fogg.save_pending_confirmation(
                cfg, [("lock", {})], "lock screen", {},
                {"prompt": "Lock computer? Say yes to confirm.", "summary": "lock", "reason": "lock"},
            )
            fogg.write("reply_listen", sid)
            fogg.write("followup", "0.45")
            fogg.write("reply_handoff.json", json.dumps({
                "session": sid, "window_s": 0.45, "total_s": 0.45, "clear_ms": 0,
                "label": "Say yes to confirm", "text": "Lock computer? Say yes to confirm.",
                "kind": "answer", "heard": "lock screen", "confirm": True, "spoken": True,
                "keep_audio": True, "bug_id": "", "at": time.time(),
            }))
            rc = fogg.cmd_reply(cfg, sid)
            self.assertIsNone(fogg.load_pending_confirmation(cfg))

        self.assertEqual(rc, 0)
        self.assertIn("fogg-reply", releases)
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup")))
        idle_msgs = [m for m in overlay_srv.messages if m.get("state") == "idle" and m.get("reason") == "timeout"]
        self.assertEqual(len(idle_msgs), 1)

    def test_cmd_reply_preempted_by_cancel_exits_without_sending_idle(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._cfg(talkback=True, reply_window_s=6)
        sid = "reply-3003"
        quiet_audio = self._tone_frames(120, 4)

        class CancellingStream:
            def __init__(self, data):
                self._bio = io.BytesIO(data)
                self._reads = 0

            def read(self, n):
                self._reads += 1
                if self._reads == 6:
                    fogg.write("cancel_at", fogg.now_ms() + 10)
                return self._bio.read(n)

            def close(self):
                self._bio.close()

        class FakeProc:
            def __init__(self, stream):
                self.stdout = stream
                self._rc = None

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def kill(self):
                self._rc = -9

            def wait(self, timeout=None):
                self._rc = 0
                return 0

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "audio_release", return_value=True), \
             mock.patch("subprocess.Popen", return_value=FakeProc(CancellingStream(quiet_audio))):
            fogg.write("reply_listen", sid)
            fogg.write("followup", "6.00")
            fogg.write("reply_handoff.json", json.dumps({
                "session": sid, "window_s": 6.0, "total_s": 6.0, "clear_ms": 0,
                "label": "Listening", "text": "Which file?", "kind": "answer",
                "heard": "open file", "confirm": False, "spoken": True,
                "keep_audio": False, "bug_id": "", "at": time.time(),
            }))
            rc = fogg.cmd_reply(cfg, sid)

        self.assertEqual(rc, 0)
        idle_msgs = [m for m in overlay_srv.messages if m.get("state") == "idle"]
        self.assertEqual(idle_msgs, [])

    def test_cmd_reply_calibrates_steady_ambient_noise_without_false_trigger(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._cfg(talkback=True, reply_window_s=6)
        sid = "reply-4004"
        # Steady PC fan noise well above default min_level (0.001) -> should calibrate floor and time out cleanly.
        fan_audio = self._tone_frames(25, 220, freq_hz=180.0)

        class FakeProc:
            def __init__(self, bio):
                self.stdout = bio
                self._rc = None

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def kill(self):
                self._rc = -9

            def wait(self, timeout=None):
                self._rc = 0
                return 0

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "handle", side_effect=AssertionError("steady fan noise must not trigger handle()")), \
             mock.patch.object(fogg, "audio_release", return_value=True), \
             mock.patch("subprocess.Popen", return_value=FakeProc(io.BytesIO(fan_audio))):
            fogg.write("reply_listen", sid)
            fogg.write("followup", "0.45")
            fogg.write("reply_handoff.json", json.dumps({
                "session": sid, "window_s": 0.45, "total_s": 0.45, "clear_ms": 0,
                "label": "Listening", "text": "Which browser?", "kind": "answer",
                "heard": "open it", "confirm": False, "spoken": True,
                "keep_audio": False, "bug_id": "", "at": time.time(),
            }))
            rc = fogg.cmd_reply(cfg, sid)

        self.assertEqual(rc, 0)
        idle_msgs = [m for m in overlay_srv.messages if m.get("state") == "idle" and m.get("reason") == "timeout"]
        self.assertEqual(len(idle_msgs), 1)

    def test_finish_and_announce_arm_6s_reply_window_and_hold_paused_media(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir, state_dir = os.path.join(tmp.name, "run"), os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        cfg = self._cfg(talkback=True, reply_window_s=6)
        cfg["voice"] = {"enabled": False}
        ev_q = {"heard": "open browser", "spoken": True,
                "did": [{"route": "answer", "args": {"text": "Firefox or Chromium?"}}]}
        order = []
        spawned = []

        def rec_hold(_cfg, holder, pid=0):
            order.append(("hold", holder))
            return True

        def rec_release(_cfg, holder):
            order.append(("release", holder))
            return True

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "can_reply_listen", return_value=True), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle", return_value=ev_q), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_hold", side_effect=rec_hold), \
             mock.patch.object(fogg, "audio_release", side_effect=rec_release), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, log=None: spawned.append(argv)):
            fogg.finish(cfg, preheard="open browser")

        # `fogg-reply` hold MUST be acquired before `fogg-turn` is released so media stays smoothly paused.
        self.assertIn(("hold", "fogg-reply"), order)
        self.assertLess(order.index(("hold", "fogg-reply")), order.index(("release", "fogg-turn")))
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0][1], "_reply")
        with open(os.path.join(run_dir, "reply_handoff.json"), encoding="utf-8") as fh:
            ho = json.load(fh)
        self.assertEqual(ho["window_s"], 6.0)
        self.assertTrue(ho["keep_audio"])

        # Async background announcements also open the 6s talkback window when enabled, and skip when disabled.
        spawned.clear()
        os.unlink(os.path.join(run_dir, "reply_handoff.json"))
        cfg_off = self._cfg(talkback=False, reply_window_s=6)
        cfg_off["voice"] = {"enabled": False}
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "can_reply_listen", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
             mock.patch.object(fogg, "audio_hold", return_value=True), \
             mock.patch.object(fogg, "audio_release", return_value=True), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, log=None: spawned.append(argv)):
            fogg._announce_message(cfg_off, "Build finished.", quiet=True, allow_followup=True)
            self.assertEqual(spawned, [])
            fogg._announce_message(cfg, "Build finished.", quiet=True, allow_followup=True)
            self.assertEqual(len(spawned), 1)
            self.assertEqual(spawned[0][1], "_reply")
            fogg._announce_message(cfg, "Build failed — should I retry?", quiet=True, allow_followup=True)
            self.assertEqual(len(spawned), 2)
            self.assertEqual(spawned[1][1], "_reply")

    def test_reinstall_init_and_tour_do_not_leave_voice_muted(self):
        from ui import onboarding as ui_onb
        from ui import onboarding_wizard as ow

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_dir = os.path.join(tmp.name, "cfg")
        st_dir = os.path.join(tmp.name, "state")
        run_dir = os.path.join(tmp.name, "run")
        os.makedirs(cfg_dir)
        os.makedirs(st_dir)
        os.makedirs(run_dir)

        # 1. Fresh config creation via user_config_path clears any stale STATE_DIR/voice toggle.
        with mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(fogg, "CONFIG_DIR", cfg_dir), \
             mock.patch.object(fogg, "STATE_DIR", st_dir):
            os.environ.pop("FOGG_CONFIG", None)
            fogg.set_voice(False)
            self.assertTrue(os.path.exists(fogg.voice_state_path()))
            created = fogg.user_config_path(create=True)
            self.assertTrue(os.path.isfile(created))
            self.assertFalse(os.path.exists(fogg.voice_state_path()))
            self.assertTrue(fogg.voice_enabled(fogg.load_config()))

            # 2. Direct manual edit of config.toml newer than STATE_DIR/voice takes effect immediately.
            fogg.set_voice_persisted(False)
            self.assertFalse(fogg.voice_enabled(fogg.load_config()))
            with open(created, encoding="utf-8") as fh:
                raw = fh.read()
            self.assertIn("enabled = false", raw)
            # Replace only the [voice] enabled = false line (keep [self_improve] false).
            idx = raw.index("[voice]")
            updated = raw[:idx] + raw[idx:].replace("enabled = false", "enabled = true", 1)
            with open(created, "w", encoding="utf-8") as fh:
                fh.write(updated)
            st_mtime = os.path.getmtime(fogg.voice_state_path())
            os.utime(created, (st_mtime + 2.0, st_mtime + 2.0))
            self.assertTrue(fogg.voice_enabled(fogg.load_config()))

            # 3. `fogg init` unmutes a previously muted voice when enabling Kokoro,
            #    but keeps mute untouched when `--no-voice` is passed or Kokoro is declined.
            fogg.set_voice_persisted(False)
            self.assertFalse(fogg.voice_enabled(fogg.load_config()))
            with mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
                 mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
                 mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
                 mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
                 mock.patch.object(fogg, "voice_health", return_value=None), \
                 mock.patch.object(fogg, "voice_runtime_installed", return_value=False), \
                 mock.patch.object(fogg, "start_background_voice_install", return_value=True) as m_bgv, \
                 mock.patch.object(fogg, "_notify_desktop", return_value=True):
                rc_nov = fogg.cmd_init(fogg.load_config(), ["--no-tutorial", "--no-voice"], input_fn=lambda _p: "y", output_fn=lambda _s: None)
                self.assertEqual(rc_nov, 0)
                m_bgv.assert_not_called()
                self.assertFalse(fogg.voice_enabled(fogg.load_config()))

                rc_yes = fogg.cmd_init(fogg.load_config(), ["--no-tutorial", "--yes"], input_fn=lambda _p: "y", output_fn=lambda _s: None)
                self.assertEqual(rc_yes, 0)
                m_bgv.assert_called_once()
                self.assertTrue(fogg.voice_enabled(fogg.load_config()))

        # 4. OrbTourGuide Quick-mute step handles voice mute command & already-muted entry cleanly.
        g = ow.OrbTourGuide(talk_key=("Right Alt",), dictate_key=("Left Alt",), model_ready=True)
        for _ in range(2):
            g.skip()
        self.assertEqual(g.current_step_id, "mute")
        # Voice command "mute Fogg" keeps step active and asks to unmute.
        r_vmute = g.feed_turn(ow.normalize_entry({
            "heard": "mute Fogg", "via": "key",
            "did": [{"route": "voice", "args": {"state": "off"}, "label": "Voice off"}],
        }))
        self.assertTrue(r_vmute["matched_current"])
        self.assertFalse(r_vmute["advanced"])
        self.assertEqual(g.current_step_id, "mute")
        # Double-tap unmute advances to customize.
        r_vunmute = g.feed_mute_toggle(False)
        self.assertTrue(r_vunmute["advanced"])
        self.assertEqual(g.current_step_id, "customize")

        # 5. uninstall.sh and install.sh both clear stale ~/.local/state/fogg/voice.
        with open(os.path.join(HERE, "uninstall.sh"), encoding="utf-8") as fh:
            uninst = fh.read()
        self.assertIn('/fogg/voice"', uninst)
        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            inst = fh.read()
        self.assertIn('/fogg/voice"', inst)

    def test_init_live_updates_kokoro_terminal_row(self):
        import io
        from ui import onboarding as ui_onb

        cfg = {"voice": {"url": "http://127.0.0.1:8177/stream", "speaker": "af_bella"}}

        # 1. `_format_voice_init_row` stays within terminal width across narrow & wide columns.
        row_wide = fogg._format_voice_init_row(
            cfg,
            {"active": True, "percent": 38, "stage": "torch", "label": "Installing PyTorch (CUDA)…"},
            color=False, max_cols=110,
        )
        self.assertIn("38%", row_wide)
        self.assertIn("Installing PyTorch", row_wide)
        self.assertLess(fogg._visible_term_len(row_wide), 110)

        row_narrow = fogg._format_voice_init_row(
            cfg,
            {"active": True, "percent": 42, "stage": "torch", "label": "Installing PyTorch (CUDA)…"},
            color=False, max_cols=68,
        )
        self.assertIn("42%", row_narrow)
        self.assertLess(fogg._visible_term_len(row_narrow), 68)

        # 1b. `_format_voice_init_row(..., show_bar=False)` omits the terminal progress bar when the orb owns it.
        row_orb = fogg._format_voice_init_row(
            cfg,
            {"active": True, "percent": 38, "stage": "torch", "label": "Installing PyTorch (CUDA)…"},
            color=False, max_cols=110, show_bar=False,
        )
        self.assertIn("progress on orb", row_orb)
        self.assertNotIn("38%", row_orb)
        self.assertNotIn("█", row_orb)
        self.assertLess(fogg._visible_term_len(row_orb), 110)

        row_ready = fogg._format_voice_init_row(
            cfg,
            {"active": False, "percent": 100, "stage": "ready"},
            health={"ready": True, "speaker": "af_bella"},
            color=False, max_cols=80,
        )
        self.assertIn("✓", row_ready)
        self.assertIn("ready", row_ready)

        row_err = fogg._format_voice_init_row(
            cfg,
            {"active": False, "percent": 0, "stage": "error", "error": "network timeout"},
            color=False, max_cols=80,
        )
        self.assertIn("!", row_err)
        self.assertIn("failed (network timeout)", row_err)

        # 2. `_watch_voice_install_row` moves cursor up over wrapped lines, updates live, then flips to ready.
        after = [
            "",
            "  Controls",
            "  " + "x" * 95,  # wraps to 2 rows in an 80-col terminal
            "",
        ]
        # rows_up = 1 (voice row) + 1 + 1 + 2 + 1 = 6
        ticks = iter([
            {"active": True, "percent": 12, "stage": "torch", "label": "Installing PyTorch (CUDA)…"},
            {"active": True, "percent": 64, "stage": "kokoro", "label": "Installing Kokoro-82M TTS…"},
            {"active": False, "percent": 100, "stage": "ready", "label": "Local Kokoro voice ready"},
        ])
        buf = io.StringIO()
        rc = fogg._watch_voice_install_row(
            cfg,
            after,
            color=False,
            stream=buf,
            poll_s=0.0,
            read_progress_fn=lambda: next(ticks),
            health_fn=lambda _c: {"ready": True, "speaker": "af_bella"},
            term_size_fn=lambda: os.terminal_size((80, 24)),
            sleep_fn=lambda _s: None,
        )
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("\x1b[6A\r\x1b[2K", out)
        self.assertIn("12%", out)
        self.assertIn("64%", out)
        self.assertIn("ready · ", out)
        self.assertTrue(out.endswith("\x1b[6B\r\x1b[2K"))

        # 3. Tiny terminal (voice row scrolled off top) updates inline without cursor-up corruption.
        ticks_tiny = iter([
            {"active": True, "percent": 50, "stage": "kokoro", "label": "Installing Kokoro…"},
            {"active": False, "percent": 100, "stage": "ready"},
        ])
        buf_tiny = io.StringIO()
        rc_tiny = fogg._watch_voice_install_row(
            cfg,
            after,
            color=False,
            stream=buf_tiny,
            poll_s=0.0,
            read_progress_fn=lambda: next(ticks_tiny),
            health_fn=lambda _c: {"ready": True, "speaker": "af_bella"},
            term_size_fn=lambda: os.terminal_size((80, 5)),
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(rc_tiny, 0)
        self.assertNotIn("\x1b[6A", buf_tiny.getvalue())
        self.assertIn("50%", buf_tiny.getvalue())
        self.assertIn("ready · ", buf_tiny.getvalue())

        # 4. Ctrl+C exits cleanly with 130 and clears temporary hint without killing background install.
        buf_int = io.StringIO()
        def _raise_kb(_s):
            raise KeyboardInterrupt
        rc_int = fogg._watch_voice_install_row(
            cfg,
            ["", "  Controls", ""],
            color=False,
            stream=buf_int,
            poll_s=0.0,
            read_progress_fn=lambda: {"active": True, "percent": 20, "stage": "torch"},
            term_size_fn=lambda: os.terminal_size((80, 24)),
            sleep_fn=_raise_kb,
        )
        self.assertEqual(rc_int, 130)
        self.assertTrue(buf_int.getvalue().endswith("\r\x1b[2K"))

        # 5. `cmd_init` invokes `_watch_voice_install_row` on a TTY only when the orb tour is NOT launched
        #    (`--no-tutorial` or headless), and hands progress cleanly to the orb in GUI installs.
        with tempfile.TemporaryDirectory() as tmpdir:
            st_dir = os.path.join(tmpdir, "state-live-init")
            run_dir = os.path.join(tmpdir, "run-live-init")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            base_cfg = {
                "model": {"provider": "claude"},
                "subtitles": {"enabled": True, "model": "auto", "gpu": False},
                "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
            }
            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
                 mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
                 mock.patch.object(fogg, "user_config_path", return_value=os.path.join(tmpdir, "config.toml")), \
                 mock.patch.object(fogg, "load_config", return_value=base_cfg), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
                 mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
                 mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
                 mock.patch.object(fogg, "voice_health", return_value=None), \
                 mock.patch.object(fogg, "is_voice_installing", return_value=True), \
                 mock.patch.object(fogg, "read_voice_install_progress", return_value={"active": True, "percent": 15, "stage": "torch"}), \
                 mock.patch.object(fogg, "_notify_desktop", return_value=True), \
                 mock.patch.object(fogg, "_can_live_update_tty", return_value=True), \
                 mock.patch.object(fogg, "_watch_voice_install_row", return_value=0) as m_watch:
                rc_tty = fogg.cmd_init(base_cfg, ["--no-tutorial"], input_fn=lambda _p: "n", output_fn=lambda _s: None)
            self.assertEqual(rc_tty, 0)
            m_watch.assert_called_once()
            watched_lines = m_watch.call_args[0][1]
            self.assertTrue(any("Controls" in ln for ln in watched_lines))

            # 5b. When the GUI orb tour launches, skip the duplicate terminal progress bar & watcher.
            gui_out = []
            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
                 mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
                 mock.patch.object(fogg, "user_config_path", return_value=os.path.join(tmpdir, "config.toml")), \
                 mock.patch.object(fogg, "load_config", return_value=base_cfg), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
                 mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
                 mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
                 mock.patch.object(fogg, "voice_health", return_value=None), \
                 mock.patch.object(fogg, "is_voice_installing", return_value=True), \
                 mock.patch.object(fogg, "read_voice_install_progress", return_value={"active": True, "percent": 15, "stage": "torch"}), \
                 mock.patch.object(fogg, "_notify_desktop", return_value=True), \
                 mock.patch.object(fogg, "_can_live_update_tty", return_value=True), \
                 mock.patch.object(fogg, "spawn") as m_spawn_gui, \
                 mock.patch.object(fogg, "_watch_voice_install_row", return_value=0) as m_watch_gui, \
                 mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}, clear=False):
                rc_gui = fogg.cmd_init(base_cfg, [], input_fn=lambda _p: "n", output_fn=gui_out.append)
            self.assertEqual(rc_gui, 0)
            m_spawn_gui.assert_called_once()
            self.assertEqual(m_spawn_gui.call_args[0][0][-1], "tutorial")
            m_watch_gui.assert_not_called()
            self.assertTrue(any("progress on orb" in ln for ln in gui_out))
            self.assertTrue(any("appears on the orb" in ln for ln in gui_out))
            voice_rows = [ln for ln in gui_out if "Local voice (Kokoro)" in ln]
            self.assertEqual(len(voice_rows), 1)
            self.assertNotIn("15%", voice_rows[0])
            self.assertNotIn("█", voice_rows[0])

            # 5c. Headless TTY (no GUI) falls back to the terminal progress bar & watcher even without --no-tutorial.
            headless_out = []
            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
                 mock.patch.object(fogg, "_ensure_overlay_ready", return_value=False), \
                 mock.patch.object(fogg, "user_config_path", return_value=os.path.join(tmpdir, "config.toml")), \
                 mock.patch.object(fogg, "load_config", return_value=base_cfg), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
                 mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
                 mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
                 mock.patch.object(fogg, "voice_health", return_value=None), \
                 mock.patch.object(fogg, "is_voice_installing", return_value=True), \
                 mock.patch.object(fogg, "read_voice_install_progress", return_value={"active": True, "percent": 15, "stage": "torch"}), \
                 mock.patch.object(fogg, "_notify_desktop", return_value=True), \
                 mock.patch.object(fogg, "_can_live_update_tty", return_value=True), \
                 mock.patch.object(fogg, "spawn") as m_spawn_hl, \
                 mock.patch.object(fogg, "_watch_voice_install_row", return_value=0) as m_watch_hl, \
                 mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "", "DISPLAY": ""}, clear=False):
                rc_hl = fogg.cmd_init(base_cfg, [], input_fn=lambda _p: "n", output_fn=headless_out.append)
            self.assertEqual(rc_hl, 0)
            m_spawn_hl.assert_not_called()
            m_watch_hl.assert_called_once()
            self.assertTrue(any("Local voice (Kokoro)" in ln and "15%" in ln for ln in headless_out))

            # 6. `start_background_voice_install` seeds pid=0 (not caller PID) under systemd-run so
            #    a live watcher in the caller process can never self-deadlock on its own PID.
            run_seed = os.path.join(tmpdir, "run-seed")
            os.makedirs(run_seed)
            with mock.patch.object(fogg, "RUN", run_seed), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "IS_DEV_SANDBOX", False), \
                 mock.patch.object(fogg, "is_voice_installing", return_value=False), \
                 mock.patch("shutil.which", return_value="/usr/bin/systemd-run"), \
                 mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)):
                ok = fogg.start_background_voice_install()
            self.assertTrue(ok)
            seeded = fogg._read_json(os.path.join(run_seed, "voice_install_progress.json"), default={})
            self.assertEqual(seeded.get("pid"), 0)
            self.assertTrue(seeded.get("active"))

    def test_escape_closes_fogg_overlay(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        # Non-focus-stealing overlay stays click/type-through while Escape closes Fogg dynamically.
        self.assertIn("WlrLayershell.keyboardFocus: WlrKeyboardFocus.None", qml)
        self.assertIn('readonly property bool escapeArmed: root.socketReady && root.phase !== "idle"', qml)
        self.assertIn("GlobalShortcut {", qml)
        self.assertIn("onPressed: root.dismissByEscape()", qml)
        self.assertIn("{'ESCAPE', 'ALT + ESCAPE'}", qml)
        self.assertIn("hl.on('layer.closed'", qml)
        self.assertIn("kb:set_enabled(false)", qml)
        self.assertIn('handle(\'{"state":"idle","reason":"cancel"}\')', qml)
        self.assertIn('Quickshell.execDetached([bin, "cancel"])', qml)
        self.assertIn('event.name === "configreloaded"', qml)
        self.assertIn("Component.onDestruction:", qml)
        self.assertIn('Quickshell.env("FOGG_BIN") || "fogg"', qml)

        # Standalone `fogg overlay` exports FOGG_BIN so Escape cancel hits the matching checkout/sandbox.
        captured_env = {}
        def _fake_execvp(cmd, argv):
            captured_env["FOGG_RUNTIME_DIR"] = os.environ.get("FOGG_RUNTIME_DIR")
            captured_env["FOGG_BIN"] = os.environ.get("FOGG_BIN")
            raise SystemExit(0)

        with mock.patch.object(fogg, "overlay_claim", return_value=True), \
             mock.patch.object(fogg, "load_config", return_value={"overlay": {}}), \
             mock.patch("os.execvp", side_effect=_fake_execvp), \
             mock.patch.dict(os.environ, {}, clear=False):
            with self.assertRaises(SystemExit):
                fogg.cmd_overlay()
        self.assertEqual(captured_env["FOGG_RUNTIME_DIR"], fogg.RUN)
        self.assertEqual(captured_env["FOGG_BIN"], os.path.join(fogg.HERE, "fogg"))
        self.assertIn("st.armed = true;", qml)
        self.assertIn("st.armed = false;", qml)
        self.assertIn("local active = (st.typing or 0) <= 0;", qml)
        self.assertIn("st.kbs[key]:set_enabled(active)", qml)

    def test_type_text_pauses_escape_bind_around_wtype(self):
        # 1. Under Hyprland, `type_text()` pauses `_G.__fogg_esc` synchronously before `wtype`
        #    and resumes it right after so wtype's virtual keycode 1 (KEY_ESC) never cancels Fogg.
        calls = []

        def _fake_run(argv, **_kw):
            calls.append(list(argv))
            return mock.Mock(returncode=0, stdout="ok", stderr="")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig-test"}, clear=False), \
             mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to"), \
             mock.patch("subprocess.run", side_effect=_fake_run):
            fogg.type_text({"typing": {"delay_ms": 2}}, "Hello world")

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][:2], ["hyprctl", "eval"])
        self.assertIn("st.typing = (st.typing or 0) + 1", calls[0][2])
        self.assertIn("kb:set_enabled(false)", calls[0][2])
        self.assertEqual(calls[1], ["wtype", "-d", "2", "--", "Hello world"])
        self.assertEqual(calls[2][:2], ["hyprctl", "eval"])
        self.assertIn("st.typing = math.max(0, (st.typing or 0) - 1)", calls[2][2])
        self.assertIn("if st.typing == 0 and st.armed then", calls[2][2])

        # 2. Even if `wtype` is missing or fails, Escape bind is always resumed.
        calls.clear()

        def _fake_run_missing(argv, **_kw):
            calls.append(list(argv))
            if argv[0] == "wtype":
                raise FileNotFoundError("wtype")
            return mock.Mock(returncode=0, stdout="ok", stderr="")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig-test"}, clear=False), \
             mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to"), \
             mock.patch("subprocess.run", side_effect=_fake_run_missing):
            with self.assertRaises(fogg.Problem):
                fogg.type_text({}, "Hi")

        self.assertEqual([c[0] for c in calls], ["hyprctl", "wtype", "hyprctl"])

        # 3. Outside Hyprland, `type_text()` skips `hyprctl eval`.
        calls.clear()
        env_no_hypr = {k: v for k, v in os.environ.items() if k != "HYPRLAND_INSTANCE_SIGNATURE"}
        with mock.patch.dict(os.environ, env_no_hypr, clear=True), \
             mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to"), \
             mock.patch("subprocess.run", side_effect=_fake_run):
            fogg.type_text({}, "Plain")

        self.assertEqual(calls, [["wtype", "-d", "1", "--", "Plain"]])


if __name__ == "__main__":
    unittest.main()
