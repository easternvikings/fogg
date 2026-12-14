"""Shared helpers for fogg's desktop UI modules (settings, onboarding, tray)."""

import importlib.machinery
import importlib.util
import os
import subprocess
import tomllib

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FOGG_SCRIPT = os.path.join(HERE, "fogg")
FOGG_BIN = os.environ.get("FOGG_BIN") or FOGG_SCRIPT
THEME_CURRENT_DIR = os.path.expanduser("~/.local/state/omarchy/current")
THEME_DIR = os.path.join(THEME_CURRENT_DIR, "theme")
THEME_COLORS_PATH = os.path.join(THEME_DIR, "colors.toml")
THEME_SHELL_PATH = os.path.join(THEME_DIR, "shell.toml")

DEFAULT_THEME = {
    "mode": "dark",
    "accent": "#7aa2f7",
    "background": "#1a1b26",
    "dark_background": "#13141c",
    "darker_background": "#0e0e14",
    "lighter_background": "#24283b",
    "foreground": "#a9b1d6",
    "dark_foreground": "#565f89",
    "bright_foreground": "#c0caf5",
    "muted": "#414868",
    "green": "#9ece6a",
    "red": "#f7768e",
}


_FOGG_MOD_CACHE = {}


def load_fogg():
    mod = _FOGG_MOD_CACHE.get(FOGG_SCRIPT)
    if mod is None:
        loader = importlib.machinery.SourceFileLoader("fogg_cli_mod", FOGG_SCRIPT)
        spec = importlib.util.spec_from_loader("fogg_cli_mod", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        _FOGG_MOD_CACHE[FOGG_SCRIPT] = mod
    return mod


def parse_hex_rgb(hex_color: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except ValueError:
            pass
    return fallback


def read_omarchy_theme(path: str = THEME_COLORS_PATH) -> dict[str, str]:
    """Read Omarchy's active theme colors.toml, falling back to dark defaults."""
    theme = dict(DEFAULT_THEME)
    try:
        with open(path, "rb") as f:
            for k, v in tomllib.load(f).items():
                if isinstance(v, str) and v.strip():
                    theme[k] = v.strip()
    except Exception:
        pass
    return theme


def read_omarchy_bar_foreground(
    shell_path: str = THEME_SHELL_PATH,
    colors_path: str = THEME_COLORS_PATH,
) -> str:
    """Read Omarchy's active top-bar foreground hex color (shell.toml [bar].text, else colors.toml foreground)."""
    try:
        with open(shell_path, "rb") as f:
            bar_cfg = tomllib.load(f).get("bar")
            if isinstance(bar_cfg, dict):
                txt = bar_cfg.get("text")
                if isinstance(txt, str) and len(txt.strip().lstrip("#")) == 6:
                    return "#" + txt.strip().lstrip("#")
    except Exception:
        pass
    theme = read_omarchy_theme(colors_path)
    return theme.get("foreground") or DEFAULT_THEME["foreground"]


def build_theme_css(theme: dict[str, str]) -> str:
    """Build GTK 4 / Libadwaita CSS variables matching Omarchy's live theme."""
    bg, dark_bg, card_bg = theme["background"], theme["dark_background"], theme["lighter_background"]
    fg, accent, muted, green = (
        theme["bright_foreground"], theme["accent"], theme["muted"], theme["green"],
    )
    return f"""
@define-color window_bg_color {bg};
@define-color window_fg_color {fg};
@define-color view_bg_color {bg};
@define-color view_fg_color {fg};
@define-color headerbar_bg_color {dark_bg};
@define-color headerbar_fg_color {fg};
@define-color sidebar_bg_color {dark_bg};
@define-color sidebar_fg_color {fg};
@define-color card_bg_color {card_bg};
@define-color card_fg_color {fg};
@define-color popover_bg_color {card_bg};
@define-color popover_fg_color {fg};
@define-color accent_bg_color {accent};
@define-color accent_color {accent};
@define-color accent_fg_color {dark_bg};
window {{ background-color: {bg}; color: {fg}; }}
.fogg-sidebar {{ background-color: {dark_bg}; border-right: 1px solid alpha({muted}, 0.45); }}
.fogg-sidebar listview, .fogg-sidebar list {{ background-color: transparent; }}
.fogg-sidebar row {{ border-radius: 8px; margin: 2px 8px; padding: 4px 8px; }}
.fogg-sidebar row:selected {{ background-color: alpha({accent}, 0.22); color: {fg}; }}
.fogg-brand-title {{ font-size: 1.15em; font-weight: 800; letter-spacing: 0.5px; }}
.fogg-speed-pill {{ background-color: alpha({accent}, 0.20); color: {accent}; border: 1px solid alpha({accent}, 0.45); border-radius: 999px; padding: 3px 12px; font-family: monospace; font-weight: 700; font-size: 1.0em; }}
.fogg-value-pill {{ background-color: alpha({muted}, 0.35); color: {fg}; border-radius: 6px; padding: 2px 9px; font-family: monospace; font-size: 0.85em; }}
.fogg-saved-badge {{ color: {green}; font-size: 0.85em; font-weight: 600; padding: 2px 8px; }}
"""


def apply_gtk_theme(Adw, Gdk, Gtk, css_provider, extra_css_fn=None) -> dict[str, str]:
    theme = read_omarchy_theme()
    Adw.StyleManager.get_default().set_color_scheme(
        Adw.ColorScheme.FORCE_LIGHT if theme.get("mode") == "light" else Adw.ColorScheme.FORCE_DARK
    )
    css = build_theme_css(theme) + (extra_css_fn(theme) if extra_css_fn else "")
    css_provider.load_from_string(css)
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
    return theme


def disable_scroll_wheel(widget, Gtk) -> None:
    """Strip Gtk.EventControllerScroll from a control and its children so mouse-wheel
    scrolling over sliders and spin rows scrolls the page instead of changing values."""
    def _strip(w):
        ctrls = w.observe_controllers()
        to_remove = [
            ctrls.get_item(i)
            for i in range(ctrls.get_n_items())
            if isinstance(ctrls.get_item(i), Gtk.EventControllerScroll)
        ]
        for c in to_remove:
            w.remove_controller(c)
        child = w.get_first_child()
        while child is not None:
            _strip(child)
            child = child.get_next_sibling()
    _strip(widget)


def bind_close_shortcuts(window, Gdk, Gtk) -> None:
    def _on_key(_ctrl, keyval, _keycode, state) -> bool:
        if keyval == Gdk.KEY_Escape or (
            (state & Gdk.ModifierType.CONTROL_MASK)
            and keyval in (Gdk.KEY_q, Gdk.KEY_Q, Gdk.KEY_w, Gdk.KEY_W)
        ):
            window.close()
            return True
        return False

    ctrl = Gtk.EventControllerKey()
    ctrl.connect("key-pressed", _on_key)
    window.add_controller(ctrl)


def run_bg(argv: list[str]) -> None:
    try:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def service_active(unit: str) -> bool:
    try:
        return subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True, text=True, timeout=1.5,
        ).stdout.strip() == "active"
    except Exception:
        return False


def open_url(url: str) -> None:
    import shutil
    browser = shutil.which("omarchy-launch-browser") or shutil.which("xdg-open")
    if browser:
        run_bg([browser, url])


def build_t3_action_argv(t3_status: dict) -> tuple[str, list[str]]:
    """Build (kind, argv) for opening or installing T3 Code from the UI."""
    import shlex
    import shutil
    if t3_status.get("installed"):
        open_cmd = list(t3_status.get("open_command") or [])
        if open_cmd:
            return ("open", open_cmd)
    install_cmd = list(t3_status.get("install_command") or [])
    if install_cmd:
        cmd_str = " ".join(shlex.quote(p) for p in install_cmd)
        shell_body = (
            f"echo 'Installing T3 Code (recommended Fogg companion)...'; "
            f"{cmd_str}; status=$?; echo ''; "
            f"if [ $status -eq 0 ]; then echo 'T3 Code installed! Return to Fogg and click Re-check.'; "
            f"else echo 'Install exited with status '$status'. Visit https://t3.codes for other platforms.'; fi; "
            f"read -rp 'Press Enter to close...'"
        )
        foot = shutil.which("foot")
        if foot:
            return ("install", [foot, "-T", "Install T3 Code", "--", "bash", "-c", shell_body])
        omarchy_term = shutil.which("omarchy-launch-terminal")
        if omarchy_term:
            return ("install", [omarchy_term, "bash", "-c", shell_body])
        xdg_term = shutil.which("xdg-terminal-exec")
        if xdg_term:
            return ("install", [xdg_term, "-e", "bash", "-c", shell_body])
        for term, flag in (("ghostty", "-e"), ("kitty", "--"), ("alacritty", "-e"), ("wezterm", "start")):
            tbin = shutil.which(term)
            if tbin:
                if term == "wezterm":
                    return ("install", [tbin, "start", "--", "bash", "-c", shell_body])
                return ("install", [tbin, flag, "bash", "-c", shell_body])
    browser = shutil.which("omarchy-launch-browser") or shutil.which("xdg-open")
    if browser:
        return ("url", [browser, str(t3_status.get("url") or "https://t3.codes")])
    return ("none", [])


def format_t3_status_summary(t3_status: dict) -> dict[str, str]:
    """Format T3 Code detection state for Setup Wizard and Settings rows."""
    installed = bool(t3_status.get("installed"))
    running = bool(t3_status.get("running"))
    cli_path = str(t3_status.get("cli_path") or "")
    fb_term = str(t3_status.get("fallback_terminal") or "")
    fb_agent = str(t3_status.get("fallback_agent") or "")
    fb_ready = bool(t3_status.get("fallback_ready")) if "fallback_ready" in t3_status else bool(fb_term and fb_agent)
    fb_desc = f"{fb_term} + {fb_agent}" if (fb_ready and fb_term and fb_agent) else ""
    install_hint = str(t3_status.get("install_hint") or t3_status.get("url") or "https://t3.codes")
    if installed and running:
        return {
            "title": "T3 Code",
            "subtitle": f"Installed & running ({cli_path or 'desktop app'}) · ready for background voice self-upgrades",
            "badge": "Ready",
            "badge_ok": "1",
            "action_label": "Open T3 Code",
        }
    if installed:
        fb_tail = f"falls back to {fb_desc} when closed" if fb_desc else "no coding CLI detected for terminal fallback"
        return {
            "title": "T3 Code",
            "subtitle": f"Installed ({cli_path or 'desktop app'}) · launch for background self-upgrades ({fb_tail})",
            "badge": "Installed",
            "badge_ok": "1",
            "action_label": "Open T3 Code",
        }
    if fb_desc:
        miss_sub = f"Not installed · install via `{install_hint}` for background threaded upgrades (without it, Fogg falls back to {fb_desc})"
    else:
        miss_sub = f"Not installed · install via `{install_hint}` (or install a coding CLI like claude/codex for terminal fallback)"
    return {
        "title": "T3 Code (Recommended)",
        "subtitle": miss_sub,
        "badge": "Optional",
        "badge_ok": "",
        "action_label": "Install T3 Code" if t3_status.get("install_command") else "Get T3 Code",
    }


def format_t3_connect_summary(t3_conn: dict) -> dict[str, str]:
    """Format Fogg <-> T3 Code task connection state for the Settings UI."""
    connected = bool(t3_conn.get("connected"))
    installed = bool(t3_conn.get("cli_installed") or t3_conn.get("installed"))
    running = bool(t3_conn.get("running"))
    proj_title = str(t3_conn.get("project_title") or "Fogg").strip() or "Fogg"
    proj_path = str(t3_conn.get("project") or t3_conn.get("effective_project") or "").strip()
    fb = bool(t3_conn.get("fallback_to_local", True))

    if connected:
        if running:
            return {
                "title": "Run Tasks in T3 Code",
                "subtitle": f"Connected · {proj_title} ({proj_path}) · watch & steer live threads",
                "badge": "Connected",
                "action_label": "Disconnect",
                "show_open": "1",
            }
        fb_note = "falling back locally while offline" if fb else "open T3 Code to run tasks"
        return {
            "title": "Run Tasks in T3 Code",
            "subtitle": f"Connected · {proj_title} · T3 Code not running ({fb_note})",
            "badge": "Offline",
            "action_label": "Disconnect",
            "show_open": "1",
        }
    if installed:
        hint = "T3 Code running · connect to watch & steer tasks live" if running else "Not connected · running tasks locally (open T3 Code to connect)"
        return {
            "title": "Run Tasks in T3 Code",
            "subtitle": hint,
            "badge": "Local",
            "action_label": "Connect T3 Code",
            "show_open": "",
        }
    install_hint = str(t3_conn.get("install_hint") or t3_conn.get("url") or "https://t3.codes")
    return {
        "title": "Run Tasks in T3 Code",
        "subtitle": f"Running tasks locally · install T3 Code ({install_hint}) to watch & steer live",
        "badge": "Local",
        "action_label": "Install T3 Code" if t3_conn.get("install_command") else "Get T3 Code",
        "show_open": "",
    }


def float_center_on_hyprland(
    fogg_mod,
    app_class: str,
    width: int | None = None,
    height: int | None = None,
) -> bool:
    """Best-effort float, size, and center a fogg window on Hyprland so it does not tile full-screen."""
    import json
    import shutil
    import time

    if not shutil.which("hyprctl") or not app_class:
        return False
    want_cls = app_class.strip().lower()
    for _ in range(10):
        try:
            r = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=1.5)
            if r.returncode == 0 and r.stdout.strip():
                clients = json.loads(r.stdout)
                hit = next(
                    (c for c in clients if isinstance(c, dict) and str(c.get("class") or "").lower() == want_cls),
                    None,
                )
                if hit and hit.get("address"):
                    addr = str(hit["address"])
                    fogg_mod._hypr_dispatch(
                        f'hl.dsp.focus({{ window = "address:{addr}" }})',
                        fallback=["dispatch", "focuswindow", f"address:{addr}"],
                    )
                    was_floating = bool(hit.get("floating"))
                    if not was_floating:
                        fogg_mod._hypr_dispatch(
                            'hl.dsp.window.float({ action = "toggle" })',
                            fallback=["dispatch", "setfloating", f"address:{addr}"],
                        )
                    if width and height and not was_floating:
                        tw, th = int(width), int(height)
                        try:
                            mr = subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True, text=True, timeout=1.5)
                            if mr.returncode == 0 and mr.stdout.strip():
                                mons = json.loads(mr.stdout)
                                mon = next((m for m in mons if isinstance(m, dict) and m.get("focused")), mons[0] if mons else None)
                                if isinstance(mon, dict):
                                    sc = float(mon.get("scale") or 1.0) or 1.0
                                    lw = int(float(mon.get("width") or 1920) / sc)
                                    lh = int(float(mon.get("height") or 1080) / sc)
                                    tw = min(tw, max(360, int(lw * 0.85)))
                                    th = min(th, max(380, int(lh * 0.85)))
                        except Exception:
                            pass
                        fogg_mod._hypr_dispatch(
                            f'hl.dsp.window.resize({{ exact = true, width = {tw}, height = {th} }})',
                            fallback=["dispatch", "resizewindowpixel", f"exact {tw} {th},address:{addr}"],
                        )
                    if not was_floating:
                        fogg_mod._hypr_dispatch(
                            "hl.dsp.window.center()",
                            fallback=["dispatch", "centerwindow"],
                        )
                    return True
        except Exception:
            pass
        time.sleep(0.12)
    return False


def read_hyprland_binds() -> list[dict]:
    """Return live Hyprland keybindings via `hyprctl binds -j`, or [] if unavailable."""
    import shutil

    if not shutil.which("hyprctl"):
        return []
    binds = load_fogg()._hypr_json("binds", [])
    return [b for b in binds if isinstance(b, dict)] if isinstance(binds, list) else []


def _format_hypr_chord(modmask: int, key: str, keycode: int = 0) -> str:
    """Format a Hyprland modmask + key into a compact, readable shortcut label."""
    return "+".join(load_fogg().decode_hypr_chord(modmask, key, keycode))


def detect_hyprland_hotkeys() -> dict[str, list[str]]:
    """Inspect live Hyprland bindings and return formatted chords for fogg and audio/mic actions."""
    found: dict[str, list[str]] = {
        "talk": [],
        "mute_audio": [],
        "mute_mic": [],
        "audio_panel": [],
    }
    binds = read_hyprland_binds()
    if not binds:
        return found

    def _add(bucket: str, chord: str) -> None:
        if chord and chord not in found[bucket]:
            found[bucket].append(chord)

    for b in binds:
        if b.get("release"):
            continue
        mod = int(b.get("modmask") or 0)
        key = str(b.get("key") or "")
        desc = str(b.get("description") or "").lower()
        arg = str(b.get("arg") or "").lower()
        chord = _format_hypr_chord(mod, key, int(b.get("keycode") or 0))
        if ("fogg" in arg and "dictate" not in arg and ("down" in arg or "toggle" in arg)) or (
            "fogg" in desc and "released" not in desc and "dictat" not in desc
        ):
            _add("talk", chord)
        elif key.lower() == "xf86audiomicmute" or ("mute microphone" in desc):
            _add("mute_mic", chord)
        elif (key.lower() == "xf86audiomute" and mod == 0) or desc == "mute":
            _add("mute_audio", chord)
        elif desc == "audio" and (mod & 64):
            _add("audio_panel", chord)
    found["talk"].sort(key=lambda s: (s.count("+"), len(s), s))
    return found
