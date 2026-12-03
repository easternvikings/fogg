"""Pure-Python state machine, live check matcher, fast-path command parser, and IPC
for fogg's voice-guided Setup Wizard.

Intentionally stdlib-only (no GTK, no fogg import) so every check rule, step script,
voice command, log tailer, and IPC round-trip is cleanly unit-testable.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import time
from typing import Any, Callable


# ----------------------------------------------------------------- schema --


STEP_IDS: tuple[str, ...] = (
    "welcome",
    "model",
    "talk",
    "voice",
    "music",
    "vocab",
    "safety",
    "t3code",
)


@dataclasses.dataclass(frozen=True)
class Check:
    id: str
    step: str
    prompt: str
    tip: str


CHECKS: tuple[Check, ...] = (
    Check(
        id="ptt",
        step="talk",
        prompt='Hold {key} and ask "what time is it?"',
        tip="Hold {key}, speak a short question, then release — or tap once to latch.",
    ),
    Check(
        id="wake",
        step="voice",
        prompt='Say "Fogg, what\'s the capital of Australia?"',
        tip='Say "Fogg", pause a beat, then ask your question — no key needed.',
    ),
    Check(
        id="followup",
        step="voice",
        prompt="Ask a follow-up without saying Fogg",
        tip="Right after Fogg finishes answering, speak while the ring around the orb is lit.",
    ),
    Check(
        id="action",
        step="safety",
        prompt='Say "volume down"',
        tip='Try a simple desktop command like "volume down" or "open Files".',
    ),
)

CHECK_BY_ID: dict[str, Check] = {c.id: c for c in CHECKS}

STEP_SCRIPTS: dict[str, str] = {
    "welcome_ok": "Hi, I'm Fogg. Setup takes about two minutes, and everything I need is running.",
    "welcome_fix": "Hi, I'm Fogg. {n} {noun} need starting — press Fix all.",
    "welcome_fixed": "All running.",
    "model": "Pick the model that does my thinking. Claude Code needs no key.",
    "model_ok": "Model's answering.",
    "talk": "This is your talk key: {key}. Hold it, ask me the time, and let go.",
    "talk_missing": "You don't have a talk key yet. Press Install to bind {key}.",
    "ptt_ok": "Got it. From here you can say next instead of clicking.",
    "voice": "Set how fast I talk, and turn on hands-free if you want to call me by name.",
    "wake_enabled": "Now say: Fogg, what's the capital of Australia?",
    "wake_ok_caption": "Ask a follow-up — no name needed while the ring is lit.",
    "followup_ok": "That's a follow-up.",
    "music": "Pick where I should play music by default, like YouTube, cliamp, or Spotify.",
    "vocab": "Add names and words I should spell right, or skip this.",
    "safety": "Simple actions I just do. Try one — say: volume down.",
    "action_ok": "Done. Anything risky, I ask first and wait for your yes.",
    "t3code": "Last step. T3 Code lets me build new skills when you ask.",
    "finish": "You're set up. Say open setup wizard any time to come back.",
}

CHEAT_SHEET: tuple[tuple[str, str], ...] = (
    ("Talk key or wake", 'Hold your talk key or say "Fogg …"'),
    ("Follow-ups", 'Keep talking after an answer · "stay with me" / "that\'s all"'),
    ("Desktop", '"volume down", "open Files", "switch to Chromium", "mute mic"'),
    ("Screen & clipboard", '"what\'s on my screen?", "summarize what I copied"'),
    ("Notes & timers", '"note down …", "set a 5 minute timer", "watch cargo"'),
    ("Voice settings", '"open Fogg settings", "use YouTube for music", "use Gemini"'),
)

ROUTE_LABELS: dict[str, str] = {
    "answer": "answer",
    "web_answer": "web lookup",
    "open_app": "open app",
    "open_url": "open url",
    "web_search": "web search",
    "volume": "volume",
    "media": "media",
    "music_player": "music player",
    "media_check": "media check",
    "audio_duck": "audio duck",
    "device": "device",
    "nightlight": "night light",
    "windows": "windows",
    "window": "window",
    "workspace": "workspace",
    "vision": "vision",
    "notes": "notes",
    "timer": "timer",
    "reminder": "reminder",
    "screenshot": "screenshot",
    "clipboard": "clipboard",
    "watch": "watcher",
    "logs": "logs",
    "harness": "agent",
    "stay": "stay",
    "wake_word": "wake word",
    "voice": "voice",
    "model": "model",
    "setup_wizard": "setup wizard",
    "bug_report": "bug report",
    "type": "type",
    "terminal": "terminal",
    "ignore": "ignored",
}

DESK_CONTROL_ROUTES = frozenset({"volume", "media", "device", "nightlight", "audio_duck", "music_player"})
DESK_APP_ROUTES = frozenset({"open_app", "windows", "workspace", "window", "open_url"})

_HARNESS_APP_RE = re.compile(r"\b(?:open|launch|start|switch\s+to|focus)\b", re.I)
_HARNESS_CTRL_RE = re.compile(r"\b(?:volume|louder|quieter|mute|unmute|turn\s+(?:it\s+)?(?:up|down))\b", re.I)


# ---------------------------------------------------------------- effects --


@dataclasses.dataclass(frozen=True)
class Say:
    text: str
    spoken: bool = True


@dataclasses.dataclass(frozen=True)
class Trace:
    heard: str
    action: str
    status: str  # "live" | "thinking" | "ok" | "err"
    latency_ms: int | None = None


@dataclasses.dataclass(frozen=True)
class CheckState:
    id: str
    status: str  # "pending" | "passed" | "skipped" | "warn"
    detail: str = ""
    show_model_link: bool = False


@dataclasses.dataclass(frozen=True)
class Navigate:
    step: str  # one of STEP_IDS or "finish"


@dataclasses.dataclass(frozen=True)
class Run:
    action: str  # "fix" | "enable_wake" | "start_voice" | "install_key" | "test_voice" | "test_model" | "recheck" | "save_close" | "mute" | "unmute" | "pulse"
    target: str = ""


Effect = Say | Trace | CheckState | Navigate | Run


# ------------------------------------------------------------- turn model --


@dataclasses.dataclass(frozen=True)
class Turn:
    heard: str
    via: str  # "key" | "wake" | "follow"
    routes: tuple[str, ...]
    did: tuple[dict[str, Any], ...]
    ok: bool
    answer: str
    barged: bool
    fast: bool
    ignored: bool
    error: str = ""
    model_ms: int | None = None


def pretty_did_label(did: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> str:
    """Compact summary like 'volume · lower' or 'open app · Files'."""
    parts: list[str] = []
    for item in did or ():
        if not isinstance(item, dict):
            continue
        route = str(item.get("route") or "").strip()
        if not route:
            continue
        base = ROUTE_LABELS.get(route, route.replace("_", " "))
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        detail = ""
        for k in ("change", "action", "name", "player", "command", "op", "control", "duration", "state", "mode"):
            v = args.get(k)
            if v is not None and str(v).strip():
                detail = str(v).strip()
                break
        if route == "answer":
            txt = str(args.get("text") or item.get("answer") or "").strip()
            detail = (txt[:36] + "…") if len(txt) > 36 else txt
        parts.append(f"{base} · {detail}" if detail else base)
    return " + ".join(parts[:2]) or "handled"


def normalize_entry(entry: dict[str, Any], *, followup_seen_recently: bool = False) -> Turn:
    """Normalize a raw JSON entry from `~/.local/state/fogg/log.jsonl` into a Turn."""
    if not isinstance(entry, dict):
        return Turn("", "key", (), (), False, "", False, False, True)
    heard = str(entry.get("heard") or "").strip()
    raw_did = entry.get("did")
    did_list = [d for d in raw_did if isinstance(d, dict)] if isinstance(raw_did, list) else []
    routes = tuple(str(d.get("route") or "").strip() for d in did_list if d.get("route"))

    raw_via = str(entry.get("via") or "").strip().lower()
    if raw_via in ("key", "wake", "follow"):
        via = raw_via
    elif entry.get("wake"):
        via = "follow" if followup_seen_recently else "wake"
    else:
        via = "key"

    top_err = str(entry.get("error") or "").strip()
    did_err = next((str(d.get("error")).strip() for d in did_list if d.get("error")), "")
    error = top_err or did_err
    ok = bool(did_list) and not error

    answer = ""
    for d in did_list:
        if d.get("answer"):
            answer = str(d["answer"]).strip()
            break
        args = d.get("args") if isinstance(d.get("args"), dict) else {}
        if d.get("route") == "answer" and args.get("text"):
            answer = str(args["text"]).strip()
            break

    ignored = bool(
        entry.get("announce")
        or entry.get("interrupted")
        or entry.get("cancelled")
        or entry.get("guide")
        or heard.startswith("(")
        or (routes and all(r == "ignore" for r in routes))
    )
    raw_ms = entry.get("model_ms")
    model_ms = int(raw_ms) if isinstance(raw_ms, (int, float)) else None

    return Turn(
        heard=heard,
        via=via,
        routes=routes,
        did=tuple(did_list),
        ok=ok,
        answer=answer,
        barged=bool(entry.get("barged_in")),
        fast=bool(entry.get("fast")),
        ignored=ignored,
        error=error,
        model_ms=model_ms,
    )


# --------------------------------------------------------------- log tail --


class LogTail:
    """Offset-based JSONL tailer safe against missing files, partial lines, and truncation."""

    def __init__(self, filepath: str, *, start_at_end: bool = True) -> None:
        self.path = filepath
        self._offset = 0
        self._buf = ""
        self._inode: int | None = None
        if start_at_end:
            self.seek_end()

    def seek_end(self) -> None:
        self._buf = ""
        try:
            st = os.stat(self.path)
            self._offset = st.st_size
            self._inode = st.st_ino
        except OSError:
            self._offset = 0
            self._inode = None

    def poll(self) -> list[dict[str, Any]]:
        try:
            st = os.stat(self.path)
        except OSError:
            self._offset = 0
            self._buf = ""
            self._inode = None
            return []

        if self._inode is not None and st.st_ino != self._inode:
            self._offset = 0
            self._buf = ""
        elif st.st_size < self._offset:
            self._offset = 0
            self._buf = ""
        self._inode = st.st_ino

        if st.st_size == self._offset:
            return []

        try:
            with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
                self._offset = fh.tell()
        except OSError:
            return []

        if not chunk:
            return []

        data = self._buf + chunk
        lines = data.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._buf = lines.pop()
        else:
            self._buf = ""

        out: list[dict[str, Any]] = []
        for raw in lines:
            s = raw.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    out.append(obj)
            except ValueError:
                continue
        return out


# ---------------------------------------------------------- check matcher --


def _turn_has_desktop_action(turn: Turn) -> bool:
    for d in turn.did:
        route = str(d.get("route") or "")
        if route in DESK_CONTROL_ROUTES or route in DESK_APP_ROUTES:
            return True
        if route == "harness":
            args = d.get("args") if isinstance(d.get("args"), dict) else {}
            blob = f"{turn.heard} {args.get('task', '')}"
            if _HARNESS_CTRL_RE.search(blob) or _HARNESS_APP_RE.search(blob):
                return True
    return False


def match_checks(turn: Turn, pending: set[str] | frozenset[str]) -> set[str]:
    """Return every pending check id satisfied by `turn`.

    `setup_wizard` turns prove `ptt` / `wake` work (saying 'next' proves the mic/key),
    but never count for the `action` desktop-control check.
    """
    if turn.ignored or not turn.ok:
        return set()
    passed: set[str] = set()
    if "ptt" in pending and turn.via == "key" and bool(turn.heard):
        passed.add("ptt")
    if "wake" in pending and turn.via == "wake":
        passed.add("wake")
    if "followup" in pending and turn.via == "follow":
        passed.add("followup")
    if "action" in pending:
        is_wizard_only = bool(turn.routes) and all(r == "setup_wizard" for r in turn.routes)
        if not is_wizard_only and _turn_has_desktop_action(turn):
            passed.add("action")
    return passed


# ------------------------------------------------------- fast-path parser --


_STEP_ALIASES: dict[str, str] = {
    "welcome": "welcome",
    "ready": "welcome",
    "system": "welcome",
    "model": "model",
    "provider": "model",
    "brain": "model",
    "talk": "talk",
    "talk key": "talk",
    "key": "talk",
    "voice": "voice",
    "wake": "voice",
    "hands free": "voice",
    "speech": "voice",
    "music": "music",
    "music player": "music",
    "player": "music",
    "media": "music",
    "vocab": "vocab",
    "vocabulary": "vocab",
    "words": "vocab",
    "safety": "safety",
    "actions": "safety",
    "keys": "safety",
    "t3": "t3code",
    "t3code": "t3code",
    "t3 code": "t3code",
}

_NUMBER_WORDS: dict[str, int] = {
    "1": 0, "one": 0, "first": 0,
    "2": 1, "two": 1, "second": 1,
    "3": 2, "three": 2, "third": 2,
    "4": 3, "four": 3, "fourth": 3,
    "5": 4, "five": 4, "fifth": 4,
    "6": 5, "six": 5, "sixth": 5,
    "7": 6, "seven": 6, "seventh": 6,
    "8": 7, "eight": 7, "eighth": 7,
}

# Explicit phrases that work even when the wizard window is not focused.
_ALWAYS_WIZARD_CMDS: dict[str, tuple[str, str]] = {
    "open setup wizard": ("open", ""),
    "open the setup wizard": ("open", ""),
    "open setup": ("open", ""),
    "run setup": ("open", ""),
    "open wizard": ("open", ""),
    "next step": ("next", ""),
    "previous step": ("back", ""),
    "skip this step": ("skip", ""),
    "skip step": ("skip", ""),
    "repeat that": ("repeat", ""),
    "mute guide": ("mute", ""),
    "mute the guide": ("mute", ""),
    "mute wizard": ("mute", ""),
    "unmute guide": ("unmute", ""),
    "unmute the guide": ("unmute", ""),
    "unmute wizard": ("unmute", ""),
    "fix everything": ("fix", ""),
    "start everything": ("fix", ""),
    "check again": ("recheck", ""),
    "turn on hands free": ("enable_wake", ""),
    "enable hands free": ("enable_wake", ""),
    "enable wake word": ("enable_wake", ""),
    "turn on wake word": ("enable_wake", ""),
    "start voice": ("start_voice", ""),
    "turn on your voice": ("start_voice", ""),
    "install talk key": ("install_key", ""),
    "install the talk key": ("install_key", ""),
    "bind talk key": ("install_key", ""),
    "test voice": ("test_voice", ""),
    "test the voice": ("test_voice", ""),
    "test model": ("test_model", ""),
    "test the model": ("test_model", ""),
    "finish setup": ("finish", ""),
    "close wizard": ("close", ""),
    "close the wizard": ("close", ""),
    "close setup": ("close", ""),
    "close setup wizard": ("close", ""),
}

# Bare short utterances active only while the Setup Wizard window is focused.
_FOCUSED_WIZARD_CMDS: dict[str, tuple[str, str]] = {
    "next": ("next", ""),
    "continue": ("next", ""),
    "back": ("back", ""),
    "go back": ("back", ""),
    "previous": ("back", ""),
    "skip": ("skip", ""),
    "skip this": ("skip", ""),
    "repeat": ("repeat", ""),
    "say that again": ("repeat", ""),
    "help": ("repeat", ""),
    "quiet": ("mute", ""),
    "be quiet": ("mute", ""),
    "fix it": ("fix", ""),
    "fix": ("fix", ""),
    "recheck": ("recheck", ""),
    "finish": ("finish", ""),
    "done": ("finish", ""),
    "i'm done": ("finish", ""),
    "im done": ("finish", ""),
}

_MEDIA_CONFLICT_CMDS = frozenset({"next", "skip", "back", "previous", "continue"})


def _strip_wake_and_politeness(text: str, wake_words: tuple[str, ...] | list[str]) -> str:
    s = str(text or "").strip().lower()
    s = s.replace("-", " ")
    s = re.sub(r"[^\w\s']", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return ""
    w_alts = sorted({str(w).strip().lower() for w in wake_words if str(w).strip()}, key=len, reverse=True)
    if w_alts:
        pat = r"^(?:(?:hey|ok|okay|hi)\s+)?(?:" + "|".join(re.escape(w) for w in w_alts) + r")(?:\s+|$)"
        s = re.sub(pat, "", s).strip()
    s = re.sub(r"^(?:please\s+)+", "", s)
    s = re.sub(r"(?:\s+please)+$", "", s)
    return s.strip()


def resolve_goto_target(target: str) -> str | None:
    """Resolve a step name, alias, or number (1-8) to one of STEP_IDS."""
    t = str(target or "").strip().lower().replace("-", " ")
    if not t:
        return None
    if t in _NUMBER_WORDS:
        idx = _NUMBER_WORDS[t]
        if 0 <= idx < len(STEP_IDS):
            return STEP_IDS[idx]
    if t in _STEP_ALIASES:
        return _STEP_ALIASES[t]
    return None


def match_wizard_command(
    heard: str,
    wake_words: tuple[str, ...] | list[str] = ("fogg", "fog"),
    *,
    allow_yes_for_wake: bool = False,
    wizard_focused: bool = True,
    current_check: str = "",
) -> tuple[str, str] | None:
    """Fast-path whole-utterance matcher for Setup Wizard voice commands.

    Matches concise whole utterances (<= 6 words after stripping wake word and 'please').
    Bare words require the wizard window to be focused, media-conflicting words are
    suppressed while the `action` check is pending, and bare 'open <app>' is never hijacked.
    """
    cleaned = _strip_wake_and_politeness(heard, wake_words)
    if not cleaned:
        return None
    words = cleaned.split()
    if len(words) > 6:
        return None

    if allow_yes_for_wake and cleaned in ("yes", "yeah", "yep", "sure", "okay", "ok"):
        return ("enable_wake", "")

    if cleaned in _ALWAYS_WIZARD_CMDS:
        return _ALWAYS_WIZARD_CMDS[cleaned]

    if wizard_focused and cleaned in _FOCUSED_WIZARD_CMDS:
        if current_check == "action" and cleaned in _MEDIA_CONFLICT_CMDS:
            return None
        return _FOCUSED_WIZARD_CMDS[cleaned]

    # Dynamic step navigation: "step three", "go to model", "go to the voice step"
    m_num = re.match(r"^(?:go\s+to\s+)?step\s+(\w+)$", cleaned)
    if m_num:
        step = resolve_goto_target(m_num.group(1))
        if step:
            return ("goto", step)

    m_step = re.match(r"^(?:go\s+to\s+)(?:the\s+)?(.+?)(?:\s+(?:step|page|tab))?$", cleaned)
    if not m_step:
        m_step = re.match(r"^(?:open|show)\s+(?:the\s+)?(.+?)\s+(?:step|page|tab)$", cleaned)
    if m_step:
        step = resolve_goto_target(m_step.group(1).strip())
        if step:
            return ("goto", step)

    return None


# --------------------------------------------------------------- progress --


def default_progress() -> dict[str, Any]:
    return {
        "version": 2,
        "checks": {},
        "guide_voice": True,
        "last_step": "welcome",
    }


def load_progress(filepath: str, *, legacy_path: str = "") -> dict[str, Any]:
    base = default_progress()
    if os.path.isfile(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                base.update(raw)
        except (OSError, ValueError):
            pass
        return base

    # Carry over `guide_voice` from old first_light.json once and remove it.
    if legacy_path and os.path.isfile(legacy_path):
        try:
            with open(legacy_path, "r", encoding="utf-8") as fh:
                old = json.load(fh)
            if isinstance(old, dict) and "guide_voice" in old:
                base["guide_voice"] = bool(old["guide_voice"])
        except (OSError, ValueError):
            pass
        try:
            os.unlink(legacy_path)
        except OSError:
            pass
    return base


def save_progress(filepath: str, data: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    tmp = filepath + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, filepath)


# -------------------------------------------------------------------- IPC --


class WizardIPC:
    """File-based state + command queue between `fogg` CLI/voice routes and the GTK wizard."""

    def __init__(self, run_dir: str) -> None:
        self.run_dir = run_dir
        self.state_path = os.path.join(run_dir, "setup_wizard.json")
        self.cmd_path = os.path.join(run_dir, "setup_wizard.cmd")

    def write_state(self, payload: dict[str, Any]) -> None:
        os.makedirs(self.run_dir, exist_ok=True)
        body = dict(payload)
        body.setdefault("pid", os.getpid())
        body["updated_ms"] = int(time.time() * 1000)
        tmp = self.state_path + ".part"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(body, fh, ensure_ascii=False)
        os.replace(tmp, self.state_path)

    def clear_state(self) -> None:
        try:
            st = self.read_state()
            if not st or int(st.get("pid") or 0) == os.getpid():
                os.unlink(self.state_path)
        except OSError:
            pass

    def read_state(self) -> dict[str, Any] | None:
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def is_alive(self, *, max_age_s: float = 6.0, now_ms: int | None = None) -> bool:
        st = self.read_state()
        if not st:
            return False
        pid = int(st.get("pid") or 0)
        updated = int(st.get("updated_ms") or 0)
        if pid <= 0 or updated <= 0:
            return False
        cur_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        if (cur_ms - updated) > int(max_age_s * 1000):
            return False
        return os.path.exists(f"/proc/{pid}")

    def append_command(self, command: str, target: str = "", source: str = "voice") -> dict[str, Any]:
        os.makedirs(self.run_dir, exist_ok=True)
        entry = {
            "id": f"{int(time.time() * 1000)}-{os.getpid()}",
            "command": str(command or "").strip().lower(),
            "target": str(target or "").strip(),
            "source": str(source or "voice").strip().lower(),
        }
        with open(self.cmd_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def command_tail(self, *, start_at_end: bool = True) -> LogTail:
        return LogTail(self.cmd_path, start_at_end=start_at_end)


# ---------------------------------------------------------- wizard engine --


class WizardEngine:
    """Linear 8-step Setup Wizard state machine with four live voice checks."""

    TIP_DELAY_S = 20.0

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        progress_path: str = "",
        legacy_progress_path: str = "",
        initial_progress: dict[str, Any] | None = None,
    ) -> None:
        self._clock = clock
        self._progress_path = progress_path
        self._saved = dict(default_progress())
        if initial_progress:
            self._saved.update(initial_progress)
        elif progress_path:
            self._saved = load_progress(progress_path, legacy_path=legacy_progress_path)

        self.step: str = "welcome"  # one of STEP_IDS or "finish"
        self.visited: set[str] = set()
        self.spoken_steps: set[str] = set()
        self.guide_voice: bool = bool(self._saved.get("guide_voice", True))
        self.talk_key_parts: tuple[str, ...] = ("Super", "Alt", "Space")
        self.binding_ok: bool = False
        self.wake_active: bool = False
        self.services_down: int = 0
        self.followup_live: bool = False

        saved_checks = self._saved.get("checks") if isinstance(self._saved.get("checks"), dict) else {}
        self.checks: dict[str, str] = {
            c.id: (str(saved_checks.get(c.id)) if saved_checks.get(c.id) in ("passed", "skipped") else "pending")
            for c in CHECKS
        }
        self.check_details: dict[str, str] = {c.id: "" for c in CHECKS}
        self._step_idle_s: float = 0.0
        self._tip_shown_for: set[str] = set()
        self._last_tick: float | None = None

    # -- queries --

    def set_talk_key(self, parts: tuple[str, ...] | list[str]) -> None:
        cleaned = tuple(str(p).strip() for p in parts if str(p).strip())
        if cleaned:
            self.talk_key_parts = cleaned

    @property
    def talk_key_label(self) -> str:
        return "+".join(self.talk_key_parts)

    @property
    def talk_key_spoken(self) -> str:
        return ", ".join(self.talk_key_parts)

    @property
    def step_index(self) -> int:
        return STEP_IDS.index(self.step) if self.step in STEP_IDS else len(STEP_IDS)

    def check_prompt(self, check_id: str) -> str:
        c = CHECK_BY_ID[check_id]
        return c.prompt.format(key=self.talk_key_label)

    def check_tip(self, check_id: str) -> str:
        c = CHECK_BY_ID[check_id]
        return c.tip.format(key=self.talk_key_label)

    def active_check_for_step(self, step: str | None = None) -> str:
        """Return the currently pending visible check id on `step`, or ''."""
        st = step or self.step
        if st == "talk":
            return "ptt" if self.checks["ptt"] == "pending" else ""
        if st == "voice":
            if not self.wake_active:
                return ""
            if self.checks["wake"] == "pending":
                return "wake"
            if self.checks["wake"] == "passed" and self.checks["followup"] == "pending":
                return "followup"
            return ""
        if st == "safety":
            return "action" if self.checks["action"] == "pending" else ""
        return ""

    @property
    def offering_wake(self) -> bool:
        return self.step == "voice" and not self.wake_active

    def pending_checks(self) -> set[str]:
        return {cid for cid, st in self.checks.items() if st == "pending"}

    def untried_checks(self) -> list[str]:
        """Checks not yet passed (used on the Finish view's quiet 'Not tried yet' row)."""
        out: list[str] = []
        for c in CHECKS:
            if c.id in ("wake", "followup") and not self.wake_active:
                continue
            if self.checks.get(c.id) != "passed":
                out.append(c.id)
        return out

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "pending_check": self.active_check_for_step(),
            "offering_wake": self.offering_wake,
            "guide_voice": self.guide_voice,
        }

    def summary(self) -> dict[str, Any]:
        return {
            "checks": dict(self.checks),
            "last_step": self.step,
            "guide_voice": self.guide_voice,
        }

    def _persist(self) -> None:
        if not self._progress_path:
            return
        payload = {
            "version": 2,
            "checks": dict(self.checks),
            "guide_voice": self.guide_voice,
            "last_step": self.step,
        }
        self._saved = payload
        try:
            save_progress(self._progress_path, payload)
        except OSError:
            pass

    # -- step scripts --

    def step_line(self, step: str | None = None) -> str:
        st = step or self.step
        if st == "welcome":
            if self.services_down > 0:
                noun = "thing" if self.services_down == 1 else "things"
                return STEP_SCRIPTS["welcome_fix"].format(n=self.services_down, noun=noun)
            return STEP_SCRIPTS["welcome_ok"]
        if st == "talk":
            if self.binding_ok:
                return STEP_SCRIPTS["talk"].format(key=self.talk_key_spoken)
            return STEP_SCRIPTS["talk_missing"].format(key=self.talk_key_spoken)
        return STEP_SCRIPTS.get(st, "")

    # -- lifecycle --

    def enter_step(self, step: str, *, force_speak: bool = False, quiet: bool = False) -> list[Effect]:
        if step not in STEP_IDS and step != "finish":
            step = "welcome"
        self.step = step
        if step in STEP_IDS:
            self.visited.add(step)
        self._step_idle_s = 0.0
        self._last_tick = self._clock()
        self._persist()

        effects: list[Effect] = [Navigate(step)]
        line = self.step_line(step)
        if line:
            first_visit = step not in self.spoken_steps
            should_speak = (not quiet) and (force_speak or first_visit)
            if should_speak:
                self.spoken_steps.add(step)
            effects.append(Say(line, spoken=should_speak))
        return effects

    def on_wake_enabled(self) -> list[Effect]:
        self.wake_active = True
        if self.step == "voice" and self.checks["wake"] == "pending":
            return [Say(STEP_SCRIPTS["wake_enabled"], spoken=True)]
        return []

    def on_services_fixed(self) -> list[Effect]:
        self.services_down = 0
        if self.step == "welcome":
            return [Say(STEP_SCRIPTS["welcome_fixed"], spoken=True)]
        return []

    def on_model_test_passed(self) -> list[Effect]:
        if self.step == "model":
            return [Say(STEP_SCRIPTS["model_ok"], spoken=True)]
        return []

    # -- ticking (quiet 20 s visual-only tip, never speaks or nags) --

    def tick(self, now: float | None = None, *, user_busy: bool = False) -> list[Effect]:
        t = self._clock() if now is None else now
        if self._last_tick is None:
            self._last_tick = t
            return []
        dt = max(0.0, t - self._last_tick)
        self._last_tick = t

        active = self.active_check_for_step()
        if not active or user_busy or self.followup_live:
            return []

        self._step_idle_s += dt
        if self._step_idle_s >= self.TIP_DELAY_S and active not in self._tip_shown_for:
            self._tip_shown_for.add(active)
            tip = self.check_tip(active)
            self.check_details[active] = tip
            return [CheckState(active, "pending", detail=tip)]
        return []

    # -- live voice turn ingestion --

    def feed(self, turn: Turn) -> list[Effect]:
        """Process one normalized Turn from `log.jsonl`."""
        effects: list[Effect] = []
        if turn.ignored:
            return effects

        self._step_idle_s = 0.0

        # Handle errors (especially helpful on `talk`: heard user, model failed)
        if not turn.ok:
            err_msg = turn.error or "No route matched"
            effects.append(Trace(turn.heard, err_msg, "err", turn.model_ms))
            if self.step == "talk" and self.checks["ptt"] == "pending" and turn.heard:
                msg = "Heard you, but the model didn't answer."
                self.check_details["ptt"] = msg
                effects.append(CheckState("ptt", "warn", detail=msg, show_model_link=True))
            return effects

        action_lbl = pretty_did_label(turn.did)
        effects.append(Trace(turn.heard, action_lbl, "ok", turn.model_ms))

        # Any qualifying turn silently ticks every pending check it satisfies, on any step!
        pending = self.pending_checks()
        newly_passed = match_checks(turn, pending)
        lat_str = f" · answered in {turn.model_ms / 1000.0:.1f} s" if (turn.model_ms and turn.model_ms > 0) else ""
        detail_ok = f'Heard "{turn.heard}"{lat_str}' if turn.heard else action_lbl

        active_here = self.active_check_for_step()

        for cid in ("ptt", "wake", "followup", "action"):
            if cid in newly_passed:
                self.checks[cid] = "passed"
                self.check_details[cid] = detail_ok
                effects.append(CheckState(cid, "passed", detail=detail_ok))

        if newly_passed:
            self._persist()
            effects.append(Run("pulse"))
            # Speak short confirmation only for the check belonging to the CURRENT step.
            if active_here in newly_passed:
                if active_here == "ptt":
                    effects.append(Say(STEP_SCRIPTS["ptt_ok"], spoken=True))
                elif active_here == "wake":
                    # Caption ONLY — never speak over the live follow-up ring!
                    effects.append(Say(STEP_SCRIPTS["wake_ok_caption"], spoken=False))
                elif active_here == "followup":
                    effects.append(Say(STEP_SCRIPTS["followup_ok"], spoken=True))
                elif active_here == "action":
                    effects.append(Say(STEP_SCRIPTS["action_ok"], spoken=True))
            return effects

        # Near-miss visual-only subtitle (never spoken!) for the current step's pending check
        if active_here:
            is_wizard_only = bool(turn.routes) and all(r == "setup_wizard" for r in turn.routes)
            if is_wizard_only:
                return effects
            nudge = ""
            if active_here == "ptt" and turn.via in ("wake", "follow"):
                nudge = f"That used hands-free — try holding {self.talk_key_label}."
            elif active_here == "wake" and turn.via == "key":
                nudge = 'That came through the talk key — try it with just your voice ("Fogg …").'
            elif active_here == "followup" and turn.via == "wake":
                nudge = "That worked — next time skip saying Fogg right after an answer."
            elif active_here == "followup" and turn.via == "key":
                nudge = "That used the talk key — speak right after an answer without the key or name."
            elif active_here == "action":
                nudge = 'That worked — try a desktop action like "volume down".'
            if nudge:
                self.check_details[active_here] = nudge
                effects.append(CheckState(active_here, "pending", detail=nudge))

        return effects

    # -- commands (UI clicks or voice IPC) --

    def command(self, cmd: str, target: str = "", source: str = "ui") -> list[Effect]:
        c = str(cmd or "").strip().lower()
        t = str(target or "").strip()

        if c == "open":
            if t:
                step = resolve_goto_target(t)
                if step:
                    return self.enter_step(step)
            return [Navigate(self.step)]

        if c == "goto":
            step = resolve_goto_target(t)
            if step:
                return self.enter_step(step)
            return []

        if c == "next":
            if self.step == "finish":
                return [Run("save_close")]
            idx = self.step_index
            if idx + 1 < len(STEP_IDS):
                return self.enter_step(STEP_IDS[idx + 1])
            return self.enter_step("finish")

        if c == "back":
            if self.step == "finish":
                return self.enter_step(STEP_IDS[-1])
            idx = self.step_index
            if idx > 0:
                return self.enter_step(STEP_IDS[idx - 1])
            return []

        if c == "skip":
            active = self.active_check_for_step()
            if active:
                self.checks[active] = "skipped"
                self.check_details[active] = "Skipped"
                self._persist()
                return [CheckState(active, "skipped", detail="Skipped")]
            return self.command("next", source=source)

        if c == "repeat":
            line = self.step_line()
            return [Say(line, spoken=True)] if line else []

        if c == "mute":
            self.guide_voice = False
            self._persist()
            return [Run("mute")]

        if c == "unmute":
            self.guide_voice = True
            self._persist()
            return [Run("unmute")]

        if c == "finish":
            if self.step == "finish":
                return [Run("save_close")]
            return self.enter_step("finish")

        if c == "close":
            return [Run("save_close")]

        if c in ("fix", "recheck", "enable_wake", "start_voice", "install_key", "test_voice", "test_model"):
            return [Run(c, target=t)]

        return []
