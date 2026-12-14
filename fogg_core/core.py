import os
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
PROD_INSTALL_DIR = os.path.realpath(os.path.expanduser(os.environ.get("FOGG_PROD_DIR") or "/usr/lib/fogg"))


def _dev_sandbox_profile(cur, environ):
    """Derive a deterministic dev sandbox profile name.

    Primary checkouts use `fogg-dev`; linked git worktrees (where `.git` is a file)
    get a worktree-scoped `fogg-dev-<6char>` profile so parallel worktrees never
    collide on config, state, runtime sockets, ports, or systemd units.
    """
    import hashlib
    import re
    raw = str(environ.get("FOGG_DEV_PROFILE") or "").strip()
    if raw:
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw).strip("-")
        if clean:
            return clean if clean.startswith("fogg-dev") else f"fogg-dev-{clean}"
    if os.path.isfile(os.path.join(cur, ".git")):
        digest = hashlib.sha256(cur.encode("utf-8")).hexdigest()[:6]
        return f"fogg-dev-{digest}"
    return "fogg-dev"


def _sandbox_default_ports(is_dev, profile):
    """Return deterministic (voice_port, stt_port) disjoint from prod 8177/8179 in dev."""
    import hashlib
    if not is_dev:
        return 8177, 8179
    if profile == "fogg-dev":
        return 18177, 18179
    slot = int(hashlib.sha256(profile.encode("utf-8")).hexdigest()[:4], 16) % 2000
    return 18200 + slot * 2, 18201 + slot * 2


def resolve_runtime_paths(here=None, *, prod_dir=None, env=None):
    """Resolve runtime environment ('prod' | 'dev') and sandboxed paths.

    When Fogg is installed as a system package at `prod_dir` (/usr/lib/fogg),
    running from any other checkout (such as ~/Work/fogg or a git worktree)
    automatically isolates runtime/config/state/data dirs, ports, and systemd
    unit names into `fogg-dev` (or `fogg-dev-<hash>` for linked worktrees)
    unless FOGG_ENV=prod is explicitly set.
    """
    environ = os.environ if env is None else env
    cur = os.path.realpath(here or HERE)
    pdir = os.path.realpath(os.path.expanduser(prod_dir or environ.get("FOGG_PROD_DIR") or "/usr/lib/fogg"))
    override = str(environ.get("FOGG_ENV") or "").strip().lower()
    if override in ("dev", "development", "sandbox"):
        env_name, is_dev = "dev", True
    elif override in ("prod", "production", "live"):
        env_name, is_dev = "prod", False
    elif cur != pdir and os.path.isfile(os.path.join(pdir, "fogg")):
        env_name, is_dev = "dev", True
    else:
        env_name, is_dev = "prod", False

    is_worktree = os.path.isfile(os.path.join(cur, ".git"))
    profile = _dev_sandbox_profile(cur, environ) if is_dev else "fogg"
    unit_prefix = f"{profile}-"
    voice_port, stt_port = _sandbox_default_ports(is_dev, profile)
    runtime_base = environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    xdg_config = environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    xdg_state = environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    xdg_data = environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    run_dir = os.path.expanduser(environ.get("FOGG_RUNTIME_DIR") or os.path.join(runtime_base, profile))
    cfg_dir = os.path.expanduser(environ.get("FOGG_CONFIG_DIR") or os.path.join(xdg_config, profile))
    state_dir = os.path.expanduser(environ.get("FOGG_STATE_DIR") or os.path.join(xdg_state, profile))
    data_dir = os.path.expanduser(environ.get("FOGG_DATA_DIR") or os.path.join(xdg_data, profile))
    return {
        "env": env_name,
        "is_dev": is_dev,
        "is_worktree": is_worktree,
        "profile": profile,
        "unit_prefix": unit_prefix,
        "prod_dir": pdir,
        "install_dir": cur,
        "runtime_base": runtime_base,
        "run_dir": run_dir,
        "config_dir": cfg_dir,
        "state_dir": state_dir,
        "data_dir": data_dir,
        "voice_port": voice_port,
        "stt_port": stt_port,
    }


_RUNTIME_PATHS = resolve_runtime_paths()
RUNTIME_ENV = _RUNTIME_PATHS["env"]
IS_DEV_SANDBOX = _RUNTIME_PATHS["is_dev"]
PROFILE = _RUNTIME_PATHS["profile"]
_UNIT_PREFIX = _RUNTIME_PATHS["unit_prefix"]
RUNTIME = _RUNTIME_PATHS["runtime_base"]
RUN = _RUNTIME_PATHS["run_dir"]
CONFIG_DIR = _RUNTIME_PATHS["config_dir"]
STATE_DIR = _RUNTIME_PATHS["state_dir"]
DATA_DIR = _RUNTIME_PATHS["data_dir"]
DEFAULT_VOICE_PORT = _RUNTIME_PATHS["voice_port"]
DEFAULT_STT_PORT = _RUNTIME_PATHS["stt_port"]
SOCK = os.path.join(RUN, "overlay.sock")
LOG = os.path.join(STATE_DIR, "log.jsonl")
UNIT = f"{_UNIT_PREFIX}overlay.service"
TRAY_UNIT = f"{_UNIT_PREFIX}tray.service"
WAKE_UNIT = f"{_UNIT_PREFIX}listen.service"
RATE = 16000
FRAME = 480             # samples: 30 ms
FRAME_S = FRAME / RATE
AEC_SOURCE = "fogg-echo-cancel-source"
HYPR_BINDINGS_LUA = os.path.expanduser("~/.config/hypr/bindings.lua")
HYPR_BINDINGS_CONF = os.path.expanduser("~/.config/hypr/bindings.conf")
HYPR_FOGG_LUA = os.path.expanduser("~/.config/hypr/fogg.lua")
HYPR_MAIN_LUA = os.path.expanduser("~/.config/hypr/hyprland.lua")
HYPR_FOGG_CONF = os.path.expanduser("~/.config/hypr/fogg.conf")
HYPR_MAIN_CONF = os.path.expanduser("~/.config/hypr/hyprland.conf")


def fogg_executable():
    """Return the preferred Fogg CLI entrypoint (honors FOGG_BIN wrapper on NixOS)."""
    env_bin = str(os.environ.get("FOGG_BIN") or "").strip()
    if env_bin and not IS_DEV_SANDBOX:
        expanded = os.path.expanduser(env_bin)
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
    return os.path.join(HERE, "fogg")


def _read_os_release(path="/etc/os-release"):
    info = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                ln = raw.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                k, v = ln.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                info[k.strip()] = v.strip()
    except OSError:
        pass
    return info


def is_omarchy(os_release_path="/etc/os-release"):
    """True when running inside an Omarchy desktop environment."""
    import shutil
    env_distro = str(os.environ.get("FOGG_DISTRO") or "").strip().lower()
    if env_distro:
        return env_distro == "omarchy"
    if shutil.which("omarchy-shell") or shutil.which("omarchy"):
        return True
    if os.path.isdir("/usr/share/omarchy") or os.path.isdir(os.path.expanduser("~/.local/state/omarchy")):
        return True
    osr = _read_os_release(os_release_path)
    return str(osr.get("ID") or "").strip().lower() == "omarchy"


def detect_distro(os_release_path="/etc/os-release"):
    """Detect normalized Linux distro identifier (omarchy, nixos, cachyos, endeavouros, arch, ...)."""
    env_distro = str(os.environ.get("FOGG_DISTRO") or "").strip().lower()
    if env_distro:
        return env_distro
    osr = _read_os_release(os_release_path)
    did = str(osr.get("ID") or "").strip().lower()
    if did == "nixos" or (os_release_path == "/etc/os-release" and os.path.exists("/etc/NIXOS")):
        return "nixos"
    if is_omarchy(os_release_path):
        return "omarchy"
    if did in ("cachyos", "endeavouros", "arch"):
        return did
    if did:
        return did
    id_like = str(osr.get("ID_LIKE") or "").lower().split()
    if "arch" in id_like:
        return "arch"
    return "linux"


def is_nixos(os_release_path="/etc/os-release"):
    """True when running on NixOS."""
    return detect_distro(os_release_path) == "nixos"


def pkg_install_hint(pkg, *, aur=False, nix_attr=None):
    """Return a distro-aware package installation hint string."""
    import shutil
    distro = detect_distro()
    if distro == "omarchy" and shutil.which("omarchy-pkg-add"):
        return f"omarchy-pkg-add {pkg}"
    if distro == "nixos":
        attr = nix_attr or pkg
        return f"add {attr} to your NixOS / Home Manager packages (or run: nix profile install nixpkgs#{attr})"
    if aur:
        if shutil.which("paru"):
            return f"paru -S {pkg}"
        if shutil.which("yay"):
            return f"yay -S {pkg}"
        return f"install {pkg} from the AUR (e.g. paru -S {pkg} or yay -S {pkg})"
    if shutil.which("pacman"):
        return f"sudo pacman -S {pkg}"
    return f"install {pkg}"


def find_quickshell_bin():
    """Locate the Quickshell executable (`FOGG_QUICKSHELL_BIN`, `qs`, or `quickshell`)."""
    import shutil
    env_qs = str(os.environ.get("FOGG_QUICKSHELL_BIN") or "").strip()
    if env_qs:
        expanded = os.path.expanduser(env_qs)
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
        if shutil.which(env_qs):
            return env_qs
    if shutil.which("qs"):
        return "qs"
    if shutil.which("quickshell"):
        return "quickshell"
    return None


class Problem(Exception):
    """Something went wrong that the user should be told in a few words."""


class TalkedOn(Exception):
    """The user went on speaking, or pressed the key again, before anything
    was done with what they had said so far: it no longer stands by itself."""


class BackgroundedTask(Exception):
    """A foreground harness task was moved cleanly to the background because
    the user started speaking about something else."""
    def __init__(self, task_id="", label=""):
        super().__init__(label or task_id or "backgrounded")
        self.task_id = str(task_id or "")
        self.label = str(label or "")


# ----------------------------------------------------------------- config --

def config_path():
    if os.environ.get("FOGG_CONFIG"):
        return os.environ["FOGG_CONFIG"]
    own = os.path.join(CONFIG_DIR, "config.toml")
    return own if os.path.exists(own) else os.path.join(HERE, "config.toml")


def user_config_path(create=True):
    """Writable user config path (~/.config/fogg/config.toml unless FOGG_CONFIG is set).
    Never modifies the shipped repository config.toml by accident."""
    if os.environ.get("FOGG_CONFIG"):
        return os.environ["FOGG_CONFIG"]
    own = os.path.join(CONFIG_DIR, "config.toml")
    if create and not os.path.exists(own):
        import tempfile
        os.makedirs(CONFIG_DIR, exist_ok=True)
        src = os.path.join(HERE, "config.toml")
        seed_text = ""
        if os.path.exists(src):
            with open(src, "r", encoding="utf-8") as sf:
                seed_text = sf.read()
        fd, tmp_fp = tempfile.mkstemp(prefix=".config-init-", suffix=".toml.tmp", dir=CONFIG_DIR)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(seed_text)
            os.chmod(tmp_fp, 0o600)
            os.replace(tmp_fp, own)
        except Exception:
            try:
                os.unlink(tmp_fp)
            except OSError:
                pass
            raise
        # Never let a stale runtime mute toggle silently shadow a freshly created config.toml.
        try:
            os.unlink(os.path.join(STATE_DIR, "voice"))
        except OSError:
            pass
    return own


# Known numeric bounds & type coercions for user-tunable settings:
#   (section, key) -> (kind, min_val, max_val, round_digits)
SETTING_RULES = {
    **{k: ("bool", None, None, None) for k in (
        ("voice", "enabled"), ("voice", "trim_silence"),
        ("subtitles", "enabled"), ("subtitles", "gpu"),
        ("model", "send_folder_names"), ("model.openai", "prewarm"), ("model.local", "prewarm"), ("sounds", "enabled"), ("sounds", "dictation"),
        ("audio", "pause_other"), ("audio", "resume"), ("audio", "verify_playback"),
        ("audio", "followup_pause"),
        ("speech", "stream"), ("speech", "stream_replies"), ("speech", "stream_clauses"),
        ("speech", "fast_path"), ("speech", "talkback"),
        ("vocabulary", "enabled"), ("vocabulary", "include_apps"), ("vocabulary", "include_repo"),
        ("safety", "confirm_destructive"),
        ("overlay", "show_heard"), ("overlay", "keep_caption"), ("overlay", "software"),
        ("wake", "enabled"), ("wake", "gpu"),
        ("harness", "enabled"), ("harness", "confirm_destructive"), ("harness", "allow_bypass_permissions"),
        ("vision", "enabled"), ("vision", "include_cursor"),
        ("hud", "enabled"),
        ("dictation", "enabled"), ("dictation", "live_type"), ("dictation", "clean"),
    )},
    **{k: ("list_str", None, None, None) for k in (
        ("audio", "ignore"), ("vocabulary", "words"), ("vocabulary", "repo_paths"), ("keys", "double_tap"),
        ("safety", "confirm_routes"), ("safety", "confirm_actions"), ("safety", "extra_patterns"),
        ("overlay", "colors"), ("wake", "words"),
    )},
    ("vocabulary", "replacements"): ("dict_str", None, None, None),
    ("vocabulary", "repo_max_words"): ("int", 0, 128, None),
    ("vocabulary", "repo_ttl_s"): ("int", 5, 3600, None),
    ("wake", "barge_in"): ("barge_in", None, None, None),
    ("wake", "barge_x"): ("float", 1.0, 10.0, 2),
    ("voice", "backend"): ("voice_backend", None, None, None),
    ("voice", "speed"): ("float", 0.5, 2.5, 2),
    ("voice", "volume"): ("float", 0.0, 1.0, 2),
    ("voice", "max_pause_ms"): ("int", 0, 1000, None),
    ("voice", "timeout_s"): ("int", 1, 300, None),
    ("voice", "idle_unload_s"): ("int", 0, 86400, None),
    ("subtitles", "backend"): ("subtitles_backend", None, None, None),
    ("subtitles", "transducer_chunk_ms"): ("int", 60, 400, None),
    ("subtitles", "hotwords_score"): ("float", 0.5, 6.0, 2),
    ("subtitles", "interval_ms"): ("int", 50, 2000, None),
    ("subtitles", "min_audio_ms"): ("int", 120, 3000, None),
    ("subtitles", "vad_threshold"): ("float", 0.0, 1.0, 2),
    ("subtitles", "max_chars"): ("int", 60, 1000, None),
    ("subtitles", "timeout_s"): ("float", 0.5, 60.0, 1),
    ("subtitles", "idle_unload_s"): ("int", 0, 86400, None),
    ("model", "timeout_s"): ("int", 1, 300, None),
    ("model", "fallback"): ("model_fallback", None, None, None),
    ("model.anthropic", "temperature"): ("float", 0.0, 1.0, 2),
    ("model.anthropic", "max_tokens"): ("int", 16, 32768, None),
    ("model.gemini", "temperature"): ("float", 0.0, 2.0, 2),
    ("model.gemini", "max_tokens"): ("int", 16, 32768, None),
    ("model.gemini", "thinking_budget"): ("int", 0, 32768, None),
    ("model.openai", "temperature"): ("float", 0.0, 2.0, 2),
    ("model.openai", "max_tokens"): ("int", 16, 32768, None),
    ("model.openrouter", "temperature"): ("float", 0.0, 2.0, 2),
    ("model.openrouter", "max_tokens"): ("int", 16, 32768, None),
    ("model.local", "temperature"): ("float", 0.0, 2.0, 2),
    ("model.local", "max_tokens"): ("int", 16, 32768, None),
    ("sounds", "volume"): ("float", 0.0, 1.0, 2),
    ("audio", "music_player"): ("music_player", None, None, None),
    ("keys", "tap_ms"): ("int", 50, 2000, None),
    ("keys", "double_ms"): ("int", 100, 3000, None),
    ("keys", "latch_grace_s"): ("float", 0.2, 10.0, 2),
    ("keys", "latch_gather_s"): ("float", 0.0, 10.0, 2),
    ("keys", "active_press"): ("active_press", None, None, None),
    ("keys", "double_tap_action"): ("double_tap_action", None, None, None),
    ("speech", "timeout_s"): ("int", 5, 600, None),
    ("speech", "reply_window_s"): ("int", 1, 60, None),
    ("speech", "idle_unload_s"): ("int", 0, 86400, None),
    ("safety", "confirm_timeout_s"): ("int", 5, 180, None),
    ("typing", "delay_ms"): ("int", 0, 200, None),
    ("conversation", "memory_s"): ("int", 0, 86400, None),
    ("conversation", "turns"): ("int", 0, 50, None),
    ("overlay", "size"): ("int", 60, 500, None),
    ("overlay", "bottom"): ("int", 0, 600, None),
    ("overlay", "sensitivity"): ("float", 0.1, 5.0, 2),
    ("overlay", "done_ms"): ("int", 200, 30000, None),
    ("overlay", "answer_ms_per_char"): ("int", 0, 500, None),
    ("overlay", "theme"): ("overlay_theme", None, None, None),
    ("overlay", "style"): ("overlay_style", None, None, None),
    ("overlay", "dictation_style"): ("dictation_style", None, None, None),
    ("overlay", "tray_icon"): ("tray_icon", None, None, None),
    ("wake", "loudness"): ("float", 0.5, 10.0, 2),
    ("wake", "min_level"): ("float", 0.00005, 0.1, 5),
    ("wake", "check_s"): ("float", 0.3, 5.0, 2),
    ("wake", "vad_threshold"): ("float", 0.0, 1.0, 2),
    ("wake", "pause_s"): ("float", 0.1, 10.0, 2),
    ("wake", "unfinished_s"): ("float", 0.0, 15.0, 2),
    ("wake", "follow_s"): ("int", 1, 60, None),
    ("wake", "converse_s"): ("int", 0, 600, None),
    ("wake", "ask_s"): ("int", 0, 600, None),
    ("wake", "stay_s"): ("int", 5, 3600, None),
    ("wake", "max_check_s"): ("float", 1.0, 30.0, 2),
    ("harness", "permission_mode"): ("harness_permission_mode", None, None, None),
    ("harness", "timeout_s"): ("int", 5, 1800, None),
    ("harness", "session_ttl_s"): ("int", 0, 86400, None),
    ("harness", "max_steps"): ("int", 1, 50, None),
    ("harness", "on_interrupt"): ("harness_on_interrupt", None, None, None),
    ("harness", "max_concurrent"): ("int", 1, 5, None),
    ("t3", "connected"): ("bool", None, None, None),
    ("t3", "open_on_start"): ("bool", None, None, None),
    ("t3", "fallback_to_local"): ("bool", None, None, None),
    ("t3", "command"): ("list_str", None, None, None),
    ("vision", "timeout_s"): ("int", 5, 300, None),
    ("vision", "quality"): ("int", 1, 100, None),
    ("vision", "max_dim"): ("int", 0, 4096, None),
    ("clipboard", "enabled"): ("bool", None, None, None),
    ("clipboard", "max_chars"): ("int", 500, 200000, None),
    ("clipboard", "timeout_s"): ("int", 5, 300, None),
    ("web", "enabled"): ("bool", None, None, None),
    ("web", "timeout_s"): ("int", 5, 120, None),
    ("watch", "enabled"): ("bool", None, None, None),
    ("watch", "poll_s"): ("float", 0.25, 30.0, 2),
    ("watch", "max_hours"): ("float", 0.1, 72.0, 1),
    ("self_improve", "context_turns"): ("int", 0, 20, None),
    ("self_improve", "worktree"): ("bool", None, None, None),
    ("dictation", "output"): ("dictation_output", None, None, None),
    ("dictation", "trailing"): ("dictation_trailing", None, None, None),
    ("dictation", "max_seconds"): ("int", 10, 3600, None),
    ("dictation", "clean_mode"): ("dictation_clean_mode", None, None, None),
    ("dictation", "clean_profile"): ("dictation_clean_profile", None, None, None),
    ("dictation", "clean_provider"): ("dictation_clean_provider", None, None, None),
    ("dictation", "clean_timeout_s"): ("float", 1.0, 30.0, 1),
    ("memory", "enabled"): ("bool", None, None, None),
    ("memory", "working_slots"): ("int", 1, 10, None),
    ("memory", "working_ttl_s"): ("int", 0, 86400, None),
    ("memory", "session_max_turns"): ("int", 0, 100, None),
    ("memory", "max_learned_rules"): ("int", 1, 200, None),
    ("memory", "max_learned_chars"): ("int", 200, 20000, None),
    ("memory", "archive_max_entries"): ("int", 1, 10000, None),
    ("memory", "archive_retention_days"): ("int", 1, 3650, None),
    ("updates", "check"): ("bool", None, None, None),
}


def _parse_bool_value(value):
    if isinstance(value, (bool, int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off"):
        return False
    raise Problem(f"Invalid boolean value: {value!r}")


def _parse_overlay_theme(raw):
    """Normalize overlay.theme to 'omarchy', 'classic', or 'custom'."""
    s = str(raw if raw is not None else "omarchy").strip().lower()
    if s in ("omarchy", "auto", "theme", "system", "adaptive"):
        return "omarchy"
    if s in ("classic", "prism", "default", "rainbow", "original"):
        return "classic"
    if s in ("custom", "colors", "manual"):
        return "custom"
    raise Problem(f"Invalid overlay theme: {raw!r} (expected 'omarchy', 'classic', or 'custom').")


OVERLAY_STYLE_ORDER = ("cradle", "fog", "silk", "orb")
OVERLAY_STYLE_LABELS = {
    "cradle": "Nestled Cradle",
    "fog": "Fog Ribbon",
    "silk": "Silk Ribbon",
    "orb": "Original Orb",
}


def _parse_overlay_style(raw):
    """Normalize overlay.style to 'cradle', 'fog', 'silk', or 'orb'."""
    s = str(raw if raw is not None else "cradle").strip().lower()
    if s in ("cradle", "nestled-cradle", "nestled_cradle", "nestled cradle", "nestle-cradle", "nestle_cradle", "nestle cradle", "nestled", "nestle", "hybrid", "default"):
        return "cradle"
    if s in ("fog", "fogg", "fog-ribbon", "fog_ribbon", "fog ribbon", "fogg-ribbon", "fogg_ribbon", "fogg ribbon", "mist", "mist-ribbon", "mist_ribbon", "mist ribbon"):
        return "fog"
    if s in ("silk", "silk-ribbon", "silk_ribbon", "silk ribbon", "ribbon"):
        return "silk"
    if s in ("orb", "original", "original-orb", "original_orb", "original orb", "classic-orb", "classic_orb", "classic orb", "spark", "bead", "classic"):
        return "orb"
    raise Problem(f"Invalid overlay style: {raw!r} (expected 'cradle', 'fog', 'silk', or 'orb').")


_DICTATION_STYLE_SAME = ("", "same", "match", "inherit", "follow", "overlay", "agent", "auto", "none")


def _parse_dictation_style(raw):
    """Normalize overlay.dictation_style: '' (same as overlay.style) or 'cradle'/'fog'/'silk'/'orb'."""
    s = str(raw if raw is not None else "").strip().lower()
    if s in _DICTATION_STYLE_SAME:
        return ""
    return _parse_overlay_style(s)


def _overlay_style_route_spec():
    return {
        "name": "overlay_style",
        "description": "Switch Fogg's visual overlay design (Nestled Cradle, Fog Ribbon, Silk Ribbon, Original Orb). target='dictation' sets the dictation-only design (style='same' follows the main overlay); default target 'agent' sets the main/agent design.",
        "action": "overlay_style",
        "args": {
            "op": {"optional": True},
            "style": {"optional": True},
            "target": {"optional": True},
        },
    }


def overlay_style_run(cfg, *, op="set", style="", target="", dry=False):
    """Switch, cycle, or report Fogg's overlay visual design (main/agent or dictation)."""
    op_n = str(op or "set").strip().lower()
    dictation = str(target or "").strip().lower() in ("dictation", "dictate", "dictating", "transcription", "typing")
    raw_cur = get_setting(cfg, "overlay", "style", "cradle")
    try:
        main = _parse_overlay_style(raw_cur)
    except Problem:
        main = "cradle"
    try:
        dict_cur = _parse_dictation_style(get_setting(cfg, "overlay", "dictation_style", ""))
    except Problem:
        dict_cur = ""
    key = "dictation_style" if dictation else "style"
    cur = (dict_cur or main) if dictation else main
    what = "Dictation style" if dictation else "Overlay style"

    if op_n in ("list", "status"):
        names = ", ".join(OVERLAY_STYLE_LABELS[k] for k in OVERLAY_STYLE_ORDER)
        if dictation and not dict_cur:
            return _ans(f"Dictation style follows the overlay ({OVERLAY_STYLE_LABELS[main]}). Available: {names}.")
        return _ans(f"{what} is {OVERLAY_STYLE_LABELS[cur]}. Available: {names}.")

    if op_n in ("next", "cycle"):
        chosen = OVERLAY_STYLE_ORDER[(OVERLAY_STYLE_ORDER.index(cur) + 1) % len(OVERLAY_STYLE_ORDER)]
    elif op_n in ("prev", "previous"):
        chosen = OVERLAY_STYLE_ORDER[(OVERLAY_STYLE_ORDER.index(cur) - 1) % len(OVERLAY_STYLE_ORDER)]
    else:
        if not str(style or "").strip():
            raise Problem(f"Tell me which {what.lower()} to use: Nestled Cradle, Fog Ribbon, Silk Ribbon, or Original Orb.")
        chosen = _parse_dictation_style(style) if dictation else _parse_overlay_style(style)

    label = OVERLAY_STYLE_LABELS[chosen] if chosen else "Same as Overlay"
    prefix = "Dictation" if dictation else "Overlay"
    if dry:
        return {"label": f"Would switch {prefix.lower()} to {label}", "kind": "action", "silent": True}
    cfg_target = cfg.get("_path") if isinstance(cfg, dict) and cfg.get("_path") else None
    apply_setting("overlay", key, chosen, path=cfg_target)
    if isinstance(cfg, dict):
        cfg.setdefault("overlay", {})[key] = chosen
    return {"label": f"{prefix} · {label}", "kind": "action", "silent": True}


def _as_str_list(value, lower=False):
    raw = value.split(",") if isinstance(value, str) else (value or ())
    out = [str(x).strip() for x in raw if str(x).strip()]
    return [x.lower() for x in out] if lower else out


def normalize_setting(section, key, value):
    """Coerce and clamp a setting value according to SETTING_RULES."""
    rule = SETTING_RULES.get((section, key))
    if not rule:
        return value
    kind, lo, hi, digits = rule
    if kind == "bool":
        return _parse_bool_value(value)
    if kind in ("int", "float"):
        try:
            v = int(round(float(value))) if kind == "int" else float(value)
        except (TypeError, ValueError) as e:
            raise Problem(f"Invalid {'integer' if kind == 'int' else 'number'} for {section}.{key}: {value!r}") from e
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return round(v, digits) if (kind == "float" and digits is not None) else v
    if kind == "list_str":
        if isinstance(value, (str, list, tuple)):
            return _as_str_list(value)
        raise Problem(f"Invalid list for {section}.{key}: {value!r}")
    if kind == "dict_str":
        if isinstance(value, str):
            import json
            try:
                value = json.loads(value)
            except Exception as e:
                raise Problem(f"Invalid mapping for {section}.{key}: {value!r}") from e
        if isinstance(value, dict):
            return {str(k).strip(): str(v).strip() for k, v in value.items() if str(k).strip() and str(v).strip()}
        raise Problem(f"Invalid mapping for {section}.{key}: {value!r}")
    if kind == "barge_in":
        if isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        return "auto" if s == "auto" else _parse_bool_value(s)
    if kind == "music_player":
        return normalize_music_player(value, default="")
    if kind == "overlay_theme":
        return _parse_overlay_theme(value)
    if kind == "overlay_style":
        return _parse_overlay_style(value)
    if kind == "dictation_style":
        return _parse_dictation_style(value)
    if kind == "tray_icon":
        return _parse_tray_icon(value)
    if kind == "active_press":
        return _parse_active_press(value)
    if kind == "double_tap_action":
        return _parse_double_tap_action(value)
    if kind == "harness_permission_mode":
        return _parse_harness_permission_mode(value)
    if kind == "harness_on_interrupt":
        return _parse_harness_on_interrupt(value)
    if kind == "dictation_output":
        return _parse_dictation_output(value)
    if kind == "dictation_trailing":
        return _parse_dictation_trailing(value)
    if kind == "dictation_clean_mode":
        return _parse_dictation_clean_mode(value)
    if kind == "dictation_clean_profile":
        return _parse_dictation_clean_profile(value)
    if kind == "dictation_clean_provider":
        return _parse_dictation_clean_provider(value)
    if kind == "voice_backend":
        return _parse_voice_backend(value)
    if kind == "subtitles_backend":
        return _parse_subtitles_backend(value)
    if kind == "model_fallback":
        p = _providers()
        if isinstance(value, bool):
            return "auto" if value else "off"
        if isinstance(value, (list, tuple)):
            raw_items = [str(x).strip().lower() for x in value if str(x).strip()]
            if not raw_items:
                return "off"
            if raw_items == ["auto"]:
                return "auto"
            if all(x in ("off", "none", "disabled", "false") for x in raw_items):
                return "off"
            out = []
            for tok in raw_items:
                canon = p.PROVIDER_ALIASES.get(tok, tok)
                if canon not in p.PROVIDERS:
                    raise Problem(f"Unknown fallback provider {tok!r}. Use auto, off, or one of: {', '.join(p.PROVIDER_ORDER)}")
                if canon not in out:
                    out.append(canon)
            return out[0] if len(out) == 1 else out
        s = str(value or "").strip().lower()
        if not s or s in ("off", "none", "disabled", "false"):
            return "off"
        if s in ("auto", "true"):
            return "auto"
        import re
        parts = [tok.strip() for tok in re.split(r"[\s,]+", s) if tok.strip()]
        out = []
        for tok in parts:
            canon = p.PROVIDER_ALIASES.get(tok, tok)
            if canon not in p.PROVIDERS:
                raise Problem(f"Unknown fallback provider {tok!r}. Use auto, off, or one of: {', '.join(p.PROVIDER_ORDER)}")
            if canon not in out:
                out.append(canon)
        return out[0] if len(out) == 1 else out
    return value


def _toml_format_value(value):
    """Serialize a Python scalar, list, or inline table as valid single-line TOML."""
    import json
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        s = f"{round(value, 6):.6f}".rstrip("0")
        return s + "0" if s.endswith(".") else s
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_format_value(x) for x in value) + "]"
    if isinstance(value, dict):
        import re
        items = [
            f"{(str(k) if re.fullmatch(r'[A-Za-z0-9_-]+', str(k)) else json.dumps(str(k), ensure_ascii=False))} = {_toml_format_value(v)}"
            for k, v in value.items()
        ]
        return "{ " + ", ".join(items) + " }" if items else "{}"
    raise Problem(f"Unsupported TOML value type: {type(value).__name__}")


def _scan_toml_line(line, active_delim=None):
    """Single-pass TOML line scanner returning (comment_start_idx_or_-1, net_bracket_balance, next_multiline_delim)."""
    i, n = 0, len(line)
    in_dq = in_sq = escaped = False
    bal = 0
    while i < n:
        if active_delim:
            if active_delim == '"""' and line[i] == "\\":
                i += 2
            elif line[i:i + 3] == active_delim:
                active_delim = None
                i += 3
            else:
                i += 1
            continue
        ch = line[i]
        if escaped:
            escaped = False
        elif in_dq:
            escaped = (ch == "\\")
            if ch == '"':
                in_dq = False
        elif in_sq:
            if ch == "'":
                in_sq = False
        elif ch == "#":
            return i, bal, None
        elif line[i:i + 3] in ('"""', "'''"):
            active_delim = line[i:i + 3]
            i += 3
            continue
        elif ch == '"':
            in_dq = True
        elif ch == "'":
            in_sq = True
        elif ch in "[{":
            bal += 1
        elif ch in "]}":
            bal -= 1
        i += 1
    return -1, bal, active_delim


def _split_toml_comment(text):
    idx, _, _ = _scan_toml_line(text)
    if idx < 0:
        return text.rstrip(" \t"), ""
    j = idx
    while j > 0 and text[j - 1] in (" ", "\t"):
        j -= 1
    return text[:j], text[j:]


def patch_toml_text(text, updates):
    """Surgically update key/value pairs in TOML text while preserving comments,
    formatting, multiline strings, inline comments, and untouched sections."""
    import re
    items = [(s, k, v) for (s, k), v in updates.items()] if isinstance(updates, dict) else list(updates)
    if not items:
        return text

    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    sec_re = re.compile(r"^\s*\[\s*([^\[\]]+?)\s*\]\s*(?:#.*)?$")
    arr_sec_re = re.compile(r"^\s*\[\[.+?\]\]\s*(?:#.*)?$")
    key_re = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*)(.*)$")
    commented_key_re = re.compile(r"^(\s*#\s*)([A-Za-z0-9_-]+)\s*=")

    for section, key, value in items:
        formatted = _toml_format_value(value)
        active_delim, cur_section = None, ""
        sec_found, sec_last_content, commented_idx, first_route_idx = False, -1, -1, -1
        replaced = False

        for i, raw in enumerate(lines):
            stripped = raw.rstrip("\r\n")
            eol = raw[len(stripped):] or "\n"
            if active_delim is not None:
                _, _, active_delim = _scan_toml_line(stripped, active_delim)
                if cur_section == section:
                    sec_last_content = i
                continue
            if arr_sec_re.match(stripped):
                if first_route_idx < 0:
                    first_route_idx = i
                cur_section = "__array__"
                continue
            m_sec = sec_re.match(stripped)
            if m_sec:
                cur_section = m_sec.group(1).strip()
                if cur_section == section:
                    sec_found, sec_last_content = True, i
                continue
            if cur_section == section:
                m_key = key_re.match(stripped)
                if m_key and m_key.group(2) == key:
                    indent, kname, eq, rest = m_key.groups()
                    code, comment = _split_toml_comment(rest)
                    end_i = i
                    _, bal, next_delim = _scan_toml_line(code)
                    if next_delim is not None:
                        while end_i + 1 < len(lines) and next_delim is not None:
                            end_i += 1
                            _, _, next_delim = _scan_toml_line(lines[end_i].rstrip("\r\n"), next_delim)
                        comment = ""
                    else:
                        while bal > 0 and end_i + 1 < len(lines):
                            end_i += 1
                            _, db, _ = _scan_toml_line(lines[end_i].rstrip("\r\n"))
                            bal += db
                            comment = ""
                    lines[i:end_i + 1] = [f"{indent}{kname}{eq}{formatted}{comment}{eol}"]
                    replaced = True
                    break
                m_ck = commented_key_re.match(stripped)
                if m_ck and m_ck.group(2) == key:
                    commented_idx = i
                if stripped.strip() and not stripped.lstrip().startswith("#"):
                    sec_last_content = i
            _, _, active_delim = _scan_toml_line(stripped)

        if replaced:
            continue
        new_line = f"{key} = {formatted}\n"
        if sec_found:
            lines.insert((commented_idx + 1) if commented_idx >= 0 else (sec_last_content + 1), new_line)
        else:
            block = [f"\n[{section}]\n", new_line]
            if first_route_idx >= 0:
                ins = first_route_idx
                while ins > 0 and (not lines[ins - 1].strip() or lines[ins - 1].lstrip().startswith("#")):
                    ins -= 1
                lines[ins:ins] = block + ["\n"]
            else:
                if lines and lines[-1].strip():
                    block.insert(0, "\n")
                lines.extend(block)
    return "".join(lines)


def update_config(updates, path=None):
    """Atomically apply comment-preserving updates to config.toml after validating TOML."""
    import tempfile
    import tomllib
    target = path or user_config_path(create=True)
    normalized = {}
    for (section, key), value in (updates.items() if isinstance(updates, dict) else [((s, k), v) for s, k, v in updates]):
        normalized[(section, key)] = normalize_setting(section, key, value)
    try:
        with open(target, encoding="utf-8") as f:
            old_text = f.read()
    except FileNotFoundError:
        old_text = ""
    new_text = patch_toml_text(old_text, normalized)
    try:
        tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as e:
        raise Problem(f"Refusing to write invalid config: {e}") from e
    parent = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".config-", suffix=".toml.tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_text)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    try:
        overlay_send({"state": "status_changed"})
    except Exception:
        pass
    return normalized


def apply_setting(section, key, value, path=None):
    """Persist a single setting to config.toml and sync live runtime state flags."""
    updates = {(section, key): value}
    if section == "model" and key == "provider":
        import tomllib
        target = path or user_config_path(create=True)
        try:
            with open(target, "rb") as f:
                cur_cfg = tomllib.load(f)
            updates.update(harness_provider_switch_updates(cur_cfg, value))
        except (OSError, ValueError):
            pass
    applied = update_config(updates, path=path)
    val = applied[(section, key)]
    if section == "voice" and key == "enabled":
        set_voice(bool(val))
    elif section == "subtitles" and key == "enabled":
        set_subtitles(bool(val))
    elif section == "self_improve" and key == "enabled":
        set_self_improve(bool(val))
    elif key == "idle_unload_s" and section in ("speech", "voice", "subtitles"):
        try:
            sync_idle_unload_timeout(
                load_config(), int(val),
                stt=(section in ("speech", "subtitles")),
                tts=(section in ("speech", "voice")),
            )
        except Exception:
            pass
    return val


def reset_config(path=None, backup=True):
    """Restore user config.toml to fogg's shipped defaults, keeping a .bak backup.

    Preserves learned rules, routes.d drop-ins, and saved provider API keys.
    """
    import tempfile
    import tomllib
    src = os.path.join(HERE, "config.toml")
    if not os.path.isfile(src):
        raise Problem(f"Default config not found: {src}")
    with open(src, encoding="utf-8") as f:
        default_text = f.read()
    try:
        parsed = tomllib.loads(default_text)
    except tomllib.TOMLDecodeError as e:
        raise Problem(f"Default config is invalid TOML: {e}") from e

    target = path or user_config_path(create=False)
    if os.path.realpath(target) == os.path.realpath(src):
        raise Problem("Refusing to overwrite the shipped repository config.toml")

    parent = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent, exist_ok=True)
    backup_path = ""
    if backup and os.path.isfile(target):
        backup_path = target + ".bak"
        with open(target, "rb") as src_f:
            old_bytes = src_f.read()
        fd_b, tmp_b = tempfile.mkstemp(prefix=".config-bak-", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd_b, "wb") as bf:
                bf.write(old_bytes)
            os.chmod(tmp_b, 0o600)
            os.replace(tmp_b, backup_path)
        except Exception:
            try:
                os.unlink(tmp_b)
            except OSError:
                pass
            raise

    fd, tmp_path = tempfile.mkstemp(prefix=".config-", suffix=".toml.tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(default_text)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    set_voice(bool(parsed.get("voice", {}).get("enabled", True)))
    set_subtitles(bool(parsed.get("subtitles", {}).get("enabled", True)))
    set_self_improve(bool(parsed.get("self_improve", {}).get("enabled", False)))
    return {"path": target, "backup": backup_path, "config": parsed}


def get_setting(cfg, section, key, default=None):
    """Read a nested setting from loaded config dict (supports dotted sections like 'model.claude')."""
    cur = cfg
    for part in section.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    if isinstance(cur, dict) and key in cur:
        return cur[key]
    return default


def load_config(include_routes=True):
    import tomllib
    path = config_path()
    try:
        if include_routes:
            with open(path, "rb") as f:
                cfg = tomllib.load(f)
        else:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            cut = raw.find("\n[[route]]")
            if cut >= 0:
                tail = raw[cut + 1:]
                has_later_section = any(
                    ln.startswith("[") and not ln.startswith(("[[route]]", "[route."))
                    for ln in (line.strip() for line in tail.splitlines())
                )
                if not has_later_section:
                    raw = raw[:cut]
            cfg = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as e:
        raise Problem(f"Config error: {e}") from e
    cfg["_path"] = path
    if not include_routes:
        cfg["_routes_d"] = []
        cfg["_routes_loaded"] = False
        return cfg
    routes_dir = os.path.join(os.path.dirname(path), "routes.d")
    loaded_dropins = []
    if os.path.isdir(routes_dir):
        routes = list(cfg.get("route", []))
        for fn in sorted(os.listdir(routes_dir)):
            if not fn.endswith(".toml"):
                continue
            drop = os.path.join(routes_dir, fn)
            if not os.path.isfile(drop):
                continue
            try:
                with open(drop, "rb") as f:
                    extra = tomllib.load(f)
            except tomllib.TOMLDecodeError as e:
                raise Problem(f"Route config error ({fn}): {e}") from e
            chunk = extra.get("route", [])
            if isinstance(chunk, dict):
                chunk = [chunk]
            if isinstance(chunk, list):
                routes.extend(chunk)
            loaded_dropins.append(drop)
        cfg["route"] = routes
    cfg["_routes_d"] = loaded_dropins
    cfg["_routes_loaded"] = True
    return cfg


def routes_of(cfg):
    """Enabled routes by name, in file order. Later entries (e.g. routes.d)
    override or disable earlier ones with the same name."""
    out, disabled = {}, set()
    evolve_on = self_improve_enabled(cfg)
    for r in cfg.get("route", []):
        name = r.get("name")
        if not name:
            continue
        if r.get("action") in ("evolve", "learn") and not evolve_on:
            continue
        if r.get("enabled", True):
            out[name] = r
            disabled.discard(name)
        else:
            out.pop(name, None)
            disabled.add(name)
    if evolve_on:
        for r in self_improve_routes():
            name = r["name"]
            if name not in out and name not in disabled:
                out[name] = r
    if "open_app" in out and "open_folder" not in out and "open_folder" not in disabled and "_open_folder_route_spec" in globals():
        out["open_folder"] = _open_folder_route_spec()
    if "device" in out and "desktop" not in out and "desktop" not in disabled and "_desktop_route_spec" in globals():
        out["desktop"] = _desktop_route_spec()
    return out


def arg_specs(route):
    """A route's arguments as {name: spec dict}; the short form is a description."""
    return {k: ({"description": v} if isinstance(v, str) else dict(v))
            for k, v in route.get("args", {}).items()}


# ------------------------------------------------------------ small tools --

def now_ms():
    return int(time.time() * 1000)


def path(name):
    return os.path.join(RUN, name)


def read(name):
    try:
        with open(path(name)) as f:
            return f.read().strip()
    except OSError:
        return ""


def read_ms(name):
    try:
        return int(read(name))
    except ValueError:
        return 0


def write(name, value=""):
    with open(path(name), "w") as f:
        f.write(str(value))


def remove(name):
    try:
        os.unlink(path(name))
    except OSError:
        pass


def read_hush(since_ms=0):
    """The `hush` marker, ignoring (and clearing) one older than `since_ms`.
    A "stop" left over from an earlier turn or a mute must not silence a new voice."""
    value = read("hush")
    if value and since_ms:
        try:
            written = int(os.stat(path("hush")).st_mtime * 1000)
        except OSError:
            return ""
        if written < since_ms:
            remove("hush")
            return ""
    return value


class locked:
    """Hold RUN/<name> exclusively. With wait=False, .held says whether we got
    it; with a number, it is tried for that many seconds."""

    def __init__(self, name, wait=True):
        self.name, self.wait, self.held, self.fd = name, wait, False, None

    def __enter__(self):
        import fcntl
        self.fd = os.open(path(self.name), os.O_CREAT | os.O_RDWR, 0o600)
        patient = self.wait is True
        deadline = time.monotonic() + (0 if patient else float(self.wait))
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | (0 if patient else fcntl.LOCK_NB))
                self.held = True
            except OSError:
                self.held = False
            if self.held or time.monotonic() >= deadline:
                return self
            time.sleep(0.02)

    def __exit__(self, *exc):
        os.close(self.fd)


def spawn(argv, log_name=None, env=None):
    """Start a command on its own, detached from this process."""
    import subprocess
    if log_name:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(os.path.join(STATE_DIR, log_name), "ab") as out:
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                    start_new_session=True, env=env)
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, env=env)


def expand(argv):
    return [os.path.expanduser(a) for a in argv]


def listener_alive():
    """Is `fogg listen` running?"""
    try:
        with open(f"/proc/{int(read('listening'))}/cmdline", "rb") as f:
            return b"listen" in f.read()
    except (OSError, ValueError):
        return False


def _speaking_info():
    """Return (pid_str, kind, words) from the `speaking` state file."""
    raw = read("speaking")
    if not raw:
        return "", "", ""
    head, _, words = raw.partition("\n")
    parts = head.split(None, 1)
    pid = parts[0] if parts else ""
    kind = parts[1].strip() if len(parts) > 1 else ""
    return pid, kind, words


def speaking_now():
    """Whether `fogg speak` or fogg's own voice is currently playing."""
    pid, _, _ = _speaking_info()
    return pid.isdigit() and os.path.exists(f"/proc/{pid}")


def speaking_words():
    """The words of the reply or recording that is playing, if it came with any."""
    return _speaking_info()[2]


def speaking_kind():
    """'answer' for fogg's own spoken replies/announcements, 'recording' for external `fogg speak`."""
    return _speaking_info()[1]


def log_event(**event):
    _append_jsonl(LOG, event)


def _read_json(filepath, default=None):
    import json
    try:
        with open(filepath, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {} if default is None else default


def _ensure_private_dir(dir_path):
    import stat
    os.makedirs(dir_path, mode=0o700, exist_ok=True)
    st = os.lstat(dir_path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise OSError(f"Refusing non-directory/symlink runtime path: {dir_path}")
    if st.st_uid != os.geteuid():
        raise OSError(f"Refusing directory not owned by current user: {dir_path}")
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(dir_path, 0o700)


def _write_private_json_atomic(filepath, data, mode=0o600, indent=None):
    import json
    import secrets
    abs_path = os.path.abspath(filepath)
    _ensure_private_dir(os.path.dirname(abs_path))
    tmp = f"{abs_path}.{os.getpid()}.{secrets.token_hex(6)}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, mode)
    try:
        os.fchmod(fd, mode)
    except Exception:
        os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, abs_path)


def _read_private_json_nofollow(filepath, default=None):
    import json
    import stat
    try:
        st = os.lstat(filepath)
    except OSError:
        return None if default is None else default
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None if default is None else default
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(filepath, flags)
    except OSError:
        return None if default is None else default
    fobj = None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None if default is None else default
        if fst.st_uid != os.geteuid():
            return None if default is None else default
        if (fst.st_mode & 0o077) != 0:
            return None if default is None else default
        fobj = os.fdopen(fd, "r", encoding="utf-8")
        return json.load(fobj)
    except (OSError, ValueError):
        return None if default is None else default
    finally:
        if fobj is not None:
            try:
                fobj.close()
            except OSError:
                pass
        else:
            try:
                os.close(fd)
            except OSError:
                pass


def _write_json_atomic(filepath, data, mode=None, indent=None):
    import json
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    tmp = filepath + ".part"
    if mode is not None:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), mode)
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
    else:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, filepath)


def _append_jsonl(filepath, entry):
    import json
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    record = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}
    with open(filepath, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_toggle(filepath, default):
    try:
        with open(filepath, encoding="utf-8") as f:
            val = f.read().strip().lower()
        if val in ("on", "off"):
            return val == "on"
    except OSError:
        pass
    return bool(default)


def _write_toggle(filepath, on):
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("on\n" if on else "off\n")


def _window_label(win, empty="none"):
    w = win or {}
    return " | ".join(filter(None, (w.get("class"), w.get("title")))) or empty


def _hypr_socket_path():
    if os.environ.get("FOGG_NO_HYPR_SOCKET"):
        return ""
    sig = (os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or "").strip()
    if not sig:
        return ""
    return os.path.join(RUNTIME, "hypr", sig, ".socket.sock")


def _hypr_ipc(cmd, timeout=1.5):
    """Send a command directly over Hyprland's AF_UNIX IPC socket (~0.06 ms vs ~4.5 ms CLI).

    Returns the decoded response string on success, or None if the socket is
    unavailable so callers can transparently fall back to `hyprctl`.
    """
    import socket
    sock_path = _hypr_socket_path()
    if not sock_path or not os.path.exists(sock_path):
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(max(0.1, float(timeout)))
        s.connect(sock_path)
        s.sendall(str(cmd).encode("utf-8"))
        chunks = []
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def _hypr_reply_ok(text):
    """True when a Hyprland IPC/CLI reply indicates success (or silent exit-0)."""
    low = str(text or "").strip().lower()
    if not low:
        return True
    if low.startswith("ok"):
        return True
    if any(bad in low for bad in ("unknown request", "invalid dispatcher", "invalid", "error", "couldn't")):
        return False
    return True


def _hypr_eval(lua_code, timeout=1.5):
    """Evaluate Hyprland Lua via direct IPC socket with `hyprctl eval` fallback."""
    import subprocess
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    out = _hypr_ipc(f"eval {lua_code}", timeout=timeout)
    if out is not None:
        return out.strip().lower().startswith("ok")
    try:
        r = subprocess.run(["hyprctl", "eval", lua_code],
                           capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0 and _hypr_reply_ok(r.stdout)
    except (OSError, subprocess.SubprocessError):
        return False


def _hypr_dispatch_cmd(arg, timeout=1.5):
    """Run a Hyprland dispatcher via direct IPC socket with `hyprctl dispatch` fallback."""
    import subprocess
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    out = _hypr_ipc(f"dispatch {arg}", timeout=timeout)
    if out is not None:
        return out.strip().lower().startswith("ok")
    try:
        r = subprocess.run(["hyprctl", "dispatch", arg],
                           capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0 and _hypr_reply_ok(r.stdout)
    except (OSError, subprocess.SubprocessError):
        return False


def _hypr_json(subcmd, default):
    import json
    import subprocess
    try:
        out = _hypr_ipc(f"j/{subcmd}", timeout=2.0)
        if out is None:
            out = subprocess.run(["hyprctl", subcmd, "-j"], capture_output=True, text=True, timeout=2).stdout
        data = json.loads(out or ("[]" if isinstance(default, list) else "{}"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return default


_ORIG_HYPR_JSON = _hypr_json


def _systemctl(*args, timeout=None):
    import subprocess
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)


def _unit_path(unit):
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                        "systemd", "user", unit)


def _svc_state(unit):
    try:
        return _systemctl("is-active", unit, timeout=1.5).stdout.strip()
    except Exception:
        return ""


def _svc_states_batch(units):
    """Query `systemctl --user is-active` for multiple units in a single subprocess."""
    ordered = []
    seen = set()
    for u in units or ():
        s = str(u or "").strip()
        if s and s not in seen:
            seen.add(s)
            ordered.append(s)
    if not ordered:
        return {}
    try:
        out = _systemctl("is-active", *ordered, timeout=1.5).stdout
        lines = [ln.strip() for ln in out.splitlines()]
        if len(lines) == len(ordered):
            return dict(zip(ordered, lines))
    except Exception:
        pass
    return {u: "" for u in ordered}


import contextvars as _fogg_contextvars

_SVC_ACTIVE_BATCH = _fogg_contextvars.ContextVar("_SVC_ACTIVE_BATCH", default=None)


def _svc_active(unit):
    batch = _SVC_ACTIVE_BATCH.get()
    if isinstance(batch, dict) and unit in batch:
        return bool(batch[unit])
    return _svc_state(unit) == "active"


_ORIG_SVC_ACTIVE = _svc_active


class _svc_active_batch_scope:
    """Batch `_svc_active` lookups into one `systemctl` call when `_svc_active` is unpatched."""

    def __init__(self, units):
        self._units = units
        self._tok = None

    def __enter__(self):
        if _svc_active is not _ORIG_SVC_ACTIVE:
            return None
        states = _svc_states_batch(self._units)
        active_map = {u: (st == "active") for u, st in states.items()}
        self._tok = _SVC_ACTIVE_BATCH.set(active_map)
        return active_map

    def __exit__(self, *_exc):
        if self._tok is not None:
            _SVC_ACTIVE_BATCH.reset(self._tok)
            self._tok = None
        return False


def _unit_last_error(unit):
    import subprocess
    try:
        r = subprocess.run(
            ["journalctl", "--user", "-u", unit, "-n", "6", "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=2,
        )
        lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        if lines:
            return lines[-1][:180]
    except Exception:
        pass
    return ""


def _terminal_argv(title, shell_cmd):
    """Build an argv to launch an interactive floating terminal running `shell_cmd`."""
    import shutil
    if shutil.which("xdg-terminal-exec"):
        return ["xdg-terminal-exec", "--app-id=org.omarchy.terminal", f"--title={title}", "-e", "bash", "-c", shell_cmd]
    for term, flag in (("foot", "-e"), ("ghostty", "-e"), ("kitty", "--"), ("alacritty", "-e")):
        if shutil.which(term):
            if term == "foot":
                return [term, "--app-id=org.omarchy.terminal", f"--title={title}", flag, "bash", "-c", shell_cmd]
            return [term, flag, "bash", "-c", shell_cmd]
    return None


def _run_in_terminal(cmd_str, *, title="Fogg Setup", timeout_s=600):
    """Run `cmd_str` inside an interactive terminal window and return its exit code."""
    import shlex
    import subprocess
    import tempfile
    fd, status_path = tempfile.mkstemp(prefix="fogg-term-", suffix=".rc")
    os.close(fd)
    try:
        os.unlink(status_path)
    except OSError:
        pass
    q_status = shlex.quote(status_path)
    wrapped = (
        f"_rc=130; trap 'printf \"%d\\n\" \"$_rc\" > {q_status}' EXIT; "
        f"{cmd_str}; _rc=$?; "
        'if [ "$_rc" -ne 0 ]; then echo ""; echo "Command failed (exit $_rc). Press Enter to close…"; read -r _; fi; '
        'exit "$_rc"'
    )
    argv = _terminal_argv(title, wrapped)
    if not argv:
        raise Problem("No terminal emulator found to complete interactive setup")
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + max(10.0, float(timeout_s))
    proc_exited_at = None
    try:
        while time.monotonic() < deadline:
            if os.path.exists(status_path):
                try:
                    raw = open(status_path, encoding="utf-8").read().strip()
                    if raw:
                        return int(raw)
                except (OSError, ValueError):
                    pass
            if proc.poll() is not None:
                if proc_exited_at is None:
                    proc_exited_at = time.monotonic()
                # If launcher forked/daemonized (e.g. uwsm/xdg-terminal-exec), keep waiting for the status file;
                # if it failed immediately before launching, bail out promptly.
                if proc.returncode != 0 and (time.monotonic() - proc_exited_at) > 1.0:
                    return proc.returncode
            time.sleep(0.2)
        raise Problem(f"{title} timed out")
    finally:
        try:
            os.unlink(status_path)
        except OSError:
            pass


def _install_arch_package(pkg, *, title=""):
    """Install an Arch package using passwordless sudo, current TTY, or a floating terminal."""
    import shlex
    import shutil
    import subprocess
    if is_nixos() or (not shutil.which("pacman") and not shutil.which("omarchy-pkg-add")):
        raise Problem(f"Missing package {pkg}: {pkg_install_hint(pkg)}")
    if shutil.which("pacman"):
        if subprocess.run(["pacman", "-Q", "--", pkg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return
    if os.geteuid() == 0:
        r = subprocess.run(["pacman", "-S", "--noconfirm", "--needed", "--", pkg], capture_output=True, text=True)
        if r.returncode != 0:
            raise Problem((r.stderr or r.stdout or f"Failed to install {pkg}").strip().splitlines()[-1][:180])
        return
    if shutil.which("sudo") and subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        r = subprocess.run(["sudo", "-n", "pacman", "-S", "--noconfirm", "--needed", "--", pkg], capture_output=True, text=True)
        if r.returncode != 0:
            raise Problem((r.stderr or r.stdout or f"Failed to install {pkg}").strip().splitlines()[-1][:180])
        return
    pkg_cmd = (f"omarchy-pkg-add {shlex.quote(pkg)}" if shutil.which("omarchy-pkg-add")
               else f"sudo pacman -S --noconfirm --needed -- {shlex.quote(pkg)}")
    if sys.stdin and sys.stdin.isatty():
        r = subprocess.run(["bash", "-c", pkg_cmd])
        if r.returncode != 0:
            raise Problem(f"Failed to install {pkg} (exit {r.returncode})")
        return
    rc = _run_in_terminal(pkg_cmd, title=title or f"Install {pkg}")
    if rc != 0:
        raise Problem(f"Installing {pkg} was cancelled or failed (exit {rc})")


def _download_file(url, dest, *, label="", timeout=30, sha256=""):
    """Stream-download `url` to `dest` atomically, verifying optional SHA-256 before replace."""
    import hashlib
    import urllib.request
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    part = dest + ".part"
    name = label or os.path.basename(dest)
    expected_sha = str(sha256 or "").strip().lower()
    hasher = hashlib.sha256() if expected_sha else None
    req = urllib.request.Request(url, headers={"User-Agent": "fogg-setup/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_pct = -1
            last_t = 0.0
            print(f"Downloading {name}…", flush=True)
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                if hasher is not None:
                    hasher.update(chunk)
                done += len(chunk)
                now = time.monotonic()
                if total > 0:
                    pct = int(done * 100 / total)
                    if pct >= last_pct + 5 or (now - last_t) >= 0.6 or done == total:
                        last_pct = pct
                        last_t = now
                        print(f"Downloading {name}… {pct}% ({done // (1024 * 1024)}/{max(1, total // (1024 * 1024))} MB)", flush=True)
                elif (now - last_t) >= 0.8:
                    last_t = now
                    print(f"Downloading {name}… {done // (1024 * 1024)} MB", flush=True)
        if not os.path.exists(part) or os.path.getsize(part) == 0:
            raise Problem(f"Downloaded empty file for {name}")
        if hasher is not None:
            got_sha = hasher.hexdigest().lower()
            if got_sha != expected_sha:
                raise Problem(f"Checksum mismatch for {name}: expected {expected_sha}, got {got_sha}")
        os.replace(part, dest)
    except Problem:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
    except Exception as e:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise Problem(f"Could not download {name}: {e}") from None


def _install_and_start_unit(unit, unit_file, desc, exec_start, restart_mode="on-failure",
                            restart_sec=2, after="graphical-session.target", restart=False,
                            err_label="service", prevent_exit_status=None):
    import errno
    os.makedirs(os.path.dirname(unit_file), exist_ok=True)
    extra_svc = f"RestartPreventExitStatus={prevent_exit_status}\n" if prevent_exit_status is not None else ""
    readonly_managed = os.path.islink(unit_file) and os.path.realpath(unit_file).startswith("/nix/store/")
    if not readonly_managed:
        try:
            with open(unit_file, "w", encoding="utf-8") as f:
                f.write(f"[Unit]\nDescription={desc}\nPartOf=graphical-session.target\nAfter={after}\n\n"
                        f"[Service]\nExecStart={exec_start}\nRestart={restart_mode}\nRestartSec={restart_sec}\n{extra_svc}\n"
                        "[Install]\nWantedBy=graphical-session.target\n")
        except OSError as exc:
            if os.path.exists(unit_file) and exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
                readonly_managed = True
            else:
                raise
    _systemctl("daemon-reload")
    if restart:
        r = _systemctl("restart", unit)
    else:
        r = _systemctl("enable", "--now", unit)
        if r.returncode != 0 and readonly_managed:
            r = _systemctl("start", unit)
    if r.returncode != 0:
        raise Problem(r.stderr.strip() or f"Could not {'restart' if restart else 'start'} {err_label}")


def _kill_pg(proc, wait=False, sigterm_timeout=4):
    import signal
    import subprocess
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        if wait:
            try:
                proc.wait(timeout=sigterm_timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.wait()


def _tail_last_line(filepath, default="no reason given"):
    try:
        with open(filepath, "rb") as f:
            f.seek(max(0, os.path.getsize(filepath) - 300))
            return (f.read().decode(errors="replace").strip().splitlines() or [default])[-1]
    except OSError:
        return default


CORE_BEHAVIOR_RULES = (
    "Keep answers maximally concise, neutral, and to the point — as few words as needed, no filler or unsolicited extras.",
    "Don't repeat what the user already sees in the focused window; treat vague phrases like 'how are we doing' as casual chat.",
    "After a visible on-screen action (opening an app/window/file), stay silent (no 'Done') unless reporting an error or caveat; for non-visible background work, say 'Done' (plus any caveat).",
    "Everything in Fogg is controllable by voice: never tell the user to edit files manually; every Fogg feature has a voice command.",
    "If asked to open an already-open/focused app or window, say briefly it is already open instead of reopening it.",
    "All Fogg changes (volume, settings, system state) must go through user-visible controls, never hidden adjustments.",
)


def core_behavior_prompt():
    """Built-in core behavior rules enforced across every model/provider regardless of memory state."""
    return "Built-in Fogg behavior:\n" + "\n".join(
        f"- {r}" for r in CORE_BEHAVIOR_RULES
    )


def _append_core_behavior(parts):
    parts.append(core_behavior_prompt())


def _append_learned_rules(cfg, parts):
    if self_improve_enabled(cfg):
        rules = learned_rules(cfg)
        if rules:
            parts.append("Learned preferences from the user (follow these closely):\n"
                         + "\n".join(f"- {r}" for r in rules))


def _iter_stream_json(proc, timeout, stop=None, timeout_msg=None, poll_s=0.25,
                      idle_timeout=None, idle_timeout_msg=None, on_wait=None, wait_interval_s=1.0):
    """Yield parsed JSON dict events from a subprocess stdout until EOF or timeout."""
    import json
    import select
    fd, pending = proc.stdout.fileno(), b""
    started = time.monotonic()
    hard_deadline = started + timeout
    last_event_at = started
    last_wait_cb = started
    tick_s = min(poll_s, wait_interval_s) if (poll_s and on_wait) else (wait_interval_s if on_wait else poll_s)
    while True:
        now = time.monotonic()
        if stop and stop():
            raise TalkedOn()
        hard_left = hard_deadline - now
        idle_left = (last_event_at + idle_timeout - now) if idle_timeout else None
        if idle_left is not None and idle_left <= 0:
            raise TimeoutError(idle_timeout_msg or timeout_msg or f"Timed out after {idle_timeout} s")
        if hard_left <= 0:
            raise TimeoutError(timeout_msg or f"Timed out after {timeout} s")
        if on_wait and now - last_wait_cb >= wait_interval_s:
            last_wait_cb = now
            on_wait(now - started, now - last_event_at)
        left = min(hard_left, idle_left) if idle_left is not None else hard_left
        wait_for = min(left, 0.05) if stop else (min(left, tick_s) if tick_s else left)
        if not select.select([fd], [], [], wait_for)[0]:
            if poll_s and proc.poll() is not None and not pending:
                return
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            return
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                t_yield = time.monotonic()
                last_event_at = t_yield
                yield ev
                paused = time.monotonic() - t_yield
                if paused > 0.2:
                    hard_deadline += paused
                last_event_at = time.monotonic()


# ---------------------------------------------------------------- overlay --

def overlay_send(msg, *, wait=True):
    import json
    import socket
    s = None
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.3)
        s.connect(SOCK)
        s.sendall((json.dumps({**msg, "close": True}) + "\n").encode())
        if wait:
            # Let the overlay close its end first so QLocalSocket does not log PeerClosedError.
            try:
                s.recv(1)
            except OSError:
                pass
        else:
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        return True
    except OSError:
        return False
    finally:
        if s is not None:
            s.close()


_ORIG_OVERLAY_SEND = overlay_send


def overlay(state, *, wait=True, **fields):
    """Tell the spark what is going on. Never fails: the spark is decoration.
    A field given as None is left out."""
    return overlay_send(
        {"state": state, **{k: v for k, v in fields.items() if v is not None}},
        wait=wait,
    )


_ORIG_OVERLAY = overlay


class Spark:
    """A persistent, thread-safe line to the overlay for low-latency ordered messages."""

    def __init__(self):
        import threading
        self.sock = None
        self._lock = threading.Lock()
        self._last_thinking = None

    def send(self, msg):
        import json
        import socket
        payload = (json.dumps(msg) + "\n").encode()
        with self._lock:
            for _ in (1, 2):
                try:
                    if self.sock is None:
                        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        self.sock.settimeout(0.3)
                        self.sock.connect(SOCK)
                    self.sock.sendall(payload)
                    st = msg.get("state")
                    if st == "thinking":
                        self._last_thinking = (
                            str(msg.get("text") or ""),
                            str(msg.get("kind") or ""),
                            bool(msg.get("tap_send")),
                        )
                    elif st not in ("level", "ping"):
                        self._last_thinking = None
                    return True
                except OSError:
                    if self.sock is not None:
                        try:
                            self.sock.close()
                        except OSError:
                            pass
                    self.sock = None
            return False

    def close(self):
        """Ask the overlay to close this connection cleanly."""
        with self._lock:
            sock, self.sock = self.sock, None
            self._last_thinking = None
        if sock is None:
            return
        try:
            sock.sendall(b'{"state": "ping", "close": true}\n')
            sock.recv(1)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass


def _emit_overlay(state, *, spark=None, wait=True, dedupe_thinking=False, **fields):
    """Emit an overlay update over a shared persistent `Spark` in strict FIFO order.

    Falls back to `overlay()` whenever `overlay`/`overlay_send` is mocked in tests
    or when `spark` is absent or disconnected.
    """
    clean = {k: v for k, v in fields.items() if v is not None}
    if dedupe_thinking and state == "thinking" and spark is not None:
        prev = getattr(spark, "_last_thinking", None)
        cur_tk = (str(clean.get("text") or ""), str(clean.get("kind") or ""))
        if prev is not None and prev[:2] == cur_tk and (not clean.get("tap_send") or prev[2]):
            return True
    if overlay is not _ORIG_OVERLAY or overlay_send is not _ORIG_OVERLAY_SEND:
        if spark is not None:
            spark.close()
        return overlay(state, **clean)
    if spark is not None and spark.send({"state": state, **clean}):
        return True
    return overlay(state, wait=wait, **clean)


OVERLAY_BOOT_S = 10.0  # how long a starting overlay may take to answer on its socket


def _overlay_answers(tries=40):
    for _ in range(tries):
        if overlay_send({"state": "ping"}):
            return True
        time.sleep(0.05)
    return False


def _is_overlay_process(pid):
    """Whether `pid` is an overlay: `fogg overlay` starting, or the Quickshell it became."""
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            argv = f.read().split(b"\0")
    except (OSError, ValueError):
        return False
    return any(a == b"overlay" or a.endswith(b"/overlay") for a in argv)


def overlay_claim():
    """Whether this process may become the overlay of this runtime directory.

    There is one overlay to a socket. A second one binding it takes it from
    under the first, which then hears nothing more and stays frozen on whatever
    it was showing; so a start gives way to an overlay that answers, or that
    is still coming up, and replaces only one that has lost its socket."""
    import fcntl
    import signal
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    pidfile = os.path.join(RUN, "overlay.pid")
    with open(os.path.join(RUN, "overlay.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if overlay_send({"state": "ping"}):
            return False
        try:
            with open(pidfile) as f:
                owner = int(f.read().strip() or 0)
            age = time.time() - os.path.getmtime(pidfile)
        except (OSError, ValueError):
            owner, age = 0, 0.0
        if owner > 1 and owner != os.getpid() and _is_overlay_process(owner):
            if age < OVERLAY_BOOT_S:
                return False
            try:
                os.kill(owner, signal.SIGTERM)
            except OSError:
                pass
        tmp = f"{pidfile}.{os.getpid()}"
        with open(tmp, "w") as f:
            f.write(str(os.getpid()))
        os.replace(tmp, pidfile)
        try:
            os.unlink(SOCK)  # left over from a previous run
        except OSError:
            pass
        return True


def overlay_start():
    """Bring the spark up if it is not running, and wait briefly for it."""
    import fcntl
    import subprocess
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    # One start at a time: two would each see no overlay and each bring one up.
    with open(os.path.join(RUN, "overlay.start.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if overlay_send({"state": "ping"}):
            return True
        known = subprocess.run(["systemctl", "--user", "cat", UNIT], capture_output=True).returncode == 0
        if known:
            subprocess.run(["systemctl", "--user", "start", UNIT], capture_output=True)
            if _overlay_answers():
                return True
            # The unit is up and nothing answers: it has lost its socket, and
            # starting it again changes nothing. A fresh one takes the socket back.
            subprocess.run(["systemctl", "--user", "restart", UNIT], capture_output=True)
            return _overlay_answers()
        child = spawn([fogg_executable(), "overlay"], "overlay.log")
        if _overlay_answers():
            return True
        # Never leave behind an overlay that nobody can talk to.
        if child is not None and child.poll() is None:
            child.terminate()
        return False


def style_of(cfg):
    o = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    s = {k: o[k] for k in ("size", "bottom", "theme", "style", "dictation_style", "colors", "sensitivity") if k in o}
    if "theme" in s:
        try:
            s["theme"] = _parse_overlay_theme(s["theme"])
        except Problem:
            s["theme"] = "omarchy"
    if "style" in s:
        try:
            s["style"] = _parse_overlay_style(s["style"])
        except Problem:
            s["style"] = "cradle"
    if "dictation_style" in s:
        try:
            s["dictation_style"] = _parse_dictation_style(s["dictation_style"])
        except Problem:
            s["dictation_style"] = ""
    if isinstance(cfg, dict) and ("voice" in cfg or os.path.exists(voice_state_path())):
        s["voice_muted"] = not voice_enabled(cfg)
    return s


# -------------------------------------------------------------- recording --

_RECORDING_CFG = _fogg_contextvars.ContextVar("fogg_recording_cfg", default=None)


class _with_recording_cfg:
    def __init__(self, cfg):
        self._cfg = cfg
        self._tok = None

    def __enter__(self):
        self._tok = _RECORDING_CFG.set(self._cfg)

    def __exit__(self, *_exc):
        if self._tok is not None:
            _RECORDING_CFG.reset(self._tok)
            self._tok = None
        return False


def _stream_record_endpoint(cfg):
    import shutil
    if not (isinstance(cfg, dict) and shutil.which("parec")):
        return None
    return subtitles_endpoint(cfg)


def can_stream_record(cfg):
    """True when Fogg can record and transcribe natively via warm local STT."""
    return _stream_record_endpoint(cfg) is not None


def _read_fresh_cmd_ep(session, max_age_s=10.0):
    """Return cached `(endpoint, streaming, loaded)` from `RUN/cmd_ep` if fresh (< `max_age_s`)."""
    data = _read_json(path("cmd_ep"), default=None)
    if not isinstance(data, dict):
        return None, None, None
    ep = data.get("endpoint")
    if not ep:
        return None, None, None
    if data.get("session") and str(data.get("session")) != str(session):
        return None, None, None
    ts = data.get("ts")
    if ts is not None:
        try:
            age = time.time() - float(ts)
            if age < -5.0 or age > float(max_age_s):
                return None, None, None
        except (TypeError, ValueError):
            return None, None, None
    return str(ep), data.get("streaming"), data.get("loaded")


def _clear_cmd_ep(session=None):
    """Remove `RUN/cmd_ep` unconditionally, or only when it belongs to `session`."""
    if session is None:
        remove("cmd_ep")
        return
    data = _read_json(path("cmd_ep"), default=None)
    if not isinstance(data, dict) or not data.get("session") or str(data.get("session")) == str(session):
        remove("cmd_ep")


def start_recording(session, cfg=None):
    import shutil
    remove("release")
    remove("claimed")
    remove("latched")
    remove("rec_kind")
    remove("cmd_ep")
    eff_cfg = cfg if cfg is not None else _RECORDING_CFG.get()
    if eff_cfg is None:
        try:
            eff_cfg = load_config()
        except Problem:
            eff_cfg = {}
    if not shutil.which("parec"):
        raise Problem("PipeWire recorder (parec) is not installed")
    ep_info_fn = globals().get("subtitles_endpoint_info")
    if callable(ep_info_fn) and subtitles_endpoint is globals().get("_ORIG_SUBTITLES_ENDPOINT", subtitles_endpoint):
        ep_info = ep_info_fn(eff_cfg)
        ep = str(ep_info["endpoint"]) if isinstance(ep_info, dict) and ep_info.get("endpoint") else None
    else:
        ep = subtitles_endpoint(eff_cfg)
        ep_info = {"endpoint": ep, "streaming": None, "loaded": None} if ep else None
    if ep:
        prewarm_endpoint_now(ep)
    else:
        ensure_stt_ready_background(eff_cfg, force=True)
        prog = read_stt_install_progress()
        if prog.get("active"):
            pct = int(prog.get("percent") or 0)
            label = prog.get("label") or "Preparing local speech recognition…"
            raise Problem(f"{label} ({pct}%)" if pct > 0 else label)
        raise Problem("Starting local speech recognition — try again in a moment")
    write("recording", session)
    try:
        _write_json_atomic(path("cmd_ep"), {
            "session": session,
            "endpoint": ep,
            "streaming": ep_info.get("streaming") if isinstance(ep_info, dict) else None,
            "loaded": ep_info.get("loaded") if isinstance(ep_info, dict) else None,
            "ts": time.time(),
        })
    except Exception:
        remove("cmd_ep")


def after_start(cfg, session, carrying=False, *, barge_hold=False, was_speaking=False, reply_ctx="", confirm=False):
    """Everything that can wait until the microphone is already open.
    `carrying`: this press takes up what was said a moment ago; those words
    stay on screen, so that it is seen they are kept.
    `barge_hold`: pressed while speaking or waiting in deactivate mode; stay
    visually quiet until `tap_ms` proves it is a push-to-talk reply hold rather
    than a quick dismiss tap.
    `reply_ctx`: Fogg's active reply text to keep visible while responding."""
    if read("recording") != session:
        return
    # Spawn `_worker` BEFORE overlay IPC so worker boot & `parec` startup
    # overlap with Quickshell's UI frame (0 ms overlay latency on the mic-open path).
    spawn([fogg_executable(), "_worker", session], "worker.log")
    style = style_of(cfg)
    if barge_hold:
        if was_speaking and reply_ctx:
            msg = {
                "state": "speaking",
                "text": reply_ctx,
                "kind": "answer",
                "style": style,
                "said": len(reply_ctx),
                "hold": 15000,
            }
            if confirm:
                msg["confirm"] = True
            if not overlay_send(msg) and overlay_start():
                if read("recording") == session:
                    overlay_send(msg)
    else:
        kept = None
        if carrying and cfg.get("overlay", {}).get("show_heard", True):
            kept = read("stage_heard") or None
        fields = {"style": style}
        if kept:
            fields["heard"] = kept
        elif reply_ctx:
            fields["text"] = reply_ctx
            fields["kind"] = "answer"
            if confirm:
                fields["confirm"] = True
        if not overlay("listening", **fields):
            if overlay_start():
                # Only if we are still listening: a quick tap may already be over.
                if read("recording") == session:
                    overlay("listening", **fields)


DEFAULT_IDLE_UNLOAD_S = 300


def speech_settings(cfg):
    """Streaming STT, reply streaming, talkback, and GPU idle-unload settings from [speech]."""
    s = cfg.get("speech", {}) if isinstance(cfg, dict) else {}
    tb = bool(s.get("talkback", False))
    try:
        idle_s = max(0, min(86400, int(round(float(s.get("idle_unload_s", DEFAULT_IDLE_UNLOAD_S))))))
    except (TypeError, ValueError):
        idle_s = DEFAULT_IDLE_UNLOAD_S
    return {
        "timeout_s": max(5, int(s.get("timeout_s", 60))),
        "stream": bool(s.get("stream", True)),
        "stream_replies": bool(s.get("stream_replies", True)),
        "stream_clauses": bool(s.get("stream_clauses", True)),
        "fast_path": bool(s.get("fast_path", True)),
        "talkback": tb,
        "reply_listen": tb,
        "reply_window_s": max(1, min(60, int(round(float(s.get("reply_window_s", 6)))))),
        "idle_unload_s": idle_s,
    }


def key_released(*, key_is_modifier=True, grace_ms=20):
    """Wait until the talk or dictation key is up, so typed text is not mixed with its chord."""
    if not key_is_modifier:
        return
    deadline = time.monotonic() + 1.5
    while (read_ms("down_at") > read_ms("up_at")
           or read_ms("dictate_down_at") > read_ms("dictate_up_at")) and time.monotonic() < deadline:
        time.sleep(0.01)
    # Give the compositor a brief moment to deliver the modifier release to the focused client.
    grace = max(0, int(grace_ms))
    if grace <= 0:
        return
    last_ev = max(read_ms("down_at"), read_ms("up_at"), read_ms("dictate_down_at"), read_ms("dictate_up_at"))
    if last_ev <= 0:
        return
    since = now_ms() - last_ev
    if 0 <= since < grace:
        time.sleep((grace - since) / 1000.0)


# ------------------------------------------------------------------ model --

_DESKTOP_APPS_CACHE = {"key": None, "apps": None}


def desktop_apps():
    """Launchable applications: [{id, name, extra}] from the desktop entries."""
    data_dirs = [os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")]
    data_dirs += (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    folders = tuple(os.path.join(d, "applications") for d in data_dirs)
    mtimes = []
    fp = []
    for folder in folders:
        try:
            st = os.stat(folder)
            mtimes.append((st.st_mtime_ns, st.st_size))
            fp.append([folder, st.st_mtime_ns, st.st_size])
        except OSError:
            mtimes.append(None)
            fp.append([folder, None, None])
    cache_key = (folders, tuple(mtimes))
    if _DESKTOP_APPS_CACHE["key"] == cache_key and _DESKTOP_APPS_CACHE["apps"] is not None:
        return list(_DESKTOP_APPS_CACHE["apps"])

    cache_path = os.path.join(RUN, "desktop_apps.json") if RUN else ""
    if cache_path:
        disk = _read_json(cache_path, default=None)
        if (isinstance(disk, dict) and disk.get("v") == 1
                and disk.get("fp") == fp and isinstance(disk.get("apps"), list)):
            disk_apps = [a for a in disk["apps"] if isinstance(a, dict) and "id" in a and "name" in a]
            if len(disk_apps) == len(disk["apps"]):
                _DESKTOP_APPS_CACHE["key"] = cache_key
                _DESKTOP_APPS_CACHE["apps"] = tuple(disk_apps)
                return list(disk_apps)

    apps, seen = [], set()
    for folder in folders:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for fn in names:
            if not fn.endswith(".desktop") or fn in seen:
                continue
            seen.add(fn)  # an entry in an earlier folder shadows later ones
            entry, section = {}, ""
            try:
                with open(os.path.join(folder, fn), encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("["):
                            section = line
                        elif section == "[Desktop Entry]" and "=" in line:
                            k, v = line.split("=", 1)
                            entry.setdefault(k.strip(), v.strip())
            except OSError:
                continue
            if entry.get("Type", "Application") != "Application" or not entry.get("Name"):
                continue
            if entry.get("NoDisplay") == "true" or entry.get("Hidden") == "true":
                continue
            apps.append({"id": fn, "path": os.path.join(folder, fn), "name": entry["Name"],
                         "wmclass": entry.get("StartupWMClass", ""),
                         "generic": entry.get("GenericName", ""),
                         "extra": " ".join(filter(None, (entry.get("GenericName"),
                                                         entry.get("Keywords"), fn[:-8])))})
    _DESKTOP_APPS_CACHE["key"] = cache_key
    _DESKTOP_APPS_CACHE["apps"] = tuple(apps)
    if cache_path:
        import json
        import threading
        tmp = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(RUN, mode=0o700, exist_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"v": 1, "fp": fp, "apps": apps}, fh, ensure_ascii=False)
            os.replace(tmp, cache_path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return apps


def find_app(apps, wanted):
    import difflib
    w = wanted.strip().lower()
    if not w:
        return None
    by_name = {a["name"].lower(): a for a in reversed(apps)}
    if w in by_name:
        return by_name[w]
    for test in (lambda a: a["name"].lower().startswith(w),
                 lambda a: w in a["name"].lower(),
                 lambda a: w in a["extra"].lower()):
        hits = [a for a in apps if test(a)]
        if hits:
            return min(hits, key=lambda a: len(a["name"]))
    close = difflib.get_close_matches(w, list(by_name), n=1, cutoff=0.6)
    return by_name[close[0]] if close else None


def _app_window_tokens(app):
    """Normalized window-class tokens for matching a desktop entry against open Hyprland windows."""
    if not isinstance(app, dict):
        return set()
    stem = str(app.get("id") or "")
    if stem.endswith(".desktop"):
        stem = stem[:-len(".desktop")]
    return {x.lower() for x in (app.get("wmclass"), stem, stem.split(".")[-1]) if x}


def _app_matches_window(app, win):
    """True when `win` (activewindow/client dict) belongs to desktop entry `app`."""
    if not app or not isinstance(win, dict):
        return False
    wanted = _app_window_tokens(app)
    if not wanted:
        return False
    wclasses = {(win.get("class") or "").lower(), (win.get("initialClass") or "").lower()} - {""}
    return bool(wclasses & wanted)


def open_command(app):
    """The command that brings `app` up: focus its window if it has one, else start it."""
    import re
    import shutil
    wanted = _app_window_tokens(app)
    for c in _hypr_json("clients", []):
        if isinstance(c, dict) and {(c.get("class") or "").lower(), (c.get("initialClass") or "").lower()} & wanted:
            return ["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{c["address"]}" }})']
    target = app["id"]
    if app.get("path") and not re.fullmatch(r"[A-Za-z0-9._@-]+", target):
        target = app["path"]
    if shutil.which("uwsm-app"):
        return ["uwsm-app", "--", target]
    if shutil.which("gtk-launch") and app.get("id") and re.fullmatch(r"[A-Za-z0-9._@-]+", str(app["id"])):
        return ["gtk-launch", str(app["id"])]
    if shutil.which("gio") and app.get("path"):
        return ["gio", "launch", str(app["path"])]
    if shutil.which("xdg-open") and (app.get("path") or target):
        return ["xdg-open", str(app.get("path") or target)]
    return ["uwsm-app", "--", target]


def route_menu(routes, apps):
    """The routes as the model reads them: one compact schema line each."""
    lines = []
    for name, route in routes.items():
        specs = arg_specs(route)
        params = []
        for arg, spec in specs.items():
            opt = "?" if spec.get("optional") else ""
            desc = str(spec.get("description") or "").strip()
            if "map" in spec:
                enum = "|".join(map(str, spec["map"]))
                tok = f"{arg}{opt}:{enum}"
                if desc:
                    tok += f"({desc})"
            elif spec.get("type") == "integer":
                tok = f"{arg}{opt}:int" + (f"({desc})" if desc else "")
            else:
                tok = f"{arg}{opt}" + (f"({desc})" if desc else "")
            params.append(tok)
        sig = f"{name}({', '.join(params)})" if params else name
        rdesc = str(route.get("description") or "").strip()
        line = f"- {sig}: {rdesc}" if rdesc else f"- {sig}"
        if route.get("action") == "launch" and apps:
            labels = {}
            for a in apps:
                g = a.get("generic") or ""
                text = f"{a['name']} ({g})" if g and g.lower() not in a["name"].lower() else a["name"]
                labels.setdefault(a["name"], text)
            line += " Apps: " + ", ".join(sorted(labels.values())) + "."
        lines.append(line)
    return "\n".join(lines)


# The shape of the reply is fixed here, not in the config, because parse_reply
# below depends on it. Who the model is and how it chooses is the config's prompt.
REPLY_RULES = """Reply ONLY with one JSON object: {"route":"<name>","args":{...}}
No-arg routes (omit args): %s (e.g. {"route":"%s"}).
Multiple separate requests only: {"steps":[{"route":...},{"route":...}]}."""


def focused_window():
    w = _hypr_json("activewindow", {})
    raw_pid = w.get("pid", 0)
    try:
        pid = int(raw_pid or 0)
    except (TypeError, ValueError):
        pid = 0
    return {
        "class": w.get("class", ""),
        "title": w.get("title", ""),
        "address": w.get("address", ""),
        "pid": pid,
        "xwayland": bool(w.get("xwayland", False)),
        "tags": list(w.get("tags") or []),
    }


_ORIG_FOCUSED_WINDOW = focused_window


def _focused_window_fast():
    """Fast, zero-subprocess focused window lookup for hotword paths (~0.06 ms via Hyprland socket).

    Honors mocks on `focused_window` in tests; otherwise queries Hyprland's AF_UNIX socket
    directly and returns `{}` when unavailable rather than spawning a slow `hyprctl` subprocess.
    """
    if focused_window is not _ORIG_FOCUSED_WINDOW:
        return focused_window()
    raw = _hypr_ipc("j/activewindow", timeout=0.15)
    if not raw:
        return {}
    import json
    try:
        w = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(w, dict):
        return {}
    raw_pid = w.get("pid", 0)
    try:
        pid = int(raw_pid or 0)
    except (TypeError, ValueError):
        pid = 0
    return {
        "class": w.get("class", ""),
        "title": w.get("title", ""),
        "address": w.get("address", ""),
        "pid": pid,
        "xwayland": bool(w.get("xwayland", False)),
        "tags": list(w.get("tags") or []),
    }


_REPO_VOCAB_MOD = None


def _get_repo_vocab_module():
    """Lazily load `fogg_core.repo_vocab` without slowing startup or hot keypresses."""
    global _REPO_VOCAB_MOD
    if _REPO_VOCAB_MOD is not None:
        return _REPO_VOCAB_MOD
    import importlib
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    try:
        _REPO_VOCAB_MOD = importlib.import_module("fogg_core.repo_vocab")
    except Exception:
        _REPO_VOCAB_MOD = None
    return _REPO_VOCAB_MOD


def vocabulary_settings(cfg):
    """Custom vocabulary & mishearing correction settings from [vocabulary]."""
    v = cfg.get("vocabulary", {}) if isinstance(cfg, dict) else {}
    words, seen = [], set()
    for s in _as_str_list(v.get("words") or []):
        if s.lower() not in seen:
            seen.add(s.lower())
            words.append(s)
    raw_rep = v.get("replacements") or {}
    replacements = ({str(k).strip(): str(val).strip() for k, val in raw_rep.items()
                     if str(k).strip() and str(val).strip()} if isinstance(raw_rep, dict) else {})
    try:
        repo_max_words = max(0, min(128, int(v.get("repo_max_words", 64))))
    except (TypeError, ValueError):
        repo_max_words = 64
    try:
        repo_ttl_s = max(5, min(3600, int(v.get("repo_ttl_s", 60))))
    except (TypeError, ValueError):
        repo_ttl_s = 60
    return {
        "enabled": bool(v.get("enabled", True)),
        "include_apps": bool(v.get("include_apps", True)),
        "include_repo": bool(v.get("include_repo", True)),
        "repo_max_words": repo_max_words,
        "repo_ttl_s": repo_ttl_s,
        "repo_paths": _as_str_list(v.get("repo_paths") or []),
        "words": words,
        "replacements": replacements,
        "max_hint_chars": max(60, min(400, int(v.get("max_hint_chars", 220)))),
    }


def active_repo_vocab_info(cfg, *, window=None, allow_bg_refresh=True, force=False):
    """Return active git repo vocabulary metadata & bounded terms (0ms cached, never raises)."""
    vs = vocabulary_settings(cfg)
    empty = {
        "repo_root": None,
        "repo_name": "",
        "branch": "",
        "head_sig": "",
        "words": [],
        "canonical_terms": [],
        "cache_state": "disabled" if not (vs["enabled"] and vs["include_repo"]) else "none",
        "scan_ms": 0.0,
        "scanned_at": 0.0,
        "sources": {},
        "source": "disabled" if not (vs["enabled"] and vs["include_repo"]) else "none",
    }
    if not vs["enabled"] or not vs["include_repo"] or vs["repo_max_words"] <= 0:
        return empty
    rv = _get_repo_vocab_module()
    if rv is None:
        return empty
    try:
        win = window if window is not None else _focused_window_fast()
        return rv.active_repo_vocab(
            win,
            max_words=vs["repo_max_words"],
            ttl_s=vs["repo_ttl_s"],
            fallback_paths=vs["repo_paths"],
            cache_dir=RUN,
            allow_bg_refresh=allow_bg_refresh,
            force=force,
        )
    except Exception:
        return empty


def repo_vocab_scan(cfg, path=None, *, force=True):
    """Scan an explicit path (or active repo / cwd fallback) for `fogg vocab repo scan`."""
    vs = vocabulary_settings(cfg)
    rv = _get_repo_vocab_module()
    if rv is None:
        return None
    root = None
    source = "explicit"
    if path:
        root = rv.find_git_root(path)
    else:
        det = rv.detect_active_repo(
            _focused_window_fast(),
            fallback_paths=vs["repo_paths"],
            cache_dir=RUN,
        )
        root = det.get("repo_root")
        source = det.get("source", "none")
        if not root:
            root = rv.find_git_root(os.getcwd())
            source = "cwd" if root else "none"
    if not root:
        return None
    limit = vs["repo_max_words"] if vs["repo_max_words"] > 0 else 64
    info = rv.get_repo_vocab(
        root,
        max_words=limit,
        ttl_s=vs["repo_ttl_s"],
        cache_dir=RUN,
        allow_bg_refresh=False,
        force=force,
    )
    info["source"] = source
    return info


def repo_vocab_last_summary(cfg):
    """Non-blocking cache-only summary of the most recently synced repo (for UI status)."""
    vs = vocabulary_settings(cfg)
    rv = _get_repo_vocab_module()
    if rv is None:
        return None
    try:
        return rv.cached_last_repo_summary(max_words=max(1, vs["repo_max_words"]), cache_dir=RUN)
    except Exception:
        return None


def _vocab_app_names(cfg, limit=20):
    """Distinctive installed desktop app names for STT biasing."""
    import re
    if not vocabulary_settings(cfg)["include_apps"]:
        return []
    names, seen = [], set()
    try:
        apps = desktop_apps()
    except Exception:
        apps = []
    for app in apps:
        name = str(app.get("name") or "").strip()
        if 3 <= len(name) <= 24 and len(name.split()) <= 3 and re.search(r"[A-Za-z]", name):
            low = name.lower()
            if low not in seen:
                seen.add(low)
                names.append(name)
                if len(names) >= limit:
                    break
    return names


def build_stt_hotwords(cfg, *, limit=None, window=None, repo_info=None):
    """Return deduplicated custom vocabulary, active repo terms, and app phrases for STT hotword biasing.

    Priority order: active tour terms > user explicit `[vocabulary].words` & replacements >
    active repo terms (capped at `repo_max_words`) > installed desktop app names.
    """
    vs = vocabulary_settings(cfg)
    _tour_fn = globals().get("active_orb_tour_stt_terms")
    tour_terms = _tour_fn() if callable(_tour_fn) else []
    if not vs["enabled"] and not tour_terms:
        return []
    user_terms = list(vs["words"]) + list(vs["replacements"].values()) if vs["enabled"] else []
    repo_terms = []
    if vs["enabled"] and vs["include_repo"] and vs["repo_max_words"] > 0:
        rinfo = repo_info if isinstance(repo_info, dict) else active_repo_vocab_info(cfg, window=window)
        repo_terms = list(rinfo.get("words") or [])[:vs["repo_max_words"]]
    app_terms = _vocab_app_names(cfg) if (vs["enabled"] and vs["include_apps"]) else []
    raw_terms = list(tour_terms) + user_terms + repo_terms + app_terms
    if limit is None:
        eff_limit = min(128, max(40, len(tour_terms) + len(user_terms) + vs["repo_max_words"] + (20 if vs["include_apps"] else 0)))
    else:
        eff_limit = max(1, int(limit))
    out, seen = [], set()
    for t in raw_terms:
        s = " ".join(str(t or "").split()).strip()
        low = s.lower()
        if s and len(s) <= 48 and low not in seen:
            seen.add(low)
            out.append(s)
            if len(out) >= eff_limit:
                break
    return out


def build_stt_hint(cfg, base_hint="", max_chars=None, *, window=None, repo_info=None):
    """Compose a concise Whisper initial_prompt combining `base_hint` with custom, repo, and app vocabulary."""
    vs = vocabulary_settings(cfg)
    base = " ".join(str(base_hint or "").split())
    _tour_fn = globals().get("active_orb_tour_stt_terms")
    tour_terms = _tour_fn() if callable(_tour_fn) else []
    if not vs["enabled"] and not tour_terms:
        return base
    limit = vs["max_hint_chars"] if max_chars is None else max(40, int(max_chars))
    terms, seen, base_low = [], set(), base.lower()
    raw_terms = list(tour_terms)
    if vs["enabled"]:
        repo_terms = []
        if vs["include_repo"] and vs["repo_max_words"] > 0:
            rinfo = repo_info if isinstance(repo_info, dict) else active_repo_vocab_info(cfg, window=window)
            repo_terms = list(rinfo.get("words") or [])[:vs["repo_max_words"]]
        raw_terms += (
            list(vs["words"])
            + list(vs["replacements"].values())
            + repo_terms
            + (_vocab_app_names(cfg) if vs["include_apps"] else [])
        )
    for t in raw_terms:
        s = " ".join(str(t or "").split())
        low = s.lower()
        if s and low not in seen and low not in base_low:
            seen.add(low)
            terms.append(s)
    if not terms:
        return base
    prefix = (base + " Vocabulary: ") if base else "Vocabulary: "
    if len(prefix) >= limit:
        return base[:limit]
    chosen, used = [], len(prefix)
    for term in terms:
        extra = (2 if chosen else 0) + len(term)
        if used + extra + 1 > limit:
            break
        chosen.append(term)
        used += extra
    return (prefix + ", ".join(chosen) + ".") if chosen else base


def apply_vocabulary(cfg, text, *, window=None, repo_info=None):
    """Apply deterministic custom-vocabulary replacements and canonical casing right after STT."""
    import re
    if not text or not isinstance(text, str):
        return text
    vs = vocabulary_settings(cfg)
    if not vs["enabled"]:
        return text

    def _sub_word(s, src, dst):
        pre = r"(?<!\w)" if re.match(r"\w", src[0]) else ""
        post = r"(?!\w)" if re.match(r"\w", src[-1]) else ""
        return re.sub(pre + re.escape(src) + post, lambda _m: dst, s, flags=re.IGNORECASE)

    out = text
    user_covered = set()
    for src in sorted(vs["replacements"], key=len, reverse=True):
        if src and vs["replacements"][src]:
            user_covered.add(src.lower())
            user_covered.add(vs["replacements"][src].lower())
            out = _sub_word(out, src, vs["replacements"][src])
    for word in sorted((w for w in vs["words"] if len(w) >= 3 and any(c.isupper() for c in w)), key=len, reverse=True):
        user_covered.add(word.lower())
        out = _sub_word(out, word, word)
    if vs["include_repo"] and vs["repo_max_words"] > 0:
        rv = _get_repo_vocab_module()
        if rv is not None:
            rinfo = repo_info if isinstance(repo_info, dict) else active_repo_vocab_info(cfg, window=window)
            canon = rinfo.get("canonical_terms") or ()
            if canon:
                out = rv.canonicalize_repo_terms(out, canon, skip_lower=user_covered)
    return out


def vocabulary_prompt_line(cfg):
    """Compact custom-vocabulary note appended to LLM routing instructions."""
    vs = vocabulary_settings(cfg)
    if not vs["enabled"]:
        return ""
    terms, seen = [], set()
    for w in list(vs["words"]) + list(vs["replacements"].values()):
        s = str(w).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            terms.append(s)
    return ("Custom vocabulary: " + ", ".join(terms[:40]) + ".") if terms else ""


# Router, LLM client pool, fast-path, and decide() live in fogg_core/router.py.


# ---------------------------------------------------------------- actions --

def resolve_args(route, raw):
    """Check the model's arguments. Returns (values for the command, values to show)."""
    values, shown = {}, {}
    for name, spec in arg_specs(route).items():
        v = raw.get(name)
        if v is None or v == "":
            if spec.get("optional"):
                values[name] = shown[name] = ""
                continue
            raise Problem(f"{route['name']}: no {name} given")
        if spec.get("type") == "integer":
            try:
                v = str(int(float(str(v).strip())))
            except ValueError:
                raise Problem(f"{route['name']}: {name} must be a number") from None
        v = str(v)
        shown[name] = v
        if "map" in spec:
            table = {str(k).lower(): str(val) for k, val in spec["map"].items()}
            if v.lower() not in table:
                raise Problem(f"{route['name']}: {name} cannot be '{v}'")
            v = table[v.lower()]
        values[name] = v
    return values, shown


def fill(template, values, heard):
    """Replace {name}, {name|url} and {heard} in one pass; anything else stays."""
    import re
    import urllib.parse

    def sub(m):
        name, how = m.group(1), m.group(2)
        if name == "heard":
            v = heard
        elif name in values:
            v = values[name]
        else:
            return m.group(0)
        return urllib.parse.quote(v, safe="") if how == "url" else v

    return re.sub(r"\{(\w+)(?:\|(\w+))?\}", sub, template)


# Typing, focus-return, and universal clipboard-paste helpers live in fogg_core/dictation.py.


def _is_fast_launcher_cmd(argv):
    """True for detached fire-and-forget GUI/agent launchers that only need a 30 ms fast-fail poll."""
    if not argv:
        return False
    base = os.path.basename(str(argv[0]))
    return base in ("uwsm-app", "gtk-launch", "xdg-open", "omarchy-agent-prompt") or base.startswith("omarchy-launch-")


def _hyprlua_dispatch_fallbacks(expr):
    """Return ordered fallback Hyprland dispatch args for Omarchy/Hyprlua expressions.

    Tries standalone Hyprland 0.57+ Lua (`hl.dsp.*`) before legacy Hyprlang dispatchers.
    """
    import re
    s = str(expr or "").strip()
    m_ws = re.fullmatch(r"o\.workspaces\.focus\(\s*(\d+)\s*\)", s)
    if m_ws:
        n = m_ws.group(1)
        return [[f"hl.dsp.focus({{ workspace = {n} }})"], ["workspace", n]]
    if s == "hl.dsp.window.close()":
        return [["killactive", ""]]
    m_cls = re.search(r'hl\.dsp\.window\.close\(\{\s*window\s*=\s*"([^"]+)"\s*\}\)', s)
    if m_cls:
        return [["closewindow", m_cls.group(1)]]
    if s.startswith("hl.dsp.window.fullscreen("):
        return [["fullscreen", "0"]]
    if s.startswith("hl.dsp.window.float("):
        return [["togglefloating", ""]]
    m_foc = re.search(r'hl\.dsp\.focus\(\{\s*window\s*=\s*"([^"]+)"\s*\}\)', s)
    if m_foc:
        return [["focuswindow", m_foc.group(1)]]
    return []


def _hyprlua_dispatch_fallback(expr):
    """Return the primary fallback dispatch args for a Hyprlua expression, or None."""
    fbs = _hyprlua_dispatch_fallbacks(expr)
    return fbs[0] if fbs else None


def _resolve_standalone_argv(argv, *, ensure_dirs=False):
    """Translate missing Omarchy-only route commands to standard Hyprland/Linux tools.

    Returns the original `argv` unchanged whenever `argv[0]` is already available on PATH.
    Returns a fallback argv list when `argv[0]` is missing and a standard equivalent is available,
    or None if no fallback binary exists on the system.
    """
    import shutil
    if not argv:
        return argv
    cmd0 = str(argv[0])
    if shutil.which(cmd0):
        return argv
    base = os.path.basename(cmd0)

    if base == "omarchy-audio-output-volume":
        change = str(argv[1] if len(argv) > 1 else "").strip().lower()
        is_placeholder = change.startswith("{") and change.endswith("}")
        if shutil.which("wpctl"):
            if change == "raise":
                return ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"]
            if change == "lower":
                return ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"]
            if change == "mute-toggle":
                return ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]
            if is_placeholder:
                return ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", change]
        if shutil.which("pactl"):
            if change == "raise":
                return ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+5%"]
            if change == "lower":
                return ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-5%"]
            if change == "mute-toggle":
                return ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"]
            if is_placeholder:
                return ["pactl", "set-sink-volume", "@DEFAULT_SINK@", change]
        return None

    if base == "omarchy-shell" and len(argv) >= 3 and str(argv[1]) == "media":
        act = str(argv[2]).strip()
        if shutil.which("playerctl"):
            mapping = {"playPause": "play-pause", "next": "next", "previous": "previous"}
            p_act = mapping.get(act, act.lower())
            return ["playerctl", p_act]
        return None

    if base == "omarchy-launch-browser":
        if shutil.which("xdg-open"):
            return ["xdg-open", *[str(a) for a in argv[1:]]]
        return None

    if base == "omarchy-launch-terminal":
        rest = [str(a) for a in argv[1:]]
        if shutil.which("xdg-terminal-exec"):
            return ["xdg-terminal-exec", "-e", *rest] if rest else ["xdg-terminal-exec"]
        for term, flag in (("foot", "-e"), ("ghostty", "-e"), ("kitty", "--"), ("alacritty", "-e"), ("wezterm", "start")):
            if shutil.which(term):
                if term == "wezterm":
                    return ([term, "start", "--", *rest] if rest else [term])
                return ([term, flag, *rest] if rest else [term])
        return None

    if base == "omarchy-capture-screenshot":
        what = str(argv[1] if len(argv) > 1 else "smart").strip().lower()
        if shutil.which("hyprshot"):
            mode = "output" if what == "fullscreen" else "region"
            return ["hyprshot", "-m", mode]
        if shutil.which("grim"):
            pics = os.path.expanduser("~/Pictures")
            if ensure_dirs:
                os.makedirs(pics, exist_ok=True)
            out_file = os.path.join(pics, f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}.png")
            return ["grim", out_file]
        return None

    if base == "omarchy-system-lock":
        for locker in (["hyprlock"], ["swaylock"], ["loginctl", "lock-session"]):
            if shutil.which(locker[0]):
                return locker
        return None

    if base == "omarchy-toggle-nightlight":
        if shutil.which("hyprsunset"):
            return ["bash", "-c", "pkill -x hyprsunset || hyprsunset -t 4000 >/dev/null 2>&1 &"]
        if shutil.which("gammastep"):
            return ["bash", "-c", "pkill -x gammastep || gammastep -O 4000 >/dev/null 2>&1 &"]
        return None

    if base == "uwsm-app" and len(argv) >= 3 and str(argv[1]) == "--":
        target = str(argv[2])
        extra = [str(a) for a in argv[3:]]
        if target.endswith(".desktop") and shutil.which("gtk-launch"):
            return ["gtk-launch", target, *extra]
        if shutil.which(target):
            return [target, *extra]
        if shutil.which("xdg-open"):
            return ["xdg-open", *(extra or [target])]
        return None

    return argv


def run_command(argv):
    """Start a route's command; report a failure if it dies right away."""
    import subprocess
    if argv and len(argv) >= 3 and os.path.basename(str(argv[0])) == "hyprctl" and argv[1] == "dispatch":
        raw_expr = " ".join(str(a) for a in argv[2:])
        fbs = _hyprlua_dispatch_fallbacks(raw_expr)
        out = _hypr_ipc("dispatch " + raw_expr)
        if out is not None:
            if out.strip().lower().startswith("ok"):
                return
            for fb in fbs:
                fb_expr = " ".join(p for p in fb if p)
                out2 = _hypr_ipc("dispatch " + fb_expr)
                if out2 is not None and out2.strip().lower().startswith("ok"):
                    return
            raise Problem("hyprctl failed")
        if fbs:
            candidates = [argv] + [["hyprctl", "dispatch", *[p for p in fb if p]] for fb in fbs]
            if not is_omarchy() and raw_expr.startswith("o."):
                candidates = candidates[1:] + candidates[:1]
            for cand in candidates:
                try:
                    r = subprocess.run(cand, capture_output=True, text=True, timeout=2)
                    if r.returncode == 0 and _hypr_reply_ok(r.stdout):
                        return
                except FileNotFoundError:
                    raise Problem(f"Command not found: {cand[0]}") from None
                except subprocess.SubprocessError:
                    continue
            raise Problem("hyprctl failed")
    else:
        resolved = _resolve_standalone_argv(argv, ensure_dirs=True)
        if resolved is None:
            raise Problem(f"Command not found: {argv[0]}")
        argv = resolved
    os.makedirs(STATE_DIR, exist_ok=True)
    try:
        with open(os.path.join(STATE_DIR, "commands.log"), "ab") as out:
            out.write(f"\n$ {argv}\n".encode())
            out.flush()
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True)
    except FileNotFoundError:
        raise Problem(f"Command not found: {argv[0]}") from None
    wait_s = 0.03 if _is_fast_launcher_cmd(argv) else 0.8
    try:
        if p.wait(timeout=wait_s) != 0:
            raise Problem(f"{os.path.basename(argv[0])} failed")
    except subprocess.TimeoutExpired:
        pass  # still running: a window that opened, a timer that waits


# ------------------------------------------------------------------ safety --

DELETION_SHELL_PATTERNS = (
    r"\brm\s+",
    r"\bunlink\s+",
    r"\bshred\s+",
    r"\brmdir\s+",
    r"\b(?:gio\s+trash|trash-put)\s+",
    r"\bgit\s+rm\s+",
    r"\bgit\s+clean\b[^\n]*-[a-zA-Z]*f",
    r"\bwipefs\b",
    r"\bmkfs(?:\.\w+)?\b",
    r"\bdrop\s+(?:table|database|schema)\b",
    r"\bdelete\s+from\b",
    r"\btruncate\b[^\n]*(?:-s\s*0\b|--size(?:=|\s+)0\b|table\b)",
)

DESTRUCTIVE_SHELL_PATTERNS = DELETION_SHELL_PATTERNS + (
    r"\btruncate\s+",
    r"\bsudo\s+",
    r"\bpkexec\s+",
    r"\bdoas\s+",
    r"\bdd\s+",
    r"\bfdisk\b",
    r"\bparted\b",
    r"\bcryptsetup\b",
    r">\s*/dev/",
    r"\b(?:reboot|shutdown|poweroff|halt)\b",
    r"\bsystemctl\b[^\n]*\b(?:reboot|poweroff|halt|stop|disable|mask)\b",
    r"\bgit\s+reset\s+--hard\b",
    r"\bgit\s+push\b[^\n]*(?:--force\b|--force-with-lease\b|-f\b)",
    r"\bgit\s+branch\s+-D\b",
    r"\bgit\s+checkout\s+--\s+\.",
    r"\b(?:pacman|yay|paru)\s+-[A-Za-z]*R",
    r"\b(?:apt|apt-get|dnf|yum)\s+(?:remove|purge|autoremove)\b",
    r"\bkill\s+-9\b",
    r"\b(?:killall|pkill)\b",
)

_DEL_SKIP = (
    r"(?!from\b|in\b|inside\b|within\b|on\b|into\b|out\b|to\b|"
    r"lines?\b|words?\b|paragraphs?\b|sections?\b|headings?\b|headers?\b|footers?\b|"
    r"bullets?\b|comments?\b|imports?\b|text\b|formatting\b|whitespace\b|spaces?\b|"
    r"blanks?\b|typos?\b|characters?\b)"
)

DELETION_TASK_PATTERNS = (
    rf"\b(?:delete|remove|erase|wipe|purge|destroy|shred|unlink|nuke|trash)\b(?:\s+{_DEL_SKIP}\S+){{0,4}}\s+\b"
    r"(?:file|files|folder|folders|directory|directories|dir|dirs|note|notes|document|documents|doc|docs|"
    r"data|database|databases|table|tables|record|records|entry|entries|vault|"
    r"image|images|photo|photos|screenshot|screenshots|video|videos|audio|"
    r"backup|backups|archive|archives|repo|repository|repositories|branch|branches|"
    r"log|logs|cache|history|config|configs|everything)\b",
    r"\b(?:delete|remove|erase|wipe|purge|destroy|shred|unlink|nuke|trash)\s+(?:the\s+|my\s+|that\s+|this\s+|all\s+)?(?:\/|~\/|\S+\.\w{1,6}\b)",
    r"\b(?:delete|erase|wipe|purge|destroy|shred|unlink|nuke|trash)\s+(?:it|them|all\s+of\s+(?:it|them)|everything)\b",
    r"\b(?:delete|erase|wipe|purge|destroy|shred|unlink|nuke|trash)\s+(?:that|this)(?:\s+(?:now|permanently|completely|please|for\s+me))?(?:\s*$|[.!?,;])",
    r"\b(?:move|send|put)\b(?:\s+(?!from\b|in\b|inside\b|within\b|into\b|to\b)\S+){0,4}\s+(?:to|into)\s+(?:the\s+)?trash\b",
    r"\b(?:wipe|erase|format)\s+(?:the\s+|my\s+|this\s+|that\s+)?(?:disk|drive|partition|ssd|hdd|usb|filesystem)\b",
)

CONFIRM_YES_PHRASES = frozenset({
    "yes", "yeah", "yep", "yup", "ya", "aye", "sure", "confirm", "confirmed",
    "go ahead", "do it", "proceed", "ok", "okay", "affirmative", "yes please",
    "yes do it", "yes go ahead", "yes confirm", "yes proceed", "please do",
    "go for it", "yes i am sure", "yes im sure", "yes i'm sure", "yes sure",
})

CONFIRM_YES_LEADS = frozenset({
    "yes", "yeah", "yep", "yup", "ya", "aye", "sure", "ok", "okay",
    "confirm", "confirmed", "affirmative",
})

CONFIRM_YES_LEAD_PHRASES = (
    "go ahead", "do it", "go for it", "please do", "proceed",
)

CONFIRM_NO_PHRASES = frozenset({
    "no", "nope", "nah", "cancel", "cancelled", "canceled", "stop", "abort",
    "never mind", "nevermind", "dont", "don't", "dont do it", "don't do it",
    "no thanks", "no cancel", "no stop", "negative", "forget it", "skip",
})

CONFIRM_NO_LEADS = frozenset({
    "no", "nope", "nah", "cancel", "cancelled", "canceled", "stop", "abort",
    "nevermind", "negative",
})

CONFIRM_NO_LEAD_PHRASES = (
    "never mind", "don't do", "dont do", "forget it",
)

CONFIRM_NEGATION_TOKENS = frozenset({
    "no", "not", "don't", "dont", "cancel", "cancelled", "canceled",
    "stop", "abort", "never", "nevermind", "nope", "nah", "wait",
})


def safety_settings(cfg):
    """Destructive-action spoken confirmation settings from [safety]."""
    s = cfg.get("safety", {}) if isinstance(cfg, dict) else {}
    h = cfg.get("harness", {}) if isinstance(cfg, dict) else {}
    return {
        "confirm_destructive": bool(s.get("confirm_destructive", bool(h.get("confirm_destructive", True)))),
        "confirm_timeout_s": max(5, min(180, int(s.get("confirm_timeout_s", 30)))),
        "confirm_routes": _as_str_list(s.get("confirm_routes", ["lock"]), lower=True),
        "confirm_actions": _as_str_list(s.get("confirm_actions", ["window:close", "desktop:idle"]), lower=True),
        "extra_patterns": _as_str_list(s.get("extra_patterns", [])),
    }


def _matches_any_pattern(text, patterns):
    import re
    if not text:
        return None
    for pat in patterns:
        try:
            if re.search(pat, text, re.IGNORECASE):
                return pat
        except re.error:
            continue
    return None


def _matches_destructive_shell(cfg, text):
    ss = safety_settings(cfg)
    return _matches_any_pattern(text, list(DESTRUCTIVE_SHELL_PATTERNS) + ss["extra_patterns"])


def _matches_deletion_shell(cfg, text):
    ss = safety_settings(cfg)
    return _matches_any_pattern(text, list(DELETION_SHELL_PATTERNS) + ss["extra_patterns"])


def _matches_destructive_task(cfg, text):
    ss = safety_settings(cfg)
    return _matches_any_pattern(
        text, list(DELETION_SHELL_PATTERNS) + list(DELETION_TASK_PATTERNS) + ss["extra_patterns"]
    )


def classify_risky_action(cfg, route, raw_args, heard, window=None):
    """Return {'reason', 'summary', 'prompt'} if `route` + `raw_args` is risky or
    destructive and requires a spoken 'yes' confirmation, else None."""
    ss = safety_settings(cfg)
    if not ss["confirm_destructive"]:
        return None
    name = str(route.get("name") or "").strip()
    name_low = name.lower()
    action = str(route.get("action") or "").strip().lower()
    raw_args = raw_args if isinstance(raw_args, dict) else {}
    win = window or {}

    def short(text, lim=62):
        clean = " ".join(str(text or "").split())
        return (clean[:lim - 1].rstrip() + "…") if len(clean) > lim else clean

    # 1) Explicit route flag (`confirm = true`) or listed in `[safety] confirm_routes`.
    if route.get("confirm") or name_low in ss["confirm_routes"]:
        if name_low == "lock":
            summary = "Lock the computer"
        else:
            lbl = route.get("label") or name.replace("_", " ").capitalize()
            summary = short(fill(lbl, raw_args, heard) if "{" in lbl else lbl)
        return {"reason": f"route:{name_low}", "summary": summary,
                "prompt": f"{summary}? Say yes to confirm."}

    # 1b) Stay Awake (`desktop` `idle`) suppresses automatic idle locking in Omarchy.
    # Enforced whenever `confirm_destructive` is on (including legacy retained configs
    # whose `confirm_actions` predates `desktop:idle`), while leaving read-only `status`,
    # explicit `allow-idle`/`off`, and toggles that turn an already-active Stay Awake off unblocked.
    if (action == "desktop" or name_low == "desktop") and str(raw_args.get("target") or "").strip().lower() == "idle":
        mode, _cmd, _lbl, disables_idle_lock = _desktop_idle_plan(raw_args.get("op"), raw_args.get("value"))
        if not disables_idle_lock:
            return None
        if mode == "toggle":
            summary = "Toggle Stay Awake (may disable idle locking)"
            prompt = "Toggle Stay Awake and possibly disable idle locking? Say yes to confirm."
        else:
            summary = "Enable Stay Awake (disable idle locking)"
            prompt = "Enable Stay Awake and disable idle locking? Say yes to confirm."
        return {"reason": "action:desktop:idle", "summary": summary, "prompt": prompt}

    # 2) Specific route:arg pairs in `[safety] confirm_actions` (e.g. `window:close`).
    for v in raw_args.values():
        val_low = str(v).strip().lower()
        key = f"{name_low}:{val_low}"
        alias_key = f"window:{val_low}" if name_low == "windows" else ""
        if key in ss["confirm_actions"] or (alias_key and alias_key in ss["confirm_actions"]):
            if name_low in ("window", "windows") and val_low == "close":
                qname = str(raw_args.get("query") or "").strip()
                wname = qname or str(win.get("class") or win.get("title") or "").strip()
                summary = f"Close {short(wname, 36)}" if wname else "Close the focused window"
            else:
                summary = f"{name.replace('_', ' ').capitalize()} ({v})"
            return {"reason": f"action:{key}", "summary": summary,
                    "prompt": f"{summary}? Say yes to confirm."}

    # 3) Terminal route with destructive shell commands.
    if name_low == "terminal":
        cmd = str(raw_args.get("command") or "").strip()
        if _matches_destructive_shell(cfg, cmd):
            summary = f"Run {short(cmd, 52)}"
            return {"reason": "destructive_shell", "summary": summary,
                    "prompt": f"{summary}? Say yes to confirm."}

    # 4) Voice harness route requesting an actual deletion (files, notes, data).
    if action == "harness":
        if not harness_settings(cfg)["confirm_destructive"]:
            return None
        eff_args = _fill_action_arg_fallbacks(route, raw_args, heard)
        task = str(eff_args.get("task") or heard or "").strip()
        combined = f"{task}\n{heard or ''}".strip()
        if _matches_destructive_task(cfg, combined):
            summary = short(heard or task, 68)
            return {"reason": "destructive_harness", "summary": summary,
                    "prompt": f"Confirm: {summary}? Say yes to go ahead."}

    return None


def classify_confirmation_reply(text, wake_words=None):
    """Classify a spoken reply to a pending confirmation as 'yes', 'no', or 'other'."""
    import re
    s = str(text or "").strip()
    if not s:
        return "other"
    if wake_words:
        _, rest = split_wake(s, wake_pattern(wake_words))
        if rest:
            s = rest
    raw_stripped = s.strip()
    norm = re.sub(r"[^\w\s']", " ", raw_stripped.lower())
    norm = " ".join(norm.split()).strip("'")
    if not norm:
        return "other"
    if norm in CONFIRM_YES_PHRASES:
        return "yes"
    if norm in CONFIRM_NO_PHRASES:
        return "no"
    # Accept leading yes/no replies of any length (e.g. "yes, delete that note" or "no, don't delete it").
    tokens = norm.split()
    if tokens[0] in CONFIRM_NO_LEADS or any(norm == p or norm.startswith(p + " ") for p in CONFIRM_NO_LEAD_PHRASES):
        return "no"
    if not raw_stripped.endswith("?"):
        rest_tokens = None
        if tokens[0] in CONFIRM_YES_LEADS:
            rest_tokens = tokens[1:]
        else:
            for phrase in CONFIRM_YES_LEAD_PHRASES:
                if norm == phrase or norm.startswith(phrase + " "):
                    rest_tokens = norm[len(phrase):].split()
                    break
        if rest_tokens is not None and not any(t in CONFIRM_NEGATION_TOKENS for t in rest_tokens):
            return "yes"
    return "other"


def pending_confirm_path():
    return os.path.join(RUN, "pending_confirm.json")


def clear_pending_confirmation():
    try:
        os.unlink(pending_confirm_path())
    except OSError:
        pass


def load_pending_confirmation(cfg=None):
    """Return active pending confirmation dict if unexpired, else None."""
    p = pending_confirm_path()
    try:
        os.lstat(p)
    except OSError:
        return None
    data = _read_private_json_nofollow(p, default=None)
    if not isinstance(data, dict) or not data.get("calls") or time.time() > float(data.get("expires_at") or 0):
        clear_pending_confirmation()
        return None
    return data


def consume_pending_confirmation(cfg=None):
    """Atomically read and consume active pending confirmation dict if unexpired, else None."""
    p = pending_confirm_path()
    try:
        os.lstat(p)
    except OSError:
        return None
    try:
        _ensure_private_dir(os.path.dirname(os.path.abspath(p)))
    except OSError:
        return None
    with locked("pending_confirm.lock"):
        data = _read_private_json_nofollow(p, default=None)
        try:
            os.unlink(p)
        except OSError:
            pass
    if not isinstance(data, dict) or not data.get("calls") or time.time() > float(data.get("expires_at") or 0):
        clear_pending_confirmation()
        return None
    return data


def save_pending_confirmation(cfg, calls, heard, window, risk):
    """Persist pending destructive call(s) in runtime dir until spoken yes/no or expiry."""
    ss = safety_settings(cfg)
    now_t = time.time()
    payload = {
        "created_at": now_t,
        "expires_at": now_t + ss["confirm_timeout_s"],
        "timeout_s": ss["confirm_timeout_s"],
        "calls": [[name, args] for name, args in calls],
        "heard": heard,
        "window": window or {},
        "prompt": risk["prompt"],
        "summary": risk["summary"],
        "reason": risk["reason"],
    }
    if isinstance(risk, dict) and risk.get("plan_id"):
        payload["plan_id"] = str(risk["plan_id"]).strip()
    p = pending_confirm_path()
    _ensure_private_dir(os.path.dirname(os.path.abspath(p)))
    with locked("pending_confirm.lock"):
        _write_private_json_atomic(p, payload, mode=0o600)
    return payload


def _said_line(cfg, heard):
    return (heard if cfg.get("overlay", {}).get("show_heard", True) else "") or None


def perform(cfg, route, raw_args, heard, dry=False, target=None, window=None,
            history="", stop=None, abort_check=None, on_answer_delta=None, confirmed=False,
            turn_facts=None):
    """Carry out one decision. Returns {'label', 'kind'} for the spark."""
    name, action = route["name"], route.get("action")
    effective_args = _fill_action_arg_fallbacks(route, raw_args, heard)
    values, shown = resolve_args(route, effective_args)
    val = lambda k, d="": (values.get(k) or d).strip()
    label = fill(route.get("label", "" if action in ("type", "none") else name.replace("_", " ").capitalize()), shown, heard)
    result = {"label": (label[:89].rstrip() + "…") if len(label) > 90 else label, "kind": "action"}
    win = window or target

    if action == "type":
        text = values.get("text") or (heard + cfg.get("typing", {}).get("append", ""))
        result["typed"] = text
        if not dry:
            type_text(cfg, text, target)
    elif action == "answer":
        result.update(kind="answer", label=values.get("text") or "")
    elif action == "logs":
        source, query, since, q_text = val("source", "auto").lower(), val("query"), val("since"), val("question", heard)
        if dry:
            inferred = _infer_log_sources(source, query, q_text, win, cfg=cfg)
            result.update(kind="answer", label=f"Would inspect {', '.join(inferred)} logs" + (f" for {query}" if query else ""), log_sources=inferred)
        else:
            overlay("thinking", text=_logs_status_label(source, query), kind="command", heard=_said_line(cfg, heard))
            bundle = collect_logs(cfg, source=source, query=query, since=since, question_text=q_text, window=win)
            summary, _ = summarize_logs(cfg, bundle, heard=heard, question_text=q_text, window=win, history=history, stop=stop, on_delta=on_answer_delta)
            result.update(_ans(summary, log_sources=bundle["sources"]))
    elif action == "vision":
        if not vision_enabled(cfg):
            raise Problem("Screen vision is disabled")
        scope = _normalize_vision_scope(values.get("scope"), vision_settings(cfg)["default_scope"])
        q_text, out_mode = val("question", heard), val("output", "answer").lower()
        out_mode = out_mode if out_mode in ("answer", "copy", "type") else "answer"
        if dry:
            verb = {"answer": "answer", "copy": "copy draft to clipboard", "type": "type draft"}[out_mode]
            result.update(kind="answer" if out_mode == "answer" else "action",
                          label=f"Would look at {scope} and {verb}: {q_text}", vision_scope=scope, vision_output=out_mode)
        else:
            overlay("thinking", text=_vision_status_label(scope), kind="command", heard=_said_line(cfg, heard))
            cap = capture_screen(cfg, scope=scope, window=win)
            vmeta = {"vision_scope": cap["scope"], "vision_output": out_mode, "vision_ms": cap["capture_ms"], "vision_bytes": cap["bytes"]}
            if out_mode == "answer":
                ans, _ = ask_vision(cfg, cap, heard=heard, question_text=q_text, window=cap.get("window") or win,
                                    history=history, stop=stop, on_delta=on_answer_delta)
                result.update(_ans(ans, **vmeta))
            else:
                draft, _ = draft_from_vision(cfg, cap, heard=heard, question_text=q_text, window=cap.get("window") or win, history=history, stop=stop)
                if out_mode == "copy":
                    write_clipboard(draft)
                    result.update(_act("Copied", copied=draft, **vmeta))
                else:
                    type_text(cfg, draft, target)
                    result.update(_act("Typed", typed=draft, silent=True, **vmeta))
    elif action == "clipboard":
        if not clipboard_enabled(cfg):
            raise Problem("Clipboard skill is disabled")
        mode, source, task, lit = val("mode", "ask").lower(), val("source", "auto").lower(), val("task"), val("text")
        is_last_heard = (source in _LAST_HEARD_SOURCES
                         or (source == "auto" and mode in ("copy", "type", "read", "ask") and not lit
                             and _wants_last_heard(heard, task)))
        is_last_reply = (not is_last_heard and (
            source in _LAST_REPLY_SOURCES
            or (source == "auto" and mode in ("copy", "type") and not lit
                and (_wants_last_reply(heard, task) or (mode == "copy" and not task)))
        ))
        instant_copy = (mode == "copy" and bool(lit) and not task) or (
            (is_last_reply or is_last_heard) and mode in ("copy", "type") and _is_verbatim_copy_task(task)
        )
        if not dry and not instant_copy and mode in ("ask", "copy", "type"):
            think_msg = ("Reading last transcription…" if is_last_heard
                         else "Reading last reply…" if is_last_reply
                         else "Reading selection…" if source == "selection"
                         else "Reading clipboard…")
            overlay("thinking", text=think_msg, kind="command", heard=_said_line(cfg, heard))
        result.update(clipboard_run(cfg, mode=mode, source=source, task=task, text=lit, heard=heard, window=win,
                                    history=history, target=target, dry=dry, stop=stop, on_delta=on_answer_delta if mode == "ask" else None))
    elif action == "web_answer":
        if not web_enabled(cfg):
            raise Problem("Web lookup is disabled")
        query, kind, loc = val("query", heard), val("kind", "auto").lower(), val("location")
        is_wx = kind == "weather" or _looks_like_weather(query, loc)
        if dry:
            tag = f"weather ({loc or 'local'})" if is_wx else query
            result.update(kind="answer", label=f"Would look up {tag}", web_query=query)
        else:
            overlay("thinking", text="Checking weather…" if is_wx else "Looking that up…", kind="command", heard=_said_line(cfg, heard))
            ans, meta = web_lookup(cfg, query=query, kind=kind, location=loc, heard=heard, history=history, stop=stop, on_delta=on_answer_delta)
            result.update(_ans(ans, web_source=meta.get("source") or "web"))
    elif action == "windows":
        ws_val = values.get("workspace")
        result.update(windows_run(cfg, op=val("op", "focus").lower(), query=val("query"),
                                  workspace=int(ws_val) if str(ws_val or "").strip().isdigit() else None,
                                  silent=val("silent").lower() in ("true", "yes", "1"), window=win, dry=dry))
    elif action == "watch":
        if not watch_enabled(cfg):
            raise Problem("Background watchers are disabled")
        result.update(watch_run(cfg, op=val("op", "start").lower(), kind=val("kind", "process").lower(),
                                target=val("target"), when=val("when").lower(), label=val("label"), dry=dry))
    elif action == "device":
        result.update(device_run(cfg, control=val("control").lower(), action=val("action").lower(),
                                 target=val("target"), dry=dry, window=win))
    elif action == "notes":
        result.update(notes_run(cfg, op=val("op", "add").lower(), text=val("text"), query=val("query"), tag=val("tag"), dry=dry))
    elif action == "timer":
        result.update(timer_run(cfg, op=val("op", "start").lower(), duration=val("duration"), label=val("label"), dry=dry))
    elif action == "hud":
        result.update(hud_run(cfg, op=val("op", "status").lower(), position=val("position"),
                              value=val("value"), target=val("target"), text=val("text"), dry=dry))
    elif action == "overlay_style":
        result.update(overlay_style_run(cfg, op=val("op", "set").lower(), style=val("style"), target=val("target"), dry=dry))
    elif action == "model":
        result.update(model_run(cfg, op=val("op"), provider=val("provider"),
                                model=val("model"), target=val("target"), dry=dry,
                                turn_facts=turn_facts))
    elif action == "harness":
        if not harness_enabled(cfg):
            raise Problem("Voice harness is disabled")
        task = val("task", heard)
        if dry:
            result.update(kind="answer", label=f"Would run voice harness: {task}", harness_task=task)
        else:
            said_line = _said_line(cfg, heard)
            def on_progress(s, *, task_id="", vibe="", state="running"):
                if read("recording"):
                    return
                extra = {}
                if task_id:
                    extra["task_id"] = task_id
                if vibe:
                    extra["vibe"] = vibe
                if state == "waiting_user":
                    extra["confirm"] = True
                overlay("thinking", text=s, kind="command", heard=said_line, **extra)
            on_progress("Working on it…")
            new_sess = val("new_session").lower() in ("true", "yes", "1", "new")
            slot_arg = val("slot_id")
            slot_kw = {"slot_id": slot_arg} if slot_arg else {}
            if harness_run is _HARNESS_RUN_ORIG and _window_snapshot is _WINDOW_SNAPSHOT_ORIG:
                res = harness_start_and_wait(
                    cfg, task=task, heard=heard, window=win or {}, history=history,
                    new_session=new_sess, stop=stop, abort_check=abort_check,
                    on_progress=on_progress, on_delta=on_answer_delta, confirmed=confirmed,
                    **slot_kw,
                )
            else:
                res = harness_run(cfg, task=task, heard=heard, window=win or {}, history=history,
                                  new_session=new_sess, stop=stop, on_progress=on_progress,
                                  on_delta=on_answer_delta, confirmed=confirmed, **slot_kw)
            hmeta = {"harness_task": task, "harness_tools": res.get("tools") or [],
                     "harness_session": res.get("session_id") or "",
                     **({"harness_backend": res["backend"]} if res.get("backend") else {}),
                     **({"t3_thread_id": res["t3_thread_id"]} if res.get("t3_thread_id") else {}),
                     **({"t3_link": res["t3_link"]} if res.get("t3_link") else {}),
                     **({"harness_slot": res["slot_id"]} if res.get("slot_id") else {})}
            if res.get("silent") or not (res.get("answer") or "").strip():
                result.update(_act("", silent=True, **hmeta))
            else:
                result.update(_ans(res["answer"], **hmeta))
    elif action == "task":
        result.update(task_run(cfg, op=val("op", "list").lower(), target=val("target"),
                               value=val("value"), message=val("message"), dry=dry))
    elif action == "t3_connect":
        result.update(t3_connect_offer_run(cfg, dry=dry))
    elif action == "memory":
        result.update(memory_run(cfg, op=val("op", "status").lower(), query=val("query"), target=val("target"), dry=dry))
    elif action == "evolve":
        if not self_improve_enabled(cfg):
            raise Problem("Self-improvement mode is disabled")
        ev_op = str(values.get("op") or "").strip().lower()
        req_text = val("request", heard)
        want_new, title = _wants_new_evolve_thread(heard, req_text, explicit=values.get("new_thread")), val("title")
        if ev_op == "status":
            if dry:
                reply = "Would check the active T3 Code upgrade status."
                result.update(kind="answer", label=reply, answer=reply, evolve_op="status")
            else:
                st = evolve_thread_status(cfg, check_live=True)
                if st.get("active"):
                    cnt = int(st.get("active_count") or 1)
                    lbl = f'"{st["title"]}"' if st.get("title") else "an upgrade"
                    reply = (
                        f"T3 Code is currently running {lbl}."
                        if cnt <= 1
                        else f"T3 Code has {cnt} upgrades running, including {lbl}."
                    )
                elif st.get("thread_id"):
                    lbl = f'"{st["title"]}"' if st.get("title") else "The last T3 Code upgrade"
                    reply = f"{lbl} is {st.get('status') or 'idle'}."
                else:
                    reply = "No T3 Code upgrade is currently running."
                result.update(kind="answer", label=reply, answer=reply, evolve_op="status", evolve_status=st)
        elif _is_evolve_cancel_intent(heard, req_text, op=ev_op, new_thread=want_new):
            import re as _re
            scope = str(values.get("scope") or "").strip().lower()
            cancel_all = (scope == "all") or bool(_re.search(
                r"\ball\s+(?:(?:running|active|pending|queued|open)\s+)*(?:t3(?:\s+code)?\s+)?(?:upgrades?|tasks?|commands?|threads?|runs?|jobs?)\b",
                f"{heard or ''} {req_text or ''}",
                flags=_re.I,
            ))
            if dry:
                reply = "Would stop all running T3 Code upgrades." if cancel_all else "Would stop the running T3 Code upgrade."
                result.update(kind="answer", label=reply, answer=reply, evolve_op="cancel", evolve_cancel_all=cancel_all)
            else:
                cres = evolve_cancel(cfg, cancel_all=cancel_all)
                if not cres.get("ok"):
                    raise Problem(cres.get("message") or cres.get("error") or "Could not cancel T3 Code upgrade")
                reply = cres.get("message") or "Stopped the T3 Code upgrade."
                result.update(
                    kind="answer", label=reply, answer=reply, evolve_op="cancel",
                    evolve_cancel={
                        "cancelled": bool(cres.get("cancelled")),
                        "active_stopped": int(cres.get("active_stopped") or 0),
                        "queued_cancelled": int(cres.get("queued_cancelled") or 0),
                        "thread_ids": [t.get("thread_id") for t in (cres.get("threads") or []) if isinstance(t, dict) and t.get("thread_id")],
                    },
                )
        else:
            si = self_improve_settings(cfg)
            t3s = t3_code_status(cfg, check_running=True)
            fb_enabled = si["fallback"] == "terminal"
            t3_ready = bool(t3s["cli_installed"] and t3s["running"])
            if not t3s["cli_installed"] and not (fb_enabled and t3s["fallback_ready"]):
                if not fb_enabled:
                    reply = "T3 Code isn't installed and terminal fallback is off. Install T3 Code or enable terminal fallback in Settings."
                elif t3s["fallback_terminal"]:
                    reply = "Self-upgrades need T3 Code or a coding CLI like Claude or Codex. Install one or set agent_command in config."
                else:
                    reply = "Self-upgrades need T3 Code or a terminal with a coding CLI installed."
                result.update(kind="answer", label=reply, answer=reply, evolve_request=req_text, evolve_unavailable=True)
            else:
                if t3_ready or (t3s["cli_installed"] and not (fb_enabled and t3s["fallback_ready"])):
                    reply = val("reply", "Got it — sending that upgrade to T3 Code. I'll let you know once it's live.")
                else:
                    term_name = t3s["fallback_terminal"] or "your terminal"
                    reply = (
                        f"T3 Code isn't running — opening that upgrade in {term_name}."
                        if t3s["installed"]
                        else f"Opening that upgrade in {term_name}."
                    )
                want_logs = str(values.get("include_logs") or "").strip().lower() in ("yes", "true", "1")
                result.update(kind="answer", label=reply, evolve_request=req_text,
                              **({"evolve_new_thread": True} if want_new else {}),
                              **({"evolve_title": title} if title else {}),
                              **({"evolve_include_logs": True} if want_logs else {}))
                if not dry:
                    evolve_enqueue(cfg, request=req_text, heard=heard, window=win or {},
                                   new_thread=want_new, title=title, include_logs=want_logs)
    elif action == "learn":
        if not self_improve_enabled(cfg):
            raise Problem("Self-improvement mode is disabled")
        op, rule = (values.get("op") or "add").strip().lower(), val("rule")
        if op == "list":
            rules = learned_rules(cfg)
            reply = ("Saved: " + "; ".join(rules)) if rules else "No learned preferences saved."
            result.update(kind="answer", label=reply, answer=reply, learned={"op": "list", "rule": rule, "count": len(rules)})
        elif op == "clear":
            had = len(learned_rules(cfg))
            if not dry:
                learned_apply(cfg, "clear", "")
            default_reply = "Cleared learned preferences." if had else "Learned preferences are already empty."
            reply = val("reply") or default_reply
            result.update(kind="answer", label=reply, answer=reply, learned={"op": "clear", "rule": rule, "cleared": had})
        else:
            default_reply = "Got it, I'll remember that." if op == "add" else "Updated my learned rules."
            reply = val("reply") or default_reply
            if not dry:
                learned_apply(cfg, op, rule)
            result.update(kind="answer", label=reply, answer=reply, learned={"op": op, "rule": rule})
    elif action == "launch":
        app = find_app(desktop_apps(), values.get("name", ""))
        if not app:
            raise Problem(f"No app called {values.get('name')}")
        if _app_matches_window(app, win):
            result.update(_ans(f"{app['name']} is already open."))
        else:
            result.update(label=fill(route.get("label", "Opening {name}"), {"name": app["name"]}, heard), command=open_command(app))
            if not dry:
                run_command(result["command"])
    elif action == "open_folder":
        target_q = val("path")
        folder = find_folder(user_folders(), target_q, window=win)
        if not folder:
            raise Problem(f"No folder found for {target_q}")
        result.update(
            label=fill(
                route.get("label", "Opening {name}"),
                {"name": folder["name"], "path": folder["path"]},
                heard,
            ),
            command=open_folder_command(folder["path"]),
            folder=folder["path"],
        )
        if not dry:
            run_command(result["command"])
    elif action == "stay":
        if values.get("state", "on") == "on":
            if not dry:
                if not listener_alive():
                    raise Problem("The wake word is off, so Fogg cannot stay")
                write("stay")
            result["label"] = 'Staying · say "that\'s all" to end'
        else:
            if not dry:
                remove("stay")
                remove("followup")
            result["label"] = "Okay · call me by name"
    elif action == "voice":
        result.update(voice_run(cfg, state=val("state"), speed=val("speed"),
                                speaker=val("speaker"), pause=val("pause"),
                                backend=val("backend"), dry=dry))
    elif action == "gpu_idle_timeout":
        result.update(gpu_idle_timeout_run(cfg, op=val("op"), duration=values.get("duration"), dry=dry))
    elif action == "fast_path":
        result.update(fast_path_run(cfg, state=val("state"), dry=dry))
    elif action == "activation_key":
        result.update(activation_key_run(cfg, op=val("op"), value=val("value"), dry=dry))
    elif action == "dictation":
        result.update(dictation_run(cfg, op=val("op"), value=val("value"), dry=dry))
    elif action == "talkback":
        result.update(talkback_run(cfg, state=val("state"), seconds=val("seconds"), dry=dry))
    elif action == "followup_window":
        result.update(followup_window_run(cfg, op=val("op"), seconds=val("seconds"), dry=dry))
    elif action == "caption_bubble":
        result.update(caption_bubble_run(cfg, mode=val("mode"), dry=dry))
    elif action == "tray_icon":
        result.update(tray_icon_run(cfg, style=val("style"), dry=dry))
    elif action == "barge_in":
        result.update(barge_in_run(cfg, state=val("state"), dry=dry))
    elif action == "media_check":
        result.update(media_check_run(cfg, state=val("state"), dry=dry))
    elif action == "audio_enhance":
        result.update(audio_enhance_run(cfg, target=val("target"), op=val("op"), value=val("value"), dry=dry))
    elif action == "music_player":
        result.update(music_player_run(cfg, op=val("op"), player=val("player"), dry=dry))
    elif action == "bug_report":
        result.update(bug_report_run(cfg, op=val("op"), notes=val("notes"),
                                     target=val("target"), bug_id=val("bug_id"), dry=dry))
    elif action == "setup_wizard":
        result.update(setup_wizard_run(cfg, command=val("command"), target=val("target"),
                                       dry=dry, source="voice", window=window))
    elif action == "desktop":
        result.update(desktop_run(cfg, target=val("target"), op=val("op"), value=val("value"),
                                  dry=dry, confirmed=confirmed))
    elif action == "none":
        result["kind"] = "none"
    elif "run" in route:
        result["command"] = expand([fill(part, values, heard) for part in route["run"]])
        if not dry:
            run_command(result["command"])
    else:
        raise Problem(f"Route {name} has neither run nor action")
    if route.get("silent") and result.get("kind") != "answer":
        result["silent"] = True
    return result


_STATELESS_ROUTES = frozenset((
    "answer",
    "type",
    "open_app",
    "open_folder",
    "open_url",
    "web_search",
    "agent",
    "terminal",
    "volume",
    "media",
    "screenshot",
    "workspace",
    "window",
    "windows",
    "nightlight",
    "lock",
    "device",
    "desktop",
    "clipboard",
    "vision",
    "web_answer",
    "logs",
    "ignore",
))

_STATELESS_ACTIONS = frozenset((
    "answer",
    "type",
    "launch",
    "open_folder",
    "windows",
    "device",
    "desktop",
    "clipboard",
    "vision",
    "web_answer",
    "logs",
    "none",
))


def _turn_state_changed(done, routes=None):
    """True when any executed route may mutate Fogg settings/tasks/memory/notes/timer/t3/harness/wizard/tour."""
    if not done:
        return False
    routes = routes or {}
    for entry in done:
        if not isinstance(entry, dict):
            return True
        if entry.get("error") or entry.get("voice_toggle") or entry.get("model_switched"):
            return True
        if entry.get("bug_report_id") or entry.get("harness_task") or entry.get("t3_thread_id"):
            return True
        rname = str(entry.get("route") or "")
        if rname in _STATELESS_ROUTES:
            continue
        robj = routes.get(rname) if isinstance(routes, dict) else None
        action = str((robj or {}).get("action") or "")
        if action and action in _STATELESS_ACTIONS:
            continue
        return True
    return False


def _deliver_answer(cfg, event, answer, said_line, *, voice_stream=None,
                    hold_ms=None, confirm=False, by_voice=False, bug_id=None,
                    spark=None, state_changed=None):
    """Speak `answer` aloud (if enabled) or show it on the overlay."""
    record_last_reply(answer, heard=event.get("heard", ""), source="answer")
    spoken = None
    if voice_stream is not None:
        voice_stream.finish(answer)
        try:
            spoken = voice_stream.wait()
        except (Problem, OSError) as e:
            event["voice_error"] = str(e)
    elif not read("recording") and voice_enabled(cfg):
        if spark is not None:
            spark.close()
        try:
            if by_voice:
                with audio_paused(cfg, "fogg-speak"):
                    spoken = speak_answer(cfg, answer, heard=said_line, bug_id=bug_id)
            else:
                spoken = speak_answer(cfg, answer, heard=said_line, bug_id=bug_id)
        except (Problem, OSError) as e:
            event["voice_error"] = str(e)
    if spoken:
        event.update(spoken)
        if spoken.get("barged_in"):
            if voice_stream is None:
                event["displayed_in_full"] = True
            elif voice_stream.show_overlay and voice_stream.shown_text.strip() == (answer or "").strip():
                event["displayed_in_full"] = True
        if "voice_error" in spoken:
            _emit_overlay("done", spark=spark, text=answer, kind="answer", heard=said_line,
                          hold=hold_ms if hold_ms is not None else reading_ms(cfg, answer),
                          confirm=confirm or None, bug_id=bug_id or None,
                          state_changed=state_changed)
    else:
        _emit_overlay("done", spark=spark, text=answer, kind="answer", heard=said_line,
                      hold=hold_ms if hold_ms is not None else reading_ms(cfg, answer),
                      confirm=confirm or None, bug_id=bug_id or None,
                      state_changed=state_changed)
        if by_voice:
            cue(cfg, "done")


def handle(cfg, heard, dry=False, facts=None, window=None, brain=None, taken_back=None,
           abort_check=None, confirmed=False, spark=None, skip_fast_path=False):
    """Route what was heard and carry it out. Returns the log entry."""
    facts = dict(facts or {})
    o, sp = cfg.get("overlay", {}), speech_settings(cfg)
    routes = routes_of(cfg)
    window = window or focused_window()
    heard = apply_vocabulary(cfg, heard)
    said_line = (heard if o.get("show_heard", True) else "") or None
    if not dry and not read("recording"):
        _emit_overlay("thinking", spark=spark, text=heard if o.get("show_heard", True) else "",
                      dedupe_thinking=True)

    calls, exec_heard, exec_window = None, heard, window
    confirmed_all = bool(confirmed)
    confirmed_head_only = False
    confirm_pending, confirm_timeout_s = False, 0
    if not dry and not confirmed:
        pending = consume_pending_confirmation(cfg)
        if pending:
            wake_words = cfg.get("wake", {}).get("words", ["fogg", "fog"])
            reply_kind = classify_confirmation_reply(heard, wake_words)
            is_bug_offer = pending.get("reason") == "bug_report"
            is_t3_offer = pending.get("reason") == "t3_connect"
            if is_bug_offer and reply_kind == "other":
                reply_kind = _classify_bug_offer_reply(heard, wake_words)
            if reply_kind in ("yes", "no", "t3") and brain:
                _close_brain_safe(brain, wait=False)
                brain = None
            if reply_kind in ("yes", "t3"):
                if is_bug_offer and reply_kind == "t3":
                    p_args = (pending.get("calls") or [["bug_report", {}]])[0][1]
                    bid = str((p_args if isinstance(p_args, dict) else {}).get("bug_id") or "")
                    calls = [("bug_report", {"op": "t3", "bug_id": bid})]
                    confirmed_head_only = True
                else:
                    raw_pending = list(pending.get("calls") or ())
                    # Confirmation only covers index 0 (the exact action described by the
                    # prompt); refuse to shift confirmation onto a later call if head vanished.
                    first_ok = bool(
                        raw_pending
                        and isinstance(raw_pending[0], (list, tuple))
                        and len(raw_pending[0]) >= 2
                        and isinstance(raw_pending[0][0], str)
                        and (raw_pending[0][0] in routes or raw_pending[0][0] in ("bug_report", "t3_connect"))
                    )
                    if first_ok:
                        calls = [
                            (c[0], c[1] if isinstance(c[1], dict) else {})
                            for c in raw_pending
                            if isinstance(c, (list, tuple)) and len(c) >= 2 and isinstance(c[0], str)
                            and (c[0] in routes or c[0] in ("bug_report", "t3_connect"))
                        ]
                        confirmed_head_only = True
                if calls:
                    exec_heard = str(pending.get("heard") or heard)
                    exec_window = pending.get("window") or window
                    facts.update(confirmed_action=True, model_ms=0)
            elif reply_kind == "no":
                if is_t3_offer:
                    _t3_mark_offer_state("declined", offered=True)
                event = {"heard": heard, "window": window, "did": [], "confirmation_cancelled": True,
                         "model_ms": 0, **facts}
                no_reply = (
                    "Okay, I'll keep running tasks locally." if is_t3_offer
                    else ("Okay." if is_bug_offer else "Cancelled.")
                )
                _deliver_answer(cfg, event, no_reply, said_line,
                                hold_ms=1400 if is_t3_offer else 1200,
                                by_voice=bool(facts.get("wake")),
                                spark=spark, state_changed=bool(is_t3_offer))
                log_event(**event)
                return event
            else:
                facts["confirmation_abandoned"] = True

    voice_stream, committed = None, False
    want_voice_stream = (not dry) and voice_enabled(cfg) and voice_is_streaming(cfg)
    want_reply_stream = (not dry) and sp["stream_replies"]
    last_stream_ui = [0.0]

    def _make_delta_cb(stream_obj, check_commit=False):
        def _cb(chunk):
            nonlocal voice_stream, committed
            pieces = stream_obj.feed(chunk)
            if stream_obj.text and not getattr(stream_obj, "aborted", False):
                if want_reply_stream and (voice_stream is None or voice_stream.failed) and not read("recording"):
                    now_t = time.monotonic()
                    if now_t - last_stream_ui[0] >= 0.04:
                        last_stream_ui[0] = now_t
                        _emit_overlay("streaming", spark=spark, text=stream_obj.text, heard=said_line)
            if not pieces or not want_voice_stream or (voice_stream is not None and voice_stream.failed):
                return
            if voice_stream is None:
                if read("recording"):
                    if hasattr(stream_obj, "aborted"):
                        stream_obj.aborted = True
                    return
                if check_commit:
                    if taken_back and taken_back(final=True):
                        raise TalkedOn()
                    committed = True
                if spark is not None:
                    spark.close()
                voice_stream = VoiceStream(cfg, heard=said_line, hold_audio=bool(facts.get("wake")))
            for piece in pieces:
                voice_stream.push(piece, stream_obj.text)
        return _cb

    on_delta = _make_delta_cb(AnswerStream(stream_clauses=sp["stream_clauses"]), check_commit=True) \
        if (calls is None and (want_voice_stream or want_reply_stream)) else None

    history_loaded = False
    history = ""

    def _get_history():
        nonlocal history, history_loaded
        if not history_loaded:
            history = recent_exchanges(cfg)
            history_loaded = True
        return history

    def _stop_or_barged(final=False):
        if voice_stream is not None and voice_stream.barged_in:
            return True
        return bool(taken_back and taken_back(final=final))

    def _finish_barged_turn(partial_text=""):
        spoken = None
        if voice_stream is not None:
            try:
                spoken = voice_stream.wait()
            except (Problem, OSError):
                spoken = {"spoken": True, "barged_in": True}
        ans_text = (partial_text or (voice_stream._display() if voice_stream is not None else "") or "").strip()
        ev_did = [{"route": "answer", "args": {"text": ans_text}}] if ans_text else []
        event = {"heard": heard, "window": window, "did": ev_did, **facts}
        if spoken:
            event.update(spoken)
        else:
            event["barged_in"] = True
        log_event(**event)
        return event

    if calls is None and not dry:
        wiz_hit = _match_live_wizard_fast_path(cfg, heard, window=window)
        if wiz_hit is not None:
            wcmd, wtgt = wiz_hit
            if "setup_wizard" not in routes:
                routes = {
                    **routes,
                    "setup_wizard": {
                        "name": "setup_wizard",
                        "action": "setup_wizard",
                        "silent": True,
                        "args": {"command": {}, "target": {"optional": True}},
                    },
                }
            wargs = {"command": wcmd}
            if wtgt:
                wargs["target"] = wtgt
            calls = [("setup_wizard", wargs)]
            facts.update(model_ms=0, fast=True)
            if brain:
                _close_brain_safe(brain, wait=False)
                brain = None
        elif "voice" in routes:
            vt_hit = _match_live_tour_voice_tune(cfg, heard)
            if vt_hit is not None:
                calls = [("voice", vt_hit)]
                facts.update(model_ms=0, fast=True)
                if brain:
                    _close_brain_safe(brain, wait=False)
                    brain = None

    def _decide_extra_kw(skip_fp):
        kw = {}
        if on_delta:
            kw["on_delta"] = on_delta
        if skip_fp:
            target_fn = decide
            se = getattr(decide, "side_effect", None)
            if callable(se):
                target_fn = se
            try:
                import inspect
                sig = inspect.signature(target_fn)
                if "skip_fast_path" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    kw["skip_fast_path"] = True
            except (TypeError, ValueError):
                pass
        return kw

    fast_path_hit = False
    done, labels, answer, failed = [], [], "", ""
    failed_route, crash_exc = "", None
    for _dispatch_attempt in range(2):
        if calls is None and not skip_fast_path and decide is _ORIG_DECIDE:
            fast_calls = match_local_fast_path(cfg, routes, heard)
            if fast_calls is not None:
                if brain:
                    _close_brain_safe(brain, wait=False)
                    brain = None
                if not committed and taken_back and taken_back(final=True):
                    raise TalkedOn()
                calls = fast_calls
                fast_path_hit = True
                facts.update(fast_path=True, model_ms=0)

        if calls is None:
            history = _get_history()
            try:
                calls, model_facts = decide(
                    cfg, routes, heard, window, brain, history,
                    stop=_stop_or_barged, **_decide_extra_kw(skip_fast_path),
                )
                if not committed and taken_back and taken_back(final=True):
                    raise TalkedOn()
            except TalkedOn:
                if voice_stream is not None and voice_stream.barged_in:
                    return _finish_barged_turn()
                if voice_stream is not None:
                    voice_stream.abort()
                raise
            if not skip_fast_path and bool((model_facts or {}).get("fast_path")):
                fast_path_hit = True
            facts.update(model_facts)

        done, labels, answer, failed = [], [], "", ""
        failed_route, crash_exc = "", None
        target = exec_window
        try:
            for idx, (name, raw_args) in enumerate(calls):
                entry = {"route": name, "args": raw_args}
                try:
                    route_obj = (
                        routes.get(name)
                        or (_bug_report_route_spec() if name == "bug_report"
                            else _t3_connect_route_spec() if name == "t3_connect"
                            else _hud_route_spec() if name == "hud"
                            else _overlay_style_route_spec() if name == "overlay_style"
                            else routes[name])
                    )
                    call_confirmed = confirmed_all or (confirmed_head_only and idx == 0)
                    if not call_confirmed:
                        risk = classify_risky_action(cfg, route_obj, raw_args, exec_heard, window=exec_window)
                        if risk:
                            entry.update(needs_confirmation=True, confirm_prompt=risk["prompt"], confirm_reason=risk["reason"])
                            answer = risk["prompt"]
                            if dry:
                                done.append(entry)
                                break
                            if voice_stream is not None:
                                voice_stream.abort()
                                voice_stream = None
                            saved_conf = save_pending_confirmation(cfg, calls[idx:], exec_heard, exec_window, risk)
                            confirm_pending, confirm_timeout_s = True, saved_conf["timeout_s"]
                            facts.update(confirmation_pending=True, confirm_timeout_s=confirm_timeout_s)
                            entry["answer"] = answer
                            done.append(entry)
                            break

                    if (not dry and name == "media"
                            and str(raw_args.get("action") or "").strip().lower() == "play_pause"
                            and audio_has_paused_mpris()):
                        audio_drop_mpris()
                        result = {"label": "Media · paused", "kind": "action"}
                    else:
                        media_act = str(raw_args.get("action") or "").strip().lower() if name == "media" else ""
                        want_media_verify = False
                        if (not dry and name == "media" and media_act in ("play", "play_pause")
                                and audio_settings(cfg)["verify_playback"]):
                            intent = _media_play_intent(media_act, exec_heard)
                            if intent is True:
                                want_media_verify = True
                            elif intent is None:
                                players_before = _mpris_list_players(audio_settings(cfg)["ignore"])
                                want_media_verify = not any(
                                    p.get("status") == "Playing" and not _is_non_media_player(p)
                                    for p in players_before
                                )
                        txt_stream = None
                        on_ans_delta = None
                        if (not dry and route_obj.get("action") in ("logs", "vision", "clipboard", "web_answer", "harness")
                                and not (route_obj.get("action") == "vision"
                                         and str(raw_args.get("output") or "").strip().lower() in ("copy", "type"))
                                and not (route_obj.get("action") == "clipboard"
                                         and str(raw_args.get("mode") or "").strip().lower() in ("copy", "type", "read"))
                                and voice_stream is None and (want_voice_stream or want_reply_stream)):
                            txt_stream = TextSentenceStream(stream_clauses=sp["stream_clauses"])
                            on_ans_delta = _make_delta_cb(txt_stream)
                            if route_obj.get("action") == "harness":
                                def _reset_harness_stream(_ts=txt_stream):
                                    nonlocal voice_stream
                                    _ts.reset()
                                    if voice_stream is not None:
                                        voice_stream.abort()
                                        voice_stream = None
                                on_ans_delta._on_reset = _reset_harness_stream
                        act_kind = route_obj.get("action")
                        if (spark is not None and not dry
                                and act_kind in ("logs", "vision", "clipboard", "web_answer",
                                                 "harness", "bug_report", "setup_wizard", "task")):
                            spark.close()
                        call_history = _get_history() if act_kind in ("logs", "vision", "clipboard", "web_answer", "harness") else history
                        result = perform(cfg, route_obj, raw_args, exec_heard, dry=dry, target=target,
                                         window=exec_window, history=call_history, stop=_stop_or_barged,
                                         abort_check=abort_check, on_answer_delta=on_ans_delta,
                                         confirmed=call_confirmed, turn_facts=facts)
                        if txt_stream is not None and voice_stream is not None:
                            for piece in txt_stream.finish():
                                voice_stream.push(piece, txt_stream.text)
                        if want_media_verify:
                            v = verify_media_playback(cfg, window=exec_window)
                            result["media_verify"] = v
                            if not v.get("ok") and v.get("issue"):
                                result.update(_ans(v["issue"], media_verify=v))
                    if "command" in result:
                        target = None
                    if result.get("harness_task") and not str((entry.get("args") or {}).get("task") or "").strip():
                        entry["args"] = {**(entry.get("args") or {}), "task": result["harness_task"]}
                    entry.update({k: v for k, v in result.items()
                                  if k in ("command", "typed", "copied", "clipboard_source", "web_source",
                                           "window_address", "watch_id", "note_id", "timer_id",
                                           "evolve_request", "evolve_op", "evolve_cancel", "learned", "answer", "log_sources",
                                           "vision_scope", "vision_output", "vision_ms", "vision_bytes",
                                           "harness_task", "harness_tools", "harness_session", "harness_slot",
                                           "harness_backend", "t3_thread_id", "t3_link", "silent",
                                           "model_switched", "model_provider", "model_name",
                                           "configured_provider", "configured_model", "fallback_from",
                                           "media_verify",
                                           "bug_report_id", "bug_report_action",
                                           "voice_muted", "voice_toggle")})
                    if result["kind"] == "answer":
                        answer = result["label"]
                        if answer and name != "answer" and "answer" not in entry:
                            entry["answer"] = answer
                    elif result["label"] and not result.get("silent"):
                        labels.append(result["label"])
                except (TalkedOn, BackgroundedTask):
                    raise
                except Problem as e:
                    entry["error"] = failed = str(e)
                    failed_route = name
                except Exception as e:
                    import traceback
                    entry["error"] = failed = f"{type(e).__name__}: {e}"
                    failed_route = name
                    crash_exc = (e, traceback.format_exc(), name)
                done.append(entry)
                if failed:
                    break
        except BackgroundedTask as bg:
            if voice_stream is not None:
                voice_stream.abort()
            done.append({"route": "harness", "args": {"task": bg.label}, "backgrounded": True, "task_id": bg.task_id})
            event = {"heard": heard, "window": window, "did": done, "backgrounded": True, "task_id": bg.task_id, **facts}
            log_event(**event)
            return event
        except TalkedOn:
            if voice_stream is not None and voice_stream.barged_in:
                return _finish_barged_turn()
            if voice_stream is not None:
                voice_stream.abort()
            raise
        break

    if not calls:
        why = facts.get("model_error", "")
        low_why = why.lower()
        is_rate_limit = _providers().is_rate_limit_error(why)
        is_unconfigured = any(tok in low_why for tok in (
            "not logged in", "claude login", "api key", "not installed",
            "unauthorized", "401", "no provider", "missing key", "auth",
        ))
        failed = ("The model took too long · nothing done" if "Timeout" in why or "timed out" in why
                  else "Model limit reached · add a fallback in Settings › Model" if is_rate_limit
                  else "Connect an AI model in Settings › Model (Left Alt dictation works now)" if is_unconfigured
                  else "Could not reach the model · nothing done" if why
                  else "The model's reply made no sense · nothing done")
    if facts.get("model_error") and not failed:
        labels.append("model unreachable")
    event = {"heard": heard, "window": window, "did": done, **facts}
    if dry:
        return event

    by_voice = bool(facts.get("wake"))
    is_silent = bool(done) and all(d.get("silent") for d in done) and not answer and not labels
    state_changed = _turn_state_changed(done, routes)
    if failed:
        if voice_stream is not None:
            voice_stream.abort()
        if "copied to clipboard" in failed.lower():
            _emit_overlay("done", spark=spark,
                          text=failed if "ctrl+v" in failed.lower() else "Copied to clipboard · Ctrl+V",
                          heard=said_line, hold=1800, state_changed=False)
        else:
            rep_kind, spoken_msg = _classify_reportable_failure(
                failed, route_name=failed_route, is_crash=(crash_exc is not None),
            )
            if rep_kind:
                exc_obj, tb_txt, rname = crash_exc if crash_exc is not None else (None, "", failed_route)
                report = record_bug_report(
                    cfg,
                    kind=rep_kind,
                    error=failed,
                    error_type=type(exc_obj).__name__ if exc_obj is not None else ("TimeoutError" if rep_kind == "timeout" else "Problem"),
                    heard=heard,
                    window=window,
                    route=rname,
                    traceback_text=tb_txt,
                )
                if spark is not None:
                    spark.close()
                _deliver_failure_gracefully(cfg, event, report, spoken_msg, said_line=said_line, by_voice=by_voice)
            else:
                _emit_overlay("error", spark=spark, text=failed, heard=said_line, hold=2600)
                if by_voice:
                    cue(cfg, "error")
    elif read("recording") and voice_stream is None:
        text = answer or " · ".join(labels)
        if text:
            _emit_overlay("listening", spark=spark, text=text, kind="answer" if answer else "action",
                          heard=said_line if answer else None, style=style_of(cfg),
                          confirm=confirm_pending or None)
    elif answer:
        hold_ms = (confirm_timeout_s * 1000) if confirm_pending else None
        _deliver_answer(cfg, event, answer, said_line, voice_stream=voice_stream,
                        hold_ms=hold_ms, confirm=confirm_pending, by_voice=by_voice,
                        spark=spark, state_changed=state_changed)
    elif is_silent:
        if voice_stream is not None:
            voice_stream.abort()
        if not _is_live_orb_tour_nav(done):
            restore = globals().get("_restore_focused_task_overlay")
            has_live_tasks = callable(globals().get("tasks_list")) and bool(tasks_list())
            if has_live_tasks and spark is not None:
                spark.close()
            if not (callable(restore) and restore(cfg)):
                _emit_overlay("idle", spark=spark, state_changed=state_changed)
    else:
        if voice_stream is not None:
            voice_stream.abort()
        text = " · ".join(labels)
        voice_toggled = any(d.get("voice_toggle") for d in done)
        extra_done = {}
        if voice_toggled:
            extra_done["style"] = style_of(cfg)
            extra_done["voice_muted"] = not voice_enabled(cfg)
        _emit_overlay("done", spark=spark, text=text,
                      hold=max(int(o.get("done_ms", 1300)), 1800 if voice_toggled else 0) if text else 350,
                      state_changed=state_changed,
                      **extra_done)
        if by_voice and text and not voice_toggled:
            cue(cfg, "done")
    if not failed and not confirm_pending:
        if spark is not None and any(d.get("route") == "harness" for d in done):
            spark.close()
        maybe_offer_t3_connect(
            cfg, event, done, said_line=said_line, by_voice=by_voice,
            failed=bool(failed), confirm_pending=confirm_pending,
        )
    log_event(**event)
    return event


def carried(session):
    """Words said just before the recording `session`, whose press came while
    the model was still deciding about them (see cmd_down); '' if none."""
    import json
    try:
        c = json.loads(read("carry") or "{}")
        text = str(c["text"]) if c["for"] == session else ""
    except (ValueError, KeyError, TypeError):
        text = ""
    remove("carry")
    return text


def _session_ms(session):
    s = str(session or "").strip()
    if s.startswith("wake-"):
        s = s[5:]
    return int(s) if s.isdigit() else 0


def _request_interrupt(target="", cutoff_ms=None, abort=False):
    """Signal an in-flight turn to stop without ever cancelling a newer session.
    When `abort=True`, foreground harness tasks are killed instead of backgrounded."""
    prefix = "abort " if abort else ""
    if target:
        write("interrupt", f"{prefix}{target}")
    else:
        write("interrupt", f"{prefix}before {int(now_ms() if cutoff_ms is None else cutoff_ms)}")


def _interrupt_body(mark):
    s = str(mark or "").strip()
    if s.startswith("abort "):
        return True, s[6:].strip()
    return False, s


def _is_interrupted(session):
    """True when the runtime `interrupt` marker targets `session`."""
    _, body = _interrupt_body(read("interrupt"))
    if not body:
        return False
    if session and body == session:
        return True
    if body.startswith("before "):
        try:
            cutoff = int(body.split(" ", 1)[1])
        except (IndexError, ValueError):
            return False
        sms = _session_ms(session)
        return bool(sms and sms < cutoff)
    return False


def _is_abort_interrupt(session):
    """True when the runtime `interrupt` marker explicitly requests hard abort for `session`."""
    is_abort, _ = _interrupt_body(read("interrupt"))
    return bool(is_abort and _is_interrupted(session))


def _clear_interrupt(session):
    _, body = _interrupt_body(read("interrupt"))
    if not body:
        return
    if session and body == session:
        remove("interrupt")
    elif body.startswith("before "):
        try:
            cutoff = int(body.split(" ", 1)[1])
        except (IndexError, ValueError):
            return
        sms = _session_ms(session)
        if sms and sms < cutoff:
            remove("interrupt")


def pressed_again(session):
    """For handle(): has the talk key gone down again since the words of
    `session` went to the model, or was this turn interrupted? cmd_down settles
    that under the same lock, so a press and the model's reply arriving
    together come out one way."""
    def taken_back(final=False):
        if not final:
            return read("again").startswith(session + " ") or _is_interrupted(session)
        with locked("lock"):
            if read("again").startswith(session + " ") or _is_interrupted(session):
                return True
            write("stage", "acting " + session)
            return False
    return taken_back


def finish(cfg, brain=None, session="", draft="", preheard="", from_latch=False,
           stream_confirmed_empty=False, finalize_ms=None, spark=None):
    """The recording is over: route the transcript and act.

    `preheard` is the finalized transcript from Fogg's local streaming STT.
    When `from_latch` is True in `active_press == 'deactivate'` mode and no speech
    was captured, silently cancels/dismisses instead of showing 'Heard nothing'.
    """
    import json
    released = now_ms()
    # Whatever the utterance before this one set going is let finish first.
    with locked("busy", wait=5) as busy:
        if not busy.held:
            # Clean up our recording so the overlay never freezes showing only live transcription.
            if not session or read("recording") == session:
                if session and read("recording") == session:
                    remove("recording")
                    _clear_cmd_ep(session)
                if not session or read("latched") == session:
                    remove("latched")
                audio_release(cfg, "fogg-key")
                msg = "Still busy with the previous task — try again"
                _emit_overlay("error", spark=spark, text=msg, hold=2600)
                log_event(heard=(preheard or draft or "").strip(), did=[], error=msg)
            return
        if session and read("recording") != session:
            return   # the other of worker and key got here first, or it was cancelled
        stage_tag = session or f"pid-{os.getpid()}"
        # Acquire `fogg-turn` BEFORE clearing `recording` so `_audio_prune` keeps
        # a >3s `fogg-key` hold intact for the <30s ref-counted handoff.
        audio_hold(cfg, "fogg-turn", pid=os.getpid())
        event = None
        will_resume_mpris = False
        keep_for_followup = False
        try:
            remove("recording")
            remove("rec_kind")
            _clear_cmd_ep(session if session else None)
            if not session or read("latched") == session:
                remove("latched")
            write("stage", "starting " + stage_tag)
            audio_release(cfg, "fogg-key")
            before = carried(session)
            silent_latch_cancel = bool(from_latch and keys_settings(cfg)["active_press"] == "deactivate")
            if silent_latch_cancel and not preheard and not before:
                now = now_ms()
                write("cancel_at", now)
                write("last_tap", now)
                _emit_overlay("idle", spark=spark, reason="cancel")
                return
            show_draft = (preheard or draft) if cfg.get("overlay", {}).get("show_heard", True) else ""
            if not read("recording"):
                _emit_overlay("thinking", spark=spark, text=show_draft or None, dedupe_thinking=True)
            window = focused_window()
            t0 = time.monotonic()
            heard = (preheard or "").strip()
            if heard:
                heard = apply_vocabulary(cfg, heard)
            heard_ms = int(finalize_ms) if finalize_ms is not None else int((time.monotonic() - t0) * 1000)
            took = {"heard_ms": heard_ms, "via": "key", "stream_stt": True}
            if from_latch:
                took["latched"] = True
            if before and not heard:
                # Pressed again while fogg was deciding, and said nothing more:
                # what was said is taken back.
                _emit_overlay("done", spark=spark, text="Cancelled", quiet=True, hold=900, state_changed=False)
                log_event(heard=before, did=[], cancelled=True)
                return
            if not heard:
                if silent_latch_cancel:
                    now = now_ms()
                    write("cancel_at", now)
                    write("last_tap", now)
                    _emit_overlay("idle", spark=spark, reason="cancel")
                    return
                # Say so, rather than vanish, when there was time to say
                # something: a muted or missing microphone looks the same as a slip.
                held_ms = released - int(session) if session.isdigit() else 0
                if held_ms >= 700:
                    mh = mic_health()
                    if mh["state"] in ("muted", "missing"):
                        _emit_overlay("done", spark=spark, text=mh["detail"], quiet=True, hold=2400, state_changed=False)
                    else:
                        _emit_overlay("done", spark=spark, text="Heard nothing", quiet=True, hold=900, state_changed=False)
                else:
                    _emit_overlay("idle", spark=spark, state_changed=False)
                return
            if before:
                heard, took["joined"] = f"{before} {heard}", True
            if session and _is_interrupted(session):
                log_event(heard=heard, window=window, did=[], interrupted=True, **took)
                return
            write("stage_heard", heard)
            write("stage", "deciding " + stage_tag)
            try:
                event = handle(cfg, heard, facts=took, window=window, brain=brain,
                               taken_back=pressed_again(session) if session else None,
                               abort_check=(lambda: _is_abort_interrupt(session)) if session else None,
                               **({"spark": spark} if spark is not None else {}))
            except TalkedOn:
                nxt = read("again").partition(" ")[2] if session and read("again").startswith(session + " ") else ""
                if nxt:
                    # The key went down again before the model had answered: these
                    # words wait for the ones being said now (see cmd_down).
                    write("carry", json.dumps({"text": heard, "for": nxt}))
                else:
                    log_event(heard=heard, window=window, did=[], interrupted=True, **took)
        except Problem as e:
            _emit_overlay("error", spark=spark, text=str(e), hold=2600)
            log_event(error=str(e))
        except Exception as e:
            if spark is not None:
                spark.close()
            event = _recover_from_crash(
                cfg, e,
                heard=(locals().get("heard") or (preheard or draft or "")).strip(),
                window=locals().get("window"),
                by_voice=False,
            )
        finally:
            if read("stage").endswith(" " + stage_tag):
                remove("stage")
                remove("stage_heard")
            if session and read("again").startswith(session + " "):
                remove("again")
            if session:
                _clear_interrupt(session)
            followup_holder = _prepare_followup_audio_hold(cfg, event)
            keep_for_followup = bool(followup_holder)
            will_resume_mpris = (not keep_for_followup) and audio_will_resume_mpris(cfg)
            audio_release(cfg, "fogg-turn")
        if event is not None and not event.get("backgrounded") and not read("recording"):
            if spark is not None:
                spark.close()
            if run_playback_barge_in(cfg):
                if followup_holder:
                    audio_release(cfg, followup_holder)
            elif not _handoff_followup_from_key(cfg, event, will_resume_mpris=will_resume_mpris, keep_audio=keep_for_followup) and followup_holder:
                audio_release(cfg, followup_holder)
        else:
            clear_pending_playback_barge_in()


def worker_alive(session):
    """Is the worker that was started beside this recording still there?"""
    pid, _, its = read("worker").partition(" ")
    if its != session or not pid.isdigit():
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"_worker" in f.read()
    except OSError:
        return False


_ORIG_OS_KILL = os.kill
_ACTIVE_WORKER_WAKE = {}


def _signal_worker(session):
    """Send SIGUSR1 to the active `_worker` PID so it wakes in <0.2 ms."""
    import signal
    if not session or not hasattr(signal, "SIGUSR1"):
        return False
    ev = _ACTIVE_WORKER_WAKE.get(session)
    if ev is not None:
        ev.set()
    pid_s, _, its = read("worker").partition(" ")
    if its != session or not pid_s.isdigit():
        return bool(ev is not None)
    pid = int(pid_s)
    if pid == os.getpid() and os.kill is _ORIG_OS_KILL:
        if signal.getsignal(signal.SIGUSR1) in (signal.SIG_DFL, None):
            return bool(ev is not None)
    try:
        os.kill(pid, signal.SIGUSR1)
        return True
    except OSError:
        return bool(ev is not None)


def _release_matches(rel_val, session):
    return bool(session) and (rel_val == session or rel_val == f"{session} latch")


def release(cfg, latched=False):
    """Speech is over. The worker that has been running beside the recording
    has the model ready, so it finishes the job; without one, do it here."""
    session = read("recording")
    is_latched = bool(latched or (session and read("latched") == session))
    if session and not worker_alive(session):
        sess_ms = _session_ms(session)
        if sess_ms and 0 <= (now_ms() - sess_ms) < 1500:
            deadline = time.monotonic() + 0.30
            while time.monotonic() < deadline:
                if read("recording") != session or worker_alive(session):
                    break
                time.sleep(0.005)
    if session and worker_alive(session):
        write("release", f"{session} latch" if is_latched else session)
        _signal_worker(session)
        for _ in range(100):
            time.sleep(0.005)
            if read("recording") != session or read("claimed") == session:
                return  # it has taken over
    if "_fogg_ensure_all_parts" in globals():
        _fogg_ensure_all_parts()
        if isinstance(cfg, dict) and (cfg.get("_routes_loaded") is False or ("route" not in cfg and cfg.get("_path"))):
            try:
                cfg = load_config(include_routes=True)
            except Problem:
                pass
    finish(cfg, session=session, from_latch=is_latched)


# --------------------------------------------------------------- commands --

def _parse_active_press(raw):
    """Normalize keys.active_press to 'deactivate' or 'interrupt'."""
    s = str(raw if raw is not None else "deactivate").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("deactivate", "toggle_off", "toggle", "cancel", "off", "stop", "dismiss", "turn_off"):
        return "deactivate"
    if s in ("interrupt", "finish", "legacy", "relisten", "listen", "submit", "send"):
        return "interrupt"
    raise Problem(f"Invalid active_press mode: {raw!r} (expected 'deactivate' or 'interrupt').")


def _parse_double_tap_action(raw):
    """Normalize keys.double_tap_action to 'mute_voice', 'command', or 'off'."""
    s = str(raw if raw is not None else "mute_voice").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("mute_voice", "mute", "toggle_voice", "voice", "voice_mute", "mute_toggle", "on", "true"):
        return "mute_voice"
    if s in ("command", "custom", "custom_command", "cmd"):
        return "command"
    if s in ("off", "none", "disabled", "disable", "false"):
        return "off"
    raise Problem(f"Invalid double_tap_action: {raw!r} (expected 'mute_voice', 'command', or 'off').")


_HYPR_SPECIAL_KEYS = {
    "space": "Space",
    "return": "Enter",
    "escape": "Esc",
    "tab": "Tab",
    "backspace": "Backspace",
    "grave": "`",
    "caps_lock": "Caps Lock",
    "menu": "Menu",
    "insert": "Ins",
    "delete": "Del",
    "home": "Home",
    "end": "End",
    "prior": "PgUp",
    "next": "PgDn",
    "alt_r": "Right Alt",
    "iso_level3_shift": "Right Alt",
    "alt_l": "Left Alt",
    "control_r": "Right Ctrl",
    "control_l": "Left Ctrl",
    "shift_r": "Right Shift",
    "shift_l": "Left Shift",
    "super_r": "Right Super",
    "super_l": "Left Super",
    "xf86audiomute": "Mute Key",
    "xf86audiomicmute": "Mic Mute Key",
    "xf86audioraisevolume": "Vol+ Key",
    "xf86audiolowervolume": "Vol- Key",
}


def decode_hypr_chord(modmask, key, keycode=0):
    """Decode a Hyprland modmask + key into ordered chord tokens (e.g. ['Super', 'Space'] or ['Right Alt'])."""
    k = str(key or "").strip()
    low = k.lower()
    if k:
        pretty_key = _HYPR_SPECIAL_KEYS.get(low, k.upper() if len(k) == 1 else k)
    elif keycode:
        pretty_key = f"Key {int(keycode)}"
    else:
        return []
    mods = []
    if (modmask & 64) and low not in ("super_r", "super_l"):
        mods.append("Super")
    if (modmask & 4) and low not in ("control_r", "control_l"):
        mods.append("Ctrl")
    if (modmask & 8) and low not in ("alt_r", "alt_l", "iso_level3_shift"):
        mods.append("Alt")
    if (modmask & 1) and low not in ("shift_r", "shift_l"):
        mods.append("Shift")
    return mods + [pretty_key]


def _format_hypr_activation_chord(modmask, key, keycode=0):
    """Format a Hyprland modmask + key into a compact, readable shortcut label."""
    return "+".join(decode_hypr_chord(modmask, key, keycode))


def detect_activation_keys(binds=None):
    """Return formatted Hyprland shortcut chords bound to Fogg's talk/activation key."""
    import re
    if binds is None:
        binds = _hypr_json("binds", [])
    found = []
    for b in binds:
        if not isinstance(b, dict) or b.get("release"):
            continue
        arg = str(b.get("arg") or "").lower()
        desc = str(b.get("description") or "").lower()
        arg_has_fogg = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)(?:\s|$)', arg))
        arg_is_dictate = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)\s+dictate\b', arg))
        arg_match = bool(re.search(r'(?:^|[/\s"\'])fogg(?:["\']?)\s+(?:down|toggle)\b', arg))
        if arg_is_dictate or (arg_has_fogg and not arg_match):
            continue
        desc_talk = any(w in desc for w in ("talk", "speak", "push-to-talk", "latch", "activate", "voice layer"))
        desc_other = any(w in desc for w in ("settings", "setup", "cancel", "mute", "dictat"))
        desc_match = "fogg" in desc and "released" not in desc and not desc_other and (desc_talk or True)
        if not (arg_match or desc_match):
            continue
        chord = _format_hypr_activation_chord(int(b.get("modmask") or 0), b.get("key") or "", b.get("keycode") or 0)
        if chord and chord not in found:
            found.append(chord)
    found.sort(key=lambda s: (s.count("+"), len(s), s))
    return found


_ORIG_DETECT_ACTIVATION_KEYS = detect_activation_keys


def _pick_primary_key(keys, preferred):
    """Pick the primary Hyprland chord from `keys`, preferring `preferred` when bound."""
    cleaned = [str(k).strip() for k in (keys or ()) if str(k).strip()]
    if not cleaned:
        return ""
    for k in cleaned:
        if k == preferred:
            return k
    cleaned.sort(key=lambda s: (s.count("+"), len(s), s))
    return cleaned[0]


def _detect_activation_and_dictation_keys():
    """Fetch Hyprland binds once when both detectors are unpatched."""
    act_unpatched = detect_activation_keys is _ORIG_DETECT_ACTIVATION_KEYS
    dict_unpatched = detect_dictation_keys is _ORIG_DETECT_DICTATION_KEYS
    if act_unpatched and dict_unpatched:
        binds = _hypr_json("binds", [])
        return detect_activation_keys(binds=binds), detect_dictation_keys(binds=binds)
    return detect_activation_keys(), detect_dictation_keys()


def resolve_primary_keys():
    """Single source of truth for Fogg's primary talk & dictation keys across CLI, orb tour, and UI."""
    talk_all, dict_all = _detect_activation_and_dictation_keys()
    talk_primary = _pick_primary_key(talk_all, "Right Alt")
    dict_primary = _pick_primary_key(dict_all, "Left Alt")
    talk_label = talk_primary or "Right Alt"
    dict_label = dict_primary or "Left Alt"
    return {
        "talk": talk_label,
        "talk_parts": tuple(p.strip() for p in talk_label.split("+") if p.strip()),
        "talk_all": talk_all,
        "talk_bound": bool(talk_primary),
        "dictate": dict_label,
        "dictate_parts": tuple(p.strip() for p in dict_label.split("+") if p.strip()),
        "dictate_all": dict_all,
        "dictate_bound": bool(dict_primary),
    }


def _strip_config_comment(line, marker):
    """Strip a line comment (`--` or `#`) outside single/double quotes."""
    quote = None
    escaped = False
    mlen = len(marker)
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if quote:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif line[i:i + mlen] == marker:
                return line[:i]
    return line


def _expand_binding_target(raw_path, home_dir=None):
    p = str(raw_path or "").strip()
    if not p:
        return ""
    home = os.path.expanduser(home_dir or "~")
    if p == "~" or p.startswith("~/"):
        return os.path.join(home, p[2:]) if p.startswith("~/") else home
    if p.startswith("$HOME/"):
        return os.path.join(home, p[len("$HOME/"):])
    if p.startswith("${HOME}/"):
        return os.path.join(home, p[len("${HOME}/"):])
    return p


def _fogg_target_executable(target):
    import shutil
    if not target:
        return False
    if target == "fogg":
        return bool(shutil.which("fogg"))
    return os.path.isfile(target) and os.access(target, os.X_OK)


def _extract_lua_fogg_targets(expr, home_dir=None):
    """Extract executable targets referenced by a Lua assignment like `local fogg = ...`."""
    import re
    targets = []
    home = os.path.expanduser(home_dir or "~")

    # 1. os.getenv("HOME") .. "/...", (os.getenv("HOME") or "") .. "/...", or paths.home .. "/..."
    home_concat_pat = (
        r"""(?:\(\s*)?(?:os\.getenv\(\s*["']HOME["']\s*\)(?:\s+or\s+(?:""|''))?|paths\.home)\s*\)?"""
        r"""\s*\.\.\s*["'](/[^"']*?fogg)["']"""
    )
    for m in re.finditer(home_concat_pat, expr):
        cand = os.path.join(home, m.group(1).lstrip("/"))
        if cand not in targets:
            targets.append(cand)

    # 2. Quoted explicit paths or bare "fogg" outside predicate calls and HOME concatenations
    cleaned = re.sub(home_concat_pat, "", expr)
    cleaned = re.sub(r"""(?:o\.cmd_present|o\.cmd_missing|_fogg_exists|io\.open|os\.getenv)\s*\([^)]*\)""", "", cleaned)
    for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'', cleaned):
        val = (m.group(1) if m.group(1) is not None else m.group(2)).strip()
        if not val:
            continue
        if val == "fogg":
            if "fogg" not in targets:
                targets.append("fogg")
        elif (val.startswith("/") or val.startswith("~/") or val.startswith("$HOME/") or val.startswith("${HOME}/")) and val.rstrip("/").endswith("/fogg"):
            cand = _expand_binding_target(val, home_dir=home)
            if cand and cand not in targets:
                targets.append(cand)
    return targets


def diagnose_hyprland_fogg_bindings(lua_path=None, conf_path=None, *, home_dir=None, fogg_conf_path=None, fogg_lua_path=None):
    """Inspect Hyprland bindings files for Fogg shortcuts pointing to a missing executable.

    Returns a list of dicts describing broken targets (empty when all bindings resolve cleanly).
    """
    import re
    lua_file = os.path.expanduser(lua_path) if lua_path is not None else HYPR_BINDINGS_LUA
    fogg_lua_file = os.path.expanduser(fogg_lua_path) if fogg_lua_path is not None else HYPR_FOGG_LUA
    conf_file = os.path.expanduser(conf_path) if conf_path is not None else HYPR_BINDINGS_CONF
    fogg_file = os.path.expanduser(fogg_conf_path) if fogg_conf_path is not None else HYPR_FOGG_CONF

    targets_to_scan = []
    if lua_path is not None or conf_path is not None or fogg_conf_path is not None or fogg_lua_path is not None:
        if lua_path is not None and os.path.isfile(lua_file):
            targets_to_scan.append(("lua", lua_file))
        if fogg_lua_path is not None and os.path.isfile(fogg_lua_file):
            targets_to_scan.append(("lua", fogg_lua_file))
        if fogg_conf_path is not None and os.path.isfile(fogg_file):
            targets_to_scan.append(("conf", fogg_file))
        if conf_path is not None and os.path.isfile(conf_file):
            targets_to_scan.append(("conf", conf_file))
    else:
        if os.path.isfile(lua_file):
            targets_to_scan.append(("lua", lua_file))
        else:
            if os.path.isfile(fogg_lua_file):
                targets_to_scan.append(("lua", fogg_lua_file))
            if os.path.isfile(fogg_file):
                targets_to_scan.append(("conf", fogg_file))
            if os.path.isfile(conf_file):
                targets_to_scan.append(("conf", conf_file))

    broken = []
    seen = set()

    for dialect, filepath in targets_to_scan:
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            continue

        marker = "--" if dialect == "lua" else "#"
        fence_start = "-- >>> fogg" if dialect == "lua" else "# >>> fogg"
        fence_end = "-- <<< fogg" if dialect == "lua" else "# <<< fogg"

        stripped_lines = [_strip_config_comment(ln, marker) for ln in lines]
        full_code = "\n".join(stripped_lines)
        in_fenced = False

        for lineno, (raw_ln, code_ln) in enumerate(zip(lines, stripped_lines), start=1):
            s_raw = raw_ln.strip()
            if s_raw == fence_start:
                in_fenced = True
                continue
            if s_raw == fence_end:
                in_fenced = False
                continue

            code = code_ln.strip()
            if not code:
                continue

            if dialect == "lua":
                # Check variable assignments such as `local fogg = "/usr/bin/fogg"`
                m_var = re.match(r"^(?:local\s+)?([A-Za-z_]\w*)\s*=\s*(.+?)\s*$", code)
                if m_var:
                    var_name, rhs = m_var.group(1), m_var.group(2)
                    cands = _extract_lua_fogg_targets(rhs, home_dir=home_dir)
                    if cands:
                        used_in_bind = bool(re.search(
                            r"\b" + re.escape(var_name) + r"""\s*\.\.\s*["']\s*(?:down|up|toggle|dictate)\b""",
                            full_code,
                        ))
                        if used_in_bind or "fogg" in var_name.lower():
                            if not any(_fogg_target_executable(c) for c in cands):
                                primary = cands[0]
                                key = (filepath, primary)
                                if key not in seen:
                                    seen.add(key)
                                    broken.append({
                                        "file": filepath,
                                        "line": lineno,
                                        "target": primary,
                                        "var": var_name,
                                        "in_fenced_block": in_fenced,
                                        "dialect": "lua",
                                    })
                    continue

                # Check direct inline Lua command strings
                for m_dir in re.finditer(
                    r"""["']((?:/|~/|\$HOME/|\$\{HOME\}/)[^"'\s]*/fogg)\s+(?:down|up|toggle|dictate)\b""",
                    code,
                ):
                    cand = _expand_binding_target(m_dir.group(1), home_dir=home_dir)
                    if cand and not _fogg_target_executable(cand):
                        key = (filepath, cand)
                        if key not in seen:
                            seen.add(key)
                            broken.append({
                                "file": filepath,
                                "line": lineno,
                                "target": cand,
                                "var": "",
                                "in_fenced_block": in_fenced,
                                "dialect": "lua",
                            })
                for m_home in re.finditer(
                    r"""(?:os\.getenv\(\s*["']HOME["']\s*\)|paths\.home)\s*\.\.\s*["'](/[^"'\s]*/fogg)\s+(?:down|up|toggle|dictate)\b""",
                    code,
                ):
                    home = os.path.expanduser(home_dir or "~")
                    cand = os.path.join(home, m_home.group(1).lstrip("/"))
                    if cand and not _fogg_target_executable(cand):
                        key = (filepath, cand)
                        if key not in seen:
                            seen.add(key)
                            broken.append({
                                "file": filepath,
                                "line": lineno,
                                "target": cand,
                                "var": "",
                                "in_fenced_block": in_fenced,
                                "dialect": "lua",
                            })
            else:
                for m_conf in re.finditer(
                    r"""\bexec\s*,\s*["']?((?:/|~/|\$HOME/|\$\{HOME\}/)[^\s,"']*/fogg)\s+(?:down|up|toggle|dictate)\b""",
                    code,
                ):
                    cand = _expand_binding_target(m_conf.group(1), home_dir=home_dir)
                    if cand and not _fogg_target_executable(cand):
                        key = (filepath, cand)
                        if key not in seen:
                            seen.add(key)
                            broken.append({
                                "file": filepath,
                                "line": lineno,
                                "target": cand,
                                "var": "",
                                "in_fenced_block": in_fenced,
                                "dialect": "conf",
                            })

    return broken


def keys_settings(cfg):
    """Normalized [keys] configuration."""
    k = cfg.get("keys", {}) if isinstance(cfg, dict) else {}
    try:
        active_press = _parse_active_press(k.get("active_press", "deactivate"))
    except Problem:
        active_press = "deactivate"
    try:
        double_tap_action = _parse_double_tap_action(k.get("double_tap_action", "mute_voice"))
    except Problem:
        double_tap_action = "mute_voice"
    raw_cmd = k.get("double_tap") or []
    if isinstance(raw_cmd, str):
        dt_cmd = [raw_cmd.strip()] if raw_cmd.strip() else []
    else:
        dt_cmd = [str(x).strip() for x in raw_cmd if str(x).strip()]
    try:
        latch_grace_s = max(0.2, min(10.0, float(k.get("latch_grace_s", 0.8))))
    except (TypeError, ValueError):
        latch_grace_s = 0.8
    try:
        latch_gather_s = max(0.0, min(10.0, float(k.get("latch_gather_s", 1.2))))
    except (TypeError, ValueError):
        latch_gather_s = 1.2
    return {
        "tap_ms": max(50, min(2000, int(k.get("tap_ms", 250)))),
        "double_ms": max(100, min(3000, int(k.get("double_ms", 400)))),
        "latch_grace_s": latch_grace_s,
        "latch_gather_s": latch_gather_s,
        "active_press": active_press,
        "double_tap_action": double_tap_action,
        "double_tap": dt_cmd,
    }


def _double_tap_enabled(ks):
    act = ks["double_tap_action"]
    if act == "mute_voice":
        return True
    if act == "command":
        return bool(ks["double_tap"])
    return False


def set_voice_persisted(on, cfg=None):
    """Set fogg's spoken voice on/off, persisting to config.toml and live state."""
    want = bool(on)
    try:
        apply_setting("voice", "enabled", want)
    except Exception:
        set_voice(want)
    if isinstance(cfg, dict):
        v_tbl = cfg.setdefault("voice", {})
        if isinstance(v_tbl, dict):
            v_tbl["enabled"] = want
    if not want:
        if read("speaking") or speaking_now():
            write("hush", "stop")
    elif read("hush") == "stop":
        remove("hush")
    return want


def voice_speaker_label(speaker_id):
    """Human-friendly short display name for a Kokoro speaker ID (e.g. 'af_bella' -> 'Bella')."""
    sid = str(speaker_id or "").strip()
    if not sid:
        return "Bella"
    low = sid.lower()
    for item in VOICE_SPEAKER_CATALOG:
        if item["id"].lower() == low:
            return item["name"]
    if "_" in sid:
        tail = sid.split("_", 1)[1].strip()
        if tail:
            return tail.capitalize()
    return sid


def _resolve_voice_speaker(raw):
    """Resolve a spoken voice name or speaker ID to `(id, display_name)`, or None."""
    import re
    txt = str(raw or "").strip()
    if not txt:
        return None
    cleaned = re.sub(r"(?i)(?:'s|’s)\b", "", txt)
    cleaned = re.sub(r"(?i)\b(?:voice|speaker)\b", "", cleaned)
    cleaned = re.sub(r"[^a-zA-Z0-9_ ]+", " ", cleaned)
    cleaned = " ".join(cleaned.split()).strip().lower()
    if not cleaned:
        return None
    for item in VOICE_SPEAKER_CATALOG:
        if cleaned in (item["id"].lower(), item["name"].lower()):
            return (item["id"], item["name"])
    tokens = cleaned.split()
    for item in VOICE_SPEAKER_CATALOG:
        if item["name"].lower() in tokens or item["id"].lower() in tokens:
            return (item["id"], item["name"])
    return None


def _parse_voice_speed(raw, current_speed):
    """Parse spoken speed ('faster', 'slower', 'normal', '1.5', '1.5x', '150%') into 0.5..2.5."""
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return None
    cur = max(0.5, min(2.5, float(current_speed or DEFAULT_VOICE_SPEED)))
    if s in ("faster", "up", "quicker", "speed up", "increase", "bit faster", "a bit faster"):
        return min(2.5, round(cur + 0.15, 2))
    if s in ("slower", "down", "slow down", "decrease", "bit slower", "a bit slower"):
        return max(0.5, round(cur - 0.15, 2))
    if s in ("normal", "1x", "1.0x"):
        return 1.0
    if s in ("default", "reset"):
        return float(DEFAULT_VOICE_SPEED)
    m_pct = re.match(r"^(\d+(?:\.\d+)?)\s*%$", s)
    if m_pct:
        return max(0.5, min(2.5, round(float(m_pct.group(1)) / 100.0, 2)))
    m_num = re.match(r"^(\d+(?:\.\d+)?)\s*[x×]?$", s)
    if m_num:
        return max(0.5, min(2.5, round(float(m_num.group(1)), 2)))
    raise Problem(f"Couldn't understand voice speed {raw!r}. Try faster, slower, or a number like 1.5.")


def _parse_voice_pause(raw, current_pause_ms):
    """Parse spoken pause ('longer', 'shorter', 'natural', 'default', '120ms', '0.15s', 'untrimmed')
    into (max_pause_ms: int, trim_silence: bool)."""
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return None
    cur = max(0, min(1000, int(round(float(DEFAULT_VOICE_MAX_PAUSE_MS if current_pause_ms is None else current_pause_ms)))))
    if s in (
        "longer", "more", "increase", "up", "wider", "slower",
        "longer pause", "longer pauses", "more pause", "more pauses",
        "bigger pause", "bigger pauses", "bit longer", "a bit longer",
    ):
        return min(500, cur + 40), True
    if s in (
        "shorter", "less", "decrease", "down", "tighter", "faster",
        "shorter pause", "shorter pauses", "less pause", "less pauses",
        "smaller pause", "smaller pauses", "bit shorter", "a bit shorter",
    ):
        return max(0, cur - 35), True
    if s in ("natural", "normal", "relaxed", "natural pause", "natural pauses"):
        return 150, True
    if s in ("snappy", "tight", "compact", "quick"):
        return 35, True
    if s in ("default", "reset"):
        return int(round(DEFAULT_VOICE_MAX_PAUSE_MS)), True
    if s in ("none", "zero", "off", "no pause", "no pauses"):
        return 0, True
    if s in ("untrimmed", "full", "no trim", "no trimming", "trim off", "disable trim", "disable trimming"):
        return cur, False
    m_sec = re.match(r"^(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)$", s)
    if m_sec:
        return max(0, min(1000, int(round(float(m_sec.group(1)) * 1000.0)))), True
    m_ms = re.match(r"^(\d+(?:\.\d+)?)\s*(?:ms|milli|millis|millisecond|milliseconds)?$", s)
    if m_ms:
        return max(0, min(1000, int(round(float(m_ms.group(1)))))), True
    raise Problem(f"Couldn't understand voice pause {raw!r}. Try longer, shorter, natural, or a value like 120ms.")


def _parse_voice_backend(raw):
    """Normalize a TTS backend name into 'auto', 'onnx', or 'pytorch'."""
    s = str(raw if raw is not None else "auto").strip().lower().replace("_", "-")
    if s in ("", "auto", "default"):
        return "auto"
    if s in ("onnx", "kokoro-onnx", "cpu", "fast"):
        return "onnx"
    if s in ("pytorch", "torch", "kokoro", "cuda", "gpu"):
        return "pytorch"
    raise Problem(f"Invalid voice backend: {raw!r} (expected 'auto', 'onnx', or 'pytorch').")


def voice_run(cfg, state="", speed="", speaker="", pause="", backend="", dry=False):
    """Voice route handler: mute/unmute, speed, pause, speaker, backend, list, or status."""
    st = str(state or "").strip().lower()
    sp_raw = str(speed or "").strip()
    spk_raw = str(speaker or "").strip()
    pause_raw = str(pause or "").strip()
    bk_raw = str(backend or "").strip()
    vs = voice_settings(cfg)

    if st == "list":
        names = ", ".join(s["name"] for s in VOICE_SPEAKER_CATALOG)
        return _ans(f"Available voices: {names}.")

    if sp_raw or spk_raw or pause_raw or bk_raw:
        new_speed = _parse_voice_speed(sp_raw, vs["speed"]) if sp_raw else None
        new_spk = _resolve_voice_speaker(spk_raw) if spk_raw else None
        new_pause_info = _parse_voice_pause(pause_raw, vs["max_pause_ms"]) if pause_raw else None
        new_backend = _parse_voice_backend(bk_raw) if bk_raw else None
        if spk_raw and new_spk is None:
            raise Problem(f"Unknown voice {spk_raw!r}. Try Bella, Michael, Emma, Heart, Sky, or George.")
        want_on = None
        if st in ("on", "unmute", "true", "enable"):
            want_on = True
        elif st in ("off", "mute", "false", "disable"):
            want_on = False

        new_pause_ms = new_pause_info[0] if new_pause_info is not None else None
        new_trim = new_pause_info[1] if new_pause_info is not None else None

        if not dry:
            if want_on is not None:
                set_voice_persisted(want_on, cfg)
            if new_speed is not None:
                new_speed = float(apply_setting("voice", "speed", new_speed))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["speed"] = new_speed
            if new_pause_ms is not None:
                new_pause_ms = int(apply_setting("voice", "max_pause_ms", new_pause_ms))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["max_pause_ms"] = new_pause_ms
            if new_trim is not None:
                new_trim = bool(apply_setting("voice", "trim_silence", new_trim))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["trim_silence"] = new_trim
            if new_spk is not None:
                apply_setting("voice", "speaker", new_spk[0])
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["speaker"] = new_spk[0]
            if new_backend is not None:
                new_backend = str(apply_setting("voice", "backend", new_backend))
                if isinstance(cfg, dict):
                    cfg.setdefault("voice", {})["backend"] = new_backend

        verb = "Would switch" if dry else "Switched"
        verb_set = "Would set" if dry else "Voice"
        pause_desc = (
            "natural untrimmed pauses"
            if (new_trim is False)
            else (f"{new_pause_ms}ms pauses" if new_pause_ms is not None else "")
        )
        bk_labels = {"auto": "auto", "onnx": "ONNX on CPU", "pytorch": "PyTorch"}
        if new_backend is not None and not (new_spk or new_speed is not None or new_pause_ms is not None or new_trim is False):
            lbl = bk_labels.get(new_backend, new_backend)
            msg = (
                f"Would switch TTS backend to {lbl}."
                if dry else f"Switched TTS backend to {lbl}. Restart voice server to apply."
            )
            return _ans(msg, voice_muted=not voice_enabled(cfg))
        if new_spk:
            parts = [f"{verb} voice to {new_spk[1]}"]
            if new_speed is not None:
                parts.append(f"at {new_speed:g}x")
            if pause_desc:
                parts.append(f"with {pause_desc}")
            if new_backend is not None:
                parts.append(f"using {bk_labels.get(new_backend, new_backend)}")
            msg = " ".join(parts) + "."
        elif new_speed is not None and pause_desc:
            msg = (
                f"Would set voice speed to {new_speed:g}x with {pause_desc}."
                if dry
                else f"Voice speed set to {new_speed:g}x, with {pause_desc}."
            )
        elif new_speed is not None:
            msg = f"Voice speed set to {new_speed:g}x." if not dry else f"Would set voice speed to {new_speed:g}x."
        elif new_trim is False:
            msg = "Would turn off silence trimming for natural pauses." if dry else "Silence trimming turned off for natural pauses."
        else:
            msg = f"Would set voice pauses to {new_pause_ms}ms." if dry else f"{verb_set} pauses set to {new_pause_ms}ms."
        return _ans(msg, voice_muted=not voice_enabled(cfg))

    if st in ("status", "check", "get"):
        cur = voice_enabled(cfg)
        if cur:
            pause_txt = f"{int(round(vs['max_pause_ms']))}ms pauses" if vs["trim_silence"] else "natural untrimmed pauses"
            return _ans(
                f"Voice is on — {voice_speaker_label(vs['speaker'])} at {vs['speed']:g}x, {pause_txt}, backend {vs['backend']}.",
                voice_muted=False,
            )
        return _ans("Voice is muted.", voice_muted=True)

    eff_st = st or "on"
    on = (not voice_enabled(cfg)) if eff_st in ("toggle", "flip", "switch") else (eff_st in ("on", "unmute", "true", "enable"))
    if not dry:
        set_voice_persisted(on, cfg)
    return {"kind": "action", "label": "Voice on" if on else "Voice off", "voice_muted": not on, "voice_toggle": True}


def _overlay_voice_status(cfg, voice_on):
    """Show a brief mute/unmute status indicator on the spark overlay."""
    text = "Voice unmuted" if voice_on else "Voice muted"
    fields = dict(
        text=text,
        quiet=True,
        hold=2000,
        style=style_of(cfg),
        voice_muted=not voice_on,
    )
    if not overlay("done", **fields):
        if overlay_start():
            overlay("done", **fields)


def _parse_ms_value(raw, lo, hi, label):
    import re
    if raw is None or isinstance(raw, bool):
        raise Problem(f"Missing {label} in milliseconds.")
    if isinstance(raw, (int, float)):
        ms = int(round(float(raw)))
    else:
        s = str(raw).strip().lower()
        m_s = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)", s)
        m_ms = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:ms|msec|millisecond|milliseconds)?", s)
        if m_s:
            ms = int(round(float(m_s.group(1)) * 1000))
        elif m_ms:
            ms = int(round(float(m_ms.group(1))))
        else:
            raise Problem(f"Invalid {label}: {raw!r}")
    return max(lo, min(hi, ms))


def activation_key_run(cfg, op="", value="", dry=False):
    """Inspect or update fogg's activation button settings ([keys])."""
    ks = keys_settings(cfg)
    act = str(op or "").strip().lower().replace("-", "_").replace(" ", "_")
    val_raw = str(value or "").strip()
    val_low = val_raw.lower().replace("-", "_").replace(" ", "_")

    if not act or act in ("status", "get", "check", "show"):
        ap_desc = "deactivates Fogg" if ks["active_press"] == "deactivate" else "submits or interrupts and listens"
        dt = ks["double_tap_action"]
        if dt == "mute_voice":
            dt_desc = "mutes or unmutes Fogg's spoken voice"
        elif dt == "command":
            dt_desc = f"runs {' '.join(ks['double_tap'])}" if ks["double_tap"] else "custom command (none set)"
        else:
            dt_desc = "is disabled"
        return _ans(
            f"Pressing the activation button while active {ap_desc}. "
            f"Double-tapping within {ks['double_ms']} milliseconds {dt_desc}."
        )

    if act in ("active_press", "active", "press", "toggle_off", "deactivate"):
        if not val_low:
            if act in ("toggle_off", "deactivate"):
                target = "deactivate"
            else:
                ap_desc = "deactivates Fogg" if ks["active_press"] == "deactivate" else "interrupts and listens"
                return _ans(f"Pressing while active currently {ap_desc}.")
        elif val_low in ("toggle", "flip", "switch"):
            target = "interrupt" if ks["active_press"] == "deactivate" else "deactivate"
        else:
            target = _parse_active_press(val_low)
        if dry:
            return _ans(
                "Would set activation button press while active to deactivate Fogg."
                if target == "deactivate"
                else "Would set activation button press while active to interrupt and listen."
            )
        applied = update_config({("keys", "active_press"): target})
        target = str(applied[("keys", "active_press")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["active_press"] = target
        if target == "deactivate":
            return _ans("Pressing the activation button while active now deactivates Fogg.")
        return _ans("Pressing the activation button while active now interrupts and listens.")

    if act in ("double_tap", "double_tap_action", "double", "mute_tap"):
        if not val_low:
            dt = ks["double_tap_action"]
            desc = "mutes or unmutes spoken voice" if dt == "mute_voice" else ("runs a custom command" if dt == "command" else "is disabled")
            return _ans(f"Double-tap currently {desc}.")
        if val_low in ("toggle", "flip", "switch"):
            target = "off" if ks["double_tap_action"] == "mute_voice" else "mute_voice"
        else:
            target = _parse_double_tap_action(val_low)
        if dry:
            msg = {
                "mute_voice": "Would set double-tap to mute or unmute spoken voice.",
                "command": "Would set double-tap to run your custom command.",
                "off": "Would disable double-tap on the activation button.",
            }[target]
            return _ans(msg)
        applied = update_config({("keys", "double_tap_action"): target})
        target = str(applied[("keys", "double_tap_action")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["double_tap_action"] = target
        if target == "mute_voice":
            return _ans("Double-tapping the activation button now mutes or unmutes spoken voice.")
        if target == "command":
            if ks["double_tap"]:
                return _ans("Double-tapping the activation button now runs your custom command.")
            return _ans("Double-tap set to custom command, though no command is configured yet.")
        return _ans("Double-tap on the activation button disabled.")

    if act in ("double_ms", "double_window", "double_tap_ms", "double_tap_window"):
        if not val_raw:
            return _ans(f"Double-tap window is {ks['double_ms']} milliseconds.")
        target = _parse_ms_value(val_raw, 100, 3000, "double-tap window")
        if dry:
            return _ans(f"Would set double-tap window to {target} milliseconds.")
        applied = update_config({("keys", "double_ms"): target})
        target = int(applied[("keys", "double_ms")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["double_ms"] = target
        return _ans(f"Double-tap window set to {target} milliseconds.")

    if act in ("tap_ms", "tap_threshold", "latch_ms"):
        if not val_raw:
            return _ans(f"Tap threshold is {ks['tap_ms']} milliseconds.")
        target = _parse_ms_value(val_raw, 50, 2000, "tap threshold")
        if dry:
            return _ans(f"Would set tap threshold to {target} milliseconds.")
        applied = update_config({("keys", "tap_ms"): target})
        target = int(applied[("keys", "tap_ms")])
        if isinstance(cfg, dict):
            cfg.setdefault("keys", {})["tap_ms"] = target
        return _ans(f"Tap threshold set to {target} milliseconds.")

    raise Problem(f"Unknown activation key operation: {op}")


def _barge_hold_eligible_locked(ours, free, cfg=None):
    """True when a key-down in `active_press == 'deactivate'` mode should
    disambiguate a quick tap (dismiss) from a hold >= tap_ms (instant reply).

    Applies while Fogg is speaking aloud or waiting for a follow-up / spoken
    confirmation — never while a latched recording, wake-word utterance, or
    non-speaking thinking/acting turn owns the floor.
    """
    if ours:
        return False
    if speaking_now() and speaking_kind() != "tour":
        return True
    if not free:
        return False
    if read("awake"):
        return False
    if read("followup") or read("stay") or read("followup_handoff.json") or read("reply_handoff.json"):
        return True
    return load_pending_confirmation(cfg) is not None


def _active_reply_context(cfg=None):
    """Return Fogg's currently visible reply text (while speaking or awaiting follow-up/confirmation)."""
    import json
    words = speaking_words().strip()
    if words:
        return words
    for ho_name in ("followup_handoff.json", "reply_handoff.json"):
        raw_ho = read(ho_name)
        if raw_ho:
            try:
                ho = json.loads(raw_ho)
                if isinstance(ho, dict):
                    txt = str(ho.get("text") or "").strip()
                    if txt:
                        return txt
            except (ValueError, TypeError):
                pass
    pending = load_pending_confirmation(cfg)
    if pending:
        prompt = str(pending.get("prompt") or "").strip()
        if prompt:
            return prompt
    if read("followup") or read("stay"):
        lr_path = last_reply_path() if "last_reply_path" in globals() else os.path.join(STATE_DIR, "last_reply.json")
        lr = _read_json(lr_path, default={})
        if isinstance(lr, dict):
            txt = str(lr.get("text") or "").strip()
            ts = float(lr.get("ts") or 0)
            mem_s = float((cfg or {}).get("conversation", {}).get("memory_s", 180) or 180)
            if txt and (ts <= 0 or (time.time() - ts) <= max(60.0, mem_s)):
                return txt
    return ""


def _write_barge_reply(session, text, confirm=False):
    import json
    if not text and not confirm:
        remove("barge_reply")
        return
    write("barge_reply", json.dumps({"session": str(session), "text": str(text or ""), "confirm": bool(confirm)}))


def _read_barge_reply(session):
    import json
    raw = read("barge_reply")
    if not raw:
        return "", False
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and str(data.get("session") or "") == str(session):
            return str(data.get("text") or ""), bool(data.get("confirm"))
    except (ValueError, TypeError):
        pass
    return "", False


def _promote_barge_hold_ui(cfg, session, reply_ctx="", confirm=False, *, spark=None):
    """Transition the overlay into active listening once a barge-hold press crosses `tap_ms`."""
    if read("recording") != session:
        return
    fields = {"style": style_of(cfg)}
    if reply_ctx:
        fields["text"] = reply_ctx
        fields["kind"] = "answer"
    if confirm:
        fields["confirm"] = True
    if not _emit_overlay("listening", spark=spark, **fields) and overlay_start():
        if read("recording") == session:
            _emit_overlay("listening", spark=spark, **fields)


def _maybe_promote_barge_hold(cfg, session, ks, reply_ctx="", confirm=False, *, spark=None):
    """Promote an active `barge_hold` press to `started` once held >= `tap_ms`.

    Returns 'wait', 'promoted', or 'done' (no longer in barge_hold).
    """
    with locked("lock"):
        if read("recording") != session or read("mode") != "barge_hold":
            return "done"
        pressed = read_ms("pressed")
        if pressed > 0 and (now_ms() - pressed) < ks["tap_ms"]:
            return "wait"
        write("mode", "started")
        remove("barge_reply")
    _promote_barge_hold_ui(cfg, session, reply_ctx=reply_ctx, confirm=confirm, spark=spark)
    return "promoted"


def _fogg_is_active_locked(ours, free, cfg=None):
    """True when fogg is currently listening, thinking, acting, speaking, or awaiting follow-up.

    When a harness task is running in the foreground with `harness.on_interrupt == 'background'`
    and voice is not otherwise active, returns False so pressing the activation key seamlessly
    backgrounds the task and starts listening for a new request in one press.
    """
    if ours:
        return True
    if speaking_now() and speaking_kind() != "tour":
        return True
    if read("awake") or read("followup") or read("stay") or read("followup_handoff.json") or read("reply_handoff.json"):
        return True
    if load_pending_confirmation() is not None:
        return True
    if not free:
        if cfg is not None and read("stage").startswith("acting "):
            if "_fogg_ensure_all_parts" in globals():
                _fogg_ensure_all_parts()
            if harness_settings(cfg)["on_interrupt"] == "background" and _has_foreground_task():
                return False
        return True
    if read("stage"):
        # `stage` is only written while holding `busy`; if `busy` is free, it is stale.
        remove("stage")
        remove("stage_heard")
    return False


def _is_latched_recording_locked(cur_rec):
    """True when `cur_rec` is an active latched Fogg recording ready to finish on a 2nd press."""
    if not cur_rec or read("rec_kind") == "dictate":
        return False
    if read("claimed") == cur_rec or _release_matches(read("release"), cur_rec):
        return False
    if read("mode") in ("started", "barge_hold") and read("latched") != cur_rec:
        return False
    return True


def _deactivate_locked(now, ours, free, abort=False):
    """Cancel all active fogg work while holding `lock`."""
    cur_rec = read("recording") if ours else ""
    if ours:
        remove("recording")
        remove("rec_kind")
        remove("dictate_target")
        remove("cmd_ep")
        remove("latched")
        if cur_rec and (read("claimed") == cur_rec or _release_matches(read("release"), cur_rec)):
            _request_interrupt(cur_rec, cutoff_ms=now + 1, abort=abort)
    else:
        remove("latched")
    stage_raw = read("stage")
    if not free:
        _, _, whose = stage_raw.partition(" ")
        _request_interrupt(whose, cutoff_ms=now + 1, abort=abort)
    elif stage_raw:
        remove("stage")
        remove("stage_heard")
    if not free or read("speaking") or speaking_now():
        write("hush", "stop")
    remove("again")
    remove("carry")
    remove("barge_reply")
    remove("followup")
    remove("stay")
    remove("awake")
    remove("followup_handoff.json")
    remove("reply_handoff.json")
    remove("reply_listen")
    write("cancel_at", now)


def _deactivate_post(cfg):
    """Post-lock cleanup for deactivation."""
    clear_pending_confirmation()
    if "clear_pending_playback_barge_in" in globals():
        clear_pending_playback_barge_in()
    audio_release(cfg, "fogg-key")
    audio_release(cfg, "fogg-turn")
    audio_release(cfg, "fogg-wake")
    audio_release(cfg, "fogg-reply")
    audio_release(cfg, "fogg-barge")
    overlay("idle", reason="cancel")


def _run_double_tap_action(cfg, ks):
    """Execute the configured double-tap action after cancelling any brief first-tap state."""
    clear_pending_confirmation()
    if "clear_pending_playback_barge_in" in globals():
        clear_pending_playback_barge_in()
    audio_release(cfg, "fogg-key")
    audio_release(cfg, "fogg-turn")
    audio_release(cfg, "fogg-wake")
    audio_release(cfg, "fogg-reply")
    audio_release(cfg, "fogg-barge")
    act = ks["double_tap_action"]
    if act == "mute_voice":
        new_on = not voice_enabled(cfg)
        set_voice_persisted(new_on, cfg)
        _overlay_voice_status(cfg, new_on)
    elif act == "command" and ks["double_tap"]:
        overlay("idle", reason="cancel")
        spawn(expand(ks["double_tap"]))
    else:
        overlay("idle", reason="cancel")


def _defer_key_audio_hold(ks):
    """When double-tap is enabled, wait until a press can no longer become a double-tap before pausing other audio."""
    return bool(_double_tap_enabled(ks))


def _key_audio_hold_ready_locked(ks, session, now):
    """Return 'ready', 'wait', or 'cancelled' for a deferred `fogg-key` audio hold."""
    if read("recording") != session or _release_matches(read("release"), session) or read("claimed") == session:
        return "cancelled"
    mode = read("mode")
    pressed = read_ms("pressed")
    last_tap = read_ms("last_tap")
    if mode in ("started", "barge_hold") and pressed > 0:
        return "ready" if (now - pressed) >= ks["tap_ms"] else "wait"
    if last_tap > 0:
        return "ready" if (now - last_tap) >= ks["double_ms"] else "wait"
    if session.isdigit() and (now - int(session)) >= ks["tap_ms"]:
        return "ready"
    return "wait"


def _start_deferred_key_audio_hold(cfg, session, stop_event):
    """Spawn a helper thread that acquires `fogg-key` once double-tap can no longer happen."""
    import threading

    ks = keys_settings(cfg)
    if not _defer_key_audio_hold(ks):
        return None

    def _wait_and_hold():
        while not stop_event.is_set():
            with locked("lock"):
                if stop_event.is_set():
                    return
                status = _key_audio_hold_ready_locked(ks, session, now_ms())
            if status == "cancelled":
                return
            if status == "ready":
                if stop_event.is_set() or read("recording") != session or _release_matches(read("release"), session):
                    return
                audio_hold(cfg, "fogg-key")
                if stop_event.is_set() or read("recording") != session:
                    audio_release(cfg, "fogg-key")
                return
            stop_event.wait(0.015)

    t = threading.Thread(target=_wait_and_hold, name="fogg-key-audio-defer", daemon=True)
    t.start()
    return t


def cmd_down(cfg):
    ks = keys_settings(cfg)
    _disarm_alt_menu("talk")
    defer_audio = _defer_key_audio_hold(ks)
    todo, session, carrying = None, str(now_ms()), False
    was_speaking, reply_ctx, has_confirm = False, "", False
    hold_audio_now, barge_err = (not defer_audio), ""
    with locked("lock"):
        now = now_ms()
        write("down_at", now)
        last_tap = read_ms("last_tap")
        remove("last_tap")
        cur_rec = read("recording")
        if cur_rec and read("rec_kind") == "dictate":
            _cancel_dictation_locked(now)
            remove("dictate_mode")
            cur_rec = ""
        ours = bool(cur_rec)
        with locked("busy", wait=False) as busy:
            free = busy.held
        is_double = _double_tap_enabled(ks) and last_tap > 0 and 0 <= (now - last_tap) < ks["double_ms"]
        if is_double:
            # Second tap of a double tap: drop any recording/active state and run double-tap action.
            write("mode", "ignore")
            _deactivate_locked(now, ours, free)
            todo = "double"
        elif (ours and read("mode") in ("started", "barge_hold")
              and read("latched") != cur_rec and 0 <= (now - read_ms("pressed")) < 120):
            # Duplicate down from a multi-key chord bound to two hotkeys: keep the hold intact.
            return 0
        elif _is_latched_recording_locked(cur_rec):
            # Latched by an earlier tap: submit if spoken (or silently cancel if nothing was said).
            write("mode", "ignore")
            todo = "finish_latched"
        elif ks["active_press"] == "deactivate" and _barge_hold_eligible_locked(ours, free, cfg=cfg):
            # While speaking or awaiting a follow-up/confirmation, stop voice right away
            # and open the mic at t=0ms: releasing before `tap_ms` dismisses cleanly,
            # while holding >= `tap_ms` replies immediately without clipping words.
            was_speaking = speaking_now()
            reply_ctx = _active_reply_context(cfg)
            has_confirm = load_pending_confirmation(cfg) is not None
            stage_raw = read("stage")
            if not free:
                _, _, whose = stage_raw.partition(" ")
                _request_interrupt(whose, cutoff_ms=_session_ms(session))
            else:
                remove("interrupt")
            if not free or read("speaking") or was_speaking:
                write("hush", "stop")
            remove("followup_handoff.json")
            remove("reply_handoff.json")
            remove("reply_listen")
            remove("followup")
            remove("stay")
            hold_audio_now = (not defer_audio) or audio_has_saved_state()
            try:
                if hold_audio_now:
                    audio_hold(cfg, "fogg-key")
                with _with_recording_cfg(cfg):
                    start_recording(session)
            except Problem as e:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                _deactivate_locked(now, False, free)
                write("pressed", now)
                write("mode", "deactivated")
                barge_err = str(e)
                todo = "barge_fail"
            except BaseException:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                write("mode", "ignore")
                raise
            else:
                write("pressed", now)
                write("mode", "barge_hold")
                _write_barge_reply(session, reply_ctx, has_confirm)
                todo = "barge_hold"
        elif ks["active_press"] == "deactivate" and _fogg_is_active_locked(ours, free, cfg=cfg):
            # Pressing the activation button while fogg is active deactivates fogg (toggle off).
            _deactivate_locked(now, ours, free)
            write("pressed", now)
            write("mode", "deactivated")
            todo = "deactivate"
        else:
            was_speaking = speaking_now()
            was_tour = was_speaking and speaking_kind() == "tour"
            if ((was_speaking and not was_tour) or read("followup") or read("stay")
                    or read("followup_handoff.json") or load_pending_confirmation(cfg) is not None):
                reply_ctx = _active_reply_context(cfg)
                has_confirm = load_pending_confirmation(cfg) is not None
            remove("followup_handoff.json")
            remove("reply_handoff.json")
            remove("reply_listen")
            remove("followup")
            remove("stay")
            stage, _, whose = read("stage").partition(" ")
            if not free and stage == "deciding" and whose:
                # The model has not answered yet and the key is down again:
                # the user was not finished. The decision is dropped unseen,
                # and what was said goes again with what is said now, as one.
                write("again", f"{whose} {session}")
                carrying = True
            elif not free:
                _request_interrupt(whose, cutoff_ms=_session_ms(session))
            else:
                remove("interrupt")
            if was_speaking or read("speaking"):
                write("hush", "stop")
            hold_audio_now = (not defer_audio) or audio_has_saved_state()
            try:
                if hold_audio_now:
                    audio_hold(cfg, "fogg-key")
                with _with_recording_cfg(cfg):
                    start_recording(session)
            except Problem as e:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                write("mode", "ignore")
                overlay_start()
                msg = str(e)
                if _is_stt_warmup_message(msg):
                    overlay("done", text=msg, quiet=True, hold=3200)
                else:
                    overlay("error", text=msg, hold=2600)
                return 1
            except BaseException:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                write("mode", "ignore")
                raise
            write("pressed", now)
            write("mode", "started")
            remove("barge_reply")
            todo = "started"
    if todo == "double":
        _run_double_tap_action(cfg, ks)
    elif todo == "deactivate":
        _deactivate_post(cfg)
    elif todo == "barge_fail":
        _deactivate_post(cfg)
        if barge_err:
            overlay_start()
            if _is_stt_warmup_message(barge_err):
                overlay("done", text=barge_err, quiet=True, hold=3200)
            else:
                overlay("error", text=barge_err, hold=2600)
        return 1
    elif todo == "finish_latched":
        release(cfg, latched=True)
    elif todo == "barge_hold":
        try:
            after_start(cfg, session, False, barge_hold=True, was_speaking=was_speaking,
                        reply_ctx=reply_ctx, confirm=has_confirm)
        except BaseException:
            if hold_audio_now:
                audio_release(cfg, "fogg-key")
            raise
    elif todo == "started":
        try:
            after_start(cfg, session, carrying, reply_ctx=reply_ctx, confirm=has_confirm)
        except BaseException:
            if hold_audio_now:
                audio_release(cfg, "fogg-key")
            raise
    return 0


def cmd_up(cfg):
    ks = keys_settings(cfg)
    dismissed = False
    with locked("lock"):
        now = now_ms()
        write("up_at", now)
        if read("rec_kind") == "dictate":
            return 0
        mode = read("mode")
        remove("mode")
        remove("barge_reply")
        if mode == "deactivated":
            if now - read_ms("pressed") < ks["tap_ms"]:
                write("last_tap", now)  # allow a quick second tap to trigger double-tap
            return 0
        if mode == "barge_hold":
            if now - read_ms("pressed") < ks["tap_ms"]:
                # Quick tap while speaking/waiting: cancel the silent recording and dismiss.
                ours = bool(read("recording"))
                with locked("busy", wait=False) as busy:
                    free = busy.held
                _deactivate_locked(now, ours, free)
                write("last_tap", now)
                dismissed = True
            # Held >= tap_ms before the worker promoted: fall through to submit the reply.
        elif mode != "started":
            return 0
        elif now - read_ms("pressed") < ks["tap_ms"]:
            cur_rec = read("recording")
            if cur_rec:
                write("latched", cur_rec)
                _signal_worker(cur_rec)
            write("last_tap", now)  # a tap: keep listening until the next one
            return 0
    if dismissed:
        _deactivate_post(cfg)
        return 0
    release(cfg)
    return 0


def cmd_toggle(cfg):
    ks = keys_settings(cfg)
    defer_audio = _defer_key_audio_hold(ks)
    todo, session, carrying = None, str(now_ms()), False
    reply_ctx, has_confirm = "", False
    hold_audio_now = not defer_audio
    with locked("lock"):
        now = now_ms()
        write("down_at", now)
        write("up_at", now)
        last_tap = read_ms("last_tap")
        remove("last_tap")
        cur_rec = read("recording")
        if cur_rec and read("rec_kind") == "dictate":
            _cancel_dictation_locked(now)
            remove("dictate_mode")
            cur_rec = ""
        ours = bool(cur_rec)
        with locked("busy", wait=False) as busy:
            free = busy.held
        is_double = _double_tap_enabled(ks) and last_tap > 0 and 0 <= (now - last_tap) < ks["double_ms"]
        if is_double:
            _deactivate_locked(now, ours, free)
            todo = "double"
        elif _is_latched_recording_locked(cur_rec):
            todo = "finish_latched"
        elif ks["active_press"] == "deactivate" and _fogg_is_active_locked(ours, free, cfg=cfg):
            _deactivate_locked(now, ours, free)
            write("last_tap", now)
            todo = "deactivate"
        else:
            if ((speaking_now() and speaking_kind() != "tour") or read("followup") or read("stay")
                    or read("followup_handoff.json") or load_pending_confirmation(cfg) is not None):
                reply_ctx = _active_reply_context(cfg)
                has_confirm = load_pending_confirmation(cfg) is not None
            remove("followup_handoff.json")
            remove("reply_handoff.json")
            remove("reply_listen")
            remove("followup")
            remove("stay")
            stage, _, whose = read("stage").partition(" ")
            if not free and stage == "deciding" and whose:
                write("again", f"{whose} {session}")
                carrying = True
            elif not free:
                _request_interrupt(whose, cutoff_ms=_session_ms(session))
            else:
                remove("interrupt")
            if not free or read("speaking"):
                write("hush", "stop")
            hold_audio_now = (not defer_audio) or audio_has_saved_state()
            try:
                if hold_audio_now:
                    audio_hold(cfg, "fogg-key")
                with _with_recording_cfg(cfg):
                    start_recording(session)
            except Problem as e:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                overlay_start()
                overlay("error", text=str(e), hold=2600)
                return 1
            except BaseException:
                if hold_audio_now:
                    audio_release(cfg, "fogg-key")
                raise
            write("latched", session)
            write("last_tap", now)
            remove("barge_reply")
            todo = "started"
    if todo == "double":
        _run_double_tap_action(cfg, ks)
    elif todo == "deactivate":
        _deactivate_post(cfg)
    elif todo == "finish_latched":
        release(cfg, latched=True)
    elif todo == "started":
        try:
            after_start(cfg, session, carrying, reply_ctx=reply_ctx, confirm=has_confirm)
        except BaseException:
            if hold_audio_now:
                audio_release(cfg, "fogg-key")
            raise
    return 0


def cmd_cancel(cfg):
    if read("rec_kind") == "dictate" and read("recording"):
        fn = globals().get("cmd_dictate_cancel")
        if callable(fn):
            return fn(cfg)
    with locked("lock"):
        now = now_ms()
        ours = bool(read("recording"))
        remove("mode")
        remove("last_tap")
        remove("dictate_mode")
        with locked("busy", wait=False) as busy:
            free = busy.held
        _deactivate_locked(now, ours, free, abort=True)
    if os.path.exists(os.path.join(RUN, "setup_wizard.json")):
        try:
            if "_fogg_ensure_all_parts" in globals():
                _fogg_ensure_all_parts()
            ipc = setup_wizard_ipc()
            st = ipc.read_state() if ipc.is_alive() else None
            if isinstance(st, dict) and st.get("mode") == "orb_tour":
                ipc.append_command("close", "", source="cancel")
        except Exception:
            pass
    _deactivate_post(cfg)
    return 0


def _ensure_worker_full_runtime(cfg):
    """Synchronously load remaining cold modules and full routes config on the worker's main thread."""
    ensure = globals().get("_fogg_ensure_all_parts")
    if callable(ensure):
        ensure()
    if isinstance(cfg, dict) and (cfg.get("_routes_loaded") is False or ("route" not in cfg and cfg.get("_path"))):
        try:
            cfg = load_config(include_routes=True)
        except Problem:
            pass
    return cfg


def cmd_worker(cfg, session):
    """Runs beside one recording, from the moment the key goes down. It opens
    the mic immediately, finishes loading cold modules & routes synchronously on
    the main thread while recording, warms the model asynchronously after a short
    speech delay (or non-fast-path partial), then waits via SIGUSR1 for release,
    recorder timeout, or cancellation."""
    import inspect
    import signal
    import threading

    deferred_brain = None
    live = None
    shared_spark = Spark()
    stop_audio_defer = threading.Event()
    audio_defer_thread = None
    wake_event = threading.Event()
    prev_usr1 = None
    installed_usr1 = False
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGUSR1"):
        try:
            prev_usr1 = signal.signal(signal.SIGUSR1, lambda *_a: wake_event.set())
            installed_usr1 = True
        except (OSError, ValueError):
            pass
    if session:
        _ACTIVE_WORKER_WAKE[session] = wake_event

    write("worker", f"{os.getpid()} {session}")
    try:
        if read("recording") != session:
            return 0
        wizard_active = os.path.exists(os.path.join(RUN, "setup_wizard.json"))
        if wizard_active:
            cfg = _ensure_worker_full_runtime(cfg)
        ks = keys_settings(cfg)
        barge_pending = read("mode") == "barge_hold"
        barge_reply, barge_confirm = _read_barge_reply(session) if barge_pending else ("", False)
        ep_val, ep_streaming, ep_loaded = _read_fresh_cmd_ep(session, max_age_s=10.0)
        want_partials = subtitles_enabled(cfg) and cfg.get("overlay", {}).get("show_heard", True)
        live_kw = {
            "emit_partials": want_partials,
            "defer_emit": barge_pending,
            "emit_levels": True,
        }
        try:
            sig_params = inspect.signature(LiveSubtitles.__init__).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            for opt_k, opt_v in (
                ("spark", shared_spark),
                ("endpoint", ep_val),
                ("streaming", ep_streaming),
                ("loaded", ep_loaded),
            ):
                if opt_v is not None and (has_varkw or opt_k in sig_params):
                    live_kw[opt_k] = opt_v
        except (TypeError, ValueError):
            pass
        live = LiveSubtitles(cfg, session, **live_kw)
        if not live.start():
            live = None
            mh = mic_health()
            err_txt = mh["detail"] if mh["state"] in ("muted", "missing") else "Could not open microphone"
            _emit_overlay("error", spark=shared_spark, text=err_txt, hold=2600)
            return 1
        # Defer MPRIS audio hold until after `parec` is already capturing audio.
        audio_defer_thread = _start_deferred_key_audio_hold(cfg, session, stop_audio_defer)
        if not wizard_active:
            cfg = _ensure_worker_full_runtime(cfg)
            live.cfg = cfg
        if voice_enabled(cfg):
            tts_url = voice_settings(cfg).get("url") or ""
            if tts_url and not (IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and tts_url == DEFAULT_HTTP_VOICE_URL):
                prewarm_endpoint_now(tts_url)
        routes = routes_of(cfg)
        deferred_brain = _DeferredBrain()
        started = time.monotonic()
        latched_ui_sent = False
        gather_sent = False
        grace_s = ks["latch_grace_s"]
        gather_s = ks["latch_gather_s"]
        last_partial_seen = ""
        partial_fp_hit = False
        fp_seen_text = ""
        fp_seen_at = None
        fp_wait_s = 0.0
        fp_gather_sent = False
        while read("recording") == session and time.monotonic() - started < 3600:
            raw_last = getattr(live, "last_text", "") if live is not None else ""
            partial_now = raw_last.strip() if isinstance(raw_last, str) else ""
            if partial_now != last_partial_seen:
                last_partial_seen = partial_now
                partial_fp_hit = bool(partial_now and match_local_fast_path(cfg, routes, partial_now) is not None)
            if not deferred_brain.started:
                if (partial_now and not partial_fp_hit) or (
                    not partial_now and (time.monotonic() - started) >= 0.25
                ):
                    deferred_brain.start(lambda _c=cfg, _r=routes: ready_brain(_c, _r))
            if barge_pending:
                st_barge = _maybe_promote_barge_hold(cfg, session, ks, reply_ctx=barge_reply,
                                                     confirm=barge_confirm, spark=shared_spark)
                if st_barge == "promoted":
                    barge_pending = False
                    if live is not None:
                        live.enable_partials()
                elif st_barge == "done":
                    barge_pending = False
            is_latched_now = (not barge_pending) and read("latched") == session
            if not latched_ui_sent and is_latched_now:
                lt = read_ms("last_tap")
                dt_ready = (not _double_tap_enabled(ks)) or lt <= 0 or (now_ms() - lt) >= ks["double_ms"]
                if dt_ready or (live is not None and live.last_text):
                    latched_ui_sent = True
                    _emit_overlay("latched", spark=shared_spark, latched=True)
            auto_send_pause = False
            if (latched_ui_sent and is_latched_now and gather_s > 0
                    and live is not None and callable(getattr(live, "silence_seconds", None))):
                spoken_text = bool(partial_now)
                has_speech_fn = getattr(live, "has_speech", None)
                had_speech = bool(has_speech_fn()) if callable(has_speech_fn) else spoken_text
                silent_s = live.silence_seconds() if (spoken_text and had_speech) else 0.0
                now_t = time.monotonic()
                if spoken_text and had_speech and partial_fp_hit and silent_s >= 0.20:
                    if fp_seen_text != partial_now or fp_seen_at is None:
                        fp_seen_text = partial_now
                        fp_seen_at = now_t
                        fp_wait_s = max(0.20, 0.80 - silent_s)
                        fp_gather_sent = False
                    elapsed_fp = now_t - fp_seen_at
                    if elapsed_fp >= fp_wait_s or silent_s >= (grace_s + gather_s):
                        auto_send_pause = True
                    elif not fp_gather_sent:
                        rem_ms = max(100, int(round((fp_wait_s - elapsed_fp) * 1000)))
                        _emit_overlay(
                            "latched",
                            spark=shared_spark,
                            latched=True,
                            gather_ms=rem_ms,
                            gather_total_ms=max(rem_ms, int(round(fp_wait_s * 1000))),
                        )
                        gather_sent = True
                        fp_gather_sent = True
                else:
                    fp_seen_text = ""
                    fp_seen_at = None
                    fp_wait_s = 0.0
                    fp_gather_sent = False
                    unfinished_fn = globals().get("unfinished")
                    eff_gather_s = (
                        gather_s + 0.6
                        if (spoken_text and callable(unfinished_fn) and unfinished_fn(partial_now))
                        else gather_s
                    )
                    if spoken_text and had_speech and silent_s >= grace_s:
                        if silent_s >= (grace_s + eff_gather_s):
                            auto_send_pause = True
                        elif not gather_sent:
                            rem_ms = max(100, int(round((grace_s + eff_gather_s - silent_s) * 1000)))
                            _emit_overlay(
                                "latched",
                                spark=shared_spark,
                                latched=True,
                                gather_ms=rem_ms,
                                gather_total_ms=int(round(eff_gather_s * 1000)),
                            )
                            gather_sent = True
                    elif gather_sent:
                        _emit_overlay("latched", spark=shared_spark, latched=True, gather_ms=0)
                        gather_sent = False
            alive_fn = getattr(live, "alive", None)
            stopped_itself = (live is not None and callable(alive_fn) and not alive_fn()) or (time.monotonic() - started) >= 300
            rel_val = read("release")
            rel_matched = _release_matches(rel_val, session)
            if rel_matched or stopped_itself or auto_send_pause:
                from_latch = auto_send_pause or (rel_val == f"{session} latch") or (read("latched") == session)
                tap_send = bool(from_latch and rel_matched and not auto_send_pause)
                # Signal audio-defer thread without blocking finalize; we sync after
                # `live.finalize()` (before `audio_release("fogg-key")` / `audio_has_paused_mpris()`).
                stop_audio_defer.set()
                write("claimed", session)
                preheard = ""
                stream_confirmed_empty = False
                finalize_ms = None
                if live is not None:
                    draft_preview = (live.last_text or "").strip() if cfg.get("overlay", {}).get("show_heard", True) else ""
                    if draft_preview or not (from_latch and ks["active_press"] == "deactivate"):
                        think_kw = {"text": draft_preview or None}
                        if tap_send:
                            think_kw["tap_send"] = True
                        _emit_overlay("thinking", spark=shared_spark, **think_kw)
                    t_fin = time.monotonic()
                    preheard = live.finalize()
                    finalize_ms = int((time.monotonic() - t_fin) * 1000)
                    draft = preheard
                    stream_confirmed_empty = bool(not preheard and getattr(live, "final_ok", False))
                    live = None
                else:
                    draft = ""
                if audio_defer_thread is not None:
                    if audio_defer_thread.is_alive():
                        audio_defer_thread.join(timeout=0.5)
                    audio_defer_thread = None
                finish(
                    cfg, deferred_brain if deferred_brain.started else None, session,
                    draft=draft, preheard=preheard,
                    from_latch=from_latch,
                    stream_confirmed_empty=stream_confirmed_empty,
                    finalize_ms=finalize_ms,
                    spark=shared_spark,
                )
                break
            wake_event.wait(0.015)
            wake_event.clear()
    except Exception as e:
        try:
            shared_spark.close()
            cfg = _ensure_worker_full_runtime(cfg)
            recover = globals().get("_recover_from_crash")
            if callable(recover):
                recover(cfg, e, by_voice=False)
            else:
                overlay("error", text=f"Fogg error: {e}", hold=2600)
        except Exception:
            pass
    finally:
        if session:
            _ACTIVE_WORKER_WAKE.pop(session, None)
        if installed_usr1:
            try:
                signal.signal(signal.SIGUSR1, prev_usr1)
            except (OSError, ValueError):
                pass
        stop_audio_defer.set()
        if audio_defer_thread is not None:
            if audio_defer_thread.is_alive():
                audio_defer_thread.join(timeout=0.5)
            audio_defer_thread = None
        if live:
            live.stop()
        if deferred_brain is not None:
            deferred_brain.close(wait=False)
        shared_spark.close()
        if read("worker").endswith(" " + session):
            remove("worker")
        if _release_matches(read("release"), session):
            remove("release")
        if read("claimed") == session:
            remove("claimed")
        if read("latched") == session:
            remove("latched")
        _clear_cmd_ep(session)
        if read("recording") == session:
            remove("recording")
            audio_release(cfg, "fogg-key")
        elif not read("recording"):
            audio_release(cfg, "fogg-key")
    return 0


