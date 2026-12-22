#!/usr/bin/env python3
"""Offline unit tests for Fogg's plugin metadata store, PKGBUILD patcher, and validation."""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.realpath(__file__))
HERE = os.path.dirname(TESTS_DIR)
BIN_DIR = os.path.join(HERE, "bin")
for _p in (TESTS_DIR, BIN_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import metadata_store as ms  # noqa: E402


def _make_minimal_png(width: int = 320, height: int = 180) -> bytes:
    """Build a minimal syntactically valid PNG header + IHDR + IEND for dimension parsing tests."""
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    iend = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return sig + ihdr + iend


def _copy_minimal_repo(dst: str) -> None:
    """Copy real Fogg metadata files into a temp repo directory for isolated round-trip tests."""
    os.makedirs(os.path.join(dst, "pkgbuild"), exist_ok=True)
    os.makedirs(os.path.join(dst, "overlay"), exist_ok=True)
    os.makedirs(os.path.join(dst, "bin"), exist_ok=True)
    bundle_files = ms.get_qml_bundle_files(HERE)
    for rel in (
        "manifest.json",
        "releases.json",
        "pkgbuild/PKGBUILD",
        "README.md",
        "LICENSE",
        "TRADEMARK.md",
        "bin/check",
        *bundle_files,
    ):
        src_p = os.path.join(HERE, rel)
        dst_p = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(dst_p), exist_ok=True)
        shutil.copy2(src_p, dst_p)
    # Copy active ui-<hash>/ bundle matching manifest.json
    with open(os.path.join(dst, "manifest.json"), encoding="utf-8") as fh:
        m = json.load(fh)
    svc_ep = m["entryPoints"]["service"]
    bundle_dir = svc_ep.split("/")[0]
    shutil.copytree(os.path.join(HERE, bundle_dir), os.path.join(dst, bundle_dir))
    with open(os.path.join(dst, "preview.png"), "wb") as fh:
        fh.write(_make_minimal_png(1600, 900))


class TestMetadataStoreParsersAndSerializers(unittest.TestCase):
    def test_semver_bump_and_sort(self):
        self.assertEqual(ms.bump_semver("1.2.9", "patch"), "1.2.10")
        self.assertEqual(ms.bump_semver("1.2.9", "minor"), "1.3.0")
        self.assertEqual(ms.bump_semver("1.2.9", "major"), "2.0.0")
        self.assertEqual(
            sorted(["1.2.3", "1.2.10", "1.10.0", "2.0.0"], key=ms.semver_sort_key, reverse=True),
            ["2.0.0", "1.10.0", "1.2.10", "1.2.3"],
        )

    def test_sanitize_hook_matches_release_script(self):
        self.assertEqual(ms.sanitize_hook("  Faster <b>voice</b>\n\tunlock!  "), "Faster bvoice/b unlock!")
        self.assertEqual(ms.sanitize_hook("One-line\x07 clean\r\nhook"), "One-line clean hook")

    def test_image_dimension_parsers_png_gif_webp_jpeg(self):
        with tempfile.TemporaryDirectory() as td:
            png_p = os.path.join(td, "a.png")
            with open(png_p, "wb") as fh:
                fh.write(_make_minimal_png(1600, 900))
            self.assertEqual(ms.read_image_dimensions(png_p), ("PNG", 1600, 900))
            self.assertEqual(ms.format_aspect_ratio(1600, 900), "16:9")

            gif_p = os.path.join(td, "a.gif")
            with open(gif_p, "wb") as fh:
                fh.write(b"GIF89a" + struct.pack("<HH", 800, 600) + b"\x00\x00\x00")
            self.assertEqual(ms.read_image_dimensions(gif_p), ("GIF", 800, 600))

            # Minimal JPEG SOF0 header
            jpg_p = os.path.join(td, "a.jpg")
            sof0 = b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 720, 1280) + b"\x01\x01\x11\x00"
            with open(jpg_p, "wb") as fh:
                fh.write(b"\xff\xd8" + sof0 + b"\xff\xd9")
            self.assertEqual(ms.read_image_dimensions(jpg_p), ("JPEG", 1280, 720))

    def test_pkgbuild_parse_and_surgical_patch_preserves_valid_bash(self):
        with open(os.path.join(HERE, "pkgbuild", "PKGBUILD"), encoding="utf-8") as fh:
            raw = fh.read()
        parsed = ms.parse_pkgbuild(raw)
        self.assertEqual(parsed["pkgname"], "fogg")
        self.assertEqual(len(parsed["depends"]), 3)
        self.assertEqual(len(parsed["optdepends"]), 14)
        self.assertIn("fogg-stt.service", parsed["optdepends"][0]["reason"])
        self.assertIn("NVIDIA, AMD", parsed["optdepends"][4]["reason"])

        # Unchanged patch is byte-identical.
        self.assertEqual(ms.patch_pkgbuild(raw, parsed, original=parsed), raw)

        # Modify fields including parens, single quotes, double quotes, and desktop entries.
        edited = json.loads(json.dumps(parsed))
        edited["maintainer"] = "Teo <teo@example.com>"
        edited["pkgver"] = "9.9.9"
        edited["pkgrel"] = "2"
        edited["pkgdesc"] = 'Voice "layer" for $Omarchy'
        edited["depends"] = ["python", "wtype", "wl-clipboard", "jq"]
        edited["optdepends"].append({"package": "sox", "reason": "optional audio helper (it's neat)"})
        edited["desktop_entries"]["fogg-settings.desktop"]["Comment"] = "Configure Fogg voice & plugins"

        patched = ms.patch_pkgbuild(raw, edited, original=parsed)
        self.assertIn("pkgver=9.9.9", patched)
        self.assertIn("printf '9.9.9'", patched)
        self.assertIn('or "9.9.9")', patched)
        self.assertIn("pkgrel=2", patched)
        self.assertIn("Comment=Configure Fogg voice & plugins", patched)

        # Reparse matches edits exactly.
        reparsed = ms.parse_pkgbuild(patched)
        self.assertEqual(reparsed["maintainer"], edited["maintainer"])
        self.assertEqual(reparsed["pkgver"], "9.9.9")
        self.assertEqual(reparsed["pkgrel"], "2")
        self.assertEqual(reparsed["pkgdesc"], edited["pkgdesc"])
        self.assertEqual(reparsed["depends"], edited["depends"])
        self.assertEqual(reparsed["optdepends"][-1], {"package": "sox", "reason": "optional audio helper (it's neat)"})
        self.assertEqual(
            reparsed["desktop_entries"]["fogg-settings.desktop"]["Comment"],
            "Configure Fogg voice & plugins",
        )

        # Verify patched PKGBUILD is 100% valid bash syntax.
        r = subprocess.run(["bash", "-n"], input=patched, text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class TestMetadataStoreRoundTripAndValidation(unittest.TestCase):
    def test_roundtrip_dirty_tracking_diff_and_atomic_save(self):
        with tempfile.TemporaryDirectory(prefix="fogg-meta-test-") as td:
            _copy_minimal_repo(td)
            store = ms.MetadataStore(td)
            state = store.new_working_copy()

            self.assertEqual(store.dirty_files(state), [])
            self.assertEqual(store.dirty_sections(state), set())

            # Edit manifest, PKGBUILD, releases, and README.
            state["manifest"]["name"] = "Fogg Voice Studio"
            state["manifest"]["version"] = "9.9.9"
            state["pkgbuild"]["pkgver"] = "9.9.9"
            state["releases"]["9.9.9"] = {"hook": "New plugin metadata editor UI.", "notify": True}
            state["docs"]["TRADEMARK.md"] = state["docs"]["TRADEMARK.md"] + "\n"

            dirty = store.dirty_files(state)
            self.assertEqual(dirty, ["manifest.json", "pkgbuild/PKGBUILD", "releases.json", "TRADEMARK.md"])
            self.assertEqual(store.dirty_sections(state), {"listing", "packaging", "releases", "docs"})

            diff = store.build_diff_preview(state)
            self.assertIn("a/manifest.json", diff)
            self.assertIn("Fogg Voice Studio", diff)
            self.assertIn("a/pkgbuild/PKGBUILD", diff)
            self.assertIn("a/releases.json", diff)

            # Validation should have zero errors (and no missing-hook warning since 9.9.9 has one).
            issues = store.validate(state)
            self.assertEqual([i for i in issues if i.level == "error"], [])
            self.assertEqual([i for i in issues if i.field == "current_hook"], [])

            # Save writes only dirty files in spec order and clears dirty state.
            written = store.save(state)
            self.assertEqual(written, ["manifest.json", "releases.json", "pkgbuild/PKGBUILD", "TRADEMARK.md"])
            reloaded = store.new_working_copy()
            self.assertEqual(store.dirty_files(reloaded), [])
            self.assertEqual(reloaded["manifest"]["name"], "Fogg Voice Studio")
            self.assertEqual(reloaded["pkgbuild"]["pkgver"], "9.9.9")
            self.assertIn("9.9.9", reloaded["releases"])

            # Verify saved releases.json omits redundant notify:true and sorts descending.
            with open(os.path.join(td, "releases.json"), encoding="utf-8") as fh:
                rel_json = json.load(fh)
            self.assertEqual(list(rel_json["releases"].keys())[0], "9.9.9")
            self.assertEqual(rel_json["releases"]["9.9.9"], {"hook": "New plugin metadata editor UI."})

    def test_validation_catches_all_marketplace_and_packaging_errors(self):
        with tempfile.TemporaryDirectory(prefix="fogg-meta-val-") as td:
            _copy_minimal_repo(td)
            # Plant a duplicate preview.webp file to trigger duplicate warning.
            with open(os.path.join(td, "preview.webp"), "wb") as fh:
                fh.write(b"RIFF\x18\x00\x00\x00WEBPVP8 ")
            store = ms.MetadataStore(td)
            state = store.new_working_copy()

            state["manifest"]["id"] = "someone.else"
            state["manifest"]["version"] = "not-semver"
            state["manifest"]["description"] = "x" * 501
            state["manifest"]["entryPoints"]["service"] = "missing/Service.qml"
            state["manifest"]["barWidget"]["defaultSection"] = "top"
            state["pkgbuild"]["pkgver"] = "9.9.9"
            state["pkgbuild"]["pkgrel"] = "0"
            state["releases"]["1.2.9"] = {"hook": "a" * 185, "notify": True}
            state["docs"]["LICENSE"] = ""

            issues = store.validate(state)
            by_field = {(i.level, i.section, i.field) for i in issues}
            self.assertIn(("error", "listing", "id"), by_field)
            self.assertIn(("error", "listing", "version"), by_field)
            self.assertIn(("error", "listing", "description"), by_field)
            self.assertIn(("error", "bar", "entryPoints.service"), by_field)
            self.assertIn(("error", "bar", "barWidget.defaultSection"), by_field)
            self.assertIn(("error", "packaging", "pkgver"), by_field)
            self.assertIn(("error", "packaging", "pkgrel"), by_field)
            self.assertIn(("error", "releases", "releases.1.2.9"), by_field)
            self.assertIn(("error", "docs", "LICENSE"), by_field)
            self.assertIn(("warning", "preview", "duplicates"), by_field)

    def test_preview_replacement_stages_and_saves_atomically(self):
        with tempfile.TemporaryDirectory(prefix="fogg-meta-img-") as td:
            _copy_minimal_repo(td)
            alt_png = os.path.join(td, "new-shot.png")
            with open(alt_png, "wb") as fh:
                fh.write(_make_minimal_png(1280, 720))

            store = ms.MetadataStore(td)
            state = store.new_working_copy()
            state["preview_source"] = alt_png

            self.assertEqual(store.dirty_files(state), ["preview.png"])
            self.assertEqual(store.dirty_sections(state), {"preview"})
            self.assertIn("Binary image replacement", store.build_diff_preview(state))

            written = store.save(state)
            self.assertEqual(written, ["preview.png"])
            self.assertEqual(ms.read_image_dimensions(os.path.join(td, "preview.png")), ("PNG", 1280, 720))

    def test_preflight_rows_disk_conflicts_single_revert_and_anchors(self):
        with tempfile.TemporaryDirectory(prefix="fogg-meta-pf-") as td:
            _copy_minimal_repo(td)
            store = ms.MetadataStore(td)
            state = store.new_working_copy()

            # All 10 PKGBUILD anchors + 2 desktop entry anchors found cleanly.
            self.assertTrue(all(store.pkgbuild_anchors.values()), store.pkgbuild_anchors)

            # 8 structured Tier-A preflight rows.
            rows = store.preflight_rows(state)
            self.assertEqual(len(rows), 8)
            by_id = {r["id"]: r for r in rows}
            self.assertEqual(by_id["manifest"]["status"], "ok")
            self.assertEqual(by_id["pkgbuild"]["status"], "ok")
            self.assertEqual(by_id["bundle"]["status"], "ok")

            # Edit manifest.json and check per-file diff stats & revert.
            state["manifest"]["name"] = "Fogg Temp"
            add_c, del_c = store.file_diff_stats(state, "manifest.json")
            self.assertEqual((add_c, del_c), (1, 1))
            self.assertEqual(store.disk_conflicts(state), [])

            # Simulate an external edit on disk while manifest.json is dirty.
            with open(os.path.join(td, "manifest.json"), encoding="utf-8") as fh:
                disk_m = json.load(fh)
            disk_m["author"] = "External Edit"
            with open(os.path.join(td, "manifest.json"), "w", encoding="utf-8") as fh:
                json.dump(disk_m, fh, indent=2)
                fh.write("\n")
            self.assertEqual(store.disk_conflicts(state), ["manifest.json"])

            # Reloading single file picks up the external edit and clears dirty.
            store.reload_single_file(state, "manifest.json")
            self.assertEqual(state["manifest"]["author"], "External Edit")
            self.assertEqual(store.dirty_files(state), [])

            # Revert single file restores baseline cleanly.
            state["manifest"]["name"] = "Unsaved Name"
            self.assertIn("manifest.json", store.dirty_files(state))
            store.revert_file(state, "manifest.json")
            self.assertEqual(store.dirty_files(state), [])

    def test_entrypoint_inspector_and_cli_guards(self):
        with tempfile.TemporaryDirectory(prefix="fogg-meta-ep-") as td:
            real_f = os.path.join(td, "Service.qml")
            with open(real_f, "w", encoding="utf-8") as fh:
                fh.write("Item {}\n")
            link_f = os.path.join(td, "Link.qml")
            os.symlink(real_f, link_f)

            self.assertEqual(ms.inspect_entrypoint(td, "Service.qml"), ("ok", "✓ file"))
            self.assertEqual(ms.inspect_entrypoint(td, "Missing.qml"), ("error", "✗ missing"))
            self.assertEqual(ms.inspect_entrypoint(td, "Link.qml"), ("error", "✗ symlink"))
            self.assertEqual(ms.inspect_entrypoint(td, "../escape.qml"), ("error", "✗ unsafe path"))
            self.assertEqual(ms.inspect_entrypoint(td, "/etc/passwd"), ("error", "✗ unsafe path"))

            # Non-git directory is refused by bin/metadata CLI.
            r_ng = subprocess.run(
                [os.path.join(HERE, "bin", "metadata"), "--repo", td],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(r_ng.returncode, 0)
            self.assertIn("outside a Git checkout", r_ng.stderr)

        # ./bin/dev metadata --help works cleanly.
        r_help = subprocess.run(
            [os.path.join(HERE, "bin", "dev"), "metadata", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(r_help.returncode, 0, r_help.stderr)
        self.assertIn("--page", r_help.stdout)

        # ./bin/dev --help lists metadata subcommand.
        r_dev = subprocess.run(
            [os.path.join(HERE, "bin", "dev"), "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(r_dev.returncode, 0, r_dev.stderr)
        self.assertIn("./bin/dev metadata", r_dev.stdout)

        # ./fogg help metadata & ./fogg metadata --help work cleanly.
        r_fogg_help = subprocess.run(
            [os.path.join(HERE, "fogg"), "metadata", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(r_fogg_help.returncode, 0, r_fogg_help.stderr)
        self.assertIn("fogg metadata", r_fogg_help.stdout)

    def test_fogg_metadata_script_resolution(self):
        from _helpers import fogg

        # Resolves current checkout's bin/metadata when invoked here.
        found = fogg._resolve_metadata_script([], cwd=HERE, here=HERE)
        self.assertEqual(os.path.realpath(found), os.path.realpath(os.path.join(HERE, "bin", "metadata")))

        # Respects explicit --repo and falls back to configured dev repo when invoked from /usr/lib/fogg.
        with tempfile.TemporaryDirectory(prefix="fogg-meta-res-") as td:
            fake_prod = os.path.join(td, "prod")
            fake_dev = os.path.join(td, "dev")
            os.makedirs(fake_prod)
            os.makedirs(os.path.join(fake_dev, "bin"))
            dev_script = os.path.join(fake_dev, "bin", "metadata")
            with open(dev_script, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\n")

            self.assertEqual(
                fogg._resolve_metadata_script([], cwd=fake_prod, here=fake_prod, configured_repo=fake_dev),
                os.path.realpath(dev_script),
            )
            self.assertEqual(
                fogg._resolve_metadata_script(["--repo", fake_dev], cwd=fake_prod, here=fake_prod),
                os.path.realpath(dev_script),
            )

    def test_metadata_css_parses_cleanly_on_dark_light_and_monochrome_themes(self):
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader("fogg_bin_metadata", os.path.join(HERE, "bin", "metadata"))
        spec = importlib.util.spec_from_loader("fogg_bin_metadata", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        from ui import DEFAULT_THEME, build_theme_css

        themes = [
            DEFAULT_THEME,
            {
                **DEFAULT_THEME,
                "mode": "light",
                "background": "#eff1f5",
                "dark_background": "#e6e9ef",
                "lighter_background": "#ffffff",
                "foreground": "#4c4f69",
                "bright_foreground": "#4c4f69",
                "accent": "#1e66f5",
                "green": "#40a02b",
                "red": "#d20f39",
                "yellow": "#df8e1d",
            },
            {
                **DEFAULT_THEME,
                "background": "#121212",
                "dark_background": "#0a0a0a",
                "lighter_background": "#121212",
                "green": "#9fa5a9",
                "red": "#565d60",
            },
        ]
        try:
            import gi

            gi.require_version("Gtk", "4.0")
            from gi.repository import Gtk
        except Exception:
            self.skipTest("GTK4 bindings unavailable in this test environment")

        for theme in themes:
            css = build_theme_css(theme) + mod.build_metadata_css(theme)
            prov = Gtk.CssProvider()
            errors: list[str] = []
            prov.connect("parsing-error", lambda _p, _s, err: errors.append(err.message))
            prov.load_from_string(css)
            self.assertEqual(errors, [], f"CSS parse errors: {errors}")


if __name__ == "__main__":
    unittest.main()
