"""The proof with the real cargo, on a generated workspace. Run by .github/workflows/cache-manager.yml only.

    python prove.py EMPTY_FOLDER

It builds and records, updates one dependency, records again, then checks what `clean` does: nothing while a build
holds the lock, the old version's files gone afterwards, nothing to compile, and the same test results as from scratch.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from cachekeeper import package

KEEPER = Path(__file__).resolve().parent / "cachekeeper.py"
OLD, NEW = "1.0.10", "1.0.14"
CHANGED = {"itoa", "helper", "hello-app"}
BUSY = 3
FILES = {
    "Cargo.toml": '[workspace]\nmembers = ["app", "helper"]\nresolver = "2"\n',
    "helper/Cargo.toml": '[package]\nname = "helper"\nversion = "0.1.0"\nedition = "2021"\n\n'
                         '[dependencies]\nitoa = "1"\n',
    "helper/src/lib.rs": "pub fn show(n: u32) -> String {\n    itoa::Buffer::new().format(n).to_owned()\n}\n\n"
                         "#[test]\nfn shows() {\n    assert_eq!(show(7), \"7\");\n}\n",
    "app/Cargo.toml": '[package]\nname = "hello-app"\nversion = "0.1.0"\nedition = "2021"\n\n'
                      '[dependencies]\nhelper = { path = "../helper" }\nmemchr = "2"\npaste = "1"\n',
    "app/build.rs": """fn main() {
    println!("cargo:rerun-if-env-changed=HOLD");
    if let Ok(folder) = std::env::var("HOLD") {
        let folder = std::path::Path::new(&folder);
        std::fs::write(folder.join("holding"), "").unwrap();
        for _ in 0..6000 {
            if folder.join("release").exists() {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
    }
}
""",
    "app/src/lib.rs": "paste::paste! {\n    pub fn [<answer _text>]() -> String {\n"
                      "        assert!(memchr::memchr(b'4', b\"42\").is_some());\n        helper::show(42)\n    }\n}\n",
    "app/src/main.rs": 'fn main() {\n    println!("{}", hello_app::answer_text());\n}\n',
    "app/tests/answer.rs": "#[test]\nfn answers() {\n    assert_eq!(hello_app::answer_text(), \"42\");\n}\n",
    "app/examples/demo.rs": 'fn main() {\n    println!("{}", hello_app::answer_text());\n}\n',
}


def check(true: bool, what: str) -> None:
    print(("ok: " if true else "FAILED: ") + what, flush=True)
    if not true:
        raise SystemExit(1)


class Workspace:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.root = folder / "workspace"
        self.target = self.root / "target"
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8", newline="\n")

    def cargo(self, *args: str) -> str:
        print("$ cargo", *args, flush=True)
        done = subprocess.run(["cargo", *args], cwd=self.root, stdout=subprocess.PIPE, text=True)
        if done.returncode:
            raise SystemExit(f"cargo failed:\n{done.stdout}")
        return done.stdout

    def keeper(self, *args: str, expect: int = 0) -> str:
        print("$ cachekeeper", *args, flush=True)
        done = subprocess.run([sys.executable, str(KEEPER), *args], cwd=self.root, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        print(done.stdout, flush=True)
        check(done.returncode == expect and "not recorded" not in done.stdout, f"exit code {expect}")
        return done.stdout

    def record(self) -> None:
        self.keeper("record", "--", "cargo", "build")
        self.keeper("record", "--", "cargo", "test")

    def compile(self) -> dict[str, set[bool]]:
        """Build everything; for each package, whether its units were fresh."""
        fresh: dict[str, set[bool]] = {}
        for command in (("build",), ("test", "--no-run")):
            for line in self.cargo(*command, "--message-format=json").splitlines():
                message = json.loads(line)
                if message["reason"] == "compiler-artifact":
                    fresh.setdefault(package(message["package_id"])[0], set()).add(message["fresh"])
        return fresh

    def hashes(self) -> set[str]:
        """The unit hashes of the three packages that an update of itoa changes, in either build folder layout."""
        profile = self.target / "debug"
        output = r"(?:lib)?(?:itoa|helper|hello_app|hello-app|answer|demo)"
        found = set()
        for part in ("deps", "examples"):  # up to Cargo 1.99: deps/name-HASH
            for path in (profile / part).glob("*"):
                if match := re.match(output + r"-([0-9a-f]{16})(?:\.|$)", path.name):
                    found.add(match[1])
        for package_name in CHANGED:  # from 1.100: build/package/HASH/out/name, not the build scripts
            for path in (profile / "build" / package_name).glob("*/out/*"):
                if re.match(output + r"(?:-[0-9a-f]{16})?(?:\.|$)", path.name):
                    found.add(path.parts[-3])
        return found

    def paths(self, hashes: set[str] | None = None) -> set[str]:
        return {path.relative_to(self.target).as_posix() for path in self.target.rglob("*")
                if "incremental" not in path.parts and (hashes is None or any(h in path.name for h in hashes))}

    def test_results(self, *args: str) -> list[str]:
        return [line.split("; finished in")[0] for line in self.cargo("test", *args).splitlines()
                if line.startswith(("test ", "running "))]

    def clean_during_a_build(self, stale: set[str]) -> None:
        hold = self.folder / "hold"
        hold.mkdir()
        building = subprocess.Popen(["cargo", "build"], cwd=self.root, env={**os.environ, "HOLD": str(hold)})
        try:
            end = time.monotonic() + 300
            while not (hold / "holding").exists():
                if building.poll() is not None or time.monotonic() > end:
                    raise SystemExit("the build script never started holding")
                time.sleep(0.1)
            before = self.paths(stale)
            said = self.keeper("clean", "--apply", "--grace-days", "0", expect=BUSY)
            check("nothing done" in said and before and self.paths(stale) == before,
                  "a clean during a build deletes nothing")
        finally:
            (hold / "release").touch()
            building.wait(600)
        check(building.returncode == 0, "the held build finished")


def main() -> None:
    work = Workspace(Path(sys.argv[1]).resolve())
    work.cargo("generate-lockfile")
    work.cargo("update", "-p", "itoa", "--precise", OLD)
    work.compile()
    work.record()
    old = work.hashes()
    check(bool(old), "found the units of the first build")

    work.cargo("update", "-p", "itoa", "--precise", NEW)
    fresh = work.compile()
    rebuilt = {name for name, seen in fresh.items() if False in seen}
    check(rebuilt == CHANGED, f"after the update only itoa and what depends on it was compiled: {sorted(rebuilt)}")
    check({"memchr", "paste"} <= set(fresh) - rebuilt, "the other libraries were left alone")
    work.record()
    new = work.hashes() - old

    work.clean_during_a_build(old)
    work.compile()  # HOLD is gone again, so the build script runs once more
    before = work.paths()
    work.keeper("clean", "--grace-days", "0")
    check(work.paths() == before, "a dry run changes nothing")
    said = work.keeper("clean", "--apply", "--grace-days", "0")
    check(f"delete: itoa {OLD} (replaced by {NEW}" in said, "the old version is named")
    left = sorted(work.paths(old))
    check(not left, f"no file of the old units is left: {left[:20]}")
    check(bool(new) and new <= work.hashes(), "the new units are all there")

    fresh = work.compile()
    check(all(seen == {True} for seen in fresh.values()), "the next build compiles nothing")
    results = work.test_results()
    check({"test shows ... ok", "test answers ... ok"} <= set(results), "both tests ran and passed")
    check(results == work.test_results("--target-dir", str(work.folder / "empty")),
          "tests give the same results as from an empty folder")


if __name__ == "__main__":
    main()
