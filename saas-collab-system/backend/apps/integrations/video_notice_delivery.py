"""Video messages share the Feishu outbox but must never blindly retry unknown sends."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .feishu_delivery import FeishuMessageService
from .models import FeishuDelivery, InternalAPIClient, VideoNotification
from .oauth_errors import OAuthFlowError
from .video_notice_contract import NoticeError
from .video_notice_identity import target
from .video_notifications import authorized, events, finish


def _rejection(code, status=None):
    if str(code) == "230013":
        return NoticeError("BOT_OUT_OF_SCOPE", "本人不在应用可用范围。")
    if str(code) == "99991672" or status in (401, 403):
        return NoticeError("BOT_PERMISSION_DENIED", "请核对机器人授权或消息权限。")
    if str(code) == "99991400" or status == 429:
        return NoticeError("PROVIDER_BUSY", "飞书限流，稍后重试。", retryable=True)
    return NoticeError("PROVIDER_REJECTED", "飞书拒绝请求，请核对应用配置。")


class VideoSender(FeishuMessageService):
    @staticmethod
    def _payload(response, message):
        data = response.json()
        if isinstance(data, dict) and data.get("code") not in (None, 0):
            raise _rejection(data["code"])
        return data

    def _tenant_token(self, connection):
        try:
            return super()._tenant_token(connection)
        except (NoticeError, OAuthFlowError):
            raise
        except Exception as exc:
            raise NoticeError("APP_AUTH_FAILED", "飞书应用认证失败。") from exc


def _prior_state(event, delivery, now):
    others = events(event.tenant_id).filter(incident_id=event.incident_id).exclude(pk=event.pk)
    history = {x.phase: x.delivery.operation.status for x in others}
    if "resolved" in history:
        return finish(delivery, "skipped", "INCIDENT_RESOLVED", "本轮异常已恢复。")
    if event.phase == "opened":
        return None
    if "unknown" in history.values():
        return finish(delivery, "skipped", "PRIOR_UNCONFIRMED", "先核对前序投递结果。")
    if "processing" in history.values() or history.get("opened") == "pending":
        delivery.next_attempt_at = now + timedelta(minutes=1)
        delivery.save(update_fields=["next_attempt_at"])
        return "pending"
    if history.get("opened") != "success":
        return finish(delivery, "skipped", "OPEN_NOT_SENT", "首次通知未发出。")
    return None


def deliver(pk, service):
    now = timezone.now()
    event = VideoNotification.objects.select_related("delivery").get(delivery_id=pk)
    with transaction.atomic():
        client = InternalAPIClient.objects.select_for_update().filter(
            pk=event.delivery.payload["client_id"], tenant_id=event.tenant_id).first()
        row = FeishuDelivery.objects.select_for_update().select_related("operation").get(pk=pk, tenant_id=event.tenant_id)
        if row.operation.status == "processing":
            if row.lease_until and row.lease_until > now:
                return "processing"
            return finish(row, "unknown", "SEND_UNCONFIRMED", "投递中断，须先核对回执。")
        if row.operation.status != "pending" or not row.next_attempt_at or row.next_attempt_at > now:
            return row.operation.status
        if not authorized(client):
            return finish(row, "skipped", "SOURCE_DISABLED", "通知身份已失效。")
        prior = _prior_state(event, row, now)
        if prior:
            return prior
        try:
            person, app, identity, version = target(row.tenant_id, row.payload["video_user_id"])
        except NoticeError as exc:
            return finish(row, "skipped", exc.code, str(exc))
        if (person.pk, app.app_id, identity.open_id, version) != (
                row.user_id, row.app_id, row.open_id, row.payload["version"]):
            return finish(row, "skipped", "BINDING_CHANGED", "绑定已变化，旧消息已停止。")
        row.operation.status = "processing"
        row.operation.save()
        row.lease_until = now + timedelta(minutes=10)
        row.save(update_fields=["lease_until"])

    # A missing response after submitting a message is not evidence that it failed.
    message_id = None
    rejection = None
    try:
        message_id = (service or VideoSender()).send(
            app, row.open_id, "text", {"text": row.payload["text"]}, row.idempotency_key)
    except NoticeError as exc:
        rejection = exc
    except OAuthFlowError as exc:
        http = getattr(exc, "http_status", None)
        if http and 400 <= http < 500:
            rejection = _rejection(getattr(exc, "platform_error_code", None), http)
    except Exception:
        # Never log wire payloads, tokens, or recipient details. Quarantine until reconciled.
        pass

    with transaction.atomic():
        current = FeishuDelivery.objects.select_for_update().select_related("operation").get(pk=pk)
        if current.operation.status != "processing" or current.lease_until != row.lease_until:
            return current.operation.status
        current.attempts += 1
        current.save(update_fields=["attempts"])
        if isinstance(message_id, str) and message_id:
            return finish(current, "success", message_id=message_id)
        if rejection:
            if rejection.retryable and current.attempts < 3:
                return finish(current, "pending", rejection.code, str(rejection),
                              retry_at=timezone.now() + timedelta(minutes=1))
            return finish(current, "failed", rejection.code, str(rejection))
        return finish(current, "unknown", "SEND_UNCONFIRMED", "结果不明，请核对飞书记录，勿重复投递。")
