# Next Horizon PR: make the tuned build's recording on Windows

State on 27 Dec 2026, 22:10 UTC. The code is finished, its docs are not. The person said yes to this PR.

- `windows-pr.patch` (this folder): the full code of the PR, on top of PR 30232 (head `8f12010ff1`). Apply it with `git apply`.
  It changes `tools/tuned_build.py`, `tools/server_bench.py` and `tests/test_tuned_build.py`.
- `tuned-windows.patch`: the same together with PR 30232's code, for a checkout without it. The test run uses this one.

## Steps
1. Wait until https://github.com/horizon-rust/horizon/pull/30232 is merged. Fix valid review points there until then.
2. Read https://github.com/kwent-theking/rust-build-bench/actions/runs/52178525315 (the whole tool on Windows, started 22:06 UTC,
   about 2.5 to 3 hours). It passed when the log ends with `=== end 0`. The `===` lines give time and memory.
3. Write the docs in Horizon's `docs/tuned-build.md`: remove "A recording can be made on Linux and macOS, not on Windows" and
   "Measured on Linux x64 only", add the numbers below and the time and memory of step 2.
4. New issue, `🤖 Agent: /claim`, then the PR from an up to date main, with Horizon's template and `Fixes #N`.

## Numbers for the docs (GitHub's windows-latest, 4 cores, commit 5bec7ec909, run 52164876811)
| | Release build | Tuned build |
| --- | --- | --- |
| Build time (one each) | 41 min | 36 min |
| Game file | 238 MB | 202 MB |
| `/pregen` 71x71, chunks per second, middle of 5 runs, machine 1 | 569 | 613 |
| the same, machine 2 | 428 | 470 |
| 10 bots among mobs, ms per tick, machine 2 (4 and 5 runs) | 15.4 | 11.9 |

All 5,929 chunks had the same blocks and biomes. The frame rate was not measured (no graphics card).

## Why the code is as it is
- `server_bench.py` read `/proc` on Windows, so whole runs failed there.
- The game writes its counts 3 times on Windows, not 6: its `--help` ends with `std::process::exit`, which skips the writing
  there (checked in run 52178207924).
- Run 52174618857 repeated normal against tuned on two machines (23:07 UTC): /pregen 441 to 462 and 434 to 475 chunks/s (middle of
  5 runs), CPU per chunk 6 and 8% less, worlds equal. The mob part was no use: 12.3 (1 run) against 11.0 to 13.6 (3 runs) on one
  machine, no tuned run on the other, because of the /proc bug.
- That run left out the build with the translated Linux recording (it was unpacked to the wrong folder). That build is 240 MB, no
  smaller than the normal one. The newest run of the workflow "horizon windows tuned" compares all three, with the /proc bug fixed.
