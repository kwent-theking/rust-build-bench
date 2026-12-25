"""Tests of cache/cachekeeper.py with fake folders and canned Cargo messages; no compiler runs.

    python -m unittest tests/test_cache_manager.py
"""
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

# Set before anything can ask for them: the real cargo and rustc must never run here.
os.environ["CACHEKEEPER_CARGO"] = os.environ["CACHEKEEPER_RUSTC"] = "no-such-program"
os.environ.pop("CARGO_TARGET_DIR", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "cache"))

import cachekeeper as keeper  # noqa: E402

FAKE = """
import json, os, sys
from pathlib import Path
if "-vV" in sys.argv:
    print("rustc 1.0.0 (fake)")
elif "metadata" in sys.argv:
    print(Path(os.environ["FAKE_ABOUT"]).read_text())
else:
    Path(os.environ["FAKE_ARGS"]).write_text(json.dumps(sys.argv[1:]))
    sys.stdout.write(Path(os.environ["FAKE_OUTPUT"]).read_text())
    sys.exit(int(os.environ.get("FAKE_STATUS", "0")))
"""
TAG = "Signature: 8a477f597d28d172789f06886806bc55\n# This file is a cache directory tag created by cargo.\n"
OLD, NEW, APP, SCRIPT, RUN, SHORT = ("1" * 16, "2" * 16, "3" * 16, "4" * 16, "5" * 16, "6" * 16)
REGISTRY = "registry+https://example.invalid/index#"


def artifact(name: str, version: str, *files: Path) -> dict:
    return {"reason": "compiler-artifact", "package_id": f"{REGISTRY}{name}@{version}",
            "filenames": [str(file) for file in files]}


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.target = self.folder / "target"
        self.write(self.target / "CACHEDIR.TAG", TAG)
        self.write(self.folder / "Cargo.lock", "one")
        self.write(self.folder / "fake.py", FAKE)
        self.write(self.folder / "about.json", json.dumps(
            {"target_directory": str(self.target), "workspace_root": str(self.folder)}))
        fake = shlex.join([sys.executable, "-I", "-S", str(self.folder / "fake.py")])
        environment = mock.patch.dict(os.environ, {
            "CACHEKEEPER_CARGO": fake, "CACHEKEEPER_RUSTC": fake, "FAKE_ABOUT": str(self.folder / "about.json"),
            "FAKE_OUTPUT": str(self.folder / "output"), "FAKE_ARGS": str(self.folder / "args")})
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, path: Path, text: str = "x") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def unit(self, name: str, unit: str, profile: str = "debug", age_days: float = 30) -> Path:
        """A fingerprint, an rlib and a dep-info file; returns the rlib."""
        folder = self.target / profile
        rlib = folder / "deps" / f"lib{name}-{unit}.rlib"
        for path in (folder / ".fingerprint" / f"{name}-{unit}" / f"lib-{name}", rlib, folder / "deps" / f"{name}-{unit}.d"):
            self.write(path, name * 100)
            self.age(path, age_days)
        self.age(folder / ".fingerprint" / f"{name}-{unit}", age_days)
        return rlib

    def age(self, path: Path, days: float) -> None:
        then = time.time() - days * keeper.DAY
        os.utime(path, (then, then))

    def files(self) -> list[str]:
        return sorted(path.relative_to(self.target).as_posix() for path in self.target.rglob("*")
                      if not path.name.startswith((".cargo-", "cachekeeper.")))

    def left(self, unit: str) -> list[str]:
        return [name for name in self.files() if unit in name]

    def run_keeper(self, *args: str) -> tuple[int, str]:
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="utf-8", write_through=True)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = keeper.main(list(args))
            out.flush()
        return status, raw.getvalue().decode("utf-8").replace("\r\n", "\n")

    def record(self, *messages: dict, args: tuple[str, ...] = ("build",), also: str = "") -> tuple[int, str]:
        lines = [json.dumps(message) for message in [*messages, {"reason": "build-finished", "success": True}]]
        self.write(self.folder / "output", "\n".join(lines) + "\n" + also)
        return self.run_keeper("record", "--", "cargo", *args)

    def clean(self, *args: str) -> tuple[int, str]:
        return self.run_keeper("clean", "--target-dir", str(self.target), *args)

    def state(self) -> dict:
        return json.loads((self.target / keeper.STATE).read_text(encoding="utf-8"))

    def updated(self) -> None:
        """Record itoa 1.0.0, then the same command after an update to 1.0.1."""
        old = self.unit("itoa", OLD)
        self.record(artifact("itoa", "1.0.0", old))
        new = self.unit("itoa", NEW)
        self.write(self.folder / "Cargo.lock", "two")
        self.record(artifact("itoa", "1.0.1", new))
        state = self.state()
        state["units"][f"debug/{OLD}"]["used"] -= 30 * keeper.DAY
        self.write(self.target / keeper.STATE, json.dumps(state))


class Record(Folder):
    def test_adds_the_message_format_before_the_dashes_and_passes_output_through(self) -> None:
        status, said = self.record(artifact("itoa", "1.0.0", self.unit("itoa", OLD)), args=("test", "--", "--nocapture"),
                                   also='running 1 test\n{"reason": "compiler-artifact"}\n{mine\n')
        self.assertEqual(status, 0)
        self.assertEqual(json.loads((self.folder / "args").read_text()),
                         ["test", "--message-format=json-render-diagnostics", "--", "--nocapture"])
        self.assertEqual(said, 'running 1 test\n{"reason": "compiler-artifact"}\n{mine\n')
        found = next(iter(self.state()["records"].values()))
        self.assertEqual(found["units"], {"debug": [OLD]})
        self.assertIn("fake", found["rustc"])
        self.assertEqual(len(found["lock"]), 64)

    def test_the_message_format_never_reaches_the_program(self) -> None:
        added = "--message-format=json-render-diagnostics"
        for args, expected in ((("run", "hello"), ["run", added, "hello"]),
                               (("+nightly", "--config", "a=1", "-v", "run", "-q", "hello"),
                                ["+nightly", "--config", "a=1", "-v", "run", added, "-q", "hello"])):
            self.record(artifact("itoa", "1.0.0", self.unit("itoa", OLD)), args=args)
            self.assertEqual(json.loads((self.folder / "args").read_text()), expected)

    def test_a_failed_build_is_not_recorded_and_keeps_its_exit_code(self) -> None:
        with mock.patch.dict(os.environ, {"FAKE_STATUS": "101"}):
            status, _ = self.record(artifact("itoa", "1.0.0", self.unit("itoa", OLD)))
        self.assertEqual(status, 101)
        self.assertFalse((self.target / keeper.STATE).exists())

    def test_refuses_its_own_flag_and_a_separate_build_folder(self) -> None:
        status, _ = self.run_keeper("record", "--", "cargo", "build", "--message-format", "short")
        self.assertEqual(status, 1)
        self.write(self.folder / "about.json", json.dumps({
            "target_directory": str(self.target), "build_directory": "elsewhere", "workspace_root": str(self.folder)}))
        status, said = self.record(artifact("itoa", "1.0.0", self.unit("itoa", OLD)))
        self.assertIn("not recorded", said)
        self.assertEqual(status, 0)

    def test_uplifted_files_are_traced_to_their_hashed_twins(self) -> None:
        """Cargo names `debug/my-app` and `debug/libown.rlib`, never the files in deps/."""
        hashed = self.write(self.target / "debug" / "deps" / f"my_app-{APP}", "program")
        self.write(self.target / "debug" / ".fingerprint" / f"my-app-{APP}" / "bin")
        os.link(hashed, self.target / "debug" / "my-app")
        rlib = self.unit("own", NEW)
        copy = self.target / "debug" / "libown.rlib"
        shutil.copyfile(rlib, copy)  # macOS and some file systems copy instead of linking
        self.unit("stale", OLD)
        self.record(artifact("my-app", "0.1.0", self.target / "debug" / "my-app"), artifact("own", "0.1.0", copy))
        self.clean("--apply", "--grace-days", "0")
        self.assertTrue(self.left(APP))
        self.assertTrue(self.left(NEW))
        self.assertEqual(self.left(OLD), [])

    def test_an_uplifted_file_without_a_twin_keeps_every_unit_of_that_name(self) -> None:
        self.unit("own", OLD)
        self.write(self.target / "debug" / "libown.rlib", "nothing like it")
        self.record(artifact("own", "0.1.0", self.target / "debug" / "libown.rlib", self.unit("itoa", NEW)))
        self.clean("--apply", "--grace-days", "0")
        self.assertEqual(len(self.left(OLD)), 4)

    def test_a_program_named_unlike_its_package_and_without_a_twin_is_kept(self) -> None:
        program = self.write(self.target / "debug" / "deps" / f"tool-{OLD}", "program")
        self.write(self.target / "debug" / ".fingerprint" / f"my-pkg-{OLD}" / "bin-tool")
        uplifted = self.write(self.target / "debug" / "tool", "other bytes")
        self.record(artifact("my-pkg", "0.1.0", uplifted), artifact("itoa", "1.0.0", self.unit("itoa", NEW)))
        self.clean("--apply", "--grace-days", "0")
        self.assertTrue(program.exists())

    def test_a_program_without_a_hash_does_not_keep_its_whole_package(self) -> None:
        """On Windows Cargo names an example `examples/demo.exe`, with no hashed twin, in the old layout."""
        self.unit("my_app", OLD)
        used = self.unit("my_app", NEW)
        demo = self.write(self.target / "debug" / "examples" / "demo.exe")
        self.record(artifact("my-app", "0.1.0", demo), artifact("my-app", "0.1.0", used))
        self.clean("--apply", "--grace-days", "0")
        self.assertEqual(self.left(OLD), [])
        self.assertTrue(self.left(NEW) and demo.exists())

    def test_build_scripts_are_traced_through_their_folders(self) -> None:
        script = self.write(self.target / "debug" / "build" / f"paste-{SCRIPT}" / "build-script-build")
        out = self.write(self.target / "debug" / "build" / f"paste-{RUN}" / "out" / "gen.rs").parent
        for unit in (SCRIPT, RUN):
            self.write(self.target / "debug" / ".fingerprint" / f"paste-{unit}" / "f")
        self.record(artifact("paste", "1.0.0", script),
                    {"reason": "build-script-executed", "package_id": f"{REGISTRY}paste@1.0.0", "out_dir": str(out)})
        self.clean("--apply", "--grace-days", "0")
        self.assertTrue(script.exists() and out.exists())


class Clean(Folder):
    def test_dry_run_changes_nothing(self) -> None:
        self.updated()
        before = sorted(self.target.rglob("*")), (self.target / keeper.STATE).read_bytes()
        status, said = self.clean()
        self.assertEqual(status, 0)
        self.assertIn("would delete: itoa 1.0.0 (replaced by 1.0.1", said)
        self.assertEqual((sorted(self.target.rglob("*")), (self.target / keeper.STATE).read_bytes()), before)

    def test_deletes_the_replaced_version_and_only_that(self) -> None:
        self.updated()
        status, said = self.clean("--apply")
        self.assertEqual(status, 0)
        self.assertIn("delete: itoa 1.0.0 (replaced by 1.0.1, unused 30 days)", said)
        self.assertIn("total: 1 units", said)
        self.assertEqual(self.left(OLD), [])
        self.assertEqual(len(self.left(NEW)), 4)
        self.assertNotIn(f"debug/{OLD}", self.state()["units"])

    def test_grace_period_counts_from_the_last_recorded_use(self) -> None:
        self.updated()
        state = self.state()
        state["units"][f"debug/{OLD}"]["used"] = time.time()
        self.write(self.target / keeper.STATE, json.dumps(state))
        self.clean("--apply")
        self.assertEqual(len(self.left(OLD)), 4)
        self.clean("--apply", "--grace-days", "0")
        self.assertEqual(self.left(OLD), [])

    def test_size_limit_takes_the_longest_unused_first_and_never_a_used_one(self) -> None:
        used = self.unit("used", NEW)
        self.unit("older", OLD, age_days=3)
        self.unit("newer", APP, age_days=1)
        self.record(artifact("used", "1.0.0", used))
        total = keeper.size_of(info for _, info in keeper.walk(self.target))
        self.clean("--apply", "--max-gb", str((total - 100) / keeper.GIB))
        self.assertEqual(self.left(OLD), [])
        self.assertTrue(self.left(APP))
        _, said = self.clean("--apply", "--max-gb", "0")
        self.assertEqual(self.left(APP), [])
        self.assertEqual(len(self.left(NEW)), 4)
        self.assertIn("still over", said)

    def test_two_commands_two_profiles_and_a_target_triple(self) -> None:
        triple = "x86_64-unknown-linux-gnu"
        self.write(self.target / triple / "CACHEDIR.TAG", TAG)
        debug = self.unit("a", NEW)
        release = self.unit("a", APP, f"{triple}/release")
        for profile in ("debug", f"{triple}/release", "bench"):
            self.unit("gone", OLD, profile)
        self.record(artifact("a", "1.0.0", debug))
        self.record(artifact("a", "1.0.0", release), args=("build", "--release", "--target", triple))
        _, said = self.clean("--apply")
        self.assertEqual({name.split("/.fingerprint/")[0] for name in self.left(OLD) if "/.fingerprint/" in name},
                         {"bench"})
        self.assertIn("kept: bench (no recorded command built there)", said)
        self.assertTrue(debug.exists() and release.exists())

    def test_names_without_a_hash_and_unknown_things_stay(self) -> None:
        self.updated()
        kept = [self.target / "debug" / name for name in (
            "deps/app.exe", "deps/app.d", "deps/libplugin.so", "incremental/a-0abc/s.bin", "app", "notes.txt")]
        kept.append(self.target / "debug" / ".fingerprint" / f"app-{SHORT}" / "bin-app")  # only a fingerprint
        for path in kept:
            self.write(path)
            self.age(path, 90)
        _, said = self.clean("--apply", "--grace-days", "0")
        self.assertTrue(all(path.exists() for path in kept))
        self.assertIn("debug/incremental", said)
        self.assertEqual(self.left(OLD), [])

    def test_never_deletes_without_records(self) -> None:
        self.unit("itoa", OLD)
        before = self.files()
        status, said = self.clean("--apply", "--grace-days", "0", "--max-gb", "0")
        self.assertEqual((status, self.files()), (1, before))
        self.assertIn("nothing is recorded", said)

    def test_unreadable_state_stops_everything_and_is_not_overwritten(self) -> None:
        self.updated()
        for text in ("{half", '{"version": 1, "records": {"a": {}}, "units": {}}'):
            self.write(self.target / keeper.STATE, text)
            self.assertEqual(self.clean("--apply", "--grace-days", "0")[0], 1)
            self.assertTrue(self.left(OLD))
        _, said = self.record(artifact("itoa", "1.0.1", self.unit("itoa", NEW)))
        self.assertIn("not recorded", said)
        self.assertEqual((self.target / keeper.STATE).read_text(), text)

    def test_needs_the_tag_cargo_writes(self) -> None:
        self.updated()
        for text in (None, "Signature: 8a477f597d28d172789f06886806bc55\n# made by something else\n"):
            (self.target / "CACHEDIR.TAG").unlink(missing_ok=True)
            if text:
                self.write(self.target / "CACHEDIR.TAG", text)
            status, said = self.clean("--apply", "--grace-days", "0")
            self.assertEqual(status, 1)
            self.assertIn("CACHEDIR.TAG", said)
            self.assertTrue(self.left(OLD))

    def test_interrupted_deletion_leaves_no_fingerprint_and_the_next_clean_finishes(self) -> None:
        self.updated()
        self.unit("other", APP)
        real = keeper.remove

        def stop_at_the_first_file(path: Path) -> None:
            if path.parent.name == "deps":
                raise KeyboardInterrupt
            real(path)

        with mock.patch.object(keeper, "remove", stop_at_the_first_file), self.assertRaises(KeyboardInterrupt):
            self.clean("--apply", "--grace-days", "0")
        for unit in (OLD, APP):
            self.assertEqual(len(self.left(unit)), 2)
            self.assertFalse([name for name in self.left(unit) if ".fingerprint" in name])
        self.clean("--apply", "--grace-days", "0")
        self.assertEqual(self.left(OLD) + self.left(APP), [])

    def test_read_only_files_are_deleted(self) -> None:
        self.updated()
        os.chmod(self.target / "debug" / "deps" / f"libitoa-{OLD}.rlib", 0o444)
        self.clean("--apply")
        self.assertEqual(self.left(OLD), [])


class Sturdy(Folder):
    def test_a_missing_cargo_is_said(self) -> None:
        with mock.patch.dict(os.environ, {"CACHEKEEPER_CARGO": "no-such-program"}):
            status, said = self.record()
        self.assertEqual(status, 1)
        self.assertTrue(said.startswith("cachekeeper: "), said)

    def test_a_negative_or_senseless_number_is_refused(self) -> None:
        self.updated()
        before = self.files()
        for option in ("--grace-days", "--max-gb", "--forget-days"):
            for value in ("-1", "nan", "x"):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    keeper.main(["clean", "--target-dir", str(self.target), "--apply", f"{option}={value}"])
        self.assertEqual(self.files(), before)

    def test_a_record_of_the_wrong_shape_deletes_nothing_even_without_asserts(self) -> None:
        self.updated()
        good, before = self.state(), self.files()
        key = next(iter(good["records"]))
        for part, value in (("units", {"debug": NEW}), ("units", {"debug": [1]}), ("whole", {"debug": "x"}),
                            ("packages", []), ("time", "now")):
            state = json.loads(json.dumps(good))
            state["records"][key][part] = value
            self.write(self.target / keeper.STATE, json.dumps(state))
            done = subprocess.run([sys.executable, "-O", keeper.__file__, "clean", "--target-dir", str(self.target),
                                   "--apply", "--grace-days", "0"], capture_output=True, text=True)
            self.assertEqual(done.returncode, 1, (part, value, done.stdout))
            self.assertIn("cannot be read", done.stderr)
            self.assertEqual(self.files(), before)

    def test_files_that_vanish_during_a_clean_do_not_stop_it(self) -> None:
        self.updated()
        gone = self.write(self.target / "debug" / "incremental" / "x" / "gone")
        real = os.lstat

        def lstat(path: str | Path) -> os.stat_result:
            if os.fspath(path) == str(gone):
                raise FileNotFoundError(path)
            return real(path)

        with mock.patch.object(os, "lstat", lstat):
            status, said = self.clean("--apply")
        self.assertEqual((status, self.left(OLD)), (0, []), said)
        self.assertTrue(self.left(NEW))

    def test_a_folder_that_cannot_be_read_stops_the_clean(self) -> None:
        self.updated()
        before, real = self.files(), os.listdir

        def listdir(path: str | Path) -> list[str]:
            if NEW in str(path):
                raise PermissionError(path)
            return real(path)

        with mock.patch.object(os, "listdir", listdir):
            status, said = self.clean("--apply")
        self.assertEqual(status, 1)
        self.assertTrue(said.startswith("cachekeeper: "), said)
        self.assertEqual(self.files(), before)

    def test_forgotten_commands_protect_nothing_any_more(self) -> None:
        old, new = self.unit("itoa", OLD), self.unit("ryu", NEW)
        self.record(artifact("itoa", "1.0.0", old), args=("build", "--bin", "gone"))
        self.record(artifact("ryu", "1.0.0", new))
        state = self.state()
        state["units"][f"debug/{OLD}"]["used"] -= 60 * keeper.DAY
        for one in state["records"].values():
            if "gone" in one["command"]:
                one["time"] -= 60 * keeper.DAY
        self.write(self.target / keeper.STATE, json.dumps(state))
        self.clean("--apply")
        self.assertTrue(self.left(OLD))
        before = self.state()
        self.assertIn("would forget: cargo build --bin gone", self.clean("--forget-days", "30")[1])
        self.assertEqual(self.state(), before)
        self.assertIn("forgotten: cargo build --bin gone", self.clean("--forget-days", "30", "--apply")[1])
        self.assertEqual((self.left(OLD), len(self.state()["records"])), ([], 1))
        self.assertTrue(self.left(NEW))
        self.assertEqual(self.clean("--forget-days", "0", "--grace-days", "0", "--apply")[0], 1)
        self.assertTrue(self.left(NEW))

    def test_each_folder_is_read_once_however_many_files_are_traced(self) -> None:
        messages = []
        for number in range(8):
            unit = self.unit(f"crate{number}", f"{number:016x}")
            os.link(unit, self.target / "debug" / f"libcrate{number}.rlib")
            messages.append(artifact(f"crate{number}", "1.0.0", self.target / "debug" / f"libcrate{number}.rlib"))
        real, reads = Path.iterdir, []

        def iterdir(path: Path) -> object:
            reads.append(path.name)
            return real(path)

        with mock.patch.object(Path, "iterdir", iterdir):
            used = keeper.used_files(self.target, messages)
        self.assertEqual(used["units"], {"debug": [f"{number:016x}" for number in range(8)]})
        self.assertEqual(reads.count("deps"), 1)


class Links(Folder):
    def link(self, link: Path, to: Path) -> None:
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)], check=True, capture_output=True)
        else:
            os.symlink(to, link, target_is_directory=True)

    def test_a_link_out_of_the_folder_is_not_followed(self) -> None:
        self.updated()
        outside = self.folder / "outside"
        precious = [self.write(outside / f"precious-{APP}.rlib"), self.write(outside / "deps" / f"x-{APP}.rlib"),
                    self.write(outside / ".fingerprint" / f"x-{APP}" / "f")]
        inside = self.target / "debug" / "build" / f"itoa-{OLD}"
        inside.mkdir(parents=True)
        self.link(inside / "out", outside)  # inside a unit: the unit is kept
        self.link(self.target / "linked", outside)  # looks like a profile folder
        self.link(self.target / "debug" / "build" / f"y-{SCRIPT}", outside)  # is the unit
        _, said = self.clean("--apply", "--grace-days", "0")
        self.assertTrue(all(path.exists() for path in precious))
        self.assertIn("contains a link", said)
        self.assertTrue(self.left(OLD))


class NewLayout(Folder):
    """Cargo 1.100: build/<package>/<hash>/ with fingerprint/, out/ and run/ inside."""

    def new_unit(self, package_name: str, unit: str, *outputs: str, age_days: float = 30) -> Path:
        folder = self.target / "debug" / "build" / package_name / unit
        (folder / "out").mkdir(parents=True, exist_ok=True)
        paths = [self.write(folder / "fingerprint" / "lib", unit)]
        paths += [self.write(folder / output, f"{unit} {output}") for output in outputs]
        for path in [*paths, *(path.parent for path in paths), folder / "out", folder]:
            self.age(path, age_days)
        return folder

    def rlib(self, package_name: str, unit: str) -> Path:
        name = f"out/lib{package_name}-{unit}.rlib"
        return self.new_unit(package_name, unit, name) / name

    def test_the_replaced_version_goes_with_its_folders(self) -> None:
        self.record(artifact("itoa", "1.0.0", self.rlib("itoa", OLD)))
        self.write(self.folder / "Cargo.lock", "two")
        self.record(artifact("itoa", "1.0.1", self.rlib("itoa", NEW)))
        self.assertEqual(next(iter(self.state()["records"].values()))["units"], {"debug": [f"itoa/{NEW}"]})
        _, said = self.clean("--apply", "--grace-days", "0")
        self.assertIn("delete: itoa 1.0.0 (replaced by 1.0.1", said)
        self.assertEqual(self.left(OLD), [])
        self.assertEqual(len(self.left(NEW)), 5)

    def test_uplifted_files_build_scripts_and_empty_folders(self) -> None:
        """Cargo names `debug/my-app`, `debug/examples/demo` and `debug/libown.rlib`, without any hash."""
        program = self.new_unit("my-app", APP, "out/my_app") / "out" / "my_app"
        example = self.new_unit("my-app", SHORT, "out/demo") / "out" / "demo"
        library = self.new_unit("own", NEW, "out/libown.rlib") / "out" / "libown.rlib"
        script = self.new_unit("paste", SCRIPT, "out/build_script_build") / "out" / "build_script_build"
        out_dir = self.new_unit("paste", RUN, "run/stdout") / "out"
        empty = self.target / "debug" / "build" / "my-app" / OLD / "out"
        empty.mkdir(parents=True)
        self.new_unit("gone", OLD, "out/libgone.rlib")
        (self.target / "debug" / "examples").mkdir()
        os.link(program, self.target / "debug" / "my-app")
        os.link(example, self.target / "debug" / "examples" / "demo")
        shutil.copyfile(library, self.target / "debug" / "libown.rlib")
        self.record(artifact("my-app", "0.1.0", self.target / "debug" / "my-app"),
                    artifact("my-app", "0.1.0", self.target / "debug" / "examples" / "demo"),
                    artifact("own", "0.1.0", self.target / "debug" / "libown.rlib"),
                    artifact("paste", "1.0.0", script),
                    {"reason": "build-script-executed", "package_id": f"{REGISTRY}paste@1.0.0", "out_dir": str(out_dir)})
        self.clean("--apply", "--grace-days", "0")
        for path in (program, example, library, script, out_dir, empty):
            self.assertTrue(path.exists(), path)
        self.assertFalse((self.target / "debug" / "build" / "gone").exists())

    def test_without_a_twin_every_unit_of_the_package_stays(self) -> None:
        self.new_unit("my-pkg", OLD, "out/tool")
        uplifted = self.write(self.target / "debug" / "tool", "other bytes")
        self.record(artifact("my-pkg", "0.1.0", uplifted), artifact("itoa", "1.0.0", self.rlib("itoa", NEW)))
        self.clean("--apply", "--grace-days", "0")
        self.assertEqual(len(self.left(OLD)), 5)

    def test_both_layouts_in_one_folder(self) -> None:
        old = self.unit("itoa", OLD)
        self.unit("other", APP)
        self.record(artifact("itoa", "1.0.0", old))
        self.write(self.folder / "Cargo.lock", "two")
        # The same hash in the other layout is another unit: the new record does not protect the old files.
        self.record(artifact("itoa", "1.0.0", self.rlib("itoa", OLD)))
        self.clean("--apply")
        self.assertEqual(self.left(APP), [])
        self.assertTrue(old.exists())  # recorded until a moment ago: the grace period holds it
        self.clean("--apply", "--grace-days", "0")
        self.assertFalse(old.exists())
        self.assertTrue((self.target / "debug" / "build" / "itoa" / OLD / "fingerprint" / "lib").exists())

    def test_interrupted_deletion_takes_the_fingerprint_first(self) -> None:
        self.record(artifact("itoa", "1.0.1", self.rlib("itoa", NEW)))
        gone = self.new_unit("itoa", OLD, "out/libitoa.rlib")
        real = keeper.remove

        def stop_at_out(path: Path) -> None:
            if path.name == "out":
                raise KeyboardInterrupt
            real(path)

        with mock.patch.object(keeper, "remove", stop_at_out), self.assertRaises(KeyboardInterrupt):
            self.clean("--apply", "--grace-days", "0")
        self.assertFalse((gone / "fingerprint").exists())
        self.assertTrue((gone / "out" / "libitoa.rlib").exists())
        self.clean("--apply", "--grace-days", "0")
        self.assertFalse(gone.exists())

    def test_a_link_as_a_unit_or_inside_one_is_kept(self) -> None:
        outside = self.folder / "outside"
        precious = self.write(outside / "precious")
        self.record(artifact("itoa", "1.0.1", self.rlib("itoa", NEW)))
        inside = self.new_unit("itoa", OLD, "out/a")
        for link in (inside / "out" / "link", self.target / "debug" / "build" / "itoa" / APP):
            Links.link(self, link, outside)
        _, said = self.clean("--apply", "--grace-days", "0")
        self.assertTrue(precious.exists() and (inside / "out" / "a").exists())
        self.assertEqual(said.count("contains a link"), 2)


class Locks(Folder):
    def held(self, name: str, exclusive: bool) -> None:
        self.updated()
        handle = keeper.try_lock(self.target / "debug" / name, create=True, exclusive=exclusive)
        self.assertIsNotNone(handle)
        before = self.files()
        for args in ((), ("--apply",)):
            status, said = self.clean("--grace-days", "0", *args)
            self.assertEqual((status, self.files()), (keeper.BUSY, before))
            self.assertIn("nothing done", said)
        os.close(handle)
        self.assertEqual(self.clean("--apply")[0], 0)
        self.assertEqual(self.left(OLD), [])

    def test_current_cargo_holds_the_build_lock(self) -> None:
        self.held(".cargo-build-lock", exclusive=True)

    def test_current_cargo_holds_cargo_lock_only_shared(self) -> None:
        self.held(".cargo-lock", exclusive=False)

    def test_older_cargo_holds_cargo_lock_exclusively(self) -> None:
        self.held(".cargo-lock", exclusive=True)

    def test_a_lock_in_another_profile_stops_everything(self) -> None:
        self.unit("b", APP, "release")
        self.updated()
        handle = keeper.try_lock(self.target / "release" / ".cargo-build-lock", create=True)
        self.assertEqual(self.clean("--apply", "--grace-days", "0")[0], keeper.BUSY)
        self.assertTrue(self.left(OLD))
        os.close(handle)


class Names(unittest.TestCase):
    def test_package_ids(self) -> None:
        self.assertEqual(keeper.package("registry+https://x/y#serde@1.0.1"), ("serde", "1.0.1"))
        self.assertEqual(keeper.package("path+file:///a/name#0.1.0"), ("name", "0.1.0"))
        self.assertEqual(keeper.package("git+https://x/name?branch=a%2Fb#2.0.0"), ("name", "2.0.0"))


if __name__ == "__main__":
    unittest.main()
