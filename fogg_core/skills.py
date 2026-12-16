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
        turns.append({"time": str(ev.get("time") or ""), "heard": heard, "reply": reply.strip()})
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


def _open_meteo_weather(place, timeout=3.5):
    import json, urllib.parse, urllib.request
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
        fc_url = (f"https://api.open-meteo.com/v1/forecast?latitude={hit['latitude']}&longitude={hit['longitude']}"
                  "&current=temperature_2m,weather_code,wind_speed_10m")
        with urllib.request.urlopen(urllib.request.Request(fc_url, headers=headers), timeout=timeout) as r:
            cur = json.load(r).get("current") or {}
        if "temperature_2m" not in cur:
            return ""
        temp, wind = int(round(float(cur["temperature_2m"]))), int(round(float(cur.get("wind_speed_10m") or 0)))
        wcode = cur.get("weather_code")
        cond = WMO_WEATHER.get(int(wcode), "") if wcode is not None else ""
        parts = [f"{name}: {cond}" if cond else name, f"{temp}°C"] + ([f"wind {wind} km/h"] if wind > 0 else [])
        return ", ".join(parts) + "."
    except Exception:
        return ""


def _weather_lookup(location="", timeout=4.0):
    import shutil, subprocess, urllib.parse, urllib.request
    loc = (location or "").strip()
    local_only = not loc
    if local_only and shutil.which("omarchy-weather-location"):
        try:
            r = subprocess.run(["omarchy-weather-location"], capture_output=True, text=True, timeout=2.0)
            if r.returncode == 0 and r.stdout.strip():
                loc = r.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    if loc and (wx := _open_meteo_weather(loc, timeout=min(timeout, 3.5))):
        return wx
    if local_only and shutil.which("omarchy-weather-status"):
        try:
            r = subprocess.run(["omarchy-weather-status"], capture_output=True, text=True, timeout=timeout)
            if r.returncode == 0 and r.stdout.strip() and "unavailable" not in r.stdout.lower():
                return _format_weather_text(r.stdout)
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        url = f"https://wttr.in/{urllib.parse.quote(loc, safe='')}?format=%l:+%C,+%t,+wind+%w"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8.0"}), timeout=min(timeout, 3.0)) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
        if body and "unknown location" not in body.lower() and "<html" not in body.lower():
            return _format_weather_text(body)
    except Exception:
        pass
    return ""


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
        local_words = ("local", "here", "current", "my location", "my area")
        loc = "" if location.strip().lower() in local_words else location.strip()
        if not loc:
            import re
            if m := re.search(r"\b(?:weather|temperature)\s+(?:in|for|at)\s+([A-Za-z][A-Za-z\s\-]{1,40}?)(?:[?.!,]|$)", q, flags=re.I):
                if m.group(1).strip().lower() not in local_words:
                    loc = m.group(1).strip()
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
        if act in ("list", "status"):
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
                return _act("Would mute microphone" if muting else "Would unmute microphone")
            set_mic_mute(muting)
            return _act("Mic muted" if muting else "Mic on")
        if dry:
            return _act("Would toggle microphone mute")
        cmd = ["omarchy-audio-input-mute"] if shutil.which("omarchy-audio-input-mute") else ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"]
        subprocess.run(cmd, timeout=3, check=False)
        _notify_system_ui(refresh_indicators=True)
        return _act("Mic muted" if mic_is_muted() else "Mic on")

    if ctrl == "brightness":
        num_m = re.search(r"(\d+)", tgt)
        num = max(1, min(100, int(num_m.group(1)))) if num_m else None
        if shutil.which("omarchy-brightness-display"):
            if act == "status":
                val = (subprocess.run(["omarchy-brightness-display", "--no-osd"], capture_output=True, text=True, timeout=4).stdout or "").strip()
                return _ans(f"Display brightness is {val}." if val else "Could not read display brightness.")
            arg = (f"+{num or 10}%" if act == "up" else f"{num or 10}%-" if act == "down"
                   else act if act in ("on", "off") else f"{num}%" if num is not None else "")
            if not arg:
                raise Problem("Specify brightness up, down, or a percentage")
            if dry:
                return _act(f"Would set brightness {arg}")
            _run_checked(["omarchy-brightness-display", arg], "Could not adjust brightness", timeout=5)
            return _act(f"Brightness · {arg}")
        if shutil.which("brightnessctl"):
            if act == "status":
                cur_r = subprocess.run(["brightnessctl", "get"], capture_output=True, text=True, timeout=3)
                max_r = subprocess.run(["brightnessctl", "max"], capture_output=True, text=True, timeout=3)
                try:
                    pct = int(round(100 * int(cur_r.stdout.strip()) / max(1, int(max_r.stdout.strip()))))
                    return _ans(f"Display brightness is {pct}%.")
                except (ValueError, ZeroDivisionError):
                    return _ans("Could not read display brightness.")
            arg = (f"+{num or 10}%" if act == "up" else f"{num or 10}%-" if act == "down"
                   else "100%" if act == "on" else "1%" if act == "off"
                   else f"{num}%" if num is not None else "")
            if not arg:
                raise Problem("Specify brightness up, down, or a percentage")
            if dry:
                return _act(f"Would set brightness {arg}")
            _run_checked(["brightnessctl", "set", arg], "Could not adjust brightness", timeout=5)
            return _act(f"Brightness · {arg}")
        raise Problem(f"No brightness tool found ({pkg_install_hint('brightnessctl')})")

    if ctrl in ("dnd", "notifications", "do_not_disturb"):
        if shutil.which("omarchy-shell"):
            if act == "status":
                st = (subprocess.run(["omarchy-shell", "notifications", "isDnd"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
                return _ans(f"Do not disturb is {st or 'unknown'}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications")
                subprocess.run(["omarchy-shell", "notifications", "dismissAll"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed")
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}")
                subprocess.run(["omarchy-shell", "notifications", "setDnd", act], capture_output=True, text=True, timeout=3)
                _notify_system_ui(refresh_indicators=True)
                return _act(f"Do not disturb {act}")
            if dry:
                return _act("Would toggle do not disturb")
            st = (subprocess.run(["omarchy-shell", "notifications", "toggleDnd"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
            _notify_system_ui(refresh_indicators=True)
            return _act(f"Do not disturb {st}" if st in ("on", "off") else "Do not disturb toggled")
        if shutil.which("swaync-client"):
            if act == "status":
                out = (subprocess.run(["swaync-client", "-D"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
                st = "on" if out == "true" else ("off" if out == "false" else "unknown")
                return _ans(f"Do not disturb is {st}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications")
                subprocess.run(["swaync-client", "-C"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed")
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}")
                subprocess.run(["swaync-client", "-dn" if act == "on" else "-df"], capture_output=True, text=True, timeout=3)
                return _act(f"Do not disturb {act}")
            if dry:
                return _act("Would toggle do not disturb")
            out = (subprocess.run(["swaync-client", "-d"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
            st = "on" if out == "true" else ("off" if out == "false" else "")
            return _act(f"Do not disturb {st}" if st else "Do not disturb toggled")
        if shutil.which("makoctl"):
            if act == "status":
                out = (subprocess.run(["makoctl", "mode"], capture_output=True, text=True, timeout=3).stdout or "").lower()
                st = "on" if "do-not-disturb" in out else "off"
                return _ans(f"Do not disturb is {st}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications")
                subprocess.run(["makoctl", "dismiss", "-a"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed")
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}")
                subprocess.run(["makoctl", "mode", "-a" if act == "on" else "-r", "do-not-disturb"], capture_output=True, text=True, timeout=3)
                return _act(f"Do not disturb {act}")
            if dry:
                return _act("Would toggle do not disturb")
            out = (subprocess.run(["makoctl", "mode", "-t", "do-not-disturb"], capture_output=True, text=True, timeout=3).stdout or "").lower()
            st = "on" if "do-not-disturb" in out else "off"
            return _act(f"Do not disturb {st}")
        if shutil.which("dunstctl"):
            if act == "status":
                out = (subprocess.run(["dunstctl", "is-paused"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
                st = "on" if out == "true" else ("off" if out == "false" else "unknown")
                return _ans(f"Do not disturb is {st}.")
            if act == "dismiss":
                if dry:
                    return _act("Would dismiss notifications")
                subprocess.run(["dunstctl", "close-all"], capture_output=True, text=True, timeout=3)
                return _act("Notifications dismissed")
            if act in ("on", "off"):
                if dry:
                    return _act(f"Would turn do not disturb {act}")
                subprocess.run(["dunstctl", "set-paused", "true" if act == "on" else "false"], capture_output=True, text=True, timeout=3)
                return _act(f"Do not disturb {act}")
            if dry:
                return _act("Would toggle do not disturb")
            subprocess.run(["dunstctl", "set-paused", "toggle"], capture_output=True, text=True, timeout=3)
            out = (subprocess.run(["dunstctl", "is-paused"], capture_output=True, text=True, timeout=3).stdout or "").strip().lower()
            st = "on" if out == "true" else ("off" if out == "false" else "")
            return _act(f"Do not disturb {st}" if st else "Do not disturb toggled")
        raise Problem("No notification daemon found (supported: omarchy-shell, swaync, mako, dunst)")

    if ctrl == "bluetooth":
        if act in ("list", "status"):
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
