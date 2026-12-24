"""Answers show headings, lists, tables and code as such, and never as HTML. Settings shows
one group at a time, and every card belongs to a group."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "src" / "axiom_ai_engine" / "ui"

SCRIPT = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
// A tiny page: enough of the DOM to print what was built.
class Node { constructor(tag, text = "") { this.tag = tag; this.text = text; this.kids = []; this.attrs = {}; }
  append(...kids) { this.kids.push(...kids); } addEventListener() {} setAttribute(key, value) { this.attrs[key] = value; }
  show() { const value = this.attrs.value ? ` ${this.attrs.value}` : "";
    return this.tag ? `<${this.tag}${value}>${this.text}${this.kids.map((kid) => kid.show()).join("")}</${this.tag}>` : `"${this.text}"`; } }
global.document = { createTextNode: (text) => new Node("", text) };
global.el = (tag, props = {}, ...kids) => { const node = new Node(tag, props.text || ""); node.append(...kids.filter(Boolean)); if (props.href) node.attrs.href = props.href; return node; };
const renderText = new Function(fs.readFileSync(process.argv[2], "utf8") + "; return renderText;")();
const show = (text, links) => renderText(text, links).kids.map((kid) => kid.show()).join("");

assert.equal(show("## Found\nIt works."), '<h2>"Found"</h2><p>"It works."</p>');
assert.equal(show("1. One\n\n2. Two\n   more"), '<ol><li 1>"One"</li><li 2>"Two\nmore"</li></ol>');
assert.equal(show("- a\n  - b\n- c"), '<ul><li>"a"<ul><li>"b"</li></ul></li><li>"c"</li></ul>');
assert.equal(show("1. a\n- b"), '<ol><li 1>"a"</li></ol><ul><li>"b"</li></ul>');
assert.equal(show("| A | B |\n|---|---|\n| 1 | x \\| y |"), '<div><table><thead><tr><th>"A"</th><th>"B"</th></tr></thead><tbody><tr><td>"1"</td><td>"x | y"</td></tr></tbody></table></div>');
assert.equal(show("> said\n\n---"), '<blockquote><p>"said"</p></blockquote><hr></hr>');
assert.match(show("```js\n<b>x</b>\n```"), /^<div><pre><b>x<\/b><\/pre>/);
// Ordinary text stays as written.
for (const text of ["2 * 3 * 4 = 24", "a | b", "-5 degrees", "#hashtag", "<script>alert(1)</script>", "[here](https://example.org/a)"]) assert.equal(show(text), `<p>"${text}"</p>`);
assert.equal(show("**b** and *i* and `c`"), '<p><strong>b</strong>" and "<em>i</em>" and "<code>c</code></p>');
assert.equal(show("[here](https://example.org/a)", new Set(["https://example.org/a"])), "<p><a>here</a></p>");
// Half-written answers (shown while she writes) never fail or hang.
const whole = "# T\n\n1. a\n   - b\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```\n> q\n***\nend";
for (let end = 0; end <= whole.length; end += 1) show(whole.slice(0, end));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_answers_are_built_as_elements(tmp_path):
    script = tmp_path / "check.js"
    script.write_text(SCRIPT, encoding="utf-8")
    result = subprocess.run(["node", str(script), str(UI / "richtext.js")], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert result.returncode == 0, result.stderr


def test_every_settings_card_has_a_known_group():
    page = (UI / "index.html").read_text(encoding="utf-8")
    script = (UI / "app.js").read_text(encoding="utf-8")
    groups = re.findall(r'"([^"]+)"', re.search(r"const SETTINGS_TABS = \[(.*?)\]", script)[1])
    dialog = page[page.index('id="settings-panes"'):page.index('id="voices-dialog"')]
    cards = re.findall(r'<section class="card[^>]*>', dialog)
    assert len(cards) >= 19
    for card in cards:
        assert re.search(r'data-tab="([^"]+)"', card)[1] in groups, card


def test_the_permission_button_says_how_long_it_lasts():
    script = (UI / "app.js").read_text(encoding="utf-8")
    assert "Allow for this answer" in script and "or this chat\"" not in script
