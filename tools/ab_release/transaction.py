"""Linux worker core. All ports are supplied by trusted host code, never by requests."""
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

LOCK = Path("/run/lock/dfcy-production-deploy.lock")
STATE = Path("/var/lib/saas-release-ab/transactions")
ROLES = {996: "A", 999: "B"}
OWNER = 0


def need(condition):
    if not condition:
        raise ValueError("release guard rejected")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def execute(peer_uid, command, host):
    # peer_uid must come from SO_PEERCRED, not the request JSON.
    role = ROLES[peer_uid]
    match = re.fullmatch(r"(deploy|rollback) ([1-9][0-9]{0,7}) ([a-f0-9]{40}) ([a-f0-9]{32})", command)
    need(match)
    action, number, head, generation = match.groups()
    state = STATE.lstat()
    need(stat.S_ISDIR(state.st_mode) and state.st_uid == OWNER and stat.S_IMODE(state.st_mode) == 0o700)
    with os.fdopen(os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), "r+b") as fence:
        lock = os.fstat(fence.fileno())
        need(stat.S_ISREG(lock.st_mode) and lock.st_uid == OWNER and lock.st_nlink == 1
             and not lock.st_mode & 0o022)
        fcntl.flock(fence, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(os.path.samestat(lock, LOCK.lstat()))
        with closing(sqlite3.connect(STATE / "ledger.db", timeout=0)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                generation TEXT, action TEXT, plan TEXT, receipt TEXT,
                PRIMARY KEY(generation,action))""")
            # An interrupted switch may have changed production: block even other generations.
            need(not db.execute("SELECT 1 FROM events WHERE receipt IS NULL").fetchone())
            need(not db.execute("SELECT 1 FROM events WHERE generation=? AND action=?",
                                (generation, action)).fetchone())
            if action == "deploy":
                plan = host.verify_and_prepare(role, int(number), head, generation)
            else:
                last = db.execute("SELECT generation,action,plan FROM events ORDER BY rowid DESC LIMIT 1").fetchone()
                need(last and last[:2] == (generation, "deploy"))
                plan = json.loads(last[2])
            need((plan["role"], plan["pr"], plan["head"], plan["generation"]) ==
                 (role, int(number), head, generation))
            for field in ("before", "after", "artifact", "recovery"):
                need(re.fullmatch("[0-9a-f]{64}", plan[field]))
            need(plan["before"] != plan["after"])
            source, target = ("before", "after") if action == "deploy" else ("after", "before")
            sealed = canonical(plan)
            need(host.ready(action, json.loads(sealed)) is True)
            need(host.fingerprint() == plan[source] and os.path.samestat(lock, LOCK.lstat()))
            with db:
                db.execute("INSERT INTO events VALUES(?,?,?,NULL)", (generation, action, sealed))
            # Never retry after this point. Unknown outcomes remain visibly pending.
            need(host.switch(action, json.loads(sealed)) is True)
            need(host.healthy(json.loads(sealed), action) is True and host.fingerprint() == plan[target])
            receipt = dict(action=action, generation=generation, role=role, pr=int(number), head=head,
                           plan_sha256=hashlib.sha256(sealed.encode()).hexdigest(), live=plan[target])
            with db:
                need(db.execute("UPDATE events SET receipt=? WHERE generation=? AND action=? AND receipt IS NULL",
                                (canonical(receipt), generation, action)).rowcount == 1)
            return receipt
