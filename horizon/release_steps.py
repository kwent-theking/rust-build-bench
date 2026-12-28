"""The steps of Horizon's own game-build.yml, written out as scripts for one of its systems.

    release_steps.py HORIZON linux|windows OUT
"""
import re
import sys
from pathlib import Path

import yaml

horizon, system, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
jobs = yaml.safe_load((horizon / ".github/workflows/game-build.yml").read_text(encoding="utf-8"))["jobs"]
matrix = next(entry for name in ("build", "linux") for entry in jobs[name]["strategy"]["matrix"]["include"] if entry["name"] == system)
values = {"runner.os == 'Windows' && 'python' || 'python3'": "python" if system == "windows" else "python3",
          "matrix.target && format('--target {0}', matrix.target) || ''": ""}
STEPS = {"recording": "The stored recording", "tuned": "The tuned build", "normal": "Build the official game, horizon-ctl",
         "name": "The official game is the game players get", "arch": "Verify Windows executable", "imports": "Only system libraries",
         "baseline": "Baseline x86-64", "starts": "Every program starts", "wasm": "Install the shared wasm",
         "package": "Package", "server": "The server build"}


def value(match):
    expression = match[1].strip()
    if expression.startswith("matrix.") and expression[7:].isidentifier():
        return str(matrix.get(expression[7:], ""))
    return values[expression]


out.mkdir(parents=True)
for short, name in STEPS.items():
    step = next(step for step in jobs["build"]["steps"] if step.get("name", "").startswith(name))
    text = re.sub(r"\$\{\{(.*?)\}\}", value, step["run"])
    (out / f"{short}.sh").write_text(text, encoding="utf-8", newline="\n")
