# Cache manager

Status: the proof with a real Cargo passed on Rust 1.99.1 (Ubuntu and Windows,
[run 50979186043](https://github.com/kwent-theking/rust-build-bench/actions/runs/50979186043)). The same run failed on
1.100.1, where Cargo's new build folder layout is the default: `record` refused and nothing was deleted. Support for that
layout was written afterwards and is **tested only with fake folders** until the workflow runs again.

Goal: when a library gets a new version, only that library and what depends on it are compiled again, and the files of
the old version are deleted. The cache stays under a size limit without anyone cleaning it by hand.

## Use

```
python cache/cachekeeper.py record -- cargo build --release
python cache/cachekeeper.py record -- cargo test
python cache/cachekeeper.py clean                         # lists, deletes nothing
python cache/cachekeeper.py clean --apply                 # unused for 7 days or more
python cache/cachekeeper.py clean --apply --max-gb 10     # also unused units younger than that, oldest first
```

Run every command the project really uses (build, test, clippy, each profile and target) through `record`. `clean` takes
`--target-dir` (default `CARGO_TARGET_DIR` or `./target`) and `--grace-days`. Exit code 3 means a lock was held and
nothing was done; 1 means it refused.

## What exists already

| Tool | What it does | What is missing |
|------|--------------|-----------------|
| Cargo | Names each build of a library by a hash of its version, source, features, profile, target, compiler and dependencies ([compilation_files.rs](https://github.com/rust-lang/cargo/blob/3acc79c0c841844675bc53a605922dbfc441e750/src/compiler/build_runner/compilation_files.rs)). A new version is built beside the old one. | It leaves the old version's files in `target/`. |
| Cargo's cache cleaning | Removes unused downloads from the Cargo home folder by last use. | No stable version cleans `target/`: the source lists that as future work ([gc.rs](https://github.com/rust-lang/cargo/blob/3acc79c0c841844675bc53a605922dbfc441e750/src/workspace/gc.rs)). |
| sccache | Keys each compile on its inputs; deletes least recently used entries over a size limit. | Does not touch `target/`. |
| rust-cache (GitHub) | Saves and restores `target/`; drops unused dependencies before saving. | Only for GitHub; drops the project's own crates by default. |
| cargo-sweep | Deletes from `target/` by age, compiler or size. | Says it is unmaintained. Does not go by what the build uses. |

So replacing by version is Cargo's job and works today. This tool only deletes. It never stores or restores compiled
files: a mistake there gives wrong builds, a mistake in deleting costs a rebuild.

## How it decides

A **unit** is one crate built one way, named by 16 hex digits. Both layouts of a profile folder are read, also side by
side after an upgrade:

- up to Cargo 1.99: the entries in `.fingerprint`, `deps`, `build` and `examples` that carry the same digits;
- from Cargo 1.100: one folder `build/<package>/<digits>/` with `fingerprint/`, `out/` and `run/`.

A unit of one layout is never kept by a record of the other: after an upgrade the old files go by the normal rules.

1. `record` runs the command with `--message-format=json-render-diagnostics` and reads which files Cargo names, fresh or
   not. It keeps the latest record of each command (arguments, folder and flag variables), with the compiler version,
   the `Cargo.lock` hash and, per unit, the name, version and time of last use. All of it is in
   `target/cachekeeper.json`.
2. Cargo does **not** name every file it uses. For binaries and the workspace's own libraries it names the copy without a
   hash (`debug/app`) instead of the file inside the unit
   ([link_targets](https://github.com/rust-lang/cargo/blob/3acc79c0c841844675bc53a605922dbfc441e750/src/compiler/mod.rs)). `record` finds the hashed file that is the same file (hard link) or has the same
   bytes. If there is none, every unit of that name is kept.
3. In the old layout a few units have a hash only on their `.fingerprint` folder (the project's own programs with MSVC,
   its dynamic libraries everywhere). In the new one Cargo leaves folders that hold only an empty `out/`. A unit with no
   file besides its fingerprint is always kept.
4. A unit that no record uses is deleted after the grace period, counted from its last recorded use or newest file.
5. Over `--max-gb`, the other unused units go too, longest unused first. A unit a record uses never goes, so the limit
   can be missed; `clean` says so.

## Safety

- Needs the `CACHEDIR.TAG` that Cargo writes. Symlinks and junctions are never followed; a unit that holds one is kept.
- Takes Cargo's locks in every profile folder first, all of them exclusive and without waiting. Current Cargo holds
  `.cargo-build-lock` exclusively but `.cargo-lock` only **shared** during a build, and sometimes
  `.cargo-artifact-lock` ([layout.rs](https://github.com/rust-lang/cargo/blob/3acc79c0c841844675bc53a605922dbfc441e750/src/compiler/layout.rs)); older Cargo holds `.cargo-lock` exclusively. The locks
  are `flock` on Unix and `LockFileEx` on Windows, as in [flock.rs](https://github.com/rust-lang/cargo/blob/3acc79c0c841844675bc53a605922dbfc441e750/src/util/flock.rs).
- Does nothing without records, or if they cannot be read. A profile folder that no record built into is left alone.
- Lists by default; `--apply` deletes. All fingerprints are deleted before any other file, so a clean that is stopped
  leaves nothing Cargo would trust.
- Keeps everything it does not recognise, including `incremental/` (its names are the compiler's, not unit hashes; its
  size is reported).

## Limits

- A command recorded once and never again keeps its units for good. Delete `cachekeeper.json` and record again.
- A separate `build.build-dir` is refused. Cargo calls the build folder layout internal and may change it again; a
  layout this tool does not know is refused by `record` and left alone by `clean`.
- A build started through anything other than `record` does not count as use.
- Cargo takes no locks on NFS, so neither does its build protect itself from a clean there. Do not use it on NFS.

## Tests

`python -m unittest tests/test_cache_manager.py`: fake folders, no compiler.

The `cache-manager` workflow (run by hand; Ubuntu and Windows, Cargo 1.99.1 and 1.100.1) runs those and then `cache/prove.py`,
which builds a small workspace, updates one dependency and checks that only it and its dependents were compiled, that a
clean during a build deletes nothing, that the old version's files are gone afterwards, that the next build compiles
nothing and that the tests give the same results as from an empty folder.

**Unproven until it has run again:** the new layout with a real Cargo 1.100, and the changed code on 1.99. Not covered by it at all: that a clean killed halfway leaves a folder that still
builds correctly (only tested with fake folders), macOS, other targets, release profiles, and the folder
size and Actions restore and save times with and without cleaning, which are still to be measured.
