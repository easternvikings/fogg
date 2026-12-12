# ----------------------------------------------------------- self-improve --
#
# Development-only self-improvement mode ("reinforced learning" by voice):
#   - Behavioral/tone/preference feedback -> saved immediately in learned.md
#     and injected into the prompt on the very next turn (`learn` route).
#   - Capability/code/UI/route/bug-fix feedback -> dispatched asynchronously
#     to a T3 Code thread on this repo (`evolve` route), which implements,
#     tests, and announces completion aloud via `fogg announce`.
#
# Disabled by default in shipped config.toml (and always disabled when
# FOGG_PRODUCTION=1). Toggle locally with `fogg evolve on | off`.

SELF_IMPROVE_PROMPT = """Live self-improvement mode is ON (local development only). \
The user may coach you while talking to you about how you should work or what you should be able to do:
- If the user tells you to upgrade or modify Fogg itself — adding a new route/UI/voice/subtitles feature \
to Fogg, changing how Fogg behaves internally, or fixing a Fogg bug (e.g., "make subtitles faster", \
"change the spark color behavior", "add a new Fogg shortcut") — pick the `evolve` route (`op: "send"`) to dispatch the \
upgrade to T3 Code, with a concise, self-contained task description in `request` (include prior-turn \
details only when directly referenced by this request) and a short spoken acknowledgement in `reply`.
- On `evolve` (`op: "send"`), set `new_thread` to `"yes"` (and give a concise `title`) whenever the user asks to create \
or start a new T3 thread OR the task is a distinct feature unrelated to the active upgrade thread; set \
`new_thread` to `"no"` only when following up on or refining the current upgrade thread. Set `include_logs` \
to `"yes"` only when debugging or fixing a Fogg error, failure, or misroute that just occurred.
- If the user asks to cancel, stop, or abort a running or queued T3 Code upgrade/command (e.g., "cancel that upgrade", \
"stop the T3 Code task", "cancel it", "never mind, stop that", "cancel all upgrades"), pick `evolve` with `op: "cancel"` \
(and `scope: "all"` if they say all) — NEVER send a follow-up prompt asking the agent to cancel, because follow-up \
prompts only queue behind the active run and do not interrupt it. Use `evolve` with `op: "status"` to check whether \
a T3 Code upgrade is currently running.
- If the user asks you to actually do a task on this computer (inspect logs, run commands, check files, \
edit configs, diagnose or fix an app/game/service), use `logs` or `harness` — NOT `evolve`.
- For pure behavioral preferences, tone rules, or managing Fogg's learned-preferences memory \
(saving a preference, listing what is in memory, removing a rule, or clearing/resetting memory like \
"clear your memory", "clear learned preferences", or "start with a fresh memory"), pick the `learn` \
route so it takes effect immediately with no code change.
- Ordinary questions, commands, and conversations continue to use their normal routes."""


def self_improve_routes():
    return [
        {
            "name": "evolve",
            "description": (
                "Upgrade or modify Fogg itself via the T3 Code builder agent, check active upgrade status, "
                "or immediately interrupt/cancel a running or queued T3 Code upgrade: use op='send' (default) "
                "when the user asks to add a route/tool/feature, change Fogg's code/UI/subtitles/voice, or fix a Fogg bug; "
                "use op='cancel' to immediately interrupt a running T3 Code turn and clear queued messages ('cancel that upgrade', "
                "'stop the T3 Code command', 'cancel it', 'cancel all upgrades'); use op='status' to check if an upgrade is running."
            ),
            "action": "evolve",
            "args": {
                "op": {
                    "description": "send (default) to dispatch an upgrade, cancel to immediately interrupt the running T3 Code turn and clear queued messages, status to check active T3 Code upgrade status",
                    "map": {
                        "send": "send",
                        "cancel": "cancel",
                        "stop": "cancel",
                        "abort": "cancel",
                        "interrupt": "cancel",
                        "status": "status",
                    },
                    "optional": True,
                },
                "scope": {
                    "description": "for op='cancel': current (default, last/active Fogg upgrade thread) or all (all active T3 Code threads for this repo)",
                    "map": {"current": "current", "all": "all"},
                    "optional": True,
                },
                "request": {
                    "description": "for op='send': concise, self-contained description of what to build, change, or fix in Fogg; include earlier-turn details only if directly referenced by this request",
                    "optional": True,
                },
                "reply": {
                    "description": "brief 1-sentence spoken confirmation to the user (omit for op='cancel' or op='status' so Fogg reports the actual live result)",
                    "optional": True,
                },
                "new_thread": {
                    "description": "yes when the user asks for a new T3 thread or the task is unrelated to the current upgrade thread; no only for follow-ups on the active thread",
                    "map": {"yes": "yes", "no": "no"},
                    "optional": True,
                },
                "title": {
                    "description": "short T3 thread title when new_thread is yes (e.g. 'Fogg · Settings UI')",
                    "optional": True,
                },
                "include_logs": {
                    "description": "yes only when debugging or fixing a Fogg error, failure, or misroute that just occurred; omit or no otherwise",
                    "map": {"yes": "yes", "no": "no"},
                    "optional": True,
                },
            },
        },
        {
            "name": "learn",
            "description": (
                "Save, list, remove, or clear Fogg's learned preferences / memory that take effect "
                "immediately with no code change ('be more concise', 'stop suggesting opening a terminal', "
                "'remember that...', 'what is in your memory?', 'list learned preferences', "
                "'forget the rule about...', 'clear your memory', 'clear learned preferences', "
                "'reset your memory', 'wipe your memory', 'start with a fresh memory')."
            ),
            "action": "learn",
            "args": {
                "op": {
                    "description": "add to save a rule, list to read active learned preferences, remove to forget matching rules, clear to wipe all learned preferences",
                    "map": {"add": "add", "list": "list", "remove": "remove", "clear": "clear"},
                },
                "rule": {"description": "the concise rule to add or keyword to remove", "optional": True},
                "reply": {"description": "brief spoken confirmation (omit for list)", "optional": True},
            },
        },
    ]


def evolve_state_path():
    return os.path.join(STATE_DIR, "evolve")


def evolve_thread_path():
    return os.path.join(STATE_DIR, "evolve_thread.json")


def evolve_log_path():
    return os.path.join(STATE_DIR, "evolve.jsonl")


def self_improve_enabled(cfg):
    if os.environ.get("FOGG_PRODUCTION", "").strip().lower() in ("1", "true", "yes"):
        return False
    si = cfg.get("self_improve", {}) if isinstance(cfg, dict) else {}
    return _read_toggle(evolve_state_path(), si.get("enabled", False))


def set_self_improve(on):
    _write_toggle(evolve_state_path(), on)


T3_CODE_URL = "https://t3.codes"
T3_CODE_OMARCHY_PKG = "t3code-bin"

_EVOLVE_TERMINALS = (
    "foot",
    "xdg-terminal-exec",
    "omarchy-launch-terminal",
    "kitty",
    "alacritty",
    "ghostty",
    "wezterm",
)

_EVOLVE_AGENT_SPECS = (
    ("claude", ("--permission-mode", "acceptEdits", "--", "{prompt}")),
    ("codex", ("{prompt}",)),
    ("opencode", ("--prompt", "{prompt}")),
    ("agy", ("--prompt-interactive", "{prompt}")),
    ("gemini", ("-i", "{prompt}")),
    ("pi", ("{prompt}",)),
    ("copilot", ("--interactive", "{prompt}")),
)

_EXTRA_USER_BIN_DIRS = (
    "~/.local/bin",
    "~/.npm-global/bin",
    "~/.bun/bin",
    "~/.cargo/bin",
    "~/.volta/bin",
    "~/.local/share/mise/shims",
    "~/.asdf/shims",
    "/usr/local/bin",
)


def _which_with_user_bins(name):
    """Resolve `name` on PATH, falling back to common user bin dirs (e.g. under systemd)."""
    import shutil
    if not name:
        return ""
    found = shutil.which(name)
    if found:
        return found
    if os.sep in name:
        p = os.path.expanduser(name)
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else ""
    extra = [os.path.expanduser(d) for d in _EXTRA_USER_BIN_DIRS]
    extra_path = os.pathsep.join(d for d in extra if os.path.isdir(d))
    if not extra_path:
        return ""
    try:
        return shutil.which(name, path=extra_path) or ""
    except TypeError:
        return ""


def _cmd_list(raw):
    import shlex
    if not raw:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            return expand(shlex.split(s))
        except ValueError:
            return expand([s])
    if isinstance(raw, (list, tuple)):
        return expand([str(x) for x in raw if str(x).strip()])
    return []


def _default_t3_command():
    import shutil
    env_bin = os.environ.get("T3CODE_CLI_PATH")
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return [env_bin]
    found = shutil.which("t3")
    if found:
        return [found]
    fallback = os.path.expanduser("~/.t3/bin/t3")
    return [fallback if os.path.exists(fallback) else "t3"]


def _git_default_branch(repo_dir):
    """Read the checked-out local branch name from `repo_dir/.git/HEAD` without spawning git."""
    if not repo_dir:
        return ""
    dot_git = os.path.join(repo_dir, ".git")
    head_path = ""
    if os.path.isdir(dot_git):
        head_path = os.path.join(dot_git, "HEAD")
    elif os.path.isfile(dot_git):
        try:
            with open(dot_git, encoding="utf-8") as f:
                raw = f.read().strip()
            if raw.startswith("gitdir:"):
                gd = raw.split(":", 1)[1].strip()
                gd = gd if os.path.isabs(gd) else os.path.abspath(os.path.join(repo_dir, gd))
                head_path = os.path.join(gd, "HEAD")
        except OSError:
            return ""
    if not head_path or not os.path.isfile(head_path):
        return ""
    try:
        with open(head_path, encoding="utf-8") as f:
            line = f.read().strip()
        if line.startswith("ref: refs/heads/"):
            return line[len("ref: refs/heads/"):].strip()
    except OSError:
        pass
    return ""


def _resolve_dev_repo(configured=""):
    """Resolve the dev git repository path, even when invoked from the system install (/usr/lib/fogg)."""
    import subprocess
    raw = str(configured or "").strip()
    if raw:
        return os.path.expanduser(raw)
    try:
        r = subprocess.run(
            ["git", "-C", HERE, "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, timeout=2.0,
        )
        if r.returncode == 0:
            common = (r.stdout or "").strip()
            if common:
                common_abs = common if os.path.isabs(common) else os.path.abspath(os.path.join(HERE, common))
                if os.path.basename(common_abs) == ".git":
                    parent = os.path.dirname(common_abs)
                    if os.path.isdir(parent):
                        return parent
    except (OSError, subprocess.TimeoutExpired):
        pass
    default_work = os.path.expanduser("~/Work/fogg")
    if os.path.isdir(os.path.join(default_work, ".git")):
        return default_work
    return HERE


def self_improve_settings(cfg):
    si = cfg.get("self_improve", {}) if isinstance(cfg, dict) else {}
    raw_cmd = si.get("t3_command")
    if raw_cmd:
        t3_cmd = _cmd_list(raw_cmd) or _default_t3_command()
    else:
        t3_cmd = _default_t3_command()
    mode = str(si.get("thread_mode") or "persistent").strip().lower()
    if mode not in ("persistent", "per_request"):
        mode = "persistent"
    raw_fb = si.get("fallback", "terminal")
    if isinstance(raw_fb, bool):
        fb = "terminal" if raw_fb else "none"
    else:
        s_fb = str(raw_fb if raw_fb is not None else "terminal").strip().lower()
        fb = "none" if s_fb in ("none", "off", "false", "0", "disabled") else "terminal"
    raw_wt = si.get("worktree", True)
    worktree = raw_wt if isinstance(raw_wt, bool) else str(raw_wt).strip().lower() not in ("false", "0", "no", "off")
    return {
        "repo": _resolve_dev_repo(si.get("repo")),
        "worktree": worktree,
        "t3_command": t3_cmd,
        "thread_mode": mode,
        "thread_title": str(si.get("thread_title") or "Fogg · Self-Evolution"),
        "provider": str(si.get("provider") or "").strip(),
        "model": str(si.get("model") or "").strip(),
        "context_turns": max(0, int(si.get("context_turns", 0))),
        "rules_path": os.path.expanduser(str(si.get("rules_path") or os.path.join(CONFIG_DIR, "learned.md"))),
        "fallback": fb,
        "terminal_command": _cmd_list(si.get("terminal_command")),
        "agent_command": _cmd_list(si.get("agent_command")),
    }


def _detect_evolve_terminal(cfg):
    """Detect the terminal emulator to use for self-upgrade terminal fallback."""
    import shutil
    si = self_improve_settings(cfg)
    if si["terminal_command"]:
        cmd = list(si["terminal_command"])
        exe = cmd[0]
        resolved = shutil.which(exe) or (exe if os.path.isfile(exe) else "")
        return {
            "name": os.path.basename(exe),
            "path": resolved or exe,
            "command": cmd,
            "configured": True,
            "available": bool(resolved),
        }
    for name in _EVOLVE_TERMINALS:
        path = shutil.which(name)
        if path:
            return {
                "name": name,
                "path": path,
                "command": [path],
                "configured": False,
                "available": True,
            }
    return {"name": "", "path": "", "command": [], "configured": False, "available": False}


def _detect_evolve_agent(cfg):
    """Detect the coding agent CLI to run inside the terminal fallback."""
    import subprocess
    si = self_improve_settings(cfg)
    if si["agent_command"]:
        cmd = list(si["agent_command"])
        exe = cmd[0]
        resolved = _which_with_user_bins(exe)
        return {
            "name": os.path.basename(exe),
            "path": resolved or exe,
            "command": cmd,
            "args": (),
            "configured": True,
            "available": bool(resolved),
        }
    specs = list(_EVOLVE_AGENT_SPECS)
    default_agent_bin = _which_with_user_bins("omarchy-default-agent")
    if default_agent_bin:
        try:
            r = subprocess.run([default_agent_bin], capture_output=True, text=True, timeout=1.0)
            pref = (r.stdout or "").strip().lower()
            if pref:
                specs.sort(key=lambda item: 0 if item[0] == pref else 1)
        except (OSError, subprocess.TimeoutExpired):
            pass
    for name, args in specs:
        path = ""
        if name == "claude":
            c0 = claude_command(cfg)[0]
            path = _which_with_user_bins(c0)
        if not path:
            path = _which_with_user_bins(name)
        if path:
            return {
                "name": name,
                "path": path,
                "command": [path],
                "args": args,
                "configured": False,
                "available": True,
            }
    return {"name": "", "path": "", "command": [], "args": (), "configured": False, "available": False}


def t3_code_status(cfg, check_running=False):
    """Detect T3 Code installation, launch/install actions, and terminal fallback readiness."""
    import shutil
    import subprocess
    si = self_improve_settings(cfg)
    t3_bin = si["t3_command"][0] if si["t3_command"] else "t3"
    cli_path = shutil.which(t3_bin) or (t3_bin if os.path.isfile(t3_bin) and os.access(t3_bin, os.X_OK) else "")
    app_bin = shutil.which("t3code") or ""
    desktop_paths = (
        "/usr/share/applications/t3code.desktop",
        "/usr/share/applications/com.t3tools.T3Code.desktop",
        os.path.expanduser("~/.local/share/applications/t3code.desktop"),
        os.path.expanduser("~/.local/share/applications/com.t3tools.T3Code.desktop"),
    )
    app_installed = bool(app_bin or any(os.path.isfile(p) for p in desktop_paths))
    cli_installed = bool(cli_path)
    installed = cli_installed or app_installed
    running = False
    if check_running and installed:
        if cli_path:
            try:
                r = subprocess.run([cli_path, "status"], capture_output=True, text=True, timeout=1.5)
                out = f"{r.stdout}\n{r.stderr}".lower()
                running = (r.returncode == 0) and any(k in out for k in ("running", "active", "listening", "online"))
            except (OSError, subprocess.TimeoutExpired):
                pass
        if not running and cli_path and callable(globals().get("_t3_server_reachable")):
            try:
                running = bool(_t3_server_reachable(si["t3_command"], timeout=0.8))
            except Exception:
                pass
        if not running:
            pgrep = shutil.which("pgrep")
            if pgrep:
                try:
                    running = subprocess.run([pgrep, "-f", "t3code"], capture_output=True, timeout=1.0).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    pass
    can_omarchy = bool(shutil.which("omarchy-pkg-add"))
    if can_omarchy:
        install_cmd = ["omarchy-pkg-add", T3_CODE_OMARCHY_PKG]
        install_hint = f"omarchy-pkg-add {T3_CODE_OMARCHY_PKG}"
    else:
        install_cmd = []
        install_hint = T3_CODE_URL
    open_cmd = ([cli_path, "app", si["repo"]] if cli_path else ([app_bin] if app_bin else []))
    term = _detect_evolve_terminal(cfg)
    agent = _detect_evolve_agent(cfg)
    return {
        "installed": installed,
        "cli_installed": cli_installed,
        "cli_path": cli_path,
        "app_installed": app_installed,
        "app_path": app_bin,
        "running": running,
        "can_omarchy_install": can_omarchy,
        "install_command": install_cmd,
        "install_hint": install_hint,
        "open_command": open_cmd,
        "url": T3_CODE_URL,
        "fallback_enabled": si["fallback"] == "terminal",
        "fallback_terminal": term["name"] if term["available"] else "",
        "fallback_agent": agent["name"] if agent["available"] else "",
        "fallback_ready": bool(term["available"] and agent["available"]),
    }


def t3_code_recommendation(cfg, status=None):
    """Structured T3 Code companion recommendation copy shared across Setup Wizard, Settings, and CLI."""
    st = status if isinstance(status, dict) else t3_code_status(cfg)
    if st["fallback_ready"]:
        fb_desc = f"{st['fallback_terminal']} + {st['fallback_agent']}"
        fb_note = (
            f"Without T3 Code (or whenever it isn't running), Fogg automatically falls back to launching "
            f"self-upgrades in your terminal ({fb_desc})."
        )
        fb_benefit = f"Don't want T3 Code right now? Self-upgrades automatically fall back to {fb_desc}."
    elif st.get("fallback_terminal"):
        fb_note = (
            "Without T3 Code, terminal fallback needs a coding CLI (claude, codex, opencode, gemini, pi, copilot) "
            "or [self_improve].agent_command."
        )
        fb_benefit = "Install a coding CLI (claude, codex, opencode, gemini, ...) to enable automatic terminal fallback."
    else:
        fb_note = "Install T3 Code (or a local terminal + coding CLI) to run voice self-upgrades."
        fb_benefit = "Install a terminal + coding CLI if you prefer local terminal fallback over T3 Code."
    return {
        "headline": "Pairs great with T3 Code",
        "summary": (
            "Run voice self-upgrades in background T3 Code threads with clean diffs, persistent follow-ups, "
            "and your choice of coding models — without popping a terminal window over your work."
        ),
        "fallback_note": fb_note,
        "benefits": [
            (
                "Zero-interruption background upgrades",
                "Ask Fogg by voice to add a feature, tweak the spark, or fix a bug while you keep working.",
            ),
            (
                "Persistent threads & diff review",
                "Follow-ups stay in one thread (or branch into a fresh one), with full diffs, tests, and a spoken announcement when live.",
            ),
            (
                "Any coding model & remote access",
                "Drive Claude, Codex, Gemini, or other agents inside T3 Code and review changes from desktop or phone.",
            ),
            (
                "Built-in terminal fallback",
                fb_benefit,
            ),
        ],
        "status": st,
    }


def _build_terminal_argv(term_info, title, repo, script_path):
    """Build argv to launch `script_path` inside the detected or configured terminal."""
    if term_info.get("configured") and term_info.get("command"):
        replaced = False
        argv = []
        for part in term_info["command"]:
            if any(tok in part for tok in ("{script}", "{repo}", "{title}")):
                if "{script}" in part:
                    replaced = True
                part = part.replace("{script}", script_path).replace("{repo}", repo).replace("{title}", title)
            argv.append(part)
        if not replaced:
            argv += ["bash", script_path]
        return argv
    name = term_info.get("name", "")
    path = term_info.get("path") or name
    if name == "foot":
        return [path, "-T", title, "-D", repo, "-a", "org.omarchy.fogg-evolve", "--", "bash", script_path]
    if name == "xdg-terminal-exec":
        return [path, f"--dir={repo}", "--app-id=org.omarchy.fogg-evolve", "-e", "bash", script_path]
    if name == "omarchy-launch-terminal":
        return [path, "bash", script_path]
    if name == "kitty":
        return [path, "--directory", repo, "--title", title, "--", "bash", script_path]
    if name == "alacritty":
        return [path, "--working-directory", repo, "--title", title, "-e", "bash", script_path]
    if name == "ghostty":
        return [path, f"--working-directory={repo}", f"--title={title}", "-e", "bash", script_path]
    if name == "wezterm":
        return [path, "start", "--cwd", repo, "--", "bash", script_path]
    return [path, "-e", "bash", script_path]


def _build_evolve_runner_script(repo, prompt_file, title, agent_info, reason=""):
    """Build a self-contained bash script that runs the upgrade prompt in a coding agent CLI."""
    import shlex
    lines = [
        "#!/usr/bin/env bash",
        f"cd {shlex.quote(repo)} || exit 1",
        f"printf '\\033[1;36m=== %s (Fogg terminal fallback) ===\\033[0m\\n' {shlex.quote(title)}",
    ]
    if reason:
        lines.append(f"printf '\\033[2mT3 Code unavailable: %s\\033[0m\\n' {shlex.quote(reason[:180])}")
    lines += [
        f"PROMPT_FILE={shlex.quote(prompt_file)}",
        'PROMPT="$(cat "$PROMPT_FILE")"',
        "",
    ]
    if agent_info and agent_info.get("available"):
        if agent_info.get("configured") and agent_info.get("command"):
            parts, used_prompt = [], False
            for tok in agent_info["command"]:
                if tok == "{prompt}":
                    parts.append('"$PROMPT"')
                    used_prompt = True
                elif tok == "{prompt_file}":
                    parts.append('"$PROMPT_FILE"')
                    used_prompt = True
                elif "{prompt}" in tok or "{prompt_file}" in tok:
                    # Pass via safe bash parameter substitution
                    escaped = shlex.quote(tok).replace("{prompt}", '"$PROMPT"').replace("{prompt_file}", '"$PROMPT_FILE"')
                    parts.append(escaped)
                    used_prompt = True
                else:
                    parts.append(shlex.quote(tok))
            if not used_prompt:
                parts.append('"$PROMPT"')
            lines.append(" ".join(parts))
        else:
            parts = [shlex.quote(agent_info["path"])]
            for arg in agent_info.get("args") or ("{prompt}",):
                if arg == "{prompt}":
                    parts.append('"$PROMPT"')
                elif arg == "{prompt_file}":
                    parts.append('"$PROMPT_FILE"')
                else:
                    parts.append(shlex.quote(arg))
            lines.append(" ".join(parts))
    else:
        lines += [
            'echo "No coding agent CLI (claude, codex, opencode, gemini, pi) found on PATH."',
            'echo "Upgrade prompt saved to: $PROMPT_FILE"',
            'echo "Tip: install T3 Code (https://t3.codes) for background self-upgrades, or install a coding CLI."',
            'echo ""',
            'cat "$PROMPT_FILE"',
        ]
    lines += [
        'echo ""',
        'echo "[Fogg] Self-upgrade terminal session ended. Prompt file: $PROMPT_FILE"',
        'exec "${SHELL:-/bin/bash}"',
    ]
    return "\n".join(lines) + "\n"


def evolve_run_in_terminal(cfg, payload, reason=""):
    """Fallback dispatcher: launch a coding agent CLI in a new terminal (e.g. Foot) with the upgrade prompt."""
    import subprocess
    si = self_improve_settings(cfg)
    req_text, heard_text_val = payload.get("request", ""), payload.get("heard", "")
    prompt = payload.get("prompt") or build_evolve_prompt(
        cfg, req_text, heard_text_val, payload.get("window"),
        include_logs=bool(payload.get("include_logs")),
        is_bug_report=bool(payload.get("is_bug_report")),
        in_worktree=False,
        background=False,
    )
    want_new = _wants_new_evolve_thread(heard_text_val, req_text, explicit=payload.get("new_thread"))
    title = _evolve_thread_title(si, request=req_text, explicit_title=payload.get("title", ""), want_new=want_new)

    term = _detect_evolve_terminal(cfg)
    if not term["available"]:
        err = (
            f"Configured terminal not found ({si['terminal_command'][0]})"
            if term["configured"] else
            "No supported terminal emulator found (foot, xdg-terminal-exec, kitty, alacritty, ghostty, wezterm)"
        )
        return {"ok": False, "backend": "terminal", "error": err, "t3_error": reason}

    agent = _detect_evolve_agent(cfg)
    if not agent["available"]:
        err = (
            f"Configured coding agent CLI not found ({si['agent_command'][0]})"
            if agent["configured"] else
            "No coding agent CLI found (claude, codex, opencode, agy, gemini, pi, copilot). "
            "Install T3 Code, install a coding CLI, or set [self_improve].agent_command."
        )
        return {"ok": False, "backend": "terminal", "error": err, "t3_error": reason}
    os.makedirs(STATE_DIR, exist_ok=True)
    stamp = f"{now_ms()}-{os.getpid()}"
    prompt_file = os.path.join(STATE_DIR, f"evolve-prompt-{stamp}.md")
    script_file = os.path.join(STATE_DIR, f"evolve-run-{stamp}.sh")
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(prompt)
    script = _build_evolve_runner_script(si["repo"], prompt_file, title, agent, reason=reason)
    with open(script_file, "w", encoding="utf-8") as f:
        f.write(script)
    try:
        os.chmod(script_file, 0o700)
    except OSError:
        pass

    argv = _build_terminal_argv(term, title, si["repo"], script_file)
    try:
        subprocess.Popen(
            argv,
            cwd=si["repo"] if os.path.isdir(si["repo"]) else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        return {"ok": False, "backend": "terminal", "error": str(e)[:240], "t3_error": reason}

    agent_label = agent["name"] if agent["available"] else "shell"
    _evolve_log_append({
        "ok": True,
        "backend": "terminal",
        "terminal": term["name"],
        "agent": agent_label,
        "prompt_file": prompt_file,
        "t3_error": reason,
        "heard": heard_text_val,
        "request": req_text,
        "title": title,
    })
    return {
        "ok": True,
        "backend": "terminal",
        "terminal": term["name"],
        "agent": agent_label,
        "prompt_file": prompt_file,
        "script_file": script_file,
        "argv": argv,
        "title": title,
        "t3_error": reason,
    }


def _learned_enforce_caps(cfg, rules):
    """Deduplicate (keeping first casing) and enforce [memory] max_learned_rules & max_learned_chars."""
    ms = memory_settings(cfg) if callable(globals().get("memory_settings")) else {
        "max_learned_rules": 25, "max_learned_chars": 2000,
    }
    max_rules = max(1, int(ms.get("max_learned_rules", 25)))
    max_chars = max(200, int(ms.get("max_learned_chars", 2000)))
    deduped = []
    seen = set()
    for raw in rules or ():
        clean = " ".join(str(raw or "").split())
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(clean)
    if len(deduped) > max_rules:
        deduped = deduped[-max_rules:]
    while len(deduped) > 1 and sum(len(r) for r in deduped) > max_chars:
        deduped.pop(0)
    if len(deduped) == 1 and len(deduped[0]) > max_chars:
        deduped[0] = deduped[0][:max_chars - 1].rstrip() + "…"
    return deduped


def learned_rules(cfg):
    """Return active learned behavioral rules from learned.md as a bounded list of strings."""
    rpath = self_improve_settings(cfg)["rules_path"]
    try:
        with open(rpath, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return []
    rules = []
    for line in lines:
        s = line.strip()
        if s.startswith("- "):
            s = s[2:].strip()
        elif not s or s.startswith("#"):
            continue
        if s:
            rules.append(s)
    return _learned_enforce_caps(cfg, rules)


def learned_save(cfg, rules):
    rules = _learned_enforce_caps(cfg, rules)
    rpath = self_improve_settings(cfg)["rules_path"]
    os.makedirs(os.path.dirname(rpath), exist_ok=True)
    header = "# Fogg learned preferences (managed by `fogg evolve` / `learn` route)\n"
    body = "".join(f"- {r}\n" for r in rules)
    tmp = rpath + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(header + ("\n" + body if body else ""))
    os.replace(tmp, rpath)


def learned_apply(cfg, op, rule=""):
    """Apply add/replace/remove/clear to learned.md with anti-clog caps. Returns updated list."""
    rules = learned_rules(cfg)
    op = (op or "add").strip().lower()
    clean = " ".join((rule or "").split())
    if op == "clear":
        rules = []
    elif op == "remove":
        if clean:
            needle = clean.lower()
            rules = [r for r in rules if needle not in r.lower()]
    elif op == "replace":
        if clean:
            sep = "=>" if "=>" in clean else ("->" if "->" in clean else "")
            if sep:
                old_part, new_part = (p.strip() for p in clean.split(sep, 1))
                if old_part:
                    rules = [r for r in rules if old_part.lower() not in r.lower()]
                if new_part:
                    rules.append(new_part)
            else:
                rules.append(clean)
    else:
        if clean and not any(r.lower() == clean.lower() for r in rules):
            rules.append(clean)
    rules = _learned_enforce_caps(cfg, rules)
    learned_save(cfg, rules)
    return rules


def _clip_log_field(text, max_len=180):
    s = " ".join(str(text or "").split())
    return s if len(s) <= max_len else s[:max_len - 1] + "…"


def recent_log_context(limit=0, *, max_age_s=None):
    """Recent non-evolve fogg interactions, filtered and bounded for on-demand T3 debugging."""
    import json
    limit = max(0, int(limit or 0))
    if limit <= 0:
        return ""
    try:
        with open(LOG, encoding="utf-8") as f:
            raw = f.readlines()[-max(limit * 4, 24):]
    except OSError:
        return ""
    now_ts = time.time()
    out = []
    for line in raw:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        ts = e.get("time", "")
        if max_age_s is not None and max_age_s > 0:
            try:
                age = now_ts - time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S"))
            except (ValueError, TypeError):
                continue
            if not 0 <= age <= max_age_s:
                continue
        if "heard" not in e:
            out.append(f"[{ts}] ERROR: {_clip_log_field(e.get('error'), 200)}")
            continue
        heard_raw = str(e.get("heard") or "").strip()
        if heard_raw.lower() == "(fogg upgrade complete)":
            continue
        raw_did = e.get("did") or []
        non_evolve = [d for d in raw_did if isinstance(d, dict) and d.get("route") != "evolve"]
        if raw_did and not non_evolve:
            continue
        where = _window_label(e.get("window"), empty="")
        did_parts = []
        for d in non_evolve:
            route, args = d.get("route", "?"), d.get("args") or {}
            if route == "answer":
                did_parts.append(f'answer: "{_clip_log_field(args.get("text") or "", 180)}"')
            else:
                args_str = _clip_log_field(json.dumps(args, ensure_ascii=False), 180)
                suffix = f' -> "{_clip_log_field(d["answer"], 180)}"' if d.get("answer") else (" (silent)" if d.get("silent") else "")
                did_parts.append(f"{route} {args_str}{suffix}")
            if d.get("error"):
                did_parts.append(f"(error: {_clip_log_field(d['error'], 180)})")
        extra = ([f"user barged in after: {_clip_log_field(e.get('said', ''), 120)!r}"] if e.get("barged_in") else []) + (
            [f"model_error: {_clip_log_field(e['model_error'], 180)}"] if e.get("model_error") else [])
        out.append(
            f"[{ts}]{f' (window: {where})' if where else ''}\n"
            f"  User: {_clip_log_field(heard_raw, 200)}\n"
            f"  Fogg: {'; '.join(did_parts) or '(nothing)'}"
            + (f" [{' ; '.join(extra)}]" if extra else "")
        )
    return "\n".join(out[-limit:])


def build_evolve_prompt(cfg, request, heard="", window=None, *, is_followup=False,
                        include_logs=False, is_bug_report=False, in_worktree=None, background=True):
    """Build a minimal self-upgrade prompt; static repo conventions live in AGENTS.md."""
    si = self_improve_settings(cfg)
    task = (request or "").strip() or (heard or "").strip()
    if is_bug_report:
        turns = 0
    elif include_logs:
        turns = max(si["context_turns"], 2)
    elif is_followup:
        turns = 0
    else:
        turns = si["context_turns"]
    history = ""
    if turns > 0:
        conv = cfg.get("conversation", {}) if isinstance(cfg, dict) else {}
        raw_age = conv.get("memory_s", 180)
        max_age = int(raw_age) if raw_age is not None and int(raw_age) > 0 else 180
        history = recent_log_context(turns, max_age_s=max_age)
    sections = [task] if task else []
    if history:
        sections.append("## Recent Fogg log\n" + history)
    if not is_followup:
        use_wt = bool(si.get("worktree", True)) if in_worktree is None else bool(in_worktree)
        where = (
            "in this dev worktree only"
            if use_wt else
            "in this dev checkout only (leave any unrelated uncommitted changes intact)"
        )
        footer = (
            f"Develop and verify tests {where} — production Fogg is installed separately "
            "and promoted explicitly via `bin/install` (never modify live user configs or services)."
        )
        if background:
            footer += ' When verified, notify the user via `fogg announce "<short 1-2 sentence spoken summary; say it is ready to install>"`.'
        sections.append(footer)
    return "\n\n".join(sections)


def _evolve_log_append(entry):
    _append_jsonl(evolve_log_path(), entry)


def _evolve_load_thread():
    data = _read_json(evolve_thread_path(), default={})
    return data if isinstance(data, dict) else {}


def _evolve_save_thread(data):
    _write_json_atomic(evolve_thread_path(), data, indent=2)


def _parse_t3_thread_output(stdout):
    import json
    text = (stdout or "").strip()
    if not text:
        return "", ""
    try:
        obj = json.loads(text)
    except ValueError:
        first = text.splitlines()[0].strip().split()
        return (first[0] if first else ""), ""
    if isinstance(obj, dict):
        nested = obj.get("thread") if isinstance(obj.get("thread"), dict) else {}
        tid = str(obj.get("threadId") or obj.get("id") or nested.get("threadId") or nested.get("id") or "")
        link = str(obj.get("link") or nested.get("link") or "")
        return tid, link
    return "", ""


def _wants_new_evolve_thread(heard="", request="", explicit=None):
    """Decide whether an evolve dispatch must open a brand-new T3 Code thread."""
    import re
    if isinstance(explicit, bool):
        exp = "yes" if explicit else "no"
    else:
        raw = str(explicit or "").strip().lower()
        exp = "yes" if raw in ("yes", "true", "1", "new") else ("no" if raw in ("no", "false", "0") else "")
    if exp == "yes":
        return True
    combined = f"{heard or ''} {request or ''}"
    if re.search(
        r"\b(?:not\s+a|don'?t\s+(?:create|start|open|make)\s+a|no)\s+(?:new|fresh|separate)\s+(?:t3(?:\s+code)?\s+)?thread\b"
        r"|\bsame\s+(?:t3(?:\s+code)?\s+)?thread\b",
        combined,
        flags=re.I,
    ):
        return False
    if re.search(
        r"\b(?:new|fresh|separate|another|own)\s+(?:t3(?:\s+code)?\s+)?thread\b",
        combined,
        flags=re.I,
    ):
        return True
    return False


def _evolve_thread_title(si, request="", explicit_title="", want_new=False):
    clean = " ".join((explicit_title or "").split())
    if clean:
        return clean[:80]
    if want_new and request:
        first = " ".join(request.split()).split(".", 1)[0].strip(" -:;")
        if len(first) > 48:
            first = first[:48].rsplit(" ", 1)[0].rstrip(" ,;:-")
        if first:
            return f"Fogg · {first}"
    return si["thread_title"]


def evolve_cancel_at_path():
    return os.path.join(STATE_DIR, "evolve_cancel_at")


def _evolve_cancel_at_ms():
    try:
        with open(evolve_cancel_at_path(), encoding="utf-8") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def _write_evolve_cancel_at(ts_ms):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(evolve_cancel_at_path(), "w", encoding="utf-8") as f:
            f.write(str(int(ts_ms)))
    except OSError:
        pass


_EVOLVE_ACTIVE_STATUSES = frozenset({"preparing", "queued", "starting", "running", "waiting"})


def _is_evolve_cancel_intent(heard="", request="", op="", new_thread=False):
    """True when an evolve invocation is cancelling/stopping an active T3 Code upgrade
    rather than sending a new feature/fix prompt."""
    import re
    norm_op = str(op or "").strip().lower()
    if norm_op in ("cancel", "stop", "abort", "interrupt"):
        return True
    if norm_op in ("send", "status") or new_thread:
        return False
    req = " ".join(str(request or "").split()).strip()
    if not req:
        return False
    # Never misclassify feature/fix requests ("Add a cancel command...", "Fix T3 cancellation...").
    if re.match(
        r"^(?:add|create|build|implement|make|fix|change|update|allow|let|support|enable|disable|when|whenever|if)\b",
        req,
        flags=re.I,
    ):
        return False
    return bool(re.match(
        r"^(?:please\s+)?(?:cancel|stop|abort|halt|kill|terminate|interrupt)\b"
        r"(?:\s+(?:work(?:ing)?\s+on|running|executing))?"
        r"\s+(?:(?:the|that|this|my|our)\s+)?"
        r"(?:(?:previous|prior|current|active|running|last|recent|pending|queued|ongoing|all)\s+)*"
        r"(?:(?:t3(?:\s+code)?|fogg|self[- ]?(?:upgrade|evolution|improve(?:ment)?))\s+)*"
        r"(?:task|upgrade|upgrades|command|commands|run|runs|job|jobs|request|requests|thread|threads|turn|prompt|work|it)\b",
        req,
        flags=re.I,
    ))


def _t3_base_dir(t3_cmd=None):
    """Resolve the T3 Code base directory (matching --base-dir, T3CODE_HOME, or ~/.t3)."""
    cmd = list(t3_cmd or ())
    for i, arg in enumerate(cmd):
        if arg == "--base-dir" and i + 1 < len(cmd):
            return os.path.expanduser(cmd[i + 1])
        if arg.startswith("--base-dir="):
            return os.path.expanduser(arg.split("=", 1)[1])
    env_dir = (os.environ.get("T3CODE_HOME") or "").strip()
    return os.path.expanduser(env_dir) if env_dir else os.path.expanduser("~/.t3")


def _t3_server_origin(t3_cmd=None):
    """Discover the running local T3 Code server origin from userdata/server-runtime.json."""
    rt_path = os.path.join(_t3_base_dir(t3_cmd), "userdata", "server-runtime.json")
    data = _read_json(rt_path, default={})
    if isinstance(data, dict):
        origin = str(data.get("origin") or "").strip().rstrip("/")
        if origin.startswith(("http://", "https://")):
            return origin
        port = data.get("port")
        if isinstance(port, int) and port > 0:
            return f"http://127.0.0.1:{port}"
    return "http://127.0.0.1:3773"


def _t3_issue_session(t3_cmd, scopes=("orchestration:read", "orchestration:operate"),
                      label="fogg-cancel", ttl="1m"):
    """Mint a short-lived scoped T3 Code bearer session via `t3 auth session issue`."""
    import json
    import subprocess
    argv = [*t3_cmd, "auth", "session", "issue"]
    for sc in scopes:
        argv += ["--scope", sc]
    argv += ["--ttl", ttl, "--label", label, "--json"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return "", "", (r.stderr or r.stdout or "t3 auth session issue failed").strip()[:240]
        obj = json.loads(r.stdout or "{}")
        token = str(obj.get("token") or "").strip()
        sid = str(obj.get("sessionId") or "").strip()
        if not token:
            return "", sid, "T3 Code returned no session token"
        return token, sid, ""
    except FileNotFoundError as e:
        return "", "", str(e)[:240]
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return "", "", str(e)[:240]


def _t3_revoke_session(t3_cmd, session_id):
    """Best-effort revoke a temporary T3 Code bearer session."""
    import subprocess
    if not session_id:
        return
    try:
        subprocess.run([*t3_cmd, "auth", "session", "revoke", str(session_id)],
                       capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _t3_ws_rpc(origin, token, requests, timeout=8.0):
    """Send Effect RPC requests to T3 Code's `/ws?orchestrationProtocol=2` endpoint.

    `requests` is a list of `(tag, payload)` tuples. Returns a list of parsed
    Effect `Exit` dicts corresponding 1:1 to `requests`.
    """
    import base64
    import json
    import socket
    import ssl
    import struct
    import urllib.parse

    if not requests:
        return []
    parsed = urllib.parse.urlparse(origin)
    scheme = (parsed.scheme or "http").lower()
    use_tls = scheme in ("https", "wss")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if use_tls else 80)
    base_path = (parsed.path or "").rstrip("/")
    ws_path = f"{base_path}/ws?orchestrationProtocol=2"

    raw_sock = socket.create_connection((host, port), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=host) if use_tls else raw_sock
    sock.settimeout(timeout)

    buf = bytearray()

    def _exact(n):
        while len(buf) < n:
            chunk = sock.recv(max(4096, n - len(buf)))
            if not chunk:
                raise EOFError("T3 Code WebSocket closed unexpectedly")
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    def _ws_send(opcode, data_bytes):
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        n = len(data_bytes)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        header += mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data_bytes))
        sock.sendall(bytes(header) + masked)

    def _ws_recv_text():
        msg_chunks = []
        while True:
            b1, b2 = _exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", _exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", _exact(8))[0]
            mask_key = _exact(4) if masked else b""
            payload = _exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
            if opcode == 0x9:  # Ping -> Pong
                _ws_send(0xA, payload)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x8:  # Close
                raise EOFError("T3 Code WebSocket closed by server")
            if opcode in (0x0, 0x1, 0x2):
                msg_chunks.append(payload)
                if fin:
                    return b"".join(msg_chunks).decode("utf-8", errors="replace")

    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        http_req = (
            f"GET {ws_path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Origin: {origin}\r\n"
            f"Authorization: Bearer {token}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        sock.sendall(http_req.encode("utf-8"))
        hdr_buf = b""
        while b"\r\n\r\n" not in hdr_buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise EOFError("T3 Code closed connection during WebSocket handshake")
            hdr_buf += chunk
        hdr_raw, leftover = hdr_buf.split(b"\r\n\r\n", 1)
        if leftover:
            buf.extend(leftover)
        status_line = hdr_raw.split(b"\r\n", 1)[0].decode("utf-8", errors="replace")
        if " 101 " not in status_line:
            raise RuntimeError(f"T3 Code WebSocket handshake failed: {status_line}")

        results = {}
        pending = {}
        for idx, (tag, payload) in enumerate(requests, 1):
            req_id = str(idx)
            pending[req_id] = idx - 1
            frame = {
                "_tag": "Request",
                "id": req_id,
                "tag": tag,
                "payload": payload,
                "headers": [],
            }
            _ws_send(0x1, json.dumps(frame, ensure_ascii=False).encode("utf-8"))

        deadline = time.monotonic() + timeout
        while len(results) < len(pending):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for T3 Code RPC response")
            sock.settimeout(remaining)
            raw_text = _ws_recv_text()
            try:
                msg = json.loads(raw_text)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("_tag") == "Exit":
                rid = str(msg.get("requestId") or "")
                if rid in pending:
                    results[rid] = msg.get("exit") or {}
        try:
            _ws_send(0x8, b"")
        except OSError:
            pass
        return [results[str(i)] for i in range(1, len(requests) + 1)]
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _t3_list_project_threads(t3_cmd, repo, timeout=6.0):
    """List T3 Code threads for `repo` via `t3 thread list --project <repo> --json`."""
    import json
    import subprocess
    try:
        r = subprocess.run([*t3_cmd, "thread", "list", "--project", repo, "--json"],
                           capture_output=True, text=True, timeout=timeout)
        if r.returncode == 0:
            data = json.loads(r.stdout or "[]")
            if isinstance(data, list):
                return [t for t in data if isinstance(t, dict)]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return []


def _t3_show_thread(t3_cmd, tid, timeout=6.0):
    """Inspect one T3 Code thread via `t3 thread show --json <tid>`."""
    import json
    import subprocess
    if not tid:
        return {}
    try:
        r = subprocess.run([*t3_cmd, "thread", "show", "--json", tid],
                           capture_output=True, text=True, timeout=timeout)
        if r.returncode == 0:
            obj = json.loads(r.stdout or "{}")
            if isinstance(obj, dict):
                th = obj.get("thread")
                return th if isinstance(th, dict) else obj
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {}


def _t3_known_evolve_thread_ids(limit=40):
    """Return thread IDs known to have been dispatched by Fogg (`evolve_thread.json` + `evolve.jsonl`)."""
    import json
    ids = []
    saved = _evolve_load_thread()
    stid = str(saved.get("thread_id") or "").strip()
    if stid:
        ids.append(stid)
    try:
        with open(evolve_log_path(), encoding="utf-8") as f:
            lines = f.readlines()[-limit:]
        for raw in reversed(lines):
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            tid = str(e.get("thread_id") or "").strip()
            if tid and tid not in ids:
                ids.append(tid)
    except OSError:
        pass
    return ids


def _t3_utc_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def evolve_thread_status(cfg, thread_id="", check_live=True):
    """Return structured status for the active/latest Fogg T3 Code upgrade thread."""
    si = self_improve_settings(cfg)
    t3 = si["t3_command"]
    saved = _evolve_load_thread()
    known_ids = set(_t3_known_evolve_thread_ids())
    target_tid = str(thread_id or saved.get("thread_id") or "").strip()
    title = str(saved.get("title") or "").strip()
    link = str(saved.get("link") or "").strip()
    status = "unknown"
    active_threads = []

    if check_live:
        threads = _t3_list_project_threads(t3, si["repo"], timeout=4.0)
        by_id = {str(t.get("threadId") or t.get("id") or ""): t for t in threads}
        for th in threads:
            if th.get("parentThreadId"):
                continue
            tid = str(th.get("threadId") or th.get("id") or "").strip()
            st = str(th.get("status") or "").strip().lower()
            th_title = str(th.get("title") or "").strip()
            is_fogg = (
                tid in known_ids
                or (str(th.get("creationSource") or "").lower() == "mcp" and th_title.lower().startswith("fogg"))
            )
            if st in _EVOLVE_ACTIVE_STATUSES and is_fogg:
                active_threads.append({
                    "thread_id": tid,
                    "title": th_title,
                    "status": st,
                    "link": str(th.get("link") or ""),
                })
        info = by_id.get(target_tid) if target_tid else None
        if not info and target_tid:
            info = _t3_show_thread(t3, target_tid, timeout=4.0)
        if isinstance(info, dict) and info:
            status = str(info.get("status") or "unknown").strip().lower()
            title = str(info.get("title") or title).strip()
            link = str(info.get("link") or link).strip()
        if status not in _EVOLVE_ACTIVE_STATUSES and active_threads:
            newest = active_threads[0]
            target_tid = newest["thread_id"]
            title = newest["title"] or title
            link = newest["link"] or link
            status = newest["status"]

    active = status in _EVOLVE_ACTIVE_STATUSES or bool(active_threads)
    return {
        "thread_id": target_tid,
        "title": title,
        "link": link,
        "status": status,
        "active": active,
        "active_count": len(active_threads) if active_threads else (1 if active else 0),
        "active_threads": active_threads,
    }


def evolve_cancel(cfg, thread_id="", cancel_all=False, reason="Cancelled by user via Fogg"):
    """Immediately interrupt running T3 Code upgrade turn(s) and cancel any queued messages.

    Uses T3 Code's Orchestration v2 WebSocket RPC (`queued-run.cancel` + `thread.stop`)
    with an ephemeral scoped bearer session (always revoked in `finally`) rather than
    sending a follow-up prompt via `t3 thread send` (which only queues behind active turns).
    """
    import uuid

    si = self_improve_settings(cfg)
    t3 = si["t3_command"]
    _write_evolve_cancel_at(now_ms())

    with locked("evolve_send", wait=15):
        saved = _evolve_load_thread()
        known_ids = _t3_known_evolve_thread_ids()
        known_set = set(known_ids)
        project_threads = _t3_list_project_threads(t3, si["repo"], timeout=6.0)
        by_id = {str(t.get("threadId") or t.get("id") or ""): t for t in project_threads}

        targets = []  # list of {"thread_id", "title", "link", "status"}
        seen = set()

        def _add_target(tid, fallback_title="", fallback_link="", fallback_status=""):
            tid = str(tid or "").strip()
            if not tid or tid in seen:
                return
            info = by_id.get(tid) or _t3_show_thread(t3, tid, timeout=6.0) or {}
            targets.append({
                "thread_id": tid,
                "title": str(info.get("title") or fallback_title or "").strip(),
                "link": str(info.get("link") or fallback_link or "").strip(),
                "status": str(info.get("status") or fallback_status or "").strip().lower(),
            })
            seen.add(tid)

        if thread_id:
            _add_target(thread_id)
        elif cancel_all:
            for th in project_threads:
                if th.get("parentThreadId"):
                    continue
                st = str(th.get("status") or "").strip().lower()
                if st in _EVOLVE_ACTIVE_STATUSES:
                    _add_target(th.get("threadId") or th.get("id"))
            if saved.get("thread_id"):
                _add_target(saved["thread_id"], saved.get("title", ""), saved.get("link", ""))
        else:
            saved_tid = str(saved.get("thread_id") or "").strip()
            saved_info = (by_id.get(saved_tid) or _t3_show_thread(t3, saved_tid, timeout=6.0)) if saved_tid else {}
            saved_status = str((saved_info or {}).get("status") or "").strip().lower()
            if saved_tid and saved_status in _EVOLVE_ACTIVE_STATUSES:
                _add_target(saved_tid, saved.get("title", ""), saved.get("link", ""), saved_status)
            else:
                # Look for the newest currently active Fogg-dispatched thread in this repo.
                active_fogg = None
                for th in project_threads:
                    if th.get("parentThreadId"):
                        continue
                    tid = str(th.get("threadId") or th.get("id") or "").strip()
                    st = str(th.get("status") or "").strip().lower()
                    th_title = str(th.get("title") or "").strip()
                    is_fogg = (
                        tid in known_set
                        or (str(th.get("creationSource") or "").lower() == "mcp" and th_title.lower().startswith("fogg"))
                    )
                    if st in _EVOLVE_ACTIVE_STATUSES and is_fogg:
                        active_fogg = th
                        break
                if active_fogg:
                    _add_target(active_fogg.get("threadId") or active_fogg.get("id"))
                elif saved_tid:
                    # Still inspect saved thread in case it has queued runs waiting.
                    _add_target(saved_tid, saved.get("title", ""), saved.get("link", ""), saved_status)
                elif known_ids:
                    _add_target(known_ids[0])

        if not targets:
            msg = "No active T3 Code upgrade to cancel."
            return {
                "ok": True, "cancelled": False, "active_stopped": 0,
                "queued_cancelled": 0, "threads": [], "message": msg,
            }

        token, session_id, tok_err = _t3_issue_session(
            t3, scopes=("orchestration:read", "orchestration:operate"),
            label="fogg-cancel", ttl="1m",
        )
        if not token:
            err = tok_err or "Could not authenticate with T3 Code"
            _evolve_log_append({"ok": False, "action": "cancel", "backend": "t3",
                                "thread_id": targets[0]["thread_id"], "error": err})
            return {
                "ok": False, "cancelled": False, "active_stopped": 0,
                "queued_cancelled": 0, "threads": targets,
                "error": err, "message": f"Could not reach T3 Code to cancel: {err}",
            }

        origin = _t3_server_origin(t3)
        active_stopped = 0
        queued_cancelled = 0
        outcomes = []
        rpc_error = ""

        try:
            proj_reqs = [("orchestration.getThreadProjection", {"threadId": t["thread_id"]}) for t in targets]
            proj_exits = _t3_ws_rpc(origin, token, proj_reqs, timeout=8.0)

            dispatch_reqs = []
            dispatch_meta = []  # (target_index, kind, run_id)
            per_target = []

            for idx, (target, p_exit) in enumerate(zip(targets, proj_exits)):
                tid = target["thread_id"]
                queued_ids = []
                proj_active = False
                proj_ok = isinstance(p_exit, dict) and p_exit.get("_tag") == "Success"
                if proj_ok:
                    val = p_exit.get("value") or {}
                    runs = val.get("runs") if isinstance(val, dict) else []
                    if isinstance(runs, list):
                        for run in runs:
                            if not isinstance(run, dict):
                                continue
                            rst = str(run.get("status") or "").strip().lower()
                            rid = str(run.get("id") or "").strip()
                            if rst == "queued" and rid:
                                queued_ids.append(rid)
                            elif rst in _EVOLVE_ACTIVE_STATUSES:
                                proj_active = True
                was_active = (target["status"] in _EVOLVE_ACTIVE_STATUSES) or proj_active
                # Cancel queued runs BEFORE stopping the active turn so nothing queued fires on stop.
                for qid in queued_ids:
                    dispatch_reqs.append(("orchestration.dispatchCommand", {
                        "type": "queued-run.cancel",
                        "commandId": str(uuid.uuid4()),
                        "threadId": tid,
                        "runId": qid,
                        "createdAt": _t3_utc_now(),
                    }))
                    dispatch_meta.append((idx, "queued", qid))
                if was_active or not proj_ok:
                    dispatch_reqs.append(("orchestration.dispatchCommand", {
                        "type": "thread.stop",
                        "commandId": str(uuid.uuid4()),
                        "threadId": tid,
                        "createdAt": _t3_utc_now(),
                    }))
                    dispatch_meta.append((idx, "stop", ""))
                per_target.append({
                    **target,
                    "was_active": was_active,
                    "proj_ok": proj_ok,
                    "stopped": False,
                    "queued_cancelled": 0,
                })

            if dispatch_reqs:
                cmd_exits = _t3_ws_rpc(origin, token, dispatch_reqs, timeout=8.0)
                for (t_idx, kind, _rid), c_exit in zip(dispatch_meta, cmd_exits):
                    ok_cmd = isinstance(c_exit, dict) and c_exit.get("_tag") == "Success"
                    if ok_cmd:
                        if kind == "queued":
                            per_target[t_idx]["queued_cancelled"] += 1
                            queued_cancelled += 1
                        elif kind == "stop":
                            per_target[t_idx]["stopped"] = True
                            if per_target[t_idx]["was_active"] or (not per_target[t_idx]["proj_ok"] and not per_target[t_idx]["status"]):
                                active_stopped += 1
                    elif kind == "stop" and not rpc_error:
                        rpc_error = f"thread.stop failed for {per_target[t_idx]['thread_id']}"
            outcomes = per_target
        except Exception as e:
            rpc_error = str(e)[:240]
            outcomes = targets
        finally:
            _t3_revoke_session(t3, session_id)

        if rpc_error and active_stopped == 0 and queued_cancelled == 0:
            _evolve_log_append({"ok": False, "action": "cancel", "backend": "t3",
                                "thread_id": targets[0]["thread_id"], "error": rpc_error})
            return {
                "ok": False, "cancelled": False, "active_stopped": 0,
                "queued_cancelled": 0, "threads": outcomes,
                "error": rpc_error, "message": f"Could not cancel the T3 Code upgrade: {rpc_error}",
            }

        cancelled_any = (active_stopped > 0) or (queued_cancelled > 0)
        if active_stopped and queued_cancelled:
            q_txt = "1 queued message" if queued_cancelled == 1 else f"{queued_cancelled} queued messages"
            if active_stopped == 1:
                msg = f"Stopped the T3 Code upgrade and cleared {q_txt}."
            else:
                msg = f"Stopped {active_stopped} T3 Code upgrades and cleared {q_txt}."
        elif active_stopped == 1:
            msg = "Stopped the running T3 Code upgrade."
        elif active_stopped > 1:
            msg = f"Stopped {active_stopped} running T3 Code upgrades."
        elif queued_cancelled:
            q_txt = "1 queued T3 Code message" if queued_cancelled == 1 else f"{queued_cancelled} queued T3 Code messages"
            msg = f"Cleared {q_txt}."
        else:
            msg = "The T3 Code upgrade had already finished."

        _evolve_log_append({
            "ok": True,
            "action": "cancel",
            "backend": "t3",
            "thread_id": targets[0]["thread_id"],
            "thread_ids": [t["thread_id"] for t in targets],
            "active_stopped": active_stopped,
            "queued_cancelled": queued_cancelled,
            "reason": reason,
            "request": msg,
        })
        return {
            "ok": True,
            "cancelled": cancelled_any,
            "active_stopped": active_stopped,
            "queued_cancelled": queued_cancelled,
            "threads": outcomes,
            "message": msg,
        }


def evolve_enqueue(cfg, request, heard, window=None, new_thread=False, title="",
                   include_logs=False, is_bug_report=False):
    """Write a self-improvement payload and dispatch it asynchronously to T3 Code."""
    import json
    os.makedirs(STATE_DIR, exist_ok=True)
    ts = now_ms()
    payload = {
        "request": request,
        "heard": heard,
        "window": window or {},
        "new_thread": bool(new_thread),
        "title": (title or "").strip(),
        "include_logs": bool(include_logs),
        "is_bug_report": bool(is_bug_report),
        "queued_at_ms": ts,
    }
    pfile = os.path.join(STATE_DIR, f"evolve-pending-{ts}-{os.getpid()}.json")
    with open(pfile, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    spawn([os.path.join(HERE, "fogg"), "evolve", "_send", pfile], "evolve.log")
    return pfile


def _t3_thread_model(t3_cmd, tid):
    """Inspect a single T3 Code thread (even if archived) for its (providerInstanceId, model)."""
    th = _t3_show_thread(t3_cmd, tid, timeout=10)
    if th:
        prov = str(th.get("providerInstanceId") or "").strip()
        mod = str(th.get("model") or "").strip()
        if mod:
            return prov, mod
    return "", ""


def _infer_t3_model(t3_cmd, repo, prev_tid="", saved=None):
    """Look up (providerInstanceId, model) for `repo` in T3 Code when `[self_improve]`
    has no explicit provider/model and the project has no default.

    Checks, in order:
      1. Active threads for `repo` (`t3 thread list --project <repo> --json`)
      2. The previous saved thread via `t3 thread show --json <prev_tid>` (works even when archived)
      3. Cached `provider`/`model` stored in `evolve_thread.json`
    """
    for th in _t3_list_project_threads(t3_cmd, repo, timeout=10):
        prov = str(th.get("providerInstanceId") or "").strip()
        mod = str(th.get("model") or "").strip()
        if prov and mod:
            return prov, mod
    if prev_tid:
        prov, mod = _t3_thread_model(t3_cmd, prev_tid)
        if mod:
            return prov, mod
    if isinstance(saved, dict):
        prov = str(saved.get("provider") or "").strip()
        mod = str(saved.get("model") or "").strip()
        if mod:
            return prov, mod
    return "", ""


def evolve_send_to_t3(cfg, payload):
    """Send a self-improvement prompt to T3 Code, falling back to a terminal if T3 Code is unavailable."""
    import subprocess
    si = self_improve_settings(cfg)
    req_text, heard_text_val = payload.get("request", ""), payload.get("heard", "")
    explicit_prompt = payload.get("prompt")

    def _prompt(is_followup=False, in_worktree=None, background=True):
        if explicit_prompt:
            return explicit_prompt
        return build_evolve_prompt(
            cfg, req_text, heard_text_val, payload.get("window"),
            is_followup=is_followup,
            include_logs=bool(payload.get("include_logs")),
            is_bug_report=bool(payload.get("is_bug_report")),
            in_worktree=in_worktree,
            background=background,
        )

    want_new = _wants_new_evolve_thread(heard_text_val, req_text, explicit=payload.get("new_thread"))
    thread_title = _evolve_thread_title(si, request=req_text, explicit_title=payload.get("title", ""), want_new=want_new)
    t3 = si["t3_command"]

    if payload.get("force_terminal"):
        with locked("evolve_send", wait=30):
            fb = evolve_run_in_terminal(
                cfg,
                {**payload, "prompt": _prompt(is_followup=False, in_worktree=False, background=False)},
                reason="requested terminal mode",
            )
            if fb.get("ok"):
                return fb
            err = fb.get("error") or "terminal fallback failed"
            _evolve_log_append({"ok": False, "backend": "terminal", "heard": heard_text_val, "request": req_text, "error": err})
            overlay("error", text="Could not open upgrade terminal · see fogg evolve log", hold=3200)
            return {"ok": False, "backend": "terminal", "error": err}

    def _run_t3(argv, prompt_text):
        try:
            r = subprocess.run(argv, input=prompt_text, capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                return True, *_parse_t3_thread_output(r.stdout), "", False
            return False, "", "", (r.stderr or r.stdout).strip()[:240], False
        except FileNotFoundError as e:
            return False, "", "", str(e)[:240], True
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, "", "", str(e)[:240], False

    with locked("evolve_send", wait=30):
        queued_at = int(payload.get("queued_at_ms") or 0)
        if queued_at and queued_at <= _evolve_cancel_at_ms():
            _evolve_log_append({
                "ok": True, "action": "cancel", "backend": "t3", "skipped": True,
                "heard": heard_text_val, "request": req_text,
            })
            return {"ok": True, "cancelled": True, "skipped": True}
        saved = _evolve_load_thread()
        prev_tid = str(saved.get("thread_id") or "")
        reuse_saved = (si["thread_mode"] == "persistent") and not want_new
        tid = prev_tid if reuse_saved else ""
        link = str(saved.get("link") or "") if reuse_saved else ""
        provider = si["provider"] or str(saved.get("provider") or "").strip()
        model = si["model"] or str(saved.get("model") or "").strip()
        sent_ok = started_fresh = cli_missing = False
        err = ""

        if tid:
            ok, ntid, nlink, err, cli_missing = _run_t3([*t3, "thread", "send", "--json", tid, "-"], _prompt(is_followup=True))
            if ok:
                tid, link, sent_ok = ntid or tid, nlink or link, True

        if not sent_ok and not cli_missing:
            provider, model = si["provider"], si["model"]
            if not model:
                ip, im = _infer_t3_model(t3, si["repo"], prev_tid=prev_tid, saved=saved)
                provider, model = provider or ip, im
            argv = [*t3, "thread", "start", "--title", thread_title, "--json"]
            if si.get("worktree", True):
                base_branch = _git_default_branch(si["repo"])
                if base_branch:
                    argv += ["--worktree", base_branch]
            if model:
                argv += (["--provider", provider] if provider else []) + ["--model", model]
            ok, ntid, nlink, err, cli_missing = _run_t3([*argv, si["repo"], "-"], _prompt(is_followup=False))
            if ok:
                tid, link, sent_ok, started_fresh, err = ntid, nlink, True, True, ""

        if sent_ok:
            if not model and tid:
                sp, sm = _t3_thread_model(t3, tid)
                provider, model = provider or sp, sm
            if si["thread_mode"] == "persistent" and tid:
                record = {"thread_id": tid, "link": link, "repo": si["repo"], "title": thread_title,
                          "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "turns": 1 if started_fresh else int(saved.get("turns") or 0) + 1}
                if provider:
                    record["provider"] = provider
                if model:
                    record["model"] = model
                _evolve_save_thread(record)
            _evolve_log_append({"ok": True, "backend": "t3", "heard": heard_text_val, "request": req_text,
                                "thread_id": tid, "link": link, "new_thread": started_fresh, "title": thread_title})
            return {"ok": True, "backend": "t3", "thread_id": tid, "link": link, "new_thread": started_fresh}

        t3_err = err or (f"T3 Code CLI not found ({t3[0]})" if cli_missing else "t3 thread dispatch failed")
        if si["fallback"] == "terminal":
            fb = evolve_run_in_terminal(
                cfg,
                {**payload, "prompt": _prompt(is_followup=False, in_worktree=False, background=False)},
                reason=t3_err,
            )
            if fb.get("ok"):
                if not cli_missing:
                    overlay("done", text=f"T3 Code unavailable · opened in {fb['terminal']}", hold=2800)
                return fb
            fb_err = fb.get("error") or "terminal fallback failed"
            combined = f"T3 Code: {t3_err}; Terminal fallback: {fb_err}"
            _evolve_log_append({"ok": False, "heard": heard_text_val, "request": req_text, "error": combined})
            overlay("error", text="Could not reach T3 Code or open terminal · see fogg evolve log", hold=3200)
            return {"ok": False, "error": combined}

        _evolve_log_append({"ok": False, "heard": heard_text_val, "request": req_text, "error": t3_err})
        overlay("error", text="Could not reach T3 Code · see fogg evolve log", hold=3200)
        return {"ok": False, "error": t3_err}


def cmd_evolve(cfg, argv):
    """fogg evolve on|off|status|now|cancel|rules|forget|clear|thread|reset|log"""
    import json
    what, rest = (argv[0], argv[1:]) if argv else ("status", [])
    if what == "on":
        if os.environ.get("FOGG_PRODUCTION", "").strip().lower() in ("1", "true", "yes"):
            raise Problem("Cannot enable self-improvement while FOGG_PRODUCTION is set")
        set_self_improve(True)
        print("Self-improvement mode: on (dev only; disable before shipping with `fogg evolve off`)")
        si = self_improve_settings(cfg)
        t3s = t3_code_status(cfg)
        if not t3s["installed"] and not (si["fallback"] == "terminal" and t3s["fallback_ready"]):
            print(
                "Note: neither T3 Code nor a coding CLI was detected. "
                "Learned preferences will work, but code upgrades need T3 Code "
                f"({t3s['install_hint']}) or a coding CLI (claude, codex, opencode, gemini, ...)."
            )
        return 0
    if what == "off":
        set_self_improve(False)
        print("Self-improvement mode: off")
        return 0
    if what == "status":
        si, rules, saved = self_improve_settings(cfg), learned_rules(cfg), _evolve_load_thread()
        t3s = t3_code_status(cfg)
        print(f'Self-improvement: {"on" if self_improve_enabled(cfg) else "off"} (mode={si["thread_mode"]}, repo={si["repo"]})')
        t3_desc = f"{t3s['cli_path']} (installed)" if t3s["cli_installed"] else f"{' '.join(si['t3_command'])} (not installed — recommend {t3s['install_hint']})"
        print(f"T3 Code CLI: {t3_desc}")
        if si["fallback"] == "terminal":
            if t3s["fallback_ready"]:
                fb_desc = f"{t3s['fallback_terminal']} + {t3s['fallback_agent']}"
            elif t3s["fallback_terminal"]:
                fb_desc = f"unavailable ({t3s['fallback_terminal']} found, but no coding CLI — install claude/codex/etc. or set agent_command)"
            else:
                fb_desc = "unavailable (no terminal found)"
            print(f"Terminal fallback: on ({fb_desc})")
        else:
            print("Terminal fallback: off")
        print(f"Learned rules: {len(rules)} ({si['rules_path']})")
        if saved.get("thread_id"):
            print(f"Active T3 thread: {saved['thread_id']}" + (f"  {saved['link']}" if saved.get("link") else ""))
        return 0
    if what == "now":
        new_thread, force_terminal, include_logs, title, words, it = False, False, False, "", [], iter(rest)
        for a in it:
            if not words and a in ("--new", "-n", "--new-thread"):
                new_thread = True
            elif not words and a in ("--terminal", "-t"):
                force_terminal = True
            elif not words and a in ("--logs", "--include-logs"):
                include_logs = True
            elif not words and a == "--title":
                title = next(it, "").strip()
            else:
                words.append(a)
        req = " ".join(words).strip()
        if not req:
            print("Usage: fogg evolve now [--new] [--terminal] [--logs] [--title TITLE] REQUEST...", file=sys.stderr)
            return 1
        win = focused_window()
        res = evolve_send_to_t3(cfg, {
            "request": req, "heard": req, "window": win, "new_thread": new_thread,
            "force_terminal": force_terminal, "include_logs": include_logs, "title": title,
        })
        if not res.get("ok"):
            raise Problem(res.get("error") or "Failed to dispatch upgrade")
        if res.get("backend") == "terminal":
            extra = f" (T3 Code fallback: {res['t3_error']})" if res.get("t3_error") and not force_terminal else ""
            print(f"Opened upgrade in terminal ({res.get('terminal')} · {res.get('agent')}){extra}\nPrompt: {res.get('prompt_file')}")
        else:
            print(f"Dispatched to T3 Code thread {res.get('thread_id')}" + (f"\n{res['link']}" if res.get("link") else ""))
        return 0
    if what in ("cancel", "stop"):
        cancel_all, target_tid = False, ""
        for a in rest:
            if a in ("--all", "-a", "all"):
                cancel_all = True
            elif not a.startswith("-") and not target_tid:
                target_tid = a.strip()
        res = evolve_cancel(cfg, thread_id=target_tid, cancel_all=cancel_all)
        if not res.get("ok"):
            raise Problem(res.get("error") or res.get("message") or "Failed to cancel T3 Code upgrade")
        print(res.get("message") or "Cancelled T3 Code upgrade.")
        return 0
    if what == "rules":
        rules = learned_rules(cfg)
        print("\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1)) if rules else "No learned rules yet.")
        return 0
    if what == "clear":
        learned_apply(cfg, "clear", "")
        print("Learned rules remaining: 0")
        return 0
    if what == "forget":
        pattern = " ".join(rest).strip()
        if not pattern:
            print("Usage: fogg evolve forget PATTERN | all", file=sys.stderr)
            return 1
        print(f"Learned rules remaining: {len(learned_apply(cfg, 'clear' if pattern.lower() == 'all' else 'remove', pattern))}")
        return 0
    if what == "thread":
        saved = _evolve_load_thread()
        if not saved.get("thread_id"):
            print("No active T3 Code self-evolution thread yet.")
        else:
            print(f"Thread: {saved['thread_id']}" + (f"\nLink:   {saved['link']}" if saved.get("link") else "")
                  + f"\nTurns:  {saved.get('turns', 1)}  (updated {saved.get('updated_at', '-')})")
        return 0
    if what == "reset":
        try:
            os.unlink(evolve_thread_path())
        except OSError:
            pass
        print("Cleared saved T3 Code thread. Next evolution request will open a fresh thread.")
        return 0
    if what == "log":
        n = int(rest[0]) if rest and rest[0].isdigit() else 15
        try:
            with open(evolve_log_path(), encoding="utf-8") as f:
                lines = f.readlines()[-n:]
        except OSError:
            print("No self-evolution dispatches yet.")
            return 0
        for raw in lines:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            status = ("CANCEL" if e.get("action") == "cancel" else "OK") if e.get("ok") else f"ERR ({e.get('error', '')})"
            if e.get("backend") == "terminal":
                tag = f" [terminal: {e.get('terminal', '?')}/{e.get('agent', 'shell')}]"
            else:
                tag = f" [{e['thread_id']}]" if e.get("thread_id") else ""
            print(f"{e.get('time')}  {status}{tag}\n    {e.get('request') or e.get('heard')}")
        return 0
    if what == "_send" and rest:
        pfile = rest[0]
        payload = _read_json(pfile, default=None)
        try:
            os.unlink(pfile)
        except OSError:
            pass
        return 0 if (isinstance(payload, dict) and evolve_send_to_t3(cfg, payload).get("ok")) else 1
    print("Usage: fogg evolve on|off|status|now|cancel|rules|forget|clear|thread|reset|log", file=sys.stderr)
    return 1


def _announce_message(cfg, text, *, quiet=False, no_log=False, heard="(Fogg upgrade complete)",
                      source="announce", extra_event=None, allow_followup=False):
    """Speak or show an asynchronous update once Fogg and the microphone are idle."""
    deadline = time.monotonic() + 30.0
    while read("recording") and time.monotonic() < deadline:
        time.sleep(0.1)
    event = None
    will_resume_mpris = False
    keep_for_followup = False
    with locked("busy", wait=30) as busy:
        record_last_reply(text, source=source)
        if not busy.held:
            overlay("done", text=text, kind="answer", hold=reading_ms(cfg, text))
            return 0
        spoken = None
        if not quiet and voice_enabled(cfg):
            try:
                with audio_paused(cfg, "fogg-announce"):
                    spoken = speak_answer(cfg, text)
            except (Problem, OSError):
                spoken = None
        if not spoken:
            overlay_start()
            overlay("done", text=text, kind="answer", hold=reading_ms(cfg, text))
        event = {
            "heard": heard,
            "window": {},
            "did": [{"route": "answer", "args": {"text": text}}],
            "announce": True,
            **(extra_event or {}),
        }
        if spoken:
            event.update(spoken)
        if not no_log:
            log_event(**event)
        followup_holder = _prepare_followup_audio_hold(cfg, event) if allow_followup else ""
        keep_for_followup = bool(followup_holder)
        will_resume_mpris = (not keep_for_followup) and audio_will_resume_mpris(cfg)
    if allow_followup and event is not None and not read("recording"):
        if run_playback_barge_in(cfg):
            if followup_holder:
                audio_release(cfg, followup_holder)
        elif not _handoff_followup_from_key(cfg, event, will_resume_mpris=will_resume_mpris, keep_audio=keep_for_followup) and followup_holder:
            audio_release(cfg, followup_holder)
    else:
        clear_pending_playback_barge_in()
    return 0


def cmd_announce(cfg, argv):
    """Speak or show an asynchronous update (e.g. when a self-evolution finishes),
    waiting patiently until fogg and the microphone are idle."""
    quiet = False
    no_log = False
    heard = "(Fogg upgrade complete)"
    words = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if not words and a == "--quiet":
            quiet = True
        elif not words and a == "--no-log":
            no_log = True
        elif not words and a == "--heard" and i + 1 < len(argv):
            heard = argv[i + 1]
            i += 1
        else:
            words.append(a)
        i += 1
    text = " ".join(words).strip()
    if not text:
        print("Usage: fogg announce [--quiet] [--no-log] [--heard LABEL] TEXT...", file=sys.stderr)
        return 1
    return _announce_message(cfg, text, quiet=quiet, no_log=no_log, heard=heard)


# ---------------------------------------------------- config default sync --

def _scan_route_blocks(lines):
    """Yield (name, start, block_end, section_cut, raw_toml) for each valid [[route]] block."""
    import tomllib
    starts = [i for i, ln in enumerate(lines) if ln.strip() == "[[route]]"]
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(lines)
        cut = end
        for j in range(start + 1, end):
            s = lines[j].strip()
            if s.startswith("[") and not s.startswith("[route.") and not s.startswith("[[route."):
                cut = j
                break
        block_end = cut
        while block_end > start and (not lines[block_end - 1].strip() or lines[block_end - 1].lstrip().startswith("#")):
            block_end -= 1
        raw = "".join(lines[start:block_end]).rstrip() + "\n"
        try:
            parsed = tomllib.loads(raw)
        except tomllib.TOMLDecodeError:
            continue
        rlist = parsed.get("route")
        if isinstance(rlist, list) and rlist and isinstance(rlist[0], dict):
            name = str(rlist[0].get("name") or "").strip()
            if name:
                yield name, start, block_end, cut, raw


def _extract_route_blocks(toml_text):
    """Extract ordered (name, raw_toml_block) pairs for each [[route]] entry in a TOML file."""
    return [(name, raw) for name, _start, _end, _cut, raw in _scan_route_blocks(toml_text.splitlines(keepends=True))]


def _capitalize_fogg_prose(text):
    """Capitalize standalone lowercase 'fogg' -> 'Fogg' in user-facing prose while preserving
    paths (~/.config/fogg), IDs (easternvikings.fogg, fogg-voice), and backticked CLI commands."""
    import re
    pat = re.compile(
        r"`[^`]*`"
        r"|[~./][^\s'\"`,;)]*fogg[^\s'\"`,;)]*"
        r"|\b[a-z0-9_-]+\.fogg\b"
        r"|\bfogg[-_][a-z0-9_-]+\b"
        r"|\bfogg\b"
    )
    return pat.sub(lambda m: "Fogg" if m.group(0) == "fogg" else m.group(0), text)


def _migrate_config_brand_casing(toml_text):
    """Safely capitalize product name 'fogg' -> 'Fogg' in user-facing prompt, thread title,
    and route descriptions without modifying technical keys, paths, or user overrides."""
    import re
    out = []
    section = ""
    in_route = False
    in_prompt_ml = False
    for ln in toml_text.splitlines(keepends=True):
        stripped = ln.strip()
        if in_prompt_ml:
            out.append(_capitalize_fogg_prose(ln))
            if '"""' in ln:
                in_prompt_ml = False
            continue
        if stripped.startswith("[[route]]") or stripped.startswith("[route."):
            section = "route"
            in_route = True
            out.append(ln)
            continue
        if stripped.startswith("[") and not stripped.startswith("[[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            in_route = False
            out.append(ln)
            continue
        if section == "model" and re.match(r"^\s*prompt\s*=", ln):
            head, sep, rest = ln.partition("=")
            if '"""' in rest:
                idx = rest.find('"""')
                after = rest[idx + 3:]
                out.append(head + sep + rest[:idx + 3] + _capitalize_fogg_prose(after))
                if '"""' not in after:
                    in_prompt_ml = True
            else:
                out.append(head + sep + _capitalize_fogg_prose(rest))
            continue
        if section == "self_improve" and re.match(r"^\s*thread_title\s*=", ln):
            head, sep, rest = ln.partition("=")
            out.append(head + sep + _capitalize_fogg_prose(rest))
            continue
        if in_route and re.match(r"^\s*description\s*=", ln):
            head, sep, rest = ln.partition("=")
            out.append(head + sep + _capitalize_fogg_prose(rest))
            continue
        out.append(ln)
    return "".join(out)


_DEPRECATED_ROUTES = frozenset({"audio_duck", "makase"})
_DEPRECATED_SECTIONS = frozenset({"makase"})
_DEPRECATED_KEYS = frozenset({
    ("audio", "duck"),
    ("audio", "duck_level"),
    ("audio", "duck_mode"),
    ("audio", "duck_fade_ms"),
    ("audio", "restore_fade_ms"),
    ("audio", "followup_duck"),
    ("self_improve", "live_dir"),
    ("self_improve", "live_branch"),
    ("self_improve", "auto_promote"),
    ("dictation", "language"),
    ("dictation", "languages"),
    ("subtitles", "lt_url"),
    ("subtitles", "language"),
    ("wake", "language"),
    ("voice", "language"),
    ("speech", "reply_listen"),
    ("makase", "enabled"),
    ("makase", "auto_apply_safe"),
    ("makase", "allow_auto_apply"),
    ("makase", "timeout_s"),
})


def _strip_deprecated_config(toml_text, *, remove_routes=(), remove_keys=()):
    """Remove deprecated [[route]] blocks and [section] keys while preserving comments and formatting."""
    import re

    rem_routes = set(remove_routes or ())
    rem_keys = set(remove_keys or ())
    if not rem_routes and not rem_keys:
        return toml_text, []

    removed = []
    lines = toml_text.splitlines(keepends=True)

    # 1. Remove deprecated [[route]] blocks (including their nested [route.*] tables).
    if rem_routes:
        drop_ranges = []
        for name, start, block_end, cut, _raw in _scan_route_blocks(lines):
            if name in rem_routes:
                # Also eat trailing blank lines immediately following the removed block.
                while block_end < cut and not lines[block_end].strip():
                    block_end += 1
                drop_ranges.append((start, block_end))
                removed.append(f"-route.{name}")
        for start, end in reversed(drop_ranges):
            del lines[start:end]

    # 2. Remove deprecated scalar keys inside matching [section] blocks.
    if rem_keys:
        out = []
        section = ""
        for ln in lines:
            stripped = ln.strip()
            if stripped.startswith("[[") and stripped.endswith("]]"):
                section = ""
                out.append(ln)
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1].strip()
                out.append(ln)
                continue
            if section:
                m = re.match(r"^\s*([A-Za-z0-9_-]+)\s*=", ln)
                if m and (section, m.group(1)) in rem_keys:
                    removed.append(f"-{section}.{m.group(1)}")
                    continue
            out.append(ln)
        # Drop now-empty deprecated [section] headers (e.g. legacy [makase]).
        if _DEPRECATED_SECTIONS:
            cleaned = []
            i = 0
            while i < len(out):
                st = out[i].strip()
                if st.startswith("[") and st.endswith("]") and not st.startswith("[["):
                    sec_name = st[1:-1].strip()
                    if sec_name in _DEPRECATED_SECTIONS:
                        j = i + 1
                        has_keys = False
                        while j < len(out):
                            nxt = out[j].strip()
                            if nxt.startswith("["):
                                break
                            if nxt and not nxt.startswith("#"):
                                has_keys = True
                                break
                            j += 1
                        if not has_keys:
                            i += 1
                            while i < len(out) and not out[i].strip():
                                i += 1
                            continue
                cleaned.append(out[i])
                i += 1
            out = cleaned
        lines = out

    return "".join(lines), removed


def _cleanup_legacy_browser_bridge(config_home=None):
    """Remove any legacy Fogg Chromium audio-ducking bridge manifests and --load-extension flag."""
    import shutil
    cfg_home = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    removed = False
    for rel_hdir in (
        os.path.join("chromium", "NativeMessagingHosts"),
        os.path.join("google-chrome", "NativeMessagingHosts"),
        os.path.join("BraveSoftware", "Brave-Browser", "NativeMessagingHosts"),
    ):
        mpath = os.path.join(cfg_home, rel_hdir, "com.fogg.media_bridge.json")
        if os.path.isfile(mpath):
            try:
                os.unlink(mpath)
                removed = True
            except OSError:
                pass

    flags_file = os.path.join(cfg_home, "chromium-flags.conf")
    if os.path.isfile(flags_file):
        try:
            with open(flags_file, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            changed = False
            new_lines = []
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("--load-extension="):
                    raw_val = stripped[len("--load-extension="):]
                    parts = [p.strip() for p in raw_val.split(",") if p.strip()]
                    kept = [
                        p for p in parts
                        if not p.replace("\\", "/").rstrip("/").endswith("/browser/chromium-extension")
                    ]
                    if len(kept) != len(parts):
                        changed = True
                        if kept:
                            new_lines.append("--load-extension=" + ",".join(kept))
                        continue
                new_lines.append(line)
            if changed:
                shutil.copy2(flags_file, f"{flags_file}.bak.{int(time.time())}")
                tmp_f = f"{flags_file}.tmp.{os.getpid()}"
                with open(tmp_f, "w", encoding="utf-8") as f:
                    f.write("\n".join(new_lines) + ("\n" if new_lines else ""))
                os.replace(tmp_f, flags_file)
                removed = True
        except OSError:
            pass
    return removed


def _needs_builtin_route_refresh(name, dst_route, src_route):
    """Return True if `dst_route` is a known older shipped built-in route block that should
    be upgraded to `src_route` without touching user-customized routes."""
    if not isinstance(dst_route, dict) or not isinstance(src_route, dict):
        return False
    desc = str(dst_route.get("description") or "")
    args = dst_route.get("args") if isinstance(dst_route.get("args"), dict) else {}
    if name == "voice" and dst_route.get("action") == "voice":
        if ("pause" not in args or "backend" not in args or ("speed" not in args and "speaker" not in args)) and "spoken voice" in desc.lower():
            return True
    elif name == "wake_word" and dst_route.get("run") == src_route.get("run"):
        if "turn on the wake word" not in desc.lower() and "so that calling its name does nothing" in desc.lower():
            return True
    elif name == "setup_wizard" and dst_route.get("action") == "setup_wizard":
        cmd_arg = args.get("command") if isinstance(args.get("command"), dict) else {}
        cmd_map = cmd_arg.get("map") if isinstance(cmd_arg.get("map"), dict) else {}
        if "goto" in cmd_map or "next" in cmd_map or "skip" not in cmd_map:
            return True
    elif name == "dictation" and dst_route.get("action") == "dictation":
        op_arg = args.get("op") if isinstance(args.get("op"), dict) else {}
        op_map = op_arg.get("map") if isinstance(op_arg.get("map"), dict) else {}
        if "language" in op_map or "lithuanian" in desc.lower():
            return True
    elif name == "model" and dst_route.get("action") == "model":
        if "target" not in args and "active llm provider" in desc.lower():
            return True
    return False


def _replace_route_blocks(toml_text, replacements):
    """Replace named [[route]] blocks in `toml_text` in-place while preserving surrounding content."""
    if not replacements:
        return toml_text, []
    lines = toml_text.splitlines(keepends=True)
    edits = []
    updated = []
    for name, start, block_end, _cut, _raw in _scan_route_blocks(lines):
        if name in replacements:
            edits.append((start, block_end, replacements[name].strip() + "\n"))
            updated.append(f"~route.{name}")
    for start, block_end, new_blk in reversed(edits):
        lines[start:block_end] = [new_blk]
    return "".join(lines), updated


def sync_config_defaults(src_toml_path, dst_toml_path):
    """Safely add any newly introduced scalar/list default keys and built-in [[route]]
    blocks from `src_toml_path` into `dst_toml_path` without overwriting existing user settings."""
    import tempfile
    import tomllib

    if not src_toml_path or not os.path.isfile(src_toml_path) or not dst_toml_path or not os.path.isfile(dst_toml_path):
        return []
    with open(src_toml_path, "r", encoding="utf-8") as f:
        src_text = f.read()
    with open(dst_toml_path, "rb") as f:
        dst = tomllib.load(f)
    src = tomllib.loads(src_text)

    skip_sections = {"route"}
    skip_keys = {
        ("self_improve", "enabled"),
        ("self_improve", "repo"),
    }

    missing = {}

    def _collect(src_tbl, dst_tbl, prefix):
        for k, v in src_tbl.items():
            if not prefix and k in skip_sections:
                continue
            rule = SETTING_RULES.get((prefix, k)) if prefix else None
            is_inline_dict = bool(
                prefix and isinstance(v, dict) and ((rule and rule[0] == "dict_str") or k in ("replacements", "extra"))
            )
            if isinstance(v, dict) and not is_inline_dict:
                sub_prefix = f"{prefix}.{k}" if prefix else k
                sub_dst = dst_tbl.get(k) if isinstance(dst_tbl, dict) and isinstance(dst_tbl.get(k), dict) else {}
                _collect(v, sub_dst, sub_prefix)
                continue
            if not prefix:
                continue
            if (prefix, k) in skip_keys or k.endswith("_key") or k == "api_key":
                continue
            if isinstance(v, list) and any(isinstance(item, dict) for item in v):
                continue
            if not isinstance(dst_tbl, dict) or k not in dst_tbl:
                missing[(prefix, k)] = v

    _collect(src, dst, "")

    # Preserve legacy audio.followup_duck value when migrating to audio.followup_pause.
    if ("audio", "followup_pause") in missing and isinstance(dst.get("audio"), dict) and "followup_duck" in dst["audio"]:
        missing[("audio", "followup_pause")] = bool(dst["audio"]["followup_duck"])

    src_routes_map = {
        str(r.get("name")).strip(): r
        for r in (src.get("route") or ())
        if isinstance(r, dict) and r.get("name")
    }
    dst_routes_map = {
        str(r.get("name")).strip(): r
        for r in (dst.get("route") or ())
        if isinstance(r, dict) and r.get("name")
    }
    src_routes = set(src_routes_map)
    existing_routes = set(dst_routes_map)
    src_blocks = dict(_extract_route_blocks(src_text))
    missing_routes = [
        (name, block)
        for name, block in _extract_route_blocks(src_text)
        if name not in existing_routes
    ]
    refresh_routes = {
        name: src_blocks[name]
        for name in existing_routes & src_routes
        if name in src_blocks and _needs_builtin_route_refresh(name, dst_routes_map[name], src_routes_map[name])
    }
    remove_routes = {name for name in _DEPRECATED_ROUTES if name in existing_routes and name not in src_routes}
    remove_keys = {
        (sec, key)
        for sec, key in _DEPRECATED_KEYS
        if isinstance(dst.get(sec), dict) and key in dst[sec]
        and not (isinstance(src.get(sec), dict) and key in src[sec])
    }

    with open(dst_toml_path, "r", encoding="utf-8") as f:
        dst_text = f.read()
    migrated_text = _migrate_config_brand_casing(dst_text)
    needs_brand_migration = migrated_text != dst_text

    if not missing and not missing_routes and not refresh_routes and not remove_routes and not remove_keys and not needs_brand_migration:
        return []

    dst_parent = os.path.dirname(os.path.abspath(dst_toml_path)) or "."

    def _write_owner_only(target_path, text, prefix):
        fd, tmp_fp = tempfile.mkstemp(prefix=prefix, suffix=".toml.tmp", dir=dst_parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(tmp_fp, 0o600)
            os.replace(tmp_fp, target_path)
        except Exception:
            try:
                os.unlink(tmp_fp)
            except OSError:
                pass
            raise

    try:
        _write_owner_only(dst_toml_path + ".bak", dst_text, ".config-bak-")
    except OSError:
        pass

    added = []
    if missing:
        update_config(missing, path=dst_toml_path)
        added.extend(f"{sec}.{key}" for (sec, key) in sorted(missing))

    if missing_routes or refresh_routes or remove_routes or remove_keys or needs_brand_migration:
        with open(dst_toml_path, "r", encoding="utf-8") as f:
            cur_text = f.read()
        new_text = _migrate_config_brand_casing(cur_text) if needs_brand_migration else cur_text
        stripped_items = []
        if remove_routes or remove_keys:
            new_text, stripped_items = _strip_deprecated_config(
                new_text, remove_routes=remove_routes, remove_keys=remove_keys,
            )
        refreshed_items = []
        if refresh_routes:
            new_text, refreshed_items = _replace_route_blocks(new_text, refresh_routes)
        if missing_routes:
            blocks_text = "\n\n".join(blk.strip() for _, blk in missing_routes) + "\n"
            # Prefer inserting right before the catch-all `ignore` route if present.
            ignore_idx = -1
            for m_pos, ln in enumerate(new_text.splitlines(keepends=True)):
                if ln.strip() == "[[route]]":
                    rest = "".join(new_text.splitlines(keepends=True)[m_pos:m_pos + 6])
                    if 'name = "ignore"' in rest or "name = 'ignore'" in rest:
                        ignore_idx = sum(len(x) for x in new_text.splitlines(keepends=True)[:m_pos])
                        break
            if ignore_idx >= 0:
                before = new_text[:ignore_idx].rstrip()
                after = new_text[ignore_idx:]
                new_text = f"{before}\n\n{blocks_text}\n{after}"
            else:
                sep = "\n\n" if new_text.strip() else ""
                new_text = new_text.rstrip() + sep + blocks_text
        if new_text != cur_text:
            tomllib.loads(new_text)
            _write_owner_only(dst_toml_path, new_text, ".config-sync-")
            if needs_brand_migration and _migrate_config_brand_casing(cur_text) != cur_text:
                added.append("brand.Fogg")
            added.extend(stripped_items)
            added.extend(refreshed_items)
            added.extend(f"route.{name}" for name, _ in missing_routes)

    return added


# ------------------------------------------------------------------- logs --
#
# Local log inspection: collects relevant excerpts from Steam/Proton logs
# (with automatic game name -> Steam AppID resolution), systemd user/system
# journalctl (compacting coredump traces & UFW noise), and fogg's own runtime
# logs, then summarizes them verbally for the user.

LOGS_SUMMARY_PROMPT = """You are Fogg, the voice layer of the user's Linux desktop. \
You just inspected local logs to answer the user's question.
- Be maximally efficient, short, concise, neutral, and to the point (typically 1 short \
sentence, at most 2 if essential). State only what was asked; avoid filler, parenthetical \
asides, extra background, or unsolicited suggestions so it takes as little time as possible \
to hear.
- Lead with the concrete finding or root cause from the logs in plain spoken words: \
no markdown, no code blocks, no backticks, no bullet lists, and no "As an AI".
- Only report what is actually in the logs below. If no matching error or entry was \
found, state briefly what you checked."""

_SECRET_PATTERNS = (
    (r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+", r"\1[REDACTED]"),
    (r"(?i)(x-(?:goog-)?api-key\s*:\s*)[^\s\"']+", r"\1[REDACTED]"),
    (r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{16,}", r"\1[REDACTED]"),
    (r"(?i)\b((?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|token)\s*[=:]\s*[\"']?)[^\s\"',;}{]{6,}", r"\1[REDACTED]"),
    (r"\b(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,})\b", "[REDACTED]"),
)

_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "what", "why", "how",
    "did", "does", "dont", "didnt", "wont", "cant", "not", "was", "were", "are",
    "check", "show", "read", "see", "look", "logs", "log", "error", "errors",
    "crash", "crashed", "fail", "failed", "launch", "start", "open", "game",
    "app", "run", "running", "now", "just", "recent", "latest", "last", "any",
    "my", "me", "in", "on", "of", "to", "is", "it", "a", "an",
})


def logs_settings(cfg):
    l = cfg.get("logs", {}) if isinstance(cfg, dict) else {}
    return {
        "default_since": str(l.get("default_since") or "1h").strip(),
        "max_chars": max(1000, int(l.get("max_chars", 16000))),
        "max_lines": max(10, int(l.get("max_lines", 120))),
        "steam_dir": os.path.expanduser(str(l.get("steam_dir") or "~/.local/share/Steam")),
        "extra_paths": [os.path.expanduser(p) for p in _as_str_list(l.get("extra_paths") or [])],
    }


def _normalize_since(since, default="1h"):
    """Turn a friendly duration ('15m', '2h', 'today') into a safe `journalctl --since` value."""
    import re
    raw = (since or "").strip() or (default or "1h").strip() or "1h"
    low = raw.lower()
    if low in ("today", "yesterday"):
        return low
    m = re.fullmatch(r"(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)(?:\s+ago)?", low)
    if m:
        n, unit = m.group(1), m.group(2)
        if unit.startswith("s"):
            return f"{n} seconds ago"
        if unit.startswith("m"):
            return f"{n} minutes ago"
        if unit.startswith("h"):
            return f"{n} hours ago"
        return f"{n} days ago"
    if not raw.startswith("-") and re.fullmatch(r"[0-9A-Za-z :.+_-]{1,40}", raw):
        return raw
    return _normalize_since(default, "1h") if raw != default else "1 hour ago"


def _redact_log_text(text):
    import re
    out = text or ""
    for pat, repl in _SECRET_PATTERNS:
        out = re.sub(pat, repl, out)
    return out


def _clean_spoken_text(text):
    """Strip accidental markdown formatting so TTS reads clean plain speech."""
    import re
    s = (text or "").strip()
    s = re.sub(r"```[a-zA-Z0-9_-]*\n?", "", s)
    s = s.replace("```", "")
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"(?m)^\s*[-*•]\s+", "", s)
    s = re.sub(r"\s*\n+\s*", " ", s)
    return " ".join(s.split())


def _query_tokens(query):
    import re
    toks = [t for t in re.findall(r"[A-Za-z0-9._+-]+", (query or "").lower())
            if len(t) >= 2 and t not in _STOP_WORDS]
    return list(dict.fromkeys(toks))


def _compact_journal_output(text, max_lines=120, drop_ufw=True):
    """Compact journalctl output: collapse huge multi-line coredump stack traces
    and optionally drop noisy `[UFW BLOCK]` kernel multicast spam."""
    out = []
    cont_count = 0
    dropped_cont = 0
    ufw_dropped = 0

    def flush_cont():
        nonlocal dropped_cont
        if dropped_cont > 0:
            out.append(f"  ... ({dropped_cont} continuation lines omitted)")
            dropped_cont = 0

    for raw in (text or "").splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if drop_ufw and "[UFW BLOCK]" in line:
            ufw_dropped += 1
            continue
        is_cont = line[0].isspace()
        if is_cont:
            cont_count += 1
            if cont_count <= 6:
                out.append("  " + line.strip())
            else:
                dropped_cont += 1
        else:
            flush_cont()
            cont_count = 0
            out.append(line)
    flush_cont()
    if ufw_dropped and not out:
        out.append(f"(Only {ufw_dropped} routine [UFW BLOCK] kernel entries in this window.)")
    return "\n".join(out[-max_lines:])


def _read_log_tail(filepath, max_lines=100, keywords=(), max_bytes=262144, fallback_tail=20):
    """Read the tail of a text log file, optionally filtering by case-insensitive
    keywords with small surrounding context and collapsing repetitive bursts."""
    try:
        size = os.path.getsize(filepath)
        with open(filepath, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()  # discard partial first line
            raw = f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = [ln.rstrip("\r") for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return ""

    # Collapse long runs of near-identical process removal spam (e.g. Steam shutdown bursts).
    collapsed = []
    repeat_tag, repeat_n = "", 0
    for ln in lines:
        is_rm = "Removing process " in ln or "no longer tracking PID " in ln
        if is_rm and "exit code 0" not in ln and "exit code -1" not in ln:
            tag = "removing_proc"
        else:
            tag = ""
        if tag and tag == repeat_tag:
            repeat_n += 1
            continue
        if repeat_n > 2:
            collapsed.append(f"... ({repeat_n} similar process-cleanup lines omitted)")
        repeat_tag, repeat_n = tag, 1 if tag else 0
        collapsed.append(ln)
    if repeat_n > 2:
        collapsed.append(f"... ({repeat_n} similar process-cleanup lines omitted)")
    lines = collapsed

    low_keys = [k.lower() for k in keywords if k]
    if low_keys:
        keep = set()
        for i, ln in enumerate(lines):
            low = ln.lower()
            if any(k in low for k in low_keys):
                for j in range(max(0, i - 1), min(len(lines), i + 2)):
                    keep.add(j)
        if keep:
            picked = [lines[i] for i in sorted(keep)]
            return "\n".join(picked[-max_lines:])
        if fallback_tail > 0:
            return "\n".join(lines[-min(fallback_tail, max_lines):])
        return ""
    return "\n".join(lines[-max_lines:])


def _steam_root(cfg):
    ls = logs_settings(cfg)
    candidates = [
        ls["steam_dir"],
        os.path.expanduser("~/.local/share/Steam"),
        os.path.expanduser("~/.steam/steam"),
        os.path.expanduser("~/.steam/root"),
    ]
    for c in candidates:
        if c and os.path.isdir(c):
            return c
    return ls["steam_dir"]


def _steam_library_roots(steam_dir):
    import re
    roots = []
    if steam_dir and os.path.isdir(steam_dir):
        roots.append(steam_dir)
    vdf = os.path.join(steam_dir, "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, encoding="utf-8", errors="replace") as f:
            text = f.read()
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = os.path.expanduser(m.group(1).replace("\\\\", "\\"))
            if os.path.isdir(p) and p not in roots:
                roots.append(p)
    except OSError:
        pass
    return roots


def _steam_installed_apps(steam_dir):
    """Return [{appid, name, mtime, library}] from Steam appmanifest_*.acf files."""
    import re
    apps = []
    seen = set()
    for root in _steam_library_roots(steam_dir):
        sa = os.path.join(root, "steamapps")
        try:
            names = os.listdir(sa)
        except OSError:
            continue
        for fn in names:
            if not (fn.startswith("appmanifest_") and fn.endswith(".acf")):
                continue
            full = os.path.join(sa, fn)
            try:
                st = os.stat(full)
                with open(full, encoding="utf-8", errors="replace") as f:
                    body = f.read(8192)
            except OSError:
                continue
            m_id = re.search(r'"appid"\s+"(\d+)"', body)
            m_name = re.search(r'"name"\s+"([^"]+)"', body)
            if not m_id or not m_name:
                continue
            aid = m_id.group(1)
            if aid in seen:
                continue
            seen.add(aid)
            apps.append({"appid": aid, "name": m_name.group(1), "mtime": st.st_mtime, "library": root})
    apps.sort(key=lambda a: a["mtime"], reverse=True)
    return apps


def _match_steam_apps(query, steam_dir):
    """Match a game name or AppID query against installed Steam apps."""
    q = (query or "").strip().lower()
    if not q:
        return []
    apps = _steam_installed_apps(steam_dir)
    if not apps:
        return []
    tokens = _query_tokens(q)
    scored = []
    for app in apps:
        name_low = app["name"].lower()
        aid = app["appid"]
        if q == aid or q in name_low:
            scored.append((3, app["mtime"], app))
        elif tokens:
            hits = sum(1 for t in tokens if t == aid or t in name_low)
            if hits:
                scored.append((hits, app["mtime"], app))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:5]]


def _collect_steam_logs(cfg, query="", since="1h"):
    import glob
    ls = logs_settings(cfg)
    max_lines = ls["max_lines"]
    steam_dir = _steam_root(cfg)
    sections = []
    matched = _match_steam_apps(query, steam_dir)
    keywords = _query_tokens(query) + [a["appid"] for a in matched]
    if matched:
        lines = []
        home = os.path.expanduser("~")
        for a in matched:
            plog = os.path.join(home, f"steam-{a['appid']}.log")
            pnote = "Proton log present" if os.path.isfile(plog) else "no ~/steam-" + a["appid"] + ".log (PROTON_LOG=1 not set)"
            lines.append(f"AppID {a['appid']} = {a['name']} ({pnote})")
        sections.append(("Steam app matches", "\n".join(lines)))

    # Proton per-game logs in $HOME (~/steam-<appid>.log)
    home = os.path.expanduser("~")
    proton_files = []
    for a in matched:
        p = os.path.join(home, f"steam-{a['appid']}.log")
        if os.path.isfile(p):
            proton_files.append(p)
    if not proton_files:
        cands = []
        for p in glob.glob(os.path.join(home, "steam-*.log")):
            try:
                cands.append((os.path.getmtime(p), p))
            except OSError:
                continue
        cands.sort(reverse=True)
        proton_files = [p for _, p in cands[:2]]
    for p in proton_files:
        body = _read_log_tail(p, max_lines=max_lines, keywords=keywords if not matched else ())
        if body:
            sections.append((f"Proton log ({os.path.basename(p)})", body))

    # Core Steam client logs
    logs_dir = os.path.join(steam_dir, "logs")
    if os.path.isdir(logs_dir):
        ordered = (
            "compat_log.txt",
            "gameprocess_log.txt",
            "console-linux.txt",
            "console_log.txt",
            "content_log.txt",
            "shader_log.txt",
        )
        for fn in ordered:
            full = os.path.join(logs_dir, fn)
            if not os.path.isfile(full):
                continue
            fallback = 25 if fn in ("compat_log.txt", "gameprocess_log.txt", "console-linux.txt") else 0
            body = _read_log_tail(full, max_lines=min(max_lines, 70), keywords=keywords, fallback_tail=fallback)
            if body:
                sections.append((f"Steam {fn}", body))

    # Steam crash dumps / assert logs in /tmp/dumps
    dumps_dir = "/tmp/dumps"
    if os.path.isdir(dumps_dir):
        dump_notes = []
        try:
            entries = sorted(
                ((os.path.getmtime(os.path.join(dumps_dir, fn)), fn) for fn in os.listdir(dumps_dir)),
                reverse=True,
            )[:5]
        except OSError:
            entries = []
        for mtime, fn in entries:
            full = os.path.join(dumps_dir, fn)
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime))
            if fn.endswith(".txt") or fn.endswith(".log"):
                txt = _read_log_tail(full, max_lines=15)
                if txt:
                    dump_notes.append(f"[{ts}] {fn}:\n{txt}")
            elif fn.endswith(".dmp"):
                dump_notes.append(f"[{ts}] Crash dump: {full}")
        if dump_notes:
            sections.append(("Steam /tmp/dumps", "\n".join(dump_notes)))

    if not sections:
        sections.append(("Steam logs", f"No Steam logs found under {steam_dir}."))
    return sections


def _run_journalctl(argv, timeout=4.0):
    import subprocess
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.stdout or "", (r.stderr or "").strip(), r.returncode
    except FileNotFoundError:
        return "", "journalctl is not installed", 127
    except subprocess.TimeoutExpired:
        return "", "journalctl timed out", 124
    except OSError as e:
        return "", str(e), 1


def _collect_fogg_logs(cfg, query="", since="1h"):
    import json
    ls = logs_settings(cfg)
    max_lines = ls["max_lines"]
    since_val = _normalize_since(since, ls["default_since"])
    keywords = _query_tokens(query)
    sections = []

    try:
        with open(LOG, encoding="utf-8") as f:
            raw = f.readlines()[-25:]
    except OSError:
        raw = []
    if raw:
        lines = []
        for one in raw:
            try:
                e = json.loads(one)
            except ValueError:
                continue
            ts = e.get("time", "")
            if "heard" not in e:
                lines.append(f"[{ts}] ERROR: {e.get('error')}")
                continue
            did = _format_did_items(e.get("did"), err_fmt=" [ERROR: {err}]")
            extra = [f"{k}={e[k]}" for k in ("model_error", "voice_error") if e.get(k)]
            lines.append(f"[{ts}] heard={e['heard']!r} -> {did}" + (f" ({'; '.join(extra)})" if extra else ""))
        if lines:
            sections.append(("Fogg log.jsonl (recent turns)", "\n".join(lines[-20:])))

    for label, full in (
        ("Fogg commands.log", os.path.join(STATE_DIR, "commands.log")),
        ("Fogg claude.log", os.path.join(STATE_DIR, "claude.log")),
        ("Fogg evolve.log", os.path.join(STATE_DIR, "evolve.log")),
        ("Fogg whisper.log", os.path.join(STATE_DIR, "whisper.log")),
        ("Fogg models.log", os.path.join(STATE_DIR, "models.log")),
        ("Fogg worker.log", os.path.join(STATE_DIR, "worker.log")),
        ("Fogg wake.log", path("wake.log")),
    ):
        body = _read_log_tail(full, max_lines=40, keywords=keywords, fallback_tail=20)
        if body:
            sections.append((label, body))

    argv = ["journalctl", "--user", "--no-pager", "--output=short-iso", "--since", since_val,
            "-n", str(min(max_lines, 80)), "-u", UNIT, "-u", VOICE_UNIT, "-u", STT_UNIT, "-u", WAKE_UNIT]
    out, _, _ = _run_journalctl(argv)
    comp = _compact_journal_output(out, max_lines=min(max_lines, 80), drop_ufw=False)
    if comp and "-- No entries --" not in comp:
        sections.append((f"journalctl --user Fogg services (since {since_val})", comp))
    return sections or [("Fogg logs", "No recent Fogg log entries found.")]


def _collect_journal_logs(cfg, scope="user", query="", since="1h"):
    import re
    ls = logs_settings(cfg)
    max_lines = ls["max_lines"]
    since_val = _normalize_since(since, ls["default_since"])
    base = ["journalctl", "--user" if scope == "user" else "--system",
            "--no-pager", "--output=short-iso", "--since", since_val]
    drop_ufw = scope != "user" and not any(w in (query or "").lower() for w in ("ufw", "firewall", "block"))
    sections = []
    tokens = _query_tokens(query)
    if tokens:
        pattern = "|".join(re.escape(t) for t in tokens[:6])
        out, err, code = _run_journalctl(base + ["-n", str(max_lines), "-g", pattern, "--case-sensitive=false"])
        comp = _compact_journal_output(out, max_lines=max_lines, drop_ufw=drop_ufw)
        if comp and "-- No entries --" not in comp:
            sections.append((f"journalctl --{scope} matching {query!r} (since {since_val})", comp))
        elif code == 127:
            return [(f"journalctl --{scope}", err)]

    # Always include recent warnings/errors for context (especially when no query or query had few hits).
    out_err, err_msg, code = _run_journalctl(base + ["-p", "warning..emerg", "-n", str(min(max_lines, 60))])
    comp_err = _compact_journal_output(out_err, max_lines=min(max_lines, 60), drop_ufw=drop_ufw)
    if comp_err and "-- No entries --" not in comp_err:
        sections.append((f"journalctl --{scope} warnings/errors (since {since_val})", comp_err))
    elif not sections:
        if code == 127:
            sections.append((f"journalctl --{scope}", err_msg))
        else:
            out_tail, _, _ = _run_journalctl(base + ["-n", str(min(max_lines, 40))])
            comp_tail = _compact_journal_output(out_tail, max_lines=min(max_lines, 40), drop_ufw=drop_ufw)
            if comp_tail and "-- No entries --" not in comp_tail:
                sections.append((f"journalctl --{scope} recent (since {since_val})", comp_tail))
    return sections


def _collect_extra_logs(cfg, query=""):
    import glob
    ls = logs_settings(cfg)
    sections = []
    keywords = _query_tokens(query)
    for pat in ls["extra_paths"]:
        for full in sorted(glob.glob(pat))[:5]:
            if not os.path.isfile(full):
                continue
            body = _read_log_tail(full, max_lines=min(ls["max_lines"], 60), keywords=keywords)
            if body:
                sections.append((f"Extra log ({full})", body))
    return sections


def _infer_log_sources(source="auto", query="", question_text="", window=None, cfg=None):
    src = (source or "auto").strip().lower()
    if src == "all":
        return ["fogg", "steam", "journal", "system"]
    if src in ("steam", "fogg", "journal", "system"):
        return [src]
    if src == "user":
        return ["journal"]

    win = window or {}
    combined = " ".join(filter(None, (query, question_text))).lower()
    win_text = " ".join(filter(None, (win.get("class"), win.get("title")))).lower()
    chosen = []

    steam_dir = _steam_root(cfg or {})
    steam_hit = any(k in combined for k in ("steam", "proton", "wine", "dxvk", "vkd3d", "vulkan", "shader", "game"))
    if not steam_hit and (query or question_text):
        if _match_steam_apps(query or question_text, steam_dir):
            steam_hit = True
    if not steam_hit and "steam" in win_text and not combined.strip():
        steam_hit = True
    if steam_hit:
        chosen.extend(["steam", "journal"])

    if any(k in combined for k in ("fogg", "fog", "voice", "subtitle", "whisper", "wake", "overlay", "spark", "evolve", "voxtype", "tts", "your log", "own log")):
        for s in ("fogg", "journal"):
            if s not in chosen:
                chosen.append(s)

    if any(k in combined for k in ("kernel", "driver", "nvidia", "amdgpu", "gpu", "wifi", "wi-fi", "network", "bluetooth", "usb", "disk", "mount", "oom", "boot", "dmesg", "system", "coredump", "segfault")):
        for s in ("system", "journal"):
            if s not in chosen:
                chosen.append(s)

    if not chosen:
        chosen = ["fogg", "journal", "system", "steam"]
    return chosen


def _logs_status_label(source, query):
    src = (source or "auto").strip().lower()
    names = {"steam": "Steam", "fogg": "Fogg", "journal": "user", "system": "system", "all": "all"}
    prefix = f"Checking {names[src]} logs" if src in names else "Checking logs"
    return f"{prefix} for {query}…" if query else f"{prefix}…"


def collect_logs(cfg, source="auto", query="", since="", question_text="", window=None):
    """Gather, redact, and budget relevant log excerpts into a structured bundle."""
    ls = logs_settings(cfg)
    since_val = _normalize_since(since, ls["default_since"])
    sources = _infer_log_sources(source, query, question_text, window, cfg=cfg)
    raw_sections = []
    for src in sources:
        if src == "steam":
            raw_sections.extend(_collect_steam_logs(cfg, query=query, since=since_val))
        elif src == "fogg":
            raw_sections.extend(_collect_fogg_logs(cfg, query=query, since=since_val))
        elif src == "journal":
            raw_sections.extend(_collect_journal_logs(cfg, scope="user", query=query, since=since_val))
        elif src == "system":
            raw_sections.extend(_collect_journal_logs(cfg, scope="system", query=query, since=since_val))
    raw_sections.extend(_collect_extra_logs(cfg, query=query))

    # Redact secrets and budget characters fairly across sections, keeping the newest tail.
    cleaned = [(title, _redact_log_text(body).strip()) for title, body in raw_sections if (body or "").strip()]
    budget = ls["max_chars"]
    formatted = []
    remaining = budget
    n = len(cleaned)
    for idx, (title, body) in enumerate(cleaned):
        header = f"=== {title} ===\n"
        share = max(400, remaining // max(1, n - idx))
        avail = max(0, min(remaining, share) - len(header) - 2)
        if avail <= 40:
            break
        if len(body) > avail:
            body = "…(earlier lines trimmed)\n" + body[-(avail - 26):]
        block = header + body
        formatted.append(block)
        remaining -= len(block) + 2
    text = "\n\n".join(formatted)
    if len(text) > budget:
        text = text[-budget:]
    return {
        "sources": sources,
        "since": since_val,
        "query": query,
        "sections": cleaned,
        "text": text,
        "empty": not bool(text.strip()),
    }


def summarize_logs(cfg, bundle, heard, question_text="", window=None, history="", stop=None, on_delta=None):
    """Have the configured model verbally summarize or diagnose a collected log bundle."""
    parts = [LOGS_SUMMARY_PROMPT]
    _append_core_behavior(parts)
    _append_learned_rules(cfg, parts)
    earlier = f"Earlier conversation:\n{history}\n\n" if history else ""
    q = (question_text or heard or "Summarize any recent errors or notable activity in the logs.").strip()
    user_prompt = (
        f"{earlier}Now: {time.strftime('%A %d %B %Y, %H:%M')}\n"
        f"Focused window: {_window_label(window)}\n"
        f"User asked: {heard or q}\nFocus: {q}\n"
        f"Inspected sources: {', '.join(bundle.get('sources') or [])} (since {bundle.get('since', '1h')})\n\n"
        f"Collected logs:\n{bundle.get('text') or '(no matching log entries found)'}"
    )
    try:
        reply, facts = ask_text(cfg, "\n\n".join(parts), user_prompt, stop=stop, on_delta=on_delta, max_tokens=500)
    except TalkedOn:
        raise
    except Exception as e:
        raise Problem(f"Could not summarize logs: {e}") from None
    return _clean_spoken_text(reply) or "I checked the logs, but couldn't form a summary.", facts


def cmd_logs(cfg, argv):
    """fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T] [--ask QUESTION]"""
    source, query, since, ask_q = "auto", "", "", ""
    it = iter(argv)
    for a in it:
        if a in ("--query", "-q"):
            query = next(it, "")
        elif a in ("--since", "-s"):
            since = next(it, "")
        elif a in ("--ask", "-a"):
            ask_q = next(it, "")
        elif a in ("-h", "--help"):
            print("Usage: fogg logs [auto|steam|journal|system|fogg|all] [--query Q] [--since T] [--ask QUESTION]")
            return 0
        elif not a.startswith("-") and source == "auto" and a.lower() in ("auto", "steam", "journal", "user", "system", "fogg", "all"):
            source = a.lower()
        elif not a.startswith("-") and not query:
            query = a
        else:
            print(f"Unknown option: {a}", file=sys.stderr)
            return 1
    bundle = collect_logs(cfg, source=source, query=query, since=since,
                          question_text=ask_q or query, window=focused_window())
    if ask_q:
        summary, _ = summarize_logs(cfg, bundle, heard=ask_q, question_text=ask_q, window=focused_window())
        print(summary)
    else:
        print(bundle["text"] or "(no matching log entries found)")
    return 0


