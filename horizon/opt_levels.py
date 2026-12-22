"""Times one of Horizon's optimised helper crates under cheaper compiler settings, its own work included.

    python opt_levels.py HORIZON_FOLDER RESULTS_FOLDER horizon-mod-api-gen|horizon-mod-package

Every round takes each setting once, in a rotating order. A setting is only worth taking when what it saves in
compiling is more than what the crate's own runs then lose, so both are timed. The dependencies are built beforehand.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SETTINGS = {
    "today": {},
    "16-units": {"codegen-units": "16"},
    "level-2": {"opt-level": "2"},
    "level-1": {"opt-level": "1"},
}


def digest(folder: Path) -> str:
    found = hashlib.sha256()
    for path in sorted(path for path in folder.rglob("*") if path.is_file()):
        found.update(path.relative_to(folder).as_posix().encode() + b"\0" + path.read_bytes())
    return found.hexdigest()


def main() -> int:
    root, results, crate = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3]
    results.mkdir(parents=True, exist_ok=True)
    rounds = int(os.environ.get("RUNS", "3"))
    source = root / "crates" / crate / "src" / "lib.rs"
    original = source.read_bytes()
    generator = crate == "horizon-mod-api-gen"
    build_args = ["build", "--locked", "-p", crate, *(["--example", "hook_snapshot"] if generator else ["--lib"])]

    def cargo(name: str, *args: str) -> tuple[float, str]:
        flags = [part for key, value in SETTINGS[name].items()
                 for part in ("--config", f"profile.dev.package.{crate}.{key}={value}")]
        env = {**os.environ, "CARGO_TARGET_DIR": str(root / "target" / name), "CARGO_INCREMENTAL": "1"}
        began = time.perf_counter()
        done = subprocess.run(["cargo", *flags, *args], cwd=root, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace")
        seconds = time.perf_counter() - began
        if done.returncode:
            print(done.stdout[-8000:])
            raise SystemExit(f"{name}: cargo {args[0]} failed")
        return seconds, done.stdout

    for name in SETTINGS:
        cargo(name, *build_args)
        cargo(name, "test", "--locked", "-p", crate, "--lib", "--no-run")
    names, outputs, passed = list(SETTINGS), {}, {}
    for block in range(rounds):
        for name in names[block % len(names):] + names[:block % len(names)]:
            row: dict[str, object] = {"crate": crate, "setting": name, "block": block, "cores": os.cpu_count()}
            cargo(name, "clean", "-p", crate)
            row["build"], said = cargo(name, *build_args)
            if len(re.findall(r"^\s*Compiling ", said, re.M)) != 1:
                raise SystemExit(f"{name}: expected to compile only {crate}:\n{said}")
            source.write_bytes(original + f"\n// edit {block}\n".encode())
            row["edit"], _ = cargo(name, *build_args)
            source.write_bytes(original)
            if generator:
                out = results.parent / "out" / name
                out.mkdir(parents=True, exist_ok=True)
                program = root / "target" / name / "debug" / "examples" / "hook_snapshot"
                began = time.perf_counter()
                subprocess.run([str(program), str(out), str(root)], check=True, stdout=subprocess.DEVNULL)
                row["run"] = time.perf_counter() - began
                outputs[name] = digest(out)
            row["test_build"], _ = cargo(name, "test", "--locked", "-p", crate, "--lib", "--no-run")
            row["test_run"], said = cargo(name, "test", "--locked", "-p", crate, "--lib")
            passed[name] = re.findall(r"^test result: ok\. (\d+) passed; 0 failed; (\d+) ignored", said, re.M)
            line = json.dumps({key: round(value, 2) if isinstance(value, float) else value for key, value in row.items()})
            print(line, flush=True)
            with (results / f"{crate}.jsonl").open("a", encoding="utf-8", newline="\n") as file:
                file.write(line + "\n")
    print("tests:", passed, "\ngenerated files:", outputs)
    if len({json.dumps(value) for value in passed.values()}) != 1 or not passed["today"] or len(set(outputs.values())) > 1:
        raise SystemExit("the settings do not give the same results")
    return 0


if __name__ == "__main__":
    sys.exit(main())
