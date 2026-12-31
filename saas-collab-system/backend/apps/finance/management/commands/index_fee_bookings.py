"""Build the local Shopee booking index from existing verified archives only."""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.finance.warehouse_bill_matching import booking_pairs
from apps.finance.warehouse_fee_models import WarehouseBookingReference
from apps.integrations.models import SyncRawEnvelope
from apps.integrations.raw_services import load_raw_payload, payload_digest


class Command(BaseCommand):
    help = '索引指定租户已有的 Shopee 历史订单响应，不发起订单采集'

    def add_arguments(self, parser):
        parser.add_argument('--tenant', type=int, required=True)
        parser.add_argument('--first-envelope', type=int, required=True)
        parser.add_argument('--last-envelope', type=int, required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        tenant = options['tenant']
        lo, hi = options['first_envelope'], options['last_envelope']
        if not 0 < lo <= hi:
            raise CommandError('原始响应范围无效')
        envelopes = SyncRawEnvelope.objects.filter(
            tenant_id=tenant, store__tenant_id=tenant, store__platform__platform_type='shopee',
            platform='shopee', sync_run__sync_job__resource_type='sales_order',
            pk__range=(lo, hi)).order_by('pk')
        pages = pairs = created = 0
        pending = {}
        for envelope in envelopes.iterator(chunk_size=100):
            payload = load_raw_payload(envelope)
            if not isinstance(payload, dict) or payload_digest(payload) != envelope.payload_hash:
                raise CommandError(f'原始响应 {envelope.pk} 摘要校验失败')
            pages += 1
            for booking, external in booking_pairs(payload):
                if len(external) > 191:
                    raise CommandError(f'原始响应 {envelope.pk} 的正式订单号超长')
                pairs += 1
                pending.setdefault((envelope.store_id, booking, external), envelope.pk)
                if len(pending) >= 500:
                    created += self.write_verified(pending)
                    pending.clear()
        if pending:
            created += self.write_verified(pending)
        return f'已核验 {pages} 页历史订单响应，关系 {pairs}，新增 {created}，重复 {pairs - created}'

    @staticmethod
    def write_verified(pending):
        refs = WarehouseBookingReference.objects.filter(
            store_id__in={key[0] for key in pending}, booking__in={key[1] for key in pending})

        def existing():
            return set(refs.values_list('store_id', 'booking', 'external_order_id'))

        missing = pending.keys() - existing()
        if missing:
            WarehouseBookingReference.objects.bulk_create([
                WarehouseBookingReference(store_id=store, booking=booking, external_order_id=external,
                                          envelope_id=pending[store, booking, external])
                for store, booking, external in sorted(missing)
            ])
            if pending.keys() - existing():
                raise CommandError('预约单索引写入后核对失败，本段已中止')
        return len(missing)
