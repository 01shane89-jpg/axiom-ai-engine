"use strict";
// An answer's text as headings, lists, tables, quotes and code. Everything is built as
// elements with textContent: nothing the AI or a file wrote is ever parsed as HTML.
// Loaded before app.js; uses its el() and showToast() when called.

const LIST_ITEM = /^(\s*)(?:([-*+•])|(\d{1,3})[.)])\s+(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.+?)\s*#*$/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?(.*)$/;

// "links" holds the addresses that may be pressed: a course file's own and those an internet search returned, never one an AI wrote.
function renderText(text, links) {
  const box = el("div", { class: "final" });
  String(text || "").split(/```[a-zA-Z0-9_+-]*\n?/).forEach((part, index) => {
    if (!part.trim()) return;
    if (index % 2 === 1) box.append(codeBlock(part.replace(/\n\s*$/, "")));
    else box.append(...textBlocks(part, links));
  });
  return box;
}

function codeBlock(code) {
  return el("div", { class: "code-block" }, el("pre", { tabindex: "0", text: code }), copyButton(() => code, "Copy code"));
}

function isTableAt(lines, index) {
  return lines[index].includes("|") && index + 1 < lines.length && lines[index + 1].includes("|") && TABLE_RULE.test(lines[index + 1]);
}

function textBlocks(text, links) {
  const lines = text.replace(/\r/g, "").split("\n");
  const blocks = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    let match;
    if (!line.trim()) { index += 1; continue; }
    if ((match = HEADING.exec(line))) {
      blocks.push(inline(match[2], links, match[1].length <= 2 ? "h2" : "h3"));
      index += 1;
    } else if (RULE.test(line)) {
      blocks.push(el("hr"));
      index += 1;
    } else if (isTableAt(lines, index)) {
      const rows = [];
      const start = index;
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) { if (index !== start + 1) rows.push(lines[index]); index += 1; }
      blocks.push(table(rows, links));
    } else if (QUOTE.test(line)) {
      const inside = [];
      while (index < lines.length && (match = QUOTE.exec(lines[index]))) { inside.push(match[1]); index += 1; }
      blocks.push(el("blockquote", {}, ...textBlocks(inside.join("\n"), links)));
    } else if (LIST_ITEM.test(line)) {
      const items = [];
      while (index < lines.length) {
        const current = lines[index];
        if (!RULE.test(current) && (match = LIST_ITEM.exec(current))) {
          items.push({ indent: match[1].replace(/\t/g, "    ").length, number: match[3], text: match[4] });
        } else if (!current.trim()) {
          // A blank line stays inside the list only when another item follows it.
          let next = index + 1;
          while (next < lines.length && !lines[next].trim()) next += 1;
          if (next >= lines.length || RULE.test(lines[next]) || !LIST_ITEM.test(lines[next])) break;
        } else if (/^\s/.test(current)) items[items.length - 1].text += `\n${current.trim()}`;
        else break;
        index += 1;
      }
      blocks.push(...lists(items, links));
    } else {
      const words = [];
      do { words.push(lines[index]); index += 1; }
      while (index < lines.length && lines[index].trim() && !HEADING.test(lines[index]) && !RULE.test(lines[index]) && !QUOTE.test(lines[index]) && !LIST_ITEM.test(lines[index]) && !isTableAt(lines, index));
      blocks.push(inline(words.join("\n").trim(), links));
    }
  }
  return blocks;
}

// Items with their indent become nested lists; numbers are kept as written.
function lists(items, links) {
  const roots = [];
  const open = [];
  for (const item of items) {
    while (open.length && open[open.length - 1].indent > item.indent) open.pop();
    let level = open[open.length - 1];
    const tag = item.number ? "ol" : "ul";
    if (!level || item.indent > level.indent + 1 || level.tag !== tag) {
      const deeper = level && item.indent > level.indent + 1;
      if (level && !deeper) open.pop();
      const parent = open[open.length - 1];
      const list = el(tag);
      if (parent) parent.last.append(list); else roots.push(list);
      level = { indent: item.indent, tag, list, last: null };
      open.push(level);
    }
    level.last = inline(item.text, links, "li");
    if (item.number) level.last.setAttribute("value", item.number);
    level.list.append(level.last);
  }
  return roots;
}

function table(rows, links) {
  const cells = (row) => row.trim().replace(/^\|/, "").replace(/(^|[^\\])\|$/, "$1").split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|"));
  const [head, ...body] = rows.map(cells);
  return el("div", { class: "table-wrap", tabindex: "0", role: "group", "aria-label": "Table" }, el("table", {},
    el("thead", {}, el("tr", {}, ...head.map((cell) => inline(cell, links, "th")))),
    el("tbody", {}, ...body.map((row) => el("tr", {}, ...row.map((cell) => inline(cell, links, "td")))))));
}

// **bold**, *italic* and `code` inside one block, built as elements (never HTML).
function inline(text, links, tag = "p") {
  const box = el(tag);
  for (const piece of text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]\n]+\]\(https:\/\/[^)\s]+\)|(?<![*\w])\*[^*\s](?:[^*\n]*[^*\s])?\*(?![*\w]))/)) {
    if (!piece) continue;
    const link = links?.size && /^\[([^\]]+)\]\((https:\/\/[^)\s]+)\)$/.exec(piece);
    if (link && links.has(link[2])) box.append(el("a", { href: link[2], target: "_blank", rel: "noopener noreferrer", text: link[1] }));
    else if (/^\*\*[^*]+\*\*$/.test(piece)) box.append(el("strong", { text: piece.slice(2, -2) }));
    else if (/^`[^`]+`$/.test(piece)) box.append(el("code", { text: piece.slice(1, -1) }));
    else if (/^\*[^*]+\*$/.test(piece)) box.append(el("em", { text: piece.slice(1, -1) }));
    else box.append(document.createTextNode(piece));
  }
  return box;
}

function copyButton(read, label) {
  const button = el("button", { class: "copy", type: "button", text: "Copy", "aria-label": label });
  button.addEventListener("click", async () => {
    try { await copyText(read()); button.textContent = "Copied"; }
    catch (error) { showToast("Copying didn't work. Select the text and press Ctrl+C."); return; }
    setTimeout(() => { button.textContent = "Copy"; }, 1800);
  });
  return button;
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return; } catch (error) { /* no permission: the older way below */ }
  const area = el("textarea", { class: "sr-only", "aria-hidden": "true" });
  area.value = text;
  document.body.append(area);
  const before = document.activeElement;
  area.select();
  const done = document.execCommand("copy");
  area.remove();
  before?.focus?.();
  if (!done) throw new Error("copy failed");
}
