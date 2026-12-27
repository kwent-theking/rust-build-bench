"""Build Horizon's four programs with its own tools/tuned_build.py, and print when each part ended and the memory it took.

    whole.py HORIZON normal|stored OUT        stored: with recording/play.profdata
"""
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

horizon, how, out = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve()
sys.path.insert(0, str(horizon))
from tools import lab, tuned_build  # noqa: E402


def used():
    memory = psutil.virtual_memory()
    return (memory.total - memory.available + psutil.swap_memory().used) / 1e9


start, before, peak = time.time(), used(), 0


def watch():
    global peak
    while True:
        peak = max(peak, used() - before)
        time.sleep(1)


threading.Thread(target=watch, daemon=True).start()
target = lab.cargo_target()
command = {"normal": [sys.executable, "-c", "import sys; sys.path.insert(0, '.'); from tools import lab, tuned_build; "
                      "tuned_build.build(lab.cargo_target() / 'tuned')"],
           "stored": [sys.executable, "tools/tuned_build.py", "--recording", str(Path("recording/play.profdata").resolve())]}[how]
tool = subprocess.Popen(command, cwd=horizon, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
marks = []
for line in tool.stdout:
    print(line, end="", flush=True)
    if "Finished `" in line:
        marks.append(round(time.time() - start))
seconds = round(time.time() - start)
print(f"=== {how}: end {tool.wait()}, {seconds} s, cargo ended at {marks}, most memory {peak:.1f} GB", flush=True)
if tool.returncode:
    sys.exit(tool.returncode)
out.mkdir()
built = target / "tuned" / tuned_build.host() / "release"
for name in ("horizon-client", "horizon-ctl", "horizon-prepare", "horizon-server"):
    shutil.copy2(lab.binary(built, name), out)
    print(name, round(lab.binary(built, name).stat().st_size / 1e6, 1), "MB")
(out / "build.json").write_text(json.dumps({"how": how, "seconds": seconds, "cargo": marks, "peak_gb": round(peak, 1)}))
if how == "normal":
    subprocess.run(["cargo", "build", "--profile", "fast", "--locked", "-p", "horizon-bots", "--target-dir", target / "bots"], cwd=horizon, check=True)
    shutil.copy2(lab.binary(target / "bots/fast", "horizon-bots"), out)
