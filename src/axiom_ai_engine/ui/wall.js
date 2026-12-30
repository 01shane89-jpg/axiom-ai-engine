"use strict";
// The security wall: your own devices as one ring, a block for every defense (wall.py). Loaded
// after app.js and uses its helpers. It draws what the checks sent and measures nothing itself.
//
// A mark on a line is a day on record. The blocks land once when the wall opens; after that only
// an open high-risk gap keeps glowing, because it is still open.

const SVG = "http://www.w3.org/2000/svg";
const WORDS = { on: "Up", partial: "Partly up", off: "Missing", unknown: "Not checked" };
const RISKS = { high: "High risk", medium: "Medium risk", low: "Low risk" };
const wall = { data: null, device: "", view: "wall", pick: "", timer: 0, traffic: null, program: "", page: 0, sure: false, trafficTimer: 0 };

function draw(tag, props = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value);
  }
  node.append(...children.filter(Boolean));
  return node;
}

const spot = (cx, cy, r, angle) => [cx + r * Math.sin(angle * Math.PI / 180), cy - r * Math.cos(angle * Math.PI / 180)];
const at = (cx, cy, r, angle) => spot(cx, cy, r, angle).map((n) => n.toFixed(1)).join(" ");
const arc = (cx, cy, inner, outer, a, b) => {
  const big = b - a > 180 ? 1 : 0;
  return `M${at(cx, cy, outer, a)}A${outer} ${outer} 0 ${big} 1 ${at(cx, cy, outer, b)}L${at(cx, cy, inner, b)}A${inner} ${inner} 0 ${big} 0 ${at(cx, cy, inner, a)}Z`;
};
const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
const wallDay = (iso, options = { day: "numeric", month: "short" }) => new Date(`${iso}T12:00:00`).toLocaleDateString([], options);
const wallTime = (iso) => new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
const missing = (item) => item.state === "off" || item.state === "partial";

const shownDevices = () => wall.data.devices.filter((device) => !wall.device || device.id === wall.device);
const everyItem = () => shownDevices().flatMap((device) => device.items.map((item) => ({ ...item, device })));

// What to do first: open gaps before half-open ones, high risk before low, computers in their order.
function gaps() {
  const weight = (item) => ({ high: 0, medium: 10, low: 20 })[item.risk] + (item.state === "partial" ? 5 : 0);
  return everyItem().filter(missing).sort((a, b) => weight(a) - weight(b));
}

// One group per device, or per area once a single device is picked. The first group faces left,
// where the week's lines come in.
function ringGroups() {
  const devices = shownDevices();
  const groups = devices.length > 1
    ? devices.map((device) => ({ name: device.name, items: device.items.map((item) => ({ ...item, device })) }))
    : [...new Set(devices[0].items.map((item) => item.area))].map((area) => ({ name: area, items: devices[0].items.filter((item) => item.area === area).map((item) => ({ ...item, device: devices[0] })) }));
  const space = groups.length > 1 ? 8 : 0;
  const unit = (360 - space * groups.length) / groups.reduce((sum, group) => sum + group.items.length, 0);
  let angle = 270 - (groups[0].items.length * unit) / 2;
  for (const group of groups) {
    group.from = angle;
    group.blocks = group.items.map((item) => { const block = { item, a: angle + 0.7, b: angle + unit - 0.7 }; angle += unit; return block; });
    group.to = angle;
    angle += space;
  }
  return groups;
}

function ringPicture(first) {
  const cx = 470, cy = 296, R = 200, thick = 44, groups = ringGroups();
  const all = everyItem(), up = all.filter((item) => item.state === "on").length, hot = all.filter((item) => item.state === "off" && item.risk === "high").length;
  const svg = draw("svg", { class: "wl-ring", viewBox: "0 44 800 508", role: "group", "aria-label": `${up} of ${all.length} defenses are up.` });
  svg.append(draw("defs", {},
    draw("radialGradient", { id: "wl-steel", gradientUnits: "userSpaceOnUse", cx, cy, r: R }, draw("stop", { offset: (R - thick) / R, "stop-color": "#2fb4ff" }), draw("stop", { offset: 1, "stop-color": "#e4ffff" })),
    draw("radialGradient", { id: "wl-ember", gradientUnits: "userSpaceOnUse", cx, cy, r: R + 62 }, draw("stop", { offset: (R - thick) / (R + 62), "stop-color": "#ffb52e", "stop-opacity": 0.95 }), draw("stop", { offset: R / (R + 62), "stop-color": "#ff8a1f", "stop-opacity": 0.5 }), draw("stop", { offset: 1, "stop-color": "#ff8a1f", "stop-opacity": 0 })),
    draw("radialGradient", { id: "wl-core", gradientUnits: "userSpaceOnUse", cx, cy, r: R - thick }, draw("stop", { offset: 0, "stop-color": "#04264d" }), draw("stop", { offset: 1, "stop-color": "#01060f" }))));
  svg.append(draw("circle", { cx, cy, r: R - thick - 5, fill: "url(#wl-core)", class: "wl-core" }));
  let count = 0;
  for (const group of groups) {
    for (const { item, a, b } of group.blocks) {
      const whole = arc(cx, cy, R - thick, R, a, b), burning = item.state === "off" && item.risk === "high";
      const chosen = wall.pick === `${item.device.id}/${item.id}` || (!wall.pick && first && first.device.id === item.device.id && first.id === item.id);
      const block = draw("g", { class: `wl-block wl-${item.state}${burning ? " wl-hot" : ""}${item.said ? " wl-said" : ""}${chosen ? " wl-chosen" : ""}`, tabindex: 0, role: "button", "aria-label": `${item.device.name}, ${item.name}: ${WORDS[item.state]}`,
        onclick: () => pickBlock(item), onkeydown: (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); pickBlock(item); } } },
        draw("title", { text: `${item.device.name}: ${item.name}. ${WORDS[item.state]}` }),
        burning ? draw("path", { class: "wl-ember", d: arc(cx, cy, R - thick, R + 62, a - 0.4, b + 0.4), fill: "url(#wl-ember)" }) : null,
        draw("path", { class: "wl-face", d: whole }),
        item.state === "partial" ? draw("path", { class: "wl-half", d: arc(cx, cy, R - thick, R - thick / 2, a, b) }) : null);
      block.style.animationDelay = `${(count++ * 0.018).toFixed(2)}s`;
      svg.append(block);
    }
    const middle = (group.from + group.to) / 2, [x, y] = spot(cx, cy, R + 24, group === groups[0] ? group.to + 1 : middle), side = Math.sin((group === groups[0] ? group.to : middle) * Math.PI / 180);
    const label = draw("text", { class: "wl-group", x, y: y + 5, "text-anchor": Math.abs(side) < 0.3 ? "middle" : side > 0 ? "start" : "end", text: group.name });
    svg.append(label);
  }
  svg.append(...weekLines(groups[0], cx, cy, R));
  svg.append(draw("text", { class: "wl-count", x: cx, y: cy - 2, "text-anchor": "middle", text: `${up} of ${all.length}` }), draw("text", { class: "wl-under", x: cx, y: cy + 28, "text-anchor": "middle", text: "defenses are up" }),
    draw("text", { class: hot ? "wl-gaps" : "wl-calm", x: cx, y: cy + 56, "text-anchor": "middle", text: hot ? plural(hot, "high-risk gap") : "no high-risk gap known" }));
  return svg;
}

// The week on the first computer shown: a line for each kind of event, a mark for each day it happened.
function weekLines(group, cx, cy, R) {
  const device = shownDevices()[0];
  if (!device.week) return [];
  const { lanes, days } = device.week, middle = (group.from + group.to) / 2, half = Math.min(30, (group.to - group.from) / 2 - 4);
  const lines = lanes.map((lane, row) => {
    const y0 = 118 + row * 112, angle = middle + half - (2 * half * row) / (lanes.length - 1), [x1, y1] = spot(cx, cy, R + 12, angle), [qx, qy] = spot(cx, cy, R + 76, angle), x0 = 148;
    const point = (t) => { const s = 1 - t; return [s * s * x0 + 2 * s * t * qx + t * t * x1, s * s * y0 + 2 * s * t * qy + t * t * y1, 2 * s * (qx - x0) + 2 * t * (x1 - qx), 2 * s * (qy - y0) + 2 * t * (y1 - qy)]; };
    const marks = (lane.days || []).map((times, day) => {
      if (!times) return null;
      const [x, y, dx, dy] = point(0.36 + day * 0.095), long = Math.hypot(dx, dy) || 1;
      return draw("path", { class: "wl-mark", d: `M${x + (dy / long) * 8} ${y - (dx / long) * 8}L${x - (dy / long) * 8} ${y + (dx / long) * 8}` }, draw("title", { text: `${lane.name}: ${times} on ${wallDay(days[day])}` }));
    });
    const words = lane.name.split(" "), cut = Math.ceil(words.length / 2), note = lane.days === null ? "can't be read" : lane.total ? plural(lane.total, "time") : "none this week";
    return draw("g", { class: `wl-lane wl-lane-${lane.id}${lane.total ? "" : " wl-quiet"}`, role: "button", tabindex: 0, "aria-label": `${lane.name}: ${note}`, onclick: () => showView("week"), onkeydown: (event) => { if (event.key === "Enter") showView("week"); } },
      draw("path", { class: "wl-line", d: `M${x0} ${y0}Q${qx} ${qy} ${x1} ${y1}` }), ...marks, draw("circle", { cx: x0, cy: y0, r: 6, class: "wl-source" }),
      draw("text", { class: "wl-name", x: x0 - 14, y: y0 - 11, "text-anchor": "end", text: words.slice(0, cut).join(" ") }), draw("text", { class: "wl-name", x: x0 - 14, y: y0 + 6, "text-anchor": "end", text: words.slice(cut).join(" ") }),
      draw("text", { class: "wl-note", x: x0 - 14, y: y0 + 23, "text-anchor": "end", text: note }));
  });
  return [...lines, draw("text", { class: "wl-range", x: 20, y: 540, text: `${wallDay(days[0])} to ${wallDay(days[6])} on ${device.name}` })];
}

function pickBlock(item) {
  wall.pick = `${item.device.id}/${item.id}`;
  showView("wall");
}

// Everything about one block: what was seen, why it matters, what to do about it.
function blockCard(item, chip) {
  const todo = item.state !== "on" || item.asks;
  const act = async (work) => { $("wall-error").textContent = ""; try { await work(); } catch (error) { $("wall-error").textContent = error.message; } };
  const say = (done) => act(async () => showWall(await api("POST", "/api/wall/say", { device: item.device.id, check: item.id, done })));
  return el("section", { class: `wl-card${missing(item) ? " wl-open" : ""}` },
    el("p", { class: "wl-chip", text: chip || `${WORDS[item.state]}${item.state === "on" ? "" : `, ${RISKS[item.risk].toLowerCase()}`}` }),
    el("h3", { text: item.name }),
    el("p", { class: "wl-where", text: `${item.device.name}. ${item.seen}${item.said ? ` (${wallDay(item.said)})` : ""}` }),
    el("p", { text: item.why }),
    todo ? el("p", { class: "wl-how" }, el("strong", { text: "How: " }), document.createTextNode(item.how)) : null,
    el("div", { class: "wl-buttons" },
      item.page && item.device.mine && item.state !== "on" ? el("button", { class: "wl-do", type: "button", text: "Open that page in Windows", onclick: () => act(() => api("POST", "/api/wall/open", { check: item.id })) }) : null,
      item.asks && !(item.state === "on" && item.said) ? el("button", { class: "wl-do", type: "button", text: "It's done", onclick: () => say(true) }) : null,
      item.asks && item.state !== "off" ? el("button", { class: "wl-plain", type: "button", text: "It isn't done", onclick: () => say(false) }) : null));
}

function wallView() {
  const open = gaps(), first = open[0], picked = wall.pick ? everyItem().find((item) => `${item.device.id}/${item.id}` === wall.pick) : null;
  const next = open.filter((item) => item !== first && item !== picked).slice(0, 3), unknown = everyItem().filter((item) => item.state === "unknown").length;
  const card = picked ? blockCard(picked) : first ? blockCard(first, first.state === "off" ? "Close this one first" : "Finish this one first")
    : el("section", { class: "wl-card" }, el("h3", { text: unknown ? "No gap found so far" : "No open gap" }), el("p", { text: unknown ? `${plural(unknown, "block")} not checked yet. Pick one to see what it needs.` : "Every block on this wall is up." }));
  const key = [["on", "Up"], ["hot", "Missing, high risk"], ["off", "Missing"], ["partial", "Partly up"], ["unknown", "Not checked"], ["said", "You told the wall"]];
  return el("div", { class: "wl-home" }, el("div", { class: "wl-picture" }, ringPicture(first)),
    el("div", { class: "wl-side" }, card, picked ? el("button", { class: "wl-plain", type: "button", text: "Back to what's first", onclick: () => { wall.pick = ""; renderWall(); } }) : null,
      next.length ? el("section", {}, el("h4", { text: "Then these" }), el("ul", { class: "wl-next" }, ...next.map((item) => el("li", {}, el("button", { type: "button", text: item.name, onclick: () => pickBlock(item) }), el("span", { text: item.device.name }))))) : null,
      el("ul", { class: "wl-key", "aria-label": "What the colors mean" }, ...key.map(([name, text]) => el("li", {}, el("i", { class: `wl-k-${name}` }), document.createTextNode(text))))));
}

function defensesView() {
  return el("div", { class: "wl-lists" }, ...shownDevices().map((device) => el("section", {}, el("h3", { text: device.name }),
    el("ul", { class: "wl-all" }, ...device.items.map((item) => el("li", { class: `wl-is-${item.state}${item.state === "off" && item.risk === "high" ? " wl-is-hot" : ""}` }, el("i"), el("button", { type: "button", text: item.name, onclick: () => pickBlock({ ...item, device }) }), el("span", { text: item.said ? `You said so, ${wallDay(item.said)}` : WORDS[item.state] })))),
    device.kind === "phone" ? el("button", { class: "wl-plain", type: "button", text: `Take ${device.name} off the wall`, onclick: async () => { wall.device = ""; showWall(await api("DELETE", `/api/wall/phones/${device.id}`)); } }) : null)));
}

function weekView() {
  const computers = shownDevices().filter((device) => device.week);
  if (!computers.length) return el("p", { class: "wl-empty", text: "There is no fresh check to show. A phone can't share its log with any app." });
  return el("div", { class: "wl-lists" }, ...computers.flatMap((device) => device.week.lanes.map((lane) => el("section", { class: `wl-lane-${lane.id}` }, el("h3", {}, el("i"), document.createTextNode(lane.name)),
    el("p", { class: "wl-where", text: `${device.name}: ${lane.days === null ? "Windows didn't let the wall read this." : lane.total ? plural(lane.total, "time") : "none in the last seven days."}` }),
    el("ul", { class: "wl-rows" }, ...lane.what.map((entry) => el("li", {}, el("span", { text: entry.name }), el("b", { text: `${wallDay(entry.day)}${entry.times > 1 ? `, ${entry.times} times` : ""}` })))))))); 
}

function doorsView() {
  const computers = shownDevices().filter((device) => device.doors);
  if (!computers.length) return el("p", { class: "wl-empty", text: "There is no fresh check to show. A phone doesn't tell any app what is listening on it." });
  return el("div", {}, el("p", { class: "wl-lead", text: "These programs listen for other devices. The Windows firewall may still keep those out, so an open door here is a question to ask, not a break-in." }),
    el("div", { class: "wl-lists" }, ...computers.flatMap((device) => [false, true].map((own) => { const rows = device.doors.filter((row) => row.windows === own); return el("section", {}, el("h3", { text: own ? "Part of Windows" : "Programs you installed" }), el("p", { class: "wl-where", text: device.name }),
      el("ul", { class: "wl-rows" }, ...rows.map((row) => el("li", {}, el("span", { text: row.app }), el("b", { text: `${row.ports.length + row.more > 1 ? "doors" : "door"} ${row.ports.join(", ")}${row.more ? ` and ${row.more} more` : ""}` })))), rows.length ? null : el("p", { text: "None." })); }))));
}

// What goes online from this computer (traffic.py). A gate drawn as an outline is an open one:
// nothing is held back here, and the picture must not suggest that it is.
const minutes = (seconds) => (seconds < 60 ? "under a minute" : seconds < 5400 ? plural(Math.round(seconds / 60), "minute") : plural(Math.round(seconds / 3600), "hour"));
const reach = (row) => (row.browser ? "sites are never written down" : row.place_count ? `${plural(row.place_count, "place")}${row.more ? " or more" : ""}` : "");

function trafficPicture(rows, picked) {
  const svg = draw("svg", { class: "wl-ring wl-traffic", viewBox: "0 20 800 500", role: "group", "aria-label": "Programs on the left, where they connect on the right. Every gate is open." });
  rows.forEach((row, index) => {
    const y = 66 + index * 78, pick = () => { wall.program = row.id; renderWall(); }, place = row.browser ? "Websites" : row.places[0]?.name || "", short = (text, most) => (text.length > most ? `${text.slice(0, most - 1)}…` : text);
    svg.append(draw("g", { class: `wl-flow${row.new ? " wl-flow-new" : ""}${row.id === picked?.id ? " wl-chosen" : ""}`, role: "button", tabindex: 0, "aria-label": `${row.name}: ${reach(row)}`, onclick: pick, onkeydown: (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); pick(); } } },
      draw("title", { text: `${row.name}${place ? ` to ${place}` : ""}` }), draw("rect", { class: "wl-hit", x: 0, y: y - 38, width: 800, height: 76 }),
      draw("path", { class: "wl-wire", d: `M236 ${y}H556` }), draw("path", { class: "wl-gate", d: `M378 ${y - 34}V${y - 12}M422 ${y - 34}V${y - 12}M378 ${y - 34}H422M378 ${y + 12}V${y + 34}M422 ${y + 12}V${y + 34}M378 ${y + 34}H422` }),
      draw("circle", { cx: 230, cy: y, r: 6 }), draw("circle", { cx: 562, cy: y, r: 5 }),
      draw("text", { class: "wl-name", x: 214, y: y - 2, "text-anchor": "end", text: short(row.name, 28) }), draw("text", { class: "wl-note", x: 214, y: y + 16, "text-anchor": "end", text: row.new ? "new this week" : row.today ? `${plural(row.today, "connection")} today` : `last on ${wallDay(row.last)}` }),
      draw("text", { class: "wl-name", x: 578, y: y - 2, text: short(place, 26) }), draw("text", { class: "wl-note", x: 578, y: y + 16, text: row.browser ? "not written down" : row.place_count > 1 ? `and ${row.place_count - 1} more` : "" })));
  });
  return svg;
}

function programCard(row) {
  return el("section", { class: `wl-card${row.new ? " wl-open" : ""}` }, el("p", { class: "wl-chip", text: row.new ? "New this week" : `First seen ${wallDay(row.first)}` }), el("h3", { text: row.name }),
    el("p", { class: "wl-where", text: `${row.exe ? `${row.exe}, in ${row.folder}.` : "It closed before Windows could say what it was."} ${row.maker ? `It says it is made by ${row.maker}.` : "It doesn't say who made it."}` }),
    row.browser ? el("p", { text: "The sites you visit are never written down here, only how often the browser connects." })
      : el("ul", { class: "wl-rows wl-places" }, ...row.places.map((place) => el("li", {}, el("span", { text: place.name }), el("b", { text: plural(place.times, "time") })))));
}

function firewallView() {
  const data = wall.traffic, act = (method, body) => async () => { try { wall.traffic = await api(method, "/api/wall/traffic", body); $("wall-error").textContent = ""; renderWall(); } catch (error) { $("wall-error").textContent = error.message; } };
  if (!data) return el("p", { class: "wl-empty", text: "Looking…" });
  if (!data.possible) return el("p", { class: "wl-empty", text: "Only a Windows computer can be watched." });
  const limits = el("p", { class: "wl-where", text: (data.nameless ? "This computer doesn't tell apps the names of the places it connects to, so you see the start of each address instead. " : "") + "It sees connections that stay open for a couple of seconds. It misses very short ones, most video and some browser traffic, and anything while this app is closed." });
  if (!data.on && !data.programs.length) return el("div", { class: "wl-start" }, el("h3", { text: "See which programs go online" }),
    el("p", { text: "This is the first step of your firewall. It only watches and blocks nothing. The record stays on this computer, is dropped after 30 days, and leaves out the sites you visit in your browser." }), limits, el("button", { class: "wl-do", type: "button", text: "Start watching", onclick: act("POST", { on: true }) }));
  const pages = Math.max(1, Math.ceil(data.programs.length / 6));
  wall.page = Math.min(wall.page, pages - 1);
  const rows = data.programs.slice(wall.page * 6, wall.page * 6 + 6), picked = data.programs.find((row) => row.id === wall.program) || rows[0];
  const turn = (step) => { wall.page += step; wall.program = ""; renderWall(); };
  return el("div", { class: "wl-home" }, el("div", { class: "wl-picture wl-paged" }, rows.length ? trafficPicture(rows, picked) : el("p", { class: "wl-empty", text: "Nothing has gone online since it started watching." }),
    pages > 1 ? el("div", { class: "wl-pages" }, el("button", { class: "wl-plain", type: "button", text: "Previous", disabled: wall.page === 0, onclick: () => turn(-1) }), el("span", { text: `${wall.page + 1} of ${pages}` }), el("button", { class: "wl-plain", type: "button", text: "Next", disabled: wall.page === pages - 1, onclick: () => turn(1) })) : null),
    el("div", { class: "wl-side" }, picked ? programCard(picked) : null, limits,
      el("div", { class: "wl-buttons" }, el("button", { class: data.on ? "wl-plain" : "wl-do", type: "button", text: data.on ? "Stop watching" : "Start watching", onclick: act("POST", { on: !data.on }) }),
        el("button", { class: "wl-plain", type: "button", text: wall.sure ? "Yes, empty it" : "Empty the record", onclick: () => { if (!wall.sure) { wall.sure = true; renderWall(); return; } wall.sure = false; act("DELETE")(); } }))));
}

function trafficFacts() {
  const data = wall.traffic;
  if (!data?.possible || (!data.on && !data.programs.length)) return null;
  const today = data.programs.filter((row) => row.today).length, fresh = data.programs.filter((row) => row.new).length;
  return el("dl", { class: "wl-facts" }, ...[["Programs online today", String(today), data.left_out ? "some were left out, the list is full" : "that it noticed"], ["New programs", data.learning ? "Learning" : fresh ? String(fresh) : "None", data.learning ? `day ${data.learned} of ${data.learn_days} done` : "last seven days"],
    ["Watched today", data.watched_today ? minutes(data.watched_today) : "Not yet", data.on ? "while this app was open" : "it is off now"], ["Blocked", "Nothing", "this step only watches"]].map(([name, value, note]) => el("div", {}, el("dt", { text: name }), el("dd", { text: value }), el("dd", { class: "wl-note", text: note }))));
}

function trafficSay() {
  const data = wall.traffic, fresh = data?.programs.filter((row) => row.new).length || 0;
  const on = data?.on, words = !data ? "Looking…" : data.problem ? `It can't watch right now: ${data.problem}` : !on ? "Not watching" : fresh ? `${plural(fresh, "new program")} went online this week` : data.learning ? "Watching and learning what is normal" : "Watching. Nothing new this week";
  return [words, data?.problem ? "bad" : !on || fresh || data.learning ? "todo" : "good"];
}

async function loadTraffic() {
  clearTimeout(wall.trafficTimer);
  if (wall.view !== "firewall" || !$("wall-dialog").open) return;
  try { wall.traffic = await api("GET", "/api/wall/traffic"); } catch (error) { $("wall-error").textContent = error.message; }
  if (wall.view !== "firewall" || !$("wall-dialog").open) return;
  // Don't redraw under someone who is reading or tabbing through it.
  if (!$("wall-body").contains(document.activeElement)) renderWall();
  if (wall.traffic?.on) wall.trafficTimer = setTimeout(loadTraffic, 5000);
}

const VIEWS = { wall: ["The wall", wallView], firewall: ["Firewall", firewallView], defenses: ["All defenses", defensesView], week: ["This week", weekView], doors: ["Open doors", doorsView] };

function facts() {
  const computers = shownDevices().filter((device) => device.week), sum = (id) => { const lanes = computers.map((device) => device.week.lanes.find((lane) => lane.id === id)); return !lanes.length || lanes.some((lane) => lane.total === null) ? null : lanes.reduce((total, lane) => total + lane.total, 0); };
  const doors = computers.every((device) => device.doors) && computers.length ? computers.reduce((total, device) => total + device.doors.filter((row) => !row.windows).length, 0) : null;
  const caught = sum("caught"), off = sum("shut_off"), fresh = sum("programs"), last = shownDevices().filter((device) => device.kind === "computer" && device.checked_at).map((device) => device.checked_at).sort()[0];
  const say = (value) => (value === null ? "Unknown" : value === 0 ? "None" : String(value));
  return el("dl", { class: "wl-facts" }, ...[["Viruses caught", say(caught), off ? `protection was off ${plural(off, "time")}` : "last seven days", "week"], ["New programs", say(fresh), "last seven days", "week"], ["Programs with open doors", say(doors), "not counting Windows", "doors"], ["Oldest check", last ? wallTime(last) : "None yet", "nothing leaves your devices", "defenses"]]
    .map(([name, value, note, view]) => el("div", {}, el("dt", {}, el("button", { type: "button", text: name, onclick: () => showView(view) })), el("dd", { text: value }), el("dd", { class: "wl-note", text: note }))));
}

function renderWall() {
  const { devices, checking, phones_left: left } = wall.data;
  if (!devices.some((device) => device.id === wall.device)) wall.device = "";
  const open = gaps().filter((item) => item.state === "off"), hot = open.filter((item) => item.risk === "high").length, none = everyItem().every((item) => item.state === "unknown");
  $("wall-say").textContent = none ? (checking ? "Looking at your devices…" : "Nothing checked yet") : hot ? `${plural(hot, "thing")} ${hot === 1 ? "needs" : "need"} your attention` : open.length ? `${plural(open.length, "smaller gap")} to close` : "No open gap found";
  $("wall-say").dataset.tone = hot ? "bad" : open.length || none ? "todo" : "good";
  const firewall = wall.view === "firewall";
  if (firewall) [$("wall-say").textContent, $("wall-say").dataset.tone] = trafficSay();
  $("wall-devices").classList.toggle("wl-off-view", firewall);
  $("wall-honest").textContent = firewall ? "Nothing is blocked yet. A program's name and maker are what it says about itself." : "The wall only looks. It changes nothing on your devices. These checks can't show a break-in they weren't built to notice.";
  $("wall-devices").replaceChildren(...[{ id: "", name: "All" }, ...devices].filter((_, index) => index || devices.length > 1).map((device) => el("button", { type: "button", text: device.name, "aria-pressed": String(device.id === wall.device), onclick: () => { wall.device = device.id; wall.pick = ""; renderWall(); } })));
  $("wall-check").textContent = checking ? "Checking…" : "Check now";
  $("wall-check").disabled = checking;
  $("wall-add").hidden = left < 1;
  $("wall-menu").replaceChildren(...Object.entries(VIEWS).map(([id, [name]]) => el("button", { type: "button", text: name, "aria-current": id === wall.view ? "page" : null, onclick: () => showView(id) })));
  $("wall-body").replaceChildren(...[VIEWS[wall.view][1](), firewall ? trafficFacts() : facts()].filter(Boolean));
  $("wall-problems").textContent = firewall ? "" : shownDevices().filter((device) => device.problem).map((device) => `${device.name}: ${device.problem}`).join(" ");
}

function showView(view) {
  wall.view = view;
  wall.sure = false;
  renderWall();
  if (view === "firewall") loadTraffic();
}

function showWall(data) {
  wall.data = data;
  renderWall();
  clearTimeout(wall.timer);
  if (data.checking && $("wall-dialog").open) wall.timer = setTimeout(() => loadWall(), 1500);
}

async function loadWall(check = false) {
  try { showWall(await (check ? api("POST", "/api/wall/check", {}) : api("GET", "/api/wall"))); $("wall-error").textContent = ""; }
  catch (error) { $("wall-error").textContent = error.message; }
}

$("open-wall").addEventListener("click", async () => {
  $("wall-dialog").showModal();
  await loadWall();
  if (wall.view === "firewall") loadTraffic();
  const newest = wall.data?.devices.find((device) => device.mine)?.checked_at;
  if (!newest || Date.now() - new Date(newest).getTime() > 3600e3) await loadWall(true);
});
$("wall-check").addEventListener("click", () => loadWall(true));
$("wall-close").addEventListener("click", () => $("wall-dialog").close());
$("wall-dialog").addEventListener("close", () => { clearTimeout(wall.timer); clearTimeout(wall.trafficTimer); });
$("wall-add").addEventListener("click", () => { $("wall-phone").hidden = false; $("wall-phone-name").focus(); });
$("wall-phone").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const data = await api("POST", "/api/wall/phones", { name: $("wall-phone-name").value });
    wall.device = data.added;
    wall.pick = "";
    $("wall-phone").hidden = true;
    $("wall-phone-name").value = "";
    showWall(data);
  } catch (error) { $("wall-error").textContent = error.message; }
});
