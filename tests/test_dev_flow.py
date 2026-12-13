#!/usr/bin/env python3
"""Offline unit tests for Fogg's per-worktree dev sandbox and bin/* dev-flow toolkit."""

import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import HERE, fogg  # noqa: E402


def _load_bin_check():
    path = os.path.join(HERE, "bin", "check")
    loader = importlib.machinery.SourceFileLoader("fogg_bin_check", path)
    spec = importlib.util.spec_from_loader("fogg_bin_check", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestPerWorktreeDevSandbox(unittest.TestCase):
    def test_worktree_gets_distinct_profile_paths_and_ports(self):
        with tempfile.TemporaryDirectory(prefix="fogg-wt-sandbox-") as td:
            prod_dir = os.path.join(td, "prod")
            main_repo = os.path.join(td, "main-repo")
            wt_a = os.path.join(td, "wt-alpha")
            wt_b = os.path.join(td, "wt-beta")
            for d in (prod_dir, main_repo, wt_a, wt_b):
                os.makedirs(d)
            with open(os.path.join(prod_dir, "fogg"), "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.makedirs(os.path.join(main_repo, ".git"))
            with open(os.path.join(wt_a, ".git"), "w", encoding="utf-8") as fh:
                fh.write(f"gitdir: {main_repo}/.git/worktrees/wt-alpha\n")
            with open(os.path.join(wt_b, ".git"), "w", encoding="utf-8") as fh:
                fh.write(f"gitdir: {main_repo}/.git/worktrees/wt-beta\n")

            base_env = {
                "XDG_RUNTIME_DIR": os.path.join(td, "run"),
                "XDG_CONFIG_HOME": os.path.join(td, "cfg"),
                "XDG_STATE_HOME": os.path.join(td, "state"),
                "XDG_DATA_HOME": os.path.join(td, "data"),
            }
            p_prod = fogg.resolve_runtime_paths(prod_dir, prod_dir=prod_dir, env=base_env)
            p_main = fogg.resolve_runtime_paths(main_repo, prod_dir=prod_dir, env=base_env)
            p_a = fogg.resolve_runtime_paths(wt_a, prod_dir=prod_dir, env=base_env)
            p_b = fogg.resolve_runtime_paths(wt_b, prod_dir=prod_dir, env=base_env)

            # Prod uses canonical fogg profile & 8177/8179.
            self.assertFalse(p_prod["is_dev"])
            self.assertEqual(p_prod["profile"], "fogg")
            self.assertEqual((p_prod["voice_port"], p_prod["stt_port"]), (8177, 8179))

            # Primary repo uses fogg-dev & 18177/18179.
            self.assertTrue(p_main["is_dev"])
            self.assertFalse(p_main["is_worktree"])
            self.assertEqual(p_main["profile"], "fogg-dev")
            self.assertEqual((p_main["voice_port"], p_main["stt_port"]), (18177, 18179))
            self.assertTrue(p_main["data_dir"].endswith("/fogg-dev"))

            # Linked worktrees get distinct deterministic fogg-dev-<6hex> profiles and disjoint ports.
            self.assertTrue(p_a["is_dev"] and p_a["is_worktree"])
            self.assertTrue(p_b["is_dev"] and p_b["is_worktree"])
            self.assertRegex(p_a["profile"], r"^fogg-dev-[0-9a-f]{6}$")
            self.assertRegex(p_b["profile"], r"^fogg-dev-[0-9a-f]{6}$")
            self.assertNotEqual(p_a["profile"], p_b["profile"])
            self.assertNotEqual(p_a["config_dir"], p_b["config_dir"])
            self.assertNotEqual(p_a["run_dir"], p_b["run_dir"])
            self.assertNotEqual(p_a["data_dir"], p_b["data_dir"])
            self.assertNotEqual(p_a["unit_prefix"], p_b["unit_prefix"])
            for p in (p_a, p_b):
                self.assertNotIn(p["voice_port"], (8177, 18177))
                self.assertNotIn(p["stt_port"], (8179, 18179))
                self.assertEqual(p["stt_port"], p["voice_port"] + 1)

            # Explicit FOGG_DEV_PROFILE override works cleanly.
            p_ov = fogg.resolve_runtime_paths(
                wt_a, prod_dir=prod_dir, env={**base_env, "FOGG_DEV_PROFILE": "my-exp"},
            )
            self.assertEqual(p_ov["profile"], "fogg-dev-my-exp")
            self.assertEqual(p_ov["unit_prefix"], "fogg-dev-my-exp-")

    def test_dev_sandbox_port_remapping_venv_isolation_and_voice_health_guard(self):
        with tempfile.TemporaryDirectory(prefix="fogg-dev-iso-") as td:
            cfg = {
                "voice": {
                    "enabled": True,
                    "url": "http://127.0.0.1:8177/stream",
                    "python": "~/.local/share/fogg/voice-venv/bin/python",
                },
                "subtitles": {
                    "enabled": True,
                    "url": "http://127.0.0.1:8179/inference",
                },
            }
            with mock.patch.object(fogg, "IS_DEV_SANDBOX", True), \
                 mock.patch.object(fogg, "DATA_DIR", td), \
                 mock.patch.object(fogg, "DEFAULT_VOICE_PORT", 19100), \
                 mock.patch.object(fogg, "DEFAULT_STT_PORT", 19101), \
                 mock.patch.object(fogg, "_svc_active", return_value=False), \
                 mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("FOGG_DEV_ALLOW_PROD_PORTS", None)
                vs = fogg.voice_settings(cfg)
                ss = fogg.subtitles_settings(cfg)
                self.assertEqual(vs["url"], "http://127.0.0.1:19100/stream")
                self.assertEqual(vs["port"], 19100)
                self.assertEqual(vs["python"], os.path.join(td, "voice-venv", "bin", "python"))
                self.assertEqual(ss["url"], "http://127.0.0.1:19101/inference")
                self.assertEqual(ss["port"], 19101)
                self.assertEqual(fogg.stt_userspace_venv_dir(), os.path.join(td, "stt-venv"))

                # voice_health must NOT hit urlopen against prod :8177 or inactive dev :19100.
                with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not probe prod port")):
                    self.assertIsNone(fogg.voice_health(cfg))
                self.assertFalse(fogg._external_http_voice_allowed(cfg, "http://127.0.0.1:8177/stream"))
                self.assertFalse(fogg._external_http_stt_allowed(cfg, "http://127.0.0.1:8179/inference"))

    def test_dev_sandbox_guards_hyprland_init_wake_unit_and_check_hint(self):
        from ui import onboarding as ui_onb

        # 1. cmd_init skips live Hyprland binding writes in dev sandbox.
        out_lines = []
        with tempfile.TemporaryDirectory() as td:
            cfg = {"model": {"provider": "claude"}, "voice": {"enabled": False}, "subtitles": {"enabled": False}}
            with mock.patch.object(fogg, "IS_DEV_SANDBOX", True), \
                 mock.patch.object(fogg, "RUN", td), \
                 mock.patch.object(fogg, "STATE_DIR", td), \
                 mock.patch.object(fogg, "load_config", return_value=cfg), \
                 mock.patch.object(fogg, "user_config_path", return_value=os.path.join(td, "config.toml")), \
                 mock.patch.object(fogg, "sync_config_defaults", return_value=[]), \
                 mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="unix:///tmp/fake"), \
                 mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
                 mock.patch.object(fogg, "voice_enabled", return_value=False), \
                 mock.patch.object(fogg, "voice_health", return_value=None), \
                 mock.patch.object(fogg, "resolve_primary_keys", return_value={"talk": "Right Alt", "dictate": "Left Alt", "talk_bound": False, "dictate_bound": False}), \
                 mock.patch.object(ui_onb, "install_hyprland_binding", side_effect=AssertionError("must not modify Hyprland bindings in dev")), \
                 mock.patch.object(ui_onb, "repair_broken_hyprland_binding", side_effect=AssertionError("must not repair Hyprland bindings in dev")):
                rc = fogg.cmd_init(cfg, ["--no-banner", "--no-tutorial", "--no-voice", "--yes"], output_fn=out_lines.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("skipped in dev sandbox" in ln for ln in out_lines), out_lines)

        # 2. cmd_wake uses STT_UNIT (not hardcoded fogg-stt.service).
        captured = {}

        def fake_install_unit(unit, unit_file, desc, exec_start, **kw):
            captured["unit"] = unit
            captured["after"] = kw.get("after")

        with mock.patch.object(fogg, "IS_DEV_SANDBOX", True), \
             mock.patch.object(fogg, "WAKE_UNIT", "fogg-dev-abc123-listen.service"), \
             mock.patch.object(fogg, "STT_UNIT", "fogg-dev-abc123-stt.service"), \
             mock.patch.object(fogg, "_install_and_start_unit", side_effect=fake_install_unit), \
             mock.patch.object(fogg, "update_config"):
            fogg.cmd_wake(["on"], {"wake": {}})
        self.assertEqual(captured["unit"], "fogg-dev-abc123-listen.service")
        self.assertEqual(captured["after"], "graphical-session.target fogg-dev-abc123-stt.service")

        # 3. cmd_check overlay hint points to ./bin/dev overlay in dev sandbox (not prod plugin enable).
        buf = io.StringIO()
        fake_client = mock.Mock(provider="local", model="llama3.2")
        fake_client.check.return_value = (True, "local", "")
        with mock.patch.object(fogg, "IS_DEV_SANDBOX", True), \
             mock.patch.object(fogg, "PROFILE", "fogg-dev-abc123"), \
             mock.patch.object(fogg, "UNIT", "fogg-dev-abc123-overlay.service"), \
             mock.patch.object(fogg, "DEFAULT_VOICE_PORT", 19100), \
             mock.patch.object(fogg, "DEFAULT_STT_PORT", 19101), \
             mock.patch.object(fogg, "model_client", return_value=fake_client), \
             mock.patch.object(fogg, "overlay_send", return_value=False), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="unix:///tmp/fake"), \
             mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]), \
             mock.patch.object(fogg, "resolve_primary_keys", return_value={"talk_bound": False, "dictate_bound": False}), \
             mock.patch.object(fogg, "voice_enabled", return_value=False), \
             mock.patch.object(fogg, "subtitles_enabled", return_value=False), \
             mock.patch.object(fogg, "aec_status", return_value={"aec_active": False, "stereo_ref": False}), \
             mock.patch.object(fogg, "_svc_active", return_value=False), \
             mock.patch.object(fogg, "self_improve_enabled", return_value=False), \
             mock.patch("sys.stdout", buf):
            fogg.cmd_check({"_path": "/tmp/cfg.toml", "route": [{"name": "answer", "action": "answer"}]})
        txt = buf.getvalue()
        self.assertIn("./bin/dev overlay", txt)
        self.assertNotIn("omarchy plugin enable easternvikings.fogg", txt)
        self.assertIn("19100/19101", txt)


class TestDevFlowScriptsAndGuards(unittest.TestCase):
    def test_bin_check_detects_stale_shader_binary(self):
        chk = _load_bin_check()
        with tempfile.TemporaryDirectory() as td:
            ov = os.path.join(td, "overlay")
            os.makedirs(ov)
            frag = os.path.join(ov, "spark.frag")
            qsb = os.path.join(ov, "spark.frag.qsb")
            with open(qsb, "wb") as fh:
                fh.write(b"old-qsb")
            with open(frag, "w", encoding="utf-8") as fh:
                fh.write("// newer frag\n")
            os.utime(qsb, (1000, 1000))
            os.utime(frag, (2000, 2000))
            err = io.StringIO()
            with mock.patch.object(chk, "REPO_ROOT", td), \
                 mock.patch("sys.stderr", err):
                self.assertFalse(chk.check_shader_freshness(fix=False))
            self.assertIn("./bin/dev shader", err.getvalue())

            # Fresh when qsb mtime >= frag mtime.
            os.utime(qsb, (2000, 2000))
            out = io.StringIO()
            with mock.patch.object(chk, "REPO_ROOT", td), \
                 mock.patch("sys.stdout", out):
                self.assertTrue(chk.check_shader_freshness(fix=False))

            # Stale additional shader (e.g. fogg_ribbon.frag) is also caught.
            rib = os.path.join(ov, "fogg_ribbon.frag")
            rib_qsb = rib + ".qsb"
            with open(rib_qsb, "wb") as fh:
                fh.write(b"old-rib-qsb")
            with open(rib, "w", encoding="utf-8") as fh:
                fh.write("// newer ribbon\n")
            os.utime(rib_qsb, (1000, 1000))
            os.utime(rib, (2000, 2000))
            err2 = io.StringIO()
            with mock.patch.object(chk, "REPO_ROOT", td), \
                 mock.patch("sys.stderr", err2):
                self.assertFalse(chk.check_shader_freshness(fix=False))
            self.assertIn("fogg_ribbon.frag", err2.getvalue())

    def test_bin_install_guards_branch_dirty_and_rollback_dry_run(self):
        install_bin = os.path.join(HERE, "bin", "install")
        self.assertTrue(os.access(install_bin, os.X_OK))

        # 1. Rollback dry-run selects previous cached package without touching sudo/prod.
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "fogg-1.0.1.r50.g1111111-1-any.pkg.tar.zst")
            p2 = os.path.join(td, "fogg-1.0.2.r60.g2222222-1-any.pkg.tar.zst")
            for p, ts in ((p1, 1000), (p2, 2000)):
                with open(p, "wb") as fh:
                    fh.write(b"fake-pkg")
                os.utime(p, (ts, ts))
            r = subprocess.run(
                [install_bin, "--rollback", "--dry-run", "--pkg-cache-dir", td],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Rollback dry-run: would reinstall", r.stdout)

        # 2. Non-master/dev branch guard triggers when run without --build-only / --allow-branch.
        cur_branch = subprocess.run(
            ["git", "-C", HERE, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True,
        ).stdout.strip()
        if cur_branch not in ("master", "dev"):
            r_br = subprocess.run([install_bin], capture_output=True, text=True, timeout=10)
            self.assertNotEqual(r_br.returncode, 0)
            self.assertIn("--allow-branch", r_br.stderr)

        # 3. Dirty tree guard triggers when run with --allow-branch on a dirty repo (or simulated temp repo).
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init", "-q", "-b", "master", td], check=True)
            os.makedirs(os.path.join(td, "bin"))
            with open(install_bin, encoding="utf-8") as src_fh, \
                 open(os.path.join(td, "bin", "install"), "w", encoding="utf-8") as dst_fh:
                dst_fh.write(src_fh.read())
            os.chmod(os.path.join(td, "bin", "install"), 0o755)
            # Untracked files make the temp master repo dirty.
            r_dirty = subprocess.run(
                [os.path.join(td, "bin", "install")],
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(r_dirty.returncode, 0)
            self.assertIn("--allow-dirty", r_dirty.stderr)

    def test_pkgbuild_and_install_sh_alignment(self):
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            mver = json.load(fh)["version"]
        with open(os.path.join(HERE, "pkgbuild", "PKGBUILD"), encoding="utf-8") as fh:
            pb = fh.read()
        self.assertIn(f"pkgver={mver}", pb)
        self.assertIn("_manifest_ver", pb)
        self.assertIn('dirty=".dirty"', pb)
        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            ish = fh.read()
        self.assertIn("Icon=fogg-symbolic", ish)
        self.assertNotIn("Icon=audio-input-microphone", ish)
        self.assertNotIn("rm -rf", ish)
        import re
        for script_rel in ("install.sh", os.path.join("bin", "install"), "uninstall.sh"):
            with open(os.path.join(HERE, script_rel), encoding="utf-8") as fh:
                body = fh.read()
            self.assertIsNone(re.search(r"(?<![A-Za-z0-9_])(suns|ev)\.fogg", body), script_rel)

    def test_bin_dev_and_bin_release_readonly_subcommands(self):
        r_st = subprocess.run([os.path.join(HERE, "bin", "dev"), "status"], capture_output=True, text=True, timeout=15)
        self.assertEqual(r_st.returncode, 0, r_st.stderr)
        self.assertIn("sandbox:", r_st.stdout)
        self.assertIn("ports:", r_st.stdout)

        r_wt = subprocess.run([os.path.join(HERE, "bin", "dev"), "worktrees"], capture_output=True, text=True, timeout=15)
        self.assertEqual(r_wt.returncode, 0, r_wt.stderr)
        self.assertIn("MAIN", r_wt.stdout)

        r_cl = subprocess.run(
            [os.path.join(HERE, "bin", "dev"), "clean", "--dry-run"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r_cl.returncode, 0, r_cl.stderr)
        self.assertIn("[dry-run]", r_cl.stdout)

        r_rel = subprocess.run(
            [os.path.join(HERE, "bin", "release"), "--skip-check"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r_rel.returncode, 0, r_rel.stderr)
        self.assertIn("[Verify]: easternvikings.fogg", r_rel.stdout)
        self.assertIn("FOGG_ALLOW_MASTER_PUSH=1", r_rel.stdout)
        self.assertIn("approved-and-verified", r_rel.stdout)
        self.assertLess(
            r_rel.stdout.index("[Verify]: easternvikings.fogg"),
            r_rel.stdout.index("git tag -a"),
        )

    def test_bin_dev_worktrees_and_clean_recognize_branches_merged_into_dev(self):
        dev_bin_src = os.path.join(HERE, "bin", "dev")
        with tempfile.TemporaryDirectory(prefix="fogg-wt-dev-merge-") as td:
            repo = os.path.join(td, "repo")
            wt_merged = os.path.join(td, "wt-merged-dev")
            wt_unmerged = os.path.join(td, "wt-unmerged")
            os.makedirs(os.path.join(repo, "bin"))
            with open(dev_bin_src, encoding="utf-8") as sf, \
                 open(os.path.join(repo, "bin", "dev"), "w", encoding="utf-8") as df:
                df.write(sf.read())
            os.chmod(os.path.join(repo, "bin", "dev"), 0o755)

            def run_git(cwd, *args):
                subprocess.run(
                    ["git", "-C", cwd, *args],
                    check=True, capture_output=True, text=True,
                )

            run_git(repo, "init", "-q", "-b", "master")
            run_git(repo, "config", "user.name", "Test")
            run_git(repo, "config", "user.email", "test@example.com")
            run_git(repo, "add", "bin/dev")
            run_git(repo, "commit", "-q", "-m", "Initial master commit")

            # Create dev branch ahead of master.
            run_git(repo, "checkout", "-q", "-b", "dev")
            with open(os.path.join(repo, "dev.txt"), "w", encoding="utf-8") as fh:
                fh.write("dev base\n")
            run_git(repo, "add", "dev.txt")
            run_git(repo, "commit", "-q", "-m", "Advance dev ahead of master")

            # Worktree 1: branched off dev, committed, and fast-forwarded into dev (not yet master).
            run_git(repo, "worktree", "add", "-q", "-b", "feat/merged-into-dev", wt_merged, "dev")
            with open(os.path.join(wt_merged, "feature.txt"), "w", encoding="utf-8") as fh:
                fh.write("done\n")
            run_git(wt_merged, "add", "feature.txt")
            run_git(wt_merged, "commit", "-q", "-m", "Add feature")
            run_git(repo, "merge", "-q", "--ff-only", "feat/merged-into-dev")

            # Worktree 2: unmerged work ahead of dev.
            run_git(repo, "worktree", "add", "-q", "-b", "feat/still-wip", wt_unmerged, "dev")
            with open(os.path.join(wt_unmerged, "wip.txt"), "w", encoding="utf-8") as fh:
                fh.write("wip\n")
            run_git(wt_unmerged, "add", "wip.txt")
            run_git(wt_unmerged, "commit", "-q", "-m", "WIP feature")

            env = {
                **os.environ,
                "XDG_CONFIG_HOME": os.path.join(td, "cfg"),
                "XDG_STATE_HOME": os.path.join(td, "state"),
                "XDG_DATA_HOME": os.path.join(td, "data"),
                "XDG_RUNTIME_DIR": os.path.join(td, "run"),
            }
            r_list = subprocess.run(
                [os.path.join(repo, "bin", "dev"), "worktrees"],
                capture_output=True, text=True, env=env, timeout=15,
            )
            self.assertEqual(r_list.returncode, 0, r_list.stderr)
            self.assertRegex(r_list.stdout, r"CLEAN\+MERGED\s+feat/merged-into-dev\s+dirty=0\s+ahead=0")
            self.assertRegex(r_list.stdout, r"UNMERGED\s+feat/still-wip\s+dirty=0\s+ahead=1")

            r_clean = subprocess.run(
                [os.path.join(repo, "bin", "dev"), "clean"],
                capture_output=True, text=True, env=env, timeout=15,
            )
            self.assertEqual(r_clean.returncode, 0, r_clean.stderr)
            self.assertIn("feat/merged-into-dev", r_clean.stdout)
            self.assertFalse(os.path.exists(wt_merged))
            self.assertTrue(os.path.exists(wt_unmerged))
            branches = subprocess.run(
                ["git", "-C", repo, "branch", "--list"],
                capture_output=True, text=True, check=True,
            ).stdout
            self.assertNotIn("feat/merged-into-dev", branches)
            self.assertIn("feat/still-wip", branches)


if __name__ == "__main__":
    unittest.main()
