import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import prepare_outreach_0064 as entry


class TestOfflineRelease(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.out = self.root / "candidate"
        self.core = self.root / "outreach_core.py"
        self.core.write_bytes(b"# existing hotfix\ndef daily_applications(task):\n    return None\n\nKEEP = True\n")
        for name in ("runner.py", "refresh_outreach_applications.py"):
            (self.root / name).write_bytes(b"# old " + name.encode())
        hashes = {k: entry.digest((self.root / k).read_bytes()) for k in entry.BASE}
        base = patch.dict(entry.BASE, hashes)
        base.start()
        self.addCleanup(base.stop)

    def test_preserve_surrounding_code_and_never_replace_output(self):
        manifest = entry.prepare(self.core, self.root, self.out)
        self.assertEqual(len(manifest["outputs"]), 2)
        core = (self.out / "backend/apps/influencers/outreach_core.py").read_bytes()
        self.assertTrue(core.startswith(b"# existing hotfix\n"))
        self.assertTrue(core.endswith(b"\nKEEP = True\n"))
        self.assertIn(b"awaiting_final", core)
        self.assertEqual((self.root / "runner.py").read_bytes(), b"# old runner.py")
        with self.assertRaises(FileExistsError):
            entry.prepare(self.core, self.root, self.out)

    def test_any_drift_blocks_output(self):
        for name in entry.BASE:
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            with self.assertRaisesRegex(ValueError, "baseline drift"):
                entry.prepare(self.core, self.root, self.out)
            self.assertFalse(self.out.exists())
            path.write_bytes(original)
