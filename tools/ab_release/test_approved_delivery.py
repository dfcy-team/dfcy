import sys
import time
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import approved_delivery as delivery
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
