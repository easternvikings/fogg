"""Pure Cairo reactive Spark Orb for fogg's voice-guided Setup Wizard guide bar.

All colors come strictly from the Omarchy theme dictionary (no hardcoded white/black),
with automatic glow attenuation in light mode and static fallback when GTK animations
are disabled.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

try:
    import cairo as _cairo
except ImportError:  # pragma: no cover
    _cairo = None


def hex_to_rgb(hex_color: str, fallback: tuple[float, float, float] = (0.48, 0.64, 0.97)) -> tuple[float, float, float]:
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0
        except ValueError:
            pass
    return fallback


def mix_rgb(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    u = max(0.0, min(1.0, float(t)))
    return (
        a[0] + (b[0] - a[0]) * u,
        a[1] + (b[1] - a[1]) * u,
        a[2] + (b[2] - a[2]) * u,
    )


def scale_rgb(c: tuple[float, float, float], factor: float) -> tuple[float, float, float]:
    return (
        max(0.0, min(1.0, c[0] * factor)),
        max(0.0, min(1.0, c[1] * factor)),
        max(0.0, min(1.0, c[2] * factor)),
    )


def glow_factor(theme: dict[str, str]) -> float:
    return 0.55 if str(theme.get("mode", "dark")).lower() == "light" else 1.0


def _theme_palette(theme: dict[str, str]) -> dict[str, tuple[float, float, float]]:
    return {
        "accent": hex_to_rgb(theme.get("accent", "#7aa2f7")),
        "bg": hex_to_rgb(theme.get("background", "#1a1b26")),
        "dark_bg": hex_to_rgb(theme.get("dark_background", "#13141c")),
        "light_bg": hex_to_rgb(theme.get("lighter_background", "#24283b")),
        "fg": hex_to_rgb(theme.get("foreground", "#a9b1d6")),
        "bright": hex_to_rgb(theme.get("bright_foreground", "#c0caf5")),
        "dim": hex_to_rgb(theme.get("dark_foreground", "#565f89")),
        "muted": hex_to_rgb(theme.get("muted", "#414868")),
        "green": hex_to_rgb(theme.get("green", "#9ece6a")),
        "red": hex_to_rgb(theme.get("red", "#f7768e")),
        "yellow": hex_to_rgb(theme.get("yellow", "#e0af68")),
    }


@dataclasses.dataclass
class _Ripple:
    age: float = 0.0
    duration: float = 0.85
    use_green: bool = False


class OrbModel:
    """Compact reactive Spark orb model for the Setup Wizard guide bar."""

    def __init__(self, base_radius: float = 13.0) -> None:
        self.base_radius = float(base_radius)
        self.state: str = "idle"  # idle | speaking | listening | followup | thinking | watching | blocked
        self.time: float = 0.0
        self.level: float = 0.0
        self._smooth_level: float = 0.0
        self.scale: float = 1.0
        self.halo_alpha: float = 0.22
        self.core_alpha: float = 1.0
        self.red_mix: float = 0.0
        self.green_flash: float = 0.0
        self.listen_mix: float = 0.0
        self.followup_mix: float = 0.0
        self.think_mix: float = 0.0
        self.followup_frac: float = 0.0
        self._ripple_cd: float = 0.0
        self.ripples: list[_Ripple] = []

    def set_state(self, state: str) -> None:
        self.state = str(state or "idle").strip().lower()

    def set_level(self, rms: float) -> None:
        self.level = max(0.0, min(1.0, float(rms)))

    def set_followup(self, remaining_s: float, total_s: float) -> None:
        if total_s > 0.0 and remaining_s > 0.0:
            self.followup_frac = max(0.0, min(1.0, remaining_s / total_s))
        else:
            self.followup_frac = 0.0

    def pulse(self) -> None:
        """One calm confirmation ripple + subtle green tint when a live check passes."""
        self.green_flash = 0.85
        self.ripples.append(_Ripple(age=0.0, duration=0.75, use_green=True))

    def step(self, dt: float, *, animations: bool = True) -> None:
        dt = max(0.0, min(0.08, float(dt)))
        self.time += dt
        ease = 1.0 if not animations else min(1.0, 0.14 * (dt * 60.0))

        self._smooth_level += (self.level - self._smooth_level) * min(1.0, ease * 2.0)

        target_scale = 1.0
        target_halo = 0.22
        target_core_alpha = 1.0
        target_red = 0.0

        if self.state == "idle":
            if animations:
                target_scale = 1.0 + 0.025 * math.sin(2.0 * math.pi * 0.25 * self.time)
        elif self.state == "speaking":
            wobble = 0.0
            if animations:
                wobble = (
                    0.025 * math.sin(2.0 * math.pi * 3.1 * self.time)
                    + 0.020 * math.sin(2.0 * math.pi * 5.3 * self.time)
                ) * (0.65 + 0.75 * self._smooth_level)
            target_scale = 1.04 + wobble
            target_halo = 0.34 + 0.12 * self._smooth_level
            if animations:
                self._ripple_cd -= dt
                if self._ripple_cd <= 0.0:
                    self._ripple_cd = 0.48
                    self.ripples.append(_Ripple(age=0.0, duration=0.85))
        elif self.state == "listening":
            target_scale = 1.06 + (0.04 * self._smooth_level if animations else 0.0)
            target_halo = 0.34
        elif self.state == "followup":
            target_scale = 1.02 + (0.02 * math.sin(2.0 * math.pi * 0.65 * self.time) if animations else 0.0)
            target_halo = 0.28
        elif self.state == "thinking":
            target_scale = 0.86
            target_halo = 0.24
        elif self.state == "watching":
            target_scale = 0.92
            target_halo = 0.14
            target_core_alpha = 0.60
        elif self.state == "blocked":
            target_scale = 0.96
            target_halo = 0.24
            target_red = 0.35

        self.scale += (target_scale - self.scale) * ease
        self.halo_alpha += (target_halo - self.halo_alpha) * ease
        self.core_alpha += (target_core_alpha - self.core_alpha) * ease
        self.red_mix += (target_red - self.red_mix) * ease
        self.listen_mix += ((1.0 if self.state == "listening" else 0.0) - self.listen_mix) * ease
        self.followup_mix += ((1.0 if self.state == "followup" else 0.0) - self.followup_mix) * ease
        self.think_mix += ((1.0 if self.state == "thinking" else 0.0) - self.think_mix) * ease

        if self.green_flash > 0.0:
            self.green_flash = max(0.0, self.green_flash - dt / 0.80)

        if animations:
            self.ripples = [r for r in self.ripples if (setattr(r, "age", r.age + dt) or True) and r.age < r.duration]
        else:
            self.ripples.clear()


def draw_orb(cr: Any, w: float, h: float, t: float, model: OrbModel, theme: dict[str, str], *, animations: bool = True) -> None:
    """Draw the reactive Spark Orb onto a Cairo context, cleanly inside bounds."""
    cairo = _cairo
    if cairo is None:
        import cairo  # type: ignore[no-redef]

    pal = _theme_palette(theme)
    g = glow_factor(theme)
    cx, cy = w * 0.5, h * 0.5
    half = min(w, h) * 0.5
    max_r = max(6.0, min(w, h) / 3.8)
    base_r = min(model.base_radius, max_r)
    r = base_r * model.scale

    accent = mix_rgb(pal["accent"], pal["red"], model.red_mix)
    if model.green_flash > 0.01:
        accent = mix_rgb(accent, pal["green"], model.green_flash * 0.55)
    dark_accent = scale_rgb(accent, 0.75)
    bright = pal["bright"]

    # 1. Outer radial halo
    halo_r = min(half - 1.5, r * 1.95)
    halo = cairo.RadialGradient(cx, cy, r * 0.3, cx, cy, max(r + 1.0, halo_r))
    halo_col = mix_rgb(accent, pal["green"], model.green_flash * 0.65)
    halo.add_color_stop_rgba(0.0, halo_col[0], halo_col[1], halo_col[2], model.halo_alpha * g * model.core_alpha)
    halo.add_color_stop_rgba(1.0, halo_col[0], halo_col[1], halo_col[2], 0.0)
    cr.set_source(halo)
    cr.arc(cx, cy, halo_r, 0.0, 2.0 * math.pi)
    cr.fill()

    # 2. Ripples (speaking or check-passed confirmation pulse)
    for rip in model.ripples:
        p = rip.age / max(0.01, rip.duration)
        rr = min(half - 2.0, base_r * (1.0 + 0.85 * p))
        col = pal["green"] if rip.use_green else accent
        alpha = 0.42 * (1.0 - p) * g
        cr.set_source_rgba(col[0], col[1], col[2], alpha)
        cr.set_line_width(1.8 * (1.0 - 0.4 * p))
        cr.arc(cx, cy, rr, 0.0, 2.0 * math.pi)
        cr.stroke()

    # 3. Listening ring (subtle radial ticks scaled cleanly for 44 px orb)
    if model.listen_mix > 0.02:
        bars = 24
        ring_r = min(half - 5.0, base_r * 1.28)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(1.4)
        for i in range(bars):
            ang = (2.0 * math.pi * i / bars) - math.pi * 0.5
            wave = (0.5 + 0.35 * math.sin(i * 0.6 + t * 5.2) + 0.15 * math.cos(i * 1.1 - t * 3.8)) if animations else 0.5
            bar_len = min(half - ring_r - 1.0, (2.0 + 3.5 * wave) * model.listen_mix)
            if bar_len <= 0.4:
                continue
            cr.set_source_rgba(bright[0], bright[1], bright[2], 0.72 * model.listen_mix * g)
            cr.move_to(cx + math.cos(ang) * ring_r, cy + math.sin(ang) * ring_r)
            cr.line_to(cx + math.cos(ang) * (ring_r + bar_len), cy + math.sin(ang) * (ring_r + bar_len))
            cr.stroke()

    # 4. Thinking rotating arc
    if model.think_mix > 0.02:
        arc_r = min(half - 3.0, base_r * 1.38)
        start_ang = (t * (2.0 * math.pi / 1.1)) if animations else 0.0
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.88 * model.think_mix)
        cr.set_line_width(2.2)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.arc(cx, cy, arc_r, start_ang, start_ang + math.pi * 0.55)
        cr.stroke()

    # 5. Follow-up clockwise countdown ring
    if model.followup_frac > 0.005:
        fu_r = min(half - 2.5, base_r * 1.52)
        cr.set_source_rgba(pal["muted"][0], pal["muted"][1], pal["muted"][2], 0.30)
        cr.set_line_width(2.2)
        cr.arc(cx, cy, fu_r, 0.0, 2.0 * math.pi)
        cr.stroke()
        fu_col = pal["muted"] if model.followup_frac < 0.25 else pal["accent"]
        cr.set_source_rgba(fu_col[0], fu_col[1], fu_col[2], 0.92)
        cr.set_line_width(2.2)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        a0 = -math.pi * 0.5
        cr.arc(cx, cy, fu_r, a0, a0 + 2.0 * math.pi * model.followup_frac)
        cr.stroke()

    # 6. Core gradient sphere
    core = cairo.RadialGradient(cx - r * 0.28, cy - r * 0.30, r * 0.08, cx, cy, r)
    core.add_color_stop_rgba(0.0, bright[0], bright[1], bright[2], 0.96 * model.core_alpha)
    core.add_color_stop_rgba(0.45, accent[0], accent[1], accent[2], 0.96 * model.core_alpha)
    core.add_color_stop_rgba(1.0, dark_accent[0], dark_accent[1], dark_accent[2], 0.92 * model.core_alpha)
    cr.set_source(core)
    cr.arc(cx, cy, r, 0.0, 2.0 * math.pi)
    cr.fill()

    # 7. Specular highlight
    spec = cairo.RadialGradient(cx - r * 0.30, cy - r * 0.32, 0.0, cx - r * 0.30, cy - r * 0.32, r * 0.55)
    spec.add_color_stop_rgba(0.0, bright[0], bright[1], bright[2], 0.55 * model.core_alpha * g)
    spec.add_color_stop_rgba(1.0, bright[0], bright[1], bright[2], 0.0)
    cr.set_source(spec)
    cr.arc(cx, cy, r, 0.0, 2.0 * math.pi)
    cr.fill()
