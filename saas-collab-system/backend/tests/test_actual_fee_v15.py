import json
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.commerce.models import SalesOrder
from apps.finance.warehouse_bill_contract import POLICY
from apps.finance.warehouse_bill_uploads import process_job
from apps.finance.warehouse_fee_models import WarehouseBillUpload, WarehouseFee
from tests.test_sales_management import grant
from tests.test_warehouse_bill_uploads import context, URL
from tests.test_warehouse_file_registration import config

pytestmark = pytest.mark.django_db


def actual(context, number='ORDER001', total=10, charge=4, name='2026年9月菲律宾.xlsx'):
    from tests.test_warehouse_bill_uploads import workbook
    client, user, store, warehouse = context
    for action in ['register', 'edit']:
        from apps.permissions.services import check_user_permission
        if not check_user_permission(user, 'finance.warehouse_fees.' + action):
            grant(user, 'finance.warehouse_fees.' + action)
    options = dict(registration_mode=POLICY, actual_v15=True, order_warehouse=True, format_config=config(),
                   warehouse_id=warehouse.pk, country='PH', bill_month='2026-09')
    book = workbook({'订单明细': [['订单号', '金额'], [number, charge]],
                     '结算单': [['项目', '金额'], ['处理费', charge], ['仓租', 6], ['其他应收', 0], ['总额', total]]})
    with patch('apps.finance.warehouse_bill_uploads.enqueue'):
        response = client.post(URL, {'file': SimpleUploadedFile(name, book),
                                     'options': json.dumps(options)}, format='multipart')
    assert response.status_code == 202, response.data
    job = WarehouseBillUpload.objects.get(pk=response.data['data']['id'])
    process_job(str(job.pk), job.version, 'parse')
    job.refresh_from_db()
    assert job.status == 'ready', job.error
    return job


def test_cancelled_without_lookup_is_eligible(context):
    client, _, store, warehouse = context
    SalesOrder.objects.filter(store=store).update(normalized_status='cancelled')
    job = actual(context)
    row = job.rows.get(number=1)
    assert row.status == 'valid', row.error
    assert row.data['warehouse_id'] == warehouse.pk
    assert row.data['store_id'] == store.pk
    assert 'cancelled' in row.source['flags']
    assert job.rows.get(number=2).data['kind'] == 'other'
    assert not WarehouseFee.objects.exists()


@pytest.mark.parametrize('number,method,ok', [('OD-123', 'country', True), ('UNKNOWN-123','country',False),
                                               ('UNKNOWN-123','store',True), ('OD-123','formal',True)])
def test_manual_assignment_is_not_registration(context, number, method, ok):
    client, user, store, _ = context
    job = actual(context, number)
    url = URL + str(job.pk) + '/'
    row = job.rows.get(number=1)
    assert row.status == 'error', row.error
    payload = dict(operation='assign', version=job.version, rows=[1],
                   **{'country': {'country_only':True}, 'store':{'store_id':store.pk},
                      'formal':{'formal':'ORDER001'}}[method])
    assert client.post(url,payload,format='json').status_code == 400
    response = client.post(url,{**payload,'reason':'核验原始凭证'},format='json')
    assert response.status_code == (200 if ok else 400), response.data
    assert not WarehouseFee.objects.exists()
    row.refresh_from_db()
    assert row.source['original_order_id'] == number
    if ok:
        assert row.status == 'valid'
        job.refresh_from_db()
        result = client.post(url,dict(operation='register',rows=[1],version=job.version,
                                      coverage_confirmed=True),format='json')
        assert result.status_code == 200, result.data
        fee = WarehouseFee.objects.get()
        assert fee.kind == 'order'
        assert (fee.store_id is None) == (method == 'country')
        assert bool(fee.order_id) == (method == 'formal')


def test_default_guard_and_conflicts():
    from types import SimpleNamespace as NS
    from apps.finance.warehouse_actual import attribute, default_store
    shop = NS(pk=53, country_code='PH', platform=NS(platform_type='temu'), status='active', code='TEMU1PH')
    assert default_store([shop]) == 53
    assert not default_store([shop,shop])
    shop.status = 'inactive'
    assert not default_store([shop])
    for country, platform, number, valid in [('PH','Temu','PO-123-12345678901234567',True),
            ('MY','Temu','PO-123-12345678901234567',False), ('PH','Temu','PO-ABC',False),
            ('PH','Shopee','PO-123-12345678901234567',False), ('PH','','PO-123-12345678901234567',False)]:
        data = dict(kind='order',country=country)
        source = dict(original_order_id=number,raw_platform=platform)
        error = attribute(data,source,dict(status='temu_unintegrated'),53)
        assert bool(error) != valid
        if valid:
            assert source['default_rule'] == 'PH-TEMU-1' and data['store_id'] == 53
            assert source['order_unlinked']


@pytest.mark.parametrize('case', ['same', 'different', 'multiple', 'country'])
def test_assignment_after_partial_registration_and_later_order(context, case):
    from tests.test_sales_management import create_order
    client, user, store, _ = context
    job = actual(context,'OD-900')
    url = URL + str(job.pk) + '/'
    target = dict(country_only=True) if case == 'country' else dict(store_id=store.pk)
    for event in [dict(operation='register', rows=[2], coverage_confirmed=True),
                  dict(operation='assign', rows=[1], reason='仓库回函', **target),
                  dict(operation='register', rows=[1], coverage_confirmed=True)]:
        result = client.post(url, dict(event, version=job.version), format='json')
        assert result.status_code == 200, result.data
        job.refresh_from_db()
    fee = WarehouseFee.objects.get(kind='order')
    assert not fee.order_id
    if case in {'multiple', 'different'}:
        other = type(store).objects.create(tenant=user.tenant, platform=store.platform, code='alternate',
            name='other', country_code='PH', currency='PHP', timezone='Asia/Manila')
        if case == 'multiple':
            first = create_order(user.tenant, store, 'first-fee')
            first.external_order_id = 'OD-900'
            first.save()
        store = other
    order = create_order(user.tenant, store, 'later-fee')
    order.external_order_id = 'OD-900'
    order.save()
    from apps.finance.tasks import reconcile_actual_orders
    from apps.finance.models import FinanceAuditLog
    assert reconcile_actual_orders()['changed'] == 1
    assert reconcile_actual_orders()['changed'] == 0
    assert FinanceAuditLog.objects.filter(object_id=str(fee.pk),action='link').count() == 1
    linked = WarehouseFee.objects.get(pk=fee.pk)
    if case == 'same':
        assert linked.order_id == order.pk and not linked.source['order_unlinked']
        assert 'unlinked' not in linked.source['flags']
    else:
        assert linked.order_id is None and 'link_review' in linked.source['flags']
        assert linked.store_id == fee.store_id and linked.source['order_unlinked']
    assert linked.source['original_order_id'] == 'OD-900' and linked.amount == fee.amount
    assert WarehouseFee.objects.count() == 2


def test_reparse_registered_row_keeps_fee_and_marks_price_change(context):
    from apps.finance.warehouse_bill_uploads import normalize_rows
    from tests.test_fee_revisions import candidate
    client = context[0]
    job = actual(context)
    url = URL + str(job.pk) + '/'
    response = client.post(url, dict(operation='register', version=job.version, rows=[1],
                                    coverage_confirmed=True), format='json')
    assert response.status_code == 200
    job.refresh_from_db()
    fee = WarehouseFee.objects.get()
    def revised(*args):
        for row in normalize_rows(*args):
            if getattr(row, 'number', None) == 1:
                row.data['amount'] = '4.500000'
            yield row
    with patch('apps.finance.warehouse_bill_uploads.normalize_rows', side_effect=revised):
        candidate(client,job)
    revision = job.revisions.get()
    assert revision.counts.get('correction') == 1
    decision = dict(operation='adopt_revision',version=job.version,revision=revision.pk,reason='复核价格变化')
    assert client.post(url,decision,format='json').status_code == 200
    job.refresh_from_db()
    row = job.rows.get(number=1)
    assert row.status == 'error' and row.fee_id == fee.pk
    assert job.rows.get(number=2).status == 'valid'
    assert WarehouseFee.objects.get().amount == 4
    assert client.post(url,decision,format='json').status_code == 400
    with patch('apps.finance.warehouse_bill_uploads.normalize_rows', side_effect=revised):
        candidate(client,job)
    latest = job.revisions.get(state='review')
    assert latest.counts.get('correction') == 1
    WarehouseFee.objects.filter(pk=fee.pk).update(version=fee.version + 1, amount=5)
    response = client.post(url, dict(decision, version=job.version, revision=latest.pk), format='json')
    assert response.status_code == 400
    assert job.rows.get(number=1).status == 'error'


@pytest.mark.parametrize('kind', ['other', 'order'])
def test_positive_difference_adds_only_verified_preview(context, kind):
    client, user, store, warehouse = context
    job = actual(context, 'OD-900', total=82)
    url = URL + str(job.pk) + '/'
    assert job.summary['processing_difference'] == '72.000000'
    payload = dict(operation='review_difference', decision='add', version=job.version, kind=kind,
                   warehouse_id=warehouse.pk, reference='VOUCHER-1', fee_item='核实遗漏',
                   external_order_id='ORDER001' if kind == 'order' else '', amount='32.25', reason='仓库回函')
    for changes in [dict(reason=''), dict(amount='73'), dict(reference=''), dict(warehouse_id=-1),
                    dict(operation='allocate_difference')]:
        assert client.post(url, dict(payload, **changes), format='json').status_code == 400
    result = client.post(url, payload, format='json')
    assert result.status_code == 200, result.data
    job.refresh_from_db()
    assert job.summary['processing_difference'] == '39.750000'
    assert job.rows.get(number=1).status == 'error'
    row = job.rows.get(number=3)
    assert row.status == 'valid' and row.data['kind'] == kind
    assert not WarehouseFee.objects.exists()
    assert client.post(url, dict(payload, version=job.version), format='json').status_code == 400
    assert job.rows.count() == 3
    response = client.post(url, dict(operation='review_difference', version=job.version,
                           decision='check', reason='退回仓库查漏'), format='json')
    assert response.status_code == 200
    job.refresh_from_db()
    assert job.summary['processing_difference'] == '39.750000' and not WarehouseFee.objects.exists()
    response = client.post(url, dict(operation='register', rows=[3], coverage_confirmed=True,
                           version=job.version), format='json')
    assert response.status_code == 200, response.data
    assert WarehouseFee.objects.get().amount == 32.25


def test_manual_formal_survives_an_unrelated_preview_edit(context):
    client, _, store, _ = context
    job = actual(context, 'OD-123')
    url = URL + str(job.pk) + '/'
    response = client.post(url, dict(operation='assign', version=job.version, rows=[1], formal='ORDER001',
                                     reason='原单回函'), format='json')
    assert response.status_code == 200, response.data
    job.refresh_from_db()
    response = client.post(url, dict(operation='edit', version=job.version,
        rows=[dict(number=2, changes=dict(note='已核对'))], reason='备注'), format='json')
    assert response.status_code == 200, response.data
    row = job.rows.get(number=1)
    assert row.status == 'valid', row.error
    assert row.data['store_id'] == store.pk and row.data['external_order_id'] == 'ORDER001'
    assert row.source['original_order_id'] == 'OD-123' and row.source['assignment']['reason'] == '原单回函'
    assert not WarehouseFee.objects.exists()


def test_unknown_warehouse_in_mixed_bill_not_guessed(context):
    from apps.finance.warehouse_actual import prepare_bill
    _, user, store, wh = context
    other = type(wh).objects.create(tenant=user.tenant, code='W2', name='Other warehouse',
                                    country_code='PH', warehouse_type='third_party')
    facts = [dict(raw_store='错误店名', raw_warehouse=raw, country='PH') for raw in [wh.code, other.code, '']]
    prepare_bill(facts, [wh, other], {'warehouse_id':wh.pk})
    assert [f['billed_id'] for f in facts] == [wh.pk, other.pk, None]
    assert all(not f['raw_store'] for f in facts)


def test_assignment_refuses_wrong_platform_and_other_tenant(context):
    from tests.test_sales_management import create_scope
    client, _, store, _ = context
    job = actual(context, 'OD-900')
    url = URL + str(job.pk) + '/'
    row = job.rows.get(number=1)
    row.source['raw_platform'] = 'Lazada'
    row.save()
    _, _, foreign, _ = create_scope('foreign-fee')
    for target in (store, foreign):
        result = client.post(url, dict(operation='assign', version=job.version, rows=[1],
                            store_id=target.pk, reason='错误归属'),format='json')
        assert result.status_code == 400
    row.refresh_from_db()
    assert row.status == 'error' and 'assignment' not in row.source and not WarehouseFee.objects.exists()


def test_return_refund_and_cross_warehouse_do_not_reduce_charges(context):
    from apps.commerce.models import RefundReturn
    from apps.finance.warehouse_fee_services import create_fee, operate
    from tests.test_sales_management import create_run, NOW
    client, user, store, wh = context
    job = actual(context)
    order = SalesOrder.objects.get(store=store)
    other = type(wh).objects.create(tenant=user.tenant, code='Z2', name='Second warehouse',
                                    country_code='PH', warehouse_type='third_party')
    data = dict(job.rows.get(number=1).data, warehouse_id=other.pk, reference='OTHER-WH')
    earlier, _ = create_fee(user,data,action='import')
    operate(user,earlier.pk,'register',earlier.version)
    RefundReturn.objects.create(tenant=user.tenant, platform=store.platform, store=store, sales_order=order,
        source_run=create_run(user.tenant,'refund_return','after-preview'), external_return_id='AFTER-PREVIEW',
        case_type='return_refund', payload_hash='a'*64, raw_status='COMPLETED', normalized_status='completed',
        requested_at_utc=NOW, updated_at_utc=NOW, currency='PHP', refund_amount='20.0000')
    url = URL + str(job.pk) + '/'
    response = client.post(url,dict(operation='register',rows=[1],version=job.version,
                               coverage_confirmed=True),format='json')
    assert response.status_code == 200, response.data
    fee = WarehouseFee.objects.get(warehouse=wh)
    assert {'refund', 'return', 'cross_warehouse'} <= set(fee.source['flags'])
    assert sum(WarehouseFee.objects.values_list('amount',flat=True)) == 8
    assert WarehouseFee.objects.count() == 2


def test_bill_credit_needs_parent_and_voucher_before_registration(context):
    client, user, store, warehouse = context
    for right in ('view', 'create'):
        grant(user, 'finance.warehouse_fees.' + right)
    job = actual(context)
    client.post(URL+str(job.pk)+'/',dict(operation='register',version=job.version,
                rows=[1],coverage_confirmed=True), format='json')
    parent = WarehouseFee.objects.get()
    credit = actual(context, total=5, charge=-1, name='2026年9月菲律宾退费.xlsx')
    row = credit.rows.get(number=1)
    assert row.status == 'error' and row.data['amount'] == '-1.000000'
    assert credit.summary['processing_difference'] == '0.000000'
    url = URL + str(credit.pk) + '/'
    payload = dict(operation='bind_refund',version=credit.version, number=1, parent_id=parent.pk,
                   reference='WMS-RETURN',reason='仓库红单')
    for bad in [dict(reference=''), dict(parent_id=0), dict(reason=''), dict(number=2)]:
        assert client.post(url,dict(payload,**bad),format='json').status_code == 400
    response = client.post(url,payload,format='json')
    assert response.status_code == 200, response.data
    credit.refresh_from_db()
    assert credit.rows.get(number=1).status == 'valid' and WarehouseFee.objects.count() == 1
    response = client.post(url,dict(operation='register',version=credit.version,rows=[1],
                            coverage_confirmed=True),format='json')
    assert response.status_code == 200, response.data
    refund = WarehouseFee.objects.exclude(pk=parent.pk).get()
    assert refund.source['parent_id'] == parent.pk and refund.source['sha256'] == credit.file_hash
    assert refund.amount == -1 and refund.status == 'registered' and refund.store_id == store.pk
    assert sum(WarehouseFee.objects.values_list('amount',flat=True)) == 3


def test_temu_pause_resume_updates_registration_policy(context):
    from apps.finance.warehouse_actual import load_actual
    from types import SimpleNamespace
    from apps.masterdata.models import PlatformMaster
    client,user,store,wh = context
    temu = PlatformMaster.objects.create(tenant=user.tenant,code='temu-test',name='Temu',platform_type='temu')
    shop = type(store).objects.create(tenant=user.tenant,code='TEMU1PH',platform=temu,
        name='Temu PH',country_code='PH',currency='PHP',timezone='Asia/Manila')
    api='/api/finance/warehouse-fees/format-rules/'
    state=client.get(api).data['data']['temu_rule']
    assert state['active'] and state['available']
    lookup=SimpleNamespace(user=user,orders={},tracking={},bookings={})
    load_actual(lookup)
    assert lookup.temu_id == shop.pk
    payload=dict(operation='temu_rule',version=1,active=False,reason='渠道复核')
    assert client.post(api,payload,format='json').status_code==200
    load_actual(lookup)
    assert not lookup.temu_id
    assert client.post(api,payload,format='json').status_code==400
    assert client.post(api,dict(payload,active=True,version=2),format='json').status_code==200
    load_actual(lookup)
    assert lookup.temu_id==shop.pk and lookup.temu_version==3
