from django.conf import settings

from .models import LazadaRule
from .plans import Conflict


def enabled():
    return (settings.FLASH_SALES_LIVE_ENABLED and settings.LAZADA_FLASH_LIVE_ENABLED
            and getattr(settings, "RPA_LAZADA_FLASH_LIVE_ENABLED", False))


def lock_rules(tenant, ids):
    from .rpa_adapter import OPEN, Task, service
    if not enabled() or not callable(getattr(service(), "create_live_task", None)):
        raise Conflict("正式执行尚未开放，可在编辑中预览。")
    rules = {r.store_id: r for r in LazadaRule.objects.select_for_update().filter(
        tenant_id=tenant, store_id__in=ids, run_state="enabled").order_by("store_id")}
    if len(rules) != len(ids):
        raise Conflict("请先保存并启用所有选中店铺的配置。")
    # Historical read-only failures can retain manual_required after station release.
    pending = Task.objects.filter(tenant_id=tenant, store_id__in=ids, state__in=OPEN)
    if pending.exclude(state="manual_required", reason="PAGE_CHANGED", receipt_id__gt="",
                       rpa_task__in=preview_receipts(tenant, ids)).exists():
        raise Conflict("店铺有未结束的任务，请先查看执行记录。")
    return rules


def preview_receipts(tenant, ids):
    from apps.rpa.models import RPATask
    return RPATask.objects.filter(tenant_id=tenant, store_id__in=list(map(str, ids)), protocol_version=2,
        task_type="lazada_flash_preview", execution_mode="dry_run", status="manual_required",
        delivery_state="delivered", claimed_by__isnull=True, manual_assigned_at__isnull=True).values("pk")
