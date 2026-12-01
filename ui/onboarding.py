#!/usr/bin/env python3
"""First-run onboarding setup wizard for fogg (GTK 4 + Libadwaita, Omarchy-themed)."""

import os
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import (  # noqa: E402
    FOGG_BIN,
    apply_gtk_theme,
    bind_close_shortcuts,
    build_t3_action_argv,
    format_t3_status_summary,
    load_fogg,
    open_url,
    run_bg,
)

ONBOARDING_STEPS = (
    ("welcome", "Welcome", "Check dependencies and services"),
    ("model", "Model", "Choose Claude, Gemini, OpenAI, OpenRouter, or local"),
    ("voice", "Voice & Streaming", "Speed up recognition, replies, and wake word"),
    ("vocab", "Vocabulary", "Add names, projects, and app spellings"),
    ("safety", "Safety & Keys", "Require spoken yes before risky actions"),
    ("t3code", "T3 Code", "Recommended companion for voice self-upgrades"),
)


def hyprland_binding_snippet() -> str:
    """Recommended Hyprland keybindings for push-to-talk / tap-to-latch."""
    return (
        "# fogg voice layer (hold = push-to-talk, tap = latch)\n"
        "bind  = SUPER ALT, SPACE, exec, ~/.local/bin/fogg down\n"
        "bindr = SUPER ALT, SPACE, exec, ~/.local/bin/fogg up\n"
    )


def summarize_readiness(info: dict) -> list[tuple[str, str, bool, str]]:
    """Turn fogg.system_readiness() output into displayable (title, detail, ok, fix_cmd) rows."""
    vox = info.get("voxtype") or ""
    return [
        ("Speech Daemon (voxtype)", f"Running ({vox})" if vox else "Not running — start voxtype for push-to-talk", bool(vox), "systemctl --user start voxtype"),
        ("Spark Overlay", "Ready" if info.get("overlay") else "Stopped — start fogg-overlay.service", bool(info.get("overlay")), "systemctl --user start fogg-overlay.service"),
        ("Streaming Speech Recognition (fogg-stt)", f"Ready · {info.get('stt_url', '')}" if info.get("stt_ready") else "Stopped — start for instant streaming STT & live subtitles", bool(info.get("stt_ready")), f"{FOGG_BIN} subtitles start"),
        ("Local Voice Output (fogg-voice)", f"Ready · {info.get('voice_backend', 'kokoro')}" if info.get("voice_ready") else "Stopped — start for spoken replies", bool(info.get("voice_ready")), f"{FOGG_BIN} voice start"),
        ("Echo Cancellation (PipeWire AEC)", "Active — barge-in & hands-free ready" if info.get("aec_available") else "Optional — install pipewire/99-fogg-echo-cancel.conf for speaker barge-in", bool(info.get("aec_available")), ""),
        ("Typing & Screen Vision Tools", "wtype + grim installed" if (info.get("wtype") and info.get("grim")) else ("Missing wtype" if not info.get("wtype") else "grim not installed (optional for screen vision)"), bool(info.get("wtype")), ""),
    ]


def parse_replacements_text(raw: str) -> dict[str, str]:
    """Parse 'misheard=Canonical, foo bar=FooBar' or newline-separated pairs into a dict."""
    out: dict[str, str] = {}
    for chunk in str(raw or "").replace("\r", "\n").replace("\n", ",").split(","):
        item = chunk.strip()
        sep = "->" if "->" in item else ("=" if "=" in item else "")
        if sep:
            src, dst = (p.strip() for p in item.split(sep, 1))
            if src and dst:
                out[src] = dst
    return out


def format_replacements_text(mapping: dict[str, str]) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted((mapping or {}).items()))


def _csv(val) -> list[str]:
    if isinstance(val, str):
        return [p.strip() for p in val.split(",") if p.strip()]
    return [str(x).strip() for x in val if str(x).strip()]


def collect_onboarding_updates(form: dict) -> dict[tuple[str, str], object]:
    """Build a normalized config update mapping from onboarding wizard form values."""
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
        ("claude_effort", "model.claude", "effort"),
        ("openai_endpoint", "model.openai", "endpoint"),
        ("openai_model", "model.openai", "model"),
    ):
        if form.get(fk):
            updates[(sec, key)] = str(form[fk]).strip()

    updates[("voice", "enabled")] = bool(form.get("voice_enabled", True))
    if form.get("voice_speed") is not None:
        updates[("voice", "speed")] = float(form["voice_speed"])
    updates[("speech", "stream")] = bool(form.get("stream_stt", True))
    updates[("speech", "stream_replies")] = bool(form.get("stream_replies", True))
    updates[("speech", "stream_clauses")] = bool(form.get("stream_clauses", True))
    updates[("subtitles", "enabled")] = bool(form.get("subtitles_enabled", True))
    if form.get("converse_s") is not None:
        updates[("wake", "converse_s")] = int(form["converse_s"])

    updates[("vocabulary", "enabled")] = bool(form.get("vocab_enabled", True))
    updates[("vocabulary", "include_apps")] = bool(form.get("vocab_include_apps", True))
    updates[("vocabulary", "words")] = _csv(form.get("vocab_words", []))
    raw_reps = form.get("vocab_replacements", {})
    if isinstance(raw_reps, str):
        reps = parse_replacements_text(raw_reps)
    elif isinstance(raw_reps, dict):
        reps = {str(k).strip(): str(v).strip() for k, v in raw_reps.items() if str(k).strip() and str(v).strip()}
    else:
        reps = {}
    updates[("vocabulary", "replacements")] = reps

    confirm_on = bool(form.get("confirm_destructive", True))
    updates[("safety", "confirm_destructive")] = confirm_on
    updates[("harness", "confirm_destructive")] = confirm_on
    if form.get("confirm_timeout_s") is not None:
        updates[("safety", "confirm_timeout_s")] = int(form["confirm_timeout_s"])
    for key in ("confirm_routes", "confirm_actions"):
        if form.get(key) is not None:
            updates[("safety", key)] = _csv(form[key])
    if form.get("evolve_fallback") is not None:
        raw_fb = form["evolve_fallback"]
        if isinstance(raw_fb, bool):
            updates[("self_improve", "fallback")] = "terminal" if raw_fb else "none"
        else:
            s_fb = str(raw_fb).strip().lower()
            updates[("self_improve", "fallback")] = "none" if s_fb in ("none", "off", "false", "0") else "terminal"
    return updates


def _wizard_extra_css(theme: dict[str, str]) -> str:
    return f"""
.fogg-step-chip {{ border-radius: 999px; padding: 4px 12px; font-size: 12px; font-weight: 600; background-color: alpha({theme['muted']}, 0.30); color: {theme['dark_foreground']}; }}
.fogg-step-chip-active {{ background-color: alpha({theme['accent']}, 0.24); color: {theme['accent']}; border: 1px solid alpha({theme['accent']}, 0.55); }}
.fogg-step-chip-done {{ background-color: alpha({theme['green']}, 0.18); color: {theme['green']}; }}
.fogg-ok {{ color: {theme['green']}; font-weight: 700; }}
.fogg-warn {{ color: #ffb347; font-weight: 700; }}
.fogg-code {{ font-family: monospace; font-size: 12px; padding: 10px 12px; border-radius: 8px; background-color: {theme['dark_background']}; }}
"""


def run_app(argv: list[str]) -> int:
    import gi
    for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1")):
        gi.require_version(ns, ver)
    from gi.repository import Adw, Gdk, GLib, Gtk

    class FoggOnboardingWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app, title="fogg Setup")
            self.fogg = load_fogg()
            self.cfg = self.fogg.load_config()
            self._step_idx = 0
            self._css_provider = Gtk.CssProvider()
            self._readiness_rows: list[Adw.ActionRow] = []

            self.set_default_size(780, 620)
            self.set_size_request(620, 480)
            apply_gtk_theme(Adw, Gdk, Gtk, self._css_provider, _wizard_extra_css)
            self._build_ui()
            self._go_step(0)
            self._refresh_readiness_async()
            bind_close_shortcuts(self, Gdk, Gtk)

        def _combo(self, title, subtitle, opts, cur):
            row = Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new([o[0] for o in opts]))
            row.set_selected(next((i for i, (_, v) in enumerate(opts) if v == cur), 0))
            return row

        def _switch(self, title, subtitle, active=False):
            row = Adw.SwitchRow(title=title, subtitle=subtitle)
            row.set_active(bool(active))
            return row

        def _entry(self, title, text=""):
            row = Adw.EntryRow(title=title)
            row.set_text(str(text))
            return row

        def _spin(self, title, subtitle, val, lo, hi, step, digits=0):
            return Adw.SpinRow(
                title=title, subtitle=subtitle, digits=digits,
                adjustment=Gtk.Adjustment(value=val, lower=lo, upper=hi, step_increment=step),
            )

        def _build_ui(self) -> None:
            toolbar = Adw.ToolbarView()
            header = Adw.HeaderBar()
            self._win_title = Adw.WindowTitle(title="Welcome to fogg", subtitle="First-run setup")
            header.set_title_widget(self._win_title)
            self._status_lbl = Gtk.Label(label="")
            self._status_lbl.add_css_class("fogg-saved-badge")
            header.pack_end(self._status_lbl)
            toolbar.add_top_bar(header)

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=8)
            self._step_chips: list[Gtk.Button] = []
            for idx, (_sid, label, _sub) in enumerate(ONBOARDING_STEPS):
                btn = Gtk.Button(label=f"{idx + 1}. {label}")
                btn.add_css_class("flat")
                btn.add_css_class("fogg-step-chip")
                btn.connect("clicked", lambda _b, i=idx: self._go_step(i))
                strip.append(btn)
                self._step_chips.append(btn)
            outer.append(strip)

            self._stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT, transition_duration=180, vexpand=True)
            for name, builder in (
                ("welcome", self._build_welcome_step),
                ("model", self._build_model_step),
                ("voice", self._build_voice_step),
                ("vocab", self._build_vocab_step),
                ("safety", self._build_safety_step),
                ("t3code", self._build_t3code_step),
            ):
                self._stack.add_named(builder(), name)
            outer.append(self._stack)

            footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, margin_top=10, margin_bottom=14, margin_start=18, margin_end=18)
            self._back_btn = Gtk.Button(label="Back")
            self._back_btn.connect("clicked", lambda _b: self._go_step(self._step_idx - 1))
            footer.append(self._back_btn)
            open_btn = Gtk.Button(label="Open Full Settings")
            open_btn.add_css_class("flat")
            open_btn.connect("clicked", self._on_open_settings)
            footer.append(open_btn)
            footer.append(Gtk.Box(hexpand=True))
            self._next_btn = Gtk.Button(label="Next")
            self._next_btn.add_css_class("suggested-action")
            self._next_btn.connect("clicked", self._on_next_or_finish)
            footer.append(self._next_btn)
            outer.append(footer)

            toolbar.set_content(outer)
            self.set_content(toolbar)

        def _build_welcome_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            g_intro = Adw.PreferencesGroup(
                title="Meet fogg — your Omarchy voice layer",
                description='Press your talk key or say "fogg" to control apps, inspect logs, see the screen, or ask anything without touching the focused window.',
            )
            refresh_row = Adw.ActionRow(title="System Readiness", subtitle="Checking local speech, voice, overlay, and desktop tools…")
            ref_btn = Gtk.Button(label="Re-check", valign=Gtk.Align.CENTER)
            ref_btn.connect("clicked", lambda _b: self._refresh_readiness_async())
            refresh_row.add_suffix(ref_btn)
            g_intro.add(refresh_row)
            page.add(g_intro)
            self._readiness_group = Adw.PreferencesGroup(title="Components")
            page.add(self._readiness_group)
            return page

        def _refresh_readiness_async(self) -> None:
            def _worker():
                info = self.fogg.system_readiness(self.cfg)
                GLib.idle_add(self._populate_readiness, summarize_readiness(info), info)
            threading.Thread(target=_worker, daemon=True).start()

        def _populate_readiness(self, rows, info) -> bool:
            for old in self._readiness_rows:
                self._readiness_group.remove(old)
            self._readiness_rows.clear()
            for title, detail, ok, fix_cmd in rows:
                row = Adw.ActionRow(title=title, subtitle=detail)
                badge = Gtk.Label(label="OK" if ok else "Setup", valign=Gtk.Align.CENTER)
                badge.add_css_class("fogg-ok" if ok else "fogg-warn")
                row.add_suffix(badge)
                if not ok and fix_cmd:
                    btn = Gtk.Button(label="Start", valign=Gtk.Align.CENTER)
                    btn.connect("clicked", lambda _b, cmd=fix_cmd, t=title: self._run_fix_cmd(cmd, t))
                    row.add_suffix(btn)
                self._readiness_group.add(row)
                self._readiness_rows.append(row)
            if hasattr(self, "_wake_enable_row"):
                self._wake_enable_row.set_active(bool(info.get("wake_active")))
            if hasattr(self, "_t3_status_row"):
                self._apply_t3_status(info.get("t3_code") or self.fogg.t3_code_status(self.cfg))
            return False

        def _run_fix_cmd(self, cmd: str, label: str) -> None:
            self._status_lbl.set_text(f"Starting {label}…")
            def _worker():
                subprocess.run(cmd.split(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._status_lbl.set_text, f"{label} updated")
                GLib.idle_add(self._refresh_readiness_async)
            threading.Thread(target=_worker, daemon=True).start()

        def _build_model_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            self._model_syncing = False
            g_prov = Adw.PreferencesGroup(
                title="Choose Your Base LLM Provider",
                description="Pick Claude Code CLI (no API key), Anthropic API, Google Gemini, OpenAI, OpenRouter, or a local server.",
            )
            self._prov_opts = [(s["label"], s["id"]) for s in self.fogg.provider_list()]
            self._effort_opts = [("Low (Fastest routing)", "low"), ("Medium", "medium"), ("High", "high")]
            cur_prov = self.fogg.provider_of(self.cfg)
            self._prov_row = self._combo("Provider", self.fogg.provider_spec(cur_prov)["description"], self._prov_opts, cur_prov)
            self._prov_row.connect("notify::selected", self._on_prov_changed)

            self._model_preset_opts: list[tuple[str, str]] = []
            self._model_preset_row = Adw.ComboRow(title="Model Preset", subtitle="Pick a preset or type any custom model ID below")
            self._model_preset_row.connect("notify::selected", self._on_preset_changed)
            self._model_id_row = self._entry("Model ID", "")
            self._effort_row = self._combo("Thinking / Reasoning Effort", "Low keeps decisions under a second", self._effort_opts, "low")
            self._endpoint_row = self._entry("API Endpoint URL", "")
            self._api_key_row = Adw.PasswordEntryRow(title="API Key (stored locally, mode 0600)")
            self._api_key_badge = Gtk.Label(valign=Gtk.Align.CENTER)
            self._api_key_badge.add_css_class("fogg-value-pill")
            self._api_key_row.add_suffix(self._api_key_badge)

            self._test_model_row = Adw.ActionRow(title="Verify Model Connection", subtitle="Runs a quick routing check with your selected provider")
            tbtn = Gtk.Button(label="Test Model", valign=Gtk.Align.CENTER)
            tbtn.connect("clicked", lambda _b: self._test_model())
            self._test_model_row.add_suffix(tbtn)

            for r in (self._prov_row, self._model_preset_row, self._model_id_row,
                      self._effort_row, self._endpoint_row, self._api_key_row, self._test_model_row):
                g_prov.add(r)
            page.add(g_prov)
            self._sync_model_step(cur_prov)
            return page

        def _sync_model_step(self, prov: str) -> None:
            self._model_syncing = True
            try:
                spec = self.fogg.provider_spec(prov)
                ps = self.fogg.provider_settings(self.cfg, prov)
                self._prov_row.set_subtitle(spec["description"])
                presets = list(spec["presets"]) + [("Custom model ID…", "__custom__")]
                self._model_preset_opts = presets
                self._model_preset_row.set_model(Gtk.StringList.new([lbl for lbl, _ in presets]))
                cur_m = ps["model"]
                p_idx = next((i for i, (_, mid) in enumerate(presets) if mid == cur_m), len(presets) - 1)
                self._model_preset_row.set_selected(p_idx)
                self._model_id_row.set_text(cur_m)

                self._effort_row.set_visible(bool(spec.get("supports_effort")))
                if spec.get("supports_effort"):
                    eff = ps.get("effort", "low")
                    self._effort_row.set_selected(next((i for i, (_, v) in enumerate(self._effort_opts) if v == eff), 0))

                is_http = bool(spec.get("supports_endpoint"))
                self._endpoint_row.set_visible(is_http)
                if is_http:
                    self._endpoint_row.set_text(ps["endpoint"])

                self._api_key_row.set_visible(prov != "claude")
                if prov != "claude":
                    self._api_key_row.set_title(f"{spec['label']} API Key")
                    self._api_key_row.set_text("")
                    ks = self.fogg.provider_key_status(self.cfg, prov)
                    self._api_key_badge.set_text(
                        f"Saved · {ks['masked']}" if ks["configured"] else ("Not set" if ks["needs_key"] else "Optional")
                    )
            finally:
                self._model_syncing = False

        def _on_prov_changed(self, row, _p) -> None:
            if self._model_syncing:
                return
            idx = row.get_selected()
            if 0 <= idx < len(self._prov_opts):
                self._sync_model_step(self._prov_opts[idx][1])

        def _on_preset_changed(self, row, _p) -> None:
            if self._model_syncing:
                return
            idx = row.get_selected()
            if 0 <= idx < len(self._model_preset_opts):
                mid = self._model_preset_opts[idx][1]
                if mid != "__custom__":
                    self._model_id_row.set_text(mid)

        def _test_model(self) -> None:
            self._save_current_form(mark_done=False)
            self._test_model_row.set_subtitle("Testing model connection…")
            def _worker():
                r = subprocess.run([FOGG_BIN, "model", "test"], capture_output=True, text=True, timeout=25)
                msg = (r.stdout or r.stderr or "").strip().splitlines()
                GLib.idle_add(self._test_model_row.set_subtitle, (msg[0] if msg else ("OK" if r.returncode == 0 else "Model test failed"))[:140])
            threading.Thread(target=_worker, daemon=True).start()

        def _build_voice_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            sp, vs = self.fogg.speech_settings(self.cfg), self.fogg.voice_settings(self.cfg)
            g_stream = Adw.PreferencesGroup(title="Streaming Speed & Live Feedback", description="Stream both speech recognition and replies for near-instant responses.")
            self._stream_stt_row = self._switch("Stream Speech Recognition", "Use warm local Whisper streaming on key release (~30 ms)", sp["stream"])
            self._stream_replies_row = self._switch("Stream Replies Live", "Display and speak replies incrementally as the model generates them", sp["stream_replies"])
            self._subtitles_row = self._switch("Live Subtitles Above Spark", "Show your words in real time as you speak", self.fogg.subtitles_enabled(self.cfg))
            for r in (self._stream_stt_row, self._stream_replies_row, self._subtitles_row):
                g_stream.add(r)
            page.add(g_stream)

            g_voice = Adw.PreferencesGroup(title="Spoken Voice & Wake Word")
            self._voice_on_row = self._switch("Speak Answers Aloud", "Stream spoken responses through local Kokoro-82M TTS", self.fogg.voice_enabled(self.cfg))
            self._voice_speed_row = self._spin("Voice Speed", "1.0x = normal, 1.25x = crisp, 1.5x = brisk", float(vs.get("speed", 1.25)), 0.7, 2.0, 0.05, digits=2)
            tv = Gtk.Button(label="Test Voice", valign=Gtk.Align.CENTER)
            tv.connect("clicked", lambda _b: (self._save_current_form(False), run_bg([FOGG_BIN, "voice", "test", "Hello! fogg is ready and tuned to your preferred speed."])))
            self._voice_speed_row.add_suffix(tv)
            self._wake_enable_row = self._switch('Enable Hands-Free Wake Word ("fogg")', 'Say "fogg" without pressing any key (runs fogg-listen.service)')
            self._converse_row = self._spin("Follow-Up Listening Window (seconds)", "Keep listening without the wake word after each exchange (0 = off)", int(self.fogg.get_setting(self.cfg, "wake", "converse_s", 20)), 0, 300, 5)
            for r in (self._voice_on_row, self._voice_speed_row, self._wake_enable_row, self._converse_row):
                g_voice.add(r)
            page.add(g_voice)
            return page

        def _build_vocab_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            vb = self.fogg.vocabulary_settings(self.cfg)
            app_count = len(self.fogg._vocab_app_names(self.cfg, limit=100))
            g_v = Adw.PreferencesGroup(title="Custom Vocabulary for Names & Apps", description="Bias Whisper and post-STT correction toward your names, projects, and installed apps.")
            self._vocab_on_row = self._switch("Enable Custom Vocabulary", "Improves recognition accuracy and fixes recurring mishearings", vb["enabled"])
            self._vocab_apps_row = self._switch("Include Installed Desktop Apps", f"Automatically bias recognition toward installed apps ({app_count} detected)", vb["include_apps"])
            self._vocab_words_row = self._entry("Custom Words (comma-separated: names, projects, tools)", ", ".join(vb["words"]))
            self._vocab_reps_row = self._entry("Mishearing Fixes (misheard=Canonical, comma-separated)", format_replacements_text(vb["replacements"]))
            for r in (self._vocab_on_row, self._vocab_apps_row, self._vocab_words_row, self._vocab_reps_row):
                g_v.add(r)
            page.add(g_v)

            g_prev = Adw.PreferencesGroup(title="Live Whisper Hint Preview")
            self._vocab_preview_row = Adw.ActionRow(title="Effective STT Prompt", subtitle=self.fogg.build_stt_hint(self.cfg, self.fogg.subtitles_settings(self.cfg)["hint"]) or "(none)")
            g_prev.add(self._vocab_preview_row)
            self._vocab_words_row.connect("changed", lambda _r: self._update_vocab_preview())
            self._vocab_reps_row.connect("changed", lambda _r: self._update_vocab_preview())
            self._vocab_apps_row.connect("notify::active", lambda _r, _p: self._update_vocab_preview())
            page.add(g_prev)
            return page

        def _update_vocab_preview(self) -> None:
            tmp_cfg = {
                **self.cfg,
                "vocabulary": {
                    "enabled": self._vocab_on_row.get_active(),
                    "include_apps": self._vocab_apps_row.get_active(),
                    "words": _csv(self._vocab_words_row.get_text()),
                    "replacements": parse_replacements_text(self._vocab_reps_row.get_text()),
                },
            }
            self._vocab_preview_row.set_subtitle(self.fogg.build_stt_hint(tmp_cfg, self.fogg.subtitles_settings(self.cfg)["hint"]) or "(none)")

        def _build_safety_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            sf = self.fogg.safety_settings(self.cfg)
            g_safe = Adw.PreferencesGroup(title='Spoken "Yes" Confirmation Before Risky Actions', description='fogg pauses before destructive commands and waits for you to say "yes".')
            self._confirm_on_row = self._switch("Require Spoken Confirmation", "Applies to risky built-in routes, terminal commands, and voice harness tasks", sf["confirm_destructive"])
            self._confirm_timeout_row = self._spin("Confirmation Window (seconds)", "Pending risky actions auto-cancel after this timeout", sf["confirm_timeout_s"], 5, 120, 5)
            self._confirm_routes_row = self._entry("Always-Confirm Routes (comma-separated)", ", ".join(sf["confirm_routes"]))
            self._confirm_actions_row = self._entry("Always-Confirm Actions (route:arg, comma-separated)", ", ".join(sf["confirm_actions"]))
            for r in (self._confirm_on_row, self._confirm_timeout_row, self._confirm_routes_row, self._confirm_actions_row):
                g_safe.add(r)
            page.add(g_safe)

            g_keys = Adw.PreferencesGroup(title="Hyprland Talk Keybinding", description="Add these lines to ~/.config/hypr/bindings.conf for push-to-talk alongside wake word.")
            snippet = hyprland_binding_snippet().strip()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
            lbl = Gtk.Label(label=snippet, xalign=0, selectable=True)
            lbl.add_css_class("fogg-code")
            box.append(lbl)
            cbtn = Gtk.Button(label="Copy Keybinding Snippet", halign=Gtk.Align.START)
            cbtn.connect("clicked", lambda _b: self._copy_snippet(snippet))
            box.append(cbtn)
            g_keys.add(Adw.PreferencesRow(child=box, activatable=False))
            page.add(g_keys)
            return page

        def _build_t3code_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            self._t3_status = self.fogg.t3_code_status(self.cfg)
            rec = self.fogg.t3_code_recommendation(self.cfg, status=self._t3_status)

            g_status = Adw.PreferencesGroup(
                title=rec["headline"],
                description=rec["summary"],
            )
            self._t3_status_row = Adw.ActionRow(title="T3 Code", subtitle="Checking T3 Code installation…")
            self._t3_badge = Gtk.Label(label="", valign=Gtk.Align.CENTER)
            self._t3_status_row.add_suffix(self._t3_badge)

            self._t3_action_btn = Gtk.Button(label="Install T3 Code", valign=Gtk.Align.CENTER)
            self._t3_action_btn.add_css_class("suggested-action")
            self._t3_action_btn.connect("clicked", self._on_t3_action)
            self._t3_status_row.add_suffix(self._t3_action_btn)

            self._t3_site_btn = Gtk.Button(label="t3.codes", valign=Gtk.Align.CENTER)
            self._t3_site_btn.add_css_class("flat")
            self._t3_site_btn.connect("clicked", lambda _b: open_url(self._t3_status.get("url") or "https://t3.codes"))
            self._t3_status_row.add_suffix(self._t3_site_btn)

            recheck_btn = Gtk.Button(label="Re-check", valign=Gtk.Align.CENTER)
            recheck_btn.add_css_class("flat")
            recheck_btn.connect("clicked", lambda _b: self._refresh_t3_async())
            self._t3_status_row.add_suffix(recheck_btn)
            g_status.add(self._t3_status_row)
            page.add(g_status)

            g_why = Adw.PreferencesGroup(title="Why fogg + T3 Code work great together")
            for btitle, bdetail in rec["benefits"]:
                g_why.add(Adw.ActionRow(title=btitle, subtitle=bdetail))
            page.add(g_why)

            si = self.fogg.self_improve_settings(self.cfg)
            g_fb = Adw.PreferencesGroup(
                title="Terminal Fallback",
                description=rec["fallback_note"],
            )
            self._evolve_fallback_row = self._switch(
                "Fall Back to Terminal When T3 Code Is Unavailable",
                "Opens your coding agent CLI in a new Foot/default terminal if T3 Code is not installed or not running",
                si["fallback"] == "terminal",
            )
            g_fb.add(self._evolve_fallback_row)
            page.add(g_fb)

            self._apply_t3_status(self._t3_status)
            return page

        def _refresh_t3_async(self) -> None:
            self._t3_status_row.set_subtitle("Checking T3 Code…")
            def _worker():
                st = self.fogg.t3_code_status(self.cfg, check_running=True)
                GLib.idle_add(self._apply_t3_status, st)
            threading.Thread(target=_worker, daemon=True).start()

        def _apply_t3_status(self, st: dict) -> bool:
            self._t3_status = st or {}
            fmt = format_t3_status_summary(self._t3_status)
            self._t3_status_row.set_title(fmt["title"])
            self._t3_status_row.set_subtitle(fmt["subtitle"])
            self._t3_badge.set_text(fmt["badge"])
            self._t3_badge.remove_css_class("fogg-ok")
            self._t3_badge.remove_css_class("fogg-warn")
            self._t3_badge.add_css_class("fogg-ok" if fmt["badge_ok"] else "fogg-warn")
            self._t3_action_btn.set_label(fmt["action_label"])
            self._t3_site_btn.set_visible(not bool(self._t3_status.get("installed")))
            return False

        def _on_t3_action(self, _btn) -> None:
            kind, argv = build_t3_action_argv(self._t3_status)
            if argv:
                run_bg(argv)
                self._status_lbl.set_text("Opening T3 Code…" if kind == "open" else "Launching T3 Code installer…")
            else:
                open_url(self._t3_status.get("url") or "https://t3.codes")

        def _copy_snippet(self, text: str) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
                self._status_lbl.set_text("Copied ✓")

        def _go_step(self, idx: int) -> None:
            idx = max(0, min(len(ONBOARDING_STEPS) - 1, idx))
            self._step_idx = idx
            sid, title, subtitle = ONBOARDING_STEPS[idx]
            self._stack.set_visible_child_name(sid)
            self._win_title.set_title(title)
            self._win_title.set_subtitle(subtitle)
            self._back_btn.set_sensitive(idx > 0)
            self._next_btn.set_label("Finish Setup" if idx == len(ONBOARDING_STEPS) - 1 else "Next")
            for i, chip in enumerate(self._step_chips):
                chip.remove_css_class("fogg-step-chip-active")
                chip.remove_css_class("fogg-step-chip-done")
                if i == idx:
                    chip.add_css_class("fogg-step-chip-active")
                elif i < idx:
                    chip.add_css_class("fogg-step-chip-done")

        def _collect_form(self) -> dict:
            pick = lambda row, opts, fb: opts[row.get_selected()][1] if 0 <= row.get_selected() < len(opts) else fb
            prov = pick(self._prov_row, self._prov_opts, "claude")
            return {
                "provider": prov,
                "model_id": self._model_id_row.get_text().strip(),
                "model_effort": pick(self._effort_row, self._effort_opts, "low"),
                "model_endpoint": self._endpoint_row.get_text().strip(),
                "api_key": self._api_key_row.get_text().strip() if prov != "claude" else "",
                "voice_enabled": self._voice_on_row.get_active(),
                "voice_speed": round(self._voice_speed_row.get_value(), 2),
                "stream_stt": self._stream_stt_row.get_active(),
                "stream_replies": self._stream_replies_row.get_active(),
                "stream_clauses": True,
                "subtitles_enabled": self._subtitles_row.get_active(),
                "converse_s": int(round(self._converse_row.get_value())),
                "vocab_enabled": self._vocab_on_row.get_active(),
                "vocab_include_apps": self._vocab_apps_row.get_active(),
                "vocab_words": self._vocab_words_row.get_text(),
                "vocab_replacements": self._vocab_reps_row.get_text(),
                "confirm_destructive": self._confirm_on_row.get_active(),
                "confirm_timeout_s": int(round(self._confirm_timeout_row.get_value())),
                "confirm_routes": self._confirm_routes_row.get_text(),
                "confirm_actions": self._confirm_actions_row.get_text(),
                "evolve_fallback": "terminal" if self._evolve_fallback_row.get_active() else "none",
            }

        def _save_current_form(self, mark_done: bool = False) -> None:
            form = self._collect_form()
            updates = collect_onboarding_updates(form)
            self.fogg.update_config(updates)
            if form.get("api_key") and form.get("provider") != "claude":
                self.fogg.set_provider_api_key(form["provider"], form["api_key"])
                self._api_key_row.set_text("")
                ks = self.fogg.provider_key_status(self.cfg, form["provider"])
                self._api_key_badge.set_text(f"Saved · {ks['masked']}" if ks["configured"] else "Not set")
            self.fogg.set_voice(bool(updates[("voice", "enabled")]))
            self.fogg.set_subtitles(bool(updates[("subtitles", "enabled")]))
            self.cfg = self.fogg.load_config()
            if mark_done:
                self.fogg.mark_onboarding_completed({"mode": "gui"})
                run_bg([FOGG_BIN, "wake", "on" if self._wake_enable_row.get_active() else "off"])

        def _on_next_or_finish(self, _btn) -> None:
            if self._step_idx < len(ONBOARDING_STEPS) - 1:
                self._go_step(self._step_idx + 1)
                return
            try:
                self._save_current_form(mark_done=True)
                self._status_lbl.set_text("Setup complete ✓")
                self.close()
            except Exception as e:
                self._status_lbl.set_text(f"Error: {e}")

        def _on_open_settings(self, _btn) -> None:
            try:
                self._save_current_form(mark_done=False)
            except Exception:
                pass
            run_bg([FOGG_BIN, "settings"])

    class FoggOnboardingApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id="dev.fogg.Setup")
            self._win: FoggOnboardingWindow | None = None

        def do_activate(self) -> None:
            if self._win is None:
                self._win = FoggOnboardingWindow(self)
                self._win.connect("destroy", lambda _w: setattr(self, "_win", None))
            self._win.present()

    return FoggOnboardingApp().run([argv[0]])


def main() -> int:
    return run_app(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
