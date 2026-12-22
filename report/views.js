// The views. Each takes the filtered rows and draws them into `host`; all of them read the same rows.
const SIDES = ["A", "B"];
const MOST_PANELS = 6;

/** One titled panel per group, as many as fit a page; draw(host, group) fills each. */
function panels(host, groups, draw, wide = false) {
  const shown = groups.slice(0, MOST_PANELS);
  const grid = h("div", { class: shown.length === 1 || wide ? "panels one" : "panels" });
  host.append(grid);
  for (const group of shown) {
    const box = h("section", { class: "panel" }, h("h4", { title: group.name }, group.name), h("p", { class: "sub" }, summaryOf(group.rows)));
    grid.append(box);
    draw(box, group);
  }
  if (groups.length > shown.length) host.append(h("p", { class: "note" }, `Showing the ${shown.length} that cost the most of ${groups.length}. Filter by workflow, job or step to see others.`));
}

function summaryOf(rows) {
  const sides = SIDES.map((side) => rows.filter((row) => row.side === side));
  if (rows[0].kind === "ab" && sides.every((side) => side.length)) {
    const [a, b] = sides.map((side) => quantiles(side, [0.5])[0]);
    return `A ${duration(a)}, B ${duration(b)}: ${(a / b).toFixed(1)}× as fast, ${sides[0].length} + ${sides[1].length} runs`;
  }
  return `typically ${duration(quantiles(rows, [0.5])[0])}, ${number(sum(rows, (row) => row.weight))} runs`;
}

const longest = (rows) => rows.reduce((most, row) => Math.max(most, row.sec), 0);
const shortest = (rows) => rows.reduce((least, row) => Math.min(least, row.sec), Infinity);

/** The dashed line where a job counts as very long, when the plot reaches it. */
function limitLine(chart, axis, from, to, sideways, rows) {
  if (rows[0]?.kind !== "past" || longest(rows) < LONG) return;
  const at = axis.place(LONG);
  chart.add(s("line", sideways ? { x1: at, x2: at, y1: from, y2: to, class: "limit" } : { x1: from, x2: to, y1: at, y2: at, class: "limit" }),
    s("text", sideways ? { ...(at + 130 > chart.width ? { x: at - 5, "text-anchor": "end" } : { x: at + 5 }), y: from + 10, class: "limit-text" } : { x: to, y: at - 5, class: "limit-text", "text-anchor": "end" }, `very long: ${DATA.coverage.long_minutes} min`));
}

function lineView(host, rows, state) {
  const groups = grouped(rows, groupBy(state));
  const draw = state.data === "ab" ? orderLines : dayLines;
  panels(host, groups, (box, group) => draw(box, group, state));
}

function orderLines(box, group, state) {
  const width = box.clientWidth, height = 250, [left, right, top, bottom] = [62, width - 14, 14, height - 40];
  const chart = new Chart(box, width, height, group.name);
  const axis = scale("time", state.log ? shortest(group.rows) * 0.9 : 0, longest(group.rows) * 1.05, bottom, top, { log: state.log, ticks: 5 });
  chart.axisY(axis, left, right);
  const runs = [...group.rows].sort((a, b) => a.at - b.at), place = (i) => left + 12 + (i / Math.max(1, runs.length - 1)) * (right - left - 24);
  for (const side of SIDES) {
    const points = runs.map((row, i) => [place(i), axis.place(row.sec), row]).filter(([, , row]) => row.side === side);
    chart.add(s("path", { d: points.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join(""), class: "stroke", stroke: SIDE_COLOUR[side] }),
      dots(points, 6, "var(--surface)"), dots(points, 4, SIDE_COLOUR[side]));
    chart.marks.push(...points.map(([x, y, row]) => ({ x, y, r: 4, tip: () => about(row), href: row.href })));
  }
  chart.marks.sort((a, b) => a.x - b.x);
  chart.add(s("line", { x1: left, x2: right, y1: bottom, y2: bottom, class: "base" }), s("text", { x: left, y: bottom + 20, class: "axis-title" }, "runs in order, first to last"));
  chart.done();
}

function dayLines(box, group, state) {
  const width = box.clientWidth, height = 236, [left, right, top, bottom] = [62, width - 14, 14, height - 30];
  const days = new Map();
  for (const row of group.rows) {
    const day = Math.floor(row.at / DAY) * DAY;
    if (!days.has(day)) days.set(day, []);
    days.get(day).push(row);
  }
  const line = [...days].sort(([a], [b]) => a - b).map(([day, members]) => {
    const [middle, slow] = quantiles(members, [0.5, 0.9]);
    return { day, middle, slow, runs: sum(members, (row) => row.weight), members };
  });
  const sample = thin(group.rows, 1500), top90 = Math.max(...line.map((point) => point.slow));
  const axis = scale("time", state.log ? shortest(group.rows) : 0, Math.max(top90 * 1.15, line.length < 3 ? longest(group.rows) : 0), bottom, top, { log: state.log, ticks: 5 });
  const chart = new Chart(box, width, height, group.name);
  chart.axisY(axis, left, right);
  const place = chart.axisTime(line[0].day, line.at(-1).day + DAY, left, right, bottom);
  const inside = (y) => Math.max(top - 6, Math.min(bottom, y));
  chart.add(dots(sample.filter((row) => axis.place(row.sec) >= top - 6).map((row) => [place(row.at), axis.place(row.sec)]), 1.6, "var(--past)", 0.22));
  const trace = (value) => line.map((point, i) => `${i && point.day - line[i - 1].day <= 2 * DAY ? "L" : "M"}${place(point.day + DAY / 2).toFixed(1)} ${inside(axis.place(point[value])).toFixed(1)}`).join("");
  chart.add(s("path", { d: trace("slow"), class: "stroke thin-line", stroke: "var(--ink-2)" }), s("path", { d: trace("middle"), class: "stroke", stroke: "var(--past)" }));
  if (line.length < 40) chart.add(dots(line.map((point) => [place(point.day + DAY / 2), axis.place(point.middle)]), 4, "var(--past)"));
  if (axis.place(LONG) > top) limitLine(chart, axis, left, right, false, group.rows);
  chart.marks.push(...line.map((point) => ({
    x: place(point.day + DAY / 2), column: true, top, bottom,
    tip: () => [["title", dayText(point.day)], ["var(--past)", "typical (median)", duration(point.middle)], ["var(--ink-2)", "9 of 10 are faster", duration(point.slow)], ["", "runs that day", number(point.runs)]],
  })));
  chart.done();
}

function barsView(host, rows, state) {
  const by = groupBy(state), ab = state.data === "ab", measure = ab && state.measure === "total" ? "median" : state.measure;
  const [name, kind, value] = MEASURES[measure];
  const groups = grouped(rows, by).map((group) => ({
    ...group, bars: (ab ? SIDES : [""]).map((side) => ({ side, rows: ab ? group.rows.filter((row) => row.side === side) : group.rows })).filter((bar) => bar.rows.length)
      .map((bar) => ({ ...bar, value: value(bar.rows) })),
  })).sort((a, b) => (ab ? 0 : b.bars[0].value - a.bars[0].value));
  const shown = groups.slice(0, 18), width = host.clientWidth, narrow = width < 640;
  const names = narrow ? 0 : Math.min(360, width * 0.36), left = names + 6, right = width - 84;
  const thick = ab ? 13 : 16, gap = 2, head = narrow ? 18 : 0;
  const pitch = shown.map((group) => head + group.bars.length * (thick + gap) + 13), height = sum(pitch, (size) => size) + 42;
  const chart = new Chart(host, width, height, `${name} by ${GROUPS[by][0].toLowerCase()}`);
  const axis = scale(kind, 0, Math.max(...shown.flatMap((group) => group.bars.map((bar) => bar.value))) || 1, left, right, { ticks: narrow ? 3 : 7 });
  chart.axisX(axis, 0, height - 36);
  let y = 6;
  shown.forEach((group, i) => {
    chart.add(label(group.name, narrow ? width - 10 : names, { x: narrow ? left : 0, y: narrow ? y + 11 : y + (group.bars.length * (thick + gap)) / 2 + 4, class: "name" }));
    group.bars.forEach((bar, j) => {
      const at = y + head + j * (thick + gap), long = Math.max(1.5, axis.place(bar.value) - left), round = Math.min(4, long / 2);
      chart.add(s("path", { d: `M${left} ${at}h${long - round}q${round} 0 ${round} ${round}v${thick - 2 * round}q0 ${round} ${-round} ${round}h${round - long}z`, fill: SIDE_COLOUR[bar.side] }),
        s("text", { x: left + long + 7, y: at + thick / 2 + 4, class: "value" }, AMOUNT[kind](bar.value)));
      chart.marks.push({
        x: left, y: at, w: long, h: thick,
        tip: () => [["title", group.name], [SIDE_COLOUR[bar.side], ab ? `side ${bar.side}, ${name.toLowerCase()}` : name.toLowerCase(), AMOUNT[kind](bar.value)],
          ...["median", "p90", "max", "count"].filter((other) => other !== measure).map((other) => ["", MEASURES[other][0].toLowerCase(), AMOUNT[MEASURES[other][1]](MEASURES[other][2](bar.rows))])],
      });
    });
    y += pitch[i];
  });
  chart.done();
  if (groups.length > shown.length) host.append(h("p", { class: "note" }, `The first ${shown.length} of ${groups.length}. The table lists them all.`));
}

const SCATTER_X = {
  start: ["when it started", (row) => row.at],
  queue: ["time it waited in the queue", (row) => row.queue],
  hour: ["hour of the day, UTC", (row) => (row.at % DAY) / 3600e3],
  ram: ["free memory before the run, MB", (row) => row.ram ?? null],
};

function scatterView(host, rows, state) {
  const [title, value] = SCATTER_X[state.x], known = rows.filter((row) => value(row) !== null);
  if (!known.length) return empty(host, state.x === "queue" ? "GitHub gives queue times only for the runs read through its slower API: the nightly builds and a sample of recent checks." : "These runs don't have that number.");
  const drawn = thin(known, 9000), width = host.clientWidth, height = Math.max(340, Math.min(520, width * 0.5)), [left, right, top, bottom] = [62, width - 16, 16, height - 44];
  const chart = new Chart(host, width, height, `Duration against ${title}`);
  const axis = scale("time", state.log ? shortest(drawn) : 0, longest(drawn) * 1.03, bottom, top, { log: state.log, ticks: 7 });
  chart.axisY(axis, left, right);
  const values = drawn.map(value), low = values.reduce((a, b) => Math.min(a, b)), high = values.reduce((a, b) => Math.max(a, b));
  let place;
  if (state.x === "start") place = chart.axisTime(low, high, left, right, bottom);
  else {
    const across = scale(state.x === "queue" ? "time" : "count", 0, state.x === "hour" ? 24 : high || 1, left, right, { ticks: 8 });
    chart.axisX(across, bottom, bottom + 5);
    chart.add(s("line", { x1: left, x2: right, y1: bottom, y2: bottom, class: "base" }));
    ({ place } = across);
  }
  chart.add(s("text", { x: left, y: height - 6, class: "axis-title" }, title));
  const radius = drawn.length > 2500 ? 2.2 : drawn.length > 500 ? 3 : 4.5, faint = drawn.length > 2500 ? 0.35 : drawn.length > 500 ? 0.55 : 0.9;
  for (const side of state.data === "ab" ? SIDES : [""]) {
    const points = drawn.filter((row) => row.side === side).map((row) => [place(value(row)), axis.place(row.sec)]);
    chart.add(dots(points, radius, SIDE_COLOUR[side], faint));
  }
  limitLine(chart, axis, left, right, false, drawn);
  chart.marks = drawn.map((row) => ({ x: place(value(row)), y: axis.place(row.sec), r: radius, tip: () => about(row), href: row.href })).sort((a, b) => a.x - b.x);
  chart.done();
  if (drawn.length < known.length) host.append(h("p", { class: "note" }, `${number(drawn.length)} of ${number(known.length)} measured runs drawn, evenly spread.`));
  return undefined;
}

/** Rows of a plot with one line of marks per group (and side): name on the left, time running right. */
function lanes(host, rows, state, name, laneHeight, draw) {
  const ab = state.data === "ab", groups = grouped(rows, groupBy(state)), shown = groups.slice(0, 12), width = host.clientWidth, narrow = width < 640;
  const names = narrow ? 0 : Math.min(330, width * 0.34), left = names + 26, right = width - 20;
  const axis = scale("time", state.log ? shortest(rows) : 0, longest(shown.flatMap((group) => group.rows)) * 1.02, left, right, { log: state.log, ticks: narrow ? 4 : 8 });
  const lines = shown.flatMap((group) => (ab ? SIDES : [""]).map((side) => ({ group, side, rows: ab ? group.rows.filter((row) => row.side === side) : group.rows })).filter((line) => line.rows.length))
    .map((line) => ({ ...line, ...laneHeight(line.rows, axis) }));
  const head = narrow ? 20 : 0;
  let y = 8;
  const places = lines.map((line, i) => {
    const first = i === 0 || lines[i - 1].group !== line.group;
    y += (first ? head + (i ? 12 : 0) : 0) + line.half;
    const at = y;
    y += line.half + 4;
    return { ...line, at, first };
  });
  const height = y + 42, chart = new Chart(host, width, height, `${name}, one line per ${GROUPS[groupBy(state)][0].toLowerCase()}`);
  chart.axisX(axis, 0, y + 4);
  for (const line of places) {
    if (line.first) chart.add(label(line.group.name, narrow ? width - 10 : names - (ab ? 14 : 0), { x: 0, y: narrow ? line.at - line.half - 6 : line.at + 4, class: "name" }));
    if (ab) chart.add(s("text", { x: left - 18, y: line.at + 4, class: "side", "text-anchor": "middle" }, line.side));
    draw(chart, axis, line);
  }
  limitLine(chart, axis, 0, y + 4, true, rows);
  chart.done();
  if (groups.length > shown.length) host.append(h("p", { class: "note" }, `The ${shown.length} that cost the most of ${groups.length}. Filter to see others.`));
}

function beesView(host, rows, state) {
  let cut = 0;
  lanes(host, rows, state, "Every run as a dot", (members, axis) => {
    const drawn = thin(members, 300).sort((a, b) => a.sec - b.sec);
    cut += members.length - drawn.length;
    const xs = drawn.map((row) => axis.place(row.sec));
    let radius = members.length < 60 ? 5 : members.length < 200 ? 4 : 3, ys = swarm(xs, radius);
    const reach = () => ys.reduce((most, value) => Math.max(most, Math.abs(value)), 0);
    // A swarm's height grows with the square of the dot size, so one or two corrections are enough.
    for (let tries = 0; tries < 2 && reach() > 74; tries++) { radius = Math.max(1.3, radius * Math.sqrt(70 / reach())); ys = swarm(xs, radius); }
    return { half: Math.max(13, reach() + radius + 2), drawn, xs, ys, radius };
  }, (chart, axis, line) => {
    const middle = axis.place(quantiles(line.rows, [0.5])[0]);
    chart.add(dots(line.xs.map((x, i) => [x, line.at + line.ys[i]]), line.radius, SIDE_COLOUR[line.side], 0.85),
      s("line", { x1: middle, x2: middle, y1: line.at - line.half, y2: line.at + line.half, class: "median" }));
    chart.marks.push(...line.drawn.map((row, i) => ({ x: line.xs[i], y: line.at + line.ys[i], r: line.radius, tip: () => about(row), href: row.href })));
  });
  host.append(h("p", { class: "note" }, `One dot per run; the upright line is the median.${cut ? ` ${number(cut)} more runs are left out so the dots stay readable.` : ""}`));
}

function boxView(host, rows, state) {
  lanes(host, rows, state, "Spread of the durations", () => ({ half: 13 }), (chart, axis, line) => {
    const [low, first, middle, third, high] = quantiles(line.rows, [0.05, 0.25, 0.5, 0.75, 0.95]), at = line.at, colour = SIDE_COLOUR[line.side];
    const outside = thin(line.rows.filter((row) => row.sec < low || row.sec > high), 160), x = (value) => axis.place(value);
    chart.add(s("path", { d: `M${x(low)} ${at}H${x(first)}M${x(third)} ${at}H${x(high)}M${x(low)} ${at - 5}v10M${x(high)} ${at - 5}v10`, class: "whisker", stroke: colour }),
      s("rect", { x: x(first), y: at - 9, width: Math.max(2, x(third) - x(first)), height: 18, rx: 3, fill: colour, "fill-opacity": 0.22 }),
      s("line", { x1: x(middle), x2: x(middle), y1: at - 9, y2: at + 9, stroke: colour, "stroke-width": 3 }), dots(outside.map((row) => [x(row.sec), at]), 2, colour, 0.5));
    chart.marks.push(...outside.map((row) => ({ x: x(row.sec), y: at, r: 2, tip: () => about(row), href: row.href })), {
      x: x(first), y: at - 11, w: Math.max(4, x(third) - x(first)), h: 22,
      tip: () => [["title", line.group.name], [colour, line.side ? `side ${line.side}, median` : "median", duration(middle)], ["", "half of the runs", `${duration(first)} to ${duration(third)}`],
        ["", "9 of 10 runs", `${duration(low)} to ${duration(high)}`], ["", "runs", number(sum(line.rows, (row) => row.weight))]],
    });
  });
  host.append(h("p", { class: "note" }, "Box: the middle half of the runs, with the median. Whiskers: 9 of 10 runs. Dots: the rest."));
}

/** Bin edges shared by both sides: even steps, or even ratios on a log scale. */
function bins(rows, log, most) {
  const low = shortest(rows), high = longest(rows);
  if (log) {
    const first = Math.max(low, 0.05), ratio = Math.max(high / first, 1.01) ** (1 / most);
    return Array.from({ length: most + 1 }, (_, i) => first * ratio ** i);
  }
  const spread = rows[0].kind === "ab" ? low * 0.98 : 0, rough = (high - spread) / most;
  const step = TIME_STEPS.find((size) => size >= rough) ?? 86400, from = Math.floor(spread / step) * step, edges = [from];
  while (edges.at(-1) <= high) edges.push(edges.at(-1) + step);
  return edges;
}

function histogramView(host, rows, state) {
  panels(host, grouped(rows, groupBy(state)), (box, group) => {
    const ab = state.data === "ab", width = box.clientWidth, height = ab ? 290 : 230, [left, right, top, bottom] = [46, width - 12, 12, height - 40];
    const edges = bins(group.rows, state.log, width > 700 ? 40 : 24), chart = new Chart(box, width, height, group.name);
    const index = (value) => { let i = edges.findIndex((edge) => edge > value) - 1; if (i < 0) i = edges.length - 2; return i; };
    const columns = (ab ? SIDES : [""]).map((side) => {
      const heights = new Array(edges.length - 1).fill(0);
      for (const row of group.rows) if (row.side === side) heights[index(row.sec)] += row.weight;
      return { side, heights };
    });
    const most = Math.max(...columns.flatMap((column) => column.heights)), middle = ab ? (top + bottom) / 2 : bottom;
    const x = scale("time", edges[0], edges.at(-1), left, right, { log: state.log, ticks: width > 700 ? 9 : 5 });
    chart.axisX(x, bottom, bottom + 5);
    columns.forEach(({ side, heights }, down) => {
      const axis = scale("count", 0, most, middle, down ? bottom : top, { ticks: ab ? 2 : 4 });
      chart.axisY(axis, left, right);
      heights.forEach((count, i) => {
        if (!count) return;
        const from = x.place(edges[i]) + 1, wide = Math.max(1.5, x.place(edges[i + 1]) - from - 1), to = axis.place(count);
        const y = Math.min(middle, to), tall = Math.max(1.5, Math.abs(to - middle));
        chart.add(s("rect", { x: from, y, width: wide, height: tall, rx: Math.min(3, wide / 3), fill: SIDE_COLOUR[side] }));
        chart.marks.push({ x: from, y, w: wide, h: tall, tip: () => [["title", `${duration(edges[i])} to ${duration(edges[i + 1])}`], [SIDE_COLOUR[side], side ? `runs of side ${side}` : "runs", number(count)]] });
      });
    });
    if (ab) chart.add(s("text", { x: right, y: top + 10, class: "side", "text-anchor": "end" }, "A, today"), s("text", { x: right, y: bottom - 6, class: "side", "text-anchor": "end" }, "B, with the change"));
    chart.add(s("line", { x1: left, x2: right, y1: middle, y2: middle, class: "base" }), s("text", { x: left, y: height - 4, class: "axis-title" }, "how long it took; height: number of runs"));
    chart.done();
  });
}

function shareView(host, rows, state) {
  panels(host, grouped(rows, groupBy(state)), (box, group) => {
    const ab = state.data === "ab", width = box.clientWidth, height = 236, [left, right, top, bottom] = [52, width - 16, 14, height - 40];
    const chart = new Chart(box, width, height, group.name), high = ab ? longest(group.rows) * 1.05 : quantiles(group.rows, [0.995])[0] * 1.05;
    const x = scale("time", state.log ? shortest(group.rows) : 0, high, left, right, { log: state.log, ticks: width > 700 ? 9 : 5 }), y = scale("share", 0, 1, bottom, top, { ticks: 4 });
    chart.axisY(y, left, right);
    chart.axisX(x, bottom, bottom + 5);
    const sides = (ab ? SIDES : [""]).map((side) => ({ side, sorted: group.rows.filter((row) => row.side === side).sort((a, b) => a.sec - b.sec) })).filter(({ sorted }) => sorted.length);
    for (const { side, sorted } of sides) {
      const all = sum(sorted, (row) => row.weight);
      let seen = 0, d = `M${left} ${bottom}`;
      for (const row of sorted) {
        if (row.sec > high) break;
        d += `H${x.place(row.sec).toFixed(1)}`;
        seen += row.weight;
        d += `V${y.place(seen / all).toFixed(1)}`;
      }
      chart.add(s("path", { d: `${d}H${right}`, class: "stroke", stroke: SIDE_COLOUR[side] }));
    }
    const done = (sorted, limit) => sum(sorted.filter((row) => row.sec <= limit), (row) => row.weight) / sum(sorted, (row) => row.weight);
    for (let i = 0; i <= 60; i++) {
      const at = left + (i / 60) * (right - left), limit = x.invert(at);
      chart.marks.push({ x: at, column: true, top, bottom, tip: () => [["title", `Finished within ${duration(limit)}`], ...sides.map(({ side, sorted }) => [SIDE_COLOUR[side], side ? `of side ${side}` : "of the runs", `${Math.round(done(sorted, limit) * 100)} %`])] });
    }
    chart.done();
  });
}

function heatView(host, rows, state) {
  const groups = grouped(rows, groupBy(state)).slice(0, 14), width = host.clientWidth, narrow = width < 640, names = narrow ? 0 : Math.min(330, width * 0.34);
  const low = Math.floor(rows.reduce((least, row) => Math.min(least, row.at), Infinity) / DAY), high = Math.floor(rows.reduce((most, row) => Math.max(most, row.at), 0) / DAY);
  const left = names + 8, right = width - 8, days = high - low + 1, wide = Math.min(26, (right - left) / days), tall = 22, head = narrow ? 18 : 0, height = groups.length * (tall + 3 + head) + 34;
  const chart = new Chart(host, width, height, "Typical duration per day");
  groups.forEach((group, line) => {
    const y = line * (tall + 3 + head) + head, cells = new Map();
    for (const row of group.rows) {
      const day = Math.floor(row.at / DAY);
      if (!cells.has(day)) cells.set(day, []);
      cells.get(day).push(row);
    }
    const found = [...cells].sort(([a], [b]) => a - b).map(([day, members]) => ({ day, members, middle: quantiles(members, [0.5])[0] })), most = Math.max(...found.map((cell) => cell.middle));
    chart.add(label(group.name, narrow ? width - 10 : names, { x: 0, y: narrow ? y - 5 : y + 15, class: "name" }));
    for (const { day, members, middle } of found) {
      const x = left + (day - low) * wide;
      chart.add(s("rect", { x, y, width: Math.max(1.5, wide - 1.5), height: tall, rx: 2, fill: `var(--heat-${Math.max(1, Math.ceil((middle / most) * 7))})` }));
      chart.marks.push({ x, y, w: wide - 1.5, h: tall, tip: () => [["title", group.name], ["var(--past)", `typical on ${dayText(day * DAY)}`, duration(middle)], ["", "longest that day", duration(longest(members))], ["", "runs", number(sum(members, (row) => row.weight))]] });
    }
  });
  const ruler = height - 26;
  for (const { at, text } of timeTicks(low * DAY, high * DAY, Math.max(2, Math.floor((days * wide) / 80)))) chart.add(s("text", { ...insideEdges(text, left + (at / DAY - low) * wide, width), y: ruler + 14, class: "tick" }, days > 2 ? text : dayText(at)));
  chart.done();
  host.append(h("p", { class: "note scale" }, "Each line on its own scale: its fastest day", ...[1, 2, 3, 4, 5, 6, 7].map((step) => h("i", { style: `background:var(--heat-${step})` })), "its slowest day. Empty: no run read that day."));
}

function timelineView(host, rows, state) {
  const runs = new Map();
  for (const row of PAST.whole) if (!runs.has(row.run)) runs.set(row.run, []);
  for (const row of PAST.whole) runs.get(row.run).push(row);
  const wanted = [...new Set(rows.map((row) => row.run))].map((run) => {
    const jobs = runs.get(run), began = Math.min(...jobs.map((row) => row.at - (row.queue ?? 0) * 1000)), ended = Math.max(...jobs.map((row) => row.at + row.sec * 1000));
    return { run, jobs, began, long: (ended - began) / 1000 };
  }).filter((entry) => entry.long < 12 * 3600 && entry.jobs.length > 1);
  if (!wanted.length) return empty(host, "No run with several jobs matches these filters.");
  const longFirst = wanted.sort((a, b) => b.long - a.long).slice(0, 60), chosen = longFirst.find((entry) => String(entry.run) === state.run) ?? longFirst.find((entry) => entry.jobs.some((row) => row.queue !== null)) ?? longFirst[0];
  const picker = h("select", { onchange: (event) => change({ run: event.target.value }) }, longFirst.map((entry) => h("option", { value: entry.run, selected: entry === chosen }, `${duration(entry.long)}: ${entry.jobs[0].workflow}, ${stamp(entry.began)}`)));
  host.append(h("label", { class: "picker" }, "Run (longest first) ", picker));
  const jobs = [...chosen.jobs].sort((a, b) => a.at - (a.queue ?? 0) * 1000 - (b.at - (b.queue ?? 0) * 1000)), width = host.clientWidth, narrow = width < 640, names = narrow ? 0 : Math.min(300, width * 0.32), left = names + 8, right = width - 70;
  const head = narrow ? 17 : 0, pitch = 21 + head, height = jobs.length * pitch + 42, axis = scale("time", 0, chosen.long, left, right, { ticks: narrow ? 4 : 9 }), chart = new Chart(host, width, height, "Jobs of one run over time");
  chart.axisX(axis, 0, height - 36);
  jobs.forEach((row, i) => {
    const y = i * pitch + 4 + head, start = (row.at - chosen.began) / 1000, waited = row.queue ?? 0, from = axis.place(start), wide = Math.max(2, axis.place(start + row.sec) - from);
    chart.add(label(row.job, narrow ? width - 10 : names, { x: 0, y: narrow ? y - 4 : y + 11, class: "name" }));
    if (waited > 1) chart.add(s("rect", { x: axis.place(start - waited), y: y + 4, width: Math.max(1, from - axis.place(start - waited) - 2), height: 6, rx: 3, fill: "var(--ink-3)" }));
    chart.add(s("rect", { x: from, y, width: wide, height: 14, rx: 4, fill: "var(--past)" }), s("text", { x: from + wide + 6, y: y + 11, class: "value" }, duration(row.sec, true)));
    chart.marks.push({ x: from, y, w: wide, h: 14, tip: () => [...about(row), ["", "started after", duration(start)]], href: row.href });
  });
  chart.done();
  host.append(h("p", { class: "note" }, "Solid: the job was running. Thin grey: it was waiting for a machine (known only for runs read through GitHub's slower API)."));
  return undefined;
}

function pairsView(host, rows, state) {
  panels(host, grouped(rows, groupBy(state)), (box, group) => {
    const width = Math.min(box.clientWidth, 520), height = 270, [left, right, top, bottom] = [62, width - 74, 16, height - 30], chart = new Chart(box, width, height, group.name);
    const axis = scale("time", state.log ? shortest(group.rows) * 0.95 : 0, longest(group.rows) * 1.04, bottom, top, { log: state.log, ticks: 5 }), xs = { A: left + 44, B: right - 12 };
    chart.axisY(axis, left, right);
    const pairs = new Map();
    for (const row of group.rows) pairs.set(`${row.batch} ${row.block}`, { ...pairs.get(`${row.batch} ${row.block}`), [row.side]: row });
    for (const { A, B } of pairs.values()) {
      if (A && B) chart.add(s("line", { x1: xs.A, y1: axis.place(A.sec), x2: xs.B, y2: axis.place(B.sec), class: "pair" }));
    }
    for (const side of SIDES) {
      const members = group.rows.filter((row) => row.side === side);
      if (!members.length) continue;
      const points = members.map((row) => [xs[side], axis.place(row.sec)]), middle = quantiles(members, [0.5])[0];
      chart.add(dots(points, 6.5, "var(--surface)"), dots(points, 4.5, SIDE_COLOUR[side]), s("text", { x: xs[side], y: bottom + 20, class: "side", "text-anchor": "middle" }, side === "A" ? "A, today" : "B, changed"));
      chart.add(s("text", side === "A" ? { x: xs.A - 14, y: axis.place(middle) + 4, class: "value", "text-anchor": "end" } : { x: xs.B + 12, y: axis.place(middle) + 4, class: "value" }, side === "B" ? duration(middle) : ""));
      chart.marks.push(...members.map((row) => ({ x: xs[side], y: axis.place(row.sec), r: 4.5, tip: () => about(row), href: row.href })));
    }
    chart.done();
  });
}

const COLUMNS = {
  groups: [
    ["name", "Name", (group) => group.name, (value) => value],
    ["side", "Side", (group) => group.side, (value) => value, "ab"],
    ["runs", "Runs", (group) => sum(group.rows, (row) => row.weight), number],
    ["total", "Total time", (group) => sum(group.rows, (row) => row.sec * row.weight) / 3600, hoursText],
    ["median", "Median", (group) => quantiles(group.rows, [0.5])[0], (value) => duration(value)],
    ["p90", "9 of 10 under", (group) => quantiles(group.rows, [0.9])[0], (value) => duration(value)],
    ["max", "Longest", (group) => longest(group.rows), (value) => duration(value)],
    ["long", "Very long", (group) => sum(group.rows.filter((row) => row.sec >= LONG), (row) => row.weight), number, "past"],
  ],
  runs: [
    ["at", "Started", (row) => row.at, stamp],
    ["test", "A/B test", (row) => (row.test ? testName(row.test) : ""), (value) => value, "ab"],
    ["side", "Side", (row) => row.side, (value) => value, "ab"],
    ["workflow", "Workflow", (row) => row.workflow, (value) => value],
    ["job", "Job", (row) => row.job, (value) => value],
    ["step", "Step", (row) => row.step, (value) => value || "whole job"],
    ["sec", "Took", (row) => row.sec, (value) => duration(value)],
    ["queue", "Waited", (row) => row.queue ?? -1, (value) => (value < 0 ? "–" : duration(value)), "past"],
    ["cache", "Cache", (row) => row.cache, (value) => value || "–"],
    ["result", "Result", (row) => row.result, (value) => value],
    ["version", "Version", (row) => row.version, (value) => value],
    ["href", "Run", (row) => row.href, (value) => (value ? h("a", { href: value, target: "_blank", rel: "noopener" }, "open") : "–")],
  ],
};

function tableView(host, rows, state) {
  const columns = COLUMNS[state.rows].filter(([, , , , only]) => !only || only === state.data), [sorted, down] = state.sort.split(" ");
  const by = columns.find(([name]) => name === sorted) ?? columns.find(([name]) => name === "sec" || name === "total") ?? columns[0];
  const items = state.rows === "runs" ? rows : grouped(rows, groupBy(state)).flatMap((group) => (state.data === "ab" ? SIDES : [""]).map((side) => ({ name: group.name, side, rows: state.data === "ab" ? group.rows.filter((row) => row.side === side) : group.rows }))).filter((group) => group.rows.length);
  const values = items.map((item) => [by[2](item), item]), turn = down === "up" ? 1 : -1;
  values.sort(([a], [b]) => turn * (typeof a === "string" ? a.localeCompare(b, "en", { numeric: true }) : a - b));
  const body = h("tbody"), more = h("button", { class: "more", type: "button" });
  let shown = 0;
  const grow = () => {
    for (const [, item] of values.slice(shown, shown + 100)) {
      body.append(h("tr", {}, columns.map(([name, , value, text]) => h("td", { class: typeof value(item) === "number" && name !== "at" ? "num" : name === "side" ? `side-${value(item)}` : "" }, text(value(item))))));
    }
    shown = Math.min(values.length, shown + 100);
    more.textContent = `Show 100 more (${number(shown)} of ${number(values.length)})`;
    more.hidden = shown >= values.length;
  };
  more.addEventListener("click", grow);
  grow();
  const head = columns.map(([name, title]) => {
    const active = name === by[0];
    return h("th", { "aria-sort": active ? (turn < 0 ? "descending" : "ascending") : "none", scope: "col" },
      h("button", { type: "button", onclick: () => change({ sort: `${name} ${active && turn < 0 ? "up" : "down"}` }) }, title, h("span", { class: "arrow", "aria-hidden": "true" }, active ? (turn < 0 ? "↓" : "↑") : "")));
  });
  host.append(h("div", { class: "table-box", tabindex: 0, role: "region", "aria-label": "Measurements as a table" }, h("table", {}, h("thead", {}, h("tr", {}, head)), body)), more);
}

function empty(host, why) {
  host.append(h("div", { class: "empty" }, h("p", {}, why), h("button", { type: "button", onclick: () => reset() }, "Clear the filters")));
}

const VIEWS = {
  bars: { label: "Bars", icon: "M3 5h14M3 10h9M3 15h5", draw: barsView, uses: ["group", "measure"] },
  line: { label: "Line", icon: "M2 14l5-6 4 3 7-8", draw: lineView, uses: ["group", "log"] },
  scatter: { label: "Scatter", icon: "M4 14h.01M7 9h.01M10 12h.01M12 6h.01M16 8h.01M15 3h.01", draw: scatterView, uses: ["x", "log"] },
  bees: { label: "Bees", icon: "M6 10h.01M10 7h.01M10 10.5h.01M10 14h.01M14 10h.01M17 10h.01", draw: beesView, uses: ["group", "log"] },
  box: { label: "Box", icon: "M2 10h4M14 10h4M6 6h8v8H6zM10 6v8", draw: boxView, uses: ["group", "log"] },
  histogram: { label: "Histogram", icon: "M3 17v-4M7 17V8M11 17V4M15 17v-6", draw: histogramView, uses: ["group", "log"] },
  share: { label: "Finished by", icon: "M2 16c6 0 5-12 16-12", draw: shareView, uses: ["group", "log"] },
  heat: { label: "Calendar", icon: "M3 4h4v4H3zM8 4h4v4H8zM13 4h4v4h-4zM3 9h4v4H3zM8 9h4v4H8z", draw: heatView, uses: ["group"], only: "past" },
  timeline: { label: "One run", icon: "M2 5h7M7 10h7M12 15h6", draw: timelineView, uses: [], only: "past" },
  pairs: { label: "Pairs", icon: "M4 5l12 8M4 8l12 6M4 4v5M16 12v3", draw: pairsView, uses: ["group", "log"], only: "ab" },
  table: { label: "Table", icon: "M3 4h14v12H3zM3 8h14M3 12h14M9 4v12", draw: tableView, uses: ["rows"] },
};
