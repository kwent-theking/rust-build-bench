#!/usr/bin/env bash
# profile_build.sh NAME COMMAND...: run it in project/ and keep its time, its output and the machine's lowest free memory.
set -euo pipefail
name=$1 out=$PWD/results
shift
before=$(awk '/^MemAvailable/ {print $2}' /proc/meminfo)
( least=$before rounds=0
  while :; do
    if [ $((rounds++ % 150)) = 0 ]; then
      echo "[$(date +%T)] free $(awk '/^MemAvailable/ {print int($2 / 1024)}' /proc/meminfo) MB, swap used $(free -m | awk '/^Swap/ {print $3}') MB;" \
        "$(ps -eo rss,args --sort=-rss | awk '/--crate-name/ && !/awk|time -q/ {for (i = 2; i < NF; i++) if ($i == "--crate-name") printf "%s %d MB; ", $(i + 1), $1 / 1024}' | head -c 400)"
    fi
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
