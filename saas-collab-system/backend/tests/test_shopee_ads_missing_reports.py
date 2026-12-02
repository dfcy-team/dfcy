from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import ValidationError

from apps.integrations.shopee_advertising import advertising_sync_scope
from apps.integrations.shopee_advertising_coverage import InvalidCampaignIds, campaign_performance
from tests.test_shopee_advertising import client


def test_single_day_scope_is_valid():
    with patch('apps.integrations.shopee_advertising.timezone.now', return_value=datetime(2026, 12, 1, tzinfo=UTC)):
        scope = advertising_sync_scope(SimpleNamespace(platform_config={}), {
            'mode': 'range', 'start_at': '2026-11-30', 'end_at': '2026-11-30'})
    assert scope['start_date'] == scope['end_date'] == '30-11-2026'


def test_deleted_invalid_id_is_removed_once_and_evidence_preserves_metadata():
    c = client(); c.now = lambda: datetime(2026, 12, 1, tzinfo=UTC)
    c._ads_request = Mock(side_effect=[InvalidCampaignIds(['11']), {'campaign_list': []}])
    records = [{'kind': 'campaign', 'campaign_id': '11', 'record_key': 'campaign:11',
                'data': {'campaign_status': 'deleted', 'ad_name': 'Historical'}}]
    result = campaign_performance(c, 'get_product_campaign_daily_performance', ['11','12'], {}, records)
    assert result == {'campaign_list': []}
    assert c._ads_request.call_count == 2
    assert c._ads_request.call_args.args[1]['campaign_id_list'] == '12'
    assert records[0]['data']['ad_name'] == 'Historical'
    assert records[0]['data']['report_unavailable']['daily'] is True


def test_invalid_active_campaign_does_not_become_zero_or_skipped():
    c = client(); c._ads_request = Mock(side_effect=InvalidCampaignIds(['11']))
    records = [{'kind':'campaign','campaign_id':'11','data':{'campaign_status':'ongoing'}}]
    with pytest.raises(ValidationError):
        campaign_performance(c, 'get_product_campaign_daily_performance', ['11'], {}, records)
    assert 'report_unavailable' not in records[0]['data']


def test_confirmed_deleted_is_not_requested_again():
    c = client(); c._ads_request = Mock(return_value={'campaign_list': []})
    records = [{'kind':'campaign','campaign_id':'11','data':{'campaign_status':'deleted',
        'report_unavailable':{'reason':'invalid_deleted_campaign','daily':True}}}]
    campaign_performance(c, 'get_product_campaign_daily_performance', ['11','12'], {}, records)
    assert c._ads_request.call_args.args[1]['campaign_id_list'] == '12'


def test_unknown_invalid_ids_do_not_expand_requests():
    c = client(); c._ads_request = Mock(side_effect=InvalidCampaignIds(['99']))
    with pytest.raises(ValidationError):
        campaign_performance(c, 'get_product_campaign_daily_performance', ['11'], {}, [])
    assert c._ads_request.call_count == 1


def test_gms_queries_each_day_without_allocating_interval_totals():
    from tests.test_shopee_advertising import response
    c = client()
    c._request.return_value = response({'campaign_id': 13, 'report': {'expense': 12}})
    scope = {'start_date': '29-11-2026', 'end_date': '30-11-2026', 'advertising_datasets': ['gms_campaign']}
    first = c.fetch_advertising(None, scope)
    assert c._request.call_args.kwargs['readonly_body'] == {'start_date':'29-11-2026','end_date':'29-11-2026'}
    assert first['records'][0]['report_date'] == '2026-11-29'
    second = c.fetch_advertising(first['next_cursor'], scope)
    assert c._request.call_args.kwargs['readonly_body'] == {'start_date':'30-11-2026','end_date':'30-11-2026'}
    assert second['records'][0]['data']['expense'] == '12'
    assert second['next_cursor'] == ''


def test_only_exact_invalid_id_message_is_classified():
    c = client()
    response = Mock()
    response.json.return_value = {'error':'error_param', 'message':'Wrong parameters. campaign_id_list: has invalid product ads campaign ids- 11;'}
    with pytest.raises(InvalidCampaignIds) as error:
        c._response_json(response)
    assert error.value.ids == {'11'}
    response.json.return_value = {'error':'error_param','message':'Other failure 11'}
    assert c._response_json(response)['message'] == 'Other failure 11'
