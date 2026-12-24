"use strict";
// Her terminal: the commands you allowed in a chat, and what they print, while they run.
// Everything here is shown as plain text. The only things it can do are Stop and Clear.

// What a program printed, as a terminal would leave it: colours and cursor moves taken out,
// and a line that rewrites itself (a progress bar) kept as it was last.
function plainOutput(raw) {
  return raw
    .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b[@-Z\\-_]/g, "")
    .replace(/\r+\n/g, "\n")
    .split("\n").map((line) => line.replace(/\r+$/, "").split("\r").pop()).join("\n");
}

if (typeof document === "undefined") module.exports = { plainOutput };
else (() => {
  const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
  const $ = (id) => document.getElementById(id);
  const log = $("t-log");
  const empty = $("t-empty");
  const intro = empty.textContent;
  let after = 0;
  let epoch = "";
  let runs = new Map();

  async function call(method, path) {
    const response = await fetch(path, { method, headers: { "X-Axiom-Token": TOKEN, "X-Axiom-Background": "1" } });
    if (!response.ok) throw Object.assign(new Error(`Request failed (${response.status})`), { status: response.status });
    return response.json();
  }

  function part(parent, tag, name, text = "") {
    const node = document.createElement(tag);
    node.className = name;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function wipe(message) {
    runs = new Map();
    after = 0;
    empty.textContent = message;
    log.replaceChildren(empty);
  }

  function show(event) {
    if (event.kind === "start") {
      empty.remove();
      const box = part(log, "section", "t-run");
      part(box, "div", "t-place", `${new Date(event.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}  ${event.place}`);
      part(box, "div", "t-command", event.text);
      runs.set(event.id, { box, output: part(box, "pre", "t-output"), raw: "" });
      return null;
    }
    const run = runs.get(event.id);
    if (!run) return null;  // its start was already dropped to save memory
    if (event.kind === "output") { run.raw += event.text; return run; }
    part(run.box, "div", event.ok ? "t-end" : "t-end bad", `[${event.text}]`);
    return null;
  }

  async function look() {
    let wait = 400;
    try {
      let data = await call("GET", `/api/terminal?after=${after}`);
      if (data.epoch !== epoch) {
        if (epoch) { wipe(intro); data = await call("GET", "/api/terminal?after=0"); }
        epoch = data.epoch;
      }
      const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
      const changed = new Set();
      for (const event of data.events) { const run = show(event); if (run) changed.add(run); }
      for (const run of changed) run.output.textContent = plainOutput(run.raw);
      after = data.last;
      $("t-stop").hidden = !data.running.length;
      $("t-status").textContent = data.running.length ? "Running…" : "Nothing running";
      if (atEnd && data.events.length) log.scrollTop = log.scrollHeight;
      if (document.hidden) wait = 1500;
    } catch (error) {
      wait = 2000;
      $("t-stop").hidden = true;
      if (error.status === 423) { wipe("Locked. Unlock in the full app to see this again."); epoch = ""; $("t-status").textContent = "Locked"; }
      else $("t-status").textContent = "The app isn't answering";
    }
    setTimeout(look, wait);
  }

  $("t-stop").addEventListener("click", () => call("POST", "/api/terminal/stop").catch(() => {}));
  $("t-clear").addEventListener("click", () => call("POST", "/api/terminal/clear").catch(() => {}));
  fetch("/api/state", { headers: { "X-Axiom-Token": TOKEN, "X-Axiom-Background": "1" } }).then((r) => r.json()).then((data) => {
    const name = (data.settings?.assistant_name || "").trim();
    if (name) $("t-title").textContent = `${name}'s terminal`;
  }).catch(() => {});
  look();
})();
