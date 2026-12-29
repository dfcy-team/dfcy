"""Integration exercise with the real Celery worker and disposable synthetic billing facts."""
from decimal import Decimal
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from celery.contrib.testing.worker import start_worker
from django.db import connection

from apps.finance.warehouse_fee_models import WarehouseBillRow, WarehouseBillUpload, WarehouseFee, WarehouseBillPlan
from apps.finance.models import FinanceAuditLog
from config.celery import app
from tests.test_actual_fee_v15 import actual
from tests.test_warehouse_bill_uploads import context, URL


@pytest.mark.django_db(transaction=True)
def test_worker_real_seven_batches(context):
    if connection.vendor != 'mysql' or app.conf.broker_url != 'memory://':
        pytest.skip('Requires isolated MySQL and in-memory broker')
    client, user, _, _ = context
    base = actual(context)
    sample = base.rows.get(number=2)
    files = []
    for i, size in enumerate([1001,701,504]):
        total = Decimal(size*2) + (Decimal('402.60') if not i else 0)
        summary = dict(base.summary, file_total=str(total+28), order_detail_sum='0', file_other_total=str(total))
        job = WarehouseBillUpload.objects.create(tenant=user.tenant, uploaded_by=user, status='ready',
            processed=size, file_name=f'assurance-{i}.xlsx', file_hash=str(i+1)*64, overrides=base.overrides, summary=summary)
        rows = []
        for n in range(1,size+1):
            data = dict(sample.data,bill_number=f'file-{i}',reference=f'voucher-{i}-{n}',
                        amount='404.60' if not i and n==1 else '2')
            source = dict(sample.source, sha256=job.file_hash, job_id=str(job.pk), row=n, source_rows=[n],
                          original_data=data, file_name=job.file_name)
            rows.append(WarehouseBillRow(upload=job,data=data,source=source,number=n,status='valid'))
        WarehouseBillRow.objects.bulk_create(rows,batch_size=200)
        files.append(dict(id=str(job.pk), version=job.version, kind='other'))
    result = client.post(URL,dict(operation='plan_preview',files=files),format='json')
    assert result.status_code==200, result.data
    plan = result.data['data']
    assert plan['selected']==2206 and Decimal(plan['amount'])==Decimal('4814.60') and plan['batches']==7
    assert sum(Decimal(f['difference']) for f in plan['files'])==84
    def wait(state):
        until = monotonic()+240
        while monotonic() < until:
            task = WarehouseBillPlan.objects.get(pk=plan['id'])
            if task.state != 'queued':
                assert task.state==state
                return task
            sleep(0.3)
        pytest.fail('No receipt within isolated test limit')
    from apps.finance.warehouse_bill_plans import confirm_rows
    def interrupt(actor, upload, data):
        result = confirm_rows(actor,upload,data)
        if data['rows'][0]==501:
            raise RuntimeError('Synthetic interruption before receipt')
        return result
    payload = dict(operation='plan_start',plan=plan['id'],coverage_confirmed=True)
    with start_worker(app,pool='solo',perform_ping_check=False,queues=['warehouse-fees'],loglevel='CRITICAL',
                      shutdown_timeout=60):
        with patch('apps.finance.warehouse_bill_plans.confirm_rows',side_effect=interrupt):
            assert client.post(URL,payload,format='json').status_code==200
            failed = wait('failed')
            assert failed.done == 500 and failed.cursor == 2 and failed.done_amount == Decimal('1402.60')
            assert WarehouseFee.objects.count() == 500
            first = set(WarehouseFee.objects.values_list('id',flat=True))
        assert client.get(URL,{'plans':'1'}).data['data']['results'][0]['next']==2
        assert client.post(URL,dict(payload,operation='plan_resume'),format='json').status_code==200
        done = wait('completed')
    assert done.done==2206 and done.done_amount==Decimal('4814.60')
    assert list(len(p.selection) for p in done.parts.order_by('number'))==[500,500,1,500,201,500,4]
    assert done.parts.filter(completed_at__isnull=False).count()==7
    assert WarehouseFee.objects.filter(pk__in=first,status='registered').count()==500
    assert WarehouseFee.objects.filter(status='registered').count()==2206
    assert sum(WarehouseFee.objects.values_list('amount',flat=True))==Decimal('4814.60')
    assert FinanceAuditLog.objects.filter(object_type='warehouse_fee',action='register').count()==2206
