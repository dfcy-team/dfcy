"""Local Feishu send ledger. Never substitute send counts for creator counts."""
import os
import re
import sqlite3
from datetime import timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))


def sent_success(fields):
    """Read actual sends, never the planned outreach quota."""
    raw = str(fields.get("发送成功次数", "")).strip()
    match = re.fullmatch(r"([0-9]{1,9})(?:\s*[*×]\s*([0-9]{1,9}))?", raw)
    if not match:
        return None
    return int(match[1]) * int(match[2] or "1")


def refresh(path, source, summaries, captured):
    """Publish both full views and their task attribution in a single transaction."""
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS source (
                tenant INTEGER, channel INTEGER, record TEXT, payload TEXT NOT NULL,
                PRIMARY KEY(tenant,channel,record))""")
            db.execute("""CREATE TABLE IF NOT EXISTS totals (
                tenant INTEGER, task INTEGER, store INTEGER, number TEXT, product TEXT,
                start TEXT, finish TEXT, invite INTEGER, message INTEGER, pending INTEGER,
                running INTEGER, PRIMARY KEY(tenant,task))""")
            db.execute("CREATE TABLE IF NOT EXISTS sync (tenant INTEGER PRIMARY KEY, captured TEXT)")
            tenant, stamp = captured
            previous = db.execute("SELECT captured FROM sync WHERE tenant=?", (tenant,)).fetchone()
            if previous and previous[0] > stamp:
                raise ValueError("stale snapshot")
            if {row[0] for row in source} != {0, 1} or not summaries:
                raise ValueError("incomplete data")
            db.execute("CREATE TEMP TABLE incoming(channel,record,payload,PRIMARY KEY(channel,record))")
            db.executemany("INSERT INTO incoming VALUES (?,?,?)", source)
            db.execute("""INSERT INTO source SELECT ?,channel,record,payload FROM incoming WHERE true
                ON CONFLICT(tenant,channel,record) DO UPDATE SET payload=excluded.payload
                WHERE source.payload != excluded.payload""", (tenant,))
            db.execute("""DELETE FROM source WHERE tenant=? AND NOT EXISTS
                (SELECT 1 FROM incoming i WHERE i.record=source.record AND i.channel=source.channel)""",
                       (tenant,))
            db.execute("DELETE FROM totals WHERE tenant=?", (tenant,))
            db.executemany("INSERT INTO totals VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           [(tenant, *row) for row in summaries])
            db.execute("INSERT OR REPLACE INTO sync VALUES (?,?)", captured)
    finally:
        db.close()


def send_counts(task):
    path = os.environ.get("OUTREACH_SEND_DB")
    if not path or task.is_deleted or task.status not in (
            "in_progress", "completed", "paused", "cancelled"):
        return None
    if bool(task.finalized_at) != (task.status in ("completed", "cancelled")):
        return None
    def binding(date):
        return (task.tenant_id, task.pk, task.store_id, task.task_no, task.external_product_id,
               date.astimezone(BJ).date().isoformat(),
               task.finalized_at.astimezone(BJ).date().isoformat() if task.finalized_at else "")
    try:
        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.15)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version in (2, 3):
                start = task.dispatch_time if version == 3 else task.started_at
                if not start:
                    return None
                # A reporting window can start later than the task itself.
                row = db.execute("""SELECT invite,message,pending,running,captured,start,finish
                    FROM totals JOIN windows USING(tenant,task)
                    WHERE tenant=? AND task=? AND store=? AND number=? AND product=?
                    AND task_start=? AND task_finish=? AND state=?""", (*binding(start), task.status)).fetchone()
            elif version == 0 and task.started_at and task.status in ("in_progress", "completed"):
                row = db.execute("""SELECT invite,message,pending,running,captured,NULL,NULL
                    FROM totals JOIN sync USING(tenant)
                    WHERE tenant=? AND task=? AND store=? AND number=? AND product=? AND start=? AND finish=?""",
                                 binding(task.started_at)).fetchone()
            else:
                return None
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        return None
    if not row:
        return None
    invite, message, pending, running, stamp, start, finish = row
    total = None if invite is None and message is None else (invite or 0) + (message or 0)
    return dict(invite=invite, message=message, total=total, pending=pending,
                running=running, captured=stamp, window_start=start, window_end=finish)
