# ------------------------------------------------------------ bug reports --

BUG_REPORT_REPO_URL = "https://github.com/easternvikings/fogg"
BUG_REPORT_MAX_BODY_CHARS = 4800
BUG_REPORT_MAX_PREVIEW_CHARS = 18000


def _bound_bug_report_body(body, max_chars=BUG_REPORT_MAX_BODY_CHARS):
    """Cap rendered bug report markdown once so preview and outbound payload match exactly."""
    text = str(body or "")
    limit = max(256, int(max_chars))
    if len(text) <= limit:
        return text
    suffix = "\n\n*(truncated)*\n"
    return text[: max(0, limit - len(suffix))].rstrip() + suffix


def bug_reports_path():
    return os.path.join(STATE_DIR, "bugs.jsonl")


def last_bug_path():
    return os.path.join(STATE_DIR, "last_bug.json")


def _harden_bug_report_storage():
    """Ensure STATE_DIR and both existing/new bug report files are owner-only (0700/0600)."""
    _harden_private_path(STATE_DIR, is_dir=True)
    _harden_private_path(bug_reports_path(), is_dir=False)
    _harden_private_path(last_bug_path(), is_dir=False)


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
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        _harden_bug_report_storage()
        _append_jsonl(bug_reports_path(), report, mode=0o600)
        _write_json_atomic(last_bug_path(), report, mode=0o600, indent=2)
    except OSError:
        pass
    return report


def load_bug_reports(limit=20):
    """Return recent saved bug reports, newest first."""
    import json
    _harden_bug_report_storage()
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
    _harden_bug_report_storage()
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


def format_bug_report_markdown(report=None, *, notes="", summary_override="", include_diagnostics=False):
    """Build a clean, redacted Markdown bug report for GitHub, clipboard, or T3 Code.

    Sensitive diagnostic fields (saved spoken input, focused window title/class,
    full traceback, and recent Fogg event errors) are omitted by default and only
    included when `include_diagnostics=True` is explicitly requested.
    """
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
        if include_diagnostics and rep.get("heard"):
            details.append(f"- **Spoken input:** `{rep['heard']}`")
        if rep.get("error_type") or rep.get("error"):
            err_line = rep.get("error") or rep.get("error_type")
            details.append(f"- **Error:** `{err_line}`")
        if details:
            parts.append("### Details\n" + "\n".join(details))
        ctx = rep.get("context") if isinstance(rep.get("context"), dict) else {}
        env_lines = []
        if ctx.get("provider") or ctx.get("model"):
            env_lines.append(f"- **Model:** `{ctx.get('provider', '')}` / `{ctx.get('model', '')}`")
        if ctx.get("commit"):
            env_lines.append(f"- **Fogg commit:** `{ctx['commit']}`")
        if ctx.get("python"):
            env_lines.append(f"- **Python:** `{ctx['python']}`")
        if include_diagnostics:
            win = rep.get("window") if isinstance(rep.get("window"), dict) else {}
            if win.get("class") or win.get("title"):
                env_lines.append(f"- **Focused window:** `{win.get('class', '')}` | `{win.get('title', '')}`")
        if env_lines:
            parts.append("### Environment\n" + "\n".join(env_lines))
    if include_diagnostics and rep:
        tb = str(rep.get("traceback") or "").strip()
        if tb:
            parts.append(f"### Traceback\n```text\n{tb}\n```")
        ctx = rep.get("context") if isinstance(rep.get("context"), dict) else {}
        rlogs = ctx.get("recent_logs") or []
        if rlogs:
            log_lines = [
                f"- `{r.get('time', '')}` routes={r.get('routes', [])}"
                + (f" error=`{r['error']}`" if r.get("error") else "")
                for r in rlogs if isinstance(r, dict)
            ]
            if log_lines:
                parts.append("### Recent Fogg events\n" + "\n".join(log_lines))
    elif rep:
        omitted = []
        if rep.get("heard"):
            omitted.append("spoken input")
        win = rep.get("window") if isinstance(rep.get("window"), dict) else {}
        if win.get("class") or win.get("title"):
            omitted.append("focused window")
        if str(rep.get("traceback") or "").strip():
            omitted.append("traceback")
        ctx = rep.get("context") if isinstance(rep.get("context"), dict) else {}
        if ctx.get("recent_logs"):
            omitted.append("recent events")
        if omitted:
            parts.append(
                f"*(Omitted sensitive fields by default: {', '.join(omitted)}. "
                "Pass `--include-diagnostics` to attach them.)*"
            )
    return _bound_bug_report_body("\n\n".join(parts).strip() + "\n")


def build_github_issue_url(report=None, *, notes="", summary_override="", include_diagnostics=False,
                           repo_url=None, body_override=None):
    """Build a browser-safe pre-filled GitHub new-issue URL for a bug report."""
    import urllib.parse
    rep = report if isinstance(report, dict) else {}
    base = (repo_url or _bug_repo_url()).rstrip("/")
    title = _redact_log_text(str(summary_override or rep.get("summary") or "Bug report from Fogg").strip())[:120]
    if body_override is not None:
        body = _bound_bug_report_body(body_override)
    else:
        body = format_bug_report_markdown(
            rep, notes=notes, summary_override=summary_override, include_diagnostics=include_diagnostics,
        )
    qs = urllib.parse.urlencode({"title": title, "body": body})
    return f"{base}/issues/new?{qs}"


def submit_bug_to_t3(cfg, report=None, *, notes="", summary_override="", include_diagnostics=False,
                     body_override=None):
    """Send a captured (or manual) bug report directly to T3 Code via evolve_enqueue."""
    rep = report if isinstance(report, dict) else {}
    if body_override is not None:
        md = _bound_bug_report_body(body_override)
    else:
        md = format_bug_report_markdown(
            rep, notes=notes, summary_override=summary_override, include_diagnostics=include_diagnostics,
        )
    summary = _redact_log_text(str(summary_override or rep.get("summary") or "Investigate Fogg bug").strip())[:120]
    short = summary.replace("Crash: ", "").replace("Timeout: ", "").replace("Error: ", "").strip()[:42]
    req = (
        f"Investigate and fix this Fogg bug report, add a regression test, and verify the fix:\n\n{md}"
    )
    pfile = evolve_enqueue(
        cfg,
        request=req,
        heard=summary,
        window={},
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


def _bug_report_destination_info(act, *, repo_url=None):
    """Return human-readable (label, destination_detail) for a bug report target."""
    if act == "t3":
        return ("T3 Code", "Local T3 Code self-improve queue")
    base = (repo_url or _bug_repo_url()).rstrip("/")
    return ("GitHub", f"{base}/issues/new")


def _confirm_bug_report_send(destination, destination_detail, report_md, *, reason="",
                             input_fn=None, output_fn=None):
    """Show the exact bug report and destination locally and require explicit approval.

    Fails closed (returns False) if denied, closed, timed out, or no interactive
    terminal or approval dialog is available.
    """
    preview = (
        f"Destination: {destination} ({destination_detail})\n"
        + (f"Note: {reason}\n" if reason else "")
        + "\n"
        + report_md.strip()
    )
    if input_fn is not None or (
        sys.stdin is not None and sys.stdout is not None
        and sys.stdin.isatty() and sys.stdout.isatty()
    ):
        emit = output_fn or print
        emit("")
        emit(preview)
        emit("")
        prompt_fn = input_fn or input
        try:
            ans = str(prompt_fn(f"Send this report to {destination}? [y/N]: ") or "").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        return ans in ("y", "yes")

    approval_avail = globals().get("_harness_can_prompt_gui")
    prompt_ui = globals().get("_harness_prompt_approval")
    if callable(approval_avail) and callable(prompt_ui) and approval_avail():
        if len(preview) > BUG_REPORT_MAX_PREVIEW_CHARS:
            return False
        desc = f"Send bug report to {destination} ({destination_detail})"
        if reason:
            desc = f"{reason} {desc}"
        payload = {
            "tool_name": f"Send Bug Report ({destination})",
            "description": desc,
            "command": destination_detail,
            "detail": preview,
            "path": "",
            "cwd": "",
            "heard": "",
            "destructive": False,
            "allow_task_option": False,
            "timeout_s": 120,
        }
        res = prompt_ui(payload)
        return isinstance(res, dict) and str(res.get("decision") or "").strip().lower() == "allow"

    return False


def bug_report_run(cfg, op="", notes="", target="", bug_id="", dry=False, *,
                   include_diagnostics=False, confirm_fn=None):
    """Voice & CLI handler for bug reporting via GitHub, T3 Code, or clipboard.

    Shows the exact report and destination locally for confirmation before
    sending externally, omits sensitive diagnostics by default, and asks again
    separately before changing destinations on error.
    """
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
    inc_diag = bool(include_diagnostics)
    confirmer = confirm_fn if callable(confirm_fn) else _confirm_bug_report_send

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
        md = format_bug_report_markdown(rep, notes=clean_notes, include_diagnostics=inc_diag)
        if not dry:
            write_clipboard(md)
            if rep and rep.get("id"):
                mark_bug_reported(rep["id"], via="clipboard")
        return _ans("Would copy the bug report." if dry else "Copied the bug report to your clipboard.",
                    bug_report_id=(rep or {}).get("id", ""), bug_report_action="copy")

    # Default destination: route to T3 Code in dev mode ([self_improve] enabled = true)
    # when a bug/note exists, otherwise prepare a GitHub issue. Every external
    # destination requires local preview + explicit approval first.
    auto_target = False
    if act == "open":
        if self_improve_enabled(cfg) and (rep or clean_notes):
            act = "t3"
            auto_target = True
        else:
            act = "github"

    fallback_reason = ""
    if act == "t3":
        if not rep and not clean_notes:
            return _ans("No recent bug recorded. Say what went wrong or run 'fogg bug github'.")
        summary_ov = "" if rep else clean_notes[:90]
        md = format_bug_report_markdown(
            rep, notes=clean_notes, summary_override=summary_ov, include_diagnostics=inc_diag,
        )
        if dry:
            return _ans(f"Would send bug report to T3 Code: {(rep or {}).get('summary') or clean_notes}",
                        bug_report_id=(rep or {}).get("id", ""), bug_report_action="t3")
        dest_label, dest_detail = _bug_report_destination_info("t3")
        if not confirmer(dest_label, dest_detail, md, reason=""):
            return _ans(
                "Cancelled sending bug report to T3 Code. Preview locally with 'fogg bug show'.",
                bug_report_id=(rep or {}).get("id", ""), bug_report_action="cancelled",
            )
        try:
            submit_bug_to_t3(
                cfg, rep, notes=clean_notes, summary_override=summary_ov,
                include_diagnostics=inc_diag, body_override=md,
            )
            return _ans("Sent the bug report to T3 Code to investigate and fix.",
                        bug_report_id=(rep or {}).get("id", ""), bug_report_action="t3")
        except (Problem, OSError) as exc:
            if not auto_target:
                raise
            # Never switch destinations silently: require separate approval for GitHub.
            fallback_reason = f"Sending to T3 Code failed ({exc}). Switching destination to GitHub requires separate approval."
            act = "github"

    summary_ov = "" if rep else (clean_notes[:90] or "Bug report")
    md = format_bug_report_markdown(
        rep, notes=clean_notes, summary_override=summary_ov, include_diagnostics=inc_diag,
    )
    url = build_github_issue_url(
        rep, notes=clean_notes, summary_override=summary_ov,
        include_diagnostics=inc_diag, body_override=md,
    )
    if dry:
        return _ans(f"Would open GitHub issue: {url[:80]}",
                    bug_report_id=(rep or {}).get("id", ""), bug_report_action="github")
    dest_label, dest_detail = _bug_report_destination_info("github")
    if not confirmer(dest_label, dest_detail, md, reason=fallback_reason):
        return _ans(
            "Cancelled opening GitHub issue. Preview locally with 'fogg bug show'.",
            bug_report_id=(rep or {}).get("id", ""), bug_report_action="cancelled",
        )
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
    include_diagnostics = False
    i = 0
    while i < len(rest):
        tok = str(rest[i])
        if tok in ("--include-diagnostics", "--diagnostics"):
            include_diagnostics = True
            i += 1
            continue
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
    return bid, " ".join(notes_parts).strip(), include_diagnostics


def cmd_bug(argv):
    """fogg bug [open [--bug ID] [--include-diagnostics] | list [N] | show [ID] [--include-diagnostics] | copy [ID] [--include-diagnostics] | t3 [ID] | github [ID] | clear]"""
    usage = "Usage: fogg bug [open [--bug ID] [--include-diagnostics] | list [N] | show [ID] [--include-diagnostics] | copy [ID] [--include-diagnostics] | t3 [ID] | github [ID] | clear]"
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
        bid, _, inc_diag = _parse_bug_cli_args(rest)
        if not bid and rest and not str(rest[0]).startswith("-"):
            bid = rest[0]
        rep = find_bug_report(bid)
        if not rep:
            print("No saved bug reports.")
            return 0
        print(format_bug_report_markdown(rep, include_diagnostics=inc_diag))
        return 0
    if what in ("open", "submit", "report", "copy", "t3", "github", "clear", "status"):
        bid, notes, inc_diag = _parse_bug_cli_args(rest)
        try:
            res = bug_report_run(cfg, op=what, bug_id=bid, notes=notes, include_diagnostics=inc_diag)
        except Problem as e:
            print(e, file=sys.stderr)
            overlay("error", text=str(e), hold=2600)
            return 1
        msg = res.get("answer") or res.get("label") or ""
        if msg:
            print(msg)
        if what in ("open", "submit", "report", "github", "t3"):
            act = res.get("bug_report_action")
            if act == "cancelled":
                return 0
            toast = "Sent to T3 Code" if act == "t3" else (msg or "Opened GitHub issue")
            overlay("done", text=toast, hold=1800)
        return 0
    print(usage, file=sys.stderr)
    return 1
