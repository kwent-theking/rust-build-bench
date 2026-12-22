"""Which packages one cargo command compiles twice, and why. Reads `cargo ... --unit-graph -Z unstable-options`."""
import json
import sys
from collections import defaultdict
from typing import Any

graph = json.load(sys.stdin)
units: list[dict[str, Any]] = graph["units"]
groups = defaultdict(list)
for index, unit in enumerate(units):
    if unit["mode"] == "build" and "custom-build" not in unit["target"]["kind"]:
        groups[unit["pkg_id"], unit["target"]["name"], unit["platform"]].append(index)


def differs(one: int, two: int) -> list[str]:
    a, b = units[one], units[two]
    found = [f"feature {name}" for name in sorted(set(a["features"]) ^ set(b["features"]))]
    found += [f"profile {key}: {a['profile'].get(key)} / {b['profile'].get(key)}"
              for key in a["profile"] if key != "name" and a["profile"].get(key) != b["profile"].get(key)]
    left = {units[d["index"]]["pkg_id"] + units[d["index"]]["target"]["name"]: d["index"] for d in a["dependencies"]}
    right = {units[d["index"]]["pkg_id"] + units[d["index"]]["target"]["name"]: d["index"] for d in b["dependencies"]}
    found += [f"dependency {key.rsplit('/', 1)[-1]}" for key in sorted(left.keys() | right.keys())
              if left.get(key) != right.get(key)]
    return found


twice = {key: found for key, found in groups.items() if len(found) > 1}
print(f"{len(units)} units, {len(twice)} libraries built more than once")
for (package, name, _), found in sorted(twice.items(), key=lambda item: item[0][0]):
    print(f"{package.rsplit('/', 1)[-1]} {name} x{len(found)}: {'; '.join(differs(*found[:2])) or 'no visible difference'}")
