"""Tests of horizon/pin.py with a small repository in place of Horizon.

    python -m unittest discover -s tests
"""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "horizon"))
import pin  # noqa: E402

OLD = "0" * 40
PATCH = "--- a/code\n+++ b/code\n@@ -1 +1 @@\n-{}\n+new\n"


class Move(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.clone = Path(folder.name) / "root", Path(folder.name) / "clone"
        flows = self.root / ".github" / "workflows"
        flows.mkdir(parents=True)
        (self.root / "horizon").mkdir()
        self.flow, self.projects = flows / "a.yml", self.root / "projects.json"
        self.flow.write_bytes(f"env:\n  HORIZON: {OLD}\nwith:\n  repository: horizon-rust/horizon\n  ref: {OLD}\n"
                              f"other:\n  repository: someone/else\n  ref: {OLD}\n".encode())
        self.projects.write_bytes(f'"repo": "horizon-rust/horizon",\n    "sha": "{OLD}"\n'.encode())
        self.clone.mkdir()
        self.git("init", "-q")
        (self.clone / "code").write_bytes(b"old\n")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "x")
        self.commit = self.git("rev-parse", "HEAD")

    def git(self, *words: str) -> str:
        return subprocess.run(["git", "-C", str(self.clone), *words], check=True, capture_output=True, text=True).stdout.strip()

    def pin(self, *args: str) -> int:
        with mock.patch.object(pin, "ROOT", self.root), mock.patch.object(pin.pins, "__defaults__", (self.root,)), \
                mock.patch.object(sys, "argv", ["pin.py", *args]), contextlib.redirect_stdout(io.StringIO()):
            return pin.main()

    def patches(self, *lines: str) -> None:
        for name, line in zip(pin.PATCHES, lines, strict=True):
            (self.root / "horizon" / name).write_bytes(PATCH.format(line).encode())

    def test_moves_every_place_and_nothing_else(self) -> None:
        self.patches("old", "old")
        self.assertEqual(self.pin(str(self.clone), "--to", "HEAD"), 0)
        self.assertEqual(self.flow.read_text(encoding="utf-8").count(self.commit), 2)
        self.assertIn(f"someone/else\n  ref: {OLD}", self.flow.read_text(encoding="utf-8"))
        self.assertIn(self.commit, self.projects.read_text(encoding="utf-8"))
        self.assertEqual(self.pin(), 0)
        self.assertEqual(self.git("status", "--short"), "")

    def test_a_patch_that_does_not_apply_changes_nothing(self) -> None:
        self.patches("old", "older")
        before = self.flow.read_bytes(), self.projects.read_bytes()
        with self.assertRaisesRegex(SystemExit, "python-tests.diff does not apply"):
            self.pin(str(self.clone), "--to", "HEAD")
        self.assertEqual((self.flow.read_bytes(), self.projects.read_bytes()), before)

    def test_files_that_disagree_are_an_error(self) -> None:
        self.projects.write_text(self.projects.read_text(encoding="utf-8").replace(OLD, "1" * 40), encoding="utf-8")
        self.assertEqual(self.pin(), 1)


if __name__ == "__main__":
    unittest.main()
