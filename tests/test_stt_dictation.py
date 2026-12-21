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
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
             mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=True):
            argv_gpu, _ = fogg._stt_server_argv({"subtitles": {"model": model, "vad_model": vad, "gpu": True}})
            argv_cpu, _ = fogg._stt_server_argv({"subtitles": {"model": model, "vad_model": vad, "gpu": False, "threads": 6}})
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
             mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=False):
            argv_no_backend, _ = fogg._stt_server_argv({"subtitles": {"model": model, "vad_model": vad, "gpu": True}})
        self.assertNotIn("--no-gpu", argv_gpu)
        self.assertNotIn("-nf", argv_gpu)
        self.assertIn("-bs", argv_gpu)
        self.assertIn("--vad", argv_gpu)
        self.assertIn("--no-gpu", argv_cpu)
        self.assertIn("--no-gpu", argv_no_backend)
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
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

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
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle"):
            fogg.finish({}, session="700", draft="live draft", preheard="final text")
        thinking = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(thinking)
        self.assertEqual(thinking[0].get("text"), "final text")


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
        self.assertTrue(ds["live_type"])
        self.assertFalse(ds["clean"])
        self.assertFalse(ds["clean_allow_cloud"])
        self.assertEqual(
            set(ds.keys()),
            {
                "enabled", "output", "live_type", "trailing", "max_seconds",
                "clean", "clean_mode", "clean_profile", "clean_provider",
                "clean_model", "clean_allow_cloud", "clean_timeout_s",
            },
        )
        self.assertEqual(ds["output"], "type")
        self.assertEqual(ds["trailing"], "")
        self.assertEqual(ds["max_seconds"], 300)
        self.assertEqual(ds["clean_mode"], "auto")
        self.assertEqual(ds["clean_profile"], "auto")
        self.assertEqual(ds["clean_timeout_s"], 6.0)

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
        self.assertEqual(done[-1].get("kind"), "lock")
        self.assertEqual(done[-1].get("text"), "")
        self.assertEqual(done[-1].get("hold"), fogg.DICTATE_LOCK_IN_MS)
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
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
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
        self.assertIn("vec4 vibeA;", frag)
        # Dictation molds the orb into an ice lens with the colour taken out, nothing added around it.
        self.assertIn("ICE * grey(", frag)
        self.assertIn("float lensW =", frag)
        self.assertIn("readonly property bool isDictate:", ov_qml)
        self.assertNotIn('id: dictatePill', ov_qml)
        self.assertNotIn('id: latchBar', ov_qml)
        self.assertNotIn("voxtype-audio-bridge", ov_qml)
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

            # High-VRAM GPU (>= 6 GB) -> quantized large-v3-turbo-q5_0 (~2x less VRAM, faster load, equal accuracy) + 180 ms pacing.
            m_high = fogg.resolve_stt_model("auto", gpu=True, vram_mb=12288, dirs=(mdir,))
            self.assertEqual(os.path.basename(m_high), "ggml-large-v3-turbo-q5_0.bin")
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
                 mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=True), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(mdir,)):
                argv_cpu_auto, _ = fogg._stt_server_argv({"subtitles": {"model": "auto", "gpu": True}})
            self.assertIn("--no-gpu", argv_cpu_auto)
            self.assertIn("-t", argv_cpu_auto)
            self.assertTrue(argv_cpu_auto[argv_cpu_auto.index("-m") + 1].endswith("ggml-base.en.bin"))

            # On a high-VRAM GPU with model='auto', keeps GPU enabled and selects large-v3-turbo-q5_0.
            with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=24564), \
                 mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=True), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(mdir,)):
                argv_gpu_auto, _ = fogg._stt_server_argv({"subtitles": {"model": "auto", "gpu": True}})
            self.assertNotIn("--no-gpu", argv_gpu_auto)
            self.assertTrue(argv_gpu_auto[argv_gpu_auto.index("-m") + 1].endswith("ggml-large-v3-turbo-q5_0.bin"))

    def test_onboarding_installers_claude_auth_and_fail_fast(self):
        from ui import onboarding as ui_onb

        # 1. Hardware-matched STT model recommendation
        self.assertEqual(fogg.recommended_stt_model(gpu=True, vram_mb=0)[0], "ggml-base.en.bin")
        self.assertEqual(fogg.recommended_stt_model(gpu=True, vram_mb=4096)[0], "ggml-large-v3-turbo-q5_0.bin")
        self.assertEqual(fogg.recommended_stt_model(gpu=True, vram_mb=12288)[0], "ggml-large-v3-turbo-q5_0.bin")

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
        with mock.patch.object(fogg, "stt_userspace_installed", return_value=False), \
             mock.patch.object(fogg, "_stt_server_argv", return_value=(["whisper-server"], "whisper-server")), \
             mock.patch.object(fogg, "_install_and_start_unit"), \
             mock.patch.object(fogg, "_tcp_open", return_value=False), \
             mock.patch.object(fogg, "_svc_state", return_value="failed"), \
             mock.patch.object(fogg, "_unit_last_error", return_value="missing shared lib"):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.cmd_subtitles({"subtitles": {"backend": "whisper"}}, ["start"])
        self.assertIn("missing shared lib", str(ctx.exception))

        # 5. install_voice provisions lean kokoro-onnx by default and CPU torch index on VM/CPU for pytorch backend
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
            self.assertTrue(any("kokoro-onnx" in s for s in steps))
            m_vstart.assert_called_once()

            steps_pt = []
            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch.object(fogg, "CONFIG_DIR", cfg_dir), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value="/usr/bin/uv"), \
                 mock.patch.object(fogg, "_has_nvidia_gpu", return_value=False), \
                 mock.patch.object(fogg, "_run_install_step", side_effect=lambda argv, ep: steps_pt.append(argv)), \
                 mock.patch.object(fogg, "cmd_voice", return_value=0):
                rc_pt = fogg.install_voice({"voice": {"python": py_target, "backend": "pytorch"}}, start=True)
            self.assertEqual(rc_pt, 0)
            self.assertTrue(any("whl/cpu" in " ".join(s) for s in steps_pt))
            self.assertTrue(any("kokoro>=0.9.4" in s for s in steps_pt))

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


class NativeRecordingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.patches = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "SOCK", self.sock_path),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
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

    def test_native_stream_recording_and_silent_latch_cancel(self):
        cfg = self._cfg(stream=True)
        clock = [700_000]

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            self.assertEqual(fogg.cmd_down(cfg), 0)
            sess = fogg.read("recording")
            self.assertTrue(sess)
            m_spawn.assert_called_once()
            listening = [m for m in self.server.messages if m.get("state") == "listening"]
            self.assertTrue(listening)

            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
            self.assertEqual(fogg.read("latched"), sess)

            clock[0] += 1000
            with mock.patch.object(fogg, "release") as m_rel:
                self.assertEqual(fogg.cmd_down(cfg), 0)
            m_rel.assert_called_once_with(cfg, latched=True)

            self.server.messages.clear()
            with mock.patch.object(fogg, "handle") as m_handle:
                fogg.finish(cfg, session=sess, preheard="", from_latch=True, stream_confirmed_empty=False)
            m_handle.assert_not_called()
            self.assertEqual(fogg.read("recording"), "")
            self.assertEqual(self.server.messages[-1]["state"], "idle")
            self.assertEqual(self.server.messages[-1].get("reason"), "cancel")

    def test_barge_hold_quick_tap_dismiss_and_cancel_clear_recording(self):
        cfg = self._cfg(stream=True, active_press="deactivate")
        clock = [800_000]
        fogg.write("followup", "1")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "spawn"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(fogg.read("mode"), "barge_hold")
            clock[0] += 70
            self.assertEqual(fogg.cmd_up(cfg), 0)

        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(self.server.messages[-1]["state"], "idle")
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")

        fogg.write("recording", "800500")
        self.assertEqual(fogg.cmd_cancel(cfg), 0)
        self.assertEqual(fogg.read("recording"), "")

    def test_missing_stt_triggers_background_whisper_and_reuses_voxtype_models_dir(self):
        cfg = self._cfg(stream=True)
        with mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value=None), \
             mock.patch.object(fogg, "ensure_stt_ready_background") as m_ensure, \
             mock.patch.object(fogg, "read_stt_install_progress", return_value={"active": False}):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.start_recording("820001", cfg=cfg)
        m_ensure.assert_called_once_with(cfg, force=True)
        self.assertIn("Starting local speech recognition", str(ctx.exception))
        # The one cheap win: pre-downloaded GGML models in ~/.local/share/voxtype/models are still reused.
        model_dirs = fogg._stt_model_dirs()
        self.assertIn(os.path.expanduser("~/.local/share/voxtype/models"), model_dirs)

    def test_audio_prune_keeps_native_key_hold_while_worker_alive(self):
        fogg.write("recording", "840001")
        state = {"holders": {"fogg-key": {"pid": 0, "at": time.time() - 25.0}}}
        with mock.patch.object(fogg, "worker_alive", return_value=True), \
             mock.patch.object(fogg, "_dictation_worker_alive", return_value=False):
            fogg._audio_prune(state)
        self.assertIn("fogg-key", state["holders"])

        with mock.patch.object(fogg, "worker_alive", return_value=False), \
             mock.patch.object(fogg, "_dictation_worker_alive", return_value=False):
            fogg._audio_prune(state)
        self.assertNotIn("fogg-key", state["holders"])

    def test_spark_overlay_has_no_voxtype_audio_bridge(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        self.assertNotIn("voxtype-audio-bridge", qml)
        self.assertNotIn("voxtypeBridge", qml)


class TestEfficiencyOptimizations(unittest.TestCase):
    """Offline unit tests covering Phases 1-5 efficiency optimizations:
    idle polling & status batching/caching, Kokoro ONNX + HF offline load,
    local fast-path + slim prompt + model split + warm router + HTTP keep-alive,
    Whisper sliding partials + silence skipping + chunked finalize + early warmup,
    and hot-keypress lazy CLI startup."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = os.path.join(self.tmp.name, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as fh:
            self._repo_toml = fh.read()
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            fh.write(self._repo_toml)
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        self._patches = [
            mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}),
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _load_voice_server_mod():
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "fogg_voice_server_eff_test",
            os.path.join(HERE, "voice", "server.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_status_snapshot_single_hyprctl_batched_systemctl_light_cache_and_barge_in(self):
        import subprocess
        cfg = fogg.load_config()
        cmds = []

        def fake_run(argv, *a, **kw):
            cmds.append(list(argv))
            if argv[:2] == ["hyprctl", "binds"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([
                    {"modmask": 64, "key": "F8", "dispatcher": "exec", "arg": "fogg down"},
                    {"modmask": 64, "key": "F9", "dispatcher": "exec", "arg": "fogg dictate down"},
                ]), stderr="")
            if argv[:3] == ["systemctl", "--user", "is-active"]:
                units = argv[3:]
                return subprocess.CompletedProcess(argv, 0, stdout="\n".join("active" for _ in units) + "\n", stderr="")
            if argv and argv[0] == "pactl":
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "stt_health", return_value={"status": "ok", "ready": True, "loaded": True, "state": "ready"}), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True, "loaded": True, "status": "ready", "backend": "kokoro-onnx"}):
            snap_full = fogg.status_snapshot(cfg, light=False)

        hypr_calls = [c for c in cmds if c[:2] == ["hyprctl", "binds"]]
        sys_calls = [c for c in cmds if c[:3] == ["systemctl", "--user", "is-active"]]
        self.assertEqual(len(hypr_calls), 1, f"expected 1 hyprctl call, got {hypr_calls}")
        self.assertEqual(len(sys_calls), 1, f"expected 1 batched systemctl call, got {sys_calls}")
        self.assertGreaterEqual(len(sys_calls[0]), 6)  # batched STT + WAKE + VOICE + VOICE_INSTALL
        self.assertEqual(snap_full["voice_backend"], "auto")
        self.assertTrue(os.path.isfile(os.path.join(self.run_dir, "status_cache.json")))

        # Second call with light=True hits status_cache.json with 0 hyprctl calls and 1 batched systemctl call.
        cmds.clear()
        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "stt_health", return_value={"status": "ok", "ready": True, "loaded": True, "state": "ready"}), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True, "loaded": True, "status": "ready", "backend": "kokoro-onnx"}):
            snap_light = fogg.status_snapshot(cfg, light=True)
        self.assertEqual([c for c in cmds if c[:2] == ["hyprctl", "binds"]], [])
        self.assertEqual(len([c for c in cmds if c[:3] == ["systemctl", "--user", "is-active"]]), 1)
        self.assertEqual(snap_light["activation_key"], snap_full["activation_key"])
        self.assertEqual(snap_light["dictation_key"], snap_full["dictation_key"])

        # Editing config.toml invalidates the light cache cleanly.
        fogg.update_config({("speech", "fast_path"): False})
        cfg2 = fogg.load_config()
        cmds.clear()
        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "stt_health", return_value={"status": "ok", "ready": True, "loaded": True, "state": "ready"}), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True, "loaded": True, "status": "ready", "backend": "kokoro-onnx"}):
            fogg.status_snapshot(cfg2, light=True)
        self.assertEqual(len([c for c in cmds if c[:2] == ["hyprctl", "binds"]]), 1)

        # barge_in_status_info skips pactl subprocesses completely when explicitly True or False.
        with mock.patch("subprocess.run", side_effect=AssertionError("pactl should not be invoked")):
            on_info = fogg.barge_in_status_info({"wake": {"barge_in": True}})
            off_info = fogg.barge_in_status_info({"wake": {"barge_in": False}})
        self.assertEqual((on_info["mode"], on_info["active"]), ("on", True))
        self.assertEqual((off_info["mode"], off_info["active"]), ("off", False))

    def test_service_qml_event_driven_no_15s_idle_poll(self):
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov_qml = fh.read()

        self.assertIn("signal statusChanged()", ov_qml)
        self.assertIn('m.state === "status_changed"', ov_qml)
        self.assertIn("onStatusChanged:", svc_qml)
        self.assertIn("needsFastPoll", svc_qml)
        self.assertIn("idleFallbackTimer", svc_qml)
        self.assertIn("300000", svc_qml)
        self.assertIn("--light", svc_qml)
        self.assertNotIn("interval: 15000", svc_qml)
        self.assertIn("refreshStatus(true)", bar_qml)

    def test_kokoro_onnx_engine_contract_and_hf_offline_preload(self):
        import importlib.util
        import subprocess
        import sys

        vs_mod = self._load_voice_server_mod()

        # resolve_voice_backend honors explicit onnx/pytorch and auto fallback.
        with mock.patch.object(importlib.util, "find_spec", return_value=object()):
            self.assertEqual(vs_mod.resolve_voice_backend("auto"), "onnx")
            self.assertEqual(vs_mod.resolve_voice_backend("onnx"), "onnx")
            self.assertEqual(vs_mod.resolve_voice_backend("pytorch"), "pytorch")
            self.assertEqual(vs_mod.resolve_voice_backend("kokoro"), "pytorch")
        with mock.patch.object(importlib.util, "find_spec", return_value=None):
            self.assertEqual(vs_mod.resolve_voice_backend("auto"), "pytorch")

        # _hf_model_cached detects cached snapshots so HF_HUB_OFFLINE=1 is set pre-import.
        hf_hub = os.path.join(self.tmp.name, "hf_hub")
        snap_dir = os.path.join(hf_hub, "models--hexgrad--Kokoro-82M", "snapshots", "abc123")
        os.makedirs(os.path.join(snap_dir, "voices"), exist_ok=True)
        with open(os.path.join(snap_dir, "config.json"), "w") as fh:
            fh.write("{}")
        with open(os.path.join(snap_dir, "kokoro-v1_0.pth"), "wb") as fh:
            fh.write(b"x")
        with open(os.path.join(snap_dir, "voices", "af_bella.pt"), "wb") as fh:
            fh.write(b"v")
        with mock.patch.dict(os.environ, {"HF_HUB_CACHE": hf_hub}):
            self.assertTrue(vs_mod._hf_model_cached("hexgrad/Kokoro-82M", "af_bella"))
            self.assertFalse(vs_mod._hf_model_cached("hexgrad/Kokoro-82M", "am_missing"))

        # _split_onnx_chunks splits multi-sentence text cleanly for low TTFA streaming.
        chunks = vs_mod._split_onnx_chunks("First sentence! Second sentence? Third one.")
        self.assertEqual(chunks, ["First sentence!", "Second sentence?", "Third one."])

        # KokoroOnnxVoiceEngine matches the KokoroVoiceEngine streaming/health/cancel contract.
        py = os.path.expanduser("~/.local/share/fogg/voice-venv/bin/python")
        if not os.path.exists(py):
            py = sys.executable
        if subprocess.run([py, "-c", "import numpy"], capture_output=True).returncode == 0:
            script = f"""
import importlib.util, os, sys, tempfile, types, numpy as np
spec = importlib.util.spec_from_file_location("vs_onnx_test", {os.path.join(HERE, "voice", "server.py")!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

sr = 24000
t = np.arange(int(sr * 0.12), dtype=np.float32) / sr
tone = (0.3 * np.sin(2.0 * np.pi * 330.0 * t)).astype(np.float32)
calls = []

class FakeKokoro:
    def __init__(self, sess, voices_path):
        self.sess = sess
        self.voices_path = voices_path
    @classmethod
    def from_session(cls, sess, voices_path, espeak_config=None):
        return cls(sess, voices_path)
    def get_voices(self):
        return ["af_bella", "af_heart", "bf_emma"]
    def get_voice_style(self, name):
        return np.ones((4,), dtype=np.float32) * (1.0 if name == "af_bella" else 3.0)
    def create(self, text, voice=None, speed=1.0, lang="en-us", trim=False):
        calls.append((text, type(voice).__name__, speed, lang, trim))
        return tone, sr

class FakeEspeakConfig:
    def __init__(self, **kw):
        self.kw = kw

class FakeSessionOptions:
    pass

class FakeGraphOpt:
    ORT_ENABLE_ALL = 99

fake_ort = types.ModuleType("onnxruntime")
fake_ort.SessionOptions = FakeSessionOptions
fake_ort.GraphOptimizationLevel = FakeGraphOpt
fake_ort.InferenceSession = lambda mp, sess_options=None, providers=None: (mp, providers)
sys.modules["onnxruntime"] = fake_ort

fake_ko = types.ModuleType("kokoro_onnx")
fake_ko.Kokoro = FakeKokoro
fake_ko.EspeakConfig = FakeEspeakConfig
sys.modules["kokoro_onnx"] = fake_ko

with tempfile.TemporaryDirectory() as td:
    mp = os.path.join(td, "kokoro-v1.0.int8.onnx")
    vp = os.path.join(td, "voices-v1.0.bin")
    open(mp, "wb").write(b"m")
    open(vp, "wb").write(b"v")
    eng = mod.KokoroOnnxVoiceEngine(onnx_dir=td, speaker="af_bella", speed=1.15, trim_silence=False, warmup=False)
    eng.load()
    assert eng.ready.is_set()
    h = eng.health()
    assert h["backend"] == "kokoro-onnx"
    assert h["model_type"] == "kokoro-onnx"
    assert h["native_speed"] is True
    assert set(h.keys()) == {{
        "ready", "status", "error", "backend", "native_speed", "model",
        "model_type", "speaker", "language", "sample_rate", "speed",
        "trim_silence", "max_pause_ms",
    }}
    out1 = list(eng.stream_pcm("Hello world. Second part.", speaker="bf_emma", speed=1.25))
    assert out1 and sum(len(b) for b, _ in out1) == len(tone) * 2 * 2
    assert calls[0][3] == "en-gb" and calls[0][2] == 1.25
    # Blended voice passes averaged ndarray style.
    calls.clear()
    out2 = list(eng.stream_pcm("Blended.", speaker="af_bella,af_heart"))
    assert out2 and calls[0][1] == "ndarray"
    # cancel_active works cleanly without error.
    eng.cancel_active()
"""
            r = subprocess.run([py, "-c", script], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_voice_backend_setting_voice_route_ui_and_migration(self):
        from ui import settings as ui_settings

        # Settings UI exposes Auto / ONNX / PyTorch choices.
        vals = [v for _, v in ui_settings.VOICE_BACKENDS]
        self.assertEqual(vals, ["auto", "onnx", "pytorch"])

        # Voice route switches backend and validates aliases.
        cfg = fogg.load_config()
        with mock.patch.object(fogg, "_svc_active", return_value=False):
            r_dry = fogg.voice_run(cfg, backend="onnx", dry=True)
            self.assertIn("ONNX", r_dry["label"])
            self.assertEqual(fogg.voice_settings(fogg.load_config())["backend"], "auto")

            r_onnx = fogg.voice_run(cfg, backend="onnx")
            self.assertIn("ONNX", r_onnx["label"])
            self.assertEqual(fogg.voice_settings(fogg.load_config())["backend"], "onnx")

            r_pt = fogg.voice_run(fogg.load_config(), backend="kokoro")
            self.assertIn("PyTorch", r_pt["label"])
            self.assertEqual(fogg.voice_settings(fogg.load_config())["backend"], "pytorch")

            r_auto = fogg.voice_run(fogg.load_config(), backend="auto")
            self.assertIn("auto", r_auto["label"].lower())
            self.assertEqual(fogg.voice_settings(fogg.load_config())["backend"], "auto")

        # sync_config_defaults migrates an older config lacking voice.backend & voice.args.backend.
        old_cfg = self._repo_toml.replace('backend = "auto"\n', "").replace('backend = "auto | onnx | pytorch"\n', "")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            fh.write(old_cfg)
        fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), self.cfg_path)
        migrated = fogg.load_config()
        self.assertEqual(migrated["voice"]["backend"], "auto")
        voice_rt = fogg.routes_of(migrated)["voice"]
        self.assertIn("backend", voice_rt.get("args", {}))

    def test_local_fast_path_matches_guards_voice_route_and_migration(self):
        cfg = fogg.load_config()
        routes = fogg.routes_of(cfg)

        # Positive matches (unambiguous short commands).
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "pause"), [("media", {"action": "play_pause"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "Play"), [("media", {"action": "play_pause"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "next track!"), [("media", {"action": "next"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "previous track"), [("media", {"action": "previous"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "volume up"), [("volume", {"change": "up"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "quieter"), [("volume", {"change": "down"})])
        # Bare "mute" is ALWAYS system speaker volume, whereas "mute fogg" is Fogg's voice!
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "mute"), [("volume", {"change": "mute"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "mute fogg"), [("voice", {"state": "off"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "unmute fogg"), [("voice", {"state": "on"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "workspace 4"), [("workspace", {"number": "4"})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "go to workspace three"), [("workspace", {"number": "3"})])
        # "cancel" / "never mind" respect running tasks.
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "never mind", has_running_tasks=False), [("ignore", {})])
        self.assertEqual(fogg.match_local_fast_path(cfg, routes, "cancel", has_running_tasks=True), [("task", {"op": "cancel"})])

        # Stage 1 status query & safe 2-clause chaining now intentionally fast-path.
        self.assertEqual(
            fogg.match_local_fast_path(cfg, routes, "what is the volume"),
            [("local_query", {"kind": "system_status", "target": "volume"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(cfg, routes, "volume up then skip"),
            [("volume", {"change": "up"}), ("media", {"action": "next"})],
        )

        # Strict guardrails: open questions, unsafe chains, long utterances, or disabled flag MUST return None.
        for phrase in (
            "pause?",
            "what is the volume of a sphere",
            "why did it pause",
            "how do I mute",
            "lock screen and mute",
            "mute and write a haiku",
            "please go to workspace number one right now please",
            "workspace 11",
        ):
            self.assertIsNone(fogg.match_local_fast_path(cfg, routes, phrase), f"should not fast-path: {phrase!r}")

        disabled_cfg = {**cfg, "speech": {**cfg.get("speech", {}), "fast_path": False}}
        self.assertIsNone(fogg.match_local_fast_path(disabled_cfg, routes, "pause"))

        # decide() short-circuits with fast_path=True, model_ms=0, closes prewarmed brain, and skips LLM.
        fake_brain = mock.MagicMock()
        with mock.patch.object(fogg, "model_client", side_effect=AssertionError("LLM must not be called")):
            calls, facts = fogg.decide(cfg, routes, "pause", {}, brain=fake_brain)
        self.assertEqual(calls, [("media", {"action": "play_pause"})])
        self.assertTrue(facts["fast_path"])
        self.assertEqual(facts["model_ms"], 0)
        fake_brain.close.assert_called_once()

        # Voice command `fast_path` toggles [speech] fast_path and Settings UI exposes it.
        r_off = fogg.fast_path_run(cfg, state="off")
        self.assertIn("disabled", r_off["label"].lower())
        self.assertFalse(fogg.speech_settings(fogg.load_config())["fast_path"])
        r_on = fogg.fast_path_run(fogg.load_config(), state="on")
        self.assertIn("enabled", r_on["label"].lower())
        self.assertTrue(fogg.speech_settings(fogg.load_config())["fast_path"])
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertIn('"fast_path"', settings_src)
        self.assertIn("Local Command Fast-Path", settings_src)

        # sync_config_defaults migrates missing fast_path setting and route.
        old_cfg = self._repo_toml.replace("fast_path = true\n", "")
        cut = old_cfg.find('\n[[route]]\nname = "fast_path"')
        self.assertGreater(cut, 0)
        end = old_cfg.find("\n[[route]]", cut + 10)
        old_cfg = old_cfg[:cut] + (old_cfg[end:] if end > 0 else "")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            fh.write(old_cfg)
        fogg.sync_config_defaults(os.path.join(HERE, "config.toml"), self.cfg_path)
        migrated = fogg.load_config()
        self.assertTrue(migrated["speech"]["fast_path"])
        self.assertIn("fast_path", fogg.routes_of(migrated))

    def test_slim_router_prompt_model_split_warm_router_and_http_pool(self):
        import http.server
        import providers as prov

        cfg = fogg.load_config()
        routes = fogg.routes_of(cfg)
        prompt = fogg.instructions(cfg, routes)
        # KISS grouped router prompt stays compact (<4,500 chars) while covering every capability.
        self.assertLess(len(prompt), 4500, f"router prompt regressed in size: {len(prompt)} chars")
        for rname in ("answer", "type", "open", "media", "window", "desktop", "vision", "clipboard", "web_answer", "remind", "logs", "fogg", "task", "harness", "ignore"):
            self.assertIn(f"- {rname}", prompt)
        for rule in fogg.CORE_BEHAVIOR_RULES:
            self.assertIn(rule, prompt)

        # model_run target=router vs target=harness keeps router and harness models independent.
        with mock.patch.object(fogg, "provider_key_status", return_value={"needs_key": False, "configured": True, "source": "cli"}):
            r_rt = fogg.model_run(cfg, op="set", provider="claude", model="sonnet", target="router")
            self.assertIn("sonnet", r_rt["label"])
            c1 = fogg.load_config()
            self.assertEqual(c1["model"]["claude"]["model"], "sonnet")
            self.assertEqual(c1["harness"].get("model", ""), "")

            r_hr = fogg.model_run(c1, op="set", provider="claude", model="opus", target="harness")
            self.assertIn("agent tasks", r_hr["label"].lower())
            c2 = fogg.load_config()
            self.assertEqual(c2["model"]["claude"]["model"], "sonnet")
            self.assertEqual(c2["harness"]["model"], "opus")

            r_both = fogg.model_run(c2, op="set", provider="claude", model="haiku", target="both")
            self.assertIn("haiku", r_both["label"])
            c3 = fogg.load_config()
            self.assertEqual(c3["model"]["claude"]["model"], "haiku")
            self.assertEqual(fogg.harness_settings(c3)["model"], "haiku")

        # ClaudeRouterPool reuses a warm unused standby on matching key and discards on prompt change.
        created = []

        class _FakeClaude:
            def __init__(self, _cfg, system_prompt=None):
                self.system_prompt = system_prompt
                self.asked = False
                self.closed = False
                self.proc = mock.MagicMock()
                self.proc.poll.return_value = None
                created.append(self)

            def close(self):
                self.closed = True

        pool = fogg.ClaudeRouterPool(idle_s=30.0)
        try:
            with mock.patch.object(fogg, "Claude", _FakeClaude), \
                 mock.patch.object(fogg, "_ORIG_CLAUDE_CLS", _FakeClaude):
                pool.warm(cfg, "sys-prompt-A")
                self.assertEqual(len(created), 1)
                b1 = pool.acquire(cfg, "sys-prompt-A")
                self.assertIs(b1, created[0])
                # Pool is now empty; warming again and acquiring with different prompt replaces & closes stale.
                pool.warm(cfg, "sys-prompt-A")
                self.assertEqual(len(created), 2)
                b2 = pool.acquire(cfg, "sys-prompt-B")
                self.assertTrue(created[1].closed)
                self.assertIs(b2, created[2])
        finally:
            pool.close()

        # _HTTPKeepAlivePool reuses a keep-alive TCP connection across requests on the same host.
        conns_seen = set()
        req_count = [0]

        class _KeepAliveHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                return

            def do_POST(self):
                req_count[0] += 1
                conns_seen.add(self.client_address)
                ln = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(ln)
                body = json.dumps({"n": req_count[0]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        hp = prov._HTTPKeepAlivePool(idle_s=30.0)
        try:
            import urllib.request
            url = f"http://127.0.0.1:{port}/v1/test"
            with hp.open(urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST"), timeout=5) as resp1:
                r1 = json.loads(resp1.read().decode())
            with hp.open(urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST"), timeout=5) as resp2:
                r2 = json.loads(resp2.read().decode())
            self.assertEqual((r1["n"], r2["n"]), (1, 2))
            self.assertEqual(len(conns_seen), 1, f"expected keep-alive reuse on 1 socket, got {conns_seen}")
        finally:
            hp.close_all()
            srv.shutdown()
            srv.server_close()

    def test_whisper_silence_skip_chunked_finalize_early_warmup_and_q5_tier(self):
        import http.server
        import struct

        # 1. recommended_stt_model prefers q5_0 on high-VRAM GPU (~1 GB vs ~2 GB VRAM).
        with mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=12288):
            fname, approx_mb = fogg.recommended_stt_model(gpu=True)
        self.assertEqual(fname, "ggml-large-v3-turbo-q5_0.bin")
        self.assertLessEqual(approx_mb, 600)

        # 2. _split_pcm_chunks splits >30s audio cleanly at silence valleys without dropping bytes.
        bps = fogg.RATE * 2
        loud_blk = struct.pack("<h", 8000) * (fogg.RATE * 20)
        quiet_blk = b"\x00\x00" * (fogg.RATE * 2)
        long_pcm = loud_blk + quiet_blk + loud_blk  # 42 seconds
        chunks = fogg._split_pcm_chunks(long_pcm)
        self.assertEqual(len(chunks), 2)
        self.assertEqual(b"".join(chunks), long_pcm)
        self.assertTrue(all(len(c) <= int(bps * 28.0) for c in chunks))

        # 3. LiveSubtitles skips /inference during silence and runs finalize() over chunked >30s audio.
        class _ChunkedPipeProc:
            def __init__(self, payloads):
                self._it = iter(payloads)
                self._done = False
                self.stdout = self

            def read(self, _n):
                try:
                    return next(self._it)
                except StopIteration:
                    self._done = True
                    return b""

            def poll(self):
                return 0 if self._done else None

            def terminate(self):
                self._done = True

            def wait(self, timeout=None):
                self._done = True
                return 0

            def kill(self):
                self._done = True

        cfg = fogg.load_config()
        sess = "sil-skip-1"
        fogg.write("recording", sess)
        silent_pcm = b"\x00\x00" * (fogg.RATE // 2)  # 500ms pure silence
        infer_calls = []
        with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "_endpoint_supports_streaming", return_value=False), \
             mock.patch.object(fogg, "best_mic_device", return_value="@DEFAULT_SOURCE@"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch("subprocess.Popen", return_value=_ChunkedPipeProc([silent_pcm])), \
             mock.patch.object(fogg, "whisper_infer_url", side_effect=lambda *a, **kw: (infer_calls.append(len(a[1])), "")[1]):
            live = fogg.LiveSubtitles(cfg, sess, emit_partials=False)
            self.assertTrue(live.start())
            time.sleep(0.35)
            self.assertEqual(infer_calls, [], "pure silence must trigger 0 live /inference calls")
            live.finalize()

        # 4. _fire_warmup_socket / prewarm_endpoint_now sends POST /warmup over loopback with 0 subprocesses.
        warmed = threading.Event()

        class _WarmHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                return

            def do_POST(self):
                if self.path == "/warmup":
                    warmed.set()
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b"{}")
                except (BrokenPipeError, ConnectionResetError):
                    pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _WarmHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        try:
            with mock.patch("subprocess.Popen", side_effect=AssertionError("no subprocess")), \
                 mock.patch("subprocess.run", side_effect=AssertionError("no subprocess")):
                ok = fogg.prewarm_endpoint_now(f"http://127.0.0.1:{port}/inference")
            self.assertTrue(ok)
            self.assertTrue(warmed.wait(timeout=2.0))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_hot_keypress_lazy_loading_and_config_without_routes(self):
        import socket
        import subprocess
        import sys

        # 1. _fogg_is_hot_keypress classifies hot keypress subcommands cleanly.
        for argv in (["down"], ["up"], ["toggle"], ["cancel"], ["dictate", "down"], ["dictate", "up"], ["dictate", "toggle"], ["_dictate_worker", "1"], ["_worker", "1"]):
            self.assertTrue(fogg._fogg_is_hot_keypress(argv), argv)
        for argv in ([], ["status"], ["status", "--json"], ["settings"], ["dictate", "status"]):
            self.assertFalse(fogg._fogg_is_hot_keypress(argv), argv)

        # 2. load_config(include_routes=False) omits routes while keeping all settings intact.
        cfg_light = fogg.load_config(include_routes=False)
        self.assertEqual(cfg_light.get("route", []), [])
        self.assertIn("speech", cfg_light)
        self.assertIn("voice", cfg_light)
        self.assertEqual(len(fogg.routes_of(fogg.load_config(include_routes=True))), 48)

        # 3. Importing `fogg` as a module loads all _FOGG_PARTS.
        self.assertEqual(set(fogg._FOGG_LOADED_PARTS), set(fogg._FOGG_PARTS))

        # 4. Hot CLI keypresses (`up`, `cancel`, `dictate up`, `down`) run cleanly via subprocess without loading cold parts.
        ov_sock = os.path.join(self.run_dir, "overlay.sock")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(ov_sock)
        sock.listen(8)

        def _ov_drain():
            while True:
                try:
                    conn, _ = sock.accept()
                    conn.recv(4096)
                    conn.close()
                except OSError:
                    break

        threading.Thread(target=_ov_drain, daemon=True).start()
        env = dict(os.environ, FOGG_CONFIG=self.cfg_path, FOGG_RUN=self.run_dir, FOGG_STATE=self.state_dir)
        try:
            for args in (["up"], ["cancel"], ["dictate", "up"]):
                p = subprocess.run([os.path.join(HERE, "fogg"), *args], env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(p.returncode, 0, f"{args} failed: {p.stderr}")
                self.assertEqual(p.stderr.strip(), "", f"{args} stderr: {p.stderr}")
            check_code = (
                f"import sys\n"
                f"p = {os.path.join(HERE, 'fogg')!r}\n"
                f"sys.argv = [p, 'up']\n"
                f"ns = {{'__file__': p, '__name__': '__main__'}}\n"
                f"try:\n"
                f"    exec(compile(open(p).read(), p, 'exec'), ns)\n"
                f"except SystemExit as e:\n"
                f"    assert e.code == 0, e.code\n"
                f"loaded = set(ns['_FOGG_LOADED_PARTS'])\n"
                f"assert 'skills.py' not in loaded and 'evolve_logs.py' not in loaded and 'harness_cli.py' not in loaded, loaded\n"
            )
            p2 = subprocess.run([sys.executable, "-c", check_code], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(p2.returncode, 0, p2.stderr or p2.stdout)
        finally:
            sock.close()

    def test_repetition_loop_detection_sanitization_and_live_guard(self):
        # Pure single-word and multi-word Whisper repetition loops are detected & wiped.
        bit_loop = " ".join(["bit"] * 40)
        as_loop = ", ".join(["as"] * 40)
        phrase_loop = " ".join(["I'm not sure."] * 40)
        for bad in (bit_loop, as_loop, phrase_loop):
            self.assertTrue(fogg.has_stt_repetition_loop(bad))
            self.assertEqual(fogg.sanitize_stt_repetition(bad), "")
            self.assertTrue(fogg.is_whisper_hallucination(bad))

        # Legitimate repeated words in normal speech stay untouched.
        for ok in ("no no no", "wait wait wait", "really really good", "test test 1 2 3"):
            self.assertFalse(fogg.has_stt_repetition_loop(ok))
            self.assertEqual(fogg.sanitize_stt_repetition(ok), ok)

        # Valid prefix followed by a runaway tail loop preserves the real prefix.
        self.assertEqual(
            fogg.sanitize_stt_repetition(
                "What is happening now I'm not sure I'm not sure I'm not sure I'm not sure"
            ),
            "What is happening now",
        )
        self.assertEqual(
            fogg.sanitize_stt_repetition("I need a little bit bit bit bit bit bit"),
            "I need a little bit",
        )

        # LiveSubtitles._infer_loop never overwrites good partials with a repetition loop,
        # and finalize() retries a looping chunk at higher temperature.
        cfg = {"subtitles": {"enabled": True, "min_audio_ms": 100, "interval_ms": 50}}
        live = fogg.LiveSubtitles(cfg, "rep-sess", emit_partials=False)
        live._endpoint = "http://127.0.0.1:8179/inference"
        live._pcm.extend(b"\x01\x20" * 16000)
        live._total_bytes = len(live._pcm)
        live._last_speech_total = live._total_bytes
        live._last_inferred_total = live._total_bytes
        live.last_text = "I'm not sure I'm not sure I'm not sure I'm not sure"

        calls = []

        def fake_infer(url, pcm, hint="", timeout=4.0, pad_s=0.15, language="en",
                       temperature=0.0, temperature_inc=0.2):
            calls.append((temperature, temperature_inc))
            if temperature == 0.0:
                return bit_loop
            return "Sometimes there is a weird bug when dictating"

        with mock.patch.object(fogg, "whisper_infer_url", side_effect=fake_infer):
            final = live.finalize()
        self.assertEqual(final, "Sometimes there is a weird bug when dictating")
        self.assertEqual(calls, [(0.0, 0.2), (0.4, 0.2)])


class TestTextboxInjectionAndOmarchyCompat(unittest.TestCase):
    """Offline tests for Phase 2 textbox-injection latency & Omarchy compatibility optimizations."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.runtime_dir = os.path.join(self.tmp.name, "runtime")
        self.run_dir = os.path.join(self.runtime_dir, "fogg")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        for d in (self.run_dir, self.state_dir, self.cfg_dir):
            os.makedirs(d, mode=0o700, exist_ok=True)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.log_path = os.path.join(self.state_dir, "log.jsonl")
        self.patcher = mock.patch.multiple(
            fogg,
            RUNTIME=self.runtime_dir,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
        )
        self.patcher.start()
        fogg._DICTATION_MOD_CACHE.update(sig=None, ts=0.0, val=None)

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_key_released_toggle_fix_non_modifier_skip_and_short_grace(self):
        cfg = {"dictation": {"enabled": True, "output": "type", "trailing": ""},
               "keys": {"tap_ms": 250, "double_ms": 400}}
        # 1. cmd_dictate_toggle pairs dictate_up_at = dictate_down_at so key_released() never stalls 1.5s.
        with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x1", "class": "foot"}), \
             mock.patch.object(fogg, "spawn"), \
             mock.patch.object(fogg, "cue"):
            self.assertEqual(fogg.cmd_dictate_toggle(cfg), 0)
        self.assertGreater(fogg.read_ms("dictate_down_at"), 0)
        self.assertEqual(fogg.read_ms("dictate_up_at"), fogg.read_ms("dictate_down_at"))

        t0 = time.monotonic()
        fogg.key_released()
        self.assertLess(time.monotonic() - t0, 0.15)

        # 2. cmd_toggle also pairs up_at = down_at (zero 1.5s hang on toggle).
        fogg.remove("recording")
        fogg.remove("rec_kind")
        with mock.patch.object(fogg, "start_recording"), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "audio_hold"):
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
        self.assertEqual(fogg.read_ms("up_at"), fogg.read_ms("down_at"))

        # 3. Non-modifier key skips key_released() sleep even if a timestamp looks held.
        now = fogg.now_ms()
        fogg.write("dictate_down_at", now)
        fogg.write("dictate_up_at", now - 500)
        t1 = time.monotonic()
        fogg.key_released(key_is_modifier=False)
        self.assertLess(time.monotonic() - t1, 0.02)

    def test_direct_hyprland_unix_socket_ipc_and_cli_fallback(self):
        short_tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="fg-")
        self.addCleanup(short_tmp.cleanup)
        sig = "s1"
        hdir = os.path.join(short_tmp.name, "hypr", sig)
        os.makedirs(hdir, mode=0o700, exist_ok=True)
        hsock = os.path.join(hdir, ".socket.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(hsock)
        srv.listen(8)
        seen = []
        stop = threading.Event()

        def _serve():
            srv.settimeout(0.05)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    req = conn.recv(4096).decode("utf-8", "replace")
                    seen.append(req)
                    if req == "j/activewindow":
                        conn.sendall(json.dumps({
                            "address": "0x777",
                            "class": "com.mitchellh.ghostty",
                            "title": "zsh",
                            "xwayland": False,
                            "tags": ["terminal*"],
                        }).encode("utf-8"))
                    else:
                        conn.sendall(b"ok")
                finally:
                    conn.close()

        th = threading.Thread(target=_serve, daemon=True)
        th.start()
        env_sock = dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE=sig)
        env_sock.pop("FOGG_NO_HYPR_SOCKET", None)
        try:
            with mock.patch.object(fogg, "RUNTIME", short_tmp.name), \
                 mock.patch.dict(os.environ, env_sock, clear=True), \
                 mock.patch("subprocess.run", side_effect=AssertionError("hyprctl CLI must not run when socket exists")):
                win = fogg.focused_window()
                self.assertEqual(win["address"], "0x777")
                self.assertEqual(win["tags"], ["terminal*"])
                self.assertTrue(fogg._is_terminal_window(win))
                self.assertTrue(fogg._hypr_eval("return 1"))
                self.assertTrue(fogg._hypr_dispatch_cmd("o.universal_paste"))
            self.assertEqual(seen, ["j/activewindow", "eval return 1", "dispatch o.universal_paste"])
        finally:
            stop.set()
            srv.close()
            th.join(timeout=1.0)

        # When socket does not exist, transparently falls back to hyprctl CLI.
        cli_calls = []
        def _fake_cli(argv, **_kw):
            cli_calls.append(list(argv))
            return mock.MagicMock(returncode=0, stdout='{"address":"0x888"}', stderr="")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "missing-sig"}, clear=False), \
             mock.patch("subprocess.run", side_effect=_fake_cli):
            self.assertEqual(fogg._hypr_json("activewindow", {})["address"], "0x888")
        self.assertEqual(cli_calls, [["hyprctl", "activewindow", "-j"]])

    def test_persistent_wayland_vk_reuses_keymap_orders_letters_first_and_uses_f24(self):
        import struct
        # 1. Letters precede digits (2..11) in _SAFE_EVDEV_KEYCODES and clear-mods uses neutral F24 (not Shift_L).
        self.assertNotIn("Shift_L", fogg._CLEAR_CLIENT_MODS_LUA)
        self.assertIn("F24", fogg._CLEAR_CLIENT_MODS_LUA)
        digit_codes = set(range(2, 12))
        self.assertTrue(digit_codes.isdisjoint(set(fogg._SAFE_EVDEV_KEYCODES[:26])))

        # 2. Terminal windows cap max_backspaces conservatively (<=32), browsers allow 160.
        self.assertLessEqual(fogg.LiveCursorTyper({}, {"class": "foot", "tags": ["terminal*"]}, key_is_modifier=False).max_backspaces, 32)
        self.assertEqual(fogg.LiveCursorTyper({}, {"class": "chromium"}, key_is_modifier=False).max_backspaces, 160)

        # 3. Persistent _WaylandVirtualKeyboard uses 1 socket + 1 preloaded ASCII keymap across 3 deltas.
        wl_path = os.path.join(self.run_dir, "wayland-persist")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(wl_path)
        srv.listen(4)
        stats = {"conns": 0, "keymaps": 0, "keys": 0, "destroyed": 0, "modifiers": 0}

        def _pack_str(s):
            b = s.encode("utf-8") + b"\x00"
            return struct.pack("<I", len(b)) + b + (b"\x00" * ((-len(b)) % 4))

        def _wl_msg(obj, op, payload=b""):
            return struct.pack("<II", obj, ((8 + len(payload)) << 16) | op) + payload

        def _serve():
            conn, _ = srv.accept()
            stats["conns"] += 1
            conn.settimeout(2.0)
            buf = bytearray()
            reg_id = vkm_id = vk_id = None
            try:
                while True:
                    data, anc, _flags, _addr = conn.recvmsg(4096, socket.CMSG_SPACE(16))
                    for c_lvl, c_type, c_data in anc:
                        if c_lvl == socket.SOL_SOCKET and c_type == socket.SCM_RIGHTS:
                            fds = array.array("i")
                            fds.frombytes(c_data[: (len(c_data) // fds.itemsize) * fds.itemsize])
                            for fd in fds:
                                os.close(fd)
                            stats["keymaps"] += 1
                    if not data:
                        break
                    buf.extend(data)
                    while len(buf) >= 8:
                        obj, size_op = struct.unpack_from("<II", buf, 0)
                        size, op = size_op >> 16, size_op & 0xFFFF
                        if len(buf) < size:
                            break
                        body = bytes(buf[8:size])
                        del buf[:size]
                        if obj == 1 and op == 1:
                            reg_id = struct.unpack_from("<I", body, 0)[0]
                            conn.sendall(
                                _wl_msg(reg_id, 0, struct.pack("<I", 1) + _pack_str("wl_seat") + struct.pack("<I", 5))
                                + _wl_msg(reg_id, 0, struct.pack("<I", 2) + _pack_str("zwp_virtual_keyboard_manager_v1") + struct.pack("<I", 1))
                            )
                        elif obj == 1 and op == 0:
                            cb_id = struct.unpack_from("<I", body, 0)[0]
                            conn.sendall(_wl_msg(cb_id, 0, struct.pack("<I", 1)))
                        elif obj == reg_id and op == 0:
                            _gn, slen = struct.unpack_from("<II", body, 0)
                            iface = body[8:8 + slen - 1].decode("utf-8")
                            off = 8 + slen + ((-slen) % 4)
                            _ver, new_id = struct.unpack_from("<II", body, off)
                            if iface == "zwp_virtual_keyboard_manager_v1":
                                vkm_id = new_id
                        elif obj == vkm_id and op == 0:
                            _sid, vk_id = struct.unpack_from("<II", body, 0)
                        elif obj == vk_id and op == 1:
                            stats["keys"] += 1
                        elif obj == vk_id and op == 2:
                            stats["modifiers"] += 1
                        elif obj == vk_id and op == 3:
                            stats["destroyed"] += 1
            finally:
                conn.close()
                srv.close()

        th = threading.Thread(target=_serve, daemon=True)
        th.start()
        env = dict(os.environ)
        env.pop("FOGG_NO_WAYLAND_VK", None)
        env["WAYLAND_DISPLAY"] = wl_path
        now = fogg.now_ms()
        fogg.write("dictate_down_at", now)
        fogg.write("dictate_up_at", now - 500)
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(fogg, "_clear_client_modifiers", return_value=True) as m_clear, \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0xabc", "xwayland": False}):
            typer = fogg.LiveCursorTyper({"typing": {"delay_ms": 0}}, {"address": "0xabc", "xwayland": False}, key_is_modifier=True)
            self.assertTrue(typer.feed("hello world"))
            self.assertTrue(typer.feed("hello world from"))
            self.assertTrue(typer.feed("hello world from omarchy", settled=True))
            # Short-circuit finalize when already identical: 0 key_released / 0 extra keystrokes!
            with mock.patch.object(fogg, "key_released", side_effect=AssertionError("must short-circuit")):
                self.assertEqual(typer.finalize("hello world from omarchy"), "hello world from omarchy")
            typer.close()
        th.join(timeout=2.0)

        self.assertEqual(stats["conns"], 1)
        self.assertEqual(stats["keymaps"], 1, "All 3 ASCII deltas must reuse the single preloaded keymap")
        self.assertEqual(stats["keys"], len("hello world from omarchy") * 2)
        self.assertEqual(stats["modifiers"], 0)
        self.assertEqual(stats["destroyed"], 1)
        # Client modifiers cleared ONCE per held session, not on every delta.
        m_clear.assert_called_once()

    def test_wayland_vk_rotates_write_once_for_hyprland_ime_and_multibatch_unicode(self):
        """Regression test for Hyprland CInputMethodKeyboardGrabV2::sendKeyboardData caching.

        Hyprland 0.57+ caches `m_lastKeyboard` by `IKeyboard` pointer on the IME grab
        (`fcitx5`) and skips re-sending `keymap` when a second keymap is uploaded on the
        same `zwp_virtual_keyboard_v1` resource. Rotating to a fresh virtual keyboard
        (create + keymap BEFORE destroying the old one) guarantees both `fcitx5` IME
        clients (T3 Code/Chromium/Electron/GTK/Qt) and direct `wl_keyboard` clients
        (Ghostty/Foot/Alacritty) always decode every ASCII, digit, symbol, and Unicode
        character cleanly with zero keymap desync.
        """
        import ctypes
        import ctypes.util
        import re
        import struct

        # 1. Defensive keymap invariants: exact 47-slot preload, deduplication, control filtering.
        non_fixed_common = [c for c in fogg._COMMON_VK_ASCII if c not in fogg._FIXED_EVDEV_KEYCODES]
        self.assertEqual(len(non_fixed_common), len(fogg._SAFE_EVDEV_KEYCODES))
        self.assertEqual(len(set(non_fixed_common)), len(fogg._SAFE_EVDEV_KEYCODES))
        km_dup, map_dup = fogg._build_virtual_keymap(["a", "a", "\n", "\r", "\b", "\x1b", "\x85", "\ud800", "🎉"])
        self.assertEqual(map_dup["\n"], 28)
        self.assertEqual(map_dup["\r"], 28)
        self.assertNotIn("\x1b", map_dup)
        self.assertNotIn("\x85", map_dup)
        self.assertNotIn("\ud800", map_dup)
        self.assertEqual(km_dup.decode("utf-8").count("= 36;"), 1, "Duplicate Return evdev=28 (xkb=36) must only be emitted once")
        self.assertIn(b"U1F389", km_dup)

        # Optional real libxkbcommon validation when available on the host.
        xkb_lib = None
        xkb_ctx = None
        xkb_path = ctypes.util.find_library("xkbcommon")
        if xkb_path:
            xkb_lib = ctypes.CDLL(xkb_path)
            xkb_lib.xkb_context_new.restype = ctypes.c_void_p
            xkb_lib.xkb_context_new.argtypes = [ctypes.c_int]
            xkb_lib.xkb_keymap_new_from_string.restype = ctypes.c_void_p
            xkb_lib.xkb_keymap_new_from_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
            xkb_lib.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
            xkb_ctx = xkb_lib.xkb_context_new(0)

        def _parse_xkb_keymap(raw_bytes):
            if xkb_lib and xkb_ctx:
                compiled = xkb_lib.xkb_keymap_new_from_string(xkb_ctx, raw_bytes.rstrip(b"\x00"), 1, 0)
                self.assertTrue(compiled, f"libxkbcommon rejected generated keymap:\n{raw_bytes!r}")
                xkb_lib.xkb_keymap_unref(compiled)
            text = raw_bytes.rstrip(b"\x00").decode("utf-8")
            name_to_evdev = {
                m.group(1): int(m.group(2)) - 8
                for m in re.finditer(r"<(K\d+)>\s*=\s*(\d+);", text)
            }
            evdev_to_ch = {}
            for m in re.finditer(r"key\s+<(K\d+)>\s*\{\[\s*([^\s\]]+)\s*\]\};", text):
                evdev = name_to_evdev[m.group(1)]
                sym = m.group(2)
                if sym == "BackSpace":
                    ch = "\b"
                elif sym == "space":
                    ch = " "
                elif sym == "Return":
                    ch = "\n"
                elif sym == "Tab":
                    ch = "\t"
                elif sym.startswith("U"):
                    ch = chr(int(sym[1:], 16))
                else:
                    raise AssertionError(f"Unexpected keysym {sym!r}")
                evdev_to_ch[evdev] = ch
            return evdev_to_ch

        def _pack_str(s):
            b = s.encode("utf-8") + b"\x00"
            return struct.pack("<I", len(b)) + b + (b"\x00" * ((-len(b)) % 4))

        def _wl_msg(obj, op, payload=b""):
            return struct.pack("<II", obj, ((8 + len(payload)) << 16) | op) + payload

        def _run_hyprland_ime_sim(sock_name, action_fn):
            wl_path = os.path.join(self.run_dir, sock_name)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(wl_path)
            srv.listen(4)
            state = {
                "ops": [],
                "vk_keymap_counts": {},
                "modifiers": 0,
                "keycodes": [],
                "ime_out": [],
                "wl_out": [],
                "clear_calls_at_op": [],
            }

            def _apply_key(out_buf, ch):
                if ch == "\b":
                    if out_buf:
                        out_buf.pop()
                else:
                    out_buf.append(ch)

            def _serve():
                conn, _ = srv.accept()
                conn.settimeout(3.0)
                buf = bytearray()
                fd_queue = []
                reg_id = vkm_id = None
                vk_keymaps = {}       # vk_id -> {evdev: ch}
                live_vks = []         # mirrors Hyprland m_keyboards stack
                wl_active_vk = None   # direct wl_keyboard active keyboard
                wl_keymap = {}        # direct wl_keyboard current keymap
                ime_last_vk = None    # mirrors CInputMethodKeyboardGrabV2::m_lastKeyboard
                ime_keymap = {}       # fcitx5 current keymap
                try:
                    while True:
                        data, anc, _flags, _addr = conn.recvmsg(65536, socket.CMSG_SPACE(256))
                        for c_lvl, c_type, c_data in anc:
                            if c_lvl == socket.SOL_SOCKET and c_type == socket.SCM_RIGHTS:
                                fds = array.array("i")
                                fds.frombytes(c_data[: (len(c_data) // fds.itemsize) * fds.itemsize])
                                for fd in fds:
                                    try:
                                        os.lseek(fd, 0, os.SEEK_SET)
                                        fd_queue.append(os.read(fd, 262144))
                                    finally:
                                        os.close(fd)
                        if not data:
                            break
                        buf.extend(data)
                        while len(buf) >= 8:
                            obj, size_op = struct.unpack_from("<II", buf, 0)
                            size, op = size_op >> 16, size_op & 0xFFFF
                            if len(buf) < size:
                                break
                            body = bytes(buf[8:size])
                            del buf[:size]
                            if obj == 1 and op == 1:
                                reg_id = struct.unpack_from("<I", body, 0)[0]
                                conn.sendall(
                                    _wl_msg(reg_id, 0, struct.pack("<I", 1) + _pack_str("wl_seat") + struct.pack("<I", 5))
                                    + _wl_msg(reg_id, 0, struct.pack("<I", 2) + _pack_str("zwp_virtual_keyboard_manager_v1") + struct.pack("<I", 1))
                                )
                            elif obj == 1 and op == 0:
                                cb_id = struct.unpack_from("<I", body, 0)[0]
                                conn.sendall(_wl_msg(cb_id, 0, struct.pack("<I", 1)))
                            elif obj == reg_id and op == 0:
                                _gn, slen = struct.unpack_from("<II", body, 0)
                                iface = body[8:8 + slen - 1].decode("utf-8")
                                off = 8 + slen + ((-slen) % 4)
                                _ver, new_id = struct.unpack_from("<II", body, off)
                                if iface == "zwp_virtual_keyboard_manager_v1":
                                    vkm_id = new_id
                            elif obj == vkm_id and op == 0:
                                _sid, new_vk = struct.unpack_from("<II", body, 0)
                                live_vks.append(new_vk)
                                vk_keymaps[new_vk] = {}
                                wl_active_vk = new_vk
                                wl_keymap = {}  # mirrors setupKeyboard(new_vk) default layout
                                state["ops"].append(("create", new_vk))
                            elif obj in vk_keymaps and op == 0:  # keymap
                                raw_km = fd_queue.pop(0)
                                parsed = _parse_xkb_keymap(raw_km)
                                vk_keymaps[obj] = parsed
                                state["vk_keymap_counts"][obj] = state["vk_keymap_counts"].get(obj, 0) + 1
                                # Direct wl_keyboard updates on SKeymapEvent when obj == wl_active_vk;
                                # Hyprland IME grab (`fcitx5`) does NOT update here — only on key() when obj != ime_last_vk!
                                if wl_active_vk == obj:
                                    wl_keymap = parsed
                                state["ops"].append(("keymap", obj))
                            elif obj in vk_keymaps and op == 1:  # key
                                _t, kc, st = struct.unpack_from("<III", body, 0)
                                state["keycodes"].append(kc)
                                # Mirrors CInputMethodKeyboardGrabV2::sendKeyboardData(obj):
                                if obj != ime_last_vk:
                                    ime_last_vk = obj
                                    ime_keymap = vk_keymaps[obj]
                                if st == 1:
                                    _apply_key(state["ime_out"], ime_keymap.get(kc, "\ufffd"))
                                    _apply_key(state["wl_out"], wl_keymap.get(kc, "\ufffd"))
                            elif obj in vk_keymaps and op == 2:  # modifiers
                                state["modifiers"] += 1
                            elif obj in vk_keymaps and op == 3:  # destroy
                                if obj in live_vks:
                                    live_vks.remove(obj)
                                # Mirrors CInputManager::destroyKeyboard: setKeyboard(m_keyboards.back())
                                if live_vks:
                                    back_vk = live_vks[-1]
                                    if wl_active_vk != back_vk:
                                        wl_active_vk = back_vk
                                        wl_keymap = vk_keymaps[back_vk]
                                state["ops"].append(("destroy", obj))
                finally:
                    conn.close()
                    srv.close()

            th = threading.Thread(target=_serve, daemon=True)
            th.start()
            env = dict(os.environ)
            env.pop("FOGG_NO_WAYLAND_VK", None)
            env["WAYLAND_DISPLAY"] = wl_path

            def _spy_clear():
                state["clear_calls_at_op"].append(len(state["ops"]))
                return True

            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(fogg, "_clear_client_modifiers", side_effect=_spy_clear), \
                 mock.patch.object(fogg, "focused_window", return_value={"address": "0xabc", "xwayland": False}):
                action_fn()
            th.join(timeout=3.0)
            return state

        # 2. Exact regression reproduction: held Left Alt live dictation hitting uncached
        #    capitals/digits/symbols/Unicode mid-sentence, then reusing them without thrashing.
        def _run_live_dictation():
            now = fogg.now_ms()
            fogg.write("dictate_down_at", now)
            fogg.write("dictate_up_at", now - 500)
            typer = fogg.LiveCursorTyper({"typing": {"delay_ms": 0}}, {"address": "0xabc", "xwayland": False}, key_is_modifier=True)
            partials = [
                "I'm about",
                "I'm about to finish all the changes and push v1.0.4",
                "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins",
                "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins and ship to Master Git",
                "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins and ship to Master GitHub #42",
                "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins and ship to Master GitHub #42 (2026) — ąčę",
                "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins and ship to Master GitHub #42 (2026) — ąčę and Fogg v1.0.4 on GitHub so that it's",
            ]
            for p in partials:
                self.assertTrue(typer.feed(p))
            # Release Left Alt and finalize with trailing word.
            fogg.write("dictate_up_at", now + 200)
            with mock.patch.object(fogg, "key_released"):
                typer.finalize(
                    "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins "
                    "and ship to Master GitHub #42 (2026) — ąčę and Fogg v1.0.4 on GitHub so that it's verified."
                )
            typer.close()

        st_live = _run_hyprland_ime_sim("wayland-ime-live", _run_live_dictation)
        want_live = (
            "I'm about to finish all the changes and push v1.0.4 of Fogg to the Omarchy plugins "
            "and ship to Master GitHub #42 (2026) — ąčę and Fogg v1.0.4 on GitHub so that it's verified."
        )
        self.assertEqual("".join(st_live["ime_out"]), want_live, "fcitx5 IME output must never desync on mid-stream keymap reloads")
        self.assertEqual("".join(st_live["wl_out"]), want_live, "Direct wl_keyboard output must never desync on mid-stream keymap reloads")
        self.assertEqual(st_live["modifiers"], 0)
        self.assertTrue(all(cnt == 1 for cnt in st_live["vk_keymap_counts"].values()),
                        f"Every virtual keyboard must be write-once: {st_live['vk_keymap_counts']}")
        self.assertGreaterEqual(len(st_live["vk_keymap_counts"]), 3, "Must actually exercise multiple virtual keyboard rotations")
        # Anti-ABA ordering: every rotation must create + keymap new_vk BEFORE destroying old_vk.
        ops = st_live["ops"]
        destroys = [i for i, (kind, _vid) in enumerate(ops) if kind == "destroy"]
        for d_idx in destroys[:-1]:  # all non-final destroys are rotations
            _k, old_vid = ops[d_idx]
            prev_creates = [vid for k, vid in ops[:d_idx] if k == "create" and vid != old_vid]
            prev_keymaps = [vid for k, vid in ops[:d_idx] if k == "keymap" and vid != old_vid]
            self.assertTrue(prev_creates and prev_keymaps and prev_creates[-1] == prev_keymaps[-1],
                            f"Rotation must create+keymap fresh vk before destroying {old_vid}: {ops}")
        # Client modifiers cleared once per live vk activation while Left Alt held (and never after release).
        self.assertEqual(len(st_live["clear_calls_at_op"]), len(st_live["vk_keymap_counts"]))
        self.assertTrue(all(kc not in (1, 15, 29, 42, 54, 56) for kc in st_live["keycodes"]))

        # 3. Single-shot multi-batch stress test: >130 distinct ASCII + multilingual + emoji chars
        #    (forces 3+ batches inside one `_wayland_virtual_type` call).
        mega_text = (
            "".join(chr(c) for c in range(0x20, 0x7F))
            + "\t\n"
            + "ąčęėįšųūžĄČĘĖĮŠŲŪŽäöüßÄÖÜéèêçñПриветαβγΩ日本語—–‘’“”…€£°🎉🚀"
        )
        st_mega = _run_hyprland_ime_sim(
            "wayland-ime-mega",
            lambda: self.assertTrue(fogg._wayland_virtual_type(mega_text, backspaces=0, delay_ms=0, clear_mods=False)),
        )
        self.assertEqual("".join(st_mega["ime_out"]), mega_text)
        self.assertEqual("".join(st_mega["wl_out"]), mega_text)
        self.assertEqual(st_mega["modifiers"], 0)
        self.assertGreaterEqual(len(st_mega["vk_keymap_counts"]), 3)
        self.assertTrue(all(cnt == 1 for cnt in st_mega["vk_keymap_counts"].values()))
        self.assertEqual(st_mega["clear_calls_at_op"], [])

    def test_wl_copy_stdin_sensitive_universal_paste_and_async_restore_race_guard(self):
        # 1. _wl_copy_stdin pipes via stdin (never argv) and retries without --sensitive if rejected.
        seen = []
        def _fake_copy_retry(argv, **kw):
            seen.append((list(argv), kw.get("input")))
            if "--sensitive" in argv:
                return mock.MagicMock(returncode=1, stdout=b"", stderr=b"")
            return mock.MagicMock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch("subprocess.run", side_effect=_fake_copy_retry):
            self.assertTrue(fogg._wl_copy_stdin("top secret", sensitive=True))
        self.assertEqual(seen[0], (["wl-copy", "--sensitive"], b"top secret"))
        self.assertEqual(seen[1], (["wl-copy"], b"top secret"))
        for argv, _ in seen:
            self.assertNotIn("top secret", " ".join(argv))

        # 2. Universal paste snapshots clipboard, sets --sensitive, dispatches o.universal_paste,
        #    and restores previous clipboard asynchronously when still untouched.
        clip_state = {"mime": "text/plain;charset=utf-8", "data": b"old clipboard", "sensitive": False}
        restored = threading.Event()
        dispatched = []

        def _fake_sub(argv, **kw):
            if argv[:2] == ["wl-paste", "--list-types"]:
                types = clip_state["mime"] + ("\nx-kde-passwordManagerHint" if clip_state["sensitive"] else "")
                return mock.MagicMock(returncode=0, stdout=types + "\n", stderr="")
            if argv[:2] == ["wl-paste", "--no-newline"]:
                return mock.MagicMock(returncode=0, stdout=clip_state["data"], stderr=b"")
            if argv[0] == "wl-copy":
                clip_state["data"] = kw.get("input", b"")
                clip_state["sensitive"] = "--sensitive" in argv
                if clip_state["data"] == b"old clipboard":
                    restored.set()
                return mock.MagicMock(returncode=0, stdout=b"", stderr=b"")
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, clear=False), \
             mock.patch("subprocess.run", side_effect=_fake_sub), \
             mock.patch.object(fogg, "_hypr_dispatch_cmd", side_effect=lambda cmd, **kw: (dispatched.append(cmd), True)[1]):
            ok = fogg._paste_text_universal("dictated paragraph", {"class": "foot", "xwayland": True}, restore_grace_s=0.02)
            self.assertTrue(ok)
            self.assertEqual(dispatched, ["o.universal_paste"])
            self.assertTrue(restored.wait(timeout=2.0), "Previous clipboard should be restored asynchronously")
        self.assertEqual(clip_state["data"], b"old clipboard")

        # 3. Race guard: if user copied something else before restore runs, restore MUST abort.
        clip_state.update(data=b"user manual copy", sensitive=False)
        restore_writes = []
        def _fake_race(argv, **kw):
            if argv[:2] == ["wl-paste", "--no-newline"]:
                return mock.MagicMock(returncode=0, stdout=b"user manual copy", stderr=b"")
            if argv[0] == "wl-copy":
                restore_writes.append((list(argv), kw.get("input")))
            return mock.MagicMock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch("subprocess.run", side_effect=_fake_race):
            th = fogg._schedule_clipboard_restore("dictated text", {"empty": False, "mime": "text/plain", "data": b"ancient"}, grace_s=0.01)
            th.join(timeout=2.0)
        self.assertEqual(restore_writes, [], "Must never clobber a manual user copy")

    def test_layer_shell_empty_address_and_quick_hold_sigusr1_wakeup(self):
        cfg = {"dictation": {"enabled": True, "output": "type", "live_type": True, "trailing": ""},
               "keys": {"tap_ms": 250, "double_ms": 400}}
        # 1. Empty activewindow address (layer-shell launcher on empty workspace) is NOT rejected.
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, clear=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "", "class": "", "title": "", "xwayland": False, "tags": []}), \
             mock.patch.object(fogg, "_dictation_key_uses_modifier", return_value=True), \
             mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch.object(fogg, "cue") as m_cue:
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
        self.assertTrue(fogg.read("recording"))
        m_spawn.assert_called_once()
        # Bare modifier press (Left Alt) must NOT emit dictate_start earcon.
        m_cue.assert_not_called()

        # 2. LiveCursorTyper + type_text_delta accept empty layer-shell target cleanly
        #    and close() leaves a borrowed Spark open.
        typed = []
        borrowed_spark = mock.MagicMock()
        with mock.patch.object(fogg, "_wtype_run", side_effect=lambda c, t, **kw: typed.append(t)):
            typer = fogg.LiveCursorTyper(cfg, {}, key_is_modifier=False, spark=borrowed_spark)
            self.assertTrue(typer.feed("search query"))
            typer.close()
        self.assertEqual(typed, ["search"])
        borrowed_spark.send.assert_called_once_with({"state": "typed", "mode": "dictate"})
        borrowed_spark.close.assert_not_called()

        # 3. _release_dictation waits for quick-hold worker boot and signals SIGUSR1 immediately.
        import signal
        sess = str(fogg.now_ms())
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        alive_checks = [0]
        killed = []

        def _become_alive(s):
            alive_checks[0] += 1
            if alive_checks[0] >= 3:
                fogg.write("worker", f"99999 {s}")
                return True
            return False

        def _fake_kill(pid, sig):
            killed.append((pid, sig))
            fogg.write("claimed", sess)

        with mock.patch.object(fogg, "_dictation_worker_alive", side_effect=_become_alive), \
             mock.patch("os.kill", side_effect=_fake_kill):
            fogg._release_dictation(cfg, latched=False)
        self.assertEqual(killed, [(99999, signal.SIGUSR1)])

    def test_midstream_fallback_no_duplication_clipboard_kind_earcons_and_escape_cancel(self):
        cfg = {"dictation": {"enabled": True, "output": "type", "live_type": True, "trailing": ""},
               "keys": {"tap_ms": 250, "double_ms": 400}}

        # 1. Mid-stream live-type disabled after emitting prefix: when focus returns to target,
        #    only the unsent tail is typed (zero duplication!).
        sess1 = "555001"
        target = {"address": "0xabc", "class": "chromium", "xwayland": False}
        fogg.write("recording", sess1)
        fogg.write("rec_kind", "dictate")
        fogg.write("dictate_target", json.dumps(target))
        lt = fogg.LiveCursorTyper(cfg, target, key_is_modifier=False)
        lt.emitted = "hello world"
        lt.disabled = True
        typed = []
        cues = []
        with mock.patch.object(fogg, "focused_window", return_value=target), \
             mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append(t)), \
             mock.patch.object(fogg, "cue", side_effect=lambda c, n: cues.append(n)):
            fogg._finish_dictation(cfg, session=sess1, text="hello world again.", live_typer=lt, finalize_ms=37)
        self.assertEqual(typed, [" again."])
        self.assertEqual(cues, ["dictate_done"])
        done_msg = [m for m in self.server.messages if m.get("state") == "done"][-1]
        self.assertEqual(done_msg.get("kind"), "lock")
        self.assertEqual(done_msg.get("hold"), fogg.DICTATE_LOCK_IN_MS)
        with open(self.log_path, encoding="utf-8") as fh:
            self.assertEqual(json.loads(fh.read().splitlines()[-1])["heard_ms"], 37)

        # 2. Mid-stream disabled and focus stayed away -> copies full text to clipboard with kind="clipboard" + dictate_clipboard cue.
        sess2 = "555002"
        fogg.write("recording", sess2)
        fogg.write("rec_kind", "dictate")
        fogg.write("dictate_target", json.dumps(target))
        lt2 = fogg.LiveCursorTyper(cfg, target, key_is_modifier=False)
        lt2.emitted = "hello"
        lt2.disabled = True
        copied = []
        cues.clear()
        with mock.patch.object(fogg, "focused_window", return_value={"address": "0xOTHER", "xwayland": False}), \
             mock.patch.object(fogg, "_preserve_clipboard", side_effect=lambda t, **kw: (copied.append(t), True)[1]), \
             mock.patch.object(fogg, "cue", side_effect=lambda c, n: cues.append(n)):
            fogg._finish_dictation(cfg, session=sess2, text="hello world again.", live_typer=lt2)
        self.assertEqual(copied, ["hello world again."])
        self.assertEqual(cues, ["dictate_clipboard"])
        clip_msg = [m for m in self.server.messages if m.get("state") == "done"][-1]
        self.assertEqual(clip_msg.get("kind"), "clipboard")
        self.assertEqual(clip_msg.get("text"), "Copied · Ctrl+V")
        self.assertEqual(clip_msg.get("full_text"), "hello world again.")

        # 3. Escape (`cmd_cancel`) during active dictation routes to `cmd_dictate_cancel`
        #    so running background agent tasks are restored instead of wiped.
        fogg.write("recording", "555003")
        fogg.write("rec_kind", "dictate")
        with mock.patch.object(fogg, "cmd_dictate_cancel", return_value=0) as m_dc, \
             mock.patch.object(fogg, "_deactivate_post", side_effect=AssertionError("must not wipe agent overlay")):
            self.assertEqual(fogg.cmd_cancel(cfg), 0)
        m_dc.assert_called_once_with(cfg)

    def test_disarm_alt_menu_on_non_consuming_alt_press(self):
        """Regression test: non-consuming Left Alt dictation must not open Electron/Firefox Alt menus."""
        lua = fogg._DISARM_ALT_MENU_LUA
        self.assertIn("key = 'F24'", lua)
        self.assertNotIn("key = 'Shift_L'", lua)
        self.assertIn("mods = 'ALT'", lua)
        self.assertIn("state = 'down'", lua)
        self.assertIn("state = 'up'", lua)
        self.assertIn("hl.is_key_down('Alt_L')", lua)
        self.assertIn("hl.is_key_down('Control_L')", lua)
        self.assertIn("hl.is_key_down('Super_L')", lua)
        for term_tok in ("terminal", "ghostty", "alacritty", "kitty", "foot"):
            self.assertIn(term_tok, lua)

        # 1. Bind detection separates non-consuming Left Alt dictation from consuming Right Alt talk,
        #    ignores release-only non-consuming halves, and recognizes AltGr non-consuming Right Alt.
        us_binds = [
            {"release": False, "non_consuming": True, "modmask": 8, "key": "Alt_L",
             "description": "Fogg: Left Alt dictation (tap: latch, hold: push-to-talk)", "arg": "365"},
            {"release": True, "non_consuming": True, "modmask": 8, "key": "Alt_L",
             "description": "Fogg: Left Alt released", "arg": "367"},
            {"release": False, "non_consuming": False, "modmask": 8, "key": "Alt_R",
             "description": "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)", "arg": "46"},
            {"release": True, "non_consuming": True, "modmask": 8, "key": "Alt_R",
             "description": "Fogg: Right Alt released", "arg": "47"},
            {"release": False, "non_consuming": False, "modmask": 76, "key": "SPACE",
             "description": "Fogg: dictation (tap: latch, hold: push-to-talk)", "arg": "44"},
        ]
        self.assertTrue(fogg._has_non_consuming_alt_bind("dictate", binds=us_binds))
        self.assertFalse(fogg._has_non_consuming_alt_bind("talk", binds=us_binds))

        altgr_binds = [
            {"release": False, "non_consuming": True, "modmask": 8, "key": "Alt_R",
             "description": "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)", "arg": "46"},
        ]
        self.assertFalse(fogg._has_non_consuming_alt_bind("dictate", binds=altgr_binds))
        self.assertTrue(fogg._has_non_consuming_alt_bind("talk", binds=altgr_binds))

        consuming_only = [
            {"release": False, "non_consuming": False, "modmask": 8, "key": "Alt_L",
             "arg": "fogg dictate down", "description": ""},
            {"release": True, "non_consuming": True, "modmask": 8, "key": "Alt_L",
             "arg": "fogg dictate up", "description": ""},
        ]
        self.assertFalse(fogg._has_non_consuming_alt_bind("dictate", binds=consuming_only))
        self.assertFalse(fogg._has_non_consuming_alt_bind("dictate", binds=[]))

        # 2. _disarm_alt_menu respects test sandbox guard (FOGG_NO_WAYLAND_VK) and HYPRLAND_INSTANCE_SIGNATURE,
        #    and fires _hypr_eval ONLY when a non-consuming Alt bind exists for the requested kind.
        with mock.patch.object(fogg, "_hypr_eval", return_value=True) as m_eval:
            with mock.patch.dict(os.environ, {"FOGG_NO_WAYLAND_VK": "1", "HYPRLAND_INSTANCE_SIGNATURE": "sig1"}, clear=False):
                self.assertFalse(fogg._disarm_alt_menu("dictate"))
            m_eval.assert_not_called()

            env = dict(os.environ)
            env.pop("FOGG_NO_WAYLAND_VK", None)
            env["HYPRLAND_INSTANCE_SIGNATURE"] = "sig1"
            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(fogg, "_hypr_json", return_value=us_binds):
                self.assertTrue(fogg._disarm_alt_menu("dictate"))
                m_eval.assert_called_once_with(fogg._DISARM_ALT_MENU_LUA, timeout=0.5)
                m_eval.reset_mock()
                self.assertFalse(fogg._disarm_alt_menu("talk"))
                m_eval.assert_not_called()

        # 3. cmd_dictate_down disarms on both start tap and second (finish_latched) tap,
        #    and skips disarm when dictation is disabled; cmd_down disarms for "talk".
        cfg = {"dictation": {"enabled": True, "output": "type", "trailing": ""},
               "keys": {"tap_ms": 250, "double_ms": 400}}
        clock = [600_000]
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "_disarm_alt_menu", return_value=True) as m_disarm, \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x555"}), \
             mock.patch.object(fogg, "spawn"):
            self.assertEqual(fogg.cmd_dictate_down({"dictation": {"enabled": False}}), 0)
            m_disarm.assert_not_called()

            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
            self.assertEqual(m_disarm.call_args_list, [mock.call("dictate")])
            clock[0] += 80
            self.assertEqual(fogg.cmd_dictate_up(cfg), 0)
            clock[0] += 120
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
            self.assertEqual(m_disarm.call_args_list, [mock.call("dictate"), mock.call("dictate")])

        with mock.patch.object(fogg, "_disarm_alt_menu", return_value=False) as m_disarm, \
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(fogg.load_config()), 0)
            m_disarm.assert_called_once_with("talk")


if __name__ == "__main__":
    unittest.main()
