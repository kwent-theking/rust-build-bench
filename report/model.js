// The measurements as plain rows, the filters over them, and weighted statistics.
// Every row: {kind, workflow, job, step, side, at (ms), sec, queue, result, version, weight, href, ...}.
const DATA = JSON.parse(document.getElementById("data").textContent);
const DAY = 86400e3;

function pastRows() {
  const { jobs, steps, names } = DATA;
  let clock = 0;
  const whole = jobs.id.map((id, i) => {
    clock += jobs.started[i];
    const repo = names.repo[jobs.repo[i]];
    return {
      kind: "past", repo, fork: repo !== names.repo[jobs.repo[0]], workflow: names.workflow[jobs.workflow[i]],
      job: names.job[jobs.job[i]], step: "", side: "", at: clock * 1000, sec: jobs.seconds[i],
      queue: jobs.queue[i] < 0 ? null : jobs.queue[i], result: names.result[jobs.result[i]],
      version: names.version[jobs.version[i]], event: names.event[jobs.event[i]], runner: names.runner[jobs.runner[i]],
      cache: names.cache[jobs.cache[i]], weight: jobs.weight[i], run: jobs.run[i],
      href: `https://github.com/${repo}/actions/runs/${jobs.run[i]}/job/${id}`,
    };
  });
  const parts = steps.parent.map((parent, i) => ({
    ...whole[parent], step: names.step[steps.step[i]], sec: steps.seconds[i], queue: null,
    result: names.result[steps.result[i]], weight: steps.weight[i],
  }));
  return { whole, parts };
}

function abRows() {
  return DATA.experiments.flatMap((test) => test.rows.map(([side, block, position, sec, started, status, ram, link, batch]) => ({
    kind: "ab", test, repo: test.project, workflow: test.covers[0]?.workflow ?? "", job: test.covers[0]?.job ?? "",
    step: test.covers[0]?.step ?? "", covers: test.covers, side, at: started * 1000, sec, queue: null,
    result: status ? "failure" : "success", version: "", cache: test.state, weight: 1, block, position, ram, batch,
    href: link,
  })));
}

const PAST = pastRows();
const AB = abRows();
const LONG = DATA.coverage.long_minutes * 60;
const LAST = Date.parse(DATA.coverage.last ?? DATA.made);

const PERIODS = {
  "": ["All dates", () => true],
  day: ["Last 24 hours", (row) => row.at >= LAST - DAY],
  week: ["Last 7 days", (row) => row.at >= LAST - 7 * DAY],
  month: ["Last 30 days", (row) => row.at >= LAST - 30 * DAY],
};

// What a filter compares; an A/B test stands for every CI step it covers.
const covers = (row, field, value) =>
  row.kind === "ab" ? row.covers.some((cover) => cover[field] === value) : row[field] === value;

const FILTERS = {
  period: (row, value) => PERIODS[value][1](row),
  repo: (row, value) => row.repo === value,
  test: (row, value) => row.test?.id === value,
  workflow: (row, value) => covers(row, "workflow", value),
  job: (row, value) => covers(row, "job", value),
  step: (row, value) => value === "*" || covers(row, "step", value),
  side: (row, value) => row.side === value,
  version: (row, value) => row.version === value,
  result: (row, value) => row.result === value,
  long: (row) => row.sec >= LONG,
};

function pool(state) {
  if (state.data === "ab") return AB;
  return state.step ? PAST.parts : PAST.whole;
}

/** The rows that pass every filter, or every filter but one (to list that one's choices). */
function select(state, except = "") {
  const active = Object.entries(FILTERS).filter(([name]) => state[name] && name !== except);
  return pool(except === "step" ? { ...state, step: "*" } : state).filter((row) => active.every(([name, passes]) => passes(row, state[name])));
}

const GROUPS = {
  job: ["Job", (row) => `${row.workflow} › ${row.job}`],
  step: ["Step", (row) => (row.step ? `${row.job} › ${row.step}` : `${row.job} › whole job`)],
  workflow: ["Workflow", (row) => row.workflow],
  version: ["Minecraft version", (row) => row.version],
  result: ["Result", (row) => row.result],
  event: ["What started it", (row) => row.event ?? "A/B test"],
  runner: ["Machine type", (row) => row.runner || "not recorded"],
  cache: ["Cache", (row) => row.cache || "not read from the log"],
  repo: ["Project", (row) => row.repo],
  test: ["A/B test", (row) => (row.test ? `${row.repo}: ${testName(row.test)}` : "")],
};

const testName = (test) => `${test.title}${DATA.experiments.filter((other) => other.id === test.id && other.project === test.project).length > 1 ? ` (${test.state})` : ""}`;

function groupBy(state) {
  if (state.group) return state.group;
  if (state.data === "ab") return "test";
  return state.step === "*" ? "step" : "job";
}

/** Rows by group, the costliest first: [{name, rows, total}]. */
function grouped(rows, by) {
  const found = new Map();
  for (const row of rows) {
    const name = GROUPS[by][1](row);
    if (!found.has(name)) found.set(name, []);
    found.get(name).push(row);
  }
  const groups = [...found].map(([name, members]) => ({ name, rows: members, total: sum(members, (row) => row.sec * row.weight) }));
  return by === "test" ? groups : groups.sort((a, b) => b.total - a.total);
}

const sum = (items, value) => items.reduce((total, item) => total + value(item), 0);

/** Weighted quantiles: a run fetched at random counts for all the runs it stands for. */
function quantiles(rows, shares) {
  const sorted = [...rows].sort((a, b) => a.sec - b.sec);
  const all = sum(sorted, (row) => row.weight);
  if (sorted.every((row) => row.weight === 1)) {
    return shares.map((share) => {
      const at = share * (sorted.length - 1), low = Math.floor(at);
      return sorted[low].sec + (sorted[Math.ceil(at)].sec - sorted[low].sec) * (at - low);
    });
  }
  const found = [];
  let seen = 0, next = 0;
  for (const row of sorted) {
    seen += row.weight;
    while (next < shares.length && seen >= shares[next] * all) found[next++] = row.sec;
  }
  while (next < shares.length) found[next++] = sorted.at(-1).sec;
  return found;
}

const MEASURES = {
  total: ["Total machine time", "hours", (rows) => sum(rows, (row) => row.sec * row.weight) / 3600],
  median: ["Typical (median)", "time", (rows) => quantiles(rows, [0.5])[0]],
  p90: ["Slow (9 of 10 are faster)", "time", (rows) => quantiles(rows, [0.9])[0]],
  max: ["Longest", "time", (rows) => rows.reduce((most, row) => Math.max(most, row.sec), 0)],
  count: ["How often it ran", "count", (rows) => sum(rows, (row) => row.weight)],
};

/** At most `most` of the rows, evenly spread over the order they came in, so a crowded plot stays readable. */
function thin(rows, most) {
  if (rows.length <= most) return rows;
  const stride = rows.length / most;
  return Array.from({ length: most }, (_, i) => rows[Math.floor(i * stride)]);
}

function duration(sec, short = false) {
  if (sec < 10) return `${sec.toFixed(sec < 1 ? 2 : 1)} s`;
  if (sec < 100) return `${Math.round(sec)} s`;
  if (sec < 5400) {
    const minutes = Math.floor(Math.round(sec) / 60), rest = Math.round(sec) % 60;
    return short || !rest ? `${short ? (sec / 60).toFixed(sec < 600 ? 1 : 0) : minutes} min` : `${minutes} min ${rest} s`;
  }
  const hours = Math.floor(Math.round(sec / 60) / 60), minutes = Math.round(sec / 60) % 60;
  return short ? `${(sec / 3600).toFixed(1)} h` : `${hours} h ${minutes} min`;
}

const number = (value) => Math.round(value).toLocaleString("en-GB");
const hoursText = (value) => (value >= 10 ? `${number(value)} h` : `${value.toFixed(1)} h`);
const AMOUNT = { hours: hoursText, time: (value) => duration(value), count: number };
const stamp = (ms) => new Date(ms).toLocaleString("en-GB", { timeZone: "UTC", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) + " UTC";
const dayText = (ms) => new Date(ms).toLocaleDateString("en-GB", { timeZone: "UTC", day: "numeric", month: "short" });
