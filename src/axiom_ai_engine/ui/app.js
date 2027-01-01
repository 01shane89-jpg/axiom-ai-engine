"use strict";
// Axiom AI Engine page. All text from the model or from files is set with textContent,
// never as HTML.

const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
const $ = (id) => document.getElementById(id);
const state = { data: null, conversationId: null, runId: null, after: 0, polling: false, closedProjects: new Set() };

async function api(method, path, body) {
  const options = { method, headers: { "X-Axiom-Token": TOKEN } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (response.status === 423) { lockedNow(); throw new Error(payload.error || "Sam is locked in safe mode."); }
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
  return payload;
}

function el(tag, props = {}, ...children) {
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

// ---- sidebar ---------------------------------------------------------------------
async function refresh() {
  state.data = await api("GET", "/api/state");
  renderSidebar();
  renderEngine();
  renderLessonCard();
}

function chatRow(chat) {
  const classes = [chat.id === state.conversationId ? "active" : "", chat.unread ? "unread" : ""].filter(Boolean).join(" ");
  const item = el("button", { class: "item", type: "button", title: chat.title, "data-chat": chat.id, onclick: () => openConversation(chat.id) },
    chat.working ? el("span", { class: "working-spin", "aria-hidden": "true" }) : chat.unread ? el("span", { class: "unread-dot", "aria-hidden": "true" }) : null,
    el("span", { class: "item-title", text: chat.title }),
    chat.working ? el("span", { class: "sr-only", text: " (writing an answer)" }) : chat.unread ? el("span", { class: "sr-only", text: " (unread)" }) : null);
  item.addEventListener("keydown", (event) => chatKey(event, chat, item));
  const more = el("button", { class: "icon more", type: "button", text: "⋯", title: "More", "aria-haspopup": "menu", "aria-label": `More for chat ${chat.title}` });
  more.addEventListener("click", (event) => { event.stopPropagation(); const box = more.getBoundingClientRect(); openChatMenu(chat, box.left, box.bottom + 4, more); });
  const row = el("li", { class: classes }, item, more);
  row.addEventListener("contextmenu", (event) => { event.preventDefault(); openChatMenu(chat, event.clientX, event.clientY, item); });
  return row;
}

// When a chat was last used, in words: Today, Yesterday, Previous 7 days, Older.
function dateGroup(updatedAt, now = new Date()) {
  const when = new Date(updatedAt);
  if (Number.isNaN(when.getTime())) return "Older";
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = 86400000;
  if (when.getTime() >= startOfToday) return "Today";
  if (when.getTime() >= startOfToday - day) return "Yesterday";
  if (when.getTime() >= startOfToday - 7 * day) return "Previous 7 days";
  return "Older";
}

// Chats in the Chats list: chats with no section grouped by when they were last used
// (newest first), then each section under its own label.
function sectionedRows(chats) {
  const plain = chats.filter((chat) => !chat.section);
  const names = [...new Set(chats.map((chat) => chat.section).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const rows = [];
  let group = null;
  for (const chat of plain) {
    const label = dateGroup(chat.updated_at);
    if (label !== group) { rows.push(el("li", { class: "section-label date", text: label })); group = label; }
    rows.push(chatRow(chat));
  }
  for (const name of names) {
    rows.push(el("li", { class: "section-label", text: name }));
    rows.push(...chats.filter((chat) => chat.section === name).map(chatRow));
  }
  return rows;
}

// Pinned chats show once, under Pinned; archived chats only under Archived.
function visibleChats() {
  return state.data.conversations.filter((chat) => !chat.pinned && !chat.archived);
}

// A button inside a project's summary line must not also open or close the project.
const inSummary = (handler) => (event) => { event.preventDefault(); event.stopPropagation(); handler(); };

function renderSidebar() {
  const projects = state.data.projects || [];
  const known = new Set(projects.map((project) => project.id));
  const box = $("project-list");
  box.replaceChildren();
  if (!projects.length) box.append(el("p", { class: "hint", text: "Group chats into projects. Use + New, or the project menu at the top of a chat." }));
  for (const project of projects) {
    const chats = visibleChats().filter((chat) => chat.project_id === project.id);
    const list = el("ul", { class: "side-list" }, ...chats.map(chatRow));
    if (!chats.length) list.append(el("li", { class: "hint", text: "No chats yet." }));
    const details = el("details", { open: !state.closedProjects.has(project.id) },
      el("summary", {},
        el("span", { class: "project-name", text: project.name, title: project.name }),
        el("span", { class: "count", text: String(chats.length) }),
        el("button", { class: "icon", type: "button", text: "+", title: "New chat in this project", "aria-label": `New chat in ${project.name}`, onclick: inSummary(() => newConversation(project.id)) }),
        el("button", { class: "icon", type: "button", text: "✎", title: "Rename project", "aria-label": `Rename project ${project.name}`, onclick: inSummary(() => renameProject(project)) }),
        el("button", { class: "icon", type: "button", text: "✕", title: "Delete project", "aria-label": `Delete project ${project.name}`, onclick: inSummary(() => deleteProject(project)) })),
      list);
    details.addEventListener("toggle", () => { if (details.open) state.closedProjects.delete(project.id); else state.closedProjects.add(project.id); });
    box.append(details);
  }
  const pinned = state.data.conversations.filter((chat) => chat.pinned && !chat.archived);
  $("pinned-heading").hidden = !pinned.length;
  $("pinned-list").replaceChildren(...pinned.map(chatRow));
  const chats = $("chat-list");
  chats.replaceChildren(...sectionedRows(visibleChats().filter((chat) => !chat.project_id || !known.has(chat.project_id))));
  const archived = state.data.conversations.filter((chat) => chat.archived);
  $("archived-box").hidden = !archived.length;
  $("archived-count").textContent = String(archived.length);
  $("archived-list").replaceChildren(...archived.map(chatRow));
  $("rail-unread").hidden = !state.data.conversations.some((chat) => (chat.unread || chat.working) && !chat.archived);
  renderSearch();
  watchWorking();
  renderChatHead();
  const folders = $("folder-list");
  folders.replaceChildren();
  if (!state.data.folders.length) folders.append(el("li", { class: "hint", text: "No folders yet. Press + Add to pick one." }));
  for (const folder of state.data.folders) {
    const indexed = state.data.brain?.folders?.[folder.id];
    const brainText = !state.data.brain?.available ? "" : !indexed || indexed.state === "indexing"
      ? "File brain: reading…" : `File brain: ${(indexed.files || 0).toLocaleString()} files`;
    folders.append(el("li", { class: "folder-row", title: brainText ? `${folder.path}\n${brainText}` : folder.path },
      el("span", { class: "name", text: folder.label }),
      el("span", { class: `badge ${folder.mode}`, text: folder.mode }),
      el("button", { class: "icon", type: "button", text: "✕", "aria-label": `Remove folder ${folder.label}`, onclick: () => removeFolder(folder) })));
  }
}

function gb(bytes) { return `${(bytes / 1e9).toFixed(1)} GB`; }

async function loadModelChoices() {
  const picker = $("model-picker");
  let data;
  try { data = await api("GET", "/api/models/choices"); } catch { return; }
  const managed = state.data.settings.engine_mode === "managed";
  picker.hidden = !managed;
  const options = [el("option", { value: "", text: data.models.length ? "Pick a model…" : "No models found. Add one in Settings." })];
  for (const model of data.models) {
    const label = `${model.name} · ${gb(model.bytes)}${model.status === "found" ? " (new)" : model.status === "checking" ? " (checking)" : model.status === "failed" ? " (failed check)" : ""}`;
    options.push(el("option", { value: model.id ? `id:${model.id}` : `path:${model.path}`, text: label, selected: model.active, disabled: model.status === "failed" }));
  }
  picker.replaceChildren(...options);
  picker.title = data.engine_path ? `Runs on ${data.engine_path}` : "llama-server.exe not found yet. Set it in Settings.";
}

$("model-picker").addEventListener("focus", loadModelChoices);
$("model-picker").addEventListener("change", async (event) => {
  const value = event.target.value;
  if (!value) return;
  const body = value.startsWith("id:") ? { model_id: value.slice(3) } : { path: value.slice(5) };
  try { await api("POST", "/api/engine/use", body); } catch (error) { alertInline(error.message); }
  await refresh();
});

function renderTheme() {
  const theme = state.data.settings.theme || "light";
  document.documentElement.dataset.theme = theme;
  for (const button of document.querySelectorAll("[data-theme-pick]")) button.setAttribute("aria-pressed", String(button.dataset.themePick === theme));
}
for (const button of document.querySelectorAll("[data-theme-pick]")) {
  button.addEventListener("click", async () => {
    document.documentElement.dataset.theme = button.dataset.themePick;
    try { state.data.settings = await api("POST", "/api/settings", { theme: button.dataset.themePick }); } catch (error) { alertInline(error.message); }
    renderTheme();
  });
}

function renderEngine() {
  renderTheme();
  renderGuard();
  const switching = state.data.switching || {};
  if (switching.state === "working") {
    const pill = $("engine-status");
    pill.className = "pill starting switching";
    pill.textContent = `${switching.stage} · ${switching.name}`;
    pill.title = switching.stage === "Checking the model file" ? "The first time a model is used the engine checks the whole file. Big models take a minute or two." : "";
    $("composer-hint").textContent = "Switching models…";
    setTimeout(refresh, 1500);
    return;
  }
  if (switching.state === "failed" && state.data.engine.state !== "ready") {
    state.data.engine = { ...state.data.engine, state: "failed", error: switching.error };
  }
  if (state._lastSwitch !== switching.state) { const first = !("_lastSwitch" in state); state._lastSwitch = switching.state; if (!first) loadModelChoices(); }
  const engine = state.data.engine;
  const pill = $("engine-status");
  pill.className = `pill ${engine.state}`;
  const remote = state.data.remote_model || {};
  $("remote-check").hidden = !remote.url;
  if (remote.state === "up") {
    pill.className = "pill ready";
    pill.textContent = `Ready · ${remote.model} (other computer)`;
    pill.title = `Chat runs on ${remote.url}. This computer's engine: ${engine.state}.`;
    $("composer-hint").textContent = "";
    return;
  }
  const labels = { ready: `Ready · ${engine.model}`, starting: "Loading model…", failed: "Engine problem", stopped: "Engine stopped", paused: "Paused for a job" };
  pill.textContent = labels[engine.state] || engine.state;
  pill.title = engine.error || "";
  // The other computer is set up but not answering: say so, in words (never by colour alone).
  const away = remote.url && remote.state === "down";
  $("remote-check").hidden = !remote.url;
  if (away) { pill.textContent += " · other computer not connected"; pill.title = remote.error || "The other computer is not answering."; }
  const toggle = $("engine-toggle");
  toggle.textContent = engine.state === "ready" || engine.state === "starting" ? "Stop engine" : "Start engine";
  $("composer-hint").textContent = engine.error || (engine.state === "ready" ? "" : engine.state === "starting" ? "Starting the model… you can already type or talk." : "Start the engine to chat.");
  if (engine.state === "starting") setTimeout(refresh, 1500);
}

// ---- the computers in the top bar: connected or not, and how busy each graphics card is ----
const METER_MS = 5000;
let meterTimer = 0;

function machineChip(machine) {
  const other = "state" in machine;
  const on = !other || machine.state === "up";
  const gpu = machine.gpu;
  const load = gpu && Number.isFinite(gpu.load_percent) ? gpu.load_percent : null;
  const memory = gpu && Number.isFinite(gpu.memory_used_mb) && gpu.memory_total_mb ? `${(gpu.memory_used_mb / 1024).toFixed(1)} of ${Math.round(gpu.memory_total_mb / 1024)} GB` : "";
  const words = { up: "connected", down: "not connected", checking: "checking…" };
  const chip = el("li", { class: `machine ${on ? "on" : "off"}` });
  if (other) chip.append(el("span", { class: "machine-light", "aria-hidden": "true", text: on ? "●" : "○" }));
  chip.append(el("span", { class: "machine-name", text: other ? `${machine.name} ${words[machine.state] || "not connected"}` : machine.name }));
  if (on && load !== null) {
    const bar = el("span", { class: `meter${load >= 90 ? " busy" : ""}`, "aria-hidden": "true" }, el("span", {}));
    bar.firstChild.style.width = `${Math.min(100, Math.max(0, load))}%`;
    chip.append(bar, el("span", { class: "machine-load", text: `GPU ${load}%` }));
    if (memory) chip.append(el("span", { class: "machine-memory", text: memory }));
  } else if (on) chip.append(el("span", { class: "machine-load", text: "GPU: no reading" }));
  const heat = gpu && Number.isFinite(gpu.temperature_c) ? `, ${gpu.temperature_c} °C` : "";
  chip.title = on && gpu ? `${gpu.name}: ${load === null ? "load not reported" : `${load}% busy`}${memory ? `, ${memory} of graphics memory used` : ""}${heat}` : machine.note || "";
  return chip;
}

async function updateMeters() {
  clearTimeout(meterTimer);
  if (document.hidden) return; // nothing is read while the window is out of sight
  const list = $("machines");
  try {
    const { machines } = await api("GET", "/api/meters");
    list.replaceChildren(...machines.map(machineChip));
    list.hidden = false;
    const other = machines.find((machine) => "state" in machine);
    if (other && state.data && state.data.remote_model && other.state !== state.data.remote_model.state) await refresh();
  } catch { list.hidden = true; } // locked, or the app is closing: no old numbers left standing
  clearTimeout(meterTimer);
  meterTimer = setTimeout(updateMeters, METER_MS);
}
document.addEventListener("visibilitychange", updateMeters);
updateMeters();

$("engine-toggle").addEventListener("click", async () => {
  const running = ["ready", "starting"].includes(state.data.engine.state);
  try { await api("POST", running ? "/api/engine/stop" : "/api/engine/start"); } catch (error) { alertInline(error.message); }
  await refresh();
});

function alertInline(message) {
  $("composer-hint").textContent = message;
  if (message && typeof AxiomAvatar !== "undefined") AxiomAvatar.react("concerned");
}

// Make sure the chat model is running. Starts it if it is stopped and waits (up to
// about two minutes) until it is ready. Returns "" when ready, or what went wrong.
async function ensureEngine({ timeoutMs = 120000 } = {}) {
  if (state.data?.engine?.state === "ready" || state.data?.remote_model?.state === "up") return "";
  if (state.data?.engine?.state === "paused") return "The graphics card is busy with a job. Chat comes back when it finishes.";
  if (state.data?.engine?.state !== "starting") {
    try { await api("POST", "/api/engine/start"); } catch (error) { return error.message; }
  }
  const until = Date.now() + timeoutMs;
  while (Date.now() < until) {
    try { await refresh(); } catch (error) { /* try again */ }
    const engine = state.data?.engine || {};
    if (engine.state === "ready") return "";
    if (engine.state === "failed" || engine.state === "stopped") return engine.error || "The model did not start.";
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  return "The model is taking too long to start.";
}

// ---- naming: one small dialog for renaming chats and projects ----------------------
function askName({ title, label = "Name", value = "", save = "Save", text = "", input = true }) {
  return new Promise((resolve) => {
    const dialog = $("name-dialog");
    $("name-dialog-title").textContent = title;
    $("name-dialog-text").textContent = text;
    $("name-dialog-text").hidden = !text;
    $("name-label").hidden = !input;
    $("name-label").firstChild.textContent = label;
    $("name-input").value = value;
    $("name-save").textContent = save;
    $("name-error").textContent = "";
    const done = () => { dialog.removeEventListener("close", done); resolve(dialog.returnValue === "default" ? (input ? $("name-input").value.trim() : true) : null); };
    dialog.addEventListener("close", done);
    dialog.returnValue = "";
    dialog.showModal();
    if (input) { $("name-input").focus(); $("name-input").select(); }
  });
}
$("name-form").addEventListener("submit", (event) => {
  // "Type a name first" only ever stops Create/Save: Cancel must always close the dialog.
  if (event.submitter && event.submitter.value === "cancel") return;
  if (!$("name-label").hidden && !$("name-input").value.trim()) { event.preventDefault(); $("name-error").textContent = "Type a name first."; }
});
// A click on the dimmed area outside the box closes it, like Cancel (Esc already does).
$("name-dialog").addEventListener("click", (event) => {
  const box = $("name-dialog").getBoundingClientRect();
  const outside = event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
  if (event.target === $("name-dialog") && outside) { $("name-dialog").returnValue = "cancel"; $("name-dialog").close(); }
});

// ---- projects: named groups of chats ------------------------------------------------
async function createProject() {
  const name = await askName({ title: "New project", label: "Project name", save: "Create" });
  if (!name) return null;
  try {
    const project = await api("POST", "/api/projects", { name });
    await refresh();
    return project;
  } catch (error) { alertInline(error.message); return null; }
}

async function renameProject(project) {
  const name = await askName({ title: "Rename project", label: "Project name", value: project.name });
  if (!name || name === project.name) return;
  try { await api("POST", `/api/projects/${project.id}`, { name }); await refresh(); } catch (error) { alertInline(error.message); }
}

async function deleteProject(project) {
  const ok = await askName({ title: `Delete "${project.name}"?`, text: "Its chats are kept. They move back to the Chats list.", save: "Delete project", input: false });
  if (!ok) return;
  try { await api("DELETE", `/api/projects/${project.id}`); await refresh(); } catch (error) { alertInline(error.message); }
}

function currentChat() {
  return (state.data?.conversations || []).find((chat) => chat.id === state.conversationId) || null;
}

function renderChatHead() {
  const chat = currentChat();
  const picker = $("chat-project");
  $("rename-chat").hidden = !chat;
  picker.hidden = !chat;
  if (!chat) return;
  const projects = state.data.projects || [];
  picker.replaceChildren(
    el("option", { value: "", text: "No project" }),
    ...projects.map((project) => el("option", { value: project.id, text: `Project: ${project.name}` })),
    el("option", { value: "__new", text: "New project…" }));
  picker.value = projects.some((project) => project.id === chat.project_id) ? chat.project_id : "";
}

$("chat-project").addEventListener("change", async () => {
  const chat = currentChat();
  if (!chat) return;
  let target = $("chat-project").value;
  if (target === "__new") {
    const project = await createProject();
    if (!project) { renderChatHead(); return; }
    target = project.id;
  }
  try { await api("POST", `/api/conversations/${chat.id}`, { project_id: target || null }); await refresh(); } catch (error) { alertInline(error.message); renderChatHead(); }
});

async function renameChat(chat) {
  if (!chat) return;
  const title = await askName({ title: "Rename chat", label: "Chat name", value: chat.title });
  if (!title || title === chat.title) return;
  try {
    await api("POST", `/api/conversations/${chat.id}`, { title });
    if (chat.id === state.conversationId) $("chat-title").textContent = title;
    await refresh();
  } catch (error) { alertInline(error.message); }
}
$("rename-chat").addEventListener("click", () => renameChat(currentChat()));
$("chat-title").addEventListener("dblclick", () => $("rename-chat").click());

// ---- memory: names, spellings and facts kept for this chat and for every chat ----------
$("open-memory").addEventListener("click", async () => {
  const chat = currentChat();
  const chatBox = $("memory-chat");
  chatBox.disabled = !chat;
  chatBox.value = "";
  chatBox.placeholder = chat ? "- Kelsea is spelled K-E-L-S-E-A" : "Start or open a chat to keep facts for it.";
  $("memory-always").value = state.data?.memory || "";
  $("memory-vault").value = state.data?.settings?.memory_vault || "";
  $("memory-error").textContent = "";
  if (chat) {
    try { chatBox.value = (await api("GET", `/api/conversations/${chat.id}`)).memory || ""; } catch (error) { $("memory-error").textContent = error.message; }
  }
  $("memory-dialog").showModal();
});
$("memory-vault-browse").addEventListener("click", async () => { const path = await pickWith("pick_folder"); if (path) $("memory-vault").value = path; });
$("memory-save").addEventListener("click", async (event) => {
  event.preventDefault();
  const chat = currentChat();
  try {
    if (chat) await api("POST", `/api/conversations/${chat.id}/memory`, { text: $("memory-chat").value });
    const vault = $("memory-vault").value.trim();
    const vaultChanged = vault !== (state.data?.settings?.memory_vault || "");
    // Set the vault first: the "All chats" facts then live in its note. When the vault
    // changes, the facts shown here are added to that note rather than replacing it.
    if (vaultChanged) await api("POST", "/api/settings", { memory_vault: vault });
    await api("POST", "/api/memory", { text: $("memory-always").value, merge: vaultChanged });
    $("memory-dialog").close();
    await refresh();
  } catch (error) { $("memory-error").textContent = error.message; }
});
$("add-project").addEventListener("click", createProject);

// ---- conversations ---------------------------------------------------------------
async function newConversation(projectId = null) {
  const conversation = await api("POST", "/api/conversations", projectId ? { project_id: projectId } : {});
  state.conversationId = conversation.id;
  await refresh();
  renderConversation(conversation);
  $("input").focus();
}

async function openConversation(id) {
  state.conversationId = id;
  const conversation = await api("GET", `/api/conversations/${id}`);
  renderConversation(conversation);
  if (conversation.unread) {
    try { await api("POST", `/api/conversations/${id}`, { unread: false }); await refresh(); } catch (error) { /* the dot stays; harmless */ }
  }
  renderSidebar();
  if (conversation.active_run) follow(conversation.active_run, conversation.turns.length);
}

// Delete moves the chat to the trash; the toast offers Undo for a few seconds. Chats in
// the trash are removed for good after 30 days.
async function deleteConversation(chat) {
  try { await api("DELETE", `/api/conversations/${chat.id}`); } catch (error) { alertInline(error.message); return; }
  if (state.conversationId === chat.id) { state.conversationId = null; renderConversation(null); }
  await refresh();
  showToast(`Deleted "${chat.title}".`, "Undo", async () => {
    try { await api("POST", `/api/conversations/${chat.id}/restore`); await refresh(); } catch (error) { alertInline(error.message); }
  });
}

let toastTimer = null;
function showToast(message, actionLabel, action) {
  const toast = $("toast");
  clearTimeout(toastTimer);
  const button = actionLabel ? el("button", { class: "link", type: "button", text: actionLabel }) : null;
  if (button) button.addEventListener("click", () => { toast.hidden = true; action(); });
  toast.replaceChildren(el("span", { text: message }), button);
  toast.hidden = false;
  toastTimer = setTimeout(() => { toast.hidden = true; }, 10000);
}

// ---- the chat menu: right-click a chat, or its ⋯ button --------------------------------
async function changeChat(chat, changes) {
  try { await api("POST", `/api/conversations/${chat.id}`, changes); await refresh(); } catch (error) { alertInline(error.message); }
}

function openInNewWindow(chat) {
  if (window.pywebview?.api?.open_chat_window) window.pywebview.api.open_chat_window(chat.id);
  else window.open(`${location.pathname}#chat=${chat.id}`, "_blank", "noopener");
}

async function moveToProject(chat, projectId) {
  if (projectId === "__new") {
    const project = await createProject();
    if (!project) return;
    projectId = project.id;
  }
  await changeChat(chat, { project_id: projectId || null });
}

// Sections group chats in the Chats list. Moving a chat to a section takes it out of
// its project, so it shows under that section.
async function moveToSection(chat, section) {
  if (section === "__new") {
    section = await askName({ title: "New section", label: "Section name", save: "Create" });
    if (!section) return;
  }
  await changeChat(chat, section ? { section, project_id: null } : { section: null });
}

// The single-key shortcuts, shown in the menu and also working on a focused chat.
function chatActions(chat) {
  return {
    u: () => changeChat(chat, { unread: !chat.unread }),
    p: () => changeChat(chat, { pinned: !chat.pinned }),
    r: () => renameChat(chat),
    a: () => changeChat(chat, chat.archived ? { archived: false } : { archived: true, pinned: false }),
    backspace: () => deleteConversation(chat),
    delete: () => deleteConversation(chat),
  };
}

function chatKey(event, chat, anchor) {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
    event.preventDefault();
    const box = anchor.getBoundingClientRect();
    openChatMenu(chat, box.left + 24, box.bottom, anchor);
    return;
  }
  const action = chatActions(chat)[event.key.toLowerCase()];
  if (action && !event.shiftKey) { event.preventDefault(); action(); }
}

function closeChatMenu(returnFocus = true) {
  const menu = $("chat-menu");
  if (menu.hidden) return;
  menu.hidden = true;
  menu.replaceChildren();
  if (returnFocus && menu._returnTo?.isConnected) menu._returnTo.focus();
}

function menuItem({ label, key, danger, submenu, run }) {
  const item = el("button", { class: `menu-item${danger ? " danger" : ""}`, type: "button", role: "menuitem", "aria-haspopup": submenu ? "menu" : null, tabindex: "-1" },
    el("span", { text: label }),
    el("span", { class: "menu-key", text: submenu ? "›" : key || "" }));
  if (submenu) {
    const open = () => showSubmenu(item, submenu);
    item.addEventListener("click", open);
    item.addEventListener("mouseenter", open);
    item.addEventListener("keydown", (event) => { if (event.key === "ArrowRight") { event.preventDefault(); open(); event.stopPropagation(); } });
  } else {
    item.addEventListener("click", () => { closeChatMenu(); run(); });
    item.addEventListener("mouseenter", () => { $("chat-menu").querySelector(".submenu")?.remove(); });
  }
  return item;
}

function showSubmenu(parent, entries) {
  const menu = $("chat-menu");
  menu.querySelector(".submenu")?.remove();
  const box = el("div", { class: "submenu", role: "menu" }, ...entries.map((entry) => entry === "-" ? el("hr") : menuItem(entry)));
  box.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft" || event.key === "Escape") { event.preventDefault(); event.stopPropagation(); box.remove(); parent.focus(); }
  });
  menu.append(box);
  const top = parent.offsetTop;
  box.style.top = `${top}px`;
  const fitsRight = menu.getBoundingClientRect().right + box.offsetWidth + 8 < window.innerWidth;
  box.style.left = fitsRight ? `${menu.offsetWidth - 4}px` : `${-box.offsetWidth + 4}px`;
  box.querySelector(".menu-item")?.focus();
}

function openChatMenu(chat, x, y, returnTo) {
  const menu = $("chat-menu");
  const act = chatActions(chat);
  const projects = state.data.projects || [];
  const sections = [...new Set(state.data.conversations.map((item) => item.section).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const projectEntries = [
    { label: chat.project_id ? "No project" : "✓ No project", run: () => moveToProject(chat, null) },
    ...projects.map((project) => ({ label: `${project.id === chat.project_id ? "✓ " : ""}${project.name}`, run: () => moveToProject(chat, project.id) })),
    "-",
    { label: "New project…", run: () => moveToProject(chat, "__new") },
  ];
  const sectionEntries = [
    { label: chat.section ? "No section" : "✓ No section", run: () => moveToSection(chat, null) },
    ...sections.map((name) => ({ label: `${name === chat.section ? "✓ " : ""}${name}`, run: () => moveToSection(chat, name) })),
    "-",
    { label: "New section…", run: () => moveToSection(chat, "__new") },
  ];
  const groups = [
    [{ label: "Open in new window", run: () => openInNewWindow(chat) },
     { label: chat.unread ? "Mark as read" : "Mark as unread", key: "U", run: act.u }],
    [{ label: chat.pinned ? "Unpin" : "Pin", key: "P", run: act.p },
     { label: "Rename", key: "R", run: act.r },
     { label: "Move to project", submenu: projectEntries },
     { label: "Move to section", submenu: sectionEntries }],
    [{ label: chat.archived ? "Unarchive" : "Archive", key: "A", run: act.a },
     { label: "Delete", key: "Backspace", danger: true, run: act.backspace }],
  ];
  menu.replaceChildren();
  groups.forEach((group, index) => {
    if (index) menu.append(el("hr"));
    for (const entry of group) menu.append(menuItem(entry));
  });
  menu._chat = chat;
  menu._returnTo = returnTo;
  menu.hidden = false;
  const width = menu.offsetWidth;
  const height = menu.offsetHeight;
  menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - height - 8))}px`;
  menu.querySelector(".menu-item")?.focus();
}

$("chat-menu").addEventListener("keydown", (event) => {
  const menu = $("chat-menu");
  const items = [...(menu.querySelector(".submenu") && menu.querySelector(".submenu").contains(document.activeElement) ? menu.querySelector(".submenu") : menu).querySelectorAll(":scope > .menu-item")];
  const at = items.indexOf(document.activeElement);
  if (event.key === "Escape") { event.preventDefault(); closeChatMenu(); return; }
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const next = (at + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    items[next]?.focus();
    return;
  }
  if (event.key === "Tab") { event.preventDefault(); return; }
  const action = menu._chat && !event.ctrlKey && !event.metaKey && !event.altKey && chatActions(menu._chat)[event.key.toLowerCase()];
  if (action) { event.preventDefault(); closeChatMenu(); action(); }
});
document.addEventListener("mousedown", (event) => { if (!$("chat-menu").contains(event.target)) closeChatMenu(false); });
window.addEventListener("blur", () => closeChatMenu(false));
window.addEventListener("resize", () => closeChatMenu(false));

// The assistant's name (Settings > Assistant). The lead agent speaks under this name.
function assistantName() { return (state.data?.settings?.assistant_name || "").trim(); }
function aboutLine() {
  const name = assistantName();
  const full = (state.data?.settings?.assistant_full_name || "").trim();
  return name && full ? `${name} stands for ${full}, the analyst that runs entirely on this computer. ` : "";
}

// Starts on the empty screen. Each only fills the message box; nothing is sent.
const STARTERS = [
  ["Summarize a document", "Summarize this document: "],
  ["Write a one-page brief", "Write a one-page brief on "],
  ["Search my notes", "Search my notes for "],
  ["Find and fix a bug", "Find and fix this bug: "],
];
function startWith(words) {
  const box = $("input");
  if (!box.value.trim()) { box.value = words; box.dispatchEvent(new Event("input", { bubbles: true })); }
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

function renderConversation(conversation) {
  document.dispatchEvent(new Event("chat-shown"));
  const box = $("messages");
  box.replaceChildren();
  $("chat-title").textContent = conversation ? conversation.title : "New chat";
  if (!conversation || !conversation.turns.length) {
    box.append(el("div", { class: "empty" },
      el("h2", { text: assistantName() ? `Hi, I'm ${assistantName()}. What should we work on?` : "What should we work on?" }),
      ...(state.data?.guard?.locked ? [] : [
        el("p", { text: `${aboutLine()}Pick a start, or type below. Commands only run after you allow them.` }),
        el("div", { class: "starters" }, ...STARTERS.map(([label, words]) => el("button", { type: "button", text: label, onclick: () => startWith(words) }))),
      ])));
    return;
  }
  for (const turn of conversation.turns) {
    box.append(userBubble(turn.user, turn.files));
    const view = new TurnView(turn.run_id);
    box.append(view.root);
    for (const event of turn.events) view.add(event, true);
    view.finish(turn.final, true);
  }
  box.scrollTop = box.scrollHeight;
}

async function coursePicture({ course, file }) {
  const response = await fetch(`/api/courses/${course}/pictures/${file}`, { headers: { "X-Axiom-Token": TOKEN } });
  if (!response.ok) throw new Error("The picture could not be read.");
  const blob = await response.blob();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

// A course step from its first line when it is taller than the chat, else down to its buttons.
function showStep(view) {
  const box = $("messages");
  if (box.lastElementChild !== view.root) return;
  const top = (view.root.previousElementSibling || view.root).getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
  box.scrollTop = Math.min(top - 12, box.scrollHeight);
}

// ---- one turn on screen --------------------------------------------------------------
class TurnView {
  constructor(runId) {
    this.runId = runId;
    this.root = el("div", { class: "turn" });
    this.tasks = el("div", { class: "tasks", hidden: true });
    this.steps = el("ol", { class: "step-list" });
    this.stepCount = 0;
    this.summary = el("summary", { text: "Working…" });
    this.details = el("details", { class: "steps", hidden: true }, this.summary, this.steps);
    this.approvals = el("div");
    this.after = el("div");  // a course step's picture and answer buttons, below the text
    this.thinking = el("div", { class: "thinking", text: "Thinking" });
    // The answer as it is being written. Plain text only; the finished answer replaces it.
    this.live = el("div", { class: "answer live", hidden: true, "aria-live": "off" });
    this.root.append(this.tasks, this.details, this.approvals, this.live, this.thinking);
  }

  agentTag(agent) {
    return el("span", { class: `agent-tag ${agent === "lead" ? "lead" : ""}`, text: (!agent || agent === "lead") ? (assistantName() || "lead") : agent });
  }

  step(node) {
    this.details.hidden = false;
    this.stepCount += 1;
    this.summary.textContent = `${this.stepCount} step${this.stepCount === 1 ? "" : "s"}`;
    this.steps.append(node);
  }

  add(event, replay = false) {
    switch (event.type) {
      case "thinking":
        this.thinking.textContent = event.agent === "lead" ? "Thinking" : `${event.agent} is working`;
        break;
      case "tasks": {
        this.tasks.hidden = !event.tasks.length;
        this.tasks.replaceChildren(el("h3", { text: "Plan" }), el("ol", {}, ...event.tasks.map((task) => el("li", { class: task.status, text: task.title }))));
        break;
      }
      case "note":
        this.step(el("li", {}, this.agentTag(event.agent), el("span", { text: event.text })));
        break;
      case "helper_started":
        this.step(el("li", {}, this.agentTag(event.agent), el("span", { text: `Started: ${event.task}` })));
        break;
      case "helper_finished": {
        const report = el("details", {}, el("summary", { text: "Report to the lead" }), el("div", { class: "helper-report", text: event.report }));
        this.step(el("li", {}, this.agentTag(event.agent), report));
        break;
      }
      case "step": {
        const item = el("li", { class: event.ok ? "" : "bad" }, this.agentTag(event.agent), el("span", { text: event.summary }));
        if (event.warning) item.append(el("span", { class: "warn", text: ` ⚠ ${event.warning}` }));
        if (event.output_preview) item.append(el("details", {}, el("summary", { text: "Output" }), el("pre", { class: "output-preview", text: event.output_preview })));
        this.step(item);
        break;
      }
      case "file_part":
        // Always in view, whatever the answer says: she has not read all of it.
        this.approvals.before(el("p", { class: "hint", text: `Only the first ${event.percent}% of ${event.name} fits at once. Ask about something further in and ${assistantName() || "the assistant"} looks it up.` }));
        break;
      case "approval_needed":
        this.approvals.append(this.approvalCard(event, replay));
        // The full-window face would hide the question while it waits for your click.
        if (!replay && !$("convo-stage").hidden) showStage(false);
        break;
      case "approval_auto":
        this.step(el("li", {}, this.agentTag(event.agent), el("span", { text: `Allowed for this answer: ${event.command}` })));
        break;
      case "approval_answered": {
        const card = this.approvals.querySelector(`[data-approval="${event.approval_id}"]`);
        if (card) {
          card.classList.add("answered");
          const words = { allow: "Allowed once", allow_session: "Allowed for this answer", deny: "Denied" };
          card.querySelector(".actions").replaceChildren(el("span", { text: words[event.decision] || event.decision }));
        }
        break;
      }
      case "artifact":
        AxiomArtifacts.card(this, event, replay);
        break;
      case "links":
        this.links = new Set(event.urls);
        break;
      case "picture": {
        // A course step's picture. The page may only show its own data, so it is read first.
        const picture = el("img", { class: "course-picture", alt: event.alt || "" });
        this.after.append(picture);
        coursePicture(event).then((url) => { picture.onload = () => showStep(this); picture.src = url; }).catch(() => picture.replaceWith(el("p", { class: "hint", text: `Picture missing: ${event.alt || event.file}` })));
        break;
      }
      case "choices":
        // Answer buttons, only under the newest message.
        document.querySelectorAll(".choices").forEach((old) => old.remove());
        this.after.append(el("div", { class: "choices", role: "group", "aria-label": "Answers" }, ...event.choices.map((choice) => el("button", { class: "ghost", type: "button", text: choice, onclick: () => {
          if (!state.runId) send(choice).catch((error) => { alertInline(error.message); setBusy(false); });
        } }))));
        document.dispatchEvent(new Event("course-turn"));
        break;
      case "draft":
        if (replay) break;
        this.live.hidden = false;
        this.live.replaceChildren(...renderText(event.text).childNodes);
        break;
      case "draft_cleared":
        this.live.hidden = true;
        this.live.textContent = "";
        break;
      case "error":
        this.root.append(el("p", { class: "error-msg", text: event.text }));
        break;
      default:
        break;
    }
  }

  approvalCard(event, replay) {
    const decide = async (decision) => {
      try { await api("POST", `/api/runs/${this.runId}/approvals/${event.approval_id}`, { decision }); }
      catch (error) { alertInline(error.message); }
    };
    const scan = event.request_kind === "scan" || event.request_kind === "safety_check";
    const claude = event.request_kind === "claude";
    const capture = event.request_kind === "capture";
    const warnings = Array.isArray(event.warnings) ? event.warnings : [];
    // Risky scans (those that carry a strong warning) aren't offered "allow for this answer":
    // the person is asked fresh each time. A message to Claude is never carried over either.
    const risky = warnings.some((text) => /CAN KNOCK|password|lock accounts|probe for weaknesses|internet/i.test(text));
    const primaryText = claude ? "Send to Claude" : scan ? "Allow this scan" : capture ? "Allow this recording" : "Allow once";
    const buttons = [el("button", { class: "primary", type: "button", text: primaryText, onclick: () => decide("allow") })];
    if (!claude && !(scan && risky) && !["desktop", "file", "capture"].includes(event.request_kind)) buttons.push(el("button", { type: "button", text: "Allow for this answer", title: "The same command runs again without asking until this answer is done", onclick: () => decide("allow_session") }));
    buttons.push(el("button", { class: "danger", type: "button", text: claude ? "Don't send" : "Deny", onclick: () => decide("deny") }));
    const actions = replay ? el("div", { class: "actions" }, el("span", { text: "Expired" })) : el("div", { class: "actions" }, ...buttons);
    const name = event.agent === "lead" && assistantName() ? assistantName() : `${event.agent.charAt(0).toUpperCase()}${event.agent.slice(1)}`;
    let heading;
    if (claude) heading = `${assistantName() || "The assistant"} wants to send this to Claude, exactly as written`;
    else if (event.request_kind === "desktop") heading = `OK to do this in ${event.folder}?`;
    else if (event.request_kind === "file") heading = "OK to make this change?";
    else if (event.request_kind === "plugin") heading = `${name} wants to use the ${event.folder} plugin`;
    else if (event.request_kind === "safety_check") heading = `${name} wants to check ${event.folder}`;
    else if (capture) heading = `${name} wants to record this computer's network traffic on ${event.folder} for ${event.timeout} second${event.timeout === 1 ? "" : "s"}`;
    else if (event.request_kind === "scan") heading = `${name} wants to run a network scan${event.cwd && event.cwd !== "." ? " on " + event.cwd : ""}`;
    else heading = `${name} wants to run a command in ${event.folder}${event.cwd && event.cwd !== "." ? "/" + event.cwd : ""}`;
    const card = el("div", { class: `approval${scan && risky ? " risky" : ""}`, "data-approval": event.approval_id, role: "group", "aria-label": claude ? "Message to Claude" : "Approval" },
      el("h3", { text: heading }),
      el("pre", { text: event.command }));
    for (const warning of warnings) card.append(el("p", { class: "approval-warn", text: warning }));
    card.append(actions);
    return card;
  }

  async finish(text, replay = false) {
    this.thinking.remove();
    this.live.remove();
    if (text) this.root.append(renderText(text, this.links), el("div", { class: "answer-tools" }, copyButton(() => text, "Copy this answer")));
    this.root.append(this.after);
    if (this.after.childElementCount) showStep(this);
    if (!this.runId) return;
    try {
      const { changes } = await api("GET", `/api/runs/${this.runId}/changes`);
      if (!changes.length) return;
      const list = el("ul", {});
      for (const change of changes) {
        const label = `* ${change.existed ? "Changed" : "Created"} ${change.path}`;
        const undo = el("button", { class: "ghost", type: "button", text: change.undone ? "Undone" : "Undo", disabled: Boolean(change.undone) });
        undo.addEventListener("click", async () => {
          try { await api("POST", `/api/changes/${change.change_id}/undo`); undo.textContent = "Undone"; undo.disabled = true; }
          catch (error) { alertInline(error.message); }
        });
        list.append(el("li", {}, el("span", { text: label }), undo));
      }
      this.root.append(el("div", { class: "changes" }, el("h3", { text: "Files changed in this turn" }), list));
    } catch (error) { /* the turn still shows */ }
  }
}

function userBubble(text, files) {
  const names = files?.length ? el("ul", { class: "sent-files", "aria-label": "Files sent with this message" }, ...files.map((file) => el("li", { text: file.name }))) : null;
  return el("div", { class: "user-msg", text }, names);
}

// ---- sending and following a turn -----------------------------------------------------
async function send(text, { spoken = false } = {}) {
  if (!state.conversationId) {
    const conversation = await api("POST", "/api/conversations");
    state.conversationId = conversation.id;
    renderConversation(conversation);
    refresh().catch(() => {});
  }
  stopSpeaking();
  const files = await AxiomAttach.take();
  const box = $("messages");
  box.querySelector(".empty")?.remove();
  box.querySelectorAll(".choices").forEach((old) => old.remove());
  const bubble = userBubble(text, files);
  box.append(bubble);
  let started;
  try {
    started = await api("POST", `/api/conversations/${state.conversationId}/messages`, { text, voice: spoken, ...(files.length ? { files: files.map((file) => file.id) } : {}) });
  } catch (error) {
    // Nothing was sent: the files go back into the message box.
    if (files.length) { bubble.remove(); AxiomAttach.putBack(files); }
    throw error;
  }
  follow(started.run_id);
}

async function follow(runId) {
  state.runId = runId;
  state.after = 0;
  const view = new TurnView(runId);
  // With her live face on and the answer to be spoken, the text appears as she starts
  // talking, not seconds before (writing is much faster than speaking).
  if (AxiomSam.live() && (convo.on || state.data?.settings?.voice_speak_replies)) {
    view.root.classList.add("await-voice");
    setTimeout(revealAnswers, 30000);  // never hide an answer for long
  }
  $("messages").append(view.root);
  // Keep the newest words in view, but not while you have scrolled up to read something.
  const list = $("messages");
  const toEnd = () => { list.scrollTop = list.scrollHeight; };
  const atEnd = () => list.scrollHeight - list.scrollTop - list.clientHeight < 80;
  let following = true;
  toEnd();
  setBusy(true);
  let final = "";
  // When the answer is to be spoken (conversation mode, or voice replies on for typed
  // questions), it is spoken sentence by sentence while it is still being written, so you
  // hear the start of it as soon as possible.
  const talking = convo.on || Boolean(state.data?.settings?.voice_speak_replies);
  const cut = () => convo.cutRun === runId;
  let draft = "";
  let said = 0;
  let speaking = false;
  const sayNew = () => {
    const [sentences, rest] = takeSentences(draft.slice(said));
    const text = sentences.join(" ");
    // Wait for more than a list number or a short heading: her face needs a few seconds
    // of sound, and tiny pieces made her (and her voice) wait.
    if (text.length < MIN_PIECE) return;
    said = draft.length - rest.length;
    if (!speaking) { beginSpeech(); speaking = true; if (convo.on) convoPhase("speaking"); }
    addSpeech(text);
  };
  try {
    for (;;) {
      const result = await api("GET", `/api/runs/${runId}/events?after=${state.after}&wait=20`);
      following = atEnd();
      for (const event of result.events) {
        state.after = event.seq;
        if (event.type === "final") final = event.text;
        if (event.type === "error") AxiomAvatar.react("concerned");
        if (talking && !cut() && event.type === "draft") { draft = event.text; sayNew(); }
        if (event.type === "draft_cleared") { draft = ""; said = 0; }
        view.add(event);
      }
      if (following) toEnd();
      if (result.done && !result.events.some((event) => event.type !== "done")) break;
      if (result.done) continue;
    }
  } catch (error) {
    view.add({ type: "error", text: error.message });
  }
  following = atEnd();
  await view.finish(final);
  if (following && !view.after.childElementCount) toEnd();
  if (final) AxiomAvatar.react("pleased");
  setBusy(false);
  state.runId = null;
  if (talking && cut()) {
    // You stopped or talked over this answer: nothing more of it is spoken.
    convo.cutRun = null;
  } else if (talking) {
    // Speak whatever is left after the last whole sentence, then listen again.
    // The last draft holds the whole answer, so the rest is what follows the part said.
    const rest = draft ? draft.slice(said) : (speaking ? "" : final);
    if (rest.trim()) {
      if (!speaking) { beginSpeech(); speaking = true; if (convo.on) convoPhase("speaking"); }
      addSpeech(rest);
    }
    const done = speaking ? endSpeech() : null;
    if (convo.on) {
      if (done) await done;
      if (convo.phase === "thinking" || convo.phase === "speaking") resumeListening();
    }
  } else revealAnswers();
  if (talking && (!speaking || convo.on)) revealAnswers();
  await refresh();
  const current = state.data.conversations.find((chat) => chat.id === state.conversationId);
  if (current) $("chat-title").textContent = current.title;
}

function setBusy(busy) {
  $("send").disabled = busy;
  $("stop").hidden = !busy;
}

AxiomAttach.start();
$("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.runId) return;
  if (AxiomAttach.reading()) { hint("Still reading your file. Send again in a moment."); return; }
  const files = AxiomAttach.count();
  const text = $("input").value.trim() || (files ? `Read the added file${files === 1 ? "" : "s"} and tell me the main points.` : "");
  if (!text) return;
  const typed = $("input").value;
  $("input").value = "";
  try { await send(text); } catch (error) {
    if (files && !$("input").value) $("input").value = typed;
    alertInline(error.message);
    setBusy(false);
  }
});
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("composer").requestSubmit(); }
});
$("stop").addEventListener("click", () => state.runId && api("POST", `/api/runs/${state.runId}/stop`).catch(() => {}));
$("new-chat").addEventListener("click", () => newConversation(null));

// ---- folders -------------------------------------------------------------------
async function pickWith(method) {
  if (window.pywebview && window.pywebview.api && window.pywebview.api[method]) return window.pywebview.api[method]();
  return "";
}

$("add-folder").addEventListener("click", () => { $("folder-error").textContent = ""; $("folder-dialog").showModal(); $("folder-path").focus(); });
$("folder-browse").addEventListener("click", async () => { const path = await pickWith("pick_folder"); if (path) $("folder-path").value = path; });
$("folder-save").addEventListener("click", async (event) => {
  event.preventDefault();
  const mode = document.querySelector('input[name="mode"]:checked').value;
  try {
    await api("POST", "/api/folders", { path: $("folder-path").value, mode });
    $("folder-dialog").close();
    $("folder-path").value = "";
    await refresh();
  } catch (error) { $("folder-error").textContent = error.message; }
});

async function removeFolder(folder) {
  await api("DELETE", `/api/folders/${folder.id}`);
  await refresh();
}

// ---- jobs ----------------------------------------------------------------------
// Long work (pictures, video) runs one job at a time on the graphics card. The list
// shows each job's stage and progress; AI-started jobs carry the "*" marker.
let jobTimer = null;
function renderJobs(jobs) {
  const list = $("job-list");
  list.replaceChildren();
  const shown = (jobs || []).slice(0, 8);
  $("rail-jobs").hidden = !shown.some((job) => job.state === "queued" || job.state === "running");
  if (!shown.length) list.append(el("li", { class: "hint", text: "No jobs right now." }));
  for (const job of shown) {
    const pct = Math.round((job.progress || 0) * 100);
    const words = { queued: "Waiting", running: `${job.stage} · ${pct}%`, complete: "Done", failed: `Failed: ${job.error}`, cancelled: "Cancelled" };
    const item = el("li", { class: `job ${job.state}` },
      el("span", { class: "job-title", text: `${job.by_ai ? "* " : ""}${job.title}` }),
      el("span", { class: "job-stage", text: words[job.state] || job.state }));
    if (job.state === "running") {
      const bar = el("progress", { max: "100", value: String(pct), "aria-label": `${job.title} progress` });
      item.append(bar);
    }
    if (job.state === "queued" || job.state === "running") {
      item.append(el("button", { class: "link", type: "button", text: "Cancel", "aria-label": `Cancel ${job.title}`, onclick: async () => {
        try { await api("POST", `/api/jobs/${job.id}/cancel`); await pollJobs(); } catch (error) { alertInline(error.message); }
      } }));
    }
    list.append(item);
  }
}
async function pollJobs() {
  clearTimeout(jobTimer);
  try {
    const { jobs } = await api("GET", "/api/jobs");
    renderJobs(jobs);
    if (jobs.some((job) => job.state === "queued" || job.state === "running")) {
      jobTimer = setTimeout(async () => { await pollJobs(); await refresh(); }, 1500);
    }
  } catch (error) { /* the chat keeps working */ }
}

// ---- settings ------------------------------------------------------------------
const NUMBER_FIELDS = ["context_size", "gpu_layers", "cpu_moe_layers", "parallel_agents", "max_steps_per_turn", "temperature", "max_output_tokens"];

// Settings shows one group of cards at a time; each card names its group in data-tab. Save
// still saves every group. A card without a group shows under "Other" rather than nowhere.
const SETTINGS_TABS = ["Assistant", "Chat model", "Voice", "Avatar", "Computer and network", "People", "Rules and checks", "Other"];
const settingsCards = [...document.querySelectorAll("#settings-panes > .card")];
const cardTab = (card) => (SETTINGS_TABS.includes(card.dataset.tab) ? card.dataset.tab : "Other");
function showSettingsTab(name) {
  for (const card of settingsCards) card.classList.toggle("off", cardTab(card) !== name);
  for (const button of $("settings-nav").children) button.setAttribute("aria-pressed", String(button.textContent === name));
  $("settings-panes").scrollTop = 0;
}
$("settings-nav").append(...SETTINGS_TABS.filter((name) => settingsCards.some((card) => cardTab(card) === name))
  .map((name) => el("button", { type: "button", text: name, onclick: () => showSettingsTab(name) })));
showSettingsTab("Assistant");

function fillSettings() {
  const settings = state.data.settings;
  $("engine-mode").value = settings.engine_mode;
  $("engine-path").value = settings.engine_path;
  $("external-url").value = settings.external_url;
  $("external-model").value = settings.external_model || "";
  $("remote_model_url").value = settings.remote_model_url || "";
  $("remote_model_name").value = settings.remote_model_name || "";
  $("remote_frees_gpu").checked = settings.remote_frees_gpu !== false;
  $("sealed_vpn").value = settings.sealed_vpn || "";
  $("share_preferences").checked = settings.share_preferences !== false;
  renderShareStatus();
  $("model-key").value = "";
  renderRemoteStatus();
  for (const name of NUMBER_FIELDS) $(name).value = settings[name];
  $("model_thinking").checked = Boolean(settings.model_thinking);
  $("auto_context").checked = settings.auto_context !== false;
  $("engine_autostart").checked = settings.engine_autostart !== false;
  $("network_scan").checked = Boolean(settings.network_scan);
  $("wireshark").checked = Boolean(settings.wireshark);
  $("web_lookup").checked = Boolean(settings.web_lookup);
  $("osap_map").checked = Boolean(settings.osap_map);
  $("photo_places").checked = Boolean(settings.photo_places);
  $("search-key").value = "";
  renderSearchKey();
  $("self_check").checked = Boolean(settings.self_check);
  $("self_improve").checked = settings.self_improve !== false;
  $("learn_lessons").checked = Boolean(settings.learn_lessons);
  $("self_check_hour").value = settings.self_check_hour ?? 3;
  renderSelfCheck();
  $("assistant_name").value = settings.assistant_name || "";
  $("assistant_full_name").value = settings.assistant_full_name || "";
  $("app_icon").value = settings.app_icon || "";
  $("whole_computer").checked = settings.whole_computer === true;
  $("computer_keep_out").value = settings.computer_keep_out || "";
  for (const { key, box } of OTHERS) {
    const [on, address, name] = OTHER_KEYS.map((part) => part + key);
    $(on).checked = settings[on] === true;
    $(address).value = settings[address] || "";
    $(name).value = settings[name] || "";
    $(`pairing-code${box}`).value = "";
  }
  renderOtherStatus();
  $("rules_note").value = settings.rules_note || "";
  $("tests_folder").value = settings.tests_folder || "";
  renderTests();
  toggleEngineRows();
  renderModels();
  fillVoiceSettings();
}

function toggleEngineRows() {
  const external = $("engine-mode").value === "external";
  $("engine-path-row").hidden = external;
  $("external-url-row").hidden = !external;
  $("external-model-row").hidden = !external;
}

function renderModels() {
  const list = $("model-list");
  list.replaceChildren();
  if (!state.data.models.length) list.append(el("li", { class: "hint", text: "No models yet. Add a .gguf file, or find the ones LM Studio already downloaded." }));
  for (const model of state.data.models) {
    const radio = el("input", { type: "radio", name: "active-model", value: model.id, checked: model.id === state.data.settings.active_model_id, disabled: model.status !== "ready" });
    const size = `${(model.bytes / 1024 ** 3).toFixed(1)} GB`;
    const status = model.status === "ready" ? size : model.status === "checking" ? `${size} · checking file…` : `failed: ${model.error}`;
    list.append(el("li", {}, el("label", {}, radio, el("span", { text: ` ${model.name} (${status})` })),
      el("button", { class: "icon", type: "button", text: "✕", "aria-label": `Remove model ${model.name}`, onclick: async () => { await api("DELETE", `/api/models/${model.id}`); await refresh(); renderModels(); } })));
  }
  const owner = $("owner_model_id");
  owner.replaceChildren(el("option", { value: "", text: "None" }));
  for (const model of state.data.models.filter((item) => item.status === "ready")) {
    owner.append(el("option", { value: model.id, text: model.name, selected: model.id === state.data.settings.owner_model_id }));
  }
  $("owner_model_on").checked = Boolean(state.data.settings.owner_model_on);
  if (state.data.models.some((model) => model.status === "checking") && $("settings-dialog").open) setTimeout(async () => { await refresh(); renderModels(); }, 2000);
}

async function addModel(path) {
  try {
    await api("POST", "/api/models", { path });
    $("model-path").value = "";
    await refresh();
    renderModels();
    $("settings-error").textContent = "";
  } catch (error) { $("settings-error").textContent = error.message; }
}

$("open-settings").addEventListener("click", async () => {
  await refresh();
  fillSettings();
  $("settings-error").textContent = "";
  $("settings-dialog").showModal();
  try {
    const hw = await api("GET", "/api/hardware");
    const gpu = hw.best_gpu ? `${hw.best_gpu.name} with ${hw.best_gpu.vram_gb} GB of graphics memory` : "No graphics card found that the engine can use";
    $("hardware-text").textContent = `${gpu}; ${hw.ram_gb} GB of memory; ${hw.cpu_threads} processor threads. Suggested model: ${hw.suggestion.name} (about ${hw.suggestion.file_gb} GB). ${hw.suggestion.why}`;
    $("apply-tuning")?.remove();
    const apply = el("button", { id: "apply-tuning", class: "link", type: "button", text: "Use the suggested tuning" });
    apply.addEventListener("click", () => { $("gpu_layers").value = -1; $("cpu_moe_layers").value = hw.suggestion.cpu_moe_layers || 0; apply.textContent = "Applied. Press Save."; });
    $("hardware-text").after(apply);
  } catch (error) { $("hardware-text").textContent = "Could not read the hardware."; }
});
$("engine-mode").addEventListener("change", toggleEngineRows);
function renderShareStatus() {
  const sync = state.data.prefsync || {};
  let text = sync.on ? "On." : sync.why_not === "off" ? "Off." : `Not working: ${sync.why_not || "unknown"}.`;
  const last = sync.last;
  if (last && (last.keys?.length || last.skipped?.length)) {
    const when = new Date(last.at).toLocaleString();
    if (last.keys?.length) text += ` Last change from ${last.from}, ${when}: ${last.keys.join(", ")}.`;
    if (last.skipped?.length) text += ` Not set up on this computer, so left as is: ${last.skipped.join(", ")}.`;
  }
  $("share-status").textContent = text;
}
async function checkRemoteNow(where, list, wake) {
  where.textContent = "Checking the other computer…";
  list.hidden = true;
  try {
    const result = await api("POST", "/api/remote-model/check");
    list.replaceChildren(...(result.steps || []).map((step) => { const item = document.createElement("li"); item.textContent = `${step.ok ? "OK" : "Problem"}: ${step.detail}`; return item; }));
    list.hidden = !(result.steps || []).length;
    if (wake) wake.hidden = !result.can_wake;
    await refresh();
    where.textContent = result.summary;
  } catch (error) { where.textContent = error.message; }
}
// The answer has its own box under the button: the line by the message box is wiped at every
// refresh and hidden during a conversation, so there it looked as if nothing happened.
$("remote-check").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  $("link-result").hidden = false;
  $("link-wake").hidden = true;
  button.disabled = true;
  try { await checkRemoteNow($("link-summary"), $("link-steps"), $("link-wake")); } finally { button.disabled = false; }
});
$("link-wake").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  $("link-steps").hidden = true;
  $("link-summary").textContent = "Waking the other computer… This can take up to a minute.";
  try {
    const result = await api("POST", "/api/remote-model/wake");
    button.hidden = result.awake;
    await refresh();
    $("link-summary").textContent = result.summary;
  } catch (error) { $("link-summary").textContent = error.message; } finally { button.disabled = false; }
});
$("link-close").addEventListener("click", () => { $("link-result").hidden = true; $("remote-check").focus(); });
$("link-result").addEventListener("keydown", (event) => { if (event.key === "Escape") $("link-close").click(); });
$("remote-check-settings").addEventListener("click", () => checkRemoteNow($("remote-status"), $("remote-steps")));

function renderRemoteStatus() {
  const remote = state.data.remote_model || {};
  const key = state.data.model_key_set ? "A model key is set." : "No model key set.";
  const words = { off: "Off.", checking: "Checking…", up: `Connected: ${remote.model}.`, down: remote.error || "Not reachable." };
  $("remote-status").textContent = `${words[remote.state] || ""} ${key}`;
  $("model-key").placeholder = state.data.model_key_set ? "Set (hidden). Type a new one to replace it." : "Not set";
}
async function saveModelKey(key) {
  try {
    await api("POST", "/api/model-key", { key });
    $("model-key").value = "";
    await refresh();
    renderRemoteStatus();
    $("settings-error").textContent = "";
  } catch (error) { $("settings-error").textContent = error.message; }
}
// One button saves both: the address (with the rest of Settings) and, if typed, the key.
$("model-key-save").addEventListener("click", async () => {
  if (!(await saveSettings())) return;
  if ($("model-key").value) await saveModelKey($("model-key").value);
  renderRemoteStatus();
  if (!$("settings-error").textContent) flashSaved();
});
$("model-key-clear").addEventListener("click", () => saveModelKey(""));
// Two other computers: the settings of the second end in _2, its boxes in -2.
const OTHERS = [
  { id: "other-computer", key: "", box: "" },
  { id: "other-computer-2", key: "_2", box: "-2" },
];
const OTHER_KEYS = ["other_computer", "other_computer_address", "other_computer_name"];
const otherNow = (slot) => (state.data.other_computers || []).find((other) => other.id === slot.id) || {};
function renderOtherStatus() {
  for (const slot of OTHERS) {
    const other = otherNow(slot);
    const words = { off: "Off.", checking: "Checking…", up: "Connected.", down: other.error || "Not reachable." };
    $(`other-status${slot.box}`).textContent = `${words[other.state] || ""} ${other.code_set ? "A pairing code is set." : ""}`.trim();
    $(`pairing-code${slot.box}`).placeholder = other.code_set ? "Set (hidden). Type a new one to replace it." : "Not set";
  }
}
async function savePairing(slot, code) {
  try {
    if (code !== null) await api("POST", "/api/pairing-code", { code, computer: slot.id });
    $(`pairing-code${slot.box}`).value = "";
    for (let tries = 0; tries < 6; tries += 1) {  // the first look takes a second or two
      await refresh();
      renderOtherStatus();
      if (otherNow(slot).state !== "checking") break;
      await new Promise((done) => setTimeout(done, 700));
    }
    $("settings-error").textContent = "";
    return true;
  } catch (error) { $("settings-error").textContent = error.message; return false; }
}
for (const slot of OTHERS) {
  $(`pairing-save${slot.box}`).addEventListener("click", async () => {
    const code = $(`pairing-code${slot.box}`).value;
    if (!(await saveSettings())) return;
    if (!code.trim() && !otherNow(slot).code_set) {
      $("settings-error").textContent = "Type the pairing code first. The helper's window on the other computer shows it.";
      $(`pairing-code${slot.box}`).focus();
      return;
    }
    if (await savePairing(slot, code.trim() || null)) flashSaved();
  });
  $(`pairing-clear${slot.box}`).addEventListener("click", () => savePairing(slot, ""));
}
$("external-model-load").addEventListener("click", async () => {
  try {
    await api("POST", "/api/settings", { ...state.data.settings, engine_mode: "external", external_url: $("external-url").value });
    const { models } = await api("GET", "/api/engine/external-models");
    $("external-model-list").replaceChildren(...models.map((name) => el("option", { value: name })));
    $("settings-error").textContent = models.length ? `Models on the server: ${models.join(", ")}` : "The server lists no models.";
  } catch (error) { $("settings-error").textContent = error.message; }
});
$("engine-browse").addEventListener("click", async () => { const path = await pickWith("pick_file"); if (path) $("engine-path").value = path; });
$("model-browse").addEventListener("click", async () => { const path = await pickWith("pick_file"); if (path) $("model-path").value = path; });
$("app-icon-browse").addEventListener("click", async () => { const path = await pickWith("pick_file"); if (path) $("app_icon").value = path; });
$("model-add").addEventListener("click", () => addModel($("model-path").value));
$("model-scan").addEventListener("click", async () => {
  const results = $("scan-results");
  results.replaceChildren(el("li", { class: "hint", text: "Looking…" }));
  const found = await api("POST", "/api/models/scan", {});
  results.replaceChildren();
  if (!found.files.length) results.append(el("li", { class: "hint", text: "No .gguf files found in LM Studio's usual folders." }));
  for (const file of found.files) {
    results.append(el("li", {}, el("span", { text: `${file.name} (${(file.bytes / 1024 ** 3).toFixed(1)} GB)` }),
      el("button", { class: "link", type: "button", text: "Add", onclick: () => addModel(file.path) })));
  }
});
async function renderSearchKey() {
  try { $("search-key").placeholder = (await api("GET", "/api/search-key")).set ? "Set (hidden). Type a new one to replace it." : "Not set"; }
  catch (error) { $("settings-error").textContent = error.message; }
}
$("search-key-clear").addEventListener("click", async () => {
  try { await api("POST", "/api/search-key", { key: "" }); $("search-key").value = ""; await renderSearchKey(); }
  catch (error) { $("settings-error").textContent = error.message; }
});
async function saveSettings() {
  const chosen = document.querySelector('input[name="active-model"]:checked');
  const body = {
    engine_mode: $("engine-mode").value,
    engine_path: $("engine-path").value,
    external_url: $("external-url").value,
    external_model: $("external-model").value,
    remote_model_url: $("remote_model_url").value,
    remote_model_name: $("remote_model_name").value,
    remote_frees_gpu: $("remote_frees_gpu").checked, sealed_vpn: $("sealed_vpn").value,
    share_preferences: $("share_preferences").checked,
    active_model_id: chosen ? chosen.value : state.data.settings.active_model_id,
  };
  for (const name of NUMBER_FIELDS) body[name] = Number($(name).value);
  body.model_thinking = $("model_thinking").checked;
  body.auto_context = $("auto_context").checked;
  body.engine_autostart = $("engine_autostart").checked;
  body.network_scan = $("network_scan").checked;
  body.wireshark = $("wireshark").checked;
  body.web_lookup = $("web_lookup").checked;
  body.osap_map = $("osap_map").checked;
  body.photo_places = $("photo_places").checked;
  body.owner_model_id = $("owner_model_id").value;
  body.owner_model_on = $("owner_model_on").checked && Boolean(body.owner_model_id);
  body.self_check = $("self_check").checked;
  body.self_improve = $("self_improve").checked;
  body.learn_lessons = $("learn_lessons").checked;
  body.self_check_hour = Number($("self_check_hour").value);
  body.assistant_name = $("assistant_name").value;
  body.assistant_full_name = $("assistant_full_name").value;
  body.app_icon = $("app_icon").value;
  body.whole_computer = $("whole_computer").checked;
  body.computer_keep_out = $("computer_keep_out").value;
  for (const { key } of OTHERS) {
    const [on, address, name] = OTHER_KEYS.map((part) => part + key);
    body[on] = $(on).checked;
    body[address] = $(address).value;
    body[name] = $(name).value;
  }
  body.rules_note = $("rules_note").value;
  body.tests_folder = $("tests_folder").value;
  Object.assign(body, voiceSettingsBody());
  try {
    await api("POST", "/api/settings", body);
    $("settings-error").textContent = "";
    await refresh();
    renderSpeakToggle();
    return true;
  } catch (error) { $("settings-error").textContent = error.message; return false; }
}
// Enter in a Settings box saves (a plain form would press Close, the first button, and lose the change).
$("settings-form").addEventListener("keydown", async (event) => {
  if (event.key !== "Enter" || event.isComposing || event.shiftKey) return;
  const field = event.target;
  if (!(field instanceof HTMLInputElement) || ["checkbox", "radio", "button", "submit"].includes(field.type)) return;
  event.preventDefault();
  if (field.id.startsWith("guard")) return;  // PIN boxes: their own buttons, never a Settings save
  if (field.id.startsWith("door-")) { if (field.id === "door-address") return; if (field.id === "door-site") { $("door-site-save").click(); return; } $("door-add").click(); return; }
  if (field.id === "model-path") { $("model-add").click(); return; }
  const slot = OTHERS.find(({ key, box }) => [`pairing-code${box}`, `other_computer_address${key}`, `other_computer_name${key}`].includes(field.id));
  if (slot) { $(`pairing-save${slot.box}`).click(); return; }
  if (field.id === "model-key" || field.id === "remote_model_url" || field.id === "remote_model_name") { $("model-key-save").click(); return; }
  if (field.id === "search-key") { if (await saveTypedCodes()) { await renderSearchKey(); flashSaved(); } return; }
  if (await saveSettings()) flashSaved();
});
// The main Save takes a typed key or code too. It used to close the window and lose them without a word.
async function saveTypedCodes() {
  try {
    if ($("model-key").value) await api("POST", "/api/model-key", { key: $("model-key").value });
    $("model-key").value = "";
    if ($("search-key").value) await api("POST", "/api/search-key", { key: $("search-key").value });
    $("search-key").value = "";
    for (const { id, box } of OTHERS) {
      const typed = $(`pairing-code${box}`);
      if (typed.value.trim()) await api("POST", "/api/pairing-code", { code: typed.value, computer: id });
      typed.value = "";
    }
    await refresh();
    return true;
  } catch (error) { $("settings-error").textContent = error.message; return false; }
}
function flashSaved() {
  $("settings-saved").textContent = "Saved.";
  setTimeout(() => { $("settings-saved").textContent = ""; }, 2500);
}
$("settings-save").addEventListener("click", async (event) => {
  event.preventDefault();
  if (await saveSettings() && await saveTypedCodes()) $("settings-dialog").close();
});

// ---- self-check (see selfcheck.py) ----------------------------------------------------
let selfCheckTimer = null;
async function renderSelfCheck() {
  let data;
  try { data = await api("GET", "/api/selfcheck"); } catch (error) { $("selfcheck-status").textContent = error.message; return; }
  const running = data.state === "running";
  $("selfcheck-run").hidden = running;
  $("selfcheck-stop").hidden = !running;
  const last = (data.reports || [])[0];
  let line = running ? `Checking: ${data.stage}…` : last ? `Last check ${new Date(last.started).toLocaleString()}` : "No check yet.";
  if (!running && last) {
    const broken = (last.health || []).filter((item) => !item.ok).map((item) => `${item.name}${item.detail ? ` (${item.detail})` : ""}`);
    line += broken.length ? `. Needs a look: ${broken.join("; ")}` : ". Everything healthy";
    if (last.tests) line += `. Score ${pct(last.tests.score)}${last.change !== null && last.change !== undefined ? ` (${last.change >= 0 ? "+" : ""}${Math.round(last.change * 100)} points since the last check)` : ""}`;
    if (last.stopped) line += ". Stopped early because you needed her";
    if (last.error) line += `. ${last.error}`;
    line += ".";
  }
  if (!running && data.due && !["off", "done today"].includes(data.due) && !String(data.due).startsWith("waits for")) line += ` Waiting: ${data.due}.`;
  $("selfcheck-status").textContent = line;
  const list = $("selfcheck-list");
  list.replaceChildren();
  for (const report of data.reports || []) {
    if (report.lesson?.when) list.append(el("li", {}, el("span", { text: `${new Date(report.started).toLocaleDateString()} · Tested a lesson: ${lessonTest(report.lesson)}` })));
    const change = report.improvement;
    if (!change || !change.skill) continue;
    const text = `${new Date(report.started).toLocaleDateString()} · ${change.skill}: ${change.why}`;
    const item = el("li", {}, el("span", { text }));
    if (change.kept && change.change_id) {
      item.append(el("button", { class: "link", type: "button", text: "Undo", onclick: async () => {
        try { await api("POST", "/api/selfcheck/undo", { change_id: change.change_id }); $("selfcheck-status").textContent = `Put ${change.skill} back as it was.`; }
        catch (error) { $("selfcheck-status").textContent = error.message; }
      } }));
    }
    list.append(item);
  }
  clearTimeout(selfCheckTimer);
  if (running && $("settings-dialog").open) selfCheckTimer = setTimeout(renderSelfCheck, 3000);
}
$("selfcheck-run").addEventListener("click", async () => {
  try { await api("POST", "/api/selfcheck/run", {}); } catch (error) { $("selfcheck-status").textContent = error.message; return; }
  renderSelfCheck();
});
$("selfcheck-stop").addEventListener("click", async () => { await api("POST", "/api/selfcheck/stop", {}); renderSelfCheck(); });

// ---- rules and tests ----------------------------------------------------------------
let testsTimer = null;
const pct = (value) => `${Math.round((value || 0) * 100)}%`;

async function renderTests() {
  let data;
  try { data = await api("GET", "/api/tests"); } catch (error) { $("tests-status").textContent = error.message; return; }
  const run = data.state || {};
  const running = run.state === "running";
  $("tests-run").disabled = running || !data.tests.length;
  $("tests-stop").hidden = !running;
  let status = `${data.tests.length} tests in ${data.folder}.`;
  if (running) status = `Running test ${run.done + 1} of ${run.count} (${run.current})…`;
  else if (run.state === "failed") status = `The test run failed: ${run.error}`;
  if (data.problems.length) status += ` ${data.problems.join(" ")}`;
  $("tests-status").textContent = status;
  const box = $("tests-results");
  box.replaceChildren();
  const last = data.results[0];
  if (last) {
    const detail = await api("GET", `/api/tests/results/${last.id}`).catch(() => null);
    box.append(el("p", { text: `Last run ${new Date(last.finished).toLocaleString()} on ${last.model || "the model"}: score ${pct(last.score)} (checks ${pct(last.checks)}, grade ${Number(last.grade || 0).toFixed(1)} of 5)${last.stopped ? ", stopped early" : ""}.` }));
    if (data.results.length > 1) {
      box.append(el("p", { class: "hint", text: "Earlier: " + data.results.slice(1, 6).map((item) => `${pct(item.score)} (${new Date(item.finished).toLocaleDateString()})`).join(", ") }));
    }
    if (detail) {
      const list = el("ul", { class: "tests-list" });
      for (const row of detail.tests) {
        const problems = [...row.checks.missing.map((item) => `missing ${item}`), ...row.checks.found_banned.map((item) => `said ${item}`)];
        const line = `${row.id} ${pct(row.score)}${row.mark ? ` · grade ${row.mark}` : ""}${problems.length ? ` · ${problems.join("; ")}` : ""}${row.reason ? ` · ${row.reason}` : ""}${row.error ? ` · ${row.error}` : ""}`;
        const item = el("li", {}, el("details", {}, el("summary", { text: line }), el("pre", { class: "test-answer", text: row.answer || "(no answer)" })));
        list.append(item);
      }
      box.append(list);
    }
  }
  clearTimeout(testsTimer);
  if (running && $("settings-dialog").open) testsTimer = setTimeout(renderTests, 3000);
}
$("tests-run").addEventListener("click", async () => {
  if (!(await saveSettings())) return;
  try { await api("POST", "/api/tests/run", {}); } catch (error) { $("tests-status").textContent = error.message; return; }
  renderTests();
});
$("tests-stop").addEventListener("click", async () => { await api("POST", "/api/tests/stop", {}); renderTests(); });

// ---- activity ------------------------------------------------------------------
// ---- skills & plugins -------------------------------------------------------------
const PERMISSION_WORDS = { network: "Internet", files: "Files", keys: "Keys" };

function toggle(label, checked, onchange, aria) {
  const input = el("input", { type: "checkbox", checked, "aria-label": aria });
  input.addEventListener("change", () => onchange(input.checked));
  return el("label", { class: "check" }, input, el("span", { text: label }));
}

// ---- lessons from everyday work (see lessons.py) -------------------------------------
const lessonsLater = new Set();  // "Later" hides a card until the app is opened again

function lessonTest(test) {
  const scores = `${pct(test.with)} with it, ${pct(test.without)} without`;
  const how = test.result === "helps" ? "it helps" : test.result === "worse" ? "answers got worse" : "no clear difference";
  return `${how} (${scores}, ${test.tests} tests)${test.dropped ? ", so it was switched off" : ""}`;
}

async function renderLessonCard(force = false) {
  const card = $("lesson-card");
  if (!state.data?.lessons_waiting) { card.hidden = true; return; }
  if (!force && !card.hidden) return;  // never redraw under the person's own edit
  let drafts;
  try { drafts = (await api("GET", "/api/lessons")).drafts; } catch { return; }
  const draft = drafts.find((item) => !lessonsLater.has(item.id));
  card.hidden = !draft;
  if (!draft) return;
  const text = el("textarea", { rows: "2", maxlength: "240" });
  text.value = draft.lesson;
  const words = el("input", { type: "text", maxlength: "300" });
  words.value = draft.triggers.join(", ");
  const problem = el("p", { class: "error-msg", role: "alert" });
  const decide = async (body) => {
    try { await api("POST", `/api/lessons/drafts/${draft.id}`, body); } catch (error) { problem.textContent = error.message; return; }
    card.hidden = true;
    refresh();
  };
  const from = draft.origin === "coached" ? "From a coaching round." : draft.correction ? `You asked: "${draft.asked}" Then you said: "${draft.correction}"` : `From this job, where a step kept failing until it worked: "${draft.asked}"`;
  card.replaceChildren(
    el("h3", { id: "lesson-title", text: `${assistantName() || "The assistant"} wants to learn this. Keep it?` }),
    el("p", { class: "hint", text: from }),
    el("label", {}, "Lesson", text),
    el("label", {}, "Use it when a message has one of these words", words),
    problem,
    el("div", { class: "actions" },
      el("button", { class: "primary", type: "button", text: "Keep", onclick: () => decide({ keep: true, lesson: text.value, triggers: words.value }) }),
      el("button", { class: "danger", type: "button", text: "Reject", onclick: () => decide({ keep: false }) }),
      el("button", { class: "ghost", type: "button", text: "Later", onclick: () => { lessonsLater.add(draft.id); renderLessonCard(true); } })));
}
// She writes lessons while nobody is here, so look when the person comes back. No timer: that
// would count as use and keep safe mode from locking.
window.addEventListener("focus", () => { if (state.data && !state.data.guard?.locked) refresh().catch(() => {}); });

function renderLessons(kept, fail) {
  $("lesson-none").hidden = kept.length > 0;
  const act = async (method, name, body) => { try { renderLessons((await api(method, `/api/lessons/${name}`, body)).kept, fail); } catch (error) { fail(error); } };
  $("lesson-list").replaceChildren(...kept.map((item) => {
    const use = item.used ? `Used ${item.used} time${item.used === 1 ? "" : "s"}${item.corrected ? `, and you corrected ${item.corrected} of those answers` : ""}.` : "Not used yet.";
    return el("li", {},
      toggle("", item.enabled, (on) => act("POST", item.name, { enabled: on }), `Use this lesson: ${item.lesson}`),
      el("span", { class: "ext-name", text: item.lesson }),
      el("span", { class: "ext-tags" }, item.origin === "coached" ? el("span", { class: "badge", text: "coached" }) : null),
      el("span", { class: "ext-desc", text: `For: ${item.when}. Words: ${item.triggers.join(", ")}. ${use} ${item.test ? `Last test: ${lessonTest(item.test)}.` : "Not tested yet."}` }),
      el("div", { class: "ext-controls" }, el("button", { class: "link", type: "button", text: "Remove", onclick: () => act("DELETE", item.name) })));
  }));
}

async function renderExtensions() {
  const data = await api("GET", "/api/extensions");
  $("skills-folder").textContent = data.skills_folder;
  const fail = (error) => { $("extensions-error").textContent = error.message; };
  const skills = $("skill-list");
  skills.replaceChildren();
  for (const skill of data.skills) {
    skills.append(el("li", {},
      toggle("", skill.enabled, async (on) => { try { await api("POST", `/api/skills/${skill.name}`, { enabled: on }); } catch (error) { fail(error); } }, `Use the ${skill.name} skill`),
      el("span", { class: "ext-name", text: skill.name }),
      el("span", { class: "ext-tags" }, el("span", { class: "badge", text: skill.source })),
      el("span", { class: "ext-desc", text: skill.description })));
  }
  renderLessons((await api("GET", "/api/lessons")).kept, fail);
  const plugins = $("plugin-list");
  plugins.replaceChildren();
  for (const plugin of data.plugins) {
    const controls = el("div", { class: "ext-controls" });
    if (plugin.id !== "files") {
      controls.append(toggle("Ask me before each use", plugin.ask, async (on) => { try { await api("POST", `/api/plugins/${plugin.id}`, { ask: on }); } catch (error) { fail(error); } }));
    }
    if (!plugin.builtin) {
      controls.append(el("span", { class: "hint", text: plugin.command.join(" ") }),
        el("button", { class: "link", type: "button", text: "Remove", onclick: async () => { try { await api("DELETE", `/api/plugins/${plugin.id}`); await renderExtensions(); } catch (error) { fail(error); } } }));
    }
    plugins.append(el("li", {},
      toggle("", plugin.enabled, async (on) => { try { await api("POST", `/api/plugins/${plugin.id}`, { enabled: on }); } catch (error) { fail(error); } }, `Switch on the ${plugin.name} plugin`),
      el("span", { class: "ext-name", text: plugin.name }),
      el("span", { class: "ext-tags" }, ...(plugin.permissions.map((item) => el("span", { class: "badge", text: PERMISSION_WORDS[item] || item }))), el("span", { class: "badge", text: plugin.builtin ? "built-in" : "added" })),
      el("span", { class: "ext-desc", text: plugin.description || "" }),
      controls));
  }
}

// ---- voices: pick and hear the voice that reads answers -----------------------------
const SAMPLE_LINES = {
  "American English": "Hello. This is how I will sound when I read my answers to you.",
  "British English": "Hello. This is how I will sound when I read my answers to you.",
  Spanish: "Hola. Así sonaré cuando lea mis respuestas.",
  French: "Bonjour. Voici ma voix quand je lis mes réponses.",
  Hindi: "नमस्ते। मैं आपके उत्तर इस आवाज़ में पढ़ूँगा।",
  Italian: "Ciao. Questa è la mia voce quando leggo le risposte.",
  Japanese: "こんにちは。これが答えを読むときの私の声です。",
  "Brazilian Portuguese": "Olá. Esta é a minha voz quando leio as respostas.",
  "Mandarin Chinese": "你好。这是我朗读回答时的声音。",
};
const OWN_VOICE_LINE = "Hello. This is my own voice, reading the answer to you.";

async function useVoice(changes) {
  try {
    await api("POST", "/api/settings", { ...state.data.settings, ...changes });
    await refresh();
    $("voices-error").textContent = "";
  } catch (error) { $("voices-error").textContent = error.message; }
}

async function tryVoice(button, text, trial) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "…";
  try {
    stopSpeaking();
    voice.speakToken += 1;
    voice.speaking = true;
    $("stop-speaking").hidden = false;
    await playBlob(await apiSpeech(text, trial));
  } catch (error) { $("voices-error").textContent = error.message; }
  finally {
    voice.speaking = false;
    $("stop-speaking").hidden = true;
    button.disabled = false;
    button.textContent = label;
  }
}

function voiceRow({ id, label, detail, checked, onpick, onplay }) {
  const radio = el("input", { type: "radio", name: "answer-voice", id, checked });
  radio.addEventListener("change", () => { if (radio.checked) onpick(); });
  const row = el("li", { class: "voice-row" }, radio, el("label", { for: id, text: label }));
  if (detail) row.append(el("span", { class: "hint", text: detail }));
  if (onplay) {
    const play = el("button", { class: "ghost play", type: "button", text: "▶", "aria-label": `Hear ${label}` });
    play.addEventListener("click", () => onplay(play));
    row.append(play);
  }
  return row;
}

async function renderVoices() {
  const data = await api("GET", "/api/voice/voices");
  const current = data.current;
  const box = $("voice-groups");
  box.replaceChildren();
  const own = el("ul", { class: "voice-list" }, voiceRow({
    id: "voice-own", label: "Your own voice",
    detail: !data.voicea.configured ? "Not set up yet: Settings > Voice > Your own voice." : data.voicea.state === "ready" ? "Loaded." : data.voicea.state === "failed" ? data.voicea.detail : "Loads the first time it speaks (can take a few minutes). Slow on the processor: better for reading answers than for conversation mode.",
    checked: current.voice_tts === "voicea",
    onpick: () => useVoice({ voice_tts: "voicea" }),
    onplay: data.voicea.configured ? (button) => tryVoice(button, OWN_VOICE_LINE, { voice_tts: "voicea" }) : null,
  }));
  box.append(el("section", { class: "card" }, el("h3", { text: "Your own voice" }), own));
  const groups = new Map();
  for (const item of data.kokoro.voices) {
    if (!groups.has(item.language)) groups.set(item.language, []);
    groups.get(item.language).push(item);
  }
  const kokoro = el("section", { class: "card" }, el("h3", { text: "Kokoro voices" }));
  if (!data.kokoro.ready) kokoro.append(el("p", { class: "hint", text: "Kokoro isn't set up yet: Settings > Voice > Voice for answers > Kokoro." }));
  for (const [language, items] of groups) {
    const list = el("ul", { class: "voice-list" });
    for (const item of items) {
      list.append(voiceRow({
        id: `voice-${item.name}`, label: `${item.label}${item.gender ? ` (${item.gender})` : ""}`,
        checked: current.voice_tts === "kokoro" && current.voice_kokoro_voice === item.name,
        onpick: () => useVoice({ voice_tts: "kokoro", voice_kokoro_voice: item.name }),
        onplay: (button) => tryVoice(button, SAMPLE_LINES[item.language] || SAMPLE_LINES["American English"], { voice_tts: "kokoro", voice_kokoro_voice: item.name }),
      }));
    }
    kokoro.append(el("details", { open: language === "American English" || language === "British English" || items.some((item) => item.name === current.voice_kokoro_voice) }, el("summary", { text: `${language} · ${items.length}` }), list));
  }
  box.append(kokoro);
  const indonesian = el("section", { class: "card" }, el("h3", { text: "Indonesian" }));
  if (current.voice_indonesian_model) {
    const play = el("button", { class: "ghost", type: "button", text: "▶ Try it", "aria-label": "Try the Indonesian voice" });
    play.addEventListener("click", () => tryVoice(play, "Halo, apa kabar? Saya siap membantu Anda hari ini.", { voice_tts: "piper" }));
    indonesian.append(el("p", { class: "hint", text: "Replies in Indonesian are read with this voice automatically, whatever voice you pick above." }), play);
  } else {
    indonesian.append(el("p", { class: "hint", text: "Not set up. Add a Piper Indonesian voice in Settings > Voice to have Indonesian replies read aloud in Indonesian." }));
  }
  box.append(indonesian);
  const windows = el("ul", { class: "voice-list" },
    voiceRow({ id: "voice-system", label: "Windows voice", detail: "Built into Windows. Pick which one in Settings > Voice.", checked: current.voice_tts === "system", onpick: () => useVoice({ voice_tts: "system" }) }),
    voiceRow({ id: "voice-off", label: "No spoken answers", checked: current.voice_tts === "off", onpick: () => useVoice({ voice_tts: "off" }) }));
  box.append(el("section", { class: "card" }, el("h3", { text: "Other" }), windows));
}

$("open-voices").addEventListener("click", async () => {
  $("voices-error").textContent = "";
  try { await renderVoices(); } catch (error) { alertInline(error.message); return; }
  $("voices-dialog").showModal();
});

$("open-extensions").addEventListener("click", async () => {
  $("extensions-error").textContent = "";
  try { await renderExtensions(); } catch (error) { alertInline(error.message); return; }
  $("extensions-dialog").showModal();
});

$("plugin-add").addEventListener("click", async () => {
  const permissions = [...document.querySelectorAll('input[name="plugin-perm"]:checked')].map((box) => box.value);
  try {
    await api("POST", "/api/plugins", { name: $("plugin-name").value, command: $("plugin-command").value, args: $("plugin-args").value, permissions });
    for (const id of ["plugin-name", "plugin-command", "plugin-args"]) $(id).value = "";
    $("extensions-error").textContent = "";
    await renderExtensions();
  } catch (error) { $("extensions-error").textContent = error.message; }
});

$("open-activity").addEventListener("click", async () => {
  const { entries } = await api("GET", "/api/audit");
  const list = $("activity-list");
  list.replaceChildren();
  if (!entries.length) list.append(el("li", { class: "hint", text: "Nothing yet. Steps show here as the work happens." }));
  for (const entry of entries.reverse()) {
    const bits = [entry.time.slice(0, 19).replace("T", " "), entry.event, entry.agent, entry.tool, entry.path, entry.command, entry.decision, entry.ok === false ? "FAILED" : ""];
    list.append(el("li", { text: bits.filter(Boolean).join(" · ") }));
  }
  $("activity-dialog").showModal();
});

// ---- voice: talk to it, hear it answer ------------------------------------------------
// The microphone is only open while you hold Ctrl+Space or after you press Talk, until
// you press it again. Audio goes straight to this app's own server and is not saved.
const voice = { recording: false, busy: false, stream: null, ctx: null, source: null, node: null, buffers: [], rate: 48000, started: 0, timer: null, speakToken: 0, audio: null, url: null, speaking: false };
const TARGET_RATE = 16000;
const MAX_RECORD_MS = 120000;

// Speech recognition is told which chat this is, so it can use that chat's remembered names.
function transcribePath() {
  return state.conversationId ? `/api/voice/transcribe?conversation=${encodeURIComponent(state.conversationId)}` : "/api/voice/transcribe";
}

async function apiAudio(path, blob, kind = "audio/wav") {
  const response = await fetch(path, { method: "POST", headers: { "X-Axiom-Token": TOKEN, "Content-Type": kind }, body: blob });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
  return payload;
}

async function apiSpeech(text, trial = null) {
  const response = await fetch("/api/voice/speak", { method: "POST", headers: { "X-Axiom-Token": TOKEN, "Content-Type": "application/json" }, body: JSON.stringify(trial ? { text, try: trial } : { text }) });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.error || `Request failed (${response.status})`);
  }
  return response.blob();
}

// Speech for Sam's live face: the sound comes back padded to whole video frames, with
// where it starts on her timeline (null when her face did not take it).
async function apiSpeechFace(text, face) {
  const response = await fetch("/api/voice/speak", { method: "POST", headers: { "X-Axiom-Token": TOKEN, "Content-Type": "application/json" }, body: JSON.stringify({ text, face }) });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.error || `Request failed (${response.status})`);
  }
  const start = response.headers.get("X-Face-Start");
  return { blob: await response.blob(), faceStart: start === null ? null : Number(start), gesture: response.headers.get("X-Sam-Gesture") || "" };
}

function hint(text) { $("composer-hint").textContent = text || ""; }

function updateMic() {
  const mic = $("mic");
  mic.setAttribute("aria-pressed", voice.recording ? "true" : "false");
  mic.classList.toggle("working", voice.busy);
  if (voice.recording) {
    const seconds = Math.floor((Date.now() - voice.started) / 1000);
    mic.textContent = "Send";
    hint(`Listening… ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`);
  } else {
    mic.textContent = voice.busy ? "…" : "Talk";
  }
}

async function startRecording() {
  if (voice.recording || voice.busy) return;
  stopSpeaking();
  try {
    voice.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (error) {
    alertInline("The microphone is not available. In Windows, open Settings > Privacy & security > Microphone and allow desktop apps.");
    return;
  }
  voice.ctx = new AudioContext();
  voice.rate = voice.ctx.sampleRate;
  voice.source = voice.ctx.createMediaStreamSource(voice.stream);
  voice.node = voice.ctx.createScriptProcessor(4096, 1, 1);
  voice.buffers = [];
  voice.node.onaudioprocess = (event) => { if (voice.recording) voice.buffers.push(new Float32Array(event.inputBuffer.getChannelData(0))); };
  voice.source.connect(voice.node);
  voice.node.connect(voice.ctx.destination);
  voice.recording = true;
  voice.started = Date.now();
  updateMic();
  voice.timer = setInterval(() => { updateMic(); if (Date.now() - voice.started > MAX_RECORD_MS) stopRecording(true); }, 250);
}

function closeMicrophone() {
  clearInterval(voice.timer);
  voice.node?.disconnect();
  voice.source?.disconnect();
  voice.stream?.getTracks().forEach((track) => track.stop());
  voice.ctx?.close().catch(() => {});
  voice.node = voice.source = voice.stream = voice.ctx = null;
}

function downsample(buffers, fromRate) {
  const total = buffers.reduce((sum, part) => sum + part.length, 0);
  const merged = new Float32Array(total);
  let offset = 0;
  for (const part of buffers) { merged.set(part, offset); offset += part.length; }
  if (fromRate === TARGET_RATE) return merged;
  const ratio = fromRate / TARGET_RATE;
  const out = new Float32Array(Math.floor(total / ratio));
  for (let i = 0; i < out.length; i += 1) {
    const start = Math.floor(i * ratio), end = Math.min(total, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j += 1) sum += merged[j];
    out[i] = end > start ? sum / (end - start) : 0;
  }
  return out;
}

function encodeWav(samples, rate) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (offset, value) => { for (let i = 0; i < value.length; i += 1) view.setUint8(offset + i, value.charCodeAt(i)); };
  text(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); text(8, "WAVE");
  text(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  text(36, "data"); view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i += 1) {
    const value = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(44 + i * 2, value < 0 ? value * 0x8000 : value * 0x7fff, true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

async function stopRecording(keep = true) {
  if (!voice.recording) return;
  voice.recording = false;
  const length = Date.now() - voice.started;
  const buffers = voice.buffers;
  voice.buffers = [];
  const rate = voice.rate;
  closeMicrophone();
  if (!keep || length < 400) { hint(""); updateMic(); return; }
  voice.busy = true;
  updateMic();
  hint("Turning your speech into text…");
  try {
    const result = await apiAudio(transcribePath(), encodeWav(downsample(buffers, rate), TARGET_RATE));
    if (!result.text) { hint("I didn't catch anything. Try again a little closer to the microphone."); return; }
    const input = $("input");
    input.value = input.value.trim() ? `${input.value.trim()} ${result.text}` : result.text;
    hint("");
    if (state.data?.settings?.voice_auto_send && !state.runId) $("composer").requestSubmit();
    else input.focus();
  } catch (error) {
    hint("");
    alertInline(error.message);
  } finally {
    voice.busy = false;
    updateMic();
  }
}

$("mic").addEventListener("click", () => (voice.recording ? stopRecording(true) : startRecording()));
let holdingToTalk = false;
document.addEventListener("keydown", (event) => {
  if (event.code === "Space" && event.ctrlKey && !event.shiftKey && !convo.on && !event.repeat && !document.querySelector("dialog[open]")) {
    event.preventDefault();
    holdingToTalk = true;
    startRecording();
  } else if (event.key === "Escape") {
    if (voice.recording) stopRecording(false);
    hushAnswer();
  }
});
document.addEventListener("keyup", (event) => {
  if (holdingToTalk && (event.code === "Space" || event.key === "Control")) {
    holdingToTalk = false;
    stopRecording(true);
  }
});
window.addEventListener("blur", () => { if (holdingToTalk) { holdingToTalk = false; stopRecording(true); } });

// ---- conversation mode: talk back and forth without pressing anything ---------------
// The microphone stays open. When you stop talking for a moment, what you said is
// turned into text and sent; the answer is spoken; then it listens again. While it is
// thinking it ignores the microphone, so it never answers itself. Talking over a spoken
// answer stops it (if that setting is on). Say "stop listening", press the button or
// Ctrl+Shift+Space to end it.
const convo = { on: false, phase: "off", cutRun: null, stream: null, ctx: null, source: null, node: null, detector: null, loudRun: 0, ignoreUntil: 0 };
const CONVO_WORDS = { off: "Conversation", listening: "Listening…", hearing: "Hearing you…", thinking: "Thinking…", speaking: "Speaking…" };

function convoPhase(phase) {
  convo.phase = phase;
  const button = $("convo");
  button.dataset.phase = phase;
  button.setAttribute("aria-pressed", convo.on ? "true" : "false");
  button.textContent = convo.on ? CONVO_WORDS[phase] || "Conversation" : "Conversation";
  $("mic").disabled = convo.on;
}

async function startConversation() {
  if (convo.on) return;
  if (voice.recording) stopRecording(false);
  stopSpeaking();
  try {
    convo.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (error) {
    alertInline("The microphone is not available. In Windows, open Settings > Privacy & security > Microphone and allow desktop apps.");
    return;
  }
  const settings = state.data?.settings || {};
  convo.on = true;
  convo.detector = new SpeechDetector({ pauseMs: Math.round((Number(settings.voice_conversation_pause) || 0.8) * 1000), checkMs: settings.voice_smart_turn ? TURN_CHECK_MS : 0 });
  convo.watch = null;
  convo.ctx = new AudioContext();
  if (settings.voice_smart_turn) {
    const rate = convo.ctx.sampleRate, detector = convo.detector;
    convo.watch = new TurnWatch({
      detector,
      judge: (frames) => apiAudio("/api/voice/turn", encodeWav(downsample(frames, rate).slice(-8 * TARGET_RATE), TARGET_RATE)),
      hear: (frames) => hearWords(frames, rate),
      finished: (text, speechMs) => heardInConversation(Promise.resolve(text), speechMs),
      live: () => convo.on && convo.detector === detector && convo.phase === "hearing" && !convo.muted,
    });
  }
  convo.over = null;
  if (settings.voice_smart_talkover && settings.voice_barge_in) {
    const rate = convo.ctx.sampleRate;
    convo.over = new TalkOver({
      rate, downsample,
      ask: (sound, start) => apiAudio(`/api/voice/talkover${start ? "?start=1" : ""}`, sound, "application/octet-stream"),
      hear: async (frames) => (await apiAudio(state.conversationId ? `${transcribePath()}&aside=1` : transcribePath(), encodeWav(downsample(frames, rate), TARGET_RATE))).text,
      stop: (frames) => { if (convo.on && convo.phase === "speaking") cutIn(frames, rate); },
    });
  }
  convo.source = convo.ctx.createMediaStreamSource(convo.stream);
  convo.node = convo.ctx.createScriptProcessor(2048, 1, 1);
  convo.node.onaudioprocess = (event) => onConvoAudio(new Float32Array(event.inputBuffer.getChannelData(0)), convo.ctx.sampleRate);
  convo.source.connect(convo.node);
  convo.node.connect(convo.ctx.destination);
  convoPhase("listening");
  showStage(true);
  hint("Conversation mode: just talk. Say \"stop listening\" or press the button to end it.");
  if (state.data?.engine?.state !== "ready") {
    // Conversation needs the chat model: start it now instead of failing on the first answer.
    hint("Starting the model… you can already talk; I'll answer as soon as it's ready.");
    convo.engineStart = ensureEngine().then((problem) => {
      if (problem && convo.on) convoProblem(problem);
      else if (convo.on && convo.phase === "listening") hint("Conversation mode: just talk. Say \"stop listening\" or press the button to end it.");
      return problem;
    });
  }
  // Load the speech model now, so the first thing you say isn't slowed down.
  // Warm up speech recognition and have the model read this chat ahead of time.
  api("POST", "/api/voice/warm", state.conversationId ? { conversation_id: state.conversationId } : {}).then((status) => {
    if (!convo.on) return;
    const notes = [];
    if (status.turn_error) {
      notes.push(`Smart Turn isn't working, so I'll wait the usual pause. ${status.turn_error}`);
      convo.detector.checkMs = 0;
    }
    if (status.talkover_error) {
      notes.push(`The talk-over check isn't working, so any loud sound can stop me. ${status.talkover_error}`);
      convo.over = null;
    }
    if (notes.length) convoBanner(notes.join(" "));
  }).catch((error) => alertInline(error.message));
}

function stopConversation() {
  if (!convo.on) return;
  convo.on = false;
  convo.node?.disconnect();
  convo.source?.disconnect();
  convo.stream?.getTracks().forEach((track) => track.stop());
  convo.ctx?.close().catch(() => {});
  convo.node = convo.source = convo.stream = convo.ctx = convo.detector = convo.watch = convo.over = null;
  convo.engineStart = null;
  convo.muted = false;
  showStage(false);
  convoPhase("off");
  hint("");
}

function resumeListening() {
  if (!convo.on) return;
  convo.detector?.reset();
  convo.loudRun = 0;
  // Skip a moment of audio so the tail of the spoken answer isn't taken as you talking.
  convo.ignoreUntil = Date.now() + 300;
  convoPhase("listening");
}

function onConvoAudio(frame, rate) {
  if (!convo.on || !convo.detector || convo.muted || Date.now() < convo.ignoreUntil) return;
  if (convo.phase === "speaking") {
    // Interrupt: clearly louder than the room for about a quarter second, and only while
    // her voice is really playing (not while the answer is still being prepared, when
    // the end of your own sentence or a noise used to cut her off before she began).
    if (!state.data?.settings?.voice_barge_in) return;
    if (convo.over && voice.audio && !voice.audio.paused && voice.playingSince) {
      if (convo.overSince !== voice.playingSince) { convo.overSince = voice.playingSince; convo.over.begin(); }
      if (convo.over.working) { convo.loudRun = 0; convo.over.push(frame, convo.detector.floor); return; }
    }
    if (!voice.audio || voice.audio.paused || !voice.playingSince || Date.now() - voice.playingSince < 600) { convo.loudRun = 0; return; }
    const loud = SpeechDetector.rms(frame) > SpeechDetector.overHer(convo.detector.floor);
    convo.loudRun = loud ? convo.loudRun + 1 : 0;
    if (convo.loudRun >= 6) cutIn([frame], rate);
    return;
  }
  listenTo(frame, rate);
}

// You talked over her: stop, and go on from what you have said so far.
function cutIn(frames, rate) {
  if (state.runId) { convo.cutRun = state.runId; api("POST", `/api/runs/${state.runId}/stop`).catch(() => {}); }
  stopSpeaking();
  resumeListening();
  convo.ignoreUntil = 0;
  for (const frame of frames) listenTo(frame, rate);
}

function listenTo(frame, rate) {
  if (convo.phase !== "listening" && convo.phase !== "hearing") return;
  const result = convo.detector.push(frame, rate);
  if (!result) return;
  if (result.event === "start") convoPhase("hearing");
  else if (result.event === "pause") convo.watch?.paused(result);
  else if (result.event === "end") heardInConversation(convo.watch?.words(result.pauseId) || hearWords(result.frames, rate), result.speechMs);
}

async function hearWords(frames, rate) {
  return (await apiAudio(transcribePath(), encodeWav(downsample(frames, rate), TARGET_RATE))).text;
}

async function heardInConversation(words, speechMs) {
  convoPhase("thinking");
  hint("Turning your speech into text…");
  let text = "";
  try {
    text = await words;
  } catch (error) {
    convoProblem(error.message);
    resumeListening();
    return;
  }
  hint("");
  if (!convo.on) return;
  if (likelyNoise(text, speechMs)) { resumeListening(); return; }
  if (isStopPhrase(text)) { stopConversation(); hint("Conversation mode ended."); return; }
  if (state.runId) { resumeListening(); return; }
  if (state.data?.engine?.state !== "ready") {
    hint("Waiting for the model to start…");
    const problem = await (convo.engineStart || ensureEngine());
    convo.engineStart = null;
    if (!convo.on) return;
    if (problem) { convoProblem(problem); resumeListening(); return; }
    hint("");
  }
  try {
    await send(text, { spoken: true });
  } catch (error) {
    convoProblem(error.message);
    setBusy(false);
    resumeListening();
  }
}

// In conversation mode you are looking away from the screen: say what went wrong out
// loud as well as showing it, instead of silently going back to listening.
function convoProblem(message) {
  convoBanner(message);
  if (convo.on) speak(`Sorry, I couldn't answer. ${message}`).catch(() => {});
}

function convoBanner(message) {
  alertInline(message);
  const banner = $("convo-alert");
  banner.textContent = message;
  banner.hidden = false;
  clearTimeout(convo.alertTimer);
  convo.alertTimer = setTimeout(() => { banner.hidden = true; }, 12000);
}

$("convo").addEventListener("click", () => (convo.on ? stopConversation() : startConversation()));
document.addEventListener("keydown", (event) => {
  if (event.code === "Space" && event.ctrlKey && event.shiftKey && !event.repeat && !document.querySelector("dialog[open]")) {
    event.preventDefault();
    convo.on ? stopConversation() : startConversation();
  }
});

function localSystemVoices() {
  if (!("speechSynthesis" in window)) return [];
  // Only voices installed on this computer: "online" voices would send the text out.
  return window.speechSynthesis.getVoices().filter((item) => item.localService);
}

function stopSpeaking() {
  voice.speakToken += 1;
  voice.speaking = false;
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  if (voice.audio) { voice.audio.pause(); voice.audio = null; }
  if (voice.url) { URL.revokeObjectURL(voice.url); voice.url = null; }
  // Let anything waiting on the speech queue or on playback finish now.
  speechQueue.closed = true;
  speechQueue.wake?.();
  voice.audioDone?.();
  convo.over?.end();
  AxiomSam.cancel();
  $("stop-speaking").hidden = true;
  if (convo.on && convo.phase === "speaking") resumeListening();
}

function speakSystem(chunk, settings) {
  return new Promise((resolve) => {
    const utterance = new SpeechSynthesisUtterance(chunk);
    const chosen = localSystemVoices().find((item) => item.name === settings.voice_system_voice) || localSystemVoices()[0];
    if (!chosen) { resolve(); return; }
    utterance.voice = chosen;
    utterance.rate = Number(settings.voice_speed) || 1;
    utterance.onend = resolve;
    utterance.onerror = resolve;
    window.speechSynthesis.speak(utterance);
  });
}

function playBlob(blob, faceStart = null) {
  return new Promise((resolve) => {
    if (voice.url) URL.revokeObjectURL(voice.url);
    voice.url = URL.createObjectURL(blob);
    voice.audio = new Audio(voice.url);
    convo.over?.hers.follow(blob, voice.audio, convo.ctx);
    AxiomAvatar.follow(voice.audio);
    AxiomSam.follow(voice.audio, faceStart);
    voice.audio.addEventListener("playing", () => { if (!voice.playingSince) voice.playingSince = Date.now(); revealAnswers(); });
    voice.audioDone = resolve;
    voice.audio.onended = resolve;
    voice.audio.onerror = resolve;
    voice.audio.play().catch(resolve);
  });
}

// Speech goes through one queue, so text can be added while earlier sentences play:
// beginSpeech(), addSpeech(text) as often as needed, then endSpeech() resolves when all
// of it has been said (or speaking was stopped).
const speechQueue = { pending: [], closed: true, wake: null, done: Promise.resolve() };

function revealAnswers() {
  for (const node of document.querySelectorAll(".turn.await-voice")) node.classList.remove("await-voice");
}

function beginSpeech() {
  stopSpeaking();
  voice.playingSince = 0;
  speechQueue.pending = [];
  speechQueue.closed = false;
  speechQueue.wake = null;
  speechQueue.onClose = null;
  speechQueue.done = runSpeech(voice.speakToken);
}

// Pieces shorter than this are joined to a neighbour before they are spoken: about 5 s of
// her voice. Her face holds back the last ~3 s of a piece until the next one's sound comes,
// so after a piece under ~4 s she often fell silent for 1-3 s (15 of 21 such joins in the
// 23 Dec overnight run, 2 of 32 after longer ones).
const MIN_PIECE = 80;
function joinShort(pieces) {
  const out = [];
  for (const piece of pieces) {
    if (out.length && out[out.length - 1].length < MIN_PIECE) out[out.length - 1] += ` ${piece}`;
    else out.push(piece);
  }
  if (out.length > 1 && out[out.length - 1].length < MIN_PIECE) out.splice(-2, 2, `${out[out.length - 2]} ${out[out.length - 1]}`);
  return out;
}

function addSpeech(text) {
  if (speechQueue.closed || !String(text || "").trim()) return;
  // The server cleans the text for speaking (no markdown, links or code) and splits it.
  speechQueue.pending.push(api("POST", "/api/voice/script", { text }).then((result) => joinShort(result.chunks || [])).catch(() => []));
  speechQueue.wake?.();
}

// The first piece of an answer, cut short so her voice starts quickly (but about 3 s or
// more: her face needs that much sound before it shows a first frame): after the first
// sentence, colon or semicolon (answers often open "Here are three tips:"), else at a
// comma, else at a word near 160 characters. Pieces up to 110 characters (~7 s) are left
// whole: short enough to make quickly.
function firstSentence(text) {
  text = text || "";
  if (text.length <= 110) return [text];
  const cut = /^(.{40,200}?[.!?:;])\s+(\S.*)$/s.exec(text) || /^(.{50,160}?,)\s+(\S.*)$/s.exec(text);
  if (cut) return [cut[1], cut[2]];
  const space = text.lastIndexOf(" ", 160);
  return space > 60 ? [text.slice(0, space), text.slice(space + 1)] : [text];
}

function endSpeech() {
  speechQueue.closed = true;
  speechQueue.onClose?.();
  speechQueue.wake?.();
  return speechQueue.done;
}

async function runSpeech(token) {
  const settings = state.data?.settings || {};
  const live = () => token === voice.speakToken;
  const chunks = [];
  // Pieces asked for ahead of the one playing (their texts are chunks[0], chunks[1], ...).
  // Two ahead: her face holds back the last ~3 s of a piece until the next one's sound
  // comes, so with only one ahead she fell silent after short pieces (~4 s).
  const AHEAD = 2;
  const ahead = [];
  let face = null;  // Sam's face session for this answer, made with the first sound
  let first = true;
  const say = (text) => (face ? apiSpeechFace(text, AxiomSam.nextPiece(face)) : apiSpeech(text).then((blob) => ({ blob, faceStart: null })));
  // Once the answer is complete and every piece has been asked for, tell her face at once.
  // (the next piece, made ahead, is still in chunks until it plays)
  const allAsked = () => speechQueue.closed && !speechQueue.pending.length && chunks.length <= ahead.length;
  // Without her face, one ahead is enough (nothing waits for the next piece's sound).
  const topUp = () => {
    const most = face ? AHEAD : 1;
    while (live() && ahead.length < most && chunks.length > ahead.length) {
      const piece = { text: chunks[ahead.length], audio: say(chunks[ahead.length]) };
      piece.audio.catch(() => {});
      ahead.push(piece);
    }
  };
  speechQueue.onClose = () => { if (face && allAsked()) AxiomSam.endReply(face); };
  // In conversation the next sentence often arrives while this one plays. Ask for its sound
  // then, not after this one ends: her face holds back the last ~3 s of a piece until it
  // hears what follows, so waiting would leave her mouth frozen at the end of every sentence.
  const makeNextWhilePlaying = async (played) => {
    let over = false;
    played.finally(() => { over = true; speechQueue.wake?.(); }).catch(() => {});
    while (live() && !over && chunks.length < AHEAD) {
      if (speechQueue.pending.length) {
        chunks.push(...await speechQueue.pending.shift());
        if (face) topUp();  // ask for each piece as soon as it is there
        continue;
      }
      if (speechQueue.closed) break;
      await new Promise((resolve) => { speechQueue.wake = resolve; });
      speechQueue.wake = null;
    }
    if (live() && face) {
      topUp();
      if (allAsked()) AxiomSam.endReply(face);
    }
  };
  try {
    for (;;) {
      if (!live()) return;
      if (!chunks.length) {
        if (speechQueue.pending.length) { chunks.push(...await speechQueue.pending.shift()); continue; }
        if (speechQueue.closed) return;
        await new Promise((resolve) => { speechQueue.wake = resolve; });
        speechQueue.wake = null;
        continue;
      }
      if (settings.voice_tts === "off") { chunks.length = 0; continue; }
      if (!voice.speaking) { voice.speaking = true; $("stop-speaking").hidden = false; }
      // Start with one short sentence, so the first sound comes quickly.
      if (first) {
        first = false;
        const [opening, rest] = firstSentence(chunks[0]);
        // A short leftover spoken on its own brings back the pause (her face holds back its
        // last ~3 s): join it to the next piece, or don't cut when there is none yet.
        if (rest && rest.length < MIN_PIECE) {
          if (chunks.length > 1) chunks.splice(0, 2, opening, `${rest} ${chunks[1]}`);
        } else if (rest) chunks.splice(0, 1, opening, rest);
      }
      const chunk = chunks.shift();
      if (settings.voice_tts === "system") {
        if (!localSystemVoices().length) throw new Error("No Windows voices are installed on this computer.");
        await speakSystem(chunk, settings);
        continue;
      }
      if (face === null && AxiomSam.live()) face = (await AxiomSam.beginReply()) || false;
      if (!live()) return;
      // Make the next piece while this one plays, so there are no long gaps.
      const audio = ahead.length && ahead[0].text === chunk ? ahead.shift().audio : say(chunk);
      topUp();
      if (face && allAsked()) AxiomSam.endReply(face);
      const { blob, faceStart, gesture } = await audio;
      if (!live()) return;
      AxiomSam.caption(chunk, chunks[0] || "");
      // Ask for the next piece now, while her face is still getting ready for this one, not
      // once it starts playing: her face needs about 3 s of sound before its first frames,
      // so the next piece arriving early brings her first frame ~1 s sooner.
      let playbackOver;
      const playing = new Promise((resolve) => { playbackOver = resolve; });
      const fetched = makeNextWhilePlaying(playing);
      let played = null;
      try {
        await AxiomSam.ready(faceStart);
        if (!live()) return;
        played = playBlob(blob, faceStart);
        // Each gesture starts just before the word it goes with (nothing at first: she stops working).
        AxiomSam.gesture("");
        const sound = voice.audio;
        SamMoves.follow(gesture, () => (voice.audio === sound && !sound.ended ? sound.currentTime : null), AxiomSam.gesture);
        await played;
      } finally {
        playbackOver();
      }
      await fetched;
    }
  } catch (error) {
    if (live()) alertInline(`Could not speak the answer: ${error.message}`);
  } finally {
    if (face) AxiomSam.endReply(face);
    revealAnswers();
    if (live()) { voice.speaking = false; $("stop-speaking").hidden = true; AxiomSam.caption("", ""); AxiomSam.setMode("idle"); AxiomSam.report(); }
  }
}

function speak(text) {
  beginSpeech();
  addSpeech(text);
  return endSpeech();
}
// Stop speaking: in conversation mode the rest of this answer is also not spoken.
function hushAnswer() {
  if (state.runId) convo.cutRun = state.runId;
  stopSpeaking();
}
$("stop-speaking").addEventListener("click", hushAnswer);

function renderSpeakToggle() {
  const on = Boolean(state.data?.settings?.voice_speak_replies);
  const button = $("speak-toggle");
  button.setAttribute("aria-pressed", on ? "true" : "false");
  button.textContent = on ? "Voice replies on" : "Voice replies off";
}
$("speak-toggle").addEventListener("click", async () => {
  const on = !state.data?.settings?.voice_speak_replies;
  try {
    await api("POST", "/api/settings", { ...state.data.settings, voice_speak_replies: on });
    await refresh();
    renderSpeakToggle();
    if (!on) stopSpeaking();
  } catch (error) { alertInline(error.message); }
});

const VOICE_TEXT_FIELDS = ["voice_stt_path", "voice_stt_model", "voice_language", "voice_piper_path", "voice_piper_model", "voice_indonesian_model", "voice_kokoro_model", "voice_kokoro_voices", "voice_kokoro_voice", "voice_voicea_python", "voice_voicea_folder", "voice_voicea_speaker", "voice_turn_model", "voice_talkover_model"];
const VOICE_CHECK_FIELDS = ["voice_stt_gpu", "voice_auto_send", "voice_speak_replies", "voice_barge_in", "voice_voicea_gpu", "voice_fast_stt", "voice_smart_turn", "voice_smart_talkover"];

function fillSystemVoices(selected) {
  const select = $("voice_system_voice");
  select.replaceChildren();
  const voices = localSystemVoices();
  if (!voices.length) select.append(el("option", { value: "", text: "No Windows voices found" }));
  for (const item of voices) select.append(el("option", { value: item.name, text: `${item.name} (${item.lang})` }));
  if (selected && voices.some((item) => item.name === selected)) select.value = selected;
}
if ("speechSynthesis" in window) window.speechSynthesis.addEventListener("voiceschanged", () => fillSystemVoices(state.data?.settings?.voice_system_voice));

function toggleVoiceRows() {
  const mode = $("voice_tts").value;
  for (const row of document.querySelectorAll("[data-tts]")) {
    // A row can belong to several voice types, and piper.exe is also needed by the Indonesian voice.
    const modes = row.dataset.tts.split(" ");
    row.hidden = !(modes.includes(mode) || (modes.includes("indonesian") && $("voice_indonesian_model").value.trim()));
  }
}

async function fillVoiceSettings() {
  const settings = state.data.settings;
  for (const name of VOICE_TEXT_FIELDS) $(name).value = settings[name] ?? "";
  for (const name of VOICE_CHECK_FIELDS) $(name).checked = Boolean(settings[name]);
  $("voice_tts").value = settings.voice_tts;
  $("voice_speed").value = settings.voice_speed;
  $("voice_conversation_pause").value = settings.voice_conversation_pause;
  fillSystemVoices(settings.voice_system_voice);
  toggleVoiceRows();
  try {
    const status = await api("GET", "/api/voice/status");
    const list = $("kokoro-voice-list");
    list.replaceChildren(...status.kokoro_voices.map((name) => el("option", { value: name })));
  } catch (error) { /* the rest of settings still works */ }
}

function voiceSettingsBody() {
  const body = {};
  for (const name of VOICE_TEXT_FIELDS) body[name] = $(name).value;
  for (const name of VOICE_CHECK_FIELDS) body[name] = $(name).checked;
  body.voice_tts = $("voice_tts").value;
  body.voice_system_voice = $("voice_system_voice").value;
  body.voice_speed = Number($("voice_speed").value) || 1;
  body.voice_conversation_pause = Number($("voice_conversation_pause").value) || 0.8;
  return body;
}

$("voice_tts").addEventListener("change", toggleVoiceRows);
$("voice_indonesian_model").addEventListener("input", toggleVoiceRows);
for (const button of document.querySelectorAll("[data-pick]")) {
  button.addEventListener("click", async () => { const path = await pickWith(button.dataset.pickFolder ? "pick_folder" : "pick_file"); if (path) $(button.dataset.pick).value = path; });
}
$("voice-test").addEventListener("click", async () => {
  if (await saveSettings()) speak("Hello. This is how I will sound when I read my answers to you.");
});


// The avatar in the top bar shows what the engine is doing. Click it to show it bigger.
function avatarMode() {
  const engine = state.data?.engine?.state;
  if (voice.speaking) return "speaking";
  if (voice.recording || convo.phase === "listening" || convo.phase === "hearing") return "listening";
  if (state.runId || voice.busy || convo.phase === "thinking" || engine === "starting") return "thinking";
  return engine === "ready" ? "idle" : "off";
}

function setAvatarBig(big) {
  const button = $("avatar");
  button.classList.toggle("big", big);
  button.setAttribute("aria-pressed", big ? "true" : "false");
  button.title = big ? "Show the avatar smaller" : "Show the avatar bigger";
  try { localStorage.setItem("axiom-avatar-big", big ? "1" : "0"); } catch (error) { /* not saved */ }
}

$("avatar").addEventListener("click", () => setAvatarBig(!$("avatar").classList.contains("big")));
try { setAvatarBig(localStorage.getItem("axiom-avatar-big") === "1"); } catch (error) { setAvatarBig(false); }
AxiomAvatar.mount($("avatar-canvas"), avatarMode);

// Sam's picture also stands at the top of the tool rail (the logo until one is chosen).
async function setAvatarPicture(url) {
  $("rail-sam").querySelector("img").src = url || "/logo-small.png";
  await AxiomAvatar.setPicture(url);
}
async function loadAvatarPicture() {
  try { const result = await api("GET", "/api/avatar"); await setAvatarPicture(result.picture); } catch (error) { /* the ring stays */ }
}

$("avatar-use").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { const result = await api("POST", "/api/avatar", { path: $("avatar-path").value }); await setAvatarPicture(result.picture); $("avatar-path").value = ""; }
  catch (error) { $("avatar-error").textContent = error.message; }
});
$("avatar-remove").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { await api("DELETE", "/api/avatar"); await setAvatarPicture(null); } catch (error) { $("avatar-error").textContent = error.message; }
});
loadAvatarPicture();

// Her full-body picture, for the full body switch in her panel.
async function loadBodyPicture() {
  try { const result = await api("GET", "/api/avatar/fullbody"); AxiomSam.setFigure(result.picture); } catch (error) { /* shoulders up only */ }
  await loadBodyClips();
  await loadSitting();
}
// Her sitting pictures: when she sits, she is drawn live from them instead of a clip.
async function loadSitting() {
  try {
    const [direct, working] = await Promise.all(["sitting", "sitting-work"].map((slot) => api("GET", `/api/avatar/${slot}`)));
    await AxiomSam.setSeat(direct.picture, working.picture);
  } catch (error) { /* the sitting clip or still stays */ }
}
const CLIP_NAMES = { idle: "standing", shift: "standing shift", work: "working", work2: "working 2", work3: "working 3", work4: "working 4", sit: "sitting", "sit-shift": "sitting shift", talk: "talking", explain: "explaining", emphasis: "stressing", question: "asking", concern: "worried", warm: "greeting", count: "listing" };
async function loadBodyClips(names) {
  try {
    const clips = names || (await api("GET", "/api/avatar/clips")).clips;
    $("avatar-clips").textContent = clips.length ? `Clips: ${clips.map((name) => CLIP_NAMES[name]).join(", ")}` : "No clips yet: the still picture is shown.";
    let pose = state.data?.settings?.avatar_body_pose;
    if (!pose) { try { pose = (await api("GET", "/api/state")).settings?.avatar_body_pose; } catch (error) { pose = "stand"; } }
    await AxiomSam.setClips(clips, pose);
  } catch (error) { /* the still picture stays */ }
}
$("avatar-clip-use").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { const result = await api("POST", `/api/avatar/clips/${$("avatar-clip-name").value}`, { path: $("avatar-clip-path").value }); $("avatar-clip-path").value = ""; await loadBodyClips(result.clips); }
  catch (error) { $("avatar-error").textContent = error.message; }
});
$("avatar-clip-remove").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { const result = await api("DELETE", `/api/avatar/clips/${$("avatar-clip-name").value}`); await loadBodyClips(result.clips); }
  catch (error) { $("avatar-error").textContent = error.message; }
});
$("avatar_body_pose").addEventListener("change", async () => {
  $("avatar-error").textContent = "";
  try { await api("POST", "/api/settings", { avatar_body_pose: $("avatar_body_pose").value }); await refresh(); await loadBodyClips(); }
  catch (error) { $("avatar-error").textContent = error.message; }
});
$("avatar-body-use").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { const result = await api("POST", "/api/avatar/fullbody", { path: $("avatar-body-path").value }); AxiomSam.setFigure(result.picture); $("avatar-body-path").value = ""; }
  catch (error) { $("avatar-error").textContent = error.message; }
});
$("avatar-body-remove").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { await api("DELETE", "/api/avatar/fullbody"); AxiomSam.setFigure(null); } catch (error) { $("avatar-error").textContent = error.message; }
});

$("avatar-sit-use").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { await api("POST", `/api/avatar/${$("avatar-sit-slot").value}`, { path: $("avatar-sit-path").value }); $("avatar-sit-path").value = ""; await loadSitting(); }
  catch (error) { $("avatar-error").textContent = error.message; }
});
$("avatar-sit-remove").addEventListener("click", async () => {
  $("avatar-error").textContent = "";
  try { await api("DELETE", `/api/avatar/${$("avatar-sit-slot").value}`); await loadSitting(); } catch (error) { $("avatar-error").textContent = error.message; }
});

// ---- Sam: the live face panel and the conversation stage ---------------------------
// Conversation mode shows Sam big, over the chat, when her live face is on.
function showStage(on) {
  const stage = on && AxiomSam.live();
  $("convo-stage").hidden = !stage;
  document.body.classList.toggle("stage-on", stage);
}
$("stage-hold").addEventListener("click", () => { hushAnswer(); resumeListening(); });
$("stage-mute").addEventListener("click", () => {
  convo.muted = !convo.muted;
  convo.detector?.reset();
  $("stage-mute").setAttribute("aria-pressed", convo.muted ? "true" : "false");
  $("stage-mute").textContent = convo.muted ? "Unmute mic" : "Mute mic";
});
$("stage-chat").addEventListener("click", () => showStage(false));
$("stage-end").addEventListener("click", () => stopConversation());
$("sam-stop").addEventListener("click", hushAnswer);
$("sam-talk").addEventListener("click", () => $("mic").click());

function fillFaceSettings() {
  const settings = state.data?.settings || {};
  $("avatar_face").checked = Boolean(settings.avatar_face);
  $("avatar_face_runtime").value = settings.avatar_face_runtime || "";
  $("avatar_face_moods").value = String(settings.avatar_face_moods ?? 0.5);
  $("avatar_body_pose").value = settings.avatar_body_pose === "sit" ? "sit" : "stand";
}
$("face-save").addEventListener("click", async () => {
  $("face-error").textContent = "";
  try {
    await api("POST", "/api/settings", { avatar_face: $("avatar_face").checked, avatar_face_runtime: $("avatar_face_runtime").value.trim(), avatar_face_moods: Number($("avatar_face_moods").value) });
    if (!$("avatar_face").checked) await api("POST", "/api/face/stop");
    await refresh();
    $("face-status").textContent = $("avatar_face").checked ? "Saved. Sam is waking up (about half a minute)." : "Saved. Live face off.";
    AxiomSam.refresh();
  } catch (error) { $("face-error").textContent = error.message; }
});
$("open-settings").addEventListener("click", fillFaceSettings);
AxiomSam.mount();
// She keeps working until her voice actually starts, not just until the answer is written.
AxiomSam.workingWhen(() => avatarMode() === "thinking" || (voice.speaking && !voice.playingSince));
loadBodyPicture();
// ---- kids' safe mode (see guard.py) -------------------------------------------------
// Locked: only safe chats show, and the owner's tools are hidden. The server enforces
// all of it; this only keeps the page tidy and offers the PIN box.
function renderGuard() {
  const guard = state.data?.guard || { enabled: false, locked: false };
  document.body.classList.toggle("locked", Boolean(guard.locked));
  $("safe-pill").hidden = !guard.locked;
  $("guard-toggle").hidden = !guard.enabled;
  $("guard-toggle").textContent = guard.locked ? "Unlock" : "Lock";
  $("guard-toggle").title = guard.locked ? "Enter the PIN to use everything" : "Lock Sam into kids' safe mode now";
  $("guard-off-box").hidden = Boolean(guard.enabled);
  $("guard-on-box").hidden = !guard.enabled;
  $("guard-idle-text").textContent = guard.enabled ? `It locks again after ${guard.idle_minutes} minutes with nothing done.` : "";
}
function lockedNow() {
  if (state.data?.guard) state.data.guard.locked = true;
  for (const dialog of document.querySelectorAll("dialog[open]")) if (dialog.id !== "unlock-dialog") dialog.close();
  refresh().catch(() => {});
}
function askUnlock() {
  $("unlock-error").textContent = "";
  $("unlock-pin").value = "";
  $("unlock-dialog").showModal();
  $("unlock-pin").focus();
}
$("unlock-form").addEventListener("submit", async (event) => {
  if (event.submitter && event.submitter.value === "cancel") return;
  event.preventDefault();
  try {
    await api("POST", "/api/guard/unlock", { pin: $("unlock-pin").value });
    $("unlock-pin").value = "";
    $("unlock-dialog").close();
    await refresh();
  } catch (error) { $("unlock-error").textContent = error.message; $("unlock-pin").select(); }
});
$("guard-toggle").addEventListener("click", async () => {
  if (state.data?.guard?.locked) { askUnlock(); return; }
  try { await api("POST", "/api/guard/lock"); } catch (error) { /* locked anyway */ }
  state.conversationId = null;
  await refresh();
  renderConversation(null);
});
$("guard-turn-on").addEventListener("click", async () => {
  $("guard-error").textContent = "";
  if ($("guard-pin").value !== $("guard-pin2").value) { $("guard-error").textContent = "The two PINs are different."; return; }
  try {
    await api("POST", "/api/guard/on", { pin: $("guard-pin").value, idle_minutes: Number($("guard-idle").value) || 30 });
    $("guard-pin").value = ""; $("guard-pin2").value = "";
    await refresh();
  } catch (error) { $("guard-error").textContent = error.message; }
});
$("guard-turn-off").addEventListener("click", async () => {
  $("guard-error").textContent = "";
  try { await api("POST", "/api/guard/off", { pin: $("guard-off-pin").value }); $("guard-off-pin").value = ""; await refresh(); }
  catch (error) { $("guard-error").textContent = error.message; }
});
// While locked, the owner's tools ask for the PIN instead of opening.
for (const id of ["open-settings", "open-memory", "open-extensions", "open-voices", "open-activity"]) {
  $(id).addEventListener("click", (event) => {
    if (!document.body.classList.contains("locked")) return;
    event.stopImmediatePropagation();
    askUnlock();
  }, { capture: true });
}

// ---- her terminal: a window with the commands you allowed, live (terminal.html) -------
$("open-terminal").addEventListener("click", () => {
  if (window.pywebview?.api?.open_terminal) window.pywebview.api.open_terminal();
  else window.open("/terminal.html", "axiom-terminal", "width=820,height=460");
});

// ---- assist mode: a small window beside your work (assist.html) ----------------------
$("open-assist").addEventListener("click", async () => {
  stopConversation();  // only one window listens at a time
  stopSpeaking();
  if (window.pywebview?.api?.open_assist) await window.pywebview.api.open_assist(state.data?.settings?.assist_side || "right");
  else window.open("/assist.html", "axiom-assist", "width=360,height=600");
});

// ---- tool rail, chat search and shortcuts ------------------------------------------
// The rail on the far left switches the list column between Chats, Folders and Jobs, and
// opens the other tools. Clicking the view that is already showing hides or shows the
// list (Ctrl+B too), so the chat can have the whole width.
function showView(view) {
  const sidebar = $("sidebar");
  if (sidebar.dataset.view === view && !document.body.classList.contains("list-closed")) { setListClosed(true); return; }
  setListClosed(false);
  sidebar.dataset.view = view;
  for (const pane of sidebar.querySelectorAll(".side-pane")) pane.hidden = pane.dataset.pane !== view;
  for (const button of document.querySelectorAll(".rail [data-view]")) button.setAttribute("aria-pressed", String(button.dataset.view === view));
  if (view === "jobs") pollJobs();
}
function setListClosed(closed) {
  document.body.classList.toggle("list-closed", closed);
  try { localStorage.setItem("axiom-list-closed", closed ? "1" : "0"); } catch (error) { /* not saved */ }
}
for (const button of document.querySelectorAll(".rail [data-view]")) button.addEventListener("click", () => showView(button.dataset.view));
try { setListClosed(localStorage.getItem("axiom-list-closed") === "1"); } catch (error) { setListClosed(false); }

// The Sam button shows or hides her live face. With the face off it says where to turn it on.
$("rail-sam").addEventListener("click", () => {
  if (document.body.classList.contains("sam-on")) $("sam-hide").click();
  else if (!$("sam-show").hidden) $("sam-show").click();
  else showToast("Sam's live face is off. Turn it on in Settings, under Avatar.", "Open Settings", () => { showSettingsTab("Avatar"); $("open-settings").click(); });
});

// Search finds chats by title, including archived ones, and shows them in one list.
function renderSearch() {
  const words = $("chat-search").value.trim().toLowerCase();
  $("search-list").hidden = !words;
  $("browse-lists").hidden = Boolean(words);
  if (!words) return;
  const found = state.data.conversations.filter((chat) => chat.title.toLowerCase().includes(words));
  $("search-list").replaceChildren(...(found.length ? found.map(chatRow) : [el("li", { class: "hint", text: "No chats match." })]));
}
$("chat-search").addEventListener("input", () => { if (state.data) renderSearch(); });
$("chat-search").addEventListener("keydown", (event) => {
  if (event.key === "Escape") { $("chat-search").value = ""; renderSearch(); $("input").focus(); }
  if (event.key === "Enter") { const first = $("search-list").querySelector("button.item"); if (first) first.click(); }
});

// Ctrl+N new chat, Ctrl+K search chats, Ctrl+B hide or show the list.
document.addEventListener("keydown", (event) => {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || document.querySelector("dialog[open]")) return;
  const key = event.key.toLowerCase();
  if (key === "n") { event.preventDefault(); $("new-chat").click(); }
  else if (key === "k") { event.preventDefault(); if ($("sidebar").dataset.view !== "chats" || document.body.classList.contains("list-closed")) showView("chats"); $("chat-search").focus(); $("chat-search").select(); }
  else if (key === "b") { event.preventDefault(); setListClosed(!document.body.classList.contains("list-closed")); }
});

// While any chat is writing an answer, keep the list's spinners and unread dots current.
function watchWorking() {
  clearTimeout(state.workingTimer);
  if (state.data?.conversations?.some((chat) => chat.working)) state.workingTimer = setTimeout(() => refresh().catch(() => {}), 3000);
}

// A chat opened in its own window arrives as #chat=<id>.
function chatFromHash() {
  const match = /^#chat=(c[0-9a-f]{12})$/.exec(location.hash);
  return match ? match[1] : null;
}
window.addEventListener("hashchange", () => { const id = chatFromHash(); if (id) openConversation(id).catch((error) => alertInline(error.message)); });
refresh().then(() => {
  const id = chatFromHash();
  if (id && state.data.conversations.some((chat) => chat.id === id)) openConversation(id).catch((error) => alertInline(error.message));
  else renderConversation(null);
  renderSpeakToggle(); pollJobs(); loadModelChoices();
}).catch((error) => alertInline(error.message));
