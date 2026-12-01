#!/usr/bin/env python3
"""Offline unit tests for fogg (standard library only; no model, mic, or network).

Run with:
    python3 -m unittest discover -s tests -v
"""

import array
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


def load_fogg_module():
    loader = importlib.machinery.SourceFileLoader("fogg_mod", os.path.join(HERE, "fogg"))
    spec = importlib.util.spec_from_loader("fogg_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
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
            self.assertIn("harness", routes)
            self.assertNotIn("evolve", routes)
            self.assertNotIn("learn", routes)
            self.assertEqual(len(routes), 29)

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
             mock.patch("os.path.exists", return_value=False):
            fallback = fogg.wake_settings({})
        self.assertTrue(fallback["model"].endswith("ggml-large-v3-turbo.bin"))
        self.assertTrue(fallback["gpu"])
        self.assertEqual(fallback["threads"], 0)
        self.assertEqual(fallback["device"], "@DEFAULT_SOURCE@")
        self.assertEqual(fallback["min_level"], 0.001)
        self.assertFalse(fallback["barge_in"])
        self.assertTrue(fogg.wake_settings({"wake": {"device": "my-mic", "barge_in": True}})["barge_in"])
        self.assertFalse(fogg.wake_settings({"wake": {"device": fogg.AEC_SOURCE, "barge_in": False}})["barge_in"])

        custom = fogg.wake_settings({"wake": {"gpu": False, "threads": 6, "vad_threshold": 0.65, "max_check_s": 3.5, "device": "my-mic"}})
        self.assertFalse(custom["gpu"])
        self.assertEqual(custom["threads"], 6)
        self.assertEqual(custom["vad_threshold"], 0.65)
        self.assertEqual(custom["max_check_s"], 3.5)
        self.assertIn("--device=my-mic", custom["source"])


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
            _sink_inputs_mute_active=mock.MagicMock(return_value=[]),
            _sink_inputs_unmute=mock.MagicMock(),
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
        self.assertTrue(fogg.unfinished("aš norėčiau išsiaiškinti pavyzdžiui", "lt"))
        self.assertFalse(fogg.unfinished("kiek dabar valandų", "lt"))
        self.assertTrue(fogg.unfinished("pas mane atsirado kažkoks", "auto"))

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
        with mock.patch.object(fogg, "start_recording", side_effect=started.append), \
             mock.patch.object(fogg, "after_start") as m_after, \
             mock.patch.object(fogg, "voxtype_state", return_value="idle"), \
             fogg.locked("busy"):
            # The model has not answered: the user was not finished.
            fogg.write("stage", "deciding 111")
            self.assertEqual(fogg.cmd_down({}), 0)
            self.assertEqual(fogg.read("again"), f"111 {started[0]}")
            self.assertTrue(m_after.call_args[0][2])
            self.assertEqual(fogg.read("mode"), "started")
            # fogg is acting or speaking: a new utterance, nothing carried.
            fogg.remove("again")
            fogg.write("stage", "acting 111")
            self.assertEqual(fogg.cmd_down({}), 0)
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
            cfg = {"subtitles": {"url": "http://127.0.0.1:8179/inference", "language": "en"}}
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

            # Language mismatch disables shared STT reuse.
            cfg_lt = {"wake": {"language": "lt"}, "subtitles": {"url": "http://127.0.0.1:8179/inference", "language": "en"}}
            w_lt = fogg.wake_settings(cfg_lt)
            with mock.patch.object(fogg, "_tcp_open", return_value=True):
                self.assertIsNone(fogg.wake_whisper_url(cfg_lt, w_lt))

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

    def test_followup_defaults_and_setting_rules(self):
        w = fogg.wake_settings({"wake": {"device": "@DEFAULT_SOURCE@"}})
        self.assertEqual(w["converse_s"], 20.0)
        self.assertEqual(w["ask_s"], 20.0)
        self.assertEqual(fogg.normalize_setting("wake", "converse_s", 20), 20)
        self.assertEqual(fogg.normalize_setting("wake", "converse_s", 300), 300)
        self.assertEqual(fogg.normalize_setting("wake", "converse_s", 999), 600)
        self.assertEqual(fogg.normalize_setting("wake", "ask_s", 600), 600)
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        self.assertEqual(cfg["wake"]["converse_s"], 20)
        self.assertEqual(cfg["wake"]["ask_s"], 20)

    def test_followup_outcome_and_window_calculation(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)

        # Answer (spoken): full 20s window with brief text linger clear_ms.
        ev_ans = {"heard": "hi", "spoken": True, "did": [{"route": "answer", "args": {"text": "Hello."}}]}
        res = fogg.followup_outcome(cfg, ev_ans)
        self.assertEqual(res["mode"], "answer")
        self.assertEqual(res["text"], "Hello.")
        win, clear_ms, label = fogg.followup_window_s(cfg, res)
        self.assertEqual(win, 20.0)
        self.assertEqual(label, "Listening")
        self.assertGreaterEqual(clear_ms, 3000)
        self.assertLess(clear_ms, 20000)

        # Vision route now triggers the follow-up window too.
        ev_vis = {"heard": "what's this", "spoken": True,
                  "did": [{"route": "vision", "args": {"scope": "window"}, "answer": "A terminal."}]}
        res_vis = fogg.followup_outcome(cfg, ev_vis)
        self.assertEqual(res_vis["mode"], "answer")
        self.assertEqual(res_vis["text"], "A terminal.")
        win_vis, _, label_vis = fogg.followup_window_s(cfg, res_vis)
        self.assertEqual(win_vis, 20.0)
        self.assertEqual(label_vis, "Listening")

        # Question reply uses max(converse_s, ask_s) so a lower ask_s never shrinks converse_s.
        cfg_q = {**cfg, "wake": {**cfg["wake"], "converse_s": 20, "ask_s": 12}}
        ev_q = {"heard": "open it", "spoken": True, "did": [{"route": "answer", "args": {"text": "Which file?"}}]}
        win_q, _, _ = fogg.followup_window_s(cfg_q, fogg.followup_outcome(cfg_q, ev_q))
        self.assertEqual(win_q, 20.0)
        cfg_q2 = {**cfg, "wake": {**cfg["wake"], "converse_s": 20, "ask_s": 45}}
        win_q2, _, _ = fogg.followup_window_s(cfg_q2, fogg.followup_outcome(cfg_q2, ev_q))
        self.assertEqual(win_q2, 45.0)

        # Unspoken answer adds reading time and clears caption after reading_ms.
        ev_silent = {"heard": "hi", "spoken": False, "did": [{"route": "answer", "args": {"text": "Hello there."}}]}
        win_s, clear_s, _ = fogg.followup_window_s(cfg, fogg.followup_outcome(cfg, ev_silent))
        self.assertGreater(win_s, 20.0)
        self.assertEqual(clear_s, fogg.reading_ms(cfg, "Hello there."))

        # Action route (e.g. screenshot) opens follow-up window and clears label after done_ms.
        ev_act = {"heard": "take a screenshot", "did": [{"route": "screenshot", "args": {"what": "smart"}}]}
        res_act = fogg.followup_outcome(cfg, ev_act)
        self.assertEqual(res_act["mode"], "action")
        self.assertEqual(res_act["text"], "Screenshot")
        win_act, clear_act, label_act = fogg.followup_window_s(cfg, res_act)
        self.assertEqual(win_act, 20.0)
        self.assertEqual(clear_act, cfg["overlay"]["done_ms"])
        self.assertEqual(label_act, "Listening")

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

        # Staying mode uses stay_s and "Staying" label.
        win_stay, _, label_stay = fogg.followup_window_s(cfg, res, staying=True)
        self.assertEqual(win_stay, float(cfg["wake"]["stay_s"]))
        self.assertEqual(label_stay, "Staying")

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
        self.assertEqual(followup_msgs[1]["text"], "7 PM.")
        self.assertEqual(followup_msgs[2]["text"], "Screenshot")
        self.assertEqual(followup_msgs[2]["clear"], 500)
        # Turn 4 (ignore) resumed with strictly LESS remaining time than the full 1200ms window!
        self.assertLess(followup_msgs[3]["followup_ms"], followup_msgs[3]["followup_total_ms"])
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
        self.assertAlmostEqual(vs["speed"], 1.25, places=2)
        self.assertTrue(vs["trim_silence"])
        self.assertAlmostEqual(vs["max_pause_ms"], 35.0, places=1)
        ss = fogg.subtitles_settings(repo_cfg)
        self.assertLessEqual(ss["interval_ms"], 75)
        self.assertLessEqual(ss["min_audio_ms"], 160)

        hdrs = fogg.voice_headers(repo_cfg, preempt=True)
        self.assertEqual(hdrs["X-Voice-Speaker"], "af_heart")
        self.assertEqual(hdrs["X-Voice-Language"], "English")
        self.assertEqual(hdrs["X-Voice-Speed"], "1.25")
        self.assertEqual(hdrs["X-Voice-Trim-Silence"], "1")
        self.assertEqual(hdrs["X-Voice-Max-Pause-Ms"], "35")
        self.assertEqual(hdrs["X-Voice-Preempt"], "1")
        self.assertNotIn("X-Voice-Backend", hdrs)
        self.assertNotIn("X-Voice-Instruct", hdrs)
        self.assertNotIn("X-Voice-Chunk-Size", hdrs)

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

    def test_kokoro_only_defaults_headers_argv_and_settings_ui(self):
        import tomllib
        from ui import settings as ui_settings

        with open(os.path.join(HERE, "config.toml"), "rb") as f:
            repo_cfg = tomllib.load(f)
        vs = fogg.voice_settings(repo_cfg)
        self.assertEqual(vs["backend"], "kokoro")
        self.assertEqual(vs["model"], "hexgrad/Kokoro-82M")
        self.assertEqual(vs["speaker"], "af_heart")
        self.assertNotIn("fallback_backend", vs)
        self.assertNotIn("fallback_model", vs)
        self.assertNotIn("fallback_speaker", vs)
        self.assertNotIn("instruct", vs)
        self.assertNotIn("chunk_size", vs)

        hdrs = fogg.voice_headers(repo_cfg)
        self.assertEqual(hdrs["X-Voice-Speaker"], "af_heart")
        self.assertNotIn("X-Voice-Backend", hdrs)
        self.assertNotIn("X-Voice-Instruct", hdrs)
        self.assertNotIn("X-Voice-Chunk-Size", hdrs)

        with mock.patch("os.path.exists", return_value=True):
            argv, _ = fogg._voice_server_argv(repo_cfg)
        self.assertEqual(argv[argv.index("--model") + 1], "hexgrad/Kokoro-82M")
        self.assertEqual(argv[argv.index("--speaker") + 1], "af_heart")
        for removed_flag in ("--backend", "--fallback-backend", "--fallback-model", "--fallback-speaker", "--instruct", "--chunk-size", "--dtype"):
            self.assertNotIn(removed_flag, argv)

        # Settings UI exposes only Kokoro voices in (label, voice_id) pairs and no Qwen backend selector.
        self.assertFalse(hasattr(ui_settings, "VOICE_BACKENDS"))
        self.assertTrue(ui_settings.VOICE_SPEAKERS)
        for label, vid in ui_settings.VOICE_SPEAKERS:
            self.assertNotIn("qwen", label.lower())
            self.assertRegex(vid, r"^[abefhijpz][fm]_[a-z0-9_]+$")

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

# Qwen3 fallback classes and WSOLA are completely removed.
assert not hasattr(mod, "QwenVoiceEngine")
assert not hasattr(mod, "FallbackVoiceEngine")
assert not hasattr(mod, "StreamingWSOLA")

# Voice & language helpers still safely resolve unknown/legacy speaker names to Kokoro default.
assert mod.is_kokoro_voice("af_heart")
assert mod.is_kokoro_voice("af_heart,af_bella")
assert not mod.is_kokoro_voice("UnknownSpeaker")
assert mod.resolve_kokoro_voice("UnknownSpeaker", "af_heart") == "af_heart"
assert mod.resolve_kokoro_voice("am_michael", "af_heart") == "am_michael"
assert mod.kokoro_lang_code("bf_emma", "English") == "b"
assert mod.kokoro_lang_code("af_heart", "English") == "a"
assert mod.kokoro_lang_code("UnknownSpeaker", "Spanish") == "e"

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
assert "fallback_backend" not in h and "fallback_active" not in h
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

    def test_parse_sink_inputs_and_mute_filtering(self):
        sample = """Sink Input #10
\tCorked: no
\tMute: no
\t\tapplication.name = "Chromium"
\t\tapplication.process.binary = "chromium"
\t\tmedia.class = "Stream/Output/Audio"
Sink Input #11
\tCorked: no
\tMute: no
\t\tapplication.id = "fogg"
\t\tapplication.name = "fogg"
\t\tmedia.class = "Stream/Output/Audio"
Sink Input #12
\tCorked: no
\tMute: yes
\t\tapplication.name = "Spotify"
Sink Input #13
\tCorked: yes
\tMute: no
\t\tapplication.name = "mpv"
Sink Input #14
\tCorked: no
\tMute: no
\t\tapplication.name = "Discord"
\t\tapplication.process.binary = "discord"
\t\tmedia.class = "Stream/Output/Audio"
"""
        muted_ids = []

        def fake_run(argv, **kw):
            if argv[:3] == ["pactl", "list", "sink-inputs"]:
                return mock.MagicMock(returncode=0, stdout=sample)
            if argv[:2] == ["pactl", "set-sink-input-mute"]:
                muted_ids.append((int(argv[2]), argv[3]))
                return mock.MagicMock(returncode=0, stdout="")
            return mock.MagicMock(returncode=0, stdout="")

        with mock.patch("shutil.which", return_value="/usr/bin/pactl"), \
             mock.patch("subprocess.run", side_effect=fake_run):
            got = fogg._sink_inputs_mute_active(ignore=["discord"])
        self.assertEqual(got, [10])
        self.assertEqual(muted_ids, [(10, "1")])

    def test_reference_counted_holders_overlap_and_resume(self):
        m_pause = mock.MagicMock(return_value=["org.mpris.MediaPlayer2.chromium.instance1"])
        m_resume = mock.MagicMock()
        m_mute = mock.MagicMock(return_value=[256])
        m_unmute = mock.MagicMock()
        cfg = {"audio": {"pause_other": True, "resume": True}}

        with mock.patch.object(fogg, "_mpris_pause_playing", m_pause), \
             mock.patch.object(fogg, "_mpris_resume", m_resume), \
             mock.patch.object(fogg, "_sink_inputs_mute_active", m_mute), \
             mock.patch.object(fogg, "_sink_inputs_unmute", m_unmute), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            # 1. Layer + Talk goes down -> pauses Chromium + mutes sink 256.
            fogg.audio_hold(cfg, "fogg-key")
            self.assertEqual(m_pause.call_count, 1)
            self.assertEqual(m_mute.call_count, 1)

            # 2. voxtype pre_recording fires immediately -> reuses pause without re-scanning.
            fogg.audio_hold(cfg, "dictation")
            self.assertEqual(m_pause.call_count, 1)
            self.assertEqual(m_spawn.call_count, 1)  # spawned _watch_dictation

            # 3. finish() takes over with fogg-turn; fogg-key & dictation release -> STILL paused!
            fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid())
            self.assertFalse(fogg.audio_release(cfg, "fogg-key"))
            self.assertFalse(fogg.audio_release(cfg, "dictation"))
            m_resume.assert_not_called()
            m_unmute.assert_not_called()

            # 4. fogg finishes speaking and releases fogg-turn -> unmutes & resumes!
            self.assertTrue(fogg.audio_release(cfg, "fogg-turn"))
            m_unmute.assert_called_once_with([256])
            m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.chromium.instance1"])

    def test_resume_false_still_unmutes_sinks_but_leaves_mpris_paused(self):
        cfg = {"audio": {"pause_other": True, "resume": False}}
        with mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.spotify"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "_sink_inputs_mute_active", return_value=[77]), \
             mock.patch.object(fogg, "_sink_inputs_unmute") as m_unmute:
            fogg.audio_hold(cfg, "fogg-turn", pid=os.getpid())
            fogg.audio_release(cfg, "fogg-turn")
        m_unmute.assert_called_once_with([77])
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
        with mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.chromium"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "_sink_inputs_mute_active", return_value=[99]), \
             mock.patch.object(fogg, "_sink_inputs_unmute") as m_unmute, \
             mock.patch.object(fogg, "run_command") as m_run, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            # Media was playing before user said "pause" -> drop MPRIS resume & skip toggle.
            with fogg.audio_paused(cfg, "fogg-say"):
                fogg.handle(cfg, "pause the music", window={"class": "", "title": ""})
            m_run.assert_not_called()
            m_resume.assert_not_called()
            m_unmute.assert_called_once_with([99])

        # Media was NOT playing before user said "play" -> run toggle normally!
        with mock.patch.object(fogg, "_mpris_pause_playing", return_value=[]), \
             mock.patch.object(fogg, "_mpris_resume"), \
             mock.patch.object(fogg, "_sink_inputs_mute_active", return_value=[]), \
             mock.patch.object(fogg, "_sink_inputs_unmute"), \
             mock.patch.object(fogg, "run_command") as m_run, \
             mock.patch.object(fogg, "decide", return_value=([("media", {"action": "play_pause"})], {})):
            with fogg.audio_paused(cfg, "fogg-say"):
                fogg.handle(cfg, "play music", window={"class": "", "title": ""})
            m_run.assert_called_once_with(["omarchy-shell", "media", "playPause"])

    def test_stale_pid_holder_is_pruned_on_status_and_release(self):
        cfg = {"audio": {"pause_other": True, "resume": True}}
        with mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.mpv"]), \
             mock.patch.object(fogg, "_mpris_resume") as m_resume, \
             mock.patch.object(fogg, "_sink_inputs_mute_active", return_value=[]), \
             mock.patch.object(fogg, "_sink_inputs_unmute"), \
             mock.patch.object(fogg, "_pid_alive", return_value=False):
            fogg.audio_hold(cfg, "fogg-turn", pid=999999)
            self.assertTrue(fogg.audio_release(cfg, "other-holder"))
        m_resume.assert_called_once_with(["org.mpris.MediaPlayer2.mpv"])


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
            _sink_inputs_mute_active=mock.MagicMock(return_value=[]),
            _sink_inputs_unmute=mock.MagicMock(),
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

    def test_subtitles_endpoint_prefers_lt_then_configured_then_wake(self):
        cfg = {"subtitles": {"url": "http://127.0.0.1:8179/inference",
                             "lt_url": "http://127.0.0.1:8178/v1/audio/transcriptions"}}
        with mock.patch.object(fogg, "voxtype_language", return_value="lt"), \
             mock.patch.object(fogg, "_tcp_open", side_effect=lambda h, p, **kw: p == 8178):
            self.assertEqual(fogg.subtitles_endpoint(cfg), ("http://127.0.0.1:8178/v1/audio/transcriptions", True))

        with mock.patch.object(fogg, "voxtype_language", return_value="en"), \
             mock.patch.object(fogg, "_tcp_open", side_effect=lambda h, p, **kw: p == 8179):
            self.assertEqual(fogg.subtitles_endpoint(cfg), ("http://127.0.0.1:8179/inference", False))

        fogg.write("whisper_port", "45123")
        with mock.patch.object(fogg, "voxtype_language", return_value="en"), \
             mock.patch.object(fogg, "_tcp_open", side_effect=lambda h, p, **kw: p == 45123):
            self.assertEqual(fogg.subtitles_endpoint(cfg), ("http://127.0.0.1:45123/inference", False))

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

            def log_message(self, *a):
                pass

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
            _sink_inputs_mute_active=mock.MagicMock(return_value=[]),
            _sink_inputs_unmute=mock.MagicMock(),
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

    def test_build_evolve_prompt_includes_recent_logs_and_dispatch_reuses_t3_thread(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "time": "2026-11-30 19:53:11",
                "heard": "Explain how come Sample Game doesn't launch",
                "window": {"class": "com.t3tools.T3Code", "title": "Work"},
                "did": [{"route": "answer", "args": {"text": "I can't see logs from here."}}],
            }) + "\n")
        cfg = {"self_improve": {"enabled": True, "repo": "/tmp/fake-fogg", "t3_command": ["/usr/bin/t3"],
                                "thread_mode": "persistent", "thread_title": "fogg · Self-Evolution"}}
        prompt = fogg.build_evolve_prompt(cfg, "Add log reading capability", "You should be able to see logs.",
                                          window={"class": "foot", "title": "~"})
        self.assertIn("Explain how come Sample Game doesn't launch", prompt)
        self.assertIn("You should be able to see logs.", prompt)
        self.assertIn("fogg announce", prompt)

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
            res1 = fogg.evolve_send_to_t3(cfg, {"request": "Add log reading", "heard": "See logs", "prompt": prompt})
            res2 = fogg.evolve_send_to_t3(cfg, {"request": "Also Steam logs", "heard": "Steam logs", "prompt": "p2"})
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["thread_id"], "thr-123")
        self.assertTrue(res2["ok"])
        self.assertEqual(calls[0][0][:4], ["/usr/bin/t3", "thread", "list", "--project"])
        self.assertEqual(calls[1][0][:4], ["/usr/bin/t3", "thread", "start", "--title"])
        self.assertIn("--provider", calls[1][0])
        self.assertIn("anthropic", calls[1][0])
        self.assertIn("claude-sonnet-4-6", calls[1][0])
        self.assertEqual(calls[2][0], ["/usr/bin/t3", "thread", "send", "--json", "thr-123", "-"])

        # If saved thread was deleted (send fails), falls back to start.
        def send_fails(argv, **kw):
            if "list" in argv:
                return mock.MagicMock(returncode=0, stdout="[]", stderr="")
            if "send" in argv:
                return mock.MagicMock(returncode=1, stdout="", stderr="thread not found")
            return mock.MagicMock(returncode=0, stdout=json.dumps({"threadId": "thr-456"}), stderr="")

        with mock.patch("subprocess.run", side_effect=send_fails):
            res3 = fogg.evolve_send_to_t3(cfg, {"request": "Retry", "heard": "Retry", "prompt": "p3"})
        self.assertTrue(res3["ok"])
        self.assertEqual(res3["thread_id"], "thr-456")

    def test_evolve_recovers_model_from_archived_thread_and_cached_metadata(self):
        cfg = {"self_improve": {"enabled": True, "repo": "/tmp/fake-fogg", "t3_command": ["/usr/bin/t3"],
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

        cfg = {"self_improve": {"enabled": True, "repo": "/tmp/fake-fogg", "t3_command": ["/usr/bin/t3"],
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
        self.assertEqual(start2[start2.index("--title") + 1], "fogg · Build a theme switcher")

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
        with mock.patch.object(fogg, "evolve_enqueue") as m_enq:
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
        with open(os.path.join(HERE, "overlay", "shell.qml"), encoding="utf-8") as f:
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
        with mock.patch.object(fogg, "evolve_enqueue") as m_enq:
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

        # 4) No agent CLI installed -> still opens terminal showing saved prompt file.
        popen_calls.clear()
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("no t3")), \
             mock.patch("shutil.which", side_effect=lambda n: "/usr/bin/foot" if n == "foot" else None), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res4 = fogg.evolve_send_to_t3(cfg, {"request": "Shell only", "heard": "Shell only", "prompt": "P"})
        self.assertTrue(res4["ok"])
        self.assertEqual(res4["agent"], "shell")
        with open(res4["script_file"], encoding="utf-8") as f:
            self.assertIn("No coding agent CLI", f.read())

        # 5) fallback = "none" disables terminal fallback and surfaces an overlay error.
        no_fb_cfg = {**cfg, "self_improve": {**cfg["self_improve"], "fallback": "none"}}
        popen_calls.clear()
        with mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=1, stdout="", stderr="t3 down")), \
             mock.patch("subprocess.Popen", side_effect=fake_popen):
            res5 = fogg.evolve_send_to_t3(no_fb_cfg, {"request": "No fallback", "heard": "No fallback", "prompt": "P"})
        self.assertFalse(res5["ok"])
        self.assertEqual(len(popen_calls), 0)
        self.assertEqual(self.server.messages[-1]["state"], "error")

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

        # Onboarding wizard exposes T3 Code companion step and persists evolve_fallback.
        step_ids = [s[0] for s in ui_onb.ONBOARDING_STEPS]
        self.assertIn("t3code", step_ids)
        updates = ui_onb.collect_onboarding_updates({"provider": "claude", "evolve_fallback": "none"})
        self.assertEqual(updates[("self_improve", "fallback")], "none")
        updates2 = ui_onb.collect_onboarding_updates({"provider": "claude", "evolve_fallback": True})
        self.assertEqual(updates2[("self_improve", "fallback")], "terminal")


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
            _sink_inputs_mute_active=mock.MagicMock(return_value=[]),
            _sink_inputs_unmute=mock.MagicMock(),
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
            "resumed = '--resume' in args\n"
            "sid = args[args.index('--resume') + 1] if resumed else 'sess-abc-123'\n"
            "if sid == 'stale-sid':\n"
            "    print(json.dumps({'type':'result','subtype':'error','is_error':True,'result':'session not found'}), flush=True)\n"
            "    sys.exit(0)\n"
            "if 'SLEEP_TEST' in args[-1]:\n"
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
            ("voice", "language"): "English",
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
        self.assertEqual(parsed["voice"]["language"], "English")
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
        self.assertEqual(labels[0], "Settings…")
        self.assertIn("Voice Output", labels)
        self.assertIn("Live Subtitles", labels)
        self.assertIn('Wake Word ("fogg")', labels)
        self.assertIn("Test Voice", labels)
        speed_sub = next(m for m in menu if m.get("children-display") == "submenu")
        self.assertIn("1.75x", speed_sub["label"])
        checked = [c["action"] for c in speed_sub["children"] if c["toggle-state"] == 1]
        self.assertEqual(checked, ["speed:1.75"])

        title, desc = ui_tray.format_tooltip(state)
        self.assertEqual(title, "fogg")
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

    def test_onboarding_wizard_cli_and_ui_helpers(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb
        from ui import tray as ui_tray

        self.assertFalse(fogg.onboarding_completed())
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('[model]\nprovider = "claude"\n[voice]\nenabled = true\nspeed = 1.25\n[speech]\ntimeout_s = 60\n')
        answers = iter([
            "claude", "sonnet", "y", "y", "y", "y",
            "Omarchy, Alex", "y", "y",
        ])
        out_lines = []
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            rc = fogg.run_onboarding_cli(fogg.load_config(), input_fn=lambda _p: next(answers, ""), output_fn=out_lines.append)
            saved_cfg = fogg.load_config()
        self.assertEqual(rc, 0)
        self.assertTrue(fogg.onboarding_completed())
        self.assertEqual(saved_cfg["model"]["claude"]["model"], "sonnet")
        self.assertEqual(saved_cfg["vocabulary"]["words"], ["Omarchy", "Alex"])
        self.assertTrue(saved_cfg["safety"]["confirm_destructive"])
        self.assertTrue(saved_cfg["speech"]["stream"])

        fogg.reset_onboarding()
        self.assertFalse(fogg.onboarding_completed())

        # Pure helpers in ui/onboarding.py
        reps = ui_onb.parse_replacements_text("omarchi=Omarchy, pipe wire -> PipeWire")
        self.assertEqual(reps, {"omarchi": "Omarchy", "pipe wire": "PipeWire"})
        updates = ui_onb.collect_onboarding_updates({
            "provider": "claude",
            "claude_model": "opus",
            "voice_enabled": True,
            "voice_speed": 1.35,
            "stream_stt": True,
            "stream_replies": True,
            "vocab_words": "Omarchy, Hyprland",
            "vocab_replacements": "omarchi=Omarchy",
            "confirm_destructive": True,
            "confirm_timeout_s": 25,
        })
        self.assertEqual(updates[("voice", "speed")], 1.35)
        self.assertEqual(updates[("vocabulary", "replacements")], {"omarchi": "Omarchy"})
        self.assertEqual(updates[("safety", "confirm_timeout_s")], 25)
        rows = ui_onb.summarize_readiness({"voxtype": "idle", "overlay": True, "stt_ready": False, "voice_ready": True, "wtype": True, "grim": True})
        self.assertEqual(len(rows), 6)
        self.assertIn("fogg down", ui_onb.hyprland_binding_snippet())

        # Tray menu exposes Setup Wizard alongside Settings.
        menu = ui_tray.build_menu_spec({"voice_on": True, "subtitles_on": True, "wake_on": False, "speed": 1.25})
        labels = [m.get("label") for m in menu if m.get("label")]
        self.assertEqual(labels[0], "Settings…")
        self.assertIn("Setup Wizard…", labels)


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

        # audio_hold skips PipeWire-muting apps already paused via MPRIS and tracks audibility.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(fogg, "RUN", tmp.name), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "_mpris_pause_playing", return_value=["org.mpris.MediaPlayer2.chromium.instance123"]), \
             mock.patch.object(fogg, "_sink_inputs_mute_active", return_value=[]) as m_mute:
            fogg.audio_hold({"audio": {"pause_other": True, "resume": True, "ignore": ["discord"]}}, "fogg-turn", pid=os.getpid())
            m_mute.assert_called_once_with(["discord", "chromium"])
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
        self.assertEqual(ho["label"], "Listening")
        self.assertEqual(ho["text"], "I'm here.")
        self.assertTrue(os.path.exists(os.path.join(run_dir, "followup")))
        fu_msgs = [m for m in overlay_srv.messages if m.get("state") == "listening" and m.get("followup")]
        self.assertEqual(len(fu_msgs), 1)
        self.assertEqual(fu_msgs[0]["followup_ms"], 20000)
        self.assertEqual(fu_msgs[0]["text"], "I'm here.")

        # When listener is not alive, no follow-up handoff is written.
        os.unlink(os.path.join(run_dir, "followup_handoff.json"))
        os.unlink(os.path.join(run_dir, "followup"))
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False):
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_ans))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

        # When other audio is playing, automatic talk-key follow-up is skipped for statements...
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True):
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_ans))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

        # ...but stays open when Fogg asked a question!
        ev_q = {"heard": "Switch it", "spoken": True,
                "did": [{"route": "answer", "args": {"text": "Switch what to what?"}}]}
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path,
                                 VOXTYPE_STATE=os.path.join(run_dir, "voxtype_state")), \
             mock.patch.object(fogg, "listener_alive", return_value=True), \
             mock.patch.object(fogg, "other_audio_playing", return_value=True):
            self.assertTrue(fogg._handoff_followup_from_key(cfg, ev_q))
        self.assertTrue(os.path.exists(os.path.join(run_dir, "followup_handoff.json")))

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

        script = os.path.join(self.tmp.name, "fake_claude_web.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "assert 'WebSearch,WebFetch' in sys.argv\n"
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
        with mock.patch.object(fogg, "_ddg_search", return_value=["Mars has two moons: Phobos and Deimos."]), \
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

    def test_followup_overlay_shows_ring_without_countdown_seconds_ui(self):
        with open(os.path.join(HERE, "overlay", "shell.qml"), encoding="utf-8") as f:
            qml = f.read()
        # Circular progress ring around the spark stays active for follow-up time remaining.
        self.assertIn("id: followupRing", qml)
        self.assertIn("root.followupProgress", qml)
        self.assertIn("id: followupTimer", qml)
        # Countdown seconds pill / text UI is removed; bubble only shows when caption or said is present.
        self.assertNotIn("formatCountdown", qml)
        self.assertNotIn("id: followupRow", qml)
        self.assertNotIn("followupLabel", qml)
        self.assertIn(
            "readonly property bool wanted: (root.caption.length > 0 || root.said.length > 0)",
            qml,
        )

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
            "prompt = sys.argv[-1]\n"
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
        self.assertEqual(fogg.followup_window_s(cfg, res_ha)[0], 20.0)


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
        self.assertEqual(seen[1][1].get("X-title"), "fogg")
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


if __name__ == "__main__":
    unittest.main()
