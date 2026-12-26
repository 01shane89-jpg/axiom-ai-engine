"use strict";
// What the phone shows while the app is closed on the computer (starter.py).

const $ = (id) => document.getElementById(id);
const GIVE_UP_MS = 150000;
let assistant = "Sam", working = false;

function say(title, text, button = "") {
  $("say-title").textContent = title;
  $("say-text").textContent = text;
  $("say-open").textContent = button;
  $("say-open").hidden = !button;
}

// The part after # names what to open (#room), so it is kept.
const goOn = () => (location.search ? location.replace(`/${location.hash}`) : location.reload());
// From the website's reel page this is a tab of its own, and the chat is back in the other one.
const opened = () => (location.pathname === "/reel" ? say(`${assistant} is open`, "Go back to the reel and press Retry.") : goOn());
const pause = (ms) => new Promise((done) => setTimeout(done, ms));
const seen = () => new Promise((done) => {
  // Browsers load pages ahead of time. Only a page someone is looking at may open the app.
  if (document.visibilityState === "visible") { done(); return; }
  document.addEventListener("visibilitychange", function look() {
    if (document.visibilityState === "visible") { document.removeEventListener("visibilitychange", look); done(); }
  });
});

async function appAnswers() {
  try { return (await fetch("/api/me")).ok; } catch (error) { return false; }
}

async function openApp() {
  if (working) return;
  working = true;
  say(`Opening ${assistant}`, location.pathname === "/reel" ? "This takes a few seconds." : "This takes a few seconds. The chat opens here by itself.");
  try {
    const response = await fetch("/api/open", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    // While the app takes over there is no answer, or a 502 or 503: keep looking.
    if (response.status >= 400 && response.status < 500) {
      const { error } = await response.json().catch(() => ({}));
      throw new Error(error || "That didn't work.");
    }
    for (const until = Date.now() + GIVE_UP_MS; Date.now() < until;) {
      await pause(1500);
      if (await appAnswers()) { opened(); return; }
    }
    say(`${assistant} didn't open`, "Look at the computer, or try again.", "Try again");
  } catch (error) {
    say("Not opened", error.message || `Can't reach the computer. Check that Tailscale is on.`, "Try again");
  } finally { working = false; }
}

async function start() {
  let state;
  try {
    const response = await fetch("/api/starter");
    if (response.status === 404) { goOn(); return; }  // the app has opened meanwhile
    if (!response.ok) throw new Error();
    state = await response.json();
  } catch (error) {
    if (await appAnswers()) { goOn(); return; }
    say("Not connected", "Check that Tailscale is on and that the computer is awake.", "Try again");
    return;
  }
  assistant = document.title = state.assistant;
  if (!state.owner) { say(`${assistant} is closed`, `${assistant} isn't open on the computer right now. Try again later.`, "Look again"); return; }
  if (!state.signed_in) { say(`${assistant} is closed`, `Your sign-in has run out. Open ${assistant} on the computer, then sign in here again.`, "Look again"); return; }
  if (location.search === "?closed") { say(`${assistant} is closed`, `${assistant} was closed on the computer.`, `Open ${assistant}`); return; }
  await seen();
  openApp();
}

$("say-open").addEventListener("click", () => ($("say-open").textContent === `Open ${assistant}` ? openApp() : goOn()));
AxiomAvatar.mount($("swarm"), () => (working ? "thinking" : "idle"));
start();
