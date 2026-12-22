// The engine's face. With a portrait chosen in Settings it brings that picture to life
// (breathing, blinks, a mouth that opens with the voice, light that rises and pulses);
// without one it draws the "Holo sentinel": a faceless holographic head and shoulders of
// scan lines, with eye lights and a mouth light that follows the voice. It shows one of
// five states, which the app reads every frame:
//   off       engine stopped (dim, still)
//   idle      ready (slow breathing)
//   listening microphone open (ticks draw in, core brightens)
//   thinking  working on an answer (arcs sweep round)
//   speaking  reading an answer out (the mouth light follows the real voice)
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
    pic: null, voice: null, audioCtx: null, analyser: null, samples: null, routed: new WeakSet(), liveAudio: null,
  };
  const reduceQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  const reduced = () => Boolean(reduceQuery && reduceQuery.matches);

  // The sound of the answer being played: loudness 0..1 and how its energy splits between
  // low (open vowels), middle (ee) and high (s, t, f) frequencies. Read from the real audio
  // when it could be connected; otherwise a made-up talking rhythm (Windows voices can't
  // be measured).
  function voiceNow(t) {
    if (view.analyser && view.liveAudio && view.routed.has(view.liveAudio) && !view.liveAudio.paused && !view.liveAudio.ended) {
      view.analyser.getFloatTimeDomainData(view.samples);
      let sum = 0;
      for (let i = 0; i < view.samples.length; i += 1) sum += view.samples[i] * view.samples[i];
      view.analyser.getByteFrequencyData(view.bins);
      const hz = view.audioCtx.sampleRate / view.analyser.fftSize;
      const band = (from, to) => { let e = 0; for (let i = Math.floor(from / hz); i < Math.min(view.bins.length, Math.ceil(to / hz)); i += 1) e += view.bins[i]; return e; };
      return { amp: Math.min(1, Math.sqrt(sum / view.samples.length) * 5), low: band(250, 1000), mid: band(1000, 2800), high: band(3500, 9000) };
    }
    const syllables = Math.max(0, Math.sin(t * 9.5) * 0.6 + Math.sin(t * 3.1) * 0.5 + Math.sin(t * 17) * 0.15);
    const pick = Math.abs(Math.sin(Math.floor(t * 3.02) * 12.9898) * 43758.5453) % 1;
    const shape = pick < 0.35 ? [1, 0.3, 0.1] : pick < 0.6 ? [0.35, 1, 0.2] : pick < 0.8 ? [1.4, 0.1, 0.05] : [0.3, 0.4, 1];
    return { amp: Math.min(1, syllables * 0.8), low: shape[0], mid: shape[1], high: shape[2] };
  }
  const loudness = (t) => voiceNow(t).amp;

  function glow(ctx, x, y, r, alpha) {
    const gradient = ctx.createRadialGradient(x, y, 0, x, y, r);
    gradient.addColorStop(0, `rgba(${SKY},${alpha})`);
    gradient.addColorStop(1, `rgba(${SKY},0)`);
    ctx.fillStyle = gradient;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }

  // Draws one frame on a 600 x 600 grid; the canvas is scaled to fit. The "Holo
  // sentinel": a calm, faceless holographic head and shoulders made of scan lines, with
  // two eye lights and a mouth light that opens with the voice.
  const BUST = (() => {
    const shape = new Path2D();
    shape.moveTo(110, 620); shape.bezierCurveTo(120, 490, 200, 460, 255, 445); shape.lineTo(262, 400);
    shape.bezierCurveTo(200, 370, 195, 290, 205, 235); shape.bezierCurveTo(215, 160, 260, 130, 300, 130);
    shape.bezierCurveTo(340, 130, 385, 160, 395, 235); shape.bezierCurveTo(405, 290, 400, 370, 338, 400);
    shape.lineTo(345, 445); shape.bezierCurveTo(400, 460, 480, 490, 490, 620); shape.closePath();
    return shape;
  })();
  function paint(ctx, t, L, a) {
    const c = 300;
    const live = 1 - L.off * 0.65;
    ctx.save();
    ctx.beginPath();
    ctx.arc(c, c, 300, 0, Math.PI * 2);
    ctx.clip();
    ctx.fillStyle = "#0B1620";
    ctx.fillRect(0, 0, 600, 600);
    glow(ctx, c, 280, 270, (0.1 + 0.12 * L.listening + 0.12 * a * L.speaking) * live);

    // Breathing sway; she tilts toward you to listen and holds still while thinking.
    const tilt = 0.04 * Math.sin(t * 0.8) * (1 - L.thinking) * (1 - L.off) + 0.06 * L.listening;
    ctx.save();
    // Drawn a little larger than the sketch so her head fills the round icon.
    ctx.translate(c, 300); ctx.scale(1.25, 1.25); ctx.translate(-c, -290);
    ctx.translate(c, 350); ctx.rotate(tilt * 0.3); ctx.translate(-c, -350);
    ctx.save();
    ctx.clip(BUST);
    ctx.fillStyle = `rgba(29,90,134,${0.32 * live})`;
    ctx.fillRect(0, 0, 600, 600);
    for (let y = 120; y < 600; y += 8) {
      const shift = Math.sin(y * 0.05 + t * 3) * 6 * L.thinking;
      ctx.fillStyle = `rgba(${SKY},${(0.2 + 0.12 * Math.sin(y * 0.3 - t * 6)) * live})`;
      ctx.fillRect(shift, y, 600, 3);
    }
    // A scan band sweeps down her; brighter while she thinks.
    const band = ((t * 120) % 560) + 80;
    const sweep = ctx.createLinearGradient(0, band - 40, 0, band + 4);
    sweep.addColorStop(0, `rgba(${PALE},0)`);
    sweep.addColorStop(1, `rgba(${PALE},${(0.22 + 0.4 * L.thinking) * live})`);
    ctx.fillStyle = sweep;
    ctx.fillRect(0, band - 40, 600, 44);
    ctx.restore();
    ctx.strokeStyle = `rgba(${PALE},${0.9 * live})`;
    ctx.lineWidth = 6;
    ctx.stroke(BUST);

    // Eye lights: they blink, and glance aside while she thinks.
    const look = L.thinking * Math.sin(t * 2) * 8;
    const blink = (t % 4.3) < 0.12 ? 0.15 : 1;
    ctx.strokeStyle = `rgba(${SKY},${0.5 * live})`;
    ctx.lineWidth = 3;
    ctx.beginPath(); ctx.moveTo(220, 258); ctx.lineTo(380, 258); ctx.stroke();
    for (const ex of [262, 338]) {
      glow(ctx, ex + look, 258, 30, 0.7 * live);
      ctx.fillStyle = `rgba(232,245,253,${live})`;
      ctx.beginPath(); ctx.ellipse(ex + look, 258, 11, 6 * blink, 0, 0, Math.PI * 2); ctx.fill();
    }
    // Mouth light: opens with the voice.
    const open = 2 + 16 * a * L.speaking;
    ctx.fillStyle = `rgba(232,245,253,${(0.5 + 0.5 * L.speaking) * live})`;
    ctx.beginPath(); ctx.ellipse(c, 338, 24 + 5 * a * L.speaking, open / 2 + 1.5, 0, 0, Math.PI * 2); ctx.fill();
    if (a * L.speaking > 0.05) glow(ctx, c, 338, 40 + 30 * a, 0.4 * a * L.speaking * live);
    ctx.restore();

    // Sound rings at her ears while she listens.
    if (L.listening > 0.02) {
      ctx.lineWidth = 4;
      for (const side of [-1, 1]) {
        for (let k = 0; k < 3; k += 1) {
          const ph = (t * 1.2 + k / 3) % 1;
          ctx.strokeStyle = `rgba(${SKY},${L.listening * (1 - ph) * 0.8})`;
          ctx.beginPath();
          ctx.arc(c + side * 112, 270, 20 + ph * 50, side > 0 ? -0.7 : Math.PI - 0.7, side > 0 ? 0.7 : Math.PI + 0.7);
          ctx.stroke();
        }
      }
    }
    // A thin dial edge keeps the round icon shape.
    ctx.strokeStyle = `rgba(${SKY},${0.35 * live})`;
    ctx.lineWidth = 6;
    ctx.beginPath(); ctx.arc(c, c, 296, 0, Math.PI * 2); ctx.stroke();
    ctx.restore();
  }


  // ---- Picture mode: the user's own portrait, brought to life in 2D ----
  // Where the face is, as fractions of the picture's width and height. These fit a
  // centred head-and-shoulders portrait looking straight ahead.
  const FACE = {
    eyes: [{ x: 0.440, y: 0.336, rx: 0.033, ry: 0.0125 }, { x: 0.5885, y: 0.330, rx: 0.036, ry: 0.0125 }],
    mouth: { x: 0.526, y: 0.4872, hw: 0.07 }, chin: 0.562,
    faceCrop: { x: 0.515, y: 0.40, size: 0.5 }, bustCrop: { x: 0.515, y: 0.45, size: 0.74 },
    pivot: { x: 0.5, y: 0.62 }, ear: { x: 0.71, y: 0.36 },
  };
  const WORK = 768;

  function loadPicture(url) {
    return new Promise((resolve) => {
      if (!url) { resolve(null); return; }
      const image = new Image();
      image.onload = () => {
        const scale = Math.min(1, WORK / Math.max(image.width, image.height));
        const w = Math.round(image.width * scale), h = Math.round(image.height * scale);
        const base = document.createElement("canvas"); base.width = w; base.height = h;
        base.getContext("2d").drawImage(image, 0, 0, w, h);
        // A soft glow copy at quarter size, made once.
        const glowCanvas = document.createElement("canvas"); glowCanvas.width = Math.round(w / 4); glowCanvas.height = Math.round(h / 4);
        const g = glowCanvas.getContext("2d"); g.filter = "blur(3px)"; g.drawImage(base, 0, 0, glowCanvas.width, glowCanvas.height);
        resolve({ base, glow: glowCanvas, w, h });
      };
      image.onerror = () => resolve(null);
      image.src = url;
    });
  }

  function mouthWarp(ctx, pic, open) {
    const W = pic.w, H = pic.h, m = FACE.mouth;
    const mx = m.x * W, my = m.y * H, hw = m.hw * W, chin = FACE.chin * H;
    const jaw = hw * 1.7, neck = 0.07 * H, up = 0.03 * H, lift = 0.22;
    // The inside of the mouth: dark, slightly blue, lens shaped.
    const top = my - open * lift, bottom = my + open;
    const inner = ctx.createLinearGradient(0, top, 0, bottom);
    inner.addColorStop(0, "rgba(4,10,26,1)"); inner.addColorStop(1, "rgba(14,36,72,1)");
    ctx.fillStyle = inner;
    ctx.beginPath();
    ctx.moveTo(mx - hw, my);
    ctx.quadraticCurveTo(mx, top - open * 0.25, mx + hw, my);
    ctx.quadraticCurveTo(mx, bottom + open * 0.35, mx - hw, my);
    ctx.fill();
    if (open > 3) {
      ctx.fillStyle = `rgba(190,220,245,${Math.min(0.35, open / 40)})`;
      ctx.beginPath(); ctx.ellipse(mx, top + open * 0.16, hw * 0.5, open * 0.11, 0, 0, Math.PI * 2); ctx.fill();
    }
    // The lower lip and chin drop together (the jaw opens), the neck below takes up the
    // slack; the upper lip lifts a little. Drawn in thin columns so the corners stay put.
    const step = 2;
    for (let x = Math.floor(mx - jaw); x < mx + jaw; x += step) {
      const c = x + step / 2 - mx;
      const lipShape = Math.max(0, 1 - (c / hw) ** 2);
      const jawShape = Math.max(0, 1 - (c / jaw) ** 2);
      const lips = open * Math.pow(lipShape, 0.6);
      const drop = Math.max(lips, open * 0.85 * Math.pow(jawShape, 1.4));
      if (drop < 0.2) continue;
      const startY = lipShape > 0 ? my : my + (1 - jawShape) * 0.04 * H;
      ctx.drawImage(pic.base, x, startY, step, chin - startY, x, startY + drop, step, chin - startY);
      ctx.drawImage(pic.base, x, chin, step, neck, x, chin + drop, step, neck - drop);
      if (lips > 0.2) ctx.drawImage(pic.base, x, my - up, step, up, x, my - up, step, up - lips * lift);
    }
  }

  function blinkLids(ctx, pic, shut) {
    const W = pic.w, H = pic.h;
    for (const e of FACE.eyes) {
      const cx = e.x * W, cy = e.y * H, rx = e.rx * W, ry = e.ry * H;
      const top = cy - ry * 1.6, cover = ry * 3.2, band = ry * 1.4;
      ctx.save();
      ctx.beginPath(); ctx.ellipse(cx, cy - ry * 0.2, rx * 1.15, ry * 2.3, 0, 0, Math.PI * 2); ctx.clip();
      ctx.drawImage(pic.base, cx - rx * 1.2, top - band, rx * 2.4, band, cx - rx * 1.2, top - band, rx * 2.4, band + cover * shut);
      ctx.restore();
      ctx.strokeStyle = `rgba(6,14,28,${0.75 * shut})`; ctx.lineWidth = Math.max(1, ry * 0.45); ctx.lineCap = "round";
      ctx.beginPath(); ctx.moveTo(cx - rx, cy); ctx.quadraticCurveTo(cx, top + cover * shut + ry * 0.2, cx + rx, cy - ry * 0.3); ctx.stroke();
    }
  }

  function paintPhoto(ctx, size, small, t, L, a) {
    const pic = view.pic, W = pic.w, H = pic.h;
    const crop = small ? FACE.faceCrop : FACE.bustCrop;
    const side = crop.size * Math.min(W, H);
    const live = 1 - L.off * 0.6;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = "#060B16"; ctx.fillRect(0, 0, size, size);
    const k = size / side;
    ctx.setTransform(k, 0, 0, k, -(crop.x * W - side / 2) * k, -(crop.y * H - side / 2) * k);
    // Head and shoulders move a little: breathing, a tilt to listen, nods while talking.
    const px = FACE.pivot.x * W, py = FACE.pivot.y * H;
    const tilt = 0.012 * Math.sin(t * 0.5) * L.idle + 0.04 * L.listening - 0.015 * L.thinking + 0.01 * Math.sin(t * 4) * a * L.speaking;
    const lift = Math.sin(t * 1.3) * 0.0025 * H - 0.004 * H * a * L.speaking * Math.max(0, Math.sin(t * 4.2));
    ctx.translate(px, py + lift); ctx.rotate(tilt); ctx.translate(-px, -py);
    ctx.drawImage(pic.base, 0, 0);
    const open = a * L.speaking * 0.028 * H;
    if (open > 0.3) mouthWarp(ctx, pic, open);
    const blinkPhase = t % 4.7;
    const shut = blinkPhase < 0.16 ? Math.sin((blinkPhase / 0.16) * Math.PI) : 0;
    if (shut > 0.03) blinkLids(ctx, pic, shut);
    overlays(ctx, pic, size, t, L, a, live);
    if (L.off > 0.02) { ctx.fillStyle = `rgba(6,11,22,${0.55 * L.off})`; ctx.fillRect(0, 0, size, size); }
  }

  function overlays(ctx, pic, size, t, L, a, live) {
    const W = pic.w, H = pic.h;
    // Light: a glow that rises while listening, swells with the voice and pulses while thinking.
    ctx.globalCompositeOperation = "lighter";
    ctx.globalAlpha = Math.min(0.9, (0.12 + 0.25 * L.listening + 0.22 * a * L.speaking + L.thinking * (0.2 + 0.15 * Math.sin(t * 5))) * live);
    ctx.drawImage(pic.glow, 0, 0, W, H);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    if (L.listening > 0.02) {
      const ex = FACE.ear.x * W, ey = FACE.ear.y * H;
      for (let i = 0; i < 3; i += 1) {
        const ph = (t * 1.1 + i / 3) % 1;
        ctx.strokeStyle = `rgba(${SKY},${L.listening * (1 - ph) * 0.8})`; ctx.lineWidth = 0.006 * W;
        ctx.beginPath(); ctx.arc(ex, ey, 0.03 * W + ph * 0.07 * W, -0.7, 0.7); ctx.stroke();
      }
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    // Projector lines and a slow scan band over everything.
    ctx.fillStyle = "rgba(4,10,20,0.18)";
    const gap = Math.max(3, Math.round(size / 160));
    for (let y = 0; y < size; y += gap) ctx.fillRect(0, y, size, 1);
    const band = ((t * 0.12) % 1) * size * 1.3 - size * 0.15;
    const sweep = ctx.createLinearGradient(0, band - size * 0.08, 0, band);
    sweep.addColorStop(0, `rgba(${SKY},0)`); sweep.addColorStop(1, `rgba(${SKY},${0.07 * live})`);
    ctx.fillStyle = sweep; ctx.fillRect(0, band - size * 0.08, size, size * 0.08);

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
    const heard = mode === "speaking" ? (still ? { amp: 0.4, low: 1, mid: 0.3, high: 0.1 } : voiceNow(t)) : null;
    const target = heard ? heard.amp : 0;
    view.amp += (target - view.amp) * Math.min(1, dt * 18);
    view.spin += dt * (0.4 + 1.6 * view.level.thinking + 0.5 * view.level.listening);
    const { ctx, canvas } = view;
    if (view.pic) {
      paintPhoto(ctx, canvas.width, canvas.getBoundingClientRect().width < 100, t, view.level, view.amp);
    } else {
      ctx.setTransform(canvas.width / 600, 0, 0, canvas.height / 600, 0, 0);
      ctx.clearRect(0, 0, 600, 600);
      paint(ctx, t, view.level, view.amp);
    }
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
    // this can't be done (then the mouth light moves to a made-up rhythm instead).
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
          view.bins = new Uint8Array(view.analyser.frequencyBinCount);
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
    // Use a portrait (a data: URL) instead of the sentinel; null goes back to the sentinel.
    async setPicture(url) {
      view.pic = await loadPicture(url);
      if (view.canvas) restart();
      return Boolean(view.pic);
    },
    // A one-off expression (pleased, concerned...). Sam's live face takes it from here.
    react(name) { if (typeof AxiomSam !== "undefined") AxiomSam.react(name); },
    modes: MODES,
  };
})();
