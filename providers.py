"""Provider-agnostic LLM client layer for fogg (Python standard library only).

Supports a single client abstraction (`ModelClient`) backed by per-provider adapters:
  - claude:      Claude Code CLI (local signed-in `claude`, no API key)
  - codex:       OpenAI Codex CLI (local signed-in `codex`, no API key)
  - opencode:    OpenCode CLI (local `opencode` using your configured providers, no API key)
  - antigravity: Google Antigravity CLI (local signed-in `agy`, no API key)
  - gemini:      Google Gemini REST API (Gemini 2.5 Flash / Pro / custom models via API key)
  - anthropic:   Anthropic Messages API (Claude Opus / Sonnet / Haiku via API key)
  - openai:      OpenAI Chat Completions API (GPT-4.1 / GPT-4o / o4-mini or custom endpoint)
  - openrouter:  OpenRouter multi-provider gateway (200+ models via one API key)
  - local:       Local / custom OpenAI-compatible server (Ollama, llama.cpp, vLLM, LM Studio)
"""

from __future__ import annotations

import atexit
import base64
from datetime import datetime, timezone
import hashlib
import http.client
import ipaddress
import json
import os
import queue
import re
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


CLI_PROVIDERS = ("claude", "codex", "opencode", "antigravity")
PROVIDER_ORDER = ("claude", "codex", "opencode", "antigravity", "gemini", "anthropic", "openai", "openrouter", "local")
# Quality-first priority order for automatic fallback (never sorted by lowest usage %):
# Opus 5.5 (`claude`) -> Gemini 4 Neon (`antigravity`) -> Codex -> direct APIs -> aggregators -> local.
FALLBACK_PROVIDER_ORDER = ("claude", "antigravity", "codex", "anthropic", "gemini", "openai", "opencode", "openrouter", "local")

PROVIDER_ALIASES = {
    "claude-code": "claude",
    "claude_code": "claude",
    "claude-cli": "claude",
    "claude_cli": "claude",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "openai-codex": "codex",
    "openai_codex": "codex",
    "open-code": "opencode",
    "open_code": "opencode",
    "opencode-cli": "opencode",
    "opencode_cli": "opencode",
    "agy": "antigravity",
    "agy-cli": "antigravity",
    "agy_cli": "antigravity",
    "antigravity-cli": "antigravity",
    "antigravity_cli": "antigravity",
    "google-antigravity": "antigravity",
    "google_antigravity": "antigravity",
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
        "is_cli": True,
        "default_command": ["claude"],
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
            ("Opus 5.5 (Most Capable)", "opus"),
            ("Sonnet (Balanced)", "sonnet"),
            ("Haiku (Fastest)", "haiku"),
        ],
    },
    "codex": {
        "id": "codex",
        "label": "Codex CLI",
        "short_label": "Codex",
        "description": "Local `codex` CLI using your signed-in ChatGPT/Codex subscription — no API key needed.",
        "is_cli": True,
        "default_command": ["codex"],
        "needs_api_key": False,
        "supports_endpoint": False,
        "supports_effort": True,
        "supports_prewarm": False,
        "default_endpoint": "",
        "default_model": "default",
        "default_web_model": "",
        "default_api_key_env": "",
        "fallback_api_key_envs": (),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("CLI Default", "default"),
            ("GPT-5.4", "gpt-5.4"),
            ("GPT-5.3 Codex", "gpt-5.3-codex"),
            ("o4-mini", "o4-mini"),
        ],
    },
    "opencode": {
        "id": "opencode",
        "label": "OpenCode CLI",
        "short_label": "OpenCode",
        "description": "Local `opencode` CLI using your configured OpenCode account/providers — no API key needed.",
        "is_cli": True,
        "default_command": ["opencode"],
        "needs_api_key": False,
        "supports_endpoint": False,
        "supports_effort": False,
        "supports_prewarm": False,
        "default_endpoint": "",
        "default_model": "default",
        "default_web_model": "",
        "default_api_key_env": "",
        "fallback_api_key_envs": (),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("CLI Default", "default"),
            ("Claude Sonnet 4.5", "anthropic/claude-sonnet-4-5"),
            ("GPT-5.4", "openai/gpt-5.4"),
            ("Gemini 2.5 Flash", "google/gemini-2.5-flash"),
        ],
    },
    "antigravity": {
        "id": "antigravity",
        "label": "Antigravity CLI (agy)",
        "short_label": "Antigravity",
        "description": "Local `agy` CLI using your signed-in Google Antigravity subscription — no API key needed.",
        "is_cli": True,
        "default_command": ["agy"],
        "needs_api_key": False,
        "supports_endpoint": False,
        "supports_effort": True,
        "supports_prewarm": False,
        "default_endpoint": "",
        "default_model": "gemini-4-neon",
        "default_web_model": "",
        "default_api_key_env": "",
        "fallback_api_key_envs": (),
        "default_max_tokens": 2048,
        "default_temperature": 0.0,
        "presets": [
            ("Gemini 4 Neon", "gemini-4-neon"),
            ("Claude Opus 5.5", "claude-opus-5-5"),
            ("Claude Sonnet 5.5", "claude-sonnet-5-5"),
            ("Gemini 4 Carbon", "gemini-4-carbon"),
            ("CLI Default", "default"),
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
    "codex": (
        "Formatting: Reply directly with ONLY one raw JSON object starting with { and ending with }. "
        'Never invoke tools, shell commands, or markdown code fences. Always put "route" before "args".'
    ),
    "opencode": (
        "Formatting: Reply directly with ONLY one raw JSON object starting with { and ending with }. "
        'Never invoke tools, shell commands, or markdown code fences. Always put "route" before "args".'
    ),
    "antigravity": (
        "Formatting: Reply directly with ONLY one raw JSON object starting with { and ending with }. "
        'Never invoke tools, shell commands, or markdown code fences. Always put "route" before "args".'
    ),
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


def clean_model_name(model) -> str:
    """Strip a model name; a stringified Python None/null means "unset"."""
    m = str(model or "").strip()
    return "" if m.lower() in ("none", "null") else m


AGY_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def agy_model_args(model, effort) -> list[str]:
    """`--model`/`--effort` flags for `agy`.

    An unset model ("", "default", "None") is omitted so agy uses its own default, and
    `--effort` is only sent alongside an explicit model: agy rejects `--effort` otherwise.
    """
    m = clean_model_name(model)
    if not m or m.lower() == "default":
        return []
    e = str(effort or "").strip().lower()
    return ["--model", m] + (["--effort", e] if e in AGY_EFFORTS else [])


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


def is_loopback_url(url: str) -> bool:
    """Return True only for http(s) URLs targeting a strict loopback host (never 0.0.0.0 or *.local)."""
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_loopback_target(url: str) -> tuple[str, str, int, str]:
    """Validate `url` resolves strictly to loopback and return `(scheme, connect_ip, port, host_header)`."""
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError as exc:
        raise urllib.error.URLError(f"Invalid URL in local-only mode: {exc}") from None
    if not is_loopback_url(url) or not p.hostname:
        raise urllib.error.URLError(f"Refused non-loopback URL in local-only mode: {url}")
    scheme = p.scheme.lower()
    host = p.hostname
    port = p.port or (443 if scheme == "https" else 80)
    try:
        ip_obj = ipaddress.ip_address(host)
        if not ip_obj.is_loopback:
            raise urllib.error.URLError(f"Refused non-loopback address in local-only mode: {host}")
        connect_ip = ip_obj.compressed
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise urllib.error.URLError(f"Loopback resolution failed for {host}: {exc}") from None
        if not infos:
            raise urllib.error.URLError(f"Loopback resolution returned no addresses for {host}")
        resolved_ips: list[str] = []
        for info in infos:
            addr = info[4][0].split("%", 1)[0]
            try:
                addr_obj = ipaddress.ip_address(addr)
            except ValueError:
                raise urllib.error.URLError(f"Refused non-IP loopback resolution for {host}: {addr}") from None
            if not addr_obj.is_loopback:
                raise urllib.error.URLError(f"Refused non-loopback resolution for {host}: {addr}")
            resolved_ips.append(addr_obj.compressed)
        connect_ip = next((ip for ip in resolved_ips if ":" not in ip), resolved_ips[0])
    default_port = 443 if scheme == "https" else 80
    fmt_host = f"[{host}]" if ":" in host else host
    host_header = fmt_host if port == default_port else f"{fmt_host}:{port}"
    return scheme, connect_ip, port, host_header


_DEFAULT_ZERO_THINK = "<think>\n\n</think>\n\n"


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
    model = clean_model_name(sec.get("model")) or spec["default_model"]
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

    raw_cp = sec.get("cache_prompt", prov == "local")
    cache_prompt = raw_cp if isinstance(raw_cp, bool) else (str(raw_cp).strip().lower() in ("1", "true", "yes", "on"))
    raw_stp = sec.get("stop_think_prefix", "")
    stop_think_prefix = _DEFAULT_ZERO_THINK if raw_stp is True else (str(raw_stp) if isinstance(raw_stp, str) and raw_stp else "")
    raw_zts = sec.get("zero_think_suffix", "")
    zero_think_suffix = _DEFAULT_ZERO_THINK if raw_zts is True else (str(raw_zts) if isinstance(raw_zts, str) and raw_zts else "")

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
        "cache_prompt": cache_prompt,
        "stop_think_prefix": stop_think_prefix,
        "zero_think_suffix": zero_think_suffix,
        "prompt_suffix": str(sec.get("prompt_suffix") or "").strip(),
        "thinking_budget": thinking_budget,
        "timeout_s": float(m.get("timeout_s", 20) or 20),
    }
    if spec.get("is_cli"):
        cmd = sec.get("command", spec.get("default_command") or [prov])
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


# ------------------------------------------- Model fallback & cooldowns --

_HARD_QUOTA_PATTERNS = (
    "5-hour limit",
    "5 hour limit",
    "weekly limit",
    "daily limit",
    "monthly limit",
    "out of usage credits",
    "credit balance",
    "insufficient_quota",
    "exceeded your current quota",
    "usage cap",
    "limit reached",
    "hit your limit",
    "billing",
)

_RATE_LIMIT_PATTERNS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "http 429",
    "429",
    "http 529",
    "529",
    "overloaded",
    "resource_exhausted",
    "usage limit",
    "quota",
    "throttl",
    "capacity",
)

_AUTH_ERROR_PATTERNS = (
    "not logged in",
    "not signed in",
    "authentication required",
    "please sign in",
    "claude login",
    "codex login",
    "invalid api key",
    "no api key",
    "api key",
    "unauthorized",
    "http 401",
    "http 403",
    "forbidden",
    "token expired",
)

_COOLDOWN_LOCK = threading.Lock()


def is_rate_limit_error(err) -> bool:
    """Return True when `err` looks like a quota, credit, or rate-limit failure."""
    low = str(err or "").lower()
    if not low:
        return False
    return any(tok in low for tok in _HARD_QUOTA_PATTERNS) or any(tok in low for tok in _RATE_LIMIT_PATTERNS)


def is_auth_error(err) -> bool:
    """Return True when `err` looks like missing/expired login or API key auth."""
    low = str(err or "").lower()
    if not low:
        return False
    return any(tok in low for tok in _AUTH_ERROR_PATTERNS)


def classify_provider_cooldown_s(err) -> tuple[float, str]:
    """Return (cooldown_seconds, kind) for a failed provider error."""
    low = str(err or "").lower()
    if any(tok in low for tok in _HARD_QUOTA_PATTERNS):
        return 600.0, "quota"
    if any(tok in low for tok in _RATE_LIMIT_PATTERNS):
        return 180.0, "rate_limit"
    if any(tok in low for tok in _AUTH_ERROR_PATTERNS):
        return 300.0, "auth"
    if "timeout" in low or "timed out" in low:
        return 60.0, "timeout"
    return 60.0, "error"


def normalize_fallback_setting(raw) -> str | list[str]:
    """Normalize `[model].fallback` to `'auto'`, `'off'`, or a deduplicated list of provider IDs."""
    if raw is None or raw is True:
        return "auto"
    if raw is False:
        return "off"
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for item in raw:
            tok = str(item or "").strip().lower()
            if not tok or tok in ("off", "none", "disabled", "false"):
                continue
            if tok == "auto":
                return "auto"
            canon = PROVIDER_ALIASES.get(tok, tok)
            if canon in PROVIDERS and canon not in out:
                out.append(canon)
        return out if out else "off"
    s = str(raw).strip().lower()
    if not s or s in ("off", "none", "disabled", "false"):
        return "off"
    if s in ("auto", "true"):
        return "auto"
    parts = [p.strip() for p in re.split(r"[\s,]+", s) if p.strip()]
    out = []
    for tok in parts:
        canon = PROVIDER_ALIASES.get(tok, tok)
        if canon in PROVIDERS and canon not in out:
            out.append(canon)
    return out if out else "off"


def fallback_setting_of(cfg: dict) -> str | list[str]:
    """Return normalized model fallback setting: `'auto'`, `'off'`, or `[provider_id, ...]`."""
    m = (cfg or {}).get("model", {}) if isinstance(cfg, dict) else {}
    if "fallback" not in m:
        return "auto"
    return normalize_fallback_setting(m.get("fallback"))


def _local_endpoint_tcp_reachable(url: str, timeout: float = 0.15) -> bool:
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        host = p.hostname or ""
        if not host:
            return False
        port = p.port or (443 if p.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


_OMARCHY_AGENT_ID_MAP = {
    "claude": "claude",
    "antigravity": "agy",
    "codex": "codex",
    "opencode": "opencode",
    "openrouter": "openrouter",
    "local": "local",
}

_OMARCHY_USAGE_FRESH_S = 1800.0


def omarchy_agents_usage_dir() -> str:
    """Return the Omarchy Agents widget usage directory (or sandbox override via env)."""
    override = os.environ.get("FOGG_OMARCHY_AGENTS_DIR")
    if override is not None:
        return override.strip()
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(state_home, "omarchy", "agents", "usage")


def _parse_iso_timestamp(value) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            v = float(value)
            if v <= 0:
                return None
            return v / 1000.0 if v > 1e12 else v
        s = str(value).strip()
        if not s:
            return None
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
        return ts if ts > 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def omarchy_agent_status(
    provider: str,
    *,
    usage_dir: str | None = None,
    now: float | None = None,
) -> dict | None:
    """Read Omarchy Agents widget status/quota JSON for `provider`, if present.

    Reads the public JSON records written by `omarchy-agent-usage-update` under
    `$XDG_STATE_HOME/omarchy/agents/usage/<id>.json`. Returns None if absent.
    """
    prov = normalize_provider(provider)
    agent_id = _OMARCHY_AGENT_ID_MAP.get(prov)
    if not agent_id:
        return None
    udir = omarchy_agents_usage_dir() if usage_dir is None else str(usage_dir or "").strip()
    if not udir:
        return None
    fp = os.path.join(udir, f"{agent_id}.json")
    try:
        with open(fp, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    ts = time.time() if now is None else float(now)
    ready = data.get("ready") is True
    usage_status = str(data.get("usageStatusText") or "").strip()
    auth_help = str(data.get("authHelpText") or "").strip()
    limits_stale = bool(data.get("limitsStale", False))
    updated_at = _parse_iso_timestamp(data.get("updatedAt")) or 0.0
    fetched_at = _parse_iso_timestamp(data.get("limitsFetchedAt")) or updated_at
    fresh = (not limits_stale) and (fetched_at > 0) and ((ts - fetched_at) <= _OMARCHY_USAGE_FRESH_S)

    low_st = usage_status.lower()
    needs_auth = (not ready) or any(
        tok in low_st for tok in ("waiting for auth", "not signed in", "sign in", "expired", "lapsed", "refused")
    )

    limits_out: list[dict] = []
    max_percent = -1.0
    exhausted = False
    exhausted_reason = ""
    for raw_lim in data.get("limits") or ():
        if not isinstance(raw_lim, dict):
            continue
        pct = raw_lim.get("percent")
        if pct is None or isinstance(pct, bool):
            continue
        try:
            pct_f = float(pct)
        except (TypeError, ValueError):
            continue
        label = str(raw_lim.get("label") or raw_lim.get("title") or "Usage").strip()
        resets_ts = _parse_iso_timestamp(raw_lim.get("resetsAt"))
        # Ignore a limit window whose reset time has already passed.
        if resets_ts is not None and resets_ts <= ts:
            continue
        limits_out.append({"label": label, "percent": pct_f, "resets_at": resets_ts})
        if pct_f > max_percent:
            max_percent = pct_f
        if fresh and pct_f >= 0.995 and not exhausted:
            exhausted = True
            exhausted_reason = f"{PROVIDERS[prov]['short_label']} {label} limit reached (100%)"

    return {
        "provider": prov,
        "agent_id": agent_id,
        "name": str(data.get("name") or PROVIDERS[prov]["short_label"]),
        "ready": ready,
        "needs_auth": needs_auth,
        "usage_status": usage_status,
        "auth_help": auth_help,
        "limits_stale": limits_stale,
        "fresh": fresh,
        "limits": limits_out,
        "max_percent": max_percent if max_percent >= 0 else None,
        "exhausted": exhausted,
        "exhausted_reason": exhausted_reason,
    }


def omarchy_agents_summary(*, usage_dir: str | None = None, now: float | None = None) -> dict[str, dict]:
    """Return Omarchy Agents widget status dicts keyed by Fogg provider ID."""
    out: dict[str, dict] = {}
    for pid in _OMARCHY_AGENT_ID_MAP:
        st = omarchy_agent_status(pid, usage_dir=usage_dir, now=now)
        if st is not None:
            out[pid] = st
    return out


_ORIG_SHUTIL_WHICH = shutil.which
_ORIG_OMARCHY_AGENT_STATUS = omarchy_agent_status
_ORIG_OMARCHY_AGENTS_SUMMARY = omarchy_agents_summary
_PROVIDER_READY_TTL_S = 30.0


def provider_ready_cache_path(run_dir: str) -> str:
    return os.path.join(run_dir, "provider_ready.json") if run_dir else ""


def _stat_fp(path: str) -> list:
    if not path:
        return ["", None, None]
    try:
        st = os.stat(path)
        return [path, st.st_mtime_ns, st.st_size]
    except OSError:
        return [path, None, None]


def _provider_ready_cache_mocked() -> bool:
    return (
        shutil.which is not _ORIG_SHUTIL_WHICH
        or omarchy_agents_summary is not _ORIG_OMARCHY_AGENTS_SUMMARY
        or omarchy_agent_status is not _ORIG_OMARCHY_AGENT_STATUS
    )


def _provider_ready_fingerprint(cfg: dict, config_dir: str) -> tuple[str, dict]:
    cfg_path = os.environ.get("FOGG_CONFIG", "").strip() or (
        os.path.join(config_dir, "config.toml") if config_dir else ""
    )
    config_fp = _stat_fp(cfg_path)

    keys_dir = os.path.join(config_dir, "keys") if config_dir else ""
    keys_dir_fp = _stat_fp(keys_dir)
    keys_files_fp: list[list] = []
    if keys_dir and keys_dir_fp[1] is not None:
        try:
            for fn in sorted(os.listdir(keys_dir)):
                if fn.endswith(".key"):
                    keys_files_fp.append(_stat_fp(os.path.join(keys_dir, fn)))
        except OSError:
            pass

    usage_dir = omarchy_agents_usage_dir()
    usage_fp = [_stat_fp(usage_dir)]
    if usage_dir and usage_fp[0][1] is not None:
        for agent_id in sorted(set(_OMARCHY_AGENT_ID_MAP.values())):
            usage_fp.append(_stat_fp(os.path.join(usage_dir, f"{agent_id}.json")))

    path_hash = hashlib.sha256(os.environ.get("PATH", "").encode("utf-8", "replace")).hexdigest()[:16]

    cfg_sig: dict[str, list] = {}
    env_vars: set[str] = set()
    for pid, spec in PROVIDERS.items():
        ps = provider_settings(cfg, pid)
        if spec.get("default_api_key_env"):
            env_vars.add(spec["default_api_key_env"])
        for fb in spec.get("fallback_api_key_envs") or ():
            env_vars.add(fb)
        if ps.get("api_key_env"):
            env_vars.add(ps["api_key_env"])
        key_file_fp = _stat_fp(os.path.expanduser(ps["api_key_file"])) if ps.get("api_key_file") else None
        cfg_sig[pid] = [
            ps.get("command") if spec.get("is_cli") else None,
            bool(ps.get("api_key")),
            key_file_fp,
            ps.get("api_key_env", ""),
            ps.get("endpoint", ""),
        ]

    # Hash env key presence/state without ever persisting raw secrets.
    env_state = [
        (var, bool(os.environ.get(var, "").strip()))
        for var in sorted(env_vars)
    ]
    ctx_env = [
        os.environ.get(k, "")
        for k in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "FOGG_CONFIG", "FOGG_OMARCHY_AGENTS_DIR")
    ]
    fp_obj = {
        "config": config_fp,
        "keys_dir": keys_dir_fp,
        "keys_files": keys_files_fp,
        "usage": usage_fp,
        "path_hash": path_hash,
        "cfg": cfg_sig,
        "env": env_state,
        "ctx": ctx_env,
    }
    digest = hashlib.sha256(json.dumps(fp_obj, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    meta = {
        "config_mtime": config_fp[1],
        "keys_dir_mtime": keys_dir_fp[1],
        "path_hash": path_hash,
    }
    return digest, meta


def _omarchy_map_has_expired_reset(omap: dict, now: float) -> bool:
    for st in (omap or {}).values():
        if not isinstance(st, dict):
            continue
        for lim in st.get("limits") or ():
            if isinstance(lim, dict):
                rt = lim.get("resets_at")
                if isinstance(rt, (int, float)) and rt <= now:
                    return True
    return False


def _load_or_build_provider_ready(
    cfg: dict,
    config_dir: str,
    run_dir: str,
    *,
    now: float | None = None,
) -> dict | None:
    """Load or refresh stat-fingerprinted `RUN/provider_ready.json` readiness snapshot.

    Automatically bypassed when `run_dir` is empty or when `shutil.which` /
    `omarchy_agents_summary` / `omarchy_agent_status` are monkeypatched in tests.
    """
    if not run_dir or _provider_ready_cache_mocked():
        return None
    cache_path = provider_ready_cache_path(run_dir)
    fp, meta = _provider_ready_fingerprint(cfg, config_dir)
    ts_now = time.time() if now is None else float(now)

    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
        if (
            isinstance(data, dict)
            and data.get("v") == 1
            and data.get("fp") == fp
            and isinstance(data.get("cli_ready"), dict)
            and isinstance(data.get("key_ready"), dict)
            and isinstance(data.get("omarchy_map"), dict)
        ):
            cached_ts = float(data.get("ts") or 0.0)
            if cached_ts > 0 and (cached_ts - 1.0) <= ts_now <= (cached_ts + _PROVIDER_READY_TTL_S):
                if not _omarchy_map_has_expired_reset(data["omarchy_map"], ts_now):
                    return data
    except (OSError, ValueError, TypeError):
        pass

    omap = omarchy_agents_summary(now=ts_now)
    cli_ready: dict[str, bool] = {}
    key_ready: dict[str, bool] = {}
    for pid, spec in PROVIDERS.items():
        if spec.get("is_cli"):
            ps = provider_settings(cfg, pid)
            cmd = (ps.get("command") or spec.get("default_command") or [pid])[0]
            cli_ready[pid] = bool(shutil.which(os.path.expanduser(str(cmd))))
        elif pid != "local":
            ks = provider_key_status(cfg, pid, config_dir)
            key_ready[pid] = (not ks["needs_key"]) or ks["configured"]

    payload = {
        "v": 1,
        "ts": ts_now,
        "fp": fp,
        "config_mtime": meta["config_mtime"],
        "keys_dir_mtime": meta["keys_dir_mtime"],
        "path_hash": meta["path_hash"],
        "cli_ready": cli_ready,
        "key_ready": key_ready,
        "omarchy_map": omap,
    }
    tmp = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(run_dir, mode=0o700, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, cache_path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return payload


def _provider_ready_for_fallback(
    cfg: dict,
    pid: str,
    config_dir: str,
    *,
    explicit: bool = False,
    probe_local: bool = True,
    omarchy_map: dict[str, dict] | None = None,
    ready_snap: dict | None = None,
) -> bool:
    spec = PROVIDERS[pid]
    if spec.get("is_cli"):
        if ready_snap is not None and pid in ready_snap.get("cli_ready", {}):
            if not ready_snap["cli_ready"][pid]:
                return False
        else:
            ps = provider_settings(cfg, pid)
            cmd = (ps.get("command") or spec.get("default_command") or [pid])[0]
            if not shutil.which(os.path.expanduser(str(cmd))):
                return False
        if not explicit:
            # Consult Omarchy Agents widget readiness when available so unauthenticated
            # CLIs (e.g. codex "Waiting for auth") are skipped automatically.
            if omarchy_map is not None:
                ost = omarchy_map.get(pid)
            elif ready_snap is not None:
                ost = ready_snap.get("omarchy_map", {}).get(pid)
            else:
                ost = omarchy_agent_status(pid)
            if ost is not None and ost["needs_auth"]:
                return False
        return True
    if pid == "local":
        if explicit:
            return True
        if not probe_local:
            return False
        ep = provider_settings(cfg, "local").get("endpoint") or "http://127.0.0.1:11434/v1"
        return _local_endpoint_tcp_reachable(ep)
    if ready_snap is not None and pid in ready_snap.get("key_ready", {}):
        return bool(ready_snap["key_ready"][pid])
    ks = provider_key_status(cfg, pid, config_dir)
    return (not ks["needs_key"]) or ks["configured"]


def fallback_candidates(
    cfg: dict,
    primary: str | None = None,
    config_dir: str = "",
    *,
    probe_local: bool = True,
    omarchy_map: dict[str, dict] | None = None,
    run_dir: str = "",
    _ready_snap: dict | None = None,
) -> list[str]:
    """Return ordered list of ready fallback provider IDs for `primary`."""
    prim = normalize_provider(primary) if primary else provider_of(cfg)
    setting = fallback_setting_of(cfg)
    if setting == "off":
        return []
    snap = _ready_snap
    if snap is None and run_dir:
        snap = _load_or_build_provider_ready(cfg, config_dir, run_dir)
    if setting == "auto":
        if omarchy_map is not None:
            omap = omarchy_map
        elif snap is not None:
            omap = snap["omarchy_map"]
        else:
            omap = omarchy_agents_summary()
        ready = [
            pid for pid in FALLBACK_PROVIDER_ORDER
            if pid != prim and _provider_ready_for_fallback(
                cfg, pid, config_dir, explicit=False, probe_local=probe_local, omarchy_map=omap, ready_snap=snap,
            )
        ]
        if not omap or len(ready) <= 1:
            return ready
        # Preserve strict quality priority (FALLBACK_PROVIDER_ORDER); only demote
        # providers whose Omarchy Agents widget reports an active 100% quota limit.
        order_idx = {pid: i for i, pid in enumerate(FALLBACK_PROVIDER_ORDER)}
        return sorted(
            ready,
            key=lambda pid: (1 if (omap.get(pid) or {}).get("exhausted") else 0, order_idx[pid]),
        )
    return [
        pid for pid in setting
        if pid != prim and pid in PROVIDERS and _provider_ready_for_fallback(
            cfg, pid, config_dir, explicit=True, probe_local=probe_local, ready_snap=snap,
        )
    ]


def cooldown_file_path(run_dir: str) -> str:
    return os.path.join(run_dir, "provider_cooldowns.json") if run_dir else ""


def _read_cooldowns_unlocked(run_dir: str) -> dict:
    path = cooldown_file_path(run_dir)
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cooldowns_unlocked(run_dir: str, data: dict) -> None:
    path = cooldown_file_path(run_dir)
    if not path:
        return
    try:
        os.makedirs(run_dir, mode=0o700, exist_ok=True)
        if not data:
            try:
                os.unlink(path)
            except OSError:
                pass
            return
        fd, tmp = tempfile.mkstemp(prefix=".provider-cooldown-", suffix=".tmp", dir=run_dir)
        try:
            os.chmod(tmp, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    except OSError:
        pass


def active_provider_cooldowns(run_dir: str, now: float | None = None) -> dict[str, dict]:
    """Return active (non-expired) cooldown entries keyed by provider ID."""
    if not run_dir:
        return {}
    ts = time.time() if now is None else float(now)
    with _COOLDOWN_LOCK:
        raw = _read_cooldowns_unlocked(run_dir)
        active: dict[str, dict] = {}
        pruned = False
        for pid, entry in raw.items():
            if not isinstance(entry, dict):
                pruned = True
                continue
            try:
                until = float(entry.get("until") or 0.0)
            except (TypeError, ValueError):
                pruned = True
                continue
            if until > ts:
                active[pid] = {
                    "provider": pid,
                    "until": until,
                    "remaining_s": max(0.0, until - ts),
                    "recorded_at": float(entry.get("recorded_at") or 0.0),
                    "reason": str(entry.get("reason") or ""),
                    "kind": str(entry.get("kind") or "error"),
                }
            else:
                pruned = True
        if pruned:
            _write_cooldowns_unlocked(run_dir, {k: {kk: vv for kk, vv in v.items() if kk != "remaining_s"} for k, v in active.items()})
        return active


def get_provider_cooldown(provider: str, run_dir: str, now: float | None = None) -> dict | None:
    if not run_dir:
        return None
    prov = normalize_provider(provider)
    return active_provider_cooldowns(run_dir, now=now).get(prov)


def record_provider_cooldown(
    provider: str,
    reason: str,
    run_dir: str,
    *,
    duration_s: float | None = None,
    now: float | None = None,
) -> dict | None:
    """Temporarily mark `provider` in cooldown so follow-up turns skip it immediately."""
    if not run_dir:
        return None
    prov = normalize_provider(provider)
    ts = time.time() if now is None else float(now)
    auto_s, kind = classify_provider_cooldown_s(reason)
    dur = float(duration_s) if duration_s is not None else auto_s
    if dur <= 0:
        return None
    entry = {
        "provider": prov,
        "until": ts + dur,
        "recorded_at": ts,
        "reason": _redact(str(reason or ""))[:200],
        "kind": kind,
    }
    with _COOLDOWN_LOCK:
        data = _read_cooldowns_unlocked(run_dir)
        data = {
            k: v for k, v in data.items()
            if isinstance(v, dict) and float(v.get("until") or 0.0) > ts
        }
        data[prov] = entry
        _write_cooldowns_unlocked(run_dir, data)
    return {**entry, "remaining_s": dur}


def clear_provider_cooldown(provider: str, run_dir: str) -> None:
    if not run_dir:
        return
    prov = normalize_provider(provider)
    with _COOLDOWN_LOCK:
        data = _read_cooldowns_unlocked(run_dir)
        if prov in data:
            data.pop(prov, None)
            _write_cooldowns_unlocked(run_dir, data)


def clear_all_provider_cooldowns(run_dir: str) -> None:
    if not run_dir:
        return
    with _COOLDOWN_LOCK:
        _write_cooldowns_unlocked(run_dir, {})


def _provider_paused_state(
    pid: str,
    cds: dict[str, dict],
    omap: dict[str, dict],
) -> dict | None:
    if pid in cds:
        return cds[pid]
    ost = omap.get(pid)
    if ost and ost.get("exhausted"):
        return {
            "provider": pid,
            "reason": ost["exhausted_reason"],
            "kind": "quota",
            "source": "omarchy_agents",
        }
    return None


def _describe_provider_model(cfg: dict, provider: str, model: str | None = None) -> str:
    prov = normalize_provider(provider)
    spec = PROVIDERS[prov]
    ps = provider_settings(cfg, prov)
    eff_model = (str(model).strip() if model else "") or str(ps.get("model") or spec["default_model"] or "")
    if spec["supports_endpoint"] and prov == "local":
        return f"{spec['label']} ({eff_model} at {ps['endpoint']})"
    return f"{spec['label']} ({eff_model})"


def effective_model_status(
    cfg: dict,
    *,
    primary: str | None = None,
    model: str | None = None,
    config_dir: str = "",
    run_dir: str = "",
    probe_local: bool = False,
) -> dict:
    """Resolve the active runtime provider/model, accounting for paused primary + automatic fallback."""
    configured_prov = normalize_provider(primary) if primary else provider_of(cfg)
    configured_model = (str(model).strip() if model else "") or provider_default_model(cfg, configured_prov)
    configured_spec = PROVIDERS[configured_prov]
    configured_label = _describe_provider_model(cfg, configured_prov, configured_model)

    cds = active_provider_cooldowns(run_dir) if run_dir else {}
    snap = _load_or_build_provider_ready(cfg, config_dir, run_dir) if run_dir else None
    omap = snap["omarchy_map"] if snap is not None else omarchy_agents_summary()
    paused = _provider_paused_state(configured_prov, cds, omap)
    cands = fallback_candidates(
        cfg, configured_prov, config_dir, probe_local=probe_local, omarchy_map=omap, run_dir=run_dir, _ready_snap=snap,
    )
    healthy_cands = [pid for pid in cands if _provider_paused_state(pid, cds, omap) is None]

    if paused is not None and healthy_cands:
        eff_prov = healthy_cands[0]
        eff_model = provider_default_model(cfg, eff_prov)
        fallback_active = True
        fallback_from = configured_prov
        fallback_reason = str(paused.get("reason") or "")
    else:
        eff_prov = configured_prov
        eff_model = configured_model
        fallback_active = False
        fallback_from = ""
        fallback_reason = ""

    eff_spec = PROVIDERS[eff_prov]
    eff_label = _describe_provider_model(cfg, eff_prov, eff_model)
    return {
        "provider": eff_prov,
        "model": eff_model,
        "label": eff_label,
        "short_label": eff_spec["short_label"],
        "configured_provider": configured_prov,
        "configured_model": configured_model,
        "configured_label": configured_label,
        "configured_short_label": configured_spec["short_label"],
        "fallback_active": fallback_active,
        "fallback_from": fallback_from,
        "fallback_reason": fallback_reason,
        "paused": paused,
        "fallback_candidates": cands,
    }


_SPOKEN_PROVIDER_ALIASES = {
    **PROVIDER_ALIASES,
    "claude code": "claude",
    "claude cli": "claude",
    "codex cli": "codex",
    "open code": "opencode",
    "open code cli": "opencode",
    "opencode cli": "opencode",
    "anti gravity": "antigravity",
    "anti-gravity": "antigravity",
    "antigravity cli": "antigravity",
    "agy cli": "antigravity",
    "claude api": "anthropic",
    "anthropic api": "anthropic",
    "google gemini": "gemini",
    "gemini api": "gemini",
    "google gemini api": "gemini",
    "google api": "gemini",
    "open ai": "openai",
    "openai api": "openai",
    "open ai api": "openai",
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

_EXPLICIT_API_TOKENS = {
    "gemini api",
    "google gemini api",
    "google api",
    "openai api",
    "open ai api",
    "anthropic api",
    "claude api",
}

_EXPLICIT_CLI_TOKENS = {
    "claude code",
    "claude cli",
    "codex cli",
}

# API-key providers that have a zero-key local subscription CLI serving the same family.
_API_TO_READY_CLI = {
    "gemini": ("antigravity", "gemini"),
    "openai": ("codex", "openai"),
    "anthropic": ("claude", "claude"),
}

_CLI_TO_READY_API = {
    "claude": "anthropic",
    "codex": "openai",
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


def _normalized_provider_query(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9._-]+", " ", str(text or "").lower()).split()).strip()


def _is_explicit_api_query(text: str) -> bool:
    norm = _normalized_provider_query(text)
    return bool(norm) and (
        norm in _EXPLICIT_API_TOKENS
        or norm.endswith(" api")
        or norm.endswith("-api")
        or norm.endswith("_api")
    )


def _is_explicit_cli_query(text: str) -> bool:
    norm = _normalized_provider_query(text)
    return bool(norm) and (
        norm in _EXPLICIT_CLI_TOKENS
        or norm.endswith(" cli")
        or norm.endswith("-cli")
        or norm.endswith("_cli")
    )


def cli_sibling_status(cfg: dict, provider: str) -> tuple[str, bool, bool]:
    """Return `(cli_provider, installed, ready)` for an API provider's zero-key CLI sibling."""
    prov = normalize_provider(provider)
    entry = _API_TO_READY_CLI.get(prov)
    if not entry:
        return "", False, False
    cli_prov = entry[0]
    spec = PROVIDERS[cli_prov]
    ps = provider_settings(cfg, cli_prov)
    cmd = (ps.get("command") or spec.get("default_command") or [cli_prov])[0]
    if not shutil.which(os.path.expanduser(str(cmd))):
        return cli_prov, False, False
    ost = omarchy_agent_status(cli_prov)
    ready = not (ost is not None and ost["needs_auth"])
    return cli_prov, True, ready


def ready_cli_sibling(cfg: dict, provider: str) -> str:
    """Return ready zero-key CLI sibling provider ID for an API provider, or ''."""
    cli_prov, _installed, ready = cli_sibling_status(cfg, provider)
    return cli_prov if ready else ""


def cli_sibling_hint(cfg: dict, provider: str) -> str:
    """Return a concise zero-key CLI hint when an API provider is missing its key."""
    prov = normalize_provider(provider)
    cli_prov, installed, ready = cli_sibling_status(cfg, prov)
    if not cli_prov or not installed:
        return ""
    cli_lbl = PROVIDERS[cli_prov]["short_label"]
    prov_lbl = PROVIDERS[prov]["short_label"]
    if ready:
        return f"or switch to {cli_lbl} for {prov_lbl} without an API key"
    return (
        f"Sign in to {cli_lbl} with fogg model login {cli_prov} for {prov_lbl} without an API key, "
        f"or add one in Fogg Settings."
    )


def _match_provider_name(text: str) -> str:
    """Return canonical provider ID if `text` names a known provider, else ''."""
    raw = _normalized_provider_query(text)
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


def _split_provider_prefix(text: str) -> tuple[str, str, str]:
    """Split strings like 'openai gpt-4.1' or 'claude sonnet' into (provider, rest, matched_prefix)."""
    low = " ".join(str(text or "").strip().split())
    low_l = low.lower()
    for pref in _PROVIDER_PREFIXES:
        if low_l.startswith(pref + " "):
            prov = _match_provider_name(pref)
            rest = low[len(pref):].strip()
            if prov and rest:
                return prov, rest, pref
    return "", "", ""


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
    elif prov == "codex":
        if re.match(r"^(?:gpt[\s-]*)?5\.?4$", q_low):
            return "gpt-5.4"
        if re.match(r"^(?:gpt[\s-]*)?5\.?3[\s-]*codex$", q_low):
            return "gpt-5.3-codex"
        if re.match(r"^o4[\s-]*mini$", q_low):
            return "o4-mini"
    elif prov == "antigravity":
        if re.match(r"^gemini(?:[\s-]+4(?:[\s-]+neon)?|[\s-]+neon)$", q_low):
            return "gemini-4-neon"
        if re.match(r"^gemini(?:\s+4)?[\s-]+carbon$", q_low):
            return "gemini-4-carbon"
        if re.match(r"^(?:claude\s+)?opus(?:\s+5\.?5)?$", q_low):
            return "claude-opus-5-5"
        if re.match(r"^(?:claude\s+)?sonnet(?:\s+5\.?5)?$", q_low):
            return "claude-sonnet-5-5"
        if re.match(r"^gemini[\s-]+3[\s-]+pro$", q_low):
            return "gemini-3-pro"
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
    matched_prov_token = ""

    explicit_prov = _match_provider_name(raw_prov) if raw_prov else ""
    if explicit_prov:
        matched_prov_token = raw_prov
    elif raw_prov:
        pref_prov, pref_rest, pref_tok = _split_provider_prefix(raw_prov)
        if pref_prov:
            explicit_prov = pref_prov
            matched_prov_token = pref_tok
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
            matched_prov_token = raw_model
            raw_model = ""
        else:
            pref_prov, pref_rest, pref_tok = _split_provider_prefix(raw_model)
            if pref_prov and pref_prov not in ("claude", "gemini"):
                explicit_prov = pref_prov
                matched_prov_token = pref_tok
                raw_model = pref_rest

    if not explicit_prov and not raw_model:
        return {"ok": False, "error": "missing", "query": ""}

    def _is_ready(pid: str) -> bool:
        if PROVIDERS[pid].get("is_cli"):
            return _provider_ready_for_fallback(cfg, pid, config_dir, explicit=False, probe_local=False)
        ks = provider_key_status(cfg, pid, config_dir)
        return (not ks["needs_key"]) or ks["configured"]

    if explicit_prov:
        explicit_api_req = _is_explicit_api_query(matched_prov_token)
        explicit_cli_req = _is_explicit_cli_query(matched_prov_token)

        # When a spoken provider maps to an API-key provider (e.g. "gemini", "openai", "anthropic")
        # without an explicit "... API" qualifier, route to a ready zero-key subscription CLI
        # sibling (e.g. Antigravity `agy` for Gemini, Codex for OpenAI, Claude Code for Anthropic)
        # whenever no API key is configured — or when the requested model specifically belongs to
        # that CLI sibling (e.g. `provider="gemini", model="gemini-4-neon"`).
        if explicit_prov in _API_TO_READY_CLI and not explicit_api_req:
            cli_prov, family = _API_TO_READY_CLI[explicit_prov]
            if _is_ready(cli_prov):
                api_ready = _is_ready(explicit_prov)
                cli_matched = _match_model_for_provider(cfg, cli_prov, raw_model) if raw_model else ""
                api_matched = _match_model_for_provider(cfg, explicit_prov, raw_model) if raw_model else ""
                if (not api_ready) or (cli_matched and not api_matched):
                    if cli_matched:
                        return {
                            "ok": True,
                            "provider": cli_prov,
                            "model": cli_matched,
                            "effective_model": cli_matched,
                        }
                    cur_cli_model = provider_settings(cfg, cli_prov)["model"]
                    if family == "gemini":
                        # Antigravity hosts both Gemini and Claude models; ensure we pick
                        # a Gemini model when its current setting is "default" or non-Gemini.
                        if "gemini" in cur_cli_model.lower():
                            return {
                                "ok": True,
                                "provider": cli_prov,
                                "model": "",
                                "effective_model": cur_cli_model,
                            }
                        fam_default = PROVIDERS[cli_prov]["default_model"]
                        return {
                            "ok": True,
                            "provider": cli_prov,
                            "model": fam_default,
                            "effective_model": fam_default,
                        }
                    return {
                        "ok": True,
                        "provider": cli_prov,
                        "model": "",
                        "effective_model": cur_cli_model,
                    }

        # Mirror direction: if a spoken CLI provider isn't installed/authed, fall back
        # to its configured API-key sibling (e.g. "claude" -> "anthropic") when ready.
        if explicit_prov in _CLI_TO_READY_API and not explicit_cli_req and not _is_ready(explicit_prov):
            api_prov = _CLI_TO_READY_API[explicit_prov]
            if _is_ready(api_prov):
                if not raw_model:
                    return {
                        "ok": True,
                        "provider": api_prov,
                        "model": "",
                        "effective_model": provider_settings(cfg, api_prov)["model"],
                    }
                api_matched = _match_model_for_provider(cfg, api_prov, raw_model)
                chosen_api = api_matched or raw_model
                return {
                    "ok": True,
                    "provider": api_prov,
                    "model": chosen_api,
                    "effective_model": chosen_api,
                }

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


_ORIG_URLOPEN = urllib.request.urlopen


class _PooledHTTPResponse:
    """Thin urllib-compatible wrapper over an `http.client.HTTPResponse` that returns
    clean, completed keep-alive connections back to `_HTTPKeepAlivePool` on close."""

    def __init__(self, pool: "_HTTPKeepAlivePool", key: tuple, conn: http.client.HTTPConnection,
                 resp: http.client.HTTPResponse, url: str):
        self._pool = pool
        self._key = key
        self._conn = conn
        self._resp = resp
        self.url = url
        self.status = resp.status
        self.code = resp.status
        self.reason = resp.reason
        self.headers = resp.headers
        self._closed = False

    def read(self, amt: int | None = None):
        return self._resp.read(amt)

    def readline(self, limit: int = -1):
        return self._resp.readline(limit)

    def __iter__(self):
        while True:
            line = self._resp.readline()
            if not line:
                break
            yield line

    def close(self):
        if self._closed:
            return
        self._closed = True
        conn, resp = self._conn, self._resp
        self._conn = None
        if conn is None:
            return
        reusable = (
            not getattr(resp, "will_close", True)
            and resp.isclosed()
            and conn.sock is not None
        )
        if reusable:
            self._pool.release(self._key, conn)
        else:
            try:
                conn.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
            self._closed = True
            return False
        self.close()
        return False


class _HTTPKeepAlivePool:
    """Lightweight stdlib HTTP/HTTPS keep-alive pool for REST LLM providers.

    Reuses persistent TLS sockets across requests to eliminate ~100-200ms handshake
    overhead per turn, while automatically closing idle sockets after `idle_s`.
    """

    def __init__(self, idle_s: float = 45.0, max_per_host: int = 2):
        self.idle_s = max(5.0, float(idle_s))
        self.max_per_host = max(1, int(max_per_host))
        self._lock = threading.Lock()
        self._idle: dict[tuple, list[tuple[float, http.client.HTTPConnection]]] = {}
        self._ssl_ctx = ssl.create_default_context()
        atexit.register(self.close_all)

    def _checkout(self, key: tuple, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        picked = None
        with self._lock:
            bucket = self._idle.get(key)
            while bucket:
                ts, conn = bucket.pop()
                if (now - ts) <= self.idle_s and conn.sock is not None:
                    picked = conn
                    break
                stale.append(conn)
            if bucket is not None and not bucket:
                self._idle.pop(key, None)
        for conn in stale:
            try:
                conn.close()
            except Exception:
                pass
        if picked is not None:
            picked.timeout = timeout
            try:
                picked.sock.settimeout(timeout)
            except OSError:
                pass
            return picked, True
        scheme, host, port = key
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl_ctx), False
        return http.client.HTTPConnection(host, port, timeout=timeout), False

    def release(self, key: tuple, conn: http.client.HTTPConnection) -> None:
        now = time.monotonic()
        evicted = None
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) >= self.max_per_host:
                _, evicted = bucket.pop(0)
            bucket.append((now, conn))
        if evicted is not None:
            try:
                evicted.close()
            except Exception:
                pass

    def open(self, req: urllib.request.Request, *, timeout: float, local_only: bool = False):
        url = req.full_url
        p = urllib.parse.urlsplit(url)
        effective_local = bool(local_only) or is_loopback_url(url)
        host_header = ""
        if local_only:
            scheme, connect_ip, port, host_header = _validate_loopback_target(url)
            connect_host = p.hostname if scheme == "https" else connect_ip
            key = (scheme, connect_host, port)
        else:
            if p.scheme not in ("http", "https") or not p.hostname:
                return urllib.request.urlopen(req, timeout=timeout)
            # Defer to urllib when a proxy env var is configured for non-loopback hosts.
            # Loopback URLs always connect directly so HTTP_PROXY/HTTPS_PROXY/ALL_PROXY
            # can never intercept local model traffic.
            if not effective_local and any(
                os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
            ):
                return urllib.request.urlopen(req, timeout=timeout)
            port = p.port or (443 if p.scheme == "https" else 80)
            key = (p.scheme, p.hostname, port)
        target = p.path or "/"
        if p.query:
            target = f"{target}?{p.query}"
        body = req.data
        method = req.get_method()
        headers = {k: v for k, v in req.header_items()}
        if host_header and not any(k.lower() == "host" for k in headers):
            headers["Host"] = host_header
        if body is not None and not any(k.lower() == "content-length" for k in headers):
            headers["Content-Length"] = str(len(body))
        if not any(k.lower() == "connection" for k in headers):
            headers["Connection"] = "keep-alive"

        for attempt in range(2):
            conn, reused = self._checkout(key, timeout)
            try:
                conn.request(method, target, body=body, headers=headers)
                resp = conn.getresponse()
            except (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise
            if 300 <= resp.status < 400:
                loc = (resp.headers.get("Location") or "").strip()
                resolved_loc = urllib.parse.urljoin(url, loc) if loc else ""
                if local_only or (effective_local and (not resolved_loc or not is_loopback_url(resolved_loc))):
                    try:
                        conn.close()
                    except Exception:
                        pass
                    raise urllib.error.URLError(
                        f"Refused redirect ({resp.status}) in local-only mode"
                    )
            if resp.status >= 400:
                err_body = resp.read()
                try:
                    conn.close()
                except Exception:
                    pass
                import io
                raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers, io.BytesIO(err_body))
            return _PooledHTTPResponse(self, key, conn, resp, url)
        if local_only or effective_local:
            raise urllib.error.URLError(f"Direct loopback HTTP request failed for {url}")
        return urllib.request.urlopen(req, timeout=timeout)

    def close_all(self) -> None:
        conns: list[http.client.HTTPConnection] = []
        with self._lock:
            for bucket in self._idle.values():
                for _, conn in bucket:
                    conns.append(conn)
            self._idle.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass


_HTTP_POOL = _HTTPKeepAlivePool()


class _LocalOnlyNoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects in local-only mode so requests can never leave loopback."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError(f"Refused redirect ({code}) in local-only mode")


_LOCAL_ONLY_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _LocalOnlyNoRedirectHandler(),
)


class UnverifiedLocalInferenceError(urllib.error.URLError):
    """Raised when local-only mode cannot prove the loopback backend runs strictly local inference."""


def is_cloud_model_name(model: str) -> bool:
    """Return True when a model identifier explicitly targets a cloud/remote model (e.g. Ollama `-cloud`/`:cloud`)."""
    raw = str(model or "").strip().lower()
    if not raw:
        return False
    if raw.startswith(("http://", "https://")):
        return True
    if raw.endswith((":cloud", "-cloud", "/cloud")) or raw.startswith("cloud/") or ":cloud-" in raw or "-cloud:" in raw:
        return True
    return False


def _has_remote_model_metadata(obj) -> bool:
    """Return True if an Ollama/server metadata object declares any non-empty remote_host or remote_model."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in ("remote_host", "remote_model"):
                if isinstance(v, str):
                    if v.strip():
                        return True
                elif v:
                    return True
            if _has_remote_model_metadata(v):
                return True
    elif isinstance(obj, list):
        for item in obj:
            if _has_remote_model_metadata(item):
                return True
    return False


def _local_json_request(url: str, *, method: str = "GET", payload: dict | None = None, timeout: float = 1.0) -> tuple[int, dict | None]:
    """Perform a direct loopback JSON HTTP request (no proxy, no redirects) returning `(status, json_dict_or_None)`."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _open_http_request(req, timeout=timeout, local_only=True) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read()
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        return int(status), parsed if isinstance(parsed, dict) else None
    except urllib.error.HTTPError as exc:
        return int(exc.code), None


def verify_local_inference_backend(endpoint: str, model: str, *, timeout: float = 1.5) -> str:
    """Fail-closed verification that `(endpoint, model)` executes strictly local inference.

    Protects local-only Clean Dictation against Ollama Cloud models (`-cloud`/`:cloud` or
    local aliases with `remote_host`/`remote_model`) and arbitrary loopback cloud proxies.
    Returns `"ollama"` or `"llama.cpp"` on positive proof; raises `UnverifiedLocalInferenceError` otherwise.
    """
    ep = str(endpoint or "").strip().rstrip("/")
    model_clean = str(model or "").strip()
    if not model_clean or is_cloud_model_name(model_clean):
        raise UnverifiedLocalInferenceError(
            f"Refused cloud or empty model {model_clean!r} in local-only mode"
        )
    scheme, _connect_ip, port, host_header = _validate_loopback_target(ep + "/chat/completions")
    p = urllib.parse.urlsplit(ep)
    if p.path.rstrip("/") not in ("", "/v1"):
        raise UnverifiedLocalInferenceError(
            f"Refused non-standard local endpoint path {p.path!r} in local-only mode"
        )
    origin = f"{scheme}://{host_header}"
    probe_timeout = max(0.3, min(float(timeout), 1.5))

    # 1. Ollama server check (`GET /api/tags` + `POST /api/show`).
    try:
        tags_status, tags_data = _local_json_request(origin + "/api/tags", method="GET", timeout=probe_timeout)
    except Exception as exc:
        raise UnverifiedLocalInferenceError(f"Local inference probe failed for {origin}: {exc}") from None

    if tags_status == 200 and isinstance(tags_data, dict) and isinstance(tags_data.get("models"), list):
        targets = {model_clean}
        if ":" not in model_clean:
            targets.add(f"{model_clean}:latest")
        matched = None
        for entry in tags_data["models"]:
            if not isinstance(entry, dict):
                continue
            ename = str(entry.get("name") or "").strip()
            emodel = str(entry.get("model") or "").strip()
            if ename in targets or emodel in targets:
                matched = entry
                break
        if matched is None:
            raise UnverifiedLocalInferenceError(
                f"Refused Ollama model {model_clean!r}: not present in local /api/tags inventory"
            )
        if _has_remote_model_metadata(matched):
            raise UnverifiedLocalInferenceError(
                f"Refused Ollama cloud/remote model {model_clean!r} in local-only mode"
            )
        size = matched.get("size")
        digest = str(matched.get("digest") or "").strip()
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0 or not digest:
            raise UnverifiedLocalInferenceError(
                f"Refused Ollama model {model_clean!r}: missing local weight size/digest"
            )
        try:
            show_status, show_data = _local_json_request(
                origin + "/api/show",
                method="POST",
                payload={"model": model_clean},
                timeout=probe_timeout,
            )
        except Exception as exc:
            raise UnverifiedLocalInferenceError(f"Ollama /api/show verification failed: {exc}") from None
        if show_status != 200 or not isinstance(show_data, dict):
            raise UnverifiedLocalInferenceError(
                f"Refused Ollama model {model_clean!r}: /api/show did not return model metadata"
            )
        if _has_remote_model_metadata(show_data):
            raise UnverifiedLocalInferenceError(
                f"Refused Ollama cloud/remote model {model_clean!r} (/api/show reported remote metadata)"
            )
        modelfile = show_data.get("modelfile")
        if isinstance(modelfile, str):
            for ln in modelfile.splitlines():
                s = ln.strip().lower()
                if s.startswith(("from http://", "from https://")):
                    raise UnverifiedLocalInferenceError(
                        f"Refused Ollama model {model_clean!r}: Modelfile references remote source"
                    )
        details = show_data.get("details")
        if not isinstance(details, dict) or not (
            str(details.get("format") or "").strip() or str(details.get("family") or "").strip()
        ):
            raise UnverifiedLocalInferenceError(
                f"Refused Ollama model {model_clean!r}: /api/show lacks local model details"
            )
        return "ollama"

    # 2. llama.cpp (`llama-server`) check (`GET /props`).
    try:
        props_status, props_data = _local_json_request(origin + "/props", method="GET", timeout=probe_timeout)
    except Exception as exc:
        raise UnverifiedLocalInferenceError(f"Local llama-server probe failed for {origin}: {exc}") from None

    if props_status == 200 and isinstance(props_data, dict):
        if _has_remote_model_metadata(props_data):
            raise UnverifiedLocalInferenceError(
                f"Refused loopback server at {origin}: /props reported remote metadata"
            )
        slots = props_data.get("total_slots")
        gen = props_data.get("default_generation_settings")
        mpath = props_data.get("model_path")
        mpath_ok = (mpath is None) or (
            isinstance(mpath, str)
            and bool(mpath.strip())
            and not mpath.strip().lower().startswith(("http://", "https://"))
        )
        if (
            isinstance(slots, int)
            and not isinstance(slots, bool)
            and slots >= 1
            and isinstance(gen, dict)
            and mpath_ok
        ):
            return "llama.cpp"

    raise UnverifiedLocalInferenceError(
        f"Refused unverified loopback inference server at {origin} for model {model_clean!r} in local-only mode"
    )


def _open_http_request(req, *, timeout, local_only=False):
    if local_only:
        url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        _validate_loopback_target(url)
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    if not isinstance(req, urllib.request.Request):
        if local_only:
            return _LOCAL_ONLY_OPENER.open(req, timeout=timeout)
        return urllib.request.urlopen(req, timeout=timeout)
    return _HTTP_POOL.open(req, timeout=timeout, local_only=local_only)


def _urlopen_interruptible(req, *, timeout, stop=None, talked_on_cls=RuntimeError, poll_s=0.05, local_only=False):
    """Open `req` via keep-alive pool (or mocked urlopen), aborting promptly if `stop()` fires."""
    if stop is None:
        return _open_http_request(req, timeout=timeout, local_only=local_only)
    if stop():
        raise talked_on_cls()
    done = threading.Event()
    cancelled = threading.Event()
    box: dict = {}

    def _open():
        try:
            resp = _open_http_request(req, timeout=timeout, local_only=local_only)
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


def _iter_sse_events(resp, stop=None, *, talked_on_cls=RuntimeError):
    """Yield parsed JSON dict events from a `text/event-stream` HTTP response."""
    for raw_line in _iter_resp_lines_interruptible(resp, stop=stop, talked_on_cls=talked_on_cls):
        if stop and stop():
            raise talked_on_cls()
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
        if isinstance(ev, dict):
            yield ev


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


class SubprocessCLIAdapter(BaseAdapter):
    """Unified headless CLI adapter for subscription-backed CLIs: codex, opencode, antigravity."""

    def __init__(self, client: "ModelClient", provider_id: str):
        self.provider_id = provider_id
        super().__init__(client)

    def _command(self) -> list[str]:
        cmd = self.settings.get("command") or PROVIDERS[self.provider_id].get("default_command") or [self.provider_id]
        return [os.path.expanduser(str(x)) for x in cmd if str(x).strip()]

    def _model_arg(self) -> str:
        m = clean_model_name(self._effective_model())
        return "" if (not m or m.lower() == "default") else m

    @staticmethod
    def _compose_prompt(messages, system_prompt: str) -> tuple[str, list[tuple[str, str]]]:
        norm = normalize_messages(messages)
        sys_parts = [str(system_prompt or "").strip()] if str(system_prompt or "").strip() else []
        turns: list[str] = []
        images: list[tuple[str, str]] = []
        for m in norm:
            if m["role"] == "system":
                if m["text"]:
                    sys_parts.append(m["text"])
                continue
            images.extend(m["images"])
            if len(norm) == 1 and m["role"] == "user":
                if m["text"]:
                    turns.append(m["text"])
            else:
                prefix = "User: " if m["role"] == "user" else "Assistant: "
                if m["text"]:
                    turns.append(prefix + m["text"])
        body = "\n\n".join(turns).strip()
        full_sys = "\n\n".join(p for p in sys_parts if p).strip()
        if full_sys and body:
            return f"System instructions:\n{full_sys}\n\nUser request:\n{body}", images
        return full_sys or body, images

    @staticmethod
    def _write_temp_images(images: list[tuple[str, str]], workdir: str) -> list[str]:
        paths: list[str] = []
        for idx, (mtype, b64) in enumerate(images):
            ext = ".png" if "png" in (mtype or "").lower() else ".jpg"
            path = os.path.join(workdir, f"image_{idx}{ext}")
            raw = base64.b64decode(b64)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            paths.append(path)
        return paths

    def _build_invocation(self, exe_argv: list[str], prompt: str, img_paths: list[str],
                          workdir: str, timeout_s: float) -> tuple[list[str], str | None, str]:
        model = self._model_arg()
        effort = self._effective_effort()
        if self.provider_id == "codex":
            out_file = os.path.join(workdir, "last_message.txt")
            argv = list(exe_argv) + [
                "exec",
                "--ephemeral",
                "--skip-git-repo-check",
                "--color", "never",
                "--sandbox", "read-only",
                "-c", 'approval_policy="never"',
                "--json",
                "-o", out_file,
            ]
            if model:
                argv += ["-m", model]
            if effort in ("low", "medium", "high"):
                argv += ["-c", f'model_reasoning_effort="{effort}"']
            for ip in img_paths:
                argv += ["-i", ip]
            argv.append("-")
            return argv, prompt, out_file

        if self.provider_id == "opencode":
            argv = list(exe_argv) + ["run", "--format", "json"]
            if model:
                argv += ["--model", model]
            for ip in img_paths:
                argv += ["-f", ip]
            argv += ["--", prompt]
            return argv, None, ""

        # antigravity (`agy`)
        full_prompt = prompt
        if img_paths:
            refs = "\n".join(f"- {p}" for p in img_paths)
            full_prompt = f"{prompt}\n\nAttached image files:\n{refs}"
        argv = list(exe_argv) + [
            "-p", full_prompt,
            "--output-format", "json",
            "--disable-slash-commands",
            "--print-timeout", f"{int(max(5, round(timeout_s)))}s",
        ]
        argv += agy_model_args(model, effort)
        return argv, None, ""

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass

    @staticmethod
    def _kill_proc_group(proc: subprocess.Popen, *, wait: bool = False) -> None:
        if proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass
        if wait:
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass

    @staticmethod
    def _clean_agy_env(base_env=None) -> dict:
        env = dict(os.environ if base_env is None else base_env)
        env.pop("AGY_ACP_FORCE_FILE_STORAGE", None)
        env.pop("GEMINI_HOME", None)
        if env.get("DBUS_SESSION_BUS_ADDRESS"):
            for k in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
                env.pop(k, None)
        for k in list(env):
            if k.startswith("ANTIGRAVITY_"):
                env.pop(k, None)
        return env

    @classmethod
    def _read_agy_stream_turn(
        cls,
        proc: subprocess.Popen,
        *,
        timeout_s: float,
        stop=None,
        talked_on_cls=RuntimeError,
        auth_abort: threading.Event,
        err_chunks: list[str],
        on_delta=None,
    ) -> tuple[str, dict]:
        """Read one streaming turn from `agy --output-format stream-json` with live deltas."""
        q: queue.Queue = queue.Queue()
        cancelled = threading.Event()

        def _pump():
            try:
                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        if cancelled.is_set():
                            break
                        q.put(("line", raw_line))
            except BaseException as exc:
                if not cancelled.is_set():
                    q.put(("err", exc))
            finally:
                q.put(("eof", None))

        threading.Thread(target=_pump, daemon=True).start()
        deadline = time.monotonic() + max(1.0, float(timeout_s))
        streamed: list[str] = []
        raw_lines: list[str] = []
        facts: dict = {}

        try:
            while True:
                if stop and stop():
                    cancelled.set()
                    cls._kill_proc_group(proc, wait=False)
                    raise talked_on_cls()
                if auth_abort.is_set():
                    cancelled.set()
                    cls._kill_proc_group(proc, wait=False)
                    raise RuntimeError(
                        "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
                    )
                rem = deadline - time.monotonic()
                if rem <= 0:
                    cancelled.set()
                    cls._kill_proc_group(proc, wait=False)
                    raise TimeoutError(f"{PROVIDERS['antigravity']['label']} timed out after {int(timeout_s)}s")
                try:
                    kind, payload = q.get(timeout=min(0.05, rem))
                except queue.Empty:
                    continue
                if kind == "err":
                    raise payload
                if kind == "eof":
                    break

                line = str(payload or "").strip()
                if not line:
                    continue
                raw_lines.append(line)
                low_line = line.lower()
                if "authentication required" in low_line or "please visit the url to log in" in low_line:
                    cancelled.set()
                    cls._kill_proc_group(proc, wait=False)
                    raise RuntimeError(
                        "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
                    )
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue

                ev_type = str(ev.get("event") or "")
                if ev_type == "step_update":
                    su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
                    if su.get("step_type") == "agent_response":
                        delta = su.get("text_delta")
                        if isinstance(delta, str) and delta:
                            streamed.append(delta)
                            if on_delta is not None:
                                on_delta(delta)
                    usage = su.get("usage")
                    if isinstance(usage, dict) and (usage.get("input_tokens") or usage.get("output_tokens")):
                        facts["tokens"] = [usage.get("input_tokens"), usage.get("output_tokens")]
                    continue

                if ev_type == "result":
                    res = ev.get("result") if isinstance(ev.get("result"), dict) else ev
                    usage = res.get("usage")
                    if isinstance(usage, dict) and (usage.get("input_tokens") or usage.get("output_tokens")):
                        facts["tokens"] = [usage.get("input_tokens"), usage.get("output_tokens")]
                    status = str(res.get("status") or "").upper()
                    err = str(res.get("error") or "").strip()
                    resp = str(res.get("response") or "").strip()
                    if status and status != "SUCCESS" and not resp and not streamed:
                        cancelled.set()
                        low_err = (err + " " + "".join(err_chunks)).lower()
                        if "sign in" in low_err or "authentication required" in low_err:
                            raise RuntimeError(
                                "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
                            )
                        raise RuntimeError(f"Antigravity CLI (agy) error ({_redact(err or status)[:220]})")
                    text = resp or "".join(streamed).strip()
                    if not streamed and text and on_delta is not None:
                        on_delta(text)
                    cancelled.set()
                    return text, facts

                # Single-envelope JSON fallback (e.g. non-streaming response or mock scripts).
                if "status" in ev or "response" in ev:
                    usage = ev.get("usage")
                    if isinstance(usage, dict) and (usage.get("input_tokens") or usage.get("output_tokens")):
                        facts["tokens"] = [usage.get("input_tokens"), usage.get("output_tokens")]
                    status = str(ev.get("status") or "").upper()
                    err = str(ev.get("error") or "").strip()
                    resp = str(ev.get("response") or "").strip()
                    if status and status != "SUCCESS" and not resp:
                        cancelled.set()
                        raise RuntimeError(f"Antigravity CLI (agy) error ({_redact(err or status)[:220]})")
                    if not streamed and resp and on_delta is not None:
                        on_delta(resp)
                    cancelled.set()
                    return resp, facts
        finally:
            cancelled.set()

        if streamed:
            return "".join(streamed).strip(), facts
        err_text = "".join(err_chunks).strip()
        combined = (err_text + " " + "\n".join(raw_lines)).lower()
        if "sign in" in combined or "authentication required" in combined:
            raise RuntimeError(
                "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
            )
        detail = ""
        for ln in reversed((err_text + "\n" + "\n".join(raw_lines)).splitlines()):
            if ln.strip():
                detail = ln.strip()
                break
        rc = proc.poll()
        raise RuntimeError(f"Antigravity CLI (agy) error ({_redact(detail or f'exit code {rc}')[:220]})")

    def _run_process(self, argv: list[str], *, stdin_text: str | None, cwd: str,
                     timeout_s: float, stop=None) -> tuple[int, str, str]:
        env = self._clean_agy_env() if self.provider_id == "antigravity" else dict(os.environ)
        env["NO_COLOR"] = "1"
        stdin_mode = subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(
                argv,
                stdin=stdin_mode,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                env=env,
            )
        except FileNotFoundError:
            spec = PROVIDERS[self.provider_id]
            raise RuntimeError(f"{spec['label']} command not found ({argv[0]})") from None

        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
            except OSError:
                pass

        out_chunks: list[str] = []
        err_chunks: list[str] = []
        auth_abort = threading.Event()

        def _drain(stream, bucket: list[str], check_auth: bool = False):
            try:
                for line in stream:
                    bucket.append(line)
                    if check_auth:
                        low = line.lower()
                        if "authentication required" in low or "please visit the url to log in" in low:
                            auth_abort.set()
            except Exception:
                pass

        check_auth = self.provider_id == "antigravity"
        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks, check_auth), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks, check_auth), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + max(1.0, float(timeout_s))
        try:
            while proc.poll() is None:
                if stop and stop():
                    self._terminate_proc(proc)
                    raise self.client.talked_on_cls()
                if auth_abort.is_set():
                    self._terminate_proc(proc)
                    raise RuntimeError(
                        "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
                    )
                if time.monotonic() >= deadline:
                    self._terminate_proc(proc)
                    raise TimeoutError(f"{PROVIDERS[self.provider_id]['label']} timed out after {int(timeout_s)}s")
                time.sleep(0.05)
        finally:
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            for s in (proc.stdout, proc.stderr):
                try:
                    if s is not None:
                        s.close()
                except Exception:
                    pass

        return proc.returncode or 0, "".join(out_chunks), "".join(err_chunks)

    def _parse_codex(self, stdout: str, last_msg_file: str) -> tuple[str, dict, str]:
        texts: list[str] = []
        facts: dict = {}
        err_msg = ""
        for raw in stdout.splitlines():
            line = raw.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            etype = str(ev.get("type") or "")
            if etype == "item.completed":
                item = ev.get("item") or {}
                if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
                    txt = item.get("text")
                    if isinstance(txt, str) and txt.strip():
                        texts.append(txt)
            elif etype == "turn.completed":
                usage = ev.get("usage") or {}
                if isinstance(usage, dict) and (usage.get("input_tokens") or usage.get("output_tokens")):
                    facts["tokens"] = [usage.get("input_tokens"), usage.get("output_tokens")]
            elif etype in ("error", "turn.failed"):
                eobj = ev.get("error") or ev
                msg = eobj.get("message") if isinstance(eobj, dict) else str(eobj)
                if msg:
                    err_msg = str(msg)
        if not texts and last_msg_file and os.path.isfile(last_msg_file):
            try:
                with open(last_msg_file, encoding="utf-8", errors="replace") as fh:
                    saved = fh.read().strip()
                if saved:
                    texts.append(saved)
            except OSError:
                pass
        return "\n".join(texts).strip(), facts, err_msg

    def _parse_opencode(self, stdout: str) -> tuple[str, dict, str]:
        texts: list[str] = []
        facts: dict = {}
        err_msg = ""
        parsed_any = False
        for raw in stdout.splitlines():
            line = raw.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            parsed_any = True
            etype = str(ev.get("type") or "")
            if etype == "text":
                part = ev.get("part") if isinstance(ev.get("part"), dict) else ev
                txt = part.get("text")
                if isinstance(txt, str) and txt:
                    texts.append(txt)
            elif etype == "step_finish":
                part = ev.get("part") if isinstance(ev.get("part"), dict) else ev
                toks = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
                if toks.get("input") or toks.get("output"):
                    facts["tokens"] = [toks.get("input"), toks.get("output")]
            elif etype == "error":
                eobj = ev.get("error") or ev
                if isinstance(eobj, dict):
                    data = eobj.get("data") if isinstance(eobj.get("data"), dict) else {}
                    err_msg = str(data.get("message") or eobj.get("message") or eobj.get("name") or "")
                else:
                    err_msg = str(eobj)
        if not parsed_any and stdout.strip():
            return stdout.strip(), facts, err_msg
        return "".join(texts).strip(), facts, err_msg

    def _parse_antigravity(self, stdout: str) -> tuple[str, dict, str]:
        raw = stdout.strip()
        if not raw:
            return "", {}, ""
        obj = None
        try:
            obj = json.loads(raw)
        except ValueError:
            # Handle trailing/leading log lines around the single JSON envelope.
            for line in reversed(raw.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        obj = json.loads(line)
                        break
                    except ValueError:
                        continue
        if isinstance(obj, dict):
            facts: dict = {}
            usage = obj.get("usage")
            if isinstance(usage, dict) and (usage.get("input_tokens") or usage.get("output_tokens")):
                facts["tokens"] = [usage.get("input_tokens"), usage.get("output_tokens")]
            status = str(obj.get("status") or "").upper()
            err = str(obj.get("error") or "").strip()
            resp = str(obj.get("response") or "").strip()
            if status and status != "SUCCESS" and not resp:
                return "", facts, err or f"Antigravity status: {status}"
            return resp, facts, err
        return raw, {}, ""

    def _run_antigravity_stream(
        self,
        exe_argv: list[str],
        prompt: str,
        img_paths: list[str],
        workdir: str,
        timeout_s: float,
        *,
        stop=None,
        on_delta=None,
    ) -> tuple[str, dict]:
        full_prompt = prompt
        if img_paths:
            refs = "\n".join(f"- {p}" for p in img_paths)
            full_prompt = f"{prompt}\n\nAttached image files:\n{refs}"
        model = self._model_arg()
        effort = self._effective_effort()
        argv = list(exe_argv) + [
            "-p", full_prompt,
            "--output-format", "stream-json",
            "--disable-slash-commands",
            "--print-timeout", f"{int(max(5, round(timeout_s)))}s",
        ]
        argv += agy_model_args(model, effort)

        env = self._clean_agy_env()
        env["NO_COLOR"] = "1"
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=workdir,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError:
            raise RuntimeError(f"{PROVIDERS['antigravity']['label']} command not found ({argv[0]})") from None

        err_chunks: list[str] = []
        auth_abort = threading.Event()

        def _drain_err():
            try:
                if proc.stderr is not None:
                    for line in proc.stderr:
                        err_chunks.append(line)
                        low = line.lower()
                        if "authentication required" in low or "please visit the url to log in" in low:
                            auth_abort.set()
            except Exception:
                pass

        t_err = threading.Thread(target=_drain_err, daemon=True)
        t_err.start()
        try:
            return self._read_agy_stream_turn(
                proc,
                timeout_s=timeout_s,
                stop=stop,
                talked_on_cls=self.client.talked_on_cls,
                auth_abort=auth_abort,
                err_chunks=err_chunks,
                on_delta=on_delta,
            )
        finally:
            self._kill_proc_group(proc, wait=False)
            for s in (proc.stdout, proc.stderr):
                try:
                    if s is not None:
                        s.close()
                except Exception:
                    pass

    def prepare(self, system_prompt: str = "", settle: float = 0.0):
        if self.provider_id != "antigravity":
            return None
        exe_argv = self._command()
        if not shutil.which(exe_argv[0]):
            return None
        try:
            brain = _AGY_ROUTER_POOL.acquire(
                exe_argv,
                model=self._model_arg(),
                effort=self._effective_effort(),
                timeout_s=self._effective_timeout(),
                talked_on_cls=self.client.talked_on_cls,
            )
        except OSError:
            return None
        if settle:
            time.sleep(settle)
        return brain

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        exe_argv = self._command()
        if not shutil.which(exe_argv[0]):
            spec = PROVIDERS[self.provider_id]
            raise RuntimeError(f"{spec['label']} command not found ({exe_argv[0]})")

        prompt, images = self._compose_prompt(messages, system_prompt)
        eff_timeout = self._effective_timeout(timeout_s)
        with tempfile.TemporaryDirectory(prefix=f"fogg-{self.provider_id}-") as workdir:
            try:
                os.chmod(workdir, 0o700)
            except OSError:
                pass
            img_paths = self._write_temp_images(images, workdir) if images else []
            if self.provider_id == "antigravity" and on_delta is not None:
                return self._run_antigravity_stream(
                    exe_argv, prompt, img_paths, workdir, eff_timeout, stop=stop, on_delta=on_delta,
                )
            argv, stdin_text, last_msg_file = self._build_invocation(
                exe_argv, prompt, img_paths, workdir, eff_timeout
            )
            rc, stdout, stderr = self._run_process(
                argv, stdin_text=stdin_text, cwd=workdir, timeout_s=eff_timeout, stop=stop
            )
            if self.provider_id == "codex":
                text, facts, err_msg = self._parse_codex(stdout, last_msg_file)
            elif self.provider_id == "opencode":
                text, facts, err_msg = self._parse_opencode(stdout)
            else:
                text, facts, err_msg = self._parse_antigravity(stdout)

        if not text:
            detail = err_msg or ""
            if not detail:
                lines = [ln.strip() for ln in (stderr or stdout or "").splitlines() if ln.strip()]
                detail = lines[-1] if lines else f"exit code {rc}"
            low = (detail + " " + stderr + " " + stdout).lower()
            if self.provider_id == "codex" and (
                "not logged in" in low
                or ("login" in low and "auth" in low)
                or "401 unauthorized" in low
                or "missing bearer" in low
            ):
                raise RuntimeError("Codex CLI is not signed in. Run `codex login` (or `fogg model login codex`).")
            if self.provider_id == "antigravity" and ("sign in" in low or "authentication required" in low):
                raise RuntimeError("Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`).")
            raise RuntimeError(f"{PROVIDERS[self.provider_id]['label']} error ({_redact(detail)[:220]})")

        if on_delta is not None:
            on_delta(text)
        return text, facts

    def check(self) -> tuple[bool, str, str]:
        spec = PROVIDERS[self.provider_id]
        cmd = self._command()[0]
        exe = shutil.which(cmd)
        model = self._effective_model()
        if not exe:
            hints = {
                "codex": "Install Codex CLI (`codex`) and sign in with `codex login`, or choose another provider in Settings.",
                "opencode": "Install OpenCode CLI (`opencode`) and configure a provider, or choose another provider in Settings.",
                "antigravity": "Install Antigravity CLI (`agy`) and sign in by running `agy` once, or choose another provider in Settings.",
            }
            return (False, f"{spec['label']} command ({cmd})", hints.get(self.provider_id, "Install the CLI or choose another provider."))

        if self.provider_id == "codex":
            try:
                r = subprocess.run([exe, "login", "status"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3.0)
                combined = ((r.stdout or "") + " " + (r.stderr or "")).strip().lower()
                if r.returncode != 0 or "not logged in" in combined:
                    return (False, f"{spec['label']} ({model}): not signed in", "Run `codex login` (or `fogg model login codex`).")
            except Exception:
                pass
            return (True, f"{spec['label']} ({model}) via {cmd}", "")

        if self.provider_id == "antigravity":
            try:
                r = subprocess.run(
                    [exe, "models"], stdin=subprocess.DEVNULL, capture_output=True,
                    text=True, timeout=4.0, env=self._clean_agy_env(),
                )
                combined = ((r.stdout or "") + " " + (r.stderr or "")).strip().lower()
                if r.returncode != 0 or "please sign in" in combined or "authentication required" in combined:
                    return (False, f"{spec['label']} ({model}): not signed in", "Run `agy` once in a terminal (or `fogg model login antigravity`).")
            except Exception:
                pass
            return (True, f"{spec['label']} ({model}) via {cmd}", "")

        return (True, f"{spec['label']} ({model}) via {cmd}", "")


class AgyBrain:
    """Prewarmed single-turn Antigravity (`agy`) process using streaming JSON stdio.

    Starts `agy --input-format stream-json --output-format stream-json` in an isolated
    empty working directory while the user speaks, hiding the ~2s CLI/language-server
    cold boot before the prompt arrives and streaming `text_delta` chunks live.
    """

    provider_id = "antigravity"

    def __init__(
        self,
        exe_argv: list[str],
        *,
        model: str = "",
        effort: str = "low",
        timeout_s: float = 20.0,
        talked_on_cls=RuntimeError,
    ):
        self.timeout = max(5.0, float(timeout_s or 20.0))
        self.talked_on_cls = talked_on_cls
        self.asked = False
        self._closed = False
        self._workdir = tempfile.mkdtemp(prefix="fogg-agy-")
        try:
            os.chmod(self._workdir, 0o700)
        except OSError:
            pass

        argv = list(exe_argv) + [
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--disable-slash-commands",
            "--print-timeout", f"{int(max(5, round(self.timeout)))}s",
        ]
        argv += agy_model_args(model, effort)

        env = SubprocessCLIAdapter._clean_agy_env()
        env["NO_COLOR"] = "1"
        try:
            self.proc = subprocess.Popen(
                argv,
                cwd=self._workdir,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
                env=env,
            )
        except OSError:
            shutil.rmtree(self._workdir, ignore_errors=True)
            raise

        self._err_chunks: list[str] = []
        self._auth_abort = threading.Event()
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _drain_stderr(self) -> None:
        try:
            if self.proc.stderr is not None:
                for line in self.proc.stderr:
                    self._err_chunks.append(line)
                    low = line.lower()
                    if "authentication required" in low or "please visit the url to log in" in low:
                        self._auth_abort.set()
        except Exception:
            pass

    def ask(self, prompt: str, *, timeout_s: float | None = None, stop=None, on_delta=None, images=None) -> tuple[str, dict]:
        """Send one prompt to the prewarmed `agy` process and stream its response."""
        self.asked = True
        full_prompt = str(prompt or "")
        if images:
            enc = encode_images_b64(images)
            img_paths = SubprocessCLIAdapter._write_temp_images(enc, self._workdir) if enc else []
            if img_paths:
                refs = "\n".join(f"- {p}" for p in img_paths)
                full_prompt = f"{full_prompt}\n\nAttached image files:\n{refs}"

        eff_timeout = float(timeout_s) if timeout_s is not None else self.timeout
        if self._auth_abort.is_set():
            raise RuntimeError(
                "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
            )
        if self.proc.poll() is not None or self.proc.stdin is None:
            detail = "".join(self._err_chunks).strip()
            low = detail.lower()
            if "sign in" in low or "authentication required" in low:
                raise RuntimeError(
                    "Antigravity CLI is not signed in. Run `agy` once in a terminal (or `fogg model login antigravity`)."
                )
            raise RuntimeError(f"Antigravity CLI (agy) exited early ({_redact(detail or f'exit code {self.proc.returncode}')[:200]})")

        payload = {"event": "user", "message": {"content": full_prompt}}
        try:
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise RuntimeError(f"Antigravity CLI (agy) stdin error ({_redact(str(exc))[:180]})") from None

        try:
            return SubprocessCLIAdapter._read_agy_stream_turn(
                self.proc,
                timeout_s=eff_timeout,
                stop=stop,
                talked_on_cls=self.talked_on_cls,
                auth_abort=self._auth_abort,
                err_chunks=self._err_chunks,
                on_delta=on_delta,
            )
        except Exception as exc:
            if self.talked_on_cls is not RuntimeError and isinstance(exc, self.talked_on_cls):
                self.asked = False
            raise

    def close(self, wait: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        if self.proc.poll() is None:
            SubprocessCLIAdapter._kill_proc_group(self.proc, wait=wait)
        for s in (self.proc.stdout, self.proc.stderr):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        shutil.rmtree(self._workdir, ignore_errors=True)


class AgyRouterPool:
    """Single-slot warm standby pool of unused `AgyBrain` processes (mirrors `ClaudeRouterPool`)."""

    def __init__(self, idle_s: float = 45.0):
        self.idle_s = max(5.0, float(idle_s))
        self.auto_refill = False
        self._lock = threading.Lock()
        self._key = None
        self._brain: AgyBrain | None = None
        self._timer: threading.Timer | None = None
        atexit.register(self.close)

    @staticmethod
    def _make_key(exe_argv: list[str], model: str, effort: str) -> tuple:
        return (tuple(exe_argv), str(model or ""), str(effort or "low"))

    def _cancel_timer_locked(self) -> None:
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None

    def _schedule_idle_locked(self) -> None:
        self._cancel_timer_locked()
        t = threading.Timer(self.idle_s, self.close)
        t.daemon = True
        t.start()
        self._timer = t

    def acquire(
        self,
        exe_argv: list[str],
        *,
        model: str = "",
        effort: str = "low",
        timeout_s: float = 20.0,
        talked_on_cls=RuntimeError,
    ) -> AgyBrain:
        key = self._make_key(exe_argv, model, effort)
        stale: AgyBrain | None = None
        with self._lock:
            if self._brain is not None:
                if self._key == key and self._brain.proc.poll() is None and not self._brain.asked and not self._brain._auth_abort.is_set():
                    brain = self._brain
                    self._brain = None
                    self._key = None
                    self._cancel_timer_locked()
                    brain.timeout = max(5.0, float(timeout_s or 20.0))
                    brain.talked_on_cls = talked_on_cls
                    return brain
                stale = self._brain
                self._brain = None
                self._key = None
                self._cancel_timer_locked()
        if stale is not None:
            stale.close()
        return AgyBrain(exe_argv, model=model, effort=effort, timeout_s=timeout_s, talked_on_cls=talked_on_cls)

    def warm(self, cfg: dict, *, talked_on_cls=RuntimeError) -> None:
        ps = provider_settings(cfg, "antigravity")
        cmd = ps.get("command") or PROVIDERS["antigravity"].get("default_command") or ["agy"]
        exe_argv = [os.path.expanduser(str(x)) for x in cmd if str(x).strip()]
        if not exe_argv or not shutil.which(exe_argv[0]):
            return
        raw_m = clean_model_name(ps.get("model"))
        model = "" if raw_m.lower() == "default" else raw_m
        effort = str(ps.get("effort") or "low").strip().lower()
        key = self._make_key(exe_argv, model, effort)
        stale: AgyBrain | None = None
        with self._lock:
            if self._brain is not None:
                if self._key == key and self._brain.proc.poll() is None and not self._brain.asked and not self._brain._auth_abort.is_set():
                    self._schedule_idle_locked()
                    return
                stale = self._brain
                self._brain = None
                self._key = None
                self._cancel_timer_locked()
        if stale is not None:
            stale.close()
        try:
            fresh = AgyBrain(exe_argv, model=model, effort=effort, timeout_s=ps["timeout_s"], talked_on_cls=talked_on_cls)
        except Exception:
            return
        extra: AgyBrain | None = None
        with self._lock:
            if self._brain is None:
                self._brain = fresh
                self._key = key
                self._schedule_idle_locked()
            else:
                extra = fresh
        if extra is not None:
            extra.close()

    def maybe_refill(self, cfg: dict, *, talked_on_cls=RuntimeError) -> None:
        if not self.auto_refill:
            return
        threading.Thread(target=self.warm, args=(cfg,), kwargs={"talked_on_cls": talked_on_cls}, daemon=True).start()

    def close(self) -> None:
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


_AGY_ROUTER_POOL = AgyRouterPool()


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
                    for ev in _iter_sse_events(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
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
                json.load(r)
            return (True, f"Anthropic API ({self._effective_model()}, key via {ks['source']})", "")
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
                for ev in _iter_sse_events(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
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
            headers["HTTP-Referer"] = "https://github.com/easternvikings/fogg"
            headers["X-Title"] = "Fogg"
        return headers

    def _send(self, body: dict, headers: dict, *, timeout_s=None, stop=None, on_delta=None) -> tuple[str, dict]:
        streaming = on_delta is not None
        endpoint = self.settings["endpoint"].rstrip("/")
        url = endpoint + "/chat/completions"
        force_local = bool(getattr(self.client, "local_only", False))
        local_only = force_local or (self.provider_id == "local" and is_loopback_url(url))
        eff_timeout = self._effective_timeout(timeout_s)
        if force_local:
            verify_local_inference_backend(
                endpoint,
                str(body.get("model") or self._effective_model() or ""),
                timeout=min(eff_timeout, 1.5),
            )
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        with _urlopen_interruptible(req, timeout=eff_timeout,
                                    stop=stop, talked_on_cls=self.client.talked_on_cls,
                                    local_only=local_only) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if streaming and "text/event-stream" in ctype:
                parts: list[str] = []
                usage: dict = {}
                for ev in _iter_sse_events(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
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
        added_think_prefill = False
        if self.provider_id == "local" and api_msgs and api_msgs[-1].get("role") == "user":
            zts = self.settings.get("zero_think_suffix") or ""
            if zts and isinstance(api_msgs[-1].get("content"), str):
                cur_c = api_msgs[-1]["content"]
                sep = "\n" if (cur_c and not cur_c.endswith("\n") and not zts.startswith("\n")) else ""
                api_msgs[-1]["content"] = cur_c + sep + zts
            stp = self.settings.get("stop_think_prefix") or ""
            if stp:
                api_msgs.append({"role": "assistant", "content": stp})
                added_think_prefill = True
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
        if self.provider_id == "local" and self.settings.get("cache_prompt", True) and "cache_prompt" not in ext:
            ext["cache_prompt"] = True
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
            retry_code = e.code
            if self.provider_id == "local" and retry_code in (400, 422) and ("cache_prompt" in body or added_think_prefill):
                # Non-llama.cpp local servers may reject `cache_prompt` or assistant prefill; retry cleanly.
                body.pop("cache_prompt", None)
                if added_think_prefill and api_msgs and api_msgs[-1].get("role") == "assistant":
                    api_msgs.pop()
                    added_think_prefill = False
                try:
                    return self._send(body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                except urllib.error.HTTPError as e2:
                    err_msg = _format_http_error(e2)
                    retry_code = e2.code
            if retry_code == 400 or (self.provider_id == "local" and retry_code == 422):
                # Strip optional tuning fields rejected by strict/minimal servers and retry once.
                stripped = False
                for opt_key in ("response_format", "reasoning_effort", "cache_prompt"):
                    if opt_key in body:
                        body.pop(opt_key, None)
                        stripped = True
                if stripped:
                    try:
                        return self._send(body, headers, timeout_s=timeout_s, stop=stop, on_delta=on_delta)
                    except urllib.error.HTTPError as e3:
                        err_msg = _format_http_error(e3)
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
        endpoint = self.settings["endpoint"].rstrip("/")
        url = endpoint + "/responses"
        force_local = bool(getattr(self.client, "local_only", False))
        eff_timeout = self._effective_timeout(timeout_s)
        if force_local:
            verify_local_inference_backend(
                endpoint,
                str(body.get("model") or self._effective_model() or ""),
                timeout=min(eff_timeout, 1.5),
            )
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        with _urlopen_interruptible(req, timeout=eff_timeout,
                                    stop=stop, talked_on_cls=self.client.talked_on_cls,
                                    local_only=force_local) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if streaming and "text/event-stream" in ctype:
                parts: list[str] = []
                usage: dict = {}
                completed_text = ""
                for ev in _iter_sse_events(r, stop=stop, talked_on_cls=self.client.talked_on_cls):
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
        models_url = ep + "/models"
        try:
            with _open_http_request(
                urllib.request.Request(models_url, headers=headers),
                timeout=5,
                local_only=is_loopback_url(models_url),
            ) as r:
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
        run_dir: str = "",
        claude_brain_factory=None,
        talked_on_cls=RuntimeError,
        allow_fallback: bool = False,
        bypass_cooldown: bool = False,
    ):
        self.cfg = cfg or {}
        self.provider = normalize_provider(provider) if provider else provider_of(self.cfg)
        self.model_override = clean_model_name(model) or None
        self.effort_override = str(effort or "").strip() or None
        self.timeout_override = float(timeout_s) if timeout_s is not None else None
        self.config_dir = config_dir or os.path.join(
            os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "fogg"
        )
        self.run_dir = run_dir
        self.claude_brain_factory = claude_brain_factory
        self.talked_on_cls = talked_on_cls
        m_cfg = self.cfg.get("model") if isinstance(self.cfg, dict) else None
        self.local_only = isinstance(m_cfg, dict) and (m_cfg.get("local_only") is True)
        self.allow_fallback = False if self.local_only else bool(allow_fallback)
        self.bypass_cooldown = bool(bypass_cooldown)
        if self.local_only and self.provider != "local":
            raise RuntimeError(f"Refused non-local provider {self.provider!r} in local-only mode")
        self.adapter = self._build_adapter()

    def _build_adapter(self) -> BaseAdapter:
        if self.provider == "claude":
            return ClaudeCLIAdapter(self)
        if self.provider in ("codex", "opencode", "antigravity"):
            return SubprocessCLIAdapter(self, self.provider)
        if self.provider == "anthropic":
            return AnthropicAdapter(self)
        if self.provider == "gemini":
            return GeminiAdapter(self)
        return OpenAICompatAdapter(self, self.provider)

    def _child_client(self, prov: str) -> "ModelClient":
        if prov == self.provider:
            return self
        return ModelClient(
            self.cfg,
            provider=prov,
            model=None,
            effort=self.effort_override,
            timeout_s=self.timeout_override,
            config_dir=self.config_dir,
            run_dir=self.run_dir,
            claude_brain_factory=self.claude_brain_factory,
            talked_on_cls=self.talked_on_cls,
            allow_fallback=False,
            bypass_cooldown=True,
        )

    def _ordered_attempt_providers(self) -> tuple[list[str], dict | None]:
        if not self.allow_fallback:
            return [self.provider], None
        setting = fallback_setting_of(self.cfg)
        if setting == "off":
            return [self.provider], None
        cds = {} if self.bypass_cooldown else (active_provider_cooldowns(self.run_dir) if self.run_dir else {})
        snap = _load_or_build_provider_ready(self.cfg, self.config_dir, self.run_dir) if self.run_dir else None
        omap = {} if (self.bypass_cooldown and setting != "auto") else (
            snap["omarchy_map"] if snap is not None else omarchy_agents_summary()
        )
        primary_cd = None if self.bypass_cooldown else _provider_paused_state(self.provider, cds, omap)
        probe_local = (self.provider == "local") or (primary_cd is not None)
        cands = fallback_candidates(
            self.cfg, self.provider, self.config_dir,
            probe_local=probe_local, omarchy_map=omap, run_dir=self.run_dir, _ready_snap=snap,
        )
        if self.claude_brain_factory is None:
            cands = [p for p in cands if p != "claude"]
        if not cands:
            return [self.provider], primary_cd
        all_provs = [self.provider] + cands
        if self.bypass_cooldown:
            return all_provs, None

        healthy = [p for p in all_provs if _provider_paused_state(p, cds, omap) is None]
        paused = [p for p in all_provs if _provider_paused_state(p, cds, omap) is not None]
        if healthy:
            return healthy + paused, primary_cd
        return all_provs, primary_cd

    def _run_with_fallback(self, call_fn, *, on_delta=None, brain=None) -> tuple[str, dict]:
        order, primary_cd = self._ordered_attempt_providers()
        deferred_local = (
            self.allow_fallback
            and self.provider != "local"
            and fallback_setting_of(self.cfg) == "auto"
            and "local" not in order
            and primary_cd is None
        )
        primary_err: Exception | None = None
        first_err: Exception | None = None
        fallback_errors: list[tuple[str, str]] = []
        skipped_reason = str((primary_cd or {}).get("reason") or "")
        live_brain = brain

        def _close_brain():
            nonlocal live_brain
            if live_brain is not None:
                try:
                    live_brain.close()
                except Exception:
                    pass
                live_brain = None

        idx = 0
        while idx < len(order):
            prov = order[idx]
            emitted = [0]
            if on_delta is not None:
                def _delta(chunk, _em=emitted):
                    if chunk:
                        _em[0] += len(chunk)
                    on_delta(chunk)
                delta_cb = _delta
            else:
                delta_cb = None

            brain_prov = getattr(live_brain, "provider_id", "claude") if live_brain is not None else ""
            use_brain = live_brain if (live_brain is not None and brain_prov == prov) else None
            if live_brain is not None and brain_prov not in order[idx:]:
                _close_brain()

            child = self._child_client(prov)
            try:
                text, facts = call_fn(child, delta_cb, use_brain)
                if use_brain is not None:
                    live_brain = None
                if self.run_dir:
                    clear_provider_cooldown(prov, self.run_dir)
                out_facts = dict(facts or {})
                if prov != self.provider:
                    out_facts["provider"] = prov
                    out_facts["model"] = child.model
                    out_facts["fallback_from"] = self.provider
                    reason = str(primary_err) if primary_err is not None else skipped_reason
                    if reason:
                        out_facts["fallback_reason"] = _redact(reason)[:200]
                return text, out_facts
            except (KeyboardInterrupt, SystemExit):
                _close_brain()
                raise
            except Exception as exc:
                if self.talked_on_cls is not RuntimeError and isinstance(exc, self.talked_on_cls):
                    _close_brain()
                    raise
                if use_brain is not None:
                    _close_brain()
                if first_err is None:
                    first_err = exc
                if prov == self.provider:
                    primary_err = exc
                else:
                    fallback_errors.append((prov, _redact(str(exc))[:180]))
                if self.run_dir and not self.bypass_cooldown:
                    record_provider_cooldown(prov, str(exc), self.run_dir)
                if emitted[0] > 0:
                    raise
                if deferred_local:
                    need_local_now = (idx + 1 >= len(order))
                    cds_now = None
                    if not need_local_now and not self.bypass_cooldown:
                        cds_now = active_provider_cooldowns(self.run_dir) if self.run_dir else {}
                        omap_now = omarchy_agents_summary()
                        need_local_now = _provider_paused_state(order[idx + 1], cds_now, omap_now) is not None
                    if need_local_now:
                        deferred_local = False
                        if _provider_ready_for_fallback(self.cfg, "local", self.config_dir, explicit=False, probe_local=True):
                            if self.bypass_cooldown:
                                order.append("local")
                            else:
                                if cds_now is None:
                                    cds_now = active_provider_cooldowns(self.run_dir) if self.run_dir else {}
                                if _provider_paused_state("local", cds_now, {}) is None:
                                    order.insert(idx + 1, "local")
                                else:
                                    order.append("local")
                if len(order) == 1:
                    raise
            idx += 1

        _close_brain()
        final_err = primary_err if primary_err is not None else first_err
        if final_err is not None and fallback_errors:
            try:
                setattr(final_err, "fogg_fallback_errors", fallback_errors)
            except Exception:
                pass
        raise final_err  # type: ignore[misc]

    @property
    def model(self) -> str:
        return self.adapter._effective_model()

    def describe(self) -> str:
        return self.adapter.describe()

    def prepare(self, system_prompt: str, settle: float = 0.0):
        if self.allow_fallback and not self.bypass_cooldown:
            order, primary_cd = self._ordered_attempt_providers()
            if primary_cd and order and order[0] != self.provider:
                return self._child_client(order[0]).adapter.prepare(system_prompt, settle=settle)
        return self.adapter.prepare(system_prompt, settle=settle)

    def chat(self, messages, *, system_prompt="", json_mode=False, max_tokens=None,
             timeout_s=None, extra=None, stop=None, on_delta=None) -> tuple[str, dict]:
        return self._run_with_fallback(
            lambda child, delta_cb, _brain: child.adapter.chat(
                messages,
                system_prompt=system_prompt,
                json_mode=json_mode,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                extra=extra,
                stop=stop,
                on_delta=delta_cb,
            ),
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
        def _call(child: "ModelClient", delta_cb, use_brain):
            if child.provider == "claude" and use_brain is not None:
                return use_brain.ask(user_prompt, stop=stop, on_delta=delta_cb)
            tuned = tune_routing_prompt(child.provider, system_prompt, child.cfg)
            if child.provider == "antigravity" and use_brain is not None:
                full_prompt, _ = SubprocessCLIAdapter._compose_prompt(
                    [{"role": "user", "content": user_prompt}], tuned,
                )
                return use_brain.ask(full_prompt, timeout_s=timeout_s, stop=stop, on_delta=delta_cb)
            return child.adapter.chat(
                [{"role": "user", "content": user_prompt}],
                system_prompt=tuned,
                json_mode=True,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                extra=extra,
                stop=stop,
                on_delta=delta_cb,
            )

        return self._run_with_fallback(_call, on_delta=on_delta, brain=brain)

    def web_search(self, system_prompt: str, user_prompt: str, *, timeout_s=None, stop=None, on_delta=None):
        return self.adapter.web_search(
            system_prompt, user_prompt, timeout_s=timeout_s, stop=stop, on_delta=on_delta
        )

    def check(self) -> tuple[bool, str, str]:
        return self.adapter.check()
