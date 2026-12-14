"""Repo-aware auto-hotwords ("Codebase Vocab Sync") for Fogg.

Detects the active git repository from the focused Hyprland window (via /proc/<pid>/cwd
descendants, window title paths, or configured fallback paths), extracts bounded
high-signal technical vocabulary without spawning slow subprocesses, and serves
hotwords in <1 ms via in-memory + tmpfs caching with non-blocking background refresh.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import tomllib
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------- constants --

DEFAULT_MAX_WORDS = 64
DEFAULT_TTL_S = 60.0
DEFAULT_BUDGET_MS = 45.0
DEFAULT_MAX_FILES = 36
DEFAULT_MAX_FILE_BYTES = 16384
DEFAULT_MAX_DISCOVERED_FILES = 400
DEFAULT_MAX_DEPTH = 3
INTERNAL_WORD_CAP = 128
MAX_RECENT_REPOS = 16
FAST_MEM_HIT_GRACE_S = 2.0

_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".jj",
    "node_modules", "bower_components", "jspm_packages",
    "target", "dist", "build", "out", "bin", "obj",
    ".venv", "venv", ".virtualenv", "virtualenv", "env",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".pytype",
    ".next", ".nuxt", ".svelte-kit", ".astro", ".turbo", ".parcel-cache", ".cache",
    "vendor", "third_party", "external", "deps", "_build", "zig-out", "zig-cache",
    "coverage", "htmlcov", ".tox", ".nox", ".eggs", ".gradle", ".idea", ".vscode",
    "assets", "images", "fonts", "sounds", "media", "static", "public", "migrations",
    "__tests__", "testdata", "fixtures",
})

_TEST_DIR_NAMES = frozenset({"test", "tests", "spec", "specs", "e2e", "integration"})

_STDLIB_AND_TEST_NOISE = frozenset({
    "setup", "teardown", "setupclass", "teardownclass", "testcase", "unittest",
    "magicmock", "patch", "mock", "stringio", "bytesio", "temporarydirectory",
    "namedtemporaryfile", "namedtuple", "dataclass", "defaultdict", "ordereddict",
    "exception", "baseexception", "valueerror", "typeerror", "keyerror", "indexerror",
    "attributeerror", "runtimeerror", "oserror", "ioerror", "assertionerror",
    "notimplementederror", "stopiteration", "timeouterror", "filenotfounderror",
    "permissionerror", "connectionerror", "brokenpipeerror", "unicodedecodeerror",
    "jsondecodeerror", "tomldecodeerror", "subprocesserror", "calledprocesserror",
    "threading", "thread", "event", "lock", "rlock", "condition", "semaphore",
    "queue", "deque", "counter", "pathlib", "subprocess", "popen", "callable",
    "iterable", "sequence", "mapping", "optional", "union", "tuple", "dict", "list",
    "bool", "bytes", "float", "object", "staticmethod", "classmethod", "property",
    "post", "get", "put", "delete", "head", "options", "http", "https",
    "numberanimation", "coloranimation", "propertyanimation", "sequentialanimation",
})

_SOURCE_EXTS = frozenset({
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".rs", ".go", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp",
    ".qml", ".java", ".kt", ".kts", ".scala", ".rb", ".swift", ".zig",
    ".lua", ".sh", ".bash", ".zsh", ".fish", ".sql", ".proto", ".graphql",
    ".gql", ".ex", ".exs", ".erl", ".cs", ".fs", ".php", ".dart", ".vue",
    ".svelte", ".frag", ".vert", ".wgsl", ".glsl",
})

_CODING_WINDOW_HINTS = (
    "foot", "kitty", "alacritty", "ghostty", "wezterm", "konsole", "gnome-terminal",
    "xterm", "urxvt", "st-256color", "tilix", "terminator", "rio", "warp",
    "tmux", "zellij", "code", "vscodium", "cursor", "windsurf", "zed", "t3",
    "neovim", "nvim", "vim", "gvim", "emacs", "helix", "sublime", "kate",
    "jetbrains", "idea", "pycharm", "goland", "rustrover", "clion", "webstorm",
    "datagrip", "rider", "phpstorm", "rubymine", "android-studio", "antigravity",
    "claude", "codex", "opencode",
)

_NON_REPO_WINDOW_HINTS = (
    "firefox", "chromium", "google-chrome", "chrome", "brave", "vivaldi", "opera",
    "zen", "librewolf", "epiphany", "safari", "edge",
    "slack", "discord", "vesktop", "telegram", "signal", "element", "whatsapp",
    "thunderbird", "geary", "mailspring",
    "spotify", "mpv", "vlc", "steam", "lutris", "heroic", "obs", "gimp", "blender",
    "nautilus", "dolphin", "thunar", "pcmanfm",
)

_MANIFEST_FILES = (
    "package.json",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "Makefile",
    "GNUmakefile",
    "manifest.json",
    "requirements.txt",
)

_BRANCH_NOISE = frozenset({
    "feat", "feature", "fix", "bugfix", "hotfix", "chore", "docs", "doc",
    "refactor", "style", "perf", "test", "tests", "ci", "cd", "build",
    "release", "wip", "tmp", "temp", "dev", "develop", "development",
    "main", "master", "head", "origin", "upstream", "merge", "revert",
    "patch", "update", "bump", "deps", "dependabot", "renovate", "swarm",
    "t3", "pr", "issue", "ticket", "task", "branch", "staging", "prod",
})

_GENERIC_SCRIPTS_AND_TARGETS = frozenset({
    "all", "default", "clean", "distclean", "build", "rebuild", "install",
    "uninstall", "test", "tests", "check", "lint", "fmt", "format", "dev",
    "start", "stop", "restart", "run", "serve", "watch", "help", "docs",
    "doc", "release", "publish", "deploy", "pack", "package", "prepare",
    "prepublish", "postinstall", "prebuild", "postbuild", "typecheck",
    "coverage", "bench", "benchmark", "phony", "force", "verify", "setup",
})

_GENERIC_FILENAMES = frozenset({
    "index", "main", "app", "init", "mod", "lib", "utils", "util", "helper",
    "helpers", "common", "shared", "types", "type", "config", "conf", "cfg",
    "settings", "setup", "test", "tests", "spec", "specs", "mock", "mocks",
    "fake", "fakes", "stub", "stubs", "fixture", "fixtures", "conftest",
    "base", "core", "internal", "public", "private", "const", "constants",
    "errors", "error", "exceptions", "models", "model", "schema", "schemas",
    "views", "view", "routes", "route", "router", "client", "server", "cli",
    "api", "web", "ui", "readme", "license", "changelog", "contributing",
    "makefile", "dockerfile", "version", "manage", "run", "entry", "entries",
})

_CORE_STOPWORDS = frozenset({
    # Common English words & language keywords (filtered everywhere, including branch/repo names)
    "the", "and", "for", "with", "from", "this", "that", "have", "has", "had",
    "will", "would", "could", "should", "might", "must", "shall", "can", "may",
    "your", "our", "their", "its", "his", "her", "you", "they", "them", "she",
    "who", "whom", "which", "what", "when", "where", "why", "how", "all", "any",
    "both", "each", "few", "more", "most", "other", "some", "such", "only", "own",
    "same", "than", "too", "very", "just", "now", "not", "but", "are", "was",
    "were", "been", "being", "does", "did", "doing", "done", "into", "onto",
    "over", "under", "after", "before", "between", "through", "during", "without",
    "within", "about", "above", "below", "again", "further", "then", "once",
    "here", "there", "also", "still", "even", "ever", "never", "always", "often",
    "use", "used", "using", "uses", "make", "made", "making", "get", "got",
    "set", "put", "let", "see", "seen", "say", "said", "take", "took", "give",
    "gave", "find", "found", "keep", "kept", "call", "called", "work", "works",
    "working", "need", "needs", "want", "wants", "like", "good", "well", "new",
    "old", "big", "small", "long", "short", "high", "low", "fast", "slow", "one",
    "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "first", "second", "third", "last", "next", "prev", "previous", "current",
    "yes", "out", "off", "per", "via", "etc", "non", "pre", "sub", "auto",
    "def", "class", "struct", "enum", "trait", "impl", "interface", "protocol",
    "return", "import", "export", "module", "package", "namespace", "include",
    "const", "var", "val", "mut", "ref", "async", "await", "yield", "lambda",
    "true", "false", "none", "null", "nil", "undefined", "void", "self", "cls",
    "super", "try", "catch", "except", "finally", "throw", "throws", "raise",
    "pass", "break", "continue", "match", "case", "switch", "default", "else",
    "elif", "while", "loop", "until", "public", "private", "protected", "static",
    "final", "abstract", "override", "virtual", "extern", "inline", "unsafe",
    "int", "uint", "str", "bool", "float", "double", "char", "byte", "bytes",
    "dict", "list", "tuple", "object", "string", "number", "boolean", "array",
    "com", "org", "net", "www", "http", "https", "localhost",
})

_STOPWORDS = _CORE_STOPWORDS | frozenset({
    # Generic programming boilerplate (filtered from source/identifier scans)
    "map", "vec", "box", "arc", "opt", "option", "result", "error", "err",
    "value", "values", "data", "info", "item", "items", "name", "names", "path",
    "paths", "file", "files", "dir", "dirs", "folder", "line", "lines", "text",
    "node", "nodes", "key", "keys", "arg", "args", "kwargs", "param", "params",
    "opts", "options", "cfg", "config", "conf", "ctx", "context", "req", "res",
    "resp", "request", "response", "payload", "header", "headers", "body",
    "state", "status", "mode", "kind", "type", "types", "util", "utils", "helper",
    "helpers", "common", "shared", "base", "core", "main", "index", "init",
    "test", "tests", "spec", "mock", "fake", "stub", "fixture", "assert",
    "src", "lib", "bin", "pkg", "cmd", "app", "apps", "web", "api", "cli",
    "dev", "prod", "build", "dist", "tmp", "temp", "log", "logs",
    "add", "del", "run", "start", "stop", "read", "write", "open", "close",
    "load", "save", "send", "recv", "create", "update", "delete", "remove",
    "check", "parse", "format", "render", "handle", "handler", "process",
    "manager", "service", "client", "server", "worker", "runner", "builder",
    "factory", "provider", "controller", "store", "print", "show",
    "search", "count", "size", "length", "width", "height", "end",
    "raw", "clean", "empty", "valid", "invalid", "enabled", "disabled", "active",
    "ready", "failed", "timeout", "limit", "max", "min", "num", "idx", "pos",
    "len", "buf", "buffer", "msg", "message", "std", "env", "sys", "url", "uri",
    "json", "toml", "yaml", "yml", "xml", "html", "css", "txt", "csv", "png",
    "jpg", "jpeg", "svg", "wav", "mp3", "lock", "sum", "mod", "git", "github",
    "gitlab", "bitbucket", "version", "author", "description", "license", "readme",
    "dependencies", "devdependencies", "peerdependencies", "scripts", "workspace",
    "project", "repository", "branch", "commit", "merge", "pull", "push",
    "clone", "copy", "move", "patch", "apply", "reset", "clear", "flush",
    "retry", "abort", "cancel", "pause", "resume", "sleep", "delay", "wait",
    "time", "date", "clock", "timer", "title", "label", "button", "panel",
    "window", "screen", "widget", "table", "field", "fields",
    "record", "schema", "column", "row", "rows", "entry", "entries",
    "total", "offset", "range", "color", "colors", "theme", "style", "props",
    "event", "events", "input", "output", "chunk", "frame", "block",
    "word", "words", "chars", "root", "head", "tail",
    "left", "right", "top", "bottom", "front", "back", "enter", "exit", "begin",
    "finish", "complete", "unknown", "generic", "custom", "extra", "local",
    "global", "remote", "internal", "external", "wrapper", "adapter",
})

# Regexes compiled once at import time (pure stdlib, <0.2ms).
_RE_TITLE_PATH = re.compile(r"(?:~|/[A-Za-z0-9._-]+)(?:/[A-Za-z0-9._@+-]+)+")
_RE_TITLE_SPLIT = re.compile(r"\s+(?:—|–|-|\||·)\s+|:\s+")
_RE_CAMEL_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+")
_RE_HEX_LIKE = re.compile(r"^[0-9a-fA-F]+$")
_RE_VERSION_LIKE = re.compile(r"^v\d+(?:\.\d+)*$", re.IGNORECASE)
_RE_PEP508_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_RE_MAKE_TARGET = re.compile(r"^([A-Za-z][A-Za-z0-9_.-]{2,32})\s*:(?!=)")
_RE_GO_MODULE = re.compile(r"^\s*module\s+(\S+)")
_RE_GO_REQ_LINE = re.compile(r"^\s*(?:require\s+)?([A-Za-z0-9._-]+(?:/[A-Za-z0-9._@-]+)+)\s+v\d")
_RE_TYPE_DECL = re.compile(
    r"\b(?:class|struct|enum|trait|interface|type|protocol|record|component)\s+([A-Z][A-Za-z0-9_]{2,35})\b"
)
_RE_FUNC_DECL = re.compile(
    r"\b(?:def|fn|func|function)\s+([A-Za-z][A-Za-z0-9_]{3,35})\b"
)
_RE_CAMEL_IDENT = re.compile(r"\b([A-Z][a-z]{1,20}[A-Z][A-Za-z0-9]{1,24})\b")
_RE_SAFE_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9]{2,35}$")
_RE_SAFE_PHRASE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:\s+[A-Za-z][A-Za-z0-9]*){0,2}$")


# ---------------------------------------------------------------- cache --

@dataclass(frozen=True)
class RepoVocabEntry:
    repo_root: str
    head_sig: str
    branch: str
    words: tuple[str, ...]
    canonical_terms: tuple[str, ...]
    scanned_at: float
    monotonic_at: float
    scan_ms: float
    sources: dict[str, int]


_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[str, RepoVocabEntry] = {}
_RECENT_REPOS: dict[str, str] = {}  # basename_lower -> repo_root
_LAST_REPO_ROOT: str = ""
_REFRESHING: set[str] = set()
_DISK_CACHE_MTIME: dict[str, int] = {}  # cache_path -> mtime_ns


def clear_cache() -> None:
    """Clear in-memory repo vocabulary cache (for tests or manual reset)."""
    global _LAST_REPO_ROOT
    with _CACHE_LOCK:
        _MEM_CACHE.clear()
        _RECENT_REPOS.clear()
        _LAST_REPO_ROOT = ""
        _REFRESHING.clear()
        _DISK_CACHE_MTIME.clear()


def _disk_cache_path(cache_dir: str | None) -> str:
    if not cache_dir:
        return ""
    return os.path.join(cache_dir, "repo_vocab_cache.json")


def _load_disk_cache_locked(cache_path: str) -> None:
    global _LAST_REPO_ROOT
    if not cache_path:
        return
    try:
        st = os.stat(cache_path)
    except OSError:
        return
    if _DISK_CACHE_MTIME.get(cache_path) == st.st_mtime_ns:
        return
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    _DISK_CACHE_MTIME[cache_path] = st.st_mtime_ns
    recent = data.get("recent")
    if isinstance(recent, dict):
        for k, v in recent.items():
            if isinstance(k, str) and isinstance(v, str) and k and v:
                _RECENT_REPOS.setdefault(k, v)
    last_root = data.get("last_repo_root")
    if isinstance(last_root, str) and last_root and not _LAST_REPO_ROOT:
        _LAST_REPO_ROOT = last_root
    entries = data.get("entries")
    if isinstance(entries, dict):
        now_mono = time.monotonic()
        now_wall = time.time()
        for root, item in entries.items():
            if not isinstance(root, str) or not isinstance(item, dict):
                continue
            existing = _MEM_CACHE.get(root)
            scanned_at = float(item.get("scanned_at") or 0.0)
            if existing is not None and existing.scanned_at >= scanned_at:
                continue
            age = max(0.0, now_wall - scanned_at) if scanned_at > 0 else 999999.0
            words = tuple(str(w) for w in (item.get("words") or []) if isinstance(w, str) and w)
            canon = tuple(str(w) for w in (item.get("canonical_terms") or []) if isinstance(w, str) and w)
            sources = item.get("sources") if isinstance(item.get("sources"), dict) else {}
            _MEM_CACHE[root] = RepoVocabEntry(
                repo_root=root,
                head_sig=str(item.get("head_sig") or ""),
                branch=str(item.get("branch") or ""),
                words=words,
                canonical_terms=canon,
                scanned_at=scanned_at,
                monotonic_at=now_mono - age,
                scan_ms=float(item.get("scan_ms") or 0.0),
                sources={str(k): int(v) for k, v in sources.items() if isinstance(v, (int, float))},
            )


def _save_disk_cache(cache_path: str) -> None:
    if not cache_path:
        return
    with _CACHE_LOCK:
        # Keep most recent MAX_RECENT_REPOS entries.
        ordered = sorted(_MEM_CACHE.values(), key=lambda e: e.scanned_at, reverse=True)[:MAX_RECENT_REPOS]
        payload = {
            "version": 1,
            "last_repo_root": _LAST_REPO_ROOT,
            "recent": dict(list(_RECENT_REPOS.items())[-MAX_RECENT_REPOS:]),
            "entries": {
                e.repo_root: {
                    "head_sig": e.head_sig,
                    "branch": e.branch,
                    "words": list(e.words[:INTERNAL_WORD_CAP]),
                    "canonical_terms": list(e.canonical_terms[:INTERNAL_WORD_CAP]),
                    "scanned_at": e.scanned_at,
                    "scan_ms": round(e.scan_ms, 2),
                    "sources": dict(e.sources),
                }
                for e in ordered
            },
        }
    try:
        parent = os.path.dirname(cache_path)
        if parent:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        tmp = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, cache_path)
        st = os.stat(cache_path)
        with _CACHE_LOCK:
            _DISK_CACHE_MTIME[cache_path] = st.st_mtime_ns
    except OSError:
        pass


def _remember_repo_locked(repo_root: str) -> None:
    global _LAST_REPO_ROOT
    if not repo_root:
        return
    _LAST_REPO_ROOT = repo_root
    base = os.path.basename(repo_root.rstrip(os.sep)).strip().lower()
    if base:
        _RECENT_REPOS[base] = repo_root
        while len(_RECENT_REPOS) > MAX_RECENT_REPOS:
            oldest = next(iter(_RECENT_REPOS))
            _RECENT_REPOS.pop(oldest, None)


# ---------------------------------------------------------------- git helpers --

def find_git_root(path: str | os.PathLike[str] | None) -> str | None:
    """Walk upward from `path` looking for a `.git` directory or worktree pointer file."""
    if not path:
        return None
    try:
        raw = os.path.expanduser(str(path).strip())
        if not raw:
            return None
        cur = os.path.realpath(raw)
    except OSError:
        return None
    if not os.path.exists(cur):
        return None
    if not os.path.isdir(cur):
        cur = os.path.dirname(cur)
    for _ in range(32):
        git_marker = os.path.join(cur, ".git")
        if os.path.isdir(git_marker) or os.path.isfile(git_marker):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def _resolve_git_dir(repo_root: str) -> str | None:
    marker = os.path.join(repo_root, ".git")
    if os.path.isdir(marker):
        return marker
    if os.path.isfile(marker):
        try:
            with open(marker, "r", encoding="utf-8", errors="replace") as f:
                first = f.readline(512).strip()
            if first.lower().startswith("gitdir:"):
                rel = first.split(":", 1)[1].strip()
                if rel:
                    full = rel if os.path.isabs(rel) else os.path.join(repo_root, rel)
                    return os.path.realpath(full)
        except OSError:
            return None
    return None


def _safe_mtime_ns(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def read_git_head_info(repo_root: str) -> tuple[str, str]:
    """Return `(branch_name, head_signature)` using fast file/stat reads only."""
    git_dir = _resolve_git_dir(repo_root)
    branch = ""
    head_parts: list[str] = []
    if git_dir:
        head_path = os.path.join(git_dir, "HEAD")
        try:
            with open(head_path, "r", encoding="utf-8", errors="replace") as f:
                head_raw = f.readline(256).strip()
        except OSError:
            head_raw = ""
        if head_raw.startswith("ref:"):
            ref = head_raw.split(":", 1)[1].strip()
            if ref.startswith("refs/heads/"):
                branch = ref[len("refs/heads/"):]
            else:
                branch = ref.rsplit("/", 1)[-1]
            ref_path = os.path.join(git_dir, ref)
            # In linked worktrees, packed-refs/refs may live under commondir.
            ref_mt = _safe_mtime_ns(ref_path)
            if not ref_mt:
                common_file = os.path.join(git_dir, "commondir")
                try:
                    with open(common_file, "r", encoding="utf-8", errors="replace") as cf:
                        cdir = cf.readline(256).strip()
                    if cdir:
                        common_root = cdir if os.path.isabs(cdir) else os.path.join(git_dir, cdir)
                        ref_mt = _safe_mtime_ns(os.path.join(common_root, ref)) or _safe_mtime_ns(
                            os.path.join(common_root, "packed-refs")
                        )
                except OSError:
                    pass
            head_parts.append(f"ref={ref}:{ref_mt}")
        elif head_raw:
            head_parts.append(f"sha={head_raw[:12]}")
        head_parts.append(f"idx={_safe_mtime_ns(os.path.join(git_dir, 'index'))}")
    # Include mtimes of top-level manifests so editing package.json/pyproject.toml invalidates cache.
    manifest_mts = []
    for fname in _MANIFEST_FILES:
        mt = _safe_mtime_ns(os.path.join(repo_root, fname))
        if mt:
            manifest_mts.append(f"{fname}:{mt}")
    if manifest_mts:
        head_parts.append("m=" + ",".join(manifest_mts))
    return branch, "|".join(head_parts)


# ---------------------------------------------------------------- window detection --

def _is_non_repo_window(window: dict[str, Any] | None) -> bool:
    if not isinstance(window, dict):
        return False
    cls = str(window.get("class") or "").strip().lower()
    if not cls:
        return False
    return any(h in cls for h in _NON_REPO_WINDOW_HINTS)


def _is_coding_window(window: dict[str, Any] | None) -> bool:
    if not isinstance(window, dict):
        return False
    cls = str(window.get("class") or "").strip().lower()
    title = str(window.get("title") or "").strip().lower()
    tags = [str(t).lower() for t in (window.get("tags") or [])]
    if any("terminal" in t for t in tags):
        return True
    if cls and any(h in cls for h in _CODING_WINDOW_HINTS):
        return True
    if title and any(h in title for h in ("visual studio code", "cursor", "t3 code", "neovim", "nvim", "tmux")):
        return True
    return False


def _read_children_from_task(pid: int, proc_root: str) -> list[int] | None:
    """Read direct child PIDs via `<proc_root>/<pid>/task/*/children` (zero subprocesses)."""
    task_dir = os.path.join(proc_root, str(pid), "task")
    try:
        tids = os.listdir(task_dir)
    except OSError:
        return None
    children: list[int] = []
    found_any_file = False
    for tid in tids[:16]:
        cpath = os.path.join(task_dir, tid, "children")
        try:
            with open(cpath, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read(4096)
            found_any_file = True
        except OSError:
            continue
        for tok in raw.split():
            if tok.isdigit():
                children.append(int(tok))
    return children if found_any_file else None


def _build_ppid_children_map(proc_root: str, *, deadline: float) -> dict[int, list[int]]:
    """Fallback parent->children map from `<proc_root>/<pid>/stat` or `status`."""
    mapping: dict[int, list[int]] = {}
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return mapping
    scanned = 0
    for name in entries:
        if not name.isdigit():
            continue
        scanned += 1
        if scanned > 2048 or time.monotonic() >= deadline:
            break
        cpid = int(name)
        ppid = 0
        stat_path = os.path.join(proc_root, name, "stat")
        try:
            with open(stat_path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read(512)
            rparen = raw.rfind(")")
            if rparen >= 0:
                fields = raw[rparen + 1:].split()
                if len(fields) >= 2 and fields[1].isdigit():
                    ppid = int(fields[1])
        except OSError:
            pass
        if ppid <= 0:
            status_path = os.path.join(proc_root, name, "status")
            try:
                with open(status_path, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if line.startswith("PPid:"):
                            val = line.split(":", 1)[1].strip()
                            if val.isdigit():
                                ppid = int(val)
                            break
            except OSError:
                continue
        if ppid > 0:
            mapping.setdefault(ppid, []).append(cpid)
    return mapping


def _proc_candidate_pids(root_pid: int, proc_root: str = "/proc", *, max_depth: int = 8, max_procs: int = 64) -> list[int]:
    """Return `[deepest/newest descendants..., root_pid]` bounded by depth, count, and time."""
    if root_pid <= 0:
        return []
    deadline = time.monotonic() + 0.012
    visited: dict[int, int] = {root_pid: 0}
    queue: deque[tuple[int, int]] = deque([(root_pid, 0)])
    fallback_map: dict[int, list[int]] | None = None

    while queue and len(visited) < max_procs and time.monotonic() < deadline:
        cur, depth = queue.popleft()
        if depth >= max_depth:
            continue
        kids = _read_children_from_task(cur, proc_root)
        if kids is None:
            if fallback_map is None:
                fallback_map = _build_ppid_children_map(proc_root, deadline=deadline)
            kids = fallback_map.get(cur, [])
        for k in kids:
            if k > 0 and k not in visited:
                visited[k] = depth + 1
                queue.append((k, depth + 1))
                if len(visited) >= max_procs:
                    break

    # Deepest active child (shell/editor/agent) first, tie-breaking on newer/higher PID.
    ordered = sorted(visited.items(), key=lambda kv: (kv[1], kv[0]), reverse=True)
    return [pid for pid, _depth in ordered]


def _repo_from_proc_pid(pid: int, proc_root: str = "/proc") -> str | None:
    for cpid in _proc_candidate_pids(pid, proc_root=proc_root):
        cwd_link = os.path.join(proc_root, str(cpid), "cwd")
        try:
            cwd = os.readlink(cwd_link)
        except OSError:
            continue
        if not cwd or cwd == "/":
            continue
        root = find_git_root(cwd)
        if root:
            return root
    return None


def _paths_from_title(title: str) -> list[str]:
    if not title:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for m in _RE_TITLE_PATH.finditer(title):
        raw = m.group(0).rstrip(".,;:)]}>\"'")
        if raw and raw not in seen:
            seen.add(raw)
            out.append(raw)
    return out


def _match_known_repo_in_title(title: str, known: dict[str, str]) -> str | None:
    if not title or not known:
        return None
    segments = [seg.strip().lower() for seg in _RE_TITLE_SPLIT.split(title) if seg.strip()]
    for seg in segments:
        if seg in known:
            root = find_git_root(known[seg])
            if root:
                return root
        # Also handle trailing folder segment like `~/Work/fogg` or `src/fogg`
        tail = seg.rsplit("/", 1)[-1].strip()
        if tail in known:
            root = find_git_root(known[tail])
            if root:
                return root
    return None


def detect_active_repo(
    window: dict[str, Any] | None = None,
    *,
    proc_root: str = "/proc",
    fallback_paths: Sequence[str] = (),
    cache_dir: str | None = None,
    allow_recent_title_match: bool = True,
) -> dict[str, Any]:
    """Detect the active git repo from the focused window context without slow subprocesses."""
    win = window if isinstance(window, dict) else {}
    cls = str(win.get("class") or "").strip()
    title = str(win.get("title") or "").strip()
    raw_pid = win.get("pid", 0)
    try:
        pid = int(raw_pid or 0)
    except (TypeError, ValueError):
        pid = 0

    base_info = {
        "repo_root": None,
        "source": "none",
        "pid": pid,
        "window_class": cls,
        "window_title": title,
    }

    # 1. Focused window PID + descendant processes' /proc/<pid>/cwd.
    if pid > 0:
        root = _repo_from_proc_pid(pid, proc_root=proc_root)
        if root:
            return {**base_info, "repo_root": root, "source": "proc_cwd"}

    # 2. Explicit filesystem paths present in the window title (e.g. `~/Work/fogg`).
    if title:
        for cand in _paths_from_title(title):
            root = find_git_root(cand)
            if root:
                return {**base_info, "repo_root": root, "source": "window_title"}

    # 3. Title segment match against configured fallback paths or recent repos (coding windows only).
    known_fallbacks: dict[str, str] = {}
    valid_fallbacks: list[str] = []
    for fp in fallback_paths or ():
        root = find_git_root(fp)
        if root:
            valid_fallbacks.append(root)
            known_fallbacks[os.path.basename(root).lower()] = root

    if title and known_fallbacks and not _is_non_repo_window(win):
        hit = _match_known_repo_in_title(title, known_fallbacks)
        if hit:
            return {**base_info, "repo_root": hit, "source": "window_title"}

    if allow_recent_title_match and title and _is_coding_window(win) and not _is_non_repo_window(win):
        cpath = _disk_cache_path(cache_dir)
        with _CACHE_LOCK:
            if cpath:
                _load_disk_cache_locked(cpath)
            recent_copy = dict(_RECENT_REPOS)
        hit = _match_known_repo_in_title(title, recent_copy)
        if hit:
            return {**base_info, "repo_root": hit, "source": "recent_title"}

    # 4. Configured explicit fallback paths (skip when clearly focused on a browser/chat/media app).
    if valid_fallbacks and not _is_non_repo_window(win):
        return {**base_info, "repo_root": valid_fallbacks[0], "source": "fallback_path"}

    return base_info


# ---------------------------------------------------------------- tokenization & filtering --

def is_noise_token(token: str, *, strict_boilerplate: bool = True) -> bool:
    """True when `token` is a stopword, hash, pure number, or otherwise unsuitable for STT."""
    s = str(token or "").strip()
    if not s or len(s) < 3 or len(s) > 36:
        return True
    if not s.isascii():
        return True
    if not _RE_SAFE_TOKEN.match(s):
        return True
    low = s.lower()
    if low in (_STOPWORDS if strict_boilerplate else _CORE_STOPWORDS):
        return True
    if strict_boilerplate and low in _STDLIB_AND_TEST_NOISE:
        return True
    if strict_boilerplate and (
        (s.startswith(("Fake", "Mock", "Stub", "Test")) and len(s) > 4 and s[4].isupper())
        or (s.endswith("Error") and low in _STDLIB_AND_TEST_NOISE)
    ):
        return True
    if _RE_VERSION_LIKE.match(s):
        return True
    # Filter hex hashes / commit SHAs (e.g. `124717d5`, `aad8a57d`, `deadbeef1234`)
    if len(s) >= 7 and _RE_HEX_LIKE.match(s) and (any(c.isdigit() for c in s) or len(s) >= 10):
        return True
    # Require at least 2 ASCII letters and no long trailing/numeric junk.
    letters = sum(1 for c in s if c.isalpha())
    digits = sum(1 for c in s if c.isdigit())
    if letters < 2:
        return True
    if digits > 0 and digits >= letters:
        return True
    # Filter single-letter repeated spam like `aaaa` or `xxxx`.
    if len(set(low)) <= 1:
        return True
    return False


def is_safe_canonical_term(term: str) -> bool:
    """True ONLY when `term` has unambiguous mixed-case technical structure.

    Protects ordinary English words (e.g. `Main`, `Audio`, `Cache`, `Status`) from
    ever being altered while allowing unambiguous technical symbols/brands like
    `FastAPI`, `PyTorch`, `PostgreSQL`, `TypeScript`, `LiveSubtitles`, `useState`.
    """
    s = str(term or "").strip()
    if not s or len(s) < 4 or len(s) > 36 or not s.isascii():
        return False
    if not _RE_SAFE_TOKEN.match(s):
        return False
    if is_noise_token(s):
        return False
    has_lower = any(c.islower() for c in s)
    has_internal_upper = any(c.isupper() for c in s[1:])
    return has_lower and has_internal_upper


def split_identifier_tokens(raw: str, *, strict_boilerplate: bool = True) -> list[str]:
    """Split snake_case, kebab-case, slash, dot, and CamelCase into clean STT tokens."""
    text = str(raw or "").strip()
    if not text:
        return []
    tokens: list[str] = []
    # First split on structural separators.
    for seg in re.split(r"[/\\._:\-\s@]+", text):
        seg = seg.strip()
        if not seg:
            continue
        # Keep intact CamelCase/mixed-case identifier if clean.
        if not is_noise_token(seg, strict_boilerplate=strict_boilerplate):
            tokens.append(seg)
        # Also split CamelCase subparts if compound.
        parts = _RE_CAMEL_SPLIT.findall(seg)
        if len(parts) > 1:
            for p in parts:
                if not is_noise_token(p, strict_boilerplate=strict_boilerplate):
                    tokens.append(p)
    return tokens


def _stt_phrase_from_compound(raw: str) -> str:
    """Build a short space-separated STT-friendly phrase from a kebab/snake project or dep name."""
    segs = [p for p in re.split(r"[_.\-]+", str(raw or "").strip()) if p]
    if not (2 <= len(segs) <= 3):
        return ""
    cleaned: list[str] = []
    non_stop = 0
    for p in segs:
        if not p.isascii() or not re.match(r"^[A-Za-z][A-Za-z0-9]{1,20}$", p):
            return ""
        if len(p) < 2 or _RE_VERSION_LIKE.match(p):
            return ""
        if len(p) >= 3 and not is_noise_token(p):
            non_stop += 1
        cleaned.append(p)
    if non_stop == 0:
        return ""
    phrase = " ".join(cleaned)
    return phrase if (len(phrase) <= 36 and _RE_SAFE_PHRASE.match(phrase)) else ""


class _TermBag:
    """Weighted, deduplicated term collector with bounded frequency boost and richer-case preference."""

    __slots__ = ("_base", "_hits", "_best_form", "_sources")

    def __init__(self) -> None:
        self._base: dict[str, float] = {}
        self._hits: dict[str, int] = {}
        self._best_form: dict[str, str] = {}
        self._sources: dict[str, int] = {}

    @staticmethod
    def _case_rank(s: str) -> tuple[int, int]:
        has_lower = any(c.islower() for c in s)
        has_internal_upper = any(c.isupper() for c in s[1:])
        has_upper = any(c.isupper() for c in s)
        if has_lower and has_internal_upper:
            return (3, sum(1 for c in s if c.isupper()))
        if has_lower and has_upper:
            return (2, 1)
        if has_lower:
            return (1, 0)
        return (0, 0)

    def add(self, term: str, weight: float, source: str, *, strict_boilerplate: bool = True) -> None:
        s = " ".join(str(term or "").split()).strip()
        if not s or len(s) > 48:
            return
        if " " in s:
            if not _RE_SAFE_PHRASE.match(s):
                return
            parts = s.split()
            if not any(not is_noise_token(p, strict_boilerplate=strict_boilerplate) for p in parts):
                return
        else:
            if is_noise_token(s, strict_boilerplate=strict_boilerplate):
                return
        low = s.lower()
        prev = self._base.get(low)
        if prev is None:
            self._base[low] = weight
            self._hits[low] = 1
            self._best_form[low] = s
            self._sources[source] = self._sources.get(source, 0) + 1
        else:
            self._base[low] = max(prev, weight)
            self._hits[low] = self._hits.get(low, 1) + 1
            if self._case_rank(s) > self._case_rank(self._best_form[low]):
                self._best_form[low] = s

    def add_name(self, raw: str, weight: float, source: str, *, include_phrase: bool = True, strict_boilerplate: bool = True) -> None:
        if include_phrase:
            phrase = _stt_phrase_from_compound(raw)
            if phrase:
                self.add(phrase, weight * 0.96, source, strict_boilerplate=strict_boilerplate)
        for tok in split_identifier_tokens(raw, strict_boilerplate=strict_boilerplate):
            self.add(tok, weight, source, strict_boilerplate=strict_boilerplate)

    def finalize(self, cap: int = INTERNAL_WORD_CAP) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, int]]:
        def _eff_score(low: str) -> float:
            # Logarithmic frequency boost capped at +14 so repeated low-tier symbols never drown out repo/manifest terms.
            return self._base[low] + min(14.0, math.log1p(max(0, self._hits.get(low, 1) - 1)) * 4.5)

        ranked = sorted(
            self._base.keys(),
            key=lambda low: (
                -_eff_score(low),
                -self._case_rank(self._best_form[low])[0],
                " " in self._best_form[low],
                low,
            ),
        )
        words = tuple(self._best_form[low] for low in ranked[:max(0, int(cap))])
        canon = tuple(w for w in words if is_safe_canonical_term(w))
        return words, canon, dict(self._sources)


# ---------------------------------------------------------------- manifest parsers --

def _read_bounded_text(path: str, max_bytes: int = 65536) -> str:
    try:
        with open(path, "rb") as f:
            raw = f.read(max_bytes)
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def parse_package_json(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path)
    if not raw:
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    name = data.get("name")
    if isinstance(name, str) and name.strip():
        clean_name = name.strip().lstrip("@")
        for seg in clean_name.split("/"):
            bag.add_name(seg, 94.0, "manifest")
    for sec, w in (("dependencies", 86.0), ("peerDependencies", 82.0), ("devDependencies", 78.0), ("optionalDependencies", 76.0)):
        deps = data.get(sec)
        if not isinstance(deps, dict):
            continue
        for dep in list(deps.keys())[:80]:
            dep_str = str(dep).strip().lstrip("@")
            parts = dep_str.split("/")
            # Skip `@types/*` prefix while keeping the typed package name.
            for seg in parts:
                if seg.lower() in ("types", "babel", "eslint"):
                    continue
                bag.add_name(seg, w, "manifest")
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        for sc in list(scripts.keys())[:40]:
            s = str(sc).strip()
            if s.lower() not in _GENERIC_SCRIPTS_AND_TARGETS:
                bag.add_name(s, 64.0, "manifest", include_phrase=False)


def _extract_pep508_pkg(spec: str) -> str:
    m = _RE_PEP508_NAME.match(str(spec or ""))
    return m.group(1) if m else ""


def parse_pyproject_toml(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path)
    if not raw:
        return
    try:
        data = tomllib.loads(raw)
    except (tomllib.TOMLDecodeError, ValueError):
        return
    if not isinstance(data, dict):
        return
    proj = data.get("project")
    if isinstance(proj, dict):
        if isinstance(proj.get("name"), str):
            bag.add_name(proj["name"], 94.0, "manifest")
        for dep in (proj.get("dependencies") or [])[:80]:
            pkg = _extract_pep508_pkg(dep)
            if pkg:
                bag.add_name(pkg, 86.0, "manifest")
        opt = proj.get("optional-dependencies")
        if isinstance(opt, dict):
            for _grp, deps in list(opt.items())[:12]:
                if isinstance(deps, list):
                    for dep in deps[:40]:
                        pkg = _extract_pep508_pkg(dep)
                        if pkg:
                            bag.add_name(pkg, 78.0, "manifest")
        scripts = proj.get("scripts")
        if isinstance(scripts, dict):
            for sc in list(scripts.keys())[:24]:
                if str(sc).lower() not in _GENERIC_SCRIPTS_AND_TARGETS:
                    bag.add_name(sc, 76.0, "manifest")
    tool = data.get("tool")
    if isinstance(tool, dict):
        poetry = tool.get("poetry")
        if isinstance(poetry, dict):
            if isinstance(poetry.get("name"), str):
                bag.add_name(poetry["name"], 94.0, "manifest")
            for sec, w in (("dependencies", 86.0), ("dev-dependencies", 78.0)):
                deps = poetry.get(sec)
                if isinstance(deps, dict):
                    for dep in list(deps.keys())[:80]:
                        if str(dep).lower() != "python":
                            bag.add_name(dep, w, "manifest")
            groups = poetry.get("group")
            if isinstance(groups, dict):
                for grp in list(groups.values())[:8]:
                    if isinstance(grp, dict) and isinstance(grp.get("dependencies"), dict):
                        for dep in list(grp["dependencies"].keys())[:40]:
                            if str(dep).lower() != "python":
                                bag.add_name(dep, 78.0, "manifest")


def parse_cargo_toml(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path)
    if not raw:
        return
    try:
        data = tomllib.loads(raw)
    except (tomllib.TOMLDecodeError, ValueError):
        return
    if not isinstance(data, dict):
        return
    pkg = data.get("package")
    if isinstance(pkg, dict) and isinstance(pkg.get("name"), str):
        bag.add_name(pkg["name"], 94.0, "manifest")
    lib = data.get("lib")
    if isinstance(lib, dict) and isinstance(lib.get("name"), str):
        bag.add_name(lib["name"], 88.0, "manifest")
    for bin_item in (data.get("bin") or [])[:16]:
        if isinstance(bin_item, dict) and isinstance(bin_item.get("name"), str):
            bag.add_name(bin_item["name"], 86.0, "manifest")
    for sec, w in (("dependencies", 86.0), ("dev-dependencies", 78.0), ("build-dependencies", 76.0)):
        deps = data.get(sec)
        if isinstance(deps, dict):
            for dep in list(deps.keys())[:80]:
                bag.add_name(dep, w, "manifest")
    ws = data.get("workspace")
    if isinstance(ws, dict):
        wdeps = ws.get("dependencies")
        if isinstance(wdeps, dict):
            for dep in list(wdeps.keys())[:80]:
                bag.add_name(dep, 84.0, "manifest")
        for member in (ws.get("members") or [])[:24]:
            if isinstance(member, str) and "*" not in member:
                seg = member.strip("/").rsplit("/", 1)[-1]
                bag.add_name(seg, 80.0, "manifest")


def parse_go_mod(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path)
    if not raw:
        return
    lines = raw.splitlines()[:250]
    for line in lines:
        s = line.split("//", 1)[0].strip()
        if not s:
            continue
        m_mod = _RE_GO_MODULE.match(s)
        if m_mod:
            segs = [p for p in m_mod.group(1).split("/") if p and "." not in p and not _RE_VERSION_LIKE.match(p)]
            for seg in segs[-2:]:
                bag.add_name(seg, 94.0, "manifest")
            continue
        m_req = _RE_GO_REQ_LINE.match(s)
        if m_req:
            segs = [p for p in m_req.group(1).split("/") if p and "." not in p and not _RE_VERSION_LIKE.match(p)]
            if segs:
                bag.add_name(segs[-1], 84.0, "manifest")
                if len(segs) >= 2 and segs[-2].lower() not in ("x", "pkg", "go", "golang"):
                    bag.add_name(segs[-2], 74.0, "manifest", include_phrase=False)


def parse_makefile(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path, max_bytes=32768)
    if not raw:
        return
    count = 0
    for line in raw.splitlines()[:200]:
        m = _RE_MAKE_TARGET.match(line)
        if not m:
            continue
        target = m.group(1)
        if target.lower() in _GENERIC_SCRIPTS_AND_TARGETS:
            continue
        bag.add_name(target, 68.0, "manifest", include_phrase=False)
        count += 1
        if count >= 24:
            break


def parse_plugin_manifest_json(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path, max_bytes=32768)
    if not raw:
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    if isinstance(data.get("name"), str):
        bag.add_name(data["name"], 92.0, "manifest")
    if isinstance(data.get("id"), str):
        for seg in data["id"].split("."):
            bag.add_name(seg, 88.0, "manifest")


def parse_requirements_txt(path: str, bag: _TermBag) -> None:
    raw = _read_bounded_text(path, max_bytes=32768)
    if not raw:
        return
    count = 0
    for line in raw.splitlines()[:120]:
        s = line.split("#", 1)[0].strip()
        if not s or s.startswith(("-", "git+", "http://", "https://")):
            continue
        pkg = _extract_pep508_pkg(s)
        if pkg:
            bag.add_name(pkg, 82.0, "manifest")
            count += 1
            if count >= 60:
                break


# ---------------------------------------------------------------- repo scanner --

def _extract_branch_terms(branch: str, bag: _TermBag) -> None:
    if not branch:
        return
    parts = [p for p in re.split(r"[/\\._:\-\s]+", branch.strip()) if p]
    clean_parts: list[str] = []
    for p in parts:
        if p.lower() in _BRANCH_NOISE:
            continue
        for tok in split_identifier_tokens(p, strict_boilerplate=False):
            if tok.lower() not in _BRANCH_NOISE:
                bag.add(tok, 88.0, "branch", strict_boilerplate=False)
                if len(clean_parts) < 3:
                    clean_parts.append(tok)
    if 2 <= len(clean_parts) <= 3:
        phrase = " ".join(clean_parts)
        if len(phrase) <= 36 and _RE_SAFE_PHRASE.match(phrase):
            bag.add(phrase, 84.0, "branch", strict_boilerplate=False)


def _is_test_file(stem: str) -> bool:
    low = stem.lower()
    return (
        low.startswith("test_")
        or low.endswith("_test")
        or low.endswith(".test")
        or low.endswith(".spec")
        or low.endswith("_spec")
    )


def _discover_source_files(
    repo_root: str,
    *,
    deadline: float,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_discovered: int = DEFAULT_MAX_DISCOVERED_FILES,
) -> tuple[list[tuple[int, float, int, str, str]], list[str]]:
    """Bounded pure-Python scandir walk prioritizing production source files over test files."""
    files: list[tuple[int, float, int, str, str]] = []
    dir_names: list[str] = []
    stack: deque[tuple[str, int, bool]] = deque([(repo_root, 0, False)])

    while stack and len(files) < max_discovered and time.monotonic() < deadline:
        cur_dir, depth, in_test_dir = stack.popleft()
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if time.monotonic() >= deadline:
                        break
                    name = entry.name
                    if not name or name.startswith("."):
                        continue
                    low = name.lower()
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_dir:
                        if low in _SKIP_DIRS or low.endswith(".egg-info"):
                            continue
                        child_is_test = in_test_dir or (low in _TEST_DIR_NAMES)
                        if depth <= 1 and not child_is_test and low not in _GENERIC_FILENAMES:
                            dir_names.append(name)
                        if depth < max_depth:
                            stack.append((entry.path, depth + 1, child_is_test))
                        continue
                    stem, ext = os.path.splitext(name)
                    if ext.lower() not in _SOURCE_EXTS:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_size <= 0 or st.st_size > 1_048_576:
                        continue
                    is_test = 1 if (in_test_dir or _is_test_file(stem)) else 0
                    files.append((is_test, st.st_mtime, depth, entry.path, stem))
                    if len(files) >= max_discovered:
                        break
        except OSError:
            continue

    # Production files strictly ahead of test files; within each tier, most recently modified first.
    files.sort(key=lambda item: (item[0], -item[1], item[2], item[4]))
    return files, dir_names


def _scan_source_file(path: str, bag: _TermBag, *, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> None:
    text = _read_bounded_text(path, max_bytes=max_bytes)
    if not text:
        return
    for m in _RE_TYPE_DECL.finditer(text):
        sym = m.group(1)
        bag.add(sym, 74.0, "symbol")
        for sub in _RE_CAMEL_SPLIT.findall(sym):
            if len(sub) >= 4 and not is_noise_token(sub):
                bag.add(sub, 52.0, "symbol")
    for m in _RE_FUNC_DECL.finditer(text):
        fn = m.group(1)
        if fn.startswith("_"):
            continue
        if "_" in fn:
            for sub in fn.split("_"):
                if len(sub) >= 4 and not is_noise_token(sub):
                    bag.add(sub, 56.0, "symbol")
        else:
            bag.add(fn, 60.0, "symbol")
    # Also pick up repeated CamelCase identifiers (e.g. framework/domain classes used in file).
    camel_counts: dict[str, int] = {}
    for m in _RE_CAMEL_IDENT.finditer(text):
        sym = m.group(1)
        camel_counts[sym] = camel_counts.get(sym, 0) + 1
    for sym, cnt in camel_counts.items():
        if cnt >= 2:
            bag.add(sym, 58.0 + min(10.0, cnt * 1.5), "symbol")


def scan_repo(
    repo_root: str,
    *,
    max_words: int = INTERNAL_WORD_CAP,
    budget_ms: float = DEFAULT_BUDGET_MS,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> RepoVocabEntry:
    """Scan a git repo within strict file, byte, and time budgets (pure Python, no subprocesses)."""
    t0 = time.monotonic()
    deadline = t0 + max(5.0, float(budget_ms)) / 1000.0
    root = os.path.realpath(repo_root)
    branch, head_sig = read_git_head_info(root)
    bag = _TermBag()

    # 1. Repo name & git branch (skip branch-prefix noise in worktree folder names like `swarm-...`).
    repo_name = os.path.basename(root.rstrip(os.sep))
    if repo_name:
        for tok in split_identifier_tokens(repo_name, strict_boilerplate=False):
            if tok.lower() not in _BRANCH_NOISE:
                bag.add(tok, 100.0, "repo", strict_boilerplate=False)
        phrase = _stt_phrase_from_compound(repo_name)
        if phrase and not any(p.lower() in _BRANCH_NOISE for p in phrase.split()):
            bag.add(phrase, 96.0, "repo", strict_boilerplate=False)
    _extract_branch_terms(branch, bag)

    # 2. Top-level manifests (fast bounded parsers).
    manifest_parsers = (
        ("package.json", parse_package_json),
        ("pyproject.toml", parse_pyproject_toml),
        ("Cargo.toml", parse_cargo_toml),
        ("go.mod", parse_go_mod),
        ("Makefile", parse_makefile),
        ("GNUmakefile", parse_makefile),
        ("manifest.json", parse_plugin_manifest_json),
        ("requirements.txt", parse_requirements_txt),
    )
    for fname, parser in manifest_parsers:
        if time.monotonic() >= deadline:
            break
        fpath = os.path.join(root, fname)
        if os.path.isfile(fpath):
            parser(fpath, bag)

    # 3. Source filenames, top-level dirs, and bounded identifier scan.
    if time.monotonic() < deadline:
        files, dir_names = _discover_source_files(root, deadline=deadline)
        for dname in dir_names[:24]:
            bag.add_name(dname, 64.0, "file", include_phrase=False)
        prod_files = [f for f in files if f[0] == 0]
        scan_pool = prod_files if prod_files else files
        for idx, (_is_test, _mt, _depth, fpath, stem) in enumerate(scan_pool):
            if stem.lower() not in _GENERIC_FILENAMES:
                w = 70.0 if idx < 16 else 62.0
                bag.add_name(stem, w, "file", include_phrase=(idx < 12))
            if idx >= 80:
                break
        for _is_test, _mt, _depth, fpath, _stem in scan_pool[:max(0, int(max_files))]:
            if time.monotonic() >= deadline:
                break
            _scan_source_file(fpath, bag, max_bytes=max_file_bytes)

    cap = max(INTERNAL_WORD_CAP, int(max_words or INTERNAL_WORD_CAP))
    words, canon, sources = bag.finalize(cap=cap)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    now_wall = time.time()
    now_mono = time.monotonic()
    return RepoVocabEntry(
        repo_root=root,
        head_sig=head_sig,
        branch=branch,
        words=words,
        canonical_terms=canon,
        scanned_at=now_wall,
        monotonic_at=now_mono,
        scan_ms=elapsed_ms,
        sources=sources,
    )


# ---------------------------------------------------------------- public API --

def _start_bg_refresh(repo_root: str, *, cache_path: str, budget_ms: float) -> None:
    with _CACHE_LOCK:
        if repo_root in _REFRESHING:
            return
        _REFRESHING.add(repo_root)

    def _worker() -> None:
        try:
            entry = scan_repo(repo_root, budget_ms=budget_ms)
            with _CACHE_LOCK:
                _MEM_CACHE[repo_root] = entry
                _remember_repo_locked(repo_root)
            if cache_path:
                _save_disk_cache(cache_path)
        except Exception:
            pass
        finally:
            with _CACHE_LOCK:
                _REFRESHING.discard(repo_root)

    threading.Thread(target=_worker, name="fogg-repo-vocab-refresh", daemon=True).start()


def get_repo_vocab(
    repo_root: str,
    *,
    max_words: int = DEFAULT_MAX_WORDS,
    ttl_s: float = DEFAULT_TTL_S,
    cache_dir: str | None = None,
    allow_bg_refresh: bool = True,
    force: bool = False,
    budget_ms: float = DEFAULT_BUDGET_MS,
) -> dict[str, Any]:
    """Return cached or freshly scanned vocabulary for `repo_root`.

    Hot path takes <1 ms on warm cache; stale entries return immediately and
    refresh asynchronously in a daemon thread so dictation start never blocks.
    """
    root = os.path.realpath(repo_root)
    limit = max(0, int(max_words))
    ttl = max(1.0, float(ttl_s))
    cpath = _disk_cache_path(cache_dir)

    if not force:
        with _CACHE_LOCK:
            entry = _MEM_CACHE.get(root)
            if entry is None and cpath:
                _load_disk_cache_locked(cpath)
                entry = _MEM_CACHE.get(root)
            if entry is not None:
                _remember_repo_locked(root)
        if entry is not None:
            now_mono = time.monotonic()
            age_s = max(0.0, now_mono - entry.monotonic_at)
            _branch, cur_sig = read_git_head_info(root)
            if cur_sig == entry.head_sig and age_s <= ttl:
                return _format_result(entry, limit=limit, cache_state="hit")
            if allow_bg_refresh:
                _start_bg_refresh(root, cache_path=cpath, budget_ms=budget_ms)
                return _format_result(entry, limit=limit, cache_state="stale_refreshing")

    entry = scan_repo(root, max_words=max(INTERNAL_WORD_CAP, limit), budget_ms=budget_ms)
    with _CACHE_LOCK:
        _MEM_CACHE[root] = entry
        _remember_repo_locked(root)
    if cpath:
        _save_disk_cache(cpath)
    return _format_result(entry, limit=limit, cache_state="scanned")


def _format_result(entry: RepoVocabEntry, *, limit: int, cache_state: str, source: str = "explicit") -> dict[str, Any]:
    words = list(entry.words[:limit]) if limit > 0 else []
    words_low = {w.lower() for w in words}
    canon = [w for w in entry.canonical_terms if w.lower() in words_low]
    return {
        "repo_root": entry.repo_root,
        "repo_name": os.path.basename(entry.repo_root.rstrip(os.sep)),
        "branch": entry.branch,
        "head_sig": entry.head_sig,
        "words": words,
        "canonical_terms": canon,
        "cache_state": cache_state,
        "scan_ms": round(entry.scan_ms, 2),
        "scanned_at": entry.scanned_at,
        "sources": dict(entry.sources),
        "source": source,
    }


def active_repo_vocab(
    window: dict[str, Any] | None = None,
    *,
    max_words: int = DEFAULT_MAX_WORDS,
    ttl_s: float = DEFAULT_TTL_S,
    fallback_paths: Sequence[str] = (),
    cache_dir: str | None = None,
    proc_root: str = "/proc",
    allow_bg_refresh: bool = True,
    force: bool = False,
    budget_ms: float = DEFAULT_BUDGET_MS,
) -> dict[str, Any]:
    """Detect active repo from `window` and return its bounded hotword vocabulary."""
    det = detect_active_repo(
        window,
        proc_root=proc_root,
        fallback_paths=fallback_paths,
        cache_dir=cache_dir,
    )
    root = det.get("repo_root")
    if not root or max_words <= 0:
        return {
            "repo_root": None,
            "repo_name": "",
            "branch": "",
            "head_sig": "",
            "words": [],
            "canonical_terms": [],
            "cache_state": "none",
            "scan_ms": 0.0,
            "scanned_at": 0.0,
            "sources": {},
            "source": det.get("source", "none"),
        }
    info = get_repo_vocab(
        root,
        max_words=max_words,
        ttl_s=ttl_s,
        cache_dir=cache_dir,
        allow_bg_refresh=allow_bg_refresh,
        force=force,
        budget_ms=budget_ms,
    )
    info["source"] = det.get("source", "unknown")
    return info


def cached_last_repo_summary(*, max_words: int = DEFAULT_MAX_WORDS, cache_dir: str | None = None) -> dict[str, Any] | None:
    """Return the most recently synced repo from cache without scanning or running IPC.

    Ideal for UI status rows (e.g. `ui/settings.py`) where the Settings window itself
    currently holds focus.
    """
    cpath = _disk_cache_path(cache_dir)
    with _CACHE_LOCK:
        if cpath:
            _load_disk_cache_locked(cpath)
        entry = _MEM_CACHE.get(_LAST_REPO_ROOT) if _LAST_REPO_ROOT else None
        if entry is None and _MEM_CACHE:
            entry = max(_MEM_CACHE.values(), key=lambda e: e.scanned_at)
    if entry is None:
        return None
    return _format_result(entry, limit=max(0, int(max_words)), cache_state="cached", source="recent_cache")


def canonicalize_repo_terms(
    text: str,
    canonical_terms: Iterable[str],
    *,
    skip_lower: set[str] | frozenset[str] = frozenset(),
) -> str:
    """Apply safe, unambiguous mixed-case canonicalization for repo terms.

    Never modifies ordinary English words; only matches whole words against
    verified `is_safe_canonical_term()` identifiers not already covered by user rules.
    """
    if not text or not canonical_terms:
        return text
    terms = [
        t for t in canonical_terms
        if is_safe_canonical_term(t) and t.lower() not in skip_lower
    ]
    if not terms:
        return text
    out = text
    for term in sorted(terms, key=len, reverse=True):
        out = re.sub(r"(?<!\w)" + re.escape(term) + r"(?!\w)", lambda _m, dst=term: dst, out, flags=re.IGNORECASE)
    return out
