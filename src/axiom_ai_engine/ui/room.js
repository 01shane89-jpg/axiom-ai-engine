"use strict";
// The room where Sam, Claude and ChatGPT discuss how to improve Sam (room.py). Loaded after
// app.js and uses its helpers. Everything the models write is shown as text, never as HTML.

const ROOM_CHECK_MS = 1500;
const ROOM_MAX_BYTES = 50 * 1024 * 1024;
const room = { status: null, open: null, rooms: [], shareable: [], skip: new Set(), adding: [], timer: 0 };

const roomSeats = () => room.status?.seats || [];
const roomCan = (seat) => seat.on && !seat.problem;
const roomError = (text) => { $("room-error").textContent = text || ""; };
const roomSize = (chars) => chars < 1000 ? `${chars} characters` : `${Math.round(chars / 1000)}k characters`;

async function roomDo(work) {
  roomError("");
  try { await work(); } catch (error) { roomError(error.message); }
}

function drawRoomList() {
  $("room-list").replaceChildren(...room.rooms.map((item) => el("li", { class: item.id === room.open?.id ? "active" : "" },
    el("button", { class: "item", type: "button", text: item.title, title: item.title, onclick: () => roomDo(() => openRoom(item.id)) }))));
}

// Which model answers for this seat, and how long it thinks. What can be picked comes from the
// seat's own program, so a model the plan loses drops off the list by itself.
function roomModel(seat) {
  if (!seat.models?.length) return [];
  const busy = Boolean(room.status?.working);
  const save = (model, level) => roomDo(async () => {
    try { room.status = await api("POST", "/api/room/model", { seat: seat.id, model, level }); } finally { drawRoom(); }
  });
  const model = el("select", { disabled: busy, "aria-label": `${seat.name} model`, onchange: () => save(model.value, seat.level) },
    ...seat.models.map((item) => el("option", { value: item.id, text: item.name })));
  model.value = seat.model;
  const levels = seat.models.find((item) => item.id === seat.model)?.levels || [];
  const level = el("select", { disabled: busy, "aria-label": `${seat.name} thinking level`, onchange: () => save(seat.model, level.value) },
    el("option", { value: "", text: "Default" }), ...levels.map((id) => el("option", { value: id, text: seat.levels[id] })));
  level.value = seat.level;
  return [el("div", { class: "room-model" }, el("label", {}, "Model", model), el("label", {}, "Thinking", level))];
}

function drawRoomSeats() {
  $("room-seats").replaceChildren(...roomSeats().map((seat) => {
    const box = el("div", { class: "room-seat", "data-seat": seat.id });
    if (seat.company) {
      const toggle = el("input", { type: "checkbox", checked: seat.on, onchange: () => roomDo(async () => {
        try { room.status = await api("POST", "/api/room/seat", { seat: seat.id, on: toggle.checked }); } finally { drawRoom(); }
      }) });
      box.append(el("label", { class: "choice" }, toggle, el("strong", { text: seat.name })));
      box.append(el("p", { class: "hint", text: `${seat.note} When on, everything in the room goes to ${seat.company} each time it answers.` }));
      box.append(el("p", { class: "hint", text: `Today: ${seat.answers} of ${seat.limit} answers and file lookups, ${seat.tokens.toLocaleString()} tokens of your plan. Stronger models and deeper thinking use it up faster.` }), ...roomModel(seat));
    } else {
      box.append(el("strong", { text: seat.name }), el("p", { class: "hint", text: seat.note }));
    }
    if (seat.problem) box.append(el("p", { class: "room-problem", text: seat.problem }));
    return box;
  }), ...drawRoomFiles(), ...drawRoomProject());
  const busy = Boolean(room.status?.working);
  $("room-who").replaceChildren(el("legend", { class: "sr-only", text: "Who answers" }), ...roomSeats().map((seat) => {
    const pick = el("input", { type: "checkbox", value: seat.id, checked: roomCan(seat) && !room.skip.has(seat.id), disabled: !roomCan(seat) || busy,
      onchange: () => { if (pick.checked) room.skip.delete(seat.id); else room.skip.add(seat.id); drawRoomLeaves(); } });
    return el("label", { class: "choice" }, pick, el("span", { text: seat.name }));
  }));
  drawRoomLeaves();
}

// What they may look up by themselves. The app opens it for them, from the list below "Share".
function drawRoomFiles() {
  const files = room.status?.files;
  if (!files) return [];
  const toggle = el("input", { type: "checkbox", checked: files.on, onchange: () => roomDo(async () => {
    try { room.status = await api("POST", "/api/room/seat", { seat: files.id, on: toggle.checked }); } finally { drawRoom(); }
  }) });
  return [el("div", { class: "room-seat", "data-seat": files.id },
    el("label", { class: "choice" }, toggle, el("strong", { text: "They can open files" })),
    el("p", { class: "hint", text: "The development model, your notes and build documents for this room, the test scores, what was said in every room here, and this app's own code. Nothing else: no chats with Sam, settings, folders or keys. Each answer shows what was opened. What Claude or ChatGPT opens goes to its company." }))];
}

// The owner's Claude project isn't a seat: it never answers here. It can read a copy, and ask when that is on.
function drawRoomProject() {
  const project = room.status?.project;
  if (!project?.available) return [];
  const toggle = el("input", { type: "checkbox", checked: project.on, onchange: () => roomDo(async () => {
    try { room.status = await api("POST", "/api/room/seat", { seat: project.id, on: toggle.checked }); } finally { drawRoom(); }
  }) });
  const asks = el("input", { type: "checkbox", checked: project.ask.on, disabled: !project.on, onchange: () => roomDo(async () => {
    try { room.status = await api("POST", "/api/room/seat", { seat: project.ask.id, on: asks.checked }); } finally { drawRoom(); }
  }) });
  return [el("div", { class: "room-seat", "data-seat": project.id },
    el("label", { class: "choice" }, toggle, el("strong", { text: "Your Claude project can read this" })),
    el("p", { class: "hint", text: "Keeps a copy of every room in your answers folder, so you don't have to paste anything into the project. What it reads goes to Anthropic. Switching this off deletes the copies." }),
    project.problem ? el("p", { class: "room-problem", text: project.problem }) : null,
    el("label", { class: "choice" }, asks, el("strong", { text: "It can ask questions here" })),
    el("p", { class: "hint", text: `Each question gets a room of its own, marked Project, and one answer from everyone who is switched on. At most ${project.ask.limit} a day (${project.ask.today} today), and each answer counts toward the limits above. It can't keep a proposal or speak for you.` }))];
}

function drawRoomLeaves() {
  const out = roomSeats().filter((seat) => seat.company && roomCan(seat) && !room.skip.has(seat.id));
  const line = $("room-leaves");
  const project = Boolean(room.status?.project?.on);
  line.classList.toggle("out", out.length > 0 || project);
  line.textContent = out.length ? `Leaves this computer: when you press Send, everything in this room${room.status?.files?.on ? ", the development model and any file they open" : ""} goes to ${out.map((seat) => seat.company).join(" and ")}.${project ? " Your Claude project can read it too." : ""}`
    : project ? "Your Claude project can read every room. Nothing here goes to another company right now."
    : "Nothing here goes to an outside company right now.";
}

// "Sam reads all of it", or how much: the small model can't take in long documents whole.
function roomReads(item) {
  const sam = roomSeats().find((seat) => !seat.company)?.name || "Sam";
  if (item.sam_reads === 0) return `${sam} has no room for it`;
  return item.sam_reads < 100 ? `${sam} reads only the first ${item.sam_reads}%` : `${sam} reads all of it`;
}

function drawRoomShared() {
  const shared = room.open?.shared || [];
  $("room-docs-hint").textContent = shared.length ? "Everyone here can read:" : `No documents or notes yet. They see what is written in this room${room.status?.files?.on ? " and the files they open" : ""}.`;
  $("room-shared").hidden = !shared.length && !room.adding.length;
  $("room-shared").replaceChildren(...shared.map((item) => el("li", {}, el("span", { class: "attach-name", text: item.name.replace(/^(documents|notes|code)\//, ""), title: item.name }),
    el("span", { class: "attach-status", text: `${roomSize(item.text.length)}. ${roomReads(item)}.` }),
    el("button", { class: "icon", type: "button", text: "✕", title: "Remove", "aria-label": `Remove ${item.name}`, onclick: () => roomDo(async () => {
      room.open = await api("POST", `/api/room/${room.open.id}/share`, { name: item.name, remove: true }); drawRoom();
    }) }))), ...room.adding.map((name) => el("li", { class: "reading" }, el("span", { class: "attach-name", text: name }), el("span", { class: "attach-status", role: "status", text: "Reading…" }))));
  const pick = $("room-share-pick");
  const before = pick.value;
  const left = room.shareable.filter((item) => !shared.some((have) => have.name === item.name));
  pick.replaceChildren(...left.map((item) => el("option", { value: item.name, text: `${item.name} (${roomSize(item.chars)})` })));
  if (left.some((item) => item.name === before)) pick.value = before;
  $("room-share").disabled = !left.length;
}

// Who speaks: a letter, the name and a color, so it never hangs on the color alone.
const roomBadge = (name) => el("span", { class: "room-badge", "aria-hidden": "true", text: name === "ChatGPT" ? "G" : name.slice(0, 1).toUpperCase() });

// A change someone proposed to the development model. Only these two buttons can decide it.
function roomProposal(item, typed = "") {
  const card = el("section", { class: "room-proposal", "data-state": item.state, "aria-label": `Proposed change: ${item.title}` },
    el("p", {}, el("strong", { text: `Proposed change: ${item.title}` })),
    el("p", { class: "hint", text: `Section: ${item.section}` }),
    item.old ? el("pre", { class: "old", text: `Old: ${item.old}` }) : null, el("pre", { class: "new", text: `${item.old ? "New" : "Add"}: ${item.new}` }),
    el("p", { text: `Why: ${item.why}` }));
  if (item.state === "kept" || item.state === "rejected") {
    card.append(el("p", { class: "hint", text: item.state === "kept" ? "You kept this. It is in the development model." : "You rejected this. They can see that you did." }));
    return card;
  }
  const reason = el("input", { type: "text", maxlength: "500", placeholder: "Reason (optional, they will read it)", "aria-label": "Reason", "data-proposal": item.id });
  reason.value = typed;
  const decide = (keep) => roomDo(async () => { room.open = await api("POST", `/api/room/${room.open.id}/proposal`, { proposal: item.id, keep, reason: reason.value }); drawRoom(); });
  if (item.problem) card.append(el("p", { class: "room-problem", text: `It can't be added as written: ${item.problem}` }));
  card.append(reason, el("div", { class: "room-decide" }, item.problem ? null : el("button", { class: "primary", type: "button", text: "Keep", onclick: () => decide(true) }),
    el("button", { class: "ghost", type: "button", text: "Reject", onclick: () => decide(false) })));
  return card;
}

function drawRoomMessages() {
  const box = $("room-messages");
  const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  // A half-written reason survives the redraw while others are still answering.
  const typed = new Map([...box.querySelectorAll("input[data-proposal]")].map((input) => [input.dataset.proposal, input.value]));
  const focused = document.activeElement?.dataset?.proposal;
  const rows = (room.open?.messages || []).map((message) => el("article", { class: `room-msg${message.seat ? "" : " mine"}${message.error ? " failed" : ""}`, "data-seat": message.seat || "owner" },
    el("div", { class: "room-by" }, roomBadge(message.seat ? message.from : "You"), el("strong", { text: message.seat ? message.from : "You" }), el("span", { class: "hint", text: [new Date(message.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), message.model].filter(Boolean).join(" · ") })),
    message.error ? el("p", { class: "room-problem", text: message.text }) : renderText(message.text),
    ...(message.proposals || []).map((item) => roomProposal(item, typed.get(item.id))),
    message.opened?.length ? el("p", { class: "hint", text: `Opened: ${message.opened.join("; ")}` }) : null,
    message.cut ? el("p", { class: "hint", text: `${message.from} could only take in part of the room. The newest messages came first.` }) : null));
  const working = room.status?.working;
  if (working && working.room === room.open?.id) {
    const seat = roomSeats().find((item) => item.id === working.seat);
    rows.push(el("p", { class: "room-busy", role: "status", "data-seat": working.seat }, roomBadge(seat?.name || "?"), `${seat?.name || "Someone"} is answering…`));
  }
  if (!rows.length) rows.push(el("div", { class: "empty" }, el("h2", { text: "What should they work out?" }),
    el("p", { text: "Ask about making Sam better. Each one answers in turn and reads the others. What they say is a proposal: nothing here can change Sam, and nothing here is saved to her memory." })));
  box.replaceChildren(...rows);
  if (focused) box.querySelector(`input[data-proposal="${focused}"]`)?.focus();
  if (near) box.scrollTop = box.scrollHeight;
}

function drawRoom() {
  const busy = Boolean(room.status?.working);
  $("room-title").textContent = room.open?.title || "Room";
  $("room-stop").hidden = !busy;
  $("room-go").hidden = busy;
  drawRoomList(); drawRoomSeats(); drawRoomShared(); drawRoomMessages();
}

async function openRoom(id) {
  const got = await api("GET", `/api/room/progress?id=${id}`);
  room.open = got.room;
  room.status = { seats: got.seats, working: got.working, project: got.project, files: got.files };
  drawRoom();
  $("room-messages").scrollTop = $("room-messages").scrollHeight;
  followRoom();
}

// While someone is answering, look for what is new. Stops when the round is over.
function followRoom() {
  clearTimeout(room.timer);
  if (!room.status?.working || !$("room-dialog").open) return;
  room.timer = setTimeout(async () => {
    const id = room.open.id;
    try {
      const got = await api("GET", `/api/room/progress?id=${id}`);
      if (room.open.id !== id) return;
      room.open = got.room;
      room.status = { seats: got.seats, working: got.working, project: got.project, files: got.files };
      drawRoom();
    } catch (error) { roomError(error.message); }
    followRoom();
  }, ROOM_CHECK_MS);
}

// Documents: read as soon as they are added, so one that can't be read says so before Send.
async function addDocuments(files) {
  if (!room.open || !files.length) return;
  const id = room.open.id;
  const problems = [];
  roomError("");
  for (const file of files) {
    room.adding.push(file.name || "document");
    drawRoomShared();
    try {
      if (file.size > ROOM_MAX_BYTES) throw new Error(`${file.name} is too big. The limit is 50 MB.`);
      const response = await fetch(`/api/room/document?room=${id}&name=${encodeURIComponent(file.name || "document.txt")}`, {
        method: "POST", headers: { "X-Axiom-Token": TOKEN, "Content-Type": "application/octet-stream" }, body: file,
      });
      const got = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(got.error || `${file.name} could not be read.`);
      if (room.open?.id === id) room.open.shared = got.shared;
    } catch (error) {
      problems.push(error instanceof TypeError ? `${file.name} could not be opened. If it is a folder, add the files inside it.` : error.message);
    }
    room.adding.shift();
    drawRoomShared();
  }
  roomError(problems.join(" "));
}

async function loadRooms() {
  const got = await api("GET", "/api/room");
  room.status = { seats: got.seats, working: got.working, project: got.project, files: got.files };
  room.rooms = got.rooms;
  room.shareable = got.shareable;
}

async function newRoom() {
  room.open = await api("POST", "/api/room/new", {});
  await loadRooms();
  drawRoom();
  $("room-input").focus();
}

$("open-room").addEventListener("click", async () => {
  if (!$("room-dialog").open) $("room-dialog").showModal();
  $("room-leaves").textContent = "Checking who is signed in…";
  await roomDo(async () => {
    await loadRooms();
    const id = room.status.working?.room || room.open?.id;
    const pick = room.rooms.find((item) => item.id === id) || room.rooms[0];
    if (pick) await openRoom(pick.id); else await newRoom();
  });
});
$("room-close").addEventListener("click", () => $("room-dialog").close());

// The development model: read it, change it yourself, and see what you decided before.
let planVersion = "";
function drawPlan(plan) {
  planVersion = plan.version;
  $("plan-text").value = plan.text;
  $("plan-decisions").replaceChildren(...plan.decisions.map((item) => el("li", {}, el("strong", { text: `${item.state === "kept" ? "Kept" : "Rejected"}: ${item.title}` }),
    el("p", { class: "hint", text: `${new Date(item.at).toLocaleDateString()}, proposed by ${item.proposed_by}${item.reason ? `. Your reason: ${item.reason}` : ""}` }))));
  $("plan-none").hidden = plan.decisions.length > 0;
}
async function planDo(work, said = "") {
  $("plan-error").textContent = ""; $("plan-said").textContent = "";
  try { await work(); $("plan-said").textContent = said; } catch (error) { $("plan-error").textContent = error.message; }
}
$("room-plan").addEventListener("click", () => {
  $("plan-dialog").showModal();
  planDo(async () => drawPlan(await api("GET", "/api/room/plan")));
});
$("plan-save").addEventListener("click", () => planDo(async () => drawPlan(await api("POST", "/api/room/plan", { text: $("plan-text").value, version: planVersion })), "Saved."));
$("plan-close").addEventListener("click", () => $("plan-dialog").close());
$("room-new").addEventListener("click", () => roomDo(newRoom));
$("room-stop").addEventListener("click", () => roomDo(() => api("POST", "/api/room/stop", {})));
$("room-share").addEventListener("click", () => roomDo(async () => {
  room.open = await api("POST", `/api/room/${room.open.id}/share`, { name: $("room-share-pick").value });
  drawRoom();
}));
$("room-delete").addEventListener("click", () => roomDo(async () => {
  if (!room.open || !(await askName({ title: "Delete this room?", text: "Its messages are deleted from this computer. What was already sent stays with the companies it went to.", save: "Delete", input: false }))) return;
  room.rooms = (await api("DELETE", `/api/room/${room.open.id}`)).rooms;
  room.open = null;
  if (room.rooms[0]) await openRoom(room.rooms[0].id); else await newRoom();
}));
$("room-copy").addEventListener("click", () => roomDo(async () => {
  await navigator.clipboard.writeText((room.open?.messages || []).filter((message) => !message.error).map((message) => `${message.from}:\n${message.text}`).join("\n\n"));
  $("room-copy").textContent = "Copied";
  setTimeout(() => { $("room-copy").textContent = "Copy all"; }, 1500);
}));
$("room-doc").addEventListener("click", () => $("room-doc-input").click());
$("room-doc-input").addEventListener("change", (event) => { addDocuments([...event.target.files]); event.target.value = ""; });
const pastedName = (shared) => {
  let number = 1;
  while (shared.some((item) => item.name === `documents/Pasted text ${number}.txt`)) number += 1;
  return `Pasted text ${number}.txt`;
};
// Text copied from Word also carries a picture of itself: text wins.
$("room-input").addEventListener("paste", (event) => {
  const files = event.clipboardData?.files, text = event.clipboardData?.getData("text/plain") || "", box = event.target;
  if (!text && files?.length) { event.preventDefault(); addDocuments([...files]); return; }
  // The box would cut a whole document off without a word, so it goes in as one.
  if (text.length + box.value.length - (box.selectionEnd - box.selectionStart) <= box.maxLength) return;
  event.preventDefault();
  addDocuments([new File([text], pastedName(room.open?.shared || []), { type: "text/plain" })]);
});
// The chat behind refuses drops while a dialog is open (attach.js), so these stop here.
const roomFiles = (event) => event.dataTransfer?.types.includes("Files");
$("room-dialog").addEventListener("dragover", (event) => {
  if (!roomFiles(event)) return;
  event.preventDefault();
  event.stopPropagation();
  event.dataTransfer.dropEffect = "copy";
  $("room-form").classList.add("dropping");
});
$("room-dialog").addEventListener("dragleave", (event) => { if (!$("room-dialog").contains(event.relatedTarget)) $("room-form").classList.remove("dropping"); });
$("room-dialog").addEventListener("drop", (event) => {
  if (!roomFiles(event)) return;
  event.preventDefault();
  event.stopPropagation();
  $("room-form").classList.remove("dropping");
  addDocuments([...event.dataTransfer.files]);
});
$("room-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("room-form").requestSubmit(); }
});
$("room-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (room.status?.working) return;
  if (room.adding.length) { roomError("Still reading your document. Send again in a moment."); return; }
  roomDo(async () => {
    const seats = roomSeats().filter((seat) => roomCan(seat) && !room.skip.has(seat.id)).map((seat) => seat.id);
    room.open = await api("POST", `/api/room/${room.open.id}/messages`, { text: $("room-input").value, seats, rounds: Number($("room-rounds").value) });
    $("room-input").value = "";
    const row = room.rooms.find((item) => item.id === room.open.id);
    if (row) row.title = room.open.title;
    await openRoom(room.open.id);
  });
});
