# Cache manager: design

Status: planned, nothing is built yet. It comes after the speed work.

Goal: when a library gets a new version, only that library and what depends on it are compiled again, and the files of
the old version are deleted. The cache stays under a size limit without anyone cleaning it by hand.

## What exists already

| Tool | What it does | What is missing |
|------|--------------|-----------------|
| Cargo | Gives each library its own file names from its version, source, features, profile, target and compiler. A new version is built beside the old one, and only it and its dependents are built. | It leaves the old version's files in `target/`. |
| Cargo's cache cleaning | Removes unused downloads from the Cargo home folder by last use. | To check before building: whether any stable version cleans `target/` too. |
| sccache | Keys each compile on compiler, arguments, sources and dependencies; deletes the least recently used entries over a size limit. | Does not cache programs or, by default, procedural macros; does not touch `target/`. |
| rust-cache (GitHub) | Saves `target/` keyed on compiler, `Cargo.lock`, manifests and flags; restores an older one after a lock file change; drops unused dependencies before saving. | Drops the project's own crates by default. Only for GitHub. |
| cargo-sweep | Deletes from `target/` by age, compiler or size, with a dry run. | Its own page says it is unmaintained. Does not go by `Cargo.lock`. |

So the replacing by version is Cargo's job and works today. **The missing part is deleting what the current `Cargo.lock`
no longer needs**, and that is all this tool will do. It will not store or restore compiled files itself: a mistake there
would give wrong builds, while a mistake in deleting costs only one rebuild.

## How it decides

1. Read the current set from `Cargo.lock` and `cargo metadata`: name, version, source and checksum of each library.
2. Ask Cargo which files belong to that set: a build with `--message-format=json` lists every file it used, fresh or not.
   Do this for each command the project really runs (build, test, clippy), and record them with compiler, target, profile
   and flags. File names are never guessed.
3. An entry in `target/` that no recorded command used is unneeded. It is deleted when it is older than the grace period
   (default 7 days), so switching between two branches does not rebuild every time.
4. If the folder is still over its limit, the entries unused for longest go first.

## Safety

- Works only inside a `target/` folder that holds Cargo's own `CACHEDIR.TAG`, and never follows links out of it.
- Takes Cargo's own build lock first. If a build is running, it does nothing.
- Lists what it would delete by default; `--apply` deletes.
- Deletes an entry's fingerprint first, so an interrupted clean leaves something Cargo rebuilds, never something it trusts.
- An unknown file or an unreadable record is kept and reported.

## Tests that must pass before it is used

- Update one library: only it and its dependents are rebuilt, and the old files go after the grace period.
- After cleaning, a build compiles nothing.
- Build output and test results are the same after cleaning as from an empty folder.
- A clean during a build deletes nothing. A clean that is killed halfway leaves a folder that still builds correctly.
- Measured: folder size, and restore and save time in Actions, with and without cleaning.
