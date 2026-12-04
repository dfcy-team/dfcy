"""Build the two-week TikTok export entirely from authorized stored data."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zoneinfo import ZoneInfo

from django.db.models import DateField, F
from django.db.models.functions import Cast
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.influencers.models import TikTokProductPerformanceSnapshot
from apps.influencers.tiktok_dataset_import import _scope_matches_store
from apps.listings.models import PlatformProductDetail
from apps.masterdata.models import DailyExchangeRateSnapshot
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p2_scopes import require_all_scope
from apps.sales_management.dashboard_scope import dashboard_stores

from .advertising_dataset import advertising_store_scope
from .models import TikTokAdvertisingDaySnapshot, TikTokCommissionDaySnapshot

MAX_STORES = 30
MAX_DAILY_PRODUCTS = 60000
MAX_EXPORT_PRODUCTS = 6000
MAX_EXPORT_AD_DETAILS = 20000
AD_DETAIL_FETCH_BATCH = 4
CHANNELS = (
    ('商家直播归因 GMV', 'seller_live_performance', 'attributed_gmv'),
    ('达人直播归因 GMV', 'affiliate_live_performance', 'live_attributed_gmv'),
    ('商家视频归因 GMV', 'seller_video_performance', 'attributed_gmv'),
    ('达人视频归因 GMV', 'affiliate_video_performance', 'attributed_video_gmv'),
    ('商家商品卡归因 GMV', 'seller_product_card_performance', 'attributed_gmv'),
)
BLUE = '1C3C52'
TEAL = '276A67'
MONEY = '#,##0.00'


def completed_sunday():
    today = timezone.now().astimezone(ZoneInfo('Asia/Shanghai')).date()
    return today - timedelta(days=today.weekday() + 1)


def authorized_stores(user, store_id=None):
    if not all(check_user_permission(user, permission) for permission in
               ('reports.export', 'sales_management.export', 'influencers.manage')):
        raise PermissionDenied('周报需要报表导出、销售导出和联盟数据权限。')
    require_all_scope(user, 'reports.export')
    _, ad_store_ids = advertising_store_scope(user)
    scoped = dashboard_stores(user, 'sales_management.export').filter(
        platform__platform_type='tiktok', pk__in=ad_store_ids,
    ).select_related('platform')
    if store_id is not None:
        scoped = scoped.filter(pk=store_id)
    candidates = list(scoped[:MAX_STORES + 1])
    if len(candidates) > MAX_STORES:
        raise ValidationError('店铺范围过大，请分店铺导出。')
    stores = [store for store in candidates if _scope_matches_store(user, store)]
    if not stores:
        raise NotFound('未找到可导出的 TikTok 店铺。')
    return stores


def _decimal(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _money(value, currency):
    if not isinstance(value, dict) or value.get('currency') != currency:
        return None
    return _decimal(value.get('amount'))


def _sum_complete(values):
    items = list(values)
    return sum(items, Decimal(0)) if all(value is not None for value in items) else None


def _totals_by_day(rows):
    result = {}
    for day, currency, totals in rows:
        # More than one exclusive mapping for the same day is ambiguous history.
        result[day] = (currency, totals) if day not in result else None
    return result


def _convert(amount, source, target, rates):
    amount = _decimal(amount)
    if amount is None or source == target:
        return amount
    old, new = _decimal(rates.get(source)), _decimal(rates.get(target))
    if not old or not new or min(old, new) <= 0:
        return None
    return amount * new / old


def _advertising_snapshots(user, store_ids, start, end):
    return TikTokAdvertisingDaySnapshot.objects.filter(
        store_id__in=store_ids, store__tenant_id=user.tenant_id, mapping__tenant_id=user.tenant_id,
        mapping__store_id=F('store_id'), mapping__advertiser_id=F('advertiser_id'),
        business_date__range=(start, end),
    ).exclude(report_totals={})


def _facts(user, stores, start, end):
    ids = [s.pk for s in stores]
    daily = defaultdict(lambda: defaultdict(dict))
    facts = TikTokProductPerformanceSnapshot.objects.filter(
        tenant_id=user.tenant_id, store_id__in=ids, window_start__range=(start, end),
    ).annotate(day_stop=Cast(F('window_start') + timedelta(days=1), output_field=DateField())).filter(window_end=F('day_stop'))
    for index, (store, day, product, metrics) in enumerate(
        facts.values_list('store_id', 'window_start', 'product_id', 'metrics').iterator(chunk_size=1000),
    ):
        if index >= MAX_DAILY_PRODUCTS:
            raise ValidationError('商品数据范围过大，请分店铺导出。')
        daily[store][day][product] = metrics
    commissions = defaultdict(dict)
    for store, day, currency, complete, metrics in TikTokCommissionDaySnapshot.objects.filter(
        store_id__in=ids, store__tenant_id=user.tenant_id, business_date__range=(start, end),
    ).values_list('store_id', 'business_date', 'currency', 'amount_complete', 'metrics').iterator(chunk_size=100):
        products = metrics.get('products')
        if isinstance(products, dict):
            commissions[store][day] = (currency, products, complete, metrics.get('reference_confirmed_metrics'))
    advertising = defaultdict(list)
    for store, day, currency, totals in _advertising_snapshots(user, ids, start, end).values_list(
        'store_id', 'business_date', 'currency', 'report_totals',
    ).iterator(chunk_size=100):
        advertising[store].append((day, currency, totals))
    return daily, commissions, {store: _totals_by_day(rows) for store, rows in advertising.items()}


def _append(sheet, row):
    sheet.append(row)
    # Merchant names, URLs, codes and IDs are always text, never Excel formulas.
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = 's'


def _header(sheet, row, color=TEAL):
    for cell in sheet[row]:
        cell.fill = PatternFill('solid', fgColor=color)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    sheet.row_dimensions[row].height = 30


def _ordered_ad_details(user, store_ids, start, end, ads):
    query = _advertising_snapshots(user, store_ids, start, end)
    ordered_ids = []
    seen = set()
    ambiguous = set()
    for pk, sid, day in query.order_by('store_id', 'business_date', 'mapping_id').values_list(
        'pk', 'store_id', 'business_date',
    ).iterator(chunk_size=100):
        # Recheck overlapping bindings before disclosing any detail.
        if ads.get(sid, {}).get(day) is None:
            continue
        key = sid, day
        if key in seen:
            ambiguous.add(key)
        else:
            ordered_ids.append((pk, key))
            seen.add(key)
    ids = [pk for pk, key in ordered_ids if key not in ambiguous]
    for offset in range(0, len(ids), AD_DETAIL_FETCH_BATCH):
        batch = ids[offset:offset + AD_DETAIL_FETCH_BATCH]
        # MySQL buffers results; keep large JSON out of filesort and bound each read.
        facts = {pk: (sid, day, advertiser, currency, fact)
                 for pk, sid, day, advertiser, currency, fact in query.filter(pk__in=batch).order_by().values_list(
                     'pk', 'store_id', 'business_date', 'advertiser_id', 'currency', 'metrics',
                 )}
        for pk in batch:
            if pk in facts:
                yield facts[pk]


def _add_ad_details(book, coverage, user, stores, start, end, ads):
    stores = {store.pk: store.code for store in stores}
    rows = {'creative': [], 'live': []}
    for sid, day, advertiser, currency, fact in _ordered_ad_details(user, stores, start, end, ads):
        if fact.get('schema') != 'tiktok-advertising-details-day-v1':
            continue
        for kind, extra in (('creative', ('item_group_id', 'item_id')), ('live', ('room_id',))):
            items = fact.get(kind, [])
            if sum(map(len, rows.values())) + len(items) > MAX_EXPORT_AD_DETAILS:
                _append(coverage, ['广告明细超过导出上限；店铺周报汇总已保留，请分店导出明细。'])
                return
            for item in items:
                rows[kind].append([stores[sid], str(day), str(advertiser), currency, item['campaign_id'],
                                   *(item[key] for key in extra), _decimal(item.get('cost')),
                                   _decimal(item.get('gross_revenue')), _decimal(item.get('orders'))])
    for kind, title, extra in (('creative', '广告创意明细', ('商品 ID', '创意 ID')),
                               ('live', '直播广告明细', ('直播间 ID',))):
        if not rows[kind]:
            continue
        sheet = book.create_sheet(title)
        _append(sheet, ['店铺', '业务日期', '广告户 ID', '币种', '广告计划 ID', *extra, '花费', '归因收入', '订单数'])
        _header(sheet, 1)
        sheet.freeze_panes = 'C2'
        for col in range(1, sheet.max_column + 1):
            sheet.column_dimensions[get_column_letter(col)].width = 23 if 4 < col < sheet.max_column - 2 else 16
        for row in rows[kind]:
            _append(sheet, row)
        sheet.auto_filter.ref = sheet.dimensions


def _delta(previous, recent):
    if previous is None or recent is None or not previous:
        return None
    return recent / previous - 1


def _ratio(a, *amounts):
    b = _sum_complete(amounts)
    return a / b if a is not None and b else None


def _commission_amount(entry, key, complete):
    # A partial observation needs explicit per-metric evidence, not just a subtotal.
    missing = entry.get(key + '_missing_rows', 0 if complete else None)
    if key == 'est_fixed_fee' and key + '_missing_rows' not in entry and entry.get(key) == '0':
        # The writer sets this value only when no fixed-fee row was present.
        missing = 0
    return _decimal(entry.get(key)) if type(missing) is int and missing == 0 else None


def _shop_sheet(book, name, store, weeks, days, comm, ads, rates, products, titles, coverage):
    sheet = book.create_sheet(name)
    _append(sheet, [store.code, '商品周报', '店铺币种', store.currency] + [str(v) for pair in weeks for v in (pair[0], pair[-1])])
    _header(sheet, 1, BLUE)
    fields = ['商品 GMV', '销量', *(row[0] for row in CHANNELS), '商品预估佣金', '商品广告花费', 'ROI', '含佣金 ROI',
              '商品预估固定佣金']
    _append(sheet, ['商品主图链接', '商品', '商品 ID',
                    *[name for label in fields for name in (f'前七天{label}', f'近七天{label}', '对比')]])
    _header(sheet, 2)
    sheet.freeze_panes = 'D3'
    for col in range(1, 4 + len(fields) * 3):
        sheet.column_dimensions[get_column_letter(col)].width = {1: 20, 2: 34, 3: 24}.get(col, 15)

    def product_value(day, product, value):
        if day not in days:
            return None
        return value(days[day][product]) if product in days[day] else Decimal(0)

    def commission_value(day, product, key):
        if day not in comm or comm[day][0] != store.currency:
            return None
        _, entries, complete, confirmed = comm[day]
        if confirmed is not None and key not in confirmed:
            return None
        entry = entries.get(product)
        return _commission_amount(entry, key, complete) if entry is not None else Decimal(0)

    def commission_total(day, key):
        if day not in comm or comm[day][0] != store.currency:
            return None
        _, entries, complete, confirmed = comm[day]
        if confirmed is not None and key not in confirmed:
            return None
        return _sum_complete(_commission_amount(entry, key, complete) for entry in entries.values())

    def advertising_value(day, key, product=None):
        entry = ads.get(day)
        if entry is None:
            return None
        currency, totals = entry
        amount = totals[key] if product is None else totals[key].get(product, '0')
        return _convert(amount, currency, store.currency, rates)

    def row_for(product, week):
        measures = [_sum_complete(product_value(day, product, lambda m: _money(m.get('gmv'), store.currency))
                                  for day in week),
                    _sum_complete(product_value(day, product, lambda m: _decimal(m.get('items_sold'))) for day in week)]
        for _, channel, key in CHANNELS:
            measures.append(_sum_complete(product_value(day, product, lambda m:
                _money((m.get(channel) or {}).get(key), store.currency)) for day in week))
        commission = _sum_complete(commission_value(day, product, 'product_commission') for day in week)
        ad_cost = _sum_complete(advertising_value(day, 'product_costs', product) for day in week)
        fixed_commission = _sum_complete(commission_value(day, product, 'est_fixed_fee') for day in week)
        return [*measures, commission, ad_cost, _ratio(measures[0], ad_cost),
                _ratio(measures[0], ad_cost, commission), fixed_commission]

    for product in sorted(products):
        title, photo = titles.get((store.pk, product), ("", ""))
        former, recent = (row_for(product, week) for week in weeks)
        _append(sheet, [photo, title, product,
                        *[value for a, b in zip(former, recent) for value in (a, b, _delta(a, b))]])
        for i, cell in enumerate(sheet[sheet.max_row][3:]):
            cell.number_format = '0.0%' if i % 3 == 2 else '#,##0' if i in (3, 4) else MONEY
    sheet.auto_filter.ref = f'A2:{get_column_letter(sheet.max_column)}{sheet.max_row}'
    sheet.append([])
    _append(sheet, ['店铺整体', '前七天', '近七天', '对比'])
    _header(sheet, sheet.max_row)
    for label, value in (
        ('商品 GMV', lambda day: _sum_complete(_money(m.get('gmv'), store.currency)
                                             for m in days[day].values()) if day in days else None),
        ('预估固定佣金', lambda day: commission_total(day, 'est_fixed_fee')),
        ('广告活动总花费', lambda day: advertising_value(day, 'campaign_cost')),
        ('直播广告花费（不重复加总）', lambda day: advertising_value(day, 'live_cost')),
        ('广告未分配差额', lambda day: advertising_value(day, 'unallocated_cost')),
    ):
        old, new = (_sum_complete(value(day) for day in week) for week in weeks)
        _append(sheet, [label, old, new, _delta(old, new)])
        for cell in sheet[sheet.max_row][1:3]:
            cell.number_format = MONEY
        sheet.cell(sheet.max_row, 4).number_format = '0.0%'

    for index, week in enumerate(weeks, 1):
        _append(coverage, [store.code, f'第 {index} 周', str(week[0]), str(week[-1]),
                           sum(day in days for day in week),
                           sum(commission_total(day, 'product_commission') is not None for day in week),
                           sum(ads.get(day) is not None for day in week),
                           sum(advertising_value(day, 'campaign_cost') is not None for day in week),
                           sum(commission_total(day, 'est_fixed_fee') is not None for day in week)])


def build_weekly_export(user, week_end, *, store_id=None):
    latest = completed_sunday()
    if week_end.weekday() != 6 or not latest - timedelta(days=366) <= week_end <= latest:
        raise ValidationError('请选择最近一年内已结束的周日。')
    stores = authorized_stores(user, store_id)
    start = week_end - timedelta(days=13)
    weeks = tuple(tuple(start + timedelta(days=index + offset) for offset in range(7)) for index in (0, 7))
    sales, commission, ads = _facts(user, stores, start, week_end)
    snapshot = DailyExchangeRateSnapshot.objects.filter(tenant_id=user.tenant_id, rate_date__lte=week_end + timedelta(days=1),
                                                        rate_date__gte=week_end - timedelta(days=6)).order_by('-rate_date').first()
    rates = snapshot.rates if snapshot else {}
    all_products = {s.pk: {p for d in sales[s.pk].values() for p in d} for s in stores}
    if not any(all_products.values()):
        raise NotFound('这两周暂无商品日快照，不能生成有效周报。')
    if sum(map(len, all_products.values())) > MAX_EXPORT_PRODUCTS:
        raise ValidationError('商品数据范围过大，请分店铺导出。')
    titles = {}
    details = PlatformProductDetail.objects.filter(
        tenant_id=user.tenant_id, store_id__in=all_products,
        platform_product_id__in=set.union(*all_products.values()), platform__platform_type='tiktok',
    ).exclude(title='', platform_image_url='').order_by('pk')
    for sid, product, title, image in details.values_list('store_id', 'platform_product_id', 'title', 'platform_image_url').iterator(chunk_size=1000):
        titles.setdefault((sid, product), (title, image if image.startswith('https://') else ''))
    book = Workbook()
    coverage = book.active
    coverage.title = '数据覆盖'
    _append(coverage, ['TikTok 双周商品周报', str(start), str(week_end)])
    _header(coverage, 1, BLUE)
    _append(coverage, ['空白表示未核实；广告未分配差额不摊给商品。未从 API 现场采集。'])
    _append(coverage, ['汇率日期', str(snapshot.rate_date) if snapshot else '未取得', '账户原币转换为店铺币种'])
    _append(coverage, ['尚无与原周报同口径的达人商品卡、联盟 GMV、利润率和退货率；此版不代算。'])
    _append(coverage, ['店铺', '周期', '开始日', '结束日', '商品已覆盖日', '普通佣金已覆盖日',
                       '广告已覆盖日', '广告可换汇日', '固定佣金已覆盖日'])
    _header(coverage, 5)
    coverage.freeze_panes = 'C6'
    for col in range(1, 10):
        coverage.column_dimensions[get_column_letter(col)].width = 20
    for store in stores:
        sheet_name = ''.join(c if c not in '[]:*?/\\' else '_' for c in store.code)[:31].strip("'") or str(store.pk)
        _shop_sheet(book, sheet_name, store, weeks, sales[store.pk], commission[store.pk], ads.get(store.pk, {}),
                    rates, all_products[store.pk], titles, coverage)
    _add_ad_details(book, coverage, user, stores, start, week_end, ads)
    output = BytesIO()
    book.save(output)
    return output.getvalue()
