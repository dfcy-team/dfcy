from django.core.management.base import BaseCommand

from apps.commerce.models import SalesOrder
from apps.sales_management.gcash_links import link_refund, pending_refunds


class Command(BaseCommand):
    help = "核对批量同步、恢复及并发补录后尚未关联的历史退款，不发起平台采集"

    def handle(self, **options):
        count = 0
        for row in pending_refunds().only("pk", "tenant_id", "store_id", "snapshot").iterator():
            matches = SalesOrder.objects.filter(tenant_id=row.tenant_id, store_id=row.store_id,
                                                external_order_id=row.snapshot["pending_order_number"])
            candidates = list(matches[:2])
            if len(candidates) == 1 and link_refund(row.pk, candidates[0]):
                count += 1
        self.stdout.write(str(count))
