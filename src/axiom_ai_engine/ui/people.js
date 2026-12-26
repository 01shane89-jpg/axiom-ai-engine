"use strict";
// The Settings card for phones and other people (see door.py). Loaded after app.js.

const doorCard = { sure: "" };

async function doorDo(method, path, body) {
  $("door-error").textContent = "";
  try { doorShow(await api(method, path, body)); return true; }
  catch (error) { $("door-error").textContent = error.message; return false; }
}

function doorShow(status) {
  if (document.activeElement !== $("door-address")) $("door-address").value = status.address;
  if (document.activeElement !== $("door-site")) $("door-site").value = status.site;
  $("door-switch").textContent = status.on ? "Turn off" : "Turn on";
  $("door-switch").dataset.on = status.on ? "1" : "";
  $("door-status").textContent = status.problem || (status.on ? `On. Open https://${status.address} on a device signed in to Tailscale.` : "Off. Nothing outside this computer can reach Sam.");
  $("door-code").hidden = !status.code;
  if (status.code) $("door-code").textContent = `One-time code: ${status.code}  (works once, for 3 days; it isn't shown again)`;
  $("door-people").replaceChildren(...status.people.map((person) => {
    const state = person.joined ? `${person.sessions} signed in` : person.code_waiting ? "Has a code, hasn't used it yet" : "Needs a new code";
    const button = (key, text, sure, act) => el("button", { type: "button", class: "ghost", text: doorCard.sure === key ? sure : text, onclick: () => {
      if (doorCard.sure === key) { doorCard.sure = ""; act(); } else { doorCard.sure = key; doorShow({ ...status, code: "" }); }
    } });
    return el("li", {}, el("div", { class: "grow" }, el("strong", { text: person.name }), el("span", { class: "hint", text: ` ${person.role === "owner" ? "You: your chats and approvals" : "Own chats only"} · ${person.login} · ${state}` })),
      button(`${person.id}-code`, "New code", "Sign out everywhere and make a code?", () => doorDo("POST", `/api/door/people/${person.id}/code`)),
      button(`${person.id}-remove`, "Remove", "Really remove?", () => doorDo("DELETE", `/api/door/people/${person.id}`)));
  }));
  const owner = status.people.some((person) => person.role === "owner");
  $("door-role").value = owner ? "member" : "owner";
  $("door-role").querySelector('[value="owner"]').disabled = owner;
}

$("door-switch").addEventListener("click", () => doorDo("POST", "/api/door", { on: !$("door-switch").dataset.on, address: $("door-address").value }));
$("door-site-save").addEventListener("click", () => doorDo("POST", "/api/door/site", { site: $("door-site").value }));
$("door-add").addEventListener("click", async () => {
  if (await doorDo("POST", "/api/door/people", { name: $("door-name").value, login: $("door-login").value, role: $("door-role").value })) { $("door-name").value = ""; $("door-login").value = ""; }
});
$("open-settings").addEventListener("click", () => { doorCard.sure = ""; doorDo("GET", "/api/door"); });
