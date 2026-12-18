"""Build the local Shopee booking index from existing verified archives only."""
from django.core.management.base import BaseCommand, CommandError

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

    def handle(self, *args, **options):
        tenant = options['tenant']
        lo, hi = options['first_envelope'], options['last_envelope']
        if not 0 < lo <= hi:
            raise CommandError('原始响应范围无效')
        envelopes = SyncRawEnvelope.objects.filter(
            tenant_id=tenant, store__tenant_id=tenant, store__platform__platform_type='shopee',
            platform='shopee', sync_run__sync_job__resource_type='sales_order',
            pk__range=(lo, hi)).order_by('pk')
        pages = 0
        pending = []
        for envelope in envelopes.iterator(chunk_size=100):
            payload = load_raw_payload(envelope)
            if not isinstance(payload, dict) or payload_digest(payload) != envelope.payload_hash:
                raise CommandError(f'原始响应 {envelope.pk} 摘要校验失败')
            pages += 1
            for booking, external in set(booking_pairs(payload)):
                if len(external) > 191:
                    raise CommandError(f'原始响应 {envelope.pk} 的正式订单号超长')
                pending.append(WarehouseBookingReference(store_id=envelope.store_id,
                    booking=booking, external_order_id=external, envelope_id=envelope.pk))
            if len(pending) >= 500:
                WarehouseBookingReference.objects.bulk_create(pending, ignore_conflicts=True)
                pending.clear()
        WarehouseBookingReference.objects.bulk_create(pending, ignore_conflicts=True)
        self.stdout.write(f'已核验 {pages} 页历史订单响应')
