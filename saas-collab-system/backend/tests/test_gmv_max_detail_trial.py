from datetime import date

import pytest
from rest_framework.exceptions import ValidationError

from apps.integrations.gmv_max_detail_trial import PAGE_SIZE, project_detail

DAY = date(2026, 11, 16)
FILTERS = {'campaign_id': '11', 'item_group_id': '22'}


def creative(item='33', product='22', cost='0'):
    return {'dimensions': {'campaign_id': '11', 'item_group_id': product, 'item_id': item},
            'metrics': {'cost': cost, 'orders': '1', 'gross_revenue': '5.00'}}


def page(rows, number=1, total_pages=1):
    return {'list': rows, 'page_info': {'page': number, 'page_size': PAGE_SIZE,
                                       'total_page': total_pages, 'total_number': len(rows)}}


def test_creatives_project_exact_scope_and_deduplicate_identical_amounts():
    result = project_detail([page([creative(), creative(), creative(product='44')])],
                            kind='creative', day=DAY, filters=FILTERS, currency='USD')
    assert result == {'pages': 1, 'out_of_scope_rows': 1, 'rows': [{
        'campaign_id': '11', 'item_group_id': '22', 'item_id': '33', 'cost': '0',
        'orders': '1', 'gross_revenue': '5.00',
    }]}


@pytest.mark.parametrize('pages', [
    [page([creative()], total_pages=2)],
    [page([creative(), creative(cost='1')])],
])
def test_creative_rejects_partial_pages_and_conflicting_report_rows(pages):
    with pytest.raises(ValidationError):
        project_detail(pages, kind='creative', day=DAY, filters=FILTERS, currency='USD')


def test_creative_keeps_product_card_spend_separate_from_video_items():
    result = project_detail([page([creative(item='-1', cost='3.00'), creative(cost='2.00')])],
                            kind='creative', day=DAY, filters=FILTERS, currency='USD')
    assert [(row['item_id'], row['cost']) for row in result['rows']] == [('-1', '3.00'), ('33', '2.00')]


def test_live_uses_room_and_advertiser_local_day():
    row = {'dimensions': {'campaign_id': '11', 'room_id': '66', 'stat_time_day': DAY.isoformat() + ' 00:00:00'},
           'metrics': {'cost': '20.01', 'orders': '4', 'gross_revenue': '24.80'}}
    result = project_detail([page([row])], kind='live', day=DAY, filters={'campaign_id': '11'}, currency='USD')
    assert result['rows'] == [{**row['dimensions'], **row['metrics'], 'stat_time_day': DAY.isoformat()}]
