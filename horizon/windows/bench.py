"""Compares builds of Horizon's server in turns: bench.py HORIZON ROUNDS OUT NAME=FOLDER...

First new land (/pregen, 71x71 chunks), then ten bots walking among mobs (server_bench.py). The first round's worlds are
compared: every build must make the same one."""
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

HORIZON, rounds, OUT = Path(sys.argv[1]).resolve(), int(sys.argv[2]), Path(sys.argv[3]).resolve()
builds = dict(word.split("=", 1) for word in sys.argv[4:])
sys.path.insert(0, str(HORIZON))
from tools import lab  # noqa: E402

OUT.mkdir(parents=True, exist_ok=True)
SIDE, SEED = 71, "777"


def near(name):
    """The server looks for the game files a few folders above itself."""
    folder = lab.ROOT / f".local/bench-{name}"
    shutil.copytree(builds[name], folder, dirs_exist_ok=True)
    return folder


def usage(pid):
    cpu = memory = 0
    try:
        root = psutil.Process(pid)
        for process in (root, *root.children(recursive=True)):
            times = process.cpu_times()
            cpu += times.user + times.system
            memory += process.memory_info().rss
    except psutil.NoSuchProcess:
        pass
    return cpu, memory


def pregen(programs, world):
    shutil.rmtree(world, ignore_errors=True)
    world.mkdir(parents=True)
    server, environment, port = lab.binary(programs, "horizon-server"), lab.game_env(), lab.free_port()
    (world / "eula.txt").write_text("eula=true\n")
    (world / "server.properties").write_text(f"server-port={port}\nlevel-seed={SEED}\nonline-mode=false\nview-distance=10\n"
                                             "simulation-distance=10\nwhite-list=false\n")
    subprocess.run([server, "--dir", world, "import", world / "server.properties"], check=True, capture_output=True, env=environment)
    settings = world / "server.toml"
    text = re.sub(r'(?m)^bind = "127\.0\.0\.1:8130"', 'bind = ""', settings.read_text(encoding="utf-8"))
    settings.write_text(text.replace("[properties]", "[properties]\nhorizon-pregen = true", 1) + "\n[anticheat]\nenabled = false\n",
                        encoding="utf-8")
    process = subprocess.Popen([server, "--dir", world, "run"], cwd=world, env=environment, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    lines = []
    threading.Thread(target=lambda: [lines.append((time.time(), line)) for line in process.stdout], daemon=True).start()

    def when(pattern, limit=600):
        deadline = time.time() + limit
        while time.time() < deadline:
            for at, line in list(lines):
                if re.search(pattern, line):
                    return at
            if process.poll() is not None:
                break
            nonlocal peak
            peak = max(peak, usage(process.pid)[1])
            time.sleep(0.05)
        raise RuntimeError(f"no {pattern!r}: " + "".join(line for _, line in lines[-15:]))

    peak = 0
    when(r"Done \(")
    time.sleep(3)
    process.stdin.write(f"pregen start {(SIDE - 1) // 2 * 16} square 0 0\n")
    process.stdin.flush()
    start = when(r"Pregenerating \d+ chunks of")
    cpu = usage(process.pid)[0]
    end = when(r"Done\. Pregenerating")
    cpu = usage(process.pid)[0] - cpu
    process.stdin.write("stop\n")
    process.stdin.close()
    process.wait(300)
    return {"chunks_per_second": round(SIDE * SIDE / (end - start), 1), "cpu_ms_per_chunk": round(1000 * cpu / SIDE ** 2, 3),
            "peak_mb": round(peak / 1e6)}


def mobs(programs):
    report = OUT / "mobs.json"
    subprocess.run([sys.executable, HORIZON / "tools/server_bench.py", "--servers", "horizon", "--bots", "10", "--behaviour", "walk",
                    "--seed", SEED, "--entities", "800,20,300", "--difficulty", "hard", "--join-every", "0.5", "--warmup", "10",
                    "--seconds", "40", "--bots-bin", lab.binary(programs, "horizon-bots"), "--out", report], cwd=HORIZON, check=True,
                   env=lab.game_env(HORIZON_BENCH_BIN=programs), stdout=subprocess.DEVNULL)
    run = json.loads(report.read_text(encoding="utf-8"))["runs"][0]
    if "error" in run:
        raise RuntimeError(run["error"])
    return {"ms_per_tick": run["mspt"]["average"], "p95": run["mspt"]["p95"], "mb": run["rss_mb"]["mean"], "joined": run["bots_joined"]}


results = {}
places = {name: near(name) for name in builds}
for kind, once in (("pregen", lambda name, i: pregen(places[name], OUT / f"world-{name}-{min(i, 1)}")), ("mobs", lambda name, i: mobs(places[name]))):
    for i in range(rounds):
        names = list(builds)
        names = names[i % len(names):] + names[:i % len(names)]
        for name in names:
            try:
                result = once(name, i)
            except Exception as error:
                result = {"error": repr(error)[:1500]}
            print(kind, i, name, result, flush=True)
            results.setdefault(kind, {}).setdefault(name, []).append(result)
print("=== mean (lowest to highest)")
for kind, by_name in results.items():
    for name, runs in by_name.items():
        good = [run for run in runs if "error" not in run]
        print(kind, name, f"{len(good)} runs", {key: f"{statistics.fmean(v):.1f} ({min(v)} to {max(v)})" for key in (good[0] if good else ())
                                              if (v := [run[key] for run in good])})
(OUT / "results.json").write_text(json.dumps(results))
first, *others = builds
for name in others:
    print(first, "and", name, flush=True)
    subprocess.run([sys.executable, Path(__file__).parent / "wcmp.py", OUT / f"world-{first}-0", OUT / f"world-{name}-0"])
