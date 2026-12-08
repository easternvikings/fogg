#!/usr/bin/env python3
"""Persistent StatusNotifierItem + DBusMenu tray icon for fogg."""

import math
import os
import signal
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import (  # noqa: E402
    FOGG_BIN,
    THEME_CURRENT_DIR,
    THEME_DIR,
    load_fogg,
    parse_hex_rgb,
    read_omarchy_bar_foreground,
    run_bg,
    service_active,
)

ICONS_DIR = os.path.join(HERE, "assets", "icons")
SPEED_PRESETS = (0.75, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0)

SNI_IFACE = "org.kde.StatusNotifierItem"
SNI_PATH = "/StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"
MENU_PATH = "/MenuBar"
WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"

SNI_XML = """<node><interface name="org.kde.StatusNotifierItem">
  <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
  <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
  <signal name="NewTitle"/><signal name="NewIcon"/><signal name="NewAttentionIcon"/>
  <signal name="NewOverlayIcon"/><signal name="NewToolTip"/>
  <signal name="NewStatus"><arg name="status" type="s"/></signal>
  <property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
  <property name="WindowId" type="u" access="read"/><property name="IconName" type="s" access="read"/>
  <property name="IconThemePath" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/><property name="OverlayIconName" type="s" access="read"/>
  <property name="OverlayIconPixmap" type="a(iiay)" access="read"/><property name="AttentionIconName" type="s" access="read"/>
  <property name="AttentionIconPixmap" type="a(iiay)" access="read"/><property name="AttentionMovieName" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
</interface></node>"""

MENU_XML = """<node><interface name="com.canonical.dbusmenu">
  <method name="GetLayout"><arg name="parentId" type="i" direction="in"/><arg name="recursionDepth" type="i" direction="in"/><arg name="propertyNames" type="as" direction="in"/><arg name="revision" type="u" direction="out"/><arg name="layout" type="(ia{sv}av)" direction="out"/></method>
  <method name="GetGroupProperties"><arg name="ids" type="ai" direction="in"/><arg name="propertyNames" type="as" direction="in"/><arg name="properties" type="a(ia{sv})" direction="out"/></method>
  <method name="GetProperty"><arg name="id" type="i" direction="in"/><arg name="name" type="s" direction="in"/><arg name="value" type="v" direction="out"/></method>
  <method name="Event"><arg name="id" type="i" direction="in"/><arg name="eventId" type="s" direction="in"/><arg name="data" type="v" direction="in"/><arg name="timestamp" type="u" direction="in"/></method>
  <method name="EventGroup"><arg name="events" type="a(isvu)" direction="in"/><arg name="idErrors" type="ai" direction="out"/></method>
  <method name="AboutToShow"><arg name="id" type="i" direction="in"/><arg name="needUpdate" type="b" direction="out"/></method>
  <method name="AboutToShowGroup"><arg name="ids" type="ai" direction="in"/><arg name="updatesNeeded" type="ai" direction="out"/><arg name="idErrors" type="ai" direction="out"/></method>
  <signal name="ItemsPropertiesUpdated"><arg name="updatedProps" type="a(ia{sv})"/><arg name="removedProps" type="a(ias)"/></signal>
  <signal name="LayoutUpdated"><arg name="revision" type="u"/><arg name="parent" type="i"/></signal>
  <signal name="ItemActivationRequested"><arg name="id" type="i"/><arg name="timestamp" type="u"/></signal>
  <property name="Version" type="u" access="read"/><property name="TextDirection" type="s" access="read"/>
  <property name="Status" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
</interface></node>"""


def symbolic_icon_name(voice_on: bool = True, wake_on: bool = False) -> str:
    """Return the freedesktop symbolic icon name for Fogg's toolbar/tray icon."""
    return "fogg-symbolic"


def normalize_tray_icon(raw: object) -> str:
    s = str(raw or "monochrome").strip().lower()
    if s in ("color", "colour", "orb", "full", "rainbow"):
        return "color"
    return "monochrome"


def _render_monochrome_svg_rsvg(svg_text: str, size: int, rgb: tuple[int, int, int]) -> bytes | None:
    """Rasterize a monochrome SVG via librsvg + Cairo into SNI network-order ARGB32."""
    try:
        import cairo
        import gi
        gi.require_version("Rsvg", "2.0")
        from gi.repository import Rsvg
    except Exception:
        return None
    try:
        hex_color = f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
        data = svg_text.replace("currentColor", hex_color).encode("utf-8")
        handle = Rsvg.Handle.new_from_data(data)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        ctx = cairo.Context(surf)
        rect = Rsvg.Rectangle()
        rect.x = 0.0
        rect.y = 0.0
        rect.width = float(size)
        rect.height = float(size)
        handle.render_document(ctx, rect)
        surf.flush()
        pixels = memoryview(surf.get_data()).cast("I")
        buf = bytearray(size * size * 4)
        r, g, b = rgb
        idx = 0
        for px in pixels:
            a = (px >> 24) & 0xFF
            if a:
                buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3] = a, r, g, b
            idx += 4
        return bytes(buf)
    except Exception:
        return None


def _render_monochrome_fallback(
    size: int,
    rgb: tuple[int, int, int],
    voice_on: bool = True,
    wake_on: bool = False,
) -> bytes:
    """Pure-Python fallback matching Fogg's plain-circle icon."""
    buf = bytearray(size * size * 4)
    r, g, b = rgb
    scale = 24.0 / max(float(size), 1.0)
    aa = max(0.55, scale * 0.75)
    clamp = lambda v: max(0, min(255, int(round(v))))

    idx = 0
    for py in range(size):
        vy = (py + 0.5) * scale
        dy = vy - 12.0
        for px in range(size):
            vx = (px + 0.5) * scale
            dx = vx - 12.0
            dist = math.hypot(dx, dy)
            alpha = max(0.0, min(1.0, 0.5 + (11.50 - dist) / aa))
            a_u = clamp(alpha * 255.0)
            if a_u:
                buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3] = a_u, r, g, b
            idx += 4
    return bytes(buf)


def render_monochrome_icon(
    size: int = 48,
    color: str = "#cacccc",
    voice_on: bool = True,
    wake_on: bool = False,
    icons_dir: str = ICONS_DIR,
) -> bytes:
    """Render Fogg's monochrome symbolic plain-circle icon tinted to `color` as ARGB32."""
    rgb = parse_hex_rgb(color, (202, 204, 204))
    svg_path = os.path.join(icons_dir, f"{symbolic_icon_name(voice_on, wake_on)}.svg")
    try:
        with open(svg_path, encoding="utf-8") as f:
            svg_text = f.read()
    except OSError:
        svg_text = ""
    if svg_text:
        rendered = _render_monochrome_svg_rsvg(svg_text, size, rgb)
        if rendered is not None:
            return rendered
    return _render_monochrome_fallback(size, rgb, voice_on=voice_on, wake_on=wake_on)


def render_spark_icon(
    size: int = 48,
    colors: tuple[str, ...] = ("#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"),
    voice_on: bool = True,
    wake_on: bool = False,
) -> bytes:
    """Render an anti-aliased miniature fogg spark orb as ARGB32 (network byte order)."""
    c1 = parse_hex_rgb(colors[0] if len(colors) > 0 else "", (47, 213, 255))
    c2 = parse_hex_rgb(colors[1] if len(colors) > 1 else "", (122, 92, 255))
    c3 = parse_hex_rgb(colors[2] if len(colors) > 2 else "", (255, 77, 157))

    buf = bytearray(size * size * 4)
    half = (size - 1) / 2.0
    inv_half = 1.0 / max(half, 1.0)
    dot_cx, dot_cy, dot_r = 0.62, 0.62, 0.23
    clamp = lambda v: max(0, min(255, int(round(v))))

    idx = 0
    for py in range(size):
        ny = (py - half) * inv_half
        for px in range(size):
            nx = (px - half) * inv_half
            r = math.hypot(nx, ny)
            a_f = rr = gg = bb = 0.0
            if r < 0.96:
                angle = math.atan2(ny, nx)
                t1 = 0.5 + 0.5 * math.cos(angle - 0.8)
                t2 = 0.45 * (0.5 + 0.5 * math.sin(angle + 0.6))
                cr = (c1[0] * (1.0 - t1) + c2[0] * t1) * (1.0 - t2) + c3[0] * t2
                cg = (c1[1] * (1.0 - t1) + c2[1] * t1) * (1.0 - t2) + c3[1] * t2
                cb = (c1[2] * (1.0 - t1) + c2[2] * t1) * (1.0 - t2) + c3[2] * t2
                if voice_on:
                    a_f = min(1.0, max(max(0.0, min(1.0, (0.78 - r) / 0.14)), math.exp(-((r / 0.66) ** 2) * 2.2) * 0.55))
                    hot = 0.68 * math.exp(-((r / 0.36) ** 2))
                    rr, gg, bb = cr + (255.0 - cr) * hot, cg + (255.0 - cg) * hot, cb + (255.0 - cb) * hot
                else:
                    ring = math.exp(-(((r - 0.62) / 0.13) ** 2)) * 0.85
                    inner = max(0.0, min(1.0, (0.58 - r) / 0.18)) * 0.24
                    a_f = min(1.0, max(ring, inner))
                    lum = 0.3 * cr + 0.59 * cg + 0.11 * cb
                    rr, gg, bb = cr * 0.45 + lum * 0.55, cg * 0.45 + lum * 0.55, cb * 0.45 + lum * 0.55
            if wake_on:
                dr = math.hypot(nx - dot_cx, ny - dot_cy)
                if dr < dot_r + 0.11:
                    for w, rgb, af_scale in (
                        (max(0.0, min(1.0, (dot_r + 0.09 - dr) / 0.06)), (14.0, 18.0, 26.0), 0.92),
                        (max(0.0, min(1.0, (dot_r - dr) / 0.06)), (74.0, 236.0, 148.0), 1.0),
                    ):
                        if w > 0.0:
                            rr = rr * (1.0 - w) + rgb[0] * w
                            gg = gg * (1.0 - w) + rgb[1] * w
                            bb = bb * (1.0 - w) + rgb[2] * w
                            a_f = max(a_f, w * af_scale)
            a_u = clamp(a_f * 255.0)
            if a_u:
                buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3] = a_u, clamp(rr), clamp(gg), clamp(bb)
            idx += 4
    return bytes(buf)


def _preview_reply(text: str, max_chars: int = 38) -> str:
    one = " ".join(str(text or "").split())
    if len(one) <= max_chars:
        return one
    return one[: max(1, max_chars - 1)].rstrip() + "…"


def build_menu_spec(state: dict) -> list[dict]:
    """Build the minimal declarative tray menu tree from live fogg state."""
    voice_on = bool(state.get("voice_on", True))
    subtitles_on = bool(state.get("subtitles_on", True))
    wake_on = bool(state.get("wake_on", False))
    speed = float(state.get("speed", 1.1))
    raw_replies = state.get("recent_replies") or ()
    replies = [
        (r.get("text") if isinstance(r, dict) else str(r)).strip()
        for r in raw_replies
    ]
    replies = [r for r in replies if r]

    speed_children = [
        {
            "id": idx,
            "action": f"speed:{preset:.2f}",
            "label": f"{preset:g}x" + (" (default)" if abs(preset - 1.1) < 0.01 else ""),
            "toggle-type": "checkmark",
            "toggle-state": 1 if abs(speed - preset) < 0.03 else 0,
        }
        for idx, preset in enumerate(SPEED_PRESETS, start=100)
    ]

    items: list[dict] = [
        {"id": 3, "action": "toggle_voice", "label": "Voice Output", "toggle-type": "checkmark", "toggle-state": int(voice_on)},
        {"id": 4, "action": "toggle_subtitles", "label": "Live Subtitles", "toggle-type": "checkmark", "toggle-state": int(subtitles_on)},
        {"id": 5, "action": "toggle_wake", "label": "Wake Word", "toggle-type": "checkmark", "toggle-state": int(wake_on)},
        {"id": 6, "label": f"Voice Speed ({speed:g}x)", "children-display": "submenu", "children": speed_children},
    ]

    running_tasks = list(state.get("running_tasks") or ())
    if running_tasks:
        task_children = []
        for idx, t in enumerate(running_tasks[:5]):
            is_t3 = bool(t.get("t3_thread_id") or t.get("backend") == "t3")
            prefix = "[T3] " if is_t3 else ""
            if is_t3:
                task_children.append({
                    "id": 350 + idx,
                    "action": f"open_task:{t.get('id', '')}",
                    "label": f"Open in T3: {_preview_reply(str(t.get('label') or 'Task'), 32)}",
                })
            task_children.append({
                "id": 300 + idx,
                "action": f"cancel_task:{t.get('id', '')}",
                "label": f"Stop: {prefix}{_preview_reply(str(t.get('label') or 'Task'), 34)} ({int(t.get('elapsed_s') or 0)}s)",
            })
        if len(running_tasks) > 1:
            task_children.append({"id": 398, "type": "separator"})
            task_children.append({"id": 399, "action": "cancel_task:all", "label": "Stop All Tasks"})
        items.append({"id": 19, "type": "separator"})
        items.append({
            "id": 20,
            "label": f"Active Tasks ({len(running_tasks)})",
            "children-display": "submenu",
            "children": task_children,
        })

    if replies:
        items.append({"id": 16, "type": "separator"})
        items.append({"id": 15, "action": "copy_reply:0", "label": f'Copy Last Reply · "{_preview_reply(replies[0], 34)}"'})
        if len(replies) > 1:
            recent_children = [
                {
                    "id": 200 + idx,
                    "action": f"copy_reply:{idx}",
                    "label": f"{idx + 1}. {_preview_reply(txt, 46)}",
                }
                for idx, txt in enumerate(replies[:6])
            ]
            items.append({"id": 17, "label": "Recent Replies", "children-display": "submenu", "children": recent_children})

    items.append({"id": 12, "type": "separator"})
    if state.get("has_open_bug"):
        items.append({"id": 18, "action": "bug_report", "label": "Report Last Bug"})
    items.extend([
        {"id": 1, "action": "settings", "label": "Settings…"},
        {"id": 13, "action": "quit", "label": "Quit Tray"},
    ])
    return items


def format_tooltip(state: dict) -> tuple[str, str]:
    voice = f"On · {float(state.get('speed', 1.1)):g}x" if state.get("voice_on") else "Muted"
    subs = "On" if state.get("subtitles_on") else "Off"
    wake = " · Wake: On" if state.get("wake_on") else ""
    ntasks = len(state.get("running_tasks") or ())
    tasks_txt = f" · {ntasks} task{'s' if ntasks != 1 else ''}" if ntasks else ""
    return "Fogg", f"Voice: {voice} · Subtitles: {subs}{wake}{tasks_txt}"


class FoggTrayDaemon:
    def __init__(self) -> None:
        import gi
        gi.require_version("GLib", "2.0")
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        self.Gio, self.GLib = Gio, GLib
        self.fogg = load_fogg()
        self.loop = GLib.MainLoop()
        self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._revision = 1
        self._state: dict = {}
        self._icon_cache_key = None
        self._icon_name: str = ""
        self._icon_theme_path: str = ""
        self._icon_pixmaps: list[tuple[int, int, bytes]] = []
        self._menu_items: list[dict] = []
        self._action_by_id: dict[int, str] = {}
        self._monitors: list = []

        self._sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        self._menu_info = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self._refresh_state(emit=False)

        self.conn.register_object(SNI_PATH, self._sni_info, self._on_sni_call, self._on_sni_get_prop, None)
        self.conn.register_object(MENU_PATH, self._menu_info, self._on_menu_call, self._on_menu_get_prop, None)
        self._owner_id = Gio.bus_own_name_on_connection(
            self.conn, self.bus_name, Gio.BusNameOwnerFlags.NONE, lambda *_: self._register_with_watcher(), None,
        )
        self.conn.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", WATCHER_NAME, Gio.DBusSignalFlags.NONE, self._on_watcher_owner_changed, None,
        )
        for p in (self.fogg.CONFIG_DIR, self.fogg.STATE_DIR):
            try:
                os.makedirs(p, exist_ok=True)
                mon = Gio.File.new_for_path(p).monitor_directory(Gio.FileMonitorFlags.NONE, None)
                mon.connect("changed", lambda *_: self._refresh_state(emit=True))
                self._monitors.append(mon)
            except Exception:
                pass
        for p in (THEME_CURRENT_DIR, THEME_DIR):
            try:
                if os.path.isdir(p):
                    mon = Gio.File.new_for_path(p).monitor_directory(Gio.FileMonitorFlags.NONE, None)
                    mon.connect("changed", lambda *_: self._refresh_state(emit=True))
                    self._monitors.append(mon)
            except Exception:
                pass
        GLib.timeout_add_seconds(5, lambda: (self._refresh_state(emit=True), True)[1])

    def _read_state(self) -> dict:
        try:
            cfg = self.fogg.load_config()
        except Exception:
            cfg = {}
        vs = self.fogg.voice_settings(cfg) if cfg else {"speed": 1.1}
        overlay_cfg = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
        colors = tuple(overlay_cfg.get("colors") or ("#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"))
        tray_icon = normalize_tray_icon(overlay_cfg.get("tray_icon", "monochrome"))
        theme_fg = read_omarchy_bar_foreground()
        try:
            replies = tuple(r["text"] for r in self.fogg.recent_replies(limit=6) if r.get("text"))
        except Exception:
            replies = ()
        try:
            has_open_bug = bool(self.fogg.latest_bug_report(only_open=True))
        except Exception:
            has_open_bug = False
        try:
            running_tasks = tuple(
                (
                    t.get("id", ""),
                    t.get("label", ""),
                    t.get("progress", ""),
                    int(t.get("elapsed_s") or 0),
                    t.get("backend", "local"),
                    t.get("t3_thread_id", ""),
                )
                for t in self.fogg.tasks_snapshot()
            )
            running_tasks_dicts = tuple(
                {"id": a, "label": b, "progress": c, "elapsed_s": d, "backend": e, "t3_thread_id": f}
                for a, b, c, d, e, f in running_tasks
            )
        except Exception:
            running_tasks_dicts = ()
        return {
            "voice_on": bool(self.fogg.voice_enabled(cfg)) if cfg else True,
            "subtitles_on": bool(self.fogg.subtitles_enabled(cfg)) if cfg else True,
            "wake_on": service_active(self.fogg.WAKE_UNIT),
            "speed": float(vs.get("speed", 1.1)),
            "colors": colors,
            "tray_icon": tray_icon,
            "theme_fg": theme_fg,
            "recent_replies": replies,
            "has_open_bug": has_open_bug,
            "running_tasks": running_tasks_dicts,
        }

    def _refresh_state(self, emit: bool = True) -> bool:
        new_state = self._read_state()
        changed = new_state != self._state
        self._state = new_state

        tray_icon = new_state["tray_icon"]
        if tray_icon == "color":
            key = ("color", new_state["colors"], new_state["voice_on"], new_state["wake_on"])
        else:
            key = ("monochrome", new_state["theme_fg"])
        icon_changed = key != self._icon_cache_key
        if icon_changed:
            self._icon_cache_key = key
            if tray_icon == "color":
                self._icon_name = ""
                self._icon_theme_path = ""
                self._icon_pixmaps = [
                    (sz, sz, render_spark_icon(sz, new_state["colors"], new_state["voice_on"], new_state["wake_on"]))
                    for sz in (32, 64)
                ]
            else:
                name = symbolic_icon_name(new_state["voice_on"], new_state["wake_on"])
                has_svg = os.path.isfile(os.path.join(ICONS_DIR, f"{name}.svg"))
                self._icon_name = name if has_svg else ""
                self._icon_theme_path = ICONS_DIR if has_svg else ""
                self._icon_pixmaps = [
                    (sz, sz, render_monochrome_icon(sz, new_state["theme_fg"], new_state["voice_on"], new_state["wake_on"]))
                    for sz in (32, 64)
                ]

        self._menu_items = build_menu_spec(self._state)
        self._action_by_id.clear()
        def _index(nodes):
            for node in nodes:
                if "action" in node:
                    self._action_by_id[node["id"]] = node["action"]
                if "children" in node:
                    _index(node["children"])
        _index(self._menu_items)

        if changed and emit:
            self._revision += 1
            if icon_changed:
                self._emit(SNI_PATH, SNI_IFACE, "NewIcon")
            self._emit(SNI_PATH, SNI_IFACE, "NewToolTip")
            self._emit(MENU_PATH, MENU_IFACE, "LayoutUpdated", self.GLib.Variant("(ui)", (self._revision, 0)))
        return changed

    def _on_watcher_owner_changed(self, _conn, _sender, _path, _iface, _signal, params, _user) -> None:
        if params.unpack()[2]:
            self.GLib.timeout_add(300, lambda: (self._register_with_watcher(), False)[1])

    def _register_with_watcher(self) -> None:
        try:
            self.conn.call(
                WATCHER_NAME, WATCHER_PATH, WATCHER_NAME, "RegisterStatusNotifierItem",
                self.GLib.Variant("(s)", (self.bus_name,)), None, self.Gio.DBusCallFlags.NONE, 3000, None, None, None,
            )
        except Exception:
            pass

    def _emit(self, obj_path: str, iface: str, sig: str, params=None) -> None:
        try:
            self.conn.emit_signal(None, obj_path, iface, sig, params)
        except Exception:
            pass

    def _on_sni_get_prop(self, _conn, _sender, _path, _iface, prop_name):
        V = self.GLib.Variant
        static = {
            "Category": V("s", "ApplicationStatus"), "Id": V("s", "fogg"),
            "Title": V("s", "Fogg"), "Status": V("s", "Active"),
            "WindowId": V("u", 0), "ItemIsMenu": V("b", True), "Menu": V("o", MENU_PATH),
            "OverlayIconName": V("s", ""),
            "AttentionIconName": V("s", ""), "AttentionMovieName": V("s", ""),
            "OverlayIconPixmap": V("a(iiay)", []), "AttentionIconPixmap": V("a(iiay)", []),
        }
        if prop_name in static:
            return static[prop_name]
        if prop_name == "IconName":
            return V("s", self._icon_name)
        if prop_name == "IconThemePath":
            return V("s", self._icon_theme_path)
        if prop_name == "IconPixmap":
            return V("a(iiay)", self._icon_pixmaps)
        if prop_name == "ToolTip":
            title, desc = format_tooltip(self._state)
            return V("(sa(iiay)ss)", ("", [], title, desc))
        return None

    def _on_sni_call(self, _conn, _sender, _path, _iface, method, _params, invocation):
        if method == "Activate":
            self._handle_action("settings")
        elif method == "SecondaryActivate":
            self._handle_action("toggle_voice")
        invocation.return_value(None)

    def _node_props(self, node: dict) -> dict:
        V = self.GLib.Variant
        if node.get("type") == "separator":
            return {"type": V("s", "separator"), "visible": V("b", True)}
        props = {"enabled": V("b", bool(node.get("enabled", True))), "visible": V("b", bool(node.get("visible", True)))}
        if "label" in node:
            props["label"] = V("s", str(node["label"]))
        if "toggle-type" in node:
            props["toggle-type"] = V("s", str(node["toggle-type"]))
            props["toggle-state"] = V("i", int(node.get("toggle-state", 0)))
        if "children-display" in node:
            props["children-display"] = V("s", str(node["children-display"]))
        return props

    def _find_node(self, target_id: int, nodes: list[dict] | None = None) -> dict | None:
        if target_id == 0:
            return {"id": 0, "children": self._menu_items}
        for node in (nodes if nodes is not None else self._menu_items):
            if node["id"] == target_id:
                return node
            if "children" in node:
                found = self._find_node(target_id, node["children"])
                if found is not None:
                    return found
        return None

    def _encode_layout(self, node: dict, depth: int):
        V = self.GLib.Variant
        props = {"children-display": V("s", "submenu")} if node["id"] == 0 else self._node_props(node)
        children = []
        if depth != 0 and "children" in node:
            next_d = depth - 1 if depth > 0 else -1
            children = [V("(ia{sv}av)", self._encode_layout(c, next_d)) for c in node["children"]]
        return (int(node["id"]), props, children)

    def _on_menu_get_prop(self, _conn, _sender, _path, _iface, prop_name):
        V = self.GLib.Variant
        return {"Version": V("u", 3), "TextDirection": V("s", "ltr"), "Status": V("s", "normal"), "IconThemePath": V("as", [])}.get(prop_name)

    def _on_menu_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        V = self.GLib.Variant
        if method == "GetLayout":
            pid, depth, _ = params.unpack()
            node = self._find_node(pid) or {"id": pid, "children": []}
            invocation.return_value(V("(u(ia{sv}av))", (self._revision, self._encode_layout(node, depth))))
        elif method == "GetGroupProperties":
            ids, _ = params.unpack()
            out = [(int(i), self._node_props(n)) for i in ids if (n := self._find_node(i)) is not None]
            invocation.return_value(V("(a(ia{sv}))", (out,)))
        elif method == "GetProperty":
            iid, pname = params.unpack()
            node = self._find_node(iid)
            invocation.return_value(V("(v)", ((self._node_props(node) if node else {}).get(pname, V("s", "")),)))
        elif method == "AboutToShow":
            invocation.return_value(V("(b)", (self._refresh_state(emit=True),)))
        elif method == "AboutToShowGroup":
            ids, = params.unpack()
            invocation.return_value(V("(aiai)", (list(ids) if self._refresh_state(emit=True) else [], [])))
        elif method in ("Event", "EventGroup"):
            events = [params.unpack()] if method == "Event" else params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked" and (act := self._action_by_id.get(item_id)):
                    self._handle_action(act)
            invocation.return_value(None if method == "Event" else V("(ai)", ([],)))
        else:
            invocation.return_value(None)

    def _handle_action(self, action: str) -> None:
        if action == "settings":
            run_bg([FOGG_BIN, "settings"])
        elif action == "bug_report":
            run_bg([FOGG_BIN, "bug", "open"])
        elif action in ("toggle_voice", "toggle_subtitles"):
            sec, key = ("voice", "voice_on") if action == "toggle_voice" else ("subtitles", "subtitles_on")
            try:
                self.fogg.apply_setting(sec, "enabled", not bool(self._state.get(key, True)))
            except Exception:
                pass
            self._refresh_state(emit=True)
        elif action == "toggle_wake":
            target = "off" if self._state.get("wake_on") else "on"
            def _toggle():
                subprocess.run([FOGG_BIN, "wake", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.GLib.idle_add(self._refresh_state, True)
            threading.Thread(target=_toggle, daemon=True).start()
        elif action.startswith("speed:"):
            try:
                self.fogg.apply_setting("voice", "speed", float(action.split(":", 1)[1]))
            except Exception:
                pass
            self._refresh_state(emit=True)
        elif action.startswith("copy_reply:"):
            try:
                idx = int(action.split(":", 1)[1])
            except ValueError:
                return
            replies = self._state.get("recent_replies") or ()
            text = replies[idx] if 0 <= idx < len(replies) else self.fogg.last_reply(idx + 1)
            if not text:
                return
            def _copy():
                try:
                    self.fogg.write_clipboard(text)
                    if not self.fogg.read("recording"):
                        self.fogg.overlay("done", text="Copied", hold=1100, quiet=True)
                except Exception:
                    pass
            threading.Thread(target=_copy, daemon=True).start()
        elif action.startswith("open_task:"):
            target = action.split(":", 1)[1].strip()
            def _open_t():
                try:
                    cfg = self.fogg.load_config()
                    self.fogg.task_run(cfg, op="open", target=target)
                except Exception:
                    pass
            threading.Thread(target=_open_t, daemon=True).start()
        elif action.startswith("cancel_task:"):
            target = action.split(":", 1)[1].strip()
            def _cancel():
                try:
                    self.fogg.task_cancel(target=target)
                except Exception:
                    pass
                self.GLib.idle_add(self._refresh_state, True)
            threading.Thread(target=_cancel, daemon=True).start()
        elif action == "quit":
            self.quit()

    def quit(self) -> None:
        if self.loop.is_running():
            self.loop.quit()

    def run(self) -> int:
        try:
            import gi
            gi.require_version("GLibUnix", "2.0")
            from gi.repository import GLibUnix
            add_sig = lambda sig: GLibUnix.signal_add(self.GLib.PRIORITY_DEFAULT, sig, lambda: (self.quit(), False)[1])
        except Exception:
            add_sig = lambda sig: self.GLib.unix_signal_add(self.GLib.PRIORITY_DEFAULT, sig, lambda: (self.quit(), False)[1])
        add_sig(signal.SIGINT)
        add_sig(signal.SIGTERM)
        self.loop.run()
        return 0


def main() -> int:
    return FoggTrayDaemon().run()


if __name__ == "__main__":
    sys.exit(main())
