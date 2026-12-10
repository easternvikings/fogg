#version 440

// The fogg spark: four ribbons of light turning inside a glass bead, with a
// four-point glint through its centre. Louder speech makes the ribbons swell
// and the glint flare; while the model thinks they gather into a ring that
// chases its own tail. When fogg itself speaks, rings of light leave the bead
// and travel outward with its voice: the bead takes sound in, or gives it out,
// and which of the two tells whose turn it is.
//
// While fogg waits for a reply, night falls across the bead: a shadow comes
// down over it the way the moon wanes, and the light inside gathers into the
// crescent that is left. How much of the bead is still lit is how much of the
// wait remains; when the last sliver slips under the rim, fogg has stopped
// listening. A voice lifts the shadow at once.
//
// Latched hands-free listening (`poise`) opens the four ribbons into a calm,
// breathing four-petal bloom; a pause about to auto-send (`gather`, `spin`)
// winds those petals inward into a tightening pinwheel before gliding onto the
// thinking ring.
//
// The bead molds. It is one body of glass and light and nothing is ever added
// to it: what it is doing shows in its outline, in how tight its surface is
// held, and in how the light inside it moves. The body is the smooth union of
// up to three lobes, one for each task fogg is running. A new task is the body
// dividing; a finished one melts back in. Lobe A is the task in focus, in the
// middle; B and C are the others, smaller, to its left and right. Each takes
// the shape and the inner motion of its own work:
//
//   code   taut. The outline squares off, the ribbons pull straight into a
//          lattice that steps on a beat, the light is terminal green.
//   scan   searching. The outline undulates, two currents sweep round inside.
//   ask    waiting on the user. Warm, a heartbeat, leaning.
//   lens   plain dictation. The same round bead with the colour taken out into
//          cool white ice; whatever the lobe was doing keeps moving underneath
//          it, deeper in the same glass, in its own colour.
//
// With one lobe and none of these it is the round bead it has always been.
//
// Its colours are the desktop's. The four ribbons, the glass (`bodyCol`), code's
// green (`rainCol`), an error's red (`alarmCol`) and dictation's ice (`iceCol`)
// are all handed in. On a dark desktop the bead is dark glass and the ribbons
// are light in it. On a light one (`lightMode`) the same bead is a pearl: milk
// glass, with the ribbons as pigment that takes light away, a clear bright
// heart where they meet, a fine rim in their colour, and a veil of it around
// the bead where the glow would be. Nothing else about it changes.
//
// Compile after editing:
//   /usr/lib/qt6/bin/qsb --qt6 -o spark.frag.qsb spark.frag

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float time;    // phase in seconds; runs faster while the voice is loud
    float level;   // 0..1 voice level, smoothed
    float think;   // lobe A: 0 listening .. 1 thinking
    float flash;   // lobe A: 1 -> 0 burst when an action lands
    float alarm;   // lobe A: 0..1 turns the light red
    float voice;   // 0..1 fogg itself is speaking
    float wane;    // 0 awake .. 1 asleep: how far night has fallen across the body
    float dusk;    // 0..1 the last moments of the wait: the light that is left gathers
    float ask;     // lobe A: 0..1 waiting for a spoken yes: the light warms and breathes
    float poise;   // lobe A: 0..1 latched hands-free: ribbons part into a calm breathing bloom
    float gather;  // lobe A: 0..1 pause about to auto-send: light winds inward into a pinwheel
    float spin;    // radians the ordered petals/pinwheel have turned so far
    float lightMode; // 0 dark glass lit from within .. 1 a pearl with pigment in it
    vec4 frame;    // xy: the item's size, in bead diameters
    vec4 bond;     // x: how far A and B reach for each other (smooth-union radius),
                   // y: light in the meniscus between them; z, w: the same for A and C
    // One lobe:
    //   lobe  xy centre, z radius (0: no lobe), w fullness: follow-ups taken in
    //   vibe  x code, y scan, z ask, w lens
    //   flow  x current phase, y wind: +1/-1 its direction, z bloom, w gulp 0..1
    //   pose  xy the lobe leans this way, this far; z A: work alive under the
    //         lens, B and C: thinking; w 0..1 failed: its light turns red
    vec4 lobeA;
    vec4 vibeA;
    vec4 flowA;
    vec4 poseA;
    vec4 lobeB;
    vec4 vibeB;
    vec4 flowB;
    vec4 poseB;
    vec4 lobeC;
    vec4 vibeC;
    vec4 flowC;
    vec4 poseC;
    vec4 c1;
    vec4 c2;
    vec4 c3;
    vec4 c4;
    vec4 bodyCol;  // the glass itself: near black, or milk white on a light desktop
    vec4 rainCol;  // code's colour, and the command rain's
    vec4 alarmCol; // an error's
    vec4 iceCol;   // dictation's one colour: a cool white, or on a pearl a cool ink
};

const float PI = 3.14159265;
const float SOFT = 0.07;    // half-width of the shadow's edge, in latitude
const float NIGHT = 0.88;   // how solid the glass stays where no light is left
const vec3 GREEN = vec3(0.267, 1.0, 0.533);  // #44ff88, the rain's own green
const vec3 CYAN = vec3(47.0, 213.0, 255.0) / 255.0;   // #2fd5ff, the first ribbon's own cyan
const vec3 LUMA = vec3(0.30, 0.59, 0.11);
const float INK = 1.50;     // how much light a ribbon of pigment takes from a pearl
const float TWIST = 3.0;    // radians of winding per bead radius at full gather
const float DRAW = 0.28;    // how far the gathered light is drawn in

// The same for every lobe, worked out once.
vec2 beat;      // code keeps time: see tick()
float solo;     // 1 while the body is a single bead, 0 once it has divided
float edge;     // where the shadow's edge stands, in latitude
float deep;     // the slow breath of a latched bloom
vec3 ICE;       // dictation's one colour
vec3 RAIN;      // the command rain's
// The four ribbons, the rain and the ice as they work inside the glass: see inGlass().
vec3 hue1, hue2, hue3, hue4, hueRain, hueIce;

float sq(float x) { return x * x; }

// Guard atan(0, 0), which is undefined in GLSL and yields NaN on Mesa llvmpipe / Vulkan.
float safeAtan(float y, float x) {
    return (abs(x) + abs(y) > 1e-6) ? atan(y, x) : 0.0;
}

vec2 rot(vec2 v, float a) {
    float c = cos(a), s = sin(a);
    return vec2(c * v.x - s * v.y, s * v.x + c * v.y);
}

// A soft ellipse: long axis `sa` pointing along angle `ang`, pushed `off`
// away from the centre along that axis.
float lobe(vec2 p, float ang, float off, float sa, float sb) {
    vec2 q = rot(p, -ang);
    q.x -= off;
    return exp(-(q.x * q.x) / (2.0 * sa * sa) - (q.y * q.y) / (2.0 * sb * sb));
}

// The same ribbon pulled taut: a straight filament along x at height `o`.
float fil(vec2 q, float o, float sa, float sb) {
    return exp(-sq(q.y - o) / (2.0 * sb * sb) - sq(q.x) / (2.0 * sa * sa));
}

float run(float x) {
    float s = 0.5 + 0.5 * sin(x);
    s *= s;
    return s * s;
}

// The four colours blended around a circle.
vec3 wheel(float a) {
    float w1 = sq(0.5 + 0.5 * cos(a));
    float w2 = sq(0.5 + 0.5 * cos(a - PI * 0.5));
    float w3 = sq(0.5 + 0.5 * cos(a - PI));
    float w4 = sq(0.5 + 0.5 * cos(a - PI * 1.5));
    return (c1.rgb * w1 + c2.rgb * w2 + c3.rgb * w3 + c4.rgb * w4) / max(w1 + w2 + w3 + w4, 1e-5);
}

float hash(vec2 p) {
    return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453);
}

// A heartbeat: two beats and a rest.
float heart(float t) {
    float x = fract(t * 0.70);
    return exp(-sq((x - 0.10) / 0.06)) + 0.6 * exp(-sq((x - 0.30) / 0.07));
}

// Code keeps time. x: a phase that advances one sure step per beat;
// y: 1 on the beat, gone before the next.
vec2 tick(float t) {
    float bt = t * 1.25;
    float k = floor(bt), f = bt - k;
    return vec2(k + smoothstep(0.0, 0.24, f), exp(-f * 5.0));
}

float grey(vec3 c) {
    return mix(dot(c, LUMA), max(c.r, max(c.g, c.b)), 0.5);
}

// What a colour does inside the glass. In a dark bead it is light, and adds.
// In a pearl it is pigment: it takes its complement away.
vec3 inGlass(vec3 c) {
    return mix(c, (1.0 - c) * INK, lightMode);
}

// The bead's whites have always had a little of the rain's green in them, or
// of the first ribbon's cyan. With other colours they have as much of those.
vec3 rainWhite(vec3 w) {
    return clamp(w + (RAIN - GREEN) * 0.25, 0.0, 1.0);
}

vec3 tideWhite(vec3 w) {
    return clamp(w + (c1.rgb - CYAN) * 0.18, 0.0, 1.0);
}

// Dictation's colour over whatever was there: its light kept, its colour gone.
// A pearl's rim and veil simply take the ice's ink.
vec3 frost(vec3 c) {
    return mix(ICE * grey(c), ICE, lightMode);
}

// One lobe's outline. Negative inside, zero on the surface. `u` is the lobe's
// own unit disc, whatever shape it has taken; `rr` its radius toward here.
// `tk` is how far it is thinking, `fl` the burst of an action landing, `hold`
// the latched bloom: x held open, y gathering, z how ordered its petals are.
float mold(vec2 p, vec4 L, vec4 V, vec4 F, vec4 P, float tk, float fl, vec3 hold, out vec2 u, out float rr) {
    u = vec2(0.0);
    rr = 0.001;
    if (L.z < 0.002)
        return 1000.0;

    float code = V.x, scan = V.y, askv = V.z;
    float lens = clamp(V.w, 0.0, 1.0);
    float sleek = 1.0 - lens;
    float task = clamp(code + scan, 0.0, 1.0);
    float breathe = 0.5 + 0.5 * sin(time * 1.3);
    // A bead by itself draws in while it thinks. Lobes of one body hold their
    // size, so that they never let go of each other.
    float r = L.z * (1.0 + 0.09 * level - 0.13 * tk * (1.0 - task) * solo + 0.02 * breathe + 0.20 * fl
                     + hold.x * (0.02 + 0.085 * deep) - 0.085 * hold.y
                     + 0.20 * F.z + 0.030 * askv * heart(time) - 0.018 * code * sleek * beat.y);
    vec2 q = p - L.xy;

    // Steered: wrung across one diagonal as the current stops, across the
    // other as it overshoots. 1 - wind^2 is zero whenever the current runs true.
    float tq = clamp(1.0 - F.y * F.y, -1.0, 1.0);
    if (abs(tq) > 0.0005) {
        vec2 qd = rot(q, -PI * 0.25);
        qd *= vec2(1.0 - 0.15 * tq, 1.0 + 0.15 * tq);
        q = rot(qd, PI * 0.25);
    }

    float th = safeAtan(q.y, q.x);

    // The surface ripples a little when the voice is loud.
    float m = level * (L.z / 0.5) * (0.020 * sin(th * 3.0 + time * 2.1) + 0.012 * sin(th * 5.0 - time * 3.3));
    // Searching: the outline swims round with the current.
    m += scan * sleek * (0.040 * sin(th * 2.0 - F.x) + 0.024 * sin(th * 3.0 + F.x * 1.6 + 1.3));
    m += askv * 0.018 * sin(th * 2.0 + time * 0.9);
    // Leaning: toward the words it is taking in, the cursor, or the lobe it came from.
    float rl = length(P.xy);
    if (rl > 0.0001) {
        float b = 0.5 + 0.5 * dot(q, P.xy) / (max(length(q), 0.0001) * rl);
        m += rl * b * b * b;
    }

    // Code squares the outline off; plain dictation stays round.
    float n = clamp(2.0 + 0.80 * code * sleek, 1.2, 3.5);
    float ln;
    if (abs(n - 2.0) < 0.0005) {
        ln = length(q);
    } else {
        vec2 a = abs(q) + 0.0001;
        ln = pow(max(pow(a.x, n) + pow(a.y, n), 1e-8), 1.0 / n);
    }
    rr = max(r * (1.0 - 0.030 * code * sleek) * (1.0 + m), 0.001);
    u = q / rr;
    return ln - rr;
}

// Nightfall on one lobe. `eta` is latitude on the lobe as seen from the
// front, -1 at the top of the rim and 1 at the bottom; the shadow's edge is a
// line of latitude, so it bows like the edge of a waning moon and comes down
// the middle at an even pace. Below the edge is still lit. Returns how lit it
// is here; `q` is where the light inside is drawn from, pressed down into the
// crescent that is left; `limb` the hairline where the light ends.
float nightOf(vec2 u, out vec2 q, out float limb) {
    q = u;
    limb = 0.0;
    if (wane < 0.0005)
        return 1.0;
    float day = 1.0 - wane;
    float chord = sqrt(max(1.0 - u.x * u.x, 0.0004));
    float eta = clamp(u.y / chord, -1.5, 1.5);
    // The edge is soft in the middle of the wait and sharp at both ends of it,
    // so the bead is wholly lit at the start and wholly dark only at the end.
    float soft = max(SOFT * min(1.0, 4.0 * min(wane, day)), 0.004);
    float lap = edge + 0.07 * wane * day * sin(u.x * 4.0 + time * 1.6);
    q = vec2(u.x, (eta - 0.95 * wane) / max(mix(1.0, day, 0.9), 0.14) * chord);
    float lm = (eta - lap - 0.5 * soft) / 0.045;
    limb = exp(-lm * lm) * smoothstep(0.0, 0.06, wane);
    return smoothstep(-soft, soft, eta - lap);
}

// The light inside one lobe. `q` comes from nightOf(); `und` is how much of a
// plain thinking task is alive under the lens; `warm` how far it waits on a yes.
// In a pearl what comes back is how much light the pigment takes, and `shine`
// is the white of it: the heart, a burst, a node, where the glass stays clear.
vec3 glowOf(vec2 u, vec2 q, vec4 L, vec4 V, vec4 F, float tk, float und, float fl, float warm, vec3 hold, out float shine) {
    float code = V.x, scan = V.y, askv = V.z, lens = clamp(V.w, 0.0, 1.0), rich = L.w;
    float lv = level;
    float wind = F.y;
    float tq = clamp(1.0 - wind * wind, -1.0, 1.0);
    float ru = length(u);

    // Steered, the inside winds up, tightest at the centre. Otherwise gently
    // stirred; code holds almost still.
    if (abs(tq) > 0.0005)
        q = rot(q, 1.9 * tq * (1.0 - smoothstep(0.0, 1.1, ru)));
    q += 0.11 * (0.6 + lv) * (1.0 - 0.8 * code * (1.0 - lens))
       * vec2(sin(q.y * 2.6 + time * 0.9), cos(q.x * 2.3 - time * 0.7));

    float task = clamp(code + scan, 0.0, 1.0);
    float busy = clamp(task + und, 0.0, 1.0);
    float ta = time * 2.6;

    // Listening, thinking, asking, dictating: four ribbons crossing the
    // centre, each at its own pace.
    vec3 light = vec3(0.0);
    float white = 0.0, whiteWork = 0.0;
    float rib = max(1.0 - task, lens);
    if (rib > 0.003) {
        float off = 0.10 + 0.24 * lv;
        float sa = 0.50 + 0.22 * lv;
        float sb = 0.16 + 0.17 * lv;
        float l1 = lobe(q, time * 0.61, off, sa, sb);
        float l2 = lobe(q, -time * 0.47 + 1.9, off, sa, sb);
        float l3 = lobe(q, time * 0.83 + 4.1, off, sa, sb);
        float l4 = lobe(q, -time * 0.29 + 2.7, off, sa, sb);
        if (hold.z > 0.0005) {
            // Latched / gathering: the four colours part into quarter-turn petals that
            // breathe calmly when held open, then wind inward into a pinwheel on pause.
            vec2 w = rot(q, TWIST * hold.y * length(q) - spin) * (1.0 + DRAW * hold.y);
            float sway = 0.16 * (1.0 - hold.y);
            float oo = 0.33 + 0.10 * lv + 0.05 * deep * hold.x + 0.03 * hold.y;
            float oa = 0.27 + 0.10 * lv + 0.08 * hold.y;
            float ob = 0.18 + 0.09 * lv - 0.05 * hold.y;
            l1 = mix(l1, lobe(w, sway * sin(time * 0.7), oo, oa, ob), hold.z);
            l2 = mix(l2, lobe(w, PI * 0.5 + sway * sin(time * 0.7 + 2.1), oo, oa, ob), hold.z);
            l3 = mix(l3, lobe(w, PI + sway * sin(time * 0.7 + 4.2), oo, oa, ob), hold.z);
            l4 = mix(l4, lobe(w, PI * 1.5 + sway * sin(time * 0.7 + 6.3), oo, oa, ob), hold.z);
        }
        if (tk > 0.0005) {
            // Thinking: the same four, drawn out along a ring and chasing each other.
            l1 = mix(l1, lobe(q, ta, 0.56, 0.15, 0.34), tk);
            l2 = mix(l2, lobe(q, ta + PI * 0.5, 0.56, 0.15, 0.34), tk);
            l3 = mix(l3, lobe(q, ta + PI, 0.56, 0.15, 0.34), tk);
            l4 = mix(l4, lobe(q, ta + PI * 1.5, 0.56, 0.15, 0.34), tk);
        }
        vec3 r3 = hue1 * l1 + hue2 * l2 + hue3 * l3 + hue4 * l4;
        if (rich > 0.003) {
            // Fuller: the same four again, smaller, turning the other way.
            vec2 qi = q * 1.9;
            r3 += 0.6 * rich * (hue3 * lobe(qi, -time * 0.71 + 0.6, off, sa, sb)
                              + hue4 * lobe(qi, time * 0.53 + 2.4, off, sa, sb)
                              + hue1 * lobe(qi, -time * 0.37 + 3.9, off, sa, sb)
                              + hue2 * lobe(qi, time * 0.91 + 5.2, off, sa, sb));
        }
        // White heat where the ribbons meet; eases to a pearl when held open,
        // sharpens when gathering.
        float core = exp(-dot(q, q) / max(0.11 * (1.0 + 2.4 * lv) * (1.0 - 0.55 * hold.y), 0.001));
        float heat = core * (0.50 + 0.95 * lv - 0.26 * hold.x + 1.1 * hold.y) * (1.0 - 0.7 * tk);
        r3 += inGlass(vec3(1.0)) * heat;
        // Dictation takes the colour out of them and leaves the light.
        r3 = mix(r3, hueIce * grey(r3), lens);
        // With work under the ice, the ribbons thin out to let it show.
        light += r3 * rib * (1.0 - 0.68 * busy * lens);
        white += heat * rib * (1.0 - 0.68 * busy * lens);
    }

    vec3 work = vec3(0.0);
    if (code > 0.003) {
        // The ribbons pulled straight: two across, two down, changing places
        // on the beat. Light runs along each a step at a time.
        float st = beat.x;
        float alt = cos(st * PI);
        float g1 = 0.25 + 0.085 * alt;
        float g2 = 0.25 - 0.085 * alt;
        float sbf = 0.042 + 0.030 * lv;
        float saf = 0.62;
        float h1 = fil(q, -g1, saf, sbf) * (0.45 + 0.95 * run(q.x * 4.2 - st * 2.2));
        float h2 = fil(q, g1, saf, sbf) * (0.45 + 0.95 * run(q.x * 4.2 + st * 2.2 + 1.7));
        float v1 = fil(q.yx, -g2, saf, sbf) * (0.45 + 0.95 * run(q.y * 4.2 + st * 2.2 + 0.6));
        float v2 = fil(q.yx, g2, saf, sbf) * (0.45 + 0.95 * run(q.y * 4.2 - st * 2.2 + 2.9));
        vec3 cl = (hueRain * (h1 + h2) + mix(hueRain, hue1, 0.40) * (v1 + v2)) * 1.35;
        // The glass between them holds a little of the green.
        cl += hueRain * 0.20 * exp(-dot(q, q) / 0.55);
        // Where they cross, the lattice has nodes.
        cl += inGlass(rainWhite(vec3(0.80, 1.0, 0.88))) * (h1 + h2) * (v1 + v2) * 1.5;
        float cw = (h1 + h2) * (v1 + v2) * 1.5;
        if (rich > 0.003) {
            // A follow-up taken in: a second, finer lattice set inside the first.
            vec2 qi = rot(q, PI * 0.25);
            float gi = 0.105 + 0.03 * alt;
            float i1 = fil(qi, -gi, 0.32, 0.024) + fil(qi, gi, 0.32, 0.024);
            float i2 = fil(qi.yx, -gi, 0.32, 0.024) + fil(qi.yx, gi, 0.32, 0.024);
            cl += rich * 0.95 * (mix(hueRain, hue4, 0.40) * i1 + mix(hueRain, hue2, 0.50) * i2);
            cl += rich * inGlass(rainWhite(vec3(0.90, 1.0, 0.92))) * i1 * i2 * 1.2;
            cw += rich * i1 * i2 * 1.2;
        }
        float corec = exp(-dot(q, q) / 0.040);
        cl += inGlass(rainWhite(vec3(0.82, 1.0, 0.90))) * corec * (0.34 + 0.30 * rich + 0.9 * lv + 0.25 * beat.y);
        cw += corec * (0.34 + 0.30 * rich + 0.9 * lv + 0.25 * beat.y);
        work += code * cl * (1.0 + 0.18 * rich);
        whiteWork += code * cw * (1.0 + 0.18 * rich);
    }
    if (scan > 0.003) {
        // Two currents sweeping round from the centre, bent by the glass.
        float ph = F.x;
        vec2 qs = q + 0.07 * vec2(sin(q.y * 5.0 + ph * 1.3), cos(q.x * 5.0 - ph * 1.1));
        float rs = length(qs);
        float a1 = safeAtan(qs.y, qs.x) - ph + wind * rs * 2.4;
        float f1 = 0.5 + 0.5 * cos(a1);
        float f2 = 1.0 - f1;
        float arm1 = sq(sq(f1)) * sq(f1);
        float arm2 = sq(sq(f2)) * sq(f2);
        float k1 = 0.5 + 0.5 * cos(a1 + 0.6 * wind);
        float wake1 = k1 * k1;
        float wake2 = sq(1.0 - k1);
        float env = smoothstep(0.03, 0.30, rs) * (1.0 - 0.30 * rs);
        vec3 sl = hue1 * (arm1 * 1.35 + wake1 * 0.34) * env
                + hue2 * (arm2 * 1.25 + wake2 * 0.40) * env;
        sl += inGlass(tideWhite(vec3(0.85, 0.97, 1.0))) * arm1 * arm1 * env * 0.8;
        // Soundings running out from the centre, closer together the fuller it is.
        sl += mix(hue1, hue2, 0.5) * (0.15 + 0.10 * rich)
            * (0.5 + 0.5 * sin(rs * (13.0 + 5.0 * rich) - time * 2.6)) * smoothstep(1.05, 0.30, rs);
        sl += inGlass(tideWhite(vec3(0.86, 0.95, 1.0))) * exp(-dot(qs, qs) / 0.060) * (0.40 + 0.8 * lv);
        work += scan * sl;
        whiteWork += scan * (arm1 * arm1 * env * 0.8 + exp(-dot(qs, qs) / 0.060) * (0.40 + 0.8 * lv));
    }
    if (und > 0.003) {
        // A task with no colour of its own keeps thinking under the ice: its
        // ring, still chasing.
        vec3 rg = hue1 * lobe(q, ta, 0.56, 0.15, 0.34)
                + hue2 * lobe(q, ta + PI * 0.5, 0.56, 0.15, 0.34)
                + hue3 * lobe(q, ta + PI, 0.56, 0.15, 0.34)
                + hue4 * lobe(q, ta + PI * 1.5, 0.56, 0.15, 0.34);
        work += und * (1.0 - task) * rg;
    }

    // Things that happen to the lobe: the burst of an action landing, a bloom
    // when its task is done, a warm flare as it is steered, a ring of light
    // sinking in with what it swallowed.
    vec3 ev = inGlass(vec3(1.0)) * (fl + F.z) * exp(-dot(q, q) * 1.1) * 1.6;
    white += (fl + F.z) * exp(-dot(q, q) * 1.1) * 1.6;
    ev += inGlass(mix(c4.rgb, vec3(1.0), 0.12)) * max(tq, 0.0) * exp(-dot(q, q) * 2.2) * 1.05;
    float gp = clamp(F.w, 0.0, 1.0);
    if (gp > 0.001 && gp < 0.999) {
        vec3 gt = mix(mix(vec3(0.90, 1.0, 0.95), RAIN, 0.75 * code), c1.rgb, 0.65 * scan);
        ev += inGlass(gt) * sin(PI * gp) * exp(-sq(ru - (1.0 - gp)) / 0.045) * 0.40;
        white += (1.0 - clamp(0.75 * code + 0.65 * scan, 0.0, 1.0)) * sin(PI * gp) * exp(-sq(ru - (1.0 - gp)) / 0.045) * 0.40;
    }

    // The same light in less room burns brighter: the last sliver is the
    // brightest the bead gets while it waits.
    float less = 1.0 + 0.7 * wane * wane + 0.5 * dusk;
    vec3 col = 1.0 - exp(-(light + ev) * less * 1.35);
    if (busy > 0.003) {
        // Under the ice the work keeps moving: dimmer, deeper, breathing.
        float sunk = mix(1.0, (0.86 + 0.14 * sin(time * 1.3)) * smoothstep(1.10, 0.45, ru)
                              * mix(0.70, 1.0, smoothstep(-0.5, 0.5, u.y)), lens);
        vec3 b = (1.0 - exp(-work * less * 1.35)) * sunk;
        col += b * (1.0 - 0.30 * clamp(dot(col, LUMA), 0.0, 1.0));
        white += whiteWork * sunk;
    }
    shine = 1.0 - exp(-white * less * 1.9);
    // Waiting for a yes, the light takes the warm end of the palette.
    return mix(col, hue4 * dot(col, LUMA) * 1.3, 0.55 * warm + 0.07 * askv);
}

// The colour a lobe wears at its rim and in its glow. `wa` is where on the
// wheel of four it starts from; `least` the least warmth it may have.
vec3 tintOf(float wa, float th, vec4 V, vec4 F, float warm, float least) {
    vec3 w = wheel(wa);
    vec3 t = mix(w, mix(RAIN, w, 0.16), V.x);
    t = mix(t, mix(c1.rgb, c2.rgb, 0.5 + 0.5 * sin(th - F.x + 0.8)), V.y);
    return mix(t, c4.rgb, max(0.6 * warm + 0.10 * V.z, least));
}

// How strongly it glows.
float auraOf(float th, vec4 L, vec4 V, vec4 F, float tk, float fl, float warm, vec3 hold) {
    float lens = clamp(V.w, 0.0, 1.0);
    float task = clamp(V.x + V.y, 0.0, 1.0);
    float pulse = 0.5 + 0.5 * sin(time * 3.0);
    float waiting = 0.5 + 0.5 * sin(time * 2.4);
    return 0.26 + 0.80 * level * clamp(L.z / 0.5, 0.0, 1.0) + 0.22 * tk * (1.0 - task) * pulse
         + 0.9 * (fl + F.z) + 0.12 * dusk + 0.24 * warm * waiting
         + hold.x * (0.09 + 0.13 * deep) + 0.10 * hold.y
         + 0.22 * V.z * heart(time)
         + 0.18 * V.x * (1.0 - lens) * beat.y
         + V.y * (0.04 + 0.24 * sq(0.5 + 0.5 * cos(th - F.x)))
         + 0.30 * max(1.0 - F.y * F.y, 0.0);
}

// Everything one lobe gives to the pixel, by its share `w` of it.
void look(vec2 p, vec2 u, float dn, float w, vec4 L, vec4 V, vec4 F,
          float tk, float und, float fl, float warm, vec3 hold,
          inout vec3 light, inout vec3 rimCol, inout vec3 sheen, inout vec3 haloCol,
          inout float aura, inout float gloss, inout float lit, inout float limb, inout float lee,
          inout float shine) {
    if (w < 0.001)
        return;
    vec2 c = p - L.xy;
    float th = safeAtan(c.y, c.x);
    vec2 q;
    float lm;
    float lt = nightOf(u, q, lm);
    if (dn < 0.02) {
        float sh;
        light += w * lt * glowOf(u, q, L, V, F, tk, und, fl, warm, hold, sh);
        shine += w * lt * sh;
        gloss += w * exp(-(sq(u.x + 0.34) / 0.040 + sq(u.y + 0.44) / 0.018));
        limb += w * lm;
    }
    lit += w * lt;
    rimCol += w * tintOf(th + time * 0.4, th, V, F, warm, 0.0);
    sheen += w * tintOf(th * 0.5 - time * 0.25, th, V, F, warm, 0.0);
    haloCol += w * tintOf(th - time * 0.5, th, V, F, warm, 0.35 * dusk);
    aura += w * auraOf(th, L, V, F, tk, fl, warm, hold);
    // Only the lit side of a lobe glows.
    lee += w * (wane < 0.0005 ? 1.0 : smoothstep(-0.45, 0.45, c.y / max(length(c), 0.0001) - 1.45 * edge));
}

// The glint: a four-point star through the lobe's centre, with a fainter one
// on the diagonals. It sinks with the light and goes out with it.
float glintOf(vec2 p, vec4 L, vec4 V, vec4 F, float tk, float fl, vec3 hold, float rr) {
    if (L.z < 0.002)
        return 0.0;
    float sc = L.z / 0.5;
    float lens = clamp(V.w, 0.0, 1.0);
    float task = clamp(V.x + V.y, 0.0, 1.0);
    vec2 g0 = (p - L.xy) / sc;
    vec2 g = rot(g0 - vec2(0.0, 0.95 * wane * rr / sc), 0.12 * sin(time * 0.35) * (1.0 - V.x * (1.0 - lens)));
    vec2 gd = rot(g, PI * 0.25);
    float beam = exp(-abs(g.y) * 64.0) * exp(-abs(g.x) * 3.0)
               + exp(-abs(g.x) * 64.0) * exp(-abs(g.y) * 3.0);
    float beam2 = exp(-abs(gd.y) * 95.0) * exp(-abs(gd.x) * 6.5)
                + exp(-abs(gd.x) * 95.0) * exp(-abs(gd.y) * 6.5);
    float twinkle = 0.78 + 0.22 * sin(time * 5.3);
    float amp = (0.12 + 1.00 * level + 1.5 * (fl + F.z) + 0.08 * hold.x + 0.42 * hold.y
                 + 0.8 * max(1.0 - F.y * F.y, 0.0))
              * (1.0 - 0.65 * tk * (1.0 - task)) * (1.0 - 0.50 * task * (1.0 - lens))
              + 0.10 * V.x * (1.0 - lens) * beat.y;
    float glint = (beam + 0.45 * beam2) * mix(twinkle, 1.0, hold.y) * amp;
    glint *= (1.0 - wane) * (1.0 + 1.5 * dusk);
    return glint * smoothstep(1.0, 0.75, length(g0)) * sc * smoothstep(0.0, 0.10, L.z);
}

// Where a lobe's glow ends: gone before the edge of the item.
float reachOf(vec2 p, vec4 L) {
    if (L.z < 0.002)
        return 0.0;
    return smoothstep(1.0, 0.70, length(p - L.xy) * 0.5 / L.z) * smoothstep(0.0, 0.06, L.z);
}

void main() {
    // One unit is the bead's diameter. The bead takes the middle of the item,
    // its companions either side of it, the rest is glow.
    vec2 p = (qt_TexCoord0 - 0.5) * frame.xy;

    beat = tick(time);
    deep = 0.5 + 0.5 * sin(time * 2.0);
    ICE = iceCol.rgb;
    RAIN = rainCol.rgb;
    hue1 = inGlass(c1.rgb);
    hue2 = inGlass(c2.rgb);
    hue3 = inGlass(c3.rgb);
    hue4 = inGlass(c4.rgb);
    hueRain = inGlass(RAIN);
    hueIce = inGlass(ICE);
    float big = max(lobeA.z, max(lobeB.z, lobeC.z));
    float small = min(lobeA.z, min(lobeB.z, lobeC.z));
    solo = 1.0 - smoothstep(0.0, 0.25, lobeA.z + lobeB.z + lobeC.z - big - small);
    {
        float soft = max(SOFT * min(1.0, 4.0 * min(wane, 1.0 - wane)), 0.004);
        edge = (2.0 + 2.0 * soft) * wane - 1.0 - soft;
    }
    float warmA = max(ask, vibeA.z);
    // The latched bloom is the turn's, so it is lobe A's alone.
    vec3 holdA = vec3(poise * (1.0 - gather), gather, max(poise, smoothstep(0.0, 0.3, gather)));
    vec3 none = vec3(0.0);

    // The body: three lobes, one surface. The `h`s blend the outlines, the
    // `w`s the light, a little wider, so nothing inside ever shows a join.
    vec2 uA, uB, uC;
    float rA, rB, rC;
    float dA = mold(p, lobeA, vibeA, flowA, poseA, think, flash, holdA, uA, rA);
    float dB = mold(p, lobeB, vibeB, flowB, poseB, poseB.z, 0.0, none, uB, rB);
    float dC = mold(p, lobeC, vibeC, flowC, poseC, poseC.z, 0.0, none, uC, rC);

    float kB = bond.x * smoothstep(0.0, 0.10, min(lobeA.z, lobeB.z)) + 0.0001;
    float hB = clamp(0.5 + 0.5 * (dB - dA) / kB, 0.0, 1.0);
    float dAB = mix(dB, dA, hB) - kB * hB * (1.0 - hB);
    float klB = 0.10 + 0.6 * kB;
    float wAB = smoothstep(-klB, klB, dB - dA);

    float kC = bond.z * smoothstep(0.0, 0.10, min(max(lobeA.z, lobeB.z), lobeC.z)) + 0.0001;
    float hC = clamp(0.5 + 0.5 * (dC - dAB) / kC, 0.0, 1.0);
    float d = mix(dC, dAB, hC) - kC * hC * (1.0 - hC);
    float klC = 0.10 + 0.6 * kC;
    float wP = smoothstep(-klC, klC, dC - dAB);

    float wA = wP * wAB;
    float wB = wP * (1.0 - wAB);
    float wC = 1.0 - wP;

    // A true distance to the surface, whatever the outline has been pulled into.
    // Outside the surface, relax slope toward 1 so the medial ridge between two
    // lobes never collapses |grad d| and carves a dark seam through the halo.
    float px = max(fwidth(p.x), 0.00001);
    float slope = clamp(length(vec2(dFdx(d), dFdy(d))) / px, 0.45, 2.2);
    float dn = d / slope;
    float inside = smoothstep(0.0, -0.014, dn);
    float haloSlope = mix(slope, 1.0, smoothstep(0.0, 0.08, d));

    // Its height as glass: a dome over each lobe, a saddle across the bridge.
    float depth = clamp(-d / max(wA * rA + wB * rB + wC * rC, 0.001), 0.0, 1.0);
    float z = sqrt(max(0.0, 1.0 - sq(1.0 - depth)));

    vec3 light = vec3(0.0), rimCol = vec3(0.0), sheen = vec3(0.0), haloCol = vec3(0.0);
    float aura = 0.0, gloss = 0.0, lit = 0.0, limb = 0.0, lee = 0.0, shine = 0.0;
    look(p, uA, dn, wA, lobeA, vibeA, flowA, think, poseA.z, flash, warmA, holdA,
         light, rimCol, sheen, haloCol, aura, gloss, lit, limb, lee, shine);
    look(p, uB, dn, wB, lobeB, vibeB, flowB, poseB.z, 0.0, 0.0, vibeB.z, none,
         light, rimCol, sheen, haloCol, aura, gloss, lit, limb, lee, shine);
    look(p, uC, dn, wC, lobeC, vibeC, flowC, poseC.z, 0.0, 0.0, vibeC.z, none,
         light, rimCol, sheen, haloCol, aura, gloss, lit, limb, lee, shine);

    float lensW = clamp(wA * vibeA.w + wB * vibeB.w + wC * vibeC.w, 0.0, 1.0);
    float warmW = wA * warmA + wB * vibeB.z + wC * vibeC.z;
    float codeW = wA * vibeA.x * (1.0 - clamp(vibeA.w, 0.0, 1.0))
                + wB * vibeB.x * (1.0 - clamp(vibeB.w, 0.0, 1.0))
                + wC * vibeC.x * (1.0 - clamp(vibeC.w, 0.0, 1.0));
    float openW = wA * holdA.x;
    float gatherW = wA * holdA.y;
    // The meniscus: where one lobe's light becomes the other's.
    float men = 4.0 * wAB * (1.0 - wAB) * wP * bond.y + 4.0 * wP * (1.0 - wP) * bond.w;

    // An error turns the lobe it happened to red. A dark bead's light is turned
    // once it is all there; a pearl takes the red as pigment, in its glass,
    // its rim and its veil, and keeps its shape and its shine.
    float red = clamp(wA * max(alarm, poseA.w) + wB * poseB.w + wC * poseC.w, 0.0, 1.0);
    if (lightMode > 0.001) {
        rimCol = mix(rimCol, alarmCol.rgb, red * lightMode);
        sheen = mix(sheen, alarmCol.rgb, red * lightMode);
        haloCol = mix(haloCol, alarmCol.rgb, red * lightMode);
    }

    // Dictation takes the colour out of its lobe and leaves the light.
    rimCol = mix(rimCol, frost(rimCol), lensW);
    sheen = mix(sheen, frost(sheen), lensW);
    haloCol = mix(haloCol, frost(haloCol), lensW);

    // The body itself: dark glass, lit from within, brighter rim, one highlight
    // to a lobe. In the shadow the glass keeps a little of its rim, so the
    // whole bead is still there to measure the crescent against.
    float waiting = 0.5 + 0.5 * sin(time * 2.4);
    float shade = mix(0.32, 1.0, lit);
    vec3 body = bodyCol.rgb;
    if (dn < 0.02) {
        float e1 = 1.0 - z;
        vec3 lamp = body, pearl = body;
        if (lightMode < 0.999) {
            lamp += light * mix(0.30 + 0.70 * z, 1.0, 0.6 * wane * wane);
            lamp += sheen * (0.085 - 0.045 * gatherW) * (1.0 - 0.4 * z) * shade;
            lamp += rimCol * (e1 * e1 * e1 * 0.60 + 0.05 * openW * (0.4 + 0.6 * deep)) * shade;
            lamp += vec3(1.0) * 0.20 * mix(0.6, 1.0, lit) * gloss;
            // The shadow's edge: a hairline where the light ends, the one precise mark.
            vec3 limbCol = mix(mix(rimCol, vec3(1.0), 0.35), c4.rgb, 0.5 * dusk);
            lamp += limbCol * limb * (0.20 + 0.45 * dusk + 0.20 * warmW * waiting) * (0.35 + 0.65 * z);
            lamp += mix(rimCol, vec3(1.0), 0.55) * men * (0.25 + 0.75 * z) * 0.9;
        }
        if (lightMode > 0.001) {
            // A pearl. Rounder for a little of its rim's colour toward the edge,
            // and only dimmer where night has fallen.
            float glow = clamp(shine, 0.0, 1.0);
            pearl = mix(mix(pearl, rimCol, 0.20) * 0.88, pearl, smoothstep(0.0, 0.85, z));
            pearl *= mix(vec3(0.70, 0.72, 0.78), vec3(1.0), lit);
            // The ribbons are pigment in it. Where they meet, the glass is clear.
            vec3 take = clamp(light * mix(0.30 + 0.70 * z, 1.0, 0.6 * wane * wane), 0.0, 1.0);
            take = mix(take, clamp((1.0 - alarmCol.rgb) * (0.50 + 0.95 * dot(take, LUMA)), 0.0, 1.0), red);
            pearl *= 1.0 - take * (1.0 - 0.80 * glow);
            pearl += (1.0 - pearl) * glow * 0.92 * mix(0.5, 1.0, lit);
            // Nacre: the faintest wash of the colours going round.
            pearl = mix(pearl, sheen, (0.085 - 0.045 * gatherW) * (1.0 - 0.4 * z) * shade);
            // A fine rim in the ribbons' colour, where a dark bead has its rim of light.
            pearl = mix(pearl, rimCol * 0.92,
                        clamp(e1 * e1 * e1 * 0.85 + 0.10 * openW * (0.4 + 0.6 * deep), 0.0, 1.0) * mix(0.55, 1.0, lit));
            pearl += (1.0 - pearl) * 0.80 * mix(0.6, 1.0, lit) * gloss;
            vec3 limbInk = mix(rimCol, c4.rgb, 0.5 * dusk) * 0.85;
            pearl = mix(pearl, limbInk,
                        clamp(limb * (0.45 + 0.45 * dusk + 0.20 * warmW * waiting) * (0.35 + 0.65 * z), 0.0, 1.0));
            pearl += (1.0 - pearl) * men * (0.25 + 0.75 * z) * 0.7;
        }
        body = mix(lamp, pearl, lightMode);
    }

    // Glow around it, gone before the edge of the item.
    float dd = max(d / haloSlope, 0.0);
    float halo = exp(-dd * (mix(mix(8.5, 10.5, codeW), 5.6, voice) - 1.9 * openW + 3.5 * gatherW)) * aura;
    halo *= lee;
    // fogg speaking: the glow breaks into rings that travel outward, stronger
    // the louder it is. Silent between its sentences, they nearly fade.
    float wave = sin(dd * 34.0 - time * 5.5);
    halo *= 1.0 + voice * (0.10 + 0.85 * level) * 0.8 * wave;
    halo *= 1.0 + 1.5 * men;
    halo *= 1.0 - (1.0 - reachOf(p, lobeA)) * (1.0 - reachOf(p, lobeB)) * (1.0 - reachOf(p, lobeC));

    // Around a dark bead the glow is light. Around a pearl it is a veil of the
    // ribbons' colour, and under that the faint shadow the pearl casts.
    float glass = inside * mix(NIGHT, 1.0, lit);
    float veil = clamp(halo * 0.85, 0.0, 0.88);
    float shadow = 0.24 * exp(-dd * 30.0) * (1.0 - veil);
    vec3 rgb = body * glass + mix(haloCol * halo, haloCol * veil + bodyCol.rgb * 0.10 * shadow, lightMode) * (1.0 - inside);
    float a = glass + mix(halo * 0.75, veil + shadow, lightMode) * (1.0 - inside);

    float glint = glintOf(p, lobeA, vibeA, flowA, think, flash, holdA, rA)
                + glintOf(p, lobeB, vibeB, flowB, poseB.z, 0.0, none, rB)
                + glintOf(p, lobeC, vibeC, flowC, poseC.z, 0.0, none, rC);
    // White on the bead, and around a pearl in the colour of its veil.
    rgb += mix(mix(vec3(1.0, 0.98, 0.94), ICE, lensW), mix(haloCol, vec3(1.0), inside) * 0.8, lightMode) * glint;
    a += glint * 0.8;

    float lum = dot(rgb, LUMA);
    rgb = mix(rgb, alarmCol.rgb * lum * 1.35, red * (1.0 - lightMode));

    // Break up banding in the glow, then keep the colour inside its alpha.
    rgb += (hash(gl_FragCoord.xy) - 0.5) / 255.0;
    rgb = clamp(rgb, 0.0, 1.0);
    a = clamp(max(a, max(rgb.r, max(rgb.g, rgb.b))), 0.0, 1.0);

    fragColor = vec4(rgb, a) * qt_Opacity;
}
