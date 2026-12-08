# ------------------------------------------------------ plain dictation --
#
# Lean, standalone speech-to-text dictation (default: Left Alt) that bypasses
# the LLM router completely, streams live previews on the dictation spark, and
# types the finalized transcript directly at the cursor.


def _parse_dictation_output(raw):
    s = str(raw if raw is not None else "type").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("type", "cursor", "typing", "keyboard", "direct"):
        return "type"
    if s in ("clipboard", "copy", "paste"):
        return "clipboard"
    raise Problem(f"Invalid dictation output: {raw!r} (expected 'type' or 'clipboard').")


def _parse_dictation_trailing(raw):
    if raw is None:
        return ""
    s = str(raw)
    low = s.strip().lower()
    if low in ("none", "off", "empty"):
        return ""
    if low == "space":
        return " "
    if low in ("enter", "newline", "return"):
        return "\n"
    return s


def dictation_settings(cfg):
    """Normalized [dictation] configuration."""
    d = cfg.get("dictation", {}) if isinstance(cfg, dict) else {}
    try:
        output = _parse_dictation_output(d.get("output", "type"))
    except Problem:
        output = "type"
    trailing = _parse_dictation_trailing(d.get("trailing", ""))
    try:
        max_seconds = max(10, min(3600, int(d.get("max_seconds", 300))))
    except (TypeError, ValueError):
        max_seconds = 300
    return {
        "enabled": bool(d.get("enabled", True)),
        "output": output,
        "trailing": trailing,
        "max_seconds": max_seconds,
    }


def detect_dictation_keys(binds=None):
    """Return formatted Hyprland shortcut chords bound to `fogg dictate`."""
    import re
    if binds is None:
        binds = _hypr_json("binds", [])
    found = []
    for b in binds:
        if not isinstance(b, dict) or b.get("release"):
            continue
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        arg_match = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)\s+dictate\s+(?:down|toggle)\b', arg))
        desc_match = "fogg" in desc and "dictat" in desc and "released" not in desc
        if not (arg_match or desc_match):
            continue
        chord = _format_hypr_activation_chord(int(b.get("modmask") or 0), b.get("key") or "", b.get("keycode") or 0)
        if chord and chord not in found:
            found.append(chord)
    found.sort(key=lambda s: (0 if s == "Left Alt" else 1, s.count("+"), len(s), s))
    return found


_ORIG_DETECT_DICTATION_KEYS = detect_dictation_keys


def _dictation_worker_alive(session):
    pid, _, its = read("worker").partition(" ")
    if its != session or not pid.isdigit():
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"_dictate_worker" in f.read()
    except OSError:
        return False


def _cancel_dictation_locked(now):
    """Cancel an active dictation recording while holding `lock`."""
    cur_rec = read("recording")
    backend = read("rec_backend")
    remove("recording")
    remove("rec_kind")
    remove("rec_backend")
    remove("latched")
    remove("dictate_target")
    if cur_rec and backend == "voxtype" and voxtype_state() == "recording":
        try:
            voxtype("record", "cancel", timeout=5)
        except Exception:
            pass
    write("cancel_at", now)


def _dictate_audio_hold_ready_locked(ks, session, now):
    if read("recording") != session or _release_matches(read("release"), session) or read("claimed") == session:
        return "cancelled"
    mode = read("dictate_mode")
    pressed = read_ms("dictate_pressed")
    if mode == "started" and pressed > 0:
        return "ready" if (now - pressed) >= ks["tap_ms"] else "wait"
    if read("latched") == session:
        return "ready"
    if session.isdigit() and (now - int(session)) >= ks["tap_ms"]:
        return "ready"
    return "wait"


def _start_deferred_dictate_audio_hold(cfg, session, stop_event):
    """Hold MPRIS audio only after a brief Alt press can no longer be an Alt+Tab chord."""
    import threading
    ks = keys_settings(cfg)

    def _wait_and_hold():
        while not stop_event.is_set():
            with locked("lock"):
                if stop_event.is_set():
                    return
                status = _dictate_audio_hold_ready_locked(ks, session, now_ms())
            if status == "cancelled":
                return
            if status == "ready":
                if stop_event.is_set() or read("recording") != session or _release_matches(read("release"), session):
                    return
                audio_hold(cfg, "fogg-key")
                if stop_event.is_set() or read("recording") != session:
                    audio_release(cfg, "fogg-key")
                return
            stop_event.wait(0.015)

    t = threading.Thread(target=_wait_and_hold, name="fogg-dictate-audio-defer", daemon=True)
    t.start()
    return t


def _dictation_hint(cfg):
    """Bias dictation with custom vocabulary & apps, without Fogg's wake-word hint."""
    return build_stt_hint(cfg, "")


def _dictate_idle_or_restore(cfg, *, reason="cancel"):
    """Restore any live focused agent task on the Spark, or dismiss to idle."""
    restore = globals().get("_restore_focused_task_overlay")
    if callable(restore) and restore(cfg):
        return
    overlay("idle", reason=reason)


def _preempt_for_dictation_locked(now, cur_rec, free):
    """Borrow the mic and Spark for dictation without interrupting a running agent task."""
    stage_raw = read("stage")
    has_fg_task = callable(globals().get("_has_foreground_task")) and _has_foreground_task()
    if not free and (has_fg_task or stage_raw.startswith("acting ")):
        if cur_rec:
            backend = read("rec_backend")
            remove("recording")
            remove("rec_kind")
            remove("rec_backend")
            remove("dictate_target")
            remove("latched")
            if backend != "native":
                try:
                    voxtype("record", "cancel", timeout=5)
                except Exception:
                    pass
        else:
            remove("latched")
        if read("speaking") or speaking_now():
            write("hush", "stop")
        for k in ("again", "carry", "barge_reply", "followup", "stay", "awake",
                  "followup_handoff.json", "reply_handoff.json", "reply_listen"):
            remove(k)
        return
    _deactivate_locked(now, bool(cur_rec), free)


def _finish_dictation(cfg, session="", text="", *, from_latch=False,
                      started_ms=0, stream_confirmed_empty=False, backend="native"):
    """Finalize dictation: emit text at cursor (or clipboard) without touching the LLM."""
    import json
    import subprocess

    ds = dictation_settings(cfg)
    released_ms = now_ms()
    target = {}
    raw_target = read("dictate_target")
    if raw_target:
        try:
            parsed = json.loads(raw_target)
            if isinstance(parsed, dict):
                target = parsed
        except ValueError:
            pass

    if session and read("recording") != session:
        return
    remove("recording")
    remove("rec_kind")
    remove("rec_backend")
    remove("dictate_target")
    if not session or read("latched") == session:
        remove("latched")
    audio_release(cfg, "fogg-key")

    t0 = time.monotonic()
    heard = (text or "").strip()
    if not heard and backend == "voxtype" and not stream_confirmed_empty:
        try:
            heard = heard_text(cfg)
        except (Problem, TalkedOn) as e:
            if isinstance(e, Problem):
                overlay("error", mode="dictate", text=str(e), hold=2400)
            return
    if heard:
        heard = apply_vocabulary(cfg, heard).strip()
    heard_ms = int((time.monotonic() - t0) * 1000)

    if not heard:
        if from_latch:
            now = now_ms()
            write("cancel_at", now)
            _dictate_idle_or_restore(cfg, reason="cancel")
            return
        held_ms = (released_ms - started_ms) if started_ms > 0 else (released_ms - int(session) if session.isdigit() else 0)
        if held_ms >= 700:
            has_live = callable(globals().get("tasks_list")) and bool(tasks_list())
            mh = mic_health()
            if mh["state"] in ("muted", "missing"):
                overlay("done", mode="dictate", text=mh["detail"], quiet=True, hold=2400)
            else:
                overlay("done", mode="dictate", text="Heard nothing", quiet=True, hold=650 if has_live else 850)
        else:
            _dictate_idle_or_restore(cfg, reason="cancel")
        return

    out_text = heard + ds["trailing"]
    output_used = ds["output"]
    shown = subtitles_display_text(heard, 120)
    has_live_task = callable(globals().get("tasks_list")) and bool(tasks_list())

    if output_used == "clipboard":
        try:
            subprocess.run(["wl-copy", "--", out_text], timeout=2, check=True)
        except (OSError, subprocess.SubprocessError):
            overlay("error", mode="dictate", text="Could not copy to clipboard", hold=2400)
            return
        overlay("done", mode="dictate", text=f"Copied · {shown}", full_text=heard, kind="heard",
                hold=600 if has_live_task else 900)
    else:
        try:
            type_text(cfg, out_text, target=target)
        except Problem as e:
            msg = str(e)
            if "copied to clipboard" in msg.lower():
                output_used = "clipboard"
                toast = msg if "ctrl+v" in msg.lower() else "Copied to clipboard · Ctrl+V"
                overlay("done", mode="dictate", text=toast, full_text=heard, kind="heard",
                        hold=1100 if has_live_task else 1800)
            else:
                overlay("error", mode="dictate", text=msg, hold=2600)
                return
        else:
            overlay("done", mode="dictate", text=shown, full_text=heard, kind="heard",
                    hold=450 if has_live_task else 750)

    # Privacy: never log raw dictated text — only word/char counts and timing.
    log_event(
        mode="dictate",
        words=len(heard.split()),
        chars=len(heard),
        output=output_used,
        heard_ms=heard_ms,
        via="dictate",
    )


def _release_dictation(cfg, latched=False):
    session = read("recording")
    if not session or read("rec_kind") != "dictate":
        return
    is_latched = bool(latched or read("latched") == session)
    if _dictation_worker_alive(session):
        write("release", f"{session} latch" if is_latched else session)
        for _ in range(50):
            time.sleep(0.01)
            if read("recording") != session or read("claimed") == session:
                return
    backend = read("rec_backend") or "native"
    _finish_dictation(cfg, session=session, text="", from_latch=is_latched, backend=backend)


def _start_dictation_session_locked(cfg, session, now):
    """Initialize dictation recording state under `lock`. Returns backend name ('native'|'voxtype')."""
    import shutil
    ep = subtitles_endpoint(cfg)
    if ep and shutil.which("parec"):
        backend = "native"
        prewarm_endpoint_now(ep)
    elif voxtype_state() == "idle":
        _start_voxtype_recording()
        backend = "voxtype"
    else:
        ensure_stt_ready_background(cfg, force=True)
        prog = read_stt_install_progress()
        if prog.get("active"):
            pct = int(prog.get("percent") or 0)
            label = prog.get("label") or "Preparing local Whisper…"
            raise Problem(f"{label} ({pct}%)" if pct > 0 else label)
        raise Problem("Starting local Whisper — try again in a moment")

    remove("heard.txt")
    remove("release")
    remove("claimed")
    remove("latched")
    write("recording", session)
    write("rec_kind", "dictate")
    write("rec_backend", backend)
    write("dictate_pressed", now)
    write("dictate_mode", "started")
    return backend


def _after_dictate_start(cfg, session, target):
    import json
    if read("recording") != session or read("rec_kind") != "dictate":
        return
    if target:
        write("dictate_target", json.dumps(target))
    fields = {"mode": "dictate", "style": style_of(cfg)}
    if not overlay("listening", **fields):
        if overlay_start():
            if read("recording") == session and read("rec_kind") == "dictate":
                overlay("listening", **fields)
    if read("recording") == session and read("rec_kind") == "dictate":
        spawn([os.path.join(HERE, "fogg"), "_dictate_worker", session], "worker.log")


def cmd_dictate_down(cfg):
    ds = dictation_settings(cfg)
    if not ds["enabled"]:
        return 0
    todo, session = None, str(now_ms())
    target = {}
    with locked("lock"):
        now = now_ms()
        write("dictate_down_at", now)
        cur_rec = read("recording")
        cur_kind = read("rec_kind")
        with locked("busy", wait=False) as busy:
            free = busy.held

        if (cur_rec and cur_kind == "dictate" and read("dictate_mode") == "started"
                and read("latched") != cur_rec and 0 <= (now - read_ms("dictate_pressed")) < 120):
            # Duplicate down from a chord or bounce: keep the active hold intact.
            return 0
        if (cur_rec and cur_kind == "dictate"
                and read("claimed") != cur_rec and not _release_matches(read("release"), cur_rec)
                and (read("latched") == cur_rec or read("dictate_mode") != "started")):
            write("dictate_mode", "ignore")
            todo = "finish_latched"
        else:
            # Preempt any active Fogg turn or stray dictation cleanly without interrupting running harness tasks.
            if cur_rec and cur_kind == "dictate":
                _cancel_dictation_locked(now)
            elif cur_rec or not free or speaking_now() or read("followup") or read("stay") or read("awake"):
                _preempt_for_dictation_locked(now, cur_rec, free)
            try:
                _start_dictation_session_locked(cfg, session, now)
            except Problem as e:
                write("dictate_mode", "ignore")
                overlay_start()
                msg = str(e)
                if _is_stt_warmup_message(msg):
                    overlay("done", mode="dictate", text=msg, quiet=True, hold=3200)
                else:
                    overlay("error", mode="dictate", text=msg, hold=2600)
                return 1
            todo = "started"

    if todo == "finish_latched":
        _release_dictation(cfg, latched=True)
    elif todo == "started":
        target = focused_window()
        _after_dictate_start(cfg, session, target)
    return 0


def cmd_dictate_up(cfg):
    import json
    ks = keys_settings(cfg)
    cancelled = False
    with locked("lock"):
        now = now_ms()
        write("dictate_up_at", now)
        mode = read("dictate_mode")
        remove("dictate_mode")
        if mode != "started" or read("rec_kind") != "dictate":
            return 0
        pressed = read_ms("dictate_pressed")
        if now - pressed < ks["tap_ms"]:
            # Guard against Alt+Tab / window-switching chords accidentally latching dictation:
            # if focus moved to another window during a brief Alt press, cancel silently.
            cur_rec = read("recording")
            raw_target = read("dictate_target")
            target_addr = ""
            if raw_target:
                try:
                    target_addr = str(json.loads(raw_target).get("address") or "")
                except ValueError:
                    target_addr = ""
            if target_addr:
                now_addr = str(focused_window().get("address") or "")
                if now_addr and now_addr != target_addr:
                    _cancel_dictation_locked(now)
                    cancelled = True
            if not cancelled:
                if cur_rec:
                    write("latched", cur_rec)
                return 0
    if cancelled:
        audio_release(cfg, "fogg-key")
        _dictate_idle_or_restore(cfg, reason="cancel")
        return 0
    _release_dictation(cfg, latched=False)
    return 0


def cmd_dictate_toggle(cfg):
    ds = dictation_settings(cfg)
    if not ds["enabled"]:
        return 0
    todo, session = None, str(now_ms())
    with locked("lock"):
        now = now_ms()
        write("dictate_down_at", now)
        cur_rec = read("recording")
        cur_kind = read("rec_kind")
        with locked("busy", wait=False) as busy:
            free = busy.held
        if cur_rec and cur_kind == "dictate" and read("claimed") != cur_rec and not _release_matches(read("release"), cur_rec):
            todo = "finish_latched"
        else:
            if cur_rec or not free or speaking_now() or read("followup") or read("stay") or read("awake"):
                _preempt_for_dictation_locked(now, cur_rec, free)
            try:
                _start_dictation_session_locked(cfg, session, now)
            except Problem as e:
                overlay_start()
                msg = str(e)
                if _is_stt_warmup_message(msg):
                    overlay("done", mode="dictate", text=msg, quiet=True, hold=3200)
                else:
                    overlay("error", mode="dictate", text=msg, hold=2600)
                return 1
            write("latched", session)
            remove("dictate_mode")
            todo = "started"

    if todo == "finish_latched":
        _release_dictation(cfg, latched=True)
    elif todo == "started":
        _after_dictate_start(cfg, session, focused_window())
    return 0


def cmd_dictate_cancel(cfg):
    with locked("lock"):
        now = now_ms()
        remove("dictate_mode")
        if read("rec_kind") == "dictate":
            _cancel_dictation_locked(now)
    audio_release(cfg, "fogg-key")
    _dictate_idle_or_restore(cfg, reason="cancel")
    return 0


def cmd_dictate_worker(cfg, session):
    """Stream live dictation partials & audio levels, then finalize and type on release."""
    import threading

    ds = dictation_settings(cfg)
    backend = read("rec_backend") or "native"
    live = None
    stop_audio_defer = threading.Event()
    audio_defer_thread = None
    write("worker", f"{os.getpid()} {session}")
    try:
        if read("recording") != session or read("rec_kind") != "dictate":
            return 0
        prewarm_voice_models(cfg, stt=True, tts=False)
        audio_defer_thread = _start_deferred_dictate_audio_hold(cfg, session, stop_audio_defer)
        want_partials = subtitles_enabled(cfg) and cfg.get("overlay", {}).get("show_heard", True)
        if backend == "native":
            live = LiveSubtitles(
                cfg, session,
                emit_partials=want_partials,
                emit_levels=True,
                mode="dictate",
                hint_override=_dictation_hint(cfg),
                max_seconds=ds["max_seconds"],
            )
            if not live.start():
                live = None
                mh = mic_health()
                err_txt = mh["detail"] if mh["state"] in ("muted", "missing") else "Could not open microphone for dictation"
                overlay("error", mode="dictate", text=err_txt, hold=2600)
                return 1
        started_ms = read_ms("dictate_pressed") or now_ms()
        started = time.monotonic()
        max_s = ds["max_seconds"]
        latched_ui_sent = False
        seen_vox_rec = False
        while read("recording") == session and read("rec_kind") == "dictate":
            elapsed = time.monotonic() - started
            if not latched_ui_sent and read("latched") == session:
                latched_ui_sent = True
                overlay_send({"state": "latched", "mode": "dictate", "latched": True})
            stopped_itself = elapsed >= max_s
            if backend == "voxtype":
                st = voxtype_state()
                if st == "recording":
                    seen_vox_rec = True
                elif seen_vox_rec or elapsed > 3:
                    stopped_itself = True
            rel_val = read("release")
            if _release_matches(rel_val, session) or stopped_itself:
                from_latch = (rel_val == f"{session} latch") or (read("latched") == session)
                stop_audio_defer.set()
                if audio_defer_thread is not None:
                    audio_defer_thread.join(timeout=0.5)
                    audio_defer_thread = None
                write("claimed", session)
                final_text = ""
                stream_confirmed_empty = False
                if live is not None:
                    final_text = live.finalize()
                    stream_confirmed_empty = bool(not final_text and getattr(live, "final_ok", False))
                    live = None
                _finish_dictation(
                    cfg, session=session, text=final_text,
                    from_latch=from_latch,
                    started_ms=started_ms,
                    stream_confirmed_empty=stream_confirmed_empty,
                    backend=backend,
                )
                break
            time.sleep(0.01)
    except Exception as e:
        try:
            overlay("error", mode="dictate", text=f"Dictation failed: {e}", hold=2600)
        except Exception:
            pass
    finally:
        stop_audio_defer.set()
        if audio_defer_thread is not None:
            audio_defer_thread.join(timeout=0.5)
        if live is not None:
            live.stop()
        if read("worker").endswith(" " + session):
            remove("worker")
        if _release_matches(read("release"), session):
            remove("release")
        if read("claimed") == session:
            remove("claimed")
        if read("latched") == session:
            remove("latched")
        if read("recording") == session:
            if backend == "voxtype" and voxtype_state() == "recording":
                try:
                    voxtype("record", "cancel", timeout=5)
                except Exception:
                    pass
            remove("recording")
            remove("rec_kind")
            remove("rec_backend")
            remove("dictate_target")
            audio_release(cfg, "fogg-key")
        elif not read("recording"):
            audio_release(cfg, "fogg-key")
    return 0


def dictation_run(cfg, op="status", value="", dry=False):
    """Voice & CLI helper to inspect or configure dictation output or state."""
    ds = dictation_settings(cfg)
    act = str(op or "status").strip().lower().replace("-", "_").replace(" ", "_")
    val = str(value or "").strip()

    def _ans(text):
        return {"label": text, "kind": "answer", "spoken": text}

    if act in ("status", "show", "get"):
        keys = detect_dictation_keys()
        key_part = ", ".join(keys) if keys else "not bound"
        state = "on" if ds["enabled"] else "off"
        return _ans(f"Dictation is {state} ({key_part}), output {ds['output']}.")

    if act in ("output", "mode", "destination"):
        out = _parse_dictation_output(val or ("clipboard" if ds["output"] == "type" else "type"))
        if dry:
            return _ans(f"Would set dictation output to {out}.")
        update_config({("dictation", "output"): out})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["output"] = out
        return _ans("Dictation will copy to the clipboard." if out == "clipboard" else "Dictation will type at the cursor.")

    if act in ("on", "enable", "off", "disable"):
        want = act in ("on", "enable")
        if dry:
            return _ans(f"Would turn dictation {'on' if want else 'off'}.")
        update_config({("dictation", "enabled"): want})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["enabled"] = want
        return _ans(f"Dictation turned {'on' if want else 'off'}.")

    raise Problem(f"Unknown dictation operation: {op}")


def cmd_dictate(cfg, argv):
    """fogg dictate down | up | toggle | cancel | output [type|clipboard] | status"""
    sub = (argv[0] if argv else "status").strip().lower()
    rest = argv[1:]
    if sub == "down":
        return cmd_dictate_down(cfg)
    if sub == "up":
        return cmd_dictate_up(cfg)
    if sub == "toggle":
        return cmd_dictate_toggle(cfg)
    if sub == "cancel":
        return cmd_dictate_cancel(cfg)
    if sub in ("output", "status", "on", "off"):
        val = " ".join(rest).strip()
        res = dictation_run(cfg, op=sub, value=val, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    print("Usage: fogg dictate down|up|toggle|cancel|output [type|clipboard]|status", file=sys.stderr)
    return 1
