"""Single-recipient pilot. A deployment grant is bound to one immutable draft."""
import hashlib
import hmac
import json
import os
import re
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.integrations.models import ConnectionCapability, MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient
from apps.integrations.oauth_errors import OAuthFlowError, OAUTH_RATE_LIMITED
from apps.integrations.readonly_clients import TikTokReadonlyClient, _query_url

from .marketplace import binding, blocked
from .models import OutreachDelivery, OutreachDraft, OutreachTask
from .target_invites import fetch


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def grant(task, draft, user):
    if (not draft or draft.binding != binding(task) or task.status != "in_progress"
            or len(draft.selected) != 1 or draft.editor_id != user.pk
            or timezone.now() - draft.updated_at > timedelta(hours=1)):
        return ""
    return digest([draft.binding, draft.editor_id, draft.revision, draft.updated_at.isoformat(),
                   draft.selected, draft.plan])


def approved(token):
    return bool(token and token == os.getenv("DFCY_OUTREACH_PILOT_SHA256"))


def delivery_info(task, draft, user):
    token = grant(task, draft, user)
    return {"approval": token, "can_deliver": approved(token),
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
    if not approved(token) or not re.fullmatch(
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


def send(client, task, person, channel, plan):
    if channel == "im":
        return post(client, plan["approval"], f"/affiliate_seller/202412/conversations/{plan['conversation']}/messages",
                    {"msg_type": "TEXT", "content": json.dumps({"content": plan["message"]}, ensure_ascii=False)})
    product = {"id": task.external_product_id, "target_commission_rate": plan["rate"]}
    if plan.get("ads_rate") is not None:
        product["shop_ads_commission_rate"] = plan["ads_rate"]
    return post(client, plan["approval"], "/affiliate_seller/202508/target_collaborations", {
        "name": task.task_no + "-" + plan["approval"][:8],
        "creator_user_open_ids": [person["uid"]], "message": plan["invite_message"] or plan["message"],
        "products": [product],
        "seller_contact_info": {"email": plan["email"]}, "end_time": str(plan["expires"]),
        "free_sample_rule": {"has_free_sample": plan["free_sample"], "is_sample_approval_exempt": False},
    })


def reserve(task, user, token, person, channel):
    key = digest([task.tenant_id, task.store_id, person["uid"], channel,
                  task.external_product_id if channel == "invite" else ""])
    with transaction.atomic(durable=True):
        checked(task, user, token)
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
    draft = OutreachDraft.objects.select_for_update().get(task=current)
    if not approved(token) or grant(current, draft, user) != token or binding(current) != binding(task):
        raise PermissionDenied("没有此草稿的单人发送批准，或批准已失效")
    if draft.selected[0]["username"] in blocked(current):
        raise PermissionDenied("达人已拉黑")
    return draft


def deliver(task, user, token):
    if not isinstance(token, str) or not approved(token):
        raise PermissionDenied("未批准本次单人发送")
    with transaction.atomic():
        draft = checked(task, user, token)
    plan, person = dict(draft.plan, approval=token), draft.selected[0]
    channels = ["im", "invite"] if plan["channel"] == "both" else [plan["channel"]]
    if plan.get("product2") or plan.get("image"):
        raise ValidationError("单人试发只支持主商品和纯文字")
    if "invite" in channels and (plan.get("rate") or 0) < 1000:
        raise ValidationError("定向佣金低于创建接口的 10% 下限，已保留草稿，未发送")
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
                row.request_id = str(result.get("request_id") or "")[:160]
                data = result.get("data") or {}
                receipt = data.get("message_id") if channel == "im" else (data.get("target_collaboration") or {}).get("id")
                if data.get("target_collaboration_conflicts"):
                    row.status, row.reason = "unknown", "平台邀请冲突，待核验"
                elif str(result.get("code")) == "0" and receipt:
                    row.status, row.receipt = "accepted", str(receipt)[:160]
                else:
                    row.status, row.reason = "unknown", "缺成功回执，需核验：" + str(result.get("code"))[:24]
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
