#!/usr/bin/env python3
"""Offline unit tests for Fogg Tier 2 native Omarchy lock screen voice UI."""

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
LOCK_DIR = os.path.join(REPO_ROOT, "lock")
MODEL_JS = os.path.join(LOCK_DIR, "VoiceUnlockModel.js")
INDICATOR_QML = os.path.join(LOCK_DIR, "VoiceIndicator.qml")
PATCHER_PY = os.path.join(LOCK_DIR, "patch_lock_plugin.py")
UPSTREAM_LOCK_DIR = "/usr/share/omarchy/shell/plugins/lock"


def _load_patcher():
    spec = importlib.util.spec_from_file_location("patch_lock_plugin", PATCHER_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _find_qmllint():
    for cand in ("/usr/lib/qt6/bin/qmllint", shutil.which("qmllint") or ""):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return ""


class TestVoiceUnlockModelJs(unittest.TestCase):
    def setUp(self):
        self.node = shutil.which("node")
        if not self.node:
            self.skipTest("node is not installed")

    def _run_node(self, js_body: str):
        script = (
            f"const M = require({json.dumps(MODEL_JS)});\n"
            f"const assert = require('assert');\n"
            f"{js_body}\n"
        )
        r = subprocess.run([self.node, "-e", script], capture_output=True, text=True)
        if r.returncode != 0:
            self.fail(f"Node JS assertion failed:\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}")
        return r.stdout

    def test_constants_and_geometry(self):
        self._run_node(
            """
            assert.strictEqual(M.DEFAULT_ERROR_COLOR, "#de6145");
            assert.strictEqual(M.DEFAULT_MAX_FAILS, 5);
            assert.strictEqual(M.UNLOCK_CONFIRM_MS, 150);
            assert.strictEqual(M.SOFT_ERROR_CLEAR_MS, 2200);
            assert.strictEqual(M.TEXT_DIP_MS, 70);
            assert.strictEqual(M.TEXT_DIP_HALF_MS, 35);
            assert.strictEqual(M.WARMUP_COOLDOWN_MS, 10000);

            // 4 bars x 3px + 3 gaps x 3px = 21px exact slot width
            assert.strictEqual(M.SLOT_WIDTH, 21);
            assert.strictEqual(M.BAR_COUNT, 4);
            assert.strictEqual(M.BAR_WIDTH, 3);
            assert.strictEqual(M.BAR_GAP, 3);
            assert.strictEqual(M.BAR_COUNT * M.BAR_WIDTH + (M.BAR_COUNT - 1) * M.BAR_GAP, M.SLOT_WIDTH);
            assert.strictEqual(M.DOT_COUNT * M.DOT_SIZE + (M.DOT_COUNT - 1) * M.DOT_GAP, M.SLOT_WIDTH);

            // Reduce motion honored for confirm pulse and text dip
            assert.strictEqual(M.confirmPulseMs(false), 150);
            assert.strictEqual(M.confirmPulseMs(true), 0);
            assert.strictEqual(M.textDipHalfMs(false), 35);
            assert.strictEqual(M.textDipHalfMs(true), 0);

            // Active vs cancellable: "unlocked" holds DPMS awake but is NEVER cancellable!
            assert.strictEqual(M.isVoiceActive("listening"), true);
            assert.strictEqual(M.isVoiceActive("checking"), true);
            assert.strictEqual(M.isVoiceActive("unlocked"), true);
            assert.strictEqual(M.isVoiceActive("idle"), false);
            assert.strictEqual(M.isVoiceCancellable("listening"), true);
            assert.strictEqual(M.isVoiceCancellable("checking"), true);
            assert.strictEqual(M.isVoiceCancellable("unlocked"), false);
            assert.strictEqual(M.isVoiceCancellable("idle"), false);
            assert.strictEqual(M.isVoiceCancellable("paused"), false);
            """
        )

    def test_error_color_resolution(self):
        self._run_node(
            """
            assert.strictEqual(M.resolveErrorColor(), "#de6145");
            assert.strictEqual(M.resolveErrorColor(""), "#de6145");
            assert.strictEqual(M.resolveErrorColor("not-a-color"), "#de6145");
            assert.strictEqual(M.resolveErrorColor("#ff5544"), "#ff5544");
            assert.strictEqual(M.resolveErrorColor("  #abc  "), "#abc");
            assert.strictEqual(M.resolveErrorColor("#de6145cc"), "#de6145cc");
            """
        )

    def test_parse_state_payload_transitions_and_privacy(self):
        self._run_node(
            """
            // Listening wakes screen and clears prior message
            let r = M.parseStatePayload('{"state":"listening","transcript":"secret words"}', { state: "idle" });
            assert.strictEqual(r.ok, true);
            assert.strictEqual(r.kind, "state");
            assert.strictEqual(r.state, "listening");
            assert.strictEqual(r.shouldWake, true);
            assert.strictEqual(r.shouldShake, false);
            assert.strictEqual(r.message, "");
            assert.strictEqual(r.transcript, undefined);

            // Streaming level updates keep state="listening" and clamp 0..1
            let lv = M.parseStatePayload('{"state":"level","level":0.64}', { state: "listening", level: 0.1 });
            assert.strictEqual(lv.ok, true);
            assert.strictEqual(lv.kind, "level");
            assert.strictEqual(lv.state, "listening");
            assert.strictEqual(lv.level, 0.64);
            assert.strictEqual(lv.shouldWake, false);
            assert.strictEqual(lv.shouldShake, false);

            let lvClamp = M.parseStatePayload('{"state":"level","level":9.5}', { state: "listening", level: 0 });
            assert.strictEqual(lvClamp.level, 1);

            // Level update ignored when not listening
            let lvIdle = M.parseStatePayload('{"state":"level","level":0.9}', { state: "idle", level: 0 });
            assert.strictEqual(lvIdle.state, "idle");
            assert.strictEqual(lvIdle.level, 0);

            // Mismatch ALWAYS enforces unified message (never reveals which factor failed)
            let mm = M.parseStatePayload(
              '{"state":"mismatch","message":"speaker voiceprint failed","fails":2,"maxFails":5}',
              { state: "checking", fails: 1, maxFails: 5 }
            );
            assert.strictEqual(mm.ok, true);
            assert.strictEqual(mm.state, "mismatch");
            assert.strictEqual(mm.message, "Voice didn't match");
            assert.strictEqual(mm.fails, 2);
            assert.strictEqual(mm.shouldShake, true);
            assert.strictEqual(mm.shouldAutoClearSoftError, false);

            // 5th mismatch promotes to paused
            let fifth = M.parseStatePayload(
              '{"state":"mismatch","fails":5,"maxFails":5}',
              { state: "checking", fails: 4, maxFails: 5 }
            );
            assert.strictEqual(fifth.state, "paused");
            assert.strictEqual(fifth.message, "Voice unlock paused \\u00b7 enter password");
            assert.strictEqual(fifth.shouldShake, true);

            // Pressing hold key while already paused does NOT re-shake
            let pausedAgain = M.parseStatePayload(
              '{"state":"paused","fails":5,"maxFails":5}',
              { state: "paused", fails: 5, maxFails: 5 }
            );
            assert.strictEqual(pausedAgain.state, "paused");
            assert.strictEqual(pausedAgain.shouldShake, false);

            // Soft error: NO shake, NO fail strike, auto-clears after 2.2s
            let soft = M.parseStatePayload(
              '{"state":"soft_error","message":"Mic muted","fails":99}',
              { state: "listening", fails: 2, maxFails: 5 }
            );
            assert.strictEqual(soft.state, "soft_error");
            assert.strictEqual(soft.message, "Mic muted");
            assert.strictEqual(soft.fails, 2);
            assert.strictEqual(soft.shouldShake, false);
            assert.strictEqual(soft.shouldAutoClearSoftError, true);

            // Invalid payloads rejected safely
            assert.strictEqual(M.parseStatePayload("", {}).ok, false);
            assert.strictEqual(M.parseStatePayload("{bad json", {}).ok, false);
            assert.strictEqual(M.parseStatePayload("[]", {}).ok, false);
            assert.strictEqual(M.parseStatePayload('{"state":"bogus"}', {}).ok, false);
            """
        )

    def test_waveform_dots_and_slot_modes(self):
        self._run_node(
            """
            const quiet = M.barHeights(0, 0);
            const loud = M.barHeights(0.95, 0.5);
            assert.strictEqual(quiet.length, 4);
            assert.strictEqual(loud.length, 4);
            for (let i = 0; i < 4; i++) {
              assert.ok(quiet[i] >= M.BAR_MIN_HEIGHT && quiet[i] <= M.BAR_MAX_HEIGHT);
              assert.ok(loud[i] >= M.BAR_MIN_HEIGHT && loud[i] <= M.BAR_MAX_HEIGHT);
              assert.ok(loud[i] > quiet[i]);
            }

            // Checking dots opacity bounded and honors reduceMotion
            for (let i = 0; i < 4; i++) {
              const op = M.checkDotOpacity(i, 1.2, false);
              assert.ok(op >= 0.28 && op <= 1.0);
              assert.strictEqual(M.checkDotOpacity(i, 1.2, true), 0.72);
            }

            // Slot mode & glyphs across all states
            assert.strictEqual(M.slotModeForState("idle"), "glyph");
            assert.strictEqual(M.glyphForState("idle"), "󰍬");
            assert.strictEqual(M.slotModeForState("listening"), "bars");
            assert.strictEqual(M.slotModeForState("checking"), "dots");
            assert.strictEqual(M.slotModeForState("unlocked"), "glyph");
            assert.strictEqual(M.glyphForState("unlocked"), "✓");
            assert.strictEqual(M.slotModeForState("mismatch"), "glyph");
            assert.strictEqual(M.glyphForState("mismatch"), "󰍬");
            assert.strictEqual(M.slotModeForState("soft_error"), "glyph");
            assert.strictEqual(M.glyphForState("soft_error"), "󰍬");
            assert.strictEqual(M.slotModeForState("paused"), "glyph");
            assert.strictEqual(M.glyphForState("paused"), "󰍭");
            """
        )

    def test_symmetric_indicator_reserve_and_placement(self):
        self._run_node(
            """
            // Neither configured
            assert.strictEqual(M.computeIndicatorReserve(false, 20, false, 21), 0);
            assert.strictEqual(M.voiceIndicatorSide(false, false), "none");

            // Fingerprint only
            assert.strictEqual(M.computeIndicatorReserve(true, 18, false, 21), 30);
            assert.strictEqual(M.voiceIndicatorSide(true, false), "none");

            // Voice only -> sits right, symmetric 21 + 12 = 33
            assert.strictEqual(M.computeIndicatorReserve(false, 18, true, 21), 33);
            assert.strictEqual(M.voiceIndicatorSide(false, true), "right");

            // Both fingerprint and voice -> fingerprint right, voice left symmetrically
            assert.strictEqual(M.computeIndicatorReserve(true, 18, true, 21), 33);
            assert.strictEqual(M.computeIndicatorReserve(true, 26, true, 21), 38);
            assert.strictEqual(M.voiceIndicatorSide(true, true), "left");
            """
        )

    def test_text_dip_warmup_and_keyboard_cancel(self):
        self._run_node(
            """
            // Crisp 70ms dip between Listening… and Checking… only
            assert.strictEqual(M.shouldDipText("Listening\\u2026", "Checking\\u2026"), true);
            assert.strictEqual(M.shouldDipText("Checking\\u2026", "Listening\\u2026"), true);
            assert.strictEqual(M.shouldDipText("Checking\\u2026", "Voice didn't match"), false);
            assert.strictEqual(M.shouldDipText("Checking\\u2026", "Unlocked"), false);
            assert.strictEqual(M.shouldDipText("Enter password", "Listening\\u2026"), false);

            // Warmup cooldown >= 10s
            assert.strictEqual(M.shouldWarmup(5000, 0, 10000), true);
            assert.strictEqual(M.shouldWarmup(14999, 5000, 10000), false);
            assert.strictEqual(M.shouldWarmup(15000, 5000, 10000), true);
            assert.strictEqual(M.shouldWarmup(4000, 5000, 10000), true); // backward clock step

            // Keyboard cancel: Escape and typing cancel, bare Left Alt / modifiers do NOT!
            assert.strictEqual(M.shouldCancelVoiceOnKey(M.QT_KEY_ESCAPE, ""), true);
            assert.strictEqual(M.shouldCancelVoiceOnKey(65, "a"), true);
            assert.strictEqual(M.shouldCancelVoiceOnKey(32, " "), true);
            assert.strictEqual(M.shouldCancelVoiceOnKey(M.QT_KEY_ALT, ""), false);
            assert.strictEqual(M.shouldCancelVoiceOnKey(M.QT_KEY_SHIFT, ""), false);
            assert.strictEqual(M.shouldCancelVoiceOnKey(M.QT_KEY_CONTROL, ""), false);
            assert.strictEqual(M.shouldCancelVoiceOnKey(M.QT_KEY_SUPER_L, ""), false);
            """
        )

    def test_resolve_pill_state_all_ux_states(self):
        self._run_node(
            """
            const base = {
              authenticatingPassword: false,
              hasPasswordText: false,
              failureMessage: "",
              placeholderText: "Enter password",
              checkingText: "Checking...",
              voiceConfigured: true,
              voiceState: "idle",
              voiceMessage: ""
            };

            const idle = M.resolvePillState(base);
            assert.strictEqual(idle.promptText, "Enter password");
            assert.strictEqual(idle.promptTone, "placeholder");
            assert.strictEqual(idle.borderTone, "active");
            assert.strictEqual(idle.listeningBorderActive, false);
            assert.strictEqual(idle.showPausedNotice, false);

            const listening = M.resolvePillState({ ...base, voiceState: "listening" });
            assert.strictEqual(listening.promptText, "Listening\\u2026");
            assert.strictEqual(listening.promptTone, "text");
            assert.strictEqual(listening.promptItalic, false);
            assert.strictEqual(listening.listeningBorderActive, true);
            assert.strictEqual(listening.showCursor, false);

            const checking = M.resolvePillState({ ...base, voiceState: "checking" });
            assert.strictEqual(checking.promptText, "Checking\\u2026");
            assert.strictEqual(checking.promptTone, "text");
            assert.strictEqual(checking.promptItalic, false);
            assert.strictEqual(checking.listeningBorderActive, false);

            const unlocked = M.resolvePillState({ ...base, voiceState: "unlocked" });
            assert.strictEqual(unlocked.promptText, "Unlocked");
            assert.strictEqual(unlocked.promptTone, "text");
            assert.strictEqual(unlocked.promptItalic, false);

            const mismatch = M.resolvePillState({ ...base, voiceState: "mismatch", voiceMessage: "Voice didn't match" });
            assert.strictEqual(mismatch.promptText, "Voice didn't match");
            assert.strictEqual(mismatch.promptTone, "voiceError");
            assert.strictEqual(mismatch.promptItalic, true);
            assert.strictEqual(mismatch.borderTone, "voiceError");

            // Soft error: plain placeholder text, NO red border
            const soft = M.resolvePillState({ ...base, voiceState: "soft_error", voiceMessage: "Didn't catch that" });
            assert.strictEqual(soft.promptText, "Didn't catch that");
            assert.strictEqual(soft.promptTone, "placeholder");
            assert.strictEqual(soft.promptItalic, false);
            assert.strictEqual(soft.borderTone, "active");
            assert.strictEqual(soft.showPausedNotice, false);

            // Paused: normal pill border & placeholder + error notice below pill
            const paused = M.resolvePillState({ ...base, voiceState: "paused" });
            assert.strictEqual(paused.promptText, "Enter password");
            assert.strictEqual(paused.promptTone, "placeholder");
            assert.strictEqual(paused.promptItalic, false);
            assert.strictEqual(paused.borderTone, "active");
            assert.strictEqual(paused.showCursor, true);
            assert.strictEqual(paused.showPausedNotice, true);
            assert.strictEqual(paused.pausedNoticeText, "Voice unlock paused \\u00b7 enter password");
            """
        )


class TestPatchLockPlugin(unittest.TestCase):
    def setUp(self):
        if not os.path.isdir(UPSTREAM_LOCK_DIR):
            self.skipTest(f"Upstream Omarchy lock plugin not found at {UPSTREAM_LOCK_DIR}")
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-lock-ui-test-")
        self.patcher = _load_patcher()

    def tearDown(self):
        self.tmp.cleanup()

    def _copy_upstream(self, name="lock"):
        dst = os.path.join(self.tmp.name, name)
        shutil.copytree(UPSTREAM_LOCK_DIR, dst)
        return dst

    def _run_cli(self, *args):
        return subprocess.run(
            [sys.executable, PATCHER_PY, *args],
            capture_output=True,
            text=True,
        )

    def test_patcher_script_is_executable(self):
        mode = os.stat(PATCHER_PY).st_mode
        self.assertTrue(mode & stat.S_IXUSR, "lock/patch_lock_plugin.py must be chmod 0755")

    def test_dry_run_does_not_write(self):
        target = os.path.join(self.tmp.name, "teo.lock")
        r = self._run_cli("--source-dir", UPSTREAM_LOCK_DIR, "--target-dir", target, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(target))
        self.assertIn("would patch LockView.qml", r.stdout)
        self.assertIn("would patch Service.qml", r.stdout)

    def test_apply_idempotent_check_and_revert(self):
        target = self._copy_upstream("lock")
        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            orig_lv = fh.read()
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            orig_sv = fh.read()

        # Unpatched target fails --check
        r_pre = self._run_cli("--target-dir", target, "--check")
        self.assertEqual(r_pre.returncode, 1)

        # First --apply succeeds and creates backups
        r1 = self._run_cli("--source-dir", UPSTREAM_LOCK_DIR, "--target-dir", target, "--apply")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue(os.path.isfile(os.path.join(target, "VoiceUnlockModel.js")))
        self.assertTrue(os.path.isfile(os.path.join(target, "VoiceIndicator.qml")))

        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            patched_lv = fh.read()
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            patched_sv = fh.read()
        self.assertNotEqual(orig_lv, patched_lv)
        self.assertNotEqual(orig_sv, patched_sv)

        baks_after_1 = sorted(f for f in os.listdir(target) if ".bak." in f)
        self.assertEqual(len(baks_after_1), 2)

        # Second --apply is 100% idempotent (zero diff, zero extra backups)
        r2 = self._run_cli("--source-dir", UPSTREAM_LOCK_DIR, "--target-dir", target, "--apply")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("already up-to-date", r2.stdout)
        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            self.assertEqual(patched_lv, fh.read())
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            self.assertEqual(patched_sv, fh.read())
        baks_after_2 = sorted(f for f in os.listdir(target) if ".bak." in f)
        self.assertEqual(baks_after_1, baks_after_2)

        # --check passes
        r_chk = self._run_cli("--target-dir", target, "--check")
        self.assertEqual(r_chk.returncode, 0, r_chk.stderr)

        # --revert restores exact upstream files and removes assets
        r_rev = self._run_cli("--target-dir", target, "--revert")
        self.assertEqual(r_rev.returncode, 0, r_rev.stderr)
        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            self.assertEqual(orig_lv, fh.read())
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            self.assertEqual(orig_sv, fh.read())
        self.assertFalse(os.path.exists(os.path.join(target, "VoiceUnlockModel.js")))
        self.assertFalse(os.path.exists(os.path.join(target, "VoiceIndicator.qml")))

    def test_marker_based_revert_without_backups(self):
        target = self._copy_upstream("lock-nobak")
        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            orig_lv = fh.read()
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            orig_sv = fh.read()

        self.assertEqual(self._run_cli("--target-dir", target, "--apply").returncode, 0)
        for name in os.listdir(target):
            if ".bak." in name:
                os.unlink(os.path.join(target, name))

        r_rev = self._run_cli("--target-dir", target, "--revert")
        self.assertEqual(r_rev.returncode, 0, r_rev.stderr)
        self.assertIn("via anchored markers", r_rev.stdout)
        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            self.assertEqual(orig_lv, fh.read())
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            self.assertEqual(orig_sv, fh.read())

    def test_auto_clone_rewrites_manifest_for_user_lock_plugin(self):
        target = os.path.join(self.tmp.name, "teo.lock")
        r = self._run_cli("--source-dir", UPSTREAM_LOCK_DIR, "--target-dir", target, "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(target, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["id"], "teo.lock")
        self.assertEqual(manifest["omarchy"]["clonedFrom"], "omarchy.lock")

        omarchy_bin = shutil.which("omarchy")
        if omarchy_bin:
            rv = subprocess.run([omarchy_bin, "plugin", "validate", target], capture_output=True, text=True)
            self.assertEqual(rv.returncode, 0, rv.stderr or rv.stdout)

    def test_fails_loudly_on_changed_anchor_without_corrupting_files(self):
        target = self._copy_upstream("lock-drifted")
        lv_path = os.path.join(target, "LockView.qml")
        with open(lv_path, encoding="utf-8") as fh:
            drifted = fh.read().replace("fingerprintReserve", "upstreamChangedReserve")
        with open(lv_path, "w", encoding="utf-8") as fh:
            fh.write(drifted)

        r = self._run_cli("--target-dir", target, "--apply")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found in LockView.qml", r.stderr)
        # Ensure LockView.qml and Service.qml were NOT touched
        with open(lv_path, encoding="utf-8") as fh:
            self.assertEqual(drifted, fh.read())
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            self.assertNotIn("FOGG-VOICE-UNLOCK", fh.read())

    def test_fails_loudly_on_corrupted_marker(self):
        target = self._copy_upstream("lock-corrupt")
        self.assertEqual(self._run_cli("--target-dir", target, "--apply").returncode, 0)
        sv_path = os.path.join(target, "Service.qml")
        with open(sv_path, encoding="utf-8") as fh:
            broken = fh.read().replace("// FOGG-VOICE-UNLOCK:END service_import", "")
        with open(sv_path, "w", encoding="utf-8") as fh:
            fh.write(broken)

        r = self._run_cli("--target-dir", target, "--apply")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Corrupted Fogg patch marker", r.stderr)

    def test_drifted_upstream_fails_before_creating_target_dir(self):
        drifted_src = self._copy_upstream("upstream-drifted")
        lv_path = os.path.join(drifted_src, "LockView.qml")
        with open(lv_path, encoding="utf-8") as fh:
            drifted = fh.read().replace("fingerprintReserve", "upstreamChangedReserve")
        with open(lv_path, "w", encoding="utf-8") as fh:
            fh.write(drifted)

        target = os.path.join(self.tmp.name, "teo.lock")
        r = self._run_cli("--source-dir", drifted_src, "--target-dir", target, "--apply")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found in LockView.qml", r.stderr)
        self.assertFalse(os.path.exists(target), "target_dir must not be created when upstream anchors fail")

    def test_revert_restores_newest_pristine_backup(self):
        target = self._copy_upstream("lock-multibak")
        lv_path = os.path.join(target, "LockView.qml")
        with open(lv_path, encoding="utf-8") as fh:
            orig_lv = fh.read()

        # Plant an older stale backup before --apply creates the newest pristine backup
        old_bak = os.path.join(target, "LockView.qml.bak.20200101-000000")
        with open(old_bak, "w", encoding="utf-8") as fh:
            fh.write("// stale older backup\n")

        self.assertEqual(self._run_cli("--target-dir", target, "--apply").returncode, 0)
        r_rev = self._run_cli("--target-dir", target, "--revert")
        self.assertEqual(r_rev.returncode, 0, r_rev.stderr)
        with open(lv_path, encoding="utf-8") as fh:
            self.assertEqual(orig_lv, fh.read(), "revert must restore newest pristine backup, not oldest")

    def test_patched_qml_hooks_and_qmllint(self):
        target = self._copy_upstream("lock-lint")
        r = self._run_cli("--target-dir", target, "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)

        with open(os.path.join(target, "LockView.qml"), encoding="utf-8") as fh:
            lv = fh.read()
        with open(os.path.join(target, "Service.qml"), encoding="utf-8") as fh:
            sv = fh.read()
        with open(os.path.join(target, "VoiceIndicator.qml"), encoding="utf-8") as fh:
            vi = fh.read()

        # Verify LockView hooks (including unlocked confirm-pulse cancel/readOnly guards)
        for needle in (
            "indicatorReserve",
            "VoiceIndicator",
            "voicePausedNotice",
            "listeningBorderRing",
            "promptDipAnimation",
            "cancelVoiceRequested",
            "voiceCancellable",
            'readOnly: root.authenticatingPassword || root.voiceState === "unlocked"',
            "if (root.voiceCancellable) root.cancelVoiceRequested()",
            "onVoiceShakeCountChanged",
            "NumberAnimation { to: -14; duration: Style.duration(45)",
            "Border.flat(root.resolvedVoiceErrorColor, root.outlineThickness)",
        ):
            self.assertIn(needle, lv, f"Missing expected LockView hook: {needle}")
        self.assertNotIn("if (root.voiceActive) root.cancelVoiceRequested()", lv)

        # Verify Service.qml hooks (including one-shot PAM guard, DPMS runWake guard,
        # unlocked cancel guard, and stdin-piped curl -K - warmup auth)
        for needle in (
            'config: "omarchy-lock-voice"',
            'path: "/etc/pam.d/omarchy-lock-voice"',
            "!root.authenticatingPassword && !root.voiceActive",
            "if (lockRequested && !authenticatingPassword && !voiceActive) armBlankTimer(delayMs)",
            "property bool voicePamAuthenticating: false",
            "if (!voicePamAuthenticating) return",
            'if (voiceState === "unlocked") return',
            "voiceUnlockConfirmTimer",
            "voiceSoftErrorTimer",
            "voiceWarmupProc",
            "-K -",
            "http://127.0.0.1:8179/warmup",
            "fogg unlock cancel",
            "fogg unlock reset-fails",
            "function voiceState(payload: string): string",
            "function submitVoice(): string",
            "function voiceStatus(): string",
        ):
            self.assertIn(needle, sv, f"Missing expected Service hook: {needle}")

        # Verify warmup never leaks bearer token on curl command line (-H)
        self.assertNotIn('-H \\"Authorization: Bearer', sv)

        # Verify applyVoiceState calls runWake() BEFORE setting voiceState = res.state
        apply_fn_start = sv.index("function applyVoiceState(payload)")
        apply_fn_end = sv.index("function submitVoiceAuth()")
        apply_body = sv[apply_fn_start:apply_fn_end]
        self.assertLess(
            apply_body.index('if (res.state === "listening")'),
            apply_body.index("voiceState = res.state"),
            "runWake() on listening must run before voiceState = res.state",
        )

        # Privacy: no spoken transcript rendering anywhere in QML
        for content in (lv, sv, vi):
            self.assertNotIn("partial", content)
            self.assertNotIn("transcript", content)

        # Run qmllint on all 3 QML files when available
        qmllint = _find_qmllint()
        if qmllint:
            cmd = [
                qmllint,
                "-I",
                "/usr/lib/qt6/qml",
                "-I",
                target,
                os.path.join(target, "VoiceIndicator.qml"),
                os.path.join(target, "LockView.qml"),
                os.path.join(target, "Service.qml"),
            ]
            ql = subprocess.run(cmd, capture_output=True, text=True)
            combined = "\n".join(s for s in (ql.stdout, ql.stderr) if s)
            errors = [ln for ln in combined.splitlines() if ln.startswith("Error:")]
            self.assertEqual(errors, [], "qmllint reported syntax errors:\n" + "\n".join(errors))
            overrides = [ln for ln in combined.splitlines() if "[property-override]" in ln]
            self.assertEqual(overrides, [], "qmllint reported property overrides:\n" + "\n".join(overrides))


if __name__ == "__main__":
    unittest.main()
