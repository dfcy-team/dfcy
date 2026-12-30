from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from apps.sales_reviews.models import ProductReview, ReviewReply, ReviewSettings
from apps.sales_reviews.service import READ, MANAGE
from tests.test_sales_management import create_scope, user_for, grant, client_for

pytestmark = pytest.mark.django_db
BASE = "/api/internal/sales-management/reviews/"


@pytest.fixture
def setup():
    tenant, _, store, _ = create_scope("rev3")
    actor = user_for(tenant, "review_manager")
    grant(actor, READ)
    grant(actor, MANAGE)
    review = ProductReview.objects.create(store=store, shop="9", platform="shopee", stars=1, external_id="123",
                                          text="Bad", replied=False, posted=timezone.now())
    return client_for(actor), actor, store, review


def test_outbound_guard(setup):
    client, actor, store, row = setup
    with patch("apps.sales_reviews.service.client_for", side_effect=AssertionError), patch(
            "apps.integrations.feishu_delivery.enqueue_rule", side_effect=AssertionError):
        assert client.post(f"{BASE}{store.pk}/reply/", dict(id=row.pk, content="No"), format="json").status_code == 403
        assert not ReviewReply.objects.exists()


def test_scope(setup):
    client, actor, store, row = setup
    other = create_scope("external")[2]
    r = client.get(BASE, {"view": "issues", "stores": str(other.pk)})
    assert r.status_code == 403
    assert client.get(BASE, {"view": "issues"}).data["data"]["count"] == 1



def test_case_cycle_and_stats(setup):
    client, actor, store, row = setup
    def follow(operation, version):
        return client.post(f"{BASE}{store.pk}/follow/", dict(operation=operation, id=row.pk, version=version,
                           owner=actor.pk, note="test"), format="json")
    assert follow("assign", 0).status_code == 200
    assert follow("note", 0).status_code == 400
    assert follow("submit", 2).status_code == 200
    assert follow("resolve", 3).status_code == 200
    assert client.get(BASE, {"view": "issues"}).data["data"]["badge"] == 0
    assert follow("reopen", 4).status_code == 200
    data = client.get(BASE, {"view": "detail", "review": row.pk}).data["data"]
    assert data["issue"]["cycle"] == 2 and not data["card"]["delivery"]
    stats = client.get(BASE, {"view": "stats"}).data["data"]
    assert stats["total"] == stats["low"] == stats["products"]["count"] == 1
    assert sum(day["low"] for day in stats["trend"]) == 1
    assert not ReviewReply.objects.exists()


def test_config_and_trial(setup):
    client, actor, store, row = setup
    config = client.get(BASE, {"view": "config", "store": store.pk}).data["data"]
    config["alerts"].update(owner=actor.pk, severe=["broken"], auto_assign=True, enabled=True)
    config.update(text="ＢＲＯＫＥＮ", stars=5)
    result = client.post(f"{BASE}{store.pk}/trial/", config, format="json").data["data"]
    assert result["level"] == 1 and result["mode"] == "manual"
    assert not ReviewSettings.objects.exists()
    assert client.post(f"{BASE}{store.pk}/configure/", config, format="json").status_code == 200
    assert client.post(f"{BASE}{store.pk}/configure/", config, format="json").status_code == 400



def test_due_stages_dedup_and_recovery(setup):
    from apps.sales_reviews.alerts import DEFAULT, detect, scan_due, warning_at
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from apps.integrations.models import FeishuDelivery
    client, actor, store, row = setup
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, supervisor=actor.pk,
                  channels=["internal", "feishu"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    with patch("apps.integrations.feishu_delivery.enqueue_rule", side_effect=AssertionError):
        issue = detect(row, policy)
        assert detect(row, policy).pk == issue.pk
        events = ReviewEvent.objects.filter(kind="alert")
        assert events.count() == 2
        for i, (instant, name) in enumerate([
            (warning_at(issue), "即将超时"), (issue.due, "到期升级"),
            (issue.due+timedelta(hours=4), "超时提醒 1"),
            (issue.due+timedelta(hours=24), "超时24小时升级"),
            (issue.due+timedelta(hours=72), "超时提醒 18"),
        ]):
            with patch("apps.sales_reviews.alerts.timezone.now", return_value=instant):
                scan_due()
                scan_due()
                assert events.filter(action=name).count() == 2
                assert events.count() == 4+2*i
        assert not FeishuDelivery.objects.exists()
        assert not ReviewReply.objects.exists()


def test_stats_over_page_and_unknown(setup):
    client, actor, store, row = setup
    ProductReview.objects.bulk_create([
        ProductReview(store=store, shop="9", platform="shopee", stars=5, external_id=f"r{i}",
                      posted=row.posted, replied=None) for i in range(40)])
    stats = client.get(BASE, {"view": "stats"}).data["data"]
    assert stats["total"] == 41 and stats["good"] == stats["unknown"] == 40
    assert stats["unanswered"] == stats["low"] == 1
    for key in ["unanswered", "unknown"]:
        assert client.get(BASE, {"view": "list", "state": key}).data["data"]["count"] == stats[key]
    assert client.get(BASE, {"view": "list", "metric": "good", "page": 2}).data["data"]["count"] == 40
    assert client.get(BASE, {"view": "list", "mapped": 999}).data["data"]["count"] == 0


def test_read_only_cannot_see_notes_or_change_case(setup):
    client, actor, store, row = setup
    from apps.sales_reviews.models import ReviewEvent
    ReviewEvent.objects.create(store=store, review=row, actor=actor, kind="issue", action="内部备注",
                               data={"note": "private"}, status="working")
    reader = user_for(store.tenant, "reader")
    grant(reader, READ)
    client = client_for(reader)
    data = client.get(BASE, {"view": "detail", "review": row.pk}).data["data"]
    assert not data["manage"] and "staff" not in data and "card" not in data
    assert data["events"][0]["data"] == {}
    for action in ("sync", "preview", "follow", "configure", "reply", "trial", "assign", "history"):
        assert client.post(f"{BASE}{store.pk}/{action}/", {}, format="json").status_code == 403


def test_history_never_queues_outside_supported_range(setup):
    client, actor, store, row = setup
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async", side_effect=AssertionError):
        assert client.post(f"{BASE}{store.pk}/history/", {"start":"2020-01-01","end":"2020-01-02"},
                           format="json").status_code == 400


def test_risk_upgrade_keeps_notes_and_deadline(setup):
    from apps.sales_reviews.alerts import detect, DEFAULT
    client, actor, store, row = setup
    policy = dict(DEFAULT, negative=["broken"], severe=["fire"])
    row.stars, row.text = 5, "ＢＲＯＫＥＮ"
    issue = detect(row, policy)
    assert issue.level == 4
    row.text = "fire broken"
    raised = detect(row, policy)
    assert raised.pk == issue.pk and raised.level == 1 and raised.due < issue.due
    row.text = "broken"
    assert detect(row, policy).due == raised.due



def test_log_union_and_batch_versions(setup):
    client, actor, store, row = setup
    ReviewReply.objects.create(review=row, operator=actor, content="fixture", automatic=False, status="rejected")
    payload = dict(items=[dict(id=row.pk, version=0)], owner=actor.pk)
    assert client.post(f"{BASE}{store.pk}/assign/", payload, format="json").data["data"]["rows"][0]["state"] == "working"
    assert client.post(f"{BASE}{store.pk}/assign/", payload, format="json").data["data"]["rows"][0]["reason"]
    result = client.get(BASE, {"view": "logs"}).data["data"]
    assert result["count"] == 3 and result["rows"][-1]["data"]["content"] == "fixture"
    assert client.get(BASE, {"view": "logs", "kind": "reply"}).data["data"]["count"] == 1


def test_catalog_mapping_and_drill_are_consistent(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    client, actor, store, row = setup
    tenant = store.tenant
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU", product_name="Test")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="MATCH", product_name="Test")
    row.product, row.sku = "p1", "sku"
    row.save()
    ProductReview.objects.create(store=store, shop="9", platform="shopee", stars=5, external_id="second",
                                 posted=row.posted, product="p2", sku="sku", replied=False)
    for product in ["p1", "p2"]:
        PlatformProductDetail.objects.create(tenant=tenant, store=store, platform=store.platform,
            platform_product_id=product, platform_variant_id=product, platform_sku="sku", internal_sku=sku, title="Boot")
    products = client.get(BASE, {"view": "stats"}).data["data"]["products"]
    assert products["count"] == 1 and products["rows"][0]["avg"] == 3
    assert client.get(BASE, {"view": "list", "mapped": sku.pk}).data["data"]["count"] == 2
    assert client.get(BASE, {"view": "list", "q": "Boot"}).data["data"]["count"] == 2
    another = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="OTHER", product_name="Test")
    PlatformProductDetail.objects.create(tenant=tenant, store=store, platform=store.platform,
        platform_product_id="p1", platform_variant_id="extra", platform_sku="sku", internal_sku=another)
    assert client.get(BASE, {"view": "stats"}).data["data"]["products"]["count"] == 2
    assert client.get(BASE, {"view": "list", "mapped": sku.pk}).data["data"]["count"] == 1


@pytest.mark.parametrize("seconds,label", [
    (-1, "剩余不足1分钟"), (0, "已到期"), (1, "超时不足1分钟"),
    (59, "超时不足1分钟"), (60, "超时 1 分钟"),
])
def test_card_deadline(setup, seconds, label):
    from apps.sales_reviews.alerts import DEFAULT, detect, preview_card
    client, _, _, row = setup
    issue = detect(row, DEFAULT)
    now = issue.due + timedelta(seconds=seconds)
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=now):
        result = preview_card(row, issue, "demo")
        detail = client.get(BASE, {"view":"detail","review":row.pk}).data["data"]
        late = client.get(BASE, {"view":"issues","stage":"late"}).data["data"]
        rows = client.get(BASE, {"view":"list"}).data["data"]["rows"]
    assert detail["card"]["countdown"] == label
    assert rows[0]["issue"]["due"] == detail["issue"]["due"] == issue.due
    assert len(late["rows"]) == late["handoff"]["late"] == int(seconds >= 0)
    assert result["countdown"] == label
    assert result["receivable"] == 0 and not result["delivery"]


def test_scan_resumes_after_200_without_delivery(setup):
    from apps.sales_reviews.alerts import DEFAULT, scan_due
    from apps.sales_reviews.models import ReviewCase, ReviewPolicy, ReviewEvent
    from apps.integrations.models import FeishuDelivery
    _, actor, store, row = setup
    policy = dict(DEFAULT, enabled=True, channels=["feishu"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    now = timezone.now()
    ProductReview.objects.bulk_create([
        ProductReview(store=store, shop="9", platform="shopee", stars=1, external_id=f"batch-{n}", posted=now)
        for n in range(200)])
    ReviewCase.objects.bulk_create([
        ReviewCase(review=r, level=1, snapshot=policy, started=now-timedelta(hours=2), due=now, next_check=now)
        for r in ProductReview.objects.filter(store=store)])
    with patch("apps.integrations.feishu_delivery.enqueue_rule", side_effect=AssertionError):
        for expected in (200, 201, 201):
            scan_due()
            assert ReviewEvent.objects.filter(kind="alert", action="到期升级").values("review").distinct().count() == expected
    assert not FeishuDelivery.objects.exists() and not ReviewReply.objects.exists()


def test_transfer_excludes_old_recipient_then_revocation(setup):
    from apps.sales_reviews.alerts import DEFAULT, detect, stage_routes, transition
    from apps.sales_reviews.models import ReviewPolicy
    client, actor, store, row = setup
    other = user_for(store.tenant, "replacement")
    grant(other, READ)
    grant(other, MANAGE)
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, recipients=[actor.pk])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    issue = detect(row, policy)
    assert client.get(BASE, {"view": "issues", "mine": "1"}).data["data"]["count"] == 1
    issue = transition(row, actor, "assign", issue.version, other.pk)
    assert {r["id"] for r in stage_routes(issue, "即将超时")} == {other.pk}
    other.is_active = False
    other.save(update_fields=["is_active"])
    data = client.get(BASE, {"view": "issues", "stage": "unassigned"}).data["data"]
    assert data["rows"][0]["issue"]["owner_name"] == "需重新指派"


def test_reference_totals(setup):
    client, actor, store, row = setup
    row.delete()
    for n, stars in enumerate([5, 5, 5, 5, 4, 4, 3, 2, 1, 1]):
        ProductReview.objects.create(store=store, shop="9", platform="shopee", stars=stars, external_id=str(n),
                                     posted=timezone.now(), replied=None if n == 9 else n < 4)
    from apps.sales_reviews.alerts import DEFAULT, detect, transition
    low = ProductReview.objects.get(store=store, external_id="9")
    issue = detect(low, dict(DEFAULT, auto_assign=True, owner=actor.pk))
    for note in ("first", "second"):
        issue = transition(low, actor, "note", issue.version, note=note)
    data = client.get(BASE, {"view": "stats", "sort": "rate"}).data["data"]
    assert [data[k] for k in ("total", "avg", "good", "low", "unanswered", "unknown")] == [10, 3.5, 6, 4, 5, 1]
    for state, expected in {"reply_base":range(9), "sent":range(4), "open":range(4,9), "unknown":[9]}.items():
        result = client.get(BASE, dict(view="list", state=state, quick_counts="1")).data["data"]
        assert result["reply_counts"] == dict(sent=4, open=5, unknown=1, restricted=0, denominator=9)
        assert {item["id"] for item in result["rows"]} == set(ProductReview.objects.filter(
            store=store, external_id__in=list(map(str, expected))).values_list("pk", flat=True))
    date = timezone.localdate(issue.found).isoformat()
    params = dict(view="issues", date_field="found", start=date, end=date, stage="all")
    cohort = client.get(BASE, params).data["data"]["cohort"]
    assert cohort["total"] == 1 and cohort["done"] == 0
    transition(low, actor, "resolve", issue.version, note="done")
    closed = client.get(BASE, dict(params, stage="resolved")).data["data"]
    assert closed["cohort"]["total"] == closed["cohort"]["done"] == 1
    assert [r["id"] for r in closed["rows"]] == [low.pk]


def test_severe_escalation_previews_once_and_preserves_history(setup):
    from apps.sales_reviews.alerts import DEFAULT, detect, transition
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from apps.integrations.models import FeishuDelivery
    client, owner, store, row = setup
    supervisor = user_for(store.tenant, "supervisor")
    grant(supervisor, READ)
    grant(supervisor, MANAGE)
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=owner.pk, supervisor=supervisor.pk,
                  severe=["fire"], channels=["feishu"])
    ReviewPolicy.objects.create(store=store, editor=owner, alerts=policy)
    row.stars = 3
    row.save()
    issue = detect(row, policy)
    transition(row, owner, "note", issue.version, note="private")
    row.text = "fire"
    row.save()
    raised = detect(row, policy)
    assert detect(row, policy).version == raised.version
    assert raised.due == issue.started + timedelta(hours=2)
    assert raised.started == issue.started and raised.owner_id == owner.pk
    alerts = ReviewEvent.objects.filter(kind="alert", action="严重投诉升级")
    assert sorted(alerts.values_list("data__id", flat=True)) == sorted([owner.pk, supervisor.pk])
    assert ReviewEvent.objects.filter(action="内部备注", data__note="private").count() == 1
    assert not FeishuDelivery.objects.exists() and not ReviewReply.objects.exists()


def test_handoff_counts_match_filters_and_logs_hide_contacts(setup):
    from apps.sales_reviews.alerts import DEFAULT, detect, transition
    client, actor, store, row = setup
    row.posted -= timedelta(days=2)
    row.save()
    issue = detect(row, DEFAULT)
    transition(row, actor, "note", issue.version, note="test@example.invalid +12345678900")
    data = client.get(BASE, {"view": "issues", "stage": "late24"}).data["data"]
    assert data["count"] == data["handoff"]["late24"] == 1
    assert data["handoff"]["oldest"] >= 46 * 60
    logs = client.get(BASE, {"view": "logs"}).data["data"]
    assert "example.invalid" not in str(logs) and "12345678900" not in str(logs)


def test_scoped_deep_links_and_feishu_admin(setup):
    from tests.test_sales_management import DataScope
    from apps.masterdata.models import StoreMaster
    client, actor, store, row = setup
    other = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="other",
                                       name="Other", country_code="PH", currency="PHP", timezone="Asia/Manila")
    limited = user_for(store.tenant, "limited")
    for code in (READ, MANAGE):
        grant(limited, code, DataScope.ScopeType.CUSTOM, {"store_ids": [str(store.pk)]})
    restricted = client_for(limited)
    for shop in (other, create_scope("outside")[2]):
        secret = ProductReview.objects.create(store=shop, shop="10", platform="shopee", stars=1,
                                               external_id="888", posted=timezone.now(), text="hidden review")
        response = restricted.get(BASE, {"view": "detail", "review": secret.pk})
        assert response.status_code == 404 and "hidden review" not in str(response.data)
        for view in ("list", "issues", "stats", "logs"):
            assert restricted.get(BASE, {"view": view, "stores": str(shop.pk)}).status_code == 403
    assert not restricted.get(BASE, {"view": "detail", "review": row.pk}).data["data"]["manage_feishu"]
    from tests.test_sales_management import Role, UserRole
    role = Role.objects.create(tenant=store.tenant, code="integration_admin", name="Integration administrator")
    UserRole.objects.create(tenant=store.tenant, user=actor, role=role)
    assert client.get(BASE, {"view": "detail", "review": row.pk}).data["data"]["manage_feishu"]
    assert client.get(BASE, {"view": "config", "store": store.pk}).data["data"]["manage_feishu"]


def test_current_owner_handoff_and_subscriber_roles(setup):
    from apps.sales_reviews.alerts import DEFAULT, detect, stage_routes, transition, scan_due
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    client, actor, store, row = setup
    new = user_for(store.tenant, "next_owner")
    lead = user_for(store.tenant, "lead")
    for user in (new, lead):
        grant(user, READ)
        grant(user, MANAGE)
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, supervisor=lead.pk,
                  channels=["feishu"], recipients=[lead.pk, actor.pk])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    issue = detect(row, policy)
    deadline = issue.due
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=deadline-timedelta(minutes=24)):
        scan_due()
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=deadline-timedelta(minutes=10)):
        issue = transition(row, actor, "assign", issue.version, new.pk)
    assert issue.due == deadline
    assert [r["id"] for r in stage_routes(issue, "转交")] == [new.pk]
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=deadline):
        scan_due()
        scan_due()
    by_id = {event.data["id"]: event.data["role"] for event in ReviewEvent.objects.filter(action="到期升级")}
    assert by_id == {new.pk: "当前负责人", lead.pk: "指定接收人 / 主管 · 到期升级"}
    new.is_active = False
    new.save(update_fields=["is_active"])
    detail = client.get(BASE, {"view": "detail", "review": row.pk}).data["data"]
    assert detail["card"]["owner_name"] == "需重新指派"
    assert new.pk not in [u["id"] for u in detail["staff"]]
    issue = transition(row, actor, "assign", issue.version, lead.pk)
    assert issue.due == deadline and issue.owner_id == lead.pk
    assert not ReviewReply.objects.exists()
