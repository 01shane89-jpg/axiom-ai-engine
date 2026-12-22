"use strict";
// Messages between the assistant and Claude: the Settings card, the message list, and a
// quiet check for new answers. Loaded after app.js and uses its helpers.

const CLAUDE_CHECK_MS = 15000;
const claudeLine = { loadedAt: Date.now(), seen: new Set() };

function claudeStatus(status) {
  $("claude-url").placeholder = status.url_set ? "Set. Paste a new one to replace it." : "https://api.anthropic.com/v1/claude_code/routines/…/fire";
  $("claude-token").placeholder = status.token_set ? "Set (hidden). Paste a new one to replace it." : "Not set";
  $("claude-folder").value = status.folder;
  $("claude-status").textContent = !status.ready ? "Off. It needs the task address and the token."
    : status.folder ? "Ready. You approve every message." : "Ready to send, but with no folder set, Claude's answers can't come back here.";
}

async function loadClaudeCard() {
  try { claudeStatus(await api("GET", "/api/claude-line")); }
  catch (error) { $("claude-status").textContent = error.message; }
}

async function saveClaudeCard(changes) {
  try {
    claudeStatus(await api("POST", "/api/claude-line", changes));
    $("claude-url").value = "";
  } catch (error) { $("claude-status").textContent = error.message; }
  $("claude-token").value = "";
}

function renderClaudeMessages(messages) {
  const words = { sent: "Sent. No answer yet.", unsure: "It may not have arrived.", answered: "" };
  const rows = [...messages].reverse().map((message) => el("article", {},
    el("div", { class: "user-msg", text: message.text }),
    el("span", { class: "hint", text: `${new Date(message.sent_at).toLocaleString()} ${words[message.status] || ""}` }),
    ...message.replies.map((reply) => renderText(reply.text))));
  $("claude-messages").replaceChildren(...(rows.length ? rows : [el("p", { class: "hint", text: "Nothing sent yet." })]));
}

async function openClaudeMessages() {
  try { renderClaudeMessages((await api("GET", "/api/claude-line/messages")).messages); }
  catch (error) { alertInline(error.message); return; }
  if (!$("claude-dialog").open) $("claude-dialog").showModal();
}

async function checkClaude() {
  try {
    if (state.data && !state.data.guard?.locked) {
      const { messages } = await api("GET", "/api/claude-line/messages");
      const fresh = [];
      for (const message of messages) message.replies.forEach((reply, index) => {
        const key = `${message.id}-${index}`;
        // Answers picked up before this window opened were already announced.
        if (!claudeLine.seen.has(key) && Date.parse(reply.at) >= claudeLine.loadedAt) fresh.push(reply.text);
        claudeLine.seen.add(key);
      });
      if (fresh.length) {
        if ($("claude-dialog").open) renderClaudeMessages(messages);
        showToast("Claude answered.", "Read it", openClaudeMessages);
        // Never talk over an answer that is being written or a live conversation.
        if (state.data.settings?.voice_speak_replies && !state.runId && !convo.on) speak(`Claude says: ${fresh.join(" ")}`);
      }
    }
  } catch (error) { /* the chat keeps working */ }
  setTimeout(checkClaude, CLAUDE_CHECK_MS);
}

$("open-settings").addEventListener("click", loadClaudeCard);
$("claude-save").addEventListener("click", () => {
  const changes = { folder: $("claude-folder").value };
  if ($("claude-url").value.trim()) changes.url = $("claude-url").value;
  if ($("claude-token").value.trim()) changes.token = $("claude-token").value;
  saveClaudeCard(changes);
});
$("claude-clear").addEventListener("click", () => saveClaudeCard({ url: "", token: "", folder: "" }));
$("claude-open").addEventListener("click", openClaudeMessages);
checkClaude();
