#!/usr/bin/env python3
"""Interactive tool-approval card for fogg (GTK 4 + Libadwaita, Omarchy-themed).

Reads one JSON request from stdin (never argv, so commands and secrets stay out of
/proc/<pid>/cmdline), shows the exact action, and prints exactly one JSON line:

    {"decision": "allow" | "allow_task" | "deny", "reason": "..."}

Everything that is not an explicit approval fails closed to "deny".
"""

import html
import json
import math
import os
import signal
import sys
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import (  # noqa: E402
    DEFAULT_THEME,
    THEME_COLORS_PATH,
    apply_gtk_theme,
    float_center_on_hyprland,
    load_fogg,
)

APP_ID = "dev.fogg.Approval"
CARD_WIDTH = 520
CARD_MIN_HEIGHT = 220
CODE_MAX_HEIGHT = 160
DECISIONS = ("allow", "allow_task", "deny")
DEFAULT_TIMEOUT_S = 60.0
TIMEOUT_RANGE_S = (5.0, 300.0)
WARN_LAST_S = 10
# Approvals are ignored for this long after the card appears, so an Enter or click
# already in flight for another window cannot approve something the user never saw.
ARM_DELAY_S = 0.35
MAX_DETAIL_CHARS = 20000
MAX_LINE_CHARS = 600

DEMO_REQUEST = {
    "tool_name": "Bash",
    "description": "Install the project's dependencies and run the test suite",
    "detail": "cd ~/Work/fogg && uv sync --frozen && ./bin/test --fast",
    "cwd": os.path.expanduser("~/Work/fogg"),
    "heard": "install the dependencies and run the fast tests",
    "timeout_s": 60,
}
DEMO_DESTRUCTIVE_REQUEST = {
    "tool_name": "Bash",
    "description": "Delete the build and cache directories",
    "detail": "rm -rf ~/Work/fogg/build ~/Work/fogg/.cache",
    "cwd": os.path.expanduser("~/Work/fogg"),
    "heard": "remove the build folder and the cache",
    "destructive": True,
    "timeout_s": 60,
}

# C0 controls (except tab/newline) and DEL shown as visible control pictures, so an
# escape sequence or NUL in a command is seen rather than swallowed by the text view.
_CONTROL_PICTURES = {c: 0x2400 + c for c in range(32) if c not in (9, 10)}
_CONTROL_PICTURES[127] = 0x2421


def _text(value, limit: int) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (dict, list)):
        try:
            value = json.dumps(value, indent=2, ensure_ascii=False)
        except (TypeError, ValueError):
            value = str(value)
    s = str(value).replace("\r\n", "\n").translate(_CONTROL_PICTURES).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _line(value) -> str:
    return " ".join(_text(value, MAX_LINE_CHARS).split())


def normalize_request(raw: dict | None) -> dict:
    """Fill safe defaults for an approval request. Ambiguous values lean towards caution."""
    raw = raw if isinstance(raw, dict) else {}
    destructive = bool(raw.get("destructive"))
    timeout = raw.get("timeout_s", DEFAULT_TIMEOUT_S)
    try:
        timeout = DEFAULT_TIMEOUT_S if isinstance(timeout, bool) else float(timeout)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    if not math.isfinite(timeout):
        timeout = DEFAULT_TIMEOUT_S
    command = _text(raw.get("command"), MAX_DETAIL_CHARS)
    return {
        "tool_name": _line(raw.get("tool_name"))[:40] or "Tool",
        "description": _line(raw.get("description")),
        "detail": _text(raw.get("detail"), MAX_DETAIL_CHARS) or command,
        "command": command,
        "path": _line(raw.get("path")),
        "cwd": _line(raw.get("cwd")),
        "heard": _line(raw.get("heard")),
        "destructive": destructive,
        # Only a literal JSON true (or absence) enables the looser option.
        "allow_task_option": (not destructive) and raw.get("allow_task_option", True) is True,
        "timeout_s": min(max(timeout, TIMEOUT_RANGE_S[0]), TIMEOUT_RANGE_S[1]),
    }


def format_decision(decision: str, reason: str = "") -> str:
    """One JSON line for stdout. Unknown decisions fail closed to deny."""
    if decision not in DECISIONS:
        reason = f"invalid decision {decision!r}" + (f": {reason}" if reason else "")
        decision = "deny"
    return json.dumps({"decision": decision, "reason": str(reason or "")}, ensure_ascii=False)


def _deny(reason: str) -> dict:
    return {"decision": "deny", "reason": reason}


def _short_path(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if home and (path == home or path.startswith(home + os.sep)) else path


def format_meta_line(req: dict) -> str:
    """Compact `path · cwd` footer text, or "" when neither adds information."""
    detail = req.get("detail") or ""
    parts = []
    path, cwd = req.get("path") or "", req.get("cwd") or ""
    if path and path != detail:
        parts.append(f"path {_short_path(path)}")
    if cwd and cwd != path:
        parts.append(f"cwd {_short_path(cwd)}")
    return "  ·  ".join(parts)


def format_heard_markup(heard: str) -> str:
    """Pango markup for the voice provenance line."""
    return f'<span alpha="62%">Heard</span>  “{html.escape(heard, quote=False)}”'


def build_approval_css(theme: dict[str, str], *, destructive: bool = False) -> str:
    """Build the approval card's CSS from Omarchy theme colors (dark and light themes)."""
    t = {**DEFAULT_THEME, **{k: v for k, v in (theme or {}).items() if isinstance(v, str) and v.strip()}}
    bg, dark_bg, darker_bg, light_bg = (
        t["background"], t["dark_background"], t["darker_background"], t["lighter_background"],
    )
    fg, bright_fg = t["foreground"], t["bright_foreground"]
    muted, accent, red = t["muted"], t["accent"], t["red"]
    inset = darker_bg if t.get("mode") != "light" else dark_bg
    # Some Omarchy themes ship a muted, near-grey `red`, so red only ever tints surfaces,
    # borders and icons here; text stays on foreground colors to remain legible.
    tool_color = red if destructive else accent
    tool_text = bright_fg if destructive else accent
    quiet = f"alpha({fg}, 0.62)"
    css = f"""
.fogg-approval {{ background-color: {bg}; color: {fg}; }}
.fogg-approval-header {{ background-color: {dark_bg}; border-bottom: 1px solid alpha({muted}, 0.45); padding: 13px 18px; }}
.fogg-approval-title {{ color: {bright_fg}; font-size: 1.08em; font-weight: 800; letter-spacing: 0.2px; }}
.fogg-approval-tool {{ background-color: alpha({tool_color}, 0.16); color: {tool_text}; border: 1px solid alpha({tool_color}, 0.42); border-radius: 6px; padding: 1px 9px; font-family: monospace; font-weight: 700; font-size: 0.86em; }}
.fogg-approval-timer {{ background-color: alpha({muted}, 0.30); color: {quiet}; border: 1px solid transparent; border-radius: 999px; padding: 1px 10px; font-family: monospace; font-size: 0.84em; font-feature-settings: "tnum"; transition: color 600ms ease, background-color 600ms ease, border-color 600ms ease; }}
.fogg-approval-timer.warm {{ background-color: alpha({red}, 0.22); color: {bright_fg}; border-color: alpha({red}, 0.70); }}
.fogg-approval-body {{ padding: 14px 18px 4px 18px; }}
.fogg-approval-heard {{ color: {fg}; font-size: 0.92em; font-style: italic; border-left: 2px solid alpha({accent}, 0.55); padding: 1px 0 1px 10px; }}
.fogg-approval-desc {{ color: {bright_fg}; font-size: 1.0em; }}
.fogg-approval-code {{ background-color: {inset}; border: 1px solid alpha({muted}, 0.55); border-radius: 9px; }}
.fogg-approval-code textview, .fogg-approval-code textview text {{ background-color: transparent; color: {bright_fg}; }}
.fogg-approval-code textview {{ font-family: monospace; font-size: 0.93em; }}
.fogg-approval-code scrollbar slider {{ min-height: 14px; }}
.fogg-approval-code textview text selection {{ background-color: alpha({accent}, 0.35); color: {bright_fg}; }}
.fogg-approval-meta {{ color: {quiet}; font-family: monospace; font-size: 0.80em; }}
.fogg-approval-warning {{ background-color: alpha({red}, 0.14); border: 1px solid alpha({red}, 0.45); border-radius: 9px; padding: 8px 12px; color: {bright_fg}; font-size: 0.90em; }}
.fogg-approval-warning image {{ color: {red}; }}
.fogg-approval-actions {{ padding: 12px 18px 16px 18px; }}
.fogg-approval-actions button {{ border-radius: 9px; padding: 6px 12px; font-weight: 600; min-height: 22px; }}
.fogg-approval-actions button:focus-visible {{ outline: 2px solid alpha({accent}, 0.85); outline-offset: 2px; }}
.fogg-approval-deny, .fogg-approval-task {{ background-color: alpha({muted}, 0.30); color: {bright_fg}; }}
.fogg-approval-deny:hover, .fogg-approval-task:hover {{ background-color: alpha({muted}, 0.50); }}
.fogg-approval-allow {{ background-color: {accent}; color: {dark_bg}; }}
.fogg-approval-allow:hover {{ background-color: shade({accent}, 1.08); }}
.fogg-keycap {{ font-family: monospace; font-size: 0.74em; font-weight: 600; border-radius: 5px; padding: 1px 6px; background-color: alpha(currentColor, 0.12); border: 1px solid alpha(currentColor, 0.30); border-bottom-width: 2px; opacity: 0.85; }}
"""
    if destructive:
        css += f"""
.fogg-approval-header {{ border-bottom-color: alpha({red}, 0.55); }}
.fogg-approval-code {{ border-color: alpha({red}, 0.40); }}
.fogg-approval-deny {{ background-color: {light_bg}; border: 1px solid alpha({muted}, 0.80); }}
.fogg-approval-allow {{ background-color: alpha({red}, 0.16); color: {bright_fg}; border: 1px solid alpha({red}, 0.60); }}
.fogg-approval-allow:hover {{ background-color: alpha({red}, 0.28); }}
.fogg-approval-actions button.fogg-approval-allow:focus-visible {{ outline-color: {red}; }}
"""
    return css


def run_approval_dialog(req: dict) -> dict:
    """Show the approval card and block until the user decides. Fails closed to deny."""
    req = normalize_request(req)
    try:
        import gi
        for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1"), ("Pango", "1.0")):
            gi.require_version(ns, ver)
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
    except Exception as e:
        return _deny(f"GTK unavailable: {e}")
    try:
        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            return _deny("no display available")
    except Exception as e:
        return _deny(f"no display available: {e}")

    destructive = req["destructive"]
    result: dict = {}

    class FoggApprovalWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app, title="Fogg · Approve action")
            self._css_provider = Gtk.CssProvider()
            self._theme_monitor = None
            self._floated_once = False
            self._armed_at = time.monotonic() + ARM_DELAY_S
            self._deadline = 0.0
            self._shown_secs = -1
            self._tick_id = 0
            self._task_btn = None

            self.set_default_size(CARD_WIDTH, -1)
            self.set_resizable(False)
            self._apply_theme()
            self._watch_theme()
            self._build_ui()
            self._bind_keys()
            self.connect("map", self._on_mapped)
            self.connect("close-request", self._on_close_request)

        # ------------------------------------------------------- theme --

        def _apply_theme(self) -> None:
            apply_gtk_theme(
                Adw, Gdk, Gtk, self._css_provider,
                extra_css_fn=lambda theme: build_approval_css(theme, destructive=destructive),
            )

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

        # ---------------------------------------------------------- ui --

        def _label(self, text: str = "", *css_classes: str, **props) -> Gtk.Label:
            lbl = Gtk.Label(label=text, xalign=0.0, **props)
            for cls in css_classes:
                lbl.add_css_class(cls)
            return lbl

        def _button(self, text: str, keycap: str, css_class: str, decision: str, reason: str) -> Gtk.Button:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9, halign=Gtk.Align.CENTER)
            box.append(Gtk.Label(label=text))
            if keycap:
                box.append(self._label(keycap, "fogg-keycap", valign=Gtk.Align.CENTER))
            btn = Gtk.Button(child=box)
            btn.add_css_class(css_class)
            btn.connect("clicked", lambda _b: self._decide(decision, reason))
            return btn

        def _build_ui(self) -> None:
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            root.add_css_class("fogg-approval")

            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            header.add_css_class("fogg-approval-header")
            header.append(self._label(
                "Confirm destructive action" if destructive else "Approve action", "fogg-approval-title",
            ))
            header.append(self._label(
                req["tool_name"], "fogg-approval-tool", valign=Gtk.Align.CENTER,
                ellipsize=Pango.EllipsizeMode.END, max_width_chars=24,
            ))
            header.append(Gtk.Box(hexpand=True))
            self._timer = self._label("", "fogg-approval-timer", valign=Gtk.Align.CENTER)
            self._timer.set_tooltip_text("Denied automatically when the countdown ends")
            header.append(self._timer)
            root.append(Gtk.WindowHandle(child=header))

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            body.add_css_class("fogg-approval-body")
            if req["heard"]:
                heard = self._label(
                    "", "fogg-approval-heard", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                    lines=2, ellipsize=Pango.EllipsizeMode.END,
                )
                heard.set_markup(format_heard_markup(req["heard"]))
                heard.set_tooltip_text(req["heard"])
                body.append(heard)
            detail = req["detail"]
            if req["description"] and req["description"] != " ".join(detail.split()):
                body.append(self._label(
                    req["description"], "fogg-approval-desc", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                    lines=3, ellipsize=Pango.EllipsizeMode.END,
                ))

            view = Gtk.TextView(
                editable=False, cursor_visible=False, monospace=True, accepts_tab=False,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                top_margin=10, bottom_margin=10, left_margin=12, right_margin=12,
            )
            view.get_buffer().set_text(detail or req["path"] or "(no details provided)")
            scroller = Gtk.ScrolledWindow(
                child=view, hscrollbar_policy=Gtk.PolicyType.NEVER, vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                propagate_natural_height=True, max_content_height=CODE_MAX_HEIGHT, overflow=Gtk.Overflow.HIDDEN,
            )
            scroller.add_css_class("fogg-approval-code")
            body.append(scroller)

            meta = format_meta_line(req)
            if meta:
                meta_lbl = self._label(meta, "fogg-approval-meta", ellipsize=Pango.EllipsizeMode.MIDDLE)
                meta_lbl.set_tooltip_text(meta)
                body.append(meta_lbl)

            if destructive:
                warn = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                warn.add_css_class("fogg-approval-warning")
                warn.append(Gtk.Image(icon_name="dialog-warning-symbolic", valign=Gtk.Align.START, margin_top=2))
                warn.append(self._label(
                    "This deletes or overwrites data and cannot be undone. Enter will not approve it: "
                    "click Allow once, or Tab to it first.",
                    wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, hexpand=True,
                ))
                body.append(warn)
            root.append(body)

            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            actions.add_css_class("fogg-approval-actions")
            self._deny_btn = self._button("Deny", "Esc", "fogg-approval-deny", "deny", "denied by user")
            actions.append(self._deny_btn)
            actions.append(Gtk.Box(hexpand=True))
            if req["allow_task_option"]:
                self._task_btn = self._button(
                    "Allow for task", "Shift+Enter", "fogg-approval-task", "allow_task", "approved for this task",
                )
                self._task_btn.set_tooltip_text(
                    "Also allow the remaining non-destructive steps of this one voice task. "
                    "Destructive steps are still confirmed one by one."
                )
                actions.append(self._task_btn)
            self._allow_btn = self._button(
                "Allow once" if destructive else "Allow", "Tab, Enter" if destructive else "Enter",
                "fogg-approval-allow", "allow", "approved by user",
            )
            actions.append(self._allow_btn)
            root.append(actions)

            self.set_content(root)
            # Destructive calls start on Deny so a stray Enter can only ever refuse.
            self.set_focus(self._deny_btn if destructive else self._allow_btn)

        # -------------------------------------------------------- keys --

        def _bind_keys(self) -> None:
            ctrl = Gtk.EventControllerKey()
            ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            ctrl.connect("key-pressed", self._on_key)
            self.add_controller(ctrl)

        def _focus_in(self, btn) -> bool:
            focus = self.get_focus()
            return btn is not None and focus is not None and (focus is btn or focus.is_ancestor(btn))

        def _on_key(self, _ctrl, keyval, _keycode, state) -> bool:
            if keyval == Gdk.KEY_Escape:
                self._decide("deny", "denied by user (Esc)")
                return True
            if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_q, Gdk.KEY_Q, Gdk.KEY_w, Gdk.KEY_W):
                self._decide("deny", "window closed")
                return True
            if keyval not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter):
                return False
            shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
            if destructive:
                # Never a shortcut: only the focused button's own activation counts.
                return shift
            if self._focus_in(self._deny_btn) or (self._focus_in(self._task_btn) and not shift):
                return False  # the focused button handles its own Enter
            if shift:
                if self._task_btn is not None:
                    self._decide("allow_task", "approved for this task (Shift+Enter)")
                return True
            self._decide("allow", "approved by user (Enter)")
            return True

        # ---------------------------------------------------- lifecycle --

        def _decide(self, decision: str, reason: str) -> None:
            if result:
                return
            if decision != "deny" and time.monotonic() < self._armed_at:
                return
            result.update(decision=decision, reason=reason)
            if self._tick_id:
                GLib.source_remove(self._tick_id)
                self._tick_id = 0
            app = self.get_application()
            if app is not None:
                app.quit()

        def _on_close_request(self, _win) -> bool:
            self._decide("deny", "window closed")
            return False

        def _on_mapped(self, _win) -> None:
            if self._floated_once:
                return
            self._floated_once = True
            self._armed_at = time.monotonic() + ARM_DELAY_S
            self._deadline = time.monotonic() + req["timeout_s"]
            self._tick()
            self._tick_id = GLib.timeout_add(250, self._tick)
            height = max(CARD_MIN_HEIGHT, self.measure(Gtk.Orientation.VERTICAL, CARD_WIDTH)[1])

            def _float() -> None:
                try:
                    float_center_on_hyprland(load_fogg(), APP_ID, width=CARD_WIDTH, height=height)
                except Exception:
                    pass

            threading.Thread(target=_float, daemon=True).start()

        def _tick(self) -> bool:
            left = self._deadline - time.monotonic()
            if left <= 0:
                self._tick_id = 0
                self._decide("deny", f"timed out after {req['timeout_s']:g}s")
                return False
            secs = math.ceil(left)
            if secs != self._shown_secs:
                self._shown_secs = secs
                self._timer.set_label(f"{secs}s")
                if secs <= WARN_LAST_S:
                    self._timer.add_css_class("warm")
            return True

    class FoggApprovalApp(Adw.Application):
        def __init__(self) -> None:
            # NON_UNIQUE: every approval is its own process with its own answer.
            super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
            self._win: FoggApprovalWindow | None = None

        def do_activate(self) -> None:
            if self._win is None:
                self._win = FoggApprovalWindow(self)
            self._win.present()

    app = FoggApprovalApp()

    def _on_signal(signum: int) -> bool:
        if not result:
            result.update(_deny(f"interrupted by {signal.Signals(signum).name}"))
        app.quit()
        return True  # keep the source; all are removed together below

    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        signal_add = GLibUnix.signal_add
    except Exception:
        signal_add = GLib.unix_signal_add
    sources = [
        signal_add(GLib.PRIORITY_HIGH, sig, _on_signal, sig)
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    ]
    try:
        app.run([sys.argv[0]])
    except BaseException as e:  # includes KeyboardInterrupt: still answer, and deny
        return _deny(f"dialog failed: {type(e).__name__}: {e}")
    finally:
        for src in sources:
            try:
                GLib.source_remove(src)
            except Exception:
                pass
    return dict(result) if result.get("decision") in DECISIONS else _deny("dialog closed without a decision")


def _read_request(argv: list[str]) -> tuple[dict | None, str]:
    """Return (request, "") or (None, deny_reason)."""
    unknown = [a for a in argv if a not in ("--demo", "--destructive")]
    if unknown:
        return None, f"unknown argument {unknown[0]!r} (requests are read from stdin)"
    if "--demo" in argv:
        return dict(DEMO_DESTRUCTIVE_REQUEST if "--destructive" in argv else DEMO_REQUEST), ""
    if "--destructive" in argv:
        return None, "--destructive is only valid with --demo"
    if sys.stdin is None or sys.stdin.isatty():
        return None, "no request on stdin"
    data = sys.stdin.read()
    if not data.strip():
        return None, "empty request on stdin"
    try:
        raw = json.loads(data)
    except ValueError as e:
        return None, f"invalid request JSON: {e}"
    if not isinstance(raw, dict):
        return None, "request JSON must be an object"
    return raw, ""


class _Terminated(Exception):
    pass


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    def _raise_terminated(signum, _frame):
        raise _Terminated(signal.Signals(signum).name)

    previous = {}
    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            previous[sig] = signal.signal(sig, _raise_terminated)
        except (ValueError, OSError):  # not the main thread
            pass
    try:
        raw, problem = _read_request(argv)
        out = _deny(problem) if raw is None else run_approval_dialog(raw)
    except (KeyboardInterrupt, _Terminated) as e:
        out = _deny(f"interrupted by {e or 'SIGINT'}")
    except BaseException as e:
        out = _deny(f"approval failed: {type(e).__name__}: {e}")
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    try:
        sys.stdout.write(format_decision(out.get("decision", "deny"), out.get("reason", "")) + "\n")
        sys.stdout.flush()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
