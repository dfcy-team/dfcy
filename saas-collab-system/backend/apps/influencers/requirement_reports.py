"""Read-only aggregate reports for the existing, tenant-scoped requirements desk."""
from datetime import datetime,time,timedelta,date
from django.core.paginator import Paginator
from django.db.models import Q,F,Count,Avg,Value,CharField,Case,When
from django.db.models.functions import Coalesce,NullIf
from django.utils import timezone
from rest_framework import serializers
from apps.common.responses import success_response
from .feedback_maintenance import BEIJING,OPEN
from .requirement_workflow import LABEL

LEGACY='legacy'

def inherited(user):
    from .models import InfluencerRequirement
    from apps.permissions.services import check_user_permission
    return (InfluencerRequirement.objects.filter(tenant_id=user.tenant_id,accepted_by_id=user.pk,
        system_source__category=LEGACY).exists() and check_user_permission(user,'influencers.requirements.review'))

class Filters(serializers.Serializer):
    report=serializers.ChoiceField(choices=('stats','schedule','people','versions'))
    page=serializers.IntegerField(min_value=1,max_value=1000000,default=1)
    version=serializers.CharField(max_length=80,allow_blank=True,required=False)
    from_date=serializers.DateField(required=False)
    to_date=serializers.DateField(required=False)

def report(rows,params):
    form=Filters(data={k:v for k,v in params.items() if v!=''})
    form.is_valid(raise_exception=True)
    data=form.validated_data
    start,end=data.get('from_date'),data.get('to_date')
    if (start and end and start>end) or end==date.max:
        raise serializers.ValidationError('请检查起止日期。')
    rows=rows.order_by()
    if start:
        rows=rows.filter(created_at__gte=datetime.combine(start,time.min,BEIJING))
    if end:
        rows=rows.filter(created_at__lt=datetime.combine(end+timedelta(days=1),time.min,BEIJING))
    if data.get('version')=='未登记':
        rows=rows.filter(Q(workflow_state__version='')|Q(workflow_state__isnull=True))
    elif data.get('version'):
        rows=rows.filter(workflow_state__version=data['version'])
    today=timezone.now().astimezone(BEIJING).date()
    closed=Q(status='completed')
    late=Q(workflow_state__stage__in=OPEN,workflow_state__due_date__lt=today)&~closed
    counts=dict(total=Count('pk'),closed=Count('pk',filter=closed),open=Count('pk',filter=~closed),
        overdue=Count('pk',filter=late),awaiting=Count('pk',filter=Q(workflow_state__stage='released')))
    mode=data['report']
    if mode=='stats':
        summary=rows.aggregate(**counts,unassigned=Count('pk',filter=Q(assignee_id=None,accepted_by_id=None)&~closed))
        for field,number,base in [('completion_rate','closed','total'),('overdue_rate','overdue','open')]:
            summary[field]=round(summary[number]*100/summary[base],1) if summary[base] else None
        return success_response({'count':1,'page':1,'results':[summary]})
    if mode=='versions':
        qs=rows.annotate(version=Coalesce(NullIf('workflow_state__version',Value('')),Value('未登记'),output_field=CharField())).values('version').annotate(**counts).order_by('-total','version')
    else:
        rows=rows.annotate(owner_key=Coalesce('accepted_by_id','assignee_id'),
            owner=Coalesce(NullIf('accepted_by__full_name',Value('')),'accepted_by__username',
                NullIf('assignee__full_name',Value('')),'assignee__username',Value('未指派'),output_field=CharField()))
        if mode=='people':
            qs=rows.values('owner_key','owner').annotate(**counts,elapsed=Avg(F('accepted_at')-F('created_at'),
                filter=Q(accepted_at__gte=F('created_at')))).order_by('-open','owner','owner_key')
        else:
            qs=rows.annotate(stage=F('workflow_state__stage'),planned_start=F('workflow_state__planned_start'),
                due_date=F('workflow_state__due_date'),version=F('workflow_state__version'),
                overdue=Case(When(late,then=Value(True)),default=Value(False))).values(
                'id','title','owner','stage','status','planned_start','due_date','version','overdue'
                ).order_by('-overdue',F('due_date').asc(nulls_last=True),'-pk')
    page=Paginator(qs,20).get_page(data['page'])
    result=list(page)
    for item in result:
        if mode=='people':
            elapsed=item.pop('elapsed')
            item.pop('owner_key')
            item['avg_accept_hours']=round(elapsed.total_seconds()/3600,1) if elapsed is not None else None
        if mode=='schedule':
            status=item.pop('status')
            item['stage']=LABEL.get(item['stage']) or {'accepted':'待评估','pending':'待接收','completed':'已关闭','in_progress':'开发中'}.get(status,status)
    return success_response({'count':page.paginator.count,'page':page.number,'results':result})
