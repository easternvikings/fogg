#!/usr/bin/env python3
"""Graphical Settings window for fogg (GTK 4 + Libadwaita, Omarchy-themed)."""

import os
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
    format_t3_status_summary,
    load_fogg,
    open_url,
    parse_hex_rgb,
    read_omarchy_theme,
    run_bg,
    service_active,
)

VOICE_SPEAKERS = [
    ("af_heart · Kokoro US Female (Flagship)", "af_heart"),
    ("af_bella · Kokoro US Female", "af_bella"),
    ("af_nicole · Kokoro US Female", "af_nicole"),
    ("af_sarah · Kokoro US Female", "af_sarah"),
    ("af_sky · Kokoro US Female", "af_sky"),
    ("am_michael · Kokoro US Male", "am_michael"),
    ("am_fenrir · Kokoro US Male", "am_fenrir"),
    ("am_echo · Kokoro US Male", "am_echo"),
    ("am_eric · Kokoro US Male", "am_eric"),
    ("am_liam · Kokoro US Male", "am_liam"),
    ("am_onyx · Kokoro US Male", "am_onyx"),
    ("am_puck · Kokoro US Male", "am_puck"),
    ("bf_emma · Kokoro UK Female", "bf_emma"),
    ("bf_isabella · Kokoro UK Female", "bf_isabella"),
    ("bm_george · Kokoro UK Male", "bm_george"),
    ("bm_lewis · Kokoro UK Male", "bm_lewis"),
    ("bm_fable · Kokoro UK Male", "bm_fable"),
]
VOICE_LANGUAGES = [
    "English", "Spanish", "French", "Hindi", "Italian",
    "Japanese", "Portuguese", "Chinese",
]
EFFORT_OPTS = [("Low", "low"), ("Medium", "medium"), ("High", "high")]


def provider_combo_options(include_inherit: bool = False) -> list[tuple[str, str]]:
    """Build (display_label, provider_id) dropdown options from providers.py."""
    import providers as fogg_providers
    opts = [(fogg_providers.PROVIDERS[pid]["label"], pid) for pid in fogg_providers.PROVIDER_ORDER]
    return ([("Inherit from [model]", "")] + opts) if include_inherit else opts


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


def _parse_page_arg(argv: list[str]) -> str:
    for i, a in enumerate(argv):
        if a == "--page" and i + 1 < len(argv):
            return argv[i + 1].strip().lower()
        if a.startswith("--page="):
            return a.split("=", 1)[1].strip().lower()
    return "voice"


def run_app(argv: list[str]) -> int:
    import gi
    for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1")):
        gi.require_version(ns, ver)
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    initial_page = _parse_page_arg(argv)

    class FoggSettingsWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application, page: str = "voice") -> None:
            super().__init__(application=app, title="fogg Settings")
            self.fogg = load_fogg()
            self.cfg = self.fogg.load_config()
            self._loading = True
            self._pending: dict[tuple[str, str], tuple[int, object]] = {}
            self._saved_timer_id = 0
            self._css_provider = Gtk.CssProvider()
            self._theme_monitor = None
            self._test_proc = None

            self.set_default_size(900, 660)
            self.set_size_request(680, 480)
            self._apply_theme()
            self._watch_theme()
            self._build_ui()
            self._select_page(page)
            self._loading = False
            self._refresh_server_statuses_async()

            bind_close_shortcuts(self, Gdk, Gtk)
            self.connect("close-request", self._on_close_request)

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

        # -------------------------------------------------- persistence --

        def _get(self, section: str, key: str, default):
            val = self.fogg.get_setting(self.cfg, section, key, None)
            return default if val is None else val

        def _commit_setting(self, section: str, key: str, value) -> None:
            try:
                applied = self.fogg.apply_setting(section, key, value)
                cur = self.cfg
                for part in section.split("."):
                    cur = cur.setdefault(part, {})
                cur[key] = applied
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

        def _flash_saved(self, text: str = "Saved", is_error: bool = False) -> None:
            if not hasattr(self, "_saved_label"):
                return
            self._saved_label.set_text(text if is_error else "Saved ✓")
            self._saved_label.set_tooltip_text(text)
            self._saved_label.set_visible(True)
            if self._saved_timer_id:
                GLib.source_remove(self._saved_timer_id)
            self._saved_timer_id = GLib.timeout_add(2400, self._hide_saved)

        def _hide_saved(self) -> bool:
            self._saved_timer_id = 0
            if hasattr(self, "_saved_label"):
                self._saved_label.set_visible(False)
            return False

        def _on_close_request(self, _win) -> bool:
            self._flush_pending()
            return False

        # ----------------------------------------------- widget helpers --

        def _switch_row(self, title, subtitle, section, key, default, extra_cb=None, initial=None):
            row = Adw.SwitchRow(title=title, subtitle=subtitle)
            row.set_active(bool(self._get(section, key, default) if initial is None else initial))

            def _on_notify(r, _p):
                val = r.get_active()
                self._save_now(section, key, val)
                if extra_cb:
                    extra_cb(val)

            row.connect("notify::active", _on_notify)
            return row

        def _slider_row(self, title, subtitle, section, key, default, lo, hi, step, fmt,
                        is_int=False, marks=None, pill_class="fogg-value-pill"):
            val = max(lo, min(hi, float(self._get(section, key, default))))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            for side, px in (("top", 10), ("bottom", 10), ("start", 14), ("end", 14)):
                getattr(box, f"set_margin_{side}")(px)

            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            lbl_title = Gtk.Label(label=title, xalign=0)
            lbl_title.add_css_class("heading")
            labels.append(lbl_title)
            if subtitle:
                lbl_sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
                lbl_sub.add_css_class("caption")
                lbl_sub.add_css_class("dim-label")
                labels.append(lbl_sub)
            top.append(labels)

            pill = Gtk.Label(label=fmt(val), valign=Gtk.Align.CENTER)
            pill.add_css_class(pill_class)
            top.append(pill)
            box.append(top)

            adj = Gtk.Adjustment(value=val, lower=lo, upper=hi, step_increment=step, page_increment=step * 4)
            scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=adj, draw_value=False, hexpand=True)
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
            box.append(scale)
            row = Adw.PreferencesRow(child=box, activatable=False)
            return row, scale, pill

        def _spin_row(self, title, subtitle, section, key, default, lo, hi, step=1, digits=0):
            val = max(lo, min(hi, float(self._get(section, key, default))))
            adj = Gtk.Adjustment(value=val, lower=lo, upper=hi, step_increment=step, page_increment=step * 5)
            row = Adw.SpinRow(title=title, subtitle=subtitle, adjustment=adj, digits=digits)
            row.connect("notify::value", lambda r, _p: self._save_debounced(
                section, key, int(round(r.get_value())) if digits == 0 else round(r.get_value(), digits), delay_ms=200
            ))
            return row

        def _entry_row(self, title, section, key, default="", as_list=False):
            row = Adw.EntryRow(title=title)
            val = self._get(section, key, default)
            text = (", ".join(str(x) for x in val) if isinstance(val, (list, tuple)) else str(val or "")) if as_list else str(val if val is not None else default)
            row.set_text(text)

            def _commit(immediate=False):
                raw = row.get_text()
                out = [p.strip() for p in raw.split(",") if p.strip()] if as_list else raw
                (self._save_now if immediate else self._save_debounced)(section, key, out)

            row.connect("changed", lambda _r: _commit(False))
            row.connect("entry-activated", lambda _r: _commit(True))
            return row

        def _combo_row(self, title, subtitle, section, key, options, default):
            cur = self._get(section, key, default)
            opts = list(options)
            match_idx = next((i for i, (_, v) in enumerate(opts) if v == cur or str(v).lower() == str(cur).lower()), -1)
            if match_idx < 0:
                opts.append((str(cur), cur))
                match_idx = len(opts) - 1
            row = Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new([lbl for lbl, _ in opts]))
            row.set_selected(match_idx)
            row.connect("notify::selected", lambda r, _p: self._save_now(section, key, opts[r.get_selected()][1]) if 0 <= r.get_selected() < len(opts) else None)
            return row

        def _service_row(self, title, subtitle, btn_label, unit, label):
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            btn = Gtk.Button(label=btn_label, valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b: self._restart_service(unit, label))
            row.add_suffix(btn)
            return row

        def _add_rows(self, group, specs):
            for spec in specs:
                kind = spec[0]
                if kind == "switch":
                    group.add(self._switch_row(*spec[1:]))
                elif kind == "spin":
                    group.add(self._spin_row(*spec[1:]))
                elif kind == "entry":
                    group.add(self._entry_row(*spec[1:]))
                elif kind == "combo":
                    group.add(self._combo_row(*spec[1:]))
                elif kind == "slider":
                    row, _, _ = self._slider_row(*spec[1:])
                    group.add(row)

        def _spec_page(self, title, icon, groups):
            page = Adw.PreferencesPage(title=title, icon_name=icon)
            for gtitle, gdesc, rows in groups:
                g = Adw.PreferencesGroup(title=gtitle, description=gdesc or "")
                self._add_rows(g, rows)
                page.add(g)
            return page

        # --------------------------------------------------- main layout --

        def _build_ui(self) -> None:
            self._split = Adw.NavigationSplitView(min_sidebar_width=205, max_sidebar_width=240)

            sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            sidebar.add_css_class("fogg-sidebar")
            brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                            margin_top=16, margin_bottom=12, margin_start=16, margin_end=12)
            for txt, cls in (("fogg", "fogg-brand-title"), ("Voice layer settings", "fogg-brand-sub")):
                lbl = Gtk.Label(label=txt, xalign=0)
                lbl.add_css_class(cls)
                brand.append(lbl)
            sidebar.append(brand)

            self._nav_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, vexpand=True)
            self._pages = [
                ("voice", "Voice", "audio-speakers-symbolic", self._build_voice_page),
                ("subtitles", "Speech & Subtitles", "media-view-subtitles-symbolic", self._build_subtitles_page),
                ("vocabulary", "Vocabulary", "accessories-dictionary-symbolic", self._build_vocabulary_page),
                ("safety", "Safety", "security-high-symbolic", self._build_safety_page),
                ("model", "Model", "system-run-symbolic", self._build_model_page),
                ("audio", "Audio & Sounds", "audio-volume-high-symbolic", self._build_audio_page),
                ("wake", "Wake Word", "audio-input-microphone-symbolic", self._build_wake_page),
                ("overlay", "Overlay", "preferences-desktop-display-symbolic", self._build_overlay_page),
                ("conversation", "Conversation", "user-available-symbolic", self._build_conversation_page),
                ("harness", "Harness", "utilities-terminal-symbolic", self._build_harness_page),
                ("evolve", "Self-Upgrades", "software-update-available-symbolic", self._build_evolve_page),
            ]
            self._page_ids = [p[0] for p in self._pages]
            self._page_titles = {p[0]: p[1] for p in self._pages}

            self._stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
            for pid, title, icon_name, builder in self._pages:
                row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, margin_top=4, margin_bottom=4)
                icon = Gtk.Image.new_from_icon_name(icon_name)
                icon.set_pixel_size(16)
                row_box.append(icon)
                row_box.append(Gtk.Label(label=title, xalign=0))
                lrow = Gtk.ListBoxRow(child=row_box)
                lrow.page_id = pid
                self._nav_list.append(lrow)
                self._stack.add_named(builder(), pid)

            self._nav_list.connect("row-selected", self._on_nav_selected)
            sidebar.append(self._nav_list)

            setup_btn = Gtk.Button(label="Run Setup Wizard…", margin_start=10, margin_end=10, margin_top=6)
            setup_btn.add_css_class("flat")
            setup_btn.connect("clicked", lambda _b: (self._flush_pending(), run_bg([FOGG_BIN, "setup"])))
            sidebar.append(setup_btn)

            cfg_hint = Gtk.Label(
                label="~/.config/fogg/config.toml", xalign=0, ellipsize=3,
                margin_start=14, margin_end=10, margin_bottom=12, margin_top=6,
                tooltip_text=self.fogg.user_config_path(create=False),
            )
            cfg_hint.add_css_class("fogg-brand-sub")
            sidebar.append(cfg_hint)
            self._split.set_sidebar(Adw.NavigationPage.new(sidebar, "fogg"))

            toolbar = Adw.ToolbarView()
            header = Adw.HeaderBar()
            self._header_title = Adw.WindowTitle(title="Voice", subtitle="Live-saved to config.toml")
            header.set_title_widget(self._header_title)

            self._saved_label = Gtk.Label(label="Saved ✓", visible=False)
            self._saved_label.add_css_class("fogg-saved-badge")
            header.pack_end(self._saved_label)

            test_btn = Gtk.Button(label="Test Voice")
            test_btn.add_css_class("suggested-action")
            test_btn.connect("clicked", lambda _b: self._test_voice())
            header.pack_end(test_btn)

            toolbar.add_top_bar(header)
            toolbar.set_content(self._stack)
            self._split.set_content(Adw.NavigationPage.new(toolbar, "Settings"))
            self.set_content(self._split)

        def _select_page(self, pid: str) -> None:
            pid = pid if pid in self._page_ids else "voice"
            row = self._nav_list.get_row_at_index(self._page_ids.index(pid))
            if row is not None:
                self._nav_list.select_row(row)
            self._stack.set_visible_child_name(pid)
            self._header_title.set_title(self._page_titles.get(pid, "Settings"))

        def _on_nav_selected(self, _lb, row) -> None:
            if row is not None:
                pid = getattr(row, "page_id", "voice")
                self._stack.set_visible_child_name(pid)
                self._header_title.set_title(self._page_titles.get(pid, "Settings"))

        # --------------------------------------------------- Pages --

        def _build_voice_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Voice", icon_name="audio-speakers-symbolic")
            g_main = Adw.PreferencesGroup(
                title="Speaking Speed &amp; Output",
                description="Changes apply live on the very next spoken turn — no restart needed.",
            )
            g_main.add(self._switch_row(
                "Speak Answers Aloud",
                "Stream fogg's spoken replies through local Kokoro-82M TTS (falls back to text subtitles if unavailable)",
                "voice", "enabled", True, initial=self.fogg.voice_enabled(self.cfg),
            ))
            cur_speed = float(self.fogg.voice_settings(self.cfg).get("speed", 1.25))
            speed_row, self._speed_scale, _ = self._slider_row(
                "Voice Speed", "Native speaking rate multiplier in Kokoro (1.0x = normal, 1.5x = brisk)",
                "voice", "speed", cur_speed, 0.70, 2.00, 0.05, lambda v: f"{float(v):.2f}x",
                marks=[(0.70, "0.7x"), (1.00, "1.0x"), (1.25, "1.25x"), (1.50, "1.5x"), (1.75, "1.75x"), (2.00, "2.0x")],
                pill_class="fogg-speed-pill",
            )
            g_main.add(speed_row)

            pbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                           margin_top=6, margin_bottom=8, margin_start=14, margin_end=14)
            plbl = Gtk.Label(label="Presets:", xalign=0)
            plbl.add_css_class("caption")
            plbl.add_css_class("dim-label")
            pbox.append(plbl)
            for preset in (0.85, 1.0, 1.25, 1.5, 1.75, 2.0):
                b = Gtk.Button(label=f"{preset:g}x")
                b.add_css_class("flat")
                b.add_css_class("fogg-preset-btn")
                b.connect("clicked", lambda _b, val=preset: (self._speed_scale.set_value(val), self._save_now("voice", "speed", val)))
                pbox.append(b)
            pbox.append(Gtk.Box(hexpand=True))
            prev_btn = Gtk.Button(label="Preview Speed")
            prev_btn.add_css_class("suggested-action")
            prev_btn.connect("clicked", lambda _b: self._test_voice())
            pbox.append(prev_btn)
            g_main.add(Adw.PreferencesRow(child=pbox, activatable=False))

            self._test_phrase_row = Adw.EntryRow(title="Preview Phrase")
            self._test_phrase_row.set_text("Hello! This is fogg speaking at your chosen speed.")
            g_main.add(self._test_phrase_row)
            page.add(g_main)

            for gtitle, specs in (
                ("Voice Character", [
                    ("combo", "Speaker", "Kokoro-82M voice", "voice", "speaker", VOICE_SPEAKERS, "af_heart"),
                    ("combo", "Language", "Target spoken language for Kokoro synthesis", "voice", "language", [(l, l) for l in VOICE_LANGUAGES], "English"),
                ]),
                ("Pacing &amp; Low-Latency Streaming", [
                    ("switch", "Trim Silence", "Strip leading/trailing dead air and compress long internal pauses", "voice", "trim_silence", True),
                    ("slider", "Max Internal Pause", "Cap silent gaps inside speech for tight delivery", "voice", "max_pause_ms", 35, 0, 250, 5, lambda v: f"{int(v)} ms", True, [(0, "0"), (35, "35"), (100, "100"), (250, "250 ms")]),
                    ("spin", "Request Timeout (s)", "Seconds to wait for the voice server", "voice", "timeout_s", 20, 5, 120, 1),
                ]),
            ):
                g = Adw.PreferencesGroup(title=gtitle)
                self._add_rows(g, specs)
                page.add(g)

            g_srv = Adw.PreferencesGroup(title="Voice Server")
            self._voice_status_row = self._service_row("Local TTS Server", "Checking server status…", "Restart", self.fogg.VOICE_UNIT, "Voice server")
            g_srv.add(self._voice_status_row)
            self._add_rows(g_srv, [
                ("entry", "Streaming URL", "voice", "url", "http://127.0.0.1:8177/stream"),
                ("entry", "TTS Model", "voice", "model", "hexgrad/Kokoro-82M"),
            ])
            page.add(g_srv)
            return page

        def _test_voice(self) -> None:
            self._flush_pending()
            phrase = self._test_phrase_row.get_text().strip() if hasattr(self, "_test_phrase_row") else ""
            if not phrase:
                spd = float(self.fogg.voice_settings(self.cfg).get("speed", 1.25))
                phrase = f"Testing fogg voice at {spd:g}x speed."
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

        def _build_subtitles_page(self) -> Adw.PreferencesPage:
            page = self._spec_page("Speech & Subtitles", "media-view-subtitles-symbolic", [
                ("Low-Latency Streaming", "Stream both speech recognition and replies for faster responses.", [
                    ("switch", "Stream Speech Recognition", "Finalize push-to-talk & wake transcripts from warm local Whisper (~30 ms)", "speech", "stream", True),
                    ("switch", "Stream Replies Live", "Show answer text word-by-word above the spark as the model writes it", "speech", "stream_replies", True),
                    ("switch", "Early Clause Voice Streaming", "Start speaking long opening clauses before the full sentence finishes", "speech", "stream_clauses", True),
                ]),
                ("Live Streaming Subtitles", "Show words live above the spark while you speak.", [
                    ("switch", "Enable Live Subtitles", "Stream live partial transcripts during push-to-talk and wake listening", "subtitles", "enabled", True, None, self.fogg.subtitles_enabled(self.cfg)),
                    ("switch", "Use GPU Acceleration", "Faster (~20-45 ms updates). Restart subtitles server after changing.", "subtitles", "gpu", True),
                    ("slider", "Refresh Interval", "How often live subtitles refresh while you speak", "subtitles", "interval_ms", 75, 50, 500, 25, lambda v: f"{int(v)} ms", True, [(50, "50"), (150, "150"), (300, "300"), (500, "500 ms")]),
                    ("slider", "Minimum Audio Length", "Minimum speech buffered before sending the first partial", "subtitles", "min_audio_ms", 160, 120, 800, 20, lambda v: f"{int(v)} ms", True),
                    ("slider", "VAD Threshold", "Voice activity detection sensitivity (higher = stricter noise filtering)", "subtitles", "vad_threshold", 0.35, 0.05, 0.95, 0.05, lambda v: f"{float(v):.2f}"),
                    ("spin", "Max Displayed Characters", "Trim older words past this length", "subtitles", "max_chars", 280, 60, 800, 20),
                    ("entry", "Language", "subtitles", "language", "en"),
                    ("entry", "Spelling Hint", "subtitles", "hint", "Fogg."),
                ]),
            ])
            g_srv = Adw.PreferencesGroup(title="Subtitles Server &amp; Capture")
            self._stt_status_row = self._service_row("Whisper Live Server", "Checking server status…", "Restart", self.fogg.STT_UNIT, "Subtitles server")
            g_srv.add(self._stt_status_row)
            self._add_rows(g_srv, [
                ("entry", "Microphone Device", "subtitles", "device", "@DEFAULT_SOURCE@"),
                ("entry", "Whisper Model Path", "subtitles", "model", "~/.local/share/voxtype/models/ggml-base.en.bin"),
                ("entry", "STT Server URL", "subtitles", "url", "http://127.0.0.1:8179/inference"),
                ("entry", "Secondary STT URL (optional)", "subtitles", "lt_url", ""),
            ])
            page.add(g_srv)
            return page

        def _build_vocabulary_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Vocabulary", icon_name="accessories-dictionary-symbolic")
            vb = self.fogg.vocabulary_settings(self.cfg)
            app_count = len(self.fogg._vocab_app_names(self.cfg, limit=100))

            g_main = Adw.PreferencesGroup(
                title="Custom Vocabulary",
                description="Bias Whisper and post-STT correction toward your names, projects, and installed apps.",
            )
            g_main.add(self._switch_row("Enable Custom Vocabulary", "Feed custom terms into Whisper prompts and fix mishearings", "vocabulary", "enabled", True, extra_cb=lambda _v: self._refresh_vocab_preview()))
            g_main.add(self._switch_row("Include Installed Desktop Apps", f"Automatically bias recognition toward installed apps ({app_count} found)", "vocabulary", "include_apps", True, extra_cb=lambda _v: self._refresh_vocab_preview()))
            words_row = self._entry_row("Custom Words (comma-separated)", "vocabulary", "words", "", as_list=True)
            words_row.connect("changed", lambda _r: self._refresh_vocab_preview())
            g_main.add(words_row)
            page.add(g_main)

            self._vocab_reps: dict[str, str] = dict(vb["replacements"])
            self._vocab_rep_rows: list[Adw.ActionRow] = []
            self._vocab_reps_group = Adw.PreferencesGroup(
                title="Mishearing Replacements",
                description='Map recurring speech recognition mishearings (e.g. "omarchi") to canonical spellings ("Omarchy").',
            )
            self._vocab_src_entry = Adw.EntryRow(title="Heard As (e.g. omarchi)")
            self._vocab_dst_entry = Adw.EntryRow(title="Replace With (e.g. Omarchy)")
            add_btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
            add_btn.add_css_class("suggested-action")
            add_btn.connect("clicked", lambda _b: self._add_vocab_replacement())
            self._vocab_dst_entry.add_suffix(add_btn)
            self._vocab_dst_entry.connect("entry-activated", lambda _r: self._add_vocab_replacement())
            self._vocab_reps_group.add(self._vocab_src_entry)
            self._vocab_reps_group.add(self._vocab_dst_entry)
            page.add(self._vocab_reps_group)
            self._rebuild_vocab_rep_rows()

            g_test = Adw.PreferencesGroup(title="Live Preview &amp; Tester")
            self._vocab_hint_row = Adw.ActionRow(
                title="Effective Whisper Hint",
                subtitle=self.fogg.build_stt_hint(self.cfg, self.fogg.subtitles_settings(self.cfg)["hint"]) or "(none)",
            )
            self._vocab_test_entry = Adw.EntryRow(title="Test Phrase (e.g. submit to omarchi on hyperland)")
            self._vocab_test_result = Adw.ActionRow(title="Corrected Output", subtitle="Type a phrase above to test")
            self._vocab_test_entry.connect("changed", lambda _r: self._refresh_vocab_preview())
            for r in (self._vocab_hint_row, self._vocab_test_entry, self._vocab_test_result):
                g_test.add(r)
            page.add(g_test)
            return page

        def _rebuild_vocab_rep_rows(self) -> None:
            for old in self._vocab_rep_rows:
                self._vocab_reps_group.remove(old)
            self._vocab_rep_rows.clear()
            for src, dst in sorted(self._vocab_reps.items()):
                row = Adw.ActionRow(title=f"{src}  →  {dst}")
                rm_btn = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER)
                rm_btn.add_css_class("flat")
                rm_btn.connect("clicked", lambda _b, k=src: self._remove_vocab_replacement(k))
                row.add_suffix(rm_btn)
                self._vocab_reps_group.add(row)
                self._vocab_rep_rows.append(row)

        def _add_vocab_replacement(self) -> None:
            src, dst = self._vocab_src_entry.get_text().strip(), self._vocab_dst_entry.get_text().strip()
            if not src or not dst:
                return
            self._vocab_reps[src] = dst
            self._vocab_src_entry.set_text("")
            self._vocab_dst_entry.set_text("")
            self._save_now("vocabulary", "replacements", dict(self._vocab_reps))
            self._rebuild_vocab_rep_rows()
            self._refresh_vocab_preview()

        def _remove_vocab_replacement(self, src: str) -> None:
            if self._vocab_reps.pop(src, None) is not None:
                self._save_now("vocabulary", "replacements", dict(self._vocab_reps))
                self._rebuild_vocab_rep_rows()
                self._refresh_vocab_preview()

        def _refresh_vocab_preview(self) -> None:
            if hasattr(self, "_vocab_hint_row"):
                self._vocab_hint_row.set_subtitle(
                    self.fogg.build_stt_hint(self.cfg, self.fogg.subtitles_settings(self.cfg)["hint"]) or "(none)"
                )
            if hasattr(self, "_vocab_test_entry") and hasattr(self, "_vocab_test_result"):
                sample = self._vocab_test_entry.get_text().strip()
                self._vocab_test_result.set_subtitle(
                    self.fogg.apply_vocabulary(self.cfg, sample) if sample else "Type a phrase above to test"
                )

        def _build_safety_page(self) -> Adw.PreferencesPage:
            return self._spec_page("Safety", "security-high-symbolic", [
                ('Spoken "Yes" Confirmation Gate', 'Require an explicit spoken "yes" before destructive or risky commands run.', [
                    ("switch", "Require Spoken Confirmation", "Intercept destructive deletes, sudo, git reset, locking, and risky routes", "safety", "confirm_destructive", True, lambda val: self._save_now("harness", "confirm_destructive", val)),
                    ("slider", "Confirmation Window", "Seconds a pending confirmation stays active before auto-cancelling", "safety", "confirm_timeout_s", 30, 5, 120, 5, lambda v: f"{int(v)} s", True, [(5, "5s"), (30, "30s"), (60, "60s"), (120, "120s")]),
                ]),
                ("Protected Routes &amp; Patterns", "Built-in destructive shell/task detection is always active when confirmation is on.", [
                    ("entry", "Always-Confirm Routes (comma-separated)", "safety", "confirm_routes", "lock", True),
                    ("entry", "Always-Confirm Actions (route:arg, comma-separated)", "safety", "confirm_actions", "window:close", True),
                    ("entry", "Extra Risky Regex Patterns (comma-separated)", "safety", "extra_patterns", "", True),
                ]),
            ])

        def _build_model_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Model", icon_name="system-run-symbolic")
            self._model_syncing = False
            self._model_prov_opts = provider_combo_options(include_inherit=False)
            self._active_model_prov = self.fogg.provider_of(self.cfg)
            self._model_preset_opts: list[tuple[str, str]] = []

            g_main = Adw.PreferencesGroup(
                title="Base LLM Provider",
                description="Choose any cloud or local provider for routing, answers, vision, clipboard, logs, and harness.",
            )
            self._model_prov_row = Adw.ComboRow(
                title="Active Provider",
                subtitle=self.fogg.provider_spec(self._active_model_prov)["description"],
                model=Gtk.StringList.new([lbl for lbl, _ in self._model_prov_opts]),
            )
            cur_idx = next((i for i, (_, pid) in enumerate(self._model_prov_opts) if pid == self._active_model_prov), 0)
            self._model_prov_row.set_selected(cur_idx)
            self._model_prov_row.connect("notify::selected", self._on_model_provider_selected)
            g_main.add(self._model_prov_row)

            self._model_preset_row = Adw.ComboRow(
                title="Model Preset",
                subtitle="Pick a curated model or type any custom model ID below",
            )
            self._model_preset_row.connect("notify::selected", self._on_model_preset_selected)
            g_main.add(self._model_preset_row)

            self._model_id_row = Adw.EntryRow(title="Model ID (preset or custom)")
            self._model_id_row.connect("changed", lambda _r: self._on_model_field_changed("model", self._model_id_row.get_text().strip(), False))
            self._model_id_row.connect("entry-activated", lambda _r: self._on_model_field_changed("model", self._model_id_row.get_text().strip(), True))
            g_main.add(self._model_id_row)

            self._model_effort_row = Adw.ComboRow(
                title="Thinking / Reasoning Effort",
                subtitle="Low keeps route decisions fast and responsive",
                model=Gtk.StringList.new([lbl for lbl, _ in EFFORT_OPTS]),
            )
            self._model_effort_row.connect("notify::selected", self._on_model_effort_selected)
            g_main.add(self._model_effort_row)

            self._model_endpoint_row = Adw.EntryRow(title="API Endpoint URL")
            self._model_endpoint_row.connect("changed", lambda _r: self._on_model_field_changed("endpoint", self._model_endpoint_row.get_text().strip(), False))
            self._model_endpoint_row.connect("entry-activated", lambda _r: self._on_model_field_changed("endpoint", self._model_endpoint_row.get_text().strip(), True))
            g_main.add(self._model_endpoint_row)

            self._model_temp_row = Adw.SpinRow(
                title="Temperature",
                subtitle="0.00 gives deterministic routing decisions",
                adjustment=Gtk.Adjustment(value=0.0, lower=0.0, upper=2.0, step_increment=0.05, page_increment=0.2),
                digits=2,
            )
            self._model_temp_row.connect("notify::value", lambda r, _p: self._on_model_field_changed("temperature", round(r.get_value(), 2), False))
            g_main.add(self._model_temp_row)

            self._model_max_tok_row = Adw.SpinRow(
                title="Max Output Tokens",
                subtitle="Maximum tokens per model response",
                adjustment=Gtk.Adjustment(value=1024, lower=64, upper=32768, step_increment=64, page_increment=256),
                digits=0,
            )
            self._model_max_tok_row.connect("notify::value", lambda r, _p: self._on_model_field_changed("max_tokens", int(round(r.get_value())), False))
            g_main.add(self._model_max_tok_row)

            self._model_prewarm_row = Adw.SwitchRow(
                title="Prewarm Prompt",
                subtitle="Send instructions while speaking (for local servers with KV cache)",
            )
            self._model_prewarm_row.connect("notify::active", lambda r, _p: self._on_model_field_changed("prewarm", r.get_active(), True))
            g_main.add(self._model_prewarm_row)

            g_main.add(self._spin_row("Decision Timeout (s)", "Give up on the model after this many seconds", "model", "timeout_s", 20, 5, 120, 1))

            self._model_test_row = Adw.ActionRow(
                title="Test Model Connection",
                subtitle="Send a quick live routing check to the active provider",
            )
            test_model_btn = Gtk.Button(label="Test Model", valign=Gtk.Align.CENTER)
            test_model_btn.add_css_class("suggested-action")
            test_model_btn.connect("clicked", lambda _b: self._test_model_connection())
            self._model_test_row.add_suffix(test_model_btn)
            g_main.add(self._model_test_row)
            page.add(g_main)

            g_keys = Adw.PreferencesGroup(
                title="API Keys (Per Provider)",
                description="Saved locally in ~/.config/fogg/keys/ (mode 0600, separate from config.toml). Environment variables are also detected automatically.",
            )
            self._api_key_widgets: dict[str, tuple[Adw.PasswordEntryRow, Gtk.Label]] = {}
            for spec in self.fogg.provider_list():
                pid = spec["id"]
                if pid == "claude":
                    continue
                krow = Adw.PasswordEntryRow(title=f"{spec['label']} API Key")
                badge = Gtk.Label(valign=Gtk.Align.CENTER)
                badge.add_css_class("fogg-value-pill")
                save_btn = Gtk.Button(label="Save", valign=Gtk.Align.CENTER)
                save_btn.add_css_class("suggested-action")
                clear_btn = Gtk.Button(label="Clear", valign=Gtk.Align.CENTER)
                clear_btn.add_css_class("flat")
                save_btn.connect("clicked", lambda _b, p=pid: self._save_api_key(p))
                clear_btn.connect("clicked", lambda _b, p=pid: self._clear_api_key(p))
                krow.connect("entry-activated", lambda _r, p=pid: self._save_api_key(p))
                krow.add_suffix(badge)
                krow.add_suffix(save_btn)
                krow.add_suffix(clear_btn)
                g_keys.add(krow)
                self._api_key_widgets[pid] = (krow, badge)
            page.add(g_keys)

            self._sync_model_provider_widgets(self._active_model_prov)
            self._refresh_api_key_badges()
            return page

        def _sync_model_provider_widgets(self, prov: str) -> None:
            self._model_syncing = True
            try:
                self._active_model_prov = prov
                spec = self.fogg.provider_spec(prov)
                ps = self.fogg.provider_settings(self.cfg, prov)
                self._model_prov_row.set_subtitle(spec["description"])

                presets = list(spec["presets"]) + [("Custom model ID…", "__custom__")]
                self._model_preset_opts = presets
                self._model_preset_row.set_model(Gtk.StringList.new([lbl for lbl, _ in presets]))
                cur_model = ps["model"]
                match_idx = next((i for i, (_, mid) in enumerate(presets) if mid == cur_model), len(presets) - 1)
                self._model_preset_row.set_selected(match_idx)
                self._model_id_row.set_text(cur_model)

                show_effort = bool(spec.get("supports_effort"))
                self._model_effort_row.set_visible(show_effort)
                if show_effort:
                    eff = ps.get("effort", "low")
                    e_idx = next((i for i, (_, v) in enumerate(EFFORT_OPTS) if v == eff), 0)
                    self._model_effort_row.set_selected(e_idx)

                is_http = bool(spec.get("supports_endpoint"))
                self._model_endpoint_row.set_visible(is_http)
                self._model_temp_row.set_visible(is_http)
                self._model_max_tok_row.set_visible(is_http)
                self._model_prewarm_row.set_visible(bool(spec.get("supports_prewarm")))
                if is_http:
                    self._model_endpoint_row.set_text(ps["endpoint"])
                    self._model_temp_row.set_value(max(0.0, min(2.0, float(ps["temperature"]))))
                    self._model_max_tok_row.set_value(max(64, min(32768, int(ps["max_tokens"]))))
                    self._model_prewarm_row.set_active(bool(ps.get("prewarm", False)))
            finally:
                self._model_syncing = False

        def _on_model_provider_selected(self, row, _p) -> None:
            if self._loading or self._model_syncing:
                return
            idx = row.get_selected()
            if not (0 <= idx < len(self._model_prov_opts)):
                return
            prov = self._model_prov_opts[idx][1]
            self._save_now("model", "provider", prov)
            self._sync_model_provider_widgets(prov)

        def _on_model_preset_selected(self, row, _p) -> None:
            if self._loading or self._model_syncing:
                return
            idx = row.get_selected()
            if not (0 <= idx < len(self._model_preset_opts)):
                return
            mid = self._model_preset_opts[idx][1]
            if mid == "__custom__":
                return
            self._model_syncing = True
            try:
                self._model_id_row.set_text(mid)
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
            if key == "model":
                if not value:
                    return
                match_idx = next((i for i, (_, mid) in enumerate(self._model_preset_opts) if mid == value), len(self._model_preset_opts) - 1)
                self._model_syncing = True
                try:
                    self._model_preset_row.set_selected(match_idx)
                finally:
                    self._model_syncing = False
            sec = f"model.{self._active_model_prov}"
            (self._save_now if immediate else self._save_debounced)(sec, key, value)

        def _refresh_api_key_badges(self) -> None:
            for pid, (_row, badge) in self._api_key_widgets.items():
                ks = self.fogg.provider_key_status(self.cfg, pid)
                txt, tip = format_key_status(ks)
                badge.set_text(txt)
                badge.set_tooltip_text(tip)

        def _save_api_key(self, prov: str) -> None:
            krow, _badge = self._api_key_widgets[prov]
            raw = krow.get_text().strip()
            if not raw:
                self._flash_saved("Enter an API key first", is_error=True)
                return
            try:
                self.fogg.set_provider_api_key(prov, raw)
                krow.set_text("")
                self._refresh_api_key_badges()
                self._flash_saved(f"Saved {self.fogg.provider_spec(prov)['short_label']} API key")
            except Exception as e:
                self._flash_saved(f"Key save failed: {e}", is_error=True)

        def _clear_api_key(self, prov: str) -> None:
            krow, _badge = self._api_key_widgets[prov]
            try:
                self.fogg.set_provider_api_key(prov, "")
                krow.set_text("")
                self._refresh_api_key_badges()
                self._flash_saved(f"Cleared {self.fogg.provider_spec(prov)['short_label']} key")
            except Exception as e:
                self._flash_saved(f"Key clear failed: {e}", is_error=True)

        def _test_model_connection(self) -> None:
            self._flush_pending()
            self._model_test_row.set_subtitle("Testing active model connection…")

            def _worker():
                try:
                    r = subprocess.run([FOGG_BIN, "model", "test"], capture_output=True, text=True, timeout=30)
                    lines = (r.stdout or r.stderr or "").strip().splitlines()
                    msg = lines[0] if lines else ("OK" if r.returncode == 0 else "Model test failed")
                except Exception as e:
                    msg = f"Test failed: {e}"
                GLib.idle_add(self._model_test_row.set_subtitle, msg[:160])

            threading.Thread(target=_worker, daemon=True).start()

        def _build_audio_page(self) -> Adw.PreferencesPage:
            return self._spec_page("Audio & Sounds", "audio-volume-high-symbolic", [
                ("Media Ducking &amp; Pausing", "Automatically pause music, video, and other apps while talking to fogg.", [
                    ("switch", "Pause Other Audio While Talking", "Pause MPRIS players and mute other PipeWire streams", "audio", "pause_other", True),
                    ("switch", "Resume Audio When Done", "Automatically resume/unmute after fogg finishes speaking", "audio", "resume", True),
                    ("entry", "Ignored Players / Apps (comma-separated)", "audio", "ignore", "", True),
                ]),
                ("Sound Cues", "Soft chimes for wake-word activation, completion, and errors.", [
                    ("switch", "Enable Sound Cues", "Play soft cues when called by wake word (push-to-talk stays silent)", "sounds", "enabled", True),
                    ("slider", "Cue Volume", "Relative to system speaker volume", "sounds", "volume", 0.5, 0.0, 1.0, 0.05, lambda v: f"{int(round(float(v) * 100))}%", False, [(0.0, "0%"), (0.5, "50%"), (1.0, "100%")]),
                ]),
                ("Keys &amp; Typing", "", [
                    ("spin", "Tap-to-Latch Threshold (ms)", "Presses shorter than this stay latched until tapped again", "keys", "tap_ms", 250, 50, 1000, 25),
                    ("spin", "Double-Tap Window (ms)", "Two taps within this window trigger the double-tap action", "keys", "double_ms", 400, 100, 1500, 25),
                    ("spin", "Typing Character Delay (ms)", "Delay between characters in the type route", "typing", "delay_ms", 1, 0, 50, 1),
                ]),
            ])

        def _build_wake_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Wake Word", icon_name="audio-input-microphone-symbolic")
            g_srv = Adw.PreferencesGroup(
                title="Hands-Free Listener",
                description='Say "fogg" with no key. Listener settings take effect after restarting the listener.',
            )
            self._wake_switch = Adw.SwitchRow(title='Wake Word Listener ("fogg")', subtitle="Checking fogg-listen.service…")
            self._wake_switch.connect("notify::active", self._on_wake_toggled)
            g_srv.add(self._wake_switch)
            g_srv.add(self._service_row("Apply Wake Settings", "Restart fogg-listen.service to pick up edited wake settings", "Restart Listener", self.fogg.WAKE_UNIT, "Wake listener"))
            page.add(g_srv)

            for gtitle, specs in (
                ("Detection &amp; Sensitivity", [
                    ("entry", "Wake Words (comma-separated)", "wake", "words", "fogg, fog", True),
                    ("entry", "Language", "wake", "language", "en"),
                    ("entry", "Spelling Hint", "wake", "hint", "Assistant name: Fogg. Commands start with Fogg or Hey Fogg."),
                    ("entry", "Microphone Device", "wake", "device", "auto"),
                    ("slider", "Speech Loudness Threshold", "Lower if fogg misses you; raise if typing wakes it", "wake", "loudness", 2.0, 1.0, 5.0, 0.1, lambda v: f"{float(v):.1f}x"),
                    ("combo", "Voice Barge-In", "Allow speaking over fogg's voice to interrupt it", "wake", "barge_in", [("Auto (echo-cancelled mic only)", "auto"), ("Always On (headphones)", True), ("Off (talk key only)", False)], "auto"),
                ]),
                ("Turn-Taking Timings", [
                    ("slider", "End-of-Speech Pause", "Silence duration before processing your utterance", "wake", "pause_s", 0.6, 0.2, 3.0, 0.1, lambda v: f"{float(v):.1f} s"),
                    ("slider", "Unfinished Phrase Allowance", "Extra wait when your sentence trails off mid-thought", "wake", "unfinished_s", 1.6, 0.0, 5.0, 0.1, lambda v: f"{float(v):.1f} s"),
                    ("spin", "Follow-Up Wait (s)", 'Time to speak after saying "fogg" alone', "wake", "follow_s", 6, 1, 30, 1),
                    ("spin", "Follow-Up Listening Window (s)", "Keep listening after each reply without the wake word (0 = off)", "wake", "converse_s", 20, 0, 600, 5),
                    ("spin", "Question Reply Window (s)", "Minimum follow-up window when fogg asks a question", "wake", "ask_s", 20, 0, 600, 5),
                    ("spin", "Stay-With-Me Timeout (s)", 'How long "fogg, stay with me" stays open in silence', "wake", "stay_s", 120, 10, 600, 10),
                ]),
            ):
                g = Adw.PreferencesGroup(title=gtitle)
                self._add_rows(g, specs)
                page.add(g)
            return page

        def _on_wake_toggled(self, row, _p) -> None:
            if self._loading:
                return
            want_on = row.get_active()
            row.set_subtitle("Starting listener…" if want_on else "Stopping listener…")

            def _worker():
                subprocess.run([FOGG_BIN, "wake", "on" if want_on else "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _build_overlay_page(self) -> Adw.PreferencesPage:
            page = self._spec_page("Overlay", "preferences-desktop-display-symbolic", [
                ("Spark Orb Appearance", "The animated plasma spark and caption bubble shown while listening and speaking.", [
                    ("slider", "Orb Diameter", "Size of the on-screen spark in pixels", "overlay", "size", 180, 80, 360, 10, lambda v: f"{int(v)} px", True, [(80, "80"), (180, "180"), (280, "280"), (360, "360")]),
                    ("slider", "Bottom Margin", "Distance from the bottom edge of the screen", "overlay", "bottom", 56, 0, 240, 4, lambda v: f"{int(v)} px", True),
                    ("slider", "Voice Reactivity", "How strongly the spark pulses in response to your voice", "overlay", "sensitivity", 1.0, 0.2, 3.0, 0.1, lambda v: f"{float(v):.1f}x"),
                    ("switch", "Show What Was Heard", "Display your transcript while deciding and keep it small above the answer", "overlay", "show_heard", True),
                    ("spin", "Result Hold Duration (ms)", "How long a completed action stays visible", "overlay", "done_ms", 1300, 300, 10000, 100),
                    ("spin", "Reading Time per Character (ms)", "Extra display time scaled by answer length", "overlay", "answer_ms_per_char", 55, 10, 200, 5),
                ]),
            ])
            g_colors = Adw.PreferencesGroup(title="Orb Color Palette", description="Four hex colors blended across the spark shader.")
            defaults = ["#2fd5ff", "#7a5cff", "#ff4d9d", "#ffb347"]
            cur = list(self._get("overlay", "colors", defaults))
            cur = (cur + defaults)[:4]
            self._color_entries = []
            for idx, lbl in enumerate(("Primary Glow", "Secondary Glow", "Accent Swirl", "Highlight Warmth")):
                erow = Adw.EntryRow(title=lbl)
                erow.set_text(str(cur[idx]))
                swatch = Gtk.DrawingArea(content_width=22, content_height=22, valign=Gtk.Align.CENTER)
                swatch._hex_color = str(cur[idx])
                swatch.set_draw_func(self._draw_swatch)
                erow.add_prefix(swatch)
                self._color_entries.append((erow, swatch))
                erow.connect("changed", lambda _r, i=idx: self._on_color_changed(i))
                g_colors.add(erow)
            page.add(g_colors)

            g_render = Adw.PreferencesGroup(title="Rendering")
            g_render.add(self._switch_row("Software Rendering (CPU)", "Draw the spark on CPU if GPU VRAM is full. Restart overlay to apply.", "overlay", "software", False))
            g_render.add(self._service_row("Overlay Service", "Restart fogg-overlay.service if rendering mode changed", "Restart Overlay", self.fogg.UNIT, "Overlay"))
            page.add(g_render)
            return page

        def _draw_swatch(self, area, cr, w, h) -> None:
            r, g, b = (c / 255.0 for c in parse_hex_rgb(getattr(area, "_hex_color", "#7aa2f7"), (122, 162, 247)))
            rad = 5.0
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
            swatch._hex_color = erow.get_text().strip()
            swatch.queue_draw()
            vals = [r.get_text().strip() for r, _ in self._color_entries]
            if all(len(v) == 7 and v.startswith("#") for v in vals):
                self._save_debounced("overlay", "colors", vals, delay_ms=300)

        def _build_conversation_page(self) -> Adw.PreferencesPage:
            return self._spec_page("Conversation", "user-available-symbolic", [
                ("Short-Term Memory", 'Lets fogg understand follow-ups like "and in miles?" or "louder".', [
                    ("spin", "Memory Window (seconds)", "How long recent exchanges stay in context (0 = fresh)", "conversation", "memory_s", 180, 0, 3600, 15),
                    ("spin", "Remembered Turns", "Maximum recent exchanges kept in context", "conversation", "turns", 4, 0, 20, 1),
                ]),
                ("Speech &amp; Fallback", "", [
                    ("spin", "Speech Recognizer Timeout (s)", "How long to wait for voxtype after you stop speaking", "speech", "timeout_s", 60, 5, 300, 5),
                    ("entry", "Fallback Route (empty = none)", "fallback", "route", ""),
                ]),
            ])

        def _build_harness_page(self) -> Adw.PreferencesPage:
            return self._spec_page("Harness", "utilities-terminal-symbolic", [
                ("Voice Agent Harness", "Full computer-control agent (shell, files, logs, multi-step tasks) with spoken answers.", [
                    ("switch", "Enable Voice Harness", "Allow fogg to handle open-ended system tasks and diagnostics", "harness", "enabled", True),
                    ("combo", "Provider Override", "Leave Inherit to follow the main [model] provider", "harness", "provider", provider_combo_options(include_inherit=True), ""),
                    ("entry", "Model Override (empty = inherit)", "harness", "model", ""),
                    ("combo", "Reasoning Effort", "Effort level for multi-step agent tasks", "harness", "effort", EFFORT_OPTS, "medium"),
                    ("combo", "Permission Mode", "Claude Code tool permission policy for voice tasks", "harness", "permission_mode", [
                        ("Bypass Permissions", "bypassPermissions"), ("Auto", "auto"),
                        ("Accept Edits", "acceptEdits"), ("Don't Ask", "dontAsk"), ("Plan Only", "plan"),
                    ], "bypassPermissions"),
                    ("switch", "Confirm Destructive Actions", "Ask verbally before running irreversible commands", "harness", "confirm_destructive", True),
                ]),
                ("Execution &amp; Session", "", [
                    ("entry", "Default Working Directory", "harness", "cwd", "~"),
                    ("spin", "Task Timeout (s)", "Maximum runtime for a single harness task", "harness", "timeout_s", 120, 15, 600, 15),
                    ("spin", "Session Keep-Alive (s)", "Reuse session for follow-ups (0 = fresh)", "harness", "session_ttl_s", 600, 0, 3600, 30),
                    ("spin", "Max Tool Steps (API / Local)", "Maximum tool loop iterations on non-Claude-CLI providers", "harness", "max_steps", 8, 1, 25, 1),
                ]),
            ])

        def _cmd_entry_row(self, title: str, section: str, key: str):
            import shlex
            row = Adw.EntryRow(title=title)
            val = self._get(section, key, [])
            if isinstance(val, (list, tuple)):
                text = " ".join(shlex.quote(str(x)) for x in val if str(x).strip())
            else:
                text = str(val or "")
            row.set_text(text)

            def _commit(immediate=False):
                raw = row.get_text().strip()
                try:
                    out = shlex.split(raw) if raw else []
                except ValueError:
                    out = [raw] if raw else []
                (self._save_now if immediate else self._save_debounced)(section, key, out)

            row.connect("changed", lambda _r: _commit(False))
            row.connect("entry-activated", lambda _r: _commit(True))
            return row

        def _build_evolve_page(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage(title="Self-Upgrades", icon_name="software-update-available-symbolic")
            self._t3_status = self.fogg.t3_code_status(self.cfg)
            rec = self.fogg.t3_code_recommendation(self.cfg, status=self._t3_status)

            g_t3 = Adw.PreferencesGroup(
                title="T3 Code Companion (Recommended)",
                description=rec["summary"],
            )
            self._t3_status_row = Adw.ActionRow(title="T3 Code", subtitle="Checking T3 Code installation…")
            self._t3_badge = Gtk.Label(label="", valign=Gtk.Align.CENTER)
            self._t3_badge.add_css_class("fogg-value-pill")
            self._t3_status_row.add_suffix(self._t3_badge)

            self._t3_action_btn = Gtk.Button(label="Open T3 Code", valign=Gtk.Align.CENTER)
            self._t3_action_btn.add_css_class("suggested-action")
            self._t3_action_btn.connect("clicked", self._on_t3_action)
            self._t3_status_row.add_suffix(self._t3_action_btn)

            self._t3_site_btn = Gtk.Button(label="t3.codes", valign=Gtk.Align.CENTER)
            self._t3_site_btn.add_css_class("flat")
            self._t3_site_btn.connect("clicked", lambda _b: open_url(self._t3_status.get("url") or "https://t3.codes"))
            self._t3_status_row.add_suffix(self._t3_site_btn)

            recheck_btn = Gtk.Button(label="Re-check", valign=Gtk.Align.CENTER)
            recheck_btn.add_css_class("flat")
            recheck_btn.connect("clicked", lambda _b: self._refresh_server_statuses_async())
            self._t3_status_row.add_suffix(recheck_btn)
            g_t3.add(self._t3_status_row)

            g_t3.add(Adw.ActionRow(
                title="Why pair fogg with T3 Code?",
                subtitle="Background threads, persistent follow-ups, clean diff review, multi-model choice, and spoken announcements — without interrupting your active window.",
            ))
            page.add(g_t3)

            si = self.fogg.self_improve_settings(self.cfg)
            g_fb = Adw.PreferencesGroup(
                title="Voice Self-Upgrades &amp; Terminal Fallback",
                description=rec["fallback_note"],
            )
            g_fb.add(self._switch_row(
                "Enable Voice Self-Upgrades (Dev Mode)",
                "Allow saying improvements aloud (`evolve` &amp; `learn` routes); stays off if FOGG_PRODUCTION=1",
                "self_improve", "enabled", False,
                initial=self.fogg.self_improve_enabled(self.cfg),
            ))
            g_fb.add(self._combo_row(
                "When T3 Code Is Unavailable",
                "Automatically launch a coding agent CLI in a new terminal (Foot / default) if T3 Code is missing or unreachable",
                "self_improve", "fallback",
                [("Open in Terminal (Recommended)", "terminal"), ("Disabled (Error only)", "none")],
                si["fallback"],
            ))
            self._t3_fallback_row = Adw.ActionRow(title="Detected Terminal Fallback", subtitle="Checking…")
            g_fb.add(self._t3_fallback_row)
            g_fb.add(self._combo_row(
                "T3 Code Thread Mode",
                "Reuse one active thread for follow-ups or open a fresh thread per request",
                "self_improve", "thread_mode",
                [("Persistent (reuse thread)", "persistent"), ("Fresh thread per request", "per_request")],
                si["thread_mode"],
            ))
            g_fb.add(self._cmd_entry_row("Terminal Command Override (empty = auto-detect foot)", "self_improve", "terminal_command"))
            g_fb.add(self._cmd_entry_row("Agent CLI Override (empty = auto-detect claude/codex/opencode)", "self_improve", "agent_command"))
            page.add(g_fb)

            self._apply_t3_status(self._t3_status)
            return page

        def _apply_t3_status(self, st: dict) -> None:
            self._t3_status = st or {}
            fmt = format_t3_status_summary(self._t3_status)
            if hasattr(self, "_t3_status_row"):
                self._t3_status_row.set_title(fmt["title"])
                self._t3_status_row.set_subtitle(fmt["subtitle"])
                self._t3_badge.set_text(fmt["badge"])
                self._t3_action_btn.set_label(fmt["action_label"])
                self._t3_site_btn.set_visible(not bool(self._t3_status.get("installed")))
            if hasattr(self, "_t3_fallback_row"):
                if self._t3_status.get("fallback_ready"):
                    term = self._t3_status.get("fallback_terminal") or "terminal"
                    agent = self._t3_status.get("fallback_agent") or "interactive shell (no agent CLI found)"
                    self._t3_fallback_row.set_subtitle(f"{term}  ·  {agent}")
                else:
                    self._t3_fallback_row.set_subtitle("No terminal detected — install foot or set Terminal Command Override")

        def _on_t3_action(self, _btn) -> None:
            kind, argv = build_t3_action_argv(self._t3_status)
            if argv:
                run_bg(argv)
                self._flash_saved("Opening T3 Code…" if kind == "open" else "Launching T3 Code installer…")
            else:
                open_url(self._t3_status.get("url") or "https://t3.codes")

        # ---------------------------------------- background status ops --

        def _restart_service(self, unit: str, label: str) -> None:
            self._flash_saved(f"Restarting {label}…")

            def _worker():
                r = subprocess.run(["systemctl", "--user", "restart", unit], capture_output=True, text=True)
                msg = f"{label} restarted" if r.returncode == 0 else (r.stderr or "restart failed").strip().splitlines()[-1]
                GLib.idle_add(self._flash_saved, msg, r.returncode != 0)
                GLib.idle_add(self._refresh_server_statuses_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _refresh_server_statuses_async(self) -> bool:
            def _probe():
                GLib.idle_add(
                    self._apply_server_statuses,
                    self.fogg.voice_health(self.cfg, timeout=1.0),
                    self.fogg.subtitles_endpoint(self.cfg),
                    service_active(self.fogg.WAKE_UNIT),
                    self.fogg.t3_code_status(self.cfg, check_running=True),
                )

            threading.Thread(target=_probe, daemon=True).start()
            return False

        def _apply_server_statuses(self, voice_info, stt_ep, wake_active: bool, t3_status=None) -> bool:
            if hasattr(self, "_voice_status_row"):
                if voice_info and voice_info.get("ready"):
                    self._voice_status_row.set_subtitle(
                        f"Ready · {voice_info.get('backend') or 'kokoro'} · {voice_info.get('speaker', '')} · {voice_info.get('sample_rate', 24000)} Hz"
                    )
                elif voice_info:
                    self._voice_status_row.set_subtitle(f"Status: {voice_info.get('status', 'starting')}")
                else:
                    self._voice_status_row.set_subtitle("Stopped (run `fogg voice start` or click Restart)")
            if hasattr(self, "_stt_status_row"):
                self._stt_status_row.set_subtitle(
                    f"Running · {stt_ep[0]}" if stt_ep else "Stopped (run `fogg subtitles start` or click Restart)"
                )
            if hasattr(self, "_wake_switch"):
                prev, self._loading = self._loading, True
                self._wake_switch.set_active(wake_active)
                self._wake_switch.set_subtitle('Active · listening for "fogg"' if wake_active else "Off · press talk key or enable here")
                self._loading = prev
            if t3_status is not None:
                self._apply_t3_status(t3_status)
            return False

    class FoggSettingsApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id="dev.fogg.Settings", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
            self._win: FoggSettingsWindow | None = None

        def _present(self, page: str, force_select: bool = False) -> None:
            if self._win is None:
                self._win = FoggSettingsWindow(self, page=page)
                self._win.connect("destroy", lambda _w: setattr(self, "_win", None))
            elif force_select:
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
