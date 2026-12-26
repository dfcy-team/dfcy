"""Disposable isolated MySQL only."""
from time import perf_counter
import os
from django.db import connection
from django.test.utils import CaptureQueriesContext
from tests.test_aftersales_actions import BASE, example, client_for


import pytest


@pytest.mark.django_db(transaction=True)
def test_clock_ddl():
    from apps.commerce.models import SalesOrder
    assert connection.vendor == 'mysql'
    assert connection.settings_dict['NAME']=='test_sandbox' and os.getenv('AS_SCALE_TEMP')
    from pathlib import Path
    with connection.cursor() as c:
        c.execute('SELECT @@datadir')
        assert Path(c.fetchone()[0]).resolve()==Path(os.environ['AS_SCALE_TEMP']).resolve()
        from importlib import import_module
        idx=import_module('apps.commerce.migrations.0025_aftersales_cancel_clock').Migration.operations[0].index
        assert idx.name=='idx_r28_cancel_clock'
        def check_clock(expected):
            c.execute("SHOW INDEX FROM sales_order WHERE Key_name='idx_r28_cancel_clock'")
            assert [r[4] for r in c.fetchmany(8)]==expected
        fields=['tenant_id','normalized_status','cancelled_at_utc','updated_at_utc']
        check_clock(fields)
        with connection.schema_editor(atomic=False) as editor:
            editor.remove_index(SalesOrder,idx)
            check_clock([])
            editor.add_index(SalesOrder,idx)
            check_clock(fields)
        print('clock rollback and restore OK',flush=True)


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
    assert mysql
    from importlib.util import spec_from_file_location, module_from_spec
    from unittest.mock import patch
    spec=spec_from_file_location('apps.sales_management.r24base',Path('../iso26/apps/sales_management/aftersales_api.py'))
    baseline=module_from_spec(spec)
    spec.loader.exec_module(baseline)
    from tests.r28_timing import measure_screen
    for attempt in range(3):
        measure_screen(api, 257000)
    expected={}
    for old in [False,True,True,False]:
      source=baseline if old else mod
      for path in ['', '?facets=1']:
        with patch.object(mod.AftersalesCollection,'get',source.AftersalesCollection.get), CaptureQueriesContext(connection) as logs:
            start=perf_counter()
            resp=api.get(BASE+path if old else BASE+('?facets=1&hide_exempt=1&unified=1' if path else '?hide_exempt=1&unified=1&defer_count=1'))
            sec=perf_counter()-start
        assert resp.status_code==200
        data=resp.json()['data']
        if path:
            assert sum(sum(g['store_id'].values()) for g in data['facets'].values())==257000
        else:
            assert data['count']==(257000 if old else None) and len(data['results'])==20
            data.pop('count')
        if not old:
            for item in (data['facets'].values() if path else data['results']):
                for name in mod.GROUPS:
                    value=item.pop(name)
                    if path: assert sum(value.values()) == sum(item['store_id'].values())
        if not path:
            for row in data['results']:
                for extra in ('ordered_at','shipped_at','source_finished_at'):
                    row.pop(extra,None)
                if row.get('tracking'): row['tracking'].pop('approved_at',None)
        assert data == expected.setdefault(path, data)
        print('sample','old' if old else 'new',path or 'page',round(sec,3),len(logs),peak(),flush=True)
        for row in logs:
            sql=row['sql']
            if float(row['time'])>=0.04 and sql.startswith('SELECT') or 'UNION ALL' in sql:
                with connection.cursor() as c:
                    c.execute('EXPLAIN '+sql)
                    if not old and 'UNION ALL' in sql:
                        assert 'INDEX(sales_order idx_r28_cancel_clock)' in sql
                        plan=c.fetchmany(24)
                        assert any(r[6]=='idx_r28_cancel_clock' for r in plan)
                        print('clock chosen',flush=True)
                        continue
                    print('plan',row['time'],[(r[1],r[4],r[6],r[9]) for r in c.fetchall()][:10],flush=True)
