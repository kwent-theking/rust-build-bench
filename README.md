# rust-build-bench

[![tests](https://github.com/kwent-theking/rust-build-bench/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/kwent-theking/rust-build-bench/actions/workflows/tests.yml)
[![licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

Finds out what makes a Rust project build faster, by measuring it.

It tries known speed-ups one at a time, simple ones first: incremental compilation off, optimised procedural macros,
the parallel compiler front end, large memory pages for the compiler (Linux), another linker (mold on Linux, rust-lld on Windows). Options that change what is
built (less debug information, no link-time optimisation) are tried only with `--allow-output-changes`. What cannot
change your build, by cargo's own plan, is not tried: a release build has no use for "incremental off". No file of your
project is edited.

At the end it prints the cargo settings that helped, with the measured gain and its range. Two results from one
Windows 11 PC, 5 runs per side, everything kept against the untouched project
([#16](https://github.com/kwent-theking/rust-build-bench/pull/16)):

| Project | Cold build | Warm build |
|---------|------------|------------|
| hyperfine | 18.9 s to 14.2 s, 1.32x (1.08 to 1.54) | 2.5 s to 1.8 s, 1.38x (1.19 to 1.82) |
| ripgrep | 17.3 s to 11.9 s, 1.45x (1.23 to 1.97) | 2.7 s to 1.8 s, 1.44x (1.39 to 1.49) |

Your project and machine will give other numbers; that is why the tool measures.

Contents: [run it locally](#quick-start-locally) · [run it in GitHub Actions](#quick-start-in-github-actions) ·
[cold, warm, A and B](#cold-warm-a-and-b) · [how a change is judged](#how-a-change-is-judged) · [limits](#limits) ·
[cache manager](#cache-manager) · [Horizon's release build](#horizons-release-build) · [what is where](#what-is-where) · [contributing](#contributing) · [licence](#licence)

## Quick start, locally

You need Python 3.10 or newer, git, Rust, and a project with an up-to-date `Cargo.lock`. From this folder:

```
python bench/buildbench.py path/to/project --name myproject
```

Useful options:

| Option | Meaning |
|--------|---------|
| `--command "build --locked"` | the cargo command to make faster |
| `--tests "test --locked"` | the cargo command that proves nothing broke (`""` for none) |
| `--touch path/to/lib.rs` | the file a warm build finds changed; pick one that your command really compiles |
| `--states cold,warm` | which kinds of build to measure |
| `--runs 5` | measured runs per side, at least 3 |
| `--max-runs 15` | go on up to this many when a gain is likely but not proven yet; the default is three times `--runs` |
| `--minutes 300` | start no new pair of runs after this long |
| `--only no-incremental,mold` | try only these changes |
| `--build-minutes 60` | end a build that takes longer, with all it started, and drop its change; without it the limit is `--minutes` |
| `--resume` | go on with a stopped run of the same name; what it decided is not measured again |

`--resume` refuses when the source, command, states, runs, touched file, compiler flags, cargo or machine changed.

Measuring a project runs its build scripts, macros and tests as you, with your environment variables. Measure code you do
not trust only on a machine without secrets.

Raw measurements and verdicts go to `bench/results/`. `python report/build_report.py --results FOLDER
--verdicts FOLDER/myproject.verdicts.json --out page.html` turns one project's results into one HTML page.

## Quick start, in GitHub Actions

1. Copy this repository and enable Actions.
2. To measure your own project, add an entry to `projects.json` (pin it to a full commit SHA) and add its name to the
   `project` choices in `.github/workflows/bench.yml`.
3. Run the `bench` workflow. The printed result is in the job summary; raw data is the job's artifact.
4. The `report` workflow then publishes the newest results of every project as one page. Set Settings > Pages > Source
   to "GitHub Actions" once for that.

The workflows build third-party code. The jobs that build it have read-only permissions, no secrets and no
stored git credentials; only the separate job that publishes the page may write to Pages.
A run can take hours of runner time. Different projects can run at once; for one project, one run executes and one more
can wait.

A large project may not finish every change within its `minutes`; such a change is reported as not measured. Time for the
final comparison is kept free, up to half of `minutes`. It is estimated from the builds timed so far, so with very few
`minutes` it can still be cut short. Extra runs are made only while there is time for the states and changes still to
come. In the test result, check the passed count and exit code: tests that fail the same way both times also count as "the same".

## Cold, warm, A and B

- **Cold**: the build folder is emptied first. Dependencies are already downloaded.
- **Warm**: the project was built, then one source file was touched and it is built again. If that compiles nothing, the
  run stops and asks for another `--touch`.
- Both sides get a build folder of their own, also when the project sets `build.build-dir`, and a compiler cache such as
  sccache is switched off: otherwise a cold build would not compile.
- **A** is the project with the changes kept so far. **B** is A plus one more change. Both run on the same machine in
  alternating order (A B, B A, ...), so a slow machine affects both alike.

## How a change is judged

For each state, the tool divides A's median time by B's and computes a 95 % bootstrap range. A change is kept only if,
in at least one state, the low end of the range is above 1.02, and in no state the high end is below 0.98. A change that is no faster is also kept when its peak memory is
clearly at least 1.10 times lower and it costs no measurable time. Peak memory is what the whole machine used above its
level before the build, sampled ten times a second; on macOS it is not measured. A build that
fails twice, or takes too long, means it is dropped; one that failed once and then worked, or too few runs, means it is not decided. At the end everything kept is compared with the untouched project, and the
tests run both ways and must give the same results.

## Limits

- Shared runners are noisy. Small gains may not show; a few runs give wide ranges.
- Free runners are not the same machines as paid or self-hosted ones. A result may not carry over.
- Only the listed commands are measured, not a whole CI pipeline.
- A 5x speed-up is a goal for Horizon, not a promise. Nothing here claims any result.

## Cache manager

`cache/cachekeeper.py` deletes from a `target/` folder what none of your recorded builds uses any more, such as the old
version of an updated library. It lists by default and deletes only with `--apply`. How to use it, how it decides and
what it does not cover: [docs/cache-manager.md](docs/cache-manager.md).

## Horizon's release build

`horizon/release.py` builds Horizon's four release programs in 13 min 30 s in place of 25 min 6 s, and with 10.9 GB of memory at
its peak in place of 14.2 GB (one run each, 4 cores). It uses a recording of the running game, which also makes the game a little
faster. How to use it, what was measured and what did not help: [docs/horizon-release.md](docs/horizon-release.md).

## What is where

| Folder | What it holds |
|--------|---------------|
| `bench/` | `buildbench.py` tries the known speed-ups on a project; `ab.py` runs one A/B experiment from a JSON file |
| `cache/` | the cache manager, and `prove.py`, its proof with the real Cargo |
| `report/` | turns results into one HTML page |
| `data/` | reads saved CI runs for the report; the raw files are not in the repository |
| `horizon/` | experiments and patches for [Horizon](https://github.com/horizon-rust/horizon), used by the `horizon*` workflows; `release.py` and `record.py` are its [faster release build](docs/horizon-release.md); `pin.py` moves the patches and workflows to a newer Horizon commit |
| `tools/` | the workflow check and helpers for profiling |
| `tests/` | tests with a fake cargo; no compiler runs |

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. If an AI agent helped, leave a note: `Agent: Made via [model] [what it did]`.

```
python -m unittest discover -s tests
python tools/check_workflows.py        # needs PyYAML
```

Run the second one after changing a workflow or `projects.json`. The test of the page's scripts is skipped without Node.

## Licence

[MIT](LICENSE), except `horizon/generator.diff` and `horizon/python-tests.diff`. Those are patches of
[Horizon](https://github.com/horizon-rust/horizon)'s code and stay under Horizon's licence, the
[GNU LGPL, version 3 or later](https://github.com/horizon-rust/horizon/blob/main/LICENSE). The projects that the tool
downloads and measures keep their own licences.
