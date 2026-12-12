#!/usr/bin/env python3
"""Offline unit tests for Fogg Voice Unlock + sudo auth wiring, Spark overlay, config, and scripts."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import (  # noqa: E402
    FakeOverlayServer,
    HERE,
    fogg,
)


def _load_bin_check():
    path = os.path.join(HERE, "bin", "check")
    loader = importlib.machinery.SourceFileLoader("fogg_bin_check_unlock", path)
    spec = importlib.util.spec_from_loader("fogg_bin_check_unlock", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _make_fake_unlock(
    *,
    ctx=None,
    is_locked=None,
    start_recording=True,
    down_exc=None,
    clear_on_up=False,
    down_rc=0,
    up_rc=0,
    cancel_rc=0,
    worker_rc=0,
    cmd_rc=0,
):
    """Build a mock `fogg_core.unlock` module matching the exact unlock contract."""
    calls = []
    mod = types.ModuleType("fogg_core.unlock")
    mod.calls = calls

    def voice_auth_context(cfg, win=None):
        calls.append(("voice_auth_context", cfg, win))
        return ctx(cfg, win) if callable(ctx) else ctx

    def cmd_unlock_down(cfg, context, target_win=None):
        calls.append(("cmd_unlock_down", context, target_win))
        if down_exc is not None:
            raise down_exc
        if start_recording:
            fogg.write("recording", "unlock-sess-1")
            fogg.write("rec_kind", "unlock")
        return down_rc

    def cmd_unlock_up(cfg):
        calls.append(("cmd_unlock_up",))
        if clear_on_up:
            fogg.remove("recording")
            fogg.remove("rec_kind")
        return up_rc

    def cmd_unlock_cancel(cfg):
        calls.append(("cmd_unlock_cancel",))
        fogg.remove("recording")
        fogg.remove("rec_kind")
        return cancel_rc

    def cmd_unlock_worker(cfg, session, context):
        calls.append(("cmd_unlock_worker", session, context))
        return worker_rc

    def cmd_unlock(cfg, argv):
        calls.append(("cmd_unlock", list(argv)))
        return cmd_rc

    mod.voice_auth_context = voice_auth_context
    mod.cmd_unlock_down = cmd_unlock_down
    mod.cmd_unlock_up = cmd_unlock_up
    mod.cmd_unlock_cancel = cmd_unlock_cancel
    mod.cmd_unlock_worker = cmd_unlock_worker
    mod.cmd_unlock = cmd_unlock
    if is_locked is not None:
        def is_session_locked():
            calls.append(("is_session_locked",))
            return is_locked() if callable(is_locked) else bool(is_locked)
        mod.is_session_locked = is_session_locked
    return mod


def _extract_js_function(qml_text, name):
    """Extract a top-level JS `function <name>(...) { ... }` block from QML source."""
    m = re.search(rf"\bfunction\s+{re.escape(name)}\s*\([^)]*\)\s*\{{", qml_text)
    if not m:
        raise AssertionError(f"Could not find function {name}() in SparkOverlay.qml")
    start = m.start()
    brace_start = qml_text.index("{", start)
    depth = 0
    in_sq = in_dq = in_line_comment = in_block_comment = False
    i = brace_start
    n = len(qml_text)
    while i < n:
        ch = qml_text[i]
        nxt = qml_text[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 1
        elif in_sq:
            if ch == "\\":
                i += 1
            elif ch == "'":
                in_sq = False
        elif in_dq:
            if ch == "\\":
                i += 1
            elif ch == '"':
                in_dq = False
        else:
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 1
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                i += 1
            elif ch == "'":
                in_sq = True
            elif ch == '"':
                in_dq = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return qml_text[start:i + 1]
        i += 1
    raise AssertionError(f"Unterminated function {name}() in SparkOverlay.qml")


class TestFocusedWindowPid(unittest.TestCase):
    def test_focused_window_includes_pid_alongside_existing_keys(self):
        raw = {
            "class": "foot",
            "title": "sudo pacman -Syu",
            "address": "0xdeadbeef",
            "xwayland": False,
            "tags": ["terminal*"],
            "pid": 4242,
        }
        with mock.patch.object(fogg, "_hypr_json", return_value=raw):
            win = fogg.focused_window()
        self.assertEqual(win["class"], "foot")
        self.assertEqual(win["title"], "sudo pacman -Syu")
        self.assertEqual(win["address"], "0xdeadbeef")
        self.assertIs(win["xwayland"], False)
        self.assertEqual(win["tags"], ["terminal*"])
        self.assertEqual(win["pid"], 4242)
        self.assertIsInstance(win["pid"], int)

        # Missing, None, string, or malformed pid values coerce safely to int.
        with mock.patch.object(fogg, "_hypr_json", return_value={"pid": "9876"}):
            self.assertEqual(fogg.focused_window()["pid"], 9876)
        for bad_raw in ({}, {"pid": None}, {"pid": ""}, {"pid": "not-a-pid"}):
            with mock.patch.object(fogg, "_hypr_json", return_value=bad_raw):
                self.assertEqual(fogg.focused_window()["pid"], 0)


class TestCliUnlockDispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-unlock-cli-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.tmp.name, "config.toml")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            fh.write("[unlock]\nenabled = true\n")
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=os.path.join(self.run_dir, "overlay.sock"),
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_main_dispatches_unlock_and_unlock_worker(self):
        fake = _make_fake_unlock(cmd_rc=0, worker_rc=0)
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}), \
             mock.patch.dict(sys.modules, {"fogg_core.unlock": fake}):
            rc1 = fogg.main(["unlock", "status", "--json"])
            rc2 = fogg.main(["_unlock_worker", "sess-99", "sudo"])
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertEqual(fake.calls[0], ("cmd_unlock", ["status", "--json"]))
        self.assertEqual(fake.calls[1], ("cmd_unlock_worker", "sess-99", "sudo"))

    def test_hot_keypress_classification_and_help_text(self):
        self.assertTrue(fogg._fogg_is_hot_keypress(["_unlock_worker", "s1", "lock"]))
        self.assertTrue(fogg._fogg_is_hot_keypress(["_unlock_worker", "s1"]))
        self.assertTrue(fogg._fogg_is_hot_keypress(["dictate", "cancel"]))
        self.assertFalse(fogg._fogg_is_hot_keypress(["unlock", "status"]))
        self.assertFalse(fogg._fogg_is_hot_keypress(["unlock", "enroll"]))

        # Help layout covers `unlock` and stays within 80 cols.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fogg.main(["help", "unlock"]), 0)
        self.assertIn("fogg unlock enroll", buf.getvalue())

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            self.assertEqual(fogg.main(["unlock", "--help"]), 0)
        self.assertIn("fogg unlock", buf2.getvalue())

        top = fogg.format_help(color=False)
        self.assertIn("unlock", top)
        for line in top.splitlines():
            self.assertLessEqual(len(line), 80, line)

    def test_missing_unlock_module_fails_gracefully(self):
        with mock.patch.object(fogg, "_load_unlock_module", return_value=None):
            with self.assertRaises(fogg.Problem):
                fogg.cmd_unlock({}, ["status"])
            self.assertEqual(fogg.cmd_unlock_worker({}, "sess-1", "lock"), 1)


class TestDictationUnlockRouting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-unlock-route-")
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
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_unlock_disabled_falls_straight_through_to_normal_dictation(self):
        cfg = {
            "dictation": {"enabled": True, "output": "type", "trailing": ""},
            "unlock": {"enabled": False},
            "keys": {"tap_ms": 250, "double_ms": 400},
        }
        fake = _make_fake_unlock(ctx="lock")
        win = {"address": "0x1", "class": "foot", "title": "~", "pid": 1234}
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake}), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value=win), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
        self.assertEqual(fake.calls, [])
        self.assertEqual(fogg.read("rec_kind"), "dictate")
        m_spawn.assert_called_once()
        self.assertIn("_dictate_worker", m_spawn.call_args[0][0])

    def test_unlock_enabled_none_context_falls_through_to_normal_dictation(self):
        cfg = {
            "dictation": {"enabled": True, "output": "type", "trailing": ""},
            "unlock": {"enabled": True},
            "keys": {"tap_ms": 250, "double_ms": 400},
        }
        fake = _make_fake_unlock(ctx=None)
        win = {"address": "0x2", "class": "foot", "title": "vim", "pid": 2222}
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake}), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value=win), \
             mock.patch.object(fogg, "spawn") as m_spawn:
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][0], "voice_auth_context")
        self.assertEqual(fake.calls[0][2], win)
        self.assertEqual(fogg.read("rec_kind"), "dictate")
        m_spawn.assert_called_once()
        self.assertIn("_dictate_worker", m_spawn.call_args[0][0])

    def test_unlock_contexts_route_down_up_cancel_and_escape(self):
        cfg = {
            "dictation": {"enabled": True, "output": "type", "trailing": ""},
            "unlock": {"enabled": True},
            "keys": {"tap_ms": 250, "double_ms": 400},
        }
        for ctx_name in ("lock", "sudo", "polkit"):
            with self.subTest(context=ctx_name):
                fogg.remove("rec_kind")
                fogg.remove("recording")
                fake = _make_fake_unlock(ctx=ctx_name)
                win = {"address": "0xabc", "class": "foot", "title": "sudo", "pid": 5555}
                clock = [500_000]
                with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake}), \
                     mock.patch.object(fogg, "now_ms", side_effect=lambda: clock[0]), \
                     mock.patch.object(fogg, "focused_window", return_value=win), \
                     mock.patch.object(fogg, "spawn", side_effect=AssertionError("must not start normal dictation")):
                    self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
                    self.assertEqual(fogg.read("rec_kind"), "unlock")
                    self.assertEqual(fogg.read_ms("dictate_down_at"), 500_000)

                    # Releasing the Fogg talk key (`cmd_up`) must not interfere with unlock.
                    clock[0] += 100
                    self.assertEqual(fogg.cmd_up(cfg), 0)
                    self.assertEqual(fogg.read("rec_kind"), "unlock")

                    # Releasing the dictation key (`cmd_dictate_up`) routes straight to cmd_unlock_up
                    # and keeps rec_kind="unlock" intact while recording is still active for _unlock_worker.
                    clock[0] += 300
                    self.assertEqual(fogg.cmd_dictate_up(cfg), 0)
                    self.assertEqual(fogg.read_ms("dictate_up_at"), 500_400)
                    self.assertEqual(fogg.read("rec_kind"), "unlock")

                    # `cmd_dictate_cancel` routes straight to cmd_unlock_cancel and clears rec_kind.
                    self.assertEqual(fogg.cmd_dictate_cancel(cfg), 0)
                    self.assertEqual(fogg.read("rec_kind"), "")

                    # Top-level `cmd_cancel` (Escape keybind) routes active unlock recording to cmd_unlock_cancel.
                    fogg.write("recording", "unlock-sess-2")
                    fogg.write("rec_kind", "unlock")
                    self.assertEqual(fogg.cmd_cancel(cfg), 0)
                    self.assertEqual(fogg.read("rec_kind"), "")
                    self.assertEqual(fogg.read("recording"), "")

                self.assertEqual(
                    [c[0] for c in fake.calls],
                    ["voice_auth_context", "cmd_unlock_down", "cmd_unlock_up", "cmd_unlock_cancel", "cmd_unlock_cancel"],
                )
                self.assertEqual(fake.calls[1], ("cmd_unlock_down", ctx_name, win))

    def test_stale_rec_kind_unlock_never_wedges_hotkeys_or_early_returns(self):
        cfg = {
            "dictation": {"enabled": True, "output": "type", "trailing": ""},
            "unlock": {"enabled": True},
            "keys": {"tap_ms": 250, "double_ms": 400},
        }
        win = {"address": "0x55", "class": "foot", "title": "sudo", "pid": 7777}

        # 1. Early return from cmd_unlock_down (paused / mic muted — no recording written) clears rec_kind.
        fake_paused = _make_fake_unlock(ctx="lock", start_recording=False)
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_paused}), \
             mock.patch.object(fogg, "focused_window", return_value=win):
            self.assertEqual(fogg.cmd_dictate_down(cfg), 0)
        self.assertEqual(fogg.read("rec_kind"), "")
        self.assertEqual(fogg.read("recording"), "")

        # 2. Exception from cmd_unlock_down clears rec_kind instead of leaving a wedge.
        fake_boom = _make_fake_unlock(ctx="sudo", start_recording=False, down_exc=RuntimeError("boom"))
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_boom}), \
             mock.patch.object(fogg, "focused_window", return_value=win):
            with self.assertRaises(RuntimeError):
                fogg.cmd_dictate_down(cfg)
        self.assertEqual(fogg.read("rec_kind"), "")

        # 3. Stale rec_kind="unlock" (with no active recording) is cleaned up by cmd_dictate_up.
        fake_stale = _make_fake_unlock(ctx=None, start_recording=False)
        fogg.write("rec_kind", "unlock")
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_stale}):
            self.assertEqual(fogg.cmd_dictate_up(cfg), 0)
        self.assertEqual(fogg.read("rec_kind"), "")

        # 4. Stale rec_kind="unlock" (no recording) must NOT wedge cmd_dictate_toggle, cmd_cancel, or cmd_up.
        fogg.write("rec_kind", "unlock")
        fake_unlocked = _make_fake_unlock(ctx=None, is_locked=False)
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_unlocked}), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value=win), \
             mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch.object(fogg, "cue"):
            self.assertEqual(fogg.cmd_dictate_toggle(cfg), 0)
        self.assertEqual(fogg.read("rec_kind"), "dictate")
        m_spawn.assert_called_once()
        fogg.remove("recording")
        fogg.remove("rec_kind")

        # Stale rec_kind="unlock" with no recording does NOT hijack cmd_cancel or cmd_up.
        fogg.write("rec_kind", "unlock")
        fake_cancel = _make_fake_unlock(ctx=None)
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_cancel}), \
             mock.patch.object(fogg, "_deactivate_post") as m_deact:
            self.assertEqual(fogg.cmd_cancel(cfg), 0)
        self.assertEqual(fogg.read("rec_kind"), "")
        self.assertEqual(fake_cancel.calls, [])
        m_deact.assert_called_once()

        fogg.write("rec_kind", "unlock")
        fogg.write("mode", "started")
        fogg.write("pressed", 0)
        with mock.patch.object(fogg, "release") as m_rel:
            self.assertEqual(fogg.cmd_up(cfg), 0)
        m_rel.assert_called_once()
        fogg.remove("rec_kind")

    def test_dictate_toggle_refuses_to_dictate_when_locked_or_auth_context(self):
        cfg = {
            "dictation": {"enabled": True, "output": "type", "trailing": ""},
            "unlock": {"enabled": True},
            "keys": {"tap_ms": 250, "double_ms": 400},
        }
        # 1. Locked via is_session_locked() -> returns 0, no unlock, no dictation.
        fake_locked = _make_fake_unlock(ctx="lock", is_locked=True)
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_locked}), \
             mock.patch.object(fogg, "spawn", side_effect=AssertionError("must not spawn dictation when locked")):
            self.assertEqual(fogg.cmd_dictate_toggle(cfg), 0)
        self.assertEqual(fogg.read("recording"), "")
        self.assertEqual(fogg.read("rec_kind"), "")
        self.assertNotIn("cmd_unlock_down", [c[0] for c in fake_locked.calls])

        # 2. Locked via voice_auth_context() == "lock" (without is_session_locked attr) -> refuses.
        fake_ctx_lock = _make_fake_unlock(ctx="lock", is_locked=None)
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_ctx_lock}), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "", "class": "", "title": "", "pid": 0}), \
             mock.patch.object(fogg, "spawn", side_effect=AssertionError("must not spawn dictation when locked")):
            self.assertEqual(fogg.cmd_dictate_toggle(cfg), 0)
        self.assertEqual(fogg.read("recording"), "")
        self.assertNotIn("cmd_unlock_down", [c[0] for c in fake_ctx_lock.calls])

        # 3. Normal unlocked context -> toggle starts normal latched dictation.
        fake_unlocked = _make_fake_unlock(ctx=None, is_locked=False)
        with mock.patch.dict(sys.modules, {"fogg_core.unlock": fake_unlocked}), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x9", "class": "foot", "pid": 99}), \
             mock.patch.object(fogg, "spawn") as m_spawn, \
             mock.patch.object(fogg, "cue"):
            self.assertEqual(fogg.cmd_dictate_toggle(cfg), 0)
        self.assertEqual(fogg.read("rec_kind"), "dictate")
        m_spawn.assert_called_once()


class TestSparkOverlayUnlockMode(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            self.qml = fh.read()

    def test_spark_overlay_unlock_privacy_and_error_accent_contracts(self):
        qml = self.qml
        self.assertIn('readonly property bool isUnlock: mode === "unlock"', qml)
        self.assertIn('property color unlockErrorColor: "#de6145"', qml)
        self.assertIn('readonly property bool isUnlockHardError: isUnlock && phase === "error" && !quietNotice', qml)
        self.assertIn('readonly property bool isUnlockSoftError: isUnlock && phase === "error" && quietNotice', qml)
        self.assertIn("function unlockStatusText(state, m)", qml)
        self.assertIn('"Voice auth…"', qml)
        self.assertIn('"Checking…"', qml)
        self.assertIn('"Voice didn\'t match"', qml)
        self.assertIn('"Didn\'t catch that"', qml)
        # Hard vs soft error styling on orb & bubble.
        self.assertIn('property real alarm: (root.phase === "error" && !root.isUnlockSoftError) ? 1 : 0', qml)
        self.assertIn("property color alarmCol: root.isUnlockHardError ? root.unlockErrorColor : root.look.alarm", qml)
        self.assertIn(": root.isUnlockHardError ? root.unlockErrorColor", qml)
        self.assertIn(": root.isUnlockSoftError ? ui.line", qml)
        self.assertIn(": root.isUnlockSoftError ? ui.heardText", qml)
        # Privacy guards: never render saidLine or allow click-to-copy in unlock mode.
        self.assertIn("visible: root.said.length > 0 && !root.isCommand && !root.isUnlock", qml)
        self.assertIn("readonly property bool canCopy: !root.isUnlock &&", qml)
        self.assertIn("readonly property bool canCopySaid: !root.isUnlock &&", qml)

    def test_spark_overlay_handle_runtime_behavior_in_unlock_mode(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        adopt_src = _extract_js_function(self.qml, "adopt")
        status_src = _extract_js_function(self.qml, "unlockStatusText")
        handle_src = _extract_js_function(self.qml, "handle")

        # Execute the exact QML JS functions inside a minimal harness to prove runtime behavior.
        harness = f"""
const noop = () => {{}};
const timer = () => ({{ running: false, interval: 0, stop() {{ this.running = false; }}, restart() {{ this.running = true; }} }});
const anim = () => ({{ stop: noop, restart: noop }});
let phase = "idle", caption = "", fullCaption = "", kind = "", quietNotice = false;
let lastTurnStateChanged = true, said = "", mode = "fogg", unlockErrorColor = "#de6145";
let spoken = -1, followup = false, confirm = false, latched = false, warming = false;
let warmingCaptionShown = false, polish = false, dictateReleased = false;
let gatherActive = false, gatherTotalMs = 0, gatherRemainingMs = 0, gatherEndAt = 0;
let followupTotalMs = 0, followupRemainingMs = 0, followupEndAt = 0, followupPaused = false;
let heard = 0, fadingOut = false, fadeOut = 0, snapOut = false, snapT = 0;
let reduceMotion = false, copiedFeedback = false, bugId = "", voiceMuted = false, voiceStateKnown = false;
let hideDeferred = false, clearDeferred = false, progressVisible = false;
let thinkingStartedAt = 0, thinkingElapsedSec = 0, turnTaskId = "", turnVibe = "", turnRestored = false;
let orbSize = 180, bottomGap = 56, sensitivity = 1.0, orbTheme = "omarchy", customPalette = [], softwareRender = false;
let focusedTaskId = "", focusedTask = null;
const hideTimer = timer(), stuckTimer = timer(), clearTimer = timer(), orphanTimer = timer();
const openTickTimer = timer(), warmingCaptionTimer = timer(), copiedTimer = timer();
const flashAnim = anim(), tapFlashAnim = anim(), copyPulseAnim = anim(), copyFlashAnim = anim();
const spark = {{ wane: 0, dusk: 0, countdownFade: 0, gather: 0, tick: 0 }};
const matrixRain = {{ mix: 0, visible: false }};
const win = {{ visible: true }};
const bubble = {{ scale: 1.0, hasSpeech: false }};
const copyFlash = {{ opacity: 0 }};
const applyProgress = noop, applyTour = noop, applyTasks = noop, statusChanged = noop;
const tasksChanged = noop, taskProgressChanged = noop, clearWarming = noop, dictateTick = noop;
const feed = noop, lobeNote = noop, vibeName = () => "", taskById = () => null, taskLive = () => false;
const restoreFocusedTask = () => false, beginDictateSnap = noop, lobesSettle = noop;

Object.defineProperty(globalThis, "isDictate", {{ get: () => mode === "dictate" }});
Object.defineProperty(globalThis, "isUnlock", {{ get: () => mode === "unlock" }});
Object.defineProperty(globalThis, "isUnlockHardError", {{ get: () => isUnlock && phase === "error" && !quietNotice }});
Object.defineProperty(globalThis, "isUnlockSoftError", {{ get: () => isUnlock && phase === "error" && quietNotice }});

{adopt_src}
{status_src}
{handle_src}

const snap = () => ({{
    mode, phase, caption, fullCaption, said, kind, quietNotice,
    unlockErrorColor, isUnlock, isUnlockHardError, isUnlockSoftError,
    alarm: (phase === "error" && !isUnlockSoftError) ? 1 : 0,
    borderKind: isUnlockHardError ? "unlockError" : (isUnlockSoftError ? "neutral" : (phase === "error" ? "error" : "normal")),
}});

const out = [];
handle(JSON.stringify({{ state: "listening", mode: "unlock" }}));
out.push(["listening_default", snap()]);

// Privacy: partial MUST be ignored in unlock mode (with or without mode field).
handle(JSON.stringify({{ state: "partial", text: "secret phrase one" }}));
out.push(["after_partial_bare", snap()]);
handle(JSON.stringify({{ state: "partial", mode: "unlock", text: "secret phrase two" }}));
out.push(["after_partial_unlock", snap()]);
handle(JSON.stringify({{ state: "streaming", mode: "unlock", text: "secret stream", heard: "secret heard" }}));
out.push(["after_streaming_unlock", snap()]);

// Checking state strips heard and rejects kind=heard text.
handle(JSON.stringify({{ state: "thinking", mode: "unlock", heard: "secret phrase" }}));
out.push(["thinking_default", snap()]);
handle(JSON.stringify({{ state: "thinking", mode: "unlock", kind: "heard", text: "secret phrase" }}));
out.push(["thinking_kind_heard_stripped", snap()]);

// Hard error uses #de6145 and never shows heard.
handle(JSON.stringify({{ state: "error", mode: "unlock", text: "Voice didn't match", heard: "secret phrase", hold: 1800 }}));
out.push(["hard_error", snap()]);

// Soft errors with quiet: true stay muted/neutral with alarm=0.
handle(JSON.stringify({{ state: "error", mode: "unlock", text: "Didn't catch that", quiet: true, heard: "secret", hold: 1800 }}));
out.push(["soft_error_didnt_catch", snap()]);
handle(JSON.stringify({{ state: "error", mode: "unlock", text: "Mic muted", quiet: true, hold: 1800 }}));
out.push(["soft_error_mic_muted", snap()]);

// Normal fogg mode still displays partial & heard after unlock finishes.
handle(JSON.stringify({{ state: "listening", mode: "fogg" }}));
handle(JSON.stringify({{ state: "partial", text: "hello world" }}));
out.push(["fogg_partial", snap()]);
handle(JSON.stringify({{ state: "done", text: "42", heard: "what is the answer" }}));
out.push(["fogg_done_heard", snap()]);

console.log(JSON.stringify(out));
"""
        r = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        results = dict(json.loads(r.stdout))

        self.assertEqual(results["listening_default"]["mode"], "unlock")
        self.assertEqual(results["listening_default"]["caption"], "Voice auth…")
        self.assertEqual(results["listening_default"]["said"], "")

        for key in ("after_partial_bare", "after_partial_unlock", "after_streaming_unlock"):
            self.assertEqual(results[key]["caption"], "Voice auth…", key)
            self.assertEqual(results[key]["said"], "", key)
            self.assertNotIn("secret", json.dumps(results[key]))

        self.assertEqual(results["thinking_default"]["caption"], "Checking…")
        self.assertEqual(results["thinking_default"]["said"], "")
        self.assertEqual(results["thinking_kind_heard_stripped"]["caption"], "Checking…")
        self.assertEqual(results["thinking_kind_heard_stripped"]["said"], "")

        hard = results["hard_error"]
        self.assertEqual(hard["caption"], "Voice didn't match")
        self.assertEqual(hard["said"], "")
        self.assertTrue(hard["isUnlockHardError"])
        self.assertFalse(hard["isUnlockSoftError"])
        self.assertEqual(hard["unlockErrorColor"], "#de6145")
        self.assertEqual(hard["alarm"], 1)
        self.assertEqual(hard["borderKind"], "unlockError")

        for key, expected_text in (
            ("soft_error_didnt_catch", "Didn't catch that"),
            ("soft_error_mic_muted", "Mic muted"),
        ):
            soft = results[key]
            self.assertEqual(soft["caption"], expected_text)
            self.assertEqual(soft["said"], "")
            self.assertFalse(soft["isUnlockHardError"])
            self.assertTrue(soft["isUnlockSoftError"])
            self.assertEqual(soft["alarm"], 0)
            self.assertEqual(soft["borderKind"], "neutral")

        # Normal fogg mode unaffected.
        self.assertEqual(results["fogg_partial"]["caption"], "hello world")
        self.assertEqual(results["fogg_done_heard"]["said"], "what is the answer")


class TestConfigInstallAndCheckWiring(unittest.TestCase):
    def test_config_toml_unlock_defaults_and_setting_rules(self):
        cfg_path = os.path.join(HERE, "config.toml")
        with open(cfg_path, "rb") as fh:
            raw_cfg = tomllib.load(fh)
        self.assertIn("unlock", raw_cfg)
        u = raw_cfg["unlock"]
        self.assertIs(u["enabled"], False)
        self.assertIs(u["sudo"], True)
        self.assertIs(u["polkit"], True)
        self.assertEqual(u["max_fails"], 5)
        self.assertEqual(u["min_speech_ms"], 350)
        self.assertEqual(u["max_hold_s"], 8)
        self.assertEqual(u["error_color"], "#de6145")

        # Hot-path config load (include_routes=False) includes [unlock].
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            light_cfg = fogg.load_config(include_routes=False)
        self.assertEqual(light_cfg["unlock"], u)

        # SETTING_RULES coerce and clamp [unlock] keys cleanly.
        self.assertIs(fogg.normalize_setting("unlock", "enabled", "true"), True)
        self.assertIs(fogg.normalize_setting("unlock", "sudo", "false"), False)
        self.assertIs(fogg.normalize_setting("unlock", "polkit", "yes"), True)
        self.assertEqual(fogg.normalize_setting("unlock", "max_fails", 0), 1)
        self.assertEqual(fogg.normalize_setting("unlock", "max_fails", 50), 20)
        self.assertEqual(fogg.normalize_setting("unlock", "min_speech_ms", 350), 350)
        self.assertEqual(fogg.normalize_setting("unlock", "max_hold_s", 8), 8.0)
        self.assertEqual(fogg.normalize_setting("unlock", "error_color", "#DE6145"), "#de6145")
        with self.assertRaises(fogg.Problem):
            fogg.normalize_setting("unlock", "error_color", "not-a-color")

    def test_bin_install_and_pkgbuild_syntax_and_unlock_assets(self):
        for rel in (os.path.join("bin", "install"), os.path.join("pkgbuild", "PKGBUILD")):
            p = os.path.join(HERE, rel)
            r = subprocess.run(["bash", "-n", p], capture_output=True, text=True, timeout=10)
            self.assertEqual(r.returncode, 0, f"bash -n {rel} failed: {r.stderr}")
            with open(p, encoding="utf-8") as fh:
                body = fh.read()
            self.assertIn("bin/fogg-pam-voice-verify", body, rel)
            self.assertIn("755", body, rel)
            self.assertIn("lock", body, rel)

    def test_bin_check_syntax_and_conditional_unlock_checks(self):
        chk_path = os.path.join(HERE, "bin", "check")
        r = subprocess.run([sys.executable, "-m", "py_compile", chk_path], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)

        chk = _load_bin_check()
        with tempfile.TemporaryDirectory(prefix="fogg-chk-unlock-") as td:
            os.makedirs(os.path.join(td, "bin"))
            os.makedirs(os.path.join(td, "lock"))
            with open(os.path.join(td, "fogg"), "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\nx = 1\n")
            with open(os.path.join(td, "providers.py"), "w", encoding="utf-8") as fh:
                fh.write("y = 2\n")
            pam_helper = os.path.join(td, "bin", "fogg-pam-voice-verify")
            lock_py = os.path.join(td, "lock", "patch_lock_plugin.py")
            lock_qml = os.path.join(td, "lock", "VoiceIndicator.qml")
            with open(pam_helper, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\ndef main():\n    return 0\n")
            with open(lock_py, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\nOK = True\n")
            with open(lock_qml, "w", encoding="utf-8") as fh:
                fh.write("import QtQuick\nItem {}\n")

            out = io.StringIO()
            with mock.patch.object(chk, "REPO_ROOT", td), mock.patch("sys.stdout", out):
                self.assertTrue(chk.check_python_syntax())
            # 4 files: fogg, providers.py, bin/fogg-pam-voice-verify, lock/patch_lock_plugin.py
            self.assertIn("(4 files)", out.getvalue())

            # Inject syntax error in bin/fogg-pam-voice-verify -> fails check_python_syntax.
            with open(pam_helper, "w", encoding="utf-8") as fh:
                fh.write("def broken(:\n")
            err = io.StringIO()
            with mock.patch.object(chk, "REPO_ROOT", td), mock.patch("sys.stderr", err):
                self.assertFalse(chk.check_python_syntax())
            self.assertIn("bin/fogg-pam-voice-verify", err.getvalue())

            # Fix pam_helper and inject syntax error in lock/*.py -> fails check_python_syntax.
            with open(pam_helper, "w", encoding="utf-8") as fh:
                fh.write("ok = 1\n")
            with open(lock_py, "w", encoding="utf-8") as fh:
                fh.write("def broken_lock(:\n")
            err2 = io.StringIO()
            with mock.patch.object(chk, "REPO_ROOT", td), mock.patch("sys.stderr", err2):
                self.assertFalse(chk.check_python_syntax())
            self.assertIn("lock/patch_lock_plugin.py", err2.getvalue())

            # check_qml_syntax includes lock/*.qml when present.
            captured_cmds = []

            def fake_run(cmd, **_kw):
                captured_cmds.append(list(cmd))
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(chk, "REPO_ROOT", td), \
                 mock.patch.object(chk, "_find_qmllint", return_value="/usr/lib/qt6/bin/qmllint"), \
                 mock.patch("subprocess.run", side_effect=fake_run), \
                 mock.patch("sys.stdout", io.StringIO()):
                self.assertTrue(chk.check_qml_syntax())
            self.assertEqual(len(captured_cmds), 1)
            self.assertIn(lock_qml, captured_cmds[0])


if __name__ == "__main__":
    unittest.main()
