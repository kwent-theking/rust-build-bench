"""Horizon's release build, with every core busy and less memory. Linux on x86-64 only.

    python release.py PROJECT                         a normal release build
    python release.py PROJECT --profile play.profdata a build that uses a recording of the running game
    python release.py PROJECT --record FOLDER         the build that writes such a recording into FOLDER when it runs

It builds the four programs of Horizon's release workflow. No file of the project is edited: everything is passed to
cargo as settings. The programs are in TARGET/x86_64-unknown-linux-gnu/release. What each setting does, what was measured
and how to make a recording: docs/horizon-release.md.
"""
import argparse
import ctypes.util
import hashlib
import os
import platform
import shlex
import subprocess
import sys
from pathlib import Path

TRIPLE = "x86_64-unknown-linux-gnu"
PROGRAMS = ("horizon-official", "horizon-ctl", "horizon-prepare", "horizon-server")
# The largest crates of the game. The others stay one unit each.
SPLIT = ("horizon-client", "horizon-client-lib", "horizon-client-render", "horizon-mod-wasm", "horizon-world", "horizon-mod-vocab")
UNITS = 16
HUGE_PAGES = "thp:always,metadata_thp:always"  # for jemalloc, the memory allocator inside rustc
STACK = str(128 << 20)  # LLVM runs out of its usual stack on horizon-mod-vocab when it adds the recording

# A recording knows a function by its name, and in that name is a number for its crate. Rust makes the number from what cargo
# passes as "metadata", which changes with any dependency or setting: one new library, and the recording of the whole game
# above it is lost. This goes between cargo and rustc and passes the package's name, version and kind instead. What runs
# during the build is built without --target and keeps cargo's number, so both can hold the same package.
STEADY_NAMES = """#!/bin/sh
kind= previous= ours=
for word; do
    case $previous in --crate-type) kind=$word;; --target) ours=1;; esac
    previous=$word
done
if [ "$ours" ]; then
    for word; do
        shift
        case $word in metadata=*) word=metadata=$CARGO_PKG_NAME-$CARGO_PKG_VERSION-$kind;; esac
        set -- "$@" "$word"
    done
fi
exec "$@"
"""


def settings(profile: Path | None = None, record: Path | None = None, threads: int = 1) -> tuple[list[str], list[str]]:
    """The cargo arguments and the compiler flags of one build. A recording build differs only in flags, so that its functions
    are cut and named like those of the build that will use the recording."""
    words = ["build", "--release", "--locked", "--target", TRIPLE, "--config", 'profile.release.lto="off"']
    for crate in SPLIT:
        words += ["--config", f"profile.release.package.{crate}.codegen-units={UNITS}"]
    for program in PROGRAMS:
        words += ["-p", program, "--bin", program]
    flags = [f"-Zthreads={threads}"]
    if record:
        return words, [*flags, f"-Cprofile-generate={record}"]  # no optimisation across crates: this build only records
    flags += ["-Clinker-plugin-lto", "-Zunstable-options", "-Clink-self-contained=+linker", "-Clinker-features=+lld",
              f"-Clink-arg=-Wl,--thinlto-jobs={threads}"]
    return words, flags + ([f"-Cprofile-use={profile}"] if profile else [])


def write_script(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def named_by_content(folder: Path, recording: Path) -> Path:
    """A link to the recording. Cargo compares only the path, so another recording in its place would go unnoticed."""
    link = folder / f"{hashlib.sha256(recording.read_bytes()).hexdigest()[:16]}.profdata"
    folder.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to(recording)
    return link


def toolchain(project: Path) -> str:
    """The Rust version that Horizon's own release uses."""
    return (project / "tools/ci/rust-version").read_text(encoding="utf-8").strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path, help="a checkout of Horizon")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--profile", type=Path, help="a recording, merged with llvm-profdata")
    kind.add_argument("--record", type=Path, help="make programs that record into this folder")
    parser.add_argument("--target-dir", type=Path, help="the build folder; the project's own if not given")
    parser.add_argument("--timings", action="store_true", help="also write cargo's report of what took how long")
    parser.add_argument("--dry-run", action="store_true", help="only print the command")
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("this was made and measured for Linux on x86-64 only")
    if args.profile and not args.profile.is_file():
        parser.error(f"{args.profile}: no such recording")
    project = args.project.resolve()
    if not (project / "tools/ci/rust-version").is_file():
        parser.error(f"{project}: not a checkout of Horizon")

    # A fixed place: another path would be another flag, and cargo would build everything again.
    own = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "rust-build-bench"
    profile = args.profile and named_by_content(own, args.profile.resolve())
    words, flags = settings(profile, args.record and args.record.resolve(), len(os.sched_getaffinity(0)))
    env = {"RUSTUP_TOOLCHAIN": toolchain(project), "RUSTC_BOOTSTRAP": "1", "RUST_MIN_STACK": STACK,
           "MALLOC_CONF": HUGE_PAGES}
    if args.target_dir:
        env["CARGO_TARGET_DIR"] = str(args.target_dir.resolve())
    if args.timings:
        words.append("--timings")
    env["RUSTC_WRAPPER"] = str(write_script(own / "steady-names", STEADY_NAMES))
    # The linker does the last optimising, and asks for a lot of memory in small pieces.
    if allocator := None if args.record else ctypes.util.find_library("jemalloc"):
        # rustc tells from the name "cc" how to talk to it.
        linker = write_script(own / "cc", f'#!/bin/sh\nLD_PRELOAD={shlex.quote(allocator)} exec cc "$@"\n')
        flags.append(f"-Clinker={linker}")
    elif not args.record:
        print("libjemalloc is not installed: the last step takes a little longer without it", file=sys.stderr)
    # Not RUSTFLAGS: a path may hold a space.
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    print(" ".join(f"{name}={shlex.quote(value)}" for name, value in env.items() if name != "CARGO_ENCODED_RUSTFLAGS"),
          "RUSTFLAGS=" + shlex.quote(" ".join(flags)), shlex.join(["cargo", *words]), flush=True)
    if args.dry_run:
        return 0
    return subprocess.run(["cargo", *words], cwd=project, env={**os.environ, **env}).returncode


if __name__ == "__main__":
    sys.exit(main())
