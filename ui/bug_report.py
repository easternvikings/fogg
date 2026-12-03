#!/usr/bin/env python3
"""Graphical Bug Report window for fogg (GTK 4 + Libadwaita, Omarchy-themed)."""

import argparse
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import (  # noqa: E402
    apply_gtk_theme,
    bind_close_shortcuts,
    load_fogg,
    open_url,
)


def format_bug_choice_label(report: dict) -> str:
    """Short human-readable dropdown label for a captured crash/timeout/error."""
    kind = str(report.get("kind") or "bug").capitalize()
    when = str(report.get("time") or "").split(" ")[-1][:5]
    summary = " ".join(str(report.get("summary") or "Captured issue").split())
    if len(summary) > 54:
        summary = summary[:53].rstrip() + "…"
    status = " [reported]" if report.get("status") == "reported" else ""
    prefix = f"{kind} · {when}" if when else kind
    return f"{prefix} — {summary}{status}"


def build_bug_report_draft(
    fogg_mod,
    report: dict | None,
    *,
    summary: str = "",
    notes: str = "",
    include_diagnostics: bool = True,
) -> dict:
    """Build title, markdown preview, and pre-filled GitHub URL for the current form state."""
    clean_sum = str(summary or "").strip() or str((report or {}).get("summary") or "Bug report from Fogg").strip()
    markdown = fogg_mod.format_bug_report_markdown(
        report,
        notes=notes,
        summary_override=clean_sum,
        include_diagnostics=bool(include_diagnostics),
    )
    github_url = fogg_mod.build_github_issue_url(
        report,
        notes=notes,
        summary_override=clean_sum,
        include_diagnostics=bool(include_diagnostics),
    )
    return {
        "summary": clean_sum,
        "markdown": markdown,
        "github_url": github_url,
    }


def _extra_css(theme: dict[str, str]) -> str:
    fg, dim_fg, card_bg, dark_bg, muted, red, accent = (
        theme["bright_foreground"],
        theme["dark_foreground"],
        theme["lighter_background"],
        theme["dark_background"],
        theme["muted"],
        theme["red"],
        theme["accent"],
    )
    return f"""
.fogg-bug-banner {{
    background-color: alpha({red}, 0.14);
    border: 1px solid alpha({red}, 0.42);
    border-radius: 12px;
    padding: 12px 14px;
}}
.fogg-bug-banner-title {{ font-size: 14px; font-weight: 700; color: {fg}; }}
.fogg-bug-banner-sub {{ font-size: 12px; color: {dim_fg}; }}
.fogg-bug-editor {{
    background-color: {dark_bg};
    color: {fg};
    border: 1px solid alpha({muted}, 0.55);
    border-radius: 10px;
    padding: 8px;
}}
.fogg-bug-preview {{
    background-color: {dark_bg};
    color: {fg};
    font-family: monospace;
    font-size: 11.5px;
    border: 1px solid alpha({muted}, 0.45);
    border-radius: 10px;
    padding: 8px;
}}
.fogg-bug-footer {{
    background-color: {dark_bg};
    border-top: 1px solid alpha({muted}, 0.40);
    padding: 12px 18px;
}}
.fogg-bug-pill {{
    background-color: alpha({accent}, 0.18);
    color: {accent};
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 700;
}}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report a Fogg bug or timeout")
    parser.add_argument("--bug", default="", help="Pre-select a captured bug report ID")
    args = parser.parse_args(argv)

    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, Gtk

    fogg = load_fogg()

    class BugReportApp(Adw.Application):
        def __init__(self):
            super().__init__(
                application_id="dev.fogg.BugReport",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            self.css_provider = Gtk.CssProvider()
            self.reports: list[dict] = []
            self.selected_report: dict | None = None
            self._updating = False

        def _load_cfg(self) -> dict:
            try:
                return fogg.load_config()
            except Exception:
                return {}

        def _toast(self, text: str) -> None:
            toast = Adw.Toast.new(text)
            toast.set_timeout(3)
            self.toast_overlay.add_toast(toast)

        def _notes_text(self) -> str:
            buf = self.notes_view.get_buffer()
            return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()

        def _current_draft(self) -> dict:
            return build_bug_report_draft(
                fogg,
                self.selected_report,
                summary=self.summary_row.get_text(),
                notes=self._notes_text(),
                include_diagnostics=self.diag_switch.get_active(),
            )

        def _refresh_preview(self) -> None:
            if self._updating:
                return
            draft = self._current_draft()
            self.preview_buf.set_text(draft["markdown"])

        def _select_index(self, idx: int) -> None:
            self._updating = True
            try:
                if 0 <= idx < len(self.reports):
                    self.selected_report = self.reports[idx]
                    self.summary_row.set_text(str(self.selected_report.get("summary") or ""))
                    heard = str(self.selected_report.get("heard") or "")
                    when = str(self.selected_report.get("time") or "")
                    kind = str(self.selected_report.get("kind") or "bug")
                    sub_parts = [p for p in (f"Captured {when}" if when else "", f'Heard: "{heard}"' if heard else "") if p]
                    self.banner_title.set_text(
                        "Captured timeout" if kind == "timeout" else ("Captured crash / bug" if kind == "bug" else "Captured error")
                    )
                    self.banner_sub.set_text(" · ".join(sub_parts) or "Redacted diagnostics attached automatically.")
                    self.banner_box.set_visible(True)
                else:
                    self.selected_report = None
                    self.summary_row.set_text("")
                    self.banner_box.set_visible(False)
            finally:
                self._updating = False
            self._refresh_preview()

        def _populate_choices(self, prefer_id: str = "") -> None:
            self.reports = fogg.load_bug_reports(limit=20)
            labels = [format_bug_choice_label(r) for r in self.reports] + ["New manual bug report"]
            self.issue_row.set_model(Gtk.StringList.new(labels))
            target_idx = 0 if self.reports else len(labels) - 1
            if prefer_id:
                for i, r in enumerate(self.reports):
                    if str(r.get("id") or "") == prefer_id:
                        target_idx = i
                        break
            self.issue_row.set_selected(target_idx)
            self._select_index(target_idx)
            self.clear_btn.set_sensitive(bool(self.reports))

        def _on_issue_changed(self, row, _pspec) -> None:
            self._select_index(int(row.get_selected()))

        def _on_send_t3(self, _btn) -> None:
            draft = self._current_draft()
            cfg = self._load_cfg()
            try:
                fogg.submit_bug_to_t3(
                    cfg,
                    self.selected_report,
                    notes=self._notes_text(),
                    summary_override=draft["summary"],
                    include_diagnostics=self.diag_switch.get_active(),
                )
            except Exception as e:
                self._toast(f"Could not send to T3 Code: {e}")
                return
            self._toast("Sent bug report to T3 Code to fix")
            cur_id = str((self.selected_report or {}).get("id") or "")
            self._populate_choices(prefer_id=cur_id)

        def _on_open_github(self, _btn) -> None:
            draft = self._current_draft()
            open_url(draft["github_url"])
            if self.selected_report and self.selected_report.get("id"):
                fogg.mark_bug_reported(self.selected_report["id"], via="github")
                self._populate_choices(prefer_id=str(self.selected_report["id"]))
            self._toast("Opened pre-filled GitHub issue in browser")

        def _on_copy(self, _btn) -> None:
            draft = self._current_draft()
            try:
                fogg.write_clipboard(draft["markdown"])
            except Exception:
                display = Gdk.Display.get_default()
                if display is not None:
                    display.get_clipboard().set(draft["markdown"])
            if self.selected_report and self.selected_report.get("id"):
                fogg.mark_bug_reported(self.selected_report["id"], via="clipboard")
                self._populate_choices(prefer_id=str(self.selected_report["id"]))
            self._toast("Copied redacted bug report to clipboard")

        def _on_clear(self, _btn) -> None:
            fogg.clear_bug_reports()
            self._populate_choices()
            self._toast("Cleared saved bug reports")

        def do_activate(self):
            apply_gtk_theme(Adw, Gdk, Gtk, self.css_provider, extra_css_fn=_extra_css)
            win = Adw.ApplicationWindow(application=self)
            win.set_title("Report a Bug — Fogg")
            win.set_default_size(660, 640)
            bind_close_shortcuts(win, Gdk, Gtk)

            self.toast_overlay = Adw.ToastOverlay()
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

            header = Adw.HeaderBar()
            title_lbl = Gtk.Label(label="Report a Bug")
            title_lbl.add_css_class("title")
            header.set_title_widget(title_lbl)

            self.clear_btn = Gtk.Button(label="Clear")
            self.clear_btn.set_tooltip_text("Clear saved crash & timeout history")
            self.clear_btn.add_css_class("flat")
            self.clear_btn.connect("clicked", self._on_clear)
            header.pack_end(self.clear_btn)
            outer.append(header)

            scroll = Gtk.ScrolledWindow(vexpand=True)
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            clamp = Adw.Clamp(maximum_size=620, tightening_threshold=460)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            content.set_margin_top(16)
            content.set_margin_bottom(18)
            content.set_margin_start(18)
            content.set_margin_end(18)

            # Captured-issue highlight banner
            self.banner_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            self.banner_box.add_css_class("fogg-bug-banner")
            self.banner_title = Gtk.Label(xalign=0)
            self.banner_title.add_css_class("fogg-bug-banner-title")
            self.banner_sub = Gtk.Label(xalign=0, wrap=True)
            self.banner_sub.add_css_class("fogg-bug-banner-sub")
            self.banner_box.append(self.banner_title)
            self.banner_box.append(self.banner_sub)
            content.append(self.banner_box)

            # Issue picker + summary group
            issue_group = Adw.PreferencesGroup()
            self.issue_row = Adw.ComboRow(title="Issue", subtitle="Automatically captured errors & timeouts")
            self.issue_row.connect("notify::selected", self._on_issue_changed)
            issue_group.add(self.issue_row)

            self.summary_row = Adw.EntryRow(title="Summary")
            self.summary_row.connect("changed", lambda _w: self._refresh_preview())
            issue_group.add(self.summary_row)
            content.append(issue_group)

            # Optional user notes
            notes_lbl = Gtk.Label(label="What were you trying to do? (optional)", xalign=0)
            notes_lbl.add_css_class("dim-label")
            content.append(notes_lbl)

            self.notes_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
            self.notes_view.set_size_request(-1, 78)
            self.notes_view.add_css_class("fogg-bug-editor")
            self.notes_view.get_buffer().connect("changed", lambda _b: self._refresh_preview())
            notes_scroll = Gtk.ScrolledWindow()
            notes_scroll.set_min_content_height(78)
            notes_scroll.set_max_content_height(130)
            notes_scroll.set_child(self.notes_view)
            content.append(notes_scroll)

            # Diagnostics toggle + preview
            diag_group = Adw.PreferencesGroup()
            self.diag_switch = Adw.SwitchRow(
                title="Include redacted diagnostics",
                subtitle="Error, stack trace, model, and recent events (API keys & tokens stripped)",
            )
            self.diag_switch.set_active(True)
            self.diag_switch.connect("notify::active", lambda _w, _p: self._refresh_preview())
            diag_group.add(self.diag_switch)
            content.append(diag_group)

            preview_lbl = Gtk.Label(label="Report preview", xalign=0)
            preview_lbl.add_css_class("dim-label")
            content.append(preview_lbl)

            self.preview_view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            self.preview_view.add_css_class("fogg-bug-preview")
            self.preview_buf = self.preview_view.get_buffer()
            preview_scroll = Gtk.ScrolledWindow()
            preview_scroll.set_min_content_height(155)
            preview_scroll.set_max_content_height(240)
            preview_scroll.set_child(self.preview_view)
            content.append(preview_scroll)

            clamp.set_child(content)
            scroll.set_child(clamp)
            outer.append(scroll)

            # Action footer
            footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            footer.add_css_class("fogg-bug-footer")

            copy_btn = Gtk.Button(label="Copy Report")
            copy_btn.connect("clicked", self._on_copy)
            footer.append(copy_btn)

            gh_btn = Gtk.Button(label="Open GitHub Issue")
            gh_btn.connect("clicked", self._on_open_github)
            footer.append(gh_btn)

            spacer = Gtk.Box(hexpand=True)
            footer.append(spacer)

            t3_btn = Gtk.Button(label="Fix in T3 Code")
            t3_btn.add_css_class("suggested-action")
            t3_btn.connect("clicked", self._on_send_t3)
            footer.append(t3_btn)

            outer.append(footer)
            self.toast_overlay.set_child(outer)
            win.set_content(self.toast_overlay)

            self._populate_choices(prefer_id=args.bug)
            win.present()

    app = BugReportApp()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
