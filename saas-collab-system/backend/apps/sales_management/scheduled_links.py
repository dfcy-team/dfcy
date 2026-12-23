"""The age limit applies only to scheduled reconciliation."""
from calendar import monthrange
from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from apps.commerce.models import SalesOrder
from .gcash_links import link_refund, pending_refunds
from .promotion_expenses import bind_expense, pending_expenses


def cutoff(zone, now):
    local = now.astimezone(ZoneInfo(zone))
    year, month = divmod(local.year * 12 + local.month - 5, 12)
    month += 1
    day = min(local.day, monthrange(year, month)[1])
    return datetime(year, month, day, tzinfo=local.tzinfo)


def _matches(rows, now):
    groups = {}
    for row in rows.filter(store__isnull=False).select_related("store").iterator():
        number = (row.snapshot.get("pending_order_number") if row.kind == "gcash"
                  else row.payload.get("unlinked_number"))
        if number:
            key = (row.tenant_id, row.store_id, row.store.timezone)
            groups.setdefault(key, {}).setdefault(number, []).append(row.pk)
    for (tenant, store, zone), numbers in groups.items():
        orders = SalesOrder.objects.filter(tenant_id=tenant, store_id=store,
            external_order_id__in=list(numbers), created_at_utc__gte=cutoff(zone, now))
        for order in orders.iterator():
            for pk in numbers.get(order.external_order_id, []):
                yield pk, order


def reconcile_expenses(now=None):
    return sum(bind_expense(order) for _, order in _matches(pending_expenses(), now or timezone.now()))


def reconcile_gcash(now=None):
    return sum(link_refund(pk, order) for pk, order in _matches(pending_refunds(), now or timezone.now()))
