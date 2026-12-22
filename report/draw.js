// Small drawing kit: elements, scales, axes, a chart that finds the mark under the pointer or the arrow keys.
const NS = "http://www.w3.org/2000/svg";

function fillElement(node, attributes, children) {
  for (const [name, value] of Object.entries(attributes)) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}
const h = (name, attributes = {}, ...children) => fillElement(document.createElement(name), attributes, children);
const s = (name, attributes = {}, ...children) => fillElement(document.createElementNS(NS, name), attributes, children);

const SIDE_COLOUR = { A: "var(--a)", B: "var(--b)", "": "var(--past)" };
const colourOf = (row) => SIDE_COLOUR[row.side];

// Steps people count time in, in seconds.
const TIME_STEPS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400];

function niceStep(rough) {
  const power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].find((step) => step * power >= rough) * power;
}

/** A scale from values to pixels, with its ticks. kind: time (seconds), hours, count, share. */
function scale(kind, low, high, from, to, { log = false, ticks = 6 } = {}) {
  if (log) {
    const first = Math.max(low, 0.05), a = Math.log(first), span = Math.log(Math.max(high, first * 1.5)) - a;
    const place = (value) => from + ((Math.log(Math.max(value, first)) - a) / span) * (to - from);
    const all = TIME_STEPS.filter((step) => step >= first * 0.999 && step <= high * 1.001);
    const every = Math.ceil(all.length / (ticks + 2));
    return { place, ticks: all.filter((_, i) => i % every === 0), kind, invert: (at) => Math.exp(a + ((at - from) / (to - from)) * span) };
  }
  const span = Math.max(high - low, 1e-9);
  const step = kind === "time" ? TIME_STEPS.find((size) => span / size <= ticks) ?? 86400 : niceStep(span / ticks);
  const top = kind === "share" ? 1 : high;
  const place = (value) => from + ((value - low) / Math.max(top - low, 1e-9)) * (to - from);
  const marks = [];
  for (let value = Math.ceil(low / step) * step; value <= top * 1.0001; value += step) marks.push(value);
  return { place, ticks: marks, kind, invert: (at) => low + ((at - from) / (to - from)) * (top - low) };
}

function tickText(kind, value) {
  if (kind === "time") return value === 0 ? "0" : value < 60 ? `${+value.toFixed(2)} s` : value < 7200 ? `${+(value / 60).toFixed(1)} min` : `${+(value / 3600).toFixed(1)} h`;
  if (kind === "hours") return `${value.toLocaleString("en-GB")} h`;
  if (kind === "share") return `${Math.round(value * 100)} %`;
  return value >= 10000 ? `${+(value / 1000).toFixed(1)}K` : `${+value.toFixed(2)}`;
}

function timeTicks(low, high, count) {
  const span = high - low, days = span / DAY;
  const step = days > 2 ? [1, 2, 3, 7, 14, 28].map((n) => n * DAY).find((size) => span / size <= count) ?? 28 * DAY
    : [1, 2, 3, 6, 12].map((n) => n * 3600e3).find((size) => span / size <= count) ?? DAY;
  const marks = [];
  for (let at = Math.ceil(low / step) * step; at <= high; at += step) marks.push(at);
  const text = (at) => (days > 2 ? dayText(at) : new Date(at).toISOString().slice(11, 16));
  return marks.map((at) => ({ at, text: text(at) }));
}

/** Many round dots as one element: zero-length strokes with round ends. */
function dots(points, radius, colour, opacity = 1) {
  const d = points.map(([x, y]) => `M${x.toFixed(1)} ${y.toFixed(1)}h0`).join("");
  return s("path", { d, stroke: colour, "stroke-width": 2 * radius, "stroke-linecap": "round", "stroke-opacity": opacity, fill: "none" });
}

/** Vertical offsets that let dots of one radius sit beside each other without touching; xs ascending. */
function swarm(xs, radius) {
  const gap = 2 * radius + 0.7, out = [];
  let first = 0;
  xs.forEach((x, i) => {
    while (x - xs[first] >= gap) first++;
    const near = [];
    for (let j = first; j < i; j++) near.push([out[j], Math.sqrt(Math.max(0, gap * gap - (x - xs[j]) ** 2))]);
    const options = near.flatMap(([at, reach]) => [at + reach, at - reach]).concat(0).sort((a, b) => Math.abs(a) - Math.abs(b));
    out.push(options.find((option) => near.every(([at, reach]) => Math.abs(option - at) >= reach - 0.01)));
  });
  return out;
}

/** `text` cut to about `pixels` wide, the whole of it in a tooltip of its own. */
function label(text, pixels, attributes) {
  const most = Math.max(4, Math.floor(pixels / 6.3));
  const cut = text.length > most ? `${text.slice(0, Math.ceil(most * 0.6) - 1)}…${text.slice(text.length - Math.floor(most * 0.4))}` : text;
  return s("text", attributes, cut, s("title", {}, text));
}

const tip = document.getElementById("tip");
function showTip(lines, x, y) {
  tip.replaceChildren(...lines.map(([kind, name, value]) => {
    if (kind === "title") return h("p", { class: "tip-title" }, name);
    if (kind === "note") return h("p", { class: "tip-note" }, name);
    return h("p", { class: "tip-row" }, kind && h("i", { style: `background:${kind}` }), h("b", {}, value), h("span", {}, name));
  }));
  tip.hidden = false;
  const box = tip.getBoundingClientRect(), wide = document.documentElement.clientWidth;
  tip.style.left = `${Math.max(8, x + 16 + box.width > wide - 8 ? x - box.width - 14 : x + 16)}px`;
  tip.style.top = `${Math.max(8, Math.min(y + 14, innerHeight - box.height - 8))}px`;
}
const hideTip = () => { tip.hidden = true; };

/** The lines a tooltip shows for one measured run. */
function about(row) {
  const ab = row.kind === "ab";
  return [
    ["title", ab ? testName(row.test) : row.step ? `${row.job} › ${row.step}` : row.job],
    [colourOf(row), ab ? `side ${row.side}, ${row.side === "A" ? "today" : "with the change"}` : row.workflow, duration(row.sec)],
    ["", ab ? `pair ${row.block + 1}, run ${row.position + 1}` : "started", stamp(row.at)],
    ...(row.queue === null ? [] : [["", "waited in the queue", duration(row.queue)]]),
    ["", ab ? "free memory before it" : `Minecraft ${row.version}`, ab ? (row.ram ? `${number(row.ram)} MB` : "?") : row.result],
    ...(row.href ? [["note", "Click to open it on GitHub"]] : []),
  ];
}

/** Where a centred axis label sits so that it stays inside the drawing. */
function insideEdges(text, x, width) {
  const half = text.length * 3.6;
  return x + half > width ? { x: width, "text-anchor": "end" } : x < half ? { x: 0, "text-anchor": "start" } : { x, "text-anchor": "middle" };
}

class Chart {
  /** marks: {x, y, r} dots, {x, y, w, h} boxes or {x, column: true} whole columns, each with tip() and maybe href. */
  constructor(host, width, height, name) {
    this.width = width;
    this.height = height;
    this.marks = [];
    this.at = -1;
    this.ring = s("g", { class: "ring" });
    this.svg = s("svg", {
      width, height, viewBox: `0 0 ${width} ${height}`, role: "img", tabindex: 0, "aria-label": `${name}. Use the arrow keys to read each mark.`,
      onpointermove: (event) => this.point(event), onpointerleave: () => this.leave(), onblur: () => this.leave(),
      onkeydown: (event) => this.key(event), onclick: () => this.open(),
    });
    host.append(this.svg);
  }

  add(...nodes) { this.svg.append(...nodes); return this; }

  /** Gridlines and labels under the plot; the value axis runs sideways. */
  axisX(axis, top, bottom, title = "") {
    for (const value of axis.ticks) {
      const x = axis.place(value);
      this.add(s("line", { x1: x, x2: x, y1: top, y2: bottom, class: value === 0 ? "base" : "grid" }),
        s("text", { ...insideEdges(tickText(axis.kind, value), x, this.width), y: bottom + 17, class: "tick" }, tickText(axis.kind, value)));
    }
    if (title) this.add(s("text", { x: axis.place(axis.ticks[0] ?? 0), y: bottom + 34, class: "axis-title" }, title));
  }

  axisY(axis, left, right) {
    for (const value of axis.ticks) {
      const y = axis.place(value);
      this.add(s("line", { x1: left, x2: right, y1: y, y2: y, class: value === 0 ? "base" : "grid" }),
        s("text", { x: left - 8, y: y + 4, class: "tick", "text-anchor": "end" }, tickText(axis.kind, value)));
    }
  }

  axisTime(low, high, left, right, bottom) {
    const place = (at) => left + ((at - low) / Math.max(1, high - low)) * (right - left);
    for (const { at, text } of timeTicks(low, high, Math.max(2, Math.floor((right - left) / 74)))) {
      this.add(s("line", { x1: place(at), x2: place(at), y1: bottom, y2: bottom + 5, class: "base" }),
        s("text", { ...insideEdges(text, place(at), this.width), y: bottom + 18, class: "tick" }, text));
    }
    this.add(s("line", { x1: left, x2: right, y1: bottom, y2: bottom, class: "base" }));
    return place;
  }

  done() { this.add(this.ring); return this; }

  find(x, y) {
    let best = -1, distance = 26;
    this.marks.forEach((mark, i) => {
      const away = mark.column ? Math.abs(mark.x - x)
        : mark.w !== undefined ? (x >= mark.x - 2 && x <= mark.x + mark.w + 2 && y >= mark.y - 1 && y <= mark.y + mark.h + 1 ? 0 : Infinity)
        : Math.hypot(mark.x - x, mark.y - y);
      if (away < distance) { distance = away; best = i; }
    });
    return best;
  }

  point(event) {
    const box = this.svg.getBoundingClientRect();
    this.show(this.find(event.clientX - box.left, event.clientY - box.top), event.clientX, event.clientY);
  }

  show(index, x, y) {
    if (index < 0) return this.leave();
    const mark = this.marks[index];
    this.svg.style.cursor = mark.href ? "pointer" : "default";
    if (index !== this.at) {
      this.at = index;
      this.ring.replaceChildren(mark.column ? s("line", { x1: mark.x, x2: mark.x, y1: mark.top, y2: mark.bottom, class: "cross" })
        : mark.w !== undefined ? s("rect", { x: mark.x - 2, y: mark.y - 2, width: mark.w + 4, height: mark.h + 4, rx: 5, class: "halo" })
        : s("circle", { cx: mark.x, cy: mark.y, r: (mark.r ?? 4) + 3, class: "halo" }));
    }
    showTip(mark.tip(), x, y);
  }

  leave() { this.at = -1; this.ring.replaceChildren(); hideTip(); }

  key(event) {
    const move = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (event.key === "Enter") return this.open();
    if (!move || !this.marks.length) return undefined;
    event.preventDefault();
    const next = (this.at + move + this.marks.length) % this.marks.length, box = this.svg.getBoundingClientRect(), mark = this.marks[next];
    this.show(next, box.left + mark.x + (mark.w ?? 0), box.top + (mark.y ?? mark.top));
    document.getElementById("spoken").textContent = tip.innerText;
    return undefined;
  }

  open() {
    const href = this.marks[this.at]?.href;
    if (href?.startsWith("https://github.com/")) window.open(href, "_blank", "noopener");
  }
}
