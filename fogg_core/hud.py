# ------------------------------------------------------------------ hud --
# Click-through Wayland HUD overlay (`WlrLayer.Overlay`, namespace `fogg-hud`)
# for pinning game maps, pins, routes, checklists, and live telemetry over
# fullscreen games (Steam/Proton) and desktop apps without stealing focus.

_HUD_POSITIONS = {
    "top-right": "top-right",
    "tr": "top-right",
    "ne": "top-right",
    "upper-right": "top-right",
    "top right": "top-right",
    "upper right": "top-right",
    "right-top": "top-right",
    "top-left": "top-left",
    "tl": "top-left",
    "nw": "top-left",
    "upper-left": "top-left",
    "top left": "top-left",
    "upper left": "top-left",
    "left-top": "top-left",
    "bottom-right": "bottom-right",
    "br": "bottom-right",
    "se": "bottom-right",
    "lower-right": "bottom-right",
    "bottom right": "bottom-right",
    "lower right": "bottom-right",
    "right-bottom": "bottom-right",
    "bottom-left": "bottom-left",
    "bl": "bottom-left",
    "sw": "bottom-left",
    "lower-left": "bottom-left",
    "bottom left": "bottom-left",
    "lower left": "bottom-left",
    "left-bottom": "bottom-left",
    "top-center": "top-center",
    "tc": "top-center",
    "top": "top-center",
    "north": "top-center",
    "top center": "top-center",
    "bottom-center": "bottom-center",
    "bc": "bottom-center",
    "bottom": "bottom-center",
    "south": "bottom-center",
    "bottom center": "bottom-center",
    "center": "center",
    "centre": "center",
    "middle": "center",
    "mid": "center",
}

_HUD_COLORS = {
    "cyan": "#2fd5ff",
    "blue": "#4aa8ff",
    "amber": "#ffb347",
    "gold": "#ffb347",
    "yellow": "#ffd166",
    "orange": "#ff8c42",
    "red": "#ff5c72",
    "crimson": "#ff5c72",
    "green": "#4ade80",
    "emerald": "#4ade80",
    "violet": "#8b7bff",
    "purple": "#8b7bff",
    "pink": "#ff4d9d",
    "magenta": "#ff4d9d",
    "white": "#f3f5fa",
}

_HUD_PIN_KINDS = ("pin", "target", "player")
_HUD_MAX_PINS = 128
_HUD_MAX_PATHS = 32
_HUD_MAX_PATH_POINTS = 256
_HUD_MAX_ITEMS = 16


def hud_enabled(cfg):
    return _cfg_enabled(cfg, "hud", True)


def hud_state_path():
    return os.path.join(RUN, "hud.json")


def hud_cache_dir():
    d = os.path.join(STATE_DIR, "hud")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _hud_default_state():
    return {
        "visible": False,
        "title": "",
        "subtitle": "",
        "position": "top-right",
        "margin": 24,
        "width": 360,
        "height": 0,
        "opacity": 0.85,
        "image": "",
        "rev": 0,
        "zoom": 1.0,
        "focus_x": 0.5,
        "focus_y": 0.5,
        "pins": [],
        "paths": [],
        "text": "",
        "items": [],
        "monitor": "",
    }


def _hud_has_content(st):
    if not isinstance(st, dict):
        return False
    return bool(
        st.get("image")
        or st.get("text")
        or st.get("title")
        or st.get("subtitle")
        or st.get("items")
        or st.get("pins")
        or st.get("paths")
    )


def _hud_slug(text, fallback="item"):
    import re
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return (s or fallback)[:48]


def _hud_clamp_float(val, lo, hi, label):
    try:
        v = float(val)
    except (TypeError, ValueError) as e:
        raise Problem(f"Invalid number for HUD {label}: {val!r}") from e
    if v != v:  # NaN
        raise Problem(f"Invalid number for HUD {label}: {val!r}")
    return max(lo, min(hi, v))


def _hud_clamp_int(val, lo, hi, label):
    return int(round(_hud_clamp_float(val, lo, hi, label)))


def _hud_norm_position(raw, default="top-right"):
    s = " ".join(str(raw or "").strip().lower().replace("_", "-").split())
    if not s:
        return default
    if s in _HUD_POSITIONS:
        return _HUD_POSITIONS[s]
    s_dash = s.replace(" ", "-")
    if s_dash in _HUD_POSITIONS:
        return _HUD_POSITIONS[s_dash]
    raise Problem(
        f"Invalid HUD position {raw!r}. Use top-right, top-left, bottom-right, "
        "bottom-left, top-center, bottom-center, or center."
    )


def _hud_parse_opacity(raw):
    s = str(raw).strip() if isinstance(raw, str) else raw
    pct = False
    if isinstance(s, str):
        if s.endswith("%"):
            pct = True
            s = s[:-1].strip()
    v = _hud_clamp_float(s, 0.0, 100.0, "opacity")
    if pct or v > 1.0:
        v = v / 100.0
    return round(max(0.05, min(1.0, v)), 3)


def _hud_parse_zoom(raw):
    s = str(raw).strip().rstrip("xX×") if isinstance(raw, str) else raw
    return round(_hud_clamp_float(s, 1.0, 6.0, "zoom"), 3)


def _hud_parse_focus(raw):
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        fx = _hud_clamp_float(raw[0], 0.0, 1.0, "focus_x")
        fy = _hud_clamp_float(raw[1], 0.0, 1.0, "focus_y")
        return round(fx, 4), round(fy, 4)
    if isinstance(raw, dict) and "x" in raw and "y" in raw:
        fx = _hud_clamp_float(raw["x"], 0.0, 1.0, "focus_x")
        fy = _hud_clamp_float(raw["y"], 0.0, 1.0, "focus_y")
        return round(fx, 4), round(fy, 4)
    s = str(raw or "").strip()
    sep = "," if "," in s else " "
    parts = [p.strip() for p in s.split(sep) if p.strip()]
    if len(parts) != 2:
        raise Problem(f"Invalid HUD focus {raw!r}. Expected 'x,y' in 0..1 (e.g. 0.50,0.48).")
    return (
        round(_hud_clamp_float(parts[0], 0.0, 1.0, "focus_x"), 4),
        round(_hud_clamp_float(parts[1], 0.0, 1.0, "focus_y"), 4),
    )


def _hud_norm_color(raw):
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    if s in _HUD_COLORS:
        return _HUD_COLORS[s]
    if re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})", s):
        return s
    return ""


def _hud_norm_image_path(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith(("http://", "https://", "data:", "ftp://")):
        raise Problem(
            "HUD image must be a local file path (download it first, e.g. into ~/.local/state/fogg/hud/)."
        )
    if low.startswith("file://"):
        import urllib.parse
        s = urllib.parse.unquote(s[7:])
    path = os.path.abspath(os.path.expanduser(s))
    if not os.path.isfile(path):
        raise Problem(f"HUD image file not found: {path}")
    return path


def _hud_parse_pin_spec(raw, idx=0):
    """Parse either a dict or shorthand 'X,Y[:LABEL[:COLOR[:KIND[:YAW]]]]'."""
    import json
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{"):
            try:
                raw = json.loads(s)
            except Exception as e:
                raise Problem(f"Invalid JSON pin spec: {e}") from e
        else:
            parts = s.split(":")
            coords = [p.strip() for p in parts[0].split(",")]
            if len(coords) != 2:
                raise Problem(f"Invalid pin spec {raw!r}. Expected 'x,y[:label[:color[:kind[:yaw]]]]'.")
            d = {"x": coords[0], "y": coords[1]}
            if len(parts) > 1 and parts[1].strip():
                d["label"] = parts[1].strip()
            if len(parts) > 2 and parts[2].strip():
                d["color"] = parts[2].strip()
            if len(parts) > 3 and parts[3].strip():
                d["kind"] = parts[3].strip()
            if len(parts) > 4 and parts[4].strip():
                d["yaw"] = parts[4].strip()
            raw = d
    if not isinstance(raw, dict):
        raise Problem(f"Invalid HUD pin: {raw!r}")
    x = round(_hud_clamp_float(raw.get("x"), 0.0, 1.0, "pin x"), 4)
    y = round(_hud_clamp_float(raw.get("y"), 0.0, 1.0, "pin y"), 4)
    label = str(raw.get("label") or "").strip()[:64]
    kind = str(raw.get("kind") or "pin").strip().lower()
    if kind not in _HUD_PIN_KINDS:
        kind = "pin"
    yaw = round(_hud_clamp_float(raw.get("yaw", 0.0), -36000.0, 36000.0, "pin yaw") % 360.0, 2)
    pulse = bool(raw.get("pulse", kind == "player"))
    color = _hud_norm_color(raw.get("color"))
    pid = str(raw.get("id") or "").strip()[:48] or _hud_slug(label, f"pin-{idx + 1}")
    out = {
        "id": pid,
        "x": x,
        "y": y,
        "label": label,
        "color": color,
        "kind": kind,
        "yaw": yaw,
        "pulse": pulse,
    }
    return out


def _hud_parse_path_spec(raw, idx=0):
    """Parse either a dict or shorthand 'x1,y1;x2,y2;...[:COLOR[:dashed]]'."""
    import json
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{"):
            try:
                raw = json.loads(s)
            except Exception as e:
                raise Problem(f"Invalid JSON path spec: {e}") from e
        else:
            parts = s.split(":")
            pts = []
            for tok in parts[0].split(";"):
                tok = tok.strip()
                if not tok:
                    continue
                xy = [p.strip() for p in tok.split(",")]
                if len(xy) != 2:
                    raise Problem(f"Invalid path point {tok!r} in {raw!r}.")
                pts.append([xy[0], xy[1]])
            d = {"points": pts}
            if len(parts) > 1 and parts[1].strip():
                d["color"] = parts[1].strip()
            if len(parts) > 2 and parts[2].strip().lower() in ("dashed", "dash", "true", "1"):
                d["dashed"] = True
            raw = d
    if not isinstance(raw, dict):
        raise Problem(f"Invalid HUD path: {raw!r}")
    raw_pts = raw.get("points")
    if not isinstance(raw_pts, list) or len(raw_pts) < 2:
        raise Problem("HUD path requires at least 2 [x, y] points.")
    pts = []
    for pt in raw_pts[:_HUD_MAX_PATH_POINTS]:
        if isinstance(pt, dict) and "x" in pt and "y" in pt:
            px, py = pt["x"], pt["y"]
        elif isinstance(pt, (list, tuple)) and len(pt) == 2:
            px, py = pt[0], pt[1]
        else:
            raise Problem(f"Invalid HUD path point: {pt!r}")
        pts.append([
            round(_hud_clamp_float(px, 0.0, 1.0, "path x"), 4),
            round(_hud_clamp_float(py, 0.0, 1.0, "path y"), 4),
        ])
    pid = str(raw.get("id") or "").strip()[:48] or f"path-{idx + 1}"
    color = _hud_norm_color(raw.get("color"))
    dashed = bool(raw.get("dashed", False))
    width = round(_hud_clamp_float(raw.get("width", 2.2), 1.0, 8.0, "path width"), 2)
    return {
        "id": pid,
        "color": color,
        "dashed": dashed,
        "width": width,
        "points": pts,
    }


def _hud_parse_item_spec(raw, idx=0):
    if isinstance(raw, str):
        s = raw.strip()
        done = False
        if s.startswith(("[x] ", "[X] ", "✓ ", "✔ ")):
            done = True
            s = s[3:].strip() if s[0] == "[" else s[1:].strip()
        elif s.startswith(("[ ] ", "☐ ")):
            done = False
            s = s[3:].strip() if s[0] == "[" else s[1:].strip()
        raw = {"text": s, "done": done}
    if not isinstance(raw, dict):
        raise Problem(f"Invalid HUD checklist item: {raw!r}")
    text = str(raw.get("text") or "").strip()[:160]
    if not text:
        raise Problem("HUD checklist item text cannot be empty.")
    iid = str(raw.get("id") or "").strip()[:48] or _hud_slug(text, f"item-{idx + 1}")
    return {"id": iid, "text": text, "done": bool(raw.get("done", False))}


def _hud_normalize_state(raw, *, base=None, bump_rev=False):
    st = dict(base) if isinstance(base, dict) else _hud_default_state()
    if not isinstance(raw, dict):
        return st
    prev_image = str(st.get("image") or "")

    if "visible" in raw and raw["visible"] is not None:
        st["visible"] = bool(raw["visible"])
    if "title" in raw and raw["title"] is not None:
        st["title"] = str(raw["title"]).strip()[:80]
    if "subtitle" in raw and raw["subtitle"] is not None:
        st["subtitle"] = str(raw["subtitle"]).strip()[:64]
    if "position" in raw and raw["position"] is not None:
        st["position"] = _hud_norm_position(raw["position"])
    if "margin" in raw and raw["margin"] is not None:
        st["margin"] = _hud_clamp_int(raw["margin"], 0, 200, "margin")
    if "width" in raw and raw["width"] is not None:
        st["width"] = _hud_clamp_int(raw["width"], 160, 1400, "width")
    if "height" in raw and raw["height"] is not None:
        st["height"] = _hud_clamp_int(raw["height"], 0, 1000, "height")
    if "opacity" in raw and raw["opacity"] is not None:
        st["opacity"] = _hud_parse_opacity(raw["opacity"])
    if "monitor" in raw and raw["monitor"] is not None:
        st["monitor"] = str(raw["monitor"]).strip()[:64]
    if "text" in raw and raw["text"] is not None:
        st["text"] = str(raw["text"]).strip()[:1200]
    if "zoom" in raw and raw["zoom"] is not None:
        st["zoom"] = _hud_parse_zoom(raw["zoom"])
    if "focus" in raw and raw["focus"] is not None:
        st["focus_x"], st["focus_y"] = _hud_parse_focus(raw["focus"])
    if "focus_x" in raw and raw["focus_x"] is not None:
        st["focus_x"] = round(_hud_clamp_float(raw["focus_x"], 0.0, 1.0, "focus_x"), 4)
    if "focus_y" in raw and raw["focus_y"] is not None:
        st["focus_y"] = round(_hud_clamp_float(raw["focus_y"], 0.0, 1.0, "focus_y"), 4)
    if "image" in raw and raw["image"] is not None:
        new_img = _hud_norm_image_path(raw["image"])
        st["image"] = new_img
        if new_img and (new_img != prev_image or bump_rev):
            st["rev"] = int(st.get("rev") or 0) + 1
    elif bump_rev and st.get("image"):
        st["rev"] = int(st.get("rev") or 0) + 1
    if "rev" in raw and raw["rev"] is not None:
        st["rev"] = max(int(st.get("rev") or 0), _hud_clamp_int(raw["rev"], 0, 10**9, "rev"))
    if "pins" in raw and raw["pins"] is not None:
        if not isinstance(raw["pins"], list):
            raise Problem("HUD pins must be a list.")
        st["pins"] = [_hud_parse_pin_spec(p, i) for i, p in enumerate(raw["pins"][:_HUD_MAX_PINS])]
    if "paths" in raw and raw["paths"] is not None:
        if not isinstance(raw["paths"], list):
            raise Problem("HUD paths must be a list.")
        st["paths"] = [_hud_parse_path_spec(p, i) for i, p in enumerate(raw["paths"][:_HUD_MAX_PATHS])]
    if "items" in raw and raw["items"] is not None:
        if not isinstance(raw["items"], list):
            raise Problem("HUD items must be a list.")
        st["items"] = [_hud_parse_item_spec(it, i) for i, it in enumerate(raw["items"][:_HUD_MAX_ITEMS])]
    return st


def hud_load():
    data = _read_json(hud_state_path(), default=None)
    if not isinstance(data, dict):
        return _hud_default_state()
    base = _hud_default_state()
    for k in base:
        if k in data:
            base[k] = data[k]
    return base


def hud_save(st):
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    _write_json_atomic(hud_state_path(), st, indent=2)


def hud_push(payload, *, ensure_overlay=True, wait=True):
    msg = {"state": "hud", **payload}
    if overlay_send(msg, wait=wait):
        return True
    if ensure_overlay:
        overlay_start()
        return overlay_send(msg, wait=wait)
    return False


def hud_emit_state(st, *, action="set", ensure_overlay=True, wait=True):
    return hud_push({"action": action, **st}, ensure_overlay=ensure_overlay, wait=wait)


def hud_show(spec=None, *, merge=False, ensure_overlay=True, bump_rev=False):
    with locked("hud"):
        cur = hud_load()
        base = cur if merge else _hud_default_state()
        if not merge:
            # Preserve monotonic revision counter across replacements so Qt reloads rewritten paths.
            base["rev"] = int(cur.get("rev") or 0)
        st = _hud_normalize_state(spec or {}, base=base, bump_rev=bump_rev)
        if spec is None or "visible" not in (spec or {}):
            st["visible"] = _hud_has_content(st)
        hud_save(st)
    hud_emit_state(st, action="set", ensure_overlay=ensure_overlay)
    return st


def hud_hide(*, ensure_overlay=False):
    with locked("hud"):
        st = hud_load()
        st["visible"] = False
        hud_save(st)
    hud_push({"action": "hide"}, ensure_overlay=ensure_overlay)
    return st


def hud_toggle(*, ensure_overlay=True):
    with locked("hud"):
        st = hud_load()
        if st.get("visible"):
            st["visible"] = False
            hud_save(st)
            action = "hide"
        else:
            if not _hud_has_content(st):
                raise Problem("No HUD content is loaded yet.")
            st["visible"] = True
            hud_save(st)
            action = "set"
    if action == "hide":
        hud_push({"action": "hide"}, ensure_overlay=False)
    else:
        hud_emit_state(st, action="set", ensure_overlay=ensure_overlay)
    return st


def hud_clear(*, ensure_overlay=False):
    with locked("hud"):
        cur = hud_load()
        st = _hud_default_state()
        st["rev"] = int(cur.get("rev") or 0)
        hud_save(st)
    hud_push({"action": "clear"}, ensure_overlay=ensure_overlay)
    return st


def hud_pin_upsert(pin_spec, *, focus=False, zoom=None, ensure_overlay=True):
    with locked("hud"):
        st = hud_load()
        pins = list(st.get("pins") or [])
        pin = _hud_parse_pin_spec(pin_spec, idx=len(pins))
        replaced = False
        for i, existing in enumerate(pins):
            if existing.get("id") == pin["id"]:
                pins[i] = pin
                replaced = True
                break
        if not replaced:
            if len(pins) >= _HUD_MAX_PINS:
                raise Problem(f"HUD pin limit reached ({_HUD_MAX_PINS}).")
            pins.append(pin)
        st["pins"] = pins
        patch = {"pins": pins}
        if focus:
            st["focus_x"], st["focus_y"] = pin["x"], pin["y"]
            patch["focus_x"], patch["focus_y"] = pin["x"], pin["y"]
            if zoom is not None:
                st["zoom"] = _hud_parse_zoom(zoom)
                patch["zoom"] = st["zoom"]
            elif float(st.get("zoom") or 1.0) < 1.5:
                st["zoom"] = 2.0
                patch["zoom"] = 2.0
        elif zoom is not None:
            st["zoom"] = _hud_parse_zoom(zoom)
            patch["zoom"] = st["zoom"]
        was_visible = bool(st.get("visible"))
        st["visible"] = True
        hud_save(st)
    if was_visible:
        hud_push({"action": "patch", **patch}, ensure_overlay=ensure_overlay)
    else:
        hud_emit_state(st, action="set", ensure_overlay=ensure_overlay)
    return st, pin


def _hud_match_index(entries, target, *, text_key="label"):
    q = str(target or "").strip().lower()
    if not q:
        return -1
    if q.startswith("#") and q[1:].isdigit():
        idx = int(q[1:]) - 1
        return idx if 0 <= idx < len(entries) else -1
    if q.isdigit():
        idx = int(q) - 1
        return idx if 0 <= idx < len(entries) else -1
    for i, item in enumerate(entries):
        if str(item.get("id") or "").lower() == q:
            return i
    for i, item in enumerate(entries):
        if str(item.get(text_key) or "").lower() == q:
            return i
    for i, item in enumerate(entries):
        if q in str(item.get(text_key) or "").lower() or q in str(item.get("id") or "").lower():
            return i
    return -1


def hud_pin_remove(target, *, ensure_overlay=False):
    q = str(target or "").strip().lower()
    if not q:
        raise Problem("Specify a pin id, label, or 'all'.")
    with locked("hud"):
        st = hud_load()
        pins = list(st.get("pins") or [])
        if q in ("all", "*"):
            removed = len(pins)
            pins = []
        else:
            idx = _hud_match_index(pins, target, text_key="label")
            if idx < 0:
                raise Problem(f"No HUD pin matching {target!r}.")
            pins.pop(idx)
            removed = 1
        st["pins"] = pins
        hud_save(st)
    if st.get("visible"):
        hud_push({"action": "patch", "pins": pins}, ensure_overlay=ensure_overlay)
    return st, removed


def hud_path_upsert(path_spec, *, ensure_overlay=True):
    with locked("hud"):
        st = hud_load()
        paths = list(st.get("paths") or [])
        path_obj = _hud_parse_path_spec(path_spec, idx=len(paths))
        replaced = False
        for i, existing in enumerate(paths):
            if existing.get("id") == path_obj["id"]:
                paths[i] = path_obj
                replaced = True
                break
        if not replaced:
            if len(paths) >= _HUD_MAX_PATHS:
                raise Problem(f"HUD path limit reached ({_HUD_MAX_PATHS}).")
            paths.append(path_obj)
        st["paths"] = paths
        was_visible = bool(st.get("visible"))
        st["visible"] = True
        hud_save(st)
    if was_visible:
        hud_push({"action": "patch", "paths": paths}, ensure_overlay=ensure_overlay)
    else:
        hud_emit_state(st, action="set", ensure_overlay=ensure_overlay)
    return st, path_obj


def hud_paths_clear(*, ensure_overlay=False):
    with locked("hud"):
        st = hud_load()
        st["paths"] = []
        hud_save(st)
    if st.get("visible"):
        hud_push({"action": "patch", "paths": []}, ensure_overlay=ensure_overlay)
    return st


def hud_item_op(op, *, target="", text="", item_id="", ensure_overlay=True):
    op_n = str(op or "").strip().lower()
    with locked("hud"):
        st = hud_load()
        items = list(st.get("items") or [])
        changed_label = ""
        if op_n == "add":
            if len(items) >= _HUD_MAX_ITEMS:
                raise Problem(f"HUD checklist limit reached ({_HUD_MAX_ITEMS}).")
            spec = {"text": text or target, "done": False}
            if item_id:
                spec["id"] = item_id
            it = _hud_parse_item_spec(spec, idx=len(items))
            items.append(it)
            changed_label = it["text"]
            st["visible"] = True
        elif op_n == "clear":
            items = []
            changed_label = "cleared"
        elif op_n in ("check", "done", "uncheck", "undone", "toggle", "remove", "delete"):
            idx = _hud_match_index(items, target or text, text_key="text")
            if idx < 0:
                raise Problem(f"No HUD checklist item matching {(target or text)!r}.")
            it = dict(items[idx])
            if op_n in ("remove", "delete"):
                items.pop(idx)
                changed_label = it["text"]
            else:
                if op_n in ("check", "done"):
                    it["done"] = True
                elif op_n in ("uncheck", "undone"):
                    it["done"] = False
                else:
                    it["done"] = not bool(it.get("done"))
                items[idx] = it
                changed_label = it["text"]
        else:
            raise Problem(f"Unknown HUD item op: {op!r}. Use add, check, uncheck, toggle, remove, or clear.")
        st["items"] = items
        was_visible = bool(st.get("visible"))
        hud_save(st)
    if was_visible:
        hud_push({"action": "patch", "items": items}, ensure_overlay=ensure_overlay and op_n == "add")
    elif op_n == "add":
        hud_emit_state(st, action="set", ensure_overlay=ensure_overlay)
    return st, changed_label


def hud_stream(fp=None, *, persist_last=True, ensure_overlay=True):
    """Stream newline-delimited JSON HUD patches over a single persistent Spark socket.
    Designed for 30-60 Hz live game coordinate / telemetry feeders."""
    import json
    src = fp if fp is not None else sys.stdin
    base = hud_load()
    spark = Spark()
    sent = 0
    if ensure_overlay and not overlay_send({"state": "ping"}, wait=False):
        overlay_start()
    try:
        for raw_line in src:
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            action = str(obj.get("action") or "patch").strip().lower()
            if action in ("hide", "clear"):
                spark.send({"state": "hud", "action": action})
                if action == "hide":
                    base["visible"] = False
                else:
                    rev = int(base.get("rev") or 0)
                    base = _hud_default_state()
                    base["rev"] = rev
                sent += 1
                continue
            try:
                updated = _hud_normalize_state(obj, base=base if action == "patch" else _hud_default_state())
                if "pin" in obj and obj["pin"] is not None:
                    pins = list(updated.get("pins") or [])
                    p = _hud_parse_pin_spec(obj["pin"], idx=len(pins))
                    for i, existing in enumerate(pins):
                        if existing.get("id") == p["id"]:
                            pins[i] = p
                            break
                    else:
                        if len(pins) < _HUD_MAX_PINS:
                            pins.append(p)
                    updated["pins"] = pins
            except Problem:
                continue
            if action == "patch":
                payload = {"state": "hud", "action": "patch"}
                for k in (
                    "visible", "title", "subtitle", "position", "margin", "width", "height",
                    "opacity", "image", "rev", "zoom", "focus_x", "focus_y",
                    "pins", "paths", "text", "items", "monitor",
                ):
                    if (
                        k in obj
                        or (k in ("focus_x", "focus_y") and "focus" in obj)
                        or (k == "pins" and "pin" in obj and obj["pin"] is not None)
                    ):
                        payload[k] = updated[k]
                if "image" in obj and updated.get("rev") != base.get("rev"):
                    payload["rev"] = updated["rev"]
            else:
                if "visible" not in obj:
                    updated["visible"] = _hud_has_content(updated)
                payload = {"state": "hud", "action": "set", **updated}
            base = updated
            if spark.send(payload):
                sent += 1
    finally:
        spark.close()
        if persist_last and sent > 0:
            with locked("hud"):
                hud_save(base)
    return sent


def _hud_route_spec():
    return {
        "name": "hud",
        "description": "Control Fogg's click-through overlay HUD.",
        "action": "hud",
        "args": {
            "op": {"optional": True},
            "position": {"optional": True},
            "value": {"optional": True},
            "target": {"optional": True},
            "text": {"optional": True},
        },
    }


_HUD_FP_KEYWORDS = frozenset((
    "hud", "minimap", "overlay", "map", "unpin", "check", "uncheck", "pins",
))
_HUD_FP_POS_PAT = (
    r"top left|top right|bottom left|bottom right|top center|bottom center|"
    r"upper left|upper right|lower left|lower right|center|centre|middle|"
    r"top|bottom"
)


def _fp_match_hud(cfg, phrase, raw_trim=""):
    """Zero-token local fast-path matcher for unambiguous short HUD voice tweaks.
    Only reads `hud.json` when a HUD keyword appears; leaves open-ended creation
    ('create a Gothic 1 map overlay') to the full harness agent."""
    import re
    if not hud_enabled(cfg):
        return None
    words = phrase.split()
    if not words or not (_HUD_FP_KEYWORDS & set(words)):
        return None
    # Explicit HUD nouns always match; generic 'map'/'overlay' only when a HUD is already loaded.
    explicit_noun = r"(?:the\s+)?(?:hud|hud\s+overlay|map\s+overlay|game\s+overlay|minimap)"
    st = None

    def _loaded_hud():
        nonlocal st
        if st is None:
            st = hud_load()
        return st if _hud_has_content(st) else None

    any_noun = explicit_noun
    if _loaded_hud() is not None:
        any_noun = r"(?:the\s+)?(?:hud|hud\s+overlay|map\s+overlay|game\s+overlay|minimap|map|overlay)"

    if re.fullmatch(rf"(?:{any_noun})\s+status|status\s+(?:of\s+)?(?:{any_noun})", phrase):
        return {"op": "status"}
    if re.fullmatch(rf"(?:hide|dismiss)\s+{any_noun}", phrase):
        return {"op": "hide"}
    if re.fullmatch(rf"(?:show|unhide|restore)\s+{any_noun}", phrase):
        return {"op": "show"}
    if re.fullmatch(rf"toggle\s+{any_noun}", phrase):
        return {"op": "toggle"}
    if re.fullmatch(rf"(?:clear|close|remove)\s+{any_noun}", phrase):
        return {"op": "clear"}

    m_move = re.fullmatch(
        rf"(?:move|put)\s+{any_noun}\s+(?:to\s+)?(?:the\s+)?({_HUD_FP_POS_PAT})",
        phrase,
    )
    if m_move:
        return {"op": "move", "position": m_move.group(1)}

    m_fade = re.fullmatch(rf"(?:fade|dim)\s+{any_noun}", phrase)
    if m_fade:
        return {"op": "opacity", "value": "dimmer"}
    m_op_rel = re.fullmatch(
        rf"(?:make\s+)?{any_noun}\s+(dimmer|brighter|more transparent|more opaque|more solid|transparent|opaque)",
        phrase,
    )
    if m_op_rel:
        return {"op": "opacity", "value": m_op_rel.group(1)}
    m_op_num = re.fullmatch(
        rf"(?:set\s+)?{any_noun}\s+opacity\s+(?:to\s+)?(\d+(?:\.\d+)?)\s*(?:percent)?|"
        rf"(?:set\s+)?{any_noun}\s+opacity\s+(?:to\s+)?(reset|default)",
        phrase,
    )
    if m_op_num:
        val = m_op_num.group(1) or m_op_num.group(2)
        if m_op_num.group(1) and "percent" in phrase:
            val = f"{val}%"
        return {"op": "opacity", "value": val}

    m_zoom = re.fullmatch(
        rf"zoom\s+(in|out|reset)\s+(?:on\s+)?{any_noun}|"
        rf"reset\s+{any_noun}\s+zoom|"
        rf"{any_noun}\s+zoom\s+(in|out|reset|\d+(?:\.\d+)?x?)|"
        rf"zoom\s+{any_noun}\s+(?:to\s+)?(\d+(?:\.\d+)?x?|in|out|reset)",
        phrase,
    )
    if m_zoom:
        val = m_zoom.group(1) or m_zoom.group(2) or m_zoom.group(3) or "reset"
        return {"op": "zoom", "value": val}

    loaded = _loaded_hud()
    if loaded is not None:
        m_focus = re.fullmatch(rf"(?:focus|zoom\s+in)\s+{any_noun}\s+on\s+(.+)", phrase)
        if m_focus:
            tgt = m_focus.group(1).strip()
            if _hud_match_index(loaded.get("pins") or [], tgt, text_key="label") >= 0:
                return {"op": "focus", "target": tgt}
        m_unpin = re.fullmatch(r"(?:unpin|remove\s+pin)\s+(.+)|clear\s+(?:map\s+|hud\s+)?pins", phrase)
        if m_unpin:
            tgt = (m_unpin.group(1) or "all").strip()
            if tgt in ("all", "everything") or _hud_match_index(loaded.get("pins") or [], tgt, text_key="label") >= 0:
                return {"op": "unpin", "target": "all" if tgt == "everything" else tgt}
        m_chk = re.fullmatch(r"(check\s+off|uncheck)\s+(.+)", phrase)
        if m_chk and loaded.get("items"):
            tgt = m_chk.group(2).strip()
            if _hud_match_index(loaded.get("items") or [], tgt, text_key="text") >= 0:
                return {"op": "uncheck" if m_chk.group(1) == "uncheck" else "check", "target": tgt}

    return None


def hud_run(cfg, op="status", position="", value="", target="", text="", dry=False):
    if not hud_enabled(cfg):
        raise Problem("HUD overlay is disabled.")
    op_n = str(op or "status").strip().lower()
    st = hud_load()

    if op_n == "status":
        if not _hud_has_content(st):
            return _ans("No HUD overlay is loaded.")
        vis = "visible" if st.get("visible") else "hidden"
        title = st.get("title") or ("map" if st.get("image") else "HUD")
        pos = st.get("position", "top-right")
        op_pct = int(round(float(st.get("opacity", 0.85)) * 100))
        extra = []
        if st.get("pins"):
            extra.append(f"{len(st['pins'])} pin{'s' if len(st['pins']) != 1 else ''}")
        if st.get("items"):
            done_n = sum(1 for it in st["items"] if it.get("done"))
            extra.append(f"{done_n}/{len(st['items'])} done")
        tail = f" ({', '.join(extra)})" if extra else ""
        return _ans(f"{title} is {vis} at {pos}, {op_pct}% opacity{tail}.")

    if op_n == "hide":
        if not dry:
            hud_hide()
        return _act("HUD · hidden", silent=True)

    if op_n == "clear":
        if not dry:
            hud_clear()
        return _act("HUD · cleared", silent=True)

    if op_n == "show":
        if not _hud_has_content(st) and not text:
            return _ans("No HUD overlay is loaded yet.")
        spec = {"visible": True}
        if position:
            spec["position"] = _hud_norm_position(position)
        if text:
            spec["text"] = text
        if not dry:
            hud_show(spec, merge=True)
        return _act("HUD · shown", silent=True)

    if op_n == "toggle":
        if not _hud_has_content(st):
            return _ans("No HUD overlay is loaded yet.")
        will_show = not bool(st.get("visible"))
        if not dry:
            hud_toggle()
        return _act("HUD · shown" if will_show else "HUD · hidden", silent=True)

    if op_n == "move":
        pos = _hud_norm_position(position or value or target)
        if not dry:
            hud_show({"position": pos, "visible": True if _hud_has_content(st) else False}, merge=True)
        return _act(f"HUD · {pos}", silent=True)

    if op_n == "opacity":
        cur_op = float(st.get("opacity", 0.85))
        raw_v = str(value or target or "").strip().lower()
        if raw_v in ("dim", "dimmer", "fade", "lower", "less", "transparent", "more transparent", "down"):
            new_op = round(max(0.15, cur_op - 0.2), 2)
        elif raw_v in ("bright", "brighter", "higher", "more", "opaque", "more opaque", "solid", "up"):
            new_op = round(min(1.0, cur_op + 0.2), 2)
        elif raw_v in ("reset", "default", "normal"):
            new_op = 0.85
        elif raw_v:
            new_op = _hud_parse_opacity(raw_v)
        else:
            new_op = round(max(0.2, cur_op - 0.25), 2)
        if not dry:
            hud_show({"opacity": new_op, "visible": True if _hud_has_content(st) else False}, merge=True)
        return _act(f"HUD · {int(round(new_op * 100))}%", silent=True)

    if op_n == "zoom":
        cur_z = float(st.get("zoom", 1.0))
        raw_v = str(value or "").strip().lower()
        spec = {}
        if raw_v in ("reset", "normal", "out full", "fit", "1", "1x", "default"):
            spec["zoom"] = 1.0
            spec["focus_x"] = 0.5
            spec["focus_y"] = 0.5
        elif raw_v in ("in", "closer", "more", "up", ""):
            spec["zoom"] = round(min(6.0, cur_z * 1.5 if cur_z >= 1.1 else 2.0), 2)
        elif raw_v in ("out", "wider", "less", "down"):
            spec["zoom"] = round(max(1.0, cur_z / 1.5), 2)
            if spec["zoom"] <= 1.05:
                spec["zoom"] = 1.0
                spec["focus_x"] = 0.5
                spec["focus_y"] = 0.5
        else:
            spec["zoom"] = _hud_parse_zoom(raw_v)
        if target:
            idx = _hud_match_index(st.get("pins") or [], target, text_key="label")
            if idx >= 0:
                pin = st["pins"][idx]
                spec["focus_x"] = pin["x"]
                spec["focus_y"] = pin["y"]
        if not dry:
            hud_show(spec, merge=True)
        return _act(f"HUD · {spec['zoom']:.1f}×", silent=True)

    if op_n == "focus":
        q = target or value or text
        if not q:
            if not dry:
                hud_show({"zoom": 1.0, "focus_x": 0.5, "focus_y": 0.5}, merge=True)
            return _act("HUD · reset view", silent=True)
        pins = st.get("pins") or []
        idx = _hud_match_index(pins, q, text_key="label")
        if idx < 0:
            raise Problem(f"No HUD pin matching {q!r}.")
        pin = pins[idx]
        cur_z = float(st.get("zoom", 1.0))
        new_z = _hud_parse_zoom(value) if (value and value != q) else max(cur_z, 2.2)
        if not dry:
            hud_show({"focus_x": pin["x"], "focus_y": pin["y"], "zoom": new_z, "visible": True}, merge=True)
        return _act(f"HUD · {pin.get('label') or pin['id']}", silent=True)

    if op_n == "unpin":
        q = target or value or "all"
        if not dry:
            hud_pin_remove(q)
        return _act("HUD · pins cleared" if q.lower() in ("all", "*") else f"HUD · unpinned {q}", silent=True)

    if op_n in ("check", "uncheck"):
        q = target or value or text
        if not q:
            raise Problem("Tell me which checklist item to update.")
        if not dry:
            _, lbl = hud_item_op(op_n, target=q)
        else:
            lbl = q
        return _act(f"HUD · {'checked' if op_n == 'check' else 'unchecked'} {lbl}", silent=True)

    if op_n == "note":
        body = (text or value or target).strip()
        if not body:
            raise Problem("Tell me what note to pin to the HUD.")
        spec = {"text": body, "visible": True}
        if position:
            spec["position"] = _hud_norm_position(position)
        if not dry:
            hud_show(spec, merge=True)
        return _act("HUD · note pinned", silent=True)

    raise Problem(f"Unknown HUD action: {op_n!r}.")


def _hud_parse_show_flags(argv, *, merge_default=False):
    import json
    spec = {}
    merge = merge_default
    pins = []
    paths = []
    items = []
    bump_rev = False
    i = 0
    while i < len(argv):
        a = argv[i]

        def need_val(flag):
            nonlocal i
            if i + 1 >= len(argv):
                raise Problem(f"{flag} requires a value.")
            i += 1
            return argv[i]

        if a == "--merge":
            merge = True
        elif a == "--reload":
            bump_rev = True
        elif a == "--hidden":
            spec["visible"] = False
        elif a == "--visible":
            spec["visible"] = True
        elif a == "--image":
            spec["image"] = need_val(a)
        elif a == "--no-image":
            spec["image"] = ""
        elif a == "--title":
            spec["title"] = need_val(a)
        elif a == "--subtitle":
            spec["subtitle"] = need_val(a)
        elif a == "--text":
            spec["text"] = need_val(a)
        elif a in ("--position", "--pos"):
            spec["position"] = need_val(a)
        elif a == "--margin":
            spec["margin"] = need_val(a)
        elif a == "--width":
            spec["width"] = need_val(a)
        elif a == "--height":
            spec["height"] = need_val(a)
        elif a == "--opacity":
            spec["opacity"] = need_val(a)
        elif a == "--zoom":
            spec["zoom"] = need_val(a)
        elif a == "--focus":
            spec["focus"] = need_val(a)
        elif a == "--monitor":
            spec["monitor"] = need_val(a)
        elif a == "--pin":
            pins.append(need_val(a))
        elif a == "--clear-pins":
            spec["pins"] = []
        elif a == "--path":
            paths.append(need_val(a))
        elif a == "--clear-paths":
            spec["paths"] = []
        elif a == "--item":
            items.append(need_val(a))
        elif a == "--clear-items":
            spec["items"] = []
        elif a == "--json":
            src = need_val(a)
            if src == "-":
                raw_txt = sys.stdin.read()
            elif os.path.isfile(os.path.expanduser(src)):
                with open(os.path.expanduser(src), encoding="utf-8") as fh:
                    raw_txt = fh.read()
            else:
                raw_txt = src
            try:
                obj = json.loads(raw_txt)
            except Exception as e:
                raise Problem(f"Invalid HUD JSON: {e}") from e
            if not isinstance(obj, dict):
                raise Problem("HUD JSON payload must be an object.")
            spec.update(obj)
        else:
            raise Problem(f"Unknown option for `fogg hud`: {a}")
        i += 1

    if pins:
        existing = list(spec.get("pins") or [])
        spec["pins"] = existing + pins
    if paths:
        existing = list(spec.get("paths") or [])
        spec["paths"] = existing + paths
    if items:
        existing = list(spec.get("items") or [])
        spec["items"] = existing + items
    return spec, merge, bump_rev


def cmd_hud(cfg, argv):
    import json
    if not hud_enabled(cfg):
        raise Problem("HUD overlay is disabled in config.")
    if not argv or argv[0] in ("status",):
        as_json = "--json" in argv[1:]
        st = hud_load()
        if as_json:
            print(json.dumps(st, indent=2, ensure_ascii=False))
            return 0
        if not _hud_has_content(st):
            print("HUD: empty (hidden)")
            return 0
        vis = "visible" if st.get("visible") else "hidden"
        print(
            f"HUD: {vis} · {st.get('position')} · {int(round(float(st.get('opacity', 0.85)) * 100))}% "
            f"· {st.get('width')}px · zoom {float(st.get('zoom', 1.0)):.2f}x"
        )
        if st.get("title") or st.get("subtitle"):
            print(f"Title: {st.get('title') or '-'}  {('(' + st['subtitle'] + ')') if st.get('subtitle') else ''}".rstrip())
        if st.get("image"):
            print(f"Image: {st['image']} (rev {st.get('rev', 0)})")
        if st.get("pins"):
            print(f"Pins ({len(st['pins'])}): " + ", ".join(
                f"{p.get('label') or p.get('id')}@{p['x']:.2f},{p['y']:.2f}" for p in st["pins"][:8]
            ))
        if st.get("paths"):
            print(f"Paths: {len(st['paths'])}")
        if st.get("items"):
            done_n = sum(1 for it in st["items"] if it.get("done"))
            print(f"Checklist: {done_n}/{len(st['items'])} done")
        return 0

    sub, rest = argv[0].lower(), argv[1:]
    if sub in ("show", "set", "update"):
        spec, merge, bump_rev = _hud_parse_show_flags(rest, merge_default=(sub in ("set", "update")))
        st = hud_show(spec, merge=merge, bump_rev=bump_rev)
        print(json.dumps({"ok": True, "visible": st["visible"], "position": st["position"]}))
        return 0

    if sub == "hide":
        hud_hide()
        print("HUD hidden.")
        return 0

    if sub == "toggle":
        st = hud_toggle()
        print("HUD shown." if st["visible"] else "HUD hidden.")
        return 0

    if sub == "clear":
        hud_clear()
        print("HUD cleared.")
        return 0

    if sub == "pin":
        pin_raw = None
        pin_d = {}
        focus = False
        zoom = None
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--focus":
                focus = True
            elif a == "--pulse":
                pin_d["pulse"] = True
            elif a == "--no-pulse":
                pin_d["pulse"] = False
            elif a in ("--id", "--x", "--y", "--label", "--color", "--kind", "--yaw", "--zoom"):
                if i + 1 >= len(rest):
                    raise Problem(f"{a} requires a value.")
                i += 1
                if a == "--zoom":
                    zoom = rest[i]
                else:
                    pin_d[a[2:]] = rest[i]
            elif not a.startswith("-") and pin_raw is None:
                pin_raw = a
            else:
                raise Problem(f"Unknown option for `fogg hud pin`: {a}")
            i += 1
        if pin_raw is not None:
            parsed = _hud_parse_pin_spec(pin_raw)
            parsed.update(pin_d)
            pin_spec = parsed
        else:
            pin_spec = pin_d
        if not pin_spec:
            raise Problem("Usage: fogg hud pin X,Y[:LABEL[:COLOR[:KIND[:YAW]]]] | --x X --y Y [--id ID] [--label TEXT] [--color C] [--kind pin|target|player] [--yaw DEG] [--pulse] [--focus]")
        _, pin = hud_pin_upsert(pin_spec, focus=focus, zoom=zoom)
        print(json.dumps({"ok": True, "pin": pin}, ensure_ascii=False))
        return 0

    if sub == "unpin":
        target = " ".join(rest).strip()
        _, removed = hud_pin_remove(target)
        print(f"Removed {removed} pin{'s' if removed != 1 else ''}.")
        return 0

    if sub == "path":
        if rest and rest[0].lower() == "clear":
            hud_paths_clear()
            print("Cleared HUD paths.")
            return 0
        if not rest:
            raise Problem("Usage: fogg hud path 'x1,y1;x2,y2;...[:color[:dashed]]' | clear")
        _, path_obj = hud_path_upsert(rest[0])
        print(json.dumps({"ok": True, "path": path_obj}, ensure_ascii=False))
        return 0

    if sub == "clear-paths":
        hud_paths_clear()
        print("Cleared HUD paths.")
        return 0

    if sub == "item":
        if not rest:
            raise Problem("Usage: fogg hud item add TEXT | check TARGET | uncheck TARGET | toggle TARGET | remove TARGET | clear")
        iop = rest[0].lower()
        arg = " ".join(rest[1:]).strip()
        _, lbl = hud_item_op(iop, target=arg, text=arg)
        print(f"HUD item {iop}: {lbl}")
        return 0

    if sub == "stream":
        persist = "--no-persist" not in rest
        count = hud_stream(persist_last=persist)
        print(f"Streamed {count} HUD update{'s' if count != 1 else ''}.")
        return 0

    if sub == "cache-dir":
        print(hud_cache_dir())
        return 0

    raise Problem(
        f"Unknown hud subcommand: {sub!r}. Use show, set, hide, toggle, clear, pin, unpin, path, item, stream, cache-dir, or status."
    )
