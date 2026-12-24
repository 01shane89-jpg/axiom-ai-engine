"use strict";
// The assistant from the shoulders up on the phone page (door_look.js), from the copy closeup.py
// keeps: a still picture, and small pictures of the part that moves, drawn over it. One loop is
// quiet, one is talking. The lips move while there is sound; they don't spell the words.

const DoorFace = (() => {
  const FPS = 25, AHEAD = 5, EASE_MS = 130;
  const QUIET = 0.012;   // loudness under which the mouth closes
  const HOLD_MS = 110;   // but not for the short gaps inside a word

  // A loop played forwards, then backwards, so it never jumps. Only the next few pictures are held
  // unpacked: all of them would be more memory than an iPhone gives a page.
  class Loop {
    constructor(bytes) {
      const view = new DataView(bytes);
      this.jpegs = [];
      for (let at = 0; at + 4 <= bytes.byteLength;) {
        const length = view.getUint32(at, true);
        this.jpegs.push(new Blob([new Uint8Array(bytes, at + 4, length)], { type: "image/jpeg" }));
        at += 4 + length;
      }
      this.ready = new Map();
      this.step = 0;
      this.last = null;
    }

    at(step) { const n = this.jpegs.length, turn = step % (2 * n - 2 || 1); return turn < n ? turn : 2 * n - 2 - turn; }

    show(step) {
      this.step = Math.max(this.step, step);
      for (let next = this.step; next <= this.step + AHEAD; next += 1) {
        if (this.ready.has(next)) continue;
        this.ready.set(next, null);
        createImageBitmap(this.jpegs[this.at(next)]).then((picture) => { if (this.ready.has(next)) this.ready.set(next, picture); else picture.close(); }).catch(() => {});
      }
      for (const [old, picture] of this.ready) {
        if (old > this.step) continue;
        if (picture) { if (this.last !== picture) this.last?.close(); this.last = picture; }
        if (old < this.step || picture) this.ready.delete(old);
      }
      return this.last;
    }

    close() { for (const picture of this.ready.values()) picture?.close(); this.ready.clear(); this.last?.close(); this.last = null; }
  }

  const state = { info: null, still: null, idle: null, talk: null, raf: 0, from: 0, talked: 0, amount: 0, heard: -1e9, then: 0, turn: 0, calm: false };

  async function get(name) {
    const response = await fetch(`/api/look/closeup-${name}`);
    if (!response.ok) throw new Error(String(response.status));
    return response;
  }

  function draw(now) {
    state.raf = requestAnimationFrame(draw);
    const passed = Math.min(100, now - state.then);
    state.then = now;
    const canvas = $("stage-face"), pen = canvas.getContext("2d");
    if (state.talk && DoorTalk.loudness() > QUIET) state.heard = now;
    const talking = now - state.heard < HOLD_MS ? 1 : 0;
    const by = passed / EASE_MS;
    state.amount = Math.max(0, Math.min(1, state.amount + (talking ? by : -by)));
    const [x, y, right, low] = state.info.box, place = [x, y, right - x, low - y];
    const quiet = state.idle.show(Math.floor((now - state.from) * FPS / 1000));
    if (quiet) pen.drawImage(quiet, ...place);
    if (state.amount > 0) {
      state.talked += passed;
      const words = state.talk.show(Math.floor(state.talked * FPS / 1000));
      if (words) { pen.globalAlpha = state.amount; pen.drawImage(words, ...place); pen.globalAlpha = 1; }
    }
  }

  function stop() { cancelAnimationFrame(state.raf); state.raf = 0; }

  function run() {
    stop();
    if (!state.idle || state.calm || document.hidden) return;
    state.then = performance.now();
    state.raf = requestAnimationFrame(draw);
  }

  document.addEventListener("visibilitychange", () => { if (state.turn && !$("stage-face").hidden) run(); });

  return {
    // Shows the close-up. False when it can't, and then the page shows something else.
    async show(info, calm) {
      const turn = state.turn += 1;
      Object.assign(state, { info, calm });
      try {
        if (!state.still) {
          const still = await createImageBitmap(await (await get("still")).blob());
          if (turn !== state.turn) return true;
          state.still = still;
          const canvas = $("stage-face");
          [canvas.width, canvas.height] = info.size;
          canvas.getContext("2d").drawImage(still, 0, 0, ...info.size);
        }
        $("stage-face").hidden = false;
        if (calm) return true;
        if (!state.idle) {
          const idle = new Loop(await (await get("idle")).arrayBuffer());
          if (turn !== state.turn) return true;
          state.idle = idle;
          state.from = performance.now();
        }
        run();
      } catch (error) {
        if (turn === state.turn && !state.still) return false;
        return true;  // the still picture is there
      }
      if (info.talk && !state.talk) get("talk").then((got) => got.arrayBuffer()).then((bytes) => { if (turn === state.turn) state.talk = new Loop(bytes); }).catch(() => {});
      return true;
    },
    hide() { state.turn += 1; stop(); $("stage-face").hidden = true; },
    // Signed out: nothing of it stays in the page.
    forget() {
      this.hide();
      state.idle?.close(); state.talk?.close(); state.still?.close();
      Object.assign(state, { still: null, idle: null, talk: null, amount: 0 });
      const canvas = $("stage-face");
      canvas.width = canvas.height = 1;
    },
  };
})();
