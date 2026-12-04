from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import ValidationError

from apps.integrations import gmv_max_daily_detail as daily
from apps.integrations.gmv_max_daily_detail import collect_details
from apps.integrations.gmv_max_detail_trial import FORMATS, METRICS, PAGE_SIZE, report_pages

DAY = date(2026, 11, 23)


def pages(*rows):
    return [{'list': list(rows), 'page_info': {
        'page': 1, 'page_size': PAGE_SIZE, 'total_page': 1, 'total_number': len(rows),
    }}]


def row(cost, **dims):
    return {'dimensions': dims, 'metrics': {'cost': cost, 'orders': '1', 'gross_revenue': '15.00'}}


def fixture(creative_cost, live_cost):
    def fetch_report(dimensions, metrics, where=None):
        if dimensions == ('campaign_id',):
            return pages(row('3.50', campaign_id='1'), row('4.25', campaign_id='2'))
        if dimensions == ('campaign_id', 'item_group_id'):
            assert where == {'campaign_ids': ['1']}
            return pages(row('3.50', campaign_id='1', item_group_id='3'))
        if dimensions == FORMATS['creative']:
            assert where == {'campaign_ids': ['1'], 'item_group_ids': ['3']}
            return pages(row(creative_cost, campaign_id='1', item_group_id='3', item_id='-1'))
        assert dimensions == FORMATS['live'] and where == {'campaign_ids': ['2']}
        return pages(row(live_cost, campaign_id='2', room_id='4', stat_time_day='2026-11-23 00:00:00'))
    return fetch_report


def test_verified_advertiser_day_reconciles_creative_and_live_separately():
    result = collect_details(day=DAY, currency='USD', fetch_report=fixture('3.50', '4.25'),
                             fetch_campaign_type={'1': 'PRODUCT', '2': 'LIVE'}.__getitem__)
    assert result['campaign_count'] == 2 and result['cost'] == '7.75'
    assert result['creative'][0]['item_id'] == '-1'
    assert result['live'][0]['room_id'] == '4'


def test_verified_tiny_gap_is_preserved_without_distributing_cost():
    result = collect_details(day=DAY, currency='USD', fetch_report=fixture('3.48', '4.25'),
                             fetch_campaign_type={'1': 'PRODUCT', '2': 'LIVE'}.__getitem__)
    assert result['status'] == 'spend_reconciled_with_gap'
    assert result['cost'] == '7.75' and result['detail_cost'] == '7.73'
    assert result['creative'][0]['cost'] == '3.48'
    assert result['cost_gaps'] == [{'scope': 'creative', 'campaign_id': '1', 'product_id': '3',
                                    'parent_cost': '3.50', 'detail_cost': '3.48', 'delta': '0.02'}]


@pytest.mark.parametrize('creative,live', [('3.40', '4.25'), ('3.50', '4.15')])
def test_advertiser_day_rejects_partial_detail_even_when_pagination_is_complete(creative, live):
    with pytest.raises(ValidationError, match='does not reconcile'):
        collect_details(day=DAY, currency='USD', fetch_report=fixture(creative, live),
                        fetch_campaign_type={'1': 'PRODUCT', '2': 'LIVE'}.__getitem__)


def test_only_the_advertiser_day_collector_can_read_reports_larger_than_three_pages():
    mapping = SimpleNamespace(pk=1, store_id=2, advertiser_id='3', currency='USD', timezone='Asia/Manila')
    auth = SimpleNamespace(platform_store_id='5')
    guard = Mock()
    get = Mock(return_value={'page_info': {'total_page': 4}})
    actor = object()

    with pytest.raises(ValidationError) as trial_error:
        report_pages(mapping, auth, DAY, get, dimensions=FORMATS['creative'], metrics=METRICS)
    assert trial_error.value.get_codes() == ['gmv_max_report_page_limit']
    assert get.call_count == 1
    get.reset_mock()

    def collect(*, fetch_report, **kwargs):
        assert len(fetch_report(FORMATS['creative'], METRICS)) == 4
        return {}

    with patch.object(daily, 'verified_reader', return_value=(mapping, auth, guard, get)) as reader, \
         patch.object(daily, 'collect_details', side_effect=collect):
        daily.collect_advertiser_day(actor=actor, mapping_id=mapping.pk, day=DAY, max_requests=50)
    reader.assert_called_once_with(actor=actor, mapping_id=1, day=DAY, max_requests=50)
    assert [args.args[1]['page'] for args in get.call_args_list] == [1, 2, 3, 4]
    guard.assert_called_once_with()

    get.reset_mock(return_value=True)
    get.return_value = {'page_info': {'total_page': daily.MAX_REPORT_PAGES + 1}}
    with pytest.raises(ValidationError) as oversized:
        report_pages(mapping, auth, DAY, get, dimensions=FORMATS['creative'], metrics=METRICS,
                     max_pages=daily.MAX_REPORT_PAGES)
    assert oversized.value.get_codes() == ['gmv_max_report_page_limit']
    assert get.call_count == 1
