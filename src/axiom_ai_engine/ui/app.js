"use strict";
// Axiom AI Engine page. All text from the model or from files is set with textContent,
// never as HTML.

const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
const $ = (id) => document.getElementById(id);
const state = { data: null, conversationId: null, runId: null, after: 0, polling: false };

async function api(method, path, body) {
  const options = { method, headers: { "X-Axiom-Token": TOKEN } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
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

// Plain text with ``` code blocks shown as code. Nothing is parsed as HTML.
function renderText(text) {
  const box = el("div", { class: "final" });
  const parts = String(text || "").split(/```[a-zA-Z0-9_+-]*\n?/);
  parts.forEach((part, index) => {
    if (!part.trim()) return;
    if (index % 2 === 1) box.append(el("pre", { text: part.replace(/\n$/, "") }));
    else part.split(/\n{2,}/).forEach((para) => para.trim() && box.append(inline(para.trim())));
  });
  return box;
}

// **bold** and `code` inside a paragraph, built as elements (never HTML).
function inline(text) {
  const p = el("p");
  for (const piece of text.split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
    if (!piece) continue;
    if (piece.startsWith("**") && piece.endsWith("**") && piece.length > 4) p.append(el("strong", { text: piece.slice(2, -2) }));
    else if (piece.startsWith("`") && piece.endsWith("`") && piece.length > 2) p.append(el("code", { text: piece.slice(1, -1) }));
    else p.append(document.createTextNode(piece));
  }
  return p;
}

// ---- sidebar ---------------------------------------------------------------------
async function refresh() {
  state.data = await api("GET", "/api/state");
  renderSidebar();
  renderEngine();
}

function renderSidebar() {
  const chats = $("chat-list");
  chats.replaceChildren();
  for (const chat of state.data.conversations) {
    const li = el("li", { class: chat.id === state.conversationId ? "active" : "" },
      el("button", { class: "item", type: "button", text: chat.title, title: chat.title, onclick: () => openConversation(chat.id) }),
      el("button", { class: "icon", type: "button", text: "✕", "aria-label": `Delete chat ${chat.title}`, onclick: () => deleteConversation(chat.id) }));
    chats.append(li);
  }
  const folders = $("folder-list");
  folders.replaceChildren();
  if (!state.data.folders.length) folders.append(el("li", { class: "hint", text: "No folders yet. The AI can only work in folders you add." }));
  for (const folder of state.data.folders) {
    folders.append(el("li", { class: "folder-row", title: folder.path },
      el("span", { class: "name", text: folder.label }),
      el("span", { class: `badge ${folder.mode}`, text: folder.mode }),
      el("button", { class: "icon", type: "button", text: "✕", "aria-label": `Remove folder ${folder.label}`, onclick: () => removeFolder(folder) })));
  }
}

function renderEngine() {
  const engine = state.data.engine;
  const pill = $("engine-status");
  pill.className = `pill ${engine.state}`;
  const labels = { ready: `Ready · ${engine.model}`, starting: "Loading model…", failed: "Engine problem", stopped: "Engine stopped" };
  pill.textContent = labels[engine.state] || engine.state;
  pill.title = engine.error || "";
  const toggle = $("engine-toggle");
  toggle.textContent = engine.state === "ready" || engine.state === "starting" ? "Stop engine" : "Start engine";
  $("composer-hint").textContent = engine.error || (engine.state === "ready" ? "" : "Start the engine to chat.");
  if (engine.state === "starting") setTimeout(refresh, 1500);
}

$("engine-toggle").addEventListener("click", async () => {
  const running = ["ready", "starting"].includes(state.data.engine.state);
  try { await api("POST", running ? "/api/engine/stop" : "/api/engine/start"); } catch (error) { alertInline(error.message); }
  await refresh();
});

function alertInline(message) {
  $("composer-hint").textContent = message;
}

// ---- conversations ---------------------------------------------------------------
async function newConversation() {
  const conversation = await api("POST", "/api/conversations");
  state.conversationId = conversation.id;
  await refresh();
  renderConversation(conversation);
  $("input").focus();
}

async function openConversation(id) {
  state.conversationId = id;
  const conversation = await api("GET", `/api/conversations/${id}`);
  renderConversation(conversation);
  renderSidebar();
  if (conversation.active_run) follow(conversation.active_run, conversation.turns.length);
}

async function deleteConversation(id) {
  await api("DELETE", `/api/conversations/${id}`);
  if (state.conversationId === id) { state.conversationId = null; renderConversation(null); }
  await refresh();
}

function renderConversation(conversation) {
  const box = $("messages");
  box.replaceChildren();
  $("chat-title").textContent = conversation ? conversation.title : "New chat";
  if (!conversation || !conversation.turns.length) {
    box.append(el("div", { class: "empty" },
      el("h2", { text: "What should we work on?" }),
      el("p", { text: "Add a folder on the left, then ask a question, ask for a document, or ask the team to write code. A lead agent plans the work and hands jobs to explorer, coder and reviewer helpers. Commands only run after you allow them." })));
    return;
  }
  for (const turn of conversation.turns) {
    box.append(el("div", { class: "user-msg", text: turn.user }));
    const view = new TurnView(turn.run_id);
    box.append(view.root);
    for (const event of turn.events) view.add(event, true);
    view.finish(turn.final, true);
  }
  box.scrollTop = box.scrollHeight;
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
    this.thinking = el("div", { class: "thinking", text: "Thinking" });
    this.root.append(this.tasks, this.details, this.approvals, this.thinking);
  }

  agentTag(agent) {
    return el("span", { class: `agent-tag ${agent === "lead" ? "lead" : ""}`, text: agent || "lead" });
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
      case "approval_needed":
        this.approvals.append(this.approvalCard(event, replay));
        break;
      case "approval_auto":
        this.step(el("li", {}, this.agentTag(event.agent), el("span", { text: `Allowed for this chat: ${event.command}` })));
        break;
      case "approval_answered": {
        const card = this.approvals.querySelector(`[data-approval="${event.approval_id}"]`);
        if (card) {
          card.classList.add("answered");
          const words = { allow: "Allowed once", allow_session: "Allowed for this chat", deny: "Denied" };
          card.querySelector(".actions").replaceChildren(el("span", { text: words[event.decision] || event.decision }));
        }
        break;
      }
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
    const actions = replay
      ? el("div", { class: "actions" }, el("span", { text: "Expired" }))
      : el("div", { class: "actions" },
          el("button", { class: "primary", type: "button", text: "Allow once", onclick: () => decide("allow") }),
          el("button", { type: "button", text: "Allow for this chat", onclick: () => decide("allow_session") }),
          el("button", { class: "danger", type: "button", text: "Deny", onclick: () => decide("deny") }));
    return el("div", { class: "approval", "data-approval": event.approval_id, role: "group", "aria-label": "Command approval" },
      el("h3", { text: `${event.agent.charAt(0).toUpperCase()}${event.agent.slice(1)} wants to run a command in ${event.folder}${event.cwd && event.cwd !== "." ? "/" + event.cwd : ""}` }),
      el("pre", { text: event.command }), actions);
  }

  async finish(text, replay = false) {
    this.thinking.remove();
    if (text) this.root.append(renderText(text));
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

// ---- sending and following a turn -----------------------------------------------------
async function send(text) {
  if (!state.conversationId) {
    const conversation = await api("POST", "/api/conversations");
    state.conversationId = conversation.id;
    renderConversation(conversation);
    refresh().catch(() => {});
  }
  const box = $("messages");
  box.querySelector(".empty")?.remove();
  box.append(el("div", { class: "user-msg", text }));
  const { run_id } = await api("POST", `/api/conversations/${state.conversationId}/messages`, { text });
  follow(run_id);
}

async function follow(runId) {
  state.runId = runId;
  state.after = 0;
  const view = new TurnView(runId);
  $("messages").append(view.root);
  setBusy(true);
  let final = "";
  try {
    for (;;) {
      const result = await api("GET", `/api/runs/${runId}/events?after=${state.after}&wait=20`);
      for (const event of result.events) {
        state.after = event.seq;
        if (event.type === "final") final = event.text;
        view.add(event);
      }
      $("messages").scrollTop = $("messages").scrollHeight;
      if (result.done && !result.events.some((event) => event.type !== "done")) break;
      if (result.done) continue;
    }
  } catch (error) {
    view.add({ type: "error", text: error.message });
  }
  await view.finish(final);
  setBusy(false);
  state.runId = null;
  await refresh();
  const current = state.data.conversations.find((chat) => chat.id === state.conversationId);
  if (current) $("chat-title").textContent = current.title;
}

function setBusy(busy) {
  $("send").disabled = busy;
  $("stop").hidden = !busy;
}

$("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("input").value.trim();
  if (!text || state.runId) return;
  $("input").value = "";
  try { await send(text); } catch (error) { alertInline(error.message); setBusy(false); }
});
$("input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("composer").requestSubmit(); }
});
$("stop").addEventListener("click", () => state.runId && api("POST", `/api/runs/${state.runId}/stop`).catch(() => {}));
$("new-chat").addEventListener("click", newConversation);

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

// ---- settings ------------------------------------------------------------------
const NUMBER_FIELDS = ["context_size", "gpu_layers", "cpu_moe_layers", "parallel_agents", "max_steps_per_turn", "temperature", "max_output_tokens"];

function fillSettings() {
  const settings = state.data.settings;
  $("engine-mode").value = settings.engine_mode;
  $("engine-path").value = settings.engine_path;
  $("external-url").value = settings.external_url;
  $("external-model").value = settings.external_model || "";
  for (const name of NUMBER_FIELDS) $(name).value = settings[name];
  toggleEngineRows();
  renderModels();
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
    apply.addEventListener("click", () => { $("gpu_layers").value = 99; $("cpu_moe_layers").value = hw.suggestion.cpu_moe_layers || 0; apply.textContent = "Applied. Press Save."; });
    $("hardware-text").after(apply);
  } catch (error) { $("hardware-text").textContent = "Could not read the hardware."; }
});
$("engine-mode").addEventListener("change", toggleEngineRows);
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
$("settings-save").addEventListener("click", async (event) => {
  event.preventDefault();
  const chosen = document.querySelector('input[name="active-model"]:checked');
  const body = {
    engine_mode: $("engine-mode").value,
    engine_path: $("engine-path").value,
    external_url: $("external-url").value,
    external_model: $("external-model").value,
    active_model_id: chosen ? chosen.value : state.data.settings.active_model_id,
  };
  for (const name of NUMBER_FIELDS) body[name] = Number($(name).value);
  try {
    await api("POST", "/api/settings", body);
    $("settings-dialog").close();
    await refresh();
  } catch (error) { $("settings-error").textContent = error.message; }
});

// ---- activity ------------------------------------------------------------------
$("open-activity").addEventListener("click", async () => {
  const { entries } = await api("GET", "/api/audit");
  const list = $("activity-list");
  list.replaceChildren();
  for (const entry of entries.reverse()) {
    const bits = [entry.time.slice(0, 19).replace("T", " "), entry.event, entry.agent, entry.tool, entry.path, entry.command, entry.decision, entry.ok === false ? "FAILED" : ""];
    list.append(el("li", { text: bits.filter(Boolean).join(" · ") }));
  }
  $("activity-dialog").showModal();
});

refresh().then(() => renderConversation(null)).catch((error) => alertInline(error.message));
