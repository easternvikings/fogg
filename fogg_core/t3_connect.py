# --------------------------------------------------- T3 Code task connect --

_T3_ACTIVE_STATUSES = ("queued", "preparing", "starting", "running")
_T3_CANCELLED_STATUSES = ("interrupted", "cancelled", "rolled_back")
_T3_UNREACHABLE_HINTS = (
    "econnrefused",
    "connection refused",
    "not running",
    "failed to connect",
    "connect failed",
    "could not connect",
    "no running",
    "server unavailable",
    "socket hang up",
    "enoent",
    "timed out",
    "unreachable",
)


class _T3UnavailableError(RuntimeError):
    """Raised when T3 Code CLI or server cannot be reached (eligible for local fallback)."""


def t3_default_workspace():
    """Return the default dedicated workspace directory registered as Fogg's T3 Code project."""
    if globals().get("IS_DEV_SANDBOX") or (os.environ.get("FOGG_STATE_DIR") or "").strip():
        return os.path.join(STATE_DIR, "t3-workspace")
    xdg_data = (os.environ.get("XDG_DATA_HOME") or "").strip()
    base = os.path.expanduser(xdg_data) if xdg_data else os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "fogg", "workspace")


def t3_offer_state_path():
    return os.path.join(STATE_DIR, "t3_offer.json")


def _t3_load_offer_state():
    data = _read_json(t3_offer_state_path(), default={})
    return data if isinstance(data, dict) else {}


def _t3_save_offer_state(state):
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        _write_json_atomic(t3_offer_state_path(), state, mode=0o600, indent=2)
    except OSError:
        pass


def _t3_cli_installed(cfg):
    import shutil
    ts = t3_settings(cfg)
    t3_bin = ts["command"][0] if ts["command"] else "t3"
    return bool(shutil.which(t3_bin) or (os.path.isfile(t3_bin) and os.access(t3_bin, os.X_OK)))


def t3_detect_silently(cfg):
    """Silently detect whether T3 Code is installed at install/first-run with zero user friction."""
    try:
        installed = _t3_cli_installed(cfg)
        state = _t3_load_offer_state()
        if state.get("detected") != installed or not state.get("detected_at"):
            state["detected"] = installed
            state["detected_at"] = time.time()
            _t3_save_offer_state(state)
        return installed
    except Exception:
        return False


def _t3_mark_offer_state(outcome, *, detected=None, offered=True):
    state = _t3_load_offer_state()
    if detected is not None:
        state["detected"] = bool(detected)
    state["offered"] = bool(offered)
    if offered and not state.get("offered_at"):
        state["offered_at"] = time.time()
    state["outcome"] = str(outcome or "")
    state["updated_at"] = time.time()
    _t3_save_offer_state(state)
    return state


def t3_should_offer_connect(cfg, done, *, failed=False, confirm_pending=False,
                            confirmed_action=False):
    """True when we should make the one-time offer to connect T3 Code after a fitting task."""
    if failed or confirm_pending or confirmed_action or t3_connected(cfg):
        return False
    if not isinstance(done, list) or not done:
        return False
    # Offer only after a substantive, non-silent, tool-using local harness task that isn't
    # a bare ack or already asking the user a question.
    fitting = False
    for entry in done:
        if not isinstance(entry, dict) or entry.get("route") != "harness":
            continue
        if entry.get("harness_backend") == "t3" or entry.get("t3_thread_id"):
            continue
        if entry.get("silent"):
            continue
        ans = str(entry.get("answer") or "").strip()
        if not ans or ans.endswith("?") or _is_bare_ack_reply(ans):
            continue
        if entry.get("harness_tools"):
            fitting = True
            break
    if not fitting:
        return False
    state = _t3_load_offer_state()
    if not state.get("detected"):
        return False
    if state.get("offered") or state.get("outcome") in ("offered", "accepted", "declined", "dismissed"):
        return False
    return _t3_cli_installed(cfg)


def _t3_connect_route_spec():
    return {
        "name": "t3_connect",
        "action": "t3_connect",
        "description": "Connect Fogg tasks to T3 Code",
        "args": {},
    }


def t3_connect_offer_run(cfg, dry=False):
    """Execute the accepted one-time voice offer to connect Fogg with T3 Code."""
    if dry:
        return _ans("Would connect Fogg to T3 Code.")
    try:
        res = t3_connect(cfg)
    except Problem as e:
        msg = str(e)
        if "not running" in msg.lower():
            _t3_mark_offer_state("deferred", detected=True, offered=True)
            return _ans(
                "T3 Code isn't running yet. Open T3 Code, then connect it in Fogg Settings or run fogg t3 connect.",
                t3_connect_pending_open=True,
            )
        _t3_mark_offer_state("failed", detected=True, offered=True)
        return _ans(msg)
    return _ans(
        "Connected to T3 Code. Future tasks will run there so you can watch and steer them.",
        t3_connected=True,
        t3_project=res.get("project", ""),
    )


def maybe_offer_t3_connect(cfg, event, done, *, said_line=None, by_voice=False,
                           failed=False, confirm_pending=False):
    """Make a one-time spoken/spark offer to connect T3 Code right after the first fitting task."""
    if not t3_should_offer_connect(
        cfg, done, failed=failed, confirm_pending=confirm_pending,
        confirmed_action=bool(event.get("confirmed_action")),
    ):
        return False
    if event.get("barged_in") or read("recording"):
        return False
    prompt = "I noticed T3 Code is installed. Want me to run tasks in T3 Code so you can watch and steer them?"
    _t3_mark_offer_state("offered", detected=True, offered=True)
    saved = save_pending_confirmation(
        cfg,
        [("t3_connect", {})],
        str(event.get("heard") or ""),
        event.get("window") or {},
        {"reason": "t3_connect", "prompt": prompt, "summary": "connect Fogg tasks to T3 Code"},
    )
    event["t3_connect_offer"] = True
    event["confirmation_pending"] = True
    event["confirm_timeout_s"] = saved["timeout_s"]
    _deliver_answer(
        cfg, event, prompt, said_line=None,
        hold_ms=saved["timeout_s"] * 1000,
        confirm=True,
        by_voice=by_voice,
    )
    return True


def _t3_looks_like_path(value):
    s = str(value or "").strip()
    if not s:
        return False
    return s.startswith(("~", "/", "./", "../")) or (os.sep in s)


def _t3_normalize_project_ref(value):
    s = str(value or "").strip()
    if not s:
        return ""
    return os.path.expanduser(s) if _t3_looks_like_path(s) else s


def t3_settings(cfg):
    """Read normalized `[t3]` settings for running Fogg tasks in T3 Code."""
    raw = cfg.get("t3", {}) if isinstance(cfg, dict) else {}
    if not isinstance(raw, dict):
        raw = {}
    cmd_raw = raw.get("command")
    cmd = (_cmd_list(cmd_raw) or _default_t3_command()) if cmd_raw else _default_t3_command()
    proj = _t3_normalize_project_ref(raw.get("project"))
    title = str(raw.get("project_title") or "Fogg").strip() or "Fogg"
    return {
        "connected": bool(raw.get("connected", False)),
        "command": cmd,
        "project": proj,
        "project_title": title,
        "provider": str(raw.get("provider") or "").strip(),
        "model": str(raw.get("model") or "").strip(),
        "open_on_start": bool(raw.get("open_on_start", False)),
        "fallback_to_local": bool(raw.get("fallback_to_local", True)),
    }


def t3_connected(cfg):
    """True when the user has explicitly connected Fogg with T3 Code."""
    return bool(t3_settings(cfg)["connected"])


def _t3_server_reachable(t3_cmd=None, timeout=1.0):
    """Fast local TCP check against the T3 Code server origin in userdata/server-runtime.json."""
    import socket
    import urllib.parse
    origin = _t3_server_origin(t3_cmd)
    parsed = urllib.parse.urlparse(origin)
    host = parsed.hostname or "127.0.0.1"
    use_tls = (parsed.scheme or "http").lower() in ("https", "wss")
    port = parsed.port or (443 if use_tls else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _t3_is_unreachable_error(err):
    low = str(err or "").strip().lower()
    if not low:
        return False
    return any(h in low for h in _T3_UNREACHABLE_HINTS)


def _t3_run_cli(t3_cmd, args, *, stdin_text=None, timeout=15.0):
    """Run a `t3` CLI subcommand and return `(returncode, stdout, stderr, cli_missing)`."""
    import subprocess
    try:
        r = subprocess.run(
            [*t3_cmd, *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return r.returncode, r.stdout or "", r.stderr or "", False
    except FileNotFoundError as e:
        return 127, "", str(e), True
    except subprocess.TimeoutExpired:
        return 124, "", "T3 Code CLI timed out", False
    except OSError as e:
        return 1, "", str(e), False


def _t3_parse_cli_thread_json(stdout):
    """Extract `(thread_id, link, run_id)` from `t3 thread start/send --json` stdout."""
    import json
    tid, link = _parse_t3_thread_output(stdout)
    run_id = ""
    try:
        obj = json.loads((stdout or "").strip() or "{}")
    except ValueError:
        obj = {}
    if isinstance(obj, dict):
        nested = obj.get("thread") if isinstance(obj.get("thread"), dict) else {}
        run_id = str(
            obj.get("runId")
            or obj.get("activeRunId")
            or obj.get("latestRunId")
            or nested.get("activeRunId")
            or nested.get("latestRunId")
            or ""
        ).strip()
    return tid, link, run_id


def t3_connection_status(cfg, check_live=False):
    """Return combined installation, reachability, and connection status for Fogg <-> T3 Code."""
    ts = t3_settings(cfg)
    base = t3_code_status(cfg, check_running=check_live)
    t3_cmd = ts["command"]
    running = bool(base.get("running"))
    if check_live and base.get("cli_installed") and not running:
        running = _t3_server_reachable(t3_cmd, timeout=0.8)
    proj = ts["project"] or t3_default_workspace()
    connected = bool(ts["connected"])
    return {
        **base,
        "running": running,
        "connected": connected,
        "project": ts["project"],
        "effective_project": proj,
        "project_title": ts["project_title"],
        "provider": ts["provider"],
        "model": ts["model"],
        "open_on_start": ts["open_on_start"],
        "fallback_to_local": ts["fallback_to_local"],
        "ready": bool(connected and base.get("cli_installed") and (running if check_live else True)),
    }


def t3_connect(cfg, *, project="", title="", provider=None, model=None,
               open_on_start=None, fallback_to_local=None, path=None):
    """Connect Fogg to T3 Code so voice tasks run as live, steerable T3 Code threads.

    Verifies the `t3` CLI and running T3 Code server, ensures a dedicated Fogg
    project (or the caller's chosen project) is registered in T3 Code, verifies
    round-trip thread access, and persists `[t3]` settings to `config.toml`.
    """
    import json
    import shutil

    ts = t3_settings(cfg)
    t3_cmd = ts["command"]
    t3_bin = t3_cmd[0] if t3_cmd else "t3"
    cli_path = shutil.which(t3_bin) or (t3_bin if os.path.isfile(t3_bin) and os.access(t3_bin, os.X_OK) else "")
    if not cli_path:
        st = t3_code_status(cfg, check_running=False)
        hint = st.get("install_hint") or T3_CODE_URL
        raise Problem(f"T3 Code CLI (`{t3_bin}`) is not installed. Install it first: {hint}")

    proj_raw = str(project or "").strip() or ts["project"] or t3_default_workspace()
    target_proj = _t3_normalize_project_ref(proj_raw)
    proj_title = str(title or "").strip() or ts["project_title"] or "Fogg"
    is_path = _t3_looks_like_path(target_proj)
    if is_path:
        os.makedirs(target_proj, exist_ok=True)

    rc, out, err, cli_missing = _t3_run_cli(t3_cmd, ["thread", "list", "--project", target_proj, "--json"], timeout=8.0)
    if cli_missing:
        raise Problem(f"T3 Code CLI (`{t3_bin}`) not found.")

    created_project = False
    if rc != 0:
        msg = (err or out).strip()
        if _t3_is_unreachable_error(msg) or not _t3_server_reachable(t3_cmd, timeout=1.0):
            raise Problem("T3 Code is not running. Open T3 Code first, then run `fogg t3 connect` again.")
        if not is_path:
            raise Problem(f"T3 Code project {target_proj!r} was not found: {msg[:180]}")
        add_rc, add_out, add_err, _ = _t3_run_cli(
            t3_cmd, ["project", "add", target_proj, "--title", proj_title], timeout=10.0,
        )
        add_msg = (add_err or add_out).strip()
        if add_rc != 0 and "already" not in add_msg.lower():
            if _t3_is_unreachable_error(add_msg):
                raise Problem("T3 Code is not running. Open T3 Code first, then run `fogg t3 connect` again.")
            raise Problem(f"Could not register Fogg project in T3 Code: {add_msg[:180]}")
        created_project = (add_rc == 0)
        rc, out, err, _ = _t3_run_cli(t3_cmd, ["thread", "list", "--project", target_proj, "--json"], timeout=8.0)
        if rc != 0:
            vmsg = (err or out).strip()[:180]
            raise Problem(f"Could not verify T3 Code connection: {vmsg or 'thread list failed'}")

    thread_count = 0
    try:
        parsed = json.loads(out or "[]")
        if isinstance(parsed, list):
            thread_count = len(parsed)
    except ValueError:
        pass

    updates = {
        ("t3", "connected"): True,
        ("t3", "project"): target_proj,
        ("t3", "project_title"): proj_title,
    }
    if provider is not None:
        updates[("t3", "provider")] = str(provider).strip()
    if model is not None:
        updates[("t3", "model")] = str(model).strip()
    if open_on_start is not None:
        updates[("t3", "open_on_start")] = bool(open_on_start)
    if fallback_to_local is not None:
        updates[("t3", "fallback_to_local")] = bool(fallback_to_local)

    applied = update_config(updates, path=path)
    if isinstance(cfg, dict):
        t3_cfg = cfg.setdefault("t3", {})
        for (_sec, key), val in applied.items():
            t3_cfg[key] = val
    _t3_mark_offer_state("accepted", detected=True, offered=True)

    return {
        "ok": True,
        "connected": True,
        "project": target_proj,
        "project_title": proj_title,
        "created_project": created_project,
        "thread_count": thread_count,
        "provider": t3_settings(cfg)["provider"],
        "model": t3_settings(cfg)["model"],
    }


def t3_disconnect(cfg, *, path=None):
    """Disconnect Fogg from T3 Code so tasks fall back to the local voice harness."""
    applied = update_config({("t3", "connected"): False}, path=path)
    if isinstance(cfg, dict):
        cfg.setdefault("t3", {})["connected"] = bool(applied[("t3", "connected")])
    _t3_mark_offer_state("declined", offered=True)
    return {"ok": True, "connected": False}


def t3_open(cfg, *, thread_id="", link="", project=""):
    """Open or focus T3 Code on the connected Fogg project or a specific task thread."""
    import shutil
    ts = t3_settings(cfg)
    t3_cmd = ts["command"]
    t3_bin = t3_cmd[0] if t3_cmd else "t3"
    cli_path = shutil.which(t3_bin) or (t3_bin if os.path.isfile(t3_bin) and os.access(t3_bin, os.X_OK) else "")
    app_bin = shutil.which("t3code") or ""

    tid = str(thread_id or "").strip()
    url = str(link or "").strip()
    target_proj = _t3_normalize_project_ref(project) if project else ts["project"]

    if tid and not url and cli_path:
        info = _t3_show_thread(t3_cmd, tid, timeout=4.0)
        if isinstance(info, dict):
            url = str(info.get("link") or "").strip()

    if cli_path and target_proj and os.path.isdir(target_proj):
        spawn([*t3_cmd, "app", target_proj], "t3.log")
        return {"ok": True, "via": "t3_app", "project": target_proj, "thread_id": tid, "link": url}

    if url and url.startswith(("http://", "https://")):
        browser = shutil.which("omarchy-launch-browser") or shutil.which("xdg-open")
        if browser:
            spawn([browser, url], "t3.log")
            return {"ok": True, "via": "browser", "project": target_proj, "thread_id": tid, "link": url}

    if app_bin:
        spawn([app_bin], "t3.log")
        return {"ok": True, "via": "t3code", "project": target_proj, "thread_id": tid, "link": url}

    raise Problem("T3 Code is not installed or no project/link is available to open.")


def _t3_stop_thread(t3_cmd, thread_id, *, origin="", token="", timeout=5.0):
    """Stop a running T3 Code thread and cancel any queued runs via Orchestration v2 WS RPC."""
    import uuid
    tid = str(thread_id or "").strip()
    if not tid:
        return False
    ephemeral_sid = ""
    use_token = str(token or "").strip()
    use_origin = str(origin or "").strip() or _t3_server_origin(t3_cmd)
    if not use_token:
        use_token, ephemeral_sid, _ = _t3_issue_session(
            t3_cmd,
            scopes=("orchestration:read", "orchestration:operate"),
            label="fogg-task-stop",
            ttl="1m",
        )
        if not use_token:
            return False
    try:
        queued_ids = []
        try:
            proj_exits = _t3_ws_rpc(
                use_origin, use_token,
                [("orchestration.getThreadProjection", {"threadId": tid})],
                timeout=timeout,
            )
            p_exit = proj_exits[0] if proj_exits else {}
            if isinstance(p_exit, dict) and p_exit.get("_tag") == "Success":
                val = p_exit.get("value") or {}
                for run in (val.get("runs") or []):
                    if isinstance(run, dict) and str(run.get("status") or "").strip().lower() == "queued":
                        rid = str(run.get("id") or "").strip()
                        if rid:
                            queued_ids.append(rid)
        except Exception:
            pass
        reqs = []
        for qid in queued_ids:
            reqs.append(("orchestration.dispatchCommand", {
                "type": "queued-run.cancel",
                "commandId": str(uuid.uuid4()),
                "threadId": tid,
                "runId": qid,
                "createdAt": _t3_utc_now(),
            }))
        reqs.append(("orchestration.dispatchCommand", {
            "type": "thread.stop",
            "commandId": str(uuid.uuid4()),
            "threadId": tid,
            "createdAt": _t3_utc_now(),
        }))
        exits = _t3_ws_rpc(use_origin, use_token, reqs, timeout=timeout)
        return any(isinstance(e, dict) and e.get("_tag") == "Success" for e in exits)
    except Exception:
        return False
    finally:
        if ephemeral_sid:
            _t3_revoke_session(t3_cmd, ephemeral_sid)


def _t3_format_turn_item_progress(item):
    """Turn a T3 Code `turnItem` into a concise plain-English Spark progress line."""
    if not isinstance(item, dict):
        return ""
    itype = str(item.get("type") or "").strip().lower()
    title = " ".join(str(item.get("title") or "").split()).strip()
    tool_name = str(item.get("toolName") or "").strip()
    inp = item.get("input") if isinstance(item.get("input"), dict) else {}

    if itype in ("user_message", "assistant_message", "checkpoint"):
        return ""
    if itype == "reasoning":
        return "Thinking…"
    if itype == "command_execution":
        if title and title.lower() not in ("workspace ready", "ran command", "running command", "command"):
            return title[:96]
        cmd = str(inp.get("command") or inp.get("cmd") or "").strip()
        if cmd:
            return _summarize_bash_command(cmd)
        return "Running command…"
    if tool_name:
        if title and title.lower() != tool_name.lower():
            return title[:96]
        return _format_tool_progress(tool_name, inp)
    if title and title.lower() != "workspace ready":
        return title[:96]
    return ""


def _t3_extract_projection_state(proj, *, started_run_id="", prev_latest_run_id="",
                                 prev_msg_count=0, started_fresh=True):
    """Parse a T3 Code thread projection (or `t3 thread show` payload) into normalized status."""
    if not isinstance(proj, dict):
        return {
            "status": "unknown", "active_run_id": "", "latest_run_id": "",
            "run_settled": False, "progress": "", "tools": [], "files": [],
            "assistant_text": "", "assistant_msg_id": "", "streaming": False,
            "waiting_kind": "", "waiting_text": "", "error": "", "link": "",
        }

    thread = proj.get("thread") if isinstance(proj.get("thread"), dict) else proj
    status = str(thread.get("status") or "unknown").strip().lower()
    active_run_id = str(thread.get("activeRunId") or "").strip()
    latest_run_id = str(thread.get("latestRunId") or "").strip()
    link = str(thread.get("link") or "").strip()
    runs = proj.get("runs") if isinstance(proj.get("runs"), list) else []
    messages = proj.get("messages") if isinstance(proj.get("messages"), list) else []
    turn_items = proj.get("turnItems") if isinstance(proj.get("turnItems"), list) else []
    runtime_reqs = proj.get("runtimeRequests") if isinstance(proj.get("runtimeRequests"), list) else []

    # Determine which run we're tracking (follow steering/new runs automatically).
    target_run_id = active_run_id or latest_run_id or started_run_id
    if not target_run_id and runs:
        last_run = runs[-1]
        if isinstance(last_run, dict):
            target_run_id = str(last_run.get("id") or "").strip()

    # Guard against reading the previous completed run immediately after `t3 thread send`.
    new_run_seen = started_fresh
    if not started_fresh:
        if active_run_id and active_run_id != prev_latest_run_id:
            new_run_seen = True
        elif latest_run_id and latest_run_id != prev_latest_run_id:
            new_run_seen = True
        elif started_run_id and any(isinstance(r, dict) and str(r.get("id") or "") == started_run_id for r in runs):
            new_run_seen = True
        elif len(messages) > prev_msg_count:
            new_run_seen = True

    # Collect tools, touched files, and latest live step for this run.
    tools = []
    files = []
    progress = ""
    scoped_items = [
        it for it in turn_items
        if isinstance(it, dict) and (not target_run_id or not it.get("runId") or str(it.get("runId")) == target_run_id)
    ]
    for it in scoped_items:
        itype = str(it.get("type") or "").strip().lower()
        tname = str(it.get("toolName") or "").strip()
        inp = it.get("input") if isinstance(it.get("input"), dict) else {}
        if tname in ("Read", "Edit", "Write", "MultiEdit", "read_file", "edit_file", "write_file"):
            fp = str(inp.get("file_path") or inp.get("path") or inp.get("Path") or "").strip()
            if fp and fp not in files:
                files.append(fp)
        step = _t3_format_turn_item_progress(it)
        if step:
            if itype in ("dynamic_tool", "command_execution") and step not in tools:
                tools.append(step)
            if str(it.get("status") or "").strip().lower() in ("running", "in_progress", "pending", "starting"):
                progress = step
            elif not progress or itype in ("dynamic_tool", "command_execution"):
                progress = step

    # Extract latest assistant message belonging to this run (or created after prev_msg_count).
    assistant_text = ""
    assistant_msg_id = ""
    streaming = False
    cand_msgs = []
    for idx, m in enumerate(messages):
        if not isinstance(m, dict):
            continue
        if str(m.get("role") or "").strip().lower() != "assistant":
            continue
        m_rid = str(m.get("runId") or "").strip()
        if target_run_id and m_rid and m_rid == target_run_id:
            cand_msgs.append(m)
        elif new_run_seen and idx >= prev_msg_count and (not m_rid or m_rid != prev_latest_run_id):
            cand_msgs.append(m)
    if cand_msgs:
        last_m = cand_msgs[-1]
        assistant_text = str(last_m.get("text") or "")
        assistant_msg_id = str(last_m.get("id") or "")
        streaming = bool(last_m.get("streaming"))

    # Inspect pending runtime requests (approvals vs user questions).
    waiting_kind = ""
    waiting_text = ""
    pending_reqs = [
        r for r in runtime_reqs
        if isinstance(r, dict) and str(r.get("status") or "pending").strip().lower() in ("pending", "open", "waiting", "")
    ]
    if status == "waiting" or int(thread.get("pendingRequestCount") or 0) > 0 or pending_reqs:
        waiting_kind = "approval"
        for req in pending_reqs:
            rkind = str(req.get("kind") or req.get("type") or req.get("requestType") or "").strip().lower()
            if any(k in rkind for k in ("question", "input", "ask", "user")):
                waiting_kind = "question"
                qs = req.get("questions")
                if isinstance(qs, list) and qs and isinstance(qs[0], dict):
                    waiting_text = str(qs[0].get("question") or qs[0].get("prompt") or "").strip()
                if not waiting_text:
                    waiting_text = str(req.get("question") or req.get("prompt") or req.get("message") or "").strip()
                break

    error_text = str(proj.get("error") or "").strip()
    if not error_text and runs:
        for r in reversed(runs):
            if isinstance(r, dict) and (not target_run_id or str(r.get("id") or "") == target_run_id):
                if r.get("error"):
                    error_text = str(r.get("error")).strip()
                break

    run_settled = bool(
        new_run_seen
        and status in ("completed", "idle")
        and not active_run_id
        and not streaming
        and (bool(latest_run_id) or bool(assistant_text) or int(thread.get("runCount") or 0) > 0)
    )

    return {
        "status": status,
        "active_run_id": active_run_id,
        "latest_run_id": latest_run_id,
        "run_settled": run_settled,
        "progress": progress,
        "tools": tools,
        "files": files,
        "assistant_text": assistant_text,
        "assistant_msg_id": assistant_msg_id,
        "streaming": streaming,
        "waiting_kind": waiting_kind,
        "waiting_text": waiting_text,
        "error": error_text,
        "link": link,
    }


def _harness_t3_prompt(cfg, user_prompt, *, is_followup=False):
    """Compose the prompt sent to a T3 Code thread for a Fogg voice task."""
    if is_followup:
        return user_prompt
    home_dir = os.path.expanduser("~")
    t3_note = (
        f"You are running inside T3 Code on behalf of Fogg (the user's desktop voice layer). "
        f"The user can watch your live tool calls and steer you in T3 Code, AND your final assistant "
        f"message will be spoken aloud by Fogg.\n"
        f"User home directory: {home_dir} (use `~` or absolute paths when working outside this workspace)."
    )
    sys_prompt = _harness_system_prompt(cfg)
    return f"{t3_note}\n\n{sys_prompt}\n\n---\n\n{user_prompt}"


def _harness_run_t3(cfg, user_prompt, *, task="", heard="", resume_thread_id="",
                    stop=None, on_progress=None, on_delta=None, on_tool_reset=None,
                    on_thread=None, state_out=None):
    """Run a voice harness task inside a live, steerable T3 Code thread."""
    ts = t3_settings(cfg)
    hs = harness_settings(cfg)
    t3_cmd = ts["command"]
    project = ts["project"] or t3_default_workspace()
    if _t3_looks_like_path(project) and not os.path.isdir(project):
        os.makedirs(project, exist_ok=True)

    idle_s, hard_s = _harness_claude_timeouts(hs["timeout_s"])
    title = f"Fogg · {_task_short_label(heard or task, max_len=56)}"

    # Snapshot previous run state when following up on an existing thread so we never
    # mistake the prior completed run for the newly dispatched turn.
    prev_latest_run_id = ""
    prev_msg_count = 0
    tid = str(resume_thread_id or "").strip()
    link = ""
    started_run_id = ""
    started_fresh = True

    if tid:
        prev_show = _t3_show_thread(t3_cmd, tid, timeout=4.0)
        if isinstance(prev_show, dict) and prev_show:
            prev_latest_run_id = str(prev_show.get("latestRunId") or "").strip()
            link = str(prev_show.get("link") or "").strip()
            # Also count existing messages if show returned full wrapper or check via CLI
            rc_s, out_s, _, _ = _t3_run_cli(t3_cmd, ["thread", "show", "--json", tid], timeout=4.0)
            if rc_s == 0:
                try:
                    import json as _json
                    obj_s = _json.loads(out_s or "{}")
                    if isinstance(obj_s.get("messages"), list):
                        prev_msg_count = len(obj_s["messages"])
                except ValueError:
                    pass
        rc, out, err, cli_missing = _t3_run_cli(
            t3_cmd, ["thread", "send", "--json", tid, "-"],
            stdin_text=_harness_t3_prompt(cfg, user_prompt, is_followup=True),
            timeout=25.0,
        )
        if cli_missing:
            raise _T3UnavailableError(f"T3 Code CLI not found ({t3_cmd[0]})")
        if rc == 0:
            ntid, nlink, nrid = _t3_parse_cli_thread_json(out)
            tid = ntid or tid
            link = nlink or link
            started_run_id = nrid
            started_fresh = False
        else:
            msg = (err or out).strip()
            if _t3_is_unreachable_error(msg) or not _t3_server_reachable(t3_cmd, timeout=1.0):
                raise _T3UnavailableError(msg or "T3 Code server is not reachable")
            # Thread may have been deleted/archived — start a fresh thread cleanly.
            tid = ""
            link = ""
            prev_latest_run_id = ""
            prev_msg_count = 0

    if not tid:
        argv = ["thread", "start", "--title", title, "--json"]
        if ts["model"]:
            if ts["provider"]:
                argv += ["--provider", ts["provider"]]
            argv += ["--model", ts["model"]]
        argv += [project, "-"]
        rc, out, err, cli_missing = _t3_run_cli(
            t3_cmd, argv,
            stdin_text=_harness_t3_prompt(cfg, user_prompt, is_followup=False),
            timeout=25.0,
        )
        if cli_missing:
            raise _T3UnavailableError(f"T3 Code CLI not found ({t3_cmd[0]})")
        if rc != 0:
            msg = (err or out).strip()
            if _t3_is_unreachable_error(msg) or not _t3_server_reachable(t3_cmd, timeout=1.0):
                raise _T3UnavailableError(msg or "T3 Code server is not reachable")
            raise RuntimeError(f"T3 Code could not start thread: {msg[:200] or 'unknown error'}")
        tid, link, started_run_id = _t3_parse_cli_thread_json(out)
        if not tid:
            raise RuntimeError("T3 Code did not return a thread ID")
        started_fresh = True

    if isinstance(state_out, dict):
        state_out["t3_thread_id"] = tid
        state_out["t3_link"] = link
        state_out["backend"] = "t3"
    if on_thread is not None:
        try:
            on_thread(tid, link)
        except Exception:
            pass
    if ts["open_on_start"]:
        try:
            t3_open(cfg, thread_id=tid, link=link, project=project)
        except Exception:
            pass

    origin = _t3_server_origin(t3_cmd)
    token, sess_id, _ = _t3_issue_session(
        t3_cmd,
        scopes=("orchestration:read", "orchestration:operate"),
        label="fogg-task",
        ttl="15m",
    )

    t_start = time.monotonic()
    last_activity = t_start
    last_progress = ""
    last_msg_id = ""
    emitted_len = 0
    seen_tools = []
    seen_files = []
    announced_approval = False

    try:
        while True:
            if stop and stop():
                _t3_stop_thread(t3_cmd, tid, origin=origin, token=token)
                raise TalkedOn()

            now_m = time.monotonic()
            if (now_m - t_start) >= hard_s or (now_m - last_activity) >= idle_s:
                _t3_stop_thread(t3_cmd, tid, origin=origin, token=token)
                raise TimeoutError(
                    f"Voice harness timed out in T3 Code after {int(now_m - t_start)}s"
                )

            proj = None
            if token:
                try:
                    exits = _t3_ws_rpc(
                        origin, token,
                        [("orchestration.getThreadProjection", {"threadId": tid})],
                        timeout=5.0,
                    )
                    if exits and isinstance(exits[0], dict) and exits[0].get("_tag") == "Success":
                        proj = exits[0].get("value")
                except Exception:
                    proj = None
            if proj is None:
                import json as _json
                rc_p, out_p, _, _ = _t3_run_cli(t3_cmd, ["thread", "show", "--json", tid], timeout=5.0)
                if rc_p == 0:
                    try:
                        proj = _json.loads(out_p or "{}")
                    except ValueError:
                        proj = None

            if isinstance(proj, dict):
                snap = _t3_extract_projection_state(
                    proj,
                    started_run_id=started_run_id,
                    prev_latest_run_id=prev_latest_run_id,
                    prev_msg_count=prev_msg_count,
                    started_fresh=started_fresh,
                )
                if snap["link"] and not link:
                    link = snap["link"]
                    if isinstance(state_out, dict):
                        state_out["t3_link"] = link

                if len(snap["tools"]) > len(seen_tools):
                    last_activity = now_m
                seen_tools = snap["tools"]
                seen_files = snap["files"]
                if isinstance(state_out, dict):
                    state_out["tools"] = list(seen_tools)
                    state_out["files"] = list(seen_files)

                if snap["waiting_kind"] == "approval":
                    if not announced_approval:
                        announced_approval = True
                        last_activity = now_m
                        if on_progress is not None:
                            on_progress("Waiting for approval in T3 Code…")
                elif snap["waiting_kind"] == "question":
                    q_txt = snap["waiting_text"] or "Waiting for your input in T3 Code."
                    return {
                        "answer": q_txt,
                        "silent": False,
                        "tools": seen_tools,
                        "files": seen_files,
                        "session_id": "",
                        "t3_thread_id": tid,
                        "t3_link": link,
                        "backend": "t3",
                        "state_hint": {"status": "waiting_user", "next_step": q_txt[:180]},
                    }
                else:
                    announced_approval = False
                    if snap["progress"] and snap["progress"] != last_progress:
                        last_progress = snap["progress"]
                        last_activity = now_m
                        if on_progress is not None:
                            on_progress(last_progress)

                # Stream assistant reply text incrementally when available.
                a_txt = snap["assistant_text"]
                a_id = snap["assistant_msg_id"]
                if a_txt:
                    if a_id and last_msg_id and a_id != last_msg_id:
                        emitted_len = 0
                        if on_tool_reset is not None:
                            on_tool_reset()
                    if a_id:
                        last_msg_id = a_id
                    if len(a_txt) > emitted_len:
                        chunk = a_txt[emitted_len:]
                        emitted_len = len(a_txt)
                        last_activity = now_m
                        if on_delta is not None:
                            on_delta(chunk)

                if snap["status"] in _T3_CANCELLED_STATUSES:
                    return {
                        "answer": "",
                        "silent": True,
                        "tools": seen_tools,
                        "files": seen_files,
                        "session_id": "",
                        "t3_thread_id": tid,
                        "t3_link": link,
                        "backend": "t3",
                        "cancelled_in_t3": True,
                        "state_hint": {"status": "paused"},
                    }

                if snap["status"] == "failed":
                    err_msg = snap["error"] or "T3 Code task failed"
                    raise RuntimeError(f"Voice harness failed in T3 Code: {err_msg}")

                if snap["run_settled"]:
                    raw_ans = snap["assistant_text"].strip()
                    clean_ans, state_hint = memory_extract_state_tag(raw_ans)
                    is_silent = _is_silent_reply(clean_ans) or not clean_ans
                    return {
                        "answer": "" if is_silent else clean_ans,
                        "silent": is_silent,
                        "tools": seen_tools,
                        "files": seen_files,
                        "session_id": "",
                        "t3_thread_id": tid,
                        "t3_link": link,
                        "backend": "t3",
                        "state_hint": state_hint,
                    }

            time.sleep(0.35)
    finally:
        if sess_id:
            _t3_revoke_session(t3_cmd, sess_id)


def cmd_t3(cfg, argv):
    """fogg t3 status [--json] | connect [--project PATH|ID] [--title TITLE] [--provider P] [--model M] [--open-on-start] [--no-fallback] | disconnect | open [ID]"""
    import json
    what = argv[0].lower() if argv else "status"
    rest = argv[1:]

    if what in ("status", "show"):
        as_json = "--json" in rest
        st = t3_connection_status(cfg, check_live=True)
        if as_json:
            print(json.dumps(st, indent=2, ensure_ascii=False))
            return 0
        state_lbl = "connected" if st["connected"] else "not connected (using local harness)"
        print(f"T3 Code tasks: {state_lbl}")
        if st["cli_installed"]:
            srv = "running" if st["running"] else "not running"
            print(f"CLI: {st['cli_path']} ({srv})")
        else:
            print(f"CLI: not installed (install via: {st['install_hint']})")
        if st["connected"]:
            print(f"Project: {st['project_title']} ({st['project'] or st['effective_project']})")
            if st["provider"] or st["model"]:
                print(f"Model: {st['provider'] or 'default'}/{st['model'] or 'default'}")
            else:
                print("Model: T3 Code project/server default")
            print(f"Open on start: {'yes' if st['open_on_start'] else 'no'}  |  Local fallback: {'yes' if st['fallback_to_local'] else 'no'}")
        else:
            print("Connect with: fogg t3 connect")
        return 0

    if what == "connect":
        project = ""
        title = ""
        provider = None
        model = None
        open_on_start = None
        fallback_to_local = None
        it = iter(rest)
        for a in it:
            if a in ("--project", "-p"):
                project = next(it, "")
            elif a.startswith("--project="):
                project = a.split("=", 1)[1]
            elif a in ("--title", "-t"):
                title = next(it, "")
            elif a.startswith("--title="):
                title = a.split("=", 1)[1]
            elif a == "--provider":
                provider = next(it, "")
            elif a.startswith("--provider="):
                provider = a.split("=", 1)[1]
            elif a == "--model":
                model = next(it, "")
            elif a.startswith("--model="):
                model = a.split("=", 1)[1]
            elif a == "--open-on-start":
                open_on_start = True
            elif a == "--no-open-on-start":
                open_on_start = False
            elif a == "--no-fallback":
                fallback_to_local = False
            elif a == "--fallback":
                fallback_to_local = True
            elif not a.startswith("-") and not project:
                project = a
        res = t3_connect(
            cfg,
            project=project,
            title=title,
            provider=provider,
            model=model,
            open_on_start=open_on_start,
            fallback_to_local=fallback_to_local,
        )
        created_note = " (created in T3 Code)" if res.get("created_project") else ""
        print(f"Connected Fogg to T3 Code · project {res['project_title']} ({res['project']}){created_note}")
        print("Voice tasks will now run as live threads in T3 Code where you can watch and steer them.")
        print("Run `fogg t3 open` to jump into T3 Code, or `fogg t3 disconnect` to return to the local harness.")
        return 0

    if what in ("disconnect", "unlink", "off"):
        t3_disconnect(cfg)
        print("Disconnected Fogg from T3 Code. Voice tasks will run via the local harness.")
        return 0

    if what == "open":
        target = " ".join(rest).strip()
        tid = ""
        link = ""
        if target:
            for item in tasks_list():
                hay = " ".join(str(item.get(k) or "") for k in ("id", "label", "task", "t3_thread_id")).lower()
                if str(item.get("id") or "").lower().startswith(target.lower()) or target.lower() in hay:
                    tid = str(item.get("t3_thread_id") or "")
                    link = str(item.get("t3_link") or "")
                    break
            if not tid:
                tid = target
        else:
            items = tasks_list()
            for item in reversed(items):
                if item.get("t3_thread_id") or item.get("t3_link"):
                    tid = str(item.get("t3_thread_id") or "")
                    link = str(item.get("t3_link") or "")
                    break
            if not tid:
                saved = _harness_load_session(cfg)
                tid = str(saved.get("t3_thread_id") or "")
                link = str(saved.get("t3_link") or "")
        res = t3_open(cfg, thread_id=tid, link=link)
        print(f"Opened T3 Code ({res.get('project') or res.get('link') or 'app'}).")
        return 0

    print("Usage: fogg t3 status [--json] | connect [--project PATH|ID] [--title TITLE] [--provider P] [--model M] [--open-on-start] [--no-fallback] | disconnect | open [ID]", file=sys.stderr)
    return 1
