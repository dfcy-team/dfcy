from .inventory_age_chart import chart_data, row_values, BUCKETS
"""Permission-scoped, read-only age estimates and country quantity turnover."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import uuid
from datetime import datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import csv
import io
import threading
import time
from copy import deepcopy

from django.core.cache import cache as default_cache
from django.core.cache.backends.redis import RedisCache
from django.conf import settings
from django.apps import apps
from django.db import connections, close_old_connections
from django.db.models import Sum
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import BasePermission

from apps.commerce.inventory_sales import sales_windows
from apps.commerce.models import InventorySnapshot
from apps.integrations.models import SyncRun
from apps.masterdata.models import CountrySiteMaster, StoreMaster
from apps.permissions.services import check_user_permission as check_action_permission, get_user_permission_codes
from apps.supply_chain.models import InternalStockReceiptLine, InboundOrder, DocumentNumberRule
from .inventory_age_math import estimate_age, turnover_metrics, forecast_metrics, apply_warning_thresholds
from .inventory_age_dates import receipt_age_time
from .inventory_batches import published_inventory_filter
from .inventory_report_permissions import has_age_report_access

MENU_PERMISSION = 'menu.sales_management.inventory_age_turnover.view'


def check_user_permission(actor, code):
    # This read-only report is explicitly authorized by its menu grant. Do not
    # change the global action-permission evaluator or grant any new roles.
    if code != MENU_PERMISSION:
        return check_action_permission(actor, code)
    return has_age_report_access(actor)


class ReportMenuPermission(BasePermission):
    def has_permission(self, request, view):
        user=request.user
        return bool(user and user.is_authenticated and user.is_active and user.tenant_id and user.user_type=='internal' and check_user_permission(user,MENU_PERMISSION))


NOTICE = ('库龄按先进先出假设估算，不代表真实批次追踪。2026年12月前按入库单编号生成规则中的日期，12月起按确认收货日期；无法可靠解析的历史日期计为未知，不使用系统创建时间。'
          '历史周转使用已履约有效订单的创建日销量，减去申请日在窗口内的已完成退货数量。两项日均销量均按已有销售与退货记录计算，不因采集覆盖、未映射或组合核验提示而置空；无对应记录按0，净退货保留负值，不补估未采集销量。'
          '预计可售使用7/15/30天有效净销量加权（50%/30%/20%），不随历史窗口切换。'
          '历史库存仅采用当天完成的完整批次，缺日或缺SKU不补零。国家指标不按仓库相加。')


class ReportQuery(serializers.Serializer):
    country_code = serializers.CharField(max_length=8, required=False, allow_blank=True, default='')
    warehouse_id = serializers.IntegerField(min_value=1, required=False)
    search = serializers.CharField(max_length=160, allow_blank=True, default='')
    spu_search = serializers.CharField(max_length=160, allow_blank=True, default='')
    days = serializers.IntegerField(min_value=1, max_value=36500, default=30)
    risk = serializers.ChoiceField(choices=['all', 'slow_old', 'no_sales', 'unknown'], default='all')
    age_min = serializers.IntegerField(min_value=0, required=False)
    age_max = serializers.IntegerField(min_value=0, required=False)
    turnover_min = serializers.IntegerField(min_value=0, required=False)
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.ChoiceField(choices=[20, 50, 100], default=20)
    sort = serializers.ChoiceField(choices=['spu_code', 'sku_code', 'on_hand', 'available', 'average_days', 'oldest_days', 'over180_units', 'unknown_units', 'turnover_days', 'forecast_days'], default='sku_code')
    direction = serializers.ChoiceField(choices=['asc', 'desc'], default='asc')
    export = serializers.ChoiceField(choices=['', 'csv'], default='')
    drilldown_metric = serializers.ChoiceField(choices=['','on_hand','over180_units','slow_units','unknown_units'],default='')
    visible_columns = serializers.CharField(required=False,allow_blank=True,max_length=400,default='')
    age_bucket = serializers.ChoiceField(choices=['',*[b[0] for b in BUCKETS]],default='')
    expected_config_signature = serializers.CharField(required=False,allow_blank=True,max_length=96,default='')
    expected_generated_at = serializers.CharField(required=False,allow_blank=True,max_length=64,default='')

    def validate(self, attrs):
        if attrs.get('age_min', 0) > attrs.get('age_max', 10**9):
            raise serializers.ValidationError('库龄下限不能超过上限。')
        if attrs.get('age_bucket') and attrs.get('drilldown_metric'):raise serializers.ValidationError('请选择一个明细维度。')
        selected=attrs.get('visible_columns','')
        allowed={'identity','warehouse','on_hand','available','stock_cost','purchase_transit_qty','purchase_production_qty','average_days','oldest_days','over180_units','unknown_units','turnover','forecast','status'}
        if selected and (len(selected.split(','))!=len(set(selected.split(','))) or not set(selected.split(',')).issubset(allowed)):
            raise serializers.ValidationError('无效的显示字段。')
        attrs['country_code'] = attrs['country_code'].upper()
        return attrs


def _excluded(sku):
    # Explicit product metadata plus the audited historical virtual/empty-package aliases.
    old = (sku.get('internal_sku__legacy_sku_code') or '').strip().casefold()
    name = (sku.get('internal_sku__product_name') or '').strip()
    return (sku.get('internal_sku__inventory_type') == 'virtual' or
            old in {'xuni01', 'xuni001', 'xuni02', 'daifa001', 'daifa005', 'daifa009'} or
            name in {'虚拟', '虚拟sku', '空包'})


def _zone(country):
    try:
        return ZoneInfo(country.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return None


def _receipt_batches(actor, stocks):
    result = defaultdict(list)
    warehouses = {r['warehouse_id'] for r in stocks}
    sku_ids = {r['sku_id'] for r in stocks if r['sku_id']}
    rule=DocumentNumberRule.objects.filter(tenant_id=actor.tenant_id,kind='inbound_order').values(
        'enabled','include_country','country_prefixes','prefix','date_format','separator','sequence_width','version').first()
    headers={o.pk:o for o in InboundOrder.objects.filter(
        tenant_id=actor.tenant_id,status='confirmed',batch__tenant_id=actor.tenant_id,
        batch__status='active',warehouse_id__in=warehouses,
    ).select_related('batch').only('id','number','warehouse_id','confirmed_at',
        'batch__country_code_snapshot','batch__arrived_warehouse_at')}
    dates={pk:receipt_age_time(number=o.number,rule=rule,country_code=o.batch.country_code_snapshot,
        confirmed_at=o.confirmed_at,arrived_at=o.batch.arrived_warehouse_at,
        business_timezone=getattr(settings,'SUPPLY_CHAIN_TIME_ZONE','Asia/Shanghai')) for pk,o in headers.items()}
    invalid_dates={}
    lines=InternalStockReceiptLine.objects.filter(
        tenant_id=actor.tenant_id,sku__tenant_id=actor.tenant_id,
        receipt__tenant_id=actor.tenant_id,receipt__warehouse__tenant_id=actor.tenant_id,
        receipt__warehouse_id__in=warehouses,receipt__inbound_id__in=headers,
        sku_id__in=sku_ids,received_quantity__gt=0,
    ).order_by().values('receipt__inbound_id','receipt__warehouse_id','sku_id').annotate(received_units=Sum('received_quantity'))
    for line in lines.iterator(chunk_size=2000):
        inbound=headers[line['receipt__inbound_id']]
        warehouse=line['receipt__warehouse_id']
        if inbound.warehouse_id!=warehouse:continue
        policy=dates[inbound.pk];value=policy['value']
        if policy['issue']:invalid_dates[inbound.pk]=policy['issue']
        result[(warehouse,line['sku_id'])].append({
            'inbound_id':inbound.pk,'inbound_number':inbound.number,
            'inbound_date':str(value)[:10] if value else None,
            'date_source':policy['date_source'],
            'received_units':line['received_units'],'inbound_at':value,
        })
    return result, [{'code':code,'count':sum(issue==code for issue in invalid_dates.values())} for code in sorted(set(invalid_dates.values()))]


def _complete_runs(tenant_id, lower, upper):
    w = 'sync_job__warehouse_authorization__warehouse'
    return SyncRun.objects.filter(
        tenant_id=tenant_id, status='success', failed_count=0, finished_at__gte=lower, finished_at__lt=upper,
        sync_job__resource_type='inventory_snapshot', sync_job__tenant_id=tenant_id,
        sync_job__integration_config__tenant_id=tenant_id, sync_job__integration_config__platform='jifeng_wms',
        sync_job__warehouse_authorization__tenant_id=tenant_id, **{w+'__tenant_id': tenant_id},
        masked_log__decision_source__started_from_initial_cursor=True,
        masked_log__decision_source__ended_without_cursor=True,
        masked_log__decision_source__all_records_valid=True,
    ).values('id', 'finished_at', w+'_id', w+'__country_code')


def _daily_inventory(actor, countries, current, days, now):
    """One run per local warehouse/day, then country totals with explicit presence checks."""
    expected = defaultdict(set)
    for row in current:
        if row['sku_id']:
            expected[(row['country_code'], row['sku_id'])].add(row['warehouse_id'])
    country_warehouses=defaultdict(set)
    for row in current:country_warehouses[row['country_code']].add(row['warehouse_id'])
    selected = {}
    boundaries = {}
    for code, country in countries.items():
        zone = _zone(country)
        if zone:
            end = now.astimezone(zone).date() - timedelta(days=1)
            boundaries[code] = (end - timedelta(days=days-1), end)
    for run in _complete_runs(actor.tenant_id, now-timedelta(days=days+2), now):
        code = run['sync_job__warehouse_authorization__warehouse__country_code'].upper()
        if code not in boundaries:
            continue
        day = run['finished_at'].astimezone(_zone(countries[code])).date()
        if not boundaries[code][0] <= day <= boundaries[code][1]:
            continue
        key = (code, run['sync_job__warehouse_authorization__warehouse_id'], day)
        if key not in selected or (run['finished_at'],run['id']) > (selected[key]['finished_at'],selected[key]['id']):
            selected[key] = run
    for code,warehouse,_ in selected:country_warehouses[code].add(warehouse)
    for key in expected:expected[key]=country_warehouses[key[0]]
    by_run = {v['id']: (c,w,d) for (c,w,d),v in selected.items()}
    observations = defaultdict(dict)
    if by_run:
        scoped = InventorySnapshot.objects.filter(tenant_id=actor.tenant_id, source_run_id__in=list(by_run), internal_sku_id__in={k[1] for k in expected})
        last_identity=None
        for item in scoped.order_by('source_run_id','warehouse_id','source_sku','-snapshot_at_utc','-id').values('source_run_id','warehouse_id','internal_sku_id','source_sku','on_hand_qty').iterator(chunk_size=4000):
            identity=(item['source_run_id'],item['warehouse_id'],item['source_sku'])
            if identity==last_identity:continue
            last_identity=identity
            code,warehouse,day=by_run[item['source_run_id']]
            if item['warehouse_id']==warehouse:
                group=observations[(code,item['internal_sku_id'],day)]
                group[warehouse]=group.get(warehouse,0)+item['on_hand_qty']

    totals = {}
    for (code,sku), warehouses in expected.items():
        values = []
        if code in boundaries:
            start,end = boundaries[code]
            for offset in range(days):
                observed = observations.get((code,sku,start+timedelta(days=offset)),{})
                if warehouses.issubset(observed):
                    values.append(sum(observed[w] for w in warehouses))
        totals[(code,sku)] = {'average': sum(values)/days if len(values)==days else None,'covered_days':len(values)}
    return totals


def _known_net_sales(value, sku):
    """Use recorded, mapped units; collection-quality flags do not suppress sales."""
    return value.get('units_by_sku',{}).get(sku,0)-value.get('refund_units',{}).get(sku,0)


def _build(actor, days):
    now = timezone.now()
    base = InventorySnapshot.objects.filter(tenant_id=actor.tenant_id).filter(published_inventory_filter(actor.tenant_id,as_of=now))
    scoped = base
    fields = ['warehouse_id','warehouse__name','site_code','internal_sku_id','source_sku','id',
              'internal_sku__sku_code','internal_sku__legacy_sku_code','internal_sku__product_name',
              'internal_sku__image_url','internal_sku__inventory_type','on_hand_qty','available_qty','snapshot_at_utc']
    grouped = {};excluded = {}
    seen_sources=set()
    from .inventory_age_public_source import current_rows
    public_rows,public_source=current_rows(actor,now)
    source_rows=public_rows if public_rows is not None else scoped.order_by('-snapshot_at_utc','-id').values(*fields).iterator(chunk_size=2000)
    for raw in source_rows:
        source_identity=(raw['warehouse_id'],raw['source_sku'])
        if source_identity in seen_sources:continue
        seen_sources.add(source_identity)
        code=raw['site_code'].upper();sku=raw['internal_sku_id']
        if _excluded(raw):
            key=(raw['warehouse_id'],sku);e=excluded.setdefault(key,{'warehouse_id':raw['warehouse_id'],'sku_id':sku,'country_code':code,'sku_code':raw['internal_sku__sku_code'],'legacy_sku_code':raw['internal_sku__legacy_sku_code'],'product_name':raw['internal_sku__product_name'],'units':0,'reason':'虚拟或空包商品'})
            e['units']+=raw['on_hand_qty'];continue
        key=(raw['warehouse_id'],sku if sku else 'unmapped:'+raw['source_sku'])
        row=grouped.setdefault(key,{'key':str(key),'sku_id':sku,'sku_code':raw['internal_sku__sku_code'] or raw['source_sku'],
            'legacy_sku_code':raw['internal_sku__legacy_sku_code'] or '', 'product_name':raw['internal_sku__product_name'] or 'SKU待匹配',
            'image_url':raw['internal_sku__image_url'] or '', 'country_code':code,'warehouse_id':raw['warehouse_id'],
            'warehouse_name':raw['warehouse__name'],'on_hand':0,'available':0,'available_unknown':False,'snapshot_at':raw['snapshot_at_utc']})
        row['on_hand']+=raw['on_hand_qty']
        if raw['available_qty'] is None:row['available_unknown']=True;row['available']=None
        elif not row['available_unknown']:row['available']+=raw['available_qty']
        row['snapshot_at']=min(row['snapshot_at'],raw['snapshot_at_utc'])
    current=list(grouped.values());codes={r['country_code'] for r in current}
    countries={c.country_code.upper():c for c in CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id).order_by('-pk') if c.country_code.upper() in codes}
    receipts,issues=_receipt_batches(actor,current)
    from .inventory_age_public_source import daily_inventory
    daily,history_source=daily_inventory(actor,countries,current,days,now,public_source)
    scope_restricted=bool(public_source.get('scope_restricted'))
    if daily is None and not scope_restricted:daily=_daily_inventory(actor,countries,current,days,now)
    partial_countries=set(public_source.get('partial_country_codes') or [])
    public_source['history']=history_source
    public_source['history_source']=history_source['source']
    sku_ids={r['sku_id'] for r in current if r['sku_id']}
    country_available=defaultdict(int);country_stale=defaultdict(bool);country_available_unknown=defaultdict(bool)
    country_warehouses=defaultdict(set);sku_warehouses=defaultdict(set)
    for row in current:
        country_warehouses[row['country_code']].add(row['warehouse_id'])
        sku_warehouses[(row['country_code'],row['sku_id'])].add(row['warehouse_id'])
    for row in current:
        key=(row['country_code'],row['sku_id'])
        if row['available'] is None:country_available_unknown[key]=True
        else:country_available[key]+=row['available']
        country_stale[key]|=now-row['snapshot_at']>timedelta(hours=48)
    metrics={}
    if scope_restricted:
        for row in current:
            key=(row['country_code'],row['sku_id'])
            metrics[key]=(turnover_metrics(None,None,days,0,False),forecast_metrics(None,{},False))
    for code,country in ({} if scope_restricted else countries).items():
        ids={r['sku_id'] for r in current if r['country_code']==code and r['sku_id']}
        if code in partial_countries:
            for sku in ids:metrics[(code,sku)]=(turnover_metrics(None,None,days,0,False),forecast_metrics(None,{},False))
            continue
        zone=_zone(country)
        if not ids or not zone:continue
        end=now.astimezone(zone).date()-timedelta(days=1)
        observed=sales_windows(actor,country,ids,tuple(sorted({7,15,30,days})),end_date=end,tenant_scope_permission=MENU_PERMISSION,include_fulfilled=True)
        source=observed[days]
        historic={days:{**source,'units_by_sku':source.get('fulfilled_units_by_sku',{}),'bundle_sales_by_sku':source.get('fulfilled_bundle_sales_by_sku',{}),'unmapped':source.get('unmapped_fulfilled',True),'bundle_composition_unverified':source.get('fulfilled_bundle_composition_unverified',True)}}
        stores={s.pk for s in StoreMaster.objects.filter(tenant_id=actor.tenant_id,country_code__iexact=code,status='active')}
        for sku in ids:
            key=(code,sku);h=historic[days];inventory=daily.get(key,{'average':None,'covered_days':0})
            authorized={s['id'] for s in h['stores']}==stores
            all_stock=sku_warehouses[key]==country_warehouses[code]
            windows={str(n):_known_net_sales(observed[n],sku) for n in (7,15,30)}
            historical_safe=authorized
            net=_known_net_sales(h,sku)
            turn=turnover_metrics(inventory['average'],net,days,inventory['covered_days'],sales_complete=historical_safe)
            forecast=forecast_metrics(None if country_stale[key] or country_available_unknown[key] else country_available[key],windows,complete=authorized and all_stock and not country_stale[key] and not country_available_unknown[key])
            turn['issues']=[];forecast['issues']=[]
            if inventory['covered_days']!=days:turn['issues'].append(f"历史完整库存仅覆盖{inventory['covered_days']}/{days}天")
            if not all_stock:forecast['issues'].append('当前国家仓库SKU覆盖不完整')
            if country_stale[key]:forecast['issues'].append('库存快照超过48小时')
            metrics[key]=(turn,forecast)
    for row in current:
        if row['on_hand']<=0:continue
        code=row['country_code'];zone=_zone(countries[code]) if code in countries else None
        as_of=now.astimezone(zone).date() if zone else now.date()
        batches=[]
        for batch in receipts[(row['warehouse_id'],row['sku_id'])]:
            if not batch.get('inbound_at'):continue
            received=datetime.fromisoformat(batch['inbound_at'])
            if received.tzinfo is None:received=received.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
            if received<=row['snapshot_at']:batches.append(batch)
        row['age']=estimate_age(row['on_hand'],batches,as_of)
        row['age']['as_of_date']=as_of.isoformat()
        row['age']['stock_stale']=now-row['snapshot_at']>timedelta(hours=48)
        row['turnover'],row['forecast']=metrics.get((code,row['sku_id']),(
            turnover_metrics(None,None,days,0,False),forecast_metrics(None,{},False)))
        row['snapshot_at']=row['snapshot_at'].isoformat()
    if not scope_restricted:
        from .inventory_age_supply import enrich_inventory
        enrich_inventory(actor,[row for row in current if row['country_code'] not in partial_countries],now)
    return {'inventory_source':public_source,'rows':[r for r in current if r['on_hand']>0], 'excluded':list(excluded.values()), 'issues':issues,
            'as_of':now.isoformat(),
            'data_as_of':min((r['snapshot_at'] for r in current if r['on_hand']>0),default=None),
            'notice':NOTICE.replace('历史库存仅采用当天完成的完整批次','历史库存采用当地日截止前最近的已发布仓库批次') if history_source['source']=='published_inventory_batches' else NOTICE,'scope':{'age':'warehouse','turnover':'unavailable_for_scoped_grant' if scope_restricted else 'country'},
            'options':{'countries':[{'code':c,'name':countries[c].name} for c in sorted(countries)],
                       'warehouses':list({r['warehouse_id']:{'id':r['warehouse_id'],'name':r['warehouse_name'],'country_code':r['country_code']} for r in current}.values())}}


def _sort_value(row,field):
    if field == 'spu_code': return row.get('spu_code') or row.get('legacy_spu_code')
    if field in {'average_days','oldest_days','over180_units','unknown_units'}:return row['age'].get(field)
    if field=='turnover_days':return row['turnover']['days']
    if field=='forecast_days':return row['forecast']['days']
    return row.get(field)


def _warning_config(tenant_id):
    installed=apps.is_installed('apps.inventory_notifications')
    values={'age_warning_days':180,'turnover_warning_days':90}
    if installed:
        model=apps.get_model('inventory_notifications','GeneralSetting')
        record=model.objects.filter(tenant_id=tenant_id).values(*values).first()
        if record:values.update(record)
    for value in values.values():
        if isinstance(value,bool) or not isinstance(value,int) or not 1<=value<=36500:
            raise ValueError('invalid inventory warning configuration')
    return {**values,'signature':f"age:{values['age_warning_days']}:turnover:{values['turnover_warning_days']}",
            'source':'inventory_settings' if installed else 'default_settings_app_not_installed'}


def _filtered(row,p):
    if p['country_code'] and row['country_code']!=p['country_code']:return False
    if p.get('warehouse_id') and row['warehouse_id']!=p['warehouse_id']:return False
    search=p['search'].casefold()
    if search and not any(search in str(row.get(k) or '').casefold() for k in ['spu_code','legacy_spu_code','sku_code','legacy_sku_code','product_name']):return False
    spu_search=p.get('spu_search','').casefold()
    if spu_search and not any(spu_search in str(row.get(k) or '').casefold() for k in ['spu_code','legacy_spu_code']):return False
    age=row['age'];turn=row['turnover']
    if p['risk']=='unknown' and not age['unknown_units']:return False
    if p['risk']=='no_sales' and turn['status']!='no_sales':return False
    if p['risk']=='slow_old' and not ((age['oldest_days'] or 0)>row.get('warning_thresholds',{}).get('age_warning_days',180) and (turn['days'] or 0)>row.get('warning_thresholds',{}).get('turnover_warning_days',90)):return False
    for name,field,op in [('age_min',age['average_days'],'min'),('age_max',age['average_days'],'max'),('turnover_min',turn['days'],'min')]:
        if name in p and (field is None or (field<p[name] if op=='min' else field>p[name])):return False
    return True


def _safe_csv(value):
    if value is None:return ''
    text=str(value)
    return "'"+text if text[:1] in {'=','+','-','@','\t','\r'} else text


def _metric_units(row,metric):
    if metric=='on_hand':return row['on_hand']
    if metric=='over180_units':return row['age']['over180_units']
    if metric=='unknown_units':return row['age']['unknown_units']
    if metric=='slow_units':
        return row['on_hand'] if row['turnover']['status'] in {'available','no_sales'} and (row['turnover']['days'] or 0)>row.get('warning_thresholds',{}).get('turnover_warning_days',90) else 0
    return 0


def _export(rows,metric='',config=None,visible_columns='',age_bucket=''):
    config=config or {'age_warning_days':180,'turnover_warning_days':90}
    output=io.StringIO();output.write('\ufeff');writer=csv.writer(output)
    columns=['国家','仓库','商品','内部SKU','旧SKU','在手库存','可售库存','平均库龄_估算','最长库龄_估算',f"超{config['age_warning_days']}天数量",'库龄未知数量','历史周转天数_国家','周转状态','预计可售天数_国家','可售状态','库存快照时间']
    columns[7:7]=['货值成本','货值币种','采购在途中数量','采购生产中数量（国家）']
    groups={'identity':[2,3,4],'warehouse':[0,1],'on_hand':[5],'available':[6],'stock_cost':[7,8],'purchase_transit_qty':[9],'purchase_production_qty':[10],'average_days':[11],'oldest_days':[12],'over180_units':[13],'unknown_units':[14],'turnover':[15],'forecast':[17],'status':[16,18]}
    selected=visible_columns.split(',') if visible_columns else None
    indices=[i for key in (selected or []) for i in groups.get(key,[])] if selected is not None else list(range(len(columns)))
    columns=[columns[i] for i in indices]
    writer.writerow((['库龄区间','区间数量','区间人民币货值'] if age_bucket else [])+(['穿透指标','本项数量'] if metric else [])+columns)
    for row in rows:
        values=[row['country_code'],row['warehouse_name'],row['product_name'],row['sku_code'],row['legacy_sku_code'],row['on_hand'],row['available'],row.get('stock_cost',{}).get('amount'),row.get('stock_cost',{}).get('currency'),row.get('purchase_transit_qty'),(str(row['purchase_production_qty'])+'（国家）') if row.get('purchase_production_qty') is not None else None,row['age']['average_days'],row['age']['oldest_days'],row['age']['over180_units'],row['age']['unknown_units'],row['turnover']['days'],row['turnover']['status'],row['forecast']['days'],row['forecast']['status'],row['snapshot_at']]
        values=[values[i] for i in indices]
        if metric:values=[{'on_hand':'实物库存','over180_units':f"库龄超{config['age_warning_days']}天",'slow_units':f"周转超{config['turnover_warning_days']}天",'unknown_units':'库龄未知'}[metric],_metric_units(row,metric)]+values
        if age_bucket:values=[next(b[1] for b in BUCKETS if b[0]==age_bucket),row['contribution_units'],row['contribution_value_rmb']]+values
        writer.writerow([_safe_csv(x) for x in values])
    response=HttpResponse(output.getvalue(),content_type='text/csv; charset=utf-8');response['Content-Disposition']='attachment; filename="inventory-age-turnover.csv"';return response


_shared_report_cache = None
_LEASE_TTL = 60
_LEASE_RENEW_SECONDS = 15
_LEASE_MAX_SECONDS = 240
_FRESH_SECONDS = 3600
_LEASE_RENEW_SCRIPT = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"
_LEASE_DELETE_SCRIPT = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
_LEASE_PUBLISH_SCRIPT = "if redis.call('get', KEYS[1]) == ARGV[1] then redis.call('set', KEYS[2], ARGV[2]); redis.call('del', KEYS[3]); return 1 else return 0 end"
_LEASE_ERROR_SCRIPT = "if redis.call('get', KEYS[1]) == ARGV[1] then redis.call('set', KEYS[2], ARGV[2]); return 1 else return 0 end"
_LEASE_FALLBACK_LOCK = threading.RLock()


def _get_report_cache():
    global _shared_report_cache
    if not getattr(settings,'INVENTORY_AGE_ASYNC_BUILD',True):return default_cache
    # Gunicorn workers must share pending state and completed results. Reuse the
    # already configured Redis broker, in a dedicated cache key namespace.
    if _shared_report_cache is None:
        broker=getattr(settings,'CELERY_BROKER_URL','')
        if not isinstance(broker,str) or not broker.startswith(('redis://','rediss://')):
            raise RuntimeError('shared_report_cache_required')
        _shared_report_cache=RedisCache(broker,{'TIMEOUT':120,'KEY_PREFIX':'inventory-age-turnover',
            'OPTIONS':{'socket_connect_timeout':0.35,'socket_timeout':0.35}})
    return _shared_report_cache


def _lease_publish(cache, lock_key, result_key, error_key, token, payload):
    if isinstance(cache,RedisCache):
        client=cache._cache.get_client(lock_key,write=True)
        return bool(client.eval(_LEASE_PUBLISH_SCRIPT,3,cache.make_key(lock_key),cache.make_key(result_key),cache.make_key(error_key),cache._cache._serializer.dumps(token),cache._cache._serializer.dumps(payload)))
    with _LEASE_FALLBACK_LOCK:
        if cache.get(lock_key)!=token:return False
        cache.set(result_key,payload,timeout=None);cache.delete(error_key);return True


def _lease_error(cache, lock_key, error_key, token, payload):
    if isinstance(cache,RedisCache):
        client=cache._cache.get_client(lock_key,write=True)
        encoded=cache._cache._serializer.dumps(payload)
        return bool(client.eval(_LEASE_ERROR_SCRIPT,2,cache.make_key(lock_key),cache.make_key(error_key),cache._cache._serializer.dumps(token),encoded))
    with _LEASE_FALLBACK_LOCK:
        if cache.get(lock_key)!=token:return False
        cache.set(error_key,payload,timeout=None);return True


def _lease_delete(cache, lock_key, token):
    if isinstance(cache,RedisCache):
        client=cache._cache.get_client(lock_key,write=True)
        return bool(client.eval(_LEASE_DELETE_SCRIPT,1,cache.make_key(lock_key),cache._cache._serializer.dumps(token)))
    with _LEASE_FALLBACK_LOCK:
        if cache.get(lock_key)!=token:return False
        cache.delete(lock_key);return True


def _lease_renew(cache, lock_key, token):
    if isinstance(cache,RedisCache):
        client=cache._cache.get_client(lock_key,write=True)
        return bool(client.eval(_LEASE_RENEW_SCRIPT,1,cache.make_key(lock_key),cache._cache._serializer.dumps(token),_LEASE_TTL))
    with _LEASE_FALLBACK_LOCK:
        if cache.get(lock_key)!=token:return False
        cache.touch(lock_key,_LEASE_TTL);return True


_REPORT_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='inventory-age')
_REPORT_SLOTS = threading.BoundedSemaphore(2)


def _pending_response():
    return Response({'success':True,'code':'REPORT_BUILDING','message':'报表首次计算中，页面会自动更新。',
                     'data':{'pending':True,'retry_after':3}},status=202,headers={'Retry-After':'3'})


def _build_in_background(user_id, tenant_id, days, key, token):
    cache=_get_report_cache()
    close_old_connections()
    lock_key=key+':building'
    stop=threading.Event();lease_lost=threading.Event()
    deadline=time.monotonic()+_LEASE_MAX_SECONDS
    def renew_lease():
        while not stop.wait(_LEASE_RENEW_SECONDS):
            try:
                if time.monotonic()>=deadline or not _lease_renew(cache,lock_key,token):
                    lease_lost.set();return
            except Exception:
                lease_lost.set();return
    heartbeat=threading.Thread(target=renew_lease,name='inventory-age-lease',daemon=True)
    try:
        if not _lease_renew(cache,lock_key,token):
            connections.close_all();return
        heartbeat.start()
    except Exception:
        connections.close_all();return
    db=connections['default'];original_db_settings=db.settings_dict
    scoped_db_settings=deepcopy(original_db_settings)
    if 'mysql' in scoped_db_settings.get('ENGINE','').lower():
        scoped_db_settings.setdefault('OPTIONS',{}).update(connect_timeout=5,read_timeout=35,write_timeout=5)
    db.settings_dict=scoped_db_settings
    try:
        actor=apps.get_model('accounts','CustomUser').objects.get(pk=user_id,tenant_id=tenant_id,is_active=True,user_type='internal')
        if not check_user_permission(actor,MENU_PERMISSION):raise ValueError('report_permission_revoked')
        def check_deadline(execute,sql,params,many,context):
            if time.monotonic()>=deadline:raise TimeoutError('inventory_age_report_deadline')
            return execute(sql,params,many,context)
        with db.execute_wrapper(check_deadline):payload=_build(actor,days)
        payload={**payload,'generated_at':timezone.now().isoformat()}
        if _report_key(tenant_id,days,actor)!=key:raise ValueError('report_inventory_generation_changed')
        if not lease_lost.is_set():_lease_publish(cache,lock_key,key,key+':error',token,payload)
    except Exception as exc:
        # Never return SQL, connection settings or business rows in build errors.
        try:
            if not lease_lost.is_set():_lease_error(cache,lock_key,key+':error',token,{'type':type(exc).__name__,'at':timezone.now().isoformat()})
        except Exception:pass
    finally:
        try:
            _lease_delete(cache,lock_key,token)
        except Exception:pass
        stop.set();heartbeat.join(timeout=1)
        try:connections.close_all()
        finally:db.settings_dict=original_db_settings


def _start_build(actor, days, key, token):
    if not _REPORT_SLOTS.acquire(blocking=False):raise RuntimeError('report_build_slots_full')
    try:
        future=_REPORT_EXECUTOR.submit(_build_in_background,actor.pk,actor.tenant_id,days,key,token)
    except Exception:
        _REPORT_SLOTS.release();raise
    future.add_done_callback(lambda _: _REPORT_SLOTS.release())


def _report_key(tenant_id, days, actor=None):
    from .inventory_age_cache_reading import _report_key as shared_report_key
    return shared_report_key(tenant_id, days, actor)


def _is_stale(payload, max_age=_FRESH_SECONDS):
    try:
        completed=parse_datetime(payload.get('generated_at',''))
        return completed is None or timezone.now()-completed>=timedelta(seconds=max_age)
    except (ValueError,TypeError):return True


def _register_scope(cache, actor):
    cache.set(f'age-turnover:active-v3:{actor.tenant_id}:{actor.pk}',
              {'tenant_id':actor.tenant_id,'actor_id':actor.pk},timeout=7*24*3600)


def _active_scopes(cache, tenant_id=None):
    if not isinstance(cache,RedisCache):raise RuntimeError('shared_report_cache_required')
    client=cache._cache.get_client(write=True)
    pattern=f'age-turnover:active-v3:{tenant_id}:*' if tenant_id else 'age-turnover:active-v3:*'
    for key in client.scan_iter(match=cache.make_key(pattern),count=50):
        raw=client.get(key)
        if raw:
            yield cache._cache._serializer.loads(raw)


def _refresh_status(cache, key, payload):
    stale=_is_stale(payload)
    error=cache.get(key+':error')
    running=bool(cache.get(key+':building'))
    return {'status':'refreshing' if running else 'failed' if error else 'stale' if stale else 'fresh',
            'stale':stale,'scheduled_every_minutes':60,'last_failed_at':error.get('at') if error else None}


def _retry_blocked(error):
    try:
        failed_at=parse_datetime(error.get('at','')) if error else None
        return failed_at is not None and timezone.now()-failed_at<timedelta(minutes=5)
    except (ValueError,TypeError):return False


class InventoryAgeTurnoverView(APIView):
    permission_classes=[ReportMenuPermission]
    read_permission_code=MENU_PERMISSION

    def get(self,request):
        try:cache=_get_report_cache()
        except Exception:return Response({'success':False,'code':'REPORT_CACHE_UNAVAILABLE','message':'报表共享缓存暂不可用，请稍后重试。','data':None},status=503)
        query=ReportQuery(data=request.query_params);query.is_valid(raise_exception=True);p=query.validated_data
        key=_report_key(request.user.tenant_id,p['days'],request.user)
        try:
            payload=cache.get(key)
            if getattr(settings,'INVENTORY_AGE_ASYNC_BUILD',True):_register_scope(cache,request.user)
        except Exception:
            return Response({'success':False,'code':'REPORT_CACHE_UNAVAILABLE','message':'报表共享缓存暂不可用，请稍后重试。','data':None},status=503)
        if payload is None or _is_stale(payload):
            token=uuid.uuid4().hex
            try:
                if _retry_blocked(cache.get(key+':error')):
                    if payload is None:return Response({'success':False,'code':'REPORT_FAILED','message':'报表计算未完成，请稍后重试。','data':None},status=503)
                    locked=False
                else:locked=cache.add(key+':building',token,timeout=_LEASE_TTL)
            except Exception:
                return Response({'success':False,'code':'REPORT_CACHE_UNAVAILABLE','message':'报表缓存暂不可用，请稍后重试。','data':None},status=503)
            if not locked and payload is None:return _pending_response()
            if locked and getattr(settings,'INVENTORY_AGE_ASYNC_BUILD',True):
                try:_start_build(request.user,p['days'],key,token)
                except Exception:
                    try:_lease_delete(cache,key+':building',token)
                    except Exception:pass
                    if payload is None:return Response({'success':False,'code':'REPORT_BUSY','message':'报表服务繁忙，请稍后重试。','data':None},status=503)
                if payload is None:return _pending_response()
            elif locked:
                try:
                    payload={**_build(request.user,p['days']),'generated_at':timezone.now().isoformat()}
                    cache.set(key,payload,timeout=None)
                finally:_lease_delete(cache,key+':building',token)
        if p['expected_generated_at'] and p['expected_generated_at']!=payload.get('generated_at'):
            return Response({'success':False,'code':'REPORT_SNAPSHOT_CHANGED','message':'报表已更新，请刷新后重新查看明细。','data':None},status=409)
        try:refresh=_refresh_status(cache,key,payload)
        except Exception:refresh={'status':'stale','stale':True,'scheduled_every_minutes':60}
        config=_warning_config(request.user.tenant_id)
        if p['expected_config_signature'] and p['expected_config_signature']!=config['signature']:
            return Response({'success':False,'code':'REPORT_SNAPSHOT_CHANGED','message':'库存设置已更新，请刷新主报表后重新查看明细。','data':None},status=409)
        # Hydrate both current and cached report rows from tenant-owned products.
        ProductSKU=apps.get_model('products','ProductSKU')
        spu_by_sku={item['id']:item for item in ProductSKU.objects.filter(
            tenant_id=request.user.tenant_id, spu__tenant_id=request.user.tenant_id,
            id__in={r.get('sku_id') for r in payload['rows'] if r.get('sku_id')}
        ).values('id','spu__spu_code','spu__legacy_spu_code')}
        projected=[]
        for original in payload['rows']:
            if 'batches' not in original['age'] and config['age_warning_days']==180:
                row=deepcopy(original);row['warning_thresholds']=config
            else:row=apply_warning_thresholds(original,config['age_warning_days'],config['turnover_warning_days'])
            spu=spu_by_sku.get(row.get('sku_id'),{})
            row['spu_code']=spu.get('spu__spu_code') or ''
            row['legacy_spu_code']=spu.get('spu__legacy_spu_code') or ''
            projected.append(row)
        rows=[r for r in projected if _filtered(r,p)]
        present=[r for r in rows if _sort_value(r,p['sort']) is not None];missing=[r for r in rows if _sort_value(r,p['sort']) is None]
        rows=sorted(present,key=lambda r:(_sort_value(r,p['sort']),r['key']),reverse=p['direction']=='desc')+missing
        excluded=[r for r in payload['excluded'] if (not p['country_code'] or r['country_code']==p['country_code']) and (not p.get('warehouse_id') or r['warehouse_id']==p['warehouse_id'])]
        summary={'on_hand':sum(r['on_hand'] for r in rows),'over180_units':sum(r['age']['over180_units'] for r in rows),
                 'slow_units':sum(_metric_units(r,'slow_units') for r in rows),
                 'unknown_units':sum(r['age']['unknown_units'] for r in rows),'excluded_units':sum(r['units'] for r in excluded),'excluded_skus':excluded}
        age_chart=chart_data(rows)
        if p['age_bucket']:
            bucket=p['age_bucket'];selected=[]
            for row in rows:
                units,values,_,_=row_values(row)
                if units[bucket]>0:selected.append({**row,'contribution_units':units[bucket],'contribution_value_rmb':str(values[bucket]) if values[bucket] is not None else None})
            rows=selected
        metric=p['drilldown_metric']
        if metric:
            contribution_rows=[r for r in rows if _metric_units(r,metric)>0]
            unevaluated=sum(r['turnover']['status'] not in {'available','no_sales'} for r in rows) if metric=='slow_units' else 0
            drilldown={'metric':metric,'total_units':sum(_metric_units(r,metric) for r in contribution_rows),
                       'matched_rows':len(contribution_rows),'unevaluated_rows':unevaluated}
            contribution_rows=[{**row,'contribution_units':_metric_units(row,metric)} for row in contribution_rows]
            rows=contribution_rows
        else:drilldown=({'metric':'age_bucket','total_units':sum(r['contribution_units'] for r in rows),'matched_rows':len(rows),'unevaluated_rows':0,'value_rmb':next(b['value_rmb'] for b in age_chart['buckets'] if b['key']==p['age_bucket'])} if p['age_bucket'] else None)
        if p['export']=='csv':return _export(rows,metric,config,p['visible_columns'],p['age_bucket'])
        start=(p['page']-1)*p['page_size']
        return Response({'success':True,'code':'OK','message':'success','data':{**{k:v for k,v in payload.items() if k not in {'rows','excluded'}},
            'rows':rows[start:start+p['page_size']],'summary':summary,'total':len(rows),'page':p['page'],'page_size':p['page_size'],'refresh':refresh,'drilldown':drilldown,'warning_config':config,'age_chart':age_chart}})
