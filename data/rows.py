"""Read the raw run, job and step files into one row per job, the same for every source.

Used by rank.py and by the report. A run whose jobs were chosen at random stands for several runs of its stratum
(sample-plan.json); `weight` says for how many, so weighted sums estimate the total over all runs.
"""
import collections
import datetime as dt
import gzip
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

RAW = Path(__file__).resolve().parent / "raw"
UPSTREAM, FORK = "horizon-rust/horizon", "kwent-theking/horizon"
# main's commits that changed the Minecraft version (research-lock.json). A pull request's branch can lag behind, so for
# those runs the version is the one main had when the run started.
VERSIONS = (("26.4.1", "2026-12-20T05:05:17Z"), ("26.4", "2026-12-20T03:00:01Z"), ("26.3", ""))
RAN = {"success", "failure", "cancelled", "timed_out"}
SHARD = re.compile(r"\b\d+/(\d+)\b")
PINNED = re.compile(r"@[0-9a-f]{40}\b|@v\d[\w.]*")


class Step(NamedTuple):
    name: str
    result: str
    seconds: float


class Job(NamedTuple):
    repo: str
    workflow: str
    run: int
    event: str
    branch: str
    attempt: int
    job: int
    name: str
    result: str
    started: float  # seconds since 1970, UTC
    seconds: float
    queue: float | None  # seconds from "queued" to "started"; only GitHub's REST API has it
    runner: str
    version: str
    weight: float
    steps: tuple[Step, ...]


def seconds(text: str | None) -> float | None:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() if text else None


def lines(path: Path) -> Iterator[dict[str, Any]]:
    """Every whole line of a .jsonl or .jsonl.gz file; a line cut off by a stopped run is named and left out."""
    opened = gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else path.open(encoding="utf-8")
    with opened as file:
        try:
            for number, line in enumerate(file, 1):
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    print(f"{path}: line {number} is not whole, left out", file=sys.stderr)
                    continue
                yield row
        except EOFError:
            return


def tidy(name: str) -> str:
    """A step's name without the pinned version of its action, so that an update doesn't split it in two."""
    return PINNED.sub("", " ".join(name.split()))[:90]


def version_at(moment: str) -> str:
    return next(version for version, since in VERSIONS if moment >= since)


def load_runs(*names: str) -> dict[int, dict[str, Any]]:
    return {run["id"]: run for name in names for run in lines(RAW / name)}


def weights(fetched: set[int]) -> dict[int, float]:
    found = {}
    for stratum in json.loads((RAW / "sample-plan.json").read_text(encoding="utf-8")).values():
        there = [run for run in stratum["ids"] if run in fetched]
        found.update({run: stratum["runs"] / len(there) for run in there})
    return found


def jobs_of(run: dict[str, Any], entry: dict[str, Any], repo: str, weight: float) -> Iterator[Job]:
    for job in entry["jobs"]:
        result = (job["conclusion"] or "").lower()
        began, ended = seconds(job["started"]), seconds(job["completed"])
        if result not in RAN or began is None or ended is None or ended <= began:
            continue
        # No steps: no machine ever took the job. GitHub cancels those after 24 hours, all of it waiting, not work.
        if not job["steps"]:
            continue
        queued = seconds(job.get("created"))
        steps = tuple(Step(tidy(name), (outcome or "").lower(), max(0.0, seconds(end) - seconds(start)))
                      for _, name, outcome, start, end in job["steps"]
                      if start and end and (outcome or "").lower() in RAN)
        yield Job(repo, run["name"] if repo == UPSTREAM else run["path"].split("/")[-1].removesuffix(".yml"), run["id"],
                  run["event"], run["head_branch"] or "", job.get("attempt") or run["run_attempt"], job["id"],
                  SHARD.sub(r"n/\1", job["name"]), result, began, ended - began,
                  None if queued is None else max(0.0, began - queued),
                  (job.get("labels") or [""])[0], version_at(run["created_at"]), weight, steps)


def load(*, fork: bool = True) -> list[Job]:
    """Every job that ran, of every run whose jobs were fetched; a run in several files comes from the fullest one."""
    runs = load_runs("runs-checks.jsonl", "runs-others.jsonl")
    # A reusable workflow's run is named after what started it; its file's usual name is the same for every run.
    usual = collections.defaultdict(collections.Counter)
    for run in runs.values():
        usual[run["path"]][run["name"]] += 1
    names = {path: counted.most_common(1)[0][0] for path, counted in usual.items()}
    entries: dict[int, dict[str, Any]] = {}
    for name in ("jobs-upstream.jsonl.gz", "jobs-rest-checks.jsonl.gz", "jobs-rest-nightly.jsonl.gz"):
        if (RAW / name).exists():
            entries.update({entry["id"]: entry for entry in lines(RAW / name)})
    known = weights(set(entries))
    found = [job for run, entry in entries.items() if run in runs
             for job in jobs_of({**runs[run], "name": names[runs[run]["path"]]}, entry, UPSTREAM, known.get(run, 1.0))]
    if fork:
        mine = load_runs("runs-fork.jsonl")
        found += [job for entry in lines(RAW / "jobs-fork.jsonl.gz") if entry["id"] in mine
                  for job in jobs_of(mine[entry["id"]], entry, FORK, 1.0)]
    return found
