#!/usr/bin/env python3
"""Offline unit tests for Fogg (standard library only; no model, mic, or network)."""

import array
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import (  # noqa: E402
    FakeOverlayServer,
    HERE,
    _STUB_BIN,
    _TEST_SANDBOX,
    fogg,
    load_fogg_module,
    make_wav,
)


class TestProviderAgnosticModelLayer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        self.patchers = [
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "SOCK", os.path.join(self.run_dir, "overlay.sock")),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", lambda *a, **kw: False),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def _fake_json_resp(payload):
        class FakeResp:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        return FakeResp()

    @staticmethod
    def _fake_sse_resp(lines):
        class FakeSSE:
            headers = {"Content-Type": "text/event-stream"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                for line in lines:
                    yield (line + "\n").encode("utf-8")

        return FakeSSE()

    def test_provider_aliases_settings_and_secure_api_key_precedence(self):
        p = fogg._providers()
        self.assertEqual(fogg.normalize_provider("google"), "gemini")
        self.assertEqual(fogg.normalize_provider("claude-api"), "anthropic")
        self.assertEqual(fogg.normalize_provider("ollama"), "local")
        self.assertEqual(fogg.normalize_provider("unknown_xyz", default="claude"), "claude")

        # Save key securely with 0600 permissions.
        key_path = fogg.set_provider_api_key("gemini", "AIzaSyTestSecretKey1234567890")
        self.assertTrue(os.path.isfile(key_path))
        mode = os.stat(key_path).st_mode & 0o777
        self.assertEqual(mode, 0o600)

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaEnvKey9999999999999999999"}, clear=False):
            # Saved key file takes precedence over env var.
            val, src = fogg.get_provider_api_key({}, "gemini")
            self.assertEqual(val, "AIzaSyTestSecretKey1234567890")
            self.assertEqual(src, "saved")
            ks = fogg.provider_key_status({}, "gemini")
            self.assertTrue(ks["configured"])
            self.assertIn("••••", ks["masked"])
            self.assertNotIn("TestSecret", ks["masked"])

            # Deleting saved key falls back cleanly to GEMINI_API_KEY env var.
            fogg.set_provider_api_key("gemini", "")
            self.assertFalse(os.path.exists(key_path))
            val2, src2 = fogg.get_provider_api_key({}, "gemini")
            self.assertEqual(val2, "AIzaEnvKey9999999999999999999")
            self.assertEqual(src2, "env:GEMINI_API_KEY")

        # Fallback env var GOOGLE_API_KEY works when GEMINI_API_KEY is unset.
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "AIzaGoogleFallback1234567890"}, clear=False):
            val3, src3 = fogg.get_provider_api_key({}, "gemini")
            self.assertEqual(val3, "AIzaGoogleFallback1234567890")
            self.assertEqual(src3, "env:GOOGLE_API_KEY")

        # Prompt tuning includes provider formatting note and custom prompt_suffix.
        tuned = p.tune_routing_prompt("gemini", "Base prompt.", {"model": {"gemini": {"prompt_suffix": "Prefer concise answers."}}})
        self.assertIn("Base prompt.", tuned)
        self.assertIn('"route"', tuned)
        self.assertIn("Prefer concise answers.", tuned)

        # Log redaction scrubs Gemini AIza keys and x-goog-api-key headers.
        redacted = fogg._redact_log_text("x-goog-api-key: AIzaSySecretKey123456789012345")
        self.assertNotIn("AIzaSySecretKey", redacted)

    def test_anthropic_api_routing_streaming_and_vision(self):
        import base64
        fogg.set_provider_api_key("anthropic", "sk-ant-test-key-1234567890")
        cfg = {
            "model": {
                "provider": "anthropic",
                "anthropic": {"model": "claude-opus-4-5", "max_tokens": 512},
            },
            "vision": {"enabled": True},
        }
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        captured = []

        def fake_urlopen(req, timeout=None):
            captured.append((req.full_url, dict(req.header_items()), json.loads(req.data.decode("utf-8"))))
            if captured[-1][2].get("stream"):
                return self._fake_sse_resp([
                    'data: {"type": "message_start", "message": {"usage": {"input_tokens": 55}}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "{\\"route\\": \\"answer\\", "}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "\\"args\\": {\\"text\\": \\"Forty-two.\\"}}"}}',
                    'data: {"type": "message_delta", "usage": {"output_tokens": 12}}',
                ])
            return self._fake_json_resp({
                "content": [{"type": "text", "text": "A chart showing upward growth."}],
                "usage": {"input_tokens": 80, "output_tokens": 7},
            })

        deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls, facts = fogg.decide(cfg, routes, "what is six times seven", {}, on_delta=deltas.append)
        self.assertEqual(calls, [("answer", {"text": "Forty-two."})])
        self.assertEqual(facts.get("tokens"), [55, 12])
        self.assertTrue(captured[0][0].endswith("/messages"))
        self.assertEqual(captured[0][1].get("X-api-key"), "sk-ant-test-key-1234567890")
        self.assertEqual(captured[0][1].get("Anthropic-version"), "2023-06-01")
        self.assertIn("system", captured[0][2])
        self.assertEqual(captured[0][2]["model"], "claude-opus-4-5")

        # Multimodal vision through Anthropic Messages API sends base64 image block.
        cap = {"data": b"PNGDATA", "media_type": "image/png", "scope": "window", "window": {"class": "foot", "title": "term"}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans, _ = fogg.ask_vision(cfg, cap, heard="what is this?")
        self.assertEqual(ans, "A chart showing upward growth.")
        img_block = captured[1][2]["messages"][0]["content"][0]
        self.assertEqual(img_block["type"], "image")
        self.assertEqual(img_block["source"]["media_type"], "image/png")
        self.assertEqual(img_block["source"]["data"], base64.b64encode(b"PNGDATA").decode("ascii"))

    def test_gemini_routing_streaming_vision_web_grounding_and_400_retry(self):
        import base64
        import urllib.error
        fogg.set_provider_api_key("gemini", "AIzaSyGeminiTestKey9876543210")
        cfg = {
            "model": {
                "provider": "gemini",
                "gemini": {"model": "gemini-2.5-flash", "effort": "low"},
            },
            "vision": {"enabled": True},
            "web": {"enabled": True},
        }
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        reqs = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            reqs.append((req.full_url, dict(req.header_items()), body))
            if "streamGenerateContent" in req.full_url:
                return self._fake_sse_resp([
                    'data: {"candidates": [{"content": {"parts": [{"text": "internal thought", "thought": true}]}}]}',
                    'data: {"candidates": [{"content": {"parts": [{"text": "{\\"route\\": \\"answer\\", \\"args\\": {\\"text\\": \\"Paris.\\"}}"}]}}], "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 9}}',
                ])
            if body.get("tools"):
                return self._fake_json_resp({
                    "candidates": [{"content": {"parts": [{"text": "Bitcoin is around 95000 dollars."}]}}],
                    "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 8},
                })
            return self._fake_json_resp({
                "candidates": [{"content": {"parts": [{"text": "It is a terminal window."}]}}],
                "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 6},
            })

        # 1) Streaming routing with responseMimeType=application/json + thought part filtered out.
        deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls, facts = fogg.decide(cfg, routes, "capital of France", {}, on_delta=deltas.append)
        self.assertEqual(calls, [("answer", {"text": "Paris."})])
        self.assertEqual(facts.get("tokens"), [40, 9])
        self.assertNotIn("AIzaSy", reqs[0][0])  # Key must stay in header, never URL.
        self.assertEqual(reqs[0][1].get("X-goog-api-key"), "AIzaSyGeminiTestKey9876543210")
        self.assertEqual(reqs[0][2]["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(reqs[0][2]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})
        self.assertNotIn("internal thought", "".join(deltas))

        # 2) Vision sends inlineData image block.
        cap = {"data": b"JPGDATA", "media_type": "image/jpeg", "scope": "window", "window": {"class": "foot", "title": "t"}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans, _ = fogg.ask_vision(cfg, cap, heard="what is shown?")
        self.assertEqual(ans, "It is a terminal window.")
        part0 = reqs[1][2]["contents"][0]["parts"][0]
        self.assertEqual(part0["inlineData"]["mimeType"], "image/jpeg")
        self.assertEqual(part0["inlineData"]["data"], base64.b64encode(b"JPGDATA").decode("ascii"))

        # 3) Web lookup uses native Gemini Google Search grounding.
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            web_ans, web_meta = fogg.web_lookup(cfg, "what is Bitcoin at?")
        self.assertEqual(web_ans, "Bitcoin is around 95000 dollars.")
        self.assertEqual(web_meta.get("source"), "gemini_search")
        self.assertEqual(reqs[2][2]["tools"], [{"google_search": {}}])

        # 4) Graceful HTTP 400 retry strips unsupported thinkingConfig automatically.
        attempts = []

        def fake_400_then_ok(req, timeout=None):
            b = json.loads(req.data.decode("utf-8"))
            attempts.append(b)
            if len(attempts) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error": {"message": "thinkingBudget not supported"}}'),
                )
            return self._fake_json_resp({
                "candidates": [{"content": {"parts": [{"text": '{"route": "answer", "args": {"text": "Recovered."}}'}]}}],
            })

        with mock.patch("urllib.request.urlopen", side_effect=fake_400_then_ok):
            calls_retry, _ = fogg.decide(cfg, routes, "hello", {})
        self.assertEqual(calls_retry, [("answer", {"text": "Recovered."})])
        self.assertEqual(len(attempts), 2)
        self.assertIn("thinkingConfig", attempts[0]["generationConfig"])
        self.assertNotIn("thinkingConfig", attempts[1]["generationConfig"])

    def test_openai_reasoning_openrouter_local_and_harness_on_gemini(self):
        fogg.set_provider_api_key("openai", "sk-openai-test-1234567890")
        fogg.set_provider_api_key("openrouter", "sk-or-test-1234567890")
        fogg.set_provider_api_key("gemini", "AIzaSyGeminiHarnessKey12345678")
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        seen = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            seen.append((req.full_url, dict(req.header_items()), body))
            return self._fake_json_resp({
                "choices": [{"message": {"content": '{"route": "answer", "args": {"text": "OK."}}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            })

        # OpenAI reasoning model uses max_completion_tokens + reasoning_effort and omits temperature.
        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "o4-mini", "effort": "low"}}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls, _ = fogg.decide(cfg_oai, routes, "hi", {})
        self.assertEqual(calls, [("answer", {"text": "OK."})])
        self.assertIn("max_completion_tokens", seen[0][2])
        self.assertNotIn("temperature", seen[0][2])
        self.assertEqual(seen[0][2]["reasoning_effort"], "low")
        self.assertEqual(seen[0][2]["response_format"], {"type": "json_object"})

        # OpenRouter sends HTTP-Referer and X-Title headers.
        cfg_or = {"model": {"provider": "openrouter", "openrouter": {"model": "google/gemini-2.5-flash"}}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            calls_or, _ = fogg.decide(cfg_or, routes, "hi", {})
        self.assertEqual(calls_or, [("answer", {"text": "OK."})])
        self.assertEqual(seen[1][1].get("X-title"), "Fogg")
        self.assertIn("Http-referer", seen[1][1])

        # Provider-agnostic voice harness tool loop works seamlessly on Gemini.
        cfg_gem_h = {
            "model": {"provider": "gemini", "gemini": {"model": "gemini-2.5-flash"}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "max_steps": 4},
        }
        step_replies = iter([
            {"candidates": [{"content": {"parts": [{"text": '{"tool": "shell", "args": {"command": "echo hello_from_gemini"}}'}]}}]},
            {"candidates": [{"content": {"parts": [{"text": '{"answer": "It printed hello from gemini."}'}]}}]},
        ])
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout=None: self._fake_json_resp(next(step_replies))):
            res = fogg.harness_run(cfg_gem_h, "run echo")
        self.assertEqual(res["answer"], "It printed hello from gemini.")
        self.assertEqual(len(res["tools"]), 1)

    def test_cli_model_command_and_ui_provider_helpers(self):
        import sys
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from ui import onboarding as ui_onb
        from ui import settings as ui_settings

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('[model]\nprovider = "claude"\n[model.claude]\nmodel = "opus"\n[model.gemini]\nmodel = "gemini-2.5-flash"\n')

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = fogg.cmd_model(fogg.load_config(), ["use", "gemini", "gemini-2.5-pro"])
            self.assertEqual(rc, 0)
            self.assertIn("Google Gemini", buf.getvalue())
            cfg2 = fogg.load_config()
            self.assertEqual(fogg.provider_of(cfg2), "gemini")
            self.assertEqual(cfg2["model"]["gemini"]["model"], "gemini-2.5-pro")

            buf2 = io.StringIO()
            with mock.patch("sys.stdout", buf2):
                rc2 = fogg.cmd_model(cfg2, ["key", "set", "gemini", "AIzaSyCliTestKey1234567890"])
            self.assertEqual(rc2, 0)
            self.assertNotIn("CliTestKey", buf2.getvalue())  # Masked in stdout!
            self.assertEqual(fogg.get_provider_api_key(cfg2, "gemini")[0], "AIzaSyCliTestKey1234567890")

            buf3 = io.StringIO()
            with mock.patch("sys.stdout", buf3):
                rc3 = fogg.cmd_model(cfg2, ["list"])
            self.assertEqual(rc3, 0)
            self.assertIn("* gemini", buf3.getvalue())

            fogg.cmd_model(cfg2, ["key", "clear", "gemini"])
            self.assertFalse(os.path.exists(fogg.provider_key_file("gemini")))

        # Settings & Onboarding UI helpers expose all 6 providers and clean key status badges.
        opts = ui_settings.provider_combo_options(include_inherit=False)
        self.assertEqual([pid for _, pid in opts], ["claude", "codex", "opencode", "antigravity", "gemini", "anthropic", "openai", "openrouter", "local"])
        inh = ui_settings.provider_combo_options(include_inherit=True)
        self.assertEqual(inh[0][1], "")
        badge_saved, _ = ui_settings.format_key_status({"configured": True, "source": "saved", "masked": "AIza••••1234"})
        self.assertIn("Saved", badge_saved)
        badge_env, _ = ui_settings.format_key_status({"configured": True, "source": "env:GEMINI_API_KEY", "masked": "AIza••••1234"})
        self.assertIn("GEMINI_API_KEY", badge_env)

        onb_updates = ui_onb.collect_onboarding_updates({
            "provider": "gemini",
            "model_id": "gemini-2.5-pro",
            "model_effort": "low",
            "model_endpoint": "https://generativelanguage.googleapis.com/v1beta",
            "voice_enabled": True,
        })
        self.assertEqual(onb_updates[("model", "provider")], "gemini")
        self.assertEqual(onb_updates[("model.gemini", "model")], "gemini-2.5-pro")
        self.assertEqual(onb_updates[("model.gemini", "effort")], "low")

    def test_native_web_search_anthropic_openai_openrouter_and_local_fallback(self):
        import urllib.error
        fogg.set_provider_api_key("anthropic", "sk-ant-web-test-1234567890")
        fogg.set_provider_api_key("openai", "sk-oai-web-test-1234567890")
        fogg.set_provider_api_key("openrouter", "sk-or-web-test-1234567890")

        # 1) Anthropic native web_search_20250305 (non-streaming skips pre-search preamble).
        ant_reqs = []

        def fake_ant(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            ant_reqs.append((req.full_url, body))
            if body.get("stream"):
                return self._fake_sse_resp([
                    'data: {"type": "message_start", "message": {"usage": {"input_tokens": 35}}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Linux 6.18 "}}',
                    'data: {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "is out."}}',
                    'data: {"type": "message_delta", "usage": {"output_tokens": 6}}',
                ])
            return self._fake_json_resp({
                "content": [
                    {"type": "text", "text": "Let me check that."},
                    {"type": "server_tool_use", "name": "web_search", "input": {"query": "latest linux kernel"}},
                    {"type": "web_search_tool_result", "content": []},
                    {"type": "text", "text": "Linux 6.18 is the latest stable kernel."},
                ],
                "usage": {"input_tokens": 40, "output_tokens": 11},
            })

        cfg_ant = {"model": {"provider": "anthropic"}, "web": {"enabled": True}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_ant):
            ans_ant, meta_ant = fogg.web_lookup(cfg_ant, "latest linux kernel")
        self.assertEqual(ans_ant, "Linux 6.18 is the latest stable kernel.")
        self.assertEqual(meta_ant.get("source"), "anthropic_search")
        self.assertEqual(ant_reqs[0][1]["tools"][0]["type"], "web_search_20250305")
        self.assertEqual(ant_reqs[0][1]["tools"][0]["name"], "web_search")

        ant_deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_ant):
            ans_ant_s, meta_ant_s = fogg.web_lookup(cfg_ant, "latest linux kernel", on_delta=ant_deltas.append)
        self.assertEqual(ans_ant_s, "Linux 6.18 is out.")
        self.assertEqual("".join(ant_deltas), "Linux 6.18 is out.")
        self.assertEqual(meta_ant_s.get("tokens"), [35, 6])

        # 2) OpenAI native Responses API web_search (streaming SSE + 400 retry stripping search_context_size).
        oai_reqs = []

        def fake_oai_stream(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            oai_reqs.append((req.full_url, body))
            return self._fake_sse_resp([
                'data: {"type": "response.created", "response": {"id": "resp_1"}}',
                'data: {"type": "response.output_text.delta", "delta": "Bitcoin is around $95,000 "}',
                'data: {"type": "response.output_text.delta", "delta": "([coingecko.com](https://coingecko.com))."}',
                'data: {"type": "response.completed", "response": {"usage": {"input_tokens": 50, "output_tokens": 14}}}',
            ])

        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "gpt-4.1-mini"}}, "web": {"enabled": True}}
        oai_deltas = []
        with mock.patch("urllib.request.urlopen", side_effect=fake_oai_stream):
            ans_oai, meta_oai = fogg.web_lookup(cfg_oai, "bitcoin price", on_delta=oai_deltas.append)
        self.assertEqual(ans_oai, "Bitcoin is around $95,000.")
        self.assertEqual(meta_oai.get("source"), "openai_search")
        self.assertEqual(meta_oai.get("tokens"), [50, 14])
        self.assertTrue(oai_reqs[0][0].endswith("/responses"))
        self.assertEqual(oai_reqs[0][1]["tools"], [{"type": "web_search", "search_context_size": "low"}])
        self.assertTrue(oai_reqs[0][1]["stream"])

        oai_retry_reqs = []

        def fake_oai_400_then_ok(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            oai_retry_reqs.append(body)
            if len(oai_retry_reqs) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error": {"message": "search_context_size unsupported"}}'),
                )
            return self._fake_json_resp({
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "ETH is $3,200."}]}],
                "usage": {"input_tokens": 22, "output_tokens": 7},
            })

        with mock.patch("urllib.request.urlopen", side_effect=fake_oai_400_then_ok):
            ans_oai2, meta_oai2 = fogg.web_lookup(cfg_oai, "eth price")
        self.assertEqual(ans_oai2, "ETH is $3,200.")
        self.assertEqual(meta_oai2.get("source"), "openai_search")
        self.assertEqual(len(oai_retry_reqs), 2)
        self.assertEqual(oai_retry_reqs[1]["tools"], [{"type": "web_search"}])

        # 3) OpenRouter native openrouter:web_search server tool + fallback to plugins=[{id: web}].
        or_reqs = []

        def fake_or_400_then_plugin(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            or_reqs.append((req.full_url, body))
            if len(or_reqs) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error": {"message": "server tool unsupported for model"}}'),
                )
            return self._fake_json_resp({
                "choices": [{"message": {"content": "Arsenal won 2-1."}}],
                "usage": {"prompt_tokens": 28, "completion_tokens": 6},
            })

        cfg_or = {"model": {"provider": "openrouter", "openrouter": {"model": "anthropic/claude-sonnet-4.5"}}, "web": {"enabled": True}}
        with mock.patch("urllib.request.urlopen", side_effect=fake_or_400_then_plugin):
            ans_or, meta_or = fogg.web_lookup(cfg_or, "who won the Arsenal match")
        self.assertEqual(ans_or, "Arsenal won 2-1.")
        self.assertEqual(meta_or.get("source"), "openrouter_search")
        self.assertEqual(len(or_reqs), 2)
        self.assertEqual(or_reqs[0][1]["tools"][0]["type"], "openrouter:web_search")
        self.assertNotIn("tools", or_reqs[1][1])
        self.assertEqual(or_reqs[1][1]["plugins"], [{"id": "web", "max_results": 5}])

        # 4) Local provider returns None from web_search and cleanly falls back to DDG.
        cfg_local = {"model": {"provider": "local", "local": {"model": "llama3.2"}}, "web": {"enabled": True}}
        with mock.patch.object(fogg, "_ddg_search", return_value=["Tokyo is the capital of Japan."]), \
             mock.patch.object(fogg, "ask_text", return_value=("Tokyo.", {})):
            ans_loc, meta_loc = fogg.web_lookup(cfg_local, "capital of Japan")
        self.assertEqual(ans_loc, "Tokyo.")
        self.assertEqual(meta_loc.get("source"), "ddg")

    def test_voice_model_route_status_list_and_live_switch(self):
        prov_mod = fogg._providers()

        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src, \
                open(self.cfg_path, "w", encoding="utf-8") as dst:
            dst.write(src.read())

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}), \
             mock.patch.object(prov_mod.shutil, "which", side_effect=lambda cmd: "/usr/bin/claude" if cmd == "claude" else None), \
             mock.patch.object(prov_mod, "omarchy_agent_status", return_value=None):
            cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertIn("model", routes)
            self.assertEqual(routes["model"]["action"], "model")

            # Resolver handles spoken provider aliases, model-only aliases, combined inputs, custom IDs, and unknown names.
            r1 = prov_mod.resolve_provider_and_model(cfg, provider="Open AI", config_dir=self.cfg_dir)
            self.assertEqual((r1["ok"], r1["provider"]), (True, "openai"))
            r2 = prov_mod.resolve_provider_and_model(cfg, model="Opus 5.5", config_dir=self.cfg_dir)
            self.assertEqual((r2["ok"], r2["provider"], r2["model"]), (True, "claude", "opus"))
            r3 = prov_mod.resolve_provider_and_model(cfg, model="sonnet", config_dir=self.cfg_dir)
            self.assertEqual((r3["ok"], r3["provider"], r3["model"]), (True, "claude", "sonnet"))
            r4 = prov_mod.resolve_provider_and_model(cfg, provider="openai gpt-4.1", config_dir=self.cfg_dir)
            self.assertEqual((r4["ok"], r4["provider"], r4["model"]), (True, "openai", "gpt-4.1"))
            r5 = prov_mod.resolve_provider_and_model(cfg, provider="gemini", model="gemini-2.5-pro-exp-03-25", config_dir=self.cfg_dir)
            self.assertEqual((r5["ok"], r5["provider"], r5["model"]), (True, "gemini", "gemini-2.5-pro-exp-03-25"))
            r6 = prov_mod.resolve_provider_and_model(cfg, provider="claude", model="claude-opus-4-5-20251101", config_dir=self.cfg_dir)
            self.assertEqual((r6["ok"], r6["provider"], r6["model"]), (True, "claude", "claude-opus-4-5-20251101"))
            r7 = prov_mod.resolve_provider_and_model(cfg, model="Neon", config_dir=self.cfg_dir)
            self.assertFalse(r7["ok"])
            self.assertEqual(r7["error"], "unknown")

            # 1) Status & list via voice route.
            cfg["voice"] = {"enabled": False}
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "status"})], {"model_ms": 10})):
                ev_status = fogg.handle(cfg, "what model are you using?")
            self.assertIn("Claude Code", ev_status["did"][0]["answer"])
            self.assertIn("opus", ev_status["did"][0]["answer"])

            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "list"})], {"model_ms": 10})):
                ev_list = fogg.handle(cfg, "list available providers")
            list_ans = ev_list["did"][0]["answer"]
            self.assertIn("Claude Code", list_ans)
            self.assertIn("Gemini", list_ans)
            self.assertIn("Local", list_ans)

            # 2) Dry run never modifies config.toml.
            dry_res = fogg.model_run(cfg, op="switch", model="sonnet", dry=True)
            self.assertIn("Would switch", dry_res["label"])
            self.assertEqual(fogg.provider_default_model(fogg.load_config(), "claude"), "opus")

            # 3) Live voice switch to Sonnet updates config.toml and confirms concisely.
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "model": "sonnet"})], {"model_ms": 10})):
                ev_sonnet = fogg.handle(cfg, "switch to sonnet")
            self.assertTrue(ev_sonnet["did"][0].get("model_switched"))
            self.assertIn("Switched to Claude Code with sonnet", ev_sonnet["did"][0]["answer"])
            cfg2 = fogg.load_config()
            cfg2["voice"] = {"enabled": False}
            self.assertEqual(fogg.provider_of(cfg2), "claude")
            self.assertEqual(fogg.provider_default_model(cfg2, "claude"), "sonnet")

            # 4) Switching to a provider missing its API key refuses cleanly so voice control is never bricked.
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
                with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "provider": "gemini"})], {"model_ms": 10})):
                    ev_nokey = fogg.handle(cfg2, "switch to Gemini")
            self.assertFalse(ev_nokey["did"][0].get("model_switched"))
            self.assertIn("no API key", ev_nokey["did"][0]["answer"])
            self.assertEqual(fogg.provider_of(fogg.load_config()), "claude")

            # 5) Once API key is set, switching to Gemini 2.5 Pro updates config.toml live.
            fogg.set_provider_api_key("gemini", "AIzaSyVoiceSwitchTestKey123456")
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "model": "Gemini 2.5 Pro"})], {"model_ms": 10})):
                ev_gem = fogg.handle(cfg2, "switch to Gemini 2.5 Pro")
            self.assertTrue(ev_gem["did"][0].get("model_switched"))
            self.assertIn("Switched to Gemini with gemini-2.5-pro", ev_gem["did"][0]["answer"])
            cfg3 = fogg.load_config()
            cfg3["voice"] = {"enabled": False}
            self.assertEqual(fogg.provider_of(cfg3), "gemini")
            self.assertEqual(fogg.provider_default_model(cfg3, "gemini"), "gemini-2.5-pro")

            # 6) Switching back by spoken model alias "Opus 5.5" switches back to Claude Code + opus.
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "model": "Opus 5.5"})], {"model_ms": 10})):
                ev_opus = fogg.handle(cfg3, "use Opus 5.5")
            self.assertTrue(ev_opus["did"][0].get("model_switched"))
            cfg4 = fogg.load_config()
            cfg4["voice"] = {"enabled": False}
            self.assertEqual(fogg.provider_of(cfg4), "claude")
            self.assertEqual(fogg.provider_default_model(cfg4, "claude"), "opus")

            # 7) Unknown provider/model like "Neon" keeps active config intact and lists available providers.
            with mock.patch.object(fogg, "decide", return_value=([("model", {"op": "switch", "provider": "Neon"})], {"model_ms": 10})):
                ev_unk = fogg.handle(cfg4, "switch to Neon")
            self.assertFalse(ev_unk["did"][0].get("model_switched"))
            self.assertIn("Neon", ev_unk["did"][0]["answer"])
            self.assertIn("Claude Code", ev_unk["did"][0]["answer"])
            self.assertEqual(fogg.provider_of(fogg.load_config()), "claude")

    def test_voice_model_switch_gemini_uses_ready_antigravity_without_api_key(self):
        import contextlib
        import io
        prov_mod = fogg._providers()

        with open(os.path.join(HERE, "config.toml"), encoding="utf-8") as src, \
                open(self.cfg_path, "w", encoding="utf-8") as dst:
            dst.write(src.read())

        def fake_which_all(cmd):
            return f"/usr/bin/{cmd}" if cmd in ("claude", "agy", "codex") else None

        def fake_omarchy_ready(pid, **_kw):
            if pid in ("claude", "antigravity", "codex"):
                return {"provider": pid, "ready": True, "needs_auth": False, "exhausted": False}
            return None

        clean_env = {
            "FOGG_CONFIG": self.cfg_path,
            "GEMINI_API_KEY": "",
            "GOOGLE_API_KEY": "",
            "OPENAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "",
        }
        with mock.patch.dict(os.environ, clean_env), \
             mock.patch.object(prov_mod.shutil, "which", side_effect=fake_which_all), \
             mock.patch.object(prov_mod, "omarchy_agent_status", side_effect=fake_omarchy_ready):
            # 1) Even when [model.antigravity] is set to "default" or "claude-opus-5-5",
            # asking for Gemini (router or harness) switches to Antigravity + gemini-4-neon with NO API key.
            fogg.update_config({("model.antigravity", "model"): "default"})
            cfg = fogg.load_config()
            cfg["voice"] = {"enabled": False}

            res_harness = fogg.model_run(cfg, op="switch", provider="gemini", target="harness")
            self.assertTrue(res_harness.get("model_switched"))
            self.assertEqual(res_harness.get("harness_provider"), "antigravity")
            self.assertEqual(res_harness.get("harness_model"), "gemini-4-neon")
            self.assertIn("Antigravity", res_harness["label"])
            self.assertNotIn("API key", res_harness["label"])
            hs = fogg.harness_settings(fogg.load_config())
            self.assertEqual((hs["provider"], hs["model"]), ("antigravity", "gemini-4-neon"))

            # Switching router by spoken model="gemini" when antigravity is on Claude Opus still selects gemini-4-neon.
            fogg.update_config({("model.antigravity", "model"): "claude-opus-5-5"})
            cfg_cl = fogg.load_config()
            res_router = fogg.model_run(cfg_cl, op="switch", model="gemini")
            self.assertTrue(res_router.get("model_switched"))
            self.assertEqual(res_router.get("model_provider"), "antigravity")
            self.assertEqual(res_router.get("model_name"), "gemini-4-neon")
            self.assertEqual(fogg.provider_of(fogg.load_config()), "antigravity")
            self.assertEqual(fogg.provider_default_model(fogg.load_config(), "antigravity"), "gemini-4-neon")

            # Preserves an already-configured Gemini model on Antigravity (e.g. gemini-4-carbon).
            fogg.update_config({("model", "provider"): "claude", ("model.antigravity", "model"): "gemini-4-carbon"})
            r_carbon = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="gemini", config_dir=self.cfg_dir)
            self.assertEqual((r_carbon["ok"], r_carbon["provider"], r_carbon["effective_model"]), (True, "antigravity", "gemini-4-carbon"))

            # Spoken Gemini 4 / Neon / Carbon variants also resolve directly to Antigravity.
            r_g4 = prov_mod.resolve_provider_and_model(fogg.load_config(), model="Gemini 4", config_dir=self.cfg_dir)
            self.assertEqual((r_g4["ok"], r_g4["provider"], r_g4["model"]), (True, "antigravity", "gemini-4-neon"))
            r_g4n = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="gemini", model="gemini-4-neon", config_dir=self.cfg_dir)
            self.assertEqual((r_g4n["ok"], r_g4n["provider"], r_g4n["model"]), (True, "antigravity", "gemini-4-neon"))
            r_g4c = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="gemini", model="gemini 4 carbon", config_dir=self.cfg_dir)
            self.assertEqual((r_g4c["ok"], r_g4c["provider"], r_g4c["model"]), (True, "antigravity", "gemini-4-carbon"))

            # Even if the router guessed a Gemini REST model name alongside provider="gemini" with no API key,
            # redirect cleanly to Antigravity's Gemini model instead of passing an invalid model or asking for an API key.
            r_guess = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="gemini", model="gemini-2.5-flash", config_dir=self.cfg_dir)
            self.assertEqual((r_guess["ok"], r_guess["provider"], r_guess["effective_model"]), (True, "antigravity", "gemini-4-carbon"))

            # 2) Same zero-key CLI redirect works for OpenAI -> Codex and Anthropic -> Claude Code when ready.
            r_oai = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="Open AI", config_dir=self.cfg_dir)
            self.assertEqual((r_oai["ok"], r_oai["provider"]), (True, "codex"))
            r_ant = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="anthropic", config_dir=self.cfg_dir)
            self.assertEqual((r_ant["ok"], r_ant["provider"]), (True, "claude"))

            # 3) Explicit "Gemini API" still targets the REST provider and mentions Antigravity as a zero-key option.
            res_api = fogg.model_run(fogg.load_config(), op="switch", provider="Gemini API")
            self.assertFalse(res_api.get("model_switched"))
            self.assertIn("no API key", res_api["label"])
            self.assertIn("Antigravity", res_api["label"])

            # Voice list labels Antigravity as Antigravity (Gemini) and REST provider as Gemini API.
            res_list = fogg.model_run(fogg.load_config(), op="list")
            self.assertIn("Antigravity (Gemini)", res_list["label"])
            self.assertIn("Gemini API", res_list["label"])

            # CLI `fogg model use gemini` still honors explicit provider ID but tips off Antigravity.
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(fogg.cmd_model(fogg.load_config(), ["use", "gemini"]), 0)
            self.assertIn("fogg model use antigravity", buf.getvalue())

            # 4) Once GEMINI_API_KEY is configured, explicit "gemini" uses the REST API while "gemini-4-neon" still routes to Antigravity.
            fogg.set_provider_api_key("gemini", "AIzaSyConfiguredKey1234567890")
            r_api_ok = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="gemini", config_dir=self.cfg_dir)
            self.assertEqual((r_api_ok["ok"], r_api_ok["provider"]), (True, "gemini"))
            r_neon_still_agy = prov_mod.resolve_provider_and_model(fogg.load_config(), provider="gemini", model="gemini-4-neon", config_dir=self.cfg_dir)
            self.assertEqual((r_neon_still_agy["ok"], r_neon_still_agy["provider"], r_neon_still_agy["model"]), (True, "antigravity", "gemini-4-neon"))
            fogg.set_provider_api_key("gemini", "")

        # 5) When agy is installed but needs sign-in, refuse cleanly with the `fogg model login antigravity` hint.
        def fake_omarchy_needs_auth(pid, **_kw):
            if pid == "antigravity":
                return {"provider": "antigravity", "ready": False, "needs_auth": True, "exhausted": False}
            return None

        with mock.patch.dict(os.environ, clean_env), \
             mock.patch.object(prov_mod.shutil, "which", side_effect=lambda cmd: "/usr/bin/agy" if cmd == "agy" else None), \
             mock.patch.object(prov_mod, "omarchy_agent_status", side_effect=fake_omarchy_needs_auth):
            fogg.update_config({("model", "provider"): "claude"})
            res_login = fogg.model_run(fogg.load_config(), op="switch", provider="gemini")
            self.assertFalse(res_login.get("model_switched"))
            self.assertIn("no API key", res_login["label"])
            self.assertIn("fogg model login antigravity", res_login["label"])

    def test_subscription_cli_providers_codex_opencode_antigravity(self):
        import contextlib
        import io
        import providers as fp

        # 1) Normalization, spoken aliases, and zero-API-key specs.
        for raw, expected in (
            ("codex", "codex"),
            ("codex-cli", "codex"),
            ("openai-codex", "codex"),
            ("opencode", "opencode"),
            ("open-code", "opencode"),
            ("agy", "antigravity"),
            ("antigravity", "antigravity"),
            ("google-antigravity", "antigravity"),
        ):
            self.assertEqual(fp.normalize_provider(raw), expected)

        for pid in ("claude", "codex", "opencode", "antigravity"):
            spec = fp.provider_spec(pid)
            self.assertTrue(spec.get("is_cli"))
            self.assertFalse(spec.get("needs_api_key"))
            self.assertFalse(spec.get("supports_endpoint"))

        cfg = fogg.load_config()
        self.assertEqual(fp.resolve_provider_and_model(cfg, "open code")["provider"], "opencode")
        self.assertEqual(fp.resolve_provider_and_model(cfg, "anti gravity")["provider"], "antigravity")
        self.assertEqual(fp.resolve_provider_and_model(cfg, "codex cli", "gpt 5.4")["effective_model"], "gpt-5.4")

        # 2) Fake executable CLI scripts verifying real subprocess invocation, JSON/JSONL parsing, and image passing.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log_file = os.path.join(tmp.name, "calls.log")

        def make_script(name, body):
            path = os.path.join(tmp.name, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\n" + body)
            os.chmod(path, 0o755)
            return path

        codex_bin = make_script("fake-codex", f"""
import json, sys
with open({log_file!r}, "a") as f:
    f.write("codex:" + " ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["login", "status"]:
    print("Logged in via ChatGPT")
    sys.exit(0)
_prompt = sys.stdin.read()
print(json.dumps({{"type": "item.completed", "item": {{"id": "1", "type": "agent_message", "text": '{{"route":"answer","args":{{"text":"Codex ready"}}}}'}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 12, "output_tokens": 8}}}}))
""")
        opencode_bin = make_script("fake-opencode", f"""
import json, sys
with open({log_file!r}, "a") as f:
    f.write("opencode:" + " ".join(sys.argv[1:]) + "\\n")
print(json.dumps({{"type": "text", "part": {{"text": "OpenCode "}}}}))
print(json.dumps({{"type": "text", "part": {{"text": "ready"}}}}))
print(json.dumps({{"type": "step_finish", "part": {{"tokens": {{"input": 10, "output": 5}}}}}}))
""")
        agy_bin = make_script("fake-agy", f"""
import json, sys
with open({log_file!r}, "a") as f:
    f.write("agy:" + " ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:2] == ["models"]:
    print("gemini-4-neon")
    sys.exit(0)
print(json.dumps({{"status": "SUCCESS", "response": "Antigravity ready", "usage": {{"input_tokens": 20, "output_tokens": 6}}}}))
""")
        agy_unauth_bin = make_script("fake-agy-unauth", """
import sys, time
if sys.argv[1:2] == ["models"]:
    print("Error: Please sign in to view available models.")
    sys.exit(1)
print("Authentication required. Please visit the URL to log in:", flush=True)
time.sleep(10)
""")

        test_cfg = {
            "model": {
                "timeout_s": 10,
                "codex": {"command": [codex_bin], "model": "gpt-5.4", "effort": "low"},
                "opencode": {"command": [opencode_bin], "model": "anthropic/claude-sonnet-4-5"},
                "antigravity": {"command": [agy_bin], "model": "gemini-4-neon", "effort": "low"},
            }
        }

        # Codex: route JSON, token usage, image attachment, check()
        deltas = []
        c_codex = fp.ModelClient(test_cfg, provider="codex")
        txt, facts = c_codex.ask_text(
            "sys", "check screen",
            images=[{"media_type": "image/png", "data": b"PNGDATA"}],
            on_delta=deltas.append,
        )
        self.assertIn("Codex ready", txt)
        self.assertEqual(facts.get("tokens"), [12, 8])
        self.assertEqual(deltas, [txt])
        ok, desc, _ = c_codex.check()
        self.assertTrue(ok)
        self.assertIn("Codex CLI", desc)

        # OpenCode: streaming text reconstruction + token usage + check()
        c_oc = fp.ModelClient(test_cfg, provider="opencode")
        txt_oc, facts_oc = c_oc.ask_text("sys", "hello")
        self.assertEqual(txt_oc, "OpenCode ready")
        self.assertEqual(facts_oc.get("tokens"), [10, 5])
        ok_oc, _, _ = c_oc.check()
        self.assertTrue(ok_oc)

        # Antigravity: JSON envelope + token usage + check()
        c_agy = fp.ModelClient(test_cfg, provider="antigravity")
        txt_agy, facts_agy = c_agy.ask_text("sys", "hello")
        self.assertEqual(txt_agy, "Antigravity ready")
        self.assertEqual(facts_agy.get("tokens"), [20, 6])
        ok_agy, _, _ = c_agy.check()
        self.assertTrue(ok_agy)

        # Antigravity unauthenticated: fails fast without waiting 10s, check() returns False
        unauth_cfg = {"model": {"timeout_s": 10, "antigravity": {"command": [agy_unauth_bin], "model": "default"}}}
        c_unauth = fp.ModelClient(unauth_cfg, provider="antigravity")
        ok_u, _, hint_u = c_unauth.check()
        self.assertFalse(ok_u)
        self.assertIn("agy", hint_u)
        with self.assertRaises(RuntimeError) as ctx_u:
            c_unauth.ask_text("sys", "hello")
        self.assertIn("not signed in", str(ctx_u.exception).lower())

        # Verify CLI invocations included expected flags (-i for codex image, --model for opencode, --output-format json for agy)
        with open(log_file, encoding="utf-8") as fh:
            logged = fh.read()
        self.assertIn("codex:exec", logged)
        self.assertIn(" -i ", logged)
        self.assertIn("opencode:run --format json --model anthropic/claude-sonnet-4-5", logged)
        self.assertIn("agy:-p ", logged)
        self.assertIn("--output-format json", logged)

        # 3) detect_ready_provider detects signed-in codex when claude is not signed in.
        with mock.patch.object(fogg, "claude_auth_status", return_value={"installed": False, "logged_in": False, "auth_method": "", "error": "missing"}):
            det_prov, det_detail = fogg.detect_ready_provider(test_cfg)
        self.assertEqual(det_prov, "codex")
        self.assertIn("Codex", det_detail)

        # 4) `fogg model key set` rejects subscription CLI providers cleanly.
        for cli_p in ("codex", "opencode", "antigravity"):
            with self.assertRaises(fogg.Problem):
                fogg.cmd_model(test_cfg, ["key", "set", cli_p, "sk-not-needed"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fogg.cmd_model(test_cfg, ["key", "status"]), 0)
        out = buf.getvalue()
        for cli_p in ("claude", "codex", "opencode", "antigravity"):
            self.assertNotIn(f"\n{cli_p}", "\n" + out)

    def test_speaking_info_and_kind_tagging(self):
        # Supports both tagged "{pid} {kind}\n{words}" and legacy "{pid}\n{words}".
        fogg.write("speaking", f"{os.getpid()} answer\nHello world.")
        self.assertTrue(fogg.speaking_now())
        self.assertEqual(fogg.speaking_kind(), "answer")
        self.assertEqual(fogg.speaking_words(), "Hello world.")

        fogg.write("speaking", f"{os.getpid()} recording\nExternal audio.")
        self.assertTrue(fogg.speaking_now())
        self.assertEqual(fogg.speaking_kind(), "recording")
        self.assertEqual(fogg.speaking_words(), "External audio.")

        fogg.write("speaking", f"{os.getpid()}\nLegacy text.")
        self.assertTrue(fogg.speaking_now())
        self.assertEqual(fogg.speaking_kind(), "")
        self.assertEqual(fogg.speaking_words(), "Legacy text.")
        fogg.remove("speaking")
        self.assertFalse(fogg.speaking_now())

    def test_barge_in_voice_route_and_cli(self):
        import shutil
        import tomllib
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg_path = os.path.join(tmp.name, "config.toml")
        shutil.copy2(os.path.join(HERE, "config.toml"), cfg_path)

        with mock.patch.dict(os.environ, {"FOGG_CONFIG": cfg_path}):
            cfg = fogg.load_config()
            routes = fogg.routes_of(cfg)
            self.assertIn("barge_in", routes)
            route = routes["barge_in"]

            # Status reports auto with AEC when echo-cancelled source is present.
            with mock.patch.object(fogg, "aec_device", return_value=fogg.AEC_SOURCE), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False):
                st = fogg.perform(cfg, route, {"state": "status"}, "is interruption on?")
                self.assertEqual(st["kind"], "answer")
                self.assertIn("auto with echo cancellation", st["answer"])

            # Status reports auto with headphones when no AEC is present but headphones are active.
            with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=True):
                st_hp = fogg.perform(cfg, route, {"state": "status"}, "is interruption on?")
                self.assertIn("auto with headphones", st_hp["answer"])

            # Status reports off when auto and neither AEC nor headphones are detected.
            with mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False):
                st_no_aec = fogg.perform(cfg, route, {"state": "status"}, "is barge-in on?")
                self.assertIn("no echo-cancelled mic", st_no_aec["answer"])

            # Dry-run does not modify config on disk or in memory.
            dry = fogg.perform(cfg, route, {"state": "off"}, "turn off interruption", dry=True)
            self.assertEqual(dry["answer"], "Would turn voice interruption off.")
            self.assertEqual(cfg["wake"]["barge_in"], "auto")

            # Turning off persists to disk and updates live cfg.
            res_off = fogg.perform(cfg, route, {"state": "off"}, "turn off barge-in")
            self.assertEqual(res_off["answer"], "Voice interruption turned off.")
            self.assertIs(cfg["wake"]["barge_in"], False)
            with open(cfg_path, "rb") as fh:
                self.assertIs(tomllib.load(fh)["wake"]["barge_in"], False)
            self.assertEqual(fogg.perform(cfg, route, {}, "barge-in status")["answer"], "Voice interruption is off.")

            # Toggle flips from off -> on (True).
            res_tog = fogg.perform(cfg, route, {"state": "toggle"}, "toggle interruption")
            self.assertEqual(res_tog["answer"], "Voice interruption turned on.")
            self.assertIs(cfg["wake"]["barge_in"], True)
            self.assertEqual(fogg.perform(cfg, route, {"state": "status"}, "status")["answer"], "Voice interruption is on.")

            # Auto mode persists cleanly.
            res_auto = fogg.perform(cfg, route, {"state": "auto"}, "set barge-in to auto")
            self.assertEqual(res_auto["answer"], "Voice interruption set to auto.")
            self.assertEqual(cfg["wake"]["barge_in"], "auto")

            # CLI `fogg wake barge-in off|status` works.
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                rc = fogg.cmd_wake(["barge-in", "off"], cfg)
            self.assertEqual(rc, 0)
            self.assertIn("Voice interruption turned off.", out.getvalue())
            self.assertIs(cfg["wake"]["barge_in"], False)

            # Invalid state raises Problem.
            with self.assertRaises(fogg.Problem):
                fogg.barge_in_run(cfg, state="bogus")

            # Full handle() turn executes voice command.
            with mock.patch.object(fogg, "RUN", tmp.name), \
                 mock.patch.object(fogg, "STATE_DIR", tmp.name), \
                 mock.patch.object(fogg, "decide", return_value=([("barge_in", {"state": "on"})], {"model_ms": 5})), \
                 mock.patch.object(fogg, "overlay"), \
                 mock.patch.object(fogg, "cue"), \
                 mock.patch.object(fogg, "voice_enabled", return_value=False):
                ev = fogg.handle(cfg, "let me interrupt you", facts={"wake": True}, window={"class": "foot", "title": "~"})
            self.assertEqual(ev["did"][0]["answer"], "Voice interruption turned on.")
            self.assertIs(cfg["wake"]["barge_in"], True)

    def test_cmd_listen_barge_in_over_talk_key_answer_echo_and_recording(self):
        # End-to-end offline simulation of barge-in inside cmd_listen():
        # 1) Talk-key answer playing (speaking kind='answer', turn=None): user speaks WITHOUT
        #    wake word ("What do you think?") -> hush='pause' then 'stop', overlay switches to
        #    listening + immediate partial, and handle() receives the interrupting utterance.
        # 2) Speaker echo over fogg's answer (stops immediately on pause, matches speaking words):
        #    rejected -> hush='go', handle() is NOT called.
        # 3) User speaks in silence AFTER pause, even repeating words from fogg's question
        #    ("switch to lowering") -> accepted -> hush='stop', handle() receives it.
        # 4) External `fogg speak` recording (speaking kind='recording'): speaking without wake
        #    word is rejected (hush='go'), while speaking with wake word ("Fogg, stop") stops it.
        # 5) barge_in=False ignores speech over fogg's voice completely (no hush written).
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir = os.path.join(tmp.name, "run")
        state_dir = os.path.join(tmp.name, "state")
        os.makedirs(run_dir)
        os.makedirs(state_dir)
        sock_path = os.path.join(run_dir, "overlay.sock")
        overlay_srv = FakeOverlayServer(sock_path)
        self.addCleanup(overlay_srv.close)

        def tone_frames(n_frames, amp):
            total = n_frames * fogg.FRAME
            return array.array(
                "h",
                (int(amp * math.sin(2 * math.pi * 800 * i / fogg.RATE)) for i in range(total)),
            ).tobytes()

        def run_scenario(cfg_wake, speaking_content, audio_bytes, transcripts, *, expect_clear_on_stop=True,
                         headphones=False, pending_confirm=False):
            hush_history = []
            handled = []
            orig_write = fogg.write

            def spy_write(name, text=""):
                if name == "hush":
                    hush_history.append(str(text))
                    if str(text) == "stop" and expect_clear_on_stop:
                        # Simulate the speaking process exiting promptly on hush=stop.
                        fogg.remove("speaking")
                return orig_write(name, text)

            it = iter(transcripts)

            def fake_whisper(w, pcm, timeout=30):
                return next(it, "")

            def fake_handle(cfg, text, **kwargs):
                handled.append(text)
                return {"heard": text, "spoken": False, "did": [{"route": "answer", "args": {"text": "Ok."}}]}

            fake_source = mock.MagicMock()
            fake_source.stdout = io.BytesIO(audio_bytes)
            fake_source.poll.return_value = None

            cfg = {
                "wake": {
                    "words": ["fogg", "fog"],
                    "device": fogg.AEC_SOURCE,
                    "loudness": 2.0,
                    "min_level": 0.0003,
                    "check_s": 0.65,
                    "pause_s": 0.3,
                    "unfinished_s": 0.0,
                    "converse_s": 0,
                    "ask_s": 0,
                    "barge_in": "auto",
                    "barge_x": 1.8,
                    "url": "http://127.0.0.1:1/inference",
                    **cfg_wake,
                },
                "subtitles": {"enabled": True, "max_chars": 280, "interval_ms": 500, "min_audio_ms": 500},
                "speech": {"stream": False},
                "overlay": {"show_heard": True, "done_ms": 300},
                "voice": {"enabled": False},
                "sounds": {"enabled": False},
                "audio": {"pause_other": False},
            }

            overlay_srv.messages.clear()
            with mock.patch.object(fogg, "RUN", run_dir), \
                 mock.patch.object(fogg, "STATE_DIR", state_dir), \
                 mock.patch.object(fogg, "SOCK", sock_path), \
                 mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:1/inference"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=headphones), \
                 mock.patch.object(fogg, "whisper_text", side_effect=fake_whisper), \
                 mock.patch.object(fogg, "handle", side_effect=fake_handle), \
                 mock.patch.object(fogg, "ready_brain", return_value=None), \
                 mock.patch.object(fogg, "audio_hold"), \
                 mock.patch.object(fogg, "audio_release"), \
                 mock.patch.object(fogg, "other_audio_playing", return_value=False), \
                 mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
                 mock.patch.object(fogg, "write", side_effect=spy_write), \
                 mock.patch("subprocess.Popen", return_value=fake_source):
                if pending_confirm:
                    fogg.save_pending_confirmation(
                        cfg, [("lock", {})], "lock computer", {},
                        {"prompt": "Lock computer? Say yes to confirm.", "summary": "lock", "reason": "lock"},
                    )
                else:
                    fogg.clear_pending_confirmation()
                orig_write("speaking", speaking_content)
                orig_write("hush", "")
                fogg.remove("hush")
                rc = fogg.cmd_listen(cfg, [])
                fogg.clear_pending_confirmation()
                fogg.remove("speaking")
                fogg.remove("hush")
            time.sleep(0.08)
            return rc, hush_history, handled, list(overlay_srv.messages)

        pid = os.getpid()

        # 1) Talk-key answer interrupted without wake word.
        audio_talk_key = (
            tone_frames(6, 2)      # quiet start -> detects speaking
            + tone_frames(18, 200) # user speaks "What do you think?" over TTS
            + tone_frames(20, 2)   # pause -> confirms barge-in & submits turn
        )
        rc, hushes, handled, msgs = run_scenario(
            {}, f"{pid} answer\nShould I fix it, switch to lowering, or remove auto-mute?",
            audio_talk_key, ["What do you think?", "What do you think?"],
        )
        self.assertEqual(rc, 1)  # EOF on fake mic
        self.assertEqual(hushes[:2], ["pause", "stop"])
        self.assertEqual(handled, ["What do you think?"])
        self.assertTrue(any(m.get("state") == "partial" and "What do you think?" in m.get("text", "") for m in msgs))

        # 2) Brief echo that stops immediately upon pause is rejected and resumes TTS (hush='go').
        audio_echo = (
            tone_frames(6, 2)
            + tone_frames(8, 200)  # triggers hush='pause' on frame 7, then stops immediately (echo gone)
            + tone_frames(18, 2)   # quiet after pause -> echo_of() rejects it
        )
        _, hushes_e, handled_e, _ = run_scenario(
            {}, f"{pid} answer\nThe quick brown fox jumps over the lazy dog.",
            audio_echo, ["quick brown fox jumps"],
        )
        self.assertEqual(hushes_e, ["pause", "go"])
        self.assertEqual(handled_e, [])

        # 3) User speaking continuously AFTER pause (loud_after_pause >= 4) repeating a phrase
        #    from fogg's question is accepted (NOT falsely rejected as echo).
        audio_repeat = (
            tone_frames(6, 2)
            + tone_frames(20, 200) # stays loud well past hush='pause' + 5 frames
            + tone_frames(20, 2)
        )
        _, hushes_r, handled_r, _ = run_scenario(
            {}, f"{pid} answer\nShould I fix it, switch to lowering, or remove auto-mute?",
            audio_repeat, ["switch to lowering", "switch to lowering"],
        )
        self.assertEqual(hushes_r[:2], ["pause", "stop"])
        self.assertEqual(handled_r, ["switch to lowering"])

        # 4) External recording requires wake word: without wake word -> hush='go'; with wake word -> hush='stop'.
        _, hushes_rec_no, handled_rec_no, _ = run_scenario(
            {}, f"{pid} recording\nExternal audio playing.",
            audio_talk_key, ["hello there"],
        )
        self.assertEqual(hushes_rec_no, ["pause", "go"])
        self.assertEqual(handled_rec_no, [])

        _, hushes_rec_yes, handled_rec_yes, _ = run_scenario(
            {}, f"{pid} recording\nExternal audio playing.",
            audio_talk_key, ["Fogg, stop that", "Fogg, stop that"],
        )
        self.assertEqual(hushes_rec_yes[:2], ["pause", "stop"])
        self.assertEqual(handled_rec_yes, ["stop that"])

        # 5) barge_in=False disables interruption cleanly.
        _, hushes_off, handled_off, _ = run_scenario(
            {"barge_in": False}, f"{pid} answer\nLong spoken answer.",
            audio_talk_key, ["What do you think?", "What do you think?"],
        )
        self.assertEqual(hushes_off, [])
        self.assertEqual(handled_off, [])

        # 6) Garbled AEC echo (non-matching Whisper output like "Park." / "My dog.")
        #    that stops as soon as fogg pauses playback is rejected as echo without
        #    triggering a self-interruption loop, raises the adaptive echo floor so
        #    a repeat echo at the same level doesn't even pause TTS again, and still
        #    lets a louder real speaker barge in cleanly.
        audio_garbled_echo_then_human = (
            tone_frames(6, 2)
            + tone_frames(8, 200)   # 1st echo burst -> pauses, vanishes immediately -> hush='go', learns echo floor
            + tone_frames(18, 2)
            + tone_frames(12, 200)  # 2nd echo burst at same level -> ignored completely (no pause!)
            + tone_frames(12, 2)
            + tone_frames(20, 500)  # real human louder than echo floor, keeps talking past pause -> hush='stop'
            + tone_frames(20, 2)
        )
        _, hushes_ge, handled_ge, _ = run_scenario(
            {}, f"{pid} answer\nBarge-in stops me whenever it hears speech or noise over my voice.",
            audio_garbled_echo_then_human,
            ["Stop that now.", "Stop that now."],
        )
        self.assertEqual(hushes_ge, ["pause", "go", "pause", "stop"])
        self.assertEqual(handled_ge, ["Stop that now."])

        # 7) Short reply finishing naturally while hushed from echo (loud_after_pause == 0)
        #    must NOT promote the captured echo into phase='awake' or trigger handle().
        orig_write = fogg.write
        hush_short = []
        handled_short = []
        short_frames = [0]

        def short_spy_write(name, text=""):
            if name == "hush":
                hush_short.append(str(text))
                if str(text) == "pause":
                    # Simulate short TTS clip finishing right after pause fires.
                    fogg.remove("speaking")
            return orig_write(name, text)

        audio_short_echo = (
            tone_frames(6, 2)
            + tone_frames(8, 200)   # triggers hush='pause', then speaking exits immediately
            + tone_frames(30, 2)    # quiet after TTS ends
        )
        fake_src_short = mock.MagicMock()
        fake_src_short.stdout = io.BytesIO(audio_short_echo)
        fake_src_short.poll.return_value = None
        cfg_short = {
            "wake": {
                "words": ["fogg", "fog"],
                "device": fogg.AEC_SOURCE,
                "loudness": 2.0,
                "min_level": 0.0003,
                "check_s": 0.65,
                "pause_s": 0.3,
                "unfinished_s": 0.0,
                "converse_s": 0,
                "ask_s": 0,
                "barge_in": "auto",
                "barge_x": 1.8,
                "url": "http://127.0.0.1:1/inference",
            },
            "subtitles": {"enabled": True, "max_chars": 280, "interval_ms": 500, "min_audio_ms": 500},
            "speech": {"stream": False},
            "overlay": {"show_heard": True, "done_ms": 300},
            "voice": {"enabled": False},
            "sounds": {"enabled": False},
            "audio": {"pause_other": False},
        }
        with mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "STATE_DIR", state_dir), \
             mock.patch.object(fogg, "SOCK", sock_path), \
             mock.patch.object(fogg, "wake_whisper_url", return_value="http://127.0.0.1:1/inference"), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False), \
             mock.patch.object(fogg, "whisper_text", return_value="All right."), \
             mock.patch.object(fogg, "handle", side_effect=lambda *a, **k: handled_short.append(a[1])), \
             mock.patch.object(fogg, "ready_brain", return_value=None), \
             mock.patch.object(fogg, "audio_hold"), \
             mock.patch.object(fogg, "audio_release"), \
             mock.patch.object(fogg, "other_audio_playing", return_value=False), \
             mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
             mock.patch.object(fogg, "write", side_effect=short_spy_write), \
             mock.patch("subprocess.Popen", return_value=fake_src_short):
            orig_write("speaking", f"{pid} answer\nAnytime.")
            fogg.remove("hush")
            fogg.cmd_listen(cfg_short, [])
            fogg.remove("speaking")
            fogg.remove("hush")
        self.assertEqual(hush_short, ["pause"])
        self.assertEqual(handled_short, [])

        # 8) On headphones without AEC, barge_in='auto' is active, triggers faster (~120 ms),
        #    accepts crisp short replies ("Yes") without dropping them as echo, and preserves
        #    Fogg's reply text in the listening overlay message.
        audio_short_hp = (
            tone_frames(6, 2)
            + tone_frames(6, 200)   # 180ms crisp "Yes" (ends during drain window)
            + tone_frames(20, 2)
        )
        _, hushes_hp, handled_hp, msgs_hp = run_scenario(
            {"device": "@DEFAULT_SOURCE@"},
            f"{pid} answer\nRun the second test?",
            audio_short_hp,
            ["Yes", "Yes"],
            headphones=True,
        )
        self.assertEqual(hushes_hp[:2], ["pause", "stop"])
        self.assertEqual(handled_hp, ["Yes"])
        self.assertTrue(any(
            m.get("state") == "listening" and m.get("text") == "Run the second test?" and m.get("kind") == "answer"
            for m in msgs_hp
        ))

        # 9) Over AEC speakers while a safety confirmation is pending, a crisp short "Yes"
        #    is rescued instead of dropped as echo, while garbled echo ("Park.") is still rejected.
        audio_short_confirm = (
            tone_frames(6, 2)
            + tone_frames(8, 200)   # 240ms crisp "Yes"
            + tone_frames(20, 2)
        )
        _, hushes_cy, handled_cy, _ = run_scenario(
            {}, f"{pid} answer\nLock computer? Say yes to confirm.",
            audio_short_confirm, ["Yes", "Yes"],
            headphones=False, pending_confirm=True,
        )
        self.assertEqual(hushes_cy[:2], ["pause", "stop"])
        self.assertEqual(handled_cy, ["Yes"])

        _, hushes_ce, handled_ce, _ = run_scenario(
            {}, f"{pid} answer\nLock computer? Say yes to confirm.",
            audio_short_confirm, ["Park."],
            headphones=False, pending_confirm=True,
        )
        self.assertEqual(hushes_ce, ["pause", "go"])
        self.assertEqual(handled_ce, [])

    def test_standalone_playback_barge_in_gating_echo_and_handoff(self):
        # Playback-only barge-in works when wake word is off (never while inactive),
        # rejects Fogg's own echo via silence-after-pause and echo_of(), and hands
        # real user speech straight into handle() with zero dropped audio.
        def tone_frames(n, amp, freq=1600.0):
            total = n * fogg.FRAME
            return array.array(
                "h",
                (int(amp * math.sin(2.0 * math.pi * freq * i / fogg.RATE)) for i in range(total)),
            ).tobytes()

        base_cfg = {
            "wake": {
                "enabled": False,
                "words": ["fogg", "fog"],
                "barge_in": "auto",
                "device": "auto",
                "loudness": 2.0,
                "min_level": 0.0003,
                "pause_s": 0.30,
                "unfinished_s": 0.90,
                "check_s": 0.36,
                "max_s": 10.0,
            },
            "speech": {"stream": False, "talkback": False},
            "subtitles": {"enabled": True, "url": "http://127.0.0.1:8179/inference"},
            "overlay": {"show_heard": True},
        }

        # 1) Gating checks: never active when wake listener is running, disabled, or speakers without AEC.
        with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "best_mic_device", return_value=fogg.AEC_SOURCE), \
             mock.patch.object(fogg, "output_is_headphones", return_value=False):
            with mock.patch.object(fogg, "listener_alive", return_value=True):
                self.assertFalse(fogg.can_playback_barge_in(base_cfg))
            with mock.patch.object(fogg, "listener_alive", return_value=False):
                self.assertTrue(fogg.can_playback_barge_in(base_cfg))
                off_cfg = {**base_cfg, "wake": {**base_cfg["wake"], "barge_in": False}}
                self.assertFalse(fogg.can_playback_barge_in(off_cfg))

        with mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
             mock.patch("shutil.which", return_value="/usr/bin/parec"), \
             mock.patch.object(fogg, "listener_alive", return_value=False), \
             mock.patch.object(fogg, "best_mic_device", return_value="@DEFAULT_SOURCE@"):
            with mock.patch.object(fogg, "output_is_headphones", return_value=False):
                self.assertFalse(fogg.can_playback_barge_in(base_cfg))
                on_cfg = {**base_cfg, "wake": {**base_cfg["wake"], "barge_in": True}}
                self.assertTrue(fogg.can_playback_barge_in(on_cfg))
            with mock.patch.object(fogg, "output_is_headphones", return_value=True):
                self.assertTrue(fogg.can_playback_barge_in(base_cfg))

        def make_fake_parec(pcm_bytes):
            proc = mock.MagicMock()
            proc.stdout = io.BytesIO(pcm_bytes)
            proc.poll.return_value = None
            return proc

        pid = os.getpid()

        # 2) Silence-after-pause echo gate: sound stops once hush='pause' cuts speakers -> hush='go', no barge-in.
        echo_bleed_audio = (
            tone_frames(8, 2)       # settle (6 frames AEC) + baseline
            + tone_frames(10, 220)  # loud speaker bleed triggers pause
            + tone_frames(18, 2)    # immediately quiet after pause -> classified as echo
        )
        hushes_echo = []
        orig_write = fogg.write

        def spy_echo(name, value=""):
            if name == "hush":
                hushes_echo.append(str(value))
            return orig_write(name, value)

        fake_echo_proc = make_fake_parec(echo_bleed_audio)
        fogg.clear_pending_playback_barge_in()
        try:
            with mock.patch.object(fogg, "listener_alive", return_value=False), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch.object(fogg, "best_mic_device", return_value=fogg.AEC_SOURCE), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False), \
                 mock.patch.object(fogg, "whisper_infer_url", return_value=""), \
                 mock.patch.object(fogg, "write", side_effect=spy_echo), \
                 mock.patch("subprocess.Popen", return_value=fake_echo_proc):
                orig_write("speaking", f"{pid} answer\nThe moon orbits the Earth every twenty seven days.")
                fogg.remove("hush")
                mon = fogg.start_playback_barge_in(base_cfg)
                self.assertIsNotNone(mon)
                mon._thread.join(timeout=2.0)
                mon.stop()
        finally:
            fogg.remove("speaking")
            fogg.remove("hush")
        self.assertEqual(hushes_echo, ["pause", "go"])
        self.assertFalse(fogg.has_pending_playback_barge_in())
        self.assertTrue(fake_echo_proc.terminate.called)

        # 3) echo_of() transcript gate: residual speech matching Fogg's own spoken words -> hush='go'.
        echo_words_audio = (
            tone_frames(8, 2)       # 6 settle + 2 quiet in `over`
            + tone_frames(6, 220)   # 6 loud frames -> triggers pause right at end of this slice
            + tone_frames(4, 150)   # drain window (hush_frames 1..4)
            + tone_frames(2, 160)   # 2 frames loud_after_pause (passes pause gate, < 4 so echo_of runs)
            + tone_frames(16, 2)    # quiet -> Whisper runs and matches speaking_words()
        )
        hushes_txt_echo = []

        def spy_txt_echo(name, value=""):
            if name == "hush":
                hushes_txt_echo.append(str(value))
            return orig_write(name, value)

        fake_txt_proc = make_fake_parec(echo_words_audio)
        fogg.clear_pending_playback_barge_in()
        try:
            with mock.patch.object(fogg, "listener_alive", return_value=False), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch.object(fogg, "best_mic_device", return_value=fogg.AEC_SOURCE), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False), \
                 mock.patch.object(fogg, "other_audio_playing", return_value=False), \
                 mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
                 mock.patch.object(fogg, "whisper_infer_url", return_value="the moon orbits the earth"), \
                 mock.patch.object(fogg, "write", side_effect=spy_txt_echo), \
                 mock.patch("subprocess.Popen", return_value=fake_txt_proc):
                orig_write("speaking", f"{pid} answer\nThe moon orbits the Earth every twenty seven days.")
                fogg.remove("hush")
                mon = fogg.start_playback_barge_in(base_cfg)
                self.assertIsNotNone(mon)
                mon._thread.join(timeout=2.0)
                mon.stop()
        finally:
            fogg.remove("speaking")
            fogg.remove("hush")
        self.assertEqual(hushes_txt_echo, ["pause", "go"])
        self.assertFalse(fogg.has_pending_playback_barge_in())

        # 4) Real user speech over Fogg's voice -> hush='pause', then 'stop', zero-drop handoff
        #    into run_playback_barge_in() -> handle() called with via='barge_in', then parec closed.
        real_barge_audio = (
            tone_frames(8, 2)       # settle + baseline
            + tone_frames(8, 240)   # user starts speaking -> pause
            + tone_frames(10, 240)  # user keeps speaking while Fogg is paused
            + tone_frames(20, 2)    # user finishes speaking
        )
        hushes_real = []
        handled_turns = []

        def spy_real(name, value=""):
            if name == "hush":
                hushes_real.append(str(value))
            return orig_write(name, value)

        def fake_handle(cfg_h, text, dry=False, facts=None, **kw):
            handled_turns.append((text, dict(facts or {})))
            return {"heard": text, "did": [{"route": "answer", "args": {"text": "Mars is the fourth planet."}}], "spoken": True}

        fake_real_proc = make_fake_parec(real_barge_audio)
        fogg.clear_pending_playback_barge_in()
        try:
            with mock.patch.object(fogg, "listener_alive", return_value=False), \
                 mock.patch.object(fogg, "subtitles_endpoint", return_value="http://127.0.0.1:8179/inference"), \
                 mock.patch("shutil.which", return_value="/usr/bin/parec"), \
                 mock.patch.object(fogg, "best_mic_device", return_value=fogg.AEC_SOURCE), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False), \
                 mock.patch.object(fogg, "other_audio_playing", return_value=False), \
                 mock.patch.object(fogg, "audio_will_resume_mpris", return_value=False), \
                 mock.patch.object(fogg, "whisper_infer_url", return_value="Wait, tell me about Mars"), \
                 mock.patch.object(fogg, "audio_hold"), \
                 mock.patch.object(fogg, "audio_release"), \
                 mock.patch.object(fogg, "ready_brain", return_value=None), \
                 mock.patch.object(fogg, "handle", side_effect=fake_handle), \
                 mock.patch.object(fogg, "write", side_effect=spy_real), \
                 mock.patch("subprocess.Popen", return_value=fake_real_proc):
                orig_write("speaking", f"{pid} answer\nThe moon orbits the Earth every twenty seven days.")
                fogg.remove("hush")
                mon = fogg.start_playback_barge_in(base_cfg)
                self.assertIsNotNone(mon)
                mon._thread.join(timeout=2.0)
                mon.stop(force=False)
                # Voice finished with hush='stop' -> clear speaking marker before handoff.
                fogg.remove("speaking")
                self.assertTrue(fogg.has_pending_playback_barge_in())
                self.assertFalse(fake_real_proc.terminate.called)
                ran = fogg.run_playback_barge_in(base_cfg)
        finally:
            fogg.remove("speaking")
            fogg.remove("hush")
            fogg.clear_pending_playback_barge_in()
        self.assertTrue(ran)
        self.assertEqual(hushes_real, ["pause", "stop"])
        self.assertEqual(len(handled_turns), 1)
        self.assertEqual(handled_turns[0][0], "Wait, tell me about Mars")
        self.assertEqual(handled_turns[0][1].get("via"), "barge_in")
        self.assertTrue(fake_real_proc.terminate.called)
        self.assertFalse(fogg.has_pending_playback_barge_in())

    def test_sink_looks_like_headphones_classification(self):
        self.assertFalse(fogg._sink_looks_like_headphones({
            "name": "alsa_output.pci-0000_30_00.6.analog-stereo",
            "description": "Ryzen HD Audio Controller Analog Stereo",
            "active_port": "analog-output-lineout",
            "properties": {"device.icon_name": "audio-card-analog"},
        }))
        self.assertFalse(fogg._sink_looks_like_headphones({
            "name": "alsa_output.pci-0000_10_00.1.hdmi-stereo",
            "description": "GA102 HDMI [LEN P27u-10]",
            "active_port": "hdmi-output-0",
            "properties": {"device.icon_name": "audio-card-analog"},
        }))
        self.assertTrue(fogg._sink_looks_like_headphones({
            "name": "alsa_output.pci-0000_30_00.6.analog-stereo",
            "description": "Ryzen HD Audio Controller Analog Stereo",
            "active_port": "analog-output-headphones",
            "properties": {"device.icon_name": "audio-card-analog"},
        }))
        self.assertTrue(fogg._sink_looks_like_headphones({
            "name": "bluez_output.AA_BB_CC.1",
            "description": "WH-1000XM5",
            "active_port": "headphone-output",
            "properties": {"device.form_factor": "headphone"},
        }))
        self.assertFalse(fogg._sink_looks_like_headphones({
            "name": "bluez_output.11_22_33.1",
            "description": "JBL Flip Speaker",
            "active_port": "speaker-output",
            "properties": {"device.form_factor": "speaker"},
        }))
        self.assertTrue(fogg._sink_looks_like_headphones({
            "name": "alsa_output.usb-HyperX_Cloud-00.analog-stereo",
            "description": "HyperX Cloud Headset",
            "active_port": "analog-output",
            "properties": {"device.form_factor": "headset"},
        }))


class TestScreenVision(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", lambda *a, **kw: None),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_vision_settings_geometry_clamping_and_scale(self):
        vs = fogg.vision_settings({})
        self.assertTrue(vs["enabled"])
        self.assertEqual(vs["default_scope"], "window")
        self.assertEqual(vs["format"], "jpeg")
        self.assertEqual(vs["quality"], 80)
        self.assertEqual(vs["max_dim"], 1568)

        self.assertEqual(fogg._normalize_vision_scope("focused"), "window")
        self.assertEqual(fogg._normalize_vision_scope("monitor"), "screen")
        self.assertEqual(fogg._normalize_vision_scope("desktop"), "all")
        self.assertEqual(fogg._normalize_vision_scope("", "screen"), "screen")

        # Scaled & rotated Hyprland monitors.
        mon0 = {"id": 0, "name": "HDMI-A-1", "width": 3840, "height": 2160,
                "x": 0, "y": 0, "scale": 1.6, "transform": 0, "focused": True}
        mon1 = {"id": 1, "name": "DP-1", "width": 2560, "height": 1440,
                "x": 2400, "y": 0, "scale": 1.0, "transform": 1, "focused": False}
        self.assertEqual(fogg._monitor_logical_rect(mon0), (0, 0, 2400, 1350, 1.6))
        self.assertEqual(fogg._monitor_logical_rect(mon1), (2400, 0, 1440, 2560, 1.0))

        # Floating window partially off-screen gets clamped to its monitor.
        clamped = fogg._clamp_rect_to_monitors(-40, 100, 1000, 700, [mon0, mon1], monitor_id=0)
        self.assertEqual(clamped, (0, 100, 960, 700, 1.6))
        # Completely off-screen window returns None.
        self.assertIsNone(fogg._clamp_rect_to_monitors(9000, 9000, 400, 300, [mon0]))

        # Small window skips downscaling; large 4K output downscales cleanly to max_dim.
        self.assertIsNone(fogg._vision_scale_factor(800, 1.6, 1568))
        self.assertAlmostEqual(fogg._vision_scale_factor(2400, 1.6, 1568), 0.653, places=3)

    def test_capture_screen_window_fallback_and_out_path(self):
        mon0 = {"id": 0, "name": "HDMI-A-1", "width": 3840, "height": 2160,
                "x": 0, "y": 0, "scale": 1.6, "transform": 0, "focused": True}
        win = {"class": "chromium", "title": "Docs", "address": "0x123",
               "at": [100, 120], "size": [1200, 800], "monitor": 0}
        seen_argvs = []

        def fake_run(argv, capture_output=False, timeout=None, **kw):
            seen_argvs.append(list(argv))
            res = mock.Mock(returncode=0, stdout=b"\xff\xd8\xffFAKEJPG", stderr=b"")
            if argv[-1] != "-":
                with open(argv[-1], "wb") as f:
                    f.write(b"\xff\xd8\xffFILEJPG")
                res.stdout = b""
            return res

        with mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "_hypr_active_window", return_value=win), \
             mock.patch.object(fogg, "_hypr_monitors", return_value=[mon0]), \
             mock.patch("subprocess.run", side_effect=fake_run):
            cap = fogg.capture_screen({}, scope="window")
        self.assertEqual(cap["scope"], "window")
        self.assertEqual(cap["media_type"], "image/jpeg")
        self.assertEqual(cap["data"], b"\xff\xd8\xffFAKEJPG")
        self.assertIn("-g", seen_argvs[0])
        self.assertIn("100,120 1200x800", seen_argvs[0])
        self.assertEqual(seen_argvs[0][-1], "-")

        # If grim -g fails on window, capture_screen falls back to focused monitor (-o).
        calls = []

        def fail_window_then_ok(argv, **kw):
            calls.append(list(argv))
            if "-g" in argv:
                return mock.Mock(returncode=1, stdout=b"", stderr=b"region outside output")
            return mock.Mock(returncode=0, stdout=b"\xff\xd8\xffMON", stderr=b"")

        with mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "_hypr_active_window", return_value=win), \
             mock.patch.object(fogg, "_hypr_monitors", return_value=[mon0]), \
             mock.patch("subprocess.run", side_effect=fail_window_then_ok):
            cap2 = fogg.capture_screen({}, scope="window")
        self.assertEqual(cap2["scope"], "screen")
        self.assertEqual(cap2["data"], b"\xff\xd8\xffMON")
        self.assertEqual(len(calls), 2)
        self.assertIn("-o", calls[1])
        self.assertIn("HDMI-A-1", calls[1])

        # Saving to out_path writes the file and returns its path.
        out_file = os.path.join(self.tmp.name, "shot.jpg")
        with mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "_hypr_active_window", return_value={}), \
             mock.patch.object(fogg, "_hypr_monitors", return_value=[mon0]), \
             mock.patch("subprocess.run", side_effect=fake_run):
            cap3 = fogg.capture_screen({}, scope="all", out_path=out_file)
        self.assertEqual(cap3["scope"], "all")
        self.assertEqual(cap3["path"], out_file)
        self.assertEqual(cap3["data"], b"\xff\xd8\xffFILEJPG")

        # Missing grim raises a clean Problem.
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(fogg.Problem):
                fogg.capture_screen({})

    def test_claude_and_openai_multimodal_image_payloads(self):
        import base64

        # 1) Claude stream-json sends base64 image block before text block.
        script = os.path.join(self.tmp.name, "fake_claude_vision.py")
        captured_in = os.path.join(self.tmp.name, "claude_in.json")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "line = sys.stdin.readline()\n"
                f"open({captured_in!r}, 'w', encoding='utf-8').write(line)\n"
                "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
                "'delta': {'type': 'text_delta', 'text': 'It shows a build error.'}}}), flush=True)\n"
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "'result': 'It shows a build error.', 'usage': {'input_tokens': 120, 'output_tokens': 6}}), flush=True)\n"
            )
        os.chmod(script, 0o755)
        cfg_claude = {
            "model": {"provider": "claude", "timeout_s": 10,
                      "claude": {"command": [script], "model": "opus", "effort": "low"}},
            "vision": {"enabled": True, "effort": "low"},
        }
        deltas = []
        cap = {"data": b"IMG_BYTES", "media_type": "image/jpeg", "scope": "window",
               "window": {"class": "foot", "title": "build"}}
        ans, _ = fogg.ask_vision(cfg_claude, cap, heard="what is this error?", on_delta=deltas.append)
        self.assertEqual(ans, "It shows a build error.")
        self.assertEqual("".join(deltas), "It shows a build error.")
        with open(captured_in, encoding="utf-8") as f:
            sent = json.loads(f.read())
        blocks = sent["message"]["content"]
        self.assertEqual(blocks[0]["type"], "image")
        self.assertEqual(blocks[0]["source"]["media_type"], "image/jpeg")
        self.assertEqual(blocks[0]["source"]["data"], base64.b64encode(b"IMG_BYTES").decode("ascii"))
        self.assertEqual(blocks[1]["type"], "text")
        self.assertIn("what is this error?", blocks[1]["text"])

        # 2) OpenAI-compatible provider sends image_url data URI in messages.
        posted = {}

        class FakeResp:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": "A terminal showing a syntax error."}}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 8},
                }).encode()

        def fake_urlopen(req, timeout=None):
            posted["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp()

        cfg_oai = {
            "model": {"provider": "openai", "openai": {"endpoint": "http://127.0.0.1:8080/v1", "model": "gpt-4o"}},
            "vision": {"enabled": True},
        }
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ans2, _ = fogg.ask_vision(cfg_oai, cap, heard="what is this?")
        self.assertEqual(ans2, "A terminal showing a syntax error.")
        user_content = posted["body"]["messages"][1]["content"]
        self.assertIsInstance(user_content, list)
        self.assertEqual(user_content[0]["type"], "text")
        self.assertEqual(user_content[1]["type"], "image_url")
        expected_uri = "data:image/jpeg;base64," + base64.b64encode(b"IMG_BYTES").decode("ascii")
        self.assertEqual(user_content[1]["image_url"]["url"], expected_uri)

    def test_handle_vision_route_records_followup_memory_dry_and_cli(self):
        cfg = {
            "voice": {"enabled": False},
            "vision": {"enabled": True, "default_scope": "window"},
            "route": [
                {"name": "vision", "action": "vision", "args": {
                    "scope": {"map": {"window": "window", "screen": "screen", "all": "all"}, "optional": True},
                    "question": {"optional": True},
                }},
            ],
        }
        fake_cap = {
            "data": b"\xff\xd8\xffTEST",
            "media_type": "image/jpeg",
            "format": "jpeg",
            "scope": "window",
            "window": {"class": "chromium", "title": "Chart"},
            "output": "HDMI-A-1",
            "geometry": "10,10 800x600",
            "bytes": 8,
            "capture_ms": 42,
            "path": "",
        }
        with mock.patch.object(fogg, "decide", return_value=([("vision", {"scope": "window", "question": "what is this error"})], {"model_ms": 40})), \
             mock.patch.object(fogg, "capture_screen", return_value=fake_cap) as m_cap, \
             mock.patch.object(fogg, "ask_vision", return_value=("Missing semicolon on line 12.", {})):
            event = fogg.handle(cfg, "what is this error", window={"class": "chromium", "title": "Chart"})
        m_cap.assert_called_once()
        self.assertEqual(event["did"][0]["route"], "vision")
        self.assertEqual(event["did"][0]["answer"], "Missing semicolon on line 12.")
        self.assertEqual(event["did"][0]["vision_scope"], "window")
        self.assertEqual(event["did"][0]["vision_ms"], 42)
        self.assertIn("Missing semicolon on line 12.", fogg.recent_exchanges(cfg))

        # Dry run never calls capture_screen.
        with mock.patch.object(fogg, "capture_screen") as m_cap_dry:
            res_dry = fogg.perform(cfg, cfg["route"][0], {"scope": "screen", "question": "what's here"},
                                   "what's here", dry=True)
        m_cap_dry.assert_not_called()
        self.assertIn("Would look at screen", res_dry["label"])

        # Disabled vision raises Problem.
        with self.assertRaises(fogg.Problem):
            fogg.perform({"vision": {"enabled": False}}, cfg["route"][0], {}, "what's this")

        # OpenAI harness `see_screen` tool uses capture_screen + ask_vision.
        with mock.patch.object(fogg, "capture_screen", return_value=fake_cap), \
             mock.patch.object(fogg, "ask_vision", return_value=("Terminal shows 404.", {})):
            tool_out = fogg._harness_openai_exec_tool(cfg, "see_screen", {"scope": "window", "question": "check"}, self.tmp.name)
        self.assertEqual(tool_out, "Terminal shows 404.")
        self.assertEqual(fogg._format_tool_progress("see_screen", {"scope": "screen"}), "Looking at screen…")

        # CLI `fogg vision status`, `ask -n`, and `capture`.
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), \
             mock.patch("shutil.which", return_value="/usr/bin/grim"), \
             mock.patch.object(fogg, "capture_screen", return_value={**fake_cap, "path": os.path.join(self.run_dir, "vision-capture.jpg")}):
            self.assertEqual(fogg.cmd_vision(cfg, ["status"]), 0)
            self.assertEqual(fogg.cmd_vision(cfg, ["ask", "-n", "--scope", "screen", "what", "is", "this"]), 0)
            self.assertEqual(fogg.cmd_vision(cfg, ["capture"]), 0)
        out_txt = buf.getvalue()
        self.assertIn("Screen vision: on", out_txt)
        self.assertIn("Would capture screen", out_txt)
        self.assertIn("vision-capture.jpg", out_txt)


class TestDesktopSkills(unittest.TestCase):
    """Offline tests for clipboard, web lookup, windows, watchers, device controls,
    personal notes, spoken timers, and vision-to-draft handoff."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        os.makedirs(self.cfg_dir)
        self.patchers = [
            mock.patch.object(fogg, "RUN", self.run_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "LOG", os.path.join(self.state_dir, "log.jsonl")),
            mock.patch.object(fogg, "overlay", lambda *a, **kw: None),
            mock.patch.object(fogg, "cue", lambda *a, **kw: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_clipboard_read_write_transform_and_cli(self):
        with mock.patch.object(fogg, "_wl_paste", side_effect=lambda primary=False: "highlighted text" if primary else "copied text"):
            txt, src = fogg.read_clipboard("auto", prefer_primary=True)
            self.assertEqual((txt, src), ("highlighted text", "selection"))
            txt2, src2 = fogg.read_clipboard("auto", prefer_primary=False)
            self.assertEqual((txt2, src2), ("copied text", "clipboard"))

        with mock.patch.object(fogg, "_wl_paste", side_effect=lambda primary=False: "only primary" if primary else ""):
            self.assertEqual(fogg.read_clipboard("auto"), ("only primary", "selection"))

        with mock.patch.object(fogg, "_wl_paste", return_value=""):
            with self.assertRaises(fogg.Problem):
                fogg.read_clipboard("auto")

        copied_vals = []
        typed_vals = []
        with mock.patch.object(fogg, "write_clipboard", side_effect=copied_vals.append), \
             mock.patch.object(fogg, "type_text", side_effect=lambda cfg, t, tgt=None: typed_vals.append(t)), \
             mock.patch.object(fogg, "read_clipboard", return_value=("teh quick brwon fox", "selection")), \
             mock.patch.object(fogg, "ask_text", return_value=("```text\nThe quick brown fox\n```", {})):
            r_lit = fogg.clipboard_run({}, mode="copy", text="hello world")
            self.assertEqual(r_lit["label"], "Copied")
            self.assertEqual(copied_vals[-1], "hello world")

            r_copy = fogg.clipboard_run({}, mode="copy", task="fix spelling")
            self.assertEqual(r_copy["copied"], "The quick brown fox")
            self.assertEqual(copied_vals[-1], "The quick brown fox")

            r_type = fogg.clipboard_run({}, mode="type", task="fix spelling")
            self.assertEqual(r_type["typed"], "The quick brown fox")
            self.assertEqual(typed_vals[-1], "The quick brown fox")

            r_read = fogg.clipboard_run({}, mode="read")
            self.assertEqual(r_read["answer"], "teh quick brwon fox")

        with mock.patch.object(fogg, "read_clipboard", return_value=("Bonjour le monde", "clipboard")), \
             mock.patch.object(fogg, "ask_text", return_value=("It means **Hello world**.", {})):
            r_ask = fogg.clipboard_run({}, mode="ask", task="translate to english")
            self.assertEqual(r_ask["answer"], "It means Hello world.")

        with mock.patch.object(fogg, "read_clipboard") as m_read:
            r_dry = fogg.clipboard_run({}, mode="ask", task="summarize", heard="summarize what I highlighted", dry=True)
        m_read.assert_not_called()
        self.assertIn("selection", r_dry["label"])

    def test_web_lookup_weather_claude_and_ddg_fallback(self):
        self.assertEqual(fogg._format_weather_text("Berlin  ·  Temp -4°C  ·  Wind ↗12km/h"),
                         "Berlin, -4°C, wind 12 km/h.")
        self.assertTrue(fogg._looks_like_weather("what is the weather?"))
        self.assertFalse(fogg._looks_like_weather("what is the weekly forecast?"))

        deltas = []
        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/share/omarchy/bin/{c}"), \
             mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="Berlin\n")), \
             mock.patch.object(fogg, "_open_meteo_weather", return_value="Berlin: overcast, 5°C, wind 10 km/h."):
            ans, meta = fogg.web_lookup({}, "what's the weather?", on_delta=deltas.append)
        self.assertEqual(ans, "Berlin: overcast, 5°C, wind 10 km/h.")
        self.assertEqual(meta["source"], "weather")
        self.assertEqual(deltas, ["Berlin: overcast, 5°C, wind 10 km/h."])

        raw = "Bitcoin is around $95,000.\n\nSources:\n- [CoinGecko](https://coingecko.com)"
        self.assertEqual(fogg._clean_web_spoken(raw), "Bitcoin is around $95,000.")
        cited = "Bitcoin is around $95,000 ([coingecko.com](https://coingecko.com/btc))."
        self.assertEqual(fogg._clean_web_spoken(cited), "Bitcoin is around $95,000.")

        script = os.path.join(self.tmp.name, "fake_claude_web.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "assert 'WebSearch,WebFetch' in sys.argv\n"
                "assert '--allowed-tools' in sys.argv\n"
                "assert 'dontAsk' in sys.argv\n"
                "assert 'bypassPermissions' not in sys.argv\n"
                "assert '--allow-dangerously-skip-permissions' not in sys.argv\n"
                "print(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta', "
                "'delta': {'type': 'text_delta', 'text': 'Python 3.14 is the latest release.'}}}), flush=True)\n"
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "'result': 'Python 3.14 is the latest release.\\n\\nSources:\\n- [Python](https://python.org)'}), flush=True)\n"
            )
        os.chmod(script, 0o755)
        cfg_claude = {
            "model": {"provider": "claude", "claude": {"command": [script]}},
            "web": {"enabled": True, "model": "haiku", "timeout_s": 10},
        }
        streamed = []
        ans2, meta2 = fogg.web_lookup(cfg_claude, "latest python version", on_delta=streamed.append)
        self.assertEqual(ans2, "Python 3.14 is the latest release.")
        self.assertEqual(meta2["source"], "claude_web")
        self.assertEqual("".join(streamed), "Python 3.14 is the latest release.")

        cfg_oai = {"model": {"provider": "openai", "openai": {"model": "local"}}, "web": {"enabled": True}}
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False), \
             mock.patch.object(fogg, "_ddg_search", return_value=["Mars has two moons: Phobos and Deimos."]), \
             mock.patch.object(fogg, "ask_text", return_value=("Mars has two moons.", {})):
            ans3, meta3 = fogg.web_lookup(cfg_oai, "how many moons does mars have")
        self.assertEqual(ans3, "Mars has two moons.")
        self.assertEqual(meta3["source"], "ddg")

    def test_windows_matching_focus_move_list_close_and_safety(self):
        clients = [
            {"address": "0x1", "class": "foot", "title": "user@desktop:~", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 2, "mapped": True},
            {"address": "0x2", "class": "chromium", "title": "What Goes On - YouTube - Chromium", "workspace": {"id": 2, "name": "2"}, "focusHistoryID": 1, "mapped": True},
            {"address": "0x3", "class": "com.t3tools.T3Code", "title": "fogg / Thread", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 0, "mapped": True},
        ]
        self.assertEqual(fogg.find_window(clients, "t3 code")["address"], "0x3")
        self.assertEqual(fogg.find_window(clients, "youtube")["address"], "0x2")
        self.assertEqual(fogg.find_window(clients, "terminal")["address"], "0x1")

        dispatches = []
        with mock.patch.object(fogg, "_hypr_clients", return_value=clients), \
             mock.patch.object(fogg, "_hypr_dispatch", side_effect=lambda cmd, fallback=None: (dispatches.append(cmd), True)[1]), \
             mock.patch.object(fogg, "focused_window", return_value={"address": "0x3"}):
            r_list = fogg.windows_run({}, op="list", query="youtube")
            self.assertIn("workspace 2", r_list["answer"])
            r_all = fogg.windows_run({}, op="list")
            self.assertIn("3 open windows", r_all["answer"])
            r_focus = fogg.windows_run({}, op="focus", query="youtube")
            self.assertEqual(r_focus["window_address"], "0x2")
            self.assertTrue(any("0x2" in str(d) for d in dispatches))
            r_move = fogg.windows_run({}, op="move", workspace=4, silent=True)
            self.assertEqual(r_move["label"], "Moved to workspace 4")
            self.assertIn("o.workspaces.move_window(4, false)", dispatches)
            r_close = fogg.windows_run({}, op="close", query="foot")
            self.assertEqual(r_close["window_address"], "0x1")

        risk = fogg.classify_risky_action({}, {"name": "windows", "action": "windows"},
                                          {"op": "close", "query": "Chromium"}, "close chromium")
        self.assertIsNotNone(risk)
        self.assertIn("Close Chromium", risk["prompt"])

    def test_watchers_start_evaluate_list_and_cancel(self):
        self.assertEqual(fogg._parse_host_port("3000"), ("127.0.0.1", 3000))
        self.assertEqual(fogg._parse_host_port("localhost:8080"), ("localhost", 8080))

        with mock.patch.object(fogg, "_tcp_open", return_value=True):
            met, msg = fogg._watcher_condition_met({"kind": "port", "host": "127.0.0.1", "port": 3000, "when": "up"}, {})
            self.assertTrue(met)
            self.assertIn("3000 is up", msg)

        target_file = os.path.join(self.tmp.name, "download.bin")
        met0, _ = fogg._watcher_condition_met({"kind": "file", "target": target_file, "when": "exists", "label": "download.bin"}, {})
        self.assertFalse(met0)
        with open(target_file, "wb") as f:
            f.write(b"done")
        met1, msg1 = fogg._watcher_condition_met({"kind": "file", "target": target_file, "when": "exists", "label": "download.bin"}, {})
        self.assertTrue(met1)
        self.assertIn("download.bin", msg1)

        with mock.patch.object(fogg, "_pid_alive", return_value=False):
            met2, msg2 = fogg._watcher_condition_met({"kind": "process", "pids": [99999], "when": "exit", "label": "cargo"}, {})
            self.assertTrue(met2)
            self.assertEqual(msg2, "cargo finished.")

        fake_proc = mock.Mock(pid=424242)
        with mock.patch.object(fogg, "_find_matching_pids", return_value=[12345]), \
             mock.patch.object(fogg, "spawn", return_value=fake_proc), \
             mock.patch.object(fogg, "_pid_alive", side_effect=lambda p: p == 424242), \
             mock.patch("os.kill") as m_kill:
            r_start = fogg.watch_run({}, op="start", kind="process", target="cargo")
            self.assertIn("Watching cargo", r_start["answer"])
            r_list = fogg.watch_run({}, op="list")
            self.assertIn("cargo", r_list["answer"])
            r_cancel = fogg.watch_run({}, op="cancel", target="cargo")
            self.assertIn("Stopped watching cargo", r_cancel["answer"])
            m_kill.assert_called_once()

    def test_device_controls_audio_mic_brightness_dnd_bluetooth(self):
        sinks = [
            {"index": "61", "name": "alsa_hdmi", "description": "HDMI Monitor Audio", "ports": ["HDMI"], "default": False},
            {"index": "66", "name": "alsa_analog", "description": "Ryzen Analog Stereo", "ports": ["Headphones"], "default": True},
        ]
        self.assertEqual(fogg._match_audio_sink(sinks, "hdmi")["name"], "alsa_hdmi")
        self.assertEqual(fogg._match_audio_sink(sinks, "headphones")["name"], "alsa_analog")

        bt_devs = [{"mac": "11:22:33:44:55:66", "name": "Keychron K2"}, {"mac": "AA:BB:CC:DD:EE:FF", "name": "Sony WH-1000XM5"}]
        self.assertEqual(fogg._match_bluetooth_device(bt_devs, "keychron")["mac"], "11:22:33:44:55:66")
        self.assertEqual(fogg._match_bluetooth_device(bt_devs, "sony")["mac"], "AA:BB:CC:DD:EE:FF")

        ran = []

        def fake_run(argv, **kw):
            ran.append(list(argv))
            if argv[:2] == ["omarchy-shell", "notifications"] and argv[2] == "isDnd":
                return mock.Mock(returncode=0, stdout="on\n", stderr="")
            if argv[:2] == ["wpctl", "get-volume"]:
                return mock.Mock(returncode=0, stdout="Volume: 0.94 [MUTED]\n", stderr="")
            return mock.Mock(returncode=0, stdout="65%\n", stderr="")

        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), \
             mock.patch.object(fogg, "_list_audio_sinks", return_value=(sinks, "alsa_analog")), \
             mock.patch.object(fogg, "_list_bluetooth_devices", return_value=bt_devs), \
             mock.patch("subprocess.run", side_effect=fake_run):
            r1 = fogg.device_run({}, "audio_output", target="hdmi")
            self.assertIn("HDMI Monitor Audio", r1["label"])
            r2 = fogg.device_run({}, "mic", action="mute")
            self.assertEqual(r2["label"], "Mic muted")
            r3 = fogg.device_run({}, "brightness", action="down", target="15")
            self.assertEqual(r3["label"], "Brightness · 15%-")
            r4 = fogg.device_run({}, "dnd", action="on")
            self.assertEqual(r4["label"], "Do not disturb on")
            r5 = fogg.device_run({}, "dnd", action="status")
            self.assertEqual(r5["answer"], "Do not disturb is on.")
            r6 = fogg.device_run({}, "bluetooth", action="connect", target="keychron")
            self.assertIn("Connected Keychron K2", r6["label"])

        self.assertTrue(any(c[:2] == ["omarchy-audio-output-set-default", "61"] for c in ran))
        self.assertTrue(any(c == ["omarchy-brightness-display", "15%-"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "notifications", "setDnd", "on"] for c in ran))
        self.assertTrue(any(c == ["omarchy-bluetooth-device", "connect", "11:22:33:44:55:66"] for c in ran))

    def test_system_wide_ui_reflection_osd_panels_and_prompts(self):
        ran = []
        spawned = []

        def fake_run(argv, **kw):
            ran.append(list(argv))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), \
             mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(fogg, "spawn", side_effect=lambda argv, **kw: spawned.append(list(argv))):
            # Mic mute/unmute & Bluetooth power reflect via OSD + top-bar indicator refresh.
            fogg.device_run({}, "mic", action="mute")
            fogg.device_run({}, "bluetooth", action="off")
            # Opening live desktop panels & fogg Settings pages by voice.
            p_aud = fogg.device_run({}, "audio_output", action="panel")
            self.assertEqual(p_aud["label"], "Audio panel")
            p_net = fogg.device_run({}, "network", action="panel")
            self.assertEqual(p_net["label"], "Network panel")
            p_set = fogg.device_run({}, "settings", target="preferences")
            self.assertEqual(p_set["label"], "Fogg Settings · evolve")
            p_dry = fogg.device_run({}, "audio_output", action="panel", dry=True)
            self.assertIn("Would open audio panel", p_dry["label"])

        self.assertTrue(any(c[:3] == ["omarchy-osd", "-i", "microphone-muted"] for c in ran))
        self.assertTrue(any(c[:3] == ["omarchy-osd", "-i", "bluetooth"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "-q", "omarchy.indicators", "refresh"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "shell", "toggle", "omarchy.audio"] for c in ran))
        self.assertTrue(any(c == ["omarchy-shell", "shell", "toggle", "omarchy.network"] for c in ran))
        self.assertTrue(any(a[-3:] == ["settings", "--page", "evolve"] for a in spawned))

        # Auto-unmuting the default sink via verify_media_playback reflects in desktop OSD.
        osd_calls = []
        sink_states = iter([(0.40, True, "wpctl"), (0.40, False, "wpctl")])
        with mock.patch.object(fogg, "_default_sink_state", side_effect=lambda: next(sink_states)), \
             mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="")), \
             mock.patch.object(fogg, "_notify_system_ui", side_effect=lambda **kw: osd_calls.append(kw)):
            ok, fixes, issue = fogg._ensure_default_sink_audible()
        self.assertTrue(ok)
        self.assertEqual(issue, "")
        self.assertIn("unmuted default audio sink", fixes)
        self.assertEqual(len(osd_calls), 1)
        self.assertEqual(osd_calls[0]["icon"], "volume-medium")
        self.assertTrue(osd_calls[0]["refresh_indicators"])

        # System-wide UI-first principle is baked into the harness prompt (not repeated in every evolve prompt).
        self.assertIn("User-visible, adjustable changes (system-wide)", fogg.HARNESS_BASE_PROMPT)
        ev_prompt = fogg.build_evolve_prompt({}, "test upgrade", "test spoken")
        self.assertIn("test upgrade", ev_prompt)
        self.assertNotIn("## Instructions", ev_prompt)

    def test_notes_and_spoken_timers(self):
        r1 = fogg.notes_run({}, op="add", text="Staging IP is 10.0.0.42", tag="work")
        self.assertEqual(r1["answer"], "Noted.")
        fogg.notes_run({}, op="add", text="Buy coffee beans")
        r_find = fogg.notes_run({}, op="search", query="staging")
        self.assertEqual(r_find["answer"], "Staging IP is 10.0.0.42.")
        r_list = fogg.notes_run({}, op="list")
        self.assertIn("2 notes", r_list["answer"])
        r_del = fogg.notes_run({}, op="delete", query="coffee")
        self.assertEqual(r_del["answer"], "Deleted note.")
        r_clr = fogg.notes_run({}, op="clear")
        self.assertEqual(r_clr["answer"], "Cleared all notes.")
        self.assertEqual(fogg.notes_run({}, op="list")["answer"], "You have no saved notes.")

        self.assertEqual(fogg.parse_duration_s("30s"), 30)
        self.assertEqual(fogg.parse_duration_s("5 minutes"), 300)
        self.assertEqual(fogg.parse_duration_s("1h 15m"), 4500)
        self.assertEqual(fogg.parse_duration_s("half a minute"), 30)
        self.assertEqual(fogg.format_duration(90), "1 minute 30 seconds")
        with self.assertRaises(fogg.Problem):
            fogg.parse_duration_s("not a duration")

        fake_proc = mock.Mock(pid=515151)
        with mock.patch.object(fogg, "spawn", return_value=fake_proc), \
             mock.patch.object(fogg, "_pid_alive", side_effect=lambda p: p == 515151), \
             mock.patch("os.kill") as m_kill:
            t_start = fogg.timer_run({}, op="start", duration="5m", label="pasta")
            self.assertEqual(t_start["answer"], "Pasta timer set for 5 minutes.")
            t_stat = fogg.timer_run({}, op="status")
            self.assertIn("pasta:", t_stat["answer"])
            t_can = fogg.timer_run({}, op="cancel", label="pasta")
            self.assertEqual(t_can["answer"], "Cancelled pasta timer.")
            m_kill.assert_called_once()

    def test_vision_to_draft_copy_and_type_handoff(self):
        route = {
            "name": "vision",
            "action": "vision",
            "args": {
                "scope": {"map": {"window": "window", "screen": "screen", "all": "all"}, "optional": True},
                "question": {"optional": True},
                "output": {"map": {"answer": "answer", "copy": "copy", "type": "type"}, "optional": True},
            },
        }
        fake_cap = {
            "data": b"\xff\xd8\xffSHOT",
            "media_type": "image/jpeg",
            "format": "jpeg",
            "scope": "window",
            "window": {"class": "chromium", "title": "Email"},
            "output": "HDMI-A-1",
            "geometry": "0,0 800x600",
            "bytes": 8,
            "capture_ms": 20,
            "path": "",
        }
        copied, typed = [], []
        with mock.patch.object(fogg, "capture_screen", return_value=fake_cap), \
             mock.patch.object(fogg, "ask_text", return_value=("Sounds good, see you at 3.", {})), \
             mock.patch.object(fogg, "write_clipboard", side_effect=copied.append), \
             mock.patch.object(fogg, "type_text", side_effect=lambda cfg, t, tgt=None: typed.append(t)):
            r_copy = fogg.perform({}, route, {"question": "draft a reply", "output": "copy"}, "draft a reply and copy it")
            self.assertEqual(r_copy["label"], "Copied")
            self.assertEqual(r_copy["vision_output"], "copy")
            self.assertEqual(copied, ["Sounds good, see you at 3."])

            r_type = fogg.perform({}, route, {"question": "draft a reply", "output": "type"}, "type a reply to this")
            self.assertEqual(r_type["label"], "Typed")
            self.assertEqual(r_type["vision_output"], "type")
            self.assertEqual(typed, ["Sounds good, see you at 3."])

        with mock.patch.object(fogg, "capture_screen") as m_cap:
            r_dry = fogg.perform({}, route, {"question": "reply", "output": "copy"}, "draft and copy", dry=True)
        m_cap.assert_not_called()
        self.assertIn("copy draft to clipboard", r_dry["label"])

    def test_followup_overlay_counts_down_inside_the_spark(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as f:
            frag = f.read()
        # Follow-up countdown lives inside the spark shader (60fps Nightfall), no external ring or 10Hz timer.
        self.assertNotIn("id: followupRing", qml)
        self.assertNotIn("id: followupTimer", qml)
        self.assertIn("root.followupProgress", qml)
        self.assertIn("readonly property bool followupCounting", qml)
        self.assertIn("property real wane", qml)
        self.assertIn("property real dusk", qml)
        self.assertIn("property real ask", qml)
        # Shader exposes wane, dusk, and ask uniforms before vec4 c1 (valid std140 layout).
        c1_pos = frag.index("vec4 c1;")
        for uniform_decl in ("float wane;", "float dusk;", "float ask;"):
            self.assertIn(uniform_decl, frag)
            self.assertLess(frag.index(uniform_decl), c1_pos)
        # Countdown seconds pill / text UI stays absent; bubble only shows when speech caption or said is present.
        self.assertNotIn("formatCountdown", qml)
        self.assertNotIn("id: followupRow", qml)
        self.assertNotIn("followupLabel", qml)
        self.assertIn("readonly property bool wanted: hasSpeech && root.phase !== \"idle\"", qml)
        self.assertIn("(root.caption.length > 0 || root.said.length > 0)", qml)

    def test_overlay_timeout_quiet_fade_out(self):
        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as f:
            qml = f.read()
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as f:
            spark_frag = f.read()
        with open(os.path.join(HERE, "fogg_core", "wake.py"), encoding="utf-8") as f:
            wake_src = f.read()
        with open(os.path.join(HERE, "fogg_core", "core.py"), encoding="utf-8") as f:
            core_src = f.read()
        with open(os.path.join(HERE, "fogg_core", "commands.py"), encoding="utf-8") as f:
            core_src += "\n" + f.read()

        # Minimal opacity fade only: no extra wisp shader or sunrise mist effect.
        self.assertFalse(os.path.exists(os.path.join(HERE, "overlay", "wisp.frag")))
        self.assertFalse(os.path.exists(os.path.join(HERE, "overlay", "wisp.frag.qsb")))
        self.assertNotIn("float mist;", spark_frag)
        self.assertNotIn("wisp.frag.qsb", qml)

        # SparkOverlay.qml drives a smooth 60fps fade-out for orb and bubble on timeout, skipping cancel,
        # and starts fading the orb smoothly at the 75% mark of the follow-up countdown so it finishes at 0.
        self.assertIn("property bool fadingOut:", qml)
        self.assertIn("property real fadeOut:", qml)
        self.assertIn("readonly property real fadeAlpha:", qml)
        self.assertIn("property real countdownFade:", qml)
        self.assertIn("readonly property real countdownAlpha:", qml)
        self.assertIn("(1 - root.followupProgress - 0.75) / 0.25", qml)
        self.assertIn("function beginFadeOut()", qml)
        self.assertIn("opacity: root.presence * root.fadeAlpha * root.snapAlpha * countdownAlpha", qml)
        self.assertIn("opacity: wanted ? 1 : (snapShowing ? root.snapBubbleAlpha : (fadeShowing ? root.fadeAlpha : 0))", qml)
        self.assertIn('m.reason === "timeout"', qml)
        self.assertIn('m.reason === "cancel"', qml)

        # Python wake timeout and explicit cancel tag idle transitions accordingly.
        self.assertIn('spark.send({"state": "idle", "reason": "timeout"})', wake_src)
        self.assertIn('overlay("idle", reason="cancel")', core_src)

    def test_silent_completion_helpers_and_delta_gate(self):
        self.assertTrue(fogg._is_silent_reply("[SILENT]"))
        self.assertTrue(fogg._is_silent_reply("  [silent]. "))
        self.assertTrue(fogg._is_silent_reply("<SILENT>"))
        self.assertTrue(fogg._is_silent_reply(""))
        self.assertFalse(fogg._is_silent_reply("Silent"))
        self.assertFalse(fogg._is_silent_reply("Done."))
        self.assertFalse(fogg._is_silent_reply("Opened Obsidian, but the vault was missing."))

        self.assertTrue(fogg._is_bare_ack_reply("Done."))
        self.assertTrue(fogg._is_bare_ack_reply("done"))
        self.assertTrue(fogg._is_bare_ack_reply("Opened!"))
        self.assertFalse(fogg._is_bare_ack_reply("Done, saved 3 notes."))
        self.assertFalse(fogg._is_bare_ack_reply(""))

        # Delta gate holds back [SILENT] completely and never emits.
        out_silent = []
        g1 = fogg._HarnessDeltaGate(out_silent.append)
        for tok in ("[", "SIL", "ENT", "]"):
            g1.feed(tok)
        self.assertEqual(out_silent, [])

        # Delta gate holds bare "Done." until explicitly flushed.
        out_done = []
        g2 = fogg._HarnessDeltaGate(out_done.append)
        for tok in ("Done", "."):
            g2.feed(tok)
        self.assertEqual(out_done, [])
        g2.flush()
        self.assertEqual("".join(out_done), "Done.")

        # Delta gate passes real answers through as soon as they diverge.
        out_real = []
        g3 = fogg._HarnessDeltaGate(out_real.append)
        for tok in ("Done", ", I also updated ", "two files."):
            g3.feed(tok)
        self.assertEqual("".join(out_real), "Done, I also updated two files.")

        # Visible window change detection.
        w1 = {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}}
        w2 = {"address": "0x2", "class": "md.obsidian.Obsidian", "workspace": 1, "addrs": {"0x1", "0x2"}}
        self.assertFalse(fogg._visible_window_changed(w1, dict(w1)))
        self.assertTrue(fogg._visible_window_changed(w1, w2))

    def test_harness_silent_completion_and_visible_window_safety_net(self):
        import http.server
        import sys
        # Fake Claude CLI that can return [SILENT] or bare "Done." depending on task.
        fake_claude = (
            "import json, sys\n"
            "prompt = json.loads(sys.stdin.readline())['message']['content'] if '--input-format' in sys.argv else sys.argv[-1]\n"
            "print(json.dumps({'type':'system','subtype':'init','session_id':'sid-vis'}), flush=True)\n"
            "print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash','input':{'command':'xdg-open obsidian://open'}}]}}), flush=True)\n"
            "if 'Task: OPEN_SILENT' in prompt:\n"
            "    for tok in ('[', 'SILENT', ']'):\n"
            "        print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':tok}}}), flush=True)\n"
            "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'[SILENT]','session_id':'sid-vis','num_turns':2}), flush=True)\n"
            "elif 'Task: OPEN_CAVEAT' in prompt:\n"
            "    msg = 'Opened the note, but it is read-only.'\n"
            "    for tok in ('Opened', ' the note, but it is read-only.'):\n"
            "        print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':tok}}}), flush=True)\n"
            "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':msg,'session_id':'sid-vis','num_turns':2}), flush=True)\n"
            "else:\n"
            "    for tok in ('Done', '.'):\n"
            "        print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta','delta':{'type':'text_delta','text':tok}}}), flush=True)\n"
            "    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'Done.','session_id':'sid-vis','num_turns':2}), flush=True)\n"
        )
        cfg = {
            "model": {"provider": "claude", "claude": {"command": [sys.executable, "-c", fake_claude]}},
            "harness": {"enabled": True, "cwd": self.tmp.name, "timeout_s": 15, "session_ttl_s": 600},
            "voice": {"enabled": False},
            "speech": {"stream_replies": True, "stream_clauses": True},
            "overlay": {"show_heard": True, "done_ms": 1300},
            "route": [{"name": "harness", "action": "harness", "args": {"task": "task", "new_session": {"map": {"yes": "yes", "no": "no"}, "optional": True}}}],
        }
        sys_p = fogg._harness_system_prompt(cfg)
        self.assertIn("[SILENT]", sys_p)
        self.assertIn("caveat", sys_p)
        self.assertIn("partial failure", sys_p)

        # 1) Explicit [SILENT] from Claude harness: no streaming text, no spoken reply, spark dismisses to idle.
        overlay_events = []
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "OPEN_SILENT note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue, \
             mock.patch.object(fogg, "_window_snapshot", return_value={"address": "0x1", "class": "t3", "workspace": 1, "addrs": {"0x1"}}):
            ev = fogg.handle(cfg, "open it", facts={"wake": True}, window={"class": "t3", "title": "fogg"})
        self.assertTrue(ev["did"][0].get("silent"))
        self.assertNotIn("answer", ev["did"][0])
        self.assertEqual(overlay_events[-1][0], "idle")
        self.assertFalse(any(st == "streaming" for st, _ in overlay_events))
        self.assertFalse(any(st == "done" for st, _ in overlay_events))
        m_cue.assert_not_called()

        # 2) Bare "Done." + visible window change: suppressed silently without flashing or speaking.
        overlay_events.clear()
        snaps = iter([
            {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}},
            {"address": "0x2", "class": "md.obsidian.Obsidian", "workspace": 1, "addrs": {"0x1", "0x2"}},
        ])
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "OPEN_OBS note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue2, \
             mock.patch.object(fogg, "_window_snapshot", side_effect=lambda: next(snaps)):
            ev2 = fogg.handle(cfg, "open it", facts={"wake": True}, window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertTrue(ev2["did"][0].get("silent"))
        self.assertEqual(overlay_events[-1][0], "idle")
        self.assertFalse(any(st in ("streaming", "done") for st, _ in overlay_events))
        m_cue2.assert_not_called()

        # 3) Bare "Done." with NO visible window change (background save): kept and delivered normally.
        overlay_events.clear()
        same_snap = {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}}
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "SAVE_BG note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue3, \
             mock.patch.object(fogg, "_window_snapshot", return_value=same_snap):
            ev3 = fogg.handle(cfg, "save this in obsidian", facts={"wake": True}, window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertFalse(ev3["did"][0].get("silent"))
        self.assertEqual(ev3["did"][0].get("answer"), "Done.")
        self.assertEqual(overlay_events[-1][0], "done")
        self.assertEqual(overlay_events[-1][1].get("text"), "Done.")
        m_cue3.assert_called_once()

        # 3b) Visible window change WITH a caveat/important detail: NOT suppressed — delivered normally.
        overlay_events.clear()
        snaps_cav = iter([
            {"address": "0x1", "class": "com.t3tools.T3Code", "workspace": 1, "addrs": {"0x1"}},
            {"address": "0x2", "class": "md.obsidian.Obsidian", "workspace": 1, "addrs": {"0x1", "0x2"}},
        ])
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("harness", {"task": "OPEN_CAVEAT note"})], {"model_ms": 10})), \
             mock.patch.object(fogg, "cue") as m_cue_cav, \
             mock.patch.object(fogg, "_window_snapshot", side_effect=lambda: next(snaps_cav)):
            ev_cav = fogg.handle(cfg, "open it", facts={"wake": True}, window={"class": "com.t3tools.T3Code", "title": "fogg"})
        self.assertFalse(ev_cav["did"][0].get("silent"))
        self.assertEqual(ev_cav["did"][0].get("answer"), "Opened the note, but it is read-only.")
        self.assertEqual(overlay_events[-1][0], "done")
        self.assertEqual(overlay_events[-1][1].get("text"), "Opened the note, but it is read-only.")
        m_cue_cav.assert_called_once()

        # 4) OpenAI harness {"silent": true} completes silently.
        replies = iter([
            json.dumps({"tool": "shell", "args": {"command": "true"}}),
            json.dumps({"silent": True}),
        ])

        class FakeOpenAISilent(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                out = json.dumps({"choices": [{"message": {"content": next(replies)}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAISilent)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        try:
            cfg_oai = {
                "model": {"provider": "openai", "openai": {"endpoint": f"http://127.0.0.1:{srv.server_address[1]}/v1", "model": "test"}},
                "harness": {"enabled": True, "cwd": self.tmp.name, "max_steps": 4},
            }
            res_oai = fogg.harness_run(cfg_oai, "open obsidian")
            self.assertTrue(res_oai["silent"])
            self.assertEqual(res_oai["answer"], "")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_visible_routes_dismiss_silently_and_skip_followup_window(self):
        import tomllib
        with open(os.path.join(HERE, "config.toml"), "rb") as fh:
            cfg = tomllib.load(fh)
        cfg["voice"] = {"enabled": False}

        # Visible/OSD-backed routes in config.toml are marked silent, while non-visible ones are not.
        routes = fogg.routes_of(cfg)
        for rname in ("open_app", "open_url", "web_search", "terminal", "workspace", "window", "type", "volume", "nightlight", "media"):
            self.assertTrue(routes[rname].get("silent"), f"expected {rname} to be silent")
        for rname in ("screenshot", "reminder", "notes", "timer", "answer"):
            self.assertFalse(routes[rname].get("silent"), f"expected {rname} NOT to be silent")

        # handle() on open_app dismisses immediately to idle with no done caption or cue.
        overlay_events = []
        fake_app = {"id": "obsidian.desktop", "name": "Obsidian", "wmclass": "obsidian"}
        with mock.patch.object(fogg, "overlay", side_effect=lambda st, **kw: overlay_events.append((st, kw))), \
             mock.patch.object(fogg, "decide", return_value=([("open_app", {"name": "Obsidian"})], {"model_ms": 5})), \
             mock.patch.object(fogg, "desktop_apps", return_value=[fake_app]), \
             mock.patch.object(fogg, "open_command", return_value=["uwsm-app", "--", "obsidian.desktop"]), \
             mock.patch.object(fogg, "run_command"), \
             mock.patch.object(fogg, "cue") as m_cue:
            ev_open = fogg.handle(cfg, "open obsidian", facts={"wake": True}, window={"class": "foot", "title": "~"})
        self.assertTrue(ev_open["did"][0].get("silent"))
        self.assertEqual(overlay_events[-1][0], "idle")
        self.assertFalse(any(st == "done" for st, _ in overlay_events))
        m_cue.assert_not_called()

        # followup_outcome classifies silent turns as "silent" with 0s window and clears stale followup.
        res_open = fogg.followup_outcome(cfg, ev_open)
        self.assertEqual(res_open["mode"], "silent")
        self.assertEqual(fogg.followup_window_s(cfg, res_open)[0], 0.0)

        ev_h_silent = {"heard": "open it", "did": [{"route": "harness", "args": {"task": "open note"}, "silent": True}]}
        res_hs = fogg.followup_outcome(cfg, ev_h_silent)
        self.assertEqual(res_hs["mode"], "silent")
        self.assertEqual(fogg.followup_window_s(cfg, res_hs)[0], 0.0)

        fogg.write("followup")
        with mock.patch.object(fogg, "listener_alive", return_value=True):
            self.assertFalse(fogg._handoff_followup_from_key(cfg, ev_h_silent))
        self.assertFalse(os.path.exists(fogg.path("followup")))

        # Non-visible harness reply still opens normal follow-up window.
        ev_h_ans = {"heard": "save note", "spoken": True,
                    "did": [{"route": "harness", "args": {"task": "save note"}, "answer": "Done."}]}
        res_ha = fogg.followup_outcome(cfg, ev_h_ans)
        self.assertEqual(res_ha["mode"], "answer")
        self.assertEqual(res_ha["text"], "Done.")
        self.assertEqual(fogg.followup_window_s(cfg, res_ha)[0], 10.0)


class OpusOptimizationTests(unittest.TestCase):
    def test_claude_cli_env_lean_defaults_and_overrides(self):
        env_st = fogg._claude_cli_env(single_turn=True, base_env={})
        self.assertEqual(env_st["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")
        self.assertEqual(env_st["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], "1")

        # Multi-step harness keeps repo CLAUDE.md and background tasks enabled.
        env_h = fogg._claude_cli_env(single_turn=False, base_env={})
        self.assertEqual(env_h["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        self.assertEqual(env_h["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertNotIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS", env_h)
        self.assertNotIn("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", env_h)

        # Explicit caller env overrides are preserved.
        env_ov = fogg._claude_cli_env(single_turn=True, base_env={"DISABLE_NON_ESSENTIAL_MODEL_CALLS": "0"})
        self.assertEqual(env_ov["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "0")

        # _harness_claude_env inherits common lean vars without disabling CLAUDE.md.
        with mock.patch.dict(os.environ, {}, clear=True):
            henv = fogg._harness_claude_env(60)
        self.assertEqual(henv["DISABLE_NON_ESSENTIAL_MODEL_CALLS"], "1")
        self.assertEqual(henv["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertNotIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS", henv)

    def test_desktop_apps_cache_and_mtime_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "applications")
            os.makedirs(app_dir)
            with open(os.path.join(app_dir, "alpha.desktop"), "w", encoding="utf-8") as fh:
                fh.write("[Desktop Entry]\nType=Application\nName=AlphaApp\n")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp, "XDG_DATA_DIRS": tmp}):
                fogg._DESKTOP_APPS_CACHE["key"] = None
                fogg._DESKTOP_APPS_CACHE["apps"] = None
                first = fogg.desktop_apps()
                self.assertEqual([a["name"] for a in first], ["AlphaApp"])
                # Second call hits cache without re-reading directory entries.
                with mock.patch("os.listdir", side_effect=AssertionError("should use cache")):
                    second = fogg.desktop_apps()
                self.assertEqual([a["name"] for a in second], ["AlphaApp"])
                # Adding a new .desktop file changes dir mtime and invalidates cache.
                new_path = os.path.join(app_dir, "beta.desktop")
                with open(new_path, "w", encoding="utf-8") as fh:
                    fh.write("[Desktop Entry]\nType=Application\nName=BetaApp\n")
                st = os.stat(app_dir)
                os.utime(app_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                third = fogg.desktop_apps()
                self.assertEqual([a["name"] for a in third], ["AlphaApp", "BetaApp"])


class TestModelFallbackAndCooldown(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_dir = os.path.join(self.tmp.name, "cfg")
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.cfg_dir, "config.toml")
        self.patchers = [
            mock.patch.object(fogg, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(fogg, "STATE_DIR", self.state_dir),
            mock.patch.object(fogg, "RUN", self.run_dir),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def _fake_json_resp(payload):
        raw = json.dumps(payload).encode("utf-8")

        class _R:
            headers = {"Content-Type": "application/json"}

            def read(self):
                return raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _R()

    def test_model_fallback_auto_and_cooldown_on_claude_limit(self):
        fogg.set_provider_api_key("gemini", "AIzaSyFallbackTestKey12345678")
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        cfg = {
            "model": {
                "provider": "claude",
                "claude": {"model": "opus", "effort": "low"},
                "gemini": {"model": "gemini-2.5-flash", "effort": "low"},
            }
        }
        claude_calls = []
        gemini_urls = []
        limit_msg = "You've hit your 5-hour limit · resets 2:50pm (Europe/Vilnius) · out of usage credits"

        class _FailingBrain:
            def __init__(self, _cfg, system_prompt=None):
                self.closed = False

            def ask(self, text, stop=None, on_delta=None, images=None):
                claude_calls.append(text)
                raise RuntimeError(limit_msg)

            def close(self, wait=False):
                self.closed = True

        def fake_urlopen(req, timeout=None):
            gemini_urls.append(req.full_url)
            return self._fake_json_resp({
                "candidates": [{"content": {"parts": [{"text": '{"route": "answer", "args": {"text": "Gurdjieff was a mystic and composer."}}'}]}}],
            })

        # Ensure auto-discovery only sees gemini (no accidental host codex/agy on PATH).
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _FailingBrain), \
             mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            # Turn 1: Claude hits 5-hour limit -> immediately falls back to Gemini.
            prewarmed = _FailingBrain(cfg)
            calls, facts = fogg.decide(cfg, routes, "Who is Gurdjieff?", {}, brain=prewarmed)
            self.assertTrue(prewarmed.closed)
            self.assertEqual(calls, [("answer", {"text": "Gurdjieff was a mystic and composer."})])
            self.assertEqual(facts.get("provider"), "gemini")
            self.assertEqual(facts.get("model"), "gemini-2.5-flash")
            self.assertEqual(facts.get("fallback_from"), "claude")
            self.assertIn("5-hour limit", facts.get("fallback_reason", ""))
            self.assertNotIn("model_error", facts)
            self.assertEqual(len(claude_calls), 1)
            self.assertIn("gemini-2.5-flash", gemini_urls[0])

            # Cooldown is persisted for Claude.
            cd = fogg.provider_cooldown("claude")
            self.assertIsNotNone(cd)
            self.assertEqual(cd["kind"], "quota")
            self.assertGreater(cd["remaining_s"], 300)

            # ready_brain() skips prewarming Claude while Claude is cooled down and Gemini is healthy.
            self.assertIsNone(fogg.ready_brain(cfg, routes))

            # Turn 2: skips rate-limited Claude completely (0 new calls) and goes straight to Gemini!
            calls2, facts2 = fogg.decide(cfg, routes, "Was he a composer?", {})
            self.assertEqual(calls2, [("answer", {"text": "Gurdjieff was a mystic and composer."})])
            self.assertEqual(len(claude_calls), 1)
            self.assertEqual(facts2.get("provider"), "gemini")
            self.assertEqual(facts2.get("fallback_from"), "claude")
            self.assertIn("5-hour limit", facts2.get("fallback_reason", ""))

        # After clearing cooldown, primary Claude is tried again and succeeds cleanly.
        fogg.clear_provider_cooldown("claude")
        self.assertIsNone(fogg.provider_cooldown("claude"))

        class _HealthyBrain:
            def __init__(self, _cfg, system_prompt=None):
                pass

            def ask(self, text, stop=None, on_delta=None, images=None):
                claude_calls.append("ok:" + text)
                return '{"route": "answer", "args": {"text": "Back on Claude."}}', {}

            def close(self, wait=False):
                pass

        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _HealthyBrain):
            calls3, facts3 = fogg.decide(cfg, routes, "Hello again", {})
        self.assertEqual(calls3, [("answer", {"text": "Back on Claude."})])
        self.assertNotIn("fallback_from", facts3)
        self.assertEqual(len(claude_calls), 2)

        # If ALL providers are on cooldown, primary is still retried so recovery works immediately.
        fogg.record_provider_cooldown("claude", limit_msg)
        fogg.record_provider_cooldown("gemini", "HTTP 429: rate limit")
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _HealthyBrain):
            calls4, facts4 = fogg.decide(cfg, routes, "Recovered?", {})
        self.assertEqual(calls4, [("answer", {"text": "Back on Claude."})])
        self.assertIsNone(fogg.provider_cooldown("claude"))

    def test_model_fallback_off_list_talked_on_and_partial_stream_guards(self):
        fogg.set_provider_api_key("gemini", "AIzaSyFallbackGuardKey123456")
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}

        # 1) fallback = "off" disables fallback and surfaces a helpful rate-limit error message.
        cfg_off = {
            "model": {"provider": "claude", "fallback": "off"},
            "fallback": {"route": ""},
            "route": [{"name": "answer", "action": "answer", "args": {"text": "reply"}}],
        }

        class _RateLimitedBrain:
            def __init__(self, _cfg, system_prompt=None):
                pass

            def ask(self, text, stop=None, on_delta=None, images=None):
                raise RuntimeError("You've hit your 5-hour limit · out of usage credits")

            def close(self, wait=False):
                pass

        seen_overlay = []
        with mock.patch.object(fogg, "Claude", _RateLimitedBrain), \
             mock.patch.object(fogg, "overlay", side_effect=lambda *a, **kw: seen_overlay.append((a, kw))), \
             mock.patch.object(fogg, "log_event"):
            ev = fogg.handle(cfg_off, "hello", window={})
        self.assertIn("5-hour limit", ev.get("model_error", ""))
        self.assertTrue(any("limit reached" in kw.get("text", "").lower() for _, kw in seen_overlay))

        # 2) Explicit list fallback = ["codex", "gemini"] cascades from failing codex to healthy gemini.
        fake_codex = os.path.join(self.tmp.name, "fail-codex")
        with open(fake_codex, "w", encoding="utf-8") as fh:
            fh.write("#!/usr/bin/env python3\nimport sys\nprint('Not logged in', file=sys.stderr)\nsys.exit(1)\n")
        os.chmod(fake_codex, 0o755)
        cfg_list = {
            "model": {
                "provider": "claude",
                "fallback": ["codex", "gemini"],
                "codex": {"command": [fake_codex], "model": "default"},
                "gemini": {"model": "gemini-2.5-flash"},
            }
        }
        fogg.clear_all_provider_cooldowns()
        with mock.patch.object(fogg, "Claude", _RateLimitedBrain), \
             mock.patch("urllib.request.urlopen", return_value=self._fake_json_resp({
                 "candidates": [{"content": {"parts": [{"text": '{"route": "answer", "args": {"text": "Cascaded to Gemini."}}'}]}}],
             })):
            calls, facts = fogg.decide(cfg_list, routes, "cascade test", {})
        self.assertEqual(calls, [("answer", {"text": "Cascaded to Gemini."})])
        self.assertEqual(facts.get("provider"), "gemini")
        self.assertEqual(facts.get("fallback_from"), "claude")
        self.assertIsNotNone(fogg.provider_cooldown("codex"))

        # 3) TalkedOn NEVER triggers fallback.
        class _TalkedOnBrain:
            def __init__(self, _cfg, system_prompt=None):
                pass

            def ask(self, text, stop=None, on_delta=None, images=None):
                raise fogg.TalkedOn()

            def close(self, wait=False):
                pass

        fogg.clear_all_provider_cooldowns()
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _TalkedOnBrain), \
             mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not fall back on TalkedOn")):
            with self.assertRaises(fogg.TalkedOn):
                fogg.decide({"model": {"provider": "claude", "fallback": "gemini"}}, routes, "interrupt me", {})

        # 4) Partial stream emitted before error does NOT double-stream via fallback.
        class _PartialCrashBrain:
            def __init__(self, _cfg, system_prompt=None):
                pass

            def ask(self, text, stop=None, on_delta=None, images=None):
                if on_delta:
                    on_delta('{"route": "answer", "args": {"text": "Half')
                raise RuntimeError("stream reset mid-reply")

            def close(self, wait=False):
                pass

        fogg.clear_all_provider_cooldowns()
        deltas = []
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _PartialCrashBrain), \
             mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not fall back after streaming chunks")):
            calls_p, facts_p = fogg.decide(
                {"model": {"provider": "claude", "fallback": "gemini"}}, routes, "partial", {}, on_delta=deltas.append,
            )
        self.assertEqual(calls_p, [])
        self.assertIn("stream reset", facts_p.get("model_error", ""))
        self.assertTrue(deltas)

    def test_model_fallback_ask_text_web_lookup_and_harness(self):
        fogg.set_provider_api_key("gemini", "AIzaSyFallbackSkillsKey12345")
        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "gemini",
                "claude": {"model": "opus"},
                "gemini": {"model": "gemini-2.5-flash"},
            },
            "harness": {"enabled": True, "cwd": self.tmp.name, "max_steps": 3},
            "memory": {"enabled": False},
        }
        limit_err = RuntimeError("You've hit your 5-hour limit · out of usage credits")

        class _LimitBrain:
            def __init__(self, _cfg, system_prompt=None):
                pass

            def ask(self, text, stop=None, on_delta=None, images=None):
                raise limit_err

            def close(self, wait=False):
                pass

        # 1) ask_text() (vision/clipboard/logs) falls back to Gemini using Gemini's own model (not "opus").
        seen_urls = []

        def fake_gemini_text(req, timeout=None):
            seen_urls.append(req.full_url)
            return self._fake_json_resp({
                "candidates": [{"content": {"parts": [{"text": "Plain text from Gemini fallback."}]}}],
            })

        with mock.patch.object(fogg, "Claude", _LimitBrain), \
             mock.patch("urllib.request.urlopen", side_effect=fake_gemini_text):
            txt, facts = fogg.ask_text(cfg, "sys", "describe this", provider="claude", model="opus")
        self.assertEqual(txt, "Plain text from Gemini fallback.")
        self.assertEqual(facts.get("provider"), "gemini")
        self.assertEqual(facts.get("fallback_from"), "claude")
        self.assertIn("gemini-2.5-flash", seen_urls[0])
        self.assertNotIn("opus", seen_urls[0])

        # 2) web_lookup() falls back from rate-limited Claude web search to Gemini native search.
        fogg.clear_all_provider_cooldowns()
        with mock.patch.object(fogg, "_web_lookup_claude", side_effect=limit_err), \
             mock.patch("urllib.request.urlopen", return_value=self._fake_json_resp({
                 "candidates": [{"content": {"parts": [{"text": "It is 12 degrees in Vilnius."}]}}],
             })):
            ans_w, meta_w = fogg.web_lookup(cfg, "what is the latest news in Vilnius", kind="facts")
        self.assertEqual(ans_w, "It is 12 degrees in Vilnius.")
        self.assertEqual(meta_w.get("fallback_from"), "claude")
        self.assertEqual(meta_w.get("provider"), "gemini")

        # 3) harness_run() falls back from rate-limited Claude CLI to Gemini tool loop (skipping resume retry!).
        fogg.clear_all_provider_cooldowns()
        claude_harness_calls = []
        progress_msgs = []

        def failing_claude_harness(*a, **kw):
            claude_harness_calls.append(kw.get("resume_id"))
            raise limit_err

        with mock.patch.object(fogg, "_harness_run_claude", side_effect=failing_claude_harness), \
             mock.patch("urllib.request.urlopen", return_value=self._fake_json_resp({
                 "candidates": [{"content": {"parts": [{"text": '{"answer": "Checked via Gemini fallback."}'}]}}],
             })):
            res_h = fogg.harness_run(cfg, "check uptime", on_progress=progress_msgs.append)
        self.assertEqual(res_h["answer"], "Checked via Gemini fallback.")
        self.assertEqual(res_h.get("fallback_from"), "claude")
        self.assertEqual(res_h.get("provider"), "gemini")
        self.assertEqual(len(claude_harness_calls), 1)
        self.assertTrue(any("Gemini" in m for m in progress_msgs))

        # 4) Next harness_run() while Claude is cooled down skips _harness_run_claude completely!
        with mock.patch.object(fogg, "_harness_run_claude", side_effect=AssertionError("should skip cooled Claude")), \
             mock.patch("urllib.request.urlopen", return_value=self._fake_json_resp({
                 "candidates": [{"content": {"parts": [{"text": '{"answer": "Skipped cooled Claude."}'}]}}],
             })):
            res_h2 = fogg.harness_run(cfg, "check disk")
        self.assertEqual(res_h2["answer"], "Skipped cooled Claude.")
        self.assertEqual(res_h2.get("fallback_from"), "claude")

    def test_agy_never_gets_none_model_or_orphan_effort(self):
        # Regression for issue #1: `agy --model "None" --effort "medium"` was rejected by agy.
        import providers as fp

        self.assertEqual(fp.agy_model_args(None, "medium"), [])
        self.assertEqual(fp.agy_model_args("None", "medium"), [])
        self.assertEqual(fp.agy_model_args("default", "high"), [])
        self.assertEqual(fp.agy_model_args("", "low"), [])
        self.assertEqual(fp.agy_model_args("gemini-4-neon", "medium"), ["--model", "gemini-4-neon", "--effort", "medium"])
        self.assertEqual(fp.agy_model_args("gemini-4-neon", "bogus"), ["--model", "gemini-4-neon"])
        self.assertEqual(fp.clean_model_name(None), "")
        self.assertEqual(fp.clean_model_name(" null "), "")

        # A stringified None override falls back to the provider's own default model.
        client = fp.ModelClient({"model": {"provider": "antigravity"}}, model="None", effort="medium")
        self.assertIsNone(client.model_override)
        argv, _, _ = client.adapter._build_invocation(["agy"], "hi", [], self.tmp.name, 20)
        self.assertIn("gemini-4-neon", argv)
        self.assertNotIn("None", argv)

        # CLI-default model: neither --model nor --effort is sent.
        client_d = fp.ModelClient({"model": {"provider": "antigravity", "antigravity": {"model": "default"}}}, effort="medium")
        argv_d, _, _ = client_d.adapter._build_invocation(["agy"], "hi", [], self.tmp.name, 20)
        self.assertNotIn("--model", argv_d)
        self.assertNotIn("--effort", argv_d)

        # Settings loaders never pass through stringified None/null model names.
        none_cfg = {
            "model": {"provider": "antigravity", "antigravity": {"model": "None"}},
            "harness": {"provider": "", "model": "null"},
            "vision": {"provider": "", "model": "None"},
            "web": {"provider": "", "model": "None"},
        }
        self.assertEqual(fp.provider_settings(none_cfg, "antigravity")["model"], "gemini-4-neon")
        self.assertEqual(fogg.harness_settings(none_cfg)["model"], "gemini-4-neon")
        self.assertEqual(fogg.vision_settings(none_cfg)["model"], "gemini-4-neon")
        self.assertEqual(fogg.web_settings(none_cfg)["model"], "gemini-4-neon")

    def test_harness_claude_fallback_to_antigravity_uses_agy_default_model(self):
        # Mirrors the issue #1 config: router on Claude/opus, harness inherits the provider with model "opus".
        log_file = os.path.join(self.tmp.name, "agy_argv.log")
        fake_agy = os.path.join(self.tmp.name, "fake-agy-harness")
        with open(fake_agy, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\nimport json, sys\n"
                f"open({log_file!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                'print(json.dumps({"status": "SUCCESS", "response": "{\\"answer\\": \\"Fixed via Antigravity.\\"}"}))\n'
            )
        os.chmod(fake_agy, 0o755)
        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "antigravity",
                "claude": {"model": "opus"},
                "antigravity": {"command": [fake_agy]},
            },
            "harness": {"enabled": True, "provider": "", "model": "opus", "effort": "medium",
                        "cwd": self.tmp.name, "max_steps": 2},
            "memory": {"enabled": False},
        }
        fogg.clear_all_provider_cooldowns()
        with mock.patch.object(fogg, "_harness_run_claude",
                               side_effect=RuntimeError("You've hit your 5-hour limit")):
            res = fogg.harness_run(cfg, "fix it")
        self.assertEqual(res["answer"], "Fixed via Antigravity.")
        self.assertEqual(res.get("provider"), "antigravity")
        self.assertEqual(res.get("fallback_from"), "claude")
        with open(log_file, encoding="utf-8") as fh:
            argv = json.loads(fh.readline())
        self.assertNotIn("None", argv)
        self.assertNotIn("opus", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon")

        # When [model.antigravity] model = "default", fallback omits both --model and --effort.
        cfg_default = {
            **cfg,
            "model": {**cfg["model"], "antigravity": {"command": [fake_agy], "model": "default"}},
        }
        fogg.clear_all_provider_cooldowns()
        with mock.patch.object(fogg, "_harness_run_claude",
                               side_effect=RuntimeError("You've hit your 5-hour limit")):
            res_def = fogg.harness_run(cfg_default, "fix it")
        self.assertEqual(res_def["answer"], "Fixed via Antigravity.")
        with open(log_file, encoding="utf-8") as fh:
            lines = [json.loads(ln) for ln in fh if ln.strip()]
        argv_def = lines[-1]
        self.assertNotIn("--model", argv_def)
        self.assertNotIn("--effort", argv_def)
        self.assertNotIn("None", argv_def)
        fogg.clear_all_provider_cooldowns()

    def test_router_provider_switch_moves_inherited_harness(self):
        import contextlib
        import shutil

        self.assertEqual(fogg.harness_provider_switch_updates(
            {"model": {"provider": "claude"}, "harness": {"provider": "", "model": "opus"}}, "antigravity"),
            {("harness", "model"): ""})
        # Same provider, pinned harness provider, or no override: nothing to change.
        self.assertEqual(fogg.harness_provider_switch_updates(
            {"model": {"provider": "claude"}, "harness": {"provider": "", "model": "opus"}}, "claude"), {})
        self.assertEqual(fogg.harness_provider_switch_updates(
            {"model": {"provider": "claude"}, "harness": {"provider": "claude", "model": "opus"}}, "antigravity"), {})
        self.assertEqual(fogg.harness_provider_switch_updates(
            {"model": {"provider": "claude"}, "harness": {"provider": "", "model": ""}}, "antigravity"), {})

        shutil.copy2(os.path.join(HERE, "config.toml"), self.cfg_path)
        with mock.patch.dict(os.environ, {"FOGG_CONFIG": self.cfg_path}):
            fogg.update_config({("model", "provider"): "claude", ("harness", "provider"): "",
                                ("harness", "model"): "opus"})
            self.assertEqual(fogg.harness_settings(fogg.load_config())["model"], "opus")

            # `fogg model use antigravity` (CLI + bar widget path).
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(fogg.cmd_model(fogg.load_config(), ["use", "antigravity"]), 0)
            hs = fogg.harness_settings(fogg.load_config())
            self.assertEqual((hs["provider"], hs["model"]), ("antigravity", "gemini-4-neon"))

            # Voice "switch to Claude Code" router switch: harness follows to Claude.
            fogg.update_config({("harness", "model"): "gemini-4-carbon"})
            with mock.patch.object(fogg, "_harness_clear_session", lambda **kw: None):
                res = fogg.model_run(fogg.load_config(), op="switch", provider="claude")
            self.assertTrue(res.get("model_switched"))
            hs2 = fogg.harness_settings(fogg.load_config())
            self.assertEqual((hs2["provider"], hs2["model"]), ("claude", "opus"))

            # Settings UI / `fogg set` (`apply_setting`) router switch also clears stale inherited harness.model.
            fogg.update_config({("harness", "provider"): "", ("harness", "model"): "opus"})
            fogg.apply_setting("model", "provider", "antigravity", path=self.cfg_path)
            hs3 = fogg.harness_settings(fogg.load_config())
            self.assertEqual((hs3["provider"], hs3["model"]), ("antigravity", "gemini-4-neon"))

            # Pinned harness.provider stays intact through apply_setting.
            fogg.update_config({("model", "provider"): "claude", ("harness", "provider"): "claude",
                                ("harness", "model"): "opus"})
            fogg.apply_setting("model", "provider", "antigravity", path=self.cfg_path)
            hs4 = fogg.harness_settings(fogg.load_config())
            self.assertEqual((hs4["provider"], hs4["model"]), ("claude", "opus"))

    def test_model_fallback_cli_and_settings_helpers(self):
        import contextlib
        import shutil
        shutil.copy2(os.path.join(HERE, "config.toml"), self.cfg_path)
        fogg.set_provider_api_key("gemini", "AIzaSyFallbackCliKey12345678")

        # `fogg model fallback` sets off, single provider, multi-provider list, auto, and rejects unknown.
        cfg = fogg.load_config()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fogg.cmd_model(cfg, ["fallback", "off"]), 0)
        self.assertEqual(fogg.fallback_setting_of(fogg.load_config()), "off")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fogg.cmd_model(fogg.load_config(), ["fallback", "codex", "gemini"]), 0)
        self.assertEqual(fogg.fallback_setting_of(fogg.load_config()), ["codex", "gemini"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fogg.cmd_model(fogg.load_config(), ["fallback", "auto"]), 0)
        self.assertEqual(fogg.fallback_setting_of(fogg.load_config()), "auto")

        with self.assertRaises(fogg.Problem):
            fogg.cmd_model(fogg.load_config(), ["fallback", "not-a-provider"])

        # `fogg model status` reports Fallback and active Cooldown.
        fogg.record_provider_cooldown("claude", "You've hit your 5-hour limit")
        buf = io.StringIO()
        with mock.patch("shutil.which", return_value=None), contextlib.redirect_stdout(buf):
            self.assertEqual(fogg.cmd_model(fogg.load_config(), ["status"]), 0)
        out = buf.getvalue()
        self.assertIn("Fallback:", out)
        self.assertIn("Gemini", out)
        self.assertIn("Cooldown:", out)
        self.assertIn("5-hour limit", out)

        # `fogg model test` tests primary directly (reporting fallback note on fail),
        # while `fogg model test --fallback` succeeds via fallback.
        class _FailBrain:
            def __init__(self, _cfg, system_prompt=None):
                pass

            def ask(self, text, stop=None, on_delta=None, images=None):
                raise RuntimeError("You've hit your 5-hour limit")

            def close(self, wait=False):
                pass

        err_buf = io.StringIO()
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _FailBrain), \
             contextlib.redirect_stderr(err_buf):
            rc_prim = fogg.cmd_model(fogg.load_config(), ["test"])
        self.assertEqual(rc_prim, 1)
        self.assertIn("automatic fallback ready (Gemini)", err_buf.getvalue())

        ok_buf = io.StringIO()
        with mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "Claude", _FailBrain), \
             mock.patch("urllib.request.urlopen", return_value=self._fake_json_resp({
                 "candidates": [{"content": {"parts": [{"text": '{"route": "answer", "args": {"text": "Hi!"}}'}]}}],
             })), \
             contextlib.redirect_stdout(ok_buf):
            rc_fb = fogg.cmd_model(fogg.load_config(), ["test", "--fallback"])
        self.assertEqual(rc_fb, 0)
        self.assertIn("[fallback from claude]", ok_buf.getvalue())

        # Settings fallback priority helpers support reorder, add, remove, serialize, and auto/off modes.
        spec = importlib.util.spec_from_file_location("fogg_settings_fb_test", os.path.join(HERE, "ui", "settings.py"))
        smod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(smod)
        opts = smod.fallback_provider_combo_options()
        vals = [v for _, v in opts]
        self.assertEqual(vals[:4], ["auto", "off", "claude", "antigravity"])
        for pid in ("claude", "codex", "antigravity", "gemini", "openai"):
            self.assertIn(pid, vals)

        with mock.patch("shutil.which", return_value=None):
            st_auto = smod.fallback_chain_for_ui(fogg, {"model": {"provider": "claude", "fallback": "auto"}})
        self.assertEqual(st_auto["mode"], "auto")
        self.assertEqual(st_auto["items"], ["gemini"])
        self.assertIn("antigravity", st_auto["available"])
        self.assertNotIn("claude", st_auto["available"])
        self.assertNotIn("gemini", st_auto["available"])

        added = smod.add_fallback_item(st_auto["items"], "antigravity")
        self.assertEqual(added, ["gemini", "antigravity"])
        moved = smod.move_fallback_item(added, 1, -1)
        self.assertEqual(moved, ["antigravity", "gemini"])
        self.assertEqual(smod.serialize_fallback_order(moved), ["antigravity", "gemini"])
        removed = smod.remove_fallback_item(moved, "gemini")
        self.assertEqual(smod.serialize_fallback_order(removed), "antigravity")
        self.assertEqual(smod.serialize_fallback_order(smod.remove_fallback_item(removed, "antigravity")), "off")

        st_custom = smod.fallback_chain_for_ui(fogg, {"model": {"provider": "claude", "fallback": ["antigravity", "openai"]}})
        self.assertEqual(st_custom["mode"], "custom")
        self.assertEqual(st_custom["items"], ["antigravity", "openai"])
        st_off = smod.fallback_chain_for_ui(fogg, {"model": {"provider": "claude", "fallback": "off"}})
        self.assertEqual(st_off["mode"], "off")
        self.assertEqual(st_off["items"], [])

    def test_omarchy_agents_widget_readiness_and_quota_bypass(self):
        import contextlib
        from datetime import datetime, timedelta, timezone

        usage_dir = os.path.join(self.tmp.name, "omarchy-usage")
        os.makedirs(usage_dir, exist_ok=True)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        future_iso = (now_dt + timedelta(hours=2)).isoformat()
        past_iso = (now_dt - timedelta(minutes=5)).isoformat()

        def write_rec(agent_id, payload):
            with open(os.path.join(usage_dir, f"{agent_id}.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

        # Mirror real Omarchy Agents widget state: Claude 100% session, Codex waiting for auth,
        # Antigravity (agy) ready at 65%, OpenCode ready at 0% (lower usage must NOT outrank Gemini Neon!).
        write_rec("claude", {
            "id": "claude", "name": "Claude", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [{"label": "Session (5-hour)", "percent": 1.0, "resetsAt": future_iso}],
        })
        write_rec("codex", {
            "id": "codex", "name": "Codex", "ready": False, "updatedAt": now_iso,
            "limitsStale": True, "usageStatusText": "Waiting for auth", "limits": [],
        })
        write_rec("agy", {
            "id": "agy", "name": "Gemini", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [{"label": "Session (5-hour)", "percent": 0.65, "resetsAt": future_iso}],
        })
        write_rec("opencode", {
            "id": "opencode", "name": "OpenCode", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [{"label": "Session", "percent": 0.0, "resetsAt": future_iso}],
        })

        fake_agy = os.path.join(self.tmp.name, "fake-agy")
        with open(fake_agy, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\nimport json\n"
                'print(json.dumps({"status": "SUCCESS", "response": "{\\"route\\":\\"answer\\",\\"args\\":{\\"text\\":\\"Answered via Antigravity.\\"}}"}))\n'
            )
        os.chmod(fake_agy, 0o755)
        fake_codex = os.path.join(self.tmp.name, "fake-codex")
        fake_opencode = os.path.join(self.tmp.name, "fake-opencode")
        for p in (fake_codex, fake_opencode):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\nexit 1\n")
            os.chmod(p, 0o755)

        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "auto",
                "codex": {"command": [fake_codex]},
                "opencode": {"command": [fake_opencode]},
                "antigravity": {"command": [fake_agy]},
            }
        }
        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}

        self.assertEqual(fogg.provider_default_model(cfg, "claude"), "opus")
        self.assertEqual(fogg.provider_default_model(cfg, "antigravity"), "gemini-4-neon")

        with mock.patch.dict(os.environ, {"FOGG_OMARCHY_AGENTS_DIR": usage_dir}):
            # 1) Codex (ready=False) is filtered out; Antigravity (65% used) stays ahead of
            # OpenCode (0% used) because priority order beats lowest-usage sorting.
            cands = fogg.fallback_candidates(cfg, "claude", probe_local=False)
            self.assertEqual(cands, ["antigravity", "opencode"])

            # 2) ready_brain() skips prewarming exhausted Claude and prewarms Antigravity fallback instead!
            with mock.patch.object(fogg, "Claude", side_effect=AssertionError("must not prewarm exhausted Claude")):
                fb_brain = fogg.ready_brain(cfg, routes)
            self.assertIsNotNone(fb_brain)
            self.assertEqual(getattr(fb_brain, "provider_id", ""), "antigravity")
            fb_brain.close()

            # 3) decide() bypasses exhausted Claude on Turn 1 (0 calls to Claude!) -> Antigravity (gemini-4-neon) answers directly.
            with mock.patch.object(fogg, "Claude", side_effect=AssertionError("must bypass exhausted Claude")):
                calls, facts = fogg.decide(cfg, routes, "Who is Gurdjieff?", {})
            self.assertEqual(calls, [("answer", {"text": "Answered via Antigravity."})])
            self.assertEqual(facts.get("provider"), "antigravity")
            self.assertEqual(facts.get("model"), "gemini-4-neon")
            self.assertEqual(facts.get("fallback_from"), "claude")
            self.assertIn("100%", facts.get("fallback_reason", ""))

            # 4) `fogg model status` shows Antigravity (not Codex) and Omarchy Agents quota status.
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(fogg.cmd_model(cfg, ["status"]), 0)
            out = buf.getvalue()
            self.assertIn("Antigravity", out)
            self.assertNotIn("Codex", out)
            self.assertIn("from Omarchy Agents", out)

            # 5) Once Claude's reset window passes, Claude is no longer marked exhausted.
            write_rec("claude", {
                "id": "claude", "name": "Claude", "ready": True, "updatedAt": now_iso,
                "limitsStale": False, "usageStatusText": "",
                "limits": [{"label": "Session (5-hour)", "percent": 1.0, "resetsAt": past_iso}],
            })
            st_reset = fogg.omarchy_agent_status("claude")
            self.assertIsNotNone(st_reset)
            self.assertFalse(st_reset["exhausted"])

    def test_claude_model_scoped_quota_and_opus_never_fable(self):
        from datetime import datetime, timedelta, timezone

        usage_dir = os.path.join(self.tmp.name, "omarchy-usage-scoped")
        os.makedirs(usage_dir, exist_ok=True)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        future_iso = (now_dt + timedelta(hours=4)).isoformat()

        def write_rec(agent_id, payload):
            with open(os.path.join(usage_dir, f"{agent_id}.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

        # Real-world Team 5x state: Fable Weekly is 100%, but general Session/Weekly buckets are healthy.
        write_rec("claude", {
            "id": "claude", "name": "Claude", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [
                {"label": "Session (5-hour)", "percent": 0.06, "resetsAt": future_iso},
                {"label": "Weekly (7-day)", "percent": 0.62, "resetsAt": future_iso},
                {"label": "Fable Weekly", "percent": 1.0, "resetsAt": future_iso},
            ],
        })
        write_rec("agy", {
            "id": "agy", "name": "Gemini", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [{"label": "Session (5-hour)", "percent": 0.02, "resetsAt": future_iso}],
        })

        fake_agy = os.path.join(self.tmp.name, "fake-agy-unused")
        with open(fake_agy, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(fake_agy, 0o755)
        fake_claude = os.path.join(self.tmp.name, "fake-claude-scoped")
        with open(fake_claude, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(fake_claude, 0o755)

        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "auto",
                "claude": {"command": [fake_claude], "model": "opus"},
                "antigravity": {"command": [fake_agy]},
            },
            "harness": {"model": "opus"},
        }

        # 1) Never-Fable enforcement across settings, adapters, and model resolution.
        fable_cfg = {
            "model": {"provider": "claude", "claude": {"model": "claude-fable-5-2"}},
            "harness": {"model": "fable"},
            "vision": {"model": "fable"},
            "web": {"model": "default"},
        }
        self.assertEqual(fogg.provider_default_model(fable_cfg, "claude"), "opus")
        self.assertEqual(fogg.harness_settings(fable_cfg)["model"], "opus")
        self.assertEqual(fogg.vision_settings(fable_cfg)["model"], "opus")
        self.assertEqual(fogg.web_settings(fable_cfg)["model"], "haiku")
        self.assertEqual(fogg.model_client(fable_cfg, provider="claude", model="fable").model, "opus")
        res_fable = fogg._providers().resolve_provider_and_model(cfg, "claude", "claude-fable-5-2")
        self.assertTrue(res_fable["ok"])
        self.assertEqual(res_fable["effective_model"], "opus")

        with mock.patch.dict(os.environ, {"FOGG_OMARCHY_AGENTS_DIR": usage_dir}):
            # 2) Fable Weekly at 100% must NOT pause Claude Opus or trigger Antigravity fallback.
            st_gen = fogg.omarchy_agent_status("claude")
            self.assertIsNotNone(st_gen)
            self.assertFalse(st_gen["exhausted"])
            self.assertAlmostEqual(st_gen["max_percent"], 0.62)
            self.assertIsNone(fogg.provider_paused_info("claude", model="opus"))
            eff = fogg.effective_model_status(cfg, probe_local=False)
            self.assertEqual(eff["provider"], "claude")
            self.assertEqual(eff["model"], "opus")
            self.assertFalse(eff["fallback_active"])

            # 3) Model-specific Opus Weekly at 100% DOES pause Opus (and falls back to Antigravity),
            #    while leaving Sonnet unpaused.
            write_rec("claude", {
                "id": "claude", "name": "Claude", "ready": True, "updatedAt": now_iso,
                "limitsStale": False, "usageStatusText": "",
                "limits": [
                    {"label": "Session (5-hour)", "percent": 0.10, "resetsAt": future_iso},
                    {"label": "Opus Weekly", "percent": 1.0, "resetsAt": future_iso},
                ],
            })
            paused_opus = fogg.provider_paused_info("claude", model="opus")
            self.assertIsNotNone(paused_opus)
            self.assertIn("Opus Weekly", paused_opus["reason"])
            self.assertIsNone(fogg.provider_paused_info("claude", model="sonnet"))
            eff_opus = fogg.effective_model_status(cfg, probe_local=False)
            self.assertTrue(eff_opus["fallback_active"])
            self.assertEqual(eff_opus["provider"], "antigravity")
            self.assertIn("Opus Weekly", eff_opus["fallback_reason"])

    def test_antigravity_prewarm_brain_and_live_streaming(self):
        # Fake `agy` supporting both `--input-format stream-json --output-format stream-json`
        # (prewarmed AgyBrain) and `-p ... --output-format stream-json` (cold streaming).
        log_file = os.path.join(self.tmp.name, "agy_stream.log")
        fake_agy = os.path.join(self.tmp.name, "fake-agy-stream")
        with open(fake_agy, "w", encoding="utf-8") as fh:
            fh.write(f"""#!/usr/bin/env python3
import json, sys
with open({log_file!r}, "a", encoding="utf-8") as lf:
    lf.write("ARGV:" + " ".join(sys.argv[1:]) + "\\n")
if "--input-format" in sys.argv:
    print(json.dumps({{"event": "init", "conversation_id": "conv-1", "init": {{"model": "gemini-4-neon"}}}}), flush=True)
    raw = sys.stdin.readline()
    ev = json.loads(raw)
    assert ev.get("event") == "user", f"unexpected input event: {{ev}}"
    content = ev["message"]["content"]
    with open({log_file!r}, "a", encoding="utf-8") as lf:
        lf.write("PROMPT:" + str(len(content)) + "\\n")
    c1 = '{{"route": "answer", "args": {{"text": "Warm '
    c2 = 'stream!"}}}}'
    print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "state": "ACTIVE", "text_delta": c1}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "state": "DONE", "text_delta": c2}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": c1 + c2, "usage": {{"input_tokens": 30, "output_tokens": 9}}}}}}), flush=True)
else:
    c1 = '{{"route": "answer", "args": {{"text": "Cold '
    c2 = 'stream!"}}}}'
    print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "state": "ACTIVE", "text_delta": c1}}}}), flush=True)
    print(json.dumps({{"event": "step_update", "step_update": {{"step_type": "agent_response", "state": "DONE", "text_delta": c2}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": c1 + c2, "usage": {{"input_tokens": 25, "output_tokens": 7}}}}}}), flush=True)
""")
        os.chmod(fake_agy, 0o755)

        routes = {"answer": {"action": "answer", "args": {"text": "reply"}}}
        cfg = {
            "model": {
                "provider": "claude",
                "fallback": "antigravity",
                "antigravity": {"command": [fake_agy], "model": "gemini-4-neon", "effort": "low"},
            }
        }
        # Put Claude on cooldown so ready_brain() prewarms AgyBrain for fallback!
        fogg.record_provider_cooldown("claude", "You've hit your 5-hour limit")
        p_mod = fogg._providers()
        p_mod._AGY_ROUTER_POOL.close()
        try:
            # 1) ready_brain() prewarms AgyBrain; decide() uses it and receives incremental live deltas!
            brain = fogg.ready_brain(cfg, routes)
            self.assertIsNotNone(brain)
            self.assertEqual(brain.provider_id, "antigravity")
            deltas = []
            with mock.patch.object(fogg, "Claude", side_effect=AssertionError("must bypass cooled Claude")):
                calls, facts = fogg.decide(cfg, routes, "how fast?", {}, brain=brain, on_delta=deltas.append)
            self.assertEqual(calls, [("answer", {"text": "Warm stream!"})])
            self.assertEqual(facts.get("provider"), "antigravity")
            self.assertEqual(facts.get("fallback_from"), "claude")
            self.assertEqual(facts.get("tokens"), [30, 9])
            self.assertEqual(len(deltas), 2)
            self.assertEqual("".join(deltas), '{"route": "answer", "args": {"text": "Warm stream!"}}')

            # 2) Cold streaming call (no prewarmed brain) also streams incremental deltas via --output-format stream-json.
            deltas_cold = []
            calls2, facts2 = fogg.decide(cfg, routes, "cold check", {}, brain=None, on_delta=deltas_cold.append)
            self.assertEqual(calls2, [("answer", {"text": "Cold stream!"})])
            self.assertEqual(facts2.get("tokens"), [25, 7])
            self.assertEqual(len(deltas_cold), 2)

            # 3) AgyRouterPool reuses a warmed standby AgyBrain cleanly.
            p_mod._AGY_ROUTER_POOL.warm(cfg, talked_on_cls=fogg.TalkedOn)
            b1 = p_mod._AGY_ROUTER_POOL.acquire([fake_agy], model="gemini-4-neon", effort="low")
            self.assertIsInstance(b1, p_mod.AgyBrain)
            b1.close()
        finally:
            p_mod._AGY_ROUTER_POOL.close()

        with open(log_file, encoding="utf-8") as fh:
            logged = fh.read()
        self.assertIn("--input-format stream-json --output-format stream-json", logged)
        self.assertIn("--output-format stream-json", logged)
        self.assertIn("PROMPT:", logged)

    def test_model_status_reports_active_fallback_when_primary_exhausted(self):
        import contextlib
        from datetime import datetime, timedelta, timezone

        usage_dir = os.path.join(self.tmp.name, "omarchy-usage-status")
        os.makedirs(usage_dir, exist_ok=True)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        future_iso = (now_dt + timedelta(hours=2)).isoformat()
        past_iso = (now_dt - timedelta(minutes=5)).isoformat()

        def write_rec(agent_id, payload):
            with open(os.path.join(usage_dir, f"{agent_id}.json"), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

        write_rec("claude", {
            "id": "claude", "name": "Claude", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [{"label": "Session (5-hour)", "percent": 1.0, "resetsAt": future_iso}],
        })
        write_rec("agy", {
            "id": "agy", "name": "Gemini", "ready": True, "updatedAt": now_iso,
            "limitsStale": False, "usageStatusText": "",
            "limits": [{"label": "Session (5-hour)", "percent": 0.07, "resetsAt": future_iso}],
        })

        fake_agy = os.path.join(self.tmp.name, "fake-agy-status")
        with open(fake_agy, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env python3\nimport json\n"
                'print(json.dumps({"status": "SUCCESS", "response": "{\\"route\\":\\"model\\",\\"args\\":{\\"op\\":\\"status\\"}}"}))\n'
            )
        os.chmod(fake_agy, 0o755)

        cfg = {
            "voice": {"enabled": False},
            "model": {
                "provider": "claude",
                "fallback": "auto",
                "claude": {"model": "opus"},
                "antigravity": {"command": [fake_agy], "model": "gemini-4-neon"},
            },
        }
        routes = {
            "model": {
                "name": "model",
                "action": "model",
                "args": {
                    "op": {"optional": True},
                    "provider": {"optional": True},
                    "model": {"optional": True},
                    "target": {"optional": True},
                },
            },
        }

        with mock.patch.dict(os.environ, {"FOGG_OMARCHY_AGENTS_DIR": usage_dir}), \
             mock.patch.object(fogg, "routes_of", return_value=routes):
            # 1) Full voice handle(): Claude exhausted -> Antigravity (gemini-4-neon) routes
            #    and model status reports the active fallback instead of "Claude Code with opus".
            with mock.patch.object(fogg, "Claude", side_effect=AssertionError("must bypass exhausted Claude")):
                ev = fogg.handle(cfg, "what model are you using?")
            ans = ev["did"][0]["answer"]
            self.assertIn("Antigravity", ans)
            self.assertIn("gemini-4-neon", ans)
            self.assertIn("fallback", ans.lower())
            self.assertIn("hit its limit", ans.lower())
            self.assertNotIn("Currently using Claude Code with opus", ans)
            self.assertEqual(ev["did"][0].get("model_provider"), "antigravity")
            self.assertEqual(ev["did"][0].get("model_name"), "gemini-4-neon")
            self.assertEqual(ev["did"][0].get("configured_provider"), "claude")
            self.assertEqual(ev["did"][0].get("fallback_from"), "claude")

            # 2) Voice `model list` also reflects active fallback.
            res_list = fogg.model_run(cfg, op="list")
            self.assertIn("Antigravity", res_list["answer"])
            self.assertIn("gemini-4-neon", res_list["answer"])
            self.assertEqual(res_list.get("model_provider"), "antigravity")

            # 3) CLI `fogg model status` reports Antigravity (gemini-4-neon) as Active model
            #    with Primary Claude Code CLI (opus) and Omarchy quota note.
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(fogg.cmd_model(cfg, ["status"]), 0)
            cli_out = buf.getvalue()
            self.assertIn("Active model: Antigravity CLI (agy) (gemini-4-neon) [fallback from claude]", cli_out)
            self.assertIn("Primary:      Claude Code CLI (opus)", cli_out)
            self.assertIn("Provider:     antigravity  |  model: gemini-4-neon", cli_out)
            self.assertIn("from Omarchy Agents", cli_out)

            # 4) `status_snapshot()` and `fogg status` expose effective fallback while keeping
            #    configured `model_provider`/`model_id` intact for picker/priority editing.
            snap = fogg.status_snapshot(cfg, light=False)
            self.assertTrue(snap["model_fallback_active"])
            self.assertEqual(snap["model_provider"], "claude")
            self.assertEqual(snap["model_id"], "opus")
            self.assertEqual(snap["model_effective_provider"], "antigravity")
            self.assertEqual(snap["model_effective_id"], "gemini-4-neon")
            self.assertIn("Antigravity (gemini-4-neon)", snap["model_label"])
            self.assertIn("fallback", snap["model_label"])

            st_buf = io.StringIO()
            with mock.patch.object(fogg, "status_snapshot", return_value=snap), \
                 contextlib.redirect_stdout(st_buf):
                self.assertEqual(fogg.cmd_status(cfg, []), 0)
            self.assertIn(
                "model:       Antigravity CLI (agy) (gemini-4-neon) [fallback from Claude Code CLI (opus)]",
                st_buf.getvalue(),
            )

            # 5) Fallback disabled while Claude is exhausted reports primary paused + no fallback.
            cfg_off = {**cfg, "model": {**cfg["model"], "fallback": "off"}}
            res_off = fogg.model_run(cfg_off, op="status")
            self.assertIn("Claude Code", res_off["answer"])
            self.assertIn("hit its limit", res_off["answer"])
            self.assertIn("no fallback", res_off["answer"].lower())

            # 6) Once Claude's quota resets, status cleanly returns to Claude Code with opus.
            write_rec("claude", {
                "id": "claude", "name": "Claude", "ready": True, "updatedAt": now_iso,
                "limitsStale": False, "usageStatusText": "",
                "limits": [{"label": "Session (5-hour)", "percent": 1.0, "resetsAt": past_iso}],
            })
            res_ok = fogg.model_run(cfg, op="status")
            self.assertEqual(res_ok["answer"], "Currently using Claude Code with opus.")
            self.assertEqual(res_ok.get("model_provider"), "claude")
            self.assertEqual(res_ok.get("model_name"), "opus")

        # 7) Runtime cooldown on Claude with Gemini API key reports Gemini fallback in voice & CLI.
        fogg.set_provider_api_key("gemini", "AIzaSyStatusRegressionKey12345")
        fogg.record_provider_cooldown("claude", "You've hit your 5-hour limit")
        try:
            with mock.patch("shutil.which", return_value=None):
                res_gem = fogg.model_run(cfg, op="status")
                self.assertIn("Gemini", res_gem["answer"])
                self.assertIn("gemini-2.5-flash", res_gem["answer"])
                self.assertIn("fallback", res_gem["answer"].lower())
                self.assertEqual(res_gem.get("model_provider"), "gemini")

                buf_gem = io.StringIO()
                with contextlib.redirect_stdout(buf_gem):
                    self.assertEqual(fogg.cmd_model(cfg, ["status"]), 0)
                self.assertIn("Active model: Google Gemini (gemini-2.5-flash) [fallback from claude]", buf_gem.getvalue())
        finally:
            fogg.clear_all_provider_cooldowns()

        # 8) Live turn fallback facts (e.g., local fallback when probe_local=False) are honored in voice status.
        with mock.patch.object(fogg, "routes_of", return_value=routes), \
             mock.patch.object(
                 fogg, "decide",
                 return_value=(
                     [("model", {"op": "status"})],
                     {
                         "model_ms": 12,
                         "provider": "gemini",
                         "model": "gemini-2.5-pro",
                         "fallback_from": "claude",
                         "fallback_reason": "You've hit your 5-hour limit",
                     },
                 ),
             ):
            ev_tf = fogg.handle(cfg, "what model are you using?")
        self.assertIn("Gemini", ev_tf["did"][0]["answer"])
        self.assertIn("gemini-2.5-pro", ev_tf["did"][0]["answer"])
        self.assertEqual(ev_tf["did"][0].get("model_provider"), "gemini")
        self.assertEqual(ev_tf["did"][0].get("model_name"), "gemini-2.5-pro")


if __name__ == "__main__":
    unittest.main()
