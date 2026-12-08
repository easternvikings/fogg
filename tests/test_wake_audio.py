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
            # With default GPU idle-unload enabled (>0), wake stays on its own CPU server.
            cfg_default = {"subtitles": {"url": "http://127.0.0.1:8179/inference"}}
            w_default = fogg.wake_settings(cfg_default)
            with mock.patch.object(fogg, "_tcp_open", return_value=True):
                self.assertIsNone(fogg.wake_whisper_url(cfg_default, w_default))

            # With GPU idle-unload disabled (0 = never), wake reuses warm GPU subtitles server.
            cfg = {"speech": {"idle_unload_s": 0}, "subtitles": {"url": "http://127.0.0.1:8179/inference"}}
            w = fogg.wake_settings(cfg)
            with mock.patch.object(fogg, "_tcp_open", return_value=True):
                self.assertEqual(fogg.wake_whisper_url(cfg, w), "http://127.0.0.1:8179/inference")
            with mock.patch.object(fogg, "_tcp_open", return_value=False):
                self.assertIsNone(fogg.wake_whisper_url(cfg, w))

            # Explicit gpu=False disables shared GPU STT reuse even when idle_unload_s=0.
            cfg_cpu = {"speech": {"idle_unload_s": 0}, "wake": {"gpu": False}, "subtitles": {"url": "http://127.0.0.1:8179/inference"}}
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

if __name__ == "__main__":
    unittest.main()
