#!/usr/bin/env python3
"""Interactive Try-It-Now Tutorial for Fogg (GTK 4 + Libadwaita, Omarchy-themed).

Provisioning happens in `fogg init` (one-step terminal setup), so this window is a
focused, zero-clutter interactive guide showing how to actually use Fogg — with live
checkoffs as you talk, latch, dictate into the embedded scratch box, mute, and customize.
If prerequisites are missing (e.g. opened before `fogg init`), an honest top banner
offers a single button to launch `fogg init` in Omarchy's floating terminal.
"""

from __future__ import annotations

import html
import json
import os
import re
import shlex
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
    TUTORIAL_STEPS,
    LogTail,
    TutorialTracker,
    WizardIPC,
    normalize_entry,
)

SETUP_DEFAULT_SIZE = (540, 620)
SETUP_MIN_SIZE = (360, 420)

HYPR_BINDINGS_PATH = os.path.expanduser("~/.config/hypr/bindings.conf")
HYPR_BINDINGS_LUA_PATH = os.path.expanduser("~/.config/hypr/bindings.lua")
HYPR_FOGG_LUA_PATH = os.path.expanduser("~/.config/hypr/fogg.lua")
HYPR_MAIN_LUA_PATH = os.path.expanduser("~/.config/hypr/hyprland.lua")
HYPR_FOGG_CONF_PATH = os.path.expanduser("~/.config/hypr/fogg.conf")
HYPR_MAIN_CONF_PATH = os.path.expanduser("~/.config/hypr/hyprland.conf")

FOGG_LUA_MARKER_START = "-- >>> fogg"
FOGG_LUA_MARKER_END = "-- <<< fogg"
FOGG_CONF_MARKER_START = "# >>> fogg"
FOGG_CONF_MARKER_END = "# <<< fogg"


FOGG_LUA_BIN_EXPR = (
    '(o.cmd_present and o.cmd_present("fogg")) and "fogg"'
    ' or (o.cmd_present and o.cmd_present("/usr/bin/fogg")) and "/usr/bin/fogg"'
    ' or (os.getenv("HOME") .. "/.local/bin/fogg")'
)


def _default_fogg_exec() -> str:
    env_bin = str(os.environ.get("FOGG_BIN") or "").strip()
    if env_bin:
        exp = os.path.expanduser(env_bin)
        if os.path.isfile(exp) and os.access(exp, os.X_OK):
            return exp
    if os.path.isfile("/usr/bin/fogg"):
        return "fogg"
    found = shutil.which("fogg")
    if found and os.path.dirname(found) in (
        "/usr/bin",
        "/usr/local/bin",
        "/run/current-system/sw/bin",
        os.path.expanduser("~/.nix-profile/bin"),
    ):
        return "fogg"
    return "~/.local/bin/fogg"


def hyprland_binding_snippet() -> str:
    """Recommended Hyprland keybindings: Right Alt for Fogg, Left Alt for plain dictation."""
    fogg_exec = _default_fogg_exec()
    return (
        f"{FOGG_CONF_MARKER_START}\n"
        "# Fogg voice layer (Right Alt = Fogg voice router, Left Alt = plain STT dictation)\n"
        f"bindi  = ALT, Alt_R, exec, {fogg_exec} down\n"
        f"bindri = ALT, Alt_R, exec, {fogg_exec} up\n"
        f"bindni = ALT, Alt_L, exec, {fogg_exec} dictate down\n"
        f"bindrni = ALT, Alt_L, exec, {fogg_exec} dictate up\n"
        f"{FOGG_CONF_MARKER_END}\n"
    )


def hyprland_standalone_lua_binding_snippet() -> str:
    """Recommended pure-Hyprland 0.57+ Lua keybinding snippet (no Omarchy `o.*` globals)."""
    env_bin = str(os.environ.get("FOGG_BIN") or "").strip()
    if env_bin and os.path.isfile(os.path.expanduser(env_bin)) and os.access(os.path.expanduser(env_bin), os.X_OK):
        bin_expr = json.dumps(os.path.expanduser(env_bin))
    else:
        bin_expr = (
            '(_fogg_exists("/usr/bin/fogg") and "/usr/bin/fogg")'
            ' or (_fogg_exists((os.getenv("HOME") or "") .. "/.local/bin/fogg")'
            ' and ((os.getenv("HOME") or "") .. "/.local/bin/fogg"))'
            ' or "fogg"'
        )
    return (
        f"{FOGG_LUA_MARKER_START}\n"
        "-- Fogg voice layer (Right Alt = Fogg, Left Alt = plain STT dictation)\n"
        'local function _fogg_exists(p) local f = io.open(p, "r"); if f then f:close(); return true end; return false end\n'
        f"local fogg_bin = {bin_expr}\n"
        'hl.bind("ALT + Alt_R", hl.dsp.exec_cmd(fogg_bin .. " down"), {\n'
        '  description = "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)",\n'
        "  ignore_mods = true,\n"
        "})\n"
        'hl.bind("ALT + Alt_R", hl.dsp.exec_cmd(fogg_bin .. " up"), {\n'
        '  description = "Fogg: Right Alt released",\n'
        "  release = true,\n"
        "  transparent = true,\n"
        "  ignore_mods = true,\n"
        "  non_consuming = true,\n"
        "})\n"
        'hl.bind("ALT + Alt_L", hl.dsp.exec_cmd(fogg_bin .. " dictate down"), {\n'
        '  description = "Fogg: Left Alt dictation (tap: latch, hold: push-to-talk)",\n'
        "  ignore_mods = true,\n"
        "  non_consuming = true,\n"
        "})\n"
        'hl.bind("ALT + Alt_L", hl.dsp.exec_cmd(fogg_bin .. " dictate up"), {\n'
        '  description = "Fogg: Left Alt released",\n'
        "  release = true,\n"
        "  transparent = true,\n"
        "  ignore_mods = true,\n"
        "  non_consuming = true,\n"
        "})\n"
        f"{FOGG_LUA_MARKER_END}\n"
    )


def hyprland_lua_binding_snippet() -> str:
    """Recommended Hyprland Lua keybinding snippet for Omarchy's bindings.lua.

    Matches `/usr/share/omarchy/default/hypr/bindings/dictation.lua`: on AltGr
    (non-US) keyboard layouts, enables `long_press` + `non_consuming` and binds
    both `ALT + Alt_R` and `ISO_Level3_Shift` so AltGr characters are never
    swallowed and Omarchy's built-in dictation bind never collides with Fogg.
    """
    return (
        f"{FOGG_LUA_MARKER_START}\n"
        "-- Fogg voice layer (Right Alt = Fogg, Left Alt = plain STT dictation)\n"
        f"local fogg_bin = {FOGG_LUA_BIN_EXPR}\n"
        "local fogg_hold = { ignore_mods = true }\n"
        'local fogg_talk_keys = { "ALT + Alt_R" }\n'
        'local _fogg_ok_kb, _fogg_kb = pcall(require, "default.hypr.keyboard")\n'
        "if _fogg_ok_kb and _fogg_kb and _fogg_kb.altgr and _fogg_kb.altgr() then\n"
        "  fogg_hold.long_press = true\n"
        "  fogg_hold.non_consuming = true\n"
        '  table.insert(fogg_talk_keys, "ISO_Level3_Shift")\n'
        "end\n"
        "for _, _fogg_key in ipairs(fogg_talk_keys) do\n"
        "  hl.unbind(_fogg_key)\n"
        '  o.bind_hold(_fogg_key, "Fogg: Right Alt talk key (tap: latch, hold: push-to-talk)",\n'
        '              fogg_bin .. " down", "Fogg: Right Alt released", fogg_bin .. " up", fogg_hold)\n'
        "end\n"
        'o.bind_hold("ALT + Alt_L", "Fogg: Left Alt dictation (tap: latch, hold: push-to-talk)",\n'
        '            fogg_bin .. " dictate down", "Fogg: Left Alt released", fogg_bin .. " dictate up", { ignore_mods = true, non_consuming = true })\n'
        f"{FOGG_LUA_MARKER_END}\n"
    )


def diagnose_hyprland_dictation_conflicts(binds: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Detect collisions on Right Alt / ISO_Level3_Shift between Fogg and Omarchy dictation."""
    if binds is None:
        binds = read_hyprland_binds()
    issues: list[dict[str, Any]] = []
    fogg_keys: set[str] = set()
    omarchy_dict_keys: set[str] = set()
    for b in binds or ():
        if not isinstance(b, dict) or b.get("release"):
            continue
        key = str(b.get("key") or "").strip().lower()
        if key not in ("alt_r", "iso_level3_shift"):
            continue
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        if "fogg" in arg or "fogg" in desc:
            fogg_keys.add(key)
        elif "omarchy-dictation" in arg or "superwhisper" in arg or "start dictation" in desc:
            omarchy_dict_keys.add(key)
    overlap = sorted(fogg_keys & omarchy_dict_keys)
    for k in overlap:
        issues.append({
            "kind": "dictation_collision",
            "key": k,
            "message": f"Right Alt ({k}) is bound by both Fogg and Omarchy dictation; reinstall Fogg keybindings to unbind both Alt_R and ISO_Level3_Shift.",
        })
    if "alt_r" in fogg_keys and "iso_level3_shift" in omarchy_dict_keys and "iso_level3_shift" not in fogg_keys:
        issues.append({
            "kind": "altgr_split_collision",
            "key": "iso_level3_shift",
            "message": "AltGr (ISO_Level3_Shift) is still bound to Omarchy dictation while Fogg only bound Alt_R; reinstall Fogg keybindings for AltGr layouts.",
        })
    return issues


def repair_broken_hyprland_binding(
    broken_entries: list[dict[str, Any]],
    *,
    reload_hypr: bool = True,
) -> dict[str, Any]:
    """Repair Hyprland Fogg bindings pointing to a missing executable (e.g. stale /usr/bin/fogg)."""
    by_file: dict[str, list[dict[str, Any]]] = {}
    for item in broken_entries or ():
        fp = str(item.get("file") or "").strip()
        if fp and os.path.isfile(fp):
            by_file.setdefault(fp, []).append(item)

    repaired_files: list[str] = []
    home = os.path.expanduser("~")
    conf_exec = _default_fogg_exec()
    inline_lua_exec = "fogg" if shutil.which("fogg") else (
        "/usr/bin/fogg" if os.path.isfile("/usr/bin/fogg") else os.path.join(home, ".local", "bin", "fogg")
    )

    for fp, items in by_file.items():
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as fh:
                orig = fh.read()
        except OSError:
            continue
        updated = orig
        dialect = str(items[0].get("dialect") or ("lua" if fp.endswith(".lua") else "conf"))

        if any(it.get("in_fenced_block") for it in items):
            m_start = FOGG_LUA_MARKER_START if dialect == "lua" else FOGG_CONF_MARKER_START
            m_end = FOGG_LUA_MARKER_END if dialect == "lua" else FOGG_CONF_MARKER_END
            if dialect == "lua":
                standalone_lua = os.path.basename(fp) in ("fogg.lua", "hyprland.lua")
                snippet = (hyprland_standalone_lua_binding_snippet() if standalone_lua else hyprland_lua_binding_snippet()).rstrip("\n")
            else:
                snippet = hyprland_binding_snippet().rstrip("\n")
            pat = re.compile(re.escape(m_start) + r".*?" + re.escape(m_end), re.DOTALL)
            updated, _ = pat.subn(lambda _m: snippet, updated)

        for it in items:
            if it.get("in_fenced_block"):
                continue
            target = str(it.get("target") or "").strip()
            var_name = str(it.get("var") or "").strip()
            lineno = int(it.get("line") or 0)
            if dialect == "lua" and var_name and lineno > 0:
                lines = updated.splitlines(keepends=True)
                if 1 <= lineno <= len(lines):
                    ln = lines[lineno - 1]
                    m_assign = re.match(
                        r"^(\s*(?:local\s+)?" + re.escape(var_name) + r"\s*=\s*)(.*?)(\s*(?:--.*)?)\r?\n?$",
                        ln,
                    )
                    if m_assign:
                        eol = "\n" if ln.endswith("\n") else ""
                        lines[lineno - 1] = f"{m_assign.group(1)}{FOGG_LUA_BIN_EXPR}{m_assign.group(3)}{eol}"
                        updated = "".join(lines)
                        continue
            if target:
                forms = [target]
                if target.startswith(home + "/"):
                    rel = target[len(home):]
                    forms.extend([f"~{rel}", f"$HOME{rel}", f"${{HOME}}{rel}"])
                repl = inline_lua_exec if dialect == "lua" else conf_exec
                for form in forms:
                    updated = re.sub(
                        re.escape(form) + r"(?=\s+(?:down|up|toggle|dictate)\b)",
                        lambda _m, r=repl: r,
                        updated,
                    )

        if updated != orig:
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write(updated)
            repaired_files.append(fp)

    reloaded = False
    reload_err = ""
    if repaired_files and reload_hypr and shutil.which("hyprctl"):
        try:
            r = subprocess.run(["hyprctl", "reload"], capture_output=True, text=True, timeout=4)
            if r.returncode == 0:
                reloaded = True
            else:
                err = (r.stderr or r.stdout or f"hyprctl reload exited {r.returncode}").strip().splitlines()
                reload_err = err[-1][:140] if err else "hyprctl reload failed"
        except Exception as e:
            reload_err = str(e)[:140]
    return {
        "repaired": bool(repaired_files),
        "paths": repaired_files,
        "reloaded": reloaded,
        "reload_error": reload_err,
    }


def _display_hypr_source_path(fogg_conf_path: str) -> str:
    abs_p = os.path.abspath(os.path.expanduser(fogg_conf_path))
    home = os.path.abspath(os.path.expanduser("~"))
    if abs_p == os.path.join(home, ".config", "hypr", "fogg.conf"):
        return "~/.config/hypr/fogg.conf"
    if abs_p.startswith(home + os.sep):
        return "~" + abs_p[len(home):]
    return abs_p


def _hypr_conf_sources_fogg(text: str, fogg_conf_path: str) -> bool:
    base = os.path.basename(fogg_conf_path)
    for raw in (text or "").splitlines():
        code = raw.split("#", 1)[0].strip()
        if not code:
            continue
        if re.match(r"^source\s*=\s*.*" + re.escape(base) + r"\s*$", code):
            return True
    return False


def _ensure_hyprland_source_line(hypr_conf_path: str, fogg_conf_path: str) -> dict[str, Any]:
    """Add a fenced `source = ...` line in hyprland.conf if it exists and is writable."""
    import errno
    main_conf = os.path.expanduser(hypr_conf_path)
    source_ref = _display_hypr_source_path(fogg_conf_path)
    hint = f"Add `source = {source_ref}` to {main_conf}"
    if not os.path.isfile(main_conf):
        return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_conf, "source_hint": hint}
    try:
        with open(main_conf, "r", encoding="utf-8", errors="replace") as fh:
            orig = fh.read()
    except OSError:
        return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_conf, "source_hint": hint}
    if _hypr_conf_sources_fogg(orig, fogg_conf_path):
        return {"source_added": False, "source_present": True, "source_skipped": False, "source_path": main_conf, "source_hint": ""}
    if os.path.islink(main_conf) and os.path.realpath(main_conf).startswith("/nix/store/"):
        return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_conf, "source_hint": hint}
    prefix = "" if (not orig or orig.endswith("\n")) else "\n"
    sep = "\n" if orig.strip() else ""
    block = f"{FOGG_CONF_MARKER_START}\nsource = {source_ref}\n{FOGG_CONF_MARKER_END}\n"
    try:
        with open(main_conf, "a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{sep}{block}")
        return {"source_added": True, "source_present": True, "source_skipped": False, "source_path": main_conf, "source_hint": ""}
    except OSError as exc:
        if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
            return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_conf, "source_hint": hint}
        raise


def _hypr_lua_requires_fogg(text: str, fogg_lua_path: str) -> bool:
    stem = os.path.splitext(os.path.basename(fogg_lua_path))[0]
    base = os.path.basename(fogg_lua_path)
    for raw in (text or "").splitlines():
        code = raw.split("--", 1)[0].strip()
        if not code:
            continue
        if re.search(r"""\brequire\s*\(?\s*["']""" + re.escape(stem) + r"""["']\s*\)?""", code):
            return True
        if re.search(r"""\bdofile\s*\([^)]*""" + re.escape(base) + r"""["']""", code):
            return True
    return False


def _ensure_hyprland_lua_require_line(hypr_lua_path: str, fogg_lua_path: str) -> dict[str, Any]:
    """Add a fenced `require("fogg")` line in hyprland.lua if it exists and is writable."""
    import errno
    main_lua = os.path.expanduser(hypr_lua_path)
    stem = os.path.splitext(os.path.basename(fogg_lua_path))[0]
    hint = f'Add `require("{stem}")` to {main_lua}'
    if not os.path.isfile(main_lua):
        return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_lua, "source_hint": hint}
    try:
        with open(main_lua, "r", encoding="utf-8", errors="replace") as fh:
            orig = fh.read()
    except OSError:
        return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_lua, "source_hint": hint}
    if _hypr_lua_requires_fogg(orig, fogg_lua_path):
        return {"source_added": False, "source_present": True, "source_skipped": False, "source_path": main_lua, "source_hint": ""}
    if os.path.islink(main_lua) and os.path.realpath(main_lua).startswith("/nix/store/"):
        return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_lua, "source_hint": hint}
    prefix = "" if (not orig or orig.endswith("\n")) else "\n"
    sep = "\n" if orig.strip() else ""
    block = f'{FOGG_LUA_MARKER_START}\nrequire("{stem}")\n{FOGG_LUA_MARKER_END}\n'
    try:
        with open(main_lua, "a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{sep}{block}")
        return {"source_added": True, "source_present": True, "source_skipped": False, "source_path": main_lua, "source_hint": ""}
    except OSError as exc:
        if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
            return {"source_added": False, "source_present": False, "source_skipped": True, "source_path": main_lua, "source_hint": hint}
        raise


def remove_hyprland_binding(
    bindings_path: str | None = None,
    *,
    reload_hypr: bool = True,
    lua_path: str = HYPR_BINDINGS_LUA_PATH,
    fogg_conf_path: str | None = None,
    hypr_conf_path: str | None = None,
    fogg_lua_path: str | None = None,
    hypr_lua_path: str | None = None,
) -> dict[str, Any]:
    """Remove Fogg's fenced keybinding block from bindings.lua, fogg.lua/hyprland.lua, fogg.conf/hyprland.conf, or bindings.conf."""
    import errno
    targets: list[str]
    fogg_lua_resolved = os.path.expanduser(fogg_lua_path or HYPR_FOGG_LUA_PATH)
    main_lua_resolved = os.path.expanduser(hypr_lua_path or HYPR_MAIN_LUA_PATH)
    fogg_conf_resolved = os.path.expanduser(fogg_conf_path or HYPR_FOGG_CONF_PATH)
    main_conf_resolved = os.path.expanduser(hypr_conf_path or HYPR_MAIN_CONF_PATH)
    if bindings_path is not None:
        targets = [os.path.expanduser(bindings_path)]
    else:
        targets = [
            os.path.expanduser(lua_path),
            fogg_lua_resolved,
            main_lua_resolved,
            fogg_conf_resolved,
            main_conf_resolved,
            os.path.expanduser(HYPR_BINDINGS_PATH),
        ]

    removed_paths: list[str] = []
    seen_targets: set[str] = set()
    removable_dropins = {os.path.abspath(fogg_conf_resolved), os.path.abspath(fogg_lua_resolved)}
    for target in targets:
        norm = os.path.abspath(target)
        if norm in seen_targets or not os.path.isfile(target):
            continue
        seen_targets.add(norm)
        if os.path.islink(target) and os.path.realpath(target).startswith("/nix/store/"):
            continue
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as fh:
                orig = fh.read()
        except OSError:
            continue
        use_lua = target.endswith(".lua")
        m_start = FOGG_LUA_MARKER_START if use_lua else FOGG_CONF_MARKER_START
        m_end = FOGG_LUA_MARKER_END if use_lua else FOGG_CONF_MARKER_END
        pat = re.compile(r"\n?" + re.escape(m_start) + r".*?" + re.escape(m_end) + r"\n?", re.DOTALL)
        updated, count = pat.subn("\n", orig)
        if count <= 0:
            continue
        updated = updated.strip("\n") + ("\n" if updated.strip() else "")
        try:
            if norm in removable_dropins and not updated.strip():
                os.unlink(target)
            else:
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write(updated)
            removed_paths.append(target)
        except OSError as exc:
            if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
                continue
            raise

    reloaded = False
    if removed_paths and reload_hypr and shutil.which("hyprctl"):
        try:
            r = subprocess.run(["hyprctl", "reload"], capture_output=True, text=True, timeout=4)
            reloaded = r.returncode == 0
        except Exception:
            reloaded = False
    return {"removed": bool(removed_paths), "paths": removed_paths, "reloaded": reloaded}


def detect_hyprland_talk_key() -> tuple[str, ...] | None:
    """Inspect live Hyprland binds to discover the user's primary Fogg talk-key chord.

    Prefers Right Alt when bound, then the simplest (fewest-modifier / shortest) chord.
    """
    binds = read_hyprland_binds()
    if not binds:
        return None
    fogg_mod = load_fogg()
    candidates: list[tuple[str, ...]] = []
    for b in binds:
        if b.get("release"):
            continue
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        if "dictate" in arg or "dictat" in desc or "released" in desc:
            continue
        if any(w in desc for w in ("settings", "setup", "cancel", "mute")):
            continue
        if ("fogg" in arg and ("down" in arg or "toggle" in arg)) or ("fogg" in desc):
            parts = tuple(
                fogg_mod.decode_hypr_chord(
                    int(b.get("modmask") or 0),
                    b.get("key") or "",
                    int(b.get("keycode") or 0),
                )
            )
            if parts and parts not in candidates:
                candidates.append(parts)
    if not candidates:
        return None
    candidates.sort(key=lambda p: (0 if p == ("Right Alt",) else 1, len(p), len("+".join(p)), p))
    return candidates[0]


def detect_hyprland_dictate_key() -> tuple[str, ...] | None:
    """Inspect live Hyprland binds to discover the user's primary Fogg dictation key chord.

    Prefers Left Alt when bound, then the simplest (fewest-modifier / shortest) chord.
    """
    binds = read_hyprland_binds()
    if not binds:
        return None
    fogg_mod = load_fogg()
    candidates: list[tuple[str, ...]] = []
    for b in binds:
        if b.get("release"):
            continue
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        if "released" in desc:
            continue
        if ("fogg" in arg and "dictate" in arg) or ("fogg" in desc and "dictat" in desc):
            parts = tuple(
                fogg_mod.decode_hypr_chord(
                    int(b.get("modmask") or 0),
                    b.get("key") or "",
                    int(b.get("keycode") or 0),
                )
            )
            if parts and parts not in candidates:
                candidates.append(parts)
    if not candidates:
        return None
    candidates.sort(key=lambda p: (0 if p == ("Left Alt",) else 1, len(p), len("+".join(p)), p))
    return candidates[0]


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
    fogg_conf_path: str | None = None,
    fogg_lua_path: str | None = None,
) -> bool:
    """Return True if a Fogg talk-key binding is active in Hyprland or present in config."""
    if bindings_path is None:
        if detect_hyprland_talk_key() is not None:
            return True
        if os.path.isfile(lua_path) and _has_fogg_binding_in_file(lua_path):
            return True
        flua = os.path.expanduser(fogg_lua_path or HYPR_FOGG_LUA_PATH)
        if os.path.isfile(flua) and _has_fogg_binding_in_file(flua):
            return True
        fconf = os.path.expanduser(fogg_conf_path or HYPR_FOGG_CONF_PATH)
        if os.path.isfile(fconf) and _has_fogg_binding_in_file(fconf):
            return True
        return _has_fogg_binding_in_file(HYPR_BINDINGS_PATH)
    return _has_fogg_binding_in_file(os.path.expanduser(bindings_path))


def install_hyprland_binding(
    bindings_path: str | None = None,
    *,
    reload_hypr: bool = True,
    lua_path: str = HYPR_BINDINGS_LUA_PATH,
    fogg_conf_path: str | None = None,
    hypr_conf_path: str | None = None,
    fogg_lua_path: str | None = None,
    hypr_lua_path: str | None = None,
) -> dict[str, Any]:
    """Install Fogg keybindings into Omarchy's bindings.lua, standalone Hyprland 0.57+ fogg.lua, or legacy fogg.conf."""
    use_fogg_conf = False
    use_fogg_lua = False
    use_standalone_lua = False
    if bindings_path is None:
        omarchy_lua = os.path.expanduser(lua_path)
        main_lua = os.path.expanduser(hypr_lua_path or HYPR_MAIN_LUA_PATH)
        dropin_lua = os.path.expanduser(fogg_lua_path or HYPR_FOGG_LUA_PATH)
        if os.path.isfile(omarchy_lua):
            use_lua = True
            target = omarchy_lua
        elif os.path.isfile(main_lua) or os.path.isfile(dropin_lua):
            use_lua = True
            use_fogg_lua = True
            use_standalone_lua = True
            target = dropin_lua
        elif os.path.isfile(HYPR_BINDINGS_PATH) and _has_fogg_binding_in_file(HYPR_BINDINGS_PATH):
            use_lua = False
            target = os.path.expanduser(HYPR_BINDINGS_PATH)
        else:
            use_lua = False
            target = os.path.expanduser(fogg_conf_path or HYPR_FOGG_CONF_PATH)
            use_fogg_conf = True
    else:
        target = os.path.expanduser(bindings_path)
        use_lua = target.endswith(".lua")
        use_standalone_lua = use_lua and os.path.basename(target) in ("fogg.lua", "hyprland.lua")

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

    def _ensure_include() -> dict[str, Any]:
        if use_fogg_lua:
            return _ensure_hyprland_lua_require_line(hypr_lua_path or HYPR_MAIN_LUA_PATH, target)
        if use_fogg_conf:
            return _ensure_hyprland_source_line(hypr_conf_path or HYPR_MAIN_CONF_PATH, target)
        return {}

    already = ("fogg down" in existing) or ("fogg" in existing and '" down"' in existing)
    if already:
        src_info = _ensure_include()
        reloaded, reload_err = _reload()
        return {
            "installed": True,
            "already_present": True,
            "reloaded": reloaded,
            "reload_error": reload_err,
            "path": target,
            "dialect": "lua" if use_lua else "conf",
            **src_info,
        }

    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    sep = "\n" if existing.strip() else ""
    if use_standalone_lua:
        snippet = hyprland_standalone_lua_binding_snippet()
    elif use_lua:
        snippet = hyprland_lua_binding_snippet()
    else:
        snippet = hyprland_binding_snippet()
    with open(target, "a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{sep}{snippet}")

    src_info = _ensure_include()
    reloaded, reload_err = _reload()
    return {
        "installed": True,
        "already_present": False,
        "reloaded": reloaded,
        "reload_error": reload_err,
        "path": target,
        "dialect": "lua" if use_lua else "conf",
        **src_info,
    }


def summarize_readiness(info: dict, *, overlay_unit: str = "fogg-overlay.service") -> list[dict[str, Any]]:
    """Turn fogg.system_readiness() output into structured readiness rows with install/start actions."""
    stt_ready = bool(info.get("stt_ready"))
    eff_backend = str(info.get("stt_effective_backend") or info.get("stt_backend") or "").strip().lower()
    use_transducer = (
        eff_backend == "transducer"
        or (
            eff_backend == "auto"
            and not info.get("whisper_server")
            and ("transducer_installed" in info or "transducer_model_exists" in info)
        )
    )

    if use_transducer:
        t_installed = bool(info.get("transducer_installed"))
        t_model_ok = bool(info.get("transducer_model_exists"))
        t_name = str(info.get("transducer_model_name") or "Kroko Zipformer-EN INT8").strip()
        t_want_final = bool(info.get("transducer_want_final"))
        t_final_ok = bool(info.get("transducer_final_model_exists"))
        t_final_name = str(info.get("transducer_final_model_name") or "Parakeet-TDT-0.6B-v2 INT8").strip()
        if stt_ready:
            ready_lbl = f"{t_name} -> {t_final_name}" if (t_want_final and t_final_ok and t_final_name) else t_name
            stt_detail = f"Ready · {ready_lbl}" if ready_lbl else "Ready"
            stt_ok, stt_action, stt_argv = True, "", []
        elif not t_installed:
            stt_detail = (
                "Not installed · 2-pass streaming Transducer (Kroko + Parakeet-TDT)"
                if t_want_final
                else "Not installed · streaming Transducer (sherpa-onnx + Kroko ~68 MB)"
            )
            stt_ok, stt_action, stt_argv = False, "Install", [FOGG_BIN, "subtitles", "install"]
        elif not t_model_ok:
            stt_detail = f"Model missing · {t_name}"
            stt_ok, stt_action, stt_argv = False, "Download", [FOGG_BIN, "subtitles", "install"]
        elif t_want_final and not t_final_ok:
            stt_detail = f"Model missing · {t_final_name}"
            stt_ok, stt_action, stt_argv = False, "Download", [FOGG_BIN, "subtitles", "install"]
        else:
            stt_detail = f"Stopped · {t_name}" if t_name else "Stopped"
            stt_ok, stt_action, stt_argv = False, "Start", [FOGG_BIN, "subtitles", "start"]
    else:
        has_whisper = bool(info.get("whisper_server"))
        has_model = bool(info.get("whisper_model_exists"))
        model_name = str(info.get("whisper_model_name") or "").strip()
        rec_model = str(info.get("whisper_model_recommended") or "ggml-base.en.bin").strip()
        rec_mb = int(info.get("whisper_model_mb") or 141)

        if stt_ready:
            stt_detail = f"Ready · {model_name}" if model_name else "Ready"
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
    """Build normalized model config updates from form values."""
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
.fogg-scratch-entry {{ margin-top: 6px; }}

.fogg-setup-footer {{ background-color: {dark_bg}; border-top: 1px solid alpha({muted}, 0.42); padding: 10px 16px; }}
.fogg-trace {{ font-family: monospace; font-size: 11.5px; color: {dim}; }}
.fogg-trace.live {{ color: {accent}; }}
.fogg-trace.ok {{ color: {green}; }}
.fogg-trace.err {{ color: {red}; }}
"""


def _launch_init_terminal(fogg_bin: str) -> None:
    """Open `fogg init` inside a floating/native terminal."""
    quoted = shlex.quote(fogg_bin)
    if shutil.which("omarchy-launch-floating-terminal-with-presentation"):
        run_bg(["omarchy-launch-floating-terminal-with-presentation", f"{quoted} init"])
    elif shutil.which("xdg-terminal-exec"):
        run_bg(["xdg-terminal-exec", "--app-id=org.omarchy.terminal", "--title=Fogg Setup", "-e", fogg_bin, "init"])
    else:
        for term, flag in (("foot", "-e"), ("ghostty", "-e"), ("kitty", "--"), ("alacritty", "-e"), ("wezterm", "start")):
            if shutil.which(term):
                if term == "wezterm":
                    run_bg([term, "start", "--", fogg_bin, "init"])
                else:
                    run_bg([term, flag, fogg_bin, "init"])
                return
        run_bg(["foot", "-e", fogg_bin, "init"])


# --------------------------------------------------------------- GTK 4 App --


def run_app(argv: list[str]) -> int:
    # If an existing Tutorial window is already alive, raise it instead of opening a second one.
    fogg_mod = load_fogg()
    ipc_probe = WizardIPC(fogg_mod.RUN)
    if ipc_probe.is_alive():
        ipc_probe.append_command("open", "", source="cli")
        return 0

    import gi
    for ns, ver in (("GLib", "2.0"), ("Gio", "2.0"), ("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1")):
        gi.require_version(ns, ver)
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    class FoggTutorialWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app, title="How to use Fogg")
            self.fogg = fogg_mod
            self.cfg = self.fogg.load_config()
            self._css_provider = Gtk.CssProvider()
            self._floated_once = False
            self._saved_fade_id = 0
            self._cfg_reload_id = 0
            self._last_heartbeat_at = 0.0
            self._last_voice_prog_at = 0.0
            self._last_followup_seen = 0.0
            self._prev_stage = ""
            self._last_voice_enabled = bool(self.fogg.voice_enabled(self.cfg))
            self._config_monitor = None
            self._theme_monitor = None
            self._cmd_monitor = None

            self.tracker = TutorialTracker()
            detected_talk = detect_hyprland_talk_key()
            if detected_talk:
                self.tracker.set_talk_key(detected_talk)
                self.tracker.binding_ok = True
            else:
                self.tracker.binding_ok = check_hyprland_binding()

            detected_dict = detect_hyprland_dictate_key()
            if detected_dict:
                self.tracker.set_dictate_key(detected_dict)
                self.tracker.dictate_binding_ok = True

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
            self._refresh_status_async()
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
                now_voice = bool(self.fogg.voice_enabled(self.cfg))
                if now_voice != self._last_voice_enabled:
                    self._last_voice_enabled = now_voice
                    self.tracker.mark_mute_toggled(not now_voice)
                    self._sync_tutorial_rows()
                    self._set_trace("✓ Voice muted" if not now_voice else "✓ Voice unmuted", "ok")
                self._refresh_status_async()
            except Exception:
                pass
            return False

        # -- UI construction --

        def _build_ui(self) -> None:
            toolbar = Adw.ToolbarView()

            header = Adw.HeaderBar()
            sub = "Dev sandbox" if getattr(self.fogg, "IS_DEV_SANDBOX", False) else "Interactive quickstart"
            header.set_title_widget(Adw.WindowTitle(title="How to use Fogg", subtitle=sub))

            self._progress_lbl = Gtk.Label(label="", valign=Gtk.Align.CENTER)
            self._progress_lbl.add_css_class("fogg-value-pill")
            header.pack_end(self._progress_lbl)

            self._saved_lbl = Gtk.Label(label="", opacity=0.0)
            self._saved_lbl.add_css_class("fogg-saved-badge")
            header.pack_end(self._saved_lbl)
            toolbar.add_top_bar(header)

            page = Adw.PreferencesPage()

            # 1. Conditional honest status banner (completely hidden when everything is ready!)
            self._banner_group = Adw.PreferencesGroup(visible=False)
            self._banner_row = Adw.ActionRow(title="", subtitle="")
            self._banner_glyph = self._make_glyph("!", "warn")
            self._banner_row.add_prefix(self._banner_glyph)
            self._banner_btn = Gtk.Button(label="Finish setup", valign=Gtk.Align.CENTER)
            self._banner_btn.add_css_class("suggested-action")
            self._banner_btn.connect("clicked", self._on_banner_action)
            self._banner_row.add_suffix(self._banner_btn)
            self._banner_action_kind = "init"
            self._banner_group.add(self._banner_row)
            page.add(self._banner_group)

            # 2. Live background Kokoro voice install progress bar (shown only while Kokoro downloads)
            self._voice_bg_group = Adw.PreferencesGroup(visible=False)
            vb_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=6,
                margin_top=10,
                margin_bottom=10,
                margin_start=12,
                margin_end=12,
            )
            vb_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self._voice_bg_title = Gtk.Label(
                label="Installing local Kokoro voice…", xalign=0, hexpand=True, ellipsize=3,
            )
            self._voice_bg_title.add_css_class("heading")
            self._voice_bg_pct = Gtk.Label(label="0%", valign=Gtk.Align.CENTER)
            self._voice_bg_pct.add_css_class("fogg-value-pill")
            vb_top.append(self._voice_bg_title)
            vb_top.append(self._voice_bg_pct)
            vb_box.append(vb_top)

            self._voice_bg_bar = Gtk.ProgressBar(fraction=0.04, hexpand=True)
            vb_box.append(self._voice_bg_bar)

            self._voice_bg_sub = Gtk.Label(
                label="Live captions already work — spoken replies turn on automatically.",
                xalign=0, ellipsize=3,
            )
            self._voice_bg_sub.add_css_class("dim-label")
            self._voice_bg_sub.add_css_class("caption")
            vb_box.append(self._voice_bg_sub)

            self._voice_bg_row = Adw.PreferencesRow(child=vb_box, activatable=False)
            self._voice_bg_group.add(self._voice_bg_row)
            page.add(self._voice_bg_group)

            # 3. Controls at a glance (highlights live when you hold Right Alt / Left Alt)
            page.add(self._build_keys_group())

            # 4. Interactive Try-It-Now checklist (checks off live as you use Fogg!)
            page.add(self._build_tutorial_group())

            toolbar.set_content(page)
            toolbar.add_bottom_bar(self._build_footer())
            self.set_content(toolbar)

            self._sync_keys_strip()
            self._sync_tutorial_rows()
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

        def _build_keys_group(self) -> Adw.PreferencesGroup:
            group = Adw.PreferencesGroup(title="Controls")

            self._talk_row = Adw.ActionRow(
                title="Fogg voice assistant",
                subtitle="Hold to talk · Tap to latch hands-free · 2× tap to mute voice",
            )
            self._talk_keycap = Gtk.Label(label=self.tracker.talk_key_label, valign=Gtk.Align.CENTER)
            self._talk_keycap.add_css_class("fogg-keycap")
            self._talk_row.add_suffix(self._talk_keycap)
            group.add(self._talk_row)

            self._dict_row = Adw.ActionRow(
                title="Plain dictation",
                subtitle="Hold or tap to type straight at your cursor (0 AI, private)",
            )
            self._dict_keycap = Gtk.Label(label=self.tracker.dictate_key_label, valign=Gtk.Align.CENTER)
            self._dict_keycap.add_css_class("fogg-keycap")
            self._dict_row.add_suffix(self._dict_keycap)
            group.add(self._dict_row)

            return group

        def _sync_keys_strip(self) -> None:
            self._talk_keycap.set_label(self.tracker.talk_key_label)
            self._dict_keycap.set_label(self.tracker.dictate_key_label)

        def _build_tutorial_group(self) -> Adw.PreferencesGroup:
            self._tut_group = Adw.PreferencesGroup(
                title="Try it now",
                description="Each step checks off automatically as you try it.",
            )
            self._step_widgets: dict[str, dict[str, Any]] = {}
            self._scratch_entry: Gtk.Entry | None = None

            for step in TUTORIAL_STEPS:
                if step.id == "dictate":
                    box = Gtk.Box(
                        orientation=Gtk.Orientation.VERTICAL,
                        spacing=6,
                        margin_top=10,
                        margin_bottom=10,
                        margin_start=12,
                        margin_end=12,
                    )
                    top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                    glyph = self._make_glyph("◌", "pending")
                    top.append(glyph)

                    meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
                    title_lbl = Gtk.Label(label=step.title, xalign=0)
                    title_lbl.add_css_class("heading")
                    sub_lbl = Gtk.Label(label=self.tracker.hint_for(step.id), xalign=0, wrap=True)
                    sub_lbl.add_css_class("dim-label")
                    sub_lbl.add_css_class("caption")
                    meta.append(title_lbl)
                    meta.append(sub_lbl)
                    top.append(meta)

                    pill = Gtk.Label(label=self.tracker.badge_for(step.id), valign=Gtk.Align.CENTER)
                    pill.add_css_class("fogg-value-pill")
                    top.append(pill)
                    box.append(top)

                    entry = Gtk.Entry(placeholder_text=f"Click here, hold {self.tracker.dictate_key_label}, and speak…")
                    entry.add_css_class("fogg-scratch-entry")
                    entry.connect("changed", self._on_scratch_changed)
                    box.append(entry)
                    self._scratch_entry = entry

                    row = Adw.PreferencesRow(child=box, activatable=False)
                    self._tut_group.add(row)
                    self._step_widgets[step.id] = {
                        "kind": "custom",
                        "row": row,
                        "sub_lbl": sub_lbl,
                        "glyph": glyph,
                        "pill": pill,
                    }
                else:
                    row = Adw.ActionRow(
                        title=html.escape(step.title),
                        subtitle=html.escape(self.tracker.hint_for(step.id)),
                    )
                    glyph = self._make_glyph("◌", "pending")
                    row.add_prefix(glyph)

                    pill = Gtk.Label(label=self.tracker.badge_for(step.id), valign=Gtk.Align.CENTER)
                    pill.add_css_class("fogg-value-pill")
                    row.add_suffix(pill)

                    self._tut_group.add(row)
                    self._step_widgets[step.id] = {
                        "kind": "action",
                        "row": row,
                        "glyph": glyph,
                        "pill": pill,
                    }
            return self._tut_group

        def _on_scratch_changed(self, entry: Gtk.Entry) -> None:
            txt = (entry.get_text() or "").strip()
            if len(txt) >= 2 and "dictate" not in self.tracker.done:
                self.tracker.mark_dictated(f'Typed "{txt[:40]}"')
                self._sync_tutorial_rows()
                self._set_trace(f'✓ Dictated "{txt[:48]}"', "ok")

        def _sync_tutorial_rows(self) -> None:
            done_count = len(self.tracker.done)
            total = len(TUTORIAL_STEPS)
            if done_count >= total:
                self._progress_lbl.set_label(f"All {total} tried ✓")
                self._progress_lbl.add_css_class("fogg-pill-active")
            else:
                self._progress_lbl.set_label(f"{done_count} / {total} tried")
                self._progress_lbl.remove_css_class("fogg-pill-active")

            if self._scratch_entry is not None:
                self._scratch_entry.set_placeholder_text(
                    f"Click here, hold {self.tracker.dictate_key_label}, and speak…"
                )

            for step in TUTORIAL_STEPS:
                w = self._step_widgets[step.id]
                done_detail = self.tracker.done.get(step.id, "")
                if done_detail:
                    self._set_glyph(w["glyph"], "ok")
                    w["pill"].set_label("Done")
                    w["pill"].add_css_class("fogg-pill-active")
                    if w["kind"] == "action":
                        w["row"].set_subtitle(html.escape(done_detail))
                    else:
                        w["sub_lbl"].set_label(done_detail)
                else:
                    self._set_glyph(w["glyph"], "pending")
                    w["pill"].set_label(self.tracker.badge_for(step.id))
                    w["pill"].remove_css_class("fogg-pill-active")
                    hint = self.tracker.hint_for(step.id)
                    if w["kind"] == "action":
                        w["row"].set_subtitle(html.escape(hint))
                    else:
                        w["sub_lbl"].set_label(hint)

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

        # -- Fast readiness probe (controls the optional honest banner only) --

        def _refresh_status_async(self) -> None:
            def _worker() -> None:
                snap = self.fogg.status_snapshot(self.cfg)
                prov, _ = self.fogg.detect_ready_provider(self.cfg)
                detected_talk = detect_hyprland_talk_key()
                detected_dict = detect_hyprland_dictate_key()
                GLib.idle_add(self._apply_status, snap, bool(prov), detected_talk, detected_dict)

            threading.Thread(target=_worker, daemon=True).start()

        def _apply_status(
            self,
            snap: dict[str, Any],
            model_ready: bool,
            detected_talk: tuple[str, ...] | None,
            detected_dict: tuple[str, ...] | None,
        ) -> bool:
            if detected_talk:
                self.tracker.set_talk_key(detected_talk)
                self.tracker.binding_ok = True
            if detected_dict:
                self.tracker.set_dictate_key(detected_dict)
                self.tracker.dictate_binding_ok = True
            self.tracker.wake_active = bool(snap.get("wake_active"))
            self._sync_keys_strip()
            self._sync_tutorial_rows()

            setup_needed = bool(snap.get("setup_needed"))
            missing = list(snap.get("setup_missing") or [])
            if setup_needed:
                self._banner_action_kind = "init"
                self._banner_row.set_title("Finish 1-step setup")
                self._banner_row.set_subtitle(
                    html.escape(f"Missing: {', '.join(missing)}" if missing else "Speech recognition or talk key not configured yet")
                )
                self._banner_btn.set_label("Run fogg init")
                self._banner_group.set_visible(True)
            elif not model_ready:
                self._banner_action_kind = "model"
                self._banner_row.set_title("Connect an AI model")
                self._banner_row.set_subtitle(
                    html.escape(f"{self.tracker.dictate_key_label} dictation works now — connect Claude, an API key, or Ollama for {self.tracker.talk_key_label}")
                )
                self._banner_btn.set_label("Connect…")
                self._banner_group.set_visible(True)
            else:
                self._banner_group.set_visible(False)

            self._sync_voice_install_progress(snap)
            self._write_ipc_state()
            return False

        def _sync_voice_install_progress(self, snap: dict[str, Any] | None = None) -> None:
            if isinstance(snap, dict) and "voice_installing" in snap:
                active = bool(snap.get("voice_installing"))
                pct = int(snap.get("voice_install_percent") or 0)
                label = str(snap.get("voice_install_label") or "")
                detail = str(snap.get("voice_install_detail") or "")
            else:
                vp = self.fogg.read_voice_install_progress()
                active = bool(vp.get("active"))
                pct = int(vp.get("percent") or 0)
                label = str(vp.get("label") or "")
                detail = str(vp.get("detail") or "")
            self._voice_bg_group.set_visible(active)
            if not active:
                return
            pct = max(2, min(99, pct))
            self._voice_bg_title.set_label(label or "Installing local Kokoro voice…")
            self._voice_bg_pct.set_label(f"{pct}%")
            self._voice_bg_bar.set_fraction(pct / 100.0)
            self._voice_bg_sub.set_label(
                detail or "Live captions already work — spoken replies turn on automatically."
            )

        def _on_banner_action(self, _btn) -> None:
            if self._banner_action_kind == "init":
                _launch_init_terminal(FOGG_BIN)
                self._set_trace("Opened Fogg setup terminal…", "live")
            else:
                run_bg([FOGG_BIN, "settings", "--page", "model"])

        # -- Trace & badges --

        def _set_trace(self, text: str, kind: str = "idle") -> None:
            self._trace_lbl.set_label(text)
            for cls in ("live", "ok", "err"):
                self._trace_lbl.remove_css_class(cls)
            if kind in ("live", "ok", "err"):
                self._trace_lbl.add_css_class(kind)

        def _set_idle_trace(self) -> None:
            self._set_trace(
                f'Click the Fogg icon in your bar anytime · Say "close tutorial" when done'
            )

        # -- 140 ms runtime poll --

        def _on_runtime_poll(self) -> bool:
            now = time.monotonic()
            f = self.fogg

            self._poll_commands()

            rec = bool(f.read("recording"))
            rec_kind = f.read("rec_kind") or ""
            awake = bool(f.read("awake"))
            followup = os.path.exists(f.path("followup"))
            stage = f.read("stage") or ""
            stage_heard = f.read("stage_heard") or ""

            if followup:
                self._last_followup_seen = now

            if rec and rec_kind == "dictate":
                self._dict_keycap.add_css_class("held")
                self._talk_keycap.remove_css_class("held")
            elif rec:
                self._talk_keycap.add_css_class("held")
                self._dict_keycap.remove_css_class("held")
            else:
                self._talk_keycap.remove_css_class("held")
                self._dict_keycap.remove_css_class("held")

            if rec and rec_kind == "dictate":
                self._set_trace("Dictating…", "live")
            elif (rec or awake) and stage_heard:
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
                self._sync_tutorial_rows()
                if res.get("refresh_readiness"):
                    self._refresh_status_async()
                self._write_ipc_state()

            if self._prev_stage and not stage and not entries and not rec and not awake:
                if (self._trace_lbl.get_label() or "").startswith(("Listening", "Thinking", "Dictating")):
                    self._set_idle_trace()
            self._prev_stage = stage

            if (now - self._last_voice_prog_at) >= 0.45:
                self._last_voice_prog_at = now
                self._sync_voice_install_progress()

            if (now - self._last_heartbeat_at) >= 2.0:
                self._last_heartbeat_at = now
                self._write_ipc_state()

            return True

        def _poll_commands(self) -> bool:
            for item in self.cmd_tail.poll():
                cmd = str(item.get("command") or "").strip().lower()
                if cmd == "open":
                    self.present()
                elif cmd in ("fix", "install_key"):
                    _launch_init_terminal(FOGG_BIN)
                elif cmd == "recheck":
                    self._refresh_status_async()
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
                self.fogg.mark_onboarding_completed({"mode": "tutorial", "tutorial": self.tracker.summary()})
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

    class FoggTutorialApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(
                application_id="dev.fogg.Setup",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )
            self._win: FoggTutorialWindow | None = None

        def do_activate(self) -> None:
            if self._win is None:
                self._win = FoggTutorialWindow(self)
                self._win.connect("destroy", lambda _w: setattr(self, "_win", None))
            self._win.present()

    return FoggTutorialApp().run([argv[0]])


def main() -> int:
    return run_app(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
