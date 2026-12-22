// The engine's face. With a portrait chosen in Settings it brings that picture to life
// (breathing, blinks, a mouth that opens with the voice, light that rises and pulses);
// without one it draws the "Particle swarm": hundreds of small lights holding a sphere,
// which ripple with the voice. While Sam's face is waking up, ones and zeros stream
// across it until she appears. It shows one of five states, which the app reads every frame:
//   off       engine stopped (dim, still)
//   idle      ready (slow breathing)
//   listening microphone open (the sphere tightens)
//   thinking  working on an answer (it spins faster)
//   speaking  reading an answer out (the lights ripple with the real voice)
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
    amp: 0, raf: 0, last: 0, drawnAt: 0, mode: "off", spin: 0, waking: 0,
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

  // Ones and zeros streaming down, drawn while Sam is waking up (here and over her face
  // in the Sam panel) until she appears. Columns fall at their own speeds; the digit at
  // the front of each column is brightest. alpha fades the whole effect in or out.
  function binary(ctx, w, h, t, alpha, across = 18) {
    if (alpha <= 0.01) return;
    const cell = Math.max(8, Math.round(w / across));
    const cols = Math.ceil(w / cell), rows = Math.ceil(h / cell) + 1;
    ctx.save();
    ctx.font = `600 ${Math.round(cell * 0.9)}px "IBM Plex Mono", ui-monospace, monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    for (let col = 0; col < cols; col += 1) {
      const seed = Math.abs(Math.sin(col * 12.9898) * 43758.5453) % 1;
      const speed = 4 + seed * 7;                       // rows per second
      const length = 6 + Math.floor(seed * 10);         // digits in the trail
      const span = rows + length;
      const head = (t * speed + seed * span) % span;
      for (let k = 0; k < length; k += 1) {
        const row = Math.floor(head) - k;
        if (row < 0 || row >= rows) continue;
        const fade = 1 - k / length;
        const digit = Math.abs(Math.sin((col + 1) * 78.233 + row * 37.719 + Math.floor(t * 6 + seed * 9) * 3.1)) % 1 < 0.5 ? "0" : "1";
        ctx.fillStyle = k === 0 ? `rgba(232,245,253,${alpha})` : `rgba(${SKY},${alpha * fade * 0.85})`;
        ctx.fillText(digit, col * cell + cell / 2, row * cell);
      }
    }
    ctx.restore();
  }

  // Draws one frame on a 600 x 600 grid; the canvas is scaled to fit. The "Particle
  // swarm": hundreds of small lights holding a sphere. It breathes when idle, tightens up
  // to listen, spins faster to think and ripples outward with each word.
  const SWARM = (() => {
    const golden = Math.PI * (3 - Math.sqrt(5));
    const out = [];
    for (let i = 0; i < 420; i += 1) {
      const y = 1 - (i / 419) * 2, r = Math.sqrt(1 - y * y), angle = golden * i;
      const seed = Math.abs(Math.sin(i * 91.7) * 43758.5453) % 1;
      out.push({ b: [Math.cos(angle) * r, y, Math.sin(angle) * r], p: seed * 6.283, s: 0.6 + ((seed * 7) % 1) * 0.8 });
    }
    return out;
  })();
  function project(p, ry, rx) {
    let [x, y, z] = p;
    const c = Math.cos(ry), s = Math.sin(ry);
    [x, z] = [x * c - z * s, x * s + z * c];
    const c2 = Math.cos(rx), s2 = Math.sin(rx);
    [y, z] = [y * c2 - z * s2, y * s2 + z * c2];
    return [x, y, z];
  }
  function paint(ctx, t, L, a, waking) {
    const c = 300;
    const live = 1 - L.off * 0.65;
    ctx.save();
    ctx.beginPath();
    ctx.arc(c, c, 300, 0, Math.PI * 2);
    ctx.clip();
    ctx.fillStyle = "#0B1620";
    ctx.fillRect(0, 0, 600, 600);
    const shown = Math.min(1, (1 - waking) * 2.5);
    if (waking < 0.995) {
      ctx.globalAlpha = Math.max(shown, 0.6);
      glow(ctx, c, c, 260, (0.08 + 0.1 * L.listening + 0.15 * a * L.speaking) * live);
      ctx.globalCompositeOperation = "lighter";
      const R = 190 - 34 * L.listening;
      const tiltX = 0.3 + 0.4 * Math.sin(t * 0.3) * (1 - L.off);
      // Coming out of waking up, each light starts as a falling digit and flies to its
      // place on the sphere (eased), so the ones and zeros gather into her.
      const fly = waking > 0.01 ? 1 - Math.pow(waking, 2) : 1;
      if (fly < 1) {
        ctx.font = '600 30px "IBM Plex Mono", ui-monospace, monospace';
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
      }
      for (const q of SWARM) {
        const p = project(q.b, view.spin * q.s, tiltX);
        const n = Math.sin(q.p + t * 2) * 0.06 * L.idle + Math.sin(q.p * 3 + t * 9) * 0.22 * a * L.speaking + Math.sin(q.p + t * 4) * 0.12 * L.thinking;
        const k = R * (1 + n * (1 - L.off));
        const z = (p[2] + 1) / 2;
        let x = c + p[0] * k, y = c + p[1] * k;
        const color = `${Math.round(124 + 100 * z)},${Math.round(195 + 50 * z)},247`;
        if (fly < 1) {
          const sx = 40 + (q.p / 6.283) * 520, sy = ((q.s * 997 + t * 120) % 640) - 20;
          x = sx + (x - sx) * fly; y = sy + (y - sy) * fly;
          if (fly < 0.85) {
            ctx.fillStyle = `rgba(${color},${0.9 * live})`;
            ctx.fillText(q.s > 1 ? "1" : "0", x, y);
            continue;
          }
        }
        ctx.fillStyle = `rgba(${color},${(0.4 + 0.6 * z) * live})`;
        ctx.beginPath();
        ctx.arc(x, y, 3 + 3.5 * z, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalCompositeOperation = "source-over";
      glow(ctx, c, c, 60 + 50 * a * L.speaking, 0.55 * live);
      ctx.globalAlpha = 1;
    }
    binary(ctx, 600, 600, t, Math.min(1, waking * 1.6 - 0.6), 9);  // bigger digits: the icon is small
    // A thin edge keeps the round icon shape.
    ctx.strokeStyle = `rgba(${SKY},${0.3 * live})`;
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
    const wakingNow = typeof AxiomSam !== "undefined" && AxiomSam.waking();
    const busy = (mode !== "idle" && mode !== "off") || wakingNow || view.waking > 0.01;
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
    view.waking += ((wakingNow ? 1 : 0) - view.waking) * Math.min(1, dt * 3);
    const { ctx, canvas } = view;
    if (view.pic) {
      paintPhoto(ctx, canvas.width, canvas.getBoundingClientRect().width < 100, t, view.level, view.amp);
    } else {
      ctx.setTransform(canvas.width / 600, 0, 0, canvas.height / 600, 0, 0);
      ctx.clearRect(0, 0, 600, 600);
      paint(ctx, t, view.level, view.amp, still ? 0 : view.waking);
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
    // this can't be done (then the swarm moves to a made-up rhythm instead).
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
    // Use a portrait (a data: URL) instead of the swarm; null goes back to the swarm.
    async setPicture(url) {
      view.pic = await loadPicture(url);
      if (view.canvas) restart();
      return Boolean(view.pic);
    },
    // A one-off expression (pleased, concerned...). Sam's live face takes it from here.
    react(name) { if (typeof AxiomSam !== "undefined") AxiomSam.react(name); },
    modes: MODES,
    binary,
  };
})();
