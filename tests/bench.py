#!/usr/bin/env python3
"""Benchmark Fogg: live LLM routing arena + zero-network offline latency suites.

Live LLM phrase timing (requires configured provider / Claude CLI):
    tests/bench.py "turn the volume down"
    tests/bench.py "turn the volume down" reasoning_effort=low max_tokens=200
    tests/bench.py --models opus,sonnet,haiku "turn the volume down"

Zero-network offline suites (sandboxed temp RUN/CONFIG/STATE; never touches ~/.config/fogg):
    tests/bench.py --cold-start
    tests/bench.py --fast-path
    tests/bench.py --cache
    tests/bench.py --prompt
    tests/bench.py --e2e-mock
    tests/bench.py --all-offline

Nothing is carried out on your desktop. With Claude as the model, each live run
starts a fresh Claude and gives it the head start it has while you speak, so
the time shown is what you wait after releasing the key (plus TTFT first-token
delta). With a local server, each NAME=VALUE is added to the request for that
run, on top of [model.openai] extra.
"""

import argparse
import copy
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _percentile(samples, p):
    if not samples:
        return 0.0
    s = sorted(float(x) for x in samples)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (float(p) / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _fmt_ms(val):
    if val is None:
        return "-"
    if val < 10.0:
        return f"{val:.2f}ms"
    return f"{val:.1f}ms"


def _make_offline_sandbox():
    """Create an isolated temp sandbox + stub PATH so offline benches never touch live desktop/config."""
    tmp = tempfile.TemporaryDirectory(prefix="fogg-bench-sandbox-")
    root = tmp.name
    run_dir = os.path.join(root, "runtime", "fogg")
    cfg_dir = os.path.join(root, "config")
    state_dir = os.path.join(root, "state")
    data_dir = os.path.join(root, "data")
    bin_dir = os.path.join(root, "bin")
    agents_dir = os.path.join(root, "omarchy-agents-usage")
    for d in (run_dir, cfg_dir, state_dir, data_dir, bin_dir, agents_dir):
        os.makedirs(d, exist_ok=True)
    for stub in ("qs", "omarchy", "omarchy-shell", "pw-play", "paplay", "parec", "pactl", "busctl"):
        sp = os.path.join(bin_dir, stub)
        with open(sp, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(sp, 0o755)
    cfg_path = os.path.join(cfg_dir, "config.toml")
    shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)
    env = dict(os.environ)
    for k in ("FOGG_ENV", "FOGG_DEV_PROFILE"):
        env.pop(k, None)
    env.update({
        "PATH": bin_dir + os.pathsep + env.get("PATH", ""),
        "FOGG_RUNTIME_DIR": run_dir,
        "FOGG_CONFIG_DIR": cfg_dir,
        "FOGG_STATE_DIR": state_dir,
        "FOGG_DATA_DIR": data_dir,
        "FOGG_CONFIG": cfg_path,
        "FOGG_APPROVAL_UI": "0",
        "FOGG_NO_WAYLAND_VK": "1",
        "FOGG_NO_HYPR_SOCKET": "1",
        "FOGG_OMARCHY_AGENTS_DIR": agents_dir,
    })
    return tmp, {
        "root": root,
        "run_dir": run_dir,
        "cfg_dir": cfg_dir,
        "state_dir": state_dir,
        "data_dir": data_dir,
        "bin_dir": bin_dir,
        "cfg_path": cfg_path,
        "env": env,
    }


def _load_fogg(sandbox=None):
    """Load the `fogg` module, optionally bound to an isolated offline sandbox."""
    saved_env = {}
    if sandbox is not None:
        for k, v in sandbox["env"].items():
            saved_env[k] = os.environ.get(k)
            os.environ[k] = v
    try:
        mod_name = "fogg_bench_offline" if sandbox is not None else "fogg"
        loader = importlib.machinery.SourceFileLoader(mod_name, os.path.join(HERE, "fogg"))
        spec = importlib.util.spec_from_loader(mod_name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        if sandbox is not None:
            mod.RUN = sandbox["run_dir"]
            mod.CONFIG_DIR = sandbox["cfg_dir"]
            mod.STATE_DIR = sandbox["state_dir"]
            mod.DATA_DIR = sandbox["data_dir"]
            mod.SOCK = os.path.join(sandbox["run_dir"], "overlay.sock")
            mod.LOG = os.path.join(sandbox["state_dir"], "log.jsonl")
        return mod
    finally:
        if sandbox is not None:
            for k, old in saved_env.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old


# ------------------------------------------------------------ offline suites --

def run_cold_start(runs=10):
    """Benchmark cold subprocess latency for `fogg up` (idle), `fogg down` (hot dry),
    and `fogg _worker` (hot vs full) in an isolated temp sandbox."""
    n_runs = max(1, int(runs))
    tmp, sb = _make_offline_sandbox()
    fogg_bin = os.path.join(HERE, "fogg")
    env = sb["env"]
    errors = []

    def _time_cmd(argv, count):
        # 1 warmup so bytecode cache matches steady-state interactive keypresses.
        w = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
        if w.returncode != 0:
            errors.append(f"warmup failed ({w.returncode}): {(w.stderr or w.stdout).strip()[:160]}")
            return []
        samples = []
        for _ in range(count):
            t0 = time.perf_counter()
            r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if r.returncode != 0:
                errors.append(f"exit {r.returncode}: {(r.stderr or r.stdout).strip()[:160]}")
                return samples
            samples.append(dt_ms)
        return samples

    # Run the exact hot-keypress load path (`_FOGG_HOT_PARTS` only) vs full 12-module load.
    worker_hot_code = (
        "import importlib.util, marshal, os, struct, sys; "
        f"src_path = {fogg_bin!r}; "
        "code = open(src_path, encoding='utf-8').read(); "
        "ns = {'__name__': '__main__', '__file__': src_path}; "
        "sys.argv = [src_path, '_worker', '1']; "
        "mod_code = compile(code.split('if __name__ == \"__main__\":', 1)[0], src_path, 'exec'); "
        "exec(mod_code, ns); "
        "assert ns['_fogg_is_hot_keypress'](['_worker', '1']), '_worker must be hot'; "
        "assert len(ns['_FOGG_LOADED_PARTS']) == len(ns['_FOGG_HOT_PARTS']), ns['_FOGG_LOADED_PARTS']; "
        "ns['load_config'](include_routes=False)"
    )
    down_hot_code = (
        "import os, sys; "
        f"src_path = {fogg_bin!r}; "
        "code = open(src_path, encoding='utf-8').read(); "
        "ns = {'__name__': '__main__', '__file__': src_path}; "
        "sys.argv = [src_path, 'down']; "
        "mod_code = compile(code.split('if __name__ == \"__main__\":', 1)[0], src_path, 'exec'); "
        "exec(mod_code, ns); "
        "assert len(ns['_FOGG_LOADED_PARTS']) == len(ns['_FOGG_HOT_PARTS']); "
        "ns['start_recording'] = lambda sess: ns['write']('recording', sess); "
        "ns['after_start'] = lambda *a, **kw: None; "
        "ns['overlay_send'] = lambda *a, **kw: True; "
        "ns['overlay_start'] = lambda *a, **kw: True; "
        "ns['audio_hold'] = lambda *a, **kw: False; "
        "cfg = ns['load_config'](include_routes=False); "
        "rc = ns['cmd_down'](cfg); "
        "ns['remove']('recording'); ns['remove']('mode'); "
        "assert rc == 0, rc"
    )
    worker_full_code = (
        "import os, sys; "
        f"src_path = {fogg_bin!r}; "
        "code = open(src_path, encoding='utf-8').read(); "
        "ns = {'__name__': '__main__', '__file__': src_path}; "
        "sys.argv = [src_path, 'status']; "
        "mod_code = compile(code.split('if __name__ == \"__main__\":', 1)[0], src_path, 'exec'); "
        "exec(mod_code, ns); "
        "assert len(ns['_FOGG_LOADED_PARTS']) == len(ns['_FOGG_PARTS']); "
        "ns['load_config'](include_routes=True)"
    )

    try:
        up_ms = _time_cmd([sys.executable, fogg_bin, "up"], n_runs)
        down_ms = _time_cmd([sys.executable, "-c", down_hot_code], n_runs)
        hot_ms = _time_cmd([sys.executable, "-c", worker_hot_code], n_runs)
        full_ms = _time_cmd([sys.executable, "-c", worker_full_code], n_runs)
    finally:
        tmp.cleanup()

    ok = (not errors) and bool(up_ms and down_ms and hot_ms and full_ms)
    print("\n[cold-start]")
    for label, vals in (
        ("fogg up (idle)", up_ms),
        ("fogg down (hot dry)", down_ms),
        ("fogg _worker (hot 4 parts)", hot_ms),
        ("fogg _worker (full 12 parts)", full_ms),
    ):
        print(
            f"  {label:30} n={len(vals):2d}  "
            f"p50={_fmt_ms(_percentile(vals, 50)):>8}  "
            f"p95={_fmt_ms(_percentile(vals, 95)):>8}  "
            f"min={_fmt_ms(min(vals) if vals else 0.0):>8}"
        )
    if hot_ms and full_ms:
        saved = _percentile(full_ms, 50) - _percentile(hot_ms, 50)
        print(f"  hot-load delta:                {_fmt_ms(saved)} faster p50 vs full load")
    if errors:
        for err in errors:
            print(f"  ERROR: {err}")
    summary = (
        f"up p50={_fmt_ms(_percentile(up_ms, 50))} | "
        f"down={_fmt_ms(_percentile(down_ms, 50))} | "
        f"worker hot={_fmt_ms(_percentile(hot_ms, 50))} vs full={_fmt_ms(_percentile(full_ms, 50))}"
    )
    return {
        "name": "cold-start",
        "ok": ok,
        "summary": summary,
        "up_p50_ms": _percentile(up_ms, 50),
        "down_p50_ms": _percentile(down_ms, 50),
        "worker_hot_p50_ms": _percentile(hot_ms, 50),
        "worker_full_p50_ms": _percentile(full_ms, 50),
        "errors": errors,
    }


_FAST_PATH_CORE_POSITIVES = (
    "mute",
    "unmute",
    "volume up",
    "turn the volume down",
    "pause",
    "next track",
    "previous track",
    "mute fogg",
    "workspace 2",
    "switch to workspace three",
    "undo",
)

_FAST_PATH_EXTENDED_POSITIVES = (
    "open firefox",
    "launch ghostty",
    "fullscreen",
    "toggle float",
    "close window",
    "list windows",
    "brightness up",
    "brightness down",
    "brightness 50%",
    "mute mic",
    "unmute microphone",
    "do not disturb on",
    "bluetooth off",
    "switch audio",
    "open settings",
    "night light on",
    "take a screenshot",
    "set a timer for 5 minutes",
    "cancel timer",
    "note check server 10.0.0.42",
    "list notes",
    "list tasks",
    "stay with me",
    "that's all",
    "talkback off",
    "copy last reply",
    "move top bar to bottom",
    "next theme",
    "makase hide dock",
)

_FAST_PATH_ADVERSARIAL_NEGATIVES = (
    "what is the volume?",
    "can you open firefox?",
    "how do I take a screenshot?",
    "is night light on?",
    "why is firefox slow?",
    "what time is it",
    "how to mute the mic",
    "where is my terminal",
    "who wrote this file",
    "when does the timer end",
    "open firefox and mute",
    "turn volume down then pause",
    "mute mic because it is noisy",
    "screenshot or screen recording",
    "make the border rounded",
    "increase the gap",
    "change the font color in css",
    "set border radius to 8px",
    "adjust opacity of the modal",
    "add blur to the card",
    "firefox is really slow today",
    "that sounds interesting",
    "check my git status",
    "explain how python decorators work",
)


def run_fast_path(fogg=None, sandbox=None):
    """Benchmark 35+ positive phrases and 24 adversarial negatives for fast-path latency,
    zero false positives, and zero `ui.onboarding_wizard` imports."""
    own_tmp = None
    if fogg is None:
        own_tmp, sandbox = _make_offline_sandbox()
        fogg = _load_fogg(sandbox)
    try:
        # Ensure onboarding_wizard is NOT preloaded before testing fast-path turns.
        sys.modules.pop("ui.onboarding_wizard", None)
        cfg = fogg.load_config()
        cfg.setdefault("speech", {})["fast_path"] = True
        cfg.setdefault("voice", {})["enabled"] = False
        cfg.setdefault("makase", {})["enabled"] = "auto"
        window = {"class": "foot", "title": "user@host:~"}
        fake_apps = [
            {"id": "firefox.desktop", "path": "/tmp/firefox.desktop", "name": "Firefox",
             "wmclass": "firefox", "generic": "Web Browser", "extra": "browser firefox"},
            {"id": "com.mitchellh.ghostty.desktop", "path": "/tmp/ghostty.desktop", "name": "Ghostty",
             "wmclass": "com.mitchellh.ghostty", "generic": "Terminal", "extra": "terminal ghostty"},
            {"id": "chromium.desktop", "path": "/tmp/chromium.desktop", "name": "Chromium",
             "wmclass": "chromium", "generic": "Web Browser", "extra": "browser chromium"},
            {"id": "obsidian.desktop", "path": "/tmp/obsidian.desktop", "name": "Obsidian",
             "wmclass": "obsidian", "generic": "Notes", "extra": "notes obsidian"},
            {"id": "spotify.desktop", "path": "/tmp/spotify.desktop", "name": "Spotify",
             "wmclass": "spotify", "generic": "Music", "extra": "music spotify"},
        ]
        fake_clients = [
            {"address": "0x1", "class": "firefox", "title": "Mozilla Firefox", "workspace": {"id": 1}},
            {"address": "0x2", "class": "com.mitchellh.ghostty", "title": "ghostty", "workspace": {"id": 2}},
        ]

        class _DummyClient:
            provider = "mock"
            model = "mock"

            def route(self, *_a, **_kw):
                return (json.dumps({"route": "answer", "args": {"text": "ok"}}), {"tokens": [10, 2], "provider": "mock"})

        positives = _FAST_PATH_CORE_POSITIVES + _FAST_PATH_EXTENDED_POSITIVES
        negatives = _FAST_PATH_ADVERSARIAL_NEGATIVES
        fp_times = []
        handle_hit_times = []
        pos_hits = 0
        core_misses = []
        pos_misses = []
        false_positives = []

        with mock.patch.object(fogg, "desktop_apps", return_value=fake_apps), \
             mock.patch.object(fogg, "_hypr_clients", return_value=fake_clients), \
             mock.patch.object(fogg, "makase_available", return_value=True), \
             mock.patch.object(fogg, "makase_binary", return_value="/usr/bin/makase"), \
             mock.patch.object(fogg, "makase_has_recent_undo", return_value=True), \
             mock.patch.object(fogg, "tasks_snapshot", return_value=[]), \
             mock.patch.object(fogg, "model_client", return_value=_DummyClient()), \
             mock.patch.object(fogg, "overlay", return_value=True), \
             mock.patch.object(fogg, "overlay_send", return_value=True):
            routes = fogg.routes_of(cfg)
            # 1 warmup call before timing.
            fogg.match_local_fast_path(cfg, routes, "mute")
            for phrase in positives:
                t0 = time.perf_counter()
                matched = fogg.match_local_fast_path(cfg, routes, phrase)
                fp_times.append((time.perf_counter() - t0) * 1000.0)
                if matched is not None:
                    pos_hits += 1
                    th0 = time.perf_counter()
                    ev = fogg.handle(cfg, phrase, dry=True, window=window)
                    handle_hit_times.append((time.perf_counter() - th0) * 1000.0)
                    if not ev.get("fast_path"):
                        pos_misses.append(f"{phrase} (handle fast_path=False)")
                else:
                    pos_misses.append(phrase)
                    if phrase in _FAST_PATH_CORE_POSITIVES:
                        core_misses.append(phrase)
            for phrase in negatives:
                t0 = time.perf_counter()
                matched = fogg.match_local_fast_path(cfg, routes, phrase)
                fp_times.append((time.perf_counter() - t0) * 1000.0)
                if matched is not None:
                    false_positives.append((phrase, matched))
                else:
                    # Also exercise handle(..., dry=True) pre-fast-path path on negatives.
                    fogg.handle(cfg, phrase, dry=True, window=window)

        wizard_imported = "ui.onboarding_wizard" in sys.modules
        p50 = _percentile(fp_times, 50)
        p95 = _percentile(fp_times, 95)
        h_p50 = _percentile(handle_hit_times, 50)
        h_p95 = _percentile(handle_hit_times, 95)
        ok = (
            len(false_positives) == 0
            and not wizard_imported
            and len(core_misses) == 0
            and pos_hits == len(positives)
            and p95 < 2.0
        )
        print("\n[fast-path]")
        print(
            f"  match_local_fast_path ({len(positives)} pos + {len(negatives)} neg): "
            f"p50={_fmt_ms(p50)}  p95={_fmt_ms(p95)}  hits={pos_hits}/{len(positives)}  "
            f"false_positives={len(false_positives)}"
        )
        print(
            f"  handle(..., dry=True) on hits: "
            f"p50={_fmt_ms(h_p50)}  p95={_fmt_ms(h_p95)}  "
            f"wizard_imported={wizard_imported}"
        )
        if false_positives:
            for p, m in false_positives:
                print(f"  FALSE POSITIVE: {p!r} -> {m!r}")
        if core_misses:
            print(f"  CORE MISSES: {core_misses}")
        elif pos_misses:
            print(f"  extended misses ({len(pos_misses)}): {', '.join(pos_misses[:8])}")
        summary = (
            f"p50={_fmt_ms(p50)} p95={_fmt_ms(p95)} | "
            f"hits={pos_hits}/{len(positives)} | fp={len(false_positives)} | "
            f"wizard_imported={wizard_imported}"
        )
        return {
            "name": "fast-path",
            "ok": ok,
            "summary": summary,
            "p50_ms": p50,
            "p95_ms": p95,
            "hits": pos_hits,
            "total_positives": len(positives),
            "false_positives": len(false_positives),
            "wizard_imported": wizard_imported,
        }
    finally:
        if own_tmp is not None:
            own_tmp.cleanup()


def run_cache(fogg=None, sandbox=None):
    """Benchmark cold vs warm `desktop_apps()` (<0.5ms warm hit) and `recent_exchanges()`
    against a synthetic 10,000-line `log.jsonl` (<2ms)."""
    own_tmp = None
    if fogg is None:
        own_tmp, sandbox = _make_offline_sandbox()
        fogg = _load_fogg(sandbox)
    tmp_data = tempfile.TemporaryDirectory(prefix="fogg-bench-cache-")
    try:
        xdg_home = os.path.join(tmp_data.name, "xdg_home")
        xdg_empty = os.path.join(tmp_data.name, "xdg_empty")
        apps_dir = os.path.join(xdg_home, "applications")
        os.makedirs(apps_dir, exist_ok=True)
        os.makedirs(xdg_empty, exist_ok=True)
        n_apps = 72
        for i in range(n_apps):
            fp = os.path.join(apps_dir, f"app-{i:03d}.desktop")
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write(
                    "[Desktop Entry]\n"
                    "Type=Application\n"
                    f"Name=Bench App {i:03d}\n"
                    f"GenericName=Utility {i:03d}\n"
                    f"Keywords=bench;tool;app{i:03d};\n"
                    f"StartupWMClass=bench-app-{i:03d}\n"
                    f"Exec=bench-app-{i:03d}\n"
                )

        disk_cache_path = os.path.join(fogg.RUN, "desktop_apps.json")
        if os.path.exists(disk_cache_path):
            os.unlink(disk_cache_path)
        fogg._DESKTOP_APPS_CACHE["key"] = None
        fogg._DESKTOP_APPS_CACHE["apps"] = None

        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": xdg_home, "XDG_DATA_DIRS": xdg_empty}):
            t0 = time.perf_counter()
            cold_apps = fogg.desktop_apps()
            cold_ms = (time.perf_counter() - t0) * 1000.0

            l1_samples = []
            for _ in range(20):
                t1 = time.perf_counter()
                warm_apps = fogg.desktop_apps()
                l1_samples.append((time.perf_counter() - t1) * 1000.0)

            has_disk_cache = os.path.isfile(disk_cache_path)
            l2_samples = []
            for _ in range(10):
                fogg._DESKTOP_APPS_CACHE["key"] = None
                fogg._DESKTOP_APPS_CACHE["apps"] = None
                t2 = time.perf_counter()
                disk_apps = fogg.desktop_apps()
                l2_samples.append((time.perf_counter() - t2) * 1000.0)

        # Synthetic 10,000-line log.jsonl benchmark for recent_exchanges().
        log_path = os.path.join(tmp_data.name, "log_10k.jsonl")
        now_t = time.time()
        old_ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_t - 7200))
        with open(log_path, "w", encoding="utf-8") as fh:
            for i in range(9996):
                fh.write(json.dumps({
                    "time": old_ts,
                    "heard": f"historical voice command number {i} for benchmark padding",
                    "did": [{"route": "answer", "args": {"text": f"Historical reply {i} with extra details."}}],
                    "model_ms": 120,
                }) + "\n")
            for j in range(4):
                fresh_ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_t - (20 - j * 4)))
                fh.write(json.dumps({
                    "time": fresh_ts,
                    "heard": f"recent benchmark turn {j}",
                    "did": [{"route": "answer", "args": {"text": f"Recent reply {j}."}}],
                    "model_ms": 80,
                }) + "\n")

        log_samples = []
        recent_out = ""
        with mock.patch.object(fogg, "LOG", log_path):
            recent_out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 4}})
            for _ in range(20):
                tl = time.perf_counter()
                recent_out = fogg.recent_exchanges({"conversation": {"memory_s": 180, "turns": 4}})
                log_samples.append((time.perf_counter() - tl) * 1000.0)

        l1_p50 = _percentile(l1_samples, 50)
        l1_p95 = _percentile(l1_samples, 95)
        l2_p50 = _percentile(l2_samples, 50)
        l2_p95 = _percentile(l2_samples, 95)
        log_p50 = _percentile(log_samples, 50)
        log_p95 = _percentile(log_samples, 95)

        apps_ok = (len(cold_apps) == n_apps and len(warm_apps) == n_apps and len(disk_apps) == n_apps)
        log_ok = ("recent benchmark turn 3" in recent_out and "recent benchmark turn 0" in recent_out)
        perf_ok = (l1_p50 < 0.5) and (log_p50 < 2.0)
        ok = apps_ok and log_ok and perf_ok
        print("\n[cache]")
        print(
            f"  desktop_apps ({n_apps} entries):  cold={_fmt_ms(cold_ms)}  "
            f"L1_warm p50={_fmt_ms(l1_p50)} p95={_fmt_ms(l1_p95)} (<0.5ms target)  "
            f"L2_disk={'on' if has_disk_cache else 'off'} p50={_fmt_ms(l2_p50)} p95={_fmt_ms(l2_p95)}"
        )
        print(
            f"  recent_exchanges (10k lines): p50={_fmt_ms(log_p50)}  "
            f"p95={_fmt_ms(log_p95)} (<2.0ms target)  matched_recent={log_ok}"
        )
        summary = (
            f"apps cold={_fmt_ms(cold_ms)} L1={_fmt_ms(l1_p50)} L2={_fmt_ms(l2_p50)} | "
            f"10k log p50={_fmt_ms(log_p50)}"
        )
        return {
            "name": "cache",
            "ok": ok,
            "summary": summary,
            "cold_apps_ms": cold_ms,
            "l1_warm_p50_ms": l1_p50,
            "l2_disk_p50_ms": l2_p50,
            "log_10k_p50_ms": log_p50,
            "has_disk_cache": has_disk_cache,
        }
    finally:
        tmp_data.cleanup()
        if own_tmp is not None:
            own_tmp.cleanup()


def run_prompt(fogg=None, sandbox=None):
    """Measure shipped `instructions(cfg, routes)` char/token budget and verify static prefix invariance."""
    own_tmp = None
    if fogg is None:
        own_tmp, sandbox = _make_offline_sandbox()
        fogg = _load_fogg(sandbox)
    try:
        cfg = fogg.load_config()
        routes = fogg.routes_of(cfg)
        fake_apps = [
            {"id": f"app-{i}.desktop", "path": f"/tmp/app-{i}.desktop", "name": f"App {i}",
             "wmclass": f"app-{i}", "generic": "Utility", "extra": f"utility app{i}"}
            for i in range(72)
        ]
        with mock.patch.object(fogg, "desktop_apps", return_value=fake_apps), \
             mock.patch.object(fogg, "learned_rules", return_value=[]):
            p1 = fogg.instructions(cfg, routes)
            _q1 = fogg.question("turn the volume down", {"class": "foot", "title": "~"}, "", cfg=cfg)
            p2 = fogg.instructions(cfg, routes)
            _q2 = fogg.question("what time is it", {"class": "firefox", "title": "Docs"}, "- 5 s ago the user said: hi", cfg=cfg)
            p3 = fogg.instructions(cfg, routes)

        chars = len(p1)
        est_tokens = int(round(chars / 4.0))
        invariant = (p1 == p2 == p3)
        apps_omitted = ("App 71" not in p1)
        in_budget = (chars <= 9600)
        ok = invariant and (chars > 0) and in_budget
        print("\n[prompt]")
        print(
            f"  shipped instructions(): {chars:,} chars (~{est_tokens:,} est tokens, "
            f"{len(routes)} routes, target ~8,500-9,500 chars)"
        )
        print(
            f"  static prefix invariant={invariant}  apps_omitted_from_prompt={apps_omitted}  "
            f"within_9600_budget={in_budget}"
        )
        summary = (
            f"{chars:,} chars (~{est_tokens:,} est tok) | "
            f"invariant={invariant} | apps_omitted={apps_omitted}"
        )
        return {
            "name": "prompt",
            "ok": ok,
            "summary": summary,
            "chars": chars,
            "est_tokens": est_tokens,
            "routes": len(routes),
            "invariant": invariant,
            "apps_omitted": apps_omitted,
            "in_budget": in_budget,
        }
    finally:
        if own_tmp is not None:
            own_tmp.cleanup()


def run_e2e_mock(fogg=None, sandbox=None):
    """Benchmark mocked PTT fast-path turn + mocked Makase direct-route apply & fallback timing."""
    own_tmp = None
    if fogg is None:
        own_tmp, sandbox = _make_offline_sandbox()
        fogg = _load_fogg(sandbox)
    try:
        cfg = fogg.load_config()
        cfg.setdefault("speech", {})["fast_path"] = True
        cfg.setdefault("voice", {})["enabled"] = False
        cfg.setdefault("sounds", {})["enabled"] = False
        cfg.setdefault("audio", {})["pause_other"] = False
        cfg.setdefault("makase", {})["enabled"] = "auto"
        cfg.setdefault("makase", {})["auto_apply_safe"] = True
        cfg.setdefault("makase", {})["allow_auto_apply"] = True
        win = {"class": "foot", "title": "user@host:~", "address": "0x1"}

        # 1) Mocked PTT fast-path finish() -> handle() -> run_command() timing.
        ptt_samples = []
        run_calls = []
        with mock.patch.object(fogg, "focused_window", return_value=win), \
             mock.patch.object(fogg, "audio_hold", return_value=False), \
             mock.patch.object(fogg, "audio_release", return_value=False), \
             mock.patch.object(fogg, "audio_has_paused_mpris", return_value=False), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "overlay", return_value=True), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "cue"), \
             mock.patch.object(fogg, "run_command", side_effect=lambda argv: run_calls.append(argv)):
            for i in range(10):
                sess = f"bench-ptt-{i}"
                fogg.write("recording", sess)
                t0 = time.perf_counter()
                fogg.finish(cfg, session=sess, preheard="volume down")
                ptt_samples.append((time.perf_counter() - t0) * 1000.0)
        ptt_ok = len(run_calls) == 10

        # 2) Mocked Makase direct-route apply timing (proposal -> safe auto-apply).
        def _fake_makase_apply(_bin, args, stdin_text="", timeout_s=15.0):
            if args[:1] == ["ask"]:
                return 0, {
                    "event": "proposal",
                    "id": "plan-bench-1",
                    "summary": "Move top bar to bottom",
                    "tier": "apply",
                    "undoable": True,
                }, ""
            if args[:1] == ["apply"]:
                return 0, {
                    "event": "applied",
                    "id": "plan-bench-1",
                    "summary": "Moved top bar to bottom",
                    "undoable": True,
                }, ""
            return 1, {"event": "error", "message": "unexpected"}, ""

        class _FallbackClient:
            provider = "mock"
            model = "mock"

            def __init__(self):
                self.calls = 0

            def route(self, *_a, **_kw):
                self.calls += 1
                return (
                    json.dumps({"route": "answer", "args": {"text": "Handled by Fogg LLM."}}),
                    {"tokens": [120, 8], "provider": "mock"},
                )

        makase_apply_samples = []
        apply_client = _FallbackClient()
        makase_phrase = "move top bar to bottom"
        direct_supported = False
        with mock.patch.object(fogg, "makase_available", return_value=True), \
             mock.patch.object(fogg, "makase_binary", return_value="/usr/bin/makase"), \
             mock.patch.object(fogg, "_makase_exec", side_effect=_fake_makase_apply), \
             mock.patch.object(fogg, "model_client", return_value=apply_client), \
             mock.patch.object(fogg, "focused_window", return_value=win), \
             mock.patch.object(fogg, "overlay", return_value=True), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "cue"):
            routes = fogg.routes_of(cfg)
            direct_supported = fogg.match_local_fast_path(cfg, routes, makase_phrase) is not None
            for _ in range(10):
                t0 = time.perf_counter()
                if direct_supported:
                    ev = fogg.handle(cfg, makase_phrase, dry=False, window=win)
                else:
                    # Fallback exercise if router fast-path matcher hasn't been expanded yet.
                    with mock.patch.object(
                        fogg, "match_local_fast_path",
                        return_value=[("makase", {"op": "ask", "request": makase_phrase})],
                    ):
                        ev = fogg.handle(cfg, makase_phrase, dry=False, window=win)
                makase_apply_samples.append((time.perf_counter() - t0) * 1000.0)
        apply_ok = bool(ev.get("did")) and (ev["did"][0].get("makase_event") == "applied") and apply_client.calls == 0

        # 3) Mocked Makase direct-route fallback (handoff -> transparent retry on Fogg LLM).
        def _fake_makase_handoff(_bin, args, stdin_text="", timeout_s=15.0):
            return 0, {"event": "handoff", "reason": "Not a desktop setting"}, ""

        makase_fb_samples = []
        fb_client = _FallbackClient()
        fb_phrase = "makase check git status"
        with mock.patch.object(fogg, "makase_available", return_value=True), \
             mock.patch.object(fogg, "makase_binary", return_value="/usr/bin/makase"), \
             mock.patch.object(fogg, "_makase_exec", side_effect=_fake_makase_handoff), \
             mock.patch.object(fogg, "model_client", return_value=fb_client), \
             mock.patch.object(fogg, "focused_window", return_value=win), \
             mock.patch.object(fogg, "overlay", return_value=True), \
             mock.patch.object(fogg, "overlay_send", return_value=True), \
             mock.patch.object(fogg, "cue"):
            fb_direct = fogg.match_local_fast_path(cfg, routes, fb_phrase) is not None
            for _ in range(10):
                t0 = time.perf_counter()
                if fb_direct:
                    ev_fb = fogg.handle(cfg, fb_phrase, dry=False, window=win)
                else:
                    with mock.patch.object(
                        fogg, "match_local_fast_path",
                        return_value=[("makase", {"op": "ask", "request": fb_phrase})],
                    ):
                        ev_fb = fogg.handle(cfg, fb_phrase, dry=False, window=win)
                makase_fb_samples.append((time.perf_counter() - t0) * 1000.0)
        fb_ok = bool(ev_fb.get("did")) and (ev_fb["did"][0].get("route") == "answer") and (fb_client.calls == 10)

        ptt_p50, ptt_p95 = _percentile(ptt_samples, 50), _percentile(ptt_samples, 95)
        app_p50, app_p95 = _percentile(makase_apply_samples, 50), _percentile(makase_apply_samples, 95)
        fb_p50, fb_p95 = _percentile(makase_fb_samples, 50), _percentile(makase_fb_samples, 95)
        ok = ptt_ok and apply_ok and fb_ok
        print("\n[e2e-mock]")
        print(f"  PTT fast-path turn (10x):       p50={_fmt_ms(ptt_p50)}  p95={_fmt_ms(ptt_p95)}  ok={ptt_ok}")
        print(
            f"  Makase direct-route apply (10x): p50={_fmt_ms(app_p50)}  p95={_fmt_ms(app_p95)}  "
            f"llm_calls={apply_client.calls}  ok={apply_ok}"
        )
        print(
            f"  Makase handoff->LLM fb (10x):    p50={_fmt_ms(fb_p50)}  p95={_fmt_ms(fb_p95)}  "
            f"llm_calls={fb_client.calls}  ok={fb_ok}"
        )
        summary = (
            f"ptt_fp={_fmt_ms(ptt_p50)} | makase_apply={_fmt_ms(app_p50)} | "
            f"makase_fb={_fmt_ms(fb_p50)}"
        )
        return {
            "name": "e2e-mock",
            "ok": ok,
            "summary": summary,
            "ptt_p50_ms": ptt_p50,
            "makase_apply_p50_ms": app_p50,
            "makase_fb_p50_ms": fb_p50,
        }
    finally:
        if own_tmp is not None:
            own_tmp.cleanup()


def run_all_offline(runs=10):
    """Run every zero-network offline benchmark suite and print a summary table."""
    tmp, sb = _make_offline_sandbox()
    try:
        fogg = _load_fogg(sb)
        results = [
            run_cold_start(runs=runs),
            run_fast_path(fogg=fogg, sandbox=sb),
            run_cache(fogg=fogg, sandbox=sb),
            run_prompt(fogg=fogg, sandbox=sb),
            run_e2e_mock(fogg=fogg, sandbox=sb),
        ]
    finally:
        tmp.cleanup()

    print("\n=== Offline Benchmark Summary ===")
    print(f"{'Suite':14} {'Status':8} Key Metric")
    print("-" * 78)
    for r in results:
        st = "PASS" if r["ok"] else "FAIL"
        print(f"{r['name']:14} {st:8} {r['summary']}")
    return results


# -------------------------------------------------------------- live LLM ----

def _show_live(label, attempt, total_ms, ttft_ms, said, facts):
    read_in, wrote = (facts.get("tokens") or [None, None])[:2]
    ttft_s = f"ttft={ttft_ms:4}ms" if ttft_ms is not None else "ttft=   -  "
    delta_s = f"gen={max(0, total_ms - ttft_ms):4}ms" if ttft_ms is not None else "gen=   -  "
    print(
        f"{label:28} #{attempt} {total_ms:5} ms  {ttft_s}  {delta_s}  "
        f"read {read_in} tok, wrote {wrote}  {said.strip()[:72]}"
    )


def run_live_llm(phrase, settings=(), models=(), runs=3):
    fogg = _load_fogg(sandbox=None)
    cfg = fogg.load_config()
    routes = fogg.routes_of(cfg)
    window = {"class": "foot", "title": "user@host:~"}
    attempts = max(1, int(runs))

    if models:
        arena_rows = []
        for model_name in models:
            mcfg = copy.deepcopy(cfg)
            mcfg.setdefault("model", {})["provider"] = "claude"
            mcfg["model"]["fallback"] = "off"
            mcfg["model"].setdefault("claude", {})["model"] = model_name
            totals, ttfts, last_tokens = [], [], (None, None)
            label = f"Claude ({model_name})"
            for attempt in range(1, attempts + 1):
                brain = None
                first_t = [None]

                def _on_delta(chunk, _ft=first_t):
                    if chunk and _ft[0] is None:
                        _ft[0] = time.monotonic()

                t0 = time.monotonic()
                try:
                    brain = fogg.ready_brain(mcfg, routes, settle=1.5)
                    if brain is None:
                        print(f"{label:28} error: Claude CLI unavailable or ready_brain returned None")
                        break
                    t0 = time.monotonic()
                    said, facts = brain.ask(fogg.question(phrase, window, cfg=mcfg), on_delta=_on_delta)
                except Exception as e:
                    print(f"{label:28} error: {e}")
                    break
                finally:
                    t1 = time.monotonic()
                    total_ms = int((t1 - t0) * 1000)
                    ttft_ms = int((first_t[0] - t0) * 1000) if first_t[0] is not None else None
                    if brain is not None:
                        brain.close(wait=True)
                totals.append(total_ms)
                if ttft_ms is not None:
                    ttfts.append(ttft_ms)
                toks = facts.get("tokens") or [None, None]
                last_tokens = (toks[0], toks[1] if len(toks) > 1 else None)
                _show_live(label, attempt, total_ms, ttft_ms, said, facts)
            arena_rows.append((model_name, ttfts, totals, last_tokens))

        print("\n=== Claude Model Arena Summary ===")
        print(f"{'Model':18} {'p50 TTFT':>10} {'p50 Total':>10} {'p95 Total':>10} {'Tokens (in/out)':>18}")
        print("-" * 72)
        for model_name, ttfts, totals, (tin, tout) in arena_rows:
            ttft_s = _fmt_ms(_percentile(ttfts, 50)) if ttfts else "-"
            p50_s = _fmt_ms(_percentile(totals, 50)) if totals else "-"
            p95_s = _fmt_ms(_percentile(totals, 95)) if totals else "-"
            print(f"{model_name:18} {ttft_s:>10} {p50_s:>10} {p95_s:>10} {f'{tin}/{tout}':>18}")
        return 0

    if fogg.provider_of(cfg) == "claude":
        for attempt in range(1, attempts + 1):
            brain = None
            first_t = [None]

            def _on_delta(chunk, _ft=first_t):
                if chunk and _ft[0] is None:
                    _ft[0] = time.monotonic()

            t0 = time.monotonic()
            try:
                brain = fogg.ready_brain(cfg, routes, settle=1.5)
                if brain is None:
                    print("Claude                       error: Claude CLI unavailable or ready_brain returned None")
                    break
                t0 = time.monotonic()
                said, facts = brain.ask(fogg.question(phrase, window, cfg=cfg), on_delta=_on_delta)
            except Exception as e:
                print(f"Claude                       error: {e}")
                break
            finally:
                t1 = time.monotonic()
                total_ms = int((t1 - t0) * 1000)
                ttft_ms = int((first_t[0] - t0) * 1000) if first_t[0] is not None else None
                if brain is not None:
                    brain.close(wait=True)
            _show_live("Claude, ready", attempt, total_ms, ttft_ms, said, facts)
    else:
        runs_cfg = [("as configured", {})]
        for s in settings:
            if "=" in s:
                key, value = s.split("=", 1)
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
                runs_cfg.append((s, {key: value}))
        for label, extra in runs_cfg:
            for attempt in range(1, attempts + 1):
                first_t = [None]

                def _on_delta(chunk, _ft=first_t):
                    if chunk and _ft[0] is None:
                        _ft[0] = time.monotonic()

                t0 = time.monotonic()
                try:
                    client = fogg.model_client(cfg)
                    said, facts = client.route(
                        fogg.instructions(cfg, routes),
                        fogg.question(phrase, window, cfg=cfg),
                        extra=extra,
                        on_delta=_on_delta,
                    )
                except Exception as e:
                    print(f"{label:28} error: {e}")
                    break
                t1 = time.monotonic()
                total_ms = int((t1 - t0) * 1000)
                ttft_ms = int((first_t[0] - t0) * 1000) if first_t[0] is not None else None
                _show_live(label, attempt, total_ms, ttft_ms, said, facts)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="tests/bench.py",
        description="Fogg live LLM phrase arena & zero-network offline latency suites.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("phrase", nargs="?", help="Phrase to time against live LLM router")
    parser.add_argument("settings", nargs="*", help="Optional NAME=VALUE extra params for local/HTTP providers")
    parser.add_argument("--models", default="", help="Comma-separated Claude models to compare (e.g. opus,sonnet,haiku)")
    parser.add_argument("--runs", type=int, default=0, help="Iteration count (default 10 for --cold-start, 3 for live LLM)")
    parser.add_argument("--cold-start", action="store_true", help="Benchmark sandboxed cold startup latency")
    parser.add_argument("--fast-path", action="store_true", help="Benchmark fast-path positives/negatives & wizard guard")
    parser.add_argument("--cache", action="store_true", help="Benchmark desktop_apps() & 10k-line log.jsonl tail cache")
    parser.add_argument("--prompt", action="store_true", help="Benchmark shipped instructions() size & prefix invariance")
    parser.add_argument("--e2e-mock", action="store_true", help="Benchmark mocked PTT + Makase direct-route & fallback")
    parser.add_argument("--all-offline", action="store_true", help="Run all zero-network offline suites with summary table")

    args = parser.parse_intermixed_args(argv)
    offline_flags = (args.cold_start, args.fast_path, args.cache, args.prompt, args.e2e_mock, args.all_offline)
    if any(offline_flags):
        if args.all_offline:
            results = run_all_offline(runs=args.runs or 10)
            return 0 if all(r["ok"] for r in results) else 1
        results = []
        tmp, sb = _make_offline_sandbox()
        try:
            fogg = _load_fogg(sb) if any((args.fast_path, args.cache, args.prompt, args.e2e_mock)) else None
            if args.cold_start:
                results.append(run_cold_start(runs=args.runs or 10))
            if args.fast_path:
                results.append(run_fast_path(fogg=fogg, sandbox=sb))
            if args.cache:
                results.append(run_cache(fogg=fogg, sandbox=sb))
            if args.prompt:
                results.append(run_prompt(fogg=fogg, sandbox=sb))
            if args.e2e_mock:
                results.append(run_e2e_mock(fogg=fogg, sandbox=sb))
        finally:
            tmp.cleanup()
        return 0 if all(r["ok"] for r in results) else 1

    if not args.phrase:
        print(__doc__.strip(), file=sys.stderr)
        return 1

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    return run_live_llm(args.phrase, settings=args.settings, models=models, runs=args.runs or 3)


if __name__ == "__main__":
    sys.exit(main())
