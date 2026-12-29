"""Station-side, transactional inbox for ordinary CI events. No authentication by PR input."""
import json
from contextlib import contextmanager

from delta import REPO, require
from station_maintenance import binding, reconcile


class _Pinned:
    """A later generation for the same head must not be executed by an older queue item."""

    def __init__(self, station, seal):
        self.station = station
        self.expected = binding(seal)

    def read_verified_seal(self, role, pr):
        seal = self.station.read_verified_seal(role, pr)
        require(seal and binding(seal) == self.expected, "seal changed")
        return seal

    def __getattr__(self, key):
        return getattr(self.station, key)


@contextmanager
def write(db):
    require(not db.in_transaction, "dedicated connection required")
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def install(db):
    with write(db):
        db.execute("""CREATE TABLE IF NOT EXISTS ci_inbox(
            id TEXT PRIMARY KEY, repo TEXT NOT NULL, role TEXT NOT NULL, pr INTEGER NOT NULL,
            head TEXT NOT NULL, base TEXT NOT NULL, source TEXT NOT NULL, state TEXT NOT NULL,
            receipt TEXT, UNIQUE(repo, pr, head, base))""")


def install_rechecks(db):
    """Run only on the existing station ledger during approved maintenance."""
    with write(db):
        db.execute("SELECT role, run, status, result FROM queue LIMIT 0")
        db.execute("""CREATE TABLE IF NOT EXISTS preflight_requests(
            ticket TEXT PRIMARY KEY NOT NULL, role TEXT NOT NULL, run TEXT NOT NULL,
            pr INTEGER NOT NULL, head TEXT NOT NULL, base TEXT NOT NULL,
            evidence TEXT NOT NULL, receipt TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'NEEDS_NEW_PREFLIGHT',
            UNIQUE(role, run), UNIQUE(pr, head, base))""")


class RecheckStation:
    """Adapter for the authenticated station, not a client-controlled queue API."""

    def __init__(self, db, station):
        self.db = db
        self.station = station

    def __getattr__(self, key):
        return getattr(self.station, key)

    def request(self, peer_uid, ticket):
        return reconcile(peer_uid, ticket, self)

    def append_recheck_once(self, peer_uid, ticket, evidence, live):
        role, run = evidence["role"], evidence["run"]
        with write(self.db):
            rows = self.db.execute("SELECT status,result FROM queue WHERE role=? AND run=?",
                                   (role, run)).fetchall()
            require(len(rows) == 1 and rows[0][0] == "HOLD_NO_RETRY", "hold changed")
            receipt = dict(role=role, run=run, publish=False, verdict=rows[0][0],
                           result=json.loads(rows[0][1]))
            require(binding(receipt) == evidence["receipt"] and evidence["publish"] is False
                    and evidence["needs_rebuild"] is True, "receipt changed")
            require(not self.db.execute(
                "SELECT 1 FROM queue WHERE status IN ('RUNNING','QUEUED') LIMIT 1"
            ).fetchone(), "station busy")
            require(live == self.station.active_version()
                    and live["commit"] == evidence["current_base"] == self.station.main_sha(),
                    "station changed")
            # The trusted host consumes the grant in this transaction, never in a separate store.
            require(self.station.claim_recheck_in_transaction(
                self.db, peer_uid, ticket, evidence, live
            ) is True and self.db.in_transaction, "recheck not authorized or unresolved")
            self.db.execute("""INSERT INTO preflight_requests
                (ticket, role, run, pr, head, base, evidence, receipt)
                VALUES (?,?,?,?,?,?,?,?)""", (ticket, role, run, evidence["pr"],
                evidence["current_head"], evidence["current_base"], binding(evidence), binding(receipt)))
        return True


class Inbox:
    """Use the station's protected queue DB; do not create a parallel source of authority."""

    def __init__(self, db, station):
        self.db = db
        self.station = station

    def receive(self, peer_uid, body, signature):
        """Webhook handler has enqueue capability only, never a switch port."""
        from ci_delivery import on_workflow_run
        return on_workflow_run(peer_uid, body, signature, self)

    def read_verified_seal(self, role, pr):
        require(self.station.read_verified_seal(role, pr) is None, "already sealed; check receipt")
        return None

    def authorize_ci_request(self, role, source):
        return self.station.authorize_ci_request(role, source)

    def workflow_run_key(self):
        return self.station.workflow_run_key()

    def _admission(self, role, source):
        # This port must check the original ledger inside this SAME write transaction.
        state = self.station.admission_in_transaction(self.db, role, source)
        if state != "CLEAR":
            return "DUPLICATE" if state == "PUBLISHED" else "HELD"
        if self.station.authorize_ci_request(role, source) is not True:
            return "NOT_ENABLED"
        return "QUEUED"

    def enqueue_ci_once(self, role, snapshot):
        require(role in ("A", "B") and type(snapshot["pr"]) is int and snapshot["pr"] > 0
                and snapshot["review"] is None and len(snapshot["ci_runs"]) == 2, "not a CI request")
        fields = (REPO, snapshot["pr"], snapshot["head"], snapshot["base"])
        with write(self.db):
            result = self._admission(role, snapshot)
            if result != "QUEUED":
                return result
            if self.db.execute("SELECT 1 FROM ci_inbox WHERE repo=? AND pr=? AND head=? AND base=?",
                               fields).fetchone():
                return "DUPLICATE"
            if self.db.execute("""SELECT 1 FROM ci_inbox WHERE repo=? AND pr=?
                                  AND state!='DEPLOYED'""", fields[:2]).fetchone():
                return "HELD"
            self.db.execute("INSERT INTO ci_inbox VALUES(?,?,?,?,?,?,?,'QUEUED',NULL)",
                            (binding(fields), REPO, role, *fields[1:], json.dumps(snapshot, sort_keys=True)))
            return "QUEUED"

    def process(self, peer_uid, pr):
        """For an authenticated station connection only. No retry on interrupted execution."""
        from approved_delivery import on_sealed
        from transaction import ROLES

        role = ROLES[peer_uid]
        with write(self.db):
            row = self.db.execute("""SELECT id,source FROM ci_inbox WHERE repo=? AND role=? AND pr=?
                                     AND state='QUEUED'""", (REPO, role, pr)).fetchone()
            if row is None:
                return "NOT_QUEUED"
            key, raw = row
            source = json.loads(raw)
            require(source["pr"] == pr and binding((REPO, pr, source["head"], source["base"])) == key,
                    "queue binding")
            state = self._admission(role, source)
            if state != "QUEUED":
                return state
            require(self.db.execute("UPDATE ci_inbox SET state='PENDING' WHERE id=? AND state='QUEUED'",
                                    (key,)).rowcount == 1, "already claimed")
        # Only the trusted station builds. The existing callback repeats GitHub and live checks.
        generation = self.station.prepare_and_seal_once(role, source, key)
        seal = self.station.read_verified_seal(role, pr)
        require(seal and seal.get("mode") == "ci" and seal["generation"] == generation
                and all(seal[k] == source[k] for k in ("pr", "head", "base", "author", "ci_runs")),
                "unexpected seal")
        receipt = on_sealed(peer_uid, pr, _Pinned(self.station, seal),
                            expected_ci=(source["head"], source["base"], source["ci_runs"][0]))
        require(receipt["action"] == "deploy" and receipt["role"] == role and receipt["pr"] == pr
                and receipt["head"] == source["head"] and receipt["generation"] == generation
                and receipt["live"] == seal["after"], "uncertain receipt")
        with write(self.db):
            require(self.db.execute("""UPDATE ci_inbox SET state='DEPLOYED', receipt=?
                                      WHERE id=? AND state='PENDING'""",
                                    (json.dumps(receipt, sort_keys=True), key)).rowcount == 1, "unknown state")
        return "DEPLOYED"
