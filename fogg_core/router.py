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


def instructions(cfg, routes):
    """Everything the model is told before it hears a word."""
    bare = [name for name, route in routes.items() if not route.get("args")] or ["-"]
    parts = [cfg.get("model", {}).get("prompt", "").strip()]
    vocab_line = vocabulary_prompt_line(cfg)
    if vocab_line:
        parts.append(vocab_line)
    music_line = music_player_prompt_line(cfg)
    if music_line:
        parts.append(music_line)
    _append_core_behavior(parts)
    if "task" in routes:
        parts.append(
            "Background tasks: handle unrelated requests normally; "
            "'stop'/'cancel that'/'never mind' -> task(op='cancel'), status -> task(op='list')."
        )
    if self_improve_enabled(cfg):
        parts.append(SELF_IMPROVE_PROMPT)
        _append_learned_rules(cfg, parts)
    parts.append("Routes:\n" + route_menu(_compact_routes_for_prompt(routes), []))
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
    tour_ctx = active_orb_tour_context()
    return (f"{earlier}Now: {time.strftime('%A %d %B %Y, %H:%M')}\n{staying}{noted}{running_tasks}{active_mem}{tour_ctx}"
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


def provider_paused_info(provider):
    """Return cooldown or Omarchy Agents exhausted-quota info for `provider`, or None."""
    cd = provider_cooldown(provider)
    if cd:
        return cd
    ost = omarchy_agent_status(provider)
    if ost and ost.get("exhausted"):
        return {"provider": normalize_provider(provider), "reason": ost["exhausted_reason"], "kind": "quota", "source": "omarchy_agents"}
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
        argv = claude_command(cfg) + [
            "--print", "--model", str(c.get("model", "opus")), "--effort", str(c.get("effort", "low")),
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
        model = str(c.get("model", "opus"))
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

    if action == "makase":
        args.pop("plan_id", None)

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
            if isinstance(item, dict) and item.get("route") in routes:
                rname = item["route"]
                route = routes[rname]
                rargs = _extract_route_args(item, route)
                if str((route or {}).get("action") or "").strip().lower() == "makase":
                    rargs.pop("plan_id", None)
                    op_val = str(rargs.get("op") or "").strip().lower()
                    if op_val not in ("", "ask", "undo"):
                        continue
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
    "increase volume": "up",
    "volume down": "down",
    "quieter": "down",
    "softer": "down",
    "turn down": "down",
    "turn it down": "down",
    "turn volume down": "down",
    "turn the volume down": "down",
    "turn down the volume": "down",
    "lower volume": "down",
    "decrease volume": "down",
    "mute": "mute",
    "unmute": "mute",
    "mute audio": "mute",
    "unmute audio": "mute",
    "mute sound": "mute",
    "mute the sound": "mute",
    "unmute sound": "mute",
    "unmute the sound": "mute",
    "mute volume": "mute",
    "mute speakers": "mute",
}
_FAST_PATH_VOICE = {
    "mute fogg": "off",
    "mute fog": "off",
    "mute yourself": "off",
    "stop talking": "off",
    "be quiet": "off",
    "turn off your voice": "off",
    "silence fogg": "off",
    "unmute fogg": "on",
    "unmute fog": "on",
    "unmute yourself": "on",
    "speak aloud": "on",
    "turn on your voice": "on",
}
_FAST_PATH_CANCEL = frozenset((
    "cancel", "never mind", "nevermind", "cancel that", "forget it",
))

_FAST_PATH_MAKASE_UNDO = frozenset((
    "undo", "undo that", "undo it", "undo last", "undo change",
    "undo last change", "undo the last change",
    "revert", "revert that", "revert last", "revert last change", "revert the last change",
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

_FAST_PATH_NIGHTLIGHT = frozenset((
    "night light", "nightlight", "toggle night light", "toggle nightlight",
    "night light on", "night light off", "nightlight on", "nightlight off",
    "turn on night light", "turn off night light", "turn night light on", "turn night light off",
))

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


def _fp_match_makase(raw_trim, phrase):
    import re
    m_pref = re.match(r"^makase[\s,.:;-]+(.+)$", raw_trim, flags=re.I)
    if m_pref:
        req = m_pref.group(1).strip()
        if not req:
            return None
        if req.lower() in ("undo", "revert"):
            return ("undo", "")
        return ("ask", req)
    m_theme = re.fullmatch(
        r"(?:switch|change|set)\s+(?:(?:the\s+)?(?:omarchy|desktop|system)\s+)?theme\s+to\s+(.+)",
        phrase,
    )
    if m_theme and not re.search(r"\b(?:in|for|on|of)\b", m_theme.group(1)):
        return ("ask", raw_trim)
    if re.fullmatch(r"(?:next|random)\s+(?:(?:omarchy|desktop|system)\s+)?theme", phrase):
        return ("ask", raw_trim)
    if re.fullmatch(r"(?:change|next|random|cycle)\s+(?:(?:the\s+)?(?:omarchy|desktop|system)\s+)?wallpaper", phrase):
        return ("ask", raw_trim)
    m_wp = re.fullmatch(
        r"(?:set|change)\s+(?:(?:the\s+)?(?:omarchy|desktop|system)\s+)?wallpaper\s+to\s+(.+)",
        phrase,
    )
    if m_wp and not re.search(r"\b(?:in|for|of)\b", m_wp.group(1)):
        return ("ask", raw_trim)
    if re.fullmatch(
        r"(?:move|hide|show|toggle)\s+(?:the\s+)?(?:waybar|top\s+bar|status\s+bar|omarchy\s+bar|dock)(?:\s+.+)?",
        phrase,
    ):
        return ("ask", raw_trim)
    m_font = re.fullmatch(
        r"(?:set|change)\s+(?:the\s+)?(?:desktop|system|omarchy)\s+font\s+to\s+(.+)",
        phrase,
    )
    if m_font and not re.search(r"\b(?:in|for|of)\b", m_font.group(1)):
        return ("ask", raw_trim)
    if re.fullmatch(
        r"(?:set|increase|decrease|enable|disable|toggle)\s+(?:the\s+)?(?:hyprland|window|desktop|omarchy)\s+"
        r"(?:gaps?|borders?|border\s+size|blur|opacity|rounding)(?:\s+.+)?",
        phrase,
    ):
        return ("ask", raw_trim)
    return None


def match_local_fast_path(cfg, routes, heard, *, has_running_tasks=None):
    """Deterministic <20ms, 0-token local router for unambiguous short commands.

    Returns `[(route_name, args)]` or `None` to fall through to the LLM router.
    Strictly guarded against questions, multi-clause sentences, and >6-word utterances
    (up to 14 words only for explicit prefixed payload commands: `note ...`,
    `take a note ...`, `set [a] timer ...`, `makase ...`).
    """
    import re
    if not speech_settings(cfg).get("fast_path", True):
        return None
    raw = str(heard or "").strip()
    if not raw or "?" in raw:
        return None
    # Strip optional leading wake-word address ("Hey Fogg, ...", "Fogg, ...") from raw
    # BEFORE punctuation/casing stripping so payloads preserve IPs, %, and contractions.
    wake_words = [str(w).strip().lower() for w in (cfg.get("wake", {}).get("words") or ("fogg", "fog")) if str(w).strip()]
    raw_cmd = raw
    if wake_words:
        w_pat = "|".join(re.escape(w) for w in sorted(set(wake_words), key=len, reverse=True))
        m_wake = re.match(rf"^(?:(?:hey|ok|okay|hi)\s+)?(?:{w_pat})[\s,.:;-]+(.+)$", raw_cmd, flags=re.I)
        if m_wake:
            raw_cmd = m_wake.group(1).strip()
    raw_trim = re.sub(r"[.!;:]+$", "", raw_cmd).strip()
    if not raw_trim:
        return None
    norm = re.sub(r"[\"'`’“”]+", "", raw_cmd.lower())
    norm = re.sub(r"[.,!;:]+$", "", norm).strip()
    norm = re.sub(r"[-/]+", " ", norm)
    norm = re.sub(r"[^\w\s]", "", norm)
    words = norm.split()
    if not words:
        return None
    is_prefixed_payload = bool(re.match(
        r"^(?:take\s+a\s+note|note|set\s+(?:a\s+)?timer|makase)\b",
        raw_trim,
        flags=re.I,
    ))
    max_words = 14 if is_prefixed_payload else 6
    if len(words) > max_words or len(raw_trim.split()) > max_words:
        return None
    phrase = " ".join(words)
    if words[0] in _FAST_PATH_QUESTION_HEADS and not phrase.startswith("do not disturb"):
        return None
    if any(w in _FAST_PATH_CONJUNCTIONS for w in words):
        return None

    # 1. Core exact lookup tables (voice, media, volume, workspace, cancel, makase undo).
    if phrase in _FAST_PATH_VOICE and "voice" in routes:
        return [("voice", {"state": _FAST_PATH_VOICE[phrase]})]
    if phrase in _FAST_PATH_MEDIA and "media" in routes:
        return [("media", {"action": _FAST_PATH_MEDIA[phrase]})]
    if phrase in _FAST_PATH_VOLUME and "volume" in routes:
        return [("volume", {"change": _FAST_PATH_VOLUME[phrase]})]
    if "workspace" in routes:
        m_ws = re.fullmatch(r"(?:(?:go to|switch to|move to)\s+)?(?:workspace|desktop)\s+([a-z0-9]+)", phrase)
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
    if phrase in _FAST_PATH_MAKASE_UNDO and "makase" in routes and "makase_has_recent_undo" in globals() and makase_has_recent_undo():
        return [("makase", {"op": "undo"})]

    # 2. Window, nightlight, screenshot, stay, talkback, wake_word, clipboard, model.
    if phrase in _FAST_PATH_WINDOW and "window" in routes:
        return [("window", {"action": _FAST_PATH_WINDOW[phrase]})]
    if phrase in _FAST_PATH_NIGHTLIGHT and "nightlight" in routes:
        return [("nightlight", {})]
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
    if phrase in _FAST_PATH_WAKE_WORD and "wake_word" in routes:
        return [("wake_word", {"state": _FAST_PATH_WAKE_WORD[phrase]})]
    if phrase in _FAST_PATH_CLIPBOARD and "clipboard" in routes:
        return [("clipboard", dict(_FAST_PATH_CLIPBOARD[phrase]))]
    if phrase in _FAST_PATH_MODEL and "model" in routes:
        return [("model", dict(_FAST_PATH_MODEL[phrase]))]

    # 3. Device hardware controls & desktop/Fogg UI panels (before open_app & windows).
    if "device" in routes:
        if phrase in _FAST_PATH_DEVICE:
            return [("device", dict(_FAST_PATH_DEVICE[phrase]))]
        m_br = re.fullmatch(r"(?:set\s+)?brightness(?:\s+to)?\s+(\d{1,3})\s*(?:%|percent)?", raw_trim, flags=re.I)
        if m_br:
            pct = int(m_br.group(1))
            if 1 <= pct <= 100:
                return [("device", {"control": "brightness", "action": "set", "target": f"{pct}%"})]

    # 4. Background task controls (before open_app & windows).
    if "task" in routes:
        if phrase in _FAST_PATH_TASK_LIST:
            return [("task", {"op": "list"})]
        if phrase in _FAST_PATH_TASK_CANCEL_ALL:
            return [("task", {"op": "cancel", "target": "all"})]
        m_tc = re.fullmatch(r"(?:cancel|stop|abort)\s+task\s+([a-z0-9]+)", phrase)
        if m_tc:
            tok = m_tc.group(1)
            if tok == "all":
                return [("task", {"op": "cancel", "target": "all"})]
            tnum = _fp_task_num(tok)
            if tnum:
                return [("task", {"op": "cancel", "target": tnum})]
        m_tf = re.fullmatch(r"(?:switch to|focus|back to)\s+task\s+([a-z0-9]+)", phrase)
        if m_tf:
            tnum = _fp_task_num(m_tf.group(1))
            if tnum:
                return [("task", {"op": "focus", "target": tnum})]
        m_to = re.fullmatch(r"open\s+task\s+([a-z0-9]+)(?:\s+in\s+t3(?:\s+code)?)?", phrase)
        if m_to:
            tnum = _fp_task_num(m_to.group(1))
            if tnum:
                return [("task", {"op": "open", "target": tnum})]

    # 5. Timers (duration validated via parse_duration_s, extracted from pre-stripped raw).
    if "timer" in routes:
        if phrase in _FAST_PATH_TIMER_STATUS:
            return [("timer", {"op": "status"})]
        if phrase in _FAST_PATH_TIMER_CANCEL:
            return [("timer", {"op": "cancel"})]
        if phrase in _FAST_PATH_TIMER_CANCEL_ALL:
            return [("timer", {"op": "cancel", "label": "all"})]
        m_tl = re.fullmatch(r"set\s+(?:a\s+)?timer\s+(?:for\s+)?(.+?)\s+for\s+(.+)", raw_trim, flags=re.I)
        if m_tl:
            dur = _fp_validate_timer_duration(m_tl.group(1))
            lbl = m_tl.group(2).strip()
            if dur and lbl:
                return [("timer", {"op": "start", "duration": dur, "label": lbl})]
        m_ts = re.fullmatch(r"set\s+(?:a\s+)?timer\s+(?:for\s+)?(.+)", raw_trim, flags=re.I)
        if m_ts:
            dur = _fp_validate_timer_duration(m_ts.group(1))
            if dur:
                return [("timer", {"op": "start", "duration": dur})]
        m_td = re.fullmatch(r"(.+?)\s+timer", raw_trim, flags=re.I)
        if m_td:
            dur = _fp_validate_timer_duration(m_td.group(1))
            if dur:
                return [("timer", {"op": "start", "duration": dur})]

    # 6. Notes (payload extracted from pre-stripped raw to preserve IPs, %, contractions).
    if "notes" in routes:
        if phrase in _FAST_PATH_NOTES_LIST:
            return [("notes", {"op": "list"})]
        if phrase in _FAST_PATH_NOTES_DELETE_LAST:
            return [("notes", {"op": "delete", "query": "last"})]
        m_note = re.match(r"^(?:take\s+a\s+note|note)\s*[:,;-]?\s+(.+)$", raw_trim, flags=re.I)
        if m_note:
            body = m_note.group(1).strip()
            if body:
                return [("notes", {"op": "add", "text": body})]

    # 7. Anchored Makase desktop-setting direct-route (never bare CSS/coding terms).
    if "makase" in routes:
        mk_hit = _fp_match_makase(raw_trim, phrase)
        if mk_hit is not None and "makase_available" in globals() and makase_available(cfg):
            mk_op, mk_req = mk_hit
            if mk_op == "undo":
                return [("makase", {"op": "undo"})]
            return [("makase", {"op": "ask", "request": mk_req})]

    # 8. Windows (list, move to workspace, focus live window or exact installed app).
    if "windows" in routes:
        if phrase in _FAST_PATH_WINDOWS_LIST:
            return [("windows", {"op": "list"})]
        m_wm = re.fullmatch(r"move\s+(?:this\s+)?window\s+to\s+(?:workspace|desktop)\s+([a-z0-9]+)", phrase)
        if m_wm and m_wm.group(1) in _FAST_PATH_NUMBERS:
            return [("windows", {"op": "move", "workspace": _FAST_PATH_NUMBERS[m_wm.group(1)]})]
        m_wf = re.fullmatch(r"(?:switch\s+to|focus)\s+(.+)", raw_trim, flags=re.I)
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

    # 9. Installed desktop apps (exact or unambiguous prefix match only; strict exclusions).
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

    return None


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
        fast_calls = match_local_fast_path(cfg, routes, heard)
        if fast_calls is not None:
            if isinstance(brain, _DeferredBrain):
                brain.close(wait=False)
            elif brain:
                brain.close()
            return fast_calls, {"fast_path": True, "model_ms": 0}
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
