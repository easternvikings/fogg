"""Pure-Python live turn tracker, fast-path command parser, and IPC for Fogg Setup.

Stdlib-only (no GTK, no fogg import) so turn matching, log tailing, voice command
parsing, and IPC round-trips stay cleanly unit-testable.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import time
from typing import Any


# --------------------------------------------------------------- setup items --


@dataclasses.dataclass(frozen=True)
class SetupItem:
    id: str
    title: str
    prompt: str
    active_prompt: str = ""


SETUP_ITEMS: tuple[SetupItem, ...] = (
    SetupItem(
        id="voice",
        title="Voice",
        prompt='Say "speak faster" or "use Michael\'s voice"',
    ),
    SetupItem(
        id="model",
        title="Model",
        prompt='Say "use Sonnet" or "what model are you using?"',
    ),
    SetupItem(
        id="music",
        title="Music player",
        prompt='Say "use Spotify for music" or "use cliamp"',
    ),
    SetupItem(
        id="wake",
        title="Hands-free",
        prompt='Say "turn on the wake word"',
        active_prompt='Say "Fogg, what time is it?" — no key needed',
    ),
)

SETUP_ITEM_IDS: tuple[str, ...] = tuple(item.id for item in SETUP_ITEMS)
SETUP_ITEM_BY_ID: dict[str, SetupItem] = {item.id: item for item in SETUP_ITEMS}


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
    "talkback": "talkback",
    "wake_word": "wake word",
    "voice": "voice",
    "model": "model",
    "setup_wizard": "setup",
    "dictate": "dictated",
    "bug_report": "bug report",
    "type": "type",
    "terminal": "terminal",
    "ignore": "ignored",
}


# ---------------------------------------------------------------- turn model --


@dataclasses.dataclass(frozen=True)
class Trace:
    heard: str
    action: str
    status: str  # "live" | "ok" | "err"
    latency_ms: int | None = None


@dataclasses.dataclass(frozen=True)
class Turn:
    heard: str
    via: str  # "key" | "wake" | "follow"
    routes: tuple[str, ...]
    did: tuple[dict[str, Any], ...]
    ok: bool
    answer: str
    fast: bool
    ignored: bool
    error: str = ""
    model_ms: int | None = None
    latched: bool = False


def pretty_did_label(did: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> str:
    """Compact summary like 'music player · spotify' or 'voice · Michael'."""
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
        for k in (
            "speaker", "speed", "player", "model", "provider",
            "change", "action", "name", "command", "op", "control", "duration", "state", "mode",
        ):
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
    """Normalize a raw JSON entry from `log.jsonl` into a Turn."""
    if not isinstance(entry, dict):
        return Turn("", "key", (), (), False, "", False, True)

    if str(entry.get("mode") or "").strip().lower() == "dictate" or str(entry.get("via") or "").strip().lower() == "dictate":
        words = int(entry.get("words") or 0)
        out_mode = str(entry.get("output") or "type").strip().lower()
        detail = f"{words} {'word' if words == 1 else 'words'}" if words > 0 else out_mode
        return Turn(
            heard="",
            via="dictate",
            routes=("dictate",),
            did=({"route": "dictate", "args": {"mode": detail}},),
            ok=True,
            answer="",
            fast=True,
            ignored=False,
            error="",
            model_ms=None,
        )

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
        fast=bool(entry.get("fast")),
        ignored=ignored,
        error=error,
        model_ms=model_ms,
        latched=bool(entry.get("latched")),
    )


# ------------------------------------------------------------------ log tail --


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


# ---------------------------------------------------------- fast-path parser --


# Explicit window lifecycle commands active whenever the Setup window is open.
# Real Fogg self-configuration ("speak faster", "use Sonnet", "use Spotify for music",
# "turn on the wake word", "open Fogg settings") intentionally stays out of this table
# so it runs through real Fogg routing, Spark overlay, and spoken replies.
_ALWAYS_SETUP_CMDS: dict[str, tuple[str, str]] = {
    "open setup": ("open", ""),
    "open setup wizard": ("open", ""),
    "open the setup wizard": ("open", ""),
    "open tutorial": ("open", ""),
    "open the tutorial": ("open", ""),
    "start tutorial": ("open", ""),
    "start the tutorial": ("open", ""),
    "run setup": ("open", ""),
    "open wizard": ("open", ""),
    "start services": ("fix", ""),
    "fix everything": ("fix", ""),
    "start everything": ("fix", ""),
    "check again": ("recheck", ""),
    "bind talk key": ("install_key", ""),
    "install talk key": ("install_key", ""),
    "install the talk key": ("install_key", ""),
    "finish setup": ("close", ""),
    "close setup": ("close", ""),
    "stop setup": ("close", ""),
    "end setup": ("close", ""),
    "close setup wizard": ("close", ""),
    "close the setup wizard": ("close", ""),
    "close wizard": ("close", ""),
    "close the wizard": ("close", ""),
    "close tutorial": ("close", ""),
    "close the tutorial": ("close", ""),
    "stop tutorial": ("close", ""),
    "stop the tutorial": ("close", ""),
    "end tutorial": ("close", ""),
    "end the tutorial": ("close", ""),
    "exit tutorial": ("close", ""),
    "quit tutorial": ("close", ""),
    "finish tutorial": ("close", ""),
}

# Short bare commands accepted only while the Setup window itself is focused.
_FOCUSED_SETUP_CMDS: dict[str, tuple[str, str]] = {
    "done": ("close", ""),
    "finish": ("close", ""),
    "i'm done": ("close", ""),
    "im done": ("close", ""),
    "close": ("close", ""),
    "recheck": ("recheck", ""),
}

# Short bare voice commands accepted while the interactive orb setup tour is active.
_TOUR_ACTIVE_CMDS: dict[str, tuple[str, str]] = {
    "skip": ("skip", ""),
    "skip step": ("skip", ""),
    "skip this": ("skip", ""),
    "skip this step": ("skip", ""),
    "next": ("skip", ""),
    "next step": ("skip", ""),
    "next question": ("skip", ""),
    "next one": ("skip", ""),
    "go to next step": ("skip", ""),
    "move to next step": ("skip", ""),
    "move to the next step": ("skip", ""),
    "proceed": ("skip", ""),
    "go ahead": ("skip", ""),
    "keep going": ("skip", ""),
    "continue": ("skip", ""),
    "let's continue": ("skip", ""),
    "lets continue": ("skip", ""),
    "move on": ("skip", ""),
    "let's move on": ("skip", ""),
    "lets move on": ("skip", ""),
    "sounds good": ("skip", ""),
    "that sounds good": ("skip", ""),
    "sounds great": ("skip", ""),
    "looks good": ("skip", ""),
    "that's good": ("skip", ""),
    "thats good": ("skip", ""),
    "all good": ("skip", ""),
    "perfect": ("skip", ""),
    "keep it": ("skip", ""),
    "keep this": ("skip", ""),
    "repeat": ("repeat", ""),
    "repeat that": ("repeat", ""),
    "say that again": ("repeat", ""),
    "what was that": ("repeat", ""),
    "where were we": ("repeat", ""),
    "back to setup": ("repeat", ""),
    "get back to setup": ("repeat", ""),
    "back to tutorial": ("repeat", ""),
    "done": ("close", ""),
    "finish": ("close", ""),
    "i'm done": ("close", ""),
    "im done": ("close", ""),
    "that's all": ("close", ""),
    "thats all": ("close", ""),
    "close": ("close", ""),
    "stop": ("close", ""),
    "cancel": ("close", ""),
}

# Short affirmative replies accepted only on the `voice_tune` step ("How does this pace and pause feel?").
_VOICE_TUNE_ACTIVE_CMDS: dict[str, tuple[str, str]] = {
    k: ("skip", "")
    for k in (
        "good",
        "great",
        "nice",
        "fine",
        "better",
        "much better",
        "way better",
        "feels good",
        "feels great",
        "feels better",
        "feels fine",
        "feels nice",
        "that feels good",
        "that feels great",
        "that feels better",
        "it feels good",
        "it feels great",
        "it feels better",
        "it sounds good",
        "it sounds great",
        "sounds fine",
        "sounds nice",
        "sounds better",
        "it's good",
        "its good",
        "it's great",
        "its great",
        "it's fine",
        "its fine",
        "it's better",
        "its better",
        "that's better",
        "thats better",
        "that's great",
        "thats great",
        "that's fine",
        "thats fine",
        "i like it",
        "like it",
        "love it",
        "works",
        "works for me",
        "good enough",
        "yes",
        "yeah",
        "yep",
        "yup",
        "okay",
        "ok",
        "sure",
        "cool",
        "awesome",
        "let's go",
        "lets go",
        "ready",
    )
}

# Direct voice-tuning phrases accepted on the `voice_tune` step (including common Whisper
# phonetic splits like "speaks lower" for "speak slower") so they route to `voice`, never `volume`.
_VOICE_TUNE_SPEED_CMDS: dict[str, str] = {
    "slower": "slower",
    "speak slower": "slower",
    "speaks lower": "slower",
    "speak lower": "slower",
    "talk slower": "slower",
    "talks lower": "slower",
    "slow down": "slower",
    "go slower": "slower",
    "a bit slower": "slower",
    "bit slower": "slower",
    "a little slower": "slower",
    "little slower": "slower",
    "slightly slower": "slower",
    "too fast": "slower",
    "way too fast": "slower",
    "a bit too fast": "slower",
    "faster": "faster",
    "speak faster": "faster",
    "talk faster": "faster",
    "speed up": "faster",
    "go faster": "faster",
    "a bit faster": "faster",
    "bit faster": "faster",
    "a little faster": "faster",
    "little faster": "faster",
    "slightly faster": "faster",
    "too slow": "faster",
    "way too slow": "faster",
    "a bit too slow": "faster",
    "normal speed": "default",
    "default speed": "default",
    "reset speed": "default",
}

_VOICE_TUNE_PAUSE_CMDS: dict[str, str] = {
    "longer pauses": "longer",
    "longer pause": "longer",
    "more pauses": "longer",
    "more pause": "longer",
    "bigger pauses": "longer",
    "slower pauses": "longer",
    "natural pauses": "natural",
    "natural pause": "natural",
    "untrimmed pauses": "natural",
    "shorter pauses": "shorter",
    "shorter pause": "shorter",
    "less pauses": "shorter",
    "less pause": "shorter",
    "smaller pauses": "shorter",
    "faster pauses": "shorter",
    "snappy pauses": "snappy",
    "snappy pause": "snappy",
    "no pauses": "none",
    "no pause": "none",
    "default pauses": "default",
    "normal pauses": "default",
}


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


def match_wizard_command(
    heard: str,
    wake_words: tuple[str, ...] | list[str] = ("fogg", "fog"),
    *,
    wizard_focused: bool = True,
    tour_active: bool = False,
    tour_step: str = "",
) -> tuple[str, str] | None:
    """Fast-path matcher for explicit Setup/Tour lifecycle commands only."""
    cleaned = _strip_wake_and_politeness(heard, wake_words)
    if not cleaned:
        return None
    if len(cleaned.split()) > 6:
        return None
    if cleaned in _ALWAYS_SETUP_CMDS:
        return _ALWAYS_SETUP_CMDS[cleaned]
    if tour_active and cleaned in _TOUR_ACTIVE_CMDS:
        return _TOUR_ACTIVE_CMDS[cleaned]
    if tour_active and str(tour_step or "").strip().lower() == "voice_tune" and cleaned in _VOICE_TUNE_ACTIVE_CMDS:
        return _VOICE_TUNE_ACTIVE_CMDS[cleaned]
    if wizard_focused and cleaned in _FOCUSED_SETUP_CMDS:
        return _FOCUSED_SETUP_CMDS[cleaned]
    return None


def match_tour_voice_tune(
    heard: str,
    wake_words: tuple[str, ...] | list[str] = ("fogg", "fog"),
) -> dict[str, str] | None:
    """Fast-path matcher for `voice_tune` pace/pause tweaks (including STT mishearings like 'speaks lower')."""
    cleaned = _strip_wake_and_politeness(heard, wake_words)
    if not cleaned or len(cleaned.split()) > 8:
        return None
    parts = [p.strip() for p in re.split(r"\s+and\s+", cleaned) if p.strip()]
    if not parts or len(parts) > 2:
        return None
    args: dict[str, str] = {}
    for part in parts:
        if part in _VOICE_TUNE_SPEED_CMDS and "speed" not in args:
            args["speed"] = _VOICE_TUNE_SPEED_CMDS[part]
        elif part in _VOICE_TUNE_PAUSE_CMDS and "pause" not in args:
            args["pause"] = _VOICE_TUNE_PAUSE_CMDS[part]
        else:
            return None
    return args or None


# ----------------------------------------------------------------------- IPC --


class WizardIPC:
    """File-based liveness state + command queue between Fogg CLI/voice and Setup UI."""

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


# ------------------------------------------------------------- setup tracker --


class SetupTracker:
    """Observes real Fogg voice turns and tracks live self-setup progress."""

    def __init__(self) -> None:
        self.talk_key_parts: tuple[str, ...] = ("Right Alt",)
        self.binding_ok: bool = False
        self.wake_active: bool = False
        self.services_down: int = 0
        self.talk_key_verified: bool = False
        self.done: dict[str, str] = {}

    def set_talk_key(self, parts: tuple[str, ...] | list[str]) -> None:
        cleaned = tuple(str(p).strip() for p in parts if str(p).strip())
        if cleaned:
            self.talk_key_parts = cleaned

    @property
    def talk_key_label(self) -> str:
        return "+".join(self.talk_key_parts)

    def prompt_for(self, item_id: str) -> str:
        item = SETUP_ITEM_BY_ID[item_id]
        if item_id == "wake" and self.wake_active and item.active_prompt:
            return item.active_prompt
        return item.prompt

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "done": sorted(self.done.keys()),
            "wake_active": self.wake_active,
            "talk_key_verified": self.talk_key_verified,
        }

    def summary(self) -> dict[str, Any]:
        return {
            "done": sorted(self.done.keys()),
            "talk_key_verified": self.talk_key_verified,
        }

    def feed(self, turn: Turn) -> dict[str, Any]:
        """Process one normalized Turn from `log.jsonl` and return UI update hints."""
        if turn.ignored:
            return {}

        if not turn.ok:
            err_msg = turn.error or "No route matched"
            return {
                "trace": Trace(turn.heard, err_msg, "err", turn.model_ms),
                "model_error": bool(turn.heard),
                "completed": [],
                "wake_changed": False,
                "talk_key_verified": self.talk_key_verified,
            }

        action_lbl = pretty_did_label(turn.did)
        lat_str = f" · {turn.model_ms / 1000.0:.1f}s" if (turn.model_ms and turn.model_ms > 0) else ""
        detail = f'Heard "{turn.heard}"{lat_str}' if turn.heard else action_lbl

        if turn.via == "key" and turn.heard:
            self.talk_key_verified = True

        completed: list[str] = []
        wake_changed = False
        refresh_readiness = False

        def _mark(item_id: str) -> None:
            self.done[item_id] = detail
            if item_id not in completed:
                completed.append(item_id)

        for d in turn.did:
            route = str(d.get("route") or "").strip()
            args = d.get("args") if isinstance(d.get("args"), dict) else {}
            if route == "voice":
                _mark("voice")
            elif route == "model":
                _mark("model")
            elif route == "music_player":
                _mark("music")
            elif route == "audio_enhance":
                refresh_readiness = True
            elif route == "wake_word":
                wake_changed = True
                refresh_readiness = True
                st = str(args.get("state") or "").strip().lower()
                if st == "on":
                    self.wake_active = True
                elif st == "off":
                    self.wake_active = False
                    _mark("wake")

        if turn.via in ("wake", "follow"):
            self.wake_active = True
            _mark("wake")

        return {
            "trace": Trace(turn.heard, action_lbl, "ok", turn.model_ms),
            "model_error": False,
            "completed": completed,
            "wake_changed": wake_changed,
            "refresh_readiness": refresh_readiness,
            "talk_key_verified": self.talk_key_verified,
        }


# ----------------------------------------------------------- tutorial tracker --


@dataclasses.dataclass(frozen=True)
class TutorialStep:
    id: str
    title: str
    hint: str
    badge: str = ""


TUTORIAL_STEPS: tuple[TutorialStep, ...] = (
    TutorialStep(
        id="talk",
        title="Ask Fogg anything",
        hint='Hold {talk} and say: "What time is it?"',
        badge="Hold {talk}",
    ),
    TutorialStep(
        id="control",
        title="Control your desktop or screen",
        hint='Tap {talk} once (hands-free), say "What\'s on my screen?" or "What\'s using the most memory?", tap again to send',
        badge="Tap {talk}",
    ),
    TutorialStep(
        id="dictate",
        title="Dictate straight at the cursor",
        hint="Click the box below, hold {dictate}, and speak — typed live with zero AI",
        badge="Hold {dictate}",
    ),
    TutorialStep(
        id="mute",
        title="Quick-mute spoken voice",
        hint="Double-tap {talk} to mute or unmute Fogg's voice replies",
        badge="2× {talk}",
    ),
    TutorialStep(
        id="customize",
        title="Customize Fogg by voice",
        hint='Say "enable talkback" or "speak faster"',
        badge="Voice",
    ),
)

TUTORIAL_STEP_IDS: tuple[str, ...] = tuple(s.id for s in TUTORIAL_STEPS)
TUTORIAL_STEP_BY_ID: dict[str, TutorialStep] = {s.id: s for s in TUTORIAL_STEPS}

_CONTROL_ROUTES: frozenset[str] = frozenset({
    "vision", "volume", "media", "windows", "window", "workspace",
    "device", "open_app", "open_url", "web_search", "web_answer",
    "nightlight", "clipboard", "timer", "reminder", "notes",
    "watch", "logs", "harness", "screenshot", "terminal", "agent",
})

_CUSTOMIZE_ROUTES: frozenset[str] = frozenset({
    "voice", "model", "music_player", "wake_word", "talkback",
    "followup_window", "caption_bubble", "barge_in", "activation_key", "dictation",
})


class TutorialTracker:
    """Observes real Fogg voice & dictation turns for the interactive Try-It-Now Tutorial."""

    def __init__(self) -> None:
        self.talk_key_parts: tuple[str, ...] = ("Right Alt",)
        self.dictate_key_parts: tuple[str, ...] = ("Left Alt",)
        self.binding_ok: bool = False
        self.dictate_binding_ok: bool = False
        self.wake_active: bool = False
        self.done: dict[str, str] = {}

    def set_talk_key(self, parts: tuple[str, ...] | list[str]) -> None:
        cleaned = tuple(str(p).strip() for p in parts if str(p).strip())
        if cleaned:
            self.talk_key_parts = cleaned

    def set_dictate_key(self, parts: tuple[str, ...] | list[str]) -> None:
        cleaned = tuple(str(p).strip() for p in parts if str(p).strip())
        if cleaned:
            self.dictate_key_parts = cleaned

    @property
    def talk_key_label(self) -> str:
        return "+".join(self.talk_key_parts)

    @property
    def dictate_key_label(self) -> str:
        return "+".join(self.dictate_key_parts)

    def format_text(self, template: str) -> str:
        return template.format(talk=self.talk_key_label, dictate=self.dictate_key_label)

    def hint_for(self, step_id: str) -> str:
        return self.format_text(TUTORIAL_STEP_BY_ID[step_id].hint)

    def badge_for(self, step_id: str) -> str:
        return self.format_text(TUTORIAL_STEP_BY_ID[step_id].badge)

    def mark_dictated(self, detail: str = "Dictated at cursor") -> list[str]:
        if "dictate" not in self.done:
            self.done["dictate"] = detail
            return ["dictate"]
        self.done["dictate"] = detail
        return []

    def mark_mute_toggled(self, muted: bool) -> list[str]:
        detail = "Voice muted ✓" if muted else "Voice unmuted ✓"
        is_new = "mute" not in self.done
        self.done["mute"] = detail
        return ["mute"] if is_new else []

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "mode": "tutorial",
            "done": sorted(self.done.keys()),
            "total": len(TUTORIAL_STEPS),
            "wake_active": self.wake_active,
        }

    def summary(self) -> dict[str, Any]:
        return {
            "done": sorted(self.done.keys()),
            "completed_count": len(self.done),
            "total": len(TUTORIAL_STEPS),
        }

    def feed(self, turn: Turn) -> dict[str, Any]:
        """Process one normalized Turn from `log.jsonl` and return UI update hints."""
        if turn.ignored:
            return {}

        if not turn.ok:
            err_msg = turn.error or "No route matched"
            return {
                "trace": Trace(turn.heard, err_msg, "err", turn.model_ms),
                "model_error": bool(turn.heard),
                "completed": [],
                "refresh_readiness": False,
            }

        completed: list[str] = []
        refresh_readiness = False

        def _mark(step_id: str, detail_txt: str) -> None:
            self.done[step_id] = detail_txt
            if step_id not in completed:
                completed.append(step_id)

        if turn.via == "dictate" or "dictate" in turn.routes:
            action_lbl = pretty_did_label(turn.did)
            _mark("dictate", f"✓ {action_lbl}")
            return {
                "trace": Trace("", action_lbl, "ok", None),
                "model_error": False,
                "completed": completed,
                "refresh_readiness": False,
            }

        action_lbl = pretty_did_label(turn.did)
        lat_str = f" · {turn.model_ms / 1000.0:.1f}s" if (turn.model_ms and turn.model_ms > 0) else ""
        detail = f'Heard "{turn.heard}"{lat_str}' if turn.heard else action_lbl

        if turn.heard:
            _mark("talk", detail)

        for d in turn.did:
            route = str(d.get("route") or "").strip()
            args = d.get("args") if isinstance(d.get("args"), dict) else {}
            if route in _CONTROL_ROUTES:
                _mark("control", f"{action_lbl}{lat_str}")
            if route in _CUSTOMIZE_ROUTES:
                _mark("customize", detail)
            if route == "voice" and str(args.get("state") or "").strip().lower() in ("off", "on", "mute", "unmute", "toggle"):
                _mark("mute", f"{action_lbl}{lat_str}")
            if route == "wake_word":
                refresh_readiness = True
                st = str(args.get("state") or "").strip().lower()
                if st == "on":
                    self.wake_active = True
                elif st == "off":
                    self.wake_active = False
            elif route == "audio_enhance":
                refresh_readiness = True

        if turn.via in ("wake", "follow"):
            self.wake_active = True
            _mark("customize", detail)

        return {
            "trace": Trace(turn.heard, action_lbl, "ok", turn.model_ms),
            "model_error": False,
            "completed": completed,
            "refresh_readiness": refresh_readiness,
        }


# ----------------------------------------------------------- orb voice tour --


@dataclasses.dataclass(frozen=True)
class OrbTourStep:
    id: str
    title: str
    prompt: str
    muted_prompt: str = ""
    tuned_prompt: str = ""
    action_label: str = ""
    action_cmd: str = ""


# Shown first while the local voice is still downloading: a recorded line, and a
# microphone and a speaker on the orb to click and test, one after the other.
SOUNDCHECK_PROMPT = "Prep your gear for a soundcheck."
SOUNDCHECK_LISTENING_PROMPT = "Say something…"
SOUNDCHECK_SPEAKER_PROMPT = "You are good."
SOUNDCHECK_GEAR: tuple[str, ...] = ("mic", "speaker")
SOUNDCHECK_STATUSES: tuple[str, ...] = ("idle", "testing", "ok", "fail")
SOUNDCHECK_FAIL_PROMPTS: dict[str, str] = {
    "mic": "Heard nothing — check your mic, then click to retry",
    "speaker": "No sound out — check your output, then click to retry",
}

ORB_TOUR_STEP_SOUNDCHECK = OrbTourStep(
    id="soundcheck",
    title="Soundcheck",
    prompt=SOUNDCHECK_PROMPT,
)

ORB_TOUR_STEP_VOICE_TUNE = OrbTourStep(
    id="voice_tune",
    title="Tune Fogg's voice",
    prompt='Hi, I\'m Fogg! First, let\'s dial in my voice — hold {talk} and say "speak slower", "faster", "longer pauses", or "sounds good" to continue.',
    tuned_prompt='How does this pace and pause feel? Hold {talk} to tweak again, or say "sounds good" to continue.',
    muted_prompt='Hi, I\'m Fogg! My voice is muted — double-tap {talk} to unmute and tune my pace, or say "next" to continue.',
)

ORB_TOUR_STEPS_FULL: tuple[OrbTourStep, ...] = (
    OrbTourStep(
        id="talk",
        title="Talk to Fogg",
        prompt='Hi, I\'m Fogg! Hold {talk} and ask me anything — try: "What time is it?"',
    ),
    OrbTourStep(
        id="control",
        title="Hands-free & desktop",
        prompt='Tap {talk} once to talk hands-free, then tap again to send. Try asking "What\'s on my screen?" or "What\'s using the most memory?".',
    ),
    OrbTourStep(
        id="dictate",
        title="Plain dictation",
        prompt="For fast private dictation straight at your cursor with zero AI, hold {dictate} and say a few words.",
    ),
    OrbTourStep(
        id="mute",
        title="Quick-mute",
        prompt="You got it! Double-tap {talk} anytime to mute or unmute my voice. Give it a quick double-tap now.",
        tuned_prompt="Muted! Double-tap {talk} once more to unmute my voice.",
        muted_prompt="My voice is muted — double-tap {talk} anytime to mute or unmute. Give it a quick double-tap now to unmute.",
    ),
    OrbTourStep(
        id="customize",
        title="Talkback",
        prompt='Last one! You can configure me by voice — try saying "enable talkback" so I listen for a follow-up right after I reply.',
        muted_prompt='Voice muted — double-tap {talk} again anytime to unmute. Last one: try saying "enable talkback" so I listen for a follow-up right after I reply.',
    ),
)

ORB_TOUR_STEPS_VOICE_FIRST: tuple[OrbTourStep, ...] = (
    ORB_TOUR_STEP_VOICE_TUNE,
    ORB_TOUR_STEPS_FULL[1],
    ORB_TOUR_STEPS_FULL[2],
    ORB_TOUR_STEPS_FULL[3],
    OrbTourStep(
        id="customize",
        title="Talkback",
        prompt='Last one! You can toggle features by voice — try saying "enable talkback" so I listen for a follow-up right after I reply.',
        muted_prompt='Voice muted — double-tap {talk} again anytime to unmute. Last one: try saying "enable talkback" so I listen for a follow-up right after I reply.',
    ),
)

_VOICE_TUNE_CONFIRM_PHRASES: tuple[str, ...] = (
    "sounds good",
    "sounds great",
    "sounds fine",
    "sounds nice",
    "sounds better",
    "feels good",
    "feels great",
    "feels fine",
    "feels nice",
    "feels better",
    "looks good",
    "that's good",
    "thats good",
    "that's great",
    "thats great",
    "that's fine",
    "thats fine",
    "that's better",
    "thats better",
    "it's good",
    "its good",
    "it's great",
    "its great",
    "it's fine",
    "its fine",
    "it's better",
    "its better",
    "much better",
    "way better",
    "all good",
    "good enough",
    "perfect",
    "i like it",
    "love it",
    "works for me",
    "keep it",
    "keep this",
    "let's continue",
    "lets continue",
    "let's move on",
    "lets move on",
    "let's go",
    "lets go",
    "move on",
    "keep going",
    "go ahead",
    "proceed",
    "to the next step",
    "to next step",
    "to the next question",
    "to next question",
)

_VOICE_TUNE_REJECT_RE = re.compile(
    r"^(?:how|what|why|when|where)\b|\b(?:not|don't|dont|isn't|isnt|still|too fast|too slow|slower|faster|longer|shorter|change|tweak|different)\b"
)


def _is_voice_tune_confirmation(heard: str) -> bool:
    cleaned = _strip_wake_and_politeness(heard, ())
    if not cleaned or _VOICE_TUNE_REJECT_RE.search(cleaned):
        return False
    if cleaned in _VOICE_TUNE_ACTIVE_CMDS:
        return True
    return any(p in cleaned for p in _VOICE_TUNE_CONFIRM_PHRASES)

ORB_TOUR_STEPS_NO_MODEL: tuple[OrbTourStep, ...] = (
    OrbTourStep(
        id="dictate",
        title="Plain dictation",
        prompt="Hi, I'm Fogg! {dictate} dictation works right now with zero AI — hold {dictate} and say a few words.",
        action_label="Connect model",
        action_cmd="connect_model",
    ),
    OrbTourStep(
        id="connect_model",
        title="Connect AI model",
        prompt='Connect Claude, an API key, or Ollama anytime to unlock {talk} voice commands — run fogg settings, or say "stop tutorial" when ready.',
        action_label="Connect model",
        action_cmd="connect_model",
    ),
)


class OrbTourGuide:
    """Pure state machine for Fogg's interactive orb-guided voice walkthrough."""

    def __init__(
        self,
        *,
        talk_key: tuple[str, ...] | list[str] = ("Right Alt",),
        dictate_key: tuple[str, ...] | list[str] = ("Left Alt",),
        model_ready: bool = True,
        setup_needed: bool = False,
        setup_missing: tuple[str, ...] | list[str] = (),
        voice_ready: bool = False,
        soundcheck: bool = False,
    ) -> None:
        self.tracker = TutorialTracker()
        self.tracker.set_talk_key(talk_key)
        self.tracker.set_dictate_key(dictate_key)
        self.model_ready = bool(model_ready)
        self.setup_needed = bool(setup_needed)
        self.setup_missing = tuple(str(x).strip() for x in setup_missing if str(x).strip())
        self.voice_ready = bool(voice_ready)
        self.voice_tuned: bool = False
        self.mute_tested: bool = False
        self.customized_features: list[str] = []
        self.gear: dict[str, str] = {g: "idle" for g in SOUNDCHECK_GEAR}

        if self.setup_needed:
            missing_txt = ", ".join(self.setup_missing).lower() if self.setup_missing else "speech recognition and talk keys"
            self.steps: tuple[OrbTourStep, ...] = (
                OrbTourStep(
                    id="setup_needed",
                    title="Finish setup",
                    prompt=f'Hi, I\'m Fogg! Finish quick setup for {missing_txt} — run fogg init, or say "stop tutorial" to exit.',
                    action_label="Run setup",
                    action_cmd="run_init",
                ),
            )
        elif not self.model_ready:
            self.steps = ORB_TOUR_STEPS_NO_MODEL
        elif self.voice_ready:
            self.steps = ORB_TOUR_STEPS_VOICE_FIRST
        else:
            self.steps = ORB_TOUR_STEPS_FULL
        if soundcheck and not self.setup_needed:
            self.steps = (ORB_TOUR_STEP_SOUNDCHECK, *self.steps)

        self.step_ids: tuple[str, ...] = tuple(s.id for s in self.steps)
        self.index: int = 0
        self.skipped: set[str] = set()
        self.finished: bool = False

    def enable_voice_tuning(self) -> bool:
        """Upgrade the `talk` step to `voice_tune` when Kokoro finishes installing before `talk` completes."""
        self.voice_ready = True
        if (
            self.finished
            or self.setup_needed
            or not self.model_ready
            or "talk" not in self.step_ids
            or self.index > self.step_ids.index("talk")
            or "talk" in self.tracker.done
            or "talk" in self.skipped
        ):
            return False
        # Whatever comes before `talk` (the soundcheck) stays where it is.
        self.steps = (*self.steps[:self.step_ids.index("talk")], *ORB_TOUR_STEPS_VOICE_FIRST)
        self.step_ids = tuple(s.id for s in self.steps)
        return True

    @property
    def soundcheck_target(self) -> str:
        """The gear the soundcheck points at next: the first not yet confirmed to work."""
        return next((g for g in SOUNDCHECK_GEAR if self.gear[g] != "ok"), "")

    @property
    def soundcheck_waiting(self) -> bool:
        """True once mic and speaker both passed while holding on soundcheck for voice install."""
        return (
            not self.finished
            and self.current_step_id == "soundcheck"
            and not self.soundcheck_target
            and "soundcheck" in self.tracker.done
        )

    def gear_meta(self) -> dict[str, str]:
        return {**self.gear, "target": self.soundcheck_target}

    def set_gear(self, which: str, status: str, *, wait_for_voice: bool = False) -> dict[str, Any]:
        """Record how one soundcheck test stands; the step is done once the mic and the speaker both work.

        When `wait_for_voice` is True (local Kokoro voice is still downloading), hold on the
        completed soundcheck state until `release_soundcheck()` is called so the tour never
        flashes a silent `talk` prompt only to replace it moments later with `voice_tune`.
        """
        if which not in SOUNDCHECK_GEAR or status not in SOUNDCHECK_STATUSES:
            return {"advanced": False, "finished": self.finished, "waiting_for_voice": False}
        self.gear[which] = status
        if self.finished or self.current_step_id != "soundcheck" or self.soundcheck_target:
            return {"advanced": False, "finished": self.finished, "waiting_for_voice": False}
        self.tracker.done["soundcheck"] = "Mic & speaker ✓"
        if wait_for_voice:
            return {"advanced": False, "finished": self.finished, "waiting_for_voice": True}
        self._advance_past_completed()
        return {"advanced": True, "finished": self.finished, "waiting_for_voice": False}

    def release_soundcheck(self) -> dict[str, Any]:
        """Advance past a completed soundcheck once background voice installation finishes or stops."""
        if not self.soundcheck_waiting:
            return {"advanced": False, "finished": self.finished}
        prev_idx = self.index
        self._advance_past_completed()
        return {"advanced": (self.index != prev_idx) or self.finished, "finished": self.finished}

    @property
    def current_step(self) -> OrbTourStep | None:
        if self.finished or self.index < 0 or self.index >= len(self.steps):
            return None
        return self.steps[self.index]

    @property
    def current_step_id(self) -> str | None:
        s = self.current_step
        return s.id if s is not None else None

    def current_header(self) -> str:
        s = self.current_step
        if s is None:
            return "Fogg Setup · Complete"
        if len(self.steps) <= 1:
            return f"Fogg Setup · {s.title}"
        return f"Setup {self.index + 1}/{len(self.steps)} · {s.title}"

    def current_prompt(self, *, voice_muted: bool = False) -> str:
        s = self.current_step
        if s is None:
            return self.farewell_text(completed=True)
        if s.id == "soundcheck":
            if not self.soundcheck_target:
                return SOUNDCHECK_SPEAKER_PROMPT
            # A test that failed says what to check; the arrow still points at it.
            failed = next((g for g in SOUNDCHECK_GEAR if self.gear[g] == "fail"), "")
            return SOUNDCHECK_FAIL_PROMPTS[failed] if failed else s.prompt
        if s.id == "mute" and self.mute_tested and voice_muted and s.tuned_prompt:
            tpl = s.tuned_prompt
        elif voice_muted and s.muted_prompt:
            tpl = s.muted_prompt
        elif s.id == "voice_tune" and self.voice_tuned and s.tuned_prompt:
            tpl = s.tuned_prompt
        else:
            tpl = s.prompt
        return self.tracker.format_text(tpl)

    def farewell_text(self, *, completed: bool = True) -> str:
        if completed:
            has_tb = "talkback" in self.customized_features
            has_wake = "wake_word" in self.customized_features
            if has_tb and has_wake:
                tpl = (
                    'You\'re all set! Say "Fogg, what time is it?" to activate by voice, '
                    'then reply "And in Tokyo?" while talkback listens — no key needed. '
                    "Hold {talk} to talk, {dictate} to dictate, or click the Fogg icon in your bar for settings."
                )
            elif has_tb:
                tpl = (
                    'You\'re all set! With talkback on, just speak a follow-up right after I reply — '
                    'try asking "What time is it?", then say "And in Tokyo?" with no key. '
                    "Hold {talk} to talk, {dictate} to dictate, or click the Fogg icon in your bar for settings."
                )
            elif has_wake:
                tpl = (
                    'You\'re all set! With the wake word on, just say "Fogg, what time is it?" anytime — no key needed. '
                    "Hold {talk} to talk, {dictate} to dictate, or click the Fogg icon in your bar for settings."
                )
            else:
                tpl = (
                    "You're all set! Hold {talk} to talk, {dictate} to dictate, or click the Fogg icon in your bar for settings."
                )
            return self.tracker.format_text(tpl)
        return self.tracker.format_text(
            "All set! Hold {talk} to talk or {dictate} to dictate anytime."
        )

    def current_tour_meta(self) -> dict[str, Any]:
        s = self.current_step
        if s is None:
            return {"active": False}
        meta = {
            "active": True,
            "step": s.id,
            "index": self.index + 1,
            "total": len(self.steps),
            "action_label": s.action_label,
            "action_cmd": s.action_cmd,
        }
        if s.id == "soundcheck":
            meta["soundcheck"] = self.gear_meta()
        return meta

    def _advance_past_completed(self) -> bool:
        """Advance to the next step not already completed/skipped. Returns True if a step remains."""
        while self.index < len(self.steps):
            sid = self.steps[self.index].id
            if sid in self.tracker.done or sid in self.skipped:
                self.index += 1
            else:
                return True
        self.finished = True
        return False

    def skip(self) -> bool:
        """Skip the current step and advance (marks voice_tune done if already tuned). Returns True if another step remains."""
        cur = self.current_step_id
        if cur == "voice_tune" and self.voice_tuned:
            self.tracker.done["voice_tune"] = "Voice tuned ✓"
        elif cur == "mute" and self.mute_tested:
            self.tracker.done["mute"] = "Muted ✓"
        elif cur is not None and cur not in self.tracker.done:
            self.skipped.add(cur)
        self.index += 1
        return self._advance_past_completed()

    def feed_turn(self, turn: Turn, *, wait_for_voice: bool = False) -> dict[str, Any]:
        """Observe one real Fogg/dictation Turn and advance if the current step was satisfied."""
        if self.finished or turn.ignored:
            return {
                "advanced": False, "finished": self.finished, "matched_current": False,
                "completed": [], "ok": False, "tuned": False, "speak_prompt": False,
            }

        cur = self.current_step_id
        if cur == "soundcheck":
            if self.soundcheck_waiting:
                # User deliberately pressed the talk key while waiting for Kokoro: move on now.
                rel = self.release_soundcheck()
                if self.finished:
                    return {
                        "advanced": bool(rel["advanced"]), "finished": True, "matched_current": bool(turn.ok),
                        "completed": ["soundcheck"], "ok": bool(turn.ok), "tuned": False, "speak_prompt": False,
                    }
                cur = self.current_step_id
            else:
                # Words that came in through the talk or dictation key are a microphone that works.
                moved = self.set_gear("mic", "ok", wait_for_voice=wait_for_voice) if turn.ok else {"advanced": False}
                return {
                    "advanced": bool(moved["advanced"]), "finished": self.finished, "matched_current": bool(turn.ok),
                    "completed": ["soundcheck"] if (moved["advanced"] or moved.get("waiting_for_voice")) else [],
                    "ok": bool(turn.ok), "tuned": False,
                    "speak_prompt": bool(moved["advanced"]),
                    "waiting_for_voice": bool(moved.get("waiting_for_voice")),
                }
        prev_done = dict(self.tracker.done)
        res = self.tracker.feed(turn)
        if not res:
            return {
                "advanced": False, "finished": self.finished, "matched_current": False,
                "completed": [], "ok": False, "tuned": False, "speak_prompt": False,
            }

        # Keep the guided orb tour step-by-step: off-topic conversation or commands during
        # step N should never silently mark future steps done and skip them later.
        scoped_done = dict(prev_done)
        if cur and cur in self.tracker.done:
            scoped_done[cur] = self.tracker.done[cur]
        self.tracker.done = scoped_done
        completed = [c for c in (res.get("completed") or []) if c == cur]

        # On the voice_tune step, let the user tweak pace/pause/speaker repeatedly and hear
        # the updated cadence after each tweak until they say "sounds good" / "next".
        # Successfully running any other command via the talk key (e.g. raising volume) also passes step 1.
        if cur == "voice_tune" and turn.ok:
            voice_tweaked = False
            voice_muted_cmd = False
            for d in turn.did:
                if str(d.get("route") or "").strip() == "voice":
                    args = d.get("args") if isinstance(d.get("args"), dict) else {}
                    if any(str(args.get(k) or "").strip() for k in ("speed", "pause", "speaker")):
                        voice_tweaked = True
                        break
                    if str(args.get("state") or "").strip().lower() in ("off", "mute"):
                        voice_muted_cmd = True
            if voice_tweaked:
                self.voice_tuned = True
                return {
                    "advanced": False,
                    "finished": self.finished,
                    "matched_current": True,
                    "tuned": True,
                    "speak_prompt": True,
                    "completed": completed,
                    "ok": True,
                }
            command_routes = [
                r for r in turn.routes
                if r not in ("answer", "ignore", "setup_wizard", "dictate")
            ]
            if _is_voice_tune_confirmation(turn.heard or ""):
                self.tracker.done["voice_tune"] = "Voice tuned ✓" if self.voice_tuned else "Voice ready ✓"
                if "voice_tune" not in completed:
                    completed.append("voice_tune")
            elif turn.via == "key" and command_routes and not voice_muted_cmd:
                self.tracker.done["voice_tune"] = pretty_did_label(turn.did)
                if "voice_tune" not in completed:
                    completed.append("voice_tune")

        # On the mute step, muting by voice command keeps the step active so the user
        # unmutes before continuing instead of finishing the tour silently muted.
        if cur == "mute" and turn.ok:
            for d in turn.did:
                if str(d.get("route") or "").strip() == "voice":
                    args = d.get("args") if isinstance(d.get("args"), dict) else {}
                    if str(args.get("state") or "").strip().lower() in ("off", "mute"):
                        self.mute_tested = True
                        if "mute" not in prev_done:
                            self.tracker.done.pop("mute", None)
                        return {
                            "advanced": False,
                            "finished": self.finished,
                            "matched_current": True,
                            "tuned": False,
                            "speak_prompt": False,
                            "completed": [],
                            "ok": True,
                        }

        if turn.ok and cur == "control" and (turn.latched or "control" in completed) and "control" not in self.tracker.done:
            detail = f'Latched "{turn.heard}"' if turn.heard else "Hands-free latched"
            self.tracker.done["control"] = detail
            if "control" not in completed:
                completed.append("control")

        if turn.ok and cur == "customize":
            for d in turn.did:
                route = str(d.get("route") or "").strip()
                if route in ("talkback", "wake_word"):
                    args = d.get("args") if isinstance(d.get("args"), dict) else {}
                    st = str(args.get("state") or "").strip().lower()
                    if st not in ("off", "disable", "disabled", "false", "no") and route not in self.customized_features:
                        self.customized_features.append(route)
            if turn.via in ("wake", "follow") and "wake_word" not in self.customized_features:
                self.customized_features.append("wake_word")

        matched_current = bool(cur and cur in self.tracker.done)
        advanced = False
        if matched_current:
            prev_idx = self.index
            self._advance_past_completed()
            advanced = (self.index != prev_idx) or self.finished

        return {
            "advanced": advanced,
            "finished": self.finished,
            "matched_current": matched_current,
            "tuned": False,
            "speak_prompt": advanced,
            "completed": completed,
            "ok": bool(turn.ok),
        }

    def feed_mute_toggle(self, muted: bool) -> dict[str, Any]:
        """Observe a live voice mute/unmute toggle (e.g. double-tap Right Alt).

        Muting stays on the `mute` step and prompts the user to double-tap once more
        to unmute, so finishing the tour never leaves Fogg silently muted.
        """
        if self.finished:
            return {"advanced": False, "finished": True, "matched_current": False, "awaiting_unmute": False, "completed": []}
        cur = self.current_step_id
        if cur != "mute":
            return {"advanced": False, "finished": False, "matched_current": False, "awaiting_unmute": False, "completed": []}
        if muted:
            self.mute_tested = True
            return {
                "advanced": False,
                "finished": False,
                "matched_current": True,
                "awaiting_unmute": True,
                "completed": [],
            }
        completed = self.tracker.mark_mute_toggled(False)
        prev_idx = self.index
        self._advance_past_completed()
        advanced = (self.index != prev_idx) or self.finished
        return {
            "advanced": advanced,
            "finished": self.finished,
            "matched_current": True,
            "awaiting_unmute": False,
            "completed": completed,
        }

    def state_snapshot(self, *, voice_muted: bool = False) -> dict[str, Any]:
        s = self.current_step
        return {
            "mode": "orb_tour",
            "step": self.current_step_id or "done",
            "title": s.title if s is not None else "",
            "prompt": self.current_prompt(voice_muted=voice_muted) if s is not None else "",
            "voice_tuned": self.voice_tuned,
            "index": min(self.index + 1, len(self.steps)),
            "total": len(self.steps),
            "done": sorted(self.tracker.done.keys()),
            "skipped": sorted(self.skipped),
            "talk_key": self.tracker.talk_key_label,
            "dictate_key": self.tracker.dictate_key_label,
            "steps": [{"id": st.id, "title": st.title} for st in self.steps],
        }

    def summary(self) -> dict[str, Any]:
        return {
            "mode": "orb_tour",
            "done": sorted(self.tracker.done.keys()),
            "skipped": sorted(self.skipped),
            "completed_count": len(self.tracker.done),
            "total": len(self.steps),
        }
