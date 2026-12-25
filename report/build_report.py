"""Turn the saved measurements into one self-contained HTML file.

    python build_report.py            writes horizon-ci-speed.html beside this script
    python build_report.py --open     and opens it in the browser

Reads the past builds (../data/raw, through ../data/rows.py), the A/B measurements (../bench/results/*.jsonl) and what
was decided about each change (*.verdicts.json beside the results, then ../bench/verdicts.json). Run it again after new measurements and the page shows them.
Names in the data come from other people's workflows, so the page only ever inserts them as text.
"""
import argparse
import base64
import collections
import datetime as dt
import hashlib
import json
import math
import random
import statistics
import sys
import webbrowser
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "data"))
import rows  # noqa: E402

STEPS_PER_KIND = 260  # randomly chosen measurements kept of each step; longer ones than LONG are all kept
STEP_KINDS = 170  # the steps that cost the most in total; the others stay out of the page, their share is stated
LONG_SECONDS = 30 * 60
BOOTSTRAPS = 4000
SEED = 20261222


class Names:
    """Gives every distinct text a number, in order of first use."""

    def __init__(self) -> None:
        self.numbers: dict[str, int] = {}

    def __call__(self, text: str) -> int:
        return self.numbers.setdefault(text, len(self.numbers))

    def list(self) -> list[str]:
        return list(self.numbers)


def read_cache_states(path: Path) -> dict[int, str]:
    return {row["job"]: row["cache"] for row in rows.lines(path)} if path.exists() else {}


def columns_of_jobs(jobs: list[rows.Job], names: dict[str, Names], cache: dict[int, str]) -> dict[str, list[Any]]:
    column: dict[str, list[Any]] = {key: [] for key in (
        "repo", "workflow", "job", "result", "version", "event", "runner", "cache", "weight", "started", "seconds",
        "queue", "run", "id")}
    previous = 0
    for job in jobs:
        column["repo"].append(names["repo"](job.repo))
        column["workflow"].append(names["workflow"](job.workflow))
        column["job"].append(names["job"](job.name))
        column["result"].append(names["result"](job.result))
        column["version"].append(names["version"](job.version))
        column["event"].append(names["event"](job.event))
        column["runner"].append(names["runner"](job.runner))
        column["cache"].append(names["cache"](cache.get(job.job, "")))
        column["weight"].append(round(job.weight, 2))
        column["started"].append(round(job.started - previous))
        previous = round(job.started)
        column["seconds"].append(round(job.seconds))
        column["queue"].append(-1 if job.queue is None else round(job.queue))
        column["run"].append(job.run)
        column["id"].append(job.job)
    return column


def columns_of_steps(jobs: list[rows.Job], names: dict[str, Names]) -> tuple[dict[str, list[Any]], float]:
    """The step measurements to embed, and the share of all step time that their kinds stand for."""
    kinds: dict[tuple[str, str, str], list[tuple[int, rows.Step]]] = collections.defaultdict(list)
    for index, job in enumerate(jobs):
        for step in job.steps:
            if step.seconds > 0:
                kinds[job.workflow, job.name, step.name].append((index, step))
    cost = {kind: sum(step.seconds * jobs[index].weight for index, step in found) for kind, found in kinds.items()}
    chosen = sorted(kinds, key=lambda kind: -cost[kind])[:STEP_KINDS]
    column: dict[str, list[Any]] = {key: [] for key in ("parent", "step", "seconds", "result", "weight")}
    pick = random.Random(SEED)
    for kind in chosen:
        long = [item for item in kinds[kind] if item[1].seconds >= LONG_SECONDS]
        short = [item for item in kinds[kind] if item[1].seconds < LONG_SECONDS]
        kept = pick.sample(short, min(len(short), STEPS_PER_KIND))
        for found, factor in ((long, 1.0), (kept, len(short) / max(1, len(kept)))):
            for index, step in found:
                column["parent"].append(index)
                column["step"].append(names["step"](step.name))
                column["seconds"].append(round(step.seconds))
                column["result"].append(names["result"](step.result))
                column["weight"].append(round(jobs[index].weight * factor, 2))
    return column, sum(cost[kind] for kind in chosen) / (sum(cost.values()) or 1)


def speedup(a: list[float], b: list[float]) -> dict[str, float]:
    """How many times faster B's median is, with a 95 % bootstrap range."""
    pick = random.Random(SEED)
    ratios = sorted(statistics.median(pick.choices(a, k=len(a))) / statistics.median(pick.choices(b, k=len(b)))
                    for _ in range(BOOTSTRAPS))
    return {"a": statistics.median(a), "b": statistics.median(b), "times": statistics.median(a) / statistics.median(b),
            "low": ratios[int(.025 * BOOTSTRAPS)], "high": ratios[int(.975 * BOOTSTRAPS)]}


def usable(row: Any) -> bool:
    """Whether a measured row has everything the page needs. It was written beside third-party code: trust nothing."""
    def number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0

    try:
        dt.datetime.fromisoformat(row["started"]).timestamp()
        covers = row.get("covers", [])
        return (all(isinstance(row[key], str) for key in ("experiment", "state", "title", "part", "change", "commit", "batch"))
                and all(isinstance(row.get(key, ""), str) for key in ("project", "output", "link"))
                and row["side"] in ("A", "B") and isinstance(row["status"], int) and isinstance(row["machine"], dict)
                and all(number(row[key]) for key in ("seconds", "block", "position")) and row["seconds"] > 0
                and all(row.get(key) is None or number(row[key]) for key in ("ram_mb", "free_ram_mb"))
                and isinstance(covers, list) and all(isinstance(place, dict) and all(
                    isinstance(text, str) for text in place.values()) for place in covers))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
        return False


def github_link(link: str) -> str:
    return link if link.startswith("https://github.com/") else ""


def verdicts_in(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return {name: verdict for name, verdict in found.items()
                if verdict["kept"] in (True, False, None) and isinstance(verdict["why"], str)}
    except (AttributeError, KeyError, TypeError, ValueError):
        print(f"{path}: these verdicts cannot be read, left out", file=sys.stderr)
        return {}


def read_verdicts(results: Path, written: Path) -> dict[str, Any]:
    """Every verdict by "<project>/<change id>"; the hand-written file wins over the measured ones."""
    found = {}
    for path in sorted(results.rglob("*.verdicts.json")):
        project = path.name.removesuffix(".verdicts.json")
        found.update({f"{project}/{change}": verdict for change, verdict in verdicts_in(path).items()})
    if written.exists():
        found.update(json.loads(written.read_text(encoding="utf-8")))
    return found


def read_experiments(folder: Path, verdicts: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per experiment and cache state, with every measurement and the comparison of the two sides."""
    found: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for path in sorted(folder.rglob("*.jsonl")):
        for row in rows.lines(path):
            if not usable(row):
                print(f"{path}: a row that cannot be used, left out", file=sys.stderr)
                continue
            found[row.get("project", "horizon"), row["experiment"], row["state"]].append(row)
    entries = []
    for (project, name, state), measured in found.items():
        good = {side: [row["seconds"] for row in measured if row["side"] == side and not row["status"]] for side in "AB"}
        if not good["A"] or not good["B"]:
            continue
        ram = {side: [row["ram_mb"] for row in measured if row["side"] == side and not row["status"] and row.get("ram_mb")]
               for side in "AB"}
        outputs = {row["output"] for row in measured if row.get("output")}
        verdict = verdicts.get(f"{project}/{name}", {})
        entries.append({
            "id": name, "project": project, "state": state, "title": measured[-1]["title"], "part": measured[-1]["part"],
            "change": measured[-1]["change"], "covers": measured[-1].get("covers", []),
            "same": None if not outputs else len(outputs) == 1, "commit": measured[-1]["commit"][:8],
            "machine": measured[-1]["machine"], "failed": sum(1 for row in measured if row["status"]),
            "ram": speedup(ram["A"], ram["B"]) if ram["A"] and ram["B"] else None,
            "kept": verdict.get("kept"), "why": verdict.get("why", ""), **speedup(good["A"], good["B"]),
            "rows": [[row["side"], row["block"], row["position"], row["seconds"],
                      round(dt.datetime.fromisoformat(row["started"]).timestamp()), row["status"],
                      row.get("free_ram_mb"), github_link(row.get("link", "")), row["batch"]] for row in measured]})
    return sorted(entries, key=lambda entry: (entry["project"], entry["id"] != "everything", -entry["times"],
                                              entry["id"], entry["state"]))


def coverage(jobs: list[rows.Job]) -> dict[str, Any]:
    if not jobs:
        return {"jobs": 0, "long_minutes": LONG_SECONDS // 60}
    listed = [run for name in ("runs-checks.jsonl", "runs-others.jsonl") for run in rows.lines(rows.RAW / name)]
    upstream = [job for job in jobs if job.repo == rows.UPSTREAM]
    long = [job for job in upstream if job.seconds >= LONG_SECONDS]
    days = sorted({run["created_at"][:10] for run in listed})
    first, last = dt.date.fromisoformat(days[0]), dt.date.fromisoformat(days[-1])
    every = {(first + dt.timedelta(days=offset)).isoformat() for offset in range((last - first).days + 1)}
    return {"runs_listed": len(listed), "runs_read": len({job.run for job in upstream}), "jobs": len(upstream),
            "first": days[0], "last": max(run["created_at"] for run in listed), "missing_days": sorted(every - set(days)),
            "machine_hours": round(sum(job.seconds * job.weight for job in upstream) / 3600),
            "long_minutes": LONG_SECONDS // 60, "long_jobs": round(sum(job.weight for job in long)),
            "long_hours": round(sum(job.seconds * job.weight for job in long) / 3600)}


def build(results: Path, verdict_file: Path) -> dict[str, Any]:
    jobs = sorted(rows.load() if (rows.RAW / "runs-checks.jsonl").exists() else [], key=lambda job: job.started)
    names = {name: Names() for name in ("repo", "workflow", "job", "step", "result", "version", "event", "runner", "cache")}
    for version, _ in reversed(rows.VERSIONS):
        names["version"](version)
    names["cache"]("")
    steps, share = columns_of_steps(jobs, names)
    data = {"made": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "coverage": coverage(jobs),
            "jobs": columns_of_jobs(jobs, names, read_cache_states(rows.RAW / "cache-states.jsonl")), "steps": steps,
            "steps_share": round(share, 4),
            "experiments": read_experiments(results, read_verdicts(results, verdict_file))}
    return {**data, "names": {name: found.list() for name, found in names.items()}}


def page(data: dict[str, Any]) -> str:
    text = (HERE / "page.html").read_text(encoding="utf-8")
    # "<" cannot end the script element early when it is written as an escape; JSON reads it back the same.
    packed = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("<", "\\u003c")
    script = "\n".join((HERE / name).read_text(encoding="utf-8") for name in ("model.js", "draw.js", "views.js", "page.js"))
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    # The data goes in last: a name in it that looks like a mark must not be replaced.
    parts = {"/*HASH*/": f"sha256-{digest}", "/*STYLE*/": (HERE / "page.css").read_text(encoding="utf-8"),
             "/*SCRIPT*/": script, "/*DATA*/": packed}
    for mark, part in parts.items():
        before, after = text.split(mark, 1)
        text = before + part + after
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=HERE / "horizon-ci-speed.html")
    parser.add_argument("--results", type=Path, default=ROOT / "bench" / "results")
    parser.add_argument("--verdicts", type=Path, default=ROOT / "bench" / "verdicts.json")
    parser.add_argument("--open", action="store_true", help="open the page when it is written")
    args = parser.parse_args()
    data = build(args.results, args.verdicts)
    args.out.write_text(page(data), encoding="utf-8", newline="\n")
    print(f"{args.out}: {args.out.stat().st_size / 1e6:.1f} MB, {len(data['jobs']['id']):,} jobs, "
          f"{len(data['steps']['parent']):,} steps, {len(data['experiments'])} A/B comparisons")
    if args.open:
        webbrowser.open(args.out.as_uri())


if __name__ == "__main__":
    main()
