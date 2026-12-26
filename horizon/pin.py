"""The Horizon commit that everything here measures, and moving all of it to another one.

    python horizon/pin.py                                    says which commit, and fails when the files disagree
    python horizon/pin.py HORIZON_FOLDER --to COMMIT         moves every file to that commit, if the patches still apply

HORIZON_FOLDER is a clone that has the commit; neither its files nor its index are changed. A patch that no longer applies
must be renewed by hand first: apply it with `git apply --3way`, solve the conflicts and save `git diff HEAD` over it.
Applying is not proof: afterwards run the `horizon` and `horizon-python` workflows, which compare both sides.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATCHES = ("generator.diff", "python-tests.diff")
# Where a commit is named: a workflow's checkout of Horizon, a workflow's variable, an entry of projects.json.
PIN = re.compile(r'(repository: horizon-rust/horizon\n\s+ref: |\bHORIZON: |"repo": "horizon-rust/horizon",\n\s+"sha": ")'
                 r'([0-9a-f]{40})\b')


def pins(root: Path = ROOT) -> dict[Path, set[str]]:
    """The commits that each file names."""
    files = [root / "projects.json", *sorted((root / ".github" / "workflows").glob("*.yml"))]
    found = {file: {match[2] for match in PIN.finditer(file.read_text(encoding="utf-8"))} for file in files}
    return {file: commits for file, commits in found.items() if commits}


def git(folder: Path, *words: str, index: str = "") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_INDEX_FILE": index} if index else None
    return subprocess.run(["git", "-C", str(folder), *words], capture_output=True, text=True, encoding="utf-8", env=env)


def refused(folder: Path, commit: str, patch: Path) -> str:
    """Why the patch does not apply to the commit, or "". It is tried on an index of its own."""
    with tempfile.TemporaryDirectory() as own:
        index = str(Path(own) / "index")
        read = git(folder, "read-tree", commit, index=index)
        done = read if read.returncode else git(folder, "apply", "--cached", "--check", str(patch.resolve()), index=index)
    return (done.stderr.strip() or f"exit code {done.returncode}") if done.returncode else ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, nargs="?", help="a clone of Horizon")
    parser.add_argument("--to", help="the commit to move to")
    args = parser.parse_args()
    if bool(args.folder) != bool(args.to):
        parser.error("pass both the clone and --to, or neither")
    found = pins()
    if not args.to:
        for file, commits in found.items():
            print(f"{file.relative_to(ROOT).as_posix()}: {', '.join(sorted(commits))}")
        return 0 if len(set().union(*found.values())) == 1 else 1

    commit = git(args.folder, "rev-parse", "--verify", "--quiet", f"{args.to}^{{commit}}").stdout.strip()
    if not commit:
        raise SystemExit(f"{args.folder} has no commit {args.to}: fetch it first")
    broken = {name: why for name in PATCHES if (why := refused(args.folder, commit, ROOT / "horizon" / name))}
    if broken:
        raise SystemExit("Nothing was changed.\n" + "\n".join(f"{name} does not apply:\n{why}" for name, why in broken.items()))
    for file in found:
        text = file.read_bytes().decode("utf-8")
        file.write_bytes(PIN.sub(lambda match: match[1] + commit, text).encode("utf-8"))
        print(f"{file.relative_to(ROOT).as_posix()}: {commit}")
    rust = git(args.folder, "show", f"{commit}:tools/ci/rust-version").stdout.strip()
    print(f"Horizon builds with Rust {rust or '?'}: see that the horizon workflows and projects.json do too")
    return 0


if __name__ == "__main__":
    sys.exit(main())
