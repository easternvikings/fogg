#version 440

// The fogg spark: four ribbons of light turning inside a glass bead, with a
// four-point glint through its centre. Louder speech makes the ribbons swell
// and the glint flare; while the model thinks they gather into a ring that
// chases its own tail. When fogg itself speaks, rings of light leave the bead
// and travel outward with its voice: the bead takes sound in, or gives it out,
// and which of the two tells whose turn it is.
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
    vec4 c1;
    vec4 c2;
    vec4 c3;
    vec4 c4;
};

const float PI = 3.14159265;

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

    // Inside the bead: unit disc, gently stirred.
    vec2 q = p / R;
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
    light = 1.0 - exp(-light * 1.35);

    // The bead itself: dark glass, lit from within, brighter rim, one highlight.
    vec2 u = p / R;
    float z = sqrt(max(0.0, 1.0 - dot(u, u)));
    float inside = smoothstep(R, R - 0.014, r);
    vec3 body = vec3(0.020, 0.022, 0.050) + light * (0.30 + 0.70 * z);
    body += wheel(th * 0.5 - time * 0.25) * 0.085 * (1.0 - 0.4 * z);
    body += wheel(th + time * 0.4) * pow(1.0 - z, 3.0) * 0.60;
    body += vec3(1.0) * 0.20 * exp(-(pow(u.x + 0.34, 2.0) / 0.040 + pow(u.y + 0.44, 2.0) / 0.018));

    // Glow around it, gone before the edge of the item.
    float d = max(r - R, 0.0);
    float pulse = 0.5 + 0.5 * sin(time * 3.0);
    float halo = exp(-d * mix(8.5, 5.6, voice)) * (0.26 + 0.80 * level + 0.22 * think * pulse + 0.9 * flash);
    // fogg speaking: the glow breaks into rings that travel outward, stronger
    // the louder it is. Silent between its sentences, they nearly fade.
    float wave = sin(d * 34.0 - time * 5.5);
    halo *= 1.0 + voice * (0.10 + 0.85 * level) * 0.8 * wave;
    halo *= smoothstep(1.0, 0.70, r);
    vec3 haloCol = wheel(th - time * 0.5);

    vec3 rgb = body * inside + haloCol * halo * (1.0 - inside);
    float a = inside + halo * 0.75 * (1.0 - inside);

    // The glint: a four-point star, with a fainter one on the diagonals.
    vec2 g = rot(p, 0.12 * sin(time * 0.35));
    vec2 gd = rot(g, PI * 0.25);
    float beam = exp(-abs(g.y) * 64.0) * exp(-abs(g.x) * 3.0)
               + exp(-abs(g.x) * 64.0) * exp(-abs(g.y) * 3.0);
    float beam2 = exp(-abs(gd.y) * 95.0) * exp(-abs(gd.x) * 6.5)
                + exp(-abs(gd.x) * 95.0) * exp(-abs(gd.y) * 6.5);
    float twinkle = 0.78 + 0.22 * sin(time * 5.3);
    float glint = (beam + 0.45 * beam2) * twinkle
                * (0.12 + 1.00 * level + 1.5 * flash) * (1.0 - 0.65 * think);
    glint *= smoothstep(1.0, 0.75, r);
    rgb += vec3(1.0, 0.98, 0.94) * glint;
    a += glint * 0.8;

    // An error turns the whole thing red.
    float lum = dot(rgb, vec3(0.30, 0.59, 0.11));
    rgb = mix(rgb, vec3(1.0, 0.26, 0.22) * lum * 1.35, alarm);

    // Break up banding in the glow, then keep the colour inside its alpha.
    rgb += (hash(gl_FragCoord.xy) - 0.5) / 255.0;
    rgb = clamp(rgb, 0.0, 1.0);
    a = clamp(max(a, max(rgb.r, max(rgb.g, rgb.b))), 0.0, 1.0);

    fragColor = vec4(rgb, a) * qt_Opacity;
}
