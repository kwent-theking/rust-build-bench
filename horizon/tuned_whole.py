"""Run Horizon's tools/tuned_build.py as it is, and print when each cargo command began and the machine's memory then.

    whole.py HORIZON
"""
import subprocess
import sys
import threading
import time

import psutil


def used():
    memory = psutil.virtual_memory()
    return (memory.total - memory.available + psutil.swap_memory().used) / 1e9


start, before, peak, step = time.time(), used(), 0, 0
tool = subprocess.Popen([sys.executable, "tools/tuned_build.py"], cwd=sys.argv[1], stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, errors="replace")


def watch():
    global peak, step
    while True:
        now = used() - before
        peak, step = max(peak, now), max(step, now)
        time.sleep(1)


threading.Thread(target=watch, daemon=True).start()
for line in tool.stdout:
    print(line, end="", flush=True)
    if "Finished `" in line or line.startswith("recording "):
        print(f"=== {time.time() - start:.0f} s, most memory since the last mark {step:.1f} GB", flush=True)
        step = 0
print(f"=== end {tool.wait()}: {time.time() - start:.0f} s, most memory {peak:.1f} GB", flush=True)
sys.exit(tool.returncode)
