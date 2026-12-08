import copy
from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from .models import Reminder,Report,Delivery

def has_menu_access(user, code):
    # Menu grants are a separate permission type from API actions.
    from apps.permissions.models import Permission
    from apps.permissions.services import check_user_permission, get_user_permission_codes

    if user.is_superuser:
        return check_user_permission(user, code)
    return code in get_user_permission_codes(user, Permission.PermissionType.MENU)


def report_payload(payload,country_codes):
    from apps.sales_management.inventory_age_turnover import _filtered
    p={'country_code':'','search':'','risk':'no_sales'}
    rows=[copy.deepcopy(r) for r in payload['rows'] if r.get('on_hand',0)>0 and (not country_codes or r['country_code'] in country_codes) and _filtered(r,p)]
    fields=('country_code','warehouse_id','warehouse_name','sku_id','sku_code','legacy_sku_code','product_name','on_hand','available','snapshot_at')
    rows=[{**{key:r.get(key) for key in fields},'turnover':{key:r.get('turnover',{}).get(key) for key in ('status','days','units','average_inventory','covered_days')}} for r in rows]
    return {'rows':rows,'sku_count':len({(r['country_code'],r['sku_id']) for r in rows}),
            'row_count':len(rows),'on_hand':sum(r['on_hand'] for r in rows),
            'as_of':payload.get('as_of'),'data_as_of':payload.get('data_as_of')}

def active_recipient(user,reminder):
    return bool(getattr(user,'is_authenticated',False)) and user.is_active and user.user_type=='internal' and user.tenant_id==reminder.tenant_id

def tenant_administrator(user,tenant_id):
    from apps.permissions.role_catalog import user_is_tenant_administrator
    return bool(getattr(user,'is_authenticated',False) and user.is_active and user.user_type=='internal' and user.tenant_id==tenant_id and (user.is_superuser or user_is_tenant_administrator(user)))

def may_read(user,report,manager=False):
    if not active_recipient(user,report.reminder):return False
    return tenant_administrator(user,report.reminder.tenant_id) or is_report_recipient(user,report)

def is_report_recipient(user,report):
    from .owner_routing import is_owner_report,owner_is_recipient
    if not active_recipient(user,report.reminder):return False
    if is_owner_report(report):return owner_is_recipient(user,report)
    return user.pk in report.recipient_ids and report.reminder.recipients.filter(pk=user.pk).exists()

def advance_schedule(setting,slot,now):
    interval=timedelta(hours=setting.interval_hours)
    setting.next_run_at=slot+interval*(max(0,(now-slot)//interval)+1)
    setting.next_retry_at=None
    setting.save(update_fields=['next_run_at','next_retry_at'])

@transaction.atomic
def prepare(reminder_id,now=None):
    from apps.sales_management import inventory_age_turnover as source
    now=now or timezone.now()
    setting=Reminder.objects.select_for_update().select_related('creator').get(pk=reminder_id)
    if not setting.enabled or setting.next_run_at>now or (setting.next_retry_at and setting.next_retry_at>now):return None
    setting.last_attempt_at=now
    slot=setting.next_run_at
    existing=Report.objects.filter(reminder=setting,scheduled_at=slot).first()
    if existing:
        advance_schedule(setting,slot,now)
        return existing
    if not active_recipient(setting.creator,setting) or not has_menu_access(setting.creator,source.MENU_PERMISSION) or not source.check_user_permission(setting.creator,'inventory.settings.manage') or not has_menu_access(setting.creator,'menu.inventory.settings.view'):
        setting.last_error='执行账号失效或无源报表权限';setting.next_retry_at=now+timedelta(minutes=5);setting.save(update_fields=['last_error','last_attempt_at','next_retry_at']);return None
    cache=source._get_report_cache()
    source._register_scope(cache,setting.creator)
    payload=cache.get(source._report_key(setting.tenant_id,setting.days,setting.creator))
    if not payload or source._is_stale(payload,max_age=7200):
        from apps.sales_management.inventory_age_schedule import refresh_inventory_age_snapshot
        transaction.on_commit(lambda:refresh_inventory_age_snapshot.apply_async(args=(setting.creator_id,setting.tenant_id,setting.days),queue='inventory-reports',expires=3300))
        setting.last_error='源报表尚未就绪或已过期，等待刷新';setting.next_retry_at=now+timedelta(minutes=5);setting.save(update_fields=['last_error','last_attempt_at','next_retry_at']);return None
    snapshot=report_payload(payload,setting.country_codes)
    if setting.recipient_mode=='spu_owners':
        from .owner_routing import prepare_owner_snapshot
        users,snapshot,projection=prepare_owner_snapshot(setting,snapshot,payload)
    else:
        users=[u for u in setting.recipients.all() if active_recipient(u,setting)]
        projection=None
        if not users:
            setting.last_error='没有有效接收人';setting.next_retry_at=now+timedelta(minutes=5);setting.save(update_fields=['last_error','last_attempt_at','next_retry_at']);return None
    import json
    from django.core.serializers.json import DjangoJSONEncoder
    snapshot.update(name=setting.name,days=setting.days,country_codes=setting.country_codes)
    frozen=json.loads(json.dumps(snapshot,cls=DjangoJSONEncoder))
    report=Report.objects.create(reminder=setting,scheduled_at=slot,payload=frozen,recipient_ids=[u.pk for u in users],spu_projection=projection)
    for user in users:
        for channel,enabled in [('internal',setting.internal_enabled),('feishu',setting.feishu_enabled)]:
            if enabled:Delivery.objects.create(report=report,recipient=user,channel=channel)
    advance_schedule(setting,slot,now)
    setting.last_error='';setting.next_retry_at=None;setting.save(update_fields=['next_run_at','last_error','last_attempt_at','next_retry_at'])
    return report

@transaction.atomic
def _deliver_locked(delivery_id,feishu_adapter=None):
    from apps.issue_tracking.models import Issue,Event,Notification
    item=Delivery.objects.select_for_update().select_related('report__reminder__creator','recipient').get(pk=delivery_id)
    if item.state!='pending':return item.state
    now=timezone.now()
    if item.channel=='feishu':
        if item.attempts>=3 or (item.first_attempt_at and now-item.first_attempt_at>=timedelta(minutes=45)):
            item.state='failed';item.save(update_fields=['state']);return 'failed'
        if not item.first_attempt_at:item.first_attempt_at=now
        item.attempts+=1;item.save(update_fields=['attempts','first_attempt_at'])
    report=item.report;setting=report.reminder;user=item.recipient
    from apps.permissions.services import check_user_permission
    if not setting.enabled or not getattr(setting,item.channel+'_enabled',False) or not active_recipient(setting.creator,setting) or not has_menu_access(setting.creator,'menu.inventory.settings.view') or not check_user_permission(setting.creator,'inventory.settings.manage') or not has_menu_access(setting.creator,'menu.sales_management.inventory_age_turnover.view') or not is_report_recipient(user,report):item.state='cancelled';item.save(update_fields=['state']);return 'cancelled'
    from .owner_routing import is_owner_report,project_report
    if is_owner_report(report):report=project_report(report,user,administrator=False)
    link='/inventory/reminder-reports/'+str(report.pk)
    title='有库存无销售SKU：'+str(report.payload['sku_count'])+'个'
    if item.channel=='internal':
        profile=getattr(user,'internal_profile',None)
        department_id=profile.department_id if profile and profile.tenant_id==setting.tenant_id else None
        from apps.tenants.models import Department
        if not department_id or not Department.objects.filter(pk=department_id,tenant_id=setting.tenant_id,status='active').exists():
            # Internal delivery has no retry budget. Mark a terminal failure so
            # each scheduled slot does not enqueue another permanently failing row.
            item.state='failed';item.error='接收人未配置有效的同租户部门';item.save(update_fields=['state','error']);return 'failed'
        description='库存数量：'+str(report.payload['on_hand'])+'。查看报表：'+link
        if is_owner_report(report):
            title='有库存无销售待办';description='请查看本人负责范围内的库存报表并反馈处理进度：'+link
        issue=Issue.objects.create(tenant_id=setting.tenant_id,creator=setting.creator,assignee=user,department_id=department_id,title=title,description=description,due_at=timezone.now()+timedelta(hours=setting.interval_hours),page_path=link,menu_key='inventory.reminder.report',record_type='inventory_reminder_report',record_id=str(report.pk))
        Event.objects.create(issue=issue,actor=setting.creator,action='create',content='库存自动提醒')
        Notification.objects.create(issue=issue,recipient=user,action='assigned')
        item.issue=issue
    else:
        if feishu_adapter is None:raise ValueError('飞书投递适配器尚未配置')
        # The Feishu adapter reads the report through Delivery.report. Point it
        # at the already-authorized projection so its summary cannot disclose
        # another owner's country or stock totals.
        if is_owner_report(report):item.report=report
        try:feishu_adapter(item,title,link)
        except Exception:
            item.state='failed' if item.attempts>=3 else 'pending'
            item.next_attempt_at=now+timedelta(minutes=5);item.error='飞书投递失败，等待重试' if item.state=='pending' else '飞书投递失败，已停止重试'
            item.save(update_fields=['state','next_attempt_at','error']);return item.state
    item.state='sent';item.error='';item.sent_at=timezone.now();item.save(update_fields=['state','error','issue','sent_at']);Reminder.objects.filter(pk=setting.pk).update(last_sent_at=item.sent_at);return 'sent'


def deliver(delivery_id,feishu_adapter=None):
    # Persist the provider deduplication window before any external request.
    # A worker killed after sending but before committing must not reset it.
    item=Delivery.objects.select_related('recipient').get(pk=delivery_id)
    if item.channel=='feishu' and item.state=='pending' and feishu_adapter is not None:
        from .feishu_adapter import resolve_target
        try:
            _,_,digest=resolve_target(item)
        except Exception:
            digest=None
        if digest:
            Delivery.objects.filter(pk=delivery_id,provider_target_digest='').update(provider_target_digest=digest)
    Delivery.objects.filter(pk=delivery_id,channel='feishu',state='pending',first_attempt_at__isnull=True).update(first_attempt_at=timezone.now())
    return _deliver_locked(delivery_id,feishu_adapter=feishu_adapter)
