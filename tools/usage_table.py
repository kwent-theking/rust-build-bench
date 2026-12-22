"""Print where a profiled build's time and memory went, from the files of the horizon-profile workflow."""
import collections
import sys
from pathlib import Path

TOP = 25


def main() -> None:
    folder = Path(sys.argv[1])
    for seconds in sorted(folder.glob("*.seconds")):
        name = seconds.stem
        ram = folder / f"{name}.ram_mb"
        print(f"\n== {name}: {float(seconds.read_text()):.0f} s, peak memory {ram.read_text().strip() if ram.exists() else '?'} MB")
        usage = folder / f"{name}.tsv"
        if not usage.exists():
            continue
        calls = [line.split("\t") for line in usage.read_text().splitlines() if line.count("\t") == 5]
        rows = [(float(wall), float(user) + float(system), int(peak) // 1024, f"{crate} ({kind})")
                for wall, user, system, peak, crate, kind in calls if crate not in ("-", "___")]
        kinds: collections.Counter[str] = collections.Counter()
        for _, cpu, _, title in rows:
            kinds["Horizon's crates" if title.startswith("horizon") or title.startswith("xtask") else "other crates"] += cpu
        print(f"{len(rows)} compiler calls; processor seconds: {dict((kind, round(cpu)) for kind, cpu in kinds.items())}")
        print("   wall s    cpu s  peak MB  crate, longest first")
        for wall, cpu, peak, title in sorted(rows, reverse=True)[:TOP]:
            print(f"{wall:9.1f}{cpu:9.1f}{peak:9}  {title}")
        print("  most memory: " + ", ".join(f"{title} {peak} MB" for _, _, peak, title in
                                             sorted(rows, key=lambda row: -row[2])[:8]))


if __name__ == "__main__":
    main()
