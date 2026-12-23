import ast
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS


def check(source):
    tree = ast.parse(source)
    compile(tree, 'aftersales.py', 'exec')
    tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name in ('calendar_deadline', 'refresh_case')]
    if b'from datetime import timedelta' not in source:
        raise ValueError('Missing timedelta import')
    ns = dict(timedelta=timedelta, quantities=lambda c: c.received, audit=lambda *a, **kw: None)
    exec(compile(tree, 'isolated', 'exec'), ns)
    start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    count = 0
    for refund, previous, known, days, got, expected in [
        (False, 'unknown', False, 0, 0, 'pending'),
        (True, 'unknown', False, 0, 0, 'review'),
        (True, 'pending', True, 13, 0, 'pending'),
        (True, 'pending', True, 14, 0, 'review'),
        (True, 'partial', True, 14, 1, 'review'),
        (True, 'pending', True, 16, 2, 'arrived'),
        (True, 'pending', True, 15, 2, 'received'),
        (False, 'pending', True, 14, 0, 'review'),
        (False, 'failed', True, 16, 0, 'failed'),
        (True, 'review', True, 1, 0, 'review'),
        # Both signed (day 15) and unsigned (day 16) full receipts.
        *((refund, state, True, day, 2, state)
          for state in ('failed', 'waived', 'review')
          for refund in (False, True) for day in (15, 16)),
    ]:
        c = NS(refund_id=int(refund), refund=NS(normalized_status='processing'), return_status=previous,
               expected_skus={'sku': 2}, received={'sku': got}, requires_return=True, timed_out_at=None,
               pending_since=start if known else None, due_at=start+timedelta(days=14) if known else None,
               allocations=NS(filter=lambda **kw: NS(exists=lambda: days == 16)),
               save=lambda **kw: None)
        ns['refresh_case'](c, now=start+timedelta(days=days))
        assert c.return_status == expected and c.timed_out_at is None, (previous, days, c.return_status)
        if not known and refund:
            assert c.pending_since is None and c.due_at is None
        else:
            assert c.due_at == start+timedelta(days=14)
        count += 1
    return count


if __name__ == '__main__':
    import sys
    from pathlib import Path
    from worker_patch import candidate, sha256

    if not __debug__ or len(sys.argv) != 4:
        raise SystemExit('Use python -B verify_worker.py QUEUE INPUT OUTPUT')
    result = candidate(Path(sys.argv[2]).read_bytes(), sys.argv[1])
    print(check(result), sha256(result).hexdigest())
    with Path(sys.argv[3]).open('xb') as output:
        output.write(result)
