import pytest
from rest_framework.test import APIClient
from apps.accounts.models import CustomUser
from apps.tenants.models import Tenant
from apps.permissions.models import Role, Permission, DataScope, UserRole
from apps.masterdata.models import PlatformMaster, StoreMaster, WarehouseMaster
from apps.influencers.models import Influencer, InfluencerProfile, OutreachTask, SampleFulfillment, SampleItem
from apps.influencers.scopes import filter_queryset, allowed_countries

pytestmark = pytest.mark.django_db
ROOT = '/api/internal/influencers/'


@pytest.fixture
def scoped():
    tenant = Tenant.objects.create(code='country-scope', name='Country scope')
    user = CustomUser.objects.create_user(username='country-editor', tenant=tenant, user_type='internal')
    role = Role.objects.create(tenant=tenant, code='country-editor', name='Country editor')
    codes = ['influencers.view', 'influencers.manage', 'influencers.outreach.view',
             'influencers.outreach.manage', 'influencers.fulfillment.view', 'influencers.fulfillment.manage', 'influencers.catalog.view']
    for code in codes:
        p, _ = Permission.objects.get_or_create(code=code, defaults={'name': code, 'module': 'influencers', 'action': code.rsplit('.', 1)[-1]})
        role.permissions.add(p)
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    platform = PlatformMaster.objects.create(tenant=tenant, code='tk', name='TikTok')
    other_platform = PlatformMaster.objects.create(tenant=tenant, code='sh', name='Shopee')
    warehouse = WarehouseMaster.objects.create(tenant=tenant, code='ph', name='PH', country_code='PH', warehouse_type='third_party')
    outside_warehouse = WarehouseMaster.objects.create(tenant=tenant, code='th', name='TH', country_code='TH', warehouse_type='third_party', service_platform=platform)
    scope = DataScope.objects.create(tenant=tenant, role=role, scope_type='custom', config={'platform_ids': [platform.pk], 'warehouse_ids': [warehouse.pk]})
    store = StoreMaster.objects.create(tenant=tenant, platform=platform, code='ph', name='PH', country_code='PH')
    outside_store = StoreMaster.objects.create(tenant=tenant, platform=platform, code='th', name='TH', country_code='TH')
    cross_platform_store = StoreMaster.objects.create(tenant=tenant, platform=other_platform, code='shph', name='Shopee PH', country_code='PH')
    creators = []
    for i, (market, platform_name) in enumerate([('菲律宾', 'tiktok'), ('PH', 'shopee'), ('泰国', 'tiktok'), ('', 'tiktok'), ('MY、PH', 'tiktok')]):
        row = Influencer.objects.create(tenant=tenant, code=f'c{i}', name=f'C{i}', platform=platform_name)
        InfluencerProfile.objects.create(tenant=tenant, influencer=row, market=market)
        creators.append(row)
    client = APIClient(); client.force_authenticate(user)
    return locals()


def test_archives_share_country_not_platform_and_unknown_market_hidden(scoped):
    d = scoped
    assert allowed_countries(d['user'], 'influencers.view') == {'PH'}
    assert set(filter_queryset(d['user'], Influencer.objects.all(), 'influencers.view').values_list('pk', flat=True)) == {d['creators'][i].pk for i in (0, 1, 4)}
    response = d['client'].get(ROOT)
    assert response.status_code == 200, response.data
    assert {r['id'] for r in response.data['data']['results']} == {d['creators'][i].pk for i in (0, 1, 4)}
    for i in (2, 3):
        assert d['client'].get(f'{ROOT}{d["creators"][i].pk}/').status_code == 404
        assert d['client'].patch(f'{ROOT}{d["creators"][i].pk}/', {'name': 'blocked'}, format='json').status_code == 404


def test_all_scope_unchanged_and_no_cross_tenant(scoped):
    d = scoped; d['scope'].scope_type = 'all'; d['scope'].config = {}; d['scope'].save()
    other = Tenant.objects.create(code='other-country', name='Other')
    Influencer.objects.create(tenant=other, code='secret', name='Secret', platform='tiktok')
    assert filter_queryset(d['user'], Influencer.objects.all(), 'influencers.view').count() == 5


def test_operational_records_keep_platform_store_and_warehouse_limits(scoped):
    d = scoped
    tasks = []
    for n, store in enumerate([d['store'], d['outside_store'], d['cross_platform_store']]):
        tasks.append(OutreachTask.objects.create(tenant=d['tenant'], task_no=f't{n}', store=store, owner=d['user'], dispatcher=d['user']))
    visible = filter_queryset(d['user'], OutreachTask.objects.all(), 'influencers.outreach.view')
    assert list(visible.values_list('pk', flat=True)) == [tasks[0].pk]
    for path in ('outreach-tasks/', 'sample-fulfillments/', 'sample-fulfillment-options/', 'outreach-task-options/'):
        r = d['client'].get(ROOT + path)
        assert r.status_code == 200, (path, r.data)
    assert d['client'].get(f'{ROOT}outreach-tasks/{tasks[1].pk}/').status_code == 404
    for n, warehouse in enumerate([d['warehouse'], d['outside_warehouse']]):
        f = SampleFulfillment.objects.create(tenant=d['tenant'], fulfillment_no=f'f{n}', request_key=f'r{n}', request_hash='test', influencer=d['creators'][0], store=d['store'], owner=d['user'])
        SampleItem.objects.create(tenant=d['tenant'], fulfillment=f, warehouse=warehouse, site_code='PH', requested_sku='SKU', quantity=1)
    r = d['client'].get(ROOT + 'sample-fulfillments/')
    assert r.status_code == 200, r.data
    assert [row['fulfillment_no'] for row in r.data['data']['results']] == ['f0']


def test_archive_evidence_only_visible_samples(scoped):
    from apps.influencers.archive_facts import enrich_archives
    from apps.influencers.services import transition_sample_fulfillment

    d = scoped
    creator = d["creators"][0]
    rows = [{"id": creator.pk}]
    for index, store in enumerate([d["outside_store"], d["store"], d["store"]]):
        sample = SampleFulfillment.objects.create(
            tenant=d["tenant"], fulfillment_no=f"history-{index}", request_key=f"history-{index}",
            request_hash="test", influencer=creator, store=store, owner=d["user"],
        )
        if index == 1:
            transition_sample_fulfillment(user=d["user"], fulfillment=sample, status="cancelled",
                                          expected_version=sample.version, reason="test", confirm_terminal=True)
        enrich_archives(d["user"], rows)
        assert rows[0]["has_valid_sample"] is (index == 2)
        assert not rows[0]["has_settled_order"]
        assert rows[0]["account_fetched_at"] is None


def test_archive_order_snapshot_flags_are_scoped_live_and_batched(scoped):
    from types import SimpleNamespace

    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone

    from apps.influencers.archive_facts import enrich_archives
    from apps.influencers.models import BdOrderAttributionSnapshot, BdSampleAttributionSnapshot
    from apps.influencers.settlement import SETTLED, TO_SETTLE
    from tests.test_bd_settlement_rule import attribution, fact

    tenant, user = scoped["tenant"], scoped["user"]
    first, second = scoped["creators"][:2]

    def add_order(creator, store, name, status):
        fulfillment = SampleFulfillment.objects.create(
            tenant=tenant, fulfillment_no=name, request_key=name, request_hash="test",
            influencer=creator, store=store, owner=user,
        )
        sample = BdSampleAttributionSnapshot.objects.create(
            tenant=tenant, fulfillment=fulfillment, owner=user, influencer=creator, store=store,
            shop_abbr=store.code, site=store.country_code, sampled_at=timezone.now(),
            sample_status=fulfillment.status, currency="PHP", pricing_status="pending",
        )
        order = fact(tenant, name=name, settlement_status=status)
        attribution(SimpleNamespace(tenant=tenant, sample=sample), order)
        return order

    add_order(first, scoped["outside_store"], "hidden", SETTLED)
    pending = add_order(first, scoped["store"], "pending", TO_SETTLE)
    add_order(second, scoped["store"], "paid", SETTLED)
    rows = [{"id": first.pk}, {"id": second.pk}]
    with CaptureQueriesContext(connection) as queries:
        enrich_archives(user, rows)
    probes = [q["sql"] for q in queries if BdOrderAttributionSnapshot._meta.db_table in q["sql"]]
    assert len(probes) == 1
    assert "EXISTS" in probes[0].upper()
    assert [r["has_settled_order"] for r in rows] == [False, True]

    pending.settlement_status = SETTLED
    pending.save(update_fields=["settlement_status"])
    enrich_archives(user, rows)
    assert [r["has_settled_order"] for r in rows] == [True, True]
    pending.fully_returned = "yes"
    pending.save(update_fields=["fully_returned"])
    enrich_archives(user, rows)
    assert [r["has_settled_order"] for r in rows] == [False, True]


def test_market_sales_and_bulk_handles_respect_country_scope(scoped):
    d = scoped
    client = d["client"]
    local, foreign = d["creators"][0], d["creators"][2]
    for creator, store, handle in ((local, d["store"], "auditable"), (foreign, d["outside_store"], "hidden")):
        creator.handle = handle
        creator.save()
        SampleFulfillment.objects.create(
            tenant=d["tenant"], fulfillment_no=handle, request_key=handle, request_hash="test",
            influencer=creator, store=store, owner=d["user"],
        )
    result = client.get(ROOT + "sample-fulfillments/", {"creator_handles": "@auditable,hidden"})
    assert result.data["data"]["unmatched_creator_handles"] == ["hidden"]
    assert result.data["data"]["count"] == 1
    assert client.get(f"{ROOT}{foreign.pk}/market-sales/").status_code == 404
    local_url = f"{ROOT}{local.pk}/market-sales/"
    result = client.get(local_url)
    assert result.status_code == 200, result.data
    assert result.data["data"]["products"] == []
    assert client.patch(local_url, {"store_id": d["outside_store"].pk, "product_id": "1",
                                    "style": "test", "version": 0}, format="json").status_code == 400


def test_sample_orders_exact_scoped_filter(scoped):
    from apps.influencers.services import soft_delete_sample_fulfillment
    d = scoped
    numbers = ['00587094321098765432', 'TK-AB_12', '005870943210987654321', 'outside', 'deleted']
    for n, number in enumerate(numbers):
        f = SampleFulfillment.objects.create(
            tenant=d['tenant'], fulfillment_no=f'F{n}', request_key=f'R{n}', request_hash='test',
            sample_order_no=number, external_product_id=numbers[0],
            influencer=d['creators'][0], store=d['store'], owner=d['user'],
        )
        SampleItem.objects.create(tenant=d['tenant'], fulfillment=f, site_code='PH', requested_sku='SKU',
                                  quantity=1, warehouse=d['outside_warehouse'] if n == 3 else d['warehouse'])
        if n == 4:
            soft_delete_sample_fulfillment(user=d['user'], fulfillment=f, expected_version=f.version)
    url = ROOT + 'sample-fulfillments/'
    query = ','.join([numbers[0], numbers[1], numbers[0], 'outside', 'deleted', 'F2'])
    response = d['client'].get(url, {'sample_order_nos': query, 'page_size': 1})
    assert response.status_code == 200, response.data
    data = response.data['data']
    assert data['count'] == 2
    assert data['unmatched_order_nos'] == ['outside', 'deleted', 'F2']
    for invalid in ('', '1,,2', '5.87094E+17', ','.join(map(str, range(101)))):
        assert d['client'].get(url, {'sample_order_nos': invalid}).status_code == 400


def test_send_counts_only_after_task_scope_check(scoped, monkeypatch):
    d = scoped
    d['platform'].platform_type = 'tiktok'
    d['platform'].save()
    seen = []

    def counts(task):
        seen.append(task.pk)
        return {'invite': 0, 'message': 8, 'total': 8}

    monkeypatch.setattr('apps.influencers.outreach_sends.send_counts', counts)
    for key, expected in [('outside_store', 404), ('store', 200)]:
        task = OutreachTask.objects.create(tenant=d['tenant'], task_no=key, store=d[key],
                                           owner=d['user'], dispatcher=d['user'], external_product_id='123456')
        response = d['client'].get(f'{ROOT}outreach-tasks/{task.pk}/')
        assert response.status_code == expected
    assert seen == [task.pk]
    assert response.data['data']['send_counts'] == {'invite': 0, 'message': 8, 'total': 8}


def test_profile_write_requires_authorized_market_and_cannot_reassign(scoped):
    d = scoped
    for market in ('', 'TH', 'PH、TH'):
        r = d['client'].post(ROOT, {'code': 'new', 'name': 'New', 'platform': 'shopee', 'profile': {'market': market}}, format='json')
        assert r.status_code == 400, r.data
    r = d['client'].post(ROOT, {'code': 'new', 'name': 'New', 'platform': 'shopee', 'profile': {'market': 'PH'}}, format='json')
    assert r.status_code == 201, r.data
    row = d['creators'][0]
    r = d['client'].patch(f'{ROOT}{row.pk}/', {'profile': {'market': 'TH'}}, format='json', HTTP_IF_MATCH=row.updated_at.isoformat())
    assert r.status_code == 400, r.data
    row.profile.refresh_from_db(); assert row.profile.market == '菲律宾'


def test_no_action_or_no_warehouse_does_not_grant_access(scoped):
    d = scoped
    d['role'].permissions.remove(Permission.objects.get(code='influencers.view'))
    assert d['client'].get(ROOT).status_code == 403
    d['scope'].config = {'platform_ids': [d['platform'].pk]}; d['scope'].save()
    assert d['client'].get(ROOT + 'sample-fulfillments/').status_code == 403


def test_empty_market_sample_link_is_limited_to_the_selected_store_and_draft(scoped):
    d = scoped
    creator = d['creators'][3]
    creator.handle = 'abgchikshop'
    creator.save()
    client = d['client']
    url = ROOT + 'sample-fulfillments/'
    args = {'nickname': creator.handle, 'store_id': d['store'].pk, 'request_key': 'sample-key'}
    result = client.post(ROOT + 'resolve/', args, format='json')
    assert result.status_code == 200, result.data
    link = result.data['data']['sample_link']
    assert result.data['data']['id'] == creator.pk
    body = {'store': d['store'].pk, 'link_type': 'YYJL', 'external_product_id': '123456',
            'influencer': creator.pk, 'sample_link': link, 'product_name_snapshot': 'Sample'}

    def submit(key='sample-key', **changes):
        return client.post(url, {**body, **changes}, format='json', HTTP_IDEMPOTENCY_KEY=key)

    assert submit(sample_link='').status_code == 403
    assert submit(sample_link=link + 'x').status_code == 400
    assert submit('other-key').status_code == 403
    assert submit(store=d['outside_store'].pk).status_code == 403
    assert submit(influencer=d['creators'][2].pk).status_code == 403
    assert not SampleFulfillment.objects.filter(influencer=creator).exists()
    result = submit()
    assert result.status_code == 201, result.data
    assert submit().status_code == 200
    assert SampleFulfillment.objects.filter(influencer=creator).count() == 1
    assert Influencer.objects.filter(tenant=d['tenant'], handle=creator.handle).count() == 1
    creator.profile.refresh_from_db()
    assert creator.profile.market == ''
    assert client.get(f'{ROOT}{creator.pk}/').status_code == 404
    creator.profile.market = 'TH'
    creator.profile.save()
    assert submit().status_code == 403


def test_nickname_draft_requires_permitted_store_and_gets_country(scoped):
    d = scoped
    r = d['client'].post(ROOT + 'resolve/', {'nickname': 'Country draft'}, format='json')
    assert r.status_code == 400, r.data
    r = d['client'].post(ROOT + 'resolve/', {'nickname': 'Country draft', 'store_id': d['outside_store'].pk}, format='json')
    assert r.status_code == 404, r.data
    r = d['client'].post(ROOT + 'resolve/', {'nickname': 'Country draft', 'store_id': d['store'].pk}, format='json')
    assert r.status_code == 201, r.data
    assert InfluencerProfile.objects.get(influencer_id=r.data['data']['id']).market == 'PH'


def test_task_target_list_detail_and_progress_use_same_country_scope(scoped):
    from apps.influencers.models import OutreachTarget
    d = scoped
    task = OutreachTask.objects.create(tenant=d['tenant'], task_no='mixed', store=d['store'], owner=d['user'], dispatcher=d['user'])
    for i in (0, 2):
        OutreachTarget.objects.create(tenant=d['tenant'], task=task, influencer=d['creators'][i])
    detail = d['client'].get(f'{ROOT}outreach-tasks/{task.pk}/')
    progress = d['client'].get(f'{ROOT}outreach-tasks/{task.pk}/progress/')
    targets = d['client'].get(f'{ROOT}outreach-tasks/{task.pk}/targets/')
    assert detail.status_code == progress.status_code == targets.status_code == 200
    assert detail.data['data']['linked_count'] == progress.data['data']['linked_count'] == 1
    assert len(targets.data['data']['results']) == 1
    rows = d['client'].get(ROOT + 'outreach-tasks/').data['data']['results']
    assert rows[0]['linked_count'] == 1


@pytest.mark.parametrize("handle", ["", "country.th"])
def test_resolve_unions_independent_manage_countries_without_granting_writes(scoped, handle):
    d = scoped
    fulfillment = Permission.objects.get(code='influencers.fulfillment.manage')
    d['role'].permissions.remove(fulfillment)
    role = Role.objects.create(tenant=d['tenant'], code='th-fulfillment', name='TH fulfillment')
    role.permissions.add(fulfillment)
    UserRole.objects.create(tenant=d['tenant'], user=d['user'], role=role)
    DataScope.objects.create(tenant=d['tenant'], role=role, scope_type='custom', config={
        'store_ids': [d['outside_store'].pk], 'warehouse_ids': [d['outside_warehouse'].pk],
    })
    row = d['creators'][2]
    row.handle = handle
    row.save()
    sample = SampleFulfillment.objects.create(tenant=d['tenant'], fulfillment_no='th-visible',
        request_key='th-visible', request_hash='test', influencer=row, store=d['outside_store'], owner=d['user'])
    SampleItem.objects.create(tenant=d['tenant'], fulfillment=sample, warehouse=d['outside_warehouse'],
        site_code='TH', requested_sku='SKU', quantity=1)
    for index in (0, 2):
        result = d['client'].get(ROOT + 'resolve/', {'q': d['creators'][index].name})
        assert result.status_code == 200, result.data
        assert [r['id'] for r in result.data['data']['results']] == [d['creators'][index].pk]
        if index == 2:
            assert 'pending' in result.data['data']['results'][0]['open_sample_statuses']
    # Selecting a TH creator is allowed by fulfillment; editing that archive
    # still uses the independently scoped PH profile-manage grant.
    result = d['client'].patch(f'{ROOT}{row.pk}/', {'name': 'Denied'}, format='json')
    assert result.status_code == 404
    draft = d['client'].post(ROOT + 'resolve/', {'nickname': 'TH new draft', 'store_id': d['outside_store'].pk}, format='json')
    assert draft.status_code == 201, draft.data
    result = d['client'].get(ROOT + 'resolve/', {'q': 'TH new draft'})
    assert [r['id'] for r in result.data['data']['results']] == [draft.data['data']['id']]
    mixed = Influencer.objects.create(tenant=d['tenant'], code='mixed', name='Mixed country', platform='tiktok', handle='mixed.country')
    InfluencerProfile.objects.create(tenant=d['tenant'], influencer=mixed, market='TH')
    mixed_sample = SampleFulfillment.objects.create(tenant=d['tenant'], fulfillment_no='mixed',
        request_key='mixed', request_hash='test', influencer=mixed, store=d['store'], owner=d['user'])
    SampleItem.objects.create(tenant=d['tenant'], fulfillment=mixed_sample, warehouse=d['outside_warehouse'],
        site_code='PH', requested_sku='SKU', quantity=1)
    result = d['client'].get(ROOT + 'resolve/', {'q': mixed.name})
    assert result.data['data']['results'][0]['open_sample_statuses'] == []
    role.permissions.remove(fulfillment)
    result = d['client'].get(ROOT + 'resolve/', {'q': row.name})
    assert result.status_code == 200 and result.data['data']['results'] == []
