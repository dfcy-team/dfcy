from django.db import connection
from django.test.utils import CaptureQueriesContext
from tests.test_aftersales_actions import BASE, client_for, example


def test_platform_filter_preserves_scope_without_join(example):
    user, order, refund, _ = example
    api = client_for(user)
    params = dict(unified=1, platform=order.platform.platform_type, store_id=order.store_id)
    with CaptureQueriesContext(connection) as queries:
        data = api.get(BASE, params).json()['data']
        sqls = [q["sql"] for q in queries]
    assert data['count'] == 1 and data['results'][0]['source_key'] == f'refund:{refund.pk}'
    assert api.get(BASE, {**params, 'platform': 'nonexistent'}).json()['data']['count'] == 0
    assert sqls and not any("masterdata_platformmaster" in sql and "UNION ALL" in sql for sql in sqls)
    assert len([sql for sql in sqls if 'FROM "masterdata_platformmaster"' in sql and 'LIMIT 101' in sql or 'FROM `masterdata_platformmaster`' in sql and 'LIMIT 101' in sql]) <= 1
