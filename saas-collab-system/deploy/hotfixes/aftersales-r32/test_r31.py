import pytest
from django.utils import timezone
from datetime import timedelta
from tests.test_aftersales_actions import BASE, example, client_for
from apps.sales_management.aftersales_models import AftersalesCase
from apps.sales_management.aftersales_api import return_summary

pytestmark = pytest.mark.django_db


def test_sparse_counts(example):
    user, order, refund, _ = example
    order.normalized_status = 'cancelled'
    order.save()
    api = client_for(user)
    for state, expected in [('unknown', 0), ('pending', 1), ('partial', 0), ('not_required', 0)]:
        if state != 'unknown':
            AftersalesCase.objects.update_or_create(tenant=user.tenant, source_key=f'cancelled:{order.pk}',
                defaults=dict(store=order.store, order=order, requires_return=state!='not_required',
                              return_status=state, due_at=timezone.now()+timedelta(days=1)))
        for hide in (0, 1):
            args = dict(unified=1, hide_exempt=hide)
            facets = api.get(BASE, dict(args, facets=1)).json()['data']['facets']
            data = facets[order.store.platform.platform_type]
            assert sum(data['store_id'].values()) == 2 - int(hide and state == 'not_required')
            assert data['stock_group'].get('pending', 0) == expected
            assert api.get(BASE, dict(args, stock_group='pending')).json()['data']['count'] == expected
            assert api.get(BASE, dict(args, return_status='pending')).json()['data']['count'] == expected
            assert api.get(BASE, dict(args, facets=1, stock_group='pending')).json()['data']['facets'] == facets
    case = AftersalesCase.objects.get(order=order, refund=None)
    case.requires_return = True
    case.return_status = 'pending'
    case.due_at = timezone.now()-timedelta(days=1)
    case.save()
    assert api.get(BASE, {'stock_group':'pending'}).json()['data']['count'] == 0


def test_shopee_merge_only_same_leg(example):
    _, order, refund, _ = example
    key = refund.external_return_id
    refund.sales_order = order
    order.source_details = {'return_contexts': {key: {'updated':refund.updated_at_utc.isoformat(),
        'reverse_number':'RET1','reverse_status':'IN_TRANSIT'}},
        'platform_return_logistics':{key:{'status':'ok','return_sn':key,'buyer_return':{'tracking_number':'RET1'}}}}
    row = {'platform':'shopee'}
    return_summary(refund, row)
    assert row['reverse_legs'][0]['status'] == 'IN_TRANSIT'
    order.source_details['platform_return_logistics'][key]['buyer_return']['tracking_number']='RET2'
    row = {'platform':'shopee'}
    return_summary(refund, row)
    assert not row['reverse_legs'][0]['status']

def test_signed_only_no_platform_calls(example, monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from apps.sales_management.management.commands import restore_return_evidence as mod
    user, order, refund, warehouse = example
    refund.platform.code = 'tiktok'
    auth = NS(status='active', revoked_at=None, tenant_id=user.tenant_id, platform='tiktok',
              store_id=order.store_id, platform_store_id='fixture',
              integration_config=NS(tenant_id=user.tenant_id, sync_read_enabled=True))
    monkeypatch.setattr(type(refund), 'source_run', NS(sync_job=NS(store_authorization=auth)))
    case = NS(refund=refund, tracking_no='', platform_approved_at=None, tenant_id=user.tenant_id,
              store_id=order.store_id, order_id=order.pk)
    client = Mock(side_effect=AssertionError('network'))
    monkeypatch.setattr(mod,'TikTokReadonlyClient',client)
    now = timezone.now()
    monkeypatch.setattr(mod,'signed_approval',lambda *args: now)
    snapshot = dict(status='ok', platform='tiktok', return_sn=refund.external_return_id,
                    order_sn=order.external_order_id, return_destination='merchant',
                    buyer_return={'tracking_number':'RT123'})
    order.source_details = {'platform_return_logistics':{refund.external_return_id:snapshot}}
    refund.sales_order = order
    assert mod.fetch(case,local_only=True) == (now,'RT123')
    snapshot['return_destination']='platform'
    assert mod.fetch(case,local_only=True) == (now,'')
    auth.revoked_at=now
    with pytest.raises(ValueError):
        mod.fetch(case,local_only=True)
    client.assert_not_called()


def test_same_revision_supplement(example):
    from apps.sales_management.services import upsert_normalized_refund
    user, order, ref, warehouse = example
    offer = dict(kind='REFUND',currency='PHP',amount='1.00')
    payload = dict(external_order_id=order.external_order_id, external_return_id='RET31',
        store_id=order.store_id, currency='PHP', refund_amount='2', raw_status='PROCESSING',
        normalized_status='processing', requested_at_utc=ref.requested_at_utc.isoformat(),
        updated_at_utc=ref.updated_at_utc.isoformat(),items=[])
    def update(ctx):
        obj = upsert_normalized_refund(tenant=user.tenant,source_run=ref.source_run,
                                       payload=dict(payload, return_context=ctx))
        obj.refresh_from_db()
        row={'platform':'shopee'}
        return_summary(obj,row)
        return row
    update(dict(buyer_masked='B***',buyer_offer=offer,reverse_number='REV'))
    row=update(dict(negotiation_omitted=True))
    assert row['buyer_offer']==offer and row['buyer_masked']=='B***' and row['reverse_legs'][0]['number']=='REV'
    assert not update(dict(buyer_offer=None)).get('buyer_offer')
    payload['updated_at_utc']=(ref.updated_at_utc+timedelta(seconds=1)).isoformat()
    assert 'reverse_legs' not in update({})


def test_tiktok_order_buyer_mask(example):
    _, order, _, _ = example
    order.source_details = {'buyer_id_masked':'***1234'}
    row = {'platform':'tiktok'}
    return_summary(order,row)
    assert row['buyer_id_masked']=='***1234'
    order.source_details = {'buyer_id_masked':'1234567'}
    row = {'platform':'tiktok'}
    return_summary(order,row)
    assert 'buyer_id_masked' not in row

def test_cold_scope(example):
    from django.db import connection
    from apps.sales_management.aftersales_api import tenant_cancellations
    user, order, refund, _ = example
    orders = type(order).objects.filter(tenant=user.tenant)
    cases = AftersalesCase.objects.filter(tenant=user.tenant)
    now = timezone.now()
    assert tenant_cancellations(orders.filter(store=order.store), cases, user.tenant_id, True, now) is None
    assert tenant_cancellations(orders, cases.none(), user.tenant_id, True, now) is None
    if connection.vendor == 'mysql':
        order.normalized_status = 'cancelled'
        order.save()
        rows = tenant_cancellations(orders, cases, user.tenant_id, True, now)
        if rows is not None:
            assert sum(row['n'] for row in rows) == 1
            assert rows[0]['platform_id'] == order.platform_id
        result = client_for(user).get(BASE, dict(unified=1, facets=1, hide_exempt=1))
        assert sum(sum(g['store_id'].values()) for g in result.json()['data']['facets'].values()) == 2


def test_unsafe_tracking_plan_uses_fallback(example):
    from django.db import connection
    from apps.sales_management.aftersales_api import tenant_cancellations
    if connection.vendor != 'mysql':
        pytest.skip('MySQL execution plans only')
    user, order, _, _ = example
    seen = []
    def stale(execute, sql, params, many, context):
        if 'idx_so_cancel_cover' in sql:
            assert sql.startswith('EXPLAIN ')
            seen.append(True)
            return execute("SELECT 1, 'UNION', '<derived4>', NULL, 'ALL', NULL, NULL, NULL, NULL", (), many, context)
        return execute(sql, params, many, context)
    with connection.execute_wrapper(stale):
        rows = tenant_cancellations(type(order).objects.filter(tenant=user.tenant),
                                   AftersalesCase.objects.filter(tenant=user.tenant), user.tenant_id, True, timezone.now())
    assert seen and rows is None
