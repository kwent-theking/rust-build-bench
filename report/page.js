// State, filters and drawing. The state lives in the address, so a view can be bookmarked.
const DEFAULTS = {
  data: AB.length ? "ab" : "past", view: "bars", period: "", repo: "", workflow: "", job: "", step: "", test: "", side: "",
  version: "", result: "", long: "", group: "", measure: "total", x: "start", log: "", rows: "groups", sort: "", run: "",
};
const byId = (id) => document.getElementById(id);
const FIELDS = [
  ["period", "Dates", "All dates", "past"], ["repo", "Project", "All projects"], ["workflow", "Workflow", "All workflows"],
  ["job", "Job", "All jobs"], ["step", "Step", "Whole job"], ["test", "A/B test", "All tests", "ab"],
  ["side", "Side", "A and B", "ab"], ["version", "Version", "All versions", "past"], ["result", "Result", "All results"],
];
const PLAIN_OPTIONS = {
  group: () => [["", "Automatic"], ...Object.entries(GROUPS).filter(([name]) => (name === "test") === false || state.data === "ab").map(([name, [title]]) => [name, title])],
  measure: () => Object.entries(MEASURES).filter(([name]) => state.data === "past" || name !== "total").map(([name, [title]]) => [name, title]),
  x: () => Object.entries(SCATTER_X).filter(([name]) => name !== (state.data === "ab" ? "queue" : "ram")).map(([name, [title]]) => [name, title]),
  rows: () => [["groups", "One line per group"], ["runs", "Every run"]],
};
const OPTION_TITLES = { group: "Group by", measure: "Show", x: "Across", rows: "Lines" };

const available = (view, data) => !VIEWS[view].only || VIEWS[view].only === data;

function read() {
  const given = new URLSearchParams(location.hash.slice(1));
  const found = Object.fromEntries(Object.entries(DEFAULTS).map(([name, usual]) => [name, given.get(name) ?? usual]));
  const allowed = { data: ["past", "ab"], view: Object.keys(VIEWS), period: Object.keys(PERIODS), measure: Object.keys(MEASURES), x: Object.keys(SCATTER_X), rows: Object.keys(COLUMNS), group: ["", ...Object.keys(GROUPS)] };
  for (const [name, values] of Object.entries(allowed)) if (!values.includes(found[name])) found[name] = DEFAULTS[name];
  if (!available(found.view, found.data)) found.view = "bars";
  return found;
}

let state = read();

function change(patch) {
  const next = { ...state };
  if (patch.data && patch.data !== state.data) Object.assign(next, ...FIELDS.map(([name]) => ({ [name]: "" })), { long: "", group: "", sort: "", run: "" });
  if ("workflow" in patch) Object.assign(next, { job: "", step: "" });
  if ("job" in patch && next.step !== "*") next.step = "";
  if ("rows" in patch) next.sort = "";
  Object.assign(next, patch); // last, so that clearing never wipes what the same patch asks for
  if (!available(next.view, next.data)) next.view = "bars";
  state = next;
  const changed = Object.entries(state).filter(([name, value]) => value !== DEFAULTS[name]);
  history.replaceState(null, "", `#${new URLSearchParams(changed)}`);
  render();
}

const noFilters = () => ({ ...Object.fromEntries(FIELDS.map(([name]) => [name, ""])), long: "" });
const reset = () => change(noFilters());

/** The values a filter can take among the rows the other filters leave, the costliest first. */
function choices(name) {
  if (name === "period") return Object.entries(PERIODS).filter(([value]) => value).map(([value, [title]]) => [value, title]);
  const found = new Map();
  for (const row of select(state, name)) {
    const values = name === "test" ? [row.test.id] : row.kind === "ab" && ["workflow", "job", "step"].includes(name) ? row.covers.map((cover) => cover[name]) : [row[name]];
    for (const value of new Set(values)) if (value) found.set(value, (found.get(value) ?? 0) + row.sec * row.weight);
  }
  const title = (value) => (name === "test" ? DATA.experiments.find((test) => test.id === value).title : value);
  const listed = [...found].sort((a, b) => b[1] - a[1]).map(([value]) => [value, title(value)]);
  if (name === "step" && state.data === "past") listed.unshift(["*", "Every step"]);
  return listed;
}

const controls = new Map();
function dropdown(host, name, title, options, value) {
  if (!controls.has(name)) {
    const list = h("select", { onchange: (event) => change({ [name]: event.target.value }) });
    controls.set(name, { list, box: h("label", {}, title, list) });
  }
  const { list, box } = controls.get(name);
  if (value && !options.some(([known]) => known === value)) options.push([value, value]);
  list.replaceChildren(...options.map(([known, text]) => h("option", { value: known }, text)));
  list.value = value;
  if (box.parentNode !== host) host.append(box);
  box.hidden = false;
}

function checkbox(host, name, title) {
  if (!controls.has(name)) {
    const input = h("input", { type: "checkbox", onchange: (event) => change({ [name]: event.target.checked ? "1" : "" }) });
    controls.set(name, { list: input, box: h("label", { class: "check" }, input, title) });
  }
  const { list, box } = controls.get(name);
  list.checked = Boolean(state[name]);
  if (box.parentNode !== host) host.append(box);
  box.hidden = false;
}

const clear = h("button", { type: "button", onclick: reset }, "Clear filters");

function drawControls() {
  for (const { box } of controls.values()) box.hidden = true;
  for (const [name, title, all, only] of FIELDS) {
    if (!only || only === state.data) dropdown(byId("filters"), name, title, [["", name === "step" && state.data === "ab" ? "All steps" : all], ...choices(name)], state[name]);
  }
  if (state.data === "past") checkbox(byId("filters"), "long", `${DATA.coverage.long_minutes} min or longer`);
  byId("filters").append(clear);
  for (const name of VIEWS[state.view].uses) {
    if (name === "log") checkbox(byId("options"), "log", "Log scale");
    else dropdown(byId("options"), name, OPTION_TITLES[name], PLAIN_OPTIONS[name](), name === "measure" && state.data === "ab" && state.measure === "total" ? "median" : state[name]);
  }
  for (const button of byId("sources").children) button.setAttribute("aria-pressed", button.value === state.data);
  for (const button of byId("views").children) {
    button.setAttribute("aria-pressed", button.value === state.view);
    button.hidden = !available(button.value, state.data);
  }
}

function render() {
  hideTip();
  drawControls();
  const rows = select(state), standing = sum(rows, (row) => row.weight);
  byId("shown").replaceChildren(`${number(rows.length)} measured runs${standing > rows.length * 1.01 ? `, standing for about ${number(standing)}` : ""}`,
    ...(state.data === "ab" ? [h("span", { class: "key" }, h("i", { style: "background:var(--a)" }), "A, today", h("i", { style: "background:var(--b)" }), "B, with the change")] : []));
  const plot = byId("plot");
  plot.replaceChildren();
  const inner = h("div");
  plot.append(inner);
  if (rows.length) VIEWS[state.view].draw(inner, rows, state);
  else empty(inner, state.data === "ab" && !AB.length ? "No A/B measurements yet. Run the benchmark, then build this page again." : "No run matches these filters.");
}

function drawGains() {
  const host = byId("gains");
  if (!DATA.experiments.length) {
    host.append(h("p", { class: "note" }, "No A/B measurements yet. Every change will be listed here with its measured speed-up."));
    return;
  }
  for (const test of DATA.experiments) {
    const kept = test.kept === true ? ["kept", "✓ kept"] : test.kept === false ? ["dropped", "✕ dropped"] : ["", "not decided"];
    const ram = test.ram ? `Peak memory ${(test.ram.a / 1024).toFixed(1)} → ${(test.ram.b / 1024).toFixed(1)} GB. ` : "";
    const same = test.same === null ? "outputs not compared" : test.same ? "same output" : "OUTPUT DIFFERS";
    host.append(h("button", { type: "button", class: "gain", onclick: () => { change({ ...noFilters(), data: "ab", test: test.id, repo: test.project, view: "pairs" }); byId("explore-title").scrollIntoView(); } },
      h("span", { class: "times" }, `${test.times.toFixed(test.times < 10 ? 2 : 0)}×`),
      h("span", { class: "what" }, testName(test), h("small", {}, `${test.project}: ${duration(test.a)} → ${duration(test.b)}. ${test.change}`),
        h("small", {}, `95% range ${test.low.toFixed(2)}× to ${test.high.toFixed(2)}×, ${test.rows.length} runs, ${same}${test.failed ? `, ${test.failed} failed` : ""}. ${ram}${test.why}`)),
      h("span", { class: `verdict ${kept[0]}` }, kept[1])));
  }
}

/** Dates as text, days in a row joined: "5 Oct, 25 Nov to 9 Dec". */
function dayRanges(days) {
  const ranges = [];
  for (const at of days.map(Date.parse)) {
    if (ranges.length && at - ranges.at(-1)[1] === DAY) ranges.at(-1)[1] = at;
    else ranges.push([at, at]);
  }
  return ranges.map(([from, to]) => (from === to ? dayText(from) : `${dayText(from)} to ${dayText(to)}`)).join(", ");
}

function drawFrame() {
  const { coverage } = DATA;
  byId("coverage").textContent = coverage.jobs
    ? `${number(coverage.jobs)} past jobs from ${number(coverage.runs_read)} builds, ${coverage.first} to ${coverage.last.slice(0, 10)}, and ${number(AB.length)} A/B runs. Made ${DATA.made.slice(0, 16).replace("T", " ")} UTC.`
    : `${number(AB.length)} A/B runs. Made ${DATA.made.slice(0, 16).replace("T", " ")} UTC.`;
  for (const [value, title] of [["past", "Past builds"], ["ab", "A/B tests"]]) {
    byId("sources").append(h("button", { type: "button", value, onclick: () => change({ data: value }) }, title));
  }
  for (const [value, view] of Object.entries(VIEWS)) {
    byId("views").append(h("button", { type: "button", value, onclick: () => change({ view: value }) }, s("svg", { viewBox: "0 0 20 20", "aria-hidden": "true" }, s("path", { d: view.icon })), view.label));
  }
  const notes = ["A is the build as it is today, B the same build with one change. Both run on the same machine in alternating order.",
    "The 95% range comes from drawing the measured runs again at random 4,000 times. A change whose range reaches 1× has no proven gain."];
  if (coverage.jobs) {
    notes.push(`“Very long” means a job that ran ${coverage.long_minutes} minutes or more: about ${number(coverage.long_jobs)} jobs and ${number(coverage.long_hours)} of ${number(coverage.machine_hours)} machine hours.`,
      `Jobs were read from ${number(coverage.runs_read)} of ${number(coverage.runs_listed)} listed builds. Builds chosen at random count for the ones they stand for, so totals are estimates.`,
      "Jobs that never got a machine are left out: GitHub cancels them after 24 hours, and that time is waiting, not work.",
      `Steps shown are the ones that cost the most, ${Math.round(DATA.steps_share * 100)}% of all step time.`);
    if (coverage.missing_days.length) notes.push(`GitHub returned no builds for ${coverage.missing_days.length} days: ${dayRanges(coverage.missing_days)}. The reason is not known.`);
  }
  byId("notes").append(...notes.map((note) => h("li", {}, note)));
}

function setTheme(dark) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  byId("theme").textContent = dark ? "Light" : "Dark";
}

byId("theme").addEventListener("click", () => setTheme(document.documentElement.dataset.theme !== "dark"));
addEventListener("hashchange", () => { state = read(); render(); });
setTheme(matchMedia("(prefers-color-scheme: dark)").matches);
drawFrame();
drawGains();
render();
let width = byId("plot").clientWidth, waiting = 0;
new ResizeObserver(() => {
  if (byId("plot").clientWidth === width) return;
  width = byId("plot").clientWidth;
  clearTimeout(waiting);
  waiting = setTimeout(render, 120);
}).observe(byId("plot"));
