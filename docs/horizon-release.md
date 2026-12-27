# Horizon's release build

`horizon/release.py` builds the same four programs as Horizon's release workflow, in roughly half to two thirds of
the time and with less memory. `horizon/record.py` makes the recording that the fastest variant uses. Both are for Linux on x86-64. Nothing is
sent to Horizon and no file of it is edited.

## Use

```
sudo apt-get install libjemalloc2                    # optional, makes the last step shorter
python horizon/release.py path/to/horizon --profile play.profdata
```

The programs are in `target/x86_64-unknown-linux-gnu/release` of the project. Without `--profile` it is a normal release
build. `--dry-run` prints the command.

A recording is made once and used for many commits:

```
rustup component add llvm-tools --toolchain $(cat path/to/horizon/tools/ci/rust-version)
python horizon/release.py path/to/horizon --record /tmp/raw --target-dir /tmp/recording
xvfb-run -a -s "-screen 0 1280x720x24" python horizon/record.py path/to/horizon \
    /tmp/recording/x86_64-unknown-linux-gnu/release --raw /tmp/raw --out play.profdata
```

The second step plays the real game for about two minutes, so the game's files must be prepared in the checkout first
(`horizon-prepare --prepare`). They are the player's own: neither they nor anything made from them belongs here.

## Measured

27 December 2026, a cloud machine with 4 cores and 16 GB, Rust 1.99.1, empty build folder, downloads done before. Each build
was timed **once**, so there is no range; differences of a few percent mean nothing. Peak memory is what the whole machine used
above its level before the build.

| Build | Horizon commit | Time | Peak memory | Processor time |
|-------|----------------|------|-------------|----------------|
| Horizon's own release command | 41d7da90 | 1506 s | 14.2 GB | 4355 s |
| `release.py --profile` | 41d7da90 | 810 s | 10.9 GB | 3038 s |
| `release.py --profile`, the same recording, 321 commits and 25 hours away | b8d4f580 | 854 s | 11.1 GB | 3231 s |
| `release.py` | b8d4f580 | 966 s | 12.2 GB | 3703 s |
| `release.py --record` | 41d7da90 | 823 s | 12.6 GB | 3065 s |

Making a recording and then using it: 823 + 91 + 810 s, 28 min 45 s together.

The game, `/pregen` of 71 x 71 chunks on 4 cores, builds taking turns, chunks per second (median, lowest to highest):

| Horizon commit | Runs | Without a recording | With one | Peak memory of the server |
|----------------|------|---------------------|----------|---------------------------|
| 41d7da90 | 5 | 763 (752 to 763), Horizon's own build | 812 (806 to 826) | 404 to 357 MB |
| b8d4f580 | 5 | 579 (573 to 582), `release.py` | 596 (589 to 600) | 406 to 363 MB |

An older `release.py` build without a recording made 732 (714 to 741) against 743 (730 to 752) of Horizon's own build, 4 runs each:
1.4 % less, inside the spread. Drawing in software, four flights, two runs each: frame times the same within the noise; the
game's tick took 0.44 to 0.64 ms in place of 0.56 to 0.93 ms. Horizon's own build and the build with a recording made the same world:
2,601 chunks, every block and biome equal.

## What it does

| Setting | Why it helps |
|---------|--------------|
| Six largest crates in 16 units | Horizon builds each crate as one unit. The last 18 minutes were mostly one core optimising the game's crate and then its program. |
| Link-time optimisation in the linker (`-Clinker-plugin-lto`) | The linker optimises all units of a program on all cores. rustc brings that linker along. |
| Parallel compiler front end | Checking the game's crate alone: 54 s to 27 s. Horizon's release turns the flag off by setting `RUSTFLAGS`. |
| Large memory pages for rustc (`MALLOC_CONF`) | 6 % less processor time on the game's crate, 17 % on checking it; up to 1.1 GB more memory for that one compiler. |
| jemalloc in the linker | The game's last step: 330 s to 290 s. |
| A recording (`-Cprofile-use`) | Code that never ran gets less optimising, code that ran often gets more. |
| Steady crate names | See below. |

**Steady names.** A recording knows a function by its name, which holds a number that rustc makes from cargo's `metadata`.
That changes with every dependency and setting. In one measured build a changed setting of one build tool renamed 31 crates,
the game's own among them: the recording no longer fitted them, and the build took 992 s in place of 888 s. A small script
between cargo and rustc therefore passes the package's name and version instead. A new Rust version still renames
everything: make a new recording then.

## Tried and left out

| Change | Result |
|--------|--------|
| Import less code between units (`-import-instr-limit=10`) | Last step 485 s to 409 s, but chunks were made 6 % slower; with a recording 290 s to 262 s and 3 % slower |
| 8 or 48 units in place of 16 | The same time within 2 % |
| Optimise less before the link (level 1) | 10 % less work before it, 24 % more code for the link to read |
| Linker at level O2, or its code generator at 2 | No faster |
| No check of the intermediate code | No faster |
| mimalloc, or glibc's large pages, in the linker | No faster |
| The code generator (`horizon-mod-api-gen`) not optimised | Saves 48 s of processor time and loses about as much when it runs |

## Limits

- One machine: a cloud machine with 4 cores and 16 GB. More cores should gain more, as the old build could not use them;
  that was not measured. Windows and macOS were not tried.
- What the recording did not play is treated as rarely used code. It has two minutes of chunk making and flying: no
  fights, no menus, no many-player server. Their speed was not measured.
- The build needs `RUSTC_BOOTSTRAP=1` for flags that are not stable. Horizon's own development builds set it too.
- Without a larger `RUST_MIN_STACK`, which the script sets, rustc ran out of stack on `horizon-mod-vocab` in the recording build.
