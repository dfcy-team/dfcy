from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from apps.audit.models import NotificationMessage
from apps.audit.services import write_operation_log
from apps.common.responses import success_response
from .models import RequirementWorkflow as Flow, InfluencerRequirement as Requirement
from .requirement_bell import PREFIX
from .feedback_maintenance import overdue, urge

Status = Requirement.Status
LABEL = {'pending':'待接收','assessment':'待评估','assessed':'待排期','scheduled':'已排期',
         'developing':'开发中','testing':'测试中','released':'待发起人验收','closed':'已关闭'}
NEXT = {'assess':'assessed','schedule':'scheduled','start':'developing','test':'testing',
        'release':'released','accept':'closed','return':'developing'}
ACTIONS = {'assessment':['assess'],'assessed':['schedule'],'scheduled':['start'],
           'developing':['test'],'testing':['release','return'],'released':['accept','return']}
EVENT = {'assess':'评估完成','schedule':'已排期','start':'开始开发','test':'提交测试',
         'release':'已上线，待验收','accept':'验收通过并关闭','return':'退回开发'}


def allowed(stage, user, author, owner, processor):
    if stage == 'released':
        return ACTIONS[stage] if user.pk == author else []
    return ACTIONS.get(stage, []) if processor and user.pk == owner else []


def describe(flow, user, author, owner, processor, status):
    stage = flow.stage if flow else {Status.PENDING:'pending',Status.ACCEPTED:'assessment',
        Status.IN_PROGRESS:'developing',Status.COMPLETED:'closed'}[status]
    flow = flow or Flow()
    late = overdue(flow,timezone.now())
    actions = list(allowed(stage,user,author,owner,processor))
    if late and owner and author == user.pk and author != owner:
        actions.append('urge')
    return dict(stage=stage, label=LABEL[stage], overdue=late, actions=actions,
        revision=flow.revision,assessment=flow.assessment,planned_start=flow.planned_start,
        due_date=flow.due_date,version=flow.version,history=flow.history)


def todos(rows,user,processor,assigned):
    check = Q(workflow_state__stage='released')
    condition = Q(author_id=user.pk) & check
    if processor:
        condition |= assigned(user) & (Q(workflow_state__isnull=True) | ~check)
    todo = rows.filter(condition,system_source__isnull=False).exclude(status=Status.COMPLETED)
    records = list(todo.order_by('-pk').values('id','title','status','workflow_state__stage','workflow_state__due_date')[:5])
    for item in records:
        stage = item.pop('workflow_state__stage')
        due=item.pop('workflow_state__due_date')
        if stage:
            from .feedback_maintenance import BEIJING,OPEN
            if stage in OPEN and due and due < timezone.now().astimezone(BEIJING).date():
                item['overdue']=True
            item.update(scope='mine' if stage=='released' else 'assigned',stage_label=LABEL[stage])
    return success_response({'count':todo.count(),'results':records})


class Transition(serializers.Serializer):
    workflow_action = serializers.ChoiceField(choices=tuple(NEXT)+('urge',))
    revision = serializers.IntegerField(min_value=0)
    note = serializers.CharField(required=False,allow_blank=True,max_length=2000)
    version = serializers.CharField(required=False,allow_blank=True,max_length=80)
    planned_start = serializers.DateField(required=False)
    due_date = serializers.DateField(required=False)


def advance(row,request,processor):
    form=Transition(data=request.data)
    form.is_valid(raise_exception=True)
    data=form.validated_data
    act=data['workflow_action']
    user=request.user
    if not hasattr(row,'system_source') or row.status not in (Status.ACCEPTED,Status.IN_PROGRESS):
        raise serializers.ValidationError('该需求不在可办理阶段，请刷新。')
    flow=Flow.objects.select_for_update().filter(requirement=row).first()
    if not flow:
        flow=Flow(requirement=row,stage='assessment' if row.status==Status.ACCEPTED else 'developing')
    if data['revision']!=flow.revision:
        raise serializers.ValidationError('进度已变化，请刷新后重试。')
    if act=='urge':
        return urge(row,flow,user)
    if act not in allowed(flow.stage,user,row.author_id,row.accepted_by_id,processor):
        raise PermissionDenied('当前阶段不允许此操作，验收仅限发起人。')
    note=data.get('note','')
    if act in ('assess','return') and not note:
        raise serializers.ValidationError('请填写评估结论或退回原因。')
    previous=flow.stage
    if act=='assess':
        flow.assessment=note
    if act=='schedule':
        if not data.get('planned_start') or not data.get('due_date') or data['due_date']<data['planned_start']:
            raise serializers.ValidationError('请填写计划开始和预计完成日期，完成日期不能早于开始日期。')
        flow.planned_start=data['planned_start']
        flow.due_date=data['due_date']
    if act=='release':
        if not data.get('version'):
            raise serializers.ValidationError('请填写实际上线版本号。')
        flow.version=data['version']
    flow.stage=NEXT[act]
    flow.revision+=1
    flow.history.append(dict(label=EVENT[act],actor=user.full_name or user.username,
        at=timezone.localtime().isoformat(),note=note,version=flow.version,
        planned_start=str(flow.planned_start or ''),due_date=str(flow.due_date or '')))
    if act=='return':
        flow.version=''
    flow.save()
    row.status=Status.COMPLETED if act=='accept' else (Status.ACCEPTED if act in ('assess','schedule') else Status.IN_PROGRESS)
    row.save(update_fields=['status'])
    to_owner=previous=='released'
    recipient=row.accepted_by if to_owner else row.author
    if recipient and recipient.pk!=user.pk and recipient.is_active and recipient.tenant_id==row.tenant_id:
        scope='assigned' if to_owner else 'mine'
        NotificationMessage.objects.create(user=recipient,tenant_id=row.tenant_id,title=row.title[:200],
            message=EVENT[act]+(' · '+flow.version if flow.version else ''),
            message_type=f'{PREFIX}{scope}:{row.pk}')
    write_operation_log(tenant=user.tenant,user=user,module='influencers',action='requirement_workflow',
        object_type='influencer_requirement',object_id=row.pk,before_data={'stage':previous},
        after_data={'stage':flow.stage,'revision':flow.revision,'action':act})
    return success_response({'id':row.pk,'status':row.status,'stage':flow.stage,'revision':flow.revision})



