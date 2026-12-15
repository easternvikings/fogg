"""Cross-feature integration tests: Repo-Aware Auto-Hotwords + Clean Dictation."""

import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from fogg_core import repo_vocab
from tests._helpers import FakeOverlayServer, fogg


def _create_fixture_repo(root: str, branch: str = "feat/zephyr-hotwords") -> None:
    git_dir = os.path.join(root, ".git")
    os.makedirs(os.path.join(git_dir, "refs", "heads", "feat"), exist_ok=True)
    with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as fh:
        fh.write(f"ref: refs/heads/{branch}\n")
    with open(os.path.join(git_dir, "refs", "heads", *branch.split("/")), "w", encoding="utf-8") as fh:
        fh.write("0123456789abcdef0123456789abcdef01234567\n")
    with open(os.path.join(root, "pyproject.toml"), "w", encoding="utf-8") as fh:
        fh.write(
            '[project]\n'
            'name = "zephyr-engine"\n'
            'dependencies = ["pydantic>=2.9", "fastapi>=0.115"]\n'
        )
    src_dir = os.path.join(root, "src")
    os.makedirs(src_dir, exist_ok=True)
    with open(os.path.join(src_dir, "synthesizer.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "class ZephyrSynthesizer:\n"
            "    pass\n\n"
            "class KrokoZipformer:\n"
            "    pass\n"
        )


class RepoVocabCleanDictationIntegrationTests(unittest.TestCase):
    def setUp(self):
        repo_vocab.clear_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-rv-cd-int-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.repo_dir = os.path.join(self.tmp.name, "zephyr-engine")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        _create_fixture_repo(self.repo_dir)

        self.server = FakeOverlayServer(os.path.join(self.run_dir, "overlay.sock"))
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=self.server.sock_path,
            _dictate_cue=lambda *a, **kw: None,
            audio_release=lambda *a, **kw: None,
            _schedule_audio_release=lambda *a, **kw: None,
            log_event=lambda *a, **kw: None,
            desktop_apps=lambda: [{"name": "Firefox"}, {"name": "Spotify"}],
        )
        self.patcher.start()
        self.term_window = {
            "class": "foot",
            "title": f"zsh — {self.repo_dir}",
            "address": "0xfeedface",
            "pid": 0,
            "xwayland": False,
            "tags": ["terminal"],
        }

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        repo_vocab.clear_cache()
        self.tmp.cleanup()

    def test_dictate_worker_boosts_repo_hotwords_and_preserves_terms_through_clean_llm(self):
        cfg = fogg.load_config()
        cfg["vocabulary"]["enabled"] = True
        cfg["vocabulary"]["include_repo"] = True
        cfg["vocabulary"]["include_apps"] = True
        cfg["vocabulary"]["words"] = ["Fogg", "PipeWire"]
        cfg["vocabulary"]["replacements"] = {"pipe wire": "PipeWire"}
        cfg["dictation"]["clean"] = True
        cfg["dictation"]["clean_mode"] = "llm"
        cfg["dictation"]["clean_allow_cloud"] = True
        cfg["dictation"]["clean_provider"] = "local"
        cfg["dictation"]["clean_model"] = "llama3.2"
        cfg["dictation"]["clean_profile"] = "auto"
        cfg["dictation"]["output"] = "type"
        cfg["dictation"]["live_type"] = True
        cfg["dictation"]["trailing"] = ""
        cfg["subtitles"]["backend"] = "transducer"

        sess = "424242"
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        fogg.write("release", sess)
        fogg.write("dictate_target", json.dumps(self.term_window))
        fogg.write("dictate_ep", json.dumps({
            "session": sess,
            "endpoint": "http://127.0.0.1:8179/inference",
            "streaming": True,
            "loaded": True,
        }))

        captured_hotwords = {}
        captured_prompts = {}
        captured_window = {}
        typed = []

        class _FakeStreamClient:
            def __init__(self, url, timeout=4.0):
                self.hotwords_active = False

            def start(self, *, sample_rate=16000, hotwords=None, timeout=None):
                captured_hotwords["hotwords"] = list(hotwords or [])
                self.hotwords_active = True
                return True

            def send_chunk(self, pcm):
                return "um update zephyrsynthesizer"

            def finish(self, trailing=b"", timeout=None):
                return "um, check the the zephyrsynthesizer and pipe wire on krokozipformer"

            def cancel(self):
                pass

            def close(self):
                pass

        orig_live_cls = fogg.LiveSubtitles

        class _HookedLive(orig_live_cls):
            def __init__(self, c, s, **kw):
                captured_window["window"] = kw.get("window")
                super().__init__(c, s, **kw)

            def start(self):
                self._endpoint = "http://127.0.0.1:8179/inference"
                self._streaming_mode = True
                self._stream_pending.extend(b"\x01\x02" * 2000)
                self._chunk_ready.set()
                self._worker = threading.Thread(target=self._infer_loop_streaming, daemon=True)
                self._worker.start()
                deadline = time.monotonic() + 2.0
                while "hotwords" not in captured_hotwords and time.monotonic() < deadline:
                    time.sleep(0.01)
                return True

        def _fake_ask(c, sys_prompt, user_prompt, **kw):
            captured_prompts["system"] = sys_prompt
            captured_prompts["user"] = user_prompt
            # Simulate an LLM that cleans fillers/stutters but accidentally lowercases technical terms.
            return "Check the zephyrsynthesizer and pipewire on krokozipformer.", {"provider": "local", "model": "llama3.2"}

        with mock.patch.object(fogg, "LiveSubtitles", _HookedLive), \
             mock.patch.object(fogg, "TransducerStreamClient", _FakeStreamClient), \
             mock.patch.object(fogg, "LiveCursorTyper", side_effect=AssertionError("LiveCursorTyper must not run when clean=True")), \
             mock.patch.object(fogg, "_start_deferred_dictate_audio_hold", return_value=None), \
             mock.patch.object(fogg, "prewarm_voice_models", return_value=None), \
             mock.patch.object(fogg, "ask_text", side_effect=_fake_ask), \
             mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append(t)):
            rc = fogg.cmd_dictate_worker(cfg, sess)

        self.assertEqual(rc, 0)
        # 1. `cmd_dictate_worker` passed `target_win` straight into `LiveSubtitles`.
        self.assertEqual(captured_window["window"], self.term_window)

        # 2. STT hotwords prioritized: user words > repo terms > app names.
        hw = captured_hotwords["hotwords"]
        self.assertEqual(hw[:2], ["Fogg", "PipeWire"])
        hw_low = [w.lower() for w in hw]
        self.assertIn("zephyrsynthesizer", hw_low)
        self.assertIn("krokozipformer", hw_low)
        self.assertIn("pydantic", hw_low)
        self.assertIn("firefox", hw_low)
        self.assertLess(hw_low.index("zephyrsynthesizer"), hw_low.index("firefox"))

        # 3. Clean Dictation received the code profile and project vocab terms in the prompt.
        self.assertIn("terminal, IDE", captured_prompts["system"])
        self.assertIn("ZephyrSynthesizer", captured_prompts["system"])
        self.assertIn("PipeWire", captured_prompts["system"])

        # 4. Even though the LLM lowercased repo & user terms, post-pass vocabulary restored exact casing.
        self.assertEqual(typed, ["Check the ZephyrSynthesizer and PipeWire on KrokoZipformer."])

        # 5. Overlay showed "Polishing…" (`kind="clean"`) before lock-in.
        thinking = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(any(m.get("kind") == "clean" and m.get("text") == "Polishing…" for m in thinking))

    def test_clean_dictation_timeout_fallback_preserves_repo_canonical_terms(self):
        cfg = fogg.load_config()
        cfg["vocabulary"]["enabled"] = True
        cfg["vocabulary"]["include_repo"] = True
        cfg["vocabulary"]["words"] = ["Fogg", "PipeWire"]
        cfg["dictation"]["clean"] = True
        cfg["dictation"]["clean_mode"] = "llm"
        cfg["dictation"]["clean_allow_cloud"] = True
        cfg["dictation"]["clean_provider"] = "local"
        cfg["dictation"]["clean_profile"] = "auto"
        cfg["dictation"]["output"] = "type"

        sess = "515151"
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        fogg.write("dictate_target", json.dumps(self.term_window))
        typed = []

        with mock.patch.object(fogg, "ask_text", side_effect=TimeoutError("llm timed out")), \
             mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append(t)):
            fogg._finish_dictation(
                cfg,
                session=sess,
                text="um, fix the the zephyrsynthesizer and krokozipformer on pipewire",
            )

        self.assertEqual(typed, ["Fix the ZephyrSynthesizer and KrokoZipformer on PipeWire"])

    def test_shared_config_reload_and_cli_status_synergy(self):
        cfg_path = os.path.join(self.cfg_dir, "config.toml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(
                "# user header\n"
                "[dictation]\n"
                "clean = false\n"
                "clean_mode = \"rules\"\n"
                "\n"
                "[vocabulary]\n"
                "enabled = true\n"
                "include_repo = true\n"
                "repo_max_words = 32\n"
                "words = [\"Fogg\", \"PipeWire\"]\n"
            )

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}), \
             mock.patch.object(fogg, "focused_window", return_value=self.term_window):
            # Enable clean dictation & scan repo via CLI on the same config file.
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(fogg.cmd_dictate(fogg.load_config(), ["clean", "on"]), 0)
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["repo", "scan", self.repo_dir]), 0)

            reloaded = fogg.load_config()
            self.assertTrue(fogg.dictation_settings(reloaded)["clean"])
            self.assertTrue(fogg.vocabulary_settings(reloaded)["include_repo"])
            self.assertEqual(fogg.vocabulary_settings(reloaded)["repo_max_words"], 32)

            # Status outputs reflect both features cleanly.
            st_out = io.StringIO()
            with mock.patch("sys.stdout", st_out):
                self.assertEqual(fogg.cmd_dictate(reloaded, ["status"]), 0)
                self.assertEqual(fogg.cmd_vocab(reloaded, ["repo", "status"]), 0)
            st_text = st_out.getvalue()
            self.assertIn("clean dictation on", st_text.lower())
            self.assertIn("Repo-aware auto-hotwords: on", st_text)
            self.assertIn("ZephyrSynthesizer", st_text)

            # CLI dry-run clean test preserves active repo canonical terms too.
            dry_out = io.StringIO()
            dry_err = io.StringIO()
            with mock.patch("sys.stdout", dry_out), mock.patch("sys.stderr", dry_err):
                rc = fogg.cmd_dictate(
                    reloaded,
                    ["clean", "test", "--mode", "rules", "um,", "inspect", "the", "the", "zephyrsynthesizer", "module"],
                )
            self.assertEqual(rc, 0)
            self.assertEqual(dry_out.getvalue().strip(), "Inspect the ZephyrSynthesizer module")
            self.assertIn("profile=code", dry_err.getvalue())

            with open(cfg_path, encoding="utf-8") as fh:
                self.assertIn("# user header", fh.read())


if __name__ == "__main__":
    unittest.main()
