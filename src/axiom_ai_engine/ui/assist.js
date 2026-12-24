"use strict";
// Assist mode: a small window beside your work. It listens for her name, sends what you
// ask, shows each step she takes, and holds the Allow card for risky ones. Allowing is
// always a click here, never a word: a voice in the room can stop her but can't say yes.
(() => {
  const TOKEN = document.querySelector('meta[name="axiom-token"]').content;
  const $ = (id) => document.getElementById(id);
  const FOLLOW_UP_MS = 20000;  // how long after her answer you can go on without her name
  const app = {
    settings: {}, chat: null, run: null, next: "", folded: false, locked: false, followUntil: 0,
    phase: "", asks: new Set(), listening: false, mic: null, detector: null, hearing: false, loud: 0,
    ignoreUntil: 0, speakToken: 0, audio: null, doneSpeaking: null, talk: null, playingSince: 0, busyHearing: false,
  };

  class Refused extends Error { constructor(message, status) { super(message); this.status = status; } }

  async function call(method, path, body, extra = {}) {
    const response = await fetch(path, { method, headers: { "X-Axiom-Token": TOKEN, ...(body && !extra.raw ? { "Content-Type": "application/json" } : {}), ...(extra.headers || {}) }, body: extra.raw ? body : body ? JSON.stringify(body) : undefined });
    if (response.ok) return extra.blob ? response.blob() : response.json();
    const payload = await response.json().catch(() => ({}));
    if (response.status === 423) setLocked(true);
    throw new Refused(payload.error || `Request failed (${response.status})`, response.status);
  }

  // Folded, she herself stands above this bar and her words float under her (overlay.py).
  // Said again now and then, so she goes when this window does.
  const her = { shown: false, text: "", sent: null, busy: false };
  async function tellHer() {
    if (her.busy || app.locked) return;
    her.busy = true;
    try {
      const on = app.folded, text = her.text;
      // Only new words: said again, they would cover the step she is on.
      const fresh = her.sent !== `${on} ${text}`;
      const { shown } = await call("POST", "/api/assist/her", fresh ? { on, text } : { on }, { headers: { "X-Axiom-Background": "1" } });
      const changed = her.shown !== shown;
      her.shown = shown; her.sent = `${on} ${text}`;
      document.body.classList.toggle("with-her", shown);
      if (changed) show();
    } catch (error) { her.shown = false; document.body.classList.remove("with-her"); }
    her.busy = false;
  }
  setInterval(() => { if (app.folded && !app.locked) tellHer(); }, 8000);
  setInterval(() => { if (her.sent !== null && her.sent !== `${app.folded} ${her.text}`) tellHer(); }, 150);
  function float(text) { her.text = text; clearTimeout(her.timer); }
  const floatAway = () => { clearTimeout(her.timer); her.timer = setTimeout(() => { her.text = ""; }, Math.max(FOLLOW_UP_MS, her.text.length * 90)); };

  function line(kind, text) {
    if (kind === "a-error" || kind === "a-hint") { float(text); floatAway(); }
    $("a-empty")?.remove();
    const node = document.createElement("p");
    node.className = kind;
    node.textContent = text;
    $("a-log").append(node);
    while ($("a-log").children.length > 200) $("a-log").firstChild.remove();
    $("a-log").scrollTop = $("a-log").scrollHeight;
    return node;
  }

  const name = () => (app.settings.assistant_name || "Sam").trim();

  // ---- what she is doing, in one line -----------------------------------------------
  function show(detail = "") {
    const speaking = Boolean(app.doneSpeaking);
    const phase = app.locked ? "off" : app.asks.size ? "asking" : speaking ? "speaking" : app.run ? "working" : app.busyHearing || app.hearing ? "hearing" : app.listening ? "listening" : "off";
    app.phase = phase;
    document.body.dataset.phase = phase;
    const ready = Date.now() < app.followUntil || app.settings.assist_need_name === false ? "Listening" : `Say “${name()}, …”`;
    const words = { asking: "Needs your OK", speaking: "Speaking…", working: "Working…", hearing: "Hearing you…", listening: ready, off: app.locked ? "Locked" : "Not listening" };
    $("a-status").textContent = detail && phase === "working" ? detail : words[phase];
    $("a-input").placeholder = her.shown ? words[phase] : "Or type here";
    $("a-stop").hidden = !(app.run || app.talk);
    $("a-send").hidden = !$("a-stop").hidden;
    $("a-mic").setAttribute("aria-pressed", String(app.listening));
  }

  function setLocked(locked) {
    if (locked === app.locked) return;
    app.locked = locked;
    document.body.classList.toggle("is-locked", locked);
    $("a-locked").hidden = !locked;
    if (locked) { stopListening(); hush(); $("a-asks").replaceChildren(); app.asks.clear(); $("a-log").replaceChildren(); app.chat = null; if (app.folded) fold(false); }
    show();
  }

  // ---- one request ------------------------------------------------------------------
  async function ensureChat() {
    if (app.chat) return app.chat;
    app.chat = (await call("POST", "/api/conversations", {})).id;
    call("POST", `/api/conversations/${app.chat}`, { section: "Assist" }).catch(() => {});
    return app.chat;
  }

  async function post(text, spoken) {
    const chat = await ensureChat();
    const body = { text, voice: spoken, assist: true };
    try { return await call("POST", `/api/conversations/${chat}/messages`, body); }
    catch (error) {
      if (error.status !== 409 || !/start the engine/i.test(error.message)) throw error;
      show("Starting the model…");
      await call("POST", "/api/engine/start", {});
      for (let i = 0; i < 120; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        const { engine } = await call("GET", "/api/state");
        if (engine.state === "ready") return call("POST", `/api/conversations/${chat}/messages`, body);
        if (engine.state === "error") throw new Error(engine.error || "The model could not start.");
      }
      throw new Error("The model took too long to start.");
    }
  }

  async function ask(text, spoken = false) {
    if (app.locked) return;
    if (app.run) { app.next = text; line("a-hint", `Next: ${text}`); return; }
    hush();
    line("a-you", text);
    float("");
    app.run = "starting";
    show("Thinking…");
    let final = "", draft = "", said = 0;
    // She starts talking while the rest of the answer is still being written.
    const aloud = spoken || Boolean(app.settings.voice_speak_replies);
    const token = app.speakToken;  // stopping her (or talking over her) silences this whole answer
    const tell = (words) => { if (aloud && words.trim() && token === app.speakToken) talk().add(words); };
    try {
      const { run_id } = await post(text, spoken);
      if (app.run === "stopped") call("POST", `/api/runs/${run_id}/stop`).catch(() => {});
      app.run = run_id;
      let after = 0;
      for (;;) {
        const result = await call("GET", `/api/runs/${run_id}/events?after=${after}&wait=20`);
        for (const event of result.events) {
          after = event.seq;
          if (event.type === "final") final = event.text;
          else if (event.type === "draft_cleared") { draft = ""; said = 0; }
          else if (event.type === "draft") {
            draft = event.text;
            float(draft);
            const [words, upTo] = AssistCore.nextWords(draft, said, takeSentences);
            said = upTo;
            tell(words);
          }
          handle(event, run_id);
        }
        if (result.done && !result.events.length) break;
      }
      if (final) { line("a-sam", final); float(final); }
    } catch (error) {
      if (error.status !== 423) line("a-error", error.message);
      final = "";
    }
    app.run = null;
    app.asks.clear();
    $("a-asks").replaceChildren();
    show();
    if (final) tell(draft ? draft.slice(said) : final);
    if (app.talk) await app.talk.end();
    floatAway();
    app.followUntil = Date.now() + FOLLOW_UP_MS;
    setTimeout(show, FOLLOW_UP_MS + 100);
    show();
    const next = app.next;
    app.next = "";
    if (next) ask(next, spoken);
  }

  function handle(event, run) {
    if (event.type === "thinking") show("Thinking…");
    else if (event.type === "step") {
      line(event.ok ? "a-step" : "a-step bad", event.summary + (event.warning ? ` (${event.warning})` : ""));
      show(event.summary);
    } else if (event.type === "error") line("a-error", event.text);
    else if (event.type === "approval_needed") askCard(event, run);
    else if (event.type === "approval_answered") { app.asks.delete(event.approval_id); document.getElementById(`ask-${event.approval_id}`)?.remove(); if (app.openedToAsk && !app.asks.size) { app.openedToAsk = false; fold(true); } show(); }
  }

  function askCard(event, run) {
    if (app.folded) { fold(false); app.openedToAsk = true; }  // the Allow button is always in this window
    const card = document.createElement("section");
    card.className = "a-ask"; card.id = `ask-${event.approval_id}`;
    const title = document.createElement("h2"); title.textContent = `OK for ${name()} to do this?`;
    const what = document.createElement("p"); what.textContent = event.request_kind === "command" ? `Run in ${event.folder}:\n${event.command}` : event.command;
    const buttons = document.createElement("div");
    const button = (label, decision, kind) => {
      const node = document.createElement("button");
      node.type = "button"; node.textContent = label; node.className = kind;
      node.addEventListener("click", async () => {
        for (const other of buttons.children) other.disabled = true;
        try { await call("POST", `/api/runs/${run}/approvals/${event.approval_id}`, { decision }); }
        catch (error) { line("a-error", error.message); }
      });
      return node;
    };
    const toClaude = event.request_kind === "claude";  // the exact words that would leave this computer
    if (toClaude) title.textContent = "Send this to Claude?";
    buttons.append(button(toClaude ? "Don't send" : "Don't", "deny", ""), button(toClaude ? "Send to Claude" : "Allow", "allow", "primary"));
    card.append(title, what, buttons);
    $("a-asks").append(card);
    app.asks.add(event.approval_id);
    show();
    say(`${name()} needs your OK.`);
  }

  function stop() {
    app.next = "";
    hush();
    if (app.run === "starting") app.run = "stopped";
    else if (app.run && app.run !== "stopped") call("POST", `/api/runs/${app.run}/stop`).catch(() => {});
    show("Stopping…");
  }

  // ---- her voice --------------------------------------------------------------------
  function hush() {
    app.speakToken += 1;
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    if (app.audio) { app.audio.pause(); URL.revokeObjectURL(app.audio.src); app.audio = null; }
    app.doneSpeaking?.();
    app.doneSpeaking = null;
    app.over?.end();
    app.talk?.nudge();
    app.talk = null;
  }

  // What she is saying now, or a new start.
  function talk() {
    if (app.talk && !app.talk.ended) return app.talk;
    const token = app.speakToken;
    const live = () => token === app.speakToken;
    const mode = app.settings.voice_tts;
    const chunk = async (text) => (mode === "off" ? [] : (await call("POST", "/api/voice/script", { text })).chunks);
    const make = (piece) => (mode === "system" ? piece : call("POST", "/api/voice/speak", { text: piece }, { blob: true }));
    const mine = new AssistCore.Talk({ chunk, make, play: mode === "system" ? playSystem : playSound, live });
    app.talk = mine;
    app.playingSince = 0;
    mine.done = mine.done.catch((error) => { if (live()) line("a-error", `Could not speak: ${error.message}`); }).then(() => { if (app.talk === mine) app.talk = null; show(); });
    return mine;
  }

  async function play(start) {
    const token = app.speakToken;
    if (!app.playingSince) app.playingSince = Date.now();
    await new Promise((resolve) => { app.doneSpeaking = resolve; show(); start(resolve); });
    if (token !== app.speakToken) return;
    // Between pieces she can hear you again, just not the tail of her own voice.
    app.doneSpeaking = null;
    app.ignoreUntil = Date.now() + 300;
    app.detector?.reset();
    show();
  }

  function playSystem(text) {
    // Only voices installed on this computer: "online" ones would send the text out.
    const voices = (window.speechSynthesis?.getVoices() || []).filter((item) => item.localService);
    const chosen = voices.find((item) => item.name === app.settings.voice_system_voice) || voices[0];
    if (!chosen) return Promise.resolve();
    return play((done) => { const words = new SpeechSynthesisUtterance(text); words.voice = chosen; words.rate = Number(app.settings.voice_speed) || 1; words.onend = words.onerror = done; window.speechSynthesis.speak(words); });
  }

  async function playSound(blob) {
    const audio = new Audio(URL.createObjectURL(blob));
    app.audio = audio;
    if (app.mic) app.over?.hers.follow(blob, audio, app.mic.ctx);
    await play((done) => { audio.onended = audio.onerror = done; audio.play().catch(done); });
    if (app.audio === audio) { URL.revokeObjectURL(audio.src); app.audio = null; }
  }

  // Something short beside the answer. During a request the answer goes on after it.
  const say = (text) => { if (!app.listening) return; const now = talk(); now.add(text); if (!app.run) now.end(); };

  // ---- listening --------------------------------------------------------------------
  async function startListening() {
    if (app.listening || app.locked) return;
    const status = await call("GET", "/api/voice/status").catch(() => null);
    if (status && !status.speech_in_ready_to_start) { line("a-hint", "Listening isn't set up on this computer yet (full app, Settings, Voice). You can type."); show(); return; }
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } }); }
    catch (error) { line("a-error", "The microphone is not available. In Windows, open Settings > Privacy & security > Microphone and allow desktop apps."); return; }
    const ctx = new AudioContext();
    const source = ctx.createMediaStreamSource(stream);
    const node = ctx.createScriptProcessor(2048, 1, 1);
    node.onaudioprocess = (event) => onSound(new Float32Array(event.inputBuffer.getChannelData(0)), ctx.sampleRate);
    source.connect(node); node.connect(ctx.destination);
    app.mic = { stream, ctx, source, node };
    const smart = app.settings.voice_smart_turn === true;
    const detector = app.detector = new SpeechDetector({ pauseMs: Math.round((Number(app.settings.voice_conversation_pause) || 0.8) * 1000), checkMs: smart ? TURN_CHECK_MS : 0 });
    app.watch = smart ? new TurnWatch({
      detector,
      judge: (frames) => call("POST", "/api/voice/turn", wavOf(AssistCore.downsample(frames, ctx.sampleRate).slice(-8 * 16000)), WAV),
      hear: (frames) => hearWords(frames, ctx.sampleRate),
      finished: (text, speechMs) => { app.hearing = false; heard(Promise.resolve(text), speechMs); },
      live: () => app.listening && app.detector === detector && !app.busyHearing,
    }) : null;
    app.over = app.settings.voice_smart_talkover === true && app.settings.voice_barge_in !== false ? new TalkOver({
      rate: ctx.sampleRate, downsample: AssistCore.downsample,
      ask: (sound, start) => call("POST", `/api/voice/talkover${start ? "?start=1" : ""}`, sound, { raw: true, headers: { "Content-Type": "application/octet-stream", "X-Axiom-Background": "1" } }),
      hear: async (frames) => (await call("POST", `/api/voice/transcribe${app.chat ? `?conversation=${app.chat}&aside=1` : ""}`, wavOf(AssistCore.downsample(frames, ctx.sampleRate)), WAV)).text,
      stop: (frames, said) => {
        if (!app.listening || !app.doneSpeaking) return;
        if (said && AssistCore.isStop(said, name())) stop();
        else cutIn(frames, ctx.sampleRate);
      },
    }) : null;
    app.listening = true;
    show();
    ensureChat().then((chat) => call("POST", "/api/voice/warm", { conversation_id: chat, assist: true })).then((status) => {
      if (!status || app.detector !== detector) return;
      if (status.turn_error) {
        line("a-hint", `Smart Turn isn't working, so I'll wait the usual pause. ${status.turn_error}`);
        detector.checkMs = 0;
      }
      if (status.talkover_error) {
        line("a-hint", `The talk-over check isn't working, so any loud sound can stop me. ${status.talkover_error}`);
        app.over = null;
      }
    }).catch((error) => { if (error.status !== 423) line("a-error", error.message); });
  }

  function stopListening() {
    if (!app.listening) return;
    app.listening = app.hearing = false;
    app.mic.node.disconnect(); app.mic.source.disconnect();
    app.mic.stream.getTracks().forEach((track) => track.stop());
    app.mic.ctx.close().catch(() => {});
    app.mic = app.detector = app.watch = app.over = null;
    show();
  }

  function onSound(frame, rate) {
    if (!app.listening || Date.now() < app.ignoreUntil) return;
    if (app.doneSpeaking) {
      // Talking over her stops her, when that setting is on.
      if (app.settings.voice_barge_in === false) return;
      if (app.over && app.audio && !app.audio.paused) {
        if (app.overSince !== app.playingSince) { app.overSince = app.playingSince; app.over.begin(); }
        if (app.over.working) { app.loud = 0; app.over.push(frame, app.detector.floor); return; }
      }
      if (Date.now() - app.playingSince < 600) return;
      app.loud = SpeechDetector.rms(frame) > SpeechDetector.overHer(app.detector.floor) ? app.loud + 1 : 0;
      if (app.loud >= 6) cutIn([frame], rate);
      return;
    }
    listenTo(frame, rate);
  }

  // You talked over her: stop, and go on from what you have said so far.
  function cutIn(frames, rate) {
    app.loud = 0;
    hush();
    app.detector.reset();
    app.followUntil = Date.now() + FOLLOW_UP_MS;
    for (const frame of frames) listenTo(frame, rate);
  }

  function listenTo(frame, rate) {
    const result = app.detector.push(frame, rate);
    if (!result) return;
    if (result.event === "pause") { app.watch?.paused(result); return; }
    app.hearing = result.event === "start";
    show();
    if (result.event === "end") heard(app.watch?.words(result.pauseId) || (app.busyHearing ? null : hearWords(result.frames, rate)), result.speechMs);
  }

  const WAV = { raw: true, headers: { "Content-Type": "audio/wav", "X-Axiom-Background": "1" } };
  const wavOf = (samples) => new Blob([AssistCore.encodeWav(samples)], { type: "audio/wav" });
  const hearWords = async (frames, rate) =>
    (await call("POST", `/api/voice/transcribe${app.chat ? `?conversation=${app.chat}` : ""}`, wavOf(AssistCore.downsample(frames, rate)), WAV)).text;

  async function heard(words, speechMs) {
    if (app.busyHearing) return;  // one at a time
    // Decided when you started talking, not when the words arrive.
    const startedAt = Date.now() - speechMs - 1500;
    app.busyHearing = true;
    show();
    let text = "";
    try {
      text = await words;
    } catch (error) { if (error.status !== 423) { line("a-error", error.message); stopListening(); } }
    app.busyHearing = false;
    show();
    if (!text || likelyNoise(text, speechMs)) return;
    if (AssistCore.isStop(text, name())) { if (app.run || app.talk) stop(); return; }
    // While she works, only her name counts, so talk in the room can't pile up jobs.
    if (AssistCore.addressed(text, { name: name(), needName: app.run ? true : app.settings.assist_need_name !== false, followUntil: app.run ? 0 : app.followUntil, now: startedAt })) ask(text, true);
  }

  // ---- the window -------------------------------------------------------------------
  const shell = () => window.pywebview?.api;
  function fold(folded) {
    app.folded = folded;
    app.openedToAsk = false;
    document.body.classList.toggle("folded", folded);
    $("a-fold").setAttribute("aria-expanded", String(!folded));
    $("a-fold").title = folded ? "Open" : "Fold to a small bar";
    $("a-fold").setAttribute("aria-label", folded ? "Open" : "Fold");
    shell()?.assist_layout?.(app.settings.assist_side || "right", folded);
  }
  async function leave() { stop(); stopListening(); app.folded = false; await tellHer(); if (shell()?.close_assist) await shell().close_assist(); else window.close(); }

  function fillSettings() {
    for (const input of document.querySelectorAll('[name="side"]')) input.checked = input.value === app.settings.assist_side;
    for (const input of document.querySelectorAll('[name="autonomy"]')) input.checked = input.value === app.settings.assist_autonomy;
    $("a-need-name").checked = app.settings.assist_need_name !== false;
    $("a-show").checked = app.settings.assist_show !== false;
    $("a-show-her").checked = app.settings.assist_show_her !== false;
    $("a-blocked").value = app.settings.assist_blocked || "";
    $("a-risky").value = app.settings.assist_risky_sites || "";
    $("a-own").value = app.settings.assist_own_site || "";
    $("a-settings-error").textContent = "";
  }
  function openSettings(open) { $("a-settings").hidden = !open; $("a-gear").setAttribute("aria-expanded", String(open)); if (open) { if (app.folded) fold(false); fillSettings(); } }

  async function save() {
    try {
      app.settings = await call("POST", "/api/settings", {
        assist_side: document.querySelector('[name="side"]:checked').value, assist_autonomy: document.querySelector('[name="autonomy"]:checked').value,
        assist_need_name: $("a-need-name").checked, assist_show: $("a-show").checked, assist_show_her: $("a-show-her").checked, assist_blocked: $("a-blocked").value, assist_risky_sites: $("a-risky").value, assist_own_site: $("a-own").value,
      });
      openSettings(false);
      shell()?.assist_layout?.(app.settings.assist_side, app.folded);
      tellHer();
      show();
    } catch (error) { $("a-settings-error").textContent = error.message; }
  }

  async function start() {
    const state = await call("GET", "/api/state");
    app.settings = state.settings;
    $("a-name").textContent = name();
    for (const node of document.querySelectorAll("[data-name]")) node.textContent = name();
    call("GET", "/api/avatar").then(({ picture }) => { if (picture) $("a-face").src = picture; }).catch(() => {});
    if (state.guard?.locked) { setLocked(true); return; }
    setLocked(false);
    const status = await call("GET", "/api/assist");
    if (!status.available) line("a-error", status.problem);
    show();
    // She stands on the screen when there are clips of her; otherwise this panel is all there is.
    if (app.settings.assist_show !== false && app.settings.assist_show_her !== false && (await call("POST", "/api/assist/her", { on: true }).catch(() => ({}))).shown) { fold(true); await tellHer(); show(); }
    await startListening();
  }

  $("a-form").addEventListener("submit", (event) => { event.preventDefault(); const text = $("a-input").value.trim(); if (!text) return; $("a-input").value = ""; if (AssistCore.isStop(text, name())) stop(); else ask(text); });
  $("a-stop").addEventListener("click", stop);
  $("a-mic").addEventListener("click", () => (app.listening ? stopListening() : startListening()));
  $("a-fold").addEventListener("click", () => { openSettings(false); fold(!app.folded); });
  $("a-gear").addEventListener("click", () => openSettings($("a-settings").hidden));
  $("a-save").addEventListener("click", save);
  $("a-close").addEventListener("click", leave);
  $("a-open").addEventListener("click", leave);
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") { if (!$("a-settings").hidden) openSettings(false); else stop(); } });
  // Unlocked in the full app since? Pick up again.
  window.addEventListener("focus", () => { if (app.locked) call("GET", "/api/guard").then((guard) => { if (!guard.locked) start(); }).catch(() => {}); });
  start().catch((error) => line("a-error", error.message));
})();
