import pytest

from apps.finance.warehouse_bill_matching import apply_match, LocalOrderLookup
from tests.test_warehouse_bill_local_matching import setup_order, match, source

pytestmark = pytest.mark.django_db
BOOKING = '260831AASP4PQIW2JDM'


def test_details_booking_without_inline_payload():
    user, store, order = setup_order()
    order.source_details = {'booking_sn': BOOKING}
    order.save()
    assert match(user, BOOKING)['order_id'] == order.pk


def test_exact_billing_warehouse_does_not_change_fulfillment():
    from apps.masterdata.models import WarehouseMaster
    user, store, order = setup_order()
    wh = WarehouseMaster.objects.create(tenant=user.tenant, country_code='PH', code='PH001', name='菲律宾Weplay（极风）')
    data = dict(country='PH', kind='order', external_order_id=order.external_order_id)
    s = dict(source(order.external_order_id), order_warehouse=True,
             billing_evidence={'warehouse': 'Weplay-PH', 'order': order.external_order_id})
    lookup = LocalOrderLookup(user, [(data, s)])
    assert not apply_match(lookup, data, s)
    assert data['warehouse_id'] == wh.pk
    assert not lookup.warehouse_results
    lookup.warehouse_states[order.pk] = ('conflict', None)
    assert apply_match(lookup, data, s)
    assert data['warehouse_id'] is None


def test_indexed_external_archive_revalidation_and_conflict(monkeypatch):
    from django.core.management import call_command
    from apps.finance.management.commands import index_fee_bookings
    from apps.finance.warehouse_fee_models import WarehouseBookingReference
    from apps.integrations.models import SyncRawEnvelope
    from apps.integrations.raw_services import payload_digest
    from tests.test_sales_management import create_order

    user, store, order = setup_order()
    payload = {'response': {'order_list': [{'order_sn': order.external_order_id, 'booking_sn': BOOKING}]}}
    env = SyncRawEnvelope.objects.create(tenant=user.tenant, sync_run=order.source_run,
        store=store, platform='shopee', endpoint='/api/v2/order/get_order_detail',
        sequence=1, payload={}, payload_hash=payload_digest(payload))
    monkeypatch.setattr(index_fee_bookings, 'load_raw_payload', lambda obj: payload)
    for _ in range(2):
        call_command('index_fee_bookings', tenant=user.tenant_id, first_envelope=env.pk, last_envelope=env.pk)
    assert WarehouseBookingReference.objects.count() == 1
    assert match(user, BOOKING)['order_id'] == order.pk
    second = create_order(user.tenant, store, 'second')
    second.source_details = {'booking_sn': BOOKING}
    second.save()
    assert match(user, BOOKING)['status'] == 'ambiguous'


@pytest.mark.parametrize('status,package', [('pending', '已发货'), ('cancelled', '已发货'), ('completed', '已取消')])
def test_reservation_review_survives_rematch(status, package):
    user, store, order = setup_order()
    order.source_details = {'booking_sn': BOOKING}
    order.normalized_status = status
    order.save()
    data = dict(country='PH', kind='order', external_order_id=BOOKING)
    s = dict(source(BOOKING), order_warehouse=True, lookup_numbers=True,
             billing_evidence=dict(warehouse='Weplay-PH', order=BOOKING, package_status=package))
    for _ in range(2):
        lookup = LocalOrderLookup(user, [(data, s)])
        lookup.billing_warehouses['PH', 'PH001'] = 123
        assert '预约单' in apply_match(lookup, data, s)
        assert data['store_id'] == store.pk and not data['warehouse_id']


def test_tracking_alone_cannot_confirm_billed_booking():
    from tests.test_warehouse_bill_local_matching import archive
    user, store, order = setup_order()
    order.normalized_status = 'completed'
    order.save()
    archive(order, 'TRACK0001')
    data = dict(country='PH', kind='order', external_order_id=BOOKING)
    s = dict(source(BOOKING, ['TRACK0001']), order_warehouse=True, lookup_numbers=True,
             billing_evidence=dict(warehouse='Weplay-PH', order=BOOKING))
    assert '仅有物流关联' in apply_match(LocalOrderLookup(user, [(data, s)]), data, s)
    assert data['warehouse_id'] is None


def test_aux_sheet_requires_exact_reference_and_handles_conflicts():
    from apps.finance.warehouse_billing_evidence import attach_billing_evidence
    class Reader:
        sheets = ['极风订单']
        oversized = set()

        def rows(self, *args, **kwargs):
            yield 1, dict(A='平台订单号', B='仓库名称', C='运单号', D='包裹状态')
            yield 2, dict(A=BOOKING, B='Weplay-PH', C='TRACK00001', D='已发货')
            yield 3, dict(A=BOOKING, B='other', C='TRACK00002', D='已发货')

    facts = [dict(kind='order', external_order_id=x) for x in (BOOKING, 'other')]
    attach_billing_evidence(Reader(), facts)
    assert facts[0]['billing_evidence']['conflict']
    assert 'billing_evidence' not in facts[1]
