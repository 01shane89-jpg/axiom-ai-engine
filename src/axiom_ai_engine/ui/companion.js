"use strict";
// Cuts the small Sam who stands beside your windows while she works (overlay.py) out of her
// full-body clips. Done once per clip, here, because this window can already play video.
// Nothing leaves this computer.
(() => {
  const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
  const TALL = 230, TALLEST = 480;  // her height on a screen at 100%, and the most she gets
  const GAP = 12, FLOOR = 0.87;  // as dark as this is a gap; below this part of her height is the ring of light
  const FPS = 12, MOST_FRAMES = 60;
  const QUIET = { "X-Axiom-Token": TOKEN, "X-Axiom-Background": "1" };

  // Her background is one flat, dark color. What can be reached from the edge of the picture
  // over such pixels is background; what is closed in by her outline is her. No box, no
  // border: outside her only a thin rim of glow stays. Out: blue, green, red, alpha, multiplied.
  function cutOut(rgba, width, height) {
    const count = width * height, light = new Float32Array(count), outside = new Uint8Array(count), todo = [];
    const corners = [0, width - 1, (count - width), count - 1].map((i) => [rgba[i * 4], rgba[i * 4 + 1], rgba[i * 4 + 2]]);
    const back = [0, 1, 2].map((c) => corners.map((p) => p[c]).sort((a, b) => a - b)[1]);
    for (let i = 0; i < count; i += 1) light[i] = Math.max(rgba[i * 4] - back[0], rgba[i * 4 + 1] - back[1], rgba[i * 4 + 2] - back[2], 0);
    const visit = (i) => { if (!outside[i] && light[i] < 26) { outside[i] = 1; todo.push(i); } };
    for (let x = 0; x < width; x += 1) { visit(x); visit(count - 1 - x); }
    for (let y = 0; y < height; y += 1) { visit(y * width); visit(y * width + width - 1); }
    while (todo.length) {
      const i = todo.pop(), x = i % width;
      if (x) visit(i - 1);
      if (x < width - 1) visit(i + 1);
      if (i >= width) visit(i - width);
      if (i < count - width) visit(i + width);
    }
    // Gaps closed in by her outline (between her legs, under an arm) are as dark as the
    // background. Small dark spots are shadows in her hair, and stay.
    const seen = new Uint8Array(count);
    for (let from = 0; from < count; from += 1) {
      if (outside[from] || seen[from] || light[from] >= GAP) continue;
      const spot = [];
      const look = (i) => { if (!outside[i] && !seen[i] && light[i] < GAP) { seen[i] = 1; spot.push(i); } };
      look(from);
      for (let at = 0; at < spot.length; at += 1) {
        const i = spot[at], x = i % width;
        if (x) look(i - 1);
        if (x < width - 1) look(i + 1);
        if (i >= width) look(i - width);
        if (i < count - width) look(i + width);
      }
      if (spot.length < count * 0.0006) continue;
      for (const i of spot) outside[i] = 1;
      for (let grown = 0; grown < 3; grown += 1) for (const i of spot.splice(0)) {  // up to her outline
        for (const next of [i - 1, i + 1, i - width, i + width]) if (next >= 0 && next < count && !outside[next] && light[next] < 26 + 14 * grown) { outside[next] = 1; spot.push(next); }
      }
    }
    // She is the biggest piece; the loose dashes of light beside her go.
    const piece = new Int32Array(count);
    let biggest = 0, size = 0, pieces = 0;
    for (let from = 0; from < count; from += 1) {
      if (outside[from] || piece[from]) continue;
      pieces += 1;
      let found = 0;
      const join = (i) => { if (!outside[i] && !piece[i]) { piece[i] = pieces; todo.push(i); } };
      join(from);
      while (todo.length) {
        const i = todo.pop(), x = i % width;
        found += 1;
        if (x) join(i - 1);
        if (x < width - 1) join(i + 1);
        if (i >= width) join(i - width);
        if (i < count - width) join(i + width);
      }
      if (found > size) { size = found; biggest = pieces; }
    }
    // How near her a pixel is: 3 on her, then 2, 1 for a thin rim of glow, else 0.
    const near = new Uint8Array(count);
    for (let i = 0; i < count; i += 1) near[i] = size && piece[i] === biggest ? 3 : 0;
    for (const step of [2, 1]) for (let i = 0; i < count; i += 1) {
      const x = i % width;
      if (!near[i] && ((x && near[i - 1] > step) || (x < width - 1 && near[i + 1] > step) || (i >= width && near[i - width] > step) || (i < count - width && near[i + width] > step))) near[i] = step;
    }
    const floor = height * FLOOR;
    const out = new Uint8Array(count * 4);
    for (let i = 0; i < count; i += 1) {
      if (!near[i]) continue;
      const x = i % width;
      const solid = near[i] === 3 && i / width < floor && !(x && near[i - 1] < 3) && !(x < width - 1 && near[i + 1] < 3) && !(i >= width && near[i - width] < 3);
      // The rim, and the ring of light she stands on, are only as solid as they are bright.
      const alpha = solid ? 0.96 : Math.min(0.96, Math.max(0, light[i] - 8) / 90);
      for (let c = 0; c < 3; c += 1) {
        // The dark behind the light is taken out, so no dark edge shows on a white page.
        const color = !solid && alpha ? Math.min(255, Math.max(0, (rgba[i * 4 + c] - back[c] * (1 - alpha)) / alpha)) : rgba[i * 4 + c];
        out[i * 4 + 2 - c] = Math.round(color * alpha);
      }
      out[i * 4 + 3] = Math.round(255 * alpha);
    }
    return out;
  }

  const once = (node, name) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("the clip did not play")), 15000);
    node.addEventListener(name, () => { clearTimeout(timer); resolve(); }, { once: true });
    node.addEventListener("error", () => { clearTimeout(timer); reject(new Error("the clip can't be read")); }, { once: true });
  });

  async function make({ clip, key }, height) {
    const answer = await fetch(`/api/avatar/clips/${clip}`, { headers: QUIET });
    if (!answer.ok) return;
    const video = document.createElement("video");
    video.muted = true; video.preload = "auto";
    const url = URL.createObjectURL(await answer.blob());
    try {
      const ready = once(video, "loadeddata");
      video.src = url;
      await ready;
      const width = Math.round(height * video.videoWidth / video.videoHeight);
      const frames = Math.max(1, Math.min(MOST_FRAMES, Math.floor(video.duration * FPS)));
      const canvas = document.createElement("canvas");
      canvas.width = width; canvas.height = height;
      const draw = canvas.getContext("2d", { willReadFrequently: true });
      draw.imageSmoothingQuality = "high";
      const all = new Uint8Array(width * height * 4 * frames);
      for (let i = 0; i < frames; i += 1) {
        const there = once(video, "seeked");
        video.currentTime = (i + 0.5) / FPS;
        await there;
        draw.drawImage(video, 0, 0, width, height);
        all.set(cutOut(draw.getImageData(0, 0, width, height).data, width, height), i * width * height * 4);
        await new Promise((resolve) => setTimeout(resolve, 15));  // the window stays quick meanwhile
      }
      const about = new URLSearchParams({ clip, key, width, height, fps: FPS });
      await fetch(`/api/avatar/companion?${about}`, { method: "POST", headers: { ...QUIET, "Content-Type": "application/octet-stream" }, body: all });
    } finally { URL.revokeObjectURL(url); }
  }

  async function run() {
    const height = Math.min(TALLEST, Math.round(TALL * (window.devicePixelRatio || 1)));
    const answer = await fetch(`/api/avatar/companion?height=${height}`, { headers: QUIET });
    if (!answer.ok) return;
    for (const item of (await answer.json()).missing) {
      try { await make(item, height); } catch (error) { console.warn(`Sam beside your windows: ${item.clip}: ${error.message}`); }
    }
  }

  window.AxiomCompanion = { cutOut, run };
  // Not while the app is starting: her voice and face come first.
  if (!location.hash) setTimeout(() => run().catch(() => {}), 8000);
})();
