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
    // Seated: blend the two pictures' colour matches as she looks down at her hands (sixth number).
    if(useSeated())return seated.at?{at:seated.at,gain:SEAT_GAIN.map((g,i)=>g+(SEAT_GAIN_DOWN[i]-g)*seated.at[5]),element:seated.layer,width:seated.layer.width,height:seated.layer.height}:null;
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
  const GESTURE_GAP = 1800;            // ms of rest after a gesture before another (see APART in gesture_plan.py)
  let clipEpoch = 0, loadEpoch = 0;
  function stillFigure() {
    clipEpoch++;
    view.clip = view.file = view.once = "";
    document.querySelector(".sam-figure")?.classList.remove("clips");
    for (const v of document.querySelectorAll("video[data-sam-clip]")) {
      v.onended = v.onerror = null;
      v.pause(); v.classList.remove("on", "under"); v.hidden = true;
    }
  }
  async function setClips(names, pose) {
    const load = ++loadEpoch;
    stillFigure();
    for (const url of Object.values(view.clips)) URL.revokeObjectURL(url);
    outline.seen.clear(); outline.now = "";
    view.clips = {}; view.clip = ""; view.file = ""; view.pose = pose === "sit" ? "sit" : "stand"; view.once = "";
    for (const name of names || []) {
      try {
        const blob = await (await call("GET", `/api/avatar/clips/${name}`)).blob();
        if (load !== loadEpoch) return;
        view.clips[name] = URL.createObjectURL(blob);
      } catch (error) { if (load !== loadEpoch) return; }
    }
    // Start again from rest: if she was switched to full body while the clips loaded, a clip
    // may already be playing, and clearing the players under it left her frozen on the still.
    stillFigure();
    for (const video of document.querySelectorAll("video[data-sam-clip]")) video.removeAttribute("src");
    await loadMouths();
    pickClip();
  }
  // While she looks something up or works with a tool (and isn't speaking yet), she works
  // at a holographic screen of her own ("work" clips), standing; when she speaks, the move she is in is her last.
  // Up to three working moves (work, work2, work4): each plays once and the next is picked
  // at random, not the same one twice in a row when there is a choice. "work3" is left out:
  // her two raised fists look like paws, not like working.
  const WORK = ["work", "work2", "work4"];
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
    if (!url) { stillFigure(); return false; }
    const epoch = ++clipEpoch;
    view.clip = name; view.file = file;
    const [a, b] = document.querySelectorAll("video[data-sam-clip]");
    const next = a.classList.contains("on") ? b : a, last = next === a ? b : a;
    if (working) loop = false;  // one move, then the next (or back to rest once she stops, when the move is over)
    next.onended = loop ? null : working
      ? () => { if (next.classList.contains("on") && view.clip === "work") { if (restName() === "work") show("work", false); else { scheduleShift(); show(restName(), true); } } }
      : () => { view.once = ""; view.gestureEnded = performance.now(); scheduleShift(); show(restName(), true); };
    function failed() {
      if (epoch !== clipEpoch) return;
      delete view.clips[file];
      URL.revokeObjectURL(url);
      stillFigure();
      if (view.body && (restName() === "work" || view.clips[restName()])) pickClip();
    }
    next.onerror = failed;
    next.classList.remove("under");
    next.src = url; next.loop = loop; next.hidden = false; next.currentTime = 0;
    next.play().then(() => {
      if (epoch !== clipEpoch || !view.body) return;
      // The new clip fades in over the old one, which stays solid underneath: fading both at
      // once let the dark page through and dimmed her for a moment.
      next.classList.add("on");
      if (last.classList.contains("on")) last.classList.replace("on", "under");
      figure?.classList.add("clips");
      setTimeout(() => {
        if (epoch === clipEpoch && !last.classList.contains("on")) { last.pause(); last.hidden = true; last.classList.remove("under"); }
      }, 400);
    }).catch(failed);
    return true;
  }
  // A working move is on screen and not over yet. Fading out of it halfway would show two
  // sets of arms, so it is left to finish: every clip starts and ends close to her resting pose.
  function midWork() {
    const video = view.clip === "work" ? clipShown() : null;
    return Boolean(video && !video.paused && !video.ended);
  }
  function pickClip() {
    if(useSeated()){if(view.clip)stillFigure();return;}
    const figure = document.querySelector(".sam-figure");
    if (!view.body) { if (view.clip || figure?.classList.contains("clips")) stillFigure(); return; }
    if (view.once || midWork()) return;  // a gesture, shift or working move is playing; it returns to rest itself
    if (view.clip !== restName() && (restName() === "work" || view.clips[restName()] || view.clip)) { scheduleShift(); show(restName(), true); }

  }
  // One gesture, called when its words are about to be said (moves.js); "" = an answer has started.
  function gesture(name) {
    if (view.body && view.clip === "work") pickClip();  // the answer has started: stop working (after this move)
    if (!view.body || view.pose !== "stand" || view.once || midWork() || !name) return;
    if (performance.now() - (view.gestureEnded || 0) < GESTURE_GAP) return;
    // Without its own clip, a list is explained with the hands; explaining falls back to talking.
    const wanted = name === "count" && !view.clips.count ? "explain" : name;
    const clip = view.clips[wanted] ? wanted : (wanted === "explain" && view.clips.talk ? "talk" : "");
    if (clip && show(clip, false)) view.once = clip;
  }
  // While she works: a cluster of ones and zeros turning around her upper body. It stays
  // centred on her body in every clip and leans a little toward the hand that is working.
  // A working clip with tap points (in mouths.json) draws nearby digits to her fingertip just
  // before each tap and sends a ripple out from it; without them the ripples come at random.
  // Digits behind her are hidden by her outline, taken from the clip itself. Plain 2D canvas,
  // about 180 digits at 24 frames a second: a few milliseconds of processor.
  const CLUSTER = Array.from({ length: 180 }, (_, i) => {
    const y = 1 - (2 * (i + 0.5)) / 180, r = Math.sqrt(1 - y * y), a = i * 2.39996;
    return { x: Math.cos(a) * r, y, z: Math.sin(a) * r, d: (i * 7919) % 2 ? "1" : "0", flip: (i * 104729) % 97 };
  });
  let clusterAt = 0, clusterAlpha = 0, ripples = [], nextRipple = 0;
  // Eased from frame to frame, so a change of clip never makes the cluster jump.
  const cloud = { stage: null, chin: null, x: 0, y: 0, spot: null, pull: 0, size: 0, bits: null };
  // The digits, drawn once per size in her blues: behind her, in front, and lit by her touch.
  function digitSprites(size) {
    if (cloud.size === size) return cloud.bits;
    cloud.size = size;
    cloud.bits = [["#3D8FE6", "#0F5FD0", 0.86], ["#8ADBFF", "#1E9BFF", 1.1], ["#C4F1FF", "#35BEFF", 1.25]].map(([ink, halo, scale]) => ["0", "1"].map((digit) => {
      const c = document.createElement("canvas"), g = c.getContext("2d");
      c.width = c.height = Math.ceil(size * 2.4);
      g.font = `bold ${size * scale}px ui-monospace, Consolas, monospace`;
      g.textAlign = "center"; g.textBaseline = "middle";
      g.fillStyle = ink; g.shadowColor = halo; g.shadowBlur = size * 0.45;
      g.fillText(digit, c.width / 2, c.height / 2);
      return c;
    }));
    return cloud.bits;
  }
  // Her outline in the clip on show, small and soft: the clips have a near-black background,
  // so whatever is lit is her. Read eight times a second of clip and kept (about 5 MB for
  // three clips), as reading a video back is the slow part; only the part the cluster can reach.
  const outline = { w: 90, h: 104, part: 0.65, read: null, mask: null, seen: new Map(), now: "" };
  function bodyOutline(video) {
    const { w, h, part } = outline;
    const key = `${video.src} ${Math.floor(video.currentTime * 8)}`, known = outline.seen.get(key);
    if (outline.now === key) return outline.mask;
    if (known) { outline.out.putImageData(known, 0, 0); outline.now = key; return outline.mask; }
    try {
      if (!outline.read) {
        for (const name of ["read", "mask"]) { const c = document.createElement("canvas"); c.width = w; c.height = h; outline[name] = c; }
        outline.pen = outline.read.getContext("2d", { willReadFrequently: true });
        outline.out = outline.mask.getContext("2d");
      }
      outline.pen.drawImage(video, 0, 0, video.videoWidth, video.videoHeight * part, 0, 0, w, h);
      const image = outline.pen.getImageData(0, 0, w, h), px = image.data;
      let body = 0;
      for (let y = 0; y < h; y++) {
        let edge = -1;  // the last lit column: close small dark gaps (folds, hair) up to it
        for (let x = 0; x < w; x++) {
          const at = (y * w + x) * 4, lit = px[at + 1] + Math.max(0, px[at + 2] - 40) * 0.5;
          const a = Math.max(0, Math.min(255, (lit - 14) * 14));
          px[at + 3] = a;
          if (a > 200) {
            if (edge >= 0 && x - edge > 1 && x - edge <= 6) for (let k = edge + 1; k < x; k++) px[(y * w + k) * 4 + 3] = 255;
            edge = x; body++;
          }
        }
      }
      outline.out.putImageData(image, 0, 0);
      if (body > 200 && outline.seen.size < 400) outline.seen.set(key, image);
      outline.now = key;
      return outline.mask;
    } catch (error) { outline.now = ""; return null; }
  }
  // Where the clip on show sits on the cluster canvas (object-fit contain, top aligned).
  function clipStage(box, ratio) {
    const video = document.querySelector("video[data-sam-clip].on");
    if (!video || !video.videoWidth) return null;
    const shown = video.getBoundingClientRect(), fit = Math.min(shown.width / video.videoWidth, shown.height / video.videoHeight) * ratio;
    return { video, wide: video.videoWidth * fit, tall: video.videoHeight * fit, left: (shown.left - box.left) * ratio + (shown.width * ratio - video.videoWidth * fit) / 2, top: (shown.top - box.top) * ratio };
  }
  const tapState = { video: null, file: "", frame: -1 };
  // Her chin on the cluster canvas in the clip on show: a little below her mouth.
  function clipChin(box, ratio) {
    const video = clipShown(), track = video ? mouths?.clips?.[view.file] : null;
    if (!track) return null;
    const [mx, my, mw] = track.frames[Math.min(track.frames.length - 1, Math.max(0, Math.floor(video.currentTime * track.fps)))];
    const shown = video.getBoundingClientRect(), fit = Math.min(shown.width / video.videoWidth, shown.height / video.videoHeight);
    const left = shown.left - box.left + (shown.width - video.videoWidth * fit) / 2;
    return { x: (left + mx * fit) * ratio, y: (shown.top - box.top + (my + mw * 0.7) * fit) * ratio, fade: mw * fit * ratio };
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
// Seated Sam. Arms, face and digits share one clock in seconds. Adapted from a contributed
// review build; the poses and timings are original estimates, nothing from any game.
function makeSortingScene(image,create,gaze){
  const {min,max,sin,cos,exp,PI}=Math,tau=2*PI;
  const sat=x=>min(1,max(0,x)),smooth=x=>{x=sat(x);return x*x*x*(10+x*(-15+6*x))},mix=(a,b,k)=>a+(b-a)*k;
  const gate=(x,a,b)=>smooth((x-a)/(b-a)),bell=(x,w)=>exp(-x*x/(w*w));
  function piece(points){
    const c=create(1024,1536),g=c.getContext('2d');
    g.beginPath();for(let j=0;j<points.length;j+=2)g.lineTo(points[j],points[j+1]);g.closePath();g.clip();g.drawImage(image,0,0,1024,1536);return c
  }
  const head=piece([260,0,750,0,730,288,554,272,527,290,500,285,472,264,260,310]);
  const L=piece([18,161,210,171,206,472,221,510,212,545,186,568,23,511]);
  const R=piece([814,285,1024,285,1024,589,746,628,707,587,728,550,798,447]);
  const base=piece([275,320,471,260,515,281,553,256,710,308,739,533,760,569,723,617,691,580,656,568,690,811,840,1260,840,1536,185,1536,201,820,326,581,341,491,265,535,191,564,161,518,188,460,230,465]);
  // Remove the original forearms along the inside of the elbow crease.
  const g0=base.getContext('2d');
  function trim(g,pts){g.save();g.globalCompositeOperation='destination-out';g.beginPath();for(let i=0;i<pts.length;i+=2)g.lineTo(pts[i],pts[i+1]);g.closePath();g.fill();g.restore()}
  trim(g0,[0,0,248,0,233,445,193,500,159,546,0,578]);
  trim(g0,[755,0,1024,0,1024,605,764,605,727,553,747,475]);
  // Grounded legs, stool and overlapping hip seam.
  const legs=piece([70,634,940,634,940,990,70,990]);
  const torso=create(1024,1536);torso.getContext('2d').drawImage(base,0,0,1024,667,0,0,1024,667);
  // Round off the joint ends, retaining the luminous centres.
  function cap(c,x,y,r){const g=c.getContext('2d');g.save();g.beginPath();g.rect(x-r-9,y-1,2*r+18,r+25);g.arc(x,y,r,0,2*Math.PI);g.clip('evenodd');g.clearRect(x-r-9,y-1,2*r+18,r+25);g.restore()}
  cap(R,741,575,37);cap(L,190,522,37);
  const flare=create(128,128),hg=flare.getContext('2d'),gr=hg.createRadialGradient(64,64,0,64,64,64);
  for(const [p,c] of [[0,'#cfffff'],[.06,'#51ecffcc'],[.27,'#139dff66'],[1,'#005eff00']])gr.addColorStop(p,c);
  hg.fillStyle=gr;hg.fillRect(0,0,128,128);
  const bits=[];
  for(let n=0;n<2;n++)for(let k=0;k<2;k++){
    const c=create(64,72),g=c.getContext('2d');g.textAlign='center';g.textBaseline='middle';g.font='bold 38px monospace';g.fillStyle=k?'#a7efff':'#519aff';g.shadowBlur=9;g.shadowColor=k?'#22dbff':'#106aff';g.fillText(String(n),32,36);bits.push(c)
  }
  const rotate=(x,y,a,px,py)=>[px+(x-px)*cos(a)-(y-py)*sin(a),py+(y-py)*cos(a)+(x-px)*sin(a)];
  // Align the upward glance to the working face in a local coordinate system.
  const patch=create(150,142),pg=patch.getContext('2d');
  function facePixels(source,offset){pg.drawImage(source,445,142-offset,150,142,0,0,150,142);return pg.getImageData(0,0,150,142).data}
  const down=facePixels(image,0),up=facePixels(gaze||image,9),facial=pg.createImageData(150,142);
  function expression(direct,smile,raise,blink,focus){
    const dst=facial.data;
    for(let j=0;j<142;j++)for(let i=0;i<150;i++){
      const x=i-74,y=j-58,eye=x<0?-32:30,dy=y+(x>0?3:-2);
      let mask=1-gate((x/72)**2+((y-13)/69)**2,.59,1);
      const orbit=bell(x-eye,20)*bell(dy,10),brow=bell(x-eye,24)*bell(dy+23,8);
      let lift=raise*(x>0?4.4:2.7)*brow+2*smile*bell(Math.abs(x)-23,9)*bell(y-56,9);
      const lid=blink*bell(x-eye,18)*bell(dy,9);
      let v=j+lift+lid*(dy>=1?8:-10),u=i-orbit*focus*3;
      let f=mix(direct,smile,gate(y,15,40));
      const a=(max(0,min(141,Math.round(v)))*150+Math.round(u))*4;
      const b=(max(0,min(141,Math.round(v+gate(y,20,48)*1.5)))*150+Math.round(u+gate(y,16,47)*-2))*4;
      const d=(j*150+i)*4;
      for(let c=0;c<3;c++)dst[d+c]=mix(down[a+c],up[b+c],f)*(1-.75*blink*bell(dy-2,1.8)*bell(x-eye,17));
      dst[d+3]=255*mask
    }
    pg.putImageData(facial,0,0);
  }
  // Seconds, how big her moves are, second pinch or not, glance up or not, which hand gets which digit.
  const ROUNDS=[[5.6,1,1,1,0],[6.6,.7,0,0,1],[5.3,1.06,1,0,0],[7,.55,0,1,1],[5.9,.9,1,0,1],[5.4,1.1,0,1,0]];
  // Left edge of her hair: the ball of digits and its ring stay clear of it.
  const HAIR=345;
  function scene(ctx,W,H,t,activity,clock,calm=false){
    const s=min(W/1350,H/1030),ox=(W-1024*s)/2,oy=(H-945*s)/2;
    ctx.save();ctx.setTransform(1,0,0,1,0,0);ctx.fillStyle='#010612';ctx.fillRect(0,0,W,H);ctx.setTransform(s,0,0,s,ox,oy);
    const A=smooth(activity),time=calm?0:t;
    // Six rounds of different length, size and detail, so it takes about 36 s to repeat.
    let turn=0,at=clock%ROUNDS.reduce((sum,q)=>sum+q[0],0);
    while(turn<ROUNDS.length-1&&at>=ROUNDS[turn][0])at-=ROUNDS[turn++][0];
    const [span,big,again,peek,swap]=ROUNDS[calm?0:turn],p=calm?1.6:at/span*5.6;
    // Anticipation, finger contact, sweep and release followed by a palm roll.
    const key=(u,keys)=>{for(let j=1;j<keys.length;j++){let [l,x]=keys[j-1],[r,y]=keys[j];if(u<=r)return mix(x,y,gate(u,l,r))}return keys[keys.length-1][1]};
    const reach=.12+big*(key(p,[[0,.12],[.43,.01],[1.03,.3],[1.21,.28],[1.77,.46],[2.13,.42],[2.78,.22],[3.3,.24],[3.7,.05],[4.15,.3],[4.37,.28],[5.05,.075],[5.6,.12]])-.12);
    const lift=.12+big*(key(p,[[0,.12],[.78,.26],[1.55,.15],[2.2,.82],[2.59,.72],[3.11,.98],[3.6,.33],[4.48,.55],[5.17,.09],[5.6,.12]])-.12);
    const breath=sin(time*1.55)*3.2,twist=sin(time*.91)*3.4+A*6*(lift-reach);
    const left=mix(.85+.03*sin(time),reach,A),right=mix(.43+.024*sin(time*1.15),.31-.86*lift,A);
    const handL=A*(-.11+.23*bell(p-1.04,.135)-.14*bell(p-1.87,.24)+again*.17*bell(p-4.13,.13));
    const handR=A*(.33*lift-.23*bell(p-3.37,.31));
    function tip(x,y,a,c,d,b,e,f){let v=rotate(x,y,b,e,f);v=rotate(...v,a,c,d);return [v[0]+twist,v[1]+breath]}
    const l=tip(131,231+11*A*(1-bell(p-1.02,.26)-again*bell(p-4.12,.22)),left,190,522,handL,115,377),r=tip(908,381,right,741,575,handR,860,438);
    r[1]-=42;l[1]-=8;
    const pulse=bell(p-1.05,.15)+again*bell(p-4.14,.15);
    function glow(x,y,r,a){ctx.globalAlpha=a;ctx.drawImage(flare,x-r,y-r,r*2,r*2);ctx.globalAlpha=1}
    ctx.globalCompositeOperation='lighter';
    for(let j=0;j<82;j++){
      const x=512+640*sin(793*j+time*.017),y=(j*347+1560-time*7%1560)%1560;
      glow(x,y,2+4*(j%5)/5,.35+.23*sin(j+time))
    }
    // Project particles on a tilted orbit. Each bit keeps its value throughout collection.
    let dots=[];
    if(A>.001)for(let i=0;i<314;i++){
      let n=i%2,u=(i*.73205080757)%1,v=(i*.141421356)%1,a=i*2.39996+clock*(.61+.19*v),z=sin(a);
      const spawn=gate(A,0,.32+.68*u),side=n^swap?r:l,ball=n^swap?r[0]:min(l[0],HAIR-135);
      const phase=p-.38*u,grab=gate(phase,.28,1.01)*(1-gate(phase,1.22,2.22)),sort=gate(phase,1.26,2.32)*(1-gate(phase,4.59,5.19));
      let x=512+cos(a)*(468+152*v),y=473+z*204+cos(2*a+.8)*87+(u-.5)*272;
      const rail=sin(i*11.4+clock*1.6)*22;
      if(i<236){
        let h=grab*(n?.43:.95),f=i*2.39996+clock*2.3;
        x=mix(x,min(l[0],HAIR-95)+cos(f)*78*v,h);y=mix(y,l[1]+sin(f)*77*v,h);
        const fly=sin(sort*PI);
        x=mix(x,ball+cos(f)*(25+110*Math.sqrt(u)),sort);
        y=mix(y,side[1]+sin(f)*(20+86*Math.sqrt(u))+rail,sort)+fly*(n?180:-92);
        z=mix(z,cos(f),sort)
      }
      x=mix(512+(x-512)*1.3,x,spawn);y+=175*(1-spawn);
      const mask=gate(Math.hypot((x-506)/205,(y-165)/191),.83,1.28);
      const opacity=spawn*mask*(.59+.29*z+.09*sort)*(.65+.35*u);
      const size=(28+21*(z+1)/2+13*u)*(1-.25*sort);
      if(opacity>.012)dots.push({x,y,z,size,n,opacity})
    }
    function draw(front){for(const d of dots){if((d.z>=0)!==front)continue;ctx.globalAlpha=d.opacity;ctx.drawImage(bits[d.n*2+d.n],d.x-d.size/2,d.y-d.size*.56,d.size,d.size*1.12)}ctx.globalAlpha=1}
    draw(false);
    ctx.globalCompositeOperation='lighten';ctx.drawImage(legs,70,634,870,339,70,634,870,339);
    ctx.save();ctx.translate(twist,breath);ctx.drawImage(torso,130,236,660,431,130,236,660,431);
    const look=key(p,[[0,-.05],[.45,-.12],[1.42,-.09],[2.12,.102],[3.15,.07],[3.73,-.09],[4.42,-.04],[5.1,.02],[5.6,-.05]]);
    ctx.save();ctx.translate(512,279);ctx.rotate(.019*sin(time*1.5)+A*look);ctx.translate(-512,-279+3*sin(time*2.3));ctx.drawImage(head,270,0,450,310,270,0,450,310);
    const glance=peek*gate(p,3.18,3.38)*(1-gate(p,3.88,4.04));
    const direct=max(1-gate(A,.10,.44),glance*A);
    const smile=max(1-gate(A,0,.27),A*peek*gate(p,3.34,3.63)*(1-gate(p,3.89,4.21)));
    const raise=A*peek*gate(p,3.14,3.38)*(1-gate(p,3.5,3.81));
    const blink=calm?0:max(bell(time%4.91-2.64,.061),A*bell(p-3.27,.062),A*bell(p-3.97,.06));
    expression(direct,smile,raise,blink,A*(1-direct)*Math.tanh(16*look));
    ctx.globalCompositeOperation="source-over";ctx.drawImage(patch,445,142);ctx.globalCompositeOperation="lighten";ctx.restore();
    function arm(img,a,c,d,b,e,f,leftSide){
      ctx.save();ctx.translate(c,d);ctx.rotate(a);ctx.translate(-c,-d);
      // Wrist flexes after the elbow. Overlap keeps the joint closed.
      const start=leftSide?0:700;ctx.drawImage(img,start,f-7,300,220,start,f-7,300,220);
      ctx.translate(e,f);ctx.rotate(b);ctx.translate(-e,-f);
      if(leftSide){
        const flex=1-.19*A*(1-bell(p-1.02,.26)-again*bell(p-4.12,.22));
        ctx.drawImage(img,0,0,234,292,0,292*(1-flex),234,292*flex);
        ctx.drawImage(img,0,290,234,f-281,0,290,234,f-281);
      }else ctx.drawImage(img,700,290,320,f-281,700,290,320,f-281);
      ctx.restore()
    }
    arm(L,left,190,522,handL,115,377,true);arm(R,right,741,575,handR,860,438,false);
    for(const [x,y] of [[190,522],[741,575]]){
      const joint=ctx.createRadialGradient(x,y,0,x,y,38);joint.addColorStop(0,"#b0faff");joint.addColorStop(.34,"#045483");joint.addColorStop(.84,"#053d71");joint.addColorStop(.98,"#309bc9");joint.addColorStop(1,"#0b5483");ctx.fillStyle=joint;ctx.beginPath();ctx.arc(x,y,37,0,tau);ctx.fill();ctx.lineWidth=1.6;ctx.strokeStyle='#64cdff88';ctx.beginPath();ctx.arc(x,y,24,0,tau);ctx.stroke();
      glow(x,y,40,.54)
    }
    ctx.restore();
    ctx.globalCompositeOperation='lighter';
    glow(518+twist,437+breath,98,.23+.22*A+.11*sin(time*3));
    if(A>.001){
      for(const [x,y] of [l,r])glow(x,y,112,A*(.45+.46*pulse));
      for(const start of again?[1.03,4.13]:[1.03]){
        let k=(p-start)/.7;
        if(k>=0&&k<1){ctx.strokeStyle='rgba(136,235,255,'+(A*(1-k))+')';ctx.lineWidth=2.7;ctx.beginPath();ctx.arc(...l,12+max(30,min(125,HAIR-12-l[0]))*k,0,tau);ctx.stroke()}
      }
      draw(true)
    }
    ctx.restore()
    const angle=.019*sin(time*1.5)+A*look;
    // Her mouth on this picture, measured on the ROG against the live lips: 4.5 px higher and
    // 10% narrower looking down at her hands than looking at you.
    const down=1-direct;
    const lip=rotate(522,259-4.5*down+3*sin(time*2.3),angle,512,279);
    // Fifth number: how far up the lip patch may reach (see reachUp), tuned on the ROG so no
    // dark smudge shows under her nose when her mouth opens.
    return [ox+s*(lip[0]+twist),oy+s*(lip[1]+breath),50*s*(1-.1*down),angle*180/PI-4,.32-.03*down,down];
  }
  return scene
}

  // Live seated Sam, drawn from the sitting picture (Settings > Avatar) instead of a clip.
  // "picture" looks at the person; "working" (optional) is the same picture looking down at
  // her hands, used while she works. The cut lines in makeSortingScene fit a 1024 x 1536
  // cross-legged picture; any other size keeps the sitting clip or still.
  // Colour match for her live lips on each sitting picture: looking at you, and down at her hands.
  const SEAT_GAIN = [1.3, 0.88, 0.9], SEAT_GAIN_DOWN = [1.1, 0.75, 0.8];
  const seated = {run:null, ticket:0, layer:null, at:null, last:0, time:0, task:0, level:0};
  function useSeated() { return !!(view.body && view.pose==="sit" && seated.run); }
  function loadImage(url) {
    return new Promise((ok) => {
      if (!url || !url.startsWith("data:image/")) { ok(null); return; }
      const im = new Image();
      im.onload = () => ok(im.naturalWidth === 1024 && im.naturalHeight === 1536 ? im : null);
      im.onerror = () => ok(null);
      im.src = url;
    });
  }
  async function setSeat(picture, working) {
    const ticket = ++seated.ticket;
    seated.run = null; seated.at = null; seated.level = 0; seated.task = 0;
    if (seated.layer) seated.layer.hidden = true;
    const [direct, down] = await Promise.all([loadImage(picture), loadImage(working)]);
    if (ticket !== seated.ticket || !direct) { pickClip(); return false; }
    try {
      seated.run = makeSortingScene(down || direct, (w, h) => { const c = document.createElement("canvas"); c.width = w; c.height = h; return c; }, direct);
    } catch (error) { seated.run = null; }
    if (useSeated()) stillFigure(); else pickClip();
    return Boolean(seated.run);
  }
  function drawSeat(now,canvas,on){
    if(!useSeated()){
      if(seated.layer&&!seated.layer.hidden){seated.layer.hidden=true;seated.at=null;seated.level=0;seated.task=0}
      return false;
    }
    if(!seated.layer){
      const node=document.createElement("canvas");
      // Under her live mouth (.sam-mouth, z-index 1, comes after it in the page), over the still.
      node.className="sam-work";node.style.zIndex="1";node.setAttribute("aria-hidden","true");node.hidden=true;
      canvas.parentNode.insertBefore(node,canvas.parentNode.querySelector(".sam-mouth")||canvas);seated.layer=node;
    }
    const layer=seated.layer;
    canvas.hidden=true;clusterAlpha=0;
    if(document.hidden||now-seated.last<(on||seated.level>0?33:65))return true;
    const box=canvas.parentNode.getBoundingClientRect(),dpr=Math.min(2,window.devicePixelRatio||1);
    if(!box.width||!box.height)return true;
    const w=Math.round(box.width*dpr),h=Math.round(box.height*dpr);
    if(layer.width!==w||layer.height!==h){layer.width=w;layer.height=h}
    const dt=Math.min(.09,(now-seated.last)/1000);
    seated.time+=dt;seated.last=now;
    const calm=matchMedia("(prefers-reduced-motion: reduce)").matches;
    if(!seated.level)seated.task=0;
    seated.level=calm?Number(on):Math.max(0,Math.min(1,seated.level+(on?dt*1.2:-dt*1.7)));
    if(seated.level)seated.task+=dt;
    try{
      seated.at=seated.run(layer.getContext("2d"),w,h,seated.time,seated.level,seated.task,calm);
      layer.hidden=false;
    }catch(e){seated.run=null;layer.hidden=true;seated.at=null;pickClip();return false}
    return true;
  }

  function drawCluster(now) {
    const canvas = document.querySelector("canvas[data-sam-work]");
    if (!canvas) return;
    // The digits stay until her last working move is over, so her hands never work on nothing.
    const on = view.body && !document.hidden && (midWork() || (workingNow() && !document.body.classList.contains("sam-speaking")));
    if(drawSeat(now,canvas,on))return;
    clusterAlpha = Math.max(0, Math.min(1, clusterAlpha + (on ? 0.08 : -0.12)));
    if (clusterAlpha === 0) { if (!canvas.hidden) { canvas.hidden = true; canvas.width = canvas.height = 0; ripples = []; cloud.stage = cloud.chin = cloud.spot = null; cloud.pull = 0; } return; }
    if (now - clusterAt < 40) return;  // about 24 frames a second is plenty
    const ease = 1 - Math.exp(-Math.min(100, now - clusterAt) / 130);  // settles in about 0.4 s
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
    // Around her chest: the same place on her body in every clip.
    const taps = calm ? null : clipTaps(box, ratio), first = !cloud.stage;
    const stage = clipStage(box, ratio) || cloud.stage;
    const video = stage?.video, home = stage ? { x: stage.left + stage.wide / 2, y: stage.top + stage.tall * 0.25 } : { x: w / 2, y: h * 0.3 };
    // Her fingertip, from just before a tap until just after it.
    let near = null;
    if (taps) for (const tap of taps.track.taps) {
      const wait = tap.frame / taps.track.fps - taps.video.currentTime;
      if (wait > -0.12 && wait < 0.5) { near = taps.place(tap); break; }
    }
    if (near) cloud.spot = cloud.pull > 0.05 && cloud.spot ? { x: cloud.spot.x + (near.x - cloud.spot.x) * ease, y: cloud.spot.y + (near.y - cloud.spot.y) * ease } : near;
    cloud.pull += ((near ? 1 : 0) - cloud.pull) * ease;
    const goal = near ? { x: home.x + (near.x - home.x) * 0.2, y: home.y + (near.y - home.y) * 0.2 } : home;
    if (first) { cloud.x = home.x; cloud.y = home.y; } else { cloud.x += (goal.x - cloud.x) * ease; cloud.y += (goal.y - cloud.y) * ease; }
    cloud.stage = stage;
    const size = Math.max(9, Math.round(w / 32)), cx = cloud.x, cy = cloud.y;
    const rx = Math.max(size, Math.min(w * 0.42, cx - size, w - size - cx)), ry = h * 0.14;  // never past the edge
    // Keep the digits off her face: they fade out above her chin (from the clip's mouth track).
    const chin = cloud.chin = clipChin(box, ratio) || cloud.chin;  // the last one while a clip loads
    const bits = digitSprites(size), half = bits[0][0].width / 2, reach = rx * 0.6;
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
    const front = [];
    const put = (d) => {
      const n = d.digit === "1" ? 1 : 0, x = d.x - half, y = d.y - half;
      ctx.globalAlpha = clusterAlpha * d.clear * (d.z < 0 ? 0.35 + 0.35 * (d.z + 1) : 0.8 + 0.2 * d.z);
      ctx.drawImage(bits[d.z < 0 ? 0 : 1][n], x, y);
      if (d.glow > 0.04) { ctx.globalAlpha = clusterAlpha * d.clear * d.glow; ctx.drawImage(bits[2][n], x, y); }
    };
    for (const p of CLUSTER) {
      const x = p.x * ct + p.z * st, z0 = -p.x * st + p.z * ct;
      const y = p.y * cl - z0 * sl, z = p.y * sl + z0 * cl;
      let px = cx + x * rx, py = cy + y * ry;
      let glow = 0;
      if (cloud.spot && cloud.pull > 0.02) {  // digits near her hand gather at her fingertip
        const dx = cloud.spot.x - px, dy = cloud.spot.y - py, close = Math.max(0, 1 - Math.hypot(dx, dy) / reach);
        const k = cloud.pull * close * (2 - close) * 0.5;
        px += dx * k; py += dy * k; glow = Math.min(1, cloud.pull * close * 1.5);
      }
      for (const r of ripples) {  // then a tap lights them up and pushes them outward
        const age = (now - r.at) / 900, dx = px - r.x, dy = py - r.y, dist = Math.hypot(dx, dy) || 1;
        const ring = Math.exp(-(((dist - age * rx * 0.9) / (rx * 0.17)) ** 2)) * (1 - age);
        glow = Math.max(glow, Math.min(1, ring * 1.3)); px += (dx / dist) * ring * size * 1.6; py += (dy / dist) * ring * size * 1.6;
      }
      px = Math.max(size * 0.6, Math.min(w - size * 0.6, px));
      const clear = chin ? Math.max(0, Math.min(1, Math.max((py - chin.y) / chin.fade, Math.abs(px - chin.x) / chin.fade - 2.4))) : 1;
      if (clear === 0) continue;
      const d = { x: px, y: py, z, glow, clear, digit: Math.floor(t * 3 + p.flip) % 7 === 0 ? (p.d === "1" ? "0" : "1") : p.d };
      if (z < 0) put(d); else front.push(d);
    }
    const body = video && video.videoWidth ? bodyOutline(video) : null;
    if (body) {  // she stands in front of the digits behind her
      ctx.globalAlpha = 1; ctx.globalCompositeOperation = "destination-out";
      ctx.drawImage(body, stage.left, stage.top, stage.wide, stage.tall * outline.part);
      ctx.globalCompositeOperation = "source-over";
    }
    front.forEach(put);
    ctx.globalAlpha = 1;
  }
  (function clusterLoop(now) { drawCluster(now); requestAnimationFrame(clusterLoop); })(performance.now());

  // Now and then, while she is resting and not talking, she shifts her posture.
  setInterval(() => {
    if (useSeated()) return;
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

  return { waking, stats: () => ({ ...view.stats }), report: () => view.session && report(view.session), mount, refresh, beginReply, nextPiece, endReply, cancel, ready, follow, caption, setMode, react, live, hide, setFigure, setSeat, seated: () => useSeated(), setClips, gesture, workingWhen, body: () => view.body, clip: () => view.clip, file: () => view.file };
})();
