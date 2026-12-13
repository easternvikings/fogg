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
        return "Default music player: Auto. Route music play requests to `harness`; use `music_player` (not `learn`) to check/change this default."
    return f"Default music player: {label}. Route unnamed music play requests to `harness` using {label} (honor explicit player requests); use `music_player` (not `learn`) to change this default."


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


def aec_device(config_home=None):
    """Return PipeWire's echo-cancelled source when present, else @DEFAULT_SOURCE@.

    Fast-skips spawning `pactl` when Fogg's PipeWire AEC drop-in isn't installed.
    """
    import subprocess
    cfg_root = os.path.expanduser(config_home or os.environ.get("XDG_CONFIG_HOME") or "~/.config")
    aec_conf = os.path.join(cfg_root, "pipewire", "pipewire.conf.d", AEC_CONF_NAME)
    if not os.path.isfile(aec_conf):
        return "@DEFAULT_SOURCE@"
    try:
        out = subprocess.run(["pactl", "list", "sources", "short"],
                             capture_output=True, text=True, timeout=2).stdout
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1] == AEC_SOURCE:
                return AEC_SOURCE
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "@DEFAULT_SOURCE@"


def normalize_pcm(pcm, target=0.35, max_gain=32.0, min_peak=0.0002):
    """Boost quiet 16-bit mono PCM (e.g. WebRTC AEC attenuated mic) so Whisper,
    Transducer, and Silero VAD hear soft speech reliably instead of dropping it."""
    import array
    if not pcm:
        return pcm
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return pcm
    a = array.array("h")
    a.frombytes(pcm[:usable])
    peak = max(abs(min(a)), abs(max(a)))
    peak_norm = peak / 32768.0
    target = min(float(target), 0.95)
    if peak_norm < min_peak or peak_norm >= target:
        return pcm
    gain = min(float(max_gain), target / peak_norm)
    if gain <= 1.05:
        return pcm
    scaled = array.array("h", (max(-32768, min(32767, int(x * gain))) for x in a))
    return scaled.tobytes()


if "Spark" not in globals():
    class Spark:
        """A thread-safe line to the overlay that stays open, for the many small
        messages that make the spark move with a voice."""

        def __init__(self):
            import threading
            self.sock = None
            self._lock = threading.Lock()

        def send(self, msg):
            import json
            import socket
            raw = (json.dumps(msg) + "\n").encode()
            with self._lock:
                for _ in (1, 2):
                    try:
                        if self.sock is None:
                            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                            self.sock.settimeout(0.3)
                            self.sock.connect(SOCK)
                        self.sock.sendall(raw)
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
                if self.sock is None:
                    return
                try:
                    self.sock.sendall(b'{"state": "ping", "close": true}\n')
                    self.sock.recv(1)
                except OSError:
                    pass
                finally:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                    self.sock = None


if "active_orb_tour_stt_terms" not in globals():
    def active_orb_tour_stt_terms():
        """Lightweight hot-path fallback when `harness_cli.py` is not loaded."""
        if not os.path.exists(os.path.join(RUN, "setup_wizard.json")):
            return []
        ensure = globals().get("_fogg_ensure_all_parts")
        if callable(ensure):
            ensure()
            fn = globals().get("active_orb_tour_stt_terms")
            if callable(fn) and fn is not active_orb_tour_stt_terms:
                return fn()
        return []


def best_mic_device(cfg=None):
    """Return PipeWire's echo-cancelled mic source when present, else @DEFAULT_SOURCE@."""
    return aec_device()


def mic_health():
    """Quick, non-blocking check for microphone availability & mute state.

    Returns dict `{state: 'ok'|'muted'|'missing', detail: str}`.
    Never raises and gracefully defaults to `'ok'` when audio CLI tools are absent.
    """
    import subprocess
    try:
        r = subprocess.run(
            ["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
            capture_output=True, text=True, timeout=1.5,
        )
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        if "MUTED" in out:
            return {"state": "muted", "detail": "Mic is muted — unmute to talk"}
        if r.returncode == 0 and out:
            return {"state": "ok", "detail": ""}
        low = f"{out} {err}".lower()
        if r.returncode != 0 or "not found" in low or "no default" in low:
            # Verify via pactl whether any real (non-monitor) input source exists.
            try:
                ps = subprocess.run(
                    ["pactl", "list", "sources", "short"],
                    capture_output=True, text=True, timeout=1.5,
                )
                if ps.returncode == 0:
                    real_inputs = [
                        ln for ln in (ps.stdout or "").splitlines()
                        if ln.strip() and ".monitor" not in ln.split("\t")[1:2][0]
                    ]
                    if not real_inputs:
                        return {"state": "missing", "detail": "No microphone found — check audio input"}
            except (OSError, subprocess.SubprocessError):
                return {"state": "missing", "detail": "No microphone found — check audio input"}
    except FileNotFoundError:
        try:
            ps = subprocess.run(
                ["pactl", "get-source-mute", "@DEFAULT_SOURCE@"],
                capture_output=True, text=True, timeout=1.5,
            )
            if ps.returncode == 0 and "yes" in (ps.stdout or "").lower():
                return {"state": "muted", "detail": "Mic is muted — unmute to talk"}
        except (OSError, subprocess.SubprocessError):
            pass
    except (OSError, subprocess.SubprocessError):
        pass
    return {"state": "ok", "detail": ""}


def _is_stt_warmup_message(msg):
    low = str(msg or "").lower()
    return any(tok in low for tok in (
        "preparing local whisper",
        "starting local whisper",
        "loading local whisper",
        "installing local whisper",
        "verifying local whisper",
        "preparing local speech",
        "starting local speech",
        "loading local speech",
        "preparing streaming transducer",
        "installing sherpa-onnx",
    ))


def aec_status(config_home=None):
    """Inspect PipeWire AEC stereo / multi-channel reference linkage."""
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

    unique_monitors = list(dict.fromkeys(linked_monitors))
    has_fl = any(m.endswith(":monitor_FL") for m in unique_monitors)
    has_fr = any(m.endswith(":monitor_FR") for m in unique_monitors)
    # Accept standard FL/FR stereo as well as multi-channel/AUX speaker layouts
    # (e.g. Apple Silicon 6ch AUX0..AUX5, USB audio interfaces, quad/surround).
    stereo_ref = (has_fl and has_fr) or (len(unique_monitors) >= 2)
    return {
        "aec_active": aec_active,
        "stereo_ref": stereo_ref,
        "monitor_channels": len(unique_monitors),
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
    if ids[0] == "fogg" or ids[1] == "fogg" or any(_audio_ignored(v, ignore) for v in ids):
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
            rec_alive = bool(rec and (worker_alive(rec) or _dictation_worker_alive(rec)))
            if (not rec and age > 3.0) or (rec and not rec_alive and age > 10.0) or age > 600.0:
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
        now = time.time()
        prev_holders = set(state["holders"].keys())
        was_held = bool(prev_holders)
        paused_at = float(state.get("paused_at") or 0)
        paused_age = now - paused_at
        recent = paused_at > 0 and paused_age < 1.0
        turn_handoff = (
            holder == "fogg-turn"
            and paused_at > 0
            and paused_age < 30.0
            and bool(prev_holders & {"fogg-key", "fogg-wake"})
        )
        state["holders"][holder] = {"pid": int(pid), "at": now}
        if not ((was_held and recent) or turn_handoff):
            had_audible = other_audio_playing(cfg)
            mpris = _mpris_pause_playing(settings["ignore"])
            for bus in mpris:
                if bus not in state["mpris"]:
                    state["mpris"].append(bus)
            if had_audible:
                state["audible"] = True
            state["paused_at"] = time.time()
        _audio_save(state)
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
    if app_id == "fogg" or app_name == "fogg":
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


_MEDIA_VERIFY_POLL_S = 0.04


def _poll_mpris_players(ignore, settle_s=0.25, poll_s=_MEDIA_VERIFY_POLL_S):
    """Poll `_mpris_list_players(ignore)` every ~40 ms up to `settle_s` until a real media player is Playing."""
    players = _mpris_list_players(ignore)
    if settle_s <= 0:
        return players
    if any(p.get("status") == "Playing" and not _is_non_media_player(p) for p in players):
        return players
    limit = float(settle_s)
    deadline = time.monotonic() + limit
    slept = 0.0
    while slept < limit - 1e-6 and time.monotonic() < deadline:
        rem = min(deadline - time.monotonic(), limit - slept)
        if rem <= 0:
            break
        step = min(poll_s, rem)
        time.sleep(step)
        slept += step
        players = _mpris_list_players(ignore)
        if any(p.get("status") == "Playing" and not _is_non_media_player(p) for p in players):
            break
    return players


def _poll_player_playing(target, default="", settle_s=0.25, poll_s=_MEDIA_VERIFY_POLL_S):
    """Poll `_mpris_player_status(target)` every ~40 ms up to `settle_s`, exiting as soon as Playing."""
    if settle_s <= 0:
        return _mpris_player_status(target) or default
    limit = float(settle_s)
    deadline = time.monotonic() + limit
    slept = 0.0
    status = default
    while True:
        rem = min(deadline - time.monotonic(), limit - slept)
        if rem > 0:
            step = min(poll_s, rem)
            time.sleep(step)
            slept += step
        status = _mpris_player_status(target) or default
        if status == "Playing":
            return status
        if slept >= limit - 1e-6 or time.monotonic() >= deadline:
            return status


def verify_media_playback(cfg, window=None, settle_s=0.25):
    """Verify audible playback after media play/play_pause and auto-fix common issues.

    Confirms the right player (avoiding non-media Electron shells like T3 Code) is
    Playing, checks that the default PipeWire sink and the player's stream are
    unmuted with non-zero volume, and retries Play if the player paused again.
    Returns {ok, fixes, issue, player, status}.
    """
    ignore = audio_settings(cfg)["ignore"] if cfg is not None else []
    players = _poll_mpris_players(ignore, settle_s=settle_s)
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
        status = _poll_player_playing(target, default=target.get("status") or "", settle_s=settle_s)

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
        status = _poll_player_playing(target, default=status, settle_s=settle_s)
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


_GPU_VRAM_CACHE = {"mb": None, "info": None}

_SOFTWARE_DRM_DRIVERS = frozenset({
    "simpledrm", "virtio-pci", "virtio_gpu", "bochs-drm", "qxl", "vmwgfx",
    "vboxvideo", "cirrus", "hyperv_drm", "vkms", "vgem", "ast", "mgag200",
    "udl", "evdi", "gma500",
})
_VM_PCI_VENDORS = frozenset({"0x1af4", "0x1234", "0x15ad", "0x80ee", "0x1414", "0x1b36"})
_PCI_VENDOR_NAMES = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
_SOFTWARE_VULKAN_TOKENS = (
    "lvp", "lavapipe", "swiftshader", "softpipe", "llvmpipe",
    "virtio", "dzn", "kosmickrisp", "noop",
)
_GGML_GPU_BACKENDS = ("cuda", "vulkan", "hip", "sycl")

_STT_MODEL_TIERS = {
    "high_gpu": (
        "ggml-large-v3-turbo-q5_0.bin",
        "ggml-large-v3-turbo-q8_0.bin",
        "ggml-large-v3-turbo.bin",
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


def reset_gpu_cache():
    """Clear cached GPU hardware probe results (for tests and hotplug re-probes)."""
    _GPU_VRAM_CACHE["mb"] = None
    _GPU_VRAM_CACHE["info"] = None


def _read_sysfs_text(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _read_sysfs_int(path):
    txt = _read_sysfs_text(path)
    if not txt:
        return 0
    try:
        return int(txt, 0)
    except ValueError:
        return 0


def _system_ram_mb(meminfo_path="/proc/meminfo"):
    txt = _read_sysfs_text(meminfo_path)
    for line in txt.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) // 1024
    return 0


def _vulkan_icd_vendor(name, library):
    hay = f"{name} {library}".lower()
    if any(tok in hay for tok in _SOFTWARE_VULKAN_TOKENS):
        return ""
    if "nvidia" in hay:
        return "nvidia"
    if "radeon" in hay or "amd" in hay:
        return "amd"
    if "intel" in hay or "hasvk" in hay or "anv" in hay:
        return "intel"
    if "asahi" in hay or "honeykrisp" in hay:
        return "apple"
    if "freedreno" in hay or "turnip" in hay:
        return "qualcomm"
    if "nouveau" in hay or "nvk" in hay:
        return "nouveau"
    if any(tok in hay for tok in ("panfrost", "panvk", "broadcom", "v3dv", "pvr", "imagination")):
        return "arm"
    return "other"


def detect_hw_vulkan_icds(icd_dirs=None):
    """Return list of installed hardware Vulkan ICD descriptors (excluding software/emulated ICDs)."""
    import json
    dirs = tuple(icd_dirs) if icd_dirs is not None else ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d")
    found = []
    seen = set()
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for fname in names:
            if not fname.endswith(".json"):
                continue
            fpath = os.path.join(d, fname)
            library = ""
            try:
                with open(fpath, encoding="utf-8", errors="ignore") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    icd_obj = data.get("ICD")
                    if isinstance(icd_obj, dict):
                        library = str(icd_obj.get("library_path") or "").strip()
            except (OSError, ValueError, TypeError):
                pass
            vendor = _vulkan_icd_vendor(fname, library)
            if not vendor:
                continue
            key = (vendor, fname)
            if key in seen:
                continue
            seen.add(key)
            found.append({"vendor": vendor, "name": fname, "library": library})
    return found


def detect_ggml_gpu_backends(ggml_dirs=None):
    """Return sorted list of installed ggml GPU backends (cuda, vulkan, hip, sycl)."""
    dirs = tuple(ggml_dirs) if ggml_dirs is not None else ("/usr/lib/ggml", "/usr/local/lib/ggml", "/usr/lib")
    found = set()
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for fname in entries:
            for backend in _GGML_GPU_BACKENDS:
                prefix = f"libggml-{backend}.so"
                if fname == prefix or fname.startswith(prefix + "."):
                    found.add(backend)
    return sorted(found)


def has_ggml_gpu_backend(ggml_dirs=None):
    """True when at least one real ggml GPU backend library is installed."""
    return bool(detect_ggml_gpu_backends(ggml_dirs=ggml_dirs))


def _device_driver_name(dev_dir):
    drv_link = os.path.join(dev_dir, "driver")
    try:
        if os.path.islink(drv_link):
            return os.path.basename(os.readlink(drv_link)).strip().lower()
    except OSError:
        pass
    for line in _read_sysfs_text(os.path.join(dev_dir, "uevent")).splitlines():
        if line.startswith("DRIVER="):
            return line.split("=", 1)[1].strip().lower()
    return ""


def _device_vendor_name(dev_dir, driver):
    if driver in _SOFTWARE_DRM_DRIVERS:
        return "software"
    if driver in ("nvidia", "nvidia-drm"):
        return "nvidia"
    if driver in ("nouveau", "nova"):
        return "nouveau"
    if driver == "amdgpu":
        return "amd"
    if driver in ("xe", "i915"):
        return "intel"
    if driver in ("asahi", "apple", "apple-drm"):
        return "apple"
    if driver in ("msm", "adreno", "qcom"):
        return "qualcomm"
    if driver in ("panfrost", "panthor", "v3d", "vc4", "etnaviv", "lima", "tegra"):
        return "arm"
    pci_vendor = _read_sysfs_text(os.path.join(dev_dir, "vendor")).lower()
    if pci_vendor in _VM_PCI_VENDORS:
        return "software"
    if pci_vendor in _PCI_VENDOR_NAMES:
        return _PCI_VENDOR_NAMES[pci_vendor]
    compat = _read_sysfs_text(os.path.join(dev_dir, "of_node", "compatible")).lower()
    if "apple" in compat:
        return "apple"
    if "qcom" in compat or "adreno" in compat:
        return "qualcomm"
    return "unknown"


def _enumerate_sysfs_gpus(drm_root="/sys/class/drm", pci_root="/sys/bus/pci/devices"):
    """Passively enumerate DRM and PCI display devices without spawning subprocesses or waking D3cold GPUs."""
    devices = []
    seen = set()

    def _add_dev(dev_dir, source):
        if not os.path.isdir(dev_dir):
            return
        try:
            real = os.path.realpath(dev_dir)
        except OSError:
            real = dev_dir
        if real in seen:
            return
        seen.add(real)
        driver = _device_driver_name(dev_dir)
        vendor = _device_vendor_name(dev_dir, driver)
        rt_status = _read_sysfs_text(os.path.join(dev_dir, "power", "runtime_status")).lower()
        vram_bytes = _read_sysfs_int(os.path.join(dev_dir, "mem_info_vram_total"))
        gtt_bytes = _read_sysfs_int(os.path.join(dev_dir, "mem_info_gtt_total"))
        lmem_bytes = (
            _read_sysfs_int(os.path.join(dev_dir, "lmem_total_bytes"))
            or _read_sysfs_int(os.path.join(dev_dir, "tile0", "memory", "lmem_total_bytes"))
        )
        devices.append({
            "path": dev_dir,
            "source": source,
            "vendor": vendor,
            "driver": driver,
            "runtime_status": rt_status,
            "vram_mb": max(vram_bytes, lmem_bytes) // (1024 * 1024),
            "gtt_mb": gtt_bytes // (1024 * 1024),
        })

    if drm_root and os.path.isdir(drm_root):
        try:
            entries = sorted(os.listdir(drm_root))
        except OSError:
            entries = []
        for name in entries:
            if name.startswith("card") and name[4:].isdigit():
                _add_dev(os.path.join(drm_root, name, "device"), "drm")

    if pci_root and os.path.isdir(pci_root):
        try:
            entries = sorted(os.listdir(pci_root))
        except OSError:
            entries = []
        for name in entries:
            dev_dir = os.path.join(pci_root, name)
            cls = _read_sysfs_text(os.path.join(dev_dir, "class")).lower()
            if cls.startswith("0x03"):
                _add_dev(dev_dir, "pci")

    return devices


def detect_gpu_info(
    *,
    drm_root="/sys/class/drm",
    pci_root="/sys/bus/pci/devices",
    vulkan_icd_dirs=None,
    ggml_dirs=None,
    meminfo_path="/proc/meminfo",
    refresh=False,
):
    """Passively detect GPU hardware, unified memory, Vulkan ICDs, and ggml backends.

    Inspects /sys/class/drm and PCI sysfs first and never runs `nvidia-smi` when
    an NVIDIA dGPU is in D3cold runtime suspend or when no NVIDIA GPU is present.
    """
    use_cache = (
        not refresh
        and drm_root == "/sys/class/drm"
        and pci_root == "/sys/bus/pci/devices"
        and vulkan_icd_dirs is None
        and ggml_dirs is None
        and meminfo_path == "/proc/meminfo"
    )
    if use_cache and _GPU_VRAM_CACHE["info"] is not None:
        return dict(_GPU_VRAM_CACHE["info"])

    import shutil
    import subprocess

    icds = detect_hw_vulkan_icds(icd_dirs=vulkan_icd_dirs)
    icd_vendors = {item["vendor"] for item in icds}
    ggml_backends = detect_ggml_gpu_backends(ggml_dirs=ggml_dirs)
    sys_ram_mb = _system_ram_mb(meminfo_path=meminfo_path)
    devices = _enumerate_sysfs_gpus(drm_root=drm_root, pci_root=pci_root)

    best_mb = 0
    best_vendor = "none"
    best_unified = False
    has_nvidia = False
    has_active_nvidia = False
    nvidia_suspended = False
    has_hw_gpu = False

    def _consider(mb, vendor, unified=False):
        nonlocal best_mb, best_vendor, best_unified
        if mb > best_mb:
            best_mb = mb
            best_vendor = vendor
            best_unified = unified

    for dev in devices:
        vendor = dev["vendor"]
        driver = dev["driver"]
        rt_status = dev["runtime_status"]
        vram_mb = dev["vram_mb"]
        gtt_mb = dev["gtt_mb"]

        if vendor in ("software", "unknown"):
            continue

        if vendor == "nvidia":
            has_nvidia = True
            has_hw_gpu = True
            if rt_status in ("suspended", "suspending"):
                nvidia_suspended = True
            else:
                has_active_nvidia = True
            continue

        if vendor == "nouveau":
            has_hw_gpu = True
            if vram_mb > 0 and ("nouveau" in icd_vendors or "nvidia" in icd_vendors):
                _consider(vram_mb, "nvidia", unified=False)
            continue

        if vendor == "amd":
            has_hw_gpu = True
            # AMD APU / Strix Halo: small BIOS UMA carve-out paired with large unified GTT pool.
            if gtt_mb >= 2048 and (vram_mb < 2048 or (vram_mb <= 4096 and gtt_mb >= 24576)):
                eff = vram_mb + gtt_mb
                if sys_ram_mb > 0:
                    eff = min(eff, int(sys_ram_mb * 0.85))
                _consider(eff, "amd", unified=True)
            elif vram_mb > 0:
                _consider(vram_mb, "amd", unified=False)
            elif "amd" in icd_vendors and sys_ram_mb >= 4096:
                _consider(min(sys_ram_mb // 2, 16384), "amd", unified=True)
            continue

        if vendor == "intel":
            if vram_mb > 0:
                has_hw_gpu = True
                _consider(vram_mb, "intel", unified=False)
            elif "intel" in icd_vendors:
                has_hw_gpu = True
                igpu_mb = min(sys_ram_mb // 2, 16384) if sys_ram_mb > 0 else 0
                if igpu_mb >= 2048:
                    _consider(igpu_mb, "intel", unified=True)
            # Legacy Intel without hardware Vulkan ICD stays on CPU (vram_mb = 0).
            continue

        if vendor in ("apple", "qualcomm", "arm"):
            if vendor in icd_vendors or (vendor == "arm" and bool(icd_vendors)):
                has_hw_gpu = True
                uni_mb = int(sys_ram_mb * 0.75) if sys_ram_mb > 0 else 0
                if uni_mb >= 2048:
                    _consider(uni_mb, vendor, unified=True)
            continue

    # Probe nvidia-smi ONLY when an active (non-D3cold-suspended) NVIDIA GPU is present,
    # or when sysfs had no devices at all (e.g. containerized/passthrough environment).
    ok_probe = True
    should_probe_nvidia = (
        has_active_nvidia
        and not nvidia_suspended
    ) or (not devices and not nvidia_suspended)
    if should_probe_nvidia and shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=1.5,
            )
            if r.returncode == 0:
                nv_mb = 0
                saw_na = False
                for line in r.stdout.splitlines():
                    s = line.strip()
                    if not s:
                        continue
                    tok = s.split()[0]
                    if tok.isdigit():
                        nv_mb = max(nv_mb, int(tok))
                    elif "n/a" in s.lower() or "not supported" in s.lower():
                        saw_na = True
                if nv_mb > 0:
                    has_nvidia = True
                    has_active_nvidia = True
                    has_hw_gpu = True
                    _consider(nv_mb, "nvidia", unified=False)
                elif saw_na:
                    # NVIDIA unified memory (e.g. DGX Spark GB10 / N1X) reports [N/A].
                    has_nvidia = True
                    has_active_nvidia = True
                    has_hw_gpu = True
                    uni_mb = int(sys_ram_mb * 0.75) if sys_ram_mb >= 4096 else 0
                    if uni_mb > 0:
                        _consider(uni_mb, "nvidia", unified=True)
        except (OSError, subprocess.SubprocessError, TypeError, AttributeError, ValueError):
            ok_probe = False

    software_only = not has_hw_gpu
    info = {
        "vram_mb": best_mb,
        "vendor": best_vendor,
        "unified": best_unified,
        "nvidia_present": has_nvidia,
        "nvidia_active": has_active_nvidia,
        "nvidia_suspended": nvidia_suspended,
        "hw_vulkan_icds": icds,
        "ggml_backends": ggml_backends,
        "software_only": software_only,
        "devices": devices,
    }
    if use_cache and ok_probe:
        _GPU_VRAM_CACHE["info"] = dict(info)
        _GPU_VRAM_CACHE["mb"] = best_mb
    return info


def detect_gpu_vram_mb():
    """Return usable GPU memory in MiB (discrete VRAM or unified APU/SoC pool), or 0 for CPU/software."""
    if _GPU_VRAM_CACHE["mb"] is not None:
        return _GPU_VRAM_CACHE["mb"]
    return detect_gpu_info()["vram_mb"]


def stt_gpu_ready(gpu=True, *, vram_mb=None, ggml_dirs=None):
    """True when GPU STT is enabled, usable GPU memory exists, AND a ggml GPU backend is installed."""
    if not gpu:
        return False
    mb = detect_gpu_vram_mb() if vram_mb is None else int(vram_mb)
    if mb <= 0:
        return False
    return has_ggml_gpu_backend(ggml_dirs=ggml_dirs)


def _stt_model_dirs():
    return (
        os.path.expanduser("~/.local/share/fogg/models"),
        os.path.expanduser("~/.local/share/voxtype/models"),
        "/usr/share/whisper.cpp",
        "/usr/share/voxtype/models",
    )


def _stt_hardware_tier(gpu=True, vram_mb=None, ggml_gpu=None):
    if not gpu or ggml_gpu is False:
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
    "high_gpu": ("ggml-large-v3-turbo-q5_0.bin", 550),
    "mid_gpu": ("ggml-large-v3-turbo-q5_0.bin", 550),
    "cpu": ("ggml-base.en.bin", 141),
}


def recommended_stt_model(*, gpu=True, vram_mb=None, ggml_gpu=None):
    """Return (filename, approx_mb) for the best Whisper GGML model for this hardware."""
    tier = _stt_hardware_tier(gpu=gpu, vram_mb=vram_mb, ggml_gpu=ggml_gpu)
    return _STT_MODEL_SPECS[tier]


def _effective_stt_interval_ms(ss, vram_mb=None, endpoint=None):
    """Pace live partial polling to match active backend, model size, and GPU/CPU hardware."""
    base = max(50, int(ss.get("interval_ms", 75)))
    if base > 100:
        return base
    ep = str(endpoint if endpoint is not None else ss.get("url") or "").strip().lower()
    if ep.startswith("unix://"):
        # User-space faster-whisper always runs on CPU: never poll at 75 ms GPU cadence.
        return max(base, 350)
    ggml_ok = True if vram_mb is not None else has_ggml_gpu_backend()
    tier = _stt_hardware_tier(gpu=bool(ss.get("gpu", True)), vram_mb=vram_mb, ggml_gpu=ggml_ok)
    if tier == "cpu":
        return max(base, 350)
    mname = os.path.basename(str(ss.get("model") or "")).lower()
    if "large" in mname or "medium" in mname:
        return max(base, 180)
    return base


_TRANSDUCER_MODEL_PREFS = (
    "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06",
    "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-480ms-int8",
    "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-80ms-int8",
    "sherpa-onnx-streaming-zipformer-en-2023-06-26",
)
_TRANSDUCER_PUNCT_PREFS = (
    "sherpa-onnx-online-punct-en-2024-08-06",
)
_TRANSDUCER_FINAL_PREFS = (
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8",
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-redux-int8",
)


def _parse_subtitles_backend(raw):
    """Normalize subtitles.backend to 'auto', 'transducer', or 'whisper'."""
    s = str(raw if raw is not None else "auto").strip().lower().replace("_", "-")
    if s in ("", "auto", "default"):
        return "auto"
    if s in ("transducer", "sherpa", "sherpa-onnx", "zipformer", "streaming", "onnx"):
        return "transducer"
    if s in ("whisper", "whisper-server", "faster-whisper", "http", "external"):
        return "whisper"
    raise Problem(f"Invalid subtitles backend: {raw!r} (expected 'auto', 'transducer', or 'whisper').")


def _transducer_model_dirs():
    return (
        os.path.join(DATA_DIR, "models", "sherpa-onnx"),
        os.path.join(DATA_DIR, "models"),
        os.path.expanduser("~/.local/share/fogg/models/sherpa-onnx"),
        os.path.expanduser("~/.local/share/fogg/models"),
    )


def _is_valid_transducer_dir(path):
    if not path or not os.path.isdir(path):
        return False
    if not os.path.isfile(os.path.join(path, "tokens.txt")):
        return False
    try:
        names = os.listdir(path)
    except OSError:
        return False
    has_enc = any(n.startswith("encoder") and n.endswith(".onnx") for n in names)
    has_dec = any(n.startswith("decoder") and n.endswith(".onnx") for n in names)
    has_joi = any(n.startswith("joiner") and n.endswith(".onnx") for n in names)
    return bool(has_enc and has_dec and has_joi)


def resolve_transducer_model_dir(raw_model, *, dirs=None):
    """Resolve subtitles.transducer_model: explicit dir path, or 'auto' picks best installed INT8 streaming model."""
    spec = str(raw_model or "").strip()
    if spec and spec.lower() != "auto":
        return os.path.expanduser(spec)
    search_dirs = tuple(dirs) if dirs is not None else _transducer_model_dirs()
    for pref in _TRANSDUCER_MODEL_PREFS:
        for d in search_dirs:
            cand = os.path.join(d, pref)
            if _is_valid_transducer_dir(cand):
                return cand
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for entry in sorted(os.listdir(d)):
                low = entry.lower()
                if "streaming" in low and "punct" not in low:
                    cand = os.path.join(d, entry)
                    if _is_valid_transducer_dir(cand):
                        return cand
        except OSError:
            pass
    return os.path.join(DATA_DIR, "models", "sherpa-onnx", _TRANSDUCER_MODEL_PREFS[0])


def resolve_transducer_punct_dir(raw_punct, *, dirs=None):
    """Resolve optional subtitles.transducer_punct_model (empty/off disables; 'auto' finds installed punct dir)."""
    spec = str(raw_punct if raw_punct is not None else "auto").strip()
    if spec.lower() in ("off", "none", "false", "disabled"):
        return ""
    if spec and spec.lower() != "auto":
        return os.path.expanduser(spec)
    search_dirs = tuple(dirs) if dirs is not None else _transducer_model_dirs()
    for pref in _TRANSDUCER_PUNCT_PREFS:
        for d in search_dirs:
            cand = os.path.join(d, pref)
            if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "bpe.vocab")):
                return cand
    return ""


def resolve_transducer_final_dir(raw_final, *, dirs=None):
    """Resolve optional 2-pass finalizer model dir (Parakeet-TDT-0.6B INT8).

    - `'off'` / `''` / `'none'` / `'false'` / `'disabled'` / `None`: disables 2-pass (default: single-pass Kroko + OnlinePunct).
    - `'auto'`: auto-discovers an installed Parakeet-TDT INT8 dir if present, else `''`.
    - Explicit directory path: returned verbatim (expanded).
    """
    spec = str(raw_final if raw_final is not None else "off").strip()
    if not spec or spec.lower() in ("off", "none", "false", "disabled"):
        return ""
    if spec.lower() != "auto":
        return os.path.expanduser(spec)
    search_dirs = tuple(dirs) if dirs is not None else _transducer_model_dirs()
    for pref in _TRANSDUCER_FINAL_PREFS:
        for d in search_dirs:
            cand = os.path.join(d, pref)
            if _is_valid_transducer_dir(cand):
                return cand
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for entry in sorted(os.listdir(d)):
                if "parakeet" in entry.lower():
                    cand = os.path.join(d, entry)
                    if _is_valid_transducer_dir(cand):
                        return cand
        except OSError:
            pass
    return ""


SPEAKER_MODEL_FILENAME = "wespeaker_en_voxceleb_resnet34_LM.onnx"
SPEAKER_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/" + SPEAKER_MODEL_FILENAME
)
SPEAKER_MODEL_SHA256 = "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b"
SPEAKER_MODEL_MIN_BYTES = 1_000_000


def _is_regular_speaker_model_file(path):
    """Return True iff `path` is an existing regular file (never following symlinks)."""
    if not path or os.path.islink(path):
        return False
    return os.path.isfile(path)


def _is_valid_speaker_model_file(path, *, min_bytes=SPEAKER_MODEL_MIN_BYTES):
    """Return True if `path` is a regular ONNX ModelProto file meeting size & header sanity checks."""
    if not _is_regular_speaker_model_file(path):
        return False
    try:
        st = os.stat(path)
        if st.st_size < max(16, int(min_bytes)):
            return False
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return False
    if len(head) < 8:
        return False
    if head.lstrip().startswith((b"<", b"{", b"[", b"Not Found", b"404")):
        return False
    b0 = head[0]
    if b0 == 0x08:
        return 1 <= head[1] <= 30
    return b0 in (0x12, 0x1A, 0x22, 0x28, 0x32, 0x3A, 0x42)


def speaker_model_path(cfg=None):
    """Resolve the speaker embedding ONNX model path (`wespeaker_en_voxceleb_resnet34_LM.onnx`)."""
    if isinstance(cfg, dict):
        tbl = cfg.get("subtitles")
        if isinstance(tbl, dict):
            raw = str(tbl.get("speaker_model") or "").strip()
            if raw and raw.lower() != "auto":
                p = os.path.expanduser(raw)
                return os.path.join(p, SPEAKER_MODEL_FILENAME) if os.path.isdir(p) else p
    env_models = os.environ.get("FOGG_MODELS_DIR", "").strip()
    if env_models:
        root = os.path.expanduser(env_models)
        default_path = os.path.join(root, "sherpa-onnx", "speaker", SPEAKER_MODEL_FILENAME)
        for cand in (
            default_path,
            os.path.join(root, "speaker", SPEAKER_MODEL_FILENAME),
            os.path.join(root, SPEAKER_MODEL_FILENAME),
        ):
            if _is_regular_speaker_model_file(cand):
                return cand
        return default_path
    primary = os.path.join(DATA_DIR, "models", "sherpa-onnx", "speaker", SPEAKER_MODEL_FILENAME)
    fallback = os.path.expanduser(f"~/.local/share/fogg/models/sherpa-onnx/speaker/{SPEAKER_MODEL_FILENAME}")
    for cand in (primary, fallback):
        if _is_regular_speaker_model_file(cand):
            return cand
    return primary


def ensure_speaker_model(cfg=None, download=False):
    """Return path to a validated speaker embedding ONNX model, optionally downloading atomically."""
    dest = speaker_model_path(cfg)
    if os.path.islink(dest):
        if download:
            raise Problem(f"Unsafe symlink at speaker model path: {dest}")
        return ""
    if _is_valid_speaker_model_file(dest):
        return dest
    if not download:
        return ""
    import tempfile
    parent = os.path.dirname(os.path.abspath(dest))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".speaker-model-", suffix=".dl", dir=parent)
    os.close(fd)
    try:
        _download_file(
            SPEAKER_MODEL_URL,
            tmp,
            label=f"WeSpeaker ResNet34-LM voiceprint model ({SPEAKER_MODEL_FILENAME})",
            timeout=60,
            sha256=SPEAKER_MODEL_SHA256,
        )
        if not _is_valid_speaker_model_file(tmp):
            raise Problem(
                f"Downloaded speaker model failed size/ONNX sanity check: {SPEAKER_MODEL_FILENAME}"
            )
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except BaseException:
        try:
            if os.path.lexists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise
    return dest


def _subtitles_backend_and_url(cfg):
    """Lightweight backend + URL extraction without GPU probing or model directory scans."""
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    raw_backend = str(s.get("backend") or "auto").strip().lower()
    try:
        backend = _parse_subtitles_backend(raw_backend)
    except Problem:
        backend = "auto"
    url = _sandbox_stt_url(s.get("url") or DEFAULT_HTTP_STT_URL, cfg)
    return backend, url


def _sandbox_stt_url(raw_url, cfg=None):
    """Map default prod STT URL (:8179) onto the sandbox's own port in dev mode."""
    url = str(raw_url or DEFAULT_HTTP_STT_URL).strip()
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    backend = str(s.get("backend") or "").strip().lower()
    if backend in ("http", "whisper-server", "external"):
        return url
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and url == DEFAULT_HTTP_STT_URL:
        return f"http://127.0.0.1:{DEFAULT_STT_PORT}/inference"
    return url


def subtitles_settings(cfg):
    import urllib.parse
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    raw_backend = str(s.get("backend") or "auto").strip().lower()
    try:
        backend = _parse_subtitles_backend(raw_backend)
    except Problem:
        backend = "auto"
    url = _sandbox_stt_url(s.get("url") or DEFAULT_HTTP_STT_URL, cfg)
    parsed = urllib.parse.urlsplit(url) if url else None
    host = (parsed.hostname if parsed and parsed.hostname else None) or str(s.get("host") or "127.0.0.1")
    default_port = DEFAULT_STT_PORT if IS_DEV_SANDBOX else 8179
    raw_port = s.get("port")
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and raw_port in (None, 8179, "8179"):
        raw_port = default_port
    port = (parsed.port if parsed and parsed.port else None) or int(raw_port if raw_port is not None else default_port)
    gpu = bool(s.get("gpu", True))
    # Transducer runs on CPU ONNX Runtime — skip expensive GPU/nvidia-smi probing completely.
    gpu_ready = False if backend == "transducer" else stt_gpu_ready(gpu)
    cpu_threads = min(8, max(2, (os.cpu_count() or 4) // 2))
    default_threads = 0 if gpu_ready else cpu_threads
    device = str(s.get("device") or "auto").strip()
    raw_model = str(s.get("model") or "auto").strip()
    raw_tmodel = str(s.get("transducer_model") or "auto").strip()
    raw_tpunct = s.get("transducer_punct_model", "auto")
    raw_tfinal = str(s.get("transducer_final_model") if "transducer_final_model" in s else "off").strip()
    try:
        chunk_ms = max(60, min(400, int(s.get("transducer_chunk_ms", 160))))
    except (TypeError, ValueError):
        chunk_ms = 160
    try:
        hw_score = max(0.5, min(6.0, float(s.get("hotwords_score", 2.0))))
    except (TypeError, ValueError):
        hw_score = 2.0
    default_idle = speech_settings(cfg)["idle_unload_s"]
    try:
        idle_s = max(0, min(86400, int(round(float(s.get("idle_unload_s", default_idle))))))
    except (TypeError, ValueError):
        idle_s = default_idle
    return {
        "enabled": bool(s.get("enabled", True)),
        "backend": backend,
        "backend_raw": raw_backend,
        "url": url,
        "host": host,
        "port": port,
        "model": resolve_stt_model(raw_model, gpu=gpu_ready),
        "model_spec": raw_model,
        "transducer_model": resolve_transducer_model_dir(raw_tmodel),
        "transducer_model_spec": raw_tmodel,
        "transducer_punct_model": resolve_transducer_punct_dir(raw_tpunct),
        "transducer_final_model": resolve_transducer_final_dir(raw_tfinal),
        "transducer_final_spec": raw_tfinal,
        "transducer_chunk_ms": chunk_ms,
        "hotwords_score": hw_score,
        "vad_model": resolve_vad_model(s.get("vad_model") or ""),
        "vad_threshold": float(s.get("vad_threshold", 0.35)),
        "hint": str(s.get("hint") if "hint" in s else "Fogg."),
        "gpu": gpu,
        "gpu_ready": gpu_ready,
        "threads": int(s.get("threads", default_threads)),
        "device": device,
        "interval_ms": max(50, int(s.get("interval_ms", 75))),
        "min_audio_ms": max(120, int(s.get("min_audio_ms", 160))),
        "max_chars": max(60, int(s.get("max_chars", 280))),
        "timeout_s": float(s.get("timeout_s", 4.0)),
        "idle_unload_s": idle_s,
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


DEFAULT_HTTP_STT_URL = "http://127.0.0.1:8179/inference"


def _stt_unix_socket_path():
    return os.path.join(RUN, "stt.sock")


def _stt_token_path():
    return os.path.join(RUN, "stt.token")


def stt_userspace_endpoint_url():
    return f"unix://{_stt_unix_socket_path()}"


def _stt_transducer_socket_path():
    return os.path.join(RUN, "stt-transducer.sock")


def _stt_transducer_token_path():
    return os.path.join(RUN, "stt-transducer.token")


def stt_transducer_endpoint_url():
    return f"unix://{_stt_transducer_socket_path()}"


def _token_path_for_unix_socket(sock_path):
    if sock_path and os.path.basename(str(sock_path)) == "stt-transducer.sock":
        return _stt_transducer_token_path()
    return _stt_token_path()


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


def _stt_unix_health_info(sock_path=None, *, timeout=0.35, token_path=None):
    import json
    sock = sock_path or _stt_unix_socket_path()
    tok = _read_stt_token(token_path or _token_path_for_unix_socket(sock))
    if not tok or not _unix_socket_private(sock):
        return None
    try:
        status, raw = _unix_http_request(sock, "GET", "/health", timeout=timeout, token=tok)
        if status != 200:
            return None
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and data.get("ready") is True and data.get("service") == "fogg-stt":
            return {
                "status": "ok",
                "ready": True,
                "loaded": bool(data.get("loaded", True)),
                "state": str(data.get("state") or "ready"),
                "service": "fogg-stt",
                "backend": str(data.get("backend") or "faster-whisper"),
                "streaming": bool(data.get("streaming", False)),
                "hotwords": bool(data.get("hotwords", False)),
                "two_pass": bool(data.get("two_pass", False)),
                "model": str(data.get("model") or ""),
                "final_model": str(data.get("final_model") or ""),
                "speaker_ready": bool(data.get("speaker_ready", False)),
                "speaker_loaded": bool(data.get("speaker_loaded", False)),
                "speaker_warming": bool(data.get("speaker_warming", False)),
                "speaker_model": str(data.get("speaker_model") or ""),
                "provider": str(data.get("provider") or "cpu"),
                "idle_unload_s": float(data.get("idle_unload_s") or 0.0),
            }
        return None
    except (OSError, ValueError):
        return None


def _stt_unix_healthy(sock_path=None, *, timeout=0.35, token_path=None):
    return _stt_unix_health_info(sock_path, timeout=timeout, token_path=token_path) is not None


_ORIG_STT_UNIX_HEALTHY = _stt_unix_healthy


def _stt_transducer_health_info(timeout=0.35):
    return _stt_unix_health_info(
        _stt_transducer_socket_path(),
        timeout=timeout,
        token_path=_stt_transducer_token_path(),
    )


def _stt_transducer_healthy(timeout=0.35):
    return _stt_transducer_health_info(timeout=timeout) is not None


_ORIG_STT_TRANSDUCER_HEALTHY = _stt_transducer_healthy


def _http_get_local_health(host, port, *, timeout=0.35):
    """Minimal raw-socket HTTP GET /health avoiding urllib.request/ssl/email imports on hot keypresses."""
    import json
    import socket
    host_hdr = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    req = f"GET /health HTTP/1.1\r\nHost: {host_hdr}\r\nConnection: close\r\n\r\n".encode("ascii")
    buf = bytearray()
    sep = -1
    want_total = None
    chunked = False
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(req)
            while len(buf) < 16384:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                if sep < 0:
                    sep = buf.find(b"\r\n\r\n")
                    if sep >= 0:
                        for line in bytes(buf[:sep]).decode("latin-1", errors="replace").split("\r\n")[1:]:
                            k, _, v = line.partition(":")
                            kl = k.strip().lower()
                            if kl == "content-length":
                                try:
                                    want_total = sep + 4 + max(0, int(v.strip()))
                                except ValueError:
                                    pass
                            elif kl == "transfer-encoding" and "chunked" in v.lower():
                                chunked = True
                if want_total is not None and len(buf) >= want_total:
                    break
                if chunked and sep >= 0 and buf.endswith(b"0\r\n\r\n"):
                    break
    except OSError:
        return None
    if sep < 0:
        return None
    head_lines = bytes(buf[:sep]).decode("latin-1", errors="replace").split("\r\n")
    if not head_lines:
        return None
    parts = head_lines[0].split(None, 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/"):
        return None
    try:
        code = int(parts[1])
    except ValueError:
        return None
    server_hdr = ""
    chunked = False
    for line in head_lines[1:]:
        k, _, v = line.partition(":")
        kl = k.strip().lower()
        if kl == "server":
            server_hdr = v.strip().lower()
        elif kl == "transfer-encoding" and "chunked" in v.lower():
            chunked = True
    body = bytes(buf[sep + 4:])
    if chunked:
        decoded = bytearray()
        pos = 0
        while pos < len(body):
            nl = body.find(b"\r\n", pos)
            if nl < 0:
                break
            try:
                sz = int(body[pos:nl].split(b";", 1)[0].strip(), 16)
            except ValueError:
                break
            pos = nl + 2
            if sz <= 0:
                break
            decoded.extend(body[pos:pos + sz])
            pos += sz + 2
        body = bytes(decoded)
    try:
        data = json.loads(body[:4096].decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if not (("whisper.cpp" in server_hdr) or (data.get("service") == "fogg-stt")):
        return None
    return {**data, "_http_status": code}


def _stt_http_health_info(url, timeout=0.35):
    """Query GET /health on an HTTP STT URL. Returns parsed JSON dict (even on 503), or None."""
    import urllib.parse
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or not p.port:
        return None
    if p.scheme == "http":
        return _http_get_local_health(p.hostname, p.port, timeout=timeout)
    import json
    import urllib.error
    import urllib.request
    health_url = f"{p.scheme}://{p.netloc}/health"
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as r:
            code = getattr(r, "status", 200)
            data = json.loads(r.read(4096).decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                return None
            server_hdr = str(r.headers.get("Server") or "").lower()
            if not (("whisper.cpp" in server_hdr) or (data.get("service") == "fogg-stt")):
                return None
            return {**data, "_http_status": code}
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read(4096).decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                server_hdr = str(e.headers.get("Server") or "").lower()
                if ("whisper.cpp" in server_hdr) or (data.get("service") == "fogg-stt"):
                    return {**data, "_http_status": e.code}
        except Exception:
            pass
        return None
    except Exception:
        return None


def stt_health(cfg, timeout=0.6):
    """Query health JSON for the active local STT server (including standby/loaded state), or None.

    Respects `subtitles.backend` ('transducer', 'whisper', or 'auto') while keeping
    clean fallback to whichever verified local STT endpoint is currently running.
    """
    ss_backend, sub_url = _subtitles_backend_and_url(cfg)
    http_info = None
    if sub_url and _external_http_stt_allowed(cfg, sub_url):
        http_info = _stt_http_health_info(sub_url, timeout=timeout)

    if ss_backend == "transducer":
        if http_info is not None and http_info.get("streaming"):
            return http_info
        t_info = _stt_transducer_health_info(timeout=timeout)
        if t_info is not None:
            return t_info
        u_info = _stt_unix_health_info(timeout=timeout)
        if u_info is not None and u_info.get("streaming"):
            return u_info
        return http_info or u_info

    if ss_backend == "whisper":
        if http_info is not None and not http_info.get("streaming"):
            return http_info
        u_info = _stt_unix_health_info(timeout=timeout)
        if u_info is not None and not u_info.get("streaming"):
            return u_info
        return http_info or u_info

    if http_info is not None:
        return http_info
    t_info = _stt_transducer_health_info(timeout=timeout)
    if t_info is not None:
        return t_info
    return _stt_unix_health_info(timeout=timeout)


def _stt_http_healthy(url, timeout=0.25):
    """Verify an HTTP STT URL serves a real whisper.cpp / Fogg /health response (never a blind TCP open)."""
    info = _stt_http_health_info(url, timeout=timeout)
    return bool(info and info.get("_http_status") == 200 and info.get("status") == "ok")


_ORIG_STT_HTTP_HEALTHY = _stt_http_healthy


def _endpoint_health_info(url, timeout=0.35):
    """Return parsed `/health` dict for an HTTP or `unix://` STT endpoint, or None."""
    u = str(url or "").strip()
    if not u:
        return None
    if u.startswith("unix://"):
        sock_path = u[len("unix://"):]
        return _stt_unix_health_info(sock_path, timeout=timeout)
    return _stt_http_health_info(u, timeout=timeout)


def _endpoint_supports_streaming(url, *, cfg=None, timeout=0.35):
    """True when `url` is a healthy Fogg STT server advertising incremental `/stream/*` support."""
    u = str(url or "").strip()
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and u == DEFAULT_HTTP_STT_URL:
        s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
        raw_b = str(s.get("backend") or "").strip().lower()
        if raw_b not in ("http", "whisper-server", "external"):
            return False
    info = _endpoint_health_info(u, timeout=timeout)
    return bool(info and info.get("streaming") is True)


_ORIG_ENDPOINT_SUPPORTS_STREAMING = _endpoint_supports_streaming


DEFAULT_HTTP_VOICE_URL = "http://127.0.0.1:8177/stream"


def _external_http_voice_allowed(cfg, url):
    """Guard default prod/sandbox TTS ports so dev sandbox/tests never poke live prod fogg-voice."""
    if not url:
        return False
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and url == DEFAULT_HTTP_VOICE_URL:
        return False
    default_urls = {DEFAULT_HTTP_VOICE_URL, f"http://127.0.0.1:{DEFAULT_VOICE_PORT}/stream"}
    if url not in default_urls:
        return True
    return bool(_svc_active(VOICE_UNIT))


def _post_service_control(base_url, endpoint, payload=None, *, timeout=0.6):
    """Best-effort JSON POST to a local STT/TTS control endpoint (/warmup, /config, /unload)."""
    import json
    import urllib.parse
    import urllib.request
    raw_url = str(base_url or "").strip()
    if raw_url.startswith("unix://"):
        sock_path = raw_url[len("unix://"):]
        tok = _read_stt_token(_token_path_for_unix_socket(sock_path))
        if not tok or not _unix_socket_private(sock_path):
            return None
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        try:
            status, raw = _unix_http_request(
                sock_path, "POST", endpoint, body=body, headers=headers, timeout=timeout, token=tok,
            )
            if status != 200:
                return None
            return json.loads(raw.decode("utf-8", errors="replace")) if raw else {"ok": True}
        except Exception:
            return None
    p = urllib.parse.urlsplit(raw_url)
    if p.scheme not in ("http", "https") or not p.hostname or not p.port:
        return None
    url = f"{p.scheme}://{p.netloc}{endpoint}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(4096)
            return json.loads(raw.decode("utf-8", errors="replace")) if raw else {"ok": True}
    except Exception:
        return None


def _fire_warmup_socket(url, *, timeout=0.05):
    """Fire-and-forget loopback/Unix `POST /warmup` write (<0.3ms, survives caller exit)."""
    import socket
    import urllib.parse
    if not isinstance(url, str):
        return False
    raw = url.strip()
    if raw.startswith("unix://"):
        sock_path = raw[len("unix://"):]
        tok = _read_stt_token(_token_path_for_unix_socket(sock_path))
        if not tok or not _unix_socket_private(sock_path):
            return False
        payload = (
            f"POST /warmup HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {tok}\r\n"
            "Content-Length: 0\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            try:
                sock.connect(sock_path)
                sock.sendall(payload)
            finally:
                sock.close()
            return True
        except OSError:
            return False
    p = urllib.parse.urlsplit(raw)
    if p.scheme != "http" or p.hostname not in ("127.0.0.1", "localhost", "::1") or not p.port:
        return False
    payload = f"POST /warmup HTTP/1.1\r\nHost: {p.netloc}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii")
    try:
        sock = socket.create_connection((p.hostname, p.port), timeout=timeout)
        try:
            sock.sendall(payload)
        finally:
            sock.close()
        return True
    except OSError:
        return False


def prewarm_endpoint_now(stt_url):
    """Trigger immediate non-blocking STT warmup on key-down without spawning subprocesses."""
    return _fire_warmup_socket(stt_url)


def prewarm_voice_models(cfg, *, stt=True, tts=True, blocking=False):
    """Trigger non-blocking pre-warming on local STT and/or TTS supervisors.

    Called as soon as push-to-talk, dictation, or wake word triggers so unloaded
    GPU/RAM models reload in parallel while the user speaks or the LLM thinks.
    """
    import threading
    if not isinstance(cfg, dict):
        return False
    targets = []
    if stt:
        _, url = _subtitles_backend_and_url(cfg)
        if url and _external_http_stt_allowed(cfg, url):
            targets.append(url)
        if _unix_socket_private(_stt_transducer_socket_path()):
            targets.append(stt_transducer_endpoint_url())
    if tts:
        vs = voice_settings(cfg)
        url = vs.get("url") or ""
        if url and _external_http_voice_allowed(cfg, url):
            targets.append(url)
    if not targets:
        return False

    def _run():
        for u in targets:
            _post_service_control(u, "/warmup", timeout=0.5)

    if blocking:
        _run()
    else:
        threading.Thread(target=_run, name="fogg-prewarm", daemon=True).start()
    return True


def sync_idle_unload_timeout(cfg, timeout_s, *, stt=True, tts=True):
    """Push an updated `idle_unload_s` live to running local STT and/or TTS supervisors."""
    if not isinstance(cfg, dict):
        return {}
    val = max(0, int(round(float(timeout_s))))
    out = {}
    if stt:
        _, url = _subtitles_backend_and_url(cfg)
        if url and _external_http_stt_allowed(cfg, url):
            res = _post_service_control(url, "/config", {"idle_unload_s": val}, timeout=0.8)
            if res is not None:
                out["stt"] = res
        if _unix_socket_private(_stt_transducer_socket_path()):
            res = _post_service_control(stt_transducer_endpoint_url(), "/config", {"idle_unload_s": val}, timeout=0.8)
            if res is not None:
                out["stt_transducer"] = res
                out.setdefault("stt", res)
    if tts:
        vs = voice_settings(cfg)
        url = vs.get("url") or ""
        if url and _external_http_voice_allowed(cfg, url):
            res = _post_service_control(url, "/config", {"idle_unload_s": val}, timeout=0.8)
            if res is not None:
                out["tts"] = res
    return out


def unload_voice_models_now(cfg, *, stt=True, tts=True):
    """Immediately unload idle workers on running local STT and/or TTS supervisors."""
    if not isinstance(cfg, dict):
        return {}
    out = {}
    if stt:
        _, url = _subtitles_backend_and_url(cfg)
        if url and _external_http_stt_allowed(cfg, url):
            res = _post_service_control(url, "/unload", timeout=5.0)
            if res is not None:
                out["stt"] = res
        if _unix_socket_private(_stt_transducer_socket_path()):
            res = _post_service_control(stt_transducer_endpoint_url(), "/unload", timeout=5.0)
            if res is not None:
                out["stt_transducer"] = res
                out.setdefault("stt", res)
    if tts:
        vs = voice_settings(cfg)
        url = vs.get("url") or ""
        if url and _external_http_voice_allowed(cfg, url):
            res = _post_service_control(url, "/unload", timeout=5.0)
            if res is not None:
                out["tts"] = res
    return out


def _external_http_stt_allowed(cfg, url):
    """Require explicit selection (or active Fogg systemd unit) before using an external HTTP STT URL."""
    s = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    backend = str(s.get("backend") or "").strip().lower()
    if backend in ("http", "whisper-server", "external"):
        return True
    if IS_DEV_SANDBOX and not os.environ.get("FOGG_DEV_ALLOW_PROD_PORTS") and url == DEFAULT_HTTP_STT_URL:
        return False
    default_urls = {DEFAULT_HTTP_STT_URL, f"http://127.0.0.1:{DEFAULT_STT_PORT}/inference"}
    if url and url not in default_urls:
        return True
    return bool(_svc_active(STT_UNIT))


def subtitles_endpoint_info(cfg):
    """Return `{"endpoint": url_or_None, "streaming": bool, "loaded": bool}` in a single probe.

    Zero GPU probing; respects `subtitles.backend` ('transducer', 'whisper', or 'auto')
    and remains compatible with unit-test health mocks.
    """
    import urllib.parse
    ss_backend, sub_url = _subtitles_backend_and_url(cfg)
    http_candidates = []
    if sub_url and _external_http_stt_allowed(cfg, sub_url):
        http_candidates.append(sub_url)
    wake_port = read("whisper_port")
    if wake_port.isdigit() and _svc_active(WAKE_UNIT):
        http_candidates.append(f"http://127.0.0.1:{wake_port}/inference")

    def _valid_http(url):
        p = urllib.parse.urlsplit(url)
        return p.scheme in ("http", "https") and bool(p.hostname and p.port)

    def _http_info(url):
        if _stt_http_healthy is not _ORIG_STT_HTTP_HEALTHY:
            return {"_http_status": 200, "status": "ok", "streaming": False, "loaded": True} if _stt_http_healthy(url) else None
        info = _stt_http_health_info(url, timeout=0.25)
        if info and info.get("_http_status") == 200 and info.get("status") == "ok":
            return info
        return None

    def _transducer_info():
        if _stt_transducer_healthy is not _ORIG_STT_TRANSDUCER_HEALTHY:
            return {"streaming": True, "loaded": True} if _stt_transducer_healthy() else None
        return _stt_transducer_health_info()

    def _unix_info():
        if _stt_unix_healthy is not _ORIG_STT_UNIX_HEALTHY:
            return {"streaming": False, "loaded": True} if _stt_unix_healthy() else None
        return _stt_unix_health_info()

    def _pack(ep, info, default_streaming=False):
        if not ep:
            return {"endpoint": None, "streaming": False, "loaded": False}
        d = info if isinstance(info, dict) else {}
        return {
            "endpoint": ep,
            "streaming": bool(d.get("streaming", default_streaming)),
            "loaded": bool(d.get("loaded", True)),
        }

    if ss_backend == "transducer":
        # 1. Prefer an HTTP endpoint advertising streaming transducer support.
        whisper_fallback = None
        whisper_info = None
        for url in http_candidates:
            if not _valid_http(url):
                continue
            info = _stt_http_health_info(url, timeout=0.25)
            if info and info.get("_http_status") == 200 and info.get("status") == "ok":
                if info.get("streaming") is True:
                    return _pack(url, info, default_streaming=True)
                if whisper_fallback is None:
                    whisper_fallback, whisper_info = url, info
        # 2. Private authenticated Unix socket for streaming Transducer.
        t_info = _transducer_info()
        if t_info is not None:
            return _pack(stt_transducer_endpoint_url(), t_info, default_streaming=True)
        # 3. Shared Unix socket if running in streaming mode.
        u_info = _stt_unix_health_info()
        if u_info and u_info.get("streaming") is True:
            return _pack(stt_userspace_endpoint_url(), u_info, default_streaming=True)
        # 4. Graceful fallback to healthy Whisper backend so dictation stays working.
        if whisper_fallback:
            return _pack(whisper_fallback, whisper_info, default_streaming=False)
        if u_info is not None:
            return _pack(stt_userspace_endpoint_url(), u_info, default_streaming=False)
        return _pack(None, None)

    if ss_backend == "whisper":
        for url in http_candidates:
            if not _valid_http(url):
                continue
            info = _http_info(url)
            if info is not None:
                return _pack(url, info, default_streaming=False)
        u_info = _unix_info()
        if u_info is not None:
            return _pack(stt_userspace_endpoint_url(), u_info, default_streaming=False)
        return _pack(None, None)

    # Default 'auto': keep native/configured HTTP first, then streaming transducer, then faster-whisper.
    if sub_url and _external_http_stt_allowed(cfg, sub_url) and _valid_http(sub_url):
        info = _http_info(sub_url)
        if info is not None:
            return _pack(sub_url, info, default_streaming=bool(info.get("streaming", False)))
    t_info = _transducer_info()
    if t_info is not None:
        return _pack(stt_transducer_endpoint_url(), t_info, default_streaming=True)
    for url in http_candidates:
        if url == sub_url:
            continue
        if _valid_http(url):
            info = _http_info(url)
            if info is not None:
                return _pack(url, info, default_streaming=bool(info.get("streaming", False)))
    u_info = _unix_info()
    if u_info is not None:
        return _pack(stt_userspace_endpoint_url(), u_info, default_streaming=bool(u_info.get("streaming", False)))
    return _pack(None, None)


def subtitles_endpoint(cfg):
    """Return the URL for the warmest verified local STT server, or None.

    Honors `subtitles.backend`:
    - `'transducer'`: prefers a healthy streaming Transducer server (HTTP with
      `streaming: true`, or private Unix socket `stt-transducer.sock`), falling
      back gracefully to Whisper if no streaming Transducer server is running.
    - `'whisper'`: prefers `whisper-server` / `faster-whisper` and skips
      transducer-only sockets so users can pin Whisper explicitly.
    - `'auto'` (default): prefers configured/native HTTP STT when active, then
      streaming Transducer (`stt-transducer.sock`), then wake whisper, then
      user-space `faster-whisper` (`stt.sock`).
    """
    return subtitles_endpoint_info(cfg)["endpoint"]


_ORIG_SUBTITLES_ENDPOINT = subtitles_endpoint


class TransducerStreamClient:
    """Persistent HTTP/1.1 keep-alive client for incremental PCM streaming to `stt_server.py`.

    Sends only new 80-160 ms raw s16le PCM frames over a single TCP (`TCP_NODELAY`)
    or owner-only `0600` Unix domain socket connection — zero audio re-encoding,
    zero external dependencies.
    """

    def __init__(self, endpoint_url, *, timeout=4.0, token_path=None):
        self.url = str(endpoint_url or "").strip()
        self.timeout = max(0.5, float(timeout))
        self._token_path = token_path
        self._conn = None
        self._token = ""
        self.stream_id = ""
        self.hotwords_active = False
        self.two_pass = False

    def _connect(self):
        import http.client
        import socket
        import urllib.parse

        if self._conn is not None:
            return self._conn

        if self.url.startswith("unix://"):
            sock_path = self.url[len("unix://"):]
            if not _unix_socket_private(sock_path):
                raise OSError(f"Insecure or missing STT socket: {sock_path}")
            self._token = _read_stt_token(self._token_path or _token_path_for_unix_socket(sock_path))
            if not self._token:
                raise Problem("Missing local STT authentication token")

            class _UnixKeepAliveConn(http.client.HTTPConnection):
                def connect(self_c):
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(self_c.timeout)
                    s.connect(sock_path)
                    self_c.sock = s

            self._conn = _UnixKeepAliveConn("localhost", timeout=self.timeout)
            return self._conn

        p = urllib.parse.urlsplit(self.url)
        if p.scheme not in ("http", "https") or not p.hostname or not p.port:
            raise Problem(f"Invalid streaming STT URL: {self.url}")

        if p.scheme == "https":
            self._conn = http.client.HTTPSConnection(p.hostname, p.port, timeout=self.timeout)
        else:
            class _NoDelayHTTPConn(http.client.HTTPConnection):
                def connect(self_c):
                    super().connect()
                    try:
                        self_c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass

            self._conn = _NoDelayHTTPConn(p.hostname, p.port, timeout=self.timeout)
        return self._conn

    def _request_json(self, path, *, body=b"", content_type="application/octet-stream", keep_alive=True, timeout=None):
        import json
        conn = self._connect()
        eff_timeout = float(timeout) if timeout is not None else self.timeout
        conn.timeout = eff_timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(eff_timeout)
            except OSError:
                pass
        headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
            "Connection": "keep-alive" if keep_alive else "close",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except Exception:
            self.close()
            raise
        finally:
            if self._conn is not None and timeout is not None:
                self._conn.timeout = self.timeout
                if self._conn.sock is not None:
                    try:
                        self._conn.sock.settimeout(self.timeout)
                    except OSError:
                        pass
        if not keep_alive:
            self.close()
        if resp.status != 200:
            raise Problem(f"Streaming STT request {path} failed (HTTP {resp.status})")
        data = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        return data if isinstance(data, dict) else {}

    def start(self, *, sample_rate=RATE, hotwords=None, timeout=None):
        import json
        payload = {"sample_rate": int(sample_rate)}
        if hotwords:
            payload["hotwords"] = list(hotwords)
        body = json.dumps(payload).encode("utf-8")
        res = self._request_json(
            "/stream/start",
            body=body,
            content_type="application/json",
            keep_alive=True,
            timeout=timeout or max(self.timeout, 12.0),
        )
        sid = str(res.get("stream_id") or "").strip()
        if not sid:
            raise Problem("Streaming STT server did not return a stream_id")
        self.stream_id = sid
        self.hotwords_active = bool(res.get("hotwords_active", False))
        self.two_pass = bool(res.get("two_pass", False))
        return True

    def send_chunk(self, pcm_bytes):
        import urllib.parse
        if not self.stream_id:
            return ""
        q = urllib.parse.urlencode({"id": self.stream_id})
        res = self._request_json(
            f"/stream/chunk?{q}", body=bytes(pcm_bytes), content_type="application/octet-stream", keep_alive=True,
        )
        return str(res.get("text") or "").strip()

    def finish(self, pcm_bytes=b"", *, timeout=None):
        import urllib.parse
        if not self.stream_id:
            return ""
        sid = self.stream_id
        self.stream_id = ""
        q = urllib.parse.urlencode({"id": sid})
        res = self._request_json(
            f"/stream/finish?{q}",
            body=bytes(pcm_bytes or b""),
            content_type="application/octet-stream",
            keep_alive=False,
            timeout=timeout or max(self.timeout, 15.0),
        )
        return str(res.get("text") or "").strip()

    def cancel(self):
        import urllib.parse
        sid = self.stream_id
        self.stream_id = ""
        if not sid:
            self.close()
            return
        try:
            q = urllib.parse.urlencode({"id": sid})
            self._request_json(
                f"/stream/cancel?{q}", body=b"", content_type="application/octet-stream", keep_alive=False, timeout=1.0,
            )
        except Exception:
            pass
        finally:
            self.close()

    def close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


class _LocalHTTPClient:
    """Reusable HTTP/1.1 keep-alive connection for local Whisper `/inference` polls."""

    def __init__(self, url, timeout=4.0):
        import urllib.parse
        p = urllib.parse.urlsplit(str(url or ""))
        self.usable = (p.scheme == "http" and bool(p.hostname) and bool(p.port))
        self.host = p.hostname or ""
        self.port = p.port or 80
        self.path = (p.path or "/inference") + (f"?{p.query}" if p.query else "")
        self.timeout = max(0.5, float(timeout))
        self._conn = None

    def _connect(self, timeout):
        import http.client
        import socket
        if self._conn is not None:
            self._conn.timeout = timeout
            if self._conn.sock is not None:
                try:
                    self._conn.sock.settimeout(timeout)
                except OSError:
                    pass
            return self._conn

        class _NoDelayConn(http.client.HTTPConnection):
            def connect(self_c):
                super().connect()
                try:
                    self_c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass

        self._conn = _NoDelayConn(self.host, self.port, timeout=timeout)
        return self._conn

    def post(self, body, headers, *, timeout=None):
        import http.client
        eff_timeout = max(0.5, float(timeout if timeout is not None else self.timeout))
        req_headers = {**headers, "Content-Length": str(len(body)), "Connection": "keep-alive"}
        last_exc = None
        for attempt in range(2):
            conn = self._connect(eff_timeout)
            try:
                conn.request("POST", self.path, body=body, headers=req_headers)
                resp = conn.getresponse()
                raw = resp.read()
                if (resp.getheader("Connection") or "").strip().lower() == "close":
                    self.close()
                if resp.status != 200:
                    raise Problem(f"Local STT inference failed (HTTP {resp.status})")
                return raw
            except (OSError, http.client.HTTPException) as exc:
                self.close()
                last_exc = exc
                if attempt == 0:
                    continue
                raise
        raise last_exc  # pragma: no cover

    def close(self):
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def whisper_infer_url(url, pcm, hint="", timeout=4.0, pad_s=0.15, language="en",
                      temperature=0.0, temperature_inc=0.2, http_conn=None):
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
    fields = [("response_format", "json"), ("temperature", f"{float(temperature):.2f}".rstrip("0").rstrip(".") or "0.0")]
    if temperature_inc is not None and float(temperature_inc) > 0:
        fields.append(("temperature_inc", f"{float(temperature_inc):.2f}".rstrip("0").rstrip(".")))
    if language:
        fields.append(("language", str(language)))
    if hint:
        fields.append(("prompt", hint))
    body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n'.encode() for n, v in fields)
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
             "Content-Type: audio/wav\r\n\r\n").encode() + buf.getvalue() + f"\r\n--{mark}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={mark}"}
    if str(url or "").startswith("unix://"):
        sock_path = str(url)[len("unix://"):]
        tok = _read_stt_token(_token_path_for_unix_socket(sock_path))
        if not tok:
            raise Problem("Missing local STT authentication token")
        status, raw = _unix_http_request(
            sock_path, "POST", "/inference", body=body, headers=headers, timeout=timeout, token=tok,
        )
        if status != 200:
            raise Problem(f"Local STT inference failed (HTTP {status})")
        text = (json.loads(raw.decode("utf-8", errors="replace")).get("text") or "")
    elif http_conn is not None and getattr(http_conn, "usable", False):
        raw = http_conn.post(body, headers, timeout=timeout)
        text = (json.loads(raw.decode("utf-8", errors="replace")).get("text") or "")
    else:
        req = urllib.request.Request(url, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = json.load(r).get("text") or ""
    return " ".join(re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text).split())


_ORIG_WHISPER_INFER_URL = whisper_infer_url


def _find_stt_repetition_loop(text):
    """Detect Whisper autoregressive repetition loops (e.g. 'bit' x40 or 'I'm not sure' x40).

    Returns a dict with loop metadata for the earliest runaway consecutive n-gram
    loop (1-word repeated >=5 times, or 2..6-word phrase repeated >=4 times),
    or None when no loop is detected.
    """
    import re
    s = (text or "").strip()
    if not s:
        return None
    matches = list(re.finditer(r"[^\W_]+(?:'[^\W_]+)?", s))
    total = len(matches)
    if total < 5:
        return None
    words = [m.group(0).lower() for m in matches]
    i = 0
    while i < total:
        max_n = min(6, (total - i) // 4)
        for n in range(1, max_n + 1):
            min_reps = 5 if n == 1 else 4
            if i + n * min_reps > total:
                continue
            unit = words[i:i + n]
            reps = 1
            pos = i + n
            while pos + n <= total and words[pos:pos + n] == unit:
                reps += 1
                pos += n
            if reps >= min_reps:
                return {
                    "start_idx": i,
                    "end_idx": pos,
                    "start_char": matches[i].start(),
                    "end_char": matches[pos - 1].end(),
                    "first_unit_end_char": matches[i + n - 1].end(),
                    "unit_len": n,
                    "repeats": reps,
                    "total_words": total,
                }
        i += 1
    return None


def has_stt_repetition_loop(text):
    """True when `text` contains a Whisper runaway n-gram repetition loop."""
    return _find_stt_repetition_loop(text) is not None


def sanitize_stt_repetition(text):
    """Remove or collapse runaway Whisper repetition loops while preserving any real prefix."""
    s = " ".join((text or "").split())
    if not s:
        return ""
    for _ in range(4):
        loop = _find_stt_repetition_loop(s)
        if loop is None:
            break
        prefix_words = loop["start_idx"]
        suffix_words = loop["total_words"] - loop["end_idx"]
        if prefix_words < 2 and suffix_words < 2:
            return ""
        prefix = s[:loop["start_char"]].rstrip(" ,;:-")
        suffix = s[loop["end_char"]:].lstrip(" ,;:.!?-")
        # Keep a single copy only for a 1-word loop following real speech (e.g. "a little bit bit bit...");
        # drop runaway multi-word phrase loops (e.g. "I'm not sure" x40).
        kept = s[loop["start_char"]:loop["first_unit_end_char"]] if (loop["unit_len"] == 1 and prefix_words >= 2) else ""
        parts = [p for p in (prefix, kept, suffix) if p]
        s = " ".join(parts).strip()
    return s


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


def _split_pcm_chunks(pcm, *, rate=RATE, max_chunk_s=28.0, min_chunk_s=18.0):
    """Split long >30s 16 kHz mono s16le PCM on low-energy boundaries so finalize() never truncates."""
    bps = int(rate) * 2
    max_single = int(30.0 * bps)
    if len(pcm) <= max_single:
        return [pcm]
    min_b = int(min_chunk_s * bps)
    max_b = int(max_chunk_s * bps)
    step = int(0.20 * bps)
    chunks = []
    pos = 0
    total = len(pcm)
    while pos < total:
        rem = total - pos
        if rem <= max_single:
            chunks.append(pcm[pos:])
            break
        search_lo = pos + min_b
        search_hi = min(total - step, pos + max_b)
        best_cut = pos + max_b
        best_rms = float("inf")
        cursor = search_lo
        while cursor <= search_hi:
            rms = _pcm_rms(pcm[cursor:cursor + step])
            if rms < best_rms:
                best_rms = rms
                best_cut = cursor + step // 2
            cursor += step
        best_cut -= best_cut % 2
        if best_cut <= pos:
            best_cut = pos + max_b
        chunks.append(pcm[pos:best_cut])
        pos = best_cut
    return chunks


class LiveSubtitles:
    """Streams live partial transcripts while push-to-talk is active and optionally
    finalizes the transcript directly on the warm local STT server on key release.

    Uses adaptive RMS voice-activity detection, silence-capped PCM buffering with
    pre-roll, and pause-committed partial segments so silence never triggers
    redundant Whisper calls, sliding-window word erasure, or buffer eviction while
    `finalize()` still produces a crisp, complete transcript across all audio.
    """

    _SILENCE_CAP_S = 1.6
    _PREROLL_S = 0.32
    _INIT_TRANSIENT_FRAMES = 6  # ~120 ms initial guard against opening earcon bleed

    def __init__(self, cfg, session, emit_partials=True, defer_emit=False, *,
                 mode="fogg", emit_levels=False, hint_override=None, max_seconds=58,
                 on_partial=None, endpoint=None, streaming=None, loaded=None,
                 warming_cb=None, spark=None):
        import threading
        self.cfg, self.session, self.ss = cfg, session, subtitles_settings(cfg)
        self.emit_partials = bool(emit_partials)
        self.mode = str(mode or "fogg")
        self.emit_levels = bool(emit_levels)
        self.hint_override = hint_override
        self.max_seconds = max(30, int(max_seconds or 58))
        self.on_partial = on_partial
        self._init_endpoint = endpoint
        self._init_streaming = streaming
        self._init_loaded = loaded
        self._warming_cb = warming_cb
        self._external_spark = spark
        self.last_text = ""
        self.final_ok = False
        self._stop, self._lock = threading.Event(), threading.Lock()
        self._stop_reader = threading.Event()
        self._chunk_ready = threading.Event()
        self._emit_gate = threading.Event()
        if not defer_emit:
            self._emit_gate.set()
        self._pcm = bytearray()
        self._preroll = bytearray()
        self._total_bytes = self._last_inferred_total = self._last_ok_total = 0
        self._last_speech_total = 0
        self._silent_pcm_bytes = 0
        self._heard_voice = False
        self._noise_floor = None
        self._init_rms_frames = 0
        self._window_start_total = 0
        self._committed_text = ""
        self._used_sliding = False
        self._had_partial_loop = False
        self._proc = self._reader = self._worker = self._endpoint = None
        self._device = ""
        self._use_norm = False
        self._stream_gain = 1.0
        self._streaming_mode = False
        self._endpoint_loaded = True
        chunk_ms = max(60, min(400, int(self.ss.get("transducer_chunk_ms", 160))))
        fb = max(320 * 2, int(RATE * 2 * (chunk_ms / 1000.0)))
        self._stream_chunk_bytes = fb - (fb % 2)
        self._stream_pending = bytearray()
        self._stream_client = None
        self._stream_failed = False

    def enable_partials(self):
        """Allow partial subtitle updates to be sent to the overlay."""
        self._emit_gate.set()

    def alive(self):
        """True while the underlying parec capture process is still running."""
        proc = self._proc
        return bool(proc is not None and proc.poll() is None)

    def has_speech(self):
        """True once voice activity or a non-empty partial transcript has been observed."""
        with self._lock:
            return bool(self._heard_voice or (self.last_text or "").strip())

    def silence_seconds(self):
        """Seconds of continuous silence observed since the last voice activity."""
        with self._lock:
            if not self._heard_voice and not (self.last_text or "").strip():
                return 0.0
            return self._silent_pcm_bytes / float(RATE * 2)

    def speaking_now(self):
        """True while voice activity is currently active (with short hangover)."""
        with self._lock:
            return bool(self._heard_voice and self._silent_pcm_bytes < int(0.16 * RATE * 2))

    def start(self):
        import shutil
        import subprocess
        import threading
        if not shutil.which("parec"):
            return False
        want_stream = self.ss.get("backend") != "whisper"
        ep = self._init_endpoint
        streaming = self._init_streaming
        loaded = self._init_loaded
        if ep:
            if streaming is None and want_stream:
                if _endpoint_supports_streaming is not _ORIG_ENDPOINT_SUPPORTS_STREAMING:
                    streaming = bool(_endpoint_supports_streaming(ep, cfg=self.cfg, timeout=0.35))
                    if loaded is None:
                        loaded = True
                else:
                    info = _endpoint_health_info(ep, timeout=0.35)
                    streaming = bool(info and info.get("streaming") is True)
                    if loaded is None:
                        loaded = bool(info.get("loaded", True)) if isinstance(info, dict) else True
            else:
                streaming = bool(streaming) and want_stream
                if loaded is None:
                    loaded = True
        elif subtitles_endpoint is _ORIG_SUBTITLES_ENDPOINT:
            ep_info = subtitles_endpoint_info(self.cfg)
            ep = ep_info["endpoint"]
            streaming = bool(ep_info["streaming"]) and want_stream
            loaded = bool(ep_info["loaded"]) if loaded is None else bool(loaded)
        else:
            ep = subtitles_endpoint(self.cfg)
            if not ep:
                return False
            if want_stream and _endpoint_supports_streaming is not _ORIG_ENDPOINT_SUPPORTS_STREAMING:
                streaming = bool(_endpoint_supports_streaming(ep, cfg=self.cfg, timeout=0.35))
                if loaded is None:
                    loaded = True
            else:
                info = _endpoint_health_info(ep, timeout=0.35) if want_stream else None
                streaming = bool(info and info.get("streaming") is True)
                if loaded is None:
                    loaded = bool(info.get("loaded", True)) if isinstance(info, dict) else True
        if not ep:
            return False
        self._endpoint = ep
        self._streaming_mode = bool(streaming) and want_stream
        self._endpoint_loaded = True if loaded is None else bool(loaded)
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
        worker_target = self._infer_loop_streaming if self._streaming_mode else self._infer_loop
        self._worker = threading.Thread(target=worker_target, daemon=True)
        self._reader.start()
        self._worker.start()
        return True

    def _effective_hint(self):
        if self.hint_override is not None:
            return str(self.hint_override)
        return build_stt_hint(self.cfg, self.ss["hint"])

    def _chunk_is_loud(self, rms):
        """Adaptive RMS voice-activity detector that distinguishes speech from room noise.

        Guards the first ~120 ms (`_INIT_TRANSIENT_FRAMES`) so an opening earcon bleed
        transient cannot inflate `_noise_floor` and mask soft speech right after key-down.
        """
        min_rms = 0.00015 if self._use_norm else 0.0003
        in_init = self._init_rms_frames < self._INIT_TRANSIENT_FRAMES
        self._init_rms_frames += 1
        if rms < min_rms:
            if self._noise_floor is not None:
                self._noise_floor = max(min_rms, self._noise_floor * 0.78)
            return False
        cal_gate = 0.0005 if self._use_norm else 0.001
        init_floor_cap = 0.002 if self._use_norm else 0.004
        if self._noise_floor is None:
            if rms < cal_gate:
                # Very low non-zero signal on first chunk: allow initial pass, then track floor.
                self._noise_floor = rms
                return True
            self._noise_floor = min(init_floor_cap if in_init else 0.015, rms)
        else:
            if in_init:
                if rms < self._noise_floor:
                    self._noise_floor = max(min_rms, rms)
            else:
                rate = 0.22 if rms < self._noise_floor else 0.004
                self._noise_floor = max(min_rms, min(0.025, self._noise_floor + (rms - self._noise_floor) * rate))
        bar = max(min_rms * 2.0, self._noise_floor * 2.2)
        return rms > bar

    def _normalize_stream_chunk(self, pcm_bytes):
        """Smoothly boost quiet WebRTC AEC PCM chunks for streaming transducer without clipping or noise pumping."""
        import array
        if not self._use_norm or not pcm_bytes:
            return pcm_bytes
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return pcm_bytes
        arr = array.array("h")
        arr.frombytes(pcm_bytes[:usable])
        peak = max(abs(min(arr)), abs(max(arr)))
        peak_norm = peak / 32768.0
        if peak_norm < 0.0004:
            # Dead silence / quiet floor: decay gain gently toward unity without amplifying hiss.
            self._stream_gain = 1.0 + (self._stream_gain - 1.0) * 0.7
            return pcm_bytes
        desired = min(16.0, max(1.0, 0.35 / peak_norm))
        # Fast downward attack prevents clipping; smooth upward release avoids frame-edge clicks.
        if desired < self._stream_gain:
            gain = desired
        else:
            gain = self._stream_gain * 0.5 + desired * 0.5
        gain = min(gain, 0.90 / peak_norm)
        self._stream_gain = max(1.0, gain)
        if self._stream_gain <= 1.05:
            return pcm_bytes
        g = self._stream_gain
        scaled = array.array("h", (max(-32768, min(32767, int(x * g))) for x in arr))
        return scaled.tobytes()

    def _read_loop(self):
        size = 320 * 2
        bps = RATE * 2
        max_bytes = self.max_seconds * bps
        keep_bytes = max(bps * 10, max_bytes - 2 * bps)
        silence_cap_bytes = int(self._SILENCE_CAP_S * bps)
        preroll_bytes = int(self._PREROLL_S * bps)
        stdout = self._proc.stdout if self._proc else None
        owns_level_spark = False
        level_spark = None
        if self.emit_levels:
            if self._external_spark is not None:
                level_spark = self._external_spark
            else:
                level_spark = Spark()
                owns_level_spark = True
        level_buf = bytearray()
        level_chunk = 640 * 2  # ~40 ms at 16 kHz (~25 Hz level updates)
        try:
            while stdout is not None and not self._stop_reader.is_set():
                try:
                    data = stdout.read(size)
                except (OSError, ValueError):
                    break
                if not data:
                    break
                chunk_rms = _pcm_rms(data)
                notify_chunk = False
                with self._lock:
                    if self._streaming_mode:
                        self._stream_pending.extend(data)
                        if len(self._stream_pending) >= self._stream_chunk_bytes:
                            notify_chunk = True
                    is_loud = self._chunk_is_loud(chunk_rms)
                    if is_loud:
                        if self._preroll:
                            self._pcm.extend(self._preroll)
                            self._total_bytes += len(self._preroll)
                            self._preroll.clear()
                        self._pcm.extend(data)
                        self._total_bytes += len(data)
                        self._heard_voice = True
                        self._last_speech_total = self._total_bytes
                        self._silent_pcm_bytes = 0
                    else:
                        self._silent_pcm_bytes += len(data)
                        if self._silent_pcm_bytes <= silence_cap_bytes:
                            self._pcm.extend(data)
                            self._total_bytes += len(data)
                        else:
                            self._preroll.extend(data)
                            if len(self._preroll) > preroll_bytes:
                                del self._preroll[:len(self._preroll) - preroll_bytes]
                    if len(self._pcm) > max_bytes:
                        del self._pcm[:len(self._pcm) - keep_bytes]
                if notify_chunk:
                    self._chunk_ready.set()
                if level_spark is not None and self._emit_gate.is_set() and not self._stop.is_set():
                    level_buf.extend(data)
                    if len(level_buf) >= level_chunk:
                        rms = _pcm_rms(level_buf)
                        level_buf.clear()
                        level_spark.send({"state": "level", "rms": round(rms, 5)})
        finally:
            self._chunk_ready.set()
            if owns_level_spark and level_spark is not None:
                level_spark.close()

    def _infer_loop(self):
        url = self._endpoint
        interval_s = _effective_stt_interval_ms(self.ss, endpoint=url) / 1000.0
        bps = RATE * 2
        min_bytes = int(bps * (self.ss["min_audio_ms"] / 1000.0))
        flush_tail_bytes = int(bps * 0.25)
        commit_pause_bytes = int(bps * 0.55)
        commit_min_seg_bytes = int(bps * 1.8)
        live_max_seg_bytes = int(bps * 26.0)
        live_window_bytes = int(bps * 24.0)
        max_chars, hint, timeout_s = self.ss["max_chars"], self._effective_hint(), self.ss["timeout_s"]
        owns_spark = False
        spark = None
        if self.emit_partials:
            if self._external_spark is not None:
                spark = self._external_spark
            else:
                spark = Spark()
                owns_spark = True
        http_client = _LocalHTTPClient(url, timeout=timeout_s)
        http_conn = http_client if http_client.usable else None
        last_sent, last_total = "", 0
        seg_text = ""
        flushed_speech_total = 0
        try:
            while not self._stop.is_set() and read("recording") == self.session:
                t0, snap, snap_total, sliced_tail = time.monotonic(), None, 0, False
                seg_dur_s = 0.0
                with self._lock:
                    cur_total = self._total_bytes
                    pcm_len = len(self._pcm)
                    silent_bytes = self._silent_pcm_bytes
                    if pcm_len >= min_bytes:
                        # Commit a finished segment on a natural silence pause so we never
                        # re-transcribe already-spoken sentences during live partials.
                        if (seg_text
                                and self._last_speech_total > self._window_start_total
                                and silent_bytes >= commit_pause_bytes
                                and self._last_inferred_total >= self._last_speech_total
                                and (self._last_speech_total - self._window_start_total) >= commit_min_seg_bytes):
                            self._committed_text = (f"{self._committed_text} {seg_text}").strip()
                            self._window_start_total = max(self._window_start_total, cur_total - int(bps * 0.25))
                            seg_text = ""

                        # Run inference only while new speech arrived OR for a single trailing flush
                        # right after speech pauses; skip /inference completely during silence.
                        has_speech = self._last_speech_total > self._window_start_total
                        active_speech = has_speech and cur_total > last_total and silent_bytes <= flush_tail_bytes
                        needs_one_flush = (
                            has_speech
                            and not active_speech
                            and flushed_speech_total < self._last_speech_total
                            and self._last_ok_total < (self._last_speech_total + flush_tail_bytes)
                        )
                        if (active_speech or needs_one_flush) and (cur_total - self._window_start_total) >= min_bytes:
                            buf_start = cur_total - pcm_len
                            rel_start = max(0, self._window_start_total - buf_start)
                            seg_raw = self._pcm[rel_start:]
                            if len(seg_raw) >= min_bytes:
                                seg_dur_s = len(seg_raw) / float(bps)
                                if len(seg_raw) > live_max_seg_bytes:
                                    snap = bytes(seg_raw[-live_window_bytes:])
                                    sliced_tail = True
                                    self._used_sliding = True
                                else:
                                    snap = bytes(seg_raw)
                                snap_total = cur_total
                                last_total = cur_total
                                if needs_one_flush:
                                    flushed_speech_total = self._last_speech_total
                        elif cur_total > last_total:
                            last_total = cur_total
                if snap is not None:
                    infer_ok = False
                    try:
                        pcm_in = normalize_pcm(snap) if self._use_norm else snap
                        if http_conn is not None and whisper_infer_url is _ORIG_WHISPER_INFER_URL:
                            raw_text = whisper_infer_url(url, pcm_in, hint=hint, timeout=timeout_s, http_conn=http_conn)
                        else:
                            raw_text = whisper_infer_url(url, pcm_in, hint=hint, timeout=timeout_s)
                        if has_stt_repetition_loop(raw_text):
                            self._had_partial_loop = True
                            cleaned = sanitize_stt_repetition(raw_text)
                            cand = apply_vocabulary(self.cfg, cleaned) if cleaned else ""
                            # Never overwrite good live captions with a Whisper repetition loop.
                            text = "" if (not cand or (seg_text and len(cand) < len(seg_text))) else cand
                        else:
                            text = apply_vocabulary(self.cfg, raw_text)
                        infer_ok = True
                    except Exception:
                        text = ""
                    if self._stop.is_set() or read("recording") != self.session:
                        break
                    if infer_ok:
                        self._last_ok_total = snap_total
                    if text:
                        if sliced_tail:
                            combined = (f"{self._committed_text} … {text}").strip() if self._committed_text else f"… {text}"
                        else:
                            seg_text = text
                            combined = (f"{self._committed_text} {seg_text}").strip() if self._committed_text else seg_text
                        self.last_text, self._last_inferred_total = combined, snap_total
                if spark is not None and self._emit_gate.is_set() and self.last_text:
                    msg = partial_overlay_msg(self.last_text, max_chars, mode=self.mode)
                    sent_key = (msg["text"], msg.get("full_text", ""))
                    if sent_key != last_sent:
                        last_sent = sent_key
                        spark.send(msg)
                # Keep short commands super snappy (1x cadence); gently pace long dictations
                # so Whisper isn't invoked 5x/sec over sustained multi-sentence speech.
                eff_interval = interval_s
                if interval_s >= 0.12:
                    if seg_dur_s >= 5.0:
                        eff_interval = min(0.55, interval_s * 2.8)
                    elif seg_dur_s >= 2.2:
                        eff_interval = min(0.40, interval_s * 2.0)
                wait_s = 0.02 if (self.last_text and not self._emit_gate.is_set()) else max(0.02, eff_interval - (time.monotonic() - t0))
                self._stop.wait(wait_s)
        finally:
            http_client.close()
            if owns_spark and spark is not None:
                spark.close()

    def _infer_loop_streaming(self):
        """True incremental PCM streaming loop for sherpa-onnx Transducer servers.

        Event-driven chunk pump over a single persistent HTTP/1.1 keep-alive socket
        so words lock in left-to-right with zero polling jitter or audio re-encoding.
        """
        url = self._endpoint
        frame_bytes = self._stream_chunk_bytes
        max_chars = self.ss["max_chars"]
        timeout_s = max(4.0, float(self.ss["timeout_s"]))
        start_timeout = max(12.0, timeout_s)
        hotwords = build_stt_hotwords(self.cfg)
        owns_spark = False
        if self._external_spark is not None:
            spark = self._external_spark
        elif self.emit_partials:
            spark = Spark()
            owns_spark = True
        else:
            spark = None
        last_sent = ""
        client = TransducerStreamClient(url, timeout=timeout_s)
        notified_warming = False
        if self._endpoint_loaded is False and callable(self._warming_cb):
            try:
                self._warming_cb(True)
                notified_warming = True
            except Exception:
                notified_warming = False
        try:
            client.start(sample_rate=RATE, hotwords=hotwords, timeout=start_timeout)
            with self._lock:
                self._stream_client = client
        except Exception:
            client.close()
            with self._lock:
                self._stream_failed = True
                self._streaming_mode = False
            if owns_spark and spark is not None:
                spark.close()
            self._infer_loop()
            return
        finally:
            if notified_warming:
                try:
                    self._warming_cb(False)
                except Exception:
                    pass

        try:
            last_change_t = 0.0
            settled_sent = ""
            live_cursor_active = False
            bubble_fallback = False
            while not self._stop.is_set() and read("recording") == self.session:
                chunk = b""
                with self._lock:
                    if len(self._stream_pending) >= frame_bytes:
                        chunk = bytes(self._stream_pending)
                        self._stream_pending.clear()
                    self._chunk_ready.clear()
                text_updated = False
                if chunk:
                    try:
                        pcm_in = self._normalize_stream_chunk(chunk) if self._use_norm else chunk
                        raw_text = client.send_chunk(pcm_in)
                        if raw_text:
                            text = apply_vocabulary(self.cfg, raw_text)
                            with self._lock:
                                if text != self.last_text:
                                    self.last_text = text
                                    last_change_t = time.monotonic()
                                    text_updated = True
                                self._last_inferred_total = self._total_bytes
                                self._last_ok_total = self._total_bytes
                    except Exception:
                        with self._lock:
                            self._stream_failed = True
                        break
                cur_text = self.last_text
                if callable(self.on_partial) and cur_text and not bubble_fallback:
                    is_settled = (
                        not text_updated
                        and cur_text != settled_sent
                        and last_change_t > 0.0
                        and (time.monotonic() - last_change_t) >= 0.45
                    )
                    if text_updated or is_settled or not live_cursor_active:
                        try:
                            res = self.on_partial(cur_text, settled=is_settled)
                        except Exception:
                            res = False
                        if res is False:
                            bubble_fallback = True
                            live_cursor_active = False
                            if spark is None:
                                spark = self._external_spark if self._external_spark is not None else Spark()
                                owns_spark = spark is not self._external_spark
                        else:
                            live_cursor_active = True
                            if is_settled:
                                settled_sent = cur_text
                if spark is not None and self._emit_gate.is_set() and cur_text:
                    if live_cursor_active:
                        if last_sent:
                            last_sent = ""
                            clear_msg = {"state": "partial", "text": ""}
                            if self.mode == "dictate":
                                clear_msg["mode"] = "dictate"
                            spark.send(clear_msg)
                    elif self.emit_partials or bubble_fallback:
                        msg = partial_overlay_msg(cur_text, max_chars, mode=self.mode)
                        sent_key = (msg["text"], msg.get("full_text", ""))
                        if sent_key != last_sent:
                            last_sent = sent_key
                            spark.send(msg)
                if self._stop.is_set():
                    break
                with self._lock:
                    has_more = len(self._stream_pending) >= frame_bytes
                if has_more:
                    continue
                wait_t = 0.15
                if (
                    callable(self.on_partial)
                    and not bubble_fallback
                    and cur_text
                    and cur_text != settled_sent
                    and last_change_t > 0.0
                ):
                    wait_t = max(0.01, min(0.15, 0.45 - (time.monotonic() - last_change_t)))
                self._chunk_ready.wait(wait_t)
        finally:
            if owns_spark and spark is not None:
                spark.close()

    def stop(self, *, cancel_stream=True):
        self._stop.set()
        self._chunk_ready.set()
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
        # Let _read_loop cleanly drain any remaining PCM buffered in parec's pipe until EOF
        # before closing stdout, so the final 20-40 ms of speech are never truncated.
        if self._reader is not None:
            self._reader.join(timeout=0.2)
        self._stop_reader.set()
        if proc is not None:
            try:
                if proc.stdout:
                    proc.stdout.close()
                proc.wait(timeout=0.2)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
        if self._reader is not None and self._reader.is_alive():
            self._reader.join(timeout=0.3)
        if self._worker is not None:
            self._worker.join(timeout=0.5)
        if cancel_stream:
            with self._lock:
                client, self._stream_client = self._stream_client, None
            if client is not None:
                client.cancel()
        return self.last_text

    def finalize(self):
        """Stop capture and return a crisp final streamed transcript via the warm local STT server."""
        self.final_ok = False
        self.stop(cancel_stream=False)
        if not self._endpoint:
            return ""
        url = self._endpoint
        bps = RATE * 2
        min_bytes = int(bps * (self.ss["min_audio_ms"] / 1000.0))

        with self._lock:
            client, self._stream_client = self._stream_client, None
            trailing = bytes(self._stream_pending)
            self._stream_pending.clear()
            stream_ok = bool(self._streaming_mode and client is not None and not self._stream_failed)
            snap, total = bytes(self._pcm), self._total_bytes
            silent_bytes = self._silent_pcm_bytes
            last_speech_total = self._last_speech_total

        if stream_ok:
            try:
                final_timeout = max(15.0, float(self.ss["timeout_s"]))
                trailing_in = self._normalize_stream_chunk(trailing) if (self._use_norm and trailing) else trailing
                raw_final = client.finish(trailing_in, timeout=final_timeout)
                final_text = apply_vocabulary(self.cfg, raw_final).strip() if raw_final else ""
                self.final_ok = True
                if final_text:
                    self.last_text, self._last_inferred_total = final_text, total
                    return final_text
                return ""
            except Exception:
                client.close()
                # Fall through to one-shot Whisper/HTTP fallback over captured PCM.
        elif client is not None:
            client.cancel()

        preview_cap = 30 * bps
        silence_rms = 0.00015 if self._use_norm else 0.0003
        if len(snap) < min_bytes:
            return self.last_text
        # Reuse the freshest live partial only when it covered the entire buffer from 0 with no sliding/commit split or repetition loop.
        full_buffer_partial = (
            len(snap) <= preview_cap
            and self._window_start_total == 0
            and not self._used_sliding
            and not self._had_partial_loop
            and not has_stt_repetition_loop(self.last_text)
        )
        if full_buffer_partial and self.last_text:
            gap = total - self._last_inferred_total
            trailing_silent = (
                gap > 0
                and last_speech_total > 0
                and self._last_inferred_total >= last_speech_total
                and (silent_bytes >= int(bps * 0.20) or _pcm_rms(snap[-min(len(snap), gap):]) < silence_rms)
            )
            if gap <= int(bps * 0.08) or trailing_silent:
                self.final_ok = True
                return apply_vocabulary(self.cfg, self.last_text)
        if (full_buffer_partial and not self.last_text
                and self._last_ok_total > 0 and (total - self._last_ok_total) <= int(bps * 0.08)):
            self.final_ok = True
            return ""
        chunks = _split_pcm_chunks(snap)
        hint = self._effective_hint()
        parts = []
        any_ok = False
        try:
            for chunk in chunks:
                final_timeout = max(15.0, float(self.ss["timeout_s"]), min(45.0, 4.0 + len(chunk) / bps * 0.6))
                pcm_in = normalize_pcm(chunk) if self._use_norm else chunk
                raw_piece = whisper_infer_url(url, pcm_in, hint=hint, timeout=final_timeout)
                if has_stt_repetition_loop(raw_piece):
                    # Client-side temperature-fallback retry in case the server still looped.
                    try:
                        retry_piece = whisper_infer_url(
                            url, pcm_in, hint=hint, timeout=final_timeout,
                            temperature=0.4, temperature_inc=0.2,
                        )
                        if retry_piece and not has_stt_repetition_loop(retry_piece):
                            raw_piece = retry_piece
                        else:
                            raw_piece = sanitize_stt_repetition(retry_piece or raw_piece)
                    except Exception:
                        raw_piece = sanitize_stt_repetition(raw_piece)
                piece = apply_vocabulary(self.cfg, raw_piece) if raw_piece else ""
                any_ok = True
                if piece:
                    parts.append(piece)
            if any_ok:
                self.final_ok = True
                text = " ".join(parts).strip()
                if text:
                    self.last_text, self._last_inferred_total = text, total
                    return text
                return ""
        except Exception:
            pass
        fallback = sanitize_stt_repetition(self.last_text) if self.last_text else ""
        return apply_vocabulary(self.cfg, fallback) if fallback else ""


def _stt_unit_path():
    return _unit_path(STT_UNIT)


STT_UV_PACKAGES = (
    "faster-whisper==1.2.1",
    "numpy==2.2.6",
)
STT_DEFAULT_USERSPACE_MODEL = "base.en"
STT_AUTO_RETRY_COOLDOWN_S = 300


def stt_userspace_venv_dir():
    return os.path.join(DATA_DIR, "stt-venv")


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


def _unix_socket_connectable(sock_path, timeout=0.25):
    import socket
    if not _unix_socket_private(sock_path):
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def stt_userspace_running():
    return _stt_unix_healthy()


def stop_userspace_stt():
    """Stop our private user-space STT server via authenticated `/shutdown`.

    Serialized with `start_userspace_stt()` on `RUN/stt_start`. Retains the socket
    and token files unless shutdown is confirmed (or no listener is active).
    """
    _ensure_private_run_dir()
    sock_path = _stt_unix_socket_path()
    tok_path = _stt_token_path()
    with locked("stt_start", wait=True):
        if not os.path.lexists(sock_path):
            # Serialized under `stt_start`, no startup is running and no socket exists.
            try:
                if os.path.lexists(tok_path):
                    os.unlink(tok_path)
            except OSError:
                pass
            return False

        stopped = False
        tok = _read_stt_token()
        if tok and _unix_socket_private(sock_path):
            try:
                status, _ = _unix_http_request(sock_path, "POST", "/shutdown", timeout=1.5, token=tok)
                if status == 200:
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline and _unix_socket_connectable(sock_path):
                        time.sleep(0.05)
                    stopped = not _unix_socket_connectable(sock_path)
            except OSError:
                pass

        # Retain control credentials if a live server is still listening (fail closed).
        if _unix_socket_connectable(sock_path):
            return False

        for path in (sock_path, tok_path):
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


def _python_minor_version(exe):
    """Return (major, minor) for a Python executable, or None if unavailable."""
    import subprocess
    try:
        if os.path.realpath(exe) == os.path.realpath(sys.executable):
            return (sys.version_info.major, sys.version_info.minor)
    except OSError:
        pass
    try:
        r = subprocess.run(
            [exe, "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"],
            capture_output=True, text=True, timeout=2.0,
        )
        if r.returncode == 0:
            parts = r.stdout.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                return (int(parts[0]), int(parts[1]))
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _find_compatible_python(min_minor=11, max_minor=13):
    """Return (exe_path, (major, minor)) for a wheel-compatible Python (3.11-3.13),
    or (None, highest_seen_version) if only incompatible versions (e.g. Python 3.14+) exist."""
    import shutil
    candidates = []
    seen = set()
    for name in ("python3.12", "python3.11", "python3.13", "python3"):
        p = shutil.which(name)
        if p:
            real = os.path.realpath(p)
            if real not in seen:
                seen.add(real)
                candidates.append(p)
    if sys.executable:
        real = os.path.realpath(sys.executable)
        if real not in seen:
            seen.add(real)
            candidates.append(sys.executable)
    fallback_ver = None
    for exe in candidates:
        ver = _python_minor_version(exe)
        if ver is None:
            continue
        if ver[0] == 3 and min_minor <= ver[1] <= max_minor:
            return exe, ver
        if fallback_ver is None:
            fallback_ver = ver
    return None, fallback_ver


def _python_compat_error(component, ver, *, uv_failed=False):
    ver_txt = f"Python {ver[0]}.{ver[1]}" if ver else "the system Python"
    if uv_failed:
        return (
            f"Could not download Python 3.12 via uv and {ver_txt} is not yet supported for {component}. "
            "Check your internet connection and retry, or install python312."
        )
    return (
        f"{ver_txt} is not yet supported for {component} wheels and 'uv' is not installed. "
        "Install uv (`sudo pacman -S uv`) so Fogg can provision Python 3.12 automatically, or install python312."
    )


def install_userspace_stt():
    """Provision pinned local faster-whisper runtime in ~/.local/share/fogg/stt-venv (zero sudo).

    Records readiness ONLY after `faster_whisper` and `numpy` actually import cleanly.
    """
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
            try:
                _run_userspace_stt_step(
                    [uv_bin, "venv", "--python", "3.12", venv_dir],
                    "Could not create local STT runtime",
                    stage="venv", label="Preparing local Whisper runtime…",
                    pct_start=6, pct_end=22,
                )
            except Problem as uv_exc:
                py_exe, seen_ver = _find_compatible_python()
                if py_exe:
                    _run_userspace_stt_step(
                        [py_exe, "-m", "venv", venv_dir],
                        "Could not create local STT runtime",
                        stage="venv", label="Preparing local Whisper runtime…",
                        pct_start=6, pct_end=22,
                    )
                elif seen_ver and seen_ver >= (3, 14):
                    raise Problem(_python_compat_error("local Whisper", seen_ver, uv_failed=True)) from uv_exc
                else:
                    raise
        else:
            py_exe, seen_ver = _find_compatible_python()
            if not py_exe:
                if seen_ver and seen_ver >= (3, 14):
                    raise Problem(_python_compat_error("local Whisper", seen_ver, uv_failed=False))
                py_exe = sys.executable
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

    with locked("stt_start", wait=True):
        if _stt_unix_healthy(sock_path):
            return stt_userspace_endpoint_url()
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
        spk_model = speaker_model_path(cfg)
        if _is_regular_speaker_model_file(spk_model):
            argv.extend(["--speaker-model", spk_model])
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

        deadline = time.monotonic() + max(5.0, float(wait_s))
        while time.monotonic() < deadline:
            if _stt_unix_healthy(sock_path):
                return stt_userspace_endpoint_url()
            if proc.poll() is not None:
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
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
        if proc.poll() is not None:
            for p in (sock_path, token_path):
                try:
                    if os.path.lexists(p):
                        os.unlink(p)
                except OSError:
                    pass
        raise Problem("Local STT server timed out starting up")


def _transducer_wants_final(ss):
    raw = str((ss or {}).get("transducer_final_spec") or "off").strip().lower()
    return raw not in ("", "off", "none", "false", "disabled")


def _transducer_ready_to_start(ss):
    return bool(
        stt_transducer_installed()
        and _is_valid_transducer_dir((ss or {}).get("transducer_model") or "")
        and (
            not _transducer_wants_final(ss)
            or _is_valid_transducer_dir((ss or {}).get("transducer_final_model") or "")
        )
    )


def _effective_stt_backend(ss):
    import shutil
    b = str((ss or {}).get("backend") or "auto").strip().lower()
    if b == "transducer":
        return "transducer"
    if b == "whisper":
        return "whisper"
    return "whisper" if shutil.which("whisper-server") else "transducer"


def _stt_ready_to_start(ss):
    import shutil
    eff = _effective_stt_backend(ss)
    if eff == "transducer":
        if _transducer_ready_to_start(ss):
            return True
        return str((ss or {}).get("backend") or "auto").strip().lower() == "auto" and stt_userspace_installed()
    return bool(
        (shutil.which("whisper-server") and os.path.exists((ss or {}).get("model") or ""))
        or stt_userspace_installed()
    )


def ensure_stt_ready(cfg):
    """Ensure a local STT endpoint is ready — automatic setup always uses the private authenticated Unix socket."""
    ep = subtitles_endpoint(cfg)
    if ep:
        _write_stt_install_progress(False, 100, stage="ready", label="Local speech ready")
        return ep
    ss = subtitles_settings(cfg)
    if ss["backend"] != "transducer" and _svc_active(STT_UNIT):
        # Native systemd STT unit is active (e.g. briefly warming up or restarting):
        # do not spawn a duplicate CPU faster-whisper fallback alongside it.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            ep = subtitles_endpoint(cfg)
            if ep:
                _write_stt_install_progress(False, 100, stage="ready", label="Local Whisper ready")
                return ep
            time.sleep(0.2)
        return subtitles_endpoint(cfg)
    with locked("stt_ensure", wait=False) as lk:
        if not lk.held:
            return subtitles_endpoint(cfg)
        ep = subtitles_endpoint(cfg)
        if ep:
            return ep
        try:
            want_transducer = (
                ss["backend"] == "transducer"
                or (
                    ss["backend"] == "auto"
                    and _effective_stt_backend(ss) == "transducer"
                    and not stt_userspace_installed()
                )
            )
            if want_transducer:
                want_final = _transducer_wants_final(ss)
                need_install = not _transducer_ready_to_start(ss)
                if need_install:
                    prep_lbl = "Preparing 2-pass streaming STT…" if want_final else "Preparing streaming STT…"
                    _write_stt_install_progress(True, 4, stage="starting", label=prep_lbl)
                    install_transducer_stt(cfg, download_models=True)
                load_lbl = "Loading Kroko + Parakeet-TDT…" if want_final else "Loading streaming STT…"
                _write_stt_install_progress(True, 80, stage="model", label=load_lbl)
                ep = start_transducer_stt(cfg, wait_s=90.0)
                _write_stt_install_progress(False, 100, stage="ready", label="Local streaming STT ready")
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


def _stt_stopped_marker_path():
    return os.path.join(STATE_DIR, "stt_stopped")


def stt_explicitly_stopped():
    return os.path.isfile(_stt_stopped_marker_path())


def set_stt_explicitly_stopped(stopped):
    marker = _stt_stopped_marker_path()
    if stopped:
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("1\n")
        except OSError:
            pass
    else:
        try:
            if os.path.lexists(marker):
                os.unlink(marker)
        except OSError:
            pass


def ensure_stt_ready_background(cfg, *, allow_dev=False, force=False):
    """Non-blocking background trigger for zero-setup user-space STT provisioning."""
    import subprocess
    if IS_DEV_SANDBOX and not allow_dev:
        return False
    if force:
        set_stt_explicitly_stopped(False)
    elif stt_explicitly_stopped():
        return False
    if subtitles_endpoint(cfg):
        return False
    if _svc_active(STT_UNIT):
        return False
    prog = read_stt_install_progress()
    if prog.get("active"):
        return False
    if not force and prog.get("error") and (time.time() - int(prog.get("updated_at") or 0)) < STT_AUTO_RETRY_COOLDOWN_S:
        return False
    fogg_bin = os.path.join(HERE, "fogg")
    if not os.path.isfile(fogg_bin):
        return False
    _ensure_private_run_dir()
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
        bg_backend, _ = _subtitles_backend_and_url(cfg)
        _write_stt_install_progress(
            True, 3, stage="starting",
            label="Preparing local Whisper…" if bg_backend == "whisper" else "Preparing local speech recognition…",
            pid=proc.pid,
        )
        return True
    except OSError:
        return False


def _transducer_server_argv(cfg):
    import shlex
    ss = subtitles_settings(cfg)
    py_path = stt_transducer_python()
    server_script = os.path.realpath(stt_userspace_server_script())
    if not os.path.isfile(py_path):
        raise Problem("Streaming Transducer runtime is not installed (run `fogg subtitles install transducer`)")
    if not _is_valid_transducer_dir(ss["transducer_model"]):
        raise Problem(f"No streaming Transducer model at {ss['transducer_model']}")
    threads = ss["threads"] if ss["threads"] > 0 else min(4, max(2, (os.cpu_count() or 4) // 2))
    argv = [
        py_path, server_script,
        "--backend", "transducer",
        "--host", ss["host"],
        "--port", str(ss["port"]),
        "--model-dir", ss["transducer_model"],
        "--provider", "cpu",
        "--threads", str(threads),
        "--hotwords-score", str(ss["hotwords_score"]),
        "--config", user_config_path(create=False),
        "--log-file", os.path.join(STATE_DIR, "models.log"),
    ]
    if ss["transducer_punct_model"]:
        argv.extend(["--punct-dir", ss["transducer_punct_model"]])
    if ss["transducer_final_model"]:
        if not _is_valid_transducer_dir(ss["transducer_final_model"]):
            raise Problem(f"No 2-pass Transducer final model at {ss['transducer_final_model']}")
        argv.extend(["--final-model-dir", ss["transducer_final_model"]])
    spk_model = speaker_model_path(cfg)
    if _is_regular_speaker_model_file(spk_model):
        argv.extend(["--speaker-model", spk_model])
    return argv, shlex.join(argv)


def _stt_server_argv(cfg):
    import shlex
    import shutil
    ss = subtitles_settings(cfg)
    if ss["backend"] == "transducer":
        return _transducer_server_argv(cfg)
    bin_path = shutil.which("whisper-server")
    if not bin_path:
        raise Problem("whisper-server is not installed")
    if not os.path.exists(ss["model"]):
        raise Problem(f"No speech model at {ss['model']}")
    is_auto_model = ss.get("model_spec", "").lower() in ("", "auto")
    use_gpu = ss["gpu"]
    threads = ss["threads"]
    has_backend = has_ggml_gpu_backend()
    if use_gpu and ((is_auto_model and detect_gpu_vram_mb() == 0) or not has_backend):
        use_gpu = False
        if threads <= 0:
            threads = min(8, max(2, (os.cpu_count() or 4) // 2))
    whisper_argv = _whisper_server_argv(
        bin_path, ss["host"], ss["port"], ss["model"],
        use_gpu, threads, ss["vad_model"], ss["vad_threshold"],
    )
    proxy_script = stt_userspace_server_script()
    if os.path.isfile(proxy_script):
        py_bin = shutil.which("python3") or sys.executable or "/usr/bin/python3"
        argv = [
            py_bin, proxy_script,
            "--proxy-whisper",
            "--host", ss["host"],
            "--port", str(ss["port"]),
            "--config", user_config_path(create=False),
            "--log-file", os.path.join(STATE_DIR, "models.log"),
        ]
        spk_model = speaker_model_path(cfg)
        if _is_regular_speaker_model_file(spk_model):
            argv.extend(["--speaker-model", spk_model])
        argv.extend(["--", *whisper_argv])
    else:
        argv = whisper_argv
    return argv, shlex.join(argv)


def _stt_hw_summary(ss, *, info=None):
    import shutil
    if info and info.get("streaming"):
        t_model = str(info.get("model") or os.path.basename(ss.get("transducer_model") or "") or "streaming transducer")
        f_model = str(
            info.get("final_model")
            or (os.path.basename(ss["transducer_final_model"]) if ss.get("transducer_final_model") else "")
        )
        prov = str(info.get("provider") or "cpu").upper()
        if info.get("two_pass") and f_model:
            return f"2-pass {t_model} -> {f_model} · {prov}"
        return f"{t_model}, streaming Transducer · {prov}"
    if info and info.get("backend") == "faster-whisper":
        us_model = str(info.get("model") or "faster-whisper")
        return f"{us_model}, user-space · CPU (faster-whisper)"
    is_transducer = (
        ss.get("backend") == "transducer"
        or (ss.get("backend") == "auto" and not shutil.which("whisper-server") and _transducer_ready_to_start(ss))
    )
    if is_transducer:
        t_model = os.path.basename(ss.get("transducer_model") or "") or "streaming transducer"
        f_model = os.path.basename(ss.get("transducer_final_model") or "") if ss.get("transducer_final_model") else ""
        threads = ss.get("threads") or min(4, max(2, (os.cpu_count() or 4) // 2))
        if f_model:
            return f"2-pass {t_model} -> {f_model}, CPU ({threads} threads)"
        return f"{t_model}, streaming Transducer · CPU ({threads} threads)"
    vram = detect_gpu_vram_mb()
    is_auto = ss.get("model_spec", "").lower() in ("", "auto")
    has_backend = has_ggml_gpu_backend()
    use_gpu = ss["gpu"] and has_backend and not (is_auto and vram == 0)
    if use_gpu:
        hw = f"GPU {round(vram / 1024)} GB" if vram >= 1024 else "GPU"
    else:
        threads = ss["threads"] or min(8, max(2, (os.cpu_count() or 4) // 2))
        hw = f"CPU ({threads} threads)"
    tag = "auto · " if is_auto else ""
    return f"{os.path.basename(ss['model'])}, {tag}{hw}"


def install_stt(cfg, *, model_name="", start=True):
    """Install whisper-cpp (+ ggml-vulkan on GPU PCs with a HW Vulkan ICD), download a
    hardware-matched Whisper model, and start fogg-stt."""
    import shutil
    ss = subtitles_settings(cfg)
    if not shutil.which("whisper-server"):
        print("Installing whisper-cpp…", flush=True)
        _install_arch_package("whisper-cpp", title="Install whisper-cpp")
        if not shutil.which("whisper-server"):
            raise Problem("whisper-server is still not found after installing whisper-cpp")

    # Arch `whisper-cpp` ships CPU-only ggml; install `ggml-vulkan` (~41 MiB, works on
    # NVIDIA, AMD, Intel, Apple Silicon, and Qualcomm) when a real hardware Vulkan ICD exists.
    if ss["gpu"] and detect_gpu_vram_mb() > 0 and not has_ggml_gpu_backend() and detect_hw_vulkan_icds():
        print("Installing ggml-vulkan GPU backend…", flush=True)
        try:
            _install_arch_package("ggml-vulkan", title="Install ggml-vulkan GPU backend")
        except Problem as exc:
            print(f"Skipping ggml-vulkan ({exc}); continuing with CPU Whisper.", flush=True)

    # Re-resolve settings after package install so model choice matches installed ggml backends.
    ss = subtitles_settings(cfg)
    models_dir = os.path.expanduser("~/.local/share/fogg/models")
    os.makedirs(models_dir, exist_ok=True)
    need_model = bool(model_name) or (not os.path.exists(ss["model"]))
    if need_model:
        fname = str(model_name or "").strip()
        if not fname:
            fname, _ = recommended_stt_model(gpu=stt_gpu_ready(ss["gpu"]))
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


STT_TRANSDUCER_UV_PACKAGES = (
    "sherpa-onnx==2.0.4",
    "numpy==2.2.6",
)
STT_TRANSDUCER_DEFAULT_ARCHIVE = "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06.tar.bz2"
STT_TRANSDUCER_DEFAULT_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    + STT_TRANSDUCER_DEFAULT_ARCHIVE
)
STT_TRANSDUCER_DEFAULT_SHA256 = "c8676e5ff9ac2a85296e53ee0fd4d5fb1db6770e7a7647166eeafe349ade6834"
STT_TRANSDUCER_PUNCT_ARCHIVE = "sherpa-onnx-online-punct-en-2024-08-06.tar.bz2"
STT_TRANSDUCER_PUNCT_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/"
    + STT_TRANSDUCER_PUNCT_ARCHIVE
)
STT_TRANSDUCER_PUNCT_SHA256 = "9f5e5a72c7d2829635bd074fce92b6bbd5b78da8a52e7ad8ed1be933f366b99d"
STT_TRANSDUCER_FINAL_ARCHIVE = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"
STT_TRANSDUCER_FINAL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    + STT_TRANSDUCER_FINAL_ARCHIVE
)
STT_TRANSDUCER_FINAL_SHA256 = "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714"


def stt_transducer_venv_dir():
    return os.path.join(DATA_DIR, "stt-transducer-venv")


def stt_transducer_python():
    return os.path.join(stt_transducer_venv_dir(), "bin", "python")


def stt_transducer_ready_marker():
    return os.path.join(stt_transducer_venv_dir(), ".fogg-transducer-ready.json")


def stt_transducer_installed():
    if not (os.path.isfile(stt_userspace_server_script()) and os.path.isfile(stt_transducer_python())):
        return False
    marker = _read_json(stt_transducer_ready_marker(), default={})
    return isinstance(marker, dict) and marker.get("packages") == list(STT_TRANSDUCER_UV_PACKAGES)


def stt_transducer_running():
    return _stt_transducer_healthy()


def _download_and_extract_tar_bz2(url, dest_parent, expected_dir_name, *, label="", sha256=""):
    import shutil
    import tarfile
    import tempfile
    if (
        not expected_dir_name
        or "/" in expected_dir_name
        or "\\" in expected_dir_name
        or "\x00" in expected_dir_name
        or expected_dir_name in (".", "..")
    ):
        raise Problem(f"Invalid archive destination directory: {expected_dir_name!r}")
    os.makedirs(dest_parent, exist_ok=True)
    target_dir = os.path.join(dest_parent, expected_dir_name)
    if os.path.islink(target_dir):
        raise Problem(f"Unsafe symlink at archive destination: {target_dir}")
    if os.path.isdir(target_dir):
        return target_dir
    stage_dir = tempfile.mkdtemp(prefix=f".extract-{expected_dir_name}-", dir=dest_parent)
    archive_name = os.path.basename(str(url or "").split("?", 1)[0]) or "archive.tar.bz2"
    archive_path = os.path.join(stage_dir, f".download-{archive_name}")
    extract_dir = os.path.join(stage_dir, "root")
    try:
        os.makedirs(extract_dir, mode=0o700, exist_ok=True)
        dl_kwargs = {"label": label or archive_name}
        if sha256:
            dl_kwargs["sha256"] = sha256
        _download_file(url, archive_path, **dl_kwargs)
        try:
            with tarfile.open(archive_path, "r:bz2") as tf:
                stage_real = os.path.realpath(extract_dir)
                members = tf.getmembers()
                for member in members:
                    if (
                        member.issym()
                        or member.islnk()
                        or member.isdev()
                        or member.ischr()
                        or member.isblk()
                        or member.isfifo()
                        or not (member.isreg() or member.isdir())
                    ):
                        raise Problem(f"Unsafe entry type in archive: {member.name}")
                    if member.mode & 0o7000:
                        raise Problem(f"Unsafe special permissions in archive: {member.name}")
                    raw = member.name
                    if not raw or "\x00" in raw or "\\" in raw or raw.startswith("/"):
                        raise Problem(f"Unsafe path in archive: {member.name}")
                    parts = raw.split("/")
                    if ".." in parts:
                        raise Problem(f"Unsafe path in archive: {member.name}")
                    while parts and parts[0] == ".":
                        parts.pop(0)
                    while parts and parts[-1] == "":
                        parts.pop()
                    if not parts or any(p in ("", ".") for p in parts) or parts[0] != expected_dir_name:
                        raise Problem(f"Unexpected archive path outside {expected_dir_name}: {member.name}")
                    dst = os.path.realpath(os.path.join(extract_dir, *parts))
                    if not (dst == stage_real or dst.startswith(stage_real + os.sep)):
                        raise Problem(f"Unsafe path in archive: {member.name}")
                    member.mode &= 0o777
                if hasattr(tarfile, "data_filter"):
                    tf.extractall(extract_dir, filter="data")
                else:
                    tf.extractall(extract_dir)
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise Problem(f"Failed to extract {label or archive_name}: {exc}") from exc
        extracted_root = os.path.join(extract_dir, expected_dir_name)
        if not os.path.isdir(extracted_root) or os.path.islink(extracted_root):
            raise Problem(f"Archive did not contain expected directory: {expected_dir_name}")
        if os.path.islink(target_dir):
            raise Problem(f"Unsafe symlink at archive destination: {target_dir}")
        if os.path.isdir(target_dir):
            return target_dir
        if os.path.lexists(target_dir):
            raise Problem(f"Destination path is not a directory: {target_dir}")
        os.replace(extracted_root, target_dir)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return target_dir


def install_transducer_stt(cfg=None, *, download_models=True):
    """Provision pinned `sherpa-onnx` streaming Transducer runtime + INT8 models (zero sudo)."""
    venv_dir = stt_transducer_venv_dir()
    py_path = stt_transducer_python()
    server_script = stt_userspace_server_script()
    marker_path = stt_transducer_ready_marker()
    if not os.path.isfile(server_script):
        raise Problem(f"Missing STT server script: {server_script}")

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
                "Could not create streaming Transducer runtime",
                stage="venv", label="Preparing streaming Transducer runtime…",
                pct_start=6, pct_end=22,
            )
        else:
            py_exe, seen_ver = _find_compatible_python()
            if not py_exe:
                if seen_ver and seen_ver >= (3, 14):
                    raise Problem(_python_compat_error("streaming Transducer", seen_ver, uv_failed=False))
                py_exe = sys.executable
            _run_userspace_stt_step(
                [py_exe, "-m", "venv", venv_dir],
                "Could not create streaming Transducer runtime",
                stage="venv", label="Preparing streaming Transducer runtime…",
                pct_start=6, pct_end=22,
            )

    if uv_bin:
        cmd = [uv_bin, "pip", "install", "--python", py_path, *STT_TRANSDUCER_UV_PACKAGES]
    else:
        cmd = [py_path, "-m", "pip", "install", *STT_TRANSDUCER_UV_PACKAGES]
    _run_userspace_stt_step(
        cmd,
        "Could not install sherpa-onnx",
        stage="packages", label="Installing sherpa-onnx streaming runtime…",
        pct_start=24, pct_end=58,
    )
    _run_userspace_stt_step(
        [py_path, "-c", "import sherpa_onnx, numpy"],
        "Streaming Transducer dependencies failed to load",
        stage="verify", label="Verifying sherpa-onnx runtime…",
        pct_start=58, pct_end=64,
    )
    _write_json_atomic(
        marker_path,
        {"packages": list(STT_TRANSDUCER_UV_PACKAGES), "verified_at": int(time.time())},
        mode=0o600,
    )

    if download_models:
        models_root = os.path.join(DATA_DIR, "models", "sherpa-onnx")
        ss = subtitles_settings(cfg or {})
        if not _is_valid_transducer_dir(ss["transducer_model"]):
            _download_and_extract_tar_bz2(
                STT_TRANSDUCER_DEFAULT_URL,
                models_root,
                _TRANSDUCER_MODEL_PREFS[0],
                label="Kroko Zipformer-EN INT8 (68 MB)",
                sha256=STT_TRANSDUCER_DEFAULT_SHA256,
            )
        if not ss["transducer_punct_model"]:
            try:
                _download_and_extract_tar_bz2(
                    STT_TRANSDUCER_PUNCT_URL,
                    models_root,
                    _TRANSDUCER_PUNCT_PREFS[0],
                    label="OnlinePunctuation INT8 (7 MB)",
                    sha256=STT_TRANSDUCER_PUNCT_SHA256,
                )
            except Problem:
                pass
        if _transducer_wants_final(ss) and not ss["transducer_final_model"]:
            _download_and_extract_tar_bz2(
                STT_TRANSDUCER_FINAL_URL,
                models_root,
                _TRANSDUCER_FINAL_PREFS[0],
                label="Parakeet-TDT-0.6B-v2 INT8 (482 MB)",
                sha256=STT_TRANSDUCER_FINAL_SHA256,
            )
    return py_path


def stop_transducer_stt():
    """Stop our private streaming Transducer server via authenticated `/shutdown`."""
    _ensure_private_run_dir()
    sock_path = _stt_transducer_socket_path()
    tok_path = _stt_transducer_token_path()
    with locked("stt_transducer_start", wait=True):
        if not os.path.lexists(sock_path):
            try:
                if os.path.lexists(tok_path):
                    os.unlink(tok_path)
            except OSError:
                pass
            return False

        stopped = False
        tok = _read_stt_token(tok_path)
        if tok and _unix_socket_private(sock_path):
            try:
                status, _ = _unix_http_request(sock_path, "POST", "/shutdown", timeout=1.5, token=tok)
                if status == 200:
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline and _unix_socket_connectable(sock_path):
                        time.sleep(0.05)
                    stopped = not _unix_socket_connectable(sock_path)
            except OSError:
                pass

        if _unix_socket_connectable(sock_path):
            return False

        for fp in (sock_path, tok_path):
            try:
                if os.path.lexists(fp):
                    os.unlink(fp)
            except OSError:
                pass
        return stopped


def start_transducer_stt(cfg, *, wait_s=45.0):
    """Launch `voice/stt_server.py --backend transducer` on a private authenticated Unix socket."""
    import secrets
    import subprocess
    if _stt_transducer_healthy():
        return stt_transducer_endpoint_url()
    if not stt_transducer_installed():
        raise Problem("Streaming Transducer runtime is not installed")
    py_path = stt_transducer_python()
    server_script = os.path.realpath(stt_userspace_server_script())

    ss = subtitles_settings(cfg)
    model_dir = ss["transducer_model"]
    if not _is_valid_transducer_dir(model_dir):
        raise Problem(f"No streaming Transducer model at {model_dir}")
    threads = ss["threads"] if ss["threads"] > 0 else min(4, max(2, (os.cpu_count() or 4) // 2))
    _ensure_private_run_dir()
    sock_path = _stt_transducer_socket_path()
    tok_path = _stt_transducer_token_path()
    log_path = os.path.join(RUN, "stt_transducer.log")

    with locked("stt_transducer_start", wait=True):
        if _stt_transducer_healthy():
            return stt_transducer_endpoint_url()
        _write_stt_token(secrets.token_urlsafe(32), token_path=tok_path)
        argv = [
            py_path, server_script,
            "--backend", "transducer",
            "--socket", sock_path,
            "--token-file", tok_path,
            "--model-dir", model_dir,
            "--provider", "cpu",
            "--threads", str(threads),
            "--hotwords-score", str(ss["hotwords_score"]),
            "--idle-unload-s", str(ss["idle_unload_s"]),
            "--config", user_config_path(create=False),
            "--log-file", os.path.join(STATE_DIR, "models.log"),
        ]
        if ss["transducer_punct_model"]:
            argv.extend(["--punct-dir", ss["transducer_punct_model"]])
        if ss["transducer_final_model"]:
            if not _is_valid_transducer_dir(ss["transducer_final_model"]):
                raise Problem(f"No 2-pass Transducer final model at {ss['transducer_final_model']}")
            argv.extend(["--final-model-dir", ss["transducer_final_model"]])
        spk_model = speaker_model_path(cfg)
        if _is_regular_speaker_model_file(spk_model):
            argv.extend(["--speaker-model", spk_model])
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
            raise Problem(f"Could not start streaming Transducer server: {exc}") from exc

        deadline = time.monotonic() + max(5.0, float(wait_s))
        while time.monotonic() < deadline:
            if _stt_transducer_healthy():
                return stt_transducer_endpoint_url()
            if proc.poll() is not None:
                detail = ""
                try:
                    with open(log_path, encoding="utf-8", errors="replace") as lf:
                        lines = [ln.strip() for ln in lf.readlines() if ln.strip()]
                    if lines:
                        detail = lines[-1][:160]
                except OSError:
                    pass
                raise Problem(
                    f"Streaming Transducer server exited ({detail})" if detail
                    else "Streaming Transducer server exited unexpectedly"
                )
            time.sleep(0.15)
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
        raise Problem("Streaming Transducer server timed out starting up")


def cmd_subtitles(cfg, argv):
    """fogg subtitles on | off | ensure | install | start | stop | restart | status"""
    import shutil
    what = argv[0] if argv else "status"
    if what in ("on", "off"):
        set_subtitles(what == "on")
        print(f"Live subtitles: {what}")
    elif what == "ensure":
        set_stt_explicitly_stopped(False)
        ep = ensure_stt_ready(cfg)
        if ep:
            print(f"Local STT ready: {ep}")
        else:
            print("Local STT ready")
        return 0
    elif what == "install":
        set_stt_explicitly_stopped(False)
        ss = subtitles_settings(cfg)
        model_arg = argv[1].strip() if len(argv) > 1 and not argv[1].startswith("-") else ""
        use_transducer = (
            ss["backend"] == "transducer"
            or model_arg.lower() == "transducer"
            or (ss["backend"] == "auto" and not model_arg and _effective_stt_backend(ss) == "transducer")
        )
        if use_transducer:
            install_transducer_stt(cfg, download_models=True)
            if "--no-start" not in argv:
                start_cfg = cfg
                if ss["backend"] != "transducer":
                    start_cfg = {**cfg, "subtitles": {**cfg.get("subtitles", {}), "backend": "transducer"}}
                return cmd_subtitles(start_cfg, ["restart"])
            return 0
        return install_stt(cfg, model_name=model_arg, start="--no-start" not in argv)
    elif what in ("start", "restart"):
        set_stt_explicitly_stopped(False)
        ss = subtitles_settings(cfg)
        use_transducer = (
            ss["backend"] == "transducer"
            or (
                ss["backend"] == "auto"
                and _effective_stt_backend(ss) == "transducer"
                and (_transducer_ready_to_start(ss) or not stt_userspace_installed())
            )
        )
        if use_transducer:
            if not _transducer_ready_to_start(ss):
                install_transducer_stt(cfg, download_models=True)
                ss = subtitles_settings(cfg)
            mode_lbl = (
                f"2-pass {os.path.basename(ss['transducer_model'])} -> {os.path.basename(ss['transducer_final_model'])}"
                if ss["transducer_final_model"]
                else f"{os.path.basename(ss['transducer_model'])}, streaming Transducer"
            )
            if IS_DEV_SANDBOX or not shutil.which("systemctl"):
                if what == "restart":
                    stop_transducer_stt()
                ep = start_transducer_stt(cfg, wait_s=90.0)
                print(f"Live subtitles server ready: {ep} ({mode_lbl})")
                return 0
            _, exec_cmd = _transducer_server_argv(cfg)
            stop_userspace_stt()
            stop_transducer_stt()
            _install_and_start_unit(
                STT_UNIT, _stt_unit_path(), "Fogg subtitles: local 2-pass streaming Transducer STT",
                exec_cmd, restart=(what == "restart"), err_label="subtitles server",
            )
            print("Starting subtitles server…", flush=True)
            started_t = time.monotonic()
            deadline = started_t + 60
            while time.monotonic() < deadline:
                if _tcp_open(ss["host"], ss["port"]):
                    info = _stt_http_health_info(ss["url"], timeout=0.6)
                    if info and info.get("_http_status") == 200 and info.get("status") == "ok":
                        print(f"Live subtitles server ready: {ss['url']} ({mode_lbl} · CPU)")
                        return 0
                    if info and info.get("status") == "error":
                        raise Problem(f"Subtitles server failed: {info.get('error') or 'load error'}")
                st = _svc_state(STT_UNIT)
                if st == "failed" or (st == "inactive" and (time.monotonic() - started_t) > 1.5):
                    err = _unit_last_error(STT_UNIT)
                    raise Problem(f"Subtitles server failed: {err}" if err else f"Subtitles server failed (check: journalctl --user -u {STT_UNIT})")
                time.sleep(0.15)
            raise Problem(f"Subtitles server did not come up (check: journalctl --user -u {STT_UNIT})")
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
        deadline = started_t + 30
        while time.monotonic() < deadline:
            if _tcp_open(ss["host"], ss["port"]):
                info = _stt_http_health_info(ss["url"], timeout=0.6)
                if info and info.get("_http_status") == 200 and info.get("status") == "ok":
                    print(f"Live subtitles server ready: {ss['url']} ({_stt_hw_summary(ss)})")
                    return 0
                if info and info.get("status") == "error":
                    raise Problem(f"Subtitles server failed: {info.get('error') or 'load error'}")
            st = _svc_state(STT_UNIT)
            if st == "failed" or (st == "inactive" and (time.monotonic() - started_t) > 1.5):
                err = _unit_last_error(STT_UNIT)
                raise Problem(f"Subtitles server failed: {err}" if err else f"Subtitles server failed (check: journalctl --user -u {STT_UNIT})")
            time.sleep(0.15)
        raise Problem(f"Subtitles server did not come up (check: journalctl --user -u {STT_UNIT})")
    elif what == "stop":
        set_stt_explicitly_stopped(True)
        _systemctl("disable", "--now", STT_UNIT)
        stop_userspace_stt()
        stop_transducer_stt()
        print("Live subtitles server stopped.")
    elif what == "unload":
        res = unload_voice_models_now(cfg, stt=True, tts=False).get("stt")
        if res and res.get("unloaded"):
            print("Unloaded local STT model (standby).")
        elif res and res.get("busy"):
            print("Local STT is busy; will unload after idle timeout.")
        else:
            print("Local STT is already unloaded or not running.")
    elif what == "status":
        ss, ep = subtitles_settings(cfg), subtitles_endpoint(cfg)
        active = _svc_state(STT_UNIT)
        info = stt_health(cfg, timeout=0.6)
        if not active and stt_transducer_running():
            active = "active (transducer)"
        elif not active and stt_userspace_running():
            active = "active (user-space)"
        if info and info.get("streaming"):
            t_model = info.get("model") or os.path.basename(ss["transducer_model"])
            f_model = info.get("final_model") or (os.path.basename(ss["transducer_final_model"]) if ss["transducer_final_model"] else "")
            prov = info.get("provider") or "cpu"
            if info.get("two_pass") and f_model:
                hw_summary = f"2-pass {t_model} -> {f_model} · {prov.upper()}"
            else:
                hw_summary = f"{t_model}, streaming Transducer · {prov.upper()}"
        elif ep and str(ep).startswith("unix://"):
            us_model = (info or {}).get("model") or _userspace_stt_model_name(cfg)
            hw_summary = f"{us_model}, user-space · CPU (faster-whisper)"
        else:
            hw_summary = _stt_hw_summary(ss)
        if info and info.get("state") == "standby":
            extra = f" · standby (idle · {ep})"
        elif ep:
            extra = f" · ready ({ep})"
        else:
            extra = f" · server {active or 'stopped'}"
        print(f'Live subtitles: {"on" if subtitles_enabled(cfg) else "off"} ({hw_summary}){extra}')
    else:
        print("Usage: fogg subtitles on|off|ensure|install|start|stop|restart|unload|status", file=sys.stderr)
        return 1
    return 0


