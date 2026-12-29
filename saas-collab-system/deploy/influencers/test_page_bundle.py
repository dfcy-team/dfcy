import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from page_bundle import bundle


class PageBundle(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / ".vite").mkdir()
        (self.root / "assets").mkdir()
        for name in ("page.js", "base.js", "base.css"):
            (self.root / "assets" / name).write_bytes(b"test")
        self.out = self.root / "result.zip"
        self.page = "src/views/influencers/SampleFulfillmentList.vue"
        self.manifest = {
            self.page: dict(file="assets/page.js", imports=["index.html"], dynamicImports=["base"]),
            "base": dict(file="assets/base.js", imports=[self.page], css=["assets/base.css"]),
            "index.html": dict(file="assets/app.js", isEntry=True, dynamicImports=["other"]),
        }

    def run_bundle(self):
        (self.root / ".vite/manifest.json").write_text(json.dumps(self.manifest))
        return bundle(self.root, ["sample"], self.out)

    def test_cycle_css_and_shared_boundary(self):
        result = self.run_bundle()
        self.assertEqual(result["shared_entries"], {"index.html": "assets/app.js"})
        with ZipFile(self.out) as archive:
            self.assertEqual(set(archive.namelist()), {"assets/page.js", "assets/base.js", "assets/base.css", "review.json"})
        with self.assertRaises(FileExistsError):
            self.run_bundle()

    def test_missing_and_escape(self):
        for path in ("../secret", "assets/not-found.js", "assets/../secret"):
            self.manifest["base"]["file"] = path
            with self.assertRaises((ValueError, FileNotFoundError)):
                self.run_bundle()
            self.assertFalse(self.out.exists())
