"""Permission-scoped, read-only age estimates and country quantity turnover."""
from collections import defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import csv
import io

from django.core.cache import cache
from django.db.models import Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import BasePermission

from apps.commerce.inventory_sales import sales_windows
from apps.commerce.models import InventorySnapshot
from apps.integrations.models import SyncRun
from apps.masterdata.models import CountrySiteMaster, StoreMaster
from apps.permissions.services import check_user_permission
from apps.supply_chain.document_time import document_time
from apps.supply_chain.models import InternalStockReceiptLine
from .inventory_age_math import estimate_age, turnover_metrics, forecast_metrics
from .inventory_batches import published_inventory_filter

MENU_PERMISSION = 'menu.sales_management.inventory_age_turnover.view'


class ReportMenuPermission(BasePermission):
    def has_permission(self, request, view):
        user=request.user
        return bool(user and user.is_authenticated and user.is_active and user.tenant_id and user.user_type=='internal' and check_user_permission(user,MENU_PERMISSION))


NOTICE = ('库龄按已确认采购收货日期与先进先出假设估算，不代表真实批次追踪；确认日期不等于实际入库日。'
          '历史周转使用已履约有效订单的创建日销量，减去申请日在窗口内的已完成退货数量；组合退货未能归属时不出值。'
          '预计可售使用7/15/30天有效净销量加权（50%/30%/20%），不随历史窗口切换。'
          '历史库存仅采用当天完成的完整批次，缺日或缺SKU不补零。国家指标不按仓库相加。')


class ReportQuery(serializers.Serializer):
    country_code = serializers.CharField(max_length=8, required=False, allow_blank=True, default='')
    warehouse_id = serializers.IntegerField(min_value=1, required=False)
    search = serializers.CharField(max_length=160, allow_blank=True, default='')
    days = serializers.ChoiceField(choices=[30, 90], default=30)
    risk = serializers.ChoiceField(choices=['all', 'slow_old', 'no_sales', 'unknown'], default='all')
    age_min = serializers.IntegerField(min_value=0, required=False)
    age_max = serializers.IntegerField(min_value=0, required=False)
    turnover_min = serializers.IntegerField(min_value=0, required=False)
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.ChoiceField(choices=[20, 50, 100], default=20)
    sort = serializers.ChoiceField(choices=['sku_code', 'on_hand', 'available', 'average_days', 'oldest_days', 'over180_units', 'unknown_units', 'turnover_days', 'forecast_days'], default='sku_code')
    direction = serializers.ChoiceField(choices=['asc', 'desc'], default='asc')
    export = serializers.ChoiceField(choices=['', 'csv'], default='')

    def validate(self, attrs):
        if attrs.get('age_min', 0) > attrs.get('age_max', 10**9):
            raise serializers.ValidationError('库龄下限不能超过上限。')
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
    lines = InternalStockReceiptLine.objects.filter(
        tenant_id=actor.tenant_id, sku__tenant_id=actor.tenant_id,
        receipt__tenant_id=actor.tenant_id, receipt__warehouse__tenant_id=actor.tenant_id,
        receipt__warehouse_id__in=warehouses, sku_id__in=sku_ids,
        receipt__inbound__status='confirmed', receipt__inbound__tenant_id=actor.tenant_id,
        receipt__inbound__batch__status='active',
        received_quantity__gt=0,
    ).select_related('receipt__inbound__batch', 'receipt__warehouse')
    grouped = {}
    for line in lines.iterator(chunk_size=2000):
        inbound = line.receipt.inbound
        if inbound.warehouse_id != line.receipt.warehouse_id:
            continue
        key = (line.receipt.warehouse_id, line.sku_id, inbound.pk)
        if key not in grouped:
            value = document_time('inbound', inbound)
            grouped[key] = {'inbound_id': inbound.pk, 'inbound_number': inbound.number,
                            'inbound_date': str(value)[:10] if value else None,
                            'date_source': '入库确认/历史来源日期（待核验）', 'received_units': 0, 'inbound_at': value}
        grouped[key]['received_units'] += line.received_quantity
    for (warehouse, sku, _), batch in grouped.items():
        result[(warehouse, sku)].append(batch)
    return result, []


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


def _sales_safe(value, sku):
    return (value.get('coverage_complete',False) and not value.get('unmapped',False)
            and not value.get('bundle_composition_unverified',False)
            and not value.get('unmapped_refunds',False) and not value.get('bundle_refunds_unverified',False)
            and not value.get('bundle_sales_by_sku',{}).get(sku,0))


def _build(actor, days):
    now = timezone.now()
    base = InventorySnapshot.objects.filter(tenant_id=actor.tenant_id).filter(published_inventory_filter(actor.tenant_id,as_of=now))
    scoped = base
    fields = ['warehouse_id','warehouse__name','site_code','internal_sku_id','source_sku','id',
              'internal_sku__sku_code','internal_sku__legacy_sku_code','internal_sku__product_name',
              'internal_sku__image_url','internal_sku__inventory_type','on_hand_qty','available_qty','snapshot_at_utc']
    grouped = {};excluded = {}
    seen_sources=set()
    for raw in scoped.order_by('-snapshot_at_utc','-id').values(*fields).iterator(chunk_size=2000):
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
            'warehouse_name':raw['warehouse__name'],'on_hand':0,'available':0,'snapshot_at':raw['snapshot_at_utc']})
        row['on_hand']+=raw['on_hand_qty'];row['available']+=raw['available_qty'];row['snapshot_at']=min(row['snapshot_at'],raw['snapshot_at_utc'])
    current=list(grouped.values());codes={r['country_code'] for r in current}
    countries={c.country_code.upper():c for c in CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id).order_by('-pk') if c.country_code.upper() in codes}
    receipts,issues=_receipt_batches(actor,current)
    daily=_daily_inventory(actor,countries,current,days,now)
    sku_ids={r['sku_id'] for r in current if r['sku_id']}
    country_available=defaultdict(int);country_stale=defaultdict(bool)
    country_warehouses=defaultdict(set);sku_warehouses=defaultdict(set)
    for row in current:
        country_warehouses[row['country_code']].add(row['warehouse_id'])
        sku_warehouses[(row['country_code'],row['sku_id'])].add(row['warehouse_id'])
    for row in current:
        key=(row['country_code'],row['sku_id']);country_available[key]+=row['available']
        country_stale[key]|=now-row['snapshot_at']>timedelta(hours=48)
    metrics={}
    for code,country in countries.items():
        ids={r['sku_id'] for r in current if r['country_code']==code and r['sku_id']}
        zone=_zone(country)
        if not ids or not zone:continue
        end=now.astimezone(zone).date()-timedelta(days=1)
        observed=sales_windows(actor,country,ids,(7,15,30),end_date=end,tenant_scope_permission=MENU_PERMISSION)
        historic=sales_windows(actor,country,ids,(days,),end_date=end,order_statuses=('fulfilled','completed'),tenant_scope_permission=MENU_PERMISSION)
        stores={s.pk for s in StoreMaster.objects.filter(tenant_id=actor.tenant_id,country_code__iexact=code,status='active')}
        for sku in ids:
            key=(code,sku);h=historic[days];inventory=daily.get(key,{'average':None,'covered_days':0})
            authorized={s['id'] for s in h['stores']}==stores
            all_stock=sku_warehouses[key]==country_warehouses[code]
            windows={str(n):(observed[n]['units_by_sku'].get(sku,0)-observed[n]['refund_units'].get(sku,0) if _sales_safe(observed[n],sku) else None) for n in (7,15,30)}
            historical_safe=authorized and _sales_safe(h,sku)
            net=(h['units_by_sku'].get(sku,0)-h['refund_units'].get(sku,0)) if _sales_safe(h,sku) else None
            turn=turnover_metrics(inventory['average'],net,days,inventory['covered_days'],sales_complete=historical_safe)
            forecast=forecast_metrics(country_available[key],windows,complete=authorized and all_stock and not country_stale[key] and all(_sales_safe(observed[n],sku) for n in (7,15,30)))
            turn['issues']=[];forecast['issues']=[]
            if inventory['covered_days']!=days:turn['issues'].append(f"历史完整库存仅覆盖{inventory['covered_days']}/{days}天")
            if not h.get('coverage_complete'):turn['issues'].append('历史销量采集覆盖不完整')
            if h.get('unmapped'):turn['issues'].append('期间仍有销售SKU未映射')
            if h.get('unmapped_refunds'):turn['issues'].append('期间仍有退货SKU未映射')
            if h.get('bundle_composition_unverified') or h.get('bundle_sales_by_sku',{}).get(sku,0) or h.get('bundle_refunds_unverified'):turn['issues'].append('组合商品或退货组成尚未核验')
            if not all_stock:forecast['issues'].append('当前国家仓库SKU覆盖不完整')
            if country_stale[key]:forecast['issues'].append('库存快照超过48小时')
            if any(not observed[n].get('coverage_complete') for n in (7,15,30)):forecast['issues'].append('7/15/30天销量覆盖不完整')
            if any(observed[n].get('unmapped') for n in (7,15,30)):forecast['issues'].append('期间仍有销售SKU未映射')
            if any(observed[n].get('unmapped_refunds') for n in (7,15,30)):forecast['issues'].append('期间仍有退货SKU未映射')
            if any(observed[n].get('bundle_composition_unverified') or observed[n].get('bundle_sales_by_sku',{}).get(sku,0) or observed[n].get('bundle_refunds_unverified') for n in (7,15,30)):forecast['issues'].append('组合商品或退货组成尚未核验')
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
    return {'rows':[r for r in current if r['on_hand']>0], 'excluded':list(excluded.values()), 'issues':issues,
            'as_of':now.isoformat(),'notice':NOTICE,'scope':{'age':'warehouse','turnover':'country'},
            'options':{'countries':[{'code':c,'name':countries[c].name} for c in sorted(countries)],
                       'warehouses':list({r['warehouse_id']:{'id':r['warehouse_id'],'name':r['warehouse_name'],'country_code':r['country_code']} for r in current}.values())}}


def _sort_value(row,field):
    if field in {'average_days','oldest_days','over180_units','unknown_units'}:return row['age'].get(field)
    if field=='turnover_days':return row['turnover']['days']
    if field=='forecast_days':return row['forecast']['days']
    return row.get(field)


def _filtered(row,p):
    if p['country_code'] and row['country_code']!=p['country_code']:return False
    if p.get('warehouse_id') and row['warehouse_id']!=p['warehouse_id']:return False
    search=p['search'].casefold()
    if search and not any(search in str(row[k]).casefold() for k in ['sku_code','legacy_sku_code','product_name']):return False
    age=row['age'];turn=row['turnover']
    if p['risk']=='unknown' and not age['unknown_units']:return False
    if p['risk']=='no_sales' and turn['status']!='no_sales':return False
    if p['risk']=='slow_old' and not ((age['oldest_days'] or 0)>180 and (turn['days'] or 0)>90):return False
    for name,field,op in [('age_min',age['average_days'],'min'),('age_max',age['average_days'],'max'),('turnover_min',turn['days'],'min')]:
        if name in p and (field is None or (field<p[name] if op=='min' else field>p[name])):return False
    return True


def _safe_csv(value):
    if value is None:return ''
    text=str(value)
    return "'"+text if text[:1] in {'=','+','-','@','\t','\r'} else text


def _export(rows):
    output=io.StringIO();output.write('\ufeff');writer=csv.writer(output)
    writer.writerow(['国家','仓库','商品','内部SKU','旧SKU','在手库存','可售库存','平均库龄_估算','最长库龄_估算','超180天数量','库龄未知数量','历史周转天数_国家','周转状态','预计可售天数_国家','可售状态','库存快照时间'])
    for row in rows:
        values=[row['country_code'],row['warehouse_name'],row['product_name'],row['sku_code'],row['legacy_sku_code'],row['on_hand'],row['available'],row['age']['average_days'],row['age']['oldest_days'],row['age']['over180_units'],row['age']['unknown_units'],row['turnover']['days'],row['turnover']['status'],row['forecast']['days'],row['forecast']['status'],row['snapshot_at']]
        writer.writerow([_safe_csv(x) for x in values])
    response=HttpResponse(output.getvalue(),content_type='text/csv; charset=utf-8');response['Content-Disposition']='attachment; filename="inventory-age-turnover.csv"';return response


class InventoryAgeTurnoverView(APIView):
    permission_classes=[ReportMenuPermission]
    read_permission_code=MENU_PERMISSION

    def get(self,request):
        query=ReportQuery(data=request.query_params);query.is_valid(raise_exception=True);p=query.validated_data
        key='age-turnover:menu-v2:'+sha256(repr((request.user.tenant_id,p['days'],timezone.now().date().isoformat())).encode()).hexdigest()
        try:payload=cache.get(key)
        except Exception:payload=None
        if payload is None:
            locked=False
            try:locked=cache.add(key+':building',True,timeout=180)
            except Exception:locked=True
            if not locked:return Response({'success':False,'code':'REPORT_BUILDING','message':'报表正在计算，请稍后重试。','data':None},status=503,headers={'Retry-After':'5'})
            try:
                try:payload=cache.get(key)
                except Exception:payload=None
                if payload is None:payload=_build(request.user,p['days'])
                try:cache.set(key,payload,120)
                except Exception:pass
            finally:
                try:cache.delete(key+':building')
                except Exception:pass
        rows=[r for r in payload['rows'] if _filtered(r,p)]
        present=[r for r in rows if _sort_value(r,p['sort']) is not None];missing=[r for r in rows if _sort_value(r,p['sort']) is None]
        rows=sorted(present,key=lambda r:(_sort_value(r,p['sort']),r['key']),reverse=p['direction']=='desc')+missing
        if p['export']=='csv':return _export(rows)
        excluded=[r for r in payload['excluded'] if (not p['country_code'] or r['country_code']==p['country_code']) and (not p.get('warehouse_id') or r['warehouse_id']==p['warehouse_id'])]
        summary={'on_hand':sum(r['on_hand'] for r in rows),'over180_units':sum(r['age']['over180_units'] for r in rows),
                 'slow_units':sum(r['on_hand'] for r in rows if (r['turnover']['days'] or 0)>90),
                 'unknown_units':sum(r['age']['unknown_units'] for r in rows),'excluded_units':sum(r['units'] for r in excluded),'excluded_skus':excluded}
        start=(p['page']-1)*p['page_size']
        return Response({'success':True,'code':'OK','message':'success','data':{**{k:v for k,v in payload.items() if k not in {'rows','excluded'}},
            'rows':rows[start:start+p['page_size']],'summary':summary,'total':len(rows),'page':p['page'],'page_size':p['page_size']}})
