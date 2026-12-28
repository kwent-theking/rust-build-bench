# Next Horizon PR: make the tuned build's recording on Windows

State on 28 Dec 2026, 00:55 UTC. All tests on Windows are done and passed. The code is finished, its docs are not. The person said yes to this PR.

- `windows-pr.patch` (this folder): the full code of the PR, on top of PR 30232 (head `8f12010ff1`). Apply it with `git apply`.
  It changes `tools/tuned_build.py`, `tools/server_bench.py` and `tests/test_tuned_build.py`.
- `tuned-windows.patch`: the same together with PR 30232's code, for a checkout without it. The test run uses this one.

## Steps
1. Wait until https://github.com/horizon-rust/horizon/pull/30232 is merged. Fix valid review points there until then.
2. Done: the whole tool ran on windows-latest from start to end with exit code 0 (run 52178525315). 1 h 47 min in all: bots 3 min,
   counting build 31 min (12.3 GB), play 41 min, final build 31 min (14.5 GB, the most of the whole run; without PR 30232 the
   counting build needed 19.3 GB). Game file 202 MB. Memory is what the machine used beyond its use at the start.
3. Write the docs in Horizon's `docs/tuned-build.md`: remove "A recording can be made on Linux and macOS, not on Windows" and
   "Measured on Linux x64 only", add the numbers below and the time and memory of step 2.
4. New issue, `🤖 Agent: /claim`, then the PR from an up to date main, with Horizon's template and `Fixes #N`.

## Numbers for the docs (GitHub's windows-latest, 4 cores, commit 5bec7ec909, run 52185827982)
Middle of 5 runs on each of two machines, builds in turns. Use these: in the earlier runs most mob rounds failed on the /proc bug,
so "15.4 to 11.9 ms" from run 52164876811 was too good.

| | Release build | Tuned, Windows recording | Tuned, Linux recording (translated) |
| --- | --- | --- | --- |
| Build time (one each) | 41 min | 36 min | 34 min |
| Game file | 238 MB | 202 MB | 240 MB |
| `/pregen` 71x71, chunks per second, machine 1 | 799 | 859 | 816 |
| the same, machine 2 | 447 | 475 | 436 |
| CPU ms per chunk, machine 1 and 2 | 4.71, 8.44 | 4.35, 7.89 | 4.58, 8.13 |
| 10 bots among mobs, ms per tick, machine 1 | 10.6 (8.6 to 11.8) | 8.7 (7.6 to 10.0) | 9.0 (8.2 to 10.8) |
| the same, machine 2 | 14.4 (12.3 to 17.8) | 12.5 (10.7 to 12.7) | 13.6 (13.2 to 13.8) |

Over six comparisons (three runs, two machines each) `/pregen` was 5 to 10% faster with the Windows recording. All 5,929 chunks had the same blocks and biomes.
The frame rate was not measured (no graphics card).

A Linux recording gives almost nothing at `/pregen`, less than a Windows one among mobs, and no smaller file: record on Windows.

## Why the code is as it is
- `server_bench.py` read `/proc` on Windows, so whole runs failed there.
- The game writes its counts 3 times on Windows, not 6: its `--help` ends with `std::process::exit`, which skips the writing
  there (checked in run 52178207924).
