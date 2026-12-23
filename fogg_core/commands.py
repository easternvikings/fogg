# --------------------------------------------------------------- commands --

def _parse_active_press(raw):
    """Normalize keys.active_press to 'interrupt' or 'deactivate'."""
    s = str(raw if raw is not None else "interrupt").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("deactivate", "toggle_off", "toggle", "cancel", "off", "stop", "dismiss", "turn_off"):
        return "deactivate"
    if s in ("interrupt", "finish", "legacy", "relisten", "listen", "submit", "send", "new", "new_session", "new_agent"):
        return "interrupt"
    raise Problem(f"Invalid active_press mode: {raw!r} (expected 'interrupt' or 'deactivate').")


def _parse_double_tap_action(raw):
    """Normalize keys.double_tap_action to 'mute_voice', 'command', or 'off'."""
    s = str(raw if raw is not None else "mute_voice").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("mute_voice", "mute", "toggle_voice", "voice", "voice_mute", "mute_toggle", "on", "true"):
        return "mute_voice"
    if s in ("command", "custom", "custom_command", "cmd"):
        return "command"
    if s in ("off", "none", "disabled", "disable", "false"):
        return "off"
    raise Problem(f"Invalid double_tap_action: {raw!r} (expected 'mute_voice', 'command', or 'off').")


_HYPR_SPECIAL_KEYS = {
    "space": "Space",
    "return": "Enter",
    "escape": "Esc",
    "tab": "Tab",
    "backspace": "Backspace",
    "grave": "`",
    "caps_lock": "Caps Lock",
    "menu": "Menu",
    "insert": "Ins",
    "delete": "Del",
    "home": "Home",
    "end": "End",
    "prior": "PgUp",
    "next": "PgDn",
    "alt_r": "Right Alt",
    "iso_level3_shift": "Right Alt",
    "alt_l": "Left Alt",
    "control_r": "Right Ctrl",
    "control_l": "Left Ctrl",
    "shift_r": "Right Shift",
    "shift_l": "Left Shift",
    "super_r": "Right Super",
    "super_l": "Left Super",
    "xf86audiomute": "Mute Key",
    "xf86audiomicmute": "Mic Mute Key",
    "xf86audioraisevolume": "Vol+ Key",
    "xf86audiolowervolume": "Vol- Key",
}


def decode_hypr_chord(modmask, key, keycode=0):
    """Decode a Hyprland modmask + key into ordered chord tokens (e.g. ['Super', 'Space'] or ['Right Alt'])."""
    k = str(key or "").strip()
    low = k.lower()
    if k:
        pretty_key = _HYPR_SPECIAL_KEYS.get(low, k.upper() if len(k) == 1 else k)
    elif keycode:
        pretty_key = f"Key {int(keycode)}"
    else:
        return []
    mods = []
    if (modmask & 64) and low not in ("super_r", "super_l"):
        mods.append("Super")
    if (modmask & 4) and low not in ("control_r", "control_l"):
        mods.append("Ctrl")
    if (modmask & 8) and low not in ("alt_r", "alt_l", "iso_level3_shift"):
        mods.append("Alt")
    if (modmask & 1) and low not in ("shift_r", "shift_l"):
        mods.append("Shift")
    return mods + [pretty_key]


def _format_hypr_activation_chord(modmask, key, keycode=0):
    """Format a Hyprland modmask + key into a compact, readable shortcut label."""
    return "+".join(decode_hypr_chord(modmask, key, keycode))


def detect_activation_keys(binds=None):
    """Return formatted Hyprland shortcut chords bound to Fogg's talk/activation key."""
    import re
    if binds is None:
        binds = _hypr_json("binds", [])
    found = []
    for b in binds:
        if not isinstance(b, dict) or b.get("release"):
            continue
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        arg_has_fogg = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)(?:\s|$)', arg))
        arg_is_dictate = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)\s+dictate\b', arg))
        arg_match = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)\s+(?:down|toggle)\b', arg))
        if arg_is_dictate or (arg_has_fogg and not arg_match):
            continue
        desc_talk = any(w in desc for w in ("talk", "speak", "push-to-talk", "latch", "activate", "voice layer"))
        desc_other = any(w in desc for w in ("settings", "setup", "cancel", "mute", "dictat"))
        desc_match = "fogg" in desc and "released" not in desc and not desc_other and (desc_talk or True)
        if not (arg_match or desc_match):
            continue
        chord = _format_hypr_activation_chord(int(b.get("modmask") or 0), b.get("key") or "", b.get("keycode") or 0)
        if chord and chord not in found:
            found.append(chord)
    found.sort(key=lambda s: (s.count("+"), len(s), s))
    return found


_ORIG_DETECT_ACTIVATION_KEYS = detect_activation_keys


def _pick_primary_key(keys, preferred):
    """Pick the primary Hyprland chord from `keys`, preferring `preferred` when bound."""
    cleaned = [str(k).strip() for k in (keys or ()) if str(k).strip()]
    if not cleaned:
        return ""
    for k in cleaned:
        if k == preferred:
            return k
    cleaned.sort(key=lambda s: (s.count("+"), len(s), s))
    return cleaned[0]


def _detect_activation_and_dictation_keys():
    """Fetch Hyprland binds once when both detectors are unpatched."""
    act_unpatched = detect_activation_keys is _ORIG_DETECT_ACTIVATION_KEYS
    dict_unpatched = detect_dictation_keys is _ORIG_DETECT_DICTATION_KEYS
    if act_unpatched and dict_unpatched:
        binds = _hypr_json("binds", [])
        return detect_activation_keys(binds=binds), detect_dictation_keys(binds=binds)
    return detect_activation_keys(), detect_dictation_keys()


def resolve_primary_keys():
    """Single source of truth for Fogg's primary talk & dictation keys across CLI, orb tour, and UI."""
    talk_all, dict_all = _detect_activation_and_dictation_keys()
    talk_primary = _pick_primary_key(talk_all, "Right Alt")
    dict_primary = _pick_primary_key(dict_all, "Left Alt")
    talk_label = talk_primary or "Right Alt"
    dict_label = dict_primary or "Left Alt"
    return {
        "talk": talk_label,
        "talk_parts": tuple(p.strip() for p in talk_label.split("+") if p.strip()),
        "talk_all": talk_all,
        "talk_bound": bool(talk_primary),
        "dictate": dict_label,
        "dictate_parts": tuple(p.strip() for p in dict_label.split("+") if p.strip()),
        "dictate_all": dict_all,
        "dictate_bound": bool(dict_primary),
    }


def _strip_config_comment(line, marker):
    """Strip a line comment (`--` or `#`) outside single/double quotes."""
    quote = None
    escaped = False
    mlen = len(marker)
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if quote:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif line[i:i + mlen] == marker:
                return line[:i]
    return line


def _expand_binding_target(raw_path, home_dir=None):
    p = str(raw_path or "").strip()
    if not p:
        return ""
    home = os.path.expanduser(home_dir or "~")
    if p == "~" or p.startswith("~/"):
        return os.path.join(home, p[2:]) if p.startswith("~/") else home
    if p.startswith("$HOME/"):
        return os.path.join(home, p[len("$HOME/"):])
    if p.startswith("${HOME}/"):
        return os.path.join(home, p[len("${HOME}/"):])
    return p


def _fogg_target_executable(target):
    import shutil
    if not target:
        return False
    if target == "fogg":
        return bool(shutil.which("fogg"))
    return os.path.isfile(target) and os.access(target, os.X_OK)


def _extract_lua_fogg_targets(expr, home_dir=None):
    """Extract executable targets referenced by a Lua assignment like `local fogg = ...`."""
    import re
    targets = []
    home = os.path.expanduser(home_dir or "~")

    # 1. os.getenv("HOME") .. "/...", (os.getenv("HOME") or "") .. "/...", or paths.home .. "/..."
    home_concat_pat = (
        r"""(?:\(\s*)?(?:os\.getenv\(\s*["']HOME["']\s*\)(?:\s+or\s+(?:""|''))?|paths\.home)\s*\)?"""
        r"""\s*\.\.\s*["'](/[^"']*?fogg)["']"""
    )
    for m in re.finditer(home_concat_pat, expr):
        cand = os.path.join(home, m.group(1).lstrip("/"))
        if cand not in targets:
            targets.append(cand)

    # 2. Quoted explicit paths or bare "fogg" outside predicate calls and HOME concatenations
    cleaned = re.sub(home_concat_pat, "", expr)
    cleaned = re.sub(r"""(?:o\.cmd_present|o\.cmd_missing|_fogg_exists|io\.open|os\.getenv)\s*\([^)]*\)""", "", cleaned)
    for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'', cleaned):
        val = (m.group(1) if m.group(1) is not None else m.group(2)).strip()
        if not val:
            continue
        if val == "fogg":
            if "fogg" not in targets:
                targets.append("fogg")
        elif (val.startswith("/") or val.startswith("~/") or val.startswith("$HOME/") or val.startswith("${HOME}/")) and val.rstrip("/").endswith("/fogg"):
            cand = _expand_binding_target(val, home_dir=home)
            if cand and cand not in targets:
                targets.append(cand)
    return targets


def diagnose_hyprland_fogg_bindings(lua_path=None, conf_path=None, *, home_dir=None, fogg_conf_path=None, fogg_lua_path=None):
    """Inspect Hyprland bindings files for Fogg shortcuts pointing to a missing executable.

    Returns a list of dicts describing broken targets (empty when all bindings resolve cleanly).
    """
    import re
    lua_file = os.path.expanduser(lua_path) if lua_path is not None else HYPR_BINDINGS_LUA
    fogg_lua_file = os.path.expanduser(fogg_lua_path) if fogg_lua_path is not None else HYPR_FOGG_LUA
    conf_file = os.path.expanduser(conf_path) if conf_path is not None else HYPR_BINDINGS_CONF
    fogg_file = os.path.expanduser(fogg_conf_path) if fogg_conf_path is not None else HYPR_FOGG_CONF

    targets_to_scan = []
    if lua_path is not None or conf_path is not None or fogg_conf_path is not None or fogg_lua_path is not None:
        if lua_path is not None and os.path.isfile(lua_file):
            targets_to_scan.append(("lua", lua_file))
        if fogg_lua_path is not None and os.path.isfile(fogg_lua_file):
            targets_to_scan.append(("lua", fogg_lua_file))
        if fogg_conf_path is not None and os.path.isfile(fogg_file):
            targets_to_scan.append(("conf", fogg_file))
        if conf_path is not None and os.path.isfile(conf_file):
            targets_to_scan.append(("conf", conf_file))
    else:
        if os.path.isfile(lua_file):
            targets_to_scan.append(("lua", lua_file))
        else:
            if os.path.isfile(fogg_lua_file):
                targets_to_scan.append(("lua", fogg_lua_file))
            if os.path.isfile(fogg_file):
                targets_to_scan.append(("conf", fogg_file))
            if os.path.isfile(conf_file):
                targets_to_scan.append(("conf", conf_file))

    broken = []
    seen = set()

    for dialect, filepath in targets_to_scan:
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue

        marker = "--" if dialect == "lua" else "#"
        fence_start = "-- >>> fogg" if dialect == "lua" else "# >>> fogg"
        fence_end = "-- <<< fogg" if dialect == "lua" else "# <<< fogg"

        stripped_lines = [_strip_config_comment(ln, marker) for ln in lines]
        full_code = "\n".join(stripped_lines)
        in_fenced = False

        for lineno, (raw_ln, code_ln) in enumerate(zip(lines, stripped_lines), start=1):
            s_raw = raw_ln.strip()
            if s_raw == fence_start:
                in_fenced = True
                continue
            if s_raw == fence_end:
                in_fenced = False
                continue

            code = code_ln.strip()
            if not code:
                continue

            if dialect == "lua":
                # Check variable assignments such as `local fogg = "/usr/bin/fogg"`
                m_var = re.match(r"^(?:local\s+)?([A-Za-z_]\w*)\s*=\s*(.+?)\s*$", code)
                if m_var:
                    var_name, rhs = m_var.group(1), m_var.group(2)
                    cands = _extract_lua_fogg_targets(rhs, home_dir=home_dir)
                    if cands:
                        used_in_bind = bool(re.search(
                            r"\b" + re.escape(var_name) + r"""\s*\.\.\s*["']\s*(?:down|up|toggle|dictate)\b""",
                            full_code,
                        ))
                        if used_in_bind or "fogg" in var_name.lower():
                            if not any(_fogg_target_executable(c) for c in cands):
                                primary = cands[0]
                                key = (filepath, primary)
                                if key not in seen:
                                    seen.add(key)
                                    broken.append({
                                        "file": filepath,
                                        "line": lineno,
                                        "target": primary,
                                        "var": var_name,
                                        "in_fenced_block": in_fenced,
                                        "dialect": "lua",
                                    })
                    continue

                # Check direct inline Lua command strings
                for m_dir in re.finditer(
                    r"""["']((?:/|~/|\$HOME/|\$\{HOME\}/)[^"'\s]*/fogg)\s+(?:down|up|toggle|dictate)\b""",
                    code,
                ):
                    cand = _expand_binding_target(m_dir.group(1), home_dir=home_dir)
                    if cand and not _fogg_target_executable(cand):
                        key = (filepath, cand)
                        if key not in seen:
                            seen.add(key)
                            broken.append({
                                "file": filepath,
                                "line": lineno,
                                "target": cand,
                                "var": "",
                                "in_fenced_block": in_fenced,
                                "dialect": "lua",
                            })
                for m_home in re.finditer(
                    r"""(?:os\.getenv\(\s*["']HOME["']\s*\)|paths\.home)\s*\.\.\s*["'](/[^"'\s]*/fogg)\s+(?:down|up|toggle|dictate)\b""",
                    code,
                ):
                    home = os.path.expanduser(home_dir or "~")
                    cand = os.path.join(home, m_home.group(1).lstrip("/"))
                    if cand and not _fogg_target_executable(cand):
                        key = (filepath, cand)
                        if key not in seen:
                            seen.add(key)
                            broken.append({
                                "file": filepath,
                                "line": lineno,
                                "target": cand,
                                "var": "",
                                "in_fenced_block": in_fenced,
                                "dialect": "lua",
                            })
            else:
                for m_conf in re.finditer(
                    r"""\bexec\s*,\s*["']?((?:/|~/|\$HOME/|\$\{HOME\}/)[^\s,"']*/fogg)\s+(?:down|up|toggle|dictate)\b""",
                    code,
                ):
                    cand = _expand_binding_target(m_conf.group(1), home_dir=home_dir)
                    if cand and not _fogg_target_executable(cand):
                        key = (filepath, cand)
                        if key not in seen:
                            seen.add(key)
                            broken.append({
                                "file": filepath,
                                "line": lineno,
                                "target": cand,
                                "var": "",
                                "in_fenced_block": in_fenced,
                                "dialect": "conf",
                            })

    return broken


def keys_settings(cfg):
    """Normalized [keys] configuration."""
    k = cfg.get("keys", {}) if isinstance(cfg, dict) else {}
    try:
        active_press = _parse_active_press(k.get("active_press", "interrupt"))
    except Problem:
        active_press = "interrupt"
    try:
        double_tap_action = _parse_double_tap_action(k.get("double_tap_action", "mute_voice"))
    except Problem:
        double_tap_action = "mute_voice"
    raw_cmd = k.get("double_tap") or []
    if isinstance(raw_cmd, str):
        dt_cmd = [raw_cmd.strip()] if raw_cmd.strip() else []
    else:
        dt_cmd = [str(x).strip() for x in raw_cmd if str(x).strip()]
    try:
        latch_grace_s = max(0.2, min(10.0, float(k.get("latch_grace_s", 0.8))))
    except (TypeError, ValueError):
        latch_grace_s = 0.8
    try:
        latch_gather_s = max(0.0, min(10.0, float(k.get("latch_gather_s", 1.2))))
    except (TypeError, ValueError):
        latch_gather_s = 1.2
    return {
        "tap_ms": max(50, min(2000, int(k.get("tap_ms", 250)))),
        "double_ms": max(100, min(3000, int(k.get("double_ms", 400)))),
        "latch_grace_s": latch_grace_s,
        "latch_gather_s": latch_gather_s,
        "active_press": active_press,
        "double_tap_action": double_tap_action,
        "double_tap": dt_cmd,
    }


def _double_tap_enabled(ks):
    act = ks["double_tap_action"]
    if act == "mute_voice":
        return True
    if act == "command":
        return bool(ks["double_tap"])
    return False


def set_voice_persisted(on, cfg=None):
    """Set fogg's spoken voice on/off, persisting to config.toml and live state."""
    want = bool(on)
    try:
        apply_setting("voice", "enabled", want)
    except Exception:
        set_voice(want)
    if isinstance(cfg, dict):
        v_tbl = cfg.setdefault("voice", {})
        if isinstance(v_tbl, dict):
            v_tbl["enabled"] = want
    if not want:
        if read("speaking") or speaking_now():
            write("hush", "stop")
    elif read("hush") == "stop":
        remove("hush")
    return want


def voice_speaker_label(speaker_id):
    """Human-friendly short display name for a Kokoro speaker ID (e.g. 'af_bella' -> 'Bella')."""
    sid = str(speaker_id or "").strip()
    if not sid:
        return "Bella"
    low = sid.lower()
    for item in VOICE_SPEAKER_CATALOG:
        if item["id"].lower() == low:
            return item["name"]
    if "_" in sid:
        tail = sid.split("_", 1)[1].strip()
        if tail:
            return tail.capitalize()
    return sid


def _resolve_voice_speaker(raw):
    """Resolve a spoken voice name or speaker ID to `(id, display_name)`, or None."""
    import re
    txt = str(raw or "").strip()
    if not txt:
        return None
    cleaned = re.sub(r"(?i)(?:'s|’s)\b", "", txt)
    cleaned = re.sub(r"(?i)\b(?:voice|speaker)\b", "", cleaned)
    cleaned = re.sub(r"[^a-zA-Z0-9_ ]+", " ", cleaned)
    cleaned = " ".join(cleaned.split()).strip().lower()
    if not cleaned:
        return None
    for item in VOICE_SPEAKER_CATALOG:
        if cleaned in (item["id"].lower(), item["name"].lower()):
            return (item["id"], item["name"])
    tokens = cleaned.split()
    for item in VOICE_SPEAKER_CATALOG:
        if item["name"].lower() in tokens or item["id"].lower() in tokens:
            return (item["id"], item["name"])
    return None


def _parse_voice_speed(raw, current_speed):
    """Parse spoken speed ('faster', 'slower', 'normal', '1.5', '1.5x', '150%') into 0.5..2.5."""
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return None
    cur = max(0.5, min(2.5, float(current_speed or DEFAULT_VOICE_SPEED)))
    if s in ("faster", "up", "quicker", "speed up", "increase", "bit faster", "a bit faster"):
        return min(2.5, round(cur + 0.15, 2))
    if s in ("slower", "down", "slow down", "decrease", "bit slower", "a bit slower"):
        return max(0.5, round(cur - 0.15, 2))
    if s in ("normal", "1x", "1.0x"):
        return 1.0
    if s in ("default", "reset"):
        return float(DEFAULT_VOICE_SPEED)
    m_pct = re.match(r"^(\d+(?:\.\d+)?)\s*%$", s)
    if m_pct:
        return max(0.5, min(2.5, round(float(m_pct.group(1)) / 100.0, 2)))
    m_num = re.match(r"^(\d+(?:\.\d+)?)\s*[x×]?$", s)
    if m_num:
        return max(0.5, min(2.5, round(float(m_num.group(1)), 2)))
    raise Problem(f"Couldn't understand voice speed {raw!r}. Try faster, slower, or a number like 1.5.")


def _parse_voice_pause(raw, current_pause_ms):
    """Parse spoken pause ('longer', 'shorter', 'natural', 'default', '120ms', '0.15s', 'untrimmed')
    into (max_pause_ms: int, trim_silence: bool)."""
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return None
    cur = max(0, min(1000, int(round(float(DEFAULT_VOICE_MAX_PAUSE_MS if current_pause_ms is None else current_pause_ms)))))
    if s in (
        "longer", "more", "increase", "up", "wider", "slower",
        "longer pause", "longer pauses", "more pause", "more pauses",
        "bigger pause", "bigger pauses", "bit longer", "a bit longer",
    ):
        return min(500, cur + 40), True
    if s in (
        "shorter", "less", "decrease", "down", "tighter", "faster",
        "shorter pause", "shorter pauses", "less pause", "less pauses",
        "smaller pause", "smaller pauses", "bit shorter", "a bit shorter",
    ):
        return max(0, cur - 35), True
    if s in ("natural", "normal", "relaxed", "natural pause", "natural pauses"):
        return 150, True
    if s in ("snappy", "tight", "compact", "quick"):
        return 35, True
    if s in ("default", "reset"):
        return int(round(DEFAULT_VOICE_MAX_PAUSE_MS)), True
    if s in ("none", "zero", "off", "no pause", "no pauses"):
        return 0, True
    if s in ("untrimmed", "full", "no trim", "no trimming", "trim off", "disable trim", "disable trimming"):
        return cur, False
    m_sec = re.match(r"^(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)$", s)
    if m_sec:
        return max(0, min(1000, int(round(float(m_sec.group(1)) * 1000.0)))), True
    m_ms = re.match(r"^(\d+(?:\.\d+)?)\s*(?:ms|milli|millis|millisecond|milliseconds)?$", s)
    if m_ms:
        return max(0, min(1000, int(round(float(m_ms.group(1)))))), True
    raise Problem(f"Couldn't understand voice pause {raw!r}. Try longer, shorter, natural, or a value like 120ms.")


def _parse_voice_backend(raw):
    """Normalize a TTS backend name into 'auto', 'onnx', or 'pytorch'."""
    s = str(raw if raw is not None else "auto").strip().lower().replace("_", "-")
    if s in ("", "auto", "default"):
        return "auto"
    if s in ("onnx", "kokoro-onnx", "cpu", "fast"):
        return "onnx"
    if s in ("pytorch", "torch", "kokoro", "cuda", "gpu"):
        return "pytorch"
    raise Problem(f"Invalid voice backend: {raw!r} (expected 'auto', 'onnx', or 'pytorch').")


def voice_run(cfg, state="", speed="", speaker="", pause="", backend="", dry=False):
    """Voice route handler: mute/unmute, speed, pause, speaker, backend, list, or status."""
    st = str(state or "").strip().lower()
    sp_raw = str(speed or "").strip()
    spk_raw = str(speaker or "").strip()
    pause_raw = str(pause or "").strip()
    bk_raw = str(backend or "").strip()
    vs = voice_settings(cfg)

    if st == "list":
        names = ", ".join(s["name"] for s in VOICE_SPEAKER_CATALOG)
        return _ans(f"Available voices: {names}.")

    if sp_raw or spk_raw or pause_raw or bk_raw:
        new_speed = _parse_voice_speed(sp_raw, vs["speed"]) if sp_raw else None
        new_spk = _resolve_voice_speaker(spk_raw) if spk_raw else None
        new_pause_info = _parse_voice_pause(pause_raw, vs["max_pause_ms"]) if pause_raw else None
        new_backend = _parse_voice_backend(bk_raw) if bk_raw else None
        if spk_raw and new_spk is None:
            raise Problem(f"Unknown voice {spk_raw!r}. Try Bella, Michael, Emma, Heart, Sky, or George.")
        want_on = None
        if st in ("on", "unmute", "true", "enable"):
            want_on = True
        elif st in ("off", "mute", "false", "disable"):
            want_on = False

        new_pause_ms = new_pause_info[0] if new_pause_info is not None else None
        new_trim = new_pause_info[1] if new_pause_info is not None else None

        if not dry:
            if want_on is not None:
                set_voice_persisted(want_on, cfg)
            if new_speed is not None:
                new_speed = float(apply_setting("voice", "speed", new_speed))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["speed"] = new_speed
            if new_pause_ms is not None:
                new_pause_ms = int(apply_setting("voice", "max_pause_ms", new_pause_ms))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["max_pause_ms"] = new_pause_ms
            if new_trim is not None:
                new_trim = bool(apply_setting("voice", "trim_silence", new_trim))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["trim_silence"] = new_trim
            if new_spk is not None:
                apply_setting("voice", "speaker", new_spk[0])
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["speaker"] = new_spk[0]
            if new_backend is not None:
                new_backend = str(apply_setting("voice", "backend", new_backend))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["backend"] = new_backend

        verb = "Would switch" if dry else "Switched"
        verb_set = "Would set" if dry else "Voice"
        pause_desc = (
            "natural untrimmed pauses"
            if (new_trim is False)
            else (f"{new_pause_ms}ms pauses" if new_pause_ms is not None else "")
        )
        bk_labels = {"auto": "auto", "onnx": "ONNX on CPU", "pytorch": "PyTorch"}
        if new_backend is not None and not (new_spk or new_speed is not None or new_pause_ms is not None or new_trim is False):
            lbl = bk_labels.get(new_backend, new_backend)
            msg = (
                f"Would switch TTS backend to {lbl}."
                if dry else f"Switched TTS backend to {lbl}. Restart voice server to apply."
            )
            return _ans(msg, voice_muted=not voice_enabled(cfg))
        if new_spk:
            parts = [f"{verb} voice to {new_spk[1]}"]
            if new_speed is not None:
                parts.append(f"at {new_speed:g}x")
            if pause_desc:
                parts.append(f"with {pause_desc}")
            if new_backend is not None:
                parts.append(f"using {bk_labels.get(new_backend, new_backend)}")
            msg = " ".join(parts) + "."
        elif new_speed is not None and pause_desc:
            msg = (
                f"Would set voice speed to {new_speed:g}x with {pause_desc}."
                if dry
                else f"Voice speed set to {new_speed:g}x, with {pause_desc}."
            )
        elif new_speed is not None:
            msg = f"Voice speed set to {new_speed:g}x." if not dry else f"Would set voice speed to {new_speed:g}x."
        elif new_trim is False:
            msg = "Would turn off silence trimming for natural pauses." if dry else "Silence trimming turned off for natural pauses."
        else:
            msg = f"Would set voice pauses to {new_pause_ms}ms." if dry else f"{verb_set} pauses set to {new_pause_ms}ms."
        return _ans(msg, voice_muted=not voice_enabled(cfg))

    if st in ("status", "check", "get"):
        cur = voice_enabled(cfg)
        if cur:
            pause_txt = f"{int(round(vs['max_pause_ms']))}ms pauses" if vs["trim_silence"] else "natural untrimmed pauses"
            return _ans(
                f"Voice is on — {voice_speaker_label(vs['speaker'])} at {vs['speed']:g}x, {pause_txt}, backend {vs['backend']}.",
                voice_muted=False,
            )
        return _ans("Voice is muted.", voice_muted=True)

    eff_st = st or "on"
    on = (not voice_enabled(cfg)) if eff_st in ("toggle", "flip", "switch") else (eff_st in ("on", "unmute", "true", "enable"))
    if not dry:
        set_voice_persisted(on, cfg)
    return {"kind": "action", "label": "Voice on" if on else "Voice off", "voice_muted": not on, "voice_toggle": True}


def _overlay_voice_status(cfg, voice_on):
    """Show a brief mute/unmute status indicator on the spark overlay."""
    text = "Voice unmuted" if voice_on else "Voice muted"
    fields = dict(
        text=text,
        quiet=True,
        hold=2000,
        style=style_of(cfg),
        voice_muted=not voice_on,
    )
    if not overlay("done", **fields):
        if overlay_start():
            overlay("done", **fields)


def _parse_ms_value(raw, lo, hi, label):
    import re
    if raw is None or isinstance(raw, bool):
        raise Problem(f"Missing {label} in milliseconds.")
    if isinstance(raw, (int, float)):
        ms = int(round(float(raw)))
    else:
        s = str(raw).strip().lower()
        m_s = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)", s)
        m_ms = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:ms|msec|millisecond|milliseconds)?", s)
        if m_s:
            ms = int(round(float(m_s.group(1)) * 1000))
        elif m_ms:
            ms = int(round(float(m_ms.group(1))))
        else:
            raise Problem(f"Invalid {label}: {raw!r}")
    return max(lo, min(hi, ms))


def activation_key_run(cfg, op="", value="", dry=False):
    """Inspect or update fogg's activation button settings ([keys])."""
    ks = keys_settings(cfg)
    act = str(op or "").strip().lower().replace("-", "_").replace(" ", "_")
    val_raw = str(value or "").strip()
    val_low = val_raw.lower().replace("-", "_").replace(" ", "_")

    if not act or act in ("status", "get", "check", "show"):
        ap_desc = "deactivates Fogg" if ks["active_press"] == "deactivate" else "submits or interrupts and listens"
        dt = ks["double_tap_action"]
        if dt == "mute_voice":
            dt_desc = "mutes or unmutes Fogg's spoken voice"
        elif dt == "command":
            dt_desc = f"runs {' '.join(ks['double_tap'])}" if ks["double_tap"] else "custom command (none set)"
        else:
            dt_desc = "is disabled"
        return _ans(
            f"Pressing the activation button while active {ap_desc}. "
            f"Double-tapping within {ks['double_ms']} milliseconds {dt_desc}."
        )

    if act in ("active_press", "active", "press", "toggle_off", "deactivate"):
        if not val_low:
            if act in ("toggle_off", "deactivate"):
                target = "deactivate"
            else:
                ap_desc = "deactivates Fogg" if ks["active_press"] == "deactivate" else "interrupts and listens"
                return _ans(f"Pressing while active currently {ap_desc}.")
        elif val_low in ("toggle", "flip", "switch"):
            target = "interrupt" if ks["active_press"] == "deactivate" else "deactivate"
        else:
            target = _parse_active_press(val_low)
        if dry:
            return _ans(
                "Would set activation button press while active to deactivate Fogg."
                if target == "deactivate"
                else "Would set activation button press while active to interrupt and listen."
            )
        applied = update_config({("keys", "active_press"): target})
        target = str(applied[("keys", "active_press")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["active_press"] = target
        if target == "deactivate":
            return _ans("Pressing the activation button while active now deactivates Fogg.")
        return _ans("Pressing the activation button while active now interrupts and listens.")

    if act in ("double_tap", "double_tap_action", "double", "mute_tap"):
        if not val_low:
            dt = ks["double_tap_action"]
            desc = "mutes or unmutes spoken voice" if dt == "mute_voice" else ("runs a custom command" if dt == "command" else "is disabled")
            return _ans(f"Double-tap currently {desc}.")
        if val_low in ("toggle", "flip", "switch"):
            target = "off" if ks["double_tap_action"] == "mute_voice" else "mute_voice"
        else:
            target = _parse_double_tap_action(val_low)
        if dry:
            msg = {
                "mute_voice": "Would set double-tap to mute or unmute spoken voice.",
                "command": "Would set double-tap to run your custom command.",
                "off": "Would disable double-tap on the activation button.",
            }[target]
            return _ans(msg)
        applied = update_config({("keys", "double_tap_action"): target})
        target = str(applied[("keys", "double_tap_action")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["double_tap_action"] = target
        if target == "mute_voice":
            return _ans("Double-tapping the activation button now mutes or unmutes spoken voice.")
        if target == "command":
            if ks["double_tap"]:
                return _ans("Double-tapping the activation button now runs your custom command.")
            return _ans("Double-tap set to custom command, though no command is configured yet.")
        return _ans("Double-tap on the activation button disabled.")

    if act in ("double_ms", "double_window", "double_tap_ms", "double_tap_window"):
        if not val_raw:
            return _ans(f"Double-tap window is {ks['double_ms']} milliseconds.")
        target = _parse_ms_value(val_raw, 100, 3000, "double-tap window")
        if dry:
            return _ans(f"Would set double-tap window to {target} milliseconds.")
        applied = update_config({("keys", "double_ms"): target})
        target = int(applied[("keys", "double_ms")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["double_ms"] = target
        return _ans(f"Double-tap window set to {target} milliseconds.")

    if act in ("tap_ms", "tap_threshold", "latch_ms"):
        if not val_raw:
            return _ans(f"Tap threshold is {ks['tap_ms']} milliseconds.")
        target = _parse_ms_value(val_raw, 50, 2000, "tap threshold")
        if dry:
            return _ans(f"Would set tap threshold to {target} milliseconds.")
        applied = update_config({("keys", "tap_ms"): target})
        target = int(applied[("keys", "tap_ms")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["tap_ms"] = target
        return _ans(f"Tap threshold set to {target} milliseconds.")

    raise Problem(f"Unknown activation key operation: {op}")


def _barge_hold_eligible_locked(ours, free, cfg=None):
    """True when a key-down in `active_press == 'deactivate'` mode should
    disambiguate a quick tap (dismiss) from a hold >= tap_ms (instant reply).

    Applies while Fogg is speaking aloud or waiting for a follow-up / spoken
    confirmation — never while a latched recording, wake-word utterance, or
    non-speaking thinking/acting turn owns the floor.
    """
    if ours:
        return False
    if speaking_now() and speaking_kind() != "tour":
        return True
    if not free:
        return False
    if read("awake"):
        return False
    if read("followup") or read("stay") or read("followup_handoff.json") or read("reply_handoff.json"):
        return True
    return load_pending_confirmation(cfg) is not None


def _active_reply_context(cfg=None):
    """Return Fogg's currently visible reply text (while speaking or awaiting follow-up/confirmation)."""
    import json
    words = speaking_words().strip()
    if words:
        return words
    for ho_name in ("followup_handoff.json", "reply_handoff.json"):
        raw_ho = read(ho_name)
        if raw_ho:
            try:
                ho = json.loads(raw_ho)
                if isinstance(ho, dict):
                    txt = str(ho.get("text") or "").strip()
                    if txt:
                        return txt
            except (ValueError, TypeError):
                pass
    pending = load_pending_confirmation(cfg)
    if pending:
        prompt = str(pending.get("prompt") or "").strip()
        if prompt:
            return prompt
    if read("followup") or read("stay"):
        lr_path = last_reply_path() if "last_reply_path" in globals() else os.path.join(STATE_DIR, "last_reply.json")
        lr = _read_json(lr_path, default={})
        if isinstance(lr, dict):
            txt = str(lr.get("text") or "").strip()
            ts = float(lr.get("ts") or 0)
            mem_s = float((cfg or {}).get("conversation", {}).get("memory_s", 180) or 180)
            if txt and (ts <= 0 or (time.time() - ts) <= max(60.0, mem_s)):
                return txt
    return ""


def _write_barge_reply(session, text, confirm=False):
    import json
    if not text and not confirm:
        remove("barge_reply")
        return
    write("barge_reply", json.dumps({"session": str(session), "text": str(text or ""), "confirm": bool(confirm)}))


def _read_barge_reply(session):
    import json
    raw = read("barge_reply")
    if not raw:
        return "", False
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and str(data.get("session") or "") == str(session):
            return str(data.get("text") or ""), bool(data.get("confirm"))
    except (ValueError, TypeError):
        pass
    return "", False


def _promote_barge_hold_ui(cfg, session, reply_ctx="", confirm=False, *, spark=None):
    """Transition the overlay into active listening once a barge-hold press crosses `tap_ms`."""
    if read("recording") != session:
        return
    fields = {"style": style_of(cfg)}
    if reply_ctx:
        fields["text"] = reply_ctx
        fields["kind"] = "answer"
    if confirm:
        fields["confirm"] = True
    if not _emit_overlay("listening", spark=spark, **fields) and overlay_start():
        if read("recording") == session:
            _emit_overlay("listening", spark=spark, **fields)


def _maybe_promote_barge_hold(cfg, session, ks, reply_ctx="", confirm=False, *, spark=None):
    """Promote an active `barge_hold` press to `started` once held >= `tap_ms`.

    Returns 'wait', 'promoted', or 'done' (no longer in barge_hold).
    """
    with locked("lock"):
        if read("recording") != session or read("mode") != "barge_hold":
            return "done"
        pressed = read_ms("pressed")
        if pressed > 0 and (now_ms() - pressed) < ks["tap_ms"]:
            return "wait"
        write("mode", "started")
        remove("barge_reply")
    _promote_barge_hold_ui(cfg, session, reply_ctx=reply_ctx, confirm=confirm, spark=spark)
    return "promoted"


def _fogg_is_active_locked(ours, free, cfg=None):
    """True when fogg is currently listening, thinking, acting, speaking, or awaiting follow-up.

    When a harness task is running in the foreground with `harness.on_interrupt == 'background'`
    and voice is not otherwise active, returns False so pressing the activation key seamlessly
    backgrounds the task and starts listening for a new request in one press.
    """
    if ours:
        return True
    if speaking_now() and speaking_kind() != "tour":
        return True
    if read("awake") or read("followup") or read("stay") or read("followup_handoff.json") or read("reply_handoff.json"):
        return True
    if load_pending_confirmation() is not None:
        return True
    if not free:
        if cfg is not None and read("stage").startswith("acting "):
            if "_fogg_ensure_all_parts" in globals():
                _fogg_ensure_all_parts()
            if harness_settings(cfg)["on_interrupt"] == "background" and _has_foreground_task():
                return False
        return True
    if read("stage"):
        # `stage` is only written while holding `busy`; if `busy` is free, it is stale.
        remove("stage")
        remove("stage_heard")
    return False


def _is_latched_recording_locked(cur_rec):
    """True when `cur_rec` is an active latched Fogg recording ready to finish on a 2nd press."""
    if not cur_rec or read("rec_kind") == "dictate":
        return False
    if read("claimed") == cur_rec or _release_matches(read("release"), cur_rec):
        return False
    if read("mode") in ("started", "barge_hold") and read("latched") != cur_rec:
        return False
    return True


def _deactivate_locked(now, ours, free, abort=False):
    """Cancel all active fogg work while holding `lock`."""
    cur_rec = read("recording") if ours else ""
    if ours:
        remove("recording")
        remove("rec_kind")
        remove("dictate_target")
        remove("cmd_ep")
        remove("latched")
        if cur_rec and (read("claimed") == cur_rec or _release_matches(read("release"), cur_rec)):
            _request_interrupt(cur_rec, cutoff_ms=now + 1, abort=abort)
    else:
        remove("latched")
    stage_raw = read("stage")
    if not free:
        _, _, whose = stage_raw.partition(" ")
        _request_interrupt(whose, cutoff_ms=now + 1, abort=abort)
    elif stage_raw:
        remove("stage")
        remove("stage_heard")
    if not free or read("speaking") or speaking_now():
        write("hush", "stop")
    remove("again")
    remove("carry")
    remove("barge_reply")
    remove("followup")
    remove("stay")
    remove("awake")
    remove("followup_handoff.json")
    remove("reply_handoff.json")
    remove("reply_listen")
    write("cancel_at", now)


def _deactivate_post(cfg):
    """Post-lock cleanup for deactivation."""
    clear_pending_confirmation()
    if "clear_pending_playback_barge_in" in globals():
        clear_pending_playback_barge_in()
    audio_release(cfg, "fogg-key")
    audio_release(cfg, "fogg-turn")
    audio_release(cfg, "fogg-wake")
    audio_release(cfg, "fogg-reply")
    audio_release(cfg, "fogg-barge")
    overlay("idle", reason="cancel")


def _run_double_tap_action(cfg, ks):
    """Execute the configured double-tap action after cancelling any brief first-tap state."""
    clear_pending_confirmation()
    if "clear_pending_playback_barge_in" in globals():
        clear_pending_playback_barge_in()
    audio_release(cfg, "fogg-key")
    audio_release(cfg, "fogg-turn")
    audio_release(cfg, "fogg-wake")
    audio_release(cfg, "fogg-reply")
    audio_release(cfg, "fogg-barge")
    act = ks["double_tap_action"]
    if act == "mute_voice":
        new_on = not voice_enabled(cfg)
        set_voice_persisted(new_on, cfg)
        _overlay_voice_status(cfg, new_on)
    elif act == "command" and ks["double_tap"]:
        overlay("idle", reason="cancel")
        spawn(expand(ks["double_tap"]))
    else:
        overlay("idle", reason="cancel")


def _defer_key_audio_hold(ks):
    """When double-tap is enabled, wait until a press can no longer become a double-tap before pausing other audio."""
    return bool(_double_tap_enabled(ks))


def _key_audio_hold_ready_locked(ks, session, now):
    """Return 'ready', 'wait', or 'cancelled' for a deferred `fogg-key` audio hold."""
    if read("recording") != session or _release_matches(read("release"), session) or read("claimed") == session:
        return "cancelled"
    mode = read("mode")
    pressed = read_ms("pressed")
    last_tap = read_ms("last_tap")
    if mode in ("started", "barge_hold") and pressed > 0:
        return "ready" if (now - pressed) >= ks["tap_ms"] else "wait"
    if last_tap > 0:
        return "ready" if (now - last_tap) >= ks["double_ms"] else "wait"
    if session.isdigit() and (now - int(session)) >= ks["tap_ms"]:
        return "ready"
    return "wait"


def _start_deferred_key_audio_hold(cfg, session, stop_event):
    """Spawn a helper thread that acquires `fogg-key` once double-tap can no longer happen."""
    import threading

    ks = keys_settings(cfg)
    if not _defer_key_audio_hold(ks):
        return None

    def _wait_and_hold():
        while not stop_event.is_set():
            with locked("lock"):
                if stop_event.is_set():
                    return
                status = _key_audio_hold_ready_locked(ks, session, now_ms())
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

    t = threading.Thread(target=_wait_and_hold, name="fogg-key-audio-defer", daemon=True)
    t.start()
    return t


def cmd_down(cfg):
    ks = keys_settings(cfg)
    _disarm_alt_menu("talk")
    defer_audio = _defer_key_audio_hold(ks)
    todo, session, carrying = None, str(now_ms()), False
    was_speaking, reply_ctx, has_confirm = False, "", False
    hold_audio_now, barge_err = (not defer_audio), ""
    with locked("lock"):
        now = now_ms()
        write("down_at", now)
        last_tap = read_ms("last_tap")
        remove("last_tap")
        cur_rec = read("recording")
        if cur_rec and read("rec_kind") == "dictate":
            _cancel_dictation_locked(now)
            remove("dictate_mode")
            cur_rec = ""
        ours = bool(cur_rec)
        with locked("busy", wait=False) as busy:
            free = busy.held
        is_double = _double_tap_enabled(ks) and last_tap > 0 and 0 <= (now - last_tap) < ks["double_ms"]
        if is_double:
            # Second tap of a double tap: drop any recording/active state and run double-tap action.
            write("mode", "ignore")
            _deactivate_locked(now, ours, free)
            todo = "double"
        elif (ours and read("mode") in ("started", "barge_hold")
              and read("latched") != cur_rec and 0 <= (now - read_ms("pressed")) < 120):
            # Duplicate down from a multi-key chord bound to two hotkeys: keep the hold intact.
            return 0
        elif _is_latched_recording_locked(cur_rec):
            # Latched by an earlier tap: submit if spoken (or silently cancel if nothing was said).
            write("mode", "ignore")
            todo = "finish_latched"
        elif ks["active_press"] == "deactivate" and _barge_hold_eligible_locked(ours, free, cfg=cfg):
            # While speaking or awaiting a follow-up/confirmation, stop voice right away
            # and open the mic at t=0ms: releasing before `tap_ms` dismisses cleanly,
            # while holding >= `tap_ms` replies immediately without clipping words.
            was_speaking = speaking_now()
            reply_ctx = _active_reply_context(cfg)
            has_confirm = load_pending_confirmation(cfg) is not None
            stage_raw = read("stage")
            if not free:
                _, _, whose = stage_raw.partition(" ")
                _request_interrupt(whose, cutoff_ms=_session_ms(session))
            else:
                remove("interrupt")
            if not free or read("speaking") or was_speaking:
                write("hush", "stop")
            remove("followup_handoff.json")
            remove("reply_handoff.json")
            remove("reply_listen")
            remove("followup")
            remove("stay")
            remove("awake")
            hold_audio_now = (not defer_audio) or audio_has_saved_state()
            try:
                if hold_audio_now:
                    audio_hold(cfg, "fogg-key")
                with _with_recording_cfg(cfg):
                    start_recording(session)
            except Problem as e:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                _deactivate_locked(now, False, free)
                write("pressed", now)
                write("mode", "deactivated")
                barge_err = str(e)
                todo = "barge_fail"
            except BaseException:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                write("mode", "ignore")
                raise
            else:
                write("pressed", now)
                write("mode", "barge_hold")
                _write_barge_reply(session, reply_ctx, has_confirm)
                todo = "barge_hold"
        elif ks["active_press"] == "deactivate" and _fogg_is_active_locked(ours, free, cfg=cfg):
            # Pressing the activation button while fogg is active deactivates fogg (toggle off).
            _deactivate_locked(now, ours, free)
            write("pressed", now)
            write("mode", "deactivated")
            todo = "deactivate"
        else:
            was_speaking = speaking_now()
            was_tour = was_speaking and speaking_kind() == "tour"
            if ((was_speaking and not was_tour) or read("followup") or read("stay")
                    or read("followup_handoff.json") or load_pending_confirmation(cfg) is not None):
                reply_ctx = _active_reply_context(cfg)
                has_confirm = load_pending_confirmation(cfg) is not None
            remove("followup_handoff.json")
            remove("reply_handoff.json")
            remove("reply_listen")
            remove("followup")
            remove("stay")
            remove("awake")
            stage, _, whose = read("stage").partition(" ")
            if not free and stage == "deciding" and whose:
                # The model has not answered yet and the key is down again:
                # the user was not finished. The decision is dropped unseen,
                # and what was said goes again with what is said now, as one.
                write("again", f"{whose} {session}")
                carrying = True
            elif not free:
                _request_interrupt(whose, cutoff_ms=_session_ms(session))
            else:
                remove("interrupt")
            if was_speaking or read("speaking"):
                write("hush", "stop")
            hold_audio_now = (not defer_audio) or audio_has_saved_state()
            try:
                if hold_audio_now:
                    audio_hold(cfg, "fogg-key")
                with _with_recording_cfg(cfg):
                    start_recording(session)
            except Problem as e:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                write("mode", "ignore")
                overlay_start()
                msg = str(e)
                if _is_stt_warmup_message(msg):
                    overlay("done", text=msg, quiet=True, hold=3200)
                else:
                    overlay("error", text=msg, hold=2600)
                return 1
            except BaseException:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                write("mode", "ignore")
                raise
            write("pressed", now)
            write("mode", "started")
            remove("barge_reply")
            todo = "started"
    if todo == "double":
        _run_double_tap_action(cfg, ks)
    elif todo == "deactivate":
        _deactivate_post(cfg)
    elif todo == "barge_fail":
        _deactivate_post(cfg)
        if barge_err:
            overlay_start()
            if _is_stt_warmup_message(barge_err):
                overlay("done", text=barge_err, quiet=True, hold=3200)
            else:
                overlay("error", text=barge_err, hold=2600)
        return 1
    elif todo == "finish_latched":
        release(cfg, latched=True)
    elif todo == "barge_hold":
        try:
            after_start(cfg, session, False, barge_hold=True, was_speaking=was_speaking,
                        reply_ctx=reply_ctx, confirm=has_confirm)
        except BaseException:
            if hold_audio_now:
                audio_release(cfg, "fogg-key")
            raise
    elif todo == "started":
        try:
            after_start(cfg, session, carrying, reply_ctx=reply_ctx, confirm=has_confirm)
        except BaseException:
            if hold_audio_now:
                audio_release(cfg, "fogg-key")
            raise
    return 0


def cmd_up(cfg):
    ks = keys_settings(cfg)
    dismissed = False
    with locked("lock"):
        now = now_ms()
        write("up_at", now)
        if read("rec_kind") == "dictate":
            return 0
        mode = read("mode")
        remove("mode")
        remove("barge_reply")
        if mode == "deactivated":
            if now - read_ms("pressed") < ks["tap_ms"]:
                write("last_tap", now)  # allow a quick second tap to trigger double-tap
            return 0
        if mode == "barge_hold":
            if now - read_ms("pressed") < ks["tap_ms"]:
                # Quick tap while speaking/waiting: cancel the silent recording and dismiss.
                ours = bool(read("recording"))
                with locked("busy", wait=False) as busy:
                    free = busy.held
                _deactivate_locked(now, ours, free)
                write("last_tap", now)
                dismissed = True
            # Held >= tap_ms before the worker promoted: fall through to submit the reply.
        elif mode != "started":
            return 0
        elif now - read_ms("pressed") < ks["tap_ms"]:
            cur_rec = read("recording")
            if cur_rec:
                write("latched", cur_rec)
                _signal_worker(cur_rec)
            write("last_tap", now)  # a tap: keep listening until the next one
            return 0
    if dismissed:
        _deactivate_post(cfg)
        return 0
    release(cfg)
    return 0


def cmd_toggle(cfg):
    ks = keys_settings(cfg)
    defer_audio = _defer_key_audio_hold(ks)
    todo, session, carrying = None, str(now_ms()), False
    reply_ctx, has_confirm = "", False
    hold_audio_now = not defer_audio
    with locked("lock"):
        now = now_ms()
        write("down_at", now)
        write("up_at", now)
        last_tap = read_ms("last_tap")
        remove("last_tap")
        cur_rec = read("recording")
        if cur_rec and read("rec_kind") == "dictate":
            _cancel_dictation_locked(now)
            remove("dictate_mode")
            cur_rec = ""
        ours = bool(cur_rec)
        with locked("busy", wait=False) as busy:
            free = busy.held
        is_double = _double_tap_enabled(ks) and last_tap > 0 and 0 <= (now - last_tap) < ks["double_ms"]
        if is_double:
            _deactivate_locked(now, ours, free)
            todo = "double"
        elif _is_latched_recording_locked(cur_rec):
            todo = "finish_latched"
        elif ks["active_press"] == "deactivate" and _fogg_is_active_locked(ours, free, cfg=cfg):
            _deactivate_locked(now, ours, free)
            write("last_tap", now)
            todo = "deactivate"
        else:
            if ((speaking_now() and speaking_kind() != "tour") or read("followup") or read("stay")
                    or read("followup_handoff.json") or load_pending_confirmation(cfg) is not None):
                reply_ctx = _active_reply_context(cfg)
                has_confirm = load_pending_confirmation(cfg) is not None
            remove("followup_handoff.json")
            remove("reply_handoff.json")
            remove("reply_listen")
            remove("followup")
            remove("stay")
            remove("awake")
            stage, _, whose = read("stage").partition(" ")
            if not free and stage == "deciding" and whose:
                write("again", f"{whose} {session}")
                carrying = True
            elif not free:
                _request_interrupt(whose, cutoff_ms=_session_ms(session))
            else:
                remove("interrupt")
            if not free or read("speaking"):
                write("hush", "stop")
            hold_audio_now = (not defer_audio) or audio_has_saved_state()
            try:
                if hold_audio_now:
                    audio_hold(cfg, "fogg-key")
                with _with_recording_cfg(cfg):
                    start_recording(session)
            except Problem as e:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                overlay_start()
                overlay("error", text=str(e), hold=2600)
                return 1
            except BaseException:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                raise
            write("latched", session)
            write("last_tap", now)
            remove("barge_reply")
            todo = "started"
    if todo == "double":
        _run_double_tap_action(cfg, ks)
    elif todo == "deactivate":
        _deactivate_post(cfg)
    elif todo == "finish_latched":
        release(cfg, latched=True)
    elif todo == "started":
        try:
            after_start(cfg, session, carrying, reply_ctx=reply_ctx, confirm=has_confirm)
        except BaseException:
            if hold_audio_now:
                audio_release(cfg, "fogg-key")
            raise
    return 0


def cmd_cancel(cfg):
    if read("rec_kind") == "dictate" and read("recording"):
        fn = globals().get("cmd_dictate_cancel")
        if callable(fn):
            return fn(cfg)
    with locked("lock"):
        now = now_ms()
        ours = bool(read("recording"))
        remove("mode")
        remove("last_tap")
        remove("dictate_mode")
        with locked("busy", wait=False) as busy:
            free = busy.held
        _deactivate_locked(now, ours, free, abort=True)
    if os.path.exists(os.path.join(RUN, "setup_wizard.json")):
        try:
            if "_fogg_ensure_all_parts" in globals():
                _fogg_ensure_all_parts()
            ipc = setup_wizard_ipc()
            st = ipc.read_state() if ipc.is_alive() else None
            if isinstance(st, dict) and st.get("mode") == "orb_tour":
                ipc.append_command("close", "", source="cancel")
        except Exception:
            pass
    _deactivate_post(cfg)
    return 0


def _ensure_worker_full_runtime(cfg):
    """Synchronously load remaining cold modules and full routes config on the worker's main thread."""
    ensure = globals().get("_fogg_ensure_all_parts")
    if callable(ensure):
        ensure()
    if isinstance(cfg, dict) and (cfg.get("_routes_loaded") is False or ("route" not in cfg and cfg.get("_path"))):
        try:
            cfg = load_config(include_routes=True)
        except Problem:
            pass
    return cfg


def cmd_worker(cfg, session):
    """Runs beside one recording, from the moment the key goes down. It opens
    the mic immediately, finishes loading cold modules & routes synchronously on
    the main thread while recording, warms the model asynchronously after a short
    speech delay (or non-fast-path partial), then waits via SIGUSR1 for release,
    recorder timeout, or cancellation."""
    import inspect
    import signal
    import threading

    deferred_brain = None
    live = None
    shared_spark = Spark()
    stop_audio_defer = threading.Event()
    audio_defer_thread = None
    wake_event = threading.Event()
    prev_usr1 = None
    installed_usr1 = False
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGUSR1"):
        try:
            prev_usr1 = signal.signal(signal.SIGUSR1, lambda *_a: wake_event.set())
            installed_usr1 = True
        except (OSError, ValueError):
            pass
    if session:
        _ACTIVE_WORKER_WAKE[session] = wake_event

    write("worker", f"{os.getpid()} {session}")
    try:
        if read("recording") != session:
            return 0
        wizard_active = os.path.exists(os.path.join(RUN, "setup_wizard.json"))
        if wizard_active:
            cfg = _ensure_worker_full_runtime(cfg)
        ks = keys_settings(cfg)
        barge_pending = read("mode") == "barge_hold"
        barge_reply, barge_confirm = _read_barge_reply(session) if barge_pending else ("", False)
        ep_val, ep_streaming, ep_loaded = _read_fresh_cmd_ep(session, max_age_s=10.0)
        want_partials = subtitles_enabled(cfg) and cfg.get("overlay", {}).get("show_heard", True)
        live_kw = {
            "emit_partials": want_partials,
            "defer_emit": barge_pending,
            "emit_levels": True,
        }
        try:
            sig_params = inspect.signature(LiveSubtitles.__init__).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            for opt_k, opt_v in (
                ("spark", shared_spark),
                ("endpoint", ep_val),
                ("streaming", ep_streaming),
                ("loaded", ep_loaded),
            ):
                if opt_v is not None and (has_varkw or opt_k in sig_params):
                    live_kw[opt_k] = opt_v
        except (TypeError, ValueError):
            pass
        live = LiveSubtitles(cfg, session, **live_kw)
        if not live.start():
            live = None
            mh = mic_health()
            err_txt = mh["detail"] if mh["state"] in ("muted", "missing") else "Could not open microphone"
            _emit_overlay("error", spark=shared_spark, text=err_txt, hold=2600)
            return 1
        # Defer MPRIS audio hold until after `parec` is already capturing audio.
        audio_defer_thread = _start_deferred_key_audio_hold(cfg, session, stop_audio_defer)
        if not wizard_active:
            cfg = _ensure_worker_full_runtime(cfg)
            live.cfg = cfg
        if voice_enabled(cfg):
            tts_url = voice_settings(cfg).get("url") or ""
            if tts_url and not (IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and tts_url == DEFAULT_HTTP_VOICE_URL):
                prewarm_endpoint_now(tts_url)
        routes = routes_of(cfg)
        deferred_brain = _DeferredBrain()
        started = time.monotonic()
        latched_ui_sent = False
        gather_sent = False
        grace_s = ks["latch_grace_s"]
        gather_s = ks["latch_gather_s"]
        last_partial_seen = ""
        partial_fp_hit = False
        partial_stable_since = None
        partial_prefetch_sent = ""
        fp_seen_text = ""
        fp_seen_at = None
        fp_wait_s = 0.0
        fp_gather_sent = False
        while read("recording") == session and time.monotonic() - started < 3600:
            raw_last = getattr(live, "last_text", "") if live is not None else ""
            partial_now = raw_last.strip() if isinstance(raw_last, str) else ""
            if partial_now != last_partial_seen:
                last_partial_seen = partial_now
                partial_stable_since = time.monotonic() if partial_now else None
                partial_fp_hit = bool(partial_now and is_safe_partial_fast_path(cfg, routes, partial_now))
            elif (
                partial_now
                and partial_stable_since is not None
                and partial_now != partial_prefetch_sent
                and (time.monotonic() - partial_stable_since) >= 0.20
            ):
                dangling_fn = globals().get("_partial_has_dangling_tail")
                if not (callable(dangling_fn) and dangling_fn(partial_now)):
                    partial_prefetch_sent = partial_now
                    # Strictly on-device local hardware probes only (no external network lookups before submission).
                    prefetch_fn = globals().get("maybe_speculative_prefetch")
                    if callable(prefetch_fn):
                        try:
                            prefetch_fn(cfg, routes, partial_now, session_id=session)
                        except Exception:
                            pass
            if not deferred_brain.started:
                if (partial_now and not partial_fp_hit) or (
                    not partial_now and (time.monotonic() - started) >= 0.25
                ):
                    deferred_brain.start(lambda _c=cfg, _r=routes: ready_brain(_c, _r))
            if barge_pending:
                st_barge = _maybe_promote_barge_hold(cfg, session, ks, reply_ctx=barge_reply,
                                                     confirm=barge_confirm, spark=shared_spark)
                if st_barge == "promoted":
                    barge_pending = False
                    if live is not None:
                        live.enable_partials()
                elif st_barge == "done":
                    barge_pending = False
            is_latched_now = (not barge_pending) and read("latched") == session
            if not latched_ui_sent and is_latched_now:
                lt = read_ms("last_tap")
                dt_ready = (not _double_tap_enabled(ks)) or lt <= 0 or (now_ms() - lt) >= ks["double_ms"]
                if dt_ready or (live is not None and live.last_text):
                    latched_ui_sent = True
                    _emit_overlay("latched", spark=shared_spark, latched=True)
            auto_send_pause = False
            if (latched_ui_sent and is_latched_now and gather_s > 0
                    and live is not None and callable(getattr(live, "silence_seconds", None))):
                spoken_text = bool(partial_now)
                has_speech_fn = getattr(live, "has_speech", None)
                had_speech = bool(has_speech_fn()) if callable(has_speech_fn) else spoken_text
                silent_s = live.silence_seconds() if (spoken_text and had_speech) else 0.0
                now_t = time.monotonic()
                if spoken_text and had_speech and partial_fp_hit and silent_s >= 0.20:
                    if fp_seen_text != partial_now or fp_seen_at is None:
                        fp_seen_text = partial_now
                        fp_seen_at = now_t
                        fp_wait_s = max(0.20, 0.80 - silent_s)
                        fp_gather_sent = False
                    elapsed_fp = now_t - fp_seen_at
                    if elapsed_fp >= fp_wait_s or silent_s >= (grace_s + gather_s):
                        auto_send_pause = True
                    elif not fp_gather_sent:
                        rem_ms = max(100, int(round((fp_wait_s - elapsed_fp) * 1000)))
                        _emit_overlay(
                            "latched",
                            spark=shared_spark,
                            latched=True,
                            gather_ms=rem_ms,
                            gather_total_ms=max(rem_ms, int(round(fp_wait_s * 1000))),
                        )
                        gather_sent = True
                        fp_gather_sent = True
                else:
                    fp_seen_text = ""
                    fp_seen_at = None
                    fp_wait_s = 0.0
                    fp_gather_sent = False
                    unfinished_fn = globals().get("unfinished")
                    eff_gather_s = (
                        gather_s + 0.6
                        if (spoken_text and callable(unfinished_fn) and unfinished_fn(partial_now))
                        else gather_s
                    )
                    if spoken_text and had_speech and silent_s >= grace_s:
                        if silent_s >= (grace_s + eff_gather_s):
                            auto_send_pause = True
                        elif not gather_sent:
                            rem_ms = max(100, int(round((grace_s + eff_gather_s - silent_s) * 1000)))
                            _emit_overlay(
                                "latched",
                                spark=shared_spark,
                                latched=True,
                                gather_ms=rem_ms,
                                gather_total_ms=int(round(eff_gather_s * 1000)),
                            )
                            gather_sent = True
                    elif gather_sent:
                        _emit_overlay("latched", spark=shared_spark, latched=True, gather_ms=0)
                        gather_sent = False
            alive_fn = getattr(live, "alive", None)
            stopped_itself = (live is not None and callable(alive_fn) and not alive_fn()) or (time.monotonic() - started) >= 300
            rel_val = read("release")
            rel_matched = _release_matches(rel_val, session)
            if rel_matched or stopped_itself or auto_send_pause:
                from_latch = auto_send_pause or (rel_val == f"{session} latch") or (read("latched") == session)
                tap_send = bool(from_latch and rel_matched and not auto_send_pause)
                # Signal audio-defer thread without blocking finalize; we sync after
                # `live.finalize()` (before `audio_release("fogg-key")` / `audio_has_paused_mpris()`).
                stop_audio_defer.set()
                write("claimed", session)
                preheard = ""
                stream_confirmed_empty = False
                finalize_ms = None
                if live is not None:
                    draft_preview = (live.last_text or "").strip() if cfg.get("overlay", {}).get("show_heard", True) else ""
                    if not partial_fp_hit and (draft_preview or not (from_latch and ks["active_press"] == "deactivate")):
                        think_kw = {"text": draft_preview or None}
                        if tap_send:
                            think_kw["tap_send"] = True
                        _emit_overlay("thinking", spark=shared_spark, **think_kw)
                    t_fin = time.monotonic()
                    preheard = live.finalize()
                    finalize_ms = int((time.monotonic() - t_fin) * 1000)
                    draft = preheard
                    stream_confirmed_empty = bool(not preheard and getattr(live, "final_ok", False))
                    live = None
                else:
                    draft = ""
                if audio_defer_thread is not None:
                    if audio_defer_thread.is_alive():
                        audio_defer_thread.join(timeout=0.5)
                    audio_defer_thread = None
                finish(
                    cfg, deferred_brain if deferred_brain.started else None, session,
                    draft=draft, preheard=preheard,
                    from_latch=from_latch,
                    stream_confirmed_empty=stream_confirmed_empty,
                    finalize_ms=finalize_ms,
                    spark=shared_spark,
                )
                break
            wake_event.wait(0.015)
            wake_event.clear()
    except Exception as e:
        try:
            shared_spark.close()
            cfg = _ensure_worker_full_runtime(cfg)
            recover = globals().get("_recover_from_crash")
            if callable(recover):
                recover(cfg, e, by_voice=False)
            else:
                overlay("error", text=f"Fogg error: {e}", hold=2600)
        except Exception:
            pass
    finally:
        if session:
            _ACTIVE_WORKER_WAKE.pop(session, None)
        if installed_usr1:
            try:
                signal.signal(signal.SIGUSR1, prev_usr1)
            except (OSError, ValueError):
                pass
        stop_audio_defer.set()
        if audio_defer_thread is not None:
            if audio_defer_thread.is_alive():
                audio_defer_thread.join(timeout=0.5)
            audio_defer_thread = None
        if live:
            live.stop()
        if deferred_brain is not None:
            deferred_brain.close(wait=False)
        shared_spark.close()
        if read("worker").endswith(" " + session):
            remove("worker")
        if _release_matches(read("release"), session):
            remove("release")
        if read("claimed") == session:
            remove("claimed")
        if read("latched") == session:
            remove("latched")
        _clear_cmd_ep(session)
        if read("recording") == session:
            remove("recording")
            audio_release(cfg, "fogg-key")
        elif not read("recording"):
            audio_release(cfg, "fogg-key")
    return 0
