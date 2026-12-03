#!/usr/bin/env python3
"""Voice-guided Setup Wizard for fogg (GTK 4 + Libadwaita, Omarchy-themed)."""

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
    build_t3_action_argv,
    disable_scroll_wheel,
    format_t3_status_summary,
    load_fogg,
    open_url,
    run_bg,
)
from ui.onboarding_visuals import (  # noqa: E402
    OrbModel,
    draw_orb,
)
from ui.onboarding_wizard import (  # noqa: E402
    CHEAT_SHEET,
    CHECK_BY_ID,
    STEP_IDS,
    CheckState,
    LogTail,
    Navigate,
    Run,
    Say,
    Trace,
    WizardEngine,
    WizardIPC,
    normalize_entry,
    resolve_goto_target,
)

ONBOARDING_STEPS = (
    ("welcome", "Ready", "Check dependencies and services"),
    ("model", "Model", "Choose Claude, Gemini, OpenAI, OpenRouter, or local"),
    ("talk", "Talk key", "Push-to-talk keybinding and quick voice check"),
    ("voice", "Voice & hands-free", "Speed up replies and enable wake word"),
    ("music", "Music", "Choose your default music player or service"),
    ("vocab", "Vocabulary", "Add names, projects, and app spellings"),
    ("safety", "Actions & safety", "Require spoken yes before risky actions"),
    ("t3code", "T3 Code", "Recommended companion for voice self-upgrades"),
)

HYPR_BINDINGS_PATH = os.path.expanduser("~/.config/hypr/bindings.conf")
HYPR_BINDINGS_LUA_PATH = os.path.expanduser("~/.config/hypr/bindings.lua")


def _default_fogg_exec() -> str:
    return "/usr/bin/fogg" if os.path.isfile("/usr/bin/fogg") else "~/.local/bin/fogg"


def hyprland_binding_snippet() -> str:
    """Recommended Hyprland keybindings for push-to-talk / tap-to-latch (either Alt key)."""
    fogg_exec = _default_fogg_exec()
    return (
        "# Fogg voice layer (hold = push-to-talk, tap = latch; either Alt key)\n"
        f"bindi  = ALT, Alt_R, exec, {fogg_exec} down\n"
        f"bindri = ALT, Alt_R, exec, {fogg_exec} up\n"
        f"bindi  = ALT, Alt_L, exec, {fogg_exec} down\n"
        f"bindri = ALT, Alt_L, exec, {fogg_exec} up\n"
    )


def hyprland_lua_binding_snippet() -> str:
    """Recommended Hyprland Lua keybinding snippet for Omarchy's bindings.lua (either Alt key)."""
    lua_bin = '"/usr/bin/fogg"' if os.path.isfile("/usr/bin/fogg") else 'os.getenv("HOME") .. "/.local/bin/fogg"'
    return (
        "-- Fogg voice layer (hold = push-to-talk, tap = latch; either Alt key)\n"
        f"local fogg_bin = {lua_bin}\n"
        "hl.unbind(\"ALT + Alt_R\")\n"
        "o.bind_hold(\"ALT + Alt_R\", \"Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)\",\n"
        "            fogg_bin .. \" down\", \"Fogg: Right Alt released\", fogg_bin .. \" up\", { ignore_mods = true })\n"
        "o.bind_hold(\"ALT + Alt_L\", \"Fogg: Left Alt talk key (tap: latch, hold: push-to-talk)\",\n"
        "            fogg_bin .. \" down\", \"Fogg: Left Alt released\", fogg_bin .. \" up\", { ignore_mods = true })\n"
    )


def _decode_hypr_modmask(modmask: int, key: str = "") -> list[str]:
    low = str(key or "").strip().lower()
    mods: list[str] = []
    if modmask & 64:
        mods.append("Super")
    if (modmask & 4) and low not in ("control_r", "control_l"):
        mods.append("Ctrl")
    if (modmask & 8) and low not in ("alt_r", "alt_l"):
        mods.append("Alt")
    if (modmask & 1) and low not in ("shift_r", "shift_l"):
        mods.append("Shift")
    return mods


def _pretty_hypr_key(key: str) -> str:
    k = str(key or "").strip()
    if not k:
        return "Space"
    low = k.lower()
    mapping = {
        "space": "Space",
        "return": "Enter",
        "escape": "Esc",
        "tab": "Tab",
        "backspace": "Backspace",
        "alt_r": "Right Alt",
        "alt_l": "Left Alt",
        "control_r": "Right Ctrl",
        "control_l": "Left Ctrl",
        "shift_r": "Right Shift",
        "shift_l": "Left Shift",
    }
    return mapping.get(low, k.upper() if len(k) == 1 else k.capitalize())


def detect_hyprland_talk_key() -> tuple[str, ...] | None:
    """Inspect live Hyprland binds to discover the user's real fogg talk-key chord."""
    if not shutil.which("hyprctl"):
        return None
    try:
        r = subprocess.run(["hyprctl", "binds", "-j"], capture_output=True, text=True, timeout=1.5)
        if r.returncode != 0 or not r.stdout.strip():
            return None
        binds = json.loads(r.stdout)
        if not isinstance(binds, list):
            return None
        best = None
        for b in binds:
            if not isinstance(b, dict):
                continue
            arg = str(b.get("arg") or "").lower()
            desc = str(b.get("description") or "").lower()
            if ("fogg" in arg and "down" in arg) or ("fogg" in desc and not b.get("release")):
                best = b
                break
        if best is None:
            for b in binds:
                if isinstance(b, dict) and "fogg" in str(b.get("description") or "").lower():
                    best = b
                    break
        if best is not None:
            raw_key = str(best.get("key") or "")
            parts = _decode_hypr_modmask(int(best.get("modmask") or 0), raw_key)
            parts.append(_pretty_hypr_key(raw_key))
            return tuple(parts)
    except Exception:
        pass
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
    """Return True if a fogg talk-key binding is active in Hyprland or present in config."""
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
    """Append the recommended fogg talk-key binding to Hyprland Lua or hyprlang config if absent."""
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

    already = ("fogg down" in existing) or ("fogg" in existing and '" down"' in existing)
    if already:
        reloaded = False
        if reload_hypr and shutil.which("hyprctl"):
            try:
                reloaded = subprocess.run(["hyprctl", "reload"], capture_output=True, timeout=3).returncode == 0
            except Exception:
                reloaded = False
        return {"installed": True, "already_present": True, "reloaded": reloaded, "path": target, "dialect": "lua" if use_lua else "conf"}

    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    sep = "\n" if existing.strip() else ""
    snippet = hyprland_lua_binding_snippet() if use_lua else hyprland_binding_snippet()
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{sep}{snippet}")

    reloaded = False
    if reload_hypr and shutil.which("hyprctl"):
        try:
            reloaded = subprocess.run(["hyprctl", "reload"], capture_output=True, timeout=3).returncode == 0
        except Exception:
            reloaded = False
    return {"installed": True, "already_present": False, "reloaded": reloaded, "path": target, "dialect": "lua" if use_lua else "conf"}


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
    if form.get("music_player") is not None:
        raw_mp = str(form.get("music_player") or "").strip()
        if raw_mp:
            updates[("audio", "music_player")] = load_fogg().normalize_music_player(raw_mp, default="youtube")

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


def _wizard_extra_css(theme: dict[str, str]) -> str:
    is_light = str(theme.get("mode", "dark")).lower() == "light"
    g = 0.55 if is_light else 1.0
    accent = theme["accent"]
    muted = theme["muted"]
    green = theme["green"]
    red = theme["red"]
    fg = theme["foreground"]
    bright = theme["bright_foreground"]
    dim = theme["dark_foreground"]
    dark_bg = theme["dark_background"]
    light_bg = theme["lighter_background"]
    raw_warn = theme.get("yellow", "#e0af68")
    warn = _darken_hex(raw_warn, 0.75) if is_light else raw_warn

    return f"""
.fogg-ok {{ color: {green}; font-weight: 700; }}
.fogg-warn {{ color: {warn}; font-weight: 700; }}
.fogg-code {{ font-family: monospace; font-size: 12px; padding: 10px 12px; border-radius: 8px; background-color: {dark_bg}; }}

.fogg-rail-glyph {{ font-size: 13px; min-width: 16px; }}
.fogg-rail-done {{ color: {green}; font-weight: 700; }}
.fogg-rail-current {{ color: {accent}; font-weight: 700; }}
.fogg-rail-todo {{ color: {dim}; }}
.fogg-rail-warn {{ color: {warn}; font-weight: 700; }}
.fogg-rail-label-current {{ font-weight: 700; color: {bright}; }}

.fogg-guide-bar {{ background-color: {dark_bg}; border-top: 1px solid alpha({muted}, 0.45); padding: 10px 18px; min-height: 72px; }}
.fogg-guide-caption {{ font-size: 13px; color: {fg}; }}
.fogg-guide-caption-dim {{ font-size: 13px; color: {dim}; }}
.fogg-guide-trace {{ font-family: monospace; font-size: 12px; color: {dim}; }}
.fogg-guide-trace.live {{ color: {accent}; }}
.fogg-guide-trace.ok {{ color: {green}; }}
.fogg-guide-trace.err {{ color: {red}; }}

.fogg-banner {{ background-color: alpha({warn}, {0.14 * g:.2f}); border-bottom: 1px solid alpha({warn}, 0.40); padding: 8px 18px; }}

.fogg-keycap {{ font-family: monospace; font-weight: 700; font-size: 12px; padding: 4px 9px; border-radius: 7px; background-color: {dark_bg}; border: 1px solid alpha({muted}, 0.70); border-bottom-width: 2px; color: {bright}; }}
.fogg-keycap.held {{ background-color: alpha({accent}, {0.25 * g:.2f}); border-color: {accent}; color: {accent}; }}

.fogg-check-glyph {{ font-size: 15px; min-width: 20px; }}
.fogg-check-pending {{ color: {dim}; }}
.fogg-check-passed {{ color: {green}; font-weight: 700; }}
.fogg-check-skipped {{ color: {dim}; }}
.fogg-check-warn {{ color: {warn}; font-weight: 700; }}

.fogg-cheat-cell {{ padding: 8px 10px; border-radius: 8px; background-color: {light_bg}; border: 1px solid alpha({muted}, 0.35); }}
.fogg-cheat-key {{ font-size: 12px; font-weight: 700; color: {bright}; }}
.fogg-cheat-val {{ font-family: monospace; font-size: 11px; color: {fg}; }}
"""


def _karaoke_markup(text: str, said: int, theme: dict[str, str]) -> str:
    """Highlight spoken words in bright_foreground and upcoming words in foreground."""
    s = str(text or "")
    n = max(0, min(len(s), int(said)))
    bright = html.escape(theme.get("bright_foreground", "#c0caf5"))
    fg = html.escape(theme.get("foreground", "#a9b1d6"))
    if n <= 0:
        return f'<span foreground="{fg}">{html.escape(s)}</span>'
    if n >= len(s):
        return f'<span foreground="{bright}">{html.escape(s)}</span>'
    return (
        f'<span foreground="{bright}">{html.escape(s[:n])}</span>'
        f'<span foreground="{fg}">{html.escape(s[n:])}</span>'
    )


# ----------------------------------------------------------- Guide Voice --


def _abort_stream_async(stream: Any) -> None:
    if stream is None:
        return

    def _run() -> None:
        try:
            stream.abort()
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


class GuideVoice:
    """Single-worker narration controller using fogg.VoiceStream(kind='guide')."""

    def __init__(
        self,
        fogg_mod: Any,
        get_cfg: Any,
        *,
        on_start: Any = None,
        on_level: Any = None,
        on_progress: Any = None,
        on_end: Any = None,
    ) -> None:
        self._fogg = fogg_mod
        self._get_cfg = get_cfg
        self._on_start = on_start
        self._on_level = on_level
        self._on_progress = on_progress
        self._on_end = on_end
        self._enabled = True
        self._lock = threading.Lock()
        self._pending: tuple[int, str] | None = None
        self._gen = 0
        self._active_stream: Any = None
        self._speaking = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker = threading.Thread(target=self._loop, daemon=True)
        self._worker.start()

    @property
    def speaking(self) -> bool:
        return self._speaking

    def set_enabled(self, on: bool) -> None:
        self._enabled = bool(on)
        if not self._enabled:
            self.cancel()

    def speak(self, text: str) -> int:
        line = str(text or "").strip()
        if not line:
            return 0
        with self._lock:
            self._gen += 1
            gen = self._gen
            stream = self._active_stream
            self._pending = (gen, line) if self._enabled else None
        _abort_stream_async(stream)
        self._wake.set()
        return gen

    def cancel(self) -> None:
        with self._lock:
            self._gen += 1
            self._pending = None
            stream = self._active_stream
        _abort_stream_async(stream)
        self._wake.set()

    def shutdown(self) -> None:
        self._stop.set()
        self.cancel()

    def _floor_free(self) -> bool:
        f = self._fogg
        if f.read("recording") or f.read("awake") or f.read("stage"):
            return False
        if os.path.exists(f.path("followup")):
            return False
        sp_pid, _, _ = f._speaking_info()
        if sp_pid.isdigit() and int(sp_pid) != os.getpid() and os.path.exists(f"/proc/{sp_pid}"):
            return False
        return True

    def _wait_for_floor(self, gen: int, timeout_s: float = 8.0) -> bool:
        deadline = time.monotonic() + timeout_s
        free_since: float | None = None
        while not self._stop.is_set() and time.monotonic() < deadline:
            with self._lock:
                if gen != self._gen or not self._enabled:
                    return False
            if self._floor_free():
                now = time.monotonic()
                if free_since is None:
                    free_since = now
                elif (now - free_since) >= 0.30:
                    return True
            else:
                free_since = None
            time.sleep(0.05)
        return False

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=0.5)
            self._wake.clear()
            while not self._stop.is_set():
                with self._lock:
                    job = self._pending
                    self._pending = None
                if job is None:
                    break
                gen, text = job
                if not self._enabled:
                    if self._on_end:
                        self._on_end(gen, text, False)
                    continue
                cfg = self._get_cfg()
                if not self._fogg.voice_enabled(cfg) or not self._fogg.voice_is_streaming(cfg):
                    if self._on_end:
                        self._on_end(gen, text, False)
                    continue
                if not self._wait_for_floor(gen):
                    if self._on_end:
                        self._on_end(gen, text, False)
                    continue
                with self._lock:
                    if gen != self._gen or not self._enabled:
                        continue
                self._speak_now(gen, cfg, text)

    def _speak_now(self, gen: int, cfg: dict, text: str) -> None:
        f = self._fogg
        self._speaking = True
        if self._on_start:
            self._on_start(gen, text)
        barged = False
        stream = None
        try:
            stream = f.VoiceStream(
                cfg,
                kind="guide",
                show_overlay=False,
                on_level=self._on_level,
                on_progress=(lambda said, full: self._on_progress(gen, said, full)) if self._on_progress else None,
            )
            with self._lock:
                if gen != self._gen or not self._enabled:
                    _abort_stream_async(stream)
                    return
                self._active_stream = stream
            parts = f.sentences_of(text) or [text]
            for part in parts:
                stream.push(part, text)
            stream.finish(text)
            facts = stream.wait()
            barged = bool((facts or {}).get("barged_in"))
        except Exception:
            pass
        finally:
            with self._lock:
                if self._active_stream is stream:
                    self._active_stream = None
            self._speaking = False
            if self._on_level:
                self._on_level(0.0)
            if self._on_end:
                self._on_end(gen, text, barged)


# ----------------------------------------------------------- GTK 4 App ---


def _parse_initial_step(argv: list[str]) -> str:
    """Parse optional `fogg setup [STEP]` argument."""
    for a in argv[1:]:
        if a.startswith("-"):
            continue
        step = resolve_goto_target(a)
        if step:
            return step
    return "welcome"


def _float_center_on_hyprland(fogg_mod: Any) -> None:
    """Best-effort float & center dev.fogg.Setup on Hyprland (Lua 0.56+ and hyprlang)."""
    if not shutil.which("hyprctl"):
        return
    for _ in range(8):
        try:
            r = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=1.5)
            if r.returncode == 0 and r.stdout.strip():
                clients = json.loads(r.stdout)
                hit = next((c for c in clients if isinstance(c, dict) and str(c.get("class") or "").lower() == "dev.fogg.setup"), None)
                if hit and hit.get("address"):
                    addr = str(hit["address"])
                    fogg_mod._hypr_dispatch(
                        f'hl.dsp.focus({{ window = "address:{addr}" }})',
                        fallback=["dispatch", "focuswindow", f"address:{addr}"],
                    )
                    if not hit.get("floating"):
                        fogg_mod._hypr_dispatch(
                            'hl.dsp.window.float({ action = "toggle" })',
                            fallback=["dispatch", "setfloating", f"address:{addr}"],
                        )
                    fogg_mod._hypr_dispatch(
                        "hl.dsp.window.center()",
                        fallback=["dispatch", "centerwindow"],
                    )
                    return
        except Exception:
            pass
        time.sleep(0.15)


def run_app(argv: list[str]) -> int:
    import gi
    for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1")):
        gi.require_version(ns, ver)
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    initial_step = _parse_initial_step(argv)

    class FoggOnboardingWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app, title="Set up Fogg")
            self.fogg = load_fogg()
            self.cfg = self.fogg.load_config()
            self._theme: dict[str, str] = {}
            self._css_provider = Gtk.CssProvider()
            self._readiness_rows: list[Adw.PreferencesRow] = []
            self._readiness_info: dict[str, Any] = {}
            self._readiness_summary: list[tuple[str, str, bool, str]] = []
            self._model_test_failed: bool = False
            self._voice_was_down: bool = False
            self._loading_cfg: bool = False
            self._rail_syncing: bool = False
            self._wake_syncing: bool = False
            self._wake_user_toggled_at: float = 0.0
            self._fix_all_running: bool = False

            progress_path = os.path.join(self.fogg.STATE_DIR, "setup_progress.json")
            legacy_path = os.path.join(self.fogg.STATE_DIR, "first_light.json")
            self.engine = WizardEngine(progress_path=progress_path, legacy_progress_path=legacy_path)

            detected_key = detect_hyprland_talk_key()
            if detected_key:
                self.engine.set_talk_key(detected_key)
                self.engine.binding_ok = True
            else:
                self.engine.binding_ok = check_hyprland_binding()

            self.ipc = WizardIPC(self.fogg.RUN)
            self.log_tail = LogTail(self.fogg.LOG, start_at_end=True)
            self.cmd_tail = self.ipc.command_tail(start_at_end=True)

            self._orb = OrbModel(base_radius=13.5)
            self._last_frame_us: int = 0
            self._last_followup_seen: float = 0.0
            self._followup_started_at: float = 0.0
            self._followup_total_s: float = float(self.fogg.get_setting(self.cfg, "wake", "converse_s", 10)) or 10.0
            self._followup_active_prev: bool = False
            self._user_engaged_prev: bool = False
            self._prev_stage: str = ""
            self._active_say_gen: int = 0
            self._last_caption_text: str = ""
            self._pending_say_id: int = 0
            self._saved_fade_id: int = 0
            self._trace_fade_id: int = 0
            self._last_heartbeat_at: float = 0.0
            self._last_health_poll_at: float = 0.0
            self._config_monitor = None
            self._theme_monitor = None
            self._cmd_monitor = None
            self._initial_welcome_spoken: bool = False

            self.guide = GuideVoice(
                self.fogg,
                lambda: self.cfg,
                on_start=lambda gen, txt: GLib.idle_add(self._on_guide_start, gen, txt),
                on_level=lambda lvl: GLib.idle_add(self._on_guide_level, lvl),
                on_progress=lambda gen, said, full: GLib.idle_add(self._on_guide_progress, gen, said, full),
                on_end=lambda gen, txt, barged: GLib.idle_add(self._on_guide_end, gen, txt, barged),
            )
            self.guide.set_enabled(self.engine.guide_voice)

            self.set_default_size(920, 640)
            self.set_size_request(760, 560)
            self._apply_theme()
            self._build_ui()
            self._watch_files()
            bind_close_shortcuts(self, Gdk, Gtk)
            self.connect("close-request", self._on_close_request)

            self.add_tick_callback(self._on_tick)
            self._poll_id = GLib.timeout_add(120, self._on_runtime_poll)

            # Enter initial step (defer `welcome` spoken greeting until readiness arrives so the count is accurate)
            if initial_step == "welcome":
                self._apply_effects(self.engine.enter_step("welcome", quiet=True))
            else:
                self._apply_effects(self.engine.enter_step(initial_step))
                self._initial_welcome_spoken = True

            self._refresh_readiness_async()
            self._write_ipc_state()
            threading.Thread(target=_float_center_on_hyprland, args=(self.fogg,), daemon=True).start()

        # -- theme & monitors --

        def _animations_enabled(self) -> bool:
            try:
                return bool(Gtk.Settings.get_default().get_property("gtk-enable-animations"))
            except Exception:
                return True

        def _apply_theme(self) -> None:
            self._theme = apply_gtk_theme(Adw, Gdk, Gtk, self._css_provider, _wizard_extra_css)

        def _watch_files(self) -> None:
            try:
                cfg_path = self.fogg.user_config_path(create=False)
                if cfg_path:
                    self._config_monitor = Gio.File.new_for_path(cfg_path).monitor_file(Gio.FileMonitorFlags.NONE, None)
                    self._config_monitor.connect("changed", self._on_config_file_changed)
            except Exception:
                pass
            try:
                self._theme_monitor = Gio.File.new_for_path(THEME_COLORS_PATH).monitor_file(Gio.FileMonitorFlags.NONE, None)
                self._theme_monitor.connect("changed", lambda *_a: GLib.idle_add(self._apply_theme))
            except Exception:
                pass
            try:
                os.makedirs(self.fogg.RUN, exist_ok=True)
                self._cmd_monitor = Gio.File.new_for_path(self.ipc.cmd_path).monitor_file(Gio.FileMonitorFlags.NONE, None)
                self._cmd_monitor.connect("changed", lambda *_a: GLib.idle_add(self._poll_commands))
            except Exception:
                pass

        def _on_config_file_changed(self, _mon, _file, _other, event) -> None:
            if event in (Gio.FileMonitorEvent.CHANGED, Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED):
                GLib.idle_add(self._reload_config_into_ui)

        def _reload_config_into_ui(self) -> bool:
            try:
                self.cfg = self.fogg.load_config()
                self._loading_cfg = True
                try:
                    cur_prov = self.fogg.provider_of(self.cfg)
                    idx = next((i for i, (_, v) in enumerate(self._prov_opts) if v == cur_prov), 0)
                    self._prov_row.set_selected(idx)
                    self._sync_model_step(cur_prov)
                    sp, vs = self.fogg.speech_settings(self.cfg), self.fogg.voice_settings(self.cfg)
                    self._stream_stt_row.set_active(bool(sp["stream"]))
                    self._stream_replies_row.set_active(bool(sp["stream_replies"]))
                    self._subtitles_row.set_active(bool(self.fogg.subtitles_enabled(self.cfg)))
                    self._voice_on_row.set_active(bool(self.fogg.voice_enabled(self.cfg)))
                    self._voice_speed_row.set_value(float(vs.get("speed", 1.25)))
                    self._converse_row.set_value(int(self.fogg.get_setting(self.cfg, "wake", "converse_s", 10)))
                    self._sync_music_step_from_cfg()
                    vb = self.fogg.vocabulary_settings(self.cfg)
                    self._vocab_on_row.set_active(bool(vb["enabled"]))
                    self._vocab_apps_row.set_active(bool(vb["include_apps"]))
                    self._vocab_words_row.set_text(", ".join(vb["words"]))
                    self._vocab_reps_row.set_text(format_replacements_text(vb["replacements"]))
                    sf = self.fogg.safety_settings(self.cfg)
                    self._confirm_on_row.set_active(bool(sf["confirm_destructive"]))
                    self._confirm_timeout_row.set_value(int(sf["confirm_timeout_s"]))
                    self._confirm_routes_row.set_text(", ".join(sf["confirm_routes"]))
                    self._confirm_actions_row.set_text(", ".join(sf["confirm_actions"]))
                finally:
                    self._loading_cfg = False
            except Exception:
                pass
            return False

        # -- widget helpers --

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
            row = Adw.SpinRow(
                title=title, subtitle=subtitle, digits=digits,
                adjustment=Gtk.Adjustment(value=val, lower=lo, upper=hi, step_increment=step),
            )
            disable_scroll_wheel(row, Gtk)
            return row

        def _text_entry_focused(self) -> bool:
            w = self.get_focus()
            return isinstance(w, (Gtk.Editable, Gtk.Text))

        # -- UI construction --

        def _build_ui(self) -> None:
            toolbar = Adw.ToolbarView()
            header = Adw.HeaderBar()

            self._win_title = Adw.WindowTitle(title="Set up Fogg", subtitle=f"Step 1 of {len(ONBOARDING_STEPS)} · Ready")
            header.set_title_widget(self._win_title)

            self._mute_btn = Gtk.ToggleButton(
                icon_name="audio-volume-high-symbolic" if self.engine.guide_voice else "audio-volume-muted-symbolic",
                active=self.engine.guide_voice,
                tooltip_text="Toggle guide voice — say 'mute guide' or 'unmute guide'",
            )
            self._mute_btn.add_css_class("flat")
            self._mute_btn.connect("toggled", self._on_mute_toggled)
            header.pack_end(self._mute_btn)

            self._repeat_btn = Gtk.Button(
                icon_name="view-refresh-symbolic",
                tooltip_text="Repeat — say 'repeat'",
            )
            self._repeat_btn.add_css_class("flat")
            self._repeat_btn.connect("clicked", lambda _b: self._apply_effects(self.engine.command("repeat", source="ui")))
            header.pack_end(self._repeat_btn)

            self._saved_lbl = Gtk.Label(label="", opacity=0.0)
            self._saved_lbl.add_css_class("fogg-saved-badge")
            header.pack_end(self._saved_lbl)

            toolbar.add_top_bar(header)

            # Optional non-intrusive voice-off banner
            root_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

            self._banner_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, reveal_child=False)
            banner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            banner_box.add_css_class("fogg-banner")
            self._banner_lbl = Gtk.Label(label="Voice output is off — showing captions only.", xalign=0, hexpand=True)
            banner_btn = Gtk.Button(label="Start voice", valign=Gtk.Align.CENTER)
            banner_btn.add_css_class("suggested-action")
            banner_btn.connect("clicked", lambda _b: self._run_start_voice())
            banner_box.append(self._banner_lbl)
            banner_box.append(banner_btn)
            self._banner_rev.set_child(banner_box)
            root_vbox.append(self._banner_rev)

            # Main split: 200 px native step rail + scrollable step content
            split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, vexpand=True)

            sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            sidebar.set_size_request(200, -1)
            sidebar.add_css_class("fogg-sidebar")

            self._rail_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, vexpand=True, margin_top=10, margin_bottom=10)
            self._rail_list.add_css_class("navigation-sidebar")
            self._rail_rows: dict[str, Gtk.ListBoxRow] = {}
            self._rail_glyphs: dict[str, Gtk.Label] = {}
            self._rail_labels: dict[str, Gtk.Label] = {}
            for sid, title, _sub in ONBOARDING_STEPS:
                row = Gtk.ListBoxRow()
                row._step_id = sid  # type: ignore[attr-defined]
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=4, margin_bottom=4, margin_start=6, margin_end=6)
                glyph = Gtk.Label(label="○", xalign=0.5)
                glyph.add_css_class("fogg-rail-glyph")
                glyph.add_css_class("fogg-rail-todo")
                lbl = Gtk.Label(label=title, xalign=0, hexpand=True)
                hbox.append(glyph)
                hbox.append(lbl)
                row.set_child(hbox)
                self._rail_list.append(row)
                self._rail_rows[sid] = row
                self._rail_glyphs[sid] = glyph
                self._rail_labels[sid] = lbl
            self._rail_list.connect("row-selected", self._on_rail_selected)
            sidebar.append(self._rail_list)
            split.append(sidebar)

            # Check row registries (populated inside _build_check_group)
            self._check_rows: dict[str, dict[str, Any]] = {}

            self._stack = Gtk.Stack(
                transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
                transition_duration=180,
                hexpand=True,
                vexpand=True,
            )
            for name, builder in (
                ("welcome", self._build_welcome_step),
                ("model", self._build_model_step),
                ("talk", self._build_talk_step),
                ("voice", self._build_voice_step),
                ("music", self._build_music_step),
                ("vocab", self._build_vocab_step),
                ("safety", self._build_safety_step),
                ("t3code", self._build_t3code_step),
                ("finish", self._build_finish_view),
            ):
                self._stack.add_named(builder(), name)
            split.append(self._stack)

            root_vbox.append(split)

            # Fixed 72 px Guide Bar footer
            root_vbox.append(self._build_guide_bar())

            toolbar.set_content(root_vbox)
            self.set_content(toolbar)

        def _build_guide_bar(self) -> Gtk.Widget:
            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            bar.add_css_class("fogg-guide-bar")

            self._orb_area = Gtk.DrawingArea(content_width=44, content_height=44, valign=Gtk.Align.CENTER)
            self._orb_area.set_draw_func(
                lambda _a, cr, w, h: draw_orb(cr, w, h, self._orb.time, self._orb, self._theme, animations=self._animations_enabled())
            )
            bar.append(self._orb_area)

            mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
            self._caption_lbl = Gtk.Label(label="", xalign=0, ellipsize=3, single_line_mode=True)
            self._caption_lbl.add_css_class("fogg-guide-caption")
            self._trace_lbl = Gtk.Label(label="", xalign=0, ellipsize=3, single_line_mode=True)
            self._trace_lbl.add_css_class("fogg-guide-trace")
            mid.append(self._caption_lbl)
            mid.append(self._trace_lbl)
            bar.append(mid)

            nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
            self._back_btn = Gtk.Button(label="Back")
            self._back_btn.add_css_class("flat")
            self._back_btn.connect("clicked", self._on_back_clicked)
            nav.append(self._back_btn)

            self._settings_btn = Gtk.Button(label="Open Settings", visible=False)
            self._settings_btn.add_css_class("flat")
            self._settings_btn.connect("clicked", self._on_open_settings)
            nav.append(self._settings_btn)

            self._continue_btn = Gtk.Button(label="Continue")
            self._continue_btn.add_css_class("suggested-action")
            self._continue_btn.connect("clicked", self._on_continue_clicked)
            nav.append(self._continue_btn)
            bar.append(nav)
            return bar

        # -- Inline "Try it" live check group --

        def _build_check_group(self, check_ids: tuple[str, ...]) -> Adw.PreferencesGroup:
            group = Adw.PreferencesGroup(title="Try it")
            for cid in check_ids:
                row = Adw.ActionRow(
                    title=self.engine.check_prompt(cid),
                    subtitle="",
                )
                glyph = Gtk.Label(label="◌", valign=Gtk.Align.CENTER)
                glyph.add_css_class("fogg-check-glyph")
                glyph.add_css_class("fogg-check-pending")
                spinner = Gtk.Spinner(valign=Gtk.Align.CENTER, visible=False)
                prefix_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, valign=Gtk.Align.CENTER)
                prefix_box.append(glyph)
                prefix_box.append(spinner)
                row.add_prefix(prefix_box)

                model_btn = Gtk.Button(label="Go to Model", valign=Gtk.Align.CENTER, visible=False)
                model_btn.add_css_class("flat")
                model_btn.connect("clicked", lambda _b: self._apply_effects(self.engine.enter_step("model")))
                row.add_suffix(model_btn)

                skip_btn = Gtk.Button(label="Skip", valign=Gtk.Align.CENTER)
                skip_btn.add_css_class("flat")
                skip_btn.connect("clicked", lambda _b, c=cid: self._on_skip_check(c))
                row.add_suffix(skip_btn)

                group.add(row)
                self._check_rows[cid] = {
                    "row": row,
                    "glyph": glyph,
                    "spinner": spinner,
                    "skip_btn": skip_btn,
                    "model_btn": model_btn,
                    "group": group,
                }
                self._apply_check_row_ui(cid, self.engine.checks.get(cid, "pending"), self.engine.check_details.get(cid, ""))
            return group

        def _on_skip_check(self, cid: str) -> None:
            self.engine.checks[cid] = "skipped"
            self.engine.check_details[cid] = "Skipped"
            self.engine._persist()
            self._apply_check_row_ui(cid, "skipped", "Skipped")
            self._render_rail_status()
            self._write_ipc_state()

        def _apply_check_row_ui(self, cid: str, status: str, detail: str = "", show_model_link: bool = False) -> None:
            info = self._check_rows.get(cid)
            if not info:
                return
            row = info["row"]
            glyph = info["glyph"]
            skip_btn = info["skip_btn"]
            model_btn = info["model_btn"]

            row.set_title(self.engine.check_prompt(cid))
            row.set_subtitle(detail or "")
            for cls in ("fogg-check-pending", "fogg-check-passed", "fogg-check-skipped", "fogg-check-warn"):
                glyph.remove_css_class(cls)

            if status == "passed":
                glyph.set_label("✓")
                glyph.add_css_class("fogg-check-passed")
                skip_btn.set_visible(False)
                model_btn.set_visible(False)
            elif status == "skipped":
                glyph.set_label("–")
                glyph.add_css_class("fogg-check-skipped")
                skip_btn.set_visible(False)
                model_btn.set_visible(False)
            elif status == "warn":
                glyph.set_label("!")
                glyph.add_css_class("fogg-check-warn")
                skip_btn.set_visible(True)
                model_btn.set_visible(bool(show_model_link))
            else:
                glyph.set_label("◌")
                glyph.add_css_class("fogg-check-pending")
                skip_btn.set_visible(True)
                model_btn.set_visible(False)

            self._sync_voice_check_visibility()

        def _sync_voice_check_visibility(self) -> None:
            wake_info = self._check_rows.get("wake")
            fu_info = self._check_rows.get("followup")
            if not wake_info or not fu_info:
                return
            wake_on = bool(self.engine.wake_active)
            wake_info["group"].set_visible(wake_on)
            wake_info["row"].set_visible(wake_on)
            fu_visible = wake_on and (self.engine.checks.get("wake") == "passed" or self.engine.checks.get("followup") != "pending")
            fu_info["row"].set_visible(fu_visible)

        # -- Step 1: Ready (welcome) --

        def _build_welcome_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            self._welcome_hdr = Adw.PreferencesGroup(
                title="Ready",
                description="Checking local speech, voice, overlay, and desktop tools.",
            )
            self._fix_all_btn = Gtk.Button(label="Fix all", valign=Gtk.Align.CENTER, visible=False)
            self._fix_all_btn.add_css_class("suggested-action")
            self._fix_all_btn.connect("clicked", lambda _b: self._run_fix_all())

            recheck_btn = Gtk.Button(label="Re-check", valign=Gtk.Align.CENTER)
            recheck_btn.add_css_class("flat")
            recheck_btn.connect("clicked", lambda _b: self._refresh_readiness_async())

            hdr_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            hdr_btns.append(recheck_btn)
            hdr_btns.append(self._fix_all_btn)
            self._welcome_hdr.set_header_suffix(hdr_btns)
            page.add(self._welcome_hdr)

            self._readiness_group = Adw.PreferencesGroup()
            page.add(self._readiness_group)
            return page

        # -- Step 2: Model --

        def _build_model_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            self._model_syncing = False
            g_prov = Adw.PreferencesGroup(
                title="Model",
                description="Choose the provider that routes commands and answers questions.",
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
            tbtn = Gtk.Button(label="Test model", valign=Gtk.Align.CENTER)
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
                line = (msg[0] if msg else ("OK" if r.returncode == 0 else "Model test failed"))[:140]
                GLib.idle_add(self._on_model_test_done, r.returncode == 0, line)

            threading.Thread(target=_worker, daemon=True).start()

        def _on_model_test_done(self, ok: bool, line: str) -> bool:
            self._model_test_failed = not ok
            self._test_model_row.set_subtitle(line)
            self._render_rail_status()
            if ok:
                self._apply_effects(self.engine.on_model_test_passed())
            return False

        # -- Step 3: Talk key --

        def _build_talk_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            g_key = Adw.PreferencesGroup(
                title="Talk key",
                description="Hold it to talk, or tap once to keep Fogg listening.",
            )
            use_lua = os.path.isfile(HYPR_BINDINGS_LUA_PATH)
            self._bind_target_label = "~/.config/hypr/bindings.lua" if use_lua else "~/.config/hypr/bindings.conf"
            self._talk_key_row = Adw.ActionRow(
                title="Talk key",
                subtitle=f"Bound in {self._bind_target_label}" if self.engine.binding_ok else f"Not bound in {self._bind_target_label} yet",
            )

            self._keycaps_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5, valign=Gtk.Align.CENTER)
            self._keycaps: list[Gtk.Label] = []
            self._talk_key_row.add_suffix(self._keycaps_box)

            self._talk_install_btn = Gtk.Button(label="Install", valign=Gtk.Align.CENTER, visible=not self.engine.binding_ok)
            self._talk_install_btn.add_css_class("suggested-action")
            self._talk_install_btn.connect("clicked", lambda _b: self._run_install_key())
            self._talk_key_row.add_suffix(self._talk_install_btn)

            self._talk_ok_glyph = Gtk.Label(label="✓", valign=Gtk.Align.CENTER, visible=self.engine.binding_ok)
            self._talk_ok_glyph.add_css_class("fogg-ok")
            self._talk_key_row.add_suffix(self._talk_ok_glyph)

            self._rebuild_keycaps()
            g_key.add(self._talk_key_row)

            # Collapsible snippet for users who want to inspect or copy it
            snippet = (hyprland_lua_binding_snippet() if use_lua else hyprland_binding_snippet()).strip()
            exp = Adw.ExpanderRow(title="Hyprland binding snippet", subtitle=f"Appended to {self._bind_target_label}")
            sbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
            slbl = Gtk.Label(label=snippet, xalign=0, selectable=True)
            slbl.add_css_class("fogg-code")
            sbox.append(slbl)
            cbtn = Gtk.Button(label="Copy snippet", halign=Gtk.Align.START)
            cbtn.connect("clicked", lambda _b: self._copy_snippet(snippet))
            sbox.append(cbtn)
            exp.add_row(Adw.PreferencesRow(child=sbox, activatable=False))
            g_key.add(exp)
            page.add(g_key)

            page.add(self._build_check_group(("ptt",)))
            return page

        def _rebuild_keycaps(self) -> None:
            child = self._keycaps_box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                self._keycaps_box.remove(child)
                child = nxt
            self._keycaps.clear()
            for name in self.engine.talk_key_parts:
                k = Gtk.Label(label=name)
                k.add_css_class("fogg-keycap")
                self._keycaps_box.append(k)
                self._keycaps.append(k)
            if "ptt" in self._check_rows:
                self._check_rows["ptt"]["row"].set_title(self.engine.check_prompt("ptt"))

        # -- Step 4: Voice & hands-free --

        def _build_voice_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            sp, vs = self.fogg.speech_settings(self.cfg), self.fogg.voice_settings(self.cfg)
            g_voice = Adw.PreferencesGroup(
                title="Voice & hands-free",
                description="Tune spoken replies and optionally listen locally for the wake word.",
            )
            self._voice_on_row = self._switch("Speak answers aloud", "Stream spoken responses through local Kokoro-82M TTS", self.fogg.voice_enabled(self.cfg))
            self._voice_speed_row = self._spin("Voice speed", "1.0x = normal, 1.25x = crisp, 1.5x = brisk", float(vs.get("speed", 1.25)), 0.7, 2.0, 0.05, digits=2)
            tv = Gtk.Button(label="Test voice", valign=Gtk.Align.CENTER)
            tv.connect("clicked", lambda _b: self._run_test_voice())
            self._voice_speed_row.add_suffix(tv)
            self._wake_enable_row = self._switch('Hands-free wake word ("Fogg")', 'Say "Fogg" without pressing any key (runs locally)')
            self._wake_enable_row.connect("notify::active", self._on_wake_switch_toggled)
            self._converse_row = self._spin("Follow-up window (seconds)", "Keep listening without the wake word after an answer (0 = off)", int(self.fogg.get_setting(self.cfg, "wake", "converse_s", 10)), 0, 300, 5)
            for r in (self._voice_on_row, self._voice_speed_row, self._wake_enable_row, self._converse_row):
                g_voice.add(r)
            page.add(g_voice)

            g_stream = Adw.PreferencesGroup(title="Streaming & subtitles")
            self._stream_stt_row = self._switch("Stream speech recognition", "Warm local Whisper streaming on key release (~30 ms)", sp["stream"])
            self._stream_replies_row = self._switch("Stream replies live", "Display and speak replies incrementally as they generate", sp["stream_replies"])
            self._subtitles_row = self._switch("Live subtitles above spark", "Show your words in real time as you speak", self.fogg.subtitles_enabled(self.cfg))
            for r in (self._stream_stt_row, self._stream_replies_row, self._subtitles_row):
                g_stream.add(r)
            page.add(g_stream)

            page.add(self._build_check_group(("wake", "followup")))
            self._sync_voice_check_visibility()
            return page

        def _on_wake_switch_toggled(self, row, _p) -> None:
            if self._wake_syncing or self._loading_cfg:
                return
            on = bool(row.get_active())
            self._wake_user_toggled_at = time.monotonic()
            self.engine.wake_active = on
            self._sync_voice_check_visibility()
            if on:
                self._apply_effects(self.engine.on_wake_enabled())

            def _worker() -> None:
                subprocess.run([FOGG_BIN, "wake", "on" if on else "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._show_saved, "Hands-free on ✓" if on else "Hands-free off")
                GLib.idle_add(self._refresh_readiness_async)

            threading.Thread(target=_worker, daemon=True).start()

        # -- Step 5: Music --

        def _build_music_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            self._music_syncing = False
            self._music_checks: dict[str, Gtk.CheckButton] = {}
            self._music_radio_anchor: Gtk.CheckButton | None = None

            g_main = Adw.PreferencesGroup(
                title="Default music player",
                description='Choose which service or app Fogg uses when you ask to play music. Say "use cliamp for music" anytime to switch.',
            )
            players = {p["id"]: p for p in self.fogg.music_player_list(self.cfg)}

            def _make_player_row(pid: str, label: str, desc: str, badge: str = "", ready: bool = True) -> Adw.ActionRow:
                row = Adw.ActionRow(title=html.escape(label), subtitle=html.escape(desc))
                chk = Gtk.CheckButton(valign=Gtk.Align.CENTER)
                if self._music_radio_anchor is None:
                    self._music_radio_anchor = chk
                else:
                    chk.set_group(self._music_radio_anchor)
                chk.connect("toggled", self._on_music_player_toggled, pid)
                row.add_prefix(chk)
                row.set_activatable_widget(chk)
                if badge:
                    pill = Gtk.Label(label=badge, valign=Gtk.Align.CENTER)
                    pill.add_css_class("fogg-value-pill")
                    if not ready:
                        pill.add_css_class("fogg-warn")
                    row.add_suffix(pill)
                self._music_checks[pid] = chk
                return row

            for pid in self.fogg.MUSIC_PLAYER_PRIMARY_IDS:
                spec = players.get(pid)
                if spec:
                    g_main.add(_make_player_row(pid, spec["label"], spec["description"], spec["badge"], spec["ready"]))
            page.add(g_main)

            g_more = Adw.PreferencesGroup()
            self._music_more_exp = Adw.ExpanderRow(
                title="More services &amp; custom player",
                subtitle="Apple Music, SoundCloud, Tidal, VLC, or enter any other app or service",
            )
            for pid in self.fogg.MUSIC_PLAYER_EXTRA_IDS:
                spec = players.get(pid)
                if spec:
                    self._music_more_exp.add_row(
                        _make_player_row(pid, spec["label"], spec["description"], spec["badge"], spec["ready"])
                    )
            self._music_more_exp.add_row(
                _make_player_row("__custom__", "Custom player or service", "Type any desktop app or web service name below")
            )
            self._music_custom_row = self._entry("Custom player (e.g. Bandcamp, Deezer, Strawberry)", "")
            self._music_custom_row.connect("changed", self._on_music_custom_changed)
            self._music_custom_row.connect("entry-activated", lambda _r: self._autosave())
            self._music_more_exp.add_row(self._music_custom_row)
            g_more.add(self._music_more_exp)
            page.add(g_more)

            self._sync_music_step_from_cfg()
            return page

        def _sync_music_step_from_cfg(self) -> None:
            if not hasattr(self, "_music_checks"):
                return
            cur = self.fogg.music_player_of(self.cfg)
            self._music_syncing = True
            try:
                if cur in self._music_checks:
                    self._music_checks[cur].set_active(True)
                    if cur in self.fogg.MUSIC_PLAYER_EXTRA_IDS:
                        self._music_more_exp.set_expanded(True)
                else:
                    self._music_checks["__custom__"].set_active(True)
                    if not self._music_custom_row.has_focus():
                        self._music_custom_row.set_text(cur)
                    self._music_more_exp.set_expanded(True)
            finally:
                self._music_syncing = False

        def _selected_music_player(self) -> str:
            if not hasattr(self, "_music_checks"):
                return self.fogg.music_player_of(self.cfg)
            for pid, chk in self._music_checks.items():
                if chk.get_active():
                    if pid == "__custom__":
                        custom = self._music_custom_row.get_text().strip()
                        return custom or self.fogg.music_player_of(self.cfg)
                    return pid
            return "youtube"

        def _on_music_player_toggled(self, btn, pid: str) -> None:
            if self._music_syncing or self._loading_cfg or not btn.get_active():
                return
            if pid == "__custom__":
                self._music_more_exp.set_expanded(True)
                if self._music_custom_row.get_text().strip():
                    self._autosave()
                else:
                    self._music_custom_row.grab_focus()
                return
            self._autosave()

        def _on_music_custom_changed(self, _row) -> None:
            if self._music_syncing or self._loading_cfg:
                return
            txt = self._music_custom_row.get_text().strip()
            if txt and "__custom__" in self._music_checks:
                self._music_syncing = True
                try:
                    self._music_checks["__custom__"].set_active(True)
                finally:
                    self._music_syncing = False

        # -- Step 6: Vocabulary --

        def _build_vocab_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            vb = self.fogg.vocabulary_settings(self.cfg)
            app_count = len(self.fogg._vocab_app_names(self.cfg, limit=100))
            g_v = Adw.PreferencesGroup(
                title="Vocabulary",
                description="Bias speech recognition toward your names, projects, and installed apps.",
            )
            self._vocab_on_row = self._switch("Enable custom vocabulary", "Improves recognition accuracy and fixes recurring mishearings", vb["enabled"])
            self._vocab_apps_row = self._switch("Include installed desktop apps", f"Automatically include installed apps ({app_count} detected)", vb["include_apps"])
            self._vocab_words_row = self._entry("Custom words (comma-separated)", ", ".join(vb["words"]))
            self._vocab_reps_row = self._entry("Mishearing fixes (misheard=Canonical)", format_replacements_text(vb["replacements"]))
            for r in (self._vocab_on_row, self._vocab_apps_row, self._vocab_words_row, self._vocab_reps_row):
                g_v.add(r)
            page.add(g_v)

            g_prev = Adw.PreferencesGroup(title="Whisper hint preview")
            self._vocab_preview_row = Adw.ActionRow(title="Effective STT prompt", subtitle=self.fogg.build_stt_hint(self.cfg, self.fogg.subtitles_settings(self.cfg)["hint"]) or "(none)")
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

        # -- Step 6: Actions & safety --

        def _build_safety_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            sf = self.fogg.safety_settings(self.cfg)
            g_safe = Adw.PreferencesGroup(
                title="Actions & safety",
                description='Simple actions run right away; risky ones wait for you to say "yes".',
            )
            self._confirm_on_row = self._switch("Require spoken confirmation", "Applies to risky routes, terminal commands, and voice agent tasks", sf["confirm_destructive"])
            self._confirm_timeout_row = self._spin("Confirmation window (seconds)", "Pending risky actions auto-cancel after this timeout", sf["confirm_timeout_s"], 5, 120, 5)
            self._confirm_routes_row = self._entry("Always-confirm routes (comma-separated)", ", ".join(sf["confirm_routes"]))
            self._confirm_actions_row = self._entry("Always-confirm actions (route:arg)", ", ".join(sf["confirm_actions"]))
            for r in (self._confirm_on_row, self._confirm_timeout_row, self._confirm_routes_row, self._confirm_actions_row):
                g_safe.add(r)
            page.add(g_safe)

            page.add(self._build_check_group(("action",)))
            return page

        # -- Step 7: T3 Code --

        def _build_t3code_step(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            self._t3_status = self.fogg.t3_code_status(self.cfg)
            rec = self.fogg.t3_code_recommendation(self.cfg, status=self._t3_status)

            g_status = Adw.PreferencesGroup(title=rec["headline"], description=rec["summary"])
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

            g_why = Adw.PreferencesGroup(title="Why Fogg + T3 Code work well together")
            for btitle, bdetail in rec["benefits"]:
                g_why.add(Adw.ActionRow(title=btitle, subtitle=bdetail))
            page.add(g_why)

            si = self.fogg.self_improve_settings(self.cfg)
            g_fb = Adw.PreferencesGroup(title="Terminal fallback", description=rec["fallback_note"])
            self._evolve_fallback_row = self._switch(
                "Fall back to terminal when T3 Code is unavailable",
                "Opens your coding agent CLI in a terminal if T3 Code is not installed or running",
                si["fallback"] == "terminal",
            )
            g_fb.add(self._evolve_fallback_row)
            page.add(g_fb)

            self._apply_t3_status(self._t3_status)
            return page

        # -- Finish view (clean summary, no confetti or ranks) --

        def _build_finish_view(self) -> Adw.PreferencesPage:
            page = Adw.PreferencesPage()
            g_sum = Adw.PreferencesGroup(
                title="You're all set",
                description="Everything is saved. Select any row to jump back and adjust it.",
            )
            self._summary_rows: dict[str, Adw.ActionRow] = {}
            for key, title, target_step in (
                ("model", "Model", "model"),
                ("talk", "Talk key", "talk"),
                ("wake", "Hands-free", "voice"),
                ("voice", "Voice", "voice"),
                ("music", "Music player", "music"),
                ("t3code", "T3 Code", "t3code"),
            ):
                row = Adw.ActionRow(title=title, subtitle="", activatable=True)
                chev = Gtk.Image.new_from_icon_name("go-next-symbolic")
                row.add_suffix(chev)
                row.connect("activated", lambda _r, s=target_step: self._apply_effects(self.engine.enter_step(s)))
                g_sum.add(row)
                self._summary_rows[key] = row

            self._untried_row = Adw.ActionRow(title="Not tried yet", subtitle="", visible=False)
            self._untried_btn = Gtk.Button(label="Try now", valign=Gtk.Align.CENTER)
            self._untried_btn.add_css_class("flat")
            self._untried_btn.connect("clicked", self._on_try_untried)
            self._untried_row.add_suffix(self._untried_btn)
            self._untried_target_step = "talk"
            g_sum.add(self._untried_row)
            page.add(g_sum)

            g_say = Adw.PreferencesGroup(title="Things you can say")
            grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True, margin_top=4, margin_bottom=4)
            for idx, (k, v) in enumerate(CHEAT_SHEET):
                cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                cell.add_css_class("fogg-cheat-cell")
                kl = Gtk.Label(label=k, xalign=0)
                kl.add_css_class("fogg-cheat-key")
                vl = Gtk.Label(label=v, xalign=0, wrap=True)
                vl.add_css_class("fogg-cheat-val")
                cell.append(kl)
                cell.append(vl)
                grid.attach(cell, idx % 2, idx // 2, 1, 1)
            g_say.add(Adw.PreferencesRow(child=grid, activatable=False))
            page.add(g_say)
            return page

        def _refresh_finish_summary(self) -> None:
            prov = self.fogg.provider_of(self.cfg)
            ps = self.fogg.provider_settings(self.cfg, prov)
            vs = self.fogg.voice_settings(self.cfg)
            self._summary_rows["model"].set_subtitle(f"{self.fogg.provider_spec(prov)['label']} · {ps['model']}")
            self._summary_rows["talk"].set_subtitle(
                f"{self.engine.talk_key_label} ({'bound' if self.engine.binding_ok else 'not bound'})"
            )
            self._summary_rows["wake"].set_subtitle("On · say \"Fogg\"" if self.engine.wake_active else "Off (talk key only)")
            self._summary_rows["voice"].set_subtitle(
                f"On · {float(vs.get('speed', 1.25)):.2f}x" if self.fogg.voice_enabled(self.cfg) else "Muted (captions only)"
            )
            self._summary_rows["music"].set_subtitle(self.fogg.music_player_label(self.fogg.music_player_of(self.cfg)))
            t3_inst = bool((self._t3_status or {}).get("installed"))
            self._summary_rows["t3code"].set_subtitle("Installed" if t3_inst else "Optional (terminal fallback)")

            untried = self.engine.untried_checks()
            if untried:
                labels = {"ptt": "push-to-talk", "wake": "hands-free", "followup": "follow-up", "action": "desktop action"}
                self._untried_row.set_subtitle(", ".join(labels.get(c, c) for c in untried))
                self._untried_target_step = CHECK_BY_ID[untried[0]].step
                self._untried_row.set_visible(True)
            else:
                self._untried_row.set_visible(False)

        def _on_try_untried(self, _btn) -> None:
            self._apply_effects(self.engine.enter_step(self._untried_target_step))

        # -- Readiness & services --

        def _refresh_readiness_async(self) -> None:
            def _worker():
                info = self.fogg.system_readiness(self.cfg)
                detected_key = detect_hyprland_talk_key()
                bind_ok = (detected_key is not None) or check_hyprland_binding()
                GLib.idle_add(self._populate_readiness, summarize_readiness(info), info, bind_ok, detected_key)
            threading.Thread(target=_worker, daemon=True).start()

        def _populate_readiness(self, rows, info, bind_ok: bool, detected_key: tuple[str, ...] | None) -> bool:
            self._readiness_info = info or {}
            self._readiness_summary = list(rows)
            self.engine.binding_ok = bool(bind_ok)
            if detected_key and detected_key != self.engine.talk_key_parts:
                self.engine.set_talk_key(detected_key)
                self._rebuild_keycaps()

            self._talk_key_row.set_subtitle(
                f"Bound in {self._bind_target_label}" if bind_ok else f"Not bound in {self._bind_target_label} yet"
            )
            self._talk_install_btn.set_visible(not bind_ok)
            self._talk_ok_glyph.set_visible(bind_ok)

            for old in self._readiness_rows:
                self._readiness_group.remove(old)
            self._readiness_rows.clear()

            failing = [r for r in rows if not r[2] and r[3]]
            self.engine.services_down = len(failing)
            self._fix_all_btn.set_visible(bool(failing))

            all_ok = all(r[2] for r in rows)
            if all_ok:
                exp = Adw.ExpanderRow(title="Everything's running", subtitle="All 6 components are ready")
                ok_g = Gtk.Label(label="✓", valign=Gtk.Align.CENTER)
                ok_g.add_css_class("fogg-ok")
                exp.add_prefix(ok_g)
                for title, detail, _ok, _cmd in rows:
                    sub = Adw.ActionRow(title=title, subtitle=detail)
                    b = Gtk.Label(label="OK", valign=Gtk.Align.CENTER)
                    b.add_css_class("fogg-ok")
                    sub.add_suffix(b)
                    exp.add_row(sub)
                self._readiness_group.add(exp)
                self._readiness_rows.append(exp)
            else:
                # Failing rows first, then ready rows
                ordered = sorted(rows, key=lambda r: (1 if r[2] else 0))
                for title, detail, ok, fix_cmd in ordered:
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

            wake_on = bool(info.get("wake_active"))
            self.engine.wake_active = wake_on
            if hasattr(self, "_wake_enable_row") and (time.monotonic() - self._wake_user_toggled_at) > 4.0:
                self._wake_syncing = True
                try:
                    self._wake_enable_row.set_active(wake_on)
                finally:
                    self._wake_syncing = False
            self._sync_voice_check_visibility()

            if hasattr(self, "_t3_status_row"):
                self._apply_t3_status(info.get("t3_code") or self.fogg.t3_code_status(self.cfg))

            voice_ok = bool(info.get("voice_ready")) and bool(self.fogg.voice_enabled(self.cfg))
            if not voice_ok:
                self._voice_was_down = True
                self._banner_rev.set_reveal_child(True)
            else:
                if self._voice_was_down:
                    self._voice_was_down = False
                    self._banner_rev.set_reveal_child(False)
                    self._schedule_say("There I am.", spoken=True, delay_ms=150)

            if self._fix_all_running and self.engine.services_down == 0:
                self._fix_all_running = False
                self._apply_effects(self.engine.on_services_fixed())

            # Speak the initial Ready greeting once readiness is known
            if not self._initial_welcome_spoken and self.engine.step == "welcome":
                self._initial_welcome_spoken = True
                self.engine.spoken_steps.add("welcome")
                self._schedule_say(self.engine.step_line("welcome"), spoken=True, delay_ms=300)

            self._render_rail_status()
            self._write_ipc_state()
            return False

        def _run_fix_all(self) -> None:
            cmds = [(cmd, title) for title, _det, ok, cmd in self._readiness_summary if not ok and cmd]
            if not cmds:
                return
            self._fix_all_running = True
            self._show_saved("Starting services…")

            def _worker():
                for cmd, _title in cmds:
                    subprocess.run(cmd.split(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._refresh_readiness_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _run_fix_cmd(self, cmd: str, label: str) -> None:
            self._show_saved(f"Starting {label}…")

            def _worker():
                subprocess.run(cmd.split(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._show_saved, f"{label} started ✓")
                GLib.idle_add(self._refresh_readiness_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _run_install_key(self) -> None:
            def _worker():
                res = install_hyprland_binding()
                msg = "Talk key already bound" if res.get("already_present") else "Talk key bound ✓"
                GLib.idle_add(self._show_saved, msg)
                GLib.idle_add(self._refresh_readiness_async)
            threading.Thread(target=_worker, daemon=True).start()

        def _run_enable_wake(self) -> None:
            if not self._wake_enable_row.get_active():
                self._wake_enable_row.set_active(True)

        def _run_start_voice(self) -> None:
            self._show_saved("Starting voice server…")
            self.fogg.set_voice(True)
            self.cfg = self.fogg.load_config()

            def _worker():
                subprocess.run([FOGG_BIN, "voice", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run([FOGG_BIN, "voice", "start"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                GLib.idle_add(self._show_saved, "Voice ready ✓")
                GLib.idle_add(self._refresh_readiness_async)

            threading.Thread(target=_worker, daemon=True).start()

        def _run_test_voice(self) -> None:
            self._save_current_form(mark_done=False)
            run_bg([FOGG_BIN, "voice", "test", "Hello! Fogg is ready and tuned to your preferred speed."])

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
                self._show_saved("Opening T3 Code…" if kind == "open" else "Launching installer…")
            else:
                open_url(self._t3_status.get("url") or "https://t3.codes")

        def _copy_snippet(self, text: str) -> None:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
                self._show_saved("Copied ✓")

        # -- Rail & Header sync --

        def _step_needs_attention(self, sid: str) -> bool:
            if sid == "welcome":
                return self.engine.services_down > 0
            if sid == "model":
                if self._model_test_failed:
                    return True
                info = self._readiness_info
                if info:
                    ks = info.get("model_key_status") or {}
                    return not (bool(info.get("claude_installed")) if info.get("provider") == "claude" else bool(ks.get("configured") or not ks.get("needs_key")))
            if sid == "talk":
                return not self.engine.binding_ok
            return False

        def _render_rail_status(self) -> None:
            cur = self.engine.step
            cur_idx = self.engine.step_index
            for idx, (sid, _title, _sub) in enumerate(ONBOARDING_STEPS):
                glyph = self._rail_glyphs[sid]
                lbl = self._rail_labels[sid]
                for cls in ("fogg-rail-done", "fogg-rail-current", "fogg-rail-todo", "fogg-rail-warn"):
                    glyph.remove_css_class(cls)
                lbl.remove_css_class("fogg-rail-label-current")

                if sid == cur:
                    glyph.set_label("●")
                    glyph.add_css_class("fogg-rail-current")
                    lbl.add_css_class("fogg-rail-label-current")
                elif self._step_needs_attention(sid):
                    glyph.set_label("●")
                    glyph.add_css_class("fogg-rail-warn")
                elif sid in self.engine.visited or idx < cur_idx or self.fogg.onboarding_completed():
                    glyph.set_label("✓")
                    glyph.add_css_class("fogg-rail-done")
                else:
                    glyph.set_label("○")
                    glyph.add_css_class("fogg-rail-todo")

            self._rail_syncing = True
            try:
                if cur in self._rail_rows:
                    self._rail_list.select_row(self._rail_rows[cur])
                else:
                    self._rail_list.unselect_all()
            finally:
                self._rail_syncing = False

            # Header & footer buttons
            if cur == "finish":
                self._win_title.set_title("Set up Fogg")
                self._win_title.set_subtitle("Setup complete")
                self._back_btn.set_visible(True)
                self._settings_btn.set_visible(True)
                self._continue_btn.set_label("Done")
            else:
                step_num = cur_idx + 1
                title = ONBOARDING_STEPS[cur_idx][1]
                self._win_title.set_title("Set up Fogg")
                self._win_title.set_subtitle(f"Step {step_num} of {len(ONBOARDING_STEPS)} · {title}")
                self._back_btn.set_visible(cur_idx > 0)
                self._settings_btn.set_visible(False)
                self._continue_btn.set_label("Finish" if cur_idx == len(ONBOARDING_STEPS) - 1 else "Continue")

        def _on_rail_selected(self, _lb, row) -> None:
            if self._rail_syncing or row is None:
                return
            sid = getattr(row, "_step_id", "")
            if sid and sid != self.engine.step:
                self._autosave()
                self._apply_effects(self.engine.enter_step(sid))

        def _on_back_clicked(self, _btn) -> None:
            self._autosave()
            self._apply_effects(self.engine.command("back", source="ui"))

        def _on_continue_clicked(self, _btn) -> None:
            self._autosave()
            self._apply_effects(self.engine.command("next", source="ui"))

        def _on_mute_toggled(self, btn) -> None:
            on = bool(btn.get_active())
            btn.set_icon_name("audio-volume-high-symbolic" if on else "audio-volume-muted-symbolic")
            self.guide.set_enabled(on)
            self.engine.guide_voice = on
            self.engine._persist()
            self._write_ipc_state()

        # -- Caption, Trace & Saved indicator --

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

        def _set_caption(self, text: str, *, dimmed: bool = False) -> None:
            self._last_caption_text = str(text or "").strip()
            self._caption_lbl.set_label(self._last_caption_text)
            self._caption_lbl.remove_css_class("fogg-guide-caption")
            self._caption_lbl.remove_css_class("fogg-guide-caption-dim")
            self._caption_lbl.add_css_class("fogg-guide-caption-dim" if dimmed else "fogg-guide-caption")

        def _set_caption_karaoke(self, text: str, said: int) -> None:
            self._last_caption_text = str(text or "").strip()
            self._caption_lbl.remove_css_class("fogg-guide-caption-dim")
            self._caption_lbl.add_css_class("fogg-guide-caption")
            if self.engine.guide_voice:
                self._caption_lbl.set_markup(_karaoke_markup(self._last_caption_text, said, self._theme))
            else:
                self._caption_lbl.set_label(self._last_caption_text)

        def _set_trace(self, text: str, kind: str = "idle", *, fade_after_s: float = 0.0) -> None:
            if self._trace_fade_id:
                GLib.source_remove(self._trace_fade_id)
                self._trace_fade_id = 0
            self._trace_lbl.set_label(text)
            for cls in ("live", "ok", "err"):
                self._trace_lbl.remove_css_class(cls)
            if kind in ("live", "ok", "err"):
                self._trace_lbl.add_css_class(kind)
            if fade_after_s > 0 and text:
                self._trace_fade_id = GLib.timeout_add(int(fade_after_s * 1000), self._clear_trace)

        def _clear_trace(self) -> bool:
            self._trace_fade_id = 0
            self._trace_lbl.set_label("")
            return False

        # -- Effects --

        def _schedule_say(self, text: str, *, spoken: bool = True, delay_ms: int = 250) -> None:
            if self._pending_say_id:
                GLib.source_remove(self._pending_say_id)
                self._pending_say_id = 0
            self._set_caption(text, dimmed=not spoken)
            if not spoken or not self.engine.guide_voice or self._text_entry_focused():
                return

            def _fire() -> bool:
                self._pending_say_id = 0
                if self._text_entry_focused():
                    return False
                self._active_say_gen = self.guide.speak(text)
                return False

            if delay_ms <= 0:
                _fire()
            else:
                self._pending_say_id = GLib.timeout_add(delay_ms, _fire)

        def _apply_effects(self, effects: list[Any]) -> None:
            if not effects:
                return
            for eff in effects:
                if isinstance(eff, Navigate):
                    if self._pending_say_id:
                        GLib.source_remove(self._pending_say_id)
                        self._pending_say_id = 0
                    self.guide.cancel()
                    if eff.step == "finish":
                        self._save_current_form(mark_done=True)
                        self._refresh_finish_summary()
                    self._stack.set_visible_child_name(eff.step)
                    self._render_rail_status()
                elif isinstance(eff, CheckState):
                    self._apply_check_row_ui(eff.id, eff.status, eff.detail, show_model_link=eff.show_model_link)
                    self._render_rail_status()
                elif isinstance(eff, Trace):
                    heard_part = f'Heard "{eff.heard}" → ' if eff.heard else ""
                    self._set_trace(f"{heard_part}{eff.action}", eff.status, fade_after_s=6.0)
                elif isinstance(eff, Say):
                    self._schedule_say(eff.text, spoken=eff.spoken, delay_ms=220)
                elif isinstance(eff, Run):
                    self._run_effect_action(eff.action, eff.target)

            self._write_ipc_state()

        def _run_effect_action(self, action: str, target: str) -> None:
            if action == "pulse":
                self._orb.pulse()
            elif action == "fix":
                self._run_fix_all()
            elif action == "recheck":
                self._refresh_readiness_async()
            elif action == "enable_wake":
                self._run_enable_wake()
            elif action == "start_voice":
                self._run_start_voice()
            elif action == "install_key":
                self._run_install_key()
            elif action == "test_voice":
                self._run_test_voice()
            elif action == "test_model":
                self._test_model()
            elif action == "mute":
                self._mute_btn.set_active(False)
            elif action == "unmute":
                self._mute_btn.set_active(True)
            elif action == "save_close":
                self._save_and_close()

        # -- GuideVoice callbacks --

        def _on_guide_start(self, gen: int, text: str) -> bool:
            if gen != self._active_say_gen:
                return False
            self._set_caption_karaoke(text, 0)
            self._orb.set_state("speaking")
            return False

        def _on_guide_level(self, lvl: float) -> bool:
            self._orb.set_level(lvl)
            return False

        def _on_guide_progress(self, gen: int, said: int, full: str) -> bool:
            if gen != self._active_say_gen:
                return False
            self._set_caption_karaoke(full, said)
            return False

        def _on_guide_end(self, gen: int, text: str, _barged: bool) -> bool:
            if gen == self._active_say_gen:
                self._set_caption(text, dimmed=True)
                if self._orb.state == "speaking":
                    self._orb.set_state("idle")
            return False

        # -- Animation tick & 120 ms runtime poll --

        def _on_tick(self, _widget, frame_clock) -> bool:
            t_us = frame_clock.get_frame_time()
            dt = 0.016 if self._last_frame_us == 0 else max(0.001, min(0.06, (t_us - self._last_frame_us) / 1_000_000.0))
            self._last_frame_us = t_us
            self._orb.step(dt, animations=self._animations_enabled())
            self._orb_area.queue_draw()
            return True

        def _on_runtime_poll(self) -> bool:
            now = time.monotonic()
            f = self.fogg

            self._poll_commands()

            rec = bool(f.read("recording"))
            awake = bool(f.read("awake"))
            followup = os.path.exists(f.path("followup"))
            stage = f.read("stage") or ""
            stage_heard = f.read("stage_heard") or ""
            sp_pid, _, _ = f._speaking_info()
            other_speaking = sp_pid.isdigit() and int(sp_pid) != os.getpid() and os.path.exists(f"/proc/{sp_pid}")

            if followup:
                self._last_followup_seen = now
                if not self._followup_active_prev:
                    self._followup_started_at = now
                    raw_fu = f.read("followup")
                    try:
                        parsed_fu = float(raw_fu) if raw_fu else 0.0
                    except ValueError:
                        parsed_fu = 0.0
                    fb = float(f.get_setting(self.cfg, "wake", "converse_s", 10))
                    self._followup_total_s = parsed_fu if parsed_fu > 0.0 else (fb if fb > 0.0 else 10.0)
            self._followup_active_prev = followup
            self.engine.followup_live = followup

            # Rising-edge cancel of guide narration when user starts talking
            user_engaged = rec or awake
            if user_engaged and not self._user_engaged_prev:
                if self._pending_say_id:
                    GLib.source_remove(self._pending_say_id)
                    self._pending_say_id = 0
                self.guide.cancel()
            self._user_engaged_prev = user_engaged

            # Live keycap highlight while holding push-to-talk
            for kc in self._keycaps:
                kc.remove_css_class("held")
                if rec:
                    kc.add_css_class("held")

            # Live spinner on the active pending check row while recording or thinking
            active_cid = self.engine.active_check_for_step()
            busy_turn = rec or awake or stage.startswith("deciding")
            for cid, info in self._check_rows.items():
                show_spin = (cid == active_cid) and busy_turn and self.engine.checks.get(cid) == "pending"
                info["spinner"].set_visible(show_spin)
                info["glyph"].set_visible(not show_spin)
                if show_spin:
                    info["spinner"].start()
                else:
                    info["spinner"].stop()

            # Orb state & follow-up ring
            if followup:
                tot = max(1.0, self._followup_total_s)
                rem = max(0.0, tot - (now - self._followup_started_at))
                self._orb.set_followup(rem, tot)
            else:
                self._orb.set_followup(0.0, 1.0)

            if self.guide.speaking:
                self._orb.set_state("speaking")
            elif rec or awake:
                self._orb.set_state("listening")
            elif followup:
                self._orb.set_state("followup")
            elif stage.startswith("deciding"):
                self._orb.set_state("thinking")
            elif other_speaking:
                self._orb.set_state("watching")
            else:
                self._orb.set_state("idle")

            if (rec or awake) and stage_heard:
                self._set_trace(f'Heard "{stage_heard}"', "live")
            elif stage.startswith("deciding"):
                self._set_trace(f'Heard "{stage_heard}" · thinking…' if stage_heard else "Thinking…", "live")

            # Tail live log.jsonl turns
            entries = self.log_tail.poll()
            for raw in entries:
                fu_recent = (now - self._last_followup_seen) <= 3.0
                turn = normalize_entry(raw, followup_seen_recently=fu_recent)
                effs = self.engine.feed(turn)
                if effs:
                    self._apply_effects(effs)

            # Clear stale "thinking…" if stage cleared with no entry
            if self._prev_stage and not stage and not entries and not rec and not awake:
                if "thinking" in (self._trace_lbl.get_label() or "").lower():
                    self._set_trace("")
            self._prev_stage = stage

            # Quiet 20 s visual-only tip tick
            user_busy = rec or awake or bool(stage) or other_speaking or self.guide.speaking
            tick_effs = self.engine.tick(now, user_busy=user_busy)
            if tick_effs:
                self._apply_effects(tick_effs)

            # Heartbeat IPC state every 2 s
            if (now - self._last_heartbeat_at) >= 2.0:
                self._last_heartbeat_at = now
                self._write_ipc_state()

            # Poll voice health every 3 s while voice is down
            if self._voice_was_down and (now - self._last_health_poll_at) >= 3.0:
                self._last_health_poll_at = now
                self._refresh_readiness_async()

            return True

        def _poll_commands(self) -> bool:
            for item in self.cmd_tail.poll():
                cmd = str(item.get("command") or "").strip().lower()
                tgt = str(item.get("target") or "").strip()
                src = str(item.get("source") or "voice").strip().lower()
                if cmd == "open":
                    self.present()
                if cmd in ("next", "back", "goto", "finish", "close"):
                    self._autosave()
                effs = self.engine.command(cmd, tgt, source=src)
                if effs:
                    self._apply_effects(effs)
            return False

        def _write_ipc_state(self) -> None:
            try:
                self.ipc.write_state(self.engine.state_snapshot())
            except OSError:
                pass

        # -- Saving --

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
                "music_player": self._selected_music_player(),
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
                self.fogg.mark_onboarding_completed({"mode": "gui", "setup": self.engine.summary()})

        def _autosave(self) -> None:
            try:
                self._save_current_form(mark_done=False)
                self._show_saved("Saved ✓")
            except Exception:
                pass

        def _save_and_close(self) -> None:
            try:
                self._save_current_form(mark_done=True)
            except Exception:
                pass
            self.close()

        def _on_open_settings(self, _btn) -> None:
            self._autosave()
            run_bg([FOGG_BIN, "settings"])

        def _on_close_request(self, _win) -> bool:
            if self._pending_say_id:
                GLib.source_remove(self._pending_say_id)
                self._pending_say_id = 0
            if self._poll_id:
                GLib.source_remove(self._poll_id)
                self._poll_id = 0
            self.guide.shutdown()
            self.ipc.clear_state()
            return False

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
