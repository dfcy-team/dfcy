from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.commerce.models import SalesOrder
from .registration_models import OrderRegistration


def pending_refunds():
    return OrderRegistration.objects.filter(
        Q(snapshot__historical_backfill=True) | Q(snapshot__daily_refund=True),
        kind="gcash", status__in=("draft", "registered"), deleted_at__isnull=True,
        order__isnull=True, payload__type="refund",
        snapshot__has_key="pending_order_number",
    )


@transaction.atomic
def link_refund(pk, order):
    from .registration_services import audit
    row = pending_refunds().select_for_update().filter(
        pk=pk, tenant_id=order.tenant_id, store_id=order.store_id,
    ).first()
    if not row or row.snapshot["pending_order_number"] != order.external_order_id:
        return False
    row.order = order
    row.version += 1
    row.save(update_fields=["order", "version", "updated_at"])
    audit(row, row.requested_by, "auto_bind_order", reason=f"系统按原始订单号自动关联 #{order.pk}")
    return True


@receiver(post_save, sender=SalesOrder)
def on_new_order(sender, instance, created, raw=False, **kwargs):
    if not created or raw:
        return
    rows = pending_refunds().filter(tenant_id=instance.tenant_id, store_id=instance.store_id,
                                    snapshot__pending_order_number=instance.external_order_id)
    for pk in rows.values_list("pk", flat=True):
        link_refund(pk, instance)
