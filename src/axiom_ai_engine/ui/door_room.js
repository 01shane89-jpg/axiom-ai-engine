"use strict";
// The room with Sam, Claude and ChatGPT on the owner's phone (room.py, OwnerDesk in door.py). Uses
// the helpers in door.js. Everything the models write is set with textContent, never as HTML.
// Switching Claude or ChatGPT on stays on the computer, like other settings.

const DoorRoom = (() => {
  const CHECK_MS = 2000, MOST_MISSES = 20, MOST_BYTES = 50 * 1024 * 1024;
  const room = { can: false, wanted: location.hash === "#room", id: "", rooms: [], seats: [], shared: [], messages: [], working: null, project: false, files: false, skip: new Set(), adding: "", turn: 0, timer: 0 };

  const can = (seat) => (!seat.company || seat.on) && !seat.problem;
  const picked = () => room.seats.filter((seat) => can(seat) && !room.skip.has(seat.id));
  const size = (chars) => (chars < 1000 ? `${chars} characters` : `${Math.round(chars / 1000)}k characters`);
  const wrong = (text) => { $("room-error").textContent = text || ""; };
  const file = (item) => item.name.replace(/^(documents|notes|code)\//, "");

  function take(got) {
    for (const key of ["seats", "working", "project", "files", "rooms", "shared"]) if (key in got) room[key] = got[key];
    if ("messages" in got) {
      room.id = got.id;
      room.messages = [...room.messages.slice(0, got.count - got.messages.length), ...got.messages];
      const row = room.rooms.find((item) => item.id === got.id);
      if (row) row.title = got.title; else room.rooms.unshift({ id: got.id, title: got.title });
    }
  }

  function reads(item) {
    if (item.sam_reads === 0) return `${name()} has no room for it.`;
    return item.sam_reads < 100 ? `${name()} reads only the first ${item.sam_reads}%.` : `${name()} reads all of it.`;
  }

  function drawMessages(force) {
    const box = $("room-messages");
    const near = force || box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    // Only new messages are added, so a selection or a place in the text isn't lost while others answer.
    if (box.dataset.room !== room.id || box.querySelectorAll("[data-message]").length > room.messages.length) box.replaceChildren();
    box.dataset.room = room.id;
    box.querySelectorAll(".doing").forEach((old) => old.remove());
    for (const message of room.messages.slice(box.querySelectorAll("[data-message]").length)) {
      const row = message.seat ? el("article", { class: "room-msg", "data-seat": message.seat },
        el("p", { class: "room-by" }, el("strong", { text: message.from }), el("span", { text: [when(message.at), message.model].filter(Boolean).join(" · ") })),
        message.error ? el("p", { class: "error", text: message.text }) : answer(message.text),
        message.opened?.length ? el("p", { class: "small", text: `Opened: ${message.opened.join("; ")}` }) : null,
        message.cut ? el("p", { class: "small", text: `${message.from} could only take in part of the room. The newest messages came first.` }) : null) : mine(message.text);
      row.dataset.message = "";
      box.append(row);
    }
    if (room.working?.room === room.id) box.append(el("p", { class: "doing", role: "status", text: `${room.seats.find((seat) => seat.id === room.working.seat)?.name || "Someone"} is answering…` }));
    else if (!room.messages.length) box.append(el("p", { class: "doing", text: `Ask how to make ${name()} better. Each one answers in turn and reads the others. What they say is a proposal: nothing here can change ${name()}.` }));
    if (near) box.scrollTop = box.scrollHeight;
  }

  function drawModels(busy) {
    $("room-models").replaceChildren(...room.seats.filter((seat) => seat.company).map((seat) => {
      const box = el("div", { class: "room-model" }, el("strong", { text: seat.name }));
      if (!seat.on || seat.problem) {
        box.append(el("p", { class: "small", text: seat.on ? seat.problem : "Off. Switch it on in the room on the computer." }));
        return box;
      }
      box.append(el("p", { class: "small", text: `${seat.answers} of ${seat.limit} answers and file lookups used today. Deeper thinking uses your plan up faster.` }));
      if (!seat.models?.length) return box;
      const choose = (model, level) => act(async () => take(await api("POST", "/api/rooms/model", { seat: seat.id, model, level })));
      const pick = (label, options, value, change) => {
        const list = el("select", { "aria-label": `${seat.name} ${label}` }, ...options.map(([id, text]) => el("option", { value: id, text })));
        list.value = value;
        list.disabled = busy;
        list.addEventListener("change", () => change(list.value));
        return list;
      };
      const levels = seat.models.find((item) => item.id === seat.model)?.levels || [];
      box.append(el("div", {}, pick("model", seat.models.map((item) => [item.id, item.name]), seat.model, (value) => choose(value, seat.level)),
        pick("thinking level", [["", "Default thinking"], ...levels.map((id) => [id, seat.levels[id]])], seat.level, (value) => choose(seat.model, value))));
      return box;
    }));
  }

  function drawSide() {
    const busy = Boolean(room.working);
    const pick = $("room-pick");
    pick.replaceChildren(...room.rooms.map((item) => el("option", { value: item.id, text: item.title })));
    pick.value = room.id;
    const out = picked().filter((seat) => seat.company).map((seat) => seat.company);
    const copy = room.project ? " Your Claude project can read it too." : "";
    $("room-leaves").classList.toggle("out", Boolean(out.length || room.project));
    $("room-leaves").textContent = out.length ? `Send shares this whole room${room.files ? " and any file they open" : ""} with ${out.join(" and ")}.${copy}` : `Send shares nothing with another company.${copy}`;
    const count = room.shared.length;
    $("room-sum").textContent = room.adding ? `Reading ${room.adding}…` : `${count ? `${count} document${count === 1 ? "" : "s"} shared` : "Add documents"} · Models`;
    $("room-shared").replaceChildren(...room.shared.map((item) => el("li", {}, el("div", { text: file(item) }, el("div", { class: "small", text: `${size(item.chars)}. ${reads(item)}` })),
      el("button", { type: "button", class: "plain", text: "Remove", "aria-label": `Remove ${file(item)}`, onclick: () => act(async () => take(await api("POST", `/api/rooms/${room.id}/unshare?after=${room.messages.length}`, { name: item.name }))) }))));
    $("room-add").disabled = Boolean(room.adding);
    drawModels(busy);
    $("room-who").replaceChildren(...room.seats.map((seat) => {
      const box = el("input", { type: "checkbox" });
      box.checked = can(seat) && !room.skip.has(seat.id);
      box.disabled = busy || !can(seat);
      box.addEventListener("change", () => { if (box.checked) room.skip.delete(seat.id); else room.skip.add(seat.id); drawSide(); });
      return el("label", {}, box, seat.name);
    }));
    $("room-rounds").disabled = busy;
    $("room-send").hidden = busy;
    $("room-stop").hidden = !busy;
  }

  function draw(force) { drawSide(); drawMessages(force); }

  async function act(work) {
    wrong("");
    try { await work(); } catch (error) { wrong(error.message); }
    if (room.turn) draw();
  }

  // While someone answers, ask for what is new. A phone that slept or changed networks catches up.
  function follow(misses = 0) {
    clearTimeout(room.timer);
    if (!room.turn || !room.working || document.hidden) return;
    const turn = room.turn, id = room.id;
    room.timer = setTimeout(async () => {
      try {
        const got = await api("GET", `/api/rooms/${id}?after=${room.messages.length}`);
        if (turn !== room.turn || id !== room.id) return;
        take(got); wrong(""); draw(); follow();
      } catch (error) {
        if (turn !== room.turn || id !== room.id) return;
        wrong(error.message);
        if (error.away && misses < MOST_MISSES) follow(misses + 1);
      }
    }, CHECK_MS);
  }

  async function load(id) {
    room.messages = []; room.shared = [];
    take(await api("GET", `/api/rooms/${id}`));
    draw(true); follow();
  }

  async function create() {
    room.messages = [];
    take(await api("POST", "/api/rooms"));
    draw(true);
  }

  async function open() {
    DoorTalk.end();
    now.run = ""; now.chat = "";
    show("room");
    history.replaceState(null, "", "#room");
    const turn = room.turn = Date.now();
    $("room-leaves").textContent = "Checking who is signed in…";
    await act(async () => {
      const got = await api("GET", "/api/rooms");
      if (turn !== room.turn) return;
      take(got);
      const id = room.working?.room || (room.rooms.some((item) => item.id === room.id) ? room.id : room.rooms[0]?.id);
      if (id) await load(id); else await create();
    });
  }

  async function add(files) {
    const id = room.id, problems = [];
    wrong("");
    for (const item of files) {
      room.adding = item.name;
      drawSide();
      try {
        if (item.size > MOST_BYTES) throw new Error(`${item.name} is too big. The limit is 50 MB.`);
        const got = await api("POST", `/api/rooms/${id}/documents?after=${room.messages.length}&name=${encodeURIComponent(item.name)}`, item);
        if (room.id === id) take(got);
      } catch (error) { problems.push(error.message); }
    }
    room.adding = "";
    drawSide();
    wrong(problems.join(" "));
  }

  function grow() { const box = $("room-text"); box.style.height = "auto"; box.style.height = `${box.scrollHeight + 2}px`; }

  return {
    // Only the owner has the room. The server refuses everyone else whatever the page shows.
    offer(allowed) {
      room.can = allowed;
      $("open-room").hidden = !allowed;
      if (allowed && room.wanted) open();
      room.wanted = false;
    },
    close() {
      if (!room.turn) return;
      room.turn = 0;
      clearTimeout(room.timer);
      history.replaceState(null, "", location.pathname);
    },
    wire() {
      $("room-rounds").append(...["1 round", "2 rounds", "3 rounds"].map((text, index) => el("option", { value: String(index + 1), text })));
      $("open-room").addEventListener("click", open);
      window.addEventListener("hashchange", () => { if (room.can && location.hash === "#room" && !room.turn) open(); });
      $("room-back").addEventListener("click", () => { show("list"); loadChats(); });
      $("room-new").addEventListener("click", () => act(create));
      $("room-pick").addEventListener("change", (event) => act(() => load(event.target.value)));
      $("room-add").addEventListener("click", () => $("room-files").click());
      $("room-files").addEventListener("change", (event) => { add([...event.target.files]); event.target.value = ""; });
      $("room-text").addEventListener("input", grow);
      $("room-text").addEventListener("focus", () => { $("room-more").open = false; });
      $("room-text").addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing && window.matchMedia("(pointer: fine)").matches) { event.preventDefault(); $("room-form").requestSubmit(); }
      });
      $("room-stop").addEventListener("click", () => act(() => api("POST", "/api/rooms/stop")));
      $("room-form").addEventListener("submit", (event) => {
        event.preventDefault();
        if (room.working || $("room-send").disabled) return;
        if (room.adding) { wrong("Still reading your document. Send again in a moment."); return; }
        $("room-send").disabled = true;  // one tap, one message: each one uses the plans
        act(async () => {
          const text = $("room-text").value.trim(), before = room.messages.length;
          try { take(await api("POST", `/api/rooms/${room.id}/messages?after=${before}`, { text, seats: picked().map((seat) => seat.id), rounds: Number($("room-rounds").value) })); }
          catch (error) {
            // The line can drop after the message arrived. Look before it is sent twice.
            if (!error.away) throw error;
            take(await api("GET", `/api/rooms/${room.id}?after=${before}`));
            if (!room.messages.slice(before).some((message) => !message.seat && message.text === text)) throw error;
          }
          $("room-text").value = "";
          grow(); drawMessages(true); follow();
        }).finally(() => { $("room-send").disabled = false; });
      });
      document.addEventListener("visibilitychange", () => { if (!document.hidden) follow(); });
    },
  };
})();
