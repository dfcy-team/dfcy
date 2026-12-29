from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import connection, close_old_connections
from rest_framework.exceptions import ValidationError

from apps.finance.warehouse_bill_plans import preview, submit, run_batch
from apps.finance.warehouse_fee_models import WarehouseBillPlan, WarehouseFee
from apps.finance.warehouse_refunds import refund_draft
from tests.test_actual_fee_v15 import actual
from tests.test_warehouse_bill_uploads import context, URL
from tests.test_sales_management import grant

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def isolated_mysql():
    if connection.vendor != 'mysql':
        pytest.skip('isolated MySQL only')


def race(user, first, second):
    gate = Barrier(2)
    def worker(action):
        close_old_connections()
        try:
            actor = type(user).objects.get(pk=user.pk)
            gate.wait(timeout=15)
            action(actor)
            return 'ok'
        except ValidationError:
            return 'blocked'
        finally:
            close_old_connections()
    with ThreadPoolExecutor(max_workers=2) as pool:
        return sorted(pool.map(worker, [first, second]))


def make_plan(user, job):
    plan = preview(user, dict(operation='plan_preview', files=[dict(id=str(job.pk),version=job.version,kind='')]))
    return dict(operation='plan_start',plan=plan['id'],coverage_confirmed=True)


def test_duplicate_delivery_and_simultaneous_confirm(context):
    job = actual(context)
    user = context[1]
    payload = make_plan(user, job)
    with patch('apps.finance.warehouse_bill_plans.dispatch') as dispatch:
        assert race(user, lambda u: submit(u,payload), lambda u: submit(u,payload)) == ['ok','ok']
        assert dispatch.call_count == 1
    assert race(user, lambda u: run_batch(payload['plan'],1), lambda u: run_batch(payload['plan'],1)) == ['ok','ok']
    plan = WarehouseBillPlan.objects.get()
    assert plan.state == 'completed' and plan.done == 2 and plan.done_amount == 10
    assert plan.parts.filter(completed_at__isnull=False).count() == 1
    assert WarehouseFee.objects.filter(status='registered').count() == 2


def test_competing_plans(context):
    job = actual(context)
    user = context[1]
    a, b = make_plan(user,job), make_plan(user,job)
    with patch('apps.finance.warehouse_bill_plans.dispatch'):
        submit(user,a)
        submit(user,b)
    assert race(user, lambda u: run_batch(a['plan'],1), lambda u: run_batch(b['plan'],1)) == ['blocked','ok']
    assert sorted(WarehouseBillPlan.objects.values_list('done',flat=True)) == [0,2]
    assert WarehouseFee.objects.count() == 2


@pytest.mark.parametrize('repeat', [True, False])
def test_parallel_credit_reservations(context, repeat):
    job = actual(context)
    client, user = context[:2]
    for right in ['create', 'view']:
        grant(user,'finance.warehouse_fees.'+right)
    result = client.post(URL+str(job.pk)+'/',dict(operation='register',version=job.version,rows=[1],
                          coverage_confirmed=True),format='json')
    assert result.status_code == 200
    parent = WarehouseFee.objects.get()
    data = dict(expected_version=parent.version,bill_month=parent.bill_month,reference='ONE',amount='-3',reason='仓库实退')
    result = race(user, lambda u: refund_draft(u,parent.pk,data),
                  lambda u: refund_draft(u,parent.pk,dict(data,reference='ONE' if repeat else 'TWO')))
    assert result == (['ok','ok'] if repeat else ['blocked','ok'])
    assert WarehouseFee.objects.exclude(pk=parent.pk).get().amount == Decimal('-3')


def test_worker_rollback_and_retry(context):
    job = actual(context)
    user = context[1]
    payload = make_plan(user,job)
    with patch('apps.finance.warehouse_bill_plans.dispatch'):
        submit(user,payload)
    with patch('apps.finance.warehouse_fee_models.WarehouseBillBatch.save', side_effect=RuntimeError), pytest.raises(RuntimeError):
        run_batch(payload['plan'],1)
    assert not WarehouseFee.objects.exists() and job.rows.filter(status='valid').count()==2
    with patch('apps.finance.warehouse_bill_plans.dispatch'):
        submit(user,dict(payload,operation='plan_resume'))
    run_batch(payload['plan'],1)
    assert WarehouseBillPlan.objects.get().done_amount == 10


def test_background_rechecks_actor(context):
    from rest_framework.exceptions import PermissionDenied
    job = actual(context)
    user = context[1]
    payload = make_plan(user,job)
    with patch('apps.finance.warehouse_bill_plans.dispatch'):
        submit(user,payload)
    type(user).objects.filter(pk=user.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        run_batch(payload['plan'],1)
    assert not WarehouseFee.objects.exists() and WarehouseBillPlan.objects.get().state == 'failed'
