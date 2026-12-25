"""Run one A/B experiment: A is today, B is the same thing with one change.

    python ab.py experiments/generator-opt.json --runs 6 --state warm

Both sides run on this machine, in alternating order (A B, B A, A B, ...), so a machine that slows down or warms up
costs both the same. Every measurement is appended to results/<experiment>.jsonl, failed ones included; nothing is
averaged here. An experiment file says what to run:

    id, title, part, change   what is tested, and which part of the CI it stands for
    covers                    [{workflow, job, step}] the CI steps it stands for
    states                    {"warm": {...}, "cold": {...}}: each may have "warmup" (unmeasured runs per side first)
                              and "before" (a command before every measured run, such as deleting a build folder)
    sides                     {"A": {"run": [...], "env": {...}}, "B": {...}}: the measured command of each side
    same                      files or folders both sides must write byte for byte alike, or [] with "same_why"

"{repo}", "{work}", "{side}", "{here}" and "{python}" are replaced in commands, environment values and paths. "{work}"
is a folder of the side's own, emptied before every run unless the state says "keep_work".
"""
import argparse
import contextlib
import ctypes
import datetime as dt
import hashlib
import json
import os
import platform
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCHEMA = 1
SIDES = ("A", "B")
RAM_SAMPLE_SECONDS = 0.1
NOT_STARTED, TOO_LONG = 127, 124  # exit codes `run` gives itself, the ones a shell and `timeout` use


def order(runs: int) -> list[tuple[int, str]]:
    """(block, side) in the order to run them: A B, B A, A B, ..."""
    return [(block, side) for block in range(runs) for side in (SIDES if block % 2 == 0 else SIDES[::-1])]


def fill(value: Any, names: dict[str, str]) -> Any:
    if isinstance(value, str):
        for name, text in names.items():
            value = value.replace("{" + name + "}", text)
        return value
    if isinstance(value, list):
        return [fill(item, names) for item in value]
    if isinstance(value, dict):
        return {key: fill(item, names) for key, item in value.items()}
    return value


def fingerprint(paths: list[str], ignore: list[str]) -> tuple[str, int, int]:
    """One hash over the relative names and bytes of every file, with the number of files and bytes."""
    total, files, size = hashlib.sha256(), 0, 0
    for path in map(Path, paths):
        if not path.exists():
            raise SystemExit(f"{path}: the experiment did not write it")
        for file in [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file()):
            name = file.name if path.is_file() else file.relative_to(path).as_posix()
            if any(part in name for part in ignore):
                continue
            length = file.stat().st_size
            total.update(f"{name}\0{length}\0".encode())
            with file.open("rb") as opened:
                while chunk := opened.read(1 << 20):  # outputs can be larger than the memory
                    total.update(chunk)
            files, size = files + 1, size + length
    return total.hexdigest(), files, size


def free_ram_mb() -> int | None:
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        *((name, ctypes.c_ulonglong) for name in
                          ("total", "free", "total_page", "free_page", "total_virtual", "free_virtual", "extended"))]
        status = Status()
        status.length = ctypes.sizeof(status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.free >> 20
    info = Path("/proc/meminfo")
    if info.exists():
        for line in info.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) >> 10
    return None


class RamPeak:
    """The most memory the machine used above where it stood on entry, in MB; None where that cannot be read.

    It counts the whole machine, so every compiler and linker running at once is in it, and so is anything else."""

    def __enter__(self) -> "RamPeak":
        self.before = self.least = free_ram_mb()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)
        if self.before is not None:
            self.thread.start()
        return self

    def watch(self) -> None:
        while not self.done.wait(RAM_SAMPLE_SECONDS):
            self.least = min(self.least, free_ram_mb())

    def __exit__(self, *_: object) -> None:
        self.done.set()
        if self.before is not None:
            self.thread.join()

    @property
    def used_mb(self) -> int | None:
        return None if self.before is None else self.before - self.least


def machine() -> dict[str, Any]:
    runner = os.environ.get("AB_RUNNER") or os.environ.get("ImageOS")
    return {"os": platform.platform(), "cpu": platform.processor() or platform.machine(), "cores": os.cpu_count(),
            "runner": runner or "local", "python": platform.python_version()}


def commit(repo: Path) -> str:
    try:
        done = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    except OSError:  # no git: the measurements are worth keeping all the same
        return ""
    return done.stdout.strip()


def empty(folder: Path) -> None:
    """An empty folder. Windows refuses to delete read-only files, and for a moment those a virus scanner reads."""
    def writable(delete: Any, path: str, _: object) -> None:
        if os.name != "nt" or os.path.islink(path):
            raise
        os.chmod(path, stat.S_IWRITE)
        delete(path)

    handler = {"onexc" if sys.version_info >= (3, 12) else "onerror": writable}
    for wait in (0.1, 0.2, 0.4, 0.8, 1.6, None):
        try:
            if folder.exists():
                shutil.rmtree(folder, **handler)
            folder.mkdir(parents=True, exist_ok=True)
            return
        except OSError:
            if wait is None:
                raise
            time.sleep(wait)


def kill_tree(process: subprocess.Popen) -> None:
    """End the process and all it started: compilers left running would slow down every later measurement."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    process.kill()


def run(command: list[str], env: dict[str, str], cwd: Path, log: Path, limit: float | None = None) -> tuple[float, int]:
    """Seconds and exit code; NOT_STARTED when there is no such program, TOO_LONG when it was ended after `limit` s."""
    with log.open("ab") as output:
        output.write(f"\n$ {' '.join(command)}\n".encode(errors="replace"))
        output.flush()
        began = time.perf_counter()
        try:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                                       start_new_session=os.name != "nt")
        except OSError as error:
            output.write(f"cannot be started: {error}\n".encode(errors="replace"))
            return time.perf_counter() - began, NOT_STARTED
        expired = threading.Event()

        def expire() -> None:
            if process.poll() is None:
                expired.set()
                kill_tree(process)

        # Not wait(timeout=...): on Unix that polls, and would add up to 50 ms to a measurement.
        timer = threading.Timer(limit, expire) if limit else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            status = process.wait()
            taken = time.perf_counter() - began
        except BaseException:
            kill_tree(process)
            process.wait()
            raise
        finally:
            if timer:
                timer.cancel()
        if expired.is_set():
            output.write(f"ended after {taken:.0f} s, the limit\n".encode())
            return taken, TOO_LONG
        return taken, status


def write_whole(path: Path, text: str) -> None:
    """Replace the file in one step: whoever is stopped halfway leaves the old one."""
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def add_row(path: Path, row: dict[str, Any]) -> None:
    with path.open("a+b") as file:
        file.seek(0, os.SEEK_END)
        if file.tell():
            file.seek(-1, os.SEEK_END)
            if file.read(1) != b"\n":  # an earlier run was stopped while it wrote
                file.write(b"\n")
        file.write(json.dumps(row).encode() + b"\n")


@contextlib.contextmanager
def alone(folder: Path) -> Iterator[None]:
    """Only one measurement at a time in a work folder: two would delete each other's builds.

    The side folders in it get emptied, so ones that this tool did not make (it leaves the lock file) are refused."""
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / "in-use.lock"
    if not lock.exists():
        for side in (folder / name for name in SIDES):
            if os.path.lexists(side) and (not side.is_dir() or any(side.iterdir())):
                raise SystemExit(f"{side} holds files this tool may not have made, and it would delete them: "
                                 "pass another --work, or delete that folder yourself")
    with lock.open("a+b") as file:  # the system lets go of the lock when this process ends
        try:
            if os.name == "nt":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"another measurement is using {folder}: wait for it or pass another --work") from None
        yield


def prepare_process() -> None:
    """Stopping this process must also stop its builds, and an odd character must not stop it."""
    def stop(number: int, _: object) -> None:
        raise SystemExit(128 + number)

    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name) and signal.getsignal(getattr(signal, name)) != signal.SIG_IGN:  # not under nohup
            signal.signal(getattr(signal, name), stop)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("experiment", type=Path)
    parser.add_argument("--repo", type=Path, default=HERE.parent / "repo", help="the checkout both sides use")
    parser.add_argument("--runs", type=int, default=6, help="measured runs per side")
    parser.add_argument("--state", default="warm")
    parser.add_argument("--results", type=Path, default=HERE / "results")
    parser.add_argument("--work", type=Path, default=HERE / "work")
    parser.add_argument("--game", default="26.4.1", help="the Minecraft version of the checkout")
    parser.add_argument("--project", default="horizon", help="how the report calls the project")
    parser.add_argument("--note", default="", help="anything special about this batch, kept with every row")
    parser.add_argument("--limit-minutes", type=float, default=0, help="end a command that runs longer; 0 for no limit")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    plan = json.loads(args.experiment.read_text(encoding="utf-8"))
    if args.state not in plan["states"]:
        parser.error(f"--state: this experiment has only {', '.join(plan['states'])}")
    with alone(args.work / plan["id"]):
        return experiment(args, plan)


def experiment(args: argparse.Namespace, plan: dict[str, Any]) -> int:
    state = plan["states"][args.state]
    limit = args.limit_minutes * 60 or None
    args.results.mkdir(parents=True, exist_ok=True)
    log = args.results / f"{plan['id']}.log"
    batch = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fixed = {"schema": SCHEMA, "project": args.project, "experiment": plan["id"], "title": plan["title"], "part": plan["part"],
             "change": plan["change"], "covers": plan.get("covers", []), "state": args.state, "batch": batch,
             "commit": commit(args.repo), "game": args.game, "machine": machine(), "note": args.note,
             "link": os.environ.get("AB_LINK", "")}

    def names(side: str) -> dict[str, str]:
        return {"repo": args.repo.resolve().as_posix(), "work": (args.work / plan["id"] / side).resolve().as_posix(),
                "side": side, "here": HERE.as_posix(), "python": sys.executable}

    def measure(side: str) -> dict[str, Any]:
        known = names(side)
        work = Path(known["work"])
        if not state.get("keep_work"):
            empty(work)
        work.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, **fill(plan.get("env", {}), known), **fill(plan["sides"][side].get("env", {}), known)}
        cwd = Path(fill(plan.get("cwd", "{repo}"), known))
        for command in fill(state.get("before", []), known):
            if run(command, env, cwd, log, limit)[1]:
                raise SystemExit(f"{plan['id']}: preparing a run failed, see {log}")
        ram, started = free_ram_mb(), dt.datetime.now(dt.timezone.utc)
        with RamPeak() as peak:
            seconds, status = run(fill(plan["sides"][side]["run"], known), env, cwd, log, limit)
        row = {"side": side, "started": started.isoformat(timespec="seconds"), "seconds": round(seconds, 3),
               "status": status, "free_ram_mb": ram, "ram_mb": peak.used_mb}
        if plan.get("same") and not status:
            digest, files, size = fingerprint(fill(plan["same"], known), plan.get("same_ignore", []))
            row |= {"output": digest, "output_files": files, "output_bytes": size}
        return row

    for side in SIDES:
        for _ in range(state.get("warmup", 0)):
            print(f"warm-up {side}: {measure(side)['seconds']:.1f} s", flush=True)
    rows = []
    for position, (block, side) in enumerate(order(args.runs)):
        row = {**fixed, "block": block, "position": position, **measure(side)}
        rows.append(row)
        add_row(args.results / f"{plan['id']}.jsonl", row)
        print(f"{position + 1}/{2 * args.runs} {side} {row['seconds']:8.2f} s  status {row['status']}"
              f"  peak RAM {row['ram_mb']} MB  {row.get('output', '')[:12]}", flush=True)
    outputs = {row["output"] for row in rows if "output" in row}
    failed = [row for row in rows if row["status"]]
    if not outputs:
        compared = "outputs not compared"
    elif len(outputs) == 1:
        compared = "outputs identical on every run" if not failed else "outputs identical on every run that worked"
    else:
        compared = f"{len(outputs)} different outputs"
    print(f"{len(failed)} failed; {compared}")
    return 1 if failed or (plan.get("same") and len(outputs) != 1) else 0


if __name__ == "__main__":
    prepare_process()
    sys.exit(main())
