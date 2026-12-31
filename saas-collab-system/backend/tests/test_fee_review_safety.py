import hashlib

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.exceptions import ValidationError

from apps.finance import warehouse_bill_uploads as bills
from apps.finance.warehouse_bill_parser import BillError
from apps.finance.warehouse_fee_models import WarehouseBookingReference, WarehouseFee
from apps.finance.warehouse_file_registration import confirm_rows
from apps.integrations.models import SyncRawEnvelope
from apps.integrations.raw_services import payload_digest
from tests.test_warehouse_bill_local_matching import setup_order
from tests.test_warehouse_bill_uploads import context
from tests.test_warehouse_file_registration import upload

pytestmark = pytest.mark.django_db


def test_required_review_lost_or_substituted(context, monkeypatch):
    job = upload(context)
    user = context[1]
    body = b'{"fees":{"2":"hold"}}'
    selector = hashlib.sha256(f'{user.tenant_id}:{job.file_hash}'.encode()).hexdigest()
    monkeypatch.setattr(bills, 'REQUIRED_REVIEWS', {selector: hashlib.sha256(body).hexdigest()})
    assert bills.review_holds(user, 'b' * 64) == {}
    path = bills.private_root() / 'review' / str(user.tenant_id) / (job.file_hash + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(version=job.version, rows=[1], coverage_confirmed=True, difference_confirmed=True)
    for data in [None, b'{}', b'bad json']:
        if data:
            path.write_bytes(data)
        with pytest.raises(BillError, match='复核'):
            bills.review_holds(user, job.file_hash)
        with pytest.raises(ValidationError, match='复核'):
            confirm_rows(user, job, payload)
    path.write_bytes(body)
    assert bills.review_holds(user, job.file_hash)['fees']['2'] == 'hold'
    with pytest.raises(ValidationError, match='重新解析'):
        confirm_rows(user, job, payload)
    assert not WarehouseFee.objects.exists()


def test_index_rollback_replay_and_count_verification(monkeypatch):
    from io import StringIO
    from apps.finance.management.commands import index_fee_bookings as cmd
    user, store, order = setup_order()
    payload = [{'booking_sn': f'260901AAS{i:010d}', 'order_sn': str(i)} for i in range(501)]
    def envelope(seq, data):
        return SyncRawEnvelope.objects.create(tenant=user.tenant, store=store, platform='shopee',
            sync_run=order.source_run, endpoint='orders', sequence=seq, payload={}, payload_hash=payload_digest(data))
    first = envelope(1, {'orders': payload})
    last = envelope(2, {'orders': [payload[0]]})
    pages = {first.pk: {'orders': payload}, last.pk: {}}
    monkeypatch.setattr(cmd, 'load_raw_payload', lambda obj: pages[obj.pk])
    def run():
        stream = StringIO()
        call_command('index_fee_bookings', tenant=user.tenant_id, first_envelope=first.pk,
                     last_envelope=last.pk, stdout=stream)
        return stream.getvalue()
    with pytest.raises(CommandError, match='摘要'):
        run()
    assert not WarehouseBookingReference.objects.exists()
    pages[last.pk] = {'orders': [payload[0]]}
    with monkeypatch.context() as patch:
        patch.setattr(WarehouseBookingReference.objects, 'bulk_create', lambda *a, **kw: [])
        with pytest.raises(CommandError, match='核对'):
            run()
    assert '新增 501，重复 1' in run()
    assert '新增 0，重复 502' in run()
    assert WarehouseBookingReference.objects.count() == 501
