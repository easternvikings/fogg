#!/usr/bin/env python3
"""Pure-Python metadata store, parser, surgical serializer, and validator for Fogg.

Manages all repository plugin & release metadata without any GUI dependency:
  - manifest.json      (Omarchy plugin & marketplace listing metadata)
  - pkgbuild/PKGBUILD  (Arch/Omarchy package metadata & desktop entries)
  - releases.json      (per-version user update hooks & quiet-release flags)
  - preview.png        (marketplace preview image & limit validation)
  - README.md, LICENSE, TRADEMARK.md (repository docs & legal text)
"""

from __future__ import annotations

import copy
import dataclasses
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import tempfile
from typing import Any

REQUIRED_PLUGIN_ID = "easternvikings.fogg"
MANIFEST_DESC_MAX = 500
HOOK_RECOMMENDED_MAX = 140
HOOK_HARD_MAX = 180
PREVIEW_MAX_BYTES = 50 * 1024 * 1024
PREVIEW_MAX_MP = 40.0

OMARCHY_KINDS = ("service", "bar-widget", "panel")
OMARCHY_BAR_SECTIONS = ("left", "center", "right")
OMARCHY_CATEGORIES = (
    "Productivity",
    "System",
    "Media",
    "Network",
    "Utilities",
    "Audio",
    "Info",
    "Communication",
    "Development",
)
DUPLICATE_PREVIEW_NAMES = (
    "preview.webp",
    "preview.jpg",
    "preview.jpeg",
    "preview.avif",
)
QML_BUNDLE_FILES = (
    "Service.qml",
    "BarWidget.qml",
    "overlay/SparkOverlay.qml",
    "overlay/HudOverlay.qml",
    "overlay/Soundcheck.qml",
    "overlay/spark.frag.qsb",
)


def get_qml_bundle_files(repo_root: str) -> tuple[str, ...]:
    """Read QML_BUNDLE_FILES from repo_root/bin/check so bundle hashing never drifts."""
    chk_path = os.path.join(repo_root, "bin", "check")
    if os.path.isfile(chk_path):
        try:
            with open(chk_path, encoding="utf-8") as fh:
                src = fh.read()
            m = re.search(r"^QML_BUNDLE_FILES\s*=\s*\((.*?)\)", src, re.M | re.S)
            if m:
                parsed = tuple(re.findall(r'"([^"]+)"|\'([^\']+)\'', m.group(1)))
                items = tuple(a or b for a, b in parsed if (a or b))
                if items:
                    return items
        except OSError:
            pass
    return tuple(rel for rel in QML_BUNDLE_FILES if os.path.isfile(os.path.join(repo_root, rel))) or QML_BUNDLE_FILES
DOC_FILES = ("README.md", "LICENSE", "TRADEMARK.md")
DESKTOP_ENTRY_FILES = ("fogg-settings.desktop", "fogg-tutorial.desktop")
DESKTOP_ENTRY_FIELDS = ("Name", "GenericName", "Comment", "Categories")

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
STRICT_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


@dataclasses.dataclass(frozen=True)
class ValidationItem:
    level: str  # "error" | "warning" | "ok"
    section: str  # "listing" | "bar" | "releases" | "preview" | "packaging" | "docs"
    field: str
    message: str


def atomic_write_text(path: str, content: str, mode: int | None = None) -> None:
    """Atomically write UTF-8 text via a sibling temp file and os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    orig_mode = mode
    if orig_mode is None and os.path.exists(path):
        try:
            orig_mode = os.stat(path).st_mode & 0o777
        except OSError:
            orig_mode = 0o644
    fd, tmp_path = tempfile.mkstemp(prefix=".fogg-meta-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.chmod(tmp_path, orig_mode if orig_mode is not None else 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: str, payload: bytes, mode: int = 0o644) -> None:
    """Atomically write binary bytes via a sibling temp file and os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".fogg-meta-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def sanitize_hook(raw: str) -> str:
    """Sanitize a release update hook identically to ./bin/release."""
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or ""))
    s = s.replace("<", "").replace(">", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def semver_sort_key(ver: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(ver or "").strip())
    if not m:
        return (-1, -1, -1)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def bump_semver(ver: str, part: str) -> str:
    """Return a bumped X.Y.Z semver string for part in ('patch', 'minor', 'major')."""
    m = SEMVER_RE.match(str(ver or "").strip())
    if not m:
        return "0.1.0"
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def format_bytes(size_bytes: int) -> str:
    n = max(0, int(size_bytes))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a or 1


def format_aspect_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "—"
    g = _gcd(width, height)
    rw, rh = width // g, height // g
    if rw <= 32 and rh <= 32:
        return f"{rw}:{rh}"
    return f"{width / height:.2f}:1"


def read_image_dimensions(path: str) -> tuple[str, int, int]:
    """Read (format_name, width, height) from PNG, JPEG, WebP, or GIF headers without external deps."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(65536)
    except OSError:
        return ("Unknown", 0, 0)

    if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
        w, h = struct.unpack(">II", head[16:24])
        return ("PNG", int(w), int(h))

    if len(head) >= 10 and head[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", head[6:10])
        return ("GIF", int(w), int(h))

    if len(head) >= 30 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        chunk = head[12:16]
        if chunk == b"VP8X" and len(head) >= 30:
            w = 1 + int.from_bytes(head[24:27], "little")
            h = 1 + int.from_bytes(head[27:30], "little")
            return ("WebP", w, h)
        if chunk == b"VP8 " and len(head) >= 30:
            w = struct.unpack("<H", head[26:28])[0] & 0x3FFF
            h = struct.unpack("<H", head[28:30])[0] & 0x3FFF
            return ("WebP", int(w), int(h))
        if chunk == b"VP8L" and len(head) >= 25:
            bits = struct.unpack("<I", head[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return ("WebP", int(w), int(h))
        return ("WebP", 0, 0)

    if len(head) >= 4 and head[:2] == b"\xff\xd8":
        i = 2
        n = len(head)
        while i + 4 <= n:
            if head[i] != 0xFF:
                i += 1
                continue
            while i < n and head[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = head[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", head[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 7 <= n:
                    h, w = struct.unpack(">HH", head[i + 3 : i + 7])
                    return ("JPEG", int(w), int(h))
                break
            i += seg_len
        return ("JPEG", 0, 0)

    if len(head) >= 12 and head[4:8] == b"ftyp" and any(tag in head[8:24] for tag in (b"avif", b"avis")):
        return ("AVIF", 0, 0)

    return ("Unknown", 0, 0)


def inspect_preview_image(path: str, repo_root: str | None = None) -> dict[str, Any]:
    """Inspect a preview image file for dimensions, megapixels, size, and marketplace limits."""
    exists = bool(path and os.path.isfile(path))
    size_bytes = os.path.getsize(path) if exists else 0
    fmt, width, height = read_image_dimensions(path) if exists else ("Missing", 0, 0)
    mp = (width * height) / 1_000_000.0 if (width > 0 and height > 0) else 0.0
    duplicates: list[str] = []
    if repo_root and os.path.isdir(repo_root):
        for name in DUPLICATE_PREVIEW_NAMES:
            if os.path.isfile(os.path.join(repo_root, name)):
                duplicates.append(name)
    return {
        "exists": exists,
        "path": path,
        "filename": os.path.basename(path) if path else "",
        "format": fmt,
        "width": width,
        "height": height,
        "megapixels": mp,
        "aspect": format_aspect_ratio(width, height),
        "size_bytes": size_bytes,
        "size_human": format_bytes(size_bytes),
        "within_size_limit": size_bytes <= PREVIEW_MAX_BYTES,
        "within_mp_limit": mp <= PREVIEW_MAX_MP,
        "duplicates": duplicates,
    }


def _convert_image_to_png_bytes(src_path: str) -> bytes:
    """Return PNG bytes for src_path; passes PNG through verbatim or converts JPEG/WebP/etc."""
    with open(src_path, "rb") as fh:
        raw = fh.read()
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return raw

    # Try PyGObject GdkPixbuf first (already present in GTK4 UI runtime).
    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        pb = GdkPixbuf.Pixbuf.new_from_file(src_path)
        ok, buf = pb.save_to_bufferv("png", [], [])
        if ok and buf:
            return bytes(buf)
    except Exception:
        pass

    # Fallback to ffmpeg if installed.
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        with tempfile.NamedTemporaryFile(prefix="fogg-preview-", suffix=".png", delete=False) as tf:
            out_tmp = tf.name
        try:
            r = subprocess.run(
                [ffmpeg_bin, "-y", "-i", src_path, "-frames:v", "1", out_tmp],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if r.returncode == 0 and os.path.isfile(out_tmp):
                with open(out_tmp, "rb") as fh:
                    return fh.read()
        finally:
            try:
                os.unlink(out_tmp)
            except OSError:
                pass

    raise ValueError(f"Could not convert {os.path.basename(src_path)} to PNG (supply a .png file directly)")


# ---------------------------------------------------------------- manifest.json


def serialize_manifest(data: dict[str, Any]) -> str:
    """Serialize manifest.json with consistent 2-space UTF-8 formatting."""
    out = copy.deepcopy(data)
    if out.get("keepLoaded") is False or out.get("keepLoaded") is None:
        out.pop("keepLoaded", None)
    bw = out.get("barWidget")
    if isinstance(bw, dict) and not str(bw.get("settingsForm") or "").strip():
        bw.pop("settingsForm", None)
    return json.dumps(out, indent=2, ensure_ascii=False) + "\n"


def compute_qml_bundle_status(repo_root: str, manifest: dict[str, Any]) -> dict[str, Any]:
    """Check content-hashed ui-<hash>/ live-reload QML bundle freshness (mirrors bin/check)."""
    bundle_files = get_qml_bundle_files(repo_root)
    h = hashlib.sha256()
    missing_sources: list[str] = []
    for rel in bundle_files:
        src = os.path.join(repo_root, rel)
        if not os.path.isfile(src):
            missing_sources.append(rel)
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        with open(src, "rb") as fh:
            h.update(fh.read())
        h.update(b"\0")

    if missing_sources:
        return {
            "fresh": False,
            "expected_dir": "",
            "existing_dirs": [],
            "reasons": [f"Missing canonical file: {m}" for m in missing_sources],
        }

    expected_dir = f"ui-{h.hexdigest()[:8]}"
    existing_dirs = sorted(
        entry
        for entry in os.listdir(repo_root)
        if re.fullmatch(r"ui-[0-9a-f]{6,}", entry) and os.path.isdir(os.path.join(repo_root, entry))
    )
    eps = manifest.get("entryPoints") if isinstance(manifest.get("entryPoints"), dict) else {}
    reasons: list[str] = []
    if existing_dirs != [expected_dir]:
        reasons.append(f"Expected single {expected_dir}/ (found {existing_dirs or 'none'})")
    if eps.get("service") != f"{expected_dir}/Service.qml":
        reasons.append(f"entryPoints.service is {eps.get('service')!r} (expected {expected_dir}/Service.qml)")
    if eps.get("barWidget") != f"{expected_dir}/BarWidget.qml":
        reasons.append(f"entryPoints.barWidget is {eps.get('barWidget')!r} (expected {expected_dir}/BarWidget.qml)")
    if not reasons:
        for rel in bundle_files:
            src = os.path.join(repo_root, rel)
            dst = os.path.join(repo_root, expected_dir, rel)
            if not os.path.isfile(dst) or os.path.islink(dst):
                reasons.append(f"Missing {expected_dir}/{rel}")
            else:
                with open(src, "rb") as sf, open(dst, "rb") as df:
                    if sf.read() != df.read():
                        reasons.append(f"Out-of-sync {expected_dir}/{rel}")
    return {
        "fresh": len(reasons) == 0,
        "expected_dir": expected_dir,
        "existing_dirs": existing_dirs,
        "reasons": reasons,
    }


# ---------------------------------------------------------------- releases.json


def normalize_releases(raw_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalize releases.json entries into {ver: {'hook': str, 'notify': bool}}."""
    out: dict[str, dict[str, Any]] = {}
    releases = raw_data.get("releases") if isinstance(raw_data, dict) else {}
    if not isinstance(releases, dict):
        return out
    for ver, val in releases.items():
        vk = str(ver).strip()
        if not vk:
            continue
        if isinstance(val, str):
            hook = sanitize_hook(val)
            out[vk] = {"hook": hook, "notify": bool(hook)}
        elif isinstance(val, dict):
            hook = str(val.get("hook") or "")
            notify = bool(val.get("notify", bool(hook.strip())))
            out[vk] = {"hook": hook, "notify": notify}
    return dict(sorted(out.items(), key=lambda kv: semver_sort_key(kv[0]), reverse=True))


def serialize_releases(entries: dict[str, dict[str, Any]]) -> str:
    """Serialize releases.json identically to ./bin/release (descending semver)."""
    ordered: dict[str, dict[str, Any]] = {}
    for ver in sorted(entries.keys(), key=semver_sort_key, reverse=True):
        item = entries[ver] or {}
        hook = sanitize_hook(str(item.get("hook") or ""))
        notify = bool(item.get("notify", bool(hook)))
        if notify and hook:
            ordered[ver] = {"hook": hook}
        else:
            ordered[ver] = {"hook": hook, "notify": False}
    payload = {"schemaVersion": 1, "releases": ordered}
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


# ------------------------------------------------------------ pkgbuild/PKGBUILD


def _bash_dq_escape(value: str) -> str:
    s = str(value or "")
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return s


def _bash_dq_unescape(value: str) -> str:
    s = str(value or "")
    s = s.replace('\\"', '"').replace("\\$", "$").replace("\\`", "`").replace("\\\\", "\\")
    return s


def _bash_sq_quote(value: str) -> str:
    return "'" + str(value or "").replace("'", "'\\''") + "'"


def _find_bash_array_span(raw_text: str, var_name: str) -> tuple[int, int, int, int] | None:
    """Locate (full_start, inner_start, inner_end, full_end) of a bash array assignment,
    respecting single/double quotes, backslash escapes, and comments."""
    m = re.search(rf"^{re.escape(var_name)}=\(", raw_text, re.M)
    if not m:
        return None
    full_start = m.start()
    inner_start = m.end()
    i = inner_start
    n = len(raw_text)
    in_sq = False
    in_dq = False
    in_comment = False
    escaped = False
    while i < n:
        ch = raw_text[i]
        if in_comment:
            if ch == "\n":
                in_comment = False
        elif in_sq:
            if ch == "'":
                in_sq = False
        elif in_dq:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_dq = False
        else:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "#":
                in_comment = True
            elif ch == "'":
                in_sq = True
            elif ch == '"':
                in_dq = True
            elif ch == ")":
                return (full_start, inner_start, i, i + 1)
        i += 1
    return None


def _parse_bash_array(raw_text: str, var_name: str) -> list[str]:
    span = _find_bash_array_span(raw_text, var_name)
    if not span:
        return []
    body = raw_text[span[1] : span[2]]
    try:
        return shlex.split(body, comments=True, posix=True)
    except ValueError:
        return []


def _replace_bash_array(raw_text: str, var_name: str, replacement: str) -> str:
    span = _find_bash_array_span(raw_text, var_name)
    if not span:
        return raw_text
    return raw_text[: span[0]] + replacement + raw_text[span[3] :]


def _format_bash_array(var_name: str, items: list[str], *, multiline: bool) -> str:
    if not items:
        return f"{var_name}=()"
    quoted = [_bash_sq_quote(x) for x in items]
    if not multiline:
        return f"{var_name}=({' '.join(quoted)})"
    inner = "\n".join(f"  {q}" for q in quoted)
    return f"{var_name}=(\n{inner}\n)"


def _parse_scalar(raw_text: str, var_name: str) -> str:
    m = re.search(rf"^{re.escape(var_name)}=([^\n]+)", raw_text, re.M)
    if not m:
        return ""
    val = m.group(1).strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return _bash_dq_unescape(val[1:-1])
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1]
    return val


def _parse_desktop_entries(raw_text: str) -> dict[str, dict[str, str]]:
    entries: dict[str, dict[str, str]] = {}
    for fname in DESKTOP_ENTRY_FILES:
        pat = re.compile(
            rf'(cat\s*>\s*"\$pkgdir/usr/share/applications/{re.escape(fname)}"\s*<<\'EOF\'\n)(.*?)(\nEOF)',
            re.S,
        )
        m = pat.search(raw_text)
        fields: dict[str, str] = {k: "" for k in DESKTOP_ENTRY_FIELDS}
        if m:
            for line in m.group(2).splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    if k in fields:
                        fields[k] = v
        entries[fname] = fields
    return entries


def parse_pkgbuild(raw_text: str) -> dict[str, Any]:
    """Parse editable metadata fields from pkgbuild/PKGBUILD."""
    maint_m = re.search(r"^#\s*Maintainer:\s*(.*)$", raw_text, re.M)
    raw_optdeps = _parse_bash_array(raw_text, "optdepends")
    optdepends: list[dict[str, str]] = []
    for item in raw_optdeps:
        if ":" in item:
            pkg, desc = item.split(":", 1)
            optdepends.append({"package": pkg.strip(), "reason": desc.strip()})
        else:
            optdepends.append({"package": item.strip(), "reason": ""})

    return {
        "maintainer": maint_m.group(1).strip() if maint_m else "",
        "pkgname": _parse_scalar(raw_text, "pkgname"),
        "pkgver": _parse_scalar(raw_text, "pkgver"),
        "pkgrel": _parse_scalar(raw_text, "pkgrel") or "1",
        "pkgdesc": _parse_scalar(raw_text, "pkgdesc"),
        "arch": _parse_bash_array(raw_text, "arch") or ["any"],
        "url": _parse_scalar(raw_text, "url"),
        "license": _parse_bash_array(raw_text, "license") or ["MIT"],
        "depends": _parse_bash_array(raw_text, "depends"),
        "optdepends": optdepends,
        "desktop_entries": _parse_desktop_entries(raw_text),
    }


def _replace_line(raw_text: str, pattern: str, replacement: str) -> str:
    return re.sub(pattern, lambda _m: replacement, raw_text, count=1, flags=re.M)


def patch_pkgbuild(raw_text: str, data: dict[str, Any], original: dict[str, Any] | None = None) -> str:
    """Surgically patch metadata fields in pkgbuild/PKGBUILD without disturbing bash functions."""
    orig = original if original is not None else parse_pkgbuild(raw_text)
    if data == orig:
        return raw_text

    out = raw_text

    if data.get("maintainer") != orig.get("maintainer"):
        maint = str(data.get("maintainer") or "").strip()
        if re.search(r"^#\s*Maintainer:.*$", out, re.M):
            out = _replace_line(out, r"^#\s*Maintainer:.*$", f"# Maintainer: {maint}")
        elif maint:
            out = f"# Maintainer: {maint}\n" + out

    if data.get("pkgname") != orig.get("pkgname"):
        pkgname = str(data.get("pkgname") or "").strip()
        out = _replace_line(out, r"^pkgname=.*$", f"pkgname={pkgname}")

    if data.get("pkgver") != orig.get("pkgver"):
        pkgver = str(data.get("pkgver") or "").strip()
        out = _replace_line(out, r"^pkgver=.*$", f"pkgver={pkgver}")
        # Keep _manifest_ver() fallback aligned when version changes.
        out = re.sub(
            r"(<<'PY'\s*\|\|\s*printf\s+')[^']+(')",
            lambda m: f"{m.group(1)}{pkgver}{m.group(2)}",
            out,
            count=1,
        )
        out = re.sub(
            r'(\.get\("version"\)\s+or\s+")[^"]+("\))',
            lambda m: f"{m.group(1)}{pkgver}{m.group(2)}",
            out,
            count=1,
        )

    if str(data.get("pkgrel")) != str(orig.get("pkgrel")):
        pkgrel = str(data.get("pkgrel") or "1").strip()
        out = _replace_line(out, r"^pkgrel=.*$", f"pkgrel={pkgrel}")

    if data.get("pkgdesc") != orig.get("pkgdesc"):
        out = _replace_line(out, r"^pkgdesc=.*$", f'pkgdesc="{_bash_dq_escape(str(data.get("pkgdesc") or ""))}"')

    if data.get("arch") != orig.get("arch"):
        arch_items = [str(a).strip() for a in (data.get("arch") or []) if str(a).strip()]
        out = _replace_bash_array(out, "arch", _format_bash_array("arch", arch_items, multiline=False))

    if data.get("url") != orig.get("url"):
        out = _replace_line(out, r"^url=.*$", f'url="{_bash_dq_escape(str(data.get("url") or ""))}"')

    if data.get("license") != orig.get("license"):
        lic_items = [str(x).strip() for x in (data.get("license") or []) if str(x).strip()]
        out = _replace_bash_array(out, "license", _format_bash_array("license", lic_items, multiline=False))

    if data.get("depends") != orig.get("depends"):
        dep_items = [str(x).strip() for x in (data.get("depends") or []) if str(x).strip()]
        out = _replace_bash_array(out, "depends", _format_bash_array("depends", dep_items, multiline=True))

    if data.get("optdepends") != orig.get("optdepends"):
        opt_strings: list[str] = []
        for row in data.get("optdepends") or []:
            if isinstance(row, dict):
                pkg = str(row.get("package") or "").strip()
                reason = str(row.get("reason") or "").strip()
                if pkg:
                    opt_strings.append(f"{pkg}: {reason}" if reason else pkg)
            elif isinstance(row, str) and row.strip():
                opt_strings.append(row.strip())
        out = _replace_bash_array(out, "optdepends", _format_bash_array("optdepends", opt_strings, multiline=True))

    if data.get("desktop_entries") != orig.get("desktop_entries"):
        for fname in DESKTOP_ENTRY_FILES:
            new_fields = (data.get("desktop_entries") or {}).get(fname) or {}
            old_fields = (orig.get("desktop_entries") or {}).get(fname) or {}
            if new_fields == old_fields:
                continue
            pat = re.compile(
                rf'(cat\s*>\s*"\$pkgdir/usr/share/applications/{re.escape(fname)}"\s*<<\'EOF\'\n)(.*?)(\nEOF)',
                re.S,
            )

            def _patch_block(m, nf=new_fields):
                lines = []
                seen = set()
                for ln in m.group(2).splitlines():
                    if "=" in ln:
                        k, _v = ln.split("=", 1)
                        if k in DESKTOP_ENTRY_FIELDS and k in nf:
                            val = str(nf[k] or "").replace("\r", " ").replace("\n", " ").strip()
                            lines.append(f"{k}={val}")
                            seen.add(k)
                            continue
                    lines.append(ln)
                for k in DESKTOP_ENTRY_FIELDS:
                    if k not in seen and str(nf.get(k) or "").strip():
                        lines.append(f"{k}={str(nf[k]).strip()}")
                return m.group(1) + "\n".join(lines) + m.group(3)

            out = pat.sub(_patch_block, out, count=1)

    return out


# ------------------------------------------------------------ Docs / README / Legal


def inspect_doc_stats(name: str, text: str, exists: bool = True) -> dict[str, Any]:
    lines = text.splitlines()
    words = len(re.findall(r"\S+", text))
    info: dict[str, Any] = {
        "name": name,
        "exists": exists,
        "lines": len(lines),
        "words": words,
        "chars": len(text),
        "size_human": format_bytes(len(text.encode("utf-8"))),
    }
    if name == "README.md":
        title = ""
        tagline = ""
        for ln in lines[:25]:
            s = ln.strip()
            if not title and s.startswith("# "):
                title = s[2:].strip()
            elif title and not tagline and s and not s.startswith(("```", "<", "!", "[")):
                tagline = re.sub(r"[*_`]+", "", s).strip()
                break
        info["title"] = title
        info["tagline"] = tagline
    elif name == "LICENSE":
        first = lines[0].strip() if lines else ""
        copy_line = next((ln.strip() for ln in lines[:10] if "copyright" in ln.lower()), "")
        info["license_header"] = first
        info["copyright"] = copy_line
    return info


def inspect_entrypoint(repo_root: str, rel: str) -> tuple[str, str]:
    """Return (status, label) for an entryPoint relative path."""
    rel_s = str(rel or "").strip()
    if not rel_s:
        return ("error", "✗ empty")
    if os.path.isabs(rel_s) or ".." in rel_s.replace("\\", "/").split("/"):
        return ("error", "✗ unsafe path")
    abs_p = os.path.join(repo_root, rel_s)
    if os.path.islink(abs_p):
        return ("error", "✗ symlink")
    if not os.path.isfile(abs_p):
        return ("error", "✗ missing")
    return ("ok", "✓ file")


def is_git_worktree(repo_root: str) -> bool:
    """Return True if repo_root is inside a Git working tree (refuses read-only /usr/lib/fogg)."""
    dot_git = os.path.join(repo_root, ".git")
    if os.path.exists(dot_git):
        return True
    try:
        r = subprocess.run(
            ["git", "-C", repo_root, "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return r.returncode == 0 and r.stdout.strip() == "true"
    except Exception:
        return False


def pkgbuild_anchor_status(raw_text: str) -> dict[str, bool]:
    """Verify each PKGBUILD metadata anchor appears exactly once before allowing edits."""
    status: dict[str, bool] = {
        "maintainer": len(re.findall(r"^#\s*Maintainer:.*$", raw_text, re.M)) == 1,
        "pkgname": len(re.findall(r"^pkgname=[^\n]+", raw_text, re.M)) == 1,
        "pkgver": len(re.findall(r"^pkgver=[^\n]+", raw_text, re.M)) == 1,
        "pkgrel": len(re.findall(r"^pkgrel=[^\n]+", raw_text, re.M)) == 1,
        "pkgdesc": len(re.findall(r"^pkgdesc=[^\n]+", raw_text, re.M)) == 1,
        "url": len(re.findall(r"^url=[^\n]+", raw_text, re.M)) == 1,
        "arch": _find_bash_array_span(raw_text, "arch") is not None,
        "license": _find_bash_array_span(raw_text, "license") is not None,
        "depends": _find_bash_array_span(raw_text, "depends") is not None,
        "optdepends": _find_bash_array_span(raw_text, "optdepends") is not None,
    }
    for fname in DESKTOP_ENTRY_FILES:
        pat = re.compile(
            rf'cat\s*>\s*"\$pkgdir/usr/share/applications/{re.escape(fname)}"\s*<<\'EOF\'\n.*?\nEOF',
            re.S,
        )
        status[fname] = len(pat.findall(raw_text)) == 1
    return status


def _sha256_file(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _read_text_safe(path: str) -> tuple[str, bool, bool]:
    """Return (text, exists, utf8_ok) for a repository text file."""
    if not os.path.isfile(path):
        return ("", False, True)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        return (raw.decode("utf-8"), True, True)
    except UnicodeDecodeError:
        return (raw.decode("utf-8", errors="replace"), True, False)
    except OSError:
        return ("", False, False)


# ------------------------------------------------------------ MetadataStore


class MetadataStore:
    """Loads, tracks, diffs, validates, and atomically saves all Fogg plugin metadata."""

    SAVE_ORDER = (
        "preview.png",
        "manifest.json",
        "releases.json",
        "pkgbuild/PKGBUILD",
        *DOC_FILES,
    )

    def __init__(self, repo_root: str) -> None:
        self.repo_root = os.path.realpath(repo_root)
        self.baseline: dict[str, Any] = {}
        self._raw_files: dict[str, str] = {}
        self._doc_meta: dict[str, dict[str, bool]] = {}
        self._preview_sha256: str = ""
        self.pkgbuild_anchors: dict[str, bool] = {}
        self.load()

    def path_of(self, rel: str) -> str:
        return os.path.join(self.repo_root, rel)

    def _load_one_file(self, rel: str) -> None:
        p = self.path_of(rel)
        if rel == "manifest.json":
            if os.path.isfile(p):
                with open(p, encoding="utf-8") as fh:
                    raw = fh.read()
                manifest = json.loads(raw)
            else:
                raw = ""
                manifest = {"schemaVersion": 1, "id": REQUIRED_PLUGIN_ID, "kinds": [], "entryPoints": {}, "barWidget": {}}
            manifest.setdefault("schemaVersion", 1)
            manifest.setdefault("kinds", [])
            manifest.setdefault("entryPoints", {})
            manifest.setdefault("barWidget", {})
            self._raw_files[rel] = raw
            self.baseline["manifest"] = copy.deepcopy(manifest)
        elif rel == "pkgbuild/PKGBUILD":
            if os.path.isfile(p):
                with open(p, encoding="utf-8") as fh:
                    raw = fh.read()
            else:
                raw = ""
            self._raw_files[rel] = raw
            self.pkgbuild_anchors = pkgbuild_anchor_status(raw)
            self.baseline["pkgbuild"] = parse_pkgbuild(raw)
        elif rel == "releases.json":
            if os.path.isfile(p):
                with open(p, encoding="utf-8") as fh:
                    raw = fh.read()
                releases = normalize_releases(json.loads(raw))
            else:
                raw = ""
                releases = {}
            self._raw_files[rel] = raw
            self.baseline["releases"] = copy.deepcopy(releases)
        elif rel in DOC_FILES:
            txt, exists, utf8_ok = _read_text_safe(p)
            self._raw_files[rel] = txt
            self._doc_meta[rel] = {"exists": exists, "utf8_ok": utf8_ok}
            self.baseline.setdefault("docs", {})[rel] = txt
        elif rel == "preview.png":
            self._preview_sha256 = _sha256_file(p)
            self.baseline["preview_source"] = None
            self.baseline["preview_info"] = inspect_preview_image(p, self.repo_root)

    def load(self) -> dict[str, Any]:
        """Load fresh metadata snapshot from disk."""
        self.baseline = {"docs": {}}
        self._raw_files = {}
        self._doc_meta = {}
        for rel in ("manifest.json", "pkgbuild/PKGBUILD", "releases.json", *DOC_FILES, "preview.png"):
            self._load_one_file(rel)
        return self.new_working_copy()

    def reload_single_file(self, state: dict[str, Any], rel: str) -> None:
        """Reload one managed file from disk into both baseline and working state."""
        self._load_one_file(rel)
        self.revert_file(state, rel)

    def revert_file(self, state: dict[str, Any], rel: str) -> None:
        """Revert one managed file in working state back to its loaded baseline."""
        if rel == "manifest.json":
            state["manifest"] = copy.deepcopy(self.baseline["manifest"])
        elif rel == "pkgbuild/PKGBUILD":
            state["pkgbuild"] = copy.deepcopy(self.baseline["pkgbuild"])
        elif rel == "releases.json":
            state["releases"] = copy.deepcopy(self.baseline["releases"])
        elif rel in DOC_FILES:
            state.setdefault("docs", {})[rel] = self.baseline["docs"].get(rel, "")
        elif rel == "preview.png":
            state["preview_source"] = None
            state["preview_info"] = copy.deepcopy(self.baseline["preview_info"])

    def doc_exists(self, doc_name: str) -> bool:
        return bool(self._doc_meta.get(doc_name, {}).get("exists", False))

    def doc_utf8_ok(self, doc_name: str) -> bool:
        return bool(self._doc_meta.get(doc_name, {}).get("utf8_ok", True))

    def new_working_copy(self) -> dict[str, Any]:
        return copy.deepcopy(self.baseline)

    def render_files(self, state: dict[str, Any]) -> dict[str, str]:
        """Render serialized text for every managed text file from in-memory state."""
        manifest_text = (
            self._raw_files["manifest.json"]
            if state["manifest"] == self.baseline["manifest"] and self._raw_files["manifest.json"]
            else serialize_manifest(state["manifest"])
        )
        pkgbuild_text = patch_pkgbuild(
            self._raw_files["pkgbuild/PKGBUILD"],
            state["pkgbuild"],
            original=self.baseline["pkgbuild"],
        )
        releases_text = (
            self._raw_files["releases.json"]
            if state["releases"] == self.baseline["releases"] and self._raw_files["releases.json"]
            else serialize_releases(state["releases"])
        )
        rendered: dict[str, str] = {
            "manifest.json": manifest_text,
            "pkgbuild/PKGBUILD": pkgbuild_text,
            "releases.json": releases_text,
        }
        for doc_name in DOC_FILES:
            rendered[doc_name] = str((state.get("docs") or {}).get(doc_name, ""))
        return rendered

    def dirty_files(self, state: dict[str, Any]) -> list[str]:
        """Return ordered list of repo-relative file paths that differ from baseline."""
        rendered = self.render_files(state)
        dirty: list[str] = []
        for rel in ("manifest.json", "pkgbuild/PKGBUILD", "releases.json", *DOC_FILES):
            if rendered[rel] != self._raw_files.get(rel, ""):
                dirty.append(rel)
        if state.get("preview_source"):
            dirty.append("preview.png")
        return dirty

    def file_diff_stats(self, state: dict[str, Any], rel: str) -> tuple[int, int]:
        """Return (added_lines, removed_lines) for a single text file, or (1, 1) for preview.png."""
        if rel == "preview.png":
            return (1, 1) if state.get("preview_source") else (0, 0)
        rendered = self.render_files(state)
        old_lines = self._raw_files.get(rel, "").splitlines()
        new_lines = rendered.get(rel, "").splitlines()
        if old_lines == new_lines:
            return (0, 0)
        added = removed = 0
        for line in difflib.unified_diff(old_lines, new_lines, n=0):
            if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
                continue
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1
        return (added, removed)

    def file_diff_text(self, state: dict[str, Any], rel: str) -> str:
        """Return unified diff string for one managed file."""
        if rel == "preview.png":
            if not state.get("preview_source"):
                return ""
            src = str(state["preview_source"])
            info = inspect_preview_image(src)
            old_info = self.baseline.get("preview_info") or {}
            return (
                f"--- a/preview.png ({old_info.get('width', 0)}×{old_info.get('height', 0)}, {old_info.get('size_human', '0 B')})\n"
                f"+++ b/preview.png ({info['width']}×{info['height']}, {info['size_human']})\n"
                f"@@ Binary image replacement @@\n"
                f"+ Source: {src} ({info['format']} {info['width']}×{info['height']}, {info['size_human']})"
            )
        rendered = self.render_files(state)
        old_txt = self._raw_files.get(rel, "")
        new_txt = rendered.get(rel, "")
        if old_txt == new_txt:
            return ""
        return "".join(
            difflib.unified_diff(
                old_txt.splitlines(keepends=True),
                new_txt.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                n=3,
            )
        ).rstrip("\n")

    def disk_conflicts(self, state: dict[str, Any]) -> list[str]:
        """Return list of dirty files whose on-disk contents changed since baseline load."""
        conflicts: list[str] = []
        for rel in self.dirty_files(state):
            p = self.path_of(rel)
            if rel == "preview.png":
                if _sha256_file(p) != self._preview_sha256:
                    conflicts.append(rel)
            else:
                disk_txt, exists, _ = _read_text_safe(p)
                base_txt = self._raw_files.get(rel, "")
                if (exists and disk_txt != base_txt) or (not exists and base_txt != ""):
                    conflicts.append(rel)
        return conflicts

    def dirty_sections(self, state: dict[str, Any]) -> set[str]:
        """Return sidebar section IDs that have unsaved edits."""
        sections: set[str] = set()
        m_cur = state["manifest"]
        m_base = self.baseline["manifest"]
        listing_keys = ("name", "version", "id", "author", "license", "homepage", "description", "kinds", "keepLoaded")
        if any(m_cur.get(k) != m_base.get(k) for k in listing_keys):
            sections.add("listing")
        if m_cur.get("barWidget") != m_base.get("barWidget") or m_cur.get("entryPoints") != m_base.get("entryPoints"):
            sections.add("bar")
        if state["releases"] != self.baseline["releases"]:
            sections.add("releases")
        if state.get("preview_source"):
            sections.add("preview")
        if state["pkgbuild"] != self.baseline["pkgbuild"]:
            sections.add("packaging")
        if state["docs"] != self.baseline["docs"]:
            sections.add("docs")
        return sections

    def build_diff_preview(self, state: dict[str, Any]) -> str:
        """Build a clean unified diff across all pending edits."""
        chunks: list[str] = []
        for rel in self.dirty_files(state):
            txt = self.file_diff_text(state, rel)
            if txt:
                chunks.append(txt)
        return "\n\n".join(chunks)

    def save(self, state: dict[str, Any]) -> list[str]:
        """Atomically persist only modified files in spec order and refresh the baseline."""
        dirty = set(self.dirty_files(state))
        if not dirty:
            return []
        ordered_dirty = [rel for rel in self.SAVE_ORDER if rel in dirty]
        rendered = self.render_files(state)
        written: list[str] = []
        for rel in ordered_dirty:
            if rel == "preview.png":
                src = str(state.get("preview_source") or "")
                if not src or not os.path.isfile(src):
                    raise ValueError(f"Replacement preview image not found: {src}")
                info = inspect_preview_image(src)
                if not info["within_size_limit"]:
                    raise ValueError(f"Preview image exceeds 50 MB limit ({info['size_human']})")
                if not info["within_mp_limit"]:
                    raise ValueError(f"Preview image exceeds 40 MP limit ({info['megapixels']:.1f} MP)")
                png_bytes = _convert_image_to_png_bytes(src)
                if len(png_bytes) > PREVIEW_MAX_BYTES:
                    raise ValueError(f"Converted preview.png exceeds 50 MB limit ({format_bytes(len(png_bytes))})")
                atomic_write_bytes(self.path_of("preview.png"), png_bytes, mode=0o644)
                written.append("preview.png")
            else:
                atomic_write_text(self.path_of(rel), rendered[rel])
                written.append(rel)
        self.load()
        return written

    def validate(self, state: dict[str, Any]) -> list[ValidationItem]:
        """Validate all in-memory metadata using exact bin/check & bin/release rules."""
        items: list[ValidationItem] = []
        m = state.get("manifest") or {}
        pb = state.get("pkgbuild") or {}
        rels = state.get("releases") or {}
        docs = state.get("docs") or {}

        # --- 1. Listing / manifest.json ---
        if m.get("schemaVersion") != 1:
            items.append(ValidationItem("error", "listing", "schemaVersion", "manifest.json schemaVersion must be 1"))

        pid = str(m.get("id") or "").strip()
        if pid != REQUIRED_PLUGIN_ID:
            items.append(
                ValidationItem(
                    "error",
                    "listing",
                    "id",
                    f"manifest.json id must remain '{REQUIRED_PLUGIN_ID}' for plugins.omarchy.org (got {pid!r})",
                )
            )

        name = str(m.get("name") or "").strip()
        if not name:
            items.append(ValidationItem("error", "listing", "name", "Plugin name cannot be empty"))

        ver = str(m.get("version") or "").strip()
        if not SEMVER_RE.match(ver):
            items.append(ValidationItem("error", "listing", "version", f"Invalid semver version: {ver!r} (expected X.Y.Z)"))

        if not str(m.get("author") or "").strip():
            items.append(ValidationItem("error", "listing", "author", "Author cannot be empty"))

        if not str(m.get("license") or "").strip():
            items.append(ValidationItem("warning", "listing", "license", "License field is empty"))

        homepage = str(m.get("homepage") or "").strip()
        if homepage and not re.match(r"^https?://\S+$", homepage):
            items.append(ValidationItem("warning", "listing", "homepage", "Homepage should be an http(s):// URL"))

        desc = str(m.get("description") or "")
        if not desc.strip():
            items.append(ValidationItem("error", "listing", "description", "Marketplace description cannot be empty"))
        elif len(desc) > MANIFEST_DESC_MAX:
            items.append(
                ValidationItem(
                    "error",
                    "listing",
                    "description",
                    f"Description exceeds {MANIFEST_DESC_MAX}-char marketplace limit ({len(desc)} chars)",
                )
            )

        kinds = m.get("kinds") or []
        if not isinstance(kinds, list) or not kinds:
            items.append(ValidationItem("error", "listing", "kinds", "Select at least one Omarchy plugin kind"))
        else:
            for k in kinds:
                if k not in OMARCHY_KINDS:
                    items.append(ValidationItem("warning", "listing", "kinds", f"Unusual plugin kind: {k!r}"))

        # --- 2. Bar Widget & Entry Points ---
        bw = m.get("barWidget") if isinstance(m.get("barWidget"), dict) else {}
        if "bar-widget" in kinds:
            if not str(bw.get("displayName") or "").strip():
                items.append(ValidationItem("error", "bar", "barWidget.displayName", "Bar widget displayName is required"))
            if not str(bw.get("description") or "").strip():
                items.append(ValidationItem("warning", "bar", "barWidget.description", "Bar widget description is empty"))
            sec = str(bw.get("defaultSection") or "right")
            if sec not in OMARCHY_BAR_SECTIONS:
                items.append(
                    ValidationItem("error", "bar", "barWidget.defaultSection", f"Invalid defaultSection {sec!r} (left/center/right)")
                )

        eps = m.get("entryPoints") if isinstance(m.get("entryPoints"), dict) else {}
        if not eps:
            items.append(ValidationItem("error", "bar", "entryPoints", "At least one QML entryPoint is required"))
        for key, rel in eps.items():
            rel_s = str(rel or "").strip()
            if not rel_s:
                items.append(ValidationItem("error", "bar", f"entryPoints.{key}", f"entryPoints.{key} path is empty"))
                continue
            if os.path.isabs(rel_s) or ".." in rel_s.split("/"):
                items.append(ValidationItem("error", "bar", f"entryPoints.{key}", f"entryPoints.{key} must be a safe relative path"))
                continue
            ep_abs = self.path_of(rel_s)
            if not os.path.isfile(ep_abs) or os.path.islink(ep_abs):
                items.append(
                    ValidationItem("error", "bar", f"entryPoints.{key}", f"entryPoints.{key} ({rel_s}) missing or is a symlink")
                )

        bundle = compute_qml_bundle_status(self.repo_root, m)
        if not bundle["fresh"]:
            items.append(
                ValidationItem(
                    "warning",
                    "bar",
                    "qml_bundle",
                    "QML live-reload bundle needs sync: " + "; ".join(bundle["reasons"]),
                )
            )

        # --- 3. Releases / releases.json ---
        for rk, rv in rels.items():
            if not STRICT_SEMVER_RE.match(str(rk)):
                items.append(
                    ValidationItem("error", "releases", f"releases.{rk}", f"Release key {rk!r} must be strict X.Y.Z semver")
                )
            hook_raw = str((rv or {}).get("hook") or "")
            if "\n" in hook_raw or "\r" in hook_raw:
                items.append(ValidationItem("error", "releases", f"releases.{rk}", f"v{rk} hook must be a single line"))
            hook_clean = sanitize_hook(hook_raw)
            if len(hook_clean) > HOOK_HARD_MAX:
                items.append(
                    ValidationItem(
                        "error",
                        "releases",
                        f"releases.{rk}",
                        f"v{rk} update hook exceeds {HOOK_HARD_MAX} chars ({len(hook_clean)})",
                    )
                )
            elif len(hook_clean) > HOOK_RECOMMENDED_MAX:
                items.append(
                    ValidationItem(
                        "warning",
                        "releases",
                        f"releases.{rk}",
                        f"v{rk} hook is {len(hook_clean)} chars (<= {HOOK_RECOMMENDED_MAX} reads best on a toast)",
                    )
                )

        if ver and STRICT_SEMVER_RE.match(ver) and ver not in rels:
            items.append(
                ValidationItem(
                    "warning",
                    "releases",
                    "current_hook",
                    f"No update hook for current v{ver} in releases.json (add a 1-line hook or mark quiet release)",
                )
            )

        # --- 4. Preview image ---
        preview_src = state.get("preview_source")
        pinfo = inspect_preview_image(preview_src or self.path_of("preview.png"), self.repo_root)
        if not pinfo["exists"]:
            items.append(ValidationItem("error", "preview", "preview.png", "Missing required marketplace asset: preview.png"))
        else:
            if not pinfo["within_size_limit"]:
                items.append(
                    ValidationItem(
                        "error",
                        "preview",
                        "preview.png",
                        f"preview.png exceeds 50 MB marketplace limit ({pinfo['size_human']})",
                    )
                )
            if not pinfo["within_mp_limit"]:
                items.append(
                    ValidationItem(
                        "error",
                        "preview",
                        "preview.png",
                        f"preview.png exceeds 40 MP marketplace limit ({pinfo['megapixels']:.1f} MP)",
                    )
                )
            if pinfo["width"] > 0 and pinfo["height"] > 0:
                if abs((pinfo["width"] / pinfo["height"]) - (16.0 / 9.0)) > 0.03:
                    items.append(
                        ValidationItem(
                            "warning",
                            "preview",
                            "aspect",
                            f"preview.png aspect ratio is {pinfo['aspect']} (16:9 recommended for marketplace cards)",
                        )
                    )
            if pinfo["duplicates"]:
                items.append(
                    ValidationItem(
                        "warning",
                        "preview",
                        "duplicates",
                        f"Extra preview file(s) found ({', '.join(pinfo['duplicates'])}) — remove to avoid priority conflicts",
                    )
                )

        # --- 5. Packaging / pkgbuild/PKGBUILD ---
        pb_ver = str(pb.get("pkgver") or "").strip()
        if not str(pb.get("pkgname") or "").strip():
            items.append(ValidationItem("error", "packaging", "pkgname", "PKGBUILD pkgname cannot be empty"))
        if ver and pb_ver != ver:
            items.append(
                ValidationItem(
                    "error",
                    "packaging",
                    "pkgver",
                    f"PKGBUILD pkgver ({pb_ver or 'empty'}) != manifest.json version ({ver})",
                )
            )
        pb_rel = str(pb.get("pkgrel") or "").strip()
        if not re.fullmatch(r"\d+", pb_rel) or int(pb_rel) < 1:
            items.append(ValidationItem("error", "packaging", "pkgrel", f"PKGBUILD pkgrel must be a positive integer (got {pb_rel!r})"))
        if not str(pb.get("pkgdesc") or "").strip():
            items.append(ValidationItem("error", "packaging", "pkgdesc", "PKGBUILD pkgdesc cannot be empty"))
        if homepage and str(pb.get("url") or "").strip() and str(pb.get("url") or "").strip() != homepage:
            items.append(
                ValidationItem("warning", "packaging", "url", "PKGBUILD url differs from manifest.json homepage")
            )
        m_lic = str(m.get("license") or "").strip()
        pb_lics = pb.get("license") or []
        if m_lic and pb_lics and m_lic not in pb_lics:
            items.append(
                ValidationItem("warning", "packaging", "license", f"PKGBUILD license {pb_lics} differs from manifest.json ({m_lic})")
            )
        if not (pb.get("depends") or []):
            items.append(ValidationItem("warning", "packaging", "depends", "PKGBUILD depends array is empty"))

        # --- 6. Docs & Legal ---
        for req_doc in ("README.md", "LICENSE"):
            txt = str(docs.get(req_doc) or "")
            if not txt.strip():
                items.append(ValidationItem("error", "docs", req_doc, f"Required root document {req_doc} is empty or missing"))

        return items

    def preflight_rows(self, state: dict[str, Any]) -> list[dict[str, str]]:
        """Build the 8 structured Tier-A preflight rows matching the design spec."""
        issues = self.validate(state)
        m = state.get("manifest") or {}
        pb = state.get("pkgbuild") or {}
        rels = state.get("releases") or {}
        desc = str(m.get("description") or "")
        eps = m.get("entryPoints") if isinstance(m.get("entryPoints"), dict) else {}
        bundle = compute_qml_bundle_status(self.repo_root, m)
        pinfo = inspect_preview_image(state.get("preview_source") or self.path_of("preview.png"), self.repo_root)

        def _pick(pred, ok_detail: str, default_page: str, default_field: str) -> tuple[str, str, str, str]:
            matched = [it for it in issues if pred(it)]
            errs = [it for it in matched if it.level == "error"]
            warns = [it for it in matched if it.level == "warning"]
            if errs:
                return ("error", errs[0].message, errs[0].section, errs[0].field)
            if warns:
                return ("warning", warns[0].message, warns[0].section, warns[0].field)
            return ("ok", ok_detail, default_page, default_field)

        ver = str(m.get("version") or "?")
        specs = [
            (
                "manifest",
                "manifest.json",
                lambda it: it.section == "listing" and it.field != "description",
                f"v{ver} · {m.get('id', '')}",
                "listing",
                "version",
            ),
            (
                "description",
                "Description",
                lambda it: it.section == "listing" and it.field == "description",
                f"{len(desc)} / {MANIFEST_DESC_MAX} chars",
                "listing",
                "description",
            ),
            (
                "entrypoints",
                "Entry points",
                lambda it: it.section == "bar" and it.field != "qml_bundle",
                f"{len(eps)} file{'s' if len(eps) != 1 else ''} verified",
                "bar",
                "entryPoints",
            ),
            (
                "bundle",
                "QML bundle",
                lambda it: it.section == "bar" and it.field == "qml_bundle",
                f"{bundle['expected_dir']} · fresh" if bundle["expected_dir"] else "fresh",
                "bar",
                "qml_bundle",
            ),
            (
                "pkgbuild",
                "PKGBUILD",
                lambda it: it.section == "packaging",
                f"pkgver {pb.get('pkgver', '?')} · pkgrel {pb.get('pkgrel', '1')}",
                "packaging",
                "pkgver",
            ),
            (
                "releases",
                "releases.json",
                lambda it: it.section == "releases",
                (
                    f"v{ver} hook · {len(sanitize_hook((rels.get(ver) or {}).get('hook', '')))} / {HOOK_RECOMMENDED_MAX}"
                    if ver in rels and (rels.get(ver) or {}).get("notify", True)
                    else (f"v{ver} · quiet release" if ver in rels else f"{len(rels)} release(s)")
                ),
                "releases",
                "current_hook",
            ),
            (
                "preview",
                "preview.png",
                lambda it: it.section == "preview",
                f"{pinfo['width']}×{pinfo['height']} · {pinfo['size_human']}",
                "preview",
                "preview.png",
            ),
            (
                "docs",
                "README.md · LICENSE",
                lambda it: it.section == "docs",
                "both present · UTF-8",
                "docs",
                "README.md",
            ),
        ]
        rows: list[dict[str, str]] = []
        for rid, name, pred, ok_detail, def_page, def_field in specs:
            status, detail, page, field = _pick(pred, ok_detail, def_page, def_field)
            rows.append(
                {
                    "id": rid,
                    "name": name,
                    "status": status,
                    "detail": detail,
                    "page": page,
                    "field": field,
                }
            )
        return rows


# ------------------------------------------------------------ Local dev helpers


def git_status_summary(repo_root: str) -> dict[str, Any]:
    """Return read-only git branch/commit/ahead summary for the header & preflight."""
    def _git(*args: str) -> str:
        try:
            r = subprocess.run(["git", "-C", repo_root, *args], capture_output=True, text=True, timeout=5)
            return r.stdout.strip() if r.returncode == 0 else ""
        except Exception:
            return ""

    branch = _git("rev-parse", "--abbrev-ref", "HEAD") or "(detached)"
    sha = _git("rev-parse", "--short", "HEAD") or "unknown"
    ahead = _git("rev-list", "--count", "origin/master..HEAD") or "0"
    dirty_raw = _git("status", "--porcelain")
    dirty_cnt = len([ln for ln in dirty_raw.splitlines() if ln.strip()])
    return {
        "branch": branch,
        "short_sha": sha,
        "ahead_origin_master": int(ahead) if ahead.isdigit() else 0,
        "git_dirty_count": dirty_cnt,
    }


def run_repo_command(repo_root: str, argv: list[str], timeout: float = 30.0) -> tuple[int, str]:
    """Run a local read-only/dev repo command safely (no shell) and return (rc, combined_output)."""
    try:
        r = subprocess.run(argv, cwd=repo_root, capture_output=True, text=True, timeout=timeout)
        combined = "\n".join(s.rstrip() for s in (r.stdout, r.stderr) if s and s.strip()).strip()
        return r.returncode, combined
    except Exception as exc:
        return 1, str(exc)


def run_quick_check(repo_root: str) -> tuple[int, str]:
    return run_repo_command(repo_root, [os.path.join(repo_root, "bin", "check"), "--skip-tests"])


def run_qml_bundle_fix(repo_root: str) -> tuple[int, str]:
    return run_repo_command(repo_root, [os.path.join(repo_root, "bin", "check"), "--fix-qml", "--quick", "--skip-tests"])


def run_release_preflight(repo_root: str) -> tuple[int, str]:
    return run_repo_command(repo_root, [os.path.join(repo_root, "bin", "release"), "--skip-check", "--no-prompt"])


def run_toast_preview(repo_root: str, version: str, hook: str) -> tuple[int, str]:
    cmd = [os.path.join(repo_root, "fogg"), "updates", "preview", "--version", str(version or "")]
    clean = sanitize_hook(hook)
    if clean:
        cmd.append(clean)
    return run_repo_command(repo_root, cmd, timeout=10.0)


def run_dev_look(repo_root: str, out_path: str) -> tuple[int, str]:
    return run_repo_command(repo_root, [os.path.join(repo_root, "bin", "dev"), "look", out_path], timeout=30.0)
