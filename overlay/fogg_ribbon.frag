#version 440

// SPDX-License-Identifier: MIT
//
// The fogg ribbon: dictation. Ground mist along a horizon with a light behind
// it and four threads of silk running through it, in the desktop's own four
// colours. The bead is fogg's turn and the ribbon is yours, and they are told
// apart by their shape, so neither has to give up its colour.
//
// How it is made:
//
//   mist     three sheets of value noise summed over octaves, stretched along
//            the horizon and carried each its own way, stirred by one
//            divergence-free field so a wisp curls over instead of sliding.
//            The bank has no outline: a soft envelope says how much vapour may
//            stand at a place and the noise is worn away against it.
//   silk     four hairlines tied to the same two points, left and right, woven
//            between them inside the bank and carried by the same stirring.
//            They pass under the near sheet and come out of it again, and the
//            vapour round them holds their light. This is what keeps the
//            ribbon legible when the room is quiet and the mist is thin.
//   light    a lantern behind the bank. Thin vapour passes it and shines, deep
//            vapour keeps it and glows. The four colours lie in the bank as
//            pools that drift along it, blended as light is.
//
// What it says:
//
//   speech   `flow`, speech with its pauses held across, lifts the bank and
//            opens the weave. The raw `level` adds a fine restlessness.
//   words    each time words land (`tick`) a front runs from the centre out to
//            both ends, split the way a prism splits: the four colours a step
//            apart, a white core between them.
//   latched  hands-free (`poise`): the silk parts into a calm open eye, two
//            arcs over the horizon and two under, and breathes.
//   waiting  follow-up countdown (`wane`, `dusk`): the mist bank clears inward
//            from both ends toward a warm (`c4`) glowing central wisp; voice
//            lifts it open again at once.
//   release  (`snap`) the mist lifts off the horizon and thins from its
//            margins inward, the silk with it, in 140 ms.
//
// With a bead (the three ways the two can be one picture):
//
//   stack    `orbGlow.w`: a bead hovers over the ribbon and lights the crest
//            of the bank under it. Nothing else changes.
//   cradle   `wake` 0: the same mist as a low bed under the bead, lit by the
//            bead alone, gathered against its lower rim, wide enough for every
//            lobe; `code` turns it the rain's colour. `wake` 1 wakes it into
//            the ribbon. `frame.w` 1: the item is drawn over the bead, which
//            stands in front of the far sheets and behind the near wisps.
//   phase    `condense` draws the vapour in along the horizon to bead A, until
//            all that is left curls off its rim and falls from under it;
//            `veil` lets that fall reach all the way down to the ribbon.
//
// Alone (`hearth` 1, with `wake` 1 and `silkMix` 0): no bead and no silk, only
// the bank, grounded, and a light of its own inside it where a bead's light
// would have fallen: the hearth. Everything it says it says with vapour and
// with that light:
//
//   quiet    a low bank, mounded over the hearth, its two ends turning over;
//            the hearth breathes.
//   speech   the bank billows up in columns and its ends curl; the hearth
//            widens and wanders through the four colours.
//   words    the front is a crest that lifts the bank as it passes.
//   latched  the bank widens and settles into a basin, higher at its rims
//            than over its heart, and in the hollow a steady core.
//   waiting  as above: inward to the warm wisp, and the hearth goes with it.
//   release  it lifts further, and the hearth is out first.
//
// On a light desktop (`lightMode`) the mist is watercolour and the silk is
// ink: pigment that takes light away, a wash that dries a little darker at
// its margin, the paper's tooth in it.
//
// A host that only wants the ribbon sets `wake` 1 and `silkMix` 0.55, feeds
// `time`, `level`, `flow`, `tick`, `snap`, `poise`, `lightMode`, `frame.xy`
// and the six colours, and leaves everything else at 0. One that wants the
// mist alone sets `wake` 1, `silkMix` 0 and `hearth` 1 instead.
//
// Compile after editing:
//   /usr/lib/qt6/bin/qsb --qt6 -o fogg_ribbon.frag.qsb fogg_ribbon.frag

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float time;      // phase in seconds; the host runs it a little faster with `flow`
    float level;     // 0..1 voice level, smoothed: the fine restlessness
    float flow;      // 0..1 speech with its pauses held: 380 ms up, 1.6 s hang, 580 ms down
    float poise;     // 0..1 latched hands-free: the silk parts into a calm open eye
    float tick;      // 1 -> 0 dictated words landing: a prism front runs out to both ends
    float snap;      // 0 -> 1 released: the mist lifts and is gone
    float wane;      // 0 awake .. 1 asleep: follow-up wait clears the mist inward to a warm wisp
    float dusk;      // 0..1 the last moments of the wait: the remaining wisp warms and brightens
    float lightMode; // 0 lit vapour on a dark desktop .. 1 watercolour and ink on a light one
    float silkMix;   // 0 mist alone .. 1 laced through with silk; 0.55 is home
    float density;   // -1 wisps .. 1 a dense bank; 0 is home
    float wake;      // 1 the ribbon .. 0 a low bed of mist under the bead
    float condense;  // 0 vapour along the horizon .. 1 drawn in to bead A
    float veil;      // 0..1 how far the vapour under a bead falls: at 1, to the ribbon
    float code;      // 0..1 a command is running: the bed takes the rain's colour
    float hearth;    // 0 a ribbon, or a bed under a bead .. 1 the mist alone, with a light of its own inside it
    vec4 frame;      // xy: the item's size, in bead diameters; z: how far under the
                     // item's centre the horizon lies; w: 1 the item is drawn over the bead
    // A bead over the mist: xy its centre from the item's centre, z its radius,
    // w how much of it is there (0: none). All three are optional.
    vec4 orbGlow;    // bead A, the task in focus
    vec4 orbB;
    vec4 orbC;
    vec4 c1;
    vec4 c2;
    vec4 c3;
    vec4 c4;
    vec4 bodyCol;    // the ground behind the mist: near black, or paper
    vec4 rainCol;    // code's colour
};

const float PI = 3.14159265;
const vec3 LUMA = vec3(0.30, 0.59, 0.11);
const float SPAN = 1.12;     // half the ribbon's length, in bead diameters
const float REST = 0.060;    // how high the mist stands at rest
const float LIFT = 0.150;    // and how much higher breath lifts it
const float BED = 0.066;     // how high the bed stands under a bead
const float STIR = 0.15;     // how much of the lift is the raw level's
const float CURL = 0.085;    // how far the stirring carries the vapour
const float VEIL = 0.30;     // how much of what is behind the bank it hides
const float WASH = 0.84;     // how much light a full wash of pigment takes
const float NIB = 0.62;      // the angle the silk's nib is held at, radians
const float HAIR = 0.0082;   // half the widest thread
const float RISE = 0.135;    // how far the weave opens at full flow
const float INK = 0.88;      // how much light a thread of ink takes
const float PRISM = 0.050;   // how far apart a word's four colours run
const float BROAD = 0.07;    // alone, how much longer the bank lies
const float BASIN = 0.15;    // and how much longer again, latched
const float MOUND = 0.48;    // alone, how much higher it stands over the hearth
const float TURN_OVER = 0.85; // alone, how far round its ends are wound, radians

// Worked out once for the pixel.
float pxl;      // one pixel, in bead diameters
float dpx;      // the same, signed, along x
vec3 lightSum;  // dark: the light of every thread
vec3 sheen;     // and what of it the vapour round the thread holds
vec3 passed;    // light: what is left of the paper's light under the ink
float coreSum;  // every thread's core, and their squares: where two cross,
float coreSq;   // the first is more than the second

float sq(float x) { return x * x; }

float hash(vec2 p) {
    return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453);
}

vec2 rot(vec2 v, float a) {
    float c = cos(a), s = sin(a);
    return vec2(c * v.x - s * v.y, s * v.x + c * v.y);
}

// Value noise on a lattice, with its slope: x the value 0..1, yz its gradient.
vec3 lattice(vec2 x) {
    vec2 i = floor(x), f = x - i;
    vec2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
    vec2 du = 30.0 * f * f * (f * (f - 2.0) + 1.0);
    float a = hash(i), b = hash(i + vec2(1.0, 0.0)), c = hash(i + vec2(0.0, 1.0)), d = hash(i + vec2(1.0, 1.0));
    float kx = b - a, ky = c - a, kxy = a - b - c + d;
    return vec3(a + kx * u.x + ky * u.y + kxy * u.x * u.y, du * vec2(kx + kxy * u.y, ky + kxy * u.x));
}

// Octaves of it, each turned and twice as fine: x the sum 0..1, yz its slope
// in the coordinates it was asked in.
const mat2 TURN = mat2(1.616, 1.212, -1.212, 1.616);   // a turn of 36.9 degrees, and 2.02 times finer
vec3 vapour4(vec2 q) {
    float amp = 0.5, v = 0.0;
    vec2 g = vec2(0.0);
    mat2 m = mat2(1.0, 0.0, 0.0, 1.0);
    for (int i = 0; i < 4; i++) {
        vec3 n = lattice(q);
        v += amp * n.x;
        g += amp * (n.yz * m);
        q = TURN * q + vec2(17.3, 9.1);
        m = TURN * m;
        amp *= 0.5;
    }
    return vec3(v, g) / 0.9375;
}
vec3 vapour3(vec2 q) {
    float amp = 0.5, v = 0.0;
    vec2 g = vec2(0.0);
    mat2 m = mat2(1.0, 0.0, 0.0, 1.0);
    for (int i = 0; i < 3; i++) {
        vec3 n = lattice(q);
        v += amp * n.x;
        g += amp * (n.yz * m);
        q = TURN * q + vec2(17.3, 9.1);
        m = TURN * m;
        amp *= 0.5;
    }
    return vec3(v, g) / 0.875;
}

// How much vapour may stand at a height: `e` is the height over the horizon in
// units of the bank's own. Full along the horizon, and a long thin tail.
float bank(float e) {
    e = abs(e);
    return exp(-e * sqrt(e) * 0.9);
}

// How much vapour does stand here: the noise `n`, worn away against that.
// Where little may stand only the crests of the noise are left: the wisps.
float stand(float n, float cover, float keep) {
    return smoothstep(0.0, 1.12, cover * 1.24 + (n - 0.5) * 1.60 - keep) * smoothstep(0.0, 0.12, cover);
}

// A free thread: two waves of its own, one going each way.
float weave(float x, float k1, float v1, float p1, float k2, float v2, float p2) {
    return 0.62 * sin(k1 * x + time * v1 + p1) + 0.38 * sin(k2 * x - time * v2 + p2);
}

// One thread of silk. `f` is its height over the horizon here, `y` ours; `w`
// half its width at the full of the nib, `lit` how bright it is, `col` its
// colour.
void stroke(float y, float f, float w, float lit, vec3 col) {
    float slope = dFdx(f) / dpx;
    float d = abs(y - f) / sqrt(1.0 + slope * slope);
    float nib = 0.42 + 0.58 * abs(sin(atan(slope) - NIB));
    float want = w * nib;
    float ww = max(want, 0.72 * pxl);
    // A thread finer than a pixel is drawn a pixel wide and that much fainter.
    lit *= want / ww;
    float core = ww * ww / (d * d + ww * ww);
    float halo = exp(-d * d / (2.0 * sq(0.014 + 1.4 * w)));
    if (lightMode < 0.999) {
        lightSum += col * lit * (0.62 * core * core + 0.22 * core + 0.10 * halo);
        sheen += col * lit * exp(-d * d / (2.0 * sq(0.046 + 2.0 * w)));
    }
    if (lightMode > 0.001) {
        // Ink: a flat wash to the thread's edge, a little darker where it
        // pools at the edge, and a faint bleed into the paper.
        float e = 1.6 * ww;
        float wash = smoothstep(e + pxl, e - pxl, d);
        float pool = exp(-sq((d - 0.80 * e) / (0.30 * e + 0.5 * pxl)));
        float cover = clamp(lit, 0.0, 1.0) * (wash * (0.80 + 0.20 * pool) + 0.10 * halo);
        passed *= 1.0 - (1.0 - col) * INK * cover;
    }
    coreSum += core * lit;
    coreSq += core * core * lit * lit;
}

// The four colours as pools of light along the horizon, `ps` -1..1 from end to
// end, drifting into each other; `next` 1 hands each pool the next colour on.
// Blended as light is, so two colours meeting never go to mud.
vec3 four(float ps, float next) {
    float q1 = exp(-sq((ps + 0.66 + 0.10 * sin(time * 0.23 + 0.4)) / 0.31));
    float q2 = exp(-sq((ps + 0.22 + 0.12 * sin(time * 0.19 + 2.1)) / 0.26));
    float q3 = exp(-sq((ps - 0.22 + 0.12 * sin(time * 0.21 + 4.0)) / 0.26));
    float q4 = exp(-sq((ps - 0.66 + 0.10 * sin(time * 0.16 + 5.2)) / 0.31));
    vec3 a = c1.rgb * c1.rgb, b = c2.rgb * c2.rgb, c = c3.rgb * c3.rgb, d = c4.rgb * c4.rgb;
    vec3 sum = mix(q1 * a + q2 * b + q3 * c + q4 * d, q2 * a + q3 * b + q4 * c + q1 * d, next);
    return sqrt(sum / (q1 + q2 + q3 + q4 + 0.0001));
}

// A bead's light on the mist at `p`.
float shine(vec2 p, vec4 o) {
    if (o.z < 0.002 || o.w < 0.002)
        return 0.0;
    float r = 0.10 + 1.75 * o.z;
    vec2 d = p - o.xy;
    return o.w * exp(-dot(d, d) / (r * r));
}

// How much of the bed lies under a bead at this place along the horizon.
float under(float x, vec4 o) {
    if (o.z < 0.002)
        return 0.0;
    float r = 0.26 + 1.40 * o.z;
    return min(o.w * 1.5, 1.0) * exp(-sq(x - o.x) / (r * r));
}

// The bead itself: 1 inside it.
float disc(vec2 p, vec4 o) {
    if (o.z < 0.002)
        return 0.0;
    return min(o.w * 1.5, 1.0) * smoothstep(o.z * 1.03, o.z * 0.90, length(p - o.xy));
}

// Vapour gathered against a bead's lower rim: what seats it.
float cushion(vec2 p, vec4 o) {
    if (o.z < 0.002 || o.w < 0.002)
        return 0.0;
    vec2 d = p - o.xy;
    float l = length(d);
    return o.w * exp(-sq((l - o.z) / 0.11)) * smoothstep(0.0, 0.90, d.y / max(l, 0.0001));
}

// The vapour a bead gives off: a thin shell that curls off its rim and, being
// heavier than air, falls from under it. `fall` is how far down it gets before
// it is gone, measured from the bead's centre. `glow`: the bead's light in it.
float plume(vec2 p, vec4 o, float amt, float fall, float keep, out float glow) {
    glow = 0.0;
    if (o.z < 0.002 || o.w < 0.002 || amt < 0.003)
        return 0.0;
    vec2 d = p - o.xy;
    float l = length(d), rim = l - o.z;
    vec2 dir = d / max(l, 0.0001);
    float low = smoothstep(-0.9, 0.9, dir.y);
    // The shell: more of it under the bead than over.
    float shell = exp(-max(rim, 0.0) / (0.060 + 0.060 * low)) * smoothstep(-0.05, 0.0, rim) * (0.30 + 0.70 * low);
    // The fall: a column that draws in as it drops and opens again where it lands.
    float v = d.y - 0.30 * o.z;
    float len = max(fall - 0.30 * o.z, 0.05);
    float tt = clamp(v / len, 0.0, 1.0);
    float lands = clamp(veil, 0.0, 1.0);
    float wide = o.z * (0.86 - mix(0.52 * tt, 0.40 * sin(PI * tt) - 0.55 * tt * tt * tt, lands));
    float sway = 0.022 * sin(d.y * 8.0 - time * 0.80 + o.x * 5.0) * tt;
    float column = exp(-sq((d.x + sway) / max(wide, 0.02))) * smoothstep(0.0, 0.10, tt) * step(0.0, v)
                 * mix(1.0 - smoothstep(0.30, 1.0, tt), 0.80 + 0.20 * cos(2.0 * PI * tt), lands) * step(v, len * 1.08);
    float cover = max(shell, column);
    // Round the rim it curls; under the bead it falls in streaks.
    vec3 curl = vapour3(rot(dir, 0.20 * time + 2.6 * rim) * (2.0 + 5.2 * max(rim, 0.0)) + vec2(11.0 + 3.0 * o.x, 5.0));
    vec3 drop = vapour3(vec2(d.x * 5.4 + 0.7 * sin(d.y * 4.0 + time * 0.30), d.y * 2.2 - time * 0.46) + vec2(53.0, 7.0 * o.x));
    float n = mix(curl.x, drop.x, column / (column + shell + 0.0001));
    glow = o.w * (0.62 + 1.45 * exp(-max(rim, 0.0) / 0.18));
    return stand(n, cover * amt, keep);
}

void main() {
    // One unit is the bead's diameter, as in spark.frag, so one item can lie
    // over the whole overlay and the same lobes can feed both shaders.
    vec2 P = (qt_TexCoord0 - 0.5) * frame.xy;
    vec2 p = vec2(P.x, P.y - frame.z);
    pxl = max(fwidth(P.y), 0.00001);
    dpx = dFdx(P.x);
    dpx = abs(dpx) > 0.000001 ? dpx : pxl;

    float thick = clamp(density, -1.0, 1.0);
    float sm = clamp(silkMix, 0.0, 1.0);
    float awake = clamp(wake, 0.0, 1.0);
    float cond = clamp(condense, 0.0, 1.0);
    float hang = clamp(veil, 0.0, 1.0);
    float held = clamp(poise, 0.0, 1.0);
    float gone = snap * snap * (3.0 - 2.0 * snap);
    float waneAmt = clamp(wane, 0.0, 1.0);
    float duskAmt = clamp(dusk, 0.0, 1.0);
    float day = 1.0 - waneAmt;
    float ember = clamp(0.68 * waneAmt + 0.55 * duskAmt, 0.0, 1.0);
    float wispOn = smoothstep(0.08, 0.52, waneAmt);
    float drive = clamp(mix(flow, level, STIR), 0.0, 1.0);
    float deep = 0.5 + 0.5 * sin(time * 0.85);
    // Alone: the mist with no bead and no silk, and a hearth in it.
    float alone = clamp(hearth, 0.0, 1.0) * awake;

    // The beads, from the horizon.
    vec4 oA = vec4(orbGlow.xy - vec2(0.0, frame.z), orbGlow.zw);
    vec4 oB = vec4(orbB.xy - vec2(0.0, frame.z), orbB.zw);
    vec4 oC = vec4(orbC.xy - vec2(0.0, frame.z), orbC.zw);
    float beads = max(disc(p, oA), max(disc(p, oB), disc(p, oC)));
    float lit = shine(p, oA) + shine(p, oB) + shine(p, oC);

    // The stirring: the curl of a slow potential, and of a finer, quicker one.
    vec3 s1 = lattice(vec2(p.x * 1.15 + time * 0.045, p.y * 2.10 - time * 0.020));
    vec3 s2 = lattice(vec2(p.x * 2.70 - time * 0.080, p.y * 4.30 + time * 0.035) + 3.7 * s1.x);
    vec2 stir = CURL * (1.0 - 0.45 * held) * (vec2(s1.z, -s1.y) + (0.40 + 0.30 * drive) * vec2(s2.z, -s2.y));

    // The horizon rolls a little, and the bank lies along it. Condensing, it is
    // drawn in along the horizon to bead A, and up to it.
    float cx = oA.x * cond;
    float span = SPAN * (1.0 + alone * (BROAD + BASIN * held)) * (1.0 - 0.84 * cond);
    float s = (p.x - cx) / span;
    float roll = (0.020 * sin(1.7 * p.x + 0.31 * time) + 0.012 * sin(3.9 * p.x - 0.23 * time + 1.3)) * (1.0 - 0.55 * held);
    // Released, the mist lifts off the horizon as it goes; waning under a bead,
    // the warm wisp settles gently beneath its foot so it stays clear of the disc.
    float y = p.y - roll - oA.y * cond + (0.040 + 0.055 * alone) * gone - 0.032 * wispOn * (1.0 - awake);

    // Where along the bank its heart is, and where its two rims are.
    float mound = exp(-sq(s / 0.46));
    float rims = exp(-sq((abs(s) - 0.60) / 0.27));
    // Alone, each end of the bank turns over: the vapour there is wound round a
    // point just inside the tip, the more the louder, and the three sheets,
    // carried by it each a different way, part into curls.
    if (alone > 0.001) {
        // Waiting, the ends are gone and there is nothing left to turn.
        float turn = alone * TURN_OVER * (1.0 - 0.50 * held) * day * day;
        for (int i = 0; i < 2; i++) {
            float side = i == 0 ? -1.0 : 1.0;
            vec2 d = vec2(p.x - cx - side * 0.70 * span, y + 0.030);
            float near = exp(-(sq(d.x / 0.36) + sq(d.y / 0.15)));
            float wind = -side * turn * (0.62 + 0.62 * drive + 0.16 * sin(time * 0.37 + 1.7 * side));
            // The height is wound three times as far as it is tall, or a bank this low would not turn.
            vec2 dv = vec2(d.x, d.y * 3.0);
            vec2 wound = rot(dv, wind * near) - dv;
            stir += vec2(wound.x, wound.y / 3.0);
        }
    }

    // Words landing: a front that runs from the centre out to both ends. It is
    // a ripple: it leads along the horizon and trails above and below.
    float front = 0.0, crest = 0.0, at = 0.0, born = 0.0;
    vec3 prism = vec3(0.0);
    if (tick > 0.001) {
        at = length(vec2(s, y * 1.9)) + 0.08 * (s1.x - 0.5) - (1.0 - tick) * 1.04;
        // It runs in the bank, not in the air over it.
        born = smoothstep(0.0, 0.40, tick) * exp(-sq(y / (0.075 + 0.075 * drive))) * awake;
        // Where it is born it is a bloom, not a ring.
        float bloom = smoothstep(0.30, 0.0, 1.0 - tick) * exp(-sq((at + (1.0 - tick) * 1.04) / 0.16));
        front = born * max(exp(-sq(at / 0.090)), bloom);
        crest = born * max(exp(-sq(at / 0.030)), 0.7 * bloom);
        // The four colours a step apart, the first of them leading.
        prism = born * (c1.rgb * exp(-sq((at - 1.5 * PRISM) / 0.040)) + c2.rgb * exp(-sq((at - 0.5 * PRISM) / 0.040))
                      + c3.rgb * exp(-sq((at + 0.5 * PRISM) / 0.040)) + c4.rgb * exp(-sq((at + 1.5 * PRISM) / 0.040)));
    }

    // How high the mist stands here. Latched, it keeps one even height and
    // breathes; as a bed it lies low and takes a little of the voice above it.
    // (Alone it is a bank on the ground, not a cloud: speech lifts it less far.)
    float lift = (REST + LIFT * (1.0 - 0.52 * alone) * drive * (0.84 + 0.32 * s2.x)) * (1.0 + 0.22 * thick) * (1.0 + (0.22 + 0.34 * alone) * front);
    lift = mix(lift, (0.100 + 0.034 * deep + 0.050 * drive) * (1.0 + 0.22 * thick) * (1.0 + 0.34 * alone * front), held);
    // Alone it is mounded over the hearth, and speech goes up through it in
    // columns that come and go; latched it is a basin, its rims the higher.
    if (alone > 0.001) {
        float column = lattice(vec2(p.x * 3.4 - time * 0.22, time * 0.42 + 7.0)).x;
        float shape = mix(MOUND * mound + 0.46 * drive * (column - 0.45) * (0.40 + 0.60 * mound),
                          0.40 * rims - 0.34 * mound, held);
        // And a basin is calm: the voice hardly raises it.
        lift *= (1.0 + alone * shape) * (1.0 - alone * held * (0.14 + 0.20 * drive));
    }
    // Drawn in, the same vapour stands higher.
    lift *= 1.0 + 1.5 * sin(PI * cond);
    lift = mix(BED * (1.0 + 0.9 * level + 0.30 * s2.x) * (1.0 + 0.22 * thick), lift, awake);
    // As follow-up runs out, the remaining wisp lies gently lower against the horizon.
    lift *= mix(0.74, 0.62, awake) + mix(0.26, 0.38, awake) * day;
    float hup = lift * 1.20 + 0.010, hdn = lift * mix(1.08, 0.60, awake) + 0.010;

    // How far it reaches. Outer flanks clear inward from both ends during follow-up,
    // leaving a coherent central warm wisp that curls beneath the crescent until fade-out.
    float wReach = mix(0.36, 1.0, day);
    float bReach = mix(0.58, 1.0, day);
    float reach = (1.0 - smoothstep(0.26, 1.0 + 0.08 * day, abs(s) / wReach)) * (1.0 - smoothstep(0.60, 1.0, cond));
    float bedClear = 1.0 - smoothstep(0.26, 1.0 + 0.08 * day, abs((p.x - oA.x) / (SPAN * 0.92)) / bReach);
    float bed = min(under(p.x, oA) + under(p.x, oB) + under(p.x, oC), 1.0)
              * mix(1.0, bedClear, smoothstep(0.0, 0.08, waneAmt));
    float wispX = mix(oA.x, cx, awake);
    float wispZone = exp(-(sq((p.x - wispX) / mix(0.44 + 0.16 * day, 0.34 + 0.22 * day, awake))
                         + sq(y / (0.075 + 0.035 * day))));
    vec2 room = 0.5 * frame.xy - abs(P);
    float inside = smoothstep(0.0, 0.18, min(room.x, room.y));
    float open = max(mix(bed, reach, awake), 0.72 * wispOn * wispZone * (1.0 - gone)) * inside;
    // And it gathers against the lower rim of a bead that sits in it.
    float seat = (cushion(p, oA) + cushion(p, oB) + cushion(p, oC)) * (1.0 - awake * (1.0 - 0.5 * frame.w))
               * inside * frame.w * (0.55 + 0.45 * day);

    // What is worn away: outer mist erodes cleanly during follow-up while the central
    // warm wisp holds together until countdownAlpha dissolves it or voice lifts it back.
    float keep = mix(0.46 - 0.10 * thick - 0.12 * level,
                     0.37 - 0.08 * drive - 0.12 * thick + 0.12 * (sm - 0.55) - 0.14 * front - 0.05 * held, awake)
               - alone * (0.05 + 0.06 * mound * (1.0 - held) + 0.10 * front)
               + 1.35 * gone + 0.12 * waneAmt + 0.18 * waneAmt * waneAmt
               - 0.28 * wispOn * wispZone * (1.0 - gone) - 0.30 * sin(PI * cond);

    // The far sheet: broad, slow, standing a little higher than the rest.
    vec2 w = p + stir * 0.70;
    vec3 nf = vapour3(vec2(w.x * 1.25 + time * 0.050, (w.y - roll) * 3.30 + time * 0.012));
    float df = stand(nf.x, bank(y < 0.0 ? y / (hup * 1.50) : y / (hdn * 1.30)) * open, keep + 0.04 + alone * (0.06 * drive + 0.05 * held));

    // The middle sheet: the body of the bank, sheared as it goes.
    w = p + stir;
    vec3 nm = vapour4(vec2(w.x * 2.00 - time * 0.085 + w.y * 0.9, (w.y - roll) * 5.20 - time * 0.020));
    float dm = stand(nm.x, bank(y < 0.0 ? y / hup : y / hdn) * open + 0.50 * seat, keep);

    // The near sheet: loose wisps that rise as they drift.
    w = p + stir * 1.45;
    vec3 nn = vapour3(vec2(w.x * 3.10 + time * 0.150 - w.y * 1.4, (w.y - roll) * 7.40 + time * 0.060) + 31.0);
    float dn = stand(nn.x, bank(y < 0.0 ? y / (hup * 1.30) : y / hdn) * open + 0.45 * seat, keep + 0.20);

    // A bead the item is drawn over stands in the mist: in front of the far
    // sheets above the horizon, behind all of it below, and the near wisps
    // cross its foot.
    if (frame.w > 0.001) {
        float clear = frame.w * beads * (1.0 - smoothstep(-0.05, 0.10, p.y));
        df *= 1.0 - clear;
        dm *= 1.0 - clear;
        dn *= 1.0 - 0.45 * clear;
    }

    // The lantern. A ribbon has its own, hottest at its centre; a bed has only
    // the beads over it. A bead over a ribbon adds its light to the crest.
    float own = (0.46 + 0.50 * exp(-(sq(p.x - cx) / 0.55 + sq(y) / 0.034)) + 0.16 * exp(-(sq(p.x - cx) / 0.080 + sq(y) / 0.0070)))
              * (0.82 + 0.46 * drive) * mix(1.0, 0.86 + 0.20 * deep, held) * (1.14 - 0.26 * sm);
    float lamp = mix(0.05 + 1.05 * min(lit, 1.0), own + 0.95 * lit, awake);
    lamp *= 1.0 + (1.0 + 0.2 * alone) * front + 0.9 * sin(PI * cond) + 0.35 * waneAmt * waneAmt + 0.32 * duskAmt;
    // The hearth: a light inside the bank, where a bead's would have fallen on
    // it. It breathes; speech widens it and sends it through the four colours;
    // latched it is wider still and steady. Waiting, it goes down into the
    // wisp, and released it is out before the mist is.
    float glow = 0.0, heart = 0.0, aura = 0.0, pearl = 0.0;
    vec3 hearthCol = vec3(1.0);
    if (alone > 0.001) {
        float hx = p.x - cx;
        float wide = 0.34 + 0.17 * drive + 0.13 * held;
        float tall = 0.052 + 0.050 * drive + 0.008 * held;
        float lit0 = mix(0.62 + 0.16 * deep + 0.46 * drive + 0.20 * level, 1.00 + 0.10 * deep + 0.12 * drive, held);
        float burn = alone * lit0 * (1.0 - smoothstep(0.04, 0.55, waneAmt)) * sq(1.0 - gone);
        glow = burn * exp(-(sq(hx / wide) + sq((y + 0.010) / tall)));
        heart = burn * exp(-(sq(hx / (0.40 * wide)) + sq(y / (0.42 * tall))));
        aura = burn * exp(-(sq(hx / (1.45 * wide)) + sq((y + 0.045) / (2.7 * tall))));
        // Latched, the core: a spindle of light lying in the hollow of the basin.
        pearl = burn * held * (0.88 + 0.12 * deep) * exp(-(sq(hx / 0.19) + sq((y - 0.004) / 0.0150)));
        lamp += 0.78 * glow + 0.46 * heart;
        // Its colour: at rest the two in the middle; speaking, it swings out to all four.
        float swing = (0.12 + 0.60 * drive * (1.0 - held)) * sin(time * 0.90 + 0.6) + 0.08 * sin(time * 0.31);
        hearthCol = four(swing, 0.0);
    }
    // Follow-up dissipation: the shrinking mist concentrates into a warm glowing wisp at centre.
    float wispHeart = (0.50 * wispOn + 0.68 * duskAmt)
                    * exp(-(sq((p.x - wispX) / (0.30 + 0.14 * day)) + sq(y / 0.068)));
    lamp += wispHeart * (1.0 - 0.65 * gone);
    // A command's rain comes down into the bed in columns, and each lights it where it lands.
    float rainy = clamp(code, 0.0, 1.0) * (1.0 - awake);
    if (rainy > 0.001) {
        float fall = lattice(vec2(P.x / 0.0778 + 2.0 * s1.x, time * 2.2)).x;
        lamp *= 1.0 + rainy * 1.1 * fall * fall * fall;
    }
    // Which way the light comes from here.
    vec2 toward = mix(vec2(cx - p.x, -y * 3.0 - 0.05), oA.xy - p, clamp(lit * 1.4, 0.0, 1.0) * step(0.002, oA.z));
    toward /= length(toward) + 0.08;
    // A billow is brighter on the side it turns to the light.
    float relief = clamp(-dot(nm.yz, toward) * 0.36, -1.0, 1.0);
    // And the thin air round the bank holds a little of the light too.
    float haze = bank(y < 0.0 ? y / (hup * 1.9 + 0.03 * day) : y / (hdn * 1.8 + 0.03 * day)) * open * (0.30 + 1.0 * nf.x) * (1.0 - gone);

    // The colours: four pools of light that drift along the bank and into each
    // other. The far sheet is a little out of step with the near. Drawn in,
    // the four are drawn in together; as follow-up wanes, they warm toward c4.
    float ps = clamp(mix(p.x / SPAN, s, cond), -1.0, 1.0) + 0.30 * (s1.x - 0.5) + 0.10 * sin(time * 0.17);
    vec3 pool = four(ps, 0.0);
    vec3 far = mix(pool, four(ps, 1.0), mix(0.40, 0.16, lightMode));
    pool = mix(pool, c4.rgb, 0.86 * ember);
    far = mix(far, c4.rgb, 0.78 * ember);
    pool = mix(pool, rainCol.rgb, 0.54 * rainy);
    far = mix(far, rainCol.rgb, 0.40 * rainy);
    // A colour in mist is a little purer than the same colour as a surface.
    vec3 tintN = clamp(mix(vec3(dot(pool, LUMA)), pool, 1.16), 0.0, 1.0);
    vec3 tintF = clamp(mix(vec3(dot(far, LUMA)), far, 1.16), 0.0, 1.0);
    // What the hearth lights takes the hearth's colour.
    vec3 tintH = clamp(mix(vec3(dot(hearthCol, LUMA)), hearthCol, 1.16), 0.0, 1.0);
    tintN = mix(tintN, tintH, clamp(0.66 * glow, 0.0, 0.78));
    tintF = mix(tintF, tintH, clamp(0.44 * glow, 0.0, 0.60));

    // How much light each sheet stops.
    float body = 1.0 + 0.30 * thick;
    float af = 1.0 - exp(-1.15 * body * df);
    float am = 1.0 - exp(-1.45 * body * dm);
    float an = 1.0 - exp(-1.20 * body * dn);
    float depth = df * 0.55 + dm + dn * 0.6;
    // The silver lining: thin vapour passes the light, deep vapour keeps it.
    float rimF = 4.0 * df * (1.0 - df), rimM = 4.0 * dm * (1.0 - dm), rimN = 4.0 * dn * (1.0 - dn);

    // The silk. Four threads tied to the ribbon's two ends, woven inside the
    // bank and carried by the same stirring; latched, parted into an open eye.
    vec3 h1 = mix(c1.rgb, c4.rgb, 0.80 * ember), h2 = mix(c2.rgb, c4.rgb, 0.80 * ember), h3 = mix(c3.rgb, c4.rgb, 0.80 * ember), h4 = c4.rgb;
    lightSum = vec3(0.0);
    sheen = vec3(0.0);
    passed = vec3(1.0);
    coreSum = 0.0;
    coreSq = 0.0;
    float silk = awake * smoothstep(0.0, 0.30, sm) * (0.50 + 0.80 * sm) * (1.0 - smoothstep(0.15, 0.70, cond)) * sq(1.0 - gone);
    if (silk > 0.003) {
        float sl = s / wReach;
        float bow = pow(max(1.0 - sl * sl, 0.0), 1.5);
        float taper = smoothstep(1.0, 0.50, abs(sl));
        float xw = p.x + 0.55 * stir.x;
        float ride = 0.45 * stir.y * bow;
        float A = (0.026 + RISE * drive * (0.90 + 0.20 * s2.x)) * (1.0 + 0.16 * front) * (1.0 + 0.5 * gone) * (1.0 + 1.2 * sin(PI * cond));
        float fine = 0.006 * level;
        // The eye: two arcs over the horizon and two under, breathing.
        float H = (0.074 + 0.034 * deep + 0.046 * drive) * bow;
        float f1 = mix((A * weave(xw, 2.3, 0.61, 0.0, 5.1, 0.90, 1.3) + fine * sin(23.0 * p.x + time * 7.1)) * bow + ride,
                       -H * (1.0 + 0.05 * sin(4.0 * p.x - time * 0.9)), held);
        float f2 = mix((A * weave(xw, 3.1, -0.47, 1.9, 4.3, -0.70, 4.0) + fine * sin(19.0 * p.x - time * 6.3 + 2.0)) * bow + ride,
                       H * 0.86 * (1.0 + 0.05 * sin(4.4 * p.x + time * 0.8 + 1.0)), held);
        float f3 = mix((A * weave(xw, 3.9, 0.83, 4.1, 2.6, 1.10, 0.4) + fine * sin(27.0 * p.x + time * 8.2 + 4.0)) * bow + ride,
                       -H * 0.44 * (1.0 + 0.08 * sin(5.0 * p.x - time * 1.1 + 2.0)), held);
        float f4 = mix((A * weave(xw, 2.7, -0.29, 2.7, 6.0, -0.55, 5.2) + fine * sin(21.0 * p.x - time * 5.4 + 1.0)) * bow + ride,
                       H * 0.38 * (1.0 + 0.08 * sin(5.4 * p.x + time * 1.0 + 3.0)), held);
        // A word's front runs along each thread a step behind the last.
        float sa = abs(s) + 0.10 * (s1.x - 0.5) - (1.0 - tick) * 1.04;
        float bornS = smoothstep(0.0, 0.40, tick) * step(0.001, tick);
        float m1 = bornS * exp(-sq((sa - 1.5 * PRISM) / 0.060)), m2 = bornS * exp(-sq((sa - 0.5 * PRISM) / 0.060));
        float m3 = bornS * exp(-sq((sa + 0.5 * PRISM) / 0.060)), m4 = bornS * exp(-sq((sa + 1.5 * PRISM) / 0.060));
        float gain = silk * taper * (0.80 + 0.36 * drive) * inside;
        float wd = HAIR * (0.34 + 0.66 * taper) * (1.0 + 0.30 * drive) * mix(1.0, 1.06, lightMode);
        stroke(y, f1, wd * (1.0 + 0.30 * m1), gain * (1.0 + 1.5 * m1), h1);
        stroke(y, f2, wd * (1.0 + 0.30 * m2), gain * (1.0 + 1.5 * m2), h2);
        stroke(y, f3, wd * (1.0 + 0.30 * m3), gain * (1.0 + 1.5 * m3), h3);
        stroke(y, f4, wd * (1.0 + 0.30 * m4), gain * (1.0 + 1.5 * m4), h4);
    }
    // Where two threads cross the light pools.
    float cross = max(0.5 * (coreSum * coreSum - coreSq), 0.0);

    // The vapour the beads give off, and how far it falls.
    float ap = 0.0, rimP = 0.0, glowP = 0.0;
    vec3 tintP = tintN;
    float off = max(cond, hang);
    if (off > 0.003) {
        float gA, gB, gC;
        float kp = 0.30 - 0.10 * thick - 0.14 * hang + 0.5 * gone;
        float dA = plume(p, oA, off, mix(1.25 * oA.z + 0.24, -oA.y + 0.02, hang), kp, gA);
        float dB = plume(p, oB, off, mix(1.25 * oB.z + 0.24, -oB.y + 0.02, hang), kp, gB);
        float dC = plume(p, oC, off, mix(1.25 * oC.z + 0.24, -oC.y + 0.02, hang), kp, gC);
        float dp = max(dA, max(dB, dC)) * (1.0 - 0.86 * beads) * inside;
        ap = 1.0 - exp(-1.30 * body * dp);
        rimP = 4.0 * dp * (1.0 - dp);
        glowP = (dA * gA + dB * gB + dC * gC) / (dA + dB + dC + 0.0001);
        // Where it lands it is the bank's, and lit by the bank's own lantern.
        glowP = mix(glowP, max(glowP, lamp), hang * smoothstep(-0.30, 0.0, p.y));
        // Its colours are the four, across the bead it leaves.
        vec4 o = dB > max(dA, dC) ? oB : (dC > dA ? oC : oA);
        tintP = four(clamp((p.x - o.x) / (1.5 * max(o.z, 0.05)), -1.0, 1.0) * 0.86 + 0.20 * (s1.x - 0.5), 0.0);
        tintP = clamp(mix(vec3(dot(tintP, LUMA)), tintP, 1.16), 0.0, 1.0);
        tintP = mix(tintP, tintN, hang * smoothstep(-0.25, 0.0, p.y));
    }

    vec3 rgb = vec3(0.0);
    float a = 0.0;
    if (lightMode < 0.999) {
        vec3 white = mix(vec3(1.0, 0.98, 0.94), tintN, 0.50);
        // What a bead's light falls on is a little whiter for it.
        vec3 tN = mix(tintN, white, 0.30 * clamp(lit, 0.0, 1.0) * awake);
        // And the heart of the hearth is whiter than the rest of it.
        tN = mix(tN, vec3(1.0, 0.98, 0.94), clamp(0.34 * heart, 0.0, 0.50));
        // Far to near. Each sheet shines with the lantern's light and is in
        // the way of the one behind it; a near wisp is dark at its heart and
        // bright at its margin.
        vec3 l = tintF * af * lamp * (0.34 + 0.16 * rimF);
        l += tintF * haze * lamp * 0.12;
        // The hearth's light in the air over the bank, and more of it in the vapour.
        l += tintH * aura * (0.045 + 0.15 * (1.0 - exp(-1.4 * depth)));
        l = l * (1.0 - 0.34 * am)
          + tN * am * lamp * (0.48 + 0.14 * rimM + 0.16 * relief);
        // The silk runs inside the bank: the vapour round it holds its light,
        // and the near sheet passes in front of it.
        l += lightSum * (0.62 + 0.38 * exp(-1.8 * dn)) + sheen * (0.045 + 0.30 * am) + white * cross * 0.85;
        l = l * (1.0 - 0.42 * an * (1.0 - 0.6 * rimN))
          + mix(tN, white, 0.12) * an * lamp * (0.10 + 0.34 * rimN);
        // What the beads give off, lit from the rim it leaves.
        l = l * (1.0 - 0.30 * ap) + mix(tintP, white, 0.26) * ap * glowP * (0.20 + 0.40 * rimP);
        // The glow that hangs in the deep of it, and the front of a word.
        l += tN * 0.10 * (1.0 - exp(-1.6 * depth)) * (0.4 + 0.6 * lamp);
        l += (prism * (0.62 + 0.30 * alone) + white * crest * (0.26 + 0.40 * alone)) * (1.0 - exp(-2.2 * depth));
        l += mix(tintH, vec3(1.0, 0.98, 0.94), 0.60) * pearl * 0.62;
        // Brighter is brighter in its own colour; only the hottest of it whitens.
        float hot = max(l.r, max(l.g, l.b));
        // The last trace of it is let go: a level or two of light over a wide
        // patch of desktop is not mist, it is a stain with an outline.
        float toe = smoothstep(0.0, 0.035, hot);
        l *= toe;
        hot *= toe;
        float la = 1.0 - exp(-1.30 * hot);
        l = mix(l * la / max(hot, 0.0001), vec3(la), 0.22 * smoothstep(1.0, 2.8, hot));
        // And it is in the way of whatever is behind it. Only in the deep of
        // it and only where it is lit: thin or unlit vapour over a window
        // paler than the glass would be a smudge round the bank.
        float ground = VEIL * sq(1.0 - exp(-1.5 * (dm + 0.6 * dn + 0.5 * ap))) * (1.0 - la) * smoothstep(0.10, 0.60, la);
        rgb = l + mix(bodyCol.rgb, tintF, 0.10) * ground;
        a = la + ground;
    }
    if (lightMode > 0.001) {
        // Watercolour. The paper's tooth takes the pigment unevenly; a wash
        // dries a little darker at its margin; the lantern parts it.
        float tooth = 0.95 + 0.10 * hash(floor(gl_FragCoord.xy * 0.5));
        float clear = clamp(0.62 * (lamp - 0.50), 0.0, 0.80) * (0.50 + 0.45 * drive);
        float shade = 1.0 - 0.30 * relief;
        // Pigment a little purer than the colour it is named for, so two
        // washes over each other stay a colour.
        vec3 pN = clamp(mix(vec3(dot(tintN, LUMA)), tintN, 1.22), 0.0, 1.0);
        vec3 pF = clamp(mix(vec3(dot(tintF, LUMA)), tintF, 1.22), 0.0, 1.0);
        vec3 t = vec3(1.0);
        t *= 1.0 - (1.0 - pF) * WASH * 0.62 * af * (0.70 + 0.42 * rimF) * tooth;
        t *= 1.0 - (1.0 - pN) * WASH * am * (0.62 + 0.46 * rimM) * shade * tooth * (1.0 - 0.72 * clear);
        t *= 1.0 - (1.0 - pN) * WASH * 0.70 * an * (0.50 + 0.60 * rimN) * tooth;
        vec3 pP = clamp(mix(vec3(dot(tintP, LUMA)), tintP, 1.22), 0.0, 1.0);
        t *= 1.0 - (1.0 - pP) * WASH * 0.66 * ap * (0.50 + 0.60 * rimP) * tooth;
        // The hearth: where the lantern parts the wash, a clean wash of its own
        // colour, and latched, its core is one stroke of it.
        vec3 pH = clamp(mix(vec3(dot(tintH, LUMA)), tintH, 1.22), 0.0, 1.0);
        t *= 1.0 - (1.0 - pH) * WASH * clamp(0.26 * heart * (1.0 - exp(-2.2 * depth)) + 0.80 * pearl, 0.0, 0.90) * tooth;
        // A word's front is a stroke of each colour in turn.
        t *= 1.0 - (1.0 - clamp(prism, 0.0, 1.0)) * clamp(0.50 * max(prism.r, max(prism.g, prism.b)), 0.0, 0.8) * (1.0 - exp(-2.2 * depth));
        // The silk is ink, over the wash.
        t *= passed;
        float ia = 1.0 - min(t.r, min(t.g, t.b));
        vec3 ink = t - (1.0 - ia);                   // premultiplied: over white it is exactly t
        // The mist itself: paper-white vapour, in the way of what is behind.
        float mistv = (VEIL + 0.38) * (1.0 - exp(-1.7 * (depth + 0.6 * ap)));
        vec3 paper = mix(bodyCol.rgb, vec3(1.0), 0.35 * clear * am);
        vec3 lr = ink + (1.0 - ia) * paper * mistv;
        float lalpha = ia + (1.0 - ia) * mistv;
        // Where two threads cross the ink parts: clear paper.
        float part = 0.45 * clamp(cross, 0.0, 1.0) * (1.0 - ia);
        lr = mix(lr, vec3(1.0), part);
        lalpha = mix(lalpha, 1.0, part);
        if (lightMode > 0.999) {
            rgb = lr;
            a = lalpha;
        } else {
            rgb = mix(rgb, lr, lightMode);
            a = mix(a, lalpha, lightMode);
        }
    }

    // Break up banding in the glow, then keep the colour inside its alpha.
    rgb += (hash(gl_FragCoord.xy) - 0.5) / 255.0 * smoothstep(0.0, 0.02, a);
    rgb = clamp(rgb, 0.0, 1.0);
    a = clamp(max(a, max(rgb.r, max(rgb.g, rgb.b))), 0.0, 1.0);

    fragColor = vec4(rgb, a) * qt_Opacity;
}
