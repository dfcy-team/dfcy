"""Tenant-specific feedback entitlements and overdue internal reminders."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from apps.accounts.models import CustomUser
from apps.tenants.models import Department, Tenant
from apps.permissions.models import Role, UserRole
from apps.permissions.services import check_user_permission
from apps.audit.models import NotificationMessage
from apps.common.responses import success_response
from .models import RequirementWorkflow as Flow, InfluencerRequirement as Requirement
from .requirement_bell import PREFIX

BEIJING = ZoneInfo('Asia/Shanghai')
MENU = 'menu.workflow.workflow_requirements.view'
SUBMIT = 'workflow.requirements.submit'
PROCESS = 'workflow.requirements.process'
MANAGED = (
    ('system_feedback_submitter', 'system-feedback-20261212', {MENU,SUBMIT}),
    ('system_feedback_handler', 'feedback-tech-20261212', {MENU,SUBMIT,PROCESS}),
)
OPEN = ('scheduled','developing','testing')


@transaction.atomic
def reconcile(tenant, dept):
    members = CustomUser.objects.filter(tenant_id=tenant,is_active=True,user_type='internal')
    # Administrators use the built-in role directly. Membership-specific
    # grants must not remove access in a different organization context.
    administrators = UserRole.objects.filter(
        tenant_id=tenant, role__tenant_id=tenant, role__code='administrator',
        role__status='active', status='active', membership__isnull=True,
    ).filter(Q(valid_until__isnull=True) | Q(valid_until__gt=timezone.now()))
    members = members.exclude(is_superuser=True).exclude(pk__in=administrators.values('user_id'))
    tech = Department.objects.filter(tenant_id=tenant,pk=dept,status='active')
    people = set(members.values_list('pk',flat=True))
    engineers = set(members.filter(internal_profile__tenant_id=tenant).filter(
        Q(internal_profile__department__in=tech)|Q(internal_profile__departments__in=tech)
    ).values_list('pk',flat=True))
    result = {}
    for (code,source,expected),wanted in zip(MANAGED,(people,engineers)):
        role = Role.objects.select_for_update().get(tenant_id=tenant,code=code,status='active')
        if set(role.permissions.values_list('code',flat=True)) != expected:
            raise RuntimeError('Feedback automatic role permissions changed: '+code)
        links=UserRole.objects.filter(tenant_id=tenant,role=role,source=source,context_key='tenant',membership__isnull=True)
        have=set(links.values_list('user_id',flat=True))
        if have-wanted:
            links.filter(user_id__in=have-wanted).delete()
        if wanted-have:
            UserRole.objects.bulk_create([UserRole(tenant_id=tenant,user_id=pk,role=role,source=source)
                                          for pk in sorted(wanted-have)])
        result[code]=dict(eligible=len(wanted),added=len(wanted-have),removed=len(have-wanted))
    return result


def overdue(flow,now):
    return bool(flow and flow.stage in OPEN and flow.due_date and
                flow.due_date < now.astimezone(BEIJING).date())


def deliver(row,flow,now,manual=False):
    # Both callers hold the requirement and workflow locks, in that order.
    if not overdue(flow,now) or row.status=='completed':
        return 'not_due'
    owner=row.accepted_by
    if not owner or owner.tenant_id!=row.tenant_id or not owner.is_active or owner.user_type!='internal' or not (
            check_user_permission(owner,PROCESS) or (row.system_source.category=='legacy' and
            check_user_permission(owner,SUBMIT) and check_user_permission(owner,'influencers.requirements.review'))):
        return 'unavailable'
    start=datetime.combine(now.astimezone(BEIJING).date(),time.min,BEIJING)
    kind=PREFIX+'assigned:'+str(row.pk)
    text='发起人催办' if manual else '需求逾期提醒'
    sent=NotificationMessage.objects.filter(tenant_id=row.tenant_id,user_id=owner.pk,message_type=kind,
        created_at__gte=start,created_at__lt=start+timedelta(days=1))
    if manual:
        sent=sent.filter(message__startswith='发起人催办')
    else:
        sent=sent.filter(Q(message__startswith='发起人催办')|Q(message__startswith='需求逾期提醒'))
    if sent.exists():
        return 'duplicate'
    NotificationMessage.objects.create(tenant_id=row.tenant_id,user_id=owner.pk,title=row.title[:200],
        message_type=kind,message=f'{text} · 预计完成 {flow.due_date}，请更新进度')
    return 'sent'


def urge(row,flow,user):
    if row.author_id!=user.pk or row.accepted_by_id==user.pk:
        raise PermissionDenied('仅发起人可催办其他办理人。')
    result=deliver(row,flow,timezone.now(),manual=True)
    if result!='sent':
        raise serializers.ValidationError({'duplicate':'今天已催办，请勿重复发送。','not_due':'当前需求无需催办。',
            'unavailable':'办理人已停用或没有办理权限，请联系管理员。'}[result])
    return success_response({'id':row.pk,'reminded':True})


def run(tenant,dept):
    if not Tenant.objects.filter(pk=tenant,status='active').exists():
        return {'inactive':True}
    stats=reconcile(tenant,dept)
    now=timezone.now()
    local=now.astimezone(BEIJING)
    stats['reminders']={}
    if local.hour<9:
        return stats
    start=datetime.combine(local.date(),time.min,BEIJING)
    sent=set(NotificationMessage.objects.filter(tenant_id=tenant,created_at__gte=start,
        created_at__lt=start+timedelta(days=1),message_type__startswith=PREFIX+'assigned:').filter(
        Q(message__startswith='发起人催办')|Q(message__startswith='需求逾期提醒')).values_list('message_type','user_id'))
    ids=Flow.objects.filter(requirement__tenant_id=tenant,requirement__system_source__isnull=False,
        stage__in=OPEN,due_date__lt=local.date()).exclude(requirement__status='completed').values_list('requirement_id','requirement__accepted_by_id')
    for pk,owner in list(ids):
        if (PREFIX+'assigned:'+str(pk),owner) in sent:
            continue
        with transaction.atomic():
            row=Requirement.objects.select_for_update().filter(tenant_id=tenant,pk=pk).first()
            if not row:
                continue
            flow=Flow.objects.select_for_update().filter(requirement_id=pk).first()
            key=deliver(row,flow,now)
            stats['reminders'][key]=stats['reminders'].get(key,0)+1
    return stats
