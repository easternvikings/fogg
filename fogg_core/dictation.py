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
        "live_type": bool(d.get("live_type", True)),
        "trailing": trailing,
        "max_seconds": max_seconds,
    }


# Real evdev keycodes for special editing keys so Chromium/Electron/Firefox/GTK/Qt
# receive authentic `DomCode` values (BACKSPACE / ENTER / SPACE) without ever using
# KEY_ESC (1), KEY_TAB (15), modifiers, or XF86/F-keys (like XF86AudioMicMute = 190).
_FIXED_EVDEV_KEYCODES = {
    "\b": 14,   # KEY_BACKSPACE -> DomCode::BACKSPACE
    "\n": 28,   # KEY_ENTER     -> DomCode::ENTER
    "\r": 28,   # KEY_ENTER     -> DomCode::ENTER
    " ": 57,    # KEY_SPACE     -> DomCode::SPACE
}

_SAFE_EVDEV_KEYCODES = (
    # Standard typing-block evdev keycodes (47 slots, all with valid Chromium DomCodes
    # Digit1..Slash). Deliberately excludes KEY_ESC (1), KEY_BACKSPACE (14), KEY_TAB (15),
    # KEY_ENTER (28), KEY_SPACE (57), all modifiers (29/42/54/56/97/100/125/126),
    # F1-F24, and all XF86 media/mic-mute/touchpad keys (183-240).
    2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13,
    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27,
    30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41,
    43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53,
)

_CLEAR_CLIENT_MODS_LUA = (
    'hl.dispatch(hl.dsp.send_key_state({ mods = "", key = "Shift_L", state = "up" }))'
)


def _clear_client_modifiers():
    """Clear active modifier bits on the focused Wayland client without touching physical keys.

    Allows live typing via `zwp_virtual_keyboard_v1` while a physical modifier key
    (like `Left Alt` push-to-talk) is still held down.
    """
    import subprocess
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    try:
        r = subprocess.run(
            ["hyprctl", "eval", _CLEAR_CLIENT_MODS_LUA],
            capture_output=True, text=True, timeout=1.5,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _xkb_keysym_for_char(ch):
    if ch == "\b":
        return "BackSpace"
    if ch == " ":
        return "space"
    if ch in ("\n", "\r"):
        return "Return"
    if ch == "\t":
        return "Tab"
    cp = ord(ch)
    if cp < 0x20 or cp == 0x7F:
        return ""
    return f"U{cp:04X}"


def _build_virtual_keymap(unique_chars):
    """Build a wtype-compatible XKB keymap mapping `unique_chars` onto real DomCode evdev keycodes."""
    kc_lines = []
    sym_lines = []
    char_to_evdev = {}
    pool_idx = 0
    for idx, ch in enumerate(unique_chars):
        sym = _xkb_keysym_for_char(ch)
        if not sym:
            continue
        fixed = _FIXED_EVDEV_KEYCODES.get(ch)
        if fixed is not None:
            evdev_kc = fixed
        else:
            if pool_idx >= len(_SAFE_EVDEV_KEYCODES):
                continue
            evdev_kc = _SAFE_EVDEV_KEYCODES[pool_idx]
            pool_idx += 1
        xkb_kc = evdev_kc + 8
        kc_lines.append(f"    <K{idx}> = {xkb_kc};")
        sym_lines.append(f"    key <K{idx}> {{[ {sym} ]}};")
        char_to_evdev[ch] = evdev_kc
    km = (
        'xkb_keymap {\n'
        'xkb_keycodes "(unnamed)" {\n'
        '    minimum = 8;\n'
        '    maximum = 255;\n'
        + "\n".join(kc_lines)
        + '\n};\n'
        'xkb_types "(unnamed)" { include "complete" };\n'
        'xkb_compatibility "(unnamed)" { include "complete" };\n'
        'xkb_symbols "(unnamed)" {\n'
        + "\n".join(sym_lines)
        + '\n};\n'
        '};\n'
    )
    return km.encode("utf-8") + b"\x00", char_to_evdev


def _wayland_virtual_type(text="", *, backspaces=0, delay_ms=1, clear_mods=False, timeout=15.0):
    """Type optional BackSpaces + Unicode `text` directly over `zwp_virtual_keyboard_v1`.

    Uses collision-free evdev keycodes (`_SAFE_EVDEV_KEYCODES`, never touching KEY_ESC = 1)
    and never sends `modifiers()`, so both IME clients (fcitx5) and direct Wayland clients
    receive clean unmodified characters even while `Left Alt` is physically held down.
    Returns True on success, False if the Wayland virtual keyboard protocol is unavailable.
    """
    import array
    import socket
    import struct
    import tempfile

    if os.environ.get("FOGG_NO_WAYLAND_VK"):
        return False
    wl_disp = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
    if not wl_disp:
        return False
    wl_path = wl_disp if os.path.isabs(wl_disp) else os.path.join(
        os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}", wl_disp,
    )
    if not os.path.exists(wl_path):
        return False

    bs = max(0, int(backspaces or 0))
    txt = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    ops = ["\b"] * bs + [ch for ch in txt if _xkb_keysym_for_char(ch)]
    if not ops:
        return True

    def _pack_str(s):
        b = s.encode("utf-8") + b"\x00"
        return struct.pack("<I", len(b)) + b + (b"\x00" * ((-len(b)) % 4))

    def _wl_msg(obj, op, payload=b""):
        return struct.pack("<II", obj, ((8 + len(payload)) << 16) | op) + payload

    cap = len(_SAFE_EVDEV_KEYCODES)
    batches = []
    cur_ops, cur_uniq, cur_set = [], [], set()
    for ch in ops:
        if ch not in cur_set and len(cur_uniq) >= cap:
            batches.append((cur_ops, cur_uniq))
            cur_ops, cur_uniq, cur_set = [], [], set()
        if ch not in cur_set:
            cur_set.add(ch)
            cur_uniq.append(ch)
        cur_ops.append(ch)
    if cur_ops:
        batches.append((cur_ops, cur_uniq))

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(max(1.0, float(timeout)))
    try:
        try:
            sock.connect(wl_path)
        except OSError:
            return False

        next_id = 2
        buf = bytearray()

        def _alloc():
            nonlocal next_id
            oid = next_id
            next_id += 1
            return oid

        def _sync_wait(cb_id, globals_out=None):
            nonlocal buf
            while True:
                while len(buf) >= 8:
                    obj, size_op = struct.unpack_from("<II", buf, 0)
                    size, op = size_op >> 16, size_op & 0xFFFF
                    if size < 8 or len(buf) < size:
                        break
                    body = bytes(buf[8:size])
                    del buf[:size]
                    if obj == 1 and op == 0 and len(body) >= 12:
                        err_obj, code, slen = struct.unpack_from("<III", body, 0)
                        msg = body[12:12 + max(0, slen - 1)].decode("utf-8", "replace")
                        raise Problem(f"Wayland virtual keyboard error ({code}): {msg}")
                    if globals_out is not None and obj == reg_id and op == 0 and len(body) >= 12:
                        g_name, slen = struct.unpack_from("<II", body, 0)
                        iface = body[8:8 + max(0, slen - 1)].decode("utf-8", "replace")
                        ver_off = 8 + slen + ((-slen) % 4)
                        g_ver = struct.unpack_from("<I", body, ver_off)[0] if ver_off + 4 <= len(body) else 1
                        globals_out[iface] = (g_name, g_ver)
                    elif obj == cb_id and op == 0:
                        return
                chunk = sock.recv(4096)
                if not chunk:
                    raise Problem("Wayland display closed connection")
                buf.extend(chunk)

        reg_id = _alloc()
        cb0 = _alloc()
        sock.sendall(_wl_msg(1, 1, struct.pack("<I", reg_id)) + _wl_msg(1, 0, struct.pack("<I", cb0)))
        globals_map = {}
        _sync_wait(cb0, globals_out=globals_map)

        if "wl_seat" not in globals_map or "zwp_virtual_keyboard_manager_v1" not in globals_map:
            return False

        seat_name, seat_ver = globals_map["wl_seat"]
        vkm_name, _vkm_ver = globals_map["zwp_virtual_keyboard_manager_v1"]
        seat_id = _alloc()
        vkm_id = _alloc()
        vk_id = _alloc()
        sock.sendall(
            _wl_msg(reg_id, 0, struct.pack("<I", seat_name) + _pack_str("wl_seat") + struct.pack("<II", min(seat_ver, 5), seat_id))
            + _wl_msg(reg_id, 0, struct.pack("<I", vkm_name) + _pack_str("zwp_virtual_keyboard_manager_v1") + struct.pack("<II", 1, vkm_id))
            + _wl_msg(vkm_id, 0, struct.pack("<II", seat_id, vk_id))
        )

        if clear_mods:
            _clear_client_modifiers()

        delay_s = max(0, int(delay_ms or 0)) / 1000.0
        for batch_ops, batch_uniq in batches:
            km_bytes, char_to_evdev = _build_virtual_keymap(batch_uniq)
            if not char_to_evdev:
                continue
            fd = -1
            tmp_f = None
            try:
                if hasattr(os, "memfd_create"):
                    fd = os.memfd_create("fogg-vk", getattr(os, "MFD_CLOEXEC", 0))
                    os.write(fd, km_bytes)
                    os.lseek(fd, 0, os.SEEK_SET)
                else:
                    tmp_f = tempfile.TemporaryFile()
                    tmp_f.write(km_bytes)
                    tmp_f.flush()
                    tmp_f.seek(0)
                    fd = tmp_f.fileno()
                km_msg = _wl_msg(vk_id, 0, struct.pack("<II", 1, len(km_bytes)))
                sock.sendmsg([km_msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])
            finally:
                if tmp_f is not None:
                    tmp_f.close()
                elif fd >= 0:
                    os.close(fd)

            cb_km = _alloc()
            sock.sendall(_wl_msg(1, 0, struct.pack("<I", cb_km)))
            _sync_wait(cb_km)

            for ch in batch_ops:
                kc = char_to_evdev.get(ch)
                if kc is None:
                    continue
                t_ms = int(time.monotonic() * 1000) & 0xFFFFFFFF
                sock.sendall(
                    _wl_msg(vk_id, 1, struct.pack("<III", t_ms, kc, 1))
                    + _wl_msg(vk_id, 1, struct.pack("<III", t_ms, kc, 0))
                )
                if ch != "\b" and delay_s > 0:
                    time.sleep(delay_s)

            cb_keys = _alloc()
            sock.sendall(_wl_msg(1, 0, struct.pack("<I", cb_keys)))
            _sync_wait(cb_keys)

        cb_done = _alloc()
        sock.sendall(_wl_msg(vk_id, 3) + _wl_msg(1, 0, struct.pack("<I", cb_done)))
        _sync_wait(cb_done)
        return True
    except Problem:
        raise
    except OSError as exc:
        raise Problem(f"Could not type over Wayland: {exc}") from None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _dictation_key_uses_modifier(binds=None):
    """True when the bound dictation key includes a physical modifier (Alt/Ctrl/Super/Shift)."""
    try:
        chords = detect_dictation_keys(binds=binds)
    except Exception:
        chords = []
    if not chords:
        return True
    mod_tokens = ("alt", "ctrl", "control", "super", "meta", "shift")
    return any(any(tok in c.lower() for tok in mod_tokens) for c in chords)


def _live_type_modifiers_clear(*, key_is_modifier=True):
    """True when no physical modifier hold can collide with live `wtype` keystrokes."""
    if not key_is_modifier:
        return True
    d_down = read_ms("dictate_down_at")
    d_up = read_ms("dictate_up_at")
    if d_down > d_up:
        return False
    if read_ms("down_at") > read_ms("up_at"):
        return False
    if d_up > 0 and (now_ms() - d_up) < 120:
        return False
    return True


def _stable_live_prefix(text, *, settled=False):
    """Return the stable left-to-right text prefix safe to type directly into a focused text box.

    Holds back only the trailing in-progress word during active speech so partial BPE
    subwords never flicker; flushes the full text once speech settles or ends.
    """
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return ""
    if settled:
        return clean
    words = clean.split(" ")
    if len(words) >= 2:
        return " ".join(words[:-1])
    if clean[-1] in ".?!":
        return clean
    return ""


def _compute_cursor_diff(emitted, target, *, max_backspaces=96):
    """Compute minimal `(backspaces, suffix)` to transform `emitted` into `target` at the cursor.

    Uses exact Longest Common Prefix when the correction fits within `max_backspaces`.
    For rare long-document divergences beyond `max_backspaces`, aligns to the trailing
    word anchor so earlier sentences are never torn up by hundreds of backspaces.
    """
    src = str(emitted or "")
    dst = str(target or "")
    if src == dst:
        return 0, ""
    limit = min(len(src), len(dst))
    lcp = 0
    while lcp < limit and src[lcp] == dst[lcp]:
        lcp += 1
    bs = len(src) - lcp
    if bs <= max(0, int(max_backspaces)):
        return bs, dst[lcp:]
    # Anchor on the last 1-3 words of `src` inside `dst` (case-insensitive) to append only new tail text.
    src_words = src.split()
    dst_low = dst.lower()
    for n in (3, 2, 1):
        if len(src_words) < n:
            continue
        needle = " ".join(src_words[-n:]).lower()
        idx = dst_low.rfind(needle)
        if idx >= 0:
            end = idx + len(needle)
            return 0, dst[end:]
    return 0, ""


def _forward_only_suffix(emitted, desired):
    """The part of `desired` that lies after what is already typed: appended, never a BackSpace.

    When the recognizer rewrote something behind the cursor, only the words past the ones
    already typed are added, and the rewrite waits for `LiveCursorTyper.finalize()`.
    """
    if desired.startswith(emitted):
        return desired[len(emitted):]
    have, want = emitted.split(), desired.split()
    if len(want) <= len(have):
        return ""
    return " " + " ".join(want[len(have):])


class LiveCursorTyper:
    """Streams live dictation directly into the focused Wayland text box via minimal deltas.

    Designed for zero-rewrite streaming Transducer backends (Kroko -> Parakeet-TDT):
    - Types completed words directly at the cursor from the very first word for BOTH
      push-to-talk holds (`Left Alt` held) and tap-to-latch / toggle sessions.
    - Strictly checks that the original target Wayland window is still focused before
      every keystroke so live text never spills into another window.
    - While the session is live the cursor only ever moves forward: `feed()` appends and
      never sends a BackSpace, so the text box stays calm while the user is talking.
    - Each time words land, the dictation orb is told (`{"state": "typed"}`) and ticks
      with them. The message carries no text.
    - On `finalize()`, applies only the minimal BackSpace + suffix polish (e.g.
      Parakeet-TDT terminal punctuation or casing tweak) instead of retyping everything.
    """

    def __init__(self, cfg, target, *, max_backspaces=160, key_is_modifier=None):
        self.cfg = cfg
        self.target = dict(target) if isinstance(target, dict) else {}
        self.max_backspaces = max(0, int(max_backspaces))
        self._key_is_modifier = (
            bool(key_is_modifier) if key_is_modifier is not None else _dictation_key_uses_modifier()
        )
        self.emitted = ""
        self.active = False
        self.disabled = False
        self.last_error = ""
        self._spark = None  # one open line to the overlay for the word-commit pulses

    def _target_usable(self):
        return bool(self.target and not self.target.get("xwayland"))

    def _pulse(self):
        """Tick the dictation orb: words have just landed in the text box."""
        if self._spark is None:
            self._spark = Spark()
        self._spark.send({"state": "typed", "mode": "dictate"})

    def close(self):
        if self._spark is not None:
            self._spark.close()
            self._spark = None

    def feed(self, text, *, settled=False):
        """Incrementally type stable words into the focused text box.

        Returns True whenever live cursor typing owns the display (so the Spark
        overlay never shows a duplicate floating transcription box).
        """
        if self.disabled or not self._target_usable():
            return False
        desired = _stable_live_prefix(text, settled=settled)
        if not desired:
            # Armed and waiting for the first word boundary: suppress the redundant Spark bubble.
            return True
        if desired == self.emitted:
            return True
        # Forward-only until the key is released: every correction waits for finalize().
        suffix = _forward_only_suffix(self.emitted, desired)
        if not suffix:
            return True
        mods_held = not _live_type_modifiers_clear(key_is_modifier=self._key_is_modifier)
        try:
            type_text_delta(self.cfg, suffix, backspaces=0, target=self.target, clear_mods=mods_held)
        except Problem as exc:
            self.last_error = str(exc)
            self.disabled = True
            return False
        self.emitted += suffix
        self.active = True
        self._pulse()
        return True

    def finalize(self, final_text, *, trailing=""):
        """Apply final 2-pass polish + trailing string against what was already typed live."""
        target_text = str(final_text or "") + str(trailing or "")
        key_released()
        bs, suffix = _compute_cursor_diff(self.emitted, target_text, max_backspaces=self.max_backspaces)
        if bs > 0 or suffix:
            type_text_delta(self.cfg, suffix, backspaces=bs, target=self.target, clear_mods=False)
            self.emitted = (self.emitted[:len(self.emitted) - bs] if bs else self.emitted) + suffix
        return self.emitted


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
    remove("recording")
    remove("rec_kind")
    remove("latched")
    remove("dictate_target")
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


DICTATE_LOCK_IN_MS = 260  # how long the orb holds its lock-in burst before it dissolves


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
            remove("recording")
            remove("rec_kind")
            remove("dictate_target")
            remove("latched")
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
                      started_ms=0, stream_confirmed_empty=False, live_typer=None):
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
    remove("dictate_target")
    if not session or read("latched") == session:
        remove("latched")
    audio_release(cfg, "fogg-key")

    t0 = time.monotonic()
    heard = (text or "").strip()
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
    elif live_typer is not None and not getattr(live_typer, "disabled", False):
        # Live cursor typing owns the focused text box; apply only the minimal final diff
        # (including short 1-word utterances), then the orb locks in: a short burst of light with
        # no text, after which the overlay dissolves or goes back to a running task by itself.
        try:
            live_typer.finalize(heard, trailing=ds["trailing"])
        except Problem as e:
            if _preserve_clipboard(out_text):
                output_used = "clipboard"
                overlay("done", mode="dictate", text="Copied to clipboard · Ctrl+V", full_text=heard, kind="heard",
                        hold=1100 if has_live_task else 1800)
            else:
                overlay("error", mode="dictate", text=str(e), hold=2600)
                return
        else:
            overlay("done", mode="dictate", text="", hold=DICTATE_LOCK_IN_MS)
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
    _finish_dictation(cfg, session=session, text="", from_latch=is_latched)


def _start_dictation_session_locked(cfg, session, now):
    """Initialize native dictation recording state under `lock`."""
    import shutil
    if not shutil.which("parec"):
        raise Problem("PipeWire recorder (parec) is not installed")
    ep = subtitles_endpoint(cfg)
    if ep:
        prewarm_endpoint_now(ep)
    else:
        ensure_stt_ready_background(cfg, force=True)
        prog = read_stt_install_progress()
        if prog.get("active"):
            pct = int(prog.get("percent") or 0)
            label = prog.get("label") or "Preparing local speech recognition…"
            raise Problem(f"{label} ({pct}%)" if pct > 0 else label)
        raise Problem("Starting local speech recognition — try again in a moment")

    remove("release")
    remove("claimed")
    remove("latched")
    write("recording", session)
    write("rec_kind", "dictate")
    write("dictate_pressed", now)
    write("dictate_mode", "started")
    return "native"


def _after_dictate_start(cfg, session, target):
    import json
    if read("recording") != session or read("rec_kind") != "dictate":
        return
    ds = dictation_settings(cfg)
    if (ds["output"] == "type" and ds["live_type"]
            and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
            and not (isinstance(target, dict) and target.get("address"))):
        with locked("lock"):
            if read("recording") == session and read("rec_kind") == "dictate":
                _cancel_dictation_locked(now_ms())
        overlay("done", mode="dictate", text="Focus a window to dictate", quiet=True, hold=1200)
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
    live = None
    live_typer = None
    stop_audio_defer = threading.Event()
    audio_defer_thread = None
    write("worker", f"{os.getpid()} {session}")
    try:
        if read("recording") != session or read("rec_kind") != "dictate":
            return 0
        prewarm_voice_models(cfg, stt=True, tts=False)
        audio_defer_thread = _start_deferred_dictate_audio_hold(cfg, session, stop_audio_defer)
        want_partials = subtitles_enabled(cfg) and cfg.get("overlay", {}).get("show_heard", True)
        if ds["output"] == "type" and ds["live_type"]:
            import json
            raw_target = read("dictate_target")
            target_win = {}
            if raw_target:
                try:
                    parsed = json.loads(raw_target)
                    if isinstance(parsed, dict):
                        target_win = parsed
                except ValueError:
                    pass
            if target_win and not target_win.get("xwayland"):
                live_typer = LiveCursorTyper(cfg, target_win)
        live = LiveSubtitles(
            cfg, session,
            emit_partials=(want_partials and live_typer is None),
            emit_levels=True,
            mode="dictate",
            hint_override=_dictation_hint(cfg),
            max_seconds=ds["max_seconds"],
            on_partial=(live_typer.feed if live_typer is not None else None),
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
        while read("recording") == session and read("rec_kind") == "dictate":
            elapsed = time.monotonic() - started
            if not latched_ui_sent and read("latched") == session:
                latched_ui_sent = True
                overlay_send({"state": "latched", "mode": "dictate", "latched": True})
            stopped_itself = elapsed >= max_s
            rel_val = read("release")
            if _release_matches(rel_val, session) or stopped_itself:
                from_latch = (rel_val == f"{session} latch") or (read("latched") == session)
                stop_audio_defer.set()
                if audio_defer_thread is not None:
                    audio_defer_thread.join(timeout=0.5)
                    audio_defer_thread = None
                write("claimed", session)
                # The key is up: the orb gathers at once, while the second pass runs. No caption.
                overlay("thinking", mode="dictate", kind="polish")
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
                    live_typer=live_typer,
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
        if live_typer is not None:
            live_typer.close()
        if read("worker").endswith(" " + session):
            remove("worker")
        if _release_matches(read("release"), session):
            remove("release")
        if read("claimed") == session:
            remove("claimed")
        if read("latched") == session:
            remove("latched")
        if read("recording") == session:
            remove("recording")
            remove("rec_kind")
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
        live_part = ", live typing on" if (ds["output"] == "type" and ds["live_type"]) else ""
        return _ans(f"Dictation is {state} ({key_part}), output {ds['output']}{live_part}.")

    if act in ("live", "live_type", "live_typing"):
        want = not ds["live_type"] if not val else val.lower() in ("on", "true", "1", "yes", "enable", "enabled")
        if dry:
            return _ans(f"Would turn live cursor typing {'on' if want else 'off'}.")
        update_config({("dictation", "live_type"): want})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["live_type"] = want
        return _ans("Live typing into the focused text box is on." if want else "Live typing into the focused text box is off.")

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
    if sub in ("output", "status", "on", "off", "live"):
        val = " ".join(rest).strip()
        res = dictation_run(cfg, op=sub, value=val, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    print("Usage: fogg dictate down|up|toggle|cancel|output [type|clipboard]|live [on|off]|status", file=sys.stderr)
    return 1
