"""Bounded TikTok product performance collection for exact completed windows."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from time import sleep
from zoneinfo import ZoneInfo

from django.db import OperationalError, transaction
from django.utils import timezone

from apps.tenants.models import Tenant
from .models import TikTokProductPerformanceSnapshot
from .tiktok_video_sync import DatasetError, fingerprint, lock_sources, require, resolve
from .tiktok_shop_dataset import TikTokDatasetClient

PATH = '/analytics/202605/shop_products/performance'
COUNT_FIELDS = ('product_impressions','product_clicks','add_cart_count','unique_product_impressions',
                'unique_clicks','add_cart_users','estimated_customers','items_sold')
RATE_FIELDS = ('ctr','add_cart_rate','click_order_rate','unique_ctr','unique_atc_rate','unique_click_order_rate')
CHANNEL_FIELDS = ('seller_live_performance','seller_video_performance','seller_product_card_performance',
                  'affiliate_total_performance','affiliate_live_performance','affiliate_video_performance',
                  'shop_tab_performance')
CHANNEL_COUNTS = ('product_impressions','product_clicks','estimated_customers','add_cart_count','orders','items_sold',
                  'shop_tab_product_impressions','shop_tab_product_clicks','shop_tab_sold_items')
CHANNEL_RATES = ('ctr','add_cart_rate','click_order_rate','shop_tab_ctr','shop_tab_ctor_sku')


TOTAL_MONEY_FIELDS = ('gmv', 'gross_merchandise_value')
CHANNEL_MONEY_FIELDS = {
    'seller_live_performance': ('attributed_gmv',),
    'seller_video_performance': ('attributed_gmv',),
    'seller_product_card_performance': ('attributed_gmv',),
    'affiliate_total_performance': ('attributed_gmv',),
    'affiliate_live_performance': ('live_attributed_gmv',),
    'affiliate_video_performance': ('attributed_video_gmv',),
    'shop_tab_performance': ('shop_tab_gmv',),
}


def _metric(value, integer=False):
    if value is None: return None
    if type(value) not in (str, int, float, Decimal): raise DatasetError('invalid_product_metric')
    try: number = Decimal(str(value))
    except InvalidOperation: raise DatasetError('invalid_product_metric') from None
    if not number.is_finite() or number < 0: raise DatasetError('invalid_product_metric')
    if integer and (number != number.to_integral_value() or number > 2**63-1): raise DatasetError('invalid_product_count')
    return int(number) if integer else str(number)


def _money(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise DatasetError('invalid_product_money')
    amount = _metric(value.get('amount'))
    if amount is None:
        return None
    currency = value.get('currency')
    if (not isinstance(currency, str) or len(currency) != 3 or not currency.isascii()
            or not currency.isalpha() or not currency.isupper()):
        raise DatasetError('invalid_product_currency')
    return {'amount': amount, 'currency': currency}


def _project(row):
    if not isinstance(row,dict) or not str(row.get('id','')).isascii() or not str(row.get('id','')).isdecimal() or not 0<int(row['id'])<=2**63-1 or len(str(row['id']))>160:
        raise DatasetError('invalid_product_row')
    total=row.get('total_performance')
    if not isinstance(total,dict): raise DatasetError('invalid_product_metrics')
    values={key:_metric(total.get(key),True) for key in COUNT_FIELDS}
    values.update({key:_metric(total.get(key)) for key in RATE_FIELDS})
    values.update({key: _money(total[key]) for key in TOTAL_MONEY_FIELDS if key in total})
    for channel in CHANNEL_FIELDS:
        detail=row.get(channel)
        if detail is not None and not isinstance(detail,dict): raise DatasetError('invalid_product_channel')
        if detail is not None:
            values[channel]={}
            for key in CHANNEL_COUNTS:
                if key in detail: values[channel][key]=_metric(detail[key],True)
            for key in CHANNEL_RATES:
                if key in detail: values[channel][key]=_metric(detail[key])
            for key in CHANNEL_MONEY_FIELDS[channel]:
                if key in detail: values[channel][key] = _money(detail[key])
    return str(row['id']),values


def run_window(actor,store_id,start,end,*,apply=False,client_factory=TikTokDatasetClient,verify_projection=None,
               request_interval=0,page_budget=100,preserve_previous=False):
    require(type(request_interval) is int and 0<=request_interval<=10,'product_invalid_request_interval')
    require(type(page_budget) is int and 1<=page_budget<=100,'product_invalid_page_budget')
    start=date.fromisoformat(str(start));end=date.fromisoformat(str(end))
    require(start < end and (end-start).days <= 31,'product_window_must_be_1_to_31_days')
    current_actor=actor.__class__._default_manager.get(pk=actor.pk)
    require(current_actor.is_active and current_actor.tenant_id==actor.tenant_id,'product_actor_inactive')
    auth=resolve(current_actor,store_id); frozen=fingerprint(auth)
    def guard():
        current_actor=actor.__class__._default_manager.get(pk=actor.pk)
        require(current_actor.is_active and current_actor.tenant_id==actor.tenant_id,'product_actor_inactive')
        current=resolve(current_actor,store_id)
        require(fingerprint(current)==frozen,'product_binding_or_approval_changed')
        return current
    today=timezone.now().astimezone(ZoneInfo(auth.store.timezone)).date()
    require(end <= today,'product_window_must_be_completed')
    client=client_factory(auth.integration_config,auth)
    client._require_scope('data.shop_analytics.public.read')
    client.verify_shop()
    products={}; cursors=set(); cursor=''; total=None
    for _ in range(page_budget):
        if request_interval:
            sleep(request_interval)
        guard()
        query={'shop_cipher':auth.shop_cipher,'start_date_ge':start.isoformat(),'end_date_lt':end.isoformat(),
               'page_size':100,'currency':'LOCAL','product_status_filter':'ALL'}
        if cursor: query['page_token']=cursor
        data=client._request(PATH,query=query)['data']
        latest=data.get('latest_available_date')
        try:
            ready=isinstance(latest,str) and date.fromisoformat(latest)>=end-timedelta(days=1)
        except ValueError:
            ready=False
        require(ready,'product_window_data_not_available')
        rows=data.get('products')
        if not isinstance(rows,list) or len(rows)>100 or type(data.get('total_count')) is not int or not 0<=data['total_count']<=10000 or (not rows and data['total_count']>0): raise DatasetError('product_page_invalid')
        if total is not None and total!=data['total_count']: raise DatasetError('product_total_changed')
        total=data['total_count']
        for row in rows:
            pid,metrics=_project(row)
            if pid in products: raise DatasetError('duplicate_product_page_row')
            products[pid]=metrics
        next_cursor=data.get('next_page_token') or ''
        if not isinstance(next_cursor,str) or len(next_cursor)>4096 or (next_cursor and (not rows or next_cursor in cursors)):
            raise DatasetError('product_cursor_not_advancing')
        if not next_cursor: break
        cursors.add(next_cursor);cursor=next_cursor
    else: raise DatasetError('product_page_limit_exceeded')
    require(total==len(products),'product_total_mismatch')
    if preserve_previous:
        require(all(metrics.get('gmv') is not None and metrics.get('items_sold') is not None
                    for metrics in products.values()), 'product_day_sales_incomplete')
    result={'store_id':store_id,'window_start':str(start),'window_end':str(end),'rows':len(products),'pages':len(cursors)+1,'status':'dry_run'}
    if verify_projection is not None:
        verify_projection(products, auth.store.currency)
        result['reference_verified'] = True
    current=guard()
    if not apply:return result
    def persist():
        Tenant.objects.select_for_update().get(pk=actor.tenant_id)
        lock_sources(current)
        guard()
        previous = TikTokProductPerformanceSnapshot.objects.filter(
            tenant_id=actor.tenant_id,store_id=store_id,window_start=start,window_end=end)
        if preserve_previous:
            require(set(previous.values_list('product_id',flat=True))<=products.keys(),
                    'product_day_coverage_regressed')
        else:
            previous.delete()
        observed_at=timezone.now()
        # The tenant-validated manager deliberately prohibits bulk_create.
        # Respect its relation validation; this is a bounded offline import,
        # never work performed by the sales list or modal request.
        for pid,metrics in products.items():
            identity = dict(tenant_id=actor.tenant_id,store_id=store_id,product_id=pid,
                            window_start=start,window_end=end)
            values = dict(metrics=metrics,source_updated_at=observed_at)
            if preserve_previous:
                TikTokProductPerformanceSnapshot.objects.update_or_create(**identity,defaults=values)
            else:
                TikTokProductPerformanceSnapshot.objects.create(**identity,**values)
        saved=set(TikTokProductPerformanceSnapshot.objects.filter(tenant_id=actor.tenant_id,store_id=store_id,
            window_start=start,window_end=end).values_list('product_id',flat=True))
        require(saved==set(products),'product_database_readback_mismatch')
        return dict(result,status='completed',database_verified=True)

    attempts = 2 if preserve_previous and not transaction.get_connection().in_atomic_block else 1
    for attempt in range(attempts):
        try:
            with transaction.atomic():
                return persist()
        except OperationalError as exc:
            if attempt + 1 == attempts or not exc.args or exc.args[0] not in (1205, 1213):
                raise
            # Reuse the already verified projection after rolling back the write.
            sleep(2)
