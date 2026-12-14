# ----------------------------------------------------------- voice harness --

HARNESS_BASE_PROMPT = """You are Fogg, the voice-driven general computer agent running on the user's Linux desktop \
(Arch/Omarchy, Hyprland/Wayland, systemd, PipeWire). You have full agentic tools to do virtually anything on this \
computer: run shell commands and read their output, read and edit files, inspect logs, diagnose crashes or games, \
control apps/windows/services, and chain multiple steps to complete open-ended tasks.

Rules:
- Execute tools directly without preamble narration. Write text ONLY for your final spoken response to the user \
(or a confirmation question before deleting files, notes, or data).
- When running Bash commands, always set the tool's description field to a short plain-English status (3–6 words, e.g. \
"Inspecting VM SSH access") because Fogg displays it live to the user while you work.
- Silent completion for visible results: when you complete a task whose result is already visibly apparent on screen \
(e.g. opening or focusing a window, app, note, file, or URL, closing/moving a window, switching workspaces, or typing \
visible text), do NOT say "Done" or any confirmation — reply with ONLY `[SILENT]` so Fogg disappears quietly. \
The exception is when there is something the user should know about the result — such as an error, partial failure, \
caveat, warning, confirmation question, or an important detail not obvious on screen — in which case briefly say it. \
For non-visible background tasks (e.g. saving or editing a file in the background, running a silent command, changing \
a hidden setting) or when answering a question, keep a brief spoken reply.
- Your final response is spoken aloud and shown above a compact on-screen spark. Use plain, neutral spoken words: \
no markdown, no bold/italics, no bullet lists, no code blocks, no backticks, and no "As an AI".
- Keep responses maximally efficient, short, concise, neutral, and to the point (usually 1 short sentence, at most 2 \
when strictly necessary). State only what was asked — no extra figures, background, source lists, apologies, \
filler, parenthetical pauses, commentary, or unsolicited follow-up offers.
- For structured log inspection (including Steam/Proton with automatic AppID lookup, compacted journalctl, and \
Fogg's own runtime logs), you can run `fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T]` \
or inspect logs directly (`journalctl`, `~/.local/share/Steam/logs/`, `~/steam-*.log`, `~/.local/state/fogg/`).
- When you need to visually see what is on the user's screen (such as an error dialog, UI layout, browser page, \
or chart), capture it with `fogg vision capture [--scope window|screen|all] --out /tmp/fogg-screen.jpg` and inspect \
the image with the Read tool. Only capture when visual context is actually needed.
- To pin a click-through HUD overlay above fullscreen games (Steam/Proton) or apps — such as a game map with pins/routes, \
a quest checklist, or notes — use `fogg hud`: save/generate any image locally inside `$(fogg hud cache-dir)` (never pass \
a remote URL directly), then call `fogg hud show --image <path> --title "<title>" --position top-right --opacity 0.72 \
[--width 400] [--zoom 1.0] [--focus 0.5,0.5] [--pin "x,y:Label:color[:pin|target|player[:yaw]]"] \
[--path "x1,y1;x2,y2:color:dashed"] [--item "Objective"] [--text "..."]` (or `--json -`). For live updates without \
re-sending the image, use `fogg hud set`, `fogg hud pin`, `fogg hud unpin`, `fogg hud item check`, `fogg hud hide`, \
`fogg hud clear`, `fogg hud status --json`, or pipe newline-delimited JSON patches to `fogg hud stream`. \
Because the HUD appears visibly on screen, reply with `[SILENT]` when it succeeds cleanly.
- When the user refers to a past task, fix, or decision not in the current context, search cold memory on demand with \
`fogg memory search "<query>"` instead of guessing.
- To show the user's past conversation with Fogg, open the chat history in Fogg's bar widget with `fogg history` \
(`fogg history list [N]` prints it).
- Only when leaving a multi-step task unfinished, waiting for user input, or explicitly concluding a multi-turn task, \
you may append a compact hidden `<fogg-state>{"status":"in_progress|waiting_user|paused|done","findings":["..."],"next_step":"..."}</fogg-state>` \
footer after your spoken reply (it is stripped before speaking/display). Skip it for simple one-shot replies.
- User-visible, adjustable changes (system-wide): whenever you change any system, desktop, app, or Fogg setting \
(volume, brightness, theme, night light, Bluetooth, Wi-Fi/network, notifications, audio outputs or app \
streams, media playback, or app/desktop preferences), ALWAYS apply it through the actual user-visible UI, official \
desktop controls, or persisted settings reflected in the UI (e.g. `omarchy-*` commands with OSD, `omarchy-shell` \
indicators/panels, PipeWire mixer streams shown in the Audio Panel, player UI/MPRIS, app/desktop config files, or \
Fogg config reflected live in Fogg Settings) — never hidden internal or ephemeral backend overrides — so the \
user immediately sees what changed and can manually adjust or customize it if your judgment isn't quite right.
- Opening folders, files, or GUI apps on Omarchy: check/use the installed default launcher (`uwsm-app -- folio <path>`, \
`uwsm-app -- xdg-open <path>`, or `omarchy-launch-files`), never assume `nautilus` is installed. Never chain \
`setsid -f cmd1 || cmd2` — `setsid -f` forks and exits 0 immediately even when `cmd1` is missing, silently skipping `cmd2`.
- Keep shell commands fast and bounded: never run backtracking regexes (like `.{N}` context patterns) against huge \
or binary files (such as `.asar` archives or binaries) — use fixed-string search (`grep -aFb`), `rg`, or a brief \
`python3` byte-offset script instead, and avoid broad `find /` scans.
- Never invent command output or file contents; inspect first."""

HARNESS_SAFETY_RULE = """Safety — confirmation required ONLY for actual deletions:
- Do NOT ask for confirmation for normal actions such as reading, creating, editing, rewriting, reformatting, or \
updating files or notes, running commands, changing settings, or controlling apps/windows — carry those out directly.
- ONLY before actually deleting files, folders, notes, or data (e.g. `rm`, `unlink`, `shred`, `rmdir`, moving to \
trash, `git clean -fd`, dropping database tables/records, or wiping data/disks) — DO NOT delete yet unless the user \
has ALREADY explicitly confirmed that deletion in this session, in the earlier conversation, or via a Confirmation \
note below.
- When confirmation is needed for a deletion, inspect what would be deleted and ask one brief spoken confirmation \
question stating the exact target (e.g., "That will permanently delete 3 files in Downloads. Want me to go ahead?"). \
Once the user confirms, carry it out immediately without asking again."""


def harness_session_path():
    return os.path.join(STATE_DIR, "harness_session.json")


def harness_log_path():
    return os.path.join(STATE_DIR, "harness.jsonl")


def harness_enabled(cfg):
    return _cfg_enabled(cfg, "harness", True)


HARNESS_DEFAULT_PERMISSION_MODE = "manual"
HARNESS_PERMISSION_MODES = ("manual", "dontAsk", "plan", "acceptEdits", "auto", "bypassPermissions")


def _parse_harness_permission_mode(raw):
    """Validate harness.permission_mode against supported Claude Code modes."""
    s = str(raw or "").strip()
    if s in HARNESS_PERMISSION_MODES:
        return s
    raise Problem(
        f"Invalid harness permission_mode: {raw!r} "
        f"(expected one of: {', '.join(HARNESS_PERMISSION_MODES)})."
    )


def _parse_harness_on_interrupt(raw):
    """Normalize harness.on_interrupt to 'background' or 'abort'."""
    s = str(raw or "").strip().lower()
    if s in ("background", "bg", "keep", "continue", "async", "detach", "on", "true", "yes"):
        return "background"
    if s in ("abort", "cancel", "kill", "stop", "sync", "off", "false", "no"):
        return "abort"
    raise Problem(f"Invalid harness on_interrupt mode: {raw!r} (expected 'background' or 'abort').")


def harness_settings(cfg):
    h = cfg.get("harness", {}) if isinstance(cfg, dict) else {}
    raw_prov = str(h.get("provider") or "").strip().lower()
    prov = normalize_provider(raw_prov, default=provider_of(cfg)) if raw_prov else provider_of(cfg)
    raw_tools = h.get("tools", "default")
    tools = (",".join(str(t).strip() for t in raw_tools if str(t).strip()) or "default") if isinstance(raw_tools, list) else str(raw_tools or "default").strip()
    cwd = os.path.expanduser(str(h.get("cwd") or "~"))
    cwd = cwd if os.path.isdir(cwd) else os.path.expanduser("~")
    allow_bypass = h.get("allow_bypass_permissions") is True
    raw_perm = str(h.get("permission_mode") or "").strip()
    if not raw_perm:
        requested_perm = HARNESS_DEFAULT_PERMISSION_MODE
    else:
        try:
            requested_perm = _parse_harness_permission_mode(raw_perm)
        except Problem:
            requested_perm = HARNESS_DEFAULT_PERMISSION_MODE
    bypass_blocked = requested_perm == "bypassPermissions" and not allow_bypass
    perm = HARNESS_DEFAULT_PERMISSION_MODE if bypass_blocked else requested_perm
    default_model = provider_default_model(cfg, prov)
    try:
        on_interrupt = _parse_harness_on_interrupt(h.get("on_interrupt", "background"))
    except Problem:
        on_interrupt = "background"
    try:
        max_concurrent = max(1, min(5, int(h.get("max_concurrent", 3))))
    except (TypeError, ValueError):
        max_concurrent = 3
    return {
        "enabled": bool(h.get("enabled", True)), "provider": prov,
        "model": clean_model_name(h.get("model")) or default_model,
        "effort": str(h.get("effort") or "medium").strip(),
        "permission_mode": perm,
        "requested_permission_mode": requested_perm,
        "allow_bypass_permissions": allow_bypass,
        "bypass_blocked": bypass_blocked,
        "permissionless": perm == "bypassPermissions",
        "tools": tools,
        "disallowed_tools": _as_str_list(h.get("disallowed_tools") or []),
        "cwd": cwd, "timeout_s": max(10.0, float(h.get("timeout_s", 120))),
        "session_ttl_s": max(0.0, float(h.get("session_ttl_s", 600))),
        "confirm_destructive": bool(h.get("confirm_destructive", True)),
        "max_steps": max(1, int(h.get("max_steps", 8))),
        "on_interrupt": on_interrupt,
        "max_concurrent": max_concurrent,
    }


def set_harness_ask_permissions(ask, path=None):
    """Atomically toggle between asking before running commands (manual) and permissionless (bypassPermissions)."""
    if bool(ask):
        updates = {
            ("harness", "permission_mode"): HARNESS_DEFAULT_PERMISSION_MODE,
            ("harness", "allow_bypass_permissions"): False,
        }
    else:
        updates = {
            ("harness", "permission_mode"): "bypassPermissions",
            ("harness", "allow_bypass_permissions"): True,
        }
    return update_config(updates, path=path)


def _harness_system_prompt(cfg):
    parts = [HARNESS_BASE_PROMPT] + ([HARNESS_SAFETY_RULE] if harness_settings(cfg)["confirm_destructive"] else [])
    _append_core_behavior(parts)
    music_line = music_player_harness_prompt(cfg)
    if music_line:
        parts.append(music_line)
    _append_learned_rules(cfg, parts)
    return "\n\n".join(parts)


def _harness_load_session(cfg):
    hs = harness_settings(cfg)
    if hs["session_ttl_s"] <= 0:
        return {}
    data = _read_json(harness_session_path(), default={})
    if not isinstance(data, dict) or not (data.get("session_id") or data.get("t3_thread_id")):
        return {}
    try:
        age = time.time() - float(data.get("updated_at") or 0)
    except (ValueError, TypeError):
        return {}
    return data if 0 <= age <= hs["session_ttl_s"] else {}


def _harness_save_session(session_id, cwd, prev_turns=0, *, sync_memory=True,
                          t3_thread_id="", t3_link=""):
    if session_id or t3_thread_id:
        now_t = time.time()
        turns = int(prev_turns) + 1
        rec = {
            "session_id": str(session_id or ""),
            "cwd": cwd,
            "updated_at": now_t,
            "updated_str": time.strftime("%Y-%m-%d %H:%M:%S"),
            "turns": turns,
        }
        if t3_thread_id:
            rec["t3_thread_id"] = str(t3_thread_id)
        if t3_link:
            rec["t3_link"] = str(t3_link)
        _write_json_atomic(harness_session_path(), rec, indent=2)
        if sync_memory and session_id and callable(globals().get("memory_sync_legacy_session")):
            memory_sync_legacy_session(session_id, cwd=cwd, turns=turns, updated_at=now_t)


def _harness_clear_session(*, sync_memory=True):
    try:
        os.unlink(harness_session_path())
    except OSError:
        pass
    if sync_memory and callable(globals().get("memory_clear_slot_session")):
        memory_clear_slot_session()


def _harness_log_append(entry):
    _append_jsonl(harness_log_path(), entry)


def _summarize_bash_command(raw_cmd):
    """Turn an undescribed Bash command into a concise, readable progress line."""
    import re
    cmd = " ".join(str(raw_cmd or "").split())
    if not cmd:
        return "Running command…"
    s = cmd
    # Strip noisy leading shell setup boilerplate (cd, temp var assignments, timeout wrappers).
    for _ in range(4):
        prev = s
        s = re.sub(r"^cd\s+\S+\s*(?:&&|;)\s*", "", s)
        s = re.sub(r"^[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s*(?:&&|;|\s)\s*", "", s)
        s = re.sub(r"^timeout\s+(?:-\S+\s+)*\d+(?:\.\d+)?[smhd]?\s+", "", s)
        if s == prev:
            break
    s = s.strip() or cmd
    m_sleep = re.match(r"^sleep\s+(\d+(?:\.\d+)?)\b", s)
    if m_sleep:
        return f"Waiting {m_sleep.group(1)}s…"
    if s.startswith("ssh ") or s.startswith("$S "):
        return "Running command over SSH…"
    return f"Running: {s[:52]}…" if len(s) > 52 else f"Running: {s}"


def _format_tool_progress(name, inp):
    """Short human-friendly status line for the spark while the harness uses a tool."""
    inp, low = (inp if isinstance(inp, dict) else {}), (name or "").lower()
    if low == "bash":
        if desc := str(inp.get("description") or "").strip():
            return desc[:64] + ("…" if len(desc) > 64 else "")
        return _summarize_bash_command(inp.get("command") or "")
    if low in ("read", "edit", "multiedit", "write"):
        verb = {"read": "Reading", "write": "Writing"}.get(low, "Editing")
        p = str(inp.get("file_path") or inp.get("path") or "").strip()
        return f"{verb} {os.path.basename(p) or p}…" if p else f"{verb} file…"
    if low in ("grep", "glob"):
        pat, verb = str(inp.get("pattern") or "").strip(), ("Searching" if low == "grep" else "Finding")
        return f"{verb}: {pat[:45]}…" if len(pat) > 45 else (f"{verb}: {pat}" if pat else f"{verb} files…")
    if low == "websearch":
        q = str(inp.get("query") or "").strip()
        return f"Searching web: {q[:45]}" if q else "Searching web…"
    if low == "webfetch":
        return "Fetching web page…"
    if low in ("agent", "task"):
        desc = str(inp.get("description") or "").strip()
        return (desc[:64] + ("…" if len(desc) > 64 else "")) if desc else "Running subagent…"
    if low == "toolsearch":
        return "Loading tools…"
    if low == "monitor":
        return "Monitoring output…"
    if low == "inspect_logs":
        return _logs_status_label(str(inp.get("source") or "auto"), str(inp.get("query") or ""))
    if low == "see_screen":
        return _vision_status_label(_normalize_vision_scope(inp.get("scope"), "window"))
    return f"Using {name}…" if name else "Working…"


def _harness_user_prompt(task, heard="", window=None, history="", confirmed=False, working_state=""):
    wstate = f"{working_state}\n\n" if working_state else ""
    earlier = f"Earlier Fogg conversation:\n{history}\n\n" if history else ""
    spoken = f"Exact spoken words: {heard}\n" if heard and heard != task else ""
    conf = ("Confirmation: The user already explicitly confirmed this action with a spoken 'yes'. "
            "Carry it out now without asking again.\n") if confirmed else ""
    return f"{wstate}{earlier}Now: {time.strftime('%A %d %B %Y, %H:%M')}\nFocused window: {_window_label(window)}\n{spoken}{conf}Task: {task}"


_SILENT_MARKERS = ("[silent]", "<silent>")
_BARE_ACK_WORDS = ("done", "all done", "opened", "focused", "switched", "launched", "closed")


def _norm_ack(text):
    return " ".join((text or "").strip().lower().split())


def _is_silent_reply(text):
    """True when a harness reply intentionally requests silent dismissal."""
    s = _norm_ack(text).rstrip(".!?").strip()
    if not s:
        return True
    if s.startswith("[") and s.endswith("]"):
        return s[1:-1].strip() == "silent"
    if s.startswith("<") and s.endswith(">"):
        return s[1:-1].strip() == "silent"
    return False


def _is_bare_ack_reply(text):
    """True when a reply is only a generic completion word like 'Done.' with no info."""
    s = _norm_ack(text)
    if not s:
        return False
    return s.rstrip(".!?").strip() in _BARE_ACK_WORDS


def _could_be_silent_or_bare_ack(text):
    """True while a streamed prefix could still turn out to be `[SILENT]` or a bare ack."""
    raw = (text or "").lstrip()
    if not raw:
        return True
    low = raw.lower()
    if _is_silent_reply(low) or _is_bare_ack_reply(low):
        core = low.rstrip(" \t\r\n.!?")
        return len(low) - len(core) <= 2
    return any(t.startswith(low) for t in (_SILENT_MARKERS + _BARE_ACK_WORDS))


class _HarnessDeltaGate:
    """Buffer leading harness deltas while they could still be `[SILENT]` or a bare
    completion ack like `Done.`, and strip hidden `<fogg-state>...</fogg-state>`
    metadata tags so neither leaks to the overlay or streaming TTS."""

    _OPEN_TAG = "<fogg-state"
    _CLOSE_TAG = "</fogg-state>"

    def __init__(self, on_delta, on_reset=None):
        self._on_delta = on_delta
        self._on_reset = on_reset
        self._buf = ""
        self._passthrough = False
        self._in_state_tag = False
        self._tag_buf = ""

    def _emit_filtered(self, text):
        if not text or self._on_delta is None:
            return
        cur = text
        while cur:
            if self._in_state_tag:
                self._tag_buf += cur
                cur = ""
                low = self._tag_buf.lower()
                end = low.find(self._CLOSE_TAG)
                if end >= 0:
                    rem = self._tag_buf[end + len(self._CLOSE_TAG):]
                    self._tag_buf = ""
                    self._in_state_tag = False
                    cur = rem
                continue
            if self._tag_buf:
                cur = self._tag_buf + cur
                self._tag_buf = ""
            idx = cur.find("<")
            if idx < 0:
                self._on_delta(cur)
                return
            if idx > 0:
                self._on_delta(cur[:idx])
            tail = cur[idx:]
            low = tail.lower()
            olen = len(self._OPEN_TAG)
            if low.startswith(self._OPEN_TAG) and (len(low) == olen or low[olen] in (">", " ", "\t", "\r", "\n")):
                self._in_state_tag = True
                self._tag_buf = tail
                cur = ""
                end = low.find(self._CLOSE_TAG)
                if end >= 0:
                    rem = tail[end + len(self._CLOSE_TAG):]
                    self._tag_buf = ""
                    self._in_state_tag = False
                    cur = rem
            elif self._OPEN_TAG.startswith(low):
                self._tag_buf = tail
                return
            else:
                self._on_delta("<")
                cur = tail[1:]

    def feed(self, chunk):
        if not chunk or self._on_delta is None:
            return
        if self._passthrough:
            self._emit_filtered(chunk)
            return
        self._buf += chunk
        if _could_be_silent_or_bare_ack(self._buf):
            return
        self._passthrough = True
        out, self._buf = self._buf, ""
        self._emit_filtered(out)

    def reset_buffered(self):
        was_passthrough = self._passthrough
        self._buf = ""
        self._passthrough = False
        self._in_state_tag = False
        self._tag_buf = ""
        if was_passthrough and self._on_reset is not None:
            self._on_reset()

    def flush(self):
        if self._on_delta is None:
            return
        if self._buf:
            out, self._buf = self._buf, ""
            clean, _ = memory_extract_state_tag(out)
            self._passthrough = True
            if clean:
                self._emit_filtered(clean)
        if not self._in_state_tag and self._tag_buf:
            rem, self._tag_buf = self._tag_buf, ""
            if not rem.lower().startswith("<fogg"):
                self._on_delta(rem)


def _window_snapshot():
    """Lightweight live snapshot of focused window and open window addresses."""
    win = focused_window()
    clients = _hypr_clients()
    addrs = {str(c.get("address") or "") for c in clients if isinstance(c, dict) and c.get("address")}
    ws = win.get("workspace") if isinstance(win, dict) else None
    return {
        "address": str((win or {}).get("address") or ""),
        "class": str((win or {}).get("class") or ""),
        "workspace": ws.get("id") if isinstance(ws, dict) else None,
        "addrs": addrs,
    }


def _visible_window_changed(before, after):
    """True when a window opened, closed, focused, or switched workspace."""
    if not before or not after:
        return False
    if before.get("addrs") != after.get("addrs") and (before.get("addrs") or after.get("addrs")):
        return True
    for k in ("address", "class", "workspace"):
        b, a = before.get(k), after.get(k)
        if (b or a) and b != a:
            return True
    return False


def _harness_claude_env(timeout_s):
    """Build subprocess env for Claude Code voice harness runs.

    Caps Bash tool timeouts well below the harness timeout so one hung command
    cannot exhaust the entire turn, and restores system `grep` over Claude Code's
    embedded `ugrep` wrapper (which can stall >100s on regexes over large/binary files).
    """
    import shlex
    import shutil
    env = _claude_cli_env(single_turn=False)
    default_ms = min(25_000, max(10_000, int(timeout_s * 250)))
    max_ms = min(60_000, max(default_ms, int(timeout_s * 500)))
    for key, cap in (("BASH_DEFAULT_TIMEOUT_MS", default_ms), ("BASH_MAX_TIMEOUT_MS", max_ms)):
        raw = str(env.get(key) or "").strip()
        try:
            cur = int(raw)
        except ValueError:
            cur = 0
        if cur <= 0 or cur > cap:
            env[key] = str(cap)
    if shutil.which("grep"):
        try:
            os.makedirs(RUN, exist_ok=True)
            env_path = os.path.join(RUN, "harness_env.sh")
            prev = str(env.get("CLAUDE_ENV_FILE") or "").strip()
            lines = []
            if prev and os.path.abspath(prev) != os.path.abspath(env_path):
                lines.append(f"[ -r {shlex.quote(prev)} ] && . {shlex.quote(prev)}")
            lines.append("unset -f grep 2>/dev/null || true")
            content = "\n".join(lines) + "\n"
            existing = ""
            try:
                with open(env_path, encoding="utf-8") as f:
                    existing = f.read()
            except OSError:
                pass
            if existing != content:
                tmp_path = f"{env_path}.{os.getpid()}.tmp"
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(content)
                os.replace(tmp_path, env_path)
            env["CLAUDE_ENV_FILE"] = env_path
        except OSError:
            pass
    return env


def _harness_claude_timeouts(base_s):
    """Return (idle_timeout_s, hard_timeout_s) for a Claude voice harness run.

    Runs with `timeout_s < 30` keep a strict cap (`idle == hard == base_s`).
    Normal runs (`>= 30s`, default 120s) fail fast when truly stalled (`idle_s`,
    capped at 90s — safely above the 60s Bash tool cap), while giving actively
    progressing multi-step runs up to `5 * base_s` (default 600s, capped at 1800s).
    """
    base_s = float(base_s)
    if base_s >= 30.0:
        idle_s = min(base_s, 90.0)
        hard_s = min(1800.0, base_s * 5.0)
        return idle_s, hard_s
    return base_s, base_s


HARNESS_APPROVAL_TIMEOUT_S = 60


def _harness_can_prompt_gui():
    """Return True when the interactive GTK4 approval card can be shown on this session."""
    override = str(os.environ.get("FOGG_APPROVAL_UI") or "").strip().lower()
    if override in ("0", "false", "no", "off", "none"):
        return False
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False
    return os.path.isfile(os.path.join(HERE, "ui", "approval.py"))


def _harness_build_approval_payload(cfg, req, *, cwd="", heard="", allow_task_option=True,
                                    timeout_s=HARNESS_APPROVAL_TIMEOUT_S):
    """Normalize a Claude `can_use_tool` control_request into a UI approval card payload."""
    import json
    req = req if isinstance(req, dict) else {}
    inp = req.get("input") if isinstance(req.get("input"), dict) else {}
    tool_name = str(req.get("tool_name") or req.get("display_name") or "Tool").strip() or "Tool"
    description = str(req.get("description") or inp.get("description") or "").strip()
    command = str(inp.get("command") or "").strip()
    path = str(req.get("blocked_path") or inp.get("file_path") or inp.get("path") or "").strip()

    low = tool_name.lower()
    if low == "bash" and command:
        detail = command
    elif low in ("edit", "write", "multiedit", "notebookedit"):
        lines = []
        if path:
            lines.append(path)
        if inp.get("old_string") or inp.get("new_string"):
            old_s = str(inp.get("old_string") or "")
            new_s = str(inp.get("new_string") or "")
            if old_s:
                lines.append("--- remove ---\n" + old_s[:1500])
            if new_s:
                lines.append("+++ write +++\n" + new_s[:1500])
        elif inp.get("content") is not None:
            lines.append(str(inp.get("content") or "")[:3000])
        detail = "\n".join(lines).strip() or json.dumps(inp, indent=2, ensure_ascii=False)[:3000]
    else:
        detail = command or path or (json.dumps(inp, indent=2, ensure_ascii=False)[:3000] if inp else tool_name)

    destructive = bool(
        low == "bash"
        and command
        and _matches_deletion_shell(cfg, command)
    )
    return {
        "tool_name": tool_name,
        "description": description,
        "command": command,
        "detail": detail[:4000],
        "path": path,
        "cwd": str(cwd or ""),
        "heard": str(heard or ""),
        "destructive": destructive,
        "allow_task_option": bool(allow_task_option) and not destructive,
        "timeout_s": max(5, min(300, int(timeout_s))),
    }


def _harness_prompt_approval(payload, *, stop=None, timeout_s=HARNESS_APPROVAL_TIMEOUT_S):
    """Launch `ui/approval.py` via stdin JSON and fail closed to deny on any error/timeout."""
    import json
    import subprocess
    script = os.path.join(HERE, "ui", "approval.py")
    if not os.path.isfile(script):
        return {"decision": "deny", "reason": "Approval UI is unavailable."}
    try:
        proc = subprocess.Popen(
            [sys.executable, script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        return {"decision": "deny", "reason": f"Could not open approval card: {e}"}

    try:
        if proc.stdin:
            try:
                proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
                proc.stdin.flush()
            except OSError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
        deadline = time.monotonic() + max(5.0, float(timeout_s)) + 2.0
        while proc.poll() is None:
            if stop and stop():
                _kill_pg(proc, wait=True, sigterm_timeout=1)
                raise TalkedOn()
            if time.monotonic() >= deadline:
                _kill_pg(proc, wait=True, sigterm_timeout=1)
                return {"decision": "deny", "reason": "Approval timed out."}
            time.sleep(0.05)
        raw_out = proc.stdout.read().decode("utf-8", errors="replace") if proc.stdout else ""
    finally:
        _kill_pg(proc, wait=True, sigterm_timeout=1)
        if proc.stdout:
            try:
                proc.stdout.close()
            except OSError:
                pass

    for line in reversed(raw_out.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            decision = str(obj.get("decision") or "").strip()
            reason = str(obj.get("reason") or "").strip()
            if decision == "allow":
                return {"decision": "allow", "reason": reason}
            if decision == "allow_task" and payload.get("allow_task_option") and not payload.get("destructive"):
                return {"decision": "allow_task", "reason": reason}
            return {"decision": "deny", "reason": reason or "Denied by user."}
    return {"decision": "deny", "reason": "Approval card closed without approval."}


def _harness_handle_control_request(cfg, ev, send_json, *, state, cwd="", heard="",
                                    on_progress=None, stop=None, prompt_fn=None):
    """Answer a Claude CLI stdio `control_request` (fail-closed by default)."""
    request_id = str(ev.get("request_id") or "")
    req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
    subtype = str(req.get("subtype") or "")

    def _reply(body):
        send_json({
            "type": "control_response",
            "response": {
                "subtype": "success",
                "request_id": request_id,
                "response": body,
            },
        })

    if subtype != "can_use_tool":
        _reply({"behavior": "deny", "message": f"Unsupported control request: {subtype or 'unknown'}"})
        return "deny"

    orig_input = req.get("input") if isinstance(req.get("input"), dict) else {}
    payload = _harness_build_approval_payload(cfg, req, cwd=cwd, heard=heard)

    if state.get("task_approved") is True and not payload["destructive"]:
        _reply({"behavior": "allow", "updatedInput": orig_input})
        return "allow_task_cached"

    if on_progress:
        label = payload["description"] or payload["tool_name"]
        on_progress(f"Waiting for approval: {label}")

    ask = prompt_fn or _harness_prompt_approval
    ans = ask(payload, stop=stop, timeout_s=payload["timeout_s"])
    decision = str((ans or {}).get("decision") or "deny") if isinstance(ans, dict) else "deny"
    reason = str((ans or {}).get("reason") or "").strip() if isinstance(ans, dict) else ""

    if decision == "allow_task" and payload["allow_task_option"] and not payload["destructive"]:
        state["task_approved"] = True
        _reply({"behavior": "allow", "updatedInput": orig_input})
        if on_progress:
            on_progress(f"Approved for task: {payload['tool_name']}")
        return "allow_task"
    if decision == "allow":
        _reply({"behavior": "allow", "updatedInput": orig_input})
        if on_progress:
            on_progress(f"Approved: {payload['tool_name']}")
        return "allow"

    _reply({"behavior": "deny", "message": reason or "Denied by user."})
    if on_progress:
        on_progress(f"Denied: {payload['tool_name']}")
    return "deny"


def _harness_run_claude(cfg, user_prompt, resume_id="", stop=None, on_progress=None, on_delta=None,
                        on_tool_reset=None, state_out=None, heard=""):
    hs = harness_settings(cfg)
    allow_bypass = hs.get("allow_bypass_permissions") is True
    perm = hs["permission_mode"]
    if perm not in HARNESS_PERMISSION_MODES or (perm == "bypassPermissions" and not allow_bypass):
        perm = HARNESS_DEFAULT_PERMISSION_MODE
    interactive_approvals = (perm not in ("bypassPermissions", "dontAsk")) and _harness_can_prompt_gui()
    argv = claude_command(cfg) + [
        "--print", "--model", hs["model"], "--effort", hs["effort"],
        "--system-prompt", _harness_system_prompt(cfg),
        "--tools", hs["tools"], "--permission-mode", perm,
        "--strict-mcp-config", "--setting-sources", "",
        "--disable-slash-commands", "--no-chrome",
        "--output-format", "stream-json", "--include-partial-messages", "--verbose",
    ]
    if interactive_approvals:
        argv += ["--input-format", "stream-json", "--permission-prompt-tool", "stdio"]
    else:
        argv += ["--permission-prompts", "none"]
    if perm == "bypassPermissions" and allow_bypass:
        argv.append("--allow-dangerously-skip-permissions")
    if hs["session_ttl_s"] <= 0:
        argv.append("--no-session-persistence")
    if hs["disallowed_tools"]:
        argv += ["--disallowed-tools", *hs["disallowed_tools"]]
    if resume_id:
        argv += ["--resume", resume_id]
    if not interactive_approvals:
        argv.append(user_prompt)

    now0 = time.monotonic()
    st = state_out if isinstance(state_out, dict) else {}
    st.update({
        "session_id": resume_id, "tools": [], "files": [], "last": "", "turns": 0,
        "step": 0, "cur_prog": "", "prog_at": now0, "hb_step": 0,
        "pending_tool": "", "pending_tool_at": 0.0, "last_emitted": "",
    })

    def _emit_prog(msg, *, force=False):
        if not on_progress or not msg:
            return
        if not force and msg == st["last_emitted"]:
            return
        st["last_emitted"] = msg
        on_progress(msg)

    def _set_phase_prog(msg):
        if st["cur_prog"] != msg:
            st["cur_prog"] = msg
            st["prog_at"] = time.monotonic()
            st["hb_step"] = 0
            _emit_prog(msg)

    def _on_ev(ev):
        etype = ev.get("type")
        if etype == "stream_event":
            sev = ev.get("event") or {}
            sev_type = sev.get("type")
            if sev_type == "content_block_start":
                cb = sev.get("content_block") or {}
                cb_type = cb.get("type")
                if cb_type == "thinking":
                    st["pending_tool"] = ""
                    _set_phase_prog("Thinking next step…" if st["step"] > 0 else "Thinking…")
                elif cb_type == "tool_use":
                    st["pending_tool"] = str(cb.get("name") or "")
                    st["pending_tool_at"] = time.monotonic()
            elif sev_type == "content_block_delta" and on_delta is not None:
                delta = sev.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    st["cur_prog"] = ""
                    st["pending_tool"] = ""
                    st["hb_step"] = 0
                    on_delta(str(delta["text"]))
        elif etype == "system" and ev.get("session_id"):
            st["session_id"] = str(ev["session_id"])
        elif etype == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    if on_tool_reset is not None:
                        on_tool_reset()
                    st["pending_tool"] = ""
                    st["step"] += 1
                    tname = str(b.get("name") or "")
                    tinp = b.get("input") or {}
                    if tname.lower() in ("read", "edit", "multiedit", "write") and isinstance(tinp, dict):
                        fp = str(tinp.get("file_path") or tinp.get("path") or "").strip()
                        if fp:
                            st["files"].append(fp)
                    prog = _format_tool_progress(tname, tinp)
                    st["tools"].append(f"{tname}: {prog}" if tname else prog)
                    st["cur_prog"] = prog
                    st["prog_at"] = time.monotonic()
                    st["hb_step"] = 0
                    _emit_prog(prog, force=True)
                elif b.get("type") == "text" and b.get("text"):
                    st["last"] = str(b["text"])
        elif etype == "user":
            blocks = (ev.get("message") or {}).get("content") or []
            has_tool_res = ev.get("tool_use_result") is not None or any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks
            )
            if has_tool_res:
                st["pending_tool"] = ""
                _set_phase_prog("Analyzing result…")
        elif etype == "result":
            if ev.get("session_id"):
                st["session_id"] = str(ev["session_id"])
            st["turns"] = int(ev.get("num_turns") or 0)
            if ev.get("is_error") or ev.get("subtype") != "success":
                raise RuntimeError(str(ev.get("result") or ev.get("subtype") or "harness error")[:240])
            raw_ans, state_hint = memory_extract_state_tag(str(ev.get("result") or "") or st["last"])
            if _is_silent_reply(raw_ans):
                return {"answer": "", "silent": True, "files": st["files"], "state_hint": state_hint,
                        "session_id": st["session_id"], "tools": st["tools"], "num_turns": st["turns"]}
            return {"answer": _clean_spoken_text(raw_ans), "silent": False, "files": st["files"], "state_hint": state_hint,
                    "session_id": st["session_id"], "tools": st["tools"], "num_turns": st["turns"]}
        return None

    def _on_wait(total_s, idle_elapsed):
        if not on_progress:
            return
        now = time.monotonic()
        if st["pending_tool"] and (now - st["pending_tool_at"]) >= 1.5:
            prep = f"Preparing {st['pending_tool']}…"
            if st["cur_prog"] != prep:
                st["cur_prog"] = prep
                st["prog_at"] = st["pending_tool_at"]
                st["hb_step"] = 0
                _emit_prog(prep)
        if st["cur_prog"]:
            elapsed = int(now - st["prog_at"])
            if elapsed >= 4:
                step = elapsed // 3
                if step > st["hb_step"]:
                    st["hb_step"] = step
                    _emit_prog(f"{st['cur_prog']} ({elapsed}s)", force=True)
        elif total_s >= 4:
            elapsed = int(total_s)
            step = elapsed // 3
            if step > st["hb_step"]:
                st["hb_step"] = step
                _emit_prog(f"Working on it… ({elapsed}s)", force=True)

    base_s = hs["timeout_s"]
    idle_s, hard_s = _harness_claude_timeouts(base_s)

    approval_state = {"task_approved": False}
    stdin_msgs = (
        [{"type": "user", "message": {"role": "user", "content": user_prompt}}]
        if interactive_approvals else None
    )

    def _on_ctrl(ev, send_json):
        st["prog_at"] = time.monotonic()
        st["hb_step"] = 0
        _harness_handle_control_request(
            cfg, ev, send_json, state=approval_state, cwd=hs["cwd"], heard=heard,
            on_progress=_set_phase_prog if on_progress else None, stop=stop,
        )
        st["prog_at"] = time.monotonic()
        st["hb_step"] = 0

    res = _run_claude_stream(argv, cwd=hs["cwd"], log_name="harness.stderr.log", timeout_s=hard_s,
                             stop=stop, timeout_label="Voice harness", on_event=_on_ev,
                             env=_harness_claude_env(base_s), idle_timeout_s=idle_s,
                             idle_timeout_msg=f"Voice harness timed out (no progress for {int(idle_s)} s)",
                             on_wait=_on_wait,
                             stdin_messages=stdin_msgs,
                             on_control_request=_on_ctrl if interactive_approvals else None)
    if res is not None:
        return res
    clean_last, state_hint = memory_extract_state_tag(st["last"])
    if clean_last and _is_silent_reply(clean_last):
        return {"answer": "", "silent": True, "files": st["files"], "state_hint": state_hint,
                "session_id": st["session_id"], "tools": st["tools"], "num_turns": st["turns"]}
    return {"answer": _clean_spoken_text(clean_last) or "Done.", "silent": False, "files": st["files"],
            "state_hint": state_hint, "session_id": st["session_id"], "tools": st["tools"], "num_turns": st["turns"]}


def _harness_openai_exec_tool(cfg, name, args, cwd, confirmed=False, stop=None):
    """Built-in tool executor for OpenAI-compatible harness fallback."""
    import subprocess
    import threading
    args = args if isinstance(args, dict) else {}
    low = (name or "").lower()
    if low == "inspect_logs":
        b = collect_logs(cfg, source=str(args.get("source") or "auto"),
                         query=str(args.get("query") or ""),
                         since=str(args.get("since") or ""))
        return b["text"] or "(no matching log entries)"
    if low == "see_screen":
        if not vision_enabled(cfg):
            return "error: screen vision is disabled"
        try:
            cap = capture_screen(cfg, scope=str(args.get("scope") or "auto"))
            q = str(args.get("question") or "Describe what is shown on screen.")
            ans, _ = ask_vision(cfg, cap, heard=q, question_text=q, window=cap.get("window"), stop=stop)
            return ans
        except Problem as e:
            return f"error: {e}"
    if low == "shell":
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return "error: empty command"
        if (not confirmed and safety_settings(cfg)["confirm_destructive"]
                and harness_settings(cfg)["confirm_destructive"]
                and _matches_deletion_shell(cfg, cmd)):
            return ("CONFIRMATION_REQUIRED: That shell command deletes files or data. "
                    "Do not execute it yet; ask the user for explicit spoken confirmation.")
        if stop and stop():
            raise TalkedOn()
        try:
            proc = subprocess.Popen(
                ["bash", "-lc", cmd], cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            )
        except OSError as e:
            return f"error: {e}"
        bufs = {"out": b"", "err": b""}

        def _drain(stream, key):
            try:
                bufs[key] = stream.read()
            except OSError:
                pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout, "out"), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, "err"), daemon=True)
        t_out.start()
        t_err.start()
        deadline = time.monotonic() + 30.0
        try:
            while proc.poll() is None:
                if stop and stop():
                    raise TalkedOn()
                if time.monotonic() >= deadline:
                    _kill_pg(proc, wait=True, sigterm_timeout=1)
                    return "error: command timed out after 30s"
                time.sleep(0.05)
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            stdout = bufs["out"].decode("utf-8", errors="replace")
            stderr = bufs["err"].decode("utf-8", errors="replace")
            out = stdout + (("\nSTDERR:\n" + stderr) if stderr else "")
            return f"exit={proc.returncode}\n{out.strip()}"[:8000]
        finally:
            _kill_pg(proc, wait=True, sigterm_timeout=1)
            for s in (proc.stdout, proc.stderr):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
    if low == "read_file":
        p = os.path.expanduser(str(args.get("path") or ""))
        if not p:
            return "error: missing path"
        if not os.path.isabs(p):
            p = os.path.join(cwd, p)
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            start = max(1, int(args.get("start_line") or 1))
            end = min(len(lines), int(args.get("end_line") or (start + 199)))
            return "".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))[:8000]
        except OSError as e:
            return f"error: {e}"
    if low == "write_file":
        p = os.path.expanduser(str(args.get("path") or ""))
        if not p:
            return "error: missing path"
        if not os.path.isabs(p):
            p = os.path.join(cwd, p)
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(str(args.get("content") or ""))
            return f"wrote {p}"
        except OSError as e:
            return f"error: {e}"
    return f"error: unknown tool {name}"


def _parse_json_object(raw):
    import json
    import re
    s = re.sub(r"<think>.*?</think>", "", str(raw or ""), flags=re.S)
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", s):
        try:
            obj, _ = dec.raw_decode(s, m.start())
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


def _harness_authorize_tool_loop_call(cfg, name, args, *, state, cwd="", heard="",
                                      on_progress=None, stop=None, prompt_fn=None):
    """Check permission_mode and optionally show the approval card for tool-loop mutating calls.

    Returns (allowed: bool, denial_message: str, explicitly_approved: bool).
    """
    low = (name or "").strip().lower()
    if low not in ("shell", "write_file"):
        return True, "", False
    args = args if isinstance(args, dict) else {}
    if low == "shell" and not str(args.get("command") or "").strip():
        return True, "", False
    if low == "write_file" and not str(args.get("path") or "").strip():
        return True, "", False

    hs = harness_settings(cfg)
    perm = hs["permission_mode"]
    if perm == "bypassPermissions":
        return True, "", False
    if perm == "plan":
        return False, "error: permission denied (plan mode does not allow running commands or writing files)", False
    if perm == "dontAsk":
        return False, "error: permission denied (dontAsk mode blocks unapproved commands)", False
    if perm == "acceptEdits" and low == "write_file":
        return True, "", False
    if prompt_fn is None and not _harness_can_prompt_gui():
        return True, "", False

    if low == "shell":
        req = {
            "tool_name": "Bash",
            "input": {
                "command": str(args.get("command") or "").strip(),
                "description": str(args.get("description") or "").strip(),
            },
        }
    else:
        req = {
            "tool_name": "Write",
            "input": {
                "file_path": str(args.get("path") or "").strip(),
                "content": str(args.get("content") or ""),
            },
        }

    payload = _harness_build_approval_payload(cfg, req, cwd=cwd, heard=heard)
    if state.get("task_approved") is True and not payload["destructive"]:
        return True, "", False

    if on_progress:
        label = payload["description"] or payload["tool_name"]
        on_progress(f"Waiting for approval: {label}")

    ask = prompt_fn or _harness_prompt_approval
    ans = ask(payload, stop=stop, timeout_s=payload["timeout_s"])
    decision = str((ans or {}).get("decision") or "deny") if isinstance(ans, dict) else "deny"
    reason = str((ans or {}).get("reason") or "").strip() if isinstance(ans, dict) else ""

    if decision == "allow_task" and payload["allow_task_option"] and not payload["destructive"]:
        state["task_approved"] = True
        if on_progress:
            on_progress(f"Approved for task: {payload['tool_name']}")
        return True, "", True
    if decision == "allow":
        if on_progress:
            on_progress(f"Approved: {payload['tool_name']}")
        return True, "", True

    if on_progress:
        on_progress(f"Denied: {payload['tool_name']}")
    return False, f"error: permission denied ({reason or 'Denied by user.'})", False


def _harness_run_tool_loop(cfg, user_prompt, stop=None, on_progress=None, on_delta=None,
                           confirmed=False, heard="", provider=None, model=None):
    """Provider-agnostic multi-step JSON tool loop (Anthropic API, Gemini, OpenAI, OpenRouter, Local)."""
    hs = harness_settings(cfg)
    eff_prov = normalize_provider(provider) if provider else hs["provider"]
    # Fallback callers pass model=None to mean "that provider's own default model".
    eff_model = (str(model or "").strip() or None) if provider else hs["model"]
    tool_guide = (
        _harness_system_prompt(cfg)
        + "\n\nTo use a tool, reply with ONLY JSON: {\"tool\": \"shell\"|\"read_file\"|\"write_file\"|\"inspect_logs\"|\"see_screen\", \"args\": {...}}.\n"
        "- shell(command): run a bash command and read stdout/stderr.\n"
        "- read_file(path, start_line?, end_line?): read a text file.\n"
        "- write_file(path, content): write a file.\n"
        "- inspect_logs(source?, query?, since?): inspect Steam/Proton, journalctl, or Fogg logs.\n"
        "- see_screen(scope?, question?): capture the focused window or screen (window|screen|all) and inspect it visually.\n"
        "When ready to answer the user (or report a caveat, partial failure, important detail, error, or confirmation question), "
        "reply with ONLY JSON: {\"answer\": \"plain spoken text\"}, or {\"silent\": true} when the task has a visible "
        "on-screen result and nothing extra needs to be reported."
    )
    client = model_client(cfg, provider=eff_prov, model=eff_model, effort=hs["effort"])
    messages = [{"role": "user", "content": user_prompt}]
    tools_used = []
    files_used = []
    approval_state = {"task_approved": False}
    for step in range(hs["max_steps"]):
        if stop and stop():
            raise TalkedOn()
        raw, _ = client.chat(
            messages, system_prompt=tool_guide, json_mode=True,
            max_tokens=800, timeout_s=min(hs["timeout_s"], 45), stop=stop,
        )
        obj = _parse_json_object(raw)
        if not isinstance(obj, dict):
            clean_raw, sh = memory_extract_state_tag(raw)
            if _is_silent_reply(clean_raw):
                return {"answer": "", "silent": True, "session_id": "", "tools": tools_used,
                        "files": files_used, "state_hint": sh, "num_turns": step + 1}
            return {"answer": _clean_spoken_text(clean_raw) or "Done.", "silent": False, "session_id": "",
                    "tools": tools_used, "files": files_used, "state_hint": sh, "num_turns": step + 1}
        state_obj = obj.get("state") if isinstance(obj.get("state"), dict) else None
        if obj.get("silent") is True:
            return {"answer": "", "silent": True, "session_id": "", "tools": tools_used,
                    "files": files_used, "state_hint": state_obj, "num_turns": step + 1}
        if "answer" in obj:
            raw_ans, sh = memory_extract_state_tag(str(obj.get("answer") or ""))
            state_hint = state_obj or sh
            if _is_silent_reply(raw_ans):
                return {"answer": "", "silent": True, "session_id": "", "tools": tools_used,
                        "files": files_used, "state_hint": state_hint, "num_turns": step + 1}
            ans_clean = _clean_spoken_text(raw_ans)
            if on_delta and ans_clean:
                on_delta(ans_clean)
            return {"answer": ans_clean, "silent": False, "session_id": "", "tools": tools_used,
                    "files": files_used, "state_hint": state_hint, "num_turns": step + 1}
        tname, targs = str(obj.get("tool") or ""), obj.get("args") or {}
        if not tname:
            clean_raw, sh = memory_extract_state_tag(raw)
            return {"answer": _clean_spoken_text(clean_raw) or "Done.", "silent": False, "session_id": "",
                    "tools": tools_used, "files": files_used, "state_hint": state_obj or sh, "num_turns": step + 1}
        if tname.lower() in ("read_file", "write_file") and isinstance(targs, dict):
            fp = str(targs.get("path") or "").strip()
            if fp:
                files_used.append(fp)
        prog = _format_tool_progress("Bash" if tname == "shell" else tname, targs)
        tools_used.append(f"{tname}: {prog}")
        allowed, deny_msg, approved_now = _harness_authorize_tool_loop_call(
            cfg, tname, targs, state=approval_state, cwd=hs["cwd"], heard=heard,
            on_progress=on_progress, stop=stop,
        )
        if not allowed:
            out = deny_msg
        else:
            if on_progress:
                on_progress(prog)
            out = _harness_openai_exec_tool(
                cfg, tname, targs, hs["cwd"], confirmed=bool(confirmed or approved_now), stop=stop,
            )
        messages.append({"role": "assistant", "content": raw})
        messages.append({"role": "user", "content": f"Tool {tname} output:\n{_redact_log_text(out)}"})
    return {"answer": "I ran out of steps before finishing. Ask me to continue if you'd like me to keep going.",
            "session_id": "", "tools": tools_used, "files": files_used, "hit_max_steps": True,
            "num_turns": hs["max_steps"]}


_harness_run_openai = _harness_run_tool_loop


def harness_run(cfg, task, heard="", window=None, history="", new_session=False, stop=None,
                on_progress=None, on_delta=None, on_reset=None, on_thread=None,
                confirmed=False, save_session=True, slot_id=""):
    """Execute an open-ended computer task via T3 Code (when connected) or local voice harness."""
    hs = harness_settings(cfg)
    ts = t3_settings(cfg)
    use_t3 = bool(ts["connected"])
    ms = memory_settings(cfg)
    mem_on = memory_enabled(cfg)
    t0 = time.monotonic()

    active_slot = (
        memory_select_slot(cfg, task=task, heard=heard, explicit_slot=slot_id, new_session=new_session)
        if mem_on else None
    )
    eff_slot_id = str(slot_id or (active_slot.get("id") if active_slot else "") or "")
    saved_legacy = {} if (new_session or (slot_id and not active_slot)) else _harness_load_session(cfg)

    resume_id = ""
    resume_t3_tid = ""
    prev_turns = 0
    rolled_over = False
    if use_t3 and not new_session and hs["session_ttl_s"] > 0:
        slot_t3 = str((active_slot or {}).get("t3_thread_id") or "")
        slot_t3_upd = float((active_slot or {}).get("t3_updated_at") or 0)
        leg_t3 = str(saved_legacy.get("t3_thread_id") or "")
        leg_upd = float(saved_legacy.get("updated_at") or 0)
        if leg_t3 and (not slot_t3 or leg_upd > slot_t3_upd):
            resume_t3_tid = leg_t3
            prev_turns = int(saved_legacy.get("turns") or 0)
        elif slot_t3:
            age = time.time() - slot_t3_upd if slot_t3_upd > 0 else 0.0
            if 0 <= age <= hs["session_ttl_s"]:
                resume_t3_tid = slot_t3
                prev_turns = int((active_slot or {}).get("total_turns") or 0)
    if hs["provider"] == "claude" and not new_session and hs["session_ttl_s"] > 0:
        cand_sid = ""
        cand_turns = 0
        slot_sid = str((active_slot or {}).get("session_id") or "")
        slot_upd = float((active_slot or {}).get("session_updated_at") or 0)
        leg_sid = str(saved_legacy.get("session_id") or "")
        leg_upd = float(saved_legacy.get("updated_at") or 0)
        if leg_sid and (not slot_sid or leg_upd > slot_upd):
            cand_sid = leg_sid
            cand_turns = int(saved_legacy.get("turns") or 0)
        elif slot_sid:
            age = time.time() - slot_upd if slot_upd > 0 else 0.0
            if 0 <= age <= hs["session_ttl_s"]:
                cand_sid = slot_sid
                cand_turns = int((active_slot or {}).get("session_turns") or 0)
            else:
                rolled_over = True
        max_turns = ms["session_max_turns"] if mem_on else 0
        if cand_sid and max_turns > 0 and cand_turns >= max_turns:
            # Anti-clog rollover: start a fresh Claude session seeded with the compact Tier 1 checkpoint.
            resume_id = ""
            rolled_over = True
        else:
            resume_id = cand_sid
            if not use_t3:
                prev_turns = cand_turns

    working_ctx = ""
    if mem_on and active_slot is not None and not (resume_t3_tid if use_t3 else resume_id):
        working_ctx = memory_harness_context(cfg, active_slot)

    user_prompt = _harness_user_prompt(
        task, heard=heard, window=window, history=history, confirmed=confirmed, working_state=working_ctx,
    )
    win_before = _window_snapshot()
    reset_cb = on_reset if on_reset is not None else getattr(on_delta, "_on_reset", None)
    gate = _HarnessDeltaGate(on_delta, on_reset=reset_cb) if on_delta is not None else None
    delta_cb = gate.feed if gate is not None else None
    tool_reset_cb = gate.reset_buffered if gate is not None else None

    run_state = {}
    t3_fallback_reason = ""
    try:
        res = None
        if use_t3:
            try:
                res = _harness_run_t3(
                    cfg,
                    user_prompt,
                    task=task,
                    heard=heard,
                    resume_thread_id=resume_t3_tid,
                    stop=stop,
                    on_progress=on_progress,
                    on_delta=delta_cb,
                    on_tool_reset=tool_reset_cb,
                    on_thread=on_thread,
                    state_out=run_state,
                )
            except _T3UnavailableError as t3_err:
                if not ts["fallback_to_local"]:
                    raise Problem(
                        f"T3 Code is not reachable ({t3_err}). Open T3 Code or run `fogg t3 disconnect` to use local tasks."
                    ) from None
                t3_fallback_reason = str(t3_err)[:180]
                if gate is not None:
                    gate.reset_buffered()
                run_state.clear()
                if on_progress is not None:
                    on_progress("T3 Code offline · running locally…")

        if res is None:
            if hs["provider"] == "claude":
                fb_cands = fallback_candidates(cfg, "claude")
                cd = provider_paused_info("claude") if fb_cands else None
                healthy_fb = [p for p in fb_cands if not provider_paused_info(p)]

                def _run_claude_fallback(fb_prov, reason):
                    if gate is not None:
                        gate.reset_buffered()
                    run_state.clear()
                    if on_progress is not None:
                        lbl = provider_spec(fb_prov)["short_label"]
                        on_progress(f"Claude unavailable · using {lbl}…")
                    fb_res = _harness_run_tool_loop(
                        cfg, user_prompt, stop=stop, on_progress=on_progress,
                        on_delta=delta_cb, confirmed=confirmed, heard=heard,
                        provider=fb_prov, model=None,
                    )
                    if isinstance(fb_res, dict):
                        fb_res.setdefault("provider", fb_prov)
                        fb_res["fallback_from"] = "claude"
                        if reason:
                            fb_res["fallback_reason"] = str(reason)[:200]
                    return fb_res

                if cd and healthy_fb:
                    res = _run_claude_fallback(healthy_fb[0], str(cd.get("reason") or ""))
                else:
                    try:
                        res = _harness_run_claude(cfg, user_prompt, resume_id=resume_id, stop=stop,
                                                  on_progress=on_progress, on_delta=delta_cb,
                                                  on_tool_reset=tool_reset_cb, state_out=run_state, heard=heard)
                        clear_provider_cooldown("claude")
                    except RuntimeError as claude_err:
                        p_mod = _providers()
                        non_session_err = p_mod.is_rate_limit_error(claude_err) or p_mod.is_auth_error(claude_err)
                        if resume_id and not non_session_err:
                            # Saved session may have been purged or belong to another dir: roll over with Tier 1 state.
                            _harness_clear_session(sync_memory=False)
                            if mem_on and eff_slot_id:
                                memory_clear_slot_session(eff_slot_id)
                            rolled_over = True
                            prev_turns = 0
                            retry_ctx = memory_harness_context(cfg, active_slot) if (mem_on and active_slot) else ""
                            retry_prompt = _harness_user_prompt(
                                task, heard=heard, window=window, history=history,
                                confirmed=confirmed, working_state=retry_ctx,
                            )
                            if gate is not None:
                                gate.reset_buffered()
                            run_state.clear()
                            try:
                                res = _harness_run_claude(cfg, retry_prompt, resume_id="", stop=stop,
                                                          on_progress=on_progress, on_delta=delta_cb,
                                                          on_tool_reset=tool_reset_cb, state_out=run_state, heard=heard)
                                clear_provider_cooldown("claude")
                            except RuntimeError as retry_err:
                                record_provider_cooldown("claude", str(retry_err))
                                next_fb = healthy_fb[0] if healthy_fb else (fb_cands[0] if fb_cands else "")
                                if next_fb and not run_state.get("tools"):
                                    res = _run_claude_fallback(next_fb, str(retry_err))
                                else:
                                    raise
                        else:
                            record_provider_cooldown("claude", str(claude_err))
                            next_fb = healthy_fb[0] if healthy_fb else (fb_cands[0] if fb_cands else "")
                            if next_fb and not run_state.get("tools"):
                                res = _run_claude_fallback(next_fb, str(claude_err))
                            else:
                                raise
            else:
                res = _harness_run_openai(cfg, user_prompt, stop=stop, on_progress=on_progress,
                                          on_delta=delta_cb, confirmed=confirmed, heard=heard)
    except TalkedOn:
        sid = str(run_state.get("session_id") or "")
        t3_tid = str(run_state.get("t3_thread_id") or "")
        t3_lnk = str(run_state.get("t3_link") or "")
        if mem_on:
            memory_update_slot(
                cfg,
                slot_id=eff_slot_id,
                goal=(active_slot or {}).get("goal") or heard or task,
                task=task,
                cwd=hs["cwd"],
                provider="t3" if t3_tid else hs["provider"],
                session_id=sid if hs["session_ttl_s"] > 0 else "",
                session_rolled=rolled_over,
                t3_thread_id=t3_tid if hs["session_ttl_s"] > 0 else "",
                t3_link=t3_lnk,
                files_touched=run_state.get("files") or [],
                tools=run_state.get("tools") or [],
                interrupted=True,
            )
        if save_session and (sid or t3_tid) and hs["session_ttl_s"] > 0:
            _harness_save_session(
                sid, hs["cwd"], prev_turns=0 if rolled_over else prev_turns,
                sync_memory=False, t3_thread_id=t3_tid, t3_link=t3_lnk,
            )
        _harness_log_append({
            "ok": False, "interrupted": True, "task": task, "heard": heard,
            **({"backend": "t3", "t3_thread_id": t3_tid} if t3_tid else {}),
            **({"tools": run_state["tools"]} if run_state.get("tools") else {}),
            **({"session_id": sid} if sid else {}),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        })
        raise
    except Problem:
        raise
    except Exception as e:
        sid = str(run_state.get("session_id") or "")
        t3_tid = str(run_state.get("t3_thread_id") or "")
        t3_lnk = str(run_state.get("t3_link") or "")
        is_to = isinstance(e, TimeoutError)
        if mem_on:
            memory_update_slot(
                cfg,
                slot_id=eff_slot_id,
                goal=(active_slot or {}).get("goal") or heard or task,
                task=task,
                cwd=hs["cwd"],
                provider="t3" if t3_tid else hs["provider"],
                session_id=sid if (is_to and hs["session_ttl_s"] > 0) else "",
                session_rolled=rolled_over,
                t3_thread_id=t3_tid if (is_to and hs["session_ttl_s"] > 0) else "",
                t3_link=t3_lnk,
                files_touched=run_state.get("files") or [],
                tools=run_state.get("tools") or [],
                timed_out=is_to,
                error=str(e)[:180],
            )
        if is_to and save_session and (sid or t3_tid) and hs["session_ttl_s"] > 0:
            _harness_save_session(
                sid, hs["cwd"], prev_turns=0 if rolled_over else prev_turns,
                sync_memory=False, t3_thread_id=t3_tid, t3_link=t3_lnk,
            )
        _harness_log_append({
            "ok": False, "task": task, "heard": heard,
            "error": f"{type(e).__name__}: {e}"[:240],
            **({"backend": "t3", "t3_thread_id": t3_tid} if t3_tid else {}),
            **({"tools": run_state["tools"]} if run_state.get("tools") else {}),
            **({"session_id": sid} if sid else {}),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        })
        msg = str(e)
        raise Problem(msg if msg.startswith("Voice harness ") else f"Voice harness failed: {msg}") from None

    # Safety net: if a task visibly opened/closed/focused a window and the model
    # only replied with a generic ack like "Done.", dismiss silently anyway.
    if (not res.get("silent") and res.get("tools") and _is_bare_ack_reply(res.get("answer"))
            and _visible_window_changed(win_before, _window_snapshot())):
        res = {**res, "answer": "", "silent": True}
    elif not res.get("silent") and gate is not None:
        gate.flush()

    res_t3_tid = str(res.get("t3_thread_id") or "")
    res_t3_link = str(res.get("t3_link") or "")
    res_backend = str(res.get("backend") or ("t3" if res_t3_tid else "local"))
    if t3_fallback_reason and "t3_fallback_reason" not in res:
        res = {**res, "t3_fallback_reason": t3_fallback_reason}

    updated_slot = None
    if mem_on:
        updated_slot = memory_update_slot(
            cfg,
            slot_id=eff_slot_id,
            goal=(active_slot or {}).get("goal") or heard or task,
            task=task,
            cwd=hs["cwd"],
            provider="t3" if res_t3_tid else hs["provider"],
            session_id=res.get("session_id") if hs["session_ttl_s"] > 0 else "",
            session_rolled=rolled_over,
            t3_thread_id=res_t3_tid if hs["session_ttl_s"] > 0 else "",
            t3_link=res_t3_link,
            files_touched=res.get("files") or [],
            tools=res.get("tools") or [],
            last_answer=res.get("answer") or "",
            state_hint=res.get("state_hint"),
            hit_max_steps=bool(res.get("hit_max_steps")),
        )
        if updated_slot:
            res = {**res, "slot_id": updated_slot["id"]}

    if save_session and hs["session_ttl_s"] > 0:
        if updated_slot and updated_slot.get("status") == "done":
            _harness_clear_session(sync_memory=False)
        elif res.get("session_id") or res_t3_tid:
            _harness_save_session(
                res.get("session_id") or "", hs["cwd"],
                prev_turns=0 if rolled_over else prev_turns,
                sync_memory=False,
                t3_thread_id=res_t3_tid,
                t3_link=res_t3_link,
            )
    _harness_log_append({
        "ok": True,
        "backend": res_backend,
        "task": task,
        "heard": heard,
        "answer": res.get("answer", ""),
        **({"silent": True} if res.get("silent") else {}),
        "tools": res.get("tools", []),
        "session_id": res.get("session_id", ""),
        **({"t3_thread_id": res_t3_tid} if res_t3_tid else {}),
        **({"t3_link": res_t3_link} if res_t3_link else {}),
        **({"t3_fallback_reason": t3_fallback_reason} if t3_fallback_reason else {}),
        **({"slot_id": updated_slot["id"]} if updated_slot else {}),
        "duration_ms": int((time.monotonic() - t0) * 1000),
    })
    return res


_HARNESS_RUN_ORIG = harness_run
_WINDOW_SNAPSHOT_ORIG = _window_snapshot


def cmd_harness(cfg, argv):
    """fogg harness status | permissions [ask|permissionless|status] | reset | run [-n] [--new] TASK... | log [N]"""
    import json
    what = argv[0] if argv else "status"
    rest = argv[1:]
    if what == "status":
        hs = harness_settings(cfg)
        ts = t3_settings(cfg)
        saved = _harness_load_session(cfg)
        mode_desc = (
            f"{hs['permission_mode']} (bypassPermissions requires harness.allow_bypass_permissions = true)"
            if hs.get("bypass_blocked")
            else hs["permission_mode"]
        )
        print(f"Voice harness: {'on' if hs['enabled'] else 'off'} "
              f"(provider={hs['provider']}, model={hs['model']}, mode={mode_desc}, cwd={hs['cwd']})")
        if ts["connected"]:
            fb = "local fallback on" if ts["fallback_to_local"] else "no local fallback"
            print(f"Task backend: T3 Code ({ts['project_title']} · {ts['project'] or t3_default_workspace()}, {fb})")
        else:
            print("Task backend: local harness (connect T3 Code via `fogg t3 connect`)")
        idle_s, hard_s = _harness_claude_timeouts(hs["timeout_s"])
        timeout_desc = (
            f"{int(hs['timeout_s'])}s (idle {int(idle_s)}s / active max {int(hard_s)}s)"
            if hs["provider"] == "claude" and hard_s > hs["timeout_s"]
            else f"{int(hs['timeout_s'])}s"
        )
        print(f"Tools: {hs['tools']}  |  confirm_destructive={hs['confirm_destructive']}  |  timeout={timeout_desc}")
        if saved.get("t3_thread_id"):
            print(f"Active T3 thread: {saved['t3_thread_id']}"
                  + (f" ({saved['t3_link']})" if saved.get("t3_link") else ""))
        elif saved.get("session_id"):
            print(f"Active session: {saved['session_id']} (turns={saved.get('turns', 1)}, updated={saved.get('updated_str', '-')})")
        else:
            print("Active session: none")
        return 0
    if what in ("permissions", "permission"):
        arg = (rest[0] if rest else "status").strip().lower()
        if arg in ("status", "show", ""):
            hs = harness_settings(cfg)
            label = "permissionless (bypassPermissions)" if hs["permissionless"] else f"ask ({hs['permission_mode']})"
            print(f"Command permissions: {label}")
            return 0
        if arg in ("ask", "manual", "prompt", "on", "true", "safe"):
            set_harness_ask_permissions(True)
            print("Command permissions: ask (manual — prompts before running commands)")
            return 0
        if arg in ("permissionless", "bypass", "bypasspermissions", "off", "false", "auto-allow"):
            set_harness_ask_permissions(False)
            print("Command permissions: permissionless (bypassPermissions — commands run without approval prompts)")
            return 0
        print("Usage: fogg harness permissions [ask | permissionless | status]", file=sys.stderr)
        return 1
    if what == "reset":
        _harness_clear_session()
        print("Cleared saved voice harness session.")
        return 0
    if what == "log":
        n = int(rest[0]) if rest and rest[0].isdigit() else 15
        try:
            with open(harness_log_path(), encoding="utf-8") as f:
                lines = f.readlines()[-n:]
        except OSError:
            print("No voice harness runs yet.")
            return 0
        for raw in lines:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            status = "OK" if e.get("ok") else f"ERR ({e.get('error', '')})"
            tools = f" [{len(e.get('tools') or [])} tools]" if e.get("tools") else ""
            print(f"{e.get('time')}  {status}{tools} ({e.get('duration_ms', '-')} ms)\n"
                  f"    task: {e.get('task')}\n"
                  + (f"    said: {e.get('answer')}\n" if e.get("answer") else ""))
        return 0
    if what == "run":
        dry, new_sess, words = False, False, []
        for a in rest:
            if not words and a in ("-n", "--dry-run"):
                dry = True
            elif not words and a == "--new":
                new_sess = True
            else:
                words.append(a)
        task = " ".join(words).strip()
        if not task:
            print("Usage: fogg harness run [-n] [--new] TASK...", file=sys.stderr)
            return 1
        if dry:
            hs = harness_settings(cfg)
            print(f"Would run voice harness ({hs['provider']}/{hs['model']}, mode={hs['permission_mode']}): {task}")
            return 0
        res = harness_run(cfg, task=task, heard=task, window=focused_window(), new_session=new_sess,
                          on_progress=lambda s: print(f"  [harness] {s}", file=sys.stderr, flush=True))
        if res.get("answer"):
            print(res["answer"])
        return 0
    print("Usage: fogg harness status|permissions|reset|run|log", file=sys.stderr)
    return 1


def _tray_unit_path():
    return _unit_path(TRAY_UNIT)


def cmd_tray(argv):
    """fogg tray [run | start | stop | restart | status | icon [monochrome|color|toggle|status]]"""
    what = argv[0] if argv else "run"
    if what == "run":
        tray_script = os.path.join(HERE, "ui", "tray.py")
        if not os.path.isfile(tray_script):
            raise Problem(f"Tray script missing: {tray_script}")
        os.execv(sys.executable, [sys.executable, tray_script, *argv[1:]])
    if what == "icon":
        cfg = load_config()
        res = tray_icon_run(cfg, style=(argv[1] if len(argv) > 1 else "status"))
        print(res.get("answer") or "")
        return 0
    if what in ("start", "restart"):
        _install_and_start_unit(
            TRAY_UNIT, _tray_unit_path(), "Fogg tray: persistent top-bar icon and menu",
            f"{fogg_executable()} tray run", restart=(what == "restart"), err_label="tray service",
        )
        print(f"Tray service {'started' if what == 'start' else 'restarted'} ({TRAY_UNIT}).")
        return 0
    if what == "stop":
        _systemctl("disable", "--now", TRAY_UNIT)
        print("Tray service stopped.")
        return 0
    if what == "status":
        print(f"Tray: {_systemctl('is-active', TRAY_UNIT).stdout.strip() or 'inactive'} "
              f"({_systemctl('is-enabled', TRAY_UNIT).stdout.strip() or 'disabled'})")
        return 0
    print("Usage: fogg tray [run|start|stop|restart|status|icon [monochrome|color|toggle|status]]", file=sys.stderr)
    return 1


def cmd_settings(argv):
    """fogg settings [--page NAME]: open the graphical fogg settings window."""
    settings_script = os.path.join(HERE, "ui", "settings.py")
    if not os.path.isfile(settings_script):
        raise Problem(f"Settings UI missing: {settings_script}")
    os.execv(sys.executable, [sys.executable, settings_script, *argv])


def _resolve_metadata_script(argv, *, cwd=None, here=None, configured_repo=""):
    """Locate bin/metadata for `fogg metadata` across --repo, cwd git root, HERE, or ~/Work/fogg."""
    import subprocess

    cur_dir = os.path.realpath(cwd or os.getcwd())
    here_dir = os.path.realpath(here or HERE)
    explicit_repo = ""
    for i, tok in enumerate(argv):
        if tok == "--repo" and i + 1 < len(argv):
            explicit_repo = os.path.expanduser(argv[i + 1])
            break
        if tok.startswith("--repo="):
            explicit_repo = os.path.expanduser(tok.split("=", 1)[1])
            break

    candidates = []
    if explicit_repo:
        candidates.append(os.path.realpath(explicit_repo))

    # Prefer the git worktree of the caller's current directory when inside a Fogg checkout.
    try:
        r = subprocess.run(
            ["git", "-C", cur_dir, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=2.0,
        )
        if r.returncode == 0 and r.stdout.strip():
            candidates.append(os.path.realpath(r.stdout.strip()))
    except (OSError, subprocess.TimeoutExpired):
        pass

    candidates.append(here_dir)

    dev_repo = _resolve_dev_repo(configured_repo)
    if dev_repo:
        candidates.append(os.path.realpath(dev_repo))

    seen = set()
    for root in candidates:
        if not root or root in seen:
            continue
        seen.add(root)
        script = os.path.join(root, "bin", "metadata")
        if os.path.isfile(script):
            return script
    return ""


def cmd_metadata(argv):
    """fogg metadata [--page NAME] [--repo PATH]: open the Fogg plugin & release metadata editor."""
    configured_repo = ""
    try:
        cfg = load_config(include_routes=False)
        si = cfg.get("self_improve") if isinstance(cfg, dict) else None
        if isinstance(si, dict):
            configured_repo = str(si.get("repo") or "").strip()
    except Exception:
        pass
    script = _resolve_metadata_script(argv, configured_repo=configured_repo)
    if not script:
        print(
            "Plugin metadata editor requires a local Fogg git checkout with bin/metadata "
            "(not found in current directory or ~/Work/fogg).",
            file=sys.stderr,
        )
        return 1
    os.execv(sys.executable, [sys.executable, script, *argv])


def onboarding_state_path():
    return os.path.join(STATE_DIR, "onboarding.json")


def onboarding_completed():
    data = _read_json(onboarding_state_path(), default={})
    return bool(isinstance(data, dict) and data.get("completed"))


def mark_onboarding_completed(summary=None):
    payload = {"completed": True, "completed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "version": 1}
    if isinstance(summary, dict):
        payload.update(summary)
    _write_json_atomic(onboarding_state_path(), payload, indent=2)
    return payload


def reset_onboarding():
    try:
        os.unlink(onboarding_state_path())
    except OSError:
        pass


def claude_auth_status(cfg, *, timeout=3.0):
    """Check whether the configured Claude CLI is installed and authenticated."""
    import json
    import shutil
    import subprocess
    cmd = claude_command(cfg)[0]
    exe = shutil.which(os.path.expanduser(cmd))
    if not exe:
        return {"installed": False, "logged_in": False, "auth_method": "", "error": "CLI not installed"}
    try:
        r = subprocess.run(
            [exe, "auth", "status", "--json"],
            capture_output=True, text=True, timeout=timeout,
        )
        raw = (r.stdout or "").strip()
        if raw:
            data = json.loads(raw)
            if isinstance(data, dict) and "loggedIn" in data:
                return {
                    "installed": True,
                    "logged_in": bool(data.get("loggedIn")),
                    "auth_method": str(data.get("authMethod") or ""),
                    "error": "",
                }
        if r.returncode == 0 and raw:
            return {"installed": True, "logged_in": True, "auth_method": "", "error": ""}
        err_lines = [ln.strip() for ln in (r.stderr or r.stdout or "").splitlines() if ln.strip()]
        return {
            "installed": True,
            "logged_in": False,
            "auth_method": "",
            "error": (err_lines[-1][:140] if err_lines else "Not signed in"),
        }
    except Exception as e:
        # Conservative fallback: treat credentials file presence as signed in if CLI check failed unexpectedly.
        cred_path = os.path.expanduser("~/.claude/.credentials.json")
        if os.path.isfile(cred_path) and os.path.getsize(cred_path) > 2:
            return {"installed": True, "logged_in": True, "auth_method": "credentials", "error": ""}
        return {"installed": True, "logged_in": False, "auth_method": "", "error": str(e)[:140]}


def claude_login(cfg):
    """Launch `claude auth login` in the current TTY or a floating interactive terminal."""
    import shlex
    import shutil
    import subprocess
    cmd = claude_command(cfg)[0]
    exe = shutil.which(os.path.expanduser(cmd))
    if not exe:
        raise Problem(f"Claude CLI not found ({cmd})")
    login_cmd = f"{shlex.quote(exe)} auth login"
    if sys.stdin and sys.stdin.isatty():
        r = subprocess.run([exe, "auth", "login"])
        if r.returncode != 0:
            raise Problem(f"Claude sign-in failed (exit {r.returncode})")
    else:
        rc = _run_in_terminal(login_cmd, title="Sign in to Claude")
        if rc != 0:
            raise Problem(f"Claude sign-in was cancelled or failed (exit {rc})")
    st = claude_auth_status(cfg)
    if not st["logged_in"]:
        raise Problem("Claude is still not signed in")
    print("Signed in to Claude ✓", flush=True)
    return 0


def cli_provider_auth_status(cfg, provider, *, timeout=3.0):
    """Check whether a subscription CLI provider (`claude`, `codex`, `opencode`, `antigravity`) is ready."""
    import shutil
    import subprocess
    prov = normalize_provider(provider)
    if prov == "claude":
        return claude_auth_status(cfg, timeout=timeout)
    ps = provider_settings(cfg, prov)
    cmd = (ps.get("command") or [prov])[0]
    exe = shutil.which(os.path.expanduser(cmd))
    if not exe:
        return {"installed": False, "logged_in": False, "auth_method": "", "error": "CLI not installed"}
    if prov == "codex":
        try:
            r = subprocess.run([exe, "login", "status"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout)
            combined = ((r.stdout or "") + " " + (r.stderr or "")).strip()
            low = combined.lower()
            if r.returncode == 0 and "not logged in" not in low:
                return {"installed": True, "logged_in": True, "auth_method": "codex login", "error": ""}
            return {"installed": True, "logged_in": False, "auth_method": "", "error": combined[:140] or "Not signed in"}
        except Exception as e:
            return {"installed": True, "logged_in": False, "auth_method": "", "error": str(e)[:140]}
    if prov == "antigravity":
        try:
            r = subprocess.run([exe, "models"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=max(timeout, 4.0),
                               env=_providers().SubprocessCLIAdapter._clean_agy_env())
            combined = ((r.stdout or "") + " " + (r.stderr or "")).strip()
            low = combined.lower()
            if r.returncode == 0 and "please sign in" not in low and "authentication required" not in low:
                return {"installed": True, "logged_in": True, "auth_method": "agy account", "error": ""}
            return {"installed": True, "logged_in": False, "auth_method": "", "error": combined[:140] or "Not signed in"}
        except Exception as e:
            return {"installed": True, "logged_in": False, "auth_method": "", "error": str(e)[:140]}
    if prov == "opencode":
        return {"installed": True, "logged_in": True, "auth_method": "opencode CLI", "error": ""}
    return {"installed": False, "logged_in": False, "auth_method": "", "error": "Unsupported CLI provider"}


def cli_provider_login(cfg, provider=None):
    """Launch interactive sign-in for a CLI provider (`claude`, `codex`, `opencode`, `antigravity`)."""
    import shlex
    import shutil
    import subprocess
    prov = normalize_provider(provider) if provider else provider_of(cfg)
    if prov == "claude":
        return claude_login(cfg)
    spec = provider_spec(prov)
    if not spec.get("is_cli"):
        raise Problem(f"{spec['label']} uses an API key; run `fogg model key set {prov}` instead.")
    ps = provider_settings(cfg, prov)
    cmd = (ps.get("command") or [prov])[0]
    exe = shutil.which(os.path.expanduser(cmd))
    if not exe:
        raise Problem(f"{spec['label']} not found ({cmd})")
    sub_args = {"codex": ["login"], "opencode": ["auth", "login"], "antigravity": []}.get(prov, [])
    argv = [exe] + sub_args
    cmd_str = " ".join(shlex.quote(a) for a in argv)
    if sys.stdin and sys.stdin.isatty():
        r = subprocess.run(argv)
        if r.returncode != 0:
            raise Problem(f"{spec['label']} sign-in failed (exit {r.returncode})")
    else:
        rc = _run_in_terminal(cmd_str, title=f"Sign in to {spec['short_label']}")
        if rc != 0:
            raise Problem(f"{spec['label']} sign-in was cancelled or failed (exit {rc})")
    st = cli_provider_auth_status(cfg, prov)
    if not st["logged_in"]:
        raise Problem(f"{spec['label']} is still not signed in")
    print(f"Signed in to {spec['short_label']} ✓", flush=True)
    return 0


def system_readiness(cfg):
    """Collect a structured readiness snapshot for onboarding & diagnostics."""
    import shutil
    ss, vs, sp, vb, sf = (
        subtitles_settings(cfg), voice_settings(cfg), speech_settings(cfg),
        vocabulary_settings(cfg), safety_settings(cfg),
    )
    stt_ep = subtitles_endpoint(cfg)
    voice_info = voice_health(cfg, timeout=1.0) if vs["url"] else None
    eff_backend = _effective_stt_backend(ss)
    vram_mb = 0 if ss["backend"] == "transducer" else detect_gpu_vram_mb()
    rec_model, rec_mb = (
        recommended_stt_model(gpu=False, vram_mb=0, ggml_gpu=False)
        if ss["backend"] == "transducer"
        else recommended_stt_model(gpu=ss["gpu"], vram_mb=vram_mb)
    )
    c_auth = claude_auth_status(cfg)
    return {
        "config_path": user_config_path(create=False),
        "onboarding_completed": onboarding_completed(),
        "wtype": bool(shutil.which("wtype")),
        "grim": bool(shutil.which("grim")),
        "whisper_server": bool(shutil.which("whisper-server")),
        "whisper_model_exists": os.path.exists(ss["model"]),
        "whisper_model_name": os.path.basename(ss["model"]),
        "whisper_model_recommended": rec_model,
        "whisper_model_mb": rec_mb,
        "stt_gpu_vram_mb": vram_mb,
        "stt_backend": ss["backend"],
        "stt_effective_backend": eff_backend,
        "transducer_installed": stt_transducer_installed(),
        "transducer_model_exists": _is_valid_transducer_dir(ss["transducer_model"]),
        "transducer_model_name": os.path.basename(ss["transducer_model"]),
        "transducer_want_final": _transducer_wants_final(ss),
        "transducer_final_model_exists": _is_valid_transducer_dir(ss["transducer_final_model"]),
        "transducer_final_model_name": os.path.basename(ss["transducer_final_model"]) if ss["transducer_final_model"] else "",
        "overlay": overlay_send({"state": "ping"}),
        "tray_active": _svc_active(TRAY_UNIT),
        "wake_active": _svc_active(WAKE_UNIT),
        "stt_ready": bool(stt_ep),
        "stt_url": stt_ep or ss["url"],
        "voice_ready": bool(voice_info and voice_info.get("ready")),
        "voice_runtime_installed": voice_runtime_installed(cfg),
        "voice_backend": (voice_info or {}).get("backend") or vs["backend"],
        "aec_available": aec_device() == AEC_SOURCE,
        "provider": provider_of(cfg),
        "model": provider_default_model(cfg),
        "model_label": model_client(cfg).describe(),
        "model_key_status": provider_key_status(cfg, provider_of(cfg)),
        "claude_installed": c_auth["installed"],
        "claude_logged_in": c_auth["logged_in"],
        "claude_auth_method": c_auth["auth_method"],
        "stream_stt": sp["stream"],
        "stream_replies": sp["stream_replies"],
        "vocab_words": len(vb["words"]),
        "vocab_replacements": len(vb["replacements"]),
        "vocab_apps": len(_vocab_app_names(cfg, limit=100)) if vb["include_apps"] else 0,
        "confirm_destructive": sf["confirm_destructive"],
        "music_player": music_player_of(cfg),
        "t3_code": t3_code_status(cfg),
    }


def run_onboarding_cli(cfg, input_fn=input, output_fn=print):
    """Minimal interactive terminal fallback for first-run setup when GUI is unavailable or --cli is passed."""
    def ask(prompt, default=""):
        suffix = f" [{default}]" if default != "" else ""
        try:
            ans = input_fn(f"{prompt}{suffix}: ").strip()
        except EOFError:
            ans = ""
        return ans if ans else default

    output_fn("\n=== Set up Fogg ===\n")
    updates = {}
    cur_prov = provider_of(cfg)
    prov_choices = " / ".join(_providers().PROVIDER_ORDER)
    raw_prov = ask(f"Model provider ({prov_choices})", cur_prov).lower()
    prov = normalize_provider(raw_prov, default=cur_prov)
    updates[("model", "provider")] = prov
    updates.update(harness_provider_switch_updates(cfg, prov))
    spec = provider_spec(prov)
    if prov == "claude":
        cur_m = str(get_setting(cfg, "model.claude", "model", "opus"))
        updates[("model.claude", "model")] = ask("Claude model (opus / sonnet / haiku)", cur_m)
    elif spec.get("is_cli"):
        ps = provider_settings(cfg, prov)
        updates[(f"model.{prov}", "model")] = ask(f"{spec['label']} model", ps["model"])
    else:
        ps = provider_settings(cfg, prov)
        if prov in ("openai", "local"):
            updates[(f"model.{prov}", "endpoint")] = ask(f"{spec['label']} endpoint URL", ps["endpoint"])
        updates[(f"model.{prov}", "model")] = ask(f"{spec['label']} model", ps["model"])
        ks = provider_key_status(cfg, prov)
        if spec["needs_api_key"] or prov == "local":
            hint = f"keep existing ({ks['source']})" if ks["configured"] else ("optional" if not spec["needs_api_key"] else f"or set {ks['env_var']}")
            new_key = ask(f"{spec['label']} API key ({hint})", "")
            if new_key:
                set_provider_api_key(prov, new_key)

    update_config(updates)
    mark_onboarding_completed({"mode": "cli"})
    output_fn(f"\nSaved to {user_config_path(create=False)}.")
    output_fn("Hold your talk key and talk to Fogg to customize live:")
    output_fn('  "speak faster" / "use Michael\'s voice"')
    output_fn('  "use Sonnet" / "use Spotify for music" / "turn on the wake word"')
    output_fn("Run `fogg check` to verify services or `fogg settings` anytime.")
    return 0


def _onboarding_wizard_mod():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from ui import onboarding_wizard as mod
    return mod


def setup_wizard_ipc():
    return _onboarding_wizard_mod().WizardIPC(RUN)


def _active_orb_tour_state():
    """Return live orb-tour state dict from setup_wizard.json, or None when inactive."""
    if not os.path.exists(os.path.join(RUN, "setup_wizard.json")):
        return None
    try:
        ipc = setup_wizard_ipc()
        if not ipc.is_alive():
            return None
        st = ipc.read_state()
        if isinstance(st, dict) and str(st.get("mode") or "") == "orb_tour":
            return st
    except Exception:
        pass
    return None


def active_orb_tour_context():
    """Live orb-tour context block injected into the router prompt while the tour is running."""
    st = _active_orb_tour_state()
    if not st:
        return ""
    step = str(st.get("step") or "").strip().lower()
    title = str(st.get("title") or "").strip()
    idx = int(st.get("index") or 1)
    total = int(st.get("total") or 1)
    prompt = str(st.get("prompt") or "").strip()[:240]
    talk_key = str(st.get("talk_key") or "Right Alt").strip()
    dictate_key = str(st.get("dictate_key") or "Left Alt").strip()
    done_set = {str(x).strip().lower() for x in (st.get("done") or []) if str(x).strip()}
    skip_set = {str(x).strip().lower() for x in (st.get("skipped") or []) if str(x).strip()}

    hdr = f"Active orb setup tour (step {idx}/{total}, id={step})" + (f" · {title}" if title else "")
    lines = [f"{hdr}: {prompt}" if prompt else f"{hdr}."]

    raw_steps = st.get("steps")
    if isinstance(raw_steps, list) and raw_steps:
        roadmap = []
        for i, item in enumerate(raw_steps, 1):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip().lower()
            stitle = str(item.get("title") or sid).strip()
            tag = "[current] " if sid == step else ("[done] " if sid in done_set else ("[skipped] " if sid in skip_set else ""))
            roadmap.append(f"{tag}{i}. {stitle}")
        if roadmap:
            lines.append(f"Onboarding steps ({talk_key} to talk, {dictate_key} to dictate): " + " -> ".join(roadmap) + ".")

    lines.append(
        "Mission #1 during setup: guide the user through all onboarding steps at the user's pace. "
        "If the user steers off-topic, chats, or asks side questions, respond naturally and concisely "
        "(or run the route they asked for), then add a brief, friendly nudge back toward the current step — "
        "overriding the usual no-follow-up rule only for that gentle steer back. "
        "Never rush them, never ask unrelated follow-ups that pull further off-topic, and keep guiding until all steps finish or they ask to stop."
    )
    if step == "voice_tune":
        lines.append(
            "Tour routing: on voice_tune, requests about Fogg's speaking speed, pace, pauses, or voice "
            "(including speech mishearings like 'speaks lower'/'speak lower' for 'speak slower') go to `voice`, "
            "not `volume`; running any other command via the talk key also completes step 1 (so do not nudge back "
            "to step 1 after executing a command); approving the voice or asking to continue/proceed/next goes to "
            "`setup_wizard(command='skip')` (alone, since the orb immediately speaks the next step); asking where "
            "we were/to repeat goes to `setup_wizard(command='repeat')`; asking to end setup goes to `setup_wizard(command='close')`."
        )
    else:
        lines.append(
            "Tour routing: asking to skip/continue/move on goes to `setup_wizard(command='skip')` "
            "(alone, since the orb immediately speaks the next step); asking where we were/to repeat/get back to setup "
            "goes to `setup_wizard(command='repeat')`; asking to end setup goes to `setup_wizard(command='close')`."
        )
    return "\n".join(lines) + "\n"


def active_orb_tour_stt_terms():
    """Extra Whisper hint terms while active orb-tour steps expect specific command phrasing."""
    st = _active_orb_tour_state()
    if not st:
        return []
    step = str(st.get("step") or "").strip().lower()
    if step == "voice_tune":
        return ["speak slower", "speak faster", "longer pauses", "shorter pauses", "sounds good"]
    if step == "customize":
        return ["enable talkback", "talkback"]
    return []


def _is_live_orb_tour_nav(done):
    """True when `done` only sent a live orb-tour navigation command (skip/repeat/recheck)."""
    if not done:
        return False
    for d in done:
        if not isinstance(d, dict) or d.get("route") != "setup_wizard":
            return False
        cmd = str((d.get("args") or {}).get("command") or "").strip().lower()
        if cmd not in ("skip", "next", "repeat", "open", "recheck"):
            return False
    return _active_orb_tour_state() is not None


def _match_live_wizard_fast_path(cfg, heard, window=None):
    """If the orb tour or Setup window is alive, fast-match explicit tour/setup commands."""
    if not os.path.exists(os.path.join(RUN, "setup_wizard.json")):
        return None
    try:
        ipc = setup_wizard_ipc()
        if not ipc.is_alive():
            return None
        st = ipc.read_state() or {}
        tour_active = str(st.get("mode") or "") == "orb_tour"
        tour_step = str(st.get("step") or "").strip().lower() if tour_active else ""
        wake_words = cfg.get("wake", {}).get("words", ["fogg", "fog"])
        cls = str((window or {}).get("class") or "").strip().lower()
        wizard_focused = (cls == "dev.fogg.setup") if window else True
        return _onboarding_wizard_mod().match_wizard_command(
            heard,
            wake_words,
            wizard_focused=wizard_focused,
            tour_active=tour_active,
            tour_step=tour_step,
        )
    except Exception:
        return None


def _match_live_tour_voice_tune(cfg, heard):
    """If the orb tour is on `voice_tune`, fast-match pace/pause tweaks directly to the `voice` route."""
    try:
        st = _active_orb_tour_state()
        if not st or str(st.get("step") or "").strip().lower() != "voice_tune":
            return None
        wake_words = cfg.get("wake", {}).get("words", ["fogg", "fog"])
        return _onboarding_wizard_mod().match_tour_voice_tune(heard, wake_words)
    except Exception:
        return None


def setup_wizard_run(cfg, command="", target="", dry=False, source="voice", window=None):
    """Launch or control Fogg's interactive orb setup tour (or Setup window)."""
    cmd = str(command or "open").strip().lower()
    if cmd == "finish":
        cmd = "close"
    tgt = str(target or "").strip()
    ipc = setup_wizard_ipc()
    alive = ipc.is_alive()

    if not alive:
        if cmd == "open":
            argv = [fogg_executable(), "setup"]
            if dry:
                return _act("Would open Fogg Setup")
            spawn(argv)
            return _act("Fogg Setup")
        return _ans("Fogg Setup isn't open. Say 'open setup'.")

    if dry:
        return _act(f"Would send '{cmd}' to Fogg Setup")
    ipc.append_command(cmd, tgt, source=source)
    return _act(f"Fogg Setup · {cmd}")


def ensure_plugin_integration(*, here=None, home=None, plugins_root=None, system_bin="/usr/bin/fogg"):
    """When running from an Omarchy plugin checkout (~/.config/omarchy/plugins/...),
    idempotently ensure ~/.local/bin/fogg, default config.toml, and .desktop entries exist
    so `fogg` works on PATH immediately after `omarchy plugin add ... --enable`."""
    if IS_DEV_SANDBOX and here is None:
        return False
    if system_bin and os.path.isfile(system_bin):
        return False
    cur = os.path.realpath(here or HERE)
    user_home = os.path.expanduser(home or "~")
    proot = os.path.realpath(plugins_root or os.path.join(user_home, ".config", "omarchy", "plugins"))
    if not (cur == proot or cur.startswith(proot + os.sep)):
        return False
    fogg_src = os.path.join(cur, "fogg")
    if not os.path.isfile(fogg_src):
        return False

    changed = False
    local_bin = os.path.join(user_home, ".local", "bin")
    bin_link = os.path.join(local_bin, "fogg")
    try:
        need_link = (not os.path.lexists(bin_link)) or (
            os.path.islink(bin_link) and os.path.realpath(bin_link) != fogg_src
        )
        if need_link:
            os.makedirs(local_bin, exist_ok=True)
            tmp_link = f"{bin_link}.tmp.{os.getpid()}"
            try:
                os.unlink(tmp_link)
            except OSError:
                pass
            os.symlink(fogg_src, tmp_link)
            os.replace(tmp_link, bin_link)
            changed = True
    except OSError:
        pass

    cfg_dst = os.path.join(user_home, ".config", "fogg", "config.toml")
    cfg_src = os.path.join(cur, "config.toml")
    try:
        if not os.path.exists(cfg_dst) and os.path.isfile(cfg_src):
            import shutil
            os.makedirs(os.path.dirname(cfg_dst), exist_ok=True)
            shutil.copy2(cfg_src, cfg_dst)
            changed = True
    except OSError:
        pass

    apps_dir = os.path.join(user_home, ".local", "share", "applications")
    desktop_entries = (
        (
            "fogg-settings.desktop",
            "[Desktop Entry]\nType=Application\nName=Fogg Settings\n"
            "GenericName=Voice Layer Settings\n"
            "Comment=Configure Fogg voice, streaming STT, custom vocabulary, and safety\n"
            f"Exec={bin_link} settings\nIcon=audio-input-microphone\n"
            "Categories=Settings;AudioVideo;\nTerminal=false\nStartupWMClass=dev.fogg.Settings\n",
        ),
        (
            "fogg-tutorial.desktop",
            "[Desktop Entry]\nType=Application\nName=Fogg Tutorial\n"
            "GenericName=Voice Layer Quickstart\n"
            "Comment=Interactive quickstart guide for Fogg\n"
            f"Exec={bin_link} tutorial\nIcon=audio-input-microphone\n"
            "Categories=Settings;AudioVideo;\nTerminal=false\nStartupWMClass=dev.fogg.Setup\n",
        ),
    )
    try:
        for fname, body in desktop_entries:
            dpath = os.path.join(apps_dir, fname)
            if not os.path.exists(dpath):
                os.makedirs(apps_dir, exist_ok=True)
                with open(dpath, "w", encoding="utf-8") as fh:
                    fh.write(body)
                changed = True
        legacy_setup = os.path.join(apps_dir, "fogg-setup.desktop")
        if os.path.isfile(legacy_setup):
            try:
                os.unlink(legacy_setup)
            except OSError:
                pass
    except OSError:
        pass
    return changed


def _notify_desktop(title, body="", *, timeout_ms=9000):
    """Best-effort desktop notification via Omarchy's themed notifier or notify-send."""
    import shutil
    import subprocess
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False
    try:
        if shutil.which("omarchy-notification-send"):
            cmd = ["omarchy-notification-send", str(title)]
            if body:
                cmd.append(str(body))
            cmd.extend(["-t", str(int(timeout_ms))])
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
            )
            return True
        if shutil.which("notify-send"):
            cmd = ["notify-send", "-a", "Fogg", "-t", str(int(timeout_ms)), str(title)]
            if body:
                cmd.append(str(body))
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
            )
            return True
    except OSError:
        pass
    return False


def _local_endpoint_reachable(endpoint, *, timeout=0.35):
    """Fast TCP probe to see whether a local OpenAI-compatible server (e.g. Ollama) is listening."""
    import urllib.parse
    try:
        u = urllib.parse.urlparse(str(endpoint or ""))
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "https" else 80)
        return _tcp_open(host, port, timeout=timeout)
    except Exception:
        return False


def detect_ready_provider(cfg):
    """Auto-detect an already-working LLM provider with zero user interaction.

    Checks the configured provider first, then signed-in subscription CLIs
    (Claude, Codex, OpenCode, Antigravity), configured/env API keys
    (Gemini, Anthropic, OpenAI, OpenRouter), and a reachable local server.
    Returns `(provider_id, detail)` or `(None, "")`.
    """
    cur = provider_of(cfg)

    def _check(pid):
        spec = provider_spec(pid)
        if spec.get("is_cli"):
            st = cli_provider_auth_status(cfg, pid)
            if st.get("installed") and st.get("logged_in"):
                method = st.get("auth_method") or "signed in"
                return f"{spec['short_label']} ({method})"
            return ""
        if pid == "local":
            ep = provider_settings(cfg, "local").get("endpoint") or "http://127.0.0.1:11434/v1"
            if _local_endpoint_reachable(ep):
                return f"local server ({ep})"
            return ""
        ks = provider_key_status(cfg, pid)
        if ks.get("configured"):
            src = ks.get("source") or "saved key"
            return f"{spec['short_label']} ({src})"
        return ""

    cur_detail = _check(cur)
    if cur_detail:
        return cur, cur_detail

    for pid in _providers().PROVIDER_ORDER:
        if pid == cur:
            continue
        detail = _check(pid)
        if detail:
            return pid, detail
    return None, ""


VOICE_INSTALL_UNIT = "fogg-voice-install.service"


def _voice_install_marker_path():
    return os.path.join(RUN, "voice_installing")


def is_voice_installing():
    """Return True if a background or foreground Kokoro voice installation is currently in progress."""
    if _svc_active(VOICE_INSTALL_UNIT):
        return True
    data = _read_json(_voice_install_marker_path(), default={})
    pid = int(data.get("pid") or 0) if isinstance(data, dict) else 0
    if pid > 0 and os.path.exists(f"/proc/{pid}"):
        return True
    if os.path.exists(_voice_install_marker_path()):
        try:
            os.unlink(_voice_install_marker_path())
        except OSError:
            pass
    prog = _read_json(_voice_install_progress_path(), default={})
    if isinstance(prog, dict) and prog.get("active"):
        ppid = int(prog.get("pid") or 0)
        if ppid > 0 and os.path.exists(f"/proc/{ppid}"):
            return True
    return False


def start_background_voice_install(*, here=None):
    """Launch `fogg voice install` detached so live captions work immediately while Kokoro installs."""
    import shutil
    import subprocess
    if is_voice_installing():
        return True
    base = os.path.realpath(here or HERE)
    if here is None and not IS_DEV_SANDBOX and os.environ.get("FOGG_BIN"):
        fogg_bin = fogg_executable()
    elif not IS_DEV_SANDBOX and os.path.isfile("/usr/bin/fogg"):
        fogg_bin = "/usr/bin/fogg"
    else:
        fogg_bin = os.path.join(base, "fogg")
    if not os.path.isfile(fogg_bin):
        fogg_bin = os.path.join(base, "fogg")
    os.makedirs(STATE_DIR, exist_ok=True)
    log_path = os.path.join(STATE_DIR, "voice-install.log")
    if not IS_DEV_SANDBOX and shutil.which("systemd-run"):
        try:
            r = subprocess.run(
                [
                    "systemd-run", "--user",
                    f"--unit={VOICE_INSTALL_UNIT}",
                    "--collect",
                    "--description=Fogg: install local Kokoro voice",
                    fogg_bin, "voice", "install",
                ],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if r.returncode == 0:
                _write_voice_install_progress(True, 2, stage="starting", label="Starting local Kokoro voice install…", pid=0)
                return True
        except Exception:
            pass
    try:
        log_fh = open(log_path, "ab")
        proc = subprocess.Popen(
            [fogg_bin, "voice", "install"],
            stdin=subprocess.DEVNULL, stdout=log_fh, stderr=log_fh,
            start_new_session=True, close_fds=True,
        )
        log_fh.close()
        _write_json_atomic(_voice_install_marker_path(), {"pid": proc.pid, "started_at": int(time.time())})
        _write_voice_install_progress(True, 2, stage="starting", label="Starting local Kokoro voice install…", pid=proc.pid)
        return True
    except OSError:
        return False


def notify_setup_needed_once(snap=None, *, allow_dev=False):
    """Send one immediate desktop notification when Fogg plugin was added without `fogg init`."""
    if IS_DEV_SANDBOX and not allow_dev:
        return False
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False
    if isinstance(snap, dict) and not snap.get("setup_needed"):
        return False
    marker = os.path.join(STATE_DIR, "setup_notified")
    if onboarding_completed() or os.path.exists(marker):
        return False
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
    except FileExistsError:
        return False
    except OSError:
        pass
    missing = (snap.get("setup_missing") if isinstance(snap, dict) else None) or []
    detail = "Click the Fogg icon in your bar or run: fogg init"
    if missing:
        detail = f"Needs {', '.join(missing).lower()} · click Fogg in your bar or run: fogg init"
    return _notify_desktop("Fogg added — finish 1-step setup", detail, timeout_ms=10000)


def maybe_autolaunch_first_run_setup(snap=None, *, here=None, allow_dev=False):
    """Legacy entrypoint retained for compatibility: notifies immediately instead of popping a slow GTK wizard."""
    return notify_setup_needed_once(snap, allow_dev=allow_dev)


def _interactive_confirm(prompt, *, default_yes=True, assume_yes=False, input_fn=None, output_fn=print):
    """Default-Yes interactive confirmation styled with Omarchy's `gum` when available."""
    import shutil
    import subprocess
    if assume_yes:
        return True
    use_gum = (
        input_fn is None
        and shutil.which("gum")
        and sys.stdin is not None and sys.stdin.isatty()
        and sys.stdout is not None and sys.stdout.isatty()
    )
    if use_gum:
        cmd = ["gum", "confirm", f"--default={'yes' if default_yes else 'no'}", str(prompt)]
        r = subprocess.run(cmd)
        return r.returncode == 0
    if input_fn is None and (sys.stdin is None or not sys.stdin.isatty()):
        return default_yes
    reader = input_fn or input
    suffix = " [Y/n]: " if default_yes else " [y/N]: "
    try:
        ans = str(reader(f"{prompt}{suffix}")).strip().lower()
    except EOFError:
        return default_yes
    if not ans:
        return default_yes
    return ans in ("y", "yes")


def _interactive_choose(header, options, *, input_fn=None, output_fn=print):
    """Pick one option using `gum choose` on TTY or a numbered fallback."""
    import shutil
    import subprocess
    if not options:
        return ""
    use_gum = (
        input_fn is None
        and shutil.which("gum")
        and sys.stdin is not None and sys.stdin.isatty()
        and sys.stdout is not None and sys.stdout.isatty()
    )
    if use_gum:
        r = subprocess.run(
            ["gum", "choose", "--header", str(header), *options],
            capture_output=True, text=True,
        )
        return (r.stdout or "").strip() if r.returncode == 0 else ""
    if input_fn is None and (sys.stdin is None or not sys.stdin.isatty()):
        return options[-1]
    output_fn(f"\n{header}")
    for idx, opt in enumerate(options, 1):
        output_fn(f"  {idx}) {opt}")
    reader = input_fn or input
    try:
        raw = str(reader(f"Choose [1-{len(options)}] (default {len(options)}): ")).strip()
    except EOFError:
        return options[-1]
    if raw.isdigit():
        i = int(raw)
        if 1 <= i <= len(options):
            return options[i - 1]
    return options[-1]


def _prompt_secret_line(prompt, *, input_fn=None):
    import getpass
    if input_fn is not None:
        try:
            return str(input_fn(f"{prompt}: ")).strip()
        except EOFError:
            return ""
    try:
        return getpass.getpass(f"{prompt}: ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _prompt_model_setup(cfg, *, input_fn=None, output_fn=print):
    """Inline single-step model setup shown only when no working LLM provider was auto-detected."""
    import shutil
    choices = [
        "Sign in to Claude Code (recommended)",
        "Enter an API key (Gemini / OpenAI / Anthropic / OpenRouter)",
        "Use a local server (Ollama / llama.cpp)",
        "Skip for now (Left Alt dictation works right away)",
    ]
    pick = _interactive_choose("Connect an AI model for Right Alt voice commands:", choices, input_fn=input_fn, output_fn=output_fn)
    if not pick or pick.startswith("Skip"):
        output_fn("• Skipped AI model — Left Alt dictation works right now; connect a model anytime in `fogg settings --page model`.")
        return False

    if pick.startswith("Sign in to Claude"):
        cmd = claude_command(cfg)[0]
        if not shutil.which(os.path.expanduser(cmd)):
            output_fn("Installing claude-code…")
            try:
                _install_arch_package("claude-code", title="Install Claude Code")
            except Problem as e:
                output_fn(f"! Could not install claude-code: {e}")
                return False
        try:
            claude_login(cfg)
            update_config({("model", "provider"): "claude", **harness_provider_switch_updates(cfg, "claude")})
            return True
        except Problem as e:
            output_fn(f"! Claude sign-in incomplete: {e}")
            return False

    if pick.startswith("Enter an API key"):
        prov_choices = [
            "Google Gemini (gemini-2.5-flash)",
            "OpenAI (gpt-4.1-mini)",
            "Anthropic API (claude-opus-4-5)",
            "OpenRouter (200+ models)",
        ]
        prov_map = {
            prov_choices[0]: "gemini",
            prov_choices[1]: "openai",
            prov_choices[2]: "anthropic",
            prov_choices[3]: "openrouter",
        }
        p_pick = _interactive_choose("Which API provider?", prov_choices, input_fn=input_fn, output_fn=output_fn)
        prov = prov_map.get(p_pick)
        if not prov:
            return False
        spec = provider_spec(prov)
        key = _prompt_secret_line(f"Paste {spec['short_label']} API key", input_fn=input_fn)
        if not key:
            output_fn("• No key entered — skipped.")
            return False
        set_provider_api_key(prov, key)
        update_config({("model", "provider"): prov, **harness_provider_switch_updates(cfg, prov)})
        output_fn(f"✓ Saved {spec['short_label']} API key and switched provider to {spec['short_label']}.")
        return True

    if pick.startswith("Use a local server"):
        ps = provider_settings(cfg, "local")
        reader = input_fn or input
        try:
            ep = str(reader(f"Local endpoint URL [{ps['endpoint']}]: ")).strip() or ps["endpoint"]
            mod = str(reader(f"Model name [{ps['model']}]: ")).strip() or ps["model"]
        except EOFError:
            ep, mod = ps["endpoint"], ps["model"]
        update_config({
            ("model", "provider"): "local",
            ("model.local", "endpoint"): ep,
            ("model.local", "model"): mod,
            **harness_provider_switch_updates(cfg, "local"),
        })
        output_fn(f"✓ Configured local provider ({mod} @ {ep}).")
        return True

    return False


def _term_use_color(output_fn=print):
    return (
        output_fn is print
        and sys.stdout is not None
        and sys.stdout.isatty()
        and not os.environ.get("NO_COLOR")
    )


def _fg_rgb(r, g, b, text, *, bold=False, color=True):
    if not color:
        return text
    prefix = f"\x1b[1;38;2;{r};{g};{b}m" if bold else f"\x1b[38;2;{r};{g};{b}m"
    return f"{prefix}{text}\x1b[0m"


def _dim_txt(text, *, color=True):
    return f"\x1b[2m{text}\x1b[0m" if color else text


def _bold_txt(text, *, color=True):
    return f"\x1b[1m{text}\x1b[0m" if color else text


def render_orb_banner(*, color=True, subtitle="Voice layer for Omarchy & Hyprland", version=""):
    """Render Fogg's luminous 5-line Spark orb ASCII/Unicode art with optional 24-bit palette."""
    # Gradient stops matching config.toml [overlay].colors: cyan -> violet -> magenta -> amber + white core.
    # Each orb row is exactly 17 single-width cells wide for crisp alignment in any monospace terminal.
    c_cyan = (47, 213, 255)
    c_viol = (122, 92, 255)
    c_mag = (255, 77, 157)
    c_amb = (255, 179, 71)
    c_wht = (255, 255, 255)
    c_soft = (158, 224, 255)

    def _c(rgb, s, bold=False):
        return _fg_rgb(*rgb, s, bold=bold, color=color)

    orb_rows = [
        f"   {_c(c_cyan, '·')}  {_c(c_cyan, '░')}{_c(c_viol, '▒')}{_c(c_soft, '▓')}{_c(c_viol, '▒')}{_c(c_mag, '░')}  {_c(c_mag, '·')}   ",
        f" {_c(c_cyan, '·')} {_c(c_cyan, '░')}{_c(c_cyan, '▒')}{_c(c_viol, '▓')}{_c(c_viol, '▓')}{_c(c_soft, '█')}{_c(c_wht, '█', True)}{_c(c_soft, '█')}{_c(c_mag, '▓')}{_c(c_mag, '▓')}{_c(c_amb, '▒')}{_c(c_amb, '░')} {_c(c_amb, '·')} ",
        f"{_c(c_cyan, '✦', True)} {_c(c_cyan, '▒')}{_c(c_viol, '▓')}{_c(c_viol, '▓')}{_c(c_soft, '█')}{_c(c_wht, '█', True)}{_c(c_wht, '█', True)}{_c(c_wht, '✦', True)}{_c(c_wht, '█', True)}{_c(c_wht, '█', True)}{_c(c_mag, '█')}{_c(c_mag, '▓')}{_c(c_amb, '▓')}{_c(c_amb, '▒')} {_c(c_amb, '✦', True)}",
        f" {_c(c_viol, '·')} {_c(c_viol, '░')}{_c(c_viol, '▒')}{_c(c_mag, '▓')}{_c(c_mag, '▓')}{_c(c_mag, '█')}{_c(c_wht, '█', True)}{_c(c_amb, '█')}{_c(c_amb, '▓')}{_c(c_amb, '▓')}{_c(c_amb, '▒')}{_c(c_amb, '░')} {_c(c_mag, '·')} ",
        f"   {_c(c_viol, '·')}  {_c(c_viol, '░')}{_c(c_mag, '▒')}{_c(c_amb, '▓')}{_c(c_mag, '▒')}{_c(c_amb, '░')}  {_c(c_amb, '·')}   ",
    ]
    ver_tag = f"  {_dim_txt(version, color=color)}" if version else ""
    title_line = _c(c_wht, "F O G G", bold=True) + ver_tag
    sub_line = _dim_txt(subtitle, color=color)
    sep_line = _c(c_cyan, "───") + _c(c_viol, "───") + _c(c_mag, "───") + _c(c_amb, "───")

    right = [
        "",
        title_line,
        sub_line,
        sep_line,
        "",
    ]
    lines = [""]
    for orb, rtxt in zip(orb_rows, right):
        lines.append(f"  {orb}    {rtxt}" if rtxt else f"  {orb}")
    lines.append("")
    return "\n".join(lines)


def _render_progress_bar(percent, *, width=12, color=True):
    """Compact inline Unicode progress bar for terminal setup status."""
    pct = max(0, min(100, int(round(float(percent or 0)))))
    filled = int(round(width * pct / 100.0))
    if pct > 0 and filled == 0:
        filled = 1
    empty = max(0, width - filled)
    bar_fill = _fg_rgb(47, 213, 255, "█" * filled, color=color) if filled else ""
    bar_empty = _dim_txt("░" * empty, color=color) if empty else ""
    pct_txt = _fg_rgb(47, 213, 255, f"{pct}%", bold=True, color=color)
    return f"[{bar_fill}{bar_empty}] {pct_txt}"


def _format_init_row(glyph, label, detail="", *, kind="ok", color=True):
    glyph_colors = {
        "ok": (68, 255, 136),
        "live": (47, 213, 255),
        "warn": (255, 179, 71),
        "muted": (150, 158, 180),
    }
    rgb = glyph_colors.get(kind, (68, 255, 136))
    g_str = _fg_rgb(*rgb, glyph, bold=(kind in ("ok", "live", "warn")), color=color)
    lbl_pad = f"{label:<22}"
    lbl_str = _bold_txt(lbl_pad, color=color) if kind in ("ok", "live") else lbl_pad
    return f"  {g_str}  {lbl_str}  {detail}" if detail else f"  {g_str}  {label}"


def _visible_term_len(text):
    import re
    import unicodedata
    plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "", str(text or ""))
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in plain)


def _visual_term_rows(text, cols):
    if not cols or cols <= 0:
        return 1
    n = _visible_term_len(text)
    return max(1, (n + cols - 1) // cols)


def _truncate_plain(text, max_cols):
    import unicodedata
    s = str(text or "").strip()
    if not max_cols or max_cols <= 0 or _visible_term_len(s) <= max_cols:
        return s
    if max_cols == 1:
        return "…"
    out = []
    used = 0
    for ch in s:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > max_cols - 1:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + "…"


def _can_live_update_tty(output_fn=print):
    return (
        output_fn is print
        and sys.stdout is not None
        and bool(getattr(sys.stdout, "isatty", lambda: False)())
    )


def _format_voice_init_row(cfg, vp=None, *, health=None, color=True, max_cols=None, show_bar=True):
    """Format the `Local voice (Kokoro)` setup row for live or terminal state."""
    prefix_w = 29  # "  X  " (5) + 22-char label + "  " (2)
    budget = (max_cols - 1 - prefix_w) if (max_cols and max_cols > prefix_w + 4) else None
    vs = voice_settings(cfg)
    if health and health.get("ready"):
        spk_lbl = voice_speaker_label(health.get("speaker") or vs.get("speaker"))
        detail = f"ready · {spk_lbl}"
        if budget:
            detail = _truncate_plain(detail, budget)
        return _format_init_row("✓", "Local voice (Kokoro)", detail, kind="ok", color=color)

    data = vp if isinstance(vp, dict) else {}
    if data.get("active"):
        if not show_bar:
            detail = "installing in the background (progress on orb)"
            if budget:
                detail = _truncate_plain(detail, budget)
            return _format_init_row("→", "Local voice (Kokoro)", detail, kind="live", color=color)
        pct = max(2, min(99, int(data.get("percent") or 2)))
        bar = _render_progress_bar(pct, color=color)
        bar_w = _visible_term_len(bar)
        if budget and (30 + bar_w > budget):
            detail = f"installing  {bar}" if (12 + bar_w <= budget) else bar
        else:
            detail = f"installing in the background  {bar}"
        sub = str(data.get("detail") or data.get("label") or "").strip()
        if sub.lower().startswith(("starting local kokoro", "installing local kokoro")):
            sub = ""
        if sub and budget:
            rem = budget - _visible_term_len(detail) - 4  # "  · "
            if rem >= 12:
                detail = f"{detail}  {_dim_txt('· ' + _truncate_plain(sub, rem), color=color)}"
        return _format_init_row("→", "Local voice (Kokoro)", detail, kind="live", color=color)

    stage = str(data.get("stage") or "").strip()
    err = str(data.get("error") or "").splitlines()[0].strip() if data.get("error") else ""
    if stage == "ready" or (int(data.get("percent") or 0) >= 100 and not err):
        spk_lbl = voice_speaker_label(vs.get("speaker"))
        detail = f"ready · {spk_lbl}"
        if budget:
            detail = _truncate_plain(detail, budget)
        return _format_init_row("✓", "Local voice (Kokoro)", detail, kind="ok", color=color)

    if stage == "error" or err:
        err_txt = err or "install failed"
        detail = f"failed ({err_txt}) — run `fogg voice install`"
        if budget and _visible_term_len(detail) > budget:
            detail = _truncate_plain(f"failed ({err_txt})", budget)
        return _format_init_row("!", "Local voice (Kokoro)", detail, kind="warn", color=color)

    detail = "stopped — run `fogg voice install` anytime"
    if budget:
        detail = _truncate_plain(detail, budget)
    return _format_init_row("•", "Local voice (Kokoro)", detail, kind="muted", color=color)


def _watch_voice_install_row(
    cfg,
    lines_after_voice,
    *,
    color=True,
    stream=None,
    poll_s=0.4,
    max_wait_s=900.0,
    read_progress_fn=None,
    health_fn=None,
    term_size_fn=None,
    sleep_fn=None,
):
    """Live-update the printed `Local voice (Kokoro)` setup row until background install finishes."""
    import shutil
    out = stream if stream is not None else sys.stdout
    get_prog = read_progress_fn or read_voice_install_progress
    get_health = health_fn or (lambda c: voice_health(c, timeout=0.6))
    get_size = term_size_fn or (lambda: shutil.get_terminal_size((80, 24)))
    do_sleep = sleep_fn or time.sleep

    started = time.monotonic()
    last_row = None
    wrote_hint = False
    fallback_inline = False

    def _size():
        ts = get_size()
        cols = max(20, int(getattr(ts, "columns", 80) or 80))
        rows = max(4, int(getattr(ts, "lines", 24) or 24))
        return cols, rows

    try:
        while True:
            cols, rows = _size()
            rows_up = 1 + sum(_visual_term_rows(ln, cols) for ln in lines_after_voice)
            vp = get_prog() or {}
            if vp.get("active"):
                row = _format_voice_init_row(cfg, vp, color=color, max_cols=cols)
                if rows_up < rows:
                    if row != last_row or not wrote_hint:
                        hint_plain = _truncate_plain(
                            "  Ctrl+C returns to shell (Kokoro keeps installing in background)",
                            max(10, cols - 1),
                        )
                        hint = _dim_txt(hint_plain, color=color)
                        out.write(f"\x1b[{rows_up}A\r\x1b[2K{row}\r\x1b[{rows_up}B\r\x1b[2K{hint}")
                        out.flush()
                        last_row = row
                        wrote_hint = True
                else:
                    if row != last_row:
                        out.write(f"\r\x1b[2K{row}")
                        out.flush()
                        last_row = row
                        fallback_inline = True
                if (time.monotonic() - started) >= max_wait_s:
                    if wrote_hint:
                        out.write("\r\x1b[2K")
                        out.flush()
                    elif fallback_inline:
                        out.write("\n")
                        out.flush()
                    return 0
                do_sleep(poll_s)
                continue

            vs = voice_settings(cfg)
            health = get_health(cfg) if vs.get("url") else None
            final_row = _format_voice_init_row(cfg, vp, health=health, color=color, max_cols=cols)
            if rows_up < rows:
                out.write(f"\x1b[{rows_up}A\r\x1b[2K{final_row}\r\x1b[{rows_up}B\r\x1b[2K")
            else:
                out.write(f"\r\x1b[2K{final_row}\n")
            out.flush()
            return 0
    except KeyboardInterrupt:
        if wrote_hint:
            out.write("\r\x1b[2K")
            out.flush()
        elif fallback_inline:
            out.write("\n")
            out.flush()
        return 130


OMARCHY_PLUGINS_DIR = os.path.expanduser("~/.config/omarchy/plugins")


def _overlay_host_label():
    plugin_link = os.path.join(OMARCHY_PLUGINS_DIR, "easternvikings.fogg")
    if os.path.lexists(plugin_link) and not IS_DEV_SANDBOX:
        return "Omarchy plugin · easternvikings.fogg"
    return "standalone"


def _format_model_summary(cfg, prov, detail):
    """Unify provider + active model display across terminal init and bar widget."""
    mod = str(provider_default_model(cfg, prov) or "").strip()
    det = str(detail or "").strip()
    if mod and mod.lower() not in det.lower():
        if "(" in det and det.endswith(")"):
            head, tail = det.split("(", 1)
            return f"{head.strip()} · {mod} ({tail}"
        return f"{det} · {mod}" if det else mod
    return det or model_client(cfg).describe()


def _ensure_overlay_ready(*, output_fn=print, allow_dev=False):
    """Ensure the spark overlay is running (via Omarchy plugin easternvikings.fogg or standalone unit)."""
    import shutil
    import subprocess
    if overlay_send({"state": "ping"}):
        return True
    if IS_DEV_SANDBOX and not allow_dev:
        return False
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False

    if shutil.which("omarchy"):
        plugin_dir = OMARCHY_PLUGINS_DIR
        plugin_link = os.path.join(plugin_dir, "easternvikings.fogg")
        src = "/usr/lib/fogg" if os.path.isfile("/usr/lib/fogg/manifest.json") else HERE
        if os.path.isfile(os.path.join(src, "manifest.json")):
            if not os.path.lexists(plugin_link):
                try:
                    os.makedirs(plugin_dir, exist_ok=True)
                    os.symlink(src, plugin_link)
                except OSError:
                    pass
            elif os.path.islink(plugin_link) and os.path.isfile("/usr/lib/fogg/manifest.json"):
                if os.path.realpath(plugin_link) != os.path.realpath("/usr/lib/fogg"):
                    try:
                        tmp = f"{plugin_link}.tmp.{os.getpid()}"
                        os.symlink("/usr/lib/fogg", tmp)
                        os.replace(tmp, plugin_link)
                    except OSError:
                        pass
            if os.path.lexists(plugin_link):
                if shutil.which("omarchy-shell"):
                    try:
                        subprocess.run(
                            ["omarchy-shell", "shell", "rescanPlugins"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                for _attempt in range(10):
                    try:
                        r = subprocess.run(
                            ["omarchy", "plugin", "enable", "easternvikings.fogg"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10,
                        )
                        if r.returncode == 0:
                            break
                    except (OSError, subprocess.TimeoutExpired):
                        break
                    time.sleep(0.1)
                deadline = time.monotonic() + 3.5
                while time.monotonic() < deadline:
                    if overlay_send({"state": "ping"}):
                        return True
                    time.sleep(0.15)
                return True

    if (
        os.path.isfile(_unit_path(UNIT))
        or os.path.islink(_unit_path(UNIT))
        or os.path.isfile(f"/usr/lib/systemd/user/{UNIT}")
        or os.path.isfile(f"/etc/systemd/user/{UNIT}")
    ):
        r = _systemctl("enable", "--now", UNIT)
        if r.returncode != 0:
            r = _systemctl("start", UNIT)
        if r.returncode == 0:
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                if overlay_send({"state": "ping"}):
                    return True
                time.sleep(0.15)
    return False


def cmd_init(cfg, argv, *, input_fn=None, output_fn=print):
    """fogg init [--yes] [--no-tutorial] [--no-voice] [--skip-keys] [--no-banner] [--banner] [--model-only] [--notify-if-needed] [--ensure-services]:
    Zero-wizard, one-shot terminal setup for Fogg on Omarchy/Hyprland."""
    import shutil
    if "--banner" in argv:
        ver = ""
        ver_file = os.path.join(HERE, "VERSION")
        if os.path.isfile(ver_file):
            try:
                with open(ver_file, encoding="utf-8") as vf:
                    ver = vf.read().strip()
            except OSError:
                pass
        output_fn(render_orb_banner(color=_term_use_color(output_fn), version=ver))
        return 0

    if "--notify-if-needed" in argv:
        snap = status_snapshot(cfg)
        notify_setup_needed_once(snap)
        return 0

    if "--ensure-services" in argv:
        # Non-interactive helper: bring already-installed local STT & Kokoro runtimes online.
        if subtitles_enabled(cfg) and not subtitles_endpoint(cfg):
            ss_pre = subtitles_settings(cfg)
            if _stt_ready_to_start(ss_pre):
                try:
                    cmd_subtitles(cfg, ["start"])
                except Problem as e:
                    output_fn(f"Note: could not start fogg-stt.service: {e}")
        if voice_enabled(cfg):
            vs = voice_settings(cfg)
            v_health = voice_health(cfg, timeout=0.6) if vs.get("url") else None
            if not (v_health and v_health.get("ready")) and not is_voice_installing() and voice_runtime_installed(cfg):
                try:
                    cmd_voice(cfg, ["start"])
                except Problem as e:
                    output_fn(f"Note: could not start fogg-voice.service: {e}")
        return 0

    assume_yes = ("--yes" in argv) or ("-y" in argv)
    no_tutorial = "--no-tutorial" in argv
    no_voice = "--no-voice" in argv
    skip_keys = "--skip-keys" in argv
    no_banner = "--no-banner" in argv
    model_only = "--model-only" in argv
    color = _term_use_color(output_fn)

    if model_only:
        _prompt_model_setup(cfg, input_fn=input_fn, output_fn=output_fn)
        return 0

    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from ui import onboarding as ui_onb

    if not no_banner:
        output_fn(render_orb_banner(color=color))
    else:
        output_fn("")
    output_fn("  " + _bold_txt("Setup", color=color))

    # 1. Ensure CLI symlink, default config, launchers, and spark overlay are active.
    ensure_plugin_integration()
    user_config_path(create=True)
    cfg = load_config()
    t3_detect_silently(cfg)
    ov_ready = _ensure_overlay_ready(output_fn=output_fn)
    if ov_ready:
        output_fn(_format_init_row("✓", "Spark overlay", f"active ({_overlay_host_label()})", kind="ok", color=color))
    elif os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        output_fn(_format_init_row("•", "Spark overlay", "starts automatically on first press", kind="muted", color=color))

    # 2. Local speech recognition (streaming Transducer by default, or Whisper if configured).
    stt_ep = subtitles_endpoint(cfg)
    if stt_ep:
        ss = subtitles_settings(cfg)
        stt_info = stt_health(cfg, timeout=0.4)
        output_fn(_format_init_row("✓", "Speech recognition", _stt_hw_summary(ss, info=stt_info), kind="ok", color=color))
    else:
        ss_pre = subtitles_settings(cfg)
        eff_backend = _effective_stt_backend(ss_pre)
        if eff_backend == "transducer":
            already_cached = _transducer_ready_to_start(ss_pre)
            live_msg = (
                "starting streaming Transducer (fogg-stt)…"
                if already_cached
                else (
                    "installing 2-pass streaming Transducer…"
                    if _transducer_wants_final(ss_pre)
                    else "installing streaming Transducer (sherpa-onnx + Kroko ~68 MB)…"
                )
            )
            output_fn(_format_init_row("→", "Speech recognition", live_msg, kind="live", color=color))
            if not already_cached:
                install_transducer_stt(cfg, download_models=True)
            cmd_subtitles(cfg, ["start"])
        else:
            already_cached = bool(shutil.which("whisper-server")) and os.path.exists(ss_pre["model"])
            output_fn(_format_init_row(
                "→", "Speech recognition",
                "starting local whisper-server (fogg-stt)…" if already_cached else "installing whisper-cpp + model…",
                kind="live", color=color,
            ))
            install_stt(cfg, start=True)
        ss = subtitles_settings(cfg)
        output_fn(_format_init_row("✓", "Speech recognition", _stt_hw_summary(ss), kind="ok", color=color))

    # 3. Hyprland talk & dictation keys (default: Right Alt = Fogg, Left Alt = dictation).
    keys_info = resolve_primary_keys()
    if IS_DEV_SANDBOX:
        output_fn(_format_init_row("•", "Hyprland keys", "skipped in dev sandbox (live bindings untouched)", kind="muted", color=color))
    else:
        broken_binds = diagnose_hyprland_fogg_bindings()
        bound_already = bool(keys_info["talk_bound"]) or ui_onb.check_hyprland_binding()
        use_lua = os.path.isfile(ui_onb.HYPR_BINDINGS_LUA_PATH)
        use_standalone_lua = (not use_lua) and (
            os.path.isfile(ui_onb.HYPR_MAIN_LUA_PATH) or os.path.isfile(ui_onb.HYPR_FOGG_LUA_PATH)
        )
        bind_file_label = (
            "~/.config/hypr/bindings.lua"
            if use_lua
            else ("~/.config/hypr/fogg.lua" if use_standalone_lua else "~/.config/hypr/fogg.conf")
        )
        if broken_binds:
            b0 = broken_binds[0]
            short_f = b0["file"].replace(os.path.expanduser("~"), "~", 1)
            if all(b.get("in_fenced_block") for b in broken_binds):
                rep = ui_onb.repair_broken_hyprland_binding(broken_binds)
                if rep.get("reload_error"):
                    output_fn(_format_init_row("!", "Hyprland keys", f"updated {short_f}, reload failed: {rep['reload_error']}", kind="warn", color=color))
                else:
                    keys_info = resolve_primary_keys()
                    output_fn(_format_init_row("✓", "Hyprland keys", f"repaired stale path ({b0['target']}) in {short_f}", kind="ok", color=color))
            elif skip_keys:
                output_fn(_format_init_row("!", "Hyprland keys", f"{short_f}:{b0['line']} points to missing {b0['target']}", kind="warn", color=color))
            else:
                output_fn("")
                output_fn(_format_init_row("!", "Hyprland keys", f"{short_f}:{b0['line']} points to missing {b0['target']} (keys won't fire)", kind="warn", color=color))
                if _interactive_confirm(
                    f"Update {os.path.basename(short_f)}:{b0['line']} to auto-resolve fogg and reload Hyprland?",
                    default_yes=True,
                    assume_yes=assume_yes,
                    input_fn=input_fn,
                    output_fn=output_fn,
                ):
                    rep = ui_onb.repair_broken_hyprland_binding(broken_binds)
                    if rep.get("reload_error"):
                        output_fn(_format_init_row("!", "Hyprland keys", f"updated {short_f}, reload failed: {rep['reload_error']}", kind="warn", color=color))
                    else:
                        keys_info = resolve_primary_keys()
                        k_detail = f"{keys_info['talk']} (talk) · {keys_info['dictate']} (dictation)" if keys_info["dictate_bound"] else f"{keys_info['talk']} (talk)"
                        output_fn(_format_init_row("✓", "Hyprland keys", f"{k_detail} (repaired {short_f})", kind="ok", color=color))
                else:
                    output_fn(_format_init_row("!", "Hyprland keys", f"Fix {short_f}:{b0['line']} (replace {b0['target']} with \"fogg\") and run `hyprctl reload`", kind="warn", color=color))
        elif bound_already:
            k_detail = f"{keys_info['talk']} (talk) · {keys_info['dictate']} (dictation)" if keys_info["dictate_bound"] else f"{keys_info['talk']} (talk)"
            output_fn(_format_init_row("✓", "Hyprland keys", k_detail, kind="ok", color=color))
        elif skip_keys:
            output_fn(_format_init_row("•", "Hyprland keys", f"skipped ({bind_file_label})", kind="muted", color=color))
        else:
            output_fn("")
            output_fn(f"  Suggested Hyprland keys ({bind_file_label}):")
            output_fn(f"    {_bold_txt('Right Alt', color=color)}  →  Fogg voice assistant (hold to talk · tap to latch · 2× mute)")
            output_fn(f"    {_bold_txt('Left Alt', color=color)}   →  Plain dictation at cursor (hold or tap · 0 AI)")
            if _interactive_confirm(
                f"Bind Right Alt (Fogg) and Left Alt (Dictation) in {os.path.basename(bind_file_label)}?",
                default_yes=True,
                assume_yes=assume_yes,
                input_fn=input_fn,
                output_fn=output_fn,
            ):
                res = ui_onb.install_hyprland_binding()
                if res.get("reload_error"):
                    output_fn(_format_init_row("!", "Hyprland keys", f"saved to {res['path']}, reload failed: {res['reload_error']}", kind="warn", color=color))
                else:
                    saved_lbl = str(res.get("path") or bind_file_label).replace(os.path.expanduser("~"), "~", 1)
                    if res.get("source_added"):
                        src_name = os.path.basename(str(res.get("source_path") or "hyprland.conf"))
                        saved_lbl += f" (loaded from {src_name})"
                    output_fn(_format_init_row("✓", "Hyprland keys", f"Right Alt (talk) · Left Alt (dictation) in {saved_lbl}", kind="ok", color=color))
                    if res.get("source_skipped") and res.get("source_hint"):
                        output_fn(_format_init_row("•", "Hyprland include", res["source_hint"], kind="muted", color=color))
                    keys_info = resolve_primary_keys()
            else:
                output_fn(_format_init_row("•", "Hyprland keys", "Skipped keybinding — add your own snippet anytime:", kind="muted", color=color))
                snip = (
                    ui_onb.hyprland_lua_binding_snippet()
                    if use_lua
                    else (ui_onb.hyprland_standalone_lua_binding_snippet() if use_standalone_lua else ui_onb.hyprland_binding_snippet())
                )
                for ln in snip.strip().splitlines():
                    output_fn(f"      {ln}")

    # 4. Auto-detect an already-working AI model provider (zero prompts if any works).
    prov, detail = detect_ready_provider(cfg)
    if prov:
        if prov != provider_of(cfg):
            update_config({("model", "provider"): prov, **harness_provider_switch_updates(cfg, prov)})
            cfg = load_config()
        output_fn(_format_init_row("✓", "AI model", _format_model_summary(cfg, prov, detail), kind="ok", color=color))
    elif assume_yes:
        output_fn(_format_init_row("•", "AI model", f"not connected yet — {keys_info['dictate']} dictation works now (`fogg settings --page model`)", kind="muted", color=color))
    else:
        _prompt_model_setup(cfg, input_fn=input_fn, output_fn=output_fn)
        cfg = load_config()

    # 5. Local spoken voice (Kokoro-82M) — non-blocking background install.
    # When the GUI orb tour is about to launch, let the orb own the live progress bar
    # so we never animate two bars for the same install (and return the shell immediately).
    has_gui = bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))
    will_launch_tour = bool(
        not no_tutorial
        and has_gui
        and (
            os.path.isfile(os.path.join(HERE, "ui", "orb_tour.py"))
            or os.path.isfile(os.path.join(HERE, "ui", "onboarding.py"))
        )
    )
    vs = voice_settings(cfg)
    v_health = voice_health(cfg, timeout=0.6) if vs.get("url") else None
    voice_bg_active = False
    live_tty = _can_live_update_tty(output_fn)
    init_cols = shutil.get_terminal_size((80, 24)).columns if live_tty else None
    if v_health and v_health.get("ready"):
        if not no_voice and not voice_enabled(cfg):
            set_voice_persisted(True, cfg)
        output_fn(_format_voice_init_row(cfg, health=v_health, color=color, max_cols=init_cols))
    elif is_voice_installing():
        voice_bg_active = True
        if not no_voice and not voice_enabled(cfg):
            set_voice_persisted(True, cfg)
        vp = dict(read_voice_install_progress() or {})
        vp["active"] = True
        vp["percent"] = vp.get("percent") or 4
        output_fn(_format_voice_init_row(cfg, vp, color=color, max_cols=init_cols, show_bar=not will_launch_tour))
    elif not no_voice and voice_runtime_installed(cfg):
        try:
            cmd_voice(cfg, ["start"])
            if not voice_enabled(cfg):
                set_voice_persisted(True, cfg)
            spk_lbl = voice_speaker_label(vs.get("speaker"))
            output_fn(_format_init_row("✓", "Local voice (Kokoro)", f"ready · {spk_lbl}", kind="ok", color=color))
        except Problem as e:
            output_fn(_format_init_row("•", "Local voice (Kokoro)", f"stopped ({e}) — live captions active", kind="muted", color=color))
    elif not no_voice:
        if _interactive_confirm(
            "Install local Kokoro spoken voice in the background? (live captions work right away)",
            default_yes=True,
            assume_yes=assume_yes,
            input_fn=input_fn,
            output_fn=output_fn,
        ):
            if start_background_voice_install():
                voice_bg_active = True
                if not voice_enabled(cfg):
                    set_voice_persisted(True, cfg)
                vp = dict(read_voice_install_progress() or {})
                vp["active"] = True
                vp["percent"] = vp.get("percent") or 2
                output_fn(_format_voice_init_row(cfg, vp, color=color, max_cols=init_cols, show_bar=not will_launch_tour))
            else:
                output_fn(_format_init_row("•", "Local voice (Kokoro)", "run `fogg voice install` anytime for spoken replies", kind="muted", color=color))
        else:
            output_fn(_format_init_row("•", "Local voice (Kokoro)", "skipped — live captions work now (`fogg voice install` anytime)", kind="muted", color=color))

    # 6. Mark initialized, notify, print unified Controls matching the orb tour, and launch the orb tour.
    talk_key = keys_info["talk"]
    dict_key = keys_info["dictate"]
    mark_onboarding_completed({"mode": "init"})
    try:
        os.unlink(os.path.join(STATE_DIR, "setup_notified"))
    except OSError:
        pass
    _notify_desktop("Fogg is ready", f"Hold {talk_key} to talk · Hold {dict_key} to dictate", timeout_ms=8000)

    lines_after_voice = []

    def _emit_after(line=""):
        text = str(line)
        output_fn(text)
        lines_after_voice.extend(text.split("\n"))

    def _ctrl_line(chord, desc):
        padded = f"{chord:<18}"
        return f"  {_fg_rgb(47, 213, 255, padded, bold=True, color=color)}  {desc}"

    _emit_after("")
    _emit_after("  " + _bold_txt("Controls", color=color))
    _emit_after(_ctrl_line(f"Hold {talk_key}", "Talk to Fogg (ask anything, control desktop, see screen)"))
    _emit_after(_ctrl_line(f"Tap {talk_key}", "Hands-free latch (tap again to send)"))
    _emit_after(_ctrl_line(f"2× {talk_key}", "Mute / unmute spoken voice"))
    _emit_after(_ctrl_line(f"Hold {dict_key}", "Plain dictation straight at cursor (private, 0 AI)"))
    _emit_after(_ctrl_line("Fogg bar icon", "Switch models, voice speed, wake word, or Settings"))

    if will_launch_tour:
        fogg_bin = "/usr/bin/fogg" if (not IS_DEV_SANDBOX and not os.environ.get("FOGG_BIN") and os.path.isfile("/usr/bin/fogg")) else fogg_executable()
        spark_star = _fg_rgb(47, 213, 255, "✦", bold=True, color=color)
        _emit_after("")
        _emit_after(f"  {spark_star} " + _bold_txt("Look down — the Fogg orb is rising to walk you through setup by voice.", color=color))
        tail = (
            "Live Kokoro install progress appears on the orb · say \"skip\" or \"stop tutorial\" anytime."
            if voice_bg_active
            else "Say \"skip\" or \"stop tutorial\" anytime."
        )
        _emit_after(f"    {_dim_txt(tail, color=color)}")
        spawn([fogg_bin, "tutorial"])
    _emit_after("")
    if voice_bg_active and live_tty and not will_launch_tour:
        return _watch_voice_install_row(cfg, lines_after_voice, color=color)
    return 0


def cmd_tutorial(cfg, argv):
    """fogg tutorial [--window] [--cli] [--foreground] [--reset] [--status] | cmd CMD:
    start or control Fogg's interactive orb-guided voice setup tour."""
    ensure_plugin_integration()
    if argv and argv[0] == "cmd":
        if len(argv) < 2:
            print("Usage: fogg tutorial cmd <command> [target...]", file=sys.stderr)
            return 1
        cmd = argv[1].strip().lower()
        tgt = " ".join(argv[2:]).strip()
        res = setup_wizard_run(cfg, command=cmd, target=tgt, dry=False, source="cli")
        if res.get("answer"):
            print(res["answer"])
        elif res.get("label"):
            print(res["label"])
        return 0
    if "--status" in argv:
        done = onboarding_completed()
        ipc = setup_wizard_ipc()
        live = "running" if ipc.is_alive() else "closed"
        print(f"Onboarding: {'completed' if done else 'pending'} ({onboarding_state_path()}) · tutorial {live}")
        return 0
    if "--reset" in argv:
        reset_onboarding()
        for fname in ("setup_progress.json", "first_light.json", "setup_prompted", "setup_notified"):
            try:
                os.unlink(os.path.join(STATE_DIR, fname))
            except OSError:
                pass
        if len(argv) == 1:
            print("Reset onboarding state. Run `fogg init` or `fogg tutorial` to start again.")
            return 0
    first_run = "--first-run" in argv
    prompted_path = os.path.join(STATE_DIR, "setup_prompted")
    if first_run:
        argv = [a for a in argv if a != "--first-run"]
        if onboarding_completed() or os.path.exists(prompted_path) or setup_wizard_ipc().is_alive():
            return 0
        if "--cli" not in argv:
            if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
                return 0
            if not (os.path.isfile(os.path.join(HERE, "ui", "orb_tour.py")) or os.path.isfile(os.path.join(HERE, "ui", "onboarding.py"))):
                return 0
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            fd = os.open(prompted_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
        except FileExistsError:
            return 0
        except OSError:
            pass
        if detect_activation_keys():
            return 0
    want_cli = "--cli" in argv or (not os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"))
    want_window = "--window" in argv
    want_fg = "--foreground" in argv
    if not want_cli:
        if want_window:
            onboarding_script = os.path.join(HERE, "ui", "onboarding.py")
            if os.path.isfile(onboarding_script):
                try:
                    import gi
                    gi.require_version("Gtk", "4.0")
                    gi.require_version("Adw", "1")
                    pass_args = [a for a in argv if a != "--window"]
                    os.execv(sys.executable, [sys.executable, onboarding_script, *pass_args])
                except Exception:
                    if first_run:
                        try:
                            os.unlink(prompted_path)
                        except OSError:
                            pass
                        return 1
                    pass
        else:
            orb_script = os.path.join(HERE, "ui", "orb_tour.py")
            if os.path.isfile(orb_script):
                ipc = setup_wizard_ipc()
                if ipc.is_alive():
                    st = ipc.read_state() or {}
                    ipc.append_command("repeat" if st.get("mode") == "orb_tour" else "open", "", source="cli")
                    return 0
                is_tty = bool(sys.stdout is not None and sys.stdout.isatty())
                if is_tty and not want_fg:
                    fogg_bin = "/usr/bin/fogg" if (not IS_DEV_SANDBOX and not os.environ.get("FOGG_BIN") and os.path.isfile("/usr/bin/fogg")) else fogg_executable()
                    spawn([fogg_bin, "tutorial", "--foreground"])
                    broken_binds = diagnose_hyprland_fogg_bindings()
                    if broken_binds:
                        b0 = broken_binds[0]
                        short_f = b0["file"].replace(os.path.expanduser("~"), "~", 1)
                        print(f"Note: {short_f}:{b0['line']} points to missing {b0['target']} — run `fogg init` to repair your talk key.")
                    print('Fogg orb tour started — follow the orb on screen (say "skip" or "stop tutorial" anytime).')
                    return 0
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                from ui import orb_tour as ui_orb_tour
                self_mod = sys.modules.get(__name__)
                rc = ui_orb_tour.run_orb_tour(fogg_mod=self_mod if hasattr(self_mod, "overlay_send") else None)
                if rc != 2:
                    return rc
                if first_run:
                    try:
                        os.unlink(prompted_path)
                    except OSError:
                        pass
                    return 1
    if first_run and "--cli" not in argv:
        return 0
    return run_onboarding_cli(cfg)


def cmd_setup(cfg, argv):
    """fogg setup [--cli] [--reset] [--status] | cmd CMD:
    alias for `fogg tutorial` (use `fogg init` for one-step terminal provisioning)."""
    return cmd_tutorial(cfg, argv)


def _print_repo_vocab_details(info):
    root = info.get("repo_root")
    branch = info.get("branch") or "(detached)"
    source = info.get("source") or "unknown"
    cache_state = info.get("cache_state") or "unknown"
    scan_ms = float(info.get("scan_ms") or 0.0)
    words = list(info.get("words") or [])
    canon = list(info.get("canonical_terms") or [])
    sources = info.get("sources") or {}
    print(f"Active repo: {root}")
    print(f"Branch: {branch} (source={source}, cache={cache_state}, scan={scan_ms:.2f}ms)")
    if sources:
        breakdown = ", ".join(f"{k}={v}" for k, v in sorted(sources.items()))
        print(f"Sources: {breakdown}")
    print(f"Boosted words ({len(words)}): " + (", ".join(words) if words else "(none)"))
    if canon:
        print(f"Safe canonical terms ({len(canon)}): {', '.join(canon[:20])}" + ("…" if len(canon) > 20 else ""))


def cmd_vocab(cfg, argv):
    """fogg vocab [list | add WORD... | remove WORD... | replace MISHEARD CANONICAL | unreplace MISHEARD | test TEXT... | repo [status|scan [PATH]|on|off]]"""
    what, rest = (argv[0], argv[1:]) if argv else ("list", [])
    vs = vocabulary_settings(cfg)
    if what == "list":
        apps = _vocab_app_names(cfg, limit=25) if vs["include_apps"] else []
        rinfo = active_repo_vocab_info(cfg) if vs["include_repo"] else {}
        print(
            f"Custom vocabulary: {'on' if vs['enabled'] else 'off'} "
            f"(include_apps={'on' if vs['include_apps'] else 'off'}, "
            f"include_repo={'on' if vs['include_repo'] else 'off'}, "
            f"repo_max_words={vs['repo_max_words']})"
        )
        print("Words:", ", ".join(vs["words"]) if vs["words"] else "(none)")
        if vs["replacements"]:
            print("Replacements:\n" + "\n".join(f"  {k!r} -> {v!r}" for k, v in sorted(vs["replacements"].items())))
        else:
            print("Replacements: (none)")
        if rinfo.get("repo_root"):
            rwords = list(rinfo.get("words") or [])
            br = f" [{rinfo['branch']}]" if rinfo.get("branch") else ""
            print(
                f"Active repo ({rinfo.get('repo_name') or rinfo['repo_root']}{br}, {len(rwords)} words): "
                + (", ".join(rwords[:12]) + ("…" if len(rwords) > 12 else "") if rwords else "(none)")
            )
        if apps:
            print(f"Auto-included apps ({len(apps)}): {', '.join(apps[:12])}" + ("…" if len(apps) > 12 else ""))
        print(f"Effective STT hint: {build_stt_hint(cfg, subtitles_settings(cfg)['hint'], repo_info=rinfo if rinfo else None)!r}")
        return 0
    if what == "repo":
        sub = (rest[0].strip().lower() if rest else "status")
        if sub in ("on", "enable", "true"):
            apply_setting("vocabulary", "include_repo", True)
            print(f"Repo-aware auto-hotwords: on (max {vs['repo_max_words']} words).")
            return 0
        if sub in ("off", "disable", "false"):
            apply_setting("vocabulary", "include_repo", False)
            print("Repo-aware auto-hotwords: off.")
            return 0
        if sub == "status":
            print(
                f"Repo-aware auto-hotwords: {'on' if (vs['enabled'] and vs['include_repo']) else 'off'} "
                f"(max_words={vs['repo_max_words']}, ttl={vs['repo_ttl_s']}s)"
            )
            info = active_repo_vocab_info(cfg)
            if info.get("repo_root"):
                _print_repo_vocab_details(info)
            else:
                print("Active repo: (none — focused window is not in a git repo)")
                last = repo_vocab_last_summary(cfg)
                if last and last.get("repo_root"):
                    br = f" [{last['branch']}]" if last.get("branch") else ""
                    print(f"Last synced repo: {last['repo_root']}{br} ({len(last.get('words') or [])} words)")
            return 0
        if sub == "scan":
            target_path = rest[1] if len(rest) >= 2 else None
            info = repo_vocab_scan(cfg, path=target_path, force=True)
            if not info:
                where = target_path or "focused window or current directory"
                print(f"No git repository found for {where}.", file=sys.stderr)
                return 1
            _print_repo_vocab_details(info)
            return 0
        print("Usage: fogg vocab repo [status|scan [PATH]|on|off]", file=sys.stderr)
        return 1
    if what == "add" and rest:
        words, seen, added = list(vs["words"]), {w.lower() for w in vs["words"]}, []
        for s in _as_str_list(",".join(rest)):
            if s.lower() not in seen:
                seen.add(s.lower())
                words.append(s)
                added.append(s)
        apply_setting("vocabulary", "words", words)
        print("Added:", ", ".join(added) if added else "(already present)")
        return 0
    if what == "remove" and rest:
        drop = set(_as_str_list(",".join(rest), lower=True))
        words = [w for w in vs["words"] if w.lower() not in drop]
        apply_setting("vocabulary", "words", words)
        print(f"Vocabulary now has {len(words)} words.")
        return 0
    if what == "replace" and len(rest) >= 2:
        src, dst = rest[0].strip(), " ".join(rest[1:]).strip()
        reps = {**vs["replacements"], src: dst}
        apply_setting("vocabulary", "replacements", reps)
        print(f"Replacement saved: {src!r} -> {dst!r}")
        return 0
    if what == "unreplace" and rest:
        target_low = " ".join(rest).strip().lower()
        reps = {k: v for k, v in vs["replacements"].items() if k.lower() != target_low}
        apply_setting("vocabulary", "replacements", reps)
        print(f"Replacements now has {len(reps)} entries.")
        return 0
    if what == "test" and rest:
        sample = " ".join(rest).strip()
        print(f"Input:  {sample}\nOutput: {apply_vocabulary(cfg, sample)}")
        return 0
    print("Usage: fogg vocab [list|add|remove|replace|unreplace|test|repo]", file=sys.stderr)
    return 1


def _split_setting_key(spec):
    if "." not in spec:
        raise Problem(f"Expected SECTION.KEY (e.g. voice.speed), got: {spec!r}")
    section, key = spec.rsplit(".", 1)
    if not section or not key:
        raise Problem(f"Expected SECTION.KEY (e.g. voice.speed), got: {spec!r}")
    return section, key


def cmd_config(cfg, argv):
    """fogg config path | get SECTION.KEY | set SECTION.KEY VALUE | sync | reset"""
    import json
    what = argv[0] if argv else "path"
    if what == "path":
        print(user_config_path(create=False))
        return 0
    if what == "sync":
        dst = user_config_path(create=True)
        src = os.path.join(HERE, "config.toml")
        changes = sync_config_defaults(src, dst)
        if not IS_DEV_SANDBOX:
            _cleanup_legacy_browser_bridge()
        if changes:
            print(f"Synced {dst}: {', '.join(changes)}")
        else:
            print(f"Config is up to date: {dst}")
        return 0
    if what == "reset":
        info = reset_config()
        if not wake_enabled(info.get("config")):
            _systemctl("disable", "--now", WAKE_UNIT)
        bak = f" (backup: {info['backup']})" if info.get("backup") else ""
        print(f"Reset {info['path']} to defaults{bak}")
        return 0
    if what == "get" and len(argv) >= 2:
        section, key = _split_setting_key(argv[1])
        val = get_setting(cfg, section, key)
        if val is None:
            return 1
        if isinstance(val, (dict, list, bool)):
            print(json.dumps(val, ensure_ascii=False))
        else:
            print(val)
        return 0
    if what == "set" and len(argv) >= 3:
        section, key = _split_setting_key(argv[1])
        raw = " ".join(argv[2:])
        if (section, key) not in SETTING_RULES:
            # Allow basic JSON-like literals for untyped keys; fall back to string.
            low = raw.strip().lower()
            if low in ("true", "false"):
                val = low == "true"
            else:
                try:
                    val = json.loads(raw)
                except Exception:
                    val = raw
        else:
            val = raw
        applied = apply_setting(section, key, val)
        print(f"{section}.{key} = {_toml_format_value(applied)}")
        if section == "harness" and key == "permission_mode" and applied == "bypassPermissions":
            if not harness_settings(load_config())["allow_bypass_permissions"]:
                print("Note: bypassPermissions stays inactive until you also opt in with: "
                      "fogg config set harness.allow_bypass_permissions true")
        return 0
    print("Usage: fogg config path | get SECTION.KEY | set SECTION.KEY VALUE | sync | reset", file=sys.stderr)
    return 1


def cmd_model(cfg, argv):
    """fogg model [status | list | use PROVIDER [MODEL] | fallback [auto|off|PROVIDER...] | key status|set|clear [PROVIDER] | test]"""
    import getpass
    p = _providers()
    what = (argv[0].lower() if argv else "status")
    rest = argv[1:]
    if what in ("-h", "--help", "help"):
        print("Usage: fogg model [status | list | use PROVIDER [MODEL] | fallback [auto|off|PROVIDER...] | key status [PROVIDER] | key set PROVIDER [KEY] | key clear PROVIDER | test]")
        return 0
    if what == "status":
        client = model_client(cfg)
        eff = effective_model_status(cfg, primary=client.provider, model=client.model, probe_local=False)
        eff_prov = eff["provider"]
        eff_model = eff["model"]
        ps = provider_settings(cfg, eff_prov)
        ks = provider_key_status(cfg, eff_prov)
        fb_mode = fallback_setting_of(cfg)
        fb_cands = eff["fallback_candidates"]
        fb_names = ", ".join(provider_spec(pid)["short_label"] for pid in fb_cands)
        if fb_mode == "off":
            fb_desc = "off"
        elif fb_mode == "auto":
            fb_desc = f"auto ({fb_names})" if fb_names else "auto (none ready)"
        else:
            want_names = ", ".join(provider_spec(pid)["short_label"] for pid in fb_mode)
            fb_desc = want_names if fb_cands else f"{want_names} (not ready)"
        if eff["fallback_active"]:
            print(f"Active model: {eff['label']} [fallback from {client.provider}]")
            print(f"Primary:      {client.describe()}")
        else:
            print(f"Active model: {client.describe()}")
        print(f"Provider:     {eff_prov}  |  model: {eff_model}  |  timeout: {int(ps['timeout_s'])}s")
        print(f"Fallback:     {fb_desc}")
        cd = provider_cooldown(client.provider)
        if cd:
            rem = max(1, int(round(cd["remaining_s"])))
            rem_txt = f"{rem // 60}m {rem % 60}s" if rem >= 60 else f"{rem}s"
            print(f"Cooldown:     {client.provider} paused (~{rem_txt} left: {cd['reason']})")
        else:
            ost = omarchy_agent_status(client.provider)
            if ost and ost.get("exhausted"):
                print(f"Quota:        {ost['exhausted_reason']} (from Omarchy Agents)")
        if provider_spec(eff_prov)["supports_endpoint"]:
            print(f"Endpoint:     {ps['endpoint']}")
        if ks["configured"]:
            print(f"API key:      configured ({ks['source']}, {ks['masked']})")
        elif ks["needs_key"]:
            print(f"API key:      NOT SET (run `fogg model key set {eff_prov}` or export {ks['env_var']})")
        else:
            print("API key:      not required")
        return 0
    if what == "fallback":
        if not rest:
            cur_prov = provider_of(cfg)
            fb_mode = fallback_setting_of(cfg)
            fb_cands = fallback_candidates(cfg, cur_prov, probe_local=False)
            if fb_mode == "off":
                print("Fallback: off")
            elif fb_mode == "auto":
                ready = ", ".join(provider_spec(pid)["label"] for pid in fb_cands) or "none ready"
                print(f"Fallback: auto ({ready})")
            else:
                print(f"Fallback: {', '.join(fb_mode)}")
            return 0
        raw_val = rest[0] if len(rest) == 1 else list(rest)
        applied = apply_setting("model", "fallback", raw_val)
        clear_all_provider_cooldowns()
        new_cfg = load_config()
        fb_cands = fallback_candidates(new_cfg, provider_of(new_cfg), probe_local=False)
        if applied == "off":
            print("Model fallback disabled.")
        elif applied == "auto":
            ready = ", ".join(provider_spec(pid)["short_label"] for pid in fb_cands) or "none ready"
            print(f"Model fallback set to auto ({ready}).")
        else:
            shown = ", ".join(applied) if isinstance(applied, list) else str(applied)
            print(f"Model fallback set to {shown}.")
        return 0
    if what == "list":
        active = provider_of(cfg)
        for pid in p.PROVIDER_ORDER:
            spec = p.PROVIDERS[pid]
            ps = provider_settings(cfg, pid)
            ks = provider_key_status(cfg, pid)
            mark = "*" if pid == active else " "
            key_info = (f"key: {ks['source']}" if ks["configured"]
                        else ("key: missing" if ks["needs_key"] else "no key needed"))
            presets = ", ".join(m for _, m in spec["presets"][:4])
            print(f"{mark} {pid:11} {spec['label']:26} model={ps['model']} ({key_info})")
            print(f"              presets: {presets}")
        return 0
    if what == "use":
        if not rest:
            print(f"Usage: fogg model use <{'|'.join(p.PROVIDER_ORDER)}> [MODEL]", file=sys.stderr)
            return 1
        raw_p = rest[0].strip().lower()
        prov = p.PROVIDER_ALIASES.get(raw_p, raw_p)
        if prov not in p.PROVIDERS:
            raise Problem(f"Unknown provider {rest[0]!r}. Choose one of: {', '.join(p.PROVIDER_ORDER)}")
        updates = {("model", "provider"): prov, **harness_provider_switch_updates(cfg, prov)}
        if len(rest) >= 2 and rest[1].strip():
            updates[(f"model.{prov}", "model")] = rest[1].strip()
        update_config(updates)
        clear_provider_cooldown(prov)
        new_cfg = load_config()
        print(f"Switched model to {model_client(new_cfg).describe()}.")
        ks = provider_key_status(new_cfg, prov)
        if ks["needs_key"] and not ks["configured"]:
            cli_prov = p.ready_cli_sibling(new_cfg, prov)
            if cli_prov:
                lbl = p.PROVIDERS[prov]["short_label"]
                print(
                    f"Note: no API key found yet. Run `fogg model key set {prov}` or open `fogg settings --page model` "
                    f"(or run `fogg model use {cli_prov}` to use {lbl} without an API key)."
                )
            else:
                print(f"Note: no API key found yet. Run `fogg model key set {prov}` or open `fogg settings --page model`.")
        return 0
    if what == "key":
        sub = rest[0].lower() if rest else "status"
        if sub == "status":
            targets = [normalize_provider(rest[1])] if len(rest) >= 2 else [
                pid for pid in p.PROVIDER_ORDER if not p.PROVIDERS[pid].get("is_cli")
            ]
            for pid in targets:
                ks = provider_key_status(cfg, pid)
                state = f"configured ({ks['source']}, {ks['masked']})" if ks["configured"] else ("not set" if ks["needs_key"] else "optional (not set)")
                print(f"{pid:11} {state}")
            return 0
        if sub == "set":
            if len(rest) < 2:
                print("Usage: fogg model key set PROVIDER [KEY]", file=sys.stderr)
                return 1
            raw_p = rest[1].strip().lower()
            prov = p.PROVIDER_ALIASES.get(raw_p, raw_p)
            if prov not in p.PROVIDERS or p.PROVIDERS[prov].get("is_cli"):
                raise Problem(f"Provider {rest[1]!r} does not use an API key.")
            key_val = rest[2].strip() if len(rest) >= 3 else getpass.getpass(f"Enter API key for {p.PROVIDERS[prov]['label']}: ").strip()
            if not key_val:
                raise Problem("Empty API key; use `fogg model key clear` to remove a saved key.")
            fp = set_provider_api_key(prov, key_val)
            clear_provider_cooldown(prov)
            print(f"Saved {p.PROVIDERS[prov]['label']} API key to {fp} ({p.mask_api_key(key_val)}).")
            return 0
        if sub == "clear":
            if len(rest) < 2:
                print("Usage: fogg model key clear PROVIDER", file=sys.stderr)
                return 1
            raw_p = rest[1].strip().lower()
            prov = p.PROVIDER_ALIASES.get(raw_p, raw_p)
            if prov not in p.PROVIDERS:
                raise Problem(f"Unknown provider: {rest[1]!r}")
            set_provider_api_key(prov, "")
            print(f"Cleared saved API key for {p.PROVIDERS[prov]['label']}.")
            return 0
        print("Usage: fogg model key status|set|clear [PROVIDER]", file=sys.stderr)
        return 1
    if what == "login":
        rc = cli_provider_login(cfg, rest[0] if rest else None)
        if rc == 0:
            clear_provider_cooldown(normalize_provider(rest[0]) if rest else provider_of(cfg))
        return rc
    if what == "test":
        routes = routes_of(cfg)
        use_fb = "--fallback" in rest
        client = model_client(cfg, allow_fallback=use_fb, bypass_cooldown=True)
        calls, facts = decide(
            cfg, routes, "hello", {}, ready_brain(cfg, routes, 1.0),
            allow_fallback=use_fb, bypass_cooldown=True,
        )
        if facts.get("model_error"):
            print(f"FAIL {client.describe()}: {facts['model_error']}", file=sys.stderr)
            for fbe in facts.get("fallback_errors") or ():
                print(f"  fallback {fbe}", file=sys.stderr)
            if not use_fb:
                fb_cands = fallback_candidates(cfg, client.provider, probe_local=False)
                if fb_cands:
                    names = ", ".join(provider_spec(pid)["short_label"] for pid in fb_cands)
                    print(f"Note: automatic fallback ready ({names}).", file=sys.stderr)
            return 1
        if facts.get("fallback"):
            print(f"FAIL {client.describe()}: unusable reply {facts.get('model_said', '')!r}", file=sys.stderr)
            return 1
        used = (
            f"{provider_spec(facts['provider'])['label']} ({facts.get('model') or provider_default_model(cfg, facts['provider'])})"
            f" [fallback from {facts['fallback_from']}]"
            if facts.get("fallback_from") else client.describe()
        )
        print(f"OK {used} answered in {facts['model_ms']} ms -> {calls[0][0]}")
        return 0
    print("Usage: fogg model [status|list|use|fallback|key|test]", file=sys.stderr)
    return 1


# ------------------------------------------------------------ bug reports --

BUG_REPORT_REPO_URL = "https://github.com/easternvikings/fogg"


def bug_reports_path():
    return os.path.join(STATE_DIR, "bugs.jsonl")


def last_bug_path():
    return os.path.join(STATE_DIR, "last_bug.json")


def _bug_repo_url():
    """Return fogg's GitHub HTTPS URL from git remote origin, falling back to default."""
    import re
    import subprocess
    try:
        r = subprocess.run(["git", "-C", HERE, "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=2)
        raw = (r.stdout or "").strip()
        if raw:
            m = re.match(r"^git@github\.com:([^/]+/[^/]+?)(?:\.git)?$", raw)
            if m:
                return f"https://github.com/{m.group(1)}"
            if raw.startswith(("https://github.com/", "http://github.com/")):
                return raw[:-4] if raw.endswith(".git") else raw
    except Exception:
        pass
    return BUG_REPORT_REPO_URL


def _bug_git_commit():
    import subprocess
    try:
        r = subprocess.run(["git", "-C", HERE, "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and (r.stdout or "").strip():
            return (r.stdout or "").strip()
    except Exception:
        pass
    try:
        with open(os.path.join(HERE, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _bug_recent_logs(limit=5):
    """Compact, redacted tail of recent fogg events for bug diagnostics."""
    import json
    rows = []
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            tail = f.readlines()[-max(1, int(limit)):]
    except OSError:
        return rows
    for line in tail:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        routes = [str(x.get("route") or "") for x in (d.get("did") or []) if isinstance(x, dict)]
        err = str(d.get("error") or "") or next(
            (str(x.get("error") or "") for x in (d.get("did") or []) if isinstance(x, dict) and x.get("error")),
            "",
        )
        rows.append({
            "time": str(d.get("time") or ""),
            "routes": [r for r in routes if r],
            **({"error": _redact_log_text(err)[:180]} if err else {}),
        })
    return rows


def record_bug_report(cfg, *, kind="bug", error="", error_type="", heard="", window=None,
                      route="", traceback_text="", extra=None):
    """Persist a redacted crash, timeout, or error report for easy voice/UI submission."""
    k = str(kind or "bug").strip().lower()
    if k not in ("bug", "timeout", "error"):
        k = "bug"
    clean_err = _redact_log_text(str(error or "").strip())[:600]
    clean_tb = _redact_log_text(str(traceback_text or "").strip())[:4000]
    clean_heard = _redact_log_text(str(heard or "").strip())[:240]
    first_line = (clean_err.splitlines() or [error_type or "Unknown error"])[0][:120]
    prefix = "Timeout" if k == "timeout" else ("Crash" if k == "bug" else "Error")
    summary = f"{prefix}: {first_line}" if not first_line.lower().startswith(prefix.lower()) else first_line

    prov, mod = "", ""
    try:
        if isinstance(cfg, dict) and cfg:
            eff = effective_model_status(cfg, probe_local=False)
            prov = eff["provider"]
            mod = eff["model"]
    except Exception:
        pass
    win = window if isinstance(window, dict) else {}
    report = {
        "id": f"bug-{now_ms()}",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": k,
        "summary": summary,
        "error_type": str(error_type or "").strip(),
        "error": clean_err,
        "traceback": clean_tb,
        "heard": clean_heard,
        "window": {k2: str(win.get(k2) or "")[:120] for k2 in ("class", "title") if win.get(k2)},
        "route": str(route or "").strip(),
        "status": "open",
        "context": {
            "provider": prov,
            "model": mod,
            "python": sys.version.split()[0],
            "commit": _bug_git_commit(),
            "recent_logs": _bug_recent_logs(5),
        },
    }
    if isinstance(extra, dict) and extra:
        report["extra"] = extra
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        _append_jsonl(bug_reports_path(), report)
        _write_json_atomic(last_bug_path(), report, mode=0o600, indent=2)
    except OSError:
        pass
    return report


def load_bug_reports(limit=20):
    """Return recent saved bug reports, newest first."""
    import json
    items = []
    try:
        with open(bug_reports_path(), encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-max(1, int(limit) * 2):]
    except OSError:
        lines = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("id"):
            items.append(d)
    last = _read_json(last_bug_path(), default=None)
    if isinstance(last, dict) and last.get("id"):
        if not any(x.get("id") == last["id"] for x in items):
            items.append(last)
        else:
            items = [last if x.get("id") == last["id"] else x for x in items]
    items.reverse()
    return items[:max(1, int(limit))]


def latest_bug_report(only_open=False):
    """Return the most recent saved bug report (or None)."""
    last = _read_json(last_bug_path(), default=None)
    if isinstance(last, dict) and last.get("id"):
        if not only_open or last.get("status", "open") != "reported":
            return last
    for item in load_bug_reports(limit=10):
        if not only_open or item.get("status", "open") != "reported":
            return item
    return None


def find_bug_report(bug_id=""):
    """Look up a specific bug report by ID, falling back to the latest report."""
    bid = str(bug_id or "").strip()
    if bid:
        for item in load_bug_reports(limit=50):
            if str(item.get("id") or "") == bid:
                return item
    return latest_bug_report()


def mark_bug_reported(bug_id, via=""):
    """Mark a saved bug report as reported so tray/UI reflects it."""
    import json
    bid = str(bug_id or "").strip()
    if not bid:
        return False
    updated = False
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    last = _read_json(last_bug_path(), default=None)
    if isinstance(last, dict) and str(last.get("id") or "") == bid:
        last["status"] = "reported"
        last["reported_via"] = str(via or "").strip()
        last["reported_at"] = now_str
        try:
            _write_json_atomic(last_bug_path(), last, mode=0o600, indent=2)
            updated = True
        except OSError:
            pass
    bp = bug_reports_path()
    try:
        with open(bp, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return updated
    out_lines = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and str(d.get("id") or "") == bid:
            d["status"] = "reported"
            d["reported_via"] = str(via or "").strip()
            d["reported_at"] = now_str
            updated = True
        out_lines.append(json.dumps(d, ensure_ascii=False) + "\n")
    try:
        tmp = f"{bp}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(out_lines)
        os.replace(tmp, bp)
    except OSError:
        pass
    return updated


def clear_bug_reports():
    for p in (bug_reports_path(), last_bug_path()):
        try:
            os.unlink(p)
        except OSError:
            pass


def format_bug_report_markdown(report=None, *, notes="", summary_override="", include_diagnostics=True):
    """Build a clean, redacted Markdown bug report for GitHub, clipboard, or T3 Code."""
    rep = report if isinstance(report, dict) else {}
    summary = _redact_log_text(str(summary_override or rep.get("summary") or "Bug report").strip())
    clean_notes = _redact_log_text(str(notes or "").strip())
    parts = [f"## {summary}"]
    if clean_notes:
        parts.append(f"### What happened\n{clean_notes}")
    if rep:
        details = []
        if rep.get("time"):
            details.append(f"- **Time:** {rep['time']}")
        if rep.get("kind"):
            details.append(f"- **Kind:** {rep['kind']}")
        if rep.get("route"):
            details.append(f"- **Route:** `{rep['route']}`")
        if rep.get("heard"):
            details.append(f"- **Spoken input:** `{rep['heard']}`")
        if rep.get("error_type") or rep.get("error"):
            err_line = rep.get("error") or rep.get("error_type")
            details.append(f"- **Error:** `{err_line}`")
        if details:
            parts.append("### Details\n" + "\n".join(details))
    if include_diagnostics and rep:
        tb = str(rep.get("traceback") or "").strip()
        if tb:
            parts.append(f"### Traceback\n```text\n{tb}\n```")
        ctx = rep.get("context") if isinstance(rep.get("context"), dict) else {}
        env_lines = []
        if ctx.get("provider") or ctx.get("model"):
            env_lines.append(f"- **Model:** `{ctx.get('provider', '')}` / `{ctx.get('model', '')}`")
        if ctx.get("commit"):
            env_lines.append(f"- **Fogg commit:** `{ctx['commit']}`")
        if ctx.get("python"):
            env_lines.append(f"- **Python:** `{ctx['python']}`")
        win = rep.get("window") if isinstance(rep.get("window"), dict) else {}
        if win.get("class") or win.get("title"):
            env_lines.append(f"- **Focused window:** `{win.get('class', '')}` | `{win.get('title', '')}`")
        if env_lines:
            parts.append("### Environment\n" + "\n".join(env_lines))
        rlogs = ctx.get("recent_logs") or []
        if rlogs:
            log_lines = [
                f"- `{r.get('time', '')}` routes={r.get('routes', [])}"
                + (f" error=`{r['error']}`" if r.get("error") else "")
                for r in rlogs if isinstance(r, dict)
            ]
            if log_lines:
                parts.append("### Recent Fogg events\n" + "\n".join(log_lines))
    return "\n\n".join(parts).strip() + "\n"


def build_github_issue_url(report=None, *, notes="", summary_override="", include_diagnostics=True, repo_url=None):
    """Build a browser-safe pre-filled GitHub new-issue URL for a bug report."""
    import urllib.parse
    rep = report if isinstance(report, dict) else {}
    base = (repo_url or _bug_repo_url()).rstrip("/")
    title = _redact_log_text(str(summary_override or rep.get("summary") or "Bug report from Fogg").strip())[:120]
    body = format_bug_report_markdown(
        rep, notes=notes, summary_override=summary_override, include_diagnostics=include_diagnostics,
    )
    if len(body) > 4800:
        body = body[:4760].rstrip() + "\n\n*(truncated for URL length)*\n"
    qs = urllib.parse.urlencode({"title": title, "body": body})
    return f"{base}/issues/new?{qs}"


def submit_bug_to_t3(cfg, report=None, *, notes="", summary_override="", include_diagnostics=True):
    """Send a captured (or manual) bug report directly to T3 Code via evolve_enqueue."""
    rep = report if isinstance(report, dict) else {}
    md = format_bug_report_markdown(
        rep, notes=notes, summary_override=summary_override, include_diagnostics=include_diagnostics,
    )
    summary = str(summary_override or rep.get("summary") or "Investigate Fogg bug").strip()
    short = summary.replace("Crash: ", "").replace("Timeout: ", "").replace("Error: ", "").strip()[:42]
    req = (
        f"Investigate and fix this Fogg bug report, add a regression test, and verify the fix:\n\n{md}"
    )
    pfile = evolve_enqueue(
        cfg,
        request=req,
        heard=str(notes or rep.get("heard") or summary),
        window=rep.get("window") if isinstance(rep.get("window"), dict) else {},
        new_thread=True,
        title=f"Fogg · Fix: {short or 'bug'}",
        is_bug_report=True,
    )
    if rep.get("id"):
        mark_bug_reported(rep["id"], via="t3")
    return pfile


def _bug_report_route_spec():
    return {
        "name": "bug_report",
        "action": "bug_report",
        "args": {
            "op": {"optional": True},
            "notes": {"optional": True},
            "target": {"optional": True},
            "bug_id": {"optional": True},
        },
    }


def _classify_bug_offer_reply(text, wake_words=None):
    """Extra natural voice replies after fogg asks 'Want to report it?'."""
    import re
    raw = str(text or "").strip()
    if not raw:
        return "other"
    if wake_words:
        _, rest = split_wake(raw, wake_pattern(wake_words))
        if rest:
            raw = rest
    s = " ".join(re.sub(r"[^\w\s']", " ", raw.lower()).split()).strip("'")
    if not s:
        return "other"
    if re.search(r"\b(t3|t3 code|fix it|fix that|send to t3|send it to t3)\b", s):
        return "t3"
    if re.search(r"\b(report|report it|report that|open it|open bug|file it|bug report|submit)\b", s):
        return "yes"
    if re.search(r"\b(skip|ignore|forget it|never mind|leave it|dismiss|not now)\b", s):
        return "no"
    return "other"


def _classify_reportable_failure(failed_msg, *, route_name="", is_crash=False):
    """Return (kind, spoken_offer) when a failure should speak gracefully & offer bug reporting."""
    if is_crash:
        return ("bug", "Sorry, I hit a bug. Want to report it?")
    low = str(failed_msg or "").strip().lower()
    if not low:
        return (None, "")
    if "timed out" in low or "took too long" in low:
        return ("timeout", "That timed out before I could finish. Want to report it?")
    if route_name == "harness" and "disabled" not in low:
        return ("error", "Sorry, something went wrong with that command. Want to report it?")
    return (None, "")


def _deliver_failure_gracefully(cfg, event, report, spoken_msg, *, said_line=None, by_voice=False):
    """Speak a friendly crash/timeout explanation, arm spoken 'yes' confirmation, and show Report button."""
    bid = str((report or {}).get("id") or "")
    try:
        saved = save_pending_confirmation(
            cfg,
            [("bug_report", {"op": "open", "bug_id": bid})],
            str(event.get("heard") or ""),
            event.get("window") if isinstance(event.get("window"), dict) else {},
            {"prompt": spoken_msg, "summary": (report or {}).get("summary", "bug"), "reason": "bug_report"},
        )
        timeout_s = int(saved.get("timeout_s") or safety_settings(cfg)["confirm_timeout_s"])
    except Exception:
        timeout_s = 30
    event.update(
        bug_report_id=bid,
        bug_report_offer=True,
        bug_report_prompt=spoken_msg,
        confirmation_pending=True,
        confirm_timeout_s=timeout_s,
    )
    hold_ms = max(timeout_s * 1000, reading_ms(cfg, spoken_msg))
    try:
        _deliver_answer(cfg, event, spoken_msg, said_line, hold_ms=hold_ms,
                        confirm=True, by_voice=by_voice, bug_id=bid)
    except Exception:
        try:
            overlay("error", text=spoken_msg, heard=said_line, hold=4500, bug_id=bid or None)
        except Exception:
            pass


def _recover_from_crash(cfg, exc, *, heard="", window=None, route="", by_voice=False, facts=None):
    """Catch an unhandled runtime exception cleanly without crashing fogg."""
    import traceback
    err_str = f"{type(exc).__name__}: {exc}"
    tb_txt = traceback.format_exc()
    report = record_bug_report(
        cfg, kind="bug", error=err_str, error_type=type(exc).__name__,
        heard=heard, window=window, route=route, traceback_text=tb_txt,
    )
    event = {
        "heard": heard,
        "window": window if isinstance(window, dict) else {},
        "did": [{"route": route or "error", "error": err_str}],
        "error": err_str,
        **(facts or {}),
    }
    _deliver_failure_gracefully(
        cfg, event, report, "Sorry, I hit a bug. Want to report it?",
        said_line=_said_line(cfg, heard) if isinstance(cfg, dict) else None,
        by_voice=by_voice,
    )
    try:
        log_event(**event)
    except Exception:
        pass
    return event


def bug_report_run(cfg, op="", notes="", target="", bug_id="", dry=False):
    """Voice & CLI handler for 1-click bug reporting via GitHub, T3 Code, or clipboard."""
    import shutil
    act = str(op or "").strip().lower()
    tgt = str(target or "").strip().lower()
    if not act:
        act = tgt if tgt in ("t3", "github", "copy", "status", "clear", "open", "submit", "report") else "open"
    if act in ("fix", "evolve", "t3code", "t3_code") or tgt in ("t3", "t3code", "t3_code"):
        act = "t3"
    elif act in ("issue", "gh") or tgt in ("github", "issue", "gh"):
        act = "github"
    elif act in ("last", "latest", "check", "list"):
        act = "status"
    elif act in ("reset", "delete"):
        act = "clear"
    elif act in ("submit", "report"):
        act = "open"

    rep = find_bug_report(bug_id)
    clean_notes = str(notes or "").strip()

    if act == "status":
        if not rep:
            return _ans("No recent bugs or timeouts recorded.")
        st = " (already reported)" if rep.get("status") == "reported" else ""
        return _ans(f"Last issue at {rep.get('time', 'recently')}: {rep.get('summary', 'unknown error')}{st}.",
                    bug_report_id=rep.get("id", ""), bug_report_action="status")

    if act == "clear":
        if not dry:
            clear_bug_reports()
        return _ans("Would clear saved bug reports." if dry else "Cleared saved bug reports.",
                    bug_report_action="clear")

    if act == "copy":
        if not rep and not clean_notes:
            return _ans("No recent bug report to copy.")
        md = format_bug_report_markdown(rep, notes=clean_notes)
        if not dry:
            write_clipboard(md)
            if rep and rep.get("id"):
                mark_bug_reported(rep["id"], via="clipboard")
        return _ans("Would copy the bug report." if dry else "Copied the bug report to your clipboard.",
                    bug_report_id=(rep or {}).get("id", ""), bug_report_action="copy")

    # 1-click default: route straight to T3 Code in dev mode ([self_improve] enabled = true)
    # when a bug/note exists, otherwise open a pre-filled redacted GitHub issue.
    auto_target = False
    if act == "open":
        if self_improve_enabled(cfg) and (rep or clean_notes):
            act = "t3"
            auto_target = True
        else:
            act = "github"

    if act == "t3":
        if not rep and not clean_notes:
            return _ans("No recent bug recorded. Say what went wrong or run 'fogg bug github'.")
        if dry:
            return _ans(f"Would send bug report to T3 Code: {(rep or {}).get('summary') or clean_notes}",
                        bug_report_id=(rep or {}).get("id", ""), bug_report_action="t3")
        try:
            submit_bug_to_t3(cfg, rep, notes=clean_notes,
                             summary_override="" if rep else clean_notes[:90])
            return _ans("Sent the bug report to T3 Code to investigate and fix.",
                        bug_report_id=(rep or {}).get("id", ""), bug_report_action="t3")
        except (Problem, OSError):
            if not auto_target:
                raise
            act = "github"

    url = build_github_issue_url(rep, notes=clean_notes,
                                 summary_override="" if rep else (clean_notes[:90] or "Bug report"))
    if dry:
        return _ans(f"Would open GitHub issue: {url[:80]}",
                    bug_report_id=(rep or {}).get("id", ""), bug_report_action="github")
    browser = shutil.which("omarchy-launch-browser") or shutil.which("xdg-open")
    if not browser:
        write_clipboard(url)
        return _ans("No browser found; copied the GitHub issue link to your clipboard.",
                    bug_report_id=(rep or {}).get("id", ""), bug_report_action="github")
    spawn([browser, url])
    if rep and rep.get("id"):
        mark_bug_reported(rep["id"], via="github")
    return _act("Opened GitHub issue.", silent=True, bug_report_id=(rep or {}).get("id", ""), bug_report_action="github")


def _parse_bug_cli_args(rest):
    bid, notes_parts = "", []
    i = 0
    while i < len(rest):
        tok = str(rest[i])
        if tok == "--bug" and i + 1 < len(rest):
            bid = str(rest[i + 1])
            i += 2
            continue
        if tok.startswith("--bug="):
            bid = tok.split("=", 1)[1]
            i += 1
            continue
        if not bid and tok.startswith("bug-"):
            bid = tok
        else:
            notes_parts.append(tok)
        i += 1
    return bid, " ".join(notes_parts).strip()


def cmd_bug(argv):
    """fogg bug [open [--bug ID] | list [N] | show [ID] | copy [ID] | t3 [ID] | github [ID] | clear]"""
    usage = "Usage: fogg bug [open [--bug ID] | list [N] | show [ID] | copy [ID] | t3 [ID] | github [ID] | clear]"
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    has_sub = bool(argv) and (argv[0] in ("-h", "--help") or not argv[0].startswith("-"))
    what = argv[0].lower() if has_sub else "open"
    rest = argv[1:] if has_sub else list(argv)
    if what in ("-h", "--help", "help"):
        print(usage)
        return 0
    if what == "list":
        n = int(rest[0]) if rest and rest[0].isdigit() else 10
        items = load_bug_reports(limit=n)
        if not items:
            print("No saved bug reports.")
            return 0
        for item in items:
            st = item.get("status", "open")
            print(f"{item.get('id', '-')}  [{item.get('kind', 'bug'):7}]  {item.get('time', '')}  ({st})  {item.get('summary', '')}")
        return 0
    if what == "show":
        bid, _ = _parse_bug_cli_args(rest)
        if not bid and rest:
            bid = rest[0]
        rep = find_bug_report(bid)
        if not rep:
            print("No saved bug reports.")
            return 0
        print(format_bug_report_markdown(rep))
        return 0
    if what in ("open", "submit", "report", "copy", "t3", "github", "clear", "status"):
        bid, notes = _parse_bug_cli_args(rest)
        try:
            res = bug_report_run(cfg, op=what, bug_id=bid, notes=notes)
        except Problem as e:
            print(e, file=sys.stderr)
            overlay("error", text=str(e), hold=2600)
            return 1
        msg = res.get("answer") or res.get("label") or ""
        if msg:
            print(msg)
        if what in ("open", "submit", "report", "github", "t3"):
            act = res.get("bug_report_action")
            toast = "Sent to T3 Code" if act == "t3" else (msg or "Opened GitHub issue")
            overlay("done", text=toast, hold=1800)
        return 0
    print(usage, file=sys.stderr)
    return 1


def cmd_keys(cfg, argv):
    """fogg keys [status | install | remove | snippet | active-press <deactivate|interrupt|toggle> | double-tap <mute_voice|command|off|toggle> | double-ms <ms> | tap-ms <ms>]"""
    op = (argv[0] if argv else "status").strip().lower()
    if op in ("install", "remove", "snippet"):
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb
        if op == "snippet":
            if os.path.isfile(ui_onb.HYPR_BINDINGS_LUA_PATH):
                snip = ui_onb.hyprland_lua_binding_snippet()
            elif os.path.isfile(ui_onb.HYPR_MAIN_LUA_PATH) or os.path.isfile(ui_onb.HYPR_FOGG_LUA_PATH):
                snip = ui_onb.hyprland_standalone_lua_binding_snippet()
            else:
                snip = ui_onb.hyprland_binding_snippet()
            print(snip.rstrip())
            return 0
        if IS_DEV_SANDBOX and "--force" not in argv:
            print("Skipped in dev sandbox (pass --force to modify live Hyprland bindings).")
            return 0
        reload_hypr = "--no-reload" not in argv
        if op == "install":
            res = ui_onb.install_hyprland_binding(reload_hypr=reload_hypr)
            short_p = str(res.get("path") or "").replace(os.path.expanduser("~"), "~", 1)
            status_lbl = "already present in" if res.get("already_present") else "installed to"
            src_short = str(res.get("source_path") or "").replace(os.path.expanduser("~"), "~", 1)
            extra = f" (loaded from {src_short})" if (res.get("source_added") and src_short) else ""
            print(f"Hyprland keybindings {status_lbl} {short_p}{extra}.")
            if res.get("source_skipped") and res.get("source_hint"):
                print(f"Note: {res['source_hint']}")
            if res.get("reload_error"):
                print(f"Warning: hyprctl reload failed: {res['reload_error']}", file=sys.stderr)
            return 0
        rem = ui_onb.remove_hyprland_binding(reload_hypr=reload_hypr)
        if rem.get("removed"):
            short_ps = ", ".join(p.replace(os.path.expanduser("~"), "~", 1) for p in rem["paths"])
            print(f"Removed Fogg keybindings from {short_ps}.")
        else:
            print("No Fogg Hyprland keybindings found.")
        return 0
    val = " ".join(argv[1:]).strip() if len(argv) > 1 else ""
    res = activation_key_run(cfg, op=op, value=val, dry=False)
    if res.get("label"):
        print(res["label"])
    return 0


VOICE_SPEAKER_CATALOG = (
    {"id": "af_bella", "name": "Bella", "region": "US", "gender": "Female", "flagship": True},
    {"id": "af_heart", "name": "Heart", "region": "US", "gender": "Female", "flagship": False},
    {"id": "af_nicole", "name": "Nicole", "region": "US", "gender": "Female", "flagship": False},
    {"id": "af_sarah", "name": "Sarah", "region": "US", "gender": "Female", "flagship": False},
    {"id": "af_sky", "name": "Sky", "region": "US", "gender": "Female", "flagship": False},
    {"id": "am_michael", "name": "Michael", "region": "US", "gender": "Male", "flagship": False},
    {"id": "am_fenrir", "name": "Fenrir", "region": "US", "gender": "Male", "flagship": False},
    {"id": "am_echo", "name": "Echo", "region": "US", "gender": "Male", "flagship": False},
    {"id": "am_eric", "name": "Eric", "region": "US", "gender": "Male", "flagship": False},
    {"id": "am_liam", "name": "Liam", "region": "US", "gender": "Male", "flagship": False},
    {"id": "am_onyx", "name": "Onyx", "region": "US", "gender": "Male", "flagship": False},
    {"id": "am_puck", "name": "Puck", "region": "US", "gender": "Male", "flagship": False},
    {"id": "bf_emma", "name": "Emma", "region": "UK", "gender": "Female", "flagship": False},
    {"id": "bf_isabella", "name": "Isabella", "region": "UK", "gender": "Female", "flagship": False},
    {"id": "bm_george", "name": "George", "region": "UK", "gender": "Male", "flagship": False},
    {"id": "bm_lewis", "name": "Lewis", "region": "UK", "gender": "Male", "flagship": False},
    {"id": "bm_fable", "name": "Fable", "region": "UK", "gender": "Male", "flagship": False},
)


def _providers_snapshot(cfg):
    """Build compact provider + model preset catalog for inline bar-widget switching."""
    p = _providers()
    active_prov = provider_of(cfg)
    out = []
    for pid in p.PROVIDER_ORDER:
        spec = p.PROVIDERS[pid]
        ps = provider_settings(cfg, pid)
        ks = provider_key_status(cfg, pid)
        cur_model = str(ps.get("model") or spec.get("default_model") or "").strip()
        presets = []
        seen = set()
        for lbl, mid in spec.get("presets", ())[:6]:
            mid_s = str(mid or "").strip()
            if not mid_s or mid_s in seen:
                continue
            seen.add(mid_s)
            presets.append({"id": mid_s, "label": str(lbl or mid_s)})
        if cur_model and cur_model not in seen:
            presets.insert(0, {"id": cur_model, "label": cur_model})
        out.append({
            "id": pid,
            "label": str(spec.get("label") or pid),
            "short_label": str(spec.get("short_label") or spec.get("label") or pid),
            "model": cur_model,
            "active": pid == active_prov,
            "ready": (not bool(ks.get("needs_key"))) or bool(ks.get("configured")),
            "needs_key": bool(ks.get("needs_key")),
            "key_configured": bool(ks.get("configured")),
            "presets": presets,
        })
    return out


_STATUS_CACHE_TTL_S = 120.0


def _status_cache_path():
    return os.path.join(RUN, "status_cache.json")


def _file_mtime_ns(filepath):
    if not filepath:
        return 0
    try:
        return os.stat(filepath).st_mtime_ns
    except OSError:
        return 0


def _status_cache_signature(cfg):
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    m_cfg = cfg.get("model", {}) if isinstance(cfg, dict) else {}
    prov = provider_of(cfg)
    prov_tbl = m_cfg.get(prov) if isinstance(m_cfg.get(prov), dict) else {}
    return [
        _file_mtime_ns(cfg.get("_path") if isinstance(cfg, dict) else ""),
        _file_mtime_ns(HYPR_BINDINGS_LUA),
        _file_mtime_ns(HYPR_FOGG_LUA),
        _file_mtime_ns(HYPR_FOGG_CONF),
        _file_mtime_ns(HYPR_BINDINGS_CONF),
        prov,
        str(prov_tbl.get("model") or ""),
        str(w_cfg.get("barge_in", "auto")),
        str(w_cfg.get("device", "auto")),
    ]


def _read_status_cache(cfg, *, max_age_s=_STATUS_CACHE_TTL_S):
    data = _read_json(_status_cache_path(), default=None)
    if not isinstance(data, dict):
        return None
    ts = float(data.get("ts") or 0.0)
    if (time.time() - ts) > max_age_s:
        return None
    if data.get("sig") != _status_cache_signature(cfg):
        return None
    fields = data.get("fields")
    return fields if isinstance(fields, dict) else None


def _write_status_cache(cfg, fields):
    try:
        os.makedirs(RUN, mode=0o700, exist_ok=True)
        _write_json_atomic(_status_cache_path(), {
            "ts": time.time(),
            "sig": _status_cache_signature(cfg),
            "fields": fields,
        })
    except OSError:
        pass


def status_snapshot(cfg, *, light=False):
    """Fast local status snapshot for the Omarchy bar widget and CLI.

    Batches systemd state checks into a single `systemctl` call and queries
    `hyprctl binds -j` at most once. When `light=True`, reuses a short-lived
    cache for slow-changing fields (keybindings, bindings diagnostics, audio
    AEC/headphone probing, and provider PATH scans) whenever config and
    binding files are unchanged.
    """
    raw_replies = recent_replies(limit=3)
    reply_list = []
    for item in raw_replies:
        txt = str(item.get("text") or "").strip() if isinstance(item, dict) else str(item or "").strip()
        if txt:
            reply_list.append(" ".join(txt.split())[:160])
    reply_text = reply_list[0] if reply_list else ""
    audio_cfg = cfg.get("audio", {}) if isinstance(cfg.get("audio"), dict) else {}
    wake_cfg = cfg.get("wake", {}) if isinstance(cfg.get("wake"), dict) else {}
    vs = voice_settings(cfg)
    sp = speech_settings(cfg)
    ks = keys_settings(cfg)
    ds = dictation_settings(cfg)
    hs = harness_settings(cfg)
    rtasks = tasks_snapshot()
    client = model_client(cfg)
    eff_model = effective_model_status(cfg, primary=client.provider, model=client.model, probe_local=False)
    model_label = (
        f"{eff_model['short_label']} ({eff_model['model']}) · fallback"
        if eff_model["fallback_active"] else client.describe()
    )
    open_bug = latest_bug_report(only_open=True)
    open_bug_id = str(open_bug.get("id") or "") if isinstance(open_bug, dict) else ""
    raw_wake = str(wake_cfg.get("word") or (wake_cfg.get("words") or ["Fogg"])[0] or "Fogg").strip() or "Fogg"
    wake_word_display = "Fogg" if raw_wake.lower() == "fogg" else raw_wake

    cached = _read_status_cache(cfg) if light else None
    if cached is not None:
        act_keys = list(cached.get("activation_keys") or [])
        dict_keys = list(cached.get("dictation_keys") or [])
        broken_binds = list(cached.get("broken_key_bindings") or [])
        bi = dict(cached.get("barge_in") or {"mode": "auto", "active": False, "reason": "off"})
        providers = list(cached.get("providers") or [])
    else:
        act_keys, dict_keys = _detect_activation_and_dictation_keys()
        broken_binds = diagnose_hyprland_fogg_bindings()
        bi = barge_in_status_info(cfg)
        providers = _providers_snapshot(cfg)
        _write_status_cache(cfg, {
            "activation_keys": act_keys,
            "dictation_keys": dict_keys,
            "broken_key_bindings": broken_binds,
            "barge_in": {"mode": bi["mode"], "active": bool(bi["active"]), "reason": bi["reason"]},
            "providers": providers,
        })

    ss_backend, _ = _subtitles_backend_and_url(cfg)
    with _svc_active_batch_scope((STT_UNIT, WAKE_UNIT, VOICE_UNIT, VOICE_INSTALL_UNIT)):
        stt_active = bool(
            _svc_active(STT_UNIT)
            or (stt_transducer_running() if ss_backend != "whisper" else False)
            or stt_userspace_running()
        )
        stt_ready = bool(stt_active or subtitles_endpoint(cfg))
        stt_prog = read_stt_install_progress()
        voice_prog = read_voice_install_progress()
        wake_active = _svc_active(WAKE_UNIT)
        voice_active = _svc_active(VOICE_UNIT)

    setup_missing = []
    if not stt_ready and not stt_prog.get("active") and stt_prog.get("error"):
        setup_missing.append("Speech recognition")
    if broken_binds:
        b0 = broken_binds[0]
        setup_missing.append(f"Talk key ({b0['target']} missing in {os.path.basename(b0['file'])})")
    return {
        "wake_active": wake_active,
        "wake_enabled": wake_enabled(cfg),
        "wake_word": wake_word_display,
        "voice_enabled": voice_enabled(cfg),
        "voice_active": voice_active,
        "voice_installing": bool(voice_prog.get("active")),
        "voice_install_percent": int(voice_prog.get("percent") or 0),
        "voice_install_stage": str(voice_prog.get("stage") or ""),
        "voice_install_label": str(voice_prog.get("label") or ""),
        "voice_install_detail": str(voice_prog.get("detail") or ""),
        "voice_speed": float(vs.get("speed", DEFAULT_VOICE_SPEED)),
        "voice_volume": float(vs.get("volume", 1.0)),
        "voice_name": str(vs.get("speaker") or "").strip(),
        "voice_backend": str(vs.get("backend") or "auto"),
        "voice_speakers": [dict(s) for s in VOICE_SPEAKER_CATALOG],
        "subtitles_enabled": subtitles_enabled(cfg),
        "subtitles_active": stt_active,
        "talkback_enabled": bool(sp["talkback"]),
        "talkback_window_s": int(sp["reply_window_s"]),
        "idle_unload_s": int(sp["idle_unload_s"]),
        "barge_in_mode": bi["mode"],
        "barge_in_active": bool(bi["active"]),
        "barge_in_reason": bi["reason"],
        "stt_ready": stt_ready,
        "stt_installing": bool(stt_prog.get("active")),
        "stt_install_percent": int(stt_prog.get("percent") or 0),
        "stt_install_stage": str(stt_prog.get("stage") or ""),
        "stt_install_label": str(stt_prog.get("label") or ""),
        "stt_install_detail": str(stt_prog.get("detail") or ""),
        "stt_install_error": str(stt_prog.get("error") or ""),
        "setup_needed": bool(setup_missing),
        "setup_missing": setup_missing,
        "broken_key_bindings": broken_binds,
        "pause_other": bool(audio_cfg.get("pause_other", True)),
        "overlay_live": overlay_send({"state": "ping"}),
        "onboarding_completed": onboarding_completed(),
        "model_label": model_label,
        "model_provider": str(client.provider or ""),
        "model_id": str(client.model or ""),
        "model_configured_label": client.describe(),
        "model_effective_label": eff_model["label"],
        "model_effective_provider": eff_model["provider"],
        "model_effective_id": eff_model["model"],
        "model_fallback_active": eff_model["fallback_active"],
        "model_fallback": fallback_setting_of(cfg),
        "model_fallback_ready": eff_model["fallback_candidates"],
        "model_cooldown": eff_model["paused"],
        "providers": providers,
        "last_reply": reply_text[:160],
        "has_last_reply": bool(reply_text),
        "recent_replies": reply_list,
        "has_open_bug": bool(open_bug_id),
        "open_bug_id": open_bug_id,
        "activation_keys": act_keys,
        "activation_key": act_keys[0] if act_keys else "",
        "dictation_keys": dict_keys,
        "dictation_key": dict_keys[0] if dict_keys else "",
        "dictation_enabled": ds["enabled"],
        "dictation_output": ds["output"],
        "active_press": ks["active_press"],
        "double_tap_action": ks["double_tap_action"],
        "tap_ms": ks["tap_ms"],
        "double_ms": ks["double_ms"],
        "running_tasks": rtasks,
        "running_task_count": len(rtasks),
        "focused_task_id": _task_focused_id(),
        "harness_on_interrupt": hs["on_interrupt"],
        "harness_permission_mode": hs["permission_mode"],
        "harness_permissionless": hs["permissionless"],
        "t3_connected": t3_connected(cfg),
        "t3_project": t3_settings(cfg)["project"],
        "t3_project_title": t3_settings(cfg)["project_title"],
        **cached_plugin_update_summary(),
        "env": RUNTIME_ENV,
        "distro": detect_distro(),
        "is_omarchy": is_omarchy(),
        "is_dev_sandbox": IS_DEV_SANDBOX,
        "profile": PROFILE,
        "install_dir": HERE,
        "config_dir": CONFIG_DIR,
        "state_dir": STATE_DIR,
        "run_dir": RUN,
        "data_dir": DATA_DIR,
        "voice_port": DEFAULT_VOICE_PORT,
        "stt_port": DEFAULT_STT_PORT,
    }


def _ensure_plugin_integration_once(cfg=None):
    """Fast-path wrapper for polling callers like `fogg status --json`."""
    if cfg is not None and not os.path.exists(t3_offer_state_path()):
        t3_detect_silently(cfg)
    if IS_DEV_SANDBOX or os.path.isfile("/usr/bin/fogg"):
        return False
    marker = os.path.join(RUN, "plugin_integrated")
    try:
        with open(marker, encoding="utf-8") as fh:
            if fh.read().strip() == HERE:
                return False
    except OSError:
        pass
    changed = ensure_plugin_integration()
    try:
        os.makedirs(RUN, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(HERE)
    except OSError:
        pass
    return changed


def cmd_status(cfg, argv):
    """fogg status [--json] [--light]"""
    import json
    light = "--light" in argv
    if not light:
        _ensure_plugin_integration_once(cfg)
    snap = status_snapshot(cfg, light=light)
    if "--json" in argv:
        if not snap["stt_ready"] and not snap["stt_installing"]:
            if ensure_stt_ready_background(cfg):
                prog = read_stt_install_progress()
                snap["stt_installing"] = bool(prog.get("active"))
                snap["stt_install_percent"] = int(prog.get("percent") or 0)
                snap["stt_install_stage"] = str(prog.get("stage") or "")
                snap["stt_install_label"] = str(prog.get("label") or "")
                snap["stt_install_detail"] = str(prog.get("detail") or "")
        print(json.dumps(snap), flush=True)
        notify_setup_needed_once(snap)
        return 0
    env_label = f"dev sandbox ({snap['install_dir']} · config {snap['config_dir']})" if snap["is_dev_sandbox"] else f"prod ({snap['install_dir']})"
    print(f"environment: {env_label}")
    print(f"overlay:     {'live' if snap['overlay_live'] else 'off'}")
    print(f"wake word:   {'on' if snap['wake_active'] else 'off'}")
    print(f"voice:       {'on' if snap['voice_enabled'] else 'off'} (service {'active' if snap['voice_active'] else 'inactive'})")
    print(f"subtitles:   {'on' if snap['subtitles_enabled'] else 'off'} (service {'active' if snap['subtitles_active'] else 'inactive'})")
    print(f"talkback:    {'on (' + str(snap['talkback_window_s']) + 's)' if snap['talkback_enabled'] else 'off'}")
    print(f"barge-in:    {snap['barge_in_mode']} ({'active' if snap['barge_in_active'] else 'inactive'})")
    print(f"pause media: {'on' if snap['pause_other'] else 'off'}")
    model_line = (
        f"{snap['model_effective_label']} [fallback from {snap['model_configured_label']}]"
        if snap.get("model_fallback_active") else snap["model_label"]
    )
    print(f"model:       {model_line}")
    fb_mode = snap.get("model_fallback", "auto")
    fb_ready = snap.get("model_fallback_ready") or []
    if fb_mode == "off":
        fb_txt = "off"
    elif fb_mode == "auto":
        fb_txt = f"auto ({', '.join(fb_ready)})" if fb_ready else "auto (none ready)"
    else:
        fb_txt = ", ".join(fb_mode) if isinstance(fb_mode, list) else str(fb_mode)
    if snap.get("model_cooldown"):
        fb_txt += f" · primary paused ({snap['model_cooldown'].get('kind') or 'cooldown'})"
    print(f"fallback:    {fb_txt}")
    act_keys = snap.get("activation_keys") or []
    print(f"activation:  {', '.join(act_keys) if act_keys else 'not bound'}")
    dict_keys = snap.get("dictation_keys") or []
    dict_out = str(snap.get("dictation_output") or "type")
    print(f"dictation:   {', '.join(dict_keys) if dict_keys else 'not bound'} ({dict_out})")
    print(f"tasks:       {snap['running_task_count']} running (on interrupt: {snap['harness_on_interrupt']})")
    t3_lbl = (
        f"connected ({snap['t3_project_title']})"
        if snap.get("t3_connected")
        else "not connected (local harness)"
    )
    print(f"t3 code:     {t3_lbl}")
    return 0


def cmd_overlay():
    if not overlay_claim():
        return 0  # this runtime directory already has its overlay
    # The overlay binds the socket this install talks to: the dev sandbox's when
    # run from a checkout, and never the installed overlay's.
    os.environ["FOGG_RUNTIME_DIR"] = RUN
    os.environ["FOGG_BIN"] = fogg_executable()
    try:
        software = bool(load_config().get("overlay", {}).get("software", False))
    except Problem:
        software = False
    if not software:
        try:
            software = bool(detect_gpu_info().get("software_only", False))
        except Exception:
            software = False
    if software:
        # Draw on the CPU when configured or on software-only/VM GPUs, and signal
        # SparkOverlay.qml to throttle frame & canvas redraws to stay cool.
        os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"
        os.environ["FOGG_SOFTWARE_RENDER"] = "1"
        mesa = "/usr/share/glvnd/egl_vendor.d/50_mesa.json"
        if os.path.exists(mesa):
            os.environ["__EGL_VENDOR_LIBRARY_FILENAMES"] = mesa
    qs_bin = find_quickshell_bin()
    if not qs_bin:
        raise Problem(f"Quickshell (qs) not found: {pkg_install_hint('quickshell', aur=True, nix_attr='quickshell')}")
    os.execvp(qs_bin, [qs_bin, "-p", os.path.join(HERE, "overlay")])


_HELP_COL_WIDTH = 13

# (section_title, [(display, summary, usage_lines, notes, keys), ...])
HELP_SECTIONS = (
    (
        "Core",
        (
            (
                "down | up",
                "Push-to-talk key down/up (tap to toggle, double-tap to mute)",
                ("fogg down", "fogg up"),
                "Bind both to your activation key (default: Right Alt). Pressing while active dismisses; double-tapping mutes or unmutes spoken voice.",
                ("down", "up"),
            ),
            (
                "toggle",
                "Toggle listening on/off (double-tap to mute voice)",
                ("fogg toggle",),
                "",
                ("toggle",),
            ),
            (
                "cancel",
                "Stop listening and drop any turn in flight",
                ("fogg cancel",),
                "",
                ("cancel",),
            ),
            (
                "dictate",
                "Speech-to-text dictation at cursor (raw or clean)",
                (
                    "fogg dictate down | up | toggle | cancel",
                    "fogg dictate output [type | clipboard]",
                    "fogg dictate clean [on | off | toggle | status | profile <NAME> | mode <MODE> | test TEXT...]",
                    "fogg dictate status",
                ),
                "Raw zero-LLM dictation by default (Left Alt). Enable `fogg dictate clean on` for opt-in app-aware filler/self-correction polish.",
                ("dictate",),
            ),
            (
                "say",
                "Act on text as if spoken (-n to dry-run)",
                ("fogg say [-n] WORDS...",),
                "Options:\n  -n, --dry-run   Show what would happen without acting",
                ("say",),
            ),
            (
                "do",
                "Run a route directly without the model (-n to dry-run)",
                ("fogg do [-n] ROUTE [NAME=VALUE...]",),
                "Run `fogg routes` to list available routes. Pass -n to dry-run.",
                ("do",),
            ),
        ),
    ),
    (
        "Setup & Config",
        (
            (
                "init",
                "One-step terminal setup (STT, keys, model, voice)",
                ("fogg init [--yes] [--no-tutorial] [--no-voice] [--skip-keys] [--model-only]",),
                "",
                ("init",),
            ),
            (
                "tutorial",
                "Interactive orb voice tour (alias: setup)",
                ("fogg tutorial [--window | --cli | --reset | --status]",),
                "Alias: fogg setup",
                ("tutorial", "setup"),
            ),
            (
                "settings",
                "Open the graphical settings window",
                ("fogg settings [--page NAME]",),
                "",
                ("settings",),
            ),
            (
                "model",
                "Switch LLM provider/model and manage API keys",
                (
                    "fogg model [status | list | test]",
                    "fogg model use PROVIDER [MODEL]",
                    "fogg model key status [PROVIDER] | set PROVIDER [KEY] | clear PROVIDER",
                ),
                "",
                ("model",),
            ),
            (
                "config",
                "Read, set, sync, or reset config.toml",
                (
                    "fogg config path | sync | reset",
                    "fogg config get SECTION.KEY",
                    "fogg config set SECTION.KEY VALUE",
                ),
                "",
                ("config",),
            ),
            (
                "keys",
                "Inspect or configure activation key behavior",
                (
                    "fogg keys [status]",
                    "fogg keys active-press <deactivate | interrupt | toggle>",
                    "fogg keys double-tap <mute_voice | command | off | toggle>",
                    "fogg keys double-ms <ms> | tap-ms <ms>",
                ),
                "",
                ("keys",),
            ),
            (
                "vocab",
                "Manage custom words, repo auto-hotwords, and STT replacements",
                (
                    "fogg vocab [list | test TEXT...]",
                    "fogg vocab repo [status | scan [PATH] | on | off]",
                    "fogg vocab add WORD... | remove WORD...",
                    "fogg vocab replace MISHEARD CANONICAL | unreplace MISHEARD",
                ),
                "",
                ("vocab",),
            ),
        ),
    ),
    (
        "Voice & Services",
        (
            (
                "wake",
                "Hands-free wake word (on, off, status, heard)",
                (
                    "fogg wake on | off | status | heard",
                    "fogg wake barge-in [on | off | auto | toggle | status]",
                ),
                "",
                ("wake",),
            ),
            (
                "voice",
                "Spoken replies and local Kokoro TTS service",
                (
                    "fogg voice on | off | mute | unmute | toggle",
                    "fogg voice install | start | stop | restart | unload | idle | status",
                    "fogg voice test [-n] [TEXT...]",
                ),
                "",
                ("voice",),
            ),
            (
                "gpu-idle",
                "Idle-unload timeout for GPU voice models (Whisper & Kokoro)",
                ("fogg gpu-idle [status | never | unload | DURATION]",),
                "Examples:\n  fogg gpu-idle 5m\n  fogg gpu-idle never\n  fogg gpu-idle unload",
                ("gpu-idle",),
            ),
            (
                "mute",
                "Mute or unmute spoken voice (alias: unmute)",
                ("fogg mute [on | off | toggle | status]",),
                "Alias: fogg unmute (same as `fogg mute off`)",
                ("mute", "unmute"),
            ),
            (
                "subtitles",
                "Live Whisper subtitles service",
                ("fogg subtitles on | off | install | start | stop | restart | status",),
                "",
                ("subtitles",),
            ),
            (
                "talkback",
                "Post-reply listening window after Fogg speaks",
                ("fogg talkback [on | off | toggle | status | SECONDS]",),
                "",
                ("talkback",),
            ),
            (
                "audio",
                "MPRIS media pause/resume, default player, echo cancel",
                (
                    "fogg audio status | pause | resume | restore",
                    "fogg audio music [status | list | set PLAYER]",
                    "fogg audio aec [ARGS...] | verify [ARGS...]",
                ),
                "",
                ("audio",),
            ),
            (
                "listen",
                "Run the wake-word listener in the foreground",
                ("fogg listen [-v] [-n]",),
                "Options:\n  -v   Print what was heard and how it was classified\n  -n   Dry run (act on nothing)",
                ("listen",),
            ),
            (
                "overlay",
                "Run the standalone spark overlay",
                ("fogg overlay",),
                "",
                ("overlay",),
            ),
            (
                "tray",
                "Run or manage the standalone system tray icon",
                (
                    "fogg tray [run | start | stop | restart | status]",
                    "fogg tray icon [monochrome | color | toggle | status]",
                ),
                "",
                ("tray",),
            ),
        ),
    ),
    (
        "Diagnostics",
        (
            (
                "status",
                "Live status snapshot (--json)",
                ("fogg status [--json]",),
                "",
                ("status",),
            ),
            (
                "updates",
                "Check, preview, or toggle release update alerts",
                ("fogg updates [status | check | preview [HOOK...] | dismiss | on | off]",),
                "Checks release tags via `git ls-remote --tags` once a day and shows the release hook from `releases.json` (zero telemetry; opt-out with `fogg updates off`).",
                ("updates",),
            ),
            (
                "check",
                "Verify STT, TTS, model, and keybindings",
                ("fogg check",),
                "",
                ("check",),
            ),
            (
                "routes",
                "List configured speech routes",
                ("fogg routes",),
                "",
                ("routes",),
            ),
            (
                "log",
                "Show recent heard phrases and where they went",
                ("fogg log [N]",),
                "",
                ("log",),
            ),
            (
                "bug",
                "Inspect, copy, or file bug reports",
                (
                    "fogg bug [open [--bug ID] | list [N] | clear]",
                    "fogg bug show [ID] | copy [ID] | t3 [ID] | github [ID]",
                ),
                "",
                ("bug",),
            ),
        ),
    ),
    (
        "Skills & Agent",
        (
            (
                "harness",
                "Run or inspect the general voice agent",
                (
                    "fogg harness status | reset | log",
                    "fogg harness permissions [ask | permissionless | status]",
                    "fogg harness run [-n] [--new] TASK...",
                ),
                "",
                ("harness",),
            ),
            (
                "task",
                "List, open in T3 Code, cancel, or configure background tasks",
                (
                    "fogg task list",
                    "fogg task open [ID | NAME]",
                    "fogg task cancel [ID | NAME | all]",
                    "fogg task mode [background | abort | toggle | status]",
                ),
                "",
                ("task",),
            ),
            (
                "t3",
                "Connect Fogg tasks with T3 Code (watch & steer live threads)",
                (
                    "fogg t3 status [--json]",
                    "fogg t3 connect [--project PATH|ID] [--title TITLE] [--provider P] [--model M]",
                    "fogg t3 disconnect",
                    "fogg t3 open [ID | THREAD_ID]",
                ),
                "When connected, Fogg runs voice agent tasks as live T3 Code threads.\nWhen disconnected (or if T3 Code is offline), Fogg falls back to the local harness.",
                ("t3",),
            ),
            (
                "memory",
                "Inspect, search, drop, or clear 3-tier task memory",
                (
                    "fogg memory status [--json] | list",
                    "fogg memory search [--limit N] QUERY...",
                    "fogg memory drop [ID | all]",
                    "fogg memory clear [--working | --archive | --all]",
                ),
                "",
                ("memory",),
            ),
            (
                "vision",
                "Capture focused window or screen and ask about it",
                (
                    "fogg vision status",
                    "fogg vision capture [--scope window|screen|all] [--out PATH]",
                    "fogg vision ask [--scope ...] [--copy | --type] [-n] QUESTION...",
                ),
                "",
                ("vision",),
            ),
            (
                "clipboard",
                "Read, write, or transform clipboard/selection text",
                (
                    "fogg clipboard get [--primary] | set TEXT... | last [N] [--print]",
                    "fogg clipboard ask [--primary] [--copy | --type] [-n] TASK...",
                ),
                "",
                ("clipboard",),
            ),
            (
                "copy",
                "Copy Fogg's last reply (or Nth reply) to clipboard",
                ("fogg copy [N | --list [N]] [--heard] [--print] [--quiet]",),
                "",
                ("copy",),
            ),
            (
                "history",
                "Open or print the chat history of what you said and Fogg replied",
                ("fogg history [open | list [N] | --json [N]]",),
                "",
                ("history",),
            ),
            (
                "web",
                "Fast spoken web or weather lookup",
                ("fogg web [-n] [--weather [PLACE]] QUERY...",),
                "",
                ("web",),
            ),
            (
                "windows",
                "List, focus, move, or close Hyprland windows",
                (
                    "fogg windows list [QUERY] | focus QUERY | close [QUERY]",
                    "fogg windows move WORKSPACE [QUERY]",
                ),
                "",
                ("windows",),
            ),
            (
                "device",
                "Control audio output, mic, brightness, DND, Bluetooth",
                (
                    "fogg device audio [list | NAME]",
                    "fogg device mic [on | off | toggle | status]",
                    "fogg device brightness [up | down | N% | on | off | status]",
                    "fogg device dnd [on | off | toggle | status | dismiss]",
                    "fogg device bluetooth [list | on | off | connect NAME | disconnect NAME]",
                ),
                "",
                ("device",),
            ),
            (
                "notes",
                "Personal quick notes and scratchpad",
                ("fogg notes list [QUERY] | add [--tag TAG] TEXT... | delete [QUERY] | clear",),
                "",
                ("notes",),
            ),
            (
                "timer",
                "Spoken countdown timers",
                ("fogg timer set DURATION [LABEL...] | status | cancel [LABEL | all]",),
                "",
                ("timer",),
            ),
            (
                "watch",
                "Watch a process, port, or file and announce when done",
                (
                    "fogg watch list | cancel [ID | NAME | all]",
                    "fogg watch process TARGET | port PORT [--down]",
                    "fogg watch file PATH [--exists | --stable | --gone]",
                ),
                "",
                ("watch",),
            ),
            (
                "logs",
                "Inspect journalctl, Steam/Proton, or Fogg logs",
                ("fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T] [--ask QUESTION]",),
                "",
                ("logs",),
            ),
            (
                "evolve",
                "Dev self-improvement mode (T3 Code & learned rules)",
                (
                    "fogg evolve on | off | status | rules | clear | thread | reset | log",
                    "fogg evolve now [--new] [--terminal] [--logs] [--title TITLE] REQUEST...",
                    "fogg evolve cancel [ID | all] | forget PATTERN | all",
                ),
                "",
                ("evolve",),
            ),
            (
                "metadata",
                "Open the GTK4 plugin & release metadata editor (dev repo)",
                ("fogg metadata [--page listing|bar|releases|preview|packaging|docs] [--repo PATH]",),
                "Edits manifest.json, releases.json, preview.png, pkgbuild/PKGBUILD, and root docs in your local Fogg git checkout.",
                ("metadata",),
            ),
        ),
    ),
    (
        "Overlay & Scripting",
        (
            (
                "show",
                "Display text above the spark (--heard, --done, --error)",
                ("fogg show [--heard | --done | --error] [--for SECONDS] TEXT...",),
                "Options:\n  --heard         Show as heard speech with the thinking ring\n  --done          Show as a completed result\n  --error         Show as an error\n  --for SECONDS   How long the line stays visible",
                ("show",),
            ),
            (
                "hide",
                "Dismiss the spark overlay",
                ("fogg hide",),
                "",
                ("hide",),
            ),
            (
                "hud",
                "Pin a click-through HUD (maps, pins, notes) over games/apps",
                (
                    "fogg hud show [--image PATH] [--title T] [--position POS] [--opacity 0.75] [--width 380] [--zoom 1.0] [--focus X,Y] [--pin SPEC] [--path SPEC] [--item TEXT] [--text TEXT] [--json FILE|JSON|-]",
                    "fogg hud set [--opacity V] [--zoom Z] [--focus X,Y] [--position POS] ... | hide | toggle | clear | status [--json]",
                    "fogg hud pin X,Y[:LABEL[:COLOR[:KIND[:YAW]]]] [--focus] | unpin ID|LABEL|all | path SPEC | item add|check|uncheck|toggle|remove|clear ...",
                    "fogg hud stream [--no-persist] | cache-dir",
                ),
                "Renders on Wayland WlrLayer.Overlay (namespace fogg-hud) with zero keyboard focus and 100% click-through input.\nPositions: top-right, top-left, bottom-right, bottom-left, top-center, bottom-center, center.",
                ("hud",),
            ),
            (
                "speak",
                "Play a WAV file through the spark with captions",
                ("fogg speak [-n] WAV [TEXT...]",),
                "Stops at once (exit 2) on talk-key press or wake-word barge-in. Pass -n for visual-only animation.",
                ("speak",),
            ),
            (
                "note",
                "Set temporary context for follow-up replies",
                ("fogg note [--for SECONDS] [TEXT...]",),
                "Defaults to 600s; omit TEXT to clear active context.",
                ("note",),
            ),
            (
                "announce",
                "Speak/show an async update once Fogg is idle",
                ("fogg announce [--quiet] [--no-log] [--heard LABEL] TEXT...",),
                "",
                ("announce",),
            ),
        ),
    ),
)

_HELP_INDEX = {
    key: entry
    for _section, entries in HELP_SECTIONS
    for entry in entries
    for key in entry[4]
}


def _help_cmd_txt(text, *, color=True):
    return f"\x1b[36m{text}\x1b[0m" if color else text


def format_help(cmd=None, *, color=False):
    """Render top-level `fogg help` or focused `fogg help <command>` text."""
    if cmd is not None:
        entry = _HELP_INDEX.get(str(cmd).strip().lower())
        if entry is None:
            return None
        display, summary, usage_lines, notes, _keys = entry
        lines = [
            f"{_bold_txt(f'fogg {display}', color=color)} — {summary}",
            "",
            _bold_txt("Usage:", color=color),
            *(f"  {u}" for u in usage_lines),
        ]
        if notes:
            lines.append("")
            for nline in notes.splitlines():
                if nline and not nline.startswith(" ") and nline.endswith(":"):
                    lines.append(_bold_txt(nline, color=color))
                else:
                    lines.append(nline)
        return "\n".join(lines)

    lines = [
        f"{_bold_txt('Fogg', color=color)} — voice layer for Omarchy & Hyprland",
        "",
        _bold_txt("Usage:", color=color),
        "  fogg <command> [args...]",
        "  fogg help <command>",
    ]
    for section, entries in HELP_SECTIONS:
        lines.append("")
        lines.append(_bold_txt(f"{section}:", color=color))
        for display, summary, _usage, _notes, _keys in entries:
            pad = " " * max(2, _HELP_COL_WIDTH - len(display))
            lines.append(f"  {_help_cmd_txt(display, color=color)}{pad}{summary}")
    lines.append("")
    lines.append(_dim_txt("Run `fogg help <command>` or `fogg <command> --help` for full usage.", color=color))
    return "\n".join(lines)


def _print_unknown_command(cmd, *, err_fn=None):
    import difflib
    write_err = err_fn or (lambda msg: print(msg, file=sys.stderr))
    write_err(f"Unknown command: {cmd}")
    matches = difflib.get_close_matches(str(cmd).strip().lower(), sorted(_HELP_INDEX), n=1, cutoff=0.6)
    if matches:
        write_err(f"Did you mean: {matches[0]}?")
    write_err("Run `fogg help` for available commands.")


def cmd_help(argv, *, output_fn=print, err_fn=None):
    color = _term_use_color(output_fn)
    if not argv or argv[0] in ("-h", "--help", "help"):
        output_fn(format_help(color=color))
        return 0
    txt = format_help(argv[0], color=color)
    if txt is not None:
        output_fn(txt)
        return 0
    _print_unknown_command(argv[0], err_fn=err_fn)
    return 1


def cmd_talkback(cfg, argv):
    """fogg talkback [on | off | toggle | status | SECONDS]"""
    arg = str(argv[0]).strip() if argv else "status"
    extra = str(argv[1]).strip() if len(argv) > 1 else None
    low = arg.lower()
    if low in ("on", "off", "toggle", "status", "enable", "disable", "true", "false"):
        res = talkback_run(cfg, state=low, seconds=extra, dry=False)
    else:
        res = talkback_run(cfg, state="", seconds=arg, dry=False)
    print(res.get("answer") or res.get("label") or "")
    return 0


def cmd_gpu_idle(cfg, argv):
    """fogg gpu-idle [status | never | unload | DURATION]"""
    if not argv:
        res = gpu_idle_timeout_run(cfg, op="status", dry=False)
    else:
        low = str(argv[0]).strip().lower()
        if low in ("status", "get", "show", "check"):
            res = gpu_idle_timeout_run(cfg, op="status", dry=False)
        elif low in ("never", "off", "disable", "disabled"):
            res = gpu_idle_timeout_run(cfg, op="never", dry=False)
        elif low in ("unload", "now", "free"):
            res = gpu_idle_timeout_run(cfg, op="unload", dry=False)
        elif low == "set":
            res = gpu_idle_timeout_run(cfg, op="set", duration=" ".join(argv[1:]).strip() or None, dry=False)
        else:
            res = gpu_idle_timeout_run(cfg, op="set", duration=" ".join(argv).strip(), dry=False)
    print(res.get("answer") or res.get("label") or "")
    return 0


_UPDATE_HOOK_MAX_LEN = 180
_REMOTE_RELEASES_MAX_BYTES = 65536


def updates_settings(cfg=None):
    u = (cfg or {}).get("updates", {}) if isinstance(cfg, dict) else {}
    return {
        "check": bool(u.get("check", True)),
    }


def updates_state_path():
    return os.path.join(STATE_DIR, "updates.json")


def _parse_semver(raw):
    import re
    s = str(raw or "").strip()
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", s)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _sanitize_release_hook(raw, max_len=_UPDATE_HOOK_MAX_LEN):
    """Normalize a single-line plain-text update hook safe for desktop notifications."""
    import re
    s = str(raw or "")
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    s = s.replace("<", "").replace(">", "")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[: max(1, max_len - 1)].rstrip() + "…"
    return s


def _github_repo_slug(remote):
    """Extract validated `owner/repo` from a GitHub HTTPS or SSH remote URL."""
    import re
    s = str(remote or "").strip()
    if not s:
        return ""
    m = re.fullmatch(
        r"(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?",
        s,
    )
    if not m:
        return ""
    slug = m.group(1)
    if ".." in slug:
        return ""
    return slug


def _parse_releases_manifest(data):
    """Parse `releases.json` into `{ 'X.Y.Z': {'hook': str, 'notify': bool} }`."""
    if not isinstance(data, dict):
        return {}
    raw_map = data.get("releases") if isinstance(data.get("releases"), dict) else data
    out = {}
    for k, v in raw_map.items():
        sv = _parse_semver(k)
        if sv is None:
            continue
        ver = f"{sv[0]}.{sv[1]}.{sv[2]}"
        if isinstance(v, str):
            hook = _sanitize_release_hook(v)
            notify = bool(hook)
        elif isinstance(v, dict):
            hook = _sanitize_release_hook(v.get("hook") or "")
            notify = bool(v.get("notify", bool(hook)))
        else:
            continue
        out[ver] = {"hook": hook, "notify": notify}
    return out


def _load_local_releases(repo_dir=None):
    """Read local `releases.json` next to `manifest.json` (used for preview/fallback)."""
    import json
    base = repo_dir or HERE
    path = os.path.join(base, "releases.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return _parse_releases_manifest(json.load(fh))
    except (OSError, ValueError):
        return {}


def _fetch_remote_releases(remote, tag_name, timeout_s=5):
    """Fetch `releases.json` at `tag_name` from raw.githubusercontent.com.

    Returns parsed releases dict on success, or `None` if unavailable/non-GitHub
    (so callers can gracefully fall back to generic update notifications).
    """
    import json
    import re
    import urllib.error
    import urllib.request

    slug = _github_repo_slug(remote)
    tag = str(tag_name or "").strip()
    if not slug or not tag or ".." in tag or not re.fullmatch(r"[A-Za-z0-9._-]+", tag):
        return None
    url = f"https://raw.githubusercontent.com/{slug}/refs/tags/{tag}/releases.json"
    req = urllib.request.Request(url, headers={"User-Agent": "fogg-updater"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read(_REMOTE_RELEASES_MAX_BYTES + 1)
    except (OSError, urllib.error.URLError, ValueError):
        return None
    if len(raw) > _REMOTE_RELEASES_MAX_BYTES:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return _parse_releases_manifest(parsed)


def _resolve_release_hook(releases, current, latest, *, notified=""):
    """Decide whether to notify and which release hook applies across `(current, latest]`.

    Returns `(should_notify, hook, hook_version)`:
    - When `releases` is `None` (no `releases.json` / offline / non-GitHub), falls
      back to notifying once per `latest` version with an empty hook.
    - When `releases` is a dict, picks the newest notifiable entry with
      `current < ver <= latest` so users who skipped a feature release before a
      quiet hotfix still see the feature hook, while maintenance-only releases
      stay silent.
    """
    cur_sv = _parse_semver(current)
    lat_sv = _parse_semver(latest)
    if not (cur_sv and lat_sv and lat_sv > cur_sv):
        return False, "", ""

    if releases is None:
        return (str(notified or "") != str(latest)), "", str(latest)

    candidates = []
    for ver, entry in releases.items():
        sv = _parse_semver(ver)
        if sv is None or not (cur_sv < sv <= lat_sv):
            continue
        if entry.get("notify"):
            candidates.append((sv, ver, str(entry.get("hook") or "")))
    if not candidates:
        return False, "", ""

    candidates.sort(key=lambda item: item[0], reverse=True)
    best_sv, best_ver, best_hook = candidates[0]
    not_sv = _parse_semver(notified)
    should_notify = (not_sv is None) or (best_sv > not_sv)
    return should_notify, best_hook, best_ver


def cached_plugin_update_summary():
    """Zero-network summary of cached plugin update state for `fogg status --json` and BarWidget."""
    current = _current_plugin_version()
    state = _read_json(updates_state_path(), default={})
    if not isinstance(state, dict):
        state = {}
    latest = str(state.get("latest") or "").strip()
    cur_sv, lat_sv = _parse_semver(current), _parse_semver(latest)
    avail = bool(cur_sv and lat_sv and lat_sv > cur_sv)
    quiet = bool(state.get("quiet_release"))
    hook_ver = str(state.get("hook_version") or latest).strip()
    dismissed = str(state.get("dismissed") or "").strip()
    dis_sv, mrk_sv = _parse_semver(dismissed), _parse_semver(hook_ver)
    is_dismissed = bool(
        dismissed and (
            (dis_sv is not None and mrk_sv is not None and dis_sv >= mrk_sv)
            or dismissed == latest
        )
    )
    show = avail and not quiet and not is_dismissed
    return {
        "update_available": show,
        "update_latest": latest if show else "",
        "update_hook": _sanitize_release_hook(state.get("hook") or "") if show else "",
        "update_cmd": str(state.get("update_cmd") or "") if show else "",
    }


def _current_plugin_version():
    import json
    try:
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "").strip()
    except (OSError, ValueError):
        return ""


def _plugin_update_source():
    """Return (remote_url, update_command) for plugin release tag checks."""
    import json
    import subprocess
    fallback_remote = "https://github.com/easternvikings/fogg"
    try:
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            hp = str(json.load(fh).get("homepage") or "").strip()
            if hp:
                fallback_remote = hp
    except (OSError, ValueError):
        pass

    plugins_dir = os.path.expanduser("~/.config/omarchy/plugins/easternvikings.fogg")
    candidates = []
    if os.path.exists(os.path.join(HERE, ".git")):
        candidates.append(HERE)
    if os.path.exists(os.path.join(plugins_dir, ".git")) and os.path.realpath(plugins_dir) != os.path.realpath(HERE):
        candidates.append(plugins_dir)

    remote = fallback_remote
    for git_dir in candidates:
        try:
            r = subprocess.run(
                ["git", "-C", git_dir, "remote", "get-url", "origin"],
                capture_output=True, text=True, timeout=3,
            )
            if r.returncode == 0 and r.stdout.strip():
                remote = r.stdout.strip()
                break
        except (OSError, subprocess.SubprocessError):
            pass

    if os.path.realpath(HERE) == "/usr/lib/fogg" and not os.path.exists(os.path.join(plugins_dir, ".git")):
        update_cmd = "./bin/install (from your Fogg repo)"
    else:
        update_cmd = "omarchy plugin update easternvikings.fogg"
    return remote, update_cmd


def _fetch_latest_release_tag_info(remote, timeout_s=8):
    """Query git tags on `remote` with zero telemetry.

    Returns `(version_str, raw_tag_name)` (e.g. `("1.2.4", "v1.2.4")`),
    `("", "")` when reachable with no semver tags, or `None` on error.
    """
    import subprocess
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")
    try:
        r = subprocess.run(
            ["git", "ls-remote", "--tags", "--refs", remote],
            capture_output=True, text=True, timeout=timeout_s, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    best_tuple = None
    best_ver = ""
    best_tag = ""
    for line in (r.stdout or "").splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        ref = parts[1].strip()
        if not ref.startswith("refs/tags/"):
            continue
        tag = ref[len("refs/tags/"):]
        sv = _parse_semver(tag)
        if sv is not None and (best_tuple is None or sv > best_tuple):
            best_tuple = sv
            best_ver = f"{sv[0]}.{sv[1]}.{sv[2]}"
            best_tag = tag
    return best_ver, best_tag


def _fetch_latest_release_tag(remote, timeout_s=8):
    """Query git tags on `remote` with zero telemetry and return highest vX.Y.Z version string."""
    info = _fetch_latest_release_tag_info(remote, timeout_s=timeout_s)
    if info is None:
        return None
    return info[0]


def _notify_plugin_update(latest, update_cmd, hook=""):
    """Send a desktop update notification (with 1-click Update action on Omarchy)."""
    import shutil
    import subprocess

    clean_hook = _sanitize_release_hook(hook)
    title = f"Fogg v{latest} is out" if clean_hook else f"Fogg v{latest} is available"

    omarchy_notify = shutil.which("omarchy-notification-send")
    if omarchy_notify:
        can_launch_update = (
            update_cmd == "omarchy plugin update easternvikings.fogg"
            and bool(shutil.which("omarchy-launch-floating-terminal-with-presentation"))
        )
        if clean_hook:
            body = f"{clean_hook}\n{update_cmd}" if can_launch_update else f"{clean_hook}\nRun: {update_cmd}"
        else:
            body = update_cmd if can_launch_update else f"Run: {update_cmd}"
        cmd = [
            omarchy_notify,
            "--app-name", "Fogg",
            "-u", "normal",
            title,
            body,
        ]
        if can_launch_update:
            cmd.extend([
                "--action", "Update now",
                "omarchy-launch-floating-terminal-with-presentation",
                "omarchy", "plugin", "update", "easternvikings.fogg",
            ])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    notify_bin = shutil.which("notify-send")
    if not notify_bin:
        return False
    body = f"{clean_hook}\nRun: {update_cmd}" if clean_hook else f"Run: {update_cmd}"
    try:
        r = subprocess.run(
            [notify_bin, "--app-name=Fogg", title, body],
            capture_output=True, text=True, timeout=5,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check_plugin_updates(cfg=None, *, force=False, notify=True, if_due=False):
    """Check once a day for newer Fogg vX.Y.Z release tags via `git ls-remote --tags`."""
    enabled = updates_settings(cfg)["check"]
    current = _current_plugin_version()
    remote, update_cmd = _plugin_update_source()
    state = _read_json(updates_state_path(), default={})
    if not isinstance(state, dict):
        state = {}

    now_t = time.time()
    checked_at = float(state.get("checked_at") or 0)
    last_ok = bool(state.get("ok"))
    cooldown = 86400.0 if last_ok else 3600.0

    def _is_newer(latest_s):
        cur_sv = _parse_semver(current)
        lat_sv = _parse_semver(latest_s)
        return bool(cur_sv and lat_sv and lat_sv > cur_sv)

    if if_due and not force:
        if not enabled or os.environ.get("FOGG_DEV_PROFILE"):
            latest_cached = str(state.get("latest") or "")
            avail_cached = _is_newer(latest_cached)
            return {
                "checked": False,
                "skipped": "dev_sandbox" if os.environ.get("FOGG_DEV_PROFILE") else "disabled",
                "enabled": enabled,
                "current": current,
                "latest": latest_cached,
                "hook": _sanitize_release_hook(state.get("hook") or "") if avail_cached else "",
                "available": avail_cached,
                "update_cmd": update_cmd,
                "remote": remote,
                "checked_at": checked_at,
                "notified": str(state.get("notified") or ""),
            }
        if checked_at > 0 and (now_t - checked_at) < cooldown:
            latest_cached = str(state.get("latest") or "")
            avail_cached = _is_newer(latest_cached)
            return {
                "checked": False,
                "skipped": "fresh",
                "enabled": enabled,
                "current": current,
                "latest": latest_cached,
                "hook": _sanitize_release_hook(state.get("hook") or "") if avail_cached else "",
                "available": avail_cached,
                "update_cmd": update_cmd,
                "remote": remote,
                "checked_at": checked_at,
                "notified": str(state.get("notified") or ""),
            }

    tag_info = _fetch_latest_release_tag_info(remote)
    ok = tag_info is not None
    latest = tag_info[0] if ok else str(state.get("latest") or "")
    latest_tag = tag_info[1] if ok else ""
    available = _is_newer(latest)
    notified = str(state.get("notified") or "")
    hook = _sanitize_release_hook(state.get("hook") or "") if available else ""
    hook_version = str(state.get("hook_version") or "") if available else ""
    sent_now = False
    quiet_release = False

    if ok and available:
        releases = _fetch_remote_releases(remote, latest_tag or f"v{latest}")
        should_notify, resolved_hook, resolved_hook_ver = _resolve_release_hook(
            releases, current, latest, notified=notified,
        )
        hook = resolved_hook
        hook_version = resolved_hook_ver
        quiet_release = (releases is not None) and (not resolved_hook_ver)
        if notify and should_notify:
            if _notify_plugin_update(latest, update_cmd, hook=hook):
                notified = hook_version or latest
                sent_now = True

    new_state = {
        "checked_at": int(now_t),
        "ok": ok,
        "current": current,
        "latest": latest,
        "hook": hook,
        "hook_version": hook_version,
        "quiet_release": quiet_release,
        "notified": notified,
        "dismissed": str(state.get("dismissed") or ""),
        "remote": remote,
        "update_cmd": update_cmd,
    }
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        _write_json_atomic(updates_state_path(), new_state, mode=0o600)
    except OSError:
        pass
    return {
        "checked": True,
        "ok": ok,
        "enabled": enabled,
        "current": current,
        "latest": latest,
        "hook": hook,
        "hook_version": hook_version,
        "quiet_release": quiet_release,
        "available": available,
        "notified_now": sent_now,
        "notified": notified,
        "update_cmd": update_cmd,
        "remote": remote,
        "checked_at": int(now_t),
    }


def cmd_updates(cfg, argv):
    """fogg updates [status | check [--quiet] [--if-due] | preview [HOOK...] | on | off]"""
    args = list(argv or [])
    quiet = "--quiet" in args or "-q" in args
    if_due = "--if-due" in args
    version_override = ""
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--quiet", "-q", "--if-due"):
            i += 1
            continue
        if a in ("--version", "-v") and i + 1 < len(args):
            version_override = str(args[i + 1]).strip().lstrip("v")
            i += 2
            continue
        pos.append(a)
        i += 1
    op = pos[0].strip().lower() if pos else "status"

    if op in ("on", "enable", "enabled", "true"):
        apply_setting("updates", "check", True)
        if not quiet:
            print("Daily plugin update checks enabled.")
        return 0
    if op in ("off", "disable", "disabled", "false"):
        apply_setting("updates", "check", False)
        if not quiet:
            print("Daily plugin update checks disabled.")
        return 0
    if op == "dismiss":
        state = _read_json(updates_state_path(), default={})
        if not isinstance(state, dict):
            state = {}
        explicit = pos[1].strip().lstrip("v") if len(pos) > 1 else ""
        target_ver = explicit or str(state.get("hook_version") or state.get("latest") or "").strip()
        if target_ver:
            state["dismissed"] = target_ver
            try:
                os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
                _write_json_atomic(updates_state_path(), state, mode=0o600)
            except OSError:
                pass
        if not quiet:
            print(f"Dismissed update banner for v{target_ver}." if target_ver else "No pending update to dismiss.")
        return 0
    if op == "preview":
        ver = version_override or _current_plugin_version() or "1.0.0"
        raw_hook = " ".join(pos[1:]).strip()
        if not raw_hook:
            local_rel = _load_local_releases()
            entry = local_rel.get(ver)
            if entry:
                raw_hook = entry.get("hook") or ""
        hook = _sanitize_release_hook(raw_hook)
        update_cmd = "omarchy plugin update easternvikings.fogg"
        sent = _notify_plugin_update(ver, update_cmd, hook=hook)
        if not quiet:
            if sent:
                print(f"Sent preview notification for Fogg v{ver}.")
                if hook:
                    print(f"Hook: {hook}")
            else:
                print("Could not send preview notification (no notifier available).", file=sys.stderr)
        return 0 if sent else 1
    if op == "check":
        res = check_plugin_updates(cfg, force=not if_due, notify=True, if_due=if_due)
        if quiet:
            return 0
        if not res.get("checked") and res.get("skipped"):
            cur = res.get("current") or "?"
            lat = res.get("latest") or ""
            hook = res.get("hook") or ""
            if res.get("available"):
                print(f"Fogg v{lat} is available (installed: v{cur}).")
                if hook:
                    print(f"What's new: {hook}")
                print(f"Update: {res['update_cmd']}")
            else:
                print(f"Fogg v{cur} (check skipped: {res['skipped']}).")
            return 0
        if not res.get("ok"):
            print(f"Could not check {res['remote']} for newer tags.", file=sys.stderr)
            return 1
        cur = res.get("current") or "?"
        lat = res.get("latest") or ""
        hook = res.get("hook") or ""
        if res.get("available"):
            print(f"Fogg v{lat} is available (installed: v{cur}).")
            if hook:
                print(f"What's new: {hook}")
            print(f"Update: {res['update_cmd']}")
        elif lat:
            print(f"Fogg v{cur} is up to date (latest tag: v{lat}).")
        else:
            print(f"Fogg v{cur} (no release tags found at {res['remote']}).")
        return 0
    if op in ("status", "get", "show"):
        enabled = updates_settings(cfg)["check"]
        current = _current_plugin_version() or "?"
        remote, update_cmd = _plugin_update_source()
        state = _read_json(updates_state_path(), default={})
        if not isinstance(state, dict):
            state = {}
        latest = str(state.get("latest") or "")
        hook = _sanitize_release_hook(state.get("hook") or "")
        cur_sv, lat_sv = _parse_semver(current), _parse_semver(latest)
        avail = bool(cur_sv and lat_sv and lat_sv > cur_sv)
        if not quiet:
            print(f"Fogg v{current} · daily update check: {'on' if enabled else 'off'}")
            if avail:
                print(f"Newer release available: v{latest} · run: {update_cmd}")
                if hook:
                    print(f"What's new: {hook}")
            elif latest:
                print(f"Latest known tag: v{latest} (up to date)")
            else:
                print("Latest known tag: not checked yet (run `fogg updates check`)")
            print(f"Remote: {remote}")
        return 0
    raise Problem(f"Unknown updates subcommand: {op!r}. Use status, check, preview, dismiss, on, or off.")


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        return cmd_help(argv[1:] if argv and argv[0] == "help" else [])
    cmd, rest = argv[0], argv[1:]
    if len(rest) == 1 and rest[0] in ("-h", "--help") and cmd in _HELP_INDEX:
        return cmd_help([cmd])
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    no_cfg = {
        "overlay": lambda _: cmd_overlay(),
        "tray": cmd_tray,
        "settings": cmd_settings,
        "metadata": cmd_metadata,
        "bug": cmd_bug,
        "log": cmd_log,
        "copy": cmd_copy,
        "history": cmd_history,
    }
    if cmd in no_cfg:
        return no_cfg[cmd](rest)
    try:
        cfg = load_config()
    except Problem as e:
        print(e, file=sys.stderr)
        overlay("error", text=str(e), hold=3000)
        return 1
    dispatch = {
        "down": lambda c, _: cmd_down(c),
        "up": lambda c, _: cmd_up(c),
        "toggle": lambda c, _: cmd_toggle(c),
        "cancel": lambda c, _: cmd_cancel(c),
        "_worker": lambda c, r: cmd_worker(c, r[0] if r else ""),
        "dictate": cmd_dictate,
        "_dictate_worker": lambda c, r: cmd_dictate_worker(c, r[0] if r else ""),
        "_reply": lambda c, r: cmd_reply(c, r[0] if r else ""),
        "listen": cmd_listen,
        "wake": lambda c, r: cmd_wake(r, c),
        "voice": cmd_voice,
        "mute": cmd_mute,
        "unmute": lambda c, r: cmd_mute(c, ["off"]),
        "keys": cmd_keys,
        "subtitles": cmd_subtitles,
        "talkback": cmd_talkback,
        "gpu-idle": cmd_gpu_idle,
        "evolve": cmd_evolve,
        "logs": cmd_logs,
        "vision": cmd_vision,
        "clipboard": cmd_clipboard,
        "web": cmd_web,
        "windows": cmd_windows,
        "watch": cmd_watch,
        "_watch": lambda c, r: _cmd_watch_daemon(c, r[0] if r else ""),
        "device": cmd_device,
        "notes": cmd_notes,
        "timer": cmd_timer,
        "_timer": lambda c, r: _cmd_timer_daemon(c, r[0] if r else ""),
        "harness": cmd_harness,
        "t3": cmd_t3,
        "task": cmd_task,
        "_task": lambda c, r: _cmd_task_daemon(c, r[0] if r else ""),
        "memory": cmd_memory,
        "announce": cmd_announce,
        "audio": cmd_audio,
        "config": cmd_config,
        "model": cmd_model,
        "init": cmd_init,
        "tutorial": cmd_tutorial,
        "setup": cmd_setup,
        "vocab": cmd_vocab,
        "say": cmd_say,
        "do": cmd_do,
        "routes": lambda c, _: cmd_routes(c),
        "check": lambda c, _: cmd_check(c),
        "status": cmd_status,
        "updates": cmd_updates,
        "show": cmd_show,
        "hide": lambda _c, _r: (overlay("idle"), 0)[1],
        "hud": cmd_hud,
        "speak": cmd_speak,
        "note": lambda _, r: cmd_note(r),
    }
    handler = dispatch.get(cmd)
    if handler is None:
        _print_unknown_command(cmd)
        return 1
    if cmd not in ("audio", "down", "toggle", "_worker", "dictate", "_dictate_worker", "_reply", "_task", "show", "hide", "hud", "note", "status", "updates"):
        audio_recover(cfg)
    try:
        return handler(cfg, rest)
    except Problem as e:
        print(e, file=sys.stderr)
        return 1


