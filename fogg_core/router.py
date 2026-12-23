# --------------------------------------------------------- router & model --

def _trim_prompt_text(text, max_len):
    s = " ".join(str(text or "").split())
    if len(s) <= max_len:
        return s
    cut = s[: max_len - 1].rsplit(" ", 1)[0].rstrip(".,;:-(")
    return (cut or s[: max_len - 1]) + "…"


def _compact_routes_for_prompt(routes):
    """Return a non-mutating compact copy of `routes` for the router system prompt.

    Deduplicates enum map aliases that point to the same canonical target, strips
    tautological arg descriptions, normalizes whitespace, and caps legacy verbose
    descriptions so older `~/.config/fogg/config.toml` files shrink automatically
    while `resolve_args()` retains every alias in the live `routes` dict.
    """
    compact = {}
    for name, route in routes.items():
        if not isinstance(route, dict):
            compact[name] = route
            continue
        r = dict(route)
        rdesc = _trim_prompt_text(r.get("description") or "", 140)
        if rdesc:
            r["description"] = rdesc
        elif "description" in r:
            r["description"] = ""
        specs = arg_specs(route)
        if specs:
            new_args = {}
            for arg, sp in specs.items():
                nsp = dict(sp)
                arg_low = str(arg).lower()
                desc = " ".join(str(nsp.get("description") or "").split())
                desc_low = desc.lower()
                if desc_low in (arg_low, f"{arg_low}s", "unused"):
                    desc = ""
                elif (
                    desc
                    and not any(c in desc for c in "/|:,;-'\"")
                    and len(desc_low.split()) <= 3
                    and arg_low in desc_low.split()
                ):
                    desc = ""
                if "map" in nsp and isinstance(nsp["map"], dict):
                    by_val, order = {}, []
                    for k, v in nsp["map"].items():
                        ks, vs = str(k), str(v)
                        vl = vs.lower()
                        if vl not in by_val:
                            by_val[vl] = (ks, vs)
                            order.append(vl)
                        elif ks.lower() == vl:
                            by_val[vl] = (ks, vs)
                    nsp["map"] = {by_val[vl][0]: by_val[vl][1] for vl in order}
                    first_k = by_val[order[0]][0] if order else ""
                    if desc and first_k and desc.lower() == f"default {first_k.lower()}":
                        desc = ""
                if desc:
                    nsp["description"] = _trim_prompt_text(desc, 78)
                else:
                    nsp.pop("description", None)
                new_args[arg] = nsp
            r["args"] = new_args
        compact[name] = r
    return compact


_PROMPT_GROUP_OPEN = ("open_app", "open_folder", "open_url", "web_search", "terminal")
_PROMPT_GROUP_MEDIA = ("media", "volume")
_PROMPT_GROUP_WINDOW = ("window", "windows", "workspace")
_PROMPT_GROUP_DESKTOP = ("desktop", "device", "nightlight", "lock", "screenshot")
_PROMPT_GROUP_REMIND = ("timer", "reminder", "watch", "notes")
_PROMPT_GROUP_FOGG = (
    "voice", "wake_word", "stay", "talkback", "followup_window",
    "caption_bubble", "tray_icon", "barge_in", "gpu_idle_timeout",
    "fast_path", "activation_key", "dictation", "model", "music_player",
    "media_check", "audio_enhance", "memory", "bug_report", "setup_wizard",
)
_PROMPT_DEVICE_CONTROLS = (
    "audio_output", "mic", "brightness", "dnd", "bluetooth",
    "network", "power", "settings", "history",
)
_PROMPT_DESKTOP_TARGETS = (
    "theme", "wallpaper", "font", "bar", "animations",
    "idle", "screensaver", "touchpad",
)


def _build_prompt_routes(routes):
    """Project `routes` into a compact grouped menu for the LLM router prompt.

    Collapses overlapping routes (open/media/window/desktop/remind) and Fogg
    self-settings into 6 grouped routes (15 routes total for the shipped config)
    without mutating `routes`. Single-member subsets, dynamic routes (`evolve`,
    `learn`), and user `routes.d/*.toml` custom routes pass through verbatim.
    """
    if not isinstance(routes, dict):
        return routes

    group_specs = []
    absorbed = set()

    def _register_group(gname, members, builder):
        present = [m for m in members if m in routes]
        if len(present) >= 2:
            group_specs.append((gname, present, builder))
            absorbed.update(present)

    def _make_open(present):
        kind_map = {}
        for m, k in (
            ("open_app", "app"),
            ("open_folder", "folder"),
            ("open_url", "url"),
            ("web_search", "search"),
            ("terminal", "terminal"),
        ):
            if m in present:
                kind_map[k] = k
        return {
            "description": "Open an app, folder, URL, browser search, or terminal command.",
            "args": {
                "kind": {"map": kind_map},
                "target": {},
            },
        }

    def _make_media(present):
        op_map = {}
        if "media" in present:
            for k in ("play_pause", "next", "prev"):
                op_map[k] = k
        if "volume" in present:
            for k in ("vol_up", "vol_down", "mute", "unmute", "vol_toggle", "vol_set", "vol_status"):
                op_map[k] = k
        return {
            "description": "Playback or speaker volume (bare 'Fogg, mute' = volume).",
            "args": {
                "op": {"map": op_map},
                "value": {"optional": True},
            },
        }

    def _make_window(present):
        op_map = {}
        if "windows" in present:
            for k in ("focus", "list", "move", "close"):
                op_map[k] = k
        if "window" in present:
            for k in ("close", "fullscreen", "float"):
                op_map[k] = k
        if "workspace" in present:
            op_map["workspace"] = "workspace"
        args = {"op": {"map": op_map}}
        if "windows" in present:
            args["target"] = {"optional": True}
        if "workspace" in present or "windows" in present:
            args["workspace"] = {"type": "integer", "description": "1-10", "optional": True}
        return {
            "description": "Hyprland windows & workspaces.",
            "args": args,
        }

    def _make_desktop(present):
        tmap = {}
        if "desktop" in present:
            for k in _PROMPT_DESKTOP_TARGETS:
                tmap[k] = k
        if "nightlight" in present:
            tmap["nightlight"] = "nightlight"
        if "lock" in present:
            tmap["lock"] = "lock"
        if "screenshot" in present:
            tmap["screenshot"] = "screenshot"
        if "device" in present:
            for k in _PROMPT_DEVICE_CONTROLS:
                tmap[k] = k
        return {
            "description": "Desktop, hardware, lock, screenshot & UI panels (stay-awake=idle).",
            "args": {
                "target": {"map": tmap},
                "op": {"optional": True},
                "value": {"optional": True},
            },
        }

    def _make_remind(present):
        kmap = {}
        for m, k in (("timer", "timer"), ("reminder", "reminder"), ("watch", "watch"), ("notes", "note")):
            if m in present:
                kmap[k] = k
        return {
            "description": "Timers, reminders, watchers, personal notes.",
            "args": {
                "kind": {"map": kmap},
                "op": {"map": {k: k for k in ("start", "add", "list", "search", "status", "cancel", "delete", "clear")}, "optional": True},
                "text": {"optional": True},
                "duration": {"optional": True},
                "target": {"optional": True},
                "tag": {"optional": True},
            },
        }

    def _make_fogg(present):
        smap = {k: k for k in present}
        return {
            "description": "Fogg settings, voice, model, music player, memory, bugs, tutorial.",
            "args": {
                "setting": {"map": smap},
                "op": {"optional": True},
                "value": {"optional": True},
            },
        }

    _register_group("open", _PROMPT_GROUP_OPEN, _make_open)
    _register_group("media", _PROMPT_GROUP_MEDIA, _make_media)
    _register_group("window", _PROMPT_GROUP_WINDOW, _make_window)
    _register_group("desktop", _PROMPT_GROUP_DESKTOP, _make_desktop)
    _register_group("remind", _PROMPT_GROUP_REMIND, _make_remind)
    _register_group("fogg", _PROMPT_GROUP_FOGG, _make_fogg)

    # `agent` is redundant when `harness` is present; keep it callable if emitted directly.
    if "harness" in routes and "agent" in routes:
        absorbed.add("agent")

    member_to_group = {}
    for gname, present, builder in group_specs:
        for m in present:
            member_to_group[m] = (gname, present, builder)

    compact = _compact_routes_for_prompt(routes)
    prompt_routes = {}
    emitted_groups = set()
    for name in routes:
        if name in member_to_group:
            gname, present, builder = member_to_group[name]
            if gname not in emitted_groups:
                emitted_groups.add(gname)
                prompt_routes[gname] = builder(present)
            continue
        if name in absorbed:
            continue
        prompt_routes[name] = compact[name]
    return prompt_routes


def instructions(cfg, routes):
    """Everything the model is told before it hears a word."""
    prompt_routes = _build_prompt_routes(routes)
    bare = [name for name, route in prompt_routes.items() if not route.get("args")] or ["-"]
    parts = [cfg.get("model", {}).get("prompt", "").strip()]
    vocab_line = vocabulary_prompt_line(cfg)
    if vocab_line:
        parts.append(vocab_line)
    music_line = music_player_prompt_line(cfg)
    if music_line:
        parts.append(music_line)
    _append_core_behavior(parts)
    if self_improve_enabled(cfg):
        parts.append(SELF_IMPROVE_PROMPT)
        _append_learned_rules(cfg, parts)
    parts.append("Routes:\n" + route_menu(prompt_routes, []))
    parts.append(REPLY_RULES % (", ".join(bare), bare[0]))
    return "\n\n".join(p for p in parts if p)


def _read_tail_lines(filepath, limit, max_bytes=65536):
    """Read up to the last `limit` non-empty lines via a bounded reverse-seek tail read."""
    if limit <= 0:
        return []
    try:
        with open(filepath, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size <= 0:
                return []
            read_from = max(0, size - max_bytes)
            f.seek(read_from)
            data = f.read(size - read_from)
    except OSError:
        return []
    if read_from > 0:
        nl = data.find(b"\n")
        if nl < 0:
            return []
        data = data[nl + 1:]
    lines = [ln for ln in data.decode("utf-8", "replace").splitlines() if ln.strip()]
    return lines[-limit:]


def recent_exchanges(cfg):
    """The last few things said to fogg and what came of them, as lines for
    the model, so that a follow-up ("and in miles?") makes sense. Only what
    was said within [conversation] memory_s seconds; '' when there is nothing."""
    import json
    c = cfg.get("conversation", {})
    memory, turns = c.get("memory_s", 180), int(c.get("turns", 4))
    if memory <= 0 or turns <= 0:
        return ""
    raw = _read_tail_lines(LOG, turns, max_bytes=65536)
    if not raw:
        return ""
    lines = []
    for one in raw:
        try:
            e = json.loads(one)
            age = time.time() - time.mktime(time.strptime(e["time"], "%Y-%m-%d %H:%M:%S"))
            heard, did = e["heard"], e.get("did") or []
        except (ValueError, KeyError, TypeError):
            continue
        if not 0 <= age <= memory or not did:
            continue
        # An answer spoken aloud and cut short: distinguish whether the full
        # text had already been displayed on screen vs cut mid-generation.
        if e.get("barged_in"):
            if e.get("displayed_in_full"):
                cut = f" (shown in full on screen; the user cut voice playback off early after: \"{e.get('said', '')}\")"
            else:
                cut = f" (said aloud; the user cut in when you had got as far as: \"{e.get('said', '')}\")"
        else:
            cut = ""
        parts = []
        for d in did:
            if not isinstance(d.get("args", {}), dict):
                continue
            if d.get("route") == "answer":
                parts.append(f"you said: {d['args'].get('text', '')}{cut}")
            else:
                args_str = json.dumps(d.get("args") or {}, ensure_ascii=False)
                if len(args_str) > 260:
                    args_str = args_str[:259] + "…"
                item = f"you did: {d.get('route')} {args_str}"
                if d.get("answer"):
                    ans_str = str(d["answer"])
                    if len(ans_str) > 260:
                        ans_str = ans_str[:259] + "…"
                    item += f" -> you said: {ans_str}{cut}"
                if d.get("error"):
                    item += f" (failed: {str(d['error'])[:200]})"
                parts.append(item)
        came = "; ".join(parts)
        heard_short = heard[:260] + ("…" if len(heard) > 260 else "")
        lines.append(f"- {int(age)} s ago the user said: {heard_short}\n  {came}"[:900])
    return "\n".join(lines)


def going_on():
    """What a program that works through fogg said is going on (`fogg note`),
    '' when nothing, or when its time is up."""
    import json
    try:
        note = json.loads(read("note") or "{}")
        return str(note["text"])[:500] if note["until"] > time.time() else ""
    except (ValueError, KeyError, TypeError):
        return ""


def _send_folder_names_enabled(cfg):
    """Opt-in privacy flag: only include top-level/bookmarked folder names in
    model-routed prompts when `[model] send_folder_names = true` (explicit bool)."""
    if not isinstance(cfg, dict):
        return False
    m = cfg.get("model")
    return isinstance(m, dict) and m.get("send_folder_names") is True


def question(heard, window, history="", cfg=None):
    where = " | ".join(filter(None, (window.get("class"), window.get("title")))) or "none"
    earlier = f"Earlier, already dealt with:\n{history}\n\n" if history else ""
    if os.path.exists(path("stay")):
        staying = ("You are staying: the user asked you to keep listening, so this was heard without "
                   "your name. Speech clearly not meant for you (said to someone else, a video) goes "
                   "to ignore.\n")
    elif os.path.exists(path("followup")):
        staying = ("Follow-up window: you are still listening after your last turn, so this was heard "
                   "without your name. Treat follow-ups and replies as meant for you; speech clearly "
                   "not meant for you (said to someone else, a video, background noise) goes to ignore.\n")
    else:
        staying = ""
    noted = going_on()
    noted = f"Going on: {noted}\n" if noted else ""
    running_tasks = running_tasks_context()
    active_mem = memory_router_context(cfg) if callable(globals().get("memory_router_context")) else ""
    folders_ctx = (
        _user_folders_prompt_line()
        if _send_folder_names_enabled(cfg) and callable(globals().get("_user_folders_prompt_line"))
        else ""
    )
    tour_ctx = active_orb_tour_context()
    return (f"{earlier}Now: {time.strftime('%A %d %B %Y, %H:%M')}\n{staying}{noted}{running_tasks}{active_mem}{folders_ctx}{tour_ctx}"
            f"Focused window: {where}\nHeard: {heard}")


_PROVIDERS_MOD = None


def _providers():
    """Load the repo's provider-agnostic LLM module (`providers.py`) lazily."""
    global _PROVIDERS_MOD
    if _PROVIDERS_MOD is None:
        import importlib.util
        mod_path = os.path.join(HERE, "providers.py")
        spec = importlib.util.spec_from_file_location("fogg_providers", mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PROVIDERS_MOD = mod
    return _PROVIDERS_MOD


def normalize_provider(name, default="claude"):
    return _providers().normalize_provider(name, default=default)


def clean_model_name(model):
    return _providers().clean_model_name(model)


def harness_provider_switch_updates(cfg, new_provider):
    """Config updates keeping an inherited harness consistent with a router provider switch.

    A harness that inherits the router provider (`harness.provider = ""`) but overrides the
    model (e.g. "opus") would otherwise hand that model to the new provider (`agy --model opus`).
    Clear the stale override so the harness follows the new provider and its own model.
    """
    h = cfg.get("harness", {}) if isinstance(cfg, dict) else {}
    if str(h.get("provider") or "").strip() or not str(h.get("model") or "").strip():
        return {}
    if normalize_provider(new_provider) == provider_of(cfg):
        return {}
    return {("harness", "model"): ""}


def provider_spec(provider):
    return _providers().provider_spec(provider)


def provider_list():
    p = _providers()
    return [p.PROVIDERS[pid] for pid in p.PROVIDER_ORDER]


def provider_of(cfg):
    return _providers().provider_of(cfg)


def provider_settings(cfg, provider=None):
    return _providers().provider_settings(cfg, provider=provider)


def provider_default_model(cfg, provider=None):
    return _providers().provider_default_model(cfg, provider=provider)


def provider_default_web_model(cfg, provider=None):
    return _providers().provider_default_web_model(cfg, provider=provider)


def provider_key_file(provider):
    return _providers().provider_key_file(CONFIG_DIR, provider)


def get_provider_api_key(cfg, provider):
    return _providers().resolve_api_key(cfg, provider, CONFIG_DIR)


def set_provider_api_key(provider, key):
    return _providers().write_provider_key_file(CONFIG_DIR, provider, key)


def provider_key_status(cfg, provider):
    return _providers().provider_key_status(cfg, provider, CONFIG_DIR)


def fallback_setting_of(cfg):
    return _providers().fallback_setting_of(cfg)


def fallback_candidates(cfg, primary=None, *, probe_local=True):
    return _providers().fallback_candidates(cfg, primary=primary, config_dir=CONFIG_DIR, probe_local=probe_local)


def omarchy_agent_status(provider):
    return _providers().omarchy_agent_status(provider)


def omarchy_agents_summary():
    return _providers().omarchy_agents_summary()


def provider_paused_info(provider, *, model=None):
    """Return cooldown or Omarchy Agents exhausted-quota info for `provider`, or None."""
    cd = provider_cooldown(provider)
    if cd:
        return cd
    ost = omarchy_agent_status(provider)
    reason = _providers().omarchy_exhausted_reason(ost, provider=provider, model=model)
    if reason:
        return {"provider": normalize_provider(provider), "reason": reason, "kind": "quota", "source": "omarchy_agents"}
    return None


def effective_model_status(cfg, *, primary=None, model=None, probe_local=False):
    """Return effective runtime provider/model info, accounting for paused primary + fallback."""
    return _providers().effective_model_status(
        cfg, primary=primary, model=model, config_dir=CONFIG_DIR, run_dir=RUN, probe_local=probe_local,
    )


def provider_cooldown(provider):
    return _providers().get_provider_cooldown(provider, RUN)


def active_provider_cooldowns():
    return _providers().active_provider_cooldowns(RUN)


def record_provider_cooldown(provider, reason, *, duration_s=None):
    return _providers().record_provider_cooldown(provider, reason, RUN, duration_s=duration_s)


def clear_provider_cooldown(provider):
    return _providers().clear_provider_cooldown(provider, RUN)


def clear_all_provider_cooldowns():
    return _providers().clear_all_provider_cooldowns(RUN)


def model_client(cfg, *, provider=None, model=None, effort=None, timeout_s=None,
                 allow_fallback=True, bypass_cooldown=False):
    """Build the single provider-agnostic ModelClient for any LLM call in fogg."""
    p = _providers()
    return p.ModelClient(
        cfg,
        provider=provider,
        model=model,
        effort=effort,
        timeout_s=timeout_s,
        config_dir=CONFIG_DIR,
        run_dir=RUN,
        claude_brain_factory=lambda c, system_prompt=None: _CLAUDE_ROUTER_POOL.acquire(c, system_prompt=system_prompt),
        talked_on_cls=TalkedOn,
        allow_fallback=allow_fallback,
        bypass_cooldown=bypass_cooldown,
    )


def claude_command(cfg):
    command = cfg.get("model", {}).get("claude", {}).get("command", ["claude"])
    return expand([command] if isinstance(command, str) else list(command))


_CLAUDE_COMMON_LEAN_ENV = (
    ("DISABLE_NON_ESSENTIAL_MODEL_CALLS", "1"),
    ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
    ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "1"),
    ("DISABLE_AUTOUPDATER", "1"),
    ("DISABLE_TELEMETRY", "1"),
    ("DISABLE_ERROR_REPORTING", "1"),
    ("CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY", "1"),
)

_CLAUDE_SINGLE_TURN_LEAN_ENV = (
    ("CLAUDE_CODE_DISABLE_CLAUDE_MDS", "1"),
    ("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1"),
)


def _claude_cli_env(*, single_turn=True, base_env=None):
    """Build a lean subprocess environment for Claude Code CLI calls.

    Suppresses hidden Haiku sidecalls, auto-updater/telemetry traffic, and
    auto-memory prompt injection (which otherwise creates ~260 uncached tokens
    per turn and slows cold startups). Single-turn calls (router, vision,
    clipboard, logs, web) also skip CLAUDE.md and background-task setup while
    multi-step harness sessions retain repo CLAUDE.md loading.
    """
    env = dict(os.environ if base_env is None else base_env)
    for k, v in _CLAUDE_COMMON_LEAN_ENV:
        env.setdefault(k, v)
    if single_turn:
        for k, v in _CLAUDE_SINGLE_TURN_LEAN_ENV:
            env.setdefault(k, v)
    return env


def _encode_images_b64(images):
    return _providers().encode_images_b64(images)


class Claude:
    """One decision from Claude through the Claude Code CLI."""

    def __init__(self, cfg, routes=None, system_prompt=None):
        import subprocess
        m = cfg.get("model", {})
        c = m.get("claude", {})
        self.timeout = m.get("timeout_s", 20)
        self.asked = False
        os.makedirs(STATE_DIR, exist_ok=True)
        self.log_path = os.path.join(STATE_DIR, "claude.log")
        self.log = open(self.log_path, "ab")
        prompt_text = system_prompt if system_prompt is not None else instructions(cfg, routes or {})
        model = _providers().normalize_claude_model(c.get("model"))
        argv = claude_command(cfg) + [
            "--print", "--model", model, "--effort", str(c.get("effort", "low")),
            "--system-prompt", prompt_text,
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence", "--no-chrome",
            "--input-format", "stream-json", "--output-format", "stream-json",
            "--include-partial-messages", "--verbose",
        ]
        try:
            self.proc = subprocess.Popen(argv, cwd=RUN, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=self.log, start_new_session=True,
                                         env=_claude_cli_env(single_turn=True))
        except OSError:
            self.log.close()
            raise

    def ask(self, text, stop=None, on_delta=None, images=None):
        """Send text (and optional images). Returns (reply, facts)."""
        import json
        self.asked = True
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": mtype, "data": b64}}
            for mtype, b64 in _encode_images_b64(images)
        ] + [{"type": "text", "text": text}]
        self.proc.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n").encode())
        self.proc.stdin.flush()
        try:
            for event in _iter_stream_json(self.proc, self.timeout, stop=stop,
                                           timeout_msg=f"Claude did not answer within {self.timeout} s", poll_s=0):
                if on_delta is not None and event.get("type") == "stream_event":
                    ev = event.get("event") or {}
                    if ev.get("type") == "content_block_delta":
                        delta = ev.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            on_delta(delta["text"])
                    continue
                if event.get("type") != "result":
                    continue
                if event.get("is_error") or event.get("subtype") != "success":
                    raise RuntimeError(str(event.get("result") or event.get("subtype"))[:200])
                usage = event.get("usage") or {}
                read_in = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                return event.get("result") or "", {"tokens": [read_in, usage.get("output_tokens")]}
        except TalkedOn:
            self.asked = False
            raise
        raise RuntimeError("the claude command stopped: " + self.complaint())

    def complaint(self):
        return _tail_last_line(self.log_path)

    def close(self, wait=False):
        import subprocess
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            if not self.asked:
                _kill_pg(self.proc, wait=wait)
            elif wait:
                try:
                    self.proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    _kill_pg(self.proc, wait=True, sigterm_timeout=0.5)
        for stream in (self.proc.stdin, self.proc.stdout):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass
        if not self.log.closed:
            self.log.close()


_ORIG_CLAUDE_CLS = Claude


class ClaudeRouterPool:
    """Single-slot warm standby pool of unused `Claude` router subprocesses.

    Each `Claude` process serves at most ONE turn (zero cross-turn context leakage)
    and is closed afterward; while active in a long-lived process (e.g. `fogg listen`
    or multi-turn follow-up), a clean standby can be warmed in the background and
    automatically shuts down after `idle_s` seconds of inactivity or process exit.
    """

    def __init__(self, idle_s=45.0):
        import atexit
        import threading
        self.idle_s = max(5.0, float(idle_s))
        self.auto_refill = False
        self._lock = threading.Lock()
        self._key = None
        self._brain = None
        self._timer = None
        atexit.register(self.close)

    @staticmethod
    def _make_key(cfg, system_prompt):
        import hashlib
        c = (cfg.get("model") or {}).get("claude") or {}
        cmd = tuple(claude_command(cfg))
        model = _providers().normalize_claude_model(c.get("model"))
        effort = str(c.get("effort", "low"))
        h = hashlib.sha256(str(system_prompt or "").encode("utf-8")).hexdigest()[:16]
        return (cmd, model, effort, h)

    def _cancel_timer_locked(self):
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None

    def _schedule_idle_locked(self):
        import threading
        self._cancel_timer_locked()
        t = threading.Timer(self.idle_s, self.close)
        t.daemon = True
        t.start()
        self._timer = t

    def acquire(self, cfg, system_prompt=None):
        if Claude is not _ORIG_CLAUDE_CLS or system_prompt is None:
            return Claude(cfg, system_prompt=system_prompt)
        key = self._make_key(cfg, system_prompt)
        stale = None
        with self._lock:
            if self._brain is not None:
                if self._key == key and self._brain.proc.poll() is None and not self._brain.asked:
                    brain = self._brain
                    self._brain = None
                    self._key = None
                    self._cancel_timer_locked()
                    return brain
                stale = self._brain
                self._brain = None
                self._key = None
                self._cancel_timer_locked()
        if stale is not None:
            stale.close()
        return Claude(cfg, system_prompt=system_prompt)

    def warm(self, cfg, system_prompt):
        if Claude is not _ORIG_CLAUDE_CLS or not system_prompt:
            return
        key = self._make_key(cfg, system_prompt)
        stale = None
        with self._lock:
            if self._brain is not None:
                if self._key == key and self._brain.proc.poll() is None and not self._brain.asked:
                    self._schedule_idle_locked()
                    return
                stale = self._brain
                self._brain = None
                self._key = None
                self._cancel_timer_locked()
        if stale is not None:
            stale.close()
        try:
            fresh = Claude(cfg, system_prompt=system_prompt)
        except Exception:
            return
        extra = None
        with self._lock:
            if self._brain is None:
                self._brain = fresh
                self._key = key
                self._schedule_idle_locked()
            else:
                extra = fresh
        if extra is not None:
            extra.close()

    def maybe_refill(self, cfg, system_prompt):
        import threading
        if not self.auto_refill or Claude is not _ORIG_CLAUDE_CLS or not system_prompt:
            return
        if provider_of(cfg) != "claude":
            return
        threading.Thread(target=self.warm, args=(cfg, system_prompt), daemon=True).start()

    def close(self):
        with self._lock:
            brain = self._brain
            self._brain = None
            self._key = None
            self._cancel_timer_locked()
        if brain is not None:
            try:
                brain.close()
            except Exception:
                pass


_CLAUDE_ROUTER_POOL = ClaudeRouterPool()


def _close_brain_safe(brain, wait=False):
    """Close a prepared router brain (or `_DeferredBrain`) without ever blocking on `wait=False`."""
    if brain is None:
        return
    try:
        brain.close(wait=wait)
    except TypeError:
        try:
            brain.close()
        except Exception:
            pass
    except Exception:
        pass


class _DeferredBrain:
    """Thread-safe lazy handle for an asynchronously warmed router brain.

    - Never blocks fast-path hits or worker exit (`close(wait=False)`).
    - Guarantees any late-arriving `ready_brain()` result is immediately closed
      with `wait=False` if the turn already finished or took a fast-path.
    """

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._started = False
        self._closed = False
        self._done = threading.Event()
        self._brain = None
        self._thread = None

    @property
    def started(self):
        return self._started

    def start(self, fn):
        import threading
        with self._lock:
            if self._started or self._closed:
                return False
            self._started = True

        def _run():
            b = None
            try:
                b = fn()
            except Exception:
                b = None
            to_close = None
            with self._lock:
                if self._closed:
                    to_close = b
                else:
                    self._brain = b
                self._done.set()
            if to_close is not None:
                _close_brain_safe(to_close, wait=False)

        t = threading.Thread(target=_run, name="fogg-ready-brain", daemon=True)
        with self._lock:
            self._thread = t
        t.start()
        return True

    def take(self, *, wait_s=0.0, stop=None):
        """Return and take ownership of the prepared brain, or None."""
        if not self._started or self._closed:
            return None
        if wait_s > 0 and not self._done.is_set():
            deadline = time.monotonic() + float(wait_s)
            while not self._done.is_set():
                if stop and stop():
                    self.close(wait=False)
                    raise TalkedOn()
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._done.wait(min(0.025, rem))
        with self._lock:
            if self._closed:
                return None
            b, self._brain = self._brain, None
            return b

    def close(self, wait=False):
        with self._lock:
            self._closed = True
            b, self._brain = self._brain, None
        if b is not None:
            _close_brain_safe(b, wait=wait)


def ready_brain(cfg, routes, settle=0.0):
    return model_client(cfg).prepare(instructions(cfg, routes), settle=settle)


def openai_settings(cfg):
    m = cfg.get("model", {})
    return m.get("openai") or m


def _extract_ready_speech_pieces(text, emit_at, done=False, stream_clauses=True, clause_min_chars=36):
    """Extract newly ready spoken chunks from streamed text.

    Always emits complete sentences (>= 12 chars ending in .!?…). When
    `stream_clauses` is enabled and no sentence break is present yet, emits a
    long natural clause (>= `clause_min_chars` chars ending in , ; : followed
    by whitespace) so TTS starts speaking early without choppy prosody.
    """
    import re
    emitted = []
    while True:
        rem = text[emit_at:]
        if not rem:
            break
        m = re.match(r'.+?(?:[.!?…]+["\'”’)\]]*\s+)', rem, flags=re.S)
        if m:
            end = m.end()
            while len(rem[:end].strip()) < 12:
                m2 = re.match(r'.+?(?:[.!?…]+["\'”’)\]]*\s+)', rem[end:], flags=re.S)
                if not m2:
                    end = 0
                    break
                end += m2.end()
            if not end:
                break
            emitted.append(rem[:end])
            emit_at += end
            continue
        if stream_clauses:
            mc = re.match(r'.+?(?:[,;:]+["\'”’)\]]*\s+)', rem, flags=re.S)
            if mc and len(rem[:mc.end()].strip()) >= clause_min_chars:
                emitted.append(rem[:mc.end()])
                emit_at += mc.end()
                continue
        break
    if done:
        rem = text[emit_at:]
        if rem.strip():
            emitted.append(rem)
            emit_at = len(text)
    return emitted, emit_at


class AnswerStream:
    """Incrementally extracts complete sentences/clauses from a streamed single-route
    `{"route": "answer", "args": {"text": "..."}}` JSON response."""

    _ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}

    def __init__(self, stream_clauses=True):
        self._raw = self.text = self._high_sur = ""
        self._pos = self._emit_at = 0
        self._in_text = self.done = self.aborted = False
        self._esc = None
        self._stream_clauses = bool(stream_clauses)

    def feed(self, delta):
        if self.aborted or self.done or not delta:
            return []
        self._raw += delta
        if not self._in_text and not self._find_text_start():
            return []
        self._decode_more()
        emitted, self._emit_at = _extract_ready_speech_pieces(
            self.text, self._emit_at, done=self.done, stream_clauses=self._stream_clauses
        )
        return emitted

    def _find_text_start(self):
        import re
        s, i = self._raw, 0
        while i < len(s):
            if s[i].isspace():
                i += 1
            elif s.startswith("<think>", i):
                end = s.find("</think>", i + 7)
                if end < 0:
                    return False
                i = end + 8
            elif s.startswith("```", i):
                nl = s.find("\n", i + 3)
                if nl < 0:
                    return False
                i = nl + 1
            elif "<think>".startswith(s[i:]) or "```".startswith(s[i:]):
                return False
            else:
                break
        if i >= len(s):
            return False
        head = s[i:]
        if head[0] != "{" or re.match(r'^\{\s*"steps"\s*:', head):
            self.aborted = True
            return False
        m_route = re.search(r'"route"\s*:\s*"([^"]+)"', head)
        if not m_route:
            if len(head) > 120:
                self.aborted = True
            return False
        if m_route.group(1) != "answer":
            self.aborted = True
            return False
        m_text = re.search(r'"args"\s*:\s*\{\s*"text"\s*:\s*"', head[m_route.end():])
        if not m_text:
            return False
        self._pos = i + m_route.end() + m_text.end()
        self._in_text = True
        return True

    def _decode_more(self):
        import json
        s, n, out = self._raw, len(self._raw), []

        def flush_sur():
            if self._high_sur:
                out.append("\ufffd")
                self._high_sur = ""

        while self._pos < n:
            ch = s[self._pos]
            if self._esc is not None:
                if self._esc == "":
                    self._pos += 1
                    if ch == "u":
                        self._esc = "u"
                    else:
                        if ch in self._ESC:
                            flush_sur()
                        out.append(self._ESC.get(ch, ch))
                        self._esc = None
                else:
                    take = s[self._pos:self._pos + (5 - len(self._esc))]
                    self._esc += take
                    self._pos += len(take)
                    if len(self._esc) < 5:
                        break
                    code_hex, self._esc = self._esc[1:], None
                    try:
                        val = int(code_hex, 16)
                    except ValueError:
                        out.append("\ufffd")
                        continue
                    if 0xD800 <= val <= 0xDBFF:
                        flush_sur()
                        self._high_sur = f"\\u{code_hex}"
                    elif 0xDC00 <= val <= 0xDFFF and self._high_sur:
                        out.append(json.loads(f'"{self._high_sur}\\u{code_hex}"'))
                        self._high_sur = ""
                    else:
                        flush_sur()
                        out.append(chr(val))
                continue
            if ch == "\\":
                self._esc, self._pos = "", self._pos + 1
                continue
            flush_sur()
            self._pos += 1
            if ch == '"':
                self.done = True
                break
            out.append(ch)
        if out:
            self.text += "".join(out)


class TextSentenceStream:
    """Incrementally extracts complete sentences/clauses from a plain-text model
    stream (logs, vision, harness) so TTS starts speaking early."""

    def __init__(self, stream_clauses=True):
        self.text = ""
        self._emit_at = 0
        self._stream_clauses = bool(stream_clauses)

    def feed(self, delta):
        if not delta:
            return []
        self.text += delta
        emitted, self._emit_at = _extract_ready_speech_pieces(
            self.text, self._emit_at, done=False, stream_clauses=self._stream_clauses
        )
        return emitted

    def finish(self):
        emitted, self._emit_at = _extract_ready_speech_pieces(
            self.text, self._emit_at, done=True, stream_clauses=self._stream_clauses
        )
        return emitted

    def reset(self):
        self.text = ""
        self._emit_at = 0


def ask_text(cfg, system_prompt, user_prompt, stop=None, on_delta=None, max_tokens=600,
             timeout_s=None, images=None, provider=None, model=None, effort=None):
    """Ask the configured (or overridden) model for a plain-text reply (with optional images)."""
    client = model_client(cfg, provider=provider, model=model, effort=effort, timeout_s=timeout_s)
    return client.ask_text(
        system_prompt,
        user_prompt,
        images=images,
        max_tokens=max_tokens or 600,
        timeout_s=timeout_s,
        stop=stop,
        on_delta=on_delta,
    )


_ARG_WRAPPER_ALIASES = ("args", "arguments", "params", "parameters", "input")

_ACTION_ARG_SYNONYMS = {
    ("harness", "task"): ("prompt", "instruction", "command", "request", "description", "query", "text"),
    ("evolve", "request"): ("task", "prompt", "instruction", "description", "change", "text"),
    ("web_answer", "query"): ("question", "search", "q", "text"),
    ("open_folder", "path"): ("folder", "dir", "directory", "name", "target"),
}

_ACTION_HEARD_FALLBACK_ARG = {
    "harness": "task",
    "web_answer": "query",
    "evolve": "request",
}


def _extract_route_args(item, route):
    """Extract a route's argument dict from a parsed JSON object, tolerating
    flat top-level arg keys, alias containers ('arguments'/'params'), JSON-encoded
    arg strings, single-arg string shorthand, and common free-text arg synonyms."""
    import json
    specs = arg_specs(route) if isinstance(route, dict) else {}
    req = [k for k, sp in specs.items() if not sp.get("optional")]
    action = str(route.get("action") or "").strip().lower() if isinstance(route, dict) else ""

    raw = item.get("args")
    if raw is None:
        for alias in _ARG_WRAPPER_ALIASES[1:]:
            if alias not in specs and item.get(alias) is not None:
                raw = item.get(alias)
                break

    if isinstance(raw, dict):
        args = dict(raw)
    elif isinstance(raw, str):
        parsed = None
        s = raw.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                cand = json.loads(s)
                if isinstance(cand, dict):
                    parsed = cand
            except ValueError:
                pass
        if parsed is not None:
            args = dict(parsed)
        elif s and len(req) == 1:
            args = {req[0]: s}
        else:
            args = {}
    else:
        args = {}

    for k in specs:
        if args.get(k) in (None, "") and item.get(k) not in (None, ""):
            args[k] = item[k]

    for key in req:
        if str(args.get(key) or "").strip():
            continue
        for syn in _ACTION_ARG_SYNONYMS.get((action, key), ()):
            if syn in specs:
                continue
            val = args.get(syn)
            if isinstance(val, str) and val.strip():
                args[key] = val.strip()
                args.pop(syn, None)
                break
            top_val = item.get(syn)
            if isinstance(top_val, str) and top_val.strip():
                args[key] = top_val.strip()
                break

    return args


def _calls_missing_required_args(calls, routes):
    """True when any parsed (route_name, args) call omits a required route argument."""
    for rname, rargs in calls:
        route = routes.get(rname)
        if not isinstance(route, dict):
            continue
        for k, sp in arg_specs(route).items():
            if not sp.get("optional") and not str((rargs or {}).get(k) or "").strip():
                return True
    return False


def _fill_action_arg_fallbacks(route, raw_args, heard):
    """Fill missing free-text primary arguments from synonyms or spoken `heard`
    text for actions (such as `harness`) that already receive conversation history
    and focused-window context."""
    out = dict(raw_args) if isinstance(raw_args, dict) else {}
    action = str((route or {}).get("action") or "").strip().lower()
    primary = _ACTION_HEARD_FALLBACK_ARG.get(action)
    if not primary:
        return out
    specs = arg_specs(route) if isinstance(route, dict) else {}
    if primary not in specs:
        return out
    cur = out.get(primary)
    if cur is None or not str(cur).strip():
        recovered = ""
        for syn in _ACTION_ARG_SYNONYMS.get((action, primary), ()):
            if syn in specs:
                continue
            v = out.get(syn)
            if isinstance(v, str) and v.strip():
                recovered = v.strip()
                break
        if not recovered:
            recovered = str(heard or "").strip()
        out[primary] = recovered if recovered else ""
    return out


_FOGG_SETTING_ALIASES = {
    "wake": "wake_word",
    "wakeword": "wake_word",
    "tray": "tray_icon",
    "caption": "caption_bubble",
    "captions": "caption_bubble",
    "subtitle": "caption_bubble",
    "subtitles": "caption_bubble",
    "gpu_idle": "gpu_idle_timeout",
    "gpu": "gpu_idle_timeout",
    "keys": "activation_key",
    "key": "activation_key",
    "hotkey": "activation_key",
    "tutorial": "setup_wizard",
    "wizard": "setup_wizard",
    "onboarding": "setup_wizard",
    "bug": "bug_report",
    "bugs": "bug_report",
    "music": "music_player",
    "aec": "audio_enhance",
    "bargein": "barge_in",
    "fastpath": "fast_path",
    "followup": "followup_window",
}
_VOICE_SPEAKERS = frozenset(("bella", "michael", "emma", "heart", "sky", "george", "af_bella", "am_michael", "bf_emma", "af_heart", "af_sky", "bm_george"))
_MODEL_PROVIDERS = frozenset(("claude", "codex", "opencode", "antigravity", "anthropic", "gemini", "openai", "openrouter", "local"))


def _parse_reminder_minutes(raw):
    """Parse a duration like '10m', '1h', '90s', or '15' into integer minutes (>=1)."""
    import re
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)?", s)
    if not m:
        return s
    val = float(m.group(1))
    unit = (m.group(2) or "m")[0]
    if unit == "h":
        mins = round(val * 60)
    elif unit == "s":
        mins = max(1, round(val / 60))
    else:
        mins = round(val)
    return str(max(1, int(mins)))


def _grouped_item_args(item):
    raw = item.get("args")
    args = dict(raw) if isinstance(raw, dict) else {}
    for k, v in item.items():
        if k not in ("route", "args") and k not in args and v is not None:
            args[k] = v
    return args


def _expand_grouped_call(item, routes):
    """Expand a KISS grouped router call (`open`, `media`, `window`, `desktop`,
    `remind`, `fogg`) into its canonical `(route_name, args)` pair in `routes`.

    Returns `None` if `item` is already a canonical flat route call or unknown.
    """
    rname = str(item.get("route") or "").strip()
    if rname not in ("open", "media", "window", "desktop", "remind", "fogg"):
        return None
    a = _grouped_item_args(item)

    def _pick(canon, mapped):
        if canon not in routes:
            return None
        clean = {k: v for k, v in mapped.items() if v is not None and str(v).strip() != ""}
        return canon, _extract_route_args({"route": canon, "args": clean}, routes[canon])

    if rname == "open":
        kind = str(a.get("kind") or a.get("type") or "").strip().lower()
        target = str(a.get("target") or a.get("name") or a.get("path") or a.get("url") or a.get("query") or a.get("command") or "").strip()
        if not kind:
            if a.get("url") or target.startswith(("http://", "https://")):
                kind = "url"
            elif a.get("path") or target.startswith(("/", "~")):
                kind = "folder"
            elif a.get("query"):
                kind = "search"
            elif a.get("command"):
                kind = "terminal"
            else:
                kind = "app"
        if kind in ("app", "open_app", "launch"):
            return _pick("open_app", {"name": target})
        if kind in ("folder", "open_folder", "dir", "directory", "path"):
            return _pick("open_folder", {"path": target})
        if kind in ("url", "open_url", "website", "site", "link"):
            return _pick("open_url", {"url": target})
        if kind in ("search", "web_search", "google", "web"):
            return _pick("web_search", {"query": target})
        if kind in ("terminal", "shell", "cmd", "command"):
            return _pick("terminal", {"command": target})
        return _pick("open_app", {"name": target})

    if rname == "media":
        if "action" in a and "op" not in a:
            return None
        op = str(a.get("op") or a.get("change") or "").strip().lower()
        val = a.get("value")
        if op in ("play_pause", "play", "pause", "resume", "toggle_play"):
            return _pick("media", {"action": "play_pause"})
        if op in ("next", "skip"):
            return _pick("media", {"action": "next"})
        if op in ("prev", "previous", "back"):
            return _pick("media", {"action": "previous"})
        vol_map = {
            "vol_up": "up", "up": "up", "louder": "up", "raise": "up", "increase": "up",
            "vol_down": "down", "down": "down", "quieter": "down", "lower": "down", "decrease": "down",
            "mute": "mute", "unmute": "unmute",
            "vol_toggle": "toggle", "toggle": "toggle",
            "vol_set": "set", "set": "set",
            "vol_status": "status", "status": "status",
        }
        if op in vol_map:
            return _pick("volume", {"change": vol_map[op], "value": val})
        return None

    if rname == "window":
        if "action" in a and "op" not in a:
            return None
        op = str(a.get("op") or "").strip().lower()
        target = str(a.get("target") or a.get("query") or "").strip()
        ws = a.get("workspace") if a.get("workspace") is not None else a.get("number")
        if op == "workspace":
            return _pick("workspace", {"number": ws if ws is not None else target})
        if op in ("fullscreen", "float"):
            return _pick("window", {"action": op})
        if op == "close" and not target and ws is None:
            return _pick("window", {"action": "close"})
        if op in ("focus", "list", "move", "close"):
            return _pick("windows", {"op": op, "query": target, "workspace": ws, "silent": a.get("silent")})
        return None

    if rname == "desktop":
        target = str(a.get("target") or "").strip().lower()
        op = str(a.get("op") or a.get("action") or "").strip().lower()
        val = str(a.get("value") or "").strip()
        if target == "lock":
            return _pick("lock", {})
        if target == "nightlight":
            return _pick("nightlight", {"state": op or val})
        if target == "screenshot":
            return _pick("screenshot", {"what": op or val or "smart"})
        if target in _PROMPT_DEVICE_CONTROLS:
            return _pick("device", {"control": target, "action": op, "target": val})
        return None

    if rname == "remind":
        kind = str(a.get("kind") or "").strip().lower()
        op = str(a.get("op") or "").strip().lower()
        text = str(a.get("text") or a.get("message") or a.get("label") or "").strip()
        dur = str(a.get("duration") or a.get("minutes") or "").strip()
        target = str(a.get("target") or a.get("query") or "").strip()
        tag = str(a.get("tag") or "").strip()
        if kind == "timer":
            return _pick("timer", {"op": op or "start", "duration": dur, "label": text or target})
        if kind == "reminder":
            return _pick("reminder", {"minutes": _parse_reminder_minutes(dur), "message": text or target})
        if kind == "watch":
            wkind = str(a.get("watch_kind") or "").strip().lower()
            if not wkind and target:
                if target.startswith(("/", "~", "./")):
                    wkind = "file"
                elif target.lstrip(":").isdigit() or target.lower().startswith("port "):
                    wkind = "port"
                    target = target.lower().replace("port ", "").lstrip(":").strip()
                else:
                    wkind = "process"
            return _pick("watch", {"op": op or "start", "kind": wkind, "target": target, "when": a.get("when"), "label": text})
        if kind in ("note", "notes"):
            note_op = op or ("add" if text else ("search" if target else "list"))
            return _pick("notes", {"op": note_op, "text": text, "query": target, "tag": tag})
        return None

    if rname == "fogg":
        raw_setting = str(a.get("setting") or "").strip().lower().replace("-", "_").replace(" ", "_")
        setting = _FOGG_SETTING_ALIASES.get(raw_setting, raw_setting)
        op = str(a.get("op") or "").strip()
        op_low = op.lower()
        val = str(a.get("value") or "").strip()
        val_low = val.lower()

        if setting == "voice":
            mapped = {}
            if op_low in ("speed", "rate") or (not op_low and val_low in ("faster", "slower", "normal")):
                mapped["speed"] = val or op
            elif op_low in ("pause", "pauses"):
                mapped["pause"] = val or op
            elif op_low in ("speaker", "voice") or val_low in _VOICE_SPEAKERS or op_low in _VOICE_SPEAKERS:
                mapped["speaker"] = val if val else op
            elif op_low == "backend" or val_low in ("auto", "onnx", "pytorch"):
                mapped["backend"] = val or op
            elif op_low in ("on", "off", "mute", "unmute", "toggle", "status", "list"):
                mapped["state"] = op_low
            elif val_low in ("on", "off", "mute", "unmute", "toggle", "status", "list"):
                mapped["state"] = val_low
            else:
                mapped["state"] = op or val or "status"
            return _pick("voice", mapped)
        if setting in ("wake_word", "stay", "barge_in", "fast_path", "media_check"):
            return _pick(setting, {"state": op or val})
        if setting == "talkback":
            if val and any(ch.isdigit() for ch in val):
                return _pick("talkback", {"state": op_low if op_low in ("on", "off", "toggle", "status") else "on", "seconds": val})
            if op and any(ch.isdigit() for ch in op):
                return _pick("talkback", {"state": "on", "seconds": op})
            return _pick("talkback", {"state": op or val or "status"})
        if setting == "followup_window":
            if op and any(ch.isdigit() for ch in op) and not val:
                return _pick("followup_window", {"op": "set", "seconds": op})
            return _pick("followup_window", {"op": op or ("set" if val else "status"), "seconds": val})
        if setting == "caption_bubble":
            return _pick("caption_bubble", {"mode": op or val or "status"})
        if setting == "tray_icon":
            return _pick("tray_icon", {"style": op or val or "status"})
        if setting == "gpu_idle_timeout":
            if op and any(ch.isdigit() for ch in op) and not val:
                return _pick("gpu_idle_timeout", {"op": "set", "duration": op})
            return _pick("gpu_idle_timeout", {"op": op or ("set" if val else "status"), "duration": val})
        if setting in ("activation_key", "dictation"):
            return _pick(setting, {"op": op or "status", "value": val})
        if setting == "model":
            mapped = {"op": op_low or ("switch" if val else "status")}
            if val:
                toks = val.split()
                if toks[0].lower() in ("router", "harness", "both"):
                    mapped["target"] = toks[0].lower()
                    toks = toks[1:]
                elif toks and toks[-1].lower() in ("router", "harness", "both"):
                    mapped["target"] = toks[-1].lower()
                    toks = toks[:-1]
                if toks:
                    if toks[0].lower() in _MODEL_PROVIDERS:
                        mapped["provider"] = toks[0].lower()
                        if len(toks) > 1:
                            mapped["model"] = " ".join(toks[1:])
                    else:
                        mapped["model"] = " ".join(toks)
            return _pick("model", mapped)
        if setting == "music_player":
            return _pick("music_player", {"op": op_low or ("set" if val else "status"), "player": val})
        if setting == "audio_enhance":
            return _pick("audio_enhance", {"target": "aec" if (op_low in ("install", "repair", "on") or val_low == "aec") else "status", "op": op_low or val_low or "status"})
        if setting == "memory":
            mop = op_low or ("search" if val else "status")
            if mop in ("search", "recall"):
                return _pick("memory", {"op": mop, "query": val})
            return _pick("memory", {"op": mop, "target": val})
        if setting == "bug_report":
            return _pick("bug_report", {"op": op_low or "open", "notes": val})
        if setting == "setup_wizard":
            return _pick("setup_wizard", {"command": op_low or val_low or "open"})
        if setting in routes:
            return _pick(setting, {k: v for k, v in a.items() if k != "setting"})
        return None

    return None


def parse_reply(text, routes):
    """The model's reply as [(route name, args)]. Tolerates code fences, a
    thinking block or a stray sentence around the JSON; unknown routes are dropped."""
    import json
    import re
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    decoder = json.JSONDecoder()
    fallback_calls = None
    for m in re.finditer(r"[{\[]", text):
        try:
            found, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(found, dict) and isinstance(found.get("steps"), list):
            items = found["steps"]
        else:
            items = found if isinstance(found, list) else [found]
        calls = []
        for item in items:
            if not isinstance(item, dict):
                continue
            expanded = _expand_grouped_call(item, routes)
            if expanded is not None:
                calls.append(expanded)
            elif item.get("route") in routes:
                rname = item["route"]
                route = routes[rname]
                rargs = _extract_route_args(item, route)
                calls.append((rname, rargs))
        if calls:
            if not _calls_missing_required_args(calls, routes):
                return calls
            if fallback_calls is None:
                fallback_calls = calls
    return fallback_calls or []


_FAST_PATH_QUESTION_HEADS = frozenset((
    "what", "why", "how", "when", "where", "who", "whom", "whose", "which",
    "is", "are", "was", "were", "can", "could", "would", "should", "will", "do", "does", "did",
))
_FAST_PATH_CONJUNCTIONS = frozenset((
    "and", "then", "but", "or", "because", "before", "after", "while", "if", "also",
))
_FAST_PATH_NUMBERS = {
    "1": "1", "one": "1",
    "2": "2", "two": "2",
    "3": "3", "three": "3",
    "4": "4", "four": "4",
    "5": "5", "five": "5",
    "6": "6", "six": "6",
    "7": "7", "seven": "7",
    "8": "8", "eight": "8",
    "9": "9", "nine": "9",
    "10": "10", "ten": "10",
}
_FAST_PATH_MEDIA = {
    "pause": "play_pause",
    "resume": "play_pause",
    "play": "play_pause",
    "play pause": "play_pause",
    "unpause": "play_pause",
    "pause music": "play_pause",
    "pause the music": "play_pause",
    "resume music": "play_pause",
    "resume the music": "play_pause",
    "next": "next",
    "next track": "next",
    "next song": "next",
    "skip": "next",
    "skip track": "next",
    "skip song": "next",
    "skip this track": "next",
    "previous": "previous",
    "previous track": "previous",
    "previous song": "previous",
    "prev": "previous",
    "prev track": "previous",
}
_FAST_PATH_VOLUME = {
    "volume up": "up",
    "louder": "up",
    "turn up": "up",
    "turn it up": "up",
    "turn volume up": "up",
    "turn the volume up": "up",
    "turn up the volume": "up",
    "raise volume": "up",
    "raise the volume": "up",
    "increase volume": "up",
    "increase the volume": "up",
    "sound up": "up",
    "turn sound up": "up",
    "turn the sound up": "up",
    "turn up the sound": "up",
    "raise sound": "up",
    "increase sound": "up",
    "volume down": "down",
    "quieter": "down",
    "softer": "down",
    "turn down": "down",
    "turn it down": "down",
    "turn volume down": "down",
    "turn the volume down": "down",
    "turn down the volume": "down",
    "lower volume": "down",
    "lower the volume": "down",
    "decrease volume": "down",
    "decrease the volume": "down",
    "sound down": "down",
    "turn sound down": "down",
    "turn the sound down": "down",
    "turn down the sound": "down",
    "lower sound": "down",
    "decrease sound": "down",
    "mute": "mute",
    "mute audio": "mute",
    "mute sound": "mute",
    "mute the sound": "mute",
    "mute volume": "mute",
    "mute the volume": "mute",
    "mute speakers": "mute",
    "mute the speakers": "mute",
    "unmute": "unmute",
    "unmute audio": "unmute",
    "unmute sound": "unmute",
    "unmute the sound": "unmute",
    "unmute volume": "unmute",
    "unmute the volume": "unmute",
    "unmute speakers": "unmute",
    "unmute the speakers": "unmute",
    "toggle mute": "toggle",
    "toggle audio mute": "toggle",
    "toggle sound mute": "toggle",
    "toggle volume mute": "toggle",
}
_FAST_PATH_VOICE = {
    "mute fogg": {"state": "off"},
    "mute fog": {"state": "off"},
    "mute yourself": {"state": "off"},
    "stop talking": {"state": "off"},
    "be quiet": {"state": "off"},
    "turn off your voice": {"state": "off"},
    "silence fogg": {"state": "off"},
    "unmute fogg": {"state": "on"},
    "unmute fog": {"state": "on"},
    "unmute yourself": {"state": "on"},
    "speak aloud": {"state": "on"},
    "turn on your voice": {"state": "on"},
    "voice status": {"state": "status"},
    "tts status": {"state": "status"},
    "list voices": {"state": "list"},
    "speak faster": {"speed": "faster"},
    "talk faster": {"speed": "faster"},
    "voice faster": {"speed": "faster"},
    "speak slower": {"speed": "slower"},
    "talk slower": {"speed": "slower"},
    "voice slower": {"speed": "slower"},
    "normal voice speed": {"speed": "normal"},
    "reset voice speed": {"speed": "normal"},
}
_FAST_PATH_CANCEL = frozenset((
    "cancel", "never mind", "nevermind", "cancel that", "forget it",
))

_FAST_PATH_WINDOW = {
    "fullscreen": "fullscreen",
    "toggle fullscreen": "fullscreen",
    "float": "float",
    "float window": "float",
    "float this window": "float",
    "toggle float": "float",
    "close window": "close",
    "close this window": "close",
}

_FAST_PATH_NIGHTLIGHT = {
    "night light": "toggle",
    "nightlight": "toggle",
    "toggle night light": "toggle",
    "toggle the night light": "toggle",
    "toggle nightlight": "toggle",
    "night light on": "on",
    "nightlight on": "on",
    "turn on night light": "on",
    "turn on the night light": "on",
    "turn night light on": "on",
    "turn the night light on": "on",
    "turn on nightlight": "on",
    "turn nightlight on": "on",
    "enable night light": "on",
    "enable nightlight": "on",
    "night light off": "off",
    "nightlight off": "off",
    "turn off night light": "off",
    "turn off the night light": "off",
    "turn night light off": "off",
    "turn the night light off": "off",
    "turn off nightlight": "off",
    "turn nightlight off": "off",
    "disable night light": "off",
    "disable nightlight": "off",
}

_FAST_PATH_LOCK = frozenset((
    "lock screen", "lock the screen", "lock my screen",
    "lock computer", "lock the computer", "lock my computer",
    "lock workstation", "lock desktop", "lock system",
))

_FAST_PATH_BARGE_IN = {
    "barge in on": "on",
    "turn on barge in": "on",
    "turn barge in on": "on",
    "enable barge in": "on",
    "barge in off": "off",
    "turn off barge in": "off",
    "turn barge in off": "off",
    "disable barge in": "off",
    "barge in auto": "auto",
    "set barge in to auto": "auto",
    "barge in toggle": "toggle",
    "toggle barge in": "toggle",
    "barge in status": "status",
    "check barge in": "status",
}

_FAST_PATH_FAST_PATH = {
    "fast path on": "on",
    "turn on fast path": "on",
    "enable fast path": "on",
    "fast path off": "off",
    "turn off fast path": "off",
    "disable fast path": "off",
    "fast path toggle": "toggle",
    "toggle fast path": "toggle",
    "fast path status": "status",
    "check fast path": "status",
}

_FAST_PATH_MEMORY_STATUS = frozenset((
    "memory status", "fogg memory status", "active memory", "list memory",
))

_FAST_PATH_WATCH_LIST = frozenset((
    "list watches", "show watches", "active watches", "watch status", "watches status",
))

_FAST_PATH_KNOWN_URLS = {
    "youtube": "https://youtube.com",
    "reddit": "https://reddit.com",
    "gmail": "https://mail.google.com",
    "hacker news": "https://news.ycombinator.com",
    "hackernews": "https://news.ycombinator.com",
    "wikipedia": "https://wikipedia.org",
    "github": "https://github.com",
}

_FAST_PATH_SCREENSHOT = {
    "screenshot": "smart",
    "take a screenshot": "smart",
    "take screenshot": "smart",
    "fullscreen screenshot": "fullscreen",
    "take a fullscreen screenshot": "fullscreen",
    "take fullscreen screenshot": "fullscreen",
    "region screenshot": "region",
    "take a region screenshot": "region",
    "take region screenshot": "region",
}

_FAST_PATH_STAY = {
    "stay with me": "on",
    "keep listening": "on",
    "thats all": "off",
}

_FAST_PATH_TALKBACK = {
    "talkback on": "on",
    "talk back on": "on",
    "turn on talkback": "on",
    "turn talkback on": "on",
    "enable talkback": "on",
    "talkback off": "off",
    "talk back off": "off",
    "turn off talkback": "off",
    "turn talkback off": "off",
    "disable talkback": "off",
}

_FAST_PATH_DICTATION = {
    "turn on clean dictation": {"op": "clean", "value": "on"},
    "turn clean dictation on": {"op": "clean", "value": "on"},
    "enable clean dictation": {"op": "clean", "value": "on"},
    "clean dictation on": {"op": "clean", "value": "on"},
    "switch to clean dictation": {"op": "clean", "value": "on"},
    "use clean dictation": {"op": "clean", "value": "on"},
    "turn off clean dictation": {"op": "clean", "value": "off"},
    "turn clean dictation off": {"op": "clean", "value": "off"},
    "disable clean dictation": {"op": "clean", "value": "off"},
    "clean dictation off": {"op": "clean", "value": "off"},
    "switch to raw dictation": {"op": "clean", "value": "off"},
    "use raw dictation": {"op": "clean", "value": "off"},
    "raw dictation": {"op": "clean", "value": "off"},
    "raw dictation on": {"op": "clean", "value": "off"},
    "toggle clean dictation": {"op": "clean", "value": "toggle"},
    "clean dictation status": {"op": "clean", "value": "status"},
    "dictation status": {"op": "status"},
}

_FAST_PATH_WAKE_WORD = {
    "wake word on": "on",
    "turn on wake word": "on",
    "turn on the wake word": "on",
    "turn wake word on": "on",
    "enable wake word": "on",
    "wake word off": "off",
    "turn off wake word": "off",
    "turn off the wake word": "off",
    "turn wake word off": "off",
    "disable wake word": "off",
}

_FAST_PATH_CLIPBOARD = {
    "copy that": {"mode": "copy", "source": "last_reply"},
    "copy last reply": {"mode": "copy", "source": "last_reply"},
    "copy the last reply": {"mode": "copy", "source": "last_reply"},
    "copy your last reply": {"mode": "copy", "source": "last_reply"},
    "copy reply": {"mode": "copy", "source": "last_reply"},
    "copy last answer": {"mode": "copy", "source": "last_reply"},
    "copy what i said": {"mode": "copy", "source": "last_heard"},
    "copy my last words": {"mode": "copy", "source": "last_heard"},
    "copy transcription": {"mode": "copy", "source": "last_heard"},
    "copy last transcription": {"mode": "copy", "source": "last_heard"},
    "copy the transcription": {"mode": "copy", "source": "last_heard"},
}

_FAST_PATH_MODEL = {
    "use haiku": {"op": "switch", "model": "haiku"},
    "use sonnet": {"op": "switch", "model": "sonnet"},
    "use opus": {"op": "switch", "model": "opus"},
    "use flash": {"op": "switch", "model": "flash"},
    "use codex": {"op": "switch", "provider": "codex"},
    "use local": {"op": "switch", "provider": "local"},
    "use local model": {"op": "switch", "provider": "local"},
    "use gemini": {"op": "switch", "provider": "gemini"},
    "use antigravity": {"op": "switch", "provider": "antigravity"},
    "use claude": {"op": "switch", "provider": "claude"},
    "use openai": {"op": "switch", "provider": "openai"},
    "use openrouter": {"op": "switch", "provider": "openrouter"},
    "use opencode": {"op": "switch", "provider": "opencode"},
    "use anthropic": {"op": "switch", "provider": "anthropic"},
    "model status": {"op": "status"},
    "list models": {"op": "list"},
}

_FAST_PATH_DEVICE = {
    "brightness up": {"control": "brightness", "action": "up"},
    "increase brightness": {"control": "brightness", "action": "up"},
    "turn brightness up": {"control": "brightness", "action": "up"},
    "turn up brightness": {"control": "brightness", "action": "up"},
    "turn up the brightness": {"control": "brightness", "action": "up"},
    "brighter": {"control": "brightness", "action": "up"},
    "brightness down": {"control": "brightness", "action": "down"},
    "decrease brightness": {"control": "brightness", "action": "down"},
    "lower brightness": {"control": "brightness", "action": "down"},
    "turn brightness down": {"control": "brightness", "action": "down"},
    "turn down brightness": {"control": "brightness", "action": "down"},
    "turn down the brightness": {"control": "brightness", "action": "down"},
    "dimmer": {"control": "brightness", "action": "down"},
    "mute mic": {"control": "mic", "action": "off"},
    "mute the mic": {"control": "mic", "action": "off"},
    "mute microphone": {"control": "mic", "action": "off"},
    "mute the microphone": {"control": "mic", "action": "off"},
    "mic off": {"control": "mic", "action": "off"},
    "microphone off": {"control": "mic", "action": "off"},
    "turn off mic": {"control": "mic", "action": "off"},
    "turn off the mic": {"control": "mic", "action": "off"},
    "turn off microphone": {"control": "mic", "action": "off"},
    "turn off the microphone": {"control": "mic", "action": "off"},
    "unmute mic": {"control": "mic", "action": "on"},
    "unmute the mic": {"control": "mic", "action": "on"},
    "unmute microphone": {"control": "mic", "action": "on"},
    "unmute the microphone": {"control": "mic", "action": "on"},
    "mic on": {"control": "mic", "action": "on"},
    "microphone on": {"control": "mic", "action": "on"},
    "turn on mic": {"control": "mic", "action": "on"},
    "turn on the mic": {"control": "mic", "action": "on"},
    "turn on microphone": {"control": "mic", "action": "on"},
    "turn on the microphone": {"control": "mic", "action": "on"},
    "toggle mic": {"control": "mic", "action": "toggle"},
    "toggle the mic": {"control": "mic", "action": "toggle"},
    "toggle microphone": {"control": "mic", "action": "toggle"},
    "toggle the microphone": {"control": "mic", "action": "toggle"},
    "toggle mic mute": {"control": "mic", "action": "toggle"},
    "do not disturb on": {"control": "dnd", "action": "on"},
    "turn on do not disturb": {"control": "dnd", "action": "on"},
    "enable do not disturb": {"control": "dnd", "action": "on"},
    "dnd on": {"control": "dnd", "action": "on"},
    "do not disturb off": {"control": "dnd", "action": "off"},
    "turn off do not disturb": {"control": "dnd", "action": "off"},
    "disable do not disturb": {"control": "dnd", "action": "off"},
    "dnd off": {"control": "dnd", "action": "off"},
    "do not disturb": {"control": "dnd", "action": "toggle"},
    "toggle do not disturb": {"control": "dnd", "action": "toggle"},
    "do not disturb toggle": {"control": "dnd", "action": "toggle"},
    "dnd": {"control": "dnd", "action": "toggle"},
    "toggle dnd": {"control": "dnd", "action": "toggle"},
    "dnd toggle": {"control": "dnd", "action": "toggle"},
    "dismiss notifications": {"control": "dnd", "action": "dismiss"},
    "dismiss all notifications": {"control": "dnd", "action": "dismiss"},
    "clear notifications": {"control": "dnd", "action": "dismiss"},
    "clear all notifications": {"control": "dnd", "action": "dismiss"},
    "bluetooth on": {"control": "bluetooth", "action": "on"},
    "turn on bluetooth": {"control": "bluetooth", "action": "on"},
    "turn bluetooth on": {"control": "bluetooth", "action": "on"},
    "enable bluetooth": {"control": "bluetooth", "action": "on"},
    "bluetooth off": {"control": "bluetooth", "action": "off"},
    "turn off bluetooth": {"control": "bluetooth", "action": "off"},
    "turn bluetooth off": {"control": "bluetooth", "action": "off"},
    "disable bluetooth": {"control": "bluetooth", "action": "off"},
    "switch audio": {"control": "audio_output", "action": "switch"},
    "switch audio output": {"control": "audio_output", "action": "switch"},
    "toggle audio output": {"control": "audio_output", "action": "switch"},
    "next audio output": {"control": "audio_output", "action": "switch"},
    "switch to headphones": {"control": "audio_output", "action": "switch", "target": "headphones"},
    "switch audio to headphones": {"control": "audio_output", "action": "switch", "target": "headphones"},
    "use headphones": {"control": "audio_output", "action": "switch", "target": "headphones"},
    "switch to speakers": {"control": "audio_output", "action": "switch", "target": "speakers"},
    "switch audio to speakers": {"control": "audio_output", "action": "switch", "target": "speakers"},
    "use speakers": {"control": "audio_output", "action": "switch", "target": "speakers"},
    "open settings": {"control": "settings", "action": "panel"},
    "open fogg settings": {"control": "settings", "action": "panel"},
    "fogg settings": {"control": "settings", "action": "panel"},
    "open chat history": {"control": "history", "action": "panel"},
    "open history": {"control": "history", "action": "panel"},
    "chat history": {"control": "history", "action": "panel"},
    "show chat history": {"control": "history", "action": "panel"},
    "open wifi panel": {"control": "network", "action": "panel"},
    "open wi fi panel": {"control": "network", "action": "panel"},
    "wifi panel": {"control": "network", "action": "panel"},
    "open network panel": {"control": "network", "action": "panel"},
    "open wifi": {"control": "network", "action": "panel"},
    "open wi fi": {"control": "network", "action": "panel"},
    "open bluetooth panel": {"control": "bluetooth", "action": "panel"},
    "bluetooth panel": {"control": "bluetooth", "action": "panel"},
    "open bluetooth": {"control": "bluetooth", "action": "panel"},
    "open audio panel": {"control": "audio_output", "action": "panel"},
    "audio panel": {"control": "audio_output", "action": "panel"},
    "open sound panel": {"control": "audio_output", "action": "panel"},
    "open audio": {"control": "audio_output", "action": "panel"},
    "open power panel": {"control": "power", "action": "panel"},
    "power panel": {"control": "power", "action": "panel"},
    "open power menu": {"control": "power", "action": "panel"},
    "open power": {"control": "power", "action": "panel"},
    "performance mode": {"control": "power", "action": "set", "target": "performance"},
    "performance profile": {"control": "power", "action": "set", "target": "performance"},
    "power profile performance": {"control": "power", "action": "set", "target": "performance"},
    "set power profile to performance": {"control": "power", "action": "set", "target": "performance"},
    "switch power profile to performance": {"control": "power", "action": "set", "target": "performance"},
    "set power mode to performance": {"control": "power", "action": "set", "target": "performance"},
    "use performance mode": {"control": "power", "action": "set", "target": "performance"},
    "balanced mode": {"control": "power", "action": "set", "target": "balanced"},
    "balanced profile": {"control": "power", "action": "set", "target": "balanced"},
    "power profile balanced": {"control": "power", "action": "set", "target": "balanced"},
    "set power profile to balanced": {"control": "power", "action": "set", "target": "balanced"},
    "switch power profile to balanced": {"control": "power", "action": "set", "target": "balanced"},
    "set power mode to balanced": {"control": "power", "action": "set", "target": "balanced"},
    "use balanced mode": {"control": "power", "action": "set", "target": "balanced"},
    "power saver": {"control": "power", "action": "set", "target": "power-saver"},
    "power saver mode": {"control": "power", "action": "set", "target": "power-saver"},
    "power saving mode": {"control": "power", "action": "set", "target": "power-saver"},
    "battery saver": {"control": "power", "action": "set", "target": "power-saver"},
    "battery saver mode": {"control": "power", "action": "set", "target": "power-saver"},
    "power profile power saver": {"control": "power", "action": "set", "target": "power-saver"},
    "set power profile to power saver": {"control": "power", "action": "set", "target": "power-saver"},
    "switch power profile to power saver": {"control": "power", "action": "set", "target": "power-saver"},
    "set power mode to power saver": {"control": "power", "action": "set", "target": "power-saver"},
    "use power saver": {"control": "power", "action": "set", "target": "power-saver"},
    "use power saver mode": {"control": "power", "action": "set", "target": "power-saver"},
    "list power profiles": {"control": "power", "action": "list"},
    "power profiles": {"control": "power", "action": "list"},
}

_FAST_PATH_TASK_LIST = frozenset((
    "list tasks", "running tasks", "list running tasks",
    "show tasks", "show running tasks", "task status", "tasks status",
))
_FAST_PATH_TASK_CANCEL_ALL = frozenset((
    "cancel all tasks", "stop all tasks", "abort all tasks",
))
_FAST_PATH_TIMER_STATUS = frozenset((
    "timer status", "check timer", "check timers", "list timers",
))
_FAST_PATH_TIMER_CANCEL = frozenset((
    "cancel timer", "stop timer", "cancel the timer", "stop the timer",
))
_FAST_PATH_TIMER_CANCEL_ALL = frozenset((
    "cancel all timers", "stop all timers",
))
_FAST_PATH_NOTES_LIST = frozenset((
    "list notes", "list my notes", "read notes", "read my notes", "show notes", "show my notes",
))
_FAST_PATH_NOTES_DELETE_LAST = frozenset((
    "delete last note", "delete the last note", "remove last note", "remove the last note",
))
_FAST_PATH_WINDOWS_LIST = frozenset((
    "list windows", "show windows", "open windows",
))

_FAST_PATH_OPEN_APP_EXCLUDE = frozenset((
    "settings", "fogg settings", "tutorial", "fogg tutorial", "orb tutorial",
    "setup", "setup wizard", "chat history", "history",
    "wifi", "wi-fi", "wi fi", "wifi panel", "network", "network panel",
    "bluetooth", "bluetooth panel", "audio", "audio panel", "sound", "sound panel",
    "power", "power panel", "power menu",
))
_FAST_PATH_OPEN_APP_BAD_PREFIXES = ("a ", "an ", "this ", "that ", "my ", "the ", "task ")

_FAST_PATH_SPOKEN_DUR_NUMS = (
    ("forty five", "45"), ("thirty", "30"), ("twenty", "20"), ("fifteen", "15"),
    ("twelve", "12"), ("ten", "10"), ("nine", "9"), ("eight", "8"), ("seven", "7"),
    ("six", "6"), ("five", "5"), ("four", "4"), ("three", "3"), ("two", "2"),
    ("sixty", "60"),
)
_FAST_PATH_DUR_UNIT = r"(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)"
_FAST_PATH_DUR_PATTERN = (
    rf"^(?:half\s+(?:a\s+minute|minute|an\s+hour|hour)|"
    rf"(?:(?:an?|one|\d+(?:\.\d+)?)\s*{_FAST_PATH_DUR_UNIT}"
    rf"(?:\s+(?:an?|one|\d+(?:\.\d+)?)\s*{_FAST_PATH_DUR_UNIT})?))$"
)


def _fp_task_num(tok):
    if tok in _FAST_PATH_NUMBERS:
        return _FAST_PATH_NUMBERS[tok]
    if tok.isdigit() and 1 <= int(tok) <= 99:
        return str(int(tok))
    return ""


def _fp_validate_timer_duration(raw_dur):
    import re
    s = str(raw_dur or "").strip()
    if not s:
        return ""
    norm_s = s
    for word, dig in _FAST_PATH_SPOKEN_DUR_NUMS:
        norm_s = re.sub(rf"\b{word}\b", dig, norm_s, flags=re.I)
    if not re.fullmatch(_FAST_PATH_DUR_PATTERN, norm_s, flags=re.I):
        return ""
    if "parse_duration_s" in globals() and callable(parse_duration_s):
        try:
            parse_duration_s(norm_s)
        except Exception:
            return ""
    return norm_s


def _fp_match_desktop_app(apps, wanted, *, allow_prefix=True):
    w = str(wanted or "").strip().lower()
    if not w or not apps:
        return None
    exact = []
    seen_exact = set()
    for a in apps:
        nm = str(a.get("name") or "")
        nml = nm.lower()
        if nml == w and nml not in seen_exact:
            exact.append(a)
            seen_exact.add(nml)
    if len(exact) == 1:
        return exact[0]
    if len(w) >= 3:
        stem_hits = []
        seen_stem = set()
        for a in apps:
            aid = str(a.get("id") or "")
            stem = aid[:-8].lower() if aid.lower().endswith(".desktop") else aid.lower()
            nml = str(a.get("name") or "").lower()
            if stem == w and nml not in seen_stem:
                stem_hits.append(a)
                seen_stem.add(nml)
        if len(stem_hits) == 1:
            return stem_hits[0]
    if allow_prefix and len(w) >= 3:
        word_pref_hits = []
        seen_wp = set()
        for a in apps:
            nml = str(a.get("name") or "").lower()
            if nml.startswith(w + " ") and nml not in seen_wp:
                word_pref_hits.append(a)
                seen_wp.add(nml)
        if len(word_pref_hits) == 1:
            return word_pref_hits[0]
        if len(word_pref_hits) > 1:
            return None
        pref_hits = []
        seen_pref = set()
        for a in apps:
            nml = str(a.get("name") or "").lower()
            if nml.startswith(w) and nml not in seen_pref:
                pref_hits.append(a)
                seen_pref.add(nml)
        if len(pref_hits) == 1:
            return pref_hits[0]
    return None


def _fp_match_live_window(clients, wanted):
    import re
    q_low = str(wanted or "").strip().lower()
    q_comp = re.sub(r"[^a-z0-9]+", "", q_low)
    if len(q_comp) < 2 or not clients:
        return False
    for c in clients:
        if not isinstance(c, dict):
            continue
        cls = str(c.get("class") or "").strip().lower()
        icls = str(c.get("initialClass") or "").strip().lower()
        cls_tail = cls.rsplit(".", 1)[-1] if cls else ""
        icls_tail = icls.rsplit(".", 1)[-1] if icls else ""
        tokens = (cls, icls, cls_tail, icls_tail)
        if any(t and (q_low == t or q_comp == re.sub(r"[^a-z0-9]+", "", t)) for t in tokens):
            return True
    return False


# ----------------------------------------------------------- user folders --

_USER_FOLDERS_CACHE = {"key": None, "top_dirs": (), "folders": None}
_USER_FOLDERS_SKIP_SUBDIRS = frozenset((
    "node_modules", "__pycache__", "venv", "target", "dist", "build", "site-packages",
))
_USER_FOLDERS_CURRENT_TERMS = frozenset((
    "current", "here", "cwd", "this",
    "this folder", "current folder", "this directory", "current directory",
))


def _open_folder_route_spec():
    return {
        "name": "open_folder",
        "description": "Open a folder in the file manager (user XDG/home/bookmarked folder, path, or 'current').",
        "args": {"path": "folder or path"},
        "action": "open_folder",
        "label": "Opening {name}",
        "silent": True,
    }


def _local_query_route_spec():
    return {
        "name": "local_query",
        "description": "Offline time/date/tz, battery, math/units, system status, now playing, define, or wiki.",
        "action": "local_query",
        "args": {
            "kind": {
                "map": {
                    "time": "time",
                    "date": "date",
                    "tz": "tz",
                    "battery": "battery",
                    "math": "math",
                    "unit": "unit",
                    "system_status": "system_status",
                    "now_playing": "now_playing",
                    "define": "define",
                    "wiki": "wiki",
                    "alias_error": "alias_error",
                }
            },
            "target": {"optional": True},
            "expr": {"optional": True},
        },
    }


def _undo_route_spec():
    return {
        "name": "undo",
        "description": "Undo the most recent reversible fast-path command within 30 seconds.",
        "action": "undo",
        "args": {
            "scope": {
                "map": {"last": "last"},
                "optional": True,
            },
        },
    }


def _system_action_route_spec():
    return {
        "name": "system_action",
        "description": "Omarchy system actions (sleep, service restart, OCR/QR/recording, clipboard/emoji menus, dock, display text size).",
        "action": "system_action",
        "args": {
            "kind": {
                "map": {
                    "sleep": "sleep",
                    "restart": "restart",
                    "capture": "capture",
                    "menu": "menu",
                    "dock": "dock",
                    "text_size": "text_size",
                }
            },
            "target": {"optional": True},
            "op": {"optional": True},
            "value": {"optional": True},
        },
    }


def _folder_norm(text):
    """Normalize a folder name or spoken phrase for matching (Unicode-safe)."""
    import re
    s = str(text or "").strip().lower()
    if not s:
        return ""
    s = re.sub(r"[-_/\\]+", " ", s)
    s = re.sub(r"[^\w\s]", "", s, flags=re.UNICODE)
    return " ".join(s.split())


def _folder_xdg_role_aliases(key):
    """Derive spoken aliases algorithmically from an XDG_<KEY>_DIR variable name."""
    role = str(key or "").strip().lower().replace("_", " ")
    if not role:
        return ()
    out = [role]
    if role == "publicshare":
        out.append("public")
    elif role.endswith("s") and len(role) > 3:
        out.append(role[:-1])
    elif role not in ("music", "desktop"):
        out.append(role + "s")
    return tuple(dict.fromkeys(_folder_norm(x) for x in out if _folder_norm(x)))


def _parse_xdg_user_dirs(user_dirs_file, home, home_real):
    """Parse XDG user-dirs.dirs without shell execution. Skips disabled ($HOME) entries."""
    import re
    out = []
    try:
        with open(user_dirs_file, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return out
    pat = re.compile(r'^\s*XDG_([A-Z0-9_]+)_DIR\s*=\s*(?:"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|([^\s#]+))\s*$')
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = pat.match(s)
        if not m:
            continue
        key = m.group(1)
        if m.group(2) is not None:
            raw_val = re.sub(r'\\(["\\$`])', r"\1", m.group(2))
        else:
            raw_val = m.group(3) if m.group(3) is not None else (m.group(4) or "")
        raw_val = raw_val.strip()
        if not raw_val:
            continue
        if raw_val in ("$HOME", "$HOME/", "${HOME}", "${HOME}/"):
            continue
        if raw_val.startswith("$HOME/"):
            p = os.path.join(home, raw_val[len("$HOME/"):])
        elif raw_val.startswith("${HOME}/"):
            p = os.path.join(home, raw_val[len("${HOME}/"):])
        elif raw_val.startswith("~/"):
            p = os.path.join(home, raw_val[2:])
        else:
            p = raw_val
        p = os.path.normpath(os.path.abspath(p))
        if not os.path.isdir(p):
            continue
        if os.path.realpath(p) == home_real:
            continue
        base = os.path.basename(p)
        aliases = list(_folder_xdg_role_aliases(key))
        nb = _folder_norm(base)
        if nb and nb not in aliases:
            aliases.insert(0, nb)
        out.append((p, base or p, tuple(aliases)))
    return out


def _parse_gtk_bookmarks(bookmarks_file):
    """Parse GTK/Folio bookmarks (`file:///path [optional label]`)."""
    import urllib.parse
    out = []
    try:
        with open(bookmarks_file, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return out
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        uri = parts[0]
        label = parts[1].strip() if len(parts) > 1 else ""
        if not uri.startswith("file://"):
            continue
        parsed = urllib.parse.urlparse(uri)
        p = urllib.parse.unquote(parsed.path or "")
        if not p:
            continue
        p = os.path.normpath(os.path.abspath(p))
        if not os.path.isdir(p):
            continue
        base = os.path.basename(p) or p
        name = label or base
        aliases = []
        for cand in (label, base):
            nc = _folder_norm(cand)
            if nc and nc not in aliases:
                aliases.append(nc)
        out.append((p, name, tuple(aliases)))
    return out


def _stat_sig(p):
    try:
        st = os.stat(p)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def user_folders():
    """Dynamically discover the user's folders (XDG user-dirs, GTK/Folio bookmarks,
    visible ~/ dirs, and bounded 1-level subdirs), stat-cached like `desktop_apps()`."""
    home = os.path.normpath(os.path.abspath(os.path.expanduser("~")))
    home_real = os.path.realpath(home)
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    user_dirs_file = os.path.join(xdg_cfg, "user-dirs.dirs")
    bookmarks_file = os.path.join(xdg_cfg, "gtk-3.0", "bookmarks")

    base_sig = (home, _stat_sig(home), _stat_sig(user_dirs_file), _stat_sig(bookmarks_file))
    cached = _USER_FOLDERS_CACHE
    if cached["key"] is not None and cached["folders"] is not None and cached["key"][0] == base_sig:
        top_sig = tuple((d, _stat_sig(d)) for d in cached["top_dirs"])
        if cached["key"][1] == top_sig:
            return list(cached["folders"])

    by_real = {}

    def _add(p, name, aliases, *, depth, source):
        norm_p = os.path.normpath(os.path.abspath(p))
        rp = os.path.realpath(norm_p)
        try:
            rel = os.path.relpath(norm_p, home)
        except ValueError:
            rel = ""
        if rel == "." or rel.startswith(".."):
            rel = ""
        clean_aliases = []
        for a in aliases:
            na = _folder_norm(a)
            if na and na not in clean_aliases:
                clean_aliases.append(na)
        existing = by_real.get(rp)
        if existing is None:
            by_real[rp] = {
                "name": name or os.path.basename(norm_p) or norm_p,
                "path": norm_p,
                "rel": rel,
                "depth": depth,
                "aliases": list(clean_aliases),
                "source": source,
            }
        else:
            if depth < existing["depth"]:
                existing["depth"] = depth
                existing["source"] = source
                if name:
                    existing["name"] = name
            elif source == "bookmark" and name and existing["source"] != "home":
                existing["name"] = name
            for a in clean_aliases:
                if a not in existing["aliases"]:
                    existing["aliases"].append(a)

    # 1. Home directory itself.
    if os.path.isdir(home):
        _add(home, "Home", ("home",), depth=0, source="home")

    # 2. XDG user-dirs.dirs (locale-aware names + semantic role aliases).
    for p, base, aliases in _parse_xdg_user_dirs(user_dirs_file, home, home_real):
        _add(p, base, aliases, depth=0, source="xdg")

    # 3. GTK / Folio bookmarks (arbitrary paths & custom labels).
    for p, name, aliases in _parse_gtk_bookmarks(bookmarks_file):
        _add(p, name, aliases, depth=0, source="bookmark")

    # 4. Live visible top-level directories in $HOME + bounded 1-level subdirs.
    top_dirs = []
    top_entries = []
    try:
        with os.scandir(home) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_dir(follow_symlinks=True):
                        top_entries.append((e.name, os.path.normpath(e.path)))
                except OSError:
                    continue
    except OSError:
        pass
    top_entries.sort(key=lambda x: x[0].lower())
    for tname, tpath in top_entries:
        top_dirs.append(tpath)
        _add(tpath, tname, (tname,), depth=1, source="home_dir")
        try:
            with os.scandir(tpath) as sit:
                seen_n = 0
                for se in sit:
                    seen_n += 1
                    if seen_n > 200:
                        break
                    if se.name.startswith(".") or se.name in _USER_FOLDERS_SKIP_SUBDIRS:
                        continue
                    try:
                        if se.is_dir(follow_symlinks=True):
                            spath = os.path.normpath(se.path)
                            _add(
                                spath,
                                se.name,
                                (se.name, f"{tname}/{se.name}", f"{tname} {se.name}"),
                                depth=2,
                                source="subdir",
                            )
                    except OSError:
                        continue
        except OSError:
            continue

    folders = []
    for entry in by_real.values():
        entry["aliases"] = tuple(entry["aliases"])
        folders.append(entry)
    folders.sort(key=lambda f: (f["depth"], f["name"].lower(), f["path"]))

    top_tuple = tuple(top_dirs)
    top_sig = tuple((d, _stat_sig(d)) for d in top_tuple)
    _USER_FOLDERS_CACHE["key"] = (base_sig, top_sig)
    _USER_FOLDERS_CACHE["top_dirs"] = top_tuple
    _USER_FOLDERS_CACHE["folders"] = tuple(folders)
    return folders


def _user_folders_prompt_line(folders=None, *, max_items=20, max_chars=180):
    """Compact one-line summary of the user's top-level/XDG/bookmarked folders for router context."""
    try:
        items = user_folders() if folders is None else folders
    except Exception:
        return ""
    names, seen = [], set()
    for f in items:
        if not isinstance(f, dict) or f.get("depth", 9) > 1 or f.get("source") == "home":
            continue
        nm = str(f.get("name") or "").strip()
        low = nm.lower()
        if not nm or low in seen:
            continue
        seen.add(low)
        names.append(nm)
        if len(names) >= max_items:
            break
    if not names:
        return ""
    prefix = "User folders: "
    chosen, used = [], len(prefix)
    for nm in names:
        extra = (2 if chosen else 0) + len(nm)
        if used + extra > max_chars:
            break
        chosen.append(nm)
        used += extra
    return (prefix + ", ".join(chosen) + "\n") if chosen else ""


def _resolve_existing_folder_path(raw_query, home):
    """Resolve an explicit directory path (absolute, `~/...`, or case-insensitive `~/a/b`)."""
    q = str(raw_query or "").strip().strip("\"'")
    if not q or "://" in q or q.lower().startswith("www."):
        return ""
    if q == "~":
        return home if os.path.isdir(home) else ""
    if q.startswith("~/"):
        cand = os.path.normpath(os.path.join(home, q[2:]))
        if os.path.isdir(cand):
            return cand
        rel_parts = [seg for seg in q[2:].split("/") if seg]
    elif q.startswith("/"):
        cand = os.path.normpath(q)
        return cand if os.path.isdir(cand) else ""
    elif "/" in q and not q.startswith((".", "..")):
        cand = os.path.normpath(os.path.join(home, q))
        if os.path.isdir(cand):
            return cand
        rel_parts = [seg for seg in q.split("/") if seg]
    else:
        return ""
    if not rel_parts or len(rel_parts) > 4 or any(seg in (".", "..") for seg in rel_parts):
        return ""
    cur = home
    for seg in rel_parts:
        seg_low = seg.lower()
        seg_norm = _folder_norm(seg)
        hit = None
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if not e.is_dir(follow_symlinks=True):
                            continue
                    except OSError:
                        continue
                    if e.name.lower() == seg_low or (seg_norm and _folder_norm(e.name) == seg_norm):
                        if hit is not None:
                            return ""  # ambiguous
                        hit = e.path
        except OSError:
            return ""
        if hit is None:
            return ""
        cur = hit
    return os.path.normpath(cur) if os.path.isdir(cur) else ""


def _current_folder_path(window=None):
    """Return the active terminal/file-manager CWD when available, else `$HOME`."""
    import re
    import shutil
    import subprocess
    home = os.path.normpath(os.path.abspath(os.path.expanduser("~")))
    cwd_bin = shutil.which("omarchy-cmd-terminal-cwd")
    if cwd_bin:
        try:
            r = subprocess.run([cwd_bin], capture_output=True, text=True, timeout=1.0)
            out = (r.stdout or "").strip()
            if r.returncode == 0 and out and os.path.isdir(out):
                return os.path.normpath(out)
        except (OSError, subprocess.SubprocessError):
            pass
    title = str((window or {}).get("title") or "").strip() if isinstance(window, dict) else ""
    if title:
        for m in re.finditer(r"(?:~(?:/[^\s|:;\"']*)?|/(?:[^\s|:;\"']+/)*[^\s|:;\"']+)", title):
            cand = os.path.normpath(os.path.expanduser(m.group(0)))
            if os.path.isdir(cand):
                return cand
    return home


def find_folder(folders, wanted, *, strict=False, allow_depth2=True, allow_home_bare=True, window=None):
    """Resolve a spoken folder name or path against discovered `user_folders()`.

    When `strict=True` (used by `match_local_fast_path`), requires exact unambiguous matches
    and returns `None` on ambiguity instead of raising `Problem`.
    """
    import difflib
    import re
    raw = str(wanted or "").strip().strip("\"'")
    if not raw:
        return None
    home = os.path.normpath(os.path.abspath(os.path.expanduser("~")))
    raw_low = " ".join(raw.lower().split())

    if raw_low in _USER_FOLDERS_CURRENT_TERMS:
        if strict and raw_low in ("here", "this"):
            return None
        cur = _current_folder_path(window=window)
        name = "Home" if os.path.realpath(cur) == os.path.realpath(home) else (os.path.basename(cur) or cur)
        return {"name": name, "path": cur, "rel": "", "depth": 0, "aliases": (), "source": "current"}

    explicit = _resolve_existing_folder_path(raw, home)
    if explicit:
        name = "Home" if os.path.realpath(explicit) == os.path.realpath(home) else (os.path.basename(explicit) or explicit)
        return {"name": name, "path": explicit, "rel": "", "depth": 0, "aliases": (), "source": "path"}

    for f in folders or ():
        if f.get("path") == raw:
            return f

    candidates = [raw]
    if not strict:
        stripped = re.sub(r"\s+(?:folder|directory|dir)$", "", raw, flags=re.I).strip()
        stripped = re.sub(r"^(?:folder|directory|dir)\s+", "", stripped, flags=re.I).strip()
        no_det = re.sub(r"^(?:the|my)\s+", "", stripped, flags=re.I).strip()
        candidates = [c for c in dict.fromkeys((no_det, stripped)) if c]

    def _hits(match_set, *, min_depth, max_depth):
        out = []
        seen = set()
        for f in folders or ():
            d = f.get("depth", 9)
            if d < min_depth or d > max_depth:
                continue
            p = f.get("path") or ""
            if p in seen:
                continue
            if any(a in match_set for a in (f.get("aliases") or ())):
                seen.add(p)
                out.append(f)
        return out

    for clean in candidates:
        q = _folder_norm(clean)
        if not q:
            continue
        if q == "home" and not allow_home_bare:
            continue

        # 1. Exact alias match: depth <= 1 first, then depth == 2.
        for lo, hi in ((0, 1), (2, 2)):
            if lo == 2 and not allow_depth2:
                continue
            hits = _hits({q}, min_depth=lo, max_depth=hi)
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                if strict:
                    return None
                choices = ", ".join((h.get("rel") or h.get("path") or h.get("name")) for h in hits[:3])
                raise Problem(f"Multiple folders match {clean}: {choices}.")

        # 2. Simple singular/plural exact alias match (e.g. "video" <-> "videos", "screenshot" <-> "screenshots").
        alt = set()
        if len(q) >= 3:
            if q.endswith("s"):
                alt.add(q[:-1])
            else:
                alt.add(q + "s")
        if alt:
            for lo, hi in ((0, 1), (2, 2)):
                if lo == 2 and not allow_depth2:
                    continue
                hits = _hits(alt, min_depth=lo, max_depth=hi)
                if len(hits) == 1:
                    return hits[0]
                if len(hits) > 1 and not strict:
                    choices = ", ".join((h.get("rel") or h.get("path") or h.get("name")) for h in hits[:3])
                    raise Problem(f"Multiple folders match {clean}: {choices}.")

    if strict:
        return None

    # 3. Unambiguous word-prefix or close fuzzy match (LLM-routed `open_folder` only).
    q = _folder_norm(candidates[0]) if candidates else ""
    if not q:
        return None
    max_d = 2 if allow_depth2 else 1
    for lo, hi in ((0, 1), (2, max_d)):
        if lo > hi:
            continue
        pref_hits = [
            f for f in (folders or ())
            if lo <= f.get("depth", 9) <= hi
            and any(a.startswith(q + " ") for a in (f.get("aliases") or ()))
        ]
        if len(pref_hits) == 1:
            return pref_hits[0]
        alias_map = {}
        for f in (folders or ()):
            if lo <= f.get("depth", 9) <= hi:
                for a in (f.get("aliases") or ()):
                    alias_map.setdefault(a, []).append(f)
        close = difflib.get_close_matches(q, list(alias_map), n=1, cutoff=0.75)
        if close and len(alias_map[close[0]]) == 1:
            return alias_map[close[0]][0]
    return None


def _default_folder_desktop_id():
    """Return the default `inode/directory` `.desktop` ID from XDG `mimeapps.list` if installed."""
    home = os.path.expanduser("~")
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local/share")
    data_dirs = [xdg_data] + (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    candidates = [
        os.path.join(xdg_cfg, "mimeapps.list"),
        "/etc/xdg/mimeapps.list",
    ] + [os.path.join(d, "applications", "mimeapps.list") for d in data_dirs if d]

    known_ids = None
    for path_cfg in candidates:
        try:
            with open(path_cfg, encoding="utf-8", errors="replace") as fh:
                section = ""
                for line in fh:
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    if s.startswith("["):
                        section = s
                        continue
                    if section != "[Default Applications]" or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    if k.strip() != "inode/directory":
                        continue
                    for entry in v.split(";"):
                        did = entry.strip()
                        if not did or not did.endswith(".desktop"):
                            continue
                        if known_ids is None:
                            known_ids = {str(a.get("id") or "") for a in desktop_apps()}
                        if did in known_ids or any(
                            os.path.isfile(os.path.join(d, "applications", did)) for d in data_dirs if d
                        ):
                            return did
        except OSError:
            continue
    return ""


def open_folder_command(folder_path):
    """Build the command to open `folder_path` in the system's default file manager."""
    import shutil
    target = os.path.normpath(os.path.abspath(os.path.expanduser(str(folder_path))))
    uwsm = shutil.which("uwsm-app")
    if uwsm:
        desktop_id = _default_folder_desktop_id()
        if desktop_id:
            return ["uwsm-app", "--", desktop_id, target]
        if shutil.which("folio"):
            return ["uwsm-app", "--", "folio", target]
        if shutil.which("xdg-open"):
            return ["uwsm-app", "--", "xdg-open", target]
    if shutil.which("xdg-open"):
        return ["xdg-open", target]
    if shutil.which("gio"):
        return ["gio", "open", target]
    if shutil.which("folio"):
        return ["folio", target]
    raise Problem("No file manager or xdg-open found.")


def _fp_match_folder_explicit(raw_trim):
    """Match explicit folder commands (`open the videos folder`, `open ~/Videos`, `open current folder`)."""
    import re
    low = raw_trim.lower()
    if not (low.startswith("open ") or low.startswith("show ") or low.startswith("go to ")):
        return None
    if not callable(globals().get("user_folders")) or not callable(globals().get("find_folder")):
        return None
    m_path = re.fullmatch(r"open\s+((?:~(?:/[^\s]*)?|/[^\s]+))", raw_trim, flags=re.I)
    if m_path:
        hit = find_folder(user_folders(), m_path.group(1).strip(), strict=True, allow_depth2=True, allow_home_bare=True)
        return hit["path"] if hit else None

    det, cand = "", ""
    m_tail = re.fullmatch(
        r"(?:open|show(?:\s+me)?|go\s+to)\s+(?:(the|my)\s+)?(.+?)\s+(?:folder|directory|dir)",
        raw_trim,
        flags=re.I,
    )
    if m_tail:
        det = (m_tail.group(1) or "").strip()
        cand = m_tail.group(2).strip()
    else:
        m_head = re.fullmatch(
            r"(?:open|show(?:\s+me)?|go\s+to)\s+(?:the\s+)?(?:folder|directory)\s+(.+)",
            raw_trim,
            flags=re.I,
        )
        if m_head:
            cand = m_head.group(1).strip()
    if not cand:
        return None
    cand_low = " ".join(cand.lower().split())
    if cand_low in ("current", "this"):
        return "current"
    if cand_low.startswith(("a ", "an ", "that ")) or "://" in cand_low or "www." in cand_low:
        return None
    folders = user_folders()
    tries = [cand]
    if det.lower() == "my":
        tries.append(f"{det} {cand}")
    for q in tries:
        hit = find_folder(folders, q, strict=True, allow_depth2=True, allow_home_bare=True)
        if hit:
            return hit["path"]
    return None


def _fp_match_folder_bare(raw_trim):
    """Match bare `open [the|my] <top-level/XDG/bookmarked folder>` after desktop apps fail to match."""
    import re
    if not raw_trim.lower().startswith("open "):
        return None
    if not callable(globals().get("user_folders")) or not callable(globals().get("find_folder")):
        return None
    m_bare = re.fullmatch(r"open\s+(?:(the|my)\s+)?(.+)", raw_trim, flags=re.I)
    if not m_bare:
        return None
    det = (m_bare.group(1) or "").strip()
    cand = m_bare.group(2).strip()
    cand_low = cand.lower()
    if (
        not cand
        or cand_low in _FAST_PATH_OPEN_APP_EXCLUDE
        or cand_low.startswith(("a ", "an ", "this ", "that ", "task "))
        or "://" in cand_low
        or "www." in cand_low
        or " in " in cand_low
    ):
        return None
    folders = user_folders()
    tries = [cand]
    if det.lower() == "my":
        tries.append(f"{det} {cand}")
    for q in tries:
        hit = find_folder(folders, q, strict=True, allow_depth2=False, allow_home_bare=False)
        if hit:
            return hit["path"]
    return None


_FAST_PATH_DESKTOP_TRIGGERS = frozenset((
    "theme", "themes", "wallpaper", "waybar", "bar", "font",
    "animations", "awake", "idle", "sleep", "screensaver", "touchpad",
))
_FAST_PATH_OVERLAY_TRIGGERS = frozenset((
    "dictation", "dictate", "dictating", "overlay", "orb", "spark",
    "style", "styles", "design", "designs", "cradle", "ribbon",
))


def _fp_match_desktop(raw_trim, phrase):
    """Match unambiguous native Omarchy desktop commands (themes, wallpapers, fonts, bar, toggles).

    Strictly anchored so bare CSS/coding terms (`toggle bar`, `set font to monospace`,
    `change theme to dark in vscode`) never false-positive.
    """
    import re
    if not (set(phrase.split()) & _FAST_PATH_DESKTOP_TRIGGERS):
        return None

    # 1. Themes (dynamically validated against installed Omarchy themes).
    m_theme = re.fullmatch(
        r"(?:switch|change|set)\s+(?:(?:the\s+)?(?:omarchy|desktop|system)\s+)?theme\s+to\s+(.+)",
        phrase,
    )
    if m_theme and not re.search(r"\b(?:in|for|on|of)\b", m_theme.group(1)):
        cand = m_theme.group(1).strip()
        if callable(globals().get("omarchy_themes")) and callable(globals().get("find_omarchy_theme")):
            hit = find_omarchy_theme(omarchy_themes(), cand, strict=True)
            if hit:
                return {"target": "theme", "op": "set", "value": hit["slug"]}
    m_tn = re.fullmatch(r"(next|random)\s+(?:(?:omarchy|desktop|system)\s+)?theme", phrase)
    if m_tn:
        return {"target": "theme", "op": m_tn.group(1)}
    if re.fullmatch(r"(?:previous|undo|revert)\s+(?:(?:the\s+)?(?:omarchy|desktop|system)\s+)?theme", phrase):
        return {"target": "theme", "op": "undo"}
    if phrase in ("list themes", "list omarchy themes", "show themes"):
        return {"target": "theme", "op": "list"}

    # 2. Wallpapers.
    if re.fullmatch(r"(?:change|next|random|cycle)\s+(?:(?:the\s+)?(?:omarchy|desktop|system)\s+)?wallpaper", phrase):
        return {"target": "wallpaper", "op": "next"}

    # 3. Top bar (anchored to waybar / top bar / status bar / omarchy bar — never bare `toggle bar`).
    m_bar_vis = re.fullmatch(
        r"(hide|show|toggle)\s+(?:the\s+)?(?:waybar|top\s+bar|status\s+bar|omarchy\s+bar)",
        phrase,
    )
    if m_bar_vis:
        return {"target": "bar", "op": m_bar_vis.group(1)}
    m_bar_pos = re.fullmatch(
        r"(?:move|put)\s+(?:the\s+)?(?:waybar|top\s+bar|status\s+bar|omarchy\s+bar)\s+(?:to\s+)?(?:the\s+)?(top|bottom|left|right)",
        phrase,
    )
    if m_bar_pos:
        return {"target": "bar", "op": "position", "value": m_bar_pos.group(1)}
    m_bar_bg = re.fullmatch(
        r"(?:set|make)\s+(?:the\s+)?(?:waybar|top\s+bar|status\s+bar|omarchy\s+bar)\s+(?:background\s+)?(opaque|glassy|transparent|none)",
        phrase,
    )
    if m_bar_bg:
        val = "glassy" if m_bar_bg.group(1) == "transparent" else m_bar_bg.group(1)
        return {"target": "bar", "op": "background", "value": val}

    # 4. System monospace font (anchored to desktop/system/omarchy + dynamically validated).
    m_font = re.fullmatch(
        r"(?:set|change)\s+(?:the\s+)?(?:desktop|system|omarchy)\s+font\s+to\s+(.+)",
        phrase,
    )
    if m_font and not re.search(r"\b(?:in|for|of)\b", m_font.group(1)):
        cand = m_font.group(1).strip()
        if callable(globals().get("omarchy_fonts")) and callable(globals().get("find_omarchy_font")):
            hit = find_omarchy_font(omarchy_fonts(), cand, strict=True)
            if hit:
                return {"target": "font", "op": "set", "value": hit}

    # 5. Desktop toggles (animations, stay-awake/idle, screensaver, touchpad).
    m_anim = re.fullmatch(
        r"(toggle|enable|disable|turn\s+on|turn\s+off)\s+(?:the\s+)?(?:(?:desktop|hyprland|window)\s+)?animations",
        phrase,
    )
    if m_anim:
        verb = m_anim.group(1)
        op = "on" if verb in ("enable", "turn on") else ("off" if verb in ("disable", "turn off") else "toggle")
        return {"target": "animations", "op": op}

    if phrase in ("stay awake", "stay awake on", "turn on stay awake", "enable stay awake",
                  "keep awake", "prevent sleep", "disable idle", "turn off idle"):
        return {"target": "idle", "op": "on"}
    if phrase in ("allow idle", "enable idle", "turn on idle", "stay awake off",
                  "turn off stay awake", "disable stay awake"):
        return {"target": "idle", "op": "off"}
    if phrase in ("toggle idle", "toggle stay awake"):
        return {"target": "idle", "op": "toggle"}

    if phrase in ("toggle screensaver", "toggle the screensaver"):
        return {"target": "screensaver", "op": "toggle"}

    m_tp = re.fullmatch(r"(toggle|enable|disable|turn\s+on|turn\s+off)\s+(?:the\s+)?touchpad", phrase)
    if m_tp:
        verb = m_tp.group(1)
        op = "on" if verb in ("enable", "turn on") else ("off" if verb in ("disable", "turn off") else "toggle")
        return {"target": "touchpad", "op": op}

    return None


_FAST_PATH_OVERLAY_STYLE_NAMES = {
    "nestled cradle": "cradle",
    "nestle cradle": "cradle",
    "cradle": "cradle",
    "fog ribbon": "fog",
    "fogg ribbon": "fog",
    "mist ribbon": "fog",
    "fog": "fog",
    "fogg": "fog",
    "mist": "fog",
    "silk ribbon": "silk",
    "silk": "silk",
    "ribbon": "silk",
    "original orb": "orb",
    "classic orb": "orb",
    "original": "orb",
    "orb": "orb",
}

_FAST_PATH_OVERLAY_STYLE_EXACT = {
    "nestled cradle": "cradle",
    "nestle cradle": "cradle",
    "fog ribbon": "fog",
    "fogg ribbon": "fog",
    "mist ribbon": "fog",
    "silk ribbon": "silk",
    "original orb": "orb",
    "classic orb": "orb",
}


def _fp_match_overlay_style(phrase):
    """Match unambiguous zero-LLM voice commands for Fogg overlay design switching."""
    import re
    if not (set(phrase.split()) & _FAST_PATH_OVERLAY_TRIGGERS):
        return None

    # Dictation-only design (`dictation style silk`, `set dictation design to silk ribbon`,
    # `use silk for dictation`, `dictation style same as overlay`).
    m_dict = re.fullmatch(
        r"(?:(?:switch|change|set|use|make)\s+)?(?:the\s+)?(?:dictation|dictate|dictating)\s+(?:overlay\s+)?(?:style|design|look)\s+(?:to\s+|as\s+)?(.+?)(?:\s+(?:style|design))?",
        phrase,
    ) or re.fullmatch(
        r"(?:use|switch\s+to|change\s+to|set)\s+(?:the\s+)?(.+?)(?:\s+(?:style|design))?\s+(?:for|while|when)\s+(?:dictation|dictating)",
        phrase,
    )
    if m_dict:
        cand = m_dict.group(1).strip()
        if cand in _FAST_PATH_OVERLAY_STYLE_NAMES:
            return {"op": "set", "style": _FAST_PATH_OVERLAY_STYLE_NAMES[cand], "target": "dictation"}
        if cand in ("same", "same as overlay", "same as the overlay", "same as fogg", "default", "follow overlay"):
            return {"op": "set", "style": "same", "target": "dictation"}
    if phrase in ("dictation style", "dictation design", "dictation styles", "dictation designs"):
        return {"op": "list", "target": "dictation"}

    # Explicit style/design cycling or listing (`next overlay style`, `change orb design`, `list overlay styles`).
    if re.fullmatch(r"(?:next|cycle|switch|change)\s+(?:the\s+)?(?:fogg\s+)?(?:overlay|orb|spark)\s+(?:style|design)", phrase):
        return {"op": "next"}
    if re.fullmatch(r"(?:previous|prev|last)\s+(?:the\s+)?(?:fogg\s+)?(?:overlay|orb|spark)\s+(?:style|design)", phrase):
        return {"op": "prev"}
    if re.fullmatch(r"(?:list|show)\s+(?:the\s+)?(?:fogg\s+)?(?:overlay|orb|spark)\s+(?:styles|designs)", phrase):
        return {"op": "list"}
    if phrase in ("overlay styles", "overlay designs", "overlay style", "orb styles", "orb designs"):
        return {"op": "list"}

    # Explicit set with qualifier (`switch overlay to silk`, `set orb design to cradle`, `change design to silk ribbon`).
    m_set = re.fullmatch(
        r"(?:switch|change|set|use)\s+(?:the\s+)?(?:(?:fogg|overlay|orb|spark)\s+)?(?:(?:overlay|orb|spark)\s+)?(?:style|design|overlay)\s+(?:to\s+)?(.+?)(?:\s+(?:style|design))?",
        phrase,
    )
    if m_set:
        cand = m_set.group(1).strip()
        if cand in _FAST_PATH_OVERLAY_STYLE_NAMES:
            return {"op": "set", "style": _FAST_PATH_OVERLAY_STYLE_NAMES[cand]}

    # Direct unambiguous design name (`use silk ribbon`, `switch to nestled cradle`, `original orb`).
    m_direct = re.fullmatch(
        r"(?:(?:use|switch\s+to|change\s+to|enable|show)\s+(?:the\s+)?)?(.+?)(?:\s+(?:style|design|overlay))?",
        phrase,
    )
    if m_direct:
        cand = m_direct.group(1).strip()
        if cand in _FAST_PATH_OVERLAY_STYLE_EXACT:
            return {"op": "set", "style": _FAST_PATH_OVERLAY_STYLE_EXACT[cand]}
        if cand == "cradle" and (phrase.startswith(("use ", "switch to ", "change to ")) or phrase.endswith((" style", " design", " overlay"))):
            return {"op": "set", "style": "cradle"}
    return None


_FAST_PATH_SPOKEN_PCT = {
    "zero": 0, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20,
    "twenty five": 25, "thirty": 30, "thirty five": 35, "forty": 40,
    "forty five": 45, "fifty": 50, "sixty": 60, "seventy": 70,
    "seventy five": 75, "eighty": 80, "ninety": 90, "hundred": 100,
    "one hundred": 100, "half": 50, "max": 100, "full": 100,
}

_FAST_PATH_TRAILING_WAKE_PROTECT = frozenset((
    "mute", "unmute", "silence", "open", "launch", "start", "use", "style",
    "design", "to", "for", "about", "the", "my", "a", "an", "in", "on", "of",
    "at", "with", "from", "restart", "update", "kill", "stop", "configure",
    "fix", "check", "describe", "explain", "called", "named",
))

_FAST_PATH_TIME_EXACT = frozenset((
    "what time is it", "whats the time", "what is the time", "current time",
    "local time", "time now", "the time", "what time it is",
    "do you know what time it is", "got the time", "time right now",
    "what time is it now", "what time is it right now",
))
_FAST_PATH_DATE_EXACT = frozenset((
    "what date is it", "whats the date", "what is the date",
    "whats todays date", "what is todays date", "todays date",
    "current date", "the date", "what day is it", "what day is today",
    "what day is it today", "whats today", "what is today",
    "what day of the week is it", "what day of the week is today",
    "date today", "today date", "what is the date today", "whats the date today",
))
_FAST_PATH_TZ_BAD_WORDS = frozenset((
    "seconds", "second", "ms", "milliseconds", "millisecond", "minutes",
    "minute", "hours", "hour", "days", "day", "unix", "epoch", "iso",
    "python", "js", "javascript", "rust", "bash", "linux", "code", "file",
    "function", "loop", "total", "memory", "this", "that", "here", "the",
    "my", "our", "a", "an", "progress",
))
_FAST_PATH_BATTERY_EXACT = frozenset((
    "battery", "battery level", "battery status", "battery percentage",
    "battery percent", "battery life", "battery left", "battery remaining",
    "my battery", "the battery", "how much battery",
    "how much battery do i have", "how much battery is left",
    "how much battery left", "whats the battery", "what is the battery",
    "whats my battery", "what is my battery", "whats the battery level",
    "what is the battery level", "whats the battery percentage",
    "what is the battery percentage", "whats my battery level",
    "what is my battery level", "is it charging", "is my laptop charging",
    "is the laptop charging", "is battery charging", "is the battery charging",
    "am i charging", "are we charging", "charging status", "power status",
))
_FAST_PATH_NOW_PLAYING_EXACT = frozenset((
    "whats playing", "what is playing", "whats currently playing",
    "what is currently playing", "now playing", "current song",
    "current track", "whats this song", "what is this song",
    "what song is this", "what track is this", "what song is playing",
    "what track is playing", "what music is playing",
))
_FAST_PATH_SYSTEM_STATUS = {
    "volume status": "volume",
    "whats the volume": "volume",
    "what is the volume": "volume",
    "whats my volume": "volume",
    "what is my volume": "volume",
    "current volume": "volume",
    "volume level": "volume",
    "is audio muted": "volume",
    "is sound muted": "volume",
    "is volume muted": "volume",
    "are speakers muted": "volume",
    "brightness status": "brightness",
    "whats the brightness": "brightness",
    "what is the brightness": "brightness",
    "current brightness": "brightness",
    "brightness level": "brightness",
    "screen brightness": "brightness",
    "mic status": "mic",
    "microphone status": "mic",
    "is mic muted": "mic",
    "is the mic muted": "mic",
    "is my mic muted": "mic",
    "is microphone muted": "mic",
    "is the microphone muted": "mic",
    "is my microphone muted": "mic",
    "is mic on": "mic",
    "is the mic on": "mic",
    "is my mic on": "mic",
    "is microphone on": "mic",
    "is the microphone on": "mic",
    "dnd status": "dnd",
    "do not disturb status": "dnd",
    "is dnd on": "dnd",
    "is do not disturb on": "dnd",
    "is dnd enabled": "dnd",
    "is do not disturb enabled": "dnd",
    "bluetooth status": "bluetooth",
    "is bluetooth on": "bluetooth",
    "is bluetooth enabled": "bluetooth",
    "is bluetooth off": "bluetooth",
    "is bluetooth connected": "bluetooth",
    "nightlight status": "nightlight",
    "night light status": "nightlight",
    "is night light on": "nightlight",
    "is nightlight on": "nightlight",
    "is the night light on": "nightlight",
    "power profile": "power_profile",
    "power profile status": "power_profile",
    "current power profile": "power_profile",
    "whats the power profile": "power_profile",
    "what is the power profile": "power_profile",
    "whats my power profile": "power_profile",
    "what is my power profile": "power_profile",
    "which power profile": "power_profile",
    "power mode": "power_profile",
    "current power mode": "power_profile",
    "wifi status": "wifi",
    "wi fi status": "wifi",
    "network status": "wifi",
    "am i connected to wifi": "wifi",
    "am i connected to wi fi": "wifi",
    "is wifi on": "wifi",
    "is wifi connected": "wifi",
    "which wifi": "wifi",
    "what wifi am i on": "wifi",
    "what network am i on": "wifi",
    "whats my wifi": "wifi",
    "what is my wifi": "wifi",
    "my ip": "ip",
    "my ip address": "ip",
    "local ip": "ip",
    "local ip address": "ip",
    "ip address": "ip",
    "whats my ip": "ip",
    "what is my ip": "ip",
    "whats my ip address": "ip",
    "what is my ip address": "ip",
    "whats my local ip": "ip",
    "what is my local ip": "ip",
    "ram usage": "ram",
    "memory usage": "ram",
    "how much ram": "ram",
    "how much ram is free": "ram",
    "how much ram is used": "ram",
    "how much memory is free": "ram",
    "how much memory is used": "ram",
    "whats my ram usage": "ram",
    "what is my ram usage": "ram",
    "ram status": "ram",
    "free ram": "ram",
    "free memory": "ram",
    "disk usage": "disk",
    "disk space": "disk",
    "storage usage": "disk",
    "storage space": "disk",
    "how much disk space": "disk",
    "how much disk space is left": "disk",
    "how much disk space left": "disk",
    "how much storage is left": "disk",
    "how much storage left": "disk",
    "free disk space": "disk",
    "disk status": "disk",
    "uptime": "uptime",
    "system uptime": "uptime",
    "whats the uptime": "uptime",
    "what is the uptime": "uptime",
    "how long has the computer been on": "uptime",
    "how long has the system been running": "uptime",
    "how long has my computer been running": "uptime",
}
_FAST_PATH_CHECK_CONTROL_STATUS = {
    "night light": "nightlight",
    "the night light": "nightlight",
    "nightlight": "nightlight",
    "volume": "volume",
    "the volume": "volume",
    "sound": "volume",
    "brightness": "brightness",
    "the brightness": "brightness",
    "mic": "mic",
    "the mic": "mic",
    "microphone": "mic",
    "the microphone": "mic",
    "dnd": "dnd",
    "do not disturb": "dnd",
    "bluetooth": "bluetooth",
    "wifi": "wifi",
    "wi fi": "wifi",
    "power profile": "power_profile",
    "the power profile": "power_profile",
    "uptime": "uptime",
    "system uptime": "uptime",
    "the uptime": "uptime",
}
_FAST_PATH_GRATITUDE_NOISE = frozenset((
    "thank you", "thanks", "thanks a lot", "thank you so much", "thanks so much",
    "appreciate it", "i appreciate it",
    "i", "a", "o", "uh", "um", "uhh", "umm", "er", "eh", "hm", "hmm", "hmmm",
    "oh", "ohh", "ah", "ahh", "mm", "mmm", "la la la", "la la la la",
))
_FAST_PATH_UNDO = frozenset((
    "undo that", "undo last", "undo last command", "undo last action",
    "revert that", "take that back", "change it back", "put it back",
))
_FAST_PATH_SYSTEM_ACTION_EXACT = {
    # Sleep / suspend (confirmation-gated in classify_risky_action; never bare "sleep" or "go to sleep")
    "sleep computer": {"kind": "sleep"},
    "suspend computer": {"kind": "sleep"},
    "put computer to sleep": {"kind": "sleep"},
    "put the computer to sleep": {"kind": "sleep"},
    "put my computer to sleep": {"kind": "sleep"},
    "suspend system": {"kind": "sleep"},
    "suspend the system": {"kind": "sleep"},
    "sleep system": {"kind": "sleep"},
    "suspend my computer": {"kind": "sleep"},
    "sleep my computer": {"kind": "sleep"},
    # Service recovery (never bare "restart"; shell is confirmation-gated)
    "restart audio": {"kind": "restart", "target": "audio"},
    "restart sound": {"kind": "restart", "target": "audio"},
    "restart pipewire": {"kind": "restart", "target": "audio"},
    "restart bluetooth": {"kind": "restart", "target": "bluetooth"},
    "restart wifi": {"kind": "restart", "target": "wifi"},
    "restart wi fi": {"kind": "restart", "target": "wifi"},
    "restart shell": {"kind": "restart", "target": "shell"},
    "restart omarchy shell": {"kind": "restart", "target": "shell"},
    "restart the shell": {"kind": "restart", "target": "shell"},
    # Capture (OCR, QR, screen recording)
    "capture text": {"kind": "capture", "target": "ocr"},
    "ocr": {"kind": "capture", "target": "ocr"},
    "ocr screen": {"kind": "capture", "target": "ocr"},
    "copy text from screen": {"kind": "capture", "target": "ocr"},
    "scan qr": {"kind": "capture", "target": "qr"},
    "scan qr code": {"kind": "capture", "target": "qr"},
    "capture qr": {"kind": "capture", "target": "qr"},
    "capture qr code": {"kind": "capture", "target": "qr"},
    "record screen": {"kind": "capture", "target": "record"},
    "record the screen": {"kind": "capture", "target": "record"},
    "start screen recording": {"kind": "capture", "target": "record"},
    "start recording": {"kind": "capture", "target": "record"},
    "stop screen recording": {"kind": "capture", "target": "record_stop"},
    "stop recording": {"kind": "capture", "target": "record_stop"},
    "recording status": {"kind": "capture", "target": "record_status"},
    # Menus
    "clipboard history": {"kind": "menu", "target": "clipboard"},
    "open clipboard history": {"kind": "menu", "target": "clipboard"},
    "show clipboard history": {"kind": "menu", "target": "clipboard"},
    "open clipboard": {"kind": "menu", "target": "clipboard"},
    "emoji picker": {"kind": "menu", "target": "emoji"},
    "open emoji picker": {"kind": "menu", "target": "emoji"},
    "show emoji picker": {"kind": "menu", "target": "emoji"},
    "open emojis": {"kind": "menu", "target": "emoji"},
    "open emoji menu": {"kind": "menu", "target": "emoji"},
    # Dock
    "hide dock": {"kind": "dock", "op": "hide"},
    "hide the dock": {"kind": "dock", "op": "hide"},
    "show dock": {"kind": "dock", "op": "show"},
    "show the dock": {"kind": "dock", "op": "show"},
    "toggle dock": {"kind": "dock", "op": "toggle"},
    "toggle the dock": {"kind": "dock", "op": "toggle"},
    "dock status": {"kind": "dock", "op": "status"},
}
_FAST_PATH_SYSTEM_ACTION_STAGE1 = {
    "recording status": {"kind": "capture", "target": "record_status"},
    "is screen recording": {"kind": "capture", "target": "record_status"},
    "am i recording": {"kind": "capture", "target": "record_status"},
    "dock status": {"kind": "dock", "op": "status"},
    "display text size status": {"kind": "text_size", "op": "status"},
    "screen text size status": {"kind": "text_size", "op": "status"},
    "system text size status": {"kind": "text_size", "op": "status"},
    "whats the display text size": {"kind": "text_size", "op": "status"},
    "what is the display text size": {"kind": "text_size", "op": "status"},
    "whats the screen text size": {"kind": "text_size", "op": "status"},
    "what is the screen text size": {"kind": "text_size", "op": "status"},
    "whats the system text size": {"kind": "text_size", "op": "status"},
    "what is the system text size": {"kind": "text_size", "op": "status"},
}
_FAST_PATH_DEFINE_BAD_WORDS = frozenset((
    "a", "an", "the", "my", "this", "that", "it", "there", "here", "our", "your",
    "var", "let", "const", "def", "fn", "pub", "async", "await", "struct", "impl",
    "null", "none", "nil", "true", "false", "self", "cls", "args", "kwargs",
    "div", "span", "flex", "grid", "css", "html", "json", "toml", "yaml",
    "http", "ssh", "git", "sudo", "function", "variable", "class", "route", "schema",
))
_FAST_PATH_MODEL_STATUS_EXACT = frozenset((
    "which model", "what model", "which model are you", "what model are you",
    "what model are you using", "which model are you using", "which llm",
    "what llm", "current model", "model status", "active model",
    "which provider", "what provider", "current provider",
))
_FAST_PATH_VOICE_STATUS_EXACT = frozenset((
    "are you muted", "is your voice muted", "is fogg muted", "is fog muted",
    "is voice on", "is voice muted", "voice status", "tts status",
))
_FAST_PATH_THEME_STATUS_EXACT = frozenset((
    "current theme", "whats the theme", "what is the theme",
    "whats the current theme", "what is the current theme",
    "which theme", "which theme is this", "what theme is this",
    "theme status", "current omarchy theme",
))
_FAST_PATH_FONT_STATUS_EXACT = frozenset((
    "current font", "whats the font", "what is the font",
    "whats the current font", "what is the current font",
    "which font", "what font is this", "font status",
    "current system font", "current desktop font",
))
_FAST_PATH_WEATHER_LOCAL_EXACT = frozenset((
    "weather", "the weather", "current weather", "whats the weather",
    "what is the weather", "whats the weather like", "what is the weather like",
    "hows the weather", "how is the weather", "whats the weather outside",
    "what is the weather outside", "whats the weather today",
    "what is the weather today", "weather today", "weather now",
    "weather outside", "whats the temperature", "what is the temperature",
    "whats the temperature outside", "what is the temperature outside",
    "current temperature", "temperature outside", "how warm is it",
    "how cold is it", "how hot is it", "is it raining",
    "is it raining outside", "is it snowing", "is it snowing outside",
    "is it sunny", "is it cold outside", "is it hot outside",
    "is it warm outside",
))
_FAST_PATH_WEATHER_EXCLUDE = frozenset((
    "forecast", "tomorrow", "tonight", "yesterday", "week", "weekend",
    "hourly", "umbrella", "coat", "jacket", "wear", "dress",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "next", "later", "future", "climate", "history", "why", "explain",
    "api", "app", "widget", "plugin", "script", "code", "raincoat",
))

_FAST_PATH_UNIT_CATS = {}
for _u in (
    "c", "f", "k", "celsius", "centigrade", "fahrenheit", "kelvin",
    "deg c", "deg f", "degrees c", "degrees f", "degrees celsius",
    "degrees fahrenheit", "degree c", "degree f", "degree celsius",
    "degree fahrenheit", "°c", "°f",
):
    _FAST_PATH_UNIT_CATS.setdefault(_u, set()).add("temp")
for _u in (
    "km", "kilometer", "kilometers", "kilometre", "kilometres",
    "mi", "mile", "miles", "m", "meter", "meters", "metre", "metres",
    "cm", "centimeter", "centimeters", "centimetre", "centimetres",
    "mm", "millimeter", "millimeters", "millimetre", "millimetres",
    "ft", "foot", "feet", "in", "inch", "inches", "yd", "yard", "yards",
):
    _FAST_PATH_UNIT_CATS.setdefault(_u, set()).add("length")
for _u in (
    "kg", "kilogram", "kilograms", "kilo", "kilos", "lb", "lbs",
    "pound", "pounds", "g", "gram", "grams", "oz", "ounce", "ounces",
):
    _FAST_PATH_UNIT_CATS.setdefault(_u, set()).add("mass")
for _u in (
    "b", "byte", "bytes", "kb", "kilobyte", "kilobytes",
    "mb", "megabyte", "megabytes", "gb", "gigabyte", "gigabytes",
    "tb", "terabyte", "terabytes",
):
    _FAST_PATH_UNIT_CATS.setdefault(_u, set()).add("data")
for _u in (
    "usd", "eur", "gbp", "jpy", "cad", "aud", "chf", "cny", "inr", "sek",
    "nok", "dkk", "pln", "czk", "brl", "mxn", "krw", "sgd", "hkd", "nzd",
    "zar", "try", "dollar", "dollars", "us dollar", "us dollars",
    "euro", "euros", "pound", "pounds", "british pound", "british pounds",
    "yen", "yuan", "franc", "francs", "krona", "kronor",
    "zloty", "rupee", "rupees", "won",
):
    _FAST_PATH_UNIT_CATS.setdefault(_u, set()).add("currency")
_FAST_PATH_CURRENCY_SYMBOLS = {"$": "usd", "€": "eur", "£": "gbp", "¥": "jpy"}

_FAST_PATH_NON_CHAIN_CONJUNCTIONS = frozenset((
    "but", "or", "because", "before", "after", "while", "if", "also",
))
_FAST_PATH_CHAIN_FORBIDDEN_ROUTES = frozenset((
    "lock", "notes", "reminder", "web_search", "timer", "local_query",
    "web_answer", "ignore", "task", "hud", "answer", "type", "agent",
    "terminal", "harness", "undo",
))
_PARTIAL_DANGLING_TAIL = frozenset((
    "and", "then", "to", "in", "for", "by", "at", "of", "with", "from", "into",
))
_PARTIAL_PREFIX_ONLY = frozenset((
    "set", "open", "google", "search", "remind", "note", "launch", "start",
    "check", "show", "tell",
))
_PARTIAL_EXTENDABLE_ROUTES = frozenset((
    "web_search", "reminder", "web_answer", "local_query",
))
_WEB_SEARCH_LOCAL_TARGETS = (
    r"(?:repo|repository|files?|code|codebase|notes?|logs?|history|"
    r"clipboard|project|workspace|git|folder|directory)"
)
_WEB_TLDS = (
    "com|org|net|io|dev|ai|app|co|edu|gov|gg|me|tv|uk|de|fr|jp|lt|no|se|fi|eu|news|wiki"
)


_FAST_PATH_WEATHER_TRIGGERS = frozenset((
    "weather", "temperature", "raining", "snowing", "sunny", "warm", "cold", "hot",
))
_FAST_PATH_VOLUME_TRIGGERS = frozenset((
    "volume", "sound", "audio", "louder", "quieter", "softer", "turn",
))
_FP_RE_CACHE = {}
_FP_WAKE_RE_CACHE = {}


def _fp_re(pattern, flags=0):
    key = (pattern, flags)
    compiled = _FP_RE_CACHE.get(key)
    if compiled is None:
        import re
        compiled = re.compile(pattern, flags)
        _FP_RE_CACHE[key] = compiled
    return compiled


def _internal_route_enabled(cfg, routes, name):
    if not routes:
        return False
    if name in routes:
        return True
    if "answer" not in routes:
        return False
    for r in (cfg.get("route") or ()) if isinstance(cfg, dict) else ():
        if isinstance(r, dict) and r.get("name") == name and r.get("enabled") is False:
            return False
    return True


def _local_query_enabled(cfg, routes):
    return _internal_route_enabled(cfg, routes, "local_query")


def _fp_has_self_correction(text):
    """True when spoken payload contains a mid-sentence self-correction ('i mean', 'wait no', ...)."""
    import re
    s = str(text or "")
    if not s:
        return False
    low = s.lower()
    if not any(k in low for k in ("mean", "wait", "actually", "scratch", "sorry", "never")):
        return False
    return bool(_fp_re(
        r"\b(?:i\s+mean|wait\s+no|no\s+wait|actually|scratch\s+that|sorry\s+no|never\s?mind)\b",
        re.I,
    ).search(s))


def _fp_normalize(text):
    import re
    norm = _fp_re(r"[\"'`’“”]+").sub("", str(text or "").lower())
    norm = _fp_re(r"[.,!?;:]+$").sub("", norm).strip()
    norm = _fp_re(r"[-/]+").sub(" ", norm)
    norm = _fp_re(r"[^\w\s]").sub("", norm)
    words = norm.split()
    return words, " ".join(words)


def _fp_strip_wake(raw, cfg):
    """Strip optional leading AND trailing wake-word address from `raw`.

    Preserves trailing `?` presence separately and avoids stripping object uses
    like `mute fogg`, `open fogg`, `fog ribbon`, or `dictation style fog`.
    """
    import re
    s = str(raw or "").strip()
    if not s:
        return "", False
    had_qmark = "?" in s
    wake_words = [
        str(w).strip().lower()
        for w in ((cfg.get("wake", {}) if isinstance(cfg, dict) else {}).get("words") or ("fogg", "fog"))
        if str(w).strip()
    ]
    if not wake_words:
        return s, had_qmark
    s_low = s.lower()
    if not any(w in s_low for w in wake_words):
        return s, had_qmark
    w_key = tuple(sorted(set(wake_words), key=lambda x: (-len(x), x)))
    w_res = _FP_WAKE_RE_CACHE.get(w_key)
    if w_res is None:
        w_pat = "|".join(re.escape(w) for w in w_key)
        w_res = (
            re.compile(r"^(?:fog|fogg)\s+ribbon\b", re.I),
            re.compile(rf"^(?:(?:hey|ok|okay|hi)\s+)?(?:{w_pat})[\s,.:;-]+(.+)$", re.I),
            re.compile(rf"^(.+?)\s*[,;—–-]+\s*(?:hey\s+)?(?:{w_pat})([.!?;:\s]*)$", re.I),
            re.compile(rf"^(.+?)\s+(?:{w_pat})([.!?;:\s]*)$", re.I),
        )
        _FP_WAKE_RE_CACHE[w_key] = w_res
    re_ribbon, re_lead, re_trail_p, re_trail_s = w_res
    # Leading wake word ("Hey Fogg, ...", "Fogg, ...").
    if not re_ribbon.match(s):
        m_lead = re_lead.match(s)
        if m_lead:
            s = m_lead.group(1).strip()
    # Trailing wake word with explicit punctuation separator ("Never mind, fogg.", "Volume up, fog").
    m_trail_p = re_trail_p.match(s)
    if m_trail_p:
        head = m_trail_p.group(1).strip()
        if head:
            s = head + ("?" if "?" in m_trail_p.group(2) else "")
    else:
        # Space-separated trailing wake word ("never mind fog", "volume up fogg") only when
        # the preceding word is not an object-taking verb/preposition.
        m_trail_s = re_trail_s.match(s)
        if m_trail_s:
            head = m_trail_s.group(1).strip()
            head_words = _fp_re(r"[a-zA-Z0-9]+").findall(head.lower())
            if head_words and head_words[-1] not in _FAST_PATH_TRAILING_WAKE_PROTECT:
                s = head + ("?" if "?" in m_trail_s.group(2) else "")
    return s.strip(), had_qmark


def _fp_strip_polite(raw_trim):
    """Strip at most 1 optional imperative-safe leading polite wrapper and optional trailing `please`.

    Query-only wrappers (`check`, `tell me`, `show me`) are intentionally NOT stripped here
    so they can never trigger Stage 2 mutating imperatives.
    Returns `(core_raw, stripped_any, stripped_polite_q)` without mutating `raw_trim`.
    """
    import re
    s = str(raw_trim or "").strip()
    if not s:
        return "", False, False
    s_low = s.lower()
    stripped_any = False
    stripped_polite_q = False
    if s_low.startswith(("can ", "could ", "would ", "will ", "please", "just ", "go ahead")):
        m_lead = _fp_re(
            r"^(?:(can\s+you|could\s+you|would\s+you|will\s+you)(?:\s+please)?|"
            r"(please|just|go\s+ahead\s+and))[\s,]+(.+)$",
            re.I,
        ).match(s)
        if m_lead:
            cand = m_lead.group(3).strip()
            if cand:
                s = cand
                s_low = s.lower()
                stripped_any = True
                if m_lead.group(1) or (m_lead.group(2) and m_lead.group(2).lower() == "please"):
                    stripped_polite_q = True
    if s_low.endswith("please"):
        m_trail = _fp_re(r"^(.+?)[\s,]+please$", re.I).match(s)
        if m_trail:
            cand = m_trail.group(1).strip()
            if cand:
                s = cand
                stripped_any = True
                stripped_polite_q = True
    return s, stripped_any, stripped_polite_q


def _fp_strip_query_wrapper(raw_trim):
    """Strip at most 1 optional query-only leading wrapper (`check`, `tell me`, `show me`).

    Used strictly in Stage 1 deterministic queries — NEVER in Stage 2 imperatives or chains.
    """
    import re
    s = str(raw_trim or "").strip()
    if not s:
        return ""
    s_low = s.lower()
    if not s_low.startswith(("tell me", "check ", "show me")):
        return ""
    m = _fp_re(r"^(?:tell\s+me|check|show\s+me)[\s,]+(.+)$", re.I).match(s)
    return m.group(1).strip() if m and m.group(1).strip() else ""


def _fp_is_known_tz(place):
    """True when `place` resolves cleanly in `_TZ_CITY_MAP` or as an explicit IANA timezone."""
    raw = str(place or "").strip()
    if not raw:
        return False
    norm = _fp_re(r"[^\w\s/+-]").sub("", raw.lower())
    norm = " ".join(norm.split())
    if not norm:
        return False
    tz_map = globals().get("_TZ_CITY_MAP")
    if isinstance(tz_map, dict) and norm in tz_map:
        return True
    if "/" in raw:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(raw)
            return True
        except Exception:
            return False
    return False


def _fp_parse_pct(tok):
    s = " ".join(str(tok or "").strip().lower().replace("-", " ").split())
    if not s:
        return None
    if s in _FAST_PATH_SPOKEN_PCT:
        return _FAST_PATH_SPOKEN_PCT[s]
    if s.isdigit():
        return int(s)
    return None


def _fp_match_unit_or_math(raw_cand):
    """Strictly anchored offline unit/FX conversion and arithmetic matcher."""
    import re
    s = str(raw_cand or "").strip()
    if not s or len(s) > 80 or not any(c.isdigit() for c in s):
        return None
    m_lead = _fp_re(
        r"^(?:what(?:'s|’s|\s+is)|whats|calculate|compute|convert|how\s+much\s+is|how\s+many\s+is)\s+(.+)$",
        re.I,
    ).match(s)
    body = m_lead.group(1).strip() if m_lead else s
    if not body:
        return None

    # 1. Unit & currency conversion ("72 fahrenheit to celsius", "10 miles in km", "$100 to eur",
    #    "how many km in 10 miles"). Generic capture + O(1) `_FAST_PATH_UNIT_CATS` dict lookup.
    body_low = body.lower()
    if any(c.isalpha() or c in "$€£¥" for c in body):
        if body_low.startswith("how many "):
            m_hm = _fp_re(
                r"how\s+many\s+([a-z°]+(?:\s+[a-z]+)?)\s+(?:are\s+)?(?:in|is)\s+"
                r"([$€£¥])?\s*(-?\d[\d,]*(?:\.\d+)?)\s*([a-z°]+(?:\s+[a-z]+)?)?",
                re.I,
            ).fullmatch(body)
            if m_hm:
                u2_raw = " ".join(m_hm.group(1).lower().split())
                sym = m_hm.group(2) or ""
                num = m_hm.group(3).replace(",", "")
                u1_raw = _FAST_PATH_CURRENCY_SYMBOLS.get(sym, "") if sym else " ".join((m_hm.group(4) or "").lower().split())
                if u1_raw and u2_raw and (_FAST_PATH_UNIT_CATS.get(u1_raw, set()) & _FAST_PATH_UNIT_CATS.get(u2_raw, set())):
                    return ("local_query", {"kind": "unit", "expr": f"{num} {u1_raw} to {u2_raw}"})

        if any(sep in body_low for sep in (" to ", " in ", " into ", " as ")):
            m_conv = _fp_re(
                r"(?:([$€£¥])\s*(-?\d[\d,]*(?:\.\d+)?)|(-?\d[\d,]*(?:\.\d+)?)\s*([a-z°]+(?:\s+[a-z]+)?))"
                r"\s+(?:to|in|into|as)\s+([a-z°]+(?:\s+[a-z]+)?)",
                re.I,
            ).fullmatch(body)
            if m_conv:
                if m_conv.group(1):
                    u1_raw = _FAST_PATH_CURRENCY_SYMBOLS[m_conv.group(1)]
                    num = m_conv.group(2).replace(",", "")
                else:
                    num = m_conv.group(3).replace(",", "")
                    u1_raw = " ".join(m_conv.group(4).lower().split())
                u2_raw = " ".join(m_conv.group(5).lower().split())
                if _FAST_PATH_UNIT_CATS.get(u1_raw, set()) & _FAST_PATH_UNIT_CATS.get(u2_raw, set()):
                    return ("local_query", {"kind": "unit", "expr": f"{num} {u1_raw} to {u2_raw}"})

    # 2. Percentage ("15% of 240", "15 percent of 240").
    if " of " in body_low and ("%" in body_low or "percent" in body_low):
        m_pct = _fp_re(
            r"(\d[\d,]*(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(\d[\d,]*(?:\.\d+)?)",
            re.I,
        ).fullmatch(body)
        if m_pct:
            p = m_pct.group(1).replace(",", "")
            y = m_pct.group(2).replace(",", "")
            return ("local_query", {"kind": "math", "expr": f"{p}% of {y}"})

    # 3. Strict anchored arithmetic ("24 * 17", "120 divided by 4", "(12 + 8) * 3").
    if (
        _fp_re(r"\d{4}-\d{2}-\d{2}").fullmatch(body)
        or _fp_re(r"\d{1,4}/\d{1,2}/\d{1,4}").fullmatch(body)
        or _fp_re(r"\d+\.\d+\.\d+").search(body)
    ):
        return None
    expr = body
    if "," in expr:
        expr = _fp_re(r"(?<=\d),(?=\d{3}\b)").sub("", expr)
    expr = expr.replace("×", "*").replace("÷", "/").replace("−", "-")
    if any(c.isalpha() or c == "^" for c in expr):
        expr = _fp_re(r"\bto\s+the\s+power\s+of\b", re.I).sub(" ** ", expr)
        expr = _fp_re(r"\bdivided\s+by\b", re.I).sub(" / ", expr)
        expr = _fp_re(r"\bmultiplied\s+by\b", re.I).sub(" * ", expr)
        expr = _fp_re(r"\btimes\b", re.I).sub(" * ", expr)
        expr = _fp_re(r"\bplus\b", re.I).sub(" + ", expr)
        expr = _fp_re(r"\bminus\b", re.I).sub(" - ", expr)
        expr = _fp_re(r"\bmod(?:ulo)?\b", re.I).sub(" % ", expr)
        expr = _fp_re(r"(?<=\d)\s+over\s+(?=\d)", re.I).sub(" / ", expr)
        expr = _fp_re(r"(?<=\d)\s*x\s*(?=\d)", re.I).sub(" * ", expr)
        expr = _fp_re(r"(?<=\d)\s*\^\s*(?=\d)", re.I).sub(" ** ", expr)
    expr = " ".join(expr.split())
    if (
        len(expr) <= 48
        and _fp_re(r"[\d.\s+\-*/%()]+").fullmatch(expr)
        and _fp_re(r"\d\s*(?:\*\*|[+\-*/%])\s*[-(]*\s*\d").search(expr)
        and expr.count("(") == expr.count(")")
        and not _fp_re(r"(?<![.\d])0\d").search(expr)
        and not _fp_re(r"\)\s*\(|\d\s*\(|\)\s*\d|\(\s*\)").search(expr)
    ):
        return ("local_query", {"kind": "math", "expr": expr})
    return None


def _fp_match_weather(raw_trim, phrase, core_raw, core_phrase):
    """Strictly anchored current-weather matcher; excludes forecast/future/advice queries."""
    import re
    all_words = set(phrase.split())
    if not (all_words & _FAST_PATH_WEATHER_TRIGGERS):
        return None
    if all_words & _FAST_PATH_WEATHER_EXCLUDE:
        return None
    for p in (phrase, core_phrase):
        if p and p in _FAST_PATH_WEATHER_LOCAL_EXACT:
            return ("web_answer", {"kind": "weather", "query": raw_trim})
    re_loc1 = _fp_re(
        r"(?:(?:what(?:'s|’s|\s+is)|whats|how(?:'s|’s|\s+is))\s+)?"
        r"(?:the\s+)?(?:current\s+)?(?:weather|temperature)(?:\s+like)?\s+"
        r"(?:in|for|at)\s+(.+?)(?:\s+(?:today|now|right\s+now))?",
        re.I,
    )
    re_loc2 = _fp_re(
        r"is\s+it\s+(?:raining|snowing|sunny|cold|hot|warm)\s+in\s+(.+?)(?:\s+(?:today|now|right\s+now))?",
        re.I,
    )
    re_place = _fp_re(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ\s'.,-]{1,36}")
    for cand_raw in (raw_trim, core_raw):
        if not cand_raw:
            continue
        m_loc = re_loc1.fullmatch(cand_raw) or re_loc2.fullmatch(cand_raw)
        if m_loc:
            loc = m_loc.group(1).strip().rstrip(".,!?;:")
            loc_words = loc.lower().split()
            if not loc or len(loc_words) > 3:
                continue
            if loc.lower() in ("here", "outside", "my area", "my location", "this city"):
                return ("web_answer", {"kind": "weather", "query": raw_trim})
            if (
                re_place.fullmatch(loc)
                and not (set(loc_words) & _FAST_PATH_WEATHER_EXCLUDE)
                and loc_words[0] not in ("the", "my", "this", "that", "a", "an")
            ):
                return ("web_answer", {"kind": "weather", "query": raw_trim, "location": loc})
    return None


def _fp_match_define_or_wiki(raw_cand, phrase_cand):
    """Strictly anchored `define <1-2 alpha words>` and `wiki <1-5 words>` quick-lookup matcher."""
    import re
    s = str(raw_cand or "").strip()
    if not s or len(s) > 90:
        return None
    low = phrase_cand
    if not (
        low.startswith(("define ", "definition of ", "meaning of ", "what does ", "wiki ", "wikipedia "))
    ):
        return None
    if _fp_has_self_correction(s):
        return None

    # 1. `define <1-2 alpha words>`, `definition of <1-2 alpha words>`, `what does <1 alpha word> mean`
    if low.startswith(("define ", "definition of ", "meaning of ", "what does ")):
        if any(ch in s for ch in ("_", ".", "(", ")", ":", "/", "\\", "{", "}")) or any(ch.isdigit() for ch in s):
            return None
        if _fp_re(
            r"\bin\s+(?:python|rust|css|js|javascript|ts|typescript|go|golang|c|cpp|sql|git|bash|linux|react|html|hyprland|qml|fogg)\b",
            re.I,
        ).search(s):
            return None
        m_def = _fp_re(
            r"(?:define|definition\s+of|meaning\s+of)\s+([A-Za-z][A-Za-z'-]{1,28}(?:\s+[A-Za-z][A-Za-z'-]{1,28})?)",
            re.I,
        ).fullmatch(s)
        if m_def:
            target = " ".join(m_def.group(1).strip().split())
            twords = target.lower().split()
            if twords and twords[0] not in _FAST_PATH_DEFINE_BAD_WORDS and all(w not in _FAST_PATH_DEFINE_BAD_WORDS for w in twords):
                return ("local_query", {"kind": "define", "target": target})
        m_mean = _fp_re(r"what\s+does\s+([A-Za-z][A-Za-z'-]{1,28})\s+mean", re.I).fullmatch(s)
        if m_mean:
            target = m_mean.group(1).strip()
            if target.lower() not in _FAST_PATH_DEFINE_BAD_WORDS:
                return ("local_query", {"kind": "define", "target": target})
        return None

    # 2. `wiki <1-5 words>` / `wikipedia <1-5 words>`
    m_wiki = _fp_re(r"(?:wiki|wikipedia)\s+(.+)", re.I).fullmatch(s)
    if m_wiki:
        topic = m_wiki.group(1).strip().rstrip(".,!?;:")
        twords = topic.split()
        if (
            1 <= len(twords) <= 5
            and not any(ch in topic for ch in ("(", ")", "{", "}", "::", "/", "\\"))
            and twords[0].lower() not in ("in", "on", "for", "at")
        ):
            return ("local_query", {"kind": "wiki", "target": topic})
    return None


def _fp_match_system_action(raw_trim, phrase):
    """Match expanded Omarchy system actions (sleep, restart, capture, menu, dock, text_size)."""
    import re
    if phrase in _FAST_PATH_SYSTEM_ACTION_EXACT:
        return dict(_FAST_PATH_SYSTEM_ACTION_EXACT[phrase])
    if "dock" in phrase:
        m_dp = _fp_re(r"(?:move|put)\s+(?:the\s+)?dock\s+(?:to\s+)?(?:the\s+)?(top|bottom|left|right)").fullmatch(phrase)
        if m_dp:
            return {"kind": "dock", "op": "position", "value": m_dp.group(1)}
        m_db = _fp_re(r"(?:set|make)\s+(?:the\s+)?dock\s+(?:background\s+)?(auto|glassy|transparent|none)").fullmatch(phrase)
        if m_db:
            val = "glassy" if m_db.group(1) == "transparent" else m_db.group(1)
            return {"kind": "dock", "op": "background", "value": val}
    if "text" in phrase and any(k in phrase for k in ("display", "screen", "system")):
        if _fp_re(r"(?:bigger|increase|larger)\s+(?:the\s+)?(?:display|screen|system)\s+text(?:\s+size)?").fullmatch(phrase):
            return {"kind": "text_size", "op": "up"}
        if _fp_re(r"(?:smaller|decrease)\s+(?:the\s+)?(?:display|screen|system)\s+text(?:\s+size)?").fullmatch(phrase):
            return {"kind": "text_size", "op": "down"}
        if _fp_re(r"reset\s+(?:the\s+)?(?:display|screen|system)\s+text(?:\s+size)?").fullmatch(phrase):
            return {"kind": "text_size", "op": "reset"}
        m_ts = _fp_re(
            r"(?:set|change)\s+(?:the\s+)?(?:display|screen|system)\s+text(?:\s+size)?\s+to\s+(\d{1,2})(?:\s*px)?",
            re.I,
        ).fullmatch(raw_trim)
        if m_ts:
            sz = int(m_ts.group(1))
            if 9 <= sz <= 20:
                return {"kind": "text_size", "op": "set", "value": str(sz)}
    return None


def _fp_match_stage1_query(cfg, routes, raw_trim, phrase, core_raw, core_phrase):
    """Stage 1: Closed deterministic query allowlist (runs BEFORE `?` and question-head blocks)."""
    import re
    words = phrase.split()
    if not words or len(words) > 12:
        return None

    cands = [(raw_trim, phrase)]
    seen_ph = {phrase}
    if core_phrase and core_phrase not in seen_ph:
        cands.append((core_raw, core_phrase))
        seen_ph.add(core_phrase)
    # Query-only leading wrappers (`check`, `tell me`, `show me`) are stripped ONLY here in Stage 1.
    q_stripped_phs = []
    for base_raw in (raw_trim, core_raw):
        if not base_raw:
            continue
        q_raw = _fp_strip_query_wrapper(base_raw)
        if q_raw:
            _, q_ph = _fp_normalize(q_raw)
            if q_ph:
                q_stripped_phs.append(q_ph)
                if q_ph not in seen_ph:
                    cands.append((q_raw, q_ph))
                    seen_ph.add(q_ph)

    lq_ok = _local_query_enabled(cfg, routes)

    # 1. Time / Date / World Clock.
    if lq_ok:
        for c_raw, c_ph in cands:
            if "time" in c_ph and " in " in c_ph:
                m_tz = _fp_re(
                    r"(?:(?:what(?:'s|’s|\s+is)?|whats)\s+)?(?:the\s+)?(?:current\s+)?time\s+"
                    r"(?:is\s+it\s+)?in\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ\s'._/-]{1,34})",
                    re.I,
                ).fullmatch(c_raw)
                if m_tz:
                    place = m_tz.group(1).strip().rstrip(".,!?;:")
                    pwords = place.lower().split()
                    if (
                        pwords
                        and len(pwords) <= 3
                        and not (set(pwords) & _FAST_PATH_TZ_BAD_WORDS)
                        and _fp_is_known_tz(place)
                    ):
                        return [("local_query", {"kind": "tz", "target": place})]
            if c_ph in _FAST_PATH_TIME_EXACT:
                return [("local_query", {"kind": "time"})]
            if c_ph in _FAST_PATH_DATE_EXACT:
                return [("local_query", {"kind": "date"})]

        # 2. Battery.
        for _, c_ph in cands:
            if c_ph in _FAST_PATH_BATTERY_EXACT:
                return [("local_query", {"kind": "battery"})]

        # 3. Now playing & system/device status (including read-only `check <control>`).
        for _, c_ph in cands:
            if c_ph in _FAST_PATH_NOW_PLAYING_EXACT:
                return [("local_query", {"kind": "now_playing"})]
            if c_ph in _FAST_PATH_SYSTEM_STATUS:
                return [("local_query", {"kind": "system_status", "target": _FAST_PATH_SYSTEM_STATUS[c_ph]})]
        for q_ph in q_stripped_phs:
            if q_ph in _FAST_PATH_CHECK_CONTROL_STATUS:
                return [("local_query", {"kind": "system_status", "target": _FAST_PATH_CHECK_CONTROL_STATUS[q_ph]})]

    # 3b. Read-only Omarchy system_action status queries (`dock status`, `recording status`, `display text size`).
    if _internal_route_enabled(cfg, routes, "system_action"):
        for _, c_ph in cands:
            if c_ph in _FAST_PATH_SYSTEM_ACTION_STAGE1:
                return [("system_action", dict(_FAST_PATH_SYSTEM_ACTION_STAGE1[c_ph]))]

    # 4. Fogg & Desktop status routes (`model`, `voice`, `desktop:theme`, `desktop:font`).
    for _, c_ph in cands:
        if "model" in routes and c_ph in _FAST_PATH_MODEL_STATUS_EXACT:
            return [("model", {"op": "status"})]
        if "voice" in routes and c_ph in _FAST_PATH_VOICE_STATUS_EXACT:
            return [("voice", {"state": "status"})]
        if "desktop" in routes and c_ph in _FAST_PATH_THEME_STATUS_EXACT:
            return [("desktop", {"target": "theme", "op": "status"})]
        if "desktop" in routes and c_ph in _FAST_PATH_FONT_STATUS_EXACT:
            return [("desktop", {"target": "font", "op": "status"})]

    # 5. Safe Math & Unit/Currency conversion + `define`/`wiki` quick lookups.
    web_ok = web_enabled(cfg)
    if lq_ok:
        for c_raw, c_ph in cands:
            hit = _fp_match_unit_or_math(c_raw)
            if hit is not None:
                return [hit]
            if web_ok:
                dw = _fp_match_define_or_wiki(c_raw, c_ph)
                if dw is not None:
                    return [dw]

    # 6. Current Weather (`web_answer`, excluding forecast/future/advice).
    if "web_answer" in routes and web_ok:
        for c_raw, c_ph in cands:
            wx = _fp_match_weather(raw_trim, c_ph, c_raw, c_ph)
            if wx is not None:
                return [wx]

    return None


_FP_VOL_NUM_PAT = r"(\d{1,3}|zero|five|ten|fifteen|twenty\s+five|twenty|thirty\s+five|thirty|forty\s+five|forty|fifty|sixty|seventy\s+five|seventy|eighty|ninety|one\s+hundred|hundred|half|max|full)"


def _fp_match_volume_slots(raw_trim, phrase):
    """Match volume/sound absolute %, presets, and relative delta slots."""
    import re
    if phrase in _FAST_PATH_VOLUME:
        return {"change": _FAST_PATH_VOLUME[phrase]}
    if phrase in ("volume half", "sound half", "set volume to half", "set sound to half", "half volume"):
        return {"change": "set", "value": "50%"}
    if phrase in (
        "volume max", "max volume", "full volume", "volume full",
        "sound max", "max sound", "set volume to max", "set volume to full",
        "set sound to max", "set sound to full",
    ):
        return {"change": "set", "value": "100%"}
    if not (set(phrase.split()) & _FAST_PATH_VOLUME_TRIGGERS):
        return None

    # Relative delta up/down ("volume up 15%", "louder by 10", "turn sound down 20%").
    m_up = _fp_re(
        rf"(?:(?:turn|raise|increase)\s+(?:the\s+)?)?(?:volume|sound|audio)\s+up\s+(?:by\s+)?{_FP_VOL_NUM_PAT}\s*(?:%|percent)?",
        re.I,
    ).fullmatch(raw_trim) or _fp_re(
        rf"(?:louder|turn\s+it\s+up|turn\s+up\s+(?:the\s+)?(?:volume|sound|audio)|(?:raise|increase)\s+(?:the\s+)?(?:volume|sound|audio))\s+(?:by\s+)?{_FP_VOL_NUM_PAT}\s*(?:%|percent)?",
        re.I,
    ).fullmatch(raw_trim)
    if m_up:
        val = _fp_parse_pct(m_up.group(1))
        if val is not None and 1 <= val <= 100:
            return {"change": "up", "value": f"{val}%"}

    m_dn = _fp_re(
        rf"(?:(?:turn|lower|decrease)\s+(?:the\s+)?)?(?:volume|sound|audio)\s+down\s+(?:by\s+)?{_FP_VOL_NUM_PAT}\s*(?:%|percent)?",
        re.I,
    ).fullmatch(raw_trim) or _fp_re(
        rf"(?:quieter|softer|turn\s+it\s+down|turn\s+down\s+(?:the\s+)?(?:volume|sound|audio)|(?:lower|decrease)\s+(?:the\s+)?(?:volume|sound|audio))\s+(?:by\s+)?{_FP_VOL_NUM_PAT}\s*(?:%|percent)?",
        re.I,
    ).fullmatch(raw_trim)
    if m_dn:
        val = _fp_parse_pct(m_dn.group(1))
        if val is not None and 1 <= val <= 100:
            return {"change": "down", "value": f"{val}%"}

    # Absolute set ("volume 40%", "set volume to 50", "turn the volume to 50%", "put sound at 35%").
    m_set = _fp_re(
        rf"(?:(?:set|change|turn|put)\s+(?:the\s+)?)?(?:volume|sound|audio)(?:\s+(?:to|at))?\s+{_FP_VOL_NUM_PAT}\s*(?:%|percent)?",
        re.I,
    ).fullmatch(raw_trim)
    if m_set:
        val = _fp_parse_pct(m_set.group(1))
        if val is not None and 0 <= val <= 150:
            return {"change": "set", "value": f"{min(100, val)}%"}
    return None


def _fp_match_reminder(raw_trim):
    """Match `remind me in <N> minutes/hours to <msg>` (payload up to 18 words, allows `and`)."""
    import re
    if len(raw_trim.split()) > 18 or _fp_has_self_correction(raw_trim):
        return None
    m_half = _fp_re(
        r"(?:remind\s+me|set\s+(?:a\s+)?reminder)\s+(?:in|for)\s+half\s+(?:an\s+)?hour\s+(?:to\s+|about\s+|for\s+|that\s+)?(.+)",
        re.I,
    ).fullmatch(raw_trim)
    if m_half:
        msg = m_half.group(1).strip()
        if msg:
            return {"minutes": "30", "message": msg}
    m_rem = _fp_re(
        r"(?:remind\s+me|set\s+(?:a\s+)?reminder)\s+(?:in|for)\s+"
        r"(an?|one|\d+(?:\.\d+)?|forty\s+five|thirty|twenty|fifteen|twelve|ten|nine|eight|seven|six|five|four|three|two|sixty)\s+"
        r"(hours?|hrs?|h|minutes?|mins?|m)\s+(?:to\s+|about\s+|for\s+|that\s+)?(.+)",
        re.I,
    ).fullmatch(raw_trim)
    if not m_rem:
        return None
    num_raw = " ".join(m_rem.group(1).lower().split())
    unit = m_rem.group(2).lower()
    msg = m_rem.group(3).strip()
    if not msg:
        return None
    if num_raw in ("a", "an", "one"):
        num_val = 1.0
    else:
        mapped = dict(_FAST_PATH_SPOKEN_DUR_NUMS).get(num_raw, num_raw)
        try:
            num_val = float(mapped)
        except ValueError:
            return None
    mins = int(round(num_val * 60.0)) if unit.startswith("h") else int(round(num_val))
    if not (1 <= mins <= 1440):
        return None
    return {"minutes": str(mins), "message": msg}


def _fp_match_web_search(raw_trim):
    """Match `google <q>`, `search for <q>`, `search the web for <q>` (<=14 words, allows `and`)."""
    import re
    if len(raw_trim.split()) > 14 or _fp_has_self_correction(raw_trim):
        return None
    if _fp_re(rf"^search\s+(?:in\s+)?(?:the\s+|my\s+|this\s+)?{_WEB_SEARCH_LOCAL_TARGETS}\b", re.I).match(raw_trim):
        return None
    m = (
        _fp_re(r"google\s+(.+)", re.I).fullmatch(raw_trim)
        or _fp_re(r"search\s+(?:the\s+web|online|google|duckduckgo)\s+for\s+(.+)", re.I).fullmatch(raw_trim)
        or _fp_re(r"search\s+for\s+(.+)", re.I).fullmatch(raw_trim)
    )
    if not m:
        return None
    q = m.group(1).strip()
    if not q or len(q.split()) > 12:
        return None
    if _fp_re(rf"\bin\s+(?:the\s+|my\s+|this\s+)?{_WEB_SEARCH_LOCAL_TARGETS}\b", re.I).search(q):
        return None
    if q.lower().startswith(("in ", "through ")):
        return None
    return {"query": q}


def _fp_match_open_url_explicit(raw_trim):
    """Match explicit `open https://...` or `open domain.tld[/path]` (web TLDs only)."""
    import re
    if ("//" not in raw_trim and "." not in raw_trim) or _fp_has_self_correction(raw_trim):
        return None
    low = raw_trim.lower()
    if not (low.startswith("open ") or low.startswith("go to ")):
        return None
    m_http = _fp_re(r"(?:open|go\s+to)\s+(https?://[^\s]+)", re.I).fullmatch(raw_trim)
    if m_http:
        return {"url": m_http.group(1).strip()}
    m_dom = _fp_re(
        rf"(?:open|go\s+to)\s+((?:www\.)?[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?)*\.(?:{_WEB_TLDS})(?:/[^\s]*)?)",
        re.I,
    ).fullmatch(raw_trim)
    if m_dom:
        dom = m_dom.group(1).strip()
        return {"url": dom if dom.lower().startswith(("http://", "https://")) else f"https://{dom}"}
    return None


def _fp_match_open_url_known(phrase):
    """Match bare known website names (`open youtube`, `open reddit`, `open hacker news`) after apps/folders."""
    if phrase.startswith("open "):
        site = phrase[5:].strip()
    elif phrase.startswith("go to "):
        site = phrase[6:].strip()
    else:
        return None
    if site in _FAST_PATH_KNOWN_URLS:
        return {"url": _FAST_PATH_KNOWN_URLS[site]}
    return None


def _fp_is_safe_chain_call(route_name, args):
    if route_name in _FAST_PATH_CHAIN_FORBIDDEN_ROUTES:
        return False
    if route_name == "window" and (args or {}).get("action") == "close":
        return False
    if route_name == "windows" and (args or {}).get("op") == "close":
        return False
    if route_name == "desktop" and (args or {}).get("target") == "idle":
        return False
    if route_name == "system_action" and (args or {}).get("kind") in ("sleep", "restart", "capture"):
        return False
    return True


def _fp_match_imperative(cfg, routes, raw_trim, phrase, *, has_running_tasks=None, allow_payload=True):
    """Stage 2: Imperative command & slot grammar with strict false-positive guardrails."""
    import re
    words = phrase.split()
    if not words:
        return None
    if words[0] in _FAST_PATH_QUESTION_HEADS and not phrase.startswith("do not disturb"):
        return None

    # Payload routes that explicitly allow `and` inside their body (`reminder`, `web_search`).
    if allow_payload:
        first_w = words[0]
        if "reminder" in routes and first_w in ("remind", "set") and "remind" in phrase:
            rem_hit = _fp_match_reminder(raw_trim)
            if rem_hit is not None:
                return [("reminder", rem_hit)]
            if _fp_re(r"^(?:remind\s+me|set\s+(?:a\s+)?reminder)\b", re.I).match(raw_trim):
                return None
        if "web_search" in routes and first_w in ("google", "search"):
            if _fp_re(r"^(?:google|search\s+(?:for|(?:the\s+web|online|google|duckduckgo)\s+for))\b", re.I).match(raw_trim):
                ws_hit = _fp_match_web_search(raw_trim)
                if ws_hit is not None:
                    return [("web_search", ws_hit)]
                return None

    is_prefixed_payload = bool(
        allow_payload
        and words[0] in ("take", "note", "set")
        and _fp_re(r"^(?:take\s+a\s+note|note|set\s+(?:a\s+)?timer)\b", re.I).match(raw_trim)
    )
    max_words = 14 if is_prefixed_payload else 7
    if len(words) > max_words or len(raw_trim.split()) > max_words:
        return None
    if any(w in _FAST_PATH_CONJUNCTIONS for w in words):
        return None

    # 1. Core exact lookup tables & slot matchers (voice, media, volume, workspace, cancel, gratitude/noise, undo).
    if phrase in _FAST_PATH_GRATITUDE_NOISE and "ignore" in routes:
        return [("ignore", {})]
    if phrase in _FAST_PATH_UNDO and _internal_route_enabled(cfg, routes, "undo"):
        return [("undo", {"scope": "last"})]
    if phrase in _FAST_PATH_VOICE and "voice" in routes:
        return [("voice", dict(_FAST_PATH_VOICE[phrase]))]
    if phrase in _FAST_PATH_MEDIA and "media" in routes:
        return [("media", {"action": _FAST_PATH_MEDIA[phrase]})]
    if "volume" in routes:
        vol_hit = _fp_match_volume_slots(raw_trim, phrase)
        if vol_hit is not None:
            return [("volume", vol_hit)]
    if "workspace" in routes and ("workspace" in phrase or "desktop" in phrase):
        m_ws = _fp_re(r"(?:(?:go to|switch to|move to)\s+)?(?:workspace|desktop)\s+([a-z0-9]+)").fullmatch(phrase)
        if m_ws and m_ws.group(1) in _FAST_PATH_NUMBERS:
            return [("workspace", {"number": _FAST_PATH_NUMBERS[m_ws.group(1)]})]
    if phrase in _FAST_PATH_CANCEL:
        if has_running_tasks is None:
            try:
                running = bool(tasks_snapshot()) if os.path.isdir(RUN) else False
            except OSError:
                running = False
        else:
            running = bool(has_running_tasks)
        if running and "task" in routes:
            return [("task", {"op": "cancel"})]
        if not running and "ignore" in routes:
            return [("ignore", {})]

    # 2. Window, nightlight, lock, system_action, screenshot, stay, talkback, wake_word, barge_in, fast_path, memory, watch, clipboard, model.
    if phrase in _FAST_PATH_WINDOW and "window" in routes:
        return [("window", {"action": _FAST_PATH_WINDOW[phrase]})]
    if phrase in _FAST_PATH_NIGHTLIGHT and "nightlight" in routes:
        return [("nightlight", {"state": _FAST_PATH_NIGHTLIGHT[phrase]})]
    if phrase in _FAST_PATH_LOCK and "lock" in routes:
        return [("lock", {})]
    if _internal_route_enabled(cfg, routes, "system_action"):
        sa_hit = _fp_match_system_action(raw_trim, phrase)
        if sa_hit is not None:
            return [("system_action", sa_hit)]
    if phrase in _FAST_PATH_SCREENSHOT and "screenshot" in routes:
        return [("screenshot", {"what": _FAST_PATH_SCREENSHOT[phrase]})]
    if "stay" in routes:
        raw_apos = raw_trim.replace("’", "'").lower()
        if raw_apos == "that's all":
            return [("stay", {"state": "off"})]
        if phrase in _FAST_PATH_STAY:
            return [("stay", {"state": _FAST_PATH_STAY[phrase]})]
    if phrase in _FAST_PATH_TALKBACK and "talkback" in routes:
        return [("talkback", {"state": _FAST_PATH_TALKBACK[phrase]})]
    if "dictation" in routes and "dictation" in phrase:
        if phrase in _FAST_PATH_DICTATION:
            return [("dictation", dict(_FAST_PATH_DICTATION[phrase]))]
        m_dp = _fp_re(
            r"(?:set\s+)?clean\s+dictation\s+profile\s+(?:to\s+)?(auto|code|chat|email|prose)",
        ).fullmatch(phrase)
        if m_dp:
            return [("dictation", {"op": "profile", "value": m_dp.group(1)})]
        m_dm = _fp_re(
            r"(?:set\s+)?clean\s+dictation\s+mode\s+(?:to\s+)?(auto|llm|rules|local\s+rules)",
        ).fullmatch(phrase)
        if m_dm:
            return [("dictation", {"op": "mode", "value": m_dm.group(1).replace(" ", "_")})]
    if phrase in _FAST_PATH_WAKE_WORD and "wake_word" in routes:
        return [("wake_word", {"state": _FAST_PATH_WAKE_WORD[phrase]})]
    if phrase in _FAST_PATH_BARGE_IN and "barge_in" in routes:
        return [("barge_in", {"state": _FAST_PATH_BARGE_IN[phrase]})]
    if phrase in _FAST_PATH_FAST_PATH and "fast_path" in routes:
        return [("fast_path", {"state": _FAST_PATH_FAST_PATH[phrase]})]
    if phrase in _FAST_PATH_MEMORY_STATUS and "memory" in routes:
        return [("memory", {"op": "status"})]
    if phrase in _FAST_PATH_WATCH_LIST and "watch" in routes:
        return [("watch", {"op": "list"})]
    if phrase in _FAST_PATH_CLIPBOARD and "clipboard" in routes:
        return [("clipboard", dict(_FAST_PATH_CLIPBOARD[phrase]))]
    if phrase in _FAST_PATH_MODEL and "model" in routes:
        return [("model", dict(_FAST_PATH_MODEL[phrase]))]

    # 3. Device hardware controls & desktop/Fogg UI panels (before open_app & windows).
    if "device" in routes:
        if phrase in _FAST_PATH_DEVICE:
            return [("device", dict(_FAST_PATH_DEVICE[phrase]))]
        if "brightness" in phrase or "brighter" in phrase or "dimmer" in phrase:
            m_br_up = _fp_re(
                r"(?:(?:turn|raise|increase)\s+(?:the\s+)?)?brightness\s+up\s+(?:by\s+)?(\d{1,3})\s*(?:%|percent)?",
                re.I,
            ).fullmatch(raw_trim) or _fp_re(
                r"(?:brighter|(?:turn\s+up|increase)\s+(?:the\s+)?brightness)\s+(?:by\s+)?(\d{1,3})\s*(?:%|percent)?",
                re.I,
            ).fullmatch(raw_trim)
            if m_br_up:
                pct = int(m_br_up.group(1))
                if 1 <= pct <= 100:
                    return [("device", {"control": "brightness", "action": "up", "target": f"{pct}%"})]
            m_br_dn = _fp_re(
                r"(?:(?:turn|lower|decrease)\s+(?:the\s+)?)?brightness\s+down\s+(?:by\s+)?(\d{1,3})\s*(?:%|percent)?",
                re.I,
            ).fullmatch(raw_trim) or _fp_re(
                r"(?:dimmer|(?:turn\s+down|lower|decrease)\s+(?:the\s+)?brightness)\s+(?:by\s+)?(\d{1,3})\s*(?:%|percent)?",
                re.I,
            ).fullmatch(raw_trim)
            if m_br_dn:
                pct = int(m_br_dn.group(1))
                if 1 <= pct <= 100:
                    return [("device", {"control": "brightness", "action": "down", "target": f"{pct}%"})]
            m_br = _fp_re(r"(?:set\s+)?brightness(?:\s+to)?\s+(\d{1,3})\s*(?:%|percent)?", re.I).fullmatch(raw_trim)
            if m_br:
                pct = int(m_br.group(1))
                if 1 <= pct <= 100:
                    return [("device", {"control": "brightness", "action": "set", "target": f"{pct}%"})]

    # 4. Background task controls (before open_app & windows).
    if "task" in routes and "task" in phrase:
        if phrase in _FAST_PATH_TASK_LIST:
            return [("task", {"op": "list"})]
        if phrase in _FAST_PATH_TASK_CANCEL_ALL:
            return [("task", {"op": "cancel", "target": "all"})]
        m_tc = _fp_re(r"(?:cancel|stop|abort)\s+task\s+([a-z0-9]+)").fullmatch(phrase)
        if m_tc:
            tok = m_tc.group(1)
            if tok == "all":
                return [("task", {"op": "cancel", "target": "all"})]
            tnum = _fp_task_num(tok)
            if tnum:
                return [("task", {"op": "cancel", "target": tnum})]
        m_tf = _fp_re(r"(?:switch to|focus|back to)\s+task\s+([a-z0-9]+)").fullmatch(phrase)
        if m_tf:
            tnum = _fp_task_num(m_tf.group(1))
            if tnum:
                return [("task", {"op": "focus", "target": tnum})]
        m_to = _fp_re(r"open\s+task\s+([a-z0-9]+)(?:\s+in\s+t3(?:\s+code)?)?").fullmatch(phrase)
        if m_to:
            tnum = _fp_task_num(m_to.group(1))
            if tnum:
                return [("task", {"op": "open", "target": tnum})]

    # 5. Timers (duration validated via parse_duration_s, extracted from pre-stripped raw).
    if "timer" in routes and "timer" in phrase:
        if phrase in _FAST_PATH_TIMER_STATUS:
            return [("timer", {"op": "status"})]
        if phrase in _FAST_PATH_TIMER_CANCEL:
            return [("timer", {"op": "cancel"})]
        if phrase in _FAST_PATH_TIMER_CANCEL_ALL:
            return [("timer", {"op": "cancel", "label": "all"})]
        if allow_payload:
            m_tl = _fp_re(r"set\s+(?:a\s+)?timer\s+(?:for\s+)?(.+?)\s+for\s+(.+)", re.I).fullmatch(raw_trim)
            if m_tl:
                dur = _fp_validate_timer_duration(m_tl.group(1))
                lbl = m_tl.group(2).strip()
                if dur and lbl:
                    return [("timer", {"op": "start", "duration": dur, "label": lbl})]
            m_ts = _fp_re(r"set\s+(?:a\s+)?timer\s+(?:for\s+)?(.+)", re.I).fullmatch(raw_trim)
            if m_ts:
                dur = _fp_validate_timer_duration(m_ts.group(1))
                if dur:
                    return [("timer", {"op": "start", "duration": dur})]
            m_td = _fp_re(r"(.+?)\s+timer", re.I).fullmatch(raw_trim)
            if m_td:
                dur = _fp_validate_timer_duration(m_td.group(1))
                if dur:
                    return [("timer", {"op": "start", "duration": dur})]

    # 6. Notes (payload extracted from pre-stripped raw to preserve IPs, %, contractions).
    if "notes" in routes and "note" in phrase:
        if phrase in _FAST_PATH_NOTES_LIST:
            return [("notes", {"op": "list"})]
        if phrase in _FAST_PATH_NOTES_DELETE_LAST:
            return [("notes", {"op": "delete", "query": "last"})]
        if allow_payload and not _fp_has_self_correction(raw_trim):
            m_note = _fp_re(r"^(?:take\s+a\s+note|note)\s*[:,;-]?\s+(.+)$", re.I).match(raw_trim)
            if m_note:
                body = m_note.group(1).strip()
                if body:
                    return [("notes", {"op": "add", "text": body})]

    # 7. Native Omarchy desktop controls (themes, wallpapers, fonts, bar, toggles; never bare CSS terms).
    if "desktop" in routes:
        dk_hit = _fp_match_desktop(raw_trim, phrase)
        if dk_hit is not None:
            return [("desktop", dk_hit)]

    # 8. Windows (list, move to workspace, focus live window or exact installed app).
    if "windows" in routes and ("window" in phrase or phrase.startswith(("switch to ", "focus "))):
        if phrase in _FAST_PATH_WINDOWS_LIST:
            return [("windows", {"op": "list"})]
        m_wm = _fp_re(r"move\s+(?:this\s+)?window\s+to\s+(?:workspace|desktop)\s+([a-z0-9]+)").fullmatch(phrase)
        if m_wm and m_wm.group(1) in _FAST_PATH_NUMBERS:
            return [("windows", {"op": "move", "workspace": _FAST_PATH_NUMBERS[m_wm.group(1)]})]
        m_wf = _fp_re(r"(?:switch\s+to|focus)\s+(.+)", re.I).fullmatch(raw_trim)
        if m_wf:
            cand = m_wf.group(1).strip()
            cand_low = cand.lower()
            if cand and not cand_low.startswith(("on ", "a ", "an ", "the ", "this ", "that ", "my ")):
                clients = []
                if "_hypr_clients" in globals() and callable(_hypr_clients):
                    try:
                        clients = _hypr_clients()
                    except Exception:
                        clients = []
                if _fp_match_live_window(clients, cand):
                    return [("windows", {"op": "focus", "query": cand})]
                app = _fp_match_desktop_app(desktop_apps(), cand, allow_prefix=False)
                if app is not None:
                    return [("windows", {"op": "focus", "query": app["name"]})]

    # 8b. Click-through HUD overlay tweaks (`hide the map`, `fade the hud`, `zoom in on the map`).
    if "_fp_match_hud" in globals():
        hud_hit = _fp_match_hud(cfg, phrase, raw_trim)
        if hud_hit is not None:
            return [("hud", hud_hit)]

    # 8c. Fogg overlay design switching (`use silk ribbon`, `switch to nestled cradle`, `next overlay style`).
    style_hit = _fp_match_overlay_style(phrase)
    if style_hit is not None:
        return [("overlay_style", style_hit)]

    # 9. Explicit URLs / domains (`open https://...`, `open github.com`).
    if "open_url" in routes:
        url_hit = _fp_match_open_url_explicit(raw_trim)
        if url_hit is not None:
            return [("open_url", url_hit)]

    # 10. Explicit folder commands (`open the videos folder`, `open ~/Videos`, `open current folder`).
    if "open_folder" in routes:
        folder_hit = _fp_match_folder_explicit(raw_trim)
        if folder_hit is not None:
            return [("open_folder", {"path": folder_hit})]

    # 11. Installed desktop apps (exact or unambiguous prefix match only; strict exclusions).
    if "open_app" in routes:
        m_app = re.fullmatch(r"(?:open|launch|start)\s+(.+)", raw_trim, flags=re.I)
        if m_app:
            cand = m_app.group(1).strip()
            cand_low = cand.lower()
            if (
                cand
                and cand_low not in _FAST_PATH_OPEN_APP_EXCLUDE
                and not cand_low.startswith(_FAST_PATH_OPEN_APP_BAD_PREFIXES)
                and "://" not in cand_low
                and "www." not in cand_low
                and " in " not in cand_low
            ):
                app = _fp_match_desktop_app(desktop_apps(), cand, allow_prefix=True)
                if app is not None:
                    return [("open_app", {"name": app["name"]})]

    # 12. Bare user folders (`open downloads`, `open my videos`, `open work/fogg`) when no app matched.
    if "open_folder" in routes:
        bare_folder = _fp_match_folder_bare(raw_trim)
        if bare_folder is not None:
            return [("open_folder", {"path": bare_folder})]

    # 13. Bare known websites (`open youtube`, `open reddit`, `open hacker news`) when no app/folder matched.
    if "open_url" in routes:
        known_url = _fp_match_open_url_known(phrase)
        if known_url is not None:
            return [("open_url", known_url)]

    return None


def _fp_match_chain(cfg, routes, raw_trim, phrase, *, has_running_tasks=None):
    """Safe 2-clause chaining on a single `and`/`then` (<=10 words total, non-destructive/non-payload/non-query)."""
    import re
    if " and " not in phrase and " then " not in phrase:
        return None
    words = phrase.split()
    if len(words) < 3 or len(words) > 10:
        return None
    if any(w in _FAST_PATH_NON_CHAIN_CONJUNCTIONS for w in words):
        return None
    parts = _fp_re(r"\s+(?:and|then)\s+", re.I).split(raw_trim)
    if len(parts) != 2:
        return None
    left_raw, right_raw = parts[0].strip().rstrip(",;"), parts[1].strip().lstrip(",;")
    if not left_raw or not right_raw:
        return None
    _, left_ph = _fp_normalize(left_raw)
    _, right_ph = _fp_normalize(right_raw)
    if not left_ph or not right_ph:
        return None
    c1 = _fp_match_imperative(cfg, routes, left_raw, left_ph, has_running_tasks=has_running_tasks, allow_payload=False)
    if not c1 or len(c1) != 1 or not _fp_is_safe_chain_call(c1[0][0], c1[0][1]):
        return None
    c2 = _fp_match_imperative(cfg, routes, right_raw, right_ph, has_running_tasks=has_running_tasks, allow_payload=False)
    if not c2 or len(c2) != 1 or not _fp_is_safe_chain_call(c2[0][0], c2[0][1]):
        return None
    return [c1[0], c2[0]]


# -------------------------------------------------- declarative [aliases] --

def _fp_match_alias(cfg, routes, phrase, *, has_running_tasks=None):
    """Expand declarative `[aliases]` macros (depth=1, max 5 steps, no recursion).

    Returns `(calls, fp_meta)` or `None`. On invalid step, returns `local_query(kind="alias_error")`.
    """
    aliases = cfg.get("aliases") if isinstance(cfg, dict) else None
    if not isinstance(aliases, dict) or not aliases or not phrase:
        return None
    matched_name = None
    matched_val = None
    for k, v in aliases.items():
        _, kn = _fp_normalize(str(k))
        if kn == phrase:
            matched_name = str(k).strip()
            matched_val = v
            break
    if matched_name is None:
        return None
    if isinstance(matched_val, str):
        steps = [matched_val.strip()] if matched_val.strip() else []
    elif isinstance(matched_val, (list, tuple)):
        steps = [str(s).strip() for s in matched_val if str(s).strip()]
    else:
        steps = []
    meta = {"route_via": "alias", "alias_name": matched_name}
    if not steps or len(steps) > 5:
        err = "empty alias" if not steps else "too many steps (max 5)"
        return [("local_query", {"kind": "alias_error", "target": matched_name, "expr": err})], meta
    expanded = []
    for step in steps:
        sub_calls, _ = match_local_fast_path_ex(
            cfg, routes, step, has_running_tasks=has_running_tasks,
            _allow_alias=False, _allow_semantic=False,
        )
        if not sub_calls:
            return [("local_query", {"kind": "alias_error", "target": matched_name, "expr": step})], meta
        expanded.extend(sub_calls)
    return expanded, meta


# ------------------------------------ Tier 1.5 local stdlib semantic router --

_SEMANTIC_CODE_CSS_BLOCKLIST = frozenset((
    "css", "html", "react", "python", "rust", "javascript", "typescript", "golang",
    "sql", "git", "commit", "branch", "merge", "rebase", "pr", "diff", "repo",
    "repository", "code", "codebase", "function", "method", "variable", "class",
    "struct", "closure", "decorator", "decorators", "refactor", "compile", "build",
    "failed", "error", "exception", "traceback", "bug", "test", "tests", "pytest",
    "unittest", "vscode", "neovim", "nvim", "vim", "terminal", "shell", "bash",
    "border", "radius", "gap", "opacity", "blur", "padding", "margin", "flexbox",
    "grid", "navbar", "sidebar", "modal", "card", "div", "span", "monospace",
    "sphere", "algorithm", "regex", "json", "toml", "yaml", "docker", "kube",
    "file", "files", "wrote", "explain", "crash", "crashed", "freeze", "froze",
    "log", "logs", "journal", "lock", "sleep", "suspend", "shutdown", "reboot",
    "delete", "remove", "close", "kill", "abort", "cancel", "restart",
))

_SEMANTIC_READONLY_INTENTS = frozenset((
    "model:status", "voice:status", "task:list",
    "lq:time", "lq:date", "lq:battery", "lq:now_playing",
    "lq:status:volume", "lq:status:brightness", "lq:status:wifi",
    "lq:status:ram", "lq:status:disk", "lq:status:ip",
    "lq:status:bluetooth", "lq:status:dnd", "lq:status:nightlight",
    "lq:status:power_profile", "weather",
))

_SEMANTIC_ABS_THRESHOLD = 0.62
_SEMANTIC_MIN_MARGIN = 0.10
_SEMANTIC_INDEX = None

_SEMANTIC_EXEMPLARS = (
    # Read-only status & queries
    ("model:status", "what ai model is running"),
    ("model:status", "which ai are you using right now"),
    ("model:status", "tell me what model you are running on"),
    ("model:status", "what backend llm is active"),
    ("voice:status", "are you muted or something"),
    ("voice:status", "are you muted or something why cant i hear you"),
    ("voice:status", "why cant i hear you speaking"),
    ("voice:status", "why arent you speaking aloud"),
    ("voice:status", "is your voice turned off right now"),
    ("voice:status", "are you silent right now"),
    ("task:list", "how long do you think its going to take"),
    ("task:list", "how long will this task take"),
    ("task:list", "are you fixing this right now"),
    ("task:list", "are you still working on that task"),
    ("task:list", "is my background task still going"),
    ("task:list", "any background tasks still running"),
    ("task:list", "whats the progress on my task"),
    ("lq:time", "got the current time for me"),
    ("lq:time", "what hour is it right now"),
    ("lq:time", "whats the clock say"),
    ("lq:date", "what day of the month is it"),
    ("lq:date", "tell me todays calendar date"),
    ("lq:battery", "how much juice is left"),
    ("lq:battery", "is my battery almost dead"),
    ("lq:battery", "how much charge do i have left"),
    ("lq:battery", "is the power adapter plugged in"),
    ("lq:now_playing", "who sings this song"),
    ("lq:now_playing", "what artist is playing right now"),
    ("lq:now_playing", "name of the current song playing"),
    ("lq:now_playing", "whats playing on spotify right now"),
    ("lq:status:volume", "how loud is my speaker right now"),
    ("lq:status:volume", "tell me the speaker audio level"),
    ("lq:status:brightness", "how bright is my display right now"),
    ("lq:status:wifi", "am i online on wifi right now"),
    ("lq:status:wifi", "what wireless network am i connected to"),
    ("lq:status:ram", "how much system memory is left"),
    ("lq:status:disk", "how much free storage space do i have"),
    ("lq:status:ip", "what is my machine ip address"),
    ("lq:status:bluetooth", "is bluetooth currently enabled"),
    ("lq:status:dnd", "are notifications silenced right now"),
    ("lq:status:nightlight", "is the blue light filter enabled"),
    ("lq:status:power_profile", "what performance profile am i on"),
    ("weather", "hows it looking outside right now"),
    ("weather", "whats it like outside right now"),
    ("weather", "is it chilly outside right now"),
    # Safe reversible controls
    ("volume:up", "its way too quiet in here"),
    ("volume:up", "i can barely hear this audio"),
    ("volume:up", "crank the audio up a bit"),
    ("volume:up", "boost the speaker volume"),
    ("volume:up", "make the audio louder"),
    ("volume:down", "its way too loud right now"),
    ("volume:down", "my ears are hurting turn it down"),
    ("volume:down", "bring the audio level down"),
    ("volume:down", "make the sound a bit quieter"),
    ("volume:down", "lower the speaker audio"),
    ("volume:mute", "kill the sound right now"),
    ("volume:mute", "silence the speaker audio"),
    ("volume:mute", "shut off the audio output"),
    ("media:play_pause", "stop the music playback"),
    ("media:play_pause", "pause the music playback"),
    ("media:play_pause", "resume music playback"),
    ("media:play_pause", "unpause the music playback"),
    ("media:next", "play the next song"),
    ("media:next", "jump to the next track"),
    ("media:next", "skip to the next song"),
    ("media:previous", "go back to the previous song"),
    ("media:previous", "play the previous track again"),
    ("media:previous", "replay the last song"),
    ("device:brightness:up", "my screen is too dark"),
    ("device:brightness:up", "make the screen brighter"),
    ("device:brightness:up", "turn up display brightness"),
    ("device:brightness:down", "my screen is blinding me"),
    ("device:brightness:down", "the screen is too bright"),
    ("device:brightness:down", "make the display dimmer"),
    ("device:brightness:down", "tone down the screen brightness"),
    ("device:mic:off", "cut my microphone"),
    ("device:mic:off", "silence my microphone"),
    ("device:mic:on", "turn my microphone back on"),
    ("device:mic:on", "unmute my microphone now"),
    ("device:dnd:on", "silence all notifications"),
    ("device:dnd:on", "stop incoming notifications"),
    ("device:dnd:on", "block desktop notifications"),
    ("device:dnd:off", "resume desktop notifications"),
    ("device:dnd:off", "allow incoming notifications"),
    ("device:settings:panel", "open fogg preferences"),
    ("device:settings:panel", "show fogg configuration settings"),
    ("device:history:panel", "show my conversation history"),
    ("device:history:panel", "show past fogg chats"),
    ("device:history:panel", "open previous replies history"),
    ("nightlight:toggle", "warm up the screen colors"),
    ("nightlight:toggle", "toggle blue light filter"),
    ("nightlight:toggle", "make the screen warmer"),
    ("desktop:wallpaper:next", "give me a new desktop background"),
    ("desktop:wallpaper:next", "switch to another desktop wallpaper"),
    ("desktop:wallpaper:next", "fresh desktop background image"),
    ("desktop:theme:next", "try another desktop theme"),
    ("desktop:theme:next", "cycle to the next desktop theme"),
    ("stay:on", "keep the microphone open"),
    ("stay:on", "dont stop listening to me"),
    ("stay:off", "you can stop listening now"),
    ("stay:off", "im done talking for now"),
    ("talkback:on", "turn on talkback listening"),
    ("talkback:off", "turn off talkback listening"),
    ("wake_word:on", "enable hands free wake word"),
    ("wake_word:off", "disable hands free wake word"),
    # Live-grounded category-to-app & wrapped known-site
    ("cat_app:recorder", "start the video recording software"),
    ("cat_app:recorder", "open the screen recorder app"),
    ("cat_app:recorder", "launch video recording software"),
    ("cat_app:recorder", "open screen recording software"),
    ("cat_app:notes", "open my markdown notes app"),
    ("cat_app:notes", "launch my notes application"),
    ("wrapped_site", "just to open a browser tab on github"),
    ("wrapped_site", "open a browser tab on youtube"),
    ("wrapped_site", "open a new tab on reddit"),
    ("wrapped_site", "pull up github in the browser"),
    ("wrapped_site", "bring up hacker news in the browser"),
    ("wrapped_site", "take me to wikipedia in the browser"),
    # Explicit __oos__ negative anchor class (chat / open-ended / non-fast-path)
    ("__oos__", "tell me a joke please"),
    ("__oos__", "what do you think about this idea"),
    ("__oos__", "can you help me brainstorm names"),
    ("__oos__", "write a short email to my boss"),
    ("__oos__", "summarize what we talked about earlier"),
    ("__oos__", "that sounds really interesting to me"),
    ("__oos__", "i have the text highlighted right here"),
    ("__oos__", "why is firefox running so slow today"),
    ("__oos__", "how do i take a screenshot on linux"),
    ("__oos__", "will it rain tomorrow afternoon"),
    ("__oos__", "where did my terminal window go"),
    ("__oos__", "when does my meeting start today"),
    ("__oos__", "who invented the steam engine"),
    ("__oos__", "what is the capital of australia"),
    ("__oos__", "can you translate this sentence to french"),
    ("__oos__", "how many planets are in the solar system"),
    ("__oos__", "compare these two options for me"),
    ("__oos__", "give me a quick recipe for pasta"),
    ("__oos__", "yes go ahead and do that"),
    ("__oos__", "no wait never mind about that"),
    ("__oos__", "open a new chrome window for work"),
    ("__oos__", "can you refresh the window for me"),
    ("__oos__", "why did the application freeze just now"),
    ("__oos__", "screenshot or screen recording which is better"),
    ("__oos__", "open fogg right now"),
    ("__oos__", "open google in browser"),
    ("__oos__", "open this file please"),
)


def _sem_features(phrase):
    """Extract weighted word unigram + bigram + char(3,4)-ngram TF dict."""
    words = phrase.split()
    feats = {}
    for w in words:
        k = "w:" + w
        feats[k] = feats.get(k, 0.0) + 1.5
    for i in range(len(words) - 1):
        k = "b:" + words[i] + "_" + words[i + 1]
        feats[k] = feats.get(k, 0.0) + 1.3
    for w in words:
        if len(w) >= 3:
            padded = f"^{w}$"
            for n in (3, 4):
                if len(padded) >= n:
                    for j in range(len(padded) - n + 1):
                        k = "c:" + padded[j:j + n]
                        feats[k] = feats.get(k, 0.0) + 0.5
    return feats


def _get_semantic_index():
    """Lazily build and cache the pure-Python stdlib inverted-index TF-IDF table."""
    global _SEMANTIC_INDEX
    if _SEMANTIC_INDEX is not None:
        return _SEMANTIC_INDEX
    import math
    n_docs = len(_SEMANTIC_EXEMPLARS)
    raw_docs = []
    df = {}
    for intent, text in _SEMANTIC_EXEMPLARS:
        f = _sem_features(text)
        raw_docs.append((intent, f))
        for k in f:
            df[k] = df.get(k, 0) + 1
    idf = {k: math.log((n_docs + 1.0) / (c + 1.0)) + 1.0 for k, c in df.items()}
    inv = {}
    intents = []
    for idx, (intent, f) in enumerate(raw_docs):
        intents.append(intent)
        norm_sq = 0.0
        weighted = {}
        for k, tf in f.items():
            w = tf * idf[k]
            weighted[k] = w
            norm_sq += w * w
        inv_norm = 1.0 / math.sqrt(norm_sq) if norm_sq > 0.0 else 0.0
        for k, w in weighted.items():
            inv.setdefault(k, []).append((idx, w * inv_norm))
    _SEMANTIC_INDEX = (idf, inv, tuple(intents))
    return _SEMANTIC_INDEX


def _sem_resolve_intent(cfg, routes, intent, raw_trim, phrase, *, has_running_tasks=None):
    """Map an allowlisted Tier 1.5 semantic intent to concrete `[(route, args)]` or None."""
    if intent == "model:status":
        return [("model", {"op": "status"})] if "model" in routes else None
    if intent == "voice:status":
        return [("voice", {"state": "status"})] if "voice" in routes else None
    if intent == "task:list":
        if "task" not in routes:
            return None
        # Implicit progress questions ("how long will it take?", "are you fixing this?")
        # only route to `task:list` when a background task is actually running or "task" is named.
        if "task" not in phrase:
            if has_running_tasks is None:
                try:
                    running = bool(tasks_snapshot()) if os.path.isdir(RUN) else False
                except OSError:
                    running = False
            else:
                running = bool(has_running_tasks)
            if not running:
                return None
        return [("task", {"op": "list"})]
    if intent == "weather":
        if "web_answer" not in routes or not web_enabled(cfg):
            return None
        if set(phrase.split()) & _FAST_PATH_WEATHER_EXCLUDE:
            return None
        return [("web_answer", {"kind": "weather", "query": raw_trim})]
    if intent.startswith("lq:"):
        if not _local_query_enabled(cfg, routes):
            return None
        sub = intent[3:]
        if sub.startswith("status:"):
            return [("local_query", {"kind": "system_status", "target": sub[7:]})]
        return [("local_query", {"kind": sub})]
    if intent.startswith("volume:"):
        return [("volume", {"change": intent.split(":", 1)[1]})] if "volume" in routes else None
    if intent.startswith("media:"):
        return [("media", {"action": intent.split(":", 1)[1]})] if "media" in routes else None
    if intent.startswith("device:"):
        if "device" not in routes:
            return None
        _, ctrl, act = intent.split(":", 2)
        return [("device", {"control": ctrl, "action": act})]
    if intent == "nightlight:toggle":
        return [("nightlight", {"state": "toggle"})] if "nightlight" in routes else None
    if intent == "desktop:wallpaper:next":
        return [("desktop", {"target": "wallpaper", "op": "next"})] if "desktop" in routes else None
    if intent == "desktop:theme:next":
        return [("desktop", {"target": "theme", "op": "next"})] if "desktop" in routes else None
    if intent.startswith("stay:"):
        return [("stay", {"state": intent.split(":", 1)[1]})] if "stay" in routes else None
    if intent.startswith("talkback:"):
        return [("talkback", {"state": intent.split(":", 1)[1]})] if "talkback" in routes else None
    if intent.startswith("wake_word:"):
        return [("wake_word", {"state": intent.split(":", 1)[1]})] if "wake_word" in routes else None
    if intent == "cat_app:recorder":
        if "open_app" not in routes:
            return None
        apps = desktop_apps() or ()
        for a in apps:
            hay = " ".join((
                str(a.get("name") or ""),
                str(a.get("generic") or ""),
                str(a.get("extra") or ""),
                str(a.get("id") or ""),
            )).lower()
            if _fp_re(r"\b(?:obs|obsproject|recorder|screen\s+recorder|simplescreenrecorder)\b").search(hay):
                return [("open_app", {"name": a["name"]})]
        return None
    if intent == "cat_app:notes":
        if "open_app" not in routes:
            return None
        apps = desktop_apps() or ()
        for a in apps:
            hay = " ".join((
                str(a.get("name") or ""),
                str(a.get("generic") or ""),
                str(a.get("extra") or ""),
            )).lower()
            if "obsidian" in hay or "markdown" in hay:
                return [("open_app", {"name": a["name"]})]
        return None
    if intent == "wrapped_site":
        if "open_url" not in routes:
            return None
        for site, url in sorted(_FAST_PATH_KNOWN_URLS.items(), key=lambda kv: -len(kv[0])):
            if f" {site}" in f" {phrase}" and (f"{site} " in f"{phrase} "):
                return [("open_url", {"url": url})]
        return None
    return None


def _fp_match_semantic(cfg, routes, raw_trim, phrase, *, had_qmark=False, stripped_polite_q=False,
                       has_running_tasks=None):
    """Tier 1.5 local stdlib TF-IDF cosine router with dual-gate + `__oos__` negative anchors."""
    import math
    if not speech_settings(cfg).get("semantic_fast_path", True):
        return None
    words = phrase.split()
    if len(words) < 3 or len(words) > 12:
        return None
    if set(words) & _SEMANTIC_CODE_CSS_BLOCKLIST:
        return None
    if any(tok in raw_trim for tok in ("_", "()", "{}", "[]", "::", "->", "=>", "==", "!=", "/", "\\")):
        return None

    t0 = time.perf_counter()
    idf, inv, intents = _get_semantic_index()
    q_feats = _sem_features(phrase)
    q_norm_sq = 0.0
    q_w = {}
    for k, tf in q_feats.items():
        w_idf = idf.get(k)
        if w_idf is None:
            continue
        w = tf * w_idf
        q_w[k] = w
        q_norm_sq += w * w
    if q_norm_sq <= 0.0:
        return None
    q_inv = 1.0 / math.sqrt(q_norm_sq)

    doc_scores = {}
    for k, w in q_w.items():
        postings = inv.get(k)
        if not postings:
            continue
        qw = w * q_inv
        for doc_idx, dw in postings:
            doc_scores[doc_idx] = doc_scores.get(doc_idx, 0.0) + qw * dw

    if not doc_scores:
        return None
    intent_best = {}
    for doc_idx, sc in doc_scores.items():
        it = intents[doc_idx]
        if sc > intent_best.get(it, -1.0):
            intent_best[it] = sc
    ranked = sorted(intent_best.items(), key=lambda kv: kv[1], reverse=True)
    best_intent, best_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = best_score - second_score
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    if best_intent == "__oos__":
        return None
    if best_score < _SEMANTIC_ABS_THRESHOLD or margin < _SEMANTIC_MIN_MARGIN:
        return None
    if had_qmark and not stripped_polite_q and best_intent not in _SEMANTIC_READONLY_INTENTS:
        return None
    calls = _sem_resolve_intent(cfg, routes, best_intent, raw_trim, phrase, has_running_tasks=has_running_tasks)
    if not calls:
        return None
    return calls, {
        "route_via": "semantic",
        "semantic_ms": round(elapsed_ms, 2),
        "semantic_score": round(best_score, 3),
        "semantic_margin": round(margin, 3),
    }


def match_local_fast_path_ex(cfg, routes, heard, *, has_running_tasks=None,
                             _allow_alias=True, _allow_semantic=True):
    """Extended local fast-path router returning `(calls, fp_meta)` or `(None, None)`.

    `fp_meta` carries `route_via` (`"fast_path"` | `"alias"` | `"semantic"`) plus optional
    `alias_name`, `semantic_ms`, `semantic_score`, `semantic_margin`.
    """
    import re
    if not speech_settings(cfg).get("fast_path", True):
        return None, None
    raw = str(heard or "").strip()
    if not raw:
        return None, None
    raw_cmd, had_qmark = _fp_strip_wake(raw, cfg)
    raw_trim = _fp_re(r"[.!?;:]+$").sub("", raw_cmd).strip()
    if not raw_trim:
        return None, None
    words, phrase = _fp_normalize(raw_trim)
    if not words:
        return None, None
    core_raw, stripped_wrapper, stripped_polite_q = _fp_strip_polite(raw_trim)
    _, core_phrase = _fp_normalize(core_raw) if stripped_wrapper else ([], "")

    # Stage 1: Closed deterministic query allowlist (allowed even with `?` or question head).
    q_hit = _fp_match_stage1_query(cfg, routes, raw_trim, phrase, core_raw, core_phrase)
    if q_hit is not None:
        return q_hit, {"route_via": "fast_path"}

    # Declarative `[aliases]` macros (after Stage 1 queries, BEFORE Stage 2 built-ins; never on `?`).
    if _allow_alias and not had_qmark:
        for cand_ph in (phrase, core_phrase) if (stripped_wrapper and core_phrase) else (phrase,):
            al_hit = _fp_match_alias(cfg, routes, cand_ph, has_running_tasks=has_running_tasks)
            if al_hit is not None:
                return al_hit

    # Stage 2: Imperative command grammar (strict `?` guardrail unless a polite request wrapper was stripped).
    if not had_qmark or stripped_polite_q:
        if not had_qmark:
            imp_hit = _fp_match_imperative(cfg, routes, raw_trim, phrase, has_running_tasks=has_running_tasks)
            if imp_hit is not None:
                return imp_hit, {"route_via": "fast_path"}
        if stripped_wrapper and core_phrase:
            imp_core = _fp_match_imperative(cfg, routes, core_raw, core_phrase, has_running_tasks=has_running_tasks)
            if imp_core is not None:
                return imp_core, {"route_via": "fast_path"}

        # Safe 2-clause chaining (`and` / `then`).
        chain_raw, chain_ph = (core_raw, core_phrase) if (stripped_wrapper and core_phrase) else (raw_trim, phrase)
        chain_hit = _fp_match_chain(cfg, routes, chain_raw, chain_ph, has_running_tasks=has_running_tasks)
        if chain_hit is not None:
            return chain_hit, {"route_via": "fast_path"}

    # Tier 1.5: Local stdlib semantic router (strict allowlist + dual-gate + __oos__).
    if _allow_semantic:
        sem_hit = _fp_match_semantic(
            cfg, routes, raw_trim, phrase,
            had_qmark=had_qmark, stripped_polite_q=stripped_polite_q,
            has_running_tasks=has_running_tasks,
        )
        if sem_hit is not None:
            return sem_hit

    return None, None


def match_local_fast_path(cfg, routes, heard, *, has_running_tasks=None):
    """Deterministic <20ms, 0-token local router for unambiguous queries & commands.

    Returns `[(route_name, args), ...]` or `None` to fall through to the LLM router.
    """
    calls, _ = match_local_fast_path_ex(cfg, routes, heard, has_running_tasks=has_running_tasks)
    return calls


_ORIG_MATCH_LOCAL_FAST_PATH = match_local_fast_path


def _partial_has_dangling_tail(partial):
    """True when a streaming partial ends in trailing punctuation or a dangling connector."""
    s = str(partial or "").strip()
    if not s:
        return True
    if s.endswith((",", "...", "…", "-", "–", "—")):
        return True
    raw_trim = _fp_re(r"[.!?;:]+$").sub("", s).strip()
    words, _ = _fp_normalize(raw_trim)
    if not words:
        return True
    if words[-1] in _PARTIAL_DANGLING_TAIL:
        return True
    if len(words) == 1 and words[0] in _PARTIAL_PREFIX_ONLY:
        return True
    return False


def is_safe_partial_fast_path(cfg, routes, partial):
    """True when a streaming STT partial is safe for early fast-path commit.

    Blocks partials ending in dangling connectors (`and`, `then`, `to`, `in`, ...),
    prefix-only triggers (`set`, `open`, `google`, `search`, ...), gratitude/1-letter
    fillers, extendable payload/query routes, and NEVER invokes Tier 1.5 semantic matching.
    """
    s = str(partial or "").strip()
    if not s:
        return False
    if s.endswith((",", "...", "…", "-", "–", "—")):
        return False
    raw_cmd, _ = _fp_strip_wake(s, cfg)
    raw_trim = _fp_re(r"[.!?;:]+$").sub("", raw_cmd).strip()
    if not raw_trim:
        return False
    words, phrase = _fp_normalize(raw_trim)
    if not words:
        return False
    if words[-1] in _PARTIAL_DANGLING_TAIL:
        return False
    if len(words) == 1 and words[0] in _PARTIAL_PREFIX_ONLY:
        return False
    if phrase in _FAST_PATH_GRATITUDE_NOISE:
        return False
    core_raw, stripped, _ = _fp_strip_polite(raw_trim)
    if stripped:
        cwords, _ = _fp_normalize(core_raw)
        if not cwords or cwords[-1] in _PARTIAL_DANGLING_TAIL:
            return False
        if len(cwords) == 1 and cwords[0] in _PARTIAL_PREFIX_ONLY:
            return False
    if match_local_fast_path is _ORIG_MATCH_LOCAL_FAST_PATH:
        calls, _ = match_local_fast_path_ex(cfg, routes, s, _allow_semantic=False)
    else:
        calls = match_local_fast_path(cfg, routes, s)
    if not calls:
        return False
    for rname, rargs in calls:
        if rname in _PARTIAL_EXTENDABLE_ROUTES or rname == "undo":
            return False
        if rname == "notes" and (rargs or {}).get("op") == "add":
            return False
        if rname == "timer" and (rargs or {}).get("op") == "start":
            return False
        if rname == "system_action" and (rargs or {}).get("kind") in ("sleep", "restart"):
            return False
    return True


def fast_path_run(cfg, state="", dry=False):
    """Check or toggle Fogg's deterministic local command fast-path (`speech.fast_path`)."""
    st = str(state or "").strip().lower()
    cur = bool(speech_settings(cfg).get("fast_path", True))
    if not st or st in ("status", "check", "get", "show"):
        return _ans("Local fast-path is on." if cur else "Local fast-path is off.")
    if st in ("on", "true", "enable", "enabled", "yes"):
        want = True
    elif st in ("off", "false", "disable", "disabled", "no"):
        want = False
    elif st in ("toggle", "flip", "switch"):
        want = not cur
    else:
        raise Problem(f"Unknown fast-path setting: {state!r}. Use on, off, toggle, or status.")
    if dry:
        return _ans(f"Would turn local fast-path {'on' if want else 'off'}.")
    apply_setting("speech", "fast_path", want)
    if isinstance(cfg, dict):
        cfg.setdefault("speech", {})["fast_path"] = want
    return _ans("Local fast-path enabled." if want else "Local fast-path disabled.")


def decide(cfg, routes, heard, window, brain=None, history="", stop=None, on_delta=None,
           *, allow_fallback=True, bypass_cooldown=False, skip_fast_path=False):
    """Ask the model where `heard` goes. Returns ([(route name, args)], facts).
    `brain` is a prewarmed Claude handle (or `_DeferredBrain`) if one was started
    earlier; it is used up here either way. `history` is recent_exchanges(), for
    follow-ups. `stop`: see Claude.ask; TalkedOn is passed on. `on_delta`: optional
    callback receiving incremental text chunks as the model streams.
    When `skip_fast_path=True`, bypass `match_local_fast_path()` and go directly to
    the LLM router."""
    if not skip_fast_path:
        if match_local_fast_path is _ORIG_MATCH_LOCAL_FAST_PATH:
            fast_calls, fp_meta = match_local_fast_path_ex(cfg, routes, heard)
        else:
            fast_calls = match_local_fast_path(cfg, routes, heard)
            fp_meta = {"route_via": "fast_path"} if fast_calls is not None else None
        if fast_calls is not None:
            if isinstance(brain, _DeferredBrain):
                brain.close(wait=False)
            elif brain:
                brain.close()
            out_facts = {"fast_path": True, "model_ms": 0}
            if isinstance(fp_meta, dict):
                out_facts.update(fp_meta)
            return fast_calls, out_facts
    if isinstance(brain, _DeferredBrain):
        deferred = brain
        brain = deferred.take(wait_s=1.0, stop=stop)
        deferred.close(wait=False)
    facts, said, sys_prompt = {}, "", ""
    t0 = time.monotonic()
    try:
        client = model_client(cfg, allow_fallback=allow_fallback, bypass_cooldown=bypass_cooldown)
        sys_prompt = instructions(cfg, routes)
        said, more = client.route(
            sys_prompt,
            question(heard, window, history, cfg=cfg),
            brain=brain,
            stop=stop,
            on_delta=on_delta,
        )
        if stop and stop():
            raise TalkedOn()
        facts.update(more)
        used_prov = facts.get("provider") or client.provider
        if used_prov == "claude":
            _CLAUDE_ROUTER_POOL.maybe_refill(cfg, sys_prompt)
        elif used_prov == "antigravity":
            _providers()._AGY_ROUTER_POOL.maybe_refill(cfg, talked_on_cls=TalkedOn)
    except TalkedOn:
        if brain:
            brain.close()
        raise
    except Exception as e:  # not signed in, offline, timed out, refused: fall back below
        facts["model_error"] = f"{type(e).__name__}: {e}"[:200]
        fb_errs = getattr(e, "fogg_fallback_errors", None)
        if fb_errs:
            facts["fallback_errors"] = [f"{p}: {msg}" for p, msg in fb_errs]
    facts["model_ms"] = int((time.monotonic() - t0) * 1000)
    if brain:
        brain.close()
    calls = parse_reply(said, routes)
    if not calls:
        if said:
            facts["model_said"] = said[:200]
        # No route unless the config names one: fogg does not type what it was
        # told just because the model is away.
        fallback = cfg.get("fallback", {}).get("route", "")
        facts["fallback"] = True
        if fallback in routes:
            calls.append((fallback, {}))
    elif said and _calls_missing_required_args(calls, routes):
        facts["model_said"] = said[:240]
    return calls, facts


_ORIG_DECIDE = decide
