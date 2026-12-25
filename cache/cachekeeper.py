"""Delete from a Cargo target folder what no recorded build uses any more. It never writes a compiled file.

    python cachekeeper.py record -- cargo build --release
    python cachekeeper.py clean                      # says what it would delete
    python cachekeeper.py clean --apply --max-gb 10

`record` runs the command and notes which units (one crate built one way, named by 16 hex digits) Cargo used.
Both build folder layouts are read: `deps/name-HASH` up to Cargo 1.99, `build/package/HASH/` from 1.100.
`clean` deletes units that no recorded command used, holding Cargo's own locks. Whatever it does not recognise stays.
CACHEKEEPER_CARGO and CACHEKEEPER_RUSTC replace `cargo` and `rustc` (used by the tests).
"""
import argparse
import contextlib
import ctypes
import filecmp
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STATE = "cachekeeper.json"
STATE_LOCK = "cachekeeper.lock"
CARGO_LOCKS = (".cargo-build-lock", ".cargo-lock", ".cargo-artifact-lock")
UNIT_FOLDERS = (".fingerprint", "deps", "build", "examples")
FLAG_VARIABLES = re.compile(r"RUSTFLAGS|CARGO_ENCODED_RUSTFLAGS|CARGO_BUILD_\w+|CARGO_PROFILE_\w+|CARGO_TARGET_\w+_RUSTFLAGS")
UNIT_HASH = re.compile(r"-([0-9a-f]{16})(?=\.|$)")
HEX_NAME = re.compile(r"[0-9a-f]{16}")
GLOBAL_OPTIONS_WITH_VALUE = {"--config", "--color", "-Z", "-C"}  # those that may stand before the subcommand
MESSAGES = {"compiler-artifact", "compiler-message", "build-script-executed", "build-finished"}
BUSY = 3
DAY = 86400
GIB = 1 << 30


class Refused(Exception):
    """Nothing may be touched."""


def is_link(info: os.stat_result) -> bool:
    """A symlink, or on Windows any reparse point, which includes junctions."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def real_folder(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not is_link(info)


Seen = dict[str, tuple[os.stat_result, list[str]]]


def walk(path: str | Path, seen: Seen | None = None) -> Iterator[tuple[str, os.stat_result]]:
    """The path and everything below it. Links are listed, never followed. Plain texts: a Path per file costs more.

    `seen` remembers every answer of the system, so that a second walk with it asks nothing. What disappears meanwhile
    (an editor's compiler works in folders without a lock) is left out."""
    path = os.fspath(path)
    if seen is None or (known := seen.get(path)) is None:
        try:
            info = os.lstat(path)
            names = os.listdir(path) if stat.S_ISDIR(info.st_mode) and not is_link(info) else []
        except FileNotFoundError:
            return
        known = info, names
        if seen is not None:
            seen[path] = known
    info, names = known
    yield path, info
    for name in names:
        yield from walk(os.path.join(path, name), seen)


def size_of(infos: Iterable[os.stat_result], only_freed: bool = False) -> int:
    """Bytes of the files, hard links counted once. `only_freed` leaves out files that have a link elsewhere."""
    seen: dict[tuple[int, int], tuple[int, int, int]] = {}
    for info in infos:
        if stat.S_ISREG(info.st_mode):
            key = (info.st_dev, info.st_ino)
            seen[key] = (info.st_size, info.st_nlink, seen.get(key, (0, 0, 0))[2] + 1)
    return sum(size for size, links, found in seen.values() if not only_freed or found >= links)


def try_lock(path: Path, create: bool, exclusive: bool = True) -> int | None:
    """An open locked file the way Cargo locks it (flock, or LockFileEx on Windows), or None if someone holds it."""
    if os.path.lexists(path) and is_link(os.lstat(path)):
        raise Refused(f"{path} is a link")
    handle = os.open(path, os.O_RDWR | (os.O_CREAT if create else 0), 0o666)
    if os.name == "nt":
        import msvcrt
        from ctypes import wintypes

        class Overlapped(ctypes.Structure):
            _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                        ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD), ("event", wintypes.HANDLE)]

        lock = ctypes.WinDLL("kernel32", use_last_error=True).LockFileEx
        lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                         ctypes.POINTER(Overlapped)]
        lock.restype = wintypes.BOOL
        fail_immediately, exclusive_lock, whole = 1, 2, 0xFFFFFFFF
        flags = fail_immediately | (exclusive_lock if exclusive else 0)
        locked = bool(lock(msvcrt.get_osfhandle(handle), flags, 0, whole, whole, ctypes.byref(Overlapped())))
    else:
        import fcntl
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            locked = True
        except OSError:
            locked = False
    if not locked:
        os.close(handle)
        return None
    return handle


def load_state(target: Path) -> dict[str, Any]:
    path = target / STATE
    if not os.path.lexists(path):
        return {"version": 1, "records": {}, "units": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        # No `assert`: `python -O` leaves those out, and a misread record would have used files deleted.
        whole = state["version"] == 1 and all(
            isinstance(names, list) and all(isinstance(name, str) for name in names)
            for record in state["records"].values() for key in ("units", "packages", "whole")
            for names in record[key].values())
        whole = whole and all(isinstance(record["time"], (int, float)) for record in state["records"].values())
        if not whole or not all(isinstance(unit["used"], (int, float)) for unit in state["units"].values()):
            raise ValueError("not a record of this tool")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Refused(f"{path} cannot be read; delete it and record again") from error
    return state


def save_state(target: Path, state: dict[str, Any]) -> None:
    temporary = target / f"{STATE}.{os.getpid()}.tmp"
    try:
        temporary.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(temporary, target / STATE)
    finally:
        temporary.unlink(missing_ok=True)


def check_target(target: Path) -> None:
    tag = target / "CACHEDIR.TAG"
    try:
        text = tag.read_text(encoding="utf-8") if not is_link(os.lstat(tag)) else ""
    except (OSError, ValueError):
        text = ""
    if not text.startswith("Signature: 8a477f597d28d172789f06886806bc55") or "created by cargo" not in text:
        raise Refused(f"{target} has no CACHEDIR.TAG written by Cargo")


def program(name: str) -> list[str]:
    replaced = os.environ.get(f"CACHEKEEPER_{name.upper()}")
    return shlex.split(replaced) if replaced else [os.environ.get("RUSTC", name) if name == "rustc" else name]


def option(args: list[str], name: str) -> str | None:
    value = None
    for position, arg in enumerate(args):
        if arg == "--":
            break
        if arg == name and position + 1 < len(args):
            value = args[position + 1]
        elif arg.startswith(name + "="):
            value = arg[len(name) + 1:]
    return value


def with_messages(args: list[str]) -> list[str]:
    """The arguments with the message format right after the subcommand.

    Further on it could be taken for an argument of the program: `cargo run hello` passes on all that follows `hello`."""
    position = 0
    while position < len(args) and args[position].startswith(("+", "-")):
        position += 2 if args[position] in GLOBAL_OPTIONS_WITH_VALUE else 1
    return [*args[:position + 1], "--message-format=json-render-diagnostics", *args[position + 1:]]


def package(spec: str) -> tuple[str, str]:
    """Name and version from a package id such as `registry+URL#name@1.0.0` or `path+file:///dir/name#1.0.0`."""
    source, _, fragment = spec.rpartition("#")
    name, at, version = fragment.partition("@")
    if at:
        return name, version
    if fragment[:1].isdigit():
        return source.split("?")[0].rstrip("/").rsplit("/", 1)[-1], fragment
    return fragment, "?"


def crate_name(file: Path) -> str:
    stem = UNIT_HASH.sub("", file.name).split(".")[0].replace("-", "_")
    return stem.removeprefix("lib") if file.suffix not in ("", ".exe") else stem


def unit_folders(profile: Path, package_name: str) -> Iterator[Path]:
    """`build/<package>/<hash>` folders, the new layout; links are not entered."""
    folder = profile / "build" / package_name
    if real_folder(profile / "build") and real_folder(folder):
        yield from (path for path in sorted(folder.iterdir()) if HEX_NAME.fullmatch(path.name))


def is_profile(folder: Path) -> bool:
    if real_folder(folder / ".fingerprint"):
        return True
    build = folder / "build"
    return real_folder(build) and any(next(unit_folders(folder, path.name), None) for path in build.iterdir())


def unit_ids(parts: tuple[str, ...]) -> set[str]:
    """The units a path below a profile folder belongs to: `package/HASH` in the new layout, `HASH` in the old."""
    if len(parts) > 2 and parts[0] == "build" and HEX_NAME.fullmatch(parts[2]):
        return {f"{parts[1]}/{parts[2]}"}
    return {match for part in parts for match in UNIT_HASH.findall(part)}


class Listing:
    """The files of some folders by suffix, each folder read once however many files are looked up in it."""

    def __init__(self) -> None:
        self.folders: dict[Path, dict[str, list[Path]]] = {}
        self.stats: dict[tuple[Path, str], list[tuple[Path, os.stat_result]]] = {}

    def files(self, folder: Path, suffix: str) -> list[tuple[Path, os.stat_result]]:
        if folder not in self.folders:
            found = self.folders[folder] = {}
            for path in folder.iterdir() if real_folder(folder) else ():
                found.setdefault(path.suffix, []).append(path)
        if (folder, suffix) not in self.stats:
            known = self.stats[folder, suffix] = []
            for path in self.folders[folder].get(suffix, []):
                with contextlib.suppress(FileNotFoundError):  # a link to nothing
                    known.append((path, os.stat(path)))
        return self.stats[folder, suffix]


def twins(uplifted: Path, package_name: str, listing: Listing) -> list[Path]:
    """The files in a unit that an uplifted file (`debug/app`, no hash) is a link to or a copy of."""
    in_examples = uplifted.parent.name == "examples"
    profile = uplifted.parent.parent if in_examples else uplifted.parent
    folders = [uplifted.parent if in_examples else profile / "deps",
               *(unit / "out" for unit in unit_folders(profile, package_name) if real_folder(unit))]
    wanted = os.stat(uplifted)
    others = [(path, info) for folder in folders for path, info in listing.files(folder, uplifted.suffix)
              if info.st_size == wanted.st_size and path != uplifted]
    same = [path for path, info in others if os.path.samestat(wanted, info)]
    if not same and stat.S_ISREG(wanted.st_mode):
        same = [path for path, info in others if stat.S_ISREG(info.st_mode)
                and filecmp.cmp(uplifted, path, shallow=False)]
    return same


def used_files(target: Path, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Which units these Cargo messages name, per profile folder (relative to the target folder)."""
    units: dict[str, set[str]] = {}
    whole: dict[str, set[str]] = {}
    packages: dict[str, set[str]] = {}
    learned: dict[str, dict[str, str]] = {}
    listing = Listing()
    profiles: dict[Path, bool] = {}

    def known_profile(folder: Path) -> bool:
        if folder not in profiles:
            profiles[folder] = is_profile(folder)
        return profiles[folder]

    for message in messages:
        if message["reason"] == "compiler-artifact":
            files = message["filenames"]
        elif message["reason"] == "build-script-executed":
            files = [message["out_dir"]]
        else:
            continue
        name, version = package(message["package_id"])
        packages.setdefault(name, set()).add(version)
        for file in map(Path, files):
            try:
                parts = file.resolve().relative_to(target).parts
            except ValueError:
                continue
            depth = next((n for n in (1, 2) if n < len(parts) and known_profile(target.joinpath(*parts[:n]))), None)
            if depth is None:
                continue
            profile = "/".join(parts[:depth])
            found = units.setdefault(profile, set())
            ids = unit_ids(parts[depth:])
            if not ids and file.exists():
                same = twins(target.joinpath(*parts), name, listing)
                ids = {unit for path in same for unit in unit_ids(path.relative_to(target).parts[depth:])}
                if not same:
                    kept = whole.setdefault(profile, set())
                    kept.add(crate_name(file))
                    if next(unit_folders(target.joinpath(*parts[:depth]), name), None):  # units named by package there
                        kept.add(name.replace("-", "_"))
            found |= ids
            for unit in ids:
                learned[f"{profile}/{unit}"] = {"name": name, "version": version}
    return {"units": {key: sorted(value) for key, value in units.items()},
            "whole": {key: sorted(value) for key, value in whole.items()},
            "packages": {key: sorted(value) for key, value in packages.items()}, "learned": learned}


def build(command: list[str]) -> tuple[int, list[dict[str, Any]]]:
    """Run Cargo, keeping its JSON messages and passing everything else through byte for byte."""
    messages: list[dict[str, Any]] = []
    sys.stdout.flush()
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        assert process.stdout
        for line in process.stdout:
            message = None
            if line.startswith(b"{"):
                with contextlib.suppress(ValueError):
                    message = json.loads(line)
            if isinstance(message, dict) and message.get("reason") in MESSAGES:
                messages.append(message)
                if message["reason"] == "build-finished":
                    break
            else:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
        while chunk := process.stdout.read1(65536):  # tests or the program itself: not Cargo's messages any more
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
    return process.returncode, messages


def record(command: list[str]) -> int:
    if command[:1] == ["--"]:
        command = command[1:]
    if not command or Path(command[0]).stem != "cargo":
        raise Refused("usage: record -- cargo <build|test|clippy|...> [options]")
    args = command[1:]
    if option(args, "--message-format") is not None:
        raise Refused("record sets --message-format itself")
    cargo = program("cargo") if command[0] == "cargo" else [command[0]]
    status, messages = build([*cargo, *with_messages(args)])
    if status:
        return status
    try:
        remember(cargo, args, messages)
    except (Refused, OSError, subprocess.CalledProcessError) as error:
        print(f"cachekeeper: the build worked but was not recorded: {error}", file=sys.stderr)
    return status


def remember(cargo: list[str], args: list[str], messages: list[dict[str, Any]]) -> None:
    toolchain = args[0] if args and args[0].startswith("+") else None
    asked = [*cargo, *([toolchain] if toolchain else []), "metadata", "--format-version=1", "--no-deps"]
    for name in ("--manifest-path", "--config"):
        if value := option(args, name):
            asked += [name, value]
    about = json.loads(subprocess.run(asked, check=True, capture_output=True).stdout)
    if about.get("build_directory") not in (None, about["target_directory"]):
        raise Refused("a separate build.build-dir is not supported")
    target = Path(option(args, "--target-dir") or about["target_directory"]).resolve()
    check_target(target)
    environment = {**os.environ, **({"RUSTUP_TOOLCHAIN": toolchain[1:]} if toolchain else {})}
    rustc = subprocess.run([*program("rustc"), "-vV"], check=True, capture_output=True, env=environment)
    lockfile = Path(about["workspace_root"]) / "Cargo.lock"
    flags = {key: value for key, value in sorted(os.environ.items()) if FLAG_VARIABLES.fullmatch(key)}

    for _ in range(600):
        if (lock := try_lock(target / STATE_LOCK, create=True)) is not None:
            break
        time.sleep(0.1)
    else:
        raise Refused(f"{target / STATE_LOCK} stays locked")
    try:
        state = load_state(target)
        used = used_files(target, messages)
        if not any(used["units"].values()):
            raise Refused("no unit file names found; is this a build folder layout it does not know?")
        now = time.time()
        for key, unit in used.pop("learned").items():
            state["units"][key] = {**unit, "used": now}
        key = json.dumps([args, os.getcwd(), flags])
        state["records"][key] = {**used, "command": shlex.join(["cargo", *args]), "flags": flags, "time": now,
                                 "rustc": rustc.stdout.decode(errors="replace"),
                                 "lock": hashlib.sha256(lockfile.read_bytes()).hexdigest()}
        save_state(target, state)
    finally:
        os.close(lock)


@dataclass
class Unit:
    fingerprints: list[Path] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    name: str = ""
    version: str = "?"
    used: float = 0.0
    size: int = 0
    linked: bool = False
    has_files: bool = False  # something besides the fingerprint
    folder: Path | None = None  # new layout: the unit's own folder
    infos: list[os.stat_result] = field(default_factory=list)  # of every path in it, so that its size needs no second walk

    def look(self, seen: Seen) -> None:
        for paths, output in ((self.fingerprints, False), (self.files, True)):
            for top in paths:
                for path, info in walk(top, seen):
                    self.infos.append(info)
                    self.linked = self.linked or is_link(info)
                    self.used = max(self.used, info.st_mtime)
                    if output and (is_link(info) or not stat.S_ISDIR(info.st_mode)) and os.path.basename(path) != ".lock":
                        self.has_files = True


def profile_folders(target: Path) -> list[Path]:
    """`debug`, `release`, `<triple>/debug`, ...: every folder with units, not reached through a link."""
    found = []
    for first in sorted(target.iterdir()):
        if real_folder(first):
            for folder in [first, *sorted(path for path in first.iterdir() if real_folder(path))]:
                if is_profile(folder):
                    found.append(folder)
    return found


def units_in(folder: Path, seen: Seen) -> dict[str, Unit]:
    """The units of a profile folder in either layout, by the ids `unit_ids` gives."""
    units: dict[str, Unit] = {}
    for kind in UNIT_FOLDERS:
        if not real_folder(folder / kind):
            continue
        for path in sorted((folder / kind).iterdir()):
            if not (match := UNIT_HASH.search(path.name)):
                for top in unit_folders(folder, path.name) if kind == "build" else ():
                    unit = units[f"{path.name}/{top.name}"] = Unit(name=path.name, folder=top)
                    if not real_folder(top):
                        unit.files = [top]
                        continue
                    for child in sorted(top.iterdir()):
                        (unit.fingerprints if child.name == "fingerprint" else unit.files).append(child)
                continue
            unit = units.setdefault(match[1], Unit())
            (unit.fingerprints if kind == ".fingerprint" else unit.files).append(path)
            stem = path.name[:match.start()]
            if kind == ".fingerprint":
                unit.name = stem
            else:
                unit.name = unit.name or stem.removeprefix("lib")
    for unit in units.values():
        unit.look(seen)
    return units


def remove(path: Path) -> None:
    info = os.lstat(path)
    if stat.S_ISDIR(info.st_mode) and not is_link(info):
        for name in os.listdir(path):
            remove(path / name)
        os.rmdir(path)
        return
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def plan(target: Path, folders: list[Path], state: dict[str, Any], grace_days: float,
         max_bytes: float | None, seen: Seen) -> tuple[list[tuple[str, Unit, str]], int]:
    """The units to delete as (key, unit, reason), and the size of the folder before."""
    records = state["records"].values()
    current: dict[str, set[str]] = {}
    for one in records:
        for name, versions in one["packages"].items():
            current.setdefault(name, set()).update(versions)
    now = time.time()
    unused: list[tuple[str, Unit]] = []
    for folder in folders:
        profile = folder.relative_to(target).as_posix()
        if not any(profile in one["units"] for one in records):
            print(f"kept: {profile} (no recorded command built there)")
            continue
        used = {unit for one in records for unit in one["units"].get(profile, [])}
        whole = {name for one in records for name in one["whole"].get(profile, [])}
        for unit_id, unit in units_in(folder, seen).items():
            key = f"{profile}/{unit_id}"
            if known := state["units"].get(key):
                unit.name, unit.version = known["name"], known["version"]
                unit.used = max(unit.used, known["used"])
            if unit_id in used or whole & {unit.name.replace("-", "_"), *map(crate_name, unit.files)}:
                continue
            # A fingerprint alone can belong to a used unit (old layout, no hash in its file names), and a folder
            # with nothing but an empty out/ is Cargo's own (new layout): both stay.
            if not unit.has_files:
                continue
            if unit.linked:
                print(f"kept: {profile}/{unit.name} {unit_id[-16:]} (contains a link)")
                continue
            unit.size = size_of(unit.infos, only_freed=True)
            unused.append((key, unit))

    total = size_of(info for _, info in walk(target, seen))
    left = total
    chosen = []
    for key, unit in sorted(unused, key=lambda item: item[1].used):
        days = max(0.0, now - unit.used) / DAY
        replaced = unit.version != "?" and unit.name in current and unit.version not in current[unit.name]
        reason = f"replaced by {', '.join(sorted(current[unit.name]))}" if replaced else "no recorded command uses it"
        if grace_days == 0 or days >= grace_days:
            reason += f", unused {days:.0f} days"
        elif max_bytes is not None and left > max_bytes:
            reason += ", over the size limit"
        else:
            continue
        left -= unit.size
        chosen.append((key, unit, reason))
    return chosen, total


def clean(target: Path, apply: bool, grace_days: float, max_gb: float | None, forget_days: float | None = None) -> int:
    target = target.resolve()
    check_target(target)
    locks: list[int] = []
    try:
        folders = profile_folders(target)
        # Cargo holds .cargo-lock only shared while it builds, so only an exclusive attempt on each one is safe.
        wanted = [target / STATE_LOCK, *(folder / name for folder in folders for name in CARGO_LOCKS)]
        for path in wanted:
            if not apply and not os.path.lexists(path):
                continue
            if (handle := try_lock(path, create=apply)) is None:
                print(f"nothing done: {path} is locked, a build or another clean is running")
                return BUSY
            locks.append(handle)
        state = load_state(target)
        if not state["records"]:
            raise Refused("nothing is recorded, so nothing can be called unused")
        if forget_days is not None:
            oldest = time.time() - forget_days * DAY
            for key in [key for key, one in state["records"].items() if one["time"] < oldest]:
                print(f"{'forgotten' if apply else 'would forget'}: {state['records'].pop(key).get('command', key)}")
            if not state["records"]:
                raise Refused(f"every command was last recorded over {forget_days:g} days ago; nothing done")
        seen: Seen = {}  # the locks are held, so one look at every file is enough
        chosen, total = plan(target, folders, state, grace_days, None if max_gb is None else max_gb * GIB, seen)
        report(chosen, total, apply, max_gb)
        for folder in folders:
            if (folder / "incremental").is_dir() and real_folder(folder / "incremental"):
                size = size_of(info for _, info in walk(folder / "incremental", seen))
                print(f"kept: {folder.relative_to(target).as_posix()}/incremental {size / 1e6:.1f} MB (not unit files)")
        if apply:
            delete(chosen, state)
            save_state(target, state)
    finally:
        for handle in locks:
            os.close(handle)
    return 0


def delete(chosen: list[tuple[str, Unit, str]], state: dict[str, Any]) -> None:
    """All fingerprints go first: stopped halfway, Cargo finds no fingerprint and builds again."""
    failed = set()
    for key, unit, _ in chosen:
        try:
            for path in unit.fingerprints:
                remove(path)
        except OSError as error:
            print(f"kept, could not delete: {error}")
            failed.add(key)
    for key, unit, _ in chosen:
        if key in failed:
            continue
        try:
            for path in unit.files:
                remove(path)
            if unit.folder:  # rmdir takes only empty folders
                for empty in (unit.folder, unit.folder.parent):
                    with contextlib.suppress(OSError):
                        empty.rmdir()
            state["units"].pop(key, None)
        except OSError as error:
            print(f"left behind, could not delete: {error}")


def report(chosen: list[tuple[str, Unit, str]], total: int, apply: bool, max_gb: float | None) -> None:
    libraries: dict[tuple[str, str, str], int] = {}
    for _, unit, reason in chosen:
        key = (unit.name, unit.version, reason)
        libraries[key] = libraries.get(key, 0) + unit.size
    for (name, version, reason), size in sorted(libraries.items()):
        print(f"{'delete' if apply else 'would delete'}: {name} {version} ({reason}) {size / 1e6:.1f} MB")
    freed = sum(unit.size for _, unit, _ in chosen)
    print(f"total: {len(chosen)} units, {freed / 1e6:.1f} MB of {total / 1e6:.1f} MB"
          + ("" if apply else "; nothing deleted without --apply"))
    if max_gb is not None and total - freed > max_gb * GIB:
        print(f"still over {max_gb} GB: the rest is used by recorded commands or is not a unit")


def amount(text: str) -> float:
    """A number that is not negative: a grace period of -7 days would delete everything unused."""
    if not (value := float(text)) >= 0:  # "nan" is not either
        raise argparse.ArgumentTypeError(f"{text} is not 0 or more")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("record", help="run a cargo command and note what it used").add_argument(
        "command", nargs=argparse.REMAINDER)
    cleaning = commands.add_parser("clean", help="delete unused units")
    cleaning.add_argument("--target-dir", type=Path, default=Path(os.environ.get("CARGO_TARGET_DIR") or "target"))
    cleaning.add_argument("--apply", action="store_true", help="delete; without it only list")
    cleaning.add_argument("--grace-days", type=amount, default=7)
    cleaning.add_argument("--max-gb", type=amount)
    cleaning.add_argument("--forget-days", type=amount, help="commands not recorded for this long protect nothing any more")
    args = parser.parse_args(argv)
    try:
        if args.action == "record":
            return record(args.command)
        return clean(args.target_dir, args.apply, args.grace_days, args.max_gb, args.forget_days)
    except (Refused, OSError) as error:
        print(f"cachekeeper: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
