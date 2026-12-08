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

if __name__ == "__main__":
    unittest.main()
