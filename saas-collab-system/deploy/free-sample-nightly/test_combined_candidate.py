import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import combined_candidate as c


class Combined(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runner = self.root / "source"
        self.result = self.root / "result"
        self.runner.write_bytes(b"step=0\n")
        hashes = [hashlib.sha256(f"step={i}\n".encode()).hexdigest() for i in range(3)]
        for n in (1, 2):
            (self.root / str(n)).write_bytes((
                "--- a/runner.py\n+++ b/runner.py\n@@ -1 +1 @@\n"
                f"-step={n-1}\n+step={n}\n").encode())
        patches = patch.multiple(c, HERE=self.root, BASE=hashes[0],
                                 MODULES={"source": hashes[0]}, STEPS=[("1", hashes[1]), ("2", hashes[2])])
        patches.start()
        self.addCleanup(patches.stop)

    def test_round_trip_and_no_overwrite(self):
        c.prepare(self.runner, self.root, self.result)
        self.assertEqual(self.result.read_bytes(), b"step=2\n")
        self.assertEqual(self.runner.read_bytes(), b"step=0\n")
        with self.assertRaises(FileExistsError):
            c.prepare(self.runner, self.root, self.result)

    def test_missing_module_or_wrong_hash(self):
        with self.assertRaises(FileNotFoundError):
            c.prepare(self.runner, self.root / "missing", self.result)
        with patch.object(c, "STEPS", [("1", "0" * 64)]), self.assertRaises(ValueError):
            c.prepare(self.runner, self.root, self.result)
        self.assertFalse(self.result.exists())
