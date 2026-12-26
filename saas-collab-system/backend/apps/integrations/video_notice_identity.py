"""Explicit two-step binding: no name matching or implicit numeric ID joins."""
from django.db import transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError

from apps.accounts.models import CustomUser
from apps.common.responses import success_response
from apps.permissions.api_permissions import IsFeishuIdentityUser
from apps.tenants.models import Tenant
from .feishu_identity_service import OPEN_ID_PATTERN
from .models import FeishuConnection, FeishuIdentity, FeishuOperation, VideoSubmitterBinding
from .serializers import VIDEO_SOURCE
from .video_notice_contract import USER_ID, NoticeError, digest, require


def _identity(tenant_id, user_id):
    app = FeishuConnection.objects.filter(tenant_id=tenant_id, enabled=True, tenant__status="active").first()
    if not app or not app.app_id or not app.app_secret_ref:
        raise NoticeError("APP_DISABLED", "本租户飞书应用未就绪。")
    user = CustomUser.objects.filter(pk=user_id, tenant_id=tenant_id, user_type="internal", is_active=True).first()
    if not user:
        raise NoticeError("USER_DISABLED", "本租户无此启用的内部用户。")
    identity = FeishuIdentity.objects.filter(tenant_id=tenant_id, user=user, status="active").first()
    if not identity or not OPEN_ID_PATTERN.fullmatch(identity.open_id):
        raise NoticeError("FEISHU_UNBOUND", "请核对本人飞书绑定。")
    if FeishuIdentity.objects.filter(tenant_id=tenant_id, status="active", open_id=identity.open_id).exclude(pk=identity.pk).exists():
        raise NoticeError("IDENTITY_AMBIGUOUS", "飞书身份对应多个账号，已阻止投递。")
    stamp = digest([tenant_id, user.pk, app.pk, app.domain, app.app_id,
                    identity.pk, identity.updated_at.isoformat(), identity.open_id])
    return user, app, identity, stamp


def target(tenant_id, video_id):
    binding = VideoSubmitterBinding.objects.filter(tenant_id=tenant_id, video_user_id=video_id, enabled=True).first()
    if not binding:
        raise NoticeError("VIDEO_USER_UNMAPPED", "视频生产台账号尚未核对绑定或已停用。")
    user, app, identity, stamp = _identity(tenant_id, binding.user_id)
    if stamp != binding.identity_digest:
        raise NoticeError("BINDING_CHANGED", "应用或飞书绑定已变更，请重新核对。")
    return user, app, identity, binding.version


@transaction.atomic
def _manage(actor, data):
    require(isinstance(data, dict) and data.keys() <= {"action", "video_user_id", "system_user_id", "confirmation"}, "请求字段")
    video_id, action = data.get("video_user_id"), data.get("action")
    require(isinstance(video_id, str) and USER_ID.fullmatch(video_id), "video_user_id")
    require(action in ("inspect", "bind", "disable"), "action")
    tenant = Tenant.objects.select_for_update().get(pk=actor.tenant_id)
    require(tenant.status == "active", "tenant")
    row = VideoSubmitterBinding.objects.select_for_update().filter(tenant=tenant, video_user_id=video_id).first()
    previous = row.user_id if row else None
    revision = row.version if row else 0
    if action != "disable":
        uid = data.get("system_user_id")
        require(type(uid) is int and 0 < uid < 2**63, "system_user_id")
        user, app, identity, stamp = _identity(tenant.pk, uid)
        confirmation = digest([actor.pk, video_id, revision, stamp])
        if action == "inspect":
            return {"video_user_id": video_id, "current_user_id": previous, "version": revision,
                    "enabled": bool(row and row.enabled), "system_user_id": uid, "username": user.username,
                    "full_name": user.full_name, "app_id": app.app_id, "open_id_suffix": identity.open_id[-4:],
                    "confirmation": confirmation}
        require(data.get("confirmation") == confirmation, "需重新核对绑定")
        row, _ = VideoSubmitterBinding.objects.update_or_create(
            tenant=tenant, video_user_id=video_id,
            defaults={"user": user, "version": revision + 1, "enabled": True, "identity_digest": stamp})
    else:
        require(row and row.enabled and type(data.get("system_user_id")) is int
                and data["system_user_id"] == previous, "当前绑定")
        row.enabled = False
        row.version += 1
        row.save()
    audit = {"actor_id": actor.pk, "previous_user_id": previous, "system_user_id": row.user_id, "video_user_id": video_id,
             "version": row.version, "action": action, "source": VIDEO_SOURCE}
    FeishuOperation.objects.create(tenant=tenant, operation_type="video_binding", status="success",
                                   reference_type=VIDEO_SOURCE, reference_id=video_id, masked_detail=audit)
    return audit


@api_view(["POST"])
@permission_classes([IsFeishuIdentityUser])
def manage_binding(request):
    try:
        return success_response(_manage(request.user, request.data))
    except NoticeError as exc:
        raise ValidationError({"code": exc.code, "detail": str(exc)}) from exc
