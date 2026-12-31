from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from celery import shared_task
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import ReviewEvent, ReviewSettings

BJ = ZoneInfo("Asia/Shanghai")


def finish(event, status, **data):
    event.status = status
    event.finished = timezone.now()
    event.data = {**event.data, **data}
    event.save(update_fields=["finished", "status", "data"])


def submit_sync(config, actor, *, window=None, reuse=False, slot=None, retry=None):
    if config.store.platform.platform_type not in ("shopee", "lazada"):
        raise ValidationError("TikTok Shop 卖家评论接口尚未核实")
    with transaction.atomic():
        cfg = ReviewSettings.objects.select_for_update().get(pk=config.pk)
        events = ReviewEvent.objects.filter(store_id=cfg.store_id, kind="sync")
        if retry is not None:
            last = events.order_by("-pk").first()
            dates = [d.isoformat() for d in window] if window else []
            if (not last or last.pk != retry or last.status != "failed"
                    or last.data.get("window", []) != dates):
                raise ValidationError("同步记录或范围已变化，请刷新后确认最新状态")
        current = events.filter(status__in=["queued", "running", "unknown"]).order_by("-pk").first()
        if current:
            return dict(task=current.pk, state=current.status)
        if slot and events.filter(unique_key=slot).exists():
            return dict(state="duplicate")
        data = dict(source="scheduled" if slot else "history" if window else "manual",
                    window=[d.isoformat() for d in window] if window else [], last=cfg.last_sync and cfg.last_sync.isoformat())
        if retry is not None:
            data["retry_of"] = retry
        if slot:
            policy = getattr(config.store, "reviewpolicy", None)
            hours = policy.alerts.get("recheck_hours") if policy else None
            data["recheck"] = bool(hours and not events.filter(status="success", data__recheck=True,
                finished__gt=timezone.now()-timedelta(hours=hours)).exists())
        if (reuse and not window and config.store.platform.platform_type == "lazada" and cfg.last_sync
                and cfg.status.startswith("已同步 ") and timedelta(0) <= timezone.now()-cfg.last_sync < timedelta(minutes=5)):
            event = events.create(store_id=cfg.store_id, actor=actor, kind="sync", action="复用", status="reused",
                                  data=data, finished=timezone.now())
            return dict(reused_at=cfg.last_sync, state="reused", task=event.pk)
        event = events.create(store_id=cfg.store_id, actor=actor, kind="sync", action="同步", status="queued",
                              data=data, unique_key=slot)
    try:
        sync_reviews.apply_async(args=[cfg.pk, None if slot else actor.pk, event.pk], queue="sales-reviews", retry=False)
    except Exception:
        events.filter(pk=event.pk, status="queued").update(status="unknown")
        raise ValidationError("同步投递结果未知，请先核对任务记录") from None
    return dict(task=event.pk, state="queued")


@shared_task
def scan_product_alerts():
    from django.db.models import F, Q, OuterRef, Subquery
    from django.db.models.functions import Coalesce
    from .models import ReviewPolicy
    from .product_alerts import refresh
    now = timezone.now()
    midnight = now.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    due = ReviewPolicy.objects.filter(alerts__enabled=True, store__status="active").filter(
        Q(product_checked_at__isnull=True) | Q(product_checked_at__lt=F("updated")) |
        Q(product_checked_at__lt=max(midnight, now - timedelta(minutes=5))))
    failures = ReviewEvent.objects.filter(kind="scan_error", finished=None)
    due = due.exclude(store_id__in=failures.filter(created__gt=now-timedelta(minutes=1)).values("store_id"))
    last_error = failures.filter(store_id=OuterRef("store_id")).values("created")[:1]
    due = due.annotate(attempted=Coalesce(Subquery(last_error), F("product_checked_at")))
    for policy in due.select_related("store").order_by(F("attempted").asc(nulls_first=True), "pk")[:20]:
        key = f"scan_error:{policy.store_id}"
        try:
            refresh(policy.store, (), now, scheduled=True)
        except Exception:
            # Leave the success watermark intact. Do not log raw platform or tenant data.
            ReviewEvent.objects.update_or_create(unique_key=key, defaults=dict(store_id=policy.store_id,
                kind="scan_error", action="商品预警重算", status="failed", data={"reason":"重算失败，下轮重试"}))
            ReviewEvent.objects.filter(unique_key=key).update(created=now)
        else:
            failures.filter(unique_key=key).update(finished=now, unique_key=None, status="saved")


@shared_task
def dispatch_review_sync():
    from .alerts import scan_due
    from .service import may_manage
    now = timezone.now().astimezone(BJ)
    for cfg in ReviewSettings.objects.filter(scheduled=True, store__platform__platform_type__in=("shopee", "lazada")).select_related("store__reviewpolicy", "editor"):
        policy = getattr(cfg.store, "reviewpolicy", None)
        if policy and policy.sync_minutes:
            minutes = policy.sync_minutes
            start = now.replace(minute=now.minute - now.minute % minutes, second=0, microsecond=0)
            slot = f"schedule:{cfg.pk}:{start:%Y%m%d%H%M}"
            if cfg.last_sync and cfg.last_sync >= start:
                continue
        else:
            if policy and (now.hour - policy.hour) % policy.interval:
                continue
            slot = f"schedule:{cfg.pk}:{now:%Y%m%d%H}"
        if ReviewEvent.objects.filter(unique_key=slot).exists():
            continue
        if not may_manage(cfg.editor, cfg.store_id):
            continue
        try:
            submit_sync(cfg, cfg.editor, slot=slot)
        except ValidationError:
            continue
    scan_due()
    from .reports import mark_reports
    mark_reports(now)
    from .notifications import recover_notifications
    recover_notifications()


@shared_task(max_retries=0)
def delayed_reply(review_id, store_id, editor_id, snapshot):
    from . import rules
    from .service import send
    from .alerts import eligible
    if not rules.OUTBOUND_ALLOWED:
        return
    config = ReviewSettings.objects.select_related("store").filter(
        store_id=store_id, editor_id=editor_id, auto_enabled=True).first()
    if config and (actor := eligible(config.store, editor_id)):
        send(review_id, config.store, actor, scheduled_snapshot=snapshot)


@shared_task
def sync_reviews(pk, actor_id=None, event_id=None):
    from apps.accounts.models import CustomUser
    from .service import may_manage, synchronize, ReviewUnavailable
    config = ReviewSettings.objects.select_related("store__platform", "store__reviewpolicy", "editor").get(pk=pk)
    actor = CustomUser.objects.filter(pk=actor_id).first() if actor_id else config.editor
    if event_id:
        with transaction.atomic():
            event = ReviewEvent.objects.select_for_update().filter(
                pk=event_id, store_id=config.store_id, kind="sync", status__in=["queued", "unknown"]).first()
            if not event:
                return
            if not actor or actor.pk != event.actor_id or (not actor_id and not config.scheduled):
                finish(event, "skipped", reason="调度已关闭或执行人变更")
                return
            event.status = "running"
            event.data["started"] = timezone.now().isoformat()
            event.save(update_fields=["status", "data"])
    else:
        if not actor_id and not config.scheduled:
            return
        event = ReviewEvent.objects.create(store_id=config.store_id, kind="sync", actor=actor,
                                           action="同步", status="running")
    if not actor or not may_manage(actor, config.store_id):
        finish(event, "skipped", reason="店铺管理权限已失效")
        return
    if not ReviewSettings.objects.filter(pk=pk).exclude(status="同步中").update(status="同步中"):
        finish(event, "skipped", reason="已有任务运行")
        return
    metrics = {}
    try:
        window = [datetime.fromisoformat(v) for v in event.data.get("window", [])]
        result = synchronize(config, window=window or None, metrics=metrics, event=event)
        finish(event, "success", **result)
        return
    except ReviewUnavailable as error:
        reason = str(error)
    except Exception:
        reason = "同步未完成，请核对平台授权及接口状态"
    ReviewSettings.objects.filter(pk=pk).update(status=reason[:80])
    finish(event, "failed", reason=reason, **metrics)
