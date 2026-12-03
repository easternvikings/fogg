# ------------------------------------------------------------------ audio --
#
# Duck (lower) other playing audio whenever the user talks to fogg or activates
# a talk button (including dictation via `fogg audio pause dictation`), and
# reliably restore every ducked player/stream afterwards while respecting any
# manual volume changes the user makes during ducking. Never mutes streams.
#
# In `duck_mode = "visible"` (default), fogg prefers user-visible player volume
# controls first:
#   1. Browser Media Bridge (Chromium extension -> YouTube `#movie_player` &
#      HTML5 `<video>`/`<audio>` sliders update visibly in the browser UI).
#   2. MPRIS `Player.Volume` (Spotify, VLC, mpv, etc., verified via readback so
#      read-only stubs like Chromium's MPRIS volume are ignored).
#   3. PipeWire per-stream fallback (`pactl set-sink-input-volume`) only for
#      streams that have no working visible control.
# In `duck_mode = "backend"`, fogg ducks PipeWire streams directly.
#
# Persists ducked metadata atomically to STATE_DIR/audio_duck.json BEFORE
# applying volume changes so crashes, errors, cancellations, timeouts, reboots,
# or recreated streams (WirePlumber stream-restore) still restore cleanly.

FOGG_PW_PROPS = "application.id=fogg application.name=fogg media.role=Assistant"
BROWSER_BRIDGE_HOST_NAME = "com.fogg.media_bridge"
BROWSER_BRIDGE_EXT_ID = "pghnifajgkkpjgceboodnhibdfiaicfp"
DENOISE_SOURCE = "fogg-denoise-source"
AEC_CONF_NAME = "99-fogg-echo-cancel.conf"
DENOISE_CONF_NAME = "99-fogg-denoise.conf"
DEEPFILTER_RELEASE_URL = (
    "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/"
    "libdeep_filter_ladspa-0.5.6-x86_64-unknown-linux-gnu.so"
)


MUSIC_PLAYERS = (
    {
        "id": "youtube",
        "label": "YouTube",
        "description": "Browser or YouTube web app — songs, albums, and playlists",
        "kind": "web",
        "bins": (),
        "desktop": ("youtube",),
        "aliases": ("youtube", "yt", "you tube", "youtube.com", "youtube web", "youtube app"),
        "harness_hint": (
            "Play music on YouTube in the browser (reuse an open YouTube tab/window if one exists, "
            "or resolve a video/playlist URL with yt-dlp and open it via omarchy-launch-browser or the YouTube webapp) "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "youtube_music",
        "label": "YouTube Music",
        "description": "music.youtube.com in your browser or web app",
        "kind": "web",
        "bins": ("youtube-music",),
        "desktop": ("youtube music",),
        "aliases": ("youtube_music", "youtube-music", "youtube music", "ytmusic", "yt music", "ytm", "you tube music"),
        "harness_hint": (
            "Play music on YouTube Music (https://music.youtube.com or an open YouTube Music window/app) "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "cliamp",
        "label": "cliamp",
        "description": "Omarchy retro terminal music player (local files & configured providers)",
        "kind": "app",
        "bins": ("cliamp",),
        "desktop": ("cliamp",),
        "aliases": ("cliamp", "cli-amp", "cli amp", "clamp", "c lamp"),
        "harness_hint": (
            "Play music with cliamp (use cliamp IPC commands like `cliamp play`/`cliamp queue`/`cliamp load` "
            "if already running, or launch `cliamp` in a terminal with `omarchy-launch-tui cliamp`) "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "spotify",
        "label": "Spotify",
        "description": "Spotify desktop app or open.spotify.com web player",
        "kind": "hybrid",
        "bins": ("spotify", "spotify-launcher", "ncspot", "spotify_player"),
        "desktop": ("spotify",),
        "aliases": ("spotify", "spotify app", "spotify web", "open spotify"),
        "harness_hint": (
            "Play music on Spotify (use the Spotify desktop app / MPRIS / spotify: URI if installed, "
            "otherwise open https://open.spotify.com in the browser) and ensure playback starts audibly."
        ),
    },
    {
        "id": "mpv",
        "label": "mpv",
        "description": "Lightweight local & streaming media player",
        "kind": "app",
        "bins": ("mpv",),
        "desktop": ("mpv",),
        "aliases": ("mpv", "mpv player", "m p v"),
        "harness_hint": (
            "Play music with mpv (local files or streaming via yt-dlp / ytdl://ytsearch1:...) "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "apple_music",
        "label": "Apple Music",
        "description": "music.apple.com in your browser or Cider",
        "kind": "web",
        "bins": ("cider",),
        "desktop": ("apple music", "cider"),
        "aliases": ("apple_music", "apple-music", "apple music", "itunes"),
        "harness_hint": (
            "Play music on Apple Music (https://music.apple.com or Cider if installed) "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "soundcloud",
        "label": "SoundCloud",
        "description": "soundcloud.com in your browser",
        "kind": "web",
        "bins": (),
        "desktop": ("soundcloud",),
        "aliases": ("soundcloud", "sound cloud"),
        "harness_hint": (
            "Play music on SoundCloud (https://soundcloud.com) in the browser "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "tidal",
        "label": "Tidal",
        "description": "Tidal desktop app or listen.tidal.com",
        "kind": "hybrid",
        "bins": ("tidal-hifi",),
        "desktop": ("tidal",),
        "aliases": ("tidal", "tidal-hifi", "tidal hifi"),
        "harness_hint": (
            "Play music on Tidal (Tidal desktop app if installed, otherwise https://listen.tidal.com) "
            "and ensure playback starts audibly."
        ),
    },
    {
        "id": "vlc",
        "label": "VLC",
        "description": "VLC media player",
        "kind": "app",
        "bins": ("vlc",),
        "desktop": ("vlc",),
        "aliases": ("vlc", "vlc media player"),
        "harness_hint": "Play music using VLC and ensure playback starts audibly.",
    },
    {
        "id": "auto",
        "label": "Auto",
        "description": "Use whatever music player is already open, or pick the best match",
        "kind": "auto",
        "bins": (),
        "desktop": (),
        "aliases": ("auto", "automatic", "any", "none", "ask", "default"),
        "harness_hint": (
            "If a music player or music tab is already open, prefer it; otherwise choose the best "
            "available local player or web service for the requested music."
        ),
    },
)

MUSIC_PLAYER_BY_ID = {p["id"]: p for p in MUSIC_PLAYERS}
MUSIC_PLAYER_PRIMARY_IDS = ("youtube", "youtube_music", "cliamp", "spotify", "mpv", "auto")
MUSIC_PLAYER_EXTRA_IDS = ("apple_music", "soundcloud", "tidal", "vlc")
_MUSIC_PLAYER_ALIASES = {}
for _mp in MUSIC_PLAYERS:
    _MUSIC_PLAYER_ALIASES[_mp["id"]] = _mp["id"]
    _MUSIC_PLAYER_ALIASES[_mp["label"].lower()] = _mp["id"]
    for _al in _mp["aliases"]:
        _norm_al = " ".join(_al.lower().replace("-", " ").replace("_", " ").split())
        _MUSIC_PLAYER_ALIASES[_al.lower()] = _mp["id"]
        _MUSIC_PLAYER_ALIASES[_norm_al] = _mp["id"]


def normalize_music_player(raw, default="youtube"):
    """Normalize a music player setting to a built-in ID or clean custom name."""
    raw_s = str(raw or "")
    if any(ord(ch) < 32 for ch in raw_s):
        raise Problem(f"Invalid music player name: {raw!r}")
    s = " ".join(raw_s.strip().strip("'\"").split())
    if not s:
        if default:
            return default
        raise Problem("Music player cannot be empty.")
    low = s.lower()
    norm = " ".join(low.replace("-", " ").replace("_", " ").split())
    if low in _MUSIC_PLAYER_ALIASES:
        return _MUSIC_PLAYER_ALIASES[low]
    if norm in _MUSIC_PLAYER_ALIASES:
        return _MUSIC_PLAYER_ALIASES[norm]
    if len(s) > 64:
        raise Problem(f"Invalid music player name: {raw!r}")
    return s


def music_player_spec(player_id):
    """Return metadata dict for a built-in or custom music player."""
    pid = normalize_music_player(player_id, default="youtube")
    if pid in MUSIC_PLAYER_BY_ID:
        return MUSIC_PLAYER_BY_ID[pid]
    return {
        "id": pid,
        "label": pid,
        "description": f"Custom music player or service ({pid})",
        "kind": "custom",
        "bins": (),
        "desktop": (pid.lower(),),
        "aliases": (),
        "harness_hint": f"Play music using {pid} by default and ensure playback starts audibly.",
    }


def music_player_label(player_id):
    return music_player_spec(player_id)["label"]


def music_player_of(cfg):
    return audio_settings(cfg)["music_player"]


def music_player_availability(player_id, installed_bins=None, desktop_names=None):
    """Return (badge_text, ready_bool) for UI display."""
    import shutil
    spec = music_player_spec(player_id)
    kind = spec["kind"]
    if kind == "auto":
        return ("Flexible", True)
    if kind == "custom":
        return ("Custom", True)
    if installed_bins is None:
        has_bin = any(shutil.which(b) for b in spec["bins"])
    else:
        has_bin = any(b in installed_bins for b in spec["bins"])
    if desktop_names is None:
        try:
            dnames = {str(a.get("name") or "").strip().lower() for a in desktop_apps()}
        except Exception:
            dnames = set()
    else:
        dnames = {str(n).strip().lower() for n in desktop_names}
    has_desktop = any(d in dnames for d in spec["desktop"])
    if kind == "web":
        if has_bin or has_desktop:
            return ("Web app", True)
        return ("Browser", True)
    if kind == "hybrid":
        if has_bin or has_desktop:
            return ("Installed", True)
        return ("Web", True)
    if has_bin or has_desktop:
        return ("Installed", True)
    return ("Not installed", False)


def music_player_list(cfg=None, installed_bins=None, desktop_names=None):
    """Return all built-in music players annotated with availability and active flag."""
    cur = music_player_of(cfg) if isinstance(cfg, dict) else ""
    if desktop_names is None:
        try:
            desktop_names = {str(a.get("name") or "").strip().lower() for a in desktop_apps()}
        except Exception:
            desktop_names = set()
    out = []
    for spec in MUSIC_PLAYERS:
        badge, ready = music_player_availability(
            spec["id"], installed_bins=installed_bins, desktop_names=desktop_names,
        )
        out.append({
            **spec,
            "badge": badge,
            "ready": ready,
            "active": spec["id"] == cur,
        })
    return out


def music_player_prompt_line(cfg):
    """Compact default-music-player instruction appended to router prompts."""
    pid = music_player_of(cfg)
    label = music_player_label(pid)
    if pid == "auto":
        return (
            "Default music player: Auto (from [audio] music_player). When asked to play music, a song, "
            "artist, album, or playlist, route to harness using an open music player if relevant or the best match. "
            "To view or change the default music player setting, use the music_player route (never learn)."
        )
    return (
        f"Default music player: {label} (from [audio] music_player). When the user asks to play music, a song, "
        f"artist, album, or playlist without naming another service, route to harness to play it using {label}. "
        f"If the user explicitly names a different player or service, use what they asked for. "
        f"To view or change the default music player setting, use the music_player route (never learn)."
    )


def music_player_harness_prompt(cfg):
    """Execution guidance for the voice harness based on [audio] music_player."""
    spec = music_player_spec(music_player_of(cfg))
    return (
        f"Default music player: {spec['label']}. {spec['harness_hint']} "
        "If the user explicitly asks for a different player or service in this request, use that instead."
    )


def _parse_duck_mode(raw):
    """Normalize duck_mode to 'visible' or 'backend'."""
    s = str(raw or "").strip().lower()
    if s in ("visible", "ui", "player", "frontend", "app", "browser", "slider"):
        return "visible"
    if s in ("backend", "pipewire", "pw", "stream", "streams", "panel", "mixer", "audio panel", "audio_panel", "invisible", "hidden", "internal"):
        return "backend"
    raise Problem(f"Invalid duck mode: {raw!r} (expected 'visible' or 'backend').")


def audio_settings(cfg):
    a = cfg.get("audio", {}) if isinstance(cfg, dict) else {}
    raw_level = a.get("duck_level", 25)
    try:
        level = int(round(float(raw_level)))
    except (TypeError, ValueError):
        level = 25
    level = max(5, min(100, level))
    raw_mode = a.get("duck_mode", "visible")
    try:
        mode = _parse_duck_mode(raw_mode) if raw_mode is not None and str(raw_mode).strip() else "visible"
    except Problem:
        mode = "visible"
    raw_player = a.get("music_player", "youtube")
    try:
        music_player = normalize_music_player(raw_player, default="youtube")
    except Problem:
        music_player = "youtube"
    try:
        duck_fade_ms = max(0, min(2000, int(round(float(a.get("duck_fade_ms", 0))))))
    except (TypeError, ValueError):
        duck_fade_ms = 0
    try:
        restore_fade_ms = max(0, min(3000, int(round(float(a.get("restore_fade_ms", 0))))))
    except (TypeError, ValueError):
        restore_fade_ms = 0
    try:
        denoise_att_db = max(10.0, min(100.0, float(a.get("denoise_attenuation_db", 60.0))))
    except (TypeError, ValueError):
        denoise_att_db = 60.0
    return {
        "duck": bool(a.get("duck", True)),
        "duck_level": level,
        "duck_mode": mode,
        "duck_fade_ms": duck_fade_ms,
        "restore_fade_ms": restore_fade_ms,
        "followup_duck": bool(a.get("followup_duck", False)),
        "denoise": bool(a.get("denoise", False)),
        "denoise_attenuation_db": denoise_att_db,
        "pause_other": bool(a.get("pause_other", False)),
        "resume": bool(a.get("resume", True)),
        "verify_playback": bool(a.get("verify_playback", True)),
        "music_player": music_player,
        "ignore": _as_str_list(a.get("ignore", []), lower=True),
    }


def denoise_plugin_path():
    """Return path to installed DeepFilterNet LADSPA plugin (.so), or '' if missing."""
    candidates = (
        "/usr/lib/ladspa/libdeep_filter_ladspa.so",
        "/usr/local/lib/ladspa/libdeep_filter_ladspa.so",
        os.path.expanduser("~/.local/share/fogg/ladspa/libdeep_filter_ladspa.so"),
        os.path.expanduser("~/.local/lib/ladspa/libdeep_filter_ladspa.so"),
        os.path.expanduser("~/.ladspa/libdeep_filter_ladspa.so"),
    )
    for fp in candidates:
        if os.path.isfile(fp) and os.path.getsize(fp) > 10000:
            return fp
    return ""


def denoise_device():
    """Return PipeWire's post-AEC denoised source when present, else ''."""
    import subprocess
    try:
        out = subprocess.run(["pactl", "list", "sources", "short"],
                             capture_output=True, text=True, timeout=2).stdout
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1] == DENOISE_SOURCE:
                return DENOISE_SOURCE
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def best_mic_device(cfg=None):
    """Return the best available processed mic source: post-AEC denoiser -> AEC -> default."""
    want_denoise = bool(audio_settings(cfg)["denoise"]) if isinstance(cfg, dict) else False
    if want_denoise:
        dn = denoise_device()
        if dn:
            return dn
    return aec_device()


def aec_status(config_home=None):
    """Inspect PipeWire AEC stereo reference linkage and post-AEC neural denoiser state."""
    import subprocess
    cfg_root = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    pw_dir = os.path.join(cfg_root, "pipewire", "pipewire.conf.d")
    aec_conf = os.path.join(pw_dir, AEC_CONF_NAME)
    denoise_conf = os.path.join(pw_dir, DENOISE_CONF_NAME)

    sources = set()
    try:
        out = subprocess.run(["pactl", "list", "sources", "short"],
                             capture_output=True, text=True, timeout=2).stdout
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                sources.add(parts[1])
    except (OSError, subprocess.TimeoutExpired):
        pass

    aec_active = AEC_SOURCE in sources
    denoise_active = DENOISE_SOURCE in sources
    linked_monitors = []
    denoise_linked_to_aec = False
    try:
        pw_out = subprocess.run(["pw-link", "-l"], capture_output=True, text=True, timeout=2).stdout
        cur_node = ""
        for raw in pw_out.splitlines():
            if not raw.startswith(" ") and raw.strip():
                cur_node = raw.strip()
                continue
            s = raw.strip()
            if s.startswith("|<-"):
                src = s[3:].strip()
                if any(k in cur_node for k in ("fogg-echo-cancel-monitor", "echo-cancel-sink")) and ":monitor_" in src:
                    linked_monitors.append(src)
                if "fogg-denoise-capture" in cur_node and AEC_SOURCE in src:
                    denoise_linked_to_aec = True
    except (OSError, subprocess.TimeoutExpired):
        pass

    has_fl = any(m.endswith(":monitor_FL") for m in linked_monitors)
    has_fr = any(m.endswith(":monitor_FR") for m in linked_monitors)
    stereo_ref = has_fl and has_fr
    plugin = denoise_plugin_path()
    return {
        "aec_active": aec_active,
        "stereo_ref": stereo_ref,
        "linked_monitors": linked_monitors,
        "conf_installed": os.path.isfile(aec_conf),
        "conf_path": aec_conf,
        "denoise_active": denoise_active,
        "denoise_linked_to_aec": denoise_linked_to_aec,
        "denoise_conf_installed": os.path.isfile(denoise_conf),
        "denoise_conf_path": denoise_conf,
        "denoise_plugin": plugin,
        "active_source": DENOISE_SOURCE if denoise_active else (AEC_SOURCE if aec_active else "@DEFAULT_SOURCE@"),
    }


def download_deepfilter_ladspa(dest_dir=None, timeout=90):
    """Download the official prebuilt DeepFilterNet LADSPA plugin (.so) rootlessly."""
    import urllib.request
    existing = denoise_plugin_path()
    if existing:
        return existing
    target_dir = os.path.expanduser(dest_dir or "~/.local/share/fogg/ladspa")
    os.makedirs(target_dir, exist_ok=True)
    dst = os.path.join(target_dir, "libdeep_filter_ladspa.so")
    tmp = f"{dst}.tmp.{os.getpid()}"
    try:
        req = urllib.request.Request(DEEPFILTER_RELEASE_URL, headers={"User-Agent": "fogg"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as out:
            while True:
                chunk = r.read(131072)
                if not chunk:
                    break
                out.write(chunk)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dst)
        return dst
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise Problem(f"Could not download DeepFilterNet LADSPA plugin: {e}") from e


def install_pipewire_audio_configs(denoise=None, attenuation_db=60.0, restart=True, config_home=None):
    """Install/update stereo PipeWire AEC config and optional post-AEC DeepFilterNet filter-chain."""
    import subprocess
    cfg_root = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    pw_dir = os.path.join(cfg_root, "pipewire", "pipewire.conf.d")
    os.makedirs(pw_dir, exist_ok=True)

    aec_src = os.path.join(HERE, "pipewire", AEC_CONF_NAME)
    if not os.path.isfile(aec_src):
        raise Problem(f"Missing PipeWire AEC template: {aec_src}")
    denoise_dst = os.path.join(pw_dir, DENOISE_CONF_NAME)
    want_denoise = os.path.isfile(denoise_dst) if denoise is None else bool(denoise)

    plugin_path = ""
    if want_denoise:
        plugin_path = denoise_plugin_path()
        if not plugin_path:
            raise Problem(
                "DeepFilterNet LADSPA plugin not installed. Run `fogg audio denoise install` "
                "(or install `deepfilternet-ladspa`) first."
            )

    with open(aec_src, encoding="utf-8") as f:
        aec_text = f.read()
    # Disable WebRTC built-in noise suppression when DeepFilterNet runs after AEC
    # to avoid double-suppression ("watery") speech artifacts.
    ns_val = "false" if want_denoise else "true"
    aec_text = aec_text.replace("webrtc.noise_suppression = true", f"webrtc.noise_suppression = {ns_val}")
    aec_text = aec_text.replace("webrtc.noise_suppression = false", f"webrtc.noise_suppression = {ns_val}")

    aec_dst = os.path.join(pw_dir, AEC_CONF_NAME)
    tmp_aec = f"{aec_dst}.tmp.{os.getpid()}"
    with open(tmp_aec, "w", encoding="utf-8") as f:
        f.write(aec_text)
    os.replace(tmp_aec, aec_dst)

    if want_denoise:
        dn_src = os.path.join(HERE, "pipewire", DENOISE_CONF_NAME)
        if not os.path.isfile(dn_src):
            raise Problem(f"Missing PipeWire denoise template: {dn_src}")
        with open(dn_src, encoding="utf-8") as f:
            dn_text = f.read()
        att = max(10.0, min(100.0, float(attenuation_db)))
        dn_text = dn_text.replace("__DEEPFILTER_PLUGIN__", plugin_path).replace("__ATTENUATION_DB__", f"{att:.1f}")
        tmp_dn = f"{denoise_dst}.tmp.{os.getpid()}"
        with open(tmp_dn, "w", encoding="utf-8") as f:
            f.write(dn_text)
        os.replace(tmp_dn, denoise_dst)
    elif denoise is False and os.path.isfile(denoise_dst):
        try:
            os.unlink(denoise_dst)
        except OSError:
            pass

    restarted = False
    if restart:
        try:
            subprocess.run(
                ["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"],
                capture_output=True, text=True, timeout=15,
            )
            restarted = True
            time.sleep(1.0)
            if _systemctl("is-active", WAKE_UNIT).stdout.strip() == "active":
                _systemctl("restart", WAKE_UNIT)
        except (OSError, subprocess.TimeoutExpired):
            restarted = False

    return {
        "aec_conf": aec_dst,
        "denoise_enabled": want_denoise,
        "denoise_conf": denoise_dst if want_denoise else "",
        "denoise_plugin": plugin_path,
        "restarted": restarted,
    }


def _audio_ignored(name, ignore):
    low = (name or "").strip().lower()
    return any(low == pat or low.startswith(pat + ".") for pat in ignore)


def _mpris_pause_playing(ignore=()):
    """Pause every MPRIS player currently in Playing state. Returns bus names paused."""
    import shutil
    import subprocess
    if not shutil.which("busctl"):
        return []
    try:
        out = subprocess.run(["busctl", "--user", "list", "--no-pager", "--no-legend"],
                             capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    prefix, paused = "org.mpris.MediaPlayer2.", []
    for line in out.splitlines():
        bus = (line.split() or [""])[0]
        if not bus.startswith(prefix) or _audio_ignored(bus[len(prefix):], ignore):
            continue
        try:
            st = subprocess.run(["busctl", "--user", "get-property", bus, "/org/mpris/MediaPlayer2",
                                 "org.mpris.MediaPlayer2.Player", "PlaybackStatus"],
                                capture_output=True, text=True, timeout=1.5).stdout
            if '"Playing"' in st and subprocess.run(
                ["busctl", "--user", "call", bus, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player", "Pause"],
                capture_output=True, text=True, timeout=1.5,
            ).returncode == 0:
                paused.append(bus)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return paused


def _mpris_resume(players):
    import shutil
    import subprocess
    if not players or not shutil.which("busctl"):
        return
    for bus in players:
        try:
            subprocess.run(["busctl", "--user", "call", bus, "/org/mpris/MediaPlayer2",
                            "org.mpris.MediaPlayer2.Player", "Play"],
                           capture_output=True, text=True, timeout=1.5)
        except (OSError, subprocess.TimeoutExpired):
            continue


def _parse_sink_inputs(text):
    """Parse `pactl list sink-inputs` into [{id, corked, mute, volumes, volume_pcts, volume_pct, props}]."""
    import re
    items = []
    for block in text.split("Sink Input #")[1:]:
        lines = block.splitlines()
        m_id = re.match(r"\s*(\d+)", lines[0]) if lines else None
        if not m_id:
            continue
        item = {
            "id": int(m_id.group(1)),
            "corked": False,
            "mute": False,
            "volumes": [],
            "volume_pcts": [],
            "volume_pct": None,
            "props": {},
        }
        in_volume = False
        for s in (ln.strip() for ln in lines[1:]):
            if in_volume:
                if s.startswith("balance"):
                    in_volume = False
                    continue
                pairs = re.findall(r"(\d+)\s*/\s*(\d+)%", s)
                if pairs and not s.startswith(("Base Volume:", "Buffer Latency:", "Sink Latency:", "Resample", "Properties:")):
                    item["volumes"].extend(int(v) for v, _ in pairs)
                    item["volume_pcts"].extend(int(p) for _, p in pairs)
                    continue
                in_volume = False
            if s.startswith("Corked:"):
                item["corked"] = s.split(":", 1)[1].strip().lower() == "yes"
            elif s.startswith("Mute:"):
                item["mute"] = s.split(":", 1)[1].strip().lower() == "yes"
            elif s.startswith("Volume:"):
                in_volume = True
                pairs = re.findall(r"(\d+)\s*/\s*(\d+)%", s)
                if pairs:
                    item["volumes"].extend(int(v) for v, _ in pairs)
                    item["volume_pcts"].extend(int(p) for _, p in pairs)
                else:
                    pcts = [int(m) for m in re.findall(r"\b(\d+)%", s)]
                    item["volume_pcts"].extend(pcts)
            elif "=" in s:
                k, _, v = s.partition("=")
                item["props"][k.strip()] = v.strip().strip('"')
        if item["volume_pcts"]:
            item["volume_pct"] = max(item["volume_pcts"])
        items.append(item)
    return items


def _mpris_any_playing(ignore=()):
    """True when any non-ignored MPRIS player reports PlaybackStatus == Playing."""
    import shutil
    import subprocess
    if not shutil.which("busctl"):
        return False
    try:
        out = subprocess.run(
            ["busctl", "--user", "list", "--no-pager", "--no-legend"],
            capture_output=True, text=True, timeout=1.5,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    prefix = "org.mpris.MediaPlayer2."
    for line in out.splitlines():
        bus = (line.split() or [""])[0]
        if not bus.startswith(prefix) or _audio_ignored(bus[len(prefix):], ignore):
            continue
        try:
            st = subprocess.run(
                ["busctl", "--user", "get-property", bus, "/org/mpris/MediaPlayer2",
                 "org.mpris.MediaPlayer2.Player", "PlaybackStatus"],
                capture_output=True, text=True, timeout=1.0,
            ).stdout
            if '"Playing"' in st:
                return True
        except (OSError, subprocess.TimeoutExpired):
            continue
    return False


def _list_sink_inputs():
    """Return `(items, ok)` from `pactl list sink-inputs`."""
    import shutil
    import subprocess
    if not shutil.which("pactl"):
        return [], False
    try:
        r = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return [], False
    if r.returncode != 0:
        return [], False
    return _parse_sink_inputs(r.stdout or ""), True


def _is_duckable_sink_input(item, ignore=()):
    props = item.get("props") or {}
    mclass = props.get("media.class", "")
    if item.get("corked") or item.get("mute") or (mclass and mclass != "Stream/Output/Audio"):
        return False
    ids = (
        props.get("application.id", "").lower(),
        props.get("application.name", "").lower(),
        props.get("application.process.binary", "").lower(),
    )
    if ids[0] == "fogg" or ids[1] == "fogg" or ids[2] == "voxtype" or any(_audio_ignored(v, ignore) for v in ids):
        return False
    return True


def _active_sink_input_items(ignore=()):
    """Return parsed dicts of active (uncorked, unmuted) non-fogg PipeWire playback streams."""
    items, ok = _list_sink_inputs()
    if not ok:
        return []
    return [item for item in items if _is_duckable_sink_input(item, ignore)]


def _active_sink_inputs(ignore=()):
    """Return IDs of active (uncorked, unmuted) non-fogg PipeWire playback streams."""
    return [item["id"] for item in _active_sink_input_items(ignore)]


def other_audio_playing(cfg=None):
    """True when any audible non-fogg audio stream is actively playing.

    When `pactl` is available, PipeWire/PulseAudio sink-inputs are the ground
    truth so muted or corked browser tabs (whose MPRIS still reports Playing)
    are never mistaken for audible playback.
    """
    import shutil
    ignore = audio_settings(cfg)["ignore"] if cfg is not None else []
    if shutil.which("pactl"):
        return bool(_active_sink_inputs(ignore))
    return _mpris_any_playing(ignore)


def _compute_ducked_volumes(item, duck_level):
    """Compute `(orig_vols, ducked_vols, orig_pct, ducked_pct)` for a stream, or None to skip."""
    level = max(5, min(100, int(round(float(duck_level)))))
    if level >= 100:
        return None
    vols = [int(v) for v in (item.get("volumes") or ())]
    if vols:
        if all(v <= 0 for v in vols):
            return None
        ducked_vols = [max(1, int(round(v * level / 100.0))) if v > 0 else 0 for v in vols]
        if ducked_vols == vols:
            return None
        orig_pct = item.get("volume_pct")
        ducked_pct = max(1, int(round(orig_pct * level / 100.0))) if orig_pct else None
        return vols, ducked_vols, orig_pct, ducked_pct
    orig_pct = item.get("volume_pct")
    if orig_pct is not None:
        orig_pct = int(orig_pct)
        if orig_pct <= 0:
            return None
        ducked_pct = max(1, int(round(orig_pct * level / 100.0)))
        if ducked_pct == orig_pct:
            return None
        return [], [], orig_pct, ducked_pct
    # Stream without parsed Volume header: assume 100% original volume.
    return [], [], 100, level


def _build_duck_record(item, duck_level):
    comp = _compute_ducked_volumes(item, duck_level)
    if comp is None:
        return None
    orig_vols, ducked_vols, orig_pct, ducked_pct = comp
    props = item.get("props") or {}
    return {
        "id": int(item["id"]),
        "volumes": orig_vols,
        "volume_pct": orig_pct,
        "mute": bool(item.get("mute", False)),
        "ducked_volumes": ducked_vols,
        "ducked_pct": ducked_pct,
        "app_id": props.get("application.id", ""),
        "app_name": props.get("application.name", ""),
        "binary": props.get("application.process.binary", ""),
        "media_name": props.get("media.name", ""),
        "pid": props.get("application.process.id", ""),
        "restore_id": props.get("module-stream-restore.id", ""),
        "ducked_at": time.time(),
    }


def _pactl_set_sink_input_volume(sid, volumes=None, pct=None):
    """Apply exact per-channel raw PA volumes (or percentage fallback) to sink-input `sid`."""
    import subprocess
    if volumes:
        args = [str(max(0, int(v))) for v in volumes]
    elif pct is not None:
        args = [f"{max(0, int(pct))}%"]
    else:
        return False
    try:
        return subprocess.run(
            ["pactl", "set-sink-input-volume", str(sid), *args],
            capture_output=True, timeout=1.5,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _ramp_fraction(step_idx, total_steps, ease="out"):
    import math
    if total_steps <= 1:
        return 1.0
    t = max(0.0, min(1.0, step_idx / float(total_steps)))
    if ease == "in_out":
        return 0.5 - 0.5 * math.cos(math.pi * t)
    return 1.0 - ((1.0 - t) ** 3)


def _pactl_ramp_sink_inputs(pairs, fade_ms=0, ease="out"):
    """Smoothly ramp [(sid, from_vols, to_vols, from_pct, to_pct)] over `fade_ms` ms."""
    if not pairs:
        return set()
    fade = max(0, int(fade_ms or 0))
    if fade < 40:
        ok_ids = set()
        for sid, _fv, tv, _fp, tp in pairs:
            if _pactl_set_sink_input_volume(sid, volumes=tv or None, pct=tp):
                ok_ids.add(sid)
        return ok_ids
    steps = max(2, min(8, fade // 35))
    step_s = (fade / 1000.0) / steps
    ok_ids = set()
    for i in range(1, steps + 1):
        frac = _ramp_fraction(i, steps, ease=ease)
        is_last = (i == steps)
        for sid, fv, tv, fp, tp in pairs:
            if tv and fv and len(fv) == len(tv):
                cur_v = tv if is_last else [max(1, int(round(a + (b - a) * frac))) if (a > 0 or b > 0) else 0 for a, b in zip(fv, tv)]
                ok = _pactl_set_sink_input_volume(sid, volumes=cur_v)
            elif tp is not None and fp is not None:
                cur_p = tp if is_last else max(1, int(round(fp + (tp - fp) * frac)))
                ok = _pactl_set_sink_input_volume(sid, pct=cur_p)
            else:
                ok = _pactl_set_sink_input_volume(sid, volumes=tv or None, pct=tp)
            if is_last and ok:
                ok_ids.add(sid)
        if not is_last:
            time.sleep(step_s)
    return ok_ids


def _sink_inputs_duck_active(ignore=(), duck_level=25, existing_ducked=None, on_plan=None, skip_players=(),
                             fade_ms=0, preloaded_items=None):
    """Lower active non-fogg PipeWire playback streams to `duck_level`% of their current volume.

    Never mutes streams and never overwrites original volumes of streams already
    in `existing_ducked`. Skips streams belonging to players in `skip_players`
    (already ducked through a visible UI mechanism). If `on_plan` is provided,
    it is called with the planned records BEFORE mutating PipeWire (write-ahead
    persistence for crash recovery).
    """
    existing_ids = {str(k) for k in (existing_ducked or ())}
    planned = {}
    items = (
        [it for it in preloaded_items if _is_duckable_sink_input(it, ignore)]
        if preloaded_items is not None
        else _active_sink_input_items(ignore)
    )
    for item in items:
        key = str(item["id"])
        if key in existing_ids:
            continue
        if skip_players and any(_player_matches_sink_input(pl, item) for pl in skip_players):
            continue
        rec = _build_duck_record(item, duck_level)
        if rec is not None:
            planned[key] = rec
    if not planned:
        return {}
    if on_plan is not None:
        on_plan(planned)
    pairs = [
        (rec["id"], rec["volumes"], rec["ducked_volumes"], rec["volume_pct"], rec["ducked_pct"])
        for rec in planned.values()
    ]
    ok_ids = _pactl_ramp_sink_inputs(pairs, fade_ms=fade_ms, ease="out")
    return {key: rec for key, rec in planned.items() if rec["id"] in ok_ids}


def _sink_inputs_unmute(ids):
    """Unmute legacy sink-input IDs (used only when recovering pre-ducking state files)."""
    import shutil
    import subprocess
    if not ids or not shutil.which("pactl"):
        return
    for sid in ids:
        try:
            subprocess.run(["pactl", "set-sink-input-mute", str(sid), "0"], capture_output=True, timeout=1.5)
        except (OSError, subprocess.TimeoutExpired):
            continue


_LAST_LEARNED_DUCK_LEVELS = []


def _infer_learned_duck_level(orig_val, cur_val):
    """Infer a new `audio.duck_level` (5..99) from a manual change during ducking, or None."""
    try:
        orig = float(orig_val)
        cur = float(cur_val)
    except (TypeError, ValueError):
        return None
    if orig <= 0.0 or cur <= 0.0:
        return None
    # If the user restored to full/higher volume (>= 98% of original), respect it
    # without silently disabling ducking to 100%.
    if cur >= orig * 0.98:
        return None
    pct = int(round((cur / orig) * 100.0))
    return normalize_setting("audio", "duck_level", min(99, max(5, pct)))


def _persist_learned_duck_level(cfg, levels):
    """Store a manually adjusted duck level into user config.toml and in-memory `cfg`."""
    valid = []
    for lv in (levels or ()):
        try:
            n = int(round(float(lv)))
        except (TypeError, ValueError):
            continue
        if 5 <= n <= 99:
            valid.append(n)
    if not valid:
        return None
    target_level = normalize_setting("audio", "duck_level", int(round(sum(valid) / len(valid))))
    if isinstance(cfg, dict):
        aud_tbl = cfg.setdefault("audio", {})
        if isinstance(aud_tbl, dict):
            aud_tbl["duck_level"] = target_level
    env_cfg = os.environ.get("FOGG_CONFIG")
    cfg_fp = cfg.get("_path") if isinstance(cfg, dict) else None
    target_path = None
    if env_cfg:
        target_path = env_cfg
    elif cfg_fp:
        repo_cfg = os.path.realpath(os.path.join(HERE, "config.toml"))
        target_path = user_config_path(create=True) if os.path.realpath(cfg_fp) == repo_cfg else cfg_fp
    if target_path:
        try:
            update_config({("audio", "duck_level"): target_level}, path=target_path)
        except (Problem, OSError):
            pass
    return target_level


def _stream_volume_manually_changed(rec, item):
    """True when the user manually changed `item`'s volume away from what fogg ducked it to."""
    orig_vols = rec.get("volumes") or []
    cur_vols = item.get("volumes") or []
    duck_vols = rec.get("ducked_volumes") or []
    if cur_vols and duck_vols:
        orig_max = max(orig_vols) if orig_vols else max(max(cur_vols), max(duck_vols), 65536)
        cur_max = max(cur_vols)
        duck_max = max(duck_vols)
        tol = max(983, int(orig_max * 0.02))
        return abs(cur_max - duck_max) > tol
    cur_pct = item.get("volume_pct")
    duck_pct = rec.get("ducked_pct")
    if cur_pct is not None and duck_pct is not None:
        return abs(int(cur_pct) - int(duck_pct)) > 2
    return False


def _stream_looks_ducked_or_muted(rec, item):
    """True if `item` still appears lowered from `rec` or wrongly muted."""
    if (not rec.get("mute", False)) and bool(item.get("mute")):
        return True
    orig_vols = rec.get("volumes") or []
    cur_vols = item.get("volumes") or []
    duck_vols = rec.get("ducked_volumes") or []
    if orig_vols and cur_vols and duck_vols:
        orig_max = max(orig_vols)
        cur_max = max(cur_vols)
        duck_max = max(duck_vols)
        tol = max(1966, int(orig_max * 0.05))
        if cur_max < orig_max and cur_max <= duck_max + tol:
            return True
    orig_pct = rec.get("volume_pct")
    cur_pct = item.get("volume_pct")
    duck_pct = rec.get("ducked_pct")
    if orig_pct is not None and cur_pct is not None and duck_pct is not None:
        if cur_pct < orig_pct and cur_pct <= duck_pct + 5:
            return True
    return False


def _match_recreated_stream(rec, current_items, used_ids):
    """Match a recreated PipeWire stream (new sink-input ID) belonging to the same ducked app."""
    best, best_score = None, 0
    rec_restore = (rec.get("restore_id") or "").strip().lower()
    rec_pid = str(rec.get("pid") or "").strip()
    rec_app_id = (rec.get("app_id") or "").strip().lower()
    rec_name = (rec.get("app_name") or "").strip().lower()
    rec_bin = (rec.get("binary") or "").strip().lower()

    for item in current_items:
        sid = item["id"]
        if sid in used_ids:
            continue
        props = item.get("props") or {}
        app_id = props.get("application.id", "").strip().lower()
        app_name = props.get("application.name", "").strip().lower()
        binary = props.get("application.process.binary", "").strip().lower()
        if app_id == "fogg" or app_name == "fogg" or binary == "voxtype":
            continue
        if not _stream_looks_ducked_or_muted(rec, item):
            continue
        restore_id = props.get("module-stream-restore.id", "").strip().lower()
        pid = str(props.get("application.process.id", "")).strip()
        score = 0
        if rec_restore and restore_id and rec_restore == restore_id:
            score = 4
        elif rec_pid and pid and rec_pid == pid and ((rec_name and rec_name == app_name) or (rec_bin and rec_bin == binary)):
            score = 3
        elif rec_app_id and app_id and rec_app_id == app_id:
            score = 2
        elif (rec_bin and binary and rec_bin == binary) or (rec_name and app_name and rec_name == app_name):
            score = 1
        if score > best_score:
            best, best_score = item, score
    return best


def _sink_inputs_restore(ducked, legacy_muted_ids=(), learned_levels=None, fade_ms=0):
    """Restore previously ducked streams to their exact original volume and mute state.

    Matches by exact sink-input ID first, then falls back to matching recreated
    streams for the same app (e.g. when Chromium recreates a stream and
    WirePlumber carries over the ducked volume). Respects manual volume changes
    made while ducked and records inferred duck levels into `learned_levels`
    (or `_LAST_LEARNED_DUCK_LEVELS`). Returns a dict of any records that could
    not be restored due to transient PipeWire/pactl failure.
    """
    import shutil
    import subprocess
    if (not ducked and not legacy_muted_ids) or not shutil.which("pactl"):
        return {}
    if legacy_muted_ids:
        _sink_inputs_unmute(legacy_muted_ids)
    if not ducked:
        return {}
    current_items, ok = _list_sink_inputs()
    if not ok:
        # PipeWire/pactl failed temporarily: keep all records so recovery retries later.
        return dict(ducked)
    by_id = {item["id"]: item for item in current_items}
    used_ids = set()
    remaining = {}
    learned_sink = learned_levels if learned_levels is not None else _LAST_LEARNED_DUCK_LEVELS
    ramp_targets = []
    for key, rec in ducked.items():
        if not isinstance(rec, dict):
            continue
        try:
            orig_id = int(rec.get("id", key))
        except (TypeError, ValueError):
            continue
        target = by_id.get(orig_id)
        matched_exact = target is not None
        if target is None:
            target = _match_recreated_stream(rec, current_items, used_ids)
        if target is None:
            continue
        sid = target["id"]
        used_ids.add(sid)
        if matched_exact and _stream_volume_manually_changed(rec, target):
            # User manually adjusted this stream's volume while ducked: respect their choice
            # and learn the adjusted ratio as the new duck level if below original volume.
            want_mute = bool(rec.get("mute", False))
            cur_mute = bool(target.get("mute", False))
            if not cur_mute and cur_mute == want_mute:
                orig_vols = rec.get("volumes") or []
                cur_vols = target.get("volumes") or []
                inferred = None
                if orig_vols and cur_vols:
                    inferred = _infer_learned_duck_level(max(orig_vols), max(cur_vols))
                elif rec.get("volume_pct") and target.get("volume_pct") is not None:
                    inferred = _infer_learned_duck_level(rec.get("volume_pct"), target.get("volume_pct"))
                if inferred is not None:
                    learned_sink.append(inferred)
            continue
        want_mute = bool(rec.get("mute", False))
        cur_mute = bool(target.get("mute", False))
        mute_ok = True
        if cur_mute != want_mute:
            try:
                mute_ok = subprocess.run(
                    ["pactl", "set-sink-input-mute", str(sid), "1" if want_mute else "0"],
                    capture_output=True, timeout=1.5,
                ).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                mute_ok = False
        orig_vols = rec.get("volumes") or None
        orig_pct = rec.get("volume_pct")
        if orig_vols or orig_pct is not None:
            ramp_targets.append((str(key), rec, sid, target.get("volumes") or rec.get("ducked_volumes") or [],
                                 orig_vols or [], target.get("volume_pct") or rec.get("ducked_pct"), orig_pct, mute_ok))
        elif not mute_ok:
            remaining[str(key)] = rec
    if ramp_targets:
        pairs = [(sid, fv, tv, fp, tp) for _, _, sid, fv, tv, fp, tp, _ in ramp_targets]
        ok_ids = _pactl_ramp_sink_inputs(pairs, fade_ms=fade_ms, ease="in_out")
        for key_s, rec, sid, _, _, _, _, mute_ok in ramp_targets:
            if not (sid in ok_ids and mute_ok):
                remaining[key_s] = rec
    return remaining


def _browser_bridge_dir():
    return os.path.join(RUN, "browser_bridge")


def _browser_bridge_sockets():
    d = _browser_bridge_dir()
    if not os.path.isdir(d):
        return []
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".sock"))
    except OSError:
        return []
    return [os.path.join(d, n) for n in names]


def _browser_bridge_call(sock_path, payload, timeout=0.6):
    """Send one JSON-line request to a live fogg browser bridge socket."""
    import json
    import socket as _socket
    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf and len(buf) < 262144:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        line = buf.split(b"\n", 1)[0].strip()
        if not line:
            return None
        data = json.loads(line.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (ConnectionRefusedError, FileNotFoundError):
        try:
            os.unlink(sock_path)
        except OSError:
            pass
        return None
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def _browser_bridge_ping_all(timeout=0.4):
    """Return info dicts for all live browser media bridges."""
    live = []
    for sp in _browser_bridge_sockets():
        resp = _browser_bridge_call(sp, {"cmd": "ping"}, timeout=timeout)
        if isinstance(resp, dict) and resp.get("ok"):
            live.append({
                "socket": sp,
                "browser": str(resp.get("browser") or ""),
                "browser_binary": str(resp.get("browser_binary") or resp.get("browser") or "chromium"),
                "browser_pid": int(resp.get("browser_pid") or 0),
                "audible_tabs": int(resp.get("audible_tabs") or 0),
                "version": str(resp.get("version") or ""),
            })
    return live


def _browser_ducked_ignore_apps(browser_ducked):
    """Return lowercase app tokens for browsers already visibly ducked via the bridge."""
    apps = []
    for rec in (browser_ducked or {}).values():
        if not isinstance(rec, dict) or int(rec.get("count") or 0) <= 0:
            continue
        raw = str(rec.get("browser_binary") or rec.get("browser") or "").strip().lower()
        cands = []
        if raw:
            cands.append(raw)
        if "chromium" in raw:
            cands.extend(("chromium", "chromium-browser"))
        elif "chrome" in raw:
            cands.extend(("chrome", "google-chrome", "google chrome"))
        elif "brave" in raw:
            cands.extend(("brave", "brave-browser"))
        elif "vivaldi" in raw:
            cands.extend(("vivaldi", "vivaldi-bin"))
        elif "firefox" in raw:
            cands.append("firefox")
        for tok in cands:
            if tok and tok not in apps:
                apps.append(tok)
    return apps


def _browser_bridge_duck_active(ignore=(), duck_level=25, existing_ducked=None, on_plan=None, fade_ms=0):
    """Visibly duck playing browser tabs (YouTube, HTML5 media) via live browser bridge sockets."""
    level = max(5, min(100, int(round(float(duck_level)))))
    if level >= 100:
        return {}
    existing = set((existing_ducked or {}).keys())
    sockets = _browser_bridge_sockets()
    if not sockets:
        return {}
    ducked = {}
    req_payload = {"cmd": "duck", "level": level}
    if int(fade_ms or 0) > 0:
        req_payload["fade_ms"] = int(fade_ms)
    for sp in sockets:
        if sp in existing:
            continue
        if ignore:
            info = _browser_bridge_call(sp, {"cmd": "ping"}, timeout=0.35)
            if not isinstance(info, dict) or not info.get("ok"):
                continue
            b_bin = str(info.get("browser_binary") or info.get("browser") or "").strip().lower()
            if b_bin and _audio_ignored(b_bin, ignore):
                continue
        resp = _browser_bridge_call(sp, req_payload, timeout=0.75)
        if not isinstance(resp, dict) or not resp.get("ok"):
            continue
        count = int(resp.get("count") or 0)
        tabs = resp.get("ducked_tabs") or []
        if count <= 0 and not tabs:
            continue
        rec = {
            "socket": sp,
            "browser_pid": int(resp.get("browser_pid") or 0),
            "browser_binary": str(resp.get("browser_binary") or "chromium"),
            "tabs": tabs,
            "count": count or len(tabs),
            "ducked_at": time.time(),
        }
        ducked[sp] = rec
    if ducked and on_plan is not None:
        on_plan(ducked)
    return ducked


def _browser_bridge_restore(browser_ducked, learned_levels=None, fade_ms=0):
    """Restore browser tabs previously ducked via the bridge, respecting manual user overrides."""
    if not browser_ducked:
        return {}
    remaining = {}
    learned_sink = learned_levels if learned_levels is not None else _LAST_LEARNED_DUCK_LEVELS
    for key, rec in browser_ducked.items():
        if not isinstance(rec, dict):
            continue
        sp = str(rec.get("socket") or key)
        if not sp or not os.path.exists(sp):
            continue
        tab_ids = [
            int(t["tabId"]) for t in (rec.get("tabs") or [])
            if isinstance(t, dict) and isinstance(t.get("tabId"), int)
        ]
        req_payload = {"cmd": "restore", "tabs": tab_ids}
        if int(fade_ms or 0) > 0:
            req_payload["fade_ms"] = int(fade_ms)
        resp = _browser_bridge_call(sp, req_payload, timeout=0.75)
        if resp is None:
            # Keep only if socket still exists (transient timeout); dead sockets were unlinked.
            if os.path.exists(sp):
                remaining[str(key)] = rec
        elif not resp.get("ok"):
            remaining[str(key)] = rec
        else:
            for lv in (resp.get("manual_levels") or ()):
                try:
                    n = int(round(float(lv)))
                except (TypeError, ValueError):
                    continue
                if 5 <= n <= 99:
                    learned_sink.append(n)
    return remaining


def _browser_bridge_paths(config_home=None):
    cfg_root = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    ext_dir = os.path.join(HERE, "browser", "chromium-extension")
    host_bin = os.path.join(HERE, "browser", "fogg-browser-bridge")
    flags_file = os.path.join(cfg_root, "chromium-flags.conf")
    host_dirs = [os.path.join(cfg_root, "chromium", "NativeMessagingHosts")]
    for extra in ("google-chrome", "BraveSoftware/Brave-Browser"):
        base = os.path.join(cfg_root, extra)
        if os.path.isdir(base):
            host_dirs.append(os.path.join(base, "NativeMessagingHosts"))
    return cfg_root, ext_dir, host_bin, flags_file, host_dirs


def _update_chromium_load_extension(flags_file, ext_dir, add=True):
    """Add or remove `ext_dir` from `--load-extension=...` in chromium-flags.conf. Returns changed bool."""
    import shutil
    ext_norm = os.path.realpath(ext_dir) if os.path.exists(ext_dir) else os.path.abspath(ext_dir)
    if not os.path.exists(flags_file):
        if not add:
            return False
        os.makedirs(os.path.dirname(flags_file), exist_ok=True)
        with open(flags_file, "w", encoding="utf-8") as f:
            f.write(f"--load-extension={ext_norm}\n")
        return True
    with open(flags_file, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()
    found_idx = None
    for idx, line in enumerate(lines):
        if line.strip().startswith("--load-extension="):
            found_idx = idx
            break
    new_lines = list(lines)
    changed = False
    if found_idx is not None:
        raw_val = lines[found_idx].strip()[len("--load-extension="):]
        parts = [p.strip() for p in raw_val.split(",") if p.strip()]
        norm_set = {os.path.realpath(os.path.expanduser(p)) if os.path.exists(os.path.expanduser(p)) else os.path.abspath(os.path.expanduser(p)) for p in parts}
        if add:
            if ext_norm not in norm_set and ext_dir not in parts:
                parts.append(ext_norm)
                new_lines[found_idx] = "--load-extension=" + ",".join(parts)
                changed = True
        else:
            kept = [
                p for p in parts
                if p != ext_dir and (os.path.realpath(os.path.expanduser(p)) if os.path.exists(os.path.expanduser(p)) else os.path.abspath(os.path.expanduser(p))) != ext_norm
            ]
            if len(kept) != len(parts):
                changed = True
                if kept:
                    new_lines[found_idx] = "--load-extension=" + ",".join(kept)
                else:
                    new_lines.pop(found_idx)
    elif add:
        new_lines.append(f"--load-extension={ext_norm}")
        changed = True
    if not changed:
        return False
    shutil.copy2(flags_file, f"{flags_file}.bak.{int(time.time())}")
    tmp_fp = f"{flags_file}.tmp.{os.getpid()}"
    with open(tmp_fp, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + ("\n" if new_lines else ""))
    os.replace(tmp_fp, flags_file)
    return True


def browser_bridge_install(config_home=None):
    """Install Chromium extension flag and Native Messaging host manifest for visible browser ducking."""
    import json
    _, ext_dir, host_bin, flags_file, host_dirs = _browser_bridge_paths(config_home)
    if not os.path.isdir(ext_dir) or not os.path.isfile(host_bin):
        raise Problem("Browser bridge files are missing from the fogg installation.")
    manifest = {
        "name": BROWSER_BRIDGE_HOST_NAME,
        "description": "fogg visible browser media volume bridge",
        "path": os.path.realpath(host_bin),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{BROWSER_BRIDGE_EXT_ID}/"],
    }
    written_hosts = []
    for hdir in host_dirs:
        os.makedirs(hdir, exist_ok=True)
        dst = os.path.join(hdir, f"{BROWSER_BRIDGE_HOST_NAME}.json")
        tmp = f"{dst}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
            f.write("\n")
        os.replace(tmp, dst)
        written_hosts.append(dst)
    flags_changed = _update_chromium_load_extension(flags_file, ext_dir, add=True)
    return {
        "hosts": written_hosts,
        "flags_file": flags_file,
        "flags_changed": flags_changed,
        "extension_dir": os.path.realpath(ext_dir),
    }


def browser_bridge_uninstall(config_home=None):
    """Remove Native Messaging host manifests and Chromium extension flag."""
    _, ext_dir, _, flags_file, host_dirs = _browser_bridge_paths(config_home)
    removed_hosts = []
    for hdir in host_dirs:
        dst = os.path.join(hdir, f"{BROWSER_BRIDGE_HOST_NAME}.json")
        if os.path.exists(dst):
            os.unlink(dst)
            removed_hosts.append(dst)
    flags_changed = _update_chromium_load_extension(flags_file, ext_dir, add=False)
    return {"removed_hosts": removed_hosts, "flags_file": flags_file, "flags_changed": flags_changed}


def browser_bridge_status(config_home=None):
    """Inspect installation and live connection state of the browser media bridge."""
    _, ext_dir, host_bin, flags_file, host_dirs = _browser_bridge_paths(config_home)
    ext_norm = os.path.realpath(ext_dir) if os.path.exists(ext_dir) else os.path.abspath(ext_dir)
    installed_hosts = [
        os.path.join(hdir, f"{BROWSER_BRIDGE_HOST_NAME}.json")
        for hdir in host_dirs
        if os.path.isfile(os.path.join(hdir, f"{BROWSER_BRIDGE_HOST_NAME}.json"))
    ]
    flags_configured = False
    if os.path.isfile(flags_file):
        try:
            with open(flags_file, encoding="utf-8") as f:
                flag_lines = f.read().splitlines()
            for line in flag_lines:
                if line.strip().startswith("--load-extension="):
                    parts = [p.strip() for p in line.strip()[len("--load-extension="):].split(",") if p.strip()]
                    for p in parts:
                        pn = os.path.realpath(os.path.expanduser(p)) if os.path.exists(os.path.expanduser(p)) else os.path.abspath(os.path.expanduser(p))
                        if p == ext_dir or pn == ext_norm:
                            flags_configured = True
                            break
        except OSError:
            pass
    live = _browser_bridge_ping_all()
    return {
        "installed_hosts": installed_hosts,
        "flags_file": flags_file,
        "flags_configured": flags_configured,
        "extension_dir": ext_norm,
        "host_bin": os.path.realpath(host_bin) if os.path.exists(host_bin) else host_bin,
        "live_bridges": live,
        "live_count": len(live),
    }


def _parse_busctl_double(text):
    import re
    m = re.search(r"^\s*d\s+(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", text or "", re.M)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _mpris_player_get_volume(player):
    """Read MPRIS `Player.Volume` float (0.0..1.0+) or None if unavailable."""
    import shutil
    import subprocess
    if not player:
        return None
    if player.get("backend") == "playerctl" or (not shutil.which("busctl") and shutil.which("playerctl")):
        try:
            r = subprocess.run(
                ["playerctl", "-p", player["name"], "volume"],
                capture_output=True, text=True, timeout=1.0,
            )
            if r.returncode == 0 and r.stdout.strip():
                return float(r.stdout.strip())
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return None
        return None
    if not shutil.which("busctl"):
        return None
    try:
        r = subprocess.run(
            ["busctl", "--user", "get-property", player["bus"], "/org/mpris/MediaPlayer2",
             "org.mpris.MediaPlayer2.Player", "Volume"],
            capture_output=True, text=True, timeout=1.0,
        )
        if r.returncode == 0:
            return _parse_busctl_double(r.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def _mpris_player_set_volume(player, volume):
    """Write MPRIS `Player.Volume` float. Returns True if command succeeded."""
    import shutil
    import subprocess
    if not player:
        return False
    val = f"{max(0.0, float(volume)):.4f}"
    if player.get("backend") == "playerctl" or (not shutil.which("busctl") and shutil.which("playerctl")):
        try:
            return subprocess.run(
                ["playerctl", "-p", player["name"], "volume", val],
                capture_output=True, text=True, timeout=1.0,
            ).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    if not shutil.which("busctl"):
        return False
    try:
        return subprocess.run(
            ["busctl", "--user", "set-property", player["bus"], "/org/mpris/MediaPlayer2",
             "org.mpris.MediaPlayer2.Player", "Volume", "d", val],
            capture_output=True, text=True, timeout=1.0,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _mpris_ramp_volume(player, from_vol, to_vol, fade_ms=0, ease="out"):
    fade = max(0, int(fade_ms or 0))
    if fade < 40 or abs(to_vol - from_vol) < 0.01:
        return _mpris_player_set_volume(player, to_vol)
    steps = max(2, min(7, fade // 45))
    step_s = (fade / 1000.0) / steps
    ok = False
    for i in range(1, steps + 1):
        frac = _ramp_fraction(i, steps, ease=ease)
        val = to_vol if i == steps else max(0.01, round(from_vol + (to_vol - from_vol) * frac, 4))
        ok = _mpris_player_set_volume(player, val)
        if i < steps:
            time.sleep(step_s)
    return ok


def _mpris_volumes_duck_active(ignore=(), duck_level=25, existing_ducked=None, on_plan=None, fade_ms=0):
    """Visibly duck playing MPRIS players that genuinely support writable `Player.Volume`.

    Reads back `Volume` after setting it so players with read-only stub `Volume`
    properties (such as Chromium/Firefox) are skipped and left for fallback.
    """
    level = max(5, min(100, int(round(float(duck_level)))))
    if level >= 100:
        return {}
    existing = set((existing_ducked or {}).keys())
    players = _mpris_list_players(ignore)
    if not players:
        return {}
    ducked = {}
    for p in players:
        bus = p.get("bus") or ""
        if not bus or bus in existing:
            continue
        if p.get("status") != "Playing":
            continue
        if _is_non_media_player(p) and not p.get("has_track"):
            continue
        orig_vol = _mpris_player_get_volume(p)
        if orig_vol is None or orig_vol <= 0.0:
            continue
        target_vol = max(0.01, round(orig_vol * level / 100.0, 4))
        if target_vol >= orig_vol - 0.005:
            continue
        rec = {
            "bus": bus,
            "name": p.get("name", ""),
            "pid": int(p.get("pid") or 0),
            "comm": p.get("comm", ""),
            "identity": p.get("identity", ""),
            "backend": p.get("backend", "busctl"),
            "orig_volume": orig_vol,
            "ducked_volume": target_vol,
            "ducked_at": time.time(),
        }
        if on_plan is not None:
            on_plan({bus: rec})
        if not _mpris_ramp_volume(p, orig_vol, target_vol, fade_ms=fade_ms, ease="out"):
            continue
        after_vol = _mpris_player_get_volume(p)
        if after_vol is None:
            continue
        expected_drop = abs(orig_vol - target_vol)
        tol = max(0.06, expected_drop * 0.45)
        if after_vol < orig_vol - 0.01 and abs(after_vol - target_vol) <= tol:
            rec["ducked_volume"] = after_vol
            ducked[bus] = rec
    return ducked


def _mpris_volumes_restore(mpris_ducked, learned_levels=None, fade_ms=0):
    """Restore MPRIS players' volume while respecting manual user changes during ducking."""
    if not mpris_ducked:
        return {}
    remaining = {}
    learned_sink = learned_levels if learned_levels is not None else _LAST_LEARNED_DUCK_LEVELS
    for bus, rec in mpris_ducked.items():
        if not isinstance(rec, dict):
            continue
        cur_vol = _mpris_player_get_volume(rec)
        if cur_vol is None:
            # Player closed or left D-Bus.
            continue
        try:
            orig_vol = float(rec.get("orig_volume"))
            ducked_vol = float(rec.get("ducked_volume"))
        except (TypeError, ValueError):
            continue
        tol = min(0.04, max(0.01, abs(orig_vol - ducked_vol) * 0.35))
        if abs(cur_vol - ducked_vol) > tol:
            # User manually changed the player's volume while ducked: respect it and learn new duck level!
            inferred = _infer_learned_duck_level(orig_vol, cur_vol)
            if inferred is not None:
                learned_sink.append(inferred)
            continue
        if not _mpris_ramp_volume(rec, cur_vol, orig_vol, fade_ms=fade_ms, ease="in_out"):
            remaining[str(bus)] = rec
    return remaining


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True


def _audio_state_path():
    return os.path.join(STATE_DIR, "audio_duck.json")


def audio_has_saved_state():
    return os.path.exists(_audio_state_path()) or os.path.exists(path("audio_pause.json"))


def _audio_clear_files():
    for fp in (_audio_state_path(), path("audio_pause.json")):
        try:
            os.unlink(fp)
        except OSError:
            pass


def _audio_load():
    fp = _audio_state_path()
    data = _read_json(fp, default=False) if os.path.exists(fp) else False
    if not isinstance(data, dict):
        data = _read_json(path("audio_pause.json"), default={})
    if not isinstance(data, dict):
        data = {}

    def _dict_of_dicts(raw):
        out = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict):
                    out[str(k)] = v
        return out

    raw_holders = data.get("holders")
    holders = dict(raw_holders) if isinstance(raw_holders, dict) else {}
    return {
        "holders": holders,
        "mpris": list(data.get("mpris") or []),
        "ducked": _dict_of_dicts(data.get("ducked")),
        "browser_ducked": _dict_of_dicts(data.get("browser_ducked")),
        "mpris_ducked": _dict_of_dicts(data.get("mpris_ducked")),
        "sink_inputs": list(data.get("sink_inputs") or []),
        "paused_at": float(data.get("paused_at") or 0.0),
        "audible": bool(data.get("audible", False)),
    }


def _audio_save(state):
    import json
    import tempfile
    if (not state.get("holders") and not state.get("mpris")
            and not state.get("ducked") and not state.get("browser_ducked")
            and not state.get("mpris_ducked") and not state.get("sink_inputs")):
        _audio_clear_files()
        return
    dst = _audio_state_path()
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd, tmp_fp = tempfile.mkstemp(prefix=".audio-duck-", suffix=".json.tmp", dir=os.path.dirname(dst))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.chmod(tmp_fp, 0o600)
        os.replace(tmp_fp, dst)
    except Exception:
        try:
            os.unlink(tmp_fp)
        except OSError:
            pass
        raise
    remove("audio_pause.json")


def _audio_prune(state):
    now = time.time()
    dead = []
    for name, info in list(state.get("holders", {}).items()):
        pid = int((info or {}).get("pid") or 0)
        at = float((info or {}).get("at") or 0)
        age = max(0.0, now - at)
        if pid > 0 and not _pid_alive(pid):
            dead.append(name)
        elif name == "fogg-key":
            if (not read("recording") and age > 3.0) or (voxtype_state() in ("", "idle") and age > 10.0) or age > 600.0:
                dead.append(name)
        elif name == "dictation":
            if (voxtype_state() in ("", "idle") and age > 3.0) or age > 600.0:
                dead.append(name)
        elif name == "fogg-wake":
            if (pid <= 0 and age > 120.0) or (not os.path.exists(path("stay")) and age > 600.0):
                dead.append(name)
        elif pid <= 0 and name != "manual" and age > 120.0:
            dead.append(name)
    for name in dead:
        state["holders"].pop(name, None)


def audio_hold(cfg, holder, pid=0):
    """Duck (and optionally MPRIS-pause) other playing audio; acquire a ref-counted hold."""
    settings = audio_settings(cfg)
    want_duck = settings["duck"] and settings["duck_level"] < 100
    want_pause = settings["pause_other"]
    duck_mode = settings["duck_mode"]
    duck_fade_ms = settings["duck_fade_ms"]
    if not want_duck and not want_pause:
        if audio_has_saved_state():
            audio_recover(cfg)
        return False
    with locked("audio_pause"):
        state = _audio_load()
        _audio_prune(state)
        was_held = bool(state["holders"])
        recent = (time.time() - float(state.get("paused_at") or 0)) < 1.0
        state["holders"][holder] = {"pid": int(pid), "at": time.time()}
        if not (was_held and recent):
            had_audible = other_audio_playing(cfg) if want_pause else False
            mpris = _mpris_pause_playing(settings["ignore"]) if want_pause else []
            mpris_apps = []
            prefix = "org.mpris.MediaPlayer2."
            for bus in mpris:
                if bus.startswith(prefix):
                    base = bus[len(prefix):].split(".", 1)[0].strip().lower()
                    if base and base not in mpris_apps:
                        mpris_apps.append(base)
            for bus in mpris:
                if bus not in state["mpris"]:
                    state["mpris"].append(bus)
            newly_ducked = {}
            newly_browser = {}
            newly_mpris_vol = {}
            if want_duck:
                base_ignore = settings["ignore"] + mpris_apps
                visible_ignore = []
                mpris_ducked_players = []
                if duck_mode == "visible":
                    # 1. Browser Media Bridge (YouTube & HTML5 player UI sliders).
                    pre_browser = set(state["browser_ducked"].keys())

                    def _persist_browser(planned):
                        if not planned:
                            return
                        for k, rec in planned.items():
                            if k not in state["browser_ducked"]:
                                state["browser_ducked"][k] = rec
                        _audio_save(state)

                    br_kwargs = {
                        "ignore": base_ignore,
                        "duck_level": settings["duck_level"],
                        "existing_ducked": state["browser_ducked"],
                        "on_plan": _persist_browser,
                    }
                    if duck_fade_ms > 0:
                        br_kwargs["fade_ms"] = duck_fade_ms
                    newly_browser = _browser_bridge_duck_active(**br_kwargs)
                    if not isinstance(newly_browser, dict):
                        newly_browser = {}
                    for k, rec in newly_browser.items():
                        if k not in pre_browser:
                            state["browser_ducked"][k] = rec
                    for app in _browser_ducked_ignore_apps(state["browser_ducked"]):
                        if app not in base_ignore and app not in visible_ignore:
                            visible_ignore.append(app)

                    # 2. MPRIS Player.Volume (native desktop players with verified readback).
                    pre_mpris_v = set(state["mpris_ducked"].keys())

                    def _persist_mpris_v(planned):
                        if not planned:
                            return
                        for k, rec in planned.items():
                            if k not in state["mpris_ducked"]:
                                state["mpris_ducked"][k] = rec
                        _audio_save(state)

                    mp_kwargs = {
                        "ignore": base_ignore + visible_ignore,
                        "duck_level": settings["duck_level"],
                        "existing_ducked": state["mpris_ducked"],
                        "on_plan": _persist_mpris_v,
                    }
                    if duck_fade_ms > 0:
                        mp_kwargs["fade_ms"] = duck_fade_ms
                    newly_mpris_vol = _mpris_volumes_duck_active(**mp_kwargs)
                    if not isinstance(newly_mpris_vol, dict):
                        newly_mpris_vol = {}
                    for k in list(state["mpris_ducked"].keys()):
                        if k not in pre_mpris_v and k not in newly_mpris_vol:
                            state["mpris_ducked"].pop(k, None)
                    for k, rec in newly_mpris_vol.items():
                        if k not in pre_mpris_v:
                            state["mpris_ducked"][k] = rec
                    mpris_ducked_players = list(state["mpris_ducked"].values())

                # 3. PipeWire per-stream ducking (fallback for streams without visible controls,
                #    or primary mechanism when duck_mode == "backend").
                pre_keys = set(state["ducked"].keys())

                def _persist_plan(planned):
                    if not planned:
                        return
                    for k, rec in planned.items():
                        if k not in state["ducked"]:
                            state["ducked"][k] = rec
                    _audio_save(state)

                sink_kwargs = {
                    "ignore": base_ignore + visible_ignore,
                    "duck_level": settings["duck_level"],
                    "existing_ducked": state["ducked"],
                    "on_plan": _persist_plan,
                }
                if mpris_ducked_players:
                    sink_kwargs["skip_players"] = mpris_ducked_players
                if duck_fade_ms > 0:
                    sink_kwargs["fade_ms"] = duck_fade_ms
                newly_ducked = _sink_inputs_duck_active(**sink_kwargs)
                if not isinstance(newly_ducked, dict):
                    newly_ducked = {}
                for k in list(state["ducked"].keys()):
                    if k not in pre_keys and k not in newly_ducked:
                        state["ducked"].pop(k, None)
                for k, rec in newly_ducked.items():
                    if k not in pre_keys:
                        state["ducked"][k] = rec
            if (had_audible or newly_ducked or newly_browser or newly_mpris_vol
                    or state["ducked"] or state["browser_ducked"] or state["mpris_ducked"]):
                state["audible"] = True
            elif not want_pause and other_audio_playing(cfg):
                state["audible"] = True
            state["paused_at"] = time.time()
        _audio_save(state)
    if holder == "dictation" and pid == 0:
        spawn([os.path.join(HERE, "fogg"), "audio", "_watch_dictation"])
    return True


def audio_release(cfg, holder):
    """Release `holder`; when the last holder leaves, restore ducked audio and resume MPRIS."""
    mpris, should_resume = [], False
    learned = []
    settings = audio_settings(cfg)
    restore_fade_ms = settings["restore_fade_ms"]
    with locked("audio_pause"):
        state = _audio_load()
        if holder == "--all":
            state["holders"].clear()
        else:
            state["holders"].pop(holder, None)
            _audio_prune(state)
        if state["holders"]:
            _audio_save(state)
            return False
        mpris = list(state.get("mpris") or [])
        ducked = dict(state.get("ducked") or {})
        browser_ducked = dict(state.get("browser_ducked") or {})
        mpris_ducked = dict(state.get("mpris_ducked") or {})
        legacy_sinks = list(state.get("sink_inputs") or [])
        should_resume = settings["resume"]
        if not ducked and not browser_ducked and not mpris_ducked and not legacy_sinks and not mpris:
            _audio_clear_files()
            return True
        _LAST_LEARNED_DUCK_LEVELS.clear()
        br_kw = {"fade_ms": restore_fade_ms} if restore_fade_ms > 0 else {}
        mp_kw = {"fade_ms": restore_fade_ms} if restore_fade_ms > 0 else {}
        pw_kw = {"legacy_muted_ids": legacy_sinks}
        if restore_fade_ms > 0:
            pw_kw["fade_ms"] = restore_fade_ms
        rem_browser = _browser_bridge_restore(browser_ducked, **br_kw) if browser_ducked else {}
        rem_mpris = _mpris_volumes_restore(mpris_ducked, **mp_kw) if mpris_ducked else {}
        remaining = _sink_inputs_restore(ducked, **pw_kw) if (ducked or legacy_sinks) else {}
        learned = list(_LAST_LEARNED_DUCK_LEVELS)
        _LAST_LEARNED_DUCK_LEVELS.clear()
        if not isinstance(rem_browser, dict):
            rem_browser = {}
        if not isinstance(rem_mpris, dict):
            rem_mpris = {}
        if not isinstance(remaining, dict):
            remaining = {}
        if remaining or rem_browser or rem_mpris:
            state["ducked"] = remaining
            state["browser_ducked"] = rem_browser
            state["mpris_ducked"] = rem_mpris
            state["sink_inputs"] = []
            state["mpris"] = []
            _audio_save(state)
        else:
            _audio_clear_files()
    if learned:
        _persist_learned_duck_level(cfg, learned)
    if should_resume and mpris:
        _mpris_resume(mpris)
    return True


def audio_recover(cfg=None):
    """Prune dead/timed-out holders and restore any orphaned ducked or muted audio."""
    if not audio_has_saved_state():
        return False
    mpris, should_resume = [], False
    learned = []
    with locked("audio_pause"):
        state = _audio_load()
        _audio_prune(state)
        if state["holders"]:
            _audio_save(state)
            return False
        mpris = list(state.get("mpris") or [])
        ducked = dict(state.get("ducked") or {})
        browser_ducked = dict(state.get("browser_ducked") or {})
        mpris_ducked = dict(state.get("mpris_ducked") or {})
        legacy_sinks = list(state.get("sink_inputs") or [])
        should_resume = audio_settings(cfg)["resume"] if cfg is not None else True
        if not ducked and not browser_ducked and not mpris_ducked and not legacy_sinks and not mpris:
            _audio_clear_files()
            return False
        _LAST_LEARNED_DUCK_LEVELS.clear()
        rem_browser = _browser_bridge_restore(browser_ducked) if browser_ducked else {}
        rem_mpris = _mpris_volumes_restore(mpris_ducked) if mpris_ducked else {}
        remaining = _sink_inputs_restore(ducked, legacy_muted_ids=legacy_sinks) if (ducked or legacy_sinks) else {}
        learned = list(_LAST_LEARNED_DUCK_LEVELS)
        _LAST_LEARNED_DUCK_LEVELS.clear()
        if not isinstance(rem_browser, dict):
            rem_browser = {}
        if not isinstance(rem_mpris, dict):
            rem_mpris = {}
        if not isinstance(remaining, dict):
            remaining = {}
        if remaining or rem_browser or rem_mpris:
            state["ducked"] = remaining
            state["browser_ducked"] = rem_browser
            state["mpris_ducked"] = rem_mpris
            state["sink_inputs"] = []
            state["mpris"] = []
            _audio_save(state)
        else:
            _audio_clear_files()
    if learned:
        _persist_learned_duck_level(cfg, learned)
    if should_resume and mpris:
        _mpris_resume(mpris)
    return True


def audio_sync_active_duck(cfg):
    """Apply updated `audio.duck` / `audio.duck_level` live to any currently ducked audio."""
    if not audio_has_saved_state():
        return False
    settings = audio_settings(cfg)
    want_duck = settings["duck"] and settings["duck_level"] < 100
    new_level = settings["duck_level"]
    changed = False
    with locked("audio_pause"):
        state = _audio_load()
        _audio_prune(state)
        ducked = dict(state.get("ducked") or {})
        browser_ducked = dict(state.get("browser_ducked") or {})
        mpris_ducked = dict(state.get("mpris_ducked") or {})
        if not ducked and not browser_ducked and not mpris_ducked:
            return False
        if not want_duck:
            _LAST_LEARNED_DUCK_LEVELS.clear()
            rem_browser = _browser_bridge_restore(browser_ducked) if browser_ducked else {}
            rem_mpris = _mpris_volumes_restore(mpris_ducked) if mpris_ducked else {}
            rem_pw = _sink_inputs_restore(ducked) if ducked else {}
            _LAST_LEARNED_DUCK_LEVELS.clear()
            state["browser_ducked"] = rem_browser if isinstance(rem_browser, dict) else {}
            state["mpris_ducked"] = rem_mpris if isinstance(rem_mpris, dict) else {}
            state["ducked"] = rem_pw if isinstance(rem_pw, dict) else {}
            _audio_save(state)
            return True
        if ducked:
            current_items, ok = _list_sink_inputs()
            if ok:
                by_id = {item["id"]: item for item in current_items}
                for key, rec in ducked.items():
                    if not isinstance(rec, dict):
                        continue
                    try:
                        sid = int(rec.get("id", key))
                    except (TypeError, ValueError):
                        continue
                    target = by_id.get(sid)
                    if target is None or _stream_volume_manually_changed(rec, target):
                        continue
                    orig_item = {
                        "volumes": rec.get("volumes") or [],
                        "volume_pct": rec.get("volume_pct"),
                    }
                    comp = _compute_ducked_volumes(orig_item, new_level)
                    if comp is None:
                        continue
                    _, new_vols, _, new_pct = comp
                    if _pactl_set_sink_input_volume(sid, volumes=new_vols or None, pct=new_pct):
                        rec["ducked_volumes"] = new_vols
                        rec["ducked_pct"] = new_pct
                        state["ducked"][key] = rec
                        changed = True
        if mpris_ducked:
            for bus, rec in mpris_ducked.items():
                if not isinstance(rec, dict):
                    continue
                cur_vol = _mpris_player_get_volume(rec)
                if cur_vol is None:
                    continue
                try:
                    orig_vol = float(rec.get("orig_volume"))
                    ducked_vol = float(rec.get("ducked_volume"))
                except (TypeError, ValueError):
                    continue
                tol = min(0.04, max(0.01, abs(orig_vol - ducked_vol) * 0.35))
                if abs(cur_vol - ducked_vol) > tol:
                    continue
                target_vol = max(0.01, round(orig_vol * new_level / 100.0, 4))
                if _mpris_player_set_volume(rec, target_vol):
                    after_vol = _mpris_player_get_volume(rec)
                    rec["ducked_volume"] = after_vol if after_vol is not None else target_vol
                    state["mpris_ducked"][bus] = rec
                    changed = True
        if browser_ducked:
            for key, rec in browser_ducked.items():
                if not isinstance(rec, dict):
                    continue
                sp = str(rec.get("socket") or key)
                if not sp or not os.path.exists(sp):
                    continue
                tab_ids = [
                    int(t["tabId"]) for t in (rec.get("tabs") or [])
                    if isinstance(t, dict) and isinstance(t.get("tabId"), int)
                ]
                resp = _browser_bridge_call(sp, {"cmd": "reduck", "level": new_level, "tabs": tab_ids}, timeout=0.75)
                if isinstance(resp, dict) and resp.get("ok"):
                    changed = True
        if changed:
            _audio_save(state)
    return changed


def audio_has_paused_mpris():
    with locked("audio_pause"):
        return bool(_audio_load().get("mpris"))


def audio_will_resume_mpris(cfg):
    """True when releasing the audio hold will resume an audible MPRIS player."""
    if not audio_settings(cfg)["resume"]:
        return False
    with locked("audio_pause"):
        st = _audio_load()
        return bool(st.get("mpris") and st.get("audible"))


def audio_drop_mpris():
    """Keep MPRIS players paused when the hold is released (e.g. user said 'pause')."""
    with locked("audio_pause"):
        state = _audio_load()
        if state.get("mpris"):
            state["mpris"] = []
            _audio_save(state)


def audio_paused(cfg, holder):
    import contextlib

    @contextlib.contextmanager
    def _ctx():
        audio_hold(cfg, holder, pid=os.getpid())
        try:
            yield
        finally:
            audio_release(cfg, holder)

    return _ctx()


NON_MEDIA_MPRIS_APPS = frozenset({
    "t3code", "t3-code", "code", "code-oss", "codium", "cursor", "windsurf",
    "zed", "obsidian", "slack", "discord", "vesktop", "element", "signal-desktop",
    "electron",
})

PREFERRED_MEDIA_APPS = frozenset({
    "chromium", "chrome", "google-chrome", "firefox", "brave", "vivaldi", "zen",
    "opera", "spotify", "mpv", "vlc", "rhythmbox", "clementine", "strawberry",
    "amberol", "lollypop", "cmus", "ncspot", "audacious", "elisa", "gapless",
    "tidal", "tidal-hifi", "feishin", "plexamp", "youtube-music",
})

_MEDIA_PAUSE_INTENT_RE = None
_MEDIA_PLAY_INTENT_RE = None


def _media_play_intent(action, heard):
    """Return True if the media command intends playback, False if pause, None if ambiguous."""
    global _MEDIA_PAUSE_INTENT_RE, _MEDIA_PLAY_INTENT_RE
    import re
    act = str(action or "").strip().lower()
    if act == "play":
        return True
    if act != "play_pause":
        return False
    if _MEDIA_PAUSE_INTENT_RE is None:
        _MEDIA_PAUSE_INTENT_RE = re.compile(r"\b(pause|paused|stop|halt|silence|quiet)\b", re.I)
        _MEDIA_PLAY_INTENT_RE = re.compile(
            r"\b(play|playing|resume|unpause|continue|start|music|song|songs|track|video|audio)\b", re.I
        )
    text = str(heard or "")
    has_pause = bool(_MEDIA_PAUSE_INTENT_RE.search(text))
    has_play = bool(_MEDIA_PLAY_INTENT_RE.search(text))
    if has_pause and not has_play:
        return False
    if has_play and not has_pause:
        return True
    return None


def _parse_busctl_string(text):
    import re
    m = re.search(r'^\s*s\s+"((?:\\.|[^"\\])*)"', text or "", re.M)
    if not m:
        return ""
    return m.group(1).replace('\\"', '"').replace("\\\\", "\\")


def _parse_busctl_bool(text, default=True):
    import re
    m = re.search(r"^\s*b\s+(true|false)\b", text or "", re.M)
    if not m:
        return default
    return m.group(1) == "true"


def _parse_busctl_metadata(text):
    import re
    s = text or ""
    title = ""
    m_title = re.search(r'"xesam:title"\s+s\s+"((?:\\.|[^"\\])*)"', s)
    if m_title:
        title = m_title.group(1).replace('\\"', '"').replace("\\\\", "\\").strip()
    length = 0
    m_len = re.search(r'"mpris:length"\s+[xtiu]\s+(\d+)', s)
    if m_len:
        try:
            length = int(m_len.group(1))
        except ValueError:
            length = 0
    m_tid = re.search(r'"mpris:trackid"\s+[os]\s+"([^"]+)"', s)
    trackid = m_tid.group(1) if m_tid else ""
    if trackid.endswith("/NoTrack"):
        trackid = ""
    return {"title": title, "length": length, "has_track": bool(title or length > 0 or trackid)}


def _mpris_list_players(ignore=()):
    """List active MPRIS players with status, capability, and metadata (busctl or playerctl)."""
    import shutil
    import subprocess
    players = []
    if shutil.which("busctl"):
        try:
            out = subprocess.run(
                ["busctl", "--user", "list", "--no-pager", "--no-legend"],
                capture_output=True, text=True, timeout=2.0,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        prefix = "org.mpris.MediaPlayer2."
        for line in out.splitlines():
            parts = line.split()
            if not parts:
                continue
            bus = parts[0]
            if not bus.startswith(prefix):
                continue
            short = bus[len(prefix):]
            pid = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            comm = parts[2] if len(parts) > 2 and parts[2] != "-" else ""
            if _audio_ignored(short, ignore) or (comm and _audio_ignored(comm, ignore)):
                continue
            identity = ""
            try:
                id_out = subprocess.run(
                    ["busctl", "--user", "get-property", bus, "/org/mpris/MediaPlayer2",
                     "org.mpris.MediaPlayer2", "Identity"],
                    capture_output=True, text=True, timeout=1.5,
                ).stdout
                identity = _parse_busctl_string(id_out)
            except (OSError, subprocess.TimeoutExpired):
                pass
            status, can_play, meta = "", True, {"title": "", "length": 0, "has_track": False}
            try:
                pr = subprocess.run(
                    ["busctl", "--user", "get-property", bus, "/org/mpris/MediaPlayer2",
                     "org.mpris.MediaPlayer2.Player", "PlaybackStatus", "CanPlay", "Metadata"],
                    capture_output=True, text=True, timeout=1.5,
                )
                lines = pr.stdout.splitlines()
                if pr.returncode == 0 and lines:
                    status = _parse_busctl_string(lines[0])
                    if len(lines) > 1:
                        can_play = _parse_busctl_bool(lines[1], default=True)
                    if len(lines) > 2:
                        meta = _parse_busctl_metadata("\n".join(lines[2:]))
                else:
                    st_out = subprocess.run(
                        ["busctl", "--user", "get-property", bus, "/org/mpris/MediaPlayer2",
                         "org.mpris.MediaPlayer2.Player", "PlaybackStatus"],
                        capture_output=True, text=True, timeout=1.5,
                    ).stdout
                    status = _parse_busctl_string(st_out)
            except (OSError, subprocess.TimeoutExpired):
                pass
            players.append({
                "bus": bus,
                "name": short,
                "pid": pid,
                "comm": comm,
                "identity": identity,
                "status": status,
                "can_play": can_play,
                "title": meta["title"],
                "has_track": meta["has_track"],
                "backend": "busctl",
            })
        return players
    if shutil.which("playerctl"):
        try:
            out = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=2.0).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        for short in (ln.strip() for ln in out.splitlines() if ln.strip()):
            if _audio_ignored(short, ignore):
                continue
            status, identity, title, length = "", short.split(".", 1)[0], "", 0
            try:
                status = subprocess.run(
                    ["playerctl", "-p", short, "status"],
                    capture_output=True, text=True, timeout=1.5,
                ).stdout.strip()
                m_out = subprocess.run(
                    ["playerctl", "-p", short, "metadata", "--format",
                     "{{playerName}}\t{{title}}\t{{mpris:length}}"],
                    capture_output=True, text=True, timeout=1.5,
                ).stdout.strip()
                if m_out:
                    mp = m_out.split("\t")
                    if mp and mp[0]:
                        identity = mp[0]
                    if len(mp) > 1:
                        title = mp[1].strip()
                    if len(mp) > 2 and mp[2].strip().isdigit():
                        length = int(mp[2].strip())
            except (OSError, subprocess.TimeoutExpired):
                pass
            players.append({
                "bus": f"org.mpris.MediaPlayer2.{short}",
                "name": short,
                "pid": 0,
                "comm": "",
                "identity": identity,
                "status": status,
                "can_play": True,
                "title": title,
                "has_track": bool(title or length > 0),
                "backend": "playerctl",
            })
    return players


def _mpris_player_status(player):
    import shutil
    import subprocess
    if not player:
        return ""
    if player.get("backend") == "playerctl" or (not shutil.which("busctl") and shutil.which("playerctl")):
        try:
            return subprocess.run(
                ["playerctl", "-p", player["name"], "status"],
                capture_output=True, text=True, timeout=1.5,
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""
    if not shutil.which("busctl"):
        return ""
    try:
        out = subprocess.run(
            ["busctl", "--user", "get-property", player["bus"], "/org/mpris/MediaPlayer2",
             "org.mpris.MediaPlayer2.Player", "PlaybackStatus"],
            capture_output=True, text=True, timeout=1.5,
        ).stdout
        return _parse_busctl_string(out)
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _mpris_player_play(player):
    import shutil
    import subprocess
    if not player:
        return False
    if player.get("backend") == "playerctl" or (not shutil.which("busctl") and shutil.which("playerctl")):
        try:
            return subprocess.run(
                ["playerctl", "-p", player["name"], "play"],
                capture_output=True, text=True, timeout=1.5,
            ).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    if not shutil.which("busctl"):
        return False
    try:
        return subprocess.run(
            ["busctl", "--user", "call", player["bus"], "/org/mpris/MediaPlayer2",
             "org.mpris.MediaPlayer2.Player", "Play"],
            capture_output=True, text=True, timeout=1.5,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _is_non_media_player(player):
    vals = (
        (player.get("comm") or "").strip().lower(),
        (player.get("identity") or "").strip().lower(),
        (player.get("name") or "").split(".", 1)[0].strip().lower(),
    )
    return any(v in NON_MEDIA_MPRIS_APPS for v in vals if v)


def _player_label(player):
    return (
        (player.get("identity") or "").strip()
        or (player.get("comm") or "").strip()
        or (player.get("name") or "").split(".", 1)[0].strip()
        or "media player"
    )


def _player_score(player, window=None):
    non_media = _is_non_media_player(player)
    has_track = bool(player.get("has_track"))
    title = (player.get("title") or "").strip()
    status = (player.get("status") or "").strip()
    can_play = bool(player.get("can_play", True))
    if not can_play and status != "Playing":
        return -1000
    score = 0
    if has_track:
        score += 40
    if title:
        score += 25
    if status == "Playing":
        score += 20 if (not non_media or has_track) else -10
    elif status == "Paused":
        score += 15
    elif status == "Stopped":
        score -= 10
    base = (player.get("name") or "").split(".", 1)[0].strip().lower()
    comm = (player.get("comm") or "").strip().lower()
    ident = (player.get("identity") or "").strip().lower()
    if not non_media and any(v in PREFERRED_MEDIA_APPS for v in (comm, ident, base) if v):
        score += 12
    if non_media:
        score -= 20 if has_track else 60
    if isinstance(window, dict) and (not non_media or has_track):
        win_txt = f"{window.get('class', '')} {window.get('title', '')}".lower()
        tokens = [v for v in (comm, ident, base) if v and len(v) >= 3]
        if any(tok in win_txt for tok in tokens):
            score += 10
    return score


def _pick_media_player(players, window=None):
    """Select the most likely intended playable MPRIS player (avoiding Electron non-media shells)."""
    best, best_score = None, -999
    for p in players or ():
        sc = _player_score(p, window=window)
        if sc > best_score:
            best, best_score = p, sc
    if best is None or best_score <= -50:
        return None
    return best


def _player_matches_sink_input(player, item):
    props = item.get("props") or {}
    mclass = props.get("media.class", "")
    if mclass and mclass != "Stream/Output/Audio":
        return False
    app_id = (props.get("application.id") or "").strip().lower()
    app_name = (props.get("application.name") or "").strip().lower()
    app_bin = (props.get("application.process.binary") or "").strip().lower()
    node_name = (props.get("node.name") or "").strip().lower()
    if app_id == "fogg" or app_name == "fogg" or app_bin == "voxtype":
        return False
    pid = int(player.get("pid") or 0)
    if pid > 0 and str(props.get("application.process.id") or "").strip() == str(pid):
        return True
    non_media = _is_non_media_player(player)
    tokens = set()
    for raw in (player.get("comm"), player.get("identity")):
        v = (raw or "").strip().lower()
        if v:
            tokens.add(v)
    base = (player.get("name") or "").split(".", 1)[0].strip().lower()
    if base and not (non_media and base in ("chromium", "chrome")):
        tokens.add(base)
    if "google-chrome" in tokens or "google chrome" in tokens:
        tokens.update(("chrome", "google-chrome", "google chrome"))
    if "chromium" in tokens:
        tokens.add("chromium-browser")
    stream_vals = [v for v in (app_name, app_id, app_bin, node_name) if v]
    for tok in tokens:
        if len(tok) < 2:
            continue
        for sv in stream_vals:
            if sv == tok or sv.startswith(tok + ".") or sv.startswith(tok + "-") or sv.startswith(tok + " ") or tok in sv:
                return True
    return False


def _default_sink_state():
    """Return (vol_float, muted_bool, backend) for the default PipeWire/PulseAudio sink, or (None, None, '')."""
    import re
    import shutil
    import subprocess
    if shutil.which("wpctl"):
        try:
            r = subprocess.run(
                ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
                capture_output=True, text=True, timeout=1.5,
            )
            if r.returncode == 0 and r.stdout:
                m = re.search(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)", r.stdout)
                if m:
                    return float(m.group(1)), ("MUTED" in r.stdout.upper()), "wpctl"
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
    if shutil.which("pactl"):
        try:
            mr = subprocess.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                                capture_output=True, text=True, timeout=1.5)
            vr = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                                capture_output=True, text=True, timeout=1.5)
            if mr.returncode == 0 and vr.returncode == 0:
                muted = "yes" in mr.stdout.lower()
                pcts = [int(x) for x in re.findall(r"\b(\d+)%", vr.stdout)]
                if pcts:
                    return max(pcts) / 100.0, muted, "pactl"
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
    return None, None, ""


def _notify_system_ui(icon=None, message=None, refresh_indicators=False):
    """Reflect a system change in the desktop OSD and/or top-bar indicators (best-effort)."""
    import shutil
    import subprocess
    if icon and message and shutil.which("omarchy-osd"):
        try:
            subprocess.run(
                ["omarchy-osd", "-i", str(icon), "-m", str(message)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if refresh_indicators and shutil.which("omarchy-shell"):
        try:
            subprocess.run(
                ["omarchy-shell", "-q", "omarchy.indicators", "refresh"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def _ensure_default_sink_audible():
    """Ensure the default PipeWire audio sink is unmuted and non-zero. Returns (ok, fixes, issue)."""
    import subprocess
    vol, muted, backend = _default_sink_state()
    if not backend:
        return True, [], ""
    fixes = []
    if muted:
        cmd = (["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"] if backend == "wpctl"
               else ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
        try:
            if subprocess.run(cmd, capture_output=True, timeout=1.5).returncode == 0:
                fixes.append("unmuted default audio sink")
        except (OSError, subprocess.TimeoutExpired):
            pass
    if vol is not None and vol <= 0.005:
        cmd = (["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.25"] if backend == "wpctl"
               else ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "25%"])
        try:
            if subprocess.run(cmd, capture_output=True, timeout=1.5).returncode == 0:
                fixes.append("raised default sink volume from 0%")
        except (OSError, subprocess.TimeoutExpired):
            pass
    if fixes or muted or (vol is not None and vol <= 0.005):
        vol2, muted2, _ = _default_sink_state()
        if muted2:
            return False, fixes, "Default audio output is still muted."
        if vol2 is not None and vol2 <= 0.005:
            return False, fixes, "Default audio output volume is still at zero."
        if fixes:
            pct_str = f"{int(round(vol2 * 100))}%" if vol2 is not None else "unmuted"
            _notify_system_ui(icon="volume-medium", message=f"Volume {pct_str}", refresh_indicators=True)
    return True, fixes, ""


def _ensure_player_streams_audible(player, ignore=()):
    """Ensure the target player's PipeWire sink-inputs are unmuted and non-zero. Returns (ok, fixes, issue)."""
    import shutil
    import subprocess
    if not player or not shutil.which("pactl"):
        return True, [], ""

    def _read_matching():
        try:
            out = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=2.0).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        matched = []
        for item in _parse_sink_inputs(out):
            props = item["props"]
            ids = (props.get("application.id", "").lower(), props.get("application.name", "").lower(),
                   props.get("application.process.binary", "").lower())
            if any(_audio_ignored(v, ignore) for v in ids if v):
                continue
            if _player_matches_sink_input(player, item):
                matched.append(item)
        return matched

    items = _read_matching()
    if not items:
        return True, [], ""
    fixes, attempted = [], False
    label = _player_label(player)
    for item in items:
        sid = str(item["id"])
        if item["mute"]:
            attempted = True
            try:
                if subprocess.run(["pactl", "set-sink-input-mute", sid, "0"],
                                  capture_output=True, timeout=1.5).returncode == 0:
                    fixes.append(f"unmuted {label} stream #{sid}")
            except (OSError, subprocess.TimeoutExpired):
                pass
        if item.get("volume_pct") == 0:
            attempted = True
            try:
                if subprocess.run(["pactl", "set-sink-input-volume", sid, "100%"],
                                  capture_output=True, timeout=1.5).returncode == 0:
                    fixes.append(f"raised {label} stream #{sid} volume from 0%")
            except (OSError, subprocess.TimeoutExpired):
                pass
    if attempted:
        after = _read_matching()
        if any(it["mute"] for it in after):
            return False, fixes, f"{label}'s audio stream is still muted."
        if any(it.get("volume_pct") == 0 for it in after):
            return False, fixes, f"{label}'s audio stream volume is still at zero."
        if fixes:
            _notify_system_ui(icon="volume-medium", message=f"{label} audio restored")
    return True, fixes, ""


def verify_media_playback(cfg, window=None, settle_s=0.25):
    """Verify audible playback after media play/play_pause and auto-fix common issues.

    Confirms the right player (avoiding non-media Electron shells like T3 Code) is
    Playing, checks that the default PipeWire sink and the player's stream are
    unmuted with non-zero volume, and retries Play if the player paused again.
    Returns {ok, fixes, issue, player, status}.
    """
    ignore = audio_settings(cfg)["ignore"] if cfg is not None else []
    if settle_s > 0:
        time.sleep(settle_s)
    players = _mpris_list_players(ignore)
    if not players:
        return {"ok": False, "fixes": [], "issue": "No media player is running.", "player": "", "status": ""}

    fixes = []
    playing_good = [p for p in players if p.get("status") == "Playing" and not _is_non_media_player(p)]
    if playing_good:
        target = max(playing_good, key=lambda p: _player_score(p, window=window))
        status = "Playing"
    else:
        target = _pick_media_player(players, window=window)
        if target is None:
            return {"ok": False, "fixes": [], "issue": "No playable media found.", "player": "", "status": ""}
        label = _player_label(target)
        _mpris_player_play(target)
        fixes.append(f"targeted {label}")
        if settle_s > 0:
            time.sleep(settle_s)
        status = _mpris_player_status(target) or target.get("status") or ""

    label = _player_label(target)
    sink_ok, sink_fixes, sink_issue = _ensure_default_sink_audible()
    fixes.extend(sink_fixes)
    stream_ok, stream_fixes, stream_issue = _ensure_player_streams_audible(target, ignore=ignore)
    fixes.extend(stream_fixes)

    # Re-check playback state after unmuting (browsers can auto-pause when streams are muted).
    status = _mpris_player_status(target) or status
    if status != "Playing":
        _mpris_player_play(target)
        fixes.append(f"resumed {label}")
        if settle_s > 0:
            time.sleep(settle_s)
        status = _mpris_player_status(target) or status
        # Re-check streams in case playback spawned a newly-muted PipeWire stream.
        stream_ok2, stream_fixes2, stream_issue2 = _ensure_player_streams_audible(target, ignore=ignore)
        fixes.extend(stream_fixes2)
        if not stream_ok2:
            stream_ok, stream_issue = False, stream_issue2
        elif stream_fixes2:
            stream_ok, stream_issue = True, ""

    issues = []
    if status != "Playing":
        issues.append(f"Could not start playback in {label}.")
    if not sink_ok and sink_issue:
        issues.append(sink_issue)
    if not stream_ok and stream_issue:
        issues.append(stream_issue)
    return {
        "ok": not issues,
        "fixes": fixes,
        "issue": " ".join(issues),
        "player": label,
        "status": status,
    }


def media_check_run(cfg, state="", dry=False):
    """Check or toggle automatic media playback audio verification (`audio.verify_playback`)."""
    cur = audio_settings(cfg)["verify_playback"]
    act = str(state or "").strip().lower() or "status"
    if act in ("status", "get", "check", "show"):
        return _ans("Media playback check is on." if cur else "Media playback check is off.")
    if act in ("on", "enable", "enabled", "true", "yes"):
        target = True
    elif act in ("off", "disable", "disabled", "false", "no"):
        target = False
    elif act in ("toggle", "flip", "switch"):
        target = not cur
    else:
        raise Problem(f"Unknown media check state: {state}")
    if dry:
        return _ans(f"Would turn media playback check {'on' if target else 'off'}.")
    applied = update_config({("audio", "verify_playback"): target})
    target = bool(applied[("audio", "verify_playback")])
    if isinstance(cfg, dict):
        aud_tbl = cfg.setdefault("audio", {})
        if isinstance(aud_tbl, dict):
            aud_tbl["verify_playback"] = target
    return _ans("Media playback check turned on." if target else "Media playback check turned off.")


def _parse_duck_level(raw):
    """Parse a duck volume level percentage (e.g. 25, '25%', '20 percent', 0.25 -> 25)."""
    import re
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise Problem(f"Invalid duck level: {raw}")
    if isinstance(raw, (int, float)):
        val = float(raw)
        if 0.0 < val < 1.0:
            val *= 100.0
        pct = int(round(val))
        if pct < 0 or pct > 100:
            raise Problem("Duck level must be between 5 and 100 percent.")
        return pct
    s = str(raw).strip().lower()
    if not s:
        return None
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(?:%|percent|pct)?", s)
    if not m:
        raise Problem(f"Invalid duck level: {raw}")
    val = float(m.group(1))
    has_pct_unit = ("%" in s) or ("percent" in s) or ("pct" in s)
    if (not has_pct_unit) and 0.0 < val < 1.0:
        val *= 100.0
    pct = int(round(val))
    if pct < 0 or pct > 100:
        raise Problem("Duck level must be between 5 and 100 percent.")
    return pct


def audio_duck_run(cfg, op="", level=None, mode=None, dry=False):
    """Check, toggle, or adjust audio ducking, pause-other, follow-up ducking, and smooth fades."""
    s = audio_settings(cfg)
    cur_on = s["duck"]
    cur_level = s["duck_level"]
    cur_mode = s["duck_mode"]
    cur_pause = s["pause_other"]
    cur_followup_duck = s["followup_duck"]
    cur_fade = s["duck_fade_ms"]
    cur_restore_fade = s["restore_fade_ms"]
    act = str(op or "").strip().lower()
    raw_mode = str(mode or "").strip().lower()

    visible_aliases = ("visible", "ui", "player", "frontend", "app", "browser", "slider")
    backend_aliases = ("backend", "pipewire", "pw", "stream", "streams", "panel", "mixer", "audio panel", "audio_panel", "invisible", "hidden", "internal")
    mode_aliases = visible_aliases + backend_aliases

    # Voice/CLI operations for pause-instead-of-duck, follow-up ducking, and smooth fades.
    if act in ("pause_on", "pause", "pause_music", "pause_media"):
        if dry:
            return _ans("Would pause media players while talking.")
        update_config({("audio", "pause_other"): True})
        if isinstance(cfg, dict):
            cfg.setdefault("audio", {})["pause_other"] = True
        return _ans("Media players will pause while you talk and resume afterwards.")
    if act in ("pause_off", "duck_instead", "no_pause", "unpause_mode"):
        if dry:
            return _ans("Would duck media instead of pausing while talking.")
        update_config({("audio", "pause_other"): False, ("audio", "duck"): True})
        if isinstance(cfg, dict):
            aud_tbl = cfg.setdefault("audio", {})
            aud_tbl["pause_other"] = False
            aud_tbl["duck"] = True
        return _ans(f"Media will duck to {cur_level}% instead of pausing.")
    if act == "pause_toggle":
        target = not cur_pause
        if dry:
            return _ans("Would pause media players while talking." if target else "Would duck media instead of pausing.")
        update_config({("audio", "pause_other"): target})
        if isinstance(cfg, dict):
            cfg.setdefault("audio", {})["pause_other"] = target
        return _ans("Media players will pause while you talk." if target else f"Media will duck to {cur_level}% instead of pausing.")
    if act in ("followup_on", "keep_followup", "followup_duck_on"):
        if dry:
            return _ans("Would keep music ducked during follow-up windows.")
        update_config({("audio", "followup_duck"): True})
        if isinstance(cfg, dict):
            cfg.setdefault("audio", {})["followup_duck"] = True
        return _ans("Music will stay softly ducked during active follow-up windows.")
    if act in ("followup_off", "restore_followup", "followup_duck_off"):
        if dry:
            return _ans("Would restore music immediately before follow-up windows.")
        update_config({("audio", "followup_duck"): False})
        if isinstance(cfg, dict):
            cfg.setdefault("audio", {})["followup_duck"] = False
        return _ans("Music will restore immediately after each reply.")
    if act in ("instant", "fade_off"):
        if dry:
            return _ans("Would set audio ducking fade to instant (0 ms).")
        update_config({("audio", "duck_fade_ms"): 0, ("audio", "restore_fade_ms"): 0})
        if isinstance(cfg, dict):
            aud_tbl = cfg.setdefault("audio", {})
            aud_tbl["duck_fade_ms"] = 0
            aud_tbl["restore_fade_ms"] = 0
        return _ans("Audio ducking fade set to instant.")
    if act in ("smooth", "fade_on", "fade"):
        target_duck_fade = 160
        target_restore_fade = 500
        if level is not None:
            import re as _re
            m_ms = _re.search(r"(\d+)", str(level))
            if m_ms:
                v = max(0, min(2000, int(m_ms.group(1))))
                target_duck_fade = v
                target_restore_fade = min(3000, max(v, v * 3))
        if dry:
            return _ans(f"Would set smooth duck fade to {target_duck_fade} ms down and {target_restore_fade} ms up.")
        update_config({("audio", "duck_fade_ms"): target_duck_fade, ("audio", "restore_fade_ms"): target_restore_fade})
        if isinstance(cfg, dict):
            aud_tbl = cfg.setdefault("audio", {})
            aud_tbl["duck_fade_ms"] = target_duck_fade
            aud_tbl["restore_fade_ms"] = target_restore_fade
        return _ans(f"Smooth duck fade set to {target_duck_fade} ms down and {target_restore_fade} ms up.")

    target_mode = _parse_duck_mode(raw_mode) if raw_mode else None
    if act in mode_aliases:
        target_mode = _parse_duck_mode(act)
        act = "mode"
    elif act == "mode" and target_mode is None and level is not None and str(level).strip().lower() in mode_aliases:
        target_mode = _parse_duck_mode(level)
        level = None

    pct = _parse_duck_level(level)

    known_ops = (
        "status", "get", "check", "show",
        "on", "enable", "enabled", "true", "yes",
        "off", "disable", "disabled", "false", "no",
        "toggle", "flip", "switch",
        "set", "level", "mode",
        "increase", "up", "louder", "higher", "raise", "add",
        "decrease", "down", "quieter", "lower", "softer", "reduce", "sub", "subtract",
    )
    if act and pct is None and act not in known_ops:
        pct = _parse_duck_level(act)
        act = "set"

    if not act:
        if target_mode is not None and pct is None:
            act = "mode"
        elif pct is not None:
            act = "set"
        else:
            act = "status"

    if act in ("status", "get", "check", "show") and target_mode is None:
        extras = []
        if cur_pause:
            extras.append("pausing media")
        if cur_fade > 0 or cur_restore_fade > 0:
            extras.append(f"fade {cur_fade}/{cur_restore_fade} ms")
        if cur_followup_duck:
            extras.append("follow-up hold on")
        extra_s = f"; {', '.join(extras)}" if extras else ""
        if cur_on:
            return _ans(f"Audio ducking is on at {cur_level}% ({cur_mode} mode{extra_s}).")
        return _ans(f"Audio ducking is off (level {cur_level}%, {cur_mode} mode{extra_s}).")

    updates = {}
    if act in ("on", "enable", "enabled", "true", "yes"):
        updates[("audio", "duck")] = True
        if pct is not None:
            updates[("audio", "duck_level")] = normalize_setting("audio", "duck_level", pct)
        if target_mode is not None:
            updates[("audio", "duck_mode")] = target_mode
    elif act in ("off", "disable", "disabled", "false", "no"):
        updates[("audio", "duck")] = False
    elif act in ("toggle", "flip", "switch"):
        if target_mode is not None:
            updates[("audio", "duck_mode")] = target_mode
        else:
            updates[("audio", "duck")] = not cur_on
    elif act == "mode":
        if target_mode is None:
            target_mode = "backend" if cur_mode == "visible" else "visible"
        updates[("audio", "duck_mode")] = target_mode
        if pct is not None:
            updates[("audio", "duck_level")] = normalize_setting("audio", "duck_level", pct)
    elif act in ("set", "level"):
        if pct is None and target_mode is None:
            raise Problem("Specify a duck level percentage, like 25 percent, or a mode (visible or backend).")
        if pct is not None:
            updates[("audio", "duck_level")] = normalize_setting("audio", "duck_level", pct)
        if target_mode is not None:
            updates[("audio", "duck_mode")] = target_mode
    elif act in ("increase", "up", "louder", "higher", "raise", "add"):
        delta = 10 if pct is None else pct
        updates[("audio", "duck_level")] = normalize_setting("audio", "duck_level", cur_level + delta)
    elif act in ("decrease", "down", "quieter", "lower", "softer", "reduce", "sub", "subtract"):
        delta = 10 if pct is None else pct
        updates[("audio", "duck_level")] = normalize_setting("audio", "duck_level", cur_level - delta)
    else:
        raise Problem(f"Unknown audio ducking operation: {op}")

    new_on = updates.get(("audio", "duck"), cur_on)
    new_level = updates.get(("audio", "duck_level"), cur_level)
    new_mode = updates.get(("audio", "duck_mode"), cur_mode)

    if dry:
        if ("audio", "duck") in updates and ("audio", "duck_level") in updates:
            return _ans(f"Would turn audio ducking {'on' if new_on else 'off'} at {new_level}%.")
        if ("audio", "duck") in updates and ("audio", "duck_mode") in updates:
            return _ans(f"Would turn audio ducking {'on' if new_on else 'off'} in {new_mode} mode.")
        if ("audio", "duck") in updates:
            return _ans(f"Would turn audio ducking {'on' if new_on else 'off'}.")
        if ("audio", "duck_mode") in updates and ("audio", "duck_level") in updates:
            return _ans(f"Would set audio ducking to {new_mode} mode at {new_level}%.")
        if ("audio", "duck_mode") in updates:
            return _ans(f"Would set audio ducking to {new_mode} mode.")
        return _ans(f"Would set audio duck level to {new_level}%.")

    applied = update_config(updates)
    if ("audio", "duck") in applied:
        new_on = bool(applied[("audio", "duck")])
    if ("audio", "duck_level") in applied:
        new_level = int(applied[("audio", "duck_level")])
    if ("audio", "duck_mode") in applied:
        new_mode = str(applied[("audio", "duck_mode")])
    if isinstance(cfg, dict):
        aud_tbl = cfg.setdefault("audio", {})
        if isinstance(aud_tbl, dict):
            if ("audio", "duck") in applied:
                aud_tbl["duck"] = new_on
            if ("audio", "duck_level") in applied:
                aud_tbl["duck_level"] = new_level
            if ("audio", "duck_mode") in applied:
                aud_tbl["duck_mode"] = new_mode

    if (("audio", "duck") in applied or ("audio", "duck_level") in applied) and audio_has_saved_state():
        audio_sync_active_duck(cfg)

    if ("audio", "duck") in applied:
        if new_on and ("audio", "duck_mode") in applied:
            return _ans(f"Audio ducking turned on at {new_level}% ({new_mode} mode).")
        return _ans(f"Audio ducking turned on at {new_level}%." if new_on else "Audio ducking turned off.")
    if ("audio", "duck_mode") in applied and ("audio", "duck_level") in applied:
        suffix = " (ducking is off)" if not new_on else ""
        return _ans(f"Audio ducking set to {new_mode} mode at {new_level}%{suffix}.")
    if ("audio", "duck_mode") in applied:
        if not new_on:
            return _ans(f"Audio ducking set to {new_mode} mode (ducking is off).")
        return _ans(f"Audio ducking set to {new_mode} mode.")
    if not new_on:
        return _ans(f"Audio duck level set to {new_level}% (ducking is off).")
    return _ans(f"Audio duck level set to {new_level}%.")


def music_player_run(cfg, op="", player="", dry=False):
    """View, list, or change fogg's default music player (`audio.music_player`)."""
    cur = music_player_of(cfg)
    cur_label = music_player_label(cur)
    act = str(op or "").strip().lower()
    raw_player = str(player or "").strip()

    status_ops = ("status", "get", "check", "show", "current")
    list_ops = ("list", "options", "choices", "available")
    set_ops = ("set", "use", "switch", "change", "select", "pick")

    if not act:
        act = "set" if raw_player else "status"
    elif act not in (status_ops + list_ops + set_ops):
        # Allow direct player name passed as `op` (e.g. `fogg audio music cliamp`).
        if not raw_player:
            raw_player = str(op).strip()
        else:
            raw_player = f"{str(op).strip()} {raw_player}".strip()
        act = "set"

    if act in status_ops and not raw_player:
        if cur == "auto":
            return _ans("Default music player is Auto.")
        return _ans(f"Default music player is {cur_label}.")

    if act in list_ops:
        names = ", ".join(p["label"] for p in MUSIC_PLAYERS)
        return _ans(f"Default music player is {cur_label}. Options: {names}, or any custom player.")

    if not raw_player:
        raise Problem("Specify a music player, like YouTube, cliamp, Spotify, or Auto.")

    target = normalize_music_player(raw_player, default="")
    target_label = music_player_label(target)
    if dry:
        return _ans(f"Would set default music player to {target_label}.")

    applied = update_config({("audio", "music_player"): target})
    target = str(applied[("audio", "music_player")])
    target_label = music_player_label(target)
    if isinstance(cfg, dict):
        aud_tbl = cfg.setdefault("audio", {})
        if isinstance(aud_tbl, dict):
            aud_tbl["music_player"] = target
    return _ans(f"Default music player set to {target_label}.")


def audio_enhance_run(cfg, target="status", op="", value=None, dry=False):
    """Voice & CLI control for stereo PipeWire AEC, post-AEC DeepFilterNet denoiser,
    fast wake-word KWS, local Silero VAD, and speaker voiceprint filtering."""
    tgt = str(target or "status").strip().lower()
    act = str(op or "").strip().lower()
    s = audio_settings(cfg)

    if tgt in ("aec", "echo", "echo_cancel"):
        st = aec_status()
        if not act or act in ("status", "check", "show"):
            if not st["aec_active"]:
                return _ans("Echo cancellation is not active.")
            ch = "stereo" if st["stereo_ref"] else "mono-only"
            dn = ", with DeepFilterNet denoiser active" if st["denoise_active"] else ""
            return _ans(f"Echo cancellation is active ({ch} speaker reference{dn}).")
        if act in ("install", "repair", "fix", "on", "enable"):
            if dry:
                return _ans("Would install stereo PipeWire echo cancellation and restart PipeWire.")
            install_pipewire_audio_configs(denoise=s["denoise"], attenuation_db=s["denoise_attenuation_db"], restart=True)
            update_config({("subtitles", "device"): "auto", ("wake", "device"): "auto"})
            st2 = aec_status()
            if st2["aec_active"] and st2["stereo_ref"]:
                return _ans("Stereo echo cancellation is active on both speaker channels.")
            if st2["aec_active"]:
                return _ans("Echo cancellation restarted.")
            return _ans("Installed echo cancellation config; restart PipeWire if not yet active.")
        raise Problem(f"Unknown AEC operation: {op}")

    if tgt in ("denoise", "denoiser", "deepfilter", "noise_suppression"):
        st = aec_status()
        if not act or act in ("status", "check", "show"):
            if st["denoise_active"]:
                return _ans(f"DeepFilterNet noise suppression is on ({int(round(s['denoise_attenuation_db']))} dB).")
            if s["denoise"]:
                return _ans("DeepFilterNet noise suppression is enabled in config, waiting for PipeWire.")
            return _ans("DeepFilterNet noise suppression is off.")
        if act in ("on", "enable", "install"):
            if dry:
                return _ans("Would enable post-AEC DeepFilterNet noise suppression.")
            if not denoise_plugin_path():
                download_deepfilter_ladspa()
            att = float(value) if value is not None else s["denoise_attenuation_db"]
            att = max(10.0, min(100.0, att))
            update_config({
                ("audio", "denoise"): True,
                ("audio", "denoise_attenuation_db"): round(att, 1),
                ("subtitles", "device"): "auto",
                ("wake", "device"): "auto",
            })
            if isinstance(cfg, dict):
                aud_tbl = cfg.setdefault("audio", {})
                aud_tbl["denoise"] = True
                aud_tbl["denoise_attenuation_db"] = round(att, 1)
            install_pipewire_audio_configs(denoise=True, attenuation_db=att, restart=True)
            return _ans(f"DeepFilterNet noise suppression enabled after echo cancellation ({int(round(att))} dB).")
        if act in ("off", "disable"):
            if dry:
                return _ans("Would disable DeepFilterNet noise suppression.")
            update_config({("audio", "denoise"): False})
            if isinstance(cfg, dict):
                cfg.setdefault("audio", {})["denoise"] = False
            install_pipewire_audio_configs(denoise=False, restart=True)
            return _ans("DeepFilterNet noise suppression turned off; WebRTC noise suppression restored.")
        if act == "toggle":
            return audio_enhance_run(cfg, target="denoise", op="off" if s["denoise"] else "on", value=value, dry=dry)
        raise Problem(f"Unknown denoise operation: {op}")

    if tgt in ("vad", "silero", "silero_vad"):
        cur = bool(cfg.get("wake", {}).get("local_vad", True)) if isinstance(cfg, dict) else True
        if not act or act in ("status", "check", "show"):
            ml = audio_ml_status(cfg)
            ready = "ready" if ml.get("silero_vad") else "not installed"
            return _ans(f"Local Silero VAD is {'on' if cur else 'off'} ({ready}).")
        want = (not cur) if act == "toggle" else (act in ("on", "enable", "true"))
        if dry:
            return _ans(f"Would turn local Silero VAD {'on' if want else 'off'}.")
        update_config({("wake", "local_vad"): want})
        if isinstance(cfg, dict):
            cfg.setdefault("wake", {})["local_vad"] = want
        return _ans(f"Local Silero VAD turned {'on' if want else 'off'}.")

    if tgt in ("kws", "wake_engine", "fast_wake", "openwakeword"):
        cur = str(cfg.get("wake", {}).get("engine", "auto") or "auto").strip().lower() if isinstance(cfg, dict) else "auto"
        if not act or act in ("status", "check", "show"):
            ml = audio_ml_status(cfg)
            ready = "ready" if ml.get("kws_model") else "not trained yet"
            return _ans(f"Wake word engine is {cur} (fast KWS {ready}).")
        if act in ("train", "retrain", "setup"):
            if dry:
                return _ans("Would train the local fast wake-word model for fogg.")
            info = audio_ml_train_wake(cfg)
            return _ans(f"Trained fast wake-word model ({info.get('positives', 0)} positive samples).")
        if act in ("on", "enable", "fast", "kws", "openwakeword"):
            target_eng = "kws"
        elif act in ("off", "disable", "whisper"):
            target_eng = "whisper"
        elif act == "auto":
            target_eng = "auto"
        elif act == "toggle":
            target_eng = "whisper" if cur in ("kws", "auto") else "auto"
        else:
            raise Problem(f"Unknown wake engine operation: {op}")
        if dry:
            return _ans(f"Would set wake word engine to {target_eng}.")
        update_config({("wake", "engine"): target_eng})
        if isinstance(cfg, dict):
            cfg.setdefault("wake", {})["engine"] = target_eng
        return _ans(f"Wake word engine set to {target_eng}.")

    if tgt in ("voiceprint", "speaker", "speaker_verify"):
        cur = bool(cfg.get("wake", {}).get("voiceprint", False)) if isinstance(cfg, dict) else False
        if not act or act in ("status", "check", "show"):
            ml = audio_ml_status(cfg)
            enrolled = ml.get("voiceprint_enrolled", False)
            return _ans(f"Voiceprint speaker filtering is {'on' if cur else 'off'} ({'enrolled' if enrolled else 'not enrolled'}).")
        if act in ("enroll", "record", "train"):
            if dry:
                return _ans("Would record a short voice sample to enroll your voiceprint.")
            info = audio_ml_enroll_voiceprint(cfg)
            update_config({("wake", "voiceprint"): True})
            if isinstance(cfg, dict):
                cfg.setdefault("wake", {})["voiceprint"] = True
            return _ans(f"Voiceprint enrolled ({info.get('samples', 1)} sample) and enabled.")
        if act in ("clear", "reset", "delete"):
            if dry:
                return _ans("Would clear your saved voiceprint.")
            audio_ml_clear_voiceprint()
            update_config({("wake", "voiceprint"): False})
            if isinstance(cfg, dict):
                cfg.setdefault("wake", {})["voiceprint"] = False
            return _ans("Saved voiceprint cleared and disabled.")
        want = (not cur) if act == "toggle" else (act in ("on", "enable", "true"))
        if dry:
            return _ans(f"Would turn voiceprint filtering {'on' if want else 'off'}.")
        update_config({("wake", "voiceprint"): want})
        if isinstance(cfg, dict):
            cfg.setdefault("wake", {})["voiceprint"] = want
        return _ans(f"Voiceprint speaker filtering turned {'on' if want else 'off'}.")

    # Combined status summary
    st = aec_status()
    ml = audio_ml_status(cfg)
    aec_txt = "stereo AEC" if (st["aec_active"] and st["stereo_ref"]) else ("mono AEC" if st["aec_active"] else "no AEC")
    dn_txt = "DeepFilterNet on" if st["denoise_active"] else "DeepFilterNet off"
    kws_txt = "fast KWS ready" if ml.get("kws_model") else "Whisper wake"
    vp_txt = "voiceprint enrolled" if ml.get("voiceprint_enrolled") else "no voiceprint"
    return _ans(f"Audio pipeline: {aec_txt}, {dn_txt}, {kws_txt}, {vp_txt}.")


def cmd_audio(cfg, argv):
    """fogg audio duck|music|bridge|aec|denoise|ml|voiceprint|pause|resume|restore|status|verify [ARGS...]"""
    what = argv[0] if argv else "status"
    holder = argv[1] if len(argv) > 1 else "manual"
    if what == "pause":
        audio_hold(cfg, holder)
    elif what == "resume":
        audio_release(cfg, holder)
    elif what == "restore":
        audio_release(cfg, "--all")
        print("Restored ducked/paused audio.")
    elif what == "duck":
        op = argv[1] if len(argv) > 1 else "status"
        lvl = argv[2] if len(argv) > 2 else None
        mode = argv[3] if len(argv) > 3 else None
        print(audio_duck_run(cfg, op=op, level=lvl, mode=mode)["answer"])
    elif what in ("aec", "echo"):
        sub = (argv[1] if len(argv) > 1 else "status").strip().lower()
        print(audio_enhance_run(cfg, target="aec", op=sub)["answer"])
    elif what in ("denoise", "denoiser", "deepfilter"):
        sub = (argv[1] if len(argv) > 1 else "status").strip().lower()
        val = argv[2] if len(argv) > 2 else None
        print(audio_enhance_run(cfg, target="denoise", op=sub, value=val)["answer"])
    elif what in ("ml", "setup-ml", "setup_ml"):
        sub = (argv[1] if len(argv) > 1 else "status").strip().lower()
        if what in ("setup-ml", "setup_ml") or sub in ("install", "setup"):
            info = audio_ml_setup(cfg)
            print(
                f"Audio ML ready: venv={info['venv']}, silero_vad={info['silero_vad']}, "
                f"kws_model={info['kws_model']}, speaker_model={info['speaker_model']}"
            )
        elif sub in ("train-wake", "train", "train_wake"):
            info = audio_ml_train_wake(cfg)
            print(f"Trained wake model: {info.get('model_path')} ({info.get('positives', 0)} pos, acc={info.get('accuracy', 0):.1%})")
        else:
            st = audio_ml_status(cfg)
            print(
                f"Audio ML: venv={'ok' if st['venv'] else 'missing'}, "
                f"silero_vad={'ok' if st['silero_vad'] else 'missing'}, "
                f"kws_backbone={'ok' if st['kws_backbone'] else 'missing'}, "
                f"kws_model={'ok' if st['kws_model'] else 'missing'}, "
                f"speaker_model={'ok' if st['speaker_model'] else 'missing'}, "
                f"voiceprint={'enrolled' if st['voiceprint_enrolled'] else 'not enrolled'}"
            )
    elif what in ("voiceprint", "speaker", "enroll"):
        sub = "enroll" if what == "enroll" else ((argv[1] if len(argv) > 1 else "status").strip().lower())
        print(audio_enhance_run(cfg, target="voiceprint", op=sub)["answer"])
    elif what in ("music", "music-player", "music_player", "player"):
        rest = argv[1:]
        if not rest:
            print(music_player_run(cfg, op="status")["answer"])
        elif rest[0].strip().lower() in ("status", "get", "check", "show", "list", "options", "choices"):
            print(music_player_run(cfg, op=rest[0])["answer"])
        elif rest[0].strip().lower() in ("set", "use", "switch", "change"):
            print(music_player_run(cfg, op="set", player=" ".join(rest[1:]).strip())["answer"])
        else:
            print(music_player_run(cfg, op="set", player=" ".join(rest).strip())["answer"])
    elif what == "bridge":
        sub = (argv[1] if len(argv) > 1 else "status").strip().lower()
        if sub == "install":
            info = browser_bridge_install()
            print(f"Installed fogg browser bridge ({len(info['hosts'])} host manifest(s)).")
            if info["flags_changed"]:
                print(f"Updated {info['flags_file']} (restart Chromium once to activate the extension).")
            else:
                print(f"Extension already configured in {info['flags_file']}.")
        elif sub == "uninstall":
            info = browser_bridge_uninstall()
            print(f"Removed {len(info['removed_hosts'])} host manifest(s); flags updated: {info['flags_changed']}.")
        elif sub == "status":
            st = browser_bridge_status()
            print(
                f"Browser bridge: {'installed' if st['installed_hosts'] and st['flags_configured'] else 'not fully installed'} "
                f"(live connections: {st['live_count']}, flags: {'ok' if st['flags_configured'] else 'missing'}, "
                f"hosts: {len(st['installed_hosts'])})"
            )
            for b in st["live_bridges"]:
                print(f"  - {b['browser_binary']} (pid {b['browser_pid']}, audible tabs: {b['audible_tabs']})")
        else:
            print("Usage: fogg audio bridge [status|install|uninstall]", file=sys.stderr)
            return 1
    elif what == "verify":
        sub = (argv[1] if len(argv) > 1 else "status").strip().lower()
        if sub == "now":
            res = verify_media_playback(cfg, window=focused_window())
            if res["ok"]:
                extra = f" (fixed: {', '.join(res['fixes'])})" if res["fixes"] else ""
                print(f"Playback OK: {res['player'] or 'player'} ({res['status'] or 'Playing'}){extra}")
                return 0
            print(res["issue"] or "Playback verification failed.", file=sys.stderr)
            return 1
        print(media_check_run(cfg, state=sub)["answer"])
    elif what == "status":
        audio_recover(cfg)
        with locked("audio_pause"):
            state = _audio_load()
            _audio_prune(state)
            _audio_save(state)
        s = audio_settings(cfg)
        duck_desc = (
            f"on at {s['duck_level']}% ({s['duck_mode']})"
            if s["duck"]
            else f"off (level {s['duck_level']}%, {s['duck_mode']})"
        )
        holders = sorted(state.get("holders", {}))
        mpris = state.get("mpris", [])
        ducked = state.get("ducked", {})
        browser_ducked = state.get("browser_ducked", {})
        mpris_ducked = state.get("mpris_ducked", {})
        live_bridges = len(_browser_bridge_ping_all(timeout=0.25))
        aec_st = aec_status()
        aec_txt = "stereo AEC" if (aec_st["aec_active"] and aec_st["stereo_ref"]) else ("mono AEC" if aec_st["aec_active"] else "no AEC")
        if aec_st["denoise_active"]:
            aec_txt += "+DeepFilterNet"
        if holders:
            print(
                f"Held by: {', '.join(holders)} "
                f"(browser: {len(browser_ducked)}, MPRIS vol: {len(mpris_ducked)}, "
                f"streams: {len(ducked)}, MPRIS paused: {len(mpris)}; "
                f"ducking {duck_desc}, bridges: {live_bridges}, mic: {aec_txt})"
            )
        elif ducked or browser_ducked or mpris_ducked:
            print(
                f"Pending restore: browser={len(browser_ducked)}, MPRIS vol={len(mpris_ducked)}, "
                f"streams={len(ducked)} (ducking {duck_desc}, mic: {aec_txt})"
            )
        else:
            mp_label = music_player_label(s["music_player"])
            print(f"Audio: normal (no active holds; ducking {duck_desc}, music player: {mp_label}, browser bridges: {live_bridges}, mic: {aec_txt})")
    elif what == "_watch_dictation":
        with locked("audio_watch", wait=False) as watch:
            if not watch.held:
                return 0
            # Wait briefly for voxtype to enter recording (in case pause ran right
            # before `voxtype record start`), then stay until recording stops.
            deadline = time.monotonic() + 2.0
            while voxtype_state() != "recording" and time.monotonic() < deadline:
                time.sleep(0.04)
            end = time.monotonic() + 600.0
            while voxtype_state() == "recording" and time.monotonic() < end:
                time.sleep(0.05)
            audio_release(cfg, "dictation")
    else:
        print("Usage: fogg audio duck|music|bridge|aec|denoise|ml|voiceprint|pause|resume|restore|status|verify [ARGS...]", file=sys.stderr)
        return 1
    return 0


def cmd_speak(cfg, argv):
    """Play a recording, the spark moving with it. 0: played to the end.
    2: the talk key went down (or dictation began), so the user has the floor."""
    dry = bool(argv) and argv[0] in ("-n", "--dry-run")
    argv = argv[1:] if dry else argv
    if not argv:
        print("Usage: fogg speak [-n] WAV [TEXT...]", file=sys.stderr)
        return 1
    file, text = os.path.expanduser(argv[0]), " ".join(argv[1:]).strip()
    if text:
        record_last_reply(text, source="speak")
    if dry:
        return speak_wav(cfg, file, text=text, dry=True, kind="recording")
    with audio_paused(cfg, "fogg-speak"):
        return speak_wav(cfg, file, text=text, dry=False, kind="recording")


# -------------------------------------------------------------- subtitles --
#
# Live-streamed subtitles while the user speaks. During push-to-talk / latched
# recording, `LiveSubtitles` taps the microphone in parallel via PipeWire
# (`parec`) and streams incremental transcripts from a warm local
# `whisper-server` (`fogg-stt.service`, or an optional secondary STT server
# when configured, or the wake listener's own server) straight to the spark overlay.
# Wake-word listening (`cmd_listen`) uses the same `"partial"` overlay state.

STT_UNIT = "fogg-stt.service"


def subtitles_state_path():
    return os.path.join(STATE_DIR, "subtitles")


def subtitles_enabled(cfg):
    return _read_toggle(subtitles_state_path(), cfg.get("subtitles", {}).get("enabled", True))


def set_subtitles(on):
    _write_toggle(subtitles_state_path(), on)


def subtitles_settings(cfg):
    import urllib.parse
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    models = os.path.expanduser("~/.local/share/voxtype/models/")
    url = str(s.get("url") or "http://127.0.0.1:8179/inference").strip()
    parsed = urllib.parse.urlsplit(url) if url else None
    host = (parsed.hostname if parsed and parsed.hostname else None) or str(s.get("host") or "127.0.0.1")
    port = (parsed.port if parsed and parsed.port else None) or int(s.get("port", 8179))
    gpu = bool(s.get("gpu", True))
    default_threads = 0 if gpu else 8
    device = str(s.get("device") or "auto").strip()
    return {
        "enabled": bool(s.get("enabled", True)),
        "url": url,
        "host": host,
        "port": port,
        "lt_url": str(s.get("lt_url") or "http://127.0.0.1:8178/v1/audio/transcriptions").strip(),
        "model": os.path.expanduser(str(s.get("model") or os.path.join(models, "ggml-base.en.bin"))),
        "vad_model": os.path.expanduser(str(s.get("vad_model") or os.path.join(models, "ggml-silero-vad.bin"))),
        "vad_threshold": float(s.get("vad_threshold", 0.35)),
        "language": str(s.get("language") or "en"),
        "hint": str(s.get("hint") if "hint" in s else "Fogg."),
        "gpu": gpu,
        "threads": int(s.get("threads", default_threads)),
        "device": device,
        "interval_ms": max(50, int(s.get("interval_ms", 75))),
        "min_audio_ms": max(120, int(s.get("min_audio_ms", 160))),
        "max_chars": max(60, int(s.get("max_chars", 280))),
        "timeout_s": float(s.get("timeout_s", 4.0)),
    }


def voxtype_language():
    """Active dictation language from voxtype's config ('en', 'lt', ...)."""
    import tomllib
    cfg_path = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                            "voxtype", "config.toml")
    try:
        with open(cfg_path, "rb") as f:
            vc = tomllib.load(f)
        lang = vc.get("whisper", {}).get("language", "en")
        if isinstance(lang, list):
            lang = lang[0] if lang else "en"
        return str(lang or "en").strip().lower()
    except (OSError, tomllib.TOMLDecodeError):
        return "en"


def _tcp_open(host, port, timeout=0.08):
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def subtitles_endpoint(cfg):
    """Return (url, is_lt) for the warmest reachable local STT server, or None."""
    import urllib.parse
    ss = subtitles_settings(cfg)
    candidates = []
    if voxtype_language() == "lt" and ss["lt_url"]:
        candidates.append((ss["lt_url"], True))
    if ss["url"]:
        candidates.append((ss["url"], False))
    wake_port = read("whisper_port")
    if wake_port.isdigit():
        candidates.append((f"http://127.0.0.1:{wake_port}/inference", False))
    for url, is_lt in candidates:
        p = urllib.parse.urlsplit(url)
        if p.scheme in ("http", "https") and p.hostname and p.port:
            if _tcp_open(p.hostname, p.port):
                return url, is_lt
    return None


def whisper_infer_url(url, pcm, hint="", timeout=4.0, pad_s=0.15):
    """POST 16 kHz mono s16le PCM to a whisper.cpp / OpenAI-compatible HTTP endpoint."""
    import io
    import json
    import re
    import urllib.request
    import uuid
    import wave
    pcm = bytes(pcm) + b"\0" * (int(RATE * pad_s) * 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(pcm)
    mark = uuid.uuid4().hex
    fields = [("response_format", "json"), ("temperature", "0.0")] + ([("prompt", hint)] if hint else [])
    body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode() for n, v in fields)
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
             "Content-Type: audio/wav\r\n\r\n").encode() + buf.getvalue() + f"\r\n--{mark}--\r\n".encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={mark}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        text = json.load(r).get("text") or ""
    return " ".join(re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text).split())


def subtitles_display_text(text, max_chars=280):
    """Keep live subtitles readable: for very long speech, show the trailing window."""
    clean = " ".join((text or "").split())
    if len(clean) <= max_chars:
        return clean
    tail = clean[-(max_chars - 2):]
    if " " in tail:
        tail = tail.split(" ", 1)[1]
    return "… " + tail.lstrip()


class LiveSubtitles:
    """Streams live partial transcripts while push-to-talk is active and optionally
    finalizes the transcript directly on the warm local STT server on key release."""

    def __init__(self, cfg, session, emit_partials=True):
        import threading
        self.cfg, self.session, self.ss = cfg, session, subtitles_settings(cfg)
        self.emit_partials = bool(emit_partials)
        self.last_text = ""
        self._stop, self._lock = threading.Event(), threading.Lock()
        self._pcm = bytearray()
        self._total_bytes = self._last_inferred_total = 0
        self._proc = self._reader = self._worker = self._endpoint = None
        self._device = ""
        self._use_norm = False

    def start(self):
        import shutil
        import subprocess
        import threading
        ep = subtitles_endpoint(self.cfg) if shutil.which("parec") else None
        if not ep:
            return False
        self._endpoint = ep
        dev = best_mic_device(self.cfg) if self.ss["device"] == "auto" else self.ss["device"]
        self._device = dev
        self._use_norm = dev in (AEC_SOURCE, DENOISE_SOURCE)
        argv = ["parec", f"--device={dev}", f"--rate={RATE}", "--channels=1", "--format=s16le",
                "--raw", "--latency-msec=20", "--process-time-msec=20", "--client-name=fogg-subtitles"]
        try:
            self._proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, bufsize=0)
        except OSError:
            self._proc = None
            return False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._worker = threading.Thread(target=self._infer_loop, daemon=True)
        self._reader.start()
        self._worker.start()
        return True

    def _effective_hint(self, is_lt):
        return "" if is_lt else build_stt_hint(self.cfg, self.ss["hint"])

    def _read_loop(self):
        size, max_bytes, keep_bytes = 320 * 2, 58 * RATE * 2, 56 * RATE * 2
        stdout = self._proc.stdout if self._proc else None
        while stdout is not None and not self._stop.is_set():
            data = stdout.read(size)
            if not data:
                break
            with self._lock:
                self._pcm.extend(data)
                self._total_bytes += len(data)
                if len(self._pcm) > max_bytes:
                    del self._pcm[:len(self._pcm) - keep_bytes]

    def _infer_loop(self):
        url, is_lt = self._endpoint
        interval_s = self.ss["interval_ms"] / 1000.0
        min_bytes = int(RATE * 2 * (self.ss["min_audio_ms"] / 1000.0))
        max_chars, hint, timeout_s = self.ss["max_chars"], self._effective_hint(is_lt), self.ss["timeout_s"]
        spark = Spark() if self.emit_partials else None
        last_sent, last_total = "", 0
        try:
            while not self._stop.is_set() and read("recording") == self.session:
                t0, snap, snap_total = time.monotonic(), None, 0
                with self._lock:
                    if len(self._pcm) >= min_bytes and self._total_bytes > last_total:
                        snap, snap_total = bytes(self._pcm), self._total_bytes
                        last_total = snap_total
                if snap is not None:
                    try:
                        pcm_in = normalize_pcm(snap) if self._use_norm else snap
                        text = apply_vocabulary(self.cfg, whisper_infer_url(url, pcm_in, hint=hint, timeout=timeout_s))
                    except Exception:
                        text = ""
                    if self._stop.is_set() or read("recording") != self.session:
                        break
                    if text:
                        self.last_text, self._last_inferred_total = text, snap_total
                        if spark is not None:
                            shown = subtitles_display_text(text, max_chars)
                            if shown != last_sent:
                                last_sent = shown
                                spark.send({"state": "partial", "text": shown})
                self._stop.wait(max(0.02, interval_s - (time.monotonic() - t0)))
        finally:
            if spark is not None:
                spark.close()

    def stop(self):
        self._stop.set()
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                if proc.stdout:
                    proc.stdout.close()
                proc.wait(timeout=0.2)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
        for t in (self._reader, self._worker):
            if t is not None:
                t.join(timeout=0.15)
        return self.last_text

    def finalize(self):
        """Stop capture and return a crisp final streamed transcript via the warm local STT server."""
        self.stop()
        if not self._endpoint:
            return ""
        url, is_lt = self._endpoint
        min_bytes = int(RATE * 2 * (self.ss["min_audio_ms"] / 1000.0))
        with self._lock:
            snap, total = bytes(self._pcm), self._total_bytes
        if len(snap) < min_bytes:
            return self.last_text
        if self.last_text and (total - self._last_inferred_total) <= int(RATE * 2 * 0.08):
            return apply_vocabulary(self.cfg, self.last_text)
        try:
            pcm_in = normalize_pcm(snap) if self._use_norm else snap
            text = apply_vocabulary(self.cfg, whisper_infer_url(url, pcm_in, hint=self._effective_hint(is_lt), timeout=self.ss["timeout_s"]))
            if text:
                self.last_text, self._last_inferred_total = text, total
                return text
        except Exception:
            pass
        return apply_vocabulary(self.cfg, self.last_text) if self.last_text else ""


def _stt_unit_path():
    return _unit_path(STT_UNIT)


def _stt_server_argv(cfg):
    import shlex
    import shutil
    ss = subtitles_settings(cfg)
    bin_path = shutil.which("whisper-server")
    if not bin_path:
        raise Problem("whisper-server is not installed")
    if not os.path.exists(ss["model"]):
        raise Problem(f"No speech model at {ss['model']}")
    argv = _whisper_server_argv(
        bin_path, ss["host"], ss["port"], ss["model"], ss["language"],
        ss["gpu"], ss["threads"], ss["vad_model"], ss["vad_threshold"],
    )
    return argv, shlex.join(argv)


def cmd_subtitles(cfg, argv):
    """fogg subtitles on | off | start | stop | restart | status"""
    what = argv[0] if argv else "status"
    if what in ("on", "off"):
        set_subtitles(what == "on")
        print(f"Live subtitles: {what}")
    elif what in ("start", "restart"):
        _, exec_cmd = _stt_server_argv(cfg)
        _install_and_start_unit(
            STT_UNIT, _stt_unit_path(), "fogg subtitles: local streaming whisper-server",
            exec_cmd, restart=(what == "restart"), err_label="subtitles server",
        )
        ss = subtitles_settings(cfg)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if _tcp_open(ss["host"], ss["port"]):
                mode = "GPU" if ss["gpu"] else f"CPU ({ss['threads']} threads)"
                print(f"Live subtitles server ready: {ss['url']} ({os.path.basename(ss['model'])}, {mode})")
                return 0
            time.sleep(0.1)
        raise Problem(f"Subtitles server did not come up (check: journalctl --user -u {STT_UNIT})")
    elif what == "stop":
        _systemctl("disable", "--now", STT_UNIT)
        print("Live subtitles server stopped.")
    elif what == "status":
        ss, ep = subtitles_settings(cfg), subtitles_endpoint(cfg)
        active = _systemctl("is-active", STT_UNIT).stdout.strip()
        extra = f" · ready ({ep[0]})" if ep else f" · server {active or 'stopped'}"
        print(f'Live subtitles: {"on" if subtitles_enabled(cfg) else "off"} ({ss["url"]}){extra}')
    else:
        print("Usage: fogg subtitles on|off|start|stop|restart|status", file=sys.stderr)
        return 1
    return 0


