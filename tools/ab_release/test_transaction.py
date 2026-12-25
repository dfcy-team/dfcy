import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transaction as tx


class Transaction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tx.STATE = Path(tmp.name)
        tx.OWNER = os.getuid()
        tx.LOCK = tx.STATE / "deploy.lock"
        tx.LOCK.touch(mode=0o600)
        self.plan = dict(role="B", pr=12, head="a"*40, generation="b"*32,
                         before="1"*64, after="2"*64, artifact="3"*64, recovery="4"*64)
        self.host = Mock()
        self.host.verify_and_prepare.return_value = self.plan
        self.host.ready.return_value = self.host.healthy.return_value = True
        self.host.fingerprint.return_value = self.plan["before"]

        def switch(action, plan):
            self.host.fingerprint.return_value = plan["after" if action == "deploy" else "before"]
            return True
        self.host.switch.side_effect = switch

    def call(self, action="deploy", uid=999, gen="b"*32):
        return tx.execute(uid, action + " 12 " + "a"*40 + " " + gen, self.host)

    def test_exact_rollback(self):
        self.assertEqual(self.call()["live"], "2"*64)
        for action, uid, gen in [("deploy",999,"b"),("rollback",996,"b"),("rollback",999,"c")]:
            with self.assertRaises(ValueError):
                self.call(action, uid, gen*32)
        self.assertEqual(self.call("rollback")["live"], "1"*64)
        with self.assertRaises(ValueError):
            self.call("rollback")
        self.assertEqual(self.host.switch.call_count, 2)

    def test_role_a(self):
        self.plan["role"] = "A"
        self.assertEqual(self.call(uid=996)["role"], "A")
        with self.assertRaises(ValueError):
            self.call("rollback", uid=999)
        self.assertEqual(self.call("rollback", uid=996)["live"], "1"*64)

    def test_drift(self):
        self.host.fingerprint.return_value = "5"*64
        with self.assertRaises(ValueError):
            self.call()
        self.host.switch.assert_not_called()

    def test_busy(self):
        with tx.LOCK.open() as lock:
            tx.fcntl.flock(lock, tx.fcntl.LOCK_SH)
            with self.assertRaises(BlockingIOError):
                self.call()
        self.host.verify_and_prepare.assert_not_called()

    def test_unready(self):
        self.host.ready.return_value = False
        with self.assertRaises(ValueError):
            self.call()
        self.host.switch.assert_not_called()

    def test_unknown(self):
        self.host.switch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.call()
        with self.assertRaises(ValueError):
            self.call(gen="c"*32)
        self.host.switch.assert_called_once()

    def test_health(self):
        self.host.healthy.return_value = False
        with self.assertRaises(ValueError):
            self.call()
        with self.assertRaises(ValueError):
            self.call("rollback")
        self.host.switch.assert_called_once()

    def test_stale_rollback(self):
        self.call()
        self.host.fingerprint.return_value = "6"*64
        with self.assertRaises(ValueError):
            self.call("rollback")
        self.host.switch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
