from decimal import Decimal

import pytest

from apps.commerce.models import SalesOrder
from apps.finance.warehouse_bill_plans import preview, run_batch
from apps.finance.warehouse_fee_models import WarehouseFee
from apps.finance.warehouse_fee_views import filtered
from apps.sales_management.aftersales_models import AftersalesCase
from tests.test_actual_fee_v15 import actual
from tests.test_sales_management import grant
from tests.test_warehouse_bill_uploads import URL, context  # noqa: F401

pytestmark = pytest.mark.django_db


def test_separate_files_preview_and_both_batches(context):
    client, user, store, wh = context
    other = type(wh).objects.create(tenant=user.tenant, code='PH-B', name='B', country_code='PH',
                                    warehouse_type='third_party')
    left = actual(context)
    right = actual((client, user, store, other), name='second.xlsx', charge=5, total=11)
    items = [dict(id=str(j.pk), version=j.version, rows=[1]) for j in [left, right]]
    plan = preview(user, dict(operation='plan_preview', files=items))
    assert [f['cross_rows'] for f in plan['files']] == [[1], [1]]
    assert plan['selected'] == 2 and Decimal(plan['amount']) == 9
    assert not WarehouseFee.objects.exists()
    # An abandoned selection must not affect a later preview.
    isolated = preview(user, dict(operation='plan_preview', files=items[:1]))
    assert isolated['files'][0]['cross_rows'] == []
    assert all('cross_warehouse' not in j.rows.get(number=1).source['flags'] for j in [left, right])
    start = dict(operation='plan_start', plan=plan['id'], coverage_confirmed=True)
    assert client.post(URL, start, format='json').status_code == 200
    run_batch(plan['id'], 1)
    run_batch(plan['id'], 1)
    assert 'cross_warehouse' in WarehouseFee.objects.get().source['flags']
    run_batch(plan['id'], 2)
    assert sorted(f.amount for f in WarehouseFee.objects.all()) == [4, 5]
    assert all('cross_warehouse' in f.source['flags'] for f in WarehouseFee.objects.all())


@pytest.mark.parametrize('status,expected', [
    ('received', {'return_received', 'return'}),
    ('review', {'return_review'}),
    ('pending', {'return_pending'}),
    ('cancelled', set()),
    ('unknown', set()),
])
def test_return_hints_are_nonblocking_and_filterable(context, status, expected):
    client, user, store, wh = context
    grant(user, 'finance.warehouse_fees.view')
    order = SalesOrder.objects.get(store=store)
    AftersalesCase.objects.create(tenant=user.tenant, store=store, order=order, source_key='direct',
                                 requires_return=True, return_status=status)
    AftersalesCase.objects.create(tenant=user.tenant, store=store, order=order, source_key='excluded',
                                 requires_return=False, return_status='received')
    job = actual(context)
    row = job.rows.get(number=1)
    assert row.status == 'valid' and set(row.source['flags']) == expected
    assert Decimal(row.data['amount']) == 4
    plan = preview(user, dict(operation='plan_preview', files=[dict(id=str(job.pk), version=job.version, rows=[1])]))
    start = dict(operation='plan_start', plan=plan['id'], coverage_confirmed=True)
    assert client.post(URL, start, format='json').status_code == 200
    run_batch(plan['id'], 1)
    fee = WarehouseFee.objects.get()
    assert set(fee.source['flags']) == expected and fee.amount == 4
    for flag in ('return_received', 'return_review', 'return_pending', 'return'):
        assert filtered(user, {'flag': flag}).exists() == (flag in expected)


def test_preview_rejects_inaccessible_warehouse_before_any_batch(context):
    from apps.permissions.models import DataScope
    from apps.finance.warehouse_fee_models import WarehouseBillPlan
    from rest_framework.exceptions import PermissionDenied

    client, user, store, wh = context
    other = type(wh).objects.create(tenant=user.tenant, code='PH-B', name='B', country_code='PH',
                                    warehouse_type='third_party')
    a = actual(context)
    b = actual((client, user, store, other), name='second.xlsx', charge=5, total=11)
    assert DataScope.objects.filter(tenant=user.tenant, role__name='finance.warehouse_fees.register').update(
        scope_type='custom', config={'warehouse_ids': [wh.pk]}) == 1
    user = type(user).objects.get(pk=user.pk)
    items = [dict(id=str(j.pk), version=j.version, rows=[1]) for j in [a, b]]
    with pytest.raises(PermissionDenied):
        preview(user, dict(operation='plan_preview', files=items))
    assert not WarehouseBillPlan.objects.exists()
    assert not WarehouseFee.objects.exists()
    allowed = preview(user, dict(operation='plan_preview', files=items[:1]))
    assert allowed['selected'] == 1 and allowed['files'][0]['cross_rows'] == []
