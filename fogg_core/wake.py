# ------------------------------------------------------------------- wake --
#
# `fogg listen` keeps the microphone open and waits for the wake word. Loudness
# alone decides when someone starts and stops speaking; fogg's own whisper
# server then writes down the first moment of it, and only speech that begins
# with the wake word goes any further. Everything else is dropped unsaved.

# Shared wake/audio constants (`WAKE_UNIT`, `RATE`, `FRAME`, `FRAME_S`, `AEC_SOURCE`) live in core.py;
# `aec_device` and `normalize_pcm` live in audio.py so hot keypress/dictation workers load them cleanly.


def default_wake_hint(words):
    """Build a Whisper initial_prompt that biases toward the wake word without
    making Whisper think the wake word was already spoken and should be skipped."""
    primary = ""
    for word in words or ():
        s = str(word).strip()
        if s:
            primary = s[:1].upper() + s[1:]
            break
    if not primary:
        primary = "Fogg"
    return f"Assistant name: {primary}. Commands start with {primary} or Hey {primary}."


def wake_whisper_url(cfg, w):
    """Return a reachable STT /inference URL (HTTP or private unix://) for wake-word STT,
    reusing the warm local subtitles server (or CPU streaming transducer / faster-whisper socket)
    when compatible, or None to spawn a dedicated CPU local whisper-server."""
    import urllib.parse
    raw_wake = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    explicit_url = str(w.get("url") or "").strip()
    if explicit_url:
        if explicit_url.startswith("unix://"):
            sock = _parse_unix_stt_socket(explicit_url)
            if sock and _stt_unix_healthy(sock):
                return explicit_url
            return None
        p = urllib.parse.urlsplit(explicit_url)
        if p.scheme in ("http", "https") and p.hostname and p.port and _tcp_open(p.hostname, p.port):
            return explicit_url
        return None
    if not w.get("reuse_stt", True):
        return None
    # Honor explicit local-server overrides in [wake].
    if any(k in raw_wake for k in ("model", "port", "threads")):
        return None
    ss_backend, sub_url = _subtitles_backend_and_url(cfg)
    # Check native HTTP STT server when GPU reuse is permitted, OR when it is a CPU-only
    # streaming transducer (0 MiB VRAM, never wakes a GPU even when idle_unload_s > 0).
    allow_http_reuse = raw_wake.get("gpu") is not False and not (
        speech_settings(cfg)["idle_unload_s"] > 0
        and raw_wake.get("reuse_stt") is not True
        and raw_wake.get("gpu") is not True
    )
    if sub_url:
        p = urllib.parse.urlsplit(sub_url)
        if p.scheme in ("http", "https") and p.hostname and p.port and _tcp_open(p.hostname, p.port):
            if allow_http_reuse:
                return sub_url
            if ss_backend == "transducer":
                info = _stt_http_health_info(sub_url, timeout=0.25)
                if info and info.get("streaming") and str(info.get("provider") or "cpu").lower() == "cpu":
                    return sub_url
    # Private CPU streaming transducer socket (0 MiB VRAM).
    if ss_backend in ("transducer", "auto") and _stt_transducer_healthy():
        return stt_transducer_endpoint_url()
    # User-space faster-whisper on unix://.../stt.sock runs strictly on CPU (0 MiB VRAM),
    # so it never wakes a GPU even when idle_unload_s > 0 or wake.gpu = false.
    if _stt_unix_healthy():
        return stt_userspace_endpoint_url()
    return None


_ORIG_WAKE_WHISPER_URL = wake_whisper_url


def _sink_looks_like_headphones(sink):
    """True when a PipeWire/PulseAudio sink JSON dict represents headphones or a headset."""
    if not isinstance(sink, dict):
        return False
    name = str(sink.get("name") or "").lower()
    desc = str(sink.get("description") or "").lower()
    active_port = str(sink.get("active_port") or "").lower()
    props = sink.get("properties") if isinstance(sink.get("properties"), dict) else {}
    form = str(props.get("device.form_factor") or "").lower()
    icon = str(props.get("device.icon_name") or "").lower()
    port_desc = ""
    for p in sink.get("ports") or ():
        if isinstance(p, dict) and str(p.get("name") or "").lower() == active_port:
            port_desc = str(p.get("description") or "").lower()
            break
    hp_tokens = ("headphone", "headset", "earphone", "earbud", "airpods", "handsfree")
    if any(tok in field for tok in hp_tokens for field in (active_port, port_desc, form, icon)):
        return True
    if name.startswith("bluez_output.") or "a2dp" in active_port:
        speaker_tokens = ("speaker", "soundbar", "boombox", "tv", "hdmi", "monitor")
        if not any(tok in field for tok in speaker_tokens for field in (desc, active_port, port_desc, form)):
            return True
    if any(tok in desc for tok in hp_tokens) and not any(tok in active_port for tok in ("lineout", "speaker", "hdmi")):
        return True
    return False


def output_is_headphones():
    """True when the default PipeWire/PulseAudio output sink is headphones or a headset."""
    import json
    import subprocess
    try:
        cur = subprocess.run(["pactl", "get-default-sink"],
                             capture_output=True, text=True, timeout=1.5).stdout.strip()
        if not cur:
            return False
        raw = subprocess.run(["pactl", "-f", "json", "list", "sinks"],
                             capture_output=True, text=True, timeout=1.5).stdout
        sinks = json.loads(raw or "[]")
        if not isinstance(sinks, list):
            return False
        for s in sinks:
            if isinstance(s, dict) and str(s.get("name") or "").strip() == cur:
                return _sink_looks_like_headphones(s)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return False


_ORIG_OUTPUT_IS_HEADPHONES = output_is_headphones


def _default_barge_x(device, headphones=False):
    """Default loudness multiplier for voice barge-in based on acoustic isolation."""
    if headphones:
        return 1.6
    if device == AEC_SOURCE:
        return 2.4
    return 3.6


def _barge_in_active(cfg, device, *, headphones=None):
    """Whether voice barge-in is currently active for `device` (or active headphones)."""
    w = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    raw = w.get("barge_in", "auto")
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("", "auto"):
        if device == AEC_SOURCE:
            return True
        return output_is_headphones() if headphones is None else bool(headphones)
    return s in ("true", "1", "yes", "on")


def wake_enabled(cfg):
    """Whether hands-free wake word listening is enabled in config (off by default)."""
    w = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    return bool(w.get("enabled", False))


def wake_settings(cfg):
    w = cfg.get("wake", {})
    if "model" in w:
        model = os.path.expanduser(w["model"])
    else:
        # Resolve any installed GGML model (preferring base.en, then tiny/small/q5_0/turbo)
        # on CPU so the GPU can stay idle while waiting for the wake word.
        model = resolve_stt_model("auto", gpu=False)
    default_gpu = False
    default_threads = 8
    if "source" in w:
        source = expand(w["source"])
        device = w.get("device", "")
    else:
        device = w.get("device", "auto")
        if device == "auto":
            device = best_mic_device(cfg)
        source = ["parec", f"--device={device}", f"--rate={RATE}",
                  "--channels=1", "--format=s16le", "--raw",
                  "--latency-msec=30", "--client-name=fogg"]
    words = w.get("words", ["fogg", "fog"])
    base_hint = str(w.get("hint") or "").strip() or default_wake_hint(words)
    hint = build_stt_hint(cfg, base_hint)
    default_min_level = 0.0003 if device == AEC_SOURCE else 0.001
    is_hp = output_is_headphones()
    return {
        "enabled": wake_enabled(cfg),
        "words": words,
        "hint": hint,
        "url": str(w.get("url") or "").strip(),
        "reuse_stt": bool(w.get("reuse_stt", True)),
        "model": model,
        "vad_model": resolve_vad_model(w.get("vad_model") or ""),
        "vad_threshold": float(w.get("vad_threshold", 0.35)),
        "gpu": bool(w.get("gpu", default_gpu)),
        "threads": int(w.get("threads", default_threads)),
        "port": int(w.get("port", 0)),   # 0: whichever is free
        "device": device,
        "source": source,
        "loudness": float(w.get("loudness", 2.0)),
        "min_level": float(w.get("min_level", default_min_level)),
        "check_s": float(w.get("check_s", 0.65)),
        "check_pause_s": float(w.get("check_pause_s", 0.18)),
        "check_step_s": float(w.get("check_step_s", 0.30)),
        "over_s": float(w.get("over_s", 0.50)),
        "max_check_s": float(w.get("max_check_s", 4.5)),
        "pause_s": float(w.get("pause_s", 0.6)),
        "unfinished_s": float(w.get("unfinished_s", 1.6)),
        "headphones": is_hp,
        "barge_in": _barge_in_active(cfg, device, headphones=is_hp),
        "barge_x": float(w.get("barge_x", _default_barge_x(device, is_hp))),
        "follow_s": float(w.get("follow_s", 6)),
        "converse_s": float(w.get("converse_s", 10)),
        "ask_s": float(w.get("ask_s", 10)),
        "stay_s": float(w.get("stay_s", 120)),
        "max_s": float(w.get("max_s", 30)),
    }


def wake_pattern(words):
    """Matches the wake word at the start of what was heard. A greeting may
    come before it ("hey fogg"), and its letters may be written apart
    ("F.O.G.G")."""
    import re
    spelled = ["".join(c for c in w.lower() if c.isalnum()) for w in words]
    alts = "|".join(r"[\W_]*".join(map(re.escape, w)) for w in sorted(filter(None, spelled), key=len, reverse=True))
    return re.compile(r"[\W_]*(?:(?:hey|hi|ok|okay|yo|um|uh)[\W_]+)?(?:" + alts + r")(?![^\W_]|[-'’][^\W_])[\W_]*", re.I)


def split_wake(text, pattern, allow_mid=False):
    """(was the wake word said, what was said after it).

    When `allow_mid=True`, also recognizes the wake word after leading ambient
    noise/hallucinations, sentence boundaries (e.g. 'www.fema.gov. Fogg, pause'),
    or an explicit greeting ('... hey fogg, ...') while still rejecting casual
    prose mentions like 'I walked through the fog today'.
    """
    import re
    s = (text or "").strip()
    m = pattern.match(s)
    if m:
        return (True, s[m.end():].strip())
    if not allow_mid or not s:
        return (False, s)
    # 1. Clause-boundary split (after ., !, ?, …, ;, —, or newline)
    for part_m in re.finditer(r"[.!?…;—–\n]+\s*", s):
        tail = s[part_m.end():].lstrip()
        m2 = pattern.match(tail)
        if m2:
            return (True, tail[m2.end():].strip())
    # 2. Strip leading URL/hallucination token before wake word (e.g. "www.fema.gov Fogg pause")
    toks = s.split(None, 3)
    for k in range(1, min(len(toks), 4)):
        prefix = " ".join(toks[:k])
        rest_cand = s[len(prefix):].lstrip()
        if is_whisper_hallucination(prefix):
            m3 = pattern.match(rest_cand)
            if m3:
                return (True, rest_cand[m3.end():].strip())
    # 3. Explicit greeting + wake word anywhere mid-utterance ("... hey fogg, turn it down")
    greet_m = re.search(r"(?:^|[\s,.;:!?—–-]+)((?:hey|hi|ok|okay|yo)[\W_]+.*)$", s, re.I)
    if greet_m:
        cand = greet_m.group(1)
        m4 = pattern.match(cand)
        if m4:
            return (True, cand[m4.end():].strip())
    return (False, s)


def frame_levels(frame, last):
    """Loudness of one frame of 16-bit samples, 0 to 1, two ways: as it is,
    and with the low rumble taken out (each sample less most of the one before
    it; `last` carries the previous frame's final sample, and comes back
    updated). A fan or a hum is nearly all rumble and it wavers; a voice is
    not, so the second measure is the one that tells speech from the room."""
    import array
    a = array.array("h")
    a.frombytes(frame)
    total = squares = sharp = 0
    for x in a:
        total += x
        squares += x * x
        d = x - 0.95 * last
        sharp += d * d
        last = x
    count = len(a)
    plain = max(squares / count - (total / count) ** 2, 0) ** 0.5 / 32768
    return plain, (sharp / count) ** 0.5 / 32768, last


# Words that need another after them. A pause on one of these is a breath,
# not the end; the list is short on purpose (English ends sentences on "it",
# "to" and "for" all the time).
UNFINISHED = frozenset("a an the and or but because my your our their um uh er".split())


def unfinished(text):
    """Whether what was heard breaks off where no sentence ends: on a comma
    or on dots, or on a word that needs another after it ("search for the")."""
    import re
    text = text.strip()
    if text.endswith((",", "...", "…", "-", "–", "—")):
        return True
    words = re.findall(r"[^\W\d_]+", text.lower())
    return bool(words) and words[-1] in UNFINISHED


def echo_of(heard, said):
    """Whether what was heard over fogg's voice is that voice itself, come back
    through the microphone: two words or more, of which at least three in four
    are words of what is being said, in the same order."""
    import difflib
    import re
    h, s = re.findall(r"\w+", heard.lower()), re.findall(r"\w+", said.lower())
    if len(h) < 2 or not s:
        return False
    same = sum(b.size for b in difflib.SequenceMatcher(None, h, s, autojunk=False).get_matching_blocks())
    return same / len(h) >= 0.75


# `listener_alive`, `_speaking_info`, `speaking_now`, `speaking_words`, `speaking_kind` live in core.py.


def _whisper_server_argv(bin_path, host, port, model, gpu, threads, vad_model, vad_threshold):
    argv = [bin_path, "--host", host, "--port", str(port), "-m", model,
            "-l", "en", "-nt", "-sns", "-bs", "1", "-bo", "1"]
    if not gpu:
        argv.append("--no-gpu")
    if threads > 0:
        argv += ["-t", str(threads)]
    if os.path.exists(vad_model):
        argv += ["--vad", "-vm", vad_model, "--vad-min-speech-duration-ms", "100",
                 "--vad-speech-pad-ms", "150", "--vad-threshold", str(vad_threshold)]
    return argv


_HALLUCINATION_EXACT = frozenset({
    "background music", "background music playing", "music playing", "music",
    "soft music", "upbeat music", "dramatic music", "instrumental music",
    "rock music", "punk music", "guitar music", "singing", "applause",
    "laughter", "cheering", "silence", "no speech", "blank audio",
    "static", "beep", "ringing", "inaudible", "unintelligible",
    "foreign", "speaking in foreign language",
    "thanks for watching", "thank you for watching",
    "thanks for listening", "thank you for listening",
    "please subscribe", "subscribe", "like and subscribe",
    "don't forget to subscribe", "see you next time",
    "see you in the next video", "amara org", "mbc news",
})
_HALLUCINATION_PREFIXES = (
    "subtitles by ", "transcribed by ", "captioning by ",
    "captions by ", "translated by ", "copyright ",
)
_FOLLOWUP_NOISE_WORDS = frozenset({
    "a", "ah", "ahh", "an", "and", "are", "as", "at", "be", "but", "by", "eh",
    "end", "er", "for", "from", "he", "hm", "hmm", "hmmm", "i", "if", "in",
    "is", "it", "mm", "mmm", "o", "of", "oh", "ohh", "on", "or", "she", "so",
    "the", "they", "to", "uh", "uhh", "um", "umm", "was", "we", "with", "you",
})


def is_whisper_hallucination(text):
    """True when `text` is a known Whisper silence/music hallucination."""
    import re
    s = (text or "").strip()
    if not s:
        return True
    bare = s.rstrip(".,!?;:")
    if re.fullmatch(r"(?:https?://)?www\.[a-z0-9-]+(?:\.[a-z0-9-]+)+/?", bare, re.I):
        return True
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)?", s.lower())
    if not words:
        return True
    norm = " ".join(words)
    if norm in _HALLUCINATION_EXACT or any(norm.startswith(p) for p in _HALLUCINATION_PREFIXES):
        return True
    if len(words) >= 4 and len(set(words)) == 1:
        return True
    rep_fn = globals().get("sanitize_stt_repetition")
    if callable(rep_fn) and not rep_fn(s):
        return True
    return False


def is_noise_transcript(text, followup=False, confirm=False):
    """True when `text` should be treated as ambient noise rather than speech."""
    import re
    if is_whisper_hallucination(text):
        return True
    if followup and not confirm:
        words = re.findall(r"[^\W_]+(?:'[^\W_]+)?", (text or "").lower())
        if len(words) == 1 and words[0] in _FOLLOWUP_NOISE_WORDS:
            return True
    return False


def whisper_text(w, pcm, timeout=30):
    """What fogg's whisper server hears in these samples ('' for no speech)."""
    url = w.get("url") or f"http://127.0.0.1:{w['port']}/inference"
    return whisper_infer_url(url, normalize_pcm(bytes(pcm)), hint=w["hint"], timeout=timeout, pad_s=0.25)


_ORIG_WAKE_WHISPER_TEXT = whisper_text

# Kroko Zipformer's first streaming chunk decodes at 1.44 s (`FIRST_CHUNK`).
# Wake/reply endpointing stays VAD-driven (`pause_s`, default 0.60 s), allowing
# an early 0.35 s silence commit ONLY once command audio crosses 1.44 s and the
# decoded command tail matches `match_local_fast_path()`.
_WAKE_FAST_PATH_MIN_AUDIO_S = 1.44
_WAKE_FAST_PATH_PAUSE_S = 0.35


def _is_orig_transducer_client():
    cls = globals().get("TransducerStreamClient")
    if not isinstance(cls, type):
        return False
    init_fn = getattr(cls, "__init__", None)
    code = getattr(init_fn, "__code__", None)
    return bool(code and os.path.basename(code.co_filename) == "audio.py")


def _is_orig_other_audio_playing():
    import types
    fn = globals().get("other_audio_playing")
    return (
        isinstance(fn, types.FunctionType)
        and fn.__name__ == "other_audio_playing"
        and os.path.basename(fn.__code__.co_filename) == "audio.py"
    )


def _wake_endpoint_supports_streaming(url, cfg, *, check_whisper_text=False):
    """True when `url` supports incremental `/stream/*` streaming and STT is not stubbed by tests."""
    u = str(url or "").strip()
    if not u:
        return False
    if check_whisper_text and whisper_text is not _ORIG_WAKE_WHISPER_TEXT:
        return False
    orig_infer = globals().get("_ORIG_WHISPER_INFER_URL")
    if orig_infer is not None and whisper_infer_url is not orig_infer:
        return False
    ss = subtitles_settings(cfg) if isinstance(cfg, dict) else {}
    if ss.get("backend") == "whisper":
        return False
    orig_eps = globals().get("_ORIG_ENDPOINT_SUPPORTS_STREAMING")
    if orig_eps is not None and _endpoint_supports_streaming is not orig_eps:
        return bool(_endpoint_supports_streaming(u, cfg=cfg, timeout=0.35))
    orig_sub_ep = globals().get("_ORIG_SUBTITLES_ENDPOINT")
    default_http_url = globals().get("DEFAULT_HTTP_STT_URL", "http://127.0.0.1:8179/inference")
    ep_stubbed = (
        (orig_sub_ep is not None and subtitles_endpoint is not orig_sub_ep)
        or (wake_whisper_url is not _ORIG_WAKE_WHISPER_URL)
    )
    if ep_stubbed and u == default_http_url and _is_orig_transducer_client():
        return False
    return bool(_endpoint_supports_streaming(u, cfg=cfg, timeout=0.35))


def _wake_early_fast_path_ready(cfg, routes, candidate_raw, pattern, *, audio_s, quiet_s, pause_s,
                                followup=False, confirm=False):
    """True when `awake` audio can commit early at 0.35 s silence.

    Respects Kroko Zipformer's 1.44 s decode cadence: fires ONLY when total
    captured audio has crossed 1.44 s, silence has reached 0.35 s (still below
    normal `pause_s`), and `rest` is non-empty, non-noise, not unfinished, and
    matches `match_local_fast_path()`.
    """
    if confirm:
        return False
    if audio_s < _WAKE_FAST_PATH_MIN_AUDIO_S:
        return False
    if quiet_s < _WAKE_FAST_PATH_PAUSE_S or quiet_s >= pause_s:
        return False
    raw = (candidate_raw or "").strip()
    if not raw:
        return False
    woke, rest = split_wake(raw, pattern, allow_mid=True)
    if not rest:
        return False
    if not woke and is_noise_transcript(rest, followup=followup, confirm=confirm):
        return False
    if woke and is_whisper_hallucination(rest):
        return False
    if unfinished(rest):
        return False
    try:
        return bool(is_safe_partial_fast_path(cfg, routes, rest))
    except Exception:
        return False


def _maybe_wake_speculative_prefetch(cfg, routes, partial_text, pattern, *, session_id="", confirm=False):
    """Kick off strictly on-device, read-only local probes during wake/reply partials (no network calls)."""
    if confirm:
        return
    prefetch_fn = globals().get("maybe_speculative_prefetch")
    if not callable(prefetch_fn):
        return
    raw = str(partial_text or "").strip()
    if not raw:
        return
    _, rest = split_wake(raw, pattern, allow_mid=True)
    if not rest or is_whisper_hallucination(rest) or unfinished(rest):
        return
    dangling_fn = globals().get("_partial_has_dangling_tail")
    if callable(dangling_fn) and dangling_fn(rest):
        return
    try:
        prefetch_fn(cfg, routes, rest, session_id=session_id)
    except Exception:
        pass


class WakeStreamSession:
    """Incremental `/stream/*` PCM streaming session wrapping `TransducerStreamClient`
    for wake-word (`cmd_listen`) and Talkback/reply (`_run_reply_capture`).

    Accumulates incoming 30 ms frames non-blockingly and pumps ~160 ms chunks
    over a persistent keep-alive connection on a background thread, then
    finalizes in 10-35 ms via `/stream/finish`. Any connection or decode error
    marks the session failed so callers fall back seamlessly to `/inference`.
    """

    def __init__(self, endpoint, cfg, *, device="", chunk_ms=None, timeout=4.0):
        import threading
        self.endpoint = str(endpoint or "").strip()
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self._use_norm = (device == AEC_SOURCE)
        self._stream_gain = 1.0
        ss = subtitles_settings(self.cfg) if self.cfg else {}
        c_ms = int(chunk_ms if chunk_ms is not None else ss.get("transducer_chunk_ms", 160))
        c_ms = max(60, min(400, c_ms))
        fb = max(320 * 2, int(RATE * 2 * (c_ms / 1000.0)))
        self._chunk_bytes = fb - (fb % 2)
        self.timeout = max(0.5, float(timeout))
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._cancelled = threading.Event()
        self._pending = bytearray()
        self._client = None
        self._thread = None
        self._pump_done = False
        self._failed = False
        self._finished = False
        self.last_raw = ""
        self.sent_bytes = 0
        self.decoded_bytes = 0

    def _normalize_chunk(self, pcm_bytes):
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
            self._stream_gain = 1.0 + (self._stream_gain - 1.0) * 0.7
            return pcm_bytes
        desired = min(16.0, max(1.0, 0.35 / peak_norm))
        gain = desired if desired < self._stream_gain else (self._stream_gain * 0.5 + desired * 0.5)
        gain = min(gain, 0.90 / peak_norm)
        self._stream_gain = max(1.0, gain)
        if self._stream_gain <= 1.05:
            return pcm_bytes
        g = self._stream_gain
        return array.array("h", (max(-32768, min(32767, int(x * g))) for x in arr)).tobytes()

    def start(self, initial_pcm=b""):
        import threading
        if not self.endpoint:
            self._failed = True
            return False
        if initial_pcm:
            with self._lock:
                self._pending.extend(initial_pcm)
                self.sent_bytes += len(initial_pcm)
                if len(self._pending) >= self._chunk_bytes:
                    self._ready.set()
        self._thread = threading.Thread(target=self._pump, name="fogg-wake-stream", daemon=True)
        self._thread.start()
        return True

    def _pump(self):
        client = TransducerStreamClient(self.endpoint, timeout=self.timeout)
        try:
            try:
                hotwords = build_stt_hotwords(self.cfg)
                client.start(sample_rate=RATE, hotwords=hotwords, timeout=max(self.timeout, 12.0))
            except Exception:
                client.close()
                with self._lock:
                    self._failed = True
                return
            with self._lock:
                if self._cancelled.is_set():
                    self._finished = True
                    abort_now = True
                else:
                    self._client = client
                    abort_now = False
            if abort_now:
                client.cancel()
                return

            sent_to_server = 0
            while not self._stop.is_set():
                chunk = b""
                with self._lock:
                    if len(self._pending) >= self._chunk_bytes:
                        chunk = bytes(self._pending[:self._chunk_bytes])
                        del self._pending[:self._chunk_bytes]
                    if len(self._pending) < self._chunk_bytes:
                        self._ready.clear()
                if chunk:
                    try:
                        pcm_in = self._normalize_chunk(chunk) if self._use_norm else chunk
                        raw_txt = client.send_chunk(pcm_in)
                        sent_to_server += len(chunk)
                        txt = apply_vocabulary(self.cfg, raw_txt) if raw_txt else ""
                        with self._lock:
                            self.decoded_bytes = sent_to_server
                            if txt:
                                self.last_raw = txt
                    except Exception:
                        with self._lock:
                            self._failed = True
                        break
                if self._stop.is_set():
                    break
                with self._lock:
                    has_more = len(self._pending) >= self._chunk_bytes
                if has_more:
                    continue
                self._ready.wait(timeout=0.05)
        finally:
            to_cancel = None
            with self._lock:
                self._pump_done = True
                if self._cancelled.is_set() or self._failed:
                    to_cancel, self._client = self._client, None
                    self._pending.clear()
                    self._finished = True
            if to_cancel is not None:
                try:
                    to_cancel.cancel()
                except Exception:
                    to_cancel.close()

    def feed(self, pcm_bytes):
        if not pcm_bytes:
            return False
        with self._lock:
            if self._failed or self._finished or self._stop.is_set():
                return False
            self._pending.extend(pcm_bytes)
            self.sent_bytes += len(pcm_bytes)
            should_wake = len(self._pending) >= self._chunk_bytes
        if should_wake:
            self._ready.set()
        return True

    def latest(self):
        """Return `(raw_text, decoded_bytes, failed)` without blocking."""
        with self._lock:
            return self.last_raw, self.decoded_bytes, self._failed

    @property
    def failed(self):
        with self._lock:
            return self._failed

    @property
    def finished(self):
        with self._lock:
            return self._finished

    def finish(self, *, timeout=None, _join_timeout=1.5):
        """Flush trailing PCM via `/stream/finish` and return `(text, ok)`.

        Returns `("", False)` on any stream error so callers fall back cleanly
        to one-shot `/inference`.
        """
        self._stop.set()
        self._ready.set()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=max(0.01, float(_join_timeout)))
        with self._lock:
            if th is not None and not self._pump_done:
                # `_pump()` still owns `self._client`; signal cancel so its `finally:`
                # cleans up without touching the unlocked HTTPConnection concurrently.
                self._cancelled.set()
                self._failed = True
                self._finished = True
                self._pending.clear()
                return ("", False)
            client, self._client = self._client, None
            trailing = bytes(self._pending)
            self._pending.clear()
            failed = self._failed
            already_finished = self._finished
            self._finished = True
        if failed or already_finished or client is None:
            if client is not None:
                client.cancel()
            return ("", False)
        try:
            trailing_in = self._normalize_chunk(trailing) if (self._use_norm and trailing) else trailing
            raw_final = client.finish(trailing_in, timeout=timeout or max(self.timeout, 15.0))
            txt = apply_vocabulary(self.cfg, raw_final).strip() if raw_final else ""
            with self._lock:
                if txt:
                    self.last_raw = txt
                self.decoded_bytes = self.sent_bytes
            return (txt, True)
        except Exception:
            client.close()
            with self._lock:
                self._failed = True
            return ("", False)

    def cancel(self, *, _join_timeout=0.5):
        """Abort the stream cleanly and release the keep-alive connection."""
        self._cancelled.set()
        self._stop.set()
        self._ready.set()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=max(0.01, float(_join_timeout)))
        with self._lock:
            self._pending.clear()
            self._finished = True
            if th is not None and not self._pump_done:
                # `_pump()` still owns `self._client` and will cancel/close it on exit.
                client = None
            else:
                client, self._client = self._client, None
        if client is not None:
            client.cancel()


class _WakeAudioPoller:
    """Lightweight background poller for `output_is_headphones()` (3.0 s) and
    `other_audio_playing()` (0.6 s while in `follow` mode).

    Keeps blocking `pactl` subprocess probes completely off the 30 ms `parec`
    frame loop in `cmd_listen`, and terminates cleanly via `stop()` in `finally:`.
    """

    def __init__(self, get_cfg, *, initial_headphones=False, hp_interval_s=3.0,
                 media_interval_s=0.6, hp_fn=None, media_fn=None,
                 poll_hp=True, poll_media=True):
        import threading
        self._get_cfg = get_cfg
        self._hp_interval_s = max(0.02, float(hp_interval_s))
        self._media_interval_s = max(0.02, float(media_interval_s))
        self._hp_fn = hp_fn
        self._media_fn = media_fn
        self._poll_hp = bool(poll_hp)
        self._poll_media = bool(poll_media)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._headphones = bool(initial_headphones)
        self._media_playing = False
        self._hp_at = time.monotonic()
        self._media_at = 0.0
        self._follow_active = False
        self._want_hp_refresh = False
        self._want_media_refresh = False
        self._thread = None

    def start(self):
        import threading
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="fogg-wake-poller", daemon=True)
        self._thread.start()

    def stop(self, timeout=1.0):
        self._stop.set()
        self._wake.set()
        th, self._thread = self._thread, None
        if th is not None and th.is_alive():
            th.join(timeout=timeout)

    def alive(self):
        th = self._thread
        return bool(th is not None and th.is_alive())

    def set_follow_active(self, active):
        active = bool(active)
        wake = False
        with self._lock:
            if active != self._follow_active:
                self._follow_active = active
                if active:
                    self._want_media_refresh = True
                    wake = True
        if wake:
            self._wake.set()

    def set_media_playing(self, value):
        with self._lock:
            self._media_playing = bool(value)
            self._media_at = time.monotonic()

    def request_headphones_refresh(self):
        with self._lock:
            self._want_hp_refresh = True
        self._wake.set()

    def request_media_refresh(self):
        with self._lock:
            self._want_media_refresh = True
        self._wake.set()

    def headphones(self):
        with self._lock:
            return self._headphones

    def media_playing(self):
        with self._lock:
            return self._media_playing

    def _run(self):
        while not self._stop.is_set():
            now = time.monotonic()
            with self._lock:
                do_hp = self._poll_hp and (self._want_hp_refresh or (now - self._hp_at) >= self._hp_interval_s)
                do_media = self._poll_media and (
                    self._want_media_refresh
                    or (self._follow_active and (now - self._media_at) >= self._media_interval_s)
                )
                if do_hp:
                    self._want_hp_refresh = False
                if do_media:
                    self._want_media_refresh = False
            if do_hp:
                hp_fn = self._hp_fn if self._hp_fn is not None else output_is_headphones
                try:
                    val = bool(hp_fn())
                except Exception:
                    val = self._headphones
                with self._lock:
                    self._headphones = val
                    self._hp_at = time.monotonic()
            if self._stop.is_set():
                break
            if do_media:
                media_fn = self._media_fn if self._media_fn is not None else other_audio_playing
                try:
                    cfg_now = self._get_cfg()
                    val = bool(media_fn(cfg_now))
                except Exception:
                    val = self._media_playing
                with self._lock:
                    self._media_playing = val
                    self._media_at = time.monotonic()
            if self._stop.is_set():
                break
            now2 = time.monotonic()
            with self._lock:
                if (self._poll_hp and self._want_hp_refresh) or (self._poll_media and self._want_media_refresh):
                    continue
                wait_s = 0.5
                if self._poll_hp:
                    wait_s = min(wait_s, max(0.02, self._hp_interval_s - (now2 - self._hp_at)))
                if self._poll_media and self._follow_active:
                    media_wait = max(0.02, self._media_interval_s - (now2 - self._media_at))
                    wait_s = min(wait_s, media_wait)
            self._wake.wait(timeout=min(wait_s, 0.5))
            self._wake.clear()


def start_whisper(w):
    """fogg's own whisper server: started with the listener, gone with it."""
    import socket
    import subprocess
    import urllib.request
    if not os.path.exists(w["model"]):
        raise Problem(f"No speech model at {w['model']}")
    if not w.get("port"):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            w["port"] = probe.getsockname()[1]
    argv = _whisper_server_argv(
        "whisper-server", "127.0.0.1", w["port"], w["model"],
        w.get("gpu", True), w.get("threads", 0), w["vad_model"], w.get("vad_threshold", 0.35),
    )
    os.makedirs(STATE_DIR, exist_ok=True)
    try:
        with open(os.path.join(STATE_DIR, "whisper.log"), "wb") as log:
            server = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, stdout=log)
    except FileNotFoundError:
        raise Problem("whisper-server is not installed") from None
    for _ in range(600):
        if server.poll() is not None:
            raise Problem("The whisper server stopped (see ~/.local/state/fogg/whisper.log)")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{w['port']}/", timeout=1).close()
            return server
        except OSError:
            time.sleep(0.1)
    server.terminate()
    raise Problem("The whisper server did not come up")


# Thread-safe `Spark` overlay socket client lives in core.py (with hot fallback in audio.py).


FOLLOWUP_ANSWER_ACTIONS = (
    "answer", "evolve", "learn", "logs", "vision", "web_answer", "clipboard",
    "harness", "model", "talkback", "followup_window", "caption_bubble", "tray_icon", "barge_in",
    "activation_key", "media_check", "audio_enhance", "music_player", "bug_report", "gpu_idle_timeout",
)
# Conversational, Q&A, and fogg-setting replies (never start external media playback):
# keep the follow-up listening window open even while background audio/music is playing.
# Command-running routes like `harness` (which may launch music players) only keep the
# window open over background audio when their reply asks a question ending with "?".
FOLLOWUP_CONVERSATIONAL_ACTIONS = (
    "answer", "evolve", "learn", "logs", "vision", "web_answer", "clipboard",
    "notes", "timer", "watch", "model", "voice", "talkback",
    "followup_window", "caption_bubble", "tray_icon", "barge_in", "activation_key",
    "media_check", "audio_enhance", "music_player", "bug_report", "gpu_idle_timeout",
)


def _parse_followup_seconds(raw):
    """Parse a follow-up timeout value in seconds (integer, float, '0', 'off', or duration like '1m'/'15s')."""
    import re
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise Problem(f"Invalid follow-up window: {raw}")
    if isinstance(raw, (int, float)):
        secs = int(round(float(raw)))
        if secs < 0:
            raise Problem("Follow-up window cannot be negative.")
        return secs
    s = str(raw).strip().lower()
    if not s:
        return None
    if s in ("off", "none", "disabled", "disable", "zero"):
        return 0
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        secs = int(round(float(s)))
        if secs < 0:
            raise Problem("Follow-up window cannot be negative.")
        return secs
    if re.fullmatch(r"0+(?:\.0+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)", s):
        return 0
    try:
        return parse_duration_s(s)
    except Problem as e:
        raise Problem(f"Invalid follow-up window: {raw}") from e


def _parse_idle_unload_seconds(raw):
    """Parse GPU idle-unload timeout in seconds (0 / 'never' / 'off' / '2m' / '5 minutes' / '90s')."""
    import re
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise Problem(f"Invalid GPU idle timeout: {raw}")
    if isinstance(raw, (int, float)):
        secs = int(round(float(raw)))
        if secs < 0:
            raise Problem("GPU idle timeout cannot be negative.")
        return secs
    s = str(raw).strip().lower()
    if not s:
        return None
    if s in ("never", "off", "none", "disabled", "disable", "zero", "keep", "always"):
        return 0
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        secs = int(round(float(s)))
        if secs < 0:
            raise Problem("GPU idle timeout cannot be negative.")
        return secs
    if re.fullmatch(r"0+(?:\.0+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)", s):
        return 0
    try:
        return parse_duration_s(s)
    except Problem as e:
        raise Problem(f"Invalid GPU idle timeout: {raw}") from e


def gpu_idle_timeout_run(cfg, op="", duration=None, dry=False):
    """Report, change, or immediately trigger GPU voice model idle unloading (`speech.idle_unload_s`)."""
    cur_s = speech_settings(cfg)["idle_unload_s"]
    act = str(op or "").strip().lower()
    secs = _parse_idle_unload_seconds(duration)

    if not act:
        act = "set" if secs is not None else "status"

    if act in ("status", "get", "check", "show"):
        if cur_s <= 0:
            return _ans("GPU idle unloading is off — voice models stay loaded.")
        return _ans(f"GPU voice models unload after {format_duration(cur_s)} of inactivity.")

    if act in ("unload", "free", "now"):
        if dry:
            return _ans("Would unload GPU voice models now.")
        res = unload_voice_models_now(cfg, stt=True, tts=True)
        unloaded = [k.upper() for k, v in res.items() if isinstance(v, dict) and v.get("unloaded")]
        busy = [k.upper() for k, v in res.items() if isinstance(v, dict) and v.get("busy")]
        if unloaded:
            return _ans(f"Unloaded {' and '.join(unloaded)} from GPU.")
        if busy:
            return _ans(f"{' and '.join(busy)} is busy; it will unload once idle.")
        return _ans("GPU voice models are already unloaded.")

    if act in ("never", "off", "disable", "disabled", "none"):
        target = 0
    elif act == "set":
        if secs is None:
            raise Problem("Specify how long to wait before unloading GPU models, or say never.")
        target = normalize_setting("speech", "idle_unload_s", secs)
    else:
        raise Problem(f"Unknown GPU idle timeout operation: {op}")

    if dry:
        if target == 0:
            return _ans("Would disable GPU idle unloading so voice models stay loaded.")
        return _ans(f"Would set GPU idle unload timeout to {format_duration(target)}.")

    applied = update_config({("speech", "idle_unload_s"): target})
    target = int(applied[("speech", "idle_unload_s")])
    if isinstance(cfg, dict):
        sp_tbl = cfg.setdefault("speech", {})
        if isinstance(sp_tbl, dict):
            sp_tbl["idle_unload_s"] = target
    try:
        sync_idle_unload_timeout(cfg, target, stt=True, tts=True)
    except Exception:
        pass
    if target == 0:
        return _ans("GPU idle unloading disabled — voice models will stay loaded.")
    return _ans(f"GPU voice models will unload after {format_duration(target)} of inactivity.")


def talkback_run(cfg, state="", seconds=None, dry=False):
    """Report, toggle, or adjust Fogg's Talkback post-reply listening window (`speech.talkback` & `speech.reply_window_s`)."""
    sp = speech_settings(cfg)
    cur = bool(sp["talkback"])
    cur_s = int(sp["reply_window_s"])
    act = str(state or "").strip().lower()
    secs = _parse_followup_seconds(seconds)

    if not act:
        if secs is not None:
            act = "off" if secs == 0 else "on"
        else:
            act = "status"

    if act in ("status", "get", "check", "show"):
        if cur:
            return _ans(f"Talkback is on — listening for {format_duration(cur_s)} after replies.")
        return _ans("Talkback is off.")

    if act in ("on", "enable", "enabled", "true", "yes"):
        target_on = True
    elif act in ("off", "disable", "disabled", "false", "no"):
        target_on = False
    elif act == "toggle":
        target_on = not cur
    else:
        raise Problem(f"Unknown talkback state: {state}")

    updates = {("speech", "talkback"): target_on}
    target_s = cur_s
    if secs is not None:
        if secs == 0:
            target_on = False
            updates[("speech", "talkback")] = False
        else:
            target_s = normalize_setting("speech", "reply_window_s", secs)
            updates[("speech", "reply_window_s")] = target_s

    if dry:
        if target_on:
            return _ans(f"Would enable talkback ({format_duration(target_s)} after replies).")
        return _ans("Would disable talkback.")

    applied = update_config(updates)
    target_on = bool(applied[("speech", "talkback")])
    if ("speech", "reply_window_s") in applied:
        target_s = int(applied[("speech", "reply_window_s")])
    if isinstance(cfg, dict):
        sp_tbl = cfg.setdefault("speech", {})
        if isinstance(sp_tbl, dict):
            sp_tbl["talkback"] = target_on
            sp_tbl["reply_window_s"] = target_s

    if target_on:
        return _ans(f"Talkback on — listening for {format_duration(target_s)} after replies.")
    return _ans("Talkback off.")


def followup_window_run(cfg, op="", seconds=None, dry=False):
    """Report or adjust fogg's post-reply follow-up listening window (`wake.converse_s` & `wake.ask_s`)."""
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    cur_converse = int(round(float(w_cfg.get("converse_s", 10))))
    cur_ask = int(round(float(w_cfg.get("ask_s", 10))))
    act = str(op or "").strip().lower()
    secs = _parse_followup_seconds(seconds)

    if not act:
        act = "set" if secs is not None else "status"

    if act in ("status", "get", "check", "show"):
        if cur_converse <= 0 and cur_ask <= 0:
            return _ans("Follow-up listening is off.")
        if cur_converse <= 0 and cur_ask > 0:
            return _ans(f"Follow-up listening is off, except {format_duration(cur_ask)} for questions.")
        if cur_ask > cur_converse:
            return _ans(f"Follow-up window is {format_duration(cur_converse)}, or {format_duration(cur_ask)} for questions.")
        return _ans(f"Follow-up window is {format_duration(cur_converse)}.")

    if act in ("off", "disable", "disabled", "none"):
        target = 0
    elif act == "set":
        if secs is None:
            raise Problem("Specify how many seconds for the follow-up window.")
        target = normalize_setting("wake", "converse_s", secs)
    elif act in ("increase", "up", "longer", "add", "raise"):
        delta = 5 if secs is None else secs
        target = normalize_setting("wake", "converse_s", cur_converse + delta)
    elif act in ("decrease", "down", "shorter", "reduce", "lower", "sub", "subtract"):
        delta = 5 if secs is None else secs
        target = normalize_setting("wake", "converse_s", max(0, cur_converse - delta))
    else:
        raise Problem(f"Unknown follow-up window operation: {op}")

    if dry:
        desc = "turn off follow-up listening" if target == 0 else f"set follow-up window to {format_duration(target)}"
        return _ans(f"Would {desc}.")

    applied = update_config({("wake", "converse_s"): target, ("wake", "ask_s"): target})
    target = int(applied[("wake", "converse_s")])
    if isinstance(cfg, dict):
        wake_tbl = cfg.setdefault("wake", {})
        if isinstance(wake_tbl, dict):
            wake_tbl["converse_s"] = target
            wake_tbl["ask_s"] = target
    if target == 0:
        return _ans("Follow-up listening turned off.")
    return _ans(f"Follow-up window set to {format_duration(target)}.")


def caption_bubble_run(cfg, mode="", dry=False):
    """Report or toggle whether the subtitle/transcription bubble stays visible while fogg is active."""
    o_cfg = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    cur = bool(o_cfg.get("keep_caption", True))
    act = str(mode or "").strip().lower()

    if not act or act in ("status", "get", "check", "show"):
        if cur:
            return _ans("Captions stay visible until Fogg hides.")
        return _ans("Captions auto-fade early.")

    if act in ("persist", "keep", "stay", "on", "true", "enable", "enabled"):
        target = True
    elif act in ("fade", "auto", "timeout", "off", "false", "disable", "disabled"):
        target = False
    elif act == "toggle":
        target = not cur
    else:
        raise Problem(f"Unknown caption bubble mode: {mode}")

    if dry:
        return _ans("Would keep captions until Fogg hides." if target else "Would auto-fade captions early.")

    applied = update_config({("overlay", "keep_caption"): target})
    target = bool(applied[("overlay", "keep_caption")])
    if isinstance(cfg, dict):
        ov_tbl = cfg.setdefault("overlay", {})
        if isinstance(ov_tbl, dict):
            ov_tbl["keep_caption"] = target
    if target:
        return _ans("Captions will stay visible while Fogg is on screen.")
    return _ans("Captions will auto-fade early.")


def _parse_tray_icon(raw):
    """Normalize overlay.tray_icon to 'monochrome' or 'color'."""
    s = str(raw or "monochrome").strip().lower()
    if s in ("monochrome", "mono", "symbolic", "theme", "adaptive", "themed"):
        return "monochrome"
    if s in ("color", "colour", "orb", "full", "rainbow"):
        return "color"
    raise Problem(f"Invalid tray icon style: {raw!r} (expected 'monochrome' or 'color').")


def tray_icon_run(cfg, style="", dry=False):
    """Report or switch fogg's top-bar tray icon between theme-adaptive monochrome and color."""
    o_cfg = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    try:
        cur = _parse_tray_icon(o_cfg.get("tray_icon", "monochrome"))
    except Problem:
        cur = "monochrome"
    act = str(style or "").strip().lower()

    if not act or act in ("status", "get", "check", "show"):
        if cur == "monochrome":
            return _ans("Top-bar icon is monochrome, adapting to the active theme.")
        return _ans("Top-bar icon is using the full-color spark orb.")

    if act == "toggle":
        target = "color" if cur == "monochrome" else "monochrome"
    else:
        target = _parse_tray_icon(act)

    if dry:
        return _ans(f"Would switch top-bar icon to {target}.")

    applied = update_config({("overlay", "tray_icon"): target})
    target = str(applied[("overlay", "tray_icon")])
    if isinstance(cfg, dict):
        ov_tbl = cfg.setdefault("overlay", {})
        if isinstance(ov_tbl, dict):
            ov_tbl["tray_icon"] = target
    if target == "monochrome":
        return _ans("Top-bar icon switched to monochrome.")
    return _ans("Top-bar icon switched to color.")


def barge_in_status_info(cfg):
    """Structured voice barge-in state for status JSON, bar widget, and voice replies."""
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    raw = w_cfg.get("barge_in", "auto")
    raw_norm = normalize_setting("wake", "barge_in", raw) if raw is not None else "auto"
    device_cfg = str(w_cfg.get("device", "auto") or "auto").strip()
    if raw_norm is False:
        return {
            "mode": "off",
            "active": False,
            "reason": "off",
            "raw_norm": False,
            "effective_dev": "" if device_cfg == "auto" else device_cfg,
            "headphones": False,
        }
    if raw_norm is True:
        return {
            "mode": "on",
            "active": True,
            "reason": "always",
            "raw_norm": True,
            "effective_dev": "" if device_cfg == "auto" else device_cfg,
            "headphones": False,
        }
    effective_dev = aec_device() if device_cfg == "auto" else device_cfg
    is_hp = output_is_headphones()
    active_now = _barge_in_active(cfg, effective_dev, headphones=is_hp)
    mode = "auto"
    if active_now:
        if effective_dev == AEC_SOURCE and is_hp:
            reason = "aec_headphones"
        elif effective_dev == AEC_SOURCE:
            reason = "aec"
        else:
            reason = "headphones"
    else:
        reason = "no_aec"
    return {
        "mode": mode,
        "active": bool(active_now),
        "reason": reason,
        "raw_norm": raw_norm,
        "effective_dev": effective_dev,
        "headphones": bool(is_hp),
    }


def barge_in_run(cfg, state="", dry=False):
    """Report or toggle voice barge-in (`wake.barge_in`: on, off, auto, toggle, status)."""
    info = barge_in_status_info(cfg)
    raw_norm = info["raw_norm"]
    effective_dev = info["effective_dev"]
    is_hp = info["headphones"]
    active_now = info["active"]
    act = str(state or "").strip().lower()

    if not act or act in ("status", "get", "check", "show"):
        if raw_norm is False:
            return _ans("Voice interruption is off.")
        if raw_norm == "auto":
            if active_now:
                if effective_dev == AEC_SOURCE and is_hp:
                    return _ans("Voice interruption is on, auto with echo cancellation and headphones.")
                if effective_dev == AEC_SOURCE:
                    return _ans("Voice interruption is on, auto with echo cancellation.")
                return _ans("Voice interruption is on, auto with headphones.")
            return _ans("Voice interruption is off, no echo-cancelled mic or headphones detected.")
        return _ans("Voice interruption is on.")

    if act in ("on", "true", "enable", "enabled", "yes", "always"):
        target = True
    elif act in ("off", "false", "disable", "disabled", "no"):
        target = False
    elif act == "auto":
        target = "auto"
    elif act == "toggle":
        target = False if active_now else True
    else:
        raise Problem(f"Unknown barge-in state: {state}")

    if dry:
        if target == "auto":
            return _ans("Would set voice interruption to auto.")
        return _ans("Would turn voice interruption on." if target else "Would turn voice interruption off.")

    applied = update_config({("wake", "barge_in"): target})
    target = applied[("wake", "barge_in")]
    if isinstance(cfg, dict):
        wake_tbl = cfg.setdefault("wake", {})
        if isinstance(wake_tbl, dict):
            wake_tbl["barge_in"] = target
    if target == "auto":
        return _ans("Voice interruption set to auto.")
    if target:
        return _ans("Voice interruption turned on.")
    return _ans("Voice interruption turned off.")


def _reply_asks_question(text):
    """True when Fogg's reply ends by asking the user a question."""
    s = str(text or "").strip().rstrip(" \"'”’)]")
    return len(s) >= 2 and s.endswith("?")


def followup_outcome(cfg, event):
    """Classify a completed wake turn for the follow-up listening window.

    Returns a dict with:
      mode: 'answer' | 'action' | 'stay' | 'ignore' | 'end' | 'error' | 'none'
      text: answer or action confirmation text to display while listening
      kind: 'answer' | 'action' | ''
      spoken: whether the answer was spoken aloud
      barged_in: whether the user interrupted playback
      expect_reply: whether the turn is conversational / expects a reply over media
      awaiting_answer: whether Fogg explicitly asked the user a question or confirmation
    """
    empty = {
        "mode": "none", "text": "", "kind": "", "spoken": False,
        "barged_in": False, "expect_reply": False, "awaiting_answer": False,
    }
    if not event:
        return empty
    spoken = bool(event.get("spoken"))
    barged_in = bool(event.get("barged_in"))
    if barged_in:
        return {**empty, "spoken": spoken, "barged_in": True}
    if event.get("backgrounded"):
        return {**empty, "spoken": False, "barged_in": True}
    if event.get("confirmation_pending"):
        did = event.get("did") or []
        last = did[-1] if did else {}
        prompt = str(
            event.get("bug_report_prompt")
            or last.get("confirm_prompt")
            or last.get("answer")
            or "Say yes to confirm."
        ).strip()
        return {
            "mode": "confirm",
            "text": prompt,
            "kind": "answer",
            "spoken": spoken,
            "barged_in": False,
            "confirm": True,
            "expect_reply": True,
            "awaiting_answer": True,
            "confirm_timeout_s": int(event.get("confirm_timeout_s") or safety_settings(cfg)["confirm_timeout_s"]),
            "bug_id": str(event.get("bug_report_id") or ""),
        }
    if event.get("confirmation_cancelled"):
        return {
            "mode": "action",
            "text": "Cancelled.",
            "kind": "action",
            "spoken": spoken,
            "barged_in": False,
            "awaiting_answer": False,
        }
    did = event.get("did") or []
    if not did:
        return {**empty, "spoken": spoken}
    if any(d.get("error") for d in did):
        return {**empty, "mode": "error", "spoken": spoken}

    routes = routes_of(cfg)
    if all(routes.get(d.get("route") or "", {}).get("action") == "none" for d in did):
        return {**empty, "mode": "ignore", "spoken": spoken}
    if all(d.get("silent") or (routes.get(d.get("route") or "", {}).get("silent") and not d.get("answer")) for d in did):
        return {**empty, "mode": "silent", "spoken": spoken}

    last = did[-1]
    name = last.get("route") or ""
    route = routes.get(name, {})
    action = route.get("action") or ""
    args = last.get("args") or {}

    if (action == "stay" and str(args.get("state") or "on").strip().lower() == "off") \
            or (name == "wake_word" and str(args.get("state") or "").strip().lower() == "off") \
            or name == "lock":
        return {**empty, "mode": "end", "spoken": spoken}

    if action == "stay":
        return {
            "mode": "stay",
            "text": 'Staying · say "that\'s all" to end',
            "kind": "action",
            "spoken": spoken,
            "barged_in": False,
            "awaiting_answer": False,
        }

    if action in FOLLOWUP_ANSWER_ACTIONS or last.get("answer"):
        text = str(last.get("answer") or args.get("text") or args.get("reply") or "").strip()
        asks_q = _reply_asks_question(text)
        conversational = (action in FOLLOWUP_CONVERSATIONAL_ACTIONS) or (action == "" and name == "answer")
        return {
            "mode": "answer",
            "text": text,
            "kind": "answer" if text else "",
            "spoken": spoken,
            "barged_in": False,
            "expect_reply": conversational or asks_q,
            "awaiting_answer": asks_q,
        }

    # Regular action route (screenshot, volume, open_app, media, etc.): keep the
    # follow-up window open so the user can chain follow-up requests naturally.
    label_tpl = route.get("label") or ""
    text = fill(label_tpl, args, event.get("heard") or "") if label_tpl else ""
    if not text and action == "voice":
        text = "Voice on" if str(args.get("state") or "on").strip().lower() == "on" else "Voice off"
    return {
        "mode": "action",
        "text": text,
        "kind": "action" if text else "",
        "spoken": spoken,
        "barged_in": False,
        "awaiting_answer": False,
    }


def followup_window_s(cfg, result, staying=False, fallback_wake=None):
    """Compute (window_s, clear_ms, label) for the post-turn follow-up window.

    Returns (0.0, 0, '') when no new follow-up window should be started.
    """
    mode = result.get("mode", "none")
    if mode in ("none", "end", "ignore", "error", "silent") or result.get("barged_in"):
        return 0.0, 0, ""

    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    fb = fallback_wake or {}
    converse_s = float(w_cfg.get("converse_s", fb.get("converse_s", 10)))
    ask_s = float(w_cfg.get("ask_s", fb.get("ask_s", 10)))
    stay_s = float(w_cfg.get("stay_s", fb.get("stay_s", 120)))

    sp = speech_settings(cfg)
    talkback = bool(sp["talkback"])
    reply_s = float(sp["reply_window_s"]) if talkback else 0.0

    o = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    done_ms = int(o.get("done_ms", 1300))
    keep_caption = bool(o.get("keep_caption", True))
    text = result.get("text") or ""
    spoken = bool(result.get("spoken"))

    if mode == "confirm":
        timeout_s = float(result.get("confirm_timeout_s") or safety_settings(cfg)["confirm_timeout_s"])
        return max(5.0, timeout_s), 0, "Say yes to confirm"
    if mode == "stay" or staying:
        window_s = stay_s
        label = "Staying"
        if keep_caption:
            clear_ms = 0
        elif mode == "answer" and text:
            clear_ms = (min(max(done_ms + 2000, 3500), 6000) if spoken
                        else reading_ms(cfg, text))
        else:
            clear_ms = done_ms if text else 0
    elif mode == "answer":
        asks_q = bool(result.get("awaiting_answer")) or _reply_asks_question(text)
        if asks_q:
            more = max(converse_s, ask_s, reply_s)
        else:
            more = max(converse_s, reply_s)
        if more <= 0:
            return 0.0, 0, ""
        reading_s = 0.0 if (spoken or not text) else reading_ms(cfg, text) / 1000.0
        window_s = reading_s + more
        label = "Listening"
        if keep_caption:
            clear_ms = 0
        elif text:
            clear_ms = (min(max(done_ms + 2000, 3500), 6000) if spoken
                        else int(reading_s * 1000))
        else:
            clear_ms = 0
    elif mode == "action":
        if converse_s <= 0:
            return 0.0, 0, ""
        window_s = converse_s
        label = "Listening"
        clear_ms = 0 if keep_caption else (done_ms if text else 0)
    else:
        return 0.0, 0, ""

    window_ms = int(window_s * 1000)
    if clear_ms >= window_ms:
        clear_ms = 0
    return window_s, clear_ms, label


def answer_reply_window_s(cfg, result):
    """Compute (window_s, clear_ms, label) for the standalone Talkback listening window
    after Fogg replies when the always-on wake listener is not running.

    Returns (0.0, 0, '') when Talkback is disabled or when Fogg did not say anything.
    """
    if not result or result.get("barged_in"):
        return 0.0, 0, ""
    sp = speech_settings(cfg)
    if not sp["talkback"]:
        return 0.0, 0, ""
    base_s = float(sp["reply_window_s"])
    if base_s <= 0:
        return 0.0, 0, ""

    mode = result.get("mode", "none")
    o = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    done_ms = int(o.get("done_ms", 1300))
    keep_caption = bool(o.get("keep_caption", True))
    text = result.get("text") or ""
    spoken = bool(result.get("spoken"))
    reading_s = 0.0 if (spoken or not text) else reading_ms(cfg, text) / 1000.0
    window_s = reading_s + base_s

    if mode == "confirm":
        return window_s, 0, "Say yes to confirm"
    if mode == "answer" and text:
        if keep_caption:
            clear_ms = 0
        else:
            clear_ms = (min(max(done_ms + 2000, 3500), 6000) if spoken
                        else int(reading_s * 1000))
        if clear_ms >= int(window_s * 1000):
            clear_ms = 0
        return window_s, clear_ms, "Listening"
    return 0.0, 0, ""


def can_reply_listen(cfg):
    """True when Fogg can run a standalone Talkback reply window via parec + local STT."""
    import shutil
    return bool(
        isinstance(cfg, dict)
        and speech_settings(cfg)["talkback"]
        and shutil.which("parec")
        and subtitles_endpoint(cfg) is not None
    )


def _followup_msg(cfg, remaining_s, total_s=0.0, label="Listening", text="", kind="",
                  heard="", clear_ms=0, confirm=False, bug_id=""):
    total = total_s if total_s > 0 else remaining_s
    msg = {
        "state": "listening",
        "style": style_of(cfg),
        "followup": True,
        "followup_ms": max(1, int(remaining_s * 1000)),
        "followup_total_ms": max(1, int(total * 1000)),
        "followup_label": label or "Listening",
        "hold": int((remaining_s + 30) * 1000),
    }
    if confirm:
        msg["confirm"] = True
    if bug_id:
        msg["bug_id"] = str(bug_id)
    if text:
        msg["text"] = text
        msg["kind"] = kind or "answer"
    if heard:
        msg["heard"] = heard
    if text and clear_ms > 0:
        msg["clear"] = int(clear_ms)
    return msg


def _prepare_followup_audio_hold(cfg, event):
    """Acquire the follow-up or reply audio hold before releasing `fogg-turn` so paused
    MPRIS playback never blips between Fogg's voice and the listening window.

    Returns the holder name ('fogg-wake' or 'fogg-reply') if acquired, else ''.
    """
    if event is None or event.get("backgrounded") or read("recording"):
        return ""
    fo = followup_outcome(cfg, event)
    is_confirm = bool(fo.get("confirm"))
    has_media = audio_will_resume_mpris(cfg) or other_audio_playing(cfg)
    if listener_alive():
        stay_active = os.path.exists(path("stay"))
        win_s, _, _ = followup_window_s(cfg, fo, staying=stay_active)
        expect_reply = bool(fo.get("expect_reply"))
        if is_confirm or (win_s > 0 and expect_reply and has_media and audio_settings(cfg)["followup_pause"]):
            lpid = read("listening")
            audio_hold(cfg, "fogg-wake", pid=int(lpid) if lpid.isdigit() else 0)
            return "fogg-wake"
        return ""
    win_s, _, _ = answer_reply_window_s(cfg, fo)
    if win_s > 0 and can_reply_listen(cfg):
        expect_reply = bool(fo.get("expect_reply"))
        if is_confirm or (expect_reply and has_media and audio_settings(cfg)["followup_pause"]):
            audio_hold(cfg, "fogg-reply")
            return "fogg-reply"
    return ""


def _spawn_reply_window(cfg, event, res, window_s, clear_ms, f_label, keep_audio=False):
    """Arm the overlay's follow-up listening UI and spawn a one-shot `fogg _reply` listener."""
    import json
    if not event or read("recording") or window_s <= 0:
        return False
    o = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    heard_line = (event.get("heard") if (o.get("show_heard", True) and res["mode"] in ("answer", "confirm")) else "") or ""
    is_confirm = bool(res.get("confirm"))
    bug_id = str(res.get("bug_id") or "")
    reply_session = f"reply-{now_ms()}"
    payload = {
        "session": reply_session,
        "window_s": float(window_s),
        "total_s": float(window_s),
        "clear_ms": int(clear_ms),
        "label": f_label,
        "text": res["text"],
        "kind": res["kind"],
        "heard": heard_line,
        "confirm": is_confirm,
        "spoken": bool(res.get("spoken")),
        "keep_audio": bool(keep_audio or is_confirm),
        "bug_id": bug_id,
        "at": time.time(),
    }
    write("reply_handoff.json", json.dumps(payload))
    write("reply_listen", reply_session)
    write("followup", f"{window_s:.2f}")
    overlay_send(_followup_msg(
        cfg, window_s, total_s=window_s, label=f_label, text=res["text"],
        kind=res["kind"], heard=heard_line, clear_ms=clear_ms, confirm=is_confirm, bug_id=bug_id,
    ))
    try:
        spawn([fogg_executable(), "_reply", reply_session], "reply.log")
    except OSError:
        remove("reply_handoff.json")
        if read("reply_listen") == reply_session:
            remove("reply_listen")
        remove("followup")
        return False
    return True


def _handoff_followup_from_key(cfg, event, will_resume_mpris=False, keep_audio=False):
    """Hand a completed talk-key or announced turn off to the wake listener's follow-up
    window, or launch a one-shot voice reply window when Fogg is waiting for an answer."""
    import json
    if not event or read("recording"):
        return False
    res = followup_outcome(cfg, event)
    if res["mode"] == "end":
        remove("followup_handoff.json")
        remove("reply_handoff.json")
        remove("reply_listen")
        remove("followup")
        remove("stay")
        return False
    if res["mode"] == "silent" and not os.path.exists(path("stay")):
        remove("followup_handoff.json")
        remove("reply_handoff.json")
        remove("reply_listen")
        remove("followup")
        return False
    if not listener_alive():
        window_s, clear_ms, f_label = answer_reply_window_s(cfg, res)
        if window_s <= 0 or not can_reply_listen(cfg):
            return False
        is_confirm = bool(res.get("confirm"))
        expect_reply = bool(res.get("expect_reply"))
        media_playing = (not is_confirm) and (will_resume_mpris or keep_audio or other_audio_playing(cfg))
        if media_playing and not is_confirm and not expect_reply:
            return False
        return _spawn_reply_window(cfg, event, res, window_s, clear_ms, f_label, keep_audio=keep_audio)
    stay = os.path.exists(path("stay"))
    window_s, clear_ms, f_label = followup_window_s(cfg, res, staying=stay)
    if window_s <= 0:
        return False
    is_confirm = bool(res.get("confirm"))
    expect_reply = bool(res.get("expect_reply"))
    media_playing = (not is_confirm) and (will_resume_mpris or keep_audio or other_audio_playing(cfg))
    if media_playing and not stay and not is_confirm and not expect_reply:
        return False
    o = cfg.get("overlay", {})
    heard_line = (event.get("heard") if (o.get("show_heard", True) and res["mode"] in ("answer", "confirm", "action")) else "") or ""
    bug_id = str(res.get("bug_id") or "")
    payload = {
        "window_s": float(window_s),
        "clear_ms": int(clear_ms),
        "label": f_label,
        "text": res["text"],
        "kind": res["kind"],
        "heard": heard_line,
        "confirm": is_confirm,
        "expect_reply": expect_reply,
        "keep_audio": bool(keep_audio or is_confirm),
        "bug_id": bug_id,
        "at": time.time(),
    }
    write("followup_handoff.json", json.dumps(payload))
    if not stay:
        write("followup")
    overlay_send(_followup_msg(
        cfg, window_s, total_s=window_s, label=f_label, text=res["text"],
        kind=res["kind"], heard=heard_line, clear_ms=clear_ms, confirm=is_confirm, bug_id=bug_id,
    ))
    return True


def _run_reply_capture(cfg, sid, cur, start_cancel_at, spark, endpoint, w, pattern, seeded=None):
    """Listen on the microphone for one answer reply window (default 6s), or
    continue an already-triggered standalone playback barge-in (`seeded`).

    Returns (status, text, woke, rem_left, brain) where status is
    'heard', 'timeout', or 'preempted'.
    """
    import collections
    import queue
    import subprocess
    import threading

    win_s = max(0.25, float(cur.get("window_s") or 0))
    total_s = float(cur.get("total_s") or win_s)
    f_label = str(cur.get("label") or "Listening")
    f_text = str(cur.get("text") or "")
    f_kind = str(cur.get("kind") or "")
    f_heard = str(cur.get("heard") or "")
    is_confirm = bool(cur.get("confirm"))
    was_spoken = bool(cur.get("spoken"))
    bug_id = str(cur.get("bug_id") or "")

    raw_ss = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    ss = {
        "hint": str(raw_ss.get("hint") or "Fogg."),
        "timeout_s": max(0.5, float(raw_ss.get("timeout_s", 4.0))),
        "max_chars": max(60, int(raw_ss.get("max_chars", 280))),
        "interval_ms": max(50, int(raw_ss.get("interval_ms", 75))),
        "min_audio_ms": max(120, int(raw_ss.get("min_audio_ms", 160))),
    }
    sp = speech_settings(cfg)
    o = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    hint = build_stt_hint(cfg, ss["hint"])
    infer_timeout = max(4.0, float(ss["timeout_s"]))
    want_partials = subtitles_enabled(cfg) and bool(o.get("show_heard", True))
    want_stream = bool(sp["stream"])
    keep_caption = bool(o.get("keep_caption", True))
    is_seeded = seeded is not None

    def preempted():
        if read_ms("cancel_at") > start_cancel_at:
            return True
        if read("reply_listen") != sid:
            return True
        if not is_seeded and not read("followup"):
            return True
        if read("recording"):
            return True
        if speaking_now() or listener_alive() or read("stage"):
            return True
        return False

    source = None
    frames = None
    if is_seeded:
        source = seeded.get("source")
        frames = seeded.get("frames")
    else:
        if preempted():
            return ("preempted", "", False, 0.0, None)
        try:
            source = subprocess.Popen(
                w["source"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError:
            return ("preempted", "", False, 0.0, None)
        frames = queue.Queue()

        def read_mic():
            size = FRAME * 2
            stdout = source.stdout
            if stdout is None:
                frames.put(None)
                return
            while True:
                try:
                    data = stdout.read(size)
                except (OSError, ValueError):
                    data = b""
                frames.put(data if len(data) == size else None)
                if len(data) < size:
                    return

        threading.Thread(target=read_mic, daemon=True).start()

    whisper_lock = threading.Lock()
    partial_lock = threading.Lock()
    partial_wakeup = threading.Event()
    partial_stop = threading.Event()
    partial_state = {
        "job": None, "gen": 0, "text": "", "raw": "", "audio_len": 0,
        "sent": "", "busy": False, "last_len": 0, "last_at": 0.0,
    }

    def hear(pcm, timeout=None):
        try:
            with whisper_lock:
                raw_txt = whisper_infer_url(
                    endpoint, normalize_pcm(bytes(pcm)), hint=hint,
                    timeout=infer_timeout if timeout is None else timeout, pad_s=0.25,
                )
            return apply_vocabulary(cfg, raw_txt)
        except Exception:
            return ""

    def partial_worker():
        while not partial_stop.is_set():
            partial_wakeup.wait(timeout=0.4)
            partial_wakeup.clear()
            with partial_lock:
                job = partial_state["job"]
                partial_state["job"] = None
                if job is None:
                    continue
                partial_state["busy"] = True
            gen, snap, snap_len = job
            txt = ""
            if whisper_lock.acquire(blocking=False):
                try:
                    raw_txt = whisper_infer_url(
                        endpoint, normalize_pcm(bytes(snap)), hint=hint, timeout=4.0, pad_s=0.25,
                    )
                    txt = apply_vocabulary(cfg, raw_txt)
                except Exception:
                    txt = ""
                finally:
                    whisper_lock.release()
            _, rest_p = split_wake(txt, pattern, allow_mid=True)
            if is_whisper_hallucination(rest_p):
                rest_p = ""
            if is_whisper_hallucination(txt):
                txt = ""
            with partial_lock:
                partial_state["busy"] = False
                if partial_state["gen"] == gen:
                    if rest_p:
                        partial_state["text"] = rest_p
                    if txt:
                        partial_state["raw"] = txt
                    partial_state["audio_len"] = snap_len

    def clear_partial():
        with partial_lock:
            partial_state["gen"] += 1
            partial_state["job"] = None
            partial_state["text"] = ""
            partial_state["raw"] = ""
            partial_state["audio_len"] = 0
            partial_state["sent"] = ""
            partial_state["last_len"] = 0
            partial_state["last_at"] = 0.0

    reply_stream_cap = {"checked": False, "ok": False}
    reply_stream = None
    reply_stream_failed = False
    reply_routes = routes_of(cfg) if isinstance(cfg, dict) else {}

    def can_reply_stream():
        if not want_stream:
            return False
        if not reply_stream_cap["checked"]:
            reply_stream_cap["checked"] = True
            reply_stream_cap["ok"] = _wake_endpoint_supports_streaming(endpoint, cfg, check_whisper_text=False)
        return reply_stream_cap["ok"]

    def stop_reply_stream(*, failed=False):
        nonlocal reply_stream, reply_stream_failed
        if failed:
            reply_stream_failed = True
        st, reply_stream = reply_stream, None
        if st is not None:
            st.cancel()

    def start_reply_stream(initial_pcm=b""):
        nonlocal reply_stream, reply_stream_failed
        stop_reply_stream()
        reply_stream_failed = False
        if not can_reply_stream():
            return
        st = WakeStreamSession(endpoint, cfg, device=w.get("device", ""), timeout=infer_timeout)
        if st.start(initial_pcm):
            reply_stream = st

    if want_partials or want_stream:
        threading.Thread(target=partial_worker, daemon=True).start()

    if is_seeded:
        phase = "awake"
        follow_left = 0
        wall_deadline = time.monotonic() + float(w["max_s"]) + 2.0
        cal_target = 0
        cal_levels = []
        floor = float(seeded.get("floor", w["min_level"]))
        last = int(seeded.get("last", 0))
        peak = float(seeded.get("peak", 0.0))
        seg = bytearray(seeded.get("seg") or b"")
        quiet = int(seeded.get("quiet", 0))
        hold_s = w["pause_s"]
        looked = seeded.get("looked")
        had_partial = bool(seeded.get("had_partial"))
        if had_partial and seeded.get("initial_text"):
            pmsg = partial_overlay_msg(seeded["initial_text"], ss["max_chars"])
            with partial_lock:
                partial_state["sent"] = (pmsg["text"], pmsg.get("full_text", ""))
                partial_state["last_len"] = len(seg)
                partial_state["last_at"] = time.monotonic()
    else:
        phase = "follow"
        follow_left = max(1, int(round(win_s / FRAME_S)))
        wall_deadline = time.monotonic() + win_s + 0.5
        cal_target = 5 if was_spoken else 3
        cal_levels = []
        floor = w["min_level"]
        last = 0
        peak = 0.0
        seg = bytearray()
        quiet = 0
        hold_s = w["pause_s"]
        looked = None
        had_partial = False
    noise_check_len = 0
    brain = None
    recent = collections.deque(maxlen=5)
    lead = collections.deque(maxlen=15)
    n = 0

    def close_brain():
        nonlocal brain
        if brain is not None:
            brain.close(wait=False)
            brain = None

    try:
        if is_seeded:
            if preempted():
                return ("preempted", "", False, 0.0, None)
            write("awake", str(os.getpid()))
            start_reply_stream(bytes(seg))
            if not is_confirm and brain is None:
                try:
                    brain = ready_brain(cfg, routes_of(cfg))
                except Exception:
                    brain = None
        while True:
            try:
                frame = frames.get(timeout=0.05)
            except queue.Empty:
                if preempted():
                    return ("preempted", "", False, 0.0, None)
                if phase == "follow" and time.monotonic() >= wall_deadline:
                    return ("timeout", "", False, 0.0, None)
                continue
            if frame is None:
                if phase == "follow" and follow_left <= 0:
                    return ("timeout", "", False, 0.0, None)
                if is_seeded and seg:
                    if looked is not None:
                        text = looked
                    elif reply_stream is not None and not reply_stream.failed and not reply_stream.finished:
                        s_txt, s_ok = reply_stream.finish(timeout=infer_timeout)
                        reply_stream = None
                        text = s_txt if s_ok else hear(seg)
                    else:
                        text = hear(seg)
                    if preempted():
                        return ("preempted", "", False, 0.0, None)
                    woke, rest = split_wake(text, pattern, allow_mid=True)
                    if not woke and is_noise_transcript(rest, followup=True, confirm=is_confirm):
                        rest = ""
                    elif woke and rest and is_whisper_hallucination(rest):
                        rest = ""
                    if rest:
                        out_brain, brain = brain, None
                        return ("heard", rest, woke, 0.0, out_brain)
                    return ("timeout", "", False, 0.0, None)
                return ("preempted", "", False, 0.0, None)

            n += 1
            if n % 2 == 0 and preempted():
                return ("preempted", "", False, 0.0, None)

            plain, level, last = frame_levels(frame, last)
            if len(cal_levels) < cal_target:
                cal_levels.append(level)
                lead.append(frame)
                if len(cal_levels) == cal_target:
                    cal_sorted = sorted(cal_levels)
                    lo, med, hi = cal_sorted[0], cal_sorted[len(cal_sorted) // 2], cal_sorted[-1]
                    if lo > 0 and (hi / max(lo, 1e-6)) < 2.0 and med < 0.025:
                        floor = max(w["min_level"], med)
                    else:
                        floor = max(w["min_level"], min(lo, 0.008))
                    bar_init = max(floor * w["loudness"], w["min_level"])
                    for lv in cal_levels:
                        recent.append(lv > bar_init)
                if phase == "follow":
                    follow_left -= 1
                    if n % 2 == 0:
                        spark.send({"state": "level", "rms": plain})
                    if follow_left <= 0 or time.monotonic() >= wall_deadline:
                        return ("timeout", "", False, 0.0, None)
                continue

            bar = max(floor * w["loudness"], w["min_level"])
            loud = level > bar
            recent.append(loud)

            if phase == "follow":
                lead.append(frame)
                if not loud:
                    floor += (level - floor) * (0.2 if level < floor else 0.02)
                follow_left -= 1
                if n % 2 == 0:
                    spark.send({"state": "level", "rms": plain})
                if follow_left <= 0 or time.monotonic() >= wall_deadline:
                    return ("timeout", "", False, 0.0, None)
                if sum(recent) >= 3:
                    phase = "awake"
                    seg = bytearray(b"".join(lead))
                    quiet, peak = 0, level
                    hold_s, looked = w["pause_s"], None
                    had_partial, noise_check_len = False, 0
                    clear_partial()
                    write("awake", str(os.getpid()))
                    start_reply_stream(bytes(seg))
                    if not is_confirm and brain is None:
                        try:
                            brain = ready_brain(cfg, routes_of(cfg))
                        except Exception:
                            brain = None
                continue

            # phase == "awake"
            if follow_left > 0 and not loud and not had_partial:
                follow_left = max(0, follow_left - 1)
            quiet = 0 if loud else quiet + 1
            peak = max(peak, level)
            seg += frame
            seconds = len(seg) / (RATE * 2)
            if reply_stream is not None:
                if reply_stream.failed:
                    stop_reply_stream(failed=True)
                elif not reply_stream.finished:
                    reply_stream.feed(frame)
            if n % 2 == 0:
                spark.send({"state": "level", "rms": plain})

            if want_partials or want_stream:
                now_t = time.monotonic()
                to_send = None
                if reply_stream is not None and not reply_stream.failed and not reply_stream.finished:
                    s_raw, s_len, s_failed = reply_stream.latest()
                    if s_failed:
                        stop_reply_stream(failed=True)
                    else:
                        _, rest_p = split_wake(s_raw, pattern, allow_mid=True) if s_raw else (False, "")
                        if is_whisper_hallucination(rest_p):
                            rest_p = ""
                        if is_whisper_hallucination(s_raw):
                            s_raw = ""
                        with partial_lock:
                            if rest_p:
                                partial_state["text"] = rest_p
                            if s_raw:
                                partial_state["raw"] = s_raw
                            if s_len > 0:
                                partial_state["audio_len"] = s_len
                            if want_partials and partial_state["text"]:
                                cand_msg = partial_overlay_msg(partial_state["text"], ss["max_chars"])
                                cand_key = (cand_msg["text"], cand_msg.get("full_text", ""))
                                if cand_key != partial_state["sent"]:
                                    partial_state["sent"] = cand_key
                                    to_send = cand_msg
                if reply_stream is None or reply_stream.failed:
                    with partial_lock:
                        if want_partials and partial_state["text"]:
                            cand_msg = partial_overlay_msg(partial_state["text"], ss["max_chars"])
                            cand_key = (cand_msg["text"], cand_msg.get("full_text", ""))
                            if cand_key != partial_state["sent"]:
                                partial_state["sent"] = cand_key
                                to_send = cand_msg
                        min_step = max(RATE // 2, int(RATE * 2 * (ss["interval_ms"] / 1000.0)))
                        if (not partial_state["busy"] and len(seg) >= int(RATE * 2 * ss["min_audio_ms"] / 1000.0)
                                and len(seg) - partial_state["last_len"] >= min_step
                                and (now_t - partial_state["last_at"]) * 1000.0 >= ss["interval_ms"]):
                            snap = bytes(seg[-26 * RATE * 2:]) if len(seg) > 28 * RATE * 2 else bytes(seg)
                            partial_state["last_len"] = len(seg)
                            partial_state["last_at"] = now_t
                            partial_state["job"] = (partial_state["gen"], snap, len(seg))
                            partial_wakeup.set()
                if to_send:
                    spark.send(to_send)
                    heard_partial = to_send.get("full_text") or to_send["text"]
                    write("stage_heard", heard_partial)
                    had_partial = True
                    _maybe_wake_speculative_prefetch(
                        cfg, reply_routes, heard_partial, pattern,
                        session_id=f"reply-{partial_state['gen']}", confirm=is_confirm,
                    )

            # Guard against steady non-speech noise (e.g. loud fan) trapping awake mode.
            if not had_partial and seconds >= 2.0 and (len(seg) - noise_check_len) >= int(1.2 * RATE * 2):
                noise_check_len = len(seg)
                check_txt = None
                with partial_lock:
                    if (not partial_state["busy"]
                            and partial_state["audio_len"] >= int(1.5 * RATE * 2)
                            and not partial_state["raw"]):
                        check_txt = ""
                if check_txt is None:
                    check_txt = hear(seg[-int(2.0 * RATE * 2):], timeout=4.0)
                _, check_rest = split_wake(check_txt, pattern, allow_mid=True)
                if not check_rest or is_noise_transcript(check_rest, followup=True, confirm=is_confirm):
                    floor = max(floor, min(level, 0.08))
                    if read("awake") == str(os.getpid()):
                        remove("awake")
                    stop_reply_stream()
                    close_brain()
                    clear_partial()
                    recent.clear()
                    lead.clear()
                    if follow_left <= 0 or time.monotonic() >= wall_deadline:
                        return ("timeout", "", False, 0.0, None)
                    phase = "follow"
                    continue

            if loud:
                hold_s, looked = w["pause_s"], None
                if reply_stream is None and not reply_stream_failed and can_reply_stream():
                    start_reply_stream(bytes(seg))
            quiet_s = quiet * FRAME_S
            early_fp = False
            if (quiet_s >= _WAKE_FAST_PATH_PAUSE_S and quiet_s < hold_s
                    and hold_s <= w["pause_s"] and seconds >= _WAKE_FAST_PATH_MIN_AUDIO_S):
                cand_raw = looked
                if cand_raw is None and reply_stream is not None and not reply_stream.failed:
                    cand_raw = reply_stream.latest()[0]
                if not cand_raw:
                    with partial_lock:
                        cand_raw = partial_state["raw"]
                early_fp = _wake_early_fast_path_ready(
                    cfg, reply_routes, cand_raw, pattern,
                    audio_s=seconds, quiet_s=quiet_s, pause_s=hold_s,
                    followup=True, confirm=is_confirm,
                )
            if quiet_s >= hold_s or early_fp or seconds >= w["max_s"]:
                if looked is not None:
                    text = looked
                elif reply_stream is not None and not reply_stream.failed and not reply_stream.finished:
                    s_txt, s_ok = reply_stream.finish(timeout=infer_timeout)
                    reply_stream = None
                    text = s_txt if s_ok else hear(seg)
                else:
                    stream_reuse = None
                    if want_stream:
                        silence_tail_bytes = int((quiet_s + 0.12) * RATE * 2)
                        with partial_lock:
                            if (partial_state["raw"] and partial_state["audio_len"] > 0
                                    and (len(seg) - partial_state["audio_len"]) <= silence_tail_bytes):
                                stream_reuse = partial_state["raw"]
                    text = stream_reuse if stream_reuse is not None else hear(seg)
                looked = text
                if preempted():
                    return ("preempted", "", False, 0.0, None)
                woke, rest = split_wake(text, pattern, allow_mid=True)
                if not woke and is_noise_transcript(rest, followup=True, confirm=is_confirm):
                    rest = ""
                elif woke and rest and is_whisper_hallucination(rest):
                    rest = ""
                if rest and hold_s < w["unfinished_s"] and seconds < w["max_s"] and unfinished(rest):
                    hold_s = w["unfinished_s"]
                    continue
                hold_s, looked = w["pause_s"], None
                stop_reply_stream()
                if rest:
                    rem_left = min(follow_left * FRAME_S, max(0.0, wall_deadline - time.monotonic()))
                    out_brain, brain = brain, None
                    return ("heard", rest, woke, rem_left, out_brain)

                # Ambient sound, not speech: adapt floor and resume remaining window if time left.
                if read("awake") == str(os.getpid()):
                    remove("awake")
                close_brain()
                clear_partial()
                recent.clear()
                lead.clear()
                if peak > floor:
                    floor += (min(peak, bar * 1.5) - floor) * 0.08
                rem_left = min(follow_left * FRAME_S, max(0.0, wall_deadline - time.monotonic()))
                if follow_left <= 0 or rem_left <= 0.2:
                    return ("timeout", "", False, 0.0, None)
                if had_partial:
                    keep_cur = keep_caption or is_confirm
                    spark.send(_followup_msg(
                        cfg, rem_left, total_s=total_s, label=f_label,
                        text=f_text if keep_cur else "",
                        kind=f_kind if keep_cur else "",
                        heard=f_heard if keep_cur else "",
                        confirm=is_confirm, bug_id=bug_id,
                    ))
                had_partial = False
                phase = "follow"
    finally:
        stop_reply_stream()
        partial_stop.set()
        partial_wakeup.set()
        close_brain()
        if read("awake") == str(os.getpid()):
            remove("awake")
        if source is not None:
            try:
                if source.poll() is None:
                    source.terminate()
                if source.stdout:
                    source.stdout.close()
                source.wait(timeout=0.3)
            except Exception:
                try:
                    source.kill()
                except OSError:
                    pass


def _reply_listen_settings(cfg):
    """Lightweight mic and VAD settings for the one-shot voice reply window (no pactl sink probes)."""
    w = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    if "source" in w:
        source = expand(w["source"])
        device = str(w.get("device") or "")
    else:
        device = str(w.get("device") or "auto")
        if device == "auto":
            device = best_mic_device(cfg)
        source = [
            "parec", f"--device={device}", f"--rate={RATE}",
            "--channels=1", "--format=s16le", "--raw",
            "--latency-msec=30", "--client-name=fogg",
        ]
    default_min_level = 0.0003 if device == AEC_SOURCE else 0.001
    return {
        "words": w.get("words", ["fogg", "fog"]),
        "device": device,
        "source": source,
        "loudness": float(w.get("loudness", 2.0)),
        "min_level": float(w.get("min_level", default_min_level)),
        "pause_s": float(w.get("pause_s", 0.6)),
        "unfinished_s": float(w.get("unfinished_s", 1.6)),
        "max_s": float(w.get("max_s", 30)),
    }


def _playback_barge_in_settings(cfg):
    """Mic, echo-isolation, and timing settings for playback-only voice barge-in."""
    w = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    base = _reply_listen_settings(cfg)
    device = base["device"]
    is_hp = output_is_headphones()
    return {
        **base,
        "check_s": float(w.get("check_s", 0.65)),
        "headphones": is_hp,
        "barge_in": _barge_in_active(cfg, device, headphones=is_hp),
        "barge_x": float(w.get("barge_x", _default_barge_x(device, is_hp))),
    }


def _barge_in_config_disabled(cfg):
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    raw = w_cfg.get("barge_in", "auto")
    if isinstance(raw, bool):
        return not raw
    return str(raw).strip().lower() in ("false", "0", "no", "off")


def can_playback_barge_in(cfg):
    """True when Fogg can monitor the mic *only during spoken playback* for voice
    barge-in (without keeping the always-on wake listener running)."""
    import shutil
    if not isinstance(cfg, dict):
        return False
    if listener_alive() or read("recording") or _barge_in_config_disabled(cfg):
        return False
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    if "source" not in w_cfg and not shutil.which("parec"):
        return False
    if subtitles_endpoint(cfg) is None:
        return False
    return bool(_playback_barge_in_settings(cfg)["barge_in"])


def _close_proc_quiet(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
        if proc.stdout:
            proc.stdout.close()
        proc.wait(timeout=0.3)
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass


_PENDING_BARGE_LOCK = __import__("threading").Lock()
_PENDING_BARGE_IN = None


def _set_pending_playback_barge_in(payload):
    global _PENDING_BARGE_IN
    old = None
    with _PENDING_BARGE_LOCK:
        old = _PENDING_BARGE_IN
        _PENDING_BARGE_IN = payload
    if old is not None and old is not payload:
        _close_proc_quiet(old.get("source"))
        if old.get("held_audio") and old.get("cfg") is not None:
            audio_release(old["cfg"], "fogg-barge")


def take_playback_barge_in():
    """Claim and return a committed standalone playback barge-in handoff, or None."""
    global _PENDING_BARGE_IN
    with _PENDING_BARGE_LOCK:
        payload = _PENDING_BARGE_IN
        _PENDING_BARGE_IN = None
    return payload


def has_pending_playback_barge_in():
    with _PENDING_BARGE_LOCK:
        return _PENDING_BARGE_IN is not None


def clear_pending_playback_barge_in():
    """Discard any unclaimed playback barge-in handoff and close its mic stream."""
    payload = take_playback_barge_in()
    if payload is not None:
        _close_proc_quiet(payload.get("source"))
        if payload.get("held_audio") and payload.get("cfg") is not None:
            audio_release(payload["cfg"], "fogg-barge")


class BargeInDetector:
    """Shared voice barge-in state machine used by both `cmd_listen` and
    `PlaybackBargeInMonitor`.

    Feeds 30 ms 16 kHz mono frames while Fogg is speaking and returns:
      - None: keep monitoring
      - {"action": "pause", "ratio": float}
      - {"action": "go", "reason": "echo" | "not_for_fogg", "text": str, "echo_floor": float}
      - {"action": "stop", "text": str, "rest": str, "woke": bool, "initial_text": str,
         "seg": bytearray, "quiet": int, "peak": float, "over_reply": str, "confirm": bool}
      - {"action": "preempted"}
    """

    def __init__(self, check_s=0.65, settle_frames=3, lead=None):
        import collections
        self.check_s = float(check_s)
        self.settle_frames = max(0, int(settle_frames))
        self.lead = lead if lead is not None else collections.deque(maxlen=15)
        self.over = collections.deque(maxlen=8)
        self.over_levels = collections.deque(maxlen=8)
        self.voice_echo_floor = 0.0
        self.hushed = False
        self.false_stops = 0
        self.seg = bytearray()
        self.quiet = 0
        self.over_check_s = self.check_s
        self.hush_frames = 0
        self.loud_after_pause = 0
        self.voice_frames = 0
        self.barge_trigger_peak = 0.0

    def reset(self, check_s=None, clear_lead=False):
        if check_s is not None:
            self.check_s = float(check_s)
        self.hushed = False
        self.false_stops = 0
        self.seg = bytearray()
        self.quiet = 0
        self.over_check_s = self.check_s
        self.hush_frames = 0
        self.loud_after_pause = 0
        self.voice_frames = 0
        self.barge_trigger_peak = 0.0
        self.over.clear()
        self.over_levels.clear()
        if clear_lead:
            self.lead.clear()

    def _resume_after_false_stop(self):
        self.hushed = False
        self.false_stops += 1
        self.over_check_s = self.check_s
        self.hush_frames = 0
        self.loud_after_pause = 0
        self.barge_trigger_peak = 0.0
        self.over.clear()
        self.over_levels.clear()
        self.lead.clear()

    def bump_echo_floor(self, *, is_hp=False):
        if not is_hp and self.barge_trigger_peak > 0:
            self.voice_echo_floor = max(self.voice_echo_floor, min(self.barge_trigger_peak * 1.25, 0.08))

    def decay_echo_floor(self, min_level):
        if self.voice_echo_floor > 0.0:
            self.voice_echo_floor *= 0.9998
            if self.voice_echo_floor < min_level:
                self.voice_echo_floor = 0.0

    def step(self, frame, level, bar, *, is_hp, barge_x, words, pattern, hear,
             speaking_text_fn, pending_confirm_fn, allow_any=True, preempted_fn=None):
        if not self.hushed:
            self.voice_frames += 1
            self.lead.append(frame)
            barge_bar = max(bar * barge_x, 0.0 if is_hp else self.voice_echo_floor)
            if self.voice_frames > self.settle_frames:
                self.over.append(level > barge_bar)
                self.over_levels.append(level)
            # On headphones (no speaker bleed), ~120 ms of voice cuts in promptly;
            # on speakers/AEC, require ~180 ms within 240 ms to reject clicks and echo.
            max_false = 5 if is_hp else 2
            triggered = (
                (len(self.over) >= 4 and sum(self.over) >= 4) if is_hp
                else (len(self.over) == self.over.maxlen and sum(self.over) >= 6)
            )
            if self.false_stops < max_false and triggered:
                self.barge_trigger_peak = max(self.over_levels) if self.over_levels else level
                self.hushed = True
                self.seg = bytearray(b"".join(self.lead))
                self.quiet = 0
                self.over_check_s, self.hush_frames, self.loud_after_pause = self.check_s, 0, 0
                return {"action": "pause", "ratio": (self.barge_trigger_peak / bar) if bar > 0 else 0.0}
            return None

        self.seg += frame
        self.hush_frames += 1
        drain_frames = 2 if is_hp else 4
        post_bar = max(bar, 0.0 if is_hp else self.voice_echo_floor * 0.5, self.barge_trigger_peak * 0.35)
        post_loud = level > post_bar
        self.quiet = 0 if post_loud else self.quiet + 1
        if self.hush_frames > drain_frames and post_loud:
            self.loud_after_pause += 1
        seg_s = len(self.seg) / (RATE * 2)
        paused_enough = self.quiet * FRAME_S >= 0.35
        if not (paused_enough or seg_s >= self.over_check_s):
            return None

        user_spoke_after_pause = self.loud_after_pause >= (1 if is_hp else 2)
        user_spoke_in_silence = self.loud_after_pause >= (2 if is_hp else 4)
        text = None
        pending_conf = bool(pending_confirm_fn())
        if not user_spoke_after_pause and not is_hp:
            if not paused_enough and self.quiet < 4 and seg_s < 1.35:
                # Still right after the speaker drain window; give active speech
                # one more slice before classifying it as echo.
                self.over_check_s = seg_s + 0.35
                return None
            short_confirm_ok = False
            if pending_conf:
                text = hear(self.seg)
                if preempted_fn and preempted_fn():
                    return {"action": "preempted"}
                short_confirm_ok = classify_confirmation_reply(text, words) in ("yes", "no")
            if not short_confirm_ok:
                self.bump_echo_floor(is_hp=False)
                self._resume_after_false_stop()
                return {"action": "go", "reason": "echo", "text": "", "echo_floor": self.voice_echo_floor}

        if text is None:
            text = hear(self.seg)
            if preempted_fn and preempted_fn():
                return {"action": "preempted"}

        woke, rest_over = split_wake(text, pattern)
        cur_spoken = speaking_text_fn()
        is_echo = (not is_hp) and (not user_spoke_in_silence) and echo_of(text, cur_spoken)
        is_conf_word = pending_conf and classify_confirmation_reply(text, words) in ("yes", "no")
        for_fogg = (
            bool(text)
            and not is_echo
            and (woke or is_conf_word or not is_noise_transcript(rest_over, followup=True))
            and (woke or allow_any)
        )
        if not for_fogg and not paused_enough and self.quiet < 4 and seg_s < 1.35 and not is_echo:
            # Still actively speaking (e.g. opened with "So..." / "Um..."):
            # wait one more slice before resuming Fogg's voice.
            self.over_check_s = seg_s + 0.35
            return None

        if for_fogg:
            result = {
                "action": "stop",
                "text": text,
                "rest": rest_over,
                "woke": woke,
                "initial_text": rest_over if woke else text,
                "seg": self.seg,
                "quiet": self.quiet,
                "peak": max(level, self.barge_trigger_peak),
                "over_reply": cur_spoken.strip(),
                "confirm": pending_conf,
            }
            self.reset()
            return result

        if (not is_hp) and (is_echo or not text or is_noise_transcript(rest_over, followup=True)):
            self.bump_echo_floor(is_hp=False)
        self._resume_after_false_stop()
        return {"action": "go", "reason": "not_for_fogg", "text": text, "echo_floor": self.voice_echo_floor}


class PlaybackBargeInMonitor:
    """Short-lived mic monitor active ONLY while Fogg speaks an answer when
    `fogg-listen.service` is off. Delegates echo/speech gating to `BargeInDetector`."""

    def __init__(self, cfg, endpoint, w):
        import queue
        import threading
        self.cfg = cfg
        self.endpoint = endpoint
        self.w = w
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.committed = None
        self._source = None
        self._frames = queue.Queue()
        self._thread = None

    def start(self):
        import subprocess
        import threading
        try:
            self._source = subprocess.Popen(
                self.w["source"], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError:
            self._source = None
            return False

        def read_mic():
            size = FRAME * 2
            stdout = self._source.stdout if self._source is not None else None
            if stdout is None:
                self._frames.put(None)
                return
            while True:
                try:
                    data = stdout.read(size)
                except (OSError, ValueError):
                    data = b""
                self._frames.put(data if len(data) == size else None)
                if len(data) < size:
                    return

        threading.Thread(target=read_mic, name="fogg-barge-mic", daemon=True).start()
        self._thread = threading.Thread(target=self._run, name="fogg-barge-mon", daemon=True)
        self._thread.start()
        return True

    def stop(self, force=False):
        """Stop monitoring. Unless `force=True`, leaves `parec` open for zero-drop
        handoff when this monitor already committed a barge-in."""
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.6)
        with self._lock:
            payload = self.committed
            if force:
                self.committed = None
        if payload is not None and not force:
            return
        if payload is not None and force:
            with _PENDING_BARGE_LOCK:
                global _PENDING_BARGE_IN
                if _PENDING_BARGE_IN is payload:
                    _PENDING_BARGE_IN = None
            if payload.get("held_audio"):
                audio_release(self.cfg, "fogg-barge")
        _close_proc_quiet(self._source)
        self._source = None
        if read("hush") == "pause":
            write("hush", "go")

    def _run(self):
        import queue

        cfg, w = self.cfg, self.w
        start_cancel_at = read_ms("cancel_at")
        is_hp = bool(w["headphones"])
        settle_frames = 3 if is_hp else 6
        detector = BargeInDetector(check_s=w["check_s"], settle_frames=settle_frames)
        cal_levels = []
        floor = w["min_level"]
        last = 0
        n = 0
        pattern = wake_pattern(w["words"])
        ss_raw = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
        hint = build_stt_hint(cfg, str(ss_raw.get("hint") or "Fogg."))
        infer_timeout = max(4.0, float(ss_raw.get("timeout_s", 4.0)))
        spark = Spark()

        def hear(pcm):
            try:
                raw_txt = whisper_infer_url(
                    self.endpoint, normalize_pcm(bytes(pcm)),
                    hint=hint, timeout=infer_timeout, pad_s=0.25,
                )
                return apply_vocabulary(cfg, raw_txt)
            except Exception:
                return ""

        def preempted():
            return (
                self._stop.is_set()
                or read_ms("cancel_at") > start_cancel_at
                or bool(read("recording"))
                or listener_alive()
            )

        def unpause_if_hushed():
            if detector.hushed and read("hush") == "pause":
                write("hush", "go")

        try:
            while True:
                try:
                    frame = self._frames.get(timeout=0.05)
                except queue.Empty:
                    if preempted():
                        unpause_if_hushed()
                        return
                    continue
                if frame is None or preempted():
                    unpause_if_hushed()
                    return

                n += 1
                plain, level, last = frame_levels(frame, last)
                if not detector.hushed and len(cal_levels) < settle_frames:
                    cal_levels.append(level)
                    if len(cal_levels) == settle_frames:
                        floor = max(w["min_level"], min(min(cal_levels), 0.008))
                bar = max(floor * w["loudness"], w["min_level"])
                if detector.hushed and n % 2 == 0:
                    spark.send({"state": "level", "rms": plain})

                ev = detector.step(
                    frame, level, bar,
                    is_hp=is_hp, barge_x=w["barge_x"], words=w["words"], pattern=pattern,
                    hear=hear, speaking_text_fn=speaking_words,
                    pending_confirm_fn=lambda: load_pending_confirmation(cfg) is not None,
                    allow_any=True, preempted_fn=preempted,
                )
                if ev is None:
                    continue
                act = ev["action"]
                if act == "preempted":
                    unpause_if_hushed()
                    return
                if act == "pause":
                    write("hush", "pause")
                elif act == "go":
                    write("hush", "go")
                elif act == "stop":
                    over_reply = ev["over_reply"]
                    initial_over = ev["initial_text"]
                    audio_hold(cfg, "fogg-barge", pid=os.getpid())
                    write("hush", "stop")
                    remove("followup")
                    remove("followup_handoff.json")
                    write("awake", str(os.getpid()))
                    barge_msg = {"state": "listening", "style": style_of(cfg)}
                    if over_reply:
                        barge_msg["text"] = over_reply
                        barge_msg["kind"] = "answer"
                    spark.send(barge_msg)
                    had_partial = False
                    if (initial_over and subtitles_enabled(cfg)
                            and cfg.get("overlay", {}).get("show_heard", True)):
                        pmsg = partial_overlay_msg(initial_over, subtitles_settings(cfg)["max_chars"])
                        spark.send(pmsg)
                        had_partial = True
                    payload = {
                        "cfg": cfg,
                        "source": self._source,
                        "frames": self._frames,
                        "seg": ev["seg"],
                        "quiet": ev["quiet"],
                        "peak": ev["peak"],
                        "floor": floor,
                        "last": last,
                        "looked": ev["text"] if ev["quiet"] else None,
                        "initial_text": initial_over,
                        "had_partial": had_partial,
                        "over_reply": over_reply,
                        "confirm": ev["confirm"],
                        "w": w,
                        "start_cancel_at": start_cancel_at,
                        "endpoint": self.endpoint,
                        "held_audio": True,
                    }
                    with self._lock:
                        self.committed = payload
                    _set_pending_playback_barge_in(payload)
                    return
        finally:
            spark.close()
            if self.committed is None:
                _close_proc_quiet(self._source)


def start_playback_barge_in(cfg):
    """Start a playback-only barge-in monitor if enabled and `fogg-listen` is off.
    Returns a `PlaybackBargeInMonitor` or None."""
    import shutil
    if not isinstance(cfg, dict):
        return None
    if listener_alive() or read("recording") or _barge_in_config_disabled(cfg):
        return None
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    if "source" not in w_cfg and not shutil.which("parec"):
        return None
    ep = subtitles_endpoint(cfg)
    if not ep:
        return None
    w = _playback_barge_in_settings(cfg)
    if not w["barge_in"]:
        return None
    clear_pending_playback_barge_in()
    mon = PlaybackBargeInMonitor(cfg, ep, w)
    if not mon.start():
        return None
    return mon


def run_playback_barge_in(cfg):
    """If a standalone playback barge-in committed while Fogg was speaking, finish
    capturing the user's interrupting utterance and handle it (supporting chained
    barge-ins and Talkback handoff). Returns True if a barge-in was handled."""
    seeded = take_playback_barge_in()
    if seeded is None:
        return False

    def _cfg_mtime():
        try:
            return os.stat(config_path()).st_mtime_ns
        except OSError:
            return 0

    cfg_mtime = _cfg_mtime()
    sid = f"barge-{now_ms()}"
    write("reply_listen", sid)
    spark = Spark()
    handed_to_followup = False
    followup_holder = ""

    try:
        while seeded is not None:
            cur_seed = seeded
            seeded = None
            start_cancel_at = int(cur_seed.get("start_cancel_at") or read_ms("cancel_at"))
            w = cur_seed["w"]
            ep = cur_seed["endpoint"]
            pattern = wake_pattern(w["words"])
            cur = {
                "session": sid,
                "window_s": float(w["max_s"]),
                "total_s": float(w["max_s"]),
                "label": "Listening",
                "text": str(cur_seed.get("over_reply") or ""),
                "kind": "answer" if cur_seed.get("over_reply") else "",
                "heard": "",
                "confirm": bool(cur_seed.get("confirm")),
                "spoken": True,
            }
            status, text, woke, _rem_left, brain = _run_reply_capture(
                cfg, sid, cur, start_cancel_at, spark, ep, w, pattern, seeded=cur_seed,
            )
            if status == "preempted":
                if brain is not None:
                    brain.close(wait=False)
                break
            if status == "timeout":
                if brain is not None:
                    brain.close(wait=False)
                if read("reply_listen") == sid:
                    remove("reply_listen")
                    _restore_or_idle(cfg, spark, reason="timeout")
                break
            if read_ms("cancel_at") > start_cancel_at or read("reply_listen") != sid or read("recording"):
                if brain is not None:
                    brain.close(wait=False)
                break

            turn_session = f"barge-{now_ms()}"
            event = None
            interrupted = False
            will_resume_mpris = False
            keep_for_followup = False
            with locked("busy", wait=5) as busy:
                if not busy.held:
                    if brain is not None:
                        brain.close(wait=True)
                    if not read("recording"):
                        msg = "Still busy with the previous task — try again"
                        overlay("error", text=msg, hold=2600)
                        log_event(heard=text, did=[], via="barge_in", error=msg)
                    break

                write("stage_heard", text)
                write("stage", "deciding " + turn_session)
                audio_hold(cfg, "fogg-turn", pid=os.getpid())
                o_cur = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
                spark.send({"state": "thinking", "text": text if o_cur.get("show_heard", True) else ""})

                def taken_back(final=False, _ts=turn_session):
                    if _is_interrupted(_ts):
                        return True
                    if final:
                        write("stage", "acting " + _ts)
                    return False

                try:
                    event = handle(
                        cfg, text, dry=False, facts={"via": "barge_in"}, brain=brain,
                        taken_back=taken_back,
                        abort_check=lambda _ts=turn_session: _is_abort_interrupt(_ts),
                    )
                    brain = None
                except TalkedOn:
                    interrupted = True
                    log_event(heard=text, did=[], via="barge_in", interrupted=True)
                except Exception as e:
                    event = _recover_from_crash(
                        cfg, e, heard=text, window=focused_window(), by_voice=False, facts={"via": "barge_in"},
                    )
                finally:
                    if brain is not None:
                        brain.close(wait=True)
                    if read("stage").endswith(" " + turn_session):
                        remove("stage")
                        remove("stage_heard")
                    _clear_interrupt(turn_session)

                if interrupted or event is None or event.get("backgrounded") or read("recording") or read("reply_listen") != sid:
                    clear_pending_playback_barge_in()
                    audio_release(cfg, "fogg-turn")
                    break

                mt = _cfg_mtime()
                if mt and mt != cfg_mtime:
                    cfg_mtime = mt
                    try:
                        cfg = load_config()
                    except Problem:
                        pass

                next_barge = take_playback_barge_in()
                if next_barge is not None:
                    seeded = next_barge
                    audio_release(cfg, "fogg-turn")
                    continue

                followup_holder = _prepare_followup_audio_hold(cfg, event)
                keep_for_followup = bool(followup_holder)
                will_resume_mpris = (not keep_for_followup) and audio_will_resume_mpris(cfg)
                audio_release(cfg, "fogg-turn")

            if event is not None and not event.get("backgrounded") and not read("recording"):
                if read("reply_listen") == sid:
                    remove("reply_listen")
                audio_release(cfg, "fogg-barge")
                if _handoff_followup_from_key(cfg, event, will_resume_mpris=will_resume_mpris, keep_audio=keep_for_followup):
                    handed_to_followup = True
                elif followup_holder:
                    audio_release(cfg, followup_holder)
            break
    except KeyboardInterrupt:
        pass
    finally:
        spark.close()
        if seeded is not None:
            _close_proc_quiet(seeded.get("source"))
        clear_pending_playback_barge_in()
        if read("awake") == str(os.getpid()):
            remove("awake")
        if read("reply_listen") == sid:
            remove("reply_listen")
            if not handed_to_followup:
                remove("followup")
        audio_release(cfg, "fogg-barge")
    return True


def cmd_reply(cfg, session=""):
    """One-shot voice-active reply listener (`fogg _reply SESSION`) spawned when Fogg
    waits for an answer from the user (question or confirmation) and the always-on
    wake listener is off."""
    import json
    import signal

    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)

    raw_ho = read("reply_handoff.json")
    remove("reply_handoff.json")
    if not raw_ho:
        return 0
    try:
        ho = json.loads(raw_ho)
    except ValueError:
        return 0
    if not isinstance(ho, dict):
        return 0

    sid = str(session or ho.get("session") or "").strip()
    if not sid or read("reply_listen") != sid:
        return 0

    age = max(0.0, time.time() - float(ho.get("at") or 0))
    win_s = float(ho.get("window_s") or 0)
    rem_s = win_s - age
    if rem_s <= 0.2 or age > 5.0:
        if read("reply_listen") == sid:
            remove("reply_listen")
            remove("followup")
        if ho.get("keep_audio"):
            audio_release(cfg, "fogg-reply")
        return 0

    ep = subtitles_endpoint(cfg)
    if not ep:
        if read("reply_listen") == sid:
            remove("reply_listen")
            remove("followup")
        if ho.get("keep_audio"):
            audio_release(cfg, "fogg-reply")
        return 0

    def _cfg_mtime():
        try:
            return os.stat(config_path()).st_mtime_ns
        except OSError:
            return 0

    cfg_mtime = _cfg_mtime()
    start_cancel_at = read_ms("cancel_at")
    spark = Spark()
    cur = dict(ho)
    cur["window_s"] = rem_s
    cur["total_s"] = float(ho.get("total_s") or win_s)
    keep_audio = bool(ho.get("keep_audio"))
    handed_to_wake = False
    consecutive_ignores = 0
    seeded = None

    if keep_audio:
        audio_hold(cfg, "fogg-reply", pid=os.getpid())

    try:
        while True:
            cur_seed = seeded
            seeded = None
            if cur_seed is not None:
                w = cur_seed["w"]
                ep = cur_seed["endpoint"]
                cur = {
                    **cur,
                    "window_s": float(w["max_s"]),
                    "total_s": float(w["max_s"]),
                    "label": "Listening",
                    "text": str(cur_seed.get("over_reply") or ""),
                    "kind": "answer" if cur_seed.get("over_reply") else "",
                    "confirm": bool(cur_seed.get("confirm")),
                    "spoken": True,
                }
            else:
                w = _reply_listen_settings(cfg)
            pattern = wake_pattern(w["words"])
            status, text, woke, rem_left, brain = _run_reply_capture(
                cfg, sid, cur, start_cancel_at, spark, ep, w, pattern, seeded=cur_seed,
            )
            if status == "preempted":
                if brain is not None:
                    brain.close(wait=False)
                break
            if status == "timeout":
                if brain is not None:
                    brain.close(wait=False)
                if cur.get("confirm"):
                    clear_pending_confirmation()
                if read("reply_listen") == sid:
                    remove("reply_listen")
                    remove("followup")
                    _restore_or_idle(cfg, spark, reason="timeout")
                break

            # status == "heard": run the user's answer through handle().
            if read_ms("cancel_at") > start_cancel_at or read("reply_listen") != sid or read("recording"):
                if brain is not None:
                    brain.close(wait=False)
                break

            turn_session = f"reply-{now_ms()}"
            event = None
            interrupted = False
            with locked("busy", wait=5) as busy:
                if not busy.held:
                    if brain is not None:
                        brain.close(wait=True)
                    if not read("recording"):
                        msg = "Still busy with the previous task — try again"
                        overlay("error", text=msg, hold=2600)
                        log_event(heard=text, did=[], via="reply", error=msg)
                    break

                if woke:
                    remove("followup")
                write("stage_heard", text)
                write("stage", "deciding " + turn_session)
                audio_hold(cfg, "fogg-turn", pid=os.getpid())
                o_cur = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
                spark.send({"state": "thinking", "text": text if o_cur.get("show_heard", True) else ""})

                def taken_back(final=False, _ts=turn_session):
                    if _is_interrupted(_ts):
                        return True
                    if final:
                        write("stage", "acting " + _ts)
                    return False

                try:
                    event = handle(
                        cfg, text, dry=False, facts={"via": "reply"}, brain=brain,
                        taken_back=taken_back,
                        abort_check=lambda _ts=turn_session: _is_abort_interrupt(_ts),
                    )
                    brain = None
                except TalkedOn:
                    interrupted = True
                    log_event(heard=text, did=[], via="reply", interrupted=True)
                except Exception as e:
                    event = _recover_from_crash(
                        cfg, e, heard=text, window=focused_window(), by_voice=False, facts={"via": "reply"},
                    )
                finally:
                    if brain is not None:
                        brain.close(wait=True)
                    if read("stage").endswith(" " + turn_session):
                        remove("stage")
                        remove("stage_heard")
                    _clear_interrupt(turn_session)

                if interrupted or event is None or event.get("backgrounded") or read("recording") or read("reply_listen") != sid:
                    clear_pending_playback_barge_in()
                    audio_release(cfg, "fogg-turn")
                    break

                mt = _cfg_mtime()
                if mt and mt != cfg_mtime:
                    cfg_mtime = mt
                    try:
                        cfg = load_config()
                    except Problem:
                        pass

                next_barge = take_playback_barge_in()
                if next_barge is not None:
                    seeded = next_barge
                    consecutive_ignores = 0
                    audio_release(cfg, "fogg-turn")
                    continue

                res = followup_outcome(cfg, event)
                if res["mode"] == "ignore":
                    consecutive_ignores += 1
                    audio_release(cfg, "fogg-turn")
                    if consecutive_ignores < 2 and rem_left > 0.25 and read("reply_listen") == sid and not read("recording"):
                        keep_cur = bool(cfg.get("overlay", {}).get("keep_caption", True)) or bool(cur.get("confirm"))
                        still_confirm = bool(cur.get("confirm")) and (load_pending_confirmation(cfg) is not None)
                        write("followup", f"{float(cur.get('total_s') or rem_left):.2f}")
                        spark.send(_followup_msg(
                            cfg, rem_left, total_s=float(cur.get("total_s") or rem_left),
                            label=str(cur.get("label") or "Listening"),
                            text=str(cur.get("text") or "") if keep_cur else "",
                            kind=str(cur.get("kind") or "") if keep_cur else "",
                            heard=str(cur.get("heard") or "") if keep_cur else "",
                            confirm=still_confirm, bug_id=str(cur.get("bug_id") or ""),
                        ))
                        cur = {
                            **cur,
                            "window_s": rem_left,
                            "spoken": False,
                            "confirm": still_confirm,
                            "text": str(cur.get("text") or "") if keep_cur else "",
                            "kind": str(cur.get("kind") or "") if keep_cur else "",
                            "heard": str(cur.get("heard") or "") if keep_cur else "",
                        }
                        continue
                    if read("reply_listen") == sid:
                        remove("reply_listen")
                        remove("followup")
                        _restore_or_idle(cfg, spark, reason="")
                    break

                consecutive_ignores = 0
                if listener_alive():
                    holder = _prepare_followup_audio_hold(cfg, event)
                    will_res = (not holder) and audio_will_resume_mpris(cfg)
                    audio_release(cfg, "fogg-turn")
                    if _handoff_followup_from_key(cfg, event, will_resume_mpris=will_res, keep_audio=bool(holder)):
                        handed_to_wake = True
                    elif holder:
                        audio_release(cfg, holder)
                    break

                next_win_s, next_clear_ms, next_label = answer_reply_window_s(cfg, res)
                next_confirm = bool(res.get("confirm"))
                has_media = audio_will_resume_mpris(cfg) or other_audio_playing(cfg)
                next_keep = bool(next_win_s > 0 and (next_confirm or (has_media and audio_settings(cfg)["followup_pause"])))
                if next_keep:
                    audio_hold(cfg, "fogg-reply", pid=os.getpid())
                    keep_audio = True
                elif keep_audio:
                    audio_release(cfg, "fogg-reply")
                    keep_audio = False
                audio_release(cfg, "fogg-turn")

                if next_win_s > 0 and read("reply_listen") == sid and not read("recording"):
                    ep = subtitles_endpoint(cfg)
                    if not ep:
                        break
                    o_next = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
                    next_heard = (event.get("heard") if (o_next.get("show_heard", True) and res["mode"] in ("answer", "confirm")) else "") or ""
                    next_bug_id = str(res.get("bug_id") or "")
                    write("followup", f"{next_win_s:.2f}")
                    spark.send(_followup_msg(
                        cfg, next_win_s, total_s=next_win_s, label=next_label, text=res["text"],
                        kind=res["kind"], heard=next_heard, clear_ms=next_clear_ms,
                        confirm=next_confirm, bug_id=next_bug_id,
                    ))
                    cur = {
                        "session": sid,
                        "window_s": float(next_win_s),
                        "total_s": float(next_win_s),
                        "clear_ms": int(next_clear_ms),
                        "label": next_label,
                        "text": res["text"],
                        "kind": res["kind"],
                        "heard": next_heard,
                        "confirm": next_confirm,
                        "spoken": bool(res.get("spoken")),
                        "keep_audio": next_keep,
                        "bug_id": next_bug_id,
                    }
                    continue
                break
    except KeyboardInterrupt:
        pass
    finally:
        spark.close()
        if seeded is not None:
            _close_proc_quiet(seeded.get("source"))
        clear_pending_playback_barge_in()
        if read("awake") == str(os.getpid()):
            remove("awake")
        if read("reply_listen") == sid:
            remove("reply_listen")
            if not handed_to_wake:
                remove("followup")
        audio_release(cfg, "fogg-reply")
        audio_release(cfg, "fogg-barge")
        if callable(globals().get("tasks_list")) and tasks_list():
            ensure_orb_listener(cfg)
    return 0


def _restore_or_idle(cfg, spark, *, reason="timeout"):
    """Restore the focused running task orb if any tasks are alive, else fade to idle."""
    restore = globals().get("_restore_focused_task_overlay")
    if callable(globals().get("tasks_list")) and tasks_list():
        if callable(restore) and restore(cfg):
            return
    if reason == "timeout":
        spark.send({"state": "idle", "reason": "timeout"})
    elif reason:
        spark.send({"state": "idle", "reason": reason})
    else:
        spark.send({"state": "idle"})


def can_orb_listen(cfg):
    """True when Fogg can run the orb-visible active listener (`fogg _orb_listen`)
    while the always-on wake daemon is off."""
    import shutil
    if os.environ.get("FOGG_DISABLE_ORB_LISTEN"):
        return False
    if not isinstance(cfg, dict):
        return False
    if not speech_settings(cfg)["orb_always_listen"]:
        return False
    if listener_alive():
        return False
    w_cfg = cfg.get("wake", {}) if isinstance(cfg, dict) else {}
    if "source" not in w_cfg and not shutil.which("parec"):
        return False
    return subtitles_endpoint(cfg) is not None


def ensure_orb_listener(cfg):
    """Idempotently spawn `fogg _orb_listen` while live tasks keep the orb visible."""
    if not can_orb_listen(cfg):
        return False
    if orb_listener_alive():
        return True
    with locked("orb_listen.lock", wait=False) as lk:
        if not lk.held:
            return True
        if orb_listener_alive():
            return True
        orb_env = {
            **os.environ,
            "FOGG_RUNTIME_DIR": RUN,
            "FOGG_STATE_DIR": STATE_DIR,
            "FOGG_CONFIG_DIR": CONFIG_DIR,
        }
        try:
            spawn([fogg_executable(), "_orb_listen"], "orb_listen.log", env=orb_env)
            return True
        except OSError:
            return False


def _orb_should_yield():
    """True when another mic owner, TTS playback, or non-task stage has the floor."""
    if read("recording") or speaking_now() or read("reply_listen") or read("followup"):
        return True
    st = read("stage")
    if st.startswith("deciding "):
        return True
    if st.startswith("acting "):
        has_fg = callable(globals().get("_has_foreground_task")) and _has_foreground_task()
        if not has_fg:
            return True
    return False


def _background_foreground_task_if_any():
    """Move a foreground harness task to background mode so a new spoken request runs immediately."""
    st = read("stage")
    if not st.startswith("acting "):
        return False
    has_fg = callable(globals().get("_has_foreground_task")) and _has_foreground_task()
    if not has_fg:
        return False
    _, _, whose = st.partition(" ")
    if whose:
        _request_interrupt(whose, cutoff_ms=now_ms())
        return True
    return False


def _run_orb_capture_once(cfg, pid_str, cancel_ref, spark, endpoint, w, pattern, stop_ev):
    """Actively listen while the orb is visible (running tasks) without requiring Alt or a wake word.

    Returns (status, text, woke, brain) where status is 'heard', 'yield', or 'stop'.
    """
    import collections
    import queue
    import subprocess
    import threading

    raw_ss = cfg.get("subtitles", {}) if isinstance(cfg, dict) else {}
    ss = {
        "hint": str(raw_ss.get("hint") or "Fogg."),
        "timeout_s": max(0.5, float(raw_ss.get("timeout_s", 4.0))),
        "max_chars": max(60, int(raw_ss.get("max_chars", 280))),
        "interval_ms": max(50, int(raw_ss.get("interval_ms", 75))),
        "min_audio_ms": max(120, int(raw_ss.get("min_audio_ms", 160))),
    }
    sp = speech_settings(cfg)
    o = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
    hint = build_stt_hint(cfg, ss["hint"])
    infer_timeout = max(4.0, float(ss["timeout_s"]))
    want_partials = subtitles_enabled(cfg) and bool(o.get("show_heard", True))
    want_stream = bool(sp["stream"])
    is_isolated = (w.get("device") == AEC_SOURCE) or output_is_headphones()
    orb_routes = routes_of(cfg) if isinstance(cfg, dict) else {}

    def must_stop():
        return stop_ev.is_set() or listener_alive() or read("orb_listen") != pid_str

    def cancelled():
        c_ts = read_ms("cancel_at")
        if c_ts > cancel_ref[0]:
            cancel_ref[0] = c_ts
            return True
        return False

    def has_live_tasks():
        return callable(globals().get("tasks_list")) and bool(tasks_list())

    def should_yield_watch():
        if must_stop() or cancelled():
            return True
        if _orb_should_yield():
            return True
        return not has_live_tasks()

    def should_abort_speech():
        if must_stop() or cancelled():
            return True
        if read("recording") or speaking_now() or read("reply_listen") or read("followup"):
            return True
        return False

    if should_yield_watch():
        return ("stop" if must_stop() else "yield", "", False, None)

    try:
        source = subprocess.Popen(
            w["source"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return ("yield", "", False, None)

    frames = queue.Queue()

    def read_mic():
        size = FRAME * 2
        stdout = source.stdout
        if stdout is None:
            frames.put(None)
            return
        while True:
            try:
                data = stdout.read(size)
            except (OSError, ValueError):
                data = b""
            frames.put(data if len(data) == size else None)
            if len(data) < size:
                return

    threading.Thread(target=read_mic, daemon=True).start()

    whisper_lock = threading.Lock()
    partial_lock = threading.Lock()
    partial_wakeup = threading.Event()
    partial_stop = threading.Event()
    partial_state = {
        "job": None, "gen": 0, "text": "", "raw": "", "audio_len": 0,
        "sent": "", "busy": False, "last_len": 0, "last_at": 0.0,
    }

    def hear(pcm, timeout=None):
        try:
            with whisper_lock:
                raw_txt = whisper_infer_url(
                    endpoint, normalize_pcm(bytes(pcm)), hint=hint,
                    timeout=infer_timeout if timeout is None else timeout, pad_s=0.25,
                )
            return apply_vocabulary(cfg, raw_txt)
        except Exception:
            return ""

    def partial_worker():
        while not partial_stop.is_set():
            partial_wakeup.wait(timeout=0.4)
            partial_wakeup.clear()
            with partial_lock:
                job = partial_state["job"]
                partial_state["job"] = None
                if job is None:
                    continue
                partial_state["busy"] = True
            gen, snap, snap_len = job
            txt = ""
            if whisper_lock.acquire(blocking=False):
                try:
                    raw_txt = whisper_infer_url(
                        endpoint, normalize_pcm(bytes(snap)), hint=hint, timeout=4.0, pad_s=0.25,
                    )
                    txt = apply_vocabulary(cfg, raw_txt)
                except Exception:
                    txt = ""
                finally:
                    whisper_lock.release()
            _, rest_p = split_wake(txt, pattern, allow_mid=True)
            if is_whisper_hallucination(rest_p):
                rest_p = ""
            if is_whisper_hallucination(txt):
                txt = ""
            with partial_lock:
                partial_state["busy"] = False
                if partial_state["gen"] == gen:
                    if rest_p:
                        partial_state["text"] = rest_p
                    if txt:
                        partial_state["raw"] = txt
                    partial_state["audio_len"] = snap_len

    def clear_partial():
        with partial_lock:
            partial_state["gen"] += 1
            partial_state["job"] = None
            partial_state["text"] = ""
            partial_state["raw"] = ""
            partial_state["audio_len"] = 0
            partial_state["sent"] = ""
            partial_state["last_len"] = 0
            partial_state["last_at"] = 0.0

    stream_cap = {"checked": False, "ok": False}
    orb_stream = None
    orb_stream_failed = False

    def can_stream():
        if not want_stream:
            return False
        if not stream_cap["checked"]:
            stream_cap["checked"] = True
            stream_cap["ok"] = _wake_endpoint_supports_streaming(endpoint, cfg, check_whisper_text=False)
        return stream_cap["ok"]

    def stop_stream(*, failed=False):
        nonlocal orb_stream, orb_stream_failed
        if failed:
            orb_stream_failed = True
        st, orb_stream = orb_stream, None
        if st is not None:
            st.cancel()

    def start_stream(initial_pcm=b""):
        nonlocal orb_stream, orb_stream_failed
        stop_stream()
        orb_stream_failed = False
        if not can_stream():
            return
        st = WakeStreamSession(endpoint, cfg, device=w.get("device", ""), timeout=infer_timeout)
        if st.start(initial_pcm):
            orb_stream = st

    if want_partials or want_stream:
        threading.Thread(target=partial_worker, daemon=True).start()

    phase = "watch"
    cal_target = 4
    cal_levels = []
    floor = w["min_level"]
    last = 0
    peak = 0.0
    seg = bytearray()
    quiet = 0
    hold_s = w["pause_s"]
    looked = None
    had_partial = False
    tentative_checked = 0
    brain = None
    recent = collections.deque(maxlen=5)
    lead = collections.deque(maxlen=15)
    n = 0

    def close_brain():
        nonlocal brain
        if brain is not None:
            brain.close(wait=False)
            brain = None

    def valid_orb_speech(raw_txt):
        if not raw_txt:
            return False, ""
        woke_v, rest_v = split_wake(raw_txt, pattern, allow_mid=True)
        if woke_v:
            if rest_v and is_whisper_hallucination(rest_v):
                return False, ""
            return bool(rest_v), rest_v
        if is_whisper_hallucination(rest_v) or is_noise_transcript(rest_v, followup=True):
            return False, ""
        if not is_isolated and other_audio_playing(cfg):
            return False, ""
        return bool(rest_v), rest_v

    def promote_to_awake(rest_p):
        nonlocal phase, had_partial, brain
        phase = "awake"
        _background_foreground_task_if_any()
        write("awake", pid_str)
        spark.send({"state": "listening", "style": style_of(cfg)})
        if want_partials and rest_p:
            pmsg = partial_overlay_msg(rest_p, ss["max_chars"])
            spark.send(pmsg)
            had_partial = True
            with partial_lock:
                partial_state["sent"] = (pmsg["text"], pmsg.get("full_text", ""))
                partial_state["last_len"] = len(seg)
                partial_state["last_at"] = time.monotonic()
            _maybe_wake_speculative_prefetch(
                cfg, orb_routes, pmsg.get("full_text") or pmsg["text"], pattern,
                session_id=f"orb-{partial_state['gen']}",
            )
        if brain is None and not is_safe_partial_fast_path(cfg, orb_routes, rest_p):
            try:
                brain = ready_brain(cfg, orb_routes)
            except Exception:
                brain = None

    try:
        while True:
            try:
                frame = frames.get(timeout=0.06)
            except queue.Empty:
                if phase == "watch" and should_yield_watch():
                    return ("stop" if must_stop() else "yield", "", False, None)
                if phase != "watch" and should_abort_speech():
                    return ("stop" if must_stop() else "yield", "", False, None)
                continue
            if frame is None:
                return ("yield", "", False, None)

            n += 1
            if n % 2 == 0:
                if phase == "watch" and should_yield_watch():
                    return ("stop" if must_stop() else "yield", "", False, None)
                if phase != "watch" and should_abort_speech():
                    return ("stop" if must_stop() else "yield", "", False, None)

            plain, level, last = frame_levels(frame, last)
            if len(cal_levels) < cal_target:
                cal_levels.append(level)
                lead.append(frame)
                if len(cal_levels) == cal_target:
                    cal_sorted = sorted(cal_levels)
                    lo, med, hi = cal_sorted[0], cal_sorted[len(cal_sorted) // 2], cal_sorted[-1]
                    if lo > 0 and (hi / max(lo, 1e-6)) < 2.0 and med < 0.025:
                        floor = max(w["min_level"], med)
                    else:
                        floor = max(w["min_level"], min(lo, 0.008))
                    bar_init = max(floor * w["loudness"], w["min_level"])
                    for lv in cal_levels:
                        recent.append(lv > bar_init)
                continue

            bar = max(floor * w["loudness"], w["min_level"])
            loud = level > bar
            recent.append(loud)

            if phase == "watch":
                lead.append(frame)
                if not loud:
                    floor += (level - floor) * (0.2 if level < floor else 0.02)
                if sum(recent) >= 3:
                    phase = "tentative"
                    seg = bytearray(b"".join(lead))
                    quiet, peak = 0, level
                    hold_s, looked = w["pause_s"], None
                    had_partial, tentative_checked = False, 0
                    clear_partial()
                    start_stream(bytes(seg))
                continue

            quiet = 0 if loud else quiet + 1
            peak = max(peak, level)
            seg += frame
            seconds = len(seg) / (RATE * 2)
            quiet_s = quiet * FRAME_S

            if orb_stream is not None:
                if orb_stream.failed:
                    stop_stream(failed=True)
                elif not orb_stream.finished:
                    orb_stream.feed(frame)

            if phase == "tentative":
                cand_raw = ""
                if orb_stream is not None and not orb_stream.failed and not orb_stream.finished:
                    s_raw, s_len, s_failed = orb_stream.latest()
                    if s_failed:
                        stop_stream(failed=True)
                    elif s_raw:
                        cand_raw = s_raw
                elif seconds >= 0.45 or (quiet_s >= 0.30 and seconds >= 0.25):
                    step_b = int(0.35 * RATE * 2)
                    if not tentative_checked or (len(seg) - tentative_checked) >= step_b:
                        tentative_checked = len(seg)
                        cand_raw = hear(seg, timeout=4.0)
                        if should_abort_speech():
                            return ("stop" if must_stop() else "yield", "", False, None)
                ok_sp, rest_c = valid_orb_speech(cand_raw)
                if ok_sp:
                    promote_to_awake(rest_c)
                    # If the user already finished a short command, let the awake branch finalize below.
                else:
                    if (quiet_s >= 0.45 and seconds >= 0.30) or seconds >= 2.0:
                        if orb_stream is not None and not orb_stream.failed and not orb_stream.finished:
                            f_txt, f_ok = orb_stream.finish(timeout=infer_timeout)
                            orb_stream = None
                            final_cand = f_txt if f_ok else hear(seg, timeout=4.0)
                        else:
                            final_cand = cand_raw or hear(seg, timeout=4.0)
                        if should_abort_speech():
                            return ("stop" if must_stop() else "yield", "", False, None)
                        ok_f, rest_f = valid_orb_speech(final_cand)
                        if ok_f:
                            woke_f, _ = split_wake(final_cand, pattern, allow_mid=True)
                            _background_foreground_task_if_any()
                            out_brain, brain = brain, None
                            return ("heard", rest_f, woke_f, out_brain)
                        # False trigger (keyboard click, cough, ambient noise): adapt floor silently.
                        stop_stream()
                        close_brain()
                        clear_partial()
                        recent.clear()
                        lead.clear()
                        if peak > floor:
                            floor += (min(peak, bar * 1.5) - floor) * 0.08
                        phase = "watch"
                    continue

            # phase == "awake"
            if n % 2 == 0:
                spark.send({"state": "level", "rms": plain})
            if want_partials or want_stream:
                now_t = time.monotonic()
                to_send = None
                if orb_stream is not None and not orb_stream.failed and not orb_stream.finished:
                    s_raw, s_len, s_failed = orb_stream.latest()
                    if s_failed:
                        stop_stream(failed=True)
                    else:
                        _, rest_p = split_wake(s_raw, pattern, allow_mid=True) if s_raw else (False, "")
                        if is_whisper_hallucination(rest_p):
                            rest_p = ""
                        if is_whisper_hallucination(s_raw):
                            s_raw = ""
                        with partial_lock:
                            if rest_p:
                                partial_state["text"] = rest_p
                            if s_raw:
                                partial_state["raw"] = s_raw
                            if s_len > 0:
                                partial_state["audio_len"] = s_len
                            if want_partials and partial_state["text"]:
                                cand_msg = partial_overlay_msg(partial_state["text"], ss["max_chars"])
                                cand_key = (cand_msg["text"], cand_msg.get("full_text", ""))
                                if cand_key != partial_state["sent"]:
                                    partial_state["sent"] = cand_key
                                    to_send = cand_msg
                if orb_stream is None or orb_stream.failed:
                    with partial_lock:
                        if want_partials and partial_state["text"]:
                            cand_msg = partial_overlay_msg(partial_state["text"], ss["max_chars"])
                            cand_key = (cand_msg["text"], cand_msg.get("full_text", ""))
                            if cand_key != partial_state["sent"]:
                                partial_state["sent"] = cand_key
                                to_send = cand_msg
                        min_step = max(RATE // 2, int(RATE * 2 * (ss["interval_ms"] / 1000.0)))
                        if (not partial_state["busy"] and len(seg) >= int(RATE * 2 * ss["min_audio_ms"] / 1000.0)
                                and len(seg) - partial_state["last_len"] >= min_step
                                and (now_t - partial_state["last_at"]) * 1000.0 >= ss["interval_ms"]):
                            snap = bytes(seg[-26 * RATE * 2:]) if len(seg) > 28 * RATE * 2 else bytes(seg)
                            partial_state["last_len"] = len(seg)
                            partial_state["last_at"] = now_t
                            partial_state["job"] = (partial_state["gen"], snap, len(seg))
                            partial_wakeup.set()
                if to_send:
                    spark.send(to_send)
                    heard_partial = to_send.get("full_text") or to_send["text"]
                    write("stage_heard", heard_partial)
                    had_partial = True
                    _maybe_wake_speculative_prefetch(
                        cfg, orb_routes, heard_partial, pattern,
                        session_id=f"orb-{partial_state['gen']}",
                    )

            if loud:
                hold_s, looked = w["pause_s"], None
                if orb_stream is None and not orb_stream_failed and can_stream():
                    start_stream(bytes(seg))
            early_fp = False
            if (quiet_s >= _WAKE_FAST_PATH_PAUSE_S and quiet_s < hold_s
                    and hold_s <= w["pause_s"] and seconds >= _WAKE_FAST_PATH_MIN_AUDIO_S):
                cand_raw = looked
                if cand_raw is None and orb_stream is not None and not orb_stream.failed:
                    cand_raw = orb_stream.latest()[0]
                if not cand_raw:
                    with partial_lock:
                        cand_raw = partial_state["raw"]
                early_fp = _wake_early_fast_path_ready(
                    cfg, orb_routes, cand_raw, pattern,
                    audio_s=seconds, quiet_s=quiet_s, pause_s=hold_s,
                    followup=True, confirm=False,
                )
            if quiet_s >= hold_s or early_fp or seconds >= w["max_s"]:
                if looked is not None:
                    text = looked
                elif orb_stream is not None and not orb_stream.failed and not orb_stream.finished:
                    s_txt, s_ok = orb_stream.finish(timeout=infer_timeout)
                    orb_stream = None
                    text = s_txt if s_ok else hear(seg)
                else:
                    text = hear(seg)
                looked = text
                if should_abort_speech():
                    return ("stop" if must_stop() else "yield", "", False, None)
                woke, rest = split_wake(text, pattern, allow_mid=True)
                if not woke and is_noise_transcript(rest, followup=True):
                    rest = ""
                elif woke and rest and is_whisper_hallucination(rest):
                    rest = ""
                if rest and hold_s < w["unfinished_s"] and seconds < w["max_s"] and unfinished(rest):
                    hold_s = w["unfinished_s"]
                    continue
                hold_s, looked = w["pause_s"], None
                stop_stream()
                if rest:
                    out_brain, brain = brain, None
                    return ("heard", rest, woke, out_brain)

                if read("awake") == pid_str:
                    remove("awake")
                close_brain()
                clear_partial()
                recent.clear()
                lead.clear()
                if peak > floor:
                    floor += (min(peak, bar * 1.5) - floor) * 0.08
                restore = globals().get("_restore_focused_task_overlay")
                if callable(restore):
                    restore(cfg)
                had_partial = False
                phase = "watch"
    finally:
        stop_stream()
        partial_stop.set()
        partial_wakeup.set()
        close_brain()
        if read("awake") == pid_str:
            remove("awake")
        _close_proc_quiet(source)


def _dispatch_orb_turn(cfg, text, brain, done_ev):
    """Execute one spoken turn captured by `cmd_orb_listen` without blocking the orb listener."""
    turn_session = f"orb-{now_ms()}"
    spark = Spark()
    event = None
    interrupted = False
    followup_holder = ""
    keep_for_followup = False
    will_resume_mpris = False
    try:
        if read("recording"):
            if brain is not None:
                brain.close(wait=False)
            return
        with locked("busy", wait=5) as busy:
            if not busy.held:
                if brain is not None:
                    brain.close(wait=True)
                if not read("recording"):
                    msg = "Still busy with the previous task — try again"
                    overlay("error", text=msg, hold=2600)
                    log_event(heard=text, did=[], via="orb_listen", error=msg)
                return

            write("stage_heard", text)
            write("stage", "deciding " + turn_session)
            audio_hold(cfg, "fogg-turn", pid=os.getpid())
            o_cur = cfg.get("overlay", {}) if isinstance(cfg, dict) else {}
            spark.send({"state": "thinking", "text": text if o_cur.get("show_heard", True) else ""})

            def taken_back(final=False, _ts=turn_session):
                if _is_interrupted(_ts):
                    return True
                if final:
                    write("stage", "acting " + _ts)
                return False

            try:
                event = handle(
                    cfg, text, dry=False, facts={"via": "orb_listen"}, brain=brain,
                    taken_back=taken_back,
                    abort_check=lambda _ts=turn_session: _is_abort_interrupt(_ts),
                )
                brain = None
            except TalkedOn:
                interrupted = True
                log_event(heard=text, did=[], via="orb_listen", interrupted=True)
            except Exception as e:
                event = _recover_from_crash(
                    cfg, e, heard=text, window=focused_window(), by_voice=False, facts={"via": "orb_listen"},
                )
            finally:
                if brain is not None:
                    brain.close(wait=True)
                if read("stage").endswith(" " + turn_session):
                    remove("stage")
                    remove("stage_heard")
                _clear_interrupt(turn_session)
                followup_holder = _prepare_followup_audio_hold(cfg, event)
                keep_for_followup = bool(followup_holder)
                will_resume_mpris = (not keep_for_followup) and audio_will_resume_mpris(cfg)
                audio_release(cfg, "fogg-turn")

        if not interrupted and event is not None and not event.get("backgrounded") and not read("recording"):
            spark.close()
            if run_playback_barge_in(cfg):
                if followup_holder:
                    audio_release(cfg, followup_holder)
            elif not _handoff_followup_from_key(cfg, event, will_resume_mpris=will_resume_mpris, keep_audio=keep_for_followup) and followup_holder:
                audio_release(cfg, followup_holder)
        else:
            clear_pending_playback_barge_in()
            if followup_holder:
                audio_release(cfg, followup_holder)
    finally:
        spark.close()
        done_ev.set()


def cmd_orb_listen(cfg):
    """Orb-visible active listener (`fogg _orb_listen`): keeps listening whenever live tasks
    keep the orb on screen so the user can speak new requests hands-free without Alt or a wake word."""
    import signal
    import threading

    stop_ev = threading.Event()
    pid_str = str(os.getpid())

    def _on_stop(*_):
        stop_ev.set()

    if threading.current_thread() is threading.main_thread():
        try:
            signal.signal(signal.SIGTERM, _on_stop)
            signal.signal(signal.SIGINT, _on_stop)
        except (OSError, ValueError):
            pass

    with locked("orb_listen.lock"):
        if orb_listener_alive() and read("orb_listen") != pid_str:
            return 0
        write("orb_listen", pid_str)

    def _cfg_mtime():
        try:
            return os.stat(config_path()).st_mtime_ns
        except OSError:
            return 0

    cfg_mtime = _cfg_mtime()
    cancel_ref = [read_ms("cancel_at")]
    spark = Spark()
    active_turn_events = []
    idle_since = None

    try:
        while not stop_ev.is_set():
            if listener_alive() or read("orb_listen") != pid_str:
                break
            mt = _cfg_mtime()
            if mt and mt != cfg_mtime:
                cfg_mtime = mt
                try:
                    cfg = load_config()
                except Problem:
                    pass
            if not speech_settings(cfg)["orb_always_listen"]:
                break

            active_turn_events = [ev for ev in active_turn_events if not ev.is_set()]
            has_tasks = callable(globals().get("tasks_list")) and bool(tasks_list())
            orb_busy_elsewhere = (
                bool(active_turn_events)
                or bool(read("stage"))
                or speaking_now()
                or bool(read("reply_listen"))
                or bool(read("followup"))
                or bool(read("recording"))
            )
            if not has_tasks:
                if not orb_busy_elsewhere:
                    now_m = time.monotonic()
                    if idle_since is None:
                        idle_since = now_m
                    elif (now_m - idle_since) >= 0.45:
                        break
                else:
                    idle_since = None
                time.sleep(0.06)
                continue
            idle_since = None

            if _orb_should_yield():
                time.sleep(0.06)
                continue

            ep = subtitles_endpoint(cfg)
            if not ep:
                time.sleep(0.25)
                continue

            w = _reply_listen_settings(cfg)
            pattern = wake_pattern(w["words"])
            status, text, _woke, brain = _run_orb_capture_once(
                cfg, pid_str, cancel_ref, spark, ep, w, pattern, stop_ev,
            )
            if status == "stop":
                if brain is not None:
                    brain.close(wait=False)
                break
            if status == "yield":
                if brain is not None:
                    brain.close(wait=False)
                time.sleep(0.05)
                continue
            if status == "heard" and text:
                done_ev = threading.Event()
                active_turn_events.append(done_ev)
                threading.Thread(
                    target=_dispatch_orb_turn,
                    args=(cfg, text, brain, done_ev),
                    name="fogg-orb-turn",
                    daemon=True,
                ).start()
                # Give the dispatched turn a brief moment to claim `stage`/`busy` before resuming watch.
                time.sleep(0.06)
    except KeyboardInterrupt:
        pass
    finally:
        spark.close()
        if read("awake") == pid_str:
            remove("awake")
        if read("orb_listen") == pid_str:
            remove("orb_listen")
    return 0


def _ensure_wake_userspace_stt(cfg, *, wait_install_s=90.0):
    """Obtain or start the CPU user-space faster-whisper socket for wake-word listening."""
    if _stt_unix_healthy():
        return stt_userspace_endpoint_url()
    prog = read_stt_install_progress()
    if prog.get("active"):
        deadline = time.monotonic() + max(5.0, float(wait_install_s))
        while time.monotonic() < deadline:
            if _stt_unix_healthy():
                return stt_userspace_endpoint_url()
            if not read_stt_install_progress().get("active"):
                break
            time.sleep(0.5)
    if _stt_unix_healthy():
        return stt_userspace_endpoint_url()
    if stt_userspace_installed():
        try:
            ep = start_userspace_stt(cfg, wait_s=90.0)
            if ep:
                return ep
        except Problem as exc:
            note(f"could not start user-space STT for wake word: {exc}")
            return None
    if not IS_DEV_SANDBOX:
        try:
            ep = ensure_stt_ready(cfg)
            if ep:
                return ep
        except Problem as exc:
            note(f"could not provision user-space STT for wake word: {exc}")
    return None


def cmd_listen(cfg, argv):
    """Wait for the wake word, for as long as this runs.

    -v  print what was heard and what was made of it (nothing is kept otherwise)
    -n  do not act: print what would be done
    """
    import collections
    import queue
    import signal
    import subprocess
    import threading
    dry = "-n" in argv
    verbose = dry or "-v" in argv
    w = wake_settings(cfg)
    pattern = wake_pattern(w["words"])

    def say(*parts):
        if verbose:
            print(time.strftime("%H:%M:%S"), *parts, flush=True)

    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    server = source = turn = None
    spark = Spark()
    state = {"brain": None, "cfg": cfg}
    prev_auto_refill = _CLAUDE_ROUTER_POOL.auto_refill
    _CLAUDE_ROUTER_POOL.auto_refill = not dry
    agy_pool = _providers()._AGY_ROUTER_POOL
    prev_agy_refill = agy_pool.auto_refill
    agy_pool.auto_refill = not dry

    def let_go():
        if state["brain"]:
            state["brain"].close(wait=True)
            state["brain"] = None

    whisper_lock = threading.Lock()
    partial_lock = threading.Lock()
    partial_wakeup = threading.Event()
    partial_stop = threading.Event()
    partial_state = {"job": None, "gen": 0, "text": "", "raw": "", "audio_len": 0,
                     "sent": "", "busy": False, "last_len": 0, "last_at": 0.0}
    infer_stats = {"last_s": 0.0, "shared_fails": 0}
    stream_cap = {"url": None, "ok": False}
    wake_stream = None
    wake_stream_failed = False
    wake_routes = routes_of(state["cfg"]) if isinstance(state["cfg"], dict) else {}

    def refresh_wake_routes():
        nonlocal wake_routes
        try:
            wake_routes = routes_of(state["cfg"]) if isinstance(state["cfg"], dict) else {}
        except Exception:
            wake_routes = {}

    def can_wake_stream():
        if not speech_settings(state["cfg"])["stream"]:
            return False
        u = str(w.get("url") or "").strip()
        if not u:
            return False
        if stream_cap["url"] != u:
            stream_cap["url"] = u
            stream_cap["ok"] = _wake_endpoint_supports_streaming(u, state["cfg"], check_whisper_text=True)
        return stream_cap["ok"]

    def stop_wake_stream(*, failed=False):
        nonlocal wake_stream, wake_stream_failed
        if failed:
            wake_stream_failed = True
        st, wake_stream = wake_stream, None
        if st is not None:
            st.cancel()

    def start_wake_stream(initial_pcm=b""):
        nonlocal wake_stream, wake_stream_failed
        stop_wake_stream()
        wake_stream_failed = False
        if not can_wake_stream():
            return
        st = WakeStreamSession(w.get("url"), state["cfg"], device=w.get("device", ""), timeout=4.0)
        if st.start(initial_pcm):
            wake_stream = st

    def _use_bg_hp_poll():
        return (
            output_is_headphones is _ORIG_OUTPUT_IS_HEADPHONES
            or getattr(output_is_headphones, "_fogg_allow_bg_poll", False) is True
        )

    def _use_bg_media_poll():
        return (
            _is_orig_other_audio_playing()
            or getattr(globals().get("other_audio_playing"), "_fogg_allow_bg_poll", False) is True
        )

    audio_poller = _WakeAudioPoller(
        lambda: state["cfg"],
        initial_headphones=bool(w.get("headphones")),
        hp_interval_s=3.0,
        media_interval_s=0.6,
        poll_hp=_use_bg_hp_poll(),
        poll_media=_use_bg_media_poll(),
    )
    audio_poller_started = False

    def hear(pcm):
        nonlocal server
        t0 = time.monotonic()
        try:
            with whisper_lock:
                text = whisper_text(w, pcm)
            text = apply_vocabulary(state["cfg"], text)
            infer_stats["last_s"] = time.monotonic() - t0
            infer_stats["shared_fails"] = 0
            return text
        except Exception as e:
            note(f"the recognizer failed: {e}")
            if server is None and w.get("url"):
                infer_stats["shared_fails"] += 1
                if infer_stats["shared_fails"] >= 3:
                    import shutil
                    prev_url = w.get("url", "")
                    if prev_url.startswith("unix://") and stt_userspace_installed():
                        try:
                            ep = start_userspace_stt(state["cfg"], wait_s=30.0)
                            if ep:
                                w["url"] = ep
                                infer_stats["shared_fails"] = 0
                                note(f"restarted user-space recognizer at {ep}")
                                return ""
                        except Exception as e2:
                            note(f"could not restart user-space recognizer: {e2}")
                    if shutil.which("whisper-server") and os.path.exists(w["model"]):
                        try:
                            w["url"] = ""
                            server = start_whisper(w)
                            write("whisper_port", str(w["port"]))
                            infer_stats["shared_fails"] = 0
                            note(f"shared recognizer unavailable; started local whisper on port {w['port']}")
                        except Exception as e2:
                            note(f"could not start fallback recognizer: {e2}")
            return ""

    def partial_worker():
        while not partial_stop.is_set():
            partial_wakeup.wait(timeout=0.5)
            partial_wakeup.clear()
            with partial_lock:
                job = partial_state["job"]
                partial_state["job"] = None
                if job is None:
                    continue
                partial_state["busy"] = True
            gen, snap, snap_len = job
            text = ""
            if whisper_lock.acquire(blocking=False):
                try:
                    text = whisper_text(w, snap, timeout=4)
                    text = apply_vocabulary(state["cfg"], text)
                except Exception:
                    text = ""
                finally:
                    whisper_lock.release()
            _, rest = split_wake(text, pattern)
            if is_whisper_hallucination(rest):
                rest = ""
            if is_whisper_hallucination(text):
                text = ""
            with partial_lock:
                partial_state["busy"] = False
                if partial_state["gen"] == gen:
                    if rest:
                        partial_state["text"] = rest
                    if text:
                        partial_state["raw"] = text
                        partial_state["audio_len"] = snap_len

    def clear_partial():
        with partial_lock:
            partial_state["gen"] += 1
            partial_state["job"] = None
            partial_state["text"] = ""
            partial_state["raw"] = ""
            partial_state["audio_len"] = 0
            partial_state["sent"] = ""
            partial_state["last_len"] = 0
            partial_state["last_at"] = 0.0

    def wake_up():
        """The wake word was said: show it, sound it, and get the model ready."""
        remove("followup")
        write("awake", str(os.getpid()))
        try:
            state["cfg"] = load_config()
            refresh_wake_routes()
            base_h = str(state["cfg"].get("wake", {}).get("hint") or "").strip() or default_wake_hint(w["words"])
            w["hint"] = build_stt_hint(state["cfg"], base_h)
        except Problem:
            pass
        style = style_of(state["cfg"])
        if not spark.send({"state": "listening", "style": style}) and not dry:
            if overlay_start():
                spark.send({"state": "listening", "style": style})
        if not dry:
            prewarm_voice_models(state["cfg"], stt=True, tts=voice_enabled(state["cfg"]))
            cue(state["cfg"], "awake")
            audio_hold(state["cfg"], "fogg-wake", pid=os.getpid())
            nonlocal audio_held_wake
            audio_held_wake = True
        get_ready()

    def get_ready():
        if not state["brain"]:
            state["brain"] = ready_brain(state["cfg"], routes_of(state["cfg"]))

    def take_turn(text, via="wake"):
        """Hand what was said to the same path the talk key takes, in a thread
        of its own, so that the microphone is still listened to meanwhile: if
        the user goes on speaking before anything is done, it is taken back
        (take_back) and goes again with the rest."""
        remove("awake")
        write("stage_heard", text)
        brain, state["brain"] = state["brain"], None
        wake_session = f"wake-{now_ms()}"
        t = {"stage": "deciding", "dropped": False, "interrupted": False, "event": None,
             "session": wake_session, "lock": threading.Lock(), "done": threading.Event()}

        def taken_back(final=False):
            with t["lock"]:
                if _is_interrupted(wake_session):
                    t["interrupted"] = True
                    return True
                if final and not t["dropped"]:
                    t["stage"] = "acting"
                    write("stage", "acting " + wake_session)
                return t["dropped"] or t["interrupted"]

        def run():
            try:
                if not read("recording"):
                    with locked("busy", wait=False) as probe:
                        already_free = probe.held
                    if not already_free:
                        st_kind, _, whose = read("stage").partition(" ")
                        if st_kind != "deciding":
                            _request_interrupt(whose, cutoff_ms=_session_ms(wake_session))
                with locked("busy", wait=5) as busy:
                    if not busy.held:
                        if brain:
                            brain.close(wait=True)
                        if not read("recording"):
                            msg = "Still busy with the previous task — try again"
                            overlay("error", text=msg, hold=2600)
                            log_event(heard=text, did=[], wake=True, via=via, error=msg)
                        return
                    write("stage", "deciding " + wake_session)
                    try:
                        t["event"] = handle(state["cfg"], text, dry=dry, facts={"wake": True, "via": via},
                                            brain=brain, taken_back=taken_back,
                                            abort_check=lambda: _is_abort_interrupt(wake_session))
                        if (not dry and isinstance(t["event"], dict)
                                and any(d.get("model_switched") for d in (t["event"].get("did") or []))):
                            try:
                                state["cfg"] = load_config()
                                refresh_wake_routes()
                                if state["brain"]:
                                    state["brain"].close()
                                    state["brain"] = None
                            except Problem:
                                pass
                    except TalkedOn:
                        if t["interrupted"] and not t["dropped"]:
                            log_event(heard=text, did=[], wake=True, via=via, interrupted=True)
                    except Exception as e:   # the listener must outlive any one mishap
                        t["event"] = _recover_from_crash(
                            state["cfg"], e, heard=text, window=focused_window(), by_voice=True,
                            facts={"wake": True, "via": via},
                        )
                    finally:
                        if read("stage").endswith(" " + wake_session):
                            remove("stage")
                        _clear_interrupt(wake_session)
            finally:
                t["done"].set()

        threading.Thread(target=run, daemon=True).start()
        return t

    def take_back(t):
        """Whether the turn could still be taken back: nothing was done yet."""
        with t["lock"]:
            if t["stage"] == "deciding":
                t["dropped"] = True
            return t["dropped"]

    def outcome(t):
        """Classify the finished turn for the follow-up listening window."""
        event = t["event"]
        if event and dry:
            say("would do:", [(d["route"], d["args"]) for d in (event.get("did") or [])])
        return followup_outcome(state["cfg"], event)

    try:
        import shutil
        shared_url = wake_whisper_url(cfg, w)
        if shared_url:
            w["url"] = shared_url
            remove("whisper_port")
            backend_desc = f"shared {shared_url}"
        elif shutil.which("whisper-server") and os.path.exists(w["model"]):
            w["url"] = ""
            server = start_whisper(w)
            write("whisper_port", str(w["port"]))
            mode = "GPU" if w["gpu"] else f"CPU/{w['threads']}t"
            backend_desc = f"local :{w['port']} ({os.path.basename(w['model'])}, {mode})"
        else:
            ep = _ensure_wake_userspace_stt(cfg)
            if ep:
                w["url"] = ep
                remove("whisper_port")
                backend_desc = f"user-space {ep}"
            else:
                msg = (
                    "Wake word needs local Whisper STT (whisper-server + GGML model or user-space faster-whisper). "
                    "Run `fogg subtitles ensure` or `fogg init`."
                )
                print(f"fogg listen: {msg}", file=sys.stderr, flush=True)
                return 78
        threading.Thread(target=partial_worker, daemon=True).start()
        try:
            source = subprocess.Popen(w["source"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise Problem(f"Command not found: {w['source'][0]}") from None
        frames = queue.Queue()

        def read_microphone():
            size = FRAME * 2
            while True:
                data = source.stdout.read(size)
                frames.put(data if len(data) == size else None)
                if len(data) < size:
                    return

        threading.Thread(target=read_microphone, daemon=True).start()
        if _use_bg_hp_poll() or _use_bg_media_poll():
            audio_poller.start()
            audio_poller_started = True
        say(f"listening for {', '.join(w['words'])} on {w['device']} via {backend_desc}")

        # idle: silence.  heard: someone is speaking, not yet known to whom.
        # awake: what is being said is for fogg.
        # turn: it was handed to the model; fogg decides, acts or answers.
        # follow: the wake word was said alone, fogg has just answered, or it
        #         was asked to stay; whatever comes next is for fogg, with or
        #         without its name.
        phase, seg, quiet, checked_at, follow_left, n = "idle", bytearray(), 0, 0, 0, 0
        follow_total_s, follow_window, follow_label, had_partial = 0.0, False, "Listening", False
        follow_confirm, follow_expect_reply, follow_keep_audio, consecutive_ignores, media_playing = False, False, False, 0, False
        follow_text, follow_kind, follow_heard = "", "", ""
        prev_follow = (0, 0.0, False, "Listening", False, False, False, "", "", "")
        floor, key_has_it, last, peak, relight_at, soft_noted = w["min_level"], False, 0, 0.0, 0, 0
        loud_since_check, checked_quiet = False, False
        halluc_streak, audio_held_wake = 0, False
        recent = collections.deque(maxlen=5)
        lead = collections.deque(maxlen=15)   # 0.45 s kept from before speech is noticed
        soft = collections.deque(maxlen=33)   # the last second: was there sound just under the bar?
        # The turn fogg is taking, the pause that ends what is being said, and
        # what the recognizer last made of it if nothing was said since.
        turn, hold_s, looked = None, w["pause_s"], None
        on = collections.deque(maxlen=8)      # going on speaking while fogg decides
        act_seg, act_quiet, act_active, act_checked_at = bytearray(), 0, False, 0
        # A voice playing through fogg: whose (a process id), its kind
        # ('answer' vs external 'recording'), and any speech the user makes over it.
        voice, voice_kind, deaf_until = "", "", 0
        barge = BargeInDetector(check_s=w["check_s"], settle_frames=3, lead=lead)

        def _cfg_mtime():
            try:
                return os.stat(config_path()).st_mtime_ns
            except OSError:
                return 0

        cfg_mtime = _cfg_mtime()
        hp_checked_at = time.monotonic()

        def sync_poller_follow():
            if audio_poller_started:
                active = bool(
                    phase == "follow"
                    and follow_window
                    and not follow_confirm
                    and not follow_expect_reply
                    and not dry
                )
                audio_poller.set_follow_active(active)

        def poll_media_playing():
            if audio_poller_started and _use_bg_media_poll():
                return audio_poller.media_playing()
            return bool(other_audio_playing(state["cfg"]))

        def sync_live_wake(refresh_hp=False):
            nonlocal cfg_mtime, hp_checked_at
            mt = _cfg_mtime()
            reloaded = False
            if mt and mt != cfg_mtime:
                cfg_mtime = mt
                try:
                    state["cfg"] = load_config()
                    refresh_wake_routes()
                    reloaded = True
                except Problem:
                    pass
            if audio_poller_started and _use_bg_hp_poll():
                if refresh_hp:
                    audio_poller.request_headphones_refresh()
                w["headphones"] = audio_poller.headphones()
            else:
                now_m = time.monotonic()
                if refresh_hp or (now_m - hp_checked_at) >= 3.0:
                    hp_checked_at = now_m
                    w["headphones"] = output_is_headphones()
            wc = state["cfg"].get("wake", {}) if isinstance(state["cfg"], dict) else {}
            w["barge_in"] = _barge_in_active(state["cfg"], w["device"], headphones=w["headphones"])
            if "barge_x" in wc:
                w["barge_x"] = float(wc["barge_x"])
            else:
                w["barge_x"] = _default_barge_x(w["device"], w["headphones"])
            if "loudness" in wc:
                w["loudness"] = float(wc["loudness"])
            if "pause_s" in wc:
                w["pause_s"] = float(wc["pause_s"])
            if "unfinished_s" in wc:
                w["unfinished_s"] = float(wc["unfinished_s"])
            if reloaded:
                barge.voice_echo_floor = 0.0
                base_h = str(wc.get("hint") or "").strip() or default_wake_hint(w["words"])
                w["hint"] = build_stt_hint(state["cfg"], base_h)

        remove("stay")
        remove("followup")
        remove("awake")
        remove("followup_handoff.json")
        remove("reply_handoff.json")
        remove("reply_listen")
        write("listening", os.getpid())
        if not dry:
            audio_recover(state["cfg"])

        def note(what):
            """Keep the last things heard and what was made of them, for
            `fogg wake heard`. In the runtime folder only: gone at logout."""
            line = time.strftime("%H:%M:%S") + "  " + what
            if verbose:
                print(line, flush=True)
            try:
                with open(path("wake.log"), encoding="utf-8") as f:
                    kept = f.read().splitlines()[-99:]
            except OSError:
                kept = []
            fd = os.open(path("wake.log"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(kept + [line]) + "\n")

        note(f"listening for {', '.join(w['words'])} on {w['device']} via {backend_desc} "
             f"(loudness {w['loudness']}x, min_level {w['min_level']}, check {w['check_s']} s)")

        def heard_as(text, woke, whole=False, ms=None):
            timing = f", {ms} ms" if ms is not None else ""
            note(f"heard{' in full' if whole else ''} {text[:70]!r} ({len(seg) / (RATE * 2):.1f} s, "
                 f"{peak / bar:.1f}x the bar{timing}) -> {'for Fogg' if woke else 'not for Fogg'}")

        def reset():
            nonlocal phase, seg, quiet, checked_at, follow_left, peak, hold_s, looked
            nonlocal loud_since_check, checked_quiet, halluc_streak, audio_held_wake
            nonlocal follow_total_s, follow_window, follow_label, had_partial, prev_follow
            nonlocal follow_confirm, follow_expect_reply, follow_keep_audio, consecutive_ignores, media_playing
            nonlocal follow_text, follow_kind, follow_heard
            phase, seg, quiet, checked_at, follow_left, peak = "idle", bytearray(), 0, 0, 0, 0.0
            follow_total_s, follow_window, follow_label, had_partial = 0.0, False, "Listening", False
            follow_confirm, follow_expect_reply, follow_keep_audio, consecutive_ignores, media_playing = False, False, False, 0, False
            follow_text, follow_kind, follow_heard = "", "", ""
            prev_follow = (0, 0.0, False, "Listening", False, False, False, "", "", "")
            hold_s, looked = w["pause_s"], None
            loud_since_check, checked_quiet = False, False
            halluc_streak = 0
            remove("followup")
            remove("awake")
            stop_wake_stream()
            clear_partial()
            recent.clear()
            lead.clear()
            sync_poller_follow()
            if not dry and not staying():
                audio_release(state["cfg"], "fogg-wake")
                audio_held_wake = False

        def staying():
            return os.path.exists(path("stay"))

        def keep_caption_enabled():
            return bool(state["cfg"].get("overlay", {}).get("keep_caption", True))

        def live_stay_s():
            return float(state["cfg"].get("wake", {}).get("stay_s", w["stay_s"]))

        def live_follow_s():
            return float(state["cfg"].get("wake", {}).get("follow_s", w["follow_s"]))

        def followup_msg(remaining_s, total_s=0.0, label="Listening", text="", kind="",
                         heard="", clear_ms=0, confirm=False, bug_id=""):
            return _followup_msg(state["cfg"], remaining_s, total_s=total_s, label=label,
                                 text=text, kind=kind, heard=heard, clear_ms=clear_ms,
                                 confirm=confirm, bug_id=bug_id)

        def wait_for_more(seconds, keep_audio=False, is_followup=False, total_s=0.0, label="Listening",
                          confirm=False, expect_reply=False, text="", kind="", heard=""):
            """Whatever is said in the next `seconds` is for fogg."""
            nonlocal phase, seg, quiet, follow_left, hold_s, looked, halluc_streak, audio_held_wake
            nonlocal follow_total_s, follow_window, follow_label, had_partial, follow_confirm, follow_expect_reply, follow_keep_audio
            nonlocal follow_text, follow_kind, follow_heard
            phase, seg, quiet, follow_left = "follow", bytearray(), 0, max(1, int(seconds / FRAME_S))
            follow_window = bool(is_followup)
            follow_total_s = (total_s if total_s > 0 else seconds) if follow_window else 0.0
            follow_label = label or "Listening"
            follow_confirm = bool(confirm)
            follow_expect_reply = bool(expect_reply) if follow_window else False
            follow_keep_audio = bool(keep_audio)
            follow_text = str(text or "") if follow_window else ""
            follow_kind = str(kind or "") if follow_window else ""
            follow_heard = str(heard or "") if follow_window else ""
            had_partial = False
            hold_s, looked = w["pause_s"], None
            halluc_streak = 0
            remove("awake")
            if follow_window and not staying():
                write("followup", f"{follow_total_s:.2f}")
            else:
                remove("followup")
            stop_wake_stream()
            clear_partial()
            recent.clear()
            lead.clear()
            sync_poller_follow()
            if not dry:
                if keep_audio:
                    if not audio_held_wake:
                        audio_hold(state["cfg"], "fogg-wake", pid=os.getpid())
                        audio_held_wake = True
                else:
                    audio_release(state["cfg"], "fogg-wake")
                    audio_held_wake = False

        def shown_for():
            """How long the result of an action stays on screen, in frames."""
            return int(state["cfg"].get("overlay", {}).get("done_ms", 1300) / 1000 / FRAME_S) + 3

        last_cancel_at = read_ms("cancel_at")

        while True:
            frame = frames.get()
            if frame is None:
                raise Problem("The microphone stopped")
            n += 1
            if n % 15 == 0:
                sync_live_wake()
            if n % 2 == 0:
                cancel_ts = read_ms("cancel_at")
                if cancel_ts > last_cancel_at:
                    last_cancel_at = cancel_ts
                    if turn is not None:
                        if not take_back(turn):
                            with turn["lock"]:
                                turn["interrupted"] = True
                            if not _is_interrupted(turn.get("session", "")):
                                _request_interrupt(turn.get("session", ""))
                        turn = None
                        act_seg, act_quiet, act_active, act_checked_at = bytearray(), 0, False, 0
                    if phase != "idle" or voice or staying() or relight_at:
                        note("deactivated by activation button")
                        remove("stay")
                        remove("followup")
                        remove("followup_handoff.json")
                        remove("awake")
                        voice, voice_kind = "", ""
                        barge.reset(w["check_s"])
                        let_go()
                        reset()
                    relight_at = 0
                    continue
                # A voice fogg is playing is not the user speaking. (Once told
                # to stop, it is as good as over.)
                sp_pid, sp_kind, _ = _speaking_info()
                sp_alive = sp_pid.isdigit() and os.path.exists(f"/proc/{sp_pid}")
                who = sp_pid if (sp_alive and read("hush") != "stop") else ""
                if who != voice:
                    if voice and not who:
                        if barge.hushed and barge.loud_after_pause >= 3 and (voice_kind == "answer" or turn is not None or staying()):
                            # Fogg finished speaking right as the user began talking over it:
                            # keep the captured audio and transition seamlessly to listening.
                            remove("hush")
                            remove("followup")
                            remove("followup_handoff.json")
                            write("awake", str(os.getpid()))
                            voice, voice_kind, turn = "", "", None
                            phase, seg, quiet, checked_at, peak = "awake", barge.seg, barge.quiet, 0, w["min_level"]
                            barge.reset(w["check_s"])
                            follow_left, follow_total_s, follow_window = 0, 0.0, False
                            follow_confirm, follow_expect_reply = False, False
                            follow_text, follow_kind, follow_heard = "", "", ""
                            had_partial = False
                            clear_partial()
                            sync_poller_follow()
                            hold_s, looked = w["pause_s"], None
                            if not dry:
                                audio_hold(state["cfg"], "fogg-wake", pid=os.getpid())
                                audio_held_wake = True
                            spark.send({"state": "listening", "style": style_of(state["cfg"])})
                            start_wake_stream(bytes(seg))
                            get_ready()
                        else:
                            if barge.hushed:
                                remove("hush")
                                barge.bump_echo_floor(is_hp=bool(w.get("headphones")))
                            deaf_until = n + 10   # the room rings on for a moment
                            voice, voice_kind = "", ""
                            barge.reset(w["check_s"])
                    else:
                        sync_live_wake(refresh_hp=True)
                        if turn is None and phase != "idle":
                            let_go()
                            reset()
                        voice, voice_kind = who, sp_kind
                        barge.reset(w["check_s"], clear_lead=True)
            if n % 5 == 0:
                # The talk key, for dictation or for fogg, has the floor.
                rec_sess = read("recording")
                if rec_sess:
                    rec_ms = _session_ms(rec_sess)
                    if rec_ms and (now_ms() - rec_ms) > 5000 and not worker_alive(rec_sess) and not _dictation_worker_alive(rec_sess):
                        # Self-heal a stale `recording` marker left by a hard-killed worker.
                        remove("recording")
                        remove("rec_kind")
                        if read("release") == rec_sess:
                            remove("release")
                        if read("claimed") == rec_sess:
                            remove("claimed")
                        if not dry:
                            audio_release(state["cfg"], "fogg-key")
                        with locked("busy", wait=False) as probe:
                            if probe.held:
                                spark.send({"state": "idle"})
                        rec_sess = ""
                key_has_it = bool(rec_sess)
                if turn is None and not key_has_it and not voice and not read("stage"):
                    if phase == "idle" and not dry and n % 100 == 0 and audio_has_saved_state():
                        if not staying():
                            audio_release(state["cfg"], "fogg-wake")
                        else:
                            audio_recover(state["cfg"])
                    if phase in ("idle", "heard", "passing", "follow"):
                        handoff_raw = read("followup_handoff.json")
                        if handoff_raw:
                            remove("followup_handoff.json")
                            try:
                                import json as _json
                                ho = _json.loads(handoff_raw)
                            except ValueError:
                                ho = None
                            if isinstance(ho, dict):
                                win_s = float(ho.get("window_s") or 0)
                                age = max(0.0, time.time() - float(ho.get("at") or 0))
                                rem_s = win_s - age
                                ho_confirm = bool(ho.get("confirm"))
                                ho_keep = bool(ho.get("keep_audio")) or ho_confirm
                                if rem_s > 0.2 and age <= 5.0:
                                    try:
                                        state["cfg"] = load_config()
                                        refresh_wake_routes()
                                    except Problem:
                                        pass
                                    ho_expect = bool(ho.get("expect_reply"))
                                    media_playing = (not dry) and (not ho_confirm) and other_audio_playing(state["cfg"])
                                    audio_poller.set_media_playing(media_playing)
                                    if staying() or ho_confirm or ho_expect or not media_playing:
                                        ho_label = str(ho.get("label") or ("Staying" if staying() else "Listening"))
                                        if ho_keep and not dry:
                                            audio_held_wake = True
                                        wait_for_more(rem_s, keep_audio=ho_keep, is_followup=True,
                                                      total_s=win_s, label=ho_label, confirm=ho_confirm,
                                                      expect_reply=ho_expect,
                                                      text=ho.get("text") or "", kind=ho.get("kind") or "",
                                                      heard=ho.get("heard") or "")
                                        note(f"continuing after talk key ({rem_s:.1f} s, {ho_label})")
                                    else:
                                        if ho_keep and not dry:
                                            audio_release(state["cfg"], "fogg-wake")
                                            audio_held_wake = False
                                        remove("followup")
                                        spark.send({"state": "idle"})
                                        note("other audio is playing; skipping talk-key follow-up window")
                                elif ho_keep and not dry:
                                    audio_release(state["cfg"], "fogg-wake")
                                    audio_held_wake = False
                        elif phase == "idle" and staying():
                            # Asked to stay through the talk key.
                            st = live_stay_s()
                            wait_for_more(st, is_followup=True, total_s=st, label="Staying")
                            relight_at = n + shown_for()
            if key_has_it:
                if turn is not None:
                    if not take_back(turn):
                        with turn["lock"]:
                            turn["interrupted"] = True
                        if not _is_interrupted(turn.get("session", "")):
                            _request_interrupt(turn.get("session", ""))
                    turn = None
                    act_seg, act_quiet, act_active, act_checked_at = bytearray(), 0, False, 0
                if phase != "idle":
                    say("the talk key took over")
                    let_go()
                    reset()
                relight_at = 0
                continue
            plain, level, last = frame_levels(frame, last)
            bar = max(floor * w["loudness"], w["min_level"])
            loud = level > bar
            recent.append(loud)

            if voice:
                # fogg is speaking, or a program is, through it. That is not
                # the user; but the user may speak over it.
                if not w["barge_in"]:
                    if turn is None and phase != "idle":
                        let_go()
                        reset()
                    continue
                if barge.hushed and n % 2 == 0:
                    spark.send({"state": "level", "rms": plain})
                # Over fogg's own answer (whether started by wake word,
                # talk key, or announcement) any words are a reply; over
                # an external `fogg speak` recording it takes fogg's name.
                is_own_answer = (voice_kind == "answer") or (speaking_kind() == "answer") or (turn is not None)
                ev = barge.step(
                    frame, level, bar,
                    is_hp=bool(w.get("headphones")), barge_x=w["barge_x"],
                    words=w["words"], pattern=pattern, hear=hear,
                    speaking_text_fn=speaking_words,
                    pending_confirm_fn=lambda: load_pending_confirmation(state["cfg"]) is not None,
                    allow_any=(is_own_answer or staying()),
                )
                if ev is not None:
                    act = ev["action"]
                    if act == "pause":
                        write("hush", "pause")
                        note(f"a sound over Fogg's voice ({ev['ratio']:.1f}x bar): the voice waits")
                    elif act == "go":
                        if ev["reason"] == "echo":
                            note(f"a sound over Fogg's voice stopped on pause (echo; floor {ev['echo_floor']:.4f}) -> the voice goes on")
                        else:
                            note(f"a sound over Fogg's voice, not words for Fogg ({ev['text'][:40]!r}) -> the voice goes on")
                        write("hush", "go")
                    elif act == "stop":
                        over_reply = ev["over_reply"]
                        note(f"said over Fogg's voice: {ev['text'][:70]!r} -> the voice stops")
                        write("hush", "stop")
                        remove("followup")
                        remove("followup_handoff.json")
                        write("awake", str(os.getpid()))
                        sync_live_wake()
                        voice, voice_kind, turn = "", "", None   # the turn's thread ends by itself
                        phase, seg, quiet, checked_at, peak = "awake", ev["seg"], ev["quiet"], 0, level
                        follow_left, follow_total_s, follow_window = 0, 0.0, False
                        follow_confirm, follow_expect_reply = False, False
                        follow_text, follow_kind, follow_heard = "", "", ""
                        had_partial = False
                        clear_partial()
                        hold_s, looked = w["pause_s"], (ev["text"] if ev["quiet"] else None)
                        if not dry:
                            audio_hold(state["cfg"], "fogg-wake", pid=os.getpid())
                            audio_held_wake = True
                        barge_msg = {"state": "listening", "style": style_of(state["cfg"])}
                        if over_reply:
                            barge_msg["text"] = over_reply
                            barge_msg["kind"] = "answer"
                        spark.send(barge_msg)
                        initial_over = ev["initial_text"]
                        if initial_over and subtitles_enabled(state["cfg"]) \
                                and state["cfg"].get("overlay", {}).get("show_heard", True):
                            pmsg = partial_overlay_msg(initial_over, subtitles_settings(state["cfg"])["max_chars"])
                            spark.send(pmsg)
                            had_partial = True
                            with partial_lock:
                                partial_state["sent"] = (pmsg["text"], pmsg.get("full_text", ""))
                                partial_state["last_len"] = len(seg)
                                partial_state["last_at"] = time.monotonic()
                        sync_poller_follow()
                        start_wake_stream(bytes(seg))
                        get_ready()
                continue
            barge.decay_echo_floor(w["min_level"])
            if n < deaf_until:
                continue

            if turn is not None:
                if turn["done"].is_set():
                    act_seg, act_quiet, act_active, act_checked_at = bytearray(), 0, False, 0
                    res = outcome(turn)
                    done, turn, stay = turn, None, staying()
                    pf_left, pf_total, pf_window, pf_label, pf_confirm, pf_expect, pf_keep, pf_text, pf_kind, pf_heard = prev_follow
                    prev_follow = (0, 0.0, False, "Listening", False, False, False, "", "", "")
                    if res["mode"] == "end":
                        remove("stay")
                        remove("followup")
                        if dry:
                            spark.send({"state": "idle"})
                        let_go()
                        reset()
                        continue
                    if res["mode"] == "ignore":
                        consecutive_ignores += 1
                        keep_ignore_audio = bool(pf_confirm or pf_keep)
                        media_playing = (not dry) and (not keep_ignore_audio) and other_audio_playing(state["cfg"])
                        audio_poller.set_media_playing(media_playing)
                        if pf_window and pf_left > 0 and (stay or pf_confirm or ((pf_expect or not media_playing) and consecutive_ignores < 2)):
                            if not dry and not keep_ignore_audio:
                                audio_release(state["cfg"], "fogg-wake")
                                audio_held_wake = False
                            rem_s = pf_left * FRAME_S
                            keep_prev = keep_caption_enabled() or pf_confirm
                            spark.send(followup_msg(
                                rem_s, total_s=pf_total, label=pf_label,
                                text=pf_text if keep_prev else "",
                                kind=pf_kind if keep_prev else "",
                                heard=pf_heard if keep_prev else "",
                                confirm=pf_confirm,
                            ))
                            wait_for_more(
                                rem_s, keep_audio=keep_ignore_audio, is_followup=True,
                                total_s=pf_total, label=pf_label, confirm=pf_confirm,
                                expect_reply=pf_expect,
                                text=pf_text if keep_prev else "",
                                kind=pf_kind if keep_prev else "",
                                heard=pf_heard if keep_prev else "",
                            )
                        else:
                            if not dry:
                                audio_release(state["cfg"], "fogg-wake")
                                audio_held_wake = False
                            if media_playing and not stay and not pf_expect:
                                note("other audio is playing; ending follow-up window")
                            elif pf_window and consecutive_ignores >= 2 and not stay:
                                note("repeated unrelated speech; ending follow-up window")
                            if dry or pf_window:
                                spark.send({"state": "idle"})
                            let_go()
                            reset()
                        continue
                    consecutive_ignores = 0
                    window_s, clear_ms, f_label = followup_window_s(
                        state["cfg"], res, staying=stay, fallback_wake=w)
                    is_confirm = bool(res.get("confirm"))
                    expect_reply = bool(res.get("expect_reply"))
                    will_resume = (not dry) and (not is_confirm) and audio_will_resume_mpris(state["cfg"])
                    media_playing = (not dry) and (not is_confirm) and (will_resume or other_audio_playing(state["cfg"]))
                    audio_poller.set_media_playing(media_playing)
                    keep_for_followup = bool(
                        is_confirm
                        or (window_s > 0 and expect_reply and media_playing
                            and audio_settings(state["cfg"])["followup_pause"])
                    )
                    if not dry and not keep_for_followup:
                        audio_release(state["cfg"], "fogg-wake")
                        audio_held_wake = False
                    if window_s > 0 and (stay or is_confirm or expect_reply or not media_playing):
                        o = state["cfg"].get("overlay", {})
                        heard_text_line = (done["event"].get("heard")
                                           if (done["event"] and o.get("show_heard", True)
                                               and res["mode"] in ("answer", "confirm", "action")) else "")
                        spark.send(followup_msg(
                            window_s,
                            total_s=window_s,
                            label=f_label,
                            text=res["text"],
                            kind=res["kind"],
                            heard=heard_text_line,
                            clear_ms=clear_ms,
                            confirm=is_confirm,
                            bug_id=str(res.get("bug_id") or ""),
                        ))
                        wait_for_more(window_s, keep_audio=keep_for_followup, is_followup=True,
                                      total_s=window_s, label=f_label, confirm=is_confirm,
                                      expect_reply=expect_reply,
                                      text=res["text"], kind=res["kind"], heard=heard_text_line)
                    elif stay and not res["barged_in"]:
                        st = live_stay_s()
                        wait_for_more(st, is_followup=True, total_s=st, label="Staying")
                        relight_at = n + (int(2.6 / FRAME_S) if res["mode"] == "error" else shown_for())
                    else:
                        if media_playing and window_s > 0:
                            note("other audio is playing; skipping follow-up window")
                        if dry or res["mode"] == "silent":
                            spark.send({"state": "idle"})
                        let_go()
                        reset()
                    continue
                # fogg has not answered yet. While deciding, the user can keep
                # speaking to amend the prompt; once acting (e.g. a slow harness
                # task), explicitly saying the wake word interrupts it cleanly.
                if prev_follow[2] and prev_follow[0] > 0:
                    prev_follow = (max(0, prev_follow[0] - 1), *prev_follow[1:])
                with turn["lock"]:
                    turn_stage = turn["stage"]
                if turn_stage == "deciding":
                    if len(seg) < w["max_s"] * RATE * 2:
                        seg += frame
                    on.append(loud)
                    quiet = 0 if loud else quiet + 1
                    if sum(on) >= 6 and take_back(turn):
                        note("went on speaking before anything was done: all of it goes again")
                        turn, phase, hold_s, looked = None, "awake", w["pause_s"], None
                        act_seg, act_quiet, act_active, act_checked_at = bytearray(), 0, False, 0
                        on.clear()
                        sync_poller_follow()
                        spark.send({"state": "listening", "style": style_of(state["cfg"])})
                        start_wake_stream(bytes(seg))
                        get_ready()
                else:
                    if not act_active:
                        lead.append(frame)
                        if not loud:
                            floor += (level - floor) * (0.2 if level < floor else 0.02)
                        if sum(recent) >= 3:
                            act_active, act_seg, act_quiet, act_checked_at = True, bytearray(b"".join(lead)), 0, 0
                    else:
                        act_seg += frame
                        act_quiet = 0 if loud else act_quiet + 1
                        act_s = len(act_seg) / (RATE * 2)
                        act_paused = act_quiet * FRAME_S >= 0.35 and act_s >= 0.35
                        act_over = act_quiet * FRAME_S >= 0.45
                        step_b = int(max(w["check_step_s"], infer_stats["last_s"] * 2.0) * RATE * 2)
                        should_chk = (
                            (not act_checked_at and (act_s >= w["check_s"] or act_paused))
                            or (act_checked_at and (act_paused or act_s >= 2.5 or len(act_seg) - act_checked_at >= step_b))
                        )
                        if should_chk:
                            act_checked_at = len(act_seg)
                            text_act = hear(act_seg)
                            woke_act, rest_act = split_wake(text_act, pattern, allow_mid=True)
                            orb_task_open = (
                                speech_settings(state["cfg"])["orb_always_listen"]
                                and callable(globals().get("tasks_list"))
                                and bool(tasks_list())
                                and bool(rest_act)
                                and not is_noise_transcript(rest_act, followup=True)
                                and not is_whisper_hallucination(rest_act)
                            )
                            if woke_act or orb_task_open:
                                note(
                                    f"{'wake word' if woke_act else 'orb speech'} while acting: "
                                    f"{text_act[:70]!r} -> interrupting previous task"
                                )
                                with turn["lock"]:
                                    turn["interrupted"] = True
                                _request_interrupt(turn.get("session", ""))
                                turn = None
                                phase, seg, quiet, checked_at, peak = "awake", act_seg, act_quiet, 0, level
                                act_seg, act_quiet, act_active, act_checked_at = bytearray(), 0, False, 0
                                follow_left, follow_total_s, follow_window = 0, 0.0, False
                                follow_confirm, follow_expect_reply = False, False
                                follow_text, follow_kind, follow_heard = "", "", ""
                                had_partial = False
                                clear_partial()
                                hold_s, looked = w["pause_s"], (text_act if quiet else None)
                                if not dry:
                                    audio_hold(state["cfg"], "fogg-wake", pid=os.getpid())
                                    audio_held_wake = True
                                spark.send({"state": "listening", "style": style_of(state["cfg"])})
                                if rest_act and subtitles_enabled(state["cfg"]) \
                                        and state["cfg"].get("overlay", {}).get("show_heard", True):
                                    pmsg = partial_overlay_msg(rest_act, subtitles_settings(state["cfg"])["max_chars"])
                                    spark.send(pmsg)
                                    had_partial = True
                                    with partial_lock:
                                        partial_state["sent"] = (pmsg["text"], pmsg.get("full_text", ""))
                                        partial_state["last_len"] = len(seg)
                                        partial_state["last_at"] = time.monotonic()
                                sync_poller_follow()
                                start_wake_stream(bytes(seg))
                                get_ready()
                            elif act_over or act_s >= 2.5:
                                act_active, act_seg, act_quiet, act_checked_at = False, bytearray(), 0, 0
                continue

            if relight_at and n >= relight_at:
                # The result of an action or error has been on screen long enough;
                # fogg is still in its follow-up / staying window, so bring the spark back.
                relight_at = 0
                if phase in ("follow", "awake") and follow_left > 0:
                    rem_s = follow_left * FRAME_S
                    if follow_window:
                        spark.send(followup_msg(rem_s, total_s=follow_total_s, label=follow_label))
                    else:
                        spark.send({"state": "listening", "style": style_of(state["cfg"]),
                                    "hold": int((rem_s + 30) * 1000)})

            if phase in ("idle", "follow"):
                lead.append(frame)
                if not loud:
                    floor += (level - floor) * (0.2 if level < floor else 0.02)
                if phase == "idle":
                    soft.append(not loud and level > bar * 0.80)
                    if sum(soft) >= 8 and n - soft_noted > 1000:
                        soft_noted = n
                        soft.clear()
                        note("a sound just too quiet to count as speech (lower `loudness` if that was you)")
                if phase == "follow":
                    follow_left -= 1
                    if n % 2 == 0:
                        spark.send({"state": "level", "rms": plain})
                    if follow_window and not follow_confirm and not follow_expect_reply and not dry and n % 20 == 0:
                        media_playing = poll_media_playing()
                        if media_playing and not staying():
                            note("other audio started playing; ending follow-up window")
                            remove("followup")
                            spark.send({"state": "idle"})
                            let_go()
                            reset()
                            continue
                    if follow_left <= 0:
                        note("nothing followed; no longer listening")
                        remove("stay")
                        remove("followup")
                        _restore_or_idle(state["cfg"], spark, reason="timeout")
                        let_go()
                        reset()
                        continue
                if sum(recent) >= 3:
                    seg, quiet, checked_at, peak = bytearray(b"".join(lead)), 0, 0, level
                    loud_since_check, checked_quiet, halluc_streak = True, False, 0
                    soft.clear()
                    if phase == "follow":
                        if follow_window and not follow_confirm and not follow_expect_reply and not dry:
                            media_playing = poll_media_playing()
                            if media_playing and not staying():
                                note("other audio started playing; ending follow-up window")
                                remove("followup")
                                spark.send({"state": "idle"})
                                let_go()
                                reset()
                                continue
                        if follow_window and media_playing and staying():
                            # Other audio is actively playing while staying: require the wake
                            # word so lyrics/speaker bleed never pause playback or trigger actions.
                            phase = "heard"
                            sync_poller_follow()
                        else:
                            # Maybe a reply, maybe a keystroke: do NOT pause playing audio
                            # speculatively on raw loudness in a follow-up window.
                            phase = "awake"
                            sync_poller_follow()
                            write("awake", str(os.getpid()))
                            had_partial = False
                            if not dry and not follow_window and not audio_held_wake:
                                audio_hold(state["cfg"], "fogg-wake", pid=os.getpid())
                                audio_held_wake = True
                            start_wake_stream(bytes(seg))
                            get_ready()
                    else:
                        phase = "heard"
                continue

            quiet = 0 if loud else quiet + 1
            peak = max(peak, level)
            seg += frame
            seconds = len(seg) / (RATE * 2)
            just_started_stream = False

            if phase == "heard":
                if follow_window and follow_left > 0:
                    follow_left = max(0, follow_left - 1)
                if loud:
                    loud_since_check = True
                    checked_quiet = False
                short_pause = quiet * FRAME_S >= w["check_pause_s"]
                over_ = quiet * FRAME_S >= w["over_s"]
                new_bytes = len(seg) - checked_at
                # Exponential backoff on repeated empty/hallucinated music bleed checks.
                backoff_mult = 1.0 if halluc_streak < 2 else (2.0 if halluc_streak < 4 else 3.5)
                step_s = min(1.4, max(w["check_step_s"] * backoff_mult, infer_stats["last_s"] * 2.0))
                step_bytes = int(step_s * RATE * 2)
                min_recheck_bytes = int(0.18 * RATE * 2)
                should_check = False
                if not checked_at:
                    if seconds >= w["check_s"] or (short_pause and seconds >= 0.42) or over_:
                        should_check = True
                elif over_ or seconds >= w["max_check_s"]:
                    if (loud_since_check and new_bytes >= min_recheck_bytes) or (not checked_quiet and quiet > 0):
                        should_check = True
                elif short_pause and not checked_quiet and (loud_since_check or new_bytes >= min_recheck_bytes):
                    should_check = True
                elif loud_since_check and new_bytes >= step_bytes:
                    should_check = True

                if should_check:
                    checked_at = len(seg)
                    loud_since_check = False
                    checked_quiet = quiet > 0
                    t0 = time.monotonic()
                    text = hear(seg)
                    infer_ms = int((time.monotonic() - t0) * 1000)
                    woke, initial_rest = split_wake(text, pattern, allow_mid=True)
                    orb_task_open = (
                        not woke
                        and speech_settings(state["cfg"])["orb_always_listen"]
                        and callable(globals().get("tasks_list"))
                        and bool(tasks_list())
                        and bool(initial_rest)
                        and not is_noise_transcript(initial_rest, followup=True)
                        and not is_whisper_hallucination(initial_rest)
                        and (w.get("device") == AEC_SOURCE or bool(w.get("headphones")) or not poll_media_playing())
                    )
                    heard_as(text, woke or orb_task_open, whole=over_, ms=infer_ms)
                    if woke or orb_task_open:
                        halluc_streak = 0
                        phase = "awake"
                        sync_poller_follow()
                        had_partial = False
                        clear_partial()
                        wake_up()
                        start_wake_stream(bytes(seg))
                        just_started_stream = True
                        if quiet > 0:
                            looked = text
                        if initial_rest and subtitles_enabled(state["cfg"]) \
                                and state["cfg"].get("overlay", {}).get("show_heard", True):
                            pmsg = partial_overlay_msg(initial_rest, subtitles_settings(state["cfg"])["max_chars"])
                            spark.send(pmsg)
                            had_partial = True
                            with partial_lock:
                                partial_state["sent"] = (pmsg["text"], pmsg.get("full_text", ""))
                                partial_state["last_len"] = len(seg)
                                partial_state["last_at"] = time.monotonic()
                    elif not text or is_whisper_hallucination(text):
                        halluc_streak += 1
                        # Adapt noise floor faster toward continuous music/hallucination bleed.
                        floor += (level - floor) * 0.04
                    else:
                        halluc_streak = 0

                if phase != "awake":
                    if over_:
                        if follow_window and staying() and follow_left > 0:
                            wait_for_more(follow_left * FRAME_S, keep_audio=False, is_followup=True,
                                          total_s=follow_total_s, label=follow_label,
                                          expect_reply=follow_expect_reply,
                                          text=follow_text, kind=follow_kind, heard=follow_heard)
                        else:
                            reset()
                    elif seconds >= w["max_check_s"]:
                        # Rolling sliding window: keep the most recent 1.5 s instead of entering a
                        # blind lockout so "Fogg, ..." is still caught mid-song without needing silence.
                        keep_b = int(1.5 * RATE * 2)
                        seg = bytearray(seg[-keep_b:])
                        checked_at = len(seg)
                        floor += (level - floor) * 0.03
                    continue

            # awake
            if follow_window and follow_left > 0 and not loud and not had_partial:
                follow_left = max(0, follow_left - 1)
            if wake_stream is not None:
                if wake_stream.failed:
                    stop_wake_stream(failed=True)
                elif not just_started_stream and not wake_stream.finished:
                    wake_stream.feed(frame)
            if n % 2 == 0:
                spark.send({"state": "level", "rms": plain})
            want_wake_partials = (subtitles_enabled(state["cfg"]) and state["cfg"].get("overlay", {}).get("show_heard", True))
            want_wake_stream = speech_settings(state["cfg"])["stream"]
            if want_wake_partials or want_wake_stream:
                ss = subtitles_settings(state["cfg"])
                now_t = time.monotonic()
                to_send = None
                if wake_stream is not None and not wake_stream.failed and not wake_stream.finished:
                    s_raw, s_len, s_failed = wake_stream.latest()
                    if s_failed:
                        stop_wake_stream(failed=True)
                    else:
                        _, rest_p = split_wake(s_raw, pattern, allow_mid=True) if s_raw else (False, "")
                        if is_whisper_hallucination(rest_p):
                            rest_p = ""
                        if is_whisper_hallucination(s_raw):
                            s_raw = ""
                        with partial_lock:
                            if rest_p:
                                partial_state["text"] = rest_p
                            if s_raw:
                                partial_state["raw"] = s_raw
                            if s_len > 0:
                                partial_state["audio_len"] = s_len
                            if want_wake_partials and partial_state["text"]:
                                cand_msg = partial_overlay_msg(partial_state["text"], ss["max_chars"])
                                cand_key = (cand_msg["text"], cand_msg.get("full_text", ""))
                                if cand_key != partial_state["sent"]:
                                    partial_state["sent"] = cand_key
                                    to_send = cand_msg
                if wake_stream is None or wake_stream.failed:
                    with partial_lock:
                        if want_wake_partials and partial_state["text"]:
                            cand_msg = partial_overlay_msg(partial_state["text"], ss["max_chars"])
                            cand_key = (cand_msg["text"], cand_msg.get("full_text", ""))
                            if cand_key != partial_state["sent"]:
                                partial_state["sent"] = cand_key
                                to_send = cand_msg
                        min_step = max(RATE // 2, int(RATE * 2 * (ss["interval_ms"] / 1000.0)))
                        if (not partial_state["busy"] and len(seg) >= int(RATE * 2 * ss["min_audio_ms"] / 1000.0)
                                and len(seg) - partial_state["last_len"] >= min_step
                                and (now_t - partial_state["last_at"]) * 1000.0 >= ss["interval_ms"]):
                            snap = bytes(seg[-26 * RATE * 2:]) if len(seg) > 28 * RATE * 2 else bytes(seg)
                            partial_state["last_len"] = len(seg)
                            partial_state["last_at"] = now_t
                            partial_state["job"] = (partial_state["gen"], snap, len(seg))
                            partial_wakeup.set()
                if to_send:
                    spark.send(to_send)
                    heard_partial = to_send.get("full_text") or to_send["text"]
                    write("stage_heard", heard_partial)
                    had_partial = True
                    _maybe_wake_speculative_prefetch(
                        state["cfg"], wake_routes, heard_partial, pattern,
                        session_id=f"wake-{partial_state['gen']}", confirm=follow_confirm,
                    )
            if loud:
                hold_s, looked = w["pause_s"], None   # still speaking: nothing is settled
                if wake_stream is None and not wake_stream_failed and can_wake_stream():
                    start_wake_stream(bytes(seg))
            quiet_s = quiet * FRAME_S
            early_fp = False
            if (quiet_s >= _WAKE_FAST_PATH_PAUSE_S and quiet_s < hold_s
                    and hold_s <= w["pause_s"] and seconds >= _WAKE_FAST_PATH_MIN_AUDIO_S):
                cand_raw = looked
                if cand_raw is None and wake_stream is not None and not wake_stream.failed:
                    cand_raw = wake_stream.latest()[0]
                if not cand_raw:
                    with partial_lock:
                        cand_raw = partial_state["raw"]
                early_fp = _wake_early_fast_path_ready(
                    state["cfg"], wake_routes, cand_raw, pattern,
                    audio_s=seconds, quiet_s=quiet_s, pause_s=hold_s,
                    followup=follow_window, confirm=follow_confirm,
                )
            if quiet_s >= hold_s or early_fp or seconds >= w["max_s"]:
                if looked is not None:
                    text = looked
                elif wake_stream is not None and not wake_stream.failed and not wake_stream.finished:
                    s_txt, s_ok = wake_stream.finish()
                    wake_stream = None
                    text = s_txt if s_ok else hear(seg)
                else:
                    stream_reuse = None
                    if want_wake_stream:
                        # Reuse the latest streamed partial if it already covered up to the silence tail.
                        silence_tail_bytes = int((quiet_s + 0.12) * RATE * 2)
                        with partial_lock:
                            if (partial_state["raw"] and partial_state["audio_len"] > 0
                                    and (len(seg) - partial_state["audio_len"]) <= silence_tail_bytes):
                                stream_reuse = partial_state["raw"]
                    text = stream_reuse if stream_reuse is not None else hear(seg)
                looked = text
                woke, rest = split_wake(text, pattern, allow_mid=True)
                if not woke and is_noise_transcript(rest, followup=follow_window, confirm=follow_confirm):
                    if text:
                        note(f"ignored ambient/hallucinated transcript: {text[:70]!r}")
                    rest = ""
                elif woke and rest and is_whisper_hallucination(rest):
                    note(f"ignored hallucinated tail after wake word: {rest[:70]!r}")
                    rest = ""
                if rest and hold_s < w["unfinished_s"] and seconds < w["max_s"] \
                        and unfinished(rest):
                    # It breaks off where no sentence ends: a longer pause is
                    # allowed before it is taken as said.
                    hold_s = w["unfinished_s"]
                    note(f"so far: {text[:70]!r} -> sounds unfinished, waiting a little longer")
                    continue
                note(f"said to Fogg: {text[:70]!r}" if (rest or woke) else "a noise, not words")
                hold_s, looked = w["pause_s"], None
                stop_wake_stream()
                if rest:
                    # fogg starts on it at once, and goes on listening: if the
                    # user speaks on before anything is done, it starts over
                    # with all of it (see `turn` above).
                    turn_via = "follow" if (follow_window and not woke) else "wake"
                    if woke:
                        remove("followup")
                    prev_follow = (follow_left, follow_total_s, follow_window, follow_label, follow_confirm,
                                   follow_expect_reply, follow_keep_audio, follow_text, follow_kind, follow_heard)
                    clear_partial()
                    spark.send({"state": "thinking", "text": rest})
                    turn, phase = take_turn(rest, via=turn_via), "turn"
                    sync_poller_follow()
                    on.clear()
                    continue
                if woke:
                    # Just the name. Keep listening: the next thing said is for fogg.
                    remove("followup")
                    if staying():
                        st = live_stay_s()
                        spark.send(followup_msg(st, total_s=st, label="Staying"))
                        wait_for_more(st, keep_audio=True, is_followup=True, total_s=st, label="Staying")
                    else:
                        spark.send({"state": "listening", "style": style_of(state["cfg"])})
                        wait_for_more(live_follow_s(), keep_audio=True, is_followup=False)
                    continue
                # Neither: a noise, not words. Gently adapt floor toward steady ambient noise
                # so continuous background sound doesn't keep re-triggering follow-up mode.
                if follow_window and peak > floor:
                    floor += (min(peak, bar * 1.5) - floor) * 0.08
                if follow_left > 0:
                    rem_s = follow_left * FRAME_S
                    keep_cur = keep_caption_enabled() or follow_confirm
                    if follow_window and had_partial:
                        spark.send(followup_msg(
                            rem_s, total_s=follow_total_s, label=follow_label,
                            text=follow_text if keep_cur else "",
                            kind=follow_kind if keep_cur else "",
                            heard=follow_heard if keep_cur else "",
                            confirm=follow_confirm,
                        ))
                    wait_for_more(rem_s, keep_audio=(not follow_window or follow_keep_audio),
                                  is_followup=follow_window, total_s=follow_total_s,
                                  label=follow_label, confirm=follow_confirm,
                                  expect_reply=follow_expect_reply,
                                  text=follow_text if keep_cur else "",
                                  kind=follow_kind if keep_cur else "",
                                  heard=follow_heard if keep_cur else "")
                    continue
                spark.send({"state": "idle"})
                let_go()
                reset()
    except Problem as e:
        print(e, file=sys.stderr)
        overlay("error", text=str(e), hold=3000)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if turn is not None:
            turn["done"].wait(timeout=0.5)
        stop_wake_stream()
        audio_poller.stop()
        partial_stop.set()
        partial_wakeup.set()
        if not dry:
            audio_release(state["cfg"], "fogg-wake")
        let_go()
        _CLAUDE_ROUTER_POOL.auto_refill = prev_auto_refill
        _CLAUDE_ROUTER_POOL.close()
        agy_pool.auto_refill = prev_agy_refill
        agy_pool.close()
        spark.close()
        remove("stay")
        remove("followup")
        remove("awake")
        remove("followup_handoff.json")
        remove("listening")
        remove("whisper_port")
        for p in (source, server):
            if p and p.poll() is None:
                p.terminate()
    return 0


def cmd_wake(argv, cfg=None):
    """fogg wake on | off | status | heard | barge-in [ARGS...]"""
    what = argv[0] if argv else "status"
    if what in ("barge-in", "barge_in", "interrupt"):
        c = cfg if isinstance(cfg, dict) else load_config()
        st = argv[1] if len(argv) >= 2 else "status"
        res = barge_in_run(c, state=st)
        print(res["answer"])
        return 0
    if what == "on":
        import shutil
        c = cfg if isinstance(cfg, dict) else {}
        set_stt_explicitly_stopped(False)
        if not IS_DEV_SANDBOX:
            w_check = wake_settings(c)
            has_native = bool(shutil.which("whisper-server") and os.path.exists(w_check["model"]))
            if not has_native and not subtitles_endpoint(c):
                ensure_stt_ready_background(c)
        _install_and_start_unit(
            WAKE_UNIT, _unit_path(WAKE_UNIT), 'Fogg wake word: listens for "Fogg"',
            f"{fogg_executable()} listen", restart_mode="on-failure", restart_sec=3,
            after=f"graphical-session.target {STT_UNIT}", err_label="the listener",
            prevent_exit_status=78,
        )
        try:
            update_config({("wake", "enabled"): True})
        except Exception:
            pass
        if isinstance(cfg, dict):
            w_tbl = cfg.setdefault("wake", {})
            if isinstance(w_tbl, dict):
                w_tbl["enabled"] = True
        print('Listening for "Fogg". Stop with: fogg wake off')
    elif what == "off":
        if _systemctl("is-active", WAKE_UNIT).stdout.strip() == "active":
            overlay("done", text='No longer listening for "Fogg"', hold=1800)
        _systemctl("disable", "--now", WAKE_UNIT)
        try:
            update_config({("wake", "enabled"): False})
        except Exception:
            pass
        if isinstance(cfg, dict):
            w_tbl = cfg.setdefault("wake", {})
            if isinstance(w_tbl, dict):
                w_tbl["enabled"] = False
        print('No longer listening for "Fogg".')
    elif what == "heard":
        try:
            with open(path("wake.log"), encoding="utf-8") as f:
                print(f.read().rstrip() or "Nothing heard yet.")
        except OSError:
            print("Nothing heard yet.")
    elif what == "status":
        active = _systemctl("is-active", WAKE_UNIT).stdout.strip()
        enabled = _systemctl("is-enabled", WAKE_UNIT).stdout.strip()
        if active == "active":
            extra = "starts at login" if enabled == "enabled" else enabled or "manual"
            print(f"Wake word: on (active, {extra})")
        elif enabled == "enabled":
            print("Wake word: off (inactive, but enabled at login — run `fogg wake off` to disable)")
        else:
            print(f'Wake word: off ({enabled or active or "not installed"})')
    else:
        print("Usage: fogg wake on|off|status|heard|barge-in [on|off|auto|toggle|status]", file=sys.stderr)
        return 1
    return 0


def cmd_say(cfg, argv):
    import json
    dry = bool(argv) and argv[0] in ("-n", "--dry-run")
    words = " ".join(argv[1:] if dry else argv).strip()
    if not words:
        print("Usage: fogg say [-n] WORDS...", file=sys.stderr)
        return 1
    if dry:
        event = handle(cfg, words, dry=True)
    else:
        prewarm_voice_models(cfg, stt=False, tts=voice_enabled(cfg))
        with audio_paused(cfg, "fogg-say"):
            event = handle(cfg, words, dry=False)
        run_playback_barge_in(cfg)
    if dry:
        for d in event["did"]:
            line = f"{d['route']}  {json.dumps(d['args'], ensure_ascii=False)}"
            if d.get("command"):
                line += f"\n    would run: {d['command']}"
            if d.get("error"):
                line += f"\n    problem: {d['error']}"
            print(line)
        note = f"{event.get('model_ms')} ms"
        if event.get("model_error"):
            note += f", model unreachable ({event['model_error']})"
        elif event.get("fallback"):
            note += f", no usable reply ({event.get('model_said', '')!r})"
        if event.get("fallback") and not event["did"]:
            note += ", nothing would be done"
        print(f"  ({note})", file=sys.stderr)
    return 0


def cmd_do(cfg, argv):
    dry = bool(argv) and argv[0] in ("-n", "--dry-run")
    argv = argv[1:] if dry else argv
    routes = routes_of(cfg)
    if not argv or argv[0] not in routes:
        print("Usage: fogg do [-n] ROUTE [NAME=VALUE...]\nRoutes: " + ", ".join(routes), file=sys.stderr)
        return 1
    args = dict(a.split("=", 1) for a in argv[1:] if "=" in a)
    result = perform(cfg, routes[argv[0]], args, args.get("heard", ""), dry=dry)
    for key in ("command", "typed", "label"):
        if result.get(key):
            print(f"{key}: {result[key]}")
    if not dry and result["kind"] != "none":
        overlay_start()
        overlay("done", text=result["label"], kind=result["kind"], hold=1300)
    return 0


def cmd_routes(cfg):
    for name, route in routes_of(cfg).items():
        args = ", ".join(arg_specs(route)) or "-"
        how = route.get("action") and f"[{route['action']}]" or " ".join(route.get("run", []))
        print(f"{name:20} args: {args}\n{'':20} {how}\n{'':20} {route.get('description', '')}\n")
    return 0


def cmd_check(cfg):
    import json
    import shutil
    import urllib.request
    ok = True

    def line(good, what, hint=""):
        nonlocal ok
        ok = ok and good
        print(("  ok   " if good else "  FAIL ") + what + (f"\n         {hint}" if hint and not good else ""))

    print(f"config: {cfg['_path']}")
    if cfg.get("_routes_d"):
        print("routes.d: " + ", ".join(os.path.basename(p) for p in cfg["_routes_d"]))
    routes = routes_of(cfg)
    line(bool(routes), f"{len(routes)} routes")
    stt_ep = subtitles_endpoint(cfg)
    ss_chk = subtitles_settings(cfg)
    stt_info = stt_health(cfg, timeout=0.6) if stt_ep else None
    stt_ready_to_start = _stt_ready_to_start(ss_chk)
    stt_fix_hint = "fogg subtitles start" if stt_ready_to_start else "fogg subtitles install"
    if stt_ep:
        if stt_info and stt_info.get("streaming"):
            f_mod = stt_info.get("final_model") or ""
            m_lbl = f"2-pass {stt_info.get('model', 'transducer')} -> {f_mod}" if (stt_info.get("two_pass") and f_mod) else (stt_info.get("model") or "streaming transducer")
            line(True, f"native STT active ({stt_ep} · {m_lbl})")
        else:
            line(True, f"native STT active ({stt_ep})")
    else:
        line(False, "speech backend (fogg-stt is not running)", stt_fix_hint)
    line(bool(shutil.which("wtype")), "wtype (types text)", pkg_install_hint("wtype"))
    client = model_client(cfg)
    if client.provider == "claude":
        ok_cli, label, hint = client.check()
        if not ok_cli:
            line(False, label, hint)
        else:
            # Ask it for real: the only way to know the sign-in still holds.
            calls, facts = decide(cfg, routes, "testing, one two three", {}, ready_brain(cfg, routes, 1.5))
            good = not facts.get("model_error") and not facts.get("fallback")
            cmd = claude_command(cfg)[0]
            line(good, f"Claude ({client.model}) through {cmd}: answered in {facts['model_ms']} ms",
                 (facts.get("model_error") or f"unusable reply: {facts.get('model_said', '')!r}")
                 + ". Until it answers, Fogg can only say that it could not reach the model.")
    else:
        ok_m, label, hint = client.check()
        line(ok_m, label, hint)
    overlay_hint = (
        f"./bin/dev overlay (or systemctl --user start {UNIT})"
        if IS_DEV_SANDBOX else (
            f"omarchy plugin enable easternvikings.fogg (or systemctl --user start {UNIT})"
            if is_omarchy() else
            f"systemctl --user start {UNIT}"
        )
    )
    line(
        overlay_send({"state": "ping"}),
        "overlay (the spark)",
        overlay_hint,
    )
    broken_binds = diagnose_hyprland_fogg_bindings()
    if broken_binds:
        b0 = broken_binds[0]
        short_f = b0["file"].replace(os.path.expanduser("~"), "~", 1)
        line(
            False,
            f"Hyprland talk key ({b0['target']} in {short_f}:{b0['line']} not found)",
            f"Run `fogg init` (or update {short_f} to use \"fogg\" and run `hyprctl reload`)",
        )
    else:
        keys_info = resolve_primary_keys()
        if keys_info["talk_bound"]:
            k_lbl = (
                f"{keys_info['talk']} talk · {keys_info['dictate']} dictation"
                if keys_info["dictate_bound"]
                else f"{keys_info['talk']} talk"
            )
            line(True, f"Hyprland keys ({k_lbl})")
        elif os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            line(False, "Hyprland talk key (not bound)", "fogg init")
    if voice_enabled(cfg):
        vs = voice_settings(cfg)
        if vs["url"]:
            info = voice_health(cfg, timeout=2)
            if info and info.get("ready"):
                line(True, f"voice ({info.get('model', vs['url'])}, speaker {info.get('speaker', vs['speaker'])})")
            elif info:
                line(False, f"voice server ({info.get('status', 'starting')})",
                     info.get("error") or f"Wait a moment or check: journalctl --user -u {VOICE_UNIT}")
            elif is_voice_installing():
                vp = read_voice_install_progress()
                pct_s = f" {vp['percent']}%" if vp.get("percent") else ""
                line(True, f"voice (installing Kokoro in background{pct_s} · live captions active)")
            else:
                line(False, f"voice server ({vs['url']})",
                     "fogg voice start" if voice_runtime_installed(cfg) else "fogg voice install")
        elif vs["command"]:
            cmd = os.path.expanduser(vs["command"][0] if isinstance(vs["command"], list) else vs["command"])
            line(bool(shutil.which(cmd)), f"voice command ({cmd})", "command not found")
        else:
            line(False, "voice (unconfigured)", "Set url or command under [voice] in config.toml")
    if subtitles_enabled(cfg):
        ss = subtitles_settings(cfg)
        ep = subtitles_endpoint(cfg)
        if ep:
            stream_note = " + fast streaming STT" if speech_settings(cfg)["stream"] else ""
            line(True, f"live subtitles ({ep}{stream_note})")
        else:
            line(False, f"live subtitles server ({ss['url']})", stt_fix_hint)
    aec_st = aec_status()
    if aec_st["aec_active"]:
        ref_lbl = "stereo FL+FR" if aec_st["stereo_ref"] else "mono-only (run `fogg audio aec repair`)"
        line(aec_st["stereo_ref"], f"PipeWire echo cancellation ({ref_lbl})", "fogg audio aec repair")
    elif _svc_active(WAKE_UNIT):
        line(False, "PipeWire echo cancellation (inactive — recommended for wake word)", "fogg audio aec install")
    else:
        line(True, "PipeWire echo cancellation (optional · run `fogg audio aec install` for wake word)")
    vb = vocabulary_settings(cfg)
    if vb["enabled"]:
        line(True, f"custom vocabulary ({len(vb['words'])} words, {len(vb['replacements'])} replacements"
             + (", +apps)" if vb["include_apps"] else ")"))
    sf = safety_settings(cfg)
    line(True, f"spoken confirmation ({'on' if sf['confirm_destructive'] else 'off'}, timeout {sf['confirm_timeout_s']}s)")
    sp = speech_settings(cfg)
    line(True, f"talkback ({'on, ' + str(sp['reply_window_s']) + 's' if sp['talkback'] else 'off'})")
    if vision_enabled(cfg):
        vs = vision_settings(cfg)
        line(bool(shutil.which("grim")),
             f"screen vision (grim, {vs['provider']}/{vs['model'] or 'default'}, scope {vs['default_scope']})",
             "Install grim for Hyprland screen capture")
    if IS_DEV_SANDBOX:
        line(True, f"environment (dev sandbox · {PROFILE} · code {HERE} · config {CONFIG_DIR} · runtime {RUN} · ports {DEFAULT_VOICE_PORT}/{DEFAULT_STT_PORT})")
    else:
        line(True, f"environment (prod · code {HERE} · config {CONFIG_DIR})")
    if self_improve_enabled(cfg):
        si = self_improve_settings(cfg)
        t3s = t3_code_status(cfg)
        fb_desc = f"{t3s['fallback_terminal']} + {t3s['fallback_agent']}" if t3s["fallback_ready"] else "none"
        if t3s["cli_installed"]:
            fb_note = f", terminal fallback: {fb_desc}" if si["fallback"] == "terminal" else ", fallback off"
            line(True, f"self-improve dev mode (T3 Code via {t3s['cli_path']}{fb_note}, repo {si['repo']})")
        elif si["fallback"] == "terminal" and t3s["fallback_ready"]:
            line(True, f"self-improve dev mode (terminal fallback: {fb_desc}; install T3 Code for background threads, repo {si['repo']})")
        else:
            hint = (
                f"Install T3 Code ({t3s['install_hint']}) or a coding CLI (claude/codex/opencode/gemini)"
                if t3s["fallback_terminal"] else
                f"Install T3 Code ({t3s['install_hint']}) or a terminal + coding CLI for fallback"
            )
            line(False, f"self-improve dev mode (repo {si['repo']})", hint)
    _omarchy_optional_bins = {
        "omarchy-agent-prompt",
        "omarchy-reminder",
        "omarchy-toggle-nightlight",
        "omarchy-capture-screenshot",
        "omarchy-system-lock",
        "omarchy-launch-browser",
        "omarchy-launch-terminal",
        "omarchy-audio-output-volume",
        "omarchy-shell",
    }
    on_omarchy = is_omarchy()
    for name, route in routes.items():
        if "run" in route:
            raw_cmd = route["run"][0]
            cmd = os.path.expanduser(raw_cmd)
            if shutil.which(cmd):
                line(True, f"route {name}: {raw_cmd}")
            else:
                fb = _resolve_standalone_argv(route["run"])
                if fb and fb is not route["run"] and shutil.which(str(fb[0])):
                    line(True, f"route {name}: {fb[0]} (standalone fallback)")
                elif not on_omarchy and os.path.basename(cmd) in _omarchy_optional_bins:
                    print(f"  --   route {name}: {raw_cmd} (optional on standalone Hyprland)")
                else:
                    line(False, f"route {name}: {raw_cmd}", "command not found")
    return 0 if ok else 1


def _format_did_items(did, err_fmt=" !{err}", ans_fmt=" => {ans}"):
    import json
    parts = []
    for d in did or ():
        route = d.get("route", "?")
        args = d.get("args") or {}
        s = route + (f" {json.dumps(args, ensure_ascii=False)}" if args else "")
        if d.get("answer") and route != "answer":
            s += ans_fmt.format(ans=d["answer"])
        if d.get("error"):
            s += err_fmt.format(err=d["error"])
        parts.append(s)
    return "; ".join(parts)


def cmd_log(argv):
    import json
    n = int(argv[0]) if argv and argv[0].isdigit() else 15
    try:
        with open(LOG) as f:
            lines = f.readlines()[-n:]
    except OSError:
        print("Nothing heard yet.")
        return 0
    flags = (
        ("model_error", "  (model unreachable)"), ("cancelled", "  (taken back)"),
        ("joined", "  (said in two parts)"), ("confirmed_action", "  (confirmed)"),
        ("confirmation_cancelled", "  (confirm cancelled)"), ("confirmation_pending", "  (awaiting yes)"),
        ("stream_stt", "  (stream stt)"),
    )
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("mode") == "dictate":
            w = int(e.get("words") or 0)
            out_tag = str(e.get("output") or "type")
            ms = e.get("heard_ms", "-")
            print(f"{e.get('time')}  [dictate]  {w} {'word' if w == 1 else 'words'} -> {out_tag}   [{ms} ms]")
            continue
        if "heard" not in e:
            print(f"{e.get('time')}  ERROR {e.get('error')}")
            continue
        speed = f"{e.get('heard_ms', '-')}+{e.get('model_ms', '-')} ms" + (f" +{e['voice_ms']} ms voice" if "voice_ms" in e else "")
        note = "".join(lbl for k, lbl in flags if e.get(k))
        if e.get("barged_in"):
            note += f"  (cut in after: {e.get('said', '')!r})"
        print(f"{e.get('time')}  \"{e['heard']}\"\n    -> {_format_did_items(e.get('did'))}   [{speed}]{note}")
    return 0


# --------------------------------------------- programs through fogg --
#
# A route's command may want to say something back, or to speak. These let it
# use fogg's own spark for that, so nothing else has to draw one.

def reading_ms(cfg, text):
    """How long a line of this length stays up when nobody says how long."""
    o = cfg.get("overlay", {})
    return int(min(o.get("done_ms", 1300) + len(text) * o.get("answer_ms_per_char", 55), 20000))


def cmd_show(cfg, argv):
    how, hold, words, it = "speaking", 0.0, [], iter(argv)
    for a in it:
        if words:
            words.append(a)
        elif a in ("--heard", "--done", "--error"):
            how = {"--heard": "thinking", "--done": "done", "--error": "error"}[a]
        elif a == "--for":
            try:
                hold = float(next(it, ""))
            except ValueError:
                words = []
                break
        else:
            words.append(a)
    text = " ".join(words).strip()
    if not text:
        print("Usage: fogg show [--heard | --done | --error] [--for SECONDS] TEXT...", file=sys.stderr)
        return 1
    msg = {"state": how, "text": text, "style": style_of(cfg),
           "hold": int(hold * 1000) if hold > 0 else reading_ms(cfg, text)}
    if how == "speaking":
        msg["kind"] = "answer"
        record_last_reply(text, source="show")
    if not overlay_send(msg) and not (overlay_start() and overlay_send(msg)):
        raise Problem("The spark is not running (fogg check)")
    return 0


def cmd_note(argv):
    import json
    hold, words = 600.0, list(argv)
    if words[:1] == ["--for"]:
        try:
            hold, words = float(words[1]), words[2:]
        except (IndexError, ValueError):
            print("Usage: fogg note [--for SECONDS] TEXT...", file=sys.stderr)
            return 1
    text = " ".join(words).strip()
    if text:
        write("note", json.dumps({"text": text, "until": time.time() + hold}))
    else:
        remove("note")
    return 0


