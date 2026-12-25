"use strict";
// Talking out loud on the phone page (door.js). Press the microphone once and just talk: what you
// say goes to the computer when you pause, the answer is spoken, and then it listens again.
//
// The microphone is off while the answer is worked out and spoken. On an iPhone every sound is
// turned down while a page holds the microphone, so letting go of it keeps the voice loud, and
// nothing is heard that wasn't meant for her. Nothing recorded is kept.

const DoorTalk = (() => {
  const MIC = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
  const LONGEST_MS = 60000;  // the server takes about a minute and a half
  const PAUSE_MS = 1000;
  const PIECE = 380;
  const state = { on: false, phase: "off", can: { hear: false, speak: false }, aloud: false, token: 0, turn: 0, talk: null, stream: null, mic: null, detector: null, out: null, source: null, meter: null, done: null, sounding: false, lock: null };

  const says = { opening: "Starting the microphone…", listening: "Listening. Just talk.", hearing: "I hear you…", thinking: "Thinking…", speaking: "Speaking" };

  function phase(next) {
    const box = $("messages"), low = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    state.phase = next;
    $("talk-bar").hidden = !state.on;
    document.body.classList.toggle("talking", state.on);
    $("talk-says").textContent = says[next] || "";
    $("talk").hidden = state.on || !state.can.hear;
    $("talk-act").hidden = !["hearing", "speaking"].includes(next);
    $("talk-act").textContent = next === "hearing" ? "Send now" : "Cut in";
    if (low) box.scrollTop = box.scrollHeight;  // the bar takes a line from the chat
  }

  // iPhone: which kind of sound this page makes. "playback" is also heard with the ring switch off.
  function session(type) { try { if (navigator.audioSession) navigator.audioSession.type = type; } catch (error) { /* older phones */ } }

  // Must run inside a tap the first time: a page may not make sound before that.
  function openSound() {
    if (!state.out) state.out = new AudioContext();
    if (state.out.state !== "running") state.out.resume().catch(() => {});
  }

  // ---- hearing ---------------------------------------------------------------------------
  async function start() {
    if (state.on) return;
    quiet();
    state.on = true;
    state.turn += 1;
    openSound();
    api("POST", "/api/talk").catch(() => {});  // loads speech now, so the first words aren't slow
    navigator.wakeLock?.request("screen").then((lock) => { if (state.on) state.lock = lock; else lock.release(); }).catch(() => {});
    if (now.run) { phase("thinking"); return; }  // an answer is being written: listen after it
    await listen();
  }

  async function listen() {
    const turn = state.turn;
    phase("opening");
    session("play-and-record");
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia(MIC); }
    catch (error) {
      if (turn !== state.turn) return;
      end();
      problem("The microphone isn't allowed for this page. On an iPhone: tap the menu beside the address, then Website Settings, then Microphone, Allow. Then press the microphone again.");
      return;
    }
    if (!state.on || turn !== state.turn) { stream.getTracks().forEach((track) => track.stop()); return; }
    closeMic();
    state.stream = stream;
    state.mic = new AudioContext();
    state.mic.resume().catch(() => {});
    state.detector ||= new SpeechDetector({ pauseMs: PAUSE_MS, maxMs: LONGEST_MS });
    state.detector.reset();
    const rate = state.mic.sampleRate, node = state.mic.createScriptProcessor(2048, 1, 1);
    const from = Date.now() + 200;  // the click of the microphone opening isn't talk
    node.onaudioprocess = (event) => {
      if (turn !== state.turn || state.stream !== stream || Date.now() < from) return;
      const heard = state.detector.push(new Float32Array(event.inputBuffer.getChannelData(0)), rate);
      if (heard?.event === "start") phase("hearing");
      else if (heard?.event === "end") take(heard.frames, heard.speechMs, rate);
      else if (state.phase === "hearing" && !state.detector.speaking) phase("listening");  // only a noise
    };
    state.mic.createMediaStreamSource(stream).connect(node);
    node.connect(state.mic.destination);
    // Another app or a call took the microphone.
    stream.getTracks()[0].addEventListener("ended", () => { if (state.stream === stream) end(); });
    phase("listening");
  }

  function closeMic() {
    state.stream?.getTracks().forEach((track) => track.stop());
    state.mic?.close().catch(() => {});
    state.stream = state.mic = null;
    session("playback");
  }

  function sendNow() {
    const { detector, mic } = state;
    if (!detector?.speaking || !mic) return;
    const frames = detector.frames.slice(), ms = detector.speechMs, rate = mic.sampleRate;
    detector.reset();
    take(frames, ms, rate);
  }

  async function take(frames, speechMs, rate) {
    const turn = state.turn;
    closeMic();
    phase("thinking");
    let text = "";
    try { text = (await sound(`/api/chats/${await thisChat()}/hear`, new Blob([AssistCore.encodeWav(AssistCore.downsample(frames, rate))], { type: "audio/wav" }))).text; }
    catch (error) {
      if (turn !== state.turn) return;
      problem(error.message);
      end();  // it would only fail again: the person presses the microphone when it is sorted out
      return;
    }
    if (turn !== state.turn) return;
    if (likelyNoise(text, speechMs)) { listen(); return; }
    if (isStopPhrase(text)) { end(); return; }
    say(text, false, true);
  }

  // A request whose body or answer is sound. JSON answers come back as data, sound as bytes.
  async function sound(path, body) {
    const wav = body instanceof Blob;
    let response;
    try { response = await fetch(path, { method: "POST", headers: { "Content-Type": wav ? "audio/wav" : "application/json" }, body: wav ? body : JSON.stringify(body) }); }
    catch (error) { throw new Error(`Can't reach ${name()}. Check that Tailscale is on and that the computer is awake.`); }
    if (response.status === 401) { window.start(); throw new Error("Sign in again."); }
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || `${name()} isn't answering (${response.status}).`);
    if (response.status === 204) return null;
    if ((response.headers.get("Content-Type") || "").includes("json")) return response.json();
    return { bytes: await response.arrayBuffer(), move: response.headers.get("X-Move") || "" };
  }

  // ---- speaking --------------------------------------------------------------------------
  // Whole sentences, in pieces the server takes. It cleans them for speaking.
  function pieces(text) {
    const out = [];
    for (let rest = text.trim(); rest; ) {
      if (rest.length <= PIECE) { out.push(rest); break; }
      const part = rest.slice(0, PIECE);
      const cut = Math.max(part.lastIndexOf(". "), part.lastIndexOf("? "), part.lastIndexOf("! "), part.lastIndexOf("\n")) + 1 || part.lastIndexOf(" ") || PIECE;
      out.push(rest.slice(0, cut).trim());
      rest = rest.slice(cut).trim();
    }
    return out.filter(Boolean);
  }

  async function play({ bytes, move }) {
    const token = state.token, out = state.out;
    if (out.state !== "running") await Promise.race([out.resume().catch(() => {}), new Promise((resolve) => setTimeout(resolve, 1000))]);
    if (out.state !== "running" || token !== state.token) return;
    const buffer = await out.decodeAudioData(bytes);
    if (token !== state.token) return;
    if (state.on) phase("speaking");
    await new Promise((resolve) => {
      const source = out.createBufferSource();
      source.buffer = buffer;
      state.meter ||= Object.assign(out.createAnalyser(), { fftSize: 1024 });
      source.connect(state.meter);
      state.meter.connect(out.destination);
      source.onended = resolve;
      state.source = source; state.done = resolve;
      source.start();
      const began = out.currentTime;
      SamMoves.follow(move, () => (state.source === source ? out.currentTime - began : null), DoorLook.move);
      state.sounding = true;
    });
    state.source = state.done = null;
  }

  // How loud the voice is right now, 0 when nothing is being said.
  const wave = new Uint8Array(1024);
  function loudness() {
    if (!state.source || !state.meter) return 0;
    state.meter.getByteTimeDomainData(wave);
    let sum = 0;
    for (const value of wave) sum += (value - 128) ** 2;
    return Math.sqrt(sum / wave.length) / 128;
  }

  // Code is for reading, not for hearing. The part before it stays the same as more is written.
  const spoken = (text) => String(text || "").replace(/```[\s\S]*?(```|$)/g, "\n");

  // What says one answer out loud, or null when it is to be read only.
  function voice(asked) {
    quiet();
    if (state.on) {  // also when something is typed while it listens
      asked = true;
      state.turn += 1;
      closeMic();
      phase("thinking");
    }
    if (!state.can.speak || !(asked || state.aloud)) return asked ? { hear() {}, finish: again } : null;
    const chat = now.chat, token = state.token, turn = state.turn;
    const live = () => token === state.token;
    const talk = state.talk = new AssistCore.Talk({ chunk: pieces, make: (piece) => sound(`/api/chats/${chat}/speak`, { text: piece }), play, live });
    talk.done.catch((error) => { if (live()) problem(`${error.message}`); });
    let draft = "", said = 0;
    return {
      hear(event) {
        if (!live()) return;
        if (event.type === "draft") {
          draft = spoken(event.text);
          const [words, end] = AssistCore.nextWords(draft, said, takeSentences);
          if (words) { talk.add(words); said = end; }
        } else if (event.type === "draft_cleared") { draft = ""; said = 0; }
        else if (event.type === "approval_needed") talk.add("I need your OK for a step. It's on the screen.");
        else if (event.type === "error") talk.add("Sorry, that didn't work. The reason is on the screen.");
        else if (event.type === "final") {
          const whole = spoken(event.text);
          talk.add(whole.startsWith(draft.slice(0, said)) ? whole.slice(said) : draft.slice(said));
        }
      },
      async finish() {
        await talk.end().catch(() => {});
        if (state.talk === talk) { state.talk = null; state.sounding = false; }
        if (turn === state.turn) again();
      },
    };
  }

  // Stop speaking. The conversation, if there is one, goes on.
  function quiet() {
    state.token += 1;
    const { talk, source, done } = state;
    state.talk = state.source = state.done = null;
    state.sounding = false;
    try { source?.stop(); } catch (error) { /* already over */ }
    done?.();
    talk?.nudge();
  }

  // After an answer: listen again, unless another one is already on its way.
  function again() { if (state.on && !now.run && now.mode !== "thinking" && !state.stream) listen(); }

  function end() {
    quiet();
    state.turn += 1;
    state.on = false;
    closeMic();
    state.lock?.release().catch(() => {});
    state.lock = null;
    phase("off");
  }

  async function act() {
    if (state.phase === "hearing") { sendNow(); return; }
    const run = now.run;
    quiet();
    if (run) { phase("thinking"); try { await api("POST", `/api/runs/${run}/stop`); } catch (error) { problem(error.message); } }
  }

  function readAloud(on) {
    state.aloud = on;
    $("aloud").setAttribute("aria-pressed", String(on));
    try { localStorage.setItem("aloud", on ? "1" : ""); } catch (error) { /* private window */ }
  }

  return {
    wire() {
      $("talk").addEventListener("click", start);
      $("talk-end").addEventListener("click", end);
      $("talk-act").addEventListener("click", act);
      $("aloud").addEventListener("click", () => { openSound(); readAloud(!state.aloud); if (!state.aloud && !state.on) quiet(); });
      // A page may only make sound after a tap: sending a message is one.
      $("composer").addEventListener("submit", () => { if (state.aloud) openSound(); }, true);
      // Locked or behind another app: never keep listening there.
      document.addEventListener("visibilitychange", () => { if (document.hidden) end(); });
      window.addEventListener("pagehide", end);
    },
    // can: what the server says this person may use.
    offer(can) {
      state.can = { hear: Boolean(can?.hear && navigator.mediaDevices?.getUserMedia), speak: Boolean(can?.speak) };
      $("aloud").hidden = !state.can.speak;
      let kept = "";
      try { kept = localStorage.getItem("aloud") || ""; } catch (error) { /* private window */ }
      readAloud(Boolean(kept) && state.can.speak);
      phase("off");
    },
    mode() { return state.sounding ? "speaking" : ["listening", "hearing"].includes(state.phase) ? "listening" : ""; },
    voice, quiet, again, end, loudness,
  };
})();
