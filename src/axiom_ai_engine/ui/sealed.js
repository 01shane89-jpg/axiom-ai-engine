"use strict";
// The Settings card for the sealed browser (see sealed_vm.py). Loaded after app.js.

const sealed = { timer: 0, removing: false };

async function sealedDo(action, body = {}) {
  sealed.removing = false;
  $("sealed-status").textContent = action === "open" ? "Opening. The first time takes about a minute." : "Working…";
  for (const button of $("sealed-buttons").children) button.disabled = action !== "cancel";
  try { sealedShow(await api("POST", `/api/sealed-browser/${action}`, body)); }
  catch (error) { await sealedLoad(); $("sealed-status").textContent = error.message; }
}

function sealedShow(status) {
  const button = (text, onclick) => el("button", { type: "button", class: "ghost", text, onclick });
  const buttons = [];
  if (status.doing) buttons.push(button("Stop", () => sealedDo("cancel")));
  else if (!status.ready) {
    if (!status.problem) buttons.push(button("Set up", () => sealedDo("setup")));
  } else {
    buttons.push(button("Open", () => sealedDo("open", { url: $("sealed-url").value })));
    if (status.open) buttons.push(button("Close and wipe", () => sealedDo("close")));
    buttons.push(button("Update", () => sealedDo("update")));
    buttons.push(button(sealed.removing ? "Remove for good" : "Remove", () => {
      if (sealed.removing) sealedDo("remove");
      else { sealed.removing = true; sealedShow(status); }
    }));
  }
  $("sealed-buttons").replaceChildren(...buttons);
  $("sealed-url-row").hidden = !status.ready || Boolean(status.doing);
  const updated = status.updated_at ? new Date(status.updated_at) : null;
  const old = updated && Date.now() - updated > 7 * 86400000;
  $("sealed-status").textContent = status.problem || (status.doing ? status.step : status.error ? status.error
    : !status.ready ? "Not set up. Setting it up downloads about 700 MB from Debian and uses about 5 GB of disk space."
    : `${status.open ? "Open." : "Closed and clean."} Updated ${updated ? updated.toLocaleDateString() : "never"}.${old ? " Update it before you browse." : ""}`);
  clearTimeout(sealed.timer);
  if (status.doing && $("settings-dialog").open) sealed.timer = setTimeout(sealedLoad, 2000);
}

async function sealedLoad() {
  try { sealedShow(await api("GET", "/api/sealed-browser")); }
  catch (error) { $("sealed-status").textContent = error.message; }
}

$("open-settings").addEventListener("click", () => { sealed.removing = false; sealedLoad(); });
