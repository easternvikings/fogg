# ------------------------------------------------------ shared skill helpers --

def _ans(text, **extra):
    return {"kind": "answer", "label": text, "answer": text, **extra}


def _act(label, **extra):
    return {"kind": "action", "label": label, **extra}


def _cfg_enabled(cfg, section, default=True):
    return bool((cfg.get(section, {}) if isinstance(cfg, dict) else {}).get("enabled", default))


def _run_checked(argv, err, *, timeout=4, require_bin=None):
    import shutil, subprocess
    if require_bin and not shutil.which(require_bin):
        raise Problem(f"{require_bin} not found")
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise Problem((r.stderr or "").strip() or err)
    return r


def _run_claude_stream(argv, *, cwd, log_name, timeout_s, stop=None, timeout_label, on_event,
                       env=None, idle_timeout_s=None, idle_timeout_msg=None, on_wait=None,
                       stdin_messages=None, on_control_request=None):
    """Run a Claude stream-json subprocess, yielding events to `on_event`.
    When `stdin_messages` or `on_control_request` is provided, keeps stdin open
    for bidirectional stream-json messages (such as `control_response`)."""
    import json
    import subprocess
    os.makedirs(STATE_DIR, exist_ok=True)
    log_path = os.path.join(STATE_DIR, log_name)
    log_file = open(log_path, "ab")
    use_stdin = stdin_messages is not None or on_control_request is not None
    try:
        proc = subprocess.Popen(argv, cwd=cwd,
                                stdin=subprocess.PIPE if use_stdin else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=log_file, start_new_session=True,
                                env=env)
    except OSError:
        log_file.close()
        raise

    def _send_json(obj):
        if not proc.stdin:
            return False
        try:
            proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            proc.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    try:
        if stdin_messages:
            for msg in stdin_messages:
                _send_json(msg)
        for ev in _iter_stream_json(proc, timeout_s, stop=stop,
                                    timeout_msg=f"{timeout_label} timed out after {int(timeout_s)} s",
                                    idle_timeout=idle_timeout_s, idle_timeout_msg=idle_timeout_msg,
                                    on_wait=on_wait):
            if ev.get("type") == "control_request" and on_control_request is not None:
                on_control_request(ev, _send_json)
                continue
            res = on_event(ev)
            if res is not None:
                if proc.stdin:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                return res
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        rc = proc.wait(timeout=3)
        if rc != 0:
            raise RuntimeError(_tail_last_line(log_path, default=f"exit code {rc}"))
        return None
    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        _kill_pg(proc, wait=True, sigterm_timeout=2)
        if proc.stdout:
            try:
                proc.stdout.close()
            except OSError:
                pass
        if not log_file.closed:
            log_file.close()


def _bg_load(path_str, *, expire_field=None, grace_s=5):
    now_t = time.time()
    data = _read_json(path_str, default=[])
    if not isinstance(data, list):
        return []
    alive = []
    for item in data:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        pid = int(item.get("pid") or 0)
        if pid and not _pid_alive(pid):
            continue
        if expire_field and float(item.get(expire_field) or 0) <= now_t - grace_s:
            continue
        alive.append(item)
    return alive


def _bg_find(lock_name, path_str, item_id):
    with locked(lock_name):
        items = _read_json(path_str, default=[])
        return next((x for x in (items if isinstance(items, list) else [])
                     if isinstance(x, dict) and x.get("id") == item_id), None)


def _bg_remove(lock_name, path_str, item_id):
    with locked(lock_name):
        items = _read_json(path_str, default=[])
        items = [x for x in (items if isinstance(items, list) else [])
                 if not (isinstance(x, dict) and x.get("id") == item_id)]
        _write_json_atomic(path_str, items, indent=2)


def _bg_spawn(lock_name, path_str, load_fn, entry, subcmd, log_name):
    with locked(lock_name):
        items = load_fn()
        items.append(entry)
        _write_json_atomic(path_str, items, indent=2)
    proc = spawn([sys.executable, os.path.realpath(__file__), subcmd, entry["id"]], log_name=log_name)
    with locked(lock_name):
        items = load_fn()
        for item in items:
            if item.get("id") == entry["id"]:
                item["pid"] = proc.pid
        _write_json_atomic(path_str, items, indent=2)


def _bg_cancel(lock_name, path_str, load_fn, match_fn, dry=False):
    import signal
    with locked(lock_name):
        items = load_fn()
        kept, stopped = [], []
        for item in items:
            (stopped if match_fn(item) else kept).append(item)
        if not dry:
            for item in stopped:
                pid = int(item.get("pid") or 0)
                if pid and _pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
            _write_json_atomic(path_str, kept, indent=2)
    return stopped


# ------------------------------------------------------------------ vision --

VISION_PROMPT = """You are Fogg, the voice assistant on the user's Linux desktop. \
You just took a screenshot of what is on the user's screen so you can see what they are looking at.

Rules:
- Answer directly from what you see in the image. Ignore Fogg's own small spark/caption overlay near the bottom edge.
- Your reply will be spoken aloud and shown above a compact on-screen spark. Use plain, neutral spoken words: \
no markdown, no bold/italics, no bullet lists, no code blocks, no backticks, and no "As an AI".
- Keep answers maximally efficient, short, concise, neutral, and to the point (usually 1 short sentence, at most 2 \
when strictly necessary). State only what was asked — no extra description of obvious UI chrome, no filler, no \
parenthetical asides, and no unsolicited follow-up offers.
- If text or details in the screenshot are too small or cut off to read reliably, say so briefly instead of guessing."""

VISION_DRAFT_PROMPT = """You are Fogg, drafting or extracting text from the user's screen capture \
so it can be copied to their clipboard or typed directly into the focused window.

Rules:
- Output ONLY the final ready-to-paste/type text — no preamble, no explanation, no surrounding quotes, \
and no markdown code fences unless the user explicitly asked for markdown.
- Match the tone and context of what is shown on screen and what the user asked for.
- Ignore Fogg's own small spark/caption overlay near the bottom edge."""


def vision_enabled(cfg):
    return _cfg_enabled(cfg, "vision", True)


def _normalize_vision_scope(scope, default="window"):
    s = str(scope or "").strip().lower()
    if not s or s == "auto":
        s = str(default or "window").strip().lower()
    for canon, aliases in (("window", ("window", "focused", "active", "app")),
                           ("screen", ("screen", "monitor", "output", "fullscreen", "full")),
                           ("all", ("all", "desktop", "monitors", "everything"))):
        if s in aliases:
            return canon
    return default if default in ("window", "screen", "all") else "window"


def vision_settings(cfg):
    v = cfg.get("vision", {}) if isinstance(cfg, dict) else {}
    raw_prov = str(v.get("provider") or "").strip().lower()
    prov = normalize_provider(raw_prov, default=provider_of(cfg)) if raw_prov else provider_of(cfg)
    default_model = provider_default_model(cfg, prov)
    fmt = "png" if str(v.get("format") or "jpeg").strip().lower() == "png" else "jpeg"
    model = clean_model_name(v.get("model")) or default_model
    if prov == "claude":
        model = _providers().normalize_claude_model(model, default=default_model)
    return {
        "enabled": bool(v.get("enabled", True)), "provider": prov,
        "model": model,
        "effort": str(v.get("effort") or "low").strip(),
        "timeout_s": max(5.0, float(v.get("timeout_s", 25))),
        "default_scope": _normalize_vision_scope(v.get("default_scope"), "window"),
        "format": fmt, "quality": max(1, min(100, int(v.get("quality", 80)))),
        "max_dim": max(0, min(4096, int(v.get("max_dim", 1568)))),
        "include_cursor": bool(v.get("include_cursor", False)),
    }


def _vision_status_label(scope):
    return {"window": "Looking at window…", "all": "Looking at screens…"}.get(scope, "Looking at screen…")


def _hypr_active_window():
    return _hypr_json("activewindow", {})


def _hypr_monitors():
    return [m for m in _hypr_json("monitors", []) if isinstance(m, dict)]


def _monitor_logical_rect(mon):
    """Return (x, y, logical_w, logical_h, scale) for a Hyprland monitor dict."""
    try:
        scale = float(mon.get("scale") or 1.0)
        scale = scale if scale > 0 else 1.0
    except (TypeError, ValueError):
        scale = 1.0
    try:
        pw, ph = int(mon.get("width") or 0), int(mon.get("height") or 0)
        mx, my, transform = int(mon.get("x") or 0), int(mon.get("y") or 0), int(mon.get("transform") or 0)
    except (TypeError, ValueError):
        return (0, 0, 0, 0, scale)
    if transform % 2 == 1:
        pw, ph = ph, pw
    return (mx, my, max(0, int(round(pw / scale))), max(0, int(round(ph / scale))), scale)


def _clamp_rect_to_monitors(x, y, w, h, monitors, monitor_id=None):
    """Clamp a logical window rectangle to visible monitor bounds. Returns (x, y, w, h, scale) or None."""
    if w <= 4 or h <= 4:
        return None
    rects = [(m, r) for m in (monitors or ()) if (r := _monitor_logical_rect(m))[2] > 0 and r[3] > 0]
    if not rects:
        return (int(x), int(y), int(w), int(h), 1.0)

    def _clip(r):
        x1, y1 = max(x, r[0]), max(y, r[1])
        iw, ih = min(x + w, r[0] + r[2]) - x1, min(y + h, r[1] + r[3]) - y1
        return (int(x1), int(y1), int(iw), int(ih), r[4]) if iw > 4 and ih > 4 else None

    if monitor_id is not None:
        for m, r in rects:
            if m.get("id") == monitor_id and (hit := _clip(r)):
                return hit
    cands = [hit for _, r in rects if (hit := _clip(r))]
    return max(cands, key=lambda c: c[2] * c[3]) if cands else None


def _vision_scale_factor(logical_long, native_scale, max_dim):
    if max_dim <= 0 or logical_long <= 0:
        return None
    ns = native_scale if native_scale and native_scale > 0 else 1.0
    return None if logical_long * ns <= max_dim else max(0.2, round(max_dim / float(logical_long), 3))


def _grim_argv(vs, geom="", output="", scale=None, dest="-"):
    argv = ["grim"] + (["-c"] if vs["include_cursor"] else [])
    argv += ["-t", "jpeg", "-q", str(vs["quality"])] if vs["format"] == "jpeg" else ["-t", "png"]
    if scale is not None and (s_txt := f"{scale:.3f}".rstrip("0").rstrip(".")):
        argv += ["-s", s_txt]
    if geom:
        argv += ["-g", geom]
    elif output:
        argv += ["-o", output]
    return argv + [dest]


def capture_screen(cfg, scope="auto", window=None, out_path=None):
    """Capture the focused Hyprland window, focused monitor, or all outputs with `grim`."""
    import shutil, subprocess
    if not shutil.which("grim"):
        raise Problem("grim is not installed (needed for screen vision)")
    vs, t0 = vision_settings(cfg), time.monotonic()
    want = _normalize_vision_scope(scope, vs["default_scope"])
    active, monitors = _hypr_active_window(), _hypr_monitors()
    focused_mon = next((m for m in monitors if m.get("focused")), monitors[0] if monitors else None)

    attempts = []
    if want == "window":
        at, sz = active.get("at"), active.get("size")
        if isinstance(at, (list, tuple)) and len(at) == 2 and isinstance(sz, (list, tuple)) and len(sz) == 2:
            try:
                clamped = _clamp_rect_to_monitors(int(at[0]), int(at[1]), int(sz[0]), int(sz[1]),
                                                  monitors, active.get("monitor"))
            except (TypeError, ValueError):
                clamped = None
            if clamped:
                cx, cy, cw, ch, mscale = clamped
                attempts.append(("window", f"{cx},{cy} {cw}x{ch}", "",
                                 _vision_scale_factor(max(cw, ch), mscale, vs["max_dim"])))
    if want in ("window", "screen") and focused_mon and focused_mon.get("name"):
        _, _, lw, lh, mscale = _monitor_logical_rect(focused_mon)
        attempts.append(("screen", "", str(focused_mon["name"]),
                         _vision_scale_factor(max(lw, lh), mscale, vs["max_dim"])))
    if want == "all" or not attempts:
        rects = [r for r in (_monitor_logical_rect(m) for m in monitors) if r[2] > 0 and r[3] > 0]
        max_long = max(max(r[0] + r[2] for r in rects) - min(r[0] for r in rects),
                       max(r[1] + r[3] for r in rects) - min(r[1] for r in rects)) if rects else 0
        scale = _vision_scale_factor(max_long, max((r[4] for r in rects), default=1.0), vs["max_dim"])
        attempts.append(("all", "", "", scale))

    dest = os.path.expanduser(out_path) if out_path else "-"
    if out_path and os.path.dirname(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)

    last_err = ""
    media_type = "image/jpeg" if vs["format"] == "jpeg" else "image/png"
    for eff_scope, geom, output, scale in attempts:
        try:
            r = subprocess.run(_grim_argv(vs, geom=geom, output=output, scale=scale, dest=dest),
                               capture_output=True, timeout=10)
        except subprocess.TimeoutExpired:
            last_err = "grim timed out"
            continue
        except OSError as e:
            raise Problem(f"Could not run grim: {e}") from None
        if r.returncode != 0:
            last_err = (r.stderr or b"").decode("utf-8", errors="replace").strip() or f"grim exited {r.returncode}"
            continue
        if out_path:
            try:
                with open(dest, "rb") as f:
                    raw = f.read()
            except OSError as e:
                raise Problem(f"Could not read captured image: {e}") from None
        else:
            raw = r.stdout
        if not raw:
            last_err = "grim returned empty image"
            continue
        return {
            "data": raw, "media_type": media_type, "format": vs["format"], "scope": eff_scope,
            "window": {k: active.get(k) or (window or {}).get(k, "") for k in ("class", "title", "address")},
            "output": output or (focused_mon.get("name", "") if focused_mon else ""),
            "geometry": geom, "bytes": len(raw), "capture_ms": int((time.monotonic() - t0) * 1000),
            "path": dest if out_path else "",
        }
    raise Problem(f"Could not capture screen: {last_err or 'grim failed'}")


def _vision_ask(cfg, capture, system_prompt, heard, question_text, field_label, default_q,
                *, window=None, history="", stop=None, on_delta=None, max_tokens=500, err_verb="analyze"):
    vs = vision_settings(cfg)
    earlier = f"Earlier conversation:\n{history}\n\n" if history else ""
    q = (question_text or heard or default_q).strip()
    scope_desc = {"window": "focused window", "screen": "focused monitor", "all": "all monitors"}.get(
        capture.get("scope", "window"), capture.get("scope", "screen"))
    user_prompt = (f"{earlier}Now: {time.strftime('%A %d %B %Y, %H:%M')}\n"
                   f"Focused window: {_window_label(window or capture.get('window'))}\n"
                   f"Captured image: {scope_desc}\nUser said: {heard or q}\n{field_label}: {q}")
    images = [{"media_type": capture.get("media_type") or "image/jpeg", "data": capture["data"]}]
    try:
        return ask_text(cfg, system_prompt, user_prompt, stop=stop, on_delta=on_delta,
                        max_tokens=max_tokens, timeout_s=vs["timeout_s"], images=images,
                        provider=vs["provider"], model=vs["model"], effort=vs["effort"])
    except TalkedOn:
        raise
    except Exception as e:
        raise Problem(f"Could not {err_verb} screen: {e}") from None


def ask_vision(cfg, capture, heard, question_text="", window=None, history="", stop=None, on_delta=None):
    """Send a captured screenshot and question to the vision-capable model."""
    parts = [VISION_PROMPT]
    _append_core_behavior(parts)
    _append_learned_rules(cfg, parts)
    reply, facts = _vision_ask(cfg, capture, "\n\n".join(parts), heard, question_text, "Question",
                               "Describe what is shown on screen.", window=window, history=history,
                               stop=stop, on_delta=on_delta, max_tokens=500, err_verb="analyze")
    return _clean_spoken_text(reply) or "I saw the screen, but couldn't form an answer.", facts


def draft_from_vision(cfg, capture, heard, question_text="", window=None, history="", stop=None):
    """Capture-driven text drafting/extraction for clipboard copy or typing."""
    reply, facts = _vision_ask(cfg, capture, VISION_DRAFT_PROMPT, heard, question_text, "Task",
                               "Extract or draft the requested text from this screen.", window=window,
                               history=history, stop=stop, max_tokens=1200, err_verb="draft from")
    draft = _strip_code_fence(reply)
    if not draft:
        raise Problem("Model returned empty draft")
    return draft, facts


def cmd_vision(cfg, argv):
    """fogg vision status | capture [--scope window|screen|all] [--out PATH] | ask [--scope ...] [--copy|--type] [-n] QUESTION..."""
    import shutil
    what, rest = (argv[0], argv[1:]) if argv else ("status", [])
    if what in ("-h", "--help", "help"):
        print("Usage: fogg vision status | capture [--scope window|screen|all] [--out PATH] | ask [--scope ...] [--copy|--type] [-n] QUESTION...")
        return 0
    vs = vision_settings(cfg)
    if what == "status":
        print(f"Screen vision: {'on' if vs['enabled'] else 'off'} (provider={vs['provider']}, model={vs['model'] or 'default'}, effort={vs['effort']})")
        print(f"Capture: grim ({shutil.which('grim') or 'not found'})  |  scope={vs['default_scope']}  |  format={vs['format']} q={vs['quality']}  |  max_dim={vs['max_dim']}px")
        return 0
    if what == "capture":
        scope, out_path, it = "auto", "", iter(rest)
        for a in it:
            if a in ("--scope", "-s"):
                scope = next(it, "auto")
            elif a in ("--out", "-o"):
                out_path = next(it, "")
            else:
                print(f"Unknown option: {a}", file=sys.stderr)
                return 1
        out_path = out_path or os.path.join(RUN, f"vision-capture.{'jpg' if vs['format'] == 'jpeg' else 'png'}")
        print(capture_screen(cfg, scope=scope, out_path=out_path)["path"])
        return 0
    if what == "ask":
        scope, out_mode, dry, words, it = "auto", "answer", False, [], iter(rest)
        for a in it:
            if not words and a in ("--scope", "-s"):
                scope = next(it, "auto")
            elif not words and a in ("--copy", "--type"):
                out_mode = a[2:]
            elif not words and a in ("-n", "--dry-run"):
                dry = True
            else:
                words.append(a)
        q = " ".join(words).strip()
        if not q:
            print("Usage: fogg vision ask [--scope window|screen|all] [--copy|--type] [-n] QUESTION...", file=sys.stderr)
            return 1
        eff_scope = _normalize_vision_scope(scope, vs["default_scope"])
        if dry:
            print(f"Would capture {eff_scope} ({vs['format']}, max_dim={vs['max_dim']}) and {out_mode} via {vs['provider']}/{vs['model']}: {q}")
            return 0
        cap = capture_screen(cfg, scope=eff_scope)
        if out_mode == "answer":
            print(ask_vision(cfg, cap, heard=q, question_text=q, window=cap.get("window"))[0])
        else:
            draft, _ = draft_from_vision(cfg, cap, heard=q, question_text=q, window=cap.get("window"))
            (write_clipboard if out_mode == "copy" else lambda t: type_text(cfg, t))(draft)
            print(draft)
        return 0
    print("Usage: fogg vision status|capture|ask", file=sys.stderr)
    return 1


# --------------------------------------------------------------- clipboard --

CLIPBOARD_ASK_PROMPT = """You are Fogg, the voice assistant on the user's Linux desktop. \
The user wants an answer about text from their clipboard or highlighted selection.

Rules:
- Your reply will be spoken aloud and shown above a compact on-screen spark. Use plain, neutral spoken words: \
no markdown, no bold/italics, no bullet lists, no code blocks, no backticks, and no "As an AI".
- Keep answers maximally efficient, short, concise, neutral, and to the point (usually 1 short sentence, at most 2 \
when strictly necessary). State only what was asked."""

CLIPBOARD_TRANSFORM_PROMPT = """You are Fogg, transforming or drafting text for the user's clipboard or cursor. \
Output ONLY the final ready-to-paste/type text — no preamble, no explanation, no surrounding quotes, and no \
markdown code fences unless the user explicitly asked for markdown."""


def clipboard_enabled(cfg):
    return _cfg_enabled(cfg, "clipboard", True)


def clipboard_settings(cfg):
    c = cfg.get("clipboard", {}) if isinstance(cfg, dict) else {}
    return {
        "enabled": bool(c.get("enabled", True)),
        "max_chars": max(500, min(200000, int(c.get("max_chars", 24000)))),
        "timeout_s": max(5.0, float(c.get("timeout_s", 20))),
    }


def _wl_paste(primary=False, timeout=2.0):
    import shutil, subprocess
    if not shutil.which("wl-paste"):
        raise Problem("wl-paste is not installed")
    base = ["wl-paste", "--no-newline"] + (["--primary"] if primary else [])
    for extra in (["--type", "text/plain"], []):
        try:
            r = subprocess.run(base + extra, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return ""
        except OSError as e:
            raise Problem(f"Could not run wl-paste: {e}") from None
        if r.returncode == 0:
            return (r.stdout or b"").decode("utf-8", errors="replace")
    return ""


def read_clipboard(source="auto", max_chars=24000, prefer_primary=False):
    """Read Wayland clipboard and/or primary selection. Returns (text, used_source)."""
    src = str(source or "auto").strip().lower()
    sel_aliases = ("selection", "primary", "selected", "highlighted")
    if src in sel_aliases:
        order = [("selection", True)]
    elif src in ("clipboard", "clip"):
        order = [("clipboard", False)]
    else:
        order = [("selection", True), ("clipboard", False)] if prefer_primary else [("clipboard", False), ("selection", True)]
    for label, is_primary in order:
        text = _wl_paste(primary=is_primary)
        if text.strip():
            return (text[:max_chars] + "\n…(truncated)" if max_chars > 0 and len(text) > max_chars else text), label
    raise Problem("Nothing is highlighted" if src in sel_aliases
                  else "Clipboard is empty" if src in ("clipboard", "clip")
                  else "Clipboard and selection are empty")


def write_clipboard(text):
    """Copy `text` to the Wayland clipboard without hanging on wl-copy's daemon."""
    import shutil, subprocess
    if not shutil.which("wl-copy"):
        raise Problem("wl-copy is not installed")
    try:
        r = subprocess.run(["wl-copy"], input=str(text).encode("utf-8"),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
    except subprocess.TimeoutExpired:
        raise Problem("wl-copy timed out") from None
    except OSError as e:
        raise Problem(f"Could not run wl-copy: {e}") from None
    if r.returncode != 0:
        raise Problem("Could not copy to clipboard")


def _strip_code_fence(text):
    import re
    s = (text or "").strip()
    m = re.match(r"^```[^\n]*\n(.*?)\n```$", s, flags=re.S)
    return m.group(1).strip() if m else s


_LAST_REPLY_SOURCES = (
    "last_reply", "last_answer", "reply", "answer", "fogg", "last",
    "transcription", "transcript", "subtitle", "subtitles", "caption", "bubble", "overlay",
)
_LAST_HEARD_SOURCES = (
    "last_heard", "heard", "my_transcription", "my_transcript",
    "user_transcript", "user_transcription", "user_said",
)


def last_reply_path():
    return os.path.join(STATE_DIR, "last_reply.json")


def extract_event_reply(event):
    """Extract what fogg replied/said from a single log event dict, or ''."""
    if not isinstance(event, dict):
        return ""
    did = event.get("did")
    if not isinstance(did, list):
        return ""
    parts = []
    for item in did:
        if not isinstance(item, dict):
            continue
        txt = ""
        if item.get("route") == "answer":
            args = item.get("args")
            if isinstance(args, dict):
                txt = str(args.get("text") or "").strip()
        if not txt and item.get("answer"):
            txt = str(item.get("answer") or "").strip()
        if txt:
            parts.append(txt)
    return "\n".join(parts).strip()


def record_last_reply(text, heard="", source=""):
    """Persist the latest verbatim reply fogg spoke or showed."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return
    try:
        _write_json_atomic(last_reply_path(), {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ts": time.time(),
            "text": cleaned,
            "heard": str(heard or "").strip(),
            "source": str(source or "").strip(),
        })
    except OSError:
        pass


def _tail_lines(path, max_lines, chunk_size=65536):
    """Read up to the last `max_lines` lines from `path` via reverse-seek from EOF."""
    n = int(max_lines or 0)
    if n <= 0:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            if pos <= 0:
                return []
            blocks = []
            nl_count = 0
            while pos > 0 and nl_count <= n:
                step = min(chunk_size, pos)
                pos -= step
                f.seek(pos)
                chunk = f.read(step)
                if not chunk:
                    break
                blocks.append(chunk)
                nl_count += chunk.count(b"\n")
    except OSError:
        return []
    buf = b"".join(reversed(blocks))
    if pos > 0:
        nl = buf.find(b"\n")
        if nl != -1:
            buf = buf[nl + 1:]
    if not buf:
        return []
    if buf.endswith(b"\n"):
        buf = buf[:-1]
    lines = buf.split(b"\n")
    if len(lines) > n:
        lines = lines[-n:]
    return [line.decode("utf-8", "replace") for line in lines]


def _recent_log_entries(limit, from_event, from_last_reply):
    """Tail recent JSONL log entries newest-first, deduplicated, with last_reply.json fallback."""
    import json
    n = max(1, int(limit or 1))
    entries = []
    raw_lines = _tail_lines(LOG, 400)
    for raw in reversed(raw_lines):
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        item = from_event(ev)
        if not item:
            continue
        if entries and entries[-1]["text"] == item["text"]:
            continue
        entries.append(item)
        if len(entries) >= n:
            break

    lr_path = last_reply_path()
    lr = _read_json(lr_path, default={})
    if isinstance(lr, dict):
        lr_item = from_last_reply(lr)
        if lr_item:
            try:
                lr_mtime = os.path.getmtime(lr_path)
            except OSError:
                lr_mtime = 0.0
            try:
                log_mtime = os.path.getmtime(LOG)
            except OSError:
                log_mtime = -1.0
            if not entries or (lr_item["text"] != entries[0]["text"] and lr_mtime > log_mtime):
                entries.insert(0, lr_item)
                entries = entries[:n]
    return entries


def recent_replies(limit=10):
    """Return fogg's recent replies newest-first as [{'text', 'heard', 'time'}]."""
    def _from_ev(ev):
        reply = extract_event_reply(ev)
        if not reply:
            return None
        return {
            "text": reply,
            "heard": str(ev.get("heard") or "").strip(),
            "time": str(ev.get("time") or ""),
        }

    def _from_lr(lr):
        txt = str(lr.get("text") or "").strip()
        if not txt:
            return None
        return {
            "text": txt,
            "heard": str(lr.get("heard") or "").strip(),
            "time": str(lr.get("time") or ""),
        }

    return _recent_log_entries(limit, _from_ev, _from_lr)


def conversation_history(limit=100):
    """Return recent spoken turns oldest-first as [{'time', 'heard', 'reply'}].
    `reply` is what fogg said, or a short note of the action it took."""
    import json
    raw_lines = _tail_lines(LOG, 2000)
    turns = []
    for raw in raw_lines:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        heard = " ".join(str(ev.get("heard") or "").split())
        if not heard or (heard.startswith("(") and heard.endswith(")")):
            continue
        did = ev.get("did") if isinstance(ev.get("did"), list) else []
        routes = [d for d in did if isinstance(d, dict) and d.get("route") != "ignore"]
        if did and not routes:
            continue
        reply = extract_event_reply(ev)
        if not reply:
            notes = []
            for d in routes:
                args = d.get("args") if isinstance(d.get("args"), dict) else {}
                if d.get("route") == "harness":
                    notes.append("Working on it…")
                    continue
                first = next((str(v) for v in args.values() if isinstance(v, (str, int, float)) and str(v).strip()), "")
                label = str(d.get("route") or "").replace("_", " ")
                notes.append(f"{label} · {first[:80]}" if first else label)
            err = ev.get("error")
            if isinstance(err, str) and err.strip():
                notes.append(f"Error: {err.strip()[:160]}")
            reply = "; ".join(n for n in notes if n) or "(no reply)"
        # A background task logs its result as a second entry for the same request.
        if turns and turns[-1]["heard"] == heard and turns[-1]["reply"] in ("Working on it…", "(no reply)"):
            turns.pop()
        try:
            model_ms = int(round(float(ev.get("model_ms") or 0)))
        except (TypeError, ValueError):
            model_ms = 0
        if model_ms < 0:
            model_ms = 0
        is_fp = bool(ev.get("fast_path") or ev.get("fast"))
        raw_via = str(ev.get("route_via") or "").strip().lower()
        route_via = raw_via or ("fast_path" if is_fp else ("llm" if model_ms > 0 else ""))
        try:
            sem_ms = max(0, int(round(float(ev.get("semantic_ms") or 0))))
        except (TypeError, ValueError):
            sem_ms = 0
        try:
            sem_score = max(0.0, float(ev.get("semantic_score") or 0.0))
        except (TypeError, ValueError):
            sem_score = 0.0
        turns.append({
            "time": str(ev.get("time") or ""),
            "heard": heard,
            "reply": reply.strip(),
            "fast_path": is_fp,
            "model_ms": model_ms,
            "route_via": route_via,
            "semantic_ms": sem_ms,
            "semantic_score": round(sem_score, 4) if sem_score else 0.0,
            "alias_name": str(ev.get("alias_name") or "").strip(),
        })
    n = max(1, int(limit or 1))
    return turns[-n:]


def open_history_view():
    """Open the Fogg bar widget on its chat history view."""
    import shutil, subprocess
    if not shutil.which("omarchy-shell"):
        raise Problem("omarchy-shell not found")
    r = subprocess.run(["omarchy-shell", "easternvikings.fogg", "openView", "history"],
                       capture_output=True, text=True, timeout=4)
    if r.returncode != 0 or "ok" not in (r.stdout or "").lower():
        raise Problem((r.stderr or r.stdout or "").strip() or "Could not open Fogg chat history")


def cmd_history(argv):
    """fogg history [open | list [N] | --json [N]]"""
    usage = "Usage: fogg history [open | list [N] | --json [N]]"
    args = list(argv or ())
    if args and args[0] in ("-h", "--help", "help"):
        print(usage)
        return 0
    mode = "open"
    limit = 100
    for a in args:
        if a in ("open", "show"):
            mode = "open"
        elif a in ("list", "-l", "--list"):
            mode = "list"
        elif a in ("--json", "json"):
            mode = "json"
        elif a.isdigit() and int(a) >= 1:
            limit = int(a)
        else:
            print(usage, file=sys.stderr)
            return 1
    if mode == "open":
        open_history_view()
        return 0
    items = conversation_history(limit)
    if mode == "json":
        import json
        print(json.dumps({"turns": items}, ensure_ascii=False))
        return 0
    if not items:
        print("No conversation recorded yet.")
        return 0
    for it in items:
        print(f"[{it['time']}] You: {it['heard']}\n  Fogg: {' '.join(it['reply'].split())}")
    return 0


def last_reply(index=1):
    """Return fogg's Nth most recent reply text (1 = most recent), or ''."""
    idx = int(index or 1)
    if idx < 1:
        return ""
    items = recent_replies(limit=idx)
    return items[idx - 1]["text"] if len(items) >= idx else ""


def recent_heard(limit=10):
    """Return the user's recent spoken transcriptions newest-first as [{'text', 'time'}]."""
    def _from_dict(obj):
        heard = str(obj.get("heard") or "").strip() if isinstance(obj, dict) else ""
        if not heard or (heard.startswith("(") and heard.endswith(")")):
            return None
        return {"text": heard, "time": str(obj.get("time") or "")}

    return _recent_log_entries(limit, _from_dict, _from_dict)


def last_heard(index=1):
    """Return the user's Nth most recent spoken transcription (1 = most recent), or ''."""
    idx = int(index or 1)
    if idx < 1:
        return ""
    items = recent_heard(limit=idx)
    return items[idx - 1]["text"] if len(items) >= idx else ""


def _is_verbatim_copy_task(task):
    """True when `task` only restates copying fogg's reply or transcription without asking for a transformation."""
    import re
    s = " ".join(str(task or "").strip().lower().split())
    if not s:
        return True
    if any(w in s for w in (
        "translate", "summarize", "summarise", "rewrite", "rephrase", "fix", "format",
        "shorten", "expand", "extract", "only ", "just the ", "without ", "convert",
        "json", "markdown", "bullet", "uppercase", "lowercase", "strip", "clean",
        "explain", "polish", "improve", "change", "edit",
    )):
        return False
    return bool(re.fullmatch(
        r"(?:please\s+)?(?:copy|put|save|send|type)?\s*"
        r"(?:that|it|this|what\s+(?:you|fogg?|i)\s+(?:just\s+)?(?:said|heard)|"
        r"(?:(?:your|my|fogg'?s?|the)\s+)?(?:last|previous|latest|recent|current)?\s*"
        r"(?:answer|reply|response|output|message|text|transcription|transcript|subtitles?|caption|bubble|words|speech))?"
        r"(?:\s+(?:for me|please))?"
        r"(?:\s+(?:to|into|in|on|onto)\s+(?:my\s+|the\s+)?clipboard)?"
        r"(?:\s+please)?[.!?]*",
        s,
    ))


def _wants_last_heard(heard, task=""):
    """True when the user specifically asks to copy/use what THEY just said (their spoken transcript)."""
    import re
    combined = " ".join(f"{heard or ''} {task or ''}".strip().lower().split())
    if not combined:
        return False
    if any(w in combined for w in ("highlight", "selected", "selection", "marked", "what i copied", "my clipboard")):
        return False
    return bool(re.search(
        r"\b(?:what\s+i\s+(?:just\s+)?said|"
        r"what\s+(?:you|fogg?)\s+(?:just\s+)?heard|"
        r"my\s+(?:last|previous|latest|recent)?\s*(?:transcription|transcript|speech|words|dictation|prompt|question)|"
        r"(?:the\s+)?user(?:'s)?\s+(?:last|previous|latest)?\s*(?:transcription|transcript))\b",
        combined,
    ))


def _wants_last_reply(heard, task=""):
    """True when the user asks about/to copy what fogg just said or displayed in the transcription bubble."""
    import re
    combined = " ".join(f"{heard or ''} {task or ''}".strip().lower().split())
    if not combined:
        return False
    if _wants_last_heard(heard, task):
        return False
    if re.search(
        r"\b(?:what\s+(?:you|fogg?)\s+(?:just\s+)?said|"
        r"(?:your|fogg'?s?)\s+(?:last|previous|latest|recent)?\s*"
        r"(?:answer|reply|response|message|output|transcription|transcript|subtitles?|caption)|"
        r"the\s+(?:last|previous|latest|current)\s+(?:answer|reply|response))\b",
        combined,
    ):
        return True
    if any(w in combined for w in ("highlight", "selected", "selection", "marked", "what i copied", "my clipboard")):
        return False
    if re.search(
        r"\b(?:(?:the\s+)?(?:last|previous|latest|current)?\s*(?:transcription|transcript|subtitles?|caption|bubble))\b",
        combined,
    ):
        return True
    h = " ".join(str(heard or "").strip().lower().split())
    h = re.sub(r"^(?:hey\s+|ok(?:ay)?\s+)?fogg?[,:\s]+", "", h)
    if re.fullmatch(
        r"(?:please\s+|can you\s+|could you\s+)?"
        r"(?:copy\s+(?:that|it|this)(?:\s+(?:for me|please|to (?:my |the )?clipboard))?|"
        r"put\s+(?:that|it)\s+(?:in|on|into)\s+(?:my |the )?clipboard(?:\s+please)?)[.!?]*",
        h,
    ):
        return _is_verbatim_copy_task(task)
    return False


def clipboard_run(cfg, mode="ask", source="auto", task="", text="", heard="", window=None,
                  history="", target=None, dry=False, stop=None, on_delta=None):
    """Execute a clipboard/selection operation: ask, copy, type, or read."""
    cs = clipboard_settings(cfg)
    m = str(mode or "ask").strip().lower()
    m = m if m in ("ask", "copy", "type", "read") else "ask"
    src = str(source or "auto").strip().lower()
    prefer_primary = any(w in f"{heard} {task}".lower() for w in ("highlight", "selected", "selection", "marked"))

    if m == "copy" and text and not task:
        if dry:
            return _act(f"Would copy to clipboard ({len(text)} chars)", copied=text)
        write_clipboard(text)
        return _act("Copied", copied=text)

    use_last_heard = (
        src in _LAST_HEARD_SOURCES
        or (src == "auto" and m in ("copy", "type", "read", "ask") and not text
            and _wants_last_heard(heard, task))
    )
    use_last_reply = (
        not use_last_heard and (
            src in _LAST_REPLY_SOURCES
            or (src == "auto" and m in ("copy", "type") and not text
                and (_wants_last_reply(heard, task) or (m == "copy" and not task)))
        )
    )

    if use_last_heard:
        verbatim = m in ("copy", "type") and _is_verbatim_copy_task(task)
        if dry:
            if m == "copy":
                desc = "Would copy your last transcription to clipboard" if verbatim else f"Would transform and copy your last transcription: {task}"
            elif m == "type":
                desc = "Would type your last transcription" if verbatim else f"Would transform and type your last transcription: {task}"
            elif m == "read":
                desc = "Would repeat your last transcription"
            else:
                desc = "Would inspect your last transcription" + (f": {task}" if task else "")
            return {"kind": "answer" if m in ("ask", "read") else "action", "label": desc, "clipboard_source": "last_heard"}
        heard_text = last_heard(1)
        if not heard_text:
            raise Problem("I haven't heard anything to copy yet")
        if verbatim:
            if m == "copy":
                write_clipboard(heard_text)
                return _act("Copied", copied=heard_text, clipboard_source="last_heard")
            type_text(cfg, heard_text, target)
            return _act("Typed", typed=heard_text, clipboard_source="last_heard", silent=True)
        clip_text, used_src = heard_text, "last_heard"
    elif use_last_reply:
        verbatim = m in ("copy", "type") and _is_verbatim_copy_task(task)
        if dry:
            if m == "copy":
                desc = "Would copy Fogg's last reply to clipboard" if verbatim else f"Would transform and copy Fogg's last reply: {task}"
            elif m == "type":
                desc = "Would type Fogg's last reply" if verbatim else f"Would transform and type Fogg's last reply: {task}"
            elif m == "read":
                desc = "Would repeat Fogg's last reply"
            else:
                desc = "Would inspect Fogg's last reply" + (f": {task}" if task else "")
            return {"kind": "answer" if m in ("ask", "read") else "action", "label": desc, "clipboard_source": "last_reply"}
        reply_text = last_reply(1)
        used_src = "last_reply"
        if not reply_text and any(w in f"{heard} {task} {src}".lower() for w in ("transcript", "transcription")):
            reply_text = last_heard(1)
            if reply_text:
                used_src = "last_heard"
        if not reply_text:
            raise Problem("I haven't said anything to copy yet")
        if verbatim:
            if m == "copy":
                write_clipboard(reply_text)
                return _act("Copied", copied=reply_text, clipboard_source=used_src)
            type_text(cfg, reply_text, target)
            return _act("Typed", typed=reply_text, clipboard_source=used_src, silent=True)
        clip_text = reply_text
    else:
        if dry:
            which = "selection" if (src == "selection" or (src == "auto" and prefer_primary)) else "clipboard"
            verb = {"ask": "inspect", "copy": "transform and copy", "type": "transform and type", "read": "read"}[m]
            desc = f"Would {verb} {which}" + (f": {task}" if task else "")
            return {"kind": "answer" if m in ("ask", "read") else "action", "label": desc, "clipboard_source": which}

        clip_text, used_src = read_clipboard(source=src, max_chars=cs["max_chars"], prefer_primary=prefer_primary)

    if m == "read":
        spoken = " ".join(clip_text.split())
        if len(spoken) > 500:
            spoken = spoken[:499].rstrip() + "…"
        return _ans(spoken, clipboard_source=used_src)

    earlier = f"Earlier conversation:\n{history}\n\n" if history else ""
    req = (task or heard or "Explain or summarize this text.").strip()
    user_prompt = (f"{earlier}Now: {time.strftime('%A %d %B %Y, %H:%M')}\n"
                   f"Focused window: {_window_label(window)}\nSource: {used_src}\nRequest: {req}\n\nText:\n{clip_text}")
    if m == "ask":
        parts = [CLIPBOARD_ASK_PROMPT]
        _append_core_behavior(parts)
        _append_learned_rules(cfg, parts)
        try:
            reply, _ = ask_text(cfg, "\n\n".join(parts), user_prompt, stop=stop,
                                on_delta=on_delta, max_tokens=500, timeout_s=cs["timeout_s"])
        except TalkedOn:
            raise
        except Exception as e:
            raise Problem(f"Could not analyze {used_src}: {e}") from None
        return _ans(_clean_spoken_text(reply) or f"I read your {used_src}, but couldn't form an answer.",
                    clipboard_source=used_src)

    try:
        reply, _ = ask_text(cfg, CLIPBOARD_TRANSFORM_PROMPT, user_prompt, stop=stop,
                            max_tokens=1200, timeout_s=cs["timeout_s"])
    except TalkedOn:
        raise
    except Exception as e:
        raise Problem(f"Could not transform {used_src}: {e}") from None
    out = _strip_code_fence(reply)
    if not out:
        raise Problem("Model returned empty text")
    if m == "copy":
        write_clipboard(out)
        return _act("Copied", copied=out, clipboard_source=used_src)
    type_text(cfg, out, target)
    return _act("Typed", typed=out, clipboard_source=used_src, silent=True)


def cmd_copy(argv):
    """fogg copy [N | --list [N]] [--heard] [--print] [--quiet]"""
    args = list(argv or ())
    if args and args[0] in ("-h", "--help", "help"):
        print("Usage: fogg copy [N | --list [N]] [--heard] [--print] [--quiet]")
        return 0
    list_mode, do_print, quiet, use_heard, index = False, False, False, False, 1
    for a in args:
        if a in ("-l", "--list"):
            list_mode = True
        elif a in ("-p", "--print"):
            do_print = True
        elif a in ("-q", "--quiet"):
            quiet = True
        elif a in ("-H", "--heard", "--transcript", "--transcription"):
            use_heard = True
        elif a.isdigit() and int(a) >= 1:
            index = int(a)
        else:
            print("Usage: fogg copy [N | --list [N]] [--heard] [--print] [--quiet]", file=sys.stderr)
            return 1
    if list_mode:
        items = recent_heard(limit=index if index > 1 else 10) if use_heard else recent_replies(limit=index if index > 1 else 10)
        if not items:
            print("No transcriptions recorded yet." if use_heard else "No replies recorded yet.")
            return 0
        for i, item in enumerate(items, start=1):
            ts = f"[{item['time']}] " if item.get("time") else ""
            one_line = " ".join(item["text"].split())
            print(f"{i}. {ts}{one_line}")
        return 0
    text = last_heard(index) if use_heard else last_reply(index)
    if not text:
        if use_heard:
            msg = "No transcriptions recorded yet." if index == 1 else f"No transcription #{index} recorded."
        else:
            msg = "No replies recorded yet." if index == 1 else f"No reply #{index} recorded."
        print(msg, file=sys.stderr)
        return 1
    try:
        write_clipboard(text)
    except Problem as e:
        print(e, file=sys.stderr)
        return 1
    if not quiet and not read("recording"):
        overlay("done", text="Copied", hold=1100, quiet=True)
    print(text if do_print else "Copied.")
    return 0


def cmd_clipboard(cfg, argv):
    """fogg clipboard get [--primary] | set TEXT... | last [N] [--print] | ask [--primary] [--copy|--type] [-n] TASK..."""
    what, rest = (argv[0], argv[1:]) if argv else ("get", [])
    if what in ("-h", "--help", "help"):
        print("Usage: fogg clipboard get [--primary] | set TEXT... | last [N] [--print] | ask [--primary] [--copy|--type] [-n] TASK...")
        return 0
    if what == "get":
        primary = "--primary" in rest or "-p" in rest
        print(read_clipboard(source="selection" if primary else "clipboard",
                             max_chars=clipboard_settings(cfg)["max_chars"])[0])
        return 0
    if what == "set":
        write_clipboard(" ".join(rest) or sys.stdin.read())
        print("Copied.")
        return 0
    if what == "last":
        return cmd_copy(rest)
    if what == "ask":
        source, mode, dry, words = "auto", "ask", False, []
        for a in rest:
            if not words and a in ("--primary", "-p"):
                source = "selection"
            elif not words and a in ("--copy", "--type"):
                mode = a[2:]
            elif not words and a in ("-n", "--dry-run"):
                dry = True
            else:
                words.append(a)
        task = " ".join(words).strip()
        if not task:
            print("Usage: fogg clipboard ask [--primary] [--copy|--type] [-n] TASK...", file=sys.stderr)
            return 1
        res = clipboard_run(cfg, mode=mode, source=source, task=task, heard=task, window=focused_window(), dry=dry)
        print(res.get("copied") or res.get("typed") or res.get("label") or "")
        return 0
    print("Usage: fogg clipboard get|set|last|ask", file=sys.stderr)
    return 1


# -------------------------------------------------------------- web lookup --

WEB_ANSWER_PROMPT = """You are Fogg, the voice assistant on the user's Linux desktop. \
Answer the user's live factual question using current web results.

Rules:
- Your reply will be spoken aloud and shown above a compact on-screen spark. Use plain, neutral spoken words: \
no markdown, no bold/italics, no bullet lists, no URLs, no "Sources:" section, and no "As an AI".
- Keep answers maximally efficient, short, concise, neutral, and to the point (1 short sentence, at most 2 when \
strictly necessary). Give only the direct answer.
- If live data could not be verified, say so in a few words instead of guessing."""


def web_enabled(cfg):
    return _cfg_enabled(cfg, "web", True)


def web_settings(cfg):
    w = cfg.get("web", {}) if isinstance(cfg, dict) else {}
    raw_prov = str(w.get("provider") or "").strip().lower()
    prov = normalize_provider(raw_prov, default=provider_of(cfg)) if raw_prov else provider_of(cfg)
    default_model = provider_default_web_model(cfg, prov)
    model = clean_model_name(w.get("model")) or default_model
    if prov == "claude":
        model = _providers().normalize_claude_model(model, default=default_model)
    return {
        "enabled": bool(w.get("enabled", True)), "provider": prov,
        "model": model,
        "effort": str(w.get("effort") or "low").strip(),
        "timeout_s": max(5.0, float(w.get("timeout_s", 25))),
    }


def _clean_web_spoken(text):
    import re
    s = re.split(r"\n+\s*(?:sources?|references?)\s*:\s*\n", (text or "").strip(), maxsplit=1, flags=re.I)[0]
    s = re.sub(r"\s*\(\s*\[[^\]]+\]\(https?://[^)]+\)\s*\)", "", s)
    return _clean_spoken_text(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s))


def _looks_like_weather(query, location=""):
    import re
    if location:
        return True
    q = (query or "").lower()
    if any(w in q for w in ("forecast", "rain tomorrow", "snow tomorrow", "next week", "hourly")):
        return False
    return bool(re.search(r"\b(weather|temperature|how cold|how hot|how warm|is it raining|is it snowing)\b", q))


def _format_weather_text(raw):
    import re
    s = (raw or "").strip()
    if not s:
        return ""
    for pat, repl in ((r"[↑↓←→↖↗↘↙]+", ""), (r"\+(\d)", r"\1"), (r"\s*·\s*", ", "),
                      (r"\bTemp\s+", ""), (r"\bWind\s+", "wind "), (r"(\d)\s*km/h", r"\1 km/h"), (r"\s+,", ",")):
        s = re.sub(pat, repl, s)
    s = " ".join(s.split()).strip(" ,.")
    return (s + ".") if s else ""


WMO_WEATHER = {
    0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "rime fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "heavy freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "heavy thunderstorm with hail",
}


_WEATHER_CACHE_LOCK = None
_WEATHER_INFLIGHT = set()
_WEATHER_FRESH_TTL_S = 600.0        # 10 min fresh (0 network)
_WEATHER_STALE_TTL_S = 2700.0       # 45 min stale-while-revalidate
_WEATHER_GEO_TTL_S = 30 * 86400.0   # 30 days geocode cache
_WEATHER_LOCAL_GEO_TTL_S = 6 * 3600.0
_WEATHER_LOCAL_WORDS = frozenset(("local", "here", "current", "my location", "my area"))


def _weather_lock():
    global _WEATHER_CACHE_LOCK
    if _WEATHER_CACHE_LOCK is None:
        import threading
        _WEATHER_CACHE_LOCK = threading.Lock()
    return _WEATHER_CACHE_LOCK


def _weather_cache_path(state_dir=None):
    return os.path.join(state_dir or STATE_DIR, "weather_cache.json")


def _weather_norm_key(location=""):
    s = " ".join(str(location or "").strip().lower().split())
    if not s or s in _WEATHER_LOCAL_WORDS:
        return "__local__"
    return s


def _weather_extract_loc(location="", query=""):
    loc = str(location or "").strip()
    if loc.lower() in _WEATHER_LOCAL_WORDS:
        loc = ""
    if not loc and query:
        import re
        m = re.search(
            r"\b(?:weather|temperature)\s+(?:in|for|at)\s+([A-Za-z][A-Za-z\s\-]{1,40}?)(?:[?.!,]|$)",
            str(query),
            flags=re.I,
        )
        if m and m.group(1).strip().lower() not in _WEATHER_LOCAL_WORDS:
            loc = m.group(1).strip()
    return loc


def _weather_cache_load(state_dir=None):
    data = _read_json(_weather_cache_path(state_dir), default={})
    if not isinstance(data, dict):
        data = {}
    geo = data.get("geo") if isinstance(data.get("geo"), dict) else {}
    wx = data.get("wx") if isinstance(data.get("wx"), dict) else {}
    return {"geo": geo, "wx": wx}


def _weather_cache_update(*, geo_key=None, geo_entry=None, wx_key=None, wx_text=None, state_dir=None):
    path = _weather_cache_path(state_dir)
    with _weather_lock():
        data = _weather_cache_load(state_dir)
        changed = False
        now_t = time.time()
        if geo_key and isinstance(geo_entry, dict):
            data["geo"][geo_key] = {**geo_entry, "ts": now_t}
            if len(data["geo"]) > 64:
                oldest = sorted(data["geo"].items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))
                for k, _ in oldest[:-64]:
                    data["geo"].pop(k, None)
            changed = True
        if wx_key and wx_text:
            data["wx"][wx_key] = {"text": str(wx_text), "ts": now_t}
            if len(data["wx"]) > 64:
                oldest = sorted(data["wx"].items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))
                for k, _ in oldest[:-64]:
                    data["wx"].pop(k, None)
            changed = True
        if changed:
            try:
                _write_json_atomic(path, data)
            except OSError:
                pass


def _weather_cache_peek(location="", state_dir=None):
    """Return `(text, is_fresh)` from `weather_cache.json` without network, or `(None, False)`."""
    key = _weather_norm_key(location)
    entry = _weather_cache_load(state_dir)["wx"].get(key)
    if not isinstance(entry, dict):
        return None, False
    txt = str(entry.get("text") or "").strip()
    if not txt:
        return None, False
    try:
        age = time.time() - float(entry.get("ts") or 0)
    except (TypeError, ValueError):
        return None, False
    if age < 0 or age > _WEATHER_STALE_TTL_S:
        return None, False
    return txt, (age <= _WEATHER_FRESH_TTL_S)


def _weather_cache_has_hit(location="", query=""):
    """True when a fresh or stale-while-revalidate weather cache entry exists (0 network)."""
    loc = _weather_extract_loc(location, query)
    txt, _fresh = _weather_cache_peek(loc)
    return bool(txt)


def _weather_omarchy_json():
    """Read Omarchy's pinned `weather.json` if present. Returns `(name, lat, lon, mtime)`."""
    import json
    home = os.path.expanduser("~")
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    p = os.path.join(state_home, "omarchy", "settings", "weather.json")
    try:
        st = os.stat(p)
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return "", None, None, None
    if not isinstance(d, dict):
        return "", None, None, None
    name = str(d.get("name") or "").strip()
    lat = d.get("latitude")
    lon = d.get("longitude")
    try:
        lat = float(lat) if lat is not None else None
        lon = float(lon) if lon is not None else None
    except (TypeError, ValueError):
        lat, lon = None, None
    return name, lat, lon, st.st_mtime_ns


def _open_meteo_forecast(name, lat, lon, timeout=3.5):
    """Single-hop Open-Meteo current weather forecast using known `(lat, lon)`."""
    import json, urllib.request
    headers = {"User-Agent": "fogg/1.0"}
    try:
        fc_url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,weather_code,wind_speed_10m"
        )
        with urllib.request.urlopen(urllib.request.Request(fc_url, headers=headers), timeout=timeout) as r:
            cur = json.load(r).get("current") or {}
        if "temperature_2m" not in cur:
            return ""
        temp = int(round(float(cur["temperature_2m"])))
        wind = int(round(float(cur.get("wind_speed_10m") or 0)))
        wcode = cur.get("weather_code")
        cond = WMO_WEATHER.get(int(wcode), "") if wcode is not None else ""
        label = str(name or "").strip() or "Weather"
        parts = [f"{label}: {cond}" if cond else label, f"{temp}°C"] + ([f"wind {wind} km/h"] if wind > 0 else [])
        return ", ".join(parts) + "."
    except Exception:
        return ""


def _open_meteo_weather(place, timeout=3.5, *, lat=None, lon=None, state_dir=None):
    import json, urllib.parse, urllib.request
    if lat is not None and lon is not None:
        return _open_meteo_forecast(place, lat, lon, timeout=timeout)
    if not place:
        return ""
    headers = {"User-Agent": "fogg/1.0"}
    try:
        geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(place, safe='')}&count=1&language=en&format=json"
        with urllib.request.urlopen(urllib.request.Request(geo_url, headers=headers), timeout=timeout) as r:
            hits = json.load(r).get("results") or []
        if not hits:
            return ""
        hit = hits[0]
        name = str(hit.get("name") or place).strip()
        hlat, hlon = float(hit["latitude"]), float(hit["longitude"])
        _weather_cache_update(
            geo_key=_weather_norm_key(place),
            geo_entry={"name": name, "lat": hlat, "lon": hlon},
            state_dir=state_dir,
        )
        return _open_meteo_forecast(name, hlat, hlon, timeout=timeout)
    except Exception:
        return ""


_ORIG_OPEN_METEO_WEATHER = _open_meteo_weather


def _weather_resolve_local(timeout=2.5, *, state_dir=None):
    """Resolve local weather `(name, lat, lon)` with weather.json + geocode cache + geo.omarchy.org."""
    import json, shutil, subprocess, urllib.request
    now_t = time.time()
    wj_name, wj_lat, wj_lon, wj_mtime = _weather_omarchy_json()
    if wj_name:
        if wj_lat is not None and wj_lon is not None:
            _weather_cache_update(
                geo_key="__local__",
                geo_entry={"name": wj_name, "lat": wj_lat, "lon": wj_lon, "wj_mtime": wj_mtime},
                state_dir=state_dir,
            )
        return wj_name, wj_lat, wj_lon

    cached = _weather_cache_load(state_dir)["geo"].get("__local__")
    if isinstance(cached, dict) and cached.get("name"):
        try:
            age = now_t - float(cached.get("ts") or 0)
        except (TypeError, ValueError):
            age = _WEATHER_LOCAL_GEO_TTL_S + 1
        if 0 <= age <= _WEATHER_LOCAL_GEO_TTL_S and cached.get("wj_mtime") == wj_mtime:
            clat = cached.get("lat")
            clon = cached.get("lon")
            if clat is not None and clon is not None:
                return str(cached["name"]), float(clat), float(clon)

    if _open_meteo_weather is _ORIG_OPEN_METEO_WEATHER:
        try:
            req = urllib.request.Request("https://geo.omarchy.org/", headers={"User-Agent": "fogg/1.0"})
            with urllib.request.urlopen(req, timeout=min(timeout, 2.5)) as r:
                d = json.load(r)
            if isinstance(d, dict) and d.get("name"):
                name = str(d["name"]).strip()
                lat = float(d["latitude"]) if d.get("latitude") is not None else None
                lon = float(d["longitude"]) if d.get("longitude") is not None else None
                if lat is not None and lon is not None:
                    _weather_cache_update(
                        geo_key="__local__",
                        geo_entry={"name": name, "lat": lat, "lon": lon, "wj_mtime": None},
                        state_dir=state_dir,
                    )
                return name, lat, lon
        except Exception:
            pass

    if shutil.which("omarchy-weather-location"):
        try:
            r = subprocess.run(["omarchy-weather-location"], capture_output=True, text=True, timeout=2.0)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip(), None, None
        except (OSError, subprocess.TimeoutExpired):
            pass
    return "", None, None


def _weather_fetch_live(location="", timeout=4.0, *, state_dir=None):
    import shutil, subprocess, urllib.parse, urllib.request
    loc = (location or "").strip()
    local_only = not loc or loc.lower() in _WEATHER_LOCAL_WORDS
    cache_key = "__local__" if local_only else _weather_norm_key(loc)
    lat, lon = None, None

    if local_only:
        loc, lat, lon = _weather_resolve_local(timeout=min(timeout, 2.5), state_dir=state_dir)
    else:
        cached_geo = _weather_cache_load(state_dir)["geo"].get(cache_key)
        if isinstance(cached_geo, dict) and cached_geo.get("lat") is not None and cached_geo.get("lon") is not None:
            try:
                age = time.time() - float(cached_geo.get("ts") or 0)
            except (TypeError, ValueError):
                age = _WEATHER_GEO_TTL_S + 1
            if 0 <= age <= _WEATHER_GEO_TTL_S:
                loc = str(cached_geo.get("name") or loc)
                lat, lon = float(cached_geo["lat"]), float(cached_geo["lon"])

    wx = ""
    if loc:
        if _open_meteo_weather is _ORIG_OPEN_METEO_WEATHER:
            wx = _open_meteo_weather(loc, timeout=min(timeout, 3.5), lat=lat, lon=lon, state_dir=state_dir)
        else:
            wx = _open_meteo_weather(loc, timeout=min(timeout, 3.5))
    if not wx and local_only and shutil.which("omarchy-weather-status"):
        try:
            r = subprocess.run(["omarchy-weather-status"], capture_output=True, text=True, timeout=timeout)
            if r.returncode == 0 and r.stdout.strip() and "unavailable" not in r.stdout.lower():
                wx = _format_weather_text(r.stdout)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not wx:
        try:
            url = f"https://wttr.in/{urllib.parse.quote(loc, safe='')}?format=%l:+%C,+%t,+wind+%w"
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8.0"}), timeout=min(timeout, 3.0)) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
            if body and "unknown location" not in body.lower() and "<html" not in body.lower():
                wx = _format_weather_text(body)
        except Exception:
            pass
    if wx:
        _weather_cache_update(wx_key=cache_key, wx_text=wx, state_dir=state_dir)
    return wx


def _weather_refresh_bg(location, timeout, state_dir, inflight_key):
    try:
        _weather_fetch_live(location, timeout=timeout, state_dir=state_dir)
    except Exception:
        pass
    finally:
        with _weather_lock():
            _WEATHER_INFLIGHT.discard(inflight_key)


def _weather_lookup(location="", timeout=4.0):
    """Look up current weather with persistent SWR + geocode cache (`STATE_DIR/weather_cache.json`)."""
    loc = (location or "").strip()
    cache_key = _weather_norm_key(loc)
    state_dir = STATE_DIR
    cached_txt, is_fresh = _weather_cache_peek(loc, state_dir=state_dir)
    if cached_txt:
        if not is_fresh:
            inflight_key = (state_dir, cache_key)
            should_spawn = False
            with _weather_lock():
                if inflight_key not in _WEATHER_INFLIGHT:
                    _WEATHER_INFLIGHT.add(inflight_key)
                    should_spawn = True
            if should_spawn:
                import threading
                threading.Thread(
                    target=_weather_refresh_bg,
                    args=(loc, timeout, state_dir, inflight_key),
                    daemon=True,
                ).start()
        return cached_txt
    return _weather_fetch_live(loc, timeout=timeout, state_dir=state_dir)


def _ddg_search(query, max_results=5, timeout=6.0):
    import html as html_mod, json, re, urllib.parse, urllib.request
    snippets, q = [], urllib.parse.quote_plus(query)
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) fogg/1.0"}
    try:
        with urllib.request.urlopen(urllib.request.Request(
            f"https://api.duckduckgo.com/?q={q}&format=json&no_html=1&skip_disambig=1", headers=headers), timeout=timeout) as r:
            data = json.load(r)
        snippets.extend(val for k in ("Answer", "AbstractText", "Definition") if (val := str(data.get(k) or "").strip()))
        snippets.extend(str(t["Text"]).strip() for t in (data.get("RelatedTopics") or [])[:3] if isinstance(t, dict) and t.get("Text"))
    except Exception:
        pass
    if len(snippets) < 2:
        try:
            with urllib.request.urlopen(urllib.request.Request(f"https://html.duckduckgo.com/html/?q={q}", headers=headers), timeout=timeout) as r:
                page = r.read().decode("utf-8", errors="replace")
            titles = re.findall(r'class="result__a"[^>]*>(.*?)</a>', page, flags=re.S)
            bodies = re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|div|span)>', page, flags=re.S)
            for idx in range(min(max_results, max(len(titles), len(bodies)))):
                t = html_mod.unescape(re.sub(r"<[^>]+>", "", titles[idx])).strip() if idx < len(titles) else ""
                b = html_mod.unescape(re.sub(r"<[^>]+>", "", bodies[idx])).strip() if idx < len(bodies) else ""
                if line := (f"{t}: {b}" if t and b else (t or b)):
                    snippets.append(" ".join(line.split()))
        except Exception:
            pass
    return snippets[:max_results]


def _web_lookup_claude(cfg, ws, sys_prompt, user_prompt, stop=None, on_delta=None):
    argv = claude_command(cfg) + [
        "--print", "--model", ws["model"], "--effort", ws["effort"], "--system-prompt", sys_prompt,
        "--tools", "WebSearch,WebFetch", "--allowed-tools", "WebSearch,WebFetch",
        "--permission-mode", "dontAsk", "--permission-prompts", "none",
        "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
        "--no-session-persistence", "--no-chrome", "--output-format", "stream-json",
        "--include-partial-messages", "--verbose", user_prompt,
    ]
    state = {"last": "", "seen_sources": False}

    def _on_ev(ev):
        etype = ev.get("type")
        if on_delta is not None and etype == "stream_event" and not state["seen_sources"]:
            inner = ev.get("event") or {}
            if inner.get("type") == "content_block_delta":
                delta = inner.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    chunk = str(delta["text"])
                    if "\nSources:" in chunk or chunk.strip().lower().startswith("sources:"):
                        state["seen_sources"] = True
                        if (head := chunk.split("Sources:")[0]).strip():
                            on_delta(head)
                    else:
                        on_delta(chunk)
        elif etype == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                    state["last"] = str(b["text"])
        elif etype == "result":
            if ev.get("is_error") or ev.get("subtype") != "success":
                raise RuntimeError(str(ev.get("result") or ev.get("subtype") or "web lookup error")[:200])
            return _clean_web_spoken(str(ev.get("result") or "") or state["last"]), {"source": "claude_web"}
        return None

    res = _run_claude_stream(argv, cwd=RUN, log_name="web.stderr.log", timeout_s=ws["timeout_s"],
                             stop=stop, timeout_label="Web lookup", on_event=_on_ev,
                             env=_claude_cli_env(single_turn=True))
    return res if res is not None else (_clean_web_spoken(state["last"]), {"source": "claude_web"})


def web_lookup(cfg, query, kind="auto", location="", heard="", history="", stop=None, on_delta=None):
    """Fast live weather or factual web lookup returning (spoken_answer, meta)."""
    ws, q = web_settings(cfg), (query or heard or "").strip()
    if not q and not location:
        raise Problem("No query given for web lookup")
    k = str(kind or "auto").strip().lower()
    if k == "weather" or (k == "auto" and _looks_like_weather(q, location)):
        loc = _weather_extract_loc(location, q)
        if wx := _weather_lookup(loc):
            if on_delta is not None:
                on_delta(wx)
            return wx, {"source": "weather"}

    parts = [WEB_ANSWER_PROMPT]
    _append_core_behavior(parts)
    _append_learned_rules(cfg, parts)
    sys_prompt = "\n\n".join(parts)
    user_prompt = f"{f'Earlier conversation:\n{history}\n\n' if history else ''}Today: {time.strftime('%A %d %B %Y, %H:%M')}\nQuestion: {q}"
    def _web_via_provider(prov_id, mod_id, *, fallback_from="", fallback_reason=""):
        eff_mod = mod_id or provider_default_web_model(cfg, prov_id)
        native = model_client(
            cfg, provider=prov_id, model=eff_mod, effort=ws["effort"], timeout_s=ws["timeout_s"],
            allow_fallback=False,
        ).web_search(sys_prompt, user_prompt, timeout_s=ws["timeout_s"], stop=stop, on_delta=on_delta)
        if native is not None:
            meta_out = dict(native[1] or {})
            if fallback_from:
                meta_out.update({"provider": prov_id, "fallback_from": fallback_from})
                if fallback_reason:
                    meta_out["fallback_reason"] = fallback_reason[:200]
            return _clean_web_spoken(native[0]), meta_out
        snippets = _ddg_search(q)
        if not snippets:
            raise Problem("Could not reach web search")
        raw, ask_facts = ask_text(
            cfg, sys_prompt,
            user_prompt + "\n\nWeb search snippets:\n" + "\n".join(f"- {s}" for s in snippets),
            stop=stop, on_delta=on_delta, max_tokens=300, timeout_s=ws["timeout_s"],
            provider=prov_id, model=mod_id or None,
        )
        meta_out = {"source": "ddg"}
        if isinstance(ask_facts, dict) and ask_facts.get("fallback_from"):
            meta_out["provider"] = ask_facts.get("provider", prov_id)
            meta_out["fallback_from"] = ask_facts["fallback_from"]
            if ask_facts.get("fallback_reason"):
                meta_out["fallback_reason"] = ask_facts["fallback_reason"]
        elif fallback_from:
            meta_out["provider"] = prov_id
            meta_out["fallback_from"] = fallback_from
            if fallback_reason:
                meta_out["fallback_reason"] = fallback_reason[:200]
        return _clean_web_spoken(raw), meta_out

    try:
        if ws["provider"] == "claude":
            fb_cands = fallback_candidates(cfg, "claude")
            cd = provider_paused_info("claude", model=ws["model"]) if fb_cands else None
            healthy_fb = [p for p in fb_cands if not provider_paused_info(p, model=provider_default_model(cfg, p))]
            if cd and healthy_fb:
                ans, meta = _web_via_provider(
                    healthy_fb[0], "", fallback_from="claude", fallback_reason=str(cd.get("reason") or ""),
                )
            else:
                emitted = [0]
                if on_delta is not None:
                    def _web_delta(chunk):
                        if chunk:
                            emitted[0] += len(chunk)
                        on_delta(chunk)
                    delta_cb = _web_delta
                else:
                    delta_cb = None
                try:
                    ans, meta = _web_lookup_claude(cfg, ws, sys_prompt, user_prompt, stop=stop, on_delta=delta_cb)
                    clear_provider_cooldown("claude")
                except (TalkedOn, Problem):
                    raise
                except Exception as claude_err:
                    record_provider_cooldown("claude", str(claude_err))
                    next_fb = healthy_fb[0] if healthy_fb else (fb_cands[0] if fb_cands else "")
                    if emitted[0] == 0 and next_fb:
                        ans, meta = _web_via_provider(
                            next_fb, "", fallback_from="claude", fallback_reason=str(claude_err),
                        )
                    else:
                        raise
        else:
            ans, meta = _web_via_provider(ws["provider"], ws["model"])
    except (TalkedOn, Problem):
        raise
    except Exception as e:
        raise Problem(f"Web lookup failed: {e}") from None
    return ans or "I couldn't find an answer online.", meta


def cmd_web(cfg, argv):
    """fogg web [-n] [--weather [PLACE]] QUERY..."""
    dry, kind, location, words, it = False, "auto", "", [], iter(argv)
    for a in it:
        if not words and a in ("-h", "--help"):
            print("Usage: fogg web [-n] [--weather [PLACE]] QUERY...")
            return 0
        if not words and a in ("-n", "--dry-run"):
            dry = True
        elif not words and a == "--weather":
            kind = "weather"
        elif not words and a in ("--location", "-l"):
            location = next(it, "")
        else:
            words.append(a)
    q = " ".join(words).strip()
    if kind == "weather" and q and not location:
        location = q
    if not q and kind != "weather":
        print("Usage: fogg web [-n] [--weather [PLACE]] QUERY...", file=sys.stderr)
        return 1
    if dry:
        ws = web_settings(cfg)
        print(f"Would look up ({kind}, {ws['provider']}/{ws['model']}): {location or q}")
        return 0
    print(web_lookup(cfg, query=q or (f"weather in {location}" if location else "weather"), kind=kind, location=location)[0])
    return 0


# ----------------------------------------------------------------- windows --

WINDOW_ALIASES = {
    "terminal": ("foot", "kitty", "alacritty", "ghostty", "wezterm", "org.omarchy.agent"),
    "browser": ("chromium", "google-chrome", "firefox", "brave", "zen"),
    "chrome": ("chromium", "google-chrome"),
    "editor": ("code", "cursor", "zed", "nvim", "helix"),
    "t3": ("com.t3tools.t3code", "t3code", "t3 code"),
    "t3 code": ("com.t3tools.t3code", "t3code"),
}


def _hypr_clients():
    return [c for c in _hypr_json("clients", []) if isinstance(c, dict) and c.get("address") and c.get("mapped", True)]


def _hypr_dispatch(cmd, fallback=None):
    import subprocess
    for expr in (cmd, fallback):
        if not expr:
            continue
        parts = [str(p) for p in expr] if isinstance(expr, (list, tuple)) else ["dispatch", str(expr)]
        out = _hypr_ipc(" ".join(parts), timeout=2.0)
        if out is not None:
            if out.strip().lower().startswith("ok"):
                return True
            continue
        try:
            r = subprocess.run(["hyprctl", *parts], capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and _hypr_reply_ok(r.stdout):
                return True
        except (OSError, subprocess.TimeoutExpired):
            continue
    return False


def _norm_win_text(s):
    import re
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _compact_win_text(s):
    import re
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _friendly_window_name(c):
    cls = str(c.get("class") or c.get("initialClass") or "").strip()
    title = str(c.get("title") or "").strip()
    if cls == "org.omarchy.agent" and title:
        return title[:40]
    short_cls = cls.rsplit(".", 1)[-1] if "." in cls else cls
    if title and short_cls and short_cls.lower() not in title.lower():
        return f"{short_cls} ({title[:30]})"
    return title[:40] if title else (short_cls or "window")


def find_window(clients, query):
    """Best-matching open Hyprland client for `query`, breaking ties by focus recency."""
    import difflib
    q_norm, q_comp = _norm_win_text(query), _compact_win_text(query)
    if not q_norm or not clients:
        return None
    q_tokens = q_norm.split()
    alias_hits = {_compact_win_text(t) for alias, targets in WINDOW_ALIASES.items()
                  if q_norm == alias or alias in q_norm for t in targets}
    best, best_rank = None, None
    for c in clients:
        cls, icls = str(c.get("class") or ""), str(c.get("initialClass") or "")
        title, ititle = str(c.get("title") or ""), str(c.get("initialTitle") or "")
        cls_norm, icls_norm = _norm_win_text(cls), _norm_win_text(icls)
        cls_comp, icls_comp = _compact_win_text(cls), _compact_win_text(icls)
        full_norm = _norm_win_text(f"{cls} {icls} {title} {ititle}")
        full_comp = _compact_win_text(f"{cls}{icls}{title}{ititle}")
        recency = int(c.get("focusHistoryID") if c.get("focusHistoryID") is not None else 9999)
        tier = None
        if q_comp in (cls_comp, icls_comp) or q_norm in (cls_norm, icls_norm):
            tier = 0
        elif alias_hits and (cls_comp in alias_hits or icls_comp in alias_hits or any(a in cls_comp for a in alias_hits)):
            tier = 1
        elif q_comp in cls_comp or q_comp in icls_comp:
            tier = 2
        elif all(tok in full_norm for tok in q_tokens):
            tier = 3
        elif q_comp in full_comp:
            tier = 4
        else:
            ratio = max(difflib.SequenceMatcher(None, q_norm, cls_norm).ratio() if cls_norm else 0.0,
                        max((difflib.SequenceMatcher(None, q_norm, tok).ratio() for tok in full_norm.split()), default=0.0))
            if ratio >= 0.75:
                tier = 5 + (1.0 - ratio)
        if tier is not None and (best_rank is None or (tier, recency) < best_rank):
            best_rank, best = (tier, recency), c
    return best


def windows_run(cfg, op="focus", query="", workspace=None, silent=False, window=None, dry=False):
    """List, switch to, move between workspaces, or close open Hyprland windows."""
    act, clients = str(op or "focus").strip().lower(), _hypr_clients()
    ws_of = lambda c: str((c.get("workspace") or {}).get("name") or (c.get("workspace") or {}).get("id") or "?")

    if act == "list":
        if query:
            q_norm, q_comp = _norm_win_text(query), _compact_win_text(query)
            matches = [c for c in sorted(clients, key=lambda x: int(x.get("focusHistoryID") or 9999))
                       if q_comp and (q_comp in _compact_win_text(f"{c.get('class','')} {c.get('initialClass','')} {c.get('title','')}")
                                      or all(t in _norm_win_text(f"{c.get('class','')} {c.get('initialClass','')} {c.get('title','')}") for t in q_norm.split()))]
            if not matches and (hit := find_window(clients, query)):
                matches = [hit]
            if not matches:
                return _ans(f"No open window matching {query}.")
            if len(matches) == 1:
                return _ans(f"{_friendly_window_name(matches[0])} is on workspace {ws_of(matches[0])}.")
            parts = [f"{_friendly_window_name(c)} on workspace {(c.get('workspace') or {}).get('id', '?')}" for c in matches[:4]]
            return _ans(f"{len(matches)} matching windows: " + "; ".join(parts) + ".")
        if not clients:
            return _ans("No windows are open.")
        by_ws = {}
        for c in sorted(clients, key=lambda x: ((x.get("workspace") or {}).get("id", 99), int(x.get("focusHistoryID") or 9999))):
            by_ws.setdefault(ws_of(c), []).append(_friendly_window_name(c))
        segs = [f"workspace {ws}: {', '.join(names[:4])}" for ws, names in list(by_ws.items())[:4]]
        return _ans(f"{len(clients)} open windows — " + "; ".join(segs) + ".")

    if act == "focus":
        if not query:
            raise Problem("Tell me which window to switch to")
        cur = window or focused_window()
        cur_addr = (cur or {}).get("address", "")
        if hit := find_window(clients, query):
            addr, short = hit["address"], _friendly_window_name(hit)
            if cur_addr and addr == cur_addr:
                return _ans(f"{short} is already open.", window_address=addr)
            if dry:
                return _act(f"Would switch to {short}", window_address=addr)
            if not _hypr_dispatch(f'hl.dsp.focus({{ window = "address:{addr}" }})', fallback=["dispatch", "focuswindow", f"address:{addr}"]):
                raise Problem(f"Could not focus {short}")
            return _act(f"Switched to {short}", window_address=addr, silent=True)
        if app := find_app(desktop_apps(), query):
            if _app_matches_window(app, cur):
                return _ans(f"{app['name']} is already open.")
            cmd = open_command(app)
            if not dry:
                run_command(cmd)
            return _act(f"Opening {app['name']}", command=cmd, silent=True)
        raise Problem(f"No open window matching {query}")

    if act == "move":
        if workspace is None or not (1 <= int(workspace) <= 10):
            raise Problem("Workspace must be between 1 and 10")
        ws = int(workspace)
        hit = find_window(clients, query) if query else None
        if query and not hit:
            raise Problem(f"No open window matching {query}")
        target_name = _friendly_window_name(hit) if hit else "window"
        if dry:
            return _act(f"Would move {target_name} to workspace {ws}")
        if hit and hit["address"] != (window or focused_window()).get("address", ""):
            _hypr_dispatch(f'hl.dsp.focus({{ window = "address:{hit["address"]}" }})',
                           fallback=["dispatch", "focuswindow", f"address:{hit['address']}"])
        if not (
            _hypr_dispatch(
                f"o.workspaces.move_window({ws}, false)" if silent else f"o.workspaces.move_window({ws})",
                fallback=f'hl.dsp.window.move({{ workspace = "{ws}", follow = {"false" if silent else "true"} }})',
            )
            or _hypr_dispatch(["dispatch", "movetoworkspacesilent" if silent else "movetoworkspace", str(ws)])
        ):
            raise Problem(f"Could not move {target_name} to workspace {ws}")
        return _act(f"Moved to workspace {ws}", silent=True)

    if act == "close":
        hit = find_window(clients, query) if query else None
        if query and not hit:
            raise Problem(f"No open window matching {query}")
        if hit:
            addr, short = hit["address"], _friendly_window_name(hit)
            if dry:
                return _act(f"Would close {short}", window_address=addr)
            if not _hypr_dispatch(
                f'hl.dsp.window.close({{ window = "address:{addr}" }})',
                fallback=["dispatch", "closewindow", f"address:{addr}"],
            ):
                raise Problem(f"Could not close {short}")
            return _act(f"Closed {short}", window_address=addr, silent=True)
        if dry:
            return _act("Would close focused window")
        if not _hypr_dispatch("hl.dsp.window.close()", fallback=["dispatch", "killactive", ""]):
            raise Problem("Could not close focused window")
        return _act("Window closed", silent=True)

    raise Problem(f"Unknown window operation: {act}")


def cmd_windows(cfg, argv):
    """fogg windows list [QUERY] | focus QUERY | move WORKSPACE [QUERY] | close [QUERY]"""
    what, rest = (argv[0], argv[1:]) if argv else ("list", [])
    if what in ("-h", "--help", "help"):
        print("Usage: fogg windows list [QUERY] | focus QUERY | move WORKSPACE [QUERY] | close [QUERY]")
        return 0
    if what in ("list", "focus", "close"):
        print(windows_run(cfg, op=what, query=" ".join(rest).strip())["label"])
        return 0
    if what == "move":
        if not rest or not rest[0].isdigit():
            print("Usage: fogg windows move WORKSPACE [QUERY]", file=sys.stderr)
            return 1
        print(windows_run(cfg, op="move", workspace=int(rest[0]), query=" ".join(rest[1:]).strip())["label"])
        return 0
    print("Usage: fogg windows list|focus|move|close", file=sys.stderr)
    return 1


# ---------------------------------------------------------------- watchers --

def watchers_path():
    return os.path.join(STATE_DIR, "watchers.json")


def watch_enabled(cfg):
    return _cfg_enabled(cfg, "watch", True)


def watch_settings(cfg):
    w = cfg.get("watch", {}) if isinstance(cfg, dict) else {}
    return {
        "enabled": bool(w.get("enabled", True)),
        "poll_s": max(0.25, min(30.0, float(w.get("poll_s", 1.5)))),
        "max_hours": max(0.1, min(72.0, float(w.get("max_hours", 6.0)))),
    }


def _watchers_load():
    return _bg_load(watchers_path())


def _watchers_save(items):
    _write_json_atomic(watchers_path(), items, indent=2)


def _find_matching_pids(target):
    """Find running PIDs matching numeric PID or case-insensitive comm/cmdline substring."""
    s = str(target or "").strip()
    if not s:
        return []
    if s.isdigit():
        return [int(s)] if _pid_alive(int(s)) else []
    low, me, hits = s.lower(), os.getpid(), []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for name in entries:
        if not name.isdigit() or int(name) == me:
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
            with open(f"/proc/{name}/comm", "r", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
        except OSError:
            continue
        if (cmd or comm) and not ("_watch" in cmd and "fogg" in cmd) and (low in comm.lower() or low in cmd.lower()):
            hits.append(int(name))
    return sorted(hits)


def _parse_host_port(target):
    s = str(target or "").strip()
    if not s:
        raise Problem("No port given")
    host, port_s = (s.rsplit(":", 1) if ":" in s else ("127.0.0.1", s))
    try:
        port = int(port_s.strip())
    except ValueError:
        raise Problem(f"Invalid port: {target}") from None
    if not (1 <= port <= 65535):
        raise Problem(f"Port out of range: {port}")
    return host.strip() or "127.0.0.1", port


def _watcher_condition_met(w, state):
    kind, when, label = w.get("kind"), w.get("when"), w.get("label") or w.get("target") or w.get("kind")
    if kind == "process":
        if when == "start":
            return (True, f"{label} started.") if _find_matching_pids(w.get("target", "")) else (False, "")
        pids = [int(p) for p in (w.get("pids") or []) if int(p) > 0]
        return (True, f"{label} finished.") if pids and all(not _pid_alive(p) for p in pids) else (False, "")
    if kind == "port":
        port = int(w.get("port") or 0)
        is_open = _tcp_open(w.get("host") or "127.0.0.1", port, timeout=0.25)
        return (not is_open, f"Port {port} is down.") if when == "down" else (is_open, f"Port {port} is up.")
    if kind == "file":
        p = os.path.expanduser(str(w.get("target") or ""))
        exists = os.path.exists(p)
        if when == "exists":
            return exists, f"{label} is ready."
        if when == "gone":
            return not exists, f"{label} was removed."
        if not exists:
            state.update(sig=None, since=0.0)
            return False, ""
        try:
            st = os.stat(p)
            sig = (st.st_size, st.st_mtime_ns)
        except OSError:
            return False, ""
        now_t = time.monotonic()
        if state.get("sig") != sig:
            state.update(sig=sig, since=now_t)
            return False, ""
        if now_t - float(state.get("since") or now_t) >= float(w.get("stable_s", 4.0)):
            return True, f"{label} finished writing."
    return False, ""


def watch_run(cfg, op="start", kind="process", target="", when="", label="", dry=False):
    """Start, list, or cancel asynchronous background watchers."""
    act = str(op or "start").strip().lower()
    if act == "list":
        with locked("watchers.lock"):
            items = _watchers_load()
            _watchers_save(items)
        desc = ", ".join(f"{w.get('label') or w.get('target')} ({w.get('kind')})" for w in items[:5])
        ans = f"Watching {len(items)}: {desc}." if items else "No active watchers."
        return _ans(ans, watchers=len(items))

    if act == "cancel":
        q = str(target or "").strip().lower()
        stopped = _bg_cancel("watchers.lock", watchers_path(), _watchers_load,
                             lambda w: not q or q in ("all", "*") or q == str(w.get("id", "")).lower()
                             or q in str(w.get("target", "")).lower() or q in str(w.get("label", "")).lower(), dry=dry)
        ans = ("No matching watchers to cancel." if not stopped
               else f"Stopped watching {stopped[0].get('label') or stopped[0].get('target')}." if len(stopped) == 1
               else f"Cancelled {len(stopped)} watchers.")
        return _ans(ans)

    k = str(kind or "process").strip().lower()
    k = k if k in ("process", "port", "file") else "process"
    tgt = str(target or "").strip()
    if not tgt:
        raise Problem(f"Tell me which {k} to watch")
    ws = watch_settings(cfg)
    entry = {
        "id": f"w{int(time.time() * 1000) % 10000000}", "kind": k, "target": tgt,
        "label": label.strip() or (os.path.basename(os.path.expanduser(tgt)) if k == "file" else tgt),
        "created_at": time.time(), "poll_s": ws["poll_s"], "max_s": ws["max_hours"] * 3600.0, "pid": 0,
    }
    if k == "process":
        w_when = when if when in ("exit", "start") else "exit"
        entry["when"] = w_when
        if w_when == "exit":
            pids = _find_matching_pids(tgt)
            if not pids:
                raise Problem(f"No running process matching {tgt}")
            entry["pids"] = pids
        confirm = f"Watching {entry['label']}; I'll let you know when it {'starts' if w_when == 'start' else 'finishes'}."
    elif k == "port":
        host, port = _parse_host_port(tgt)
        w_when = when if when in ("up", "down") else "up"
        entry.update(host=host, port=port, when=w_when, label=label.strip() or f"port {port}")
        if not dry:
            is_open = _tcp_open(host, port, timeout=0.25)
            if (w_when == "up") == is_open:
                return _ans(f"Port {port} is already {w_when}.")
        confirm = f"Watching port {port}; I'll let you know when it's {w_when}."
    else:
        w_when = when if when in ("exists", "stable", "gone") else ("stable" if os.path.exists(os.path.expanduser(tgt)) else "exists")
        entry.update(when=w_when, stable_s=4.0)
        confirm = f"Watching {entry['label']}; I'll let you know when it's ready."

    if dry:
        return {"kind": "answer", "label": f"Would start watcher: {confirm}", "watch_id": entry["id"]}
    _bg_spawn("watchers.lock", watchers_path(), _watchers_load, entry, "_watch", "watchers.log")
    return _ans(confirm, watch_id=entry["id"])


def _cmd_watch_daemon(cfg, wid):
    if not wid:
        return 1
    state, deadline = {}, None
    while True:
        w = _bg_find("watchers.lock", watchers_path(), wid)
        if not w:
            return 0
        if deadline is None:
            deadline = time.monotonic() + float(w.get("max_s") or 21600.0)
        if time.monotonic() >= deadline:
            break
        triggered, msg = _watcher_condition_met(w, state)
        if triggered:
            _bg_remove("watchers.lock", watchers_path(), wid)
            cmd_announce(cfg, [msg])
            return 0
        time.sleep(max(0.2, float(w.get("poll_s") or 1.5)))
    _bg_remove("watchers.lock", watchers_path(), wid)
    return 0


def cmd_watch(cfg, argv):
    """fogg watch list | cancel [ID|NAME|all] | process TARGET | port PORT [--down] | file PATH [--exists|--stable|--gone]"""
    what, rest = (argv[0], argv[1:]) if argv else ("list", [])
    if what in ("-h", "--help", "help"):
        print("Usage: fogg watch list | cancel [ID|NAME|all] | process TARGET | port PORT [--down] | file PATH [--exists|--stable|--gone]")
        return 0
    if what in ("list", "cancel"):
        print(watch_run(cfg, op=what, target=" ".join(rest).strip())["label"])
        return 0
    if what in ("process", "port", "file"):
        when, dry, words = "", False, []
        for a in rest:
            if a in ("--down", "--up", "--exists", "--stable", "--gone", "--exit", "--start"):
                when = a.lstrip("-")
            elif a in ("-n", "--dry-run"):
                dry = True
            else:
                words.append(a)
        if not (target := " ".join(words).strip()):
            print(f"Usage: fogg watch {what} TARGET", file=sys.stderr)
            return 1
        print(watch_run(cfg, op="start", kind=what, target=target, when=when, dry=dry)["label"])
        return 0
    print("Usage: fogg watch list|cancel|process|port|file", file=sys.stderr)
    return 1


# --------------------------------------------------------- device controls --

def _list_audio_sinks():
    import json, subprocess
    env = {**os.environ, "LC_ALL": "C"}
    try:
        sinks = json.loads(subprocess.run(["pactl", "-f", "json", "list", "sinks"],
                                          capture_output=True, text=True, timeout=2.5, env=env).stdout or "[]")
        cur = subprocess.run(["pactl", "get-default-sink"],
                             capture_output=True, text=True, timeout=2, env=env).stdout.strip()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return [], ""
    avail = []
    for s in sinks if isinstance(sinks, list) else []:
        if not isinstance(s, dict):
            continue
        ports = s.get("ports") or []
        if ports and not any(p.get("availability") != "not available" for p in ports if isinstance(p, dict)):
            continue
        props = s.get("properties") or {}
        avail.append({
            "index": str(s.get("index") if s.get("index") is not None else ""),
            "name": str(s.get("name") or ""),
            "description": str(s.get("description") or props.get("device.description") or s.get("name") or "").strip(),
            "ports": [str(p.get("description") or "") for p in ports if isinstance(p, dict)],
            "default": str(s.get("name") or "") == cur,
        })
    return avail, cur


def _match_audio_sink(sinks, target):
    q = (target or "").strip().lower()
    if not q or not sinks:
        return None
    synonyms = {
        "headphones": ("headphone", "headset", "analog", "bluez", "usb", "dac"),
        "speakers": ("speaker", "analog", "line out", "builtin"),
        "monitor": ("hdmi", "displayport", "dp", "digital"),
        "hdmi": ("hdmi", "digital"), "bluetooth": ("bluez", "bluetooth"),
    }
    terms = [q] + [v for k, vals in synonyms.items() if k in q for v in vals]
    best, best_score = None, 0
    for s in sinks:
        blob = f"{s['description']} {s['name']} {' '.join(s['ports'])}".lower()
        score = (10 if q in blob else 0) + sum(3 for t in terms if t in blob)
        if score > best_score:
            best_score, best = score, s
    return best


def _list_bluetooth_devices():
    import subprocess
    try:
        out = subprocess.run(["bluetoothctl", "devices"], capture_output=True, text=True, timeout=3).stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [{"mac": p[1], "name": p[2].strip()} for ln in out.splitlines()
            if len(p := ln.strip().split(None, 2)) >= 3 and p[0] == "Device"]


def _match_bluetooth_device(devices, target):
    import difflib, re
    q = (target or "").strip()
    if not q or not devices:
        return None
    if re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", q):
        return next((d for d in devices if d["mac"].lower() == q.lower()), {"mac": q, "name": q})
    ql = q.lower()
    for d in devices:
        if d["name"].lower() == ql or ql in d["name"].lower():
            return d
    best = max(devices, key=lambda d: difflib.SequenceMatcher(None, ql, d["name"].lower()).ratio())
    return best if difflib.SequenceMatcher(None, ql, best["name"].lower()).ratio() >= 0.55 else None


_DEVICE_UI_PANELS = {
    "audio": "omarchy.audio",
    "audio_output": "omarchy.audio",
    "output": "omarchy.audio",
    "sink": "omarchy.audio",
    "speakers": "omarchy.audio",
    "headphones": "omarchy.audio",
    "mic": "omarchy.audio",
    "microphone": "omarchy.audio",
    "input": "omarchy.audio",
    "bluetooth": "omarchy.bluetooth",
    "network": "omarchy.network",
    "wifi": "omarchy.network",
    "wi-fi": "omarchy.network",
    "brightness": "omarchy.monitor",
    "display": "omarchy.monitor",
    "monitor": "omarchy.monitor",
    "power": "omarchy.power",
}

_SETTINGS_PAGE_ALIASES = {
    "voice": "voice", "tts": "voice", "speech": "listening",
    "audio": "audio", "sound": "audio", "sounds": "audio",
    "music": "voice", "music player": "voice", "player": "voice", "media": "voice",
    "listening": "listening", "listen": "listening",
    "model": "model", "models": "model", "ai": "model", "llm": "model", "provider": "model",
    "wake": "wake", "wake word": "wake", "listener": "wake",
    "subtitles": "subtitles", "captions": "subtitles", "stt": "subtitles",
    "vocabulary": "vocabulary", "vocab": "vocabulary", "words": "vocabulary",
    "overlay": "overlay", "spark": "overlay", "bubble": "overlay",
    "conversation": "conversation", "memory": "conversation", "followup": "conversation",
    "harness": "harness", "agent": "harness", "tools": "harness",
    "safety": "safety", "confirm": "safety", "confirmation": "safety",
    "system": "system", "services": "system",
    "evolve": "evolve", "upgrades": "evolve", "self-upgrades": "evolve",
    "preferences": "evolve", "learned": "evolve", "rules": "evolve",
}


def mic_is_muted():
    """Return True if PipeWire's default microphone source is muted."""
    import subprocess
    try:
        out = subprocess.run(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True, text=True, timeout=2,
        ).stdout or ""
        return "MUTED" in out
    except Exception:
        return False


def set_mic_mute(muted):
    """Mute or unmute the default microphone via PipeWire + keyboard LED + Omarchy OSD."""
    import shutil
    import subprocess
    muting = bool(muted)
    try:
        subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1" if muting else "0"], timeout=2, check=False)
        if shutil.which("omarchy-brightness-keyboard-mute"):
            subprocess.run(["omarchy-brightness-keyboard-mute", "on" if muting else "off"], timeout=2, check=False)
        _notify_system_ui(
            icon="microphone-muted" if muting else "microphone",
            message="Mic muted" if muting else "Mic on",
            refresh_indicators=True,
        )
    except Exception:
        pass
    return mic_is_muted()


def system_audio_muted():
    """Return True if PipeWire's default audio output sink is muted."""
    import subprocess
    try:
        out = subprocess.run(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
            capture_output=True, text=True, timeout=2,
        ).stdout or ""
        return "MUTED" in out
    except Exception:
        return False


def set_system_audio_mute(muted):
    """Mute or unmute the default system audio output via PipeWire + Omarchy OSD."""
    import subprocess
    muting = bool(muted)
    try:
        subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muting else "0"], timeout=2, check=False)
        _notify_system_ui(
            icon="volume-muted" if muting else "volume-medium",
            message="Audio muted" if muting else "Audio unmuted",
            refresh_indicators=True,
        )
    except Exception:
        pass
    return system_audio_muted()


def device_run(cfg, control, action="", target="", dry=False, window=None):
    """Execute a native Omarchy hardware, focus, or live UI panel control."""
    import re, shutil, subprocess
    ctrl, act, tgt = str(control or "").strip().lower(), str(action or "").strip().lower(), str(target or "").strip()

    if ctrl in ("settings", "fogg_settings", "preferences"):
        page = _SETTINGS_PAGE_ALIASES.get(tgt.lower(), "voice") if tgt else "voice"
        cur_cls = str((window or {}).get("class") or "").strip().lower()
        if not tgt and cur_cls == "dev.fogg.settings":
            return _ans("Fogg Settings is already open.")
        if dry:
            return _act(f"Would open Fogg Settings ({page})")
        spawn([fogg_executable(), "settings", "--page", page])
        return _act(f"Fogg Settings · {page}")

    if ctrl in ("history", "chat_history", "conversation", "chat"):
        if dry:
            return _act("Would open Fogg chat history")
        open_history_view()
        return _act("Fogg chat history")

    if act in ("panel", "ui", "open", "show") or (ctrl in ("network", "wifi", "wi-fi", "power") and not act):
        panel_id = _DEVICE_UI_PANELS.get(ctrl)
        if not panel_id:
            raise Problem(f"No desktop panel for control: {ctrl}")
        panel_name = panel_id.split(".", 1)[-1]
        if dry:
            return _act(f"Would open {panel_name} panel")
        _run_checked(
            ["omarchy-shell", "shell", "toggle", panel_id],
            f"Could not open {panel_name} panel",
            timeout=3,
            require_bin="omarchy-shell",
        )
        return _act(f"{panel_name.capitalize()} panel")

    if ctrl in ("audio", "audio_output", "output", "sink", "speakers", "headphones"):
        tgt = tgt or (ctrl if ctrl in ("speakers", "headphones") else "")
        if act == "status":
            sinks, _ = _list_audio_sinks()
            if not sinks:
                return _ans("No audio outputs found.")
            active = next((s for s in sinks if s.get("default")), sinks[0])
            return _ans(f"Audio output is {active['description']}.")
        if act == "list":
            sinks, _ = _list_audio_sinks()
            if not sinks:
                return _ans("No audio outputs found.")
            return _ans("Audio outputs: " + "; ".join(f"{s['description']}{' (active)' if s['default'] else ''}" for s in sinks[:5]) + ".")
        if tgt:
            hit = _match_audio_sink(_list_audio_sinks()[0], tgt)
            if not hit:
                raise Problem(f"No audio output matching {tgt}")
            if dry:
                return _act(f"Would switch audio to {hit['description']}")
            argv = (["omarchy-audio-output-set-default", hit["index"], hit["name"]]
                    if shutil.which("omarchy-audio-output-set-default") and hit["index"]
                    else ["pactl", "set-default-sink", hit["name"]])
            _run_checked(argv, "Could not switch audio output")
            _notify_system_ui(icon="volume-medium", message=hit["description"], refresh_indicators=True)
            return _act(f"Audio · {hit['description'][:48]}")
        if dry:
            return _act("Would switch audio output")
        if shutil.which("omarchy-audio-output-switch"):
            _run_checked(["omarchy-audio-output-switch"], "Could not switch audio output", require_bin="omarchy-audio-output-switch")
            _notify_system_ui(refresh_indicators=True)
            return _act("Audio output switched")
        sinks, _ = _list_audio_sinks()
        if len(sinks) < 2:
            raise Problem("No alternate audio output found")
        cur_idx = next((i for i, s in enumerate(sinks) if s.get("default")), 0)
        nxt = sinks[(cur_idx + 1) % len(sinks)]
        _run_checked(["pactl", "set-default-sink", nxt["name"]], "Could not switch audio output", require_bin="pactl")
        _notify_system_ui(icon="volume-medium", message=nxt["description"], refresh_indicators=True)
        return _act(f"Audio · {nxt['description'][:48]}")

    if ctrl in ("mic", "microphone", "input"):
        if act == "status":
            return _ans("Microphone is muted." if mic_is_muted() else "Microphone is on.")
        if act in ("mute", "off", "unmute", "on"):
            muting = act in ("mute", "off")
            if dry:
                return _act("Would mute microphone" if muting else "Would unmute microphone", silent=True)
            set_mic_mute(muting)
            return _act("Mic muted" if muting else "Mic on", silent=True)
        if dry:
            return _act("Would toggle microphone mute", silent=True)
        cmd = ["omarchy-audio-input-mute"] if shutil.which("omarchy-audio-input-mute") else ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"]
        subprocess.run(cmd, timeout=3, check=False)
        _notify_system_ui(refresh_indicators=True)
        return _act("Mic muted" if mic_is_muted() else "Mic on", silent=True)

    if ctrl == "brightness":
        if act == "status":
            val = _read_brightness_fast()
            return _ans(f"Display brightness is {val}." if val else "Could not read display brightness.")
        num_m = re.search(r"(\d+)", tgt)
        num = max(1, min(100, int(num_m.group(1)))) if num_m else None
        if shutil.which("omarchy-brightness-display"):
            arg = (f"+{num or 10}%" if act == "up" else f"{num or 10}%-" if act == "down"
                   else act if act in ("on", "off") else f"{num}%" if num is not None else "")
            if not arg:
                raise Problem("Specify brightness up, down, or a percentage")
            if dry:
                return _act(f"Would set brightness {arg}", silent=True)
            _run_checked(["omarchy-brightness-display", arg], "Could not adjust brightness", timeout=5)
            _speculative_cache_invalidate("brightness")
            return _act(f"Brightness · {arg}", silent=True)
        if shutil.which("brightnessctl"):
            arg = (f"+{num or 10}%" if act == "up" else f"{num or 10}%-" if act == "down"
                   else "100%" if act == "on" else "1%" if act == "off"
                   else f"{num}%" if num is not None else "")
            if not arg:
                raise Problem("Specify brightness up, down, or a percentage")
            if dry:
                return _act(f"Would set brightness {arg}", silent=True)
            _run_checked(["brightnessctl", "set", arg], "Could not adjust brightness", timeout=5)
            _speculative_cache_invalidate("brightness")
            return _act(f"Brightness · {arg}", silent=True)
        raise Problem(f"No brightness tool found ({pkg_install_hint('brightnessctl')})")

    if ctrl in ("dnd", "notifications", "do_not_disturb"):
        if shutil.which("omarchy-shell"):
            if act == "status":
                st = (subprocess.run(["omarchy-shell", "notifications", "isDnd"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
                return _ans(f"Do not disturb is {st or 'unknown'}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications", silent=True)
                subprocess.run(["omarchy-shell", "notifications", "dismissAll"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed", silent=True)
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}", silent=True)
                subprocess.run(["omarchy-shell", "notifications", "setDnd", act], capture_output=True, text=True, timeout=3)
                _notify_system_ui(refresh_indicators=True)
                return _act(f"Do not disturb {act}", silent=True)
            if dry:
                return _act("Would toggle do not disturb", silent=True)
            st = (subprocess.run(["omarchy-shell", "notifications", "toggleDnd"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
            _notify_system_ui(refresh_indicators=True)
            return _act(f"Do not disturb {st}" if st in ("on", "off") else "Do not disturb toggled", silent=True)
        if shutil.which("swaync-client"):
            if act == "status":
                out = (subprocess.run(["swaync-client", "-D"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
                st = "on" if out == "true" else ("off" if out == "false" else "unknown")
                return _ans(f"Do not disturb is {st}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications", silent=True)
                subprocess.run(["swaync-client", "-C"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed", silent=True)
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}", silent=True)
                subprocess.run(["swaync-client", "-dn" if act == "on" else "-df"], capture_output=True, text=True, timeout=3)
                return _act(f"Do not disturb {act}", silent=True)
            if dry:
                return _act("Would toggle do not disturb", silent=True)
            out = (subprocess.run(["swaync-client", "-d"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
            st = "on" if out == "true" else ("off" if out == "false" else "")
            return _act(f"Do not disturb {st}" if st else "Do not disturb toggled", silent=True)
        if shutil.which("makoctl"):
            if act == "status":
                out = (subprocess.run(["makoctl", "mode"], capture_output=True, text=True, timeout=3).stdout or "").lower()
                st = "on" if "do-not-disturb" in out else "off"
                return _ans(f"Do not disturb is {st}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications", silent=True)
                subprocess.run(["makoctl", "dismiss", "-a"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed", silent=True)
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}", silent=True)
                subprocess.run(["makoctl", "mode", "-a" if act == "on" else "-r", "do-not-disturb"], capture_output=True, text=True, timeout=3)
                return _act(f"Do not disturb {act}", silent=True)
            if dry:
                return _act("Would toggle do not disturb", silent=True)
            out = (subprocess.run(["makoctl", "mode", "-t", "do-not-disturb"], capture_output=True, text=True, timeout=3).stdout or "").lower()
            st = "on" if "do-not-disturb" in out else "off"
            return _act(f"Do not disturb {st}", silent=True)
        if shutil.which("dunstctl"):
            if act == "status":
                out = (subprocess.run(["dunstctl", "is-paused"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
                st = "on" if out == "true" else ("off" if out == "false" else "unknown")
                return _ans(f"Do not disturb is {st}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications", silent=True)
                subprocess.run(["dunstctl", "close-all"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed", silent=True)
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}", silent=True)
                subprocess.run(["dunstctl", "set-paused", "true" if act == "on" else "false"], capture_output=True, text=True, timeout=3)
                return _act(f"Do not disturb {act}", silent=True)
            if dry:
                return _act("Would toggle do not disturb", silent=True)
            subprocess.run(["dunstctl", "set-paused", "toggle"], capture_output=True, text=True, timeout=3)
            out = (subprocess.run(["dunstctl", "is-paused"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
            st = "on" if out == "true" else ("off" if out == "false" else "")
            return _act(f"Do not disturb {st}" if st else "Do not disturb toggled", silent=True)
        raise Problem("No notification daemon found (supported: omarchy-shell, swaync, mako, dunst)")

    if ctrl == "bluetooth":
        if act == "status":
            if shutil.which("bluetoothctl"):
                try:
                    show_out = subprocess.run(["bluetoothctl", "show"], capture_output=True, text=True, timeout=2.5).stdout or ""
                    if "Powered: no" in show_out:
                        return _ans("Bluetooth is off.")
                    conn_out = subprocess.run(["bluetoothctl", "devices", "Connected"], capture_output=True, text=True, timeout=2.5).stdout or ""
                    conn = [p[2].strip() for ln in conn_out.splitlines() if len(p := ln.strip().split(None, 2)) >= 3 and p[0] == "Device"]
                    if conn:
                        return _ans("Bluetooth is on, connected to " + ", ".join(conn[:4]) + ".")
                    if "Powered: yes" in show_out:
                        return _ans("Bluetooth is on, no devices connected.")
                except (OSError, subprocess.TimeoutExpired):
                    pass
            devs = _list_bluetooth_devices()
            return _ans("Paired Bluetooth devices: " + ", ".join(d["name"] for d in devs[:6]) + "." if devs else "No paired Bluetooth devices.")
        if act == "list":
            devs = _list_bluetooth_devices()
            return _ans("Paired Bluetooth devices: " + ", ".join(d["name"] for d in devs[:6]) + "." if devs else "No paired Bluetooth devices.")
        if act in ("on", "off") and not tgt:
            if dry:
                return _act(f"Would turn Bluetooth {act}")
            if shutil.which("omarchy-bluetooth-power"):
                _run_checked(["omarchy-bluetooth-power", act], f"Could not turn Bluetooth {act}", timeout=5, require_bin="omarchy-bluetooth-power")
            else:
                _run_checked(["bluetoothctl", "power", act], f"Could not turn Bluetooth {act}", timeout=5, require_bin="bluetoothctl")
            _notify_system_ui(icon="bluetooth", message=f"Bluetooth {act}", refresh_indicators=True)
            return _act(f"Bluetooth {act}")
        bt_act = "disconnect" if act == "disconnect" else "connect"
        hit = _match_bluetooth_device(_list_bluetooth_devices(), tgt)
        if not hit:
            raise Problem(f"No paired Bluetooth device matching {tgt or 'that'}")
        if dry:
            return _act(f"Would {bt_act} {hit['name']}")
        if shutil.which("omarchy-bluetooth-device"):
            _run_checked(["omarchy-bluetooth-device", bt_act, hit["mac"]], f"Could not {bt_act} {hit['name']}",
                         timeout=25, require_bin="omarchy-bluetooth-device")
        else:
            _run_checked(["bluetoothctl", bt_act, hit["mac"]], f"Could not {bt_act} {hit['name']}",
                         timeout=25, require_bin="bluetoothctl")
        verb = "Disconnected" if bt_act == "disconnect" else "Connected"
        _notify_system_ui(icon="bluetooth", message=f"{verb} {hit['name']}", refresh_indicators=True)
        return _act(f"Bluetooth · {verb} {hit['name']}")

    if ctrl in ("power", "power_profile"):
        if act == "status":
            active = _read_power_profile_fast()
            return _ans(f"Power profile is {active}." if active else "Could not read power profile.")
        if act == "list":
            profs, active = _power_profiles_info()
            if not profs:
                return _ans("No power profiles available.")
            return _ans("Power profiles: " + ", ".join(f"{p} (active)" if p == active else p for p in profs) + ".")
        prof = _normalize_power_profile(tgt or act)
        if not prof:
            raise Problem("Specify power profile: performance, balanced, or power-saver")
        if dry:
            return _act(f"Would set power profile to {prof}", silent=True)
        if shutil.which("omarchy-powerprofiles-set"):
            _run_checked(["omarchy-powerprofiles-set", "autodetect", prof], f"Could not set power profile to {prof}", timeout=5)
        elif shutil.which("powerprofilesctl"):
            _run_checked(["powerprofilesctl", "set", prof], f"Could not set power profile to {prof}", timeout=5)
        else:
            raise Problem("No power profile tool found (need omarchy-powerprofiles-set or powerprofilesctl)")
        _speculative_cache_invalidate("power_profile")
        return _act(f"Power · {prof}", silent=True)

    raise Problem(f"Unknown device control: {ctrl}")


def cmd_device(cfg, argv):
    """fogg device audio|mic|brightness|dnd|bluetooth [ACTION] [TARGET...]"""
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("Usage: fogg device audio [list|NAME] | mic [on|off|toggle|status] | "
              "brightness [up|down|N%|on|off|status] | dnd [on|off|toggle|status|dismiss] | "
              "bluetooth [list|on|off|connect NAME|disconnect NAME]")
        return 0
    ctrl, rest = argv[0].lower(), argv[1:]
    dry = bool(rest) and rest[0] in ("-n", "--dry-run")
    rest = rest[1:] if dry else rest
    if ctrl in ("audio", "audio_output"):
        act, tgt = (rest[0], "") if rest and rest[0] in ("list", "status") else ("", " ".join(rest).strip())
    elif ctrl == "bluetooth":
        act, tgt = (rest[0], " ".join(rest[1:]).strip()) if rest and rest[0] in ("list", "status", "on", "off", "connect", "disconnect") else ("connect", " ".join(rest).strip())
    elif ctrl == "brightness":
        act, tgt = (rest[0], " ".join(rest[1:]).strip()) if rest and rest[0] in ("up", "down", "on", "off", "status") else ("set", " ".join(rest).strip())
    else:
        act, tgt = (rest[0] if rest else "toggle"), " ".join(rest[1:]).strip()
    print(device_run(cfg, control=ctrl, action=act, target=tgt, dry=dry)["label"])
    return 0


# ---------------------------------------------------------- notes & timers --

def notes_path(cfg=None):
    custom = str(((cfg or {}).get("notes", {}) if isinstance(cfg, dict) else {}).get("path") or "").strip()
    return os.path.expanduser(custom) if custom else os.path.join(STATE_DIR, "notes.json")


def _notes_load(cfg=None):
    data = _read_json(notes_path(cfg), default=[])
    return [x for x in data if isinstance(x, dict) and x.get("text")] if isinstance(data, list) else []


def _notes_save(items, cfg=None):
    _write_json_atomic(notes_path(cfg), items, indent=2)


def notes_run(cfg, op="add", text="", query="", tag="", dry=False):
    """Add, search/list, delete, or clear personal scratchpad notes."""
    act = str(op or "add").strip().lower()
    if act in ("add", "save", "remember"):
        body = (text or query).strip()
        if not body:
            raise Problem("Tell me what to note down")
        entry = {"id": f"n{int(time.time() * 1000) % 10000000}", "text": body, "tag": tag.strip().lower(),
                 "created_at": time.time(), "created_str": time.strftime("%Y-%m-%d %H:%M")}
        if dry:
            return {"kind": "answer", "label": f"Would note: {body}", "note_id": entry["id"]}
        with locked("notes.lock"):
            items = _notes_load(cfg)
            items.append(entry)
            _notes_save(items, cfg)
        return _ans("Noted.", note_id=entry["id"])

    if act in ("list", "search", "recall", "get"):
        items, q, t = _notes_load(cfg), (query or text).strip().lower(), tag.strip().lower()
        if q or t:
            tokens = [tok for tok in q.split() if tok]
            matches = [it for it in reversed(items)
                       if (not t or it.get("tag", "").lower() == t)
                       and all(tok in f"{it.get('tag', '')} {it.get('text', '')}".lower() for tok in tokens)]
            if not matches:
                return _ans(f"No notes matching {query or tag}.")
            if len(matches) == 1:
                ans = matches[0]["text"]
                return _ans(ans if ans.endswith((".", "!", "?")) else ans + ".")
            return _ans("; ".join(m["text"].rstrip(".") for m in matches[:3]) + ".")
        if not items:
            return _ans("You have no saved notes.")
        recent = list(reversed(items))[:5]
        ans = (recent[0]["text"].rstrip(".") + "." if len(recent) == 1
               else f"{len(items)} notes; latest: " + "; ".join(m["text"].rstrip(".") for m in recent[:3]) + ".")
        return _ans(ans)

    if act in ("delete", "remove", "forget"):
        q = (query or text).strip().lower()
        with locked("notes.lock"):
            items = _notes_load(cfg)
            if not items:
                return _ans("You have no saved notes.")
            if not q or q in ("last", "latest"):
                kept, removed = items[:-1], [items[-1]]
            else:
                tokens = [tok for tok in q.split() if tok]
                kept, removed = [], []
                for it in items:
                    blob = f"{it.get('id', '')} {it.get('tag', '')} {it.get('text', '')}".lower()
                    (removed if all(tok in blob for tok in tokens) else kept).append(it)
            if not removed:
                return _ans(f"No note matching {query or text}.")
            if not dry:
                _notes_save(kept, cfg)
        return _ans("Deleted note." if len(removed) == 1 else f"Deleted {len(removed)} notes.")

    if act == "clear":
        if not dry:
            with locked("notes.lock"):
                _notes_save([], cfg)
        return _ans("Cleared all notes.")

    raise Problem(f"Unknown notes operation: {act}")


def cmd_notes(cfg, argv):
    """fogg notes list [QUERY] | add [--tag TAG] TEXT... | delete [QUERY] | clear"""
    what, rest = (argv[0], argv[1:]) if argv else ("list", [])
    if what in ("-h", "--help", "help"):
        print("Usage: fogg notes list [QUERY] | add [--tag TAG] TEXT... | delete [QUERY] | clear")
        return 0
    if what == "add":
        tag, words, it = "", [], iter(rest)
        for a in it:
            if not words and a in ("--tag", "-t"):
                tag = next(it, "")
            else:
                words.append(a)
        print(notes_run(cfg, op="add", text=" ".join(words).strip(), tag=tag)["label"])
        return 0
    if what in ("list", "search", "delete", "remove", "clear"):
        op = "list" if what in ("list", "search") else "delete" if what in ("delete", "remove") else "clear"
        print(notes_run(cfg, op=op, query=" ".join(rest).strip())["label"])
        return 0
    print("Usage: fogg notes list|add|delete|clear", file=sys.stderr)
    return 1


def timers_path():
    return os.path.join(STATE_DIR, "timers.json")


def _timers_load():
    return _bg_load(timers_path(), expire_field="ends_at")


def _timers_save(items):
    _write_json_atomic(timers_path(), items, indent=2)


def parse_duration_s(spec):
    """Parse spoken/CLI durations like '30s', '5m', '1h 30m', '2 minutes 15 seconds', 'half a minute'."""
    import re
    s = str(spec or "").strip().lower()
    if not s:
        raise Problem("No timer duration given")
    if "half a minute" in s or "half minute" in s:
        return 30
    if "half an hour" in s or "half hour" in s:
        return 1800
    s = re.sub(r"\b(?:an?|one)\s+(second|sec|minute|min|hour|hr)\b", r"1 \1", s)
    total, matched = 0.0, False
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", s):
        total += float(m.group(1)) * (3600.0 if m.group(2)[0] == "h" else 60.0 if m.group(2)[0] == "m" else 1.0)
        matched = True
    if not matched and re.fullmatch(r"\d+(?:\.\d+)?", s):
        total, matched = float(s), True
    secs = int(round(total))
    if not matched or secs < 1 or secs > 86400:
        raise Problem(f"Invalid timer duration: {spec}")
    return secs


def format_duration(seconds):
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts = ([f"{h} hour{'s' if h != 1 else ''}"] if h else []) + ([f"{m} minute{'s' if m != 1 else ''}"] if m else [])
    if sec or not parts:
        parts.append(f"{sec} second{'s' if sec != 1 else ''}")
    return " ".join(parts)


def timer_run(cfg, op="start", duration="", label="", dry=False):
    """Start, check remaining time on, or cancel spoken countdown timers."""
    act = str(op or "start").strip().lower()
    if act in ("status", "list", "check"):
        with locked("timers.lock"):
            items = _timers_load()
            _timers_save(items)
        q = label.strip().lower()
        if q:
            items = [t for t in items if q in str(t.get("label", "")).lower() or q == str(t.get("id", "")).lower()]
        if not items:
            return _ans(f"No active timer matching {label}." if q else "No active timers.")
        now_t = time.time()
        parts = [f"{(t.get('label') or format_duration(t.get('duration_s', 0)) + ' timer').strip()}: "
                 f"{format_duration(max(0, float(t.get('ends_at') or 0) - now_t))} left"
                 for t in sorted(items, key=lambda x: float(x.get("ends_at") or 0))[:4]]
        return _ans("; ".join(parts) + ".")

    if act in ("cancel", "stop", "delete"):
        q = (label or duration).strip().lower()
        stopped = _bg_cancel("timers.lock", timers_path(), _timers_load,
                             lambda t: not q or q in ("all", "*") or q == str(t.get("id", "")).lower()
                             or q in str(t.get("label", "")).lower(), dry=dry)
        if not stopped:
            return _ans("No matching timers to cancel.")
        if len(stopped) == 1:
            nm = stopped[0].get("label") or format_duration(stopped[0].get("duration_s", 0))
            return _ans(f"Cancelled {nm} timer.")
        return _ans(f"Cancelled {len(stopped)} timers.")

    secs, clean_lbl = parse_duration_s(duration), label.strip()
    dur_txt = format_duration(secs)
    tid = f"t{int(time.time() * 1000) % 10000000}"
    confirm = f"{clean_lbl.capitalize()} timer set for {dur_txt}." if clean_lbl else f"Timer set for {dur_txt}."
    if dry:
        return {"kind": "answer", "label": f"Would set timer: {confirm}", "timer_id": tid}
    now_t = time.time()
    entry = {"id": tid, "label": clean_lbl, "duration_s": secs, "created_at": now_t, "ends_at": now_t + secs, "pid": 0}
    _bg_spawn("timers.lock", timers_path(), _timers_load, entry, "_timer", "timers.log")
    return _ans(confirm, timer_id=tid)


def _cmd_timer_daemon(cfg, tid):
    if not tid:
        return 1
    while True:
        t = _bg_find("timers.lock", timers_path(), tid)
        if not t:
            return 0
        rem = float(t.get("ends_at") or 0) - time.time()
        if rem <= 0:
            _bg_remove("timers.lock", timers_path(), tid)
            lbl = str(t.get("label") or "").strip()
            msg = f"Time's up for {lbl}." if lbl else f"{format_duration(t.get('duration_s', 0)).capitalize()} timer is done."
            cue(cfg, "done")
            cmd_announce(cfg, [msg])
            return 0
        time.sleep(min(rem, 1.0))


def cmd_timer(cfg, argv):
    """fogg timer set DURATION [LABEL...] | status | cancel [LABEL|all]"""
    what, rest = (argv[0], argv[1:]) if argv else ("status", [])
    if what in ("-h", "--help", "help"):
        print("Usage: fogg timer set DURATION [LABEL...] | status | cancel [LABEL|all]")
        return 0
    if what in ("status", "list", "cancel"):
        print(timer_run(cfg, op="status" if what in ("status", "list") else "cancel", label=" ".join(rest).strip())["label"])
        return 0
    if what in ("set", "start"):
        dry = bool(rest) and rest[0] in ("-n", "--dry-run")
        rest = rest[1:] if dry else rest
        if not rest:
            print("Usage: fogg timer set DURATION [LABEL...]", file=sys.stderr)
            return 1
        print(timer_run(cfg, op="start", duration=rest[0], label=" ".join(rest[1:]).strip(), dry=dry)["label"])
        return 0
    print("Usage: fogg timer set|status|cancel", file=sys.stderr)
    return 1


# ----------------------------------------------------------- model route --

def _join_spoken_list(items):
    items = [str(x) for x in items if str(x)]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _model_availability_summary(cfg):
    """Return (ready_labels, needs_key_labels) across all configured providers."""
    p = _providers()
    cur_prov = provider_of(cfg)
    agy_ready = p._provider_ready_for_fallback(cfg, "antigravity", CONFIG_DIR, explicit=False, probe_local=False)
    ready, need_key = [], []
    for pid in p.PROVIDER_ORDER:
        spec = p.PROVIDERS[pid]
        lbl = spec["short_label"]
        if spec.get("is_cli"):
            cli_ready = p._provider_ready_for_fallback(cfg, pid, CONFIG_DIR, explicit=False, probe_local=False)
            if cli_ready or pid == cur_prov:
                ready.append("Antigravity (Gemini)" if pid == "antigravity" else lbl)
            continue
        ks = provider_key_status(cfg, pid)
        if not ks["needs_key"] or ks["configured"]:
            ready.append(lbl)
        else:
            need_key.append("Gemini API" if (pid == "gemini" and agy_ready) else lbl)
    return ready, need_key


def _paused_reason_phrase(paused, prov_label):
    kind = str((paused or {}).get("kind") or "").strip().lower()
    if kind == "quota":
        return f"{prov_label} hit its limit"
    if kind == "rate_limit":
        return f"{prov_label} is rate-limited"
    if kind == "auth":
        return f"{prov_label} needs sign-in"
    return f"{prov_label} is paused"


def model_run(cfg, op="", provider="", model="", target="", dry=False, turn_facts=None):
    """Voice route for checking, listing, or live-switching fogg's active LLM provider/model.

    Supports `target` = 'router' (default), 'harness' (agent tasks only), or 'both' so users
    can pair a fast router model (e.g. Haiku/Sonnet/Flash) with a heavier harness model.
    """
    p = _providers()
    op_low = str(op or "").strip().lower()
    prov_arg = str(provider or "").strip()
    model_arg = str(model or "").strip()
    tgt_raw = str(target or "").strip().lower()
    tgt = "harness" if tgt_raw in ("harness", "agent", "tasks", "task") else ("both" if tgt_raw == "both" else "router")
    if not op_low:
        op_low = "switch" if (prov_arg or model_arg) else "status"
    if op_low in ("use", "set", "change"):
        op_low = "switch"
    elif op_low in ("current", "active", "info"):
        op_low = "status"
    elif op_low in ("available", "providers", "models", "show"):
        op_low = "list"

    cur_prov = provider_of(cfg)
    cur_spec = provider_spec(cur_prov)
    cur_model = provider_default_model(cfg, cur_prov)
    eff = effective_model_status(cfg, primary=cur_prov, model=cur_model, probe_local=False)
    if not eff["fallback_active"] and isinstance(turn_facts, dict):
        tf_from = str(turn_facts.get("fallback_from") or "").strip()
        tf_prov = str(turn_facts.get("provider") or "").strip()
        if tf_from == cur_prov and tf_prov and tf_prov != cur_prov and tf_prov in p.PROVIDERS:
            tf_spec = provider_spec(tf_prov)
            tf_model = str(turn_facts.get("model") or "").strip() or provider_default_model(cfg, tf_prov)
            tf_reason = str(turn_facts.get("fallback_reason") or "").strip()
            paused_info = eff.get("paused")
            if paused_info is None and tf_reason:
                _, kind = p.classify_provider_cooldown_s(tf_reason)
                paused_info = {"provider": cur_prov, "reason": tf_reason, "kind": kind}
            eff = {
                **eff,
                "provider": tf_prov,
                "model": tf_model,
                "short_label": tf_spec["short_label"],
                "fallback_active": True,
                "fallback_from": cur_prov,
                "fallback_reason": tf_reason,
                "paused": paused_info,
            }
    eff_prov = eff["provider"]
    eff_spec = provider_spec(eff_prov)
    eff_model = eff["model"]

    hs = harness_settings(cfg)
    h_cfg = cfg.get("harness", {}) if isinstance(cfg, dict) else {}
    harness_split = bool(str(h_cfg.get("provider") or "").strip() or str(h_cfg.get("model") or "").strip()) and (
        hs["provider"] != cur_prov or hs["model"] != cur_model
    )
    h_eff = (
        effective_model_status(cfg, primary=hs["provider"], model=hs["model"], probe_local=False)
        if harness_split else eff
    )

    if op_low == "status":
        extra = ""
        if harness_split:
            if h_eff["fallback_active"]:
                if h_eff["provider"] != eff_prov or h_eff["model"] != eff_model:
                    h_eff_spec = provider_spec(h_eff["provider"])
                    h_desc = h_eff["model"] if h_eff["provider"] == eff_prov else f"{h_eff_spec['short_label']} {h_eff['model']}"
                    extra = f" Agent tasks are falling back to {h_desc}."
            else:
                h_spec = provider_spec(hs["provider"])
                h_desc = hs["model"] if hs["provider"] == eff_prov else f"{h_spec['short_label']} {hs['model']}"
                extra = f" Agent tasks use {h_desc}."
        if eff["fallback_active"]:
            why = _paused_reason_phrase(eff.get("paused"), cur_spec["short_label"])
            return _ans(
                f"Currently running on {eff_spec['short_label']} with {eff_model} as fallback because {why}.{extra}",
                model_provider=eff_prov,
                model_name=eff_model,
                configured_provider=cur_prov,
                configured_model=cur_model,
                fallback_from=cur_prov,
                harness_provider=h_eff["provider"],
                harness_model=h_eff["model"],
            )
        if eff.get("paused"):
            why = _paused_reason_phrase(eff.get("paused"), cur_spec["short_label"])
            return _ans(
                f"Configured for {cur_spec['short_label']} with {cur_model}, but {why} and no fallback is ready.{extra}",
                model_provider=cur_prov,
                model_name=cur_model,
                harness_provider=h_eff["provider"],
                harness_model=h_eff["model"],
            )
        return _ans(
            f"Currently using {cur_spec['short_label']} with {cur_model}.{extra}",
            model_provider=cur_prov,
            model_name=cur_model,
            harness_provider=h_eff["provider"],
            harness_model=h_eff["model"],
        )

    if op_low == "list":
        ready, need_key = _model_availability_summary(cfg)
        if eff["fallback_active"]:
            why = _paused_reason_phrase(eff.get("paused"), cur_spec["short_label"])
            parts = [f"Active is {eff_spec['short_label']} with {eff_model}, falling back because {why}."]
        else:
            parts = [f"Active is {cur_spec['short_label']} with {cur_model}."]
        if harness_split:
            if h_eff["fallback_active"]:
                if h_eff["provider"] != eff_prov or h_eff["model"] != eff_model:
                    parts.append(f"Agent tasks are falling back to {provider_spec(h_eff['provider'])['short_label']} with {h_eff['model']}.")
            else:
                parts.append(f"Agent tasks use {provider_spec(hs['provider'])['short_label']} with {hs['model']}.")
        if ready:
            parts.append(f"Ready now: {_join_spoken_list(ready)}.")
        if need_key:
            parts.append(f"Need an API key: {_join_spoken_list(need_key)}.")
        return _ans(" ".join(parts), model_provider=eff_prov, model_name=eff_model)

    res = p.resolve_provider_and_model(cfg, provider=prov_arg, model=model_arg, config_dir=CONFIG_DIR)
    if not res.get("ok"):
        ready, need_key = _model_availability_summary(cfg)
        q = res.get("query") or ""
        head = f"I don't have a {q} provider or model configured." if q else "Tell me which provider or model to switch to."
        parts = [head]
        if ready:
            parts.append(f"Ready now: {_join_spoken_list(ready)}.")
        if need_key:
            parts.append(f"Need an API key: {_join_spoken_list(need_key)}.")
        return _ans(" ".join(parts), model_provider=cur_prov, model_name=cur_model)

    target_prov = res["provider"]
    target_model = res["model"]
    effective_model = res["effective_model"]
    target_spec = provider_spec(target_prov)

    ks = provider_key_status(cfg, target_prov)
    if ks["needs_key"] and not ks["configured"]:
        _cli_prov, cli_installed, cli_ready = p.cli_sibling_status(cfg, target_prov)
        if cli_installed and not cli_ready:
            hint = p.cli_sibling_hint(cfg, target_prov)
            msg = f"{target_spec['label']} has no API key configured yet. {hint}"
        elif cli_ready:
            hint = p.cli_sibling_hint(cfg, target_prov)
            msg = f"{target_spec['label']} has no API key configured yet. Add one in Fogg Settings or run fogg model key set {target_prov} ({hint})."
        else:
            msg = f"{target_spec['label']} has no API key configured yet. Add one in Fogg Settings or run fogg model key set {target_prov}."
        return _ans(msg, model_provider=cur_prov, model_name=cur_model)

    if tgt == "harness":
        if target_prov == hs["provider"] and effective_model == hs["model"] and harness_split:
            return _ans(
                f"Agent tasks already use {target_spec['short_label']} with {effective_model}.",
                harness_provider=target_prov,
                harness_model=effective_model,
            )
        if dry:
            return _ans(
                f"Would switch agent tasks to {target_spec['short_label']} with {effective_model}.",
                harness_provider=target_prov,
                harness_model=effective_model,
            )
        update_config({
            ("harness", "provider"): target_prov if target_prov != cur_prov else "",
            ("harness", "model"): effective_model,
        })
        _harness_clear_session()
        return _ans(
            f"Switched agent tasks to {target_spec['short_label']} with {effective_model}.",
            model_switched=True,
            harness_provider=target_prov,
            harness_model=effective_model,
        )

    if target_prov == cur_prov and effective_model == cur_model and tgt != "both":
        return _ans(
            f"Already using {target_spec['short_label']} with {effective_model}.",
            model_provider=target_prov,
            model_name=effective_model,
        )

    if dry:
        return _ans(
            f"Would switch to {target_spec['short_label']} with {effective_model}.",
            model_provider=target_prov,
            model_name=effective_model,
        )

    updates = {("model", "provider"): target_prov, **harness_provider_switch_updates(cfg, target_prov)}
    if target_model:
        updates[(f"model.{target_prov}", "model")] = target_model
    if tgt == "both":
        updates[("harness", "provider")] = ""
        updates[("harness", "model")] = ""
    update_config(updates)
    clear_provider_cooldown(target_prov)
    _CLAUDE_ROUTER_POOL.close()
    _providers()._AGY_ROUTER_POOL.close()
    _harness_clear_session()
    return _ans(
        f"Switched to {target_spec['short_label']} with {effective_model}.",
        model_switched=True,
        model_provider=target_prov,
        model_name=effective_model,
    )


# ---------------------------------------------------------- omarchy desktop --

_OMARCHY_THEMES_CACHE = {"key": None, "themes": None}
_OMARCHY_FONTS_CACHE = {"key": None, "ts": 0.0, "fonts": None}


def _desktop_route_spec():
    return {
        "name": "desktop",
        "description": "Omarchy desktop: theme, wallpaper, font, bar, animations, stay-awake/idle, screensaver, touchpad.",
        "action": "desktop",
        "args": {
            "target": {
                "map": {
                    "theme": "theme",
                    "wallpaper": "wallpaper",
                    "font": "font",
                    "bar": "bar",
                    "animations": "animations",
                    "idle": "idle",
                    "screensaver": "screensaver",
                    "touchpad": "touchpad",
                },
            },
            "op": {
                "map": {
                    "set": "set",
                    "next": "next",
                    "random": "random",
                    "undo": "undo",
                    "list": "list",
                    "status": "status",
                    "toggle": "toggle",
                    "on": "on",
                    "off": "off",
                    "show": "show",
                    "hide": "hide",
                    "position": "position",
                    "background": "background",
                },
                "optional": True,
            },
            "value": {"description": "name, side, or style", "optional": True},
        },
    }


def _desktop_stat_sig(p):
    try:
        st = os.stat(p)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _theme_display_name(slug):
    """Match `omarchy-theme-list` display formatting (`tokyo-night` -> `Tokyo Night`)."""
    import re
    s = str(slug or "").strip()
    if not s:
        return ""
    if " " in s or any(c.isupper() for c in s):
        return s
    return re.sub(r"(^|-)([a-z])", lambda m: m.group(1) + m.group(2).upper(), s).replace("-", " ")


def _theme_norm(text):
    import re
    s = str(text or "").strip().lower()
    s = re.sub(r"[-_/]+", " ", s)
    s = re.sub(r"[^\w\s]", "", s, flags=re.UNICODE)
    return " ".join(s.split())


def omarchy_themes():
    """Dynamically discover installed Omarchy themes (stat-cached, zero hardcoding)."""
    import shutil
    import subprocess
    home = os.path.normpath(os.path.abspath(os.path.expanduser("~")))
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    user_dir = os.path.join(xdg_cfg, "omarchy", "themes")
    omarchy_path = os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy"
    sys_dir = os.path.join(omarchy_path, "themes")

    key = (user_dir, sys_dir, _desktop_stat_sig(user_dir), _desktop_stat_sig(sys_dir))
    if _OMARCHY_THEMES_CACHE["key"] == key and _OMARCHY_THEMES_CACHE["themes"] is not None:
        return list(_OMARCHY_THEMES_CACHE["themes"])

    slugs = set()
    avail_bin = shutil.which("omarchy-theme-available")
    for idx, base_dir in enumerate((user_dir, sys_dir)):
        try:
            with os.scandir(base_dir) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    try:
                        if not e.is_dir(follow_symlinks=True):
                            continue
                    except OSError:
                        continue
                    if idx == 1 and os.path.isfile(os.path.join(e.path, "hardware")):
                        if not avail_bin:
                            continue
                        try:
                            r = subprocess.run([avail_bin, e.name], capture_output=True, timeout=1.0)
                            if r.returncode != 0:
                                continue
                        except (OSError, subprocess.SubprocessError):
                            continue
                    slugs.add(e.name)
        except OSError:
            continue

    themes = []
    for slug in sorted(slugs, key=lambda s: s.lower()):
        name = _theme_display_name(slug)
        norm = _theme_norm(name)
        themes.append({
            "slug": slug,
            "name": name,
            "norm": norm,
            "compact": norm.replace(" ", ""),
        })
    _OMARCHY_THEMES_CACHE["key"] = key
    _OMARCHY_THEMES_CACHE["themes"] = tuple(themes)
    return themes


def omarchy_current_theme():
    """Return current Omarchy theme slug from state file, or empty string."""
    home = os.path.expanduser("~")
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    p = os.path.join(state_home, "omarchy", "current", "theme.name")
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def find_omarchy_theme(themes, wanted, *, strict=False):
    """Resolve a spoken theme name against discovered `omarchy_themes()`."""
    import difflib
    q = _theme_norm(wanted)
    if not q or not themes:
        return None
    q_comp = q.replace(" ", "")

    # 1. Exact match on slug, normalized display name, or compact form.
    for t in themes:
        if q in (t["norm"], t["slug"].lower()) or q_comp == t["compact"]:
            return t

    # 2. Unambiguous word-prefix / prefix match (e.g. "tokyo" -> "Tokyo Night").
    if len(q) >= 3:
        wp = [t for t in themes if t["norm"].startswith(q + " ")]
        if len(wp) == 1:
            return wp[0]
        if len(wp) > 1:
            return None
        pf = [t for t in themes if t["norm"].startswith(q) or t["compact"].startswith(q_comp)]
        if len(pf) == 1:
            return pf[0]

    if strict:
        return None

    # 3. Close fuzzy match for minor STT typos (LLM-routed `desktop` only).
    by_norm = {t["norm"]: t for t in themes}
    close = difflib.get_close_matches(q, list(by_norm), n=1, cutoff=0.72)
    return by_norm[close[0]] if close else None


def omarchy_fonts():
    """Dynamically discover installed Omarchy monospace fonts (stat-cached)."""
    import shutil
    import subprocess
    home = os.path.expanduser("~")
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    dirs = (
        os.path.join(xdg_data, "fonts"),
        "/usr/local/share/fonts",
        "/usr/share/fonts",
    )
    key = tuple((d, _desktop_stat_sig(d)) for d in dirs)
    now = time.monotonic()
    if (
        _OMARCHY_FONTS_CACHE["key"] == key
        and _OMARCHY_FONTS_CACHE["fonts"] is not None
        and (now - _OMARCHY_FONTS_CACHE["ts"]) < 60.0
    ):
        return list(_OMARCHY_FONTS_CACHE["fonts"])

    fonts = []
    list_bin = shutil.which("omarchy-font-list")
    if list_bin:
        try:
            r = subprocess.run([list_bin], capture_output=True, text=True, timeout=3.0)
            if r.returncode == 0:
                fonts = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        except (OSError, subprocess.SubprocessError):
            fonts = []
    _OMARCHY_FONTS_CACHE["key"] = key
    _OMARCHY_FONTS_CACHE["ts"] = now
    _OMARCHY_FONTS_CACHE["fonts"] = tuple(fonts)
    return fonts


def find_omarchy_font(fonts, wanted, *, strict=False):
    """Resolve a spoken font name (e.g. 'JetBrains Mono' -> 'JetBrainsMono Nerd Font')."""
    import difflib
    q = _theme_norm(wanted)
    if not q or not fonts:
        return None
    q_comp = q.replace(" ", "")
    entries = []
    for f in fonts:
        nf = _theme_norm(f)
        entries.append((f, nf, nf.replace(" ", "")))

    for raw, nf, cf in entries:
        if q == nf or q_comp == cf:
            return raw

    if len(q_comp) >= 3:
        wp = [raw for raw, nf, _cf in entries if nf.startswith(q + " ")]
        if len(wp) == 1:
            return wp[0]
        cp = [raw for raw, _nf, cf in entries if cf.startswith(q_comp)]
        if len(cp) == 1:
            return cp[0]

    if strict:
        return None

    by_comp = {cf: raw for raw, _nf, cf in entries}
    close = difflib.get_close_matches(q_comp, list(by_comp), n=1, cutoff=0.72)
    return by_comp[close[0]] if close else None


def _desktop_prev_theme_path():
    return os.path.join(RUN, "prev_theme")


def _desktop_save_prev_theme(slug):
    if not slug or not RUN:
        return
    try:
        os.makedirs(RUN, mode=0o700, exist_ok=True)
        with open(_desktop_prev_theme_path(), "w", encoding="utf-8") as fh:
            fh.write(slug.strip() + "\n")
    except OSError:
        pass


def _desktop_read_prev_theme():
    try:
        with open(_desktop_prev_theme_path(), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _desktop_stay_awake_enabled():
    """Return True when Omarchy Stay Awake is active, False when idle locking is
    enabled, or None when the state cannot be verified (callers must fail closed)."""
    import json
    import subprocess
    try:
        r = subprocess.run(["omarchy-toggle-idle", "status"], capture_output=True, text=True, timeout=2.0)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
                return data["enabled"]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _desktop_idle_plan(op="", value="", *, stay_awake=None):
    """Resolve a `desktop` `idle` call to `(mode, cmd, label, disables_idle_lock)`.

    Shared by `classify_risky_action()` and `desktop_run()`. Fails closed: any
    explicit Stay Awake enablement or toggle whose current state is not confirmed
    as already active (`stay_awake is True`) marks `disables_idle_lock=True`.
    Toggling off an already-active Stay Awake pins the command to `allow-idle`
    so a TOCTOU race cannot accidentally enable Stay Awake without confirmation.
    """
    op_n = str(op or "").strip().lower()
    val_n = str(value or "").strip().lower()
    if op_n == "status":
        return "status", ["omarchy-toggle-idle", "status"], "Idle · status", False
    if op_n in ("on", "show") or val_n in ("stay-awake", "stay awake", "awake"):
        return "stay-awake", ["omarchy-toggle-idle", "stay-awake"], "Stay awake · on", True
    if op_n in ("off", "hide") or val_n in ("allow-idle", "allow idle", "idle"):
        return "allow-idle", ["omarchy-toggle-idle", "allow-idle"], "Stay awake · off", False
    active = _desktop_stay_awake_enabled() if stay_awake is None else stay_awake
    if active is True:
        return "allow-idle", ["omarchy-toggle-idle", "allow-idle"], "Stay awake · off", False
    if active is False:
        return "stay-awake", ["omarchy-toggle-idle", "stay-awake"], "Stay awake · on", True
    return "toggle", ["omarchy-toggle-idle", "toggle"], "Idle · toggled", True


def desktop_run(cfg, *, target="", op="", value="", dry=False, confirmed=False):
    """Execute native Omarchy desktop controls (theme, wallpaper, font, bar, toggles)."""
    import json
    import random
    import shutil
    import subprocess

    tgt = str(target or "").strip().lower()
    op_n = str(op or "").strip().lower()
    val = str(value or "").strip()

    if tgt == "theme":
        if op_n == "status":
            cur = omarchy_current_theme()
            return _ans(f"Current theme is {_theme_display_name(cur)}." if cur else "Current theme is unknown.")
        themes = omarchy_themes()
        if op_n == "list":
            if not themes:
                return _ans("No Omarchy themes found.")
            cur = omarchy_current_theme()
            cur_note = f", currently {_theme_display_name(cur)}" if cur else ""
            sample = ", ".join(t["name"] for t in themes[:6])
            more = f", and {len(themes) - 6} more" if len(themes) > 6 else ""
            return _ans(f"{len(themes)} themes installed{cur_note}: {sample}{more}.")
        if op_n == "undo":
            prev = _desktop_read_prev_theme()
            if not prev:
                raise Problem("No previous theme to switch back to.")
            chosen = find_omarchy_theme(themes, prev, strict=False) or {
                "slug": prev, "name": _theme_display_name(prev),
            }
        elif op_n == "next":
            if not themes:
                raise Problem("No Omarchy themes found.")
            cur = omarchy_current_theme()
            cur_idx = next((i for i, t in enumerate(themes) if t["slug"] == cur), -1)
            chosen = themes[(cur_idx + 1) % len(themes)]
        elif op_n == "random":
            if not themes:
                raise Problem("No Omarchy themes found.")
            cur = omarchy_current_theme()
            pool = [t for t in themes if t["slug"] != cur] or themes
            chosen = random.choice(pool)
        else:
            if not val:
                raise Problem("Tell me which theme to switch to.")
            chosen = find_omarchy_theme(themes, val, strict=False)
            if not chosen:
                raise Problem(f"No theme called {val}.")
        cmd = ["omarchy-theme-set", chosen["slug"]]
        if not dry:
            cur = omarchy_current_theme()
            if cur and cur != chosen["slug"]:
                _desktop_save_prev_theme(cur)
            run_command(cmd)
        return {"label": f"Theme · {chosen['name']}", "kind": "action", "command": cmd, "silent": True}

    if tgt == "wallpaper":
        cmd = ["omarchy-theme-bg-next"]
        if not dry:
            run_command(cmd)
        return {"label": "Next wallpaper", "kind": "action", "command": cmd, "silent": True}

    if tgt == "font":
        if op_n == "status":
            cur_bin = shutil.which("omarchy-font-current")
            if cur_bin:
                try:
                    r = subprocess.run([cur_bin], capture_output=True, text=True, timeout=2.0)
                    out = (r.stdout or "").strip()
                    if r.returncode == 0 and out:
                        return _ans(f"Current font is {out}.")
                except (OSError, subprocess.SubprocessError):
                    pass
            return _ans("Could not read current font.")
        fonts = omarchy_fonts()
        if op_n == "list":
            if not fonts:
                return _ans("No monospace fonts found.")
            return _ans("Installed fonts: " + ", ".join(fonts[:8]) + ".")
        if not val:
            raise Problem("Tell me which font to set.")
        chosen = find_omarchy_font(fonts, val, strict=False)
        if not chosen:
            raise Problem(f"No monospace font matching {val}.")
        cmd = ["omarchy-font-set", chosen]
        if not dry:
            run_command(cmd)
        return {"label": f"Font · {chosen}", "kind": "action", "command": cmd, "silent": True}

    if tgt == "bar":
        val_low = val.lower()
        if op_n == "position" or val_low in ("top", "bottom", "left", "right"):
            side = val_low if val_low in ("top", "bottom", "left", "right") else ""
            if not side:
                raise Problem("Tell me where to move the bar: top, bottom, left, or right.")
            cmd = ["omarchy-bar", "position", side]
            if not dry:
                run_command(cmd)
            return {"label": f"Bar · {side}", "kind": "action", "command": cmd, "silent": True}
        if op_n == "background" or val_low in ("opaque", "glassy", "transparent", "none", "cycle"):
            style = "glassy" if val_low == "transparent" else (val_low or "cycle")
            if style not in ("opaque", "glassy", "none", "cycle"):
                raise Problem("Bar background must be opaque, glassy, none, or cycle.")
            cmd = ["omarchy-bar", "background", style]
            if not dry:
                run_command(cmd)
            return {"label": f"Bar · {style}", "kind": "action", "command": cmd, "silent": True}
        # Note: `omarchy-toggle-bar on` sets `bar-off` (hides bar); `off` shows bar.
        if op_n in ("hide", "off"):
            cmd, lbl = ["omarchy-toggle-bar", "on"], "Bar · hidden"
        elif op_n in ("show", "on"):
            cmd, lbl = ["omarchy-toggle-bar", "off"], "Bar · shown"
        else:
            cmd, lbl = ["omarchy-toggle-bar", "toggle"], "Bar · toggled"
        if not dry:
            run_command(cmd)
        return {"label": lbl, "kind": "action", "command": cmd, "silent": True}

    if tgt == "animations":
        arg = "on" if op_n in ("on", "show") else ("off" if op_n in ("off", "hide") else "toggle")
        cmd = ["omarchy-toggle-animations", arg]
        if not dry:
            run_command(cmd)
        return {"label": f"Animations · {arg}", "kind": "action", "command": cmd, "silent": True}

    if tgt == "idle":
        if op_n == "status":
            active = _desktop_stay_awake_enabled()
            if active is True:
                return _ans("Stay awake is on.")
            if active is False:
                return _ans("Normal idle is on.")
            return _ans("Could not read idle state.")
        _mode, cmd, lbl, disables_idle_lock = _desktop_idle_plan(op_n, val)
        if disables_idle_lock and not dry and not confirmed and safety_settings(cfg)["confirm_destructive"]:
            raise Problem("Enabling Stay Awake requires confirmation.")
        if not dry:
            run_command(cmd)
        return {"label": lbl, "kind": "action", "command": cmd, "silent": True}

    if tgt == "screensaver":
        cmd = ["omarchy-toggle-screensaver"]
        if not dry:
            run_command(cmd)
        return {"label": "Screensaver · toggled", "kind": "action", "command": cmd, "silent": True}

    if tgt == "touchpad":
        arg = "on" if op_n in ("on", "show") else ("off" if op_n in ("off", "hide") else "toggle")
        tp_bin = "omarchy-device-touchpad" if shutil.which("omarchy-device-touchpad") else "omarchy-toggle-touchpad"
        cmd = [tp_bin, arg]
        if not dry:
            run_command(cmd)
        return {"label": f"Touchpad · {arg}", "kind": "action", "command": cmd, "silent": True}

    raise Problem(f"Unknown desktop target: {target!r}")


# ----------------------------------------- direct volume, nightlight & power --

def _notify_system_ui_async(icon=None, message=None, refresh_indicators=False):
    """Fire-and-forget desktop OSD / indicator refresh so fast controls never block."""
    import shutil, subprocess
    if icon and message and shutil.which("omarchy-osd"):
        try:
            subprocess.Popen(
                ["omarchy-osd", "-i", str(icon), "-m", str(message)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass
    if refresh_indicators and shutil.which("omarchy-shell"):
        try:
            subprocess.Popen(
                ["omarchy-shell", "-q", "omarchy.indicators", "refresh"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass


def _power_profiles_info():
    """Return `(profiles_list, active_profile)` via `omarchy-powerprofiles-list` or `powerprofilesctl`."""
    import shutil, subprocess
    if shutil.which("omarchy-powerprofiles-list"):
        try:
            r = subprocess.run(
                ["omarchy-powerprofiles-list", "--active-state"],
                capture_output=True, text=True, timeout=3.0,
            )
            if r.returncode == 0 and r.stdout.strip():
                profs, active = [], ""
                for ln in r.stdout.splitlines():
                    parts = ln.strip().split("\t")
                    if not parts or not parts[0]:
                        continue
                    profs.append(parts[0].strip())
                    if len(parts) > 1 and parts[1].strip() == "1":
                        active = parts[0].strip()
                return profs, active
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("powerprofilesctl"):
        profs, active = [], ""
        try:
            gr = subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True, timeout=2.0)
            if gr.returncode == 0:
                active = (gr.stdout or "").strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            lr = subprocess.run(["powerprofilesctl", "list"], capture_output=True, text=True, timeout=2.0)
            if lr.returncode == 0:
                for ln in (lr.stdout or "").splitlines():
                    s = ln.strip()
                    if s.endswith(":") and not s.startswith(("CpuDriver", "PlatformDriver", "Degraded")):
                        is_act = s.startswith("*")
                        name = s.lstrip("* ").rstrip(":").strip()
                        if name and " " not in name:
                            profs.append(name)
                            if is_act and not active:
                                active = name
        except (OSError, subprocess.TimeoutExpired):
            pass
        return profs, active
    return [], ""


def _normalize_power_profile(raw):
    s = " ".join(str(raw or "").strip().lower().replace("_", "-").split())
    if s in ("performance", "perf", "max", "high", "fast", "boost"):
        return "performance"
    if s in ("balanced", "balance", "normal", "default", "medium"):
        return "balanced"
    if s in ("power-saver", "power saver", "powersaver", "saver", "eco", "low", "battery", "battery saver"):
        return "power-saver"
    return ""


def volume_run(cfg, change="", value="", dry=False):
    """Direct PipeWire/PulseAudio volume control (`wpctl` preferred, `pactl` fallback) + async OSD."""
    import re, shutil, subprocess
    ch_raw = str(change or "").strip().lower()
    val_raw = str(value or "").strip()

    aliases = {
        "raise": "up", "louder": "up", "increase": "up", "higher": "up", "+": "up",
        "lower": "down", "quieter": "down", "softer": "down", "decrease": "down", "-": "down",
        "mute-toggle": "toggle", "mute_toggle": "toggle",
        "get": "status", "check": "status", "level": "status",
    }
    act = aliases.get(ch_raw, ch_raw)
    if not act and val_raw:
        act = "set"
    elif act and re.fullmatch(r"\d+\s*%?", act):
        val_raw = act
        act = "set"

    if act == "status":
        vol, muted, _backend = _default_sink_state()
        if vol is None:
            return _ans("Could not read volume.")
        pct = int(round(vol * 100))
        return _ans(f"Volume muted ({pct}%)." if muted else f"Volume {pct}%.")

    num_m = re.search(r"(\d+)", val_raw)
    num = int(num_m.group(1)) if num_m else None

    if act not in ("up", "down", "set", "mute", "unmute", "toggle"):
        raise Problem(f"Unknown volume action: {change!r}")

    if act == "set":
        if num is None:
            raise Problem("Specify a volume percentage between 0 and 100")
        pct_target = max(0, min(100, num))
        label = f"Volume · {pct_target}%"
    elif act == "up":
        step = max(1, min(100, num)) if num is not None else 5
        label = f"Volume · +{step}%"
    elif act == "down":
        step = max(1, min(100, num)) if num is not None else 5
        label = f"Volume · -{step}%"
    elif act == "mute":
        label = "Volume · muted"
    elif act == "unmute":
        label = "Volume · unmuted"
    else:
        label = "Volume · toggled"

    if dry:
        return _act(f"Would set {label.lower()}", silent=True)

    use_wpctl = bool(shutil.which("wpctl"))
    use_pactl = (not use_wpctl) and bool(shutil.which("pactl"))
    if not use_wpctl and not use_pactl:
        raise Problem("No volume control tool found (need wpctl or pactl)")

    if use_wpctl:
        if act == "up":
            argv = ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{step}%+"]
        elif act == "down":
            argv = ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{step}%-"]
        elif act == "set":
            argv = ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{pct_target}%"]
        elif act == "mute":
            argv = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"]
        elif act == "unmute":
            argv = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"]
        else:
            argv = ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]
    else:
        if act == "up":
            cur_v, _cur_m, _ = _default_sink_state()
            if cur_v is not None:
                clamped = min(100, int(round(cur_v * 100)) + step)
                argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"]
            else:
                argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"+{step}%"]
        elif act == "down":
            argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"-{step}%"]
        elif act == "set":
            argv = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct_target}%"]
        elif act == "mute":
            argv = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"]
        elif act == "unmute":
            argv = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"]
        else:
            argv = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"]

    _run_checked(argv, "Could not adjust volume", timeout=3)

    if act == "mute":
        _notify_system_ui_async(icon="volume-muted", message="Volume muted", refresh_indicators=True)
    elif act == "set":
        icon = "volume-muted" if pct_target == 0 else ("volume-low" if pct_target <= 33 else "volume-medium" if pct_target <= 66 else "volume-high")
        _notify_system_ui_async(icon=icon, message=f"Volume {pct_target}%", refresh_indicators=True)
    else:
        vol_now, muted_now, _ = _default_sink_state()
        if muted_now:
            _notify_system_ui_async(icon="volume-muted", message="Volume muted", refresh_indicators=True)
        elif vol_now is not None:
            p = int(round(vol_now * 100))
            icon = "volume-muted" if p == 0 else ("volume-low" if p <= 33 else "volume-medium" if p <= 66 else "volume-high")
            _notify_system_ui_async(icon=icon, message=f"Volume {p}%", refresh_indicators=True)
        else:
            _notify_system_ui_async(refresh_indicators=True)

    return _act(label, silent=True)


def _nightlight_status():
    """Return `(enabled_bool_or_None, temp_or_None)` via `omarchy-toggle-nightlight --status` or process fallback."""
    import json, shutil, subprocess
    if shutil.which("omarchy-toggle-nightlight"):
        try:
            r = subprocess.run(
                ["omarchy-toggle-nightlight", "--status"],
                capture_output=True, text=True, timeout=2.0,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                data = json.loads(r.stdout)
                if isinstance(data, dict) and isinstance(data.get("enabled"), bool):
                    return data["enabled"], data.get("temperature")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    if shutil.which("pgrep"):
        for proc_name in ("hyprsunset", "gammastep"):
            try:
                if subprocess.run(["pgrep", "-x", proc_name], capture_output=True, timeout=1.5).returncode == 0:
                    return True, None
            except (OSError, subprocess.TimeoutExpired):
                pass
        return False, None
    return None, None


def nightlight_run(cfg, state="", dry=False):
    """Idempotent warm screen night light control (`on`/`off`/`toggle`/`status`)."""
    st = str(state or "toggle").strip().lower()
    st = {"enable": "on", "disable": "off", "check": "status", "get": "status"}.get(st, st or "toggle")

    if st == "status":
        enabled, _temp = _nightlight_status()
        if enabled is True:
            return _ans("Night light is on.")
        if enabled is False:
            return _ans("Night light is off.")
        return _ans("Could not read night light status.")

    if st in ("on", "off"):
        want_on = (st == "on")
        enabled, _temp = _nightlight_status()
        if enabled is not None and enabled == want_on:
            return _act(f"Night light · {st}", silent=True)
        if dry:
            return _act(f"Would turn night light {st}", silent=True)
        run_command(["omarchy-toggle-nightlight"])
        return _act(f"Night light · {st}", silent=True)

    if st == "toggle":
        if dry:
            return _act("Would toggle night light", silent=True)
        run_command(["omarchy-toggle-nightlight"])
        return _act("Night light · toggled", silent=True)

    raise Problem(f"Unknown night light state: {state!r}")


# ------------------------------------------- instant offline local queries --

_TZ_CITY_MAP = {
    "tokyo": ("Tokyo", "Asia/Tokyo"),
    "japan": ("Tokyo", "Asia/Tokyo"),
    "jst": ("Tokyo", "Asia/Tokyo"),
    "london": ("London", "Europe/London"),
    "uk": ("London", "Europe/London"),
    "gmt": ("London", "Europe/London"),
    "bst": ("London", "Europe/London"),
    "new york": ("New York", "America/New_York"),
    "nyc": ("New York", "America/New_York"),
    "boston": ("Boston", "America/New_York"),
    "miami": ("Miami", "America/New_York"),
    "est": ("New York", "America/New_York"),
    "edt": ("New York", "America/New_York"),
    "eastern": ("New York", "America/New_York"),
    "san francisco": ("San Francisco", "America/Los_Angeles"),
    "sf": ("San Francisco", "America/Los_Angeles"),
    "seattle": ("Seattle", "America/Los_Angeles"),
    "pst": ("San Francisco", "America/Los_Angeles"),
    "pdt": ("San Francisco", "America/Los_Angeles"),
    "pacific": ("San Francisco", "America/Los_Angeles"),
    "los angeles": ("Los Angeles", "America/Los_Angeles"),
    "la": ("Los Angeles", "America/Los_Angeles"),
    "chicago": ("Chicago", "America/Chicago"),
    "cst": ("Chicago", "America/Chicago"),
    "cdt": ("Chicago", "America/Chicago"),
    "central": ("Chicago", "America/Chicago"),
    "denver": ("Denver", "America/Denver"),
    "mst": ("Denver", "America/Denver"),
    "mdt": ("Denver", "America/Denver"),
    "mountain": ("Denver", "America/Denver"),
    "berlin": ("Berlin", "Europe/Berlin"),
    "germany": ("Berlin", "Europe/Berlin"),
    "munich": ("Munich", "Europe/Berlin"),
    "cet": ("Berlin", "Europe/Berlin"),
    "cest": ("Berlin", "Europe/Berlin"),
    "paris": ("Paris", "Europe/Paris"),
    "france": ("Paris", "Europe/Paris"),
    "amsterdam": ("Amsterdam", "Europe/Amsterdam"),
    "netherlands": ("Amsterdam", "Europe/Amsterdam"),
    "stockholm": ("Stockholm", "Europe/Stockholm"),
    "sweden": ("Stockholm", "Europe/Stockholm"),
    "oslo": ("Oslo", "Europe/Oslo"),
    "norway": ("Oslo", "Europe/Oslo"),
    "copenhagen": ("Copenhagen", "Europe/Copenhagen"),
    "denmark": ("Copenhagen", "Europe/Copenhagen"),
    "vilnius": ("Vilnius", "Europe/Vilnius"),
    "lithuania": ("Vilnius", "Europe/Vilnius"),
    "helsinki": ("Helsinki", "Europe/Helsinki"),
    "finland": ("Helsinki", "Europe/Helsinki"),
    "eet": ("Helsinki", "Europe/Helsinki"),
    "eest": ("Helsinki", "Europe/Helsinki"),
    "warsaw": ("Warsaw", "Europe/Warsaw"),
    "poland": ("Warsaw", "Europe/Warsaw"),
    "zurich": ("Zurich", "Europe/Zurich"),
    "madrid": ("Madrid", "Europe/Madrid"),
    "rome": ("Rome", "Europe/Rome"),
    "dublin": ("Dublin", "Europe/Dublin"),
    "lisbon": ("Lisbon", "Europe/Lisbon"),
    "sydney": ("Sydney", "Australia/Sydney"),
    "melbourne": ("Melbourne", "Australia/Melbourne"),
    "australia": ("Sydney", "Australia/Sydney"),
    "singapore": ("Singapore", "Asia/Singapore"),
    "dubai": ("Dubai", "Asia/Dubai"),
    "uae": ("Dubai", "Asia/Dubai"),
    "mumbai": ("Mumbai", "Asia/Kolkata"),
    "delhi": ("Delhi", "Asia/Kolkata"),
    "india": ("Mumbai", "Asia/Kolkata"),
    "ist": ("Mumbai", "Asia/Kolkata"),
    "seoul": ("Seoul", "Asia/Seoul"),
    "korea": ("Seoul", "Asia/Seoul"),
    "kst": ("Seoul", "Asia/Seoul"),
    "hong kong": ("Hong Kong", "Asia/Hong_Kong"),
    "taipei": ("Taipei", "Asia/Taipei"),
    "bangkok": ("Bangkok", "Asia/Bangkok"),
    "toronto": ("Toronto", "America/Toronto"),
    "vancouver": ("Vancouver", "America/Vancouver"),
    "sao paulo": ("São Paulo", "America/Sao_Paulo"),
    "utc": ("UTC", "UTC"),
    "zulu": ("UTC", "UTC"),
}


def _fmt_local_num(val, decimals=4):
    """Format a float/int cleanly without trailing .0 noise."""
    if abs(val - round(val)) < 1e-9 and abs(val) < 1e15:
        return str(int(round(val)))
    s = f"{val:.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _local_tz_answer(target):
    import datetime, re
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    raw = str(target or "").strip()
    if not raw:
        raise Problem("Specify a city or timezone")
    norm = re.sub(r"[^\w\s/+-]", "", raw.lower())
    norm = " ".join(norm.split())
    hit = _TZ_CITY_MAP.get(norm)
    if hit:
        disp, iana = hit
        try:
            dt = datetime.datetime.now(ZoneInfo(iana))
        except ZoneInfoNotFoundError:
            raise Problem(f"Timezone data unavailable for {disp}") from None
        if disp == "UTC":
            return _ans(f"It's {dt.strftime('%H:%M')} UTC.")
        return _ans(f"It's {dt.strftime('%H:%M')} in {disp}.")
    try:
        dt = datetime.datetime.now(ZoneInfo(raw))
        disp = raw.rsplit("/", 1)[-1].replace("_", " ")
        return _ans(f"It's {dt.strftime('%H:%M')} in {disp}.")
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise Problem(f"Unknown timezone or city: {raw}") from None


def _local_battery_answer():
    """Read battery percentage and state directly from Linux sysfs (<0.5 ms, 0 subprocesses)."""
    base = "/sys/class/power_supply"
    bats = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        names = []
    for name in names:
        p = os.path.join(base, name)
        cap_path = os.path.join(p, "capacity")
        if not name.startswith("BAT"):
            try:
                with open(os.path.join(p, "type"), encoding="utf-8") as fh:
                    if fh.read().strip().lower() != "battery":
                        continue
            except OSError:
                continue
        if not os.path.isfile(cap_path):
            continue
        try:
            with open(cap_path, encoding="utf-8") as fh:
                cap = int(fh.read().strip())
        except (OSError, ValueError):
            continue
        status = ""
        try:
            with open(os.path.join(p, "status"), encoding="utf-8") as fh:
                status = fh.read().strip().lower()
        except OSError:
            pass
        bats.append((cap, status))
    if not bats:
        return _ans("On AC power, no battery.")
    if len(bats) == 1:
        cap, status = bats[0]
        if status and status != "unknown":
            return _ans(f"Battery {cap}%, {status}.")
        return _ans(f"Battery {cap}%.")
    avg_cap = int(round(sum(c for c, _ in bats) / len(bats)))
    st = next((s for _, s in bats if s in ("charging", "discharging")), bats[0][1])
    return _ans(f"Battery {avg_cap}%, {st}." if st else f"Battery {avg_cap}%.")


def _safe_eval_math(expr):
    """Strict AST-based arithmetic evaluator (ONLY numeric literals and safe math operators; NEVER eval)."""
    import ast, math, re
    s = str(expr or "").strip().rstrip("?.! ")
    if not s:
        raise Problem("No math expression given")
    # Strip thousands commas between digits (e.g. 1,200 -> 1200)
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    s = s.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-").replace("^", "**")
    # Spoken percentage: "15% of 240" or "15 percent of 240"
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+([+-]?\d+(?:\.\d+)?|\([^()]+\))",
        r"((\1) / 100) * (\2)",
        s,
        flags=re.I,
    )
    # Spoken word operators
    for pat, repl in (
        (r"\bmultiplied\s+by\b", "*"),
        (r"\bdivided\s+by\b", "/"),
        (r"\bto\s+the\s+power\s+of\b", "**"),
        (r"\bsquared\b", "** 2"),
        (r"\bcubed\b", "** 3"),
        (r"\bplus\b", "+"),
        (r"\bminus\b", "-"),
        (r"\btimes\b", "*"),
        (r"\bover\b", "/"),
        (r"\b(?:modulo|mod)\b", "%"),
    ):
        s = re.sub(pat, f" {repl} ", s, flags=re.I)
    s = " ".join(s.split())
    if len(s) > 200:
        raise Problem("Math expression is too long")
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError:
        raise Problem(f"Could not parse math expression: {expr}") from None

    nodes = list(ast.walk(tree))
    if len(nodes) > 64:
        raise Problem("Math expression is too complex")

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise Problem("Only numeric literals are allowed")
            return node.value
        if isinstance(node, ast.UnaryOp):
            operand = _eval(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.USub):
                return -operand
            raise Problem("Unsupported unary operator")
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                if right == 0:
                    raise Problem("Cannot divide by zero")
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                if right == 0:
                    raise Problem("Cannot divide by zero")
                return left // right
            if isinstance(node.op, ast.Mod):
                if right == 0:
                    raise Problem("Cannot divide by zero")
                return left % right
            if isinstance(node.op, ast.Pow):
                if left == 0 and right < 0:
                    raise Problem("Cannot raise zero to a negative power")
                if abs(right) > 100 or (abs(left) > 1e9 and abs(right) > 2):
                    raise Problem("Exponent too large")
                return left ** right
            raise Problem("Unsupported math operator")
        raise Problem("Unsupported expression element")

    try:
        val = _eval(tree)
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            raise Problem("Math result is not finite")
    except (OverflowError, ValueError):
        raise Problem("Result overflowed") from None
    except ZeroDivisionError:
        raise Problem("Cannot divide by zero") from None
    return val


_UNIT_DIST = {
    "mm": ("mm", 0.001), "millimeter": ("mm", 0.001), "millimeters": ("mm", 0.001), "millimetre": ("mm", 0.001), "millimetres": ("mm", 0.001),
    "cm": ("cm", 0.01), "centimeter": ("cm", 0.01), "centimeters": ("cm", 0.01), "centimetre": ("cm", 0.01), "centimetres": ("cm", 0.01),
    "m": ("m", 1.0), "meter": ("m", 1.0), "meters": ("m", 1.0), "metre": ("m", 1.0), "metres": ("m", 1.0),
    "km": ("km", 1000.0), "kilometer": ("km", 1000.0), "kilometers": ("km", 1000.0), "kilometre": ("km", 1000.0), "kilometres": ("km", 1000.0),
    "in": ("in", 0.0254), "inch": ("in", 0.0254), "inches": ("in", 0.0254),
    "ft": ("ft", 0.3048), "foot": ("ft", 0.3048), "feet": ("ft", 0.3048),
    "yd": ("yd", 0.9144), "yard": ("yd", 0.9144), "yards": ("yd", 0.9144),
    "mi": ("miles", 1609.344), "mile": ("miles", 1609.344), "miles": ("miles", 1609.344),
    "nmi": ("nmi", 1852.0), "nm": ("nmi", 1852.0), "nautical mile": ("nmi", 1852.0), "nautical miles": ("nmi", 1852.0),
}

_UNIT_MASS = {
    "mg": ("mg", 0.001), "milligram": ("mg", 0.001), "milligrams": ("mg", 0.001),
    "g": ("g", 1.0), "gram": ("g", 1.0), "grams": ("g", 1.0),
    "kg": ("kg", 1000.0), "kilo": ("kg", 1000.0), "kilos": ("kg", 1000.0), "kilogram": ("kg", 1000.0), "kilograms": ("kg", 1000.0),
    "oz": ("oz", 28.349523125), "ounce": ("oz", 28.349523125), "ounces": ("oz", 28.349523125),
    "lb": ("lb", 453.59237), "lbs": ("lb", 453.59237), "pound": ("lb", 453.59237), "pounds": ("lb", 453.59237),
    "st": ("st", 6350.29318), "stone": ("st", 6350.29318), "stones": ("st", 6350.29318),
    "t": ("tonnes", 1000000.0), "tonne": ("tonnes", 1000000.0), "tonnes": ("tonnes", 1000000.0), "metric ton": ("tonnes", 1000000.0),
}

_UNIT_VOL = {
    "ml": ("ml", 0.001), "milliliter": ("ml", 0.001), "milliliters": ("ml", 0.001), "millilitre": ("ml", 0.001), "millilitres": ("ml", 0.001),
    "l": ("L", 1.0), "liter": ("L", 1.0), "liters": ("L", 1.0), "litre": ("L", 1.0), "litres": ("L", 1.0),
    "gal": ("gal", 3.785411784), "gallon": ("gal", 3.785411784), "gallons": ("gal", 3.785411784),
    "qt": ("qt", 0.946352946), "quart": ("qt", 0.946352946), "quarts": ("qt", 0.946352946),
    "pt": ("pt", 0.473176473), "pint": ("pt", 0.473176473), "pints": ("pt", 0.473176473),
    "cup": ("cups", 0.2365882365), "cups": ("cups", 0.2365882365),
    "fl oz": ("fl oz", 0.0295735296), "fluid ounce": ("fl oz", 0.0295735296), "fluid ounces": ("fl oz", 0.0295735296),
}

_UNIT_DATA = {
    "bit": ("bits", 0.125), "bits": ("bits", 0.125),
    "b": ("B", 1.0), "byte": ("B", 1.0), "bytes": ("B", 1.0),
    "kb": ("KB", 1024.0), "kilobyte": ("KB", 1024.0), "kilobytes": ("KB", 1024.0),
    "mb": ("MB", 1024.0 ** 2), "megabyte": ("MB", 1024.0 ** 2), "megabytes": ("MB", 1024.0 ** 2),
    "gb": ("GB", 1024.0 ** 3), "gigabyte": ("GB", 1024.0 ** 3), "gigabytes": ("GB", 1024.0 ** 3),
    "tb": ("TB", 1024.0 ** 4), "terabyte": ("TB", 1024.0 ** 4), "terabytes": ("TB", 1024.0 ** 4),
    "pb": ("PB", 1024.0 ** 5), "petabyte": ("PB", 1024.0 ** 5), "petabytes": ("PB", 1024.0 ** 5),
}

_UNIT_TEMP = {
    "c": "C", "°c": "C", "celsius": "C", "centigrade": "C", "deg c": "C",
    "degree c": "C", "degrees c": "C", "degree celsius": "C", "degrees celsius": "C",
    "f": "F", "°f": "F", "fahrenheit": "F", "deg f": "F",
    "degree f": "F", "degrees f": "F", "degree fahrenheit": "F", "degrees fahrenheit": "F",
    "k": "K", "kelvin": "K",
}

_UNIT_FX = {
    "usd": "USD", "$": "USD", "dollar": "USD", "dollars": "USD", "us dollar": "USD", "us dollars": "USD",
    "eur": "EUR", "€": "EUR", "euro": "EUR", "euros": "EUR",
    "gbp": "GBP", "£": "GBP", "sterling": "GBP", "british pound": "GBP", "british pounds": "GBP", "quid": "GBP",
    "jpy": "JPY", "¥": "JPY", "yen": "JPY",
    "chf": "CHF", "franc": "CHF", "francs": "CHF",
    "cad": "CAD", "aud": "AUD", "nzd": "NZD",
    "sek": "SEK", "krona": "SEK", "kronor": "SEK",
    "nok": "NOK", "dkk": "DKK", "pln": "PLN", "zloty": "PLN", "czk": "CZK",
    "cny": "CNY", "rmb": "CNY", "yuan": "CNY",
    "inr": "INR", "rupee": "INR", "rupees": "INR",
    "krw": "KRW", "won": "KRW", "brl": "BRL", "mxn": "MXN", "sgd": "SGD", "hkd": "HKD", "try": "TRY", "zar": "ZAR",
}

_FX_CACHE_TTL_S = 12 * 3600.0


def _fx_rates_load():
    """Return dict of `{CURRENCY_CODE: rate_per_EUR}` using `STATE_DIR/fx_cache.json` (12h TTL, 1.5s fetch)."""
    import json, urllib.request
    cache_path = os.path.join(STATE_DIR, "fx_cache.json")
    cached = _read_json(cache_path, default={})
    cached_rates = cached.get("rates") if isinstance(cached, dict) and isinstance(cached.get("rates"), dict) else None
    now_t = time.time()
    if cached_rates:
        try:
            age = now_t - float(cached.get("ts") or 0)
        except (TypeError, ValueError):
            age = _FX_CACHE_TTL_S + 1
        if 0 <= age <= _FX_CACHE_TTL_S:
            return {**cached_rates, "EUR": 1.0}
    try:
        req = urllib.request.Request("https://api.frankfurter.app/latest?from=EUR", headers={"User-Agent": "fogg/1.0"})
        with urllib.request.urlopen(req, timeout=1.5) as r:
            data = json.load(r)
        rates = data.get("rates") if isinstance(data, dict) else None
        if isinstance(rates, dict) and rates:
            clean = {"EUR": 1.0}
            for k, v in rates.items():
                try:
                    clean[str(k).upper()] = float(v)
                except (TypeError, ValueError):
                    pass
            try:
                _write_json_atomic(cache_path, {"ts": now_t, "base": "EUR", "date": str(data.get("date") or ""), "rates": clean})
            except OSError:
                pass
            return clean
    except Exception:
        pass
    if cached_rates:
        return {**cached_rates, "EUR": 1.0}
    return None


def _local_unit_answer(expr):
    import re
    s = str(expr or "").strip().rstrip("?.! ")
    if not s:
        raise Problem("No unit conversion given")
    # Normalize prefix currency symbols like "$100 to eur" -> "100 $ to eur"
    s = re.sub(r"^\s*([$€£¥])\s*([+-]?\d+(?:[.,]\d+)?)", r"\2 \1", s)
    m = re.match(
        r"^\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*([a-zA-Z°$€£¥/\s-]+?)\s+(?:to|in|into|as)\s+([a-zA-Z°$€£¥/\s-]+?)\s*$",
        s,
        flags=re.I,
    )
    if not m:
        raise Problem(f"Could not parse unit conversion: {expr}")
    val = float(m.group(1).replace(",", ""))
    u1 = " ".join(m.group(2).strip().lower().split())
    u2 = " ".join(m.group(3).strip().lower().split())

    # 1. Temperature
    if u1 in _UNIT_TEMP and u2 in _UNIT_TEMP:
        t1, t2 = _UNIT_TEMP[u1], _UNIT_TEMP[u2]
        c = val if t1 == "C" else ((val - 32.0) * 5.0 / 9.0 if t1 == "F" else val - 273.15)
        out = c if t2 == "C" else (c * 9.0 / 5.0 + 32.0 if t2 == "F" else c + 273.15)
        sym = lambda t: f"°{t}" if t in ("C", "F") else " K"
        return _ans(f"{_fmt_local_num(val, 2)}{sym(t1)} is {_fmt_local_num(out, 1)}{sym(t2)}.")

    # 2. Currency (disambiguate "pound(s)" when paired with another currency)
    fx1 = _UNIT_FX.get(u1) or ("GBP" if u1 in ("pound", "pounds") and u2 in _UNIT_FX else None)
    fx2 = _UNIT_FX.get(u2) or ("GBP" if u2 in ("pound", "pounds") and u1 in _UNIT_FX else None)
    if fx1 and fx2:
        if fx1 == fx2:
            return _ans(f"{_fmt_local_num(val, 2)} {fx1} is {_fmt_local_num(val, 2)} {fx2}.")
        rates = _fx_rates_load()
        if not rates or fx1 not in rates or fx2 not in rates:
            return _ans("Currency rates are unavailable offline.")
        converted = val * (rates[fx2] / rates[fx1])
        dec = 0 if fx2 in ("JPY", "KRW") else 2
        return _ans(f"{_fmt_local_num(val, 2)} {fx1} is {converted:.{dec}f} {fx2}.")

    # 3. Linear physical/data units
    for table in (_UNIT_DIST, _UNIT_MASS, _UNIT_VOL, _UNIT_DATA):
        if u1 in table and u2 in table:
            lbl1, f1 = table[u1]
            lbl2, f2 = table[u2]
            out = val * (f1 / f2)
            return _ans(f"{_fmt_local_num(val, 2)} {lbl1} is {_fmt_local_num(out, 2)} {lbl2}.")

    raise Problem(f"Unsupported unit conversion: {u1} to {u2}")


def _local_now_playing_answer(cfg):
    import shutil, subprocess
    if shutil.which("playerctl"):
        try:
            r = subprocess.run(
                ["playerctl", "-a", "metadata", "--format", "{{status}}\t{{title}}\t{{artist}}"],
                capture_output=True, text=True, timeout=1.5,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                rows = [ln.split("\t") for ln in r.stdout.splitlines() if ln.strip()]
                playing = [row for row in rows if row and row[0].strip().lower() == "playing"]
                chosen = playing[0] if playing else None
                if chosen:
                    title = chosen[1].strip() if len(chosen) > 1 else ""
                    artist = chosen[2].strip() if len(chosen) > 2 else ""
                    if title and artist:
                        return _ans(f"Playing {title} by {artist}.")
                    if title:
                        return _ans(f"Playing {title}.")
                    return _ans("Media is playing.")
                return _ans("Nothing is playing.")
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        ignore = audio_settings(cfg)["ignore"] if callable(globals().get("audio_settings")) else ()
        players = _mpris_list_players(ignore) if callable(globals().get("_mpris_list_players")) else []
        for p in players:
            if p.get("status") == "Playing" and not (callable(globals().get("_is_non_media_player")) and _is_non_media_player(p)):
                title = str(p.get("title") or "").strip()
                return _ans(f"Playing {title}." if title else "Media is playing.")
    except Exception:
        pass
    return _ans("Nothing is playing.")


def _local_system_status_answer(cfg, target="", dry=False):
    import shutil, socket, subprocess
    tgt = str(target or "").strip().lower().replace(" ", "_")

    if tgt in ("ram", "memory", "mem"):
        info = {}
        try:
            with open("/proc/meminfo", encoding="utf-8") as fh:
                for ln in fh:
                    k, _, rest = ln.partition(":")
                    parts = rest.split()
                    if parts and parts[0].isdigit():
                        info[k] = int(parts[0])
        except OSError:
            return _ans("Could not read memory usage.")
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        if total_kb <= 0:
            return _ans("Could not read memory usage.")
        used_kb = max(0, total_kb - avail_kb)
        gib = 1024.0 * 1024.0
        pct = int(round(100.0 * used_kb / total_kb))
        return _ans(f"RAM: {used_kb / gib:.1f} of {total_kb / gib:.1f} GB used ({pct}%).")

    if tgt in ("disk", "storage", "drive"):
        try:
            st = os.statvfs("/")
            total = st.f_blocks * st.f_frsize
            free = st.f_bavail * st.f_frsize
            used = max(0, total - free)
            gb = 1024.0 ** 3
            pct = int(round(100.0 * used / max(1, total)))
            return _ans(f"Disk: {used / gb:.0f} of {total / gb:.0f} GB used ({pct}%, {free / gb:.0f} GB free).")
        except OSError:
            return _ans("Could not read disk usage.")

    if tgt in ("ip", "local_ip", "ip_address"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.settimeout(0.2)
                s.connect(("1.1.1.1", 80))
                ip = s.getsockname()[0]
            finally:
                s.close()
            if ip and not ip.startswith("127."):
                return _ans(f"Local IP is {ip}.")
        except OSError:
            pass
        return _ans("Not connected to a network.")

    if tgt in ("wifi", "wi-fi", "network"):
        if shutil.which("omarchy-network-status"):
            try:
                r = subprocess.run(["omarchy-network-status"], capture_output=True, text=True, timeout=2.0)
                if r.returncode == 0 and (r.stdout or "").strip():
                    parts = r.stdout.rstrip("\r\n").split("\t")
                    kind = (parts[0] if parts else "").strip().lower()
                    name = (parts[1] if len(parts) > 1 else "").strip()
                    sig = (parts[2] if len(parts) > 2 else "").strip()
                    if kind == "disconnected":
                        return _ans("Disconnected from network.")
                    if kind == "ethernet":
                        return _ans("Connected via Ethernet.")
                    if kind == "wifi":
                        if name and sig:
                            return _ans(f"Connected to Wi-Fi {name} ({sig}%).")
                        if name:
                            return _ans(f"Connected to Wi-Fi {name}.")
                        return _ans("Connected to Wi-Fi.")
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            up_ifaces = []
            for iface in sorted(os.listdir("/sys/class/net")):
                if iface == "lo":
                    continue
                with open(f"/sys/class/net/{iface}/operstate", encoding="utf-8") as fh:
                    if fh.read().strip() == "up":
                        up_ifaces.append(iface)
            if up_ifaces:
                return _ans(f"Network connected on {', '.join(up_ifaces[:2])}.")
            return _ans("Disconnected from network.")
        except OSError:
            return _ans("Could not read network status.")

    if tgt in ("volume", "audio", "sound"):
        return volume_run(cfg, change="status", dry=dry)
    if tgt == "brightness":
        return device_run(cfg, control="brightness", action="status", dry=dry)
    if tgt in ("mic", "microphone"):
        return device_run(cfg, control="mic", action="status", dry=dry)
    if tgt in ("dnd", "do_not_disturb", "notifications"):
        return device_run(cfg, control="dnd", action="status", dry=dry)
    if tgt == "bluetooth":
        return device_run(cfg, control="bluetooth", action="status", dry=dry)
    if tgt in ("nightlight", "night_light"):
        return nightlight_run(cfg, state="status", dry=dry)
    if tgt in ("power_profile", "power"):
        return device_run(cfg, control="power", action="status", dry=dry)
    if tgt == "battery":
        return _local_battery_answer()
    if tgt == "theme":
        return desktop_run(cfg, target="theme", op="status", dry=dry)
    if tgt == "font":
        return desktop_run(cfg, target="font", op="status", dry=dry)
    if tgt == "uptime":
        try:
            with open("/proc/uptime", encoding="utf-8") as fh:
                secs = float(fh.read().split()[0])
            return _ans(f"Uptime is {format_duration(secs)}.")
        except (OSError, ValueError, IndexError):
            return _ans("Could not read uptime.")

    raise Problem(f"Unknown system status target: {target!r}")


def local_query_run(cfg, kind="", target="", expr="", dry=False):
    """Instant offline deterministic answers (time, date, tz, battery, math, unit, system_status, now_playing, define, wiki)."""
    import datetime
    k = str(kind or "").strip().lower()
    if k == "time":
        return _ans(f"{time.strftime('%H:%M')}.")
    if k == "date":
        now = datetime.datetime.now()
        return _ans(f"{now.strftime('%A')}, {now.strftime('%B')} {now.day}.")
    if k == "tz":
        return _local_tz_answer(target or expr)
    if k == "battery":
        return _local_battery_answer()
    if k == "math":
        val = _safe_eval_math(expr or target)
        return _ans(f"{_fmt_local_num(val, 4)}.")
    if k == "unit":
        return _local_unit_answer(expr or target)
    if k == "system_status":
        return _local_system_status_answer(cfg, target=target or expr, dry=dry)
    if k == "now_playing":
        return _local_now_playing_answer(cfg)
    if k == "define":
        word = (target or expr).strip()
        if not word:
            raise Problem("Specify a word to define")
        if dry:
            return _ans(f"Would define {word}.")
        ans = _define_lookup(word)
        if ans:
            return _ans(ans, web_source="dictionary")
        if web_enabled(cfg):
            w_ans, meta = web_lookup(cfg, query=f"define {word}", kind="web")
            return _ans(w_ans, web_source=meta.get("source") or "web")
        return _ans(f"I couldn't find a definition for {word}.")
    if k == "wiki":
        topic = (target or expr).strip()
        if not topic:
            raise Problem("Specify a topic for Wikipedia")
        if dry:
            return _ans(f"Would look up {topic} on Wikipedia.")
        ans = _wiki_lookup(topic)
        if ans:
            return _ans(ans, web_source="wikipedia")
        if web_enabled(cfg):
            w_ans, meta = web_lookup(cfg, query=topic, kind="web")
            return _ans(w_ans, web_source=meta.get("source") or "web")
        return _ans(f"I couldn't find a Wikipedia summary for {topic}.")
    if k == "alias_error":
        raise Problem(f"Alias '{target}' step could not be resolved: {expr}")
    raise Problem(f"Unknown local query kind: {kind!r}")


# --------------------------------- direct sub-15ms hardware probes & prefetch --

_SPEC_LOCK = None
_SPEC_CACHE = {}       # (kind, key) -> (value, monotonic_ts)
_SPEC_SEEN = {}        # (session_id, kind, key) -> monotonic_ts
_SPEC_ACTIVE = [0]
_SPEC_TTL_S = 15.0
_SPEC_MAX_THREADS = 2


def _spec_lock():
    global _SPEC_LOCK
    if _SPEC_LOCK is None:
        import threading
        _SPEC_LOCK = threading.Lock()
    return _SPEC_LOCK


def _speculative_cache_get(kind, key=""):
    with _spec_lock():
        entry = _SPEC_CACHE.get((kind, key))
        if not entry:
            return None
        val, ts = entry
        if (time.monotonic() - ts) > _SPEC_TTL_S:
            _SPEC_CACHE.pop((kind, key), None)
            return None
        return val


def _speculative_cache_put(kind, key, val):
    if val is None or val == "":
        return
    with _spec_lock():
        if len(_SPEC_CACHE) >= 64:
            _SPEC_CACHE.clear()
        _SPEC_CACHE[(kind, key)] = (val, time.monotonic())


def _speculative_cache_invalidate(kind, key=None):
    with _spec_lock():
        if key is None:
            for k in [k for k in _SPEC_CACHE if k[0] == kind]:
                _SPEC_CACHE.pop(k, None)
        else:
            _SPEC_CACHE.pop((kind, key), None)


def _read_power_profile_fast(*, use_cache=True):
    """Sub-3ms power profile probe: sysfs -> busctl `ActiveProfile` (~2ms) -> `powerprofilesctl`."""
    import re, shutil, subprocess
    if use_cache:
        hit = _speculative_cache_get("power_profile", "")
        if hit:
            return hit
    # 1. Laptop ACPI platform_profile (<0.2ms, 0 subprocesses)
    try:
        with open("/sys/firmware/acpi/platform_profile", encoding="utf-8") as fh:
            val = fh.read().strip()
        if val:
            _speculative_cache_put("power_profile", "", val)
            return val
    except OSError:
        pass
    # 2. Direct D-Bus property via busctl (~2.0ms vs 105ms powerprofilesctl)
    if shutil.which("busctl"):
        try:
            r = subprocess.run(
                [
                    "busctl", "get-property",
                    "net.hadess.PowerProfiles",
                    "/net/hadess/PowerProfiles",
                    "net.hadess.PowerProfiles",
                    "ActiveProfile",
                ],
                capture_output=True, text=True, timeout=1.5,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                m = re.search(r'"([^"]+)"', r.stdout)
                if m and m.group(1).strip():
                    val = m.group(1).strip()
                    _speculative_cache_put("power_profile", "", val)
                    return val
        except (OSError, subprocess.TimeoutExpired):
            pass
    # 3. Fallback to powerprofilesctl / omarchy-powerprofiles-list
    if shutil.which("powerprofilesctl"):
        try:
            r = subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True, timeout=2.0)
            if r.returncode == 0 and (r.stdout or "").strip():
                val = r.stdout.strip()
                _speculative_cache_put("power_profile", "", val)
                return val
        except (OSError, subprocess.TimeoutExpired):
            pass
    _profs, active = _power_profiles_info()
    if active:
        _speculative_cache_put("power_profile", "", active)
    return active or ""


def _read_brightness_sysfs(*, require_internal_monitor=True):
    """Read laptop internal backlight percentage directly from `/sys/class/backlight/*` (<0.2ms)."""
    import json, re
    base = "/sys/class/backlight"
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return ""
    if not entries:
        return ""
    if require_internal_monitor:
        raw = _hypr_ipc("j/monitors", timeout=0.15)
        if not raw:
            return ""
        try:
            mons = json.loads(raw)
        except ValueError:
            return ""
        if not isinstance(mons, list):
            return ""
        focused = next((m for m in mons if isinstance(m, dict) and m.get("focused")), None)
        mname = str((focused or {}).get("name") or "")
        if not re.match(r"^(?:eDP|LVDS|DSI)-", mname):
            return ""
    for dev in entries:
        p = os.path.join(base, dev)
        try:
            with open(os.path.join(p, "max_brightness"), encoding="utf-8") as fh:
                max_b = int(fh.read().strip())
            if max_b <= 0:
                continue
            cur_b = None
            for fname in ("actual_brightness", "brightness"):
                try:
                    with open(os.path.join(p, fname), encoding="utf-8") as fh:
                        cur_b = int(fh.read().strip())
                    break
                except (OSError, ValueError):
                    continue
            if cur_b is None:
                continue
            pct = max(0, min(100, int(round(100.0 * cur_b / max_b))))
            return f"{pct}%"
        except (OSError, ValueError):
            continue
    return ""


def _read_brightness_fast(*, use_cache=True):
    """Fast display brightness status: internal sysfs (<0.2ms) -> `omarchy-brightness-display` -> `brightnessctl`."""
    import shutil, subprocess
    if use_cache:
        hit = _speculative_cache_get("brightness", "")
        if hit:
            return hit
    val = _read_brightness_sysfs(require_internal_monitor=True)
    if val:
        _speculative_cache_put("brightness", "", val)
        return val
    if shutil.which("omarchy-brightness-display"):
        try:
            out = (subprocess.run(
                ["omarchy-brightness-display", "--no-osd"],
                capture_output=True, text=True, timeout=4.0,
            ).stdout or "").strip()
            if out:
                _speculative_cache_put("brightness", "", out)
                return out
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("brightnessctl"):
        try:
            cur_r = subprocess.run(["brightnessctl", "get"], capture_output=True, text=True, timeout=3.0)
            max_r = subprocess.run(["brightnessctl", "max"], capture_output=True, text=True, timeout=3.0)
            pct = int(round(100 * int(cur_r.stdout.strip()) / max(1, int(max_r.stdout.strip()))))
            val = f"{pct}%"
            _speculative_cache_put("brightness", "", val)
            return val
        except (OSError, ValueError, ZeroDivisionError, subprocess.TimeoutExpired):
            pass
    val = _read_brightness_sysfs(require_internal_monitor=False)
    if val:
        _speculative_cache_put("brightness", "", val)
    return val


# ------------------------------------- direct define & wiki quick lookups --

_LOOKUP_CACHE_LOCK = None
_DEFINE_TTL_S = 7 * 86400.0
_WIKI_TTL_S = 24 * 3600.0


def _lookup_lock():
    global _LOOKUP_CACHE_LOCK
    if _LOOKUP_CACHE_LOCK is None:
        import threading
        _LOOKUP_CACHE_LOCK = threading.Lock()
    return _LOOKUP_CACHE_LOCK


def _lookup_cache_path(state_dir=None):
    return os.path.join(state_dir or STATE_DIR, "lookup_cache.json")


def _lookup_cache_get(bucket, key, ttl_s, *, state_dir=None):
    data = _read_json(_lookup_cache_path(state_dir), default={})
    if not isinstance(data, dict):
        return ""
    b = data.get(bucket)
    if not isinstance(b, dict):
        return ""
    entry = b.get(key)
    if not isinstance(entry, dict):
        return ""
    txt = str(entry.get("text") or "").strip()
    if not txt:
        return ""
    try:
        age = time.time() - float(entry.get("ts") or 0)
    except (TypeError, ValueError):
        return ""
    return txt if 0 <= age <= ttl_s else ""


def _lookup_cache_put(bucket, key, text, *, state_dir=None):
    if not key or not text:
        return
    path = _lookup_cache_path(state_dir)
    with _lookup_lock():
        data = _read_json(path, default={})
        if not isinstance(data, dict):
            data = {}
        b = data.get(bucket)
        if not isinstance(b, dict):
            b = {}
        b[key] = {"text": str(text), "ts": time.time()}
        if len(b) > 128:
            oldest = sorted(b.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))
            for k, _ in oldest[:-128]:
                b.pop(k, None)
        data[bucket] = b
        try:
            _write_json_atomic(path, data)
        except OSError:
            pass


def _trim_spoken_sentences(text, max_chars=220, max_sentences=2):
    import re
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return ""
    clean = re.sub(r"\s*\([^)]{0,80}\)", "", clean)
    clean = " ".join(clean.split()).strip()
    parts = re.split(r"(?<=[.!?])\s+", clean)
    out = ""
    for sent in parts[:max_sentences]:
        cand = f"{out} {sent}".strip() if out else sent
        if len(cand) <= max_chars:
            out = cand
        elif not out:
            out = sent[:max_chars - 1].rstrip(" ,;:-") + "…"
            break
        else:
            break
    return out


def _define_lookup(word, timeout=1.2, *, state_dir=None):
    """Fast dictionary lookup via dictionaryapi.dev (1.2s timeout, 7d disk cache)."""
    import json, urllib.parse, urllib.request
    key = " ".join(str(word or "").strip().lower().split())
    if not key:
        return ""
    cached = _lookup_cache_get("define", key, _DEFINE_TTL_S, state_dir=state_dir)
    if cached:
        return cached
    url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(key, safe='')}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fogg/1.0"}), timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        return ""
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return ""
    entry = data[0]
    disp = str(entry.get("word") or word).strip()
    meanings = entry.get("meanings") or []
    for m in meanings:
        if not isinstance(m, dict):
            continue
        pos = str(m.get("partOfSpeech") or "").strip()
        defs = m.get("definitions") or []
        for d in defs:
            if not isinstance(d, dict):
                continue
            defn = " ".join(str(d.get("definition") or "").split()).strip()
            if not defn:
                continue
            prefix = f"{disp} ({pos}): " if pos else f"{disp}: "
            body = _trim_spoken_sentences(defn, max_chars=max(60, 220 - len(prefix)), max_sentences=1)
            ans = (prefix + body).strip()
            if ans and not ans.endswith((".", "!", "?", "…")):
                ans += "."
            _lookup_cache_put("define", key, ans, state_dir=state_dir)
            return ans
    return ""


def _wiki_lookup(topic, timeout=1.2, *, state_dir=None):
    """Fast Wikipedia REST summary lookup (1.2s timeout, 24h disk cache, rejects disambiguation)."""
    import json, urllib.parse, urllib.request
    raw = " ".join(str(topic or "").strip().split())
    key = raw.lower()
    if not key:
        return ""
    cached = _lookup_cache_get("wiki", key, _WIKI_TTL_S, state_dir=state_dir)
    if cached:
        return cached
    slug = raw.replace(" ", "_")
    url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(slug, safe='')}"
    headers = {"User-Agent": "fogg/1.0", "Accept": "application/json"}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    if str(data.get("type") or "").strip().lower() == "disambiguation":
        return ""
    extract = str(data.get("extract") or "").strip()
    if not extract:
        return ""
    ans = _trim_spoken_sentences(extract, max_chars=220, max_sentences=2)
    if ans:
        _lookup_cache_put("wiki", key, ans, state_dir=state_dir)
    return ans


_PREFETCH_DANGLING_WORDS = frozenset((
    "in", "for", "at", "of", "on", "to", "by", "about", "with", "from", "into", "and", "then", "or",
))


def maybe_speculative_prefetch(cfg, routes, partial, session_id=""):
    """Kick off a strictly READ-ONLY background prefetch during streaming partials.

    Supported targets: `weather`, `define`, `wiki`, `brightness`, `power_profile`.
    Deduped per `(session_id, kind, key)`, capped at 2 concurrent daemon threads,
    and silently discards errors or superseded partials.
    """
    txt = " ".join(str(partial or "").strip().split())
    if len(txt) < 4:
        return False
    last_tok = txt.rstrip("?.!,").rsplit(" ", 1)[-1].lower()
    if last_tok in _PREFETCH_DANGLING_WORDS:
        return False

    matcher = globals().get("match_local_fast_path")
    if not callable(matcher):
        return False
    try:
        calls = matcher(cfg, routes or {}, txt)
    except Exception:
        return False
    if not calls or len(calls) != 1:
        return False

    rname, rargs = calls[0]
    rargs = rargs if isinstance(rargs, dict) else {}
    target_spec = None
    if rname == "web_answer" and str(rargs.get("kind") or "").lower() == "weather":
        loc = _weather_extract_loc(str(rargs.get("location") or ""), str(rargs.get("query") or txt))
        if _weather_cache_peek(loc)[1]:
            return False  # already fresh
        target_spec = ("weather", _weather_norm_key(loc), loc)
    elif rname == "local_query":
        lk = str(rargs.get("kind") or "").lower()
        lt = str(rargs.get("target") or "").strip()
        if lk == "define" and lt:
            if _lookup_cache_get("define", lt.lower(), _DEFINE_TTL_S):
                return False
            target_spec = ("define", lt.lower(), lt)
        elif lk == "wiki" and lt:
            if _lookup_cache_get("wiki", lt.lower(), _WIKI_TTL_S):
                return False
            target_spec = ("wiki", lt.lower(), lt)
        elif lk == "system_status" and lt in ("brightness", "power_profile"):
            if _speculative_cache_get(lt, ""):
                return False
            target_spec = (lt, "", "")
    if target_spec is None:
        return False

    kind, key, arg = target_spec
    sess = str(session_id or "default")
    seen_key = (sess, kind, key)
    now_t = time.monotonic()
    with _spec_lock():
        if seen_key in _SPEC_SEEN and (now_t - _SPEC_SEEN[seen_key]) < 30.0:
            return False
        if _SPEC_ACTIVE[0] >= _SPEC_MAX_THREADS:
            return False
        if len(_SPEC_SEEN) >= 64:
            _SPEC_SEEN.clear()
        _SPEC_SEEN[seen_key] = now_t
        _SPEC_ACTIVE[0] += 1

    state_dir = STATE_DIR

    def _run():
        try:
            if kind == "weather":
                _weather_fetch_live(arg, timeout=3.0, state_dir=state_dir)
            elif kind == "define":
                _define_lookup(arg, timeout=1.2, state_dir=state_dir)
            elif kind == "wiki":
                _wiki_lookup(arg, timeout=1.2, state_dir=state_dir)
            elif kind == "brightness":
                _read_brightness_fast(use_cache=False)
            elif kind == "power_profile":
                _read_power_profile_fast(use_cache=False)
        except Exception:
            pass
        finally:
            with _spec_lock():
                _SPEC_ACTIVE[0] = max(0, _SPEC_ACTIVE[0] - 1)

    import threading
    threading.Thread(target=_run, daemon=True).start()
    return True


# ----------------------------------------- reversible 30s "undo that" stack --

_UNDO_MAX_DEPTH = 5
_UNDO_TTL_S = 30.0


def undo_stack_path():
    return os.path.join(RUN, "undo_stack.json")


def _undo_load_frames():
    now_t = time.time()
    raw = _read_json(undo_stack_path(), default=[])
    if not isinstance(raw, list):
        return []
    fresh = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("steps"), list) or not item["steps"]:
            continue
        try:
            age = now_t - float(item.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if 0 <= age <= _UNDO_TTL_S:
            fresh.append(item)
    return fresh[-_UNDO_MAX_DEPTH:]


def _undo_save_frames(frames):
    try:
        os.makedirs(RUN, mode=0o700, exist_ok=True)
        _write_json_atomic(undo_stack_path(), frames[-_UNDO_MAX_DEPTH:])
    except OSError:
        pass


def _undo_push_frame(steps):
    clean = [s for s in (steps or ()) if isinstance(s, dict) and s.get("kind")]
    if not clean:
        return
    lbls = [str(s.get("label") or "").strip() for s in clean if str(s.get("label") or "").strip()]
    frame = {
        "ts": time.time(),
        "label": " · ".join(lbls[:3]) or "Last action",
        "steps": clean,
    }
    with locked("undo.lock"):
        frames = _undo_load_frames()
        frames.append(frame)
        _undo_save_frames(frames)


def _read_dnd_state_fast():
    import shutil, subprocess
    if shutil.which("omarchy-shell"):
        try:
            st = (subprocess.run(
                ["omarchy-shell", "notifications", "isDnd"],
                capture_output=True, text=True, timeout=1.5,
            ).stdout or "").strip().lower()
            if st in ("on", "off"):
                return st
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("swaync-client"):
        try:
            out = (subprocess.run(["swaync-client", "-D"], capture_output=True, text=True, timeout=1.5).stdout or "").strip().lower()
            if out in ("true", "false"):
                return "on" if out == "true" else "off"
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("makoctl"):
        try:
            out = (subprocess.run(["makoctl", "mode"], capture_output=True, text=True, timeout=1.5).stdout or "").lower()
            return "on" if "do-not-disturb" in out else "off"
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("dunstctl"):
        try:
            out = (subprocess.run(["dunstctl", "is-paused"], capture_output=True, text=True, timeout=1.5).stdout or "").strip().lower()
            if out in ("true", "false"):
                return "on" if out == "true" else "off"
        except (OSError, subprocess.TimeoutExpired):
            pass
    return ""


def _undo_capture_before(cfg, name, route_obj, raw_args, window=None):
    """Capture ultra-fast (<5ms) prior state snapshot before executing a reversible action."""
    import json, re
    action = str((route_obj or {}).get("action") or "").strip().lower()
    args = raw_args if isinstance(raw_args, dict) else {}

    if name == "volume" or action == "volume":
        ch = str(args.get("change") or "").strip().lower()
        if ch in ("status", "get", "check", "level"):
            return None
        vol, muted, backend = _default_sink_state()
        if vol is None or not backend:
            return None
        pct = max(0, min(100, int(round(vol * 100))))
        lbl = "Volume muted" if muted else f"Volume {pct}%"
        return {"kind": "volume", "pct": pct, "muted": bool(muted), "label": lbl}

    if name == "nightlight" or action == "nightlight":
        st = str(args.get("state") or "toggle").strip().lower()
        if st in ("status", "check", "get"):
            return None
        enabled, _temp = _nightlight_status()
        if enabled is None:
            return None
        prev = "on" if enabled else "off"
        return {"kind": "nightlight", "state": prev, "label": f"Night light {prev}"}

    if name == "device" or action == "device":
        ctrl = str(args.get("control") or "").strip().lower()
        act = str(args.get("action") or "").strip().lower()
        tgt = str(args.get("target") or "").strip()
        if act in ("status", "list", "panel", "ui", "open", "show", "dismiss"):
            return None
        if ctrl == "brightness":
            # Laptop internal panel: <0.2ms sysfs read -> exact restore.
            sys_val = _read_brightness_sysfs(require_internal_monitor=True)
            if sys_val and sys_val.endswith("%") and sys_val[:-1].isdigit():
                pct = int(sys_val[:-1])
                return {"kind": "brightness_set", "pct": pct, "label": f"Brightness {pct}%"}
            # External DDC monitor: NEVER pay a 96ms pre-read; record 0ms inverse delta for up/down!
            if act in ("up", "down"):
                m = re.search(r"(\d+)", tgt)
                step = max(1, min(100, int(m.group(1)))) if m else 10
                inv_act = "down" if act == "up" else "up"
                return {"kind": "brightness_delta", "action": inv_act, "target": f"{step}%", "label": "Brightness"}
            cached_b = _speculative_cache_get("brightness", "")
            b_num = str(cached_b or "").rstrip("%").strip()
            if b_num.isdigit():
                pct = max(1, min(100, int(b_num)))
                return {"kind": "brightness_set", "pct": pct, "label": f"Brightness {pct}%"}
            return None
        if ctrl in ("mic", "microphone", "input"):
            was_muted = mic_is_muted()
            return {"kind": "mic", "muted": bool(was_muted), "label": "Mic muted" if was_muted else "Mic on"}
        if ctrl in ("dnd", "notifications", "do_not_disturb"):
            prev = _read_dnd_state_fast()
            if prev in ("on", "off"):
                return {"kind": "dnd", "state": prev, "label": f"Do not disturb {prev}"}
            return None
        if ctrl == "bluetooth" and act in ("on", "off") and not tgt:
            inv = "off" if act == "on" else "on"
            return {"kind": "bluetooth_power", "state": inv, "label": f"Bluetooth {inv}"}
        if ctrl in ("power", "power_profile"):
            prev = _read_power_profile_fast()
            if prev:
                return {"kind": "power_profile", "profile": prev, "label": f"Power {prev}"}
            return None
        if ctrl in ("audio", "audio_output", "output", "sink", "speakers", "headphones"):
            sinks, cur = _list_audio_sinks()
            if cur:
                cur_s = next((s for s in sinks if s.get("name") == cur), None)
                desc = (cur_s.get("description") if cur_s else cur)[:36]
                return {"kind": "audio_output", "sink": cur, "index": (cur_s or {}).get("index", ""), "desc": desc, "label": f"Audio {desc}"}
            return None
        return None

    if name == "desktop" or action == "desktop":
        tgt = str(args.get("target") or "").strip().lower()
        op = str(args.get("op") or "").strip().lower()
        if op in ("status", "list"):
            return None
        if tgt == "theme":
            cur = omarchy_current_theme()
            if cur:
                return {"kind": "theme", "slug": cur, "label": f"Theme {_theme_display_name(cur)}"}
            return None
        if tgt == "bar" and op not in ("position", "background"):
            inv = "show" if op in ("hide", "off") else ("hide" if op in ("show", "on") else "toggle")
            return {"kind": "desktop", "target": "bar", "op": inv, "label": "Bar"}
        if tgt == "animations":
            inv = "off" if op in ("on", "show") else ("on" if op in ("off", "hide") else "toggle")
            return {"kind": "desktop", "target": "animations", "op": inv, "label": "Animations"}
        if tgt == "touchpad":
            inv = "off" if op in ("on", "show") else ("on" if op in ("off", "hide") else "toggle")
            return {"kind": "desktop", "target": "touchpad", "op": inv, "label": "Touchpad"}
        return None

    if name == "workspace":
        raw = _hypr_ipc("j/activeworkspace", timeout=0.15)
        if raw:
            try:
                ws_id = int((json.loads(raw) or {}).get("id") or 0)
            except (ValueError, TypeError):
                ws_id = 0
            if 1 <= ws_id <= 10:
                return {"kind": "workspace", "number": ws_id, "label": f"Workspace {ws_id}"}
        return None

    if (name == "windows" or action == "windows") and str(args.get("op") or "focus").strip().lower() == "focus":
        addr = str((window or {}).get("address") or "").strip()
        if addr:
            return {"kind": "focus_window", "address": addr, "label": "Previous window"}
        return None

    if name == "overlay_style" or action == "overlay_style":
        op = str(args.get("op") or "set").strip().lower()
        if op in ("status", "list"):
            return None
        tgt = str(args.get("target") or "").strip().lower()
        if tgt in ("dictation", "dictate", "dictating", "transcription", "typing"):
            raw_d = str(get_setting(cfg, "overlay", "dictation_style", "") or "").strip()
            prev_st = raw_d or "same"
            return {"kind": "overlay_style", "style": prev_st, "target": "dictation", "label": f"Dictation style {prev_st}"}
        prev_st = style_of(cfg)
        return {"kind": "overlay_style", "style": prev_st, "target": "", "label": f"Style {prev_st}"}

    if name == "voice" or action == "voice":
        st = str(args.get("state") or "").strip().lower()
        if st in ("on", "off", "mute", "unmute", "toggle"):
            was_on = voice_enabled(cfg)
            return {"kind": "voice_state", "state": "on" if was_on else "off", "label": f"Voice {'on' if was_on else 'off'}"}
        return None

    if name == "talkback" or action == "talkback":
        st = str(args.get("state") or "").strip().lower()
        if st in ("on", "off", "toggle"):
            was_on = speech_settings(cfg)["talkback"]
            return {"kind": "talkback_state", "state": "on" if was_on else "off", "label": f"Talkback {'on' if was_on else 'off'}"}
        return None

    if name == "dictation" or action == "dictation":
        op = str(args.get("op") or "").strip().lower()
        if op in ("on", "off"):
            was_on = dictation_settings(cfg)["enabled"]
            return {"kind": "dictation_op", "op": "on" if was_on else "off", "value": "", "label": f"Dictation {'on' if was_on else 'off'}"}
        if op == "clean":
            was_clean = dictation_settings(cfg)["clean"]
            return {"kind": "dictation_op", "op": "clean", "value": "on" if was_clean else "off", "label": "Dictation clean"}
        return None

    return None


def _undo_capture_after(name, route_obj, raw_args, result):
    """Capture post-action undo step for actions whose ID is generated during execution (`notes:add`, `timer:start`)."""
    if not isinstance(result, dict):
        return None
    action = str((route_obj or {}).get("action") or "").strip().lower()
    args = raw_args if isinstance(raw_args, dict) else {}
    if (name == "notes" or action == "notes") and result.get("note_id"):
        op = str(args.get("op") or "add").strip().lower()
        if op in ("add", "save", "remember"):
            return {"kind": "delete_note", "note_id": str(result["note_id"]), "label": "Note removed"}
    if (name == "timer" or action == "timer") and result.get("timer_id"):
        op = str(args.get("op") or "start").strip().lower()
        if op in ("start", "set", ""):
            return {"kind": "cancel_timer", "timer_id": str(result["timer_id"]), "label": "Timer cancelled"}
    return None


def _undo_execute_step(cfg, step):
    """Execute one saved inverse undo step. Returns short restored description."""
    import shutil
    kind = str(step.get("kind") or "")
    lbl = str(step.get("label") or kind)
    if kind == "volume":
        pct = max(0, min(100, int(step.get("pct", 50))))
        muted = bool(step.get("muted", False))
        volume_run(cfg, change="set", value=f"{pct}%")
        volume_run(cfg, change="mute" if muted else "unmute")
        return lbl
    if kind == "nightlight":
        nightlight_run(cfg, state=str(step.get("state") or "toggle"))
        return lbl
    if kind == "brightness_set":
        device_run(cfg, control="brightness", action="set", target=f"{int(step.get('pct', 50))}%")
        return lbl
    if kind == "brightness_delta":
        device_run(cfg, control="brightness", action=str(step.get("action") or "down"), target=str(step.get("target") or "10%"))
        return lbl
    if kind == "mic":
        device_run(cfg, control="mic", action="mute" if step.get("muted") else "unmute")
        return lbl
    if kind == "dnd":
        device_run(cfg, control="dnd", action=str(step.get("state") or "off"))
        return lbl
    if kind == "bluetooth_power":
        device_run(cfg, control="bluetooth", action=str(step.get("state") or "off"))
        return lbl
    if kind == "power_profile":
        device_run(cfg, control="power", action="set", target=str(step.get("profile") or "balanced"))
        return lbl
    if kind == "audio_output":
        sink = str(step.get("sink") or "")
        idx = str(step.get("index") or "")
        if sink:
            argv = (["omarchy-audio-output-set-default", idx, sink]
                    if shutil.which("omarchy-audio-output-set-default") and idx
                    else ["pactl", "set-default-sink", sink])
            _run_checked(argv, "Could not restore audio output", timeout=3)
            _notify_system_ui_async(icon="volume-medium", message=str(step.get("desc") or sink), refresh_indicators=True)
        return lbl
    if kind == "theme":
        desktop_run(cfg, target="theme", op="set", value=str(step.get("slug") or ""))
        return lbl
    if kind == "desktop":
        desktop_run(cfg, target=str(step.get("target") or ""), op=str(step.get("op") or "toggle"))
        return lbl
    if kind == "workspace":
        ws = int(step.get("number") or 1)
        run_command(["hyprctl", "dispatch", f"o.workspaces.focus({ws})"])
        return lbl
    if kind == "focus_window":
        addr = str(step.get("address") or "")
        if addr:
            _hypr_dispatch(f'hl.dsp.focus({{ window = "address:{addr}" }})', fallback=["dispatch", "focuswindow", f"address:{addr}"])
        return lbl
    if kind == "overlay_style":
        overlay_style_run(cfg, op="set", style=str(step.get("style") or "cradle"), target=str(step.get("target") or ""))
        return lbl
    if kind == "voice_state":
        voice_run(cfg, state=str(step.get("state") or "on"))
        return lbl
    if kind == "talkback_state":
        talkback_run(cfg, state=str(step.get("state") or "off"))
        return lbl
    if kind == "dictation_op":
        dictation_run(cfg, op=str(step.get("op") or "on"), value=str(step.get("value") or ""))
        return lbl
    if kind == "delete_note":
        notes_run(cfg, op="delete", query=str(step.get("note_id") or ""))
        return lbl
    if kind == "cancel_timer":
        timer_run(cfg, op="cancel", label=str(step.get("timer_id") or ""))
        return lbl
    return lbl


def undo_run(cfg, scope="last", dry=False, by_voice=False):
    """Pop and revert the most recent reversible command frame within the 30-second window."""
    with locked("undo.lock"):
        frames = _undo_load_frames()
        if not frames:
            _undo_save_frames([])
            return _ans("Nothing recent to undo.")
        frame = frames[-1]
        if not dry:
            _undo_save_frames(frames[:-1])

    if dry:
        return _act(f"Would undo · {frame['label']}", fast=True)

    restored = []
    for step in reversed(frame["steps"]):
        try:
            restored.append(_undo_execute_step(cfg, step))
        except Exception:
            continue
    if not restored:
        return _ans("Could not undo the last action.")
    summary = " · ".join(restored[:3])
    if by_voice:
        return _ans(f"Undid {summary.lower()}.", fast=True)
    return _act(f"Undid · {summary}", fast=True)


# ------------------------------------ expanded Omarchy system_action skill --

def _read_display_text_size():
    import re, shutil, subprocess
    if not shutil.which("omarchy-display-text-size"):
        return None
    try:
        r = subprocess.run(["omarchy-display-text-size"], capture_output=True, text=True, timeout=2.0)
        if r.returncode == 0 and (r.stdout or "").strip():
            m = re.search(r"\b(\d{1,2})\b", r.stdout)
            if m:
                return int(m.group(1))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return None


def system_action_run(cfg, kind="", target="", op="", value="", dry=False, confirmed=False):
    """Execute expanded Omarchy system actions (`sleep`, `restart`, `capture`, `menu`, `dock`, `text_size`)."""
    import re, shutil, subprocess
    k = str(kind or "").strip().lower()
    tgt = str(target or "").strip().lower()
    op_n = str(op or "").strip().lower()
    val = str(value or "").strip()

    if k == "sleep":
        if not dry and not confirmed and safety_settings(cfg)["confirm_destructive"]:
            raise Problem("Suspending the computer requires confirmation.")
        cmd = ["systemctl", "suspend"]
        if dry:
            return _act("Would suspend computer", command=cmd)
        run_command(cmd)
        return _act("Suspending…", command=cmd, silent=True)

    if k == "restart":
        if tgt not in ("audio", "bluetooth", "wifi", "shell"):
            raise Problem(f"Unknown restart target: {target!r}")
        if tgt == "shell" and not dry and not confirmed and safety_settings(cfg)["confirm_destructive"]:
            raise Problem("Restarting the Omarchy shell requires confirmation.")
        bin_name = f"omarchy-restart-{tgt}"
        if dry:
            return _act(f"Would restart {tgt}", command=[bin_name])
        if not shutil.which(bin_name):
            raise Problem(f"{bin_name} not found")
        run_command([bin_name])
        return _act(f"Restarted {tgt}", command=[bin_name], silent=False)

    if k == "capture":
        cap = tgt or op_n
        if cap == "ocr":
            cmd = ["omarchy-capture-text"]
            if dry:
                return _act("Would capture text from screen", command=cmd, silent=True)
            if not shutil.which(cmd[0]):
                raise Problem("omarchy-capture-text not found")
            run_command(cmd)
            return _act("Capture text", command=cmd, silent=True)
        if cap == "qr":
            cmd = ["omarchy-capture-qr"]
            if dry:
                return _act("Would scan QR code", command=cmd, silent=True)
            if not shutil.which(cmd[0]):
                raise Problem("omarchy-capture-qr not found")
            run_command(cmd)
            return _act("Scan QR", command=cmd, silent=True)
        if cap == "record":
            cmd = ["omarchy-capture-screenrecording"]
            if dry:
                return _act("Would toggle screen recording", command=cmd, silent=True)
            if not shutil.which(cmd[0]):
                raise Problem("omarchy-capture-screenrecording not found")
            run_command(cmd)
            return _act("Screen recording", command=cmd, silent=True)
        if cap == "record_stop":
            cmd = ["omarchy-capture-screenrecording", "--stop-recording"]
            if dry:
                return _act("Would stop screen recording", command=cmd)
            if not shutil.which(cmd[0]):
                raise Problem("omarchy-capture-screenrecording not found")
            run_command(cmd)
            return _act("Stopped recording", command=cmd)
        if cap == "record_status":
            if not shutil.which("omarchy-capture-screenrecording"):
                return _ans("Screen recording tool is not installed.")
            try:
                r = subprocess.run(
                    ["omarchy-capture-screenrecording", "--status"],
                    capture_output=True, text=True, timeout=2.0,
                )
                out = (r.stdout or "").strip().lower()
                active = r.returncode == 0 and bool(out) and not any(w in out for w in ("false", "inactive", "stopped", "idle", "off", "not recording"))
                return _ans("Screen recording is active." if active else "Screen recording is off.")
            except (OSError, subprocess.TimeoutExpired):
                return _ans("Could not read screen recording status.")
        raise Problem(f"Unknown capture action: {cap!r}")

    if k == "menu":
        m_tgt = tgt or op_n
        if m_tgt == "clipboard":
            cmd = ["omarchy-menu-clipboard"] if shutil.which("omarchy-menu-clipboard") else ["omarchy-shell", "shell", "toggle", "omarchy.clipboard"]
            if dry:
                return _act("Would open clipboard history", command=cmd, silent=True)
            if not shutil.which(cmd[0]):
                raise Problem("omarchy-menu-clipboard not found")
            run_command(cmd)
            return _act("Clipboard history", command=cmd, silent=True)
        if m_tgt == "emoji":
            cmd = ["omarchy-menu-emoji"] if shutil.which("omarchy-menu-emoji") else ["omarchy-shell", "shell", "toggle", "omarchy.emojis"]
            if dry:
                return _act("Would open emoji picker", command=cmd, silent=True)
            if not shutil.which(cmd[0]):
                raise Problem("omarchy-menu-emoji not found")
            run_command(cmd)
            return _act("Emoji picker", command=cmd, silent=True)
        raise Problem(f"Unknown menu target: {m_tgt!r}")

    if k == "dock":
        if op_n == "status":
            if not shutil.which("omarchy-dock"):
                return _ans("omarchy-dock is not installed.")
            try:
                r = subprocess.run(["omarchy-dock"], capture_output=True, text=True, timeout=2.0)
                out = " ".join((r.stdout or "").split()).strip()
                return _ans(f"Dock: {out}." if out else "Could not read dock status.")
            except (OSError, subprocess.TimeoutExpired):
                return _ans("Could not read dock status.")
        if op_n == "position":
            side = val.lower()
            if side not in ("top", "bottom", "left", "right"):
                raise Problem("Dock position must be top, bottom, left, or right.")
            cmd = ["omarchy-dock", "position", side]
            lbl = f"Dock · {side}"
        elif op_n == "background":
            style = "glassy" if val.lower() == "transparent" else val.lower()
            if style not in ("auto", "glassy", "none"):
                raise Problem("Dock background must be auto, glassy, or none.")
            cmd = ["omarchy-dock", "background", style]
            lbl = f"Dock · {style}"
        elif op_n in ("show", "on"):
            cmd, lbl = ["omarchy-dock", "visibility", "always"], "Dock · shown"
        elif op_n in ("hide", "off"):
            cmd, lbl = ["omarchy-dock", "visibility", "hidden"], "Dock · hidden"
        else:
            vis = "always"
            if shutil.which("omarchy-dock"):
                try:
                    cur = (subprocess.run(["omarchy-dock"], capture_output=True, text=True, timeout=2.0).stdout or "").lower()
                    vis = "always" if ("hidden" in cur or "off" in cur) else "hidden"
                except (OSError, subprocess.TimeoutExpired):
                    vis = "hidden"
            cmd = ["omarchy-dock", "visibility", vis]
            lbl = "Dock · shown" if vis == "always" else "Dock · hidden"
        if dry:
            return _act(f"Would update {lbl.lower()}", command=cmd, silent=True)
        if not shutil.which("omarchy-dock"):
            raise Problem("omarchy-dock not found")
        run_command(cmd)
        return _act(lbl, command=cmd, silent=True)

    if k == "text_size":
        if op_n == "status":
            cur = _read_display_text_size()
            return _ans(f"Display text size is {cur}." if cur is not None else "Could not read display text size.")
        if op_n == "reset":
            cmd, lbl = ["omarchy-display-text-size", "reset"], "Text size · reset"
        elif op_n == "set":
            m = re.search(r"(\d+)", val)
            if not m:
                raise Problem("Specify a display text size between 9 and 20")
            sz = max(9, min(20, int(m.group(1))))
            cmd, lbl = ["omarchy-display-text-size", str(sz)], f"Text size · {sz}"
        elif op_n in ("up", "down"):
            cur = _read_display_text_size()
            base_sz = cur if cur is not None else 14
            m = re.search(r"(\d+)", val)
            delta = max(1, min(6, int(m.group(1)))) if m else 1
            nxt = max(9, min(20, base_sz + (delta if op_n == "up" else -delta)))
            cmd, lbl = ["omarchy-display-text-size", str(nxt)], f"Text size · {nxt}"
        else:
            raise Problem(f"Unknown text size operation: {op_n!r}")
        if dry:
            return _act(f"Would set {lbl.lower()}", command=cmd, silent=True)
        if not shutil.which("omarchy-display-text-size"):
            raise Problem("omarchy-display-text-size not found")
        run_command(cmd)
        return _act(lbl, command=cmd, silent=True)

    raise Problem(f"Unknown system action kind: {kind!r}")
