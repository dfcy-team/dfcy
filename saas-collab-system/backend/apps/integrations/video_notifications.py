"""Service-only notification API. The source is fixed, never supplied by the caller."""
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ParseError, UnsupportedMediaType
from rest_framework.parsers import JSONParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.responses import success_response
from .internal_readonly_api import _authenticate, _consume_limit
from .models import FeishuDelivery, FeishuOperation, InternalAPIClient, VideoNotification
from .serializers import VIDEO_GRANT, VIDEO_SOURCE
from .video_notice_contract import NoticeError, digest, render, validate
from .video_notice_identity import target


def authorized(client):
    if client and client.spu_certificate_sha256 and (
        not client.approved_by_id or client.approved_by_id == client.created_by_id
        or not client.approved_at or not client.expires_at or client.allowed_cidrs
        or not client.client_id.startswith("video20_")
    ):
        return False
    return (client and client.name == VIDEO_SOURCE and client.resources == VIDEO_GRANT
            and client.caller_type == "internal_system" and not client.allow_sso_login
            and not client.tiktok_token_store_id and client.tenant.status == "active"
            and client.status == "active" and client.approval_status == "approved"
            and (not client.expires_at or client.expires_at > timezone.now()))


class VideoServicePermission(BasePermission):
    def has_permission(self, request, view):
        client = _authenticate(request)
        if not client or client.spu_certificate_sha256:
            raise NoticeError("UNAUTHORIZED", "服务认证失败，请检查凭据和出口地址。", 401)
        if not authorized(client):
            raise NoticeError("FORBIDDEN", "需要视频生产台专用身份。", 403)
        if not _consume_limit(client):
            raise NoticeError("RATE_LIMITED", "请求过于频繁。", 429, retryable=True)
        request.video_client = client
        return True


class VideoAPI(APIView):
    authentication_classes = ()
    permission_classes = (VideoServicePermission,)
    parser_classes = (JSONParser,)

    def handle_exception(self, exc):
        if isinstance(exc, (ParseError, UnsupportedMediaType)):
            exc = NoticeError("INVALID_REQUEST", "请使用 JSON 请求体。", 400)
        if not isinstance(exc, NoticeError):
            return super().handle_exception(exc)
        headers = {"Retry-After": "60"} if exc.status == 429 else {}
        return Response({"request_id": str(uuid.uuid4()), "error": {
            "code": exc.code, "message": str(exc), "retryable": exc.retryable,
        }}, status=exc.status, headers=headers)


def events(tenant_id):
    return VideoNotification.objects.filter(tenant_id=tenant_id).select_related("delivery__operation")


def receipt(event):
    delivery = event.delivery
    op = delivery.operation
    state = {"pending": "queued", "processing": "sending", "success": "sent"}.get(op.status, op.status)
    return {"event_id": str(event.event_id), "operation_id": str(op.pk), "status": state,
            "message_id": op.masked_detail.get("message_id"), "sent_at": op.masked_detail.get("sent_at"),
            "error_code": op.error_code or None, "reason": op.masked_detail.get("reason"),
            "retryable": bool(op.masked_detail.get("retryable"))}


class VideoReceipt(VideoAPI):
    def get(self, request, event_id):
        event = events(request.video_client.tenant_id).filter(event_id=event_id).first()
        if event is None:
            raise NoticeError("EVENT_NOT_FOUND", "当前来源没有此事件。", 404)
        return success_response(receipt(event))


def finish(delivery, status, code="", reason="", *, message_id=None, retry_at=None):
    operation = delivery.operation
    operation.status = status
    operation.error_code = code
    operation.masked_detail = {**operation.masked_detail, "attempts": delivery.attempts,
                               "reason": reason, "retryable": retry_at is not None}
    if message_id:
        operation.masked_detail.update(message_id=message_id, sent_at=timezone.now().isoformat())
    operation.save()
    delivery.lease_until = None
    delivery.next_attempt_at = retry_at
    delivery.save(update_fields=["lease_until", "next_attempt_at"])
    return status


def _check_incident(history, body, subject):
    for event in history.values():
        if event.subject_hash != subject:
            raise NoticeError("INCIDENT_CONFLICT", "同一异常不能更换提交人或业务范围。", 409)
    if body["phase"] in history:
        raise NoticeError("PHASE_CONFLICT", "同一阶段须沿用原事件编号。", 409)
    if body["phase"] == "reminder" and "opened" not in history and "resolved" not in history:
        raise NoticeError("OPEN_REQUIRED", "请先核对首次异常事件。", 409)


@transaction.atomic
def submit(client, body):
    # A single, uniquely named client serializes short acceptance/claim transactions per tenant.
    # No lock is held during Feishu network I/O.
    current = InternalAPIClient.objects.select_for_update().get(pk=client.pk)
    if not authorized(current) or current.config_version != client.config_version:
        raise NoticeError("FORBIDDEN", "服务配置已更改。", 403)
    tenant_id = client.tenant_id
    existing = events(tenant_id).filter(event_id=body["event_id"]).first()
    fingerprint = digest({k: v for k, v in body.items() if k != "dry_run"})
    if existing:
        if existing.request_hash != fingerprint:
            raise NoticeError("IDEMPOTENCY_CONFLICT", "事件编号已用于其他内容。", 409)
        if not body["dry_run"]:
            return {**receipt(existing), "deduplicated": True}

    history = {x.phase: x for x in events(tenant_id).filter(incident_id=body["incident_id"])}
    subject = digest([body.get(key) for key in ("video_user_id", "shop_code", "advertiser_id",
                                               "campaign_id", "event_type")])
    if not existing:
        _check_incident(history, body, subject)
    phase = body["phase"]
    opening = history.get("opened")
    person, app, identity, version = target(tenant_id, body["video_user_id"])
    preview = render(body)
    if body["dry_run"]:
        return {"status": "ready", "recipient_masked": (person.full_name[:1] or "*") + "*",
                "preview": preview}

    operation = FeishuOperation.objects.create(
        tenant_id=tenant_id, operation_type="video_notification", reference_type=VIDEO_SOURCE,
        reference_id=body["event_id"], masked_detail={"recipient_user_id": person.pk,
            "source": VIDEO_SOURCE, "event_id": body["event_id"],
            "event_type": body["event_type"], "phase": phase, "incident_id": body["incident_id"]})
    delivery = FeishuDelivery.objects.create(
        tenant_id=tenant_id, user=person, operation=operation, app_id=app.app_id, open_id=identity.open_id,
        idempotency_key=f"{VIDEO_SOURCE}:{tenant_id}:{body['event_id']}", next_attempt_at=timezone.now(),
        payload={"video_user_id": body["video_user_id"], "version": version, "client_id": client.pk, "text": preview})
    event = VideoNotification.objects.create(
        tenant_id=tenant_id, delivery=delivery, event_id=body["event_id"], incident_id=body["incident_id"],
        phase=phase, request_hash=fingerprint, subject_hash=subject)

    if phase == "resolved":
        for prior in history.values():
            if prior.delivery.operation.status == "pending":
                finish(prior.delivery, "skipped", "INCIDENT_RESOLVED", "异常已恢复。")
    if "resolved" in history:
        finish(delivery, "skipped", "INCIDENT_RESOLVED", "本轮异常已关闭。")
    elif opening and (opening.delivery.user_id != person.pk or opening.delivery.payload["version"] != version):
        finish(delivery, "skipped", "BINDING_CHANGED", "本轮异常的本人绑定已变化。")
    elif phase == "resolved" and (not opening or opening.delivery.operation.status in {"skipped", "failed"}):
        finish(delivery, "skipped", "OPEN_NOT_SENT", "首次通知从未送达。")
    return {**receipt(event), "deduplicated": False}


class VideoSubmit(VideoAPI):
    def post(self, request):
        body = request.data
        validate(body)
        return success_response(submit(request.video_client, body), status=200 if body["dry_run"] else 202)
