"use strict";
// How the assistant looks on the phone page (door.js): from the shoulders up when the computer has
// that (door_face.js), else the full-body clips made there, or the still picture. The clips are finished films, so the lips don't follow the words here; the
// computer's own window does that with its graphics card.

const DoorLook = (() => {
  const SHIFT_AFTER = [14000, 28000];  // ms of rest before a posture shift, at random
  const MOVE_GAP = 1800;               // ms of rest between two gestures (see APART in gesture_plan.py)
  const state = { can: { clips: [], still: "", closeup: null }, on: false, urls: {}, clip: "", once: "", ended: 0, shiftAt: 0, turn: 0 };
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");

  const rest = () => state.can.clips[0] || "";  // the server names the resting clip first
  const any = () => Boolean(state.can.closeup || state.can.clips.length || state.can.still);
  const keep = (on) => { try { localStorage.setItem("look", on ? "" : "off"); } catch (error) { /* private window */ } };

  function still(shown) {
    const picture = $("stage-still");
    if (shown && state.can.still && !picture.getAttribute("src")) picture.src = `/api/look/${state.can.still}`;
    picture.hidden = !(shown && state.can.still);
  }

  // Two layers, so one clip fades into the next.
  function play(name, once) {
    const url = state.urls[name];
    if (!url || !state.on) return false;
    const layers = [...$("stage").querySelectorAll("video")];
    const next = layers.find((video) => !video.classList.contains("on")) || layers[0], last = layers.find((video) => video !== next);
    state.clip = name; state.once = once ? name : "";
    next.onended = once ? () => { state.ended = performance.now(); restNow(); } : null;
    next.loop = !once;
    next.src = url;
    next.play().then(() => {
      if (state.clip !== name) return;
      next.classList.add("on"); last.classList.remove("on");
      still(false);
      setTimeout(() => { if (!last.classList.contains("on")) last.pause(); }, 400);
    }).catch(() => {
      // An iPhone saving power doesn't start films by itself: show the picture until a tap.
      if (state.clip !== name) return;
      state.clip = state.once = "";
      if (!layers.some((video) => video.classList.contains("on"))) still(true);
    });
    return true;
  }

  function restNow() {
    state.once = "";
    state.shiftAt = performance.now() + SHIFT_AFTER[0] + Math.random() * (SHIFT_AFTER[1] - SHIFT_AFTER[0]);
    return play(rest(), false);
  }

  // The resting clip first, then the others one at a time, so the picture is there soon on a slow line.
  async function load() {
    const turn = state.turn;
    if (state.can.closeup) {
      if (await DoorFace.show(state.can.closeup, calm.matches) || turn !== state.turn) return;
      state.can.closeup = null;
    }
    if (calm.matches || !rest()) { still(true); return; }
    for (const name of state.can.clips) {
      if (!state.urls[name]) {
        try {
          const response = await fetch(`/api/look/${name}`);
          if (!response.ok) throw new Error(String(response.status));
          const film = await response.blob();
          if (turn !== state.turn) return;
          state.urls[name] = URL.createObjectURL(film);
        } catch (error) {
          if (turn !== state.turn) return;
          if (name === rest()) { still(true); return; }
          continue;  // she just doesn't make that move
        }
      }
      if (name === rest() && !state.clip) restNow();
    }
  }

  function show(on) {
    state.turn += 1;
    state.on = on && any();
    $("stage").hidden = !state.on;
    $("see").setAttribute("aria-pressed", String(state.on));
    if (state.on) load();
    else {
      DoorFace.hide();
      state.clip = state.once = "";
      for (const video of $("stage").querySelectorAll("video")) { video.pause(); video.classList.remove("on"); }
    }
    bottom(true);
  }

  setInterval(() => {
    if (!state.on || document.hidden || state.once || !state.clip || performance.now() < state.shiftAt || DoorTalk.mode() === "speaking") return;
    if (!play(state.can.clips.find((name) => name.endsWith("shift")), true)) state.shiftAt = Infinity;
  }, 500);

  return {
    wire() {
      $("see").addEventListener("click", () => { keep(true); show(true); });
      $("stage-hide").addEventListener("click", () => { keep(false); show(false); $("see").focus(); });
      document.addEventListener("click", () => { if (state.on && !state.clip && state.urls[rest()]) restNow(); });
      document.addEventListener("visibilitychange", () => { if (!document.hidden && state.on && state.clip) restNow(); });
    },
    // look: what the server says there is to show this person.
    offer(look, who) {
      state.can = { clips: look?.clips || [], still: look?.still || "", closeup: look?.closeup || null };
      $("see").disabled = !any();
      $("see").setAttribute("aria-label", any() ? `Show ${who}` : who);
      $("stage").setAttribute("aria-label", who);
      let kept = "";
      try { kept = localStorage.getItem("look") || ""; } catch (error) { /* private window */ }
      show(kept !== "off");
    },
    // One gesture, called when its words are about to be said (moves.js).
    move(name) {
      if (!name || !state.on || state.once || performance.now() - state.ended < MOVE_GAP) return;
      const known = [name, ...(["count", "explain"].includes(name) ? ["explain", "talk"] : [])].find((clip) => state.urls[clip]);
      if (known) play(known, true);
    },
    // Signed out: nothing of it stays in the page.
    off() {
      show(false);
      for (const url of Object.values(state.urls)) URL.revokeObjectURL(url);
      state.urls = {};
      DoorFace.forget();
      state.can = { clips: [], still: "", closeup: null };
      for (const video of $("stage").querySelectorAll("video")) video.removeAttribute("src");
      $("stage-still").removeAttribute("src");
    },
  };
})();
