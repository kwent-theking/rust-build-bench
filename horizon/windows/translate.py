"""Gives a recording from one system the function names of another.

    translate.py LLVM_PROFDATA FROM.profdata LIKE.profdata OUT.profdata

Rust puts a number for the crate into each name, and cargo makes it from the target among other things: the same function
is called differently on Linux and Windows. LIKE is any recording of the other system's programs, which lists every name.
A function is taken over when the name without these numbers and the shape of its code (LLVM's hash) are both the same."""
import collections
import re
import subprocess
import sys
from pathlib import Path

CRATE = re.compile(r"Cs[0-9A-Za-z]+_(?=\d)")
UNIT = re.compile(r"^([A-Za-z0-9_]+)\.[0-9a-f]+-cgu\.\d+;")


def plain(name):
    return CRATE.sub("C_", UNIT.sub(r"\1;", name))


def records(text):
    """(name, hash, the lines after it) of each function."""
    lines = text.split("\n")
    at = [i - 1 for i, line in enumerate(lines) if line == "# Func Hash:"]
    for i, start in enumerate(at):
        end = at[i + 1] if i + 1 < len(at) else len(lines)
        yield lines[start], lines[start + 2], lines[start + 3:end]


def count(body):
    """The sum of a function's counters."""
    number = int(body[1])
    return sum(map(int, body[3:3 + number]))


def main(tool, source, like, out):
    def text(path):
        return subprocess.run([tool, "merge", "--text", path, "-o", "-"], check=True, capture_output=True).stdout.decode().replace("\r\n", "\n")

    there = collections.defaultdict(list)
    ran_there = {}
    for name, shape, body in records(text(like)):
        there[plain(name)].append((name, shape))
        ran_there[name, shape] = count(body)
    renamed, chosen = {}, {}
    total = collections.Counter()
    for name, shape, body in records(text(source)):
        weight = count(body)
        total["functions"] += 1
        total["ran"] += weight > 0
        total["counts"] += weight
        found = there.get(plain(name), [])
        same = [other for other, other_shape in found if other_shape == shape]
        for kind, hit in (("name", found), ("name and shape", same)):
            if hit:
                total[f"{kind}: functions"] += 1
                total[f"{kind}: ran"] += weight > 0
                total[f"{kind}: counts"] += weight
        if found:
            renamed[name] = (same or [found[0][0]])[0]
        for other in same:
            # Two crates of one name can meet here: the one that ran more says more.
            if (other, shape) not in chosen or chosen[other, shape][0] < weight:
                chosen[other, shape] = weight, body
    print("in the first recording:", {key: total[key] for key in ("functions", "ran", "counts")})
    for kind in ("name", "name and shape"):
        print(f"same {kind}:", ", ".join(f"{key} {total[f'{kind}: {key}'] / max(total[key], 1):.1%}"
                                          for key in ("functions", "ran", "counts")))
    ran = {key: weight for key, weight in ran_there.items() if weight}
    known = {key for key in ran if key in chosen and chosen[key][0]}
    print(f"of what ran in the second recording, the first has {len(known) / max(len(ran), 1):.1%} of the functions and "
          f"{sum(ran[key] for key in known) / max(sum(ran.values()), 1):.1%} of the counts")
    target = re.compile(r"^(.*):(\d+)$")
    lines = ["# IR level Instrumentation Flag", ":ir"]
    for (name, shape), (_, body) in chosen.items():
        lines += [name, "# Func Hash:", shape]
        for line in body:
            hit = target.match(line) if not line.startswith("#") else None
            lines.append(f"{renamed.get(hit[1], hit[1])}:{hit[2]}" if hit else line)
    middle = Path(out).with_suffix(".txt")
    middle.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    subprocess.run([tool, "merge", middle, "-o", out], check=True)
    middle.unlink()


if __name__ == "__main__":
    main(*sys.argv[1:])
