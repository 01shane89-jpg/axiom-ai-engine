"use strict";
// The room for one reel, in a frame on the owner's own website (reel.py). The page around it
// can't read anything here. It only hands over the reel's text when asked, and only the site
// named in Settings is listened to. Everything the models write is set with textContent.

(() => {
  const $ = (id) => document.getElementById(id);
  const SITE = document.documentElement.dataset.site, CHECK_MS = 2000, HAND_OVER_MS = 10000, ASK_AGAIN_MS = 500, MOST_MISSES = 20;
  const state = { reel: null, seats: [], messages: [], answering: "", busy: false, skip: new Set(), waiting: [], timer: 0, popup: null };

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "text") node.textContent = value; else if (key === "class") node.className = value; else node.setAttribute(key, value);
    }
    node.append(...children.filter(Boolean));
    return node;
  }

  async function api(method, path, body) {
    let response;
    try { response = await fetch(path, method === "GET" ? {} : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) }); }
    catch (error) { throw Object.assign(new Error("Can't reach the computer. Check that Tailscale is on and that it is awake."), { away: true }); }
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) { connect(); throw new Error(""); }
    if (!response.ok) throw Object.assign(new Error(data.error || `The computer isn't answering (${response.status}).`), { away: response.status >= 502 });
    return data;
  }

  // ---- the page around this one --------------------------------------------------------------
  const want = () => window.parent.postMessage({ type: "sam-reel-want" }, SITE);
  // This page can be ready before the site's own script is listening, so it asks until it is heard.
  function handOver() {
    return new Promise((done, fail) => {
      const again = setInterval(want, ASK_AGAIN_MS);
      const timer = setTimeout(() => { clearInterval(again); state.waiting = state.waiting.filter((item) => item !== take); fail(new Error("The reel page didn't hand over the script. Reload it and try again.")); }, HAND_OVER_MS);
      const take = (reel) => { clearTimeout(timer); clearInterval(again); done(reel); };
      state.waiting.push(take);
      want();
    });
  }
  // The site starts its "not reachable" clock when this frame has loaded, so it hears once more after that.
  window.addEventListener("load", () => setTimeout(want, 3 * ASK_AGAIN_MS));

  window.addEventListener("message", (event) => {
    const data = event.data || {};
    if (event.source === window.parent && event.origin === SITE && data.type === "sam-reel" && typeof data.id === "string" && Array.isArray(data.documents)) {
      const reel = { id: data.id.toLowerCase(), title: String(data.title || ""), documents: data.documents.map((item) => ({ name: String(item?.name || ""), text: String(item?.text || "") })) };
      const waiting = state.waiting;
      state.waiting = [];
      waiting.forEach((take) => take(reel));
    }
    // The window this frame opened on the app's own page (door.js), after the owner pressed Allow there.
    if (state.popup && event.source === state.popup && event.origin === location.origin && data.type === "sam-reel-code") {
      state.popup = null;
      api("POST", "/api/reel/sign-in", { code: data.code }).then(start, (error) => connect(error.message));
    }
  });

  // ---- drawing ---------------------------------------------------------------------------------
  function show(id) { for (const page of ["connect", "talk-page"]) $(page).hidden = page !== id; }
  function connect(text = "") { clearTimeout(state.timer); show("connect"); $("connect-text").textContent = text; $("connect-text").hidden = !text; }

  const can = (seat) => seat.on && !seat.problem;
  const picked = () => state.seats.filter((seat) => can(seat) && !state.skip.has(seat.id));
  const model = (seat) => seat.models?.find((item) => item.id === seat.model);
  const called = (seat) => (seat.model && model(seat)?.name) || seat.name;

  // ``` blocks, **bold** and `code`, built as elements.
  function answer(text) {
    const box = el("div", { class: "answer" });
    String(text).split(/```[a-zA-Z0-9_+-]*\n?/).forEach((part, index) => {
      if (!part.trim()) return;
      if (index % 2) { box.append(el("pre", { text: part.replace(/\n$/, "") })); return; }
      for (const para of part.split(/\n{2,}/).filter((item) => item.trim())) {
        box.append(el("p", {}, ...para.trim().split(/(\*\*[^*]+\*\*|`[^`]+`)/).filter(Boolean).map((piece) =>
          (/^\*\*[^*]+\*\*$/.test(piece) ? el("strong", { text: piece.slice(2, -2) }) : /^`[^`]+`$/.test(piece) ? el("code", { text: piece.slice(1, -1) }) : document.createTextNode(piece)))));
      }
    });
    return box;
  }

  const badge = (who) => el("span", { class: "room-badge", "aria-hidden": "true", text: who === "ChatGPT" ? "G" : who.slice(0, 1).toUpperCase() });

  function drawMessages(force) {
    const box = $("messages"), near = force || box.scrollHeight - box.scrollTop - box.clientHeight < 120;
    box.querySelectorAll(".doing").forEach((old) => old.remove());
    if (box.childElementCount > state.messages.length) box.replaceChildren();
    // Only new ones are added, so a selection isn't lost while the others answer.
    for (const message of state.messages.slice(box.childElementCount)) {
      const who = message.seat ? message.from : "You";
      box.append(el("article", { class: `room-msg${message.seat ? "" : " own"}`, "data-seat": message.seat || "owner" },
        el("p", { class: "room-by" }, badge(who), el("strong", { text: who }), el("span", { text: message.model || "" })),
        message.error ? el("p", { class: "error", text: message.text }) : answer(message.text)));
    }
    const seat = state.seats.find((item) => item.id === state.answering);
    if (seat) box.append(el("p", { class: "doing room-busy", role: "status", "data-seat": seat.id }, badge(seat.name), `${seat.name} is answering…`));
    if (near) box.scrollTop = box.scrollHeight;
  }

  function choice(seat, label, options, value, change) {
    const list = el("select", { "aria-label": `${seat.name} ${label}` }, ...options.map(([id, text]) => el("option", { value: id, text })));
    list.value = value;
    list.disabled = Boolean(state.answering);
    list.addEventListener("change", () => act(async () => take(await api("POST", "/api/reel/model", { reel: state.reel.id, seat: seat.id, ...change(list.value) }), true)));
    return list;
  }

  function drawPicks() {
    const names = picked().map(called);
    $("who").textContent = names.length ? `To ${names.join(" and ")}` : "Pick who answers";
    $("picks").replaceChildren(...state.seats.map((seat) => {
      const box = el("input", { type: "checkbox" });
      box.checked = can(seat) && !state.skip.has(seat.id);
      box.disabled = !can(seat) || Boolean(state.answering);
      box.addEventListener("change", () => { if (box.checked) state.skip.delete(seat.id); else state.skip.add(seat.id); drawPicks(); });
      const row = el("div", { class: "pick" }, el("label", {}, box, seat.name));
      if (!can(seat)) row.append(el("p", { class: "small", text: seat.problem || "Switched off in the room on the computer." }));
      else if (seat.models?.length) {
        row.append(choice(seat, "model", seat.models.map((item) => [item.id, item.name]), seat.model, (value) => ({ model: value, level: seat.level })),
          choice(seat, "thinking level", [["", "Default thinking"], ...(model(seat)?.levels || []).map((id) => [id, seat.levels[id]])], seat.level, (value) => ({ model: seat.model, level: value })));
      }
      return row;
    }));
    $("send").hidden = Boolean(state.answering);
    $("stop").hidden = !state.answering;
  }

  function draw(force) { drawMessages(force); drawPicks(); }

  // ---- talking ---------------------------------------------------------------------------------
  function take(got, settings = false) {
    if (got.reel !== state.reel.id) return;
    state.seats = got.seats; state.answering = got.answering; state.busy = got.busy;
    if (!settings) state.messages = [...state.messages.slice(0, got.count - got.messages.length), ...got.messages];
  }

  async function act(work) {
    $("problem").textContent = "";
    try { await work(); } catch (error) { $("problem").textContent = error.message; }
    if (state.reel) draw();
  }

  const page = (after, check = "") => api("GET", `/api/reel?reel=${encodeURIComponent(state.reel.id)}&after=${after}${check}`);

  function follow(misses = 0) {
    clearTimeout(state.timer);
    if (!state.answering || document.hidden) return;
    state.timer = setTimeout(async () => {
      try { take(await page(state.messages.length)); $("problem").textContent = ""; draw(); follow(); }
      catch (error) { $("problem").textContent = error.message; if (error.away && misses < MOST_MISSES) follow(misses + 1); }
    }, CHECK_MS);
  }

  async function start() {
    $("connect-go").disabled = true;
    try {
      state.reel = await handOver();
      state.messages = [];
      take(await page(0, "&check=1"));
      show("talk-page");
      draw(true); follow();
    } catch (error) { if (error.message) connect(error.message); }
    $("connect-go").disabled = false;
  }

  function grow() { const box = $("words"); box.style.height = "auto"; box.style.height = `${box.scrollHeight + 2}px`; }

  $("connect-go").addEventListener("click", () => { state.popup = window.open("/#reel", "sam-reel", "popup,width=460,height=640"); });
  $("words").addEventListener("input", grow);
  $("words").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("ask").requestSubmit(); } });
  $("stop").addEventListener("click", () => act(() => api("POST", "/api/reel/stop")));
  $("ask").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("words").value.trim();
    if (!text || state.answering || $("send").disabled) return;
    $("send").disabled = true;  // one press, one message: each one uses the plans
    act(async () => {
      const before = state.messages.length, seats = picked().map((seat) => seat.id), reel = await handOver();
      if (reel.id !== state.reel.id) throw new Error("The page changed to another reel. Reload it.");
      try { take(await api("POST", `/api/reel/send?after=${before}`, { reel: reel.id, title: reel.title, documents: reel.documents, text, seats })); }
      catch (error) {
        // The line can drop after the message arrived. Look before it is sent twice.
        if (!error.away) throw error;
        take(await page(before));
        if (!state.messages.slice(before).some((message) => !message.seat && message.text === text)) throw error;
      }
      $("words").value = ""; $("models").open = false;
      grow(); drawMessages(true); follow();
    }).finally(() => { $("send").disabled = false; });
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) follow(); });
  start();
})();
