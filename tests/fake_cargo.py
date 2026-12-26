"""Stands in for cargo in the tests: no compiler, only canned answers.

FAKE_PROFILE (JSON) is the profile that the one compiler call of the project is planned with; without it there is no plan.
FAKE_CONFIG (JSON) is the project's own cargo config, FAKE_KIND (JSON) the kind of its one target, FAKE_BREAK_TESTS and FAKE_FAIL_BUILD name a change id whose
switch makes the tests or the build fail. A build leaves the time it stands for in the target folder, so the tests need
not depend on how busy the machine is.
"""
import json
import os
import sys
from pathlib import Path

SWITCHES = {"no-incremental": "CARGO_INCREMENTAL=0", "parallel-front-end": "-Zthreads=8"}


def main() -> int:
    words = sys.argv[1:]
    said = " ".join([*words, os.environ.get("RUSTFLAGS", ""),
                     f"CARGO_INCREMENTAL={os.environ.get('CARGO_INCREMENTAL', '1')}"])
    on = {change for change, switch in SWITCHES.items() if switch in said}
    if "fetch" in words:
        if os.environ.get("FAKE_NO_FETCH"):
            print("error: no network", file=sys.stderr)
        return 101 if os.environ.get("FAKE_NO_FETCH") else 0
    if "-vV" in words:
        print(os.environ.get("FAKE_VERSION", "cargo 1.0.0 (fake)"))
        return 0
    if "metadata" in words:
        lib = {"kind": json.loads(os.environ.get("FAKE_KIND", '["lib"]')), "src_path": str(Path.cwd() / "lib.rs")}
        print(json.dumps({"packages": [{"id": "demo", "targets": [lib]}], "workspace_default_members": ["demo"]}))
        return 0
    if "config" in words:
        found = json.loads(os.environ.get("FAKE_CONFIG", "{}")).get(words[-1])
        if found is None:
            return 101
        print(json.dumps(found))
        return 0
    if "--unit-graph" in words:
        if "FAKE_PROFILE" not in os.environ:
            return 101
        profile = {"incremental": True, **json.loads(os.environ["FAKE_PROFILE"])}
        if os.environ.get("CARGO_INCREMENTAL") == "0":
            profile["incremental"] = False
        for name, _, value in (word.partition("=") for word in words if word.startswith(f"profile.{profile['name']}.")):
            profile[name.split(".", 2)[2]] = value
        unit = {"pkg_id": "demo", "target": {}, "mode": "build", "platform": None, "features": [], "profile": profile}
        print(json.dumps({"units": [unit], "roots": [0]}))
        return 0
    fail_once = Path(os.environ.get("FAKE_FAIL_ONCE", "no-such-file"))  # exists: fail this build and delete it
    if fail_once.exists():
        fail_once.unlink()
        return 101
    if "FAKE_SAY" in os.environ:
        print(os.environ["FAKE_SAY"])
    if os.environ.get("FAKE_FAIL_BUILD") in on:
        print("error: could not compile")
        return 101
    if "test" in words:
        if os.environ.get("FAKE_BREAK_TESTS") in on:
            print("test result: FAILED. 6 passed; 1 failed; 0 ignored")
            return 101
        print("test result: ok. 7 passed; 0 failed; 0 ignored")
        return 0
    seconds = 0.3 * (0.2 if "parallel-front-end" in on else 1) * (2.5 if "no-incremental" in on else 1)
    target = Path(os.environ["CARGO_TARGET_DIR"])
    target.mkdir(parents=True, exist_ok=True)
    (target / "built").write_text(str(seconds), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
