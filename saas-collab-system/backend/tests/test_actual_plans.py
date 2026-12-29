from decimal import Decimal
from unittest.mock import patch

import pytest

from apps.finance.warehouse_fee_models import WarehouseBillRow, WarehouseBillUpload, WarehouseFee
from tests.test_actual_fee_v15 import actual
from tests.test_warehouse_bill_uploads import context, URL

pytestmark = pytest.mark.django_db


def test_freeze_excludes_unresolved_and_rejects_changed_version(context):
    client = context[0]
    job = actual(context, 'OD-888', total=82)
    item = dict(id=str(job.pk), version=job.version, kind='')
    result = client.post(URL, dict(operation='plan_preview', files=[item]), format='json')
    assert result.status_code == 200, result.data
    plan = result.data['data']
    assert plan['selected'] == 1 and Decimal(plan['amount']) == 6
    assert plan['files'][0]['excluded'] == 1 and Decimal(plan['files'][0]['difference']) == 72
    assert not WarehouseFee.objects.exists()
    start = dict(operation='plan_start', plan=plan['id'], coverage_confirmed=True)
    assert client.post(URL, dict(start,coverage_confirmed=False),format='json').status_code == 400
    WarehouseBillUpload.objects.filter(pk=job.pk).update(version=job.version+1)
    assert client.post(URL, start,format='json').status_code == 400
    assert not WarehouseFee.objects.exists()


def test_three_files_resume_at_second_batch(context):
    from apps.finance.warehouse_bill_plans import run_batch
    client, user, _, _ = context
    original = actual(context)
    sample = original.rows.get(number=2)
    files = []
    for i, n in enumerate([1001,701,504]):
        summary = dict(original.summary, file_total=str(n*2+(Decimal('402.6') if not i else 0)+28),
                       order_detail_sum='0', file_other_total=str(n*2+(Decimal('402.6') if not i else 0)))
        job = WarehouseBillUpload.objects.create(tenant=user.tenant, uploaded_by=user, status='ready',
            processed=n, file_name=f'file-{i}.xlsx', file_hash=str(i+1)*64, overrides=original.overrides, summary=summary)
        rows = []
        for j in range(1,n+1):
            data = dict(sample.data, bill_number=f'bill-{i}', reference=f'voucher-{j}',
                        amount='404.60' if i==0 and j==1 else '2')
            source = dict(sample.source, sha256=job.file_hash, job_id=str(job.pk), row=j, source_rows=[j])
            rows.append(WarehouseBillRow(upload=job, data=data, source=source, number=j, status='valid'))
        WarehouseBillRow.objects.bulk_create(rows)
        files.append(dict(id=str(job.pk), version=job.version, kind='other'))
    result = client.post(URL, dict(operation='plan_preview', files=files), format='json')
    assert result.status_code == 200, result.data
    plan = result.data['data']
    assert (plan['selected'], Decimal(plan['amount']), plan['batches']) == (2206, Decimal('4814.60'), 7)
    assert [Decimal(f['difference']) for f in plan['files']] == [28,28,28]
    start = dict(operation='plan_start', plan=plan['id'], coverage_confirmed=True)
    with patch('apps.finance.warehouse_bill_plans.dispatch'):
        assert client.post(URL, start, format='json').status_code == 200
        assert client.post(URL, start, format='json').status_code == 200
        def synthetic(user, job, payload):
            selected = job.rows.filter(number__in=payload['rows'], status='valid')
            assert 0 < selected.count() <= 500
            selected.update(status='existing')
            job.version += 1
            job.save(update_fields=['version'])
            return job
        with patch('apps.finance.warehouse_bill_plans.confirm_rows', side_effect=synthetic):
            run_batch(plan['id'], 1)
            run_batch(plan['id'], 1)
            with patch('apps.finance.warehouse_bill_plans.confirm_rows', side_effect=RuntimeError), pytest.raises(RuntimeError):
                run_batch(plan['id'], 2)
            def read():
                return client.get(URL, dict(plans='1')).data['data']['results'][0]
            failed = read()
            assert failed['state'] == 'failed' and failed['done'] == 500 and failed['next'] == 2
            assert Decimal(failed['done_amount']) == Decimal('1402.60')
            result = client.post(URL, dict(start, operation='plan_resume'),format='json')
            assert result.status_code == 200, result.data
            for number in range(2,8):
                run_batch(plan['id'], number)
            done = read()
            assert done['done'] == 2206 and done['state'] == 'completed'
            assert Decimal(done['done_amount']) == Decimal('4814.6')
            assert len(done['receipts']) == 7
            assert not WarehouseFee.objects.exists()


def test_one_batch_real_service_preserves_remaining(context):
    from apps.finance.warehouse_bill_plans import run_batch
    client = context[0]
    job = actual(context)
    item = dict(id=str(job.pk), version=job.version, rows=[1])
    plan = client.post(URL, dict(operation='plan_preview', files=[item]), format='json').data['data']
    start = dict(operation='plan_start', plan=plan['id'], coverage_confirmed=True)
    assert client.post(URL,start,format='json').status_code == 200
    run_batch(plan['id'], 1)
    run_batch(plan['id'], 1)
    assert WarehouseFee.objects.get().amount == 4
    assert job.rows.get(number=2).status == 'valid'


def test_external_draft_is_never_taken_over_by_plan(context):
    from rest_framework.exceptions import ValidationError
    from apps.finance.warehouse_bill_plans import run_batch
    from apps.finance.warehouse_fee_services import create_fee
    client, user, _, _ = context
    job = actual(context)
    row = job.rows.get(number=1)
    item = dict(id=str(job.pk), version=job.version, rows=[1])
    plan = client.post(URL, dict(operation='plan_preview', files=[item]), format='json').data['data']
    start = dict(operation='plan_start', plan=plan['id'], coverage_confirmed=True)
    assert client.post(URL,start,format='json').status_code == 200
    fee, _ = create_fee(user, row.data, action='import', source={'type':'xlsx'})
    with pytest.raises(ValidationError):
        run_batch(plan['id'], 1)
    fee.refresh_from_db()
    row.refresh_from_db()
    assert fee.status == 'draft' and row.fee_id is None
    failed = client.get(URL, dict(plans='1')).data['data']['results'][0]
    assert failed['done'] == 0 and not failed['receipts'] and failed['state'] == 'failed'


def test_registration_batches_use_bounded_queries(context, django_assert_max_num_queries):
    client, user, _, _ = context
    job = actual(context)
    sample = job.rows.get(number=2)
    for n in range(3,13):
        data = dict(sample.data,reference=f'WH-{n}',amount='1')
        source = dict(sample.source,row=n,source_rows=[n],original_data=data)
        job.rows.create(number=n,status='valid',data=data,source=source)
    job.summary.update(file_other_total='16',file_total='20')
    job.processed = 12
    job.save()
    with django_assert_max_num_queries(130):
        result = client.post(URL+str(job.pk)+'/',dict(operation='register',version=job.version,
                             rows=list(range(1,13)),coverage_confirmed=True),format='json')
    assert result.status_code==200,result.data
    assert WarehouseFee.objects.filter(status='registered').count()==12
    assert WarehouseFee.objects.get(kind='order').order_id
    assert sum(WarehouseFee.objects.values_list('amount',flat=True))==20
