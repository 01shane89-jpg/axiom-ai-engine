// Sam's live face. The face runtime on this computer (picked in Settings > Avatar) turns
// her speech into video frames; this script shows them in time with the sound.
//
// Every reply is one "face session" with its own timeline of frames at 25 per second.
// Each spoken piece is padded to whole frames by the server, which says where on that
// timeline the piece starts (X-Face-Start). While a piece plays, the frame shown is
// start + floor(currentTime * 25). Frames are only the part of the picture that moves
// (the box); they are drawn over her still picture.
"use strict";

const AxiomSam = (() => {
  const FPS = 25;
  const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
  const $ = (id) => document.getElementById(id);
  const view = {
    enabled: false, hidden: false, state: "off", error: "", box: null, size: null,
    still: null, idle: [], frames: new Map(), session: "", after: -1, done: false, polling: false,
    audio: null, start: 0, lastShown: null, raf: 0, clockAt: 0, mode: "idle", canvases: [], seq: 0,
    starting: null, source: "idle", fadeFrom: null, fadeAt: 0,
    // For checking smoothness: frames drawn while she talks, and how many of those had
    // to repeat an older frame because the right one had not arrived yet.
    stats: { speaking: 0, held: 0, worstLag: 0, stalls: 0, stalledMs: 0 },
    stalled: null,  // { audio, since } while her voice waits for her face to catch up
    body: false, figure: null,  // full body shown instead of the live face, and its picture
    clips: {}, pose: "stand", clip: "",  // full-body clip URLs by name, resting pose, clip showing
  };
  const FADE_MS = 220;
  const REVEAL_MS = 2400;  // the ones and zeros gather into her face, then turn into her

  async function call(method, path, body) {
    const response = await fetch(path, { method, headers: { "X-Axiom-Token": TOKEN, ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error || `Request failed (${response.status})`);
    }
    return response;
  }

  async function decode(bytes) {
    return createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
  }

  // ---- loading ------------------------------------------------------------------
  async function refresh() {
    let status;
    try { status = await (await call("GET", "/api/face/status")).json(); } catch (error) { return; }
    view.enabled = Boolean(status.enabled);
    document.body.classList.toggle("sam-on", view.enabled && !view.hidden);
    $("sam-show").hidden = !(view.enabled && view.hidden);
    if (!view.enabled) { setState("off", ""); return; }
    // Turned off from her panel: leave the graphics card free until turned on again.
    if (view.hidden) { setState("off", ""); return; }
    if (status.state === "off" || (status.state === "error" && !view.starting)) {
      if (status.state === "error") setState("error", status.error);
      if (status.state === "off") await start();
      return;
    }
    if (status.state === "loading") { setState("loading", ""); setTimeout(refresh, 1500); return; }
    if (status.state === "ready" && view.state !== "ready") await load(status);
  }

  async function start() {
    if (view.starting) return view.starting;
    setState("loading", "");
    view.starting = call("POST", "/api/face/start").then(() => {
      view.starting = null;
      // Turned off while she was starting: stop her again.
      if (view.hidden) return call("POST", "/api/face/stop").catch(() => {});
      setTimeout(refresh, 1500);
    })
      .catch((error) => { view.starting = null; setState("error", error.message); });
    return view.starting;
  }

  async function load(status) {
    try {
      view.box = status.box; view.size = status.size;
      view.still = await decode(await (await call("GET", "/api/face/still")).arrayBuffer());
      const packed = new DataView(await (await call("GET", "/api/face/idle")).arrayBuffer());
      const idle = [];
      for (let at = 0; at + 4 <= packed.byteLength;) {
        const length = packed.getUint32(at, true);
        idle.push(decode(new Uint8Array(packed.buffer, at + 4, length)));
        at += 4 + length;
      }
      view.idle = await Promise.all(idle);
      for (const canvas of view.canvases) { canvas.width = view.size[0]; canvas.height = view.size[1]; delete canvas.dataset.base; }
      view.readyAt = performance.now();
      view.faceCells = null;
      setState("ready", "");
      loop();
    } catch (error) { setState("error", error.message); }
  }

  function setState(state, error) {
    if (state === "loading" && view.state !== "loading") { view.readyAt = 0; loop(); }
    if (state === "off" || state === "error") for (const rain of document.querySelectorAll("canvas[data-sam-rain]")) rain.hidden = true;
    view.state = state;
    view.error = error;
    const words = { off: "Face off", loading: "Waking up…", ready: "Ready", error: "Face unavailable" };
    for (const node of document.querySelectorAll("[data-sam-state]")) {
      node.textContent = view.mode === "speaking" && state === "ready" ? "● Speaking" : words[state] || state;
      node.dataset.samState = state;
      node.title = error || "";
    }
  }

  // ---- one reply ------------------------------------------------------------------
  function live() { return view.enabled && !view.hidden && view.state === "ready"; }

  async function beginReply() {
    if (!live()) return null;
    try {
      const { session } = await (await call("POST", "/api/face/begin")).json();
      view.session = session; view.frames.clear(); view.after = -1; view.done = false; view.seq = 0; view.planned = 0;
      poll(session);
      return session;
    } catch (error) { return null; }
  }

  // The face part of a speech request, in the order the pieces will be played.
  function nextPiece(session) {
    if (!session || session !== view.session) return null;
    const seq = view.seq; view.seq += 1;
    return { session, seq };
  }

  // Call as soon as the last piece of sound has been asked for: her face holds back the
  // end of a reply until it knows nothing follows. Safe to call more than once.
  // How well voice and face kept together in this reply, for the face-sync log.
  function report(session) {
    const stats = { ...view.stats };
    view.stats = { speaking: 0, held: 0, worstLag: 0, stalls: 0, stalledMs: 0 };
    if (stats.speaking) call("POST", "/api/face/report", { session, ...stats, stalledMs: Math.round(stats.stalledMs) }).catch(() => {});
  }

  function endReply(session) {
    if (!session || session !== view.session || view.ended === session) return;
    view.ended = session;
    call("POST", "/api/face/end", { session, pieces: view.seq }).catch(() => {});
  }

  function cancel() {
    const session = view.session;
    if (session) report(session);
    view.stalled = null;
    view.session = ""; view.audio = null; view.frames.clear();
    setMode("idle");
    caption("", "");
    if (session) call("POST", "/api/face/cancel", { session }).catch(() => {});
  }

  async function poll(session) {
    if (view.polling) return;
    view.polling = true;
    try {
      while (session === view.session && !view.done) {
        const response = await call("GET", `/api/face/frames?session=${session}&after=${view.after}`);
        const data = new DataView(await response.arrayBuffer());
        const decoded = [];
        for (let at = 0; at + 8 <= data.byteLength;) {
          const index = data.getUint32(at, true), length = data.getUint32(at + 4, true);
          decoded.push(decode(new Uint8Array(data.buffer, at + 8, length)).then((bitmap) => [index, bitmap]));
          view.after = Math.max(view.after, index);
          at += 8 + length;
        }
        for (const [index, bitmap] of await Promise.all(decoded)) if (session === view.session) view.frames.set(index, bitmap);
        view.done = response.headers.get("X-Face-Done") === "1";
        view.planned = Number(response.headers.get("X-Face-Planned")) || 0;
        if (!decoded.length) await new Promise((resolve) => setTimeout(resolve, 80));
      }
    } catch (error) { /* the voice keeps playing; she holds her last frame */ }
    finally { view.polling = false; }
  }

  // Before a piece plays: wait (briefly) until her first frames for it are ready, so the
  // sound never starts ahead of her mouth.
  async function ready(faceStart, waitMs = 2000) {
    if (faceStart == null || !view.session) return;
    const until = performance.now() + waitMs;
    while (view.session && !view.done && view.after < faceStart + CAUGHT_UP && performance.now() < until) await new Promise((resolve) => setTimeout(resolve, 40));
  }

  function follow(audio, faceStart) {
    if (faceStart == null || !view.session) return;
    view.audio = audio; view.start = faceStart;
    setMode("speaking");
    audio.addEventListener("ended", () => { if (view.audio === audio) { view.audio = null; } });
  }

  function setMode(mode) {
    view.mode = mode;
    document.body.classList.toggle("sam-speaking", mode === "speaking");
    setState(view.state, view.error);
  }

  // ---- drawing --------------------------------------------------------------------
  // Keep her voice and face together: if the face falls behind the sound (the graphics
  // card is busy, e.g. while the chat model is still writing), pause the voice for a
  // moment and go on once a little video is ready again, rather than let the lips drift.
  const BEHIND = 3, CAUGHT_UP = 20;  // frames: pause when 3 behind, go on with 0.8 s ready
  // Her face holds back about 3 s of video until it hears more sound (or the end of the
  // reply). Near the end of the sound sent so far, a missing frame means "waiting for the
  // next sentence", not "slow": pausing the voice then would wait forever. And never hold
  // her voice longer than MAX_STALL_MS, whatever the reason.
  const HOLD_BACK = 80, MAX_STALL_MS = 2500;
  function waitingForSound(index) {
    return view.ended !== view.session && index + HOLD_BACK > view.planned;
  }
  function newestAt(index) {
    for (let i = index; i >= Math.max(0, index - 40); i -= 1) if (view.frames.has(i)) return i;
    return -1;
  }
  // Her live face is on screen: in her panel (not switched to full body) or on the stage.
  function faceShown() { return !view.body || view.mouthOn || document.body.classList.contains("stage-on"); }

  // ---- her live lips in full body ------------------------------------------------
  // The full-body clips are made once, so their mouths don't follow her words. Where we
  // know where her mouth is (mouths.json, made with the clips: per clip frame, and on her
  // live face's still), the mouth area of her live face is drawn over the clip, scaled,
  // turned with her head and feathered at the edges. Her voice then waits for her face
  // as it does in the close-up. Without a track for what is showing, nothing is drawn.
  let mouths = null;
  async function loadMouths() {
    try { mouths = (await (await call("GET", "/api/avatar/mouths")).json()).mouths || null; } catch (error) { mouths = null; }
  }
  const feather = document.createElement("canvas");
  // The clip layer showing view.file (during a cross-fade the old clip is still "on").
  function clipShown() {
    const video = document.querySelector("video[data-sam-clip].on");
    return video && video.videoWidth && view.file && video.src === view.clips[view.file] ? video : null;
  }
  function mouthTarget() {
    const video = clipShown();
    if (video && mouths?.clips?.[view.file]) {
      const track = mouths.clips[view.file];
      const index = Math.min(track.frames.length - 1, Math.max(0, Math.floor(video.currentTime * track.fps)));
      return { at: track.frames[index], gain: track.gain, element: video, width: video.videoWidth, height: video.videoHeight };
    }
    const figure = document.querySelector(".sam-figure");
    const img = document.querySelector("img[data-sam-figure]");
    if (figure && !figure.classList.contains("clips") && img?.naturalWidth && mouths?.fullbody) {
      return { at: mouths.fullbody, element: img, width: img.naturalWidth, height: img.naturalHeight };
    }
    return null;
  }
  // Solid and faded reach of the lip patch, in mouth widths: up stays below her nose (0.22 at the lowest).
  const PATCH = { side: 0.92, up: 0.40, down: 0.68, solidSide: 0.66, solidUp: 0.24, solidDown: 0.50 };
  // With the clip's nose height per frame (5th number of a track frame, in mouth widths),
  // the patch stops just under her nose in that frame instead: gone 0.02 below it, solid
  // to 0.07 below that, never higher than the fixed reach. Her nose then stays clean even
  // when she nods, without letting the clip's own smile show at a fixed lower height.
  const NOSE_GAP = 0.02, NOSE_FADE = 0.07;
  function reachUp(nose) {
    if (!(nose > 0)) return { up: PATCH.up, solidUp: PATCH.solidUp };
    const up = Math.max(0.12, Math.min(PATCH.up, nose - NOSE_GAP));
    return { up, solidUp: Math.max(0.05, Math.min(PATCH.solidUp, up - NOSE_FADE)) };
  }
  const mask = { canvas: null, key: "" };
  // Alpha mask: solid inside the inner half-ellipses, smooth fade to zero at the outer ones.
  // Built once per size and reach (in steps of 0.01 mouth width).
  function patchMask(w, h, reach) {
    const key = `${w}x${h}:${reach.up.toFixed(2)}:${reach.solidUp.toFixed(2)}`;
    if (mask.canvas && mask.key === key) return mask.canvas;
    const canvas = mask.canvas || document.createElement("canvas");
    canvas.width = w; canvas.height = h;
    const ctx = canvas.getContext("2d"), image = ctx.createImageData(w, h), data = image.data;
    const unit = w / (PATCH.side * 2), cx = w / 2, cy = unit * PATCH.up;
    for (let j = 0; j < h; j += 1) {
      const dy = (j + 0.5 - cy) / unit, above = dy < 0;
      const inY = above ? reach.solidUp : PATCH.solidDown, outY = above ? reach.up : PATCH.down;
      for (let i = 0; i < w; i += 1) {
        const dx = (i + 0.5 - cx) / unit;
        const dIn = Math.hypot(dx / PATCH.solidSide, dy / inY), dOut = Math.hypot(dx / PATCH.side, dy / outY);
        let a = 1;
        if (dOut >= 1) a = 0;
        else if (dIn > 1) {
          const t = (1 - 1 / dIn) / (1 / dOut - 1 / dIn);
          a = 1 - t * t * (3 - 2 * t);
        }
        data[(j * w + i) * 4 + 3] = Math.round(a * 255);
      }
    }
    ctx.putImageData(image, 0, 0);
    Object.assign(mask, { canvas, key });
    return canvas;
  }
  function drawMouth() {
    const canvas = document.querySelector("canvas[data-sam-mouth]");
    if (!canvas) return;
    const target = view.state === "ready" && view.lastShown && view.box && mouths?.head ? mouthTarget() : null;
    view.mouthOn = Boolean(target);
    if (!target) { if (!canvas.hidden) { canvas.hidden = true; canvas.width = canvas.height = 0; } return; }
    canvas.hidden = false;
    const box = canvas.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
    const w = Math.round(box.width * ratio), h = Math.round(box.height * ratio);
    if (!w || !h) return;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    // Where the clip or picture sits on screen (object-fit: contain, top aligned).
    const shown = target.element.getBoundingClientRect();
    const fit = Math.min(shown.width / target.width, shown.height / target.height);
    const left = shown.left - box.left + (shown.width - target.width * fit) / 2, top = shown.top - box.top;
    const [cx, cy, mw, angle, nose] = target.at;
    const x = (left + cx * fit) * ratio, y = (top + cy * fit) * ratio, size = mw * fit * ratio;
    if (size < 4) return;
    // The same area on her live face: the frame covers view.box of her still picture.
    const [hx, hy, hw, headAngle = 0] = mouths.head;
    const [x0, y0, x1, y1] = view.box;
    const frame = view.lastShown, sx = frame.width / (x1 - x0), sy = frame.height / (y1 - y0);
    // Patch reach in mouth widths from the mouth centre. It stops above her lips so her nose is kept.
    const { side, up, down } = PATCH;
    const srcW = hw * side * 2, srcH = hw * (up + down);
    const outW = Math.ceil(size * side * 2), outH = Math.ceil(size * (up + down)), mid = (outH * up) / (up + down);
    if (feather.width !== outW || feather.height !== outH) { feather.width = outW; feather.height = outH; }
    const fctx = feather.getContext("2d");
    fctx.globalCompositeOperation = "source-over";
    fctx.clearRect(0, 0, outW, outH);
    try {
      fctx.drawImage(frame, (hx - srcW / 2 - x0) * sx, (hy - hw * up - y0) * sy, srcW * sx, srcH * sy, 0, 0, outW, outH);
    } catch (error) { return; }
    // Per-clip colour match (red, green, blue gains), so the skin around her lips doesn't look grey.
    const gain = target.gain;
    if (gain) {
      const image = fctx.getImageData(0, 0, outW, outH), data = image.data;
      for (let k = 0; k < data.length; k += 4) { data[k] *= gain[0]; data[k + 1] *= gain[1]; data[k + 2] *= gain[2]; }
      fctx.putImageData(image, 0, 0);
    }
    fctx.globalCompositeOperation = "destination-in";
    fctx.drawImage(patchMask(outW, outH, reachUp(nose)), 0, 0);
    ctx.save();
    // Turn by the clip's head roll less the still's own roll, so her lips sit level.
    ctx.translate(x, y); ctx.rotate((((angle || 0) - headAngle) * Math.PI) / 180);
    ctx.drawImage(feather, -outW / 2, -mid);
    ctx.restore();
  }

  function keepInSync() {
    const audio = view.audio;
    if (!audio || !view.session || audio.ended) { view.stalled = null; return; }
    const index = view.start + Math.floor(audio.currentTime * FPS);
    if (view.stalled) {
      if (view.stalled.audio !== audio) { view.stalled = null; return; }
      const enough = view.after >= index + CAUGHT_UP || view.done || waitingForSound(index + CAUGHT_UP);
      if (enough || performance.now() - view.stalled.since > MAX_STALL_MS) {
        // After giving up on a stall, let the voice run a while before pausing again.
        if (!enough) view.noStallUntil = performance.now() + 2000;
        view.stats.stalledMs += performance.now() - view.stalled.since;
        view.stalled = null;
        audio.play().catch(() => {});
      }
      return;
    }
    if (!audio.paused && !document.hidden && faceShown() && view.after < index - BEHIND && !view.done && !waitingForSound(index)
        && performance.now() > (view.noStallUntil || 0)) {
      audio.pause();
      view.stalled = { audio, since: performance.now() };
      view.stats.stalls += 1;
    }
  }

  function current() {
    keepInSync();
    const audio = view.audio;
    if (audio && (!audio.paused || view.stalled) && view.session) {
      const index = view.start + Math.floor(audio.currentTime * FPS);
      const now = performance.now();
      if (now - view.clockAt > 250) {
        view.clockAt = now;
        call("POST", "/api/face/clock", { session: view.session, t: index / FPS }).catch(() => {});
      }
      view.source = "speech";
      view.stats.speaking += 1;
      // The newest frame at or before where the sound is.
      const i = newestAt(index);
      if (i >= 0) {
        if (i !== index) { view.stats.held += 1; view.stats.worstLag = Math.max(view.stats.worstLag, index - i); }
        for (const old of view.frames.keys()) if (old < i - 60) view.frames.delete(old);
        return view.frames.get(i);
      }
      view.stats.held += 1;
      return view.lastShown;
    }
    if (view.session && view.lastShown && !view.done) return view.lastShown;  // between pieces
    if (!view.idle.length) return null;
    view.source = "idle";
    // Idle: play her quiet frames forwards then backwards, so there is no jump.
    const n = view.idle.length, step = Math.floor(performance.now() / (1000 / FPS)) % (2 * n - 2 || 1);
    return view.idle[step < n ? step : 2 * n - 2 - step];
  }

  // While her face is waking up, ones and zeros stream down her panel (a canvas laid over
  // it). When she is ready they gather into her face: each digit stops on its spot and takes
  // the colour of her picture underneath, so her face shows up made of ones and zeros,
  // then the digits turn into the picture one by one. progress: null while waking,
  // 0..1 while she materializes, done after 1.
  function waking() { return view.enabled && !view.hidden && (view.state === "loading" || Boolean(view.starting)); }
  const ACROSS = 44;  // digits across the panel
  function seeded(n) { return Math.abs(Math.sin(n * 12.9898) * 43758.5453) % 1; }
  function drawRain(progress) {
    const rains = document.querySelectorAll("canvas[data-sam-rain]");
    if (!rains.length) return;
    const done = progress !== null && progress >= 1;
    for (const rain of rains) {
      if (done) { if (!rain.hidden) { rain.hidden = true; rain.width = rain.height = 0; } continue; }
      rain.hidden = false;
      if (rain.getClientRects().length === 0) continue;
      const bar = rain.parentElement.querySelector(".sam-bar");
      if (bar) rain.style.height = `${rain.parentElement.clientHeight - bar.offsetHeight}px`;
      const box = rain.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
      const w = Math.round(box.width * ratio), h = Math.round(box.height * ratio);
      if (rain.width !== w || rain.height !== h) { rain.width = w; rain.height = h; rain.dataset.made = ""; }
      const ctx = rain.getContext("2d");
      const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
      const t = calm ? 0 : performance.now() / 1000;
      if (progress === null) {
        ctx.fillStyle = "#050B14";
        ctx.fillRect(0, 0, w, h);
        if (typeof AxiomAvatar !== "undefined") AxiomAvatar.binary(ctx, w, h, t, 1, ACROSS);
        continue;
      }
      if (calm) { rain.hidden = true; continue; }  // reduced motion: she just appears
      materialize(rain, ctx, w, h, progress, t);
    }
  }

  // Her picture as one colour per digit cell, matching how the face canvas shows it
  // (object-fit: cover, top aligned).
  function sampleFace(rain, cell, cols, rows) {
    const face = rain.parentElement.querySelector("canvas[data-sam-face]");
    if (!face || !view.still) return null;
    const ratio = rain.width / rain.getBoundingClientRect().width;
    const fb = face.getBoundingClientRect(), rb = rain.getBoundingClientRect();
    const fx = (fb.left - rb.left) * ratio, fy = (fb.top - rb.top) * ratio, fw = fb.width * ratio, fh = fb.height * ratio;
    const iw = view.still.width, ih = view.still.height, scale = Math.max(fw / iw, fh / ih);
    const ix = fx + (fw - iw * scale) / 2;
    const small = document.createElement("canvas");
    small.width = cols; small.height = rows;
    const sctx = small.getContext("2d");
    sctx.fillStyle = "#050B14";
    sctx.fillRect(0, 0, cols, rows);
    sctx.drawImage(view.still, ix / cell, fy / cell, (iw * scale) / cell, (ih * scale) / cell);
    // Darken towards the bottom of the face box, as the panel's fade does.
    const fade = sctx.createLinearGradient(0, (fy + fh * 0.72) / cell, 0, (fy + fh) / cell);
    fade.addColorStop(0, "rgba(5,11,20,0)"); fade.addColorStop(1, "rgba(5,11,20,1)");
    sctx.fillStyle = fade; sctx.fillRect(0, (fy + fh * 0.72) / cell, cols, rows);
    try { return sctx.getImageData(0, 0, cols, rows).data; } catch (error) { return null; }
  }

  function materialize(rain, ctx, w, h, progress, t) {
    const cell = Math.max(8, Math.round(w / ACROSS));
    const cols = Math.ceil(w / cell), rows = Math.ceil(h / cell);
    if (rain.dataset.made !== "1" || !view.faceCells) {
      view.faceCells = sampleFace(rain, cell, cols, rows);
      rain.dataset.made = "1";
    }
    const pixels = view.faceCells;
    ctx.clearRect(0, 0, w, h);
    ctx.font = `600 ${Math.round(cell * 0.95)}px "IBM Plex Mono", ui-monospace, monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    const gather = Math.min(1, progress / 0.4);          // rain -> digits in her colours
    const turn = Math.max(0, (progress - 0.35) / 0.65);   // digits -> her picture
    // The falling rain fades out as the digits settle.
    if (gather < 1 && typeof AxiomAvatar !== "undefined") {
      ctx.fillStyle = `rgba(5,11,20,${1 - gather})`;
      ctx.fillRect(0, 0, w, h);
      AxiomAvatar.binary(ctx, w, h, t, 1 - gather, ACROSS);
    }
    for (let row = 0; row < rows; row += 1) {
      for (let col = 0; col < cols; col += 1) {
        const n = row * cols + col, k = n * 4;
        // Each cell turns into the picture at its own moment, roughly top to bottom.
        const when = 0.75 * seeded(n + 7) + 0.25 * (row / rows);
        if (turn > when) continue;  // this spot is her picture now
        const r = pixels ? pixels[k] : 5, g = pixels ? pixels[k + 1] : 11, b = pixels ? pixels[k + 2] : 20;
        const light = (r + g + b) / 765;
        ctx.fillStyle = `rgba(5,11,20,${gather})`;
        ctx.fillRect(col * cell, row * cell, cell, cell);
        if (light < 0.05) continue;
        // Brighter digits where she is brighter, so her face reads in the numbers.
        const lift = 1.35 + 0.6 * (1 - light);
        ctx.fillStyle = `rgba(${Math.min(255, r * lift)},${Math.min(255, g * lift)},${Math.min(255, b * lift)},${gather * Math.min(1, 0.35 + light * 1.6)})`;
        const flick = Math.floor(t * 8 + seeded(n) * 10);
        ctx.fillText(seeded(n * 3 + flick) < 0.5 ? "0" : "1", col * cell + cell / 2, row * cell);
      }
    }
  }

  function loop() {
    cancelAnimationFrame(view.raf);
    const draw = () => {
      view.raf = requestAnimationFrame(draw);
      if (document.hidden) return;
      const bodyOnly = view.body && !document.body.classList.contains("stage-on");
      if (bodyOnly) drawRain(1);
      else if (waking()) { drawRain(null); return; }
      if (view.state !== "ready" || !view.still) { if (bodyOnly) drawMouth(); return; }
      if (!bodyOnly) drawRain((performance.now() - view.readyAt) / REVEAL_MS);
      const before = view.source;
      const frame = current();
      // Switching between her quiet loop and speech: fade over a few frames, no jump.
      if (view.source !== before && view.lastShown) { view.fadeFrom = view.lastShown; view.fadeAt = performance.now(); }
      if (frame && frame !== view.lastShown) view.lastShown = frame;
      const fade = view.fadeFrom ? 1 - (performance.now() - view.fadeAt) / FADE_MS : 0;
      if (fade <= 0) view.fadeFrom = null;
      const [x0, y0, x1, y1] = view.box;
      for (const canvas of view.canvases) {
        if (!canvas.isConnected || canvas.getClientRects().length === 0) continue;
        const ctx = canvas.getContext("2d");
        if (!canvas.dataset.base) { ctx.drawImage(view.still, 0, 0); canvas.dataset.base = "1"; }
        try {
          if (view.lastShown) ctx.drawImage(view.lastShown, x0, y0, x1 - x0, y1 - y0);
          if (view.fadeFrom) { ctx.globalAlpha = fade; ctx.drawImage(view.fadeFrom, x0, y0, x1 - x0, y1 - y0); ctx.globalAlpha = 1; }
        } catch (error) { ctx.globalAlpha = 1; view.fadeFrom = null; }

      }
      if (bodyOnly) drawMouth();
    };
    view.raf = requestAnimationFrame(draw);
  }

  // ---- captions and the panel ------------------------------------------------------
  function caption(now, next) {
    for (const node of document.querySelectorAll("[data-sam-now]")) node.textContent = now || "";
    for (const node of document.querySelectorAll("[data-sam-next]")) node.textContent = next || "";
    for (const node of document.querySelectorAll(".sam-cap")) node.hidden = !now;
    highlight(now);
  }

  // Tint the sentence she is saying in the last answer. Best effort: only when the spoken
  // words appear as they are in one piece of the answer's text.
  function highlight(text) {
    for (const mark of document.querySelectorAll("mark.saying")) mark.replaceWith(...mark.childNodes);
    const words = String(text || "").trim().slice(0, 60);
    if (words.length < 8) return;
    const answers = document.querySelectorAll("#messages .final, #messages .answer:not([hidden])");
    const last = answers[answers.length - 1];
    if (!last) return;
    const walker = document.createTreeWalker(last, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const at = node.data.indexOf(words);
      if (at < 0) continue;
      const end = Math.min(node.data.length, at + String(text).trim().length);
      const range = document.createRange();
      range.setStart(node, at); range.setEnd(node, end);
      const mark = document.createElement("mark"); mark.className = "saying";
      range.surroundContents(mark);
      mark.scrollIntoView({ block: "nearest", behavior: "smooth" });
      return;
    }
  }

  function hide(hidden) {
    view.hidden = hidden;
    try { localStorage.setItem("axiom-sam-hidden", hidden ? "1" : "0"); } catch (error) { /* not saved */ }
    if (hidden) {
      cancel();
      setState("off", "");
      // Stop her face process so its graphics memory is free; chat and voice don't need it.
      call("POST", "/api/face/stop").catch(() => { /* already off */ });
    }
    document.body.classList.toggle("sam-on", view.enabled && !hidden);
    $("sam-show").hidden = !(view.enabled && hidden);
  }

  // Full body: her whole picture in the panel instead of the live face. The face keeps
  // running, so the conversation stage and switching back are instant; her voice is not
  // held back for a face nobody can see.
  function setBody(on) {
    view.body = Boolean(on && view.figure);
    try { localStorage.setItem("axiom-sam-body", on ? "1" : "0"); } catch (error) { /* not saved */ }
    document.body.classList.toggle("sam-body", view.body);
    const figure = document.querySelector(".sam-figure");
    if (figure) figure.hidden = !view.body;
    const button = $("sam-body");
    button.hidden = !view.figure;
    button.setAttribute("aria-pressed", view.body ? "true" : "false");
    button.textContent = view.body ? "Shoulders up" : "Full body";
    if (view.body && !faceShown()) releaseStall();
    pickClip();
  }
  function setFigure(url) {
    view.figure = url || null;
    const img = document.querySelector("img[data-sam-figure]");
    if (img) { if (url) img.src = url; else img.removeAttribute("src"); }
    let wanted = view.body;
    if (!wanted) { try { wanted = localStorage.getItem("axiom-sam-body") === "1"; } catch (error) { wanted = false; } }
    view.body = false;
    setBody(wanted && Boolean(url));
    if (!url) { try { localStorage.setItem("axiom-sam-body", wanted ? "1" : "0"); } catch (error) { /* not saved */ } }
  }

  // Full-body clips: two video layers, so a change of clip fades instead of jumping.
  // She rests in a loop ("idle" standing, "sit" sitting) and now and then shifts her
  // posture ("shift", "sit-shift"). While standing, a sentence that calls for it gets one
  // short gesture (picked by the server from its words), played once, then back to rest;
  // most sentences get none. Without clips the still picture stays.
  const SHIFT_AFTER = [14000, 28000];  // ms of rest before a posture shift, at random
  const GESTURE_GAP = 2500;            // ms of rest after a gesture before another
  async function setClips(names, pose) {
    for (const url of Object.values(view.clips)) URL.revokeObjectURL(url);
    view.clips = {}; view.clip = ""; view.file = ""; view.pose = pose === "sit" ? "sit" : "stand"; view.once = "";
    for (const name of names || []) {
      try { view.clips[name] = URL.createObjectURL(await (await call("GET", `/api/avatar/clips/${name}`)).blob()); } catch (error) { /* left out */ }
    }
    for (const video of document.querySelectorAll("video[data-sam-clip]")) { video.pause(); video.classList.remove("on"); video.hidden = true; video.removeAttribute("src"); }
    await loadMouths();
    pickClip();
  }
  // While she looks something up or works with a tool (and isn't speaking yet), she works
  // at a holographic screen of her own ("work" clips), standing; it ends when she speaks.
  // Up to four working moves (work, work2..work4): each plays once and the next is picked
  // at random, not the same one twice in a row when there is a choice.
  const WORK = ["work", "work2", "work3", "work4"];
  let workingNow = () => false;
  function workingWhen(probe) { workingNow = probe; }
  function pickWork() {
    const all = WORK.filter((name) => view.clips[name]);
    const choice = all.length > 1 ? all.filter((name) => name !== view.file) : all;
    return choice[Math.floor(Math.random() * choice.length)] || "";
  }
  function restName() {
    if (view.pose === "stand" && WORK.some((name) => view.clips[name]) && workingNow() && !document.body.classList.contains("sam-speaking")) return "work";
    return view.pose === "sit" ? "sit" : "idle";
  }
  function scheduleShift() { view.shiftAt = performance.now() + SHIFT_AFTER[0] + Math.random() * (SHIFT_AFTER[1] - SHIFT_AFTER[0]); }
  function show(name, loop) {
    const figure = document.querySelector(".sam-figure");
    const working = name === "work";
    const file = working ? pickWork() : name;
    const url = view.body ? view.clips[file] : "";
    if (figure) figure.classList.toggle("clips", Boolean(view.body && (restName() === "work" || view.clips[restName()])));
    if (!url) return false;
    view.clip = name; view.file = file;
    const [a, b] = document.querySelectorAll("video[data-sam-clip]");
    const next = a.classList.contains("on") ? b : a, last = next === a ? b : a;
    if (working) loop = false;  // one move, then the next (or back to rest once she stops)
    next.onended = loop ? null : working
      ? () => { if (next.classList.contains("on") && view.clip === "work") { if (restName() === "work") show("work", false); else { scheduleShift(); show(restName(), true); } } }
      : () => { view.once = ""; view.gestureEnded = performance.now(); scheduleShift(); show(restName(), true); };
    next.src = url; next.loop = loop; next.hidden = false; next.currentTime = 0;
    next.play().then(() => { next.classList.add("on"); last.classList.remove("on"); setTimeout(() => { if (!last.classList.contains("on")) { last.pause(); last.hidden = true; } }, 400); })
      .catch(() => { view.once = ""; });
    return true;
  }
  function pickClip() {
    const figure = document.querySelector(".sam-figure");
    if (!view.body) { view.clip = ""; view.file = ""; view.once = ""; if (figure) figure.classList.remove("clips"); return; }
    if (view.once) return;  // a gesture or shift is playing; it returns to rest itself
    if (view.clip !== restName()) { scheduleShift(); show(restName(), true); }
    else if (figure) figure.classList.toggle("clips", Boolean(view.clips[view.file || restName()]));
  }
  // One gesture for the piece that just started playing ("" = none: she keeps still).
  function gesture(name) {
    if (view.body && view.clip === "work") pickClip();  // the answer has started: stop working
    if (!view.body || view.pose !== "stand" || view.once || !name) return;
    if (performance.now() - (view.gestureEnded || 0) < GESTURE_GAP) return;
    // Without its own clip, a list is explained with the hands; explaining falls back to talking.
    const wanted = name === "count" && !view.clips.count ? "explain" : name;
    const clip = view.clips[wanted] ? wanted : (wanted === "explain" && view.clips.talk ? "talk" : "");
    if (clip && show(clip, false)) view.once = clip;
  }
  // While she works: a cluster of ones and zeros turning around her upper body, with a
  // ripple where her hand taps or swipes through it. A working clip with tap points (in
  // mouths.json) starts each ripple under her fingertip at that frame, and the cluster sits
  // where her hands work; without them the ripples come at random. Plain 2D canvas, about
  // 180 digits at 30 frames a second: a few milliseconds of processor, no graphics memory.
  const CLUSTER = Array.from({ length: 180 }, (_, i) => {
    const y = 1 - (2 * (i + 0.5)) / 180, r = Math.sqrt(1 - y * y), a = i * 2.39996;
    return { x: Math.cos(a) * r, y, z: Math.sin(a) * r, d: (i * 7919) % 2 ? "1" : "0", flip: (i * 104729) % 97 };
  });
  let clusterAt = 0, clusterAlpha = 0, ripples = [], nextRipple = 0;
  const tapState = { video: null, file: "", frame: -1 };
  // Her chin on the cluster canvas in the clip on show: a little below her mouth.
  function clipChin(box, ratio) {
    const video = clipShown(), track = video ? mouths?.clips?.[view.file] : null;
    if (!track) return null;
    const [, my, mw] = track.frames[Math.min(track.frames.length - 1, Math.max(0, Math.floor(video.currentTime * track.fps)))];
    const shown = video.getBoundingClientRect(), fit = Math.min(shown.width / video.videoWidth, shown.height / video.videoHeight);
    return { y: (shown.top - box.top + (my + mw * 0.7) * fit) * ratio, fade: mw * fit * ratio };
  }
  // The working clip on show and its tap points, placed on the cluster canvas (object-fit
  // contain, top aligned, as the clips are drawn).
  function clipTaps(box, ratio) {
    const video = clipShown();
    const track = view.clip === "work" && video ? mouths?.clips?.[view.file] : null;
    if (!track?.taps?.length) return null;
    const shown = video.getBoundingClientRect();
    const fit = Math.min(shown.width / video.videoWidth, shown.height / video.videoHeight);
    const left = shown.left - box.left + (shown.width - video.videoWidth * fit) / 2, top = shown.top - box.top;
    const place = (tap) => ({ x: (left + tap.x * fit) * ratio, y: (top + tap.y * fit) * ratio });
    return { video, track, frame: Math.floor(video.currentTime * track.fps), place };
  }
  function drawCluster(now) {
    const canvas = document.querySelector("canvas[data-sam-work]");
    if (!canvas) return;
    const on = view.body && workingNow() && !document.body.classList.contains("sam-speaking") && !document.hidden;
    clusterAlpha = Math.max(0, Math.min(1, clusterAlpha + (on ? 0.08 : -0.12)));
    if (clusterAlpha === 0) { if (!canvas.hidden) { canvas.hidden = true; canvas.width = canvas.height = 0; ripples = []; } return; }
    if (now - clusterAt < 33) return;  // about 30 frames a second is plenty
    clusterAt = now;
    canvas.hidden = false;
    const box = canvas.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
    const w = Math.round(box.width * ratio), h = Math.round(box.height * ratio);
    if (!w || !h) return;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const t = calm ? 0 : now / 1000;
    // Around her chest and hands: a little below a third of the way down the figure.
    const taps = calm ? null : clipTaps(box, ratio);
    let cx = w * 0.5, cy = h * 0.36;
    if (taps) {  // centre the cluster where her hands work in this clip
      const spots = taps.track.taps.map(taps.place);
      cx = spots.reduce((sum, spot) => sum + spot.x, 0) / spots.length;
      cy = spots.reduce((sum, spot) => sum + spot.y, 0) / spots.length;
    }
    const rx = w * 0.42, ry = h * 0.14, size = Math.max(8, Math.round(w / 34));
    // Keep the digits off her face: they fade out above her chin (from the clip's mouth track).
    const chin = clipChin(box, ratio);
    ctx.font = `${size}px ui-monospace, Consolas, monospace`;
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    const turn = t * 0.5, tilt = 0.35, ct = Math.cos(turn), st = Math.sin(turn), cl = Math.cos(tilt), sl = Math.sin(tilt);
    if (taps) {  // a ripple under her fingertip for each tap point the clip has just passed
      const fresh = tapState.video !== taps.video || tapState.file !== view.file || taps.frame < tapState.frame;
      const from = fresh ? taps.frame - 1 : tapState.frame;
      for (const tap of taps.track.taps) {
        if (tap.frame > from && tap.frame <= taps.frame) ripples.push({ ...taps.place(tap), at: now });
      }
      Object.assign(tapState, { video: taps.video, file: view.file, frame: taps.frame });
    } else if (!calm && now > nextRipple && !(view.clip === "work" && mouths?.clips?.[view.file]?.taps?.length)) {  // a tap or swipe through the cluster
      ripples.push({ x: cx + (Math.random() - 0.5) * rx, y: cy + (Math.random() - 0.5) * ry * 1.6, at: now });
      nextRipple = now + 900 + Math.random() * 1400;
    }
    ripples = ripples.filter((r) => now - r.at < 900);
    for (const p of CLUSTER) {
      const x = p.x * ct + p.z * st, z0 = -p.x * st + p.z * ct;
      const y = p.y * cl - z0 * sl, z = p.y * sl + z0 * cl;
      let px = cx + x * rx, py = cy + y * ry;
      let glow = 0;
      for (const r of ripples) {  // digits near a tap brighten and are pushed outward
        const age = (now - r.at) / 900, dx = px - r.x, dy = py - r.y, dist = Math.hypot(dx, dy) || 1;
        const ring = Math.exp(-(((dist - age * rx * 0.8) / (rx * 0.12)) ** 2)) * (1 - age);
        glow = Math.max(glow, ring); px += (dx / dist) * ring * size; py += (dy / dist) * ring * size;
      }
      const depth = (z + 1) / 2;  // 0 behind her, 1 in front
      const clear = chin ? Math.max(0, Math.min(1, (py - chin.y) / chin.fade)) : 1;
      if (clear === 0) continue;
      ctx.globalAlpha = clusterAlpha * clear * (0.18 + 0.6 * depth + 0.4 * glow);
      ctx.fillStyle = glow > 0.3 ? "#E6F7FF" : "#7CC3EE";
      ctx.fillText(Math.floor(t * 3 + p.flip) % 7 === 0 ? (p.d === "1" ? "0" : "1") : p.d, px, py);
    }
    ctx.globalAlpha = 1;
  }
  (function clusterLoop(now) { drawCluster(now); requestAnimationFrame(clusterLoop); })(performance.now());

  // Now and then, while she is resting and not talking, she shifts her posture.
  setInterval(() => {
    if (view.body && !view.once && view.clip && view.clip !== restName()) { pickClip(); return; }  // started or stopped working
    if (!view.body || view.once || document.hidden || document.body.classList.contains("sam-speaking")) return;
    if (view.clip !== restName() || restName() === "work" || performance.now() < (view.shiftAt || Infinity)) return;  // no shift mid-move
    const shift = view.pose === "sit" ? "sit-shift" : "shift";
    if (view.clips[shift] && show(shift, false)) view.once = shift; else scheduleShift();
  }, 250);

  function react(name) {
    // Her expressions come from the sound of her voice; nothing to add by hand.
    void name;
  }

  // Sam minimised or hidden: her face stops drawing, so nothing would ever resume a voice
  // paused to let the face catch up. Let the voice carry on; the face skips ahead on return.
  function releaseStall() {
    if (!view.stalled) return;
    view.stats.stalledMs += performance.now() - view.stalled.since;
    const { audio } = view.stalled;
    view.stalled = null;
    if (audio === view.audio && !audio.ended) audio.play().catch(() => {});
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) releaseStall(); });

  function mount() {
    try { view.hidden = localStorage.getItem("axiom-sam-hidden") === "1"; } catch (error) { view.hidden = false; }
    view.canvases = [...document.querySelectorAll("canvas[data-sam-face]")];
    $("sam-hide").addEventListener("click", () => hide(true));
    $("sam-body").addEventListener("click", () => setBody(!view.body));
    $("sam-show").addEventListener("click", () => { hide(false); refresh(); });
    refresh();
  }

  return { waking, stats: () => ({ ...view.stats }), report: () => view.session && report(view.session), mount, refresh, beginReply, nextPiece, endReply, cancel, ready, follow, caption, setMode, react, live, hide, setFigure, setClips, gesture, workingWhen, body: () => view.body, clip: () => view.clip, file: () => view.file };
})();
