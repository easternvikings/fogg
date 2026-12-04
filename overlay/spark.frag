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
// Plain dictation is the same bead with the colour taken out of it: every
// light keeps its place and its motion and turns one cool white, so a glance
// from the corner of the eye tells it from fogg and nothing else has to be
// learned.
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
    float think;   // 0 listening .. 1 thinking
    float flash;   // 1 -> 0 burst when an action lands
    float alarm;   // 0..1 turns the light red
    float voice;   // 0..1 fogg itself is speaking
    float wane;    // 0 awake .. 1 asleep: how far night has fallen across the bead
    float dusk;    // 0..1 the last moments of the wait: the light that is left gathers
    float ask;     // 0..1 waiting for a spoken yes: the light warms and breathes
    float dictate; // 0 fogg .. 1 plain dictation: the same bead, without colour
    vec4 c1;
    vec4 c2;
    vec4 c3;
    vec4 c4;
};

const float PI = 3.14159265;
const float SOFT = 0.07;    // half-width of the shadow's edge, in latitude
const float NIGHT = 0.88;   // how solid the glass stays where no light is left
const vec3 ICE = vec3(0.84, 0.91, 1.00);   // dictation's one colour, a cool white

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

// The four colours blended around a circle.
vec3 wheel(float a) {
    float w1 = pow(0.5 + 0.5 * cos(a), 2.0);
    float w2 = pow(0.5 + 0.5 * cos(a - PI * 0.5), 2.0);
    float w3 = pow(0.5 + 0.5 * cos(a - PI), 2.0);
    float w4 = pow(0.5 + 0.5 * cos(a - PI * 1.5), 2.0);
    return (c1.rgb * w1 + c2.rgb * w2 + c3.rgb * w3 + c4.rgb * w4) / (w1 + w2 + w3 + w4);
}

float hash(vec2 p) {
    return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453);
}

void main() {
    // -1..1 across the item; the bead takes the middle half, the rest is glow.
    vec2 p = (qt_TexCoord0 - 0.5) * 2.0;
    float r = length(p);
    float th = atan(p.y, p.x);

    float breathe = 0.5 + 0.5 * sin(time * 1.3);
    float R = 0.5 * (1.0 + 0.09 * level - 0.13 * think + 0.02 * breathe + 0.20 * flash);
    // The surface ripples a little when the voice is loud.
    R *= 1.0 + level * (0.020 * sin(th * 3.0 + time * 2.1) + 0.012 * sin(th * 5.0 - time * 3.3));

    vec2 u = p / R;
    float z = sqrt(max(0.0, 1.0 - dot(u, u)));

    // Nightfall. `eta` is latitude on the bead as seen from the front, -1 at
    // the top of the rim and 1 at the bottom; the shadow's edge is a line of
    // latitude, so it bows like the edge of a waning moon and comes down the
    // middle of the bead at an even pace. Below the edge is still lit.
    float day = 1.0 - wane;
    float chord = sqrt(max(1.0 - u.x * u.x, 0.0004));
    float eta = clamp(u.y / chord, -1.5, 1.5);
    // The edge is soft in the middle of the wait and sharp at both ends of it,
    // so the bead is wholly lit at the start and wholly dark only at the end.
    float soft = max(SOFT * min(1.0, 4.0 * min(wane, day)), 0.004);
    float edge = (2.0 + 2.0 * soft) * wane - 1.0 - soft;
    float lap = edge + 0.07 * wane * day * sin(u.x * 4.0 + time * 1.6);
    float lit = smoothstep(-soft, soft, eta - lap);

    // Inside the bead: unit disc, gently stirred. As night falls the light is
    // pressed down into the crescent that is left, and sinks with it.
    vec2 q = vec2(u.x, (eta - 0.95 * wane) / max(mix(1.0, day, 0.9), 0.14) * chord);
    q += 0.11 * (0.6 + level) * vec2(sin(q.y * 2.6 + time * 0.9), cos(q.x * 2.3 - time * 0.7));

    // Listening: four ribbons crossing the centre, each at its own pace.
    float off = 0.10 + 0.24 * level;
    float sa = 0.50 + 0.22 * level;
    float sb = 0.16 + 0.17 * level;
    float l1 = lobe(q, time * 0.61, off, sa, sb);
    float l2 = lobe(q, -time * 0.47 + 1.9, off, sa, sb);
    float l3 = lobe(q, time * 0.83 + 4.1, off, sa, sb);
    float l4 = lobe(q, -time * 0.29 + 2.7, off, sa, sb);

    // Thinking: the same four, drawn out along a ring and chasing each other.
    float ta = time * 2.6;
    float t1 = lobe(q, ta, 0.56, 0.15, 0.34);
    float t2 = lobe(q, ta + PI * 0.5, 0.56, 0.15, 0.34);
    float t3 = lobe(q, ta + PI, 0.56, 0.15, 0.34);
    float t4 = lobe(q, ta + PI * 1.5, 0.56, 0.15, 0.34);

    vec3 light = c1.rgb * mix(l1, t1, think) + c2.rgb * mix(l2, t2, think)
               + c3.rgb * mix(l3, t3, think) + c4.rgb * mix(l4, t4, think);

    // White heat where the ribbons meet.
    float core = exp(-dot(q, q) / (0.11 * (1.0 + 2.4 * level)));
    light += vec3(1.0) * core * (0.50 + 0.95 * level) * (1.0 - 0.7 * think);
    light += vec3(1.0) * flash * exp(-dot(q, q) * 1.1) * 1.6;
    // The same light in less room burns brighter: the last sliver is the
    // brightest the bead gets while it waits.
    light *= 1.0 + 0.7 * wane * wane + 0.5 * dusk;
    light = 1.0 - exp(-light * 1.35);
    // Waiting for a yes, the light takes the warm end of the palette.
    float waiting = 0.5 + 0.5 * sin(time * 2.4);
    light = mix(light, c4.rgb * dot(light, vec3(0.30, 0.59, 0.11)) * 1.3, 0.55 * ask);

    // The bead itself: dark glass, lit from within, brighter rim, one highlight.
    // In the shadow the glass keeps a little of its rim, so the whole bead is
    // still there to measure the crescent against.
    float inside = smoothstep(R, R - 0.014, r);
    float shade = mix(0.32, 1.0, lit);
    vec3 rimCol = mix(wheel(th + time * 0.4), c4.rgb, 0.6 * ask);
    vec3 body = vec3(0.020, 0.022, 0.050)
              + light * lit * mix(0.30 + 0.70 * z, 1.0, 0.6 * wane * wane);
    body += wheel(th * 0.5 - time * 0.25) * 0.085 * (1.0 - 0.4 * z) * shade;
    body += rimCol * pow(1.0 - z, 3.0) * 0.60 * shade;
    body += vec3(1.0) * 0.20 * mix(0.6, 1.0, lit)
          * exp(-(pow(u.x + 0.34, 2.0) / 0.040 + pow(u.y + 0.44, 2.0) / 0.018));
    // The shadow's edge: a hairline where the light ends, the one precise mark.
    float limb = (eta - lap - 0.5 * soft) / 0.045;
    limb = exp(-limb * limb) * smoothstep(0.0, 0.06, wane);
    vec3 limbCol = mix(mix(rimCol, vec3(1.0), 0.35), c4.rgb, 0.5 * dusk);
    body += limbCol * limb * (0.20 + 0.45 * dusk + 0.20 * ask * waiting) * (0.35 + 0.65 * z);

    // Glow around it, gone before the edge of the item. Only the lit side of
    // the bead glows.
    float d = max(r - R, 0.0);
    float pulse = 0.5 + 0.5 * sin(time * 3.0);
    float halo = exp(-d * mix(8.5, 5.6, voice))
               * (0.26 + 0.80 * level + 0.22 * think * pulse + 0.9 * flash
                  + 0.12 * dusk + 0.24 * ask * waiting);
    halo *= smoothstep(-0.45, 0.45, p.y / max(r, 0.0001) - 1.45 * edge);
    // fogg speaking: the glow breaks into rings that travel outward, stronger
    // the louder it is. Silent between its sentences, they nearly fade.
    float wave = sin(d * 34.0 - time * 5.5);
    halo *= 1.0 + voice * (0.10 + 0.85 * level) * 0.8 * wave;
    halo *= smoothstep(1.0, 0.70, r);
    vec3 haloCol = mix(wheel(th - time * 0.5), c4.rgb, max(0.6 * ask, 0.35 * dusk));

    float glass = inside * mix(NIGHT, 1.0, lit);
    vec3 rgb = body * glass + haloCol * halo * (1.0 - inside);
    float a = glass + halo * 0.75 * (1.0 - inside);

    // The glint: a four-point star, with a fainter one on the diagonals. It
    // sinks with the light and goes out with it.
    vec2 g = rot(p - vec2(0.0, 0.95 * wane * R), 0.12 * sin(time * 0.35));
    vec2 gd = rot(g, PI * 0.25);
    float beam = exp(-abs(g.y) * 64.0) * exp(-abs(g.x) * 3.0)
               + exp(-abs(g.x) * 64.0) * exp(-abs(g.y) * 3.0);
    float beam2 = exp(-abs(gd.y) * 95.0) * exp(-abs(gd.x) * 6.5)
                + exp(-abs(gd.x) * 95.0) * exp(-abs(gd.y) * 6.5);
    float twinkle = 0.78 + 0.22 * sin(time * 5.3);
    float glint = (beam + 0.45 * beam2) * twinkle
                * (0.12 + 1.00 * level + 1.5 * flash) * (1.0 - 0.65 * think);
    glint *= day * (1.0 + 1.5 * dusk);
    glint *= smoothstep(1.0, 0.75, r);
    rgb += vec3(1.0, 0.98, 0.94) * glint;
    a += glint * 0.8;

    // Dictation takes the colour out and leaves the light. Halfway between
    // luminance and the brightest channel, so that a deep blue ribbon is not
    // lost and the four still differ.
    float grey = mix(dot(rgb, vec3(0.30, 0.59, 0.11)), max(rgb.r, max(rgb.g, rgb.b)), 0.5);
    rgb = mix(rgb, ICE * grey, dictate);

    // An error turns the whole thing red.
    float lum = dot(rgb, vec3(0.30, 0.59, 0.11));
    rgb = mix(rgb, vec3(1.0, 0.26, 0.22) * lum * 1.35, alarm);

    // Break up banding in the glow, then keep the colour inside its alpha.
    rgb += (hash(gl_FragCoord.xy) - 0.5) / 255.0;
    rgb = clamp(rgb, 0.0, 1.0);
    a = clamp(max(a, max(rgb.r, max(rgb.g, rgb.b))), 0.0, 1.0);

    fragColor = vec4(rgb, a) * qt_Opacity;
}
