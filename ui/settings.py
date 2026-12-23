#!/usr/bin/env python3
"""Graphical Settings window for fogg (GTK 4 + Libadwaita, Omarchy-themed)."""

import html
import os
import shlex
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import (  # noqa: E402
    DEFAULT_THEME,
    FOGG_BIN,
    THEME_COLORS_PATH,
    apply_gtk_theme,
    bind_close_shortcuts,
    build_t3_action_argv,
    build_theme_css,
    detect_hyprland_hotkeys,
    disable_scroll_wheel,
    float_center_on_hyprland,
    format_t3_connect_summary,
    format_t3_status_summary,
    load_fogg,
    open_url,
    parse_hex_rgb,
    read_omarchy_theme,
    run_bg,
    service_active,
)

VOICE_SPEAKERS = [
    (
        f"{s['id']} · Kokoro {s['region']} {s['gender']}" + (" (Default)" if s.get("flagship") else ""),
        s["id"],
    )
    for s in load_fogg().VOICE_SPEAKER_CATALOG
]
VOICE_BACKENDS = [
    ("Auto (ONNX on CPU if installed)", "auto"),
    ("ONNX (CPU, fast & 0 VRAM)", "onnx"),
    ("PyTorch (CUDA / CPU)", "pytorch"),
]
EFFORT_OPTS = [("Low", "low"), ("Medium", "medium"), ("High", "high")]
GPU_IDLE_UNLOAD_OPTIONS = [
    ("1 minute", 60),
    ("2 minutes", 120),
    ("5 minutes", 300),
    ("10 minutes", 600),
    ("15 minutes", 900),
    ("30 minutes", 1800),
    ("Never", 0),
]


def format_gpu_idle_label(seconds: int) -> str:
    sec = max(0, int(round(float(seconds))))
    if sec == 0:
        return "Never"
    if sec % 3600 == 0:
        h = sec // 3600
        return f"{h} hour" if h == 1 else f"{h} hours"
    if sec % 60 == 0:
        m = sec // 60
        return f"{m} minute" if m == 1 else f"{m} minutes"
    return f"{sec} seconds"

SETTINGS_DEFAULT_SIZE = (880, 620)
SETTINGS_MIN_SIZE = (320, 360)
SETTINGS_COLLAPSE_BREAKPOINT = "max-width: 680sp"

SETTINGS_PAGES = (
    ("voice", "Voice & Audio", "audio-speakers-symbolic"),
    ("listening", "Listening", "audio-input-microphone-symbolic"),
    ("model", "Model & Agent", "system-run-symbolic"),
    ("overlay", "Overlay", "preferences-desktop-display-symbolic"),
    ("system", "System", "preferences-system-symbolic"),
)

PAGE_SHORTCUTS = {
    "voice": "Ctrl+1",
    "listening": "Ctrl+2",
    "model": "Ctrl+3",
    "overlay": "Ctrl+4",
    "system": "Ctrl+5",
}

PAGE_ALIASES = {
    "voice": "voice", "tts": "voice", "audio": "voice",
    "sound": "voice", "sounds": "voice", "mute": "voice",
    "music": "voice", "music_player": "voice", "player": "voice", "media": "voice",
    "listening": "listening", "listen": "listening", "wake": "listening",
    "subtitles": "listening", "captions": "listening", "stt": "listening",
    "speech": "listening", "vocabulary": "listening", "vocab": "listening",
    "words": "listening", "mic": "listening", "microphone": "listening",
    "model": "model", "models": "model", "ai": "model", "llm": "model",
    "provider": "model", "harness": "model", "agent": "model", "tools": "model",
    "safety": "model", "confirm": "model", "confirmation": "model",
    "permissions": "model", "permission": "model", "permissionless": "model",
    "conversation": "model", "memory": "model", "followup": "model",
    "overlay": "overlay", "spark": "overlay", "bubble": "overlay",
    "appearance": "overlay", "keys": "overlay", "hotkeys": "overlay", "shortcuts": "overlay",
    "activation": "overlay", "button": "overlay",
    "system": "system", "evolve": "system", "upgrades": "system",
    "self-upgrades": "system", "preferences": "system", "learned": "system",
    "rules": "system", "services": "system",
}


def format_title_with_shortcut(
    title: str,
    shortcut: str | tuple[str, ...] | list[str] | None,
    *,
    already_escaped: bool = False,
) -> str:
    """Format a setting or nav title with inline monospace shortcut badge(s) in Pango markup."""
    esc_title = str(title or "") if already_escaped else html.escape(str(title or ""), quote=False)
    if not shortcut:
        return esc_title
    keys = (shortcut,) if isinstance(shortcut, str) else tuple(str(k).strip() for k in shortcut if str(k).strip())
    if not keys:
        return esc_title
    badges = " ".join(
        f'<span font_family="monospace" size="smaller" alpha="68%">[{html.escape(k, quote=False)}]</span>'
        for k in keys
    )
    return f"{esc_title}  {badges}"


def parse_shortcut_spec(spec: str) -> tuple[frozenset[str], str] | None:
    """Parse a shortcut string like 'Ctrl+Shift+M' or 'Alt+1' into (mods, normalized_key)."""
    parts = [p.strip() for p in str(spec or "").split("+") if p.strip()]
    if not parts:
        return None
    mods: set[str] = set()
    key = ""
    for i, part in enumerate(parts):
        low = part.lower()
        if i < len(parts) - 1 and low in ("ctrl", "control", "alt", "shift", "super"):
            mods.add("ctrl" if low == "control" else low)
        else:
            key = low
    if not key:
        return None
    return (frozenset(mods), key)


def resolve_page_id(name: str | None) -> str:
    """Resolve a page ID or legacy alias to one of the canonical SETTINGS_PAGES IDs."""
    key = str(name or "").strip().lower()
    return PAGE_ALIASES.get(key, "voice")


def provider_combo_options(include_inherit: bool = False) -> list[tuple[str, str]]:
    """Build (display_label, provider_id) dropdown options from providers.py."""
    import providers as fogg_providers
    opts = [(fogg_providers.PROVIDERS[pid]["label"], pid) for pid in fogg_providers.PROVIDER_ORDER]
    return ([("Inherit from [model]", "")] + opts) if include_inherit else opts


def fallback_provider_combo_options() -> list[tuple[str, str]]:
    """Build (display_label, value) dropdown options for [model].fallback."""
    import providers as fogg_providers
    return [
        ("Automatic (Other Ready Providers)", "auto"),
        ("Off (Primary Only)", "off"),
    ] + [(fogg_providers.PROVIDERS[pid]["label"], pid) for pid in fogg_providers.FALLBACK_PROVIDER_ORDER]


def serialize_fallback_order(items: list[str]) -> str | list[str]:
    """Serialize an ordered fallback provider list to the canonical config value."""
    clean: list[str] = []
    for pid in items or ():
        p = str(pid or "").strip().lower()
        if p and p not in clean:
            clean.append(p)
    if not clean:
        return "off"
    return clean[0] if len(clean) == 1 else clean


def fallback_chain_for_ui(fogg_mod, cfg: dict, active_prov: str | None = None) -> dict:
    """Compute structured fallback priority state for Settings UI rendering."""
    import providers as fogg_providers
    prim = fogg_mod.normalize_provider(active_prov) if active_prov else fogg_mod.provider_of(cfg)
    fb = fogg_mod.fallback_setting_of(cfg)
    order_all = [pid for pid in fogg_providers.FALLBACK_PROVIDER_ORDER if pid != prim]
    if fb == "off":
        mode = "off"
        items: list[str] = []
    elif fb == "auto":
        mode = "auto"
        items = list(fogg_mod.fallback_candidates(cfg, prim, probe_local=False))
    else:
        mode = "custom"
        items = [pid for pid in fb if pid != prim and pid in fogg_providers.PROVIDERS]
    available = [pid for pid in order_all if pid not in items]
    return {"mode": mode, "primary": prim, "items": items, "available": available}


def move_fallback_item(items: list[str], index: int, delta: int) -> list[str]:
    """Return a new fallback list with `items[index]` shifted by `delta` (-1 or +1)."""
    out = list(items)
    target = index + delta
    if not (0 <= index < len(out)) or not (0 <= target < len(out)):
        return out
    out[index], out[target] = out[target], out[index]
    return out


def add_fallback_item(items: list[str], provider_id: str) -> list[str]:
    """Return a new fallback list with `provider_id` appended if not already present."""
    pid = str(provider_id or "").strip().lower()
    out = list(items)
    if pid and pid not in out:
        out.append(pid)
    return out


def remove_fallback_item(items: list[str], provider_id: str) -> list[str]:
    """Return a new fallback list without `provider_id`."""
    pid = str(provider_id or "").strip().lower()
    return [p for p in items if p != pid]


def music_player_combo_options(fogg_mod=None) -> list[tuple[str, str]]:
    """Build (display_label, player_id) dropdown options for Default Music Player."""
    fm = fogg_mod or load_fogg()
    opts = [(p["label"], p["id"]) for p in fm.MUSIC_PLAYERS]
    opts.append(("Custom…", "__custom__"))
    return opts


def format_key_status(ks: dict) -> tuple[str, str]:
    """Return (short_badge_text, tooltip_detail) for a provider's API key status."""
    if not isinstance(ks, dict):
        return ("Not set", "No API key configured")
    if ks.get("configured"):
        src = str(ks.get("source") or "")
        masked = str(ks.get("masked") or "")
        if src == "saved":
            return (f"Saved · {masked}" if masked else "Saved", f"Stored locally with 0600 permissions ({masked})")
        if src.startswith("env:"):
            env_name = src.split(":", 1)[1]
            return (f"Env · {env_name}", f"Loaded from environment variable {env_name} ({masked})")
        return (f"Active · {masked}" if masked else "Active", f"Loaded from {src} ({masked})")
    if ks.get("needs_key"):
        env_var = ks.get("env_var") or ""
        return ("Not set", f"Enter a key and click Save, or export {env_var}" if env_var else "Enter a key and click Save")
    return ("Optional", "API key optional for local endpoints")


def format_services_summary(
    voice_ready: bool, stt_ready: bool, wake_active: bool, overlay_active: bool,
    *, stt_label: str = "STT",
) -> str:
    """Compact one-line status summary for the collapsed Background Services expander."""
    running = [
        name for name, ok in (
            ("Voice", voice_ready),
            (stt_label, stt_ready),
            ("Wake", wake_active),
            ("Overlay", overlay_active),
        ) if ok
    ]
    if not running:
        return "No background services running"
    if len(running) == 4:
        return "All 4 services running"
    return " · ".join(running) + " running"


def format_runtime_env_summary(env_info: dict) -> dict[str, str]:
    """Format runtime environment (prod package vs auto-sandboxed dev checkout) for Settings UI."""
    info = env_info if isinstance(env_info, dict) else {}
    is_dev = bool(info.get("is_dev_sandbox") or info.get("is_dev"))
    install_dir = str(info.get("install_dir") or HERE)
    config_dir = str(info.get("config_dir") or "")
    if is_dev:
        sub = f"{install_dir} · sandboxed config {config_dir}" if config_dir else f"{install_dir} · sandboxed dev runtime"
        return {"badge": "Dev Sandbox", "subtitle": sub}
    sub = f"{install_dir} · config {config_dir}" if config_dir else install_dir
    return {"badge": "Prod", "subtitle": sub}


def format_command_permissions_state(hs: dict) -> tuple[bool, str]:
    """Return (ask_permissions_active, subtitle) for the top-level command permissions toggle."""
    hs = hs if isinstance(hs, dict) else {}
    perm = str(hs.get("permission_mode") or "manual")
    permissionless = bool(hs.get("permissionless")) or (
        perm == "bypassPermissions" and hs.get("allow_bypass_permissions") is True
    )
    if permissionless:
        return (False, "Permissionless — commands run automatically without approval prompts")
    if hs.get("bypass_blocked"):
        return (True, "Asking for approval (enable Allow Bypass or turn off to go permissionless)")
    if perm != "manual":
        return (True, f"Using {perm} mode (turn off to go permissionless)")
    return (True, "Prompt for approval before running commands (turn off to go permissionless)")


def _parse_page_arg(argv: list[str]) -> str:
    for i, a in enumerate(argv):
        if a == "--page" and i + 1 < len(argv):
            return resolve_page_id(argv[i + 1])
        if a.startswith("--page="):
            return resolve_page_id(a.split("=", 1)[1])
    return "voice"


def run_app(argv: list[str]) -> int:
    import gi
    for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1"), ("Pango", "1.0")):
        gi.require_version(ns, ver)
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

    initial_page = _parse_page_arg(argv)

    class FoggSettingsWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application, page: str = "voice") -> None:
            super().__init__(application=app, title="Fogg Settings")
            self.fogg = load_fogg()
            self.cfg = self.fogg.load_config()
            self._loading = True
            self._pending: dict[tuple[str, str], tuple[int, object]] = {}
            self._bound_syncers: dict[tuple[str, str], object] = {}
            self._external_reload_hooks: list = []
            self._system_hotkeys: dict[str, list[str]] = detect_hyprland_hotkeys()
            self._global_shortcuts: dict[tuple[frozenset[str], str], object] = {}
            self._page_shortcuts: dict[str, dict[tuple[frozenset[str], str], tuple[object, object]]] = {}
            self._building_page: str | None = None
            self._floated_once = False
            self._mute_syncing = False
            self._sys_mute_syncing = False
            self._mic_mute_syncing = False
            self._saved_timer_id = 0
            self._config_reload_timer_id = 0
            self._css_provider = Gtk.CssProvider()
            self._theme_monitor = None
            self._config_monitor = None
            self._test_proc = None

            self.set_default_size(*SETTINGS_DEFAULT_SIZE)
            self.set_size_request(*SETTINGS_MIN_SIZE)
            self._apply_theme()
            self._watch_theme()
            self._register_actions()
            self._build_ui()
            self._bind_keyboard_shortcuts()
            self._select_page(page)
            self._loading = False
            self._watch_config()
            self._refresh_server_statuses_async()

            bind_close_shortcuts(self, Gdk, Gtk)
            self.connect("map", self._on_window_mapped)
            self.connect("close-request", self._on_close_request)

        def _on_window_mapped(self, _win) -> None:
            if self._floated_once:
                return
            self._floated_once = True
            app_id = self.get_application().get_application_id() if self.get_application() else "dev.fogg.Settings"
            threading.Thread(
                target=float_center_on_hyprland,
                args=(self.fogg, app_id, *SETTINGS_DEFAULT_SIZE),
                daemon=True,
            ).start()

        # ----------------------------------------------------- actions --

        def _register_actions(self) -> None:
            for name, cb in (
                ("setup", lambda *_: (self._flush_pending(), run_bg([FOGG_BIN, "setup"]))),
                ("bug_report", lambda *_: run_bg([FOGG_BIN, "bug", "open"])),
                ("reset_defaults", lambda *_: self._confirm_reset_defaults()),
                ("refresh", lambda *_: (self._refresh_server_statuses_async(), self._toast("Refreshed status", timeout=2))),
                ("mute_voice", lambda *_: self._toggle_voice_mute()),
                ("mute_mic", lambda *_: self._toggle_mic_mute()),
                ("mute_audio", lambda *_: self._toggle_system_audio_mute()),
            ):
                act = Gio.SimpleAction.new(name, None)
                act.connect("activate", cb)
                self.add_action(act)
            app = self.get_application()
            if app is not None:
                app.set_accels_for_action("win.setup", ["<Control><Shift>w"])
                app.set_accels_for_action("win.bug_report", ["<Control><Shift>b"])
                app.set_accels_for_action("win.reset_defaults", ["<Control><Shift>r"])
                app.set_accels_for_action("win.refresh", ["<Control>r", "F5"])
                app.set_accels_for_action("win.mute_voice", ["<Control>m"])
                app.set_accels_for_action("win.mute_mic", ["<Control><Shift>m"])
                app.set_accels_for_action("win.mute_audio", ["<Control><Shift>a"])

        # --------------------------------------------------- shortcuts --

        def _bind_shortcut(self, shortcut: str | tuple[str, ...] | list[str] | None, target, *, page_id: str | None = None, expander=None) -> None:
            if not shortcut:
                return
            spec_str = shortcut if isinstance(shortcut, str) else (shortcut[0] if shortcut else "")
            parsed = parse_shortcut_spec(spec_str)
            if parsed is None:
                return
            pid = self._building_page if page_id is None else page_id
            if not pid:
                self._global_shortcuts[parsed] = target
            else:
                self._page_shortcuts.setdefault(pid, {})[parsed] = (target, expander)

        def _activate_shortcut_target(self, target, expander=None) -> bool:
            if expander is not None and hasattr(expander, "set_expanded"):
                if not expander.get_expanded():
                    expander.set_expanded(True)
            if callable(target):
                target()
                return True
            if target is None or not target.get_visible() or not target.get_sensitive():
                return False
            if isinstance(target, Adw.SwitchRow):
                target.set_active(not target.get_active())
                return True
            if isinstance(target, Adw.ExpanderRow):
                target.set_expanded(not target.get_expanded())
                return True
            if isinstance(target, Gtk.ToggleButton):
                target.set_active(not target.get_active())
                return True
            if isinstance(target, Gtk.Button):
                target.emit("clicked")
                return True
            if hasattr(target, "_entry"):
                target._entry.grab_focus()
                return True
            if hasattr(target, "_dropdown"):
                target._dropdown.grab_focus()
                target._dropdown.activate()
                return True
            if hasattr(target, "_scale"):
                target._scale.grab_focus()
                return True
            if isinstance(target, Adw.ComboRow):
                target.grab_focus()
                target.activate()
                return True
            target.grab_focus()
            return True

        def _bind_keyboard_shortcuts(self) -> None:
            for idx, pid in enumerate(self._page_ids, start=1):
                self._global_shortcuts[(frozenset({"ctrl"}), str(idx))] = (lambda p=pid: self._select_page(p))
            self._global_shortcuts[(frozenset({"ctrl"}), "m")] = self._toggle_voice_mute
            self._global_shortcuts[(frozenset({"ctrl", "shift"}), "m")] = self._toggle_mic_mute
            self._global_shortcuts[(frozenset({"ctrl", "shift"}), "a")] = self._toggle_system_audio_mute

            shift_digits = {
                "!": "1", "@": "2", "#": "3", "$": "4", "%": "5",
                "^": "6", "&": "7", "*": "8", "(": "9", ")": "0",
                "exclam": "1", "at": "2", "numbersign": "3", "dollar": "4", "percent": "5",
                "asciicircum": "6", "ampersand": "7", "asterisk": "8", "parenleft": "9", "parenright": "0",
            }

            def _on_key(_ctrl, keyval, _keycode, state) -> bool:
                mods: set[str] = set()
                if state & Gdk.ModifierType.CONTROL_MASK:
                    mods.add("ctrl")
                if state & Gdk.ModifierType.ALT_MASK:
                    mods.add("alt")
                if state & Gdk.ModifierType.SHIFT_MASK:
                    mods.add("shift")
                if state & Gdk.ModifierType.SUPER_MASK:
                    mods.add("super")
                if not mods:
                    return False
                raw_name = (Gdk.keyval_name(keyval) or "").strip()
                if not raw_name:
                    return False
                key = shift_digits.get(raw_name, raw_name.lower())
                sig = (frozenset(mods), key)
                g_cb = self._global_shortcuts.get(sig)
                if g_cb is not None:
                    return self._activate_shortcut_target(g_cb)
                cur_page = self._stack.get_visible_child_name() or ""
                hit = self._page_shortcuts.get(cur_page, {}).get(sig)
                if hit is not None:
                    return self._activate_shortcut_target(hit[0], expander=hit[1])
                return False

            ctrl = Gtk.EventControllerKey()
            ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            ctrl.connect("key-pressed", _on_key)
            self.add_controller(ctrl)

        # ------------------------------------------------ mute helpers --

        def _sync_voice_mute_ui(self, voice_on: bool) -> None:
            self._mute_syncing = True
            try:
                if hasattr(self, "_mute_btn"):
                    muted = not bool(voice_on)
                    if self._mute_btn.get_active() != muted:
                        self._mute_btn.set_active(muted)
                    self._mute_btn.set_icon_name("audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic")
                    self._mute_btn.set_tooltip_text(
                        "Unmute Fogg voice (Ctrl+M)" if muted else "Mute Fogg voice (Ctrl+M)"
                    )
                if hasattr(self, "_voice_switch_row") and self._voice_switch_row.get_active() != bool(voice_on):
                    self._voice_switch_row.set_active(bool(voice_on))
            finally:
                self._mute_syncing = False

        def _on_header_mute_toggled(self, btn) -> None:
            if self._loading or self._mute_syncing:
                return
            voice_on = not btn.get_active()
            self._save_now("voice", "enabled", voice_on)
            self._sync_voice_mute_ui(voice_on)
            if hasattr(self, "_voice_deps_cb"):
                self._voice_deps_cb(voice_on)
            self._toast("Voice unmuted" if voice_on else "Voice muted", timeout=2)

        def _toggle_voice_mute(self) -> None:
            voice_on = not bool(self.fogg.voice_enabled(self.cfg))
            self._save_now("voice", "enabled", voice_on)
            self._sync_voice_mute_ui(voice_on)
            if hasattr(self, "_voice_deps_cb"):
                self._voice_deps_cb(voice_on)
            self._toast("Voice unmuted" if voice_on else "Voice muted", timeout=2)

        def _toggle_system_audio_mute(self) -> None:
            if hasattr(self, "_sys_mute_switch"):
                self._sys_mute_switch.set_active(not self._sys_mute_switch.get_active())

        def _toggle_mic_mute(self) -> None:
            if hasattr(self, "_mic_mute_switch"):
                self._mic_mute_switch.set_active(not self._mic_mute_switch.get_active())

        def _on_sys_audio_mute_toggled(self, row, _p) -> None:
            if self._loading or self._sys_mute_syncing:
                return
            want = bool(row.get_active())
            row.set_subtitle("Audio muted" if want else "Audio output active")

            def _worker():
                self.fogg.set_system_audio_mute(want)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _on_mic_mute_toggled(self, row, _p) -> None:
            if self._loading or self._mic_mute_syncing:
                return
            want = bool(row.get_active())
            row.set_subtitle("Microphone muted" if want else "Microphone active")

            def _worker():
                self.fogg.set_mic_mute(want)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        # ----------------------------------------------------- theming --

        def _apply_theme(self) -> None:
            apply_gtk_theme(Adw, Gdk, Gtk, self._css_provider)

        def _watch_theme(self) -> None:
            theme_dir = os.path.dirname(THEME_COLORS_PATH)
            if not os.path.isdir(theme_dir):
                return
            try:
                self._theme_monitor = Gio.File.new_for_path(theme_dir).monitor_directory(
                    Gio.FileMonitorFlags.NONE, None
                )
                self._theme_monitor.connect("changed", lambda *_: GLib.idle_add(lambda: (self._apply_theme(), False)[1]))
            except Exception:
                pass

        def _watch_config(self) -> None:
            try:
                cfg_path = self.fogg.config_path()
                cfg_dir = os.path.dirname(os.path.abspath(cfg_path))
                watch_names = {os.path.basename(cfg_path)}
                try:
                    rules_path = self.fogg.self_improve_settings(self.cfg)["rules_path"]
                    if os.path.dirname(os.path.abspath(rules_path)) == cfg_dir:
                        watch_names.add(os.path.basename(rules_path))
                except Exception:
                    pass
                if not os.path.isdir(cfg_dir):
                    return
                self._config_monitor = Gio.File.new_for_path(cfg_dir).monitor_directory(
                    Gio.FileMonitorFlags.NONE, None
                )

                def _on_cfg_change(_mon, f1, f2, _ev):
                    names = {f.get_basename() for f in (f1, f2) if f is not None}
                    if not (watch_names & names):
                        return
                    if self._config_reload_timer_id:
                        GLib.source_remove(self._config_reload_timer_id)
                    self._config_reload_timer_id = GLib.timeout_add(120, self._reload_external_config)

                self._config_monitor.connect("changed", _on_cfg_change)
            except Exception:
                pass

        def _reload_external_config(self) -> bool:
            self._config_reload_timer_id = 0
            try:
                fresh = self.fogg.load_config()
            except Exception:
                return False
            self._loading = True
            try:
                self.cfg = fresh
                for (section, key), sync_fn in list(self._bound_syncers.items()):
                    if (section, key) in self._pending:
                        continue
                    val = self.fogg.get_setting(fresh, section, key, None)
                    if val is not None:
                        try:
                            sync_fn(val)
                        except Exception:
                            pass
                for hook in list(self._external_reload_hooks):
                    try:
                        hook()
                    except Exception:
                        pass
                self._sync_voice_mute_ui(bool(self.fogg.voice_enabled(fresh)))
            finally:
                self._loading = False
            return False

        # -------------------------------------------------- persistence --

        def _get(self, section: str, key: str, default):
            val = self.fogg.get_setting(self.cfg, section, key, None)
            return default if val is None else val

        def _commit_setting(self, section: str, key: str, value) -> None:
            try:
                extra = (
                    self.fogg.harness_provider_switch_updates(self.cfg, value)
                    if section == "model" and key == "provider" and hasattr(self.fogg, "harness_provider_switch_updates")
                    else {}
                )
                applied = self.fogg.apply_setting(section, key, value)
                cur = self.cfg
                for part in section.split("."):
                    cur = cur.setdefault(part, {})
                cur[key] = applied
                for (esec, ekey), eval_ in extra.items():
                    ecur = self.cfg
                    for part in esec.split("."):
                        ecur = ecur.setdefault(part, {})
                    ecur[ekey] = eval_
                    syncer = self._bound_syncers.get((esec, ekey))
                    if syncer:
                        prev_loading = self._loading
                        self._loading = True
                        try:
                            syncer(eval_)
                        finally:
                            self._loading = prev_loading
                if section == "speech" and key == "reply_window_s":
                    self._sync_reply_listen_subtitle()
                elif section == "harness" and key in ("permission_mode", "allow_bypass_permissions"):
                    self._sync_harness_permission_widgets()
                self._flash_saved(f"Saved · {section}.{key}")
            except Exception as e:
                self._flash_saved(f"Error: {e}", is_error=True)

        def _save_now(self, section: str, key: str, value) -> None:
            if self._loading:
                return
            prev = self._pending.pop((section, key), None)
            if prev:
                GLib.source_remove(prev[0])
            self._commit_setting(section, key, value)

        def _save_debounced(self, section: str, key: str, value, delay_ms: int = 180) -> None:
            if self._loading:
                return
            k = (section, key)
            prev = self._pending.pop(k, None)
            if prev:
                GLib.source_remove(prev[0])

            def _fire():
                self._pending.pop(k, None)
                self._commit_setting(section, key, value)
                return False

            self._pending[k] = (GLib.timeout_add(delay_ms, _fire), value)

        def _flush_pending(self) -> None:
            if not self._pending:
                return
            items = list(self._pending.items())
            self._pending.clear()
            for (section, key), (tid, value) in items:
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
                self._commit_setting(section, key, value)

        def _toast(self, text: str, timeout: int = 3) -> None:
            if hasattr(self, "_toast_overlay"):
                toast = Adw.Toast.new(text)
                toast.set_timeout(timeout)
                self._toast_overlay.add_toast(toast)

        def _flash_saved(self, text: str = "Saved", is_error: bool = False, badge: str | None = None) -> None:
            if is_error:
                self._toast(text, timeout=4)
            if not hasattr(self, "_saved_label"):
                return
            self._saved_badge_full = "Error" if is_error else (badge or "Saved ✓")
            self._saved_label.set_text(self._saved_badge_full)
            self._saved_label.set_tooltip_text(text)
            collapsed = hasattr(self, "_split") and self._split.get_collapsed()
            self._saved_label.set_visible(not collapsed)
            if self._saved_timer_id:
                GLib.source_remove(self._saved_timer_id)
            self._saved_timer_id = GLib.timeout_add(2200, self._hide_saved)

        def _hide_saved(self) -> bool:
            self._saved_timer_id = 0
            if hasattr(self, "_saved_label"):
                self._saved_label.set_visible(False)
            return False

        def _on_close_request(self, _win) -> bool:
            self._flush_pending()
            return False

        # ----------------------------------------------- widget helpers --

        def _wrap_label(
            self, text: str = "", *, css_classes=(), xalign: float = 0.0,
            hexpand: bool = False, valign=None, justify=None, use_markup: bool = False,
        ) -> Gtk.Label:
            lbl = Gtk.Label(
                xalign=xalign,
                wrap=True,
                wrap_mode=Pango.WrapMode.WORD_CHAR,
                hexpand=hexpand,
            )
            if use_markup:
                lbl.set_markup(text)
            else:
                lbl.set_text(text)
            if valign is not None:
                lbl.set_valign(valign)
            if justify is not None:
                lbl.set_justify(justify)
            for cls in css_classes:
                lbl.add_css_class(cls)
            return lbl

        def _make_combo_selected_factory(self, xalign: float = 0.0) -> Gtk.SignalListItemFactory:
            factory = Gtk.SignalListItemFactory()
            justify = Gtk.Justification.RIGHT if xalign >= 0.5 else Gtk.Justification.LEFT

            def _setup(_f, item):
                lbl = self._wrap_label(
                    xalign=xalign,
                    hexpand=True,
                    justify=justify,
                )
                item.set_child(lbl)

            def _bind(_f, item):
                obj = item.get_item()
                lbl = item.get_child()
                if lbl is not None:
                    lbl.set_text(obj.get_string() if obj is not None else "")

            factory.connect("setup", _setup)
            factory.connect("bind", _bind)
            return factory

        def _make_combo_list_factory(self, combo) -> Gtk.SignalListItemFactory:
            factory = Gtk.SignalListItemFactory()

            def _setup(_f, item):
                box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                lbl = self._wrap_label(xalign=0.0, hexpand=True)
                chk = Gtk.Image.new_from_icon_name("object-select-symbolic")
                chk.set_valign(Gtk.Align.CENTER)
                box.append(lbl)
                box.append(chk)
                item.set_child(box)
                item._combo_lbl = lbl
                item._combo_chk = chk
                item._combo_sig = None

            def _bind(_f, item):
                obj = item.get_item()
                item._combo_lbl.set_text(obj.get_string() if obj is not None else "")

                def _sync_chk(*_):
                    item._combo_chk.set_opacity(1.0 if combo.get_selected_item() == obj else 0.0)

                _sync_chk()
                item._combo_sig = combo.connect("notify::selected-item", _sync_chk)

            def _unbind(_f, item):
                sig = getattr(item, "_combo_sig", None)
                if sig:
                    combo.disconnect(sig)
                    item._combo_sig = None

            factory.connect("setup", _setup)
            factory.connect("bind", _bind)
            factory.connect("unbind", _unbind)
            return factory

        def _dropdown_row(
            self, title: str, subtitle: str, labels: list[str], selected_idx: int = 0,
            *, shortcut=None, expander=None,
        ) -> Adw.PreferencesRow:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            for side, px in (("top", 10), ("bottom", 10), ("start", 14), ("end", 14)):
                getattr(box, f"set_margin_{side}")(px)

            title_lbl = self._wrap_label(
                format_title_with_shortcut(title, shortcut),
                xalign=0.0, hexpand=True, use_markup=True,
            )
            box.append(title_lbl)

            sub_lbl = self._wrap_label(subtitle or "", css_classes=("caption", "dim-label"), xalign=0.0, hexpand=True)
            sub_lbl.set_visible(bool(subtitle))
            box.append(sub_lbl)

            dd = Gtk.DropDown(model=Gtk.StringList.new(labels), hexpand=True)
            dd.set_factory(self._make_combo_selected_factory(xalign=0.0))
            dd.set_list_factory(self._make_combo_list_factory(dd))
            if 0 <= selected_idx < len(labels):
                dd.set_selected(selected_idx)
            box.append(dd)

            row = Adw.PreferencesRow(child=box, activatable=False)
            row._dropdown = dd
            row._title_lbl = title_lbl
            row._sub_lbl = sub_lbl
            self._bind_shortcut(shortcut, row, expander=expander)
            return row

        def _input_row(
            self, title: str, subtitle: str = "", placeholder: str = "", *,
            prefix=None, suffix=None, password: bool = False, shortcut=None, expander=None,
        ) -> Adw.PreferencesRow:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            for side, px in (("top", 10), ("bottom", 10), ("start", 14), ("end", 14)):
                getattr(box, f"set_margin_{side}")(px)

            title_lbl = self._wrap_label(
                format_title_with_shortcut(title, shortcut),
                xalign=0.0, hexpand=True, use_markup=True,
            )
            box.append(title_lbl)

            sub_lbl = None
            if subtitle:
                sub_lbl = self._wrap_label(subtitle, css_classes=("caption", "dim-label"), xalign=0.0, hexpand=True)
                box.append(sub_lbl)

            input_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            if prefix is not None:
                input_box.append(prefix)

            if password:
                entry = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True, placeholder_text=placeholder)
            else:
                entry = Gtk.Entry(hexpand=True, placeholder_text=placeholder)
            input_box.append(entry)

            if suffix is not None:
                input_box.append(suffix)
            box.append(input_box)

            row = Adw.PreferencesRow(child=box, activatable=False)
            row._entry = entry
            row._title_lbl = title_lbl
            row._sub_lbl = sub_lbl
            self._bind_shortcut(shortcut, row, expander=expander)
            return row

        def _status_action_row(
            self, title: str, subtitle: str, badge_label: Gtk.Label, buttons: list[Gtk.Button],
            *, shortcut=None,
        ) -> Adw.PreferencesRow:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            for side, px in (("top", 10), ("bottom", 10), ("start", 14), ("end", 14)):
                getattr(box, f"set_margin_{side}")(px)

            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_lbl = self._wrap_label(
                format_title_with_shortcut(title, shortcut),
                xalign=0.0, hexpand=True, use_markup=True,
            )
            head.append(title_lbl)
            head.append(badge_label)
            box.append(head)

            sub_lbl = self._wrap_label(subtitle, css_classes=("caption", "dim-label"), xalign=0.0, hexpand=True)
            box.append(sub_lbl)

            actions = Adw.WrapBox(child_spacing=8, line_spacing=6, margin_top=2)
            for btn in buttons:
                actions.append(btn)
            box.append(actions)

            row = Adw.PreferencesRow(child=box, activatable=False)
            row._title_lbl = title_lbl
            row._sub_lbl = sub_lbl
            row._actions_box = actions
            row._shortcut = shortcut
            return row

        def _switch_row(self, title, subtitle, section, key, default, extra_cb=None, initial=None, shortcut=None, expander=None, strict_bool=False):
            coerce = (lambda v: v is True) if strict_bool else bool
            row = Adw.SwitchRow(
                title=format_title_with_shortcut(title, shortcut),
                subtitle=GLib.markup_escape_text(subtitle or ""),
            )
            raw_val = self._get(section, key, default) if initial is None else initial
            row.set_active(coerce(raw_val))

            def _on_notify(r, _p):
                val = r.get_active()
                self._save_now(section, key, val)
                if extra_cb:
                    extra_cb(val)

            row.connect("notify::active", _on_notify)
            self._bound_syncers[(section, key)] = lambda v, r=row, fn=coerce: r.set_active(fn(v)) if r.get_active() != fn(v) else None
            self._bind_shortcut(shortcut, row, expander=expander)
            return row

        def _slider_row(self, title, subtitle, section, key, default, lo, hi, step, fmt,
                        is_int=False, marks=None, pill_class="fogg-value-pill", shortcut=None, expander=None):
            val = max(lo, min(hi, float(self._get(section, key, default))))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            for side, px in (("top", 8), ("bottom", 8), ("start", 14), ("end", 14)):
                getattr(box, f"set_margin_{side}")(px)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            labels.append(self._wrap_label(
                format_title_with_shortcut(title, shortcut),
                xalign=0.0, hexpand=True, use_markup=True,
            ))
            if subtitle:
                labels.append(self._wrap_label(subtitle, css_classes=("caption", "dim-label"), xalign=0.0, hexpand=True))
            top.append(labels)

            pill = Gtk.Label(label=fmt(val), valign=Gtk.Align.CENTER)
            pill.add_css_class(pill_class)
            top.append(pill)
            box.append(top)

            adj = Gtk.Adjustment(value=val, lower=lo, upper=hi, step_increment=step, page_increment=step * 4)
            scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj, draw_value=False, hexpand=True)
            disable_scroll_wheel(scale, Gtk)
            digits = 0 if is_int else (2 if step < 0.1 else 1)
            scale.set_digits(digits)
            scale.set_round_digits(digits)
            for mval, mlabel in (marks or ()):
                scale.add_mark(mval, Gtk.PositionType.BOTTOM, mlabel)

            def _on_val(s):
                v = int(round(s.get_value())) if is_int else round(s.get_value(), digits)
                pill.set_text(fmt(v))
                self._save_debounced(section, key, v, delay_ms=160)

            scale.connect("value-changed", _on_val)

            def _sync_slider(new_val, s=scale, p=pill):
                nv = max(lo, min(hi, float(new_val)))
                cur_v = int(round(s.get_value())) if is_int else round(s.get_value(), digits)
                tgt_v = int(round(nv)) if is_int else round(nv, digits)
                if cur_v != tgt_v:
                    s.set_value(nv)
                    p.set_text(fmt(tgt_v))

            self._bound_syncers[(section, key)] = _sync_slider
            box.append(scale)
            row = Adw.PreferencesRow(child=box, activatable=False)
            row._scale = scale
            self._bind_shortcut(shortcut, row, expander=expander)
            return row, scale, pill

        def _spin_row(self, title, subtitle, section, key, default, lo, hi, step=1, digits=0, shortcut=None, expander=None):
            val = max(lo, min(hi, float(self._get(section, key, default))))
            adj = Gtk.Adjustment(value=val, lower=lo, upper=hi, step_increment=step, page_increment=step * 5)
            row = Adw.SpinRow(
                title=format_title_with_shortcut(title, shortcut),
                subtitle=GLib.markup_escape_text(subtitle or ""),
                adjustment=adj,
                digits=digits,
            )
            disable_scroll_wheel(row, Gtk)
            row.connect("notify::value", lambda r, _p: self._save_debounced(
                section, key, int(round(r.get_value())) if digits == 0 else round(r.get_value(), digits), delay_ms=200
            ))

            def _sync_spin(new_val, r=row):
                nv = max(lo, min(hi, float(new_val)))
                cur_v = int(round(r.get_value())) if digits == 0 else round(r.get_value(), digits)
                tgt_v = int(round(nv)) if digits == 0 else round(nv, digits)
                if cur_v != tgt_v:
                    r.set_value(nv)

            self._bound_syncers[(section, key)] = _sync_spin
            self._bind_shortcut(shortcut, row, expander=expander)
            return row

        def _entry_row(self, title, section, key, default="", as_list=False, subtitle="", placeholder="", shortcut=None, expander=None):
            row = self._input_row(title, subtitle=subtitle, placeholder=placeholder, shortcut=shortcut, expander=expander)
            entry = row._entry
            val = self._get(section, key, default)
            text = (", ".join(str(x) for x in val) if isinstance(val, (list, tuple)) else str(val or "")) if as_list else str(val if val is not None else default)
            entry.set_text(text)

            def _commit(immediate=False):
                raw = entry.get_text()
                out = [p.strip() for p in raw.split(",") if p.strip()] if as_list else raw
                (self._save_now if immediate else self._save_debounced)(section, key, out)

            entry.connect("changed", lambda _e: _commit(False))
            entry.connect("activate", lambda _e: _commit(True))

            def _sync_entry(new_val, e=entry):
                if e.has_focus():
                    return
                new_text = (", ".join(str(x) for x in new_val) if isinstance(new_val, (list, tuple)) else str(new_val or "")) if as_list else str(new_val if new_val is not None else default)
                if e.get_text() != new_text:
                    e.set_text(new_text)

            self._bound_syncers[(section, key)] = _sync_entry
            return row

        def _cmd_entry_row(self, title: str, section: str, key: str, subtitle: str = "", placeholder: str = "", shortcut=None, expander=None):
            row = self._input_row(title, subtitle=subtitle, placeholder=placeholder, shortcut=shortcut, expander=expander)
            entry = row._entry
            val = self._get(section, key, [])
            text = " ".join(shlex.quote(str(x)) for x in val if str(x).strip()) if isinstance(val, (list, tuple)) else str(val or "")
            entry.set_text(text)

            def _commit(immediate=False):
                raw = entry.get_text().strip()
                try:
                    out = shlex.split(raw) if raw else []
                except ValueError:
                    out = [raw] if raw else []
                (self._save_now if immediate else self._save_debounced)(section, key, out)

            entry.connect("changed", lambda _e: _commit(False))
            entry.connect("activate", lambda _e: _commit(True))

            def _sync_cmd(new_val, e=entry):
                if e.has_focus():
                    return
                new_text = " ".join(shlex.quote(str(x)) for x in new_val if str(x).strip()) if isinstance(new_val, (list, tuple)) else str(new_val or "")
                if e.get_text() != new_text:
                    e.set_text(new_text)

            self._bound_syncers[(section, key)] = _sync_cmd
            return row

        def _combo_row(self, title, subtitle, section, key, options, default, shortcut=None, expander=None, custom_label_fn=None):
            cur = self._get(section, key, default)
            opts = list(options)
            match_idx = next((i for i, (_, v) in enumerate(opts) if v == cur or str(v).lower() == str(cur).lower()), -1)
            if match_idx < 0:
                lbl = custom_label_fn(cur) if callable(custom_label_fn) else str(cur)
                opts.append((lbl, cur))
                match_idx = len(opts) - 1
            labels = [lbl for lbl, _ in opts]
            row = self._dropdown_row(title, subtitle or "", labels, selected_idx=match_idx, shortcut=shortcut, expander=expander)
            dd = row._dropdown
            dd.connect("notify::selected", lambda d, _p: self._save_now(section, key, opts[d.get_selected()][1]) if 0 <= d.get_selected() < len(opts) else None)

            def _sync_dd(new_val, d=dd, options_list=opts):
                idx = next((i for i, (_, v) in enumerate(options_list) if v == new_val or str(v).lower() == str(new_val).lower()), -1)
                if idx < 0:
                    lbl = custom_label_fn(new_val) if callable(custom_label_fn) else str(new_val)
                    options_list.append((lbl, new_val))
                    model = d.get_model()
                    if hasattr(model, "append"):
                        model.append(lbl)
                    idx = len(options_list) - 1
                if idx >= 0 and d.get_selected() != idx:
                    d.set_selected(idx)

            self._bound_syncers[(section, key)] = _sync_dd
            return row

        def _service_row(self, title, subtitle, btn_label, unit, label, shortcut=None, expander=None):
            row = Adw.ActionRow(
                title=format_title_with_shortcut(title, shortcut),
                subtitle=GLib.markup_escape_text(subtitle),
            )
            btn = Gtk.Button(label=btn_label, valign=Gtk.Align.CENTER)
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b: self._restart_service(unit, label))
            row.add_suffix(btn)
            self._bind_shortcut(shortcut, btn, expander=expander)
            return row

        def _expander_row(self, title: str, subtitle: str = "", *, shortcut=None, already_escaped: bool = False) -> Adw.ExpanderRow:
            row = Adw.ExpanderRow(
                title=format_title_with_shortcut(title, shortcut, already_escaped=already_escaped),
                subtitle=GLib.markup_escape_text(subtitle) if subtitle else "",
                expanded=False,
            )
            self._bind_shortcut(shortcut, row)
            return row

        def _add_rows(self, container, specs):
            is_exp = isinstance(container, Adw.ExpanderRow)
            add = container.add_row if is_exp else container.add
            exp = container if is_exp else None
            for spec in specs:
                if isinstance(spec[-1], dict):
                    kind, args, kw = spec[0], spec[1:-1], dict(spec[-1])
                else:
                    kind, args, kw = spec[0], spec[1:], {}
                if exp is not None and "expander" not in kw:
                    kw["expander"] = exp
                if kind == "switch":
                    add(self._switch_row(*args, **kw))
                elif kind == "spin":
                    add(self._spin_row(*args, **kw))
                elif kind == "entry":
                    add(self._entry_row(*args, **kw))
                elif kind == "cmd":
                    add(self._cmd_entry_row(*args, **kw))
                elif kind == "combo":
                    add(self._combo_row(*args, **kw))
                elif kind == "slider":
                    row, _, _ = self._slider_row(*args, **kw)
                    add(row)

        # --------------------------------------------------- main layout --

        def _build_ui(self) -> None:
            self._split = Adw.NavigationSplitView(
                min_sidebar_width=175,
                max_sidebar_width=245,
                sidebar_width_fraction=0.26,
            )

            sidebar_toolbar = Adw.ToolbarView()
            sidebar_toolbar.add_css_class("fogg-sidebar")
            sidebar_header = Adw.HeaderBar(show_title=False)
            brand = Gtk.Label(label="Fogg", xalign=0, margin_start=6, margin_end=6)
            brand.add_css_class("fogg-brand-title")
            sidebar_header.pack_start(brand)
            sidebar_toolbar.add_top_bar(sidebar_header)

            self._nav_list = Gtk.ListBox(
                selection_mode=Gtk.SelectionMode.SINGLE,
                activate_on_single_click=True,
                vexpand=True,
            )
            builders = {
                "voice": self._build_voice_page,
                "listening": self._build_listening_page,
                "model": self._build_model_page,
                "overlay": self._build_overlay_page,
                "system": self._build_system_page,
            }
            self._pages = [(pid, title, icon, builders[pid]) for pid, title, icon in SETTINGS_PAGES]
            self._page_ids = [p[0] for p in self._pages]
            self._page_titles = {p[0]: p[1] for p in self._pages}

            self._stack = Gtk.Stack(
                transition_type=Gtk.StackTransitionType.CROSSFADE,
                transition_duration=120,
                hhomogeneous=False,
                vhomogeneous=False,
            )
            for pid, title, icon_name, builder in self._pages:
                row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, margin_top=4, margin_bottom=4)
                icon = Gtk.Image.new_from_icon_name(icon_name)
                icon.set_pixel_size(16)
                icon.set_valign(Gtk.Align.CENTER)
                row_box.append(icon)
                nav_sc = PAGE_SHORTCUTS.get(pid)
                row_box.append(self._wrap_label(
                    format_title_with_shortcut(title, nav_sc),
                    xalign=0.0, hexpand=True, use_markup=True,
                ))
                lrow = Gtk.ListBoxRow(child=row_box)
                lrow.page_id = pid
                self._nav_list.append(lrow)
                self._building_page = pid
                try:
                    self._stack.add_named(builder(), pid)
                finally:
                    self._building_page = None

            self._nav_list.connect("row-selected", self._on_nav_selected)
            self._nav_list.connect("row-activated", self._on_nav_activated)
            sidebar_scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                vexpand=True,
            )
            sidebar_scroll.set_child(self._nav_list)
            sidebar_toolbar.set_content(sidebar_scroll)
            self._split.set_sidebar(Adw.NavigationPage.new(sidebar_toolbar, "Fogg"))

            toolbar = Adw.ToolbarView()
            header = Adw.HeaderBar()
            self._header_title = Adw.WindowTitle(title="Voice & Audio")
            header.set_title_widget(self._header_title)

            menu = Gio.Menu()
            sec_tools = Gio.Menu()
            sec_tools.append("Refresh Status", "win.refresh")
            sec_tools.append("Setup Wizard…", "win.setup")
            sec_tools.append("Report Bug", "win.bug_report")
            menu.append_section(None, sec_tools)
            sec_reset = Gio.Menu()
            sec_reset.append("Reset to Defaults…", "win.reset_defaults")
            menu.append_section(None, sec_reset)

            menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="More options")
            header.pack_end(menu_btn)

            voice_on = bool(self.fogg.voice_enabled(self.cfg))
            self._mute_btn = Gtk.ToggleButton(
                icon_name="audio-volume-high-symbolic" if voice_on else "audio-volume-muted-symbolic",
                active=not voice_on,
                tooltip_text="Mute Fogg voice (Ctrl+M)" if voice_on else "Unmute Fogg voice (Ctrl+M)",
            )
            self._mute_btn.add_css_class("flat")
            self._mute_btn.connect("toggled", self._on_header_mute_toggled)
            header.pack_end(self._mute_btn)

            self._saved_badge_full = "Saved ✓"
            self._saved_label = Gtk.Label(label="Saved ✓", visible=False)
            self._saved_label.add_css_class("fogg-saved-badge")
            header.pack_end(self._saved_label)

            toolbar.add_top_bar(header)
            toolbar.set_content(self._stack)
            self._split.set_content(Adw.NavigationPage.new(toolbar, "Settings"))

            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(SETTINGS_COLLAPSE_BREAKPOINT))
            bp.add_setter(self._split, "collapsed", True)
            self.add_breakpoint(bp)
            self._split.connect("notify::collapsed", self._on_split_collapsed_changed)

            self._toast_overlay = Adw.ToastOverlay()
            self._toast_overlay.set_child(self._split)
            self.set_content(self._toast_overlay)

        def _on_split_collapsed_changed(self, split, _p) -> None:
            if hasattr(self, "_saved_label") and self._saved_timer_id:
                self._saved_label.set_visible(not split.get_collapsed())

        def _select_page(self, pid: str) -> None:
            pid = resolve_page_id(pid)
            if pid not in self._page_ids:
                pid = "voice"
            row = self._nav_list.get_row_at_index(self._page_ids.index(pid))
            if row is not None:
                self._nav_list.select_row(row)
            self._stack.set_visible_child_name(pid)
            self._header_title.set_title(self._page_titles.get(pid, "Settings"))
            self._split.set_show_content(True)

        def _on_nav_selected(self, _lb, row) -> None:
            if row is not None:
                pid = getattr(row, "page_id", "voice")
                self._stack.set_visible_child_name(pid)
                self._header_title.set_title(self._page_titles.get(pid, "Settings"))

        def _on_nav_activated(self, _lb, row) -> None:
            if row is not None:
                pid = getattr(row, "page_id", "voice")
                self._stack.set_visible_child_name(pid)
                self._header_title.set_title(self._page_titles.get(pid, "Settings"))
                self._split.set_show_content(True)

        def _confirm_reset_defaults(self) -> None:
            dlg = Adw.AlertDialog(
                heading="Reset Settings to Defaults?",
                body=(
                    "Restores ~/.config/fogg/config.toml to defaults and backs up your current file as config.toml.bak.\n\n"
                    "Learned preferences, custom routes, and saved API keys are kept."
                ),
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("reset", "Reset to Defaults")
            dlg.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.connect("response", lambda _d, resp: self._perform_reset_defaults() if resp == "reset" else None)
            dlg.present(self)

        def _perform_reset_defaults(self) -> None:
            for _k, (tid, _v) in list(self._pending.items()):
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
            self._pending.clear()
            try:
                info = self.fogg.reset_config()
                self.cfg = self.fogg.load_config()
            except Exception as e:
                self._flash_saved(f"Reset failed: {e}", is_error=True)
                return

            cur_page = self._stack.get_visible_child_name() or "voice"
            self._loading = True
            self._bound_syncers.clear()
            self._external_reload_hooks.clear()
            self._page_shortcuts.clear()
            try:
                for pid, _title, _icon, builder in self._pages:
                    old = self._stack.get_child_by_name(pid)
                    if old is not None:
                        self._stack.remove(old)
                    self._building_page = pid
                    try:
                        self._stack.add_named(builder(), pid)
                    finally:
                        self._building_page = None
            finally:
                self._loading = False
            self._sync_voice_mute_ui(bool(self.fogg.voice_enabled(self.cfg)))
            self._select_page(cur_page)
            self._refresh_server_statuses_async()
            self._restart_active_services()
            bak_note = f" (backup: {os.path.basename(info['backup'])})" if info.get("backup") else ""
            self._toast(f"Restored defaults{bak_note}")
            self._flash_saved(f"Restored defaults{bak_note}", badge="Defaults restored ✓")

        def _restart_active_services(self) -> None:
            want_wake = bool(self.fogg.wake_enabled(self.cfg)) if hasattr(self.fogg, "wake_enabled") else False
            units = [self.fogg.VOICE_UNIT, self.fogg.STT_UNIT]

            def _worker():
                if want_wake:
                    if service_active(self.fogg.WAKE_UNIT):
                        subprocess.run(["systemctl", "--user", "restart", self.fogg.WAKE_UNIT],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    subprocess.run(["systemctl", "--user", "disable", "--now", self.fogg.WAKE_UNIT],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for unit in units:
                    if service_active(unit):
                        subprocess.run(["systemctl", "--user", "restart", unit],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        # -------------------------------------------- Page 1: Voice & Audio --

        def _build_voice_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Voice & Audio", icon_name="audio-speakers-symbolic")
            hotkeys = self._system_hotkeys
            talk_keys = hotkeys.get("talk") or []
            audio_mute_keys = hotkeys.get("mute_audio") or []
            ks = self.fogg.keys_settings(self.cfg) if hasattr(self.fogg, "keys_settings") else {}
            voice_shortcuts: list[str] = ["Ctrl+M"]
            if ks.get("double_tap_action") == "mute_voice" and talk_keys:
                voice_shortcuts.append(f"2× {talk_keys[0]}")

            g_voice = Adw.PreferencesGroup(title="Voice")
            test_btn = Gtk.Button(label="Test Voice [Alt+T]", valign=Gtk.Align.CENTER, tooltip_text="Speak a sample phrase (Alt+T)")
            test_btn.add_css_class("flat")
            test_btn.connect("clicked", lambda _b: self._test_voice())
            g_voice.set_header_suffix(test_btn)
            self._bind_shortcut("Alt+T", test_btn)

            voice_on = bool(self.fogg.voice_enabled(self.cfg))
            cur_speed = float(self.fogg.voice_settings(self.cfg).get("speed", 1.1))
            speed_row, _, _ = self._slider_row(
                "Voice Speed", "",
                "voice", "speed", cur_speed, 0.70, 2.00, 0.05, lambda v: f"{float(v):.2f}x",
                marks=[(0.70, "0.7x"), (1.00, "1.0x"), (1.10, "1.1x"), (1.50, "1.5x"), (2.00, "2.0x")],
                pill_class="fogg-speed-pill",
                shortcut="Alt+S",
            )
            speaker_row = self._combo_row("Speaker", "", "voice", "speaker", VOICE_SPEAKERS, "af_bella", shortcut="Alt+K")
            backend_row = self._combo_row(
                "TTS Backend",
                "Auto prefers fast zero-VRAM ONNX on CPU when installed, falling back to PyTorch",
                "voice", "backend", VOICE_BACKENDS, "auto",
                shortcut="Alt+B",
            )

            def _sync_voice_deps(on: bool):
                for w in (speed_row, speaker_row, backend_row, test_btn):
                    w.set_sensitive(bool(on))
                self._sync_voice_mute_ui(bool(on))

            self._voice_deps_cb = _sync_voice_deps
            self._voice_switch_row = self._switch_row(
                "Speak Answers Aloud", "Local Kokoro-82M voice output · toggle to mute/unmute Fogg",
                "voice", "enabled", True, extra_cb=_sync_voice_deps, initial=voice_on,
                shortcut=voice_shortcuts,
            )
            g_voice.add(self._voice_switch_row)
            g_voice.add(speed_row)
            g_voice.add(speaker_row)
            g_voice.add(backend_row)
            g_voice.add(self._combo_row(
                "GPU Idle Unload",
                "Unload Whisper & Kokoro from GPU after inactivity to save power (reloads on demand)",
                "speech", "idle_unload_s", GPU_IDLE_UNLOAD_OPTIONS, 300,
                shortcut="Alt+G", custom_label_fn=format_gpu_idle_label,
            ))
            _sync_voice_deps(voice_on)
            page.add(g_voice)

            g_music = Adw.PreferencesGroup(title="Music")
            self._music_syncing = False
            self._music_opts = music_player_combo_options(self.fogg)
            self._music_player_row = self._dropdown_row(
                "Default Music Player",
                "Service or app used when you ask Fogg to play music",
                [lbl for lbl, _ in self._music_opts],
                shortcut="Alt+P",
            )
            self._music_player_row._dropdown.connect("notify::selected", self._on_music_player_selected)
            self._music_custom_row = self._input_row(
                "Custom Music Player", placeholder="e.g. Spotify, Tidal, mpv", shortcut="Alt+U",
            )
            self._music_custom_row._entry.connect("changed", self._on_music_custom_changed)
            self._music_custom_row._entry.connect("activate", lambda _e: self._on_music_custom_changed(_e, immediate=True))
            g_music.add(self._music_player_row)
            g_music.add(self._music_custom_row)
            self._sync_music_player_widgets()
            self._external_reload_hooks.append(self._sync_music_player_widgets)
            page.add(g_music)

            g_audio = Adw.PreferencesGroup(title="Audio &amp; Cues")
            sys_mute_keys = ["Ctrl+Shift+A"] + audio_mute_keys[:1]
            self._sys_mute_switch = Adw.SwitchRow(
                title=format_title_with_shortcut("Mute System Audio", sys_mute_keys),
                subtitle="Checking audio output…",
            )
            self._sys_mute_switch.connect("notify::active", self._on_sys_audio_mute_toggled)
            g_audio.add(self._sys_mute_switch)

            pause_on = bool(self._get("audio", "pause_other", True))

            resume_row = self._switch_row(
                "Resume Paused Media", "Automatically resume players when Fogg finishes",
                "audio", "resume", True, shortcut="Alt+E",
            )
            followup_pause_row = self._switch_row(
                "Keep Media Paused for Follow-Ups", "Keep paused media paused during active Q&A follow-up windows",
                "audio", "followup_pause", True, shortcut="Alt+F",
            )

            def _on_pause_toggled(on: bool):
                vis = bool(on)
                resume_row.set_visible(vis)
                followup_pause_row.set_visible(vis)

            g_audio.add(self._switch_row(
                "Pause Media Players", "Pause Spotify, YouTube, and other players while talking and speaking",
                "audio", "pause_other", True, extra_cb=_on_pause_toggled, initial=pause_on,
                shortcut="Alt+M",
            ))
            g_audio.add(resume_row)
            g_audio.add(followup_pause_row)
            _on_pause_toggled(pause_on)

            cues_on = bool(self._get("sounds", "enabled", False))
            cue_vol_row, _, _ = self._slider_row(
                "Cue Volume", "",
                "sounds", "volume", 0.5, 0.0, 1.0, 0.05, lambda v: f"{int(round(float(v) * 100))}%",
                False, [(0.0, "0%"), (0.5, "50%"), (1.0, "100%")],
                shortcut="Alt+Q",
            )
            g_audio.add(self._switch_row(
                "Sound Cues", "Subtle cues for dictation, wake word, and errors",
                "sounds", "enabled", False, extra_cb=lambda on: cue_vol_row.set_visible(bool(on)), initial=cues_on,
                shortcut="Alt+C",
            ))
            g_audio.add(cue_vol_row)
            cue_vol_row.set_visible(cues_on)
            page.add(g_audio)

            g_adv = Adw.PreferencesGroup()
            exp = self._expander_row("Advanced", "Pacing, media playback, and TTS server", shortcut="Alt+A")
            self._add_rows(exp, [
                ("switch", "Trim Silence", "Strip dead air and tighten long pauses", "voice", "trim_silence", True, {"shortcut": "Alt+1"}),
                ("slider", "Max Internal Pause", "", "voice", "max_pause_ms", 70, 0, 250, 5, lambda v: f"{int(v)} ms", True, [(0, "0"), (70, "70"), (140, "140"), (250, "250 ms")], {"shortcut": "Alt+2"}),
                ("switch", "Verify Playback Audio", "Auto-fix muted sinks or wrong player after play commands", "audio", "verify_playback", True, {"shortcut": "Alt+3"}),
                ("entry", "Ignored Players / Apps", "audio", "ignore", "", True, "Comma-separated", {"shortcut": "Alt+4"}),
                ("spin", "TTS Request Timeout (s)", "", "voice", "timeout_s", 20, 5, 120, 1, {"shortcut": "Alt+5"}),
                ("entry", "TTS Streaming URL", "voice", "url", "http://127.0.0.1:8177/stream", {"shortcut": "Alt+6"}),
                ("entry", "TTS Model", "voice", "model", "hexgrad/Kokoro-82M", {"shortcut": "Alt+7"}),
            ])
            g_adv.add(exp)
            page.add(g_adv)
            return page

        def _test_voice(self) -> None:
            self._flush_pending()
            spd = float(self.fogg.voice_settings(self.cfg).get("speed", 1.1))
            phrase = f"Hello! This is Fogg speaking at {spd:g}x speed."
            if self._test_proc and self._test_proc.poll() is None:
                try:
                    self._test_proc.terminate()
                except OSError:
                    pass
            try:
                self._test_proc = subprocess.Popen(
                    [FOGG_BIN, "voice", "test", phrase],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError as e:
                self._flash_saved(f"Preview failed: {e}", is_error=True)

        def _sync_music_player_widgets(self) -> None:
            if not hasattr(self, "_music_player_row"):
                return
            cur = self.fogg.music_player_of(self.cfg)
            spec = self.fogg.music_player_spec(cur)
            self._music_syncing = True
            try:
                idx = next((i for i, (_, pid) in enumerate(self._music_opts) if pid == cur), len(self._music_opts) - 1)
                self._music_player_row._dropdown.set_selected(idx)
                is_custom = idx == len(self._music_opts) - 1
                self._music_custom_row.set_visible(is_custom)
                if is_custom and not self._music_custom_row._entry.has_focus():
                    self._music_custom_row._entry.set_text(cur)
                self._music_player_row._sub_lbl.set_text(spec["description"])
                self._music_player_row._sub_lbl.set_visible(bool(spec["description"]))
            finally:
                self._music_syncing = False

        def _on_music_player_selected(self, dd, _p) -> None:
            if self._loading or self._music_syncing:
                return
            idx = dd.get_selected()
            if not (0 <= idx < len(self._music_opts)):
                return
            pid = self._music_opts[idx][1]
            if pid == "__custom__":
                self._music_custom_row.set_visible(True)
                self._music_player_row._sub_lbl.set_text("Enter any desktop app or web service name below")
                self._music_player_row._sub_lbl.set_visible(True)
                self._music_custom_row._entry.grab_focus()
                return
            self._music_custom_row.set_visible(False)
            desc = self.fogg.music_player_spec(pid)["description"]
            self._music_player_row._sub_lbl.set_text(desc)
            self._music_player_row._sub_lbl.set_visible(bool(desc))
            self._save_now("audio", "music_player", pid)

        def _on_music_custom_changed(self, _entry, immediate: bool = False) -> None:
            if self._loading or self._music_syncing:
                return
            val = self._music_custom_row._entry.get_text().strip()
            if not val:
                return
            (self._save_now if immediate else self._save_debounced)("audio", "music_player", val)

        # ---------------------------------------------- Page 2: Listening --

        def _build_listening_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Listening", icon_name="audio-input-microphone-symbolic")
            hotkeys = self._system_hotkeys
            mic_mute_keys = ["Ctrl+Shift+M"] + (hotkeys.get("mute_mic") or [])[:1]
            talk_keys = hotkeys.get("talk") or []

            g_wake = Adw.PreferencesGroup(title="Wake Word &amp; Microphone")
            self._mic_mute_switch = Adw.SwitchRow(
                title=format_title_with_shortcut("Mute Microphone", mic_mute_keys),
                subtitle="Checking microphone…",
            )
            self._mic_mute_switch.connect("notify::active", self._on_mic_mute_toggled)
            g_wake.add(self._mic_mute_switch)

            wake_sc = ["Alt+W"] + talk_keys[:1]
            self._wake_switch = Adw.SwitchRow(
                title=format_title_with_shortcut('Wake Word ("Fogg")', wake_sc),
                subtitle="Checking listener…",
            )
            self._wake_switch.connect("notify::active", self._on_wake_toggled)
            self._bind_shortcut("Alt+W", self._wake_switch)
            g_wake.add(self._wake_switch)
            reply_s = max(1, int(round(float(self._get("speech", "reply_window_s", 6) or 6))))
            self._reply_listen_row = self._switch_row(
                "Talkback",
                f"Keep the mic active for {reply_s}s after Fogg replies so you can respond hands-free",
                "speech", "talkback", False,
                shortcut="Alt+N",
            )
            g_wake.add(self._reply_listen_row)
            self._orb_listen_row = self._switch_row(
                "Always Listen While Orb Is Up",
                "Keep actively listening whenever the orb is visible (including while tasks run) without pressing Alt or the wake word",
                "speech", "orb_always_listen", True,
                shortcut="Alt+O",
            )
            g_wake.add(self._orb_listen_row)
            g_wake.add(self._spin_row(
                "Talkback Window (s)",
                "Seconds the mic stays active after Fogg replies",
                "speech", "reply_window_s", 6, 1, 60, 1,
                shortcut="Alt+Shift+6",
            ))
            self._external_reload_hooks.append(self._sync_reply_listen_subtitle)
            self._add_rows(g_wake, [
                ("combo", "Voice Barge-In", "Speak over Fogg while it talks to interrupt (works even with Wake Word off; never listens while idle)", "wake", "barge_in", [
                    ("Auto (AEC mic or headphones)", "auto"),
                    ("Always On", True),
                    ("Off (talk key only)", False),
                ], "auto", {"shortcut": "Alt+B"}),
                ("spin", "Follow-Up Window (s)", "Keep listening after replies (0 = off)", "wake", "converse_s", 10, 0, 600, 5, {"shortcut": "Alt+F"}),
            ])
            page.add(g_wake)

            g_mic = Adw.PreferencesGroup(title="Microphone &amp; Echo Cancellation")
            aec_st = self.fogg.aec_status()
            aec_sub = (
                "Stereo FL+FR speaker reference active"
                if (aec_st["aec_active"] and aec_st["stereo_ref"])
                else ("Active (mono reference — click Repair for stereo)" if aec_st["aec_active"] else "Inactive")
            )
            aec_badge = Gtk.Label(
                label="Stereo" if (aec_st["aec_active"] and aec_st["stereo_ref"]) else ("Active" if aec_st["aec_active"] else "Off"),
                valign=Gtk.Align.CENTER,
            )
            aec_badge.add_css_class("fogg-value-pill")
            aec_btn = Gtk.Button(label="Repair / Apply Stereo AEC", valign=Gtk.Align.CENTER)
            aec_btn.connect("clicked", lambda _b: self._run_audio_action(["audio", "aec", "repair"], "Applied stereo PipeWire AEC"))
            aec_row = self._status_action_row(
                "PipeWire Echo Cancellation", aec_sub, aec_badge, [aec_btn], shortcut="Alt+A",
            )
            self._bind_shortcut("Alt+A", aec_btn)
            g_mic.add(aec_row)
            page.add(g_mic)

            g_dict = Adw.PreferencesGroup(title="Dictation")
            ds_cur = self.fogg.dictation_settings(self.cfg)
            clean_on = bool(ds_cur["clean"])
            clean_cloud_on = ds_cur.get("clean_allow_cloud", False) is True
            clean_mode_row = self._combo_row(
                "Clean Mode",
                "Uses instant in-process offline rules by default (zero LLM calls). LLM polishing in Auto or LLM mode only runs after you enable Allow LLM Polish below",
                "dictation", "clean_mode", [
                    ("Auto (Offline Rules; LLM if Allowed)", "auto"),
                    ("LLM Polish (Requires Allow LLM Polish)", "llm"),
                    ("Offline Rules Only (0 ms, Zero LLM)", "rules"),
                ], "auto",
            )
            clean_profile_row = self._combo_row(
                "App Formatting Profile",
                "Adapts tone, punctuation, and technical preservation to the focused window",
                "dictation", "clean_profile", [
                    ("Auto (Detect from Focused Window)", "auto"),
                    ("Code / Terminal / IDE", "code"),
                    ("Chat (Slack, Discord, Telegram)", "chat"),
                    ("Email & Docs (Lists & Paragraphs)", "email"),
                    ("General Prose", "prose"),
                ], "auto",
            )
            clean_provider_row = self._combo_row(
                "Clean Dictation Provider",
                "Optional provider override for Clean Dictation (requires Allow LLM Polish)",
                "dictation", "clean_provider",
                provider_combo_options(include_inherit=True), "",
            )

            clean_cloud_row = Adw.SwitchRow(
                title="Allow LLM Polish",
                subtitle=(
                    "Off by default (in-process offline rules only, zero network calls). When enabled, Clean Dictation "
                    "may transmit your full dictated transcript, focused app class, and extracted project vocabulary "
                    "to your configured LLM server or cloud provider"
                ),
            )
            clean_cloud_row.set_active(clean_cloud_on)
            _cloud_prompting = {"busy": False}

            def _sync_clean_cloud_from_cfg() -> None:
                _cloud_prompting["busy"] = True
                try:
                    clean_cloud_row.set_active(self.fogg.dictation_settings(self.cfg).get("clean_allow_cloud", False) is True)
                finally:
                    _cloud_prompting["busy"] = False

            def _on_clean_cloud_active(row, _pspec) -> None:
                if self._loading or _cloud_prompting["busy"]:
                    return
                want = bool(row.get_active())
                if not want:
                    self._queue_save(("dictation", "clean_allow_cloud"), False, immediate=True)
                    return
                # Require explicit consent before allowing external transfer of dictated transcripts.
                _cloud_prompting["busy"] = True
                try:
                    row.set_active(False)
                finally:
                    _cloud_prompting["busy"] = False
                dlg = Adw.AlertDialog(
                    heading="Allow LLM Transfer for Clean Dictation?",
                    body=(
                        "Standard dictation stays 100% offline. Enabling LLM Polish allows Clean Dictation "
                        "to send the following data to your configured LLM server or cloud provider (including "
                        "any cloud or remote RPC backend that a local server such as Ollama or llama.cpp may route to):\n\n"
                        "• Your full dictated transcript\n"
                        "• The focused application class\n"
                        "• Extracted project vocabulary terms\n\n"
                        "Leave this off to keep Clean Dictation strictly in-process (offline rules only, zero LLM calls)."
                    ),
                )
                dlg.add_response("cancel", "Keep Offline Rules Only")
                dlg.add_response("allow", "Allow LLM Transfer")
                dlg.set_response_appearance("allow", Adw.ResponseAppearance.SUGGESTED)
                dlg.set_default_response("cancel")
                dlg.set_close_response("cancel")

                def _on_cloud_consent(_d, resp):
                    if resp == "allow":
                        _cloud_prompting["busy"] = True
                        try:
                            clean_cloud_row.set_active(True)
                        finally:
                            _cloud_prompting["busy"] = False
                        self._queue_save(("dictation", "clean_allow_cloud"), True, immediate=True)

                dlg.connect("response", _on_cloud_consent)
                dlg.present(self)

            clean_cloud_row.connect("notify::active", _on_clean_cloud_active)

            def _sync_clean_deps(on: bool):
                vis = bool(on)
                clean_mode_row.set_visible(vis)
                clean_cloud_row.set_visible(vis)
                clean_profile_row.set_visible(vis)
                clean_provider_row.set_visible(vis)

            self._clean_dict_row = self._switch_row(
                "Clean Dictation",
                "Opt-in post-pass on release: removes fillers, fixes self-corrections, and adapts to the focused app (stays local/offline unless Allow Cloud Polish is enabled)",
                "dictation", "clean", False,
                extra_cb=_sync_clean_deps,
                initial=clean_on,
            )
            g_dict.add(self._clean_dict_row)
            g_dict.add(clean_mode_row)
            g_dict.add(clean_cloud_row)
            g_dict.add(clean_profile_row)
            g_dict.add(clean_provider_row)
            _sync_clean_deps(clean_on)
            self._external_reload_hooks.append(
                lambda: (_sync_clean_deps(bool(self.fogg.dictation_settings(self.cfg)["clean"])), _sync_clean_cloud_from_cfg())
            )
            page.add(g_dict)

            g_speech = Adw.PreferencesGroup(title="Subtitles &amp; Vocabulary")
            g_speech.add(self._switch_row(
                "Live Subtitles", "Show words live above the spark while speaking",
                "subtitles", "enabled", True, initial=self.fogg.subtitles_enabled(self.cfg),
                shortcut="Alt+L",
            ))
            g_speech.add(self._switch_row(
                "Live Type into Text Box", "Stream dictated words straight into the focused text box as you speak",
                "dictation", "live_type", True,
                initial=self.fogg.dictation_settings(self.cfg)["live_type"],
            ))

            vb = self.fogg.vocabulary_settings(self.cfg)
            vocab_on = bool(vb["enabled"])
            app_count = len(self.fogg._vocab_app_names(self.cfg, limit=100))

            vocab_words_row = self._entry_row(
                "Custom Words", "vocabulary", "words", "", as_list=True, subtitle="Comma-separated", shortcut="Alt+C",
            )
            vocab_words_row._entry.connect("changed", lambda _e: self._refresh_vocab_test())

            self._vocab_repo_row = self._switch_row(
                "Repo-Aware Auto-Hotwords", self._vocab_repo_subtitle(),
                "vocabulary", "include_repo", True,
                extra_cb=lambda _v: (self._refresh_vocab_repo_status(), self._refresh_vocab_test()),
                initial=bool(vb["include_repo"]),
                shortcut="Alt+G",
            )

            self._vocab_reps: dict[str, str] = dict(vb["replacements"])
            self._vocab_rep_rows: list[Adw.ActionRow] = []
            self._vocab_reps_exp = self._expander_row("Mishearing Replacements", self._vocab_reps_summary(), shortcut="Alt+R")
            self._vocab_reps_exp.add_row(self._switch_row(
                "Include Installed Apps", f"Bias speech recognition toward desktop apps ({app_count} found)",
                "vocabulary", "include_apps", True, extra_cb=lambda _v: self._refresh_vocab_test(),
                shortcut="Alt+I", expander=self._vocab_reps_exp,
            ))
            self._vocab_repo_max_row = self._spin_row(
                "Max Repo Hotwords", "Cap auto-synced codebase terms boosted after your custom words",
                "vocabulary", "repo_max_words", 64, 0, 128, step=8, expander=self._vocab_reps_exp,
            )
            self._vocab_repo_max_row.connect("notify::value", lambda _r, _p: self._refresh_vocab_repo_status())
            self._vocab_reps_exp.add_row(self._vocab_repo_max_row)
            self._vocab_test_entry = self._input_row(
                "Test Phrase", placeholder="Type a phrase to preview corrections…",
                shortcut="Alt+T", expander=self._vocab_reps_exp,
            )
            self._vocab_test_result = Adw.ActionRow(title="Corrected Output", subtitle="", visible=False)
            self._vocab_test_entry._entry.connect("changed", lambda _e: self._refresh_vocab_test())
            self._vocab_reps_exp.add_row(self._vocab_test_entry)
            self._vocab_reps_exp.add_row(self._vocab_test_result)

            self._vocab_src_entry = self._input_row(
                "Heard As", placeholder="e.g. omarchi", shortcut="Alt+H", expander=self._vocab_reps_exp,
            )
            add_btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
            add_btn.add_css_class("suggested-action")
            add_btn.connect("clicked", lambda _b: self._add_vocab_replacement())
            self._vocab_dst_entry = self._input_row(
                "Replace With", placeholder="e.g. Omarchy", suffix=add_btn,
                shortcut="Alt+E", expander=self._vocab_reps_exp,
            )
            self._vocab_dst_entry._entry.connect("activate", lambda _e: self._add_vocab_replacement())
            self._vocab_reps_exp.add_row(self._vocab_src_entry)
            self._vocab_reps_exp.add_row(self._vocab_dst_entry)
            self._rebuild_vocab_rep_rows()
            self._external_reload_hooks.append(self._sync_vocab_from_cfg)

            def _sync_vocab_deps(on: bool):
                vocab_words_row.set_visible(bool(on))
                self._vocab_repo_row.set_visible(bool(on))
                self._vocab_reps_exp.set_visible(bool(on))
                self._refresh_vocab_repo_status()

            g_speech.add(self._switch_row(
                "Custom Vocabulary", "Bias recognition for your names, projects, and apps",
                "vocabulary", "enabled", True, extra_cb=_sync_vocab_deps, initial=vocab_on,
                shortcut="Alt+V",
            ))
            g_speech.add(vocab_words_row)
            g_speech.add(self._vocab_repo_row)
            g_speech.add(self._vocab_reps_exp)
            _sync_vocab_deps(vocab_on)
            page.add(g_speech)

            g_adv = Adw.PreferencesGroup()
            exp_stt = self._expander_row("Speech &amp; Subtitles Advanced", "Streaming Transducer, Whisper, and microphone", shortcut="Alt+S", already_escaped=True)
            self._add_rows(exp_stt, [
                ("combo", "STT Engine", "2-Pass Kroko + Parakeet-TDT runs on CPU with 0 VRAM; restart subtitles after changing", "subtitles", "backend", [
                    ("2-Pass Streaming (Kroko → Parakeet-TDT)", "transducer"),
                    ("Whisper (whisper-server / faster-whisper)", "whisper"),
                    ("Auto", "auto"),
                ], "transducer", {}),
                ("switch", "Stream Speech Recognition", "Finalize transcripts from local STT", "speech", "stream", True, {"shortcut": "Alt+1"}),
                ("switch", "Stream Replies Live", "Show answer words as the model writes", "speech", "stream_replies", True, {"shortcut": "Alt+2"}),
                ("switch", "Early Clause Streaming", "Start speaking long opening clauses early", "speech", "stream_clauses", True, {"shortcut": "Alt+3"}),
                ("switch", "Local Command Fast-Path", "Handle unambiguous media, volume, workspace, and mute commands instantly with 0 LLM tokens", "speech", "fast_path", True, {"shortcut": "Alt+9"}),
                ("switch", "GPU Acceleration", "Restart Whisper after changing", "subtitles", "gpu", True, {"shortcut": "Alt+4"}),
                ("slider", "Refresh Interval", "", "subtitles", "interval_ms", 75, 50, 500, 25, lambda v: f"{int(v)} ms", True, [(50, "50"), (150, "150"), (300, "300"), (500, "500 ms")], {"shortcut": "Alt+5"}),
                ("slider", "Minimum Audio Length", "", "subtitles", "min_audio_ms", 160, 120, 800, 20, lambda v: f"{int(v)} ms", True, {"shortcut": "Alt+6"}),
                ("slider", "VAD Threshold", "Higher filters more background noise", "subtitles", "vad_threshold", 0.35, 0.05, 0.95, 0.05, lambda v: f"{float(v):.2f}", {"shortcut": "Alt+7"}),
                ("spin", "Max Displayed Characters", "", "subtitles", "max_chars", 280, 60, 800, 20, {"shortcut": "Alt+8"}),
                ("entry", "Spelling Hint", "subtitles", "hint", "Fogg.", {"shortcut": "Alt+0"}),
                ("entry", "Microphone Device", "subtitles", "device", "auto", {"shortcut": "Alt+Shift+1"}),
                ("entry", "Whisper Model Path", "subtitles", "model", "auto", False, "auto (GPU/CPU) or .bin path", {"shortcut": "Alt+Shift+2"}),
                ("entry", "STT Server URL", "subtitles", "url", "http://127.0.0.1:8179/inference", {"shortcut": "Alt+Shift+3"}),
                ("spin", "Speech Timeout (s)", "", "speech", "timeout_s", 60, 5, 300, 5, {"shortcut": "Alt+Shift+5"}),
            ])
            g_adv.add(exp_stt)

            exp_wake = self._expander_row("Wake Word Tuning", "Words, sensitivity, and turn timings", shortcut="Alt+K")
            self._add_rows(exp_wake, [
                ("entry", "Wake Words", "wake", "words", "fogg, fog", True, "Comma-separated", {"shortcut": "Alt+Shift+W"}),
                ("entry", "Wake Spelling Hint", "wake", "hint", "Assistant name: Fogg. Commands start with Fogg or Hey Fogg.", {"shortcut": "Alt+Shift+H"}),
                ("entry", "Wake Microphone Device", "wake", "device", "auto", {"shortcut": "Alt+Shift+D"}),
                ("slider", "Speech Loudness Threshold", "Lower if missed; raise if noise wakes it", "wake", "loudness", 2.0, 1.0, 5.0, 0.1, lambda v: f"{float(v):.1f}x", {"shortcut": "Alt+Shift+T"}),
                ("slider", "End-of-Speech Pause", "", "wake", "pause_s", 0.6, 0.2, 3.0, 0.1, lambda v: f"{float(v):.1f} s", {"shortcut": "Alt+Shift+P"}),
                ("slider", "Unfinished Phrase Allowance", "", "wake", "unfinished_s", 1.6, 0.0, 5.0, 0.1, lambda v: f"{float(v):.1f} s", {"shortcut": "Alt+Shift+U"}),
                ("spin", "Follow-Up Wait (s)", 'Wait after saying "Fogg" alone', "wake", "follow_s", 6, 1, 30, 1, {"shortcut": "Alt+Shift+F"}),
                ("spin", "Question Reply Window (s)", "", "wake", "ask_s", 10, 0, 600, 5, {"shortcut": "Alt+Shift+Q"}),
                ("spin", "Stay-With-Me Timeout (s)", "", "wake", "stay_s", 120, 10, 600, 10, {"shortcut": "Alt+Shift+S"}),
            ])
            g_adv.add(exp_wake)
            page.add(g_adv)
            return page

        def _sync_reply_listen_subtitle(self) -> None:
            if not hasattr(self, "_reply_listen_row"):
                return
            reply_s = max(1, int(round(float(self._get("speech", "reply_window_s", 6) or 6))))
            self._reply_listen_row.set_subtitle(
                GLib.markup_escape_text(
                    f"Keep the mic active for {reply_s}s after Fogg replies so you can respond hands-free"
                )
            )

        def _vocab_reps_summary(self) -> str:
            n = len(self._vocab_reps)
            return f"{n} rule" if n == 1 else (f"{n} rules" if n else "No custom replacements")

        def _rebuild_vocab_rep_rows(self) -> None:
            for old in self._vocab_rep_rows:
                self._vocab_reps_exp.remove(old)
            self._vocab_rep_rows.clear()
            for src, dst in sorted(self._vocab_reps.items()):
                row = Adw.ActionRow(title=GLib.markup_escape_text(f"{src}  →  {dst}"))
                rm_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Remove")
                rm_btn.add_css_class("flat")
                rm_btn.connect("clicked", lambda _b, k=src: self._remove_vocab_replacement(k))
                row.add_suffix(rm_btn)
                self._vocab_reps_exp.add_row(row)
                self._vocab_rep_rows.append(row)
            self._vocab_reps_exp.set_subtitle(self._vocab_reps_summary())

        def _add_vocab_replacement(self) -> None:
            src, dst = self._vocab_src_entry._entry.get_text().strip(), self._vocab_dst_entry._entry.get_text().strip()
            if not src or not dst:
                return
            self._vocab_reps[src] = dst
            self._vocab_src_entry._entry.set_text("")
            self._vocab_dst_entry._entry.set_text("")
            self._save_now("vocabulary", "replacements", dict(self._vocab_reps))
            self._rebuild_vocab_rep_rows()
            self._refresh_vocab_test()

        def _remove_vocab_replacement(self, src: str) -> None:
            if self._vocab_reps.pop(src, None) is not None:
                self._save_now("vocabulary", "replacements", dict(self._vocab_reps))
                self._rebuild_vocab_rep_rows()
                self._refresh_vocab_test()

        def _vocab_repo_subtitle(self) -> str:
            vb = self.fogg.vocabulary_settings(self.cfg)
            if not vb["include_repo"]:
                return "Off — only your custom words and installed apps are boosted"
            max_w = int(round(self._vocab_repo_max_row.get_value())) if hasattr(self, "_vocab_repo_max_row") else vb["repo_max_words"]
            summary = self.fogg.repo_vocab_last_summary(self.cfg)
            if summary and summary.get("repo_root"):
                name = summary.get("repo_name") or os.path.basename(summary["repo_root"])
                br = f" ({summary['branch']})" if summary.get("branch") else ""
                count = min(max_w, len(summary.get("words") or []))
                return f"Syncing focused git repo · last: {name}{br} ({count} words, max {max_w})"
            return f"Auto-boost technical terms from the focused git repo (max {max_w} words, cached)"

        def _refresh_vocab_repo_status(self) -> None:
            vb = self.fogg.vocabulary_settings(self.cfg)
            if hasattr(self, "_vocab_repo_row"):
                self._vocab_repo_row.set_subtitle(GLib.markup_escape_text(self._vocab_repo_subtitle()))
            if hasattr(self, "_vocab_repo_max_row"):
                self._vocab_repo_max_row.set_sensitive(bool(vb["include_repo"]))

        def _sync_vocab_from_cfg(self) -> None:
            fresh = dict(self.fogg.vocabulary_settings(self.cfg)["replacements"])
            if fresh != self._vocab_reps:
                self._vocab_reps = fresh
                self._rebuild_vocab_rep_rows()
            self._refresh_vocab_repo_status()
            self._refresh_vocab_test()

        def _refresh_vocab_test(self) -> None:
            if hasattr(self, "_vocab_test_entry") and hasattr(self, "_vocab_test_result"):
                sample = self._vocab_test_entry._entry.get_text().strip()
                self._vocab_test_result.set_visible(bool(sample))
                if sample:
                    self._vocab_test_result.set_subtitle(GLib.markup_escape_text(self.fogg.apply_vocabulary(self.cfg, sample)))

        def _on_wake_toggled(self, row, _p) -> None:
            if self._loading:
                return
            want_on = row.get_active()
            row.set_subtitle("Starting listener…" if want_on else "Stopping listener…")

            def _worker():
                subprocess.run([FOGG_BIN, "wake", "on" if want_on else "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _run_audio_action(self, args: list[str], ok_msg: str) -> None:
            if self._loading:
                return
            self._toast("Working…")

            def _worker():
                r = subprocess.run([FOGG_BIN, *args], capture_output=True, text=True)
                if r.returncode == 0:
                    msg = (r.stdout or "").strip() or ok_msg
                    GLib.idle_add(self._toast, msg)
                    GLib.idle_add(self._refresh_server_statuses_async)
                else:
                    err = (r.stderr or r.stdout or "Action failed").strip()
                    GLib.idle_add(self._flash_saved, err, True)

            threading.Thread(target=_worker, daemon=True).start()

        # ------------------------------------------- Page 3: Model & Agent --

        def _build_model_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Model & Agent", icon_name="system-run-symbolic")
            self._model_syncing = False
            self._model_prov_opts = provider_combo_options(include_inherit=False)
            self._active_model_prov = self.fogg.provider_of(self.cfg)
            self._model_preset_opts: list[tuple[str, str]] = []

            g_main = Adw.PreferencesGroup(title="Model")
            self._model_test_btn = Gtk.Button(label="Test [Alt+T]", valign=Gtk.Align.CENTER, tooltip_text="Test model connection (Alt+T)")
            self._model_test_btn.add_css_class("flat")
            self._model_test_btn.connect("clicked", lambda _b: self._test_model_connection())
            g_main.set_header_suffix(self._model_test_btn)
            self._bind_shortcut("Alt+T", self._model_test_btn)

            cur_idx = next((i for i, (_, pid) in enumerate(self._model_prov_opts) if pid == self._active_model_prov), 0)
            self._model_prov_row = self._dropdown_row(
                "Provider",
                self.fogg.provider_spec(self._active_model_prov)["description"],
                [lbl for lbl, _ in self._model_prov_opts],
                selected_idx=cur_idx,
                shortcut="Alt+P",
            )
            self._model_prov_row._dropdown.connect("notify::selected", self._on_model_provider_selected)
            g_main.add(self._model_prov_row)

            self._model_preset_row = self._dropdown_row("Model", "", [], shortcut="Alt+M")
            self._model_preset_row._dropdown.connect("notify::selected", self._on_model_preset_selected)
            g_main.add(self._model_preset_row)

            self._model_id_row = self._input_row("Custom Model ID", placeholder="e.g. gemini-2.5-flash", shortcut="Alt+I")
            self._model_id_row._entry.connect("changed", lambda _e: self._on_model_field_changed("model", self._model_id_row._entry.get_text().strip(), False))
            self._model_id_row._entry.connect("activate", lambda _e: self._on_model_field_changed("model", self._model_id_row._entry.get_text().strip(), True))
            g_main.add(self._model_id_row)

            key_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            for side, px in (("top", 10), ("bottom", 10), ("start", 14), ("end", 14)):
                getattr(key_box, f"set_margin_{side}")(px)
            key_head = Adw.WrapBox(child_spacing=8, line_spacing=4)
            self._model_key_title = self._wrap_label(
                format_title_with_shortcut("API Key", "Alt+K"),
                xalign=0.0, hexpand=True, use_markup=True,
            )
            self._model_key_badge = self._wrap_label("", css_classes=("fogg-value-pill",), xalign=0.0, valign=Gtk.Align.CENTER)
            key_head.append(self._model_key_title)
            key_head.append(self._model_key_badge)
            key_box.append(key_head)

            self._model_key_entry = Gtk.PasswordEntry(
                show_peek_icon=True,
                hexpand=True,
                placeholder_text="Paste API key…",
            )
            self._model_key_entry.connect("activate", lambda _e: self._save_api_key(self._active_model_prov))
            key_box.append(self._model_key_entry)

            key_actions = Adw.WrapBox(child_spacing=8, line_spacing=6)
            key_save_btn = Gtk.Button(label="Save [Alt+S]", valign=Gtk.Align.CENTER, tooltip_text="Save API key (Alt+S)")
            key_save_btn.add_css_class("suggested-action")
            key_clear_btn = Gtk.Button(label="Clear [Alt+X]", valign=Gtk.Align.CENTER, tooltip_text="Clear saved API key (Alt+X)")
            key_clear_btn.add_css_class("flat")
            key_save_btn.connect("clicked", lambda _b: self._save_api_key(self._active_model_prov))
            key_clear_btn.connect("clicked", lambda _b: self._clear_api_key(self._active_model_prov))
            key_actions.append(key_save_btn)
            key_actions.append(key_clear_btn)
            key_box.append(key_actions)
            self._model_key_row = Adw.PreferencesRow(child=key_box, activatable=False)
            self._bind_shortcut("Alt+K", self._model_key_entry)
            self._bind_shortcut("Alt+S", key_save_btn)
            self._bind_shortcut("Alt+X", key_clear_btn)
            g_main.add(self._model_key_row)

            self._model_local_endpoint_row = self._input_row("API Endpoint URL", placeholder="http://127.0.0.1:11434/v1", shortcut="Alt+U")
            self._model_local_endpoint_row._entry.connect("changed", lambda _e: self._on_model_field_changed("endpoint", self._model_local_endpoint_row._entry.get_text().strip(), False))
            self._model_local_endpoint_row._entry.connect("activate", lambda _e: self._on_model_field_changed("endpoint", self._model_local_endpoint_row._entry.get_text().strip(), True))
            g_main.add(self._model_local_endpoint_row)

            self._model_effort_row = self._dropdown_row(
                "Reasoning Effort",
                "Low keeps routing fast",
                [lbl for lbl, _ in EFFORT_OPTS],
                shortcut="Alt+E",
            )
            self._model_effort_row._dropdown.connect("notify::selected", self._on_model_effort_selected)
            g_main.add(self._model_effort_row)
            page.add(g_main)

            self._fb_group = Adw.PreferencesGroup(
                title="Fallback Priority",
                description="Tried in order when your primary model hits usage limits or is unreachable",
            )
            self._fb_reset_btn = Gtk.Button(
                label="Reset to Default",
                valign=Gtk.Align.CENTER,
                tooltip_text="Restore automatic quality-first fallback order",
            )
            self._fb_reset_btn.add_css_class("flat")
            self._fb_reset_btn.connect("clicked", lambda _b: self._on_fallback_reset())
            self._fb_group.set_header_suffix(self._fb_reset_btn)

            self._fb_enable_row = Adw.SwitchRow(
                title=format_title_with_shortcut("Automatic Fallback", "Alt+F"),
                subtitle="",
            )
            self._fb_enable_row.connect("notify::active", self._on_fallback_enabled_toggled)
            self._bind_shortcut("Alt+F", self._fb_enable_row)
            self._fb_group.add(self._fb_enable_row)

            self._fb_dynamic_rows: list = []
            self._fb_items: list[str] = []
            self._fb_add_opts: list[tuple[str, str]] = []

            add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            for side, px in (("top", 8), ("bottom", 8), ("start", 14), ("end", 14)):
                getattr(add_box, f"set_margin_{side}")(px)
            self._fb_add_dropdown = Gtk.DropDown(hexpand=True, valign=Gtk.Align.CENTER)
            self._fb_add_btn = Gtk.Button(
                label="Add",
                valign=Gtk.Align.CENTER,
                tooltip_text="Add selected provider to the fallback priority list",
            )
            self._fb_add_btn.add_css_class("suggested-action")
            self._fb_add_btn.connect("clicked", lambda _b: self._on_fallback_add_clicked())
            add_box.append(self._fb_add_dropdown)
            add_box.append(self._fb_add_btn)
            self._fb_add_row = Adw.PreferencesRow(child=add_box, activatable=False)
            self._fb_group.add(self._fb_add_row)
            page.add(self._fb_group)

            self._perm_syncing = False
            g_agent = Adw.PreferencesGroup(title="Agent &amp; Safety")
            g_agent.add(self._switch_row(
                "Voice Agent Harness", "Handle open-ended shell, file, and system tasks",
                "harness", "enabled", True, shortcut="Alt+H",
            ))
            self._t3_conn_status = (
                self.fogg.t3_connection_status(self.cfg, check_live=False)
                if hasattr(self.fogg, "t3_connection_status") else {}
            )
            self._t3_conn_badge = Gtk.Label(label="", valign=Gtk.Align.CENTER)
            self._t3_conn_badge.add_css_class("fogg-value-pill")
            self._t3_conn_open_btn = Gtk.Button(
                label="Open", valign=Gtk.Align.CENTER,
                tooltip_text="Open the connected Fogg project in T3 Code",
            )
            self._t3_conn_open_btn.connect("clicked", self._on_t3_connect_open)
            self._t3_conn_btn = Gtk.Button(
                label="Connect T3 Code", valign=Gtk.Align.CENTER,
                tooltip_text="Connect or disconnect T3 Code for live, steerable voice tasks (Alt+3)",
            )
            self._t3_conn_btn.connect("clicked", self._on_t3_connect_toggle)
            self._t3_conn_row = self._status_action_row(
                "Run Tasks in T3 Code", "Checking…",
                self._t3_conn_badge, [self._t3_conn_open_btn, self._t3_conn_btn],
                shortcut="Alt+3",
            )
            self._bind_shortcut("Alt+3", self._t3_conn_btn)
            g_agent.add(self._t3_conn_row)
            self._ask_permissions_row = Adw.SwitchRow(
                title=format_title_with_shortcut("Ask Before Running Commands", "Alt+B"),
                subtitle="",
            )
            self._ask_permissions_row.connect("notify::active", self._on_ask_permissions_toggled)
            self._bind_shortcut("Alt+B", self._ask_permissions_row)
            g_agent.add(self._ask_permissions_row)
            g_agent.add(self._switch_row(
                "Confirm Risky Actions", 'Require spoken "yes" before destructive commands',
                "safety", "confirm_destructive", True,
                extra_cb=lambda val: self._save_now("harness", "confirm_destructive", val),
                shortcut="Alt+C",
            ))
            page.add(g_agent)

            g_adv = Adw.PreferencesGroup()
            exp_model = self._expander_row("Model &amp; Memory Advanced", "Endpoint, parameters, timeout, and context", shortcut="Alt+A", already_escaped=True)
            self._model_cloud_endpoint_row = self._input_row("API Endpoint URL", shortcut="Alt+1", expander=exp_model)
            self._model_cloud_endpoint_row._entry.connect("changed", lambda _e: self._on_model_field_changed("endpoint", self._model_cloud_endpoint_row._entry.get_text().strip(), False))
            self._model_cloud_endpoint_row._entry.connect("activate", lambda _e: self._on_model_field_changed("endpoint", self._model_cloud_endpoint_row._entry.get_text().strip(), True))
            exp_model.add_row(self._model_cloud_endpoint_row)

            self._model_temp_row = Adw.SpinRow(
                title=format_title_with_shortcut("Temperature", "Alt+2"),
                adjustment=Gtk.Adjustment(value=0.0, lower=0.0, upper=2.0, step_increment=0.05, page_increment=0.2),
                digits=2,
            )
            disable_scroll_wheel(self._model_temp_row, Gtk)
            self._model_temp_row.connect("notify::value", lambda r, _p: self._on_model_field_changed("temperature", round(r.get_value(), 2), False))
            self._bind_shortcut("Alt+2", self._model_temp_row, expander=exp_model)
            exp_model.add_row(self._model_temp_row)

            self._model_max_tok_row = Adw.SpinRow(
                title=format_title_with_shortcut("Max Output Tokens", "Alt+3"),
                adjustment=Gtk.Adjustment(value=1024, lower=64, upper=32768, step_increment=64, page_increment=256),
                digits=0,
            )
            disable_scroll_wheel(self._model_max_tok_row, Gtk)
            self._model_max_tok_row.connect("notify::value", lambda r, _p: self._on_model_field_changed("max_tokens", int(round(r.get_value())), False))
            self._bind_shortcut("Alt+3", self._model_max_tok_row, expander=exp_model)
            exp_model.add_row(self._model_max_tok_row)

            self._model_prewarm_row = Adw.SwitchRow(
                title=format_title_with_shortcut("Prewarm Prompt", "Alt+4"),
                subtitle="Send instructions while speaking (local KV cache)",
            )
            self._model_prewarm_row.connect("notify::active", lambda r, _p: self._on_model_field_changed("prewarm", r.get_active(), True))
            self._bind_shortcut("Alt+4", self._model_prewarm_row, expander=exp_model)
            exp_model.add_row(self._model_prewarm_row)

            self._add_rows(exp_model, [
                ("spin", "Decision Timeout (s)", "", "model", "timeout_s", 20, 5, 120, 1, {"shortcut": "Alt+5"}),
                ("spin", "Memory Window (s)", "Keep recent exchanges in context (0 = off)", "conversation", "memory_s", 180, 0, 3600, 15, {"shortcut": "Alt+6"}),
                ("spin", "Remembered Turns", "", "conversation", "turns", 4, 0, 20, 1, {"shortcut": "Alt+7"}),
                ("entry", "Fallback Route", "fallback", "route", "", False, "Leave empty for none", {"shortcut": "Alt+8"}),
                ("switch", "Send Folder Names to Model", "Opt-in: include top-level XDG/home/bookmarked folder names in model routing prompts (off keeps folder names local)", "model", "send_folder_names", False, {"strict_bool": True}),
            ])
            g_adv.add(exp_model)

            exp_agent = self._expander_row("Harness &amp; Safety Rules", "Overrides, permissions, and protected actions", shortcut="Alt+R", already_escaped=True)
            self._add_rows(exp_agent, [
                ("combo", "Harness Provider", "Inherit follows the main router provider; override here to pair a fast router with a heavier agent", "harness", "provider", provider_combo_options(include_inherit=True), "", {"shortcut": "Alt+Shift+1"}),
                ("entry", "Harness Model Override", "harness", "model", "", False, "Empty inherits router model (e.g. set Opus here while routing on Haiku/Sonnet)", {"shortcut": "Alt+Shift+2"}),
                ("combo", "Harness Reasoning Effort", "", "harness", "effort", EFFORT_OPTS, "medium", {"shortcut": "Alt+Shift+3"}),
                ("combo", "Permission Mode", "Agent tool permission policy (Manual prompts before running commands)", "harness", "permission_mode", [
                    ("Manual (Approval Preserving)", "manual"), ("Don't Ask", "dontAsk"),
                    ("Plan Only", "plan"), ("Accept Edits", "acceptEdits"), ("Auto", "auto"),
                    ("Bypass Permissions (requires opt-in)", "bypassPermissions"),
                ], "manual", {"shortcut": "Alt+Shift+4"}),
                ("switch", "Allow Bypass Permissions", "Explicit opt-in required before Bypass Permissions takes effect", "harness", "allow_bypass_permissions", False, {"initial": self._get("harness", "allow_bypass_permissions", False) is True}),
                ("entry", "Working Directory", "harness", "cwd", "~", {"shortcut": "Alt+Shift+5"}),
                ("spin", "Task Timeout (s)", "", "harness", "timeout_s", 120, 15, 600, 15, {"shortcut": "Alt+Shift+6"}),
                ("spin", "Session Keep-Alive (s)", "", "harness", "session_ttl_s", 600, 0, 3600, 30, {"shortcut": "Alt+Shift+7"}),
                ("spin", "Max Tool Steps (API / Local)", "", "harness", "max_steps", 8, 1, 25, 1, {"shortcut": "Alt+Shift+8"}),
                ("combo", "When Interrupted", "What happens when you speak while a command runs", "harness", "on_interrupt", [
                    ("Keep running in background", "background"),
                    ("Abort running task", "abort"),
                ], "background", {}),
                ("spin", "Max Concurrent Tasks", "Maximum simultaneous background harness tasks", "harness", "max_concurrent", 3, 1, 5, 1, {}),
                ("entry", "T3 Code Project", "t3", "project", "", False, "Auto-created Fogg workspace when empty", {}),
                ("entry", "T3 Code Provider Override", "t3", "provider", "", False, "Leave empty for T3 Code default", {}),
                ("entry", "T3 Code Model Override", "t3", "model", "", False, "Leave empty for T3 Code default", {}),
                ("switch", "Open T3 Code On Task Start", "Focus T3 Code automatically when a voice task starts", "t3", "open_on_start", False, {}),
                ("switch", "Local Harness Fallback", "Run locally if T3 Code is closed or unreachable", "t3", "fallback_to_local", True, {}),
                ("slider", "Confirmation Window", "", "safety", "confirm_timeout_s", 30, 5, 120, 5, lambda v: f"{int(v)} s", True, [(5, "5s"), (30, "30s"), (60, "60s"), (120, "120s")], {"shortcut": "Alt+Shift+9"}),
                ("entry", "Always-Confirm Routes", "safety", "confirm_routes", "lock", True, "Comma-separated", {"shortcut": "Alt+Shift+R"}),
                ("entry", "Always-Confirm Actions", "safety", "confirm_actions", "window:close, desktop:idle", True, "Comma-separated route:arg entries", {"shortcut": "Alt+Shift+A"}),
                ("entry", "Extra Risky Regex Patterns", "safety", "extra_patterns", "", True, "Comma-separated", {"shortcut": "Alt+Shift+P"}),
            ])
            g_adv.add(exp_agent)
            page.add(g_adv)

            self._sync_model_provider_widgets(self._active_model_prov)
            self._sync_harness_permission_widgets()
            self._apply_t3_connect_status(self._t3_conn_status)
            self._external_reload_hooks.append(self._sync_model_page_from_cfg)
            return page

        def _apply_t3_connect_status(self, st: dict | None) -> None:
            if not hasattr(self, "_t3_conn_row"):
                return
            self._t3_conn_status = st if isinstance(st, dict) else {}
            fmt = format_t3_connect_summary(self._t3_conn_status)
            self._t3_conn_row._title_lbl.set_markup(
                format_title_with_shortcut(fmt["title"], getattr(self._t3_conn_row, "_shortcut", None))
            )
            self._t3_conn_row._sub_lbl.set_text(fmt["subtitle"])
            self._t3_conn_badge.set_text(fmt["badge"])
            self._t3_conn_btn.set_label(fmt["action_label"])
            self._t3_conn_btn.set_sensitive(True)
            self._t3_conn_open_btn.set_visible(bool(fmt.get("show_open")))

        def _on_t3_connect_open(self, _btn) -> None:
            try:
                self.fogg.t3_open(self.cfg)
                self._toast("Opening T3 Code…")
            except Exception as e:
                self._flash_saved(f"Error: {e}", is_error=True)

        def _on_t3_connect_toggle(self, _btn) -> None:
            st = self._t3_conn_status or {}
            if st.get("connected"):
                try:
                    self.fogg.t3_disconnect(self.cfg)
                    new_st = self.fogg.t3_connection_status(self.cfg, check_live=False)
                    self._apply_t3_connect_status(new_st)
                    self._flash_saved("Disconnected · using local harness")
                    self._refresh_server_statuses_async()
                except Exception as e:
                    self._flash_saved(f"Error: {e}", is_error=True)
                return
            if not (st.get("cli_installed") or st.get("installed")):
                kind, argv = build_t3_action_argv(st)
                if argv:
                    run_bg(argv)
                    self._toast("Launching T3 Code installer…")
                else:
                    open_url(st.get("url") or "https://t3.codes")
                return
            self._t3_conn_btn.set_sensitive(False)
            self._t3_conn_btn.set_label("Connecting…")

            def _worker():
                try:
                    res = self.fogg.t3_connect(self.cfg)
                    live_st = self.fogg.t3_connection_status(self.cfg, check_live=True)
                    GLib.idle_add(self._on_t3_connect_done, res, live_st, "")
                except Exception as e:
                    live_st = self.fogg.t3_connection_status(self.cfg, check_live=True)
                    GLib.idle_add(self._on_t3_connect_done, None, live_st, str(e))

            threading.Thread(target=_worker, daemon=True).start()

        def _on_t3_connect_done(self, res, live_st, err: str) -> bool:
            self._apply_t3_connect_status(live_st)
            if err:
                self._flash_saved(err, is_error=True)
            else:
                proj_title = (res or {}).get("project_title") or "Fogg"
                self._flash_saved(f"Connected to T3 Code · {proj_title}")
                proj_sync = self._bound_syncers.get(("t3", "project"))
                if proj_sync and (res or {}).get("project"):
                    proj_sync(res["project"])
            return False

        def _sync_harness_permission_widgets(self) -> None:
            if not hasattr(self, "_ask_permissions_row"):
                return
            hs = self.fogg.harness_settings(self.cfg)
            ask_active, subtitle = format_command_permissions_state(hs)
            self._perm_syncing = True
            prev_loading = self._loading
            self._loading = True
            try:
                if self._ask_permissions_row.get_active() != ask_active:
                    self._ask_permissions_row.set_active(ask_active)
                self._ask_permissions_row.set_subtitle(GLib.markup_escape_text(subtitle))
                perm_sync = self._bound_syncers.get(("harness", "permission_mode"))
                if perm_sync:
                    perm_sync(hs["requested_permission_mode"])
                bypass_sync = self._bound_syncers.get(("harness", "allow_bypass_permissions"))
                if bypass_sync:
                    bypass_sync(bool(hs["allow_bypass_permissions"]))
            finally:
                self._loading = prev_loading
                self._perm_syncing = False

        def _on_ask_permissions_toggled(self, row, _param) -> None:
            if self._loading or self._perm_syncing:
                return
            ask = bool(row.get_active())
            try:
                applied = self.fogg.set_harness_ask_permissions(ask)
                h_cfg = self.cfg.setdefault("harness", {})
                h_cfg["permission_mode"] = applied[("harness", "permission_mode")]
                h_cfg["allow_bypass_permissions"] = applied[("harness", "allow_bypass_permissions")]
                self._sync_harness_permission_widgets()
                self._flash_saved(
                    "Saved · Ask before running commands" if ask else "Saved · Permissionless mode"
                )
            except Exception as e:
                self._sync_harness_permission_widgets()
                self._flash_saved(f"Error: {e}", is_error=True)

        def _sync_model_page_from_cfg(self) -> None:
            new_prov = self.fogg.provider_of(self.cfg)
            idx = next((i for i, (_, pid) in enumerate(self._model_prov_opts) if pid == new_prov), 0)
            self._model_syncing = True
            try:
                if self._model_prov_row._dropdown.get_selected() != idx:
                    self._model_prov_row._dropdown.set_selected(idx)
            finally:
                self._model_syncing = False
            self._sync_model_provider_widgets(new_prov)
            self._sync_harness_permission_widgets()
            if hasattr(self.fogg, "t3_connection_status"):
                self._apply_t3_connect_status(self.fogg.t3_connection_status(self.cfg, check_live=False))

        def _sync_model_provider_widgets(self, prov: str) -> None:
            self._model_syncing = True
            try:
                self._active_model_prov = prov
                spec = self.fogg.provider_spec(prov)
                ps = self.fogg.provider_settings(self.cfg, prov)
                self._model_prov_row._sub_lbl.set_text(spec["description"])
                self._model_prov_row._sub_lbl.set_visible(bool(spec["description"]))

                presets = list(spec["presets"]) + [("Custom model ID…", "__custom__")]
                self._model_preset_opts = presets
                self._model_preset_row._dropdown.set_model(Gtk.StringList.new([lbl for lbl, _ in presets]))
                cur_model = ps["model"]
                match_idx = next((i for i, (_, mid) in enumerate(presets) if mid == cur_model), len(presets) - 1)
                self._model_preset_row._dropdown.set_selected(match_idx)
                is_custom = presets[match_idx][1] == "__custom__"
                self._model_id_row._entry.set_text(cur_model)
                self._model_id_row.set_visible(is_custom)

                show_key = not bool(spec.get("is_cli"))
                self._model_key_row.set_visible(show_key)
                if show_key:
                    self._model_key_title.set_markup(format_title_with_shortcut(f"{spec['short_label']} API Key", "Alt+K"))
                    self._model_key_entry.set_text("")
                    self._refresh_active_api_key_badge()

                show_effort = bool(spec.get("supports_effort"))
                self._model_effort_row.set_visible(show_effort)
                if show_effort:
                    eff = ps.get("effort", "low")
                    e_idx = next((i for i, (_, v) in enumerate(EFFORT_OPTS) if v == eff), 0)
                    self._model_effort_row._dropdown.set_selected(e_idx)

                is_http = bool(spec.get("supports_endpoint"))
                is_local = prov == "local"
                self._model_local_endpoint_row.set_visible(is_http and is_local)
                self._model_cloud_endpoint_row.set_visible(is_http and not is_local)
                self._model_temp_row.set_visible(is_http)
                self._model_max_tok_row.set_visible(is_http)
                self._model_prewarm_row.set_visible(bool(spec.get("supports_prewarm")))
                if is_http:
                    self._model_local_endpoint_row._entry.set_text(ps["endpoint"])
                    self._model_cloud_endpoint_row._entry.set_text(ps["endpoint"])
                    self._model_temp_row.set_value(max(0.0, min(2.0, float(ps["temperature"]))))
                    self._model_max_tok_row.set_value(max(64, min(32768, int(ps["max_tokens"]))))
                    self._model_prewarm_row.set_active(bool(ps.get("prewarm", False)))

                self._sync_model_fallback_widget(prov)
            finally:
                self._model_syncing = False

        def _fallback_item_subtitle(self, pid: str) -> str:
            ps = self.fogg.provider_settings(self.cfg, pid)
            spec = self.fogg.provider_spec(pid)
            model = str(ps.get("model") or spec.get("default_model") or "")
            if spec.get("is_cli"):
                ost = self.fogg.omarchy_agent_status(pid) if hasattr(self.fogg, "omarchy_agent_status") else None
                if ost and ost.get("exhausted"):
                    status = "100% limit"
                elif ost and ost.get("needs_auth"):
                    status = "Needs sign-in"
                else:
                    import shutil
                    cmd = (ps.get("command") or [pid])[0]
                    status = "Ready" if shutil.which(os.path.expanduser(str(cmd))) else "CLI not installed"
            elif pid == "local":
                status = str(ps.get("endpoint") or "Local server")
            else:
                ks = self.fogg.provider_key_status(self.cfg, pid)
                status = "Ready" if (not ks["needs_key"] or ks["configured"]) else "Needs API key"
            return f"{model} · {status}" if model else status

        def _sync_model_fallback_widget(self, active_prov: str) -> None:
            if not hasattr(self, "_fb_group"):
                return
            state = fallback_chain_for_ui(self.fogg, self.cfg, active_prov)
            mode = state["mode"]
            items = state["items"]
            avail = state["available"]
            self._fb_items = list(items)

            self._fb_enable_row.set_active(mode != "off")
            if mode == "off":
                self._fb_enable_row.set_subtitle("Disabled — only your primary provider will be used")
            elif mode == "auto":
                if items:
                    names = " → ".join(self.fogg.provider_spec(p)["short_label"] for p in items)
                    self._fb_enable_row.set_subtitle(f"Default priority · {names}")
                else:
                    self._fb_enable_row.set_subtitle("Default priority · no other ready providers detected yet")
            else:
                names = " → ".join(self.fogg.provider_spec(p)["short_label"] for p in items)
                self._fb_enable_row.set_subtitle(f"Custom priority · {names}" if names else "Custom priority")
            self._fb_reset_btn.set_visible(mode != "auto")

            for old_row in self._fb_dynamic_rows:
                self._fb_group.remove(old_row)
            self._fb_dynamic_rows.clear()
            if self._fb_add_row.get_parent() is not None:
                self._fb_group.remove(self._fb_add_row)

            if mode != "off":
                for idx, pid in enumerate(items):
                    spec = self.fogg.provider_spec(pid)
                    row = Adw.ActionRow(
                        title=GLib.markup_escape_text(f"{idx + 1}. {spec['label']}"),
                        subtitle=GLib.markup_escape_text(self._fallback_item_subtitle(pid)),
                    )
                    btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2, valign=Gtk.Align.CENTER)
                    up_btn = Gtk.Button(
                        icon_name="go-up-symbolic",
                        valign=Gtk.Align.CENTER,
                        tooltip_text="Move up in priority",
                        sensitive=(idx > 0),
                    )
                    up_btn.add_css_class("flat")
                    up_btn.connect("clicked", lambda _b, i=idx: self._on_fallback_move(i, -1))
                    dn_btn = Gtk.Button(
                        icon_name="go-down-symbolic",
                        valign=Gtk.Align.CENTER,
                        tooltip_text="Move down in priority",
                        sensitive=(idx < len(items) - 1),
                    )
                    dn_btn.add_css_class("flat")
                    dn_btn.connect("clicked", lambda _b, i=idx: self._on_fallback_move(i, 1))
                    rm_btn = Gtk.Button(
                        icon_name="list-remove-symbolic",
                        valign=Gtk.Align.CENTER,
                        tooltip_text=f"Remove {spec['short_label']} from fallback priority",
                    )
                    rm_btn.add_css_class("flat")
                    rm_btn.connect("clicked", lambda _b, p=pid: self._on_fallback_remove(p))
                    btn_box.append(up_btn)
                    btn_box.append(dn_btn)
                    btn_box.append(rm_btn)
                    row.add_suffix(btn_box)
                    self._fb_group.add(row)
                    self._fb_dynamic_rows.append(row)

                self._fb_add_opts = [(self.fogg.provider_spec(p)["label"], p) for p in avail]
                if self._fb_add_opts:
                    self._fb_add_dropdown.set_model(Gtk.StringList.new([lbl for lbl, _ in self._fb_add_opts]))
                    self._fb_add_dropdown.set_selected(0)
                    self._fb_add_row.set_visible(True)
                    self._fb_group.add(self._fb_add_row)
                else:
                    self._fb_add_row.set_visible(False)

        def _commit_fallback_value(self, val) -> None:
            self._save_now("model", "fallback", val)
            if hasattr(self.fogg, "clear_all_provider_cooldowns"):
                self.fogg.clear_all_provider_cooldowns()
            self._model_syncing = True
            try:
                self._sync_model_fallback_widget(self._active_model_prov)
            finally:
                self._model_syncing = False

        def _refresh_active_api_key_badge(self) -> None:
            if not hasattr(self, "_model_key_badge") or bool(self.fogg.provider_spec(self._active_model_prov).get("is_cli")):
                return
            ks = self.fogg.provider_key_status(self.cfg, self._active_model_prov)
            txt, tip = format_key_status(ks)
            self._model_key_badge.set_text(txt)
            self._model_key_badge.set_tooltip_text(tip)

        def _on_model_provider_selected(self, row, _p) -> None:
            if self._loading or self._model_syncing:
                return
            idx = row.get_selected()
            if not (0 <= idx < len(self._model_prov_opts)):
                return
            prov = self._model_prov_opts[idx][1]
            self._save_now("model", "provider", prov)
            if hasattr(self.fogg, "clear_provider_cooldown"):
                self.fogg.clear_provider_cooldown(prov)
            self._sync_model_provider_widgets(prov)

        def _on_fallback_enabled_toggled(self, row, _p) -> None:
            if self._loading or self._model_syncing:
                return
            self._commit_fallback_value("auto" if row.get_active() else "off")

        def _on_fallback_reset(self) -> None:
            if self._loading or self._model_syncing:
                return
            self._commit_fallback_value("auto")

        def _on_fallback_move(self, index: int, delta: int) -> None:
            if self._loading or self._model_syncing:
                return
            new_items = move_fallback_item(self._fb_items, index, delta)
            self._commit_fallback_value(serialize_fallback_order(new_items))

        def _on_fallback_remove(self, pid: str) -> None:
            if self._loading or self._model_syncing:
                return
            new_items = remove_fallback_item(self._fb_items, pid)
            self._commit_fallback_value(serialize_fallback_order(new_items))

        def _on_fallback_add_clicked(self) -> None:
            if self._loading or self._model_syncing:
                return
            idx = self._fb_add_dropdown.get_selected()
            if not (0 <= idx < len(self._fb_add_opts)):
                return
            pid = self._fb_add_opts[idx][1]
            new_items = add_fallback_item(self._fb_items, pid)
            self._commit_fallback_value(serialize_fallback_order(new_items))

        def _on_model_preset_selected(self, row, _p) -> None:
            if self._loading or self._model_syncing:
                return
            idx = row.get_selected()
            if not (0 <= idx < len(self._model_preset_opts)):
                return
            mid = self._model_preset_opts[idx][1]
            if mid == "__custom__":
                self._model_id_row.set_visible(True)
                self._model_id_row._entry.grab_focus()
                return
            self._model_syncing = True
            try:
                self._model_id_row._entry.set_text(mid)
                self._model_id_row.set_visible(False)
            finally:
                self._model_syncing = False
            self._save_now(f"model.{self._active_model_prov}", "model", mid)

        def _on_model_effort_selected(self, row, _p) -> None:
            if self._loading or self._model_syncing:
                return
            idx = row.get_selected()
            if 0 <= idx < len(EFFORT_OPTS):
                self._save_now(f"model.{self._active_model_prov}", "effort", EFFORT_OPTS[idx][1])

        def _on_model_field_changed(self, key: str, value, immediate: bool) -> None:
            if self._loading or self._model_syncing:
                return
            if key == "model" and not value:
                return
            sec = f"model.{self._active_model_prov}"
            (self._save_now if immediate else self._save_debounced)(sec, key, value)

        def _save_api_key(self, prov: str) -> None:
            raw = self._model_key_entry.get_text().strip()
            if not raw:
                self._flash_saved("Enter an API key first", is_error=True)
                return
            try:
                self.fogg.set_provider_api_key(prov, raw)
                self._model_key_entry.set_text("")
                self._refresh_active_api_key_badge()
                self._flash_saved(f"Saved {self.fogg.provider_spec(prov)['short_label']} API key")
            except Exception as e:
                self._flash_saved(f"Key save failed: {e}", is_error=True)

        def _clear_api_key(self, prov: str) -> None:
            try:
                self.fogg.set_provider_api_key(prov, "")
                self._model_key_entry.set_text("")
                self._refresh_active_api_key_badge()
                self._flash_saved(f"Cleared {self.fogg.provider_spec(prov)['short_label']} key")
            except Exception as e:
                self._flash_saved(f"Key clear failed: {e}", is_error=True)

        def _test_model_connection(self) -> None:
            self._flush_pending()
            self._model_test_btn.set_sensitive(False)
            self._model_test_btn.set_label("Testing…")

            def _worker():
                try:
                    r = subprocess.run([FOGG_BIN, "model", "test"], capture_output=True, text=True, timeout=30)
                    lines = (r.stdout or r.stderr or "").strip().splitlines()
                    msg = lines[0] if lines else ("OK" if r.returncode == 0 else "Model test failed")
                except Exception as e:
                    msg = f"Test failed: {e}"

                def _done():
                    self._model_test_btn.set_sensitive(True)
                    self._model_test_btn.set_label("Test [Alt+T]")
                    self._toast(msg[:140], timeout=4)
                    return False

                GLib.idle_add(_done)

            threading.Thread(target=_worker, daemon=True).start()

        # ------------------------------------------------ Page 4: Overlay --

        def _build_overlay_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Overlay", icon_name="preferences-desktop-display-symbolic")
            talk_keys = self._system_hotkeys.get("talk") or []

            g_main = Adw.PreferencesGroup(title="Spark &amp; Captions")
            overlay_style_opts = [
                ("Nestled Cradle (Silk-in-Fog + Orb)", "cradle"),
                ("Fog Ribbon (Volumetric Mist)", "fog"),
                ("Silk Ribbon (Full Color)", "silk"),
                ("Original Orb (Classic)", "orb"),
            ]
            cur_overlay_style = str(self._get("overlay", "style", "cradle") or "cradle").strip().lower()
            try:
                cur_overlay_style = self.fogg.normalize_setting("overlay", "style", cur_overlay_style)
            except Exception:
                cur_overlay_style = "cradle"
            overlay_style_row = self._combo_row(
                "Overlay Style",
                "Nestled Cradle seats the orb in mist that clears to a warm wisp on follow-up",
                "overlay", "style",
                overlay_style_opts,
                cur_overlay_style,
                shortcut="Alt+Y",
            )
            g_main.add(overlay_style_row)
            dictation_style_opts = [("Same as Overlay Style", "")] + overlay_style_opts
            try:
                cur_dictation_style = self.fogg.normalize_setting("overlay", "dictation_style", self._get("overlay", "dictation_style", "fog"))
            except Exception:
                cur_dictation_style = "fog"
            g_main.add(self._combo_row(
                "Dictation Style",
                "Design shown while dictating (default: pure Fog Ribbon); Overlay Style drives Fogg's own turns",
                "overlay", "dictation_style",
                dictation_style_opts,
                cur_dictation_style,
            ))
            on_omarchy = bool(self.fogg.is_omarchy()) if hasattr(self.fogg, "is_omarchy") else True
            orb_theme_opts = [
                ("Omarchy Theme (Auto)" if on_omarchy else "System Theme (Auto / Classic)", "omarchy"),
                ("Classic Prism", "classic"),
                ("Custom Colors", "custom"),
            ]
            cur_orb_theme = str(self._get("overlay", "theme", "omarchy") or "omarchy").strip().lower()
            if cur_orb_theme not in ("omarchy", "classic", "custom"):
                cur_orb_theme = "omarchy"
            orb_theme_row = self._combo_row(
                "Orb Theme",
                (
                    "Adapts the spark orb and caption bubble live to the active Omarchy theme"
                    if on_omarchy
                    else "Adapts to the desktop theme when present, otherwise uses Classic Prism"
                ),
                "overlay", "theme",
                orb_theme_opts,
                cur_orb_theme,
                shortcut="Alt+O",
            )
            g_main.add(orb_theme_row)
            self._add_rows(g_main, [
                ("combo", "Top-Bar Icon", "Monochrome adapts to the active desktop theme", "overlay", "tray_icon", [
                    ("Monochrome (Theme-adaptive)", "monochrome"),
                    ("Color (Spark Orb)", "color"),
                ], "monochrome", {"shortcut": "Alt+I"}),
                ("slider", "Orb Size", "", "overlay", "size", 180, 80, 360, 10, lambda v: f"{int(v)} px", True, [(80, "80"), (180, "180"), (280, "280"), (360, "360")], {"shortcut": "Alt+S"}),
                ("switch", "Show What Was Heard", "Display your transcript above the reply", "overlay", "show_heard", True, {"shortcut": "Alt+H"}),
                ("switch", "Keep Caption While Active", "Keep text visible until Fogg hides", "overlay", "keep_caption", True, {"shortcut": "Alt+K"}),
            ])
            page.add(g_main)

            g_keys = Adw.PreferencesGroup(title="Activation Button")
            ks = self.fogg.keys_settings(self.cfg)
            ap_row = self._combo_row(
                "Press While Active",
                "While thinking or speaking; tapping a latched recording sends if spoken or cancels if silent",
                "keys", "active_press",
                [
                    ("Open New Session / Interrupt & Listen", "interrupt"),
                    ("Deactivate (Tap to Dismiss · Hold to Reply)", "deactivate"),
                ],
                ks["active_press"],
                shortcut=["Alt+P"] + talk_keys[:2],
            )
            dt_opts = [
                ("Mute / Unmute Spoken Voice", "mute_voice"),
                ("Run Custom Command", "command"),
                ("Disabled", "off"),
            ]
            dt_sc = ["Alt+D"] + ([f"2× {talk_keys[0]}"] if talk_keys else [])
            dt_row = self._combo_row(
                "Double-Tap Action",
                "Two quick taps on the activation button",
                "keys", "double_tap_action",
                dt_opts,
                ks["double_tap_action"],
                shortcut=dt_sc,
            )
            dt_cmd_row = self._cmd_entry_row(
                "Custom Double-Tap Command",
                "keys", "double_tap",
                subtitle="Command run when Double-Tap Action is set to Custom Command",
                placeholder="e.g. omarchy-toggle-nightlight",
                shortcut="Alt+M",
            )
            dt_cmd_row.set_visible(ks["double_tap_action"] == "command")

            def _sync_dt_cmd_vis(dd, _p=None):
                idx = dd.get_selected()
                dt_cmd_row.set_visible(0 <= idx < len(dt_opts) and dt_opts[idx][1] == "command")

            dt_row._dropdown.connect("notify::selected", _sync_dt_cmd_vis)
            g_keys.add(ap_row)
            g_keys.add(dt_row)
            g_keys.add(dt_cmd_row)
            self._add_rows(g_keys, [
                ("spin", "Double-Tap Window (ms)", "Max gap between two taps", "keys", "double_ms", 400, 100, 1500, 25, {"shortcut": "Alt+W"}),
                ("spin", "Tap-to-Latch Threshold (ms)", "Shorter presses tap; longer holds push-to-talk", "keys", "tap_ms", 250, 50, 1000, 25, {"shortcut": "Alt+L"}),
            ])
            page.add(g_keys)

            g_more = Adw.PreferencesGroup()
            defaults = ["#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"]
            cur = (list(self._get("overlay", "colors", defaults)) + defaults)[:4]
            exp_colors = self._expander_row("Orb Colors", "Four shader palette colors", shortcut="Alt+C")
            preview_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, valign=Gtk.Align.CENTER)
            self._color_entries = []
            self._color_dots = []
            for idx, lbl in enumerate(("Primary Glow", "Secondary Glow", "Accent Swirl", "Highlight Warmth")):
                dot = Gtk.DrawingArea(content_width=12, content_height=12, valign=Gtk.Align.CENTER)
                dot._hex_color = str(cur[idx])
                dot.set_draw_func(self._draw_swatch)
                preview_box.append(dot)
                self._color_dots.append(dot)

                swatch = Gtk.DrawingArea(content_width=22, content_height=22, valign=Gtk.Align.CENTER)
                swatch._hex_color = str(cur[idx])
                swatch.set_draw_func(self._draw_swatch)
                erow = self._input_row(lbl, placeholder=defaults[idx], prefix=swatch, shortcut=f"Alt+{idx + 1}", expander=exp_colors)
                erow._entry.set_text(str(cur[idx]))
                self._color_entries.append((erow._entry, swatch))
                erow._entry.connect("changed", lambda _e, i=idx: self._on_color_changed(i))
                exp_colors.add_row(erow)
            exp_colors.add_suffix(preview_box)
            exp_colors.set_visible(cur_orb_theme == "custom")

            def _sync_orb_colors_vis(dd, _p=None):
                idx = dd.get_selected()
                exp_colors.set_visible(0 <= idx < len(orb_theme_opts) and orb_theme_opts[idx][1] == "custom")

            orb_theme_row._dropdown.connect("notify::selected", _sync_orb_colors_vis)
            self._bound_syncers[("overlay", "colors")] = self._sync_colors
            g_more.add(exp_colors)

            exp_adv = self._expander_row("Timing &amp; Rendering", "Position, reactivity, CPU mode, and typing delay", shortcut="Alt+T", already_escaped=True)
            self._add_rows(exp_adv, [
                ("slider", "Bottom Margin", "", "overlay", "bottom", 56, 0, 240, 4, lambda v: f"{int(v)} px", True, {"shortcut": "Alt+5"}),
                ("slider", "Voice Reactivity", "", "overlay", "sensitivity", 1.0, 0.2, 3.0, 0.1, lambda v: f"{float(v):.1f}x", {"shortcut": "Alt+6"}),
                ("spin", "Result Hold Duration (ms)", "", "overlay", "done_ms", 1300, 300, 10000, 100, {"shortcut": "Alt+7"}),
                ("spin", "Reading Time per Char (ms)", "", "overlay", "answer_ms_per_char", 55, 10, 200, 5, {"shortcut": "Alt+8"}),
                ("switch", "Software Rendering (CPU)", "Standalone overlay only (fogg-overlay.service) · restart overlay after changing", "overlay", "software", False, {"shortcut": "Alt+9"}),
                ("spin", "Typing Character Delay (ms)", "", "typing", "delay_ms", 1, 0, 50, 1, {"shortcut": "Alt+0"}),
            ])
            g_more.add(exp_adv)
            page.add(g_more)
            return page

        def _draw_swatch(self, area, cr, w, h) -> None:
            r, g, b = (c / 255.0 for c in parse_hex_rgb(getattr(area, "_hex_color", "#7aa2f7"), (122, 162, 247)))
            rad = min(5.0, min(w, h) / 2.0)
            cr.new_sub_path()
            for cx, cy, a1, a2 in ((w - rad, rad, -1.5708, 0.0), (w - rad, h - rad, 0.0, 1.5708), (rad, h - rad, 1.5708, 3.14159), (rad, rad, 3.14159, 4.71239)):
                cr.arc(cx, cy, rad, a1, a2)
            cr.close_path()
            cr.set_source_rgb(r, g, b)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.28)
            cr.set_line_width(1.0)
            cr.stroke()

        def _on_color_changed(self, idx: int) -> None:
            if self._loading:
                return
            erow, swatch = self._color_entries[idx]
            val = erow.get_text().strip()
            swatch._hex_color = val
            swatch.queue_draw()
            if idx < len(self._color_dots):
                self._color_dots[idx]._hex_color = val
                self._color_dots[idx].queue_draw()
            vals = [r.get_text().strip() for r, _ in self._color_entries]
            if all(len(v) == 7 and v.startswith("#") for v in vals):
                self._save_debounced("overlay", "colors", vals, delay_ms=300)

        def _sync_colors(self, new_val) -> None:
            if not isinstance(new_val, (list, tuple)) or len(new_val) < 4:
                return
            for idx, (erow, swatch) in enumerate(self._color_entries):
                if erow.has_focus():
                    continue
                val = str(new_val[idx]).strip()
                if erow.get_text() != val:
                    erow.set_text(val)
                swatch._hex_color = val
                swatch.queue_draw()
                if idx < len(self._color_dots):
                    self._color_dots[idx]._hex_color = val
                    self._color_dots[idx].queue_draw()

        # ------------------------------------------------- Page 5: System --

        def _build_system_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="System", icon_name="preferences-system-symbolic")

            self._learned_group = Adw.PreferencesGroup(title="Learned Preferences")
            self._learned_clear_btn = Gtk.Button(label="Clear All [Alt+X]", valign=Gtk.Align.CENTER, tooltip_text="Clear all learned preferences (Alt+X)")
            self._learned_clear_btn.add_css_class("flat")
            self._learned_clear_btn.connect("clicked", lambda _b: self._on_clear_learned_rules())
            self._learned_group.set_header_suffix(self._learned_clear_btn)
            self._bind_shortcut("Alt+X", self._learned_clear_btn)

            add_rule_btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
            add_rule_btn.add_css_class("suggested-action")
            add_rule_btn.connect("clicked", lambda _b: self._on_add_learned_rule())
            self._learned_add_row = self._input_row(
                "Add a Preference Rule",
                placeholder="e.g. Keep replies short",
                suffix=add_rule_btn,
                shortcut="Alt+A",
            )
            self._learned_add_row._entry.connect("activate", lambda _e: self._on_add_learned_rule())
            self._learned_group.add(self._learned_add_row)
            self._learned_rule_rows: list[Adw.ActionRow] = []
            self._rebuild_learned_rules_rows()
            self._external_reload_hooks.append(self._rebuild_learned_rules_rows)
            page.add(self._learned_group)

            core_rules = tuple(getattr(self.fogg, "CORE_BEHAVIOR_RULES", ()))
            g_core = Adw.PreferencesGroup()
            exp_core = self._expander_row(
                "Built-in Core Behavior",
                f"{len(core_rules)} always-active rules",
                shortcut="Alt+B",
            )
            for rule in core_rules:
                crow = Adw.ActionRow(title=GLib.markup_escape_text(rule))
                crow.set_activatable(False)
                exp_core.add_row(crow)
            g_core.add(exp_core)

            self._services_exp = self._expander_row("Background Services", "Checking status…", shortcut="Alt+S")
            self._voice_status_row = self._service_row("Voice TTS", "Checking…", "Restart", self.fogg.VOICE_UNIT, "Voice server", shortcut="Alt+1", expander=self._services_exp)
            self._stt_status_row = self._service_row("Whisper Live STT", "Checking…", "Restart", self.fogg.STT_UNIT, "Subtitles server", shortcut="Alt+2", expander=self._services_exp)
            self._wake_status_row = self._service_row("Wake Listener", "Checking…", "Restart", self.fogg.WAKE_UNIT, "Wake listener", shortcut="Alt+3", expander=self._services_exp)
            self._overlay_status_row = self._service_row("Spark Overlay", "Checking…", "Restart", self.fogg.UNIT, "Overlay", shortcut="Alt+4", expander=self._services_exp)
            for srow in (self._voice_status_row, self._stt_status_row, self._wake_status_row, self._overlay_status_row):
                self._services_exp.add_row(srow)
            g_core.add(self._services_exp)
            page.add(g_core)

            g_privacy = Adw.PreferencesGroup(title="Privacy")
            g_privacy.add(self._switch_row(
                "Privacy-Respecting Telemetry",
                "Sends a resettable random ID, daily counts, hardware tiers & built-in preset flags (custom model/file names redacted) — never audio, transcripts, prompts, or titles · inspect: fogg telemetry preview",
                "telemetry", "enabled", False,
                initial=bool(self.fogg.telemetry_settings(self.cfg)["enabled"]),
                shortcut="Alt+U",
            ))
            page.add(g_privacy)

            self._t3_status = self.fogg.t3_code_status(self.cfg)
            si = self.fogg.self_improve_settings(self.cfg)
            evolve_on = bool(self.fogg.self_improve_enabled(self.cfg))

            g_dev = Adw.PreferencesGroup(title="Self-Upgrades (Dev)")
            self._t3_badge = Gtk.Label(label="", valign=Gtk.Align.CENTER)
            self._t3_badge.add_css_class("fogg-value-pill")
            self._t3_action_btn = Gtk.Button(label="Open T3 Code", valign=Gtk.Align.CENTER, tooltip_text="Open or install T3 Code (Alt+T)")
            self._t3_action_btn.connect("clicked", self._on_t3_action)
            self._t3_status_row = self._status_action_row(
                "T3 Code", "Checking…", self._t3_badge, [self._t3_action_btn], shortcut="Alt+T",
            )
            self._bind_shortcut("Alt+T", self._t3_action_btn)

            self._evolve_thread_badge = Gtk.Label(label="Idle", valign=Gtk.Align.CENTER)
            self._evolve_thread_badge.add_css_class("fogg-value-pill")
            self._evolve_cancel_btn = Gtk.Button(
                label="Cancel Upgrade",
                valign=Gtk.Align.CENTER,
                tooltip_text="Immediately interrupt the running T3 Code upgrade and clear queued prompts (Alt+C)",
            )
            self._evolve_cancel_btn.set_sensitive(False)
            self._evolve_cancel_btn.connect("clicked", self._on_evolve_cancel)
            self._evolve_thread_row = self._status_action_row(
                "Active T3 Code Upgrade", "Checking…", self._evolve_thread_badge, [self._evolve_cancel_btn], shortcut="Alt+C",
            )
            self._bind_shortcut("Alt+C", self._evolve_cancel_btn)

            self._env_badge = Gtk.Label(label="", valign=Gtk.Align.CENTER)
            self._env_badge.add_css_class("fogg-value-pill")
            env_fmt = format_runtime_env_summary({
                "is_dev_sandbox": getattr(self.fogg, "IS_DEV_SANDBOX", False),
                "install_dir": getattr(self.fogg, "HERE", HERE),
                "config_dir": getattr(self.fogg, "CONFIG_DIR", ""),
            })
            self._env_badge.set_text(env_fmt["badge"])
            self._env_status_row = self._status_action_row(
                "Runtime Environment", env_fmt["subtitle"], self._env_badge, [],
            )

            exp_evolve = self._expander_row("Self-Upgrade Options", "Worktree isolation, fallback terminal, thread mode, and overrides", shortcut="Alt+O")
            exp_evolve.add_row(self._switch_row(
                "Isolated Git Worktrees",
                "Launch each T3 Code upgrade thread in its own git worktree",
                "self_improve", "worktree", True,
                initial=bool(si.get("worktree", True)),
                shortcut="Alt+5", expander=exp_evolve,
            ))
            self._dev_repo_row = Adw.ActionRow(
                title=format_title_with_shortcut("Dev Repository", "Alt+6"),
                subtitle=GLib.markup_escape_text(f"{si['repo']}  ·  promote via bin/install"),
            )
            self._bind_shortcut("Alt+6", self._dev_repo_row, expander=exp_evolve)
            exp_evolve.add_row(self._dev_repo_row)
            self._add_rows(exp_evolve, [
                ("combo", "When T3 Code Is Unavailable", "", "self_improve", "fallback", [
                    ("Open in Terminal", "terminal"), ("Disabled (Error only)", "none"),
                ], si["fallback"], {"shortcut": "Alt+7"}),
            ])
            self._t3_fallback_row = Adw.ActionRow(
                title=format_title_with_shortcut("Detected Terminal Fallback", "Alt+8"),
                subtitle="Checking…",
            )
            self._bind_shortcut("Alt+8", self._t3_fallback_row, expander=exp_evolve)
            exp_evolve.add_row(self._t3_fallback_row)
            self._add_rows(exp_evolve, [
                ("combo", "T3 Code Thread Mode", "", "self_improve", "thread_mode", [
                    ("Persistent (reuse thread)", "persistent"), ("Fresh thread per request", "per_request"),
                ], si["thread_mode"], {"shortcut": "Alt+9"}),
                ("spin", "Context Log Turns", "Recent dialogue turns attached to T3 prompts (0 = minimal)", "self_improve", "context_turns", 0, 0, 12, 1, {"shortcut": "Alt+0"}),
                ("cmd", "Terminal Command Override", "self_improve", "terminal_command", {"shortcut": "Alt+Shift+1"}),
                ("cmd", "Agent CLI Override", "self_improve", "agent_command", {"shortcut": "Alt+Shift+2"}),
            ])

            def _on_evolve_toggle(on: bool) -> None:
                exp_evolve.set_visible(bool(on))
                self._evolve_thread_row.set_visible(bool(on))
                if on:
                    self._refresh_server_statuses_async()
                    st = self._t3_status or {}
                    si_cur = self.fogg.self_improve_settings(self.cfg)
                    if not st.get("installed") and not (si_cur["fallback"] == "terminal" and st.get("fallback_ready")):
                        self._toast(
                            "Learned preferences ready · install T3 Code or a coding CLI for code upgrades"
                        )

            g_dev.add(self._switch_row(
                "Enable Voice Self-Upgrades", "Dev mode · speak upgrades aloud",
                "self_improve", "enabled", False,
                extra_cb=_on_evolve_toggle,
                initial=evolve_on,
                shortcut="Alt+E",
            ))
            g_dev.add(self._env_status_row)
            g_dev.add(self._t3_status_row)
            g_dev.add(self._evolve_thread_row)
            g_dev.add(exp_evolve)
            self._evolve_thread_row.set_visible(evolve_on)
            exp_evolve.set_visible(evolve_on)
            page.add(g_dev)

            self._apply_t3_status(self._t3_status)
            self._apply_evolve_thread_status(
                self.fogg.evolve_thread_status(self.cfg, check_live=False)
                if hasattr(self.fogg, "evolve_thread_status") else None
            )
            return page

        def _rebuild_learned_rules_rows(self) -> None:
            if not hasattr(self, "_learned_group"):
                return
            for old in self._learned_rule_rows:
                self._learned_group.remove(old)
            self._learned_rule_rows.clear()
            rules = self.fogg.learned_rules(self.cfg)
            if hasattr(self, "_learned_clear_btn"):
                self._learned_clear_btn.set_visible(bool(rules))
            if not rules:
                empty = Adw.ActionRow(
                    title="No learned preferences yet",
                    subtitle="Teach preferences by voice or add one above",
                )
                self._learned_group.add(empty)
                self._learned_rule_rows.append(empty)
                return
            for rule in rules:
                row = Adw.ActionRow(title=GLib.markup_escape_text(rule))
                rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Remove preference")
                rm.add_css_class("flat")
                rm.connect("clicked", lambda _b, r_txt=rule: self._on_remove_learned_rule(r_txt))
                row.add_suffix(rm)
                self._learned_group.add(row)
                self._learned_rule_rows.append(row)

        def _on_add_learned_rule(self) -> None:
            text = self._learned_add_row._entry.get_text().strip()
            if not text:
                return
            try:
                self.fogg.learned_apply(self.cfg, "add", text)
                self._learned_add_row._entry.set_text("")
                self._rebuild_learned_rules_rows()
                self._flash_saved("Saved · learned.md")
            except Exception as e:
                self._flash_saved(f"Error: {e}", is_error=True)

        def _on_remove_learned_rule(self, rule_text: str) -> None:
            try:
                rules = [r for r in self.fogg.learned_rules(self.cfg) if r != rule_text]
                self.fogg.learned_save(self.cfg, rules)
                self._rebuild_learned_rules_rows()
                self._flash_saved("Removed preference")
            except Exception as e:
                self._flash_saved(f"Error: {e}", is_error=True)

        def _on_clear_learned_rules(self) -> None:
            try:
                self.fogg.learned_apply(self.cfg, "clear", "")
                self._rebuild_learned_rules_rows()
                self._flash_saved("Cleared learned preferences")
            except Exception as e:
                self._flash_saved(f"Error: {e}", is_error=True)

        def _apply_t3_status(self, st: dict) -> None:
            self._t3_status = st or {}
            fmt = format_t3_status_summary(self._t3_status)
            if hasattr(self, "_t3_status_row"):
                self._t3_status_row._title_lbl.set_markup(
                    format_title_with_shortcut(fmt["title"], getattr(self._t3_status_row, "_shortcut", None))
                )
                self._t3_status_row._sub_lbl.set_text(fmt["subtitle"])
                self._t3_badge.set_text(fmt["badge"])
                self._t3_action_btn.set_label(fmt["action_label"])
            if hasattr(self, "_t3_fallback_row"):
                if self._t3_status.get("fallback_ready"):
                    term = self._t3_status.get("fallback_terminal") or "terminal"
                    agent = self._t3_status.get("fallback_agent") or ""
                    self._t3_fallback_row.set_subtitle(GLib.markup_escape_text(f"{term} · {agent}"))
                elif self._t3_status.get("fallback_terminal"):
                    term = self._t3_status.get("fallback_terminal")
                    self._t3_fallback_row.set_subtitle(
                        GLib.markup_escape_text(f"{term} found · no coding CLI detected (set Agent CLI Override or install claude/codex)")
                    )
                else:
                    self._t3_fallback_row.set_subtitle("No terminal detected")

        def _on_t3_action(self, _btn) -> None:
            kind, argv = build_t3_action_argv(self._t3_status)
            if argv:
                run_bg(argv)
                self._toast("Opening T3 Code…" if kind == "open" else "Launching T3 Code installer…")
            else:
                open_url(self._t3_status.get("url") or "https://t3.codes")

        def _apply_evolve_thread_status(self, st: dict | None) -> None:
            if not hasattr(self, "_evolve_thread_row"):
                return
            info = st if isinstance(st, dict) else {}
            active = bool(info.get("active"))
            title = str(info.get("title") or "").strip()
            status_txt = str(info.get("status") or "").strip().lower()
            tid = str(info.get("thread_id") or "").strip()
            if active:
                badge = status_txt.capitalize() if status_txt and status_txt != "unknown" else "Running"
                cnt = int(info.get("active_count") or 1)
                sub = f"{title or tid} · {cnt} active" if cnt > 1 else (title or tid or "T3 Code upgrade running")
                self._evolve_thread_badge.set_text(badge)
                self._evolve_thread_row._sub_lbl.set_text(sub)
                self._evolve_cancel_btn.set_sensitive(True)
                self._evolve_cancel_btn.add_css_class("destructive-action")
            else:
                self._evolve_thread_badge.set_text(status_txt.capitalize() if status_txt and status_txt != "unknown" else "Idle")
                self._evolve_thread_row._sub_lbl.set_text(
                    f"Last: {title or tid}" if (title or tid) else "No running T3 Code upgrade"
                )
                self._evolve_cancel_btn.set_sensitive(False)
                self._evolve_cancel_btn.remove_css_class("destructive-action")

        def _on_evolve_cancel(self, _btn) -> None:
            if not hasattr(self.fogg, "evolve_cancel"):
                return
            self._evolve_cancel_btn.set_sensitive(False)
            self._toast("Stopping T3 Code upgrade…", timeout=2)

            def _worker():
                try:
                    res = self.fogg.evolve_cancel(self.cfg)
                    msg = res.get("message") or ("Stopped T3 Code upgrade." if res.get("ok") else res.get("error") or "Cancel failed")
                    is_err = not bool(res.get("ok"))
                except Exception as e:
                    msg = f"Cancel failed: {e}"
                    is_err = True
                GLib.idle_add(self._flash_saved if not is_err else lambda m: self._flash_saved(m, is_error=True), msg)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        # ---------------------------------------- background status ops --

        def _restart_service(self, unit: str, label: str) -> None:
            self._toast(f"Restarting {label}…", timeout=2)

            def _worker():
                r = subprocess.run(["systemctl", "--user", "restart", unit], capture_output=True, text=True)
                msg = f"{label} restarted" if r.returncode == 0 else (r.stderr or "restart failed").strip().splitlines()[-1]
                GLib.idle_add(self._toast, msg, 3)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _refresh_server_statuses_async(self) -> bool:
            def _probe():
                evolve_st = None
                if hasattr(self.fogg, "evolve_thread_status") and self.fogg.self_improve_enabled(self.cfg):
                    try:
                        evolve_st = self.fogg.evolve_thread_status(self.cfg, check_live=True)
                    except Exception:
                        evolve_st = None
                ov_unit = service_active(self.fogg.UNIT)
                ov_plugin = False
                if not ov_unit and hasattr(self.fogg, "overlay_send"):
                    try:
                        ov_plugin = bool(self.fogg.overlay_send({"state": "ping"}))
                    except Exception:
                        ov_plugin = False
                ov_mode = "standalone" if ov_unit else ("plugin" if ov_plugin else "stopped")
                GLib.idle_add(
                    self._apply_server_statuses,
                    self.fogg.voice_health(self.cfg, timeout=1.0),
                    self.fogg.subtitles_endpoint(self.cfg),
                    self.fogg.stt_health(self.cfg, timeout=1.0) if hasattr(self.fogg, "stt_health") else None,
                    service_active(self.fogg.WAKE_UNIT),
                    ov_mode,
                    self.fogg.t3_code_status(self.cfg, check_running=True),
                    self.fogg.system_audio_muted() if hasattr(self.fogg, "system_audio_muted") else False,
                    self.fogg.mic_is_muted() if hasattr(self.fogg, "mic_is_muted") else False,
                    evolve_st,
                )

            threading.Thread(target=_probe, daemon=True).start()
            return False

        def _apply_server_statuses(
            self, voice_info, stt_ep, stt_info=None, wake_active: bool = False, overlay_state: object = False,
            t3_status=None, sys_audio_muted: bool = False, mic_muted: bool = False,
            evolve_thread_status=None,
        ) -> bool:
            voice_ready = bool(voice_info and voice_info.get("ready"))
            stt_ready = bool(stt_ep)
            if isinstance(overlay_state, str):
                overlay_mode = overlay_state
                overlay_active = overlay_state != "stopped"
            else:
                overlay_active = bool(overlay_state)
                overlay_mode = "standalone" if overlay_active else "stopped"
            self._sync_voice_mute_ui(bool(self.fogg.voice_enabled(self.cfg)))
            if hasattr(self, "_sys_mute_switch"):
                self._sys_mute_syncing = True
                try:
                    self._sys_mute_switch.set_active(bool(sys_audio_muted))
                    self._sys_mute_switch.set_subtitle(
                        "System audio output is muted" if sys_audio_muted else "System audio output is active"
                    )
                finally:
                    self._sys_mute_syncing = False
            if hasattr(self, "_mic_mute_switch"):
                self._mic_mute_syncing = True
                try:
                    self._mic_mute_switch.set_active(bool(mic_muted))
                    self._mic_mute_switch.set_subtitle(
                        "Microphone is muted" if mic_muted else "Microphone is active"
                    )
                finally:
                    self._mic_mute_syncing = False
            if hasattr(self, "_services_exp"):
                self._services_exp.set_subtitle(
                    format_services_summary(voice_ready, stt_ready, wake_active, overlay_active)
                )
            if hasattr(self, "_voice_status_row"):
                if voice_ready:
                    if voice_info.get("status") == "standby" or voice_info.get("loaded") is False:
                        self._voice_status_row.set_subtitle(
                            GLib.markup_escape_text(f"Standby (GPU idle) · {voice_info.get('backend') or 'kokoro'}")
                        )
                    else:
                        self._voice_status_row.set_subtitle(
                            GLib.markup_escape_text(f"Ready · {voice_info.get('backend') or 'kokoro'} · {voice_info.get('speaker', '')}")
                        )
                elif voice_info:
                    self._voice_status_row.set_subtitle(GLib.markup_escape_text(f"Status: {voice_info.get('status', 'starting')}"))
                else:
                    self._voice_status_row.set_subtitle("Stopped")
            if hasattr(self, "_stt_status_row"):
                if stt_ready:
                    if isinstance(stt_info, dict) and (stt_info.get("state") == "standby" or stt_info.get("loaded") is False):
                        self._stt_status_row.set_subtitle(GLib.markup_escape_text(f"Standby (GPU idle) · {stt_ep}"))
                    else:
                        self._stt_status_row.set_subtitle(GLib.markup_escape_text(f"Ready · {stt_ep}"))
                else:
                    self._stt_status_row.set_subtitle("Stopped")
            if hasattr(self, "_wake_status_row"):
                self._wake_status_row.set_subtitle("Active" if wake_active else "Stopped")
            if hasattr(self, "_overlay_status_row"):
                if overlay_mode == "plugin":
                    ov_txt = "Running (Omarchy shell plugin)"
                elif overlay_mode == "standalone":
                    ov_txt = "Running (standalone)"
                else:
                    ov_txt = "Stopped"
                self._overlay_status_row.set_subtitle(ov_txt)
            if hasattr(self, "_wake_switch"):
                prev, self._loading = self._loading, True
                self._wake_switch.set_active(wake_active)
                self._wake_switch.set_subtitle('Active · listening for "Fogg"' if wake_active else "Off · press talk key or enable")
                self._loading = prev
            if t3_status is not None:
                self._apply_t3_status(t3_status)
                if hasattr(self.fogg, "t3_connection_status"):
                    ts = self.fogg.t3_settings(self.cfg)
                    merged = {
                        **t3_status,
                        "connected": bool(ts["connected"]),
                        "project": ts["project"],
                        "effective_project": ts["project"] or self.fogg.t3_default_workspace(),
                        "project_title": ts["project_title"],
                        "provider": ts["provider"],
                        "model": ts["model"],
                        "open_on_start": ts["open_on_start"],
                        "fallback_to_local": ts["fallback_to_local"],
                    }
                    self._apply_t3_connect_status(merged)
            if evolve_thread_status is not None:
                self._apply_evolve_thread_status(evolve_thread_status)
            return False

    fogg_probe = load_fogg()
    is_dev_app = bool(getattr(fogg_probe, "IS_DEV_SANDBOX", False))
    settings_app_id = "dev.fogg.SettingsDev" if is_dev_app else "dev.fogg.Settings"

    class FoggSettingsApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id=settings_app_id, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
            self._win: FoggSettingsWindow | None = None

        def _present(self, page: str, force_select: bool = False) -> None:
            if self._win is None:
                self._win = FoggSettingsWindow(self, page=page)
                if is_dev_app:
                    self._win.set_title("Fogg Settings (Dev)")
                self._win.connect("destroy", lambda _w: setattr(self, "_win", None))
            else:
                self._win._reload_external_config()
                if force_select:
                    self._win._select_page(page)
            self._win.present()

        def do_activate(self) -> None:
            self._present(initial_page)

        def do_command_line(self, command_line) -> int:
            args = command_line.get_arguments()[1:]
            self._present(_parse_page_arg(args), force_select=any(a.startswith("--page") for a in args))
            return 0

    return FoggSettingsApp().run([argv[0]] + argv[1:])


def main() -> int:
    return run_app(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
