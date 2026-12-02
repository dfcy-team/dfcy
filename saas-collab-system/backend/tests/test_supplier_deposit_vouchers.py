from io import BytesIO
from unittest.mock import patch
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from apps.supply_chain.models import SupplierDepositEntry, PaymentVoucher, PaymentRecord
from apps.supply_chain.payment_voucher_storage import VoucherStorageError
from tests.test_supply_chain_v2_foundation import world, internal_user, confirmed_order
from tests.test_supply_chain_v2_logistics import BASE, client, write


def image():
    output = BytesIO()
    Image.new('RGB', (2, 2)).save(output, format='PNG')
    return SimpleUploadedFile('proof.png', output.getvalue(), content_type='image/png')


def setup(world):
    actor = internal_user(world)
    order = confirmed_order(world, actor)
    api = client(actor)
    row = write(api, 'supplier-deposits/', {'kind':'deposit', 'supplier_id':order.supplier_id,
        'currency':'USD', 'amount':'20', 'date':'2026-10-12', 'reference':'VOUCHER-TEST'}, 'deposit')
    assert row.status_code == 200, row.data
    return actor, api, row.data['data']['id']


def test_upload_backfill_replay_and_balance_unchanged(world):
    actor, api, pk = setup(world)
    route = BASE + f'supplier-deposits/{pk}/vouchers/'
    before = list(SupplierDepositEntry.objects.values())
    balances = api.get(BASE + 'supplier-deposits/').data['data']['groups']
    first = api.post(route, {'file':image()}, format='multipart', HTTP_IDEMPOTENCY_KEY='proof')
    assert first.status_code == 201, first.data
    replay = api.post(route, {'file':image()}, format='multipart', HTTP_IDEMPOTENCY_KEY='proof')
    assert replay.status_code == 200 and replay.data == first.data
    assert PaymentVoucher.objects.count() == 1 and PaymentRecord.objects.count() == 0
    assert list(SupplierDepositEntry.objects.values()) == before
    assert api.get(BASE+'supplier-deposits/').data['data']['groups'] == balances
    listing = api.get(route)
    assert listing.status_code == 200 and len(listing.data['data']) == 1
    download = api.get(listing.data['data'][0]['download_url'])
    assert download.status_code == 200 and download['Cache-Control'] == 'private, no-store'
    denied = client(internal_user(world, 'own-only-vouchers', scope='own'))
    assert denied.get(route).status_code == 404
    assert denied.post(route, {'file':image()}, format='multipart', HTTP_IDEMPOTENCY_KEY='denied').status_code == 404
    assert denied.get(listing.data['data'][0]['download_url']).status_code == 404


def test_invalid_file_financial_fields_and_storage_retry(world):
    actor, api, pk = setup(world)
    route = BASE + f'supplier-deposits/{pk}/vouchers/'
    assert api.post(route, {'file':SimpleUploadedFile('bad.png', b'invalid')}, format='multipart', HTTP_IDEMPOTENCY_KEY='bad').status_code == 400
    assert api.post(route, {'file':image(), 'amount':'99'}, format='multipart', HTTP_IDEMPOTENCY_KEY='mutate').status_code == 400
    with patch('apps.supply_chain.payment_vouchers.store_content', side_effect=VoucherStorageError('unavailable')):
        failed = api.post(route, {'file':image()}, format='multipart', HTTP_IDEMPOTENCY_KEY='retry')
    assert failed.status_code == 503 and not PaymentVoucher.objects.exists()
    success = api.post(route, {'file':image()}, format='multipart', HTTP_IDEMPOTENCY_KEY='retry')
    assert success.status_code == 201
    assert SupplierDepositEntry.objects.count() == 1 and PaymentVoucher.objects.count() == 1
