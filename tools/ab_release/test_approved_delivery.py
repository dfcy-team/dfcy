import hmac
import json
import sys
import time
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import approved_delivery as delivery
import ci_delivery as ci
import delta


class Delivery(unittest.TestCase):
    def setUp(self):
        self.head = "a" * 40
        self.base = "b" * 40
        repo = dict(full_name=delta.REPO)
        self.review = dict(user=dict(login="torreydy-doo"), id=5, state="APPROVED", commit_id=self.head)
        self.pr = dict(number=12, user=dict(login="developer"), state="open", draft=False,
                       mergeable=True, auto_merge=None, head=dict(repo=repo, sha=self.head),
                       base=dict(repo=repo, ref="main", sha=self.base))
        self.checks = [dict(name=n, status="completed", conclusion="success", head_sha=self.head,
                            app=dict(slug="github-actions")) for n in delta.CHECKS]
        self.api = {
            "pulls/12": self.pr,
            "git/ref/heads/main": dict(object=dict(sha=self.base)),
            f"compare/{self.base}...{self.head}?per_page=1": dict(status="ahead"),
            "pulls/12/reviews?per_page=100": [self.review],
            f"commits/{self.head}/check-runs?per_page=100": dict(total_count=len(self.checks), check_runs=self.checks),
            f"commits/{self.head}/status": dict(total_count=0),
        }
        self.host = Mock()
        self.host.ready.return_value = self.host.authorize_auto_delivery.return_value = True
        self.seal = dict(self.snapshot(), role="B", verdict="CHECKED_NOT_DEPLOYED", publish=True,
                         issued_at=int(time.time())-30, expires_at=int(time.time())+600,
                         generation="c"*32, artifact="1"*64, before="2"*64, after="3"*64, recovery="4"*64)
        self.host.read_verified_seal.return_value = self.seal
        self.host.verify_and_prepare.return_value = self.seal.copy()
        self.bound = delivery.BoundHost(self.host, self.seal, lambda *_: self.snapshot())

    def snapshot(self):
        return delivery.github_snapshot(12, self.head, self.api.__getitem__)

    def test_valid(self):
        self.assertTrue(self.bound.ready("deploy", self.seal))

    def test_self_approval(self):
        self.pr["user"]["login"] = "torreydy-doo"
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_stale_approval(self):
        self.review["commit_id"] = self.base
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_replaced_review(self):
        self.review["id"] = 9
        with self.assertRaises(ValueError):
            self.bound.ready("deploy", self.seal)

    def test_missing_check(self):
        self.checks.pop()
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_expired(self):
        self.seal["expires_at"] = time.time()-1
        with self.assertRaises(ValueError):
            self.bound.ready("deploy", self.seal)

    def test_drift(self):
        self.seal["artifact"] = "9"*64
        with self.assertRaises(ValueError):
            self.bound.verify_and_prepare("B", 12, self.head, self.seal["generation"])

    def test_denied(self):
        self.host.authorize_auto_delivery.return_value = False
        with self.assertRaises(ValueError):
            self.bound.ready("deploy", self.seal)

    def test_no_dispatch_on_status_or_wrong_role(self):
        tx = Mock(ROLES={999: "B"})
        with patch.dict(sys.modules, transaction=tx):
            for key, value in (("role", "A"), ("publish", False), ("verdict", "GITHUB_ONLY")):
                with patch.dict(self.seal, {key: value}), self.assertRaises(ValueError):
                    delivery.on_sealed(999, 12, self.host)
        tx.execute.assert_not_called()

    def setup_ci(self):
        self.pr.update(mergeable_state="clean", changed_files=1)
        self.api["pulls/12/reviews?per_page=100"] = []
        self.files = [dict(filename="saas-collab-system/backend/apps/influencers/views.py",
                           status="modified")]
        self.api["pulls/12/files?per_page=100"] = self.files
        for i, (workflow_id, path) in enumerate(ci.WORKFLOWS.items()):
            run = dict(id=100+i, workflow_id=workflow_id, event="pull_request", run_attempt=1,
                       head_sha=self.head, path=path, repository=self.pr["base"]["repo"],
                       head_repository=self.pr["head"]["repo"], check_suite_id=i+10,
                       pull_requests=[self.pr], status="completed", conclusion="success")
            self.api[f"actions/runs/{100+i}"] = run
        for i, check in enumerate(self.checks):
            check.update(id=i+1, check_suite=dict(id=10+i%2),
                         details_url=f"https://github.com/{delta.REPO}/actions/runs/{100+i%2}/job/{i+1}")
        self.seal.update(mode="ci", review=None, ci_runs=[100,101], policy_digest="d"*64)
        self.host.verify_and_prepare.return_value = self.seal.copy()
        self.grant = dict(self.seal, verdict="AUTO_APPROVED", repo=delta.REPO,
                          risk="ordinary", held=False)
        self.host.read_verified_ci_authorization.return_value = self.grant
        self.host.authorize_ci_request.return_value = True
        self.host.workflow_run_key.return_value = b"test-only" * 5
        self.event = dict(repository=self.pr["head"]["repo"], action="completed",
                          workflow_run=self.api["actions/runs/100"])
        self.enterContext(patch.object(delta, "api", side_effect=self.api.__getitem__))

    def event_callback(self, *, bad_signature=False):
        body = json.dumps(self.event).encode()
        key = b"other" if bad_signature else self.host.workflow_run_key.return_value
        sig = "sha256=" + hmac.digest(key, body, "sha256").hex()
        return ci.on_workflow_run(999, body, sig, self.host)

    def test_only_queue_on_new_ci(self):
        self.setup_ci()
        self.host.read_verified_seal.return_value = None
        self.host.enqueue_ci_once.side_effect = ["QUEUED", "DUPLICATE", "HELD"]
        with patch.dict(sys.modules, transaction=Mock(ROLES={999:"B"})) as modules:
            for status in ("QUEUED", "DUPLICATE", "HELD"):
                self.assertEqual(self.event_callback(), dict(pr=12, verdict=status, publish=False))
            modules["transaction"].execute.assert_not_called()
        self.host.switch.assert_not_called()

    def test_bad_event(self):
        self.setup_ci()
        with self.assertRaisesRegex(ValueError, "signature"):
            self.event_callback(bad_signature=True)
        for key, new in (("run_attempt",2),("head_repository",dict(full_name="external/repo")),
                         ("path",".github/workflows/untrusted.yml"),("head_sha","f"*40)):
            with patch.dict(self.event["workflow_run"], {key:new}), self.assertRaises(ValueError):
                self.event_callback()
        self.host.read_verified_seal.assert_not_called()

    def test_ci_policy_is_explicit(self):
        self.setup_ci()
        with self.assertRaisesRegex(ValueError, "independent approval"):
            self.snapshot()
        with patch.dict(sys.modules, transaction=Mock(ROLES={999:"B"})) as modules:
            for key, value in (("held",True),("risk","config"),("policy_digest","a"*64),
                               ("generation","b"*32),("expires_at",0),("verdict","REVIEW_ONLY"),
                               ("artifact","0"*64), ("ci_runs",[91,92])):
                with patch.dict(self.grant,{key:value}), self.assertRaises(ValueError):
                    self.event_callback()
            with patch.dict(self.seal,verdict="HOLD_NO_RETRY",publish=False), self.assertRaises(ValueError):
                self.event_callback()
            modules["transaction"].execute.assert_not_called()
        self.host.enqueue_ci_once.assert_not_called()

    def test_special_cases_not_auto_admitted(self):
        self.setup_ci()
        self.host.read_verified_seal.return_value = None
        with patch.dict(sys.modules, transaction=Mock(ROLES={999:"B"})):
            for path in ("deploy/jobs/timer.conf", "backend/apps/permissions/surface.json",
                         "backend/apps/influencers/migrations/0001.py", "backend/apps/finance/views.py",
                         "backend/tests/test_example.py", "frontend/src/views/influencers/BdConfig.vue"):
                with patch.dict(self.files[0],filename="saas-collab-system/"+path), self.assertRaises(ValueError):
                    self.event_callback()
            for record, key, val in ((self.pr,"mergeable_state","blocked"),
                                     (self.pr,"changed_files",2), (self.checks[0],"conclusion","failure"),
                                     (self.checks[0],"check_suite",dict(id=123))):
                with patch.dict(record,{key:val}), self.assertRaises(ValueError):
                    self.event_callback()
            self.api["pulls/12/reviews?per_page=100"] = [dict(self.review,state="CHANGES_REQUESTED")]
            with self.assertRaisesRegex(ValueError, "changes requested"):
                self.event_callback()
        self.host.enqueue_ci_once.assert_not_called()

    def test_stale_head_and_wrong_identity(self):
        self.setup_ci()
        self.host.read_verified_seal.return_value = None
        with patch.dict(sys.modules, transaction=Mock(ROLES={999:"B"})):
            self.host.authorize_ci_request.return_value = False
            with self.assertRaisesRegex(ValueError, "identity not authorized"):
                self.event_callback()
            self.host.authorize_ci_request.return_value = True
            changed = dict(self.pr, head=dict(self.pr["head"], sha="d"*40))
            pulls = iter([self.pr, changed])
            delta.api.side_effect = lambda key: next(pulls) if key=="pulls/12" else self.api[key]
            with self.assertRaisesRegex(ValueError, "PR changed"):
                self.event_callback()
        self.host.enqueue_ci_once.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith("linux"), "production transaction uses Linux locks")
    def test_webhook_under_lock(self):
        import os
        import tempfile
        import transaction as tx
        self.setup_ci()
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "lock"
            lock.touch(mode=0o600)
            self.host.fingerprint.side_effect = [self.seal["before"], self.seal["after"]]
            self.host.switch.return_value = self.host.healthy.return_value = True
            with patch.multiple(tx, STATE=Path(tmp), LOCK=lock, OWNER=os.getuid()):
                self.host.read_verified_ci_authorization.side_effect = [self.grant,dict(self.grant,held=True)]
                with self.assertRaisesRegex(ValueError, "authorization denied"):
                    self.event_callback()
                self.host.switch.assert_not_called()
                self.host.read_verified_ci_authorization.side_effect = None
                self.assertEqual(self.event_callback()["action"],"deploy")
                self.event["workflow_run"] = self.api["actions/runs/101"]
                with self.assertRaises(ValueError):
                    self.event_callback()
                self.host.switch.assert_called_once()

    @unittest.skipUnless(sys.platform.startswith("linux"), "production transaction uses Linux locks")
    def test_real_ledger_replay(self):
        import os
        import tempfile
        import transaction as tx
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "lock"
            lock.touch(mode=0o600)
            self.host.fingerprint.side_effect = [self.seal["before"], self.seal["after"]]
            self.host.switch.return_value = self.host.healthy.return_value = True
            with patch.multiple(tx, STATE=Path(tmp), LOCK=lock, OWNER=os.getuid()), patch.object(
                    delivery, "github_snapshot", new=partial(delivery.github_snapshot, read=self.api.__getitem__)):
                self.assertEqual(delivery.on_sealed(999, 12, self.host)["action"], "deploy")
                with self.assertRaises(ValueError):
                    delivery.on_sealed(999, 12, self.host)
                self.host.switch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
