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
            cwd="/home/user", heard="pause music",
        )
        self.assertFalse(p_safe["destructive"])
        self.assertTrue(p_safe["allow_task_option"])
        self.assertEqual(p_safe["detail"], "playerctl pause")
        self.assertEqual(p_safe["heard"], "pause music")

        p_del = fogg._harness_build_approval_payload(
            cfg_base,
            {"tool_name": "Bash", "input": {"command": "rm -rf ~/Downloads/old"}},
            cwd="/home/user", heard="delete old downloads",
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

    def test_command_permissions_toggle_settings_cli_and_tool_loop(self):
        import io
        from contextlib import redirect_stdout
        from ui import settings as ui_settings

        cfg_path = os.path.join(self.tmp.name, "perm_toggle.toml")
        with open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write('[harness]\npermission_mode = "manual"\nallow_bypass_permissions = false\n')

        # 1) Atomic toggle helper switches cleanly between permissionless and ask-for-permissions.
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg0 = fogg.load_config()
            hs0 = fogg.harness_settings(cfg0)
            self.assertFalse(hs0["permissionless"])
            self.assertEqual(ui_settings.format_command_permissions_state(hs0)[0], True)

            applied_off = fogg.set_harness_ask_permissions(False, path=cfg_path)
            self.assertEqual(applied_off[("harness", "permission_mode")], "bypassPermissions")
            self.assertIs(applied_off[("harness", "allow_bypass_permissions")], True)
            cfg_off = fogg.load_config()
            hs_off = fogg.harness_settings(cfg_off)
            self.assertEqual(hs_off["permission_mode"], "bypassPermissions")
            self.assertTrue(hs_off["allow_bypass_permissions"])
            self.assertTrue(hs_off["permissionless"])
            ask_off, sub_off = ui_settings.format_command_permissions_state(hs_off)
            self.assertFalse(ask_off)
            self.assertIn("Permissionless", sub_off)

            applied_on = fogg.set_harness_ask_permissions(True, path=cfg_path)
            self.assertEqual(applied_on[("harness", "permission_mode")], "manual")
            self.assertIs(applied_on[("harness", "allow_bypass_permissions")], False)
            cfg_on = fogg.load_config()
            hs_on = fogg.harness_settings(cfg_on)
            self.assertEqual(hs_on["permission_mode"], "manual")
            self.assertFalse(hs_on["allow_bypass_permissions"])
            self.assertFalse(hs_on["permissionless"])
            ask_on, sub_on = ui_settings.format_command_permissions_state(hs_on)
            self.assertTrue(ask_on)
            self.assertIn("permissionless", sub_on.lower())

            # Blocked bypass state keeps toggle ON with explanatory subtitle.
            hs_blocked = fogg.harness_settings({"harness": {"permission_mode": "bypassPermissions", "allow_bypass_permissions": False}})
            ask_blk, sub_blk = ui_settings.format_command_permissions_state(hs_blocked)
            self.assertTrue(ask_blk)
            self.assertIn("Allow Bypass", sub_blk)

            # Page aliases open Model & Agent settings.
            self.assertEqual(ui_settings.resolve_page_id("permissions"), "model")
            self.assertEqual(ui_settings.resolve_page_id("permissionless"), "model")

            # 2) CLI `fogg harness permissions` toggles and reports status.
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(fogg.cmd_harness(fogg.load_config(), ["permissions", "permissionless"]), 0)
            self.assertIn("permissionless", buf.getvalue().lower())
            self.assertTrue(fogg.harness_settings(fogg.load_config())["permissionless"])

            buf_st = io.StringIO()
            with redirect_stdout(buf_st):
                self.assertEqual(fogg.cmd_harness(fogg.load_config(), ["permissions", "status"]), 0)
            self.assertIn("permissionless", buf_st.getvalue().lower())

            buf_ask = io.StringIO()
            with redirect_stdout(buf_ask):
                self.assertEqual(fogg.cmd_harness(fogg.load_config(), ["permissions", "ask"]), 0)
            self.assertIn("ask", buf_ask.getvalue().lower())
            self.assertFalse(fogg.harness_settings(fogg.load_config())["permissionless"])

        # 3) Non-Claude tool loop honors ask-permissions vs permissionless when GUI is available.
        prompts = []

        def fake_prompt(payload, **_kw):
            prompts.append(payload)
            if "deny_me" in payload.get("detail", ""):
                return {"decision": "deny", "reason": "blocked in test"}
            return {"decision": "allow_task" if payload.get("allow_task_option") else "allow", "reason": "ok"}

        cfg_manual = {"harness": {"permission_mode": "manual", "allow_bypass_permissions": False}}
        cfg_bypass = {"harness": {"permission_mode": "bypassPermissions", "allow_bypass_permissions": True}}
        cfg_plan = {"harness": {"permission_mode": "plan"}}
        cfg_accept = {"harness": {"permission_mode": "acceptEdits"}}

        state = {"task_approved": False}
        # Read-only tool never prompts.
        ok, msg, _ = fogg._harness_authorize_tool_loop_call(
            cfg_manual, "read_file", {"path": "/etc/hosts"}, state=state, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok)
        self.assertEqual(msg, "")
        self.assertEqual(len(prompts), 0)

        # Manual mode prompts for shell and caches allow_task for subsequent non-destructive commands.
        ok1, _, _ = fogg._harness_authorize_tool_loop_call(
            cfg_manual, "shell", {"command": "echo hi"}, state=state, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok1)
        self.assertTrue(state["task_approved"])
        self.assertEqual(len(prompts), 1)
        ok2, _, _ = fogg._harness_authorize_tool_loop_call(
            cfg_manual, "shell", {"command": "echo hi2"}, state=state, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok2)
        self.assertEqual(len(prompts), 1)

        # Destructive command still prompts even after allow_task.
        ok3, _, appr3 = fogg._harness_authorize_tool_loop_call(
            cfg_manual, "shell", {"command": "rm -rf /tmp/foo"}, state=state, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok3)
        self.assertTrue(appr3)
        self.assertEqual(len(prompts), 2)
        self.assertTrue(prompts[-1]["destructive"])

        # Denial returns an error string and blocks execution.
        ok_deny, deny_msg, _ = fogg._harness_authorize_tool_loop_call(
            cfg_manual, "shell", {"command": "echo deny_me"}, state={"task_approved": False}, prompt_fn=fake_prompt,
        )
        self.assertFalse(ok_deny)
        self.assertIn("blocked in test", deny_msg)

        # Permissionless mode skips prompting completely for both shell and write_file.
        prompts_before = len(prompts)
        ok_bp1, _, _ = fogg._harness_authorize_tool_loop_call(
            cfg_bypass, "shell", {"command": "echo bypass_ok"}, state={"task_approved": False}, prompt_fn=fake_prompt,
        )
        ok_bp2, _, _ = fogg._harness_authorize_tool_loop_call(
            cfg_bypass, "write_file", {"path": "/tmp/x", "content": "1"}, state={"task_approved": False}, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok_bp1 and ok_bp2)
        self.assertEqual(len(prompts), prompts_before)

        # Plan mode blocks mutating calls without prompting; acceptEdits auto-allows write_file only.
        ok_plan, plan_msg, _ = fogg._harness_authorize_tool_loop_call(
            cfg_plan, "shell", {"command": "echo nope"}, state={"task_approved": False}, prompt_fn=fake_prompt,
        )
        self.assertFalse(ok_plan)
        self.assertIn("plan mode", plan_msg)
        ok_ae_w, _, _ = fogg._harness_authorize_tool_loop_call(
            cfg_accept, "write_file", {"path": "/tmp/x", "content": "1"}, state={"task_approved": False}, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok_ae_w)
        self.assertEqual(len(prompts), prompts_before)
        ok_ae_s, _, _ = fogg._harness_authorize_tool_loop_call(
            cfg_accept, "shell", {"command": "echo shell_still_prompts"}, state={"task_approved": False}, prompt_fn=fake_prompt,
        )
        self.assertTrue(ok_ae_s)
        self.assertEqual(len(prompts), prompts_before + 1)

        # 4) Bar widget & service QML expose the command permissions toggle cleanly.
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn("harnessPermissionless", svc_qml)
        self.assertIn("setCommandPermissions", svc_qml)
        self.assertIn("data.harness_permissionless", svc_qml)
        self.assertIn("triggerSetCommandPermissions", bar_qml)
        self.assertIn("triggerToggleCommandPermissions", bar_qml)
        # The toggle lives in the main widget window, not the model sub-view.
        main_qml, _, sub_qml = bar_qml[bar_qml.index("id: mainView"):].partition("id: modelView")
        self.assertIn("PermissionSwitch {", main_qml)
        self.assertIn('{ kind: "tile", id: "permissions" }', bar_qml)
        self.assertNotIn("PermissionSwitch {", sub_qml.partition("component PermissionSwitch")[0])
        self.assertNotIn("commandPerm\"", bar_qml)
        self.assertIn("Command permissions", bar_qml)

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

    def test_widget_barge_in_and_dual_shortcuts_wiring(self):
        # status_snapshot() exposes structured barge_in_mode / active / reason across modes.
        cfg_auto = {"wake": {"barge_in": "auto", "device": "auto"}}
        with mock.patch.object(fogg, "aec_device", return_value=fogg.AEC_SOURCE), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False):
            snap_aec = fogg.status_snapshot(cfg_auto)
        self.assertEqual(snap_aec["barge_in_mode"], "auto")
        self.assertIs(snap_aec["barge_in_active"], True)
        self.assertEqual(snap_aec["barge_in_reason"], "aec")

        with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
             mock.patch.object(fogg, "output_is_headphones", return_value=True):
            snap_hp = fogg.status_snapshot(cfg_auto)
        self.assertEqual(snap_hp["barge_in_mode"], "auto")
        self.assertIs(snap_hp["barge_in_active"], True)
        self.assertEqual(snap_hp["barge_in_reason"], "headphones")

        with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False):
            snap_no_aec = fogg.status_snapshot(cfg_auto)
        self.assertEqual(snap_no_aec["barge_in_mode"], "auto")
        self.assertIs(snap_no_aec["barge_in_active"], False)
        self.assertEqual(snap_no_aec["barge_in_reason"], "no_aec")

        snap_off = fogg.status_snapshot({"wake": {"barge_in": False}})
        self.assertEqual(snap_off["barge_in_mode"], "off")
        self.assertIs(snap_off["barge_in_active"], False)
        self.assertEqual(snap_off["barge_in_reason"], "off")

        snap_on = fogg.status_snapshot({"wake": {"barge_in": True}})
        self.assertEqual(snap_on["barge_in_mode"], "on")
        self.assertIs(snap_on["barge_in_active"], True)
        self.assertEqual(snap_on["barge_in_reason"], "always")

        # Service.qml & BarWidget.qml wire Interrupt (barge-in) toggle and equal Dictate + Agent shortcuts.
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        self.assertIn('property string bargeInMode: "auto"', svc_qml)
        self.assertIn("property bool bargeInActive: false", svc_qml)
        self.assertIn('property string bargeInReason: "off"', svc_qml)
        self.assertIn("function toggleBargeIn()", svc_qml)
        self.assertIn("function setBargeInMode(", svc_qml)
        self.assertIn("data.barge_in_mode", svc_qml)
        self.assertIn("data.barge_in_active", svc_qml)
        self.assertIn("data.barge_in_reason", svc_qml)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        self.assertIn('title: "Interrupt"', bar_qml)
        self.assertIn("bargeInActive", bar_qml)
        self.assertIn("triggerToggleBargeIn", bar_qml)
        self.assertIn('title: "Shortcuts"', bar_qml)
        self.assertIn('label: "Dictate"', bar_qml)
        self.assertIn('label: "Agent"', bar_qml)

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
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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

        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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
        with mock.patch.multiple(fogg, RUN=run_dir, STATE_DIR=state_dir, SOCK=sock_path), \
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
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.type_text({}, "Hi")

        self.assertIn("copied to clipboard", str(ctx.exception).lower())
        self.assertEqual([c[0] for c in calls], ["hyprctl", "wtype", "hyprctl", "wl-copy"])

        # 3. Outside Hyprland, `type_text()` skips `hyprctl eval`.
        calls.clear()
        env_no_hypr = {k: v for k, v in os.environ.items() if k != "HYPRLAND_INSTANCE_SIGNATURE"}
        with mock.patch.dict(os.environ, env_no_hypr, clear=True), \
             mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to"), \
             mock.patch("subprocess.run", side_effect=_fake_run):
            fogg.type_text({}, "Plain")

        self.assertEqual(calls, [["wtype", "-d", "1", "--", "Plain"]])

    def test_omarchy_orb_theme_config_and_wiring(self):
        # 1. Default config.toml enables Omarchy theme adaptation for the orb.
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            defaults = tomllib.load(fh)
        self.assertEqual(defaults["overlay"]["theme"], "omarchy")

        # 2. Setting normalization accepts canonical values and aliases, and rejects garbage.
        self.assertEqual(fogg.normalize_setting("overlay", "theme", "omarchy"), "omarchy")
        self.assertEqual(fogg.normalize_setting("overlay", "theme", "auto"), "omarchy")
        self.assertEqual(fogg.normalize_setting("overlay", "theme", "classic"), "classic")
        self.assertEqual(fogg.normalize_setting("overlay", "theme", "prism"), "classic")
        self.assertEqual(fogg.normalize_setting("overlay", "theme", "custom"), "custom")
        with self.assertRaises(fogg.Problem):
            fogg.normalize_setting("overlay", "theme", "neon-unicorn")

        # 3. style_of(cfg) forwards normalized overlay.theme (and falls back safely if corrupt).
        s_omarchy = fogg.style_of({"overlay": {"size": 180, "theme": "auto", "colors": ["#112233", "#445566", "#778899", "#aabbcc"]}})
        self.assertEqual(s_omarchy["theme"], "omarchy")
        s_classic = fogg.style_of({"overlay": {"theme": "classic"}})
        self.assertEqual(s_classic["theme"], "classic")
        s_custom = fogg.style_of({"overlay": {"theme": "custom"}})
        self.assertEqual(s_custom["theme"], "custom")
        s_bad = fogg.style_of({"overlay": {"theme": "bogus"}})
        self.assertEqual(s_bad["theme"], "omarchy")

        # 4. QML, Service.qml, and spark.frag wire live Omarchy theme syncing & shader uniforms.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc = fh.read()
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as fh:
            frag = fh.read()
        self.assertIn('property string orbTheme: "omarchy"', qml)
        self.assertIn("theme.generation", qml)
        self.assertIn("colors.toml", qml)
        self.assertIn("function reloadOmarchyTheme()", qml)
        self.assertNotIn("import qs.Commons", qml)
        self.assertIn("sparkOverlay.reloadOmarchyTheme()", svc)
        for uniform_decl in ("float lightMode;", "vec4 bodyCol;", "vec4 rainCol;", "vec4 alarmCol;", "vec4 iceCol;"):
            self.assertIn(uniform_decl, frag)
        # Running commands/code keeps the orb round with spinning ribbons + Matrix rain (no squircle/lattice).
        self.assertIn("return length(q) - rr;", frag)
        self.assertNotIn("0.80 * code", frag)
        self.assertIn('v !== "scan" ? 1 : 0', qml)

    def test_dictation_overlay_lock_clipboard_warming_and_bubble_ux(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()

        # Snappy dictation entrance (110ms presence, 0.84->1.0 scale, 45ms delayed opening tick)
        # and Instant Snap release (140ms zero-spin contract & extinguish, 100ms bubble fade+sink,
        # 80ms linear reduced-motion fallback, trailing lock-in suppression, no twinkle/spin-out).
        self.assertIn("root.isDictate ? 110 : 180", qml)
        self.assertIn("0.84 + 0.16 * root.presence", qml)
        self.assertIn("id: openTickTimer", qml)
        self.assertIn("interval: 45", qml)
        self.assertIn("vdt / 0.26", qml)
        self.assertNotIn("spinOutT", qml)
        self.assertIn("property bool snapOut: false", qml)
        self.assertIn("property bool dictateReleased: false", qml)
        self.assertIn("readonly property real snapDur: reduceMotion ? 0.08 : 0.14", qml)
        self.assertIn("1 - 0.14 * snapProgress * snapProgress", qml)
        self.assertIn("function beginDictateSnap()", qml)
        self.assertIn("if (!reduced && !root.snapOut)", qml)
        self.assertIn("const fallRate = root.snapOut ? 20 : 5;", qml)
        self.assertIn("enabled: !(root.phase === \"idle\" && root.snapT > 0)", qml)
        self.assertNotIn("lockFlashAnim", qml)
        self.assertIn("if (isLock && caption.length === 0)", qml)

        # Accepts both hold & ms (with 950ms fast-path action default & 1300ms standard default),
        # both typed forms, lock & clipboard kinds, warming shimmer, and fast-path instant snap / cancel dissolve.
        self.assertIn("const explicitHold = m.hold > 0 ? m.hold : (m.ms > 0 ? m.ms : 0);", qml)
        self.assertIn("? 950 : 1300;", qml)
        self.assertIn("function beginFastSnap()", qml)
        self.assertIn("function triggerTapFlash(peak, ms)", qml)
        self.assertIn("readonly property real fastSnapDur: reduceMotion ? 0.08 : 0.12", qml)
        self.assertIn('m.state === "done" && Boolean(m.fast)', qml)
        self.assertIn('m.reason === "cancel"', qml)
        self.assertIn('m.state === "typed"', qml)
        self.assertIn("m.typed === true", qml)
        self.assertIn('m.kind === "lock"', qml)
        self.assertIn('m.kind === "clipboard"', qml)
        self.assertIn('root.kind === "clipboard"', qml)
        self.assertIn("id: warmingCaptionTimer", qml)
        self.assertIn('root.caption = "Warming up…"', qml)
        self.assertIn("else if (root.dictateWarming)", qml)
        # STT install progress bar is allowed during dictation too.
        prog_block = qml[qml.index("id: progressBox"):qml.index("id: progressLabelTxt")]
        self.assertNotIn("!root.isDictate", prog_block)

        # Bubble-mode streaming polish: smooth width growth, left-align on multi-line,
        # breathing caret hidden during polishing, and tail-scrolling without ElideRight.
        self.assertIn("Behavior on width {", qml)
        self.assertIn("duration: 90", qml)
        self.assertIn("readonly property bool multiLineWriting:", qml)
        self.assertIn("property real caretAlpha:", qml)
        self.assertIn("bubble.writing && !root.polishing", qml)
        self.assertIn("bubble.writing ? Text.ElideNone : Text.ElideRight", qml)
        self.assertIn("clip: bubble.writing && !label.useEdit", qml)

    def test_fog_ribbon_stands_alone_without_an_orb(self):
        import re
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        with open(os.path.join(HERE, "overlay", "fogg_ribbon.frag"), encoding="utf-8") as fh:
            frag = fh.read()

        def block(src, start, enclosing=False):
            # The braces-balanced body that opens after `start`, or the one `start` sits in.
            i = src.index(start)
            j = src.rindex("{", 0, i) if enclosing else src.index("{", i)
            depth = 0
            for k in range(j, len(src)):
                depth += {"{": 1, "}": -1}.get(src[k], 0)
                if depth == 0:
                    return src[j:k + 1]
            self.fail(f"Unbalanced braces after {start!r}")

        # The bead belongs to Original Orb and Nestled Cradle only: in Fog Ribbon
        # it has no alpha and is not visible, live task or not.
        spark = block(qml, "id: spark\n", enclosing=True)
        self.assertIn("readonly property real styleAlpha: root.isOrbStyle ? 1 : (root.isCradleStyle ? root.cradleOrbVis : 0)", spark)
        self.assertIn("visible: opacity > 0.004 && (root.isOrbStyle || root.isCradleStyle)", spark)
        self.assertIn("* countdownAlpha * styleAlpha", spark)
        self.assertNotIn("root.usesFogShader ? root.cradleOrbVis", spark)
        self.assertNotIn("root.isOrbStyle || root.usesFogShader", spark)
        self.assertIn("(root.isCradleStyle && root.isDictate && root.hasLiveTask) ? 1 : 0", spark)

        # The blend state never asks for an orb in Fog Ribbon, keeps the mist awake
        # there (also as the main style), and leaves Nestled Cradle as it was.
        sync = block(qml, "function syncCradleState(")
        self.assertIn("const standalone = isFogStyle;", sync)
        self.assertIn("const live = hasLiveTask && !standalone;", sync)
        self.assertIn("const wantOrb = !standalone && (!dictating || live);", sync)
        self.assertIn("const tWake = (dictating || standalone) ? 1 : 0;", sync)
        self.assertIn("const tScale = (dictating && live) ? 0.62 : 1.0;", sync)
        self.assertIn("const tLift = (dictating && live) ? -0.14 : 0.0;", sync)
        self.assertIn("const tHorizon = standalone ? 0.24 : (dictating ? (live ? 0.24 : 0.14) : 0.42);", sync)

        # Fog Ribbon is the mist alone: the hearth on, no silk, and the item is
        # never told a bead is drawn over it. Cradle keeps its silk and its bead.
        ribbon = block(qml, "id: fogRibbon\n", enclosing=True)
        self.assertIn("property real hearth: root.isFogStyle ? 1.0 : 0.0", ribbon)
        self.assertIn("property real silkMix: root.isFogStyle ? 0.0 : 0.55", ribbon)
        self.assertIn("property real wake: root.cradleWake", ribbon)
        self.assertIn("(root.isCradleStyle && root.cradleOrbVis > 0.004) ? 1.0 : 0.0)", ribbon)
        self.assertIn("Behavior on hearth {", ribbon)

        # Shader and QML stay in exact sync: every uniform of the block is fed
        # by a property of the same name, and of the right kind.
        m = re.search(r"layout\(std140, binding = 0\) uniform buf \{(.*?)\n\};", frag, re.S)
        self.assertIsNotNone(m)
        uniforms = re.findall(r"^\s*(float|vec4)\s+(\w+);", m.group(1), re.M)
        names = [n for _, n in uniforms]
        self.assertIn("hearth", names)
        self.assertEqual(len(names), len(set(names)))
        for kind, name in uniforms:
            if name == "qt_Opacity":
                continue
            want = r"property real " if kind == "float" else r"property (?:vector4d|color) "
            self.assertRegex(ribbon, want + name + r":", f"fogRibbon does not feed `{name}`")
        fed = re.findall(r"^\s*property (?:real|vector4d|color) (\w+):", ribbon, re.M)
        self.assertEqual(sorted(fed), sorted(n for n in names if n != "qt_Opacity"))

        # The standalone look is its own switch in the shader: it needs the mist
        # awake, and with `hearth` 0 (Nestled Cradle) every term of it is zero.
        self.assertIn("#version 440", frag)
        self.assertIn("float alone = clamp(hearth, 0.0, 1.0) * awake;", frag)
        self.assertIn("float glow = 0.0, heart = 0.0, aura = 0.0, pearl = 0.0;", frag)
        self.assertIn("vec3 hearthCol = vec3(1.0);", frag)
        body = frag[frag.index("void main()"):]
        self.assertGreaterEqual(body.count("if (alone > 0.001) {"), 3)
        for line in body.splitlines():
            code = line.split("//")[0]
            if re.search(r"\bhearth\b", code):
                self.assertIn("float alone = clamp(hearth, 0.0, 1.0) * awake;", code)

    def test_overlay_styles_cradle_silk_and_orb(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            defaults = tomllib.load(fh)
        self.assertEqual(defaults["overlay"]["style"], "cradle")
        self.assertEqual(defaults["overlay"]["dictation_style"], "fog")

        # Canonical values, aliases, and invalid rejection.
        for raw, want in (
            ("cradle", "cradle"),
            ("nestled-cradle", "cradle"),
            ("fog", "fog"),
            ("fog-ribbon", "fog"),
            ("mist", "fog"),
            ("silk", "silk"),
            ("silk-ribbon", "silk"),
            ("ribbon", "silk"),
            ("orb", "orb"),
            ("original", "orb"),
            ("original-orb", "orb"),
        ):
            self.assertEqual(fogg.normalize_setting("overlay", "style", raw), want)
        with self.assertRaises(fogg.Problem):
            fogg.normalize_setting("overlay", "style", "wireframe-cube")

        # style_of(cfg) forwards normalized overlay.style and falls back safely.
        self.assertEqual(fogg.style_of({"overlay": {"style": "nestled-cradle"}})["style"], "cradle")
        self.assertEqual(fogg.style_of({"overlay": {"style": "fog-ribbon"}})["style"], "fog")
        self.assertEqual(fogg.style_of({"overlay": {"style": "ribbon"}})["style"], "silk")
        self.assertEqual(fogg.style_of({"overlay": {"style": "original"}})["style"], "orb")
        self.assertEqual(fogg.style_of({"overlay": {"style": "bogus"}})["style"], "cradle")

        # QML wires all four styles, speech-gated flow, follow-up warm wisp, and all three compiled shaders.
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            qml = fh.read()
        self.assertIn('property string agentStyle: "cradle"', qml)
        self.assertIn('property string dictationStyle: "fog"', qml)
        self.assertIn('readonly property string overlayStyle: (isDictate && dictationStyle !== "") ? dictationStyle : agentStyle', qml)
        self.assertIn('Qt.resolvedUrl("spark.frag.qsb")', qml)
        self.assertIn('Qt.resolvedUrl("fogg_ribbon.frag.qsb")', qml)
        self.assertIn('Qt.resolvedUrl("silk_ribbon.frag.qsb")', qml)
        self.assertIn("property real voiceFlow: 0", qml)
        self.assertIn("function syncCradleState(", qml)
        self.assertIn("b.aLens = i === 0 && isDictate && !usesFogShader ? 1 : 0;", qml)
        self.assertIn("property real silkMix: root.isFogStyle ? 0.0 : 0.55", qml)
        self.assertIn("property real wane: spark.wane", qml)
        self.assertIn("property real dusk: spark.dusk", qml)

        # Clean-room MIT ribbon shaders keep full colour (no monochrome iceCol) and honour qt_Opacity.
        for name in ("fogg_ribbon.frag", "silk_ribbon.frag"):
            p = os.path.join(HERE, "overlay", name)
            self.assertTrue(os.path.isfile(p + ".qsb"), f"Missing compiled {name}.qsb")
            with open(p, encoding="utf-8") as fh:
                src = fh.read()
            self.assertIn("SPDX-License-Identifier: MIT", src)
            self.assertIn("* qt_Opacity;", src)
            self.assertIn("float lightMode;", src)
            self.assertIn("float wane;", src)
            self.assertIn("float dusk;", src)
            self.assertNotIn("iceCol", src)

        # Settings UI exposes Overlay Style and Dictation Style with all four choices.
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertIn('"Overlay Style"', settings_src)
        self.assertIn('"Dictation Style"', settings_src)
        self.assertIn('"Nestled Cradle (Silk-in-Fog + Orb)"', settings_src)
        self.assertIn('"Fog Ribbon (Volumetric Mist)"', settings_src)
        self.assertIn('"Silk Ribbon (Full Color)"', settings_src)
        self.assertIn('"Original Orb (Classic)"', settings_src)

        # Voice execution helper switches, cycles, lists, persists config, and updates live cfg.
        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "config.toml")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write('[overlay]\nstyle = "cradle"\n')
            cfg = {"_path": cfg_path, "overlay": {"style": "cradle"}}
            res_set = fogg.overlay_style_run(cfg, op="set", style="silk ribbon")
            self.assertEqual(res_set["label"], "Overlay · Silk Ribbon")
            self.assertTrue(res_set["silent"])
            self.assertEqual(cfg["overlay"]["style"], "silk")
            with open(cfg_path, "rb") as fh:
                self.assertEqual(tomllib.load(fh)["overlay"]["style"], "silk")

            res_next = fogg.overlay_style_run(cfg, op="next")
            self.assertEqual(res_next["label"], "Overlay · Original Orb")
            self.assertEqual(cfg["overlay"]["style"], "orb")

            res_prev = fogg.overlay_style_run(cfg, op="prev")
            self.assertEqual(res_prev["label"], "Overlay · Silk Ribbon")
            self.assertEqual(cfg["overlay"]["style"], "silk")

            res_list = fogg.overlay_style_run(cfg, op="list")
            self.assertIn("Silk Ribbon", res_list["answer"])
            self.assertIn("Fog Ribbon", res_list["answer"])
            self.assertIn("Nestled Cradle", res_list["answer"])
            self.assertIn("Original Orb", res_list["answer"])

            # Dictation-only design is independent from the agent overlay design.
            res_f = fogg.overlay_style_run(cfg, op="set", style="fog ribbon", target="dictation")
            self.assertEqual(res_f["label"], "Dictation · Fog Ribbon")
            self.assertEqual(cfg["overlay"]["dictation_style"], "fog")
            res_d = fogg.overlay_style_run(cfg, op="set", style="silk", target="dictation")
            self.assertEqual(res_d["label"], "Dictation · Silk Ribbon")
            self.assertEqual(cfg["overlay"]["dictation_style"], "silk")
            self.assertEqual(cfg["overlay"]["style"], "silk")
            fogg.overlay_style_run(cfg, op="set", style="cradle")
            self.assertEqual(cfg["overlay"]["dictation_style"], "silk")
            self.assertEqual(fogg.style_of(cfg)["dictation_style"], "silk")
            self.assertEqual(fogg.style_of(cfg)["style"], "cradle")
            with open(cfg_path, "rb") as fh:
                self.assertEqual(tomllib.load(fh)["overlay"]["dictation_style"], "silk")
            res_same = fogg.overlay_style_run(cfg, op="set", style="same", target="dictation")
            self.assertEqual(res_same["label"], "Dictation · Same as Overlay")
            self.assertEqual(cfg["overlay"]["dictation_style"], "")
            self.assertIn("follows the overlay", fogg.overlay_style_run(cfg, op="list", target="dictation")["answer"])

if __name__ == "__main__":
    unittest.main()
