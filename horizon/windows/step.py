"""One step of the test of Horizon's tuned build on Windows (.github/workflows/horizon-windows-tuned.yml).

    step.py HORIZON build OUT [--count | --use RECORDING]     the four programs, and their time and memory in OUT/build.json
    step.py HORIZON bots OUT
    step.py HORIZON play PROGRAMS OUT                         play the counting programs; the recordings go to OUT
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

HORIZON = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(HORIZON))
from tools import lab, tuned_build  # noqa: E402


class Peak(threading.Thread):
    """The most memory the machine used beyond what it used at the start."""

    def __init__(self):
        super().__init__(daemon=True)
        self.start_used = self.used()
        self.most = 0
        self.start()

    @staticmethod
    def used():
        return psutil.virtual_memory().total - psutil.virtual_memory().available + psutil.swap_memory().used

    def run(self):
        while True:
            self.most = max(self.most, self.used() - self.start_used)
            time.sleep(1)


def build(out, how="", recording=""):
    out.mkdir(parents=True, exist_ok=True)
    flags = {"": (), "--count": (f"-Cprofile-generate={out / 'counts'}", *tuned_build.COUNTING),
             "--use": (f"-Cprofile-use={recording}",)}[how]
    peak, start = Peak(), time.time()
    folder = tuned_build.build(HORIZON / "target/one", *flags)
    result = {"how": how, "seconds": round(time.time() - start), "peak_gb": round(peak.most / 1e9, 1)}
    for name in ("horizon-client", "horizon-ctl", "horizon-prepare", "horizon-server"):
        program = lab.binary(folder, name)
        shutil.copy2(program, out)
        result[name] = round(program.stat().st_size / 1e6, 1)
    (out / "build.json").write_text(json.dumps(result))
    print(result)


def bots(out):
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cargo", "build", "--profile", "fast", "--locked", "-p", "horizon-bots"], cwd=HORIZON, check=True,
                   env={**os.environ, "CARGO_TARGET_DIR": str(HORIZON / "target/bots")})
    shutil.copy2(lab.binary(HORIZON / "target/bots/fast", "horizon-bots"), out)


def play(programs, out):
    raw = out / "counts"
    raw.mkdir(parents=True, exist_ok=True)
    # The server looks for the game files a few folders above itself.
    near = lab.ROOT / ".local/tuned-build"
    shutil.copytree(programs, near, dirs_exist_ok=True)
    failed = 0
    for name, run in (("server", lambda: tuned_build.play_server(near, lab.binary(near, "horizon-bots"), out / "server.json", raw)),
                      ("game", lambda: tuned_build.play_game(near, raw))):
        start = time.time()
        try:
            run()
            print(f"PLAY {name}: complete, {time.time() - start:.0f} s", flush=True)
        except (Exception, SystemExit) as error:  # the other part is still worth having
            failed = 1
            print(f"PLAY {name}: FAILED after {time.time() - start:.0f} s: {error!r}", flush=True)
        for file in sorted(raw.glob(f"{name}-*.profraw")):
            print(" ", file.name, file.stat().st_size)
    subprocess.run([tuned_build.profdata(), "merge", "-o", out / "play.profdata", *sorted(raw.glob("*.profraw"))], check=True)
    shutil.rmtree(raw)
    return failed


if __name__ == "__main__":
    what, words = sys.argv[2], sys.argv[3:]
    if what == "build":
        build(Path(words[0]).resolve(), *words[1:2], *(str(Path(w).resolve()) for w in words[2:]))
    elif what == "bots":
        bots(Path(words[0]).resolve())
    else:
        sys.exit(play(*(Path(w).resolve() for w in words)))
