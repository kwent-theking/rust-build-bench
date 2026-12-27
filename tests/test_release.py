"""Tests of horizon/release.py and horizon/record.py. No compiler and no game runs.

    python -m unittest discover -s tests
"""
import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "horizon"))
import record  # noqa: E402
import release  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()


class Release(Folder):
    def setUp(self) -> None:
        super().setUp()
        self.project = self.folder / "horizon"
        (self.project / "tools/ci").mkdir(parents=True)
        (self.project / "tools/ci/rust-version").write_text("1.99.1\n")
        self.recording = self.folder / "my play.profdata"
        self.recording.touch()

    def run_it(self, *words: str, allocator: str | None = None, machine: str = "x86_64") -> tuple[list[str], dict[str, str]]:
        """What release.py starts: the command and its environment."""
        started = mock.Mock(return_value=mock.Mock(returncode=0))
        with (mock.patch.object(sys, "argv", ["release.py", str(self.project), *words]), mock.patch.object(release.subprocess, "run", started),
              mock.patch.object(release.platform, "system", return_value="Linux"),
              mock.patch.object(release.platform, "machine", return_value=machine),
              mock.patch.object(release.os, "sched_getaffinity", return_value={0, 1}, create=True),
              mock.patch.object(release.ctypes.util, "find_library", return_value=allocator),
              mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.folder / "cache")}),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(release.main(), 0)
        return started.call_args.args[0], started.call_args.kwargs["env"]

    def test_a_recording_fits_the_build_that_uses_it(self) -> None:
        # Cargo hashes the profile settings into every function's name: other settings, and the recording matches nothing.
        recording, _ = self.run_it("--record", str(self.folder / "raw"))
        using, _ = self.run_it("--profile", str(self.recording))
        self.assertEqual(recording, using)

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_another_recording_in_the_same_place_is_another_flag(self) -> None:
        def flag() -> str:
            _, env = self.run_it("--profile", str(self.recording))
            return next(flag for flag in env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f") if flag.startswith("-Cprofile-use="))

        self.recording.write_text("one")
        first = flag()
        self.assertEqual((flag(), Path(first.partition("=")[2]).read_text()), (first, "one"))
        self.recording.write_text("two")
        self.assertNotEqual(flag(), first)

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_a_crate_keeps_its_name_when_cargo_renames_it(self) -> None:
        _, env = self.run_it()

        def compiled(metadata: str, *words: str) -> list[str]:
            done = subprocess.run([env["RUSTC_WRAPPER"], "printf", "%s|", "--crate-type", "lib", "-C", f"metadata={metadata}", *words, "a b"],
                                  capture_output=True, text=True, check=True,
                                  env={**os.environ, "CARGO_PKG_NAME": "some-crate", "CARGO_PKG_VERSION": "1.2.0"})
            return done.stdout.split("|")[:-1]

        ours = ("--target", "x86_64-unknown-linux-gnu")
        self.assertEqual(compiled("123", *ours), ["--crate-type", "lib", "-C", "metadata=some-crate-1.2.0-lib", *ours, "a b"])
        self.assertEqual(compiled("123", *ours), compiled("456", *ours))
        self.assertIn("metadata=123", compiled("123"))  # a part of the build itself, which can be the same package

    def test_it_uses_the_compiler_and_the_cores_of_the_project_and_machine(self) -> None:
        _, env = self.run_it()
        self.assertEqual(env["RUSTUP_TOOLCHAIN"], "1.99.1")
        self.assertIn("-Clink-arg=-Wl,--thinlto-jobs=2", env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"))

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_the_linker_gets_the_allocator_and_every_argument(self) -> None:
        _, env = self.run_it(allocator="libjemalloc.so.2")
        linker = next(flag.partition("=")[2] for flag in env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f") if flag.startswith("-Clinker="))
        compiler = self.folder / "bin" / "cc"
        compiler.parent.mkdir()
        compiler.write_text('#!/bin/sh\nprintf "%s|" "$LD_PRELOAD" "$@"\n')
        compiler.chmod(compiler.stat().st_mode | stat.S_IXUSR)
        done = subprocess.run([linker, "-o", "a b"], capture_output=True, text=True,
                              env={**os.environ, "PATH": f"{compiler.parent}{os.pathsep}{os.environ['PATH']}"})
        self.assertEqual(done.stdout, "libjemalloc.so.2|-o|a b|")

    def test_it_refuses_what_it_was_not_made_for(self) -> None:
        for words, machine in (((), "aarch64"), (("--profile", str(self.folder / "missing")), "x86_64")):
            with self.assertRaises(SystemExit) as stopped:
                self.run_it(*words, machine=machine)
            self.assertEqual(stopped.exception.code, 2)


FAKE_SERVER = """#!{python}
import sys
from pathlib import Path
folder = Path(sys.argv[2])
if sys.argv[3] == "import":
    (folder / "server.toml").write_text('bind = "127.0.0.1:8130"\\nresources = ""\\n[properties]\\nseed = 1\\n')
    sys.exit()
print("Done (1.0 s)! For help", flush=True)
(folder / "said").write_text(sys.stdin.readline())
if "{ending}" == "crash":
    sys.exit(3)
print("Done. Pregenerating minecraft:overworld: 2025 of 2025 chunks", flush=True)
sys.exit(0 if sys.stdin.readline() == "stop\\n" else 4)
"""


@unittest.skipIf(os.name == "nt", "the server of these tests is a script")
class Record(Folder):
    def server(self, ending: str) -> Path:
        path = self.folder / "horizon-server"
        path.write_text(FAKE_SERVER.format(python=sys.executable, ending=ending))
        path.chmod(0o755)
        return path

    def make(self, ending: str) -> Path:
        world = self.folder / "world"
        world.mkdir()
        record.make_chunks(self.server(ending), Path("/game files"), world, dict(os.environ), 25565, "5")
        return world

    def test_the_server_makes_its_chunks_and_is_stopped_in_the_normal_way(self) -> None:
        world = self.make("normal")
        self.assertEqual((world / "said").read_text(), "pregen start 352 square 0 0\n")  # 45 chunks across
        self.assertEqual((world / "server.toml").read_text(),
                         'bind = ""\nresources = "/game files"\n[properties]\nhorizon-pregen = true\nseed = 1\n')

    def test_a_server_that_stops_early_is_an_error(self) -> None:
        with self.assertRaisesRegex(SystemExit, "exit code 3"):
            self.make("crash")


if __name__ == "__main__":
    unittest.main()
