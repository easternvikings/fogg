#!/usr/bin/env python3
"""Minimal voice-first Setup window for Fogg (GTK 4 + Libadwaita, Omarchy-themed)."""

from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import (  # noqa: E402
    FOGG_BIN,
    THEME_COLORS_PATH,
    apply_gtk_theme,
    bind_close_shortcuts,
    float_center_on_hyprland,
    load_fogg,
    read_hyprland_binds,
    run_bg,
)
from ui.onboarding_wizard import (  # noqa: E402
    SETUP_ITEMS,
    LogTail,
    SetupTracker,
    WizardIPC,
    normalize_entry,
)

SETUP_DEFAULT_SIZE = (520, 620)
SETUP_MIN_SIZE = (340, 380)

HYPR_BINDINGS_PATH = os.path.expanduser("~/.config/hypr/bindings.conf")
HYPR_BINDINGS_LUA_PATH = os.path.expanduser("~/.config/hypr/bindings.lua")


def _default_fogg_exec() -> str:
    return "/usr/bin/fogg" if os.path.isfile("/usr/bin/fogg") else "~/.local/bin/fogg"


def hyprland_binding_snippet() -> str:
    """Recommended Hyprland keybindings: Right Alt for Fogg, Left Alt for plain dictation."""
    fogg_exec = _default_fogg_exec()
    return (
        "# Fogg voice layer (Right Alt = Fogg voice router, Left Alt = plain STT dictation)\n"
        f"bindi  = ALT, Alt_R, exec, {fogg_exec} down\n"
        f"bindri = ALT, Alt_R, exec, {fogg_exec} up\n"
        f"bindni = ALT, Alt_L, exec, {fogg_exec} dictate down\n"
        f"bindrni = ALT, Alt_L, exec, {fogg_exec} dictate up\n"
    )


def hyprland_lua_binding_snippet() -> str:
    """Recommended Hyprland Lua keybinding snippet for Omarchy's bindings.lua."""
    lua_bin = '"/usr/bin/fogg"' if os.path.isfile("/usr/bin/fogg") else 'os.getenv("HOME") .. "/.local/bin/fogg"'
    return (
        "-- Fogg voice layer (Right Alt = Fogg, Left Alt = plain STT dictation)\n"
        f"local fogg_bin = {lua_bin}\n"
        'hl.unbind("ALT + Alt_R")\n'
        'o.bind_hold("ALT + Alt_R", "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)",\n'
        '            fogg_bin .. " down", "Fogg: Right Alt released", fogg_bin .. " up", { ignore_mods = true })\n'
        'o.bind_hold("ALT + Alt_L", "Fogg: Left Alt dictation (tap: latch, hold: push-to-talk)",\n'
        '            fogg_bin .. " dictate down", "Fogg: Left Alt released", fogg_bin .. " dictate up", { ignore_mods = true, non_consuming = true })\n'
    )


def detect_hyprland_talk_key() -> tuple[str, ...] | None:
    """Inspect live Hyprland binds to discover the user's real Fogg talk-key chord."""
    binds = read_hyprland_binds()
    if not binds:
        return None
    best = None
    for b in binds:
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        if ("fogg" in arg and "down" in arg) or ("fogg" in desc and not b.get("release")):
            best = b
            break
    if best is None:
        for b in binds:
            if "fogg" in str(b.get("description") or "").lower():
                best = b
                break
    if best is not None:
        parts = load_fogg().decode_hypr_chord(
            int(best.get("modmask") or 0),
            best.get("key") or "",
            int(best.get("keycode") or 0),
        )
        return tuple(parts) if parts else ("Space",)
    return None


def _has_fogg_binding_in_file(filepath: str) -> bool:
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
        return ("fogg down" in txt) or ("fogg" in txt and '" down"' in txt)
    except OSError:
        return False


def check_hyprland_binding(
    bindings_path: str | None = None,
    *,
    lua_path: str = HYPR_BINDINGS_LUA_PATH,
) -> bool:
    """Return True if a Fogg talk-key binding is active in Hyprland or present in config."""
    if bindings_path is None:
        if detect_hyprland_talk_key() is not None:
            return True
        if os.path.isfile(lua_path) and _has_fogg_binding_in_file(lua_path):
            return True
        return _has_fogg_binding_in_file(HYPR_BINDINGS_PATH)
    return _has_fogg_binding_in_file(os.path.expanduser(bindings_path))


def install_hyprland_binding(
    bindings_path: str | None = None,
    *,
    reload_hypr: bool = True,
    lua_path: str = HYPR_BINDINGS_LUA_PATH,
) -> dict[str, Any]:
    """Append the recommended Fogg talk-key binding to Hyprland Lua or hyprlang config if absent."""
    if bindings_path is None:
        use_lua = os.path.isfile(os.path.expanduser(lua_path))
        target = os.path.expanduser(lua_path if use_lua else HYPR_BINDINGS_PATH)
    else:
        target = os.path.expanduser(bindings_path)
        use_lua = target.endswith(".lua")

    existing = ""
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            existing = fh.read()
    except OSError:
        existing = ""

    def _reload() -> tuple[bool, str]:
        if not reload_hypr or not shutil.which("hyprctl"):
            return False, ""
        try:
            r = subprocess.run(["hyprctl", "reload"], capture_output=True, text=True, timeout=4)
            if r.returncode == 0:
                return True, ""
            err = (r.stderr or r.stdout or f"hyprctl reload exited {r.returncode}").strip().splitlines()
            return False, (err[-1][:140] if err else "hyprctl reload failed")
        except Exception as e:
            return False, str(e)[:140]

    already = ("fogg down" in existing) or ("fogg" in existing and '" down"' in existing)
    if already:
        reloaded, reload_err = _reload()
        return {
            "installed": True,
            "already_present": True,
            "reloaded": reloaded,
            "reload_error": reload_err,
            "path": target,
            "dialect": "lua" if use_lua else "conf",
        }

    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    sep = "\n" if existing.strip() else ""
    snippet = hyprland_lua_binding_snippet() if use_lua else hyprland_binding_snippet()
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{sep}{snippet}")

    reloaded, reload_err = _reload()
    return {
        "installed": True,
        "already_present": False,
        "reloaded": reloaded,
        "reload_error": reload_err,
        "path": target,
        "dialect": "lua" if use_lua else "conf",
    }


def summarize_readiness(info: dict, *, overlay_unit: str = "fogg-overlay.service") -> list[dict[str, Any]]:
    """Turn fogg.system_readiness() output into structured readiness rows with install/start actions."""
    vox = str(info.get("voxtype") or "").strip()
    stt_ready = bool(info.get("stt_ready"))
    has_whisper = bool(info.get("whisper_server"))
    has_model = bool(info.get("whisper_model_exists"))
    model_name = str(info.get("whisper_model_name") or "").strip()
    rec_model = str(info.get("whisper_model_recommended") or "ggml-base.en.bin").strip()
    rec_mb = int(info.get("whisper_model_mb") or 141)

    if stt_ready:
        stt_detail = f"Ready · {model_name}" if model_name else "Ready"
        stt_ok, stt_action, stt_argv = True, "", []
    elif vox:
        stt_detail = f"Running via voxtype ({vox})"
        stt_ok, stt_action, stt_argv = True, "", []
    elif not has_whisper:
        stt_detail = f"Not installed · whisper-cpp + {rec_model} (~{rec_mb} MB)"
        stt_ok, stt_action, stt_argv = False, "Install", [FOGG_BIN, "subtitles", "install"]
    elif not has_model:
        stt_detail = f"Model missing · {rec_model} (~{rec_mb} MB)"
        stt_ok, stt_action, stt_argv = False, "Download", [FOGG_BIN, "subtitles", "install"]
    else:
        stt_detail = f"Stopped · {model_name}" if model_name else "Stopped"
        stt_ok, stt_action, stt_argv = False, "Start", [FOGG_BIN, "subtitles", "start"]

    ov_ok = bool(info.get("overlay"))
    voice_ready = bool(info.get("voice_ready"))
    voice_installed = bool(info.get("voice_runtime_installed"))
    if voice_ready:
        voice_detail = f"Ready · {info.get('voice_backend', 'kokoro')}"
        voice_action, voice_argv = "", []
    elif not voice_installed:
        voice_detail = "Optional · captions work without it"
        voice_action, voice_argv = "Install", [FOGG_BIN, "voice", "install"]
    else:
        voice_detail = "Stopped · captions still work"
        voice_action, voice_argv = "Start", [FOGG_BIN, "voice", "start"]

    aec_ok = bool(info.get("aec_available"))
    wtype_ok = bool(info.get("wtype"))
    grim_ok = bool(info.get("grim"))

    return [
        {
            "id": "stt",
            "title": "Speech Recognition (fogg-stt)",
            "detail": stt_detail,
            "ok": stt_ok,
            "required": True,
            "action_label": stt_action,
            "argv": stt_argv,
        },
        {
            "id": "overlay",
            "title": "Spark Overlay",
            "detail": "Ready" if ov_ok else f"Stopped ({overlay_unit})",
            "ok": ov_ok,
            "required": True,
            "action_label": "" if ov_ok else "Start",
            "argv": [] if ov_ok else ["systemctl", "--user", "start", overlay_unit],
        },
        {
            "id": "voice",
            "title": "Local Voice (Kokoro)",
            "detail": voice_detail,
            "ok": voice_ready,
            "required": False,
            "action_label": voice_action,
            "argv": voice_argv,
        },
        {
            "id": "aec",
            "title": "Echo Cancellation (AEC)",
            "detail": "Active" if aec_ok else "Optional · for hands-free over speakers",
            "ok": aec_ok,
            "required": False,
            "action_label": "" if aec_ok else "Install",
            "argv": [] if aec_ok else [FOGG_BIN, "audio", "aec", "install"],
        },
        {
            "id": "tools",
            "title": "Desktop Tools",
            "detail": "wtype + grim" if (wtype_ok and grim_ok) else ("Missing wtype" if not wtype_ok else "wtype ready (grim optional)"),
            "ok": wtype_ok,
            "required": True,
            "action_label": "",
            "argv": [],
        },
    ]


def collect_onboarding_updates(form: dict) -> dict[tuple[str, str], object]:
    """Build normalized model config updates from Setup form values."""
    import providers as fogg_providers
    updates: dict[tuple[str, str], object] = {}
    raw_prov = str(form.get("provider") or "claude").strip().lower()
    prov = fogg_providers.normalize_provider(raw_prov, default="claude")
    updates[("model", "provider")] = prov
    if form.get("model_id"):
        updates[(f"model.{prov}", "model")] = str(form["model_id"]).strip()
    if form.get("model_effort") and fogg_providers.PROVIDERS[prov].get("supports_effort"):
        updates[(f"model.{prov}", "effort")] = str(form["model_effort"]).strip().lower()
    if form.get("model_endpoint") and fogg_providers.PROVIDERS[prov].get("supports_endpoint"):
        updates[(f"model.{prov}", "endpoint")] = str(form["model_endpoint"]).strip()
    for fk, sec, key in (
        ("claude_model", "model.claude", "model"),
        ("openai_endpoint", "model.openai", "endpoint"),
        ("openai_model", "model.openai", "model"),
    ):
        if form.get(fk):
            updates[(sec, key)] = str(form[fk]).strip()
    return updates


def _darken_hex(hex_color: str, factor: float = 0.75) -> str:
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            r = max(0, min(255, int(int(s[0:2], 16) * factor)))
            g = max(0, min(255, int(int(s[2:4], 16) * factor)))
            b = max(0, min(255, int(int(s[4:6], 16) * factor)))
            return f"#{r:02x}{g:02x}{b:02x}"
        except ValueError:
            pass
    return hex_color


def _setup_extra_css(theme: dict[str, str]) -> str:
    is_light = str(theme.get("mode", "dark")).lower() == "light"
    g = 0.55 if is_light else 1.0
    accent = theme["accent"]
    muted = theme["muted"]
    green = theme["green"]
    red = theme["red"]
    bright = theme["bright_foreground"]
    dim = theme["dark_foreground"]
    dark_bg = theme["dark_background"]
    raw_warn = theme.get("yellow", "#e0af68")
    warn = _darken_hex(raw_warn, 0.75) if is_light else raw_warn

    return f"""
.fogg-ok {{ color: {green}; font-weight: 700; }}
.fogg-warn {{ color: {warn}; font-weight: 700; }}
.fogg-err {{ color: {red}; font-weight: 700; }}
.fogg-opt {{ color: {dim}; font-weight: 600; }}
.fogg-code {{ font-family: monospace; font-size: 12px; padding: 10px 12px; border-radius: 8px; background-color: {dark_bg}; }}

.fogg-status-glyph {{ font-size: 14px; min-width: 18px; }}
.fogg-status-pending {{ color: {dim}; }}
.fogg-status-ok {{ color: {green}; font-weight: 700; }}
.fogg-status-warn {{ color: {warn}; font-weight: 700; }}

.fogg-keycap {{ font-family: monospace; font-weight: 700; font-size: 12px; padding: 3px 8px; border-radius: 6px; background-color: {dark_bg}; border: 1px solid alpha({muted}, 0.70); border-bottom-width: 2px; color: {bright}; }}
.fogg-keycap.held {{ background-color: alpha({accent}, {0.25 * g:.2f}); border-color: {accent}; color: {accent}; }}

.fogg-pill-active {{ background-color: alpha({green}, {0.18 * g:.2f}); color: {green}; }}

.fogg-setup-footer {{ background-color: {dark_bg}; border-top: 1px solid alpha({muted}, 0.42); padding: 10px 16px; }}
.fogg-trace {{ font-family: monospace; font-size: 11.5px; color: {dim}; }}
.fogg-trace.live {{ color: {accent}; }}
.fogg-trace.ok {{ color: {green}; }}
.fogg-trace.err {{ color: {red}; }}
"""


# --------------------------------------------------------------- GTK 4 App --


def run_app(argv: list[str]) -> int:
    import gi
    for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1")):
        gi.require_version(ns, ver)
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    class FoggSetupWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app, title="Set up Fogg")
            self.fogg = load_fogg()
            self.cfg = self.fogg.load_config()
            self._css_provider = Gtk.CssProvider()
            self._readiness_info: dict[str, Any] = {}
            self._readiness_summary: list[dict[str, Any]] = []
            self._svc_subrows: list[Adw.ActionRow] = []
            self._svc_row_widgets: dict[str, tuple[Adw.ActionRow, Gtk.Button | None]] = {}
            self._active_status: dict[str, str] = {}
            self._row_errors: dict[str, str] = {}
            self._claude_signing_in = False
            self._initial_sync_done = False
            self._collapse_svc_when_ok = False
            self._floated_once = False
            self._model_syncing = False
            self._model_test_failed = False
            self._saved_fade_id = 0
            self._cfg_reload_id = 0
            self._last_heartbeat_at = 0.0
            self._last_followup_seen = 0.0
            self._prev_stage = ""
            self._config_monitor = None
            self._theme_monitor = None
            self._cmd_monitor = None

            self.tracker = SetupTracker()
            detected_key = detect_hyprland_talk_key()
            if detected_key:
                self.tracker.set_talk_key(detected_key)
                self.tracker.binding_ok = True
            else:
                self.tracker.binding_ok = check_hyprland_binding()

            self.ipc = WizardIPC(self.fogg.RUN)
            self.log_tail = LogTail(self.fogg.LOG, start_at_end=True)
            self.cmd_tail = self.ipc.command_tail(start_at_end=True)

            self.set_default_size(*SETUP_DEFAULT_SIZE)
            self.set_size_request(*SETUP_MIN_SIZE)
            self._apply_theme()
            self._build_ui()
            self._watch_files()
            bind_close_shortcuts(self, Gdk, Gtk)
            self.connect("map", self._on_mapped)
            self.connect("close-request", self._on_close_request)

            self._poll_id = GLib.timeout_add(140, self._on_runtime_poll)
            self._refresh_readiness_async()
            self._write_ipc_state()

        def _on_mapped(self, _win) -> None:
            if self._floated_once:
                return
            self._floated_once = True
            threading.Thread(
                target=float_center_on_hyprland,
                args=(self.fogg, "dev.fogg.Setup", *SETUP_DEFAULT_SIZE),
                daemon=True,
            ).start()

        # -- theme & file watchers --

        def _apply_theme(self) -> None:
            apply_gtk_theme(Adw, Gdk, Gtk, self._css_provider, _setup_extra_css)

        def _watch_files(self) -> None:
            try:
                user_cfg = self.fogg.user_config_path(create=False)
                cfg_dir = os.path.dirname(os.path.abspath(user_cfg))
                cfg_name = os.path.basename(user_cfg)
                os.makedirs(cfg_dir, exist_ok=True)
                self._config_monitor = Gio.File.new_for_path(cfg_dir).monitor_directory(
                    Gio.FileMonitorFlags.NONE, None
                )

                def _on_cfg(_mon, f1, f2, _ev):
                    names = {f.get_basename() for f in (f1, f2) if f is not None}
                    if cfg_name not in names:
                        return
                    if self._cfg_reload_id:
                        GLib.source_remove(self._cfg_reload_id)
                    self._cfg_reload_id = GLib.timeout_add(120, self._reload_config_into_ui)

                self._config_monitor.connect("changed", _on_cfg)
            except Exception:
                pass
            try:
                theme_dir = os.path.dirname(THEME_COLORS_PATH)
                if os.path.isdir(theme_dir):
                    self._theme_monitor = Gio.File.new_for_path(theme_dir).monitor_directory(
                        Gio.FileMonitorFlags.NONE, None
                    )
                    self._theme_monitor.connect("changed", lambda *_a: GLib.idle_add(self._apply_theme))
            except Exception:
                pass
            try:
                os.makedirs(self.fogg.RUN, exist_ok=True)
                self._cmd_monitor = Gio.File.new_for_path(self.ipc.cmd_path).monitor_file(
                    Gio.FileMonitorFlags.NONE, None
                )
                self._cmd_monitor.connect("changed", lambda *_a: GLib.idle_add(self._poll_commands))
            except Exception:
                pass

        def _reload_config_into_ui(self) -> bool:
            self._cfg_reload_id = 0
            try:
                self.cfg = self.fogg.load_config()
                self._sync_model_ui()
                self._sync_voice_setup_rows()
            except Exception:
                pass
            return False

        # -- UI construction --

        def _build_ui(self) -> None:
            toolbar = Adw.ToolbarView()

            header = Adw.HeaderBar()
            sub = "Dev sandbox" if getattr(self.fogg, "IS_DEV_SANDBOX", False) else ""
            header.set_title_widget(Adw.WindowTitle(title="Set up Fogg", subtitle=sub))

            recheck_btn = Gtk.Button(
                icon_name="view-refresh-symbolic",
                tooltip_text="Re-check services and bindings",
            )
            recheck_btn.add_css_class("flat")
            recheck_btn.connect("clicked", lambda _b: self._refresh_readiness_async())
            header.pack_end(recheck_btn)

            self._saved_lbl = Gtk.Label(label="", opacity=0.0)
            self._saved_lbl.add_css_class("fogg-saved-badge")
            header.pack_end(self._saved_lbl)
            toolbar.add_top_bar(header)

            page = Adw.PreferencesPage()
            page.add(self._build_ready_group())
            page.add(self._build_voice_setup_group())
            toolbar.set_content(page)

            toolbar.add_bottom_bar(self._build_footer())
            self.set_content(toolbar)

            self._sync_model_ui()
            self._sync_voice_setup_rows()
            self._set_idle_trace()

        def _make_glyph(self, text: str = "◌", kind: str = "pending") -> Gtk.Label:
            lbl = Gtk.Label(label=text, valign=Gtk.Align.CENTER)
            lbl.add_css_class("fogg-status-glyph")
            lbl.add_css_class(f"fogg-status-{kind}")
            return lbl

        def _set_glyph(self, lbl: Gtk.Label, kind: str) -> None:
            for cls in ("fogg-status-pending", "fogg-status-ok", "fogg-status-warn"):
                lbl.remove_css_class(cls)
            glyph_map = {"ok": "✓", "warn": "!", "pending": "◌"}
            lbl.set_label(glyph_map.get(kind, "◌"))
            lbl.add_css_class(f"fogg-status-{kind}")

        # -- Group 1: Ready (minimal prerequisites) --

        def _build_ready_group(self) -> Adw.PreferencesGroup:
            group = Adw.PreferencesGroup(title="Ready")

            # 1. Services
            self._svc_exp = Adw.ExpanderRow(title="Services", subtitle="Checking…")
            self._svc_glyph = self._make_glyph("◌", "pending")
            self._svc_exp.add_prefix(self._svc_glyph)
            self._fix_btn = Gtk.Button(label="Start", valign=Gtk.Align.CENTER, visible=False)
            self._fix_btn.add_css_class("suggested-action")
            self._fix_btn.connect("clicked", lambda _b: self._run_fix_all())
            self._svc_exp.add_suffix(self._fix_btn)
            group.add(self._svc_exp)

            # 2. Talk key
            use_lua = os.path.isfile(HYPR_BINDINGS_LUA_PATH)
            self._bind_target_label = "bindings.lua" if use_lua else "bindings.conf"
            self._key_exp = Adw.ExpanderRow(
                title="Talk key",
                subtitle="Hold to talk, tap to latch" if self.tracker.binding_ok else f"Not bound in {self._bind_target_label}",
            )
            self._key_glyph = self._make_glyph("✓" if self.tracker.binding_ok else "!", "ok" if self.tracker.binding_ok else "warn")
            self._key_exp.add_prefix(self._key_glyph)

            self._keycaps_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)
            self._keycaps: list[Gtk.Label] = []
            self._key_exp.add_suffix(self._keycaps_box)

            self._bind_btn = Gtk.Button(label="Bind Alt", valign=Gtk.Align.CENTER, visible=not self.tracker.binding_ok)
            self._bind_btn.add_css_class("suggested-action")
            self._bind_btn.connect("clicked", lambda _b: self._run_install_key())
            self._key_exp.add_suffix(self._bind_btn)

            snippet = (hyprland_lua_binding_snippet() if use_lua else hyprland_binding_snippet()).strip()
            sbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
            slbl = Gtk.Label(label=snippet, xalign=0, selectable=True)
            slbl.add_css_class("fogg-code")
            sbox.append(slbl)
            cbtn = Gtk.Button(label="Copy snippet", halign=Gtk.Align.START)
            cbtn.connect("clicked", lambda _b: self._copy_text(snippet))
            sbox.append(cbtn)
            self._key_exp.add_row(Adw.PreferencesRow(child=sbox, activatable=False))
            self._rebuild_keycaps()
            group.add(self._key_exp)

            # 3. Model
            self._model_exp = Adw.ExpanderRow(title="Model", subtitle="")
            self._model_glyph = self._make_glyph("◌", "pending")
            self._model_exp.add_prefix(self._model_glyph)

            self._claude_login_btn = Gtk.Button(label="Sign in", valign=Gtk.Align.CENTER, visible=False)
            self._claude_login_btn.add_css_class("suggested-action")
            self._claude_login_btn.connect("clicked", lambda _b: self._run_claude_login())
            self._model_exp.add_suffix(self._claude_login_btn)

            self._prov_opts = [(s["label"], s["id"]) for s in self.fogg.provider_list()]
            self._prov_row = Adw.ComboRow(
                title="Provider",
                model=Gtk.StringList.new([lbl for lbl, _ in self._prov_opts]),
            )
            self._prov_row.connect("notify::selected", self._on_prov_changed)
            self._model_exp.add_row(self._prov_row)

            self._preset_opts: list[tuple[str, str]] = []
            self._preset_row = Adw.ComboRow(title="Model")
            self._preset_row.connect("notify::selected", self._on_preset_changed)
            self._model_exp.add_row(self._preset_row)

            self._custom_model_row = Adw.EntryRow(title="Custom model ID", show_apply_button=True, visible=False)
            self._custom_model_row.connect("apply", lambda _r: self._save_model_fields())
            self._model_exp.add_row(self._custom_model_row)

            self._endpoint_row = Adw.EntryRow(title="Endpoint URL", show_apply_button=True, visible=False)
            self._endpoint_row.connect("apply", lambda _r: self._save_model_fields())
            self._model_exp.add_row(self._endpoint_row)

            self._api_key_row = Adw.PasswordEntryRow(title="API Key", show_apply_button=True, visible=False)
            self._api_key_badge = Gtk.Label(valign=Gtk.Align.CENTER)
            self._api_key_badge.add_css_class("fogg-value-pill")
            self._api_key_row.add_suffix(self._api_key_badge)
            self._api_key_row.connect("apply", lambda _r: self._save_api_key())
            self._model_exp.add_row(self._api_key_row)

            self._test_model_row = Adw.ActionRow(title="Connection", subtitle="Verify routing with this provider")
            tbtn = Gtk.Button(label="Test", valign=Gtk.Align.CENTER)
            tbtn.connect("clicked", lambda _b: self._test_model())
            self._test_model_row.add_suffix(tbtn)
            self._model_exp.add_row(self._test_model_row)

            group.add(self._model_exp)
            return group

        def _rebuild_keycaps(self) -> None:
            child = self._keycaps_box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                self._keycaps_box.remove(child)
                child = nxt
            self._keycaps.clear()
            if self.tracker.binding_ok:
                for name in self.tracker.talk_key_parts:
                    kc = Gtk.Label(label=name)
                    kc.add_css_class("fogg-keycap")
                    self._keycaps_box.append(kc)
                    self._keycaps.append(kc)

        # -- Group 2: Set up with Fogg (actual Fogg voice usage!) --

        def _build_voice_setup_group(self) -> Adw.PreferencesGroup:
            self._voice_group = Adw.PreferencesGroup(title="Set up with Fogg")
            self._setup_rows: dict[str, dict[str, Any]] = {}
            for item in SETUP_ITEMS:
                row = Adw.ActionRow(
                    title=html.escape(item.title),
                    subtitle=html.escape(self.tracker.prompt_for(item.id)),
                )
                glyph = self._make_glyph("◌", "pending")
                row.add_prefix(glyph)

                pill = Gtk.Label(label="", valign=Gtk.Align.CENTER)
                pill.add_css_class("fogg-value-pill")
                row.add_suffix(pill)

                self._voice_group.add(row)
                self._setup_rows[item.id] = {
                    "row": row,
                    "glyph": glyph,
                    "pill": pill,
                }
            return self._voice_group

        def _sync_voice_setup_rows(self) -> None:
            if self.tracker.binding_ok:
                self._voice_group.set_description(
                    f"Hold {self.tracker.talk_key_label} and speak — your settings update live."
                )
            else:
                self._voice_group.set_description("Bind your talk key above, then speak to Fogg to set it up.")

            vs = self.fogg.voice_settings(self.cfg)
            voice_on = bool(self.fogg.voice_enabled(self.cfg))
            spk = self.fogg.voice_speaker_label(vs.get("speaker", "af_bella"))
            spd = float(vs.get("speed", 1.25))
            prov = self.fogg.provider_of(self.cfg)
            ps = self.fogg.provider_settings(self.cfg, prov)
            spec = self.fogg.provider_spec(prov)
            music_lbl = self.fogg.music_player_label(self.fogg.music_player_of(self.cfg))

            pills = {
                "voice": f"{spk} · {spd:g}×" if voice_on else "Muted",
                "model": f"{spec['short_label']} · {ps['model']}",
                "music": music_lbl,
                "wake": 'On · "Fogg"' if self.tracker.wake_active else "Off",
            }
            for item in SETUP_ITEMS:
                info = self._setup_rows[item.id]
                done_detail = self.tracker.done.get(item.id, "")
                info["pill"].set_label(pills[item.id])
                if done_detail or (item.id == "wake" and self.tracker.wake_active):
                    info["pill"].add_css_class("fogg-pill-active")
                else:
                    info["pill"].remove_css_class("fogg-pill-active")

                if done_detail:
                    self._set_glyph(info["glyph"], "ok")
                    info["row"].set_subtitle(html.escape(done_detail))
                else:
                    self._set_glyph(info["glyph"], "pending")
                    info["row"].set_subtitle(html.escape(self.tracker.prompt_for(item.id)))

        # -- Footer --

        def _build_footer(self) -> Gtk.Widget:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.add_css_class("fogg-setup-footer")

            self._trace_lbl = Gtk.Label(label="", xalign=0, ellipsize=3, single_line_mode=True)
            self._trace_lbl.add_css_class("fogg-trace")
            box.append(self._trace_lbl)

            btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            settings_btn = Gtk.Button(label="Settings…")
            settings_btn.add_css_class("flat")
            settings_btn.connect("clicked", lambda _b: run_bg([FOGG_BIN, "settings"]))
            btns.append(settings_btn)

            btns.append(Gtk.Box(hexpand=True))

            done_btn = Gtk.Button(label="Done")
            done_btn.add_css_class("suggested-action")
            done_btn.connect("clicked", lambda _b: self._finish_and_close())
            btns.append(done_btn)

            box.append(btns)
            return box

        # -- Model inline controls --

        def _current_provider_ready(self) -> bool:
            prov = self.fogg.provider_of(self.cfg)
            if self._model_test_failed:
                return False
            if prov == "claude":
                if "claude_logged_in" in self._readiness_info:
                    return bool(self._readiness_info.get("claude_installed") and self._readiness_info.get("claude_logged_in"))
                if "claude_installed" in self._readiness_info:
                    return bool(self._readiness_info["claude_installed"])
                return bool(shutil.which(self.fogg.claude_command(self.cfg)[0]))
            ks = self.fogg.provider_key_status(self.cfg, prov)
            return bool(ks["configured"] or not ks["needs_key"])

        def _sync_model_ui(self, override_prov: str = "") -> None:
            self._model_syncing = True
            try:
                prov = override_prov or self.fogg.provider_of(self.cfg)
                spec = self.fogg.provider_spec(prov)
                ps = self.fogg.provider_settings(self.cfg, prov)
                ks = self.fogg.provider_key_status(self.cfg, prov)

                p_idx = next((i for i, (_, pid) in enumerate(self._prov_opts) if pid == prov), 0)
                if self._prov_row.get_selected() != p_idx:
                    self._prov_row.set_selected(p_idx)

                presets = list(spec["presets"]) + [("Custom…", "__custom__")]
                self._preset_opts = presets
                self._preset_row.set_model(Gtk.StringList.new([lbl for lbl, _ in presets]))
                cur_m = ps["model"]
                m_idx = next((i for i, (_, mid) in enumerate(presets) if mid == cur_m), len(presets) - 1)
                self._preset_row.set_selected(m_idx)
                is_custom = presets[m_idx][1] == "__custom__"
                self._custom_model_row.set_visible(is_custom)
                if not self._custom_model_row.has_focus():
                    self._custom_model_row.set_text(cur_m)

                show_ep = prov in ("local", "openai")
                self._endpoint_row.set_visible(show_ep)
                if show_ep and not self._endpoint_row.has_focus():
                    self._endpoint_row.set_text(ps["endpoint"])

                self._api_key_row.set_visible(prov != "claude")
                if prov != "claude":
                    self._api_key_row.set_title(f"{spec['short_label']} API Key")
                    self._api_key_badge.set_text(
                        f"Saved · {ks['masked']}" if ks["configured"] else ("Not set" if ks["needs_key"] else "Optional")
                    )

                claude_installed = bool(
                    self._readiness_info["claude_installed"]
                    if "claude_installed" in self._readiness_info
                    else shutil.which(self.fogg.claude_command(self.cfg)[0])
                )
                claude_auth_known = "claude_logged_in" in self._readiness_info
                claude_logged_in = bool(self._readiness_info.get("claude_logged_in", True))

                if prov == "claude":
                    ready = claude_installed and claude_logged_in and not self._model_test_failed
                else:
                    ready = (bool(ks["configured"] or not ks["needs_key"]) and not self._model_test_failed) if not override_prov else bool(ks["configured"] or not ks["needs_key"])

                show_login = (prov == "claude" and claude_installed and claude_auth_known and not claude_logged_in)
                self._claude_login_btn.set_visible(show_login)
                self._claude_login_btn.set_sensitive(not self._claude_signing_in)
                self._claude_login_btn.set_label("Signing in…" if self._claude_signing_in else "Sign in")

                if prov == "claude" and not claude_auth_known and claude_installed:
                    self._set_glyph(self._model_glyph, "pending")
                    self._model_exp.set_subtitle(html.escape(f"{spec['label']} · Checking sign-in…"))
                elif ready:
                    self._set_glyph(self._model_glyph, "ok")
                    self._model_exp.set_subtitle(html.escape(f"{spec['label']} · {cur_m}"))
                elif prov == "claude" and not claude_installed:
                    self._set_glyph(self._model_glyph, "warn")
                    self._model_exp.set_subtitle(html.escape(f"{spec['label']} · CLI not found"))
                elif prov == "claude" and not claude_logged_in:
                    self._set_glyph(self._model_glyph, "warn")
                    sub_txt = "Signing in…" if self._claude_signing_in else "Not signed in · sign in or choose another provider"
                    self._model_exp.set_subtitle(html.escape(f"{spec['label']} · {sub_txt}"))
                elif prov == "claude":
                    self._set_glyph(self._model_glyph, "warn")
                    self._model_exp.set_subtitle(html.escape(f"{spec['label']} · Connection failed"))
                else:
                    self._set_glyph(self._model_glyph, "warn")
                    self._model_exp.set_subtitle(html.escape(f"{spec['label']} · Needs API key"))
            finally:
                self._model_syncing = False

        def _selected_provider(self) -> str:
            idx = self._prov_row.get_selected()
            return self._prov_opts[idx][1] if 0 <= idx < len(self._prov_opts) else self.fogg.provider_of(self.cfg)

        def _on_prov_changed(self, _row, _p) -> None:
            if self._model_syncing:
                return
            prov = self._selected_provider()
            self._model_test_failed = False
            self._sync_model_ui(override_prov=prov)
            self._save_model_fields()

        def _on_preset_changed(self, _row, _p) -> None:
            if self._model_syncing:
                return
            idx = self._preset_row.get_selected()
            if 0 <= idx < len(self._preset_opts):
                mid = self._preset_opts[idx][1]
                is_custom = mid == "__custom__"
                self._custom_model_row.set_visible(is_custom)
                if is_custom:
                    self._custom_model_row.grab_focus()
                else:
                    self._custom_model_row.set_text(mid)
                    self._save_model_fields()

        def _save_model_fields(self) -> None:
            prov = self._selected_provider()
            idx = self._preset_row.get_selected()
            preset_mid = self._preset_opts[idx][1] if 0 <= idx < len(self._preset_opts) else "__custom__"
            model_id = self._custom_model_row.get_text().strip() if preset_mid == "__custom__" else preset_mid
            form: dict[str, Any] = {"provider": prov}
            if model_id:
                form["model_id"] = model_id
            if prov in ("local", "openai") and self._endpoint_row.get_text().strip():
                form["model_endpoint"] = self._endpoint_row.get_text().strip()
            updates = collect_onboarding_updates(form)
            try:
                self.fogg.update_config(updates)
                self.cfg = self.fogg.load_config()
                self._sync_model_ui()
                self._sync_voice_setup_rows()
                self._show_saved("Saved ✓")
            except Exception as e:
                self._show_saved(f"Error: {e}")

        def _save_api_key(self) -> None:
            prov = self._selected_provider()
            key = self._api_key_row.get_text().strip()
            if not key or prov == "claude":
                return
            try:
                self.fogg.set_provider_api_key(prov, key)
                self._api_key_row.set_text("")
                self._model_test_failed = False
                self._sync_model_ui()
                self._show_saved("API key saved ✓")
            except Exception as e:
                self._show_saved(f"Error: {e}")

        def _test_model(self) -> None:
            self._save_model_fields()
            if self._api_key_row.get_visible() and self._api_key_row.get_text().strip():
                self._save_api_key()
            self._test_model_row.set_subtitle("Testing…")

            def _worker() -> None:
                try:
                    r = subprocess.run([FOGG_BIN, "model", "test"], capture_output=True, text=True, timeout=25)
                    lines = (r.stdout or r.stderr or "").strip().splitlines()
                    msg = (lines[0] if lines else ("OK" if r.returncode == 0 else "Model test failed"))[:140]
                    GLib.idle_add(self._on_model_test_done, r.returncode == 0, msg)
                except Exception as e:
                    GLib.idle_add(self._on_model_test_done, False, str(e)[:140])

            threading.Thread(target=_worker, daemon=True).start()

        def _on_model_test_done(self, ok: bool, line: str) -> bool:
            self._model_test_failed = not ok
            self._test_model_row.set_subtitle(html.escape(line))
            self._sync_model_ui()
            if ok:
                self._show_saved("Model OK ✓")
            return False

        # -- Readiness & actions --

        def _refresh_readiness_async(self) -> None:
            def _worker() -> None:
                info = self.fogg.system_readiness(self.cfg)
                detected_key = detect_hyprland_talk_key()
                bind_ok = (detected_key is not None) or check_hyprland_binding()
                rows = summarize_readiness(info, overlay_unit=self.fogg.UNIT)
                GLib.idle_add(self._populate_readiness, rows, info, bind_ok, detected_key)

            threading.Thread(target=_worker, daemon=True).start()

        def _populate_readiness(
            self,
            rows: list[dict[str, Any]],
            info: dict[str, Any],
            bind_ok: bool,
            detected_key: tuple[str, ...] | None,
        ) -> bool:
            self._readiness_info = info or {}
            self._readiness_summary = list(rows)

            self.tracker.binding_ok = bool(bind_ok)
            if detected_key:
                self.tracker.set_talk_key(detected_key)
            self._rebuild_keycaps()
            self._set_glyph(self._key_glyph, "ok" if bind_ok else "warn")
            if bind_ok:
                sub = "Verified · hold to talk, tap to latch" if self.tracker.talk_key_verified else "Hold to talk, tap to latch"
            else:
                sub = f"Not bound in {self._bind_target_label}"
            self._key_exp.set_subtitle(sub)
            self._bind_btn.set_visible(not bind_ok)

            for old in self._svc_subrows:
                self._svc_exp.remove(old)
            self._svc_subrows.clear()
            self._svc_row_widgets.clear()

            req_failing = [r for r in rows if r["required"] and not r["ok"] and r["argv"]]
            self.tracker.services_down = len(req_failing)
            any_busy = bool(self._active_status)
            self._fix_btn.set_visible(bool(req_failing))
            if req_failing:
                needs_install = any(r["action_label"] in ("Install", "Download") for r in req_failing)
                self._fix_btn.set_label("Working…" if any_busy else ("Install & Start" if needs_install else "Start"))
                self._fix_btn.set_sensitive(not any_busy)

            ordered = sorted(rows, key=lambda r: (0 if (r["required"] and not r["ok"]) else (1 if not r["ok"] else 2)))
            for row in ordered:
                rid = row["id"]
                title = row["title"]
                ok = bool(row["ok"])
                req = bool(row["required"])
                argv = list(row["argv"])
                action_lbl = str(row["action_label"] or "")
                if ok:
                    self._row_errors.pop(rid, None)

                active_line = self._active_status.get(rid)
                err_line = self._row_errors.get(rid) if not ok else ""
                if active_line:
                    detail = active_line
                elif err_line:
                    detail = f"Failed: {err_line}"
                else:
                    detail = row["detail"]

                subrow = Adw.ActionRow(title=html.escape(title), subtitle=html.escape(detail))
                if ok:
                    badge_txt, badge_cls = "OK", "fogg-ok"
                elif active_line:
                    badge_txt, badge_cls = "Working", "fogg-warn"
                elif err_line:
                    badge_txt, badge_cls = "Error", "fogg-err"
                elif not req:
                    badge_txt, badge_cls = "Optional", "fogg-opt"
                elif action_lbl in ("Install", "Download"):
                    badge_txt, badge_cls = "Missing", "fogg-warn"
                else:
                    badge_txt, badge_cls = "Off", "fogg-warn"

                badge = Gtk.Label(label=badge_txt, valign=Gtk.Align.CENTER)
                badge.add_css_class(badge_cls)
                subrow.add_suffix(badge)

                btn: Gtk.Button | None = None
                if not ok and argv:
                    lbl = "Working…" if active_line else ("Retry" if err_line else (action_lbl or "Start"))
                    btn = Gtk.Button(label=lbl, valign=Gtk.Align.CENTER)
                    btn.set_sensitive(not active_line)
                    if req and not active_line:
                        btn.add_css_class("suggested-action")
                    btn.connect("clicked", lambda _b, a=argv, t=title, i=rid: self._run_action_cmds([(a, t, i)]))
                    subrow.add_suffix(btn)

                self._svc_exp.add_row(subrow)
                self._svc_subrows.append(subrow)
                self._svc_row_widgets[rid] = (subrow, btn)

            voice_row = next((r for r in rows if r["id"] == "voice"), None)
            if not req_failing and info.get("wtype", True):
                self._set_glyph(self._svc_glyph, "ok")
                if voice_row and not voice_row["ok"]:
                    self._svc_exp.set_subtitle("Ready · local voice optional")
                else:
                    self._svc_exp.set_subtitle("All running")
                if (not self._initial_sync_done or self._collapse_svc_when_ok) and not any_busy:
                    self._svc_exp.set_expanded(False)
                    self._collapse_svc_when_ok = False
            elif req_failing:
                self._set_glyph(self._svc_glyph, "warn")
                if len(req_failing) == 1 and req_failing[0]["id"] == "stt":
                    self._svc_exp.set_subtitle(
                        "Speech recognition needs install"
                        if req_failing[0]["action_label"] in ("Install", "Download")
                        else "Speech recognition stopped"
                    )
                else:
                    n = len(req_failing)
                    needs_inst = any(r["action_label"] in ("Install", "Download") for r in req_failing)
                    self._svc_exp.set_subtitle(
                        f"{n} {'service needs' if n == 1 else 'services need'} setup"
                        if needs_inst
                        else f"{n} {'service' if n == 1 else 'services'} stopped"
                    )
                if not self._initial_sync_done:
                    self._svc_exp.set_expanded(True)
            else:
                self._set_glyph(self._svc_glyph, "warn")
                self._svc_exp.set_subtitle("Missing wtype")

            self.tracker.wake_active = bool(info.get("wake_active"))
            self._sync_model_ui()
            if not self._initial_sync_done:
                self._initial_sync_done = True
                if not self._current_provider_ready():
                    self._model_exp.set_expanded(True)

            self._sync_voice_setup_rows()
            self._write_ipc_state()
            return False

        def _update_row_progress(self, row_id: str, text: str) -> bool:
            self._active_status[row_id] = text
            pair = self._svc_row_widgets.get(row_id)
            if pair is not None:
                subrow, btn = pair
                subrow.set_subtitle(html.escape(text))
                if btn is not None:
                    btn.set_sensitive(False)
                    btn.set_label("Working…")
            self._set_trace(text, "live")
            return False

        def _run_fix_all(self) -> None:
            tasks = [
                (list(r["argv"]), str(r["title"]), str(r["id"]))
                for r in self._readiness_summary
                if r["required"] and not r["ok"] and r["argv"]
            ]
            if not tasks:
                return
            self._collapse_svc_when_ok = True
            self._run_action_cmds(tasks)

        def _run_action_cmds(self, tasks: list[tuple[list[str], str, str]]) -> None:
            pending = [(argv, label, rid) for argv, label, rid in tasks if rid not in self._active_status]
            if not pending:
                return
            for _argv, label, rid in pending:
                self._row_errors.pop(rid, None)
                self._update_row_progress(rid, f"Starting {label}…")
            self._fix_btn.set_sensitive(False)

            def _worker() -> None:
                failures: list[tuple[str, str, str]] = []
                for argv, label, rid in pending:
                    last_line = ""
                    rc = 1
                    try:
                        proc = subprocess.Popen(
                            argv,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            text=True,
                            bufsize=1,
                        )
                        assert proc.stdout is not None
                        for raw in proc.stdout:
                            line = raw.strip()
                            if not line:
                                continue
                            last_line = line[:160]
                            GLib.idle_add(self._update_row_progress, rid, last_line)
                        rc = proc.wait()
                    except Exception as e:
                        last_line = str(e)[:160]
                        rc = 1
                    finally:
                        def _clear(r_id: str = rid, ok_flag: bool = (rc == 0), err_txt: str = last_line) -> bool:
                            self._active_status.pop(r_id, None)
                            if ok_flag:
                                self._row_errors.pop(r_id, None)
                            else:
                                self._row_errors[r_id] = err_txt or f"Exited with code {rc}"
                            return False
                        GLib.idle_add(_clear)
                    if rc != 0:
                        failures.append((rid, label, last_line or f"Exited with code {rc}"))

                def _finish() -> bool:
                    if failures:
                        _rid, label, err = failures[-1]
                        self._collapse_svc_when_ok = False
                        self._show_saved("Setup failed")
                        self._set_trace(f"! {label}: {err}", "err")
                    elif len(pending) == 1:
                        self._show_saved(f"{pending[0][1]} ready ✓")
                        self._set_trace(f"✓ {pending[0][1]} ready", "ok")
                    else:
                        self._show_saved("Services ready ✓")
                        self._set_trace("✓ Required services ready", "ok")
                    self._refresh_readiness_async()
                    return False

                GLib.idle_add(_finish)

            threading.Thread(target=_worker, daemon=True).start()

        def _run_claude_login(self) -> None:
            if self._claude_signing_in:
                return
            self._claude_signing_in = True
            self._sync_model_ui()
            self._set_trace("Opening terminal for Claude sign-in…", "live")

            def _worker() -> None:
                err = ""
                ok = False
                try:
                    r = subprocess.run(
                        [FOGG_BIN, "model", "login"],
                        capture_output=True,
                        text=True,
                    )
                    ok = (r.returncode == 0)
                    if not ok:
                        lines = [ln.strip() for ln in (r.stderr or r.stdout or "").splitlines() if ln.strip()]
                        err = (lines[-1][:140] if lines else f"Exited with code {r.returncode}")
                except Exception as e:
                    err = str(e)[:140]

                def _done() -> bool:
                    self._claude_signing_in = False
                    if ok:
                        self._model_test_failed = False
                        self._show_saved("Claude signed in ✓")
                        self._set_trace("✓ Signed in to Claude", "ok")
                    else:
                        self._show_saved("Sign-in failed")
                        self._set_trace(f"! Claude sign-in: {err}", "err")
                    self._refresh_readiness_async()
                    return False

                GLib.idle_add(_done)

            threading.Thread(target=_worker, daemon=True).start()

        def _run_install_key(self) -> None:
            def _worker() -> None:
                try:
                    self.fogg.ensure_plugin_integration()
                except Exception:
                    pass
                try:
                    res = install_hyprland_binding()
                    if res.get("reload_error"):
                        GLib.idle_add(self._show_saved, "Reload failed")
                        GLib.idle_add(self._set_trace, f"! Talk key saved, but hyprctl reload failed: {res['reload_error']}", "err")
                    else:
                        msg = "Talk key already bound" if res.get("already_present") else "Talk key bound ✓"
                        GLib.idle_add(self._show_saved, msg)
                        GLib.idle_add(self._set_trace, f"✓ {msg}", "ok")
                except Exception as e:
                    GLib.idle_add(self._show_saved, "Bind failed")
                    GLib.idle_add(self._set_trace, f"! Could not bind talk key: {e}", "err")
                GLib.idle_add(self._refresh_readiness_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _copy_text(self, text: str) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
                self._show_saved("Copied ✓")

        # -- Trace & badges --

        def _show_saved(self, text: str = "Saved ✓") -> None:
            if self._saved_fade_id:
                GLib.source_remove(self._saved_fade_id)
                self._saved_fade_id = 0
            self._saved_lbl.set_label(text)
            self._saved_lbl.set_opacity(1.0)
            self._saved_fade_id = GLib.timeout_add(2000, self._fade_saved)

        def _fade_saved(self) -> bool:
            self._saved_fade_id = 0
            self._saved_lbl.set_opacity(0.0)
            return False

        def _set_trace(self, text: str, kind: str = "idle") -> None:
            self._trace_lbl.set_label(text)
            for cls in ("live", "ok", "err"):
                self._trace_lbl.remove_css_class(cls)
            if kind in ("live", "ok", "err"):
                self._trace_lbl.add_css_class(kind)

        def _set_idle_trace(self) -> None:
            key = self.tracker.talk_key_label
            self._set_trace(f'Tap {key} to latch · Double-tap to mute · Say "close setup" when done')

        # -- 140 ms runtime poll (observes real Fogg usage live!) --

        def _on_runtime_poll(self) -> bool:
            now = time.monotonic()
            f = self.fogg

            self._poll_commands()

            rec = bool(f.read("recording"))
            awake = bool(f.read("awake"))
            followup = os.path.exists(f.path("followup"))
            stage = f.read("stage") or ""
            stage_heard = f.read("stage_heard") or ""

            if followup:
                self._last_followup_seen = now

            for kc in self._keycaps:
                if rec:
                    kc.add_css_class("held")
                else:
                    kc.remove_css_class("held")

            if (rec or awake) and stage_heard:
                self._set_trace(f'Listening… "{stage_heard}"', "live")
            elif rec or awake:
                self._set_trace("Listening…", "live")
            elif stage.startswith("deciding"):
                self._set_trace(f'Thinking… "{stage_heard}"' if stage_heard else "Thinking…", "live")

            entries = self.log_tail.poll()
            for raw in entries:
                fu_recent = (now - self._last_followup_seen) <= 3.0
                turn = normalize_entry(raw, followup_seen_recently=fu_recent)
                res = self.tracker.feed(turn)
                if not res:
                    continue
                trace = res.get("trace")
                if trace is not None:
                    heard_part = f'Heard "{trace.heard}" → ' if trace.heard else ""
                    prefix = "✓ " if trace.status == "ok" else ("! " if trace.status == "err" else "")
                    self._set_trace(f"{prefix}{heard_part}{trace.action}", trace.status)
                if res.get("model_error"):
                    self._model_test_failed = True
                    self._sync_model_ui()
                    self._model_exp.set_expanded(True)
                else:
                    self.cfg = self.fogg.load_config()
                    self._sync_model_ui()
                    self._sync_voice_setup_rows()
                    if self.tracker.talk_key_verified and self.tracker.binding_ok:
                        self._key_exp.set_subtitle("Verified · hold to talk, tap to latch")
                    if res.get("wake_changed") or res.get("refresh_readiness"):
                        self._refresh_readiness_async()
                self._write_ipc_state()

            if self._prev_stage and not stage and not entries and not rec and not awake:
                if (self._trace_lbl.get_label() or "").startswith(("Listening", "Thinking")):
                    self._set_idle_trace()
            self._prev_stage = stage

            if (now - self._last_heartbeat_at) >= 2.0:
                self._last_heartbeat_at = now
                self._write_ipc_state()

            return True

        def _poll_commands(self) -> bool:
            for item in self.cmd_tail.poll():
                cmd = str(item.get("command") or "").strip().lower()
                if cmd == "open":
                    self.present()
                elif cmd == "fix":
                    self._run_fix_all()
                elif cmd == "recheck":
                    self._refresh_readiness_async()
                elif cmd == "install_key":
                    self._run_install_key()
                elif cmd in ("close", "finish"):
                    self._finish_and_close()
            return False

        def _write_ipc_state(self) -> None:
            try:
                self.ipc.write_state(self.tracker.state_snapshot())
            except OSError:
                pass

        def _finish_and_close(self) -> None:
            try:
                if self._api_key_row.get_visible() and self._api_key_row.get_text().strip():
                    self._save_api_key()
                if self._custom_model_row.get_visible() or self._endpoint_row.get_visible():
                    self._save_model_fields()
                self.fogg.mark_onboarding_completed({"mode": "gui", "setup": self.tracker.summary()})
            except Exception:
                pass
            self.close()

        def _on_close_request(self, _win) -> bool:
            if self._poll_id:
                GLib.source_remove(self._poll_id)
                self._poll_id = 0
            if self._cfg_reload_id:
                GLib.source_remove(self._cfg_reload_id)
                self._cfg_reload_id = 0
            if self._saved_fade_id:
                GLib.source_remove(self._saved_fade_id)
                self._saved_fade_id = 0
            self.ipc.clear_state()
            return False

    class FoggSetupApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id="dev.fogg.Setup")
            self._win: FoggSetupWindow | None = None

        def do_activate(self) -> None:
            if self._win is None:
                self._win = FoggSetupWindow(self)
                self._win.connect("destroy", lambda _w: setattr(self, "_win", None))
            self._win.present()

    return FoggSetupApp().run([argv[0]])


def main() -> int:
    return run_app(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
