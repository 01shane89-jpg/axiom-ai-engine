"use strict";
// The panel beside OSAP, in the OSAP desktop program. OSAP's own page can't reach this one: the
// program reads the OSAP screen only when the person presses "Add what's open", and hands the
// text over with AxiomOsap.add. It goes in as a file of this chat, so it is material to read,
// never instructions (attachments.py). Every chat here is private (store.create).
// window.samMap is the program's: the public layers she may ask for (none outside its sandbox), and one command at a time.
const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
const $ = (id) => document.getElementById(id);
function el(tag, props = {}, ...children) { // richtext.js builds with this too
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
}

const showToast = (text) => { $("o-status").textContent = text; $("o-status").hidden = false; }; // richtext.js, when copying fails

const AxiomOsap = (() => {
  const MAX_ITEMS = 5;
  let items = [], chat = null, run = null, locked = false;

  async function call(method, path, body, raw = false) {
    const response = await fetch(path, { method, headers: { "X-Axiom-Token": TOKEN, ...(body === undefined ? {} : { "Content-Type": raw ? "application/octet-stream" : "application/json" }) }, body: body === undefined ? undefined : raw ? body : JSON.stringify(body) });
    const payload = await response.json().catch(() => ({}));
    if (response.ok) return payload;
    if (response.status === 423) lock(true);
    throw Object.assign(new Error(payload.error || `Request failed (${response.status}).`), { status: response.status });
  }

  function put(node) {
    $("o-empty").hidden = true;
    const log = $("o-log");
    const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    log.append(node);
    if (atEnd) log.scrollTop = log.scrollHeight;
    return node;
  }
  function status(text) { $("o-status").textContent = text; $("o-status").hidden = !text; }
  function busy() { $("o-stop").hidden = !run; $("o-send").hidden = Boolean(run); $("o-new").disabled = Boolean(run); }

  function lock(now) {
    locked = now;
    $("o-locked").hidden = !now;
    if (now) window.dispatchEvent(new Event("sam-locked"));
    $("o-log").hidden = $("o-form").hidden = now;
    if (now) clear();
  }

  // ---- what was added from OSAP -------------------------------------------------------
  function render() {
    $("o-items").hidden = !items.length;
    $("o-items").replaceChildren(...items.map((item) => el("li", { class: item.error ? "bad" : "" },
      el("span", { text: item.title, title: item.title }),
      el("small", { text: item.error || (item.id ? `${item.chars.toLocaleString("en-US")} characters` : "Reading…"), role: item.error ? "alert" : undefined }),
      el("button", { type: "button", text: "✕", "aria-label": `Remove ${item.title}`, onclick: () => remove(item) }))));
  }
  function remove(item) {
    items = items.filter((other) => other !== item);
    item.removed = true;
    if (item.id) call("DELETE", `/api/attachments/${item.id}`).catch(() => {});
    render();
  }
  function add({ title, text } = {}) {
    if (locked || !String(text || "").trim()) return false;
    if (items.length >= MAX_ITEMS) { status(`Up to ${MAX_ITEMS} things fit in one message.`); return false; }
    const item = { title: String(title || "OSAP").replace(/\s+/g, " ").trim().slice(0, 90) || "OSAP" };
    items.push(item);
    // A dot in a headline would read as a file ending, and "/" as a folder.
    const name = `${item.title.replace(/[./\\]+/g, " ").trim() || "OSAP"}.txt`;
    item.done = call("POST", `/api/attachments?name=${encodeURIComponent(name)}`, new Blob([String(text)]), true)
      .then((saved) => { Object.assign(item, { id: saved.id, chars: saved.chars }); if (item.removed) call("DELETE", `/api/attachments/${item.id}`).catch(() => {}); })
      .catch((error) => { item.error = error.message; })
      .finally(render);
    render();
    status("");
    $("o-input").focus();
    return true;
  }

  // ---- one question -------------------------------------------------------------------
  async function post(body) {
    if (!chat) chat = (await call("POST", "/api/conversations", { osap: true })).id;
    const send = () => call("POST", `/api/conversations/${chat}/messages`, body);
    try { return await send(); }
    catch (error) {
      if (error.status !== 409 || !/start the engine/i.test(error.message)) throw error;
      status("Starting the model…");
      await call("POST", "/api/engine/start", {});
      for (let i = 0; i < 180; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        const { engine } = await call("GET", "/api/state");
        if (engine.state === "ready") return send();
        if (engine.state === "error") throw new Error(engine.error || "The model could not start.");
      }
      throw new Error("The model took too long to start.");
    }
  }

  async function ask(text) {
    run = { id: null, stopped: false };
    busy();
    status("Thinking…");
    await Promise.all(items.map((item) => item.done));
    const sent = items.filter((item) => item.id);
    items = [];
    render();
    put(el("p", { class: "o-you", text }));
    if (sent.length) put(el("p", { class: "o-from", text: `With: ${sent.map((item) => item.title).join(", ")}` }));
    const box = el("div", { class: "o-sam" });
    const write = (words) => { if (!box.isConnected) put(box); const log = $("o-log"); const end = log.scrollHeight - log.scrollTop - log.clientHeight < 80; box.replaceChildren(renderText(words)); if (end) log.scrollTop = log.scrollHeight; };
    try {
      const layers = await Promise.resolve(window.samMap?.layers()).catch(() => null);
      const { run_id } = await post({ text, files: sent.map((item) => item.id), ...(layers?.length ? { osap_layers: layers } : {}) });
      run.id = run_id;
      if (run.stopped) call("POST", `/api/runs/${run_id}/stop`).catch(() => {});
      let after = 0;
      for (;;) {
        const result = await call("GET", `/api/runs/${run_id}/events?after=${after}&wait=20`);
        for (const event of result.events) {
          after = event.seq;
          if (event.type === "draft" || event.type === "final") write(event.text);
          else if (event.type === "draft_cleared") box.remove();
          else if (event.type === "step") status(event.summary);
          else if (event.type === "osap_map") await moveMap(event, run_id);
          else if (event.type === "error") put(el("p", { class: "o-error", role: "alert", text: event.text }));
          else if (event.type === "approval_needed") askCard(event, run_id);
          else if (event.type === "approval_answered") document.getElementById(`ask-${event.approval_id}`)?.remove();
        }
        if (result.done && !result.events.length) break;
      }
    } catch (error) {
      if (error.status !== 423) {
        put(el("p", { class: "o-error", role: "alert", text: error instanceof TypeError ? "Sam closed. Open her again, then ask once more." : error.message }));
        if (!run.id) { items = [...sent, ...items]; $("o-input").value = text; render(); } // nothing was sent: keep it for another try
      }
    }
    run = null;
    $("o-asks").replaceChildren();
    status("");
    busy();
  }

  async function moveMap(event, runId) {
    const result = await window.samMap.run({ action: event.action, place: event.place, layer: event.layer }).catch(() => ({ ok: false, text: "OSAP didn't answer." }));
    put(el("p", { class: "o-from", text: result.text }));
    await call("POST", `/api/runs/${runId}/map/${event.map_id}`, { ok: result.ok === true, text: String(result.text || "") }).catch(() => {});
  }

  function askCard(event, runId) {
    const buttons = el("div");
    const button = (label, decision, kind) => el("button", { type: "button", class: kind, text: label, onclick: async () => {
      for (const other of buttons.children) other.disabled = true;
      try { await call("POST", `/api/runs/${runId}/approvals/${event.approval_id}`, { decision }); }
      catch (error) { put(el("p", { class: "o-error", role: "alert", text: error.message })); }
    } });
    buttons.append(button("Don't", "deny", ""), button("Allow", "allow", "primary"));
    $("o-asks").append(el("section", { class: "o-ask", id: `ask-${event.approval_id}` }, el("h2", { text: `OK for ${document.title} to do this?` }), el("p", { text: event.request_kind === "command" ? `Run in ${event.folder}:\n${event.command}` : event.command }), buttons));
  }

  function clear() {
    for (const item of [...items]) remove(item);
    chat = null;
    for (const node of [...$("o-log").children]) if (node.id !== "o-empty") node.remove();
    $("o-empty").hidden = false;
    status("");
  }

  async function start() {
    const state = await call("GET", "/api/state");
    const name = (state.settings?.assistant_name || "Sam").trim() || "Sam";
    document.title = name;
    for (const node of document.querySelectorAll("[data-name]")) node.textContent = name;
    lock(Boolean(state.guard?.locked));
  }

  $("o-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("o-input").value.trim();
    if (run || locked) return;
    if (!text) { if (items.length) status("Type a question to go with it."); $("o-input").focus(); return; }
    $("o-input").value = "";
    ask(text);
  });
  $("o-input").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("o-form").requestSubmit(); } });
  $("o-stop").addEventListener("click", () => { if (!run) return; run.stopped = true; status("Stopping…"); if (run.id) call("POST", `/api/runs/${run.id}/stop`).catch(() => {}); });
  $("o-new").addEventListener("click", () => { clear(); $("o-input").focus(); });
  // Locked or unlocked in her own window meanwhile.
  window.addEventListener("focus", () => { if (!run) call("GET", "/api/guard").then((guard) => { if (guard.locked !== locked) lock(Boolean(guard.locked)); }).catch(() => {}); });
  busy();
  start().catch((error) => { if (error.status !== 423) put(el("p", { class: "o-error", role: "alert", text: error.message })); });
  const show = (chatting) => { $("o-log").hidden = $("o-form").hidden = !chatting; };
  return { add, call, show, busy: () => Boolean(run), locked: () => locked };
})();
