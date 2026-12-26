"use strict";
// The assistant on a phone or another computer (door.py). Everything from the model is set
// with textContent, never as HTML. What a person may do is decided by the server.

const $ = (id) => document.getElementById(id);
const wide = window.matchMedia("(min-width: 761px)");
const now = { me: null, chat: "", run: "", mode: "idle", joining: false };

async function api(method, path, body) {
  const options = { method };
  if (method !== "GET") { const file = body instanceof Blob; options.headers = { "Content-Type": file ? "application/octet-stream" : "application/json" }; options.body = file ? body : JSON.stringify(body || {}); }
  let response;
  try { response = await fetch(path, options); }
  catch (error) { throw Object.assign(new Error(`Can't reach ${name()}. Check that Tailscale is on and that the computer is awake.`), { away: true }); }
  const data = await response.json().catch(() => ({}));
  if (data.closed) { location.replace(`/?closed${location.hash}`); throw new Error(data.error); }  // the starter's page (starter.py)
  if (response.status === 401) { start(); throw new Error("Sign in again."); }
  if (!response.ok) throw Object.assign(new Error(data.error || `${name()} isn't answering (${response.status}). Is the app open on the computer?`), { away: response.status >= 502 });
  return data;
}

const name = () => now.me?.assistant || "Sam";

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "text") node.textContent = value;
    else if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children.filter(Boolean));
  return node;
}

// ``` blocks, **bold** and `code`, built as elements. "links" holds the addresses that may be
// pressed: a course file's own and those an internet search returned, never one the model wrote.
function answer(text, links = []) {
  const box = el("div", { class: "answer" });
  String(text || "").split(/```[a-zA-Z0-9_+-]*\n?/).forEach((part, index) => {
    if (!part.trim()) return;
    if (index % 2) { box.append(el("pre", { text: part.replace(/\n$/, "") })); return; }
    for (const para of part.split(/\n{2,}/)) {
      if (!para.trim()) continue;
      const p = el("p");
      for (const piece of para.trim().split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]\n]+\]\(https:\/\/[^)\s]+\))/)) {
        const link = /^\[([^\]]+)\]\((https:\/\/[^)\s]+)\)$/.exec(piece);
        if (link && links.includes(link[2])) p.append(el("a", { href: link[2], target: "_blank", rel: "noopener noreferrer", text: link[1] }));
        else if (/^\*\*[^*]+\*\*$/.test(piece)) p.append(el("strong", { text: piece.slice(2, -2) }));
        else if (/^`[^`]+`$/.test(piece)) p.append(el("code", { text: piece.slice(1, -1) }));
        else p.append(piece);
      }
      box.append(p);
    }
  });
  return box;
}

// What a course step shows with its text: a picture, and buttons under the newest answer.
const urls = (shown) => shown.find((event) => event.type === "links")?.urls || [];

function extras(shown, live) {
  const box = el("div", { class: "extras" });
  for (const event of shown) {
    if (event.type === "picture") {
      const picture = el("img", { alt: event.alt || "", src: `/api/courses/${event.course}/pictures/${event.file}` });
      picture.addEventListener("load", () => bottomOf(box.previousElementSibling || box));
      picture.addEventListener("error", () => picture.replaceWith(el("p", { class: "doing", text: `Picture missing: ${event.alt || event.file}` })));
      box.append(picture);
    } else if (event.type === "choices" && live) {
      box.append(el("div", { class: "choices", role: "group", "aria-label": "Answers" }, ...event.choices.map((choice) => el("button", { type: "button", text: choice, onclick: () => say(choice) }))));
    }
  }
  return box.childElementCount ? box : null;
}

// ---- signing in ------------------------------------------------------------------------
function gate(title, text, { form = false, code = false, retry = false, allow = false } = {}) {
  now.run = "";
  DoorTalk.end();
  DoorLook.off();
  DoorRoom.close();
  $("app").hidden = true;
  $("gate").hidden = false;
  $("gate-title").textContent = title;
  $("gate-text").textContent = text;
  $("gate-form").hidden = !form;
  $("gate-allow").hidden = !allow;
  $("code-row").hidden = !code;
  $("code").required = code;
  $("password-label").textContent = code ? "Choose a password (10 characters or more)" : "Password";
  $("password").autocomplete = code ? "new-password" : "current-password";
  $("password").value = "";
  $("gate-go").textContent = code ? "Set password and sign in" : "Sign in";
  $("gate-retry").hidden = !retry;
  $("gate-error").textContent = "";
  AxiomAvatar.mount($("gate-swarm"), () => (retry ? "off" : "idle"));
}

async function start() {
  try { now.me = await api("GET", "/api/me"); }
  catch (error) { gate("Not connected", error.message, { retry: true }); return; }
  document.title = name();
  now.joining = !now.me.joined;
  $("who").value = now.me.name;
  if (now.joining) { gate(`Hi ${now.me.name}`, "Type the one-time code you were given, then choose your own password.", { form: true, code: true }); return; }
  if (!now.me.signed_in) { gate(`Hi ${now.me.name}`, `Sign in to talk with ${name()}.`, { form: true }); return; }
  // Opened by the frame on the owner's own website (reel.js), which can't sign in by itself.
  if (location.hash === "#reel" && window.opener && now.me.role === "owner") { gate("Connect the reel page", "Claude and ChatGPT will answer there for you in this browser.", { allow: true }); return; }
  $("gate").hidden = true;
  $("app").hidden = false;
  $("list-title").textContent = name();
  $("me").textContent = now.me.name;
  $("text").placeholder = `Message ${name()}`;
  AxiomAvatar.mount($("chat-swarm"), () => (now.me.ready ? DoorTalk.mode() || now.mode : "off"));
  DoorTalk.offer(now.me.talk);
  DoorLook.offer(now.me.look, name());
  if (wide.matches) blank(); else show("list");
  loadChats();
  DoorRoom.offer(now.me.role === "owner");
}

$("gate-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("gate-go").disabled = true;
  $("gate-error").textContent = "";
  try {
    await api("POST", now.joining ? "/api/join" : "/api/sign-in", { password: $("password").value, ...(now.joining ? { code: $("code").value } : {}) });
    $("password").value = ""; $("code").value = "";
    await start();
  } catch (error) { $("gate-error").textContent = error.message; }
  $("gate-go").disabled = false;
});
$("gate-retry").addEventListener("click", start);
$("gate-allow").addEventListener("click", async () => {
  try {
    const { code } = await api("POST", "/api/reel/link");
    window.opener.postMessage({ type: "sam-reel-code", code }, location.origin);  // only this app's own frame can receive it
    window.close();
  } catch (error) { $("gate-error").textContent = error.message; }
});
$("sign-out").addEventListener("click", async () => { try { await api("POST", "/api/sign-out"); } catch (error) { /* shown by start */ } start(); });

// ---- chats --------------------------------------------------------------------------------
function show(view) {
  document.body.dataset.view = view;
  if (view !== "room") DoorRoom.close();
}

function when(iso) {
  const date = new Date(iso);
  return date.toDateString() === new Date().toDateString() ? date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : date.toLocaleDateString([], { month: "short", day: "numeric" });
}

async function loadChats() {
  let chats;
  try { ({ chats } = await api("GET", "/api/chats")); }
  catch (error) { $("chats").replaceChildren(el("li", { class: "none", text: error.message })); return; }
  $("chats").replaceChildren(...(chats.length ? chats.map((chat) => {
    const button = el("button", { type: "button", onclick: () => open(chat.id) }, el("span", { text: chat.title }), el("span", { text: chat.working ? "Working" : when(chat.updated_at) }));
    if (chat.id === now.chat) button.setAttribute("aria-current", "true");
    return el("li", {}, button);
  }) : [el("li", { class: "none", text: "No chats yet." })]));
}

function blank() {
  DoorTalk.end();
  now.chat = ""; now.run = "";
  $("title").textContent = "New chat";
  $("delete").hidden = true;
  $("messages").replaceChildren(el("p", { class: "doing", text: now.me.ready ? `Ask ${name()} anything.` : `${name()}'s model isn't running on the computer right now.` }));
  working(false);
  show("chat");
}

async function open(id) {
  let chat;
  try { chat = await api("GET", `/api/chats/${id}`); }
  catch (error) { problem(error.message); return; }
  DoorTalk.end();
  now.chat = id; now.run = "";
  $("title").textContent = chat.title;
  $("delete").hidden = false;
  $("messages").replaceChildren();
  chat.turns.forEach((turn, index) => {
    const shown = turn.shown || [];
    const more = extras(shown, index === chat.turns.length - 1 && !chat.active_run);
    $("messages").append(mine(turn.user), answer(turn.final, urls(shown)), ...(more ? [more] : []));
  });
  show("chat");
  loadChats();
  if (chat.active_run) { $("messages").append(mine(chat.asking)); follow(chat.active_run); } else working(false);
  bottom(true);
}

const mine = (text) => el("div", { class: "mine" }, el("div", { text }));

function bottom(force) {
  const box = $("messages");
  if (force || box.scrollHeight - box.scrollTop - box.clientHeight < 160) box.scrollTop = box.scrollHeight;
}

// Whoever is reading the newest words keeps seeing them when the room for the chat changes.
let low = true;
$("messages").addEventListener("scroll", () => { const box = $("messages"); low = box.scrollHeight - box.scrollTop - box.clientHeight < 40; });
new ResizeObserver(() => { if (low) bottom(true); }).observe($("messages"));

// A long step is read from its first line, so it stays on screen when its picture arrives.
function bottomOf(first) {
  const box = $("messages");
  if (box.lastElementChild !== first.nextElementSibling && box.lastElementChild !== first) return;
  const start = first.previousElementSibling || first;
  box.scrollTop += Math.min(start.getBoundingClientRect().top - box.getBoundingClientRect().top - 12, box.scrollHeight);
}

function problem(text) { $("messages").append(el("p", { class: "error", role: "alert", text })); show("chat"); bottom(true); }

function working(on) {
  now.mode = on ? "thinking" : "idle";
  $("send").hidden = on;
  $("stop").hidden = !on;
}

$("new").addEventListener("click", () => { blank(); loadChats(); $("text").focus(); });
$("back").addEventListener("click", () => { DoorTalk.end(); now.run = ""; now.chat = ""; show("list"); loadChats(); });
$("delete").addEventListener("click", async () => {
  if ($("delete").dataset.sure !== now.chat) {
    $("delete").dataset.sure = now.chat;
    $("delete").textContent = "Tap again to delete";
    setTimeout(() => { $("delete").dataset.sure = ""; $("delete").textContent = "Delete"; }, 4000);
    return;
  }
  DoorTalk.end();
  try { await api("DELETE", `/api/chats/${now.chat}`); } catch (error) { problem(error.message); return; }
  if (wide.matches) blank(); else show("list");
  loadChats();
});

// ---- talking --------------------------------------------------------------------------------
function grow() { const box = $("text"); box.style.height = "auto"; box.style.height = `${box.scrollHeight + 2}px`; }
$("text").addEventListener("input", grow);
$("text").addEventListener("keydown", (event) => {
  // On a computer Enter sends. On a phone it makes a new line and Send sends.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && window.matchMedia("(pointer: fine)").matches) { event.preventDefault(); $("composer").requestSubmit(); }
});

$("composer").addEventListener("submit", (event) => { event.preventDefault(); say($("text").value.trim(), true); });

// The chat being talked in, made now if there is none yet.
async function thisChat() {
  if (!now.chat) { now.chat = (await api("POST", "/api/chats")).id; now.fresh = now.chat; }
  return now.chat;
}

async function say(text, typed = false, spoken = false) {
  if (!text || now.mode === "thinking") return;
  if (!spoken) DoorTalk.quiet();
  working(true);
  try {
    await thisChat();
    const fresh = now.fresh === now.chat;
    const { run_id } = await api("POST", `/api/chats/${now.chat}/messages`, { text, spoken });
    now.fresh = "";
    if (typed) { $("text").value = ""; grow(); }
    document.querySelectorAll(".choices").forEach((old) => old.remove());
    if (fresh) { $("messages").replaceChildren(); $("title").textContent = text.split("\n")[0].slice(0, 60); $("delete").hidden = false; }
    $("messages").append(mine(text));
    bottom(true);
    follow(run_id, DoorTalk.voice(spoken));
  } catch (error) { working(false); problem(error.message); DoorTalk.again(); }
}
$("stop").addEventListener("click", async () => { DoorTalk.quiet(); if (now.run) try { await api("POST", `/api/runs/${now.run}/stop`); } catch (error) { problem(error.message); } });

function askCard(event, runId) {
  const card = el("section", { class: "ask", id: event.approval_id, "aria-label": "Approval" });
  const decide = async (decision) => {
    for (const button of card.querySelectorAll("button")) button.disabled = true;
    try { await api("POST", `/api/runs/${runId}/approvals/${event.approval_id}`, { decision }); }
    catch (error) { card.querySelector(".row").replaceChildren(el("p", { class: "error", role: "alert", text: error.message })); }
  };
  const titles = { claude: `${name()} wants to send this to Claude`, file: "OK to make this change?", plugin: `${name()} wants to use the ${event.folder} plugin` };
  card.append(el("h3", { text: titles[event.request_kind] || `${name()} wants to run this on the computer${event.folder ? `, in ${event.folder}` : ""}${event.cwd && event.cwd !== "." ? `/${event.cwd}` : ""}` }),
    el("pre", { text: event.command }),
    ...(event.warnings || []).map((text) => el("p", { class: "warning", text })),
    el("div", { class: "row" },
      el("button", { type: "button", class: "primary", text: event.request_kind === "claude" ? "Send to Claude" : "Allow once", onclick: () => decide("allow") }),
      el("button", { type: "button", text: "Don't allow", onclick: () => decide("deny") })));
  return card;
}

// voice: what says the answer out loud as it is written, or null (door_talk.js).
async function follow(runId, voice = null) {
  now.run = runId;
  working(true);
  const doing = el("p", { class: "doing", role: "status", text: "Thinking…" });
  let live = null, after = 0, misses = 0;
  const shown = [];
  $("messages").append(doing);
  bottom();
  while (now.run === runId) {
    let batch;
    try { batch = await api("GET", `/api/runs/${runId}/events?after=${after}`); misses = 0; }
    catch (error) {
      // A phone that slept or changed networks: the answer goes on without it.
      if (now.run !== runId) return;
      if (!error.away || (misses += 1) > 20) { doing.remove(); working(false); now.run = ""; problem(error.message); voice?.finish(); return; }
      doing.textContent = "Reconnecting…";
      await new Promise((resolve) => setTimeout(resolve, 1500));
      continue;
    }
    if (now.run !== runId) return;
    after = batch.after;
    if (doing.textContent === "Reconnecting…") doing.textContent = "Thinking…";
    for (const event of batch.events) {
      voice?.hear(event);
      if (event.type === "draft" || event.type === "final" || event.type === "error") {
        const next = event.type === "error" ? el("p", { class: "error", role: "alert", text: event.text }) : answer(event.text, urls(shown));
        if (live) live.replaceWith(next); else doing.before(next);
        live = next;
        if (event.type === "final") {
          const more = extras(shown, true);
          if (more) { doing.before(more); doing.remove(); bottomOf(live); continue; }
        }
      } else if (["links", "picture", "choices"].includes(event.type)) shown.push(event);
      else if (event.type === "draft_cleared") { live?.remove(); live = null; }
      else if (event.type === "step") doing.textContent = event.summary || "Working…";
      else if (event.type === "note") doing.textContent = event.text;
      else if (event.type === "approval_needed") { if (!$(event.approval_id)) { doing.before(askCard(event, runId)); bottom(true); } }
      else if (event.type === "approval_answered") {
        const row = $(event.approval_id)?.querySelector(".row");
        row?.replaceChildren(el("p", { class: "doing", text: event.decision === "deny" ? "Not allowed." : "Allowed." }));
      }
      bottom();
    }
    if (batch.done) { doing.remove(); now.run = ""; working(false); loadChats(); if (voice) voice.finish(); else DoorTalk.again(); return; }
  }
}

DoorTalk.wire();
DoorLook.wire();
DoorRoom.wire();
document.addEventListener("visibilitychange", () => { if (!document.hidden && now.me?.signed_in && !now.run && document.body.dataset.view === "list") loadChats(); });
start();
