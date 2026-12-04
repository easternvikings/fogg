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
    "wake_word": "wake word",
    "voice": "voice",
    "model": "model",
    "setup_wizard": "setup",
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
    "close setup wizard": ("close", ""),
    "close the setup wizard": ("close", ""),
    "close wizard": ("close", ""),
    "close the wizard": ("close", ""),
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
) -> tuple[str, str] | None:
    """Fast-path matcher for explicit Setup window lifecycle commands only."""
    cleaned = _strip_wake_and_politeness(heard, wake_words)
    if not cleaned:
        return None
    if len(cleaned.split()) > 5:
        return None
    if cleaned in _ALWAYS_SETUP_CMDS:
        return _ALWAYS_SETUP_CMDS[cleaned]
    if wizard_focused and cleaned in _FOCUSED_SETUP_CMDS:
        return _FOCUSED_SETUP_CMDS[cleaned]
    return None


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
