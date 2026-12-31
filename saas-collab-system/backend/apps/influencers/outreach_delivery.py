"""A reviewed pilot followed by invite-only batches on the same immutable draft."""
import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations.models import ConnectionCapability, MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient
from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_RATE_LIMITED
from apps.integrations.readonly_clients import TikTokReadonlyClient, _query_url

from .marketplace import binding, blocked
from .models import OutreachCRMRow, OutreachDelivery, OutreachDraft, OutreachTask
from .target_invites import fetch, ROOT, BJ, api


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def fingerprint(task, draft):
    if (not draft or draft.binding != binding(task) or task.status != "in_progress"
            or not draft.selected or (len(draft.selected) > 1 and draft.plan["channel"] == "im")
            or timezone.now() - draft.updated_at > timedelta(hours=1)):
        return ""
    return digest([draft.binding, draft.editor_id, draft.revision, draft.updated_at.isoformat(),
                   draft.selected, {k:v for k,v in draft.plan.items() if k != "_review"}])


def grant(task, draft, user):
    return fingerprint(task, draft) if draft and draft.editor_id == user.pk else ""


def approved(token):
    return bool(token and token == os.getenv("DFCY_OUTREACH_PILOT_SHA256"))


def reviewer(task, draft, user):
    return bool(draft and user.is_superuser and user.is_active and user.tenant_id == task.tenant_id
                and draft.editor_id != user.pk)


def authorized(task, draft, token):
    if not token or token != fingerprint(task, draft):
        return False
    if len(draft.selected) == 1 and approved(token):
        return True
    review = draft.plan.get("_review", {})
    return bool(review.get("token") == token and review.get("by") != draft.editor_id
                and get_user_model().objects.filter(pk=review.get("by"), tenant_id=task.tenant_id,
                                                    is_active=True, is_superuser=True).exists())


def historical_count(task, crm_id):
    row = OutreachCRMRow.objects.filter(pk=crm_id, tenant_id=task.tenant_id, store_id=task.store_id,
        channel="invite", fields__商品ID=task.external_product_id).first()
    if not row or not row.fields.get("任务名") or not row.fields.get("邀约内容"):
        raise ValidationError("无法核对邀请计划、商品和原文")
    day = row.created_at.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    name = row.fields["任务名"].strip() + "+" + day.date().isoformat()
    detail = {}
    request = api(task)

    def collect(path, params, body):
        data = request(path, params, body)
        if "target_collaboration" in data:
            detail.clear()
            detail.update(data["target_collaboration"])
        return data

    recipients = set()
    try:
        for _, people in fetch(collect, task.external_product_id, day.timestamp(), timezone.now().timestamp()):
            if (detail["name"].strip() == name and
                    detail.get("message","").strip() == row.fields["邀约内容"].strip()):
                recipients.update(people)
    except Exception as exc:
        raise ValidationError("历史邀请核对不完整，请重试，不能按零人处理") from exc
    if not recipients and row.fields.get("发送成功次数") not in (None, "", "0", 0):
        raise ValidationError("原计划有发送记录但未匹配到邀请，请核对名称及日期")
    return len(recipients)


def approve_draft(task, user, token):
    draft = OutreachDraft.objects.filter(task=task).first()
    if not reviewer(task, draft, user) or not token or token != fingerprint(task, draft):
        raise PermissionDenied("需要同租户另一位管理员核对当前草稿")
    if draft.plan.get("crm_id") and historical_count(task, draft.plan["crm_id"]) != draft.plan["historical"]:
        raise ValidationError("历史邀请人数发生变化，请重新套用计划并保存")
    return save_review(task, user, token)


@transaction.atomic
def save_review(task, user, token):
    current = OutreachTask.objects.select_for_update().get(pk=task.pk, tenant_id=user.tenant_id, is_deleted=False)
    draft = OutreachDraft.objects.select_for_update().filter(task=current).first()
    if not reviewer(current, draft, user) or not token or token != fingerprint(current, draft):
        raise PermissionDenied("需要同租户另一位管理员核对当前草稿")
    draft.plan["_review"] = dict(by=user.pk, token=token, at=timezone.now().isoformat())
    draft.save(update_fields=["plan"])
    return delivery_info(current, draft, user)


def pilot_ok(task, draft, token):
    required = {"im", "invite"} if draft.plan["channel"] == "both" else {draft.plan["channel"]}
    keys = [delivery_key(task, draft.selected[0], channel) for channel in required]
    rows = OutreachDelivery.objects.filter(task=task, approval=token, status="accepted",
                                           key__in=keys).exclude(receipt="")
    return required <= set(rows.values_list("channel", flat=True))


def delivery_info(task, draft, user):
    review = reviewer(task, draft, user)
    token = fingerprint(task, draft) if review else grant(task, draft, user)
    allowed = authorized(task, draft, token)
    complete = bool(allowed and pilot_ok(task, draft, token))
    accepted = OutreachDelivery.objects.filter(task=task, channel="invite", status="accepted").exclude(receipt="")
    return {"approval": token, "can_deliver": allowed and not review and not complete,
            "accepted_invites": accepted.count(),
            "can_review": bool(review and token and not allowed),
            "can_batch": bool(complete and not review and len(draft.selected) > 1),
            "deliveries": list(OutreachDelivery.objects.filter(task=task).order_by("-updated_at").values(
                "channel", "username", "receipt", "request_id", "status", "attempts", "reason", "updated_at"
            )[:20])}


def client_for(task, channels):
    auth = MarketplaceStoreAuthorization.objects.select_related("integration_config").get(
        tenant_id=task.tenant_id, store_id=task.store_id, platform="tiktok", status="active")
    scopes = {"seller.affiliate_collaboration.read"}
    if "im" in channels:
        scopes.add("seller.affiliate_messages.write")
    if "invite" in channels:
        scopes.add("seller.affiliate_collaboration.write")
    if not scopes.issubset(auth.scopes or []) or not ConnectionCapability.objects.filter(
            authorization=auth, capability_code="AFFILIATE", status="active", read_enabled=True).exists():
        raise PermissionDenied("店铺缺少联盟权限")
    reader = TikTokReadonlyClient(auth.integration_config, auth, http_client=PlatformHttpClient(max_retries=0))
    reader.preflight()
    return reader


def read(client, path, params, body):
    return client._request(path, method="GET" if body is None else "POST", body=body,
                           query={"shop_cipher": client.authorization.shop_cipher, **params})["data"]


def post(client, token, path, body):
    # Dedicated opt-in, not a general write mode for sync jobs.
    if not (isinstance(token, WritePermit) or approved(token)) or not re.fullmatch(
        r"/affiliate_seller/(202508/(conversations|target_collaborations)|202412/conversations/[0-9]+/messages)", path
    ):
        raise PermissionDenied()
    client.preflight()
    auth, config = client.authorization, client.config
    if auth.status != "active" or (auth.expires_at and auth.expires_at <= timezone.now()):
        raise PermissionDenied()
    key = client.platform_config["app_key"]
    secret = client.custody.retrieve_secret(config.credential_id or client.platform_config["app_secret_reference"])
    params = {"app_key": key, "shop_cipher": auth.shop_cipher, "timestamp": int(timezone.now().timestamp())}
    joined = "".join(f"{k}{params[k]}" for k in sorted(params))
    payload = json.dumps(body, separators=(",", ":"))
    text = f"{secret}{path}{joined}{payload}{secret}"
    params["sign"] = hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()
    return client.http.request(
        "POST", _query_url(client._api_host(), path, params), retry=False, json_body=body,
        headers={"Content-Type": "application/json", "x-tts-access-token": client.custody.retrieve_access_token(auth.token_id)},
        connect_timeout=config.connect_timeout_seconds, read_timeout=config.read_timeout_seconds,
    ).json()


def existing(client, task, person, channel, plan):
    now = int(timezone.now().timestamp())
    if channel == "invite":
        start = 0
        for _, people in fetch(lambda *args: read(client, *args), task.external_product_id, start, now):
            if person["uid"] in people:
                return True
        return False
    result = post(client, plan["approval"], "/affiliate_seller/202508/conversations",
                  {"creator_open_id": person["uid"], "only_need_conversation_id": True})
    if str(result.get("code")) != "0":
        raise ValueError("conversation")
    cid = str(result["data"]["conversation_id"])
    if not re.fullmatch("[0-9]+", cid):
        raise ValueError("conversation")
    plan["conversation"] = cid
    params = {"page_size": 20}
    seen = set()
    for _ in range(100):
        page = read(client, f"/affiliate_seller/202412/conversation/{cid}/messages", params, None)
        if not isinstance(page["messages"], list):
            raise ValueError("history")
        for message in page["messages"]:
            when = int(message["message_body"]["create_time"])
            if when <= 0:
                raise ValueError("date")
            if not plan["days"] or when >= now - plan["days"] * 86400:
                return True
        if page["has_more"] is False:
            return False
        token = page["next_page_token"]
        if not token or token in seen:
            raise ValueError("pagination")
        seen.add(token)
        params["page_token"] = token
    raise ValueError("incomplete")


@dataclass(frozen=True)
class WritePermit:
    """Never deserialized from request data."""
    token: str


def send(client, task, person, channel, plan):
    if channel == "im":
        return post(client, plan["approval"], f"/affiliate_seller/202412/conversations/{plan['conversation']}/messages",
                    {"msg_type": "TEXT", "content": json.dumps({"content": plan["message"]}, ensure_ascii=False)})
    product = {"id": task.external_product_id, "target_commission_rate": plan["rate"]}
    if plan.get("ads_rate") is not None:
        product["shop_ads_commission_rate"] = plan["ads_rate"]
    return post(client, plan["approval"], "/affiliate_seller/202508/target_collaborations", {
        "name": task.task_no[:17] + "-" + digest(plan.get("uids", [person["uid"]]))[:12],
        "creator_user_open_ids": plan.get("uids", [person["uid"]]), "message": plan["invite_message"] or plan["message"],
        "products": [product],
        "seller_contact_info": {"email": plan["email"]}, "end_time": str(plan["expires"]),
        "free_sample_rule": {"has_free_sample": plan["free_sample"], "is_sample_approval_exempt": False},
    })


def delivery_key(task, person, channel):
    return digest([task.tenant_id, task.store_id, person["uid"], channel,
                   task.external_product_id if channel == "invite" else ""])


def reserve(task, user, token, person, channel):
    key = delivery_key(task, person, channel)
    with transaction.atomic(durable=True):
        current = checked(task, user, token)
        if channel == "invite" and remaining(task, current) < 1:
            return None
        row, created = OutreachDelivery.objects.select_for_update().get_or_create(
            key=key, defaults=dict(task=task, approval=token, channel=channel,
                                   username=person["username"], actor_id=user.pk, status="checking"))
        if not created:
            if row.status != "retry" or row.attempts >= 3 or row.task_id != task.pk:
                return None
            if timezone.now() < row.updated_at + timedelta(minutes=2 ** row.attempts):
                return None
        row.approval, row.actor_id = token, user.pk
        row.attempts += 1
        row.status, row.reason = "checking", ""
        row.save()
        return row


def checked(task, user, token):
    current = OutreachTask.objects.select_for_update().get(pk=task.pk, tenant_id=user.tenant_id, is_deleted=False)
    draft = OutreachDraft.objects.select_for_update().filter(task=current).first()
    if not authorized(current, draft, token) or grant(current, draft, user) != token or binding(current) != binding(task):
        raise PermissionDenied("没有此草稿的单人发送批准，或批准已失效")
    if draft.selected[0]["username"] in blocked(current):
        raise PermissionDenied("达人已拉黑")
    return draft


def remaining(task, draft):
    used = OutreachDelivery.objects.filter(task=task, channel="invite",
        status__in=["checking", "sending", "unknown", "accepted"]).count()
    return max(0, draft.plan["limit"] - draft.plan.get("historical", 0) - used)


def record(rows, result):
    data = result.get("data") or {}
    code = str(result.get("code"))
    receipt = data.get("message_id") if rows[0].channel == "im" else (data.get("target_collaboration") or {}).get("id")
    invalid = any(data.get(k) for k in ("invalid_open_id_list", "invalid_product_id_list", "target_collaboration_conflicts"))
    for row in rows:
        row.request_id = str(result.get("request_id") or "")[:160]
        if invalid or code in {"16024004","16024006","16024008","16024016","16024019","16024020",
                               "16024021","16024022","50001702","50001703"}:
            row.status, row.reason = "failed", "平台拒绝或冲突，核对整批：" + code
        elif code == "0" and receipt:
            row.status, row.receipt = "accepted", str(receipt)[:160]
        else:
            row.status, row.reason = "unknown", "缺成功回执，需核验：" + code[:24]


def deliver(task, user, token):
    if not isinstance(token, str) or not token:
        raise PermissionDenied("未批准本次单人发送")
    with transaction.atomic():
        draft = checked(task, user, token)
    plan, person = dict(draft.plan, approval=WritePermit(token)), draft.selected[0]
    channels = ["im", "invite"] if plan["channel"] == "both" else [plan["channel"]]
    if plan.get("product2") or plan.get("image"):
        raise ValidationError("单人试发只支持主商品和纯文字")
    if "invite" in channels and (not plan.get("rate") or not plan.get("email")
            or (plan.get("expires") or 0) <= timezone.now().timestamp()
            or len(plan.get("invite_message") or plan["message"]) > 500):
        raise ValidationError("请补齐邀请佣金、联系邮箱、有效期和不超过500字的邀请话术")
    client = client_for(task, channels)
    reports = []
    for channel in channels:
        row = reserve(task, user, token, person, channel)
        if not row:
            reports.append(channel + "：已有记录或未到重试时间，未发送")
            continue
        try:
            if existing(client, task, person, channel, plan):
                row.status, row.reason = "skipped", "历史已有联系"
            else:
                with transaction.atomic(durable=True):
                    checked(task, user, token)
                    row.status = "sending"
                    row.save()
                result = send(client, task, person, channel, plan)
                record([row], result)
        except Exception as exc:
            throttled = isinstance(exc, OAuthFlowError) and exc.controlled_code == OAUTH_RATE_LIMITED
            if row.status == "checking" or throttled:
                row.status = "retry" if row.attempts < 3 else "failed"
                row.reason = "平台限流" if throttled else "历史检查未完成"
            else:
                row.status, row.reason = "unknown", "发送结果未确认，不自动重发"
        row.save()
        reports.append(channel + "：" + row.status)

    return dict(delivery_info(task, draft, user), reports=reports)


def verified_history(client, task, draft, token):
    pilot = OutreachDelivery.objects.get(task=task, approval=token, channel="invite", status="accepted",
                                         key=delivery_key(task, draft.selected[0], "invite"))
    detail = read(client, ROOT + pilot.receipt, {}, None)["target_collaboration"]
    product = next((p for p in detail["products"] if str(p["id"]) == task.external_product_id), {})
    commission = product.get("commission") or {}
    if (str(detail["id"]) != pilot.receipt or
            {c["creator_open_id"] for c in detail["creators"]} != {draft.selected[0]["uid"]} or
            commission.get("rate") != draft.plan["rate"] or
            (draft.plan.get("ads_rate") is not None and commission.get("shop_ads_commission_rate") != draft.plan["ads_rate"])):
        raise ValidationError("试发邀请的达人、商品或佣金未核实，未批量发送")
    return {uid for _, people in fetch(lambda *args: read(client, *args), task.external_product_id,
                                       0, int(timezone.now().timestamp())) for uid in people}


@transaction.atomic(durable=True)
def reserve_batch(task, user, token, history):
    draft = checked(task, user, token)
    capacity = min(50, remaining(task, draft))
    if not capacity or draft.plan["expires"] <= timezone.now().timestamp():
        return []
    previous = OutreachDelivery.objects.filter(task=task, channel="invite", approval=token)
    if previous.filter(status__in=["unknown", "failed", "checking", "sending"]).exists():
        raise ValidationError("有未核实或失败的邀请批次，请先核对回执")
    denied = blocked(task)
    candidates = {delivery_key(task, p, "invite"): p for p in draft.selected[1:]}
    known = {r.key:r for r in OutreachDelivery.objects.select_for_update().filter(key__in=candidates)}
    rows = []
    for key, person in candidates.items():
        if person["uid"] in history or person["username"] in denied:
            continue
        row = known.get(key)
        if row:
            if row.approval != token or row.status != "retry" or row.attempts >= 3:
                continue
            if timezone.now() < row.updated_at + timedelta(minutes=2 ** row.attempts):
                raise ValidationError("重试间隔未到，请稍后继续")
        else:
            row = OutreachDelivery(key=key, task=task, approval=token, actor_id=user.pk,
                                   username=person["username"], channel="invite")
        row.attempts += 1
        row.status, row.reason = "sending", ""
        row.save()
        rows.append((row, person))
        if len(rows) == capacity:
            break
    return rows


def deliver_batch(task, user, token):
    with transaction.atomic():
        draft = checked(task, user, token)
        if (len(draft.selected) < 2 or draft.plan["channel"] not in ("invite","both")
                or not pilot_ok(task, draft, token)):
            raise PermissionDenied("必须先取得当前草稿首人的全部试发回执")
        if draft.plan["expires"] <= timezone.now().timestamp():
            raise ValidationError("邀请已过期，请重新保存审批")
    client = client_for(task, ["invite"])
    try:
        history = verified_history(client, task, draft, token)
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("未完整核实试发和历史邀请，未发送，请稍后重试") from exc
    pairs = reserve_batch(task, user, token, history)
    rows = [row for row, _ in pairs]
    if rows:
        plan = dict(draft.plan, approval=WritePermit(token), uids=[p["uid"] for _, p in pairs])
        try:
            record(rows, send(client, task, pairs[0][1], "invite", plan))
        except Exception as exc:
            limited = isinstance(exc, OAuthFlowError) and exc.controlled_code == OAUTH_RATE_LIMITED
            for row in rows:
                row.status = ("retry" if row.attempts < 3 else "failed") if limited else "unknown"
                row.reason = "明确限流" if limited else "整批发送结果未确认，禁止自动重发"
        with transaction.atomic():
            for row in rows:
                row.save()
    retry_after = max((60 * 2 ** r.attempts for r in rows if r.status == "retry"), default=0)
    return dict(delivery_info(task, draft, user), batch_count=len(rows), retry_after=retry_after,
                batch_status=rows[0].status if rows else "empty")
