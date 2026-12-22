#!/usr/bin/env bash
# profile_build.sh NAME COMMAND...: run it in project/ and keep its time, its output and the machine's lowest free memory.
set -euo pipefail
name=$1 out=$PWD/results
shift
before=$(awk '/^MemAvailable/ {print $2}' /proc/meminfo)
( least=$before
  while :; do
    now=$(awk '/^MemAvailable/ {print $2}' /proc/meminfo)
    [ "$now" -ge "$least" ] || { least=$now; echo $(((before - least) / 1024)) > "$out/$name.ram_mb"; }
    sleep 0.2
  done ) &
watcher=$!
trap 'kill "$watcher" 2>/dev/null || true' EXIT
cd project
began=$(date +%s.%N)
"$@" 2>&1 | tee "$out/$name.log" | tail -n 60
echo "$began $(date +%s.%N)" | awk '{printf "%.1f\n", $2 - $1}' > "$out/$name.seconds"
cp target/cargo-timings/cargo-timing.html "$out/$name.html" 2>/dev/null || true
