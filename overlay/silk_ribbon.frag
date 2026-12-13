#version 440

// SPDX-License-Identifier: MIT
//
// The fogg silk ribbon: the spark drawn out along a horizon in full colour.
// Four filaments of light are tied to the same two points, left and right, and
// woven between them along a hairline spine. They are drawn the way a broad nib
// draws: full on the stroke that falls, a hairline on the one that rises, so
// the weave reads as writing and never as a meter. Where two cross, light pools.
//
// Every state keeps the desktop's full four-colour theme palette (no monochrome):
//
//   listening  the four colours weave, wider the longer you speak. What opens
//              them is `flow`, speech with its pauses held across, so a long
//              sentence is one swell and not a flapping. Raw `level` adds a
//              fine shimmer to the stroke.
//   dictation  the same full-colour silk, kept lower and calmer along the
//              horizon. Each time words land (`tick`) a prism mark runs from
//              the centre out to both tips. On release (`snap`) the line zips
//              inward to a point and is gone. Work running underneath keeps
//              braiding gently behind the dictation weave.
//   latched    hands-free (`poise`): the four threads part into a calm open
//              eye — two arcs above the spine and two below — and breathe.
//   thinking   the weave draws tight into a four-strand braid that travels
//              along the spine: the bead's ring, unrolled.
//   tasks      the ribbon is one line with up to three crests on it, one for
//              each task fogg is running: the task in focus in the middle (A),
//              the others smaller, left and right (B, C), each with a bead of
//              light at its heart and a taut thread between them.
//   speaking   echoes of the line peel off above and below it and travel
//              outward with fogg's voice.
//   waiting    the lit span draws in from both tips toward an ember at the
//              centre. How much of the line is still lit is how much of the
//              wait remains; the spine stays, to measure it against.
//
// On a dark desktop the filaments are light. On a light one (`lightMode`) they
// are ink: translucent pigment that takes light away and darkens where strokes
// overlap, with a clear bright heart and a faint veil of paper behind it.
//
// Compile after editing:
//   /usr/lib/qt6/bin/qsb --qt6 -o silk_ribbon.frag.qsb silk_ribbon.frag

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float time;      // phase in seconds; the host runs it a little faster with `flow`
    float level;     // 0..1 voice level, smoothed: the fine shimmer, and fogg's own voice
    float flow;      // 0..1 speech with its pauses held: 380 ms up, 1.6 s hang, 580 ms down
    float think;     // crest A: 0 listening .. 1 thinking
    float flash;     // crest A: 1 -> 0 burst when an action lands
    float alarm;     // crest A: 0..1 turns the light red
    float voice;     // 0..1 fogg itself is speaking
    float wane;      // 0 awake .. 1 asleep: how far the lit span has drawn in
    float dusk;      // 0..1 the last moments of the wait: the ember warms
    float ask;       // crest A: 0..1 waiting for a spoken yes
    float poise;     // 0..1 latched hands-free: filaments part into a calm open eye
    float lightMode; // 0 light on a dark desktop .. 1 ink on a light one
    float tick;      // 1 -> 0 dictated words landing: a prism mark runs out to both tips
    float snap;      // 0 -> 1 dictation released: the line zips in to a point
    vec4 frame;      // xy: the item's size, in bead diameters
    // One crest, from the lobe of the same name:
    //   lobe  x centre, z radius (0: no crest)
    //   vibe  w dictation turn (calmer profile, full colour kept)
    //   pose  z A: work alive underneath, B and C: thinking; w failed
    vec4 lobeA;
    vec4 vibeA;
    vec4 poseA;
    vec4 lobeB;
    vec4 poseB;
    vec4 lobeC;
    vec4 poseC;
    vec4 c1;
    vec4 c2;
    vec4 c3;
    vec4 c4;
    vec4 bodyCol;  // the ground behind the line: near black, or paper
    vec4 alarmCol; // an error's
};

const float PI = 3.14159265;
const vec3 LUMA = vec3(0.30, 0.59, 0.11);
const float SPAN = 1.16;     // half the line's length, in bead diameters
const float NIB = 0.62;      // the angle the nib is held at, radians
const float HAIR = 0.0125;   // half the widest stroke
const float RISE = 0.215;    // how far the weave opens at full flow
const float LOW = 0.68;      // calmer dictation profile while keeping full colour
const float BRAID = 6.4;     // turns of the braid per bead diameter, in radians
const float SHIMMER = 0.18;  // how much of the swell is the raw level's
const float ECHO = 0.46;     // how far an echo travels before it is gone
const float INK = 0.86;      // how much light a stroke of pigment takes
const float PRISM = 0.045;   // how far apart a word's four colours lead each other

// Worked out once for the pixel.
float pxl;      // one pixel, in bead diameters
float dpx;      // the same, signed, along x
vec3 lightSum;  // dark: the light of every stroke
vec3 passed;    // light: what is left of the paper's light under the ink
float coreSum;  // every stroke's core, and their squares: where two cross,
float coreSq;   // the first is more than the second

float sq(float x) { return x * x; }

float hash(vec2 p) {
    return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453);
}

float grey(vec3 c) {
    return mix(dot(c, LUMA), max(c.r, max(c.g, c.b)), 0.5);
}

// A heartbeat: two beats and a rest. The bead's own.
float heart(float t) {
    float x = fract(t * 0.70);
    return exp(-sq((x - 0.10) / 0.06)) + 0.6 * exp(-sq((x - 0.30) / 0.07));
}

// One crest: how much of the line belongs to it here.
float crest(float x, vec4 L) {
    if (L.z < 0.002)
        return 0.0;
    return pow(L.z / 0.5, 0.7) * exp(-sq(x - L.x) / (0.46 * L.z * L.z + 0.0004));
}

// A free filament: two waves of its own, one going each way.
float weave(float x, float k1, float v1, float p1, float k2, float v2, float p2) {
    return 0.62 * sin(k1 * x + time * v1 + p1) + 0.38 * sin(k2 * x - time * v2 + p2);
}

// One stroke. `f` is the filament's height over the spine here, `y` ours;
// `w` half its width at the full of the nib, `lit` how bright it is, `col` its
// colour. The nib is held at one angle, so the stroke is as wide as its
// direction lets it be.
void stroke(float y, float f, float w, float lit, vec3 col) {
    float slope = dFdx(f) / dpx;
    float d = abs(y - f) / sqrt(1.0 + slope * slope);
    float nib = 0.34 + 0.66 * abs(sin(atan(slope) - NIB));
    float want = w * nib;
    float ww = max(want, 0.72 * pxl);
    // A stroke finer than a pixel is drawn a pixel wide and that much fainter.
    lit *= want / ww;
    float core = ww * ww / (d * d + ww * ww);
    float glow = exp(-d * d / (2.0 * sq(0.020 + 1.5 * w)));
    if (lightMode < 0.999)
        lightSum += col * lit * (0.78 * core * core + 0.26 * core + 0.11 * glow);
    if (lightMode > 0.001) {
        // Ink: a flat wash to the stroke's edge, a little darker where it
        // pools at the edge, and a faint bleed into the paper.
        float e = 1.9 * ww;
        float wash = smoothstep(e + pxl, e - pxl, d);
        float pool = exp(-sq((d - 0.80 * e) / (0.30 * e + 0.5 * pxl)));
        float cover = clamp(lit, 0.0, 1.0) * (wash * (0.80 + 0.20 * pool) + 0.06 * glow);
        passed *= 1.0 - (1.0 - col) * INK * cover;
    }
    coreSum += core * lit;
    coreSq += core * core * lit * lit;
}

void main() {
    // One unit is the bead's diameter, as in spark.frag, so the same item
    // and the same lobes can feed either.
    vec2 p = (qt_TexCoord0 - 0.5) * frame.xy;
    pxl = max(fwidth(p.y), 0.00001);
    dpx = dFdx(p.x);
    dpx = abs(dpx) > 0.000001 ? dpx : pxl;

    float dict = clamp(vibeA.w, 0.0, 1.0);
    float under = clamp(poseA.z, 0.0, 1.0) * dict;
    float held = clamp(poise, 0.0, 1.0);

    // The crests. Alone, A is the whole line; with company the line pinches
    // to a thread between them.
    float gA = crest(p.x, lobeA), gB = crest(p.x, lobeB), gC = crest(p.x, lobeC);
    float gAll = gA + gB + gC + 0.0001;
    float split = smoothstep(0.0, 0.25, lobeB.z + lobeC.z);
    float wA = mix(1.0, gA / gAll, split);
    float wB = split * gB / gAll;
    float wC = split * gC / gAll;
    // Thinking belongs to a crest.
    float tk = clamp(wA * think + wB * poseB.z + wC * poseC.z, 0.0, 1.0);
    float warm = wA * ask;
    float red = clamp(wA * max(alarm, poseA.w) + wB * poseB.w + wC * poseC.w, 0.0, 1.0);

    // The span: a little shorter while it thinks alone, drawn in by the wait,
    // and on release zipped to a point.
    float zip = snap * snap * (3.0 - 2.0 * snap);
    float span = max(SPAN * (1.0 - 0.10 * think * (1.0 - split)) * (1.0 - zip), 0.004);
    float s = p.x / span;
    float day = 1.0 - wane;
    float reach = max(day, 0.06);
    float sl = s / reach;                       // -1..1 along the part still lit
    float tips = sq(max(1.0 - s * s, 0.0));
    float edgeSoft = 0.035 + 0.05 * wane * day;
    float lit = smoothstep(1.0 + edgeSoft, 1.0 - edgeSoft, abs(sl));
    // A stroke begins and ends fine: the filaments thin away toward the tips.
    float taper = smoothstep(1.0, 0.52, abs(sl));

    // How far the filaments may leave the spine here: nothing at the tips,
    // so all four are tied to the same two points.
    float bow = pow(max(1.0 - sl * sl, 0.0), 1.5);
    float open = mix(bow, bow * (0.07 + 1.25 * min(gAll, 1.15)), split);
    // With company the line between the crests is a thread.
    float thread = mix(1.0, 0.30 + 0.70 * min(gAll, 1.0), split);

    // What opens them: speech, held across its pauses, and a little of the
    // raw level. Dictation stays calmer while keeping full theme colour.
    float drive = clamp(mix(flow, level, SHIMMER), 0.0, 1.0);
    float breath = 0.5 + 0.5 * sin(time * 1.3);
    float deep = 0.5 + 0.5 * sin(time * 0.85);
    float calm = mix(1.0, LOW, dict);
    // Words landing: a prism mark that runs from the centre out to both tips.
    float mark = 0.0, markAt = 1.0 - tick;
    float m1 = 0.0, m2 = 0.0, m3 = 0.0, m4 = 0.0;
    if (tick > 0.001) {
        float born = smoothstep(0.0, 0.40, tick);
        float sa = abs(s) - markAt;
        mark = born * exp(-sq(sa / 0.085));
        m1 = born * exp(-sq((sa - 1.5 * PRISM) / 0.060));
        m2 = born * exp(-sq((sa - 0.5 * PRISM) / 0.060));
        m3 = born * exp(-sq((sa + 0.5 * PRISM) / 0.060));
        m4 = born * exp(-sq((sa + 1.5 * PRISM) / 0.060));
    }
    float A = (0.030 + 0.010 * breath * (1.0 - dict) + RISE * drive * (1.0 + 0.10 * breath)) * calm
            * (1.0 + 0.24 * warm * heart(time) + 0.9 * flash * exp(-s * s * 6.0)) * (1.0 - zip)
            * (1.0 + 0.16 * mark);
    float Ab = (0.100 + 0.020 * sin(1.7 * p.x - time * 2.1) + 0.02 * level) * (1.0 + 0.25 * split);

    // The four filaments: free, each at its own pace; latched, parted into a
    // calm open eye; thinking, the four quarter-turns of one braid.
    float fine = 0.009 * level * calm;
    float bp = BRAID * p.x - time * 2.6;
    float eyeH = (0.085 + 0.036 * deep + 0.045 * drive) * calm;
    float free1 = A * weave(p.x, 2.3, 0.61, 0.0, 5.1, 0.90, 1.3) + fine * sin(23.0 * p.x + time * 7.1);
    float free2 = A * mix(1.0, 0.76, dict) * weave(p.x, 3.1, -0.47, 1.9, 4.3, -0.70, 4.0) + fine * sin(19.0 * p.x - time * 6.3 + 2.0);
    float free3 = A * mix(1.0, 0.90, dict) * weave(p.x, 3.9, 0.83, 4.1, 2.6, 1.10, 0.4) + fine * sin(27.0 * p.x + time * 8.2 + 4.0);
    float free4 = A * mix(1.0, 0.64, dict) * weave(p.x, 2.7, -0.29, 2.7, 6.0, -0.55, 5.2) + fine * sin(21.0 * p.x - time * 5.4 + 1.0);
    float held1 = -eyeH * (1.0 + 0.05 * sin(4.0 * p.x - time * 0.9));
    float held2 = eyeH * 0.86 * (1.0 + 0.05 * sin(4.4 * p.x + time * 0.8 + 1.0));
    float held3 = -eyeH * 0.44 * (1.0 + 0.08 * sin(5.0 * p.x - time * 1.1 + 2.0));
    float held4 = eyeH * 0.38 * (1.0 + 0.08 * sin(5.4 * p.x + time * 1.0 + 3.0));
    float f1 = mix(mix(free1, held1, held), Ab * sin(bp), tk) * open;
    float f2 = mix(mix(free2, held2, held), Ab * sin(bp + PI * 0.5), tk) * open;
    float f3 = mix(mix(free3, held3, held), Ab * sin(bp + PI), tk) * open;
    float f4 = mix(mix(free4, held4, held), Ab * sin(bp + PI * 1.5), tk) * open;
    // In the braid the strand that is in front is the brighter and the wider.
    float z1 = mix(1.0, 0.30 + 0.70 * (0.5 + 0.5 * cos(bp)), tk);
    float z2 = mix(1.0, 0.30 + 0.70 * (0.5 + 0.5 * cos(bp + PI * 0.5)), tk);
    float z3 = mix(1.0, 0.30 + 0.70 * (0.5 + 0.5 * cos(bp + PI)), tk);
    float z4 = mix(1.0, 0.30 + 0.70 * (0.5 + 0.5 * cos(bp + PI * 1.5)), tk);

    // Full desktop theme colours across every state (warm when asking/waning, red on error).
    float ember = clamp(0.55 * warm + 0.50 * dusk + 0.22 * wane, 0.0, 1.0);
    vec3 h1 = mix(c1.rgb, c4.rgb, ember);
    vec3 h2 = mix(c2.rgb, c4.rgb, ember);
    vec3 h3 = mix(c3.rgb, c4.rgb, ember);
    vec3 h4 = c4.rgb;
    vec3 along = mix(mix(h1, h2, smoothstep(-1.0, -0.2, s)), mix(h3, h4, smoothstep(0.2, 1.0, s)), smoothstep(-0.35, 0.35, s));
    if (red > 0.001) {
        h1 = mix(h1, alarmCol.rgb * (0.55 + 0.75 * grey(h1)), red);
        h2 = mix(h2, alarmCol.rgb * (0.55 + 0.75 * grey(h2)), red);
        h3 = mix(h3, alarmCol.rgb * (0.55 + 0.75 * grey(h3)), red);
        h4 = mix(h4, alarmCol.rgb * (0.55 + 0.75 * grey(h4)), red);
    }

    lightSum = vec3(0.0);
    passed = vec3(1.0);
    coreSum = 0.0;
    coreSq = 0.0;

    // The same light in less room burns brighter.
    float less = 1.0 + 0.6 * wane * wane + 0.4 * dusk + 1.6 * zip;
    float gain = lit * taper * thread * less * (0.82 + 0.36 * drive + 0.16 * tk);
    float w = HAIR * (0.34 + 0.66 * taper) * (1.0 + 0.30 * drive + 0.18 * mark) * mix(1.0, 1.25, lightMode);

    if (under > 0.003) {
        // Work running underneath dictation: its braid keeps turning deeper behind the weave.
        float sunk = under * (0.58 + 0.10 * sin(time * 1.3)) * lit * taper;
        float ub = 0.072 * bow;
        stroke(p.y, ub * sin(bp), w * 0.76, sunk * (0.30 + 0.70 * (0.5 + 0.5 * cos(bp))), h1);
        stroke(p.y, ub * sin(bp + PI * 0.5), w * 0.76, sunk * (0.30 + 0.70 * (0.5 + 0.5 * cos(bp + PI * 0.5))), h2);
        stroke(p.y, ub * sin(bp + PI), w * 0.76, sunk * (0.30 + 0.70 * (0.5 + 0.5 * cos(bp + PI))), h3);
        stroke(p.y, ub * sin(bp + PI * 1.5), w * 0.76, sunk * (0.30 + 0.70 * (0.5 + 0.5 * cos(bp + PI * 1.5))), h4);
        coreSum = 0.0;
        coreSq = 0.0;
        gain *= 1.0 - 0.18 * under;
    }
    stroke(p.y, f1, w * (0.80 + 0.20 * z1) * (1.0 + 0.25 * m1), gain * z1 * (1.0 + 1.2 * m1), h1);
    stroke(p.y, f2, w * (0.80 + 0.20 * z2) * (1.0 + 0.25 * m2), gain * z2 * (1.0 + 1.2 * m2), h2);
    stroke(p.y, f3, w * (0.80 + 0.20 * z3) * (1.0 + 0.25 * m3), gain * z3 * (1.0 + 1.2 * m3), h3);
    stroke(p.y, f4, w * (0.80 + 0.20 * z4) * (1.0 + 0.25 * m4), gain * z4 * (1.0 + 1.2 * m4), h4);

    // Where two strokes cross the light pools: more than either, and whiter.
    float pool = max(0.5 * (coreSum * coreSum - coreSq), 0.0);
    vec3 white = mix(vec3(1.0, 0.98, 0.94), along, 0.25);

    // The spine: a hairline from tip to tip. It stays when the light has drawn
    // in, so what is lit can be measured against the whole.
    float hw = max(0.0034, 0.55 * pxl);
    float spine = (0.0034 / hw) * hw * hw / (p.y * p.y + hw * hw) * sqrt(tips);
    float spineLit = spine * mix(0.30, 0.34 + 0.16 * drive, lit) * (1.0 + 1.6 * mark) * (1.0 + 2.0 * zip);

    // The beads of the crests, with company; and the ember the light draws in to.
    float beads = split * (wA * exp(-(sq(p.x - lobeA.x) / 0.0060 + sq(p.y) / 0.0016)) * (0.60 + 0.40 * breath)
                         + wB * exp(-(sq(p.x - lobeB.x) / 0.0036 + sq(p.y) / 0.0011)) * (0.60 + 0.40 * sin(time * 2.4 + 1.7))
                         + wC * exp(-(sq(p.x - lobeC.x) / 0.0036 + sq(p.y) / 0.0011)) * (0.60 + 0.40 * sin(time * 2.4 + 3.9)));
    float coal = exp(-(sq(p.x) / (0.020 + 0.05 * day) + sq(p.y) / 0.0030))
               * (0.50 * smoothstep(0.0, 0.5, wane) + 0.95 * dusk + 0.30 * warm * heart(time));
    // Where the light ends: a short mark across the spine at each end of it.
    float cap = smoothstep(0.0, 0.06, wane) * (1.0 - smoothstep(0.92, 1.0, wane))
              * exp(-sq((abs(sl) - 1.0) * reach * span / max(0.0075, pxl))) * exp(-abs(p.y) / 0.030);
    // Words landing: the mark itself, a fine upright across the spine.
    float nick = mark * exp(-sq((abs(s) - markAt) * span / max(0.0065, 0.8 * pxl))) * exp(-abs(p.y) / 0.042);
    // An action landing: a burst at the heart.
    float burst = flash * exp(-(sq(p.x - lobeA.x) / 0.050 + sq(p.y) / 0.0060));

    // The glint: the bead's four-point star, laid along the spine, and only
    // when there is energy to spare.
    vec2 g = vec2(p.x - lobeA.x, p.y);
    float star = exp(-abs(g.y) * 78.0) * exp(-abs(g.x) * 3.4) + exp(-abs(g.x) * 78.0) * exp(-abs(g.y) * 14.0);
    float glint = star * (0.75 * smoothstep(0.45, 0.90, level) * (1.0 - 0.35 * dict) + 1.4 * flash + 0.35 * tick * dict + 0.9 * zip)
                * (1.0 - 0.65 * think) * day * (1.0 + 1.5 * dusk) * (0.80 + 0.20 * sin(time * 5.3))
                * smoothstep(1.0, 0.75, abs(s));

    // fogg speaking: echoes of the line peel off it, above and below, and
    // travel outward; stronger the louder it is, nearly gone between sentences.
    float echo = 0.0;
    if (voice > 0.001) {
        float capH = ECHO * pow(max(1.0 - s * s, 0.0), 0.75) + 0.0001;
        float eta = abs(p.y) / capH;
        float q = fract(eta * 3.0 - time * 0.62);
        float dy = min(q, 1.0 - q) / 3.0 * capH;
        float ew = max(0.0058, 0.70 * pxl);
        echo = ew * ew / (dy * dy + ew * ew) * sq(max(1.0 - eta, 0.0)) * smoothstep(0.02, 0.20, eta)
             * voice * (0.12 + 0.88 * level) * (0.75 + 0.25 * sin(6.0 * p.x - time * 3.1 + 9.0 * eta)) * sqrt(tips) * 2.7;
    }

    // The ground: a soft band of the desktop's own dark, or of paper, so the
    // line reads over whatever window is behind it.
    float band = exp(-sq(p.y) / (2.0 * sq(0.085 + 0.75 * A * open + 0.05 * tk + 0.30 * voice * ECHO)))
               * smoothstep(1.06, 0.70, abs(s)) * (1.0 - zip);

    vec3 rgb = vec3(0.0);
    float a = 0.0;
    if (lightMode < 0.999) {
        vec3 l = lightSum;
        l += white * pool * 0.95;
        l += along * spineLit + mix(along, vec3(1.0), 0.25) * echo;
        l += mix(white, c4.rgb, 0.25) * (1.5 * beads + burst * 1.4);
        l += mix(c4.rgb, vec3(1.0), 0.18) * coal * less;
        l += mix(along, vec3(1.0), 0.5) * (0.8 * cap + 1.3 * nick);
        l += vec3(1.0, 0.98, 0.94) * glint;
        l = 1.0 - exp(-l * 1.25);
        float la = clamp(max(l.r, max(l.g, l.b)), 0.0, 1.0);
        float ground = 0.34 * band * (1.0 - la);
        rgb = l + bodyCol.rgb * ground;
        a = la + ground;
    }
    if (lightMode > 0.001) {
        // Ink on paper. What the strokes let through is what the paper shows;
        // the echoes, the spine and the marks are finer strokes of the same ink.
        vec3 t = passed;
        vec3 pen = mix(along, along * 0.72, 0.5);
        t *= 1.0 - (1.0 - pen) * clamp(0.80 * spineLit + 0.72 * echo + 0.9 * cap + 1.0 * nick, 0.0, 1.0);
        t *= 1.0 - (1.0 - mix(c4.rgb, vec3(0.55, 0.25, 0.10), 0.25)) * clamp(coal * less * 0.9, 0.0, 1.0);
        t *= 1.0 - (1.0 - pen) * clamp(0.75 * glint, 0.0, 0.9);
        // Where strokes cross and at the heart the pigment parts: clear paper.
        float clear = clamp(0.55 * pool + 0.9 * beads + 1.2 * burst
                          + exp(-(sq(g.x) / 0.016 + sq(g.y) / 0.0012)) * (0.20 + 0.60 * drive) * day * (1.0 - 0.6 * tk), 0.0, 1.0);
        t = mix(t, vec3(1.0), 0.85 * clear * lit);
        float ia = 1.0 - min(t.r, min(t.g, t.b));
        vec3 ink = t - (1.0 - ia);                   // premultiplied: over white it is exactly t
        float veil = 0.50 * band;
        float wash = 0.085 * band * lit;             // and a breath of the ribbon's colour in the veil
        vec3 paper = mix(bodyCol.rgb, along, wash);
        float hi = 0.55 * clear * lit;
        vec3 lr = ink + (1.0 - ia) * paper * veil;
        float lalpha = ia + (1.0 - ia) * veil;
        lr = mix(lr, vec3(1.0), hi * (1.0 - ia));
        lalpha = mix(lalpha, 1.0, hi * (1.0 - ia));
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
