# ------------------------------------------------------ plain dictation --
#
# Lean, standalone speech-to-text dictation (default: Left Alt) that bypasses
# the LLM router completely, streams live previews on the dictation spark, and
# types the finalized transcript directly at the cursor.


_CLEAN_DICTATION_MOD = None

_DICTATION_CLEAN_MODE_MAP = {
    "auto": "auto",
    "smart": "auto",
    "default": "auto",
    "llm": "llm",
    "ai": "llm",
    "model": "llm",
    "rules": "rules",
    "local_rules": "rules",
    "local-rules": "rules",
    "localrules": "rules",
    "local": "rules",
    "fast": "rules",
    "deterministic": "rules",
    "offline": "rules",
}

_DICTATION_CLEAN_PROFILE_MAP = {
    "auto": "auto",
    "smart": "auto",
    "default": "auto",
    "code": "code",
    "coding": "code",
    "terminal": "code",
    "ide": "code",
    "dev": "code",
    "prompt": "code",
    "chat": "chat",
    "messaging": "chat",
    "message": "chat",
    "casual": "chat",
    "email": "email",
    "mail": "email",
    "docs": "email",
    "doc": "email",
    "document": "email",
    "notes": "email",
    "prose": "prose",
    "writing": "prose",
    "plain": "prose",
    "general": "prose",
}


def _clean_dictation_mod():
    """Lazily load `fogg_core.clean_dictation` (0 ms cost when clean dictation is off)."""
    global _CLEAN_DICTATION_MOD
    if _CLEAN_DICTATION_MOD is not None:
        return _CLEAN_DICTATION_MOD
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import fogg_core.clean_dictation as _mod
    _CLEAN_DICTATION_MOD = _mod
    return _mod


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


def _parse_dictation_clean_mode(raw):
    if raw is None or str(raw).strip() == "":
        return "auto"
    s = str(raw).strip().lower().replace(" ", "_")
    if s in _DICTATION_CLEAN_MODE_MAP:
        return _DICTATION_CLEAN_MODE_MAP[s]
    raise Problem(f"Invalid clean dictation mode: {raw!r} (expected 'auto', 'llm', or 'rules').")


def _parse_dictation_clean_profile(raw):
    if raw is None or str(raw).strip() == "":
        return "auto"
    s = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if s in _DICTATION_CLEAN_PROFILE_MAP:
        return _DICTATION_CLEAN_PROFILE_MAP[s]
    raise Problem(
        f"Invalid clean dictation profile: {raw!r} "
        "(expected 'auto', 'code', 'chat', 'email', or 'prose')."
    )


def _parse_dictation_clean_provider(raw):
    s = str(raw if raw is not None else "").strip().lower()
    if s in ("", "auto", "default", "none", "inherit"):
        return ""
    prov_fn = globals().get("_providers")
    if not callable(prov_fn) and callable(globals().get("_fogg_load_parts")):
        _fogg_load_parts(("router.py",))
        prov_fn = globals().get("_providers")
    if callable(prov_fn):
        p = prov_fn()
        canon = p.PROVIDER_ALIASES.get(s, s)
        if canon in p.PROVIDERS:
            return canon
        raise Problem(
            f"Unknown clean dictation provider {raw!r}. "
            f"Use auto/blank or one of: {', '.join(p.PROVIDER_ORDER)}."
        )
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
    try:
        clean_mode = _parse_dictation_clean_mode(d.get("clean_mode", "auto"))
    except Problem:
        clean_mode = "auto"
    try:
        clean_profile = _parse_dictation_clean_profile(d.get("clean_profile", "auto"))
    except Problem:
        clean_profile = "auto"
    clean_provider = str(d.get("clean_provider") or "").strip().lower()
    if clean_provider in ("auto", "default", "none", "inherit"):
        clean_provider = ""
    clean_model = str(d.get("clean_model") or "").strip()
    try:
        clean_timeout_s = round(max(1.0, min(30.0, float(d.get("clean_timeout_s", 6.0)))), 1)
    except (TypeError, ValueError):
        clean_timeout_s = 6.0
    return {
        "enabled": bool(d.get("enabled", True)),
        "output": output,
        "live_type": bool(d.get("live_type", True)),
        "trailing": trailing,
        "max_seconds": max_seconds,
        "clean": bool(d.get("clean", False)),
        "clean_mode": clean_mode,
        "clean_allow_cloud": d.get("clean_allow_cloud", False) is True,
        "clean_profile": clean_profile,
        "clean_provider": clean_provider,
        "clean_model": clean_model,
        "clean_timeout_s": clean_timeout_s,
    }


def _clean_dictation_vocab_terms(cfg, *, target=None, repo_info=None):
    """Collect ordered user + active repo terms so Clean Dictation preserves exact spelling/casing."""
    vs_fn = globals().get("vocabulary_settings")
    if not callable(vs_fn):
        return []
    vs = vs_fn(cfg)
    if not vs.get("enabled"):
        return []
    terms = list(vs.get("words") or []) + list((vs.get("replacements") or {}).values())
    if vs.get("include_repo") and int(vs.get("repo_max_words") or 0) > 0:
        rinfo = repo_info
        if not isinstance(rinfo, dict):
            rv_fn = globals().get("active_repo_vocab_info")
            rinfo = rv_fn(cfg, window=target) if callable(rv_fn) else {}
        if isinstance(rinfo, dict):
            terms += list(rinfo.get("canonical_terms") or [])
            terms += list(rinfo.get("words") or [])[:min(16, int(vs["repo_max_words"]))]
    out, seen = [], set()
    for t in terms:
        s = " ".join(str(t or "").split()).strip()
        low = s.lower()
        if s and low not in seen:
            seen.add(low)
            out.append(s)
            if len(out) >= 24:
                break
    return out


def _clean_dictation_text(cfg, text, *, target=None, mode=None, profile=None,
                          provider=None, model=None, timeout_s=None, ds=None, repo_info=None):
    """Run opt-in Clean Dictation post-pass with lazy router/provider loading and safe fallback."""
    mod = _clean_dictation_mod()
    ds = ds or dictation_settings(cfg)
    eff_mode = ds["clean_mode"] if mode is None else mode
    ask_fn = None
    providers_mod = None
    vocab_terms = None
    if eff_mode != "rules":
        if not callable(globals().get("ask_text")) and callable(globals().get("_fogg_load_parts")):
            try:
                _fogg_load_parts(("router.py",))
            except Exception:
                pass
        ask_fn = globals().get("ask_text")
        prov_fn = globals().get("_providers")
        if callable(prov_fn):
            try:
                providers_mod = prov_fn()
            except Exception:
                providers_mod = None
        vocab_terms = _clean_dictation_vocab_terms(cfg, target=target, repo_info=repo_info)
    return mod.clean_dictation(
        cfg,
        text,
        window=target,
        vocab_terms=vocab_terms,
        mode=eff_mode,
        profile=ds["clean_profile"] if profile is None else profile,
        provider=ds["clean_provider"] if provider is None else provider,
        model=ds["clean_model"] if model is None else model,
        allow_cloud=ds["clean_allow_cloud"],
        timeout_s=ds["clean_timeout_s"] if timeout_s is None else timeout_s,
        ask_fn=ask_fn,
        providers_mod=providers_mod,
    )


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
    # Letter and punctuation typing-block evdev keycodes first (avoiding digits 2..11
    # at the front so Alt+1..9 tab/tmux window shortcuts cannot collide even on race).
    # Deliberately excludes KEY_ESC (1), KEY_BACKSPACE (14), KEY_TAB (15),
    # KEY_ENTER (28), KEY_SPACE (57), all modifiers (29/42/54/56/97/100/125/126),
    # F1-F24, and all XF86 media/mic-mute/touchpad keys (183-240).
    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27,
    30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41,
    43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53,
    12, 13, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11,
)

# Pre-populated 47-slot ASCII pool for persistent live virtual keyboards: covers
# all 26 lowercase letters, core prose punctuation, and the 15 most frequent
# English/tech capitals & symbols (rarest last so eviction drops rare symbols first).
_COMMON_VK_ASCII = (
    "\b", " ", "\n",
    "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "s", "t", "u", "v", "w", "x", "y", "z",
    ".", ",", "'", "?", "-", "!",
    "I", "T", "A", "S", "O", "W", "H", "C", "P", "M", "F", "G",
    ":", "/", "\"",
)

_LOWER_VK_ASCII = tuple("abcdefghijklmnopqrstuvwxyz")

# Use neutral F24 (never Shift_L, which is Omarchy's fcitx5 AltTriggerKeys=Shift_L).
_CLEAR_CLIENT_MODS_LUA = (
    'hl.dispatch(hl.dsp.send_key_state({ mods = "", key = "F24", state = "up" }))'
)

# Disarm solo-Alt application menu popups (Electron/T3 Code `makeAltMenuTap`, Firefox,
# VS Code, GTK/Qt) when a non-consuming Alt bind triggers Fogg. Sends neutral `F24`
# down+up while preserving `mods = "ALT"` ONLY when Alt is physically held alone and
# the focused window is not a terminal (where `F24` down can emit CSI u / tilde bytes).
_DISARM_ALT_MENU_LUA = (
    "local w = hl.get_active_window(); "
    "if not w then return end; "
    "if type(w.tags) == 'table' then "
    "for _, tag in ipairs(w.tags) do "
    "if tostring(tag):gsub('%*$', ''):lower() == 'terminal' then return end "
    "end end; "
    "local cls = tostring(w.class or ''):lower(); "
    "if cls == 'alacritty' or cls == 'kitty' or cls == 'ghostty' or cls == 'com.mitchellh.ghostty' "
    "or cls == 'foot' or cls == 'org.codeberg.dnkl.foot' or cls == 'wezterm' "
    "or cls == 'org.wezfurlong.wezterm' or cls == 'konsole' or cls == 'gnome-terminal' "
    "or cls == 'org.gnome.terminal' or cls == 'xterm' or cls == 'urxvt' or cls == 'st' "
    "or cls == 'tilix' or cls == 'terminator' or cls == 'rio' "
    "or cls:match('^org%.omarchy%.') or cls:match('^tui%.') then return end; "
    "if (hl.is_key_down('Alt_L') or hl.is_key_down('Alt_R')) "
    "and not (hl.is_key_down('Control_L') or hl.is_key_down('Control_R') "
    "or hl.is_key_down('Shift_L') or hl.is_key_down('Shift_R') "
    "or hl.is_key_down('Super_L') or hl.is_key_down('Super_R')) then "
    "hl.dispatch(hl.dsp.send_key_state({ mods = 'ALT', key = 'F24', state = 'down' })); "
    "hl.dispatch(hl.dsp.send_key_state({ mods = 'ALT', key = 'F24', state = 'up' })) "
    "end"
)

_ALT_NC_CACHE = {"sig": None, "ts": 0.0, "dictate": None, "talk": None}


def _has_non_consuming_alt_bind(kind="dictate", binds=None):
    """True when Hyprland has a non-consuming solo Alt press bind for `kind` ('dictate' or 'talk').

    Caches both results in memory and `RUN/alt_nc_cache.json` (TTL 30 s) when reading live
    compositor binds so hot keypress startup stays sub-millisecond.
    """
    import json
    key = "talk" if kind == "talk" else "dictate"
    use_cache = (
        binds is None
        and detect_dictation_keys is _ORIG_DETECT_DICTATION_KEYS
        and detect_activation_keys is _ORIG_DETECT_ACTIVATION_KEYS
        and _hypr_json is _ORIG_HYPR_JSON
    )
    sig = (os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "").strip() if use_cache else ""
    now_t = time.monotonic()
    if use_cache and _ALT_NC_CACHE[key] is not None and _ALT_NC_CACHE["sig"] == sig:
        if (now_t - _ALT_NC_CACHE["ts"]) < 30.0:
            return _ALT_NC_CACHE[key]
    cache_fp = os.path.join(RUN, "alt_nc_cache.json") if use_cache else ""
    if use_cache and cache_fp:
        try:
            st = os.stat(cache_fp)
            if (time.time() - st.st_mtime) < 30.0:
                with open(cache_fp, encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, dict) and cached.get("sig") == sig and "dictate" in cached and "talk" in cached:
                    d_val = bool(cached["dictate"])
                    t_val = bool(cached["talk"])
                    _ALT_NC_CACHE.update(sig=sig, ts=now_t, dictate=d_val, talk=t_val)
                    return _ALT_NC_CACHE[key]
        except (OSError, ValueError):
            pass

    live_query = binds is None
    raw_binds = _hypr_json("binds", []) if live_query else binds
    if not raw_binds:
        d_val, t_val = (True, False) if live_query else (False, False)
    else:
        nc_binds = [
            b for b in raw_binds
            if isinstance(b, dict) and not b.get("release") and b.get("non_consuming")
        ]
        if not nc_binds:
            d_val, t_val = False, False
        else:
            try:
                d_chords = detect_dictation_keys(binds=nc_binds)
            except Exception:
                d_chords = []
            try:
                t_chords = detect_activation_keys(binds=nc_binds)
            except Exception:
                t_chords = []
            d_val = any(c in ("Left Alt", "Right Alt") for c in d_chords)
            t_val = any(c in ("Left Alt", "Right Alt") for c in t_chords)

    if use_cache:
        _ALT_NC_CACHE.update(sig=sig, ts=now_t, dictate=d_val, talk=t_val)
        try:
            os.makedirs(RUN, mode=0o700, exist_ok=True)
            with open(cache_fp, "w", encoding="utf-8") as fh:
                json.dump({"sig": sig, "dictate": d_val, "talk": t_val}, fh)
        except OSError:
            pass
    return d_val if key == "dictate" else t_val


def _disarm_alt_menu(kind="dictate"):
    """Disarm solo-Alt menu activation on the focused GUI window while keeping Alt active for chords.

    When `Left Alt` (or AltGr `Right Alt`) is bound `non_consuming = true`, Hyprland forwards
    both `keyDown` and `keyUp` to the focused app; releasing Alt without another `keyDown`
    triggers application menu popups (e.g. T3 Code's `File / Edit / View / Window / Help`).
    """
    if os.environ.get("FOGG_NO_WAYLAND_VK") or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    if not _has_non_consuming_alt_bind(kind):
        return False
    return _hypr_eval(_DISARM_ALT_MENU_LUA, timeout=0.5)


def _clear_client_modifiers():
    """Clear active modifier bits on the focused Wayland client without touching physical keys.

    Allows live typing via `zwp_virtual_keyboard_v1` while a physical modifier key
    (like `Left Alt` push-to-talk) is still held down.
    """
    return _hypr_eval(_CLEAR_CLIENT_MODS_LUA, timeout=1.5)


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
    if cp < 0x20 or cp == 0x7F or (0x80 <= cp <= 0x9F) or (0xD800 <= cp <= 0xDFFF) or cp > 0x10FFFF:
        return ""
    return f"U{cp:04X}"


def _build_virtual_keymap(unique_chars):
    """Build a wtype-compatible XKB keymap mapping `unique_chars` onto real DomCode evdev keycodes."""
    kc_lines = []
    sym_lines = []
    char_to_evdev = {}
    used_evdev = set()
    pool_idx = 0
    for ch in unique_chars:
        if ch in char_to_evdev:
            continue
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
        char_to_evdev[ch] = evdev_kc
        if evdev_kc in used_evdev:
            continue
        used_evdev.add(evdev_kc)
        slot = len(kc_lines)
        xkb_kc = evdev_kc + 8
        kc_lines.append(f"    <K{slot}> = {xkb_kc};")
        sym_lines.append(f"    key <K{slot}> {{[ {sym} ]}};")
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


def _wl_pack_str(s):
    import struct
    b = s.encode("utf-8") + b"\x00"
    return struct.pack("<I", len(b)) + b + (b"\x00" * ((-len(b)) % 4))


def _wl_msg(obj, op, payload=b""):
    import struct
    return struct.pack("<II", obj, ((8 + len(payload)) << 16) | op) + payload


class _WaylandVirtualKeyboard:
    """Persistent `zwp_virtual_keyboard_v1` session for zero-churn burst typing.

    Keeps one AF_UNIX Wayland connection and one reusable XKB keymap open across
    a dictation session, avoiding per-word socket handshakes and XKB reloads in
    Hyprland, Chromium/Electron, GTK/Qt, and `fcitx5`.

    Keymaps are strictly write-once per `zwp_virtual_keyboard_v1` resource: if a
    new character requires a fresh keymap, we create a brand-new virtual keyboard,
    upload its keymap, and then destroy the old one so Hyprland's IME grab
    (`CInputMethodKeyboardGrabV2::sendKeyboardData`) always sees a distinct
    `IKeyboard` and forwards the new keymap to `fcitx5` without ever flapping the
    seat back to the physical layout.
    """

    def __init__(self, *, preload_ascii=True, timeout=15.0):
        self.preload_ascii = bool(preload_ascii)
        self.timeout = max(1.0, float(timeout))
        self._sock = None
        self._next_id = 2
        self._buf = bytearray()
        self._reg_id = 0
        self._seat_id = 0
        self._vkm_id = 0
        self._vk_id = 0
        self._keymap_uploaded = False
        self._char_to_evdev = {}
        self._session_chars = []
        self._mods_held = False
        self._unavailable = False

    def set_mods_held(self, held):
        self._mods_held = bool(held)

    def _alloc(self):
        oid = self._next_id
        self._next_id += 1
        return oid

    def _sync_wait(self, cb_id, globals_out=None):
        import struct
        while True:
            while len(self._buf) >= 8:
                obj, size_op = struct.unpack_from("<II", self._buf, 0)
                size, op = size_op >> 16, size_op & 0xFFFF
                if size < 8 or len(self._buf) < size:
                    break
                body = bytes(self._buf[8:size])
                del self._buf[:size]
                if obj == 1 and op == 0 and len(body) >= 12:
                    _err_obj, code, slen = struct.unpack_from("<III", body, 0)
                    msg = body[12:12 + max(0, slen - 1)].decode("utf-8", "replace")
                    raise Problem(f"Wayland virtual keyboard error ({code}): {msg}")
                if globals_out is not None and obj == self._reg_id and op == 0 and len(body) >= 12:
                    g_name, slen = struct.unpack_from("<II", body, 0)
                    iface = body[8:8 + max(0, slen - 1)].decode("utf-8", "replace")
                    ver_off = 8 + slen + ((-slen) % 4)
                    g_ver = struct.unpack_from("<I", body, ver_off)[0] if ver_off + 4 <= len(body) else 1
                    globals_out[iface] = (g_name, g_ver)
                elif obj == cb_id and op == 0:
                    return
            chunk = self._sock.recv(4096)
            if not chunk:
                raise Problem("Wayland display closed connection")
            self._buf.extend(chunk)

    def open(self):
        import socket
        import struct
        if self._sock is not None:
            return True
        if self._unavailable or os.environ.get("FOGG_NO_WAYLAND_VK"):
            return False
        wl_disp = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
        if not wl_disp:
            return False
        wl_path = wl_disp if os.path.isabs(wl_disp) else os.path.join(
            os.environ.get("XDG_RUNTIME_DIR") or RUNTIME or f"/run/user/{os.getuid()}", wl_disp,
        )
        if not os.path.exists(wl_path):
            return False
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(wl_path)
        except OSError:
            sock.close()
            self._unavailable = True
            return False
        self._sock = sock
        self._next_id = 2
        self._buf = bytearray()
        self._seat_id = 0
        self._vkm_id = 0
        self._vk_id = 0
        self._keymap_uploaded = False
        self._char_to_evdev = {}
        self._session_chars = []
        try:
            self._reg_id = self._alloc()
            cb0 = self._alloc()
            sock.sendall(
                _wl_msg(1, 1, struct.pack("<I", self._reg_id))
                + _wl_msg(1, 0, struct.pack("<I", cb0))
            )
            globals_map = {}
            self._sync_wait(cb0, globals_out=globals_map)
            if "wl_seat" not in globals_map or "zwp_virtual_keyboard_manager_v1" not in globals_map:
                self.close()
                self._unavailable = True
                return False
            seat_name, seat_ver = globals_map["wl_seat"]
            vkm_name, _vkm_ver = globals_map["zwp_virtual_keyboard_manager_v1"]
            self._seat_id = self._alloc()
            self._vkm_id = self._alloc()
            self._vk_id = self._alloc()
            sock.sendall(
                _wl_msg(
                    self._reg_id, 0,
                    struct.pack("<I", seat_name) + _wl_pack_str("wl_seat") + struct.pack("<II", min(seat_ver, 5), self._seat_id),
                )
                + _wl_msg(
                    self._reg_id, 0,
                    struct.pack("<I", vkm_name) + _wl_pack_str("zwp_virtual_keyboard_manager_v1") + struct.pack("<II", 1, self._vkm_id),
                )
                + _wl_msg(self._vkm_id, 0, struct.pack("<II", self._seat_id, self._vk_id))
            )
            return True
        except Exception:
            self.close()
            raise

    def _upload_keymap(self, unique_chars):
        import array
        import socket
        import struct
        import tempfile
        km_bytes, char_to_evdev = _build_virtual_keymap(unique_chars)
        if not char_to_evdev:
            return False
        old_vk_id = 0
        target_vk_id = self._vk_id
        rotated = False
        if self._keymap_uploaded or not target_vk_id:
            old_vk_id = self._vk_id
            target_vk_id = self._alloc()
            self._sock.sendall(
                _wl_msg(self._vkm_id, 0, struct.pack("<II", self._seat_id, target_vk_id))
            )
            rotated = bool(old_vk_id)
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
            km_msg = _wl_msg(target_vk_id, 0, struct.pack("<II", 1, len(km_bytes)))
            sent = self._sock.sendmsg([km_msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])
            if sent < len(km_msg):
                self._sock.sendall(km_msg[sent:])
        finally:
            if tmp_f is not None:
                tmp_f.close()
            elif fd >= 0:
                os.close(fd)
        tail = bytearray()
        if old_vk_id:
            tail.extend(_wl_msg(old_vk_id, 3))
        cb_km = self._alloc()
        tail.extend(_wl_msg(1, 0, struct.pack("<I", cb_km)))
        self._sock.sendall(tail)
        self._sync_wait(cb_km)
        self._vk_id = target_vk_id
        self._keymap_uploaded = True
        self._char_to_evdev = char_to_evdev
        return rotated

    def _remember_session_chars(self, chars):
        for ch in chars:
            if ch in _FIXED_EVDEV_KEYCODES or ("a" <= ch <= "z"):
                continue
            if ch in self._session_chars:
                self._session_chars.remove(ch)
            self._session_chars.insert(0, ch)
        cap = len(_SAFE_EVDEV_KEYCODES)
        if len(self._session_chars) > cap:
            del self._session_chars[cap:]

    def _send_batch_keys(self, batch_ops, delay_s):
        import struct
        if delay_s <= 0:
            payload = bytearray()
            t_ms = int(time.monotonic() * 1000) & 0xFFFFFFFF
            for ch in batch_ops:
                kc = self._char_to_evdev.get(ch)
                if kc is None:
                    continue
                payload.extend(_wl_msg(self._vk_id, 1, struct.pack("<III", t_ms, kc, 1)))
                payload.extend(_wl_msg(self._vk_id, 1, struct.pack("<III", t_ms, kc, 0)))
            if payload:
                cb_keys = self._alloc()
                payload.extend(_wl_msg(1, 0, struct.pack("<I", cb_keys)))
                self._sock.sendall(payload)
                self._sync_wait(cb_keys)
            return
        for ch in batch_ops:
            kc = self._char_to_evdev.get(ch)
            if kc is None:
                continue
            t_ms = int(time.monotonic() * 1000) & 0xFFFFFFFF
            self._sock.sendall(
                _wl_msg(self._vk_id, 1, struct.pack("<III", t_ms, kc, 1))
                + _wl_msg(self._vk_id, 1, struct.pack("<III", t_ms, kc, 0))
            )
            if ch != "\b":
                time.sleep(delay_s)
        cb_keys = self._alloc()
        self._sock.sendall(_wl_msg(1, 0, struct.pack("<I", cb_keys)))
        self._sync_wait(cb_keys)

    def type_text(self, text="", *, backspaces=0, delay_ms=0, clear_mods=False):
        bs = max(0, int(backspaces or 0))
        txt = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        ops = ["\b"] * bs + [ch for ch in txt if _xkb_keysym_for_char(ch)]
        if not ops:
            return True
        if not self.open():
            return False
        rearm_clear = bool(self._mods_held or clear_mods)
        delay_s = max(0, int(delay_ms or 0)) / 1000.0
        cap = len(_SAFE_EVDEV_KEYCODES)
        try:
            # Fast path: every needed character is already mapped in the loaded keymap.
            if self._char_to_evdev and all(ch in self._char_to_evdev for ch in ops):
                if clear_mods:
                    _clear_client_modifiers()
                self._send_batch_keys(ops, delay_s)
                if self.preload_ascii:
                    self._remember_session_chars(ops)
                return True

            # Persistent preload path: pack needed unique chars (deterministic order) +
            # lowercase a-z + recently used session chars + common ASCII up to 47 slots
            # so subsequent words reuse the same keymap without thrashing.
            needed_order = []
            needed_pool = []
            needed_seen = set()
            for ch in ops:
                if ch not in needed_seen:
                    needed_seen.add(ch)
                    needed_order.append(ch)
                    if ch not in _FIXED_EVDEV_KEYCODES:
                        needed_pool.append(ch)
            if self.preload_ascii and len(needed_pool) <= cap:
                merged = list(needed_order)
                pool_count = len(needed_pool)
                for source in (_LOWER_VK_ASCII, self._session_chars, _COMMON_VK_ASCII):
                    for ch in source:
                        if ch in needed_seen:
                            continue
                        if ch in _FIXED_EVDEV_KEYCODES:
                            merged.append(ch)
                            needed_seen.add(ch)
                        elif pool_count < cap:
                            merged.append(ch)
                            needed_seen.add(ch)
                            pool_count += 1
                rotated = self._upload_keymap(merged)
                if clear_mods or (rotated and rearm_clear):
                    _clear_client_modifiers()
                self._send_batch_keys(ops, delay_s)
                self._remember_session_chars(needed_pool)
                return True

            # General batched path (one-shot or >47 distinct non-fixed characters).
            batches = []
            cur_ops, cur_uniq, cur_set = [], [], set()
            cur_pool = 0
            for ch in ops:
                is_fixed = ch in _FIXED_EVDEV_KEYCODES
                if ch not in cur_set and not is_fixed and cur_pool >= cap:
                    batches.append((cur_ops, cur_uniq))
                    cur_ops, cur_uniq, cur_set, cur_pool = [], [], set(), 0
                if ch not in cur_set:
                    cur_set.add(ch)
                    cur_uniq.append(ch)
                    if not is_fixed:
                        cur_pool += 1
                cur_ops.append(ch)
            if cur_ops:
                batches.append((cur_ops, cur_uniq))

            for batch_idx, (batch_ops, batch_uniq) in enumerate(batches):
                rotated = self._upload_keymap(batch_uniq)
                if (batch_idx == 0 and clear_mods) or (rotated and rearm_clear):
                    _clear_client_modifiers()
                self._send_batch_keys(batch_ops, delay_s)
            if self.preload_ascii:
                self._remember_session_chars(needed_pool)
            return True
        except Problem:
            self.close()
            raise
        except OSError as exc:
            self.close()
            raise Problem(f"Could not type over Wayland: {exc}") from None

    def close(self):
        import struct
        sock, self._sock = self._sock, None
        vk_id, self._vk_id = self._vk_id, 0
        self._seat_id = 0
        self._vkm_id = 0
        self._keymap_uploaded = False
        self._char_to_evdev = {}
        self._session_chars = []
        self._mods_held = False
        if sock is None:
            return
        try:
            if vk_id:
                cb_done = self._alloc()
                self._sock = sock
                try:
                    sock.sendall(_wl_msg(vk_id, 3) + _wl_msg(1, 0, struct.pack("<I", cb_done)))
                    self._sync_wait(cb_done)
                finally:
                    self._sock = None
        except Exception:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass


_ACTIVE_VK = _fogg_contextvars.ContextVar("_fogg_active_vk", default=None)


class _use_virtual_keyboard:
    """Bind a persistent `_WaylandVirtualKeyboard` for nested `type_text_delta` calls."""

    def __init__(self, vk):
        self._vk = vk
        self._tok = None

    def __enter__(self):
        if self._vk is not None:
            self._tok = _ACTIVE_VK.set(self._vk)
        return self._vk

    def __exit__(self, *_exc):
        if self._tok is not None:
            _ACTIVE_VK.reset(self._tok)
            self._tok = None
        return False


def _wayland_virtual_type(text="", *, backspaces=0, delay_ms=0, clear_mods=False, timeout=15.0):
    """Type optional BackSpaces + Unicode `text` directly over `zwp_virtual_keyboard_v1`.

    Uses collision-free evdev keycodes (`_SAFE_EVDEV_KEYCODES`, never touching KEY_ESC = 1)
    and never sends `modifiers()`, so both IME clients (fcitx5) and direct Wayland clients
    receive clean unmodified characters even while `Left Alt` is physically held down.
    Reuses an active persistent `_WaylandVirtualKeyboard` session when bound via
    `_use_virtual_keyboard()`. Returns True on success, False if unavailable.
    """
    if os.environ.get("FOGG_NO_WAYLAND_VK"):
        return False
    active_vk = _ACTIVE_VK.get()
    if active_vk is not None:
        return active_vk.type_text(text, backspaces=backspaces, delay_ms=delay_ms, clear_mods=clear_mods)
    vk = _WaylandVirtualKeyboard(preload_ascii=False, timeout=timeout)
    try:
        return vk.type_text(text, backspaces=backspaces, delay_ms=delay_ms, clear_mods=clear_mods)
    finally:
        vk.close()


_DICTATION_MOD_CACHE = {"sig": None, "ts": 0.0, "val": None}


def _dictation_key_uses_modifier(binds=None):
    """True when the bound dictation key includes a physical modifier (Alt/Ctrl/Super/Shift).

    Caches the result in memory and `RUN/dictate_mod_cache.json` (TTL 30 s) when
    using the live compositor binds so dictation startup avoids repeated `binds -j` queries.
    """
    import json
    use_cache = (binds is None and detect_dictation_keys is _ORIG_DETECT_DICTATION_KEYS)
    sig = (os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "").strip() if use_cache else ""
    now_t = time.monotonic()
    if use_cache and _DICTATION_MOD_CACHE["val"] is not None and _DICTATION_MOD_CACHE["sig"] == sig:
        if (now_t - _DICTATION_MOD_CACHE["ts"]) < 30.0:
            return _DICTATION_MOD_CACHE["val"]
    cache_fp = os.path.join(RUN, "dictate_mod_cache.json") if use_cache else ""
    if use_cache and cache_fp:
        try:
            st = os.stat(cache_fp)
            if (time.time() - st.st_mtime) < 30.0:
                with open(cache_fp, encoding="utf-8") as fh:
                    cached = json.load(fh)
                if isinstance(cached, dict) and cached.get("sig") == sig and "val" in cached:
                    val = bool(cached["val"])
                    _DICTATION_MOD_CACHE.update(sig=sig, ts=now_t, val=val)
                    return val
        except (OSError, ValueError):
            pass
    try:
        chords = detect_dictation_keys(binds=binds)
    except Exception:
        chords = []
    if not chords:
        val = True
    else:
        mod_tokens = ("alt", "ctrl", "control", "super", "meta", "shift")
        val = any(any(tok in c.lower() for tok in mod_tokens) for c in chords)
    if use_cache:
        _DICTATION_MOD_CACHE.update(sig=sig, ts=now_t, val=val)
        try:
            os.makedirs(RUN, mode=0o700, exist_ok=True)
            with open(cache_fp, "w", encoding="utf-8") as fh:
                json.dump({"sig": sig, "val": val}, fh)
        except OSError:
            pass
    return val


def _live_type_modifiers_clear(*, key_is_modifier=True):
    """True when no physical modifier hold can collide with live typing keystrokes."""
    if not key_is_modifier:
        return True
    d_down = read_ms("dictate_down_at")
    d_up = read_ms("dictate_up_at")
    if d_down > d_up:
        return False
    if read_ms("down_at") > read_ms("up_at"):
        return False
    if d_up > 0 and (now_ms() - d_up) < 25:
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


def return_to(target):
    """Dictated text belongs in the window the user was speaking into. If
    something else took the keyboard while the words were being recognized,
    go back there; if that window is gone, say so instead of typing blind."""
    if not target or not target.get("address"):
        return target if isinstance(target, dict) else None
    for _ in range(3):
        now = focused_window()
        if now["address"] == target["address"]:
            return now
        if not _hypr_dispatch_cmd(f'hl.dsp.focus({{ window = "address:{target["address"]}" }})', timeout=2):
            _hypr_dispatch_cmd(f'focuswindow address:{target["address"]}', timeout=2)
        time.sleep(0.06)
    now = focused_window()
    if now["address"] != target["address"]:
        raise Problem("The window you spoke into is gone")
    return now


_ESCAPE_PAUSE_LUA = (
    "_G.__fogg_esc = _G.__fogg_esc or { kbs = {}, closed = {} }; "
    "local st = _G.__fogg_esc; "
    "st.typing = (st.typing or 0) + 1; "
    "for _, kb in pairs(st.kbs or {}) do "
    "if kb ~= nil and tostring(kb) ~= 'HL.Keybind(expired)' then kb:set_enabled(false) end "
    "end"
)

_ESCAPE_RESUME_LUA = (
    "local st = _G.__fogg_esc; "
    "if not st then return end; "
    "st.typing = math.max(0, (st.typing or 0) - 1); "
    "if st.typing == 0 and st.armed then "
    "for _, kb in pairs(st.kbs or {}) do "
    "if kb ~= nil and tostring(kb) ~= 'HL.Keybind(expired)' then kb:set_enabled(true) end "
    "end end"
)


def _pause_escape_bind():
    """Temporarily disable Fogg's dynamic Hyprland Escape bind while `wtype` runs.

    `wtype` assigns its temporary virtual keymap starting at XKB keycode 9
    (evdev 1 = KEY_ESC), so Hyprland's Escape bind would otherwise intercept
    the first typed character and cancel Fogg / the orb tour.
    """
    return _hypr_eval(_ESCAPE_PAUSE_LUA, timeout=2)


def _resume_escape_bind(paused):
    if not paused:
        return
    _hypr_eval(_ESCAPE_RESUME_LUA, timeout=2)


_TERMINAL_CLASS_RE = (
    r"^(?:alacritty|kitty|com\.mitchellh\.ghostty|ghostty|foot|org\.codeberg\.dnkl\.foot|"
    r"wezterm|org\.wezfurlong\.wezterm|org\.omarchy\..*|tui\..*|konsole|"
    r"org\.gnome\.terminal|gnome-terminal|xterm|urxvt|st|tilix|terminator|rio)$"
)


def _is_terminal_window(win):
    """True when `win` is an Omarchy/Wayland terminal or TUI window."""
    import re
    if not isinstance(win, dict):
        return False
    for tag in (win.get("tags") or ()):
        if str(tag).rstrip("*").lower() == "terminal":
            return True
    cls = str(win.get("class") or "").strip().lower()
    return bool(cls and re.match(_TERMINAL_CLASS_RE, cls))


def _wl_copy_stdin(data, *, mime=None, sensitive=False, timeout=2.0):
    """Copy `data` (str or bytes) to the Wayland clipboard via stdin (never argv).

    When `sensitive=True`, passes `--sensitive` so Omarchy's clipboard watcher
    skips history capture, retrying cleanly without `--sensitive` on older `wl-copy`.
    """
    import subprocess
    payload = data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")
    base = ["wl-copy"]
    if mime:
        base.extend(["--type", str(mime)])
    attempts = (["wl-copy", "--sensitive"] + (["--type", str(mime)] if mime else []), base) if sensitive else (base,)
    for argv in attempts:
        try:
            r = subprocess.run(
                argv,
                input=payload,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            if r.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            return False
    return False


def _preserve_clipboard(text, *, sensitive=False):
    return _wl_copy_stdin(text, sensitive=sensitive, timeout=2.0)


def _snapshot_clipboard(max_bytes=2_000_000, timeout=0.25):
    """Snapshot the current Wayland clipboard (text or small image) for later restoration."""
    import subprocess
    try:
        lt = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if lt.returncode != 0:
        return {"empty": True}
    types = [ln.strip() for ln in (lt.stdout or "").splitlines() if ln.strip()]
    if not types:
        return {"empty": True}
    sensitive = "x-kde-passwordManagerHint" in types
    chosen_mime = ""
    for pref in ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING", "STRING"):
        if pref in types:
            chosen_mime = pref
            break
    if not chosen_mime:
        for t in types:
            if t.startswith("image/"):
                chosen_mime = t
                break
    if not chosen_mime:
        return None
    try:
        rd = subprocess.run(
            ["wl-paste", "--no-newline", "--type", chosen_mime],
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if rd.returncode != 0:
        return None
    data = rd.stdout or b""
    if not data or len(data) > max_bytes:
        return None
    return {"empty": False, "mime": chosen_mime, "data": data, "sensitive": sensitive}


def _dispatch_universal_paste(active_win=None):
    """Trigger paste in the focused surface (Omarchy `o.universal_paste` -> Ctrl+Shift+V / Ctrl+V)."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    if _hypr_dispatch_cmd("o.universal_paste", timeout=1.5):
        return True
    mods = "CTRL SHIFT" if _is_terminal_window(active_win) else "CTRL"
    lua = (
        f'hl.dispatch(hl.dsp.send_key_state({{ mods = "{mods}", key = "V", state = "down" }})); '
        f'hl.timer(function() hl.dispatch(hl.dsp.send_key_state({{ mods = "{mods}", key = "V", state = "up" }})) end, '
        f'{{ timeout = 50, type = "oneshot" }})'
    )
    if _hypr_eval(lua, timeout=1.5):
        return True
    return _hypr_dispatch_cmd(f"sendshortcut {mods}, V, ", timeout=1.5)


def _schedule_clipboard_restore(expected_text, snapshot, *, grace_s=0.35):
    """Restore `snapshot` asynchronously after paste settles, unless the user copied something else."""
    import subprocess
    import threading
    if snapshot is None:
        return None
    expected_bytes = str(expected_text).encode("utf-8")

    def _restore():
        if grace_s > 0:
            time.sleep(grace_s)
        try:
            cur = subprocess.run(
                ["wl-paste", "--no-newline", "--type", "text/plain"],
                capture_output=True,
                timeout=0.35,
            )
        except (OSError, subprocess.SubprocessError):
            return
        if cur.returncode != 0 or (cur.stdout or b"") != expected_bytes:
            return
        if snapshot.get("empty"):
            try:
                subprocess.run(
                    ["wl-copy", "--clear"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        elif snapshot.get("data"):
            _wl_copy_stdin(
                snapshot["data"],
                mime=snapshot.get("mime") or None,
                sensitive=bool(snapshot.get("sensitive")),
                timeout=1.5,
            )

    t = threading.Thread(target=_restore, name="fogg-clip-restore", daemon=False)
    t.start()
    return t


def _paste_text_universal(text, active_win=None, *, restore_grace_s=0.35):
    """Atomically inject `text` via sensitive clipboard + Hyprland universal paste, restoring async."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    snapshot = _snapshot_clipboard()
    if not _wl_copy_stdin(text, sensitive=True, timeout=2.0):
        return False
    if not _dispatch_universal_paste(active_win):
        return False
    if snapshot is not None:
        _schedule_clipboard_restore(text, snapshot, grace_s=restore_grace_s)
    return True


def _wtype_run(cfg, text="", *, backspaces=0, timeout=120, clear_mods=False):
    """Send optional BackSpace presses followed by `text` via Wayland virtual keyboard or `wtype`.

    Prefers Fogg's collision-free `zwp_virtual_keyboard_v1` client (never triggering KEY_ESC
    binds and never leaking held physical modifiers), falling back to `wtype` wrapped in
    `_pause_escape_bind()` when needed.
    """
    import subprocess
    bs = max(0, int(backspaces or 0))
    txt = str(text or "")
    if bs <= 0 and not txt:
        return
    t = cfg.get("typing", {}) if isinstance(cfg, dict) else {}
    vk_delay_ms = max(0, int(t.get("delay_ms", 0)))
    vk_fn = globals().get("_wayland_virtual_type")
    if callable(vk_fn) and vk_fn(txt, backspaces=bs, delay_ms=vk_delay_ms, clear_mods=clear_mods, timeout=timeout):
        return
    wtype_delay_ms = max(0, int(t.get("delay_ms", 1)))
    argv = ["wtype", "-d", str(wtype_delay_ms)]
    if bs > 0:
        # Use 0 ms delay for rapid backspace corrections, then configured delay for text.
        if wtype_delay_ms > 0:
            argv = ["wtype", "-d", "0"]
        for _ in range(bs):
            argv.extend(["-k", "BackSpace"])
        if txt and wtype_delay_ms > 0:
            argv.extend(["-d", str(wtype_delay_ms)])
    if txt:
        argv.extend(["--", txt])
    paused_esc = _pause_escape_bind()
    wtype_err = ""
    wtype_missing = False
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            wtype_err = (r.stderr or "").strip() or "wtype failed"
    except FileNotFoundError:
        wtype_missing = True
    except subprocess.TimeoutExpired:
        wtype_err = "wtype timed out"
    finally:
        _resume_escape_bind(paused_esc)
    if wtype_missing:
        raise Problem("wtype is not installed") from None
    if wtype_err:
        raise Problem("Could not type: " + wtype_err)


def type_text_delta(cfg, text="", *, backspaces=0, target=None, clear_mods=False):
    """Type an incremental live-dictation delta (optional BackSpaces + suffix) directly into `target`.

    Strictly verifies that the original target Wayland window is still focused before
    injecting any keystrokes so live typing never spills into another app. Supports
    empty `target` dicts so focused Wayland layer-shell panels/launchers work cleanly.
    """
    if target is not None and (not isinstance(target, dict) or target.get("xwayland")):
        raise Problem("Target window does not accept live Wayland typing")
    target_addr = str((target or {}).get("address") or "")
    if target_addr:
        cur = focused_window()
        cur_addr = str((cur or {}).get("address") or "")
        if cur_addr and cur_addr != target_addr:
            raise Problem("Focus moved away from dictation target")
        if cur and cur.get("xwayland"):
            raise Problem("XWayland window does not accept Wayland typing")
    _wtype_run(cfg, text, backspaces=backspaces, timeout=15, clear_mods=clear_mods)


def type_text(cfg, text, target=None):
    t = cfg.get("typing", {}) if isinstance(cfg, dict) else {}
    txt = str(text or "")
    key_released()
    try:
        live_win = return_to(target)
    except Problem:
        if _preserve_clipboard(txt):
            raise Problem("Window gone · copied to clipboard · Ctrl+V") from None
        raise Problem("The window you spoke into is gone") from None
    active_win = live_win if isinstance(live_win, dict) else (target if isinstance(target, dict) else {})
    is_xwayland = bool(active_win.get("xwayland"))
    want_paste = is_xwayland or ("\n" in txt) or ("\r" in txt) or (len(txt) > 40)
    if want_paste and t.get("paste", True) is not False:
        if _paste_text_universal(txt, active_win):
            return
    if is_xwayland:
        if _preserve_clipboard(txt):
            raise Problem("Copied to clipboard · Ctrl+V")
        raise Problem("XWayland window does not accept Wayland typing")
    try:
        _wtype_run(cfg, txt, backspaces=0, timeout=120)
    except Problem as exc:
        if _preserve_clipboard(txt):
            raise Problem("Copied to clipboard · Ctrl+V") from None
        raise exc


class LiveCursorTyper:
    """Streams live dictation directly into the focused Wayland text box via minimal deltas.

    Designed for zero-rewrite streaming Transducer backends (Kroko -> optional Parakeet-TDT):
    - Types completed words directly at the cursor from the very first word for BOTH
      push-to-talk holds (`Left Alt` held) and tap-to-latch / toggle sessions.
    - Holds a persistent `_WaylandVirtualKeyboard` session with a pre-loaded ASCII keymap
      so words burst in <2 ms without per-word keymap churn.
    - Strictly checks that the original target Wayland window is still focused before
      every keystroke so live text never spills into another window.
    - While the session is live the cursor only ever moves forward: `feed()` appends and
      never sends a BackSpace, so the text box stays calm while the user is talking.
    - Each time words land, the dictation orb is told (`{"state": "typed"}`) and ticks
      with them. The message carries no text.
    - On `finalize()`, short-circuits at 0 ms if already identical, otherwise applies
      minimal BackSpace + suffix polish (conservatively bounded in terminals/TUIs).
    """

    def __init__(self, cfg, target, *, max_backspaces=None, key_is_modifier=None, spark=None):
        import threading
        self.cfg = cfg
        self.target = dict(target) if isinstance(target, dict) else {}
        if max_backspaces is None:
            self.max_backspaces = 32 if _is_terminal_window(self.target) else 160
        else:
            self.max_backspaces = max(0, int(max_backspaces))
        self._key_is_modifier = bool(key_is_modifier) if key_is_modifier is not None else None
        self.emitted = ""
        self.active = False
        self.disabled = False
        self.last_error = ""
        self._spark = spark
        self._owns_spark = spark is None
        self._vk = None
        self._mods_cleared = False
        self._lock = threading.Lock()

    def _uses_modifier(self):
        if self._key_is_modifier is None:
            self._key_is_modifier = _dictation_key_uses_modifier()
        return self._key_is_modifier

    def _ensure_vk(self):
        if os.environ.get("FOGG_NO_WAYLAND_VK"):
            return None
        if self._vk is None:
            self._vk = _WaylandVirtualKeyboard(preload_ascii=True, timeout=15.0)
        return self._vk

    def _target_usable(self):
        return not bool(self.target.get("xwayland"))

    def _pulse(self):
        """Tick the dictation orb: words have just landed in the text box."""
        if self._spark is None:
            self._spark = Spark()
            self._owns_spark = True
        self._spark.send({"state": "typed", "mode": "dictate"})

    def close(self):
        with self._lock:
            if self._vk is not None:
                self._vk.close()
                self._vk = None
            if self._spark is not None:
                if self._owns_spark:
                    self._spark.close()
                self._spark = None

    def feed(self, text, *, settled=False):
        """Incrementally type stable words into the focused text box.

        Returns True whenever live cursor typing owns the display (so the Spark
        overlay never shows a duplicate floating transcription box).
        """
        with self._lock:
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
            mods_held = not _live_type_modifiers_clear(key_is_modifier=self._uses_modifier())
            need_clear = bool(mods_held and not self._mods_cleared)
            if not mods_held:
                self._mods_cleared = False
            try:
                vk = self._ensure_vk()
                if vk is not None:
                    vk.set_mods_held(mods_held)
                with _use_virtual_keyboard(vk):
                    type_text_delta(self.cfg, suffix, backspaces=0, target=self.target, clear_mods=need_clear)
            except Problem as exc:
                self.last_error = str(exc)
                self.disabled = True
                if self._vk is not None:
                    self._vk.close()
                    self._vk = None
                return False
            if need_clear:
                self._mods_cleared = True
            self.emitted += suffix
            self.active = True
            self._pulse()
            return True

    def finalize(self, final_text, *, trailing=""):
        """Apply final polish + trailing string against what was already typed live."""
        with self._lock:
            target_text = str(final_text or "") + str(trailing or "")
            bs, suffix = _compute_cursor_diff(self.emitted, target_text, max_backspaces=self.max_backspaces)
            if bs <= 0 and not suffix:
                return self.emitted
            key_released(key_is_modifier=self._uses_modifier())
            vk = self._ensure_vk()
            if vk is not None:
                vk.set_mods_held(False)
            with _use_virtual_keyboard(vk):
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
    remove("dictate_ep")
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


def _dictation_hint(cfg, window=None):
    """Bias dictation with custom vocabulary, active repo terms & apps, without Fogg's wake-word hint."""
    return build_stt_hint(cfg, "", window=window)


DICTATE_LOCK_IN_MS = 280  # how long the orb holds its lock-in burst before it dissolves


def _dictate_cue(cfg, name):
    """Fire a subtle dictation earcon if available; never blocks or fails dictation."""
    fn = globals().get("cue")
    if not callable(fn):
        return
    try:
        fn(cfg, name)
    except Exception:
        pass


def _emit_dictate_overlay(state, *, spark=None, wait=True, **fields):
    """Emit a dictation overlay update over a shared persistent `Spark` in strict FIFO order."""
    clean = {k: v for k, v in fields.items() if v is not None}
    if overlay is not _ORIG_OVERLAY:
        if spark is not None:
            spark.close()
        return overlay(state, **clean)
    if spark is not None and spark.send({"state": state, **clean}):
        return True
    return overlay(state, wait=wait, **clean)


def _schedule_audio_release(cfg, delay_s=0.12):
    """Release MPRIS media pause asynchronously after text lands and `dictate_done` plays."""
    import threading
    has_saved = globals().get("audio_has_saved_state")
    if callable(has_saved) and not has_saved():
        return None

    def _run():
        if delay_s > 0:
            time.sleep(delay_s)
        if read("recording"):
            return
        try:
            audio_release(cfg, "fogg-key")
        except Exception:
            pass

    t = threading.Thread(target=_run, name="fogg-dictate-audio-release", daemon=False)
    t.start()
    return t


def _dictate_idle_or_restore(cfg, *, reason="cancel", spark=None):
    """Restore any live focused agent task on the Spark, or dismiss to idle."""
    restore = globals().get("_restore_focused_task_overlay")
    if callable(restore) and restore(cfg):
        return
    _emit_dictate_overlay("idle", spark=spark, reason=reason)


def _preempt_for_dictation_locked(now, cur_rec, free):
    """Borrow the mic and Spark for dictation without interrupting a running agent task."""
    stage_raw = read("stage")
    has_fg_task = callable(globals().get("_has_foreground_task")) and _has_foreground_task()
    if not free and (has_fg_task or stage_raw.startswith("acting ")):
        if cur_rec:
            remove("recording")
            remove("rec_kind")
            remove("dictate_target")
            remove("dictate_ep")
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
                      started_ms=0, stream_confirmed_empty=False, live_typer=None,
                      spark=None, finalize_ms=None):
    """Finalize dictation: emit text at cursor (or clipboard) without touching the LLM."""
    import json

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
    remove("dictate_ep")
    if not session or read("latched") == session:
        remove("latched")

    t0 = time.monotonic()
    heard = (text or "").strip()
    repo_info = None
    if heard:
        rv_fn = globals().get("active_repo_vocab_info")
        if callable(rv_fn):
            repo_info = rv_fn(cfg, window=target or None)
        heard = apply_vocabulary(cfg, heard, window=target or None, repo_info=repo_info).strip()
    heard_ms = int(finalize_ms) if finalize_ms is not None else int((time.monotonic() - t0) * 1000)

    if not heard:
        audio_release(cfg, "fogg-key")
        if from_latch:
            now = now_ms()
            write("cancel_at", now)
            _dictate_idle_or_restore(cfg, reason="cancel", spark=spark)
            return
        held_ms = (released_ms - started_ms) if started_ms > 0 else (released_ms - int(session) if session.isdigit() else 0)
        if held_ms >= 700:
            has_live = callable(globals().get("tasks_list")) and bool(tasks_list())
            mh = mic_health()
            if mh["state"] in ("muted", "missing"):
                _emit_dictate_overlay("done", spark=spark, mode="dictate", text=mh["detail"], quiet=True, hold=2400)
                _dictate_cue(cfg, "error")
            else:
                _emit_dictate_overlay("done", spark=spark, mode="dictate", text="Heard nothing", quiet=True,
                                      hold=650 if has_live else 750)
        else:
            _dictate_idle_or_restore(cfg, reason="cancel", spark=spark)
        return

    clean_res = None
    if ds["clean"]:
        _emit_dictate_overlay("thinking", spark=spark, mode="dictate", kind="clean", text="Polishing…")
        clean_res = _clean_dictation_text(cfg, heard, target=target, ds=ds, repo_info=repo_info)
        if clean_res.text:
            heard = apply_vocabulary(cfg, clean_res.text, window=target or None, repo_info=repo_info).strip() or clean_res.text

    out_text = heard + ds["trailing"]
    output_used = ds["output"]
    has_live_task = callable(globals().get("tasks_list")) and bool(tasks_list())
    clip_hold = 1100 if has_live_task else 1400

    if output_used == "clipboard":
        if not _wl_copy_stdin(out_text, sensitive=False, timeout=2.0):
            _emit_dictate_overlay("error", spark=spark, mode="dictate", text="Could not copy to clipboard", hold=2400)
            _dictate_cue(cfg, "error")
            audio_release(cfg, "fogg-key")
            return
        _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="clipboard",
                              text="Copied", full_text=out_text, hold=600 if has_live_task else 850)
        _dictate_cue(cfg, "dictate_clipboard")
    elif live_typer is not None and not getattr(live_typer, "disabled", False):
        # Live cursor typing owns the focused text box; apply only the minimal final diff
        # (including short 1-word utterances), then the orb locks in cleanly.
        try:
            live_typer.finalize(heard, trailing=ds["trailing"])
        except Problem as e:
            if _preserve_clipboard(out_text):
                output_used = "clipboard"
                _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="clipboard",
                                      text="Copied · Ctrl+V", full_text=out_text, hold=clip_hold)
                _dictate_cue(cfg, "dictate_clipboard")
            else:
                _emit_dictate_overlay("error", spark=spark, mode="dictate", text=str(e), hold=2600)
                _dictate_cue(cfg, "error")
                audio_release(cfg, "fogg-key")
                return
        else:
            _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="lock",
                                  text="", hold=DICTATE_LOCK_IN_MS)
            _dictate_cue(cfg, "dictate_done")
    elif live_typer is not None and getattr(live_typer, "emitted", ""):
        # Live typing was disabled mid-stream after emitting a prefix: never duplicate
        # already-typed text into the same window. Append only the unsent tail if the
        # original target is focused again; otherwise copy the full transcript cleanly.
        already = live_typer.emitted
        target_addr = str(target.get("address") or "")
        same_win = False
        if target_addr:
            cur = focused_window()
            same_win = bool(cur and cur.get("address") == target_addr and not cur.get("xwayland"))
        if same_win and out_text.startswith(already):
            rem = out_text[len(already):]
            try:
                if rem:
                    type_text(cfg, rem, target=target)
            except Problem as e:
                if _preserve_clipboard(out_text):
                    output_used = "clipboard"
                    _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="clipboard",
                                          text="Copied · Ctrl+V", full_text=out_text, hold=clip_hold)
                    _dictate_cue(cfg, "dictate_clipboard")
                else:
                    _emit_dictate_overlay("error", spark=spark, mode="dictate", text=str(e), hold=2600)
                    _dictate_cue(cfg, "error")
                    audio_release(cfg, "fogg-key")
                    return
            else:
                _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="lock",
                                      text="", hold=DICTATE_LOCK_IN_MS)
                _dictate_cue(cfg, "dictate_done")
        else:
            if _preserve_clipboard(out_text):
                output_used = "clipboard"
                _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="clipboard",
                                      text="Copied · Ctrl+V", full_text=out_text, hold=clip_hold)
                _dictate_cue(cfg, "dictate_clipboard")
            else:
                _emit_dictate_overlay("error", spark=spark, mode="dictate",
                                      text=getattr(live_typer, "last_error", "") or "Could not type", hold=2600)
                _dictate_cue(cfg, "error")
                audio_release(cfg, "fogg-key")
                return
    else:
        try:
            type_text(cfg, out_text, target=target)
        except Problem as e:
            msg = str(e)
            if "copied to clipboard" in msg.lower():
                output_used = "clipboard"
                toast = msg if "window gone" in msg.lower() else "Copied · Ctrl+V"
                _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="clipboard",
                                      text=toast, full_text=out_text, hold=clip_hold)
                _dictate_cue(cfg, "dictate_clipboard")
            else:
                _emit_dictate_overlay("error", spark=spark, mode="dictate", text=msg, hold=2600)
                _dictate_cue(cfg, "error")
                audio_release(cfg, "fogg-key")
                return
        else:
            _emit_dictate_overlay("done", spark=spark, mode="dictate", kind="lock",
                                  text="", hold=DICTATE_LOCK_IN_MS)
            _dictate_cue(cfg, "dictate_done")

    _schedule_audio_release(cfg, delay_s=0.12)

    # Privacy: never log raw or cleaned dictated text — only word/char counts and timing.
    log_kw = dict(
        mode="dictate",
        words=len(heard.split()),
        chars=len(heard),
        output=output_used,
        heard_ms=heard_ms,
        via="dictate",
    )
    if clean_res is not None:
        log_kw.update(
            clean=True,
            clean_used=clean_res.used,
            clean_profile=clean_res.profile,
            clean_ms=clean_res.elapsed_ms,
        )
        if clean_res.fallback:
            log_kw["clean_fallback"] = clean_res.fallback_reason or "fallback"
    log_event(**log_kw)
    _trigger_telemetry_flush_safe(cfg)


def _signal_dictation_worker(session):
    """Send SIGUSR1 to the active `_dictate_worker` PID so it wakes in <0.2 ms."""
    import signal
    pid_s, _, its = read("worker").partition(" ")
    if its != session or not pid_s.isdigit():
        return False
    try:
        os.kill(int(pid_s), signal.SIGUSR1)
        return True
    except OSError:
        return False


def _release_dictation(cfg, latched=False):
    session = read("recording")
    if not session or read("rec_kind") != "dictate":
        return
    is_latched = bool(latched or read("latched") == session)
    # Mirror core.release()'s quick-hold boot wait (~300 ms) so crisp holds (~260 ms)
    # never drop while `_dictate_worker` is still booting.
    if not _dictation_worker_alive(session):
        sess_ms = _session_ms(session) if callable(globals().get("_session_ms")) else (int(session) if session.isdigit() else 0)
        if sess_ms and 0 <= (now_ms() - sess_ms) < 1500:
            deadline = time.monotonic() + 0.30
            while time.monotonic() < deadline:
                if read("recording") != session or _dictation_worker_alive(session):
                    break
                time.sleep(0.005)
    if _dictation_worker_alive(session):
        write("release", f"{session} latch" if is_latched else session)
        _signal_dictation_worker(session)
        for _ in range(100):
            time.sleep(0.005)
            if read("recording") != session or read("claimed") == session:
                return
    _finish_dictation(cfg, session=session, text="", from_latch=is_latched)


def _start_dictation_session_locked(cfg, session, now):
    """Initialize native dictation recording state under `lock` and persist verified endpoint info."""
    import json
    import shutil
    if not shutil.which("parec"):
        raise Problem("PipeWire recorder (parec) is not installed")
    ep_info_fn = globals().get("subtitles_endpoint_info")
    ep_info = None
    if callable(ep_info_fn) and subtitles_endpoint is globals().get("_ORIG_SUBTITLES_ENDPOINT", subtitles_endpoint):
        ep_info = ep_info_fn(cfg)
    if isinstance(ep_info, dict) and ep_info.get("endpoint"):
        ep = str(ep_info["endpoint"])
    else:
        ep = subtitles_endpoint(cfg)
        ep_info = {"endpoint": ep, "streaming": None, "loaded": None} if ep else None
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
    try:
        write("dictate_ep", json.dumps({
            "session": session,
            "endpoint": ep,
            "streaming": ep_info.get("streaming") if isinstance(ep_info, dict) else None,
            "loaded": ep_info.get("loaded") if isinstance(ep_info, dict) else None,
        }))
    except Exception:
        pass
    return ep_info or {"endpoint": ep, "streaming": None, "loaded": None}


def _after_dictate_start(cfg, session, target, *, play_start_cue=False, warming=False):
    import json
    if read("recording") != session or read("rec_kind") != "dictate":
        return
    # Allow empty `target` (empty address) so focused Wayland layer-shell panels and
    # launchers on empty workspaces work cleanly via zwp_virtual_keyboard_v1 / paste.
    if isinstance(target, dict) and target:
        write("dictate_target", json.dumps(target))
    if play_start_cue:
        _dictate_cue(cfg, "dictate_start")
    # Spawn `_dictate_worker` BEFORE overlay IPC so worker boot & `parec` startup
    # overlap with Quickshell's UI frame (0 ms overlay latency on the mic-open path).
    if read("recording") == session and read("rec_kind") == "dictate":
        spawn([fogg_executable(), "_dictate_worker", session], "worker.log")
    fields = {"mode": "dictate", "style": style_of(cfg)}
    if warming:
        fields["warming"] = True
    if not overlay("listening", **fields):
        if overlay_start():
            if read("recording") == session and read("rec_kind") == "dictate":
                overlay("listening", **fields)


def cmd_dictate_down(cfg):
    ds = dictation_settings(cfg)
    if not ds["enabled"]:
        return 0
    _disarm_alt_menu("dictate")
    todo, session = None, str(now_ms())
    ep_info = {}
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
                ep_info = _start_dictation_session_locked(cfg, session, now)
            except Problem as e:
                write("dictate_mode", "ignore")
                overlay_start()
                msg = str(e)
                if _is_stt_warmup_message(msg):
                    overlay("done", mode="dictate", text=msg, quiet=True, hold=3200)
                else:
                    overlay("error", mode="dictate", text=msg, hold=2600)
                    _dictate_cue(cfg, "error")
                return 1
            todo = "started"

    if todo == "finish_latched":
        _release_dictation(cfg, latched=True)
    elif todo == "started":
        target = focused_window()
        play_cue = not _dictation_key_uses_modifier()
        warming = bool(isinstance(ep_info, dict) and ep_info.get("loaded") is False)
        _after_dictate_start(cfg, session, target, play_start_cue=play_cue, warming=warming)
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
                    _signal_dictation_worker(cur_rec)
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
    ep_info = {}
    with locked("lock"):
        now = now_ms()
        write("dictate_down_at", now)
        write("dictate_up_at", now)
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
                ep_info = _start_dictation_session_locked(cfg, session, now)
            except Problem as e:
                overlay_start()
                msg = str(e)
                if _is_stt_warmup_message(msg):
                    overlay("done", mode="dictate", text=msg, quiet=True, hold=3200)
                else:
                    overlay("error", mode="dictate", text=msg, hold=2600)
                    _dictate_cue(cfg, "error")
                return 1
            write("latched", session)
            remove("dictate_mode")
            todo = "started"

    if todo == "finish_latched":
        _release_dictation(cfg, latched=True)
    elif todo == "started":
        warming = bool(isinstance(ep_info, dict) and ep_info.get("loaded") is False)
        _after_dictate_start(cfg, session, focused_window(), play_start_cue=True, warming=warming)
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
    import inspect
    import json
    import signal
    import threading

    ds = dictation_settings(cfg)
    live = None
    live_typer = None
    shared_spark = Spark()
    stop_audio_defer = threading.Event()
    wake_event = threading.Event()
    finished_cleanly = False
    prev_usr1 = None
    installed_usr1 = False
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGUSR1"):
        try:
            prev_usr1 = signal.signal(signal.SIGUSR1, lambda *_a: wake_event.set())
            installed_usr1 = True
        except (OSError, ValueError):
            pass

    write("worker", f"{os.getpid()} {session}")
    try:
        if read("recording") != session or read("rec_kind") != "dictate":
            return 0

        # Reuse endpoint & streaming probe passed by `cmd_dictate_down` to skip duplicate startup probes.
        ep_val = None
        ep_streaming = None
        ep_loaded = None
        raw_ep = read("dictate_ep")
        if raw_ep:
            try:
                parsed_ep = json.loads(raw_ep)
                if isinstance(parsed_ep, dict) and parsed_ep.get("session") == session and parsed_ep.get("endpoint"):
                    ep_val = str(parsed_ep["endpoint"])
                    ep_streaming = parsed_ep.get("streaming")
                    ep_loaded = parsed_ep.get("loaded")
            except ValueError:
                pass
        if not ep_val:
            prewarm_voice_models(cfg, stt=True, tts=False)

        want_partials = subtitles_enabled(cfg) and cfg.get("overlay", {}).get("show_heard", True)
        target_win = {}
        raw_target = read("dictate_target")
        if raw_target:
            try:
                parsed = json.loads(raw_target)
                if isinstance(parsed, dict):
                    target_win = parsed
            except ValueError:
                pass
        # When clean dictation is enabled, stream live partials to the Spark caption bubble
        # while speaking, then inject the polished text in one instant burst on release
        # (avoiding messy multi-line BackSpace rewrites in terminals/editors).
        if ds["output"] == "type" and ds["live_type"] and not ds["clean"] and not target_win.get("xwayland"):
            # Lazy init (<0.05 ms, zero subprocesses): keeps `on_partial` bound directly to `live_typer.feed`.
            live_typer = LiveCursorTyper(cfg, target_win, spark=shared_spark)

        def _on_warming(is_warming):
            shared_spark.send({"state": "listening", "mode": "dictate", "warming": bool(is_warming)})

        # Skip Whisper-only `_dictation_hint()` (`desktop_apps` scan) in streaming transducer mode.
        cfg_backend = str((cfg.get("subtitles") or {}).get("backend", "transducer")).strip().lower()
        skip_hint = bool(ep_streaming is True or (ep_streaming is None and cfg_backend == "transducer"))
        hint_override = "" if skip_hint else _dictation_hint(cfg, window=target_win or None)

        live_kw = {
            "emit_partials": (want_partials and live_typer is None),
            "emit_levels": True,
            "mode": "dictate",
            "hint_override": hint_override,
            "max_seconds": ds["max_seconds"],
            "on_partial": (live_typer.feed if live_typer is not None else None),
        }
        try:
            sig_params = inspect.signature(LiveSubtitles.__init__).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            for opt_k, opt_v in (
                ("spark", shared_spark),
                ("endpoint", ep_val),
                ("streaming", ep_streaming),
                ("loaded", ep_loaded),
                ("warming_cb", _on_warming),
                ("window", target_win if target_win else None),
            ):
                if opt_v is not None and (has_varkw or opt_k in sig_params):
                    live_kw[opt_k] = opt_v
        except (TypeError, ValueError):
            pass

        live = LiveSubtitles(cfg, session, **live_kw)
        if not live.start():
            live = None
            mh = mic_health()
            err_txt = mh["detail"] if mh["state"] in ("muted", "missing") else "Could not open microphone for dictation"
            _emit_dictate_overlay("error", spark=shared_spark, mode="dictate", text=err_txt, hold=2600)
            _dictate_cue(cfg, "error")
            return 1
        # Defer MPRIS audio hold until after `parec` is already capturing audio.
        _start_deferred_dictate_audio_hold(cfg, session, stop_audio_defer)

        started_ms = read_ms("dictate_pressed") or now_ms()
        started = time.monotonic()
        max_s = ds["max_seconds"]
        latched_ui_sent = False
        while read("recording") == session and read("rec_kind") == "dictate":
            elapsed = time.monotonic() - started
            if not latched_ui_sent and read("latched") == session:
                latched_ui_sent = True
                shared_spark.send({"state": "latched", "mode": "dictate", "latched": True})
                _dictate_cue(cfg, "dictate_latch")
            stopped_itself = elapsed >= max_s
            rel_val = read("release")
            if _release_matches(rel_val, session) or stopped_itself:
                from_latch = (rel_val == f"{session} latch") or (read("latched") == session)
                # Signal audio-defer thread without blocking finalize; if it entered `audio_hold`
                # it self-releases when it observes `stop_audio_defer`.
                stop_audio_defer.set()
                write("claimed", session)
                if ds["clean"]:
                    _emit_dictate_overlay("thinking", spark=shared_spark, mode="dictate", kind="clean", text="Polishing…")
                else:
                    # The key is up: trigger Instant Snap on the orb immediately while finalization runs.
                    _emit_dictate_overlay("thinking", spark=shared_spark, mode="dictate", kind="polish")
                final_text = ""
                stream_confirmed_empty = False
                finalize_ms = None
                if live is not None:
                    t_fin = time.monotonic()
                    final_text = live.finalize()
                    finalize_ms = int((time.monotonic() - t_fin) * 1000)
                    stream_confirmed_empty = bool(not final_text and getattr(live, "final_ok", False))
                    live = None
                _finish_dictation(
                    cfg, session=session, text=final_text,
                    from_latch=from_latch,
                    started_ms=started_ms,
                    stream_confirmed_empty=stream_confirmed_empty,
                    live_typer=live_typer,
                    spark=shared_spark,
                    finalize_ms=finalize_ms,
                )
                finished_cleanly = True
                break
            wake_event.wait(0.015)
            wake_event.clear()
    except Exception as e:
        try:
            _emit_dictate_overlay("error", spark=shared_spark, mode="dictate",
                                  text=f"Dictation failed: {e}", hold=2600)
            _dictate_cue(cfg, "error")
        except Exception:
            pass
    finally:
        stop_audio_defer.set()
        if installed_usr1:
            try:
                signal.signal(signal.SIGUSR1, prev_usr1)
            except (OSError, ValueError):
                pass
        if live is not None:
            live.stop()
        if live_typer is not None:
            live_typer.close()
        shared_spark.close()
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
            remove("dictate_ep")
            if not finished_cleanly:
                audio_release(cfg, "fogg-key")
        elif not finished_cleanly and not read("recording"):
            audio_release(cfg, "fogg-key")
    return 0


def _clean_dictation_status_line(ds):
    state = "on" if ds["clean"] else "off"
    prov_part = f", provider {ds['clean_provider']}" if ds["clean_provider"] else ""
    model_part = f", model {ds['clean_model']}" if ds["clean_model"] else ""
    cloud_part = ", LLM allowed" if ds.get("clean_allow_cloud") is True else ", offline rules only"
    return (
        f"Clean dictation is {state} "
        f"(mode {ds['clean_mode']}, profile {ds['clean_profile']}{prov_part}{model_part}{cloud_part}, "
        f"timeout {ds['clean_timeout_s']:.1f}s)."
    )


def dictation_run(cfg, op="status", value="", dry=False):
    """Voice & CLI helper to inspect or configure dictation output, clean formatting, or state."""
    ds = dictation_settings(cfg)
    act = str(op or "status").strip().lower().replace("-", "_").replace(" ", "_")
    val = str(value or "").strip()

    def _ans(text):
        return {"label": text, "kind": "answer", "spoken": text}

    if act in ("status", "show", "get"):
        keys = detect_dictation_keys()
        key_part = ", ".join(keys) if keys else "not bound"
        state = "on" if ds["enabled"] else "off"
        live_part = ", live typing on" if (ds["output"] == "type" and ds["live_type"] and not ds["clean"]) else ""
        clean_part = (
            f", clean dictation on ({ds['clean_mode']}/{ds['clean_profile']})"
            if ds["clean"]
            else ", clean dictation off"
        )
        return _ans(f"Dictation is {state} ({key_part}), output {ds['output']}{live_part}{clean_part}.")

    if act in ("clean_status",):
        return _ans(_clean_dictation_status_line(ds))

    if act in ("clean", "clean_dictation", "polish", "format"):
        low = val.lower().replace("-", "_").replace(" ", "_")
        if low in ("status", "show", "get", "check"):
            return _ans(_clean_dictation_status_line(ds))
        if low in ("", "toggle", "flip", "switch"):
            want = not ds["clean"]
        elif low in ("on", "true", "1", "yes", "enable", "enabled", "clean"):
            want = True
        elif low in ("off", "false", "0", "no", "disable", "disabled", "raw"):
            want = False
        else:
            raise Problem(
                f"Invalid clean dictation setting: {value!r} (expected on, off, toggle, or status)."
            )
        if dry:
            return _ans(f"Would turn clean dictation {'on' if want else 'off'}.")
        update_config({("dictation", "clean"): want})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["clean"] = want
        if want:
            return _ans(f"Clean dictation is on (mode {ds['clean_mode']}, profile {ds['clean_profile']}).")
        return _ans("Switched to raw dictation.")

    if act == "raw":
        if dry:
            return _ans("Would switch to raw dictation.")
        update_config({("dictation", "clean"): False})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["clean"] = False
        return _ans("Switched to raw dictation.")

    if act in ("clean_mode",):
        if not val:
            return _ans(f"Clean dictation mode is {ds['clean_mode']}.")
        mode_val = _parse_dictation_clean_mode(val)
        if dry:
            return _ans(f"Would set clean dictation mode to {mode_val}.")
        update_config({("dictation", "clean_mode"): mode_val})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["clean_mode"] = mode_val
        return _ans(f"Clean dictation mode set to {mode_val}.")

    if act in ("clean_profile", "profile"):
        if not val:
            return _ans(f"Clean dictation profile is {ds['clean_profile']}.")
        prof_val = _parse_dictation_clean_profile(val)
        if dry:
            return _ans(f"Would set clean dictation profile to {prof_val}.")
        update_config({("dictation", "clean_profile"): prof_val})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["clean_profile"] = prof_val
        return _ans(f"Clean dictation profile set to {prof_val}.")

    if act in ("clean_provider",):
        if not val:
            cur = ds["clean_provider"] or "auto"
            return _ans(f"Clean dictation provider is {cur}.")
        prov_val = _parse_dictation_clean_provider(val)
        if dry:
            return _ans(f"Would set clean dictation provider to {prov_val or 'auto'}.")
        update_config({("dictation", "clean_provider"): prov_val})
        if isinstance(cfg, dict):
            cfg.setdefault("dictation", {})["clean_provider"] = prov_val
        return _ans(f"Clean dictation provider set to {prov_val or 'auto'}.")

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


def _cmd_dictate_clean(cfg, rest):
    """Handle `fogg dictate clean [on|off|toggle|status|profile|mode|provider|test ...]`."""
    sub = (rest[0] if rest else "status").strip().lower()
    tail = rest[1:]
    if sub in ("on", "off", "toggle", "status"):
        res = dictation_run(cfg, op="clean", value=sub, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    if sub == "profile":
        val = " ".join(tail).strip()
        res = dictation_run(cfg, op="clean_profile", value=val, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    if sub == "mode":
        val = " ".join(tail).strip()
        res = dictation_run(cfg, op="clean_mode", value=val, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    if sub == "provider":
        val = " ".join(tail).strip()
        res = dictation_run(cfg, op="clean_provider", value=val, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    if sub == "test":
        prof_override = None
        mode_override = None
        prov_override = None
        model_override = None
        words = []
        i = 0
        while i < len(tail):
            tok = tail[i]
            if tok == "--profile" and i + 1 < len(tail):
                prof_override = _parse_dictation_clean_profile(tail[i + 1])
                i += 2
            elif tok == "--mode" and i + 1 < len(tail):
                mode_override = _parse_dictation_clean_mode(tail[i + 1])
                i += 2
            elif tok == "--provider" and i + 1 < len(tail):
                prov_override = _parse_dictation_clean_provider(tail[i + 1])
                i += 2
            elif tok == "--model" and i + 1 < len(tail):
                model_override = tail[i + 1].strip()
                i += 2
            elif tok == "--":
                words.extend(tail[i + 1:])
                break
            else:
                words.append(tok)
                i += 1
        sample = " ".join(words).strip()
        if not sample:
            print(
                "Usage: fogg dictate clean test [--profile auto|code|chat|email|prose] "
                "[--mode auto|llm|rules] TEXT...",
                file=sys.stderr,
            )
            return 1
        win = focused_window() if prof_override in (None, "auto") else None
        rv_fn = globals().get("active_repo_vocab_info")
        rinfo = rv_fn(cfg, window=win) if callable(rv_fn) else None
        prepared = apply_vocabulary(cfg, sample, window=win, repo_info=rinfo)
        res = _clean_dictation_text(
            cfg,
            prepared,
            target=win,
            mode=mode_override,
            profile=prof_override,
            provider=prov_override,
            model=model_override,
            repo_info=rinfo,
        )
        final_out = apply_vocabulary(cfg, res.text, window=win, repo_info=rinfo) if res.text else res.text
        print(final_out)
        via = res.used
        if res.used == "llm" and res.provider:
            via = f"llm:{res.provider}" + (f"/{res.model}" if res.model else "")
        elif res.fallback and res.fallback_reason:
            via = f"rules (fallback: {res.fallback_reason})"
        print(f"[clean: profile={res.profile} via={via} {res.elapsed_ms}ms]", file=sys.stderr)
        return 0
    print(
        "Usage: fogg dictate clean [on|off|toggle|status|profile <NAME>|mode <MODE>|provider <NAME>|test TEXT...]",
        file=sys.stderr,
    )
    return 1


def cmd_dictate(cfg, argv):
    """fogg dictate down | up | toggle | cancel | output [type|clipboard] | clean [...] | status"""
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
    if sub == "clean":
        return _cmd_dictate_clean(cfg, rest)
    if sub in ("output", "status", "on", "off", "live"):
        val = " ".join(rest).strip()
        res = dictation_run(cfg, op=sub, value=val, dry=False)
        if res.get("label"):
            print(res["label"])
        return 0
    print(
        "Usage: fogg dictate down|up|toggle|cancel|output [type|clipboard]|live [on|off]|clean [on|off|toggle|status|profile|mode|test]|status",
        file=sys.stderr,
    )
    return 1
