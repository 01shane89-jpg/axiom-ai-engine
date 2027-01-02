"use strict";
// The artifact panel: a page, document or chart the assistant made, beside the chat (artifacts.py).
// What is made runs in a sandboxed frame on another address, with no way to this page, the
// app's API or the network. Only its first error messages come back, and are shown as text.
// Loaded after app.js and uses its helpers.

const AxiomArtifacts = (() => {
  const now = { chat: null, id: null, shown: null, tab: "preview", ask: 0 };
  const button = (text, onclick, props = {}) => el("button", { class: "ghost", type: "button", text, onclick, ...props });

  const pick = el("select", { "aria-label": "Artifact", onchange: () => open(now.chat, pick.value) });
  const older = button("‹", () => step(-1), { "aria-label": "Older version", title: "Older version" });
  const newer = button("›", () => step(1), { "aria-label": "Newer version", title: "Newer version" });
  const which = el("span", { class: "artifact-version", role: "status" });
  const restore = button("Use this version", async () => {
    try { await api("POST", path("restore"), { version: now.shown.showing }); await open(now.chat, now.id); } catch (error) { say(error.message); }
  });
  const tabs = ["preview", "source"].map((name) => button(name === "preview" ? "Preview" : "Source", () => { now.tab = name; draw(); }, { "data-tab": name }));
  const copy = button("Copy", async () => {
    try { await navigator.clipboard.writeText(now.shown.source); say("Copied."); } catch (error) { say("Could not copy. Open Source, select it and press Ctrl+C."); }
  }, { title: "Copy the source" });
  const save = button("Save…", () => { where.hidden = !where.hidden; if (!where.hidden) fillFolders(); }, { "aria-haspopup": "true" });
  const close = button("Close", () => shut(true));
  const folder = el("select", { "aria-label": "Folder" });
  // Only a person can take the draft line off a SITREP, and only on the copy they save.
  const checked = el("input", { type: "checkbox" });
  const checkedLine = el("label", { class: "artifact-checked", hidden: true }, checked, " I have checked every line against its source: leave out the draft mark");
  const saveNow = el("button", { class: "primary", type: "button", text: "Save", onclick: async () => {
    const sitrep = now.shown.kind === "sitrep";
    saveNow.disabled = true;
    if (sitrep) say("Making the PDF…");
    try {
      const saved = await api("POST", path("save"), { folder_id: folder.value, version: now.shown.showing, checked: sitrep && checked.checked });
      where.hidden = true;
      say(`Saved in ${saved.folder}: ${saved.path}`);
    } catch (error) { say(error.message); } finally { saveNow.disabled = false; }
  } });
  const noFolder = el("p", { class: "hint", text: "Add a folder in Draft or Code mode first (Folders, on the left)." });
  const where = el("div", { class: "artifact-save", hidden: true }, folder, saveNow, noFolder, checkedLine);
  const line = el("p", { class: "artifact-line", role: "status", hidden: true });
  const problemText = el("span");
  const problem = el("div", { class: "artifact-problem", role: "status", hidden: true }, problemText, button("Ask for a fix", () => {
    const input = $("input");
    const text = `Fix the artifact “${now.shown.title}” (${now.id}). It reports: ${problem.dataset.text}`;
    input.value = input.value.trim() ? `${input.value.trimEnd()}\n${text}` : text;
    input.focus();
  }));
  const body = el("div", { class: "artifact-body" });
  const panel = el("aside", { class: "artifact-panel", "aria-label": "Artifact", hidden: true },
    el("header", { class: "artifact-head" }, pick, close),
    el("div", { class: "artifact-bar" }, el("div", { class: "artifact-tabs", role: "group", "aria-label": "Show" }, ...tabs), older, which, newer, restore, el("span", { class: "grow" }), copy, save),
    where, line, problem, body);
  document.querySelector(".sam-panel").before(panel);

  const path = (what) => `/api/conversations/${now.chat}/artifacts/${now.id}/${what}`;
  function say(text) {
    line.textContent = text;
    line.hidden = !text;
    clearTimeout(say.timer);
    if (text) say.timer = setTimeout(() => { line.hidden = true; }, 8000);
  }

  function fillFolders() {
    const folders = (state.data?.folders || []).filter((item) => item.mode !== "read");
    folder.replaceChildren(...folders.map((item) => el("option", { value: item.id, text: `${item.label}, in “AI drafts”` })));
    folder.hidden = saveNow.hidden = !folders.length;
    noFolder.hidden = Boolean(folders.length);
    saveNow.textContent = now.shown.kind === "sitrep" ? "Save PDF" : "Save";
    checkedLine.hidden = now.shown.kind !== "sitrep" || !folders.length;
    checked.checked = false;
  }

  function step(by) {
    const at = now.shown.versions.findIndex((item) => item.n === now.shown.showing) + by;
    if (now.shown.versions[at]) open(now.chat, now.id, now.shown.versions[at].n);
  }

  function draw() {
    const { shown } = now;
    const at = shown.versions.findIndex((item) => item.n === shown.showing);
    older.disabled = at <= 0;
    newer.disabled = at >= shown.versions.length - 1;
    older.hidden = newer.hidden = shown.versions.length < 2;
    which.textContent = `Version ${shown.showing}${shown.showing === shown.version ? "" : ` of ${shown.version}`}`;
    which.title = shown.versions[at]?.note || "";
    restore.hidden = shown.showing === shown.version;
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.tab === now.tab));
    problem.hidden = true;
    if (now.tab === "source") { body.replaceChildren(el("pre", { class: "artifact-source", tabindex: "0", text: shown.source })); return; }
    body.replaceChildren(el("iframe", { sandbox: "allow-scripts allow-forms", allow: "", referrerpolicy: "no-referrer", title: shown.title, src: shown.url }));
  }

  async function open(chat, id, version) {
    const ask = ++now.ask;
    const same = now.chat === chat && now.id === id;
    try {
      const [{ artifacts }, shown] = await Promise.all([
        api("GET", `/api/conversations/${chat}/artifacts`),
        api("POST", `/api/conversations/${chat}/artifacts/${id}/view`, version ? { version } : {})]);
      if (ask !== now.ask) return;  // something newer was opened, or it was closed, meanwhile
      Object.assign(now, { chat, id, shown });
      if (!same) { now.tab = "preview"; where.hidden = true; say(""); }
      pick.replaceChildren(...artifacts.map((item) => el("option", { value: item.id, text: item.title })));
      pick.value = id;
      panel.hidden = false;
      document.body.classList.add("artifact-open");
      draw();
    } catch (error) { if (ask === now.ask) alertInline(error.message); }
  }

  // Closing takes the frame away, so nothing in it keeps running.
  function shut(focus = false) {
    now.ask += 1;
    if (panel.hidden) return;
    body.replaceChildren();
    panel.hidden = true;
    document.body.classList.remove("artifact-open");
    now.chat = now.id = now.shown = null;
    if (focus) $("input").focus();
  }

  window.addEventListener("message", (event) => {
    const frame = body.querySelector("iframe");
    if (!frame || event.source !== frame.contentWindow || typeof event.data?.artifactProblem !== "string" || !problem.hidden) return;
    problem.dataset.text = event.data.artifactProblem.slice(0, 300);
    problemText.textContent = `This page has a problem: ${problem.dataset.text}`;
    problem.hidden = false;
  });
  document.addEventListener("chat-shown", () => { if (state.conversationId !== now.chat) shut(); });
  // Kids' safe mode: nothing the owner made stays on screen.
  new MutationObserver(() => { if (document.body.classList.contains("locked")) shut(); }).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  // Documents and charts are drawn in the theme they were opened in.
  new MutationObserver(() => { if (now.shown && !["page", "sitrep"].includes(now.shown.kind)) open(now.chat, now.id, now.shown.showing); }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

  const KIND = { page: "Page", document: "Document", chart: "Chart", sitrep: "SITREP" };
  return {
    // The card in the chat. A live one opens by itself; one from an older message waits for a click.
    card(view, event, replay) {
      const chat = state.conversationId;
      view.root.querySelector(`.artifact-card[data-artifact="${event.id}"]`)?.remove();
      view.approvals.after(el("button", { class: "artifact-card", type: "button", "data-artifact": event.id, onclick: () => open(chat, event.id) },
        el("strong", { text: event.title }), el("span", { class: "hint", text: `${KIND[event.artifact_kind] || "Artifact"}${event.version > 1 ? `, version ${event.version}` : ""}. Open beside the chat` })));
      if (!replay && view.root.isConnected) open(chat, event.id);
    },
  };
})();
