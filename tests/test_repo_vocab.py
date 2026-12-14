"""Comprehensive tests for Repo-Aware Auto-Hotwords ("Codebase Vocab Sync")."""

import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from fogg_core import repo_vocab
from tests._helpers import HERE, fogg


def _init_fake_git_repo(root: str, branch: str = "main", *, worktree: bool = False) -> str:
    """Create a minimal .git directory (or linked worktree .git file) without spawning git."""
    os.makedirs(root, exist_ok=True)
    if worktree:
        real_git = os.path.join(os.path.dirname(root), f".git-wt-{os.path.basename(root)}")
        os.makedirs(os.path.join(real_git, "refs", "heads"), exist_ok=True)
        with open(os.path.join(root, ".git"), "w", encoding="utf-8") as f:
            f.write(f"gitdir: {real_git}\n")
        git_dir = real_git
    else:
        git_dir = os.path.join(root, ".git")
        os.makedirs(os.path.join(git_dir, "refs", "heads"), exist_ok=True)
    with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
        f.write(f"ref: refs/heads/{branch}\n")
    ref_path = os.path.join(git_dir, "refs", "heads", *branch.split("/"))
    os.makedirs(os.path.dirname(ref_path), exist_ok=True)
    with open(ref_path, "w", encoding="utf-8") as f:
        f.write("0123456789abcdef0123456789abcdef01234567\n")
    return git_dir


def _write(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


class TestRepoVocabExtraction(unittest.TestCase):
    def setUp(self):
        repo_vocab.clear_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-repo-vocab-test-")

    def tearDown(self):
        repo_vocab.clear_cache()
        self.tmp.cleanup()

    def test_manifest_parsers_package_pyproject_cargo_gomod_makefile(self):
        repo = os.path.join(self.tmp.name, "nebula-engine")
        _init_fake_git_repo(repo, branch="feat/repo-vocab-sync")

        _write(os.path.join(repo, "package.json"), json.dumps({
            "name": "@acme/nebula-studio",
            "dependencies": {
                "tailwindcss": "^4.0.0",
                "@tanstack/react-query": "^5.0.0",
                "zustand": "^5.0.0",
            },
            "devDependencies": {
                "@types/node": "^22.0.0",
                "vitest": "^3.0.0",
            },
            "scripts": {
                "build": "vite build",
                "test": "vitest",
                "storybook": "storybook dev",
            },
        }))

        _write(os.path.join(repo, "pyproject.toml"), """
[project]
name = "quasar-runtime"
dependencies = [
    "fastapi>=0.115.0",
    "pydantic[email]>=2.9",
    "uvicorn>=0.32; python_version >= '3.11'",
]

[project.optional-dependencies]
ml = ["torch>=2.5", "sherpa-onnx>=1.10"]

[project.scripts]
quasarctl = "quasar.cli:main"
""")

        _write(os.path.join(repo, "Cargo.toml"), """
[package]
name = "hyperion-daemon"
version = "0.1.0"

[dependencies]
tokio = { version = "1", features = ["full"] }
serde = "1.0"
axum = "0.7"
""")

        _write(os.path.join(repo, "go.mod"), """
module github.com/easternvikings/valkyrie/v2

go 1.23

require (
    github.com/jackc/pgx/v5 v5.7.0
    go.uber.org/zap v1.27.0
)
""")

        _write(os.path.join(repo, "Makefile"), """
.PHONY: all clean test codegen
all:
\techo building
clean:
\trm -rf dist
codegen:
\tbuf generate
""")

        res = repo_vocab.get_repo_vocab(repo, max_words=96, allow_bg_refresh=False)
        words_low = {w.lower() for w in res["words"]}

        # Repo & branch tokens (feat stripped; repo/vocab/sync kept)
        for expected in ("nebula", "repo", "vocab", "sync"):
            self.assertIn(expected, words_low)
        self.assertNotIn("feat", words_low)

        # package.json
        for expected in ("tailwindcss", "tanstack", "zustand", "vitest", "storybook"):
            self.assertIn(expected, words_low)
        self.assertNotIn("types", words_low)

        # pyproject.toml
        for expected in ("quasar", "fastapi", "pydantic", "uvicorn", "sherpa", "onnx", "quasarctl"):
            self.assertIn(expected, words_low)

        # Cargo.toml
        for expected in ("hyperion", "tokio", "serde", "axum"):
            self.assertIn(expected, words_low)

        # go.mod
        for expected in ("valkyrie", "pgx", "zap"):
            self.assertIn(expected, words_low)
        self.assertNotIn("v2", words_low)
        self.assertNotIn("v5", words_low)
        self.assertNotIn("github", words_low)

        # Makefile non-generic target kept, generic targets excluded
        self.assertIn("codegen", words_low)
        self.assertNotIn("clean", words_low)

    def test_source_identifiers_worktree_and_noise_filtering(self):
        repo = os.path.join(self.tmp.name, "swarm-transducer-124717d5")
        _init_fake_git_repo(repo, branch="feat/kroko-streaming-aad8a57d", worktree=True)

        _write(os.path.join(repo, "src", "transducer_pipeline.py"), """
class LiveSubtitles:
    pass

class TransducerStreamClient:
    def finalize_utterance(self):
        return FastAPI()

def calibrate_beam_search(deadbeef1234, x, aaaa):
    val = OnlinePunctuation()
    val2 = OnlinePunctuation()
    return val, val2
""")
        # Test files with heavy boilerplate should be deprioritized & stdlib noise filtered.
        _write(os.path.join(repo, "tests", "test_pipeline.py"), """
class TestPipeline(TestCase):
    def setUp(self):
        self.mock = MagicMock()
        self.buf = StringIO()
    def tearDown(self):
        raise ValueError("deadbeef99")
""")

        self.assertEqual(repo_vocab.find_git_root(os.path.join(repo, "src", "transducer_pipeline.py")), os.path.realpath(repo))
        res = repo_vocab.get_repo_vocab(repo, max_words=64, allow_bg_refresh=False)
        words = res["words"]
        words_low = {w.lower() for w in words}

        # Real domain identifiers and branch terms extracted with rich casing
        self.assertIn("LiveSubtitles", words)
        self.assertIn("TransducerStreamClient", words)
        self.assertIn("OnlinePunctuation", words)
        self.assertIn("kroko", words_low)
        self.assertIn("streaming", words_low)
        self.assertIn("calibrate", words_low)

        # Noise, hex hashes, single chars, repeated letters, branch prefixes, test boilerplate filtered out
        for noise in ("124717d5", "aad8a57d", "deadbeef1234", "deadbeef99", "aaaa", "x", "swarm", "feat", "setup", "teardown", "magicmock", "stringio", "valueerror", "testcase"):
            self.assertNotIn(noise, words_low)

        # Safe canonical terms include unambiguous mixed-case identifiers ONLY
        self.assertIn("LiveSubtitles", res["canonical_terms"])
        self.assertIn("TransducerStreamClient", res["canonical_terms"])
        self.assertIn("OnlinePunctuation", res["canonical_terms"])
        for plain in ("Main", "Audio", "Cache", "Status", "Return", "Check"):
            self.assertNotIn(plain, res["canonical_terms"])

    def test_safe_canonicalization_never_corrupts_ordinary_english(self):
        canon = ["FastAPI", "LiveSubtitles", "PyTorch", "Main", "Audio", "Cache", "ADD", "Log"]
        text = "run fastapi with pytorch in livesubtitles and check the main audio cache log to add items"
        out = repo_vocab.canonicalize_repo_terms(text, canon)
        self.assertEqual(
            out,
            "run FastAPI with PyTorch in LiveSubtitles and check the main audio cache log to add items",
        )
        # User-covered terms are skipped so user explicit casing always wins.
        out_skip = repo_vocab.canonicalize_repo_terms("check fastapi", ["FastAPI"], skip_lower={"fastapi"})
        self.assertEqual(out_skip, "check fastapi")

    def test_caching_ttl_head_invalidation_disk_persistence_and_bg_refresh(self):
        repo = os.path.join(self.tmp.name, "cache-proj")
        git_dir = _init_fake_git_repo(repo, branch="feat/alpha-sync")
        _write(os.path.join(repo, "pyproject.toml"), '[project]\nname = "alpha-service"\ndependencies = ["polars"]\n')
        cache_dir = os.path.join(self.tmp.name, "run-cache")

        # 1. Cold scan
        r1 = repo_vocab.get_repo_vocab(repo, cache_dir=cache_dir, ttl_s=60.0)
        self.assertEqual(r1["cache_state"], "scanned")
        self.assertIn("polars", {w.lower() for w in r1["words"]})

        # 2. Warm in-memory cache hit (<1ms)
        t0 = time.monotonic()
        r2 = repo_vocab.get_repo_vocab(repo, cache_dir=cache_dir, ttl_s=60.0)
        hit_ms = (time.monotonic() - t0) * 1000.0
        self.assertEqual(r2["cache_state"], "hit")
        self.assertLess(hit_ms, 5.0)  # generous CI ceiling; typically <0.3ms

        # 3. Cross-process tmpfs disk cache hit after clearing memory cache
        repo_vocab.clear_cache()
        r3 = repo_vocab.get_repo_vocab(repo, cache_dir=cache_dir, ttl_s=60.0)
        self.assertEqual(r3["cache_state"], "hit")
        self.assertIn("polars", {w.lower() for w in r3["words"]})

        # 4. Branch change invalidates head_sig -> non-blocking stale return + background refresh!
        with open(os.path.join(git_dir, "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/feat/duckdb-parquet\n")
        _write(os.path.join(git_dir, "refs", "heads", "feat", "duckdb-parquet"), "abcdef0123456789\n")

        r4 = repo_vocab.get_repo_vocab(repo, cache_dir=cache_dir, ttl_s=60.0, allow_bg_refresh=True)
        self.assertEqual(r4["cache_state"], "stale_refreshing")

        # Wait briefly for daemon background refresh thread to complete.
        deadline = time.monotonic() + 2.0
        refreshed = r4
        while time.monotonic() < deadline:
            cand = repo_vocab.get_repo_vocab(repo, cache_dir=cache_dir, ttl_s=60.0, allow_bg_refresh=False)
            if cand["branch"] == "feat/duckdb-parquet":
                refreshed = cand
                break
            time.sleep(0.02)
        self.assertEqual(refreshed["branch"], "feat/duckdb-parquet")
        self.assertIn("duckdb", {w.lower() for w in refreshed["words"]})

        # 5. TTL expiration invalidation
        with repo_vocab._CACHE_LOCK:
            cur = repo_vocab._MEM_CACHE[os.path.realpath(repo)]
            repo_vocab._MEM_CACHE[os.path.realpath(repo)] = repo_vocab.RepoVocabEntry(
                repo_root=cur.repo_root,
                head_sig=cur.head_sig,
                branch=cur.branch,
                words=cur.words,
                canonical_terms=cur.canonical_terms,
                scanned_at=cur.scanned_at - 120.0,
                monotonic_at=cur.monotonic_at - 120.0,
                scan_ms=cur.scan_ms,
                sources=cur.sources,
            )
        r5 = repo_vocab.get_repo_vocab(repo, cache_dir=cache_dir, ttl_s=10.0, allow_bg_refresh=False)
        self.assertEqual(r5["cache_state"], "scanned")

    def test_performance_budget_cold_scan_and_warm_cache_hit(self):
        repo = os.path.join(self.tmp.name, "perf-fixture")
        _init_fake_git_repo(repo, branch="feat/perf-check")
        _write(os.path.join(repo, "pyproject.toml"), '[project]\nname = "perf-fixture"\ndependencies = ["fastapi", "pydantic", "uvicorn", "httpx"]\n')
        for idx in range(25):
            _write(
                os.path.join(repo, "pkg", f"module_{idx}.py"),
                f"class ServiceEngine{idx}:\n    def compute_metric_{idx}(self):\n        return FastAPI()\n" * 10,
            )

        t0 = time.monotonic()
        res = repo_vocab.get_repo_vocab(repo, max_words=64, budget_ms=45.0, allow_bg_refresh=False)
        cold_ms = (time.monotonic() - t0) * 1000.0
        self.assertLess(cold_ms, 50.0, f"Cold scan exceeded 50ms budget: {cold_ms:.2f}ms")
        self.assertLessEqual(len(res["words"]), 64)

        # Measure average warm cache hit over 20 lookups -> must be <1ms
        t1 = time.monotonic()
        for _ in range(20):
            hit = repo_vocab.get_repo_vocab(repo, max_words=64)
            self.assertEqual(hit["cache_state"], "hit")
        avg_hit_ms = ((time.monotonic() - t1) * 1000.0) / 20.0
        self.assertLess(avg_hit_ms, 1.0, f"Warm cache hit exceeded 1ms budget: {avg_hit_ms:.3f}ms")


class TestRepoWindowDetection(unittest.TestCase):
    def setUp(self):
        repo_vocab.clear_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-repo-win-test-")
        self.proc = os.path.join(self.tmp.name, "proc")
        os.makedirs(self.proc, exist_ok=True)
        self.repo = os.path.join(self.tmp.name, "work", "apollo-cli")
        _init_fake_git_repo(self.repo, branch="feat/wayland-ipc")
        _write(os.path.join(self.repo, "Cargo.toml"), '[package]\nname = "apollo-cli"\n[dependencies]\nclap = "4"\n')

    def tearDown(self):
        repo_vocab.clear_cache()
        self.tmp.cleanup()

    def _mk_proc(self, pid: int, *, cwd: str, children: list[int] | None = None, ppid: int | None = None, use_task_children: bool = True):
        pdir = os.path.join(self.proc, str(pid))
        os.makedirs(pdir, exist_ok=True)
        os.symlink(cwd, os.path.join(pdir, "cwd"))
        if use_task_children and children is not None:
            tdir = os.path.join(pdir, "task", str(pid))
            os.makedirs(tdir, exist_ok=True)
            _write(os.path.join(tdir, "children"), " ".join(str(c) for c in children))
        if ppid is not None:
            _write(os.path.join(pdir, "stat"), f"{pid} (zsh) S {ppid} 1 1 0 0 0\n")

    def test_proc_descendant_cwd_detection_via_task_children(self):
        non_repo = os.path.join(self.tmp.name, "home")
        os.makedirs(non_repo, exist_ok=True)
        # foot (1000, cwd=home) -> zsh (1001, cwd=home) -> claude (1002, cwd=apollo-cli/src)
        subdir = os.path.join(self.repo, "src")
        os.makedirs(subdir, exist_ok=True)
        self._mk_proc(1000, cwd=non_repo, children=[1001])
        self._mk_proc(1001, cwd=non_repo, children=[1002])
        self._mk_proc(1002, cwd=subdir, children=[])

        det = repo_vocab.detect_active_repo(
            {"class": "foot", "title": "zsh", "pid": 1000},
            proc_root=self.proc,
        )
        self.assertEqual(det["repo_root"], os.path.realpath(self.repo))
        self.assertEqual(det["source"], "proc_cwd")

    def test_proc_descendant_cwd_detection_via_stat_ppid_fallback(self):
        non_repo = os.path.join(self.tmp.name, "home")
        os.makedirs(non_repo, exist_ok=True)
        self._mk_proc(2000, cwd=non_repo, ppid=1, use_task_children=False)
        self._mk_proc(2001, cwd=self.repo, ppid=2000, use_task_children=False)

        det = repo_vocab.detect_active_repo(
            {"class": "kitty", "title": "nvim", "pid": 2000},
            proc_root=self.proc,
        )
        self.assertEqual(det["repo_root"], os.path.realpath(self.repo))
        self.assertEqual(det["source"], "proc_cwd")

    def test_window_title_path_and_recent_repo_and_fallback_paths(self):
        # 1. Explicit path in terminal title
        det_title = repo_vocab.detect_active_repo(
            {"class": "ghostty", "title": f"nvim {self.repo}/Cargo.toml", "pid": 0},
            proc_root=self.proc,
        )
        self.assertEqual(det_title["repo_root"], os.path.realpath(self.repo))
        self.assertEqual(det_title["source"], "window_title")

        # 2. Warm recent repo cache, then match coding IDE title segment `main.rs — apollo-cli — Cursor`
        repo_vocab.get_repo_vocab(self.repo, allow_bg_refresh=False)
        det_recent = repo_vocab.detect_active_repo(
            {"class": "cursor", "title": "main.rs — apollo-cli — Cursor", "pid": 0},
            proc_root=self.proc,
        )
        self.assertEqual(det_recent["repo_root"], os.path.realpath(self.repo))
        self.assertEqual(det_recent["source"], "recent_title")

        # 3. Configured fallback_paths used for terminal without PID/title match
        det_fb = repo_vocab.detect_active_repo(
            {"class": "foot", "title": "ssh prod", "pid": 0},
            proc_root=self.proc,
            fallback_paths=[self.repo],
        )
        self.assertEqual(det_fb["repo_root"], os.path.realpath(self.repo))
        self.assertEqual(det_fb["source"], "fallback_path")

    def test_non_repo_windows_graceful_fallback_no_subprocesses(self):
        non_repo = os.path.join(self.tmp.name, "home")
        os.makedirs(non_repo, exist_ok=True)
        self._mk_proc(3000, cwd=non_repo, children=[])
        # Seed recent repo cache to ensure browsers/Slack do NOT falsely match it.
        repo_vocab.get_repo_vocab(self.repo, allow_bg_refresh=False)

        with mock.patch("subprocess.run", side_effect=AssertionError("must not spawn subprocesses")):
            for win in (
                {"class": "firefox", "title": "apollo-cli - GitHub - Mozilla Firefox", "pid": 3000},
                {"class": "Slack", "title": "#engineering - Slack", "pid": 3000},
                {"class": "discord", "title": "Discord", "pid": 0},
                {},
            ):
                det = repo_vocab.detect_active_repo(win, proc_root=self.proc, fallback_paths=[self.repo])
                if win:
                    self.assertIsNone(det["repo_root"], f"Unexpected repo match for {win}: {det}")
                    self.assertEqual(det["source"], "none")

        # Empty window with no fallback paths cleanly returns None
        det_empty = repo_vocab.detect_active_repo({}, proc_root=self.proc)
        self.assertIsNone(det_empty["repo_root"])
        self.assertEqual(det_empty["source"], "none")


class TestFoggRepoVocabIntegration(unittest.TestCase):
    def setUp(self):
        repo_vocab.clear_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-repo-int-test-")
        self.repo = os.path.join(self.tmp.name, "zephyr-synth")
        _init_fake_git_repo(self.repo, branch="feat/kokoro-pitch")
        _write(os.path.join(self.repo, "pyproject.toml"), """
[project]
name = "zephyr-synth"
dependencies = ["pydantic>=2.0", "uvicorn>=0.30", "websockets>=13.0"]
""")
        _write(os.path.join(self.repo, "synth.py"), """
class ZephyrSynthesizer:
    def render_phonemes(self):
        return FastAPI()
""")
        self.win = {"class": "foot", "title": f"nvim {self.repo}/synth.py", "address": "0x1", "pid": 0, "xwayland": False, "tags": []}

    def tearDown(self):
        repo_vocab.clear_cache()
        self.tmp.cleanup()

    def test_priority_ordering_budget_cap_and_whisper_hint(self):
        cfg = {
            "vocabulary": {
                "enabled": True,
                "include_apps": True,
                "include_repo": True,
                "repo_max_words": 4,
                "words": ["Omarchy", "Hyprland"],
                "replacements": {"pipe wire": "PipeWire"},
            }
        }
        fake_apps = [
            {"id": "obsidian.desktop", "name": "Obsidian", "generic": "Notes", "extra": ""},
            {"id": "ghostty.desktop", "name": "Ghostty", "generic": "Terminal", "extra": ""},
        ]
        with mock.patch.object(fogg, "focused_window", return_value=self.win), \
             mock.patch.object(fogg, "desktop_apps", return_value=fake_apps):
            hw = fogg.build_stt_hotwords(cfg)
            hint = fogg.build_stt_hint(cfg, "Fogg.", max_chars=260)

        # Priority order: user words/replacements first, then repo words (capped at 4), then apps
        self.assertEqual(hw[:3], ["Omarchy", "Hyprland", "PipeWire"])
        repo_slice = hw[3:-2]
        self.assertEqual(len(repo_slice), 4)
        self.assertEqual(hw[-2:], ["Obsidian", "Ghostty"])
        self.assertIn("zephyr", [w.lower() for w in repo_slice])

        # Whisper hint obeys exact same priority order & max_chars bound
        self.assertLessEqual(len(hint), 260)
        self.assertLess(hint.index("Omarchy"), hint.index("Obsidian"))
        self.assertIn("zephyr", hint.lower())

        # Disabling include_repo removes repo words cleanly
        cfg_no_repo = {**cfg, "vocabulary": {**cfg["vocabulary"], "include_repo": False}}
        with mock.patch.object(fogg, "focused_window", return_value=self.win), \
             mock.patch.object(fogg, "desktop_apps", return_value=fake_apps):
            hw_off = fogg.build_stt_hotwords(cfg_no_repo)
        self.assertEqual(hw_off, ["Omarchy", "Hyprland", "PipeWire", "Obsidian", "Ghostty"])

    def test_apply_vocabulary_with_active_repo_canonicalization(self):
        cfg = {
            "vocabulary": {
                "enabled": True,
                "include_apps": False,
                "include_repo": True,
                "repo_max_words": 64,
                "words": ["Omarchy"],
                "replacements": {"omarchi": "Omarchy"},
            }
        }
        with mock.patch.object(fogg, "focused_window", return_value=self.win):
            out = fogg.apply_vocabulary(cfg, "open zephyrsynthesizer on omarchi and check the main audio")
        self.assertEqual(out, "open ZephyrSynthesizer on Omarchy and check the main audio")

    def test_focused_window_preserves_pid_from_hyprland(self):
        with mock.patch.object(fogg, "_hypr_json", return_value={
            "class": "foot", "title": "~", "address": "0x55", "pid": 4242, "xwayland": False, "tags": ["terminal*"],
        }):
            win = fogg.focused_window()
        self.assertEqual(win["pid"], 4242)
        self.assertEqual(win["class"], "foot")

    def test_live_subtitles_streaming_passes_repo_hotwords_and_canonicalizes(self):
        cfg = {
            "vocabulary": {
                "enabled": True,
                "include_apps": False,
                "include_repo": True,
                "repo_max_words": 32,
                "words": ["Fogg", "Omarchy"],
                "replacements": {},
            },
            "subtitles": {
                "enabled": True,
                "backend": "transducer",
                "hint": "Fogg.",
                "min_audio_ms": 160,
                "interval_ms": 75,
                "max_chars": 280,
                "timeout_s": 4.0,
                "transducer_chunk_ms": 80,
            },
        }
        captured = {"hotwords": None}

        class _FakeStreamClient:
            def __init__(self, url, timeout=4.0):
                self.hotwords_active = False

            def start(self, *, sample_rate=16000, hotwords=None, timeout=None):
                captured["hotwords"] = list(hotwords or [])
                self.hotwords_active = True
                return True

            def send_chunk(self, pcm):
                return "update zephyrsynthesizer"

            def finish(self, trailing=b"", timeout=None):
                return "update zephyrsynthesizer on omarchy"

            def cancel(self):
                pass

            def close(self):
                pass

        session = "repo-vocab-sess"
        fogg.write("recording", session)
        try:
            live = fogg.LiveSubtitles(
                cfg, session, emit_partials=False, streaming=True,
                endpoint="http://127.0.0.1:8179/inference", window=self.win,
            )
            live._endpoint = "http://127.0.0.1:8179/inference"
            live._streaming_mode = True
            live._stream_pending.extend(b"\x01\x02" * 2000)
            live._chunk_ready.set()

            with mock.patch.object(fogg, "TransducerStreamClient", _FakeStreamClient):
                # Run streaming loop in thread, then stop and finalize
                th = threading.Thread(target=live._infer_loop_streaming, daemon=True)
                th.start()
                deadline = time.monotonic() + 2.0
                while captured["hotwords"] is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                # Let at least one chunk pass through
                time.sleep(0.04)
                live._stop.set()
                live._chunk_ready.set()
                th.join(timeout=2.0)
                final = live.finalize()

            self.assertIsNotNone(captured["hotwords"])
            self.assertEqual(captured["hotwords"][:2], ["Fogg", "Omarchy"])
            hw_low = {w.lower() for w in captured["hotwords"]}
            self.assertIn("zephyr", hw_low)
            self.assertIn("pydantic", hw_low)
            self.assertIn("zephyrsynthesizer", hw_low)
            self.assertEqual(final, "update ZephyrSynthesizer on Omarchy")

            # Also verify Whisper hint path from LiveSubtitles includes repo terms
            whisper_hint = live._effective_hint()
            self.assertIn("Omarchy", whisper_hint)
            self.assertIn("zephyr", whisper_hint.lower())
        finally:
            fogg.remove("recording")

    def test_cli_vocab_repo_commands_and_setting_rules(self):
        # Verify SETTING_RULES bounds & normalization
        self.assertTrue(fogg.normalize_setting("vocabulary", "include_repo", "true"))
        self.assertFalse(fogg.normalize_setting("vocabulary", "include_repo", "off"))
        self.assertEqual(fogg.normalize_setting("vocabulary", "repo_max_words", 64), 64)
        self.assertEqual(fogg.normalize_setting("vocabulary", "repo_max_words", 999), 128)
        self.assertEqual(fogg.normalize_setting("vocabulary", "repo_ttl_s", 1), 5)
        self.assertEqual(fogg.normalize_setting("vocabulary", "repo_paths", ["~/a", "~/b"]), ["~/a", "~/b"])

        cfg_path = os.path.join(self.tmp.name, "config.toml")
        _write(cfg_path, '# header comment\n[vocabulary]\nenabled = true\ninclude_repo = true\nrepo_max_words = 32\nwords = ["Omarchy"]\n')

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            # 1. `fogg vocab repo scan <PATH>`
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_vocab(fogg.load_config(), ["repo", "scan", self.repo])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn(os.path.realpath(self.repo), out)
            self.assertIn("feat/kokoro-pitch", out)
            self.assertIn("ZephyrSynthesizer", out)

            # 2. `fogg vocab repo status` with focused repo window
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf), mock.patch.object(fogg, "focused_window", return_value=self.win):
                rc = fogg.cmd_vocab(fogg.load_config(), ["repo", "status"])
            self.assertEqual(rc, 0)
            self.assertIn("Repo-aware auto-hotwords: on", buf.getvalue())
            self.assertIn("Boosted words", buf.getvalue())

            # 3. `fogg vocab repo` (default status) on non-repo window shows graceful none + last synced
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf), \
                 mock.patch.object(fogg, "focused_window", return_value={"class": "firefox", "title": "Docs", "pid": 0}):
                rc = fogg.cmd_vocab(fogg.load_config(), ["repo"])
            self.assertEqual(rc, 0)
            self.assertIn("focused window is not in a git repo", buf.getvalue())
            self.assertIn("Last synced repo:", buf.getvalue())

            # 4. `fogg vocab repo off` & `on` persist cleanly while preserving comments
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["repo", "off"]), 0)
            self.assertFalse(fogg.load_config()["vocabulary"]["include_repo"])
            with mock.patch("sys.stdout", buf):
                self.assertEqual(fogg.cmd_vocab(fogg.load_config(), ["repo", "on"]), 0)
            self.assertTrue(fogg.load_config()["vocabulary"]["include_repo"])
            with open(cfg_path, encoding="utf-8") as f:
                self.assertIn("# header comment", f.read())

            # 5. `fogg vocab repo scan <non-repo>` returns exit code 1 with clear message
            non_repo = os.path.join(self.tmp.name, "plain-dir")
            os.makedirs(non_repo, exist_ok=True)
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc = fogg.cmd_vocab(fogg.load_config(), ["repo", "scan", non_repo])
            self.assertEqual(rc, 1)
            self.assertIn("No git repository found", err.getvalue())

            # 6. `fogg vocab list` includes repo status line
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf), mock.patch.object(fogg, "focused_window", return_value=self.win):
                rc = fogg.cmd_vocab(fogg.load_config(), ["list"])
            self.assertEqual(rc, 0)
            self.assertIn("include_repo=on", buf.getvalue())
            self.assertIn("Active repo", buf.getvalue())

    def test_stt_server_extract_hotwords_supports_large_combined_budget(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("stt_server_mod", os.path.join(HERE, "voice", "stt_server.py"))
        srv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(srv)
        prompt = "Fogg. Vocabulary: " + ", ".join(f"Term{i}" for i in range(80)) + "."
        extracted = srv._extract_hotwords_from_prompt(prompt)
        self.assertEqual(len(extracted), 80)


if __name__ == "__main__":
    unittest.main()
