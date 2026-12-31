"""Only fresh, unattempted alerts can recover. Ambiguous attempts are terminal."""

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.integrations.feishu_delivery import FeishuMessageService as MessageService, card, REVIEW_PREVIEW
from apps.integrations.models import FeishuConfigRule, FeishuConnection, FeishuIdentity
from . import rules
from .delivery import current_activation, eligible_since
from .models import ReviewDefaults, ReviewEvent, ReviewPolicy


class BeforeDispatchError(Exception):
    """Authentication failed before any message request."""


class Disabled(Exception):
    pass


class FeishuMessageService(MessageService):
    def __init__(self, still_valid):
        super().__init__()
        self.still_valid = still_valid

    def _tenant_token(self, connection):
        try:
            token = super()._tenant_token(connection)
        except Exception as exc:
            raise BeforeDispatchError from exc
        if not self.still_valid():
            raise Disabled
        return token


def on_new_event(event, channel, recipients):
    if not rules.OUTBOUND_ALLOWED or not event.data.get("in_window"):
        return
    for pk in set(recipients) - {None}:
        # No legacy preview or ambiguous receipt is eligible for recovery.
        _, created = ReviewEvent.objects.get_or_create(unique_key=f"review-delivery:{event.pk}:{pk}",
            defaults=dict(store=event.store, review_id=event.review_id, actor_id=pk, kind="delivery",
                action=event.action, status="unattempted", data=dict(source=event.pk, channel=channel,
                    reason="尚未通知，等待投递前复核")))
        if created:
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
        from .alerts import phase
        issue = event.review.issue
        if event.review.removed_at or ("当前负责人" in info.get("role", "") and issue.owner_id != pk):
            return False
        if channel == "timeout" or event.action == "首次预警":
            if phase(issue, timezone.now())[0] != event.action:
                return False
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


def recover_notifications():
    pending = ReviewEvent.objects.filter(kind="delivery", status="unattempted", finished=None)
    if not rules.OUTBOUND_ALLOWED:
        for row in pending.iterator(chunk_size=100):
            pending.filter(pk=row.pk).update(status="skipped", finished=timezone.now(),
                data={**row.data, "reason": "系统保护已关闭外发，不补发"})
        return
    for row in pending.order_by("pk")[:100]:
        # Reports are tied to the original schedule, never recover missed periods.
        if row.data["channel"] not in ("alert", "timeout"):
            if row.created.replace(second=0, microsecond=0) == timezone.now().replace(second=0, microsecond=0):
                continue
            pending.filter(pk=row.pk).update(status="skipped", finished=timezone.now(),
                data={**row.data, "reason": "错过报告发送时点，不补发"})
            continue
        try:
            _deliver(row.data["source"], row.data["channel"], row.actor_id)
        except Exception:
            # A committed claim stays unknown even if the transport or result write crashed.
            continue


def _deliver(event_id, channel, pk):
    key = f"review-delivery:{event_id}:{pk}"
    pending = ReviewEvent.objects.filter(unique_key=key, kind="delivery", status="unattempted", finished=None)
    # Commit the claim before I/O. A crash during dispatch must never make a send retryable.
    if not pending.update(status="unknown"):
        return
    _dispatch(event_id, channel, pk)


@transaction.atomic
def _dispatch(event_id, channel, pk):
    from .alerts import eligible
    key = f"review-delivery:{event_id}:{pk}"
    record = ReviewEvent.objects.select_for_update().filter(unique_key=key, kind="delivery",
        status="unknown", finished=None).first()
    if not record:
        return

    def skip(reason):
        record.data["reason"] = reason
        record.status = "skipped"
        record.finished = timezone.now()
        record.save(update_fields=["data", "status", "finished"])

    def unavailable():
        failures = record.data.get("failures", 0) + 1
        record.data["failures"] = failures
        if failures >= 3 or channel not in ("alert", "timeout"):
            return skip("飞书暂不可用，未通知，请人工跟进")
        record.status = "unattempted"
        record.data["reason"] = "飞书暂不可用，未通知，等待复核"
        record.save(update_fields=["status", "data"])

    event = ReviewEvent.objects.select_related("store", "review").get(pk=event_id)
    store = event.store
    ids = event.data.get("store_ids") or event.data.get("stores") or [event.store_id]
    # Serialize switch changes with the final check and the single transport call.
    ReviewDefaults.objects.select_for_update().filter(tenant_id=store.tenant_id).first()
    list(ReviewPolicy.objects.select_for_update().filter(store_id__in=ids).order_by("store_id"))
    if not rules.OUTBOUND_ALLOWED or not event.data.get("in_window") or event.status != "preview":
        return skip("外发关闭或事件不在生效期")
    shops = list(type(store).objects.filter(tenant_id=store.tenant_id, pk__in=ids))
    if len(shops) != len(ids):
        return skip("店铺范围已变化")
    for shop in shops:
        cutoff = current_activation(shop, channel)
        if not cutoff or cutoff >= event.created:
            return skip("外发已关闭或重新开启，旧事件不补发")
        if not eligible(shop, pk):
            return skip("接收人已失去店铺权限")
    if not _allowed(event, channel, pk):
        return skip("事件阶段、处理状态、规则或接收范围已变化")
    subscriptions = FeishuConfigRule.objects.filter(tenant_id=store.tenant_id, enabled=True,
        kind="notification", config__scene=REVIEW_PREVIEW)
    if not any(pk in rule.config.get("recipient_user_ids", []) for rule in subscriptions):
        return skip("未命中飞书订阅")
    connection = FeishuConnection.objects.filter(tenant_id=store.tenant_id, enabled=True).first()
    identity = FeishuIdentity.objects.filter(tenant_id=store.tenant_id, user_id=pk, status="active").first()
    if not connection or not connection.app_id or not connection.app_secret_ref or not identity or not identity.open_id:
        return skip("飞书连接或人员绑定不可用")
    def still_valid():
        if (not rules.OUTBOUND_ALLOWED
                or not FeishuConnection.objects.filter(pk=connection.pk, enabled=True, app_id=connection.app_id,
                                                       app_secret_ref=connection.app_secret_ref).exists()
                or not FeishuIdentity.objects.filter(pk=identity.pk, status="active", user_id=pk,
                                                     open_id=identity.open_id).exists()
                or not any(pk in rule.config.get("recipient_user_ids", []) for rule in subscriptions.all())):
            return False
        current = ReviewEvent.objects.select_related("store", "review").get(pk=event_id)
        return (current.status == "preview" and _allowed(current, channel, pk)
                and all((since := current_activation(shop, channel)) and since < current.created
                        and eligible(shop, pk) for shop in shops))

    path = "/sales-management/reviews"
    if event.review_id:
        path += f"?review={event.review_id}&store={store.pk}"
    body = event.action + " · 请进入评论管理按当前权限查看"
    if event.kind == "report":
        body = f"{event.data['start']} 至 {event.data['end']} · 新增评价 {event.data['total']} 条"
    try:
        content = card("评论管理 · " + event.action, body, path)
    except (ValueError, ValidationError):
        return unavailable()
    try:
        if not still_valid():
            return skip("发送前权限、开关或事件状态变化")
        receipt = FeishuMessageService(still_valid).send(connection, identity.open_id, "interactive", content, key)
    except BeforeDispatchError:
        return unavailable()
    except Disabled:
        return skip("发送前权限、开关或事件状态变化")
    except Exception:
        receipt = None
    if receipt:
        record.status = "sent"
        record.data.pop("reason", None)
    else:
        record.data["reason"] = "结果未知，请核查回执，禁止重发"
    record.finished = timezone.now()
    record.save(update_fields=["status", "data", "finished"])
