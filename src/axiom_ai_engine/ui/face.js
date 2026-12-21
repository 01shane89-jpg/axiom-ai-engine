// A living face from one portrait. The picture is bent on the graphics card by one small
// shader (a single rectangle, no 3D model): lips part over a real mouth with teeth, the jaw
// drops, the smile lifts the cheeks, brows rise and knit, eyelids blink, squint and widen,
// eyes look around, the head tilts and nods. A "director" turns what the engine is doing
// (idle, listening, thinking, speaking, off), the sound of the voice and one-off reactions
// into those movements, on purpose larger than life.
"use strict";

const AxiomFace = (() => {
  // Where things are on the portrait, in pixels of a 1254 x 1254 picture (scaled to fit
  // the real picture). Measured on the Axiom avatar portrait.
  const REF = 1254;
  const POINTS = {
    mouthLeft: [579, 609], mouthRight: [740, 594], mouthMid: [655, 616], lipUpper: 25, lipLower: 29,
    chin: 705, neck: 80, jawHalf: 150,
    eyes: [
      { a: [503, 420], b: [597, 437], up: 23.5, down: 11.5 },
      { a: [690, 430], b: [783, 408], up: 22, down: 11 },
    ],
    brows: [{ c: [552, 366], half: 50, inner: [594, 379] }, { c: [744, 352], half: 56, inner: [690, 375] }],
    cheeks: [[575, 545], [760, 530]],
    pivot: [640, 790],
  };

  const VERTEX = `
attribute vec2 a;
varying vec2 v_uv;
void main() { v_uv = vec2(a.x * 0.5 + 0.5, 0.5 - a.y * 0.5); gl_Position = vec4(a, 0.0, 1.0); }`;

  const FRAGMENT = `
precision highp float;
varying vec2 v_uv;
uniform sampler2D u_img;
uniform vec2 u_size;
uniform vec3 u_crop;
uniform vec2 u_pivot;
uniform float u_tilt;
uniform vec2 u_shift;
uniform float u_unit;
uniform float u_px;
uniform vec2 u_mL; uniform vec2 u_mR; uniform vec2 u_mC; uniform vec2 u_lipH;
uniform float u_chin; uniform float u_neck; uniform float u_jawW;
uniform float u_open; uniform float u_round; uniform float u_wide; uniform float u_smile;
uniform float u_teeth; uniform float u_mshift; uniform float u_asym;
uniform vec4 u_eyeA0; uniform vec2 u_eyeH0; uniform vec4 u_eyeA1; uniform vec2 u_eyeH1;
uniform vec2 u_blink; uniform vec2 u_squint; uniform vec2 u_gaze;
uniform vec3 u_brow0; uniform vec3 u_brow1; uniform vec2 u_browIn0; uniform vec2 u_browIn1;
uniform vec2 u_browUp; uniform vec2 u_browInUp; uniform vec2 u_lidTop;
uniform vec2 u_cheek0; uniform vec2 u_cheek1;
uniform float u_dim;

float blob(vec2 p, vec2 c, vec2 s) { vec2 d = (p - c) / s; return exp(-dot(d, d)); }

float lipLine(float x) {
  float x0 = u_mL.x, x1 = u_mC.x, x2 = u_mR.x;
  float l0 = (x - x1) * (x - x2) / ((x0 - x1) * (x0 - x2));
  float l1 = (x - x0) * (x - x2) / ((x1 - x0) * (x1 - x2));
  float l2 = (x - x0) * (x - x1) / ((x2 - x0) * (x2 - x1));
  return u_mL.y * l0 + u_mC.y * l1 + u_mR.y * l2;
}

void eyeWarp(inout vec2 q, vec4 A, vec2 H, float s, float sq, vec2 gaze, inout float lash) {
  float cx = (A.x + A.z) * 0.5;
  float hw = (A.z - A.x) * 0.5;
  float u = (q.x - cx) / hw;
  if (abs(u) >= 1.2) return;
  float uu = clamp(u, -1.0, 1.0);
  float ym = mix(A.y, A.w, (uu + 1.0) * 0.5);
  float sh = pow(max(1.0 - uu * uu, 0.0), 0.7);
  float up = ym - H.x * sh;
  float lo = ym + H.y * sh;
  float top0 = up - (H.x * 1.1 + 6.0 * u_unit) * sh - 0.01;
  float bot0 = lo + (H.y * 1.4 + 5.0 * u_unit) * sh + 0.01;
  if (q.y < top0 || q.y > bot0) return;
  float newLo = lo - sq * (lo - up) * 0.45;
  float newUp = up + max(s, -0.12) * (lo - up);
  newUp = min(newUp, newLo);
  float y = q.y;
  float src;
  if (y < newUp) {
    src = top0 + (y - top0) * (up - top0) / max(newUp - top0, 0.01);
  } else if (y < newLo) {
    float f = (y - newUp) / max(newLo - newUp, 0.01);
    src = up + f * (lo - up);
    float w = pow(max(1.0 - uu * uu, 0.0), 2.0) * sin(3.14159 * f);
    q.x -= gaze.x * w;
    src -= gaze.y * w;
  } else {
    src = lo + (y - newLo) * (bot0 - lo) / max(bot0 - newLo, 0.01);
  }
  lash = max(lash, smoothstep(0.2, 0.7, s) * exp(-pow((y - newUp) / (2.6 * u_unit), 2.0)) * sh);
  q.y = src;
}

void main() {
  vec2 p = u_crop.xy + v_uv * u_crop.z;
  p -= u_shift;
  vec2 r = p - u_pivot;
  float c = cos(-u_tilt), s = sin(-u_tilt);
  vec2 q = u_pivot + vec2(c * r.x - s * r.y, s * r.x + c * r.y);

  // Brows: whole brow up or down, and the inner ends on their own (worry, focus).
  // (Nothing moves at the lashes, so they never smear; the skin between stretches.)
  float w0 = 1.0 - smoothstep(u_brow0.y, u_lidTop.x, q.y);
  float w1 = 1.0 - smoothstep(u_brow1.y, u_lidTop.y, q.y);
  q.y += (u_browUp.x * blob(q, u_brow0.xy, vec2(u_brow0.z * 1.15, 30.0 * u_unit)) + u_browInUp.x * blob(q, u_browIn0, vec2(u_brow0.z * 0.55, 26.0 * u_unit))) * w0;
  q.y += (u_browUp.y * blob(q, u_brow1.xy, vec2(u_brow1.z * 1.15, 30.0 * u_unit)) + u_browInUp.y * blob(q, u_browIn1, vec2(u_brow1.z * 0.55, 26.0 * u_unit))) * w1;

  // Smile: cheeks rise, mouth corners go up and out (one side more for a smirk).
  float hwm = (u_mR.x - u_mL.x) * 0.5;
  float mx = (u_mL.x + u_mR.x) * 0.5;
  float sm = u_smile;
  q.y += max(sm, 0.0) * 9.0 * u_unit * (blob(q, u_cheek0, vec2(70.0, 55.0) * u_unit) + blob(q, u_cheek1, vec2(70.0, 55.0) * u_unit));
  vec2 dl = vec2(-0.10 * hwm, -0.17 * hwm) * sm * (1.0 + u_asym);
  vec2 dr = vec2(0.10 * hwm, -0.17 * hwm) * sm * (1.0 - u_asym);
  q -= dl * blob(q, u_mL, vec2(hwm * 0.55));
  q -= dr * blob(q, u_mR, vec2(hwm * 0.55));
  // Lips pushed to one side (thinking), and wide (ee) or round (oo) lips.
  q.x -= u_mshift * blob(q, u_mC, vec2(hwm * 1.3, (u_lipH.x + u_lipH.y) * 1.3));
  float band = exp(-pow((q.y - u_mC.y) / (u_lipH.x + u_lipH.y), 2.0)) * exp(-pow((q.x - mx) / (hwm * 1.5), 2.0));
  float k = (u_wide * 0.16 - u_round * 0.26) * band;
  q.x = mx + (q.x - mx) / (1.0 + k);

  // Eyes: blink, squint, widen, look around.
  float lash = 0.0;
  eyeWarp(q, u_eyeA0, u_eyeH0, u_blink.x, u_squint.x, u_gaze, lash);
  eyeWarp(q, u_eyeA1, u_eyeH1, u_blink.y, u_squint.y, u_gaze, lash);

  // The mouth opens: upper lip lifts, lower lip and jaw drop, the inside shows.
  float t = (q.x - mx) / (hwm * (1.0 + k * 0.5));
  float yl = lipLine(clamp(q.x, u_mL.x, u_mR.x));
  float pr = abs(t) < 1.0 ? pow(1.0 - t * t, mix(0.85, 0.42, u_round)) : 0.0;
  float lift = u_open * 0.30 * pr;
  float base = u_open * pr;
  float inside = 0.0;
  float dy = 0.0, dyb = 0.0;
  if (q.y <= yl) {
    if (abs(t) < 1.0 && q.y > yl - lift) { inside = 1.0; }
    else { q.y += lift * (1.0 - smoothstep(0.0, u_lipH.x * 2.4, (yl - lift) - q.y)); }
  } else {
    if (abs(t) < 1.0 && q.y < yl + base) { inside = 1.0; }
    else {
      float wx = 1.0 - smoothstep(hwm * 0.8, u_jawW, abs(q.x - mx));
      float jaw = u_open * 0.92 * wx * smoothstep(0.0, u_lipH.y * 1.8, q.y - yl - base);
      float drop = max(base, jaw);
      q.y -= drop * (1.0 - smoothstep(u_chin, u_chin + u_neck, q.y));
    }
  }
  vec3 col;
  if (inside > 0.5) {
    dy = q.y - (yl - lift);
    dyb = (yl + base) - q.y;
    float g = dy / max(lift + base, 0.001);
    col = mix(vec3(0.02, 0.05, 0.13), vec3(0.12, 0.24, 0.48), smoothstep(0.55, 1.0, g));
    float upperTeeth = smoothstep(0.0, 1.0 * u_unit, dy) * (1.0 - smoothstep(6.0 * u_unit, 8.0 * u_unit, dy));
    float lowerTeeth = smoothstep(0.0, 1.0 * u_unit, dyb) * (1.0 - smoothstep(3.5 * u_unit, 5.0 * u_unit, dyb)) * 0.55;
    float side = 1.0 - smoothstep(0.62, 0.92, abs(t));
    float roomy = smoothstep(5.0 * u_unit, 14.0 * u_unit, lift + base);
    vec3 teethCol = mix(vec3(0.34, 0.46, 0.66), vec3(0.54, 0.66, 0.84), smoothstep(0.0, 6.0 * u_unit, 7.0 * u_unit - dy));
    col = mix(col, teethCol, clamp((upperTeeth + lowerTeeth) * u_teeth * side * roomy, 0.0, 1.0) * 0.7);
    col *= 0.65 + 0.35 * (1.0 - abs(t));
    float edge = min(dy, dyb) / max(u_px * 1.2, 0.001);
    vec2 lipAt = vec2(q.x, dy < dyb ? yl - 1.0 * u_unit : yl + 1.0 * u_unit);
    col = mix(texture2D(u_img, lipAt / u_size).rgb * 0.55, col, clamp(edge, 0.0, 1.0));
  } else {
    if (q.x < 0.0 || q.y < 0.0 || q.x > u_size.x || q.y > u_size.y) { col = vec3(0.024, 0.043, 0.086); }
    else { col = texture2D(u_img, q / u_size).rgb; }
    col *= 1.0 - 0.6 * lash;
  }
  gl_FragColor = vec4(col * u_dim, 1.0);
}`;

  function compile(gl, type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader) || "shader");
    return shader;
  }

  // Renderer for one picture. Returns null when the graphics card can't be used (the
  // avatar then falls back to its simpler 2D drawing).
  function create(picture) {
    const canvas = document.createElement("canvas");
    let gl = null;
    try { gl = canvas.getContext("webgl", { antialias: false, premultipliedAlpha: false, preserveDrawingBuffer: true, powerPreference: "low-power" }); } catch (error) { gl = null; }
    if (!gl) return null;
    let program;
    try {
      program = gl.createProgram();
      gl.attachShader(program, compile(gl, gl.VERTEX_SHADER, VERTEX));
      gl.attachShader(program, compile(gl, gl.FRAGMENT_SHADER, FRAGMENT));
      gl.linkProgram(program);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) || "link");
    } catch (error) {
      return null;
    }
    gl.useProgram(program);
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(program, "a");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    const texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, picture.base);
    const uniforms = {};
    const count = gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS);
    for (let i = 0; i < count; i += 1) {
      const info = gl.getActiveUniform(program, i);
      uniforms[info.name] = gl.getUniformLocation(program, info.name);
    }
    let lost = false;
    canvas.addEventListener("webglcontextlost", (event) => { event.preventDefault(); lost = true; });

    const unit = picture.w / REF;
    const P = (xy) => [xy[0] * unit, xy[1] * (picture.h / REF)];
    const set = (name, ...values) => {
      const at = uniforms[name];
      if (!at) return;
      if (values.length === 1) gl.uniform1f(at, values[0]);
      else if (values.length === 2) gl.uniform2f(at, values[0], values[1]);
      else if (values.length === 3) gl.uniform3f(at, values[0], values[1], values[2]);
      else gl.uniform4f(at, values[0], values[1], values[2], values[3]);
    };
    // The fixed points once.
    set("u_size", picture.w, picture.h);
    set("u_unit", unit);
    set("u_mL", ...P(POINTS.mouthLeft)); set("u_mR", ...P(POINTS.mouthRight)); set("u_mC", ...P(POINTS.mouthMid));
    set("u_lipH", POINTS.lipUpper * unit, POINTS.lipLower * unit);
    set("u_chin", POINTS.chin * unit); set("u_neck", POINTS.neck * unit); set("u_jawW", POINTS.jawHalf * unit);
    POINTS.eyes.forEach((eye, i) => { set(`u_eyeA${i}`, ...P(eye.a), ...P(eye.b)); set(`u_eyeH${i}`, eye.up * unit, eye.down * unit); });
    POINTS.brows.forEach((brow, i) => { set(`u_brow${i}`, ...P(brow.c), brow.half * unit); set(`u_browIn${i}`, ...P(brow.inner)); });
    set("u_lidTop", (POINTS.eyes[0].a[1] + POINTS.eyes[0].b[1]) / 2 * unit - (POINTS.eyes[0].up + 9) * unit, (POINTS.eyes[1].a[1] + POINTS.eyes[1].b[1]) / 2 * unit - (POINTS.eyes[1].up + 9) * unit);
    set("u_cheek0", ...P(POINTS.cheeks[0])); set("u_cheek1", ...P(POINTS.cheeks[1]));
    set("u_pivot", ...P(POINTS.pivot));

    return {
      canvas,
      // e: the face's pose from the director, in pixels of the 1254 reference picture.
      draw(e, size, crop) {
        if (lost || gl.isContextLost()) return null;
        if (canvas.width !== size) { canvas.width = size; canvas.height = size; }
        gl.viewport(0, 0, size, size);
        set("u_crop", crop.x, crop.y, crop.side);
        set("u_px", crop.side / size);
        set("u_tilt", e.tilt);
        set("u_shift", e.shiftX * unit, e.shiftY * unit);
        set("u_open", e.open * unit); set("u_round", e.round); set("u_wide", e.wide);
        set("u_smile", e.smile); set("u_teeth", e.teeth); set("u_mshift", e.mshift * unit); set("u_asym", e.asym);
        set("u_blink", e.blinkL, e.blinkR); set("u_squint", e.squint, e.squint); set("u_gaze", e.gazeX * unit, e.gazeY * unit);
        set("u_browUp", e.browL * unit, e.browR * unit); set("u_browInUp", e.browInL * unit, e.browInR * unit);
        set("u_dim", e.dim);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
        return canvas;
      },
    };
  }

  // ---- The director: what the face does, and when ----
  const NEUTRAL = { open: 0, round: 0, wide: 0, teeth: 0, smile: 0, asym: 0, mshift: 0, blinkL: 0, blinkR: 0, squint: 0,
    gazeX: 0, gazeY: 0, browL: 0, browR: 0, browInL: 0, browInR: 0, tilt: 0, shiftX: 0, shiftY: 0, dim: 1 };
  const KEYS = Object.keys(NEUTRAL);

  // One-off reactions: how long they last and the pose they add at their peak.
  const REACTIONS = {
    surprise: { time: 1.1, pose: { browL: 18, browR: 18, browInL: 7, browInR: 7, blinkL: -0.12, blinkR: -0.12, open: 16, round: 0.9, smile: -0.2, shiftY: -6, tilt: -0.02 } },
    pleased: { time: 1.8, pose: { smile: 1.5, squint: 0.75, browL: 7, browR: 7, wide: 0.5, shiftY: 4, tilt: 0.06 }, nod: 5 },
    laugh: { time: 1.7, pose: { smile: 1.5, squint: 0.95, open: 24, wide: 0.5, teeth: 1, browL: 9, browR: 9, browInL: 5, browInR: 5, tilt: -0.07, shiftY: -7 }, shake: 6 },
    concerned: { time: 2.6, pose: { browInL: 19, browInR: 19, browL: -6, browR: -6, smile: -1.1, squint: 0.25, tilt: -0.06, gazeY: 3, shiftY: 3 } },
    hmm: { time: 1.4, pose: { round: 1, mshift: 14, smile: -0.25, asym: 0.8, browL: 13, browR: -5, browInR: -6, squint: 0.35, gazeX: 8, gazeY: -6 } },
    wink: { time: 0.7, pose: { blinkR: 1.05, smile: 1.2, asym: -0.6, browR: -4, browL: 6, tilt: 0.04 } },
    smirk: { time: 1.6, pose: { smile: 0.9, asym: 0.95, browL: 10, squint: 0.3, tilt: 0.03 } },
    nod: { time: 0.9, pose: {}, nod: 10 },
    eyebrows: { time: 0.9, pose: { browL: 18, browR: 18, smile: 0.8 } },
  };

  // Resting pose for each thing the engine can be doing.
  function base(mode, t) {
    const slow = (f, p) => Math.sin(t * f + p);
    if (mode === "listening") return { smile: 0.45, browL: 10, browR: 10, browInL: 5, browInR: 5, blinkL: -0.1, blinkR: -0.1, tilt: 0.09, shiftY: 2 * slow(2.2, 0), gazeX: 1.5 * slow(0.6, 1) };
    if (mode === "thinking") return { smile: -0.2, asym: 0.75, mshift: 10, round: 0.35, browL: 14, browR: -6, browInR: -8, squint: 0.4,
      gazeX: 9 + 3 * slow(0.9, 0), gazeY: -7 + 2 * slow(1.3, 2), tilt: -0.07 + 0.015 * slow(0.7, 1), shiftX: -4 };
    if (mode === "speaking") return { smile: 0.55, squint: 0.15, browL: 3, browR: 3, tilt: 0.025 * slow(0.8, 0), gazeX: 1.5 * slow(0.5, 0) };
    if (mode === "off") return { blinkL: 0.98, blinkR: 0.98, smile: 0.15, tilt: -0.04, shiftY: 5, dim: 0.45 };
    return { smile: 0.6, squint: 0.12, tilt: 0.025 * slow(0.45, 0), gazeX: 4 * slow(0.31, 0) + 2 * slow(0.83, 1), gazeY: 1.5 * slow(0.41, 2), shiftY: 1.5 * slow(1.3, 0) };
  }

  function createDirector() {
    const pose = { ...NEUTRAL };
    const reactions = [];
    let nextBlink = 1.5, blinkStart = -1, doubleBlink = false;
    let nextIdleTrick = 6;
    let slowAmp = 0, lastMode = "off";
    const rnd = (a, b) => a + Math.random() * (b - a);

    function react(name) {
      const kind = REACTIONS[name];
      if (!kind) return;
      // The same reaction again restarts it rather than stacking.
      for (let i = reactions.length - 1; i >= 0; i -= 1) if (reactions[i].name === name) reactions.splice(i, 1);
      reactions.push({ name, kind, start: null });
    }

    // levels: how much of each mode (they fade into each other). voice: {amp, low, mid, high}
    function update(t, dt, levels, voice) {
      const target = { ...NEUTRAL };
      for (const mode in levels) {
        const weight = levels[mode];
        if (weight < 0.001) continue;
        const b = base(mode, t);
        for (const key of KEYS) target[key] += ((b[key] ?? NEUTRAL[key]) - NEUTRAL[key]) * weight;
      }
      const mode = Object.keys(levels).reduce((m, k) => (levels[k] > levels[m] ? k : m), "idle");
      if (mode !== lastMode) {
        if (mode === "listening") react("surprise");
        else if (mode === "thinking") react("hmm");
        else if (mode === "speaking") react("eyebrows");
        lastMode = mode;
      }

      // Speaking: mouth shapes from the sound, brows and nods on stressed syllables.
      const speak = levels.speaking || 0;
      if (speak > 0.01 && voice) {
        const amp = voice.amp;
        const emphasis = Math.max(0, amp - slowAmp) * 3;
        slowAmp += (amp - slowAmp) * Math.min(1, dt * 3);
        const total = voice.low + voice.mid + voice.high + 1e-6;
        const mid = voice.mid / total, high = voice.high / total, low = voice.low / total;
        target.open += speak * amp * 30 * (0.55 + 0.6 * low);
        target.wide += speak * Math.max(0, Math.min(1, mid * 2.2 - 0.45));
        target.round += speak * Math.max(0, Math.min(1, (low - 0.55) * 2.5)) * (1 - high);
        target.teeth += speak * Math.min(1, high * 2.8 + 0.35 * amp);
        target.browL += speak * emphasis * 16; target.browR += speak * emphasis * 14;
        target.shiftY += speak * emphasis * 6;
        target.smile += speak * 0.25 * Math.sin(t * 0.9);
      }

      // Reactions on top.
      for (let i = reactions.length - 1; i >= 0; i -= 1) {
        const r = reactions[i];
        if (r.start === null) r.start = t;
        const f = (t - r.start) / r.kind.time;
        if (f >= 1) { reactions.splice(i, 1); continue; }
        const strength = Math.max(0, Math.min(1, f < 0.25 ? f / 0.25 : f > 0.7 ? (1 - f) / 0.3 : 1));
        for (const key in r.kind.pose) target[key] += r.kind.pose[key] * strength;
        if (r.kind.shake) target.open += Math.abs(Math.sin((t - r.start) * r.kind.shake * Math.PI)) * 8 * strength;
        if (r.kind.nod) target.shiftY += Math.sin((t - r.start) * Math.PI * 2 / (r.kind.time / 2)) * r.kind.nod * strength;
      }

      // Idle tricks now and then: a wink, a smirk, a look around, raised brows.
      if ((levels.idle || 0) > 0.9 && t > nextIdleTrick) {
        react(["wink", "smirk", "eyebrows", "nod", "laugh"][Math.floor(Math.random() * 5)]);
        nextIdleTrick = t + rnd(7, 14);
      } else if ((levels.idle || 0) < 0.5) nextIdleTrick = Math.max(nextIdleTrick, t + 5);

      // Smooth everything (blinks are added after, they must be quick).
      const speed = { open: 22, round: 14, wide: 14, teeth: 18, tilt: 4, shiftX: 4, shiftY: 8, gazeX: 6, gazeY: 6 };
      for (const key of KEYS) {
        const rate = speed[key] || 7;
        pose[key] += (target[key] - pose[key]) * Math.min(1, dt * rate);
      }

      // Blinks: every 2 to 6 seconds, sometimes twice, more often while talking.
      if (t > nextBlink && blinkStart < 0) { blinkStart = t; doubleBlink = Math.random() < 0.18; }
      let blink = 0;
      if (blinkStart >= 0) {
        const f = (t - blinkStart) / 0.17;
        if (f >= 1) {
          if (doubleBlink) { doubleBlink = false; blinkStart = t + 0.08; }
          else { blinkStart = -1; nextBlink = t + (speak > 0.5 ? rnd(1.5, 3.8) : rnd(2.2, 6)); }
        } else if (f > 0) blink = Math.sin(Math.PI * f);
      }
      const out = { ...pose };
      out.blinkL = Math.min(1, pose.blinkL + blink * (1 - Math.max(0, pose.blinkL)));
      out.blinkR = Math.min(1.05, pose.blinkR + blink * (1 - Math.max(0, pose.blinkR)));
      return out;
    }

    return { update, react };
  }

  return { create, createDirector, REACTIONS: Object.keys(REACTIONS) };
})();
