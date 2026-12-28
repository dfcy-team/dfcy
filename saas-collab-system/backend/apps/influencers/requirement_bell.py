"""System feedback uses its own message namespace, never event-task rows."""
from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast, Concat
from apps.audit.models import NotificationMessage as Message
from apps.permissions.services import check_user_permission
from .models import InfluencerRequirement as Requirement

PREFIX = "system-requirement:"


def notify(row, actor, assignment=False):
    if assignment:
        Message.objects.filter(tenant_id=row.tenant_id, message_type=PREFIX+"assigned:"+str(row.pk)).update(status=Message.Status.ARCHIVED)
    recipient = row.assignee if assignment else row.author
    if not recipient or recipient.pk == actor.pk or recipient.tenant_id != row.tenant_id or not recipient.is_active:
        return
    scope = "assigned" if assignment else "mine"
    action = "请接收需求" if assignment else "需求" + row.get_status_display()
    Message.objects.create(tenant_id=row.tenant_id, user=recipient, title=row.title[:200],
                           message=action, message_type=f"{PREFIX}{scope}:{row.pk}")


def messages(user):
    records = Message.objects.filter(tenant_id=user.tenant_id, user_id=user.pk,
        message_type__startswith=PREFIX).exclude(status=Message.Status.ARCHIVED)
    if not user.tenant_id or not user.is_active or user.user_type != "internal" or not records.exists():
        return Message.objects.none()
    process = check_user_permission(user, "workflow.requirements.process")
    if not (process or check_user_permission(user, "workflow.requirements.submit") or
            check_user_permission(user, "workflow.requirements.review")):
        return Message.objects.none()
    rows = Requirement.objects.filter(tenant_id=user.tenant_id, system_source__isnull=False)
    def keys(q, scope):
        return q.order_by().annotate(key=Concat(Value(PREFIX+scope+":"),Cast("pk",CharField()),output_field=CharField())).values("key")
    condition = Q(message_type__in=keys(rows.filter(author_id=user.pk),"mine"))
    if process:
        from .requirement_feedback import assigned_to
        condition |= Q(message_type__in=keys(rows.filter(assigned_to(user)),"assigned"))
    elif check_user_permission(user,'influencers.requirements.review'):
        condition |= Q(message_type__in=keys(rows.filter(system_source__category='legacy',accepted_by_id=user.pk),'assigned'))
    return records.filter(condition)


def serialize(item):
    _, scope, pk = item.message_type.split(":")
    return dict(id=PREFIX+str(item.pk), source="system_requirement", requirement_id=int(pk),
                scope=scope, title=item.title, message=item.message, created_at=item.created_at,
                read_at=item.read_at, target="workflow_requirements")
