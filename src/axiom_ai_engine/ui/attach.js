"use strict";
// Files for the next message: the Add files button, dropping them on the chat, or pasting them.
// The app reads each file as soon as it is added, so a file she can't read says so before you
// send. See attachments.py. Loaded before app.js, which sends the messages.

const AxiomAttach = (() => {
  const MAX_FILES = 5;
  const MAX_BYTES = 50 * 1024 * 1024;
  let items = []; // { name, id, chars, cut, error, done } in the order they were added

  const locked = () => document.body.classList.contains("locked");
  const good = () => items.filter((item) => item.id);

  function status(item) {
    if (item.error) return item.error;
    if (!item.id) return "Reading…";
    return item.cut ? "Ready. Very long: the end is left out." : "Ready";
  }

  function render() {
    const list = $("attach-list");
    list.hidden = !items.length;
    list.replaceChildren(...items.map((item) => el("li", { class: item.error ? "bad" : item.id ? "" : "reading" },
      el("span", { class: "attach-name", text: item.name, title: item.name }),
      el("span", { class: "attach-status", role: item.error ? "alert" : "status", text: status(item) }),
      el("button", { class: "icon", type: "button", text: "✕", "aria-label": `Remove ${item.name}`, title: "Remove", onclick: () => remove(item) }))));
  }

  function remove(item) {
    items = items.filter((other) => other !== item);
    item.removed = true;
    if (item.id) api("DELETE", `/api/attachments/${item.id}`).catch(() => {}); // unsent files are forgotten after a day anyway
    render();
    $("input").focus();
  }

  async function upload(item, file) {
    try {
      if (file.size > MAX_BYTES) throw new Error("Too big. The limit is 50 MB.");
      const response = await fetch(`/api/attachments?name=${encodeURIComponent(file.name)}`, {
        method: "POST", headers: { "X-Axiom-Token": TOKEN, "Content-Type": "application/octet-stream" }, body: file,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || "It could not be read.");
      Object.assign(item, payload);
      if (item.removed) api("DELETE", `/api/attachments/${item.id}`).catch(() => {});
    } catch (error) {
      item.error = error instanceof TypeError ? "It could not be opened." : error.message;
    }
    render();
  }

  function add(files) {
    if (locked()) return;
    const room = MAX_FILES - items.filter((item) => !item.error).length;
    const taken = [...files].slice(0, Math.max(0, room));
    if (files.length > taken.length) hint(`Up to ${MAX_FILES} files fit in one message.`);
    for (const file of taken) {
      const item = { name: file.name || "file" };
      items.push(item);
      item.done = upload(item, file);
    }
    render();
    $("input").focus();
  }

  // The files for a message that is being sent. Waits for any still being read (a spoken
  // message can't be held back by hand); ones that couldn't be read stay behind.
  async function take() {
    await Promise.all(items.map((item) => item.done));
    if (locked()) return [];
    const sent = good();
    items = [];
    render();
    return sent;
  }

  function putBack(files) {
    items = [...files, ...items];
    render();
  }

  function start() {
    $("attach").addEventListener("click", () => $("attach-input").click());
    $("attach-input").addEventListener("change", (event) => { add([...event.target.files]); event.target.value = ""; });
    // Text copied from Word also carries a picture of itself: text wins.
    $("input").addEventListener("paste", (event) => {
      const files = event.clipboardData?.files;
      if (!files?.length || event.clipboardData.types.includes("text/plain")) return;
      event.preventDefault();
      add(files);
    });
    // Anywhere in the window: a file dropped beside the chat must not replace the page.
    const holdsFiles = (event) => event.dataTransfer?.types.includes("Files");
    const mark = (on) => document.body.classList.toggle("dropping", on);
    window.addEventListener("dragover", (event) => {
      if (!holdsFiles(event)) return;
      event.preventDefault();
      const open = !locked() && !document.querySelector("dialog[open]");
      event.dataTransfer.dropEffect = open ? "copy" : "none";
      mark(open);
    });
    window.addEventListener("dragleave", (event) => { if (!event.relatedTarget) mark(false); });
    window.addEventListener("drop", (event) => {
      if (!holdsFiles(event)) return;
      event.preventDefault();
      mark(false);
      if (document.querySelector("dialog[open]")) return;
      const folders = [...event.dataTransfer.items].filter((item) => item.webkitGetAsEntry?.()?.isDirectory).length;
      const files = [...event.dataTransfer.files];
      if (folders) hint("To let Sam read a whole folder, add it under Folders on the left.");
      if (!folders) add(files);
    });
  }

  return { start, take, putBack, count: () => good().length, reading: () => items.some((item) => !item.id && !item.error) };
})();
