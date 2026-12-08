"""Report-scoped SPU handling uses existing issue workflow and participant ACL."""
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.views import APIView
from rest_framework.exceptions import PermissionDenied,ValidationError
from apps.products.models import ProductSKU
from apps.tenants.models import Department
from apps.issue_tracking.models import Issue,Event,Notification
from apps.issue_tracking.access import visible
from .models import Report,ReportSPUCase,Delivery
from .services import may_read,tenant_administrator,is_report_recipient
from .api import ok


def report_for(user,report_id,lock=False):
    qs=Report.objects.select_related('reminder')
    if lock:qs=qs.select_for_update()
    report=get_object_or_404(qs,pk=report_id)
    if not may_read(user,report):raise PermissionDenied('该报表不可访问或接收权限已撤销')
    from .owner_routing import is_owner_report,project_report
    return project_report(report,user,administrator=tenant_administrator(user,report.reminder.tenant_id)) if is_owner_report(report) else report


def spu_groups(report):
    rows=report.payload.get('rows',[])
    ids={r.get('sku_id') for r in rows if type(r.get('sku_id')) is int}
    # Freeze first-view taxonomy separately from immutable stock/sales payload.
    if report.spu_projection is None:
        projection={str(r['id']):r for r in ProductSKU.objects.filter(tenant_id=report.reminder.tenant_id,spu__tenant_id=report.reminder.tenant_id,pk__in=ids).values('id','spu_id','spu__spu_code','spu__legacy_spu_code','spu__product_name')}
        report.spu_projection=projection;report.save(update_fields=['spu_projection'])
    skus={int(k):v for k,v in report.spu_projection.items()}
    groups={}
    for row in rows:
        sku=skus.get(row.get('sku_id'));country=str(row.get('country_code') or '')
        key=country+':'+str(sku['spu_id']) if sku else country+':unmapped:'+str(row.get('sku_id') or row.get('sku_code') or '')
        if key not in groups:
            groups[key]={'key':key,'country_code':country,'spu_id':sku['spu_id'] if sku else None,'spu_code':sku['spu__spu_code'] if sku else '', 'legacy_spu_code':sku['spu__legacy_spu_code'] if sku else '', 'product_name':sku['spu__product_name'] if sku else '未关联SPU','rows':[],'sku_count':0,'on_hand':0,'issue':None,'can_select':bool(sku)}
        group=groups[key];group['rows'].append(row);group['on_hand']+=row.get('on_hand') or 0
    for group in groups.values():group['sku_count']=len({r.get('sku_id') or r.get('sku_code') for r in group['rows']})
    return groups


def eligible_assignees(tenant_id):
    return get_user_model().objects.filter(tenant_id=tenant_id,user_type='internal',is_active=True,internal_profile__tenant_id=tenant_id,internal_profile__department__tenant_id=tenant_id,internal_profile__department__status='active').select_related('internal_profile__department').order_by('full_name','username')


def brief(issue,key=None):
    return {'id':issue.pk,'group_key':key,'status':issue.status,'title':issue.title,'assignee_name':issue.assignee.full_name or issue.assignee.username,'due_at':issue.due_at}


class ReportIssuesView(APIView):
    permission_classes=[]

    @transaction.atomic
    def get(self,request,report_id):
        report=report_for(request.user,report_id,lock=True)
        from .owner_routing import is_owner_report,owner_group_reports,owner_group_key
        owner_report=is_owner_report(report); admin=tenant_administrator(request.user,report.reminder.tenant_id)
        reports=owner_group_reports(report,request.user,administrator=admin) if owner_report else [report]
        groups={}
        for subreport in reports:
            subgroups=spu_groups(subreport)
            for key,group in subgroups.items():
                group['key']=owner_group_key(subreport,key)
                group['owner_name']=getattr(subreport,'_owner_name','')
                group['owner_id']=getattr(subreport,'_owner_recipient_id',None)
                if owner_report and group['owner_id']!=request.user.pk:group['can_select']=False
                group['platform_types']=sorted({p for row in group['rows'] for p in row.get('platform_types',[])})
                groups[group['key']]=group
        if owner_report:
            from .owner_routing import current_partition,original,_project
            own_part=current_partition(request.user,report)
            own_view=_project(original(report),own_part,request.user.pk) if own_part else None
            own_keys={owner_group_key(own_view,key) for key in spu_groups(own_view)} if own_view else set()
            for key,group in groups.items():
                if key not in own_keys:group['can_select']=False
        actual_recipient=is_report_recipient(request.user,report)
        if not actual_recipient:
            for group in groups.values():group['can_select']=False
        cases=ReportSPUCase.objects.filter(report=report).select_related('issue__assignee')
        accessible=set(visible(request.user).filter(inventory_spu_case__report=report).values_list('pk',flat=True))
        for case in cases:
            group=groups.get(case.group_key)
            if group:
                group['can_select']=False
                if case.issue_id in accessible:group['issue']=brief(case.issue,case.group_key)
                else:group['handling_exists']=True
        users=[{'id':u.pk,'full_name':u.full_name,'username':u.username,'department_name':u.internal_profile.department.name} for u in eligible_assignees(report.reminder.tenant_id) if not owner_report or u.pk==request.user.pk]
        tasks=[]
        deliveries=Delivery.objects.filter(report_id=report.pk,channel='internal').select_related('recipient','issue__assignee').exclude(issue__isnull=True)
        deliveries=deliveries.filter(issue_id__in=visible(request.user).values('pk'))
        if not admin:deliveries=deliveries.filter(recipient=request.user)
        for item in deliveries:
            if item.issue_id:tasks.append({**brief(item.issue),'state':item.state,'recipient_name':item.recipient.full_name or item.recipient.username})
        return ok({'groups':list(groups.values()),'assignees':users,'responsibility_mode':'spu_owners' if owner_report else 'manual','reminder_tasks':tasks})

    @transaction.atomic
    def post(self,request,report_id):
        report=report_for(request.user,report_id,lock=True)
        from .owner_routing import is_owner_report,project_report,owner_group_key
        if not is_report_recipient(request.user,report):raise PermissionDenied('管理员可查看进度，发起处理需为指定接收人')
        if is_owner_report(report):report=project_report(report,request.user,administrator=False)
        data=request.data
        if not isinstance(data,dict):raise ValidationError('请求内容必须为对象')
        keys=data.get('group_keys')
        if not isinstance(keys,list) or not 1<=len(keys)<=100 or any(not isinstance(k,str) or len(k)>80 for k in keys) or len(keys)!=len(set(keys)):
            raise ValidationError('请选择1至100个不同的SPU')
        groups=spu_groups(report)
        if is_owner_report(report):
            groups={owner_group_key(report,key):value for key,value in groups.items()}
            for key,value in groups.items():value['key']=key
        if any(key not in groups or not groups[key]['spu_id'] for key in keys):raise ValidationError('选择的SPU不在该报表中或尚未关联SPU')
        assignee_id=data.get('assignee_id')
        if type(assignee_id)is not int:raise ValidationError('请选择处理人')
        if is_owner_report(report) and assignee_id!=request.user.pk:raise ValidationError('负责人提醒由对应SPU负责人处理')
        assignee=eligible_assignees(report.reminder.tenant_id).filter(pk=assignee_id).first()
        if not assignee:raise ValidationError('请选择已配置同租户有效部门的在职处理人')
        plan=data.get('plan','')
        if not isinstance(plan,str) or not plan.strip() or len(plan)>5000:raise ValidationError('请填写不超过5000字的处理计划')
        raw=data.get('due_at')
        try:due=parse_datetime(raw) if isinstance(raw,str) else None
        except ValueError:due=None
        if not due or timezone.is_naive(due) or due<=timezone.now() or due>timezone.now()+timedelta(days=3650):raise ValidationError('请选择未来的计划完成时间')
        created=0;issues=[]
        for key in keys:
            existing=ReportSPUCase.objects.filter(report=report,group_key=key).select_related('issue__assignee').first()
            if existing:
                if not visible(request.user).filter(pk=existing.issue_id).exists():raise ValidationError('所选SPU已有处理事件，请联系发起人')
                issues.append(brief(existing.issue,key));continue
            g=groups[key]
            link='/inventory/reminder-reports/'+str(report.pk)
            title=f"有库存无销售处理 · {g['country_code']} · {g['spu_code'] or g['legacy_spu_code']}"[:200]
            description=f"商品：{g['product_name']}\n新SPU：{g['spu_code']}；旧SPU：{g['legacy_spu_code']}\n国家：{g['country_code']}；SKU：{g['sku_count']}；库存：{g['on_hand']}\n处理计划：{plan.strip()}\n来源报表：{link}"
            if is_owner_report(report):
                title='无销售库存处理计划'
                description=f'处理计划：{plan.strip()}\n业务明细请查看本人权限范围内的来源报表：{link}'
            # Neutral generic issue context keeps existing feedback/reassign validation intact.
            issue=Issue.objects.create(tenant_id=report.reminder.tenant_id,creator=request.user,assignee=assignee,department=assignee.internal_profile.department,title=title,description=description,due_at=due,record_number='' if is_owner_report(report) else (g['country_code']+' '+g['spu_code'])[:100])
            Event.objects.create(issue=issue,actor=request.user,action='create',content=description,data={'source':'inventory_spu_followup','report_id':str(report.pk),'group_key':key,'spu_id':g['spu_id'],'spu_code':g['spu_code'],'legacy_spu_code':g['legacy_spu_code'],'country_code':g['country_code'],'sku_count':g['sku_count'],'on_hand':g['on_hand'],'plan':plan.strip()} if not is_owner_report(report) else {'source':'inventory_spu_followup','report_id':str(report.pk),'plan':plan.strip()})
            Notification.objects.create(issue=issue,recipient=assignee,action='assigned')
            ReportSPUCase.objects.create(report=report,group_key=key,issue=issue)
            issues.append(brief(issue,key));created+=1
        return ok({'issues':issues,'created_count':created,'existing_count':len(issues)-created})
