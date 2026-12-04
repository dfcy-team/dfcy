from datetime import date, timedelta
from io import BytesIO
from unittest.mock import patch

import pytest
from openpyxl import load_workbook
from rest_framework.exceptions import NotFound, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.influencers.models import TikTokProductPerformanceSnapshot
from apps.integrations.models import TikTokAdsAdvertiserMapping
from apps.reports import tiktok_weekly_report as report
from apps.reports.models import TikTokAdvertisingDaySnapshot, TikTokCommissionDaySnapshot
from tests.test_gmv_campaign_api import campaign_scope  # noqa: F401
from tests.test_sales_realtime_board import _fixture

END = date(2026, 11, 29)
START = END - timedelta(days=13)
PRODUCT = '1734462964736886022'


@pytest.mark.django_db
def test_weekly_workbook_rolls_up_only_daily_data_and_preserves_unknowns():
    actor, tenant, platform, store, *_ = _fixture('weekly-file')
    platform.platform_type = 'tiktok'
    platform.save(update_fields=['platform_type'])
    for offset in range(14):
        day = START + timedelta(days=offset)
        TikTokProductPerformanceSnapshot.objects.create(
            tenant=tenant, store=store, product_id=PRODUCT, window_start=day, window_end=day + timedelta(days=1),
            metrics={'gmv': {'amount': '10.00', 'currency': 'PHP'}, 'items_sold': 2},
        )
        if offset != 13:
            TikTokCommissionDaySnapshot.objects.create(
                store=store, business_date=day, timezone=store.timezone, currency=store.currency,
                observed_at=timezone.now(), amount_complete=True, payload_hash='a' * 64,
                metrics={'products': {PRODUCT: {'product_commission': '1.55', 'est_fixed_fee': '0.75'}}},
            )
    TikTokProductPerformanceSnapshot.objects.create(
        tenant=tenant, store=store, product_id='900', window_start=START, window_end=END,
        metrics={'gmv': {'amount': '999', 'currency': 'PHP'}, 'items_sold': 99},
    )
    with patch.object(report, 'authorized_stores', return_value=[store]), \
         patch.object(report, 'completed_sunday', return_value=END):
        content = report.build_weekly_export(actor, END)
        with pytest.raises(ValidationError, match='周日'):
            report.build_weekly_export(actor, END - timedelta(days=1))
        with pytest.raises(NotFound, match='暂无'):
            report.build_weekly_export(actor, END - timedelta(days=28))
    book = load_workbook(BytesIO(content), data_only=True)
    sh = book[store.code]
    assert sh['C3'].value == PRODUCT and sh['C3'].data_type == 's'
    assert (sh['D3'].value, sh['E3'].value, sh['G3'].value, sh['H3'].value) == (70, 70, 14, 14)
    headers = {cell.value: cell.column for cell in sh[2] if cell.value != '对比'}
    assert sh.cell(3, headers['前七天商品预估佣金']).value == 10.85
    assert sh.cell(3, headers['近七天商品预估佣金']).value is None
    assert sh.cell(3, headers['前七天商品广告花费']).value is None
    assert sh.cell(3, headers['前七天商品预估固定佣金']).value == 5.25
    assert sh.cell(3, headers['近七天商品预估固定佣金']).value is None
    assert book['数据覆盖']['F7'].value == 6
    assert book['数据覆盖']['G7'].value == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('ordinary_missing', 'fixed_missing', 'confirmed', 'ordinary_total', 'fixed_total'),
    [(0, 14, None, 10.85, None), (2, 0, None, None, 5.25), (0, 0, ['product_commission'], 10.85, None)],
)
def test_weekly_commission_coverage_is_independent(ordinary_missing, fixed_missing, confirmed, ordinary_total, fixed_total):
    actor, tenant, platform, store, *_ = _fixture('weekly-partial')
    platform.platform_type = 'tiktok'
    platform.save(update_fields=['platform_type'])
    TikTokProductPerformanceSnapshot.objects.create(
        tenant=tenant, store=store, product_id=PRODUCT, window_start=START, window_end=START + timedelta(days=1),
        metrics={'gmv': {'amount': '10.00', 'currency': 'PHP'}, 'items_sold': 2},
    )
    for offset in range(7):
        TikTokCommissionDaySnapshot.objects.create(
            store=store, business_date=START + timedelta(days=offset), timezone=store.timezone,
            currency=store.currency, observed_at=timezone.now(), amount_complete=offset != 0, payload_hash='a' * 64,
            metrics={'products': {PRODUCT: {
                'product_commission': '1.55', 'est_fixed_fee': '0.75',
                'product_commission_missing_rows': ordinary_missing if offset == 0 else 0,
                'est_fixed_fee_missing_rows': fixed_missing if offset == 0 else 0,
            }}, **({'reference_confirmed_metrics': confirmed} if confirmed is not None and offset == 0 else {})},
        )
    with patch.object(report, 'authorized_stores', return_value=[store]), \
         patch.object(report, 'completed_sunday', return_value=END):
        book = load_workbook(BytesIO(report.build_weekly_export(actor, END)), data_only=True)
    shop = book[store.code]
    ordinary_col = next(cell.column for cell in shop[2] if cell.value == '前七天商品预估佣金')
    fixed_col = next(cell.column for cell in shop[2] if cell.value == '前七天商品预估固定佣金')
    fixed_row = next(row for row in shop.values if row[0] == '预估固定佣金')
    assert shop.cell(3, ordinary_col).value == ordinary_total
    assert shop.cell(3, fixed_col).value == fixed_total
    assert fixed_row[1] == fixed_total
    assert book['数据覆盖']['F6'].value == (6 if ordinary_missing else 7)
    assert book['数据覆盖']['I6'].value == (6 if fixed_missing or confirmed else 7)


def test_ambiguous_advertiser_day_is_not_combined_and_missing_fx_stays_empty():
    totals = {'campaign_cost': '3'}
    assert report._totals_by_day([(END, 'USD', totals), (END, 'PHP', totals)])[END] is None
    assert report._convert('0', 'USD', 'PHP', {}) is None


@pytest.mark.django_db
def test_weekly_export_includes_scoped_creative_and_live_detail_and_survives_cap(campaign_scope, monkeypatch):
    actor, tenant, store, config, _ = campaign_scope
    mapping = TikTokAdsAdvertiserMapping.objects.create(
        tenant=tenant, store=store, integration_config=config, advertiser_id='123',
        token_id='tok_' + '1' * 32, currency='USD', timezone='Asia/Manila', enabled=True,
    )
    TikTokProductPerformanceSnapshot.objects.create(
        tenant=tenant, store=store, product_id=PRODUCT, window_start=START, window_end=START + timedelta(days=1),
        metrics={'gmv': {'amount': '10.00', 'currency': 'PHP'}, 'items_sold': 2},
    )
    TikTokAdvertisingDaySnapshot.objects.create(
        store=store, mapping=mapping, advertiser_id=mapping.advertiser_id, external_shop_id='444',
        currency='USD', timezone='Asia/Manila', business_date=START, observed_at=timezone.now(), payload_hash='a' * 64,
        report_totals={'campaign_cost': '4', 'unallocated_cost': '0', 'live_cost': '1.5', 'product_costs': {PRODUCT: '2.5'}},
        metrics={
            'schema': 'tiktok-advertising-details-day-v1',
            'creative': [{'campaign_id': '12', 'item_group_id': PRODUCT, 'item_id': '-1', 'cost': '2.50',
                          'gross_revenue': '10', 'orders': '1'}],
            'live': [{'campaign_id': '13', 'room_id': '9876543210123456789', 'cost': '1.5',
                      'gross_revenue': '0', 'orders': '0'}],
        },
    )
    with patch.object(report, 'authorized_stores', return_value=[store]), \
         patch.object(report, 'completed_sunday', return_value=END):
        with CaptureQueriesContext(connection) as queries:
            book = load_workbook(BytesIO(report.build_weekly_export(actor, END)), data_only=True)
        detail_reads = [q['sql'].upper() for q in queries.captured_queries
                        if TikTokAdvertisingDaySnapshot._meta.db_table in q['sql'] and 'metrics' in q['sql']]
        assert detail_reads and all('ORDER BY' not in sql and ' IN (' in sql for sql in detail_reads)
        assert book['广告创意明细']['F2'].value == PRODUCT
        assert book['广告创意明细']['G2'].value == '-1'
        assert book['广告创意明细']['H2'].value == 2.5
        assert book['直播广告明细']['F2'].value == '9876543210123456789'
        assert book['直播广告明细']['G2'].value == 1.5
        monkeypatch.setattr(report, 'MAX_EXPORT_AD_DETAILS', 1)
        limited = load_workbook(BytesIO(report.build_weekly_export(actor, END)), data_only=True)
        assert limited.sheetnames == ['数据覆盖', store.code]
        assert any('超过导出上限' in str(row[0]) for row in limited['数据覆盖'].values)


@pytest.mark.django_db
def test_weekly_download_has_real_permissions_private_file_and_tenant_scope():
    actor, tenant, platform, store, _, client = _fixture('weekly-endpoint')
    _, foreign_tenant, foreign_platform, foreign_store, *_ = _fixture('foreign-weekly-endpoint')
    for item in (platform, foreign_platform):
        item.platform_type = 'tiktok'
        item.save(update_fields=['platform_type'])
    for owner, subject, product in ((tenant, store, PRODUCT), (foreign_tenant, foreign_store, '9988')):
        TikTokProductPerformanceSnapshot.objects.create(
            tenant=owner, store=subject, product_id=product, window_start=START,
            window_end=START + timedelta(days=1),
            metrics={'gmv': {'amount': '14.00', 'currency': 'PHP'}, 'items_sold': 1},
        )
    url = '/api/internal/analytics/advertising/tiktok-weekly-export/'
    with patch.object(report, 'completed_sunday', return_value=END):
        assert client.get(url, {'week_end': END.isoformat()}).status_code == 403
        actor.is_superuser = True
        actor.save(update_fields=['is_superuser'])
        response = client.get(url, {'week_end': END.isoformat()})
        assert response.status_code == 200, response.content
        assert response['Cache-Control'] == 'private, no-store'
        book = load_workbook(BytesIO(response.content), read_only=True)
        assert book.sheetnames == ['数据覆盖', store.code]
        assert client.get(url, {'week_end': END.isoformat(), 'store_id': foreign_store.pk}).status_code == 404
