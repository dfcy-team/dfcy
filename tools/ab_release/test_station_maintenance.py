import io
import hmac
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import station_maintenance as sm
import station_queue as sq


TICKET = "1" * 32
ROLE = "B"
AUTHOR = next(name for name, role in sm.delta.OWNERS.items() if role == ROLE)
OLD = {"commit": "1" * 40, "tree": "2" * 40}
NEW = {"commit": "3" * 40, "tree": "4" * 40}
HEAD = "a" * 40
SOURCE = dict(pr=12, base=NEW["commit"], head=HEAD, author=AUTHOR, ci_runs=[1, 2], review=None)


class Bundle(unittest.TestCase):
    def test_real_objects_isolated(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=d).decode().strip()
            git("init", "-q", "--initial-branch=main")
            def commit(value):
                Path(d, "a").write_text(value)
                git("add", "a")
                git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "-c", "commit.gpgsign=false", "commit", "-qm", value)
                return git("rev-parse", "HEAD")
            a = commit("one")
            b = commit("two")
            ref = "refs/remotes/origin/main"
            git("update-ref", ref, b)
            git("bundle", "create", "candidate", ref, "^" + a)
            data = Path(d, "candidate").read_bytes()
            objects = Path(d, ".git/objects")
            original = git("show-ref")
            plan = sm.inspect_bundle(objects, data, a, b)
            self.assertEqual(plan["files"], ["a"])
            self.assertEqual(plan["after_tree"], git("rev-parse", "HEAD^{tree}"))
            with self.assertRaises(ValueError):
                sm.inspect_bundle(objects, data, b, a)
            with self.assertRaises(subprocess.CalledProcessError):
                sm.inspect_bundle(objects, b"bad bundle", a, b)
            self.assertEqual(git("show-ref"), original)


class Historical(unittest.TestCase):
    def setUp(self):
        self.receipt = dict(role=ROLE, run="45", publish=False, verdict="HOLD_NO_RETRY",
                            result=dict(action="REFRESH_STATION_NO_RETRY", kind="MainBindingConflict",
                                        reason="MAIN_RELEASE_INPUTS_CHANGED"))
        repo = dict(full_name=sm.delta.REPO)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("reviewed-delta.json", json.dumps(dict(schema=2, repo=sm.delta.REPO,
                       author=AUTHOR, run="45", head=HEAD, pr=12, base=OLD["commit"])))
        self.raw = archive.getvalue()
        self.item = dict(name="reviewed-delta-45", expired=False, workflow_run={"id": 45},
                         size_in_bytes=len(self.raw), id=22, digest="sha256:" + sm.digest(self.raw))
        self.info = dict(workflow_id=76, path=sm.WORKFLOW, repository=repo, head_repository=repo,
                         id=45, run_attempt=1, head_branch="main", event="workflow_dispatch",
                         status="completed", conclusion="success", actor={"login": AUTHOR}, head_sha=OLD["commit"])
        self.api = {"actions/workflows/ab-reviewed-delta.yml": dict(id=76, state="active", path=sm.WORKFLOW),
                    "actions/runs/45": self.info, "actions/runs/45/artifacts": dict(total_count=1, artifacts=[self.item]),
                    "pulls/12": dict(number=12, user={"login": AUTHOR}, head=dict(repo=repo, sha=HEAD),
                                     base=dict(repo=repo, ref="main", sha=OLD["commit"])),
                    "git/ref/heads/main": {"object": {"sha": NEW["commit"]}}}
        self.evidence = sm.inspect_hold(self.receipt, ROLE, self.api.__getitem__, lambda _: self.raw)
        self.host = Mock()
        self.host.production_lock.return_value = nullcontext()
        self.host.read_verified_maintenance_ticket.return_value = dict(
            action="reconcile-no-effect", repo=sm.delta.REPO, role=ROLE, id=TICKET, run="45",
            station=NEW, evidence=sm.binding(self.evidence))
        self.host.original_result.return_value = self.receipt
        self.host.read_github.side_effect = self.api.__getitem__
        self.host.download_archive.return_value = self.raw
        self.host.active_version.return_value = NEW
        self.host.main_sha.return_value = NEW["commit"]
        self.host.healthy.return_value = True
        self.host.confirm_no_effect.return_value = True
        self.host.append_recheck_once.return_value = True

    def ledger(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with self.assertRaises(sqlite3.OperationalError):
            sq.install_rechecks(db)
        db.execute("CREATE TABLE queue(role,run,status,result)")
        db.execute("CREATE TABLE claims(ticket)")
        db.execute("INSERT INTO queue VALUES(?,?,?,?)",
                   (ROLE, "45", "HOLD_NO_RETRY", json.dumps(self.receipt["result"]).encode()))
        db.commit()
        sq.install_rechecks(db)
        def claim(conn, peer, ticket, evidence, live):
            self.assertIs(conn, db)
            self.assertTrue(db.in_transaction)
            conn.execute("INSERT INTO claims VALUES(?)", (ticket,))
            return True
        self.host.claim_recheck_in_transaction.side_effect = claim
        return db, sq.RecheckStation(db, self.host)

    def test_single_recheck_not_deploy_and_rollback_duplicate_claim(self):
        db, adapter = self.ledger()
        original = db.execute("SELECT * FROM queue").fetchall()
        self.assertIs(adapter.request(1, TICKET)["publish"], False)
        other = "2" * 32
        self.host.read_verified_maintenance_ticket.return_value["id"] = other
        with self.assertRaises(sqlite3.IntegrityError):
            adapter.request(1, other)
        self.assertEqual(db.execute("SELECT * FROM queue").fetchall(), original)
        self.assertEqual(db.execute("SELECT * FROM claims").fetchall(), [(TICKET,)])
        self.assertEqual(db.execute("SELECT pr,head,base,state FROM preflight_requests").fetchall(),
                         [(12, self.evidence["current_head"], NEW["commit"], "NEEDS_NEW_PREFLIGHT")])

    def test_recheck_rejects_changed_ledger_or_busy_station(self):
        for sql in ("UPDATE queue SET status='PUBLISHED'", "UPDATE queue SET status='UNKNOWN'",
                    "UPDATE queue SET result='{}'", "INSERT INTO queue VALUES('A','80','RUNNING',NULL)"):
            with self.subTest(sql=sql):
                db, adapter = self.ledger()
                db.execute(sql)
                db.commit()
                with self.assertRaises(ValueError):
                    adapter.request(1, TICKET)
                self.assertEqual(db.execute("SELECT * FROM preflight_requests").fetchall(), [])
        self.host.claim_recheck_in_transaction.assert_not_called()

    def test_recheck_rejects_unconfirmed_claim(self):
        db, adapter = self.ledger()
        self.host.claim_recheck_in_transaction.side_effect = None
        for result in (False, None, "PUBLISHED", "UNKNOWN"):
            self.host.claim_recheck_in_transaction.return_value = result
            with self.assertRaises(ValueError):
                adapter.request(1, TICKET)
        self.assertEqual(db.execute("SELECT * FROM preflight_requests").fetchall(), [])

    def test_stale_source_never_reissued(self):
        self.assertNotEqual(self.evidence["current_base"], self.evidence["pr_base"])
        result = sm.reconcile(1, TICKET, self.host)
        self.assertIs(result["publish"], False)
        self.assertEqual(result["verdict"], "NEEDS_NEW_PREFLIGHT")
        self.assertEqual(self.receipt["verdict"], "HOLD_NO_RETRY")

    def test_reject_changed_receipt_run_or_artifact(self):
        for obj, field, bad in [(self.item, "digest", "sha256:bad"), (self.info, "run_attempt", 2),
                                (self.receipt, "publish", True), (self.item, "expired", True),
                                (self.info, "head_sha", NEW["commit"]), (self.receipt, "role", "A")]:
            with self.subTest(field=field), patch.dict(obj, {field: bad}), self.assertRaises(ValueError):
                sm.reconcile(1, TICKET, self.host)
        self.host.append_recheck_once.assert_not_called()

    def test_reject_unknown_effect(self):
        self.host.confirm_no_effect.return_value = None
        with self.assertRaises(ValueError):
            sm.reconcile(1, TICKET, self.host)
        self.host.append_recheck_once.assert_not_called()


class Refresh(unittest.TestCase):
    def setUp(self):
        self.host = h = Mock()
        h.production_lock.return_value = nullcontext()
        plan = {"before": OLD["commit"], "after": NEW["commit"],
                "before_tree": OLD["tree"], "after_tree": NEW["tree"]}
        mock = patch.object(sm, "inspect_bundle", return_value=plan)
        mock.start()
        self.addCleanup(mock.stop)
        h.active_version.side_effect = [OLD, OLD, NEW, NEW]
        h.main_sha.return_value = NEW["commit"]
        h.read_verified_maintenance_ticket.return_value = dict(
            id=TICKET, repo=sm.delta.REPO, action="station-refresh", before=OLD["commit"],
            after=NEW["commit"], plan=sm.binding(plan), candidate="e" * 64)
        h.capture_verified_recovery.return_value = "d" * 64
        h.prepare_verified_station.return_value = "e" * 64
        h.authorize_refresh.return_value = h.claim_once.return_value = True
        h.activate_if_current.return_value = h.healthy.return_value = True
        h.record_result.side_effect = lambda ticket, state, plan: state

    def test_update(self):
        self.assertEqual(sm.maintain(1, TICKET, self.host), "UPDATED")
        self.host.activate_if_current.assert_called_once_with(OLD, "e" * 64)

    def test_restore_on_health_failure(self):
        self.host.active_version.side_effect = [OLD, OLD, NEW, OLD]
        self.host.healthy.side_effect = [False, True]
        self.host.restore_if_current.return_value = True
        self.assertEqual(sm.maintain(1, TICKET, self.host), "RESTORED")
        self.host.restore_if_current.assert_called_once_with(NEW, "d" * 64)

    def test_ambiguous_activation_does_not_retry(self):
        self.host.activate_if_current.return_value = None
        with self.assertRaises(ValueError):
            sm.maintain(1, TICKET, self.host)
        self.host.activate_if_current.assert_called_once()
        self.host.record_result.assert_not_called()
        self.host.restore_if_current.assert_not_called()

    def test_reject_denied_expired_duplicate_changed(self):
        for key, value in [("authorize_refresh", False), ("claim_once", False),
                           ("prepare_verified_station", "b" * 64), ("main_sha", "f" * 40)]:
            with self.subTest(key=key), patch.object(self.host, key, return_value=value), self.assertRaises(ValueError):
                self.host.active_version.side_effect = [OLD, OLD]
                sm.maintain(1, TICKET, self.host)
        self.host.activate_if_current.assert_not_called()


class Queue(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        sq.install(self.db)
        self.host = h = Mock()
        h.admission_in_transaction.return_value = "CLEAR"
        h.authorize_ci_request.return_value = True
        h.prepare_and_seal_once.return_value = TICKET
        h.read_verified_seal.return_value = dict(SOURCE, mode="ci", generation=TICKET, after="a" * 64)
        self.q = sq.Inbox(self.db, h)
        self.delivery = Mock(return_value=dict(action="deploy", role=ROLE, pr=12, head=HEAD,
                                              generation=TICKET, live="a" * 64))
        modules = patch.dict(sys.modules, {"approved_delivery": types.SimpleNamespace(on_sealed=self.delivery),
                                           "transaction": types.SimpleNamespace(ROLES={1: ROLE, 2: "A"})})
        modules.start()
        self.addCleanup(modules.stop)

    def test_once(self):
        self.assertEqual(self.q.enqueue_ci_once(ROLE, SOURCE), "QUEUED")
        self.assertEqual(self.q.enqueue_ci_once(ROLE, SOURCE), "DUPLICATE")
        self.assertEqual(self.q.process(2, 12), "NOT_QUEUED")
        self.assertEqual(self.q.process(1, 12), "DEPLOYED")
        self.assertEqual(self.q.process(1, 12), "NOT_QUEUED")
        self.delivery.assert_called_once()

    def test_unresolved_or_disabled(self):
        for status in ("HOLD_NO_RETRY", "PENDING", None):
            self.host.admission_in_transaction.return_value = status
            self.assertEqual(self.q.enqueue_ci_once(ROLE, SOURCE), "HELD")
        self.host.admission_in_transaction.return_value = "CLEAR"
        self.host.authorize_ci_request.return_value = False
        self.assertEqual(self.q.enqueue_ci_once(ROLE, SOURCE), "NOT_ENABLED")

    def test_held_between_enqueue_and_worker(self):
        self.q.enqueue_ci_once(ROLE, SOURCE)
        self.host.admission_in_transaction.return_value = "HOLD_NO_RETRY"
        self.assertEqual(self.q.process(1, 12), "HELD")
        self.host.prepare_and_seal_once.assert_not_called()

    def test_unknown_never_replayed(self):
        self.q.enqueue_ci_once(ROLE, SOURCE)
        self.delivery.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.q.process(1, 12)
        self.assertEqual(self.q.process(1, 12), "NOT_QUEUED")
        self.assertEqual(self.q.enqueue_ci_once(ROLE, dict(SOURCE, base=OLD["commit"])), "HELD")
        self.assertEqual(self.db.execute("SELECT state FROM ci_inbox").fetchone()[0], "PENDING")

    def test_generation_changed(self):
        self.q.enqueue_ci_once(ROLE, SOURCE)
        self.host.read_verified_seal.return_value["generation"] = "a" * 32
        with self.assertRaises(ValueError):
            self.q.process(1, 12)
        self.delivery.assert_not_called()


@unittest.skipUnless(sys.platform == "linux" and Path(__file__).with_name("test_approved_delivery.py").exists(),
                     "requires the installed CI adapter and Linux transaction lock")
class Integration(unittest.TestCase):
    def setUp(self):
        from test_approved_delivery import Delivery
        import transaction

        case = Delivery()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.setup_ci()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lock = root / "test.lock"
        lock.touch(mode=0o600)
        self.enterContext(patch.multiple(transaction, STATE=root, LOCK=lock, OWNER=os.getuid()))
        db = sqlite3.connect(root / "inbox.db")
        self.addCleanup(db.close)
        sq.install(db)
        self.q = sq.Inbox(db, case.host)
        self.h = case.host
        self.h.read_verified_seal.return_value = None
        self.h.admission_in_transaction.return_value = "CLEAR"
        self.h.fingerprint.return_value = case.seal["before"]
        self.h.healthy.return_value = True

        def prepare(*args):
            self.h.read_verified_seal.return_value = case.seal
            return case.seal["generation"]

        def switch(*args):
            self.h.fingerprint.return_value = case.seal["after"]
            return True

        self.h.prepare_and_seal_once.side_effect = prepare
        self.h.switch.side_effect = switch
        self.body = json.dumps(case.event).encode()
        self.sig = "sha256=" + hmac.digest(self.h.workflow_run_key.return_value, self.body, "sha256").hex()
        self.grant = case.grant

    def test_authenticated_event_to_transaction(self):
        for verdict in ("QUEUED", "DUPLICATE"):
            self.assertEqual(self.q.receive(999, self.body, self.sig)["verdict"], verdict)
        self.h.switch.assert_not_called()
        self.assertEqual(self.q.process(999, 12), "DEPLOYED")
        with self.assertRaises(ValueError):
            self.q.receive(999, self.body, self.sig)
        self.h.switch.assert_called_once()

    def test_hold_after_sealing(self):
        self.q.receive(999, self.body, self.sig)
        self.grant["held"] = True
        with self.assertRaises(ValueError):
            self.q.process(999, 12)
        self.h.switch.assert_not_called()
        self.assertEqual(self.q.process(999, 12), "NOT_QUEUED")


if __name__ == "__main__":
    unittest.main()
