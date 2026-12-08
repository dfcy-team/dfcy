import csv,io
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.contrib.auth import get_user_model
from rest_framework.views import APIView
from rest_framework.exceptions import PermissionDenied,ValidationError
from apps.permissions.services import check_user_permission
from .models import GeneralSetting,Reminder,Report,Delivery
from .services import has_menu_access, may_read

def manager(user):
    return user.is_authenticated and user.is_active and user.user_type=='internal' and user.tenant_id and has_menu_access(user,'menu.inventory.settings.view') and check_user_permission(user,'inventory.settings.manage')
def require(user):
    if not manager(user):raise PermissionDenied()
def ok(data):
    from rest_framework.response import Response
    return Response({'success':True,'code':'OK','message':'','data':data})
def serialize(r):
    from django.db.models import Count
    latest=Report.objects.filter(reminder=r).order_by('-created_at').first()
    status={row['state']:row['total'] for row in Delivery.objects.filter(report=latest).values('state').annotate(total=Count('pk'))} if latest else {}
    failed=Delivery.objects.filter(report=latest).exclude(error='').order_by('-pk').values_list('error',flat=True).first() if latest else None
    return {'latest_report_id':str(latest.pk) if latest else None,**{'id':r.pk,'name':r.name,'enabled':r.enabled,'recipient_mode':r.recipient_mode,'days':r.days,'country_codes':r.country_codes,'interval_hours':r.interval_hours,'next_run_at':r.next_run_at,'feishu_enabled':r.feishu_enabled,'internal_enabled':r.internal_enabled,'recipient_ids':list(r.recipients.values_list('pk',flat=True)),'last_error':r.last_error}, 'last_error':r.last_error or failed or '', 'delivery_status':status, 'last_sent_at':r.last_sent_at}
from django.db import transaction
from django.db.models import F,Value,CharField
class SettingsView(APIView):
    def get(self,request):
        require(request.user);s=GeneralSetting.objects.filter(tenant_id=request.user.tenant_id).first() or GeneralSetting(tenant_id=request.user.tenant_id);return ok({'age_warning_days':s.age_warning_days,'turnover_warning_days':s.turnover_warning_days,'revision':s.revision})
    @transaction.atomic
    def patch(self,request):
        require(request.user);s,_=GeneralSetting.objects.select_for_update().get_or_create(tenant_id=request.user.tenant_id)
        for key in ['age_warning_days','turnover_warning_days']:
            if key in request.data:
                v=request.data[key]
                if type(v)is not int or not 1<=v<=36500:raise ValidationError({key:'请输入1至36500的整数'})
                setattr(s,key,v)
        s.revision+=1;s.save();return self.get(request)
class ReminderView(APIView):
    def get(self,request,pk=None):
        require(request.user);q=Reminder.objects.filter(tenant_id=request.user.tenant_id)
        return ok(serialize(get_object_or_404(q,pk=pk)) if pk else {'results':[serialize(r) for r in q],'count':q.count()})
    def post(self,request):return self.save(request)
    def patch(self,request,pk):return self.save(request,pk)
    def save(self,request,pk=None):
        from django.db import transaction
        from django.utils.dateparse import parse_datetime
        from django.utils import timezone
        require(request.user)
        with transaction.atomic():
            r=get_object_or_404(Reminder.objects.select_for_update(),pk=pk,tenant_id=request.user.tenant_id) if pk else Reminder(tenant_id=request.user.tenant_id,creator=request.user,next_run_at=timezone.now())
            data=request.data
            for key in ['name','enabled','recipient_mode','days','country_codes','interval_hours','feishu_enabled','internal_enabled']:
                if key in data:setattr(r,key,data[key])
            if type(r.days)is not int or (r.days not in [30,90,120] and not 121<=r.days<=36500):raise ValidationError({'days':'请选择30、90、120天，或填写121至36500天'})
            if type(r.interval_hours)is not int or not 1<=r.interval_hours<=8760:raise ValidationError({'interval_hours':'请输入1至8760小时'})
            if not isinstance(r.name,str) or not 1<=len(r.name)<=100:raise ValidationError({'name':'请输入名称'})
            for key in ['enabled','internal_enabled','feishu_enabled']:
                if type(getattr(r,key))is not bool:raise ValidationError({key:'请使用布尔值'})
            if not isinstance(r.country_codes,list) or any(not isinstance(c,str) or len(c)>10 for c in r.country_codes):raise ValidationError({'country_codes':'国家列表无效'})
            if 'next_run_at' in data:
                r.next_run_at=parse_datetime(str(data['next_run_at']))
                if not r.next_run_at or timezone.is_naive(r.next_run_at):raise ValidationError({'next_run_at':'请输入含时区日期'})
            if r.recipient_mode not in ('manual','spu_owners'):raise ValidationError({'recipient_mode':'接收模式无效'})
            if r.recipient_mode=='spu_owners' and r.enabled:
                from .owner_routing import ownership_ready
                ownership_ready()
            ids=data.get('recipient_ids',list(r.recipients.values_list('pk',flat=True)) if pk else [])
            if not isinstance(ids,list) or len(ids)>200 or any(type(v)is not int for v in ids):raise ValidationError({'recipient_ids':'接收人无效'})
            users=get_user_model().objects.filter(pk__in=ids,tenant_id=request.user.tenant_id,is_active=True,user_type='internal')
            if r.recipient_mode=='manual' and users.count()!=len(set(ids)):raise ValidationError({'recipient_ids':'存在无效或非本租户接收人'})
            if r.enabled and (r.recipient_mode=='manual' and not ids or not(r.feishu_enabled or r.internal_enabled)):raise ValidationError('启用前请选择渠道及有效接收人')
            if r.enabled and not has_menu_access(request.user,'menu.sales_management.inventory_age_turnover.view'):
                raise ValidationError('当前账号需要库龄与周转分析查看权限，才能启用或编辑已启用的自动提醒')
            from apps.masterdata.models import CountrySiteMaster
            valid=set(CountrySiteMaster.objects.filter(tenant_id=request.user.tenant_id,status='active').values_list('country_code',flat=True))
            if not set(r.country_codes)<=valid:raise ValidationError({'country_codes':'存在无效国家'})
            if r.recipient_mode=='manual' and r.enabled and r.internal_enabled:
                for user in users:
                    profile=getattr(user,'internal_profile',None)
                    from apps.tenants.models import Department
                    if not profile or profile.tenant_id!=request.user.tenant_id or not profile.department_id or not Department.objects.filter(pk=profile.department_id,tenant_id=request.user.tenant_id,status='active').exists():raise ValidationError({'recipient_ids':'内部事件接收人必须设置同租户部门'})
            r.creator=request.user
            r.save();r.recipients.set(users)
        return ok(serialize(r))
class OptionsView(APIView):
    def get(self,request):
        require(request.user)
        from apps.masterdata.models import CountrySiteMaster
        return ok({'recipients':list(get_user_model().objects.filter(tenant_id=request.user.tenant_id,is_active=True,user_type='internal').annotate(first_name=F('full_name'),last_name=Value('',output_field=CharField())).values('id','username','first_name','last_name')),'internal_recipient_notice':'内部事件接收人须在人员档案配置部门','countries':list(CountrySiteMaster.objects.filter(tenant_id=request.user.tenant_id,status='active').values('id','name','country_code'))})
class ReportView(APIView):
    permission_classes=[]
    def get(self,request,report_id):
        r=get_object_or_404(Report.objects.select_related('reminder'),pk=report_id)
        if not may_read(request.user,r):raise PermissionDenied()
        from .owner_routing import is_owner_report,project_report
        from .services import tenant_administrator
        if is_owner_report(r):r=project_report(r,request.user,administrator=tenant_administrator(request.user,r.reminder.tenant_id))
        if request.query_params.get('export')=='csv':
            stream=io.StringIO();writer=csv.writer(stream);keys=['country_code','warehouse_name','sku_code','legacy_sku_code','product_name','on_hand'];writer.writerow(keys)
            for row in r.payload['rows']:
                writer.writerow([("'"+str(row.get(k,''))) if str(row.get(k,'')).lstrip().startswith(('=','+','-','@')) else row.get(k,'') for k in keys])
            response=HttpResponse('\ufeff'+stream.getvalue(),content_type='text/csv; charset=utf-8');response['Content-Disposition']='attachment; filename="inventory-no-sales.csv"';return response
        return ok({'id':str(r.pk),'name':r.payload.get('name',r.reminder.name),'days':r.payload.get('days',r.reminder.days),'summary':{'name':r.payload.get('name',r.reminder.name),**{k:r.payload[k] for k in ['sku_count','row_count','on_hand']}},'created_at':r.created_at,'scheduled_at':r.scheduled_at,'recipient_mode':r.reminder.recipient_mode,**r.payload})
