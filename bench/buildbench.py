"""Find out what makes a Rust project build faster, by measuring it.

    python buildbench.py PROJECT_FOLDER --name hyperfine
    python buildbench.py PROJECT_FOLDER --command "test --locked --no-run" --states cold,warm --runs 5

It tries known speed-ups one at a time, the simple ones first. For each, A is the project with what was kept so far and
B is A with one more change. Both build in turn on this machine (A B, B A, ...). A change stays only when it is clearly
faster, or clearly needs less memory, in one state and slows down none. At the end everything kept runs against the untouched project, and
the project's tests run both ways and must give the same results. Results of an earlier run under the same name are
set aside as *.old; with --resume, a run that was stopped goes on after the last change it decided.

When a change looks faster but --runs runs do not prove it, both sides run on, up to --max-runs, and are judged once more.
That happens only while enough of --minutes is left for the changes still to come. Time for the final comparison is kept free, up to half of --minutes.

To save time, a change that is no faster and no lighter after three pairs of runs is not measured further in that state, and one that
is clearly slower in a state is not tried in the others. Neither happens to the final comparison of everything kept, and
no change is kept on fewer than --runs runs. A warm comparison starts from a build from nothing; when a side's last cold
run was exactly that, with the same settings, it is not built again.

A change that would leave every compiler call of the command as it is, by cargo's own plan, is not tried.

No file of the project is edited: changes are passed as settings, and the ones that helped are printed at the end.

States: "cold" builds from an empty build folder (downloads are done before); "warm" rebuilds after one source file was
touched. Changes that alter what is built (less debug information, other optimisation) are only tried with
--allow-output-changes. BENCH_CARGO replaces the cargo command, for tests.
"""
import argparse
import collections
import datetime as dt
import hashlib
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
from rows import lines as read_rows  # noqa: E402  (build_report adds its folder)

TARGET_FLAGS = re.compile(r"CARGO_TARGET_\w+_RUSTFLAGS")
CLEAR_GAIN = 1.02  # the low end of the 95 % range must be above this for a change to stay
CLEAR_LOSS = 0.98
CLEAR_RAM_GAIN = 1.10
LEAST_RAM_MB = 500  # below this the machine's own ups and downs decide
EARLY_PAIRS = 3  # pairs after which a change that is no faster is dropped
STATES = ("cold", "warm")
# Cargo names a library's kind by its crate types, so one with `crate-type = ["cdylib", "rlib"]` is not called "lib".
LIBRARY_KINDS = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}
FULL_DEBUG_INFO = {1, 2, "1", "2", "limited", "full"}  # more than line numbers, in the ways cargo may write it
NO_DEBUG_INFO = {None, 0, "0", "none"}
CACHING_WRAPPERS = {"sccache", "ccache", "cachepot", "kache"}
FINISHED, COMPILED = re.compile(rb"\bFinished\b"), re.compile(rb"\b(?:Compiling|Checking|Documenting)\b")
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


# From simple to hard. "{profile}" is the profile that the command builds with: dev, release, test or one of the project's own.
CHANGES = (
    Change("no-incremental", "Incremental compilation off", "A build that starts from nothing never uses that state.",
           env=(("CARGO_INCREMENTAL", "0"),)),
    Change("optimised-macros", "Build procedural macros optimised", "They run during the build, so they should run fast.",
           config=("profile.{profile}.build-override.opt-level=3",)),
    Change("parallel-front-end", "Parallel compiler front end",
           "One crate is checked on several cores. Needs RUSTC_BOOTSTRAP=1, as the option is not stable yet.",
           rustflags=("-Zthreads=8",), env=(("RUSTC_BOOTSTRAP", "1"),)),
    Change("threads-as-cores", "As many compiler front end threads as cores",
           "More threads than cores only wait for each other and use memory.",
           rustflags=(f"-Zthreads={os.cpu_count() or 1}",), env=(("RUSTC_BOOTSTRAP", "1"),)),
    Change("huge-pages", "Large memory pages for the compiler",
           "rustc spends less time asking for memory. It uses a little more of it, and nothing changes where the system has them off.",
           ("linux",), env=(("MALLOC_CONF", "thp:always,metadata_thp:always"),)),
    Change("mold", "The mold linker", "Links on several cores.", ("linux",),
           ("-Clinker-features=-lld", "-Clink-arg=-fuse-ld=mold"), needs="mold"),
    Change("rust-lld", "Rust's own lld linker", "Replaces Microsoft's linker.", ("win32",), ("-Clinker=rust-lld",)),
    Change("half-the-jobs", "Half as many crates at once", "Needs less memory. Helps when memory, not the processor, is short.",
           config=(f"build.jobs={max(1, (os.cpu_count() or 2) // 2)}",)),
    Change("unpacked-debug-info", "Leave debug information in its object files", "Skips collecting it into one file.",
           ("linux", "darwin"), config=('profile.{profile}.split-debuginfo="unpacked"',), alters_output=True),
    Change("line-tables", "Only line numbers as debug information", "Less to write and link; backtraces still work.",
           config=('profile.{profile}.debug="line-tables-only"',), alters_output=True),
    Change("plain-dependencies", "No debug information for dependencies", "Your own crates keep theirs.",
           config=('profile.{profile}.package."*".debug=false',), alters_output=True),
    Change("fewer-codegen-units", "16 code units per crate",
           "Fewer, larger pieces than the 256 of an incremental build; more at once than the 1 of many release builds.",
           config=("profile.{profile}.codegen-units=16",), alters_output=True),
    Change("no-lto", "No link-time optimisation across crates", "Optimising all crates once more is slow. The program may run slower.",
           config=("profile.{profile}.lto=false",), alters_output=True),
    Change("mostly-unused", "Generate code of libraries only where it is used", "Big libraries are often used in small part.",
           rustflags=("-Zhint-mostly-unused",), env=(("RUSTC_BOOTSTRAP", "1"),), alters_output=True),
)


class BuildFailed(Exception):
    def __init__(self, side: str, status: int) -> None:
        super().__init__(side)
        self.side = side
        self.status = status


def cargo() -> list[str]:
    return shlex.split(os.environ.get("BENCH_CARGO", "cargo"), posix=True)


def ask(project: Path, *words: str, env: dict[str, str] | None = None, needed: str = "") -> str | None:
    """What cargo answers, or None when it fails; `needed` says what cannot go on without the answer."""
    try:
        done = subprocess.run([*cargo(), *words], cwd=project, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env={**os.environ, **(env or {})})
    except OSError as error:
        raise SystemExit(f"cargo cannot be started: {error}") from None
    if done.returncode and needed:
        raise SystemExit(f"{needed}\n{done.stderr.strip()}")
    return done.stdout if done.returncode == 0 else None


def caching_wrapper(project: Path) -> str:
    """The compiler cache cargo is told to use, or "": with one, a cold build would not compile."""
    for name in ("RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WRAPPER"):
        if name in os.environ:
            found = os.environ[name]
            break
    else:
        found = json.loads(ask(project, "-Zunstable-options", "config", "get", "--format", "json-value",
                               "build.rustc-wrapper", env={"RUSTC_BOOTSTRAP": "1"}) or '""')
    return found if isinstance(found, str) and Path(found).stem.lower() in CACHING_WRAPPERS else ""


def source_state(project: Path) -> str:
    """The commit, and a hash of what was changed since, so that a resumed run cannot mix two versions."""
    try:
        changed = subprocess.run(["git", "-C", str(project), "diff", "HEAD", "--", "."], capture_output=True).stdout
    except OSError:
        changed = b""
    return ab.commit(project) + (f"+{hashlib.sha256(changed).hexdigest()[:16]}" if changed else "")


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


def named_profile(command: str) -> str:
    """The profile that the words of a cargo command ask for."""
    words = shlex.split(command)
    own = words[:words.index("--")] if "--" in words else words
    for word, following in zip(own, [*own[1:], ""]):
        if word in ("--release", "-r"):
            return "release"
        if word.partition("=")[0] == "--profile":
            return word.partition("=")[2] or following
    return own[0] if own[0] in ("test", "bench") else "dev"


def settings(changes: list[Change], place: str, profile: str = "dev") -> tuple[list[str], dict[str, str]]:
    """The cargo arguments and environment that switch `changes` on in builds with `profile`."""
    config = [line.replace("{profile}", profile) for change in changes for line in change.config]
    env = dict(pair for change in changes for pair in change.env)
    flags = [flag for change in changes for flag in change.rustflags]
    if flags and place == "env":
        env["RUSTFLAGS"] = " ".join([os.environ["RUSTFLAGS"], *flags]).strip()
    elif flags:
        config.append(f"{place}={json.dumps(flags)}")
    return [word for line in config for word in ("--config", line)], env


def source_to_touch(project: Path) -> Path:
    """The first library that a plain cargo command builds, or else the first program."""
    found = json.loads(ask(project, "metadata", "--no-deps", "--format-version", "1",
                           needed=f"{project}: cargo cannot read this project"))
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
        self.limit = (args.build_minutes or args.minutes) * 60 or None
        self.commit, self.machine = ab.commit(self.project), ab.machine()
        self.wrapper = caching_wrapper(self.project)
        self.profile = named_profile(args.command)
        self.plan = self.planned([])
        names = {json.loads(unit)[-1]["name"] for unit in self.plan or ()}
        if len(names) == 1:  # surer than the words: those may be an alias
            self.profile = names.pop()
        self.log = args.results / f"{args.name}.log"
        self.file = args.results / f"{args.name}.jsonl"
        self.spent: collections.Counter[str] = collections.Counter()
        # The sides whose build folder holds one build from nothing and no more, with the changes it was built with.
        self.fresh: dict[str, tuple[Change, ...]] = {}
        # Seconds of one build in each state, and under "preparing" of the build from nothing that comes before warm runs:
        self.typical: dict[str, float] = {}  # as last measured, with the changes kept by then
        self.untouched: dict[str, float] = {}  # without any change, as the final comparison needs it
        self.states: list[str] = []  # all states that a change is measured in
        self.states_left: list[str] = []  # those the current comparison still has to measure after this one
        self.to_come = 0  # changes still to be tried after this one
        self.final = False
        self.batch = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def planned(self, changes: list[Change]) -> list[str] | None:
        """Every compiler call that cargo plans for the command, with its settings; None when cargo does not say."""
        config, env = settings(changes, self.place, self.profile)
        first, *rest = shlex.split(self.args.command)
        said = ask(self.project, first, "--unit-graph", "-Zunstable-options", *config, *rest,
                   env={**env, "RUSTC_BOOTSTRAP": "1"})
        try:
            graph = json.loads(said or "")
            return sorted(json.dumps([unit["pkg_id"], unit["target"], unit["mode"], unit["platform"], unit["features"],
                                      unit["profile"]], sort_keys=True) for unit in graph["units"])
        except (KeyError, TypeError, ValueError):
            return None

    def without_effect(self, change: Change) -> bool:
        """Whether cargo plans the same build with this change. Compiler flags and the number of jobs are not in its plan."""
        if (self.plan is None or change.rustflags or any(name != "CARGO_INCREMENTAL" for name, _ in change.env)
                or not all(line.startswith("profile.") for line in change.config)):
            return False
        debug_info = {json.loads(unit)[-1].get("debuginfo") for unit in self.plan}
        if change.id == "line-tables" and not debug_info & FULL_DEBUG_INFO:
            return True  # there is less already: this would add some
        if change.id == "unpacked-debug-info" and debug_info <= NO_DEBUG_INFO:
            return True  # cargo plans another build, but there is nothing to leave unpacked
        return self.planned([change]) == self.plan

    def build(self, side: str, changes: list[Change], command: str) -> tuple[float, int]:
        config, env = settings(changes, self.place, self.profile)
        folder = self.args.work / side
        first, *rest = shlex.split(command)
        # A project can keep its compiled files in a build.build-dir of its own; there a cold build would find them all.
        place = str(folder.resolve())
        env |= {"CARGO_TARGET_DIR": place, "CARGO_BUILD_BUILD_DIR": place}
        if self.wrapper:
            env["RUSTC_WRAPPER"] = ""
        return ab.run([*cargo(), first, *config, *rest], {**os.environ, **env}, self.project, self.log, self.limit)

    def log_size(self) -> int:
        return self.log.stat().st_size if self.log.exists() else 0

    def check_compiled(self, since: int) -> None:
        if self.log_size() <= since:
            return
        with self.log.open("rb") as file:
            file.seek(since)
            said = file.read()
        if FINISHED.search(said) and not COMPILED.search(said):
            raise SystemExit(f"the warm build compiled nothing after {self.touch} was touched, so it measures nothing: "
                             "pass --touch with a file that the command compiles")

    def seconds_for(self, states: list[str], final: bool = False, unknown: float = 0) -> float:
        """About how long one comparison in these states takes; `unknown` stands for a build not timed yet."""
        total = 0.0
        for state in states:
            for known in (self.typical, self.untouched if final else self.typical):
                total += self.args.runs * known.get(state, self.typical.get(state, unknown))
                if state == "warm":
                    total += known.get("preparing", self.typical.get("preparing", 0))
        return total

    def deadline(self, extra: bool = False) -> float:
        """When to start no more runs; `extra` ones also leave the other states and the changes to come their time."""
        ends = self.ends
        if not self.final:
            ends -= min(self.seconds_for(self.states, final=True), self.args.minutes * 60 / 2)
        if extra:
            # A warm build is not timed yet during the first cold runs. It takes no longer than a cold one.
            ends -= self.seconds_for(self.states_left, self.final, max(self.typical.values(), default=0))
            ends -= self.to_come * self.seconds_for(self.states)
        return ends

    def remember(self, state: str, changes: list[Change], seconds: float) -> None:
        self.typical[state] = seconds
        if not changes:
            self.untouched[state] = seconds

    def compare(self, name: str, title: str, change: str, state: str, sides: dict[str, list[Change]], early: bool,
                measured: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Measure both sides in turn, going on from the runs already `measured`.

        With `early`, stop when B is no faster and needs no less memory. None when the time is up before the runs that a verdict needs."""
        unprepared = [side for side in sides if state == "warm" and self.fresh.get(side) != tuple(sides[side])]
        # Preparing for longer than there is time would only take that time from the final comparison.
        if time.monotonic() + len(unprepared) * self.typical.get("preparing", 0) >= self.deadline():
            print(f"  {state}: out of time", flush=True)
            return None
        if unprepared:
            began = time.perf_counter()
            for side in unprepared:
                self.fresh.pop(side, None)
                ab.empty(self.args.work / side)
                taken, status = self.build(side, sides[side], self.args.command)
                if status:
                    raise BuildFailed(side, status)
                if side == "A":
                    self.remember("preparing", sides[side], taken)
            self.spent["preparing"] += time.perf_counter() - began
        rows, stopped, unsure = list(measured), False, False
        for position, (block, side) in list(enumerate(ab.order(self.args.max_runs)))[len(rows):]:
            if position % 2 == 0:
                # Looked at only once more, at the end: a look after every pair would find gains that are not there.
                if position == 2 * self.args.runs and not unproven(rows):
                    break
                if early and position == 2 * EARLY_PAIRS and no_faster(rows):
                    stopped = True
                    break
                extra = position >= 2 * self.args.runs
                if time.monotonic() >= self.deadline(extra):
                    unsure = extra
                    if not extra:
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
            logged = self.log_size()
            with ab.RamPeak() as peak:
                taken, status = self.build(side, sides[side], self.args.command)
            self.spent["measuring"] += taken
            if state == "warm" and not status:
                self.check_compiled(logged)
            row = {"schema": ab.SCHEMA, "project": self.args.name, "experiment": name, "title": title,
                   "part": self.args.command, "change": change, "covers": [], "state": state, "batch": self.batch,
                   "commit": self.commit, "machine": self.machine, "link": os.environ.get("AB_LINK", ""),
                   "block": block, "position": position, "side": side, "started": started.isoformat(timespec="seconds"),
                   "seconds": round(taken, 3), "status": status, "free_ram_mb": ram, "ram_mb": peak.used_mb}
            ab.add_row(self.file, row)
            if status:
                raise BuildFailed(side, status)
            if state == "cold":
                self.fresh[side] = tuple(sides[side])  # a copy: the list of kept changes grows later
            rows.append(row)
            if side == "A":
                self.remember(state, sides[side], statistics.median(seconds_of(rows)["A"]))
        times = seconds_of(rows)
        if len(times["A"]) < 3:
            return None
        result = {**speedup(times["A"], times["B"]), "state": state, "ram": compare_ram(rows)}
        if not stopped and len(rows) < 2 * self.args.runs and not slower(result):
            return None
        print(f"  {state}: {result['a']:.1f} s -> {result['b']:.1f} s, {result['times']:.2f}x "
              f"({result['low']:.2f} to {result['high']:.2f}){ram_text(result['ram'])}"
              f"{', stopped early' if stopped else ''}{f', {len(rows) // 2} runs' if len(rows) > 2 * self.args.runs else ''}", flush=True)
        return {**result, "rows": rows, "stopped": stopped, "unsure": unsure and unproven(rows)}

    def measure(self, name: str, title: str, change: str, states: list[str], sides: dict[str, list[Change]],
                final: bool = False) -> tuple[bool | None, str]:
        """The verdict on B against A over every state; `final` measures everything in full."""
        results: dict[str, dict[str, Any] | None] = {}
        self.final = final
        try:
            for position, state in enumerate(states):
                # A state that stopped early is measured in full when another one shows a gain.
                self.states_left = states[position + 1:] + [done for done, result in results.items() if result and result["stopped"]]
                results[state] = self.compare(name, title, change, state, sides, not final, [])
                if not final and slower(results[state]):
                    break
            keep, why = judge([results.get(state) for state in states])
            unfinished = [state for state, result in results.items() if result and result["stopped"]]
            if keep and unfinished:  # nothing is kept on the early runs alone
                for position, state in enumerate(unfinished):
                    self.states_left = unfinished[position + 1:]
                    results[state] = self.compare(name, title, change, state, sides, False, results[state]["rows"])
                keep, why = judge([results.get(state) for state in states])
        except BuildFailed as failed:
            # Hours of measuring must not end, nor a change be dropped, for one full disk or one file in use.
            self.fresh.pop(failed.side, None)
            if failed.status != ab.TOO_LONG:
                ab.empty(self.args.work / failed.side)
                if not self.build(failed.side, sides[failed.side], self.args.command)[1]:
                    return None, f"Not measured: a build failed once and then worked, see {self.log.name}."
            how = "takes too long" if failed.status == ab.TOO_LONG else "fails"
            if failed.side == "A":
                raise SystemExit(f"the build {how} even without the new change, see {self.log}") from None
            return False, f"The build {how} with this change, see {self.log.name}."
        stopped = [state for state, result in results.items() if result and result["stopped"]]
        if keep is False and stopped:
            why += f" Stopped after {EARLY_PAIRS} pairs: no gain ({', '.join(stopped)})."
        if unsure := [state for state, result in results.items() if result and result["unsure"]]:
            why += f" A gain is likely but not proven, and there was no time for more runs: {', '.join(unsure)}."
        if skipped := [state for state in states if state not in results]:
            why += f" Not measured after that: {', '.join(skipped)}."
        return keep, why

    def tests(self, side: str, changes: list[Change]) -> tuple[int, list[tuple[str, ...]]]:
        """Exit code and result lines of the project's own tests."""
        before = self.log_size()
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


def unproven(rows: list[dict[str, Any]]) -> bool:
    """Whether B looks faster, but its range still holds "no gain"."""
    times = seconds_of(rows)
    found = speedup(times["A"], times["B"])
    return found["times"] > CLEAR_GAIN >= found["low"]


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


def can_try(change: Change, args: argparse.Namespace, only: set[str]) -> bool:
    """Whether the change was asked for and is possible on this machine."""
    return ((not only or change.id in only) and sys.platform in change.systems
            and (args.allow_output_changes or not change.alters_output)
            and (not change.needs or bool(shutil.which(change.needs))))


def no_effect(change: Change, kept: list[Change]) -> bool:
    """Whether the kept changes and the environment already say all that this change says."""
    env = {**os.environ, **dict(pair for one in kept for pair in one.env)}
    config = {line for one in kept for line in one.config}
    flags = {*os.environ.get("RUSTFLAGS", "").split(), *(flag for one in kept for flag in one.rustflags)}
    return (all(env.get(name) == value for name, value in change.env) and config.issuperset(change.config)
            and flags.issuperset(change.rustflags))


def go_on(bench: Bench, saved: Path, about: Path, now: dict[str, Any]) -> dict[str, Any]:
    """The verdicts of a stopped run. Rows of changes it did not decide are set aside: those are measured again."""
    if not saved.exists() or not about.exists():
        raise SystemExit(f"--resume: no earlier run called {bench.args.name} in {bench.args.results}")
    then = json.loads(about.read_text(encoding="utf-8"))
    if other := [key for key in now if then.get(key) != now[key]]:
        raise SystemExit("--resume: this is not the same measurement any more, different are: " + ", ".join(
            f"{key} ({then.get(key)} -> {now[key]})" for key in other))
    verdicts = {name: verdict for name, verdict in json.loads(saved.read_text(encoding="utf-8")).items()
                if verdict["kept"] is not None and name != "everything"}
    if bench.file.exists():
        rows = list(read_rows(bench.file))
        decided = [row for row in rows if row["experiment"] in verdicts]
        if len(decided) < len(rows):
            shutil.copyfile(bench.file, bench.file.with_name(f"{bench.file.name}.{bench.batch}.old"))
            ab.write_whole(bench.file, "".join(json.dumps(row) + "\n" for row in decided))
        # Nothing was kept yet when the first change was measured, so its A is the untouched project.
        first = [row for row in decided if row["experiment"] == decided[0]["experiment"] and not row["status"]]
        for state in {row["state"] for row in first if row["side"] == "A"}:
            bench.remember(state, [], statistics.median(seconds_of([row for row in first if row["state"] == state])["A"]))
    return verdicts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path)
    parser.add_argument("--name", required=True, help="how the report calls the project")
    parser.add_argument("--command", default="build --locked", help="the cargo command to make faster")
    parser.add_argument("--tests", default="test --locked", help="the cargo command that proves nothing broke; '' for none")
    parser.add_argument("--states", default="cold,warm")
    parser.add_argument("--runs", type=int, default=5, help="measured runs per side, at least 3")
    parser.add_argument("--max-runs", type=int, default=0,
                        help="go on up to this many runs when a gain is likely but not proven; 0 for three times --runs")
    parser.add_argument("--only", default="", help="try only these changes, by id, comma separated")
    parser.add_argument("--touch", type=Path, help="the source file that a warm build finds changed")
    parser.add_argument("--minutes", type=float, default=300, help="start no new pair of runs after this long")
    parser.add_argument("--build-minutes", type=float, default=0,
                        help="end a build that takes longer and drop its change; 0 for as long as --minutes")
    parser.add_argument("--resume", action="store_true", help="go on with a stopped run of this name")
    parser.add_argument("--allow-output-changes", action="store_true")
    parser.add_argument("--results", type=Path, default=ab.HERE / "results")
    parser.add_argument("--work", type=Path, default=ab.HERE / "work" / "buildbench")
    args = parser.parse_args()
    if not args.project.is_dir():
        parser.error(f"{args.project} is not a folder")
    for name in ("command", "tests"):
        words = shlex.split(getattr(args, name))
        if not words and name == "command":
            parser.error("--command is empty")
        own = words[:words.index("--")] if "--" in words else words
        if any(word.split("=")[0] == "--target-dir" for word in own):
            parser.error(f"--{name} may not hold --target-dir: each side needs a build folder of its own")
    if args.minutes < 0 or args.build_minutes < 0:
        parser.error("minutes cannot be negative")
    if args.runs < 3:
        parser.error("--runs must be at least 3")
    args.max_runs = args.max_runs or 3 * args.runs
    if args.max_runs < args.runs:
        parser.error("--max-runs must be at least --runs")
    if not re.fullmatch(r"\w[\w.-]*", args.name):
        parser.error("--name may hold only letters, digits, dots, dashes and underscores")
    states = list(dict.fromkeys(state.strip() for state in args.states.split(",")))
    if set(states) - set(STATES):
        parser.error(f"--states may hold only {' and '.join(STATES)}")
    only = set(filter(None, map(str.strip, args.only.split(","))))
    if unknown := only - {change.id for change in CHANGES}:
        parser.error(f"unknown changes: {', '.join(sorted(unknown))}")
    if args.touch and not args.touch.is_file():
        parser.error(f"--touch: {args.touch} is not a file")
    args.results.mkdir(parents=True, exist_ok=True)
    with ab.alone(args.work):
        return measure_all(args, states, only)


def measure_all(args: argparse.Namespace, states: list[str], only: set[str]) -> int:
    began = time.perf_counter()
    ask(args.project, "fetch", "--locked", needed="cargo fetch --locked failed: the project needs a current Cargo.lock")
    bench = Bench(args)
    bench.states = states
    if bench.wrapper:
        print(f"{bench.wrapper} is switched off here: with a compiler cache, a cold build would not compile")
    saved = args.results / f"{args.name}.verdicts.json"
    about = args.results / f"{args.name}.run.json"
    now = {"source": source_state(bench.project), "command": args.command, "states": states, "runs": args.runs, "max_runs": args.max_runs,
           "touch": str(bench.touch), "cargo": (ask(args.project, "-vV") or "").strip(), "machine": bench.machine,
           "flags": os.environ.get("RUSTFLAGS")}
    if args.resume:
        verdicts = go_on(bench, saved, about, now)
        print(f"Going on after: {', '.join(verdicts) or 'nothing decided yet'}")
    else:
        verdicts = {}
        for old in (bench.file, saved):
            if old.exists():
                old.replace(old.with_name(f"{old.name}.{bench.batch}.old"))
        ab.write_whole(about, json.dumps(now, indent=1))

    def save() -> None:
        ab.write_whole(saved, json.dumps(verdicts, indent=1))

    save()
    known = {change.id: change for change in CHANGES}
    kept = [known[name] for name, verdict in verdicts.items() if verdict["kept"]]
    tried: set[tuple[Any, ...]] = set()
    candidates = [change for change in CHANGES if change.id not in verdicts]
    idle = {change.id for change in candidates if can_try(change, args, only) and bench.without_effect(change)}
    for change in candidates:
        if (only and change.id not in only) or sys.platform not in change.systems:
            continue
        if (change.alters_output and not args.allow_output_changes) or (change.needs and not shutil.which(change.needs)):
            print(f"{change.title}: not tried ({'changes the output' if change.alters_output else 'not installed'})")
            continue
        if change.id in idle:
            print(f"{change.title}: not tried (this command is built the same with it)")
            continue
        if change[4:7] in tried or no_effect(change, kept):
            print(f"{change.title}: not tried (the same as what was measured or is set already)")
            continue
        tried.add(change[4:7])
        bench.to_come = sum(1 for later in candidates[candidates.index(change) + 1:]
                            if later.id not in idle and can_try(later, args, only))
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
        broken = why.startswith(("The build fails", "The build takes too long"))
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
        config, env = settings(kept, bench.place, bench.profile)
        print("\n".join([*(f"  {line}" for line in config[1::2]), *(f"  {name}={value} (environment)" for name, value in env.items())]))
    else:
        print("Nothing helped clearly.")
    save()
    spent = ", ".join(f"{bench.spent[part]:.0f} s {part}" for part in ("measuring", "preparing", "testing"))
    print(f"Time: {spent}, {time.perf_counter() - began:.0f} s in total")
    return 1 if broken else 0


if __name__ == "__main__":
    ab.prepare_process()
    sys.exit(main())
