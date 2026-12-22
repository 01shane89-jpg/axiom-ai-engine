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
  };
  const FADE_MS = 220;
  const REVEAL_MS = 900;  // the ones and zeros fade away over her as she appears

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
      setState("ready", "");
      loop();
    } catch (error) { setState("error", error.message); }
  }

  function setState(state, error) {
    if (state === "loading" && view.state !== "loading") loop();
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
    if (!audio.paused && view.after < index - BEHIND && !view.done && !waitingForSound(index)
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

  // While her face is waking up: ones and zeros stream across where she will appear.
  function waking() { return view.enabled && !view.hidden && (view.state === "loading" || Boolean(view.starting)); }
  function drawWaking() {
    if (typeof AxiomAvatar === "undefined") return;
    const t = performance.now() / 1000;
    for (const canvas of view.canvases) {
      if (!canvas.isConnected || canvas.getClientRects().length === 0) continue;
      if (!view.size && canvas.width !== 512) { canvas.width = 512; canvas.height = 512; }
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#0B1620";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      AxiomAvatar.binary(ctx, canvas.width, canvas.height, t, 1);
      delete canvas.dataset.base;
    }
  }

  function loop() {
    cancelAnimationFrame(view.raf);
    const draw = () => {
      view.raf = requestAnimationFrame(draw);
      if (document.hidden) return;
      if (waking()) { drawWaking(); return; }
      if (view.state !== "ready" || !view.still) return;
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
        // Just woken: the last of the ones and zeros fade away over her.
        const reveal = 1 - (performance.now() - view.readyAt) / REVEAL_MS;
        if (reveal > 0 && typeof AxiomAvatar !== "undefined") {
          ctx.drawImage(view.still, 0, 0);
          if (view.lastShown) ctx.drawImage(view.lastShown, x0, y0, x1 - x0, y1 - y0);
          AxiomAvatar.binary(ctx, canvas.width, canvas.height, performance.now() / 1000, reveal);
          delete canvas.dataset.base;
        }
      }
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

  function react(name) {
    // Her expressions come from the sound of her voice; nothing to add by hand.
    void name;
  }

  function mount() {
    try { view.hidden = localStorage.getItem("axiom-sam-hidden") === "1"; } catch (error) { view.hidden = false; }
    view.canvases = [...document.querySelectorAll("canvas[data-sam-face]")];
    $("sam-hide").addEventListener("click", () => hide(true));
    $("sam-show").addEventListener("click", () => { hide(false); refresh(); });
    refresh();
  }

  return { waking, stats: () => ({ ...view.stats }), report: () => view.session && report(view.session), mount, refresh, beginReply, nextPiece, endReply, cancel, ready, follow, caption, setMode, react, live, hide };
})();
