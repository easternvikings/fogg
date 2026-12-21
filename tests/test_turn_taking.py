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
        with mock.patch.object(fogg, "focused_window", return_value={"class": "", "title": "", "address": ""}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish({}, session="200", preheard="browser please")
        self.assertEqual(m_handle.call_args[0][1], "open the browser please")
        self.assertTrue(m_handle.call_args[1]["facts"]["joined"])
        self.assertEqual(fogg.read("carry"), "")
        self.assertEqual(fogg.read("stage"), "")   # nothing left to take back

        # Words waiting for another recording are not this one's.
        fogg.write("recording", "300")
        fogg.write("carry", json.dumps({"text": "stale words", "for": "250"}))
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish({}, session="300", preheard="mute")
        self.assertEqual(m_handle.call_args[0][1], "mute")

    def test_finish_says_cancelled_or_heard_nothing(self):
        # Pressed again while fogg was deciding, and said nothing: taken back.
        fogg.write("recording", "200")
        fogg.write("carry", json.dumps({"text": "delete everything", "for": "200"}))
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish({}, session="200", preheard="")
        m_handle.assert_not_called()
        last = self.server.messages[-1]
        self.assertEqual((last["state"], last["text"], last["quiet"]), ("done", "Cancelled", True))
        self.assertTrue(self.logged()[-1]["cancelled"])

        # A long press with nothing in it is answered; a slip of the finger is not.
        for held_ms, want in ((1500, "done"), (200, "idle")):
            session = str(fogg.now_ms() - held_ms)
            fogg.write("recording", session)
            with mock.patch.object(fogg, "focused_window", return_value={}):
                fogg.finish({}, session=session, preheard="")
            self.assertEqual(self.server.messages[-1]["state"], want)
        self.assertEqual([m.get("text") for m in self.server.messages if m["state"] == "done"],
                         ["Cancelled", "Heard nothing"])

    def test_finish_keeps_the_words_when_the_key_goes_down_again(self):
        fogg.write("recording", "200")
        fogg.write("again", "200 260")
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle", side_effect=fogg.TalkedOn()):
            fogg.finish({}, session="200", preheard="open the")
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
             mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/pw-play" if b == "pw-play" else None):
            fogg.cue({}, "awake")  # sounds are off by default
            fogg.cue({"sounds": {"enabled": True}}, "awake")
            fogg.cue({"sounds": {"enabled": True, "volume": 0.2}}, "awake")
            fogg.cue({"sounds": {"enabled": False}}, "awake")
            fogg.cue({"sounds": {"enabled": True, "volume": 0.0}}, "awake")
            fogg.cue({"sounds": {"enabled": True}}, "dictate_start")  # dictation cues off by default
            fogg.cue({"sounds": {"enabled": True}}, "no-such-cue")
        self.assertEqual(m_spawn.call_count, 2)
        argv = m_spawn.call_args[0][0]
        self.assertEqual(argv[:5], ["pw-play", "--latency", "15ms", "--volume", "0.2"])
        self.assertIn("media.role=Notification", argv[argv.index("-P") + 1])
        wav_path = os.path.join(self.run_dir, "cue-v2-awake.wav")
        self.assertEqual(argv[-1], wav_path)
        with wave.open(wav_path, "rb") as w:
            self.assertEqual((w.getsampwidth(), w.getnchannels(), w.getframerate()), (2, 1, 48000))
            self.assertAlmostEqual(w.getnframes() / w.getframerate(), 0.16, delta=0.005)
            samples = array.array("h")
            samples.frombytes(w.readframes(w.getnframes()))
            self.assertGreater(max(abs(s) for s in samples), 1000)
            self.assertEqual(samples[-1], 0)

    def test_dictation_earcons_synthesis_volume_scale_toggle_and_paplay_fallback(self):
        expected_durations = {
            "dictate_start": 0.028,
            "dictate_latch": 0.042,
            "dictate_done": 0.038,
            "dictate_clipboard": 0.055,
            "done": 0.080,
            "error": 0.090,
        }
        with mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/pw-play" if b == "pw-play" else None):
            for name in expected_durations:
                fogg.cue({"sounds": {"enabled": True, "dictation": True, "volume": 0.5}}, name)
            # Dictation toggle disables only dictate_* cues while keeping error/awake active.
            fogg.cue({"sounds": {"enabled": True, "dictation": False, "volume": 0.5}}, "dictate_done")
            fogg.cue({"sounds": {"enabled": True, "dictation": False, "volume": 0.5}}, "error")

        self.assertEqual(m_spawn.call_count, len(expected_durations) + 1)
        by_wav = {os.path.basename(c.args[0][-1]): c.args[0] for c in m_spawn.call_args_list}
        # Dictation cues scale volume by 0.65x (0.5 * 0.65 = 0.325) with 15 ms latency.
        for name, dur in expected_durations.items():
            wav_name = f"cue-v2-{name}.wav"
            self.assertIn(wav_name, by_wav)
            argv = by_wav[wav_name]
            self.assertEqual(argv[:3], ["pw-play", "--latency", "15ms"])
            want_vol = "0.325" if name.startswith("dictate_") else "0.5"
            self.assertEqual(argv[argv.index("--volume") + 1], want_vol)
            with wave.open(os.path.join(self.run_dir, wav_name), "rb") as w:
                self.assertEqual((w.getsampwidth(), w.getnchannels(), w.getframerate()), (2, 1, 48000))
                self.assertAlmostEqual(w.getnframes() / w.getframerate(), dur, delta=0.002)
                samples = array.array("h")
                samples.frombytes(w.readframes(w.getnframes()))
                self.assertGreater(max(abs(s) for s in samples), 500)
                self.assertEqual(samples[-1], 0)

        # paplay fallback honors volume scaling and low latency when pw-play is absent.
        with mock.patch.object(fogg, "spawn") as m_pa, \
             mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/paplay" if b == "paplay" else None):
            fogg.cue({"sounds": {"enabled": True, "dictation": True, "volume": 0.5}}, "dictate_clipboard")
        m_pa.assert_called_once()
        pa_argv = m_pa.call_args[0][0]
        self.assertEqual(pa_argv[0], "paplay")
        self.assertIn("--latency-msec=20", pa_argv)
        self.assertIn(f"--volume={int(round(65536 * 0.5 * 0.65))}", pa_argv)
        self.assertTrue(pa_argv[-1].endswith("cue-v2-dictate_clipboard.wav"))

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
             mock.patch.object(fogg, "after_start") as m_after:
            self.assertEqual(fogg.cmd_down({**cfg, "keys": {"active_press": "interrupt"}}), 0)
        self.assertEqual(fogg.read("again"), "")
        self.assertFalse(m_after.call_args[0][2])  # carrying is False
        self.assertTrue(t1_done.wait(timeout=4), "turn 1 did not stop promptly on interrupt")
        self.assertEqual(t1_err, [])
        self.assertEqual(fogg.read("carry"), "")
        self.assertEqual(fogg.read("interrupt"), "")

        # Turn 2 now finishes cleanly and answers instead of getting stuck.
        s2 = started_sessions[0]
        with mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "Yes, I'm here."})], {"model_ms": 5})):
            fogg.finish(cfg, session=s2, preheard="Did you get stuck?")
        last = self.server.messages[-1]
        self.assertEqual((last["state"], last["text"]), ("done", "Yes, I'm here."))
        logs = self.logged()
        self.assertTrue(any(e.get("interrupted") and e.get("heard") == "do a slow task" for e in logs))
        self.assertEqual(logs[-1]["heard"], "Did you get stuck?")

    def test_finish_busy_timeout_clears_recording_and_shows_error_not_frozen_transcript(self):
        orig_locked = fogg.locked

        def fast_locked(name, wait=True):
            return orig_locked(name, wait=0.05 if name == "busy" and wait else wait)

        fogg.write("recording", "2000")
        with orig_locked("busy"), \
             mock.patch.object(fogg, "locked", side_effect=fast_locked), \
             mock.patch.object(fogg, "audio_release") as m_rel:
            fogg.finish({}, session="2000", preheard="Did you get stuck?")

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
        with fogg.locked("busy"):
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

    def test_cmd_worker_finally_stops_live_capture_and_clears_orphaned_recording(self):
        fogg.write("recording", "4000")
        cfg = {"voice": {"enabled": False}}
        fake_live = mock.MagicMock()
        fake_live.start.return_value = True
        with mock.patch.object(fogg, "subtitles_enabled", return_value=False), \
             mock.patch.object(fogg, "LiveSubtitles", return_value=fake_live), \
             mock.patch.object(fogg, "routes_of", side_effect=RuntimeError("boom")), \
             mock.patch.object(fogg, "audio_release") as m_rel:
            rc = fogg.cmd_worker(cfg, "4000")
        self.assertEqual(rc, 0)
        fake_live.stop.assert_called_once()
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

    def test_harness_openai_shell_tool_aborts_promptly_on_stop(self):
        # OpenAI/non-Claude harness shell tool kills sleeping subprocess promptly on stop.
        t0 = time.monotonic()
        with self.assertRaises(fogg.TalkedOn):
            fogg._harness_openai_exec_tool(
                {"safety": {"confirm_destructive": False}}, "shell",
                {"command": "sleep 30"}, self.tmp.name,
                stop=lambda: time.monotonic() - t0 > 0.15,
            )
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_cmd_listen_self_heals_stale_recording_and_interrupts_acting_turn_by_wake_word(self):
        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            return array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            ).tobytes()

        # Seed a stale recording file (>5s old, no live worker).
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
        with mock.patch.object(fogg, "release") as m_rel, \
             mock.patch.object(fogg, "start_recording") as m_start:
            self.assertEqual(fogg.cmd_down(cfg), 0)
        m_rel.assert_called_once_with(cfg, latched=True)
        m_start.assert_not_called()
        self.assertEqual(fogg.read("mode"), "ignore")

        # 1b. Already-releasing/claimed recording (quick 2-tap cancel while finalizing) -> deactivates immediately.
        fogg.write("recording", "1000")
        fogg.write("claimed", "1000")
        with mock.patch.object(fogg, "release") as m_rel, \
             mock.patch.object(fogg, "start_recording") as m_start, \
             mock.patch.object(fogg, "audio_release") as m_audio_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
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
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)) as m_start, \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            self.assertEqual(fogg.read("hush"), "stop")
            self.assertEqual(fogg.read("mode"), "barge_hold")
            clock[0] += 80  # quick tap (< tap_ms)
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_start.assert_called_once()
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
        with mock.patch.object(fogg, "start_recording") as m_start:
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
                 mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
                 mock.patch.object(fogg, "after_start"):
                self.assertEqual(fogg.cmd_down(cfg), 0)
                self.assertEqual(fogg.read(marker), "")
                self.assertEqual(fogg.read("mode"), "barge_hold")
                clock[0] += 70
                self.assertEqual(fogg.cmd_up(cfg), 0)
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
        with mock.patch.object(fogg, "start_recording", side_effect=lambda s: (started.append(s), fogg.write("recording", s))), \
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
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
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
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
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
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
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
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            clock[0] += 80
            self.assertEqual(fogg.cmd_up(cfg), 0)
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
             mock.patch.object(fogg, "_endpoint_supports_streaming", return_value=False), \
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
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"), \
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
             mock.patch.object(fogg, "start_recording", side_effect=lambda s: fogg.write("recording", s)), \
             mock.patch.object(fogg, "after_start"):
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
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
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

    def test_double_tap_mute_does_not_pause_other_audio_but_hold_and_latch_do(self):
        import threading

        cfg = self._cfg(tap_ms=250, double_ms=400, double_tap_action="mute_voice")
        fogg.set_voice_persisted(True, cfg)
        clock = [300_000]

        def fake_start(sess):
            fogg.write("recording", sess)

        # 1. Double-tap via cmd_down/cmd_up to mute AND unmute must never call audio_hold.
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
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
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"), \
             mock.patch.object(fogg, "audio_hold") as m_hold:
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
            clock[0] += 160
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
        self.assertFalse(fogg.voice_enabled(cfg))
        m_hold.assert_not_called()

        # 3. Push-to-talk hold (>= tap_ms) acquires audio_hold once tap_ms elapses.
        clock[0] += 2000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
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
        self.assertEqual(shipped["keys"]["active_press"], "interrupt")
        self.assertTrue(shipped["speech"]["orb_always_listen"])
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
        with mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "handle", return_value={"heard": "check disk space", "did": [{"route": "answer", "args": {"text": "634 GB free."}}]}) as m_handle:
            fogg.finish(cfg, session="500001", preheard="check disk space", from_latch=True)
        m_handle.assert_called_once()
        self.assertEqual(m_handle.call_args[0][1], "check disk space")
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(fogg.read_ms("last_tap"), 0)

        # 3. finish(from_latch=True) with stream-confirmed silence cancels immediately without
        #    flashing 'thinking' or showing 'Heard nothing'.
        self.server.messages.clear()
        fogg.remove("last_tap")
        fogg.remove("cancel_at")
        fogg.write("recording", "500002")
        fogg.write("latched", "500002")
        with mock.patch.object(fogg, "now_ms", return_value=505_000), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish(cfg, session="500002", preheard="", from_latch=True, stream_confirmed_empty=True)
        m_handle.assert_not_called()
        self.assertEqual(fogg.read("latched"), "")
        self.assertEqual(fogg.read_ms("cancel_at"), 505_000)
        self.assertEqual(fogg.read_ms("last_tap"), 505_000)
        self.assertEqual([m["state"] for m in self.server.messages], ["idle"])
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")

        # 4. finish(from_latch=True) with empty transcript cancels silently (no 'Heard nothing').
        self.server.messages.clear()
        fogg.remove("last_tap")
        fogg.remove("cancel_at")
        fogg.write("recording", "500003")
        fogg.write("latched", "500003")
        with mock.patch.object(fogg, "now_ms", return_value=508_000), \
             mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "handle") as m_handle:
            fogg.finish(cfg, session="500003", preheard="", from_latch=True, stream_confirmed_empty=False)
        m_handle.assert_not_called()
        self.assertEqual(fogg.read_ms("cancel_at"), 508_000)
        self.assertEqual(fogg.read_ms("last_tap"), 508_000)
        self.assertEqual(self.server.messages[-1]["state"], "idle")
        self.assertEqual(self.server.messages[-1].get("reason"), "cancel")
        self.assertFalse(any(m.get("text") == "Heard nothing" for m in self.server.messages))

        # 5. finish(from_latch=True) with speech submits normally.
        fogg.write("recording", "500004")
        fogg.write("latched", "500004")
        with mock.patch.object(fogg, "focused_window", return_value={}), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "handle", return_value={"heard": "open browser", "did": []}) as m_handle:
            fogg.finish(cfg, session="500004", preheard="open browser", from_latch=True, stream_confirmed_empty=False)
        m_handle.assert_called_once()
        self.assertEqual(m_handle.call_args[0][1], "open browser")

        # 6. cmd_toggle sets `latched` on start, and 2nd press while recording calls release(latched=True).
        clock[0] = 520_000
        fogg.remove("recording")
        fogg.remove("latched")
        fogg.remove("last_tap")
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
            t_sess = fogg.read("recording")
        self.assertEqual(fogg.read("latched"), t_sess)
        clock[0] += 1000
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_toggle(cfg), 0)
        m_rel.assert_called_once_with(cfg, latched=True)

        # 7. Duplicate cmd_down within 120ms while holding (multi-bound chord) keeps active hold intact.
        clock[0] = 530_000
        fogg.remove("recording")
        fogg.remove("latched")
        fogg.remove("last_tap")
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
            hold_sess = fogg.read("recording")
        clock[0] += 25
        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_down(cfg), 0)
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

        def fake_finish(c, brain, s, draft="", preheard="", from_latch=False, stream_confirmed_empty=False, **_kw):
            fin_calls.append({
                "session": s, "draft": draft, "preheard": preheard,
                "from_latch": from_latch, "stream_confirmed_empty": stream_confirmed_empty,
            })
            fogg.remove("recording")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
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


class TestHybridLatchAndSlidingWindow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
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

    def _cfg(self, **key_overrides):
        cfg = fogg.load_config()
        cfg["keys"].update({
            "tap_ms": 250,
            "double_ms": 400,
            "active_press": "deactivate",
            "latch_grace_s": 1.2,
            "latch_gather_s": 2.0,
            **key_overrides,
        })
        return cfg

    def test_live_subtitles_silence_cap_prevents_room_noise_word_erasure_and_eviction(self):
        """Realistic room noise (rms ~0.0022 > old 0.0003) during a 35s pause must not
        re-trigger Whisper, slide/erase words, or bloat/evict earlier speech from _pcm."""
        bps = fogg.RATE * 2
        chunk_samples = 320  # 20ms per read
        room_noise = array.array(
            "h", (int(100 * math.sin(2 * math.pi * 180 * i / fogg.RATE)) for i in range(chunk_samples))
        ).tobytes()
        speech = array.array(
            "h", (int(8000 * math.sin(2 * math.pi * 1000 * i / fogg.RATE)) for i in range(chunk_samples))
        ).tobytes()

        r_fd, w_fd = os.pipe()
        stop_feed = threading.Event()
        stage = {"phase": 0}  # 0: initial speech, 1: 35s room noise, 2: second speech, 3: done

        def write_chunks(chunk, count):
            for _ in range(count):
                if stop_feed.is_set():
                    return
                os.write(w_fd, chunk)

        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = os.fdopen(r_fd, "rb", buffering=0)
        fake_proc.terminate.side_effect = stop_feed.set
        fake_proc.wait.return_value = 0

        infer_calls = []

        def fake_infer(url, pcm, hint="", timeout=4.0, pad_s=0.15):
            infer_calls.append(len(pcm))
            if stage["phase"] < 2:
                return "Switch T3 Code back to Ocean"
            # Pause-committed segment 2 sends only the new clause (~0.6-0.9s); finalize() sends full audio (>2.5s).
            if len(pcm) < int(bps * 2.0):
                return "and keep it"
            return "Switch T3 Code back to Ocean and keep it"

        sess = "sil-cap-1"
        fogg.write("recording", sess)
        cfg = self._cfg()
        cfg["subtitles"]["interval_ms"] = 60
        cfg["subtitles"]["min_audio_ms"] = 140
        cfg["subtitles"]["device"] = "@DEFAULT_SOURCE@"

        try:
            with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch.object(fogg, "_endpoint_supports_streaming", return_value=False), \
                 mock.patch.object(fogg, "_effective_stt_interval_ms", return_value=60), \
                 mock.patch.object(fogg, "best_mic_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch("subprocess.Popen", return_value=fake_proc), \
                 mock.patch.object(fogg, "whisper_infer_url", side_effect=fake_infer):
                live = fogg.LiveSubtitles(cfg, sess, emit_partials=True, max_seconds=35)
                self.assertTrue(live.start())

                # 1. Calibrate on 200ms room noise, then speak 2.0s.
                write_chunks(room_noise, 10)
                write_chunks(speech, 100)
                deadline = time.monotonic() + 2.0
                while live.last_text != "Switch T3 Code back to Ocean" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(live.last_text, "Switch T3 Code back to Ocean")
                self.assertTrue(live.has_speech())
                self.assertLess(live.silence_seconds(), 0.2)

                # 2. Feed 35s of realistic room noise (enough to have triggered 30s sliding window
                #    AND 35s ring-buffer eviction before this fix).
                stage["phase"] = 1
                write_chunks(room_noise, 35 * 50)
                deadline = time.monotonic() + 2.0
                while live.silence_seconds() < 34.0 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertGreaterEqual(live.silence_seconds(), 34.0)
                # Wait for the single trailing flush + pause-commit to settle before asserting idle silence.
                settle_deadline = time.monotonic() + 2.0
                while time.monotonic() < settle_deadline:
                    with live._lock:
                        if live._committed_text == "Switch T3 Code back to Ocean":
                            break
                    time.sleep(0.02)
                calls_after_settle = len(infer_calls)
                time.sleep(0.25)
                # Zero extra Whisper calls while silent, and buffer stayed capped (~2s speech + 1.6s silence).
                self.assertEqual(len(infer_calls), calls_after_settle)
                with live._lock:
                    pcm_secs = len(live._pcm) / float(bps)
                self.assertLess(pcm_secs, 5.0, f"silence must not bloat _pcm (got {pcm_secs:.1f}s)")
                self.assertEqual(live.last_text, "Switch T3 Code back to Ocean")

                # 3. Speak again: silence resets to 0 immediately, pre-roll flushes, new words stream.
                stage["phase"] = 2
                write_chunks(speech, 30)
                deadline = time.monotonic() + 2.0
                while live.last_text != "Switch T3 Code back to Ocean and keep it" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(live.last_text, "Switch T3 Code back to Ocean and keep it")
                self.assertLess(live.silence_seconds(), 0.2)

                final = live.finalize()
                self.assertEqual(final, "Switch T3 Code back to Ocean and keep it")
        finally:
            stop_feed.set()
            try:
                os.close(w_fd)
            except OSError:
                pass

    def test_worker_hybrid_latched_pause_gathers_resets_on_voice_and_auto_submits(self):
        """Option 3 Hybrid: latched recording never gathers on empty silence, gathers after
        latch_grace_s once spoken, resets immediately if speech resumes, and auto-submits
        after latch_grace_s + latch_gather_s with no tap_send flash."""
        cfg = self._cfg(latch_grace_s=1.2, latch_gather_s=2.0)
        sess = "hybrid-1"
        clock = [700_000]
        fogg.write("recording", sess)
        fogg.write("latched", sess)
        fogg.write("last_tap", 700_000)

        live_state = {"text": "", "silence": 5.0}

        class _FakeLive:
            def __init__(self, *args, **kwargs):
                self.final_ok = True

            @property
            def last_text(self):
                return live_state["text"]

            def start(self):
                return True

            def alive(self):
                return True

            def silence_seconds(self):
                return live_state["silence"]

            def stop(self):
                return self.last_text

            def finalize(self):
                self.final_ok = True
                return self.last_text

        fin_calls = []

        def fake_finish(c, brain, s, draft="", preheard="", from_latch=False, stream_confirmed_empty=False, **_kw):
            fin_calls.append({"session": s, "preheard": preheard, "from_latch": from_latch})
            fogg.remove("recording")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "subtitles_enabled", return_value=True), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "finish", side_effect=fake_finish):
            t = threading.Thread(target=fogg.cmd_worker, args=(cfg, sess), daemon=True)
            t.start()
            clock[0] += 450
            deadline = time.monotonic() + 1.5
            while not any(m.get("state") == "latched" for m in self.server.messages) and time.monotonic() < deadline:
                time.sleep(0.01)

            # Empty silence (last_text == "") must NEVER start gather or auto-submit.
            time.sleep(0.08)
            self.assertEqual(fin_calls, [])
            self.assertFalse(any("gather_ms" in m for m in self.server.messages if m.get("state") == "latched"))

            # User speaks then pauses past latch_grace_s (1.2s) -> overlay receives gather_ms.
            live_state["text"] = "Check GPU fans"
            live_state["silence"] = 1.4
            deadline = time.monotonic() + 1.5
            while not any(m.get("gather_ms", 0) > 0 for m in self.server.messages if m.get("state") == "latched") and time.monotonic() < deadline:
                time.sleep(0.01)
            gather_msgs = [m for m in self.server.messages if m.get("state") == "latched" and m.get("gather_ms", 0) > 0]
            self.assertEqual(len(gather_msgs), 1)
            self.assertEqual(gather_msgs[0]["gather_total_ms"], 2000)

            # User speaks again -> silence drops to 0 -> overlay receives gather_ms: 0 immediately.
            live_state["text"] = "Check GPU fans after suspend"
            live_state["silence"] = 0.0
            deadline = time.monotonic() + 1.5
            while not any(m.get("gather_ms") == 0 for m in self.server.messages if m.get("state") == "latched") and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(any(m.get("gather_ms") == 0 for m in self.server.messages if m.get("state") == "latched"))
            self.assertEqual(fin_calls, [])

            # Final pause crosses grace + gather (3.2s) -> auto-submits cleanly without tap_send flash.
            live_state["silence"] = 3.25
            t.join(timeout=2.0)

        self.assertEqual(len(fin_calls), 1)
        self.assertTrue(fin_calls[0]["from_latch"])
        self.assertEqual(fin_calls[0]["preheard"], "Check GPU fans after suspend")
        thinking_msgs = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(thinking_msgs)
        self.assertFalse(thinking_msgs[-1].get("tap_send"))

    def test_worker_hybrid_early_tap_sets_tap_send_and_shader_qml_pure_orb_vibe(self):
        """Early second tap during gather submits with tap_send=True, dictation stays manual,
        and SparkOverlay.qml + spark.frag implement pure orb vibes with no outer chrome."""
        cfg = self._cfg(latch_grace_s=1.2, latch_gather_s=2.0)
        sess = "hybrid-tap-1"
        clock = [800_000]
        fogg.write("recording", sess)
        fogg.write("latched", sess)
        fogg.write("last_tap", 800_000)

        class _FakeLive:
            def __init__(self, *args, **kwargs):
                self.last_text = "Check GPU fans"
                self.final_ok = True

            def start(self):
                return True

            def alive(self):
                return True

            def silence_seconds(self):
                return 1.8  # mid-gather (between 1.2s and 3.2s)

            def stop(self):
                return self.last_text

            def finalize(self):
                return self.last_text

        fin_calls = []

        def fake_finish(c, brain, s, draft="", preheard="", from_latch=False, stream_confirmed_empty=False, **_kw):
            fin_calls.append({"session": s, "from_latch": from_latch})
            fogg.remove("recording")

        with mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
             mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "subtitles_enabled", return_value=True), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "finish", side_effect=fake_finish):
            t = threading.Thread(target=fogg.cmd_worker, args=(cfg, sess), daemon=True)
            t.start()
            deadline = time.monotonic() + 1.5
            while not any(m.get("gather_ms", 0) > 0 for m in self.server.messages if m.get("state") == "latched") and time.monotonic() < deadline:
                time.sleep(0.01)
            fogg.write("release", f"{sess} latch")
            t.join(timeout=2.0)

        self.assertEqual(len(fin_calls), 1)
        self.assertTrue(fin_calls[0]["from_latch"])
        thinking_msgs = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(thinking_msgs and thinking_msgs[-1].get("tap_send") is True)

        # Verify pure orb shader & QML wiring (zero external rings/pills added).
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as fh:
            frag = fh.read()
        for sym in ("float poise;", "float gather;", "float spin;", "TWIST", "DRAW"):
            self.assertIn(sym, frag)
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        for sym in ("property real poise:", "property real gather:", "property real spin:",
                    "gather_ms", "tapFlashAnim", "m.tap_send"):
            self.assertIn(sym, qml)
        self.assertTrue(os.path.isfile(os.path.join(HERE, "overlay", "spark.frag.qsb")))


class TestMultiTaskFocusAndNonInterruptingDictation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src, \
                open(self.cfg_path, "w", encoding="utf-8") as dst:
            dst.write(src.read())
        self.overlay_calls = []
        self.overlay_msgs = []
        self.patchers = [
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "SOCK", os.path.join(self.run_dir, "overlay.sock")),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: (self.overlay_calls.append((st, kw)) or True)),
            mock.patch.object(fogg, "overlay_send", side_effect=lambda msg: (self.overlay_msgs.append(dict(msg)) or True)),
            mock.patch.object(fogg, "overlay_start", return_value=True),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
            mock.patch.object(fogg, "audio_hold", lambda *a, **kw: None),
            mock.patch.object(fogg, "audio_release", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def _seed_tasks(self, entries, focused_id=""):
        now = time.time()
        items = []
        for idx, e in enumerate(entries):
            items.append({
                "id": e["id"],
                "pid": os.getpid(),
                "seat": e.get("seat", idx),
                "task": e.get("task", e["label"]),
                "heard": e.get("heard", e["label"]),
                "label": e["label"],
                "mode": e.get("mode", "background"),
                "state": e.get("state", "running"),
                "vibe": e.get("vibe", ""),
                "queue": list(e.get("queue", [])),
                "slot_id": e.get("slot_id", ""),
                "progress": e.get("progress", "Working on it…"),
                "started_at": now - (len(entries) - idx) * 10,
            })
        with fogg.locked("tasks.lock"):
            fogg._tasks_save(items)
            st = {
                "focused": focused_id or items[-1]["id"],
                "stack": [t["id"] for t in items],
                "route_seq": 0,
                "lingering": [],
            }
            fogg._task_focus_save_locked(st)

    def test_vibe_classification_and_focus_stack_switching(self):
        self.assertEqual(fogg._infer_task_vibe("Editing core.py…"), "code")
        self.assertEqual(fogg._infer_task_vibe("Running: pytest -q"), "code")
        self.assertEqual(fogg._infer_task_vibe("Inspecting PipeWire journal…"), "scan")
        self.assertEqual(fogg._infer_task_vibe("Searching: auth"), "scan")
        self.assertEqual(fogg._infer_task_vibe("Waiting for approval: Bash"), "ask")
        self.assertEqual(fogg._infer_task_vibe("Thinking…"), "")

        cfg = fogg.load_config()
        # Seed two Tier-1 slots and two running tasks bound to those slots.
        fogg.memory_update_slot(cfg, slot_id="slotA", goal="Refactor auth", status="in_progress")
        fogg.memory_update_slot(cfg, slot_id="slotB", goal="Check Bluetooth", status="in_progress")
        self._seed_tasks([
            {"id": "taskA", "label": "Refactor auth", "progress": "Editing core.py…", "vibe": "code", "slot_id": "slotA"},
            {"id": "taskB", "label": "Check Bluetooth", "progress": "Inspecting Bluetooth logs", "vibe": "scan", "slot_id": "slotB"},
        ], focused_id="taskB")

        self.assertEqual(fogg._task_focused_id(), "taskB")
        ctx = fogg.running_tasks_context()
        self.assertIn("#1 [taskA]", ctx)
        self.assertIn("#2 [taskB] [FOCUSED]", ctx)

        # Switch focus back to first task via ordinal ("1") -> updates focused_task_id, pins slotA, sends focus route_fx & overlay thinking.
        self.overlay_calls.clear()
        self.overlay_msgs.clear()
        chosen = fogg.task_focus(cfg, "1")
        self.assertEqual(chosen["id"], "taskA")
        self.assertEqual(fogg._task_focused_id(), "taskA")
        self.assertEqual(fogg.memory_focused_slot_id(), "slotA")
        self.assertEqual(fogg.memory_select_slot(cfg)["id"], "slotA")

        tc = [m for m in self.overlay_msgs if m.get("state") == "tasks_changed"]
        self.assertTrue(tc)
        self.assertEqual(tc[-1]["focused_task_id"], "taskA")
        self.assertEqual(tc[-1]["route_fx"]["kind"], "focus")
        self.assertEqual(tc[-1]["route_fx"]["task_id"], "taskA")
        self.assertEqual(self.overlay_calls[-1][0], "thinking")
        self.assertEqual(self.overlay_calls[-1][1].get("task_id"), "taskA")
        self.assertEqual(self.overlay_calls[-1][1].get("vibe"), "code")

        # Cycle with "next" wraps cleanly to taskB.
        nxt = fogg.task_focus(cfg, "next")
        self.assertEqual(nxt["id"], "taskB")
        self.assertEqual(fogg._task_focused_id(), "taskB")

    def test_left_alt_dictation_does_not_interrupt_running_agent_task_and_restores_on_cancel(self):
        cfg = fogg.load_config()
        self._seed_tasks([
            {"id": "taskA", "label": "Refactor auth", "mode": "foreground", "progress": "Editing core.py…", "vibe": "code"},
        ], focused_id="taskA")
        fogg.write("stage", "acting 999999")

        # Hold `busy` to simulate an in-flight foreground harness turn.
        with fogg.locked("busy", wait=False):
            with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch.object(fogg, "focused_window", return_value={"address": "0x1", "class": "foot"}), \
                 mock.patch.object(fogg, "spawn"):
                rc = fogg.cmd_dictate_down(cfg)
            self.assertEqual(rc, 0)
            # Crucially, Left Alt did NOT write an interrupt marker for the running task!
            self.assertEqual(fogg.read("interrupt"), "")
            self.assertEqual(fogg.read("rec_kind"), "dictate")

        # Finishing dictation while a task is alive uses the snappy lock-in beat so Spark melts right back to Task A.
        sess = fogg.read("recording")
        self.overlay_calls.clear()
        with mock.patch.object(fogg, "type_text"):
            fogg._finish_dictation(cfg, session=sess, text="hello world")
        self.assertEqual(self.overlay_calls[-1][0], "done")
        self.assertEqual(self.overlay_calls[-1][1].get("mode"), "dictate")
        self.assertEqual(self.overlay_calls[-1][1].get("kind"), "lock")
        self.assertEqual(self.overlay_calls[-1][1].get("hold"), fogg.DICTATE_LOCK_IN_MS)

        # Cancelling dictation immediately restores Task A on the Spark instead of going idle.
        fogg.write("recording", "12345")
        fogg.write("rec_kind", "dictate")
        self.overlay_calls.clear()
        fogg.cmd_dictate_cancel(cfg)
        self.assertEqual(self.overlay_calls[-1][0], "thinking")
        self.assertEqual(self.overlay_calls[-1][1].get("task_id"), "taskA")

    def test_task_queue_and_steer_emit_route_fx_and_persist_state(self):
        cfg = fogg.load_config()
        self._seed_tasks([
            {"id": "taskA", "label": "Refactor auth", "progress": "Editing core.py…", "vibe": "code"},
        ], focused_id="taskA")

        # Queue a follow-up onto focused task.
        self.overlay_msgs.clear()
        res_q = fogg.task_run(cfg, op="queue", message="Also run pytest")
        self.assertIn("Queued", res_q["label"])
        snap = fogg.tasks_snapshot()
        self.assertEqual(snap[0]["queued"], 1)
        tc_q = [m for m in self.overlay_msgs if m.get("state") == "tasks_changed"]
        self.assertEqual(tc_q[-1]["route_fx"]["kind"], "queue")
        self.assertEqual(tc_q[-1]["route_fx"]["task_id"], "taskA")
        self.assertEqual(fogg._task_pop_queue("taskA"), "Also run pytest")
        self.assertEqual(fogg.tasks_snapshot()[0]["queued"], 0)

        # Steer redirects task and emits steer route_fx (mock os.kill so we don't signal test runner).
        import signal
        self.overlay_msgs.clear()
        with mock.patch("os.kill") as m_kill:
            res_s = fogg.task_run(cfg, op="steer", target="taskA", message="Use port 8080 instead")
        self.assertIn("Redirected", res_s["label"])
        sigusr1_calls = [c for c in m_kill.call_args_list if c.args == (os.getpid(), signal.SIGUSR1)]
        self.assertEqual(len(sigusr1_calls), 1)
        tc_s = [m for m in self.overlay_msgs if m.get("state") == "tasks_changed"]
        self.assertEqual(tc_s[-1]["route_fx"]["kind"], "steer")
        self.assertEqual(tc_s[-1]["route_fx"]["task_id"], "taskA")
        self.assertEqual(fogg._task_pop_steer("taskA"), "Use port 8080 instead")

    def test_config_task_route_supports_focus_queue_steer(self):
        cfg = fogg.load_config()
        routes = fogg.routes_of(cfg)
        task_route = routes["task"]
        op_map = task_route["args"]["op"]["map"]
        self.assertEqual(op_map["focus"], "focus")
        self.assertEqual(op_map["queue"], "queue")
        self.assertEqual(op_map["steer"], "steer")
        self.assertIn("message", task_route["args"])

    def test_default_alt_press_opens_new_session_instead_of_closing(self):
        cfg = fogg.load_config()
        self.assertEqual(fogg.keys_settings(cfg)["active_press"], "interrupt")
        self.assertTrue(fogg.speech_settings(cfg)["orb_always_listen"])

        started = []

        def fake_start(sess):
            started.append(sess)
            fogg.write("recording", sess)

        # 1. While speaking: pressing Alt stops TTS and starts a new listening session (never closes).
        fogg.write("speaking", f"{os.getpid()} answer\nHello world")
        with mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
        self.assertEqual(len(started), 1)
        self.assertEqual(fogg.read("hush"), "stop")
        self.assertEqual(fogg.read("mode"), "started")
        fogg.remove("recording")
        fogg.remove("mode")
        fogg.remove("speaking")
        fogg.remove("hush")

        # 2. While awaiting follow-up/reply_listen: pressing Alt starts a new session directly.
        fogg.write("followup", "6.00")
        fogg.write("reply_listen", "reply-123")
        fogg.remove("last_tap")
        with mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
        self.assertEqual(len(started), 2)
        self.assertEqual(fogg.read("followup"), "")
        self.assertEqual(fogg.read("reply_listen"), "")
        self.assertEqual(fogg.read("mode"), "started")
        fogg.remove("recording")
        fogg.remove("mode")

        # 3. While a foreground task is running: pressing Alt interrupts (backgrounds, not aborts) and listens.
        self._seed_tasks([
            {"id": "taskA", "label": "Save calibration", "progress": "Writing config…", "mode": "foreground"},
        ], focused_id="taskA")
        fogg.write("stage", "acting 5555")
        fogg.remove("last_tap")
        with fogg.locked("busy"), \
             mock.patch.object(fogg, "start_recording", side_effect=fake_start), \
             mock.patch.object(fogg, "after_start"):
            self.assertEqual(fogg.cmd_down(cfg), 0)
        self.assertEqual(len(started), 3)
        self.assertEqual(fogg.read("interrupt"), "5555")
        self.assertFalse(fogg._is_abort_interrupt("5555"))
        fogg.remove("recording")
        fogg.remove("mode")
        fogg.remove("stage")
        fogg.remove("interrupt")

    def test_orb_always_listen_captures_without_alt_or_wake_and_backgrounds_task(self):
        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            return array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            ).tobytes()

        cfg = fogg.load_config()
        cfg.setdefault("speech", {})["stream"] = False
        cfg["speech"]["orb_always_listen"] = True
        cfg.setdefault("wake", {}).update({
            "words": ["fogg", "fog"],
            "device": fogg.AEC_SOURCE,
            "loudness": 2.0,
            "min_level": 0.0003,
            "pause_s": 0.25,
            "unfinished_s": 0.0,
        })
        self._seed_tasks([
            {"id": "taskA", "label": "Save calibration", "progress": "Working…", "mode": "foreground"},
        ], focused_id="taskA")
        fogg.write("stage", "acting 7777")

        # Noise burst (ignored silently without touching the running task),
        # followed by real speech with no wake word -> backgrounds foreground task & returns heard.
        audio_bytes = (
            tone_frames(6, 2)       # calibration silence
            + tone_frames(10, 260)  # brief noise click
            + tone_frames(18, 2)    # pause -> tentative rejects noise
            + tone_frames(18, 260)  # user speaks a new request (no wake word!)
            + tone_frames(12, 2)    # pause -> finalizes
        )
        fake_proc = mock.MagicMock()
        fake_proc.stdout = io.BytesIO(audio_bytes)
        fake_proc.poll.return_value = None

        transcripts = iter([
            "",                         # noise burst check -> rejected
            "start a new backup task",  # tentative confirms real speech!
            "start a new backup task",  # awake finalize
        ])

        spark = mock.MagicMock()
        stop_ev = threading.Event()
        pid_str = str(os.getpid())
        fogg.write("orb_listen", pid_str)

        with mock.patch("subprocess.Popen", return_value=fake_proc), \
             mock.patch.object(fogg, "whisper_infer_url", side_effect=lambda *_a, **_k: next(transcripts, "")), \
             mock.patch.object(fogg, "ready_brain", return_value=None):
            w = fogg._reply_listen_settings(cfg)
            status, text, woke, brain = fogg._run_orb_capture_once(
                cfg, pid_str, [0], spark, "http://127.0.0.1:8179/inference",
                w, fogg.wake_pattern(w["words"]), stop_ev,
            )

        self.assertEqual(status, "heard")
        self.assertEqual(text, "start a new backup task")
        self.assertFalse(woke)
        self.assertIsNone(brain)
        # Foreground task was interrupted cleanly (backgrounded, NOT aborted).
        self.assertEqual(fogg.read("interrupt"), "7777")
        self.assertFalse(fogg._is_abort_interrupt("7777"))
        # Orb transitioned to listening once real speech was confirmed.
        sent_states = [c.args[0].get("state") for c in spark.send.call_args_list if c.args and isinstance(c.args[0], dict)]
        self.assertIn("listening", sent_states)
        fogg.remove("stage")
        fogg.remove("interrupt")
        fogg.remove("orb_listen")

    def test_orb_listen_yields_when_recording_or_speaking_and_restore_on_timeout(self):
        cfg = fogg.load_config()
        self._seed_tasks([
            {"id": "taskA", "label": "Build project", "progress": "Compiling…", "mode": "background"},
        ], focused_id="taskA")
        self.assertFalse(fogg._orb_should_yield())

        fogg.write("recording", "9999")
        self.assertTrue(fogg._orb_should_yield())
        fogg.remove("recording")

        fogg.write("reply_listen", "reply-9999")
        self.assertTrue(fogg._orb_should_yield())
        fogg.remove("reply_listen")

        # When tasks are running, _restore_or_idle restores the focused task orb instead of sending idle.
        spark = mock.MagicMock()
        self.overlay_calls.clear()
        with mock.patch.object(fogg, "ensure_orb_listener", return_value=True) as m_ens:
            fogg._restore_or_idle(cfg, spark, reason="timeout")
        spark.send.assert_not_called()
        m_ens.assert_called_once_with(cfg)
        self.assertEqual(self.overlay_calls[-1][0], "thinking")
        self.assertEqual(self.overlay_calls[-1][1].get("task_id"), "taskA")

        # With no live tasks, _restore_or_idle fades to idle with reason="timeout".
        fogg._tasks_save([])
        spark.reset_mock()
        fogg._restore_or_idle(cfg, spark, reason="timeout")
        spark.send.assert_called_once_with({"state": "idle", "reason": "timeout"})

if __name__ == "__main__":
    unittest.main()
