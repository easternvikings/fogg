# ------------------------------------------------------------------ audio --
#
# Optionally pause other playing MPRIS media players while the user talks to
# Fogg or activates a talk button (including dictation via
# `fogg audio pause dictation`), and resume them afterwards. Never lowers or
# alters any app's volume.

FOGG_PW_PROPS = "application.id=fogg application.name=Fogg media.role=Assistant"
AEC_CONF_NAME = "99-fogg-echo-cancel.conf"
_LEGACY_DENOISE_CONF_NAME = "99-fogg-denoise.conf"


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


def audio_settings(cfg):
    a = cfg.get("audio", {}) if isinstance(cfg, dict) else {}
    raw_player = a.get("music_player", "youtube")
    try:
        music_player = normalize_music_player(raw_player, default="youtube")
    except Problem:
        music_player = "youtube"
    return {
        "followup_pause": bool(a.get("followup_pause", a.get("followup_duck", True))),
        "pause_other": bool(a.get("pause_other", True)),
        "resume": bool(a.get("resume", True)),
        "verify_playback": bool(a.get("verify_playback", True)),
        "music_player": music_player,
        "ignore": _as_str_list(a.get("ignore", []), lower=True),
    }


def best_mic_device(cfg=None):
    """Return PipeWire's echo-cancelled mic source when present, else @DEFAULT_SOURCE@."""
    return aec_device()


def aec_status(config_home=None):
    """Inspect PipeWire AEC stereo reference linkage."""
    import subprocess
    cfg_root = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    pw_dir = os.path.join(cfg_root, "pipewire", "pipewire.conf.d")
    aec_conf = os.path.join(pw_dir, AEC_CONF_NAME)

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
    linked_monitors = []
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
    except (OSError, subprocess.TimeoutExpired):
        pass

    has_fl = any(m.endswith(":monitor_FL") for m in linked_monitors)
    has_fr = any(m.endswith(":monitor_FR") for m in linked_monitors)
    stereo_ref = has_fl and has_fr
    return {
        "aec_active": aec_active,
        "stereo_ref": stereo_ref,
        "linked_monitors": linked_monitors,
        "conf_installed": os.path.isfile(aec_conf),
        "conf_path": aec_conf,
        "active_source": AEC_SOURCE if aec_active else "@DEFAULT_SOURCE@",
    }


def install_pipewire_audio_configs(restart=True, config_home=None):
    """Install/update stereo PipeWire AEC config and remove any legacy denoiser drop-in."""
    import subprocess
    cfg_root = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    pw_dir = os.path.join(cfg_root, "pipewire", "pipewire.conf.d")
    os.makedirs(pw_dir, exist_ok=True)

    aec_src = os.path.join(HERE, "pipewire", AEC_CONF_NAME)
    if not os.path.isfile(aec_src):
        raise Problem(f"Missing PipeWire AEC template: {aec_src}")

    with open(aec_src, encoding="utf-8") as f:
        aec_text = f.read()

    aec_dst = os.path.join(pw_dir, AEC_CONF_NAME)
    tmp_aec = f"{aec_dst}.tmp.{os.getpid()}"
    with open(tmp_aec, "w", encoding="utf-8") as f:
        f.write(aec_text)
    os.replace(tmp_aec, aec_dst)

    legacy_dn = os.path.join(pw_dir, _LEGACY_DENOISE_CONF_NAME)
    if os.path.isfile(legacy_dn):
        try:
            os.unlink(legacy_dn)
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


def _is_active_audio_sink_input(item, ignore=()):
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
    return [item for item in items if _is_active_audio_sink_input(item, ignore)]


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


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True


def _audio_state_path():
    return os.path.join(STATE_DIR, "audio_pause.json")


def _legacy_audio_duck_state_path():
    return os.path.join(STATE_DIR, "audio_duck.json")


def audio_has_saved_state():
    return (
        os.path.exists(_audio_state_path())
        or os.path.exists(path("audio_pause.json"))
        or os.path.exists(_legacy_audio_duck_state_path())
    )


def _audio_clear_files():
    for fp in (_audio_state_path(), path("audio_pause.json"), _legacy_audio_duck_state_path()):
        try:
            os.unlink(fp)
        except OSError:
            pass


def _audio_load():
    fp = _audio_state_path()
    data = _read_json(fp, default=False) if os.path.exists(fp) else False
    if not isinstance(data, dict):
        data = _read_json(path("audio_pause.json"), default=False)
    if not isinstance(data, dict):
        data = _read_json(_legacy_audio_duck_state_path(), default={})
    if not isinstance(data, dict):
        data = {}

    raw_holders = data.get("holders")
    holders = dict(raw_holders) if isinstance(raw_holders, dict) else {}
    return {
        "holders": holders,
        "mpris": list(data.get("mpris") or []),
        "paused_at": float(data.get("paused_at") or 0.0),
        "audible": bool(data.get("audible", False)),
    }


def _audio_save(state):
    import json
    import tempfile
    if not state.get("holders") and not state.get("mpris"):
        _audio_clear_files()
        return
    dst = _audio_state_path()
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd, tmp_fp = tempfile.mkstemp(prefix=".audio-pause-", suffix=".json.tmp", dir=os.path.dirname(dst))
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
    try:
        os.unlink(_legacy_audio_duck_state_path())
    except OSError:
        pass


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
            rec = read("recording")
            uses_vt = recording_uses_voxtype()
            if (not rec and age > 3.0) or (uses_vt and voxtype_state() in ("", "idle") and age > 10.0) or (not uses_vt and rec and not worker_alive(rec) and age > 10.0) or age > 600.0:
                dead.append(name)
        elif name == "dictation":
            if (voxtype_state() in ("", "idle") and age > 3.0) or age > 600.0:
                dead.append(name)
        elif name == "fogg-wake":
            if (pid <= 0 and age > 120.0) or (not os.path.exists(path("stay")) and age > 600.0):
                dead.append(name)
        elif name == "fogg-reply":
            if (pid <= 0 and age > 5.0) or (not read("followup") and age > 5.0) or age > 120.0:
                dead.append(name)
        elif pid <= 0 and name != "manual" and age > 120.0:
            dead.append(name)
    for name in dead:
        state["holders"].pop(name, None)


def audio_hold(cfg, holder, pid=0):
    """Pause other playing MPRIS media players while talking; acquire a ref-counted hold."""
    settings = audio_settings(cfg)
    if not settings["pause_other"]:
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
            had_audible = other_audio_playing(cfg)
            mpris = _mpris_pause_playing(settings["ignore"])
            for bus in mpris:
                if bus not in state["mpris"]:
                    state["mpris"].append(bus)
            if had_audible:
                state["audible"] = True
            state["paused_at"] = time.time()
        _audio_save(state)
    if holder == "dictation" and pid == 0:
        spawn([os.path.join(HERE, "fogg"), "audio", "_watch_dictation"])
    return True


def audio_release(cfg, holder):
    """Release `holder`; when the last holder leaves, resume paused MPRIS players."""
    mpris, should_resume = [], False
    settings = audio_settings(cfg)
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
        should_resume = settings["resume"]
        _audio_clear_files()
    if should_resume and mpris:
        _mpris_resume(mpris)
    return True


def audio_recover(cfg=None):
    """Prune dead/timed-out holders and resume any orphaned paused MPRIS players."""
    if not audio_has_saved_state():
        return False
    mpris, should_resume = [], False
    with locked("audio_pause"):
        state = _audio_load()
        _audio_prune(state)
        if state["holders"]:
            _audio_save(state)
            return False
        mpris = list(state.get("mpris") or [])
        should_resume = audio_settings(cfg)["resume"] if cfg is not None else True
        _audio_clear_files()
        if not mpris:
            return False
    if should_resume and mpris:
        _mpris_resume(mpris)
    return True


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
    """Voice & CLI control for stereo PipeWire echo cancellation (AEC)."""
    act = str(op or "").strip().lower()
    st = aec_status()

    if not act or act in ("status", "check", "show"):
        if not st["aec_active"]:
            return _ans("Echo cancellation is not active.")
        ch = "stereo" if st["stereo_ref"] else "mono-only"
        return _ans(f"Echo cancellation is active ({ch} speaker reference).")
    if act in ("install", "repair", "fix", "on", "enable"):
        if dry:
            return _ans("Would install stereo PipeWire echo cancellation and restart PipeWire.")
        install_pipewire_audio_configs(restart=True)
        update_config({("subtitles", "device"): "auto", ("wake", "device"): "auto"})
        st2 = aec_status()
        if st2["aec_active"] and st2["stereo_ref"]:
            return _ans("Stereo echo cancellation is active on both speaker channels.")
        if st2["aec_active"]:
            return _ans("Echo cancellation restarted.")
        return _ans("Installed echo cancellation config; restart PipeWire if not yet active.")
    raise Problem(f"Unknown AEC operation: {op}")


def cmd_audio(cfg, argv):
    """fogg audio music|aec|pause|resume|restore|status|verify [ARGS...]"""
    what = argv[0] if argv else "status"
    holder = argv[1] if len(argv) > 1 else "manual"
    if what == "pause":
        audio_hold(cfg, holder)
    elif what == "resume":
        audio_release(cfg, holder)
    elif what == "restore":
        audio_release(cfg, "--all")
        print("Resumed paused audio.")
    elif what in ("aec", "echo"):
        sub = (argv[1] if len(argv) > 1 else "status").strip().lower()
        print(audio_enhance_run(cfg, target="aec", op=sub)["answer"])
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
        holders = sorted(state.get("holders", {}))
        mpris = state.get("mpris", [])
        aec_st = aec_status()
        aec_txt = "stereo AEC" if (aec_st["aec_active"] and aec_st["stereo_ref"]) else ("mono AEC" if aec_st["aec_active"] else "no AEC")
        pause_txt = "pause on talk" if s["pause_other"] else "leave media playing"
        if holders:
            print(
                f"Held by: {', '.join(holders)} "
                f"(MPRIS paused: {len(mpris)}; {pause_txt}, mic: {aec_txt})"
            )
        else:
            mp_label = music_player_label(s["music_player"])
            print(f"Audio: normal (no active holds; {pause_txt}, music player: {mp_label}, mic: {aec_txt})")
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
        print("Usage: fogg audio music|aec|pause|resume|restore|status|verify [ARGS...]", file=sys.stderr)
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
# `whisper-server` (`fogg-stt.service`, or the wake listener's own server)
# straight to the spark overlay.
# Wake-word listening (`cmd_listen`) uses the same `"partial"` overlay state.

STT_UNIT = f"{_UNIT_PREFIX}stt.service"


def subtitles_state_path():
    return os.path.join(STATE_DIR, "subtitles")


def subtitles_enabled(cfg):
    return _read_toggle(subtitles_state_path(), cfg.get("subtitles", {}).get("enabled", True))


def set_subtitles(on):
    _write_toggle(subtitles_state_path(), on)


_GPU_VRAM_CACHE = {"mb": None}

_STT_MODEL_TIERS = {
    "high_gpu": (
        "ggml-large-v3-turbo.bin",
        "ggml-large-v3-turbo-q8_0.bin",
        "ggml-large-v3-turbo-q5_0.bin",
        "ggml-medium.en.bin",
        "ggml-small.en.bin",
        "ggml-base.en.bin",
        "ggml-tiny.en.bin",
    ),
    "mid_gpu": (
        "ggml-large-v3-turbo-q5_0.bin",
        "ggml-small.en.bin",
        "ggml-base.en.bin",
        "ggml-large-v3-turbo.bin",
        "ggml-tiny.en.bin",
    ),
    "cpu": (
        "ggml-base.en.bin",
        "ggml-tiny.en.bin",
        "ggml-small.en.bin",
        "ggml-large-v3-turbo-q5_0.bin",
        "ggml-large-v3-turbo.bin",
    ),
}


def detect_gpu_vram_mb():
    """Return total discrete GPU VRAM in MiB (NVIDIA or AMD sysfs), or 0 for CPU/iGPU."""
    if _GPU_VRAM_CACHE["mb"] is not None:
        return _GPU_VRAM_CACHE["mb"]
    import glob
    import shutil
    import subprocess
    best_mb = 0
    # 1. AMD / DRM discrete GPU sysfs (instant, zero subprocesses)
    for p in glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
        try:
            with open(p, encoding="utf-8") as fh:
                val = int(fh.read().strip()) // (1024 * 1024)
            if val > best_mb:
                best_mb = val
        except (OSError, ValueError):
            pass
    # 2. NVIDIA discrete GPU via nvidia-smi
    ok_probe = True
    if shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=1.5,
            )
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    tok = line.strip().split()[0] if line.strip() else ""
                    if tok.isdigit():
                        best_mb = max(best_mb, int(tok))
        except (OSError, subprocess.SubprocessError, TypeError, AttributeError, ValueError):
            ok_probe = False
    if ok_probe:
        _GPU_VRAM_CACHE["mb"] = best_mb
    return best_mb


def _stt_model_dirs():
    return (
        os.path.expanduser("~/.local/share/fogg/models"),
        os.path.expanduser("~/.local/share/voxtype/models"),
        "/usr/share/whisper.cpp",
        "/usr/share/voxtype/models",
    )


def _stt_hardware_tier(gpu=True, vram_mb=None):
    if not gpu:
        return "cpu"
    mb = detect_gpu_vram_mb() if vram_mb is None else int(vram_mb)
    if mb >= 6000:
        return "high_gpu"
    if mb >= 2000:
        return "mid_gpu"
    return "cpu"


def resolve_stt_model(raw_model, *, gpu=True, vram_mb=None, dirs=None):
    """Resolve `subtitles.model`: explicit path verbatim, or 'auto' picks the best
    installed Whisper model that fits this machine's GPU VRAM / CPU tier."""
    spec = str(raw_model or "").strip()
    if spec and spec.lower() != "auto":
        return os.path.expanduser(spec)
    search_dirs = tuple(dirs) if dirs is not None else _stt_model_dirs()
    tier = _stt_hardware_tier(gpu=gpu, vram_mb=vram_mb)
    for fname in _STT_MODEL_TIERS[tier]:
        for d in search_dirs:
            cand = os.path.join(d, fname)
            if os.path.isfile(cand):
                return cand
    # Fall back to any installed Whisper ggml model (excluding VAD models).
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for fname in sorted(os.listdir(d)):
                low = fname.lower()
                if low.startswith("ggml-") and low.endswith(".bin") and "vad" not in low:
                    cand = os.path.join(d, fname)
                    if os.path.isfile(cand):
                        return cand
        except OSError:
            pass
    return os.path.expanduser("~/.local/share/fogg/models/ggml-base.en.bin")


def resolve_vad_model(raw_vad, *, dirs=None):
    spec = str(raw_vad or "").strip()
    if spec and spec.lower() != "auto":
        return os.path.expanduser(spec)
    search_dirs = tuple(dirs) if dirs is not None else _stt_model_dirs()
    for d in search_dirs:
        cand = os.path.join(d, "ggml-silero-vad.bin")
        if os.path.isfile(cand):
            return cand
    return os.path.expanduser("~/.local/share/fogg/models/ggml-silero-vad.bin")


_STT_MODEL_SPECS = {
    "high_gpu": ("ggml-large-v3-turbo.bin", 1550),
    "mid_gpu": ("ggml-large-v3-turbo-q5_0.bin", 550),
    "cpu": ("ggml-base.en.bin", 141),
}


def recommended_stt_model(*, gpu=True, vram_mb=None):
    """Return (filename, approx_mb) for the best Whisper GGML model for this hardware."""
    tier = _stt_hardware_tier(gpu=gpu, vram_mb=vram_mb)
    return _STT_MODEL_SPECS[tier]


def _effective_stt_interval_ms(ss, vram_mb=None):
    """Pace live partial polling to match model size and GPU/CPU hardware when at the fast default."""
    base = max(50, int(ss.get("interval_ms", 75)))
    if base > 100:
        return base
    tier = _stt_hardware_tier(gpu=bool(ss.get("gpu", True)), vram_mb=vram_mb)
    if tier == "cpu":
        return max(base, 350)
    mname = os.path.basename(str(ss.get("model") or "")).lower()
    if "large" in mname or "medium" in mname:
        return max(base, 180)
    return base


def subtitles_settings(cfg):
    import urllib.parse
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    url = str(s.get("url") or "http://127.0.0.1:8179/inference").strip()
    parsed = urllib.parse.urlsplit(url) if url else None
    host = (parsed.hostname if parsed and parsed.hostname else None) or str(s.get("host") or "127.0.0.1")
    port = (parsed.port if parsed and parsed.port else None) or int(s.get("port", 8179))
    gpu = bool(s.get("gpu", True))
    cpu_threads = min(8, max(2, (os.cpu_count() or 4) // 2))
    default_threads = 0 if gpu else cpu_threads
    device = str(s.get("device") or "auto").strip()
    raw_model = str(s.get("model") or "auto").strip()
    return {
        "enabled": bool(s.get("enabled", True)),
        "url": url,
        "host": host,
        "port": port,
        "model": resolve_stt_model(raw_model, gpu=gpu),
        "model_spec": raw_model,
        "vad_model": resolve_vad_model(s.get("vad_model") or ""),
        "vad_threshold": float(s.get("vad_threshold", 0.35)),
        "hint": str(s.get("hint") if "hint" in s else "Fogg."),
        "gpu": gpu,
        "threads": int(s.get("threads", default_threads)),
        "device": device,
        "interval_ms": max(50, int(s.get("interval_ms", 75))),
        "min_audio_ms": max(120, int(s.get("min_audio_ms", 160))),
        "max_chars": max(60, int(s.get("max_chars", 280))),
        "timeout_s": float(s.get("timeout_s", 4.0)),
    }


def _tcp_open(host, port, timeout=0.08):
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _ensure_private_run_dir():
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    try:
        os.chmod(RUN, 0o700)
    except OSError:
        pass


def _stt_unix_socket_path():
    return os.path.join(RUN, "stt.sock")


def _stt_token_path():
    return os.path.join(RUN, "stt.token")


def _stt_meta_path():
    return os.path.join(RUN, "stt_server.json")


def stt_userspace_endpoint_url():
    return f"unix://{_stt_unix_socket_path()}"


def _read_stt_token(token_path=None):
    import stat
    path = token_path or _stt_token_path()
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
            return ""
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _write_stt_token(token, token_path=None):
    _ensure_private_run_dir()
    path = token_path or _stt_token_path()
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _unix_socket_private(sock_path):
    import stat
    try:
        st = os.lstat(sock_path)
        return bool(stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid() and (st.st_mode & 0o077) == 0)
    except OSError:
        return False


def _unix_http_request(sock_path, method, path, *, body=None, headers=None, timeout=4.0, token=""):
    import http.client
    import socket

    if not _unix_socket_private(sock_path):
        raise OSError(f"Insecure or missing STT socket: {sock_path}")

    class _UnixConn(http.client.HTTPConnection):
        def connect(self):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(self.timeout)
            s.connect(sock_path)
            self.sock = s

    req_headers = dict(headers or {})
    if token:
        req_headers["Authorization"] = f"Bearer {token}"
    conn = _UnixConn("localhost", timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _stt_unix_healthy(sock_path=None, *, timeout=0.35, token_path=None):
    import json
    sock = sock_path or _stt_unix_socket_path()
    tok = _read_stt_token(token_path)
    if not tok or not _unix_socket_private(sock):
        return False
    try:
        status, raw = _unix_http_request(sock, "GET", "/health", timeout=timeout, token=tok)
        if status != 200:
            return False
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return bool(isinstance(data, dict) and data.get("ready") is True and data.get("service") == "fogg-stt")
    except (OSError, ValueError):
        return False


def _stt_http_healthy(url, timeout=0.25):
    """Verify an HTTP STT URL serves a real whisper.cpp / Fogg /health response (never a blind TCP open)."""
    import json
    import urllib.parse
    import urllib.request
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or not p.port:
        return False
    health_url = f"{p.scheme}://{p.netloc}/health"
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as r:
            if getattr(r, "status", 200) != 200:
                return False
            data = json.loads(r.read(4096).decode("utf-8", errors="replace"))
            if not isinstance(data, dict) or data.get("status") != "ok":
                return False
            server_hdr = str(r.headers.get("Server") or "").lower()
            return ("whisper.cpp" in server_hdr) or (data.get("service") == "fogg-stt")
    except Exception:
        return False


def subtitles_endpoint(cfg):
    """Return the URL for the warmest verified local STT server, or None."""
    import urllib.parse
    if _stt_unix_healthy():
        return stt_userspace_endpoint_url()
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    sub_url = str(s.get("url") or "http://127.0.0.1:8179/inference").strip()
    candidates = []
    if sub_url:
        candidates.append(sub_url)
    wake_port = read("whisper_port")
    if wake_port.isdigit():
        candidates.append(f"http://127.0.0.1:{wake_port}/inference")
    for url in candidates:
        p = urllib.parse.urlsplit(url)
        if p.scheme in ("http", "https") and p.hostname and p.port:
            if _stt_http_healthy(url):
                return url
    return None


def whisper_infer_url(url, pcm, hint="", timeout=4.0, pad_s=0.15):
    """POST 16 kHz mono s16le PCM to a verified whisper.cpp or private authenticated Unix STT endpoint."""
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
    headers = {"Content-Type": f"multipart/form-data; boundary={mark}"}
    if str(url or "").startswith("unix://"):
        sock_path = str(url)[len("unix://"):]
        tok = _read_stt_token()
        if not tok:
            raise Problem("Missing local STT authentication token")
        status, raw = _unix_http_request(
            sock_path, "POST", "/inference", body=body, headers=headers, timeout=timeout, token=tok,
        )
        if status != 200:
            raise Problem(f"Local STT inference failed (HTTP {status})")
        text = (json.loads(raw.decode("utf-8", errors="replace")).get("text") or "")
    else:
        req = urllib.request.Request(url, data=body, headers=headers)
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


def partial_overlay_msg(text, max_chars=280, *, mode=None):
    """Build a 'partial' overlay message with display-trimmed text and full_text when truncated."""
    full = " ".join((text or "").split())
    shown = subtitles_display_text(full, max_chars)
    msg = {"state": "partial", "text": shown}
    if full and full != shown:
        msg["full_text"] = full
    if mode == "dictate":
        msg["mode"] = "dictate"
    return msg


def _pcm_rms(chunk):
    """Normalized 0..1 RMS level of 16-bit signed mono PCM bytes."""
    import array
    import math
    n = len(chunk) // 2
    if n <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(chunk[:n * 2])
    acc = sum(x * x for x in samples)
    return math.sqrt(acc / n) / 32768.0


class LiveSubtitles:
    """Streams live partial transcripts while push-to-talk is active and optionally
    finalizes the transcript directly on the warm local STT server on key release."""

    def __init__(self, cfg, session, emit_partials=True, defer_emit=False, *,
                 mode="fogg", emit_levels=False, hint_override=None, max_seconds=58):
        import threading
        self.cfg, self.session, self.ss = cfg, session, subtitles_settings(cfg)
        self.emit_partials = bool(emit_partials)
        self.mode = str(mode or "fogg")
        self.emit_levels = bool(emit_levels)
        self.hint_override = hint_override
        self.max_seconds = max(30, int(max_seconds or 58))
        self.last_text = ""
        self.final_ok = False
        self._stop, self._lock = threading.Event(), threading.Lock()
        self._emit_gate = threading.Event()
        if not defer_emit:
            self._emit_gate.set()
        self._pcm = bytearray()
        self._total_bytes = self._last_inferred_total = self._last_ok_total = 0
        self._proc = self._reader = self._worker = self._endpoint = None
        self._device = ""
        self._use_norm = False

    def enable_partials(self):
        """Allow partial subtitle updates to be sent to the overlay."""
        self._emit_gate.set()

    def alive(self):
        """True while the underlying parec capture process is still running."""
        proc = self._proc
        return bool(proc is not None and proc.poll() is None)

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
        self._use_norm = dev == AEC_SOURCE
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

    def _effective_hint(self):
        if self.hint_override is not None:
            return str(self.hint_override)
        return build_stt_hint(self.cfg, self.ss["hint"])

    def _read_loop(self):
        size = 320 * 2
        max_bytes = self.max_seconds * RATE * 2
        keep_bytes = max(RATE * 2 * 10, max_bytes - 2 * RATE * 2)
        stdout = self._proc.stdout if self._proc else None
        level_spark = Spark() if self.emit_levels else None
        level_buf = bytearray()
        level_chunk = 640 * 2  # ~40 ms at 16 kHz (~25 Hz level updates)
        try:
            while stdout is not None and not self._stop.is_set():
                data = stdout.read(size)
                if not data:
                    break
                with self._lock:
                    self._pcm.extend(data)
                    self._total_bytes += len(data)
                    if len(self._pcm) > max_bytes:
                        del self._pcm[:len(self._pcm) - keep_bytes]
                if level_spark is not None and self._emit_gate.is_set():
                    level_buf.extend(data)
                    if len(level_buf) >= level_chunk:
                        rms = _pcm_rms(level_buf)
                        level_buf.clear()
                        level_spark.send({"state": "level", "rms": round(rms, 5)})
        finally:
            if level_spark is not None:
                level_spark.close()

    def _infer_loop(self):
        url = self._endpoint
        interval_s = _effective_stt_interval_ms(self.ss) / 1000.0
        min_bytes = int(RATE * 2 * (self.ss["min_audio_ms"] / 1000.0))
        preview_cap = 30 * RATE * 2  # keep live preview snappy on long dictations; finalize() uses full audio
        max_chars, hint, timeout_s = self.ss["max_chars"], self._effective_hint(), self.ss["timeout_s"]
        spark = Spark() if self.emit_partials else None
        last_sent, last_total = "", 0
        try:
            while not self._stop.is_set() and read("recording") == self.session:
                t0, snap, snap_total = time.monotonic(), None, 0
                with self._lock:
                    if len(self._pcm) >= min_bytes and self._total_bytes > last_total:
                        raw = self._pcm[-preview_cap:] if len(self._pcm) > preview_cap else self._pcm
                        snap, snap_total = bytes(raw), self._total_bytes
                        last_total = snap_total
                if snap is not None:
                    infer_ok = False
                    try:
                        pcm_in = normalize_pcm(snap) if self._use_norm else snap
                        text = apply_vocabulary(self.cfg, whisper_infer_url(url, pcm_in, hint=hint, timeout=timeout_s))
                        infer_ok = True
                    except Exception:
                        text = ""
                    if self._stop.is_set() or read("recording") != self.session:
                        break
                    if infer_ok:
                        self._last_ok_total = snap_total
                    if text:
                        self.last_text, self._last_inferred_total = text, snap_total
                if spark is not None and self._emit_gate.is_set() and self.last_text:
                    msg = partial_overlay_msg(self.last_text, max_chars, mode=self.mode)
                    sent_key = (msg["text"], msg.get("full_text", ""))
                    if sent_key != last_sent:
                        last_sent = sent_key
                        spark.send(msg)
                wait_s = 0.02 if (self.last_text and not self._emit_gate.is_set()) else max(0.02, interval_s - (time.monotonic() - t0))
                self._stop.wait(wait_s)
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
        self.final_ok = False
        self.stop()
        if not self._endpoint:
            return ""
        url = self._endpoint
        min_bytes = int(RATE * 2 * (self.ss["min_audio_ms"] / 1000.0))
        preview_cap = 30 * RATE * 2
        with self._lock:
            snap, total = bytes(self._pcm), self._total_bytes
        if len(snap) < min_bytes:
            return self.last_text
        # Reuse the freshest live partial only when it already covered the entire buffer.
        if (len(snap) <= preview_cap and self.last_text
                and (total - self._last_inferred_total) <= int(RATE * 2 * 0.08)):
            self.final_ok = True
            return apply_vocabulary(self.cfg, self.last_text)
        if (len(snap) <= preview_cap and not self.last_text
                and self._last_ok_total > 0 and (total - self._last_ok_total) <= int(RATE * 2 * 0.08)):
            self.final_ok = True
            return ""
        final_timeout = max(float(self.ss["timeout_s"]), min(45.0, 4.0 + len(snap) / (RATE * 2) * 0.6))
        try:
            pcm_in = normalize_pcm(snap) if self._use_norm else snap
            text = apply_vocabulary(self.cfg, whisper_infer_url(url, pcm_in, hint=self._effective_hint(), timeout=final_timeout))
            self.final_ok = True
            if text:
                self.last_text, self._last_inferred_total = text, total
                return text
        except Exception:
            pass
        return apply_vocabulary(self.cfg, self.last_text) if self.last_text else ""


def _stt_unit_path():
    return _unit_path(STT_UNIT)


STT_UV_PACKAGES = (
    "faster-whisper==1.2.1",
    "numpy==2.2.6",
)
STT_DEFAULT_USERSPACE_MODEL = "base.en"
STT_AUTO_RETRY_COOLDOWN_S = 300


def stt_userspace_venv_dir():
    return os.path.expanduser("~/.local/share/fogg/stt-venv")


def stt_userspace_python():
    return os.path.join(stt_userspace_venv_dir(), "bin", "python")


def stt_userspace_server_script():
    return os.path.join(HERE, "voice", "stt_server.py")


def stt_userspace_ready_marker():
    return os.path.join(stt_userspace_venv_dir(), ".fogg-stt-ready.json")


def stt_userspace_installed():
    if not (os.path.isfile(stt_userspace_server_script()) and os.path.isfile(stt_userspace_python())):
        return False
    marker = _read_json(stt_userspace_ready_marker(), default={})
    return isinstance(marker, dict) and marker.get("packages") == list(STT_UV_PACKAGES)


def _stt_install_progress_path():
    return os.path.join(RUN, "stt_install.json")


def _write_stt_install_progress(active, percent, *, stage="", label="", detail="", error="", pid=None):
    data = {
        "active": bool(active),
        "percent": max(0, min(100, int(round(percent)))),
        "stage": str(stage or ""),
        "label": str(label or "")[:80],
        "detail": str(detail or "")[:80],
        "error": str(error or "")[:160],
        "pid": int(pid) if pid else os.getpid(),
        "updated_at": int(time.time()),
    }
    try:
        _write_json_atomic(_stt_install_progress_path(), data)
    except OSError:
        pass


def read_stt_install_progress():
    """Return current user-space STT auto-provision progress (clears stale active flags)."""
    data = _read_json(_stt_install_progress_path(), default={})
    if not isinstance(data, dict) or not data:
        return {"active": False, "percent": 0, "stage": "", "label": "", "detail": "", "error": "", "updated_at": 0}
    pid = data.get("pid")
    alive = isinstance(pid, int) and pid > 1 and _pid_alive(pid)
    updated_at = int(data.get("updated_at") or 0)
    if data.get("active") and alive:
        return {
            "active": True,
            "percent": max(0, min(100, int(data.get("percent") or 0))),
            "stage": str(data.get("stage") or "").strip(),
            "label": str(data.get("label") or "Preparing local speech recognition…").strip(),
            "detail": str(data.get("detail") or "").strip(),
            "error": str(data.get("error") or "").strip(),
            "updated_at": updated_at,
        }
    if data.get("active") and not alive:
        err = str(data.get("error") or "")
        _write_stt_install_progress(False, 0, stage="error" if err else "", label="", detail="", error=err)
        return {"active": False, "percent": 0, "stage": "error" if err else "", "label": "", "detail": "", "error": err, "updated_at": updated_at}
    stage = str(data.get("stage") or "").strip()
    pct = max(0, min(100, int(data.get("percent") or 0))) if stage == "ready" else 0
    return {
        "active": False,
        "percent": pct,
        "stage": stage,
        "label": str(data.get("label") or "").strip(),
        "detail": str(data.get("detail") or "").strip(),
        "error": str(data.get("error") or "").strip(),
        "updated_at": updated_at,
    }


def _proc_starttime(pid):
    """Return kernel boot starttime (field 22 of /proc/<pid>/stat) to defeat PID reuse, or ''."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        rp = raw.rfind(")")
        if rp < 0:
            return ""
        fields = raw[rp + 2:].split()
        # After '(comm) ', field 3 (state) is index 0 -> field 22 (starttime) is index 19.
        return fields[19] if len(fields) > 19 else ""
    except (OSError, ValueError):
        return ""


def _proc_matches_stt_identity(meta):
    """Verify `/proc/<pid>` matches the exact UID, boot starttime, script, and socket of our STT server."""
    if not isinstance(meta, dict):
        return False
    try:
        pid = int(meta.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    expected_start = str(meta.get("starttime") or "").strip()
    expected_script = str(meta.get("script") or "").strip()
    expected_sock = str(meta.get("socket") or "").strip()
    if pid <= 1 or not expected_start or not expected_script or not expected_sock:
        return False
    proc_dir = f"/proc/{pid}"
    try:
        if os.stat(proc_dir).st_uid != os.getuid():
            return False
        if _proc_starttime(pid) != expected_start:
            return False
        with open(f"{proc_dir}/cmdline", "rb") as fh:
            argv = [part.decode("utf-8", errors="replace") for part in fh.read().split(b"\x00") if part]
    except OSError:
        return False
    if expected_script not in argv:
        return False
    try:
        idx = argv.index("--socket")
    except ValueError:
        return False
    return idx + 1 < len(argv) and argv[idx + 1] == expected_sock


def _read_stt_meta():
    import stat
    path = _stt_meta_path()
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
            return {}
    except OSError:
        return {}
    data = _read_json(path, default={})
    return data if isinstance(data, dict) else {}


def stt_userspace_running():
    meta = _read_stt_meta()
    return bool(_proc_matches_stt_identity(meta) or _stt_unix_healthy())


def stop_userspace_stt():
    """Stop our authenticated user-space STT server cleanly (authenticated /shutdown, then verified identity)."""
    import signal
    sock_path = _stt_unix_socket_path()
    tok = _read_stt_token()
    meta = _read_stt_meta()
    stopped = False

    if tok and _unix_socket_private(sock_path):
        try:
            status, _ = _unix_http_request(sock_path, "POST", "/shutdown", timeout=1.5, token=tok)
            if status == 200:
                stopped = True
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and (_proc_matches_stt_identity(meta) or _unix_socket_private(sock_path)):
                    time.sleep(0.05)
        except OSError:
            pass

    if _proc_matches_stt_identity(meta):
        pid = int(meta["pid"])
        try:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and _proc_matches_stt_identity(meta):
                time.sleep(0.05)
            if _proc_matches_stt_identity(meta):
                os.kill(pid, signal.SIGKILL)
            stopped = True
        except OSError:
            pass

    for path in (_stt_meta_path(), _stt_unix_socket_path(), _stt_token_path(), os.path.join(RUN, "stt_server.pid")):
        try:
            if os.path.lexists(path):
                os.unlink(path)
        except OSError:
            pass
    return stopped


def _run_userspace_stt_step(argv, err_prefix, *, stage, label, pct_start, pct_end):
    import subprocess
    _write_stt_install_progress(True, pct_start, stage=stage, label=label)
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
    except OSError as exc:
        raise Problem(f"{err_prefix}: {exc}") from exc
    tail = []
    span = max(1, pct_end - pct_start)
    last_pct = pct_start
    assert proc.stdout is not None
    for line in proc.stdout:
        clean = line.strip()
        if clean:
            tail.append(clean)
            if len(tail) > 12:
                del tail[:-12]
        frac, detail = _parse_install_progress_line(line)
        if frac is not None:
            pct = max(last_pct, min(pct_end, int(round(pct_start + span * frac))))
            if pct != last_pct or detail:
                last_pct = pct
                _write_stt_install_progress(True, pct, stage=stage, label=label, detail=detail)
    rc = proc.wait()
    if rc != 0:
        msg = tail[-1][:160] if tail else f"exit {rc}"
        raise Problem(f"{err_prefix}: {msg}")
    _write_stt_install_progress(True, pct_end, stage=stage, label=label)


def install_userspace_stt():
    """Provision pinned local faster-whisper runtime in ~/.local/share/fogg/stt-venv (zero sudo).

    Records readiness ONLY after `faster_whisper` and `numpy` actually import cleanly.
    """
    import shutil
    venv_dir = stt_userspace_venv_dir()
    py_path = stt_userspace_python()
    server_script = stt_userspace_server_script()
    marker_path = stt_userspace_ready_marker()
    if not os.path.isfile(server_script):
        raise Problem(f"Missing user-space STT server script: {server_script}")

    try:
        if os.path.lexists(marker_path):
            os.unlink(marker_path)
    except OSError:
        pass

    uv_bin = _find_uv_bin()
    os.makedirs(os.path.dirname(venv_dir), exist_ok=True)
    if not os.path.isfile(py_path):
        if uv_bin:
            _run_userspace_stt_step(
                [uv_bin, "venv", "--python", "3.12", venv_dir],
                "Could not create local STT runtime",
                stage="venv", label="Preparing local Whisper runtime…",
                pct_start=6, pct_end=22,
            )
        else:
            py_exe = next((shutil.which(c) for c in ("python3.12", "python3.11", "python3.13", "python3") if shutil.which(c)), sys.executable)
            _run_userspace_stt_step(
                [py_exe, "-m", "venv", venv_dir],
                "Could not create local STT runtime",
                stage="venv", label="Preparing local Whisper runtime…",
                pct_start=6, pct_end=22,
            )

    if not os.path.isfile(py_path):
        raise Problem(f"STT runtime python missing after venv creation: {py_path}")

    if uv_bin:
        cmd = [uv_bin, "pip", "install", "--python", py_path, *STT_UV_PACKAGES]
    else:
        cmd = [py_path, "-m", "pip", "install", *STT_UV_PACKAGES]
    _run_userspace_stt_step(
        cmd,
        "Could not install faster-whisper",
        stage="packages", label="Installing local Whisper…",
        pct_start=24, pct_end=68,
    )
    _run_userspace_stt_step(
        [py_path, "-c", "import faster_whisper, numpy"],
        "Local Whisper dependencies failed to load",
        stage="verify", label="Verifying local Whisper runtime…",
        pct_start=68, pct_end=74,
    )
    _write_json_atomic(
        marker_path,
        {"packages": list(STT_UV_PACKAGES), "verified_at": int(time.time())},
        mode=0o600,
    )
    return py_path


def _userspace_stt_model_name(cfg):
    ss = subtitles_settings(cfg)
    spec = str(ss.get("model_spec") or "").strip().lower()
    if spec in ("", "auto"):
        return STT_DEFAULT_USERSPACE_MODEL
    # Map common ggml filenames (e.g. ggml-small.en.bin) to faster-whisper model names.
    base = os.path.basename(spec)
    if base.startswith("ggml-"):
        base = base[5:]
    for suffix in (".bin", "-q5_1", "-q5_0", "-q8_0"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
    if base in ("tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en", "large-v3", "large-v3-turbo", "turbo"):
        return base
    return STT_DEFAULT_USERSPACE_MODEL


def start_userspace_stt(cfg, *, wait_s=90.0):
    """Launch `voice/stt_server.py` on a private authenticated Unix socket and wait for verified health."""
    import secrets
    import subprocess
    ep = subtitles_endpoint(cfg)
    if ep:
        return ep
    if not stt_userspace_installed():
        raise Problem("User-space STT runtime is not installed")
    py_path = stt_userspace_python()
    server_script = os.path.realpath(stt_userspace_server_script())

    ss = subtitles_settings(cfg)
    model_name = _userspace_stt_model_name(cfg)
    cache_dir = os.path.expanduser("~/.local/share/fogg/models/faster-whisper")
    threads = ss["threads"] if ss["threads"] > 0 else min(6, max(2, (os.cpu_count() or 4) // 2))
    _ensure_private_run_dir()
    sock_path = _stt_unix_socket_path()
    log_path = os.path.join(RUN, "stt_server.log")

    # Avoid spawning a duplicate child if our verified STT process is already warming up.
    meta = _read_stt_meta()
    proc = None
    if not _proc_matches_stt_identity(meta):
        token_path = _write_stt_token(secrets.token_urlsafe(32))
        argv = [
            py_path, server_script,
            "--socket", sock_path,
            "--token-file", token_path,
            "--model", model_name,
            "--device", "cpu",
            "--compute-type", "int8",
            "--threads", str(threads),
            "--cache-dir", cache_dir,
        ]
        try:
            log_fh = open(log_path, "ab")
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                start_new_session=True,
                close_fds=True,
            )
            log_fh.close()
        except OSError as exc:
            raise Problem(f"Could not start local STT server: {exc}") from exc
        _write_json_atomic(
            _stt_meta_path(),
            {
                "pid": proc.pid,
                "starttime": _proc_starttime(proc.pid),
                "uid": os.getuid(),
                "script": server_script,
                "socket": sock_path,
            },
            mode=0o600,
        )

    deadline = time.monotonic() + max(5.0, float(wait_s))
    while time.monotonic() < deadline:
        if _stt_unix_healthy(sock_path):
            return stt_userspace_endpoint_url()
        if proc is not None and proc.poll() is not None:
            detail = ""
            try:
                with open(log_path, encoding="utf-8", errors="replace") as lf:
                    lines = [ln.strip() for ln in lf.readlines() if ln.strip()]
                if lines:
                    detail = lines[-1][:160]
            except OSError:
                pass
            if "ModuleNotFoundError" in detail or "ImportError" in detail:
                try:
                    if os.path.lexists(stt_userspace_ready_marker()):
                        os.unlink(stt_userspace_ready_marker())
                except OSError:
                    pass
            raise Problem(f"Local STT server exited ({detail})" if detail else "Local STT server exited unexpectedly")
        time.sleep(0.2)
    raise Problem("Local STT server timed out starting up")


def ensure_stt_ready(cfg):
    """Ensure a local STT endpoint is reachable — zero sudo, pure user-space auto-provisioning."""
    import shutil
    ep = subtitles_endpoint(cfg)
    if ep:
        _write_stt_install_progress(False, 100, stage="ready", label="Local Whisper ready")
        return ep
    if voxtype_state():
        return None
    with locked("stt_ensure", wait=False) as lk:
        if not lk.held:
            return subtitles_endpoint(cfg)
        ep = subtitles_endpoint(cfg)
        if ep:
            return ep
        try:
            # Prefer an already-installed native whisper-server + model if the user set it up.
            ss = subtitles_settings(cfg)
            if shutil.which("whisper-server") and os.path.exists(ss["model"]) and os.path.isfile(_stt_unit_path()):
                _write_stt_install_progress(True, 60, stage="start", label="Starting whisper-server…")
                cmd_subtitles(cfg, ["start"])
                ep = subtitles_endpoint(cfg)
                if ep:
                    _write_stt_install_progress(False, 100, stage="ready", label="Local Whisper ready")
                    return ep
            if not stt_userspace_installed():
                _write_stt_install_progress(True, 4, stage="starting", label="Preparing local Whisper…")
                install_userspace_stt()
            _write_stt_install_progress(True, 78, stage="model", label="Loading local Whisper model…")
            ep = start_userspace_stt(cfg, wait_s=120.0)
            _write_stt_install_progress(False, 100, stage="ready", label="Local Whisper ready")
            return ep
        except Problem as exc:
            _write_stt_install_progress(False, 0, stage="error", label="Local STT setup failed", error=str(exc))
            raise
        except Exception as exc:
            _write_stt_install_progress(False, 0, stage="error", label="Local STT setup failed", error=str(exc))
            raise Problem(f"Local STT setup failed: {exc}") from exc


def ensure_stt_ready_background(cfg, *, allow_dev=False, force=False):
    """Non-blocking background trigger for zero-setup user-space STT provisioning."""
    import subprocess
    if IS_DEV_SANDBOX and not allow_dev:
        return False
    if subtitles_endpoint(cfg) or voxtype_state():
        return False
    prog = read_stt_install_progress()
    if prog.get("active"):
        return False
    if not force and prog.get("error") and (time.time() - int(prog.get("updated_at") or 0)) < STT_AUTO_RETRY_COOLDOWN_S:
        return False
    fogg_bin = os.path.join(HERE, "fogg")
    if not os.path.isfile(fogg_bin):
        return False
    os.makedirs(RUN, exist_ok=True)
    log_path = os.path.join(RUN, "stt_install.log")
    try:
        log_fh = open(log_path, "ab")
        proc = subprocess.Popen(
            [fogg_bin, "subtitles", "ensure"],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            start_new_session=True,
            close_fds=True,
        )
        log_fh.close()
        _write_stt_install_progress(True, 3, stage="starting", label="Preparing local Whisper…", pid=proc.pid)
        return True
    except OSError:
        return False


def _stt_server_argv(cfg):
    import shlex
    import shutil
    ss = subtitles_settings(cfg)
    bin_path = shutil.which("whisper-server")
    if not bin_path:
        raise Problem("whisper-server is not installed")
    if not os.path.exists(ss["model"]):
        raise Problem(f"No speech model at {ss['model']}")
    is_auto_model = ss.get("model_spec", "").lower() in ("", "auto")
    use_gpu = ss["gpu"]
    threads = ss["threads"]
    if use_gpu and is_auto_model and detect_gpu_vram_mb() == 0:
        use_gpu = False
        if threads <= 0:
            threads = min(8, max(2, (os.cpu_count() or 4) // 2))
    argv = _whisper_server_argv(
        bin_path, ss["host"], ss["port"], ss["model"],
        use_gpu, threads, ss["vad_model"], ss["vad_threshold"],
    )
    return argv, shlex.join(argv)


def _stt_hw_summary(ss):
    vram = detect_gpu_vram_mb()
    is_auto = ss.get("model_spec", "").lower() in ("", "auto")
    use_gpu = ss["gpu"] and not (is_auto and vram == 0)
    if use_gpu:
        hw = f"GPU {round(vram / 1024)} GB" if vram >= 1024 else "GPU"
    else:
        threads = ss["threads"] or min(8, max(2, (os.cpu_count() or 4) // 2))
        hw = f"CPU ({threads} threads)"
    tag = "auto · " if is_auto else ""
    return f"{os.path.basename(ss['model'])}, {tag}{hw}"


def install_stt(cfg, *, model_name="", start=True):
    """Install whisper-cpp (if missing), download a hardware-matched Whisper model, and start fogg-stt."""
    import shutil
    ss = subtitles_settings(cfg)
    if not shutil.which("whisper-server"):
        print("Installing whisper-cpp…", flush=True)
        _install_arch_package("whisper-cpp", title="Install whisper-cpp")
        if not shutil.which("whisper-server"):
            raise Problem("whisper-server is still not found after installing whisper-cpp")

    models_dir = os.path.expanduser("~/.local/share/fogg/models")
    os.makedirs(models_dir, exist_ok=True)
    need_model = bool(model_name) or (not os.path.exists(ss["model"]))
    if need_model:
        fname = str(model_name or "").strip()
        if not fname:
            fname, _ = recommended_stt_model(gpu=ss["gpu"])
        dest = os.path.join(models_dir, fname) if os.sep not in fname else os.path.expanduser(fname)
        if not os.path.isfile(dest):
            url = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{os.path.basename(dest)}"
            _download_file(url, dest, label=os.path.basename(dest))

    # Best-effort Silero VAD download (~880 KiB) for cleaner silence filtering.
    vad_path = resolve_vad_model(cfg.get("subtitles", {}).get("vad_model") or "")
    if not os.path.isfile(vad_path):
        vad_dest = os.path.join(models_dir, "ggml-silero-vad.bin")
        try:
            _download_file(
                "https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-vad.bin",
                vad_dest,
                label="ggml-silero-vad.bin",
            )
        except Problem:
            pass

    if start:
        return cmd_subtitles(cfg, ["start"])
    return 0


def cmd_subtitles(cfg, argv):
    """fogg subtitles on | off | ensure | install | start | stop | restart | status"""
    import shutil
    what = argv[0] if argv else "status"
    if what in ("on", "off"):
        set_subtitles(what == "on")
        print(f"Live subtitles: {what}")
    elif what == "ensure":
        ep = ensure_stt_ready(cfg)
        if ep:
            print(f"Local STT ready: {ep}")
        else:
            print("Local STT ready")
        return 0
    elif what == "install":
        model_arg = argv[1].strip() if len(argv) > 1 and not argv[1].startswith("-") else ""
        return install_stt(cfg, model_name=model_arg, start="--no-start" not in argv)
    elif what in ("start", "restart"):
        ss = subtitles_settings(cfg)
        use_native = bool(shutil.which("whisper-server") and os.path.exists(ss["model"]))
        if not use_native and stt_userspace_installed():
            if what == "restart":
                stop_userspace_stt()
            ep = start_userspace_stt(cfg, wait_s=90.0)
            print(f"Live subtitles server ready: {ep} (user-space faster-whisper)")
            return 0
        _, exec_cmd = _stt_server_argv(cfg)
        stop_userspace_stt()
        _install_and_start_unit(
            STT_UNIT, _stt_unit_path(), "Fogg subtitles: local streaming whisper-server",
            exec_cmd, restart=(what == "restart"), err_label="subtitles server",
        )
        print("Starting subtitles server…", flush=True)
        started_t = time.monotonic()
        deadline = started_t + 20
        while time.monotonic() < deadline:
            if _tcp_open(ss["host"], ss["port"]):
                print(f"Live subtitles server ready: {ss['url']} ({_stt_hw_summary(ss)})")
                return 0
            st = _svc_state(STT_UNIT)
            if st == "failed" or (st == "inactive" and (time.monotonic() - started_t) > 1.5):
                err = _unit_last_error(STT_UNIT)
                raise Problem(f"Subtitles server failed: {err}" if err else f"Subtitles server failed (check: journalctl --user -u {STT_UNIT})")
            time.sleep(0.15)
        raise Problem(f"Subtitles server did not come up (check: journalctl --user -u {STT_UNIT})")
    elif what == "stop":
        _systemctl("disable", "--now", STT_UNIT)
        stop_userspace_stt()
        print("Live subtitles server stopped.")
    elif what == "status":
        ss, ep = subtitles_settings(cfg), subtitles_endpoint(cfg)
        active = _svc_state(STT_UNIT)
        if not active and stt_userspace_running():
            active = "active (user-space)"
        extra = f" · ready ({ep})" if ep else f" · server {active or 'stopped'}"
        print(f'Live subtitles: {"on" if subtitles_enabled(cfg) else "off"} ({_stt_hw_summary(ss)}){extra}')
    else:
        print("Usage: fogg subtitles on|off|ensure|install|start|stop|restart|status", file=sys.stderr)
        return 1
    return 0


