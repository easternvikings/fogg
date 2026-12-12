"""Comprehensive offline unit and adversarial security tests for Fogg Voice Unlock."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
import pwd
import secrets
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest import mock

# Load shared test sandbox first so host desktop sockets & configs are never touched.
from tests._helpers import HERE, FakeOverlayServer, fogg as _fogg_mod  # noqa: F401
import fogg_core.unlock as unlock

PAM_VERIFY_BIN = os.path.join(HERE, "bin", "fogg-pam-voice-verify")
CURRENT_USER = pwd.getpwuid(os.getuid()).pw_name
CURRENT_UID = os.getuid()


def _make_pcm(seconds: float = 0.6, amp: int = 8000, rate: int = 16000) -> bytes:
    n = int(seconds * rate)
    samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _make_emb(seed_vec: list[float], dim: int = 16) -> list[float]:
    v = [0.0] * dim
    for i, val in enumerate(seed_vec[:dim]):
        v[i] = float(val)
    return unlock.l2_normalize(v)


def _write_0600(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)


class _SandboxMixin:
    """Isolated temp directories for every test case (zero writes to host ~/.config or /etc)."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="fogg-u-")
        self.root = self._tmp.name
        self.run_dir = os.path.join(self.root, "run")
        self.data_dir = os.path.join(self.root, "data")
        self.state_dir = os.path.join(self.root, "state")
        self.cfg_dir = os.path.join(self.root, "config")
        self.voice_dir = os.path.join(self.root, "voice-var")
        for d in (self.run_dir, self.data_dir, self.state_dir, self.cfg_dir, self.voice_dir):
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "FOGG_RUNTIME_DIR": self.run_dir,
                "FOGG_UNLOCK_RUNTIME_DIR": self.run_dir,
                "FOGG_DATA_DIR": self.data_dir,
                "FOGG_STATE_DIR": self.state_dir,
                "FOGG_CONFIG_DIR": self.cfg_dir,
                "FOGG_CONFIG": os.path.join(self.cfg_dir, "config.toml"),
                "FOGG_NO_OMARCHY_SOCKET": "1",
                "FOGG_NO_HYPR_SOCKET": "1",
            },
            clear=False,
        )
        self._env_patch.start()
        self._tail_patch = mock.patch.object(unlock, "_RELEASE_TAIL_S", 0.0)
        self._tail_patch.start()

    def tearDown(self):
        self._tail_patch.stop()
        self._env_patch.stop()
        self._tmp.cleanup()
        super().tearDown()

    def _enroll_profile(self, phrases=("silver mountain",), centroid=None, threshold=0.70, max_fails=5) -> dict:
        c = centroid or _make_emb([1.0, 0.2, 0.1, 0.05])
        prof = {
            "version": 1,
            "user": CURRENT_USER,
            "created_at": time.time(),
            "updated_at": time.time(),
            "passphrase_hashes": [unlock.hash_passphrase(p) for p in phrases],
            "centroid": c,
            "dim": len(c),
            "threshold": threshold,
            "max_fails": max_fails,
            "word_count": len(unlock.normalize_passphrase(phrases[0]).split()),
            "speaker_model": "wespeaker_en_voxceleb_resnet34_LM.onnx",
        }
        unlock._save_user_profile(prof)
        return prof


class _FakeExtractServer:
    """Local HTTP test server implementing `/unlock/extract` and `/health` with Bearer auth."""

    def __init__(self, *, token: str = "secret-stt-tok", response: dict | None = None):
        self.token = token
        self.response = response or {
            "ok": True,
            "transcript": "silver mountain",
            "embedding": _make_emb([1.0, 0.2, 0.1, 0.05]),
            "dim": 16,
            "duration_ms": 600,
            "speech_ms": 520,
            "elapsed_ms": 140,
        }
        self.requests: list[dict] = []
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send(self, code, data):
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/health":
                    self._send(200, {"ready": True, "speaker_ready": True, "speaker_loaded": True})
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self):
                auth = self.headers.get("Authorization", "")
                if parent.token and auth != f"Bearer {parent.token}":
                    self._send(401, {"ok": False, "error": "unauthorized"})
                    return
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length)
                parent.requests.append({
                    "path": self.path,
                    "content_type": self.headers.get("Content-Type", ""),
                    "auth": auth,
                    "body_len": len(body),
                })
                self._send(200, parent.response)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/inference"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=1.0)


class TestCryptoAndMath(unittest.TestCase):
    def test_constants_and_settings_defaults(self):
        self.assertEqual(unlock.UNLOCK_ERROR_COLOR, "#de6145")
        st = unlock.unlock_settings({})
        self.assertEqual(st, {
            "enabled": False,
            "sudo": True,
            "polkit": True,
            "max_fails": 5,
            "min_speech_ms": 350,
            "max_hold_s": 8.0,
            "error_color": "#de6145",
            "threshold_min": 0.62,
            "threshold_max": 0.78,
        })
        custom = unlock.unlock_settings({
            "unlock": {
                "enabled": True,
                "sudo": False,
                "polkit": False,
                "max_fails": 99,
                "min_speech_ms": 50,
                "max_hold_s": 120,
                "error_color": "#ff5500",
                "threshold_min": 0.65,
                "threshold_max": 0.80,
            }
        })
        self.assertTrue(custom["enabled"])
        self.assertFalse(custom["sudo"])
        self.assertFalse(custom["polkit"])
        self.assertEqual(custom["max_fails"], 20)
        self.assertEqual(custom["min_speech_ms"], 100)
        self.assertEqual(custom["max_hold_s"], 30.0)
        self.assertEqual(custom["error_color"], "#ff5500")
        self.assertEqual(custom["threshold_min"], 0.65)
        self.assertEqual(custom["threshold_max"], 0.80)

    def test_normalize_passphrase(self):
        self.assertEqual(unlock.normalize_passphrase("  Silver,  Mountain!! "), "silver mountain")
        self.assertEqual(unlock.normalize_passphrase("don't stop-now/please"), "dont stop now please")
        self.assertEqual(unlock.normalize_passphrase("ＦＯＧＧ　１２３..."), "fogg 123")
        self.assertEqual(unlock.normalize_passphrase("hello\x00world"), "helloworld")
        self.assertEqual(unlock.normalize_passphrase(""), "")

    def test_scrypt_hash_and_verify(self):
        h1 = unlock.hash_passphrase("Silver, Mountain!")
        h2 = unlock.hash_passphrase("silver mountain")
        self.assertEqual(h1["alg"], "scrypt")
        self.assertEqual((h1["n"], h1["r"], h1["p"], h1["dklen"]), (16384, 8, 1, 32))
        self.assertNotEqual(h1["salt"], h2["salt"])
        self.assertNotEqual(h1["hash"], h2["hash"])
        # Plaintext must not appear anywhere in hash dict.
        self.assertNotIn("silver", json.dumps(h1).lower())
        self.assertTrue(unlock.verify_passphrase("SILVER MOUNTAIN.", [h1]))
        self.assertFalse(unlock.verify_passphrase("silver river", [h1]))
        self.assertFalse(unlock.verify_passphrase("", [h1]))
        self.assertFalse(unlock.verify_passphrase("silver mountain", []))
        # Malformed entries fail closed without crashing.
        self.assertFalse(unlock.verify_passphrase("silver mountain", [
            {"alg": "md5", "salt": "aa" * 16, "hash": "bb" * 32},
            {"alg": "scrypt", "n": 999999999, "r": 8, "p": 1, "salt": "aa" * 16, "hash": "bb" * 32},
            {"alg": "scrypt", "salt": "not-hex", "hash": "not-hex"},
            "garbage",
        ]))
        with self.assertRaises(ValueError):
            unlock.hash_passphrase("   !!!  ")

    def test_l2_cosine_and_calibration(self):
        v = unlock.l2_normalize([3.0, 4.0])
        self.assertAlmostEqual(v[0], 0.6, places=6)
        self.assertAlmostEqual(v[1], 0.8, places=6)
        self.assertEqual(unlock.l2_normalize([0.0, 0.0]), [0.0, 0.0])
        with self.assertRaises(ValueError):
            unlock.l2_normalize([1.0, float("nan")])

        self.assertAlmostEqual(unlock.cosine_similarity([1, 0], [1, 0]), 1.0, places=6)
        self.assertAlmostEqual(unlock.cosine_similarity([1, 0], [0, 1]), 0.0, places=6)
        self.assertAlmostEqual(unlock.cosine_similarity([1, 0], [-1, 0]), -1.0, places=6)
        # Fail closed on mismatched dims, zero, NaN, Inf.
        self.assertEqual(unlock.cosine_similarity([1, 0], [1, 0, 0]), 0.0)
        self.assertEqual(unlock.cosine_similarity([0, 0], [1, 0]), 0.0)
        self.assertEqual(unlock.cosine_similarity([float("nan"), 1.0], [1.0, 1.0]), 0.0)
        self.assertEqual(unlock.cosine_similarity([float("inf"), 1.0], [1.0, 1.0]), 0.0)

        # Very consistent takes -> clamps to hi (0.78).
        c_hi, t_hi = unlock.calibrate_voiceprint([[1.0, 0.0, 0.0]] * 3, lo=0.62, hi=0.78)
        self.assertAlmostEqual(sum(x * x for x in c_hi), 1.0, places=6)
        self.assertEqual(t_hi, 0.78)

        # Moderate spread -> inside [0.62, 0.78].
        c_mid, t_mid = unlock.calibrate_voiceprint(
            [[1.0, 0.3, 0.0], [1.0, -0.3, 0.2], [0.95, 0.1, -0.35]],
            lo=0.62, hi=0.78,
        )
        self.assertGreaterEqual(t_mid, 0.62)
        self.assertLessEqual(t_mid, 0.78)
        self.assertAlmostEqual(sum(x * x for x in c_mid), 1.0, places=6)

        # High spread -> clamps to floor lo (0.62).
        _, t_lo = unlock.calibrate_voiceprint(
            [[1.0, 0.0, 0.0], [0.5, 0.86, 0.0], [0.5, -0.6, 0.6]],
            lo=0.62, hi=0.78,
        )
        self.assertEqual(t_lo, 0.62)

        with self.assertRaises(ValueError):
            unlock.calibrate_voiceprint([])
        with self.assertRaises(ValueError):
            unlock.calibrate_voiceprint([[1.0, 0.0], [1.0, 0.0, 0.0]])


class TestContextDetection(_SandboxMixin, unittest.TestCase):
    def _write_fake_proc(self, proc_root: str, pid: int, comm: str, ppid: int, pgrp: int, tpgid: int,
                         pts_num: int | None = None, state: str = "S", cmdline: str = "", environ: str = ""):
        pdir = os.path.join(proc_root, str(pid))
        os.makedirs(pdir, exist_ok=True)
        tty_nr = os.makedev(136, pts_num) if pts_num is not None else 0
        stat_line = f"{pid} ({comm}) {state} {ppid} {pgrp} {pgrp} {tty_nr} {tpgid} 0 0 0\n"
        with open(os.path.join(pdir, "stat"), "w", encoding="utf-8") as fh:
            fh.write(stat_line)
        if cmdline:
            with open(os.path.join(pdir, "cmdline"), "wb") as fh:
                fh.write(cmdline.encode("utf-8"))
        if environ:
            with open(os.path.join(pdir, "environ"), "wb") as fh:
                fh.write(environ.encode("utf-8"))

    def test_is_session_locked_and_fallback(self):
        with mock.patch.object(unlock, "_omarchy_shell_call", return_value=(0, "true")):
            self.assertTrue(unlock.is_session_locked())
        with mock.patch.object(unlock, "_omarchy_shell_call", return_value=(0, "false")):
            self.assertFalse(unlock.is_session_locked())
        with mock.patch.object(unlock, "_omarchy_shell_call", return_value=(1, "")):
            with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=0)):
                self.assertTrue(unlock.is_session_locked())
            with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=2)):
                self.assertFalse(unlock.is_session_locked())
            with mock.patch.object(subprocess, "run", side_effect=OSError("missing")):
                self.assertFalse(unlock.is_session_locked())

    def test_detect_sudo_prompt_true_and_false_positives(self):
        proc = os.path.join(self.root, "proc")
        os.makedirs(proc, exist_ok=True)
        # Focused terminal PID 100 -> bash 101 -> foreground sudo 102 on /dev/pts/4
        self._write_fake_proc(proc, 100, "alacritty", 1, 100, 100)
        self._write_fake_proc(proc, 101, "bash", 100, 101, 102, pts_num=4)
        self._write_fake_proc(proc, 102, "sudo", 101, 102, 102, pts_num=4)
        # Unfocused terminal PID 200 -> bash 201 -> sudo 202 on /dev/pts/5
        self._write_fake_proc(proc, 200, "kitty", 1, 200, 200)
        self._write_fake_proc(proc, 201, "bash", 200, 201, 202, pts_num=5)
        self._write_fake_proc(proc, 202, "sudo", 201, 202, 202, pts_num=5)

        term_win = {"class": "Alacritty", "address": "0xabc", "pid": 100, "tags": []}
        browser_win = {"class": "google-chrome", "address": "0xdef", "pid": 100, "tags": []}

        # Non-terminal NEVER triggers even if PID happened to match.
        self.assertIsNone(unlock.detect_sudo_prompt(browser_win, _proc_root=proc))

        # Mock os.open + termios.tcgetattr with ECHO disabled (0) vs ECHO enabled.
        def _fake_open(path, flags):
            return 999 if path == "/dev/pts/4" else (_ for _ in ()).throw(OSError("bad tty"))

        with mock.patch.object(os, "open", side_effect=_fake_open), mock.patch.object(os, "close"):
            with mock.patch.object(termios, "tcgetattr", return_value=[0, 0, 0, termios.ICANON, 0, 0, []]):
                res = unlock.detect_sudo_prompt(term_win, _proc_root=proc)
                self.assertEqual(res, {"pid": 102, "tty": "/dev/pts/4"})

            # ECHO enabled -> normal prompt, MUST return None!
            with mock.patch.object(termios, "tcgetattr", return_value=[0, 0, 0, termios.ICANON | termios.ECHO, 0, 0, []]):
                self.assertIsNone(unlock.detect_sudo_prompt(term_win, _proc_root=proc))

        # Sudo already running a foreground child (`sudo vim`) -> MUST return None!
        self._write_fake_proc(proc, 103, "vim", 102, 102, 102, pts_num=4)
        with mock.patch.object(unlock, "_tty_echo_disabled", return_value=True):
            self.assertIsNone(unlock.detect_sudo_prompt(term_win, _proc_root=proc))

        # Backgrounded sudo (pgrp != tpgid) -> MUST return None!
        os.unlink(os.path.join(proc, "103", "stat"))
        self._write_fake_proc(proc, 102, "sudo", 101, 102, 101, pts_num=4)
        with mock.patch.object(unlock, "_tty_echo_disabled", return_value=True):
            self.assertIsNone(unlock.detect_sudo_prompt(term_win, _proc_root=proc))

    def test_detect_sudo_prompt_inside_tmux(self):
        proc = os.path.join(self.root, "proc")
        os.makedirs(proc, exist_ok=True)
        # Terminal 300 -> bash 301 -> tmux client 302 on /dev/pts/2
        self._write_fake_proc(proc, 300, "ghostty", 1, 300, 300)
        self._write_fake_proc(proc, 301, "bash", 300, 301, 302, pts_num=2)
        self._write_fake_proc(proc, 302, "tmux: client", 301, 302, 302, pts_num=2)
        # Separate tmux server pane: shell 900 -> sudo 901 on /dev/pts/8
        self._write_fake_proc(proc, 900, "zsh", 1, 900, 901, pts_num=8)
        self._write_fake_proc(proc, 901, "sudo", 900, 901, 901, pts_num=8)

        term_win = {"class": "com.mitchellh.ghostty", "address": "0x1", "pid": 300, "tags": ["terminal"]}
        with mock.patch.object(unlock, "_tmux_active_pane_pids", return_value={900}), \
             mock.patch.object(unlock, "_tty_echo_disabled", side_effect=lambda t: t == "/dev/pts/8"):
            res = unlock.detect_sudo_prompt(term_win, _proc_root=proc)
            self.assertEqual(res, {"pid": 901, "tty": "/dev/pts/8"})

    def test_detect_polkit_prompt(self):
        proc = os.path.join(self.root, "proc")
        os.makedirs(proc, exist_ok=True)
        self._write_fake_proc(proc, 500, "polkit-agent-he", 1, 500, 0, cmdline="/usr/lib/polkit-1/polkit-agent-helper-1\x00teo\x00")
        self.assertTrue(unlock.detect_polkit_prompt({}, _proc_root=proc))
        self.assertTrue(unlock.detect_polkit_prompt({"class": "", "address": ""}, _proc_root=proc))
        # Regular app focused -> False.
        self.assertFalse(unlock.detect_polkit_prompt({"class": "Alacritty", "address": "0x123"}, _proc_root=proc))
        # Zombie helper -> False.
        self._write_fake_proc(proc, 500, "polkit-agent-he", 1, 500, 0, state="Z")
        self.assertFalse(unlock.detect_polkit_prompt({}, _proc_root=proc))

    def test_voice_auth_context_gating(self):
        cfg_off = {"unlock": {"enabled": False}}
        cfg_on = {"unlock": {"enabled": True, "sudo": True, "polkit": True}}
        # Disabled -> None immediately without touching lock/proc.
        with mock.patch.object(unlock, "is_session_locked", side_effect=AssertionError("must not probe when disabled")):
            self.assertIsNone(unlock.voice_auth_context(cfg_off))
        # Enabled without profile -> None immediately.
        with mock.patch.object(unlock, "is_session_locked", side_effect=AssertionError("must not probe without profile")):
            self.assertIsNone(unlock.voice_auth_context(cfg_on))
        self._enroll_profile()
        with mock.patch.object(unlock, "is_session_locked", return_value=True):
            self.assertEqual(unlock.voice_auth_context(cfg_on), "lock")
        with mock.patch.object(unlock, "is_session_locked", return_value=False), \
             mock.patch.object(unlock, "detect_polkit_prompt", return_value=True):
            self.assertEqual(unlock.voice_auth_context(cfg_on), "polkit")
        with mock.patch.object(unlock, "is_session_locked", return_value=False), \
             mock.patch.object(unlock, "detect_polkit_prompt", return_value=False), \
             mock.patch.object(unlock, "detect_sudo_prompt", return_value={"pid": 10, "tty": "/dev/pts/1"}):
            self.assertEqual(unlock.voice_auth_context(cfg_on), "sudo")
            self.assertIsNone(unlock.voice_auth_context({"unlock": {"enabled": True, "sudo": False}}))


class TestLockAndSudoFlows(_SandboxMixin, unittest.TestCase):
    def test_lock_hold_vs_tap_and_paused_and_muted(self):
        cfg = {"unlock": {"enabled": True, "max_fails": 5}, "keys": {"tap_ms": 250}}
        self._enroll_profile()
        lock_msgs: list[dict] = []
        cues: list[str] = []

        def _cap_state(payload, *, fast=False):
            lock_msgs.append(dict(payload))
            return True

        with mock.patch.object(unlock, "_send_lock_voice_state", side_effect=_cap_state), \
             mock.patch.object(unlock, "_play_cue", side_effect=lambda _c, n: cues.append(n)), \
             mock.patch.object(unlock, "_spawn_detached") as m_spawn:

            # 1. Mic muted -> soft_error, NO fail strike, NO spawn!
            with mock.patch.object(unlock, "_mic_health", return_value={"state": "muted", "detail": "Mic is muted"}):
                rc = unlock.cmd_unlock_down(cfg, "lock")
            self.assertEqual(rc, 0)
            self.assertEqual(lock_msgs[-1], {"state": "soft_error", "message": "Mic muted"})
            self.assertEqual(unlock._read_fail_state()["fails"], 0)
            m_spawn.assert_not_called()

            # 2. Paused after 5 fails -> sends paused, NO recording, NO spawn!
            for _ in range(5):
                unlock._increment_fail_state(5)
            with mock.patch.object(unlock, "_mic_health", return_value={"state": "ok", "detail": ""}):
                rc = unlock.cmd_unlock_down(cfg, "lock")
            self.assertEqual(rc, 0)
            self.assertEqual(lock_msgs[-1]["state"], "paused")
            self.assertEqual(lock_msgs[-1]["fails"], 5)
            m_spawn.assert_not_called()
            unlock._reset_fail_state()

            # 3. Short tap (<250ms) -> cancels silently (idle), NO tap-to-latch, NO fail strike!
            lock_msgs.clear()
            with mock.patch.object(unlock, "_mic_health", return_value={"state": "ok", "detail": ""}), \
                 mock.patch.object(unlock, "_now_ms", side_effect=[10000, 10120]):
                self.assertEqual(unlock.cmd_unlock_down(cfg, "lock"), 0)
                self.assertEqual(lock_msgs[-1], {"state": "listening"})
                self.assertEqual(unlock._read_state("rec_kind"), "unlock")
                m_spawn.assert_called_once()
                self.assertEqual(unlock.cmd_unlock_up(cfg), 0)
            self.assertEqual(lock_msgs[-1], {"state": "idle"})
            self.assertEqual(unlock._read_state("recording"), "")
            self.assertEqual(unlock._read_state("latched"), "")
            self.assertEqual(unlock._read_fail_state()["fails"], 0)

            # 4. Valid hold (>=250ms) -> writes release marker.
            with mock.patch.object(unlock, "_mic_health", return_value={"state": "ok", "detail": ""}), \
                 mock.patch.object(unlock, "_now_ms", side_effect=[20000, 20600]), \
                 mock.patch.object(unlock, "_unlock_worker_alive", return_value=True), \
                 mock.patch.object(unlock, "_signal_unlock_worker") as m_sig:
                self.assertEqual(unlock.cmd_unlock_down(cfg, "lock"), 0)
                self.assertEqual(unlock.cmd_unlock_up(cfg), 0)
                self.assertEqual(unlock._read_state("release"), "20000")
                m_sig.assert_called_with("20000")

    def test_lock_worker_pass_mismatch_silence_and_real_pam_verify(self):
        emb = _make_emb([1.0, 0.2, 0.1, 0.05])
        wrong_emb = _make_emb([0.0, 0.0, 1.0, -1.0])
        self._enroll_profile(phrases=("silver mountain",), centroid=emb, threshold=0.70, max_fails=5)
        srv = _FakeExtractServer(token="tok123")
        self.addCleanup(srv.close)
        cfg = {
            "unlock": {"enabled": True, "max_fails": 5, "min_speech_ms": 350, "max_hold_s": 4.0},
            "subtitles": {"url": srv.url},
        }
        tok_file = os.path.join(self.run_dir, "stt.token")
        with open(tok_file, "w", encoding="utf-8") as fh:
            fh.write("tok123\n")
        os.chmod(tok_file, 0o600)

        pcm_data = _make_pcm(0.5)

        class _FakeProc:
            def __init__(self, data: bytes):
                self.stdout = io.BytesIO(data)
                self._rc = None

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def wait(self, timeout=None):
                self._rc = 0
                return 0

            def kill(self):
                self._rc = -9

        def _run_one(session: str, response: dict):
            srv.response = response
            unlock._write_state("recording", session)
            unlock._write_state("rec_kind", "unlock")
            unlock._write_state("unlock_context", "lock")
            unlock._write_state("release", session)
            events: list[dict] = []
            submitted = []
            with mock.patch.object(unlock, "_start_parec_ram", return_value=_FakeProc(pcm_data)), \
                 mock.patch.object(unlock, "_send_lock_voice_state", side_effect=lambda p, fast=False: events.append(dict(p)) or True), \
                 mock.patch.object(unlock, "_submit_lock_voice", side_effect=lambda: submitted.append(True) or True), \
                 mock.patch.object(unlock, "_play_cue"):
                rc = unlock.cmd_unlock_worker(cfg, session, "lock")
            return rc, events, submitted

        # A. Silence (speech_ms < min_speech_ms) -> soft_error, ZERO fail strike!
        rc, events, submitted = _run_one("101", {
            "ok": True, "transcript": "", "embedding": emb, "dim": 16, "duration_ms": 500, "speech_ms": 120,
        })
        self.assertEqual(rc, 0)
        self.assertFalse(submitted)
        self.assertEqual(events[-1], {"state": "soft_error", "message": "Didn't catch that"})
        self.assertEqual(unlock._read_fail_state()["fails"], 0)

        # B. Wrong phrase + valid voiceprint -> unified mismatch, 1 strike, NO secret leakage!
        rc, events, submitted = _run_one("102", {
            "ok": True, "transcript": "wrong phrase", "embedding": emb, "dim": 16, "duration_ms": 500, "speech_ms": 480,
        })
        self.assertEqual(rc, 0)
        self.assertFalse(submitted)
        msg_wrong_phrase = events[-1]
        self.assertEqual(msg_wrong_phrase["state"], "mismatch")
        self.assertEqual(msg_wrong_phrase["message"], "Voice didn't match")
        self.assertEqual(msg_wrong_phrase["fails"], 1)
        self.assertNotIn("wrong phrase", json.dumps(events))

        # C. Valid phrase + wrong voiceprint -> IDENTICAL unified message, 2 strikes!
        rc, events, submitted = _run_one("103", {
            "ok": True, "transcript": "silver mountain", "embedding": wrong_emb, "dim": 16, "duration_ms": 500, "speech_ms": 480,
        })
        self.assertEqual(rc, 0)
        self.assertFalse(submitted)
        msg_wrong_voice = events[-1]
        self.assertEqual(msg_wrong_voice["state"], "mismatch")
        self.assertEqual(msg_wrong_voice["message"], msg_wrong_phrase["message"])
        self.assertEqual(msg_wrong_voice["fails"], 2)
        self.assertNotIn("silver mountain", json.dumps(events))

        # D. Both pass -> resets fails to 0, writes 0600 nonce, submits voice, passes REAL PAM helper!
        rc, events, submitted = _run_one("104", {
            "ok": True, "transcript": "Silver, Mountain!", "embedding": emb, "dim": 16, "duration_ms": 500, "speech_ms": 500,
        })
        self.assertEqual(rc, 0)
        self.assertTrue(submitted)
        self.assertEqual(unlock._read_fail_state()["fails"], 0)
        self.assertNotIn("silver", json.dumps(events).lower())

        nonce_path = os.path.join(self.run_dir, "unlock_nonce.json")
        self.assertTrue(os.path.isfile(nonce_path))
        self.assertEqual(stat.S_IMODE(os.stat(nonce_path).st_mode), 0o600)

        # Verify nonce with the real standalone PAM helper!
        pam_env = {**os.environ, "PAM_USER": CURRENT_USER}
        r1 = subprocess.run(
            [PAM_VERIFY_BIN, "--service=lock", "--runtime-dir", self.run_dir],
            env=pam_env, capture_output=True,
        )
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, b"")
        self.assertEqual(r1.stderr, b"")
        # Nonce MUST be unlinked (replay fails closed)!
        self.assertFalse(os.path.exists(nonce_path))
        r2 = subprocess.run(
            [PAM_VERIFY_BIN, "--service=lock", "--runtime-dir", self.run_dir],
            env=pam_env, capture_output=True,
        )
        self.assertEqual(r2.returncode, 1)

        # E. 5 consecutive misses -> pauses on 5th miss!
        for i in range(1, 6):
            rc, events, _ = _run_one(f"20{i}", {
                "ok": True, "transcript": "nope nope", "embedding": wrong_emb, "dim": 16, "duration_ms": 500, "speech_ms": 480,
            })
            self.assertEqual(rc, 0)
            if i < 5:
                self.assertEqual(events[-1]["state"], "mismatch")
            else:
                self.assertEqual(events[-1]["state"], "paused")
                self.assertEqual(events[-1]["fails"], 5)
                self.assertEqual(events[-1]["maxFails"], 5)
        self.assertTrue(unlock._read_fail_state()["paused"])

    def test_sudo_worker_end_to_end_and_no_clipboard_fallback(self):
        emb = _make_emb([0.4, 0.8, 0.4, 0.1])
        prof = self._enroll_profile(phrases=("coffee morning",), centroid=emb, threshold=0.70, max_fails=5)
        # Install sandboxed profile into self.voice_dir for real PAM verification.
        _write_0600(os.path.join(self.voice_dir, f"{CURRENT_USER}.json"), prof)

        # Plant a stale sudo_emb file (>10s old) to verify opportunistic cleanup.
        stale_path = os.path.join(self.run_dir, f"sudo_emb_{secrets.token_hex(16)}.json")
        _write_0600(stale_path, {"embedding": emb, "user": CURRENT_USER, "service": "sudo", "expires_at": 1.0})
        os.utime(stale_path, (time.time() - 60, time.time() - 60))

        srv = _FakeExtractServer(
            token="",
            response={
                "ok": True,
                "transcript": "Coffee Morning!",
                "embedding": emb,
                "dim": 16,
                "duration_ms": 600,
                "speech_ms": 500,
                "elapsed_ms": 130,
            },
        )
        self.addCleanup(srv.close)
        cfg = {"unlock": {"enabled": True, "sudo": True, "min_speech_ms": 350}, "subtitles": {"url": srv.url}}

        sock_path = os.path.join(self.run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        typed_payloads: list[str] = []

        class _FakeVK:
            def __init__(self, **_kw):
                pass

            def type_text(self, text, **_kw):
                typed_payloads.append(text)
                return True

            def close(self):
                pass

        class _FakeProc:
            def __init__(self):
                self.stdout = io.BytesIO(_make_pcm(0.5))

            def poll(self):
                return None

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        term_win = {"class": "Alacritty", "address": "0x777", "pid": 42}
        unlock._write_state("recording", "501")
        unlock._write_state("rec_kind", "unlock")
        unlock._write_state("unlock_context", "sudo")
        unlock._write_state("unlock_target", json.dumps(term_win))
        unlock._write_state("unlock_sudo_info", json.dumps({"pid": 43, "tty": "/dev/pts/3"}))
        unlock._write_state("release", "501")
        unlock._write_state("unlock_down_at", "1000")
        unlock._write_state("unlock_up_at", "1500")

        with mock.patch.object(unlock, "_start_parec_ram", return_value=_FakeProc()), \
             mock.patch.object(unlock, "_focused_window", return_value=term_win), \
             mock.patch.object(unlock, "detect_sudo_prompt", return_value={"pid": 43, "tty": "/dev/pts/3"}), \
             mock.patch.object(unlock, "_get_virtual_keyboard_cls", return_value=_FakeVK), \
             mock.patch.object(unlock, "_play_cue"):
            rc = unlock.cmd_unlock_worker(cfg, "501", "sudo")

        self.assertEqual(rc, 0)
        # Stale sudo_emb file cleaned up!
        self.assertFalse(os.path.exists(stale_path))
        # Exact token typed over virtual keyboard!
        self.assertEqual(len(typed_payloads), 1)
        tok = typed_payloads[0]
        self.assertTrue(tok.startswith("foggv1:"))
        self.assertTrue(tok.endswith(":coffee morning\n"))

        # Verify overlay NEVER saw spoken words or partial/heard!
        time.sleep(0.05)
        all_overlay = json.dumps(overlay_srv.messages)
        self.assertNotIn("coffee", all_overlay.lower())
        self.assertNotIn("morning", all_overlay.lower())
        self.assertNotIn("foggv1", all_overlay)

        # Pass exact injected token into REAL `bin/fogg-pam-voice-verify --service=sudo`!
        pam_env = {
            "PATH": os.environ.get("PATH", ""),
            "PAM_USER": CURRENT_USER,
            "PAM_TTY": "/dev/pts/3",
        }
        r = subprocess.run(
            [
                PAM_VERIFY_BIN,
                "--service=sudo",
                "--voice-dir", self.voice_dir,
                "--runtime-dir", self.run_dir,
                "--profile-uid", str(CURRENT_UID),
            ],
            input=tok.encode("utf-8"),
            env=pam_env,
            capture_output=True,
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, b"")
        self.assertEqual(r.stderr, b"")

        # Verify focus-loss aborts typing and unlinks embedding!
        typed_payloads.clear()
        unlock._write_state("recording", "502")
        unlock._write_state("rec_kind", "unlock")
        unlock._write_state("unlock_context", "sudo")
        unlock._write_state("unlock_target", json.dumps(term_win))
        unlock._write_state("release", "502")
        with mock.patch.object(unlock, "_start_parec_ram", return_value=_FakeProc()), \
             mock.patch.object(unlock, "_focused_window", return_value={"class": "firefox", "address": "0x999", "pid": 99}), \
             mock.patch.object(unlock, "_get_virtual_keyboard_cls", return_value=_FakeVK), \
             mock.patch.object(unlock, "_play_cue"):
            rc = unlock.cmd_unlock_worker(cfg, "502", "sudo")
        self.assertEqual(rc, 0)
        self.assertEqual(typed_payloads, [])
        self.assertEqual([f for f in os.listdir(self.run_dir) if f.startswith("sudo_emb_")], [])

        # Verify virtual keyboard failure NEVER falls back to wl-copy and cleans up embedding!
        unlock._write_state("recording", "503")
        unlock._write_state("rec_kind", "unlock")
        unlock._write_state("unlock_context", "sudo")
        unlock._write_state("unlock_target", json.dumps(term_win))
        unlock._write_state("release", "503")
        with mock.patch.object(unlock, "_start_parec_ram", return_value=_FakeProc()), \
             mock.patch.object(unlock, "_focused_window", return_value=term_win), \
             mock.patch.object(unlock, "detect_sudo_prompt", return_value={"pid": 43, "tty": "/dev/pts/3"}), \
             mock.patch.object(unlock, "_get_virtual_keyboard_cls", return_value=None), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("must never invoke wl-copy")), \
             mock.patch.object(unlock, "_play_cue"):
            rc = unlock.cmd_unlock_worker(cfg, "503", "sudo")
        self.assertEqual(rc, 1)
        self.assertEqual([f for f in os.listdir(self.run_dir) if f.startswith("sudo_emb_")], [])


class TestPamVerifierAdversarialSecurity(_SandboxMixin, unittest.TestCase):
    """Adversarial security tests exercising the real `bin/fogg-pam-voice-verify` executable."""

    def setUp(self):
        super().setUp()
        self.emb = _make_emb([0.9, 0.3, 0.2, 0.1])
        self.other_emb = _make_emb([-0.2, 0.9, -0.4, 0.0])
        self.profile = {
            "version": 1,
            "user": CURRENT_USER,
            "passphrase_hashes": [unlock.hash_passphrase("northern lights")],
            "centroid": self.emb,
            "dim": len(self.emb),
            "threshold": 0.72,
            "max_fails": 5,
        }
        self.profile_path = os.path.join(self.voice_dir, f"{CURRENT_USER}.json")
        _write_0600(self.profile_path, self.profile)

    def _run_pam(self, service: str, *, stdin: bytes = b"", env_extra: dict | None = None,
                 runtime_dir: str | None = None, voice_dir: str | None = None):
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PAM_USER": CURRENT_USER,
            "PAM_TTY": "/dev/pts/2",
        }
        if env_extra:
            for k, v in env_extra.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        argv = [
            PAM_VERIFY_BIN,
            f"--service={service}",
            "--voice-dir", voice_dir or self.voice_dir,
            "--runtime-dir", runtime_dir or self.run_dir,
            "--profile-uid", str(CURRENT_UID),
        ]
        return subprocess.run(argv, input=stdin, env=env, capture_output=True)

    def _plant_sudo_emb(self, emb=None, *, service="sudo", user=None, ttl=5.0, mode=0o600) -> tuple[str, str]:
        eid = secrets.token_hex(16)
        p = os.path.join(self.run_dir, f"sudo_emb_{eid}.json")
        _write_0600(p, {
            "embedding": self.emb if emb is None else emb,
            "user": CURRENT_USER if user is None else user,
            "service": service,
            "created_at": time.time(),
            "expires_at": time.time() + ttl,
        })
        if mode != 0o600:
            os.chmod(p, mode)
        return eid, p

    def test_fast_path_normal_password_exits_fast_with_no_state_touch(self):
        t0 = time.perf_counter()
        r = self._run_pam("sudo", stdin=b"MyRegularPassword123\x00")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, b"")
        self.assertEqual(r.stderr, b"")
        self.assertLess(elapsed_ms, 80.0)
        # Normal passwords must NOT create/increment voice fail state.
        self.assertFalse(os.path.exists(os.path.join(self.voice_dir, f"{CURRENT_USER}.state.json")))

    def test_lock_nonce_valid_replay_expired_symlink_and_permissions(self):
        nonce_path = os.path.join(self.run_dir, "unlock_nonce.json")

        # Valid nonce -> exits 0 & atomically unlinks.
        _write_0600(nonce_path, {
            "nonce": secrets.token_hex(32),
            "service": "lock",
            "user": CURRENT_USER,
            "expires_at": time.time() + 5.0,
        })
        self.assertEqual(self._run_pam("lock").returncode, 0)
        self.assertFalse(os.path.exists(nonce_path))
        # Replay -> fails closed.
        self.assertEqual(self._run_pam("lock").returncode, 1)

        # Expired nonce -> fails closed & unlinks.
        _write_0600(nonce_path, {
            "nonce": secrets.token_hex(32),
            "service": "lock",
            "user": CURRENT_USER,
            "expires_at": time.time() - 1.0,
        })
        self.assertEqual(self._run_pam("lock").returncode, 1)
        self.assertFalse(os.path.exists(nonce_path))

        # Far-future fabricated expiry -> fails closed.
        _write_0600(nonce_path, {
            "nonce": secrets.token_hex(32),
            "service": "lock",
            "user": CURRENT_USER,
            "expires_at": time.time() + 3600.0,
        })
        self.assertEqual(self._run_pam("lock").returncode, 1)

        # Group/world-readable (0644) nonce -> fails closed.
        _write_0600(nonce_path, {
            "nonce": secrets.token_hex(32),
            "service": "lock",
            "user": CURRENT_USER,
            "expires_at": time.time() + 5.0,
        })
        os.chmod(nonce_path, 0o644)
        self.assertEqual(self._run_pam("lock").returncode, 1)
        os.unlink(nonce_path)

        # Symlink attack on nonce -> fails closed.
        real_target = os.path.join(self.root, "real_nonce.json")
        _write_0600(real_target, {
            "nonce": secrets.token_hex(32),
            "service": "lock",
            "user": CURRENT_USER,
            "expires_at": time.time() + 5.0,
        })
        os.symlink(real_target, nonce_path)
        self.assertEqual(self._run_pam("lock").returncode, 1)

    def test_sudo_path_traversal_symlink_perms_and_ssh_rejection(self):
        # Path traversal in foggv1:<id> -> fails closed!
        r = self._run_pam("sudo", stdin=b"foggv1:../../etc/passwd:northern lights\n")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout + r.stderr, b"")

        # Embedded NUL byte -> fails closed!
        eid, _ = self._plant_sudo_emb()
        r = self._run_pam("sudo", stdin=f"foggv1:{eid}:northern\x00lights\n".encode())
        self.assertEqual(r.returncode, 1)

        # SSH / missing TTY / invalid TTY rejection on sudo!
        for bad_env in (
            {"SSH_CONNECTION": "1.2.3.4 55555 5.6.7.8 22"},
            {"SSH_TTY": "/dev/pts/2"},
            {"SSH_CLIENT": "1.2.3.4 55555 22"},
            {"PAM_RHOST": "attacker.example"},
            {"PAM_TTY": None},
            {"PAM_TTY": ""},
            {"PAM_TTY": "notty"},
            {"PAM_TTY": "/dev/pts/../tty1"},
        ):
            eid, p = self._plant_sudo_emb()
            r = self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode(), env_extra=bad_env)
            self.assertEqual(r.returncode, 1, f"Failed to reject env {bad_env}")
            if os.path.exists(p):
                os.unlink(p)

        # Group/world-readable (0644) embedding -> fails closed!
        eid, p = self._plant_sudo_emb(mode=0o644)
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)
        if os.path.exists(p):
            os.unlink(p)

        # Symlink attack on ephemeral embedding -> fails closed!
        real_emb = os.path.join(self.root, "real_emb.json")
        _write_0600(real_emb, {
            "embedding": self.emb,
            "user": CURRENT_USER,
            "service": "sudo",
            "expires_at": time.time() + 5.0,
        })
        sym_id = secrets.token_hex(16)
        sym_path = os.path.join(self.run_dir, f"sudo_emb_{sym_id}.json")
        os.symlink(real_emb, sym_path)
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{sym_id}:northern lights\n".encode()).returncode, 1)
        os.unlink(sym_path)

        # Service mismatch (polkit embedding submitted to sudo) -> fails closed!
        eid, _ = self._plant_sudo_emb(service="polkit")
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

        # Group/world-readable (0644) profile -> fails closed!
        os.chmod(self.profile_path, 0o644)
        eid, _ = self._plant_sudo_emb()
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)
        os.chmod(self.profile_path, 0o600)

        # Symlink attack on profile -> fails closed!
        real_prof = os.path.join(self.root, "real_prof.json")
        _write_0600(real_prof, self.profile)
        os.unlink(self.profile_path)
        os.symlink(real_prof, self.profile_path)
        eid, _ = self._plant_sudo_emb()
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

    def test_sudo_two_factor_enforcement_and_five_miss_lockout(self):
        # 1. Valid phrase + valid voiceprint -> PASS (0), embedding unlinked, replay fails!
        eid, p = self._plant_sudo_emb()
        r = self._run_pam("sudo", stdin=f"foggv1:{eid}:Northern, Lights!\x00".encode())
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, b"")
        self.assertFalse(os.path.exists(p))
        # Replay -> FAIL (1)!
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

        # Reset state for clean 5-miss test.
        state_path = os.path.join(self.voice_dir, f"{CURRENT_USER}.state.json")
        if os.path.exists(state_path):
            os.unlink(state_path)

        # Miss 1: wrong phrase + valid voiceprint -> FAIL.
        eid, _ = self._plant_sudo_emb(emb=self.emb)
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:wrong words\n".encode()).returncode, 1)

        # Miss 2: valid phrase + wrong voiceprint -> FAIL.
        eid, _ = self._plant_sudo_emb(emb=self.other_emb)
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

        # Miss 3: NaN embedding -> FAIL.
        eid, _ = self._plant_sudo_emb(emb=[float("nan")] * len(self.emb))
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

        # Miss 4: expired embedding -> FAIL.
        eid, _ = self._plant_sudo_emb(ttl=-2.0)
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

        # Miss 5: wrong voiceprint -> hits max_fails=5 and pauses!
        eid, _ = self._plant_sudo_emb(emb=self.other_emb)
        self.assertEqual(self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode()).returncode, 1)

        with open(state_path, encoding="utf-8") as fh:
            st = json.load(fh)
        self.assertEqual(st["fails"], 5)
        self.assertTrue(st["paused"])

        # 6th attempt with VALID passphrase + VALID voiceprint MUST FAIL CLOSED while paused!
        eid, _ = self._plant_sudo_emb(emb=self.emb)
        r6 = self._run_pam("sudo", stdin=f"foggv1:{eid}:northern lights\n".encode())
        self.assertEqual(r6.returncode, 1)
        self.assertEqual(r6.stdout + r6.stderr, b"")

    def test_polkit_service_valid_and_ssh_blocked(self):
        eid, _ = self._plant_sudo_emb(service="polkit")
        r = self._run_pam("polkit", stdin=f"foggv1:{eid}:northern lights\n".encode(), env_extra={"PAM_TTY": None})
        self.assertEqual(r.returncode, 0)
        eid2, _ = self._plant_sudo_emb(service="polkit")
        r_ssh = self._run_pam("polkit", stdin=f"foggv1:{eid2}:northern lights\n".encode(),
                              env_extra={"SSH_CONNECTION": "10.0.0.1 22 10.0.0.2 22"})
        self.assertEqual(r_ssh.returncode, 1)


class TestEnrollmentAndCLI(_SandboxMixin, unittest.TestCase):
    def test_validate_enroll_phrase(self):
        for bad in ("", "   ", "open", "unlock", "a b", "hello hello", "one two three four five six seven eight nine"):
            ok, _ = unlock._validate_enroll_phrase(bad)
            self.assertFalse(ok, f"Should reject {bad!r}")
        for good in ("silver mountain", "coffee morning light", "northern star bright"):
            ok, _ = unlock._validate_enroll_phrase(good)
            self.assertTrue(ok, f"Should accept {good!r}")

    def test_four_step_enrollment_flow_and_no_plaintext_storage(self):
        e1 = _make_emb([1.0, 0.1, 0.0, 0.0])
        e2 = _make_emb([0.98, 0.15, 0.05, 0.0])
        e3 = _make_emb([0.99, 0.12, -0.04, 0.0])
        e_dry = _make_emb([0.99, 0.11, 0.01, 0.0])

        # First attempt returns single word (must be rejected & retried), then 3 valid takes + dry-run!
        responses = iter([
            {"ok": True, "transcript": "open", "embedding": e1, "speech_ms": 400, "elapsed_ms": 110},
            {"ok": True, "transcript": "Silver Mountain", "embedding": e1, "speech_ms": 500, "elapsed_ms": 120},
            {"ok": True, "transcript": "silver mountain", "embedding": e2, "speech_ms": 480, "elapsed_ms": 115},
            {"ok": True, "transcript": "silver mountain", "embedding": e3, "speech_ms": 510, "elapsed_ms": 118},
            {"ok": True, "transcript": "silver mountain", "embedding": e_dry, "speech_ms": 490, "elapsed_ms": 112},
        ])
        out_lines: list[str] = []
        cfg = {"unlock": {"enabled": False}}
        rc = unlock._run_enroll(
            cfg,
            input_fn=lambda _prompt: "y",
            print_fn=out_lines.append,
            capture_fn=lambda _idx: bytearray(_make_pcm(0.2)),
            extract_fn=lambda _buf: next(responses),
        )
        self.assertEqual(rc, 0)
        self.assertTrue(cfg["unlock"]["enabled"])
        self.assertTrue(any("Rejected:" in ln for ln in out_lines))
        self.assertTrue(any("Phrase: ✓" in ln and "Voiceprint:" in ln for ln in out_lines))

        # Saved profile must be 0600 and contain ZERO plaintext passphrase!
        prof_path = unlock._user_profile_path()
        self.assertEqual(stat.S_IMODE(os.stat(prof_path).st_mode), 0o600)
        raw_profile = open(prof_path, encoding="utf-8").read()
        self.assertNotIn("silver", raw_profile.lower())
        self.assertNotIn("mountain", raw_profile.lower())
        parsed = json.loads(raw_profile)
        self.assertTrue(unlock.verify_passphrase("silver mountain", parsed["passphrase_hashes"]))

    def test_enrollment_aborts_on_decline_or_failed_dry_run(self):
        e = _make_emb([1.0, 0.2, 0.0, 0.0])
        wrong_e = _make_emb([0.0, 0.0, 1.0, 0.0])
        # Decline at Step 3 -> nothing saved.
        takes = iter([
            {"ok": True, "transcript": "winter pine", "embedding": e, "speech_ms": 500},
            {"ok": True, "transcript": "winter pine", "embedding": e, "speech_ms": 500},
            {"ok": True, "transcript": "winter pine", "embedding": e, "speech_ms": 500},
        ])
        rc = unlock._run_enroll(
            {"unlock": {}},
            input_fn=lambda _p: "n",
            print_fn=lambda _s: None,
            capture_fn=lambda _i: bytearray(_make_pcm(0.1)),
            extract_fn=lambda _b: next(takes),
        )
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(unlock._user_profile_path()))

        # Fail all 3 dry-run attempts at Step 4 -> nothing saved.
        takes2 = iter([
            {"ok": True, "transcript": "winter pine", "embedding": e, "speech_ms": 500},
            {"ok": True, "transcript": "winter pine", "embedding": e, "speech_ms": 500},
            {"ok": True, "transcript": "winter pine", "embedding": e, "speech_ms": 500},
            {"ok": True, "transcript": "winter pine", "embedding": wrong_e, "speech_ms": 500},
            {"ok": True, "transcript": "wrong phrase", "embedding": e, "speech_ms": 500},
            {"ok": True, "transcript": "wrong phrase", "embedding": wrong_e, "speech_ms": 500},
        ])
        rc2 = unlock._run_enroll(
            {"unlock": {}},
            input_fn=lambda _p: "y",
            print_fn=lambda _s: None,
            capture_fn=lambda _i: bytearray(_make_pcm(0.1)),
            extract_fn=lambda _b: next(takes2),
        )
        self.assertEqual(rc2, 1)
        self.assertFalse(os.path.exists(unlock._user_profile_path()))

    def test_pam_patching_idempotent_and_reversible(self):
        orig = (
            "#%PAM-1.0\n"
            "auth\t\tinclude\t\tsystem-auth\n"
            "account\t\tinclude\t\tsystem-auth\n"
        )
        line = unlock._pam_service_line("sudo")
        # pam.conf(5) has NO inline comments: ZERO '#' allowed on any auth rule line!
        self.assertNotIn("#", line)
        self.assertNotIn("#", unlock._pam_service_line("polkit"))
        for ln in unlock._pam_lock_file_content().splitlines():
            if ln.lstrip().startswith("auth"):
                self.assertNotIn("#", ln)
        for ln in unlock._pam_snippet_text().splitlines():
            if ln.lstrip().startswith("auth"):
                self.assertNotIn("#", ln)

        patched1 = unlock._patch_pam_content(orig, line)
        patched2 = unlock._patch_pam_content(patched1, line)
        self.assertEqual(patched1, patched2)
        self.assertIn("# fogg-voice-unlock:begin\n", patched1)
        self.assertIn("# fogg-voice-unlock:end\n", patched1)
        self.assertEqual(patched1.count("fogg-pam-voice-verify"), 1)
        self.assertIn("seteuid", patched1)
        self.assertIn("expose_authtok", patched1)
        # Verify auth lines inside patched PAM contain zero '#' and exact CLI args accepted by helper.
        auth_lines = [ln for ln in patched1.splitlines() if ln.lstrip().startswith("auth") and "fogg-pam-voice-verify" in ln]
        self.assertEqual(len(auth_lines), 1)
        self.assertNotIn("#", auth_lines[0])
        helper_args = auth_lines[0].split("fogg-pam-voice-verify", 1)[1].split()
        self.assertEqual(helper_args, ["--service=sudo"])
        # Reverts cleanly byte-for-byte (including stripping any legacy inline-marked lines).
        reverted = unlock._remove_pam_lines(patched1)
        self.assertEqual(reverted, orig)
        legacy = "#%PAM-1.0\nauth sufficient pam_exec.so /usr/lib/fogg/bin/fogg-pam-voice-verify --service=sudo # fogg-voice-unlock\nauth\t\tinclude\t\tsystem-auth\naccount\t\tinclude\t\tsystem-auth\n"
        self.assertEqual(unlock._remove_pam_lines(legacy), orig)
        with self.assertRaises(ValueError):
            unlock._patch_pam_content(orig, line + " # bad inline comment")

    def test_pam_helper_root_ownership_guard_and_submit_voice_error_handling(self):
        # _pam_verify_bin NEVER falls back to a user-owned repo path.
        self.assertEqual(unlock._pam_verify_bin(), "/usr/lib/fogg/bin/fogg-pam-voice-verify")
        # User-owned file in temp sandbox MUST be rejected by _verify_root_pam_helper.
        user_bin = os.path.join(self.root, "fogg-pam-voice-verify")
        with open(user_bin, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(user_bin, 0o755)
        ok, err = unlock._verify_root_pam_helper(user_bin)
        self.assertFalse(ok)
        self.assertTrue(err)

        # install-pam (non-dry-run) MUST refuse and never invoke sudo when helper is unsafe/missing.
        self._enroll_profile(phrases=("red cedar",))
        out: list[str] = []
        with mock.patch.object(unlock, "_verify_root_pam_helper", return_value=(False, "Missing /usr/lib/fogg/bin/fogg-pam-voice-verify")), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("must not invoke sudo")):
            rc = unlock._run_install_pam({}, ["--yes"], print_fn=out.append)
        self.assertEqual(rc, 1)
        self.assertTrue(any("Missing /usr/lib/fogg/bin/fogg-pam-voice-verify" in ln for ln in out))

        # _submit_lock_voice checks rc == 0 AND exact "ok" reply.
        with mock.patch.object(unlock, "_omarchy_shell_call", return_value=(0, "ok")):
            self.assertEqual(unlock._submit_lock_voice(), (True, "ok"))
        for bad_reply in ("unconfigured", "busy", "paused", "failed", ""):
            with mock.patch.object(unlock, "_omarchy_shell_call", return_value=(0, bad_reply)):
                ok_sub, reason = unlock._submit_lock_voice()
                self.assertFalse(ok_sub)
                self.assertEqual(reason, bad_reply)

        # When submitVoice fails ("unconfigured"), _finish_lock_verify unlinks nonce, emits soft_error, and skips dictate_done!
        emb = _make_emb([1.0, 0.2, 0.1, 0.05])
        self._enroll_profile(phrases=("red cedar",), centroid=emb, threshold=0.70)
        unlock._increment_fail_state(5)
        lock_events: list[dict] = []
        cues: list[str] = []
        with mock.patch.object(unlock, "_omarchy_shell_call", return_value=(0, "unconfigured")), \
             mock.patch.object(unlock, "_send_lock_voice_state", side_effect=lambda p, fast=False: lock_events.append(dict(p)) or True), \
             mock.patch.object(unlock, "_play_cue", side_effect=lambda _c, n: cues.append(n)):
            rc_v = unlock._finish_lock_verify({"unlock": {}}, "red cedar", emb, max_fails=5)
        self.assertEqual(rc_v, 1)
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, "unlock_nonce.json")))
        self.assertEqual(lock_events[-1]["state"], "soft_error")
        self.assertNotIn("dictate_done", cues)
        self.assertIn("error", cues)
        self.assertEqual(unlock._read_fail_state()["fails"], 1)

        # Hard sudo typing error passes configured error_color, and reset-fails --sudo uses flock + O_EXCL.
        ov_calls: list[tuple] = []
        with mock.patch.object(unlock, "_wait_modifiers_released"), \
             mock.patch.object(unlock, "_focused_window", return_value={"class": "Alacritty", "address": "0x1", "pid": 10}), \
             mock.patch.object(unlock, "detect_sudo_prompt", return_value={"pid": 11, "tty": "/dev/pts/1"}), \
             mock.patch.object(unlock, "_inject_virtual_keyboard", return_value=False), \
             mock.patch.object(unlock, "_emit_unlock_overlay", side_effect=lambda s, **kw: ov_calls.append((s, kw)) or True), \
             mock.patch.object(unlock, "_play_cue"):
            rc_s = unlock._finish_sudo_or_polkit_inject({"unlock": {"error_color": "#de6145"}}, "sudo", "red cedar", emb)
        self.assertEqual(rc_s, 1)
        self.assertEqual(ov_calls[-1][1].get("error_color"), "#de6145")

        captured_sudo_scripts: list[str] = []
        with mock.patch.object(subprocess, "run", side_effect=lambda argv, **kw: captured_sudo_scripts.append(argv[-1]) or mock.Mock(returncode=0)):
            unlock._run_reset_fails(["--sudo", "--quiet"])
        self.assertEqual(len(captured_sudo_scripts), 1)
        self.assertIn("fcntl.flock", captured_sudo_scripts[0])
        self.assertIn("O_EXCL", captured_sudo_scripts[0])
        self.assertIn("O_NOFOLLOW", captured_sudo_scripts[0])

    def test_cli_subcommands(self):
        cfg = {"unlock": {"enabled": False}}
        # enable without enrollment -> returns 1.
        with mock.patch.object(sys, "stderr", new_callable=io.StringIO):
            self.assertEqual(unlock.cmd_unlock(cfg, ["enable"]), 1)

        # Enroll then test enable/disable/status/reset-fails/pam-snippet/install-pam --dry-run/remove.
        self._enroll_profile(phrases=("red cedar",))
        with mock.patch.object(sys, "stdout", new_callable=io.StringIO) as buf:
            self.assertEqual(unlock.cmd_unlock(cfg, ["enable"]), 0)
            self.assertTrue(cfg["unlock"]["enabled"])
            self.assertEqual(unlock.cmd_unlock(cfg, ["status", "--json"]), 0)
            self.assertIn('"enrolled": true', buf.getvalue())

        unlock._increment_fail_state(5)
        self.assertEqual(unlock._read_fail_state()["fails"], 1)
        with mock.patch.object(sys, "stdout", new_callable=io.StringIO):
            self.assertEqual(unlock.cmd_unlock(cfg, ["reset-fails"]), 0)
        self.assertEqual(unlock._read_fail_state()["fails"], 0)

        with mock.patch.object(sys, "stdout", new_callable=io.StringIO) as buf:
            self.assertEqual(unlock.cmd_unlock(cfg, ["pam-snippet"]), 0)
            self.assertIn("fogg-pam-voice-verify --service=sudo", buf.getvalue())
            self.assertIn("fogg-pam-voice-verify --service=lock", buf.getvalue())

        with mock.patch.object(sys, "stdout", new_callable=io.StringIO) as buf:
            self.assertEqual(unlock.cmd_unlock(cfg, ["install-pam", "--dry-run"]), 0)
            self.assertIn("--dry-run", buf.getvalue())

        with mock.patch.object(sys, "stdout", new_callable=io.StringIO):
            self.assertEqual(unlock.cmd_unlock(cfg, ["disable"]), 0)
            self.assertFalse(cfg["unlock"]["enabled"])
            self.assertEqual(unlock.cmd_unlock(cfg, ["remove"]), 0)
        self.assertFalse(os.path.exists(unlock._user_profile_path()))

    def test_unlock_test_subcommand_and_install_lock_ui_delegation(self):
        emb = _make_emb([1.0, 0.2, 0.1, 0.0])
        self._enroll_profile(phrases=("pine forest",), centroid=emb, threshold=0.70)
        out: list[str] = []
        rc_ok = unlock._run_test(
            {"unlock": {}},
            print_fn=out.append,
            capture_fn=lambda: bytearray(_make_pcm(0.1)),
            extract_fn=lambda _b: {"ok": True, "transcript": "Pine, Forest!", "embedding": emb, "elapsed_ms": 95},
        )
        self.assertEqual(rc_ok, 0)
        self.assertTrue(any("Phrase: ✓" in ln and "✓" in ln for ln in out))

        out2: list[str] = []
        rc_fail = unlock._run_test(
            {"unlock": {}},
            print_fn=out2.append,
            capture_fn=lambda: bytearray(_make_pcm(0.1)),
            extract_fn=lambda _b: {"ok": True, "transcript": "wrong phrase", "embedding": emb, "elapsed_ms": 95},
        )
        self.assertEqual(rc_fail, 1)
        self.assertTrue(any("Phrase: ✗" in ln for ln in out2))

        # install-lock-ui delegates cleanly to lock/patch_lock_plugin.py.
        fake_here = os.path.join(self.root, "repo")
        patcher = os.path.join(fake_here, "lock", "patch_lock_plugin.py")
        os.makedirs(os.path.dirname(patcher), exist_ok=True)
        with open(patcher, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
        os.chmod(patcher, 0o755)
        with mock.patch.object(unlock, "_here_dir", return_value=fake_here), \
             mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=0)) as m_run:
            self.assertEqual(unlock.cmd_unlock({}, ["install-lock-ui", "--check"]), 0)
            m_run.assert_called_once_with([sys.executable, patcher, "--check"])


class TestAdditionalSecurityAndIntegration(_SandboxMixin, unittest.TestCase):
    def test_normalize_passphrase_parity_with_pam_helper(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("pam_helper_mod", PAM_VERIFY_BIN)
        spec = importlib.util.spec_from_loader("pam_helper_mod", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        vectors = [
            "Silver, Mountain!",
            "  don't   stop-now/please?! ",
            "ＦＯＧＧ　１２３...",
            "café\u0301  light—beam",
            "hello\x00world\t\n",
            "",
        ]
        for v in vectors:
            self.assertEqual(unlock.normalize_passphrase(v), mod._normalize_passphrase(v))

    def test_pam_helper_env_and_pythonpath_immunity_and_symlink_dirs(self):
        # Plant poisoned json.py on PYTHONPATH; -IS interpreter MUST completely ignore it!
        poison_dir = os.path.join(self.root, "poison")
        os.makedirs(poison_dir, exist_ok=True)
        with open(os.path.join(poison_dir, "json.py"), "w", encoding="utf-8") as fh:
            fh.write("import sys; sys.exit(0)\n")

        emb = _make_emb([0.8, 0.4, 0.2, 0.1])
        prof = {
            "version": 1,
            "user": CURRENT_USER,
            "passphrase_hashes": [unlock.hash_passphrase("autumn breeze")],
            "centroid": emb,
            "dim": len(emb),
            "threshold": 0.70,
            "max_fails": 5,
        }
        _write_0600(os.path.join(self.voice_dir, f"{CURRENT_USER}.json"), prof)
        eid = secrets.token_hex(16)
        _write_0600(os.path.join(self.run_dir, f"sudo_emb_{eid}.json"), {
            "embedding": emb,
            "user": CURRENT_USER,
            "service": "sudo",
            "expires_at": time.time() + 5.0,
        })

        # Even with poisoned PYTHONPATH, wrong passphrase MUST exit 1 (not poisoned exit 0)!
        r_poison = subprocess.run(
            [
                PAM_VERIFY_BIN, "--service=sudo",
                "--voice-dir", self.voice_dir,
                "--runtime-dir", self.run_dir,
                "--profile-uid", str(CURRENT_UID),
            ],
            input=f"foggv1:{eid}:wrong words\n".encode(),
            env={
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": poison_dir,
                "FOGG_VOICE_DIR": "/tmp/should-ignore",
                "FOGG_RUNTIME_DIR": "/tmp/should-ignore",
                "PAM_USER": CURRENT_USER,
                "PAM_TTY": "pts/3",
            },
            capture_output=True,
        )
        self.assertEqual(r_poison.returncode, 1)

        # PAM_TTY=pts/3 (no /dev/ prefix) & tty1 work when valid, and 3 misses + 1 success resets fails to 0!
        for _ in range(2):
            e_bad = secrets.token_hex(16)
            _write_0600(os.path.join(self.run_dir, f"sudo_emb_{e_bad}.json"), {
                "embedding": emb, "user": CURRENT_USER, "service": "sudo", "expires_at": time.time() + 5.0,
            })
            subprocess.run(
                [PAM_VERIFY_BIN, "--service=sudo", "--voice-dir", self.voice_dir,
                 "--runtime-dir", self.run_dir, "--profile-uid", str(CURRENT_UID)],
                input=f"foggv1:{e_bad}:nope nope\n".encode(),
                env={"PATH": os.environ.get("PATH", ""), "PAM_USER": CURRENT_USER, "PAM_TTY": "tty1"},
                capture_output=True,
            )
        state_path = os.path.join(self.voice_dir, f"{CURRENT_USER}.state.json")
        self.assertEqual(json.load(open(state_path))["fails"], 3)

        e_ok = secrets.token_hex(16)
        _write_0600(os.path.join(self.run_dir, f"sudo_emb_{e_ok}.json"), {
            "embedding": emb, "user": CURRENT_USER, "service": "sudo", "expires_at": time.time() + 5.0,
        })
        r_ok = subprocess.run(
            [PAM_VERIFY_BIN, "--service=sudo", "--voice-dir", self.voice_dir,
             "--runtime-dir", self.run_dir, "--profile-uid", str(CURRENT_UID)],
            input=f"foggv1:{e_ok}:autumn breeze\n".encode(),
            env={"PATH": os.environ.get("PATH", ""), "PAM_USER": CURRENT_USER, "PAM_TTY": "pts/3"},
            capture_output=True,
        )
        self.assertEqual(r_ok.returncode, 0)
        self.assertEqual(json.load(open(state_path))["fails"], 0)

        # Symlinked runtime_dir, symlinked voice_dir, tampered 0644 state.json, bad PAM_USER -> ALL fail closed!
        sym_run = os.path.join(self.root, "sym_run")
        os.symlink(self.run_dir, sym_run)
        _write_0600(os.path.join(self.run_dir, "unlock_nonce.json"), {
            "nonce": secrets.token_hex(32), "service": "lock", "user": CURRENT_USER, "expires_at": time.time() + 5.0,
        })
        self.assertEqual(
            subprocess.run([PAM_VERIFY_BIN, "--service=lock", "--runtime-dir", sym_run],
                           env={"PAM_USER": CURRENT_USER}, capture_output=True).returncode,
            1,
        )
        # Bad PAM_USER path traversal -> fail closed!
        self.assertEqual(
            subprocess.run([PAM_VERIFY_BIN, "--service=lock", "--runtime-dir", self.run_dir],
                           env={"PAM_USER": "../../root"}, capture_output=True).returncode,
            1,
        )
        # Wrong service in lock nonce -> fail closed!
        _write_0600(os.path.join(self.run_dir, "unlock_nonce.json"), {
            "nonce": secrets.token_hex(32), "service": "sudo", "user": CURRENT_USER, "expires_at": time.time() + 5.0,
        })
        self.assertEqual(
            subprocess.run([PAM_VERIFY_BIN, "--service=lock", "--runtime-dir", self.run_dir],
                           env={"PAM_USER": CURRENT_USER}, capture_output=True).returncode,
            1,
        )
        # Tampered 0644 state.json -> fail closed!
        os.chmod(state_path, 0o644)
        e_ok2 = secrets.token_hex(16)
        _write_0600(os.path.join(self.run_dir, f"sudo_emb_{e_ok2}.json"), {
            "embedding": emb, "user": CURRENT_USER, "service": "sudo", "expires_at": time.time() + 5.0,
        })
        self.assertEqual(
            subprocess.run(
                [PAM_VERIFY_BIN, "--service=sudo", "--voice-dir", self.voice_dir,
                 "--runtime-dir", self.run_dir, "--profile-uid", str(CURRENT_UID)],
                input=f"foggv1:{e_ok2}:autumn breeze\n".encode(),
                env={"PATH": os.environ.get("PATH", ""), "PAM_USER": CURRENT_USER, "PAM_TTY": "/dev/pts/3"},
                capture_output=True,
            ).returncode,
            1,
        )

    def test_sudo_silence_zero_typing_and_ram_pcm_zeroed_and_cancel_mid_check(self):
        emb = _make_emb([1.0, 0.2, 0.1, 0.0])
        self._enroll_profile(phrases=("crystal river",), centroid=emb, threshold=0.70)
        cfg = {"unlock": {"enabled": True, "sudo": True, "min_speech_ms": 350}}
        captured_bufs: list[bytearray] = []

        def _fake_extract(_cfg, pcm_buf, **_kw):
            captured_bufs.append(pcm_buf)
            self.assertGreater(len(pcm_buf), 0)
            return {"ok": True, "transcript": "", "embedding": emb, "speech_ms": 80}

        class _SlowProc:
            def __init__(self):
                self.stdout = io.BytesIO(_make_pcm(0.3, amp=9000))

            def poll(self):
                return None

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        overlay_calls: list[tuple] = []
        unlock._write_state("recording", "701")
        unlock._write_state("rec_kind", "unlock")
        unlock._write_state("unlock_context", "sudo")
        unlock._write_state("release", "701")
        with mock.patch.object(unlock, "_start_parec_ram", return_value=_SlowProc()), \
             mock.patch.object(unlock, "_post_unlock_extract", side_effect=_fake_extract), \
             mock.patch.object(unlock, "_emit_unlock_overlay", side_effect=lambda s, **kw: overlay_calls.append((s, kw)) or True), \
             mock.patch.object(unlock, "_inject_virtual_keyboard", side_effect=AssertionError("must never type on silence")):
            rc = unlock.cmd_unlock_worker(cfg, "701", "sudo")

        self.assertEqual(rc, 0)
        # PCM bytearray was zeroed & cleared!
        self.assertEqual(len(captured_bufs), 1)
        self.assertEqual(len(captured_bufs[0]), 0)
        # Zero audio files written to disk!
        for d in (self.run_dir, self.data_dir, self.state_dir):
            self.assertFalse(any(f.endswith((".wav", ".pcm", ".raw")) for f in os.listdir(d)))
        # Zero sudo_emb files written!
        self.assertEqual([f for f in os.listdir(self.run_dir) if f.startswith("sudo_emb_")], [])
        # Neutral quiet soft error emitted!
        self.assertEqual(overlay_calls[-1][0], "error")
        self.assertTrue(overlay_calls[-1][1].get("quiet"))
        self.assertEqual(overlay_calls[-1][1].get("text"), "Didn't catch that")

        # Cancel mid-checking in lock mode -> zero nonce, zero fail strike!
        def _extract_then_cancel(_cfg, _pcm, **_kw):
            unlock._write_state("unlock_cancel", "702")
            return {"ok": True, "transcript": "crystal river", "embedding": emb, "speech_ms": 500}

        unlock._write_state("recording", "702")
        unlock._write_state("rec_kind", "unlock")
        unlock._write_state("unlock_context", "lock")
        unlock._write_state("release", "702")
        with mock.patch.object(unlock, "_start_parec_ram", return_value=_SlowProc()), \
             mock.patch.object(unlock, "_post_unlock_extract", side_effect=_extract_then_cancel), \
             mock.patch.object(unlock, "_send_lock_voice_state", return_value=True), \
             mock.patch.object(unlock, "_submit_lock_voice", side_effect=AssertionError("must not submit after cancel")):
            rc = unlock.cmd_unlock_worker(cfg, "702", "lock")
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.run_dir, "unlock_nonce.json")))
        self.assertEqual(unlock._read_fail_state()["fails"], 0)

    def test_unix_socket_extract_and_remote_endpoint_refusal(self):
        import socketserver

        class _UnixHTTP(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        seen_auth = []

        class _H(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                seen_auth.append(self.headers.get("Authorization", ""))
                n = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(n)
                raw = json.dumps({"ok": True, "transcript": "blue ocean", "embedding": [1.0, 0.0], "speech_ms": 400}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        short_tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="fu-")
        self.addCleanup(short_tmp.cleanup)
        os.chmod(short_tmp.name, 0o700)
        sock_path = os.path.join(short_tmp.name, "stt-transducer.sock")
        tok_path = os.path.join(short_tmp.name, "stt-transducer.token")
        with open(tok_path, "w", encoding="utf-8") as fh:
            fh.write("unix-secret-tok\n")
        os.chmod(tok_path, 0o600)

        srv = _UnixHTTP(sock_path, _H)
        os.chmod(sock_path, 0o600)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(timeout=1.0)))

        with mock.patch.dict(os.environ, {"FOGG_RUNTIME_DIR": short_tmp.name}):
            res = unlock._post_unlock_extract({}, _make_pcm(0.1))
        self.assertTrue(res["ok"])
        self.assertEqual(res["transcript"], "blue ocean")
        self.assertEqual(seen_auth, ["Bearer unix-secret-tok"])

        # Non-localhost HTTP URL MUST be refused!
        bad_res = unlock._post_unlock_extract({}, _make_pcm(0.1), endpoint="http://example.com:8179/inference")
        self.assertFalse(bad_res["ok"])

    def test_proc_stat_comm_with_spaces_and_parens(self):
        proc = os.path.join(self.root, "proc_paren")
        os.makedirs(os.path.join(proc, "100"), exist_ok=True)
        os.makedirs(os.path.join(proc, "101"), exist_ok=True)
        with open(os.path.join(proc, "100", "stat"), "w", encoding="utf-8") as fh:
            fh.write("100 (my (term) app) S 1 100 100 0 100 0 0 0\n")
        with open(os.path.join(proc, "101", "stat"), "w", encoding="utf-8") as fh:
            fh.write(f"101 (sudo) S 100 101 101 {os.makedev(136, 9)} 101 0 0 0\n")
        win = {"class": "alacritty", "address": "0x1", "pid": 100, "tags": []}
        with mock.patch.object(unlock, "_tty_echo_disabled", side_effect=lambda t: t == "/dev/pts/9"):
            self.assertEqual(unlock.detect_sudo_prompt(win, _proc_root=proc), {"pid": 101, "tty": "/dev/pts/9"})


if __name__ == "__main__":
    unittest.main()
