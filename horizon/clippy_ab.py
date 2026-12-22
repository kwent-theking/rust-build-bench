"""Times Horizon's Windows clippy on this machine, starting from a cache that main saved some commits earlier.

    python clippy_ab.py HORIZON_FOLDER RESULTS_FOLDER

On Windows: "today" (the cache holds dependencies only, as Swatinem/rust-cache keeps it) and "warm" (own crates too).
On Linux: the same lints for the Windows target, with "warm" and "dependencies" caches.
Every machine also writes which crates it linted and which planted mistakes it caught, to compare the machines.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WINDOWS = os.name == "nt"
TRIPLE = "x86_64-pc-windows-msvc"
PACKAGES = ["horizon-client", "horizon-threads", "horizon-perf-format", "horizon-perf-share", "horizon-server"]
CLIPPY = ["cargo", "clippy", *([] if WINDOWS else ["--target", TRIPLE]), "--all-targets", "--locked",
          "--no-default-features", *(part for name in PACKAGES for part in ("-p", name)), "--message-format=json"]
DENY = ["--", "-D", "warnings"]
# In Windows-only code, which a wrong target would skip; in no library that another linted crate needs.
PLANTED = {
    "crates/horizon-threads/src/lib.rs": "\n#[cfg(all(test, windows))]\npub fn planted_type_error() -> u32 {\n    \"text\"\n}\n",
    "crates/horizon-server/src/main.rs": "\n#[cfg(all(windows, target_env = \"msvc\"))]\nfn planted_unused_function() {}\n",
    "crates/horizon-perf-format/src/lib.rs":
        "\n#[cfg(all(test, windows))]\n#[test]\nfn planted_lint() {\n    let text = String::from(\"a\");\n"
        "    assert!(text.len() == 0);\n}\n",
}


def output(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def clippy(*extra: str, incremental: bool) -> tuple[float, int, list[dict[str, Any]], int]:
    """Seconds, exit code, Cargo's messages, crates checked or compiled."""
    env = {**os.environ, "CARGO_INCREMENTAL": "1" if incremental else "0"}
    began = time.perf_counter()
    done = subprocess.run([*CLIPPY, *extra, *DENY], env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    seconds = time.perf_counter() - began
    messages = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    print(done.stderr[-6000:], flush=True)
    if done.returncode:
        for message in messages:
            if message["reason"] == "compiler-message":
                print((message["message"].get("rendered") or "")[:1500])
    return seconds, done.returncode, messages, len(re.findall(r"^\s*(?:Compiling|Checking) ", done.stderr, re.M))


def linted(messages: list[dict[str, Any]], root: Path) -> list[str]:
    """Each own crate, target and feature set that was linted; build scripts and macros run on the host, not here."""
    found = set()
    for message in messages:
        if message["reason"] != "compiler-artifact" or not Path(message["manifest_path"]).is_relative_to(root):
            continue
        target = message["target"]
        if {"custom-build", "proc-macro"} & set(target["kind"]):
            continue
        # Host builds of a build script's helpers have object files; checked crates have metadata only.
        if not all(name.endswith(".rmeta") for name in message["filenames"]):
            continue
        manifest = Path(message["manifest_path"]).relative_to(root).as_posix()
        found.add(f"{manifest} {'/'.join(target['kind'])} {target['name']} test={message['profile']['test']} "
                  f"{','.join(sorted(message['features']))}")
    return sorted(found)


def drop_workspace_crates(target: Path, root: Path) -> None:
    """What Swatinem/rust-cache removes before it saves: everything of the workspace's own packages."""
    meta = json.loads(output("cargo", "metadata", "--all-features", "--format-version", "1", "--locked"))
    keep = set()
    for package in meta["packages"]:
        if not Path(package["manifest_path"]).is_relative_to(root):
            for name in [package["name"], *(one["name"] for one in package["targets"])]:
                plain = name.replace("-", "_")
                keep |= {name, plain, f"lib{plain}"}
    for profile in [target / "debug", target / TRIPLE / "debug"]:
        if not profile.is_dir():
            continue
        shutil.rmtree(profile / "incremental", ignore_errors=True)
        for part in ("build", ".fingerprint", "deps"):
            for item in list((profile / part).iterdir()) if (profile / part).is_dir() else []:
                if item.name not in keep and item.name.rpartition("-")[0] not in keep:
                    shutil.rmtree(item) if item.is_dir() else item.unlink()


def checkout(commit: str) -> None:
    subprocess.run(["git", "checkout", "--quiet", "--force", "--detach", commit], check=True)


def date_every_file_now() -> None:
    """As on a new runner: every tracked file is newer than the cache."""
    for name in output("git", "ls-tree", "-r", "-t", "--name-only", "-z", "HEAD").split("\0"):
        if name and os.path.lexists(name) and not os.path.islink(name):
            os.utime(name)


def main() -> int:
    root, results = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    os.chdir(root)
    results.mkdir(parents=True, exist_ok=True)
    runs, behind = int(os.environ.get("RUNS", "3")), int(os.environ.get("BEHIND", "8"))
    head = output("git", "rev-parse", "HEAD")
    target, mtimes = root / "target", results.parent / "source_mtimes.py"
    dates = "clippy-ab/source-mtimes.json"
    shutil.copy("tools/ci/source_mtimes.py", mtimes)

    def restore_dates() -> None:
        subprocess.run([sys.executable, str(mtimes), str(target / dates)], check=True)

    def build_cache(incremental: bool, own_crates: bool, place: Path) -> None:
        checkout(f"{head}~{behind}")
        restore_dates()
        seconds, status, _, crates = clippy(incremental=incremental)
        print(f"main's cache: {seconds:.0f} s, {crates} crates", flush=True)
        if status:
            raise SystemExit("the lint fails on main's commit")
        if not own_crates:
            drop_workspace_crates(target, root)
        target.rename(place)

    today = "today" if WINDOWS else "dependencies"
    places = {today: results.parent / "cache-dependencies", "warm": results.parent / "cache-warm"}
    build_cache(False, False, places[today])
    build_cache(True, True, places["warm"])
    rows = []
    for block in range(runs):
        for side in ([today, "warm"] if block % 2 == 0 else ["warm", today]):
            checkout(head)
            date_every_file_now()
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(places[side], target, symlinks=True)
            began = time.perf_counter()
            if side == "warm":
                restore_dates()
            dated = time.perf_counter() - began
            seconds, status, messages, crates = clippy(incremental=side == "warm")
            rows.append({"machine": sys.platform, "cores": os.cpu_count(), "side": side, "block": block,
                         "seconds": round(seconds + dated, 2), "status": status, "crates": crates, "commit": head})
            with (results / "rows.jsonl").open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(rows[-1]) + "\n")
            print(rows[-1], flush=True)
            names = linted(messages, root)
            (results / f"linted-{side}-{block}.txt").write_text("\n".join(names) + "\n", encoding="utf-8", newline="\n")
    for path, text in PLANTED.items():
        with open(path, "a", encoding="utf-8", newline="\n") as file:
            file.write(text)
    _, status, messages, _ = clippy("--keep-going", incremental=True)
    caught = sorted({f"{(m['message'].get('code') or {}).get('code')} {span['file_name']}:{span['line_start']}".replace("\\", "/")
                     for m in messages if m["reason"] == "compiler-message" and m["message"]["level"] == "error"
                     for span in m["message"]["spans"] if span["is_primary"]})
    (results / "caught.txt").write_text("\n".join([f"exit code {status}", *caught]) + "\n", encoding="utf-8", newline="\n")
    print("planted mistakes caught:", status, caught)
    checkout(head)
    return int(any(row["status"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
