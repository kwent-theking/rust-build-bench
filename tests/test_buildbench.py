"""Tests of bench/buildbench.py and report/build_report.py with a fake cargo; no compiler runs.

    python -m unittest discover -s tests
"""
import contextlib
import gzip
import hashlib
import io
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
# Set before anything can ask for cargo: the real one must never run here.
os.environ["BENCH_CARGO"] = shlex.join([sys.executable, "-I", "-S", str(TESTS / "fake_cargo.py")])
for name in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_INCREMENTAL", "RUSTC_BOOTSTRAP"):
    os.environ.pop(name, None)
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "report")]

import ab  # noqa: E402
import build_report  # noqa: E402
import buildbench  # noqa: E402

CHANGE = {change.id: change for change in buildbench.CHANGES}
RUN = ab.run


def declared_time(command: list[str], env: dict[str, str], cwd: Path, log: Path, limit: float | None = None) -> tuple[float, int]:
    """Run the fake cargo, but take the time it declares: the clock is too noisy on a busy machine."""
    taken, status = RUN(command, env, cwd, log, limit)
    built = Path(env["CARGO_TARGET_DIR"]) / "built"
    return (float(built.read_text(encoding="utf-8")) if "build" in command and not status else taken), status


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.results = self.folder / "results"
        self.project = self.folder / "project"
        self.project.mkdir()
        (self.project / "lib.rs").write_text("", encoding="utf-8")

    def bench(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str]:
        line = ["buildbench.py", str(self.project), "--name", "demo", "--runs", "3", "--results", str(self.results),
                "--work", str(self.folder / "work"), *args]
        said = io.StringIO()
        with mock.patch.dict(os.environ, env or {}), mock.patch.object(sys, "argv", line), \
                mock.patch.object(ab, "run", declared_time), contextlib.redirect_stdout(said):
            return buildbench.main(), said.getvalue()

    def verdicts(self) -> dict[str, Any]:
        return json.loads((self.results / "demo.verdicts.json").read_text(encoding="utf-8"))

    def rows(self) -> list[dict[str, Any]]:
        path = self.results / "demo.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class Parts(Folder):
    def test_sides_alternate(self) -> None:
        self.assertEqual("".join(side for _, side in ab.order(3)), "ABBAAB")

    def test_judge(self) -> None:
        gain, unclear, loss = ({"low": 1.3, "high": 1.5}, {"low": 0.99, "high": 1.2}, {"low": 0.6, "high": 0.8})
        self.assertIs(buildbench.judge([gain, unclear])[0], True)
        self.assertIs(buildbench.judge([unclear, unclear])[0], False)
        self.assertIs(buildbench.judge([gain, loss])[0], False)
        self.assertIs(buildbench.judge([loss, None])[0], False)
        self.assertIs(buildbench.judge([gain, None])[0], None)

    def test_judge_names_each_state_and_counts_memory(self) -> None:
        def result(state: str, low: float, high: float, ram_low: float) -> dict[str, Any]:
            return {"state": state, "times": (low + high) / 2, "low": low, "high": high, "ram": {"low": ram_low}}

        self.assertEqual(buildbench.judge([result("cold", 1.1, 1.2, 1.0), result("warm", .9, 1.2, 1.0)]),
                         (True, "Clearly faster: cold. No proven gain: warm."))
        self.assertEqual(buildbench.judge([result("cold", .99, 1.01, 1.3)]), (True, "Clearly less memory: cold."))
        self.assertIs(buildbench.judge([result("cold", .9, 1.01, 1.3)])[0], False)
        self.assertIs(buildbench.judge([result("cold", .7, .9, 2.0)])[0], False)

    def test_memory_peak_is_the_lowest_free_memory_seen(self) -> None:
        seen = iter([1000, 400])
        with mock.patch.object(ab, "free_ram_mb", lambda: next(seen, 700)), mock.patch.object(ab, "RAM_SAMPLE_SECONDS", .001):
            with ab.RamPeak() as peak:
                time.sleep(.1)
        self.assertEqual(peak.used_mb, 600)
        with mock.patch.object(ab, "free_ram_mb", lambda: None), ab.RamPeak() as peak:
            pass
        self.assertIsNone(peak.used_mb)

    def test_flags_add_to_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"RUSTFLAGS": "-Dwarnings"}):
            place = buildbench.flag_place(self.project)
            config, env = buildbench.settings([CHANGE["parallel-front-end"]], place)
        self.assertEqual((place, config, env["RUSTFLAGS"]), ("env", [], "-Dwarnings -Zthreads=8"))

    def test_empty_environment_flags_still_count(self) -> None:
        with mock.patch.dict(os.environ, {"RUSTFLAGS": ""}):
            self.assertEqual(buildbench.flag_place(self.project), "env")

    def test_flags_add_to_a_target_variable(self) -> None:
        with mock.patch.dict(os.environ, {"CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "-g"}):
            self.assertEqual(buildbench.flag_place(self.project), "target.'cfg(all())'.rustflags")
            with mock.patch.dict(os.environ, {"FAKE_CONFIG": '{"build.rustflags": ["-Dwarnings"]}'}), \
                    self.assertRaises(SystemExit):
                buildbench.flag_place(self.project)

    def test_flags_add_to_the_project_config(self) -> None:
        for config, expected in (({}, "build.rustflags"), ({"build.rustflags": ["-Dwarnings"]}, "build.rustflags"),
                                 ({"target": {"x": {"rustflags": ["-g"]}}}, "target.'cfg(all())'.rustflags")):
            with mock.patch.dict(os.environ, {"FAKE_CONFIG": json.dumps(config)}):
                place = buildbench.flag_place(self.project)
            self.assertEqual(place, expected)
            args, env = buildbench.settings([CHANGE["parallel-front-end"]], place)
            self.assertEqual(args, ["--config", f'{expected}=["-Zthreads=8"]'])
            self.assertNotIn("RUSTFLAGS", env)

    def test_every_kind_of_library_can_be_touched(self) -> None:
        for kind in (["lib"], ["cdylib", "rlib"], ["proc-macro"], ["bin"]):
            with mock.patch.dict(os.environ, {"FAKE_KIND": json.dumps(kind)}):
                self.assertEqual(buildbench.source_to_touch(self.project).name, "lib.rs")
        with mock.patch.dict(os.environ, {"FAKE_KIND": '["example"]'}), self.assertRaises(SystemExit):
            buildbench.source_to_touch(self.project)

    def test_only_may_hold_spaces(self) -> None:
        self.bench("--only", "no-incremental, parallel-front-end", "--minutes", "0")
        self.assertEqual(set(self.verdicts()), {"no-incremental", "parallel-front-end"})

    def test_the_profile_of_the_command(self) -> None:
        for command, profile in (("build --locked", "dev"), ("test --no-run", "test"), ("build -r", "release"),
                                 ("test --release", "release"), ("build --profile ci -p x", "ci"),
                                 ("build --profile=ci", "ci"), ("clippy -- --release", "dev")):
            self.assertEqual(buildbench.named_profile(command), profile, command)

    def test_flags_in_both_config_places_stop(self) -> None:
        config = {"target": {"x": {"rustflags": ["-g"]}}, "build.rustflags": ["-Dwarnings"]}
        with mock.patch.dict(os.environ, {"FAKE_CONFIG": json.dumps(config)}), self.assertRaises(SystemExit):
            buildbench.flag_place(self.project)


class Experiment(Folder):
    def experiment(self, a: str, b: str, same: list[str]) -> tuple[int, str]:
        """Run ab.py once per side; each side's Python code finds its work folder in sys.argv[1]."""
        sides = {side: {"run": ["{python}", "-c", code, "{work}"]} for side, code in (("A", a), ("B", b))}
        plan = {"id": "x", "title": "x", "part": "x", "change": "x", "states": {"warm": {}}, "same": same, "sides": sides}
        (self.folder / "x.json").write_text(json.dumps(plan), encoding="utf-8")
        line = ["ab.py", str(self.folder / "x.json"), "--repo", str(self.project), "--runs", "1",
                "--results", str(self.results), "--work", str(self.folder / "work")]
        said = io.StringIO()
        with mock.patch.object(sys, "argv", line), contextlib.redirect_stdout(said):
            return ab.main(), said.getvalue().splitlines()[-1]

    def test_says_only_what_was_compared(self) -> None:
        def write(text: str) -> str:
            return f"import sys; open(sys.argv[1] + '/out', 'w').write('{text}')"

        same = ["{work}/out"]
        self.assertEqual(self.experiment("print(1)", "print(2)", []), (0, "0 failed; outputs not compared"))
        self.assertEqual(self.experiment(write("a"), write("a"), same), (0, "0 failed; outputs identical on every run"))
        self.assertEqual(self.experiment(write("a"), write("b"), same), (1, "0 failed; 2 different outputs"))
        self.assertEqual(self.experiment(write("a"), "raise SystemExit(1)", same),
                         (1, "1 failed; outputs identical on every run that worked"))
        self.assertEqual(self.experiment(*["raise SystemExit(1)"] * 2, same), (1, "2 failed; outputs not compared"))


class Runs(Folder):
    def test_keeps_the_helpful_change_and_drops_the_harmful_one(self) -> None:
        status, _ = self.bench("--only", "no-incremental,parallel-front-end")
        self.assertEqual(status, 0)
        found = self.verdicts()
        self.assertEqual({name: verdict["kept"] for name, verdict in found.items()},
                         {"no-incremental": False, "parallel-front-end": True, "everything": True})
        self.assertIn("7 passed", found["everything"]["why"])
        first = [row for row in self.rows() if row["experiment"] == "no-incremental" and row["state"] == "cold"]
        self.assertEqual("".join(row["side"] for row in first), "ABBAAB")
        self.assertEqual({row["project"] for row in self.rows()}, {"demo"})

    def test_hopeless_change_stops_early_and_a_loss_skips_the_other_states(self) -> None:
        _, said = self.bench("--only", "no-incremental", "--runs", "5")
        self.assertEqual([(row["state"], row["side"]) for row in self.rows()], [("cold", side) for side in "ABBAAB"])
        why = self.verdicts()["no-incremental"]["why"]
        self.assertIn("Stopped after 3 pairs: no gain (cold)", why)
        self.assertIn("Not measured after that: warm", why)
        self.assertIn("s preparing", said)

    def test_a_kept_change_and_the_final_comparison_get_every_run(self) -> None:
        def build(bench: Any, side: str, changes: list[Any], command: str) -> tuple[float, int]:
            warm = (bench.args.work / side / "primed").exists()
            (bench.args.work / side / "primed").touch()
            if command.startswith("test"):
                return 0.0, 0
            return (1.005 if warm and changes else 1.0 if warm or changes else 2.0), 0

        for states in ("cold,warm", "warm,cold"):
            with mock.patch.object(buildbench.Bench, "build", build):
                self.bench("--only", "parallel-front-end", "--runs", "5", "--states", states, "--tests", "")
            self.assertIs(self.verdicts()["parallel-front-end"]["kept"], True)
            for experiment in ("parallel-front-end", "everything"):
                for state in buildbench.STATES:
                    sides = [row["side"] for row in self.rows()
                             if (row["experiment"], row["state"]) == (experiment, state)]
                    self.assertEqual("".join(sides), "ABBAABBAAB", (states, experiment, state))

    def test_a_likely_gain_gets_more_runs_and_a_clear_answer_does_not(self) -> None:
        # B's times; A always takes 1.0. The first three pairs leave the gain open.
        for quick, pairs, kept in (([.8, .8, 1.2, .8, .8, .8, .8, .8, .8], 9, True), ([.5] * 9, 3, True),
                                   ([.8, .8, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2], 9, False), ([1.1] * 9, 3, False)):
            left = list(quick)

            def build(command: list[str], env: dict[str, str], *_: Any) -> tuple[float, int]:
                return (left.pop(0) if env.get("CARGO_INCREMENTAL") == "0" else 1.0), 0

            with mock.patch(__name__ + ".declared_time", build), mock.patch.object(ab, "free_ram_mb", lambda: None), \
                    mock.patch.object(buildbench.Bench, "check_tests", lambda *_: (True, "")):
                try:
                    self.bench("--only", "no-incremental", "--states", "cold")
                except IndexError:  # the final comparison: not what is looked at here
                    pass
            rows = [row for row in self.rows() if row["experiment"] == "no-incremental"]
            self.assertEqual((len(rows), self.verdicts()["no-incremental"]["kept"]), (2 * pairs, kept), quick)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.bench("--max-runs", "2")

    def test_the_time_is_shared_and_the_final_comparison_gets_its_part(self) -> None:
        for minutes, extra, unsure in ((17, 0, True), (60, 6, False)):
            clock, quick = [0.0], [48, 48, 72, *[48] * 6]

            def build(command: list[str], env: dict[str, str], *_: Any) -> tuple[float, int]:
                quicker = "-Zthreads=8" in " ".join(command)
                likely = env.get("CARGO_INCREMENTAL") == "0"
                taken = (quick.pop(0) if likely and not quicker and quick else 48.0 if likely else 60.0) * (.5 if quicker else 1)
                clock[0] += taken
                return taken, 0

            with mock.patch(__name__ + ".declared_time", build), mock.patch.object(ab, "free_ram_mb", lambda: None), \
                    mock.patch.object(time, "monotonic", lambda: clock[0]):
                self.bench("--only", "no-incremental,parallel-front-end", "--states", "cold", "--tests", "",
                           "--minutes", str(minutes))
            found = self.verdicts()
            self.assertIs(found["parallel-front-end"]["kept"], True)
            self.assertIs(found["everything"]["kept"], True, "the final comparison was not made")
            count = sum(row["experiment"] == "no-incremental" and row["side"] == "B" for row in self.rows())
            self.assertEqual(count, 3 + extra)
            self.assertEqual("no time for more runs" in found["no-incremental"]["why"], unsure)

    def simulated(self, seconds: Any, *args: str) -> dict[str, Any]:
        """The verdicts when a build takes `seconds(incremental off, whether it starts from nothing)` of a simulated clock."""
        clock = [0.0]

        def build(_: list[str], env: dict[str, str], *__: Any) -> tuple[float, int]:
            built = Path(env["CARGO_TARGET_DIR"]) / "built"
            taken = seconds(env.get("CARGO_INCREMENTAL") == "0", not built.exists())
            built.parent.mkdir(parents=True, exist_ok=True)
            built.touch()
            clock[0] += taken
            return taken, 0

        with mock.patch(__name__ + ".declared_time", build), mock.patch.object(ab, "free_ram_mb", lambda: None), \
                mock.patch.object(time, "monotonic", lambda: clock[0]):
            self.bench("--tests", "", *args)
        return self.verdicts()

    def test_the_final_comparison_gets_the_time_of_the_slower_untouched_project(self) -> None:
        found = self.simulated(lambda off, _: 15 if off else 60,
                               "--only", "no-incremental,optimised-macros,parallel-front-end",
                               "--states", "cold", "--minutes", "8.75")
        self.assertIs(found["parallel-front-end"]["kept"], None)
        self.assertIs(found["everything"]["kept"], True)

    def test_the_time_to_prepare_warm_runs_is_kept_free(self) -> None:
        found = self.simulated(lambda off, nothing: 600 if nothing else 30 if off else 60,
                               "--only", "no-incremental,parallel-front-end", "--states", "warm", "--minutes", "50")
        self.assertIs(found["parallel-front-end"]["kept"], None)
        self.assertIs(found["everything"]["kept"], True)

    def test_extra_cold_runs_leave_the_warm_runs_their_time(self) -> None:
        likely = [48, 48, 72]
        found = self.simulated(lambda off, nothing: ((likely.pop(0) if likely else 48) if off else 60) if nothing
                               else 5 if off else 10, "--only", "no-incremental", "--states", "cold,warm", "--minutes", "16")
        self.assertIs(found["no-incremental"]["kept"], True)
        self.assertIs(found["everything"]["kept"], True)

    def test_a_cold_build_prepares_the_warm_runs(self) -> None:
        for states, extra in (("cold,warm", 0), ("warm", 4)):  # two sides, for the change and for everything
            self.bench("--only", "parallel-front-end", "--states", states, "--tests", "")
            log = (self.results / "demo.log").read_text(encoding="utf-8", errors="replace")
            self.assertEqual(sum(line.startswith("$ ") for line in log.splitlines()), len(self.rows()) + extra, states)
            (self.results / "demo.log").unlink()

    def test_different_test_results(self) -> None:
        status, said = self.bench("--only", "parallel-front-end", "--states", "cold",
                                  env={"FAKE_BREAK_TESTS": "parallel-front-end"})
        self.assertEqual(status, 1)
        self.assertIs(self.verdicts()["everything"]["kept"], False)
        self.assertIn("DIFFERENT", self.verdicts()["everything"]["why"])
        self.assertIn("Do NOT use these together", said)
        self.assertNotIn("What helped", said)

    def test_settings_are_recommended_only_when_the_final_comparison_confirms_them(self) -> None:
        real = buildbench.Bench.measure
        for keep in (True, False, None):
            def measure(bench: Any, name: str, *args: Any, **options: Any) -> tuple[bool | None, str]:
                return (keep, "Said.") if name == "everything" else real(bench, name, *args, **options)

            with mock.patch.object(buildbench.Bench, "measure", measure):
                status, said = self.bench("--only", "parallel-front-end", "--states", "cold", "--tests", "")
            self.assertEqual(status, 0)
            self.assertEqual("What helped, as" in said, keep is True)
            self.assertEqual("Not confirmed by the final comparison" in said, keep is not True)
            self.assertIn("-Zthreads=8", said)

    def test_what_cannot_change_the_build_is_not_measured(self) -> None:
        args = ["--only", "no-incremental,unpacked-debug-info,line-tables,no-lto,parallel-front-end", "--allow-output-changes", "--states", "cold"]
        env = {"FAKE_PROFILE": json.dumps({"name": "release", "incremental": False, "debuginfo": 0, "lto": "false"})}
        _, said = self.bench(*args, "--command", "build --release", env=env)
        # A compiler flag is not in cargo's plan, so nothing says that it does nothing.
        self.assertEqual(set(self.verdicts()), {"parallel-front-end", "everything"})
        self.assertEqual(said.count("built the same with it"), 3 if sys.platform == "win32" else 4)

    def test_settings_go_to_the_profile_that_is_built(self) -> None:
        env = {"FAKE_PROFILE": json.dumps({"name": "ci", "debuginfo": 2, "lto": "thin"})}
        self.bench("--only", "line-tables,no-lto", "--allow-output-changes", "--states", "cold",
                   "--command", "build --profile ci", env=env)
        self.assertEqual(set(self.verdicts()), {"line-tables", "no-lto"})
        log = (self.results / "demo.log").read_text(encoding="utf-8", errors="replace")
        self.assertIn('profile.ci.debug="line-tables-only"', log)
        self.assertNotIn("profile.dev", log)

    def test_failing_build_is_said(self) -> None:
        for state in buildbench.STATES:
            self.bench("--only", "parallel-front-end", "--states", state,
                       env={"FAKE_FAIL_BUILD": "parallel-front-end"})
            verdict = self.verdicts()["parallel-front-end"]
            self.assertIs(verdict["kept"], False)
            self.assertIn("build fails", verdict["why"])

    def test_no_time_is_not_a_drop_and_old_results_are_set_aside(self) -> None:
        self.results.mkdir()
        (self.results / "demo.jsonl").write_text("{}\n", encoding="utf-8")
        self.bench("--only", "parallel-front-end", "--minutes", "0")
        self.assertIsNone(self.verdicts()["parallel-front-end"]["kept"])
        self.assertFalse((self.results / "demo.jsonl").exists())
        self.assertEqual(len(list(self.results.glob("*.old"))), 1)


class Sturdy(Folder):
    """What a long run must survive, and what must stop it before it measures the wrong thing."""

    def python(self, code: str, limit: float | None = None) -> tuple[float, int]:
        return ab.run([sys.executable, "-I", "-S", "-c", code], dict(os.environ), self.folder, self.folder / "log", limit)

    def test_a_program_that_is_missing_is_a_failed_run(self) -> None:
        self.assertEqual(ab.run(["no-such-program"], dict(os.environ), self.folder, self.folder / "log")[1],
                         ab.NOT_STARTED)
        self.assertIn("cannot be started", (self.folder / "log").read_text(encoding="utf-8"))

    def test_a_build_over_the_limit_ends_with_all_it_started(self) -> None:
        beat = self.folder / "beat"
        child = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('x')\n    time.sleep(.02)"
        taken, status = self.python(f"import subprocess, sys; subprocess.run([sys.executable, '-I', '-S', '-c', {child!r}])",
                                    limit=1.5)
        self.assertEqual(status, ab.TOO_LONG)
        self.assertLess(taken, 15)
        self.assertTrue(beat.exists(), "the grandchild never ran, so this proves nothing")
        size = beat.stat().st_size
        time.sleep(.3)
        self.assertEqual(beat.stat().st_size, size, "the grandchild is still running")

    def test_a_limit_leaves_a_quick_command_alone(self) -> None:
        self.assertEqual(self.python("raise SystemExit(5)", limit=60)[1], 5)

    @unittest.skipIf(os.name == "nt", "Windows has no SIGTERM to send")
    def test_ending_the_tool_ends_its_build(self) -> None:
        beat = self.folder / "beat"
        child = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('x')\n    time.sleep(.02)"
        code = (f"import sys, os; sys.path.insert(0, {str(ROOT / 'bench')!r}); import ab; from pathlib import Path\n"
                f"ab.prepare_process(); ab.run([sys.executable, '-c', {child!r}], dict(os.environ), Path('.'), Path('log'))")
        tool = subprocess.Popen([sys.executable, "-c", code], cwd=self.folder)
        end = time.monotonic() + 30
        while not beat.exists() and time.monotonic() < end:
            time.sleep(.02)
        tool.send_signal(signal.SIGTERM)
        self.assertEqual(tool.wait(30), 128 + signal.SIGTERM)
        size = beat.stat().st_size
        time.sleep(.3)
        self.assertEqual(beat.stat().st_size, size, "the build is still running")

    def test_read_only_files_are_emptied(self) -> None:
        file = self.folder / "work" / "deep" / "file"
        file.parent.mkdir(parents=True)
        file.write_text("x", encoding="utf-8")
        file.chmod(0o444)
        ab.empty(self.folder / "work")
        self.assertEqual(list((self.folder / "work").iterdir()), [])

    def test_a_file_in_use_for_a_moment_does_not_stop_a_run(self) -> None:
        real, calls = shutil.rmtree, []

        def busy(*args: Any, **options: Any) -> None:
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            real(*args, **options)

        with mock.patch.object(shutil, "rmtree", busy), mock.patch.object(time, "sleep"):
            ab.empty(self.project)
        self.assertEqual((len(calls), list(self.project.iterdir())), (3, []))

    def test_one_measurement_at_a_time(self) -> None:
        with ab.alone(self.folder / "work"), self.assertRaisesRegex(SystemExit, "another measurement"):
            self.bench("--only", "no-incremental")
        self.assertEqual(self.bench("--only", "no-incremental", "--minutes", "0")[0], 0)

    def test_folders_of_someone_else_are_not_emptied(self) -> None:
        mine = self.folder / "documents" / "B" / "thesis.txt"
        mine.parent.mkdir(parents=True)
        mine.write_text("years of work", encoding="utf-8")
        for _ in range(2):  # refusing must not leave the mark that would let the next run through
            with self.assertRaisesRegex(SystemExit, "holds files"):
                self.bench("--only", "no-incremental", "--work", str(self.folder / "documents"))
        self.assertEqual(mine.read_text(encoding="utf-8"), "years of work")

    def test_a_row_after_a_cut_off_line_is_not_lost(self) -> None:
        file = self.folder / "x.jsonl"
        file.write_text('{"a": 1}\n{"a": 2, "b', encoding="utf-8")
        ab.add_row(file, {"a": 3})
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual([row["a"] for row in build_report.rows.lines(file)], [1, 3])
        self.assertIn("line 2", said.getvalue())

    def test_the_hash_of_outputs_stays_the_same(self) -> None:
        big = os.urandom(3 << 20) + b"end"  # more than one piece
        (self.folder / "big").write_bytes(big)
        expected = hashlib.sha256(f"big\0{len(big)}\0".encode() + big).hexdigest()
        self.assertEqual(ab.fingerprint([str(self.folder / "big")], []), (expected, 1, len(big)))

    def test_every_build_gets_its_own_build_dir_and_no_compiler_cache(self) -> None:
        seen = []

        def look(command: list[str], env: dict[str, str], *_: Any) -> tuple[float, int]:
            seen.append((Path(env["CARGO_TARGET_DIR"]).name, env["CARGO_BUILD_BUILD_DIR"] == env["CARGO_TARGET_DIR"],
                         env.get("RUSTC_WRAPPER")))
            return 1.0, 0

        for wrapper, expected in (("/usr/bin/sccache", ""), ("my-wrapper", None)):
            seen.clear()
            env = {"FAKE_CONFIG": json.dumps({"build.rustc-wrapper": wrapper}), "CARGO_BUILD_BUILD_DIR": "elsewhere"}
            with mock.patch(__name__ + ".declared_time", look):
                _, said = self.bench("--only", "no-incremental", env=env)
            self.assertEqual(set(seen), {("A", True, expected), ("B", True, expected)})
            self.assertEqual("switched off" in said, expected == "")

    def test_a_warm_build_that_compiles_nothing_stops_the_run(self) -> None:
        line = ("--only", "no-incremental", "--states", "warm")
        with self.assertRaisesRegex(SystemExit, "compiled nothing"):
            self.bench(*line, env={"FAKE_SAY": "    Finished `dev` profile in 0.01s"})
        self.assertEqual(self.bench(*line, env={"FAKE_SAY": "   Compiling demo\n    Finished `dev` profile"})[0], 0)

    def test_one_failure_of_a_build_that_works_decides_nothing(self) -> None:
        fail = self.folder / "fail"
        for position in (0, 1):  # A builds first, then B
            builds = []

            def build(*args: Any, **options: Any) -> tuple[float, int]:
                if len(builds) == position:
                    fail.touch()
                builds.append(1)
                return declared(*args, **options)

            declared = declared_time
            with mock.patch(__name__ + ".declared_time", build):
                self.bench("--only", "parallel-front-end", env={"FAKE_FAIL_ONCE": str(fail)})
            verdict = self.verdicts()["parallel-front-end"]
            self.assertIsNone(verdict["kept"])
            self.assertIn("failed once and then worked", verdict["why"])

    def test_a_build_that_always_fails_without_the_change_stops_the_run(self) -> None:
        with mock.patch(__name__ + ".declared_time", lambda *_: (1.0, 101)), \
                self.assertRaisesRegex(SystemExit, "fails even without"):
            self.bench("--only", "no-incremental")

    def test_a_hanging_change_is_dropped_without_a_second_try(self) -> None:
        sides = []

        def build(command: list[str], env: dict[str, str], *_: Any) -> tuple[float, int]:
            sides.append(Path(env["CARGO_TARGET_DIR"]).name)
            return 1.0, ab.TOO_LONG if sides[-1] == "B" else 0

        with mock.patch(__name__ + ".declared_time", build):
            self.bench("--only", "no-incremental")
        self.assertEqual(sides, ["A", "B"])
        self.assertIn("takes too long", self.verdicts()["no-incremental"]["why"])

    def test_resume_measures_only_what_was_not_decided(self) -> None:
        line = ("--only", "no-incremental,parallel-front-end", "--states", "cold", "--tests", "")
        real = buildbench.Bench.measure

        def killed(bench: Any, name: str, *args: Any, **options: Any) -> tuple[bool | None, str]:
            if name == "parallel-front-end":
                ab.add_row(bench.file, {**self.rows()[0], "experiment": name})  # it had begun
                raise KeyboardInterrupt
            return real(bench, name, *args, **options)

        with mock.patch.object(buildbench.Bench, "measure", killed), self.assertRaises(KeyboardInterrupt):
            self.bench(*line)
        before = self.rows()
        self.assertEqual(set(self.verdicts()), {"no-incremental"})
        _, said = self.bench(*line, "--resume")
        self.assertIn("Going on after: no-incremental", said)
        self.assertEqual(self.rows()[:6], before[:6])
        self.assertEqual([row["experiment"] for row in self.rows()],
                         ["no-incremental"] * 6 + ["parallel-front-end"] * 6 + ["everything"] * 6)
        self.assertEqual({name: verdict["kept"] for name, verdict in self.verdicts().items()},
                         {"no-incremental": False, "parallel-front-end": True, "everything": True})
        self.assertEqual(len(list(self.results.glob("demo.jsonl.*.old"))), 1)
        # A kept change of the earlier run is part of what later ones are compared with.
        _, said = self.bench(*line, "--resume")
        self.assertIn("What helped", said)
        self.assertEqual(len(self.rows()), 18)

    def test_resume_refuses_another_measurement(self) -> None:
        with self.assertRaisesRegex(SystemExit, "no earlier run"):
            self.bench("--resume")
        self.bench("--only", "no-incremental", "--states", "cold")
        before = self.rows()
        for args, env, named in ((("--runs", "4"), {}, "runs"), (("--states", "warm"), {}, "states"),
                                 (("--states", "cold"), {"FAKE_VERSION": "cargo 2"}, "cargo")):
            with self.assertRaisesRegex(SystemExit, f"different are: .*{named}"):
                self.bench("--states", "cold", *args, "--resume", env=env)
        self.assertEqual(self.rows(), before)

    def test_changes_that_say_nothing_new_are_not_measured(self) -> None:
        _, said = self.bench("--only", "no-incremental", env={"CARGO_INCREMENTAL": "0"})
        self.assertIn("not tried (the same", said)
        self.assertEqual(self.verdicts(), {})
        eight = CHANGE["threads-as-cores"]._replace(rustflags=("-Zthreads=8",))
        changes = (CHANGE["parallel-front-end"], eight)
        for keep in (True, False):
            with mock.patch.object(buildbench, "CHANGES", changes), \
                    mock.patch.object(buildbench.Bench, "measure", lambda *_, **__: (keep, "Said.")):
                self.bench("--tests", "")
            self.assertNotIn("threads-as-cores", self.verdicts())

    def test_a_stopped_write_leaves_the_old_file(self) -> None:
        file = self.folder / "x.json"
        ab.write_whole(file, "old")
        with mock.patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            ab.write_whole(file, "new")
        self.assertEqual(file.read_text(encoding="utf-8"), "old")
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    def test_bad_input_is_explained(self) -> None:
        with self.assertRaisesRegex(SystemExit, "no network"):
            self.bench(env={"FAKE_NO_FETCH": "1"})
        with self.assertRaisesRegex(SystemExit, "cannot be started"):
            self.bench(env={"BENCH_CARGO": "no-such-program"})
        for args in (("--command", ""), ("--command", "build --target-dir=x"), ("--tests", "test --target-dir x"),
                     ("--minutes", "-1"), ("--build-minutes", "-1"), ("--runs", "2")):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                self.bench(*args)
            self.assertEqual(stopped.exception.code, 2, args)


def measured(experiment: str, seconds: dict[str, float], title: str = "A change") -> list[dict[str, Any]]:
    return [{"project": "demo", "experiment": experiment, "title": title, "part": "build", "change": "x",
             "state": "cold", "batch": "b", "commit": "", "machine": {}, "block": block, "position": block,
             "side": side, "started": "2026-01-01T00:00:00+00:00", "seconds": seconds[side], "status": 0}
            for block, side in ab.order(3)]


class Report(Folder):
    def write(self, rows: list[dict[str, Any]]) -> None:
        self.results.mkdir(exist_ok=True)
        (self.results / "demo.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def build(self, raw: Path) -> tuple[dict[str, Any], str]:
        with mock.patch.object(build_report.rows, "RAW", raw):
            data = build_report.build(self.results, self.folder / "verdicts.json")
        return data, build_report.page(data)

    def embedded(self, page: str) -> dict[str, Any]:
        return json.loads(page.split('id="data">', 1)[1].split("</script>", 1)[0])

    def test_without_past_builds_with_verdicts_and_order(self) -> None:
        self.write(measured("small", {"A": 2, "B": 1.8}) + measured("big", {"A": 4, "B": 1})
                   + measured("everything", {"A": 3, "B": 2}))
        (self.results / "demo.verdicts.json").write_text(
            json.dumps({"big": {"kept": True, "why": "measured"}, "small": {"kept": True, "why": "measured"}}),
            encoding="utf-8")
        (self.folder / "verdicts.json").write_text(json.dumps({"demo/small": {"kept": False, "why": "by hand"}}),
                                                   encoding="utf-8")
        data, page = self.build(self.folder / "none")
        self.assertEqual([entry["id"] for entry in data["experiments"]], ["everything", "big", "small"])
        self.assertEqual([entry["why"] for entry in data["experiments"]], ["", "measured", "by hand"])
        self.assertEqual((data["jobs"]["id"], data["steps"]["parent"], data["coverage"]["jobs"]), ([], [], 0))
        self.assertEqual(self.embedded(page), data)

    def test_with_past_builds_and_no_measurements(self) -> None:
        raw = self.folder / "raw"
        raw.mkdir()
        run = {"id": 1, "path": ".github/workflows/ci.yml", "name": "CI", "event": "push", "head_branch": "main",
               "run_attempt": 1, "created_at": "2026-12-20T10:00:00Z"}
        times = ["2026-12-20T10:00:00Z", "2026-12-20T10:05:00Z"]
        job = {"id": 2, "name": "build", "conclusion": "success", "started": times[0], "completed": times[1],
               "steps": [[1, "compile", "success", *times]]}
        for name, lines in (("runs-checks", [run]), ("runs-others", []), ("runs-fork", [])):
            (raw / f"{name}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        for name, lines in (("jobs-upstream", [{"id": 1, "jobs": [job]}]), ("jobs-fork", [])):
            with gzip.open(raw / f"{name}.jsonl.gz", "wt", encoding="utf-8") as file:
                file.write("".join(json.dumps(line) + "\n" for line in lines))
        (raw / "sample-plan.json").write_text("{}", encoding="utf-8")
        data, _ = self.build(raw)
        self.assertEqual((data["jobs"]["id"], data["steps"]["seconds"], data["experiments"]), ([2], [300], []))

    def test_one_bad_file_does_not_stop_the_page(self) -> None:
        good = measured("x", {"A": 2, "B": 1})
        self.write(good)
        expected = self.build(self.folder / "none")[0]["experiments"]
        self.assertEqual(len(expected), 1)
        bad = [[1], {"experiment": "x"}, *({**good[0], key: value} for key, value in (
            ("seconds", float("nan")), ("seconds", 0), ("seconds", "1"), ("side", "C"), ("side", []), ("started", "never"),
            ("machine", None), ("covers", ["x"]), ("covers", [{"job": []}]), ("ram_mb", "x"), ("link", 1), ("title", None)))]
        self.write([*bad, *good])
        for text in ("{", "[]", '{"x": 1}', '{"x": {"kept": "yes", "why": "x"}}'):
            (self.results / "demo.verdicts.json").write_text(text, encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as said:
                data, page = self.build(self.folder / "none")
            self.assertEqual(data["experiments"], expected)
            self.assertEqual(said.getvalue().count("a row that cannot be used"), len(bad))
            self.assertNotIn("NaN", page.split('id="data">', 1)[1].split("</script>", 1)[0])

    def test_only_links_to_github_reach_the_page(self) -> None:
        for link, kept in (("https://github.com/a/b/actions/runs/1", True), ("javascript:alert(1)", False),
                           ("https://github.com.evil.example/", False), ("https://evil.example/", False)):
            self.write([{**row, "link": link} for row in measured("x", {"A": 2, "B": 1})])
            data, _ = self.build(self.folder / "none")
            self.assertEqual({row[7] for row in data["experiments"][0]["rows"]}, {link if kept else ""})

    def test_names_cannot_break_out_of_the_page(self) -> None:
        plain = self.build(self.folder / "none")[1]
        nasty = "</script><script>alert(1)</script> /*DATA*/ /*SCRIPT*/"
        self.write(measured("x", {"A": 2, "B": 1}, title=nasty))
        data, page = self.build(self.folder / "none")
        self.assertEqual(page.count("</script"), plain.count("</script"))
        self.assertEqual(self.embedded(page)["experiments"][0]["title"], nasty)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_page_scripts(self) -> None:
        self.write(measured("x", {"A": 2, "B": 1}))
        data, _ = self.build(self.folder / "none")
        model, page = ((ROOT / "report" / name).read_text(encoding="utf-8") for name in ("model.js", "page.js"))
        change = page[page.index("function change("):page.index("/** The values a filter")]
        script = f"""
            const document = {{ getElementById: () => ({{ textContent: {json.dumps(json.dumps(data))} }}) }};
            {model}
            const FIELDS = ["repo", "workflow", "job", "step", "test", "side"].map((name) => [name]);
            const VIEWS = {{ bars: {{}}, pairs: {{}} }}, DEFAULTS = {{}}, available = () => true, render = () => {{}};
            const history = {{ replaceState: () => {{}} }};
            let state = {{ data: "past", view: "bars", side: "A", step: "s" }};
            {change}
            change({{ data: "ab", test: "x", repo: "demo", view: "pairs" }});
            const switched = state, shown = select({{ ...state, side: "" }}).length;
            change({{ workflow: "w", job: "j", step: "t" }});
            console.log(JSON.stringify([AB.length, PAST.whole.length, shown, switched, state]));
        """
        done = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        runs, past, shown, switched, after = json.loads(done.stdout)
        self.assertEqual((runs, past, shown), (6, 0, 6))
        self.assertEqual((switched["test"], switched["repo"], switched["side"], switched["step"]), ("x", "demo", "", ""))
        self.assertEqual((after["workflow"], after["job"], after["step"]), ("w", "j", "t"))


if __name__ == "__main__":
    unittest.main()
