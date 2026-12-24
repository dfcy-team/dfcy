"""Opt-in isolated SQLite list benchmark. Run only via pytest in memory."""
from time import perf_counter
import os
from django.db import connection
from django.test.utils import CaptureQueriesContext
from tests.test_aftersales_actions import BASE, example, client_for


def test_volume(example):
    user, order, refund, _ = example
    mysql = connection.vendor == 'mysql'
    if mysql:
        assert connection.settings_dict['NAME'] == 'test_sandbox' and os.getenv('AS_SCALE_TEMP')
        with connection.cursor() as cursor:
            cursor.execute('SELECT @@datadir')
            from pathlib import Path
            assert Path(cursor.fetchone()[0]).resolve() == Path(os.environ['AS_SCALE_TEMP']).resolve()
    else:
        assert connection.vendor == 'sqlite' and 'memory' in connection.settings_dict['NAME']
    order.normalized_status='cancelled'
    order.save(update_fields=['normalized_status'])
    with connection.cursor() as c:
        for model, count, field in [(order, 110000, 'external_order_id'), (refund, 22000, 'external_return_id')]:
            table = model._meta.db_table
            names = [f.column for f in model._meta.concrete_fields if not f.primary_key and not getattr(f,'generated',False)]
            cols = ','.join('"'+name+'"' for name in names)
            args = ','.join(("'SAMPLE-'||n" if name == field else '"'+name+'"') for name in names)
            if mysql:
                cols = cols.replace(chr(34), chr(96))
                args = args.replace(chr(34), chr(96)).replace("'SAMPLE-'||n", "CONCAT('SAMPLE-',n)")
                c.execute('SET SESSION cte_max_recursion_depth=2001')
                for lo in range(2, count+1, 2000):
                    hi = min(count, lo+1999)
                    c.execute(f'INSERT INTO {table} ({cols}) WITH RECURSIVE series(n) AS '
                              f'(SELECT {lo} UNION ALL SELECT n+1 FROM series WHERE n<{hi}) '
                              f'SELECT {args} FROM {table} CROSS JOIN series WHERE id=%s', [model.pk])
            else:
                c.execute(f'WITH RECURSIVE series(n) AS (SELECT 2 UNION ALL SELECT n+1 FROM series WHERE n<{count}) '
                          f'INSERT INTO {table} ({cols}) SELECT {args} FROM {table} CROSS JOIN series WHERE id=%s', [model.pk])
            assert type(model).objects.count() == count
    api = client_for(user)
    for path in ['', '?page=1000', '?external_order_id=SAMPLE-999', 'cases/refund:%s/' % refund.pk]:
        with CaptureQueriesContext(connection) as logs:
            start = perf_counter()
            resp = api.get(BASE+path)
            sec = perf_counter() - start
        assert resp.status_code == 200
        if not path:
            assert resp.data['data']['count'] == 132000, resp.data['data']['count']
        print('sample', path, 'seconds', round(sec,3), 'sql',len(logs))
        if not path:
            with connection.cursor() as cur:
                query = max((v['sql'] for v in logs if 'UNION ALL' in v['sql']),key=len)
                for row in logs:
                    if 'UNION ALL' in row['sql'] or 'COUNT(' in row['sql']:
                        print('statement',row['time'],'union' if 'UNION ALL' in row['sql'] else 'count')
                        cur.execute('EXPLAIN ANALYZE '+row['sql'])
                        import re
                        print('plan',re.findall(r'actual time=[0-9.]+[.][.][0-9.]+ rows=[0-9]+',cur.fetchone()[0])[:6])
                if mysql:
                    cur.execute('EXPLAIN '+query)
                    print('mysql plan',[(r[1],r[4],r[9],r[-1]) for r in cur][:7])
                    continue
                cur.execute('EXPLAIN QUERY PLAN '+query)
                print([r[-1] for r in cur if 'SCAN' in r[-1] or 'TEMP' in r[-1]][:8])
