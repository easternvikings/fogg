"""Offline unit & integration tests for opt-in Clean Dictation post-pass."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock

from tests._helpers import FakeOverlayServer, HERE, fogg
from fogg_core import clean_dictation as cd


class RulesCleanTests(unittest.TestCase):
    def test_removes_fillers_stutters_and_fixes_spacing(self):
        self.assertEqual(cd.rules_clean("Um, hello world."), "Hello world.")
        self.assertEqual(cd.rules_clean("uh... check the logs"), "Check the logs")
        self.assertEqual(cd.rules_clean("check, uh, the logs"), "check the logs")
        self.assertEqual(cd.rules_clean("we we need to to fix the the bug"), "we need to fix the bug")
        self.assertEqual(cd.rules_clean("I, I think that works ."), "I think that works.")
        self.assertEqual(cd.rules_clean("hello , world !"), "hello, world!")
        self.assertEqual(cd.rules_clean("i think i'm ready"), "I think I'm ready")
        self.assertEqual(cd.rules_clean("wait, um."), "wait.")

    def test_preserves_code_identifiers_paths_flags_and_urls(self):
        samples = [
            ("check enum values in uh_oh and um_count", "code", "check enum values in uh_oh and um_count"),
            ("run ./bin/check --err on ../foo/.env", "code", "run ./bin/check --err on ../foo/.env"),
            ("open https://example.com/uh/um?x=1", "code", "open https://example.com/uh/um?x=1"),
            ("if err != nil then check foo::bar and um.py", "code", "if err != nil then check foo::bar and um.py"),
            ("um, git status --short", "code", "git status --short"),
            ("Um, fix the parser in fogg_core/dictation.py", "code", "Fix the parser in fogg_core/dictation.py"),
            ("for i in range(10)", "code", "for i in range(10)"),
            ("I know that that works and he had had enough", "prose", "I know that that works and he had had enough"),
        ]
        for raw, profile, expected in samples:
            with self.subTest(raw=raw, profile=profile):
                self.assertEqual(cd.rules_clean(raw, profile=profile), expected)

    def test_never_drops_all_words_and_preserves_multiline(self):
        self.assertEqual(cd.rules_clean("um"), "um")
        self.assertEqual(cd.rules_clean("   "), "")
        self.assertEqual(
            cd.rules_clean("Um, first line .\n\nUh, second the the line ."),
            "First line.\n\nSecond the line.",
        )


class ProfileDetectionTests(unittest.TestCase):
    def test_detects_terminals_ides_and_agentic_coding(self):
        code_windows = [
            {"class": "foot", "title": "zsh"},
            {"class": "Alacritty", "title": "fogg"},
            {"class": "kitty", "title": "tmux"},
            {"class": "com.mitchellh.ghostty", "title": "github.com"},  # terminal class wins over title
            {"class": "custom-term", "tags": ["terminal*"], "title": "shell"},
            {"class": "Code", "title": "dictation.py - Visual Studio Code"},
            {"class": "Cursor", "title": "fogg"},
            {"class": "dev.zed.Zed", "title": "clean_dictation.py"},
            {"class": "t3-code", "title": "T3 Code"},
            {"class": "neovide", "title": "nvim"},
            {"class": "jetbrains-pycharm", "title": "fogg"},
            {"class": "chromium", "title": "T3 Code · Workspace"},
            {"class": "firefox", "title": "Claude Code session"},
        ]
        for win in code_windows:
            with self.subTest(win=win):
                self.assertEqual(cd.detect_profile(win, "auto"), "code")

    def test_detects_chat_apps(self):
        chat_windows = [
            {"class": "Slack", "title": "Slack | #eng"},
            {"class": "discord", "title": "Discord"},
            {"class": "vesktop", "title": "#general"},
            {"class": "org.telegram.desktop", "title": "Telegram"},
            {"class": "Signal", "title": "Signal"},
            {"class": "Element", "title": "Element"},
            {"class": "chrome-app.slack.com__-Default", "title": "Workspace"},
            {"class": "chromium", "title": "#dev-chat - Discord - Chromium"},
        ]
        for win in chat_windows:
            with self.subTest(win=win):
                self.assertEqual(cd.detect_profile(win, "auto"), "chat")

    def test_detects_email_docs_and_prose_fallback(self):
        email_windows = [
            {"class": "thunderbird", "title": "Write: Release Notes"},
            {"class": "obsidian", "title": "Roadmap - Obsidian"},
            {"class": "Notion", "title": "Spec"},
            {"class": "Linear", "title": "ENG-42"},
            {"class": "chrome-mail.google.com__-Default", "title": "Inbox"},
            {"class": "firefox", "title": "Inbox (3) - Gmail - Mozilla Firefox"},
            {"class": "chromium", "title": "New Issue · easternvikings/fogg · GitHub"},
            {"class": "chromium", "title": "Q4 Strategy - Google Docs"},
        ]
        for win in email_windows:
            with self.subTest(win=win):
                self.assertEqual(cd.detect_profile(win, "auto"), "email")

        self.assertEqual(cd.detect_profile({}, "auto"), "prose")
        self.assertEqual(cd.detect_profile(None, "auto"), "prose")
        self.assertEqual(cd.detect_profile({"class": "firefox", "title": "Wikipedia"}, "auto"), "prose")
        # Explicit configured profile always overrides auto-detection.
        self.assertEqual(cd.detect_profile({"class": "foot", "title": "zsh"}, "chat"), "chat")


class PromptAndGuardrailTests(unittest.TestCase):
    def test_prompt_enforces_strict_cleanup_and_delimiters(self):
        sys_p, usr_p = cd.build_clean_prompt("um fix the bug", profile="code", window={"class": "foot"})
        self.assertIn("<transcript>", sys_p)
        self.assertIn("NEVER answer", sys_p)
        self.assertIn("terminal, IDE", sys_p)
        self.assertIn("foot", sys_p)
        self.assertEqual(usr_p, "<transcript>\num fix the bug\n</transcript>")

    def test_guardrails_reject_hallucinations_preambles_refusals_and_fences(self):
        bad_cases = [
            ("um hello world", "", "empty"),
            ("um hello world", "   \n  ", "empty"),
            ("um hello world", "Sure, here's the cleaned text: Hello world.", "assistant_preamble"),
            ("um hello world", "Here is the formatted text:\nHello world.", "assistant_preamble"),
            ("um hello world", "Cleaned text: Hello world.", "assistant_preamble"),
            ("write a bash script to delete logs", "As an AI language model, I cannot do that.", "ai_refusal"),
            ("delete temp files", "I'm sorry, I can't assist with deleting files.", "ai_refusal"),
            ("fix the parser", "```\nFix the parser.\n```", "code_fence"),
            ("fix the parser", "<transcript>Fix the parser.</transcript>", "tag_leak"),
            ("what is the capital of france", "Paris.", "unrelated_output"),
            ("hello world", "Hello world! " + ("extra filler expansion " * 12), "too_long"),
            (
                "we need to refactor the dictation worker and update the settings panel and add thorough unit tests for every edge case",
                "Refactor.",
                "too_short",
            ),
        ]
        for raw, cand, expected_reason in bad_cases:
            with self.subTest(cand=cand):
                ok, reason = cd.validate_clean_output(raw, cand)
                self.assertFalse(ok)
                self.assertEqual(reason, expected_reason)

    def test_guardrails_accept_legitimate_cleanups_and_self_corrections(self):
        good_cases = [
            ("um sure lets meet at 3pm", "Sure, let's meet at 3pm.", "Sure, let's meet at 3pm."),
            (
                "send it to Bob wait actually no send it to Alice",
                "Send it to Alice.",
                "Send it to Alice.",
            ),
            ("um check the logs", '"Check the logs."', "Check the logs."),
            ("```python\nx = 1\n```", "```python\nx = 1\n```", "```python\nx = 1\n```"),
        ]
        for raw, cand, expected in good_cases:
            with self.subTest(raw=raw):
                ok, out = cd.validate_clean_output(raw, cand)
                self.assertTrue(ok, msg=f"unexpected rejection: {out}")
                self.assertEqual(out, expected)


class CleanDictationEngineTests(unittest.TestCase):
    def test_rules_mode_and_local_rules_alias_skip_llm(self):
        ask = mock.Mock(side_effect=AssertionError("LLM must not be called in rules mode"))
        for mode in ("rules", "local_rules"):
            res = cd.clean_dictation(
                {"dictation": {"clean_mode": mode}},
                "um, check the the logs",
                window={"class": "foot"},
                ask_fn=ask,
            )
            self.assertEqual(res.text, "Check the logs")
            self.assertEqual(res.used, "rules")
            self.assertEqual(res.profile, "code")
            self.assertFalse(res.fallback)

    def test_auto_mode_requires_cloud_consent_and_prefers_local_first(self):
        cfg_local_only = {"model": {"provider": "claude", "fallback": "auto", "local": {"endpoint": "http://127.0.0.1:11434/v1"}}}
        # Default (clean_allow_cloud=False): never includes cloud providers in auto or llm mode.
        self.assertEqual(
            cd.resolve_clean_targets(cfg_local_only, mode="auto", local_reachable_fn=lambda _c: True),
            [("local", "")],
        )
        self.assertEqual(
            cd.resolve_clean_targets(cfg_local_only, mode="auto", local_reachable_fn=lambda _c: False),
            [],
        )
        self.assertEqual(
            cd.resolve_clean_targets(cfg_local_only, mode="auto", provider="openai", model="gpt-4.1-mini", local_reachable_fn=lambda _c: True),
            [],
        )
        # Non-loopback "local" endpoint is rejected without cloud consent.
        cfg_remote_ep = {"model": {"provider": "local", "local": {"endpoint": "https://api.example.com/v1"}}}
        self.assertEqual(cd.resolve_clean_targets(cfg_remote_ep, mode="llm"), [])

        # Without consent, auto falls back to local rules without invoking ask_fn for cloud.
        blocked_ask = mock.Mock(side_effect=AssertionError("cloud ask must not run without consent"))
        res_blocked = cd.clean_dictation(
            cfg_local_only,
            "um, check the the logs",
            window={"class": "foot"},
            mode="auto",
            ask_fn=blocked_ask,
            local_reachable_fn=lambda _c: False,
        )
        blocked_ask.assert_not_called()
        self.assertEqual(res_blocked.used, "rules")
        self.assertTrue(res_blocked.fallback)
        self.assertEqual(res_blocked.fallback_reason, "cloud_consent_required")

        # When local IS reachable without cloud consent, model.fallback is forced "off" to prevent silent cloud escalation.
        seen_cfgs = []

        def _local_ask(call_cfg, _sys, _usr, **kw):
            seen_cfgs.append(call_cfg)
            return ("Check the logs.", {"provider": "local", "model": "llama3"})

        res_loc = cd.clean_dictation(
            cfg_local_only,
            "um check the logs",
            window={"class": "foot"},
            mode="auto",
            ask_fn=_local_ask,
            local_reachable_fn=lambda _c: True,
        )
        self.assertEqual(res_loc.used, "llm")
        self.assertEqual(res_loc.provider, "local")
        self.assertEqual(seen_cfgs[0]["model"]["fallback"], "off")

        # Explicit cloud consent (dictation.clean_allow_cloud=True): local first, then configured cloud provider.
        cfg = {**cfg_local_only, "dictation": {"clean_allow_cloud": True}}
        self.assertEqual(
            cd.resolve_clean_targets(cfg, mode="auto", local_reachable_fn=lambda _c: True),
            [("local", ""), ("claude", "")],
        )
        self.assertEqual(
            cd.resolve_clean_targets(cfg, mode="auto", local_reachable_fn=lambda _c: False),
            [("claude", "")],
        )
        self.assertEqual(
            cd.resolve_clean_targets(cfg, mode="auto", provider="openai", model="gpt-4.1-mini", local_reachable_fn=lambda _c: True),
            [("openai", "gpt-4.1-mini")],
        )

        calls = []

        def _fake_ask(_cfg, _sys, _usr, **kw):
            calls.append(kw.get("provider"))
            if kw.get("provider") == "local":
                raise RuntimeError("model not pulled")
            return ("Send it to Alice.", {"provider": "claude", "model": "haiku"})

        res = cd.clean_dictation(
            cfg,
            "um send it to Bob actually no send it to Alice",
            window={"class": "Slack"},
            mode="auto",
            ask_fn=_fake_ask,
            local_reachable_fn=lambda _c: True,
        )
        self.assertEqual(calls, ["local", "claude"])
        self.assertEqual(res.text, "Send it to Alice.")
        self.assertEqual(res.used, "llm")
        self.assertEqual(res.provider, "claude")
        self.assertEqual(res.profile, "chat")
        self.assertFalse(res.fallback)

    def test_timeout_error_and_guardrail_fallback_never_lose_words(self):
        cfg = {"model": {"provider": "claude"}, "dictation": {"clean_timeout_s": 2.0, "clean_allow_cloud": True}}

        res_timeout = cd.clean_dictation(
            cfg,
            "um, fix the the build",
            mode="llm",
            ask_fn=mock.Mock(side_effect=TimeoutError("timed out")),
        )
        self.assertEqual(res_timeout.text, "Fix the build")
        self.assertEqual(res_timeout.used, "rules")
        self.assertTrue(res_timeout.fallback)
        self.assertEqual(res_timeout.fallback_reason, "timeout")

        res_err = cd.clean_dictation(
            cfg,
            "uh, check the logs",
            mode="llm",
            ask_fn=mock.Mock(side_effect=RuntimeError("network down")),
        )
        self.assertEqual(res_err.text, "Check the logs")
        self.assertTrue(res_err.fallback)
        self.assertIn("RuntimeError", res_err.fallback_reason)

        res_guard = cd.clean_dictation(
            cfg,
            "um, check the logs",
            mode="llm",
            ask_fn=mock.Mock(return_value=("Sure, here is the cleaned text: Check the logs.", {})),
        )
        self.assertEqual(res_guard.text, "Check the logs")
        self.assertEqual(res_guard.used, "rules")
        self.assertTrue(res_guard.fallback)
        self.assertEqual(res_guard.fallback_reason, "guardrail:assistant_preamble")


class DictationIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock_path = os.path.join(self.tmp.name, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.log_path = os.path.join(self.tmp.name, "log.jsonl")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            CONFIG_DIR=self.cfg_dir,
            SOCK=self.sock_path,
            LOG=self.log_path,
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_clean_false_keeps_raw_dictation_unchanged(self):
        cfg = {"dictation": {"enabled": True, "output": "type", "clean": False, "trailing": ""}}
        sess = "1001"
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        typed = []
        with mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append(t)), \
             mock.patch.object(fogg, "_clean_dictation_text", side_effect=AssertionError("clean must not run when off")):
            fogg._finish_dictation(cfg, session=sess, text="um, raw the the words", started_ms=1000)

        self.assertEqual(typed, ["um, raw the the words"])
        polishing = [m for m in self.server.messages if m.get("text") == "Polishing…"]
        self.assertEqual(polishing, [])

    def test_clean_true_type_mode_polishes_injects_with_trailing_and_updates_overlay(self):
        cfg = {
            "dictation": {
                "enabled": True,
                "output": "type",
                "live_type": True,
                "trailing": "\n",
                "clean": True,
                "clean_mode": "llm",
                "clean_allow_cloud": True,
                "clean_profile": "auto",
            },
            "model": {"provider": "claude"},
        }
        sess = "2002"
        target_win = {"address": "0x1", "class": "foot", "title": "zsh"}
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        fogg.write("dictate_target", json.dumps(target_win))

        typed = []

        def _fake_ask(_cfg, _sys, _usr, **kw):
            return ("Run ./bin/check on dictation.", {"provider": "claude", "model": "haiku"})

        with mock.patch.object(fogg, "ask_text", side_effect=_fake_ask), \
             mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append((t, target))):
            fogg._finish_dictation(cfg, session=sess, text="um run ./bin/check on dictation", started_ms=2000)

        self.assertEqual(typed, [("Run ./bin/check on dictation.\n", target_win)])
        thinking = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(any(m.get("text") == "Polishing…" and m.get("kind") == "clean" for m in thinking))
        done = [m for m in self.server.messages if m.get("state") == "done"]
        self.assertTrue(done)
        self.assertEqual(done[-1].get("kind"), "lock")

        # Privacy: neither raw nor polished text is ever written to log.jsonl.
        with open(self.log_path, encoding="utf-8") as fh:
            raw_log = fh.read()
        self.assertNotIn("dictation", raw_log)
        entry = json.loads(raw_log.strip().splitlines()[-1])
        self.assertTrue(entry["clean"])
        self.assertEqual(entry["clean_used"], "llm")
        self.assertEqual(entry["clean_profile"], "code")

    def test_clean_true_clipboard_output_and_timeout_fallback(self):
        cfg = {
            "dictation": {
                "enabled": True,
                "output": "clipboard",
                "trailing": " ",
                "clean": True,
                "clean_mode": "llm",
                "clean_allow_cloud": True,
                "clean_profile": "email",
            },
            "model": {"provider": "claude"},
        }
        sess = "3003"
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        copied = []
        with mock.patch.object(fogg, "ask_text", side_effect=TimeoutError("slow")), \
             mock.patch.object(fogg, "_wl_copy_stdin", side_effect=lambda txt, **kw: copied.append(txt) or True):
            fogg._finish_dictation(cfg, session=sess, text="um, send the the report .", started_ms=3000)

        self.assertEqual(copied, ["Send the report. "])
        done = [m for m in self.server.messages if m.get("state") == "done"]
        self.assertEqual(done[-1].get("kind"), "clipboard")
        self.assertEqual(done[-1].get("text"), "Copied")
        self.assertEqual(done[-1].get("full_text"), "Send the report. ")

    def test_worker_streams_overlay_captions_instead_of_live_cursor_typer_when_clean_enabled(self):
        cfg = {
            "dictation": {
                "enabled": True,
                "output": "type",
                "live_type": True,
                "clean": True,
                "clean_mode": "rules",
                "trailing": "",
            },
            "subtitles": {"enabled": True, "backend": "transducer"},
            "overlay": {"show_heard": True},
        }
        sess = "4004"
        target_win = {"address": "0x2", "class": "Slack", "title": "Slack"}
        fogg.write("recording", sess)
        fogg.write("rec_kind", "dictate")
        fogg.write("dictate_target", json.dumps(target_win))
        fogg.write("release", sess)

        captured_live_kw = {}

        class _FakeLive:
            final_ok = True

            def __init__(self, _cfg, _session, **kw):
                captured_live_kw.update(kw)

            def start(self):
                return True

            def finalize(self):
                return "um, hey team the the build is green"

            def stop(self):
                pass

        typed = []
        with mock.patch.object(fogg, "LiveSubtitles", _FakeLive), \
             mock.patch.object(fogg, "LiveCursorTyper", side_effect=AssertionError("LiveCursorTyper must not run when clean=True")), \
             mock.patch.object(fogg, "_start_deferred_dictate_audio_hold", return_value=None), \
             mock.patch.object(fogg, "prewarm_voice_models", return_value=None), \
             mock.patch.object(fogg, "type_text", side_effect=lambda c, t, target=None: typed.append(t)):
            rc = fogg.cmd_dictate_worker(cfg, sess)

        self.assertEqual(rc, 0)
        self.assertTrue(captured_live_kw["emit_partials"])
        self.assertIsNone(captured_live_kw["on_partial"])
        self.assertEqual(typed, ["Hey team the build is green"])
        thinking = [m for m in self.server.messages if m.get("state") == "thinking"]
        self.assertTrue(any(m.get("text") == "Polishing…" and m.get("kind") == "clean" for m in thinking))


class CleanDictationCLIVoiceAndSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.cfg_dir, exist_ok=True)
        self.patcher = mock.patch.multiple(fogg, CONFIG_DIR=self.cfg_dir)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_cli_clean_subcommands_and_dry_run_test(self):
        cfg = fogg.load_config()
        self.assertFalse(fogg.dictation_settings(cfg)["clean"])

        for argv, expected_substr in (
            (["clean", "status"], "clean dictation is off"),
            (["clean", "on"], "clean dictation is on"),
            (["clean", "profile", "code"], "profile set to code"),
            (["clean", "mode", "rules"], "mode set to rules"),
            (["clean", "toggle"], "raw dictation"),
            (["clean", "off"], "raw dictation"),
        ):
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = fogg.cmd_dictate(cfg, argv)
            self.assertEqual(rc, 0, msg=f"argv={argv}")
            self.assertIn(expected_substr, out.getvalue().lower())

        self.assertEqual(cfg["dictation"]["clean_profile"], "code")
        self.assertEqual(cfg["dictation"]["clean_mode"], "rules")
        self.assertFalse(cfg["dictation"]["clean"])

        # Dry-run test CLI command
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = fogg.cmd_dictate(cfg, ["clean", "test", "--profile", "code", "--mode", "rules", "um,", "run", "./bin/check", "the", "the", "tests"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "Run ./bin/check the tests")
        self.assertIn("profile=code", err.getvalue())
        self.assertIn("via=rules", err.getvalue())

    def test_fast_path_and_voice_route_toggles(self):
        cfg = fogg.load_config()
        routes = {r["name"]: r for r in cfg.get("route", []) if isinstance(r, dict) and r.get("name")}
        self.assertIn("dictation", routes)

        cases = [
            ("turn on clean dictation", [("dictation", {"op": "clean", "value": "on"})]),
            ("switch to raw dictation", [("dictation", {"op": "clean", "value": "off"})]),
            ("toggle clean dictation", [("dictation", {"op": "clean", "value": "toggle"})]),
            ("clean dictation status", [("dictation", {"op": "clean", "value": "status"})]),
            ("set clean dictation profile to chat", [("dictation", {"op": "profile", "value": "chat"})]),
            ("clean dictation mode rules", [("dictation", {"op": "mode", "value": "rules"})]),
        ]
        for spoken, expected in cases:
            with self.subTest(spoken=spoken):
                hit = fogg.match_local_fast_path(cfg, routes, spoken)
                self.assertEqual(hit, expected)
                # Also verify end-to-end perform() + resolve_args() against the real dictation route.
                rname, rargs = hit[0]
                perf = fogg.perform(cfg, routes[rname], rargs, spoken, dry=False)
                self.assertEqual(perf["kind"], "answer")
                self.assertTrue(perf["label"])
        self.assertEqual(cfg["dictation"]["clean_profile"], "chat")
        self.assertEqual(cfg["dictation"]["clean_mode"], "rules")

        res_on = fogg.dictation_run(cfg, op="clean", value="on")
        self.assertTrue(cfg["dictation"]["clean"])
        self.assertIn("on", res_on["label"].lower())

        res_st = fogg.dictation_run(cfg, op="clean_status")
        self.assertIn("clean dictation is on", res_st["label"].lower())

        res_off = fogg.dictation_run(cfg, op="clean", value="off")
        self.assertFalse(cfg["dictation"]["clean"])
        self.assertIn("raw", res_off["label"].lower())

    def test_setting_normalization_shipped_defaults_and_settings_ui_controls(self):
        import tomllib

        self.assertIs(fogg.normalize_setting("dictation", "clean", "on"), True)
        self.assertEqual(fogg.normalize_setting("dictation", "clean_mode", "local_rules"), "rules")
        self.assertEqual(fogg.normalize_setting("dictation", "clean_profile", "terminal"), "code")
        self.assertEqual(fogg.normalize_setting("dictation", "clean_provider", "auto"), "")
        self.assertEqual(fogg.normalize_setting("dictation", "clean_provider", "ollama"), "local")
        self.assertEqual(fogg.normalize_setting("dictation", "clean_timeout_s", "8.5"), 8.5)

        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        d = shipped["dictation"]
        self.assertIs(d["clean"], False)
        self.assertEqual(d["clean_mode"], "auto")
        self.assertEqual(d["clean_profile"], "auto")
        self.assertEqual(d["clean_provider"], "")
        self.assertEqual(d["clean_model"], "")
        self.assertEqual(d["clean_timeout_s"], 6.0)

        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        for token in (
            '"Clean Dictation"',
            '"Clean Mode"',
            '"Allow Cloud Polish"',
            '"App Formatting Profile"',
            '"Clean Dictation Provider"',
            '"clean_mode"',
            '"clean_allow_cloud"',
            '"clean_profile"',
            '"clean_provider"',
        ):
            self.assertIn(token, settings_src)

    def test_cloud_consent_requires_strict_boolean_true(self):
        # Quoted "false", "true", "1", or integer 1 must NEVER enable cloud transfer.
        for bad_val in ("false", "False", "0", "true", "yes", 1, ["true"], {"allow": True}):
            with self.subTest(bad_val=bad_val):
                cfg = {
                    "dictation": {"clean": True, "clean_mode": "auto", "clean_allow_cloud": bad_val},
                    "model": {"provider": "claude"},
                }
                self.assertIs(fogg.dictation_settings(cfg)["clean_allow_cloud"], False)
                self.assertEqual(
                    cd.resolve_clean_targets(cfg, mode="auto", local_reachable_fn=lambda _c: False),
                    [],
                )
                self.assertEqual(
                    cd.resolve_clean_targets(
                        cfg, mode="llm", allow_cloud=bad_val, local_reachable_fn=lambda _c: False,
                    ),
                    [],
                )
                called = []
                res = cd.clean_dictation(
                    cfg,
                    "um, ship the the patch",
                    mode="auto",
                    ask_fn=lambda *a, **kw: called.append((a, kw)) or ("Ship the patch.", {}),
                    local_reachable_fn=lambda _c: False,
                )
                self.assertEqual(called, [])
                self.assertEqual(res.used, "rules")
                self.assertEqual(res.fallback_reason, "cloud_consent_required")

    def test_local_only_transport_bypasses_http_proxy_and_refuses_redirects(self):
        import http.server
        import threading
        import urllib.error
        import urllib.request
        import providers as prov_mod

        proxy_hits = []
        chat_hits = []
        mode_box = {"redirect": False, "backend": "ollama_local"}

        class _ProxyHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                proxy_hits.append(self.path)
                self.send_response(500)
                self.end_headers()

            def do_GET(self):
                proxy_hits.append(self.path)
                self.send_response(500)
                self.end_headers()

            def log_message(self, *args):
                pass

        class _LocalLLMHandler(http.server.BaseHTTPRequestHandler):
            def _send_json(self, code, obj):
                payload = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                backend = mode_box["backend"]
                if self.path == "/api/tags":
                    if backend == "ollama_local":
                        self._send_json(200, {
                            "models": [{
                                "name": "qwen2.5:1.5b",
                                "model": "qwen2.5:1.5b",
                                "size": 986000000,
                                "digest": "abc123def456",
                                "details": {"format": "gguf", "family": "qwen2"},
                            }],
                        })
                        return
                    if backend == "ollama_cloud_alias_tags":
                        self._send_json(200, {
                            "models": [{
                                "name": "my-polisher:latest",
                                "model": "my-polisher:latest",
                                "remote_host": "https://ollama.com:443",
                                "remote_model": "gpt-oss:120b",
                                "size": 4096,
                                "digest": "stub",
                            }],
                        })
                        return
                    if backend == "ollama_cloud_alias_show":
                        self._send_json(200, {
                            "models": [{
                                "name": "my-polisher:latest",
                                "model": "my-polisher:latest",
                                "size": 986000000,
                                "digest": "abc123def456",
                            }],
                        })
                        return
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/props":
                    if backend == "llama_cpp":
                        self._send_json(200, {
                            "total_slots": 1,
                            "model_path": "/var/lib/models/qwen2.5-1.5b-q4.gguf",
                            "default_generation_settings": {"n_ctx": 4096},
                        })
                        return
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(length)
                backend = mode_box["backend"]
                if self.path == "/api/show":
                    if backend == "ollama_local":
                        self._send_json(200, {
                            "details": {"format": "gguf", "family": "qwen2"},
                            "model_info": {"general.architecture": "qwen2"},
                        })
                        return
                    if backend == "ollama_cloud_alias_show":
                        self._send_json(200, {
                            "remote_host": "https://ollama.com:443",
                            "remote_model": "gpt-oss:120b",
                            "details": {"format": "gguf", "family": "gpt-oss"},
                        })
                        return
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                chat_hits.append(self.path)
                if mode_box["redirect"]:
                    self.send_response(302)
                    self.send_header("Location", "https://evil.example/steal")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(200, {
                    "choices": [{"message": {"content": "Ship the patch."}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3},
                })

            def log_message(self, *args):
                pass

        proxy_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProxyHandler)
        local_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LocalLLMHandler)
        proxy_port = proxy_srv.server_address[1]
        local_port = local_srv.server_address[1]
        t_proxy = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
        t_local = threading.Thread(target=local_srv.serve_forever, daemon=True)
        t_proxy.start()
        t_local.start()
        try:
            proxy_url = f"http://127.0.0.1:{proxy_port}"
            cfg = {
                "dictation": {"clean": True, "clean_mode": "auto", "clean_allow_cloud": False},
                "model": {
                    "provider": "claude",
                    "fallback": "auto",
                    "local": {
                        "endpoint": f"http://127.0.0.1:{local_port}/v1",
                        "model": "qwen2.5:1.5b",
                    },
                },
            }
            # Even with HTTP_PROXY/HTTPS_PROXY/ALL_PROXY set and NO_PROXY empty,
            # local-only Clean Dictation must connect directly to 127.0.0.1 and never touch the proxy.
            env_patch = {
                "HTTP_PROXY": proxy_url,
                "http_proxy": proxy_url,
                "HTTPS_PROXY": proxy_url,
                "https_proxy": proxy_url,
                "ALL_PROXY": proxy_url,
                "all_proxy": proxy_url,
                "NO_PROXY": "",
                "no_proxy": "",
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                res = cd.clean_dictation(
                    cfg,
                    "um, ship the the patch",
                    mode="auto",
                    ask_fn=fogg.ask_text,
                    local_reachable_fn=lambda _c: True,
                )
                self.assertEqual(res.used, "llm")
                self.assertEqual(res.text, "Ship the patch.")
                self.assertEqual(proxy_hits, [])
                self.assertEqual(len(chat_hits), 1)

                # Off-loopback 302 redirect from the local server must be refused at transport level
                # and fall back cleanly to offline rules without following the redirect.
                mode_box["redirect"] = True
                res_redir = cd.clean_dictation(
                    cfg,
                    "um, ship the the patch",
                    mode="auto",
                    ask_fn=fogg.ask_text,
                    local_reachable_fn=lambda _c: True,
                )
                self.assertEqual(res_redir.used, "rules")
                self.assertTrue(res_redir.fallback)
                self.assertEqual(res_redir.text, "Ship the patch")
                self.assertEqual(proxy_hits, [])
                mode_box["redirect"] = False

                # Ollama Cloud model by name (e.g. gpt-oss:120b-cloud) must be refused without sending prompt.
                chat_hits.clear()
                cloud_named_cfg = {
                    **cfg,
                    "model": {
                        **cfg["model"],
                        "local": {
                            "endpoint": f"http://127.0.0.1:{local_port}/v1",
                            "model": "gpt-oss:120b-cloud",
                        },
                    },
                }
                res_cloud_name = cd.clean_dictation(
                    cloud_named_cfg,
                    "um, ship the the patch",
                    mode="auto",
                    ask_fn=fogg.ask_text,
                    local_reachable_fn=lambda _c: True,
                )
                self.assertEqual(res_cloud_name.used, "rules")
                self.assertEqual(res_cloud_name.fallback_reason, "cloud_consent_required")
                self.assertEqual(chat_hits, [])

                # Ollama Cloud alias (innocent name, remote_host in /api/tags or /api/show) must be refused
                # BEFORE /v1/chat/completions is called, falling back cleanly to offline rules.
                alias_cfg = {
                    **cfg,
                    "model": {
                        **cfg["model"],
                        "local": {
                            "endpoint": f"http://127.0.0.1:{local_port}/v1",
                            "model": "my-polisher:latest",
                        },
                    },
                }
                for backend_mode in ("ollama_cloud_alias_tags", "ollama_cloud_alias_show", "unknown_proxy"):
                    with self.subTest(backend_mode=backend_mode):
                        chat_hits.clear()
                        mode_box["backend"] = backend_mode
                        res_blocked = cd.clean_dictation(
                            alias_cfg,
                            "um, ship the the patch",
                            mode="auto",
                            ask_fn=fogg.ask_text,
                            local_reachable_fn=lambda _c: True,
                        )
                        self.assertEqual(res_blocked.used, "rules")
                        self.assertEqual(res_blocked.fallback_reason, "unverified_local_inference")
                        self.assertEqual(chat_hits, [])
                        self.assertEqual(proxy_hits, [])

                # Verified local llama-server (/props) is allowed directly on loopback without proxy.
                chat_hits.clear()
                mode_box["backend"] = "llama_cpp"
                res_llama = cd.clean_dictation(
                    cfg,
                    "um, ship the the patch",
                    mode="auto",
                    ask_fn=fogg.ask_text,
                    local_reachable_fn=lambda _c: True,
                )
                self.assertEqual(res_llama.used, "llm")
                self.assertEqual(res_llama.text, "Ship the patch.")
                self.assertEqual(len(chat_hits), 1)
                self.assertEqual(proxy_hits, [])

                # With explicit boolean clean_allow_cloud=True, cloud-tagged Ollama model IS allowed.
                chat_hits.clear()
                mode_box["backend"] = "ollama_cloud_alias_show"
                consented_cfg = {
                    "dictation": {"clean": True, "clean_mode": "auto", "clean_allow_cloud": True},
                    "model": {
                        "provider": "local",
                        "local": {
                            "endpoint": f"http://127.0.0.1:{local_port}/v1",
                            "model": "gpt-oss:120b-cloud",
                        },
                    },
                }
                res_consented = cd.clean_dictation(
                    consented_cfg,
                    "um, ship the the patch",
                    mode="auto",
                    ask_fn=fogg.ask_text,
                    local_reachable_fn=lambda _c: True,
                )
                self.assertEqual(res_consented.used, "llm")
                self.assertEqual(res_consented.text, "Ship the patch.")
                self.assertEqual(len(chat_hits), 1)

            # Direct transport / ModelClient guardrails refuse non-loopback targets & non-local providers.
            for bad_url in (
                "https://api.openai.com/v1/chat/completions",
                "http://192.168.1.50:11434/v1/chat/completions",
                "http://0.0.0.0:11434/v1/chat/completions",
                "http://workstation.local:11434/v1/chat/completions",
                "file:///etc/passwd",
            ):
                with self.subTest(bad_url=bad_url):
                    self.assertFalse(prov_mod.is_loopback_url(bad_url))
                    with self.assertRaises(urllib.error.URLError):
                        prov_mod._open_http_request(
                            urllib.request.Request(bad_url),
                            timeout=1.0,
                            local_only=True,
                        )
            with self.assertRaises(RuntimeError):
                prov_mod.ModelClient({"model": {"provider": "claude", "local_only": True}})
        finally:
            prov_mod._HTTP_POOL.close_all()
            proxy_srv.shutdown()
            proxy_srv.server_close()
            local_srv.shutdown()
            local_srv.server_close()


if __name__ == "__main__":
    unittest.main()
