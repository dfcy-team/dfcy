"""Bridge feedback records to the existing issue workflow without a second queue."""
from django.db.models import CharField, Q
from django.db.models.functions import Cast
from django.http import Http404
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.issue_tracking.models import Issue, MenuRule
from apps.permissions.services import check_user_permission
from .models import InfluencerRequirement

RECORD_TYPE = "influencer_requirement"
REQUIREMENT_PATH = "/influencers/requirements"


class AlreadyTracked(APIException):
    status_code = 409
    default_detail = "这条需求已发起事件跟踪，请刷新需求列表查看。"


def can_review(user):
    return check_user_permission(user, "influencers.requirements.review")


def accessible_requirements(user):
    rows = InfluencerRequirement.objects.filter(tenant_id=user.tenant_id)
    if can_review(user):
        return rows
    if check_user_permission(user, "influencers.requirements.submit"):
        return rows.filter(author=user)
    return rows.none()


def tracking_rule(tenant_id):
    return MenuRule.objects.filter(
        tenant_id=tenant_id, menu_key=REQUIREMENT_PATH, enabled=True, scope__in=("record", "both"),
    ).first()


def linked_issues(tenant_id, record_ids):
    return Issue.objects.filter(
        tenant_id=tenant_id, record_type=RECORD_TYPE, record_id__in=[str(pk) for pk in record_ids],
    )


def lock_requirement_for_issue(user, data):
    # Both promotion and the old progress endpoint lock the requirement first.
    pk = str(data.get("record_id", ""))
    if not pk.isascii() or not pk.isdecimal() or len(pk) > 19 or not 0 < int(pk) <= 2**63 - 1:
        raise ValidationError("关联需求编号无效。")
    row = accessible_requirements(user).select_for_update().filter(pk=int(pk)).first()
    if row is None:
        raise Http404
    if linked_issues(user.tenant_id, [row.pk]).exists():
        raise AlreadyTracked()
    if row.status == InfluencerRequirement.Status.COMPLETED:
        raise ValidationError("已完成的需求不能发起新的事件跟踪。")
    owner = row.accepted_by_id or row.assignee_id
    if owner and owner != data["assignee"].pk:
        raise ValidationError("请使用需求已指定的完成人作为主处理人。")
    if not can_review(data["assignee"]) or any(not can_review(person) for person in data.get("collaborators", [])):
        raise PermissionDenied("主处理人和协办人必须有达人需求处理权限。")
    return row


def require_tracking_operator(user):
    if not can_review(user):
        raise PermissionDenied("关联需求的处理人必须具有需求处理权限。")


def visible_tracking_issues(user):
    from apps.issue_tracking.access import visible

    rows = visible(user)
    if can_review(user):
        return rows
    records = accessible_requirements(user).order_by().annotate(identity=Cast("pk", CharField())).values("identity")
    return rows.filter(~Q(record_type=RECORD_TYPE) | Q(record_id__in=records))


def tracking_rows(user, record_ids):
    qs = linked_issues(user.tenant_id, record_ids)
    visible_ids = set(visible_tracking_issues(user).filter(pk__in=qs.order_by().values("pk")).values_list("pk", flat=True))
    return {issue.record_id: {
        "id": issue.pk if issue.pk in visible_ids else None,
        "status": issue.status if issue.pk in visible_ids else None,
        "close_reason": issue.close_reason if issue.pk in visible_ids else "",
        "assignee_name": (issue.assignee.full_name or issue.assignee.username) if issue.pk in visible_ids else "",
    } for issue in qs.select_related("assignee").order_by("id")}
