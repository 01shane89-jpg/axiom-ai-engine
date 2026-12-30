"use strict";
// The Settings card for the owner's security report. Loaded after app.js and uses its helpers.

function securityStatus(status) {
  $("security-url").value = status.url;
  $("security-key").placeholder = status.key_set ? "Set (hidden). Paste a new one to replace it." : "Not set";
  $("security-status").textContent = status.problem ? `Saved, but it didn't work: ${status.problem}` : status.ready ? "Ready. Ask \"How secure are we today?\"" : "Off. It needs the address and the key.";
}

async function securityCard(changes) {
  try { securityStatus(await (changes ? api("POST", "/api/security-report", changes) : api("GET", "/api/security-report"))); }
  catch (error) { $("security-status").textContent = error.message; }
  $("security-key").value = "";
}

$("open-settings").addEventListener("click", () => securityCard());
$("security-save").addEventListener("click", () => {
  const key = $("security-key").value.trim();
  securityCard({ url: $("security-url").value.trim(), ...(key ? { key } : {}) });
});
$("security-clear").addEventListener("click", () => securityCard({ url: "", key: "" }));
