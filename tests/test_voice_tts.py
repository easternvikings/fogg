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
        threading.Thread(target=srv.serve_forever, kwargs=dict(poll_interval=0.02), daemon=True).start()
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
                 mock.patch.object(fogg, "start_playback_barge_in", return_value=None), \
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
                 mock.patch.object(fogg, "start_playback_barge_in", return_value=None), \
                 mock.patch("subprocess.Popen", side_effect=fake_popen):
                facts2 = fogg.speak_answer(cfg, "One two three four five. Six seven eight nine ten.")
            self.assertTrue(facts2.get("barged_in"))
            self.assertTrue(len(facts2.get("said", "")) < len("One two three four five. Six seven eight nine ten."))

            # Server error on sentence 1 raises Problem.
            with mock.patch("shutil.which", return_value="/usr/bin/pw-play"), \
                 mock.patch.object(fogg, "start_playback_barge_in", return_value=None), \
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
        threading.Thread(target=srv.serve_forever, kwargs=dict(poll_interval=0.02), daemon=True).start()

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
        self.assertEqual(vs["backend"], "auto")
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
        threading.Thread(target=srv.serve_forever, kwargs=dict(poll_interval=0.02), daemon=True).start()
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
            "url", "command", "host", "port", "backend", "model", "onnx_dir", "speaker",
            "speed", "volume", "trim_silence", "max_pause_ms", "device",
            "timeout_s", "idle_unload_s", "python",
        })
        self.assertEqual(vs["backend"], "auto")
        self.assertEqual(vs["model"], "hexgrad/Kokoro-82M")
        self.assertEqual(vs["speaker"], "af_bella")
        self.assertEqual(vs["idle_unload_s"], 300)

        hdrs = fogg.voice_headers(repo_cfg)
        self.assertEqual(hdrs["X-Voice-Speaker"], "af_bella")
        self.assertEqual(set(hdrs.keys()), {
            "Content-Type", "X-Voice-Speaker",
            "X-Voice-Speed", "X-Voice-Trim-Silence", "X-Voice-Max-Pause-Ms",
        })

        with mock.patch("os.path.exists", return_value=True):
            argv, _ = fogg._voice_server_argv(repo_cfg)
        self.assertEqual(argv[2:19], [
            "--host", "127.0.0.1", "--port", "8177",
            "--backend", "auto",
            "--model", "hexgrad/Kokoro-82M", "--speaker", "af_bella",
            "--speed", "1.1", "--max-pause-ms", "70", "--trim-silence", "--device", "cuda",
        ])
        self.assertIn("--config", argv)
        self.assertIn("--log-file", argv)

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
threading.Thread(target=srv.serve_forever, kwargs=dict(poll_interval=0.02), daemon=True).start()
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
        threading.Thread(target=srv1.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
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
        threading.Thread(target=srv2.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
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


class TestGPUIdleUnload(unittest.TestCase):
    """Tests for GPU idle unloading, concurrent reload coalescing, pre-warming,
    CPU wake-word isolation, Settings UI options, and the gpu_idle_timeout route."""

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
            "fogg_voice_server_idle_test",
            os.path.join(HERE, "voice", "server.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @staticmethod
    def _load_stt_server_mod():
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "fogg_stt_server_idle_test",
            os.path.join(HERE, "voice", "stt_server.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_voice_supervisor_idle_unload_concurrent_reload_warmup_and_logs(self):
        import http.server
        import urllib.request

        vs_mod = self._load_voice_server_mod()
        log_file = os.path.join(self.state_dir, "models.log")

        spawn_count = 0
        terminate_count = 0
        active_children = []
        load_delay_s = [0.06]

        class _FakeChildProc:
            def __init__(self, srv, thread, pid):
                self._srv = srv
                self._thread = thread
                self.pid = pid
                self.returncode = None

            def poll(self):
                return self.returncode

            def terminate(self):
                nonlocal terminate_count
                if self.returncode is None:
                    terminate_count += 1
                    self.returncode = 0
                    threading.Thread(target=self._srv.shutdown, daemon=True).start()

            def kill(self):
                self.terminate()

            def wait(self, timeout=None):
                self._thread.join(timeout=timeout or 2.0)
                try:
                    self._srv.server_close()
                except Exception:
                    pass
                return self.returncode

        def fake_spawn(_args):
            nonlocal spawn_count
            spawn_count += 1
            gen = spawn_count
            ready_at = time.monotonic() + load_delay_s[0]

            class _FakeWorkerHandler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *_a):
                    return

                def do_GET(self):
                    is_ready = time.monotonic() >= ready_at
                    payload = json.dumps({
                        "ready": is_ready,
                        "status": "ready" if is_ready else "loading",
                        "backend": "kokoro",
                        "model": "hexgrad/Kokoro-82M",
                        "speaker": "af_bella",
                        "sample_rate": 24000,
                    }).encode()
                    self.send_response(200 if is_ready else 503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def do_POST(self):
                    ln = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(ln) if ln > 0 else b""
                    if self.path == "/cancel":
                        out = b'{"cancelled":true}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(out)))
                        self.end_headers()
                        self.wfile.write(out)
                        return
                    pcm = (f"PCM:{gen}:{body.decode()}".encode("utf-8")).ljust(64, b"\x00")
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/pcm; rate=24000; channels=1; format=s16le")
                    self.send_header("X-Sample-Rate", "24000")
                    self.send_header("X-Channels", "1")
                    self.send_header("X-Sample-Width", "2")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(f"{len(pcm):x}\r\n".encode() + pcm + b"\r\n0\r\n\r\n")
                    self.wfile.flush()

            child_srv = vs_mod.ReusableThreadingHTTPServer(("127.0.0.1", 0), _FakeWorkerHandler)
            child_port = child_srv.server_address[1]
            t = threading.Thread(target=child_srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            t.start()
            proc = _FakeChildProc(child_srv, t, pid=40000 + gen)
            active_children.append(proc)
            return proc, child_port

        args = vs_mod.parse_args(["--host", "127.0.0.1", "--port", "0", "--idle-unload-s", "0.18"])
        sup = vs_mod.VoiceWorkerSupervisor(
            args,
            idle_unload_s=0.18,
            explicit_idle_override=True,
            log_file=log_file,
            spawn_fn=fake_spawn,
            poll_interval_s=0.02,
        )
        proxy = vs_mod.ReusableThreadingHTTPServer(("127.0.0.1", 0), vs_mod.make_proxy_handler(sup))
        proxy_port = proxy.server_address[1]
        proxy_t = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        proxy_t.start()
        sup.start(eager=True)
        try:
            # 1. Wait for eager initial load.
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if sup.health().get("loaded"):
                    break
                time.sleep(0.03)
            self.assertTrue(sup.health()["loaded"])
            self.assertEqual(spawn_count, 1)

            # 2. Polling /health must NOT reset idle timer; worker must unload after 0.35s.
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/health", timeout=2.0) as r:
                    info = json.loads(r.read().decode())
                    self.assertEqual(r.status, 200)
                    self.assertTrue(info["ready"])
                if not info["loaded"] and info.get("status") == "standby":
                    break
                time.sleep(0.03)
            h_idle = sup.health()
            self.assertFalse(h_idle["loaded"])
            self.assertEqual(h_idle["status"], "standby")
            self.assertTrue(h_idle["ready"])
            self.assertEqual(terminate_count, 1)

            # 3. Three concurrent /stream requests during standby must coalesce into ONE reload, zero drops!
            results = []
            errs = []

            def _call_stream(label):
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{proxy_port}/stream",
                        data=label.encode("utf-8"),
                        headers={"Content-Type": "text/plain"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        results.append(resp.read())
                except Exception as exc:
                    errs.append(exc)

            threads = [threading.Thread(target=_call_stream, args=(f"u{i}",)) for i in range(3)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=6.0)
            self.assertEqual(errs, [])
            self.assertEqual(len(results), 3)
            self.assertEqual(spawn_count, 2)  # Coalesced into single worker reload!
            for i in range(3):
                self.assertTrue(any(f"PCM:2:u{i}".encode() in r for r in results))

            # 4. Live config update to 0 ("never") prevents unloading.
            cfg_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}/config",
                data=json.dumps({"idle_unload_s": 0}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(cfg_req, timeout=2.0) as r:
                self.assertEqual(json.loads(r.read().decode())["idle_unload_s"], 0.0)
            time.sleep(0.24)
            self.assertTrue(sup.health()["loaded"])

            # 5. Manual /unload releases worker immediately, and /warmup reloads non-blocking.
            with urllib.request.urlopen(
                urllib.request.Request(f"http://127.0.0.1:{proxy_port}/unload", data=b"", method="POST"),
                timeout=2.0,
            ) as r:
                self.assertTrue(json.loads(r.read().decode())["unloaded"])
            self.assertEqual(sup.health()["status"], "standby")
            self.assertEqual(terminate_count, 2)

            with urllib.request.urlopen(
                urllib.request.Request(f"http://127.0.0.1:{proxy_port}/warmup", data=b"", method="POST"),
                timeout=2.0,
            ) as r:
                w_info = json.loads(r.read().decode())
                self.assertIn(w_info["status"], ("loading", "ready"))
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not sup.health()["loaded"]:
                time.sleep(0.03)
            self.assertTrue(sup.health()["loaded"])
            self.assertEqual(spawn_count, 3)

            # 6. Runtime models.log captured load and unload events.
            with open(log_file, encoding="utf-8") as lf:
                log_txt = lf.read()
            self.assertIn("Loading Kokoro TTS worker", log_txt)
            self.assertIn("Unloading Kokoro TTS worker", log_txt)
            self.assertIn("CUDA context released", log_txt)
        finally:
            sup.stop()
            proxy.shutdown()
            proxy.server_close()

    def test_stt_supervisor_idle_unload_concurrent_inference_and_subtitles_health(self):
        import http.server
        import urllib.request

        stt_mod = self._load_stt_server_mod()
        log_file = os.path.join(self.state_dir, "models.log")

        spawn_count = 0
        terminate_count = 0

        class _FakeChildProc:
            def __init__(self, srv, thread, pid):
                self._srv = srv
                self._thread = thread
                self.pid = pid
                self.returncode = None

            def poll(self):
                return self.returncode

            def terminate(self):
                nonlocal terminate_count
                if self.returncode is None:
                    terminate_count += 1
                    self.returncode = 0
                    threading.Thread(target=self._srv.shutdown, daemon=True).start()

            def kill(self):
                self.terminate()

            def wait(self, timeout=None):
                self._thread.join(timeout=timeout or 2.0)
                try:
                    self._srv.server_close()
                except Exception:
                    pass
                return self.returncode

        def fake_spawn(_argv):
            nonlocal spawn_count
            spawn_count += 1
            gen = spawn_count
            ready_at = time.monotonic() + 0.16

            class _FakeWhisperHandler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"
                server_version = "whisper.cpp"

                def log_message(self, *_a):
                    return

                def do_GET(self):
                    ok = time.monotonic() >= ready_at
                    payload = json.dumps({"status": "ok" if ok else "loading"}).encode()
                    self.send_response(200 if ok else 503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def do_POST(self):
                    ln = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(ln)
                    # Echo length + generation so concurrent callers prove no dropped utterances.
                    out = json.dumps({"text": f"heard gen {gen} len {len(raw)}"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)

            child_srv = stt_mod._ReusableThreadingHTTPServer(("127.0.0.1", 0), _FakeWhisperHandler)
            child_port = child_srv.server_address[1]
            t = threading.Thread(target=child_srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            t.start()
            return _FakeChildProc(child_srv, t, pid=50000 + gen), child_port

        sup = stt_mod.WhisperServerSupervisor(
            ["/usr/bin/whisper-server", "-m", "/tmp/ggml-large-v3-turbo.bin"],
            idle_unload_s=0.35,
            explicit_idle_override=True,
            log_file=log_file,
            spawn_fn=fake_spawn,
            poll_interval_s=0.04,
        )
        proxy = stt_mod._ReusableThreadingHTTPServer(("127.0.0.1", 0), stt_mod._make_proxy_handler(sup))
        proxy_port = proxy.server_address[1]
        proxy_url = f"http://127.0.0.1:{proxy_port}/inference"
        proxy_t = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        proxy_t.start()
        sup.start(eager=True)
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not sup.health()["loaded"]:
                time.sleep(0.03)
            self.assertTrue(sup.health()["loaded"])
            self.assertEqual(spawn_count, 1)

            # Wait for idle unload -> standby still passes _stt_http_healthy / subtitles_endpoint!
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and sup.health()["state"] != "standby":
                time.sleep(0.05)
            self.assertEqual(sup.health()["state"], "standby")
            self.assertEqual(terminate_count, 1)
            cfg = {"subtitles": {"url": proxy_url}}
            self.assertTrue(fogg._stt_http_healthy(proxy_url))
            self.assertEqual(fogg.subtitles_endpoint(cfg), proxy_url)
            self.assertEqual(fogg.stt_health(cfg)["state"], "standby")

            # Three concurrent whisper_infer_url calls during cold standby coalesce into ONE spawn, zero drops!
            heard_list = []
            errs = []

            def _infer(n_samples):
                try:
                    txt = fogg.whisper_infer_url(proxy_url, b"\x01\x00" * n_samples, hint="Fogg", timeout=5.0)
                    heard_list.append(txt)
                except Exception as exc:
                    errs.append(exc)

            threads = [threading.Thread(target=_infer, args=(1600 + i * 320,)) for i in range(3)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=6.0)
            self.assertEqual(errs, [])
            self.assertEqual(len(heard_list), 3)
            self.assertEqual(spawn_count, 2)
            self.assertTrue(all(h.startswith("heard gen 2 len ") for h in heard_list))

            # Prewarm + sync_idle_unload_timeout + unload_voice_models_now helpers work over HTTP.
            synced = fogg.sync_idle_unload_timeout(cfg, 0, stt=True, tts=False)
            self.assertEqual(synced["stt"]["idle_unload_s"], 0.0)
            unloaded = fogg.unload_voice_models_now(cfg, stt=True, tts=False)
            self.assertTrue(unloaded["stt"]["unloaded"])
            self.assertEqual(sup.health()["state"], "standby")
            self.assertTrue(fogg.prewarm_voice_models(cfg, stt=True, tts=False, blocking=True))
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not sup.health()["loaded"]:
                time.sleep(0.03)
            self.assertTrue(sup.health()["loaded"])

            with open(log_file, encoding="utf-8") as lf:
                log_txt = lf.read()
            self.assertIn("Loading whisper-server", log_txt)
            self.assertIn("Unloading whisper-server", log_txt)
            self.assertIn("CUDA context released", log_txt)

            # _collect_fogg_logs includes models.log!
            sections = fogg._collect_fogg_logs(cfg, query="", since="1h")
            self.assertTrue(any("models.log" in title for title, _ in sections))
        finally:
            sup.stop()
            proxy.shutdown()
            proxy.server_close()

    def test_gpu_idle_timeout_voice_route_cli_and_settings_ui(self):
        from ui import settings as ui_settings

        cfg = fogg.load_config()
        self.assertEqual(fogg.speech_settings(cfg)["idle_unload_s"], 300)
        self.assertEqual(fogg.subtitles_settings(cfg)["idle_unload_s"], 300)
        self.assertEqual(fogg.voice_settings(cfg)["idle_unload_s"], 300)

        # Settings UI options include "Never" (0) and default 5 minutes (300).
        vals = dict((v, lbl) for lbl, v in ui_settings.GPU_IDLE_UNLOAD_OPTIONS)
        self.assertEqual(vals[0], "Never")
        self.assertEqual(vals[300], "5 minutes")
        self.assertEqual(ui_settings.format_gpu_idle_label(0), "Never")
        self.assertEqual(ui_settings.format_gpu_idle_label(180), "3 minutes")
        self.assertEqual(ui_settings.format_gpu_idle_label(45), "45 seconds")

        # Voice route: status, set 2m, never, unload, dry-run.
        with mock.patch.object(fogg, "sync_idle_unload_timeout") as sync_mock, \
             mock.patch.object(fogg, "unload_voice_models_now", return_value={"stt": {"unloaded": True}, "tts": {"unloaded": True}}) as unload_mock:
            r_status = fogg.perform(cfg, fogg.routes_of(cfg)["gpu_idle_timeout"], {"op": "status"}, "what is the gpu idle timeout")
            self.assertIn("5 minutes", r_status["label"])

            r_dry = fogg.perform(cfg, fogg.routes_of(cfg)["gpu_idle_timeout"], {"op": "set", "duration": "2m"}, "set gpu idle timeout to 2 minutes", dry=True)
            self.assertIn("Would set", r_dry["label"])
            sync_mock.assert_not_called()

            r_set = fogg.perform(cfg, fogg.routes_of(cfg)["gpu_idle_timeout"], {"op": "set", "duration": "2 minutes"}, "set gpu idle timeout to 2 minutes")
            self.assertIn("2 minutes", r_set["label"])
            self.assertEqual(fogg.speech_settings(fogg.load_config())["idle_unload_s"], 120)
            sync_mock.assert_called_with(cfg, 120, stt=True, tts=True)

            r_never = fogg.perform(cfg, fogg.routes_of(cfg)["gpu_idle_timeout"], {"op": "never"}, "never unload voice models")
            self.assertIn("disabled", r_never["label"].lower())
            self.assertEqual(fogg.speech_settings(fogg.load_config())["idle_unload_s"], 0)
            sync_mock.assert_called_with(cfg, 0, stt=True, tts=True)

            r_unload = fogg.perform(cfg, fogg.routes_of(cfg)["gpu_idle_timeout"], {"op": "unload"}, "unload voice models now")
            self.assertIn("STT and TTS", r_unload["label"])
            unload_mock.assert_called_once()

            # CLI `fogg gpu-idle 90s` and `fogg gpu-idle never`
            import contextlib
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fogg.cmd_gpu_idle(fogg.load_config(), ["90s"])
            self.assertEqual(rc, 0)
            self.assertEqual(fogg.speech_settings(fogg.load_config())["idle_unload_s"], 90)

    def test_kokoro_onnx_download_sha256_verification(self):
        import hashlib

        spec = importlib.util.spec_from_file_location(
            "fogg_voice_server_sha_test",
            os.path.join(HERE, "voice", "server.py"),
        )
        vsrv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vsrv)

        self.assertRegex(vsrv.DEFAULT_ONNX_SHA256[vsrv.DEFAULT_ONNX_MODEL_NAME], r"^[0-9a-f]{64}$")
        self.assertRegex(vsrv.DEFAULT_ONNX_SHA256[vsrv.DEFAULT_ONNX_VOICES_NAME], r"^[0-9a-f]{64}$")

        payload = b"fake-kokoro-onnx-weights"
        good_sha = hashlib.sha256(payload).hexdigest()

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()
                return False

        with tempfile.TemporaryDirectory() as td:
            ok_path = os.path.join(td, "kokoro-v1.0.int8.onnx")
            with mock.patch("urllib.request.urlopen", return_value=_FakeResp(payload)):
                vsrv._download_file_atomic("https://example.invalid/m.onnx", ok_path, sha256=good_sha)
            with open(ok_path, "rb") as fh:
                self.assertEqual(fh.read(), payload)
            self.assertEqual([n for n in os.listdir(td) if n.endswith(".part")], [])

            bad_path = os.path.join(td, "bad.onnx")
            with mock.patch("urllib.request.urlopen", return_value=_FakeResp(payload)):
                with self.assertRaises(RuntimeError):
                    vsrv._download_file_atomic("https://example.invalid/bad.onnx", bad_path, sha256="0" * 64)
            self.assertFalse(os.path.lexists(bad_path))
            self.assertEqual([n for n in os.listdir(td) if n.endswith(".part")], [])

            empty_path = os.path.join(td, "empty.onnx")
            with mock.patch("urllib.request.urlopen", return_value=_FakeResp(b"")):
                with self.assertRaises(RuntimeError):
                    vsrv._download_file_atomic("https://example.invalid/empty.onnx", empty_path, sha256=good_sha)
            self.assertFalse(os.path.lexists(empty_path))

            # ensure_onnx_models passes pinned SHA-256 for default Kokoro ONNX assets and "" for custom .onnx
            dl_dir = os.path.join(td, "dl")
            os.makedirs(dl_dir)
            seen = []
            def fake_dl(url, dst, sha256=""):
                seen.append((os.path.basename(dst), sha256))
                return dst

            with mock.patch.object(vsrv, "_download_file_atomic", side_effect=fake_dl):
                vsrv.ensure_onnx_models(
                    os.path.join(dl_dir, vsrv.DEFAULT_ONNX_MODEL_NAME),
                    os.path.join(dl_dir, vsrv.DEFAULT_ONNX_VOICES_NAME),
                )
                vsrv.ensure_onnx_models(
                    os.path.join(dl_dir, "custom-kokoro.onnx"),
                    os.path.join(dl_dir, vsrv.DEFAULT_ONNX_VOICES_NAME),
                )
        self.assertEqual(seen[0], (vsrv.DEFAULT_ONNX_MODEL_NAME, vsrv.DEFAULT_ONNX_SHA256[vsrv.DEFAULT_ONNX_MODEL_NAME]))
        self.assertEqual(seen[1], (vsrv.DEFAULT_ONNX_VOICES_NAME, vsrv.DEFAULT_ONNX_SHA256[vsrv.DEFAULT_ONNX_VOICES_NAME]))
        self.assertEqual(seen[2], ("custom-kokoro.onnx", ""))
        self.assertEqual(seen[3], (vsrv.DEFAULT_ONNX_VOICES_NAME, vsrv.DEFAULT_ONNX_SHA256[vsrv.DEFAULT_ONNX_VOICES_NAME]))

if __name__ == "__main__":
    unittest.main()
