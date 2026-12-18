import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "gate", Path(__file__).resolve().parents[1] / "ci" / "dev_b_gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.sha = gate.HEADS["755"]
        self.pr = dict(state="open", draft=False, user=dict(login="author"),
                       head=dict(sha=self.sha, repo=dict(full_name=gate.REPO)))
        self.review = dict(id=1, state="APPROVED", commit_id=self.sha,
                           user=dict(login="reviewer", type="User"))
        self.runs = [dict(name=n, conclusion="success", head_sha=self.sha,
                          app=dict(slug="github-actions")) for n in gate.CHECKS]

    def run_gate(self):
        with patch.object(gate, "api", side_effect=[
            self.pr, [self.review], {"permission": "admin"},
            dict(total_count=len(self.runs), check_runs=self.runs)
        ]):
            return gate.verify("755", self.sha)

    def test_valid(self):
        self.assertEqual(self.run_gate(), [1])

    def test_changed(self):
        self.pr["head"]["sha"] = "a" * 40
        self.assertRaises(ValueError, self.run_gate)

    def test_revoked(self):
        self.review["state"] = "DISMISSED"
        self.assertRaises(ValueError, self.run_gate)

    def test_old(self):
        self.review["commit_id"] = "a" * 40
        self.assertRaises(ValueError, self.run_gate)

    def test_self(self):
        self.review["user"]["login"] = "author"
        self.assertRaises(ValueError, self.run_gate)

    def test_missing(self):
        self.runs.pop()
        self.assertRaises(ValueError, self.run_gate)

    def test_pending(self):
        self.runs[0]["conclusion"] = None
        self.assertRaises(ValueError, self.run_gate)

    def test_receipt(self):
        receipt = dict(binding={"run": "2"}, phase="release", ok=True)
        self.assertRaises(ValueError, gate.validate, receipt, {"run": "1"}, "release")

    def test_rerun(self):
        env = dict(GITHUB_REPOSITORY=gate.REPO, GITHUB_REF="refs/heads/main",
                   GITHUB_RUN_ATTEMPT="2", GITHUB_EVENT_NAME="workflow_dispatch")
        self.assertRaises(ValueError, gate.request, env)
