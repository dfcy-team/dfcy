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
        for model, count, field in [(order, 230000, 'external_order_id'), (refund, 27000, 'external_return_id')]:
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
    import ctypes
    from ctypes import wintypes
    def peak():
        m=(ctypes.c_size_t * 10)()
        assert ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1),ctypes.byref(m),ctypes.sizeof(m))
        return m[1]//1048576
    from apps.sales_management import aftersales_api as mod
    from unittest.mock import patch
    from importlib.util import spec_from_file_location, module_from_spec
    spec = spec_from_file_location('apps.sales_management.r23baseline', Path('../r24/before.py'))
    baseline = module_from_spec(spec)
    spec.loader.exec_module(baseline)
    expected = {}
    for old,path in [(True,''), (True,'?facets=1'), (False,'?facets=1'), (False,''), (True,''), (False,'?facets=1'), (True,'?facets=1')]:
        source = baseline if old else mod
        with patch.object(mod,'list_counts',source.list_counts), patch.object(mod,'with_route',source.with_route), CaptureQueriesContext(connection) as logs:
            start=perf_counter()
            resp=api.get(BASE+path)
            sec=perf_counter()-start
        assert resp.status_code==200
        data=resp.json()['data']
        if path:
            assert sum(sum(g['store_id'].values()) for g in data['facets'].values())==257000
        else:
            assert data['count']==257000 and len(data['results'])==20
        assert data == expected.setdefault(path, data)
        print('sample','old' if old else 'new',path or 'page',round(sec,3),len(logs),peak(),flush=True)
        for row in logs:
            sql=row['sql']
            if 'GROUP BY' in sql and 'sales_order' in sql and 'COUNT(DISTINCT' in sql:
                with connection.cursor() as c:
                    c.execute('EXPLAIN '+sql)
                    print('plan',row['time'],[(r[1],r[4],r[9]) for r in c.fetchall()][:10],flush=True)
