import pytest

from apps.finance.warehouse_bill_matching import apply_match, LocalOrderLookup
from tests.test_warehouse_bill_local_matching import setup_order, match, source
from tests.test_warehouse_bill_uploads import context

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


@pytest.mark.parametrize('country,code,label', [('PH','PH001','Weplay-PH'), ('MY','MY001','恒置')])
def test_partial_requires_independent_exact_evidence(country, code, label):
    import hashlib
    from django.utils import timezone
    from apps.masterdata.models import WarehouseMaster
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup, WarehouseOutboundLine
    user, store, order = setup_order()
    store.country_code = country
    store.save()
    order.normalized_status = 'completed'
    order.save()
    wh = WarehouseMaster.objects.create(tenant=user.tenant, country_code=country, code=code, name=label)
    row = OrderWarehouseLookup.objects.create(order=order, status='partial',
        checks=[{'warehouse':code,'status':'matched'}, {'warehouse':'other','status':'failed'}])
    data = dict(country=country, kind='order', external_order_id=order.external_order_id)
    ev = dict(warehouse=label, order=order.external_order_id)
    src = dict(source(order.external_order_id), order_warehouse=True, billing_evidence=ev)
    def check():
        return apply_match(LocalOrderLookup(user, [(data, src)]), data, src)
    assert check() and not data['warehouse_id']
    if country == 'PH':
        ev.update(sheet='极风订单', shipment=dict(parcel='P1', tracking='TRACK0001', store=store.code,
                  package_status='已发货', shipped='2026-11-02 12:00:00'))
    else:
        row.warehouse, row.snapshot = wh, {'warehouse_code':code}
        row.save()
        ev.update(sheet='仓库清单', document='OUT1', tracking='TRACK0001', billed='2026-11-02')
        line = WarehouseOutboundLine.objects.create(lookup=row, tenant=user.tenant, warehouse=wh,
            site_code=country, document='OUT1', document_key=hashlib.sha256(b'OUT1').hexdigest(),
            identity_key='one', shipped_at=timezone.now(), quantity=1)
    assert not check()
    assert data['warehouse_id'] == wh.pk
    assert not check()
    row.checks = [{'warehouse':'OTHER', 'status':'matched'}]
    row.save()
    assert check() and not data['warehouse_id']
    row.checks = []
    row.save()
    if country == 'PH':
        ev['multiple_shipments'] = True
        assert check() and not data['warehouse_id']
        ev.pop('multiple_shipments')
        for field in ['tracking', 'shipped', 'parcel', 'package_status']:
            original = ev['shipment'].pop(field)
            assert check() and not data['warehouse_id']
            ev['shipment'][field] = original
        ev['shipment']['store'] = 'different'
    else:
        line.delete()
    assert check() and not data['warehouse_id']
    row.refresh_from_db()
    assert row.status == 'partial'


def test_bridge_requires_unique_outbound_and_excludes_another_bill():
    from apps.finance.warehouse_fee_models import WarehouseBillRow, WarehouseBillUpload
    user, store, order = setup_order()
    store.country_code = 'MY'
    store.save()
    order.normalized_status = 'completed'
    order.save()
    external = order.external_order_id
    fact = dict(country='MY', kind='order', external_order_id=external,
                unlinked_documents={'OUT1': ('仓库清单', 5)})
    data = dict(country='MY', kind='order', external_order_id=external)
    lookup = LocalOrderLookup(user, [(data, source(external))])
    lookup.use_order_warehouse = True
    lookup.billing_warehouses['MY', 'MY001'] = 101
    lookup.warehouse_states[order.pk] = ('pending', 101)
    lookup.warehouse_checks[order.pk] = ('MY001', [])
    lookup.outbound[order.pk].add((101, 'MY', 'OUT1'))
    lookup.document_owners[101, 'OUT1'].add(order.pk)
    lookup.bind_documents([fact], 'original')
    src = dict(source(external), order_warehouse=True, sha256='original',
               billing_evidence=fact['billing_evidence'])
    assert not apply_match(lookup, data, src)
    assert data['warehouse_id'] == 101
    lookup.document_owners[101, 'OUT1'].add(order.pk + 1)
    assert apply_match(lookup, data, src)
    lookup.document_owners[101, 'OUT1'].remove(order.pk + 1)
    job = WarehouseBillUpload.objects.create(tenant=user.tenant, uploaded_by=user, file_hash='other')
    WarehouseBillRow.objects.create(upload=job, number=1, data=data)
    lookup.check_bridges([(data, src)])
    assert apply_match(lookup, data, src) and not data['warehouse_id']


def test_hold_is_scoped_to_tenant_file_and_survives_refresh(settings, tmp_path):
    from apps.finance.warehouse_bill_uploads import private_root, review_holds
    from types import SimpleNamespace
    settings.BASE_DIR = tmp_path
    user, store, order = setup_order()
    digest = '1' * 64
    path = private_root() / 'review' / str(user.tenant_id)
    path.mkdir(parents=True)
    (path / (digest + '.json')).write_text('{"fees":{"2":"hold"}}', encoding='utf-8')
    assert not review_holds(SimpleNamespace(tenant_id=user.tenant_id + 1), digest)
    assert not review_holds(user, '2' * 64)
    data = dict(country='PH', kind='order', external_order_id=order.external_order_id)
    src = dict(source(order.external_order_id), review_hold=review_holds(user, digest)['fees']['2'])
    assert apply_match(LocalOrderLookup(user, [(data, src)]), data, src) == 'hold'


@pytest.mark.parametrize('package,delta,expected', [
    ('9', None, '包裹已取消'), ('7', 60, '取消后发货'), ('7', -60, '先发货后取消'),
    ('7', None, '取消订单收费待核'), ('7', 0, '取消订单收费待核')])
def test_cancelled_order_never_passes_on_matched_warehouse(package, delta, expected):
    from datetime import timedelta
    from django.utils import timezone
    from apps.masterdata.models import WarehouseMaster
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    user, store, order = setup_order()
    order.normalized_status = 'cancelled'
    order.cancelled_at_utc = timezone.now()
    order.save()
    wh = WarehouseMaster.objects.create(tenant=user.tenant, country_code='PH', code='PH001', name='Weplay')
    pkg = {'status': package}
    if delta is not None:
        pkg['shipped_at_utc'] = (order.cancelled_at_utc + timedelta(seconds=delta)).isoformat()
    OrderWarehouseLookup.objects.create(order=order, status='matched', warehouse=wh,
                                        snapshot={'packages':[pkg]})
    data = dict(country='PH', kind='order', external_order_id=order.external_order_id, warehouse_id=wh.pk)
    src = dict(source(order.external_order_id), order_warehouse=True,
               billing_evidence=dict(warehouse='Weplay-PH', order=order.external_order_id))
    for _ in range(2):
        assert expected in apply_match(LocalOrderLookup(user, [(data, src)]), data, src)
        assert not data['warehouse_id'] and data['store_id'] == store.pk


def test_reviewed_warehouse_must_still_match_tracking_and_all_checks():
    from apps.masterdata.models import WarehouseMaster
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    user, store, order = setup_order()
    store.country_code = 'MY'
    store.save()
    order.normalized_status = 'completed'
    order.save()
    wh = WarehouseMaster.objects.create(tenant=user.tenant, country_code='MY', code='MY002', name='世洋')
    row = OrderWarehouseLookup.objects.create(order=order, status='matched', warehouse=wh,
        checks=[dict(warehouse='MY002',status='matched'),dict(warehouse='MY001',status='not_found')],
        snapshot={'warehouse_code':'MY002','packages':[{'tracking_no':'TRACK1234','status':'SHIPPED',
                                                       'shipped_at_utc':'2026-11-01T09:00:00Z'}]})
    data = dict(country='MY', kind='order', external_order_id=order.external_order_id)
    src = dict(source(order.external_order_id), order_warehouse=True,
               warehouse_review={'warehouse':'MY002','excluded':['MY001']},
               billing_evidence=dict(warehouse='SA_01', order=order.external_order_id, tracking='TRACK1234'))
    def check():
        return apply_match(LocalOrderLookup(user, [(data, src)]), data, src)
    assert not check()
    row.checks[1]['status'] = 'failed'
    row.save()
    assert check() and not data['warehouse_id']
    row.checks[1]['status'] = 'not_found'
    row.snapshot['packages'][0]['tracking_no'] = 'OTHER'
    row.save()
    assert check() and not data['warehouse_id']


@pytest.mark.parametrize('hold', ['拦截：仓库发货时间晚于平台取消时间',
                                  {'warehouse':'MY002', 'excluded':['MY001','MY003']}])
def test_manual_warehouse_cannot_bypass_review(context, monkeypatch, hold):
    from tests.test_warehouse_file_registration import upload
    from apps.finance import warehouse_bill_uploads
    monkeypatch.setattr(warehouse_bill_uploads, 'review_holds', lambda *args: {'订单明细':{'2':hold}})
    row = upload(context).rows.get(number=1)
    assert row.status == 'error' and row.source['review_hold'] in row.error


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
