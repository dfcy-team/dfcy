"""One scoped notification per completed execution. No price task is requeued here."""
from collections import Counter
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from apps.integrations.models import FeishuConnection, FeishuIdentity, FeishuOperation
from .models import Batch
from .permissions import require_stores

KIND = "discount_execution"
SOURCES = ("quick", "quick_check", "restore")


def operations(ids):
    return FeishuOperation.objects.filter(operation_type=KIND, reference_type="discount_batch",
                                          reference_id__in=[str(pk) for pk in ids])


def status_for(ids):
    return dict(operations(ids).values_list("reference_id", "status"))


def after_finish(pk):
    transaction.on_commit(lambda: schedule(pk), robust=True)


def schedule(pk):
    with transaction.atomic():
        batch = Batch.objects.select_for_update().filter(pk=pk, source__in=SOURCES).first()
        if not batch or batch.status in ("queued", "running") or operations([pk]).exists():
            return
        op = FeishuOperation.objects.create(tenant_id=batch.tenant_id, operation_type=KIND,
            reference_type="discount_batch", reference_id=str(pk))
    dispatch(op, 0)


def dispatch(op, delay):
    from .tasks import notify_executor
    try:
        notify_executor.apply_async(args=[op.reference_id], queue="shopee-flash", countdown=delay, retry=False)
    except Exception:
        FeishuOperation.objects.filter(pk=op.pk, status="pending").update(status="failed", error_code="QUEUE_FAILED")


def content(batch):
    codes, counts = set(), Counter()
    for code, status, n in batch.attempts.values_list("store__code", "status").annotate(n=Count("id")):
        codes.add(code)
        counts[status] += n
    labels = {"succeeded":"成功", "noop":"无需修改", "failed":"失败", "changed":"来源变化",
              "uncertain":"待核对", "blocked":"阻止", "skipped":"未匹配", "conflict":"冲突",
              "dispatch_failed":"投递失败", "partial":"部分完成"}
    name = {"shopee":"Shopee", "tiktok":"TikTok", "lazada":"Lazada"}[batch.platform]
    action = "价格恢复" if batch.source == "restore" else "快速改价"
    state = labels.get(batch.status, batch.status)
    if batch.source == "quick_check":
        detail = "店铺核对未完成，未进入改价阶段"
    else:
        detail = " · ".join(f"{labels.get(s,s)} {n}" for s,n in sorted(counts.items()))
    duration = int(((batch.finished_at or timezone.now()) - batch.created_at).total_seconds())
    query = urlencode(dict(activity="discount", platform=batch.platform, tab="records", batch=batch.pk))
    base = settings.SUPPLY_NOTIFICATION_PUBLIC_BASE_URL.rstrip("/")
    return {"text": f"{name} {action} · {state}\n{'、'.join(sorted(codes))}\n{detail}\n耗时 {duration} 秒 · 批次 {batch.pk}\n{base}/marketing/campaigns?{query}"}


def deliver(pk):
    from apps.integrations.feishu_delivery import FeishuMessageService, active_user
    from .domain import digest
    with transaction.atomic():
        op = operations([pk]).select_for_update().filter(status="pending").first()
        if not op:
            return
        batch = Batch.objects.select_related("user").get(pk=pk, tenant_id=op.tenant_id, source__in=SOURCES)
        attempt = op.masked_detail.get("tries", 0) + 1
        if attempt > 3 or timezone.now() - op.created_at > timedelta(minutes=30):
            op.status = "failed"
            op.save()
            return
        op.status = "processing"
        op.save()
    state = "unbound"
    try:
        account = FeishuIdentity.objects.filter(tenant_id=batch.tenant_id, user_id=batch.user_id, status="active").first()
        app = FeishuConnection.objects.filter(tenant_id=batch.tenant_id, enabled=True).first()
        if (app and account and account.open_id and active_user(batch.user)
                and batch.user.tenant_id == batch.tenant_id):
            require_stores(batch.user, batch.platform, list(batch.attempts.values_list("store_id", flat=True).distinct()))
            binding = digest([app.app_id, account.open_id])
            if op.masked_detail.get("binding", binding) == binding:
                op.masked_detail["binding"] = binding
                FeishuMessageService().send(app, account.open_id, "text", content(batch), f"discount:{batch.pk}")
                state = "sent"
    except Exception:
        state = "pending" if attempt < 3 else "failed"
    op.status = state
    op.masked_detail["tries"] = attempt
    op.save()
    if state == "pending":
        dispatch(op, 30 * attempt)
