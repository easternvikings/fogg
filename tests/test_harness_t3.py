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
            _mpris_pause_playing=mock.MagicMock(return_value=[]),
            _mpris_resume=mock.MagicMock(),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_open_command_uses_full_path_for_spaced_desktop_filenames(self):
        with mock.patch("subprocess.run", return_value=mock.MagicMock(stdout="[]")), \
             mock.patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name == "uwsm-app" else None):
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
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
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
                with mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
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
             mock.patch.object(fogg, "after_start"):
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
        with mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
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
                with mock.patch.object(fogg, "focused_window", return_value={"class": "foot", "title": "~"}), \
                     mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "hang"})], {"model_ms": 5})):
                    fogg.finish(cfg, session="2000", preheard="hang")
            finally:
                t_done.set()

        threading.Thread(target=run_turn, daemon=True).start()
        deadline = time.monotonic() + 5.0
        while not fogg._has_foreground_task() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(fogg._has_foreground_task())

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


class TestT3CodeTaskConnect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_run = fogg.RUN
        self.orig_state = fogg.STATE_DIR
        self.orig_cfg_dir = fogg.CONFIG_DIR
        fogg.RUN = os.path.join(self.tmp.name, "run")
        fogg.STATE_DIR = os.path.join(self.tmp.name, "state")
        fogg.CONFIG_DIR = os.path.join(self.tmp.name, "config")
        os.makedirs(fogg.RUN, exist_ok=True)
        os.makedirs(fogg.STATE_DIR, exist_ok=True)
        os.makedirs(fogg.CONFIG_DIR, exist_ok=True)
        self.cfg_path = os.path.join(fogg.CONFIG_DIR, "config.toml")
        with open(os.path.join(fogg.HERE, "config.toml"), encoding="utf-8") as src:
            with open(self.cfg_path, "w", encoding="utf-8") as dst:
                dst.write(src.read())

    def tearDown(self):
        fogg.RUN = self.orig_run
        fogg.STATE_DIR = self.orig_state
        fogg.CONFIG_DIR = self.orig_cfg_dir
        self.tmp.cleanup()

    def test_connect_flow_registers_project_and_disconnects(self):
        cfg = fogg.load_config()
        self.assertFalse(fogg.t3_connected(cfg))
        calls = []

        def fake_cli(t3_cmd, args, *, stdin_text=None, timeout=15.0):
            calls.append(list(args))
            if args[:2] == ["thread", "list"]:
                if len([c for c in calls if c[:2] == ["thread", "list"]]) == 1:
                    return 1, "", "Project not found", False
                return 0, "[]", "", False
            if args[:2] == ["project", "add"]:
                return 0, '{"id":"proj-1"}', "", False
            return 0, "{}", "", False

        proj_dir = os.path.join(self.tmp.name, "my-fogg-ws")
        with mock.patch("shutil.which", return_value="/usr/bin/t3"), \
             mock.patch.object(fogg, "_t3_run_cli", side_effect=fake_cli), \
             mock.patch.object(fogg, "_t3_server_reachable", return_value=True):
            res = fogg.t3_connect(cfg, project=proj_dir, title="Fogg Tasks", path=self.cfg_path)

        self.assertTrue(res["ok"])
        self.assertTrue(res["created_project"])
        self.assertTrue(os.path.isdir(proj_dir))
        self.assertTrue(fogg.t3_connected(cfg))
        self.assertTrue(any(c[:2] == ["project", "add"] and "--title" in c and "Fogg Tasks" in c for c in calls))

        reloaded = fogg.load_config()
        self.assertTrue(fogg.t3_connected(reloaded))
        self.assertEqual(fogg.t3_settings(reloaded)["project"], proj_dir)
        self.assertEqual(fogg.t3_settings(reloaded)["project_title"], "Fogg Tasks")

        fogg.t3_disconnect(reloaded, path=self.cfg_path)
        self.assertFalse(fogg.t3_connected(reloaded))
        self.assertFalse(fogg.t3_connected(fogg.load_config()))

    def test_connect_rejects_when_t3_server_is_stopped(self):
        cfg = fogg.load_config()
        with mock.patch("shutil.which", return_value="/usr/bin/t3"), \
             mock.patch.object(fogg, "_t3_run_cli", return_value=(1, "", "connect ECONNREFUSED 127.0.0.1:3773", False)), \
             mock.patch.object(fogg, "_t3_server_reachable", return_value=False):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.t3_connect(cfg, path=self.cfg_path)
        self.assertIn("not running", str(ctx.exception).lower())
        self.assertFalse(fogg.t3_connected(cfg))

    def test_harness_run_uses_t3_when_connected_and_resumes_same_thread(self):
        cfg = {
            "model": {"provider": "claude"},
            "harness": {"enabled": True, "provider": "claude", "cwd": self.tmp.name, "session_ttl_s": 600},
            "memory": {"enabled": True, "working_slots": 3, "working_ttl_s": 2700},
            "t3": {"connected": True, "project": self.tmp.name, "project_title": "Fogg", "fallback_to_local": True},
        }
        cli_calls = []
        progress_seen = []
        deltas_seen = []
        threads_seen = []

        def fake_cli(t3_cmd, args, *, stdin_text=None, timeout=15.0):
            cli_calls.append((list(args), stdin_text))
            if args[:2] == ["thread", "start"]:
                return 0, json.dumps({
                    "threadId": "thr-100",
                    "link": "https://app.t3.codes/threads/env/thr-100",
                    "runId": "run:1",
                }), "", False
            if args[:2] == ["thread", "send"]:
                return 0, json.dumps({
                    "threadId": "thr-100",
                    "link": "https://app.t3.codes/threads/env/thr-100",
                    "runId": "run:2",
                }), "", False
            if args[:2] == ["thread", "show"]:
                return 0, json.dumps({
                    "thread": {"threadId": "thr-100", "status": "completed", "latestRunId": "run:1", "link": "https://app.t3.codes/threads/env/thr-100"},
                    "messages": [{"role": "user", "runId": "run:1", "text": "hi"}, {"role": "assistant", "runId": "run:1", "text": "Disk is 42% full."}],
                }), "", False
            return 0, "{}", "", False

        proj_seq_turn1 = iter([
            [{
                "_tag": "Success",
                "value": {
                    "thread": {"threadId": "thr-100", "status": "running", "activeRunId": "run:1", "latestRunId": "run:1", "runCount": 1},
                    "runs": [{"id": "run:1", "status": "running"}],
                    "turnItems": [
                        {"type": "command_execution", "runId": "run:1", "status": "running", "title": "Checking disk usage", "input": {"command": "df -h"}},
                    ],
                    "messages": [{"id": "m1", "role": "assistant", "runId": "run:1", "text": "Disk is ", "streaming": True}],
                    "runtimeRequests": [],
                },
            }],
            [{
                "_tag": "Success",
                "value": {
                    "thread": {"threadId": "thr-100", "status": "completed", "activeRunId": None, "latestRunId": "run:1", "runCount": 1},
                    "runs": [{"id": "run:1", "status": "completed"}],
                    "turnItems": [
                        {"type": "command_execution", "runId": "run:1", "status": "completed", "title": "Checking disk usage", "input": {"command": "df -h"}},
                    ],
                    "messages": [{"id": "m1", "role": "assistant", "runId": "run:1", "text": 'Disk is 42% full.<fogg-state>{"status":"in_progress","next_step":"check home dir"}</fogg-state>', "streaming": False}],
                    "runtimeRequests": [],
                },
            }],
        ])

        with mock.patch.object(fogg, "_t3_run_cli", side_effect=fake_cli), \
             mock.patch.object(fogg, "_t3_issue_session", return_value=("tok-1", "sid-1", "")), \
             mock.patch.object(fogg, "_t3_revoke_session") as rev_mock, \
             mock.patch.object(fogg, "_t3_ws_rpc", side_effect=lambda *_a, **_kw: next(proj_seq_turn1)), \
             mock.patch.object(fogg, "_harness_run_claude") as claude_mock, \
             mock.patch("time.sleep", return_value=None):
            res1 = fogg.harness_run(
                cfg, "check disk usage", heard="check disk usage",
                on_progress=progress_seen.append,
                on_delta=deltas_seen.append,
                on_thread=lambda tid, lnk: threads_seen.append((tid, lnk)),
            )

        claude_mock.assert_not_called()
        rev_mock.assert_called_once()
        self.assertEqual(res1["answer"], "Disk is 42% full.")
        self.assertEqual(res1["backend"], "t3")
        self.assertEqual(res1["t3_thread_id"], "thr-100")
        self.assertEqual(threads_seen, [("thr-100", "https://app.t3.codes/threads/env/thr-100")])
        self.assertIn("Checking disk usage", progress_seen)
        self.assertTrue("".join(deltas_seen).startswith("Disk is "))
        # First turn includes system instructions and user home hint.
        self.assertEqual(cli_calls[0][0][:2], ["thread", "start"])
        self.assertIn("running inside T3 Code", cli_calls[0][1])

        # Follow-up turn resumes the SAME T3 thread via `t3 thread send`, ignoring the stale run:1 snapshot!
        proj_seq_turn2 = iter([
            [{
                "_tag": "Success",
                "value": {
                    "thread": {"threadId": "thr-100", "status": "completed", "activeRunId": None, "latestRunId": "run:1", "runCount": 1},
                    "runs": [{"id": "run:1", "status": "completed"}],
                    "turnItems": [],
                    "messages": [{"id": "m1", "role": "assistant", "runId": "run:1", "text": "Disk is 42% full.", "streaming": False}],
                    "runtimeRequests": [],
                },
            }],
            [{
                "_tag": "Success",
                "value": {
                    "thread": {"threadId": "thr-100", "status": "completed", "activeRunId": None, "latestRunId": "run:2", "runCount": 2},
                    "runs": [{"id": "run:1", "status": "completed"}, {"id": "run:2", "status": "completed"}],
                    "turnItems": [],
                    "messages": [
                        {"id": "m1", "role": "assistant", "runId": "run:1", "text": "Disk is 42% full.", "streaming": False},
                        {"id": "m2", "role": "assistant", "runId": "run:2", "text": "Home uses 18 GB.", "streaming": False},
                    ],
                    "runtimeRequests": [],
                },
            }],
        ])

        with mock.patch.object(fogg, "_t3_run_cli", side_effect=fake_cli), \
             mock.patch.object(fogg, "_t3_show_thread", return_value={"threadId": "thr-100", "latestRunId": "run:1", "link": "https://app.t3.codes/threads/env/thr-100"}), \
             mock.patch.object(fogg, "_t3_issue_session", return_value=("tok-2", "sid-2", "")), \
             mock.patch.object(fogg, "_t3_revoke_session"), \
             mock.patch.object(fogg, "_t3_ws_rpc", side_effect=lambda *_a, **_kw: next(proj_seq_turn2)), \
             mock.patch("time.sleep", return_value=None):
            res2 = fogg.harness_run(cfg, "what about home?", heard="what about home?")

        self.assertEqual(res2["answer"], "Home uses 18 GB.")
        send_calls = [c for c in cli_calls if c[0][:2] == ["thread", "send"]]
        self.assertEqual(len(send_calls), 1)
        self.assertIn("thr-100", send_calls[0][0])
        self.assertNotIn("running inside T3 Code", send_calls[0][1])

    def test_harness_falls_back_to_local_when_disconnected_or_t3_offline(self):
        # 1. Disconnected -> never touches T3 Code, runs local harness directly.
        cfg_off = {
            "model": {"provider": "claude"},
            "harness": {"enabled": True, "provider": "claude", "cwd": self.tmp.name},
            "t3": {"connected": False},
        }
        with mock.patch.object(fogg, "_harness_run_t3") as t3_mock, \
             mock.patch.object(fogg, "_harness_run_claude", return_value={"answer": "Local ok.", "tools": [], "session_id": "cs-1"}):
            res = fogg.harness_run(cfg_off, "check uptime")
        t3_mock.assert_not_called()
        self.assertEqual(res["answer"], "Local ok.")

        # 2. Connected, T3 offline, fallback_to_local=True -> seamlessly falls back to local harness.
        cfg_fb = {
            "model": {"provider": "claude"},
            "harness": {"enabled": True, "provider": "claude", "cwd": self.tmp.name},
            "t3": {"connected": True, "project": self.tmp.name, "fallback_to_local": True},
        }
        prog = []
        with mock.patch.object(fogg, "_harness_run_t3", side_effect=fogg._T3UnavailableError("ECONNREFUSED")), \
             mock.patch.object(fogg, "_harness_run_claude", return_value={"answer": "Fallback ok.", "tools": [], "session_id": "cs-2"}):
            res_fb = fogg.harness_run(cfg_fb, "check uptime", on_progress=prog.append)
        self.assertEqual(res_fb["answer"], "Fallback ok.")
        self.assertTrue(any("offline" in p.lower() for p in prog))

        # 3. Connected, T3 offline, fallback_to_local=False -> raises Problem.
        cfg_nofb = {
            "model": {"provider": "claude"},
            "harness": {"enabled": True, "provider": "claude", "cwd": self.tmp.name},
            "t3": {"connected": True, "project": self.tmp.name, "fallback_to_local": False},
        }
        with mock.patch.object(fogg, "_harness_run_t3", side_effect=fogg._T3UnavailableError("ECONNREFUSED")):
            with self.assertRaises(fogg.Problem):
                fogg.harness_run(cfg_nofb, "check uptime")

    def test_t3_waiting_approval_and_cancel_stops_t3_thread(self):
        cfg = {
            "model": {"provider": "claude"},
            "harness": {"enabled": True, "provider": "claude", "cwd": self.tmp.name},
            "t3": {"connected": True, "project": self.tmp.name},
        }
        # Approval wait -> progress updates then finishes once approved.
        prog = []
        seq = iter([
            [{
                "_tag": "Success",
                "value": {
                    "thread": {"threadId": "thr-200", "status": "waiting", "pendingRequestCount": 1, "activeRunId": "run:1", "latestRunId": "run:1"},
                    "runs": [{"id": "run:1", "status": "waiting"}],
                    "turnItems": [],
                    "messages": [],
                    "runtimeRequests": [{"kind": "approval", "status": "pending"}],
                },
            }],
            [{
                "_tag": "Success",
                "value": {
                    "thread": {"threadId": "thr-200", "status": "completed", "pendingRequestCount": 0, "activeRunId": None, "latestRunId": "run:1"},
                    "runs": [{"id": "run:1", "status": "completed"}],
                    "turnItems": [],
                    "messages": [{"id": "m1", "role": "assistant", "runId": "run:1", "text": "Approved and done.", "streaming": False}],
                    "runtimeRequests": [],
                },
            }],
        ])
        with mock.patch.object(fogg, "_t3_run_cli", return_value=(0, json.dumps({"threadId": "thr-200", "runId": "run:1"}), "", False)), \
             mock.patch.object(fogg, "_t3_issue_session", return_value=("tok", "sid", "")), \
             mock.patch.object(fogg, "_t3_revoke_session"), \
             mock.patch.object(fogg, "_t3_ws_rpc", side_effect=lambda *_a, **_kw: next(seq)), \
             mock.patch("time.sleep", return_value=None):
            res = fogg.harness_run(cfg, "restart service", on_progress=prog.append)
        self.assertEqual(res["answer"], "Approved and done.")
        self.assertIn("Waiting for approval in T3 Code…", prog)

        # Fogg-side cancel stops the T3 thread via _t3_stop_thread and raises TalkedOn.
        stop_calls = []
        with mock.patch.object(fogg, "_t3_run_cli", return_value=(0, json.dumps({"threadId": "thr-201", "runId": "run:1"}), "", False)), \
             mock.patch.object(fogg, "_t3_issue_session", return_value=("tok", "sid", "")), \
             mock.patch.object(fogg, "_t3_revoke_session"), \
             mock.patch.object(fogg, "_t3_stop_thread", side_effect=lambda cmd, tid, **_kw: stop_calls.append(tid) or True):
            with self.assertRaises(fogg.TalkedOn):
                fogg.harness_run(cfg, "long build", stop=lambda: True)
        self.assertEqual(stop_calls, ["thr-201"])

    def test_task_open_and_ui_connect_formatters(self):
        from ui import format_t3_connect_summary
        from ui.tray import build_menu_spec

        # Connected & running
        s1 = format_t3_connect_summary({"connected": True, "cli_installed": True, "running": True, "project_title": "Fogg", "project": "/tmp/ws"})
        self.assertEqual(s1["badge"], "Connected")
        self.assertEqual(s1["action_label"], "Disconnect")
        self.assertEqual(s1["show_open"], "1")

        # Disconnected & installed
        s2 = format_t3_connect_summary({"connected": False, "cli_installed": True, "running": True})
        self.assertEqual(s2["badge"], "Local")
        self.assertEqual(s2["action_label"], "Connect T3 Code")
        self.assertEqual(s2["show_open"], "")

        # Tray includes Open in T3 for T3-backed running tasks
        tree = build_menu_spec({
            "running_tasks": [{"id": "abcd1234", "label": "Fix wifi", "elapsed_s": 5, "backend": "t3", "t3_thread_id": "thr-9"}],
        })
        tasks_menu = next(i for i in tree if i.get("id") == 20)
        actions = [c.get("action") for c in tasks_menu["children"]]
        self.assertIn("open_task:abcd1234", actions)
        self.assertIn("cancel_task:abcd1234", actions)

        # `task_run(op="open")` dispatches to t3_open for an active T3 task
        cfg = {"t3": {"connected": True, "project": self.tmp.name}}
        fogg._tasks_save([{"id": "abcd1234", "pid": os.getpid(), "label": "Fix wifi", "started_at": time.time(), "backend": "t3", "t3_thread_id": "thr-9", "t3_link": "https://app.t3.codes/threads/e/thr-9"}])
        with mock.patch.object(fogg, "t3_open", return_value={"ok": True}) as open_mock:
            out = fogg.task_run(cfg, op="open", target="abcd")
        open_mock.assert_called_once_with(cfg, thread_id="thr-9", link="https://app.t3.codes/threads/e/thr-9")
        self.assertTrue(out.get("silent"))

    def test_silent_detection_and_first_task_offer_accept_connects(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        cfg["speech"]["stream_replies"] = False

        # 1. Silent detection at install/first-run records detection without connecting or offering.
        with mock.patch("shutil.which", return_value="/usr/bin/t3"):
            self.assertTrue(fogg.t3_detect_silently(cfg))
        st = fogg._t3_load_offer_state()
        self.assertTrue(st["detected"])
        self.assertFalse(st.get("offered"))
        self.assertFalse(fogg.t3_connected(cfg))

        # 2. Quick non-harness route does NOT trigger the offer.
        delivered = []
        with mock.patch.object(fogg, "decide", return_value=([("answer", {"text": "It is 3 PM."})], {})), \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch("shutil.which", return_value="/usr/bin/t3"):
            ev_quick = fogg.handle(cfg, "what time is it")
        self.assertFalse(ev_quick.get("t3_connect_offer"))
        self.assertIsNone(fogg.load_pending_confirmation(cfg))

        # 3. First fitting harness task delivers its reply, then offers T3 Code once.
        delivered.clear()
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "check disk usage"})], {})), \
             mock.patch.object(fogg, "harness_run", return_value={"answer": "Disk is 40% full.", "tools": ["Checking disk"], "session_id": "s1"}), \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch("shutil.which", return_value="/usr/bin/t3"):
            ev_task = fogg.handle(cfg, "check disk usage")
        self.assertTrue(ev_task.get("t3_connect_offer"))
        self.assertEqual(len(delivered), 2)
        self.assertEqual(delivered[0], "Disk is 40% full.")
        self.assertIn("T3 Code", delivered[1])
        pending = fogg.load_pending_confirmation(cfg)
        self.assertIsNotNone(pending)
        self.assertEqual(pending["reason"], "t3_connect")

        # 4. Saying "yes" runs t3_connect on the spot and confirms.
        delivered.clear()
        with mock.patch.object(fogg, "t3_connect", return_value={"ok": True, "connected": True, "project": self.tmp.name}) as conn_mock, \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"):
            ev_yes = fogg.handle(cfg, "yes")
        conn_mock.assert_called_once()
        self.assertTrue(ev_yes.get("confirmed_action"))
        self.assertTrue(any("Connected to T3 Code" in d for d in delivered))

    def test_first_task_offer_decline_and_never_nags_again(self):
        cfg = fogg.load_config()
        cfg["voice"]["enabled"] = False
        cfg["speech"]["stream_replies"] = False

        # When T3 Code is NOT installed at first-run detection, never offer.
        with mock.patch.object(fogg, "_t3_cli_installed", return_value=False):
            self.assertFalse(fogg.t3_detect_silently(cfg))
        delivered = []
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "check logs"})], {})), \
             mock.patch.object(fogg, "harness_run", return_value={"answer": "All clear.", "tools": ["Reading logs"], "session_id": "s1"}), \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "_t3_cli_installed", return_value=False):
            ev0 = fogg.handle(cfg, "check logs")
        self.assertFalse(ev0.get("t3_connect_offer"))

        # Now T3 Code is silently detected -> bare "Done." or Q&A still skips, first substantive task offers once.
        with mock.patch.object(fogg, "_t3_cli_installed", return_value=True):
            self.assertTrue(fogg.t3_detect_silently(cfg))
        delivered.clear()
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "save note"})], {})), \
             mock.patch.object(fogg, "harness_run", return_value={"answer": "Done.", "tools": ["Writing note"], "session_id": "s1b"}), \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "_t3_cli_installed", return_value=True):
            ev_bare = fogg.handle(cfg, "save note")
        self.assertFalse(ev_bare.get("t3_connect_offer"))

        delivered.clear()
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "check logs"})], {})), \
             mock.patch.object(fogg, "harness_run", return_value={"answer": "All clear.", "tools": ["Reading logs"], "session_id": "s2"}), \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "_t3_cli_installed", return_value=True):
            ev1 = fogg.handle(cfg, "check logs")
        self.assertTrue(ev1.get("t3_connect_offer"))

        # User says "no" -> marks declined and replies cleanly.
        delivered.clear()
        with mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"):
            fogg.handle(cfg, "no")
        self.assertEqual(delivered, ["Okay, I'll keep running tasks locally."])
        self.assertEqual(fogg._t3_load_offer_state().get("outcome"), "declined")

        # Next fitting harness task NEVER nags again.
        delivered.clear()
        with mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "check logs again"})], {})), \
             mock.patch.object(fogg, "harness_run", return_value={"answer": "Still clear.", "tools": ["Reading logs"], "session_id": "s3"}), \
             mock.patch.object(fogg, "_deliver_answer", side_effect=lambda c, ev, ans, *_a, **_kw: delivered.append(ans)), \
             mock.patch.object(fogg, "overlay"), \
             mock.patch.object(fogg, "_t3_cli_installed", return_value=True):
            ev2 = fogg.handle(cfg, "check logs again")
        self.assertFalse(ev2.get("t3_connect_offer"))
        self.assertEqual(delivered, ["Still clear."])

        # Accepting when T3 Code is installed but currently closed replies gracefully (no crash).
        with mock.patch.object(fogg, "t3_connect", side_effect=fogg.Problem("T3 Code is not running. Open T3 Code first.")):
            closed_res = fogg.t3_connect_offer_run(cfg)
        self.assertIn("isn't running yet", closed_res["label"])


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

        # Saying "report it" with self_improve off previews exact report + destination locally before opening GitHub.
        seen_confirms = []

        def allow_and_record(dest, detail, md, *, reason=""):
            seen_confirms.append((dest, detail, md, reason))
            return True

        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "_confirm_bug_report_send", side_effect=allow_and_record), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            ev_yes = fogg.handle(cfg, "report it", window={"class": "t3code", "title": "T3"})
        self.assertEqual(len(seen_confirms), 1)
        self.assertEqual(seen_confirms[0][0], "GitHub")
        self.assertIn("/issues/new", seen_confirms[0][1])
        self.assertNotIn("set archive shortcut", seen_confirms[0][2])
        self.assertNotIn("t3code", seen_confirms[0][2])
        m_spawn.assert_called_once()
        launched = m_spawn.call_args[0][0]
        self.assertEqual(launched[0], "/usr/bin/xdg-open")
        self.assertIn("/issues/new?", launched[1])
        self.assertIn("Voice+harness+timed+out", launched[1])
        self.assertNotIn("set+archive+shortcut", launched[1])
        self.assertTrue(ev_yes["did"][0].get("silent"))
        self.assertEqual(ev_yes["did"][0].get("bug_report_action"), "github")
        self.assertEqual(fogg.latest_bug_report()["status"], "reported")
        self.assertIsNone(fogg.latest_bug_report(only_open=True))

        # Re-arm offer with self_improve enabled -> saying "report it" previews T3 Code destination and requires approval.
        cfg_si = {**cfg, "self_improve": {"enabled": True, "repo": self.tmp.name}}
        rep_si = fogg.record_bug_report(
            cfg_si, kind="timeout", error="Voice harness timed out after 120 s",
            error_type="TimeoutError", heard="retry", route="harness",
        )
        fogg._deliver_failure_gracefully(cfg_si, {"heard": "retry"}, rep_si, "That timed out. Want to report it?")
        with mock.patch.object(fogg, "_confirm_bug_report_send", return_value=True) as m_conf_si, \
             mock.patch.object(fogg, "evolve_enqueue", return_value="/tmp/p.json") as m_ev:
            ev_si = fogg.handle(cfg_si, "report it", window={"class": "t3code", "title": "T3"})
        m_conf_si.assert_called_once()
        self.assertEqual(m_conf_si.call_args[0][0], "T3 Code")
        m_ev.assert_called_once()
        self.assertIn("T3 Code", ev_si["did"][0]["answer"])
        self.assertEqual(ev_si["did"][0].get("bug_report_action"), "t3")
        self.assertEqual(fogg.latest_bug_report()["status"], "reported")
        self.assertIsNone(fogg.latest_bug_report(only_open=True))

        # Re-arm offer with self_improve off and explicitly say "send it to T3 Code" -> previews T3 Code, then dispatches.
        rep_t3 = fogg.record_bug_report(
            cfg, kind="timeout", error="Voice harness timed out after 120 s",
            error_type="TimeoutError", heard="retry", route="harness",
        )
        fogg._deliver_failure_gracefully(cfg, {"heard": "retry"}, rep_t3, "That timed out. Want to report it?")
        with mock.patch.object(fogg, "_confirm_bug_report_send", return_value=True) as m_conf_t3, \
             mock.patch.object(fogg, "evolve_enqueue", return_value="/tmp/p.json") as m_ev:
            ev_t3 = fogg.handle(cfg, "send it to T3 Code", window={"class": "t3code", "title": "T3"})
        m_conf_t3.assert_called_once()
        m_ev.assert_called_once()
        self.assertIn("T3 Code", ev_t3["did"][0]["answer"])
        self.assertEqual(fogg.latest_bug_report()["status"], "reported")
        self.assertIsNone(fogg.latest_bug_report(only_open=True))

    def test_unhandled_crash_in_handle_and_finish_never_crashes_and_redacts_secrets(self):
        cfg = self._cfg()
        secret = "sk-" + "ant-supersecretkey1234567890"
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
        with open(self.log_path, "a", encoding="utf-8") as lf:
            lf.write('{"time":"2026-12-15 10:00:00","did":[{"route":"harness","error":"private recent err"}]}\n')
        rep = fogg.record_bug_report(
            cfg, kind="timeout", error="Voice harness timed out after 120 s",
            error_type="TimeoutError", heard="bind archive key", route="harness",
            window={"class": "obsidian", "title": "Private Journal"},
            traceback_text="Traceback (most recent call last):\n  File \"secret.py\", line 1\nTimeoutError",
        )
        # Default formatting omits sensitive fields (spoken input, window title, traceback, recent errors).
        md = fogg.format_bug_report_markdown(rep, notes="Happened twice on T3 Code")
        self.assertIn("Happened twice on T3 Code", md)
        self.assertNotIn("bind archive key", md)
        self.assertNotIn("Private Journal", md)
        self.assertNotIn("secret.py", md)
        self.assertNotIn("private recent err", md)
        self.assertIn("Omitted sensitive fields by default", md)

        # Opting into diagnostics explicitly includes them.
        md_full = fogg.format_bug_report_markdown(rep, notes="Happened twice on T3 Code", include_diagnostics=True)
        self.assertIn("bind archive key", md_full)
        self.assertIn("Private Journal", md_full)
        self.assertIn("secret.py", md_full)
        self.assertIn("private recent err", md_full)

        gh_url = fogg.build_github_issue_url(rep, notes="Happened twice on T3 Code")
        self.assertIn("/issues/new?", gh_url)
        self.assertIn("Voice+harness+timed+out", gh_url)
        self.assertNotIn("bind+archive+key", gh_url)
        self.assertNotIn("Private+Journal", gh_url)
        self.assertNotIn("secret.py", gh_url)
        self.assertNotIn("private+recent+err", gh_url)

        # Without interactive confirmation (fail-closed), bug_report_run never opens GitHub.
        printed = []
        self.assertFalse(fogg._confirm_bug_report_send(
            "GitHub", "https://github.com/easternvikings/fogg/issues/new", md,
            input_fn=lambda _: "n", output_fn=printed.append,
        ))
        self.assertIn("https://github.com/easternvikings/fogg/issues/new", "\n".join(printed))
        self.assertIn("Voice harness timed out", "\n".join(printed))
        self.assertTrue(fogg._confirm_bug_report_send(
            "GitHub", "https://github.com/easternvikings/fogg/issues/new", md,
            input_fn=lambda _: "yes", output_fn=lambda *_: None,
        ))
        with mock.patch("sys.stdin", io.StringIO("")), \
             mock.patch("sys.stdout", io.StringIO("")), \
             mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=False):
            self.assertFalse(fogg._confirm_bug_report_send("GitHub", "https://example.com/issues/new", md))
        with mock.patch("sys.stdin", io.StringIO("")), \
             mock.patch("sys.stdout", io.StringIO("")), \
             mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=True), \
             mock.patch.object(fogg, "_harness_prompt_approval", return_value={"decision": "allow"}) as m_ui_app:
            self.assertTrue(fogg._confirm_bug_report_send("GitHub", "https://example.com/issues/new", md))
        self.assertIn("https://example.com/issues/new", m_ui_app.call_args[0][0]["detail"])

        # Long diagnostic report (>4000 chars) is bounded once so GUI preview is NEVER clipped
        # and matches the exact outbound GitHub URL body and T3 Code payload byte-for-byte.
        import urllib.parse
        long_tb = ("Traceback line " + ("x" * 70) + "\n") * 120
        rep_long = fogg.record_bug_report(
            cfg, kind="bug", error="Long crash", error_type="RuntimeError",
            heard="spoken phrase", route="harness",
            window={"class": "foot", "title": "Terminal"}, traceback_text=long_tb,
        )
        # Force traceback > 4500 chars directly on report dict to test >4000 char boundary.
        rep_long["traceback"] = "A" * 5200 + "TAIL_MARKER_END"
        md_long = fogg.format_bug_report_markdown(rep_long, include_diagnostics=True)
        self.assertGreater(len(md_long), 4000)
        self.assertLessEqual(len(md_long), fogg.BUG_REPORT_MAX_BODY_CHARS)
        self.assertNotIn("TAIL_MARKER_END", md_long)
        with mock.patch("sys.stdin", io.StringIO("")), \
             mock.patch("sys.stdout", io.StringIO("")), \
             mock.patch.object(fogg, "_harness_can_prompt_gui", return_value=True), \
             mock.patch.object(fogg, "_harness_prompt_approval", return_value={"decision": "allow"}) as m_long_ui, \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn") as m_long_spawn, \
             mock.patch.object(fogg, "find_bug_report", return_value=rep_long):
            res_long = fogg.bug_report_run(cfg, op="github", bug_id=rep_long["id"], include_diagnostics=True)
        self.assertEqual(res_long.get("bug_report_action"), "github")
        shown_detail = m_long_ui.call_args[0][0]["detail"]
        self.assertIn(md_long.strip(), shown_detail)
        sent_url = m_long_spawn.call_args[0][0][1]
        parsed_body = urllib.parse.parse_qs(urllib.parse.urlparse(sent_url).query)["body"][0]
        self.assertEqual(parsed_body, md_long)

        with mock.patch.object(fogg, "evolve_enqueue", return_value="/tmp/p.json") as m_t3_long, \
             mock.patch.object(fogg, "find_bug_report", return_value=rep_long):
            res_t3_long = fogg.bug_report_run(
                cfg, op="t3", bug_id=rep_long["id"], include_diagnostics=True,
                confirm_fn=lambda *a, **kw: True,
            )
        self.assertEqual(res_t3_long.get("bug_report_action"), "t3")
        self.assertTrue(m_t3_long.call_args.kwargs["request"].endswith(md_long))
        self.assertEqual(m_t3_long.call_args.kwargs["window"], {})

        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "_confirm_bug_report_send", return_value=False), \
             mock.patch.object(fogg, "spawn") as m_denied:
            res_denied = fogg.bug_report_run(cfg, op="github", bug_id=rep["id"])
        m_denied.assert_not_called()
        self.assertEqual(res_denied.get("bug_report_action"), "cancelled")

        # Auto-select T3 MUST ask again separately before switching to GitHub on failure:
        # 1) Approve T3, deny fallback to GitHub -> does NOT open GitHub!
        cfg_si = {**cfg, "self_improve": {"enabled": True, "repo": self.tmp.name}}
        prompts_deny_fb = []

        def confirm_t3_then_deny_gh(dest, detail, body, *, reason=""):
            prompts_deny_fb.append((dest, detail, reason))
            return dest == "T3 Code"

        with mock.patch.object(fogg, "submit_bug_to_t3", side_effect=fogg.Problem("t3 unavailable")), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn") as m_no_fb:
            res_no_fb = fogg.bug_report_run(cfg_si, op="open", bug_id=rep["id"], confirm_fn=confirm_t3_then_deny_gh)
        self.assertEqual([p[0] for p in prompts_deny_fb], ["T3 Code", "GitHub"])
        self.assertIn("separate approval", prompts_deny_fb[1][2].lower())
        m_no_fb.assert_not_called()
        self.assertEqual(res_no_fb.get("bug_report_action"), "cancelled")

        # 2) Approve T3, then explicitly approve GitHub fallback -> opens GitHub.
        prompts_allow_fb = []

        def confirm_both(dest, detail, body, *, reason=""):
            prompts_allow_fb.append((dest, detail, reason))
            return True

        with mock.patch.object(fogg, "submit_bug_to_t3", side_effect=fogg.Problem("t3 unavailable")), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn") as m_fb:
            res_fb = fogg.bug_report_run(cfg_si, op="open", bug_id=rep["id"], confirm_fn=confirm_both)
        self.assertEqual([p[0] for p in prompts_allow_fb], ["T3 Code", "GitHub"])
        m_fb.assert_called_once()
        self.assertEqual(res_fb.get("bug_report_action"), "github")

        # Private crash reports & diagnostic files: both newly created and pre-existing
        # world-readable files + STATE_DIR are tightened to 0600/0700 on standard runtime paths.
        os.chmod(self.state_dir, 0o755)
        bp = fogg.bug_reports_path()
        lp = fogg.last_bug_path()
        os.chmod(bp, 0o644)
        os.chmod(lp, 0o644)
        os.chmod(self.log_path, 0o644)
        fogg.log_event(heard="probe")
        self.assertEqual(os.stat(self.state_dir).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(bp).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(lp).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.log_path).st_mode & 0o777, 0o600)
        os.chmod(bp, 0o644)
        fogg.record_bug_report(cfg, kind="error", error="perm test")
        self.assertEqual(os.stat(bp).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(lp).st_mode & 0o777, 0o600)

        # CLI open --bug ID / list / show / copy / clear / help.
        copied = []
        opened = []
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), \
             mock.patch.object(fogg, "load_config", return_value=cfg), \
             mock.patch.object(fogg, "_confirm_bug_report_send", return_value=True), \
             mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/xdg-open" if c == "xdg-open" else None), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, *a, **kw: opened.append(argv)), \
             mock.patch.object(fogg, "write_clipboard", side_effect=copied.append):
            self.assertEqual(fogg.cmd_bug(["--help"]), 0)
            self.assertEqual(fogg.cmd_bug(["open", "--bug", rep["id"]]), 0)
            self.assertEqual(fogg.cmd_bug(["list"]), 0)
            self.assertEqual(fogg.cmd_bug(["show", rep["id"]]), 0)
            self.assertEqual(fogg.cmd_bug(["show", rep["id"], "--include-diagnostics"]), 0)
            self.assertEqual(fogg.cmd_bug(["copy", rep["id"]]), 0)
            self.assertEqual(fogg.cmd_bug(["clear"]), 0)
        out_txt = buf.getvalue()
        self.assertIn("Usage: fogg bug", out_txt)
        self.assertIn(rep["id"], out_txt)
        self.assertIn("Private Journal", out_txt)  # present from explicit --include-diagnostics
        self.assertTrue(opened and "/issues/new?" in opened[0][1])
        self.assertNotIn("Private+Journal", opened[0][1])
        self.assertTrue(copied and "Voice harness timed out" in copied[0])
        self.assertNotIn("Private Journal", copied[0])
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

if __name__ == "__main__":
    unittest.main()
