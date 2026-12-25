import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from candidate import prepare, git


class CandidateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        git("init", "-q")
        git("config", "user.email", "local@example.invalid")
        git("config", "user.name", "Fixture")
        self.base = self.change("base")
        self.first = self.change("first")
        git("checkout", "-q", "--detach", self.base)
        self.second = self.change("second")

    def change(self, value):
        Path("sample").write_bytes(value.encode())
        git("add", "sample")
        git("commit", "-qm", "test")
        return git("rev-parse", "HEAD").decode().strip()

    def test_reverse_and_isolation(self):
        result = prepare(self.base, [("123", self.first)], Path("out"))
        self.assertEqual(result["reverse_tree"], git("rev-parse", self.base + "^{tree}").decode().strip())
        self.assertEqual(result["candidate_tree"], git("rev-parse", self.first + "^{tree}").decode().strip())
        self.assertEqual(git("diff", "--cached"), b"")
        self.assertEqual(Path("sample").read_bytes(), b"second")

    def test_conflicting_changes_do_not_publish_partial_output(self):
        with self.assertRaises(subprocess.CalledProcessError):
            prepare(self.base, [("1", self.first), ("2", self.second)], Path("out"))
        self.assertFalse(Path("out").exists())
