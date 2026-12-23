#!/usr/bin/env python3
"""Offline unit tests for Fogg's explicit opt-in privacy-respecting telemetry."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import HERE, fogg  # noqa: E402

EXPECTED_PROMPT = "do you want fogg to become real fine? then big please do allow privacy-respecting telemetry"


class TestTelemetryInitPrompt(unittest.TestCase):
    """Verify explicit opt-in telemetry prompt in `fogg init` / `install.sh`."""

    def _run_init(self, st_dir, run_dir, cfg_path, argv=(), *, input_fn=None, env_patch=None):
        from ui import onboarding as ui_onb
        outputs = []
        base_cfg = {
            "model": {"provider": "claude"},
            "subtitles": {"enabled": True, "backend": "transducer", "model": "auto", "gpu": False},
            "voice": {"enabled": True, "url": "http://127.0.0.1:8177/stream"},
        }

        def _load_cfg():
            merged = {k: dict(v) if isinstance(v, dict) else v for k, v in base_cfg.items()}
            if os.path.isfile(cfg_path):
                with open(cfg_path, "rb") as fh:
                    parsed = tomllib.load(fh)
                for k, v in parsed.items():
                    if isinstance(v, dict) and isinstance(merged.get(k), dict):
                        merged[k] = {**merged[k], **v}
                    else:
                        merged[k] = v
            return merged

        clean_env = {k: v for k, v in os.environ.items() if k not in ("DO_NOT_TRACK", "FOGG_TELEMETRY")}
        if env_patch:
            clean_env.update(env_patch)

        with mock.patch.dict(os.environ, clean_env, clear=True), \
             mock.patch.object(fogg, "STATE_DIR", st_dir), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "ensure_plugin_integration", return_value=False), \
             mock.patch.object(fogg, "_ensure_overlay_ready", return_value=True), \
             mock.patch.object(fogg, "user_config_path", return_value=cfg_path), \
             mock.patch.object(fogg, "load_config", side_effect=_load_cfg), \
             mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
             mock.patch.object(fogg, "detect_dictation_keys", return_value=["Left Alt"]), \
             mock.patch.object(fogg, "diagnose_hyprland_fogg_bindings", return_value=[]), \
             mock.patch.object(ui_onb, "check_hyprland_binding", return_value=True), \
             mock.patch.object(fogg, "detect_ready_provider", return_value=("claude", "Claude Code")), \
             mock.patch.object(fogg, "voice_health", return_value={"ready": True}), \
             mock.patch.object(fogg, "_notify_desktop", return_value=True):
            rc = fogg.cmd_init(_load_cfg(), ["--no-tutorial", "--no-banner", *argv], input_fn=input_fn, output_fn=outputs.append)
        return rc, outputs, _load_cfg()

    def test_init_prompts_unselected_requires_explicit_choice_and_persists(self):
        # 1. Empty Enter re-prompts (unselected [y/n]) instead of immediately accepting No; typing 'y' on retry opts in.
        with tempfile.TemporaryDirectory(prefix="fogg-tel-retry-yes-") as td:
            st_dir = os.path.join(td, "state")
            run_dir = os.path.join(td, "run")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            prompts = []
            answers = iter(["", "maybe", "y"])

            def _retry_then_yes(p):
                prompts.append(p)
                return next(answers, "n")

            rc, out, cfg = self._run_init(st_dir, run_dir, cfg_path, input_fn=_retry_then_yes)
            self.assertEqual(rc, 0)
            self.assertEqual(len(prompts), 3)
            self.assertIn(EXPECTED_PROMPT, prompts[0])
            self.assertIn("[y/n]", prompts[0])
            self.assertNotIn("[y/N]", prompts[0])
            self.assertNotIn("[Y/n]", prompts[0])
            self.assertIn("Please enter y or n", prompts[1])
            self.assertTrue(fogg.telemetry_settings(cfg)["enabled"])
            self.assertTrue(any("Telemetry" in ln and "on" in ln for ln in out))

            # Re-running init stays on without re-asking.
            prompts2 = []
            rc2, _out2, cfg2 = self._run_init(st_dir, run_dir, cfg_path, input_fn=lambda p: prompts2.append(p) or "n")
            self.assertEqual(rc2, 0)
            self.assertEqual(prompts2, [])
            self.assertTrue(fogg.telemetry_settings(cfg2)["enabled"])

        # 2. Explicit 'n' opts out cleanly in 1 prompt and never re-prompts.
        with tempfile.TemporaryDirectory(prefix="fogg-tel-explicit-no-") as td:
            st_dir = os.path.join(td, "state")
            run_dir = os.path.join(td, "run")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            prompts = []

            def _decline(p):
                prompts.append(p)
                return "n"

            rc, out, cfg = self._run_init(st_dir, run_dir, cfg_path, input_fn=_decline)
            self.assertEqual(rc, 0)
            self.assertEqual(len(prompts), 1)
            self.assertIn(EXPECTED_PROMPT, prompts[0])
            self.assertIn("[y/n]", prompts[0])
            self.assertFalse(fogg.telemetry_settings(cfg)["enabled"])
            self.assertTrue(any("Telemetry" in ln and "off" in ln for ln in out))

            prompts2 = []
            rc2, _out2, cfg2 = self._run_init(st_dir, run_dir, cfg_path, input_fn=lambda p: prompts2.append(p) or "y")
            self.assertEqual(rc2, 0)
            self.assertEqual(prompts2, [])
            self.assertFalse(fogg.telemetry_settings(cfg2)["enabled"])

        # 3. Repeated empty Enters safely fall back to off without hanging.
        with tempfile.TemporaryDirectory(prefix="fogg-tel-empty-fallback-") as td:
            st_dir = os.path.join(td, "state")
            run_dir = os.path.join(td, "run")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            prompts = []
            rc, _out, cfg = self._run_init(st_dir, run_dir, cfg_path, input_fn=lambda p: prompts.append(p) or "")
            self.assertEqual(rc, 0)
            self.assertEqual(len(prompts), 3)
            self.assertFalse(fogg.telemetry_settings(cfg)["enabled"])

    def test_init_never_silently_enables_on_yes_flag_no_telemetry_or_do_not_track(self):
        # 1. --yes keeps telemetry off (explicit opt-in only)
        with tempfile.TemporaryDirectory(prefix="fogg-tel-yesflag-") as td:
            st_dir, run_dir = os.path.join(td, "state"), os.path.join(td, "run")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            prompts = []
            rc, _out, cfg = self._run_init(st_dir, run_dir, cfg_path, argv=("--yes",), input_fn=lambda p: prompts.append(p) or "y")
            self.assertEqual(rc, 0)
            self.assertEqual(prompts, [])
            self.assertFalse(fogg.telemetry_settings(cfg)["enabled"])

        # 2. --no-telemetry skips prompt and marks prompted=False
        with tempfile.TemporaryDirectory(prefix="fogg-tel-notel-") as td:
            st_dir, run_dir = os.path.join(td, "state"), os.path.join(td, "run")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            prompts = []
            rc, out, cfg = self._run_init(st_dir, run_dir, cfg_path, argv=("--no-telemetry",), input_fn=lambda p: prompts.append(p) or "y")
            self.assertEqual(rc, 0)
            self.assertEqual(prompts, [])
            self.assertFalse(fogg.telemetry_settings(cfg)["enabled"])
            self.assertTrue(any("--no-telemetry" in ln for ln in out))
            self.assertTrue(os.path.isfile(os.path.join(st_dir, "telemetry_prompted")))

        # 3. DO_NOT_TRACK=1 skips prompt and disables even if config had enabled=true
        with tempfile.TemporaryDirectory(prefix="fogg-tel-dnt-") as td:
            st_dir, run_dir = os.path.join(td, "state"), os.path.join(td, "run")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            os.makedirs(run_dir)
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write("[telemetry]\nenabled = true\n")
            prompts = []
            rc, out, cfg = self._run_init(
                st_dir, run_dir, cfg_path,
                input_fn=lambda p: prompts.append(p) or "y",
                env_patch={"DO_NOT_TRACK": "1"},
            )
            self.assertEqual(rc, 0)
            self.assertEqual(prompts, [])
            self.assertFalse(fogg.telemetry_settings(cfg)["enabled"])
            self.assertTrue(any("DO_NOT_TRACK" in ln for ln in out))

    def test_install_sh_forwards_no_telemetry_flag(self):
        with open(os.path.join(HERE, "install.sh"), encoding="utf-8") as fh:
            script = fh.read()
        self.assertIn("--no-telemetry", script)
        res = subprocess.run(
            ["bash", os.path.join(HERE, "install.sh"), "--help"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("--no-telemetry", res.stdout)


class TestTelemetryRollupPrivacyAndDelivery(unittest.TestCase):
    """Verify privacy guarantees, schema v2 payload, CLI commands, and HTTPS delivery."""

    def test_daily_rollup_counts_without_leaking_private_content(self):
        with tempfile.TemporaryDirectory(prefix="fogg-tel-rollup-") as td:
            st_dir = os.path.join(td, "state")
            os.makedirs(st_dir)
            log_path = os.path.join(st_dir, "log.jsonl")
            secret_heard = "send secret api token sk-12345 to private-bank.example"
            secret_title = "My Secret Tax Return 2026.pdf"
            secret_vocab = "SuperSecretInternalCodename"
            secret_custom_route = "my_private_company_deploy"

            events = [
                {
                    "time": "2026-12-22 10:00:01",
                    "via": "ptt",
                    "heard": secret_heard,
                    "heard_ms": 140,
                    "model_ms": 420,
                    "fast": True,
                    "window": f"foot | {secret_title}",
                    "did": [
                        {"route": "open_folder", "args": {"path": "/secret/path"}},
                        {"route": secret_custom_route, "args": {"cmd": "echo secret"}},
                    ],
                },
                {
                    "time": "2026-12-22 10:00:06",
                    "via": "dictate",
                    "mode": "dictate",
                    "words": 18,
                    "chars": 95,
                    "output": "type",
                    "heard_ms": 85,
                    "window": f"code | {secret_title}",
                },
                {
                    "time": "2026-12-22 10:01:00",
                    "via": "wake",
                    "heard": "",
                    "window": "firefox | Private Tab",
                    "model_error": "model timed out after 15s",
                    "did": [],
                },
            ]
            with open(log_path, "w", encoding="utf-8") as fh:
                for ev in events:
                    fh.write(json.dumps(ev) + "\n")

            cfg = {
                "model": {"provider": "codex"},
                "subtitles": {"enabled": True, "backend": "transducer", "transducer_model": "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06"},
                "voice": {"enabled": True, "speed": 1.15},
                "vocabulary": {"words": [secret_vocab]},
                "route": [{"name": "answer"}, {"name": secret_custom_route}],
            }

            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
                 mock.patch.object(fogg, "_hypr_json", return_value=[{"name": "DP-1"}, {"name": "DP-2"}]), \
                 mock.patch.object(fogg, "detect_activation_keys", return_value=["Right Alt"]), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch.object(fogg, "voice_runtime_installed", return_value=True), \
                 mock.patch.object(fogg, "aec_status", return_value={"aec_active": False}):
                payload = fogg.build_daily_rollup(cfg, day="2026-12-22", log_path=log_path)

            serialized = json.dumps(payload)
            for forbidden in (secret_heard, secret_title, secret_vocab, secret_custom_route, "sk-12345", "Private Tab", "/secret/path"):
                self.assertNotIn(forbidden, serialized)

            self.assertEqual(payload["schema"], 2)
            self.assertEqual(payload["day"], "2026-12-22")
            self.assertEqual(len(payload["client_id"]), 32)
            self.assertNotEqual(payload["fogg_version"], "dev")
            self.assertEqual(payload["hw"]["stt_backend"], "transducer")
            self.assertEqual(payload["hw"]["gpu_vram_tier"], "cpu")
            self.assertEqual(payload["config"]["provider"], "codex")
            self.assertEqual(payload["turns"]["ptt"], 1)
            self.assertEqual(payload["turns"]["dictate"], 1)
            self.assertEqual(payload["turns"]["words_total"], 18)
            self.assertEqual(payload["turns"]["wake"], 1)
            self.assertEqual(payload["turns"]["empty_stt"], 1)
            self.assertEqual(payload["turns"]["fast_path"], 1)
            self.assertEqual(payload["routes"].get("open_folder"), 1)
            self.assertEqual(payload["routes"].get("custom"), 1)
            self.assertEqual(payload["apps"].get("terminal"), 1)
            self.assertEqual(payload["apps"].get("editor_ide"), 1)
            self.assertEqual(payload["apps"].get("browser"), 1)
            self.assertEqual(payload["errors"].get("model_timeout"), 1)
            self.assertEqual(payload["latency_ms"]["stt_p50"], 85)
            self.assertEqual(payload["latency_ms"]["model_p50"], 420)

            # client_id file is 0600 and resettable
            id_path = os.path.join(st_dir, "telemetry_id")
            self.assertEqual(stat.S_IMODE(os.stat(id_path).st_mode), 0o600)
            old_id = payload["client_id"]
            with mock.patch.object(fogg, "STATE_DIR", st_dir):
                new_id = fogg.reset_telemetry_client_id()
            self.assertEqual(len(new_id), 32)
            self.assertNotEqual(old_id, new_id)

    def test_custom_llm_and_speech_model_names_are_redacted_while_builtin_presets_pass(self):
        with tempfile.TemporaryDirectory(prefix="fogg-tel-redact-") as td:
            st_dir = os.path.join(td, "state")
            os.makedirs(st_dir)
            secret_llm = "acme-corp/private-finance-model-v7"
            secret_stt_file = "/home/user/private-models/acme-legal-whisper-v2.bin"
            secret_transducer_dir = "/home/user/private-models/company-internal-kroko"

            # 1. Custom LLM model + custom Whisper speech-model filename -> both redacted to "custom".
            cfg_custom_whisper = {
                "model": {"provider": "openai", "openai": {"model": secret_llm}},
                "subtitles": {"enabled": True, "backend": "whisper", "model": secret_stt_file},
                "voice": {"enabled": False},
            }
            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
                 mock.patch.object(fogg, "_hypr_json", return_value=[]):
                p_whisper = fogg.build_daily_rollup(cfg_custom_whisper, day="2026-12-23", log_path=os.path.join(td, "none.jsonl"))
            s_whisper = json.dumps(p_whisper)
            self.assertNotIn("acme", s_whisper.lower())
            self.assertNotIn("private", s_whisper.lower())
            self.assertEqual(p_whisper["config"]["model"], "custom")
            self.assertEqual(p_whisper["hw"]["stt_backend"], "whisper-server")
            self.assertEqual(p_whisper["hw"]["stt_model"], "custom")

            # 2. Custom transducer dir + unknown provider -> redacted to "custom" / "other".
            cfg_custom_trans = {
                "model": {"provider": "openrouter", "openrouter": {"model": "private-org/secret-ft:v1"}},
                "subtitles": {"enabled": True, "backend": "transducer", "transducer_model": secret_transducer_dir},
                "voice": {"enabled": False},
            }
            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
                 mock.patch.object(fogg, "_hypr_json", return_value=[]):
                p_trans = fogg.build_daily_rollup(cfg_custom_trans, day="2026-12-23", log_path=os.path.join(td, "none.jsonl"))
            s_trans = json.dumps(p_trans)
            self.assertNotIn("company-internal", s_trans.lower())
            self.assertNotIn("secret-ft", s_trans.lower())
            self.assertEqual(p_trans["config"]["model"], "custom")
            self.assertEqual(p_trans["hw"]["stt_backend"], "transducer")
            self.assertEqual(p_trans["hw"]["stt_model"], "custom")

            # 3. Built-in presets and built-in speech models pass allowlist cleanly.
            cfg_builtin = {
                "model": {"provider": "codex", "codex": {"model": "gpt-5.4"}},
                "subtitles": {"enabled": True, "backend": "whisper", "model": "/usr/share/whisper/ggml-base.en.bin"},
                "voice": {"enabled": False},
            }
            with mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=0), \
                 mock.patch.object(fogg, "_hypr_json", return_value=[]):
                p_builtin = fogg.build_daily_rollup(cfg_builtin, day="2026-12-23", log_path=os.path.join(td, "none.jsonl"))
            self.assertEqual(p_builtin["config"]["model"], "gpt-5.4")
            self.assertEqual(p_builtin["hw"]["stt_model"], "ggml-base.en.bin")

            # 4. Consent copy transparently discloses resettable random ID and built-in preset flags.
            self.assertIn("random", fogg.TELEMETRY_PRIVACY_NOTE.lower())
            self.assertIn("reset", fogg.TELEMETRY_PRIVACY_NOTE.lower())
            self.assertIn("custom", fogg.TELEMETRY_PRIVACY_NOTE.lower())

    def test_send_daily_rollup_requires_https_and_posts_valid_json(self):
        received = []

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                received.append((self.path, json.loads(body.decode("utf-8"))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        thr = threading.Thread(target=srv.serve_forever, daemon=True)
        thr.start()
        try:
            with tempfile.TemporaryDirectory(prefix="fogg-tel-send-") as td:
                st_dir = os.path.join(td, "state")
                os.makedirs(st_dir)
                cfg_off = {"telemetry": {"enabled": False, "endpoint": f"http://127.0.0.1:{port}/v1/ingest"}}
                cfg_http = {"telemetry": {"enabled": True, "endpoint": f"http://127.0.0.1:{port}/v1/ingest"}}
                clean_env = {k: v for k, v in os.environ.items() if k not in ("DO_NOT_TRACK", "FOGG_TELEMETRY", "FOGG_TELEMETRY_ENDPOINT")}

                with mock.patch.dict(os.environ, clean_env, clear=True), \
                     mock.patch.object(fogg, "STATE_DIR", st_dir), \
                     mock.patch.object(fogg, "IS_DEV_SANDBOX", False):
                    ok_off, _ = fogg.send_daily_rollup(cfg_off)
                    self.assertFalse(ok_off)
                    ok_http, reason_http = fogg.send_daily_rollup(cfg_http)
                    self.assertFalse(ok_http)
                    self.assertIn("HTTPS", reason_http)

                    ok_send, detail = fogg.send_daily_rollup(cfg_http, allow_http=True, day="2026-12-22")
                    self.assertTrue(ok_send, detail)
                    self.assertEqual(len(received), 1)
                    self.assertEqual(received[0][0], "/v1/ingest")
                    self.assertEqual(received[0][1]["day"], "2026-12-22")
                    self.assertFalse(fogg.telemetry_flush_due(cfg_http, day="2026-12-22"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cmd_telemetry_and_status_snapshot_and_ui_contracts(self):
        with tempfile.TemporaryDirectory(prefix="fogg-tel-cli-") as td:
            st_dir = os.path.join(td, "state")
            cfg_path = os.path.join(td, "config.toml")
            os.makedirs(st_dir)
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write("[telemetry]\nenabled = false\n")

            def _load_cfg():
                with open(cfg_path, "rb") as fh:
                    return tomllib.load(fh)

            clean_env = {k: v for k, v in os.environ.items() if k not in ("DO_NOT_TRACK", "FOGG_TELEMETRY")}
            with mock.patch.dict(os.environ, clean_env, clear=True), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "user_config_path", return_value=cfg_path):
                # Before prompting: telemetry_prompt_needed is True
                self.assertTrue(
                    fogg.telemetry_env_override() is None
                    and not fogg.telemetry_prompted()
                    and not fogg.telemetry_settings(_load_cfg())["enabled"]
                )

                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = fogg.cmd_telemetry(_load_cfg(), ["on"])
                self.assertEqual(rc, 0)
                self.assertTrue(fogg.telemetry_settings(_load_cfg())["enabled"])
                self.assertTrue(fogg.telemetry_prompted())

                buf_prev = io.StringIO()
                with mock.patch("sys.stdout", buf_prev):
                    rc_prev = fogg.cmd_telemetry(_load_cfg(), ["preview", "2026-12-22"])
                self.assertEqual(rc_prev, 0)
                parsed = json.loads(buf_prev.getvalue())
                self.assertEqual(parsed["day"], "2026-12-22")

                buf_off = io.StringIO()
                with mock.patch("sys.stdout", buf_off):
                    rc_off = fogg.cmd_telemetry(_load_cfg(), ["off"])
                self.assertEqual(rc_off, 0)
                self.assertFalse(fogg.telemetry_settings(_load_cfg())["enabled"])
                self.assertTrue(fogg.telemetry_prompted())

                # `fogg telemetry send --if-due --quiet` exits 0 silently when disabled.
                buf_quiet = io.StringIO()
                with mock.patch("sys.stdout", buf_quiet), mock.patch("sys.stderr", buf_quiet):
                    rc_q = fogg.cmd_telemetry(_load_cfg(), ["send", "--if-due", "--quiet"])
                self.assertEqual(rc_q, 0)
                self.assertEqual(buf_quiet.getvalue(), "")

        # Verify QML BarWidget, Service, and GTK settings wiring
        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar_qml = fh.read()
        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc_qml = fh.read()
        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_py = fh.read()

        self.assertIn(EXPECTED_PROMPT, bar_qml)
        self.assertIn("telemetryPromptNeeded", bar_qml)
        self.assertIn("triggerSetTelemetryChoice", bar_qml)
        self.assertIn("telemetry_prompt_needed", svc_qml)
        self.assertIn("setTelemetryChoice", svc_qml)
        self.assertIn('"telemetry", "enabled"', settings_py)

        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            shipped = tomllib.load(fh)
        self.assertFalse(shipped["telemetry"]["enabled"])
        self.assertEqual(shipped["telemetry"]["endpoint"], "https://tele.fogg.you/v1/ingest")


class TestTelemetryPostUpdateBubble(unittest.TestCase):
    """Verify one-time post-update Omarchy notification bubble with safe explicit opt-in."""

    def test_post_update_bubble_fires_once_with_safe_action_order_and_skips_fresh_installs(self):
        with tempfile.TemporaryDirectory(prefix="fogg-tel-bubble-") as td:
            st_dir = os.path.join(td, "state")
            os.makedirs(st_dir)
            log_path = os.path.join(st_dir, "log.jsonl")
            captured = []

            def _fake_run(cmd, **kwargs):
                captured.append(cmd)
                return mock.Mock(returncode=0, stdout="", stderr="")

            def _which_omarchy(name):
                return "/usr/bin/omarchy-notification-send" if name == "omarchy-notification-send" else None

            base_env = {k: v for k, v in os.environ.items() if k not in ("DO_NOT_TRACK", "FOGG_TELEMETRY")}
            base_env["WAYLAND_DISPLAY"] = "wayland-1"

            with mock.patch.dict(os.environ, base_env, clear=True), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "LOG", log_path), \
                 mock.patch.object(fogg, "IS_DEV_SANDBOX", False), \
                 mock.patch("subprocess.run", side_effect=_fake_run), \
                 mock.patch("shutil.which", side_effect=_which_omarchy):
                # 1. Fresh install (no onboarding/log/updates state) does not pop a duplicate bubble.
                self.assertFalse(fogg.notify_telemetry_update_once({}, {"setup_needed": False, "telemetry_prompt_needed": True}))
                self.assertEqual(captured, [])

                # 2. Existing user after update (e.g. updates.json or onboarding.json present): fires once.
                with open(fogg.updates_state_path(), "w", encoding="utf-8") as fh:
                    json.dump({"current": "1.2.9"}, fh)

                # Skips while setup_needed is True.
                self.assertFalse(fogg.notify_telemetry_update_once({}, {"setup_needed": True, "telemetry_prompt_needed": True}))
                self.assertEqual(captured, [])

                # Fires cleanly once setup_needed is False.
                self.assertTrue(fogg.notify_telemetry_update_once({}, {"setup_needed": False, "telemetry_prompt_needed": True}))
                self.assertEqual(len(captured), 1)
                cmd = captured[0]
                self.assertEqual(cmd[0], "/usr/bin/omarchy-notification-send")
                self.assertTrue(any(EXPECTED_PROMPT in arg and "resettable random ID" in arg for arg in cmd))
                self.assertTrue(any(arg.startswith("Fogg updated to v") for arg in cmd))

                # Action order: "No thanks" MUST precede "Allow" because Omarchy runs action 0 on card-body click.
                no_idx = cmd.index("No thanks")
                allow_idx = cmd.index("Allow")
                self.assertLess(no_idx, allow_idx)
                self.assertEqual(cmd[no_idx + 2:no_idx + 4], ["telemetry", "off"])
                self.assertEqual(cmd[allow_idx + 2:allow_idx + 4], ["telemetry", "on"])

                # 3. Does not re-fire on subsequent status polls.
                self.assertFalse(fogg.notify_telemetry_update_once({}, {"setup_needed": False, "telemetry_prompt_needed": True}))
                self.assertEqual(len(captured), 1)

    def test_post_update_bubble_respects_do_not_track_prompted_and_notify_send_fallback(self):
        with tempfile.TemporaryDirectory(prefix="fogg-tel-bubble-fb-") as td:
            st_dir = os.path.join(td, "state")
            os.makedirs(st_dir)
            log_path = os.path.join(st_dir, "log.jsonl")
            open(log_path, "w", encoding="utf-8").close()
            captured = []

            def _fake_run(cmd, **kwargs):
                captured.append(cmd)
                return mock.Mock(returncode=0, stdout="", stderr="")

            def _which_notify_send(name):
                return "/usr/bin/notify-send" if name == "notify-send" else None

            base_env = {k: v for k, v in os.environ.items() if k not in ("DO_NOT_TRACK", "FOGG_TELEMETRY")}
            base_env["WAYLAND_DISPLAY"] = "wayland-1"

            # DO_NOT_TRACK suppresses bubble
            with mock.patch.dict(os.environ, {**base_env, "DO_NOT_TRACK": "1"}, clear=True), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "LOG", log_path), \
                 mock.patch.object(fogg, "IS_DEV_SANDBOX", False), \
                 mock.patch("subprocess.run", side_effect=_fake_run), \
                 mock.patch("shutil.which", side_effect=_which_notify_send):
                self.assertFalse(fogg.notify_telemetry_update_once({}, {"setup_needed": False}))
                self.assertEqual(captured, [])

            # Non-Omarchy fallback uses notify-send with exact prompt + CLI hint
            with mock.patch.dict(os.environ, base_env, clear=True), \
                 mock.patch.object(fogg, "STATE_DIR", st_dir), \
                 mock.patch.object(fogg, "LOG", log_path), \
                 mock.patch.object(fogg, "IS_DEV_SANDBOX", False), \
                 mock.patch("subprocess.run", side_effect=_fake_run), \
                 mock.patch("shutil.which", side_effect=_which_notify_send):
                self.assertTrue(fogg.notify_telemetry_update_once({}, {"setup_needed": False, "telemetry_prompt_needed": True}))
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0][0], "/usr/bin/notify-send")
                self.assertIn(EXPECTED_PROMPT, captured[0][-1])
                self.assertIn("fogg telemetry on", captured[0][-1])


if __name__ == "__main__":
    unittest.main()
