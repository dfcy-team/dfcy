"""Only fresh events can register a one-shot post-commit callback. No outbox replay."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.integrations.feishu_delivery import FeishuMessageService, card, REVIEW_PREVIEW
from apps.integrations.models import FeishuConfigRule, FeishuConnection, FeishuIdentity
from . import rules
from .delivery import current_activation, eligible_since
from .models import ReviewEvent, ReviewPolicy


def on_new_event(event, channel, recipients):
    if not rules.OUTBOUND_ALLOWED or not event.data.get("in_window"):
        return
    for pk in set(recipients) - {None}:
        # Capture the event at creation, never scan old preview rows.
        transaction.on_commit(lambda pk=pk: _deliver(event.pk, channel, pk), robust=True)


def _allowed(event, channel, pk):
    from .alerts import eligible, stage_routes, policy_for
    from .service import MANAGE, stores
    store = event.store
    policy = ReviewPolicy.objects.filter(store=store).first()
    if not policy or not eligible(store, pk) or not eligible(store, policy.editor_id):
        return False
    cfg = policy_for(store)
    info = event.data
    if event.kind == "alert":
        issue = event.review.issue
        return (channel == info["delivery_channel"] and pk == info["id"] and info["channel"] == "feishu"
                and issue.cycle == event.cycle and not issue.historical and issue.state != "resolved"
                and cfg["enabled"] and eligible_since(store, channel, event.review)
                and any(r["channel"] == "feishu" and r["id"] == pk for r in stage_routes(issue, event.action)))
    if event.kind == "report":
        if channel != ("daily" if event.action == "日报" else "weekly") or pk != event.actor_id:
            return False
        if not cfg["reports_enabled"] or info["scope"] not in cfg["report_scopes"]:
            return False
        if "feishu" not in cfg.get("channel_rules", {}).get(event.action, cfg["channels"]):
            return False
        if info["scope"] == "store":
            return policy.editor_id == pk
        actor = eligible(store, pk)
        scope = stores(actor, MANAGE).exclude(platform__platform_type="tiktok")
        if sorted(scope.values_list("pk", flat=True)) != info["store_ids"]:
            return False
        if info["scope"] == "company":
            return pk == (cfg["supervisor"] or store.leader_id)
        return pk in [cfg["owner"] or store.operator_id, *cfg["recipients"], *cfg.get("product_owners", {}).values()]
    if event.kind not in ("product_alert", "cross_alert") or channel != "alert" or not cfg["enabled"]:
        return False
    # Changes in owner, subscription, peer policies or product mapping invalidate the snapshot.
    return (event.finished is None and policy.version == info["version"]
            and any(r["id"] == pk and r["channel"] == "feishu" for r in info["routes"]))


def _deliver(event_id, channel, pk):
    from .alerts import eligible
    if not rules.OUTBOUND_ALLOWED:
        return
    event = ReviewEvent.objects.select_related("store", "review").get(pk=event_id)
    if (not event.data.get("in_window") or event.status != "preview"
            or timezone.now() - event.created > timedelta(minutes=1) or not _allowed(event, channel, pk)):
        return
    store = event.store
    ids = event.data.get("store_ids") or event.data.get("stores") or [event.store_id]
    for shop in type(store).objects.filter(tenant_id=store.tenant_id, pk__in=ids):
        cutoff = current_activation(shop, channel)
        if not cutoff or cutoff >= event.created or not eligible(shop, pk):
            return
    if type(store).objects.filter(tenant_id=store.tenant_id, pk__in=ids).count() != len(ids):
        return
    subscriptions = FeishuConfigRule.objects.filter(tenant_id=store.tenant_id, enabled=True,
        kind="notification", config__scene=REVIEW_PREVIEW)
    if not any(pk in rule.config.get("recipient_user_ids", []) for rule in subscriptions):
        return
    connection = FeishuConnection.objects.filter(tenant_id=store.tenant_id, enabled=True).first()
    identity = FeishuIdentity.objects.filter(tenant_id=store.tenant_id, user_id=pk, status="active").first()
    if not connection or not connection.app_id or not connection.app_secret_ref or not identity or not identity.open_id:
        return
    path = "/sales-management/reviews"
    if event.review_id:
        path += f"?review={event.review_id}&store={store.pk}"
    body = event.action + " · 请进入评论管理按当前权限查看"
    if event.kind == "report":
        body = f"{event.data['start']} 至 {event.data['end']} · 新增评价 {event.data['total']} 条"
    content = card("评论管理 · " + event.action, body, path)
    key = f"review-delivery:{event.pk}:{pk}"
    # An ambiguous receipt is terminal. A concurrent callback cannot claim it again.
    record, created = ReviewEvent.objects.get_or_create(unique_key=key, defaults=dict(
        store=store, review_id=event.review_id, actor_id=pk, kind="delivery", action=event.action,
        status="unknown", data=dict(source=event.pk, channel=channel)))
    if not created:
        return
    try:
        receipt = FeishuMessageService().send(connection, identity.open_id, "interactive", content, key)
    except Exception:
        return
    if receipt:
        ReviewEvent.objects.filter(pk=record.pk).update(status="sent", finished=timezone.now())
