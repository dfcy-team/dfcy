from decimal import Decimal

import pytest

from apps.finance.warehouse_fee_models import WarehouseFee
from tests.test_warehouse_fees import context, local_order, action, create


@pytest.mark.django_db
def test_refund_voucher_limits_and_original_protection(context):
    local_order(context)
    original = action(context, create(context, amount='3.30'), 'register').data['data']
    payload = dict(amount='-1', reference='RETURN-1', bill_month='2026-09', reason='仓库账单已核实')
    result = action(context, original, 'refund', **payload)
    assert result.status_code == 201, result.data
    refund = result.data['data']
    assert refund['status'] == 'draft' and refund['source']['parent_id'] == original['id']
    assert action(context, original, 'refund', **payload).status_code == 200
    for changes in [dict(amount='-1.10'),dict(amount='-2.31',reference='RETURN-2'),
                    dict(reason=''),dict(amount='1.00'),dict(bill_month='2026-10')]:
        assert action(context, original, 'refund', **{**payload, **changes}).status_code == 400
    assert action(context, refund, 'register').status_code == 200
    assert action(context, original, 'void', reason='冲正').status_code == 400
    assert action(context, original, 'correct', changes={'amount':'0.99'}, reason='降额').status_code == 400
    assert WarehouseFee.objects.get(pk=original['id']).amount == Decimal('3.30')
    assert sum(WarehouseFee.objects.filter(status='registered').values_list('amount',flat=True)) == Decimal('2.30')


@pytest.mark.django_db
def test_pasted_selection_only_and_repeat_against_single(context):
    from apps.finance.warehouse_fee_import import fields_for
    from tests.test_warehouse_fees import payload, URL
    local_order(context)
    client, _, store, wh, _ = context
    fields = fields_for('order')
    lines = ['\t'.join(label for _, label in fields)]
    for voucher, amount in [('A', '3.30'), ('B', '4.50'), ('C', '')]:
        row = dict(payload(context, amount=amount, reference=voucher), warehouse_code=wh.code, store_code=store.code)
        lines.append('\t'.join(row.get(k,'') for k, _ in fields))
    request = dict(kind='order', pasted='\n'.join(lines))
    result = client.post(URL+'import/', request, format='multipart')
    assert result.status_code == 200, result.data
    preview = result.data['data']
    assert [x['status'] for x in preview['results']] == ['valid','valid','error']
    assert not WarehouseFee.objects.exists()
    request.update(confirm='true',sha256=preview['sha256'],selected='[2]')
    result = client.post(URL+'import/',request,format='multipart')
    assert result.status_code == 200, result.data
    assert [r['status'] for r in result.data['data']['results']] == ['created','skipped','error']
    assert WarehouseFee.objects.get().status == 'draft'
    repeated = client.post(URL, payload(context, amount='3.30',reference='A'),format='json')
    assert repeated.status_code == 200 and WarehouseFee.objects.count() == 1


@pytest.mark.django_db
def test_order_related_fees_respect_view_scope(context):
    from tests.test_warehouse_fees import URL, DataScope, user_for, client_for, grant
    client, user, _, wh, _ = context
    local_order(context)
    a = create(context, reference='FEE-1')
    other = type(wh).objects.create(tenant=user.tenant, code='W2', name='Other warehouse',
                                    country_code='PH', warehouse_type='third_party')
    b = create(context, reference='FEE-2', warehouse_id=other.pk)
    path = URL + str(a['id']) + '/'
    assert [r['id'] for r in client.get(path).data['data']['related_fees']] == [b['id']]
    viewer = user_for(user.tenant, 'one-warehouse')
    grant(viewer, 'finance.warehouse_fees.view', DataScope.ScopeType.CUSTOM, {'warehouse_ids': [wh.pk]})
    limited = client_for(viewer)
    assert limited.get(path).data['data']['related_fees'] == []
    assert limited.get(URL + str(b['id']) + '/').status_code == 404
    assert limited.post(URL + str(a['id']) + '/refund/', {}, format='json').status_code == 403


@pytest.mark.django_db
def test_formal_number_platform_and_signed_export(context):
    import csv
    import io
    from tests.test_warehouse_fees import URL
    client, _, store, _, _ = context
    draft = create(context, reference='SINGLE')
    row = client.get(URL).data['data']['results'][0]
    assert row['formal_order_number'] == '' and row['platform'] == store.platform.platform_type
    assert row['external_order_id'] == 'NOT-LOCAL-YET'
    order = local_order(context)
    linked = action(context, draft, 'link').data['data']
    parent = action(context, linked, 'register').data['data']
    refund = action(context, parent, 'refund', amount='-1', reference='NEG-1', bill_month='2026-09',
                    reason='退费凭证').data['data']
    assert action(context, refund, 'register').status_code == 200
    order_data = client.get(f"{URL}{parent['id']}/").data['data']
    assert order_data['formal_order_number'] == order.external_order_id
    output = client.get(URL+'export/', {'platform':store.platform.platform_type, 'status':'registered'})
    records = list(csv.DictReader(io.StringIO(output.content.decode('utf-8-sig'))))
    assert len(records) == 2 and sum(Decimal(r['金额']) for r in records) == Decimal('1.40')
    assert all(r['平台订单号'] == order.external_order_id and r['平台'] == store.platform.platform_type for r in records)
