import hashlib
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_run as v


def archive(data, name="reviewed-delta.json"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, data)
    raw = buf.getvalue()
    return raw, "sha256:" + hashlib.sha256(raw).hexdigest()


class Run(unittest.TestCase):
    def setUp(self):
        self.source = dict(author="2422808586-coder", review=123, files={"x": {}})
        self.raw, digest = archive(json.dumps(self.source, sort_keys=True))
        repo = dict(full_name=v.delta.REPO)
        self.info = dict(workflow_id=6, id=7, path=v.WORKFLOW, event="workflow_dispatch",
                         head_branch="main", head_sha="1"*40, repository=repo, head_repository=repo,
                         status="completed", conclusion="success", run_attempt=1,
                         actor=dict(login="torreydy-doo"))
        self.item = dict(name="reviewed-delta-7", expired=False, workflow_run=dict(id=7),
                         size_in_bytes=len(self.raw), id=8, digest=digest)
        self.api = [dict(object=dict(sha="1"*40)), dict(path=v.WORKFLOW, state="active", id=6),
                    self.info, dict(total_count=1, artifacts=[self.item])]

    def check(self, role="B", second=None):
        with patch.object(v.delta, "api", side_effect=self.api + (second or self.api)), patch.object(
                v.subprocess, "check_output", return_value=self.raw), patch.object(
                v.delta, "package", return_value=self.source):
            return v.verify("7", role, "767", "2"*40)

    def test_matching(self):
        self.assertEqual(self.check()["status"], "SOURCE_VERIFIED_NOT_DEPLOYED")

    def test_scope(self):
        with self.assertRaisesRegex(ValueError, "PR owner"):
            self.check("A")

    def test_metadata(self):
        for obj, key, value in [(self.info,"head_branch","dev"),(self.info,"run_attempt",2),
                                (self.info,"conclusion","failure"),(self.info,"workflow_id",99),
                                (self.item,"expired",True),(self.item,"digest","wrong"),
                                (self.api[-1],"total_count",2),(self.info,"actor",dict(login="unknown"))]:
            with patch.dict(obj,{key:value}), self.assertRaises(ValueError):
                self.check()

    def test_substitution(self):
        self.source["review"] += 1
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            self.check()

    def test_drift(self):
        new = dict(self.api[-1], artifacts=[dict(self.item,id=9)])
        with self.assertRaisesRegex(ValueError, "run drift"):
            self.check(second=self.api[:-1]+[new])

    def test_layout(self):
        with self.assertRaisesRegex(ValueError, "layout"):
            v.unpack(*archive("{}", "../reviewed-delta.json"))


if __name__ == "__main__":
    unittest.main()
