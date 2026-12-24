"use strict";
// Starts Sam's gestures while a piece of an answer plays, each at its own moment in the sound
// (planned by the server, gesture_plan.py). Used by the main window and the phone page.

const SamMoves = (() => {
  const LATE = 0.6;     // s: past this the word has gone by, so the gesture is left out
  const CHECK = 200;    // ms between looks at the sound, as it can pause for her face
  let playing = 0;

  // "concern@0.00,question@7.42" -> [{ name, at }], in order; anything else is ignored.
  function read(plan) {
    return String(plan || "").split(",").map((part) => /^([a-z]+)@(\d+(?:\.\d+)?)$/.exec(part.trim())).filter(Boolean)
      .map((match) => ({ name: match[1], at: Number(match[2]) })).sort((a, b) => a.at - b.at);
  }

  // clock: seconds of the sound played so far, or null once it is over or was stopped.
  // A new piece replaces the plan of the one before.
  function follow(plan, clock, act) {
    const mine = ++playing, moves = read(plan);
    (function look() {
      const now = mine === playing && moves.length ? clock() : null;
      if (now === null) return;
      while (moves.length && moves[0].at <= now + 0.01) {
        const move = moves.shift();
        if (now - move.at <= LATE) act(move.name);
      }
      if (moves.length) setTimeout(look, Math.min(CHECK, Math.max(10, (moves[0].at - now) * 1000)));
    })();
  }

  return { read, follow };
})();

if (typeof module !== "undefined") module.exports = SamMoves;
