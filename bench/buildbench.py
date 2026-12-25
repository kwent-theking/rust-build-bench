"""Find out what makes a Rust project build faster, by measuring it.

    python buildbench.py PROJECT_FOLDER --name hyperfine
    python buildbench.py PROJECT_FOLDER --command "test --locked --no-run" --states cold,warm --runs 5

It tries known speed-ups one at a time, the simple ones first. For each, A is the project with what was kept so far and
B is A with one more change. Both build in turn on this machine (A B, B A, ...). A change stays only when it is clearly
faster, or clearly needs less memory, in one state and slows down none. At the end everything kept runs against the untouched project, and
the project's tests run both ways and must give the same results. Results of an earlier run under the same name are
set aside as *.old.

To save time, a change that is no faster and no lighter after three pairs of runs is not measured further in that state, and one that
is clearly slower in a state is not tried in the others. Neither happens to the final comparison of everything kept, and
no change is kept on fewer than --runs runs. A warm comparison starts from a build from nothing; when a side's last cold
run was exactly that, with the same settings, it is not built again.

No file of the project is edited: changes are passed as settings, and the ones that helped are printed at the end.

States: "cold" builds from an empty build folder (downloads are done before); "warm" rebuilds after one source file was
touched. Changes that alter what is built (less debug information, other optimisation) are only tried with
--allow-output-changes. BENCH_CARGO replaces the cargo command, for tests.
"""
import argparse
import collections
import datetime as dt
import json
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

import ab

sys.path.insert(0, str(ab.HERE.parent / "report"))
from build_report import speedup  # noqa: E402

TARGET_FLAGS = re.compile(r"CARGO_TARGET_\w+_RUSTFLAGS")
CLEAR_GAIN = 1.02  # the low end of the 95 % range must be above this for a change to stay
CLEAR_LOSS = 0.98
CLEAR_RAM_GAIN = 1.10
LEAST_RAM_MB = 500  # below this the machine's own ups and downs decide
EARLY_PAIRS = 3  # pairs after which a change that is no faster is dropped
STATES = ("cold", "warm")
# Cargo names a library's kind by its crate types, so one with `crate-type = ["cdylib", "rlib"]` is not called "lib".
LIBRARY_KINDS = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}
TEST_RESULT = re.compile(r"^test result: (\w+)\. (\d+) passed; (\d+) failed; (\d+) ignored", re.M)


class Change(NamedTuple):
    id: str
    title: str
    why: str
    systems: tuple[str, ...] = ("linux", "win32", "darwin")
    rustflags: tuple[str, ...] = ()
    config: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    needs: str = ""  # a program that must be installed
    alters_output: bool = False


# From simple to hard.
CHANGES = (
    Change("no-incremental", "Incremental compilation off", "A build that starts from nothing never uses that state.",
           env=(("CARGO_INCREMENTAL", "0"),)),
    Change("optimised-macros", "Build procedural macros optimised", "They run during the build, so they should run fast.",
           config=("profile.dev.build-override.opt-level=3", "profile.release.build-override.opt-level=3")),
    Change("parallel-front-end", "Parallel compiler front end",
           "One crate is checked on several cores. Needs RUSTC_BOOTSTRAP=1, as the option is not stable yet.",
           rustflags=("-Zthreads=8",), env=(("RUSTC_BOOTSTRAP", "1"),)),
    Change("threads-as-cores", "As many compiler front end threads as cores",
           "More threads than cores only wait for each other and use memory.",
           rustflags=(f"-Zthreads={os.cpu_count() or 1}",), env=(("RUSTC_BOOTSTRAP", "1"),)),
    Change("mold", "The mold linker", "Links on several cores.", ("linux",),
           ("-Clinker-features=-lld", "-Clink-arg=-fuse-ld=mold"), needs="mold"),
    Change("rust-lld", "Rust's own lld linker", "Replaces Microsoft's linker.", ("win32",), ("-Clinker=rust-lld",)),
    Change("half-the-jobs", "Half as many crates at once", "Needs less memory. Helps when memory, not the processor, is short.",
           config=(f"build.jobs={max(1, (os.cpu_count() or 2) // 2)}",)),
    Change("unpacked-debug-info", "Leave debug information in its object files", "Skips collecting it into one file.",
           ("linux", "darwin"), config=('profile.dev.split-debuginfo="unpacked"',), alters_output=True),
    Change("line-tables", "Only line numbers as debug information", "Less to write and link; backtraces still work.",
           config=('profile.dev.debug="line-tables-only"',), alters_output=True),
    Change("plain-dependencies", "No debug information for dependencies", "Your own crates keep theirs.",
           config=('profile.dev.package."*".debug=false',), alters_output=True),
    Change("fewer-codegen-units", "16 code units per crate instead of 256", "Fewer, larger pieces to compile and link.",
           config=("profile.dev.codegen-units=16",), alters_output=True),
    Change("mostly-unused", "Generate code of libraries only where it is used", "Big libraries are often used in small part.",
           rustflags=("-Zhint-mostly-unused",), env=(("RUSTC_BOOTSTRAP", "1"),), alters_output=True),
)


class BuildFailed(Exception):
    def __init__(self, side: str) -> None:
        super().__init__(side)
        self.side = side


def cargo() -> list[str]:
    return shlex.split(os.environ.get("BENCH_CARGO", "cargo"), posix=True)


def ask(project: Path, *words: str, env: dict[str, str] | None = None) -> str | None:
    done = subprocess.run([*cargo(), *words], cwd=project, capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, **(env or {})})
    return done.stdout if done.returncode == 0 else None


def flag_place(project: Path) -> str:
    """Where extra compiler flags must go so that they add to the project's own flags instead of replacing them.

    Cargo uses only the first of: RUSTFLAGS, the target's rustflags, build.rustflags."""
    if "CARGO_ENCODED_RUSTFLAGS" in os.environ:
        raise SystemExit("CARGO_ENCODED_RUSTFLAGS is set: it would hide the flags this tool adds")
    if "RUSTFLAGS" in os.environ:
        return "env"
    target, build = (ask(project, "-Zunstable-options", "config", "get", "--format", "json-value", key,
                         env={"RUSTC_BOOTSTRAP": "1"}) for key in ("target", "build.rustflags"))
    # Cargo does not list these variables in its config, but they count as the target's flags.
    from_environment = any(TARGET_FLAGS.fullmatch(name) for name in os.environ)
    if not from_environment and (not target or '"rustflags"' not in target):
        return "build.rustflags"
    if build:
        raise SystemExit("the project has flags both in build.rustflags and for a target: cargo would drop one of "
                         "them. Set RUSTFLAGS to the flags this machine really uses and run again.")
    return "target.'cfg(all())'.rustflags"


def settings(changes: list[Change], place: str) -> tuple[list[str], dict[str, str]]:
    """The cargo arguments and environment that switch `changes` on."""
    config = [line for change in changes for line in change.config]
    env = dict(pair for change in changes for pair in change.env)
    flags = [flag for change in changes for flag in change.rustflags]
    if flags and place == "env":
        env["RUSTFLAGS"] = " ".join([os.environ["RUSTFLAGS"], *flags]).strip()
    elif flags:
        config.append(f"{place}={json.dumps(flags)}")
    return [word for line in config for word in ("--config", line)], env


def source_to_touch(project: Path) -> Path:
    """The first library that a plain cargo command builds, or else the first program."""
    text = ask(project, "metadata", "--no-deps", "--format-version", "1")
    if text is None:
        raise SystemExit(f"{project}: cargo cannot read this project")
    found = json.loads(text)
    members = found.get("workspace_default_members")
    targets = [target for package in found["packages"] if not members or package.get("id") in members
               for target in package["targets"]]
    for kinds in (LIBRARY_KINDS, {"bin"}):
        for target in targets:
            if kinds & set(target["kind"]):
                return Path(target["src_path"])
    raise SystemExit("no library or program found: pass --touch FILE")


class Bench:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.project = args.project.resolve()
        self.place = flag_place(self.project)
        self.touch = args.touch.resolve() if args.touch else source_to_touch(self.project)
        self.ends = time.monotonic() + args.minutes * 60
        self.log = args.results / f"{args.name}.log"
        self.file = args.results / f"{args.name}.jsonl"
        self.spent: collections.Counter[str] = collections.Counter()
        # The sides whose build folder holds one build from nothing and no more, with the changes it was built with.
        self.fresh: dict[str, tuple[Change, ...]] = {}
        self.batch = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def build(self, side: str, changes: list[Change], command: str) -> tuple[float, int]:
        config, env = settings(changes, self.place)
        folder = self.args.work / side
        first, *rest = shlex.split(command)
        return ab.run([*cargo(), first, *config, *rest],
                      {**os.environ, **env, "CARGO_TARGET_DIR": str(folder.resolve())}, self.project, self.log)

    def compare(self, name: str, title: str, change: str, state: str, sides: dict[str, list[Change]], early: bool,
                measured: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Measure both sides in turn, going on from the runs already `measured`.

        With `early`, stop when B is no faster and needs no less memory. None when the time is up before the runs that a verdict needs."""
        if time.monotonic() >= self.ends:
            print(f"  {state}: out of time", flush=True)
            return None
        if state == "warm":
            began = time.perf_counter()
            for side, changes in sides.items():
                if self.fresh.get(side) == tuple(changes):
                    continue
                ab.empty(self.args.work / side)
                if self.build(side, changes, self.args.command)[1]:
                    raise BuildFailed(side)
            self.spent["preparing"] += time.perf_counter() - began
        rows, stopped = list(measured), False
        for position, (block, side) in list(enumerate(ab.order(self.args.runs)))[len(rows):]:
            if position % 2 == 0:
                if early and position == 2 * EARLY_PAIRS and no_faster(rows):
                    stopped = True
                    break
                if time.monotonic() >= self.ends:
                    print("  out of time", flush=True)
                    break
            began = time.perf_counter()
            self.fresh.pop(side, None)
            if state == "warm":
                self.touch.touch()
            else:
                ab.empty(self.args.work / side)
            ram, started = ab.free_ram_mb(), dt.datetime.now(dt.timezone.utc)
            self.spent["preparing"] += time.perf_counter() - began
            with ab.RamPeak() as peak:
                taken, status = self.build(side, sides[side], self.args.command)
            self.spent["measuring"] += taken
            row = {"schema": ab.SCHEMA, "project": self.args.name, "experiment": name, "title": title,
                   "part": self.args.command, "change": change, "covers": [], "state": state, "batch": self.batch,
                   "commit": ab.commit(self.project), "machine": ab.machine(), "link": os.environ.get("AB_LINK", ""),
                   "block": block, "position": position, "side": side, "started": started.isoformat(timespec="seconds"),
                   "seconds": round(taken, 3), "status": status, "free_ram_mb": ram, "ram_mb": peak.used_mb}
            with self.file.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(row) + "\n")
            if status:
                raise BuildFailed(side)
            if state == "cold":
                self.fresh[side] = tuple(sides[side])  # a copy: the list of kept changes grows later
            rows.append(row)
        times = seconds_of(rows)
        if len(times["A"]) < 3:
            return None
        result = {**speedup(times["A"], times["B"]), "state": state, "ram": compare_ram(rows)}
        if not stopped and len(rows) < 2 * self.args.runs and not slower(result):
            return None
        print(f"  {state}: {result['a']:.1f} s -> {result['b']:.1f} s, {result['times']:.2f}x "
              f"({result['low']:.2f} to {result['high']:.2f}){ram_text(result['ram'])}{', stopped early' if stopped else ''}", flush=True)
        return {**result, "rows": rows, "stopped": stopped}

    def measure(self, name: str, title: str, change: str, states: list[str], sides: dict[str, list[Change]],
                final: bool = False) -> tuple[bool | None, str]:
        """The verdict on B against A over every state; `final` measures everything in full."""
        results: dict[str, dict[str, Any] | None] = {}
        try:
            for state in states:
                results[state] = self.compare(name, title, change, state, sides, not final, [])
                if not final and slower(results[state]):
                    break
            keep, why = judge([results.get(state) for state in states])
            unfinished = [state for state, result in results.items() if result and result["stopped"]]
            if keep and unfinished:  # nothing is kept on the early runs alone
                for state in unfinished:
                    results[state] = self.compare(name, title, change, state, sides, False, results[state]["rows"])
                keep, why = judge([results.get(state) for state in states])
        except BuildFailed as failed:
            if failed.side == "A":
                raise SystemExit(f"the build fails even without the new change, see {self.log}") from None
            return False, f"The build fails with this change, see {self.log.name}."
        stopped = [state for state, result in results.items() if result and result["stopped"]]
        if keep is False and stopped:
            why += f" Stopped after {EARLY_PAIRS} pairs: no gain ({', '.join(stopped)})."
        if skipped := [state for state in states if state not in results]:
            why += f" Not measured after that: {', '.join(skipped)}."
        return keep, why

    def tests(self, side: str, changes: list[Change]) -> tuple[int, list[tuple[str, ...]]]:
        """Exit code and result lines of the project's own tests."""
        before = self.log.stat().st_size if self.log.exists() else 0
        began = time.perf_counter()
        self.fresh.pop(side, None)
        status = self.build(side, changes, self.args.tests)[1]
        self.spent["testing"] += time.perf_counter() - began
        with self.log.open("rb") as file:
            file.seek(before)
            return status, sorted(TEST_RESULT.findall(file.read().decode(errors="replace")))

    def check_tests(self, kept: list[Change]) -> tuple[bool, str]:
        """Whether the tests ran and gave the same results without and with the kept changes."""
        plain, changed = self.tests("A", []), self.tests("B", kept)
        if plain != changed:
            return False, "THE TESTS GIVE DIFFERENT RESULTS."
        status, lines = changed
        if status and not lines:
            return False, f"THE TESTS DID NOT RUN either way, see {self.log.name}."
        passed = sum(int(line[1]) for line in lines)
        return True, f"The tests give the same results both ways ({passed} passed, exit code {status})."


def seconds_of(rows: list[dict[str, Any]]) -> dict[str, list[float]]:
    return {side: [row["seconds"] for row in rows if row["side"] == side] for side in ab.SIDES}


def no_faster(rows: list[dict[str, Any]]) -> bool:
    times = seconds_of(rows)
    ram = compare_ram(rows)
    return statistics.median(times["B"]) >= statistics.median(times["A"]) and not (ram and ram["times"] > 1)


def compare_ram(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """How many times less memory B needs, or None when that says nothing."""
    used = {side: [row["ram_mb"] for row in rows if row["side"] == side and row["ram_mb"]] for side in ab.SIDES}
    if not all(used.values()) or statistics.median(used["A"]) < LEAST_RAM_MB:
        return None
    return speedup(used["A"], used["B"])


def ram_text(ram: dict[str, Any] | None) -> str:
    return f", peak memory {ram['a']:.0f} -> {ram['b']:.0f} MB" if ram else ""


def lighter(result: dict[str, Any]) -> bool:
    """Clearly less memory at no measurable cost in time."""
    ram = result.get("ram")
    return bool(ram) and ram["low"] > CLEAR_RAM_GAIN and result["times"] >= CLEAR_LOSS


def slower(result: dict[str, Any] | None) -> bool:
    return result is not None and result["high"] < CLEAR_LOSS


def judge(results: list[dict[str, Any] | None]) -> tuple[bool | None, str]:
    """Keep (True), drop (False) or not measured (None), and why."""
    measured = [result for result in results if result is not None]
    if any(slower(result) for result in measured):
        return False, "It makes one of the builds slower."
    if len(measured) < len(results):
        return None, "Not measured: there was not enough time."
    found: dict[str, list[str]] = {"Clearly faster": [], "Clearly less memory": [], "No proven gain": []}
    for result in measured:
        gains = [word for word, clear in (("Clearly faster", result["low"] > CLEAR_GAIN),
                                          ("Clearly less memory", lighter(result))) if clear]
        for word in gains or ["No proven gain"]:
            found[word].append(result.get("state", ""))
    if len(found["No proven gain"]) == len(measured):
        return False, "No clear gain."
    return True, " ".join(f"{word}: {', '.join(states)}." for word, states in found.items() if states)


def main() -> int:
    began = time.perf_counter()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path)
    parser.add_argument("--name", required=True, help="how the report calls the project")
    parser.add_argument("--command", default="build --locked", help="the cargo command to make faster")
    parser.add_argument("--tests", default="test --locked", help="the cargo command that proves nothing broke; '' for none")
    parser.add_argument("--states", default="cold,warm")
    parser.add_argument("--runs", type=int, default=5, help="measured runs per side, at least 3")
    parser.add_argument("--only", default="", help="try only these changes, by id, comma separated")
    parser.add_argument("--touch", type=Path, help="the source file that a warm build finds changed")
    parser.add_argument("--minutes", type=float, default=300, help="start no new pair of runs after this long")
    parser.add_argument("--allow-output-changes", action="store_true")
    parser.add_argument("--results", type=Path, default=ab.HERE / "results")
    parser.add_argument("--work", type=Path, default=ab.HERE / "work" / "buildbench")
    args = parser.parse_args()
    if args.runs < 3:
        parser.error("--runs must be at least 3")
    if not re.fullmatch(r"\w[\w.-]*", args.name):
        parser.error("--name may hold only letters, digits, dots, dashes and underscores")
    states = [state.strip() for state in args.states.split(",")]
    if set(states) - set(STATES):
        parser.error(f"--states may hold only {' and '.join(STATES)}")
    only = set(filter(None, map(str.strip, args.only.split(","))))
    if unknown := only - {change.id for change in CHANGES}:
        parser.error(f"unknown changes: {', '.join(sorted(unknown))}")
    if args.touch and not args.touch.is_file():
        parser.error(f"--touch: {args.touch} is not a file")
    args.results.mkdir(parents=True, exist_ok=True)
    if ask(args.project, "fetch", "--locked") is None:
        raise SystemExit("cargo fetch --locked failed: the project needs a current Cargo.lock")
    bench = Bench(args)
    saved = args.results / f"{args.name}.verdicts.json"
    for old in (bench.file, saved):
        if old.exists():
            old.replace(old.with_name(f"{old.name}.{bench.batch}.old"))

    def save() -> None:
        saved.write_text(json.dumps(verdicts, indent=1), encoding="utf-8")

    kept: list[Change] = []
    verdicts: dict[str, Any] = {}
    for change in CHANGES:
        if (only and change.id not in only) or sys.platform not in change.systems:
            continue
        if (change.alters_output and not args.allow_output_changes) or (change.needs and not shutil.which(change.needs)):
            print(f"{change.title}: not tried ({'changes the output' if change.alters_output else 'not installed'})")
            continue
        print(change.title, flush=True)
        keep, why = bench.measure(change.id, change.title, change.why, states, {"A": kept, "B": [*kept, change]})
        verdicts[change.id] = {"kept": keep, "why": why}
        save()
        print(f"  {'KEPT' if keep else 'not decided' if keep is None else 'dropped'}: {why}", flush=True)
        if keep:
            kept.append(change)
    broken = False
    if kept:
        print("Everything kept, against the untouched project", flush=True)
        names = ", ".join(change.title for change in kept)
        keep, why = bench.measure("everything", "Everything kept together", names, states, {"A": [], "B": kept},
                                  final=True)
        broken = why.startswith("The build fails")
        if args.tests and not broken:
            same, said = bench.check_tests(kept)
            broken, why = not same, f"{why} {said}"
        verdicts["everything"] = {"kept": False if broken else keep, "why": why}
        if broken:
            heading = "Do NOT use these together, the final check failed. Each helped when it was added"
        elif keep:
            heading = "What helped"
        else:
            heading = "Not confirmed by the final comparison. Each helped when it was added"
        print(f"  {why}\n\n{heading}, as cargo settings:")
        config, env = settings(kept, bench.place)
        print("\n".join([*(f"  {line}" for line in config[1::2]), *(f"  {name}={value} (environment)" for name, value in env.items())]))
    else:
        print("Nothing helped clearly.")
    save()
    spent = ", ".join(f"{bench.spent[part]:.0f} s {part}" for part in ("measuring", "preparing", "testing"))
    print(f"Time: {spent}, {time.perf_counter() - began:.0f} s in total")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
