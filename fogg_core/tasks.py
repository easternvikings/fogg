# ------------------------------------------------ background harness tasks --

def tasks_path():
    return os.path.join(STATE_DIR, "tasks.json")


def _task_events_path(tid):
    return os.path.join(RUN, f"task-{tid}.jsonl")


def _task_payload_path(tid):
    return os.path.join(RUN, f"task-{tid}.payload.json")


def _task_focus_path():
    return os.path.join(RUN, "task_focus.json")


_VIBE_CODE_KEYS = (
    "editing ", "writing ", "running:", "running command", "running over ssh",
    "bash", "pytest", "unittest", "cargo", "npm ", "pnpm", "yarn", "git ",
    "refactor", "implement", "compile", "build", "deploy", "install", "fix ",
    "patch", "script", "code", "test ", "tests",
)
_VIBE_SCAN_KEYS = (
    "reading ", "searching", "finding", "fetching", "inspecting", "looking at",
    "checking", "diagnos", "log", "journal", "pipewire", "bluetooth", "status",
    "summariz", "analyz", "monitor", "web ", "screen", "window", "list ",
)


def _infer_task_vibe(progress="", task="", state=""):
    """Classify a running task into a visual orb vibe: 'code', 'scan', 'ask', or ''."""
    if str(state or "").strip().lower() == "waiting_user":
        return "ask"
    prog = str(progress or "").strip().lower()
    if prog.startswith("waiting for approval") or prog.startswith("confirm"):
        return "ask"
    for text in (prog, str(task or "").strip().lower()):
        if not text:
            continue
        if any(k in text for k in _VIBE_CODE_KEYS):
            return "code"
        if any(k in text for k in _VIBE_SCAN_KEYS):
            return "scan"
    return ""


def _task_focus_load_locked():
    raw = _read_json(_task_focus_path(), default={})
    if not isinstance(raw, dict):
        raw = {}
    stack = [str(x) for x in (raw.get("stack") or []) if str(x or "").strip()]
    lingering = [x for x in (raw.get("lingering") or []) if isinstance(x, dict) and x.get("id")]
    try:
        seq = max(0, int(raw.get("route_seq") or 0))
    except (TypeError, ValueError):
        seq = 0
    return {
        "focused": str(raw.get("focused") or ""),
        "stack": stack,
        "route_seq": seq,
        "lingering": lingering,
    }


def _task_focus_save_locked(st):
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    _write_json_atomic(_task_focus_path(), st, mode=0o600, indent=2)


def _task_next_seat_locked(items, st):
    used = set()
    for t in items or ():
        s = t.get("seat")
        if isinstance(s, int) and 0 <= s <= 4:
            used.add(s)
    now_t = time.time()
    for l in st.get("lingering") or ():
        if float(l.get("until") or 0) > now_t:
            s = l.get("seat")
            if isinstance(s, int) and 0 <= s <= 4:
                used.add(s)
    for cand in range(5):
        if cand not in used:
            return cand
    return len(items) % 5


def _task_sync_focus_locked(items, st):
    """Keep focus stack, seats, and lingering entries consistent with live `items`."""
    now_t = time.time()
    live_ids = [str(t.get("id") or "") for t in items if t.get("id")]
    live_set = set(live_ids)
    changed = False

    # Prune expired lingering entries or any that collide with live ids.
    fresh_ling = [
        l for l in (st.get("lingering") or [])
        if float(l.get("until") or 0) > now_t and str(l.get("id") or "") not in live_set
    ]
    if len(fresh_ling) != len(st.get("lingering") or []):
        st["lingering"] = fresh_ling
        changed = True

    # Ensure every live task has a sticky seat 0..4.
    items_changed = False
    for t in items:
        if not isinstance(t.get("seat"), int) or not (0 <= t["seat"] <= 4):
            t["seat"] = _task_next_seat_locked(items, st)
            items_changed = True
        if not t.get("state"):
            t["state"] = "running"
            items_changed = True
        if "vibe" not in t:
            t["vibe"] = _infer_task_vibe(t.get("progress", ""), t.get("task", ""), t.get("state", ""))
            items_changed = True

    # Clean stack to live ids, append any missing live ids oldest-first.
    new_stack = [tid for tid in (st.get("stack") or []) if tid in live_set]
    for tid in live_ids:
        if tid not in new_stack:
            new_stack.append(tid)
    if new_stack != (st.get("stack") or []):
        st["stack"] = new_stack
        changed = True

    focused = str(st.get("focused") or "")
    if focused not in live_set:
        focused = new_stack[-1] if new_stack else ""
        if focused != str(st.get("focused") or ""):
            st["focused"] = focused
            changed = True

    if items_changed:
        _tasks_save(items)
    if changed:
        _task_focus_save_locked(st)
    return focused


def _task_focused_id():
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        return _task_sync_focus_locked(items, st)


def _overlay_free_for_task():
    return not read("recording") and not speaking_now() and not read("followup") and not read("stay")


def _task_short_label(text, max_len=72):
    clean = " ".join(str(text or "").split()).strip()
    if len(clean) <= max_len:
        return clean or "Background task"
    return clean[:max_len - 1].rstrip() + "…"


def _tasks_load():
    return _bg_load(tasks_path())


def _tasks_save(items):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    _write_json_atomic(tasks_path(), items, mode=0o600, indent=2)


def tasks_list():
    """Return currently alive tracked harness tasks sorted oldest-first."""
    with locked("tasks.lock"):
        raw = _read_json(tasks_path(), default=[])
        items = _tasks_load()
        if isinstance(raw, list) and len(items) != len(raw):
            _tasks_save(items)
        st = _task_focus_load_locked()
        _task_sync_focus_locked(items, st)
    items.sort(key=lambda t: float(t.get("started_at") or 0))
    return items


def _has_foreground_task():
    return any(t.get("mode") == "foreground" for t in tasks_list())


def _task_queue_count(t):
    q = t.get("queue")
    if isinstance(q, list):
        return len(q)
    try:
        return max(0, int(t.get("queued") or 0))
    except (TypeError, ValueError):
        return 0


def tasks_snapshot(limit=5):
    """Compact JSON-safe summary of active tasks for BarWidget, tray, and status CLI."""
    now_t = time.time()
    items = tasks_list()
    focused_id = _task_focused_id()
    out = []
    for t in items[:limit]:
        tid = str(t.get("id") or "")
        st_name = str(t.get("state") or "running")
        out.append({
            "id": tid,
            "seat": int(t.get("seat") if isinstance(t.get("seat"), int) else len(out)),
            "label": str(t.get("label") or t.get("task") or "Task")[:80],
            "progress": str(t.get("progress") or "Working on it…")[:80],
            "elapsed_s": max(0, int(now_t - float(t.get("started_at") or now_t))),
            "mode": str(t.get("mode") or "background"),
            "state": st_name,
            "vibe": str(t.get("vibe") or _infer_task_vibe(t.get("progress", ""), t.get("task", ""), st_name)),
            "queued": _task_queue_count(t),
            "focused": bool(tid and tid == focused_id),
            "backend": str(t.get("backend") or "local"),
            "t3_thread_id": str(t.get("t3_thread_id") or ""),
            "t3_link": str(t.get("t3_link") or ""),
        })
    return out


def running_tasks_context():
    """Live background-task context block injected into the router prompt."""
    items = tasks_list()
    if not items:
        return ""
    focused_id = _task_focused_id()
    now_t = time.time()
    lines = []
    for idx, t in enumerate(items[:5], start=1):
        tid = str(t.get("id") or "")
        el = max(0, int(now_t - float(t.get("started_at") or now_t)))
        step = str(t.get("progress") or "Working on it…").strip()[:80]
        lbl = str(t.get("label") or t.get("task") or "task").strip()[:96]
        tags = []
        if tid == focused_id:
            tags.append("FOCUSED")
        st_name = str(t.get("state") or "running")
        if st_name != "running":
            tags.append(st_name)
        qcnt = _task_queue_count(t)
        if qcnt > 0:
            tags.append(f"+{qcnt} queued")
        tag_str = f" [{', '.join(tags)}]" if tags else ""
        lines.append(f'- #{idx} [{tid}]{tag_str} "{lbl}" (running {el}s, step: {step})')
    return "Running background tasks:\n" + "\n".join(lines) + "\n"


def _task_notify_ui(count=None, *, active=None, route_fx=None):
    try:
        now_t = time.time()
        with locked("tasks.lock"):
            items = _tasks_load()
            st = _task_focus_load_locked()
            focused_id = _task_sync_focus_locked(items, st)
            lingering = list(st.get("lingering") or [])
        items.sort(key=lambda t: float(t.get("started_at") or 0))
        if count is None:
            count = len(items)
        msg = {
            "state": "tasks_changed",
            "count": int(count),
            "focused_task_id": focused_id,
        }
        task_objs = []
        for idx, t in enumerate(items[:5]):
            tid = str(t.get("id") or "")
            st_name = str(t.get("state") or "running")
            task_objs.append({
                "id": tid,
                "seat": int(t.get("seat") if isinstance(t.get("seat"), int) else idx),
                "label": str(t.get("label") or t.get("task") or "Task")[:80],
                "state": st_name,
                "vibe": str(t.get("vibe") or _infer_task_vibe(t.get("progress", ""), t.get("task", ""), st_name)),
                "queued": _task_queue_count(t),
                "progress": str(t.get("progress") or "Working on it…")[:100],
                "elapsed_s": max(0, int(now_t - float(t.get("started_at") or now_t))),
                "mode": str(t.get("mode") or "background")[:16],
            })
        for l in lingering:
            rem_ms = int(max(0.0, float(l.get("until") or 0) - now_t) * 1000)
            if rem_ms <= 100:
                continue
            task_objs.append({
                "id": str(l.get("id") or ""),
                "seat": int(l.get("seat") if isinstance(l.get("seat"), int) else 0),
                "label": str(l.get("label") or "Task")[:80],
                "state": str(l.get("state") or "done"),
                "vibe": str(l.get("vibe") or ""),
                "queued": 0,
                "progress": "",
                "elapsed_s": 0,
                "linger_ms": rem_ms,
            })
        msg["tasks"] = task_objs
        if isinstance(route_fx, dict) and route_fx.get("kind"):
            msg["route_fx"] = route_fx
        top = active
        if top is None and items:
            top = next((t for t in items if t.get("id") == focused_id), items[-1])
        if isinstance(top, dict) and int(count) > 0:
            msg["label"] = str(top.get("label") or top.get("task") or "Task")[:80]
            msg["progress"] = str(top.get("progress") or "Working on it…")[:100]
            msg["elapsed_s"] = max(0, int(now_t - float(top.get("started_at") or now_t)))
            msg["mode"] = str(top.get("mode") or "background")[:16]
        overlay_send(msg)
    except Exception:
        pass


def _restore_focused_task_overlay(cfg=None, *, auto=False):
    """Restore the currently focused live task onto the Spark overlay if idle. Returns True if restored."""
    if not _overlay_free_for_task():
        return False
    rfx = None
    chosen = None
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        fid = _task_sync_focus_locked(items, st)
        if fid:
            chosen = next((t for t in items if t.get("id") == fid), None)
        if chosen and auto:
            st["route_seq"] = int(st.get("route_seq") or 0) + 1
            _task_focus_save_locked(st)
            rfx = {"kind": "focus", "task_id": fid, "seq": st["route_seq"], "auto": True}
    if not chosen:
        return False
    tid = str(chosen.get("id") or "")
    prog = str(chosen.get("progress") or "Working on it…").strip()
    lbl = str(chosen.get("label") or chosen.get("task") or "").strip()
    st_name = str(chosen.get("state") or "running")
    vibe = str(chosen.get("vibe") or _infer_task_vibe(prog, chosen.get("task", ""), st_name))
    _task_notify_ui(route_fx=rfx)
    overlay(
        "thinking",
        text=prog,
        kind="command",
        heard=lbl,
        task_id=tid,
        vibe=vibe,
        confirm=(st_name == "waiting_user") or None,
    )
    if cfg is not None:
        ensure_orb = globals().get("ensure_orb_listener")
        if callable(ensure_orb):
            ensure_orb(cfg)
    return True


def _task_emit(ev_path, obj):
    import json
    try:
        os.makedirs(RUN, mode=0o700, exist_ok=True)
        with open(ev_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
            f.flush()
    except OSError:
        pass


def _task_update(tid, **fields):
    with locked("tasks.lock"):
        items = _tasks_load()
        changed = False
        for item in items:
            if item.get("id") == tid:
                item.update(fields)
                changed = True
                break
        if changed:
            _tasks_save(items)
        return changed


def _task_get_mode(tid):
    with locked("tasks.lock"):
        for item in _tasks_load():
            if item.get("id") == tid:
                return str(item.get("mode") or "background")
    return ""


def _task_background(tid):
    """Atomically switch a live foreground task to background mode. Returns True if switched."""
    with locked("tasks.lock"):
        items = _tasks_load()
        for item in items:
            if item.get("id") == tid:
                item["mode"] = "background"
                _tasks_save(items)
                return True
    return False


_ORDINAL_MAP = {
    "1": 0, "first": 0, "one": 0, "#1": 0, "task 1": 0, "initial": 0, "original": 0,
    "2": 1, "second": 1, "two": 1, "#2": 1, "task 2": 1,
    "3": 2, "third": 2, "three": 2, "#3": 2, "task 3": 2,
    "4": 3, "fourth": 3, "four": 3, "#4": 3, "task 4": 3,
    "5": 4, "fifth": 4, "five": 4, "#5": 4, "task 5": 4,
}


def _task_match_item(items, target="", focused_id=""):
    """Resolve a target specifier (id, label keyword, ordinal, next/prev, or empty=focused) to one task."""
    if not items:
        return None
    ordered = sorted(items, key=lambda t: float(t.get("started_at") or 0))
    q = str(target or "").strip().lower()
    if not q or q in ("current", "focused", "this", "active"):
        if focused_id:
            hit = next((t for t in ordered if t.get("id") == focused_id), None)
            if hit is not None:
                return hit
        return ordered[-1]
    if q in ("next", "prev", "previous", "other", "swap"):
        if len(ordered) == 1:
            return ordered[0]
        cur_idx = next((i for i, t in enumerate(ordered) if t.get("id") == focused_id), len(ordered) - 1)
        step = -1 if q in ("prev", "previous") else 1
        return ordered[(cur_idx + step) % len(ordered)]
    if q in ("last", "latest", "newest"):
        return ordered[-1]
    if q in _ORDINAL_MAP:
        idx = _ORDINAL_MAP[q]
        if 0 <= idx < len(ordered):
            return ordered[idx]
    for item in ordered:
        if str(item.get("id") or "").lower().startswith(q):
            return item
    for item in reversed(ordered):
        hay = " ".join(str(item.get(k) or "") for k in ("label", "task", "progress")).lower()
        if q in hay:
            return item
    return None


def task_focus(cfg, target="", *, auto=False, dry=False):
    """Focus a running task onto the Spark overlay and pin its Tier-1 memory slot."""
    rfx = None
    chosen = None
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        fid = _task_sync_focus_locked(items, st)
        chosen = _task_match_item(items, target, focused_id=fid)
        if chosen is None:
            return None
        tid = str(chosen.get("id") or "")
        if not dry:
            st["focused"] = tid
            st["stack"] = [x for x in (st.get("stack") or []) if x != tid] + [tid]
            st["route_seq"] = int(st.get("route_seq") or 0) + 1
            _task_focus_save_locked(st)
            rfx = {"kind": "focus", "task_id": tid, "seq": st["route_seq"], "auto": bool(auto)}
    if not dry and chosen is not None:
        sid = str(chosen.get("slot_id") or "").strip()
        if sid and callable(globals().get("memory_set_focused_slot")):
            memory_set_focused_slot(sid)
        _task_notify_ui(route_fx=rfx)
        if _overlay_free_for_task():
            prog = str(chosen.get("progress") or "Working on it…").strip()
            lbl = str(chosen.get("label") or chosen.get("task") or "").strip()
            st_name = str(chosen.get("state") or "running")
            vibe = str(chosen.get("vibe") or _infer_task_vibe(prog, chosen.get("task", ""), st_name))
            overlay(
                "thinking",
                text=prog,
                kind="command",
                heard=lbl,
                task_id=str(chosen.get("id") or ""),
                vibe=vibe,
                confirm=(st_name == "waiting_user") or None,
            )
    return chosen


def task_queue(cfg, target="", message="", *, dry=False):
    """Append a follow-up instruction to a running task's queue."""
    msg = " ".join(str(message or "").split()).strip()
    if not msg:
        raise Problem("No follow-up instruction provided to queue")
    rfx = None
    chosen = None
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        fid = _task_sync_focus_locked(items, st)
        chosen = _task_match_item(items, target, focused_id=fid)
        if chosen is None:
            return None
        q = list(chosen.get("queue") or [])
        if len(q) >= 3:
            raise Problem(f"Task {chosen.get('label') or chosen.get('id')} already has 3 queued follow-ups")
        if not dry:
            q.append(msg[:500])
            chosen["queue"] = q
            _tasks_save(items)
            st["route_seq"] = int(st.get("route_seq") or 0) + 1
            _task_focus_save_locked(st)
            rfx = {"kind": "queue", "task_id": str(chosen.get("id") or ""), "seq": st["route_seq"]}
    if not dry and chosen is not None:
        _task_notify_ui(route_fx=rfx)
    return chosen


def task_steer(cfg, target="", message="", *, dry=False):
    """Redirect a running task mid-flight with a new instruction."""
    import signal
    msg = " ".join(str(message or "").split()).strip()
    if not msg:
        raise Problem("No steering instruction provided")
    rfx = None
    chosen = None
    pid = 0
    t3_tid = ""
    t3_cmd = None
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        fid = _task_sync_focus_locked(items, st)
        chosen = _task_match_item(items, target, focused_id=fid)
        if chosen is None:
            return None
        if not dry:
            chosen["steer"] = msg[:500]
            _tasks_save(items)
            st["route_seq"] = int(st.get("route_seq") or 0) + 1
            _task_focus_save_locked(st)
            rfx = {"kind": "steer", "task_id": str(chosen.get("id") or ""), "seq": st["route_seq"]}
            pid = int(chosen.get("pid") or 0)
            t3_tid = str(chosen.get("t3_thread_id") or "").strip()
            t3_cmd = chosen.get("t3_command") or _default_t3_command()
    if not dry and chosen is not None:
        if pid and _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGUSR1)
            except OSError:
                pass
        if t3_tid:
            try:
                _t3_stop_thread(t3_cmd, t3_tid, timeout=3.0)
            except Exception:
                pass
        _task_notify_ui(route_fx=rfx)
    return chosen


def _task_pop_steer(tid):
    with locked("tasks.lock"):
        items = _tasks_load()
        for item in items:
            if item.get("id") == tid:
                msg = str(item.pop("steer", "") or "").strip()
                if msg:
                    _tasks_save(items)
                return msg
    return ""


def _task_pop_queue(tid):
    with locked("tasks.lock"):
        items = _tasks_load()
        for item in items:
            if item.get("id") == tid:
                q = list(item.get("queue") or [])
                if not q:
                    return ""
                nxt = str(q.pop(0) or "").strip()
                item["queue"] = q
                _tasks_save(items)
                return nxt
    return ""


def task_cancel(target="", dry=False):
    """Cancel one, matching, or all active tasks. Returns list of cancelled task dicts."""
    import signal
    q = str(target or "").strip().lower()
    want_all = q in ("all", "everything", "tasks", "*")
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        fid = _task_sync_focus_locked(items, st)
        if not items:
            return []
        if want_all:
            stopped, kept = list(items), []
        elif not q:
            # No target: cancel the focused (or most recently started) task.
            hit = _task_match_item(items, "", focused_id=fid)
            if hit is not None:
                stopped = [hit]
                kept = [t for t in items if t.get("id") != hit.get("id")]
            else:
                items.sort(key=lambda t: float(t.get("started_at") or 0))
                stopped, kept = [items[-1]], items[:-1]
        else:
            stopped, kept = [], []
            for item in items:
                hay = " ".join(str(item.get(k) or "") for k in ("id", "label", "task", "progress")).lower()
                if str(item.get("id") or "").lower().startswith(q) or q in hay:
                    stopped.append(item)
                else:
                    kept.append(item)
        if not dry and stopped:
            _tasks_save(kept)
            _task_sync_focus_locked(kept, st)
            for item in stopped:
                pid = int(item.get("pid") or 0)
                if pid and _pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass
                t3_tid = str(item.get("t3_thread_id") or "").strip()
                if t3_tid:
                    t3_cmd = item.get("t3_command") or _default_t3_command()
                    try:
                        _t3_stop_thread(t3_cmd, t3_tid, timeout=3.0)
                    except Exception:
                        pass
            rem = len(kept)
        else:
            rem = len(items)
    if not dry and stopped:
        _task_notify_ui(rem)
        if rem > 0:
            _restore_focused_task_overlay(auto=True)
    return stopped


def _announce_task_result(cfg, entry, res=None, error=None, *, other_running=False):
    """Deliver a finished background task's result once Fogg and the mic are idle."""
    heard = str(entry.get("heard") or entry.get("task") or "(background task)").strip()
    tid = str(entry.get("id") or "")
    label = str(entry.get("label") or heard)[:80]
    display_heard = f"Task · {label}" if other_running else heard
    if error:
        msg = f"Task failed: {str(error).strip()[:180]}"
        _announce_message(cfg, msg, heard=display_heard, source="task",
                          extra_event={"background_task": True, "task_id": tid, "task_error": str(error)[:240]},
                          allow_followup=False)
        return
    res = res or {}
    ans = str(res.get("answer") or "").strip()
    if res.get("silent") or not ans:
        log_event(
            heard=heard, window={},
            did=[{"route": "harness", "args": {"task": entry.get("task", "")},
                  "harness_tools": res.get("tools") or [], "silent": True}],
            background_task=True, task_id=tid,
        )
        return
    _announce_message(
        cfg, ans, heard=display_heard, source="task",
        extra_event={
            "background_task": True,
            "task_id": tid,
            "task_label": label,
            "harness_tools": res.get("tools") or [],
        },
        allow_followup=True,
    )


def _cmd_task_daemon(cfg, task_id):
    """Detached worker executing a single voice harness task (`fogg _task ID`)."""
    import json
    import signal
    import threading
    if not task_id:
        return 1
    cancel_ev = threading.Event()
    steer_ev = threading.Event()

    def _on_term(_sig, _frame):
        cancel_ev.set()

    def _on_steer(_sig, _frame):
        steer_ev.set()

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, _on_steer)

    ev_path = _task_events_path(task_id)
    pay_path = _task_payload_path(task_id)
    try:
        with open(pay_path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        payload = {}
    finally:
        try:
            os.unlink(pay_path)
        except OSError:
            pass

    if not payload or not payload.get("task"):
        with locked("tasks.lock"):
            items = [t for t in _tasks_load() if t.get("id") != task_id]
            _tasks_save(items)
            st = _task_focus_load_locked()
            _task_sync_focus_locked(items, st)
        _task_emit(ev_path, {"type": "error", "message": "Missing task payload"})
        _task_notify_ui()
        return 1

    eff_cfg = payload.get("cfg") if isinstance(payload.get("cfg"), dict) else cfg
    # Isolate Claude --resume if another harness task is already active so sessions never collide,
    # while binding this task to its own Tier 1 working slot so its state is still preserved.
    other_active = any(t.get("id") != task_id for t in tasks_list())
    req_slot_id = str(payload.get("slot_id") or "").strip()
    eff_slot_id = req_slot_id or (task_id if (other_active or payload.get("new_session")) else "")
    if eff_slot_id:
        _task_update(task_id, slot_id=eff_slot_id)
    last_prog_save = [0.0, ""]
    task_label = _task_short_label(payload.get("heard") or payload.get("task") or "")

    def _on_progress(text):
        s = str(text or "").strip()
        if not s:
            return
        st_name = "waiting_user" if s.lower().startswith("waiting for approval") else "running"
        vibe = _infer_task_vibe(s, task=str(payload.get("task") or ""), state=st_name)
        now_t = time.monotonic()
        if s != last_prog_save[1] or (now_t - last_prog_save[0]) >= 0.4:
            last_prog_save[0], last_prog_save[1] = now_t, s
            _task_update(task_id, progress=s[:100], state=st_name, vibe=vibe)
            _task_notify_ui()
        mode = _task_get_mode(task_id)
        if mode == "foreground":
            _task_emit(ev_path, {"type": "progress", "text": s, "vibe": vibe, "state": st_name})
        elif task_id == _task_focused_id() and _overlay_free_for_task():
            overlay(
                "thinking",
                text=s,
                kind="command",
                heard=task_label,
                task_id=task_id,
                vibe=vibe,
                confirm=(st_name == "waiting_user") or None,
            )

    def _on_delta(chunk):
        if chunk and _task_get_mode(task_id) == "foreground":
            _task_emit(ev_path, {"type": "delta", "text": str(chunk)})

    def _on_reset():
        if _task_get_mode(task_id) == "foreground":
            _task_emit(ev_path, {"type": "reset"})

    def _on_thread(t3_tid, t3_link):
        if t3_tid:
            _task_update(
                task_id,
                backend="t3",
                t3_thread_id=str(t3_tid),
                t3_link=str(t3_link or ""),
                t3_command=t3_settings(eff_cfg)["command"],
            )
            _task_notify_ui()

    def _stop_check():
        return cancel_ev.is_set() or steer_ev.is_set()

    cur_task_text = str(payload.get("task") or "")
    cur_heard_text = str(payload.get("heard") or "")
    cur_new_session = bool(payload.get("new_session")) or (other_active and not req_slot_id)
    cur_confirmed = bool(payload.get("confirmed"))
    res, err_msg = None, ""

    while not cancel_ev.is_set():
        steer_ev.clear()
        res, err_msg = None, ""
        try:
            res = harness_run(
                eff_cfg,
                task=cur_task_text,
                heard=cur_heard_text,
                window=payload.get("window") or {},
                history=str(payload.get("history") or ""),
                new_session=cur_new_session,
                stop=_stop_check,
                on_progress=_on_progress,
                on_delta=_on_delta,
                on_reset=_on_reset,
                on_thread=_on_thread,
                confirmed=cur_confirmed,
                save_session=not other_active,
                slot_id=eff_slot_id,
            )
        except TalkedOn:
            if steer_ev.is_set() and not cancel_ev.is_set():
                steer_msg = _task_pop_steer(task_id)
                steer_ev.clear()
                if steer_msg:
                    cur_task_text = f"User redirected this task mid-flight: {steer_msg}"
                    cur_heard_text = steer_msg
                    cur_new_session = False
                    cur_confirmed = False
                    _task_update(task_id, progress=f"Redirecting: {steer_msg[:72]}", state="running")
                    _task_notify_ui()
                    continue
            cancel_ev.set()
            break
        except Problem as e:
            err_msg = str(e)
        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}"[:240]

        if isinstance(res, dict) and res.get("slot_id") and not eff_slot_id:
            eff_slot_id = str(res["slot_id"])
            _task_update(task_id, slot_id=eff_slot_id)

        if cancel_ev.is_set() or err_msg:
            break

        # Check for a pending steer or queued follow-up on this task before finishing.
        steer_msg = _task_pop_steer(task_id)
        if steer_msg:
            cur_task_text = f"User redirected this task: {steer_msg}"
            cur_heard_text = steer_msg
            cur_new_session = False
            cur_confirmed = False
            _task_update(task_id, progress=f"Redirecting: {steer_msg[:72]}", state="running")
            _task_notify_ui()
            continue

        queued_msg = _task_pop_queue(task_id)
        if queued_msg:
            cur_task_text = queued_msg
            cur_heard_text = queued_msg
            cur_new_session = False
            cur_confirmed = False
            _task_update(task_id, progress=f"Next: {queued_msg[:72]}", state="running")
            _task_notify_ui()
            continue
        break

    # Atomically claim completion ownership under tasks.lock.
    entry, rem_count, auto_rfx = None, 0, None
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        prev_focused = str(st.get("focused") or "")
        kept = []
        for item in items:
            if item.get("id") == task_id:
                entry = item
            else:
                kept.append(item)
        _tasks_save(kept)
        rem_count = len(kept)
        if entry is not None and not cancel_ev.is_set() and rem_count > 0:
            # Record a brief lingering lobe so the orb blooms & coalesces cleanly.
            st["lingering"] = [
                l for l in (st.get("lingering") or []) if l.get("id") != task_id
            ] + [{
                "id": task_id,
                "seat": int(entry.get("seat") if isinstance(entry.get("seat"), int) else 0),
                "label": str(entry.get("label") or entry.get("task") or "Task")[:80],
                "state": "failed" if err_msg else "done",
                "vibe": str(entry.get("vibe") or ""),
                "until": time.time() + 2.4,
            }]
        new_focused = _task_sync_focus_locked(kept, st)
        if rem_count > 0 and prev_focused == task_id and new_focused and new_focused != task_id:
            st["route_seq"] = int(st.get("route_seq") or 0) + 1
            _task_focus_save_locked(st)
            auto_rfx = {"kind": "focus", "task_id": new_focused, "seq": st["route_seq"], "auto": True}
        elif entry is not None and not cancel_ev.is_set() and rem_count > 0:
            _task_focus_save_locked(st)
        if entry is not None and entry.get("mode") == "foreground" and not cancel_ev.is_set():
            if err_msg:
                _task_emit(ev_path, {"type": "error", "message": err_msg})
            else:
                _task_emit(ev_path, {"type": "done", "result": res or {}})

    _task_notify_ui(rem_count, route_fx=auto_rfx)

    if cancel_ev.is_set() or entry is None:
        try:
            os.unlink(ev_path)
        except OSError:
            pass
        return 0

    if entry.get("mode") == "background":
        try:
            os.unlink(ev_path)
        except OSError:
            pass
        _announce_task_result(eff_cfg, entry, res=res, error=err_msg or None, other_running=(rem_count > 0))
        if rem_count > 0:
            _restore_focused_task_overlay(eff_cfg, auto=False)
    return 0


def _drain_task_events(ev_path, offset):
    """Read complete JSONL lines from `ev_path` starting at byte `offset`."""
    import json
    events = []
    try:
        with open(ev_path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return events, offset
    if not data:
        return events, offset
    last_nl = data.rfind(b"\n")
    if last_nl < 0:
        return events, offset
    chunk = data[:last_nl + 1]
    offset += len(chunk)
    for line in chunk.splitlines():
        try:
            obj = json.loads(line.decode("utf-8", errors="replace"))
            if isinstance(obj, dict):
                events.append(obj)
        except ValueError:
            continue
    return events, offset


def harness_start_and_wait(cfg, task, heard="", window=None, history="", new_session=False,
                           stop=None, abort_check=None, on_progress=None, on_delta=None,
                           confirmed=False, slot_id=""):
    """Launch a voice harness task in a detached worker and stream it in the foreground.

    If interrupted while `harness.on_interrupt == 'background'` (and not an explicit
    abort), transitions the worker cleanly to background mode and raises BackgroundedTask
    so the voice turn releases `busy` immediately while the command keeps running.
    """
    import json
    import uuid
    hs = harness_settings(cfg)
    active = tasks_list()
    if len(active) >= hs["max_concurrent"]:
        raise Problem(f"Already running {hs['max_concurrent']} tasks — cancel one first")

    tid = uuid.uuid4().hex[:8]
    label = _task_short_label(heard or task)
    init_vibe = _infer_task_vibe(task=task)
    ev_path = _task_events_path(tid)
    pay_path = _task_payload_path(tid)
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    fd = os.open(pay_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({
            "task": task, "heard": heard, "window": window or {},
            "history": history, "new_session": bool(new_session), "confirmed": bool(confirmed),
            "slot_id": str(slot_id or ""),
            "cfg": cfg if isinstance(cfg, dict) else {},
        }, f, ensure_ascii=False, default=str)

    spawn_rfx = None
    with locked("tasks.lock"):
        items = _tasks_load()
        st = _task_focus_load_locked()
        _task_sync_focus_locked(items, st)
        seat = _task_next_seat_locked(items, st)
        had_other = len(items) > 0
        entry = {
            "id": tid,
            "pid": 0,
            "seat": seat,
            "task": task[:240],
            "heard": str(heard or "")[:240],
            "label": label,
            "mode": "foreground",
            "state": "running",
            "vibe": init_vibe,
            "queue": [],
            "slot_id": str(slot_id or ""),
            "progress": "Working on it…",
            "started_at": time.time(),
        }
        items.append(entry)
        _tasks_save(items)
        st["focused"] = tid
        st["stack"] = [x for x in (st.get("stack") or []) if x != tid] + [tid]
        if had_other:
            st["route_seq"] = int(st.get("route_seq") or 0) + 1
            spawn_rfx = {"kind": "spawn", "task_id": tid, "seq": st["route_seq"]}
        _task_focus_save_locked(st)
        count = len(items)

    task_env = {
        **os.environ,
        "FOGG_RUNTIME_DIR": RUN,
        "FOGG_STATE_DIR": STATE_DIR,
        "FOGG_CONFIG_DIR": CONFIG_DIR,
    }
    proc = spawn([sys.executable, os.path.realpath(__file__), "_task", tid], log_name="tasks.log", env=task_env)
    _task_update(tid, pid=proc.pid)
    _task_notify_ui(count, route_fx=spawn_rfx)
    ensure_orb = globals().get("ensure_orb_listener")
    if callable(ensure_orb):
        ensure_orb(cfg)

    def _emit_prog(text, vibe="", state="running"):
        if on_progress is None:
            return
        try:
            on_progress(text, task_id=tid, vibe=vibe, state=state)
        except TypeError:
            on_progress(text)

    _emit_prog("Working on it…", vibe=init_vibe, state="running")

    reset_cb = getattr(on_delta, "_on_reset", None) if on_delta is not None else None
    offset = 0
    while True:
        events, offset = _drain_task_events(ev_path, offset)
        for ev in events:
            etype = ev.get("type")
            if etype == "progress":
                _emit_prog(
                    str(ev.get("text") or ""),
                    vibe=str(ev.get("vibe") or ""),
                    state=str(ev.get("state") or "running"),
                )
            elif etype == "delta" and on_delta is not None:
                on_delta(str(ev.get("text") or ""))
            elif etype == "reset" and reset_cb is not None:
                reset_cb()
            elif etype == "done":
                try:
                    os.unlink(ev_path)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.2)
                except Exception:
                    pass
                return ev.get("result") or {}
            elif etype == "error":
                try:
                    os.unlink(ev_path)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.2)
                except Exception:
                    pass
                raise Problem(str(ev.get("message") or "Voice harness failed"))

        if stop and stop():
            should_abort = (hs["on_interrupt"] == "abort") or bool(abort_check and abort_check())
            if should_abort:
                task_cancel(tid)
                try:
                    os.unlink(ev_path)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
                raise TalkedOn()
            if _task_background(tid):
                import threading as _th
                _th.Thread(target=proc.wait, daemon=True).start()
                _task_notify_ui()
                raise BackgroundedTask(task_id=tid, label=label)
            # Race: daemon finished right before we locked tasks.lock. Drain result & announce if needed.
            import threading as _th
            _th.Thread(target=proc.wait, daemon=True).start()
            tail_evs, _ = _drain_task_events(ev_path, offset)
            try:
                os.unlink(ev_path)
            except OSError:
                pass
            for tev in tail_evs:
                if tev.get("type") == "done":
                    res = tev.get("result") or {}
                    ans = str(res.get("answer") or "").strip()
                    if ans and not res.get("silent"):
                        spawn([sys.executable, os.path.realpath(__file__), "announce", "--heard", heard or label, ans],
                              log_name="tasks.log")
                elif tev.get("type") == "error":
                    msg = f"Task failed: {str(tev.get('message') or 'error')[:180]}"
                    spawn([sys.executable, os.path.realpath(__file__), "announce", "--heard", heard or label, msg],
                          log_name="tasks.log")
            _task_notify_ui()
            raise BackgroundedTask(task_id=tid, label=label)

        if not _pid_alive(proc.pid):
            # Final drain in case the daemon wrote done/error just before exiting.
            tail_evs, offset = _drain_task_events(ev_path, offset)
            try:
                os.unlink(ev_path)
            except OSError:
                pass
            for ev in tail_evs:
                if ev.get("type") == "done":
                    return ev.get("result") or {}
                if ev.get("type") == "error":
                    raise Problem(str(ev.get("message") or "Voice harness failed"))
            with locked("tasks.lock"):
                kept = [t for t in _tasks_load() if t.get("id") != tid]
                _tasks_save(kept)
                st = _task_focus_load_locked()
                _task_sync_focus_locked(kept, st)
            _task_notify_ui()
            raise Problem("Voice harness exited unexpectedly")
        time.sleep(0.03)


def task_run(cfg, op="", target="", value="", message="", dry=False):
    """Voice & CLI control for running background tasks, focus stack, queue/steer, and interrupt mode."""
    act = str(op or "").strip().lower() or "list"
    tgt = str(target or "").strip()
    val = str(value or "").strip().lower()
    msg = str(message or "").strip() or (str(value or "").strip() if act in ("queue", "steer") else "")

    if act in ("list", "status", "check"):
        items = tasks_list()
        if not items:
            return _ans("No tasks running.", tasks=0)
        focused_id = _task_focused_id()
        now_t = time.time()
        parts = []
        for idx, t in enumerate(items, start=1):
            el = max(1, int(now_t - float(t.get("started_at") or now_t)))
            step = str(t.get("progress") or "").strip()
            lbl = str(t.get("label") or t.get("task") or "task").strip()
            qcnt = _task_queue_count(t)
            extra = []
            if t.get("id") == focused_id and len(items) > 1:
                extra.append("focused")
            if step and step != "Working on it…":
                extra.append(step)
            if qcnt > 0:
                extra.append(f"+{qcnt} queued")
            extra.append(f"{el}s")
            parts.append(f"{idx}. {lbl} ({', '.join(extra)})")
        prefix = "Running 1 task" if len(items) == 1 else f"Running {len(items)} tasks"
        return _ans(f"{prefix}: {'; '.join(parts)}.", tasks=len(items))

    if act in ("focus", "switch", "back", "return"):
        chosen = task_focus(cfg, target=tgt, dry=dry)
        if chosen is None:
            return _ans(f"No running task matching {tgt}." if tgt else "No tasks running.")
        lbl = str(chosen.get("label") or chosen.get("task") or "task").strip()
        if dry:
            return _ans(f"Would focus {lbl}.")
        return _act(f"Focused · {lbl}", silent=True, task_id=str(chosen.get("id") or ""))

    if act in ("queue", "append", "add", "followup"):
        chosen = task_queue(cfg, target=tgt, message=msg, dry=dry)
        if chosen is None:
            return _ans(f"No running task matching {tgt}." if tgt else "No tasks running.")
        lbl = str(chosen.get("label") or chosen.get("task") or "task").strip()
        if dry:
            return _ans(f"Would queue on {lbl}: {msg}")
        return _act(f"Queued · {lbl}", silent=True, task_id=str(chosen.get("id") or ""))

    if act in ("steer", "redirect", "amend"):
        chosen = task_steer(cfg, target=tgt, message=msg, dry=dry)
        if chosen is None:
            return _ans(f"No running task matching {tgt}." if tgt else "No tasks running.")
        lbl = str(chosen.get("label") or chosen.get("task") or "task").strip()
        if dry:
            return _ans(f"Would redirect {lbl}: {msg}")
        return _act(f"Redirected · {lbl}", silent=True, task_id=str(chosen.get("id") or ""))

    if act in ("open", "show", "t3"):
        items = tasks_list()
        chosen = _task_match_item(items, tgt, focused_id=_task_focused_id()) if items else None
        t3_tid = str((chosen or {}).get("t3_thread_id") or "")
        t3_lnk = str((chosen or {}).get("t3_link") or "")
        if not t3_tid and not t3_lnk:
            saved = _harness_load_session(cfg)
            t3_tid = str(saved.get("t3_thread_id") or "")
            t3_lnk = str(saved.get("t3_link") or "")
        if not t3_connected(cfg) and not t3_tid and not t3_lnk:
            return _ans("T3 Code is not connected. Connect it in Fogg Settings or run fogg t3 connect.")
        if dry:
            return _ans("Would open the task in T3 Code.")
        t3_open(cfg, thread_id=t3_tid, link=t3_lnk)
        return _act("Opening T3 Code", silent=True, t3_thread_id=t3_tid, t3_link=t3_lnk)

    if act in ("cancel", "stop", "abort", "kill"):
        stopped = task_cancel(target=tgt, dry=dry)
        if not stopped:
            return _ans(f"No running task matching {tgt}." if tgt else "No tasks running.", cancelled=0)
        if dry:
            desc = stopped[0]["label"] if len(stopped) == 1 else f"{len(stopped)} tasks"
            return _ans(f"Would cancel {desc}.", cancelled=len(stopped))
        if len(stopped) == 1:
            return _ans(f"Cancelled {stopped[0]['label']}.", cancelled=1)
        return _ans(f"Cancelled {len(stopped)} tasks.", cancelled=len(stopped))

    if act in ("mode", "interrupt", "on_interrupt"):
        cur = harness_settings(cfg)["on_interrupt"]
        if not val or val in ("status", "check", "get"):
            return _ans(
                "Tasks keep running in the background when you interrupt."
                if cur == "background"
                else "Interrupting aborts the running task."
            )
        target_mode = ("abort" if cur == "background" else "background") if val in ("toggle", "flip", "switch") else _parse_harness_on_interrupt(val)
        if dry:
            return _ans(
                "Would keep tasks running in the background on interrupt."
                if target_mode == "background"
                else "Would abort tasks on interrupt."
            )
        applied = update_config({("harness", "on_interrupt"): target_mode})
        target_mode = str(applied[("harness", "on_interrupt")])
        if isinstance(cfg, dict):
            cfg.setdefault("harness", {})["on_interrupt"] = target_mode
        return _ans(
            "Tasks will keep running in the background when you interrupt."
            if target_mode == "background"
            else "Interrupting will now abort the running task."
        )

    raise Problem(f"Unknown task operation: {op}")


def cmd_task(cfg, argv):
    """fogg task list | focus [ID|next|prev] | queue [ID] TEXT | steer [ID] TEXT | open [ID] | cancel [ID|all] | mode [...]"""
    what = argv[0].lower() if argv else "list"
    rest = argv[1:]
    if what in ("list", "status"):
        items = tasks_list()
        if not items:
            print("No tasks running.")
            return 0
        fid = _task_focused_id()
        now_t = time.time()
        for t in items:
            el = max(0, int(now_t - float(t.get("started_at") or now_t)))
            btag = "t3" if (t.get("backend") == "t3" or t.get("t3_thread_id")) else str(t.get("mode", "bg"))
            star = "*" if t.get("id") == fid else " "
            qcnt = _task_queue_count(t)
            qtag = f" (+{qcnt})" if qcnt > 0 else ""
            print(f"{star} {t['id']}  [{btag}]  {el:3d}s  {t.get('label', '')}{qtag}  —  {t.get('progress', '')}")
        return 0
    if what in ("focus", "switch"):
        res = task_run(cfg, op="focus", target=" ".join(rest).strip())
        if res.get("label"):
            print(res["label"])
        return 0
    if what in ("queue", "append", "steer", "redirect"):
        if not rest:
            print(f"Usage: fogg task {what} [ID] MESSAGE", file=sys.stderr)
            return 1
        items = tasks_list()
        tgt = ""
        msg = " ".join(rest).strip()
        if len(rest) >= 2 and _task_match_item(items, rest[0]) is not None:
            tgt = rest[0]
            msg = " ".join(rest[1:]).strip()
        res = task_run(cfg, op=what, target=tgt, message=msg)
        if res.get("label"):
            print(res["label"])
        return 0
    if what in ("open", "show", "t3"):
        res = task_run(cfg, op="open", target=" ".join(rest).strip())
        if res.get("label"):
            print(res["label"])
        return 0
    if what in ("cancel", "stop", "abort"):
        res = task_run(cfg, op="cancel", target=" ".join(rest).strip())
        print(res["label"])
        return 0
    if what in ("mode", "on_interrupt"):
        res = task_run(cfg, op="mode", value=(rest[0] if rest else "status"))
        print(res["label"])
        return 0
    print("Usage: fogg task list | focus [ID|next|prev] | queue [ID] TEXT | steer [ID] TEXT | open [ID] | cancel [ID|all] | mode [background|abort|toggle|status]", file=sys.stderr)
    return 1


