"""Attribute unresolved messages once, without reallocating credited records."""
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))


def attribute(tasks, source, details, ledger, selected):
    windows = {no: (datetime.fromisoformat(start), datetime.fromisoformat(stop) if stop else None)
               for no, _, _, start, finish, state, _, _, _, event in tasks
               for stop in [None if state == "in_progress" else finish or event]
               if start and (state == "in_progress" or stop)}
    messages = {rid: row for channel, rid, row in source if channel == 1}
    changes = {}
    for names, reason, shop, product, second, _, channel, _, count, done, rid in details:
        if channel != 2 or reason != "多任务重叠" or count is None or rid not in messages:
            continue
        row = messages[rid]
        if (shop, product, second, done) != (row["店铺名"], row["商品ID"], row["商品ID2"], row["是否运行完成"]):
            continue
        if len({str(p).strip() for p in (product, second) if p}) != 1:
            continue
        created = row["创建时间"] / 1000
        candidates = set(names.split(","))
        if not candidates <= windows.keys():
            continue
        eligible = {}
        for no in candidates:
            start, stop = windows[no]
            day = start.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            if day <= created and (not stop or created <= stop.timestamp()):
                ts = start.timestamp()
                eligible[no] = (day, ts <= created, ts if ts <= created else -ts)
        latest = max(eligible.values(), default=None)
        owners = [no for no, stamp in eligible.items() if stamp == latest]
        if len(owners) != 1 or owners[0] not in selected:
            continue
        if rid in changes:
            raise ValueError("duplicate message")
        changes[rid] = (owners[0], count)
    result = []
    for line in ledger:
        values = list(line)
        counts = [n for owner, n in changes.values() if owner == line[2]]
        if counts:
            values[7] = (values[7] or 0) + sum(counts)
            values[8] -= len(counts)
            if values[8] < 0:
                raise ValueError("message already assigned")
        result.append(tuple(values))
    return result, changes


def apply_feed(path, tasks, source, details, ledger, selected, invites):
    """Patch only the fresh export, never the frozen source archive."""
    import sqlite3
    from contextlib import closing

    results, changes = attribute(tasks, source, details, ledger, selected)
    wanted = {row[2]: row for row in results if row[2] in selected}
    if set(wanted) != set(selected):
        raise ValueError("missing task")
    with closing(sqlite3.connect(path)) as db, db:
        for no, line in wanted.items():
            pk, store, _, product, _, _, _, msg, pending, running = line
            state, count = invites[no]
            if type(count) is not int or count < 0:
                raise ValueError("missing API evidence")
            cursor = db.execute(
                """UPDATE totals SET invite=?,message=?,pending=?,running=?
                   WHERE tenant=1 AND task=? AND store=? AND number=? AND product=?
                   AND EXISTS (SELECT 1 FROM windows WHERE tenant=1 AND task=? AND state=?)""",
                (count, msg, pending, running, pk, store, no, product, pk, state))
            if cursor.rowcount != 1:
                raise ValueError("export binding changed")
    return changes
