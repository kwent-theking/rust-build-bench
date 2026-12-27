"""Play the game part of Horizon's recording and print how long each step of it takes.

    play_times.py HORIZON PROGRAMS OUT [EXTRA GAME OPTIONS]
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

HORIZON = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(HORIZON))
from tools import graphics_bench, lab, tuned_build  # noqa: E402

programs, out, extra = Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(), sys.argv[4:]
raw = out / "counts"
raw.mkdir(parents=True, exist_ok=True)
near = lab.ROOT / ".local/tuned-build"
shutil.copytree(programs, near, dirs_exist_ok=True)
start, run, popen = time.time(), graphics_bench.Game.run, subprocess.Popen
spent = {}


def timed(self, *words, check=True):
    at = time.time()
    reply = run(self, *words, check=check)
    took = time.time() - at
    spent[words[0]] = spent.get(words[0], 0) + took
    if words[0] != "status" and took > 1:
        print(f"{at - start:7.1f} s  +{took:6.1f}  {' '.join(map(str, words))[:90]}  fps {reply.get('avg_fps')}", flush=True)
    return reply


def started(command, *rest, **options):
    if "--control-socket" in command:
        command = [*command, *extra]
    return popen(command, *rest, **options)


graphics_bench.Game.run, subprocess.Popen = timed, started
tuned_build.play_game(near, raw)
print(f"=== {' '.join(extra) or 'as it is'}: {time.time() - start:.0f} s", {key: round(value) for key, value in spent.items()}, flush=True)
subprocess.run([tuned_build.profdata(), "merge", "-o", out / "play.profdata", *sorted(raw.glob("*.profraw"))], check=True)
