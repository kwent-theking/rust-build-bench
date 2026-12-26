"""Check the workflows and projects.json, and run the matrix script for each input. Needs PyYAML."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "horizon"))
import pin  # noqa: E402


def main() -> None:
    projects = json.loads((ROOT / "projects.json").read_text(encoding="utf-8"))
    assert all(re.fullmatch(r"[0-9a-f]{40}", p["sha"]) for p in projects)
    assert len(set().union(*pin.pins(ROOT).values())) == 1, "the files name different commits of Horizon: horizon/pin.py"
    flows = {path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
             for path in (ROOT / ".github" / "workflows").glob("*.yml")}
    for name, flow in flows.items():
        for job in flow["jobs"].values():
            for step in job["steps"]:
                assert "uses" not in step or re.search(r"@[0-9a-f]{40}$", step["uses"]), (name, step["uses"])
                assert "${{" not in step.get("run", ""), (name, "expression inside a script")
                if step.get("uses", "").startswith("actions/checkout@"):
                    assert step["with"]["persist-credentials"] is False
    watched = flows["report.yml"][True]["workflow_run"]["workflows"]
    watched += ["horizon-profile", "cache-manager", "tests"]  # these measure no A against B
    assert {f"{name}.yml" for name in watched} >= set(flows) - {"report.yml"}
    options = flows["bench.yml"][True]["workflow_dispatch"]["inputs"]["project"]["options"]
    assert options == [p["name"] for p in projects] + ["all but horizon"]

    script = flows["bench.yml"]["jobs"]["plan"]["steps"][1]["run"]
    code = script.split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    cases = [(project, "default", "") for project in options]
    cases += [("ripgrep", "windows-2025", "7"), ("all but horizon", "macos-15", ""),
              ("horizon", "ubuntu-24.04", ""), ("hyperfine", "default", "2"), ("hyperfine", "default", "x;ls")]
    with tempfile.TemporaryDirectory() as folder:
        for number, (project, system, runs) in enumerate(cases):
            output = Path(folder) / str(number)
            done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                                  env={**os.environ, "PROJECT": project, "OS": system, "RUNS": runs,
                                       "GITHUB_OUTPUT": str(output)})
            if done.returncode:
                print(f"{project!r} {system} {runs!r}: refused: {done.stderr.strip().splitlines()[-1]}")
                continue
            matrix = json.loads(output.read_text().partition("=")[2])["include"]
            print(f"{project!r} {system} {runs!r}:", [(row["name"], row["os"], row["runs"]) for row in matrix])
    print("workflows OK")


if __name__ == "__main__":
    main()
