// The engine's face: "Signal ring". A bright core inside a dial whose edge moves like a
// sound wave. It shows one of five states, which the app reads every frame:
//   off       engine stopped (dim, still)
//   idle      ready (slow breathing)
//   listening microphone open (ticks draw in, core brightens)
//   thinking  working on an answer (arcs sweep round)
//   speaking  reading an answer out (the ring follows the real voice)
// Drawn on a 2D canvas, no 3D and no graphics-card work worth measuring. It draws at a
// lower frame rate when nothing is happening, stops while the window is hidden, and
// shows still pictures when Windows asks for reduced motion.
"use strict";

const AxiomAvatar = (() => {
  const LABELS = {
    off: "Axiom AI Engine avatar: engine stopped",
    idle: "Axiom AI Engine avatar: ready",
    listening: "Axiom AI Engine avatar: listening",
    thinking: "Axiom AI Engine avatar: thinking",
    speaking: "Axiom AI Engine avatar: speaking",
  };
  const MODES = Object.keys(LABELS);
  const SKY = "124,195,238";
  const PALE = "185,225,247";

  const view = {
    canvas: null, ctx: null, readMode: () => "idle", label: null,
    level: Object.fromEntries(MODES.map((mode) => [mode, mode === "off" ? 1 : 0])),
    amp: 0, raf: 0, last: 0, drawnAt: 0, mode: "off", spin: 0,
    audioCtx: null, analyser: null, samples: null, routed: new WeakSet(), liveAudio: null,
  };
  const reduceQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  const reduced = () => Boolean(reduceQuery && reduceQuery.matches);

  // Loudness of the answer being played, 0..1. Read from the real audio when it could be
  // connected; otherwise a gentle made-up rhythm (Windows voices can't be measured).
  function loudness(t) {
    if (view.analyser && view.liveAudio && view.routed.has(view.liveAudio) && !view.liveAudio.paused && !view.liveAudio.ended) {
      view.analyser.getFloatTimeDomainData(view.samples);
      let sum = 0;
      for (let i = 0; i < view.samples.length; i += 1) sum += view.samples[i] * view.samples[i];
      return Math.min(1, Math.sqrt(sum / view.samples.length) * 5);
    }
    const syllables = Math.max(0, Math.sin(t * 9.5) * 0.6 + Math.sin(t * 3.1) * 0.5 + Math.sin(t * 17) * 0.15);
    return Math.min(1, syllables * 0.8);
  }

  function glow(ctx, x, y, r, alpha) {
    const gradient = ctx.createRadialGradient(x, y, 0, x, y, r);
    gradient.addColorStop(0, `rgba(${SKY},${alpha})`);
    gradient.addColorStop(1, `rgba(${SKY},0)`);
    ctx.fillStyle = gradient;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }

  // Draws one frame on a 600 x 600 grid; the canvas is scaled to fit.
  function paint(ctx, t, L, a) {
    const c = 300;
    const live = 1 - L.off * 0.65;
    ctx.fillStyle = "#0B1620";
    ctx.beginPath();
    ctx.arc(c, c, 300, 0, Math.PI * 2);
    ctx.fill();
    glow(ctx, c, c, 280, (0.08 + 0.1 * L.listening + 0.15 * a * L.speaking) * live);

    ctx.lineWidth = 3;
    ctx.strokeStyle = `rgba(${SKY},${0.25 * live})`;
    ctx.beginPath();
    ctx.arc(c, c, 250, 0, Math.PI * 2);
    ctx.stroke();
    for (let i = 0; i < 48; i += 1) {
      const angle = (i / 48) * Math.PI * 2 - view.spin * 0.15 * L.listening;
      const long = i % 4 === 0;
      const inner = 250 - (long ? 26 : 13) - 16 * L.listening * (0.5 + 0.5 * Math.sin(t * 4 - i * 0.6));
      ctx.strokeStyle = `rgba(${SKY},${(long ? 0.75 : 0.4) * live})`;
      ctx.lineWidth = long ? 5 : 3;
      ctx.beginPath();
      ctx.moveTo(c + Math.cos(angle) * 250, c + Math.sin(angle) * 250);
      ctx.lineTo(c + Math.cos(angle) * inner, c + Math.sin(angle) * inner);
      ctx.stroke();
    }

    if (L.thinking > 0.02) {
      ctx.lineCap = "round";
      ctx.lineWidth = 12;
      for (let k = 0; k < 3; k += 1) {
        const start = view.spin * (1.6 + k * 0.5) + k * 2;
        ctx.strokeStyle = `rgba(${PALE},${L.thinking * (0.9 - k * 0.28)})`;
        ctx.beginPath();
        ctx.arc(c, c, 205 - k * 26, start, start + 1.1);
        ctx.stroke();
      }
      ctx.lineCap = "butt";
    }

    ctx.beginPath();
    for (let i = 0; i <= 120; i += 1) {
      const angle = (i / 120) * Math.PI * 2;
      const wave = Math.sin(angle * 6 + t * 5) * 0.5 + Math.sin(angle * 11 - t * 7) * 0.35 + Math.sin(angle * 3 + t * 2) * 0.3;
      const r = 150 + 5 * Math.sin(t * 1.4) * L.idle + wave * 40 * a * L.speaking + 8 * L.listening * Math.sin(angle * 4 + t * 3);
      const x = c + Math.cos(angle) * r;
      const y = c + Math.sin(angle) * r;
      if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    }
    ctx.closePath();
    ctx.fillStyle = `rgba(29,90,134,${0.3 * live})`;
    ctx.fill();
    ctx.strokeStyle = `rgba(${SKY},${live})`;
    ctx.lineWidth = 6;
    ctx.stroke();

    glow(ctx, c, c, 80 + 40 * a * L.speaking, (0.5 + 0.3 * L.listening) * live);
    ctx.fillStyle = "#0B1620";
    ctx.beginPath();
    ctx.arc(c, c, 38, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = `rgba(${PALE},${live})`;
    ctx.lineWidth = 6;
    ctx.stroke();
    ctx.fillStyle = `rgba(232,245,253,${live})`;
    ctx.beginPath();
    ctx.arc(c, c, 13 + 8 * a * L.speaking + 5 * L.listening, 0, Math.PI * 2);
    ctx.fill();
  }

  function frame(now) {
    view.raf = 0;
    if (!view.canvas || !view.canvas.isConnected) return;
    let mode = view.readMode();
    if (!LABELS[mode]) mode = "idle";
    if (mode !== view.mode) {
      view.mode = mode;
      view.canvas.setAttribute("aria-label", LABELS[mode]);
      view.canvas.dataset.mode = mode;
    }
    const still = reduced();
    const busy = mode !== "idle" && mode !== "off";
    // About 30 frames a second when nothing is happening, full speed otherwise.
    if (!still && !busy && now - view.drawnAt < 33) { schedule(); return; }
    const t = still ? 1.2 : now / 1000;
    const dt = still ? 1 : Math.min(0.05, (now - view.last) / 1000 || 0);
    view.last = now;
    view.drawnAt = now;
    for (const key of MODES) view.level[key] += ((key === mode ? 1 : 0) - view.level[key]) * Math.min(1, dt * 6);
    const target = mode === "speaking" ? (still ? 0.4 : loudness(t)) : 0;
    view.amp += (target - view.amp) * Math.min(1, dt * 18);
    view.spin += dt * (0.4 + 1.6 * view.level.thinking + 0.5 * view.level.listening);
    const { ctx, canvas } = view;
    ctx.setTransform(canvas.width / 600, 0, 0, canvas.height / 600, 0, 0);
    ctx.clearRect(0, 0, 600, 600);
    paint(ctx, t, view.level, view.amp);
    schedule();
  }

  function schedule() {
    if (view.raf || document.hidden) return;
    if (reduced()) {
      // Still pictures: redraw only when the state changes.
      view.raf = window.setTimeout(() => {
        view.raf = 0;
        const mode = view.readMode();
        if (mode !== view.mode) frame(performance.now()); else schedule();
      }, 200);
      return;
    }
    view.raf = window.requestAnimationFrame(frame);
  }

  function resize() {
    if (!view.canvas) return;
    const box = view.canvas.getBoundingClientRect();
    const size = Math.max(32, Math.round(Math.max(box.width, box.height) * (window.devicePixelRatio || 1)));
    if (view.canvas.width !== size) { view.canvas.width = size; view.canvas.height = size; view.drawnAt = 0; }
    if (reduced()) { view.mode = ""; }
  }

  function restart() {
    if (view.raf) { window.cancelAnimationFrame(view.raf); window.clearTimeout(view.raf); view.raf = 0; }
    view.mode = "";
    resize();
    frame(performance.now());
  }

  return {
    // canvas: the element to draw on. readMode: returns one of the state names above.
    mount(canvas, readMode) {
      view.canvas = canvas;
      view.ctx = canvas.getContext("2d");
      view.readMode = readMode;
      new ResizeObserver(() => { resize(); if (reduced()) restart(); }).observe(canvas);
      document.addEventListener("visibilitychange", () => { if (!document.hidden) restart(); });
      reduceQuery?.addEventListener?.("change", restart);
      restart();
    },
    // Follow the loudness of an answer being played. The audio keeps playing normally if
    // this can't be done (then the ring moves to a made-up rhythm instead).
    async follow(audio) {
      if (!audio || !window.AudioContext) return;
      view.liveAudio = audio;
      if (view.routed.has(audio)) return;
      try {
        if (!view.audioCtx) {
          view.audioCtx = new AudioContext();
          view.analyser = view.audioCtx.createAnalyser();
          view.analyser.fftSize = 1024;
          view.samples = new Float32Array(view.analyser.fftSize);
          view.analyser.connect(view.audioCtx.destination);
        }
        if (view.audioCtx.state !== "running") await view.audioCtx.resume();
        // Only reroute the sound once the audio system is running, or it would go silent.
        if (view.audioCtx.state !== "running" || view.liveAudio !== audio) return;
        view.audioCtx.createMediaElementSource(audio).connect(view.analyser);
        view.routed.add(audio);
      } catch (error) {
        // Measuring is optional; playback is not affected.
      }
    },
    modes: MODES,
  };
})();
