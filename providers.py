"""Provider-agnostic LLM client layer for fogg (Python standard library only).

Supports a single client abstraction (`ModelClient`) backed by per-provider adapters:
  - claude:     Claude Code CLI (local signed-in CLI, no API key)
  - anthropic:  Anthropic Messages API (Claude Opus / Sonnet / Haiku via API key)
  - gemini:     Google Gemini REST API (Gemini 2.5 Flash / Pro / custom models via API key)
  - openai:     OpenAI Chat Completions API (GPT-4.1 / GPT-4o / o4-mini or custom endpoint)
  - openrouter: OpenRouter multi-provider gateway (200+ models via one API key)
  - local:      Local / custom OpenAI-compatible server (Ollama, llama.cpp, vLLM, LM Studio)
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request


PROVIDER_ORDER = ("claude", "anthropic", "gemini", "openai", "openrouter", "local")

PROVIDER_ALIASES = {
    "claude-code": "claude",
    "claude_code": "claude",
    "claude-cli": "claude",
    "claude_cli": "claude",
    "claude-api": "anthropic",
    "claude_api": "anthropic",
    "google": "gemini",
    "google-gemini": "gemini",
    "google_gemini": "gemini",
    "ollama": "local",
    "custom": "local",
    "openai-compatible": "local",
    "openai_compatible": "local",
    "openai-compat": "local",
    "openai_compat": "local",
}

PROVIDERS = {
    "claude": {
        "id": "claude",
        "label": "Claude Code CLI",
        "short_label": "Claude Code",
        "description": "Local `claude` CLI using your signed-in account — no API key needed.",
        "needs_api_key": False,
        "supports_endpoint": False,
        "supports_effort": True,
        "supports_prewarm": False,
        "default_endpoint": "",
        "default_model": "opus",
        "default_web_model": "haiku",
        "default_api_key_env": "",
        "fallback_api_key_envs": (),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("Opus (Most Capable)", "opus"),
            ("Sonnet (Balanced)", "sonnet"),
            ("Haiku (Fastest)", "haiku"),
        ],
    },
    "anthropic": {
        "id": "anthropic",
        "label": "Anthropic API",
        "short_label": "Anthropic",
        "description": "Direct Anthropic Messages API (Claude Opus, Sonnet, Haiku) via API key.",
        "needs_api_key": True,
        "supports_endpoint": True,
        "supports_effort": False,
        "supports_prewarm": False,
        "default_endpoint": "https://api.anthropic.com/v1",
        "default_model": "claude-opus-4-5",
        "default_web_model": "claude-haiku-4-5",
        "default_api_key_env": "ANTHROPIC_API_KEY",
        "fallback_api_key_envs": (),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("Claude Opus 4.5", "claude-opus-4-5"),
            ("Claude Sonnet 4.5", "claude-sonnet-4-5"),
            ("Claude Haiku 4.5 (Fast)", "claude-haiku-4-5"),
        ],
    },
    "gemini": {
        "id": "gemini",
        "label": "Google Gemini",
        "short_label": "Gemini",
        "description": "Google Gemini API with native JSON routing, vision, and Google Search grounding.",
        "needs_api_key": True,
        "supports_endpoint": True,
        "supports_effort": True,
        "supports_prewarm": False,
        "default_endpoint": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-2.5-flash",
        "default_web_model": "gemini-2.5-flash",
        "default_api_key_env": "GEMINI_API_KEY",
        "fallback_api_key_envs": ("GOOGLE_API_KEY",),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("Gemini 2.5 Flash (Fast)", "gemini-2.5-flash"),
            ("Gemini 2.5 Pro", "gemini-2.5-pro"),
            ("Gemini 2.5 Flash-Lite (Fastest)", "gemini-2.5-flash-lite"),
        ],
    },
    "openai": {
        "id": "openai",
        "label": "OpenAI",
        "short_label": "OpenAI",
        "description": "OpenAI API (GPT-4.1, GPT-4o, o4-mini) or any OpenAI-compatible endpoint.",
        "needs_api_key": True,
        "supports_endpoint": True,
        "supports_effort": True,
        "supports_prewarm": True,
        "default_endpoint": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
        "default_web_model": "gpt-4.1-mini",
        "default_api_key_env": "OPENAI_API_KEY",
        "fallback_api_key_envs": (),
        "default_max_tokens": 600,
        "default_temperature": 0.0,
        "presets": [
            ("GPT-4.1 mini (Fast)", "gpt-4.1-mini"),
            ("GPT-4.1", "gpt-4.1"),
            ("GPT-4o mini", "gpt-4o-mini"),
            ("GPT-4o", "gpt-4o"),
            ("o4-mini (Reasoning)", "o4-mini"),
        ],
    },
    "openrouter": {
        "id": "openrouter",
        "label": "OpenRouter",
        "short_label": "OpenRouter",
        "description": "Single API key for Claude, Gemini, GPT, Llama, DeepSeek, and 200+ models.",
        "needs_api_key": True,
        "supports_endpoint": True,
        "supports_effort": False,
        "supports_prewarm": False,
        "default_endpoint": "https://openrouter.ai/api/v1",
        "default_model": "anthropic/claude-sonnet-4.5",
        "default_web_model": "",
        "default_api_key_env": "OPENROUTER_API_KEY",
        "fallback_api_key_envs": (),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("Claude Sonnet 4.5", "anthropic/claude-sonnet-4.5"),
            ("Claude Opus 4.5", "anthropic/claude-opus-4.5"),
            ("Gemini 2.5 Flash", "google/gemini-2.5-flash"),
            ("Gemini 2.5 Pro", "google/gemini-2.5-pro"),
            ("GPT-4.1 mini", "openai/gpt-4.1-mini"),
            ("DeepSeek V3", "deepseek/deepseek-chat-v3-0324"),
        ],
    },
    "local": {
        "id": "local",
        "label": "Local / OpenAI-Compatible",
        "short_label": "Local",
        "description": "Local or self-hosted OpenAI-compatible server (Ollama, llama.cpp, vLLM, LM Studio, Inkling).",
        "needs_api_key": False,
        "supports_endpoint": True,
        "supports_effort": False,
        "supports_prewarm": True,
        "default_endpoint": "http://127.0.0.1:11434/v1",
        "default_model": "llama3.2",
        "default_web_model": "",
        "default_api_key_env": "",
        "fallback_api_key_envs": (),
        "default_max_tokens": 400,
        "default_temperature": 0.0,
        "presets": [
            ("Ollama · llama3.2", "llama3.2"),
            ("Ollama · qwen2.5:7b", "qwen2.5:7b"),
            ("Ollama · gemma3:4b", "gemma3:4b"),
            ("Local Model", "local-model"),
        ],
    },
}

_ROUTING_PROMPT_TUNING = {
    "anthropic": (
        "Formatting: Output ONLY one raw JSON object starting with { and ending with }. "
        'Never wrap JSON in markdown code fences or prose. Always put the "route" key before "args".'
    ),
    "gemini": (
        "Formatting: Return strictly valid JSON matching the route object. "
        'Always put the "route" key first, followed by "args", with no markdown fences or extra text.'
    ),
    "openai": (
        "Formatting: Return strictly valid JSON with no markdown fences or extra prose. "
        'Always put the "route" key first, followed by "args".'
    ),
    "openrouter": (
        "Formatting: Return strictly valid JSON with no markdown fences or extra prose. "
        'Always put the "route" key first, followed by "args".'
    ),
    "local": (
        "Formatting: Return ONLY one raw JSON object with no markdown fences, explanation, or <think> tags. "
        'Always put "route" first, then "args".'
    ),
}

_REDACT_PATTERNS = (
    (r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"']+", r"\1[REDACTED]"),
    (r"(?i)(x-(?:goog-)?api-key\s*:\s*)[^\s\"']+", r"\1[REDACTED]"),
    (r"(?i)([?&]key=)[^&\s\"']+", r"\1[REDACTED]"),
    (r"\b(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,})\b", "[REDACTED]"),
)


def _redact(text: str) -> str:
    out = str(text or "")
    for pat, repl in _REDACT_PATTERNS:
        out = re.sub(pat, repl, out)
    return out


def normalize_provider(name: str | None, default: str = "claude") -> str:
    raw = str(name or "").strip().lower()
    if not raw:
        return default
    canon = PROVIDER_ALIASES.get(raw, raw)
    return canon if canon in PROVIDERS else default


def provider_spec(provider: str) -> dict:
    return PROVIDERS[normalize_provider(provider)]


def provider_of(cfg: dict) -> str:
    m = (cfg or {}).get("model", {}) if isinstance(cfg, dict) else {}
    raw = str(m.get("provider") or "").strip().lower()
    if raw:
        return normalize_provider(raw)
    # Legacy config from before providers existed placed endpoint directly in [model].
    return "openai" if m.get("endpoint") else "claude"


def is_local_endpoint(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0") or host.endswith(".local")


def provider_settings(cfg: dict, provider: str | None = None) -> dict:
    """Return normalized settings dict for `provider` merged with defaults."""
    prov = normalize_provider(provider) if provider else provider_of(cfg)
    spec = PROVIDERS[prov]
    m = (cfg or {}).get("model", {}) if isinstance(cfg, dict) else {}
    sec = m.get(prov)
    if not isinstance(sec, dict):
        # Legacy flat [model] settings for OpenAI-compatible servers.
        sec = m if (prov == "openai" and m.get("endpoint")) else {}

    endpoint = str(sec.get("endpoint") or spec["default_endpoint"]).strip()
    model = str(sec.get("model") or spec["default_model"]).strip()
    api_key_env = str(sec["api_key_env"]).strip() if "api_key_env" in sec else spec["default_api_key_env"]
    api_key_file = str(sec.get("api_key_file") or "").strip()
    api_key = str(sec.get("api_key") or "").strip()
    effort = str(sec.get("effort") or "low").strip().lower()
    try:
        temperature = float(sec.get("temperature", spec["default_temperature"]))
    except (TypeError, ValueError):
        temperature = float(spec["default_temperature"])
    try:
        max_tokens = int(sec.get("max_tokens", spec["default_max_tokens"]))
    except (TypeError, ValueError):
        max_tokens = int(spec["default_max_tokens"])
    extra = dict(sec.get("extra") or {}) if isinstance(sec.get("extra"), dict) else {}
    thinking_budget = sec.get("thinking_budget", None)
    if thinking_budget is not None and str(thinking_budget).strip() != "":
        try:
            thinking_budget = int(thinking_budget)
        except (TypeError, ValueError):
            thinking_budget = None
    else:
        thinking_budget = None

    out = {
        "provider": prov,
        "endpoint": endpoint,
        "model": model,
        "api_key_env": api_key_env,
        "api_key_file": api_key_file,
        "api_key": api_key,
        "effort": effort,
        "temperature": temperature,
        "max_tokens": max(1, max_tokens),
        "extra": extra,
        "prewarm": bool(sec.get("prewarm", False)),
        "prompt_suffix": str(sec.get("prompt_suffix") or "").strip(),
        "thinking_budget": thinking_budget,
        "timeout_s": float(m.get("timeout_s", 20) or 20),
    }
    if prov == "claude":
        cmd = sec.get("command", ["claude"])
        out["command"] = [cmd] if isinstance(cmd, str) else list(cmd)
    return out


def provider_default_model(cfg: dict, provider: str | None = None) -> str:
    return provider_settings(cfg, provider)["model"]


def provider_default_web_model(cfg: dict, provider: str | None = None) -> str:
    prov = normalize_provider(provider) if provider else provider_of(cfg)
    spec = PROVIDERS[prov]
    return spec["default_web_model"] or provider_settings(cfg, prov)["model"]


# --------------------------------------------------------------- API keys --


def provider_keys_dir(config_dir: str) -> str:
    return os.path.join(config_dir, "keys")


def provider_key_file(config_dir: str, provider: str) -> str:
    prov = normalize_provider(provider)
    return os.path.join(provider_keys_dir(config_dir), f"{prov}.key")


def mask_api_key(key: str) -> str:
    s = str(key or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:4]}••••{s[-4:]}"


def read_provider_key_file(config_dir: str, provider: str) -> str:
    path = provider_key_file(config_dir, provider)
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def write_provider_key_file(config_dir: str, provider: str, key: str) -> str:
    """Persist a provider API key to `<config_dir>/keys/<provider>.key` with 0600 permissions.
    Passing an empty/whitespace key deletes the stored key file. Returns the key file path."""
    prov = normalize_provider(provider)
    kdir = provider_keys_dir(config_dir)
    target = provider_key_file(config_dir, prov)
    clean = str(key or "").strip()
    if not clean:
        try:
            os.unlink(target)
        except OSError:
            pass
        return target
    os.makedirs(kdir, mode=0o700, exist_ok=True)
    try:
        os.chmod(kdir, 0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(prefix=f".{prov}-", suffix=".key.tmp", dir=kdir)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(clean + "\n")
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def resolve_api_key(cfg: dict, provider: str, config_dir: str) -> tuple[str, str]:
    """Resolve (api_key, source) for `provider`.

    Order:
      1. Inline `api_key` in `[model.<provider>]`
      2. Explicit `api_key_file` in `[model.<provider>]`
      3. Saved key file `<config_dir>/keys/<provider>.key` (written by Settings / CLI)
      4. Environment variable (`api_key_env`, then provider default / fallback env vars)
    """
    prov = normalize_provider(provider)
    spec = PROVIDERS[prov]
    ps = provider_settings(cfg, prov)

    if ps["api_key"]:
        return ps["api_key"], "config"

    if ps["api_key_file"]:
        fp = os.path.expanduser(ps["api_key_file"])
        try:
            with open(fp, encoding="utf-8") as f:
                val = f.read().strip()
            if val:
                return val, f"file:{fp}"
        except OSError:
            pass

    saved = read_provider_key_file(config_dir, prov)
    if saved:
        return saved, "saved"

    env_names: list[str] = []
    if ps["api_key_env"]:
        env_names.append(ps["api_key_env"])
    if spec["default_api_key_env"] and spec["default_api_key_env"] not in env_names:
        env_names.append(spec["default_api_key_env"])
    for fb in spec.get("fallback_api_key_envs") or ():
        if fb not in env_names:
            env_names.append(fb)
    for var in env_names:
        val = os.environ.get(var, "").strip()
        if val:
            return val, f"env:{var}"
    return "", ""


def provider_key_status(cfg: dict, provider: str, config_dir: str) -> dict:
    """Return non-sensitive metadata describing API key configuration for a provider."""
    prov = normalize_provider(provider)
    spec = PROVIDERS[prov]
    ps = provider_settings(cfg, prov)
    key, source = resolve_api_key(cfg, prov, config_dir)
    needs = bool(spec["needs_api_key"]) and not is_local_endpoint(ps["endpoint"])
    return {
        "provider": prov,
        "configured": bool(key),
        "needs_key": needs,
        "source": source,
        "masked": mask_api_key(key),
        "saved_in_file": bool(read_provider_key_file(config_dir, prov)),
        "env_var": ps["api_key_env"] or spec["default_api_key_env"],
    }


_SPOKEN_PROVIDER_ALIASES = {
    **PROVIDER_ALIASES,
    "claude code": "claude",
    "claude cli": "claude",
    "claude api": "anthropic",
    "anthropic api": "anthropic",
    "google gemini": "gemini",
    "open ai": "openai",
    "chatgpt": "openai",
    "open router": "openrouter",
    "lm studio": "local",
    "lmstudio": "local",
    "llama cpp": "local",
    "llama.cpp": "local",
    "vllm": "local",
    "self hosted": "local",
    "self-hosted": "local",
    "local model": "local",
}

_PROVIDER_PREFIXES = tuple(
    sorted(
        set(PROVIDERS.keys()) | set(_SPOKEN_PROVIDER_ALIASES.keys()),
        key=len,
        reverse=True,
    )
)


def _compact_token(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _match_provider_name(text: str) -> str:
    """Return canonical provider ID if `text` names a known provider, else ''."""
    raw = " ".join(re.sub(r"[^a-z0-9._-]+", " ", str(text or "").lower()).split()).strip()
    if not raw:
        return ""
    if raw in PROVIDERS:
        return raw
    if raw in _SPOKEN_PROVIDER_ALIASES:
        return _SPOKEN_PROVIDER_ALIASES[raw]
    comp = _compact_token(raw)
    for alias, pid in _SPOKEN_PROVIDER_ALIASES.items():
        if _compact_token(alias) == comp:
            return pid
    for pid, spec in PROVIDERS.items():
        if comp in (_compact_token(pid), _compact_token(spec["label"]), _compact_token(spec["short_label"])):
            return pid
    return ""


def _split_provider_prefix(text: str) -> tuple[str, str]:
    """Split strings like 'openai gpt-4.1' or 'claude sonnet' into (provider, rest)."""
    low = " ".join(str(text or "").strip().split())
    low_l = low.lower()
    for pref in _PROVIDER_PREFIXES:
        if low_l.startswith(pref + " "):
            prov = _match_provider_name(pref)
            rest = low[len(pref):].strip()
            if prov and rest:
                return prov, rest
    return "", ""


def _match_model_for_provider(cfg: dict, prov: str, query: str) -> str:
    """Match a spoken/preset model name against `prov`'s presets, configured model, or family aliases."""
    q = str(query or "").strip()
    if not q:
        return ""
    q_low = " ".join(q.lower().split())
    q_comp = _compact_token(q_low)
    spec = PROVIDERS[prov]
    cur_model = provider_settings(cfg, prov)["model"]

    # 1) Exact match against configured model or preset IDs.
    candidates = [cur_model] + [mid for _, mid in spec["presets"]]
    for mid in candidates:
        if mid and q_low == mid.lower():
            return mid

    # 2) Compact match against configured model, preset IDs, or preset labels.
    for mid in candidates:
        if mid and q_comp and q_comp == _compact_token(mid):
            return mid
    for lbl, mid in spec["presets"]:
        lbl_core = re.sub(r"\([^)]*\)", "", lbl).strip()
        if q_comp and q_comp in (_compact_token(lbl), _compact_token(lbl_core)):
            return mid

    # 3) Prefix token match on configured custom model (e.g. "inkling" -> "inkling-2-mini").
    if cur_model:
        cur_first = re.split(r"[-_:/\s]+", cur_model.lower())[0]
        if len(q_comp) >= 4 and q_comp == _compact_token(cur_first):
            return cur_model

    # 4) Family / spoken shorthand matching per provider (keep explicit custom IDs intact).
    if prov == "claude":
        for fam in ("opus", "sonnet", "haiku"):
            if re.match(rf"^(?:claude\s+)?{fam}(?:\s+\d+(?:\.\d+)*)?$", q_low):
                return fam
    elif prov == "anthropic":
        for fam, preset in (("opus", "claude-opus-4-5"), ("sonnet", "claude-sonnet-4-5"), ("haiku", "claude-haiku-4-5")):
            if re.match(rf"^(?:claude\s+)?{fam}(?:\s+\d+(?:\.\d+)*)?$", q_low):
                return preset
    elif prov == "gemini":
        if re.match(r"^(?:gemini(?:\s+2\.?5)?\s+)?flash[\s-]*lite$", q_low):
            return "gemini-2.5-flash-lite"
        if re.match(r"^(?:gemini(?:\s+2\.?5)?\s+)?pro$", q_low):
            return "gemini-2.5-pro"
        if re.match(r"^(?:gemini(?:\s+2\.?5)?\s+)?flash$", q_low):
            return "gemini-2.5-flash"
    elif prov == "openai":
        if re.match(r"^o4[\s-]*mini$", q_low):
            return "o4-mini"
        if re.match(r"^(?:gpt[\s-]*)?4\.?1[\s-]*mini$", q_low):
            return "gpt-4.1-mini"
        if re.match(r"^(?:gpt[\s-]*)?4\.?1$", q_low):
            return "gpt-4.1"
        if re.match(r"^(?:gpt[\s-]*)?4o[\s-]*mini$", q_low):
            return "gpt-4o-mini"
        if re.match(r"^(?:gpt[\s-]*)?4o$", q_low):
            return "gpt-4o"
    elif prov == "openrouter":
        if re.match(r"^deepseek(?:\s+v3)?$", q_low):
            return "deepseek/deepseek-chat-v3-0324"
        if re.match(r"^(?:claude\s+)?sonnet(?:\s+\d+(?:\.\d+)*)?$", q_low):
            return "anthropic/claude-sonnet-4.5"
        if re.match(r"^(?:claude\s+)?opus(?:\s+\d+(?:\.\d+)*)?$", q_low):
            return "anthropic/claude-opus-4.5"
        if re.match(r"^gemini(?:\s+2\.?5)?\s+pro$", q_low):
            return "google/gemini-2.5-pro"
        if re.match(r"^gemini(?:\s+2\.?5)?\s+flash$", q_low):
            return "google/gemini-2.5-flash"
        if re.match(r"^(?:gpt[\s-]*)?4\.?1[\s-]*mini$", q_low):
            return "openai/gpt-4.1-mini"
    elif prov == "local":
        for alias, preset in (("llama", "llama3.2"), ("qwen", "qwen2.5:7b"), ("gemma", "gemma3:4b")):
            if re.match(rf"^{alias}$", q_low):
                return preset

    return ""


def resolve_provider_and_model(cfg: dict, provider: str = "", model: str = "", config_dir: str = "") -> dict:
    """Resolve spoken provider/model inputs into a target provider + optional model override.

    Returns:
      - {'ok': True, 'provider': str, 'model': str, 'effective_model': str}
      - {'ok': False, 'error': 'missing'|'unknown', 'query': str}
    """
    raw_prov = str(provider or "").strip()
    raw_model = str(model or "").strip()
    active_prov = provider_of(cfg)

    explicit_prov = _match_provider_name(raw_prov) if raw_prov else ""
    if raw_prov and not explicit_prov:
        pref_prov, pref_rest = _split_provider_prefix(raw_prov)
        if pref_prov:
            explicit_prov = pref_prov
            if not raw_model:
                # Keep full string for families like "gemini 2.5 pro", strip pure provider word for "openai gpt-4.1".
                raw_model = raw_prov if pref_prov == "gemini" else pref_rest
        elif not raw_model:
            raw_model = raw_prov
            raw_prov = ""

    if not explicit_prov and raw_model:
        as_prov = _match_provider_name(raw_model)
        if as_prov:
            explicit_prov = as_prov
            raw_model = ""
        else:
            pref_prov, pref_rest = _split_provider_prefix(raw_model)
            if pref_prov and pref_prov not in ("claude", "gemini"):
                explicit_prov = pref_prov
                raw_model = pref_rest

    if not explicit_prov and not raw_model:
        return {"ok": False, "error": "missing", "query": ""}

    if explicit_prov:
        if not raw_model:
            return {
                "ok": True,
                "provider": explicit_prov,
                "model": "",
                "effective_model": provider_settings(cfg, explicit_prov)["model"],
            }
        matched = _match_model_for_provider(cfg, explicit_prov, raw_model)
        chosen = matched or raw_model
        return {
            "ok": True,
            "provider": explicit_prov,
            "model": chosen,
            "effective_model": chosen,
        }

    # No explicit provider: infer from the model name, preferring active/ready providers.
    def _is_ready(pid: str) -> bool:
        ks = provider_key_status(cfg, pid, config_dir)
        return (not ks["needs_key"]) or ks["configured"]

    ordered = [active_prov] + [pid for pid in PROVIDER_ORDER if pid != active_prov]
    ready_first = [pid for pid in ordered if _is_ready(pid)] + [pid for pid in ordered if not _is_ready(pid)]

    for pid in ready_first:
        matched = _match_model_for_provider(cfg, pid, raw_model)
        if matched:
            return {
                "ok": True,
                "provider": pid,
                "model": matched,
                "effective_model": matched,
            }

    return {"ok": False, "error": "unknown", "query": raw_model or raw_prov}


# ------------------------------------------------ prompts & message utils --


def encode_images_b64(images) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for img in images or ():
        if not isinstance(img, dict):
            continue
        b64 = img.get("b64") or (base64.b64encode(img["data"]).decode("ascii") if img.get("data") else "")
        if b64:
            out.append((img.get("media_type") or "image/jpeg", b64))
    return out


def tune_routing_prompt(provider: str, system_prompt: str, cfg: dict | None = None) -> str:
    """Apply provider-specific JSON-discipline tuning and optional user prompt_suffix."""
    prov = normalize_provider(provider)
    parts = [str(system_prompt or "").strip()]
    note = _ROUTING_PROMPT_TUNING.get(prov, "")
    if note:
        parts.append(note)
    if cfg is not None:
        suffix = provider_settings(cfg, prov).get("prompt_suffix", "")
        if suffix:
            parts.append(suffix)
    return "\n\n".join(p for p in parts if p)


def normalize_messages(messages) -> list[dict]:
    """Normalize chat messages into [{'role': str, 'text': str, 'images': [(mtype, b64)]}]."""
    out: list[dict] = []
    for msg in messages or ():
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user").strip().lower()
        images = encode_images_b64(msg.get("images"))
        content = msg.get("content")
        text_parts: list[str] = []
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, str):
                    text_parts.append(block)
                elif isinstance(block, dict):
                    btype = block.get("type")
                    if btype == "text" and block.get("text"):
                        text_parts.append(str(block["text"]))
                    elif btype == "image_url":
                        url = str((block.get("image_url") or {}).get("url") or "")
                        m = re.match(r"^data:([^;]+);base64,(.+)$", url, flags=re.S)
                        if m:
                            images.append((m.group(1), m.group(2)))
                    elif btype == "image":
                        src = block.get("source") or {}
                        if src.get("data"):
                            images.append((src.get("media_type") or "image/jpeg", str(src["data"])))
        out.append({"role": role, "text": "\n".join(text_parts), "images": images})
    return out


def _format_http_error(err: urllib.error.HTTPError) -> str:
    detail = ""
    try:
        raw = err.read().decode("utf-8", errors="replace").strip()
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    eobj = data.get("error")
                    if isinstance(eobj, dict):
                        detail = str(eobj.get("message") or eobj.get("status") or eobj.get("type") or "")
                    elif isinstance(eobj, str):
                        detail = eobj
                    elif data.get("message"):
                        detail = str(data["message"])
            except ValueError:
                detail = raw[:180]
    except Exception:
        pass
    msg = f"HTTP {err.code}" + (f": {detail}" if detail else f" {err.reason}")
    return _redact(msg)[:240]


def _is_openai_reasoning_model(model: str) -> bool:
    low = (model or "").strip().lower()
    if "/" in low:
        low = low.rsplit("/", 1)[-1]
    return bool(re.match(r"^(?:o[134](?:-|$)|gpt-5(?:-|$))", low))


def _call_interruptible(fn, *, stop=None, talked_on_cls=RuntimeError, on_cancel=None, poll_s=0.05):
    """Run blocking `fn()` so `stop()` aborts promptly within `poll_s`."""
    if stop is None:
        return fn()
    if stop():
        raise talked_on_cls()
    done = threading.Event()
    box: dict = {}

    def _run():
        try:
            box["val"] = fn()
        except BaseException as exc:
            box["err"] = exc
        finally:
            done.set()

    threading.Thread(target=_run, daemon=True).start()
    while not done.wait(timeout=poll_s):
        if stop():
            if on_cancel is not None:
                try:
                    on_cancel()
                except Exception:
                    pass
            raise talked_on_cls()
    if "err" in box:
        raise box["err"]
    return box["val"]


def _urlopen_interruptible(req, *, timeout, stop=None, talked_on_cls=RuntimeError, poll_s=0.05):
    """Open `req` via urllib.request.urlopen, aborting promptly if `stop()` fires."""
    if stop is None:
        return urllib.request.urlopen(req, timeout=timeout)
    if stop():
        raise talked_on_cls()
    done = threading.Event()
    cancelled = threading.Event()
    box: dict = {}

    def _open():
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
            if cancelled.is_set():
                try:
                    resp.close()
                except Exception:
                    pass
                return
            box["resp"] = resp
        except BaseException as exc:
            if not cancelled.is_set():
                box["err"] = exc
        finally:
            done.set()

    threading.Thread(target=_open, daemon=True).start()
    while not done.wait(timeout=poll_s):
        if stop():
            cancelled.set()
            raise talked_on_cls()
    if "err" in box:
        raise box["err"]
    return box["resp"]


def _iter_resp_lines_interruptible(resp, *, stop=None, talked_on_cls=RuntimeError, poll_s=0.05):
    """Iterate response lines while polling `stop()` even between stalled chunks."""
    if stop is None:
        yield from resp
        return
    if stop():
        raise talked_on_cls()
    q: queue.Queue = queue.Queue()
    cancelled = threading.Event()

    def _pump():
        try:
            for raw_line in resp:
                if cancelled.is_set():
                    break
                q.put(("line", raw_line))
        except BaseException as exc:
            if not cancelled.is_set():
                q.put(("err", exc))
        finally:
            q.put(("done", None))

    threading.Thread(target=_pump, daemon=True).start()
    try:
        while True:
            if stop():
                cancelled.set()
                try:
                    resp.close()
                except Exception:
                    pass
                raise talked_on_cls()
            try:
                kind, payload = q.get(timeout=poll_s)
            except queue.Empty:
                continue
            if kind == "line":
                yield payload
            elif kind == "err":
                raise payload
            else:
                return
    finally:
        cancelled.set()


def _json_load_interruptible(resp, *, stop=None, talked_on_cls=RuntimeError):
    if stop is None:
        return json.load(resp)
    return _call_interruptible(
        lambda: json.load(resp),
        stop=stop,
        talked_on_cls=talked_on_cls,
        on_cancel=getattr(resp, "close", None),
    )


# -------------------------------------------------------- Base & Adapters --


class BaseAdapter:
    provider_id: str = ""

    def __init__(self, client: "ModelClient"):
        self.client = client
        self.cfg = client.cfg
        self.settings = provider_settings(client.cfg, self.provider_id)

    def _effective_model(self) -> str:
        return self.client.model_override or self.settings["model"]

    def _effective_effort(self) -> str:
        return (self.client.effort_override or self.settings["effort"] or "low").strip().lower()

    def _effective_timeout(self, timeout_s: float | None = None) -> float:
        if timeout_s is not None:
            return float(timeout_s)
        if self.client.timeout_override is not None:
            return float(self.client.timeout_override)
        return float(self.settings["timeout_s"])

    def _api_key(self, required: bool = False) -> str:
        key, _ = resolve_api_key(self.cfg, self.provider_id, self.client.config_dir)
        if required and not key:
            spec = PROVIDERS[self.provider_id]
            env_hint = self.settings["api_key_env"] or spec["default_api_key_env"]
            hint = f" (set in Fogg Settings -> Model or export {env_hint})" if env_hint else " (set in Fogg Settings -> Model)"
            raise RuntimeError(f"No API key configured for {spec['label']}{hint}")
        return key

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        raise NotImplementedError

    def prepare(self, system_prompt: str, settle: float = 0.0):
        return None

    def web_search(self, system_prompt: str, user_prompt: str, *, timeout_s=None, stop=None, on_delta=None):
        return None

    def check(self) -> tuple[bool, str, str]:
        raise NotImplementedError

    def describe(self) -> str:
        spec = PROVIDERS[self.provider_id]
        model = self._effective_model()
        if spec["supports_endpoint"] and self.provider_id == "local":
            return f"{spec['label']} ({model} at {self.settings['endpoint']})"
        return f"{spec['label']} ({model})"


class ClaudeCLIAdapter(BaseAdapter):
    provider_id = "claude"

    def _cfg_with_overrides(self, timeout_s=None) -> dict:
        m = dict(self.cfg.get("model") or {})
        m["timeout_s"] = self._effective_timeout(timeout_s)
        c = dict(m.get("claude") or {})
        c["model"] = self._effective_model()
        c["effort"] = self._effective_effort()
        m["claude"] = c
        return {**self.cfg, "model": m}

    def prepare(self, system_prompt: str, settle: float = 0.0):
        if self.client.claude_brain_factory is None:
            return None
        try:
            brain = self.client.claude_brain_factory(self._cfg_with_overrides(), system_prompt=system_prompt)
        except OSError:
            return None
        if settle:
            import time
            time.sleep(settle)
        return brain

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        if self.client.claude_brain_factory is None:
            raise RuntimeError("Claude CLI brain factory unavailable")
        norm = normalize_messages(messages)
        images = []
        if len(norm) == 1 and norm[0]["role"] == "user":
            user_text = norm[0]["text"]
            images = [{"media_type": mt, "b64": b64} for mt, b64 in norm[0]["images"]]
        else:
            chunks = []
            for m in norm:
                if m["role"] == "system":
                    system_prompt = (system_prompt + "\n\n" + m["text"]).strip() if system_prompt else m["text"]
                    continue
                prefix = "User: " if m["role"] == "user" else "Assistant: "
                if m["text"]:
                    chunks.append(prefix + m["text"])
                for mt, b64 in m["images"]:
                    images.append({"media_type": mt, "b64": b64})
            user_text = "\n\n".join(chunks)

        brain = self.client.claude_brain_factory(self._cfg_with_overrides(timeout_s), system_prompt=system_prompt)
        try:
            return brain.ask(user_text, stop=stop, on_delta=on_delta, images=images or None)
        finally:
            brain.close()

    def check(self) -> tuple[bool, str, str]:
        cmd = os.path.expanduser(self.settings["command"][0])
        if not shutil.which(cmd):
            return (
                False,
                f"Claude Code command ({cmd})",
                "Install Claude Code and sign in by running `claude` once in a terminal, or choose another provider in Settings.",
            )
        return (True, f"Claude Code ({self._effective_model()}) via {cmd}", "")


class AnthropicAdapter(BaseAdapter):
    provider_id = "anthropic"

    def _build_messages(self, messages) -> tuple[str, list[dict]]:
        sys_parts: list[str] = []
        api_msgs: list[dict] = []
        for m in normalize_messages(messages):
            if m["role"] == "system":
                if m["text"]:
                    sys_parts.append(m["text"])
                continue
            role = "assistant" if m["role"] == "assistant" else "user"
            if m["images"]:
                blocks = [
                    {"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}}
                    for mt, b64 in m["images"]
                ]
                if m["text"]:
                    blocks.append({"type": "text", "text": m["text"]})
                api_msgs.append({"role": role, "content": blocks})
            else:
                api_msgs.append({"role": role, "content": m["text"]})
        return "\n\n".join(sys_parts), api_msgs

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        key = self._api_key(required=True)
        inline_sys, api_msgs = self._build_messages(messages)
        full_sys = "\n\n".join(p for p in (system_prompt, inline_sys) if p)
        body: dict = {
            "model": self._effective_model(),
            "max_tokens": int(max_tokens or self.settings["max_tokens"] or 1024),
            "messages": api_msgs,
            "temperature": self.settings["temperature"],
        }
        if full_sys:
            body["system"] = full_sys
        ext = dict(self.settings["extra"])
        ext.update(extra or {})
        body.update(ext)
        if "thinking" in body:
            body.pop("temperature", None)
        streaming = on_delta is not None
        if streaming:
            body["stream"] = True

        headers = {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        }
        url = self.settings["endpoint"].rstrip("/") + "/messages"
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        try:
            with _urlopen_interruptible(req, timeout=self._effective_timeout(timeout_s),
                                        stop=stop, talked_on_cls=self.client.talked_on_cls) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                if streaming and "text/event-stream" in ctype:
                    parts: list[str] = []
                    in_tok = out_tok = None
                    for raw_line in _iter_resp_lines_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
                        if stop and stop():
                            raise self.client.talked_on_cls()
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            ev = json.loads(payload)
                        except ValueError:
                            continue
                        etype = ev.get("type")
                        if etype == "message_start":
                            u = (ev.get("message") or {}).get("usage") or {}
                            if u.get("input_tokens") is not None:
                                in_tok = u.get("input_tokens")
                        elif etype == "message_delta":
                            u = ev.get("usage") or {}
                            if u.get("output_tokens") is not None:
                                out_tok = u.get("output_tokens")
                        elif etype == "content_block_delta":
                            delta = ev.get("delta") or {}
                            if delta.get("type") == "text_delta" and delta.get("text"):
                                chunk = str(delta["text"])
                                parts.append(chunk)
                                on_delta(chunk)
                        elif etype == "error":
                            err = ev.get("error") or {}
                            raise RuntimeError(_redact(str(err.get("message") or err)))
                    facts = {"tokens": [in_tok, out_tok]} if (in_tok is not None or out_tok is not None) else {}
                    return "".join(parts), facts
                reply = _json_load_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Anthropic API error ({_format_http_error(e)})") from None

        blocks = [b for b in (reply.get("content") or []) if isinstance(b, dict)]
        last_search_idx = -1
        for idx, b in enumerate(blocks):
            if b.get("type") == "web_search_tool_result":
                last_search_idx = idx
        answer_blocks = blocks[last_search_idx + 1:] if last_search_idx >= 0 else blocks
        text_parts = [str(b.get("text") or "") for b in answer_blocks if b.get("type") == "text"]
        if not text_parts and last_search_idx >= 0:
            text_parts = [str(b.get("text") or "") for b in blocks if b.get("type") == "text"]
        usage = reply.get("usage") or {}
        facts = ({"tokens": [usage.get("input_tokens"), usage.get("output_tokens")]}
                 if usage else {})
        text = "".join(text_parts)
        if streaming and text:
            on_delta(text)
        return text, facts

    def web_search(self, system_prompt: str, user_prompt: str, *, timeout_s=None, stop=None, on_delta=None):
        """Use Anthropic's native server-side web_search tool."""
        try:
            text, facts = self.chat(
                [{"role": "user", "content": user_prompt}],
                system_prompt=system_prompt,
                json_mode=False,
                max_tokens=400,
                timeout_s=timeout_s,
                extra={
                    "tools": [{
                        "type": "web_search_20250305",
                        "name": "web_search",
                        "max_uses": 3,
                    }],
                },
                stop=stop,
                on_delta=on_delta,
            )
            if text.strip():
                return text, {**facts, "source": "anthropic_search"}
        except self.client.talked_on_cls:
            raise
        except Exception:
            return None
        return None

    def check(self) -> tuple[bool, str, str]:
        ks = provider_key_status(self.cfg, self.provider_id, self.client.config_dir)
        if not ks["configured"]:
            return (
                False,
                f"Anthropic API ({self._effective_model()}): no API key",
                f"Add your key in `fogg settings --page model` or set {ks['env_var']}.",
            )
        headers = {
            "x-api-key": self._api_key(required=True),
            "anthropic-version": "2023-06-01",
        }
        url = self.settings["endpoint"].rstrip("/") + "/models"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as r:
                data = json.load(r)
            ids = [x.get("id") for x in (data.get("data") or []) if isinstance(x, dict)]
            model = self._effective_model()
            if ids and model not in ids:
                return (
                    True,
                    f"Anthropic API ({model}, key via {ks['source']})",
                    "",
                )
            return (True, f"Anthropic API ({model}, key via {ks['source']})", "")
        except urllib.error.HTTPError as e:
            return (False, f"Anthropic API ({self._effective_model()})", _format_http_error(e))
        except Exception as e:
            return (False, f"Anthropic API ({self._effective_model()})", _redact(str(e)))


class GeminiAdapter(BaseAdapter):
    provider_id = "gemini"

    def _build_payload(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
                       extra=None, tools=None, include_thinking=True) -> dict:
        sys_parts: list[str] = []
        if system_prompt:
            sys_parts.append(system_prompt)
        contents: list[dict] = []
        for m in normalize_messages(messages):
            if m["role"] == "system":
                if m["text"]:
                    sys_parts.append(m["text"])
                continue
            role = "model" if m["role"] == "assistant" else "user"
            parts: list[dict] = []
            for mt, b64 in m["images"]:
                parts.append({"inlineData": {"mimeType": mt, "data": b64}})
            if m["text"]:
                parts.append({"text": m["text"]})
            if parts:
                contents.append({"role": role, "parts": parts})

        gen_cfg: dict = {
            "temperature": self.settings["temperature"],
            "maxOutputTokens": int(max_tokens or self.settings["max_tokens"] or 1024),
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        if include_thinking:
            tb = self.settings.get("thinking_budget")
            if tb is not None:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": int(tb)}
            elif json_mode and self._effective_effort() == "low" and "2.5-flash" in self._effective_model().lower():
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        body: dict = {"contents": contents, "generationConfig": gen_cfg}
        if sys_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_parts)}]}
        if tools:
            body["tools"] = tools

        ext = dict(self.settings["extra"])
        ext.update(extra or {})
        if isinstance(ext.get("generationConfig"), dict):
            gen_cfg.update(ext.pop("generationConfig"))
        body.update(ext)
        return body

    def _extract_parts_text(self, payload: dict) -> str:
        cands = payload.get("candidates") or []
        if not cands:
            return ""
        parts = ((cands[0].get("content") or {}).get("parts")) or []
        out = []
        for p in parts:
            if not isinstance(p, dict):
                continue
            if p.get("thought"):
                continue
            if p.get("text"):
                out.append(str(p["text"]))
        return "".join(out)

    def _call(self, body: dict, *, timeout_s=None, stop=None, on_delta=None) -> tuple[str, dict]:
        key = self._api_key(required=True)
        model = self._effective_model()
        if not model.startswith("models/"):
            model_path = f"models/{urllib.parse.quote(model, safe='.-_')}"
        else:
            model_path = "models/" + urllib.parse.quote(model[7:], safe=".-_")
        streaming = on_delta is not None
        action = "streamGenerateContent?alt=sse" if streaming else "generateContent"
        url = f"{self.settings['endpoint'].rstrip('/')}/{model_path}:{action}"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        with _urlopen_interruptible(req, timeout=self._effective_timeout(timeout_s),
                                    stop=stop, talked_on_cls=self.client.talked_on_cls) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if streaming and "text/event-stream" in ctype:
                chunks: list[str] = []
                usage: dict = {}
                for raw_line in _iter_resp_lines_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
                    if stop and stop():
                        raise self.client.talked_on_cls()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        ev = json.loads(data_str)
                    except ValueError:
                        continue
                    if ev.get("usageMetadata"):
                        usage = ev["usageMetadata"]
                    piece = self._extract_parts_text(ev)
                    if piece:
                        chunks.append(piece)
                        on_delta(piece)
                facts = ({"tokens": [usage.get("promptTokenCount"), usage.get("candidatesTokenCount")]}
                         if usage else {})
                return "".join(chunks), facts
            reply = _json_load_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls)
        usage = reply.get("usageMetadata") or {}
        text = self._extract_parts_text(reply)
        if streaming and text:
            on_delta(text)
        facts = ({"tokens": [usage.get("promptTokenCount"), usage.get("candidatesTokenCount")]}
                 if usage else {})
        return text, facts

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        body = self._build_payload(
            messages, system_prompt=system_prompt, json_mode=json_mode,
            max_tokens=max_tokens, extra=extra, include_thinking=True,
        )
        try:
            return self._call(body, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
        except urllib.error.HTTPError as e:
            err_msg = _format_http_error(e)
            # Graceful fallback if a model rejects thinkingConfig or responseMimeType.
            if e.code == 400:
                gen = body.get("generationConfig") or {}
                retried = False
                if "thinkingConfig" in gen:
                    gen.pop("thinkingConfig", None)
                    retried = True
                elif "responseMimeType" in gen:
                    gen.pop("responseMimeType", None)
                    retried = True
                if retried:
                    try:
                        return self._call(body, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                    except urllib.error.HTTPError as e2:
                        err_msg = _format_http_error(e2)
            raise RuntimeError(f"Gemini API error ({err_msg})") from None

    def web_search(self, system_prompt: str, user_prompt: str, *, timeout_s=None, stop=None, on_delta=None):
        """Use native Gemini Google Search grounding when available."""
        body = self._build_payload(
            [{"role": "user", "content": user_prompt}],
            system_prompt=system_prompt,
            json_mode=False,
            max_tokens=350,
            tools=[{"google_search": {}}],
            include_thinking=False,
        )
        try:
            text, facts = self._call(body, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
            if text.strip():
                return text, {**facts, "source": "gemini_search"}
        except self.client.talked_on_cls:
            raise
        except Exception:
            return None
        return None

    def check(self) -> tuple[bool, str, str]:
        ks = provider_key_status(self.cfg, self.provider_id, self.client.config_dir)
        if not ks["configured"]:
            return (
                False,
                f"Google Gemini ({self._effective_model()}): no API key",
                f"Add your key in `fogg settings --page model` or set {ks['env_var']}.",
            )
        headers = {"x-goog-api-key": self._api_key(required=True)}
        url = self.settings["endpoint"].rstrip("/") + "/models?pageSize=20"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as r:
                json.load(r)
            return (True, f"Google Gemini ({self._effective_model()}, key via {ks['source']})", "")
        except urllib.error.HTTPError as e:
            return (False, f"Google Gemini ({self._effective_model()})", _format_http_error(e))
        except Exception as e:
            return (False, f"Google Gemini ({self._effective_model()})", _redact(str(e)))


class OpenAICompatAdapter(BaseAdapter):
    """Unified adapter for OpenAI, OpenRouter, and Local/Custom OpenAI-compatible servers."""

    def __init__(self, client: "ModelClient", provider_id: str):
        self.provider_id = provider_id
        super().__init__(client)

    def _build_messages(self, messages, system_prompt: str) -> list[dict]:
        api_msgs: list[dict] = []
        if system_prompt:
            api_msgs.append({"role": "system", "content": system_prompt})
        for m in normalize_messages(messages):
            if m["images"]:
                content: list[dict] = []
                if m["text"]:
                    content.append({"type": "text", "text": m["text"]})
                for mt, b64 in m["images"]:
                    content.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}"}})
                api_msgs.append({"role": m["role"], "content": content})
            else:
                api_msgs.append({"role": m["role"], "content": m["text"]})
        return api_msgs

    def _headers(self) -> dict[str, str]:
        spec = PROVIDERS[self.provider_id]
        needs_key = bool(spec["needs_api_key"]) and not is_local_endpoint(self.settings["endpoint"])
        key = self._api_key(required=needs_key)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if self.provider_id == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/omarchy/fogg"
            headers["X-Title"] = "Fogg"
        return headers

    def _send(self, body: dict, headers: dict, *, timeout_s=None, stop=None, on_delta=None) -> tuple[str, dict]:
        streaming = on_delta is not None
        url = self.settings["endpoint"].rstrip("/") + "/chat/completions"
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        with _urlopen_interruptible(req, timeout=self._effective_timeout(timeout_s),
                                    stop=stop, talked_on_cls=self.client.talked_on_cls) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if streaming and "text/event-stream" in ctype:
                parts: list[str] = []
                usage: dict = {}
                for raw_line in _iter_resp_lines_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
                    if stop and stop():
                        raise self.client.talked_on_cls()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        ev = json.loads(payload)
                    except ValueError:
                        continue
                    if ev.get("usage"):
                        usage = ev["usage"]
                    delta = (((ev.get("choices") or [{}])[0]).get("delta") or {}).get("content") or ""
                    if delta:
                        parts.append(delta)
                        on_delta(delta)
                return "".join(parts), ({"tokens": [usage.get("prompt_tokens"), usage.get("completion_tokens")]} if usage else {})
            reply = _json_load_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls)
        usage = reply.get("usage") or {}
        msg = ((reply.get("choices") or [{}])[0].get("message") or {})
        text = msg.get("content") or ""
        if streaming and text:
            on_delta(text)
        return text, ({"tokens": [usage.get("prompt_tokens"), usage.get("completion_tokens")]} if usage else {})

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        model = self._effective_model()
        api_msgs = self._build_messages(messages, system_prompt)
        reasoning = self.provider_id == "openai" and _is_openai_reasoning_model(model)
        tok_limit = int(max_tokens or self.settings["max_tokens"] or 400)
        body: dict = {"model": model, "messages": api_msgs}
        if reasoning:
            body["max_completion_tokens"] = tok_limit
        else:
            body["temperature"] = self.settings["temperature"]
            body["max_tokens"] = tok_limit

        ext = dict(self.settings["extra"])
        if json_mode:
            ext.setdefault("response_format", {"type": "json_object"})
        else:
            ext.pop("response_format", None)
        if reasoning and "reasoning_effort" not in ext:
            eff = self._effective_effort()
            if eff in ("low", "medium", "high"):
                ext["reasoning_effort"] = eff
        body.update(ext)
        body.update(extra or {})
        if on_delta is not None:
            body["stream"] = True

        headers = self._headers()
        try:
            return self._send(body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
        except urllib.error.HTTPError as e:
            err_msg = _format_http_error(e)
            if e.code == 400:
                # Strip optional tuning fields rejected by strict/minimal servers and retry once.
                stripped = False
                for opt_key in ("response_format", "reasoning_effort"):
                    if opt_key in body:
                        body.pop(opt_key, None)
                        stripped = True
                if stripped:
                    try:
                        return self._send(body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                    except urllib.error.HTTPError as e2:
                        err_msg = _format_http_error(e2)
            label = PROVIDERS[self.provider_id]["label"]
            raise RuntimeError(f"{label} API error ({err_msg})") from None

    @staticmethod
    def _extract_responses_text(reply: dict) -> str:
        direct = reply.get("output_text")
        if isinstance(direct, str) and direct.strip():
            return direct
        parts: list[str] = []
        for item in reply.get("output") or []:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for block in item.get("content") or []:
                if isinstance(block, dict) and block.get("type") in ("output_text", "text") and block.get("text"):
                    parts.append(str(block["text"]))
        return "".join(parts)

    def _send_responses(self, body: dict, headers: dict, *, timeout_s=None, stop=None, on_delta=None) -> tuple[str, dict]:
        streaming = on_delta is not None
        url = self.settings["endpoint"].rstrip("/") + "/responses"
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        with _urlopen_interruptible(req, timeout=self._effective_timeout(timeout_s),
                                    stop=stop, talked_on_cls=self.client.talked_on_cls) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if streaming and "text/event-stream" in ctype:
                parts: list[str] = []
                usage: dict = {}
                completed_text = ""
                for raw_line in _iter_resp_lines_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
                    if stop and stop():
                        raise self.client.talked_on_cls()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        ev = json.loads(payload)
                    except ValueError:
                        continue
                    etype = ev.get("type")
                    if etype == "response.output_text.delta":
                        delta = str(ev.get("delta") or "")
                        if delta:
                            parts.append(delta)
                            on_delta(delta)
                    elif etype == "response.completed":
                        resp_obj = ev.get("response") or {}
                        if isinstance(resp_obj, dict):
                            if resp_obj.get("usage"):
                                usage = resp_obj["usage"]
                            if not parts:
                                completed_text = self._extract_responses_text(resp_obj)
                    elif etype in ("response.failed", "error"):
                        err = ev.get("error") or (ev.get("response") or {}).get("error") or ev
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        raise RuntimeError(_redact(str(msg or "OpenAI Responses error")))
                text = "".join(parts) or completed_text
                if not parts and text:
                    on_delta(text)
                facts = ({"tokens": [usage.get("input_tokens"), usage.get("output_tokens")]} if usage else {})
                return text, facts
            reply = _json_load_interruptible(r, stop=stop, talked_on_cls=self.client.talked_on_cls)
        text = self._extract_responses_text(reply)
        usage = reply.get("usage") or {}
        facts = ({"tokens": [usage.get("input_tokens"), usage.get("output_tokens")]} if usage else {})
        if streaming and text:
            on_delta(text)
        return text, facts

    def web_search(self, system_prompt: str, user_prompt: str, *, timeout_s=None, stop=None, on_delta=None):
        """Use native OpenAI Responses web_search or OpenRouter web search when available."""
        if self.provider_id == "local" or is_local_endpoint(self.settings["endpoint"]):
            return None
        model = self._effective_model()
        try:
            headers = self._headers()
            if self.provider_id == "openai":
                body: dict = {
                    "model": model,
                    "input": user_prompt,
                    "tools": [{"type": "web_search", "search_context_size": "low"}],
                    "max_output_tokens": 400,
                }
                if system_prompt:
                    body["instructions"] = system_prompt
                if _is_openai_reasoning_model(model):
                    eff = self._effective_effort()
                    if eff in ("low", "medium", "high"):
                        body["reasoning"] = {"effort": eff}
                if on_delta is not None:
                    body["stream"] = True
                try:
                    text, facts = self._send_responses(body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                except urllib.error.HTTPError as e:
                    if e.code != 400:
                        return None
                    retry_body = dict(body)
                    retry_body["tools"] = [{"type": "web_search"}]
                    retry_body.pop("reasoning", None)
                    text, facts = self._send_responses(retry_body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                if text.strip():
                    return text, {**facts, "source": "openai_search"}
                return None

            if self.provider_id == "openrouter":
                api_msgs = self._build_messages([{"role": "user", "content": user_prompt}], system_prompt)
                body = {
                    "model": model,
                    "messages": api_msgs,
                    "temperature": self.settings["temperature"],
                    "max_tokens": 400,
                    "tools": [{"type": "openrouter:web_search", "parameters": {"max_results": 5}}],
                }
                if on_delta is not None:
                    body["stream"] = True
                try:
                    text, facts = self._send(body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                except urllib.error.HTTPError as e:
                    if e.code not in (400, 404, 422):
                        return None
                    fallback_body = {
                        "model": model,
                        "messages": api_msgs,
                        "temperature": self.settings["temperature"],
                        "max_tokens": 400,
                        "plugins": [{"id": "web", "max_results": 5}],
                    }
                    if on_delta is not None:
                        fallback_body["stream"] = True
                    text, facts = self._send(fallback_body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                if text.strip():
                    return text, {**facts, "source": "openrouter_search"}
                return None
        except self.client.talked_on_cls:
            raise
        except Exception:
            return None
        return None

    def prepare(self, system_prompt: str, settle: float = 0.0):
        if self.settings.get("prewarm", False):
            try:
                self.chat(
                    [{"role": "user", "content": ""}],
                    system_prompt=system_prompt,
                    json_mode=True,
                    max_tokens=1,
                    timeout_s=min(self._effective_timeout(), 5.0),
                )
            except Exception:
                pass
        return None

    def check(self) -> tuple[bool, str, str]:
        spec = PROVIDERS[self.provider_id]
        ks = provider_key_status(self.cfg, self.provider_id, self.client.config_dir)
        ep = self.settings["endpoint"].rstrip("/")
        model = self._effective_model()
        if ks["needs_key"] and not ks["configured"]:
            return (
                False,
                f"{spec['label']} ({model}): no API key",
                f"Add your key in `fogg settings --page model` or set {ks['env_var']}.",
            )
        headers = self._headers()
        try:
            with urllib.request.urlopen(urllib.request.Request(ep + "/models", headers=headers), timeout=5) as r:
                data = json.load(r)
            ids = [x.get("id") for x in (data.get("data") or []) if isinstance(x, dict)]
            if is_local_endpoint(ep) and ids and model not in ids:
                return (
                    False,
                    f"model {model} at {ep}",
                    f"the server offers: {', '.join(map(str, ids[:12]))}",
                )
            suffix = f", key via {ks['source']}" if ks["configured"] else f" at {ep}"
            return (True, f"{spec['label']} ({model}{suffix})", "")
        except urllib.error.HTTPError as e:
            return (False, f"{spec['label']} endpoint {ep}", _format_http_error(e))
        except Exception as e:
            return (
                False,
                f"{spec['label']} endpoint {ep}",
                f"{_redact(str(e))}. Until it answers, Fogg can only say that it could not reach the model.",
            )


# ----------------------------------------------------------- ModelClient --


class ModelClient:
    """Single provider-agnostic client abstraction for all fogg LLM calls."""

    def __init__(
        self,
        cfg: dict,
        *,
        provider: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        timeout_s: float | None = None,
        config_dir: str = "",
        claude_brain_factory=None,
        talked_on_cls=RuntimeError,
    ):
        self.cfg = cfg or {}
        self.provider = normalize_provider(provider) if provider else provider_of(self.cfg)
        self.model_override = str(model or "").strip() or None
        self.effort_override = str(effort or "").strip() or None
        self.timeout_override = float(timeout_s) if timeout_s is not None else None
        self.config_dir = config_dir or os.path.join(
            os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "fogg"
        )
        self.claude_brain_factory = claude_brain_factory
        self.talked_on_cls = talked_on_cls
        self.adapter = self._build_adapter()

    def _build_adapter(self) -> BaseAdapter:
        if self.provider == "claude":
            return ClaudeCLIAdapter(self)
        if self.provider == "anthropic":
            return AnthropicAdapter(self)
        if self.provider == "gemini":
            return GeminiAdapter(self)
        return OpenAICompatAdapter(self, self.provider)

    @property
    def model(self) -> str:
        return self.adapter._effective_model()

    def describe(self) -> str:
        return self.adapter.describe()

    def prepare(self, system_prompt: str, settle: float = 0.0):
        return self.adapter.prepare(system_prompt, settle=settle)

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        return self.adapter.chat(
            messages,
            system_prompt=system_prompt,
            json_mode=json_mode,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            extra=extra,
            stop=stop,
            on_delta=on_delta,
        )

    def ask_text(self, system_prompt: str, user_prompt: str, *, images=None,
                 max_tokens=600, timeout_s=None, stop=None, on_delta=None) -> tuple[str, dict]:
        msg = {"role": "user", "content": user_prompt}
        if images:
            msg["images"] = images
        return self.chat(
            [msg],
            system_prompt=system_prompt,
            json_mode=False,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            stop=stop,
            on_delta=on_delta,
        )

    def route(self, system_prompt: str, user_prompt: str, *, brain=None,
              max_tokens=None, timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        tuned = tune_routing_prompt(self.provider, system_prompt, self.cfg)
        if self.provider == "claude" and brain is not None:
            return brain.ask(user_prompt, stop=stop, on_delta=on_delta)
        return self.chat(
            [{"role": "user", "content": user_prompt}],
            system_prompt=tuned,
            json_mode=True,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            extra=extra,
            stop=stop,
            on_delta=on_delta,
        )

    def web_search(self, system_prompt: str, user_prompt: str, *, timeout_s=None, stop=None, on_delta=None):
        return self.adapter.web_search(
            system_prompt, user_prompt, timeout_s=timeout_s, stop=stop, on_delta=on_delta
        )

    def check(self) -> tuple[bool, str, str]:
        return self.adapter.check()
