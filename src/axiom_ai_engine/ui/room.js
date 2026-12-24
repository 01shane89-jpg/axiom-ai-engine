"use strict";
// The room where Sam, Claude and ChatGPT discuss how to improve Sam (room.py). Loaded after
// app.js and uses its helpers. Everything the models write is shown as text, never as HTML.

const ROOM_CHECK_MS = 1500;
const room = { status: null, open: null, rooms: [], shareable: [], skip: new Set(), timer: 0 };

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

function drawRoomSeats() {
  $("room-seats").replaceChildren(...roomSeats().map((seat) => {
    const box = el("div", { class: "room-seat", "data-seat": seat.id });
    if (seat.company) {
      const toggle = el("input", { type: "checkbox", checked: seat.on, onchange: () => roomDo(async () => {
        try { room.status = await api("POST", "/api/room/seat", { seat: seat.id, on: toggle.checked }); } finally { drawRoom(); }
      }) });
      box.append(el("label", { class: "choice" }, toggle, el("strong", { text: seat.name })));
      box.append(el("p", { class: "hint", text: `${seat.note} When on, everything in the room goes to ${seat.company} each time it answers.` }));
      box.append(el("p", { class: "hint", text: `Today: ${seat.answers} of ${seat.limit} answers, ${seat.tokens.toLocaleString()} tokens of your plan.` }));
    } else {
      box.append(el("strong", { text: seat.name }), el("p", { class: "hint", text: seat.note }));
    }
    if (seat.problem) box.append(el("p", { class: "room-problem", text: seat.problem }));
    return box;
  }), ...drawRoomProject());
  const busy = Boolean(room.status?.working);
  $("room-who").replaceChildren(el("legend", { class: "sr-only", text: "Who answers" }), ...roomSeats().map((seat) => {
    const pick = el("input", { type: "checkbox", value: seat.id, checked: roomCan(seat) && !room.skip.has(seat.id), disabled: !roomCan(seat) || busy,
      onchange: () => { if (pick.checked) room.skip.delete(seat.id); else room.skip.add(seat.id); drawRoomLeaves(); } });
    return el("label", { class: "choice" }, pick, el("span", { text: seat.name }));
  }));
  drawRoomLeaves();
}

// The owner's Claude project isn't a seat: it never answers here, it can only read a copy.
function drawRoomProject() {
  const project = room.status?.project;
  if (!project?.available) return [];
  const toggle = el("input", { type: "checkbox", checked: project.on, onchange: () => roomDo(async () => {
    try { room.status = await api("POST", "/api/room/seat", { seat: project.id, on: toggle.checked }); } finally { drawRoom(); }
  }) });
  return [el("div", { class: "room-seat", "data-seat": project.id },
    el("label", { class: "choice" }, toggle, el("strong", { text: "Your Claude project can read this" })),
    el("p", { class: "hint", text: "Keeps a copy of every room in your answers folder, so you don't have to paste anything into the project. What it reads goes to Anthropic. Switching this off deletes the copies." }),
    project.problem ? el("p", { class: "room-problem", text: project.problem }) : null)];
}

function drawRoomLeaves() {
  const out = roomSeats().filter((seat) => seat.company && roomCan(seat) && !room.skip.has(seat.id));
  const line = $("room-leaves");
  const project = Boolean(room.status?.project?.on);
  line.classList.toggle("out", out.length > 0 || project);
  line.textContent = out.length ? `Leaves this computer: when you press Send, everything in this room goes to ${out.map((seat) => seat.company).join(" and ")}.${project ? " Your Claude project can read it too." : ""}`
    : project ? "Your Claude project can read every room. Nothing here goes to another company right now."
    : "Nothing here goes to an outside company right now.";
}

function drawRoomShared() {
  const shared = room.open?.shared || [];
  $("room-shared").replaceChildren(...(shared.length ? shared.map((item) => el("li", {}, el("span", { text: item.name, title: item.name }), el("span", { class: "hint", text: roomSize(item.text.length) }),
    el("button", { class: "link", type: "button", text: "Remove", "aria-label": `Remove ${item.name}`, onclick: () => roomDo(async () => {
      room.open = await api("POST", `/api/room/${room.open.id}/share`, { name: item.name, remove: true }); drawRoom();
    }) }))) : [el("li", { class: "hint", text: "Nothing yet." })]));
  const pick = $("room-share-pick");
  const before = pick.value;
  const left = room.shareable.filter((item) => !shared.some((have) => have.name === item.name));
  pick.replaceChildren(...left.map((item) => el("option", { value: item.name, text: `${item.name} (${roomSize(item.chars)})` })));
  if (left.some((item) => item.name === before)) pick.value = before;
  $("room-share").disabled = !left.length;
}

function drawRoomMessages() {
  const box = $("room-messages");
  const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const rows = (room.open?.messages || []).map((message) => el("article", { class: `room-msg${message.seat ? "" : " mine"}${message.error ? " failed" : ""}`, "data-seat": message.seat || "owner" },
    el("div", { class: "room-by" }, el("strong", { text: message.seat ? message.from : "You" }), el("span", { class: "hint", text: new Date(message.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) })),
    message.error ? el("p", { class: "room-problem", text: message.text }) : renderText(message.text),
    message.cut ? el("p", { class: "hint", text: `${message.from} could only take in part of the room. The newest messages came first.` }) : null));
  const working = room.status?.working;
  if (working && working.room === room.open?.id) {
    const seat = roomSeats().find((item) => item.id === working.seat);
    rows.push(el("p", { class: "room-busy", role: "status", text: `${seat?.name || "Someone"} is answering…` }));
  }
  if (!rows.length) rows.push(el("div", { class: "empty" }, el("h2", { text: "What should they work out?" }),
    el("p", { text: "Ask about making Sam better. Each one answers in turn and reads the others. What they say is a proposal: nothing here can change Sam, and nothing here is saved to her memory." })));
  box.replaceChildren(...rows);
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
  room.status = { seats: got.seats, working: got.working, project: got.project };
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
      room.status = { seats: got.seats, working: got.working, project: got.project };
      drawRoom();
    } catch (error) { roomError(error.message); }
    followRoom();
  }, ROOM_CHECK_MS);
}

async function loadRooms() {
  const got = await api("GET", "/api/room");
  room.status = { seats: got.seats, working: got.working, project: got.project };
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
$("room-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("room-form").requestSubmit(); }
});
$("room-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (room.status?.working) return;
  roomDo(async () => {
    const seats = roomSeats().filter((seat) => roomCan(seat) && !room.skip.has(seat.id)).map((seat) => seat.id);
    room.open = await api("POST", `/api/room/${room.open.id}/messages`, { text: $("room-input").value, seats, rounds: Number($("room-rounds").value) });
    $("room-input").value = "";
    const row = room.rooms.find((item) => item.id === room.open.id);
    if (row) row.title = room.open.title;
    await openRoom(room.open.id);
  });
});
