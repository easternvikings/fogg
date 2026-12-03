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
"change the spark color behavior", "add a new Fogg shortcut") — pick the `evolve` route to dispatch the \
upgrade to T3 Code, with a concise, self-contained task description in `request` (include prior-turn \
details only when directly referenced by this request) and a short spoken acknowledgement in `reply`.
- On `evolve`, set `new_thread` to `"yes"` (and give a concise `title`) whenever the user asks to create \
or start a new T3 thread OR the task is a distinct feature unrelated to the active upgrade thread; set \
`new_thread` to `"no"` only when following up on or refining the current upgrade thread. Set `include_logs` \
to `"yes"` only when debugging or fixing a Fogg error, failure, or misroute that just occurred.
- If the user asks you to actually do a task on this computer (inspect logs, run commands, check files, \
edit configs, diagnose or fix an app/game/service), use `logs` or `harness` — NOT `evolve`.
- For pure behavioral preferences, tone rules, or managing Fogg's learned-preferences memory \
(saving a preference, listing what is in memory, removing a rule, or clearing/resetting memory like \
"clear your memory", "clear learned preferences", or "start with a fresh memory"), pick the `learn` \
route so it takes effect immediately with no code change.
- For promoting dev changes to the isolated live Fogg worktree, rolling back a live upgrade, \
checking deploy status, or toggling auto-promote ("deploy Fogg", "promote dev to live", \
"roll back Fogg", "rollback last upgrade", "deploy status", "turn auto promote on/off"), \
pick the `deploy` route.
- Ordinary questions, commands, and conversations continue to use their normal routes."""


def self_improve_routes():
    return [
        {
            "name": "evolve",
            "description": (
                "Upgrade or modify Fogg itself via the T3 Code builder agent: use whenever the user "
                "says Fogg should be able to do something it currently cannot ('you should be able to see logs', "
                "'you should be able to see my screen'), or asks to add a route/tool/feature, or change Fogg's "
                "code, UI, subtitles, voice, or fix a Fogg bug."
            ),
            "action": "evolve",
            "args": {
                "request": "concise, self-contained description of what to build, change, or fix in Fogg; include earlier-turn details only if directly referenced by this request",
                "reply": "brief 1-sentence spoken confirmation to the user",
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
        {
            "name": "deploy",
            "description": (
                "Manage Fogg's isolated live git worktree: promote tested dev changes to live, "
                "roll back the live worktree to the previous version, check deploy status, "
                "or toggle auto-promote ('deploy Fogg', 'promote dev to live', 'roll back Fogg', "
                "'rollback last upgrade', 'what is the deploy status', 'turn auto promote on', 'turn auto promote off')."
            ),
            "action": "deploy",
            "args": {
                "op": {
                    "description": "promote to deploy dev to live, rollback to revert live to previous commit, status to inspect live/dev state, auto_on or auto_off to toggle auto-promote",
                    "map": {
                        "promote": "promote",
                        "deploy": "promote",
                        "rollback": "rollback",
                        "revert": "rollback",
                        "status": "status",
                        "auto_on": "auto_on",
                        "auto_off": "auto_off",
                    },
                },
                "message": {"description": "optional short deploy summary", "optional": True},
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


DEFAULT_LIVE_DIR = os.path.expanduser("~/.local/share/fogg/live")
DEFAULT_LIVE_BRANCH = "live"


def _resolve_dev_repo(configured=""):
    """Resolve the main dev git repository, even when invoked from a linked live worktree."""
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
    live_dir = os.path.expanduser(str(si.get("live_dir") or DEFAULT_LIVE_DIR).strip() or DEFAULT_LIVE_DIR)
    live_branch = str(si.get("live_branch") or DEFAULT_LIVE_BRANCH).strip() or DEFAULT_LIVE_BRANCH
    raw_ap = si.get("auto_promote", True)
    auto_promote = raw_ap if isinstance(raw_ap, bool) else str(raw_ap).strip().lower() not in ("false", "0", "no", "off")
    return {
        "repo": _resolve_dev_repo(si.get("repo")),
        "live_dir": live_dir,
        "live_branch": live_branch,
        "auto_promote": auto_promote,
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
    import shutil
    import subprocess
    si = self_improve_settings(cfg)
    if si["agent_command"]:
        cmd = list(si["agent_command"])
        exe = cmd[0]
        resolved = shutil.which(exe) or (exe if os.path.isfile(exe) else "")
        return {
            "name": os.path.basename(exe),
            "path": resolved or exe,
            "command": cmd,
            "args": (),
            "configured": True,
            "available": bool(resolved),
        }
    specs = list(_EVOLVE_AGENT_SPECS)
    default_agent_bin = shutil.which("omarchy-default-agent")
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
            path = shutil.which(c0) or (c0 if os.path.isfile(c0) and os.access(c0, os.X_OK) else "")
        if not path:
            path = shutil.which(name) or ""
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
        "fallback_ready": bool(term["available"]),
    }


def t3_code_recommendation(cfg, status=None):
    """Structured T3 Code companion recommendation copy shared across Setup Wizard, Settings, and CLI."""
    st = status if isinstance(status, dict) else t3_code_status(cfg)
    if st["fallback_ready"]:
        fb_desc = st["fallback_terminal"] + (f" + {st['fallback_agent']}" if st["fallback_agent"] else "")
    else:
        fb_desc = "a local terminal"
    return {
        "headline": "Pairs great with T3 Code",
        "summary": (
            "Run voice self-upgrades in background T3 Code threads with clean diffs, persistent follow-ups, "
            "and your choice of coding models — without popping a terminal window over your work."
        ),
        "fallback_note": (
            f"Without T3 Code (or whenever it isn't running), Fogg automatically falls back to launching "
            f"self-upgrades in your terminal ({fb_desc})."
        ),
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
                f"Don't want T3 Code right now? Self-upgrades automatically fall back to {fb_desc}.",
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


def learned_rules(cfg):
    """Return active learned behavioral rules from learned.md as a list of strings."""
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
    return rules


def learned_save(cfg, rules):
    rpath = self_improve_settings(cfg)["rules_path"]
    os.makedirs(os.path.dirname(rpath), exist_ok=True)
    header = "# Fogg learned preferences (managed by `fogg evolve` / `learn` route)\n"
    body = "".join(f"- {r}\n" for r in rules)
    tmp = rpath + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(header + ("\n" + body if body else ""))
    os.replace(tmp, rpath)


def learned_apply(cfg, op, rule=""):
    """Apply add/remove/clear to learned.md. Returns updated list of rules."""
    rules = learned_rules(cfg)
    op = (op or "add").strip().lower()
    clean = " ".join((rule or "").split())
    if op == "clear":
        rules = []
    elif op == "remove":
        if clean:
            needle = clean.lower()
            rules = [r for r in rules if needle not in r.lower()]
    else:
        if clean and not any(r.lower() == clean.lower() for r in rules):
            rules.append(clean)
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


def build_evolve_prompt(cfg, request, heard="", window=None, *, is_followup=False, include_logs=False, is_bug_report=False):
    """Build a minimal T3 Code prompt; static repo conventions live in AGENTS.md."""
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
        try:
            ds = deploy_status(cfg, check_changes=False)
        except Exception:
            ds = {"isolated": False, "auto_promote": True}
        if ds.get("isolated"):
            if ds.get("auto_promote", True):
                sections.append(
                    'Live Fogg runs from an isolated git worktree — edit and test in this dev repo only '
                    '(never edit the live worktree directly). Once verified, promote with `fogg deploy --source .` '
                    'and then notify the user via `fogg announce "<short 1-2 sentence spoken summary>"`.'
                )
            else:
                sections.append(
                    'Live Fogg runs from an isolated git worktree with auto-promote off — edit and verify '
                    'tests in this dev repo only (do NOT run `fogg deploy`). When verified, notify the user via '
                    '`fogg announce "<short 1-2 sentence spoken summary; say it is ready to deploy>"`.'
                )
        else:
            sections.append('When verified and live, notify the user via `fogg announce "<short 1-2 sentence spoken summary>"`.')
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


def evolve_enqueue(cfg, request, heard, window=None, new_thread=False, title="",
                   include_logs=False, is_bug_report=False):
    """Write a self-improvement payload and dispatch it asynchronously to T3 Code."""
    import json
    os.makedirs(STATE_DIR, exist_ok=True)
    payload = {
        "request": request,
        "heard": heard,
        "window": window or {},
        "new_thread": bool(new_thread),
        "title": (title or "").strip(),
        "include_logs": bool(include_logs),
        "is_bug_report": bool(is_bug_report),
    }
    pfile = os.path.join(STATE_DIR, f"evolve-pending-{now_ms()}-{os.getpid()}.json")
    with open(pfile, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    spawn([os.path.join(HERE, "fogg"), "evolve", "_send", pfile], "evolve.log")
    return pfile


def _t3_thread_model(t3_cmd, tid):
    """Inspect a single T3 Code thread (even if archived) for its (providerInstanceId, model)."""
    import json
    import subprocess
    if not tid:
        return "", ""
    try:
        r = subprocess.run([*t3_cmd, "thread", "show", "--json", tid],
                           capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return "", ""
        obj = json.loads(r.stdout or "{}")
        if isinstance(obj, dict):
            th = obj.get("thread") if isinstance(obj.get("thread"), dict) else obj
            prov = str(th.get("providerInstanceId") or "").strip()
            mod = str(th.get("model") or "").strip()
            if mod:
                return prov, mod
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return "", ""


def _infer_t3_model(t3_cmd, repo, prev_tid="", saved=None):
    """Look up (providerInstanceId, model) for `repo` in T3 Code when `[self_improve]`
    has no explicit provider/model and the project has no default.

    Checks, in order:
      1. Active threads for `repo` (`t3 thread list --project <repo> --json`)
      2. The previous saved thread via `t3 thread show --json <prev_tid>` (works even when archived)
      3. Cached `provider`/`model` stored in `evolve_thread.json`
    """
    import json
    import subprocess
    try:
        r = subprocess.run([*t3_cmd, "thread", "list", "--project", repo, "--json"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            threads = json.loads(r.stdout or "[]")
            if isinstance(threads, list):
                for th in threads:
                    if not isinstance(th, dict):
                        continue
                    prov = str(th.get("providerInstanceId") or "").strip()
                    mod = str(th.get("model") or "").strip()
                    if prov and mod:
                        return prov, mod
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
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

    def _prompt(is_followup=False):
        if explicit_prompt:
            return explicit_prompt
        return build_evolve_prompt(
            cfg, req_text, heard_text_val, payload.get("window"),
            is_followup=is_followup,
            include_logs=bool(payload.get("include_logs")),
            is_bug_report=bool(payload.get("is_bug_report")),
        )

    want_new = _wants_new_evolve_thread(heard_text_val, req_text, explicit=payload.get("new_thread"))
    thread_title = _evolve_thread_title(si, request=req_text, explicit_title=payload.get("title", ""), want_new=want_new)
    t3 = si["t3_command"]

    if payload.get("force_terminal"):
        with locked("evolve_send", wait=30):
            fb = evolve_run_in_terminal(cfg, {**payload, "prompt": _prompt(is_followup=False)}, reason="requested terminal mode")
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
            fb = evolve_run_in_terminal(cfg, {**payload, "prompt": _prompt(is_followup=False)}, reason=t3_err)
            if fb.get("ok"):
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
    """fogg evolve on|off|status|now|rules|forget|thread|reset|log"""
    import json
    what, rest = (argv[0], argv[1:]) if argv else ("status", [])
    if what == "on":
        if os.environ.get("FOGG_PRODUCTION", "").strip().lower() in ("1", "true", "yes"):
            raise Problem("Cannot enable self-improvement while FOGG_PRODUCTION is set")
        set_self_improve(True)
        print("Self-improvement mode: on (dev only; disable before shipping with `fogg evolve off`)")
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
            fb_desc = (t3s["fallback_terminal"] + (f" + {t3s['fallback_agent']}" if t3s["fallback_agent"] else " (shell only)")) if t3s["fallback_ready"] else "unavailable (no terminal found)"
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
            status = "OK" if e.get("ok") else f"ERR ({e.get('error', '')})"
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
    print("Usage: fogg evolve on|off|status|now|rules|forget|clear|thread|reset|log", file=sys.stderr)
    return 1


def cmd_announce(cfg, argv):
    """Speak or show an asynchronous update (e.g. when a self-evolution finishes),
    waiting patiently until fogg and the microphone are idle."""
    quiet = False
    no_log = False
    words = []
    for a in argv:
        if not words and a == "--quiet":
            quiet = True
        elif not words and a == "--no-log":
            no_log = True
        else:
            words.append(a)
    text = " ".join(words).strip()
    if not text:
        print("Usage: fogg announce [--quiet] [--no-log] TEXT...", file=sys.stderr)
        return 1
    deadline = time.monotonic() + 30.0
    while (voxtype_state() not in ("", "idle") or read("recording")) and time.monotonic() < deadline:
        time.sleep(0.1)
    with locked("busy", wait=30) as busy:
        record_last_reply(text, source="announce")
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
        if not no_log:
            event = {
                "heard": "(Fogg upgrade complete)",
                "window": {},
                "did": [{"route": "answer", "args": {"text": text}}],
                "announce": True,
            }
            if spoken:
                event.update(spoken)
            log_event(**event)
    return 0


# ------------------------------------------------ live worktree & deploy --
#
# Separates the stable live runtime (~/.local/share/fogg/live, a git worktree
# on the `live` branch) from the development repository where coding agents
# edit files. Changes are verified (syntax + full unit tests) before being
# promoted to the live worktree, with targeted service restarts and 1-command
# rollback.

DEPLOY_ROLLBACK_REF = "refs/fogg/prev"


def deploy_history_path():
    return os.path.join(STATE_DIR, "deploy_history.json")


def _deploy_load_history():
    data = _read_json(deploy_history_path(), default=[])
    return data if isinstance(data, list) else []


def _deploy_save_history(entries):
    _write_json_atomic(deploy_history_path(), list(entries)[-50:], indent=2)


def _git(repo, *args, env=None, timeout=30):
    import subprocess
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    try:
        r = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True, text=True, timeout=timeout, env=run_env,
        )
        return r.returncode == 0, (r.stdout or "").strip(), (r.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, "", str(e)


def _git_author_env(repo):
    """Ensure git commit-tree has author/committer identity even in minimal environments."""
    env = {}
    ok_n, name, _ = _git(repo, "config", "user.name", timeout=5)
    ok_e, email, _ = _git(repo, "config", "user.email", timeout=5)
    if not ok_n or not name:
        env["GIT_AUTHOR_NAME"] = "fogg-deploy"
        env["GIT_COMMITTER_NAME"] = "fogg-deploy"
    if not ok_e or not email:
        env["GIT_AUTHOR_EMAIL"] = "fogg-deploy@local"
        env["GIT_COMMITTER_EMAIL"] = "fogg-deploy@local"
    return env


def _git_working_tree_state(source_dir):
    """Return (tree_sha, head_sha, branch, dirty) for `source_dir` without mutating .git/index."""
    import tempfile
    ok_h, head_sha, err_h = _git(source_dir, "rev-parse", "HEAD")
    if not ok_h or not head_sha:
        raise Problem(f"Source directory is not a git repository with a commit: {source_dir} ({err_h})")
    ok_b, branch, _ = _git(source_dir, "rev-parse", "--abbrev-ref", "HEAD")
    branch = branch if ok_b and branch else "HEAD"
    ok_st, porcelain, _ = _git(source_dir, "status", "--porcelain")
    dirty = bool(ok_st and porcelain)
    if not dirty:
        ok_t, tree_sha, err_t = _git(source_dir, "rev-parse", "HEAD^{tree}")
        if not ok_t or not tree_sha:
            raise Problem(f"Could not read git tree for {source_dir}: {err_t}")
        return tree_sha, head_sha, branch, False
    with tempfile.TemporaryDirectory(prefix="fogg-git-idx-") as td:
        tmp_idx = os.path.join(td, "index")
        idx_env = {"GIT_INDEX_FILE": tmp_idx}
        ok_a, _, err_a = _git(source_dir, "add", "-A", env=idx_env, timeout=60)
        if not ok_a:
            raise Problem(f"Could not snapshot dev working tree: {err_a}")
        ok_w, tree_sha, err_w = _git(source_dir, "write-tree", env=idx_env, timeout=30)
        if not ok_w or not tree_sha:
            raise Problem(f"Could not write git tree snapshot: {err_w}")
        return tree_sha, head_sha, branch, True


def _git_create_target_commit(source_dir, repo_dir, live_branch, tree_sha, head_sha, branch, dirty, message=""):
    """Return commit SHA to check out on `live_branch` (HEAD if clean, snapshot commit if dirty)."""
    if not dirty:
        return head_sha
    ok_old, old_live, _ = _git(repo_dir, "rev-parse", "--verify", f"refs/heads/{live_branch}")
    parent = old_live if (ok_old and old_live) else head_sha
    clean_msg = " ".join(str(message or "").split())
    commit_msg = (
        f"deploy: {clean_msg}"
        if clean_msg
        else f"deploy: snapshot from {branch}@{head_sha[:7]} (working tree)"
    )
    ok_c, new_sha, err_c = _git(
        repo_dir, "commit-tree", tree_sha, "-p", parent, "-m", commit_msg,
        env=_git_author_env(repo_dir),
    )
    if not ok_c or not new_sha:
        raise Problem(f"Could not create live snapshot commit: {err_c}")
    return new_sha


def deploy_settings(cfg):
    si = self_improve_settings(cfg)
    return {
        "repo": si["repo"],
        "live_dir": si["live_dir"],
        "live_branch": si["live_branch"],
        "auto_promote": si["auto_promote"],
    }


def _bin_fogg_target(bin_dir=None):
    bdir = os.path.expanduser(bin_dir or "~/.local/bin")
    fpath = os.path.join(bdir, "fogg")
    if os.path.lexists(fpath):
        return os.path.realpath(fpath)
    return ""


def _dir_contains(parent, child):
    if not parent or not child:
        return False
    p = os.path.realpath(parent)
    c = os.path.realpath(child)
    return c == p or c.startswith(p + os.sep)


def deploy_status(cfg, *, check_changes=True, bin_dir=None):
    """Inspect live worktree vs dev repo separation, commit SHAs, and rollback state."""
    ds = deploy_settings(cfg)
    repo = ds["repo"]
    live_dir = ds["live_dir"]
    live_branch = ds["live_branch"]

    worktree_exists = False
    live_sha = ""
    live_tree = ""
    live_subject = ""
    live_cur_branch = ""
    if os.path.isdir(live_dir) and os.path.exists(os.path.join(live_dir, ".git")):
        ok_s, sha, _ = _git(live_dir, "rev-parse", "HEAD", timeout=5)
        if ok_s and sha:
            worktree_exists = True
            live_sha = sha
            ok_t, ltree, _ = _git(live_dir, "rev-parse", "HEAD^{tree}", timeout=5)
            live_tree = ltree if ok_t else ""
            ok_sub, subj, _ = _git(live_dir, "log", "-1", "--format=%s", timeout=5)
            live_subject = subj if ok_sub else ""
            ok_br, br, _ = _git(live_dir, "rev-parse", "--abbrev-ref", "HEAD", timeout=5)
            live_cur_branch = br if ok_br else ""

    bin_target = _bin_fogg_target(bin_dir=bin_dir)
    same_path = bool(repo and live_dir and os.path.realpath(repo) == os.path.realpath(live_dir))
    isolated = bool(worktree_exists and not same_path and _dir_contains(live_dir, bin_target))

    dev_head = ""
    dev_branch = ""
    dev_dirty = False
    has_unpromoted = False
    if os.path.isdir(repo):
        ok_dh, dh, _ = _git(repo, "rev-parse", "HEAD", timeout=5)
        dev_head = dh if ok_dh else ""
        ok_db, db, _ = _git(repo, "rev-parse", "--abbrev-ref", "HEAD", timeout=5)
        dev_branch = db if ok_db else ""
        if check_changes and worktree_exists and dev_head:
            try:
                dev_tree, _, _, dev_dirty = _git_working_tree_state(repo)
                has_unpromoted = bool(live_tree and dev_tree != live_tree)
            except Problem:
                pass
        elif dev_head:
            ok_st, porc, _ = _git(repo, "status", "--porcelain", timeout=5)
            dev_dirty = bool(ok_st and porc)

    history = _deploy_load_history()
    last_deploy = history[-1] if history else {}
    prev_sha = ""
    if worktree_exists:
        ok_prev, psha, _ = _git(repo, "rev-parse", "--verify", DEPLOY_ROLLBACK_REF, timeout=5)
        if ok_prev and psha and psha != live_sha:
            prev_sha = psha
        else:
            for item in reversed(history):
                cand = str(item.get("prev_sha") or item.get("sha") or "")
                if cand and cand != live_sha:
                    prev_sha = cand
                    break

    return {
        "repo": repo,
        "live_dir": live_dir,
        "live_branch": live_branch,
        "live_current_branch": live_cur_branch,
        "auto_promote": bool(ds["auto_promote"]),
        "worktree_exists": worktree_exists,
        "isolated": isolated,
        "bin_target": bin_target,
        "running_from": HERE,
        "live_sha": live_sha,
        "live_short": live_sha[:7] if live_sha else "",
        "live_subject": live_subject,
        "dev_head": dev_head,
        "dev_short": dev_head[:7] if dev_head else "",
        "dev_branch": dev_branch,
        "dev_dirty": dev_dirty,
        "has_unpromoted_changes": has_unpromoted,
        "can_rollback": bool(prev_sha),
        "prev_sha": prev_sha,
        "prev_short": prev_sha[:7] if prev_sha else "",
        "last_deploy": last_deploy,
        "history_count": len(history),
    }


def deploy_verify(source_dir, *, timeout_s=180):
    """Verify Python syntax and full offline unit test suite in `source_dir` before promoting."""
    import glob
    import py_compile
    import subprocess
    import tempfile

    py_files = []
    for rel in ("fogg", "providers.py"):
        p = os.path.join(source_dir, rel)
        if os.path.isfile(p):
            py_files.append(p)
    for pattern in ("fogg_core/*.py", "ui/*.py", "voice/*.py"):
        py_files.extend(sorted(glob.glob(os.path.join(source_dir, pattern))))

    for fp in py_files:
        try:
            py_compile.compile(fp, doraise=True)
        except py_compile.PyCompileError as e:
            return {"ok": False, "stage": "syntax", "error": f"Syntax error in {os.path.relpath(fp, source_dir)}: {e}"}

    tests_dir = os.path.join(source_dir, "tests")
    if not os.path.isdir(tests_dir):
        return {"ok": True, "stage": "syntax", "tests_ran": False, "summary": "Syntax OK (no tests directory)"}

    with tempfile.TemporaryDirectory(prefix="fogg-verify-") as td:
        env = os.environ.copy()
        env["FOGG_CONFIG_DIR"] = os.path.join(td, "config")
        env["FOGG_STATE_DIR"] = os.path.join(td, "state")
        env["FOGG_RUNTIME_DIR"] = os.path.join(td, "run")
        env.pop("FOGG_CONFIG", None)
        try:
            r = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                cwd=source_dir, capture_output=True, text=True, timeout=timeout_s, env=env,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "stage": "tests", "error": f"Unit tests timed out after {timeout_s}s"}
        except OSError as e:
            return {"ok": False, "stage": "tests", "error": f"Could not run unit tests: {e}"}

    out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    tail = "\n".join(out.splitlines()[-15:]) if out else ""
    if r.returncode != 0:
        return {"ok": False, "stage": "tests", "error": tail or f"Unit tests failed (exit {r.returncode})"}
    summary = ""
    for line in reversed(out.splitlines()):
        s = line.strip()
        if s.startswith("Ran ") or s == "OK":
            summary = f"{s} · {summary}".strip(" ·") if summary else s
            if s.startswith("Ran "):
                break
    return {"ok": True, "stage": "tests", "tests_ran": True, "summary": summary or "Tests OK"}


def _extract_route_blocks(toml_text):
    """Extract ordered (name, raw_toml_block) pairs for each [[route]] entry in a TOML file."""
    import tomllib
    lines = toml_text.splitlines(keepends=True)
    starts = [i for i, ln in enumerate(lines) if ln.strip() == "[[route]]"]
    blocks = []
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(lines)
        # Stop before any non-route top-level table header or trailing comment block for the next route.
        cut = end
        for j in range(start + 1, end):
            s = lines[j].strip()
            if s.startswith("[") and not s.startswith("[route.") and not s.startswith("[[route."):
                cut = j
                break
        chunk = lines[start:cut]
        while chunk and (not chunk[-1].strip() or chunk[-1].lstrip().startswith("#")):
            chunk.pop()
        raw = "".join(chunk).rstrip() + "\n"
        try:
            parsed = tomllib.loads(raw)
        except tomllib.TOMLDecodeError:
            continue
        rlist = parsed.get("route")
        if isinstance(rlist, list) and rlist and isinstance(rlist[0], dict):
            name = str(rlist[0].get("name") or "").strip()
            if name:
                blocks.append((name, raw))
    return blocks


def _capitalize_fogg_prose(text):
    """Capitalize standalone lowercase 'fogg' -> 'Fogg' in user-facing prose while preserving
    paths (~/.config/fogg), IDs (suns.fogg, fogg-voice), and backticked CLI commands."""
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


_DEPRECATED_ROUTES = frozenset({"audio_duck"})
_DEPRECATED_KEYS = frozenset({
    ("audio", "duck"),
    ("audio", "duck_level"),
    ("audio", "duck_mode"),
    ("audio", "duck_fade_ms"),
    ("audio", "restore_fade_ms"),
    ("audio", "followup_duck"),
})


def _strip_deprecated_config(toml_text, *, remove_routes=(), remove_keys=()):
    """Remove deprecated [[route]] blocks and [section] keys while preserving comments and formatting."""
    import re
    import tomllib

    rem_routes = set(remove_routes or ())
    rem_keys = set(remove_keys or ())
    if not rem_routes and not rem_keys:
        return toml_text, []

    removed = []
    lines = toml_text.splitlines(keepends=True)

    # 1. Remove deprecated [[route]] blocks (including their nested [route.*] tables).
    if rem_routes:
        starts = [i for i, ln in enumerate(lines) if ln.strip() == "[[route]]"]
        drop_ranges = []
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


def sync_config_defaults(src_toml_path, dst_toml_path):
    """Safely add any newly introduced scalar/list default keys and built-in [[route]]
    blocks from `src_toml_path` into `dst_toml_path` without overwriting existing user settings."""
    import shutil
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
        ("self_improve", "live_dir"),
        ("self_improve", "live_branch"),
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

    src_routes = {
        str(r.get("name")).strip()
        for r in (src.get("route") or ())
        if isinstance(r, dict) and r.get("name")
    }
    existing_routes = {
        str(r.get("name")).strip()
        for r in (dst.get("route") or ())
        if isinstance(r, dict) and r.get("name")
    }
    missing_routes = [
        (name, block)
        for name, block in _extract_route_blocks(src_text)
        if name not in existing_routes
    ]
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

    if not missing and not missing_routes and not remove_routes and not remove_keys and not needs_brand_migration:
        return []
    try:
        shutil.copy2(dst_toml_path, dst_toml_path + ".bak")
    except OSError:
        pass

    added = []
    if missing:
        update_config(missing, path=dst_toml_path)
        added.extend(f"{sec}.{key}" for (sec, key) in sorted(missing))

    if missing_routes or remove_routes or remove_keys or needs_brand_migration:
        with open(dst_toml_path, "r", encoding="utf-8") as f:
            cur_text = f.read()
        new_text = _migrate_config_brand_casing(cur_text) if needs_brand_migration else cur_text
        stripped_items = []
        if remove_routes or remove_keys:
            new_text, stripped_items = _strip_deprecated_config(
                new_text, remove_routes=remove_routes, remove_keys=remove_keys,
            )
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
            tmp_path = dst_toml_path + ".part"
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(new_text)
            os.replace(tmp_path, dst_toml_path)
            if needs_brand_migration and _migrate_config_brand_casing(cur_text) != cur_text:
                added.append("brand.Fogg")
            added.extend(stripped_items)
            added.extend(f"route.{name}" for name, _ in missing_routes)

    return added


def _affected_services(changed_files):
    """Map changed repo paths to the systemd user units and runtime hooks that need refreshing."""
    units = []
    config_changed = False
    omarchy_plugin_changed = False

    def _add(u):
        if u not in units:
            units.append(u)

    for rel in changed_files or ():
        p = str(rel).replace("\\", "/").lstrip("./")
        if p == "config.toml":
            config_changed = True
        if p.startswith("voice/"):
            _add(VOICE_UNIT)
        if p in ("ui/tray.py", "ui/__init__.py") or p.startswith("assets/"):
            _add(TRAY_UNIT)
        if p in ("fogg", "providers.py") or p.startswith(("fogg_core/", "audio/")):
            _add(WAKE_UNIT)
        if p in ("overlay/spark.frag.qsb", "fogg_core/harness_cli.py") or p.startswith("overlay/"):
            _add(UNIT)
        if p in ("BarWidget.qml", "Service.qml", "manifest.json") or p.startswith(("overlay/", "assets/")):
            omarchy_plugin_changed = True

    return {
        "units": units,
        "config_changed": config_changed,
        "omarchy_plugin": omarchy_plugin_changed,
    }


def _rewrite_unit_exec_paths(unit_file, target_dir, old_dirs=()):
    """Rewrite ExecStart paths inside an existing systemd unit file to point at `target_dir`."""
    import re
    if not os.path.isfile(unit_file):
        return False
    with open(unit_file, encoding="utf-8") as f:
        text = f.read()
    new_text = text
    target_norm = os.path.realpath(target_dir)
    for old in old_dirs:
        if not old:
            continue
        for cand in {os.path.abspath(os.path.expanduser(old)), os.path.realpath(os.path.expanduser(old))}:
            if cand and cand != target_norm and cand in new_text:
                new_text = new_text.replace(cand, target_norm)
    # Also catch any remaining ExecStart pointing to .../fogg or .../voice/server.py
    new_text = re.sub(
        r"(ExecStart=)(?:[^\s]+)(/fogg(?:\s|$))",
        lambda m: f"{m.group(1)}{target_norm}{m.group(2)}",
        new_text,
    )
    new_text = re.sub(
        r"(ExecStart=[^\n]*?\s)(?:[^\s]+)(/voice/server\.py(?:\s|$))",
        lambda m: f"{m.group(1)}{target_norm}{m.group(2)}",
        new_text,
    )
    if new_text == text:
        return False
    with open(unit_file, "w", encoding="utf-8") as f:
        f.write(new_text)
    return True


def _write_desktop_entries(target_dir, data_home=None):
    """Write/update user .desktop launcher entries for Fogg Settings and Fogg Setup Wizard."""
    dat_home = os.path.expanduser(data_home or os.environ.get("XDG_DATA_HOME") or "~/.local/share")
    app_dir = os.path.join(dat_home, "applications")
    os.makedirs(app_dir, exist_ok=True)
    desktop_entries = {
        "fogg-settings.desktop": (
            "[Desktop Entry]\nType=Application\nName=Fogg Settings\nGenericName=Voice Layer Settings\n"
            "Comment=Configure Fogg voice, streaming STT, custom vocabulary, and safety\n"
            f"Exec={target_dir}/fogg settings\nIcon=audio-input-microphone\n"
            "Categories=Settings;AudioVideo;\nTerminal=false\n"
        ),
        "fogg-setup.desktop": (
            "[Desktop Entry]\nType=Application\nName=Fogg Setup Wizard\nGenericName=Voice Layer Onboarding\n"
            "Comment=First-run setup wizard for Fogg\n"
            f"Exec={target_dir}/fogg setup\nIcon=preferences-system\n"
            "Categories=Settings;AudioVideo;\nTerminal=false\n"
        ),
    }
    for fname, body in desktop_entries.items():
        with open(os.path.join(app_dir, fname), "w", encoding="utf-8") as f:
            f.write(body)


def _point_runtime_to(target_dir, old_dirs=(), *, bin_dir=None, config_home=None, data_home=None, restart_services=True):
    """Repoint CLI symlink, icons, desktop launchers, and systemd units to `target_dir`."""
    import glob
    import json
    import shutil

    target_dir = os.path.realpath(os.path.expanduser(target_dir))
    bdir = os.path.expanduser(bin_dir or "~/.local/bin")
    cfg_home = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    dat_home = os.path.expanduser(data_home or os.environ.get("XDG_DATA_HOME") or "~/.local/share")

    os.makedirs(bdir, exist_ok=True)
    fogg_link = os.path.join(bdir, "fogg")
    tmp_link = f"{fogg_link}.tmp.{os.getpid()}"
    try:
        if os.path.lexists(tmp_link):
            os.unlink(tmp_link)
        os.symlink(os.path.join(target_dir, "fogg"), tmp_link)
        os.replace(tmp_link, fogg_link)
    finally:
        if os.path.lexists(tmp_link):
            try:
                os.unlink(tmp_link)
            except OSError:
                pass

    icon_dir = os.path.join(dat_home, "icons", "hicolor", "scalable", "apps")
    os.makedirs(icon_dir, exist_ok=True)
    live_icons = {
        os.path.basename(icon): icon
        for icon in glob.glob(os.path.join(target_dir, "assets", "icons", "fogg*-symbolic.svg"))
    }
    for existing in glob.glob(os.path.join(icon_dir, "fogg*-symbolic.svg")):
        if os.path.basename(existing) not in live_icons:
            try:
                os.unlink(existing)
            except OSError:
                pass
    for name, icon in live_icons.items():
        dst = os.path.join(icon_dir, name)
        tmp_i = f"{dst}.tmp.{os.getpid()}"
        os.symlink(icon, tmp_i)
        os.replace(tmp_i, dst)

    _write_desktop_entries(target_dir, data_home=dat_home)

    systemd_dir = os.path.join(cfg_home, "systemd", "user")
    rewritten_units = []
    for unit in (UNIT, TRAY_UNIT, WAKE_UNIT, VOICE_UNIT):
        ufile = os.path.join(systemd_dir, unit)
        if _rewrite_unit_exec_paths(ufile, target_dir, old_dirs=old_dirs):
            rewritten_units.append(unit)

    restarted = []
    if restart_services and rewritten_units:
        _systemctl("daemon-reload")
        for unit in rewritten_units:
            if _svc_active(unit):
                r = _systemctl("restart", unit)
                if r.returncode == 0:
                    restarted.append(unit)

    # Remove any legacy Fogg browser audio-ducking bridge manifests & flags if still present.
    _cleanup_legacy_browser_bridge(config_home=cfg_home)

    return {
        "bin": fogg_link,
        "rewritten_units": rewritten_units,
        "restarted_units": restarted,
    }


def _restart_affected_services(changed_files, live_dir, *, config_home=None, restart_services=True):
    """Restart only active systemd user units affected by `changed_files`."""
    plan = _affected_services(changed_files)
    restarted = []
    if restart_services:
        for unit in plan["units"]:
            if _svc_active(unit):
                r = _systemctl("restart", unit)
                if r.returncode == 0:
                    restarted.append(unit)
        if plan.get("omarchy_plugin"):
            import shutil
            import subprocess
            cfg_home = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
            plugin_dir = os.path.join(cfg_home, "omarchy", "plugins", "suns.fogg")
            if os.path.exists(plugin_dir) and shutil.which("omarchy-shell"):
                try:
                    r = subprocess.run(
                        ["omarchy-shell", "shell", "rescanPlugins"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                    )
                    if r.returncode == 0:
                        restarted.append("omarchy-shell:suns.fogg")
                except (OSError, subprocess.SubprocessError):
                    pass
    return restarted, plan


def deploy_init(cfg, *, source=None, live_dir=None, live_branch=None, skip_tests=False, dry=False,
                restart_services=True, bin_dir=None, config_home=None, data_home=None, config_file=None):
    """Initialize the isolated live git worktree and repoint CLI/services/launchers to it."""
    ds = deploy_settings(cfg)
    repo = os.path.realpath(os.path.expanduser(source or ds["repo"]))
    target_live = os.path.abspath(os.path.expanduser(live_dir or ds["live_dir"]))
    branch = str(live_branch or ds["live_branch"] or DEFAULT_LIVE_BRANCH).strip()

    if os.path.realpath(target_live) == repo:
        raise Problem("Live worktree directory must be separate from the dev repository.")

    if not skip_tests and not dry:
        ver = deploy_verify(repo)
        if not ver["ok"]:
            raise Problem(f"Verification failed ({ver['stage']}): {ver['error']}")

    tree_sha, head_sha, dev_branch, dirty = _git_working_tree_state(repo)
    if dry:
        return {
            "ok": True, "dry": True, "repo": repo, "live_dir": target_live, "live_branch": branch,
            "dev_branch": dev_branch, "dev_dirty": dirty, "head_sha": head_sha,
        }

    os.makedirs(RUN, mode=0o700, exist_ok=True)
    with locked("deploy", wait=60):
        target_sha = _git_create_target_commit(
            repo, repo, branch, tree_sha, head_sha, dev_branch, dirty,
            message=f"init live worktree from {dev_branch}@{head_sha[:7]}",
        )
        os.makedirs(os.path.dirname(target_live), exist_ok=True)

        if os.path.isdir(target_live) and os.path.exists(os.path.join(target_live, ".git")):
            ok_chk, _, err_chk = _git(target_live, "checkout", "-B", branch, target_sha)
            if not ok_chk:
                raise Problem(f"Could not update existing live worktree: {err_chk}")
        else:
            if os.path.exists(target_live):
                raise Problem(f"Target live directory already exists and is not a git worktree: {target_live}")
            ok_bref, _, _ = _git(repo, "rev-parse", "--verify", f"refs/heads/{branch}")
            if ok_bref:
                ok_up, _, err_up = _git(repo, "update-ref", f"refs/heads/{branch}", target_sha)
                if not ok_up:
                    raise Problem(f"Could not update branch {branch}: {err_up}")
                ok_wt, _, err_wt = _git(repo, "worktree", "add", target_live, branch)
            else:
                ok_wt, _, err_wt = _git(repo, "worktree", "add", "-b", branch, target_live, target_sha)
            if not ok_wt:
                raise Problem(f"Could not create live git worktree: {err_wt}")

        pointed = _point_runtime_to(
            target_live, old_dirs=(repo, HERE),
            bin_dir=bin_dir, config_home=config_home, data_home=data_home,
            restart_services=restart_services,
        )

        # Record dev repo + live worktree settings in user config
        cfg_dst = config_file or user_config_path(create=True)
        update_config({
            ("self_improve", "repo"): repo,
            ("self_improve", "live_dir"): target_live,
            ("self_improve", "live_branch"): branch,
            ("self_improve", "auto_promote"): ds["auto_promote"],
        }, path=cfg_dst)
        added_defaults = sync_config_defaults(os.path.join(target_live, "config.toml"), cfg_dst)

        hist = _deploy_load_history()
        hist.append({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "op": "init",
            "sha": target_sha,
            "prev_sha": "",
            "source": repo,
            "dev_branch": dev_branch,
            "dirty": dirty,
            "summary": f"Initialized live worktree ({target_sha[:7]})",
            "restarted": pointed["restarted_units"],
        })
        _deploy_save_history(hist)

    return {
        "ok": True,
        "repo": repo,
        "live_dir": target_live,
        "live_branch": branch,
        "sha": target_sha,
        "short": target_sha[:7],
        "dirty": dirty,
        "added_defaults": added_defaults,
        **pointed,
    }


def deploy_promote(cfg, *, source=None, message="", skip_tests=False, force=False, dry=False,
                   restart_services=True, notify_overlay=True, config_home=None, config_file=None):
    """Verify dev source (syntax + full unit tests) and atomically promote to the live worktree."""
    ds = deploy_settings(cfg)
    repo = os.path.realpath(os.path.expanduser(ds["repo"]))
    source_dir = os.path.realpath(os.path.expanduser(source or repo))
    live_dir = os.path.abspath(os.path.expanduser(ds["live_dir"]))
    branch = ds["live_branch"]

    if not os.path.isdir(live_dir) or not os.path.exists(os.path.join(live_dir, ".git")):
        raise Problem(f"Live worktree not initialized at {live_dir}. Run `fogg deploy init` first.")
    if os.path.realpath(source_dir) == os.path.realpath(live_dir):
        raise Problem("Refusing to promote from the live worktree itself; pass your dev repo path.")

    tree_sha, head_sha, dev_branch, dirty = _git_working_tree_state(source_dir)
    ok_old, old_sha, err_old = _git(live_dir, "rev-parse", "HEAD")
    if not ok_old or not old_sha:
        raise Problem(f"Could not read live worktree HEAD: {err_old}")
    ok_ot, old_tree, _ = _git(live_dir, "rev-parse", "HEAD^{tree}")

    same_tree = bool(ok_ot and old_tree == tree_sha)
    if same_tree and (dirty or head_sha == old_sha) and not force:
        return {
            "ok": True, "changed": False, "up_to_date": True,
            "sha": old_sha, "short": old_sha[:7], "live_dir": live_dir,
            "summary": f"Live is already up to date ({old_sha[:7]}).",
        }

    if dry:
        return {
            "ok": True, "dry": True, "changed": True,
            "source": source_dir, "live_dir": live_dir,
            "old_sha": old_sha, "head_sha": head_sha, "dirty": dirty,
        }

    if not skip_tests:
        ver = deploy_verify(source_dir)
        if not ver["ok"]:
            if notify_overlay:
                try:
                    overlay("error", text=f"Deploy blocked ({ver['stage']} failed)", hold=3200)
                except Exception:
                    pass
            raise Problem(f"Deploy aborted — {ver['stage']} check failed:\n{ver['error']}")
    else:
        ver = {"ok": True, "stage": "skipped", "summary": "Tests skipped"}

    os.makedirs(RUN, mode=0o700, exist_ok=True)
    with locked("deploy", wait=60):
        # Re-read state under lock in case another deploy completed while tests ran
        tree_sha, head_sha, dev_branch, dirty = _git_working_tree_state(source_dir)
        ok_old, old_sha, _ = _git(live_dir, "rev-parse", "HEAD")
        new_sha = _git_create_target_commit(
            source_dir, repo, branch, tree_sha, head_sha, dev_branch, dirty, message=message,
        )

        # Save rollback ref before moving live branch
        if old_sha and old_sha != new_sha:
            _git(repo, "update-ref", DEPLOY_ROLLBACK_REF, old_sha)

        ok_diff, diff_out, _ = _git(repo, "diff", "--name-only", old_sha, new_sha) if old_sha else (False, "", "")
        changed_files = [ln.strip() for ln in diff_out.splitlines() if ln.strip()] if ok_diff else []

        ok_rst, _, err_rst = _git(live_dir, "reset", "--hard", new_sha)
        if not ok_rst:
            raise Problem(f"Could not update live worktree to {new_sha[:7]}: {err_rst}")

        # Ensure live worktree stays on `live_branch` (and ref matches new_sha)
        ok_cb, cur_b, _ = _git(live_dir, "rev-parse", "--abbrev-ref", "HEAD")
        if ok_cb and cur_b != branch:
            _git(live_dir, "checkout", "-B", branch, new_sha)

        cfg_dst = config_file or user_config_path(create=False)
        added_defaults = []
        if ("config.toml" in changed_files or force) and os.path.isfile(cfg_dst):
            try:
                added_defaults = sync_config_defaults(os.path.join(live_dir, "config.toml"), cfg_dst)
            except Problem:
                added_defaults = []

        _cleanup_legacy_browser_bridge(config_home=config_home)

        if restart_services and config_home is None and any(
            p in ("install.sh", "fogg_core/evolve_logs.py") for p in changed_files
        ):
            try:
                _write_desktop_entries(live_dir)
            except OSError:
                pass

        restarted, plan = _restart_affected_services(
            changed_files, live_dir, config_home=config_home, restart_services=restart_services,
        )

        clean_msg = " ".join(str(message or "").split())
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "op": "promote",
            "sha": new_sha,
            "prev_sha": old_sha,
            "source": source_dir,
            "dev_branch": dev_branch,
            "dirty": dirty,
            "summary": clean_msg or f"Promoted {dev_branch}@{head_sha[:7]}" + (" (+working tree)" if dirty else ""),
            "changed_files": changed_files[:40],
            "restarted": restarted,
            "added_defaults": added_defaults,
            "verify": ver.get("summary", ""),
        }
        hist = _deploy_load_history()
        hist.append(entry)
        _deploy_save_history(hist)

    if notify_overlay:
        try:
            overlay("done", text=f"Fogg live updated ({new_sha[:7]})", hold=2400)
        except Exception:
            pass

    return {
        "ok": True,
        "changed": True,
        "sha": new_sha,
        "short": new_sha[:7],
        "prev_sha": old_sha,
        "prev_short": old_sha[:7] if old_sha else "",
        "live_dir": live_dir,
        "changed_files": changed_files,
        "restarted": restarted,
        "added_defaults": added_defaults,
        "verify": ver.get("summary", ""),
        "summary": entry["summary"],
    }


def deploy_rollback(cfg, *, to_sha="", steps=1, dry=False, restart_services=True,
                    notify_overlay=True, config_home=None):
    """Roll back the live worktree to the previous deployed commit (or a specific SHA)."""
    ds = deploy_settings(cfg)
    repo = os.path.realpath(os.path.expanduser(ds["repo"]))
    live_dir = os.path.abspath(os.path.expanduser(ds["live_dir"]))
    branch = ds["live_branch"]

    if not os.path.isdir(live_dir) or not os.path.exists(os.path.join(live_dir, ".git")):
        raise Problem(f"Live worktree not initialized at {live_dir}.")

    ok_old, cur_sha, err_old = _git(live_dir, "rev-parse", "HEAD")
    if not ok_old or not cur_sha:
        raise Problem(f"Could not read live worktree HEAD: {err_old}")

    target_sha = str(to_sha or "").strip()
    if target_sha:
        ok_res, resolved, err_res = _git(repo, "rev-parse", "--verify", target_sha)
        if not ok_res or not resolved:
            raise Problem(f"Unknown rollback target {target_sha!r}: {err_res}")
        target_sha = resolved
    else:
        steps = max(1, int(steps or 1))
        if steps == 1:
            ok_prev, psha, _ = _git(repo, "rev-parse", "--verify", DEPLOY_ROLLBACK_REF)
            if ok_prev and psha and psha != cur_sha:
                target_sha = psha
        if not target_sha:
            hist = _deploy_load_history()
            seen = []
            for item in reversed(hist):
                for key in ("sha", "prev_sha"):
                    cand = str(item.get(key) or "")
                    if cand and cand != cur_sha and cand not in seen:
                        seen.append(cand)
            if len(seen) >= steps:
                target_sha = seen[steps - 1]
            else:
                ok_t, tsha, _ = _git(live_dir, "rev-parse", "--verify", f"HEAD~{steps}")
                if ok_t and tsha and tsha != cur_sha:
                    target_sha = tsha
        if not target_sha:
            raise Problem("No previous live deployment available to roll back to.")

    if target_sha == cur_sha:
        return {"ok": True, "changed": False, "sha": cur_sha, "short": cur_sha[:7], "summary": "Already on that version."}

    if dry:
        return {"ok": True, "dry": True, "from_sha": cur_sha, "to_sha": target_sha, "to_short": target_sha[:7]}

    os.makedirs(RUN, mode=0o700, exist_ok=True)
    with locked("deploy", wait=60):
        _git(repo, "update-ref", DEPLOY_ROLLBACK_REF, cur_sha)
        ok_diff, diff_out, _ = _git(repo, "diff", "--name-only", cur_sha, target_sha)
        changed_files = [ln.strip() for ln in diff_out.splitlines() if ln.strip()] if ok_diff else []

        ok_rst, _, err_rst = _git(live_dir, "reset", "--hard", target_sha)
        if not ok_rst:
            raise Problem(f"Could not roll back live worktree to {target_sha[:7]}: {err_rst}")
        ok_cb, cur_b, _ = _git(live_dir, "rev-parse", "--abbrev-ref", "HEAD")
        if ok_cb and cur_b != branch:
            _git(live_dir, "checkout", "-B", branch, target_sha)

        restarted, _ = _restart_affected_services(
            changed_files, live_dir, config_home=config_home, restart_services=restart_services,
        )

        hist = _deploy_load_history()
        hist.append({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "op": "rollback",
            "sha": target_sha,
            "prev_sha": cur_sha,
            "source": live_dir,
            "summary": f"Rolled back live from {cur_sha[:7]} to {target_sha[:7]}",
            "changed_files": changed_files[:40],
            "restarted": restarted,
        })
        _deploy_save_history(hist)

    if notify_overlay:
        try:
            overlay("done", text=f"Fogg rolled back to {target_sha[:7]}", hold=2400)
        except Exception:
            pass

    return {
        "ok": True,
        "changed": True,
        "sha": target_sha,
        "short": target_sha[:7],
        "prev_sha": cur_sha,
        "prev_short": cur_sha[:7],
        "restarted": restarted,
        "summary": f"Rolled back live to {target_sha[:7]}.",
    }


def deploy_run(cfg, op="status", message="", dry=False):
    """Voice route handler for managing fogg's live git worktree and auto-promote policy."""
    act = str(op or "status").strip().lower()
    if act in ("deploy", "promote", "push", "release"):
        st = deploy_status(cfg, check_changes=True)
        if not st["worktree_exists"]:
            return _ans("Isolated live worktree is not initialized yet. Run fogg deploy init to set it up.")
        if not st["has_unpromoted_changes"]:
            return _ans(f"Live Fogg is already up to date at {st['live_short']}.")
        if dry:
            return _ans(f"Would verify tests and promote dev changes to live ({st['live_dir']}).")
        cmd = [os.path.join(HERE, "fogg"), "deploy", "_promote_bg"]
        if message:
            cmd += ["--message", str(message)]
        spawn(cmd, "deploy.log")
        return _ans("Running tests and promoting dev to live. I'll announce once it's live.")

    if act in ("rollback", "revert", "undo"):
        if dry:
            st = deploy_status(cfg, check_changes=False)
            if not st["can_rollback"]:
                return _ans("No previous live deployment to roll back to.")
            return _ans(f"Would roll back live Fogg to {st['prev_short']}.")
        res = deploy_rollback(cfg)
        return _ans(f"Rolled back live Fogg to {res['short']}.")

    if act in ("auto_on", "auto_off"):
        want = act == "auto_on"
        if not dry:
            apply_setting("self_improve", "auto_promote", want)
        return _ans(f"Auto-promote {'on' if want else 'off'}.")

    st = deploy_status(cfg, check_changes=True)
    if not st["isolated"]:
        return _ans("Live Fogg is running directly from the dev folder without an isolated worktree.")
    pending = "with unpromoted dev changes" if st["has_unpromoted_changes"] else "and matches dev"
    ap = "on" if st["auto_promote"] else "off"
    return _ans(f"Live worktree is active at {st['live_short']} {pending}. Auto-promote is {ap}.")


def cmd_deploy(cfg, argv):
    """fogg deploy [promote|init|status|rollback|auto|log]"""
    import json
    what, rest = (argv[0], argv[1:]) if argv else ("promote", [])
    if what.startswith("-"):
        what, rest = "promote", argv

    if what == "status":
        as_json = "--json" in rest
        st = deploy_status(cfg, check_changes=True)
        if as_json:
            print(json.dumps(st, indent=2))
            return 0
        mode = "isolated git worktree" if st["isolated"] else ("worktree present (not active)" if st["worktree_exists"] else "direct (not separated)")
        print(f"Live environment: {mode}")
        print(f"Dev repo:         {st['repo']}" + (f" ({st['dev_branch']}@{st['dev_short']}{', dirty' if st['dev_dirty'] else ''})" if st["dev_short"] else ""))
        print(f"Live worktree:    {st['live_dir']}" + (f" ({st['live_current_branch'] or st['live_branch']}@{st['live_short']})" if st["live_short"] else " (not initialized)"))
        print(f"Auto-promote:     {'on' if st['auto_promote'] else 'off'}")
        if st["worktree_exists"]:
            print(f"Unpromoted dev:   {'yes' if st['has_unpromoted_changes'] else 'no (up to date)'}")
            print(f"Rollback target:  {st['prev_short'] or 'none'}")
        return 0

    if what == "auto":
        if not rest:
            st = deploy_status(cfg, check_changes=False)
            print(f"Auto-promote: {'on' if st['auto_promote'] else 'off'}")
            return 0
        val = rest[0].strip().lower()
        if val not in ("on", "off", "true", "false", "1", "0"):
            print("Usage: fogg deploy auto on|off", file=sys.stderr)
            return 1
        on = val in ("on", "true", "1")
        apply_setting("self_improve", "auto_promote", on)
        print(f"Auto-promote: {'on' if on else 'off'}")
        return 0

    if what == "init":
        source, live_dir, live_branch, skip_tests, dry, no_restart = None, None, None, False, False, False
        it = iter(rest)
        for a in it:
            if a == "--source":
                source = next(it, None)
            elif a == "--live-dir":
                live_dir = next(it, None)
            elif a == "--branch":
                live_branch = next(it, None)
            elif a == "--skip-tests":
                skip_tests = True
            elif a in ("-n", "--dry-run"):
                dry = True
            elif a == "--no-restart":
                no_restart = True
            else:
                print(f"Unknown option: {a}", file=sys.stderr)
                return 1
        res = deploy_init(
            cfg, source=source, live_dir=live_dir, live_branch=live_branch,
            skip_tests=skip_tests, dry=dry, restart_services=not no_restart,
        )
        if dry:
            print(f"Would initialize live worktree at {res['live_dir']} (branch {res['live_branch']}) from {res['repo']}")
            return 0
        print(f"Initialized isolated live worktree at {res['live_dir']} ({res['live_branch']}@{res['short']})")
        print(f"Dev repo: {res['repo']}")
        if res.get("restarted_units"):
            print(f"Restarted services: {', '.join(res['restarted_units'])}")
        return 0

    if what in ("promote", "_promote_bg"):
        is_bg = what == "_promote_bg"
        source, message, skip_tests, force, dry, no_restart = None, "", False, False, False, False
        it = iter(rest)
        for a in it:
            if a == "--source":
                source = next(it, None)
            elif a in ("-m", "--message"):
                message = next(it, "")
            elif a == "--skip-tests":
                skip_tests = True
            elif a == "--force":
                force = True
            elif a in ("-n", "--dry-run"):
                dry = True
            elif a == "--no-restart":
                no_restart = True
            else:
                message = (message + " " + a).strip()
        try:
            res = deploy_promote(
                cfg, source=source, message=message, skip_tests=skip_tests,
                force=force, dry=dry, restart_services=not no_restart,
            )
        except Problem as e:
            if is_bg:
                cmd_announce(cfg, [f"Deploy failed: {str(e).splitlines()[0][:140]}"])
                return 1
            raise
        if dry:
            print(f"Would promote {res['source']} -> {res['live_dir']} (current live: {res['old_sha'][:7]})")
            return 0
        if not res.get("changed"):
            msg = res.get("summary") or f"Live is already up to date ({res.get('short', '')})."
            if is_bg:
                cmd_announce(cfg, [msg])
            else:
                print(msg)
            return 0
        extra = f" · restarted {', '.join(res['restarted'])}" if res.get("restarted") else ""
        msg = f"Promoted to live ({res['short']}){extra}"
        if is_bg:
            cmd_announce(cfg, [f"Promoted dev changes to live Fogg at {res['short']}."])
        else:
            print(msg)
            if res.get("verify"):
                print(f"Verified: {res['verify']}")
            if res.get("added_defaults"):
                print(f"Synced new config defaults: {', '.join(res['added_defaults'])}")
        return 0

    if what == "rollback":
        to_sha, steps, dry, no_restart = "", 1, False, False
        it = iter(rest)
        for a in it:
            if a == "--steps":
                steps = int(next(it, "1"))
            elif a in ("-n", "--dry-run"):
                dry = True
            elif a == "--no-restart":
                no_restart = True
            elif not to_sha:
                to_sha = a
            else:
                print(f"Unknown option: {a}", file=sys.stderr)
                return 1
        res = deploy_rollback(cfg, to_sha=to_sha, steps=steps, dry=dry, restart_services=not no_restart)
        if dry:
            print(f"Would roll back live from {res['from_sha'][:7]} to {res['to_short']}")
            return 0
        extra = f" · restarted {', '.join(res['restarted'])}" if res.get("restarted") else ""
        print(f"Rolled back live to {res['short']}{extra}")
        return 0

    if what == "log":
        n = int(rest[0]) if rest and rest[0].isdigit() else 15
        hist = _deploy_load_history()[-n:]
        if not hist:
            print("No deployments recorded yet.")
            return 0
        for e in hist:
            sha = str(e.get("sha") or "")[:7]
            op_name = e.get("op", "promote")
            restarted = f" [restarted: {', '.join(e['restarted'])}]" if e.get("restarted") else ""
            print(f"{e.get('time', '-')}  {op_name:<8}  {sha}  {e.get('summary', '')}{restarted}")
        return 0

    print("Usage: fogg deploy [promote|init|status|rollback|auto|log]", file=sys.stderr)
    return 1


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
found, state briefly what you checked.
- Answer in the language the user spoke."""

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


