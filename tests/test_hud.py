#!/usr/bin/env python3
"""Offline unit tests for Fogg's click-through gaming/desktop HUD overlay (`fogg hud`)."""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import (  # noqa: E402
    FakeOverlayServer,
    HERE,
    fogg,
)


class TestHudCoreAndCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-hud-test-")
        self.run_dir = os.path.join(self.tmp.name, "run")
        self.state_dir = os.path.join(self.tmp.name, "state")
        os.makedirs(self.run_dir)
        os.makedirs(self.state_dir)
        self.sock_path = os.path.join(self.run_dir, "overlay.sock")
        self.server = FakeOverlayServer(self.sock_path)
        self.map_path = os.path.join(self.tmp.name, "valley_of_mines.png")
        with open(self.map_path, "wb") as fh:
            # Minimal valid 1x1 PNG header bytes for file-existence checks.
            fh.write(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
                b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
            )
        self.patcher = mock.patch.multiple(
            fogg,
            RUN=self.run_dir,
            STATE_DIR=self.state_dir,
            SOCK=self.sock_path,
        )
        self.patcher.start()
        self.cfg = {"hud": {"enabled": True}}

    def tearDown(self):
        self.patcher.stop()
        self.server.close()
        self.tmp.cleanup()

    def test_show_map_with_pins_paths_and_checklist(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = fogg.cmd_hud(
                self.cfg,
                [
                    "show",
                    "--image", self.map_path,
                    "--title", "Valley of Mines",
                    "--subtitle", "Gothic 1",
                    "--position", "tr",
                    "--opacity", "65%",
                    "--width", "420",
                    "--zoom", "1.5x",
                    "--focus", "0.50,0.48",
                    "--pin", "0.50,0.48:Old Camp:amber",
                    "--pin", "0.82,0.78:Xardas:cyan:target",
                    "--pin", "0.52,0.49:Hero:green:player:135",
                    "--path", "0.50,0.48;0.68,0.56;0.84,0.62:cyan:dashed",
                    "--item", "[x] Mountain Fort",
                    "--item", "Troll Canyon",
                ],
            )
        self.assertEqual(rc, 0)
        msg = self.server.messages[-1]
        self.assertEqual(msg["state"], "hud")
        self.assertEqual(msg["action"], "set")
        self.assertTrue(msg["visible"])
        self.assertEqual(msg["title"], "Valley of Mines")
        self.assertEqual(msg["subtitle"], "Gothic 1")
        self.assertEqual(msg["position"], "top-right")
        self.assertAlmostEqual(msg["opacity"], 0.65)
        self.assertEqual(msg["width"], 420)
        self.assertAlmostEqual(msg["zoom"], 1.5)
        self.assertAlmostEqual(msg["focus_x"], 0.50)
        self.assertAlmostEqual(msg["focus_y"], 0.48)
        self.assertEqual(msg["image"], os.path.abspath(self.map_path))
        self.assertEqual(msg["rev"], 1)

        self.assertEqual(len(msg["pins"]), 3)
        self.assertEqual(msg["pins"][0]["id"], "old-camp")
        self.assertEqual(msg["pins"][0]["color"], "#ffb347")
        self.assertEqual(msg["pins"][1]["kind"], "target")
        self.assertEqual(msg["pins"][2]["kind"], "player")
        self.assertAlmostEqual(msg["pins"][2]["yaw"], 135.0)
        self.assertTrue(msg["pins"][2]["pulse"])

        self.assertEqual(len(msg["paths"]), 1)
        self.assertTrue(msg["paths"][0]["dashed"])
        self.assertEqual(len(msg["paths"][0]["points"]), 3)

        self.assertEqual(len(msg["items"]), 2)
        self.assertTrue(msg["items"][0]["done"])
        self.assertEqual(msg["items"][0]["text"], "Mountain Fort")
        self.assertFalse(msg["items"][1]["done"])
        self.assertEqual(msg["items"][1]["text"], "Troll Canyon")

        # Persisted state matches what was sent.
        saved = fogg.hud_load()
        self.assertEqual(saved["title"], "Valley of Mines")
        self.assertTrue(saved["visible"])

    def test_rejects_remote_image_url_and_missing_file(self):
        with self.assertRaises(fogg.Problem) as ctx:
            fogg.hud_show({"image": "https://example.com/gothic-map.png"})
        self.assertIn("local file path", str(ctx.exception))

        with self.assertRaises(fogg.Problem) as ctx2:
            fogg.hud_show({"image": os.path.join(self.tmp.name, "nope.png")})
        self.assertIn("not found", str(ctx2.exception))

    def test_set_merge_pin_unpin_item_hide_toggle_clear(self):
        fogg.hud_show({
            "image": self.map_path,
            "title": "Valley of Mines",
            "pins": [{"id": "old-camp", "x": 0.5, "y": 0.48, "label": "Old Camp"}],
            "items": [{"text": "Troll Canyon", "done": False}],
        })
        # Merge tweak keeps image & pins intact.
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(fogg.cmd_hud(self.cfg, ["set", "--opacity", "0.4", "--position", "bottom-left"]), 0)
        st = fogg.hud_load()
        self.assertEqual(st["image"], os.path.abspath(self.map_path))
        self.assertEqual(st["position"], "bottom-left")
        self.assertAlmostEqual(st["opacity"], 0.4)
        self.assertEqual(len(st["pins"]), 1)

        # Pin upsert with positional shorthand + --focus + --pulse.
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(
                fogg.cmd_hud(self.cfg, ["pin", "0.82,0.78:Xardas:cyan:target", "--pulse", "--focus"]),
                0,
            )
        patch_msg = self.server.messages[-1]
        self.assertEqual(patch_msg["state"], "hud")
        self.assertEqual(patch_msg["action"], "patch")
        self.assertEqual(len(patch_msg["pins"]), 2)
        self.assertAlmostEqual(patch_msg["focus_x"], 0.82)
        self.assertAlmostEqual(patch_msg["zoom"], 2.0)

        # Checklist check via CLI.
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(fogg.cmd_hud(self.cfg, ["item", "check", "troll"]), 0)
        self.assertTrue(fogg.hud_load()["items"][0]["done"])

        # Hide preserves content; toggle restores it.
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(fogg.cmd_hud(self.cfg, ["hide"]), 0)
        self.assertFalse(fogg.hud_load()["visible"])
        self.assertEqual(self.server.messages[-1]["action"], "hide")

        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(fogg.cmd_hud(self.cfg, ["toggle"]), 0)
        self.assertTrue(fogg.hud_load()["visible"])
        self.assertEqual(self.server.messages[-1]["action"], "set")

        # Unpin one then clear all.
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(fogg.cmd_hud(self.cfg, ["unpin", "xardas"]), 0)
        self.assertEqual(len(fogg.hud_load()["pins"]), 1)

        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(fogg.cmd_hud(self.cfg, ["clear"]), 0)
        self.assertFalse(fogg.hud_load()["visible"])
        self.assertEqual(fogg.hud_load()["image"], "")
        self.assertEqual(self.server.messages[-1]["action"], "clear")

    def test_hud_stream_persistent_socket_and_single_pin_upsert(self):
        fogg.hud_show({
            "image": self.map_path,
            "title": "Valley of Mines",
            "pins": [{"id": "old-camp", "x": 0.5, "y": 0.48, "label": "Old Camp"}],
        })
        before_conns = self.server.connections
        lines = io.StringIO(
            "\n".join([
                json.dumps({"pin": {"id": "player", "kind": "player", "x": 0.51, "y": 0.48, "yaw": 90}}),
                json.dumps({"pin": {"id": "player", "kind": "player", "x": 0.53, "y": 0.47, "yaw": 105}}),
                json.dumps({"pin": {"id": "player", "kind": "player", "x": 0.55, "y": 0.46, "yaw": 120}, "focus": [0.55, 0.46]}),
            ]) + "\n"
        )
        sent = fogg.hud_stream(lines, persist_last=True, ensure_overlay=False)
        self.assertEqual(sent, 3)
        # All 3 streamed frames share 1 persistent Spark connection!
        self.assertEqual(self.server.connections, before_conns + 1)
        hud_msgs = [m for m in self.server.messages if m.get("state") == "hud" and m.get("action") == "patch"]
        self.assertEqual(len(hud_msgs), 3)
        # Landmark pin preserved while player pin updates smoothly in place.
        last_pins = hud_msgs[-1]["pins"]
        self.assertEqual([p["id"] for p in last_pins], ["old-camp", "player"])
        self.assertAlmostEqual(last_pins[1]["x"], 0.55)
        self.assertAlmostEqual(last_pins[1]["yaw"], 120.0)
        self.assertAlmostEqual(hud_msgs[-1]["focus_x"], 0.55)

        saved = fogg.hud_load()
        self.assertEqual([p["id"] for p in saved["pins"]], ["old-camp", "player"])
        self.assertAlmostEqual(saved["pins"][1]["x"], 0.55)

    def test_voice_fast_path_and_hud_run(self):
        default_cfg = fogg.load_config(os.path.join(HERE, "config.toml"))
        routes = fogg.routes_of(default_cfg)
        self.assertTrue(fogg.hud_enabled(default_cfg))

        # When NO HUD is loaded, generic 'map' queries and creation requests fall through to LLM/harness!
        self.assertIsNone(fogg.match_local_fast_path(default_cfg, routes, "show the map"))
        self.assertIsNone(fogg.match_local_fast_path(default_cfg, routes, "create a Gothic 1 map overlay"))
        self.assertIsNone(fogg.match_local_fast_path(default_cfg, routes, "show me a map of Paris"))
        # Explicit 'hud' keyword still works even before content is loaded.
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "hud status"),
            [("hud", {"op": "status"})],
        )

        # Verify perform() dispatches internal _hud_route_spec cleanly.
        fogg.hud_show({
            "image": self.map_path,
            "title": "Valley of Mines",
            "opacity": 0.8,
            "pins": [{"id": "old-camp", "x": 0.5, "y": 0.48, "label": "Old Camp"}],
            "items": [{"text": "Mountain Fort", "done": False}],
        })
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "hide the map"),
            [("hud", {"op": "hide"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "move map to bottom right"),
            [("hud", {"op": "move", "position": "bottom right"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "make the map dimmer"),
            [("hud", {"op": "opacity", "value": "dimmer"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "zoom in on the map"),
            [("hud", {"op": "zoom", "value": "in"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "focus map on old camp"),
            [("hud", {"op": "focus", "target": "old camp"})],
        )
        self.assertEqual(
            fogg.match_local_fast_path(default_cfg, routes, "check off mountain fort"),
            [("hud", {"op": "check", "target": "mountain fort"})],
        )

        act = fogg.perform(
            default_cfg,
            fogg._hud_route_spec(),
            {"op": "move", "position": "bottom-right"},
            heard="move map to bottom right",
            dry=False,
        )
        self.assertTrue(act.get("silent"))
        self.assertEqual(fogg.hud_load()["position"], "bottom-right")

        res_focus = fogg.hud_run(self.cfg, op="focus", target="old camp")
        self.assertTrue(res_focus["silent"])
        self.assertAlmostEqual(fogg.hud_load()["focus_x"], 0.5)
        self.assertGreaterEqual(fogg.hud_load()["zoom"], 2.0)

        res_dim = fogg.hud_run(self.cfg, op="opacity", value="dimmer")
        self.assertTrue(res_dim["silent"])
        self.assertAlmostEqual(fogg.hud_load()["opacity"], 0.6)

        res_chk = fogg.hud_run(self.cfg, op="check", target="mountain")
        self.assertTrue(res_chk["silent"])
        self.assertTrue(fogg.hud_load()["items"][0]["done"])

        res_stat = fogg.hud_run(self.cfg, op="status")
        self.assertEqual(res_stat["kind"], "answer")
        self.assertIn("Valley of Mines", res_stat["answer"])
        self.assertIn("1/1 done", res_stat["answer"])

        res_hide = fogg.hud_run(self.cfg, op="hide")
        self.assertTrue(res_hide["silent"])
        self.assertFalse(fogg.hud_load()["visible"])

    def test_harness_prompt_and_help_document_hud(self):
        self.assertIn("fogg hud", fogg.HARNESS_BASE_PROMPT)
        self.assertIn("hud", fogg._HELP_INDEX)
        help_txt = fogg.format_help("hud")
        self.assertIn("WlrLayer.Overlay", help_txt)
        self.assertIn("fogg-hud", help_txt)

    def test_cache_dir_creates_owner_only_directory(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = fogg.cmd_hud(self.cfg, ["cache-dir"])
        self.assertEqual(rc, 0)
        d = out.getvalue().strip()
        self.assertTrue(os.path.isdir(d))
        self.assertEqual(d, os.path.join(self.state_dir, "hud"))

    def test_hud_qml_overlay_contract_and_bundle_wiring(self):
        hud_qml_path = os.path.join(HERE, "overlay", "HudOverlay.qml")
        spark_qml_path = os.path.join(HERE, "overlay", "SparkOverlay.qml")
        with open(hud_qml_path, encoding="utf-8") as fh:
            hud_qml = fh.read()
        with open(spark_qml_path, encoding="utf-8") as fh:
            spark_qml = fh.read()

        # Critical fullscreen gaming layer-shell invariants:
        self.assertIn("WlrLayershell.layer: WlrLayer.Overlay", hud_qml)
        self.assertIn('WlrLayershell.namespace: "fogg-hud"', hud_qml)
        self.assertIn("WlrLayershell.keyboardFocus: WlrKeyboardFocus.None", hud_qml)
        self.assertIn("mask: Region {}", hud_qml)
        self.assertIn("function applyMessage(msg)", hud_qml)
        self.assertIn("exclusionMode: ExclusionMode.Ignore", hud_qml)

        # SparkOverlay routes "state": "hud" messages into HudOverlay.
        self.assertIn('m.state === "hud"', spark_qml)
        self.assertIn("hudOverlay.applyMessage(m)", spark_qml)
        self.assertIn("HudOverlay {", spark_qml)

        # Live-reload ui-<hash>/ bundle contains byte-identical HudOverlay.qml.
        with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        bundle_dir = manifest["entryPoints"]["service"].split("/", 1)[0]
        bundled_hud = os.path.join(HERE, bundle_dir, "overlay", "HudOverlay.qml")
        self.assertTrue(os.path.isfile(bundled_hud), bundled_hud)
        with open(bundled_hud, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), hud_qml)


if __name__ == "__main__":
    unittest.main()
