"""Local Voice Unlock & sudo/polkit Voice Auth engine for Fogg.

Provides two-factor local voice authentication (spoken passphrase scrypt hash +
speaker voiceprint cosine similarity) for:
  - Omarchy native lock screen (`context == "lock"`, single-use 5s nonce via PAM)
  - Terminal `sudo` prompts (`context == "sudo"`, foreground ECHO=0 detection +
    `foggv1:<id>:<phrase>` injection via Wayland virtual keyboard only)
  - Omarchy `polkit` prompts (`context == "polkit"`)

Security invariants:
  - Hold-to-talk ONLY (no tap-to-latch; taps < `tap_ms` cancel silently).
  - Audio captured strictly in RAM (never written to disk; zeroed immediately).
  - Passphrases NEVER stored in plaintext (stdlib scrypt hashes only).
  - Transcripts, passphrases, nonces, and embeddings NEVER logged or copied to clipboard.
"""

from __future__ import annotations

import array
from contextlib import contextmanager
import fcntl
import getpass
import hashlib
import hmac
import http.client
import json
import math
import os
import pwd
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import termios
import threading
import time
import unicodedata
import urllib.parse

UNLOCK_ERROR_COLOR = "#de6145"

_RATE = 16000
_SAMPLE_WIDTH = 2
_CHUNK_BYTES = 480 * _SAMPLE_WIDTH  # 30 ms at 16 kHz mono s16le
_NONCE_TTL_S = 5.0
_SUDO_EMB_TTL_S = 5.0
_SUDO_EMB_STALE_S = 10.0
_LEVEL_INTERVAL_S = 0.05  # ~20 Hz throttled level updates
_RELEASE_TAIL_S = 0.04    # small PipeWire drain tail so final syllable isn't clipped
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_PAM_MARKER = "# fogg-voice-unlock"
_PAM_BLOCK_BEGIN = "# fogg-voice-unlock:begin"
_PAM_BLOCK_END = "# fogg-voice-unlock:end"
_PAM_VERIFY_PROD_PATH = "/usr/lib/fogg/bin/fogg-pam-voice-verify"
_VOICE_VAR_DIR = "/var/lib/fogg-voice"
_SPEAKER_MODEL_NAME = "wespeaker_en_voxceleb_resnet34_LM.onnx"

_TERMINAL_CLASS_RE = re.compile(
    r"^(?:alacritty|kitty|com\.mitchellh\.ghostty|ghostty|foot|org\.codeberg\.dnkl\.foot|"
    r"wezterm|org\.wezfurlong\.wezterm|org\.omarchy\..*|tui\..*|konsole|"
    r"org\.gnome\.terminal|gnome-terminal|xterm|urxvt|st|tilix|terminator|rio)$"
)
_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_HEX_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")
_TTY_PATH_RE = re.compile(r"^/dev/(?:pts/[0-9]+|tty[0-9]+)$")

__all__ = [
    "UNLOCK_ERROR_COLOR",
    "unlock_settings",
    "normalize_passphrase",
    "hash_passphrase",
    "verify_passphrase",
    "l2_normalize",
    "cosine_similarity",
    "calibrate_voiceprint",
    "is_session_locked",
    "detect_sudo_prompt",
    "detect_polkit_prompt",
    "voice_auth_context",
    "cmd_unlock_down",
    "cmd_unlock_up",
    "cmd_unlock_cancel",
    "cmd_unlock_worker",
    "cmd_unlock",
]


# --------------------------------------------------------------- runtime bridge --

def _fogg_mod():
    """Return the loaded root `fogg` runtime module when available, else None."""
    if "_FOGG_CORE_DIR" in globals():
        return sys.modules.get(__name__)
    main_mod = sys.modules.get("__main__")
    if main_mod is not None and hasattr(main_mod, "_FOGG_CORE_DIR"):
        return main_mod
    fmod = sys.modules.get("fogg_mod")
    if fmod is not None and hasattr(fmod, "RUN"):
        return fmod
    return None


def _here_dir() -> str:
    fmod = _fogg_mod()
    if fmod is not None and getattr(fmod, "HERE", None):
        return str(fmod.HERE)
    return os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _run_dir() -> str:
    env_run = (os.environ.get("FOGG_RUNTIME_DIR") or "").strip()
    if env_run:
        return os.path.expanduser(env_run)
    fmod = _fogg_mod()
    if fmod is not None and getattr(fmod, "RUN", None):
        return str(fmod.RUN)
    base = (os.environ.get("XDG_RUNTIME_DIR") or "").strip() or f"/run/user/{os.getuid()}"
    return os.path.join(base, "fogg")


def _pam_handoff_dir() -> str:
    """Directory for PAM handoff files (`unlock_nonce.json`, `sudo_emb_<id>.json`).

    In production this is `$XDG_RUNTIME_DIR/fogg` (`/run/user/<uid>/fogg`) matching
    `bin/fogg-pam-voice-verify`. In sandboxed tests `FOGG_UNLOCK_RUNTIME_DIR` or
    `FOGG_RUNTIME_DIR` isolates it from the live user runtime directory.
    """
    for key in ("FOGG_UNLOCK_RUNTIME_DIR", "FOGG_RUNTIME_DIR"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return os.path.expanduser(val)
    base = (os.environ.get("XDG_RUNTIME_DIR") or "").strip() or f"/run/user/{os.getuid()}"
    return os.path.join(base, "fogg")


def _data_dir() -> str:
    env_val = (os.environ.get("FOGG_DATA_DIR") or "").strip()
    if env_val:
        return os.path.expanduser(env_val)
    fmod = _fogg_mod()
    if fmod is not None and getattr(fmod, "DATA_DIR", None):
        return str(fmod.DATA_DIR)
    base = (os.environ.get("XDG_DATA_HOME") or "").strip() or os.path.expanduser("~/.local/share")
    return os.path.join(base, "fogg")


def _state_dir() -> str:
    env_val = (os.environ.get("FOGG_STATE_DIR") or "").strip()
    if env_val:
        return os.path.expanduser(env_val)
    fmod = _fogg_mod()
    if fmod is not None and getattr(fmod, "STATE_DIR", None):
        return str(fmod.STATE_DIR)
    base = (os.environ.get("XDG_STATE_HOME") or "").strip() or os.path.expanduser("~/.local/state")
    return os.path.join(base, "fogg")


def _config_dir() -> str:
    env_val = (os.environ.get("FOGG_CONFIG_DIR") or "").strip()
    if env_val:
        return os.path.expanduser(env_val)
    fmod = _fogg_mod()
    if fmod is not None and getattr(fmod, "CONFIG_DIR", None):
        return str(fmod.CONFIG_DIR)
    base = (os.environ.get("XDG_CONFIG_HOME") or "").strip() or os.path.expanduser("~/.config")
    return os.path.join(base, "fogg")


def _default_stt_port() -> int:
    fmod = _fogg_mod()
    if fmod is not None and getattr(fmod, "DEFAULT_STT_PORT", None):
        try:
            return int(fmod.DEFAULT_STT_PORT)
        except (TypeError, ValueError):
            pass
    return 8179


def _current_username() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return getpass.getuser()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _state_path(name: str) -> str:
    return os.path.join(_run_dir(), name)


def _read_state(name: str) -> str:
    try:
        with open(_state_path(name), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _read_state_ms(name: str) -> int:
    try:
        return int(_read_state(name))
    except ValueError:
        return 0


def _write_state(name: str, value: object = "") -> None:
    _ensure_private_dir(_run_dir())
    with open(_state_path(name), "w", encoding="utf-8") as fh:
        fh.write(str(value))


def _remove_state(name: str) -> None:
    try:
        os.unlink(_state_path(name))
    except OSError:
        pass


@contextmanager
def _locked(name: str, wait: bool | float = True):
    _ensure_private_dir(_run_dir())
    fd = os.open(_state_path(name), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        patient = wait is True
        deadline = time.monotonic() + (0.0 if patient else float(wait))
        held = False
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if patient else fcntl.LOCK_NB))
                held = True
            except OSError:
                held = False
            if held or time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        yield held
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _ensure_private_dir(dir_path: str) -> None:
    os.makedirs(dir_path, mode=0o700, exist_ok=True)
    st = os.lstat(dir_path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise OSError(f"Refusing non-directory/symlink path: {dir_path}")
    if st.st_uid != os.geteuid():
        raise OSError(f"Refusing directory not owned by current user: {dir_path}")
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(dir_path, 0o700)


def _write_private_json_atomic(filepath: str, data: dict, *, mode: int = 0o600) -> None:
    abs_path = os.path.abspath(filepath)
    _ensure_private_dir(os.path.dirname(abs_path))
    tmp = f"{abs_path}.{os.getpid()}.{secrets.token_hex(6)}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, mode)
    try:
        os.fchmod(fd, mode)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, abs_path)


def _read_private_json_nofollow(filepath: str) -> dict | None:
    try:
        st = os.lstat(filepath)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    if st.st_uid != os.geteuid() or (st.st_mode & 0o077) != 0:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(filepath, flags)
    except OSError:
        return None
    fobj = None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_uid != os.geteuid() or (fst.st_mode & 0o077) != 0:
            return None
        fobj = os.fdopen(fd, "r", encoding="utf-8")
        data = json.load(fobj)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
    finally:
        if fobj is not None:
            try:
                fobj.close()
            except OSError:
                pass
        else:
            try:
                os.close(fd)
            except OSError:
                pass


def _focused_window() -> dict:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "focused_window", None)):
        try:
            win = fmod.focused_window()
            if isinstance(win, dict):
                return win
        except Exception:
            pass
    return {"class": "", "title": "", "address": "", "xwayland": False, "tags": [], "pid": 0}


def _keys_tap_ms(cfg) -> int:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "keys_settings", None)):
        try:
            return int(fmod.keys_settings(cfg).get("tap_ms", 250))
        except Exception:
            pass
    k = cfg.get("keys", {}) if isinstance(cfg, dict) else {}
    try:
        return max(50, min(2000, int(k.get("tap_ms", 250))))
    except (TypeError, ValueError):
        return 250


def _style_of(cfg) -> dict | None:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "style_of", None)):
        try:
            return fmod.style_of(cfg)
        except Exception:
            pass
    return None


def _mic_health() -> dict:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "mic_health", None)):
        try:
            res = fmod.mic_health()
            if isinstance(res, dict):
                return res
        except Exception:
            pass
    try:
        r = subprocess.run(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True, text=True, timeout=1.5,
        )
        out = (r.stdout or "").strip()
        if "MUTED" in out:
            return {"state": "muted", "detail": "Mic is muted"}
        if r.returncode == 0 and out:
            return {"state": "ok", "detail": ""}
    except (OSError, subprocess.SubprocessError):
        pass
    return {"state": "ok", "detail": ""}


def _best_mic_device(cfg=None) -> str:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "best_mic_device", None)):
        try:
            return str(fmod.best_mic_device(cfg) or "")
        except Exception:
            pass
    return ""


def _play_cue(cfg, name: str) -> None:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "cue", None)):
        try:
            fmod.cue(cfg, name)
        except Exception:
            pass


def _emit_unlock_overlay(state: str, *, spark=None, wait: bool = True, **fields) -> bool:
    """Emit a Spark overlay update in silent `mode="unlock"` (never leaks transcripts)."""
    # Strip any accidental text fields that could carry spoken words.
    safe = {
        k: v for k, v in fields.items()
        if v is not None and k not in ("partial", "heard", "full_text", "transcript", "passphrase", "nonce")
    }
    safe["mode"] = "unlock"
    if spark is not None:
        try:
            if spark.send({"state": state, **safe}):
                return True
        except Exception:
            pass
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "overlay", None)):
        try:
            if fmod.overlay(state, wait=wait, **safe):
                return True
            if state == "listening" and callable(getattr(fmod, "overlay_start", None)):
                if fmod.overlay_start():
                    return bool(fmod.overlay(state, wait=wait, **safe))
        except Exception:
            return False
    sock_path = os.path.join(_run_dir(), "overlay.sock")
    s = None
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.3)
        s.connect(sock_path)
        s.sendall((json.dumps({"state": state, **safe, "close": True}) + "\n").encode("utf-8"))
        if wait:
            try:
                s.recv(1)
            except OSError:
                pass
        return True
    except OSError:
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except OSError:
                pass


def _make_spark():
    fmod = _fogg_mod()
    if fmod is not None and hasattr(fmod, "Spark"):
        try:
            return fmod.Spark()
        except Exception:
            pass

    class _MiniSpark:
        def __init__(self):
            self._sock = None

        def send(self, msg: dict) -> bool:
            safe = {
                k: v for k, v in msg.items()
                if k not in ("partial", "heard", "full_text", "transcript", "passphrase", "nonce")
            }
            payload = (json.dumps(safe) + "\n").encode("utf-8")
            sock_path = os.path.join(_run_dir(), "overlay.sock")
            for _ in (1, 2):
                try:
                    if self._sock is None:
                        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        self._sock.settimeout(0.3)
                        self._sock.connect(sock_path)
                    self._sock.sendall(payload)
                    return True
                except OSError:
                    self.close()
            return False

        def close(self) -> None:
            sock, self._sock = self._sock, None
            if sock is not None:
                try:
                    sock.sendall(b'{"state":"ping","close":true}\n')
                    sock.recv(1)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass

    return _MiniSpark()


def _spawn_detached(argv: list[str]):
    return subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _update_user_config(updates: dict) -> None:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "update_config", None)):
        fmod.update_config(updates)
        return
    # Minimal standalone fallback for tests without root `fogg` loaded.
    cfg_path = (os.environ.get("FOGG_CONFIG") or "").strip() or os.path.join(_config_dir(), "config.toml")
    os.makedirs(os.path.dirname(os.path.abspath(cfg_path)), exist_ok=True)
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    lines = text.splitlines(keepends=True)
    for (section, key), val in updates.items():
        if isinstance(val, bool):
            fmt = "true" if val else "false"
        elif isinstance(val, (int, float)):
            fmt = str(val)
        else:
            fmt = json.dumps(str(val))
        sec_hdr = f"[{section}]"
        in_sec = False
        sec_idx = -1
        replaced = False
        for idx, raw in enumerate(lines):
            s = raw.strip()
            if s.startswith("[") and s.endswith("]"):
                in_sec = (s == sec_hdr)
                if in_sec:
                    sec_idx = idx
                continue
            if in_sec and re.match(rf"^\s*{re.escape(key)}\s*=", raw):
                lines[idx] = f"{key} = {fmt}\n"
                replaced = True
                break
        if not replaced:
            if sec_idx >= 0:
                lines.insert(sec_idx + 1, f"{key} = {fmt}\n")
            else:
                if lines and not lines[-1].endswith("\n"):
                    lines[-1] += "\n"
                if lines and lines[-1].strip():
                    lines.append("\n")
                lines.append(f"{sec_hdr}\n{key} = {fmt}\n")
    tmp = f"{cfg_path}.{os.getpid()}.part"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("".join(lines))
    os.replace(tmp, cfg_path)


# --------------------------------------------------------------- settings & math --

def unlock_settings(cfg) -> dict:
    """Normalized `[unlock]` configuration."""
    u = cfg.get("unlock", {}) if isinstance(cfg, dict) else {}
    if not isinstance(u, dict):
        u = {}

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(u.get(key, default))))
        except (TypeError, ValueError):
            return default

    def _float(key, default, lo, hi):
        try:
            v = float(u.get(key, default))
            if not math.isfinite(v):
                return default
            return max(lo, min(hi, v))
        except (TypeError, ValueError):
            return default

    t_min = _float("threshold_min", 0.62, 0.30, 0.95)
    t_max = _float("threshold_max", 0.78, t_min, 0.98)
    color = str(u.get("error_color") or "").strip() or UNLOCK_ERROR_COLOR
    return {
        "enabled": bool(u.get("enabled", False)),
        "sudo": bool(u.get("sudo", True)),
        "polkit": bool(u.get("polkit", True)),
        "max_fails": _int("max_fails", 5, 1, 20),
        "min_speech_ms": _int("min_speech_ms", 350, 100, 5000),
        "max_hold_s": _float("max_hold_s", 8.0, 1.0, 30.0),
        "error_color": color,
        "threshold_min": t_min,
        "threshold_max": t_max,
    }


def normalize_passphrase(text: str) -> str:
    """Normalize a spoken passphrase (NFKC, lowercase, strip punctuation, collapse spaces)."""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    out: list[str] = []
    for ch in s:
        cat = unicodedata.category(ch)
        if ch in ("-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "/"):
            out.append(" ")
        elif cat.startswith("P") or cat.startswith("C"):
            continue
        elif cat.startswith("Z") or ch.isspace():
            out.append(" ")
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def hash_passphrase(normalized: str) -> dict:
    """Hash a normalized passphrase with stdlib scrypt (n=16384, r=8, p=1)."""
    norm = normalize_passphrase(normalized)
    if not norm:
        raise ValueError("Passphrase cannot be empty")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        norm.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=64 * 1024 * 1024,
        dklen=_SCRYPT_DKLEN,
    )
    return {
        "alg": "scrypt",
        "n": _SCRYPT_N,
        "r": _SCRYPT_R,
        "p": _SCRYPT_P,
        "dklen": _SCRYPT_DKLEN,
        "salt": salt.hex(),
        "hash": dk.hex(),
    }


def verify_passphrase(normalized: str, hashes: list[dict]) -> bool:
    """Verify a passphrase against stored scrypt hash dicts using constant-time comparison."""
    norm = normalize_passphrase(normalized)
    if not norm or not isinstance(hashes, list) or not hashes:
        return False
    raw = norm.encode("utf-8")
    matched = False
    for entry in hashes[:8]:
        if not isinstance(entry, dict):
            continue
        if entry.get("alg", "scrypt") != "scrypt":
            continue
        try:
            n = int(entry.get("n", _SCRYPT_N))
            r = int(entry.get("r", _SCRYPT_R))
            p = int(entry.get("p", _SCRYPT_P))
            dklen = int(entry.get("dklen", _SCRYPT_DKLEN))
            if n < 1024 or n > 131072 or (n & (n - 1)) != 0:
                continue
            if not (1 <= r <= 32 and 1 <= p <= 16 and 16 <= dklen <= 64):
                continue
            salt = bytes.fromhex(str(entry.get("salt") or ""))
            expected = bytes.fromhex(str(entry.get("hash") or ""))
            if len(salt) < 8 or len(expected) != dklen:
                continue
            maxmem = max(64 * 1024 * 1024, 256 * n * r)
            if maxmem > 256 * 1024 * 1024:
                continue
            derived = hashlib.scrypt(raw, salt=salt, n=n, r=r, p=p, maxmem=maxmem, dklen=dklen)
            if hmac.compare_digest(derived, expected):
                matched = True
        except (TypeError, ValueError):
            continue
    return matched


def l2_normalize(vec: list[float]) -> list[float]:
    """L2-normalize a finite float vector (returns zeros for a zero vector)."""
    if not isinstance(vec, (list, tuple)):
        raise ValueError("Embedding vector must be a sequence of floats")
    vals = [float(x) for x in vec]
    if not vals:
        return []
    for x in vals:
        if not math.isfinite(x):
            raise ValueError("Embedding vector contains non-finite values")
    norm = math.sqrt(sum(x * x for x in vals))
    if norm <= 1e-12:
        return [0.0] * len(vals)
    return [x / norm for x in vals]


def cosine_similarity(a, b) -> float:
    """Cosine similarity in [-1.0, 1.0]; fails closed to 0.0 on invalid inputs."""
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return 0.0
    if not a or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for xa, xb in zip(a, b):
        try:
            fa = float(xa)
            fb = float(xb)
        except (TypeError, ValueError):
            return 0.0
        if not (math.isfinite(fa) and math.isfinite(fb)):
            return 0.0
        dot += fa * fb
        na += fa * fa
        nb += fb * fb
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    sim = dot / (math.sqrt(na) * math.sqrt(nb))
    if not math.isfinite(sim):
        return 0.0
    return max(-1.0, min(1.0, sim))


def calibrate_voiceprint(
    embeddings: list[list[float]],
    *,
    lo: float = 0.62,
    hi: float = 0.78,
) -> tuple[list[float], float]:
    """Compute an L2-normalized centroid and leave-one-out calibrated threshold in `[lo, hi]`."""
    if not isinstance(embeddings, (list, tuple)) or not embeddings:
        raise ValueError("At least one embedding is required for calibration")
    lo_f = float(lo)
    hi_f = float(hi)
    if lo_f > hi_f:
        lo_f, hi_f = hi_f, lo_f

    normed: list[list[float]] = []
    dim = 0
    for raw in embeddings:
        v = l2_normalize(list(raw))
        if not v:
            raise ValueError("Empty embedding vector")
        if sum(x * x for x in v) <= 1e-12:
            raise ValueError("Zero-norm embedding vector")
        if dim == 0:
            dim = len(v)
        elif len(v) != dim:
            raise ValueError("Inconsistent embedding dimensions")
        normed.append(v)

    n = len(normed)
    mean_vec = [sum(e[j] for e in normed) / n for j in range(dim)]
    centroid = l2_normalize(mean_vec)
    if sum(x * x for x in centroid) <= 1e-12:
        raise ValueError("Embeddings cancel out to a zero centroid")

    if n == 1:
        threshold = (lo_f + hi_f) / 2.0
    else:
        # Leave-one-out similarity directly estimates fresh-take vs centroid similarity.
        loo_sims: list[float] = []
        for i in range(n):
            other_mean = [
                sum(normed[k][j] for k in range(n) if k != i) / (n - 1)
                for j in range(dim)
            ]
            other_c = l2_normalize(other_mean)
            loo_sims.append(cosine_similarity(normed[i], other_c))
        min_loo = min(loo_sims)
        mean_loo = sum(loo_sims) / len(loo_sims)
        var = sum((s - mean_loo) ** 2 for s in loo_sims) / len(loo_sims)
        std = math.sqrt(var)
        margin = max(0.10, min(0.16, 0.12 + std))
        raw_thresh = min_loo - margin
        threshold = max(lo_f, min(hi_f, raw_thresh))

    return centroid, round(float(threshold), 4)


# --------------------------------------------------------------- profile & state --

def _user_profile_path() -> str:
    return os.path.join(_data_dir(), "unlock_profile.json")


def _fail_state_path() -> str:
    return os.path.join(_state_dir(), "unlock_state.json")


def _fail_lock_path() -> str:
    return os.path.join(_state_dir(), "unlock_state.lock")


def _read_user_profile() -> dict | None:
    data = _read_private_json_nofollow(_user_profile_path())
    if not isinstance(data, dict):
        return None
    if not data.get("passphrase_hashes") or not data.get("centroid"):
        return None
    return data


def _has_enrolled_profile() -> bool:
    return _read_user_profile() is not None


def _save_user_profile(profile: dict) -> str:
    # Defense-in-depth: never allow plaintext passphrase keys in saved profiles.
    clean = {k: v for k, v in profile.items() if k not in ("passphrase", "plaintext", "transcript", "phrase")}
    path = _user_profile_path()
    _write_private_json_atomic(path, clean, mode=0o600)
    return path


@contextmanager
def _fail_state_lock():
    _ensure_private_dir(_state_dir())
    fd = os.open(_fail_lock_path(), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_fail_state() -> dict:
    data = _read_private_json_nofollow(_fail_state_path())
    if not isinstance(data, dict):
        return {"fails": 0, "paused": False, "updated_at": 0.0}
    try:
        fails = max(0, int(data.get("fails", 0)))
    except (TypeError, ValueError):
        fails = 0
    return {
        "fails": fails,
        "paused": bool(data.get("paused", False)),
        "updated_at": float(data.get("updated_at") or 0.0),
    }


def _increment_fail_state(max_fails: int) -> dict:
    limit = max(1, int(max_fails or 5))
    with _fail_state_lock():
        cur = _read_fail_state()
        fails = cur["fails"] + 1
        st = {"fails": fails, "paused": bool(fails >= limit), "updated_at": time.time()}
        _write_private_json_atomic(_fail_state_path(), st, mode=0o600)
        return st


def _reset_fail_state() -> dict:
    with _fail_state_lock():
        st = {"fails": 0, "paused": False, "updated_at": time.time()}
        _write_private_json_atomic(_fail_state_path(), st, mode=0o600)
        return st


def _write_lock_nonce(user: str, *, ttl_s: float = _NONCE_TTL_S) -> str:
    now = time.time()
    payload = {
        "nonce": secrets.token_hex(32),  # 256-bit single-use random token
        "service": "lock",
        "user": user,
        "created_at": now,
        "expires_at": now + float(ttl_s),
    }
    dst = os.path.join(_pam_handoff_dir(), "unlock_nonce.json")
    _write_private_json_atomic(dst, payload, mode=0o600)
    return dst


def _write_sudo_embedding(
    embedding: list[float],
    user: str,
    service: str,
    *,
    ttl_s: float = _SUDO_EMB_TTL_S,
) -> tuple[str, str]:
    emb_id = secrets.token_hex(16)
    now = time.time()
    payload = {
        "embedding": [float(x) for x in embedding],
        "user": user,
        "service": service,
        "created_at": now,
        "expires_at": now + float(ttl_s),
    }
    dst = os.path.join(_pam_handoff_dir(), f"sudo_emb_{emb_id}.json")
    _write_private_json_atomic(dst, payload, mode=0o600)
    return emb_id, dst


def _cleanup_expired_sudo_embeddings(*, max_age_s: float = _SUDO_EMB_STALE_S) -> int:
    """Opportunistically unlink stale `sudo_emb_*.json` files older than `max_age_s`."""
    handoff = _pam_handoff_dir()
    removed = 0
    now = time.time()
    try:
        entries = os.listdir(handoff)
    except OSError:
        return 0
    for name in entries:
        if not (name.startswith("sudo_emb_") and name.endswith(".json")):
            continue
        fp = os.path.join(handoff, name)
        try:
            st = os.lstat(fp)
            if (now - st.st_mtime) > max_age_s:
                os.unlink(fp)
                removed += 1
        except OSError:
            pass
    return removed


# --------------------------------------------------------------- omarchy lock IPC --

def _omarchy_shell_socket_path() -> str:
    if os.environ.get("FOGG_NO_HYPR_SOCKET") or os.environ.get("FOGG_NO_OMARCHY_SOCKET"):
        return ""
    omarchy_path = (os.environ.get("OMARCHY_PATH") or "").strip()
    wl_disp = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
    if not omarchy_path or not wl_disp:
        return ""
    # Only use the direct socket when `omarchy-shell` resolves to the live Omarchy binary
    # (never bypass PATH stubs in unit tests).
    which_bin = shutil.which("omarchy-shell") or ""
    expected_bin = os.path.join(omarchy_path, "bin", "omarchy-shell")
    if not which_bin or os.path.realpath(which_bin) != os.path.realpath(expected_bin):
        return ""
    digest = hashlib.md5(f"{omarchy_path}/shell\n{wl_disp}".encode("utf-8")).hexdigest()[:16]
    runtime = (os.environ.get("XDG_RUNTIME_DIR") or "").strip() or f"/run/user/{os.getuid()}"
    sock_path = os.path.join(runtime, f"omarchy-shell-{digest}.sock")
    try:
        st = os.lstat(sock_path)
        if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid():
            return sock_path
    except OSError:
        pass
    return ""


def _omarchy_shell_fast_ipc(args: tuple[str, ...], *, timeout: float = 0.25) -> tuple[bool, str]:
    sock_path = _omarchy_shell_socket_path()
    if not sock_path:
        return False, ""
    if any(("\x1e" in a or "\x1f" in a) for a in args):
        return False, ""
    payload = ("\x1f".join(args) + "\x1e").encode("utf-8")
    s = None
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(sock_path)
        s.sendall(payload)
        buf = bytearray()
        while len(buf) < 16384:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\x1e" in chunk:
                break
        raw = buf.decode("utf-8", errors="replace")
        if raw.startswith("OK\x1f") and "\x1e" in raw:
            out = raw[3:].split("\x1e", 1)[0].rstrip("\r\n")
            return True, out
    except OSError:
        return False, ""
    finally:
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
    return False, ""


def _omarchy_shell_call(*args: str, quiet: bool = False, timeout: float = 1.0, fast: bool = False) -> tuple[int, str]:
    if fast:
        ok, out = _omarchy_shell_fast_ipc(args, timeout=min(0.25, timeout))
        if ok:
            return 0, out
    cmd = ["omarchy-shell"]
    if quiet:
        cmd.append("-q")
    cmd.extend(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _send_lock_voice_state(payload: dict, *, fast: bool = False) -> bool:
    safe = {
        k: v for k, v in payload.items()
        if k not in ("transcript", "passphrase", "nonce", "heard", "partial")
    }
    encoded = json.dumps(safe, separators=(",", ":"), ensure_ascii=False)
    rc, _ = _omarchy_shell_call("lock", "voiceState", encoded, quiet=True, timeout=0.6, fast=fast)
    return rc == 0


def _submit_lock_voice() -> tuple[bool, str]:
    rc, out = _omarchy_shell_call("lock", "submitVoice", quiet=False, timeout=1.5, fast=False)
    reply = (out or "").strip().lower()
    return (rc == 0 and reply == "ok"), reply


# --------------------------------------------------------------- context detection --

def is_session_locked() -> bool:
    """True when the Omarchy/Hyprland session is locked. Fail-safe False."""
    rc, out = _omarchy_shell_call("lock", "isLocked", timeout=0.6, fast=True)
    low = out.strip().lower()
    if rc == 0 and low in ("true", "false"):
        return low == "true"
    try:
        r = subprocess.run(
            ["omarchy-hyprland-session-locked"],
            capture_output=True,
            text=True,
            timeout=0.6,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _is_terminal_window(win: dict | None) -> bool:
    if not isinstance(win, dict):
        return False
    for tag in (win.get("tags") or ()):
        if str(tag).rstrip("*").lower() == "terminal":
            return True
    cls = str(win.get("class") or "").strip().lower()
    return bool(cls and _TERMINAL_CLASS_RE.match(cls))


def _tty_from_nr(tty_nr: int) -> str:
    """Decode Linux `/proc/<pid>/stat` `tty_nr` into `/dev/pts/N` or `/dev/ttyN`."""
    if tty_nr <= 0:
        return ""
    maj = os.major(tty_nr)
    min_ = os.minor(tty_nr)
    if 136 <= maj <= 143:
        return f"/dev/pts/{(maj - 136) * 256 + min_}"
    if maj == 4 and 1 <= min_ <= 63:
        return f"/dev/tty{min_}"
    return ""


def _read_proc_table(proc_root: str = "/proc") -> dict[int, dict]:
    """Read lightweight process metadata from `/proc/<pid>/stat`."""
    procs: dict[int, dict] = {}
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return procs
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            with open(os.path.join(proc_root, entry, "stat"), encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
        except OSError:
            continue
        lp = raw.find("(")
        rp = raw.rfind(")")
        if lp < 0 or rp <= lp:
            continue
        comm = raw[lp + 1:rp]
        fields = raw[rp + 2:].split()
        if len(fields) < 6:
            continue
        try:
            state = fields[0]
            ppid = int(fields[1])
            pgrp = int(fields[2])
            session = int(fields[3])
            tty_nr = int(fields[4])
            tpgid = int(fields[5])
        except ValueError:
            continue
        procs[pid] = {
            "pid": pid,
            "comm": comm,
            "state": state,
            "ppid": ppid,
            "pgrp": pgrp,
            "session": session,
            "tty_nr": tty_nr,
            "tpgid": tpgid,
        }
    return procs


def _proc_tty_path(pid: int, info: dict, proc_root: str = "/proc") -> str:
    tty = _tty_from_nr(int(info.get("tty_nr") or 0))
    if tty:
        return tty
    for fd_name in ("0", "1", "2"):
        try:
            target = os.readlink(os.path.join(proc_root, str(pid), "fd", fd_name))
            if _TTY_PATH_RE.match(target):
                return target
        except OSError:
            continue
    return ""


def _proc_cmdline(pid: int, proc_root: str = "/proc") -> str:
    try:
        with open(os.path.join(proc_root, str(pid), "cmdline"), "rb") as fh:
            raw = fh.read(4096)
        return raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _proc_tmux_socket(pid: int, proc_root: str = "/proc") -> str:
    try:
        with open(os.path.join(proc_root, str(pid), "environ"), "rb") as fh:
            raw = fh.read(32768)
        for item in raw.split(b"\x00"):
            if item.startswith(b"TMUX="):
                val = item[5:].decode("utf-8", errors="replace")
                sock = val.split(",", 1)[0].strip()
                if sock:
                    return sock
    except OSError:
        pass
    return ""


def _tmux_active_pane_pids(client_ttys: set[str], tmux_sockets: set[str]) -> set[int]:
    """Resolve active tmux pane PIDs attached to any of `client_ttys`."""
    pane_pids: set[int] = set()
    if not client_ttys or not shutil.which("tmux"):
        return pane_pids
    cmds: list[list[str]] = []
    for sock in sorted(tmux_sockets):
        if sock:
            cmds.append(["tmux", "-S", sock, "list-clients", "-F", "#{client_tty}\t#{pane_pid}\t#{pane_tty}"])
    cmds.append(["tmux", "list-clients", "-F", "#{client_tty}\t#{pane_pid}\t#{pane_tty}"])
    for argv in cmds:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=0.4)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode != 0:
            continue
        for line in (r.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            ctty, ppid_s = parts[0].strip(), parts[1].strip()
            if ctty in client_ttys and ppid_s.isdigit():
                pane_pids.add(int(ppid_s))
        if pane_pids:
            break
    return pane_pids


def _tty_echo_disabled(tty_path: str) -> bool:
    """True iff `tty_path` is a PTY/TTY whose termios `ECHO` flag is currently disabled."""
    if not _TTY_PATH_RE.match(str(tty_path or "")):
        return False
    fd = -1
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(tty_path, flags)
        attrs = termios.tcgetattr(fd)
        return not bool(attrs[3] & termios.ECHO)
    except (OSError, termios.error):
        return False
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def detect_sudo_prompt(win: dict | None = None, *, _proc_root: str = "/proc") -> dict | None:
    """Detect an active foreground `sudo` password prompt (`ECHO=0`) in the focused terminal.

    Returns `{"pid": int, "tty": "/dev/pts/N"}` or `None`.
    Strictly returns `None` for non-terminal windows, normal prompts, or background/child processes.
    """
    target = _focused_window() if win is None else win
    if not _is_terminal_window(target):
        return None
    try:
        term_pid = int(target.get("pid") or 0)
    except (TypeError, ValueError):
        return None
    if term_pid <= 0:
        return None

    procs = _read_proc_table(_proc_root)
    if term_pid not in procs:
        return None

    children: dict[int, list[int]] = {}
    for pid, info in procs.items():
        children.setdefault(info["ppid"], []).append(pid)

    def _descendants(root_pids: list[int]) -> set[int]:
        seen: set[int] = set()
        stack = list(root_pids)
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for ch in children.get(cur, ()):
                if ch not in seen:
                    stack.append(ch)
        return seen

    tree_pids = _descendants([term_pid])

    # Include active tmux pane descendants if a tmux client lives in the focused terminal.
    tmux_ttys: set[str] = set()
    tmux_sockets: set[str] = set()
    for pid in tree_pids:
        info = procs.get(pid)
        if not info:
            continue
        comm = info["comm"]
        if comm == "tmux" or comm.startswith("tmux:"):
            tty = _proc_tty_path(pid, info, _proc_root)
            if tty:
                tmux_ttys.add(tty)
            sock = _proc_tmux_socket(pid, _proc_root)
            if sock:
                tmux_sockets.add(sock)
    if tmux_ttys:
        pane_roots = list(_tmux_active_pane_pids(tmux_ttys, tmux_sockets))
        if pane_roots:
            tree_pids |= _descendants(pane_roots)

    for pid in sorted(tree_pids):
        info = procs.get(pid)
        if not info or info["state"] == "Z":
            continue
        if info["comm"] != "sudo":
            continue
        pgrp = info["pgrp"]
        tpgid = info["tpgid"]
        if pgrp <= 0 or pgrp != tpgid:
            continue
        # If `sudo` already spawned a foreground child command (e.g., `sudo vim`), it is not prompting.
        if any(
            procs.get(ch, {}).get("state") != "Z" and procs.get(ch, {}).get("pgrp") == tpgid
            for ch in children.get(pid, ())
        ):
            continue
        tty_path = _proc_tty_path(pid, info, _proc_root)
        if not tty_path or not tty_path.startswith("/dev/pts/"):
            continue
        if _tty_echo_disabled(tty_path):
            return {"pid": pid, "tty": tty_path}
    return None


def detect_polkit_prompt(win: dict | None = None, *, _proc_root: str = "/proc") -> bool:
    """True when an Omarchy polkit authentication prompt is active (`polkit-agent-helper-1` + layer-shell/empty focus)."""
    target = _focused_window() if win is None else win
    if isinstance(target, dict) and target:
        addr = str(target.get("address") or "").strip()
        cls = str(target.get("class") or "").strip().lower()
        is_layer_or_empty = (not addr) or (not cls) or ("polkit" in cls)
        if not is_layer_or_empty:
            return False

    procs = _read_proc_table(_proc_root)
    for pid, info in procs.items():
        if info.get("state") == "Z":
            continue
        comm = str(info.get("comm") or "")
        # Linux truncates TASK_COMM_LEN to 15 chars ("polkit-agent-he").
        if comm == "polkit-agent-helper-1" or comm.startswith("polkit-agent-he"):
            return True
        if "polkit" in comm:
            cmd = _proc_cmdline(pid, _proc_root)
            if "polkit-agent-helper-1" in cmd:
                return True
    return False


def voice_auth_context(cfg, win: dict | None = None) -> str | None:
    """Determine active voice-auth context (`"lock"`, `"sudo"`, `"polkit"`, or `None`).

    Returns `None` immediately when `[unlock].enabled` is false or no profile is enrolled.
    """
    us = unlock_settings(cfg)
    if not us["enabled"]:
        return None
    if not _has_enrolled_profile():
        return None
    if is_session_locked():
        return "lock"
    if us["polkit"] and detect_polkit_prompt(win):
        return "polkit"
    if us["sudo"] and detect_sudo_prompt(win) is not None:
        return "sudo"
    return None


# --------------------------------------------------------------- STT /unlock/extract --

def _read_token_file(token_path: str) -> str:
    try:
        st = os.lstat(token_path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
            return ""
        with open(token_path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _resolve_stt_endpoint_and_token(cfg) -> tuple[str, str]:
    """Return `(endpoint_url, bearer_token)` for the active local STT server."""
    fmod = _fogg_mod()
    ep = ""
    if fmod is not None and callable(getattr(fmod, "subtitles_endpoint", None)):
        try:
            ep = str(fmod.subtitles_endpoint(cfg) or "")
        except Exception:
            ep = ""
    run = _run_dir()
    if not ep:
        for sock_name in ("stt-transducer.sock", "stt.sock"):
            sp = os.path.join(run, sock_name)
            try:
                st = os.lstat(sp)
                if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid() and (st.st_mode & 0o077) == 0:
                    ep = f"unix://{sp}"
                    break
            except OSError:
                continue
    if not ep:
        sub = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
        cfg_url = str(sub.get("url") or "").strip() if isinstance(sub, dict) else ""
        ep = cfg_url or f"http://127.0.0.1:{_default_stt_port()}/inference"

    token = ""
    if ep.startswith("unix://"):
        sock_path = ep[len("unix://"):]
        tok_name = "stt-transducer.token" if os.path.basename(sock_path) == "stt-transducer.sock" else "stt.token"
        token = _read_token_file(os.path.join(run, tok_name))
    else:
        token = (os.environ.get("FOGG_STT_TOKEN") or "").strip()
        if not token:
            for tok_name in ("stt-transducer.token", "stt.token"):
                token = _read_token_file(os.path.join(run, tok_name))
                if token:
                    break
    return ep, token


def _http_local_request(
    endpoint: str,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    token: str = "",
    timeout: float = 10.0,
) -> tuple[int, bytes]:
    req_headers = dict(headers or {})
    if token:
        req_headers["Authorization"] = f"Bearer {token}"

    if endpoint.startswith("unix://"):
        sock_path = endpoint[len("unix://"):]
        st = os.lstat(sock_path)
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0:
            raise OSError(f"Refusing insecure STT socket: {sock_path}")

        class _UnixConn(http.client.HTTPConnection):
            def connect(self):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(self.timeout)
                s.connect(sock_path)
                self.sock = s

        conn = _UnixConn("localhost", timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=req_headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Refusing non-local unlock STT endpoint")
    port = parsed.port or _default_stt_port()
    conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _post_unlock_extract(
    cfg,
    pcm_bytes: bytes | bytearray,
    *,
    endpoint: str | None = None,
    token: str | None = None,
    timeout: float = 10.0,
) -> dict:
    """POST RAM-only 16 kHz mono s16le PCM to local `/unlock/extract`."""
    ep, tok = _resolve_stt_endpoint_and_token(cfg)
    if endpoint:
        ep = endpoint
    if token is not None:
        tok = token
    payload = bytes(pcm_bytes)
    try:
        status, raw = _http_local_request(
            ep,
            "POST",
            "/unlock/extract",
            body=payload,
            headers={
                "Content-Type": "audio/pcm",
                "Content-Length": str(len(payload)),
            },
            token=tok,
            timeout=timeout,
        )
    except Exception as exc:
        return {"ok": False, "error": f"Voice service unreachable ({type(exc).__name__})"}
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return {"ok": False, "error": f"Invalid response from voice service (HTTP {status})"}
    if not isinstance(data, dict):
        return {"ok": False, "error": "Unexpected voice service response"}
    if status != 200:
        return {"ok": False, "error": str(data.get("error") or f"HTTP {status}")}
    return data


def _query_stt_health(cfg, *, timeout: float = 1.0) -> dict | None:
    ep, tok = _resolve_stt_endpoint_and_token(cfg)
    try:
        status, raw = _http_local_request(ep, "GET", "/health", token=tok, timeout=timeout)
        if status not in (200, 503):
            return None
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _speaker_model_path(cfg) -> str:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "speaker_model_path", None)):
        try:
            return str(fmod.speaker_model_path(cfg) or "")
        except Exception:
            pass
    base = (os.environ.get("FOGG_MODELS_DIR") or "").strip() or os.path.join(_data_dir(), "models")
    return os.path.join(os.path.expanduser(base), "sherpa-onnx", "speaker", _SPEAKER_MODEL_NAME)


def _ensure_speaker_model(cfg, *, download: bool = False) -> str:
    fmod = _fogg_mod()
    if fmod is not None and callable(getattr(fmod, "ensure_speaker_model", None)):
        return str(fmod.ensure_speaker_model(cfg, download=download) or "")
    p = _speaker_model_path(cfg)
    return p if os.path.isfile(p) else ""


# --------------------------------------------------------------- RAM audio & typing --

def _zero_bytearray(buf: bytearray | None) -> None:
    if buf is None:
        return
    n = len(buf)
    if n:
        buf[:] = bytes(n)
    buf.clear()


def _pcm_rms_level(chunk: bytes) -> float:
    """Compute perceptual 0..1 audio level from 16-bit signed mono PCM."""
    n = len(chunk) // 2
    if n <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(chunk[: n * 2])
    sq = sum(s * s for s in samples)
    rms = math.sqrt(sq / n)
    if rms <= 80.0:
        return 0.0
    return min(1.0, (rms / 6500.0) ** 0.65)


def _start_parec_ram(cfg):
    """Start RAM-only 16 kHz mono s16le `parec` capture (never writes to disk)."""
    argv = [
        "parec",
        "--raw",
        f"--rate={_RATE}",
        "--channels=1",
        "--format=s16le",
        "--latency-msec=40",
    ]
    dev = _best_mic_device(cfg)
    if dev and dev != "@DEFAULT_SOURCE@":
        argv.extend(["-d", dev])
    return subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


def _stop_proc_cleanly(proc) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=0.5)
    except OSError:
        pass
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except OSError:
        pass


def _wait_modifiers_released(*, timeout: float = 1.5) -> None:
    """Wait briefly until the hold key is released and modifier state has settled."""
    deadline = time.monotonic() + max(0.05, float(timeout))
    while time.monotonic() < deadline:
        u_down = _read_state_ms("unlock_down_at")
        u_up = _read_state_ms("unlock_up_at")
        d_down = _read_state_ms("dictate_down_at")
        d_up = _read_state_ms("dictate_up_at")
        if u_down <= u_up and d_down <= d_up:
            latest_up = max(u_up, d_up)
            if latest_up <= 0 or (_now_ms() - latest_up) >= 30:
                return
        time.sleep(0.01)


def _get_virtual_keyboard_cls():
    fmod = _fogg_mod()
    if fmod is not None and hasattr(fmod, "_WaylandVirtualKeyboard"):
        return fmod._WaylandVirtualKeyboard
    return None


def _inject_virtual_keyboard(payload: str) -> bool:
    """Type `payload` strictly over Wayland virtual keyboard (`zwp_virtual_keyboard_v1`).

    SECURITY HARD RULE: NEVER falls back to `wl-copy` / clipboard under any circumstance.
    """
    vk_cls = _get_virtual_keyboard_cls()
    if vk_cls is None:
        return False
    if os.environ.get("FOGG_NO_WAYLAND_VK") and getattr(vk_cls, "__name__", "") == "_WaylandVirtualKeyboard":
        return False
    vk = vk_cls(preload_ascii=False, timeout=5.0)
    try:
        return bool(vk.type_text(payload, clear_mods=True))
    except Exception:
        return False
    finally:
        try:
            vk.close()
        except Exception:
            pass


# --------------------------------------------------------------- hold-to-talk lifecycle --

def _signal_unlock_worker(session: str) -> bool:
    pid_s, _, its = _read_state("worker").partition(" ")
    if its != session or not pid_s.isdigit():
        return False
    try:
        os.kill(int(pid_s), signal.SIGUSR1)
        return True
    except OSError:
        return False


def _unlock_worker_alive(session: str) -> bool:
    pid_s, _, its = _read_state("worker").partition(" ")
    return bool(its == session and pid_s.isdigit() and os.path.exists(f"/proc/{pid_s}"))


def cmd_unlock_down(cfg, context: str, target_win: dict | None = None) -> int:
    """Start hold-to-talk voice authentication for `lock`, `sudo`, or `polkit`."""
    if context not in ("lock", "sudo", "polkit"):
        return 1
    us = unlock_settings(cfg)
    _ensure_private_dir(_run_dir())

    def _clear_unstarted():
        if _read_state("rec_kind") == "unlock" and not _read_state("recording"):
            _remove_state("rec_kind")

    if context == "lock":
        st = _read_fail_state()
        if st["paused"] or st["fails"] >= us["max_fails"]:
            _clear_unstarted()
            _send_lock_voice_state({
                "state": "paused",
                "message": "Voice unlock paused · enter password",
                "fails": st["fails"],
                "maxFails": us["max_fails"],
            })
            _play_cue(cfg, "error")
            return 0

    mh = _mic_health()
    if mh.get("state") in ("muted", "missing"):
        _clear_unstarted()
        msg = "Mic muted" if mh.get("state") == "muted" else "No microphone"
        if context == "lock":
            _send_lock_voice_state({"state": "soft_error", "message": msg})
        else:
            _emit_unlock_overlay("error", text=msg, quiet=True, hold=2200)
        _play_cue(cfg, "error")
        return 0

    if not shutil.which("parec"):
        _clear_unstarted()
        msg = "Recorder unavailable"
        if context == "lock":
            _send_lock_voice_state({"state": "soft_error", "message": msg})
        else:
            _emit_unlock_overlay("error", text=msg, quiet=True, hold=2200)
        _play_cue(cfg, "error")
        return 1

    now = _now_ms()
    session = str(now)
    sudo_info = detect_sudo_prompt(target_win) if context == "sudo" else None

    with _locked("lock"):
        cur_rec = _read_state("recording")
        cur_kind = _read_state("rec_kind")
        if (
            cur_rec
            and cur_kind == "unlock"
            and _read_state("unlock_mode") == "started"
            and 0 <= (now - _read_state_ms("unlock_pressed")) < 120
        ):
            # Ignore key-repeat / switch bounce while hold is already active.
            return 0
        if cur_rec and cur_kind == "unlock":
            _write_state("unlock_cancel", cur_rec)
            _signal_unlock_worker(cur_rec)

        for key in ("release", "claimed", "latched", "unlock_cancel", "unlock_target", "unlock_sudo_info"):
            _remove_state(key)
        _write_state("recording", session)
        _write_state("rec_kind", "unlock")
        _write_state("unlock_context", context)
        _write_state("unlock_pressed", now)
        _write_state("unlock_down_at", now)
        _write_state("unlock_mode", "started")
        if isinstance(target_win, dict) and target_win:
            _write_state("unlock_target", json.dumps(target_win))
        if isinstance(sudo_info, dict) and sudo_info:
            _write_state("unlock_sudo_info", json.dumps(sudo_info))

    _play_cue(cfg, "dictate_start")
    if context == "lock":
        _send_lock_voice_state({"state": "listening"})
    else:
        _emit_unlock_overlay("listening", style=_style_of(cfg))

    if _read_state("recording") == session and _read_state("rec_kind") == "unlock":
        _spawn_detached([os.path.join(_here_dir(), "fogg"), "_unlock_worker", session, context])
    return 0


def cmd_unlock_up(cfg) -> int:
    """Release hold-to-talk voice auth. Taps `< tap_ms` cancel silently (NO tap-to-latch)."""
    tap_ms = _keys_tap_ms(cfg)
    short_tap = False
    session = ""
    context = "lock"

    with _locked("lock"):
        now = _now_ms()
        _write_state("unlock_up_at", now)
        if _read_state_ms("dictate_down_at") > _read_state_ms("dictate_up_at"):
            _write_state("dictate_up_at", now)
        cur_kind = _read_state("rec_kind")
        session = _read_state("recording")
        mode = _read_state("unlock_mode")
        context = _read_state("unlock_context") or "lock"
        _remove_state("unlock_mode")
        if not session or cur_kind != "unlock" or mode != "started":
            return 0
        pressed = _read_state_ms("unlock_pressed")
        if 0 <= (now - pressed) < tap_ms:
            short_tap = True
            _write_state("unlock_cancel", session)
            _signal_unlock_worker(session)
            for key in ("recording", "rec_kind", "unlock_context", "unlock_target", "unlock_sudo_info", "release"):
                _remove_state(key)
        else:
            _write_state("release", session)

    if short_tap:
        if context == "lock":
            _send_lock_voice_state({"state": "idle"})
        else:
            _emit_unlock_overlay("idle", reason="cancel")
        return 0

    if not _unlock_worker_alive(session):
        deadline = time.monotonic() + 0.30
        while time.monotonic() < deadline:
            if _read_state("recording") != session or _unlock_worker_alive(session):
                break
            time.sleep(0.005)
    _signal_unlock_worker(session)
    return 0


def cmd_unlock_cancel(cfg) -> int:
    """Cancel any active voice-auth capture silently (no fail strike, no shake)."""
    context = ""
    with _locked("lock"):
        cur_kind = _read_state("rec_kind")
        session = _read_state("recording")
        context = _read_state("unlock_context")
        _remove_state("unlock_mode")
        if cur_kind == "unlock" and session:
            _write_state("unlock_cancel", session)
            _signal_unlock_worker(session)
            for key in (
                "recording", "rec_kind", "unlock_context", "unlock_target",
                "unlock_sudo_info", "release", "claimed",
            ):
                _remove_state(key)

    if not context:
        context = "lock" if is_session_locked() else "sudo"
    if context == "lock":
        _send_lock_voice_state({"state": "idle"})
    else:
        _emit_unlock_overlay("idle", reason="cancel")
    return 0


def cmd_unlock_worker(cfg, session: str, context: str) -> int:
    """Capture RAM-only PCM, stream ~20 Hz levels, extract phrase + voiceprint, and verify."""
    us = unlock_settings(cfg)
    max_hold_s = us["max_hold_s"]
    min_speech_ms = us["min_speech_ms"]
    max_fails = us["max_fails"]
    max_pcm_bytes = int((max_hold_s + 1.0) * _RATE * _SAMPLE_WIDTH)

    wake_event = threading.Event()
    prev_usr1 = None
    installed_usr1 = False
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGUSR1"):
        try:
            prev_usr1 = signal.signal(signal.SIGUSR1, lambda *_a: wake_event.set())
            installed_usr1 = True
        except (OSError, ValueError):
            pass

    pcm = bytearray()
    pcm_lock = threading.Lock()
    proc = None
    reader = None
    stop_reader = threading.Event()
    spark = _make_spark() if context != "lock" else None

    _write_state("worker", f"{os.getpid()} {session}")
    try:
        if _read_state("recording") != session or _read_state("rec_kind") != "unlock":
            return 0
        if _read_state("unlock_cancel") == session:
            return 0

        try:
            proc = _start_parec_ram(cfg)
        except OSError:
            if context == "lock":
                _send_lock_voice_state({"state": "soft_error", "message": "Mic unavailable"})
            else:
                _emit_unlock_overlay("error", spark=spark, text="Mic unavailable", quiet=True, hold=2200)
            _play_cue(cfg, "error")
            return 1

        def _reader_loop():
            last_emit = 0.0
            stdout = proc.stdout
            if stdout is None:
                return
            while not stop_reader.is_set():
                try:
                    chunk = stdout.read(_CHUNK_BYTES)
                except OSError:
                    break
                if not chunk:
                    break
                with pcm_lock:
                    remain = max_pcm_bytes - len(pcm)
                    if remain > 0:
                        pcm.extend(chunk[:remain])
                now_t = time.monotonic()
                if (now_t - last_emit) >= _LEVEL_INTERVAL_S:
                    last_emit = now_t
                    lvl = round(_pcm_rms_level(chunk), 3)
                    if context == "lock":
                        _send_lock_voice_state({"state": "level", "level": lvl}, fast=True)
                    elif spark is not None:
                        spark.send({"state": "level", "mode": "unlock", "level": lvl})

        reader = threading.Thread(target=_reader_loop, name="fogg-unlock-pcm", daemon=True)
        reader.start()

        started = time.monotonic()
        released = False
        while _read_state("recording") == session and _read_state("rec_kind") == "unlock":
            if _read_state("unlock_cancel") == session:
                return 0
            if _read_state("release") == session or (time.monotonic() - started) >= max_hold_s:
                released = True
                break
            wake_event.wait(0.015)
            wake_event.clear()

        if not released or _read_state("unlock_cancel") == session:
            return 0

        _write_state("claimed", session)
        if _RELEASE_TAIL_S > 0 and proc is not None and proc.poll() is None:
            time.sleep(_RELEASE_TAIL_S)
        stop_reader.set()
        _stop_proc_cleanly(proc)
        proc = None
        if reader is not None:
            reader.join(timeout=0.4)
            reader = None

        if _read_state("unlock_cancel") == session:
            return 0

        if context == "lock":
            _send_lock_voice_state({"state": "checking"})
        else:
            _emit_unlock_overlay("thinking", spark=spark, text="Checking…")

        with pcm_lock:
            extract_res = _post_unlock_extract(cfg, pcm)
            _zero_bytearray(pcm)

        if _read_state("unlock_cancel") == session:
            return 0

        if not isinstance(extract_res, dict) or not extract_res.get("ok"):
            msg = "Voice service unavailable"
            if context == "lock":
                _send_lock_voice_state({"state": "soft_error", "message": msg})
            else:
                _emit_unlock_overlay("error", spark=spark, text=msg, quiet=True, hold=2400)
            _play_cue(cfg, "error")
            return 1

        transcript = normalize_passphrase(extract_res.get("transcript") or "")
        try:
            speech_ms = int(extract_res.get("speech_ms") or 0)
        except (TypeError, ValueError):
            speech_ms = 0
        embedding = extract_res.get("embedding")

        if speech_ms < min_speech_ms or not transcript or not isinstance(embedding, list) or not embedding:
            if context == "lock":
                _send_lock_voice_state({"state": "soft_error", "message": "Didn't catch that"})
            else:
                _emit_unlock_overlay("error", spark=spark, text="Didn't catch that", quiet=True, hold=2200)
            return 0

        try:
            if context == "lock":
                return _finish_lock_verify(cfg, transcript, embedding, max_fails=max_fails)
            return _finish_sudo_or_polkit_inject(cfg, context, transcript, embedding, spark=spark)
        finally:
            if isinstance(embedding, list):
                embedding.clear()
    finally:
        stop_reader.set()
        _stop_proc_cleanly(proc)
        if reader is not None:
            reader.join(timeout=0.3)
        with pcm_lock:
            _zero_bytearray(pcm)
        if installed_usr1:
            try:
                signal.signal(signal.SIGUSR1, prev_usr1)
            except (OSError, ValueError):
                pass
        if spark is not None:
            spark.close()
        if _read_state("worker").endswith(" " + session):
            _remove_state("worker")
        if _read_state("release") == session:
            _remove_state("release")
        if _read_state("claimed") == session:
            _remove_state("claimed")
        if _read_state("unlock_cancel") == session:
            _remove_state("unlock_cancel")
        if _read_state("recording") == session:
            for key in ("recording", "rec_kind", "unlock_context", "unlock_target", "unlock_sudo_info"):
                _remove_state(key)


def _finish_lock_verify(cfg, transcript: str, embedding: list[float], *, max_fails: int) -> int:
    profile = _read_user_profile()
    if not profile:
        _send_lock_voice_state({"state": "soft_error", "message": "Voice unlock not enrolled"})
        return 1

    hashes = profile.get("passphrase_hashes") or []
    centroid = profile.get("centroid") or []
    try:
        threshold = float(profile.get("threshold", 0.70))
    except (TypeError, ValueError):
        threshold = 0.70

    phrase_ok = verify_passphrase(transcript, hashes)
    sim = cosine_similarity(embedding, centroid)
    voice_ok = bool(centroid and sim >= threshold)

    if phrase_ok and voice_ok:
        nonce_path = _write_lock_nonce(_current_username(), ttl_s=_NONCE_TTL_S)
        submit_res = _submit_lock_voice()
        if isinstance(submit_res, tuple):
            submitted_ok, reason = bool(submit_res[0]), str(submit_res[1] or "")
        else:
            submitted_ok, reason = bool(submit_res), ""
        if submitted_ok:
            _reset_fail_state()
            _play_cue(cfg, "dictate_done")
            return 0
        try:
            os.unlink(nonce_path)
        except OSError:
            pass
        msg = "Voice unlock not configured" if reason == "unconfigured" else "Unlock unavailable"
        _send_lock_voice_state({"state": "soft_error", "message": msg})
        _play_cue(cfg, "error")
        return 1

    st = _increment_fail_state(max_fails)
    fails = st["fails"]
    if fails < max_fails:
        _send_lock_voice_state({
            "state": "mismatch",
            "message": "Voice didn't match",
            "fails": fails,
            "maxFails": max_fails,
        })
    else:
        _send_lock_voice_state({
            "state": "paused",
            "message": "Voice unlock paused · enter password",
            "fails": fails,
            "maxFails": max_fails,
        })
    _play_cue(cfg, "error")
    return 0


def _finish_sudo_or_polkit_inject(cfg, context: str, transcript: str, embedding: list[float], *, spark=None) -> int:
    _cleanup_expired_sudo_embeddings()
    user = _current_username()
    emb_id, emb_path = _write_sudo_embedding(embedding, user, context, ttl_s=_SUDO_EMB_TTL_S)

    def _abort(msg: str, *, quiet: bool = True) -> int:
        try:
            os.unlink(emb_path)
        except OSError:
            pass
        extra = {} if quiet else {"error_color": unlock_settings(cfg)["error_color"]}
        _emit_unlock_overlay("error", spark=spark, text=msg, quiet=quiet, hold=2200, **extra)
        if not quiet:
            _play_cue(cfg, "error")
        return 0 if quiet else 1

    _wait_modifiers_released(timeout=1.5)

    # Verify focus has not moved away from the active sudo / polkit prompt before typing.
    cur_win = _focused_window()
    if context == "sudo":
        raw_target = _read_state("unlock_target")
        target_addr = ""
        if raw_target:
            try:
                target_addr = str(json.loads(raw_target).get("address") or "")
            except ValueError:
                target_addr = ""
        if target_addr and str(cur_win.get("address") or "") != target_addr:
            return _abort("Prompt closed", quiet=True)
        sudo_now = detect_sudo_prompt(cur_win)
        if sudo_now is None:
            return _abort("Prompt closed", quiet=True)
        raw_sudo = _read_state("unlock_sudo_info")
        if raw_sudo:
            try:
                orig_tty = str(json.loads(raw_sudo).get("tty") or "")
                if orig_tty and sudo_now.get("tty") != orig_tty:
                    return _abort("Prompt closed", quiet=True)
            except ValueError:
                pass
    else:
        if not detect_polkit_prompt(cur_win):
            return _abort("Prompt closed", quiet=True)

    payload = f"foggv1:{emb_id}:{transcript}\n"
    typed = _inject_virtual_keyboard(payload)
    payload = ""
    if not typed:
        return _abort("Could not type", quiet=False)

    _emit_unlock_overlay("done", spark=spark, text="", hold=280)
    _play_cue(cfg, "dictate_done")
    return 0


# --------------------------------------------------------------- PAM helpers --

def _pam_verify_bin() -> str:
    """Canonical root-owned PAM verifier path (never a user-writable repo checkout)."""
    return _PAM_VERIFY_PROD_PATH


def _verify_root_pam_helper(path: str = _PAM_VERIFY_PROD_PATH) -> tuple[bool, str]:
    """Verify the PAM exec helper is a regular, root-owned, non-writable executable."""
    if not path or not os.path.isabs(path):
        return False, f"Invalid PAM helper path: {path!r}"
    # Check parent directories (/usr/lib/fogg/bin, /usr/lib/fogg) are root-owned and not writable by group/other.
    cur_dir = os.path.dirname(path)
    for _ in range(2):
        try:
            dst = os.lstat(cur_dir)
        except OSError:
            return False, f"Missing root directory {cur_dir} — run `./bin/install` first"
        if stat.S_ISLNK(dst.st_mode) or not stat.S_ISDIR(dst.st_mode):
            return False, f"Refusing symlink/non-directory {cur_dir}"
        if dst.st_uid != 0 or (dst.st_mode & 0o022) != 0:
            return False, f"Refusing non-root or writable directory {cur_dir}"
        cur_dir = os.path.dirname(cur_dir)

    try:
        st = os.lstat(path)
    except OSError:
        return False, f"Missing {path} — run `./bin/install` first to install Fogg to /usr/lib/fogg"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False, f"Refusing symlink or non-regular file {path}"
    if st.st_uid != 0:
        return False, f"Refusing non-root-owned PAM helper {path} (uid={st.st_uid}); run `./bin/install` first"
    if (st.st_mode & 0o022) != 0:
        return False, f"Refusing group/world-writable PAM helper {path} (mode={oct(stat.S_IMODE(st.st_mode))})"
    if (st.st_mode & 0o111) == 0:
        return False, f"PAM helper {path} is not executable"
    return True, ""


def _pam_lock_file_content(verify_bin: str = _PAM_VERIFY_PROD_PATH) -> str:
    return (
        "#%PAM-1.0\n"
        f"{_PAM_BLOCK_BEGIN}\n"
        f"auth       required     pam_exec.so quiet quiet_log {verify_bin} --service=lock\n"
        f"{_PAM_BLOCK_END}\n"
        "account    include      system-local-login\n"
    )


def _pam_service_line(service: str, verify_bin: str = _PAM_VERIFY_PROD_PATH) -> str:
    """Return the PAM auth rule line (MUST contain zero `#` — pam.conf(5) has no inline comments)."""
    return (
        f"auth       sufficient   pam_exec.so seteuid quiet quiet_log expose_authtok "
        f"{verify_bin} --service={service}"
    )


def _remove_pam_lines(text: str, marker: str = _PAM_MARKER) -> str:
    """Remove any Fogg voice-unlock block (`:begin`..`:end`) or legacy marked lines cleanly."""
    out: list[str] = []
    in_block = False
    begin_tag = f"{marker}:begin"
    end_tag = f"{marker}:end"
    for ln in text.splitlines(keepends=True):
        stripped = ln.strip()
        if stripped == begin_tag:
            in_block = True
            continue
        if in_block:
            if stripped == end_tag:
                in_block = False
            continue
        if marker in ln:
            continue
        out.append(ln)
    return "".join(out)


def _patch_pam_content(text: str, auth_line: str, marker: str = _PAM_MARKER) -> str:
    """Idempotently insert or update Fogg's PAM auth rule wrapped in standalone comment markers."""
    if "#" in auth_line:
        raise ValueError("PAM auth rule line must not contain inline '#' comments (pam.conf(5))")
    cleaned_text = _remove_pam_lines(text, marker=marker)
    cleaned = cleaned_text.splitlines(keepends=True)
    insert_at = 0
    for idx, ln in enumerate(cleaned):
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            insert_at = idx + 1
            continue
        break
    block = [
        f"{marker}:begin\n",
        f"{auth_line}\n",
        f"{marker}:end\n",
    ]
    cleaned[insert_at:insert_at] = block
    out = "".join(cleaned)
    if out and not out.endswith("\n"):
        out += "\n"
    return out


def _pam_snippet_text(verify_bin: str = _PAM_VERIFY_PROD_PATH) -> str:
    user = _current_username()
    profile_src = _user_profile_path()
    return "\n".join([
        "# 1. Root-owned voice profile (required for sudo & polkit PAM verification):",
        f"sudo install -d -o root -g root -m 0700 {_VOICE_VAR_DIR}",
        f"sudo install -o root -g root -m 0600 {profile_src} {_VOICE_VAR_DIR}/{user}.json",
        "",
        "# 2. /etc/pam.d/omarchy-lock-voice (lock screen voice unlock):",
        _pam_lock_file_content(verify_bin).rstrip(),
        "",
        "# 3. Top auth block in /etc/pam.d/sudo (back up /etc/pam.d/sudo first!):",
        _PAM_BLOCK_BEGIN,
        _pam_service_line("sudo", verify_bin),
        _PAM_BLOCK_END,
        "",
        "# 4. Top auth block in /etc/pam.d/polkit-1 (optional, copy /usr/lib/pam.d/polkit-1 first if missing):",
        _PAM_BLOCK_BEGIN,
        _pam_service_line("polkit", verify_bin),
        _PAM_BLOCK_END,
    ])


# --------------------------------------------------------------- enrollment & CLI --

def _validate_enroll_phrase(normalized: str) -> tuple[bool, str]:
    """Validate an enrollment passphrase (must be 2–8 distinct natural words)."""
    norm = normalize_passphrase(normalized)
    if not norm:
        return False, "No words heard — please speak clearly."
    words = norm.split()
    if len(words) < 2:
        return False, "Use 2 to 4 natural words (single words are too easy to trigger accidentally)."
    if len(words) > 8:
        return False, "Keep your passphrase concise (2 to 4 natural words)."
    if len(norm) < 5:
        return False, "Passphrase is too short — use 2 to 4 natural words."
    if len(set(words)) < 2:
        return False, "Use at least two distinct words."
    return True, ""


def _capture_interactive_take(
    cfg,
    *,
    prompt_start: str,
    prompt_stop: str,
    max_s: float = 8.0,
    input_fn=input,
    print_fn=print,
) -> bytearray:
    """Capture one RAM-only spoken take bracketed by Enter presses."""
    input_fn(prompt_start)
    proc = _start_parec_ram(cfg)
    pcm = bytearray()
    stop_evt = threading.Event()
    max_bytes = int((max_s + 0.5) * _RATE * _SAMPLE_WIDTH)

    def _read():
        stdout = proc.stdout
        if stdout is None:
            return
        while not stop_evt.is_set():
            try:
                chunk = stdout.read(_CHUNK_BYTES)
            except OSError:
                break
            if not chunk:
                break
            if len(pcm) < max_bytes:
                pcm.extend(chunk[: max_bytes - len(pcm)])

    t = threading.Thread(target=_read, daemon=True)
    t.start()
    try:
        input_fn(prompt_stop)
    finally:
        stop_evt.set()
        _stop_proc_cleanly(proc)
        t.join(timeout=0.5)
    return pcm


def _run_enroll(
    cfg,
    *,
    input_fn=input,
    print_fn=print,
    capture_fn=None,
    extract_fn=None,
) -> int:
    """4-step interactive Voice Unlock enrollment flow."""
    us = unlock_settings(cfg)
    print_fn("Fogg Voice Unlock — 4-Step Enrollment")
    print_fn("-------------------------------------")

    # Step 1: Confirm setup & speaker model ready.
    print_fn("Step 1/4: Checking microphone and speaker voiceprint model...")
    if capture_fn is None and not shutil.which("parec"):
        print_fn("Error: PipeWire recorder (`parec`) is not installed.")
        return 1
    if capture_fn is None:
        mh = _mic_health()
        if mh.get("state") in ("muted", "missing"):
            print_fn(f"Error: {mh.get('detail') or 'Microphone unavailable'}")
            return 1
    if extract_fn is None:
        model_p = _speaker_model_path(cfg)
        if not os.path.isfile(model_p):
            print_fn("Speaker voiceprint model missing — attempting download...")
            model_p = _ensure_speaker_model(cfg, download=True)
        if not model_p or not os.path.isfile(model_p):
            print_fn(f"Error: Speaker model not found ({_SPEAKER_MODEL_NAME}).")
            return 1
        health = _query_stt_health(cfg, timeout=1.5)
        if not health or not health.get("ready"):
            print_fn("Error: Local STT server is not running. Start Fogg STT first.")
            return 1
        if health.get("speaker_ready") is False:
            print_fn("Error: STT server does not have speaker embedding model loaded. Restart STT server.")
            return 1
    print_fn("Ready. Choose a natural 2–4 word passphrase (never stored in plaintext).")

    cap = capture_fn or (lambda idx: _capture_interactive_take(
        cfg,
        prompt_start=f"  Take {idx}/3 — Press Enter to start recording: ",
        prompt_stop="  Listening… speak your phrase, then press Enter to stop: ",
        max_s=us["max_hold_s"],
        input_fn=input_fn,
        print_fn=print_fn,
    ))
    ext = extract_fn or (lambda buf: _post_unlock_extract(cfg, buf))

    # Step 2: Capture 3 valid spoken takes.
    print_fn("\nStep 2/4: Recording 3 takes of your passphrase...")
    transcripts: list[str] = []
    embeddings: list[list[float]] = []
    for take_idx in range(1, 4):
        attempts = 0
        while True:
            attempts += 1
            if attempts > 5:
                print_fn("Too many failed takes — enrollment cancelled.")
                return 1
            pcm = cap(take_idx)
            try:
                res = ext(pcm)
            finally:
                if isinstance(pcm, bytearray):
                    _zero_bytearray(pcm)
            if not isinstance(res, dict) or not res.get("ok"):
                print_fn(f"  Extraction error: {res.get('error') if isinstance(res, dict) else 'unknown'}. Try again.")
                continue
            speech_ms = int(res.get("speech_ms") or 0)
            if speech_ms < us["min_speech_ms"]:
                print_fn("  Didn't catch enough speech — speak slightly louder and try again.")
                continue
            heard = normalize_passphrase(res.get("transcript") or "")
            emb = res.get("embedding")
            ok_phrase, reason = _validate_enroll_phrase(heard)
            if not ok_phrase:
                print_fn(f"  Rejected: {reason}")
                continue
            if not isinstance(emb, list) or not emb:
                print_fn("  Missing speaker embedding — try again.")
                continue
            transcripts.append(heard)
            embeddings.append([float(x) for x in emb])
            print_fn(f"  Take {take_idx}/3 captured ({speech_ms} ms).")
            break

    # Step 3: Display heard variants for explicit approval + calibrate centroid/threshold.
    print_fn("\nStep 3/4: Review recognized phrase variants & calibrate voiceprint...")
    variants = list(dict.fromkeys(transcripts))
    for i, var in enumerate(variants, 1):
        print_fn(f"  Variant {i}: \"{var}\"")
    ans = (input_fn("Accept these recognized phrase variant(s)? [Y/n]: ") or "").strip().lower()
    if ans in ("n", "no"):
        print_fn("Enrollment cancelled — nothing was saved.")
        return 1

    try:
        centroid, threshold = calibrate_voiceprint(
            embeddings,
            lo=us["threshold_min"],
            hi=us["threshold_max"],
        )
    except ValueError as exc:
        print_fn(f"Calibration failed: {exc}")
        return 1
    hashes = [hash_passphrase(v) for v in variants]
    print_fn(f"  Voiceprint calibrated (dim={len(centroid)}, threshold={threshold:.3f}).")

    # Step 4: Mandatory live dry-run verification before saving!
    print_fn("\nStep 4/4: Live dry-run verification (required before saving)...")
    dry_passed = False
    for attempt in range(1, 4):
        pcm = (
            capture_fn(4)
            if capture_fn is not None
            else _capture_interactive_take(
                cfg,
                prompt_start=f"  Dry-run {attempt}/3 — Press Enter to start: ",
                prompt_stop="  Listening… speak your phrase, then press Enter to stop: ",
                max_s=us["max_hold_s"],
                input_fn=input_fn,
                print_fn=print_fn,
            )
        )
        t0 = time.monotonic()
        try:
            res = ext(pcm)
        finally:
            if isinstance(pcm, bytearray):
                _zero_bytearray(pcm)
        elapsed_ms = int(res.get("elapsed_ms") or ((time.monotonic() - t0) * 1000)) if isinstance(res, dict) else 0
        if not isinstance(res, dict) or not res.get("ok"):
            print_fn("  Dry-run failed: voice service error. Retrying...")
            continue
        heard = normalize_passphrase(res.get("transcript") or "")
        emb = res.get("embedding") or []
        p_ok = verify_passphrase(heard, hashes)
        sim = cosine_similarity(emb, centroid)
        v_ok = bool(emb and sim >= threshold)
        print_fn(
            f"  Latency: {elapsed_ms} ms | Phrase: {'✓' if p_ok else '✗'} | "
            f"Voiceprint: {sim:.3f} >= {threshold:.3f} {'✓' if v_ok else '✗'}"
        )
        if p_ok and v_ok:
            dry_passed = True
            break
        print_fn("  Verification did not pass — try again.")

    if not dry_passed:
        print_fn("Dry-run verification failed — profile was NOT saved.")
        return 1

    now = time.time()
    word_count = len(variants[0].split())
    profile = {
        "version": 1,
        "user": _current_username(),
        "created_at": now,
        "updated_at": now,
        "passphrase_hashes": hashes,
        "centroid": centroid,
        "dim": len(centroid),
        "threshold": threshold,
        "max_fails": us["max_fails"],
        "word_count": word_count,
        "speaker_model": _SPEAKER_MODEL_NAME,
    }
    saved_path = _save_user_profile(profile)
    _reset_fail_state()
    _update_user_config({("unlock", "enabled"): True})
    if isinstance(cfg, dict):
        cfg.setdefault("unlock", {})["enabled"] = True

    print_fn(f"\nSaved encrypted-hash voice profile to {saved_path} (mode 0600) and enabled [unlock].")
    print_fn("Next steps:")
    print_fn("  1. Install native lock screen UI:  fogg unlock install-lock-ui")
    print_fn("  2. Install PAM configs (sudo):     fogg unlock install-pam")
    return 0


def _run_test(cfg, *, input_fn=input, print_fn=print, capture_fn=None, extract_fn=None) -> int:
    profile = _read_user_profile()
    if not profile:
        print_fn("No voice unlock profile enrolled. Run `fogg unlock enroll` first.")
        return 1
    us = unlock_settings(cfg)
    pcm = (
        capture_fn()
        if capture_fn is not None
        else _capture_interactive_take(
            cfg,
            prompt_start="Press Enter to start live test: ",
            prompt_stop="Listening… speak your phrase, then press Enter to stop: ",
            max_s=us["max_hold_s"],
            input_fn=input_fn,
            print_fn=print_fn,
        )
    )
    ext = extract_fn or (lambda buf: _post_unlock_extract(cfg, buf))
    t0 = time.monotonic()
    try:
        res = ext(pcm)
    finally:
        if isinstance(pcm, bytearray):
            _zero_bytearray(pcm)
    if not isinstance(res, dict) or not res.get("ok"):
        print_fn(f"Test failed: {res.get('error') if isinstance(res, dict) else 'service error'}")
        return 1
    elapsed_ms = int(res.get("elapsed_ms") or ((time.monotonic() - t0) * 1000))
    heard = normalize_passphrase(res.get("transcript") or "")
    emb = res.get("embedding") or []
    threshold = float(profile.get("threshold", 0.70))
    p_ok = verify_passphrase(heard, profile.get("passphrase_hashes") or [])
    sim = cosine_similarity(emb, profile.get("centroid") or [])
    v_ok = bool(emb and sim >= threshold)
    print_fn(
        f"Latency: {elapsed_ms} ms | Phrase: {'✓' if p_ok else '✗'} | "
        f"Voiceprint: {sim:.3f} / {threshold:.3f} {'✓' if v_ok else '✗'}"
    )
    return 0 if (p_ok and v_ok) else 1


def _run_status(cfg, *, as_json: bool = False, print_fn=print) -> int:
    us = unlock_settings(cfg)
    profile = _read_user_profile()
    fail_st = _read_fail_state()
    model_p = _speaker_model_path(cfg)
    health = _query_stt_health(cfg, timeout=0.6)
    user = _current_username()
    pam_lock = os.path.isfile("/etc/pam.d/omarchy-lock-voice")
    pam_sudo = False
    pam_polkit = False
    for pth, flag_name in (("/etc/pam.d/sudo", "sudo"), ("/etc/pam.d/polkit-1", "polkit")):
        try:
            with open(pth, encoding="utf-8", errors="replace") as fh:
                has_line = "fogg-pam-voice-verify" in fh.read()
            if flag_name == "sudo":
                pam_sudo = has_line
            else:
                pam_polkit = has_line
        except OSError:
            pass
    lock_ui_dir = os.path.expanduser(f"~/.config/omarchy/plugins/{user}.lock")
    lock_ui_installed = os.path.isfile(os.path.join(lock_ui_dir, "VoiceIndicator.qml"))

    info = {
        "enabled": us["enabled"],
        "sudo_enabled": us["sudo"],
        "polkit_enabled": us["polkit"],
        "max_fails": us["max_fails"],
        "error_color": us["error_color"],
        "enrolled": profile is not None,
        "profile_dim": int(profile.get("dim", 0)) if profile else 0,
        "profile_threshold": float(profile.get("threshold", 0.0)) if profile else 0.0,
        "profile_word_count": int(profile.get("word_count", 0)) if profile else 0,
        "fails": fail_st["fails"],
        "paused": fail_st["paused"],
        "speaker_model_present": os.path.isfile(model_p),
        "speaker_model_path": model_p,
        "stt_ready": bool(health and health.get("ready")),
        "speaker_ready": bool(health and health.get("speaker_ready")),
        "speaker_loaded": bool(health and health.get("speaker_loaded")),
        "pam_lock_configured": pam_lock,
        "pam_sudo_configured": pam_sudo,
        "pam_polkit_configured": pam_polkit,
        "lock_ui_installed": lock_ui_installed,
    }
    if as_json:
        print_fn(json.dumps(info, indent=2))
        return 0

    print_fn(f"Voice Unlock:   {'enabled' if info['enabled'] else 'disabled'} (sudo={'on' if info['sudo_enabled'] else 'off'}, polkit={'on' if info['polkit_enabled'] else 'off'})")
    if info["enrolled"]:
        print_fn(f"Profile:        enrolled ({info['profile_word_count']} words, dim={info['profile_dim']}, threshold={info['profile_threshold']:.3f})")
    else:
        print_fn("Profile:        not enrolled (run `fogg unlock enroll`)")
    print_fn(f"Lockout:        {info['fails']}/{info['max_fails']} misses ({'PAUSED' if info['paused'] else 'active'})")
    print_fn(f"Speaker model:  {'present' if info['speaker_model_present'] else 'missing'} (STT speaker_ready={info['speaker_ready']})")
    print_fn(f"PAM config:     lock={'yes' if pam_lock else 'no'}, sudo={'yes' if pam_sudo else 'no'}, polkit={'yes' if pam_polkit else 'no'}")
    print_fn(f"Lock screen UI: {'installed' if lock_ui_installed else 'not installed'}")
    return 0


def _run_install_lock_ui(argv: list[str], *, print_fn=print) -> int:
    patcher = os.path.join(_here_dir(), "lock", "patch_lock_plugin.py")
    if not os.path.isfile(patcher):
        print_fn(f"Error: lock UI patcher not found at {patcher}")
        return 1
    pass_args = list(argv) if argv else ["--apply"]
    r = subprocess.run([sys.executable, patcher, *pass_args])
    return int(r.returncode)


def _run_install_pam(cfg, argv: list[str], *, print_fn=print, input_fn=input) -> int:
    dry_run = "--dry-run" in argv
    auto_yes = "--yes" in argv or "-y" in argv
    with_sudo = "--no-sudo" not in argv
    with_polkit = "--no-polkit" not in argv

    profile = _read_user_profile()
    if not profile:
        print_fn("Error: No voice unlock profile enrolled. Run `fogg unlock enroll` first.")
        return 1
    user = _current_username()
    if not _USER_RE.fullmatch(user):
        print_fn(f"Error: Unsupported username: {user!r}")
        return 1

    verify_bin = _pam_verify_bin()
    profile_src = _user_profile_path()
    ts = time.strftime("%Y%m%d-%H%M%S")

    print_fn("PAM installation plan:")
    print_fn(f"  - PAM helper binary: {verify_bin} (root:root, non-writable)")
    print_fn(f"  - Install root-owned profile: {_VOICE_VAR_DIR}/{user}.json (0600)")
    print_fn("  - Write /etc/pam.d/omarchy-lock-voice (0644)")
    if with_sudo:
        print_fn(f"  - Backup /etc/pam.d/sudo -> /etc/pam.d/sudo.fogg-bak-{ts} and enable voice auth")
    if with_polkit:
        print_fn(f"  - Backup /etc/pam.d/polkit-1 -> /etc/pam.d/polkit-1.fogg-bak-{ts} and enable voice auth")
    if dry_run:
        print_fn("\n--dry-run: no system files modified.\n")
        print_fn(_pam_snippet_text(verify_bin))
        return 0

    helper_ok, helper_err = _verify_root_pam_helper(verify_bin)
    if not helper_ok:
        print_fn(f"Error: {helper_err}")
        return 1

    if not auto_yes:
        ans = (input_fn("Proceed with sudo to install PAM configuration? [y/N]: ") or "").strip().lower()
        if ans not in ("y", "yes"):
            print_fn("Cancelled.")
            return 1

    lock_content = _pam_lock_file_content(verify_bin)
    sudo_line = _pam_service_line("sudo", verify_bin)
    polkit_line = _pam_service_line("polkit", verify_bin)

    script = (
        "import os, shutil, stat, sys\n"
        f"verify_bin = {verify_bin!r}\n"
        f"voice_dir = {_VOICE_VAR_DIR!r}\n"
        f"user = {user!r}\n"
        f"profile_src = {profile_src!r}\n"
        f"ts = {ts!r}\n"
        f"lock_content = {lock_content!r}\n"
        f"sudo_line = {sudo_line!r}\n"
        f"polkit_line = {polkit_line!r}\n"
        f"with_sudo = {with_sudo!r}\n"
        f"with_polkit = {with_polkit!r}\n"
        f"marker = {_PAM_MARKER!r}\n"
        f"begin_tag = {_PAM_BLOCK_BEGIN!r}\n"
        f"end_tag = {_PAM_BLOCK_END!r}\n"
        "hst = os.lstat(verify_bin)\n"
        "if stat.S_ISLNK(hst.st_mode) or not stat.S_ISREG(hst.st_mode) or hst.st_uid != 0 or (hst.st_mode & 0o022) != 0 or (hst.st_mode & 0o111) == 0:\n"
        "    sys.exit('Refusing unsafe PAM helper binary')\n"
        "def strip_block(text):\n"
        "    out, inside = [], False\n"
        "    for l in text.splitlines(keepends=True):\n"
        "        s = l.strip()\n"
        "        if s == begin_tag: inside = True; continue\n"
        "        if inside:\n"
        "            if s == end_tag: inside = False\n"
        "            continue\n"
        "        if marker in l: continue\n"
        "        out.append(l)\n"
        "    return out\n"
        "def patch(text, line):\n"
        "    lines = strip_block(text)\n"
        "    idx = 0\n"
        "    for i, l in enumerate(lines):\n"
        "        s = l.strip()\n"
        "        if not s or s.startswith('#'): idx = i + 1; continue\n"
        "        break\n"
        "    lines[idx:idx] = [begin_tag + '\\n', line + '\\n', end_tag + '\\n']\n"
        "    out = ''.join(lines)\n"
        "    return out if out.endswith('\\n') else out + '\\n'\n"
        "os.makedirs(voice_dir, mode=0o700, exist_ok=True)\n"
        "os.chmod(voice_dir, 0o700)\n"
        "os.chown(voice_dir, 0, 0)\n"
        "dst_prof = os.path.join(voice_dir, f'{user}.json')\n"
        "tmp_prof = f'{dst_prof}.{os.getpid()}.tmp'\n"
        "sfd = os.open(profile_src, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))\n"
        "with os.fdopen(sfd, 'rb') as sf: prof_bytes = sf.read()\n"
        "dfd = os.open(tmp_prof, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)\n"
        "os.fchown(dfd, 0, 0)\n"
        "os.fchmod(dfd, 0o600)\n"
        "with os.fdopen(dfd, 'wb') as df: df.write(prof_bytes)\n"
        "os.replace(tmp_prof, dst_prof)\n"
        "with open('/etc/pam.d/omarchy-lock-voice.tmp', 'w', encoding='utf-8') as f: f.write(lock_content)\n"
        "os.chmod('/etc/pam.d/omarchy-lock-voice.tmp', 0o644)\n"
        "os.replace('/etc/pam.d/omarchy-lock-voice.tmp', '/etc/pam.d/omarchy-lock-voice')\n"
        "if with_sudo and os.path.isfile('/etc/pam.d/sudo'):\n"
        "    shutil.copy2('/etc/pam.d/sudo', f'/etc/pam.d/sudo.fogg-bak-{ts}')\n"
        "    with open('/etc/pam.d/sudo', encoding='utf-8') as f: old = f.read()\n"
        "    with open('/etc/pam.d/sudo.tmp', 'w', encoding='utf-8') as f: f.write(patch(old, sudo_line))\n"
        "    os.chmod('/etc/pam.d/sudo.tmp', 0o644)\n"
        "    os.replace('/etc/pam.d/sudo.tmp', '/etc/pam.d/sudo')\n"
        "if with_polkit:\n"
        "    if not os.path.isfile('/etc/pam.d/polkit-1') and os.path.isfile('/usr/lib/pam.d/polkit-1'):\n"
        "        shutil.copy2('/usr/lib/pam.d/polkit-1', '/etc/pam.d/polkit-1')\n"
        "    if os.path.isfile('/etc/pam.d/polkit-1'):\n"
        "        shutil.copy2('/etc/pam.d/polkit-1', f'/etc/pam.d/polkit-1.fogg-bak-{ts}')\n"
        "        with open('/etc/pam.d/polkit-1', encoding='utf-8') as f: old = f.read()\n"
        "        with open('/etc/pam.d/polkit-1.tmp', 'w', encoding='utf-8') as f: f.write(patch(old, polkit_line))\n"
        "        os.chmod('/etc/pam.d/polkit-1.tmp', 0o644)\n"
        "        os.replace('/etc/pam.d/polkit-1.tmp', '/etc/pam.d/polkit-1')\n"
    )
    r = subprocess.run(["sudo", "/usr/bin/python3", "-IS", "-c", script])
    if r.returncode != 0:
        print_fn("PAM installation failed.")
        return int(r.returncode)
    print_fn("PAM voice unlock configuration installed cleanly.")
    return 0


def _run_remove(cfg, argv: list[str], *, print_fn=print) -> int:
    """Cleanly remove Voice Unlock profile, runtime files, config flag, and optional PAM/lock UI hooks."""
    remove_pam = "--pam" in argv
    remove_lock_ui = "--lock-ui" in argv

    cmd_unlock_cancel(cfg)
    try:
        _update_user_config({("unlock", "enabled"): False})
    except Exception:
        pass
    if isinstance(cfg, dict):
        cfg.setdefault("unlock", {})["enabled"] = False

    for fp in (_user_profile_path(), _fail_state_path(), _fail_lock_path()):
        try:
            os.unlink(fp)
        except OSError:
            pass

    handoff = _pam_handoff_dir()
    try:
        os.unlink(os.path.join(handoff, "unlock_nonce.json"))
    except OSError:
        pass
    _cleanup_expired_sudo_embeddings(max_age_s=-1.0)

    if remove_lock_ui:
        _run_install_lock_ui(["--revert"], print_fn=print_fn)

    if remove_pam:
        user = _current_username()
        ts = time.strftime("%Y%m%d-%H%M%S")
        script = (
            "import os, shutil\n"
            f"user = {user!r}\n"
            f"ts = {ts!r}\n"
            f"marker = {_PAM_MARKER!r}\n"
            f"begin_tag = {_PAM_BLOCK_BEGIN!r}\n"
            f"end_tag = {_PAM_BLOCK_END!r}\n"
            "def strip_block(text):\n"
            "    out, inside = [], False\n"
            "    for l in text.splitlines(keepends=True):\n"
            "        s = l.strip()\n"
            "        if s == begin_tag: inside = True; continue\n"
            "        if inside:\n"
            "            if s == end_tag: inside = False\n"
            "            continue\n"
            "        if marker in l: continue\n"
            "        out.append(l)\n"
            "    return ''.join(out)\n"
            "for p in ('/etc/pam.d/sudo', '/etc/pam.d/polkit-1'):\n"
            "    if os.path.isfile(p):\n"
            "        with open(p, encoding='utf-8') as f: old = f.read()\n"
            "        cleaned = strip_block(old)\n"
            "        if cleaned != old:\n"
            "            shutil.copy2(p, f'{p}.fogg-bak-{ts}')\n"
            "            with open(p + '.tmp', 'w', encoding='utf-8') as f: f.write(cleaned)\n"
            "            os.chmod(p + '.tmp', 0o644)\n"
            "            os.replace(p + '.tmp', p)\n"
            "for p in ('/etc/pam.d/omarchy-lock-voice', "
            f"'{_VOICE_VAR_DIR}/' + user + '.json', '{_VOICE_VAR_DIR}/' + user + '.state.json', "
            f"'{_VOICE_VAR_DIR}/' + user + '.state.lock'):\n"
            "    try: os.unlink(p)\n"
            "    except OSError: pass\n"
        )
        r = subprocess.run(["sudo", "/usr/bin/python3", "-IS", "-c", script])
        if r.returncode != 0:
            print_fn("Warning: PAM rollback via sudo failed.")
            return int(r.returncode)

    print_fn("Voice unlock profile removed and disabled.")
    return 0


def _run_reset_fails(argv: list[str], *, print_fn=print) -> int:
    _reset_fail_state()
    user = _current_username()
    root_state = os.path.join(_VOICE_VAR_DIR, f"{user}.state.json")
    root_lock = os.path.join(_VOICE_VAR_DIR, f"{user}.state.lock")
    if os.geteuid() == 0 and os.path.isdir(_VOICE_VAR_DIR):
        lfd = -1
        try:
            lfd = os.open(root_lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.fchmod(lfd, 0o600)
            fcntl.flock(lfd, fcntl.LOCK_EX)
            _write_private_json_atomic(root_state, {"fails": 0, "paused": False, "updated_at": time.time()}, mode=0o600)
        except OSError:
            pass
        finally:
            if lfd >= 0:
                try:
                    os.close(lfd)
                except OSError:
                    pass
    elif "--sudo" in argv:
        script = (
            "import fcntl, json, os, secrets, time\n"
            f"p = {root_state!r}\n"
            f"lp = {root_lock!r}\n"
            "if os.path.isdir(os.path.dirname(p)):\n"
            "    lfd = os.open(lp, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)\n"
            "    try:\n"
            "        os.fchown(lfd, 0, 0)\n"
            "        os.fchmod(lfd, 0o600)\n"
            "        fcntl.flock(lfd, fcntl.LOCK_EX)\n"
            "        tmp = f'{p}.{os.getpid()}.{secrets.token_hex(6)}.part'\n"
            "        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)\n"
            "        try:\n"
            "            os.fchown(fd, 0, 0)\n"
            "            os.fchmod(fd, 0o600)\n"
            "            with os.fdopen(fd, 'w', encoding='utf-8') as f:\n"
            "                json.dump({'fails': 0, 'paused': False, 'updated_at': time.time()}, f)\n"
            "        except BaseException:\n"
            "            try: os.unlink(tmp)\n"
            "            except OSError: pass\n"
            "            raise\n"
            "        os.replace(tmp, p)\n"
            "    finally:\n"
            "        os.close(lfd)\n"
        )
        subprocess.run(["sudo", "/usr/bin/python3", "-IS", "-c", script])
    if "--quiet" not in argv:
        print_fn("Voice unlock fail counter reset.")
    return 0


def cmd_unlock(cfg, argv: list[str]) -> int:
    """CLI entrypoint for `fogg unlock <subcommand>`."""
    sub = (argv[0] if argv else "status").strip().lower()
    rest = list(argv[1:])

    if sub == "status":
        return _run_status(cfg, as_json=("--json" in rest))
    if sub == "enroll":
        return _run_enroll(cfg)
    if sub == "test":
        return _run_test(cfg)
    if sub == "enable":
        if not _has_enrolled_profile():
            print("No voice unlock profile enrolled. Run `fogg unlock enroll` first.", file=sys.stderr)
            return 1
        _update_user_config({("unlock", "enabled"): True})
        if isinstance(cfg, dict):
            cfg.setdefault("unlock", {})["enabled"] = True
        print("Voice unlock enabled.")
        return 0
    if sub == "disable":
        cmd_unlock_cancel(cfg)
        _update_user_config({("unlock", "enabled"): False})
        if isinstance(cfg, dict):
            cfg.setdefault("unlock", {})["enabled"] = False
        print("Voice unlock disabled.")
        return 0
    if sub == "cancel":
        return cmd_unlock_cancel(cfg)
    if sub == "remove":
        return _run_remove(cfg, rest)
    if sub == "reset-fails":
        return _run_reset_fails(rest)
    if sub == "pam-snippet":
        print(_pam_snippet_text(_pam_verify_bin()))
        return 0
    if sub == "install-lock-ui":
        return _run_install_lock_ui(rest)
    if sub == "install-pam":
        return _run_install_pam(cfg, rest)

    print(
        "Usage: fogg unlock enroll|status|test|enable|disable|remove|reset-fails|"
        "pam-snippet|install-lock-ui|install-pam|cancel",
        file=sys.stderr,
    )
    return 1
