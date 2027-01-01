"""Disposable isolated MySQL only."""
from time import perf_counter
import os
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from tests.test_aftersales_actions import BASE, example, client_for


@pytest.mark.django_db(transaction=True)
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
    spec=spec_from_file_location('apps.sales_management.r30base',Path('../iso30/apps/sales_management/aftersales_api.py'))
    baseline=module_from_spec(spec)
    spec.loader.exec_module(baseline)
    from apps.sales_management.aftersales_models import AftersalesCase
    from django.utils import timezone
    from datetime import timedelta
    with connection.cursor() as c:
        c.execute("SHOW INDEX FROM sales_order WHERE Key_name='idx_price_store_day'")
        if not c.fetchone():
            c.execute("CREATE INDEX idx_price_store_day ON sales_order(tenant_id,store_id,business_date,normalized_status)")
    last = 0
    for lo in range(0,6000,250):
        ids = list(type(order).objects.filter(pk__gt=last).order_by('pk').values_list('pk',flat=True)[:250])
        assert len(ids)==250
        last=ids[-1]
        AftersalesCase.objects.bulk_create([AftersalesCase(tenant_id=order.tenant_id,store_id=order.store_id,
            source_key=f'cancelled:{pk}',order_id=pk,requires_return=i%3!=0,return_status=['not_required','pending','review'][i%3],
            due_at=timezone.now()+timedelta(days=1)) for i,pk in enumerate(ids,lo)])
    expected={}
    for source in (baseline, mod, mod, baseline):
        for path in ['facets=1','stock_group=pending','source_type=refund_return&phase_group=pending&sort=platform']:
            with patch.object(mod.AftersalesCollection,'get',source.AftersalesCollection.get), CaptureQueriesContext(connection) as logs:
                start=perf_counter()
                resp=api.get(BASE+'?hide_exempt=1&unified=1&'+path)
                sec=perf_counter()-start
            assert resp.status_code==200
            data=resp.json()['data']
            print('benchmark', 'R30' if source is baseline else 'R31', path, round(sec,3),len(logs),peak(),flush=True)
            assert expected.setdefault(path,data)==data
            if path=='facets=1':
                assert sum(sum(g['store_id'].values()) for g in data['facets'].values())==255000
            if path=='stock_group=pending':assert data['count']==2000
            for record in logs:
                if float(record['time'])>.05 and record['sql'].startswith(('SELECT','(SELECT')):
                    with connection.cursor() as cur:
                        cur.execute('EXPLAIN '+record['sql'])
                        print('plan',record['time'],[(r[1],r[4],r[6],r[9]) for r in cur.fetchmany(12)],flush=True)
