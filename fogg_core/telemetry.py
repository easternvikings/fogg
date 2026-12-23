# ------------------------------------------------- anonymous telemetry --
#
# Explicit opt-in, privacy-respecting daily usage rollups with a locally generated,
# user-resettable random client_id (never derived from hardware, IP, or account;
# never sends transcripts, prompts, replies, audio, window titles, filenames, or
# custom vocabulary words).
# Inspect anytime with `fogg telemetry preview` or rotate ID with `fogg telemetry reset-id`.

DEFAULT_TELEMETRY_ENDPOINT = "https://tele.fogg.you/v1/ingest"
TELEMETRY_FLUSH_INTERVAL_S = 6 * 3600

BUILTIN_TELEMETRY_ROUTES = frozenset({
    "answer", "type", "open_app", "open_folder", "open_url", "web_search",
    "agent", "terminal", "volume", "media", "music_player", "media_check",
    "audio_enhance", "screenshot", "workspace", "window", "reminder",
    "nightlight", "lock", "stay", "talkback", "followup_window",
    "caption_bubble", "tray_icon", "barge_in", "wake_word", "voice",
    "gpu_idle_timeout", "fast_path", "activation_key", "dictation", "logs",
    "vision", "clipboard", "web_answer", "windows", "watch", "device",
    "desktop", "notes", "timer", "model", "harness", "memory", "task",
    "bug_report", "setup_wizard", "ignore",
})

_KNOWN_TELEMETRY_PROVIDERS = frozenset({
    "claude", "codex", "opencode", "antigravity",
    "anthropic", "gemini", "openai", "openrouter", "local",
})

_BUILTIN_STT_MODELS = frozenset({
    "auto",
    "none",
    "voxtype",
    "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06",
    "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-480ms-int8",
    "sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-80ms-int8",
    "sherpa-onnx-streaming-zipformer-en-2023-06-26",
    "ggml-large-v3-turbo-q5_0.bin",
    "ggml-large-v3-turbo-q8_0.bin",
    "ggml-large-v3-turbo.bin",
    "ggml-medium.en.bin",
    "ggml-small.en.bin",
    "ggml-base.en.bin",
    "ggml-tiny.en.bin",
    "ggml-medium.bin",
    "ggml-small.bin",
    "ggml-base.bin",
    "ggml-tiny.bin",
})

# Strictly allowlisted window-class tokens -> coarse workflow category (never window titles).
_APP_CATEGORY_MAP = {
    "terminal": ("foot", "kitty", "alacritty", "ghostty", "wezterm", "konsole", "gnome-terminal", "xfce4-terminal", "tilix", "rio", "st", "urxvt"),
    "editor_ide": ("code", "vscodium", "cursor", "zed", "t3", "windsurf", "neovide", "emacs", "jetbrains", "idea", "pycharm", "webstorm", "goland", "clion", "sublime", "antigravity"),
    "browser": ("firefox", "chromium", "google-chrome", "brave", "vivaldi", "zen", "librewolf", "epiphany", "qutebrowser", "floorp", "helium"),
    "chat": ("discord", "vesktop", "slack", "telegram", "signal", "element", "teams", "whatsapp", "beeper", "thunderbird"),
    "media": ("spotify", "mpv", "vlc", "amberol", "rhythmbox", "youtube", "obs", "audacity", "steam"),
    "files": ("nautilus", "thunar", "dolphin", "pcmanfm", "nemo", "yazi"),
}


def telemetry_endpoint(cfg):
    env_ep = (os.environ.get("FOGG_TELEMETRY_ENDPOINT") or "").strip()
    if env_ep:
        return env_ep
    ts = telemetry_settings(cfg)
    return str(ts.get("endpoint") or DEFAULT_TELEMETRY_ENDPOINT).strip()


def _telemetry_id_path():
    return os.path.join(STATE_DIR, "telemetry_id")


def _telemetry_day_state_path():
    return os.path.join(STATE_DIR, "telemetry_day.json")


def telemetry_client_id(*, create=True):
    """Return a locally stored random UUIDv4 hex string (user-resettable, never hardware-derived)."""
    import re
    import uuid
    path = _telemetry_id_path()
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read().strip().lower()
        if re.match(r"^[0-9a-f]{32}$", raw):
            return raw
    except OSError:
        pass
    if not create:
        return ""
    cid = uuid.uuid4().hex
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".part"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(cid + "\n")
        os.replace(tmp, path)
    except OSError:
        pass
    return cid


def reset_telemetry_client_id():
    """Replace the local anonymous telemetry client_id with a brand-new random ID."""
    import uuid
    path = _telemetry_id_path()
    cid = uuid.uuid4().hex
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(cid + "\n")
    os.replace(tmp, path)
    return cid


def _telemetry_safe_token(raw, default="unknown", max_len=64):
    import re
    s = str(raw or "").strip()[:max_len]
    if s and re.match(r"^[A-Za-z0-9._:/+-]{1,64}$", s):
        return s
    return default


def _telemetry_fogg_version():
    import json
    manifest_file = os.path.join(HERE, "manifest.json")
    try:
        with open(manifest_file, encoding="utf-8") as fh:
            data = json.load(fh)
        v = str((data or {}).get("version") or "").strip()
        if v:
            return _telemetry_safe_token(v, default="dev", max_len=48)
    except (OSError, ValueError):
        pass
    ver_file = os.path.join(HERE, "VERSION")
    try:
        with open(ver_file, encoding="utf-8") as fh:
            v = fh.read().strip()
        if v:
            return _telemetry_safe_token(v, default="dev", max_len=48)
    except OSError:
        pass
    return "dev"


def _telemetry_install_kind():
    here_real = os.path.realpath(HERE)
    if here_real.startswith("/nix/store/"):
        return "nix"
    if here_real.startswith("/usr/lib/fogg"):
        return "arch-pkg"
    if "/omarchy/plugins/" in here_real:
        return "omarchy-plugin"
    if IS_DEV_SANDBOX:
        return "dev-checkout"
    return "standalone"


def _telemetry_gpu_tier(vram_mb=None):
    try:
        mb = detect_gpu_vram_mb() if vram_mb is None else int(vram_mb)
    except Exception:
        mb = 0
    if mb <= 0:
        return "cpu"
    if mb < 4096:
        return "under-4GB"
    if mb < 8192:
        return "4-8GB"
    if mb < 16384:
        return "8-16GB"
    return "16GB+"


def _telemetry_cpu_tier():
    cores = os.cpu_count() or 0
    if cores <= 4:
        return "1-4"
    if cores <= 8:
        return "6-8"
    if cores <= 16:
        return "12-16"
    return "16+"


def _telemetry_ram_tier():
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    gb = kb / (1024 * 1024)
                    if gb < 10:
                        return "8GB"
                    if gb < 20:
                        return "16GB"
                    if gb < 40:
                        return "32GB"
                    return "64GB+"
    except (OSError, ValueError, IndexError):
        pass
    return "unknown"


def _telemetry_monitor_bucket():
    try:
        mons = _hypr_json("monitors", [])
        n = len(mons) if isinstance(mons, list) else 0
    except Exception:
        n = 0
    if n <= 0:
        return "unknown"
    if n == 1:
        return "1"
    if n == 2:
        return "2"
    return "3+"


def _telemetry_locale_lang():
    import re
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = (os.environ.get(key) or "").strip()
        if val and val.lower() not in ("c", "posix"):
            m = re.match(r"^([a-zA-Z]{2,3})(?:[_.-]|$)", val)
            if m:
                return m.group(1).lower()
    return "unknown"


def _telemetry_count_bucket(count):
    n = int(count or 0)
    if n <= 0:
        return "0"
    if n <= 10:
        return "1-10"
    if n <= 50:
        return "11-50"
    return "50+"


def _telemetry_speed_bucket(speed):
    try:
        v = float(speed)
    except (TypeError, ValueError):
        return "1.1"
    return f"{round(v * 10) / 10:.1f}"


def _telemetry_percentile(values, pct):
    if not values:
        return None
    s = sorted(int(v) for v in values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return s[idx]


def _classify_app_category(window_val):
    """Map focused window class to a coarse workflow category; never retains window title."""
    wclass = ""
    if isinstance(window_val, dict):
        wclass = str(window_val.get("class") or window_val.get("initialClass") or "")
    elif isinstance(window_val, str):
        wclass = window_val.split("|", 1)[0]
    tok = wclass.strip().lower()
    if not tok:
        return ""
    for cat, prefixes in _APP_CATEGORY_MAP.items():
        for p in prefixes:
            if tok == p or tok.startswith(p + "-") or tok.startswith(p + ".") or p in tok:
                return cat
    return "other"


def _classify_telemetry_error(msg):
    low = str(msg or "").lower()
    if "timed out" in low or "timeout" in low:
        return "model_timeout" if "model" in low else "timeout"
    if "unreachable" in low or "could not reach" in low or "connection refused" in low:
        return "model_unreachable"
    if "whisper" in low or "transducer" in low or "sherpa" in low or "voxtype" in low or "recognizer" in low or "microphone" in low:
        return "stt_error"
    if "kokoro" in low or "voice" in low or "tts" in low:
        return "tts_error"
    if "clipboard" in low or "wtype" in low:
        return "typing_error"
    return "route_error"


def _telemetry_allowed_provider_models(provider):
    """Return Fogg's built-in preset/default model IDs for `provider` (never user custom names)."""
    allowed = {"default"}
    try:
        meta = _providers().PROVIDERS.get(provider) or {}
    except Exception:
        meta = {}
    dmod = str(meta.get("default_model") or "").strip()
    if dmod:
        allowed.add(dmod)
    for preset in (meta.get("presets") or ()):
        if isinstance(preset, (list, tuple)) and len(preset) >= 2:
            pid = str(preset[1] or "").strip()
            if pid:
                allowed.add(pid)
    return allowed


def _telemetry_safe_model_name(cfg, provider):
    """Return only a built-in Fogg preset model ID, or 'local'/'default'/'custom' (never private model IDs)."""
    if provider == "local":
        return "local"
    try:
        ps = provider_settings(cfg, provider)
        raw = str(ps.get("model") or "").strip()
    except Exception:
        raw = ""
    if not raw:
        return "default"
    if provider not in _KNOWN_TELEMETRY_PROVIDERS:
        return "custom"
    tok = raw.split()[0]
    allowed = _telemetry_allowed_provider_models(provider)
    if tok in allowed:
        return tok
    low_map = {a.lower(): a for a in allowed}
    if tok.lower() in low_map:
        return low_map[tok.lower()]
    return "custom"


def _parse_log_epoch(ts):
    try:
        return time.mktime(time.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return None


def _telemetry_tour_step():
    onb = _read_json(os.path.join(STATE_DIR, "onboarding.json"), default={})
    if isinstance(onb, dict) and onb.get("mode") in ("orb_tour", "wizard", "cli"):
        return "done"
    prog = _read_json(os.path.join(STATE_DIR, "setup_progress.json"), default={})
    if isinstance(prog, dict):
        step = str(prog.get("step") or prog.get("current_step") or "").strip().lower()
        if step in ("soundcheck", "talk", "control", "dictate", "mute", "customize", "done", "skipped"):
            return step
        completed = prog.get("completed")
        if isinstance(completed, list) and completed:
            last = str(completed[-1]).strip().lower()
            if last in ("soundcheck", "talk", "control", "dictate", "mute", "customize"):
                return last
    return "none"


def _telemetry_safe_stt_model(raw_model, *, default="none"):
    """Return only a built-in Fogg STT model ID, or 'custom' (never user/private filenames)."""
    base = os.path.basename(str(raw_model or "").strip().rstrip("/"))
    if not base:
        return default
    known = set(_BUILTIN_STT_MODELS)
    for pref in (globals().get("_TRANSDUCER_MODEL_PREFS") or ()):
        if isinstance(pref, str) and pref.strip():
            known.add(pref.strip())
    if base in known:
        return base
    low_map = {k.lower(): k for k in known}
    if base.lower() in low_map:
        return low_map[base.lower()]
    return "custom"


def _telemetry_stt_summary(cfg):
    ss = subtitles_settings(cfg)
    if not subtitles_enabled(cfg):
        if callable(globals().get("voxtype_state")) and voxtype_state():
            return "voxtype", "voxtype"
        return "none", "none"
    backend = str(ss.get("backend") or "auto").strip().lower()
    use_transducer = (
        backend == "transducer"
        or (
            backend == "auto"
            and callable(globals().get("stt_transducer_installed"))
            and stt_transducer_installed()
        )
    )
    if use_transducer:
        raw_model = str(ss.get("transducer_model") or "").strip() or str(ss.get("transducer_model_spec") or "auto")
        return "transducer", _telemetry_safe_stt_model(raw_model, default="auto")
    raw_model = str(ss.get("model") or "").strip() or str(ss.get("model_spec") or "none")
    return "whisper-server", _telemetry_safe_stt_model(raw_model, default="none")


def build_daily_rollup(cfg, *, day=None, log_path=None):
    """Build a strictly sanitized daily rollup payload from local state."""
    import json
    if day is None:
        day = time.strftime("%Y-%m-%d")
    lpath = log_path or LOG

    turns = {
        "ptt": 0, "latch": 0, "dictate": 0, "wake": 0, "reply_window": 0,
        "fast_path": 0, "cancelled": 0, "barged_in": 0, "empty_stt": 0,
        "backgrounded": 0, "confirmed": 0, "repeat_10s": 0, "words_total": 0,
    }
    routes = {}
    errors = {}
    apps = {}
    stt_lat = []
    model_lat = []
    vision_lat = []
    prev_turn_epoch = None

    if lpath and os.path.isfile(lpath):
        try:
            with open(lpath, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    ts = str(ev.get("time") or "")
                    if not ts.startswith(day):
                        continue

                    ep = _parse_log_epoch(ts)
                    via = str(ev.get("via") or "").lower()
                    mode = str(ev.get("mode") or "").lower()
                    is_dictate = (mode == "dictate" or via == "dictate")
                    if is_dictate:
                        turns["dictate"] += 1
                        words = ev.get("words")
                        if isinstance(words, int) and words > 0:
                            turns["words_total"] += words
                        if ev.get("output") == "clipboard" and dictation_settings(cfg).get("output") == "type":
                            errors["wtype_fallback_clipboard"] = errors.get("wtype_fallback_clipboard", 0) + 1
                    elif ev.get("wake") or via == "wake":
                        turns["wake"] += 1
                    elif via == "reply":
                        turns["reply_window"] += 1
                    elif via == "latch":
                        turns["latch"] += 1
                    else:
                        turns["ptt"] += 1

                    # Friction proxy: rapid back-to-back voice turns within 10s (excluding dictation).
                    if not is_dictate and ep is not None:
                        if prev_turn_epoch is not None and 0 <= (ep - prev_turn_epoch) <= 10.0:
                            turns["repeat_10s"] += 1
                        prev_turn_epoch = ep

                    cat = _classify_app_category(ev.get("window"))
                    if cat:
                        apps[cat] = apps.get(cat, 0) + 1

                    if ev.get("fast") or ev.get("route_via") in ("fast_path", "semantic", "alias"):
                        turns["fast_path"] += 1
                    if ev.get("cancelled"):
                        turns["cancelled"] += 1
                    if ev.get("interrupted") or ev.get("barged_in"):
                        turns["barged_in"] += 1
                    if ev.get("backgrounded"):
                        turns["backgrounded"] += 1
                    if ev.get("confirmed_action"):
                        turns["confirmed"] += 1

                    heard = ev.get("heard")
                    if isinstance(heard, str) and not heard.strip() and not is_dictate:
                        turns["empty_stt"] += 1

                    hms = ev.get("heard_ms")
                    if isinstance(hms, (int, float)) and 0 <= hms <= 600_000:
                        stt_lat.append(int(hms))
                    mms = ev.get("model_ms")
                    if isinstance(mms, (int, float)) and 0 <= mms <= 600_000:
                        model_lat.append(int(mms))

                    if ev.get("model_error"):
                        ek = _classify_telemetry_error(ev.get("model_error"))
                        errors[ek] = errors.get(ek, 0) + 1

                    for d in (ev.get("did") or ()):
                        if not isinstance(d, dict):
                            continue
                        rname = str(d.get("route") or "").strip().lower()
                        if rname:
                            key = rname if rname in BUILTIN_TELEMETRY_ROUTES else "custom"
                            routes[key] = routes.get(key, 0) + 1
                        vms = d.get("vision_ms")
                        if isinstance(vms, (int, float)) and 0 <= vms <= 600_000:
                            vision_lat.append(int(vms))
                        if d.get("error"):
                            ek = _classify_telemetry_error(d.get("error"))
                            errors[ek] = errors.get(ek, 0) + 1
        except OSError:
            pass

    stt_backend, stt_model_name = _telemetry_stt_summary(cfg)
    vs = voice_settings(cfg)
    tts_mode = "kokoro" if voice_enabled(cfg) else "off"

    try:
        aec_on = bool((aec_status() or {}).get("aec_active"))
    except Exception:
        aec_on = False

    prov = provider_of(cfg)
    if prov not in _KNOWN_TELEMETRY_PROVIDERS:
        prov = "other"

    vocab = vocabulary_settings(cfg)
    vocab_count = len(vocab.get("words") or ()) + len(vocab.get("replacements") or {})

    try:
        act_keys = detect_activation_keys()
        keys_bound = bool(act_keys)
        custom_keys = bool(act_keys and "Right Alt" not in act_keys)
    except Exception:
        keys_bound = False
        custom_keys = False

    try:
        stt_ready = bool(
            subtitles_endpoint(cfg)
            or (callable(globals().get("stt_transducer_running")) and stt_transducer_running())
            or (callable(globals().get("voxtype_state")) and voxtype_state())
        )
    except Exception:
        stt_ready = False

    try:
        kokoro_ready = bool(voice_runtime_installed(cfg))
    except Exception:
        kokoro_ready = False

    try:
        import shutil
        t3_installed = bool(shutil.which("t3") or shutil.which("t3code"))
    except Exception:
        t3_installed = False

    try:
        evolve_on = bool(self_improve_enabled(cfg))
    except Exception:
        evolve_on = False

    try:
        custom_routes_cnt = sum(
            1 for r in (cfg.get("route") or ())
            if isinstance(r, dict) and str(r.get("name") or "").strip().lower() not in BUILTIN_TELEMETRY_ROUTES
        )
    except Exception:
        custom_routes_cnt = 0

    try:
        learned_cnt = len(learned_rules(cfg)) if callable(globals().get("learned_rules")) else 0
    except Exception:
        learned_cnt = 0

    tour_step = _telemetry_tour_step()
    tour_done = (tour_step == "done")

    latency_ms = {}
    for prefix, samples in (("stt", stt_lat), ("model", model_lat), ("vision", vision_lat)):
        p50 = _telemetry_percentile(samples, 50)
        p95 = _telemetry_percentile(samples, 95)
        if p50 is not None:
            latency_ms[f"{prefix}_p50"] = p50
        if p95 is not None:
            latency_ms[f"{prefix}_p95"] = p95

    return {
        "schema": 2,
        "day": day,
        "client_id": telemetry_client_id(create=True),
        "fogg_version": _telemetry_fogg_version(),
        "install_kind": _telemetry_install_kind(),
        "hw": {
            "gpu_vram_tier": _telemetry_gpu_tier(),
            "stt_backend": stt_backend,
            "stt_model": stt_model_name,
            "tts": tts_mode,
            "aec": aec_on,
        },
        "env": {
            "cpu_tier": _telemetry_cpu_tier(),
            "ram_tier": _telemetry_ram_tier(),
            "monitors": _telemetry_monitor_bucket(),
            "locale": _telemetry_locale_lang(),
            "custom_keys": custom_keys,
            "t3_installed": t3_installed,
            "evolve_enabled": evolve_on,
            "custom_routes_bucket": _telemetry_count_bucket(custom_routes_cnt),
            "learned_rules_bucket": _telemetry_count_bucket(learned_cnt),
        },
        "config": {
            "provider": prov,
            "model": _telemetry_safe_model_name(cfg, prov),
            "wake": bool(cfg.get("wake", {}).get("enabled", False)),
            "talkback": bool(speech_settings(cfg).get("talkback", False)),
            "pause_other": bool(cfg.get("audio", {}).get("pause_other", True)),
            "voice_speed_bucket": _telemetry_speed_bucket(vs.get("speed", 1.1)),
            "vocab_count_bucket": _telemetry_count_bucket(vocab_count),
        },
        "onboarding": {
            "init_done": bool(onboarding_completed()),
            "keys_bound": keys_bound,
            "stt_ready": stt_ready,
            "kokoro_ready": kokoro_ready,
            "tour_completed": tour_done,
            "tour_step": tour_step,
        },
        "turns": {k: v for k, v in turns.items() if v > 0},
        "routes": routes,
        "apps": apps,
        "errors": errors,
        "latency_ms": latency_ms,
    }


def _telemetry_endpoint_allowed(endpoint, *, allow_http=False):
    """Require HTTPS by default; allow plaintext HTTP only via explicit env override or test flag."""
    if not endpoint:
        return False
    if endpoint.startswith("https://"):
        return True
    if endpoint.startswith("http://"):
        if allow_http or bool((os.environ.get("FOGG_TELEMETRY_ENDPOINT") or "").strip()):
            return True
    return False


def telemetry_flush_due(cfg, *, day=None):
    """True when telemetry is opted in, allowed, and past the 6h flush interval."""
    if IS_DEV_SANDBOX or not telemetry_enabled(cfg):
        return False
    ep = telemetry_endpoint(cfg)
    if not _telemetry_endpoint_allowed(ep):
        return False
    today = day or time.strftime("%Y-%m-%d")
    st = _read_json(_telemetry_day_state_path(), default={})
    if isinstance(st, dict) and st.get("day") == today:
        last_sent = int(st.get("last_sent_at") or 0)
        if last_sent and (time.time() - last_sent) < TELEMETRY_FLUSH_INTERVAL_S:
            return False
    return True


def send_daily_rollup(cfg, *, day=None, timeout_s=2.0, force=False, allow_http=False):
    """POST today's anonymous rollup to the configured HTTPS telemetry endpoint.

    Returns (ok: bool, detail: str). Never raises on network failure.
    """
    import json
    import urllib.error
    import urllib.request

    if not force:
        if not telemetry_enabled(cfg):
            return False, "telemetry disabled"
        if IS_DEV_SANDBOX:
            return False, "skipped in dev sandbox"
    endpoint = telemetry_endpoint(cfg)
    if not _telemetry_endpoint_allowed(endpoint, allow_http=allow_http):
        return False, "refusing non-HTTPS telemetry endpoint (set FOGG_TELEMETRY_ENDPOINT for local HTTP testing)"

    payload = build_daily_rollup(cfg, day=day)
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": f"fogg/{payload['fogg_version']}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
            code = getattr(resp, "status", 200)
            if 200 <= code < 300:
                path = _telemetry_day_state_path()
                try:
                    _write_json_atomic(
                        path,
                        {"day": payload["day"], "last_sent_at": int(time.time())},
                        indent=2,
                    )
                except OSError:
                    pass
                return True, f"HTTP {code} ({payload['day']})"
            return False, f"HTTP {code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return False, str(e)


def maybe_flush_telemetry(cfg):
    """Fire-and-forget async flush at most once per TELEMETRY_FLUSH_INTERVAL_S."""
    import threading
    today = time.strftime("%Y-%m-%d")
    if not telemetry_flush_due(cfg, day=today):
        return False

    def _bg():
        try:
            send_daily_rollup(cfg, day=today, timeout_s=2.0, force=False)
        except Exception:
            pass

    threading.Thread(target=_bg, name="fogg-telemetry", daemon=True).start()
    return True


def cmd_telemetry(cfg, argv):
    """fogg telemetry [status | on | off | preview [YYYY-MM-DD] | reset-id | send [--force] [--if-due] [--quiet]]:
    Inspect or control Fogg's opt-in privacy-respecting telemetry."""
    import json
    sub = argv[0].strip().lower() if argv else "status"
    rest = argv[1:] if len(argv) > 1 else []

    if sub in ("on", "enable", "true"):
        if telemetry_env_override() is False:
            print("Note: DO_NOT_TRACK or FOGG_TELEMETRY=0 is currently overriding config in this shell.")
        apply_setting("telemetry", "enabled", True)
        mark_telemetry_prompted(True)
        print("Privacy-respecting telemetry: ON (inspect anytime with `fogg telemetry preview`)")
        return 0

    if sub in ("off", "disable", "false"):
        apply_setting("telemetry", "enabled", False)
        mark_telemetry_prompted(False)
        print("Privacy-respecting telemetry: OFF")
        return 0

    if sub == "reset-id":
        new_id = reset_telemetry_client_id()
        print(f"Generated new anonymous telemetry ID: {new_id[:8]}…")
        return 0

    if sub == "preview":
        day = rest[0] if rest and not rest[0].startswith("-") else None
        payload = build_daily_rollup(cfg, day=day)
        print(json.dumps(payload, indent=2))
        return 0

    if sub == "notify-preview":
        fn = globals().get("_notify_telemetry_update_bubble")
        ver = _telemetry_fogg_version()
        ok = bool(callable(fn) and fn(version=ver))
        if ok:
            print(f"Sent telemetry opt-in bubble preview for Fogg v{ver}.")
            return 0
        print("Could not send desktop notification (no graphical notifier available).", file=sys.stderr)
        return 1

    if sub == "send":
        force = "--force" in rest
        if_due = "--if-due" in rest
        quiet = "--quiet" in rest
        if if_due and not force:
            if not telemetry_flush_due(cfg):
                return 0
        if not force and not telemetry_enabled(cfg):
            if not quiet:
                print("Privacy-respecting telemetry is off. Enable with `fogg telemetry on` or pass `--force` to test.", file=sys.stderr)
            return 0 if quiet else 1
        ok, detail = send_daily_rollup(cfg, force=force)
        if ok:
            if not quiet:
                print(f"Sent anonymous daily rollup to {telemetry_endpoint(cfg)} ({detail})")
            return 0
        if not quiet:
            print(f"Could not send rollup to {telemetry_endpoint(cfg)}: {detail}", file=sys.stderr)
        return 0 if quiet else 1

    if sub == "status":
        env = telemetry_env_override()
        eff = telemetry_enabled(cfg)
        ep = telemetry_endpoint(cfg)
        cid = telemetry_client_id(create=False)
        st = _read_json(_telemetry_day_state_path(), default={})
        last_ts = int(st.get("last_sent_at") or 0) if isinstance(st, dict) else 0
        last_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last_ts)) if last_ts else "never"
        override_note = " (overridden by env)" if env is not None else ""
        print(f"Privacy-respecting telemetry: {'on' if eff else 'off'}{override_note}")
        print(f"Anonymous ID: {(cid[:8] + '…') if cid else '(not created yet)'} (`fogg telemetry reset-id` to rotate)")
        print(f"Endpoint: {ep or '(none)'}")
        print(f"Last sent: {last_str}")
        print("Inspect exact payload: fogg telemetry preview")
        return 0

    print("Usage: fogg telemetry [status | on | off | preview [YYYY-MM-DD] | reset-id | send [--force] [--if-due] [--quiet]]", file=sys.stderr)
    return 1
