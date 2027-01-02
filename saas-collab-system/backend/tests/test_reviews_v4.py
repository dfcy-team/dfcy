from datetime import datetime, timedelta, timezone

import pytest

from apps.sales_reviews.alerts import DEFAULT, detect, phase, warning_at
from tests.test_reviews_v3 import setup  # noqa: F401

BJ = timezone(timedelta(hours=8))
FRIDAY = datetime(2026, 12, 25, 17, 30, tzinfo=BJ)
WORK = dict(days=[1, 2, 3, 4, 5], slots=[["09:00", "18:00"]], holidays=[], extra=[])
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("changes,day", [({}, 28), ({"holidays": ["2026-12-28"]}, 29),
                                         ({"extra": ["2026-12-26"]}, 26)])
def test_calendar(setup, changes, day):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.posted = FRIDAY - timedelta(days=1)
    row.stars = 1
    issue = detect(row, dict(DEFAULT, calendar={**WORK, **changes}))
    assert issue.started == FRIDAY
    assert issue.due == FRIDAY.replace(day=day, hour=10)
    assert warning_at(issue) == issue.due - timedelta(minutes=24)
    assert phase(issue, issue.due)[0] == "到期升级"
    assert phase(issue, issue.due + timedelta(hours=4))[0] == "超时提醒 1"


@pytest.mark.parametrize("stars,text,hours", [(5, "urgent", 1), (1, "", 2), (2, "", 4),
                                               (3, "", 8), (5, "bad", 8)])
def test_priority(setup, stars, text, hours):
    row = setup[-1]
    row.first_seen_at = FRIDAY.replace(hour=10, minute=0)
    row.posted = row.first_seen_at - timedelta(days=1)
    row.stars, row.text = stars, text
    issue = detect(row, dict(DEFAULT, negative=["bad"], severe=["urgent"]))
    assert issue.due == row.first_seen_at + timedelta(hours=hours)
    assert row.stars == stars


def test_history_and_neutral(setup):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.imported_history = True
    row.stars = 1
    assert detect(row, DEFAULT, historical=True) is None
    row.imported_history = False
    row.stars = 3
    assert detect(row, dict(DEFAULT, stars=[1, 2])) is None


def test_calendar_snapshot(setup):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.stars = 1
    original = detect(row, dict(DEFAULT, calendar=WORK))
    changed = dict(DEFAULT, hours=[1, 2, 3, 4])
    assert detect(row, changed).due == original.due
    row.pk = None
    row.external_id = "9999888"
    row.save()
    assert detect(row, changed).due == FRIDAY + timedelta(hours=1)


def test_calendar_boundaries():
    from apps.sales_reviews.workspace import CalendarInput
    from apps.sales_reviews.worktime import advance
    for slots in ([], [["09:00", "09:00"]], [["22:00", "03:00"], ["02:00", "07:00"]]):
        assert not CalendarInput(data=dict(WORK, slots=slots)).is_valid()
    overnight = CalendarInput(data=dict(WORK, slots=[["22:00", "03:00"]]))
    assert overnight.is_valid()
    assert advance(FRIDAY, timedelta(hours=4), overnight.validated_data) == FRIDAY.replace(
        day=26, hour=2, minute=0)


def test_neutral_drill_and_open_scope(setup):
    from apps.sales_reviews.models import ReviewPolicy
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    row.stars = 3
    row.first_seen_at = FRIDAY
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts={"stars": [1, 2], "good": [4, 5]})
    stats = client.get(BASE, {"view": "stats"}).data["data"]
    assert stats["low"] == stats["good"] == stats["open"] == 0
    assert len(stats["trend"]) == 30
    for metric, expected in (("neutral", 1), ("good", 0), ("low", 0)):
        assert client.get(BASE, {"view": "list", "metric": metric}).data["data"]["count"] == expected


def test_workday_escalation(setup):
    from unittest.mock import patch
    from apps.sales_reviews.alerts import scan_due
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewReply
    actor, store, row = setup[1:]
    policy = dict(DEFAULT, calendar=WORK, enabled=True, recipients=[actor.pk])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.first_seen_at = FRIDAY
    row.stars = 1
    row.save()
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=FRIDAY):
        issue = detect(row, policy)
    at = FRIDAY.replace(day=30, hour=16, minute=30)
    from apps.sales_reviews.workspace import priority
    from apps.sales_reviews.models import ProductReview
    pending = priority(ProductReview.objects.filter(pk=row.pk))
    assert not pending.filter(escalation_at__lt=at).exists()
    assert pending.filter(escalation_at=at).exists()
    assert phase(issue, at - timedelta(seconds=1))[0] == "超时提醒 5"
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=at):
        scan_due()
        scan_due()
    events = ReviewEvent.objects.filter(kind="alert").exclude(action="首次预警")
    assert list(events.values_list("action", "status")) == [("超时24小时升级", "preview")]
    assert not ReviewReply.objects.exists()


def test_date_source_and_quick_filters(setup):
    from tests.test_reviews_v3 import BASE
    client, _, _, row = setup
    row.first_seen_at = FRIDAY.replace(hour=0, minute=0)
    row.posted = row.first_seen_at - timedelta(seconds=1)
    row.text = "urgent"
    row.stars = 5
    row.images = ["https://example.invalid/photo.jpg"]
    row.save()
    detect(row, dict(DEFAULT, severe=["urgent"]))

    def count(**params):
        return client.get(BASE, dict(view="list", **params)).data["data"]["count"]

    stats = client.get(BASE, {"view": "stats", "start": "2026-12-25", "end": "2026-12-25"}).data["data"]
    assert stats["total"] == 0
    assert stats["open"] == stats["badge"] == 1
    assert count(start="2026-12-25") == 0
    assert count(start="2026-12-25", date_field="first_seen") == 1
    assert count(end="2026-12-24", date_field="first_seen") == 0
    assert count(metric="good", quick="risk", content="images") == 1
    assert count(quick="open", content="text") == 1
    assert count(content="empty") == count(metric="low") == 0


def test_weighted_spu_and_unknown_variant(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ProductReview
    from tests.test_reviews_v3 import BASE
    client, _, store, row = setup
    tenant = store.tenant
    second = StoreMaster.objects.create(tenant=tenant, platform=store.platform, code="other", name="other",
                                        country_code="PH", currency="PHP", timezone="Asia/Manila")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="WEIGHT", product_name="Test")
    row.product, row.sku = "p", "small"
    row.save()
    for shop, code in [(store, "small"), (second, "large")]:
        sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code=code, product_name="Test")
        PlatformProductDetail.objects.create(tenant=tenant, store=shop, platform=shop.platform,
            platform_product_id="p", platform_variant_id=code, platform_sku=code, internal_sku=sku)
    for i in range(3):
        ProductReview.objects.create(store=second, product="p", sku="large", posted=row.posted,
                                     external_id=str(i), shop="other", platform="shopee", stars=5)
    def products(group):
        return client.get(BASE, {"view": "stats", "group": group}).data["data"]["products"]["rows"]
    result = products("spu")
    assert len(result) == 1 and result[0]["avg"] == 4
    assert len(result[0]["variants"]) == 2
    assert client.get(BASE, {"view": "list", "spu": spu.pk}).data["data"]["count"] == 4
    assert len(products("sku")) == 2
    ProductReview.objects.create(store=second, product="p", sku="", posted=row.posted,
                                 external_id="unknown", shop="other", platform="shopee", stars=2)
    assert sum(x["total"] for x in products("spu")) == 5
    assert sum(x["total"] for x in products("unmapped")) == 1
    assert len(products("platform")) == 2


def test_supervisor_stages_and_repeat_recovery(setup):
    from unittest.mock import patch
    from apps.sales_reviews.alerts import scan_due, stage_routes
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from tests.test_reviews_v3 import user_for, grant, READ, MANAGE
    _, actor, store, row = setup
    lead = user_for(store.tenant, "lead")
    for permission in (READ, MANAGE):
        grant(lead, permission)
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, supervisor=lead.pk, severe=["danger"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.first_seen_at = FRIDAY.replace(hour=10, minute=0)
    row.save()
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=row.first_seen_at):
        issue = detect(row, policy)
    for stage in ("首次预警", "指派", "转交", "即将超时", "超时提醒 1"):
        assert [r["id"] for r in stage_routes(issue, stage)] == [actor.pk]
    for stage in ("到期升级", "超时24小时升级", "严重投诉升级"):
        assert {r["id"] for r in stage_routes(issue, stage)} == {actor.pk, lead.pk}
    issue.reasons.append("danger")
    assert {r["id"] for r in stage_routes(issue, "首次预警")} == {actor.pk, lead.pk}
    for seconds, expected in [(-1441, "首次预警"), (-1440, "即将超时"), (0, "到期升级"),
                              (14400, "超时提醒 1"), (86400, "超时24小时升级")]:
        now = issue.due + timedelta(seconds=seconds)
        assert phase(issue, now)[0] == expected
        with patch("apps.sales_reviews.alerts.timezone.now", return_value=now):
            scan_due()
            scan_due()
        previews = ReviewEvent.objects.filter(kind="alert", action=expected, status="preview")
        assert previews.count() == (2 if "升级" in expected else 1)
    assert not ReviewEvent.objects.filter(action="超时提醒 6").exists()


def test_configured_escalation_and_reopen(setup):
    from unittest.mock import patch
    from apps.sales_reviews.alerts import transition
    from apps.sales_reviews.models import ReviewPolicy
    _, actor, store, row = setup
    policy = dict(DEFAULT, auto_assign=True, owner=actor.pk, escalation_hours=6)
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.first_seen_at = FRIDAY
    issue = detect(row, policy)
    assert issue.escalation_at == issue.due + timedelta(hours=6)
    issue = transition(row, actor, "submit", issue.version)
    assert phase(issue, issue.due)[0] == "到期升级"
    assert phase(issue, issue.escalation_at)[0] == "超时6小时升级"
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=issue.escalation_at):
        done = transition(row, actor, "resolve", issue.version, note="completed")
        assert done.next_check is None
        new = transition(row, actor, "reopen", done.version)
        assert new.cycle == issue.cycle + 1
        assert new.started == issue.escalation_at and new.due == new.started + timedelta(hours=2)


def test_video_filter_and_safe_origin(setup):
    from apps.sales_reviews.platforms import video_urls
    from tests.test_reviews_v3 import BASE
    client, _, _, row = setup
    params = dict(view="list", content="videos")
    assert client.get(BASE, params).data["data"]["count"] == 0
    trusted = "https://test.susercontent.com/clip.mp4"
    row.videos = video_urls([trusted, {"video_url": trusted}, "https://example.invalid/a", "file:///x"])
    row.save()
    assert client.get(BASE, params).data["data"]["rows"][0]["videos"] == [trusted]


@pytest.mark.parametrize("rule,before,after", [
    ("集中差评", [1]*2, [1]*3), ("持续差评", [2]*4, [2]*5),
    ("差评率异常", [1]+[5]*9, [1]*2+[5]*8),
    ("低评分", [4]*50+[5]*50, [4]*51+[5]*49),
    ("评分下降", [4]*29+[5]*71, [4]*30+[5]*70),
    ("同类投诉", [1]*2, [1]*3)])
def test_product_alert_boundaries(rule, before, after):
    from apps.sales_reviews.product_alerts import evaluate

    def hits(stars):
        samples = [(FRIDAY, n, "broken broken") for n in stars]
        if rule == "评分下降":
            samples.append((FRIDAY - timedelta(days=8), 5, ""))
        return {name for name, _ in evaluate(samples, FRIDAY, DEFAULT)}

    assert rule not in hits(before)
    assert rule in hits(after)
    if rule == "差评率异常":
        assert rule not in hits([1]*2+[5]*7)


def test_reentry_preview_only(setup):
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy, ReviewReply
    from apps.sales_reviews.product_alerts import refresh
    _, actor, store, row = setup
    policy = dict(DEFAULT, enabled=True)
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.product = "alpha"
    row.posted = FRIDAY
    row.save()
    for rating in (1, 1, 5, 1):
        row.stars = rating
        row.save()
        refresh(store, {"alpha"}, FRIDAY)
    alerts = ReviewEvent.objects.filter(kind="product_alert", action="低评分", status="preview")
    assert alerts.count() == 2
    assert alerts.filter(finished__isnull=True).count() == 1
    assert not ReviewReply.objects.exists()


def test_overview_drill(setup):
    from apps.sales_reviews.models import ReviewEvent
    from tests.test_reviews_v3 import BASE
    client, _, store, row = setup
    row.text = "broken broken 包装"
    row.product = "p"
    row.save()
    for name in ("集中差评", "低评分"):
        ReviewEvent.objects.create(store=store, kind="product_alert", action=name, status="preview",
                                   data={"product": "p", "topic": ""})
    data = client.get(BASE, {"view": "stats", "overview": "1"}).data["data"]
    assert "products" not in data
    assert data["topics"] == {"破损": 1, "包装": 1}
    assert data["total"] == data["shops"][0]["total"] == len(data["abnormal"]) == 1
    assert set(data["abnormal"][0]["labels"]) == {"集中差评", "低评分"}
    for name in data["topics"]:
        assert client.get(BASE, {"view": "list", "topic": name}).data["data"]["count"] == 1
    assert client.get(BASE, {"view": "list", "topic": "物流"}).data["data"]["count"] == 0


def test_product_page_scope_and_periods(setup):
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    row.product = "p"
    row.text = "broken packaging"
    row.save()
    assert client.get(BASE, {"view": "product"}).status_code == 400
    assert client.get(BASE, {"view": "product", "store_id": store.pk, "product": "other"}).status_code == 404
    result = client.get(BASE, {"view": "product", "store_id": store.pk, "product": "p"}).data["data"]
    assert result["lifetime"]["total"] == result["week"]["total"] == result["month"]["total"] == 1
    assert result["keywords"]["broken"] == 1
    assert result["keyword_scores"]["broken"] == 1
    assert result["topic_scores"] == {key: 1 for key in result["topics"]}
    assert result["comparison"][0]["avg"] == 1
    assert result["master"] is False


@pytest.mark.parametrize("minutes", [5, 10, 15])
def test_minute_slots_recover_without_replay(setup, minutes):
    from unittest.mock import patch
    from apps.sales_reviews.models import ReviewEvent, ReviewSettings, ReviewPolicy
    from apps.sales_reviews.tasks import dispatch_review_sync
    _, actor, store, _ = setup
    ReviewSettings.objects.create(store=store, editor=actor, scheduled=True)
    ReviewPolicy.objects.create(store=store, editor=actor, sync_minutes=minutes)
    at = FRIDAY.replace(minute=0)
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue:
        for minute in (0, 1, minutes-1, minutes, minutes+1, 3*minutes+1):
            with patch("apps.sales_reviews.tasks.timezone.now", return_value=at+timedelta(minutes=minute)):
                dispatch_review_sync()
                dispatch_review_sync()
                ReviewEvent.objects.filter(kind="sync").update(status="success")
        assert enqueue.call_count == 3
        assert ReviewEvent.objects.filter(kind="sync").values("unique_key").distinct().count() == 3


def test_recompute_without_new_reviews(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ProductReview
    from apps.sales_reviews.product_alerts import refresh
    _, actor, store, row = setup
    policy = ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True))
    row.product = "p"
    row.posted = FRIDAY
    row.first_seen_at = FRIDAY
    row.imported_history = False
    row.save()
    for i in range(10):
        ProductReview.objects.create(store=store, shop="9", platform="shopee", external_id=f"r{i}",
            product="p", stars=1 if i==0 else 5, posted=FRIDAY if i<9 else FRIDAY-timedelta(days=6))
    policy.alerts["product_limits"] = dict(samples=10, percent=19)
    policy.save()
    refresh(store, {"p"}, FRIDAY)
    current = ReviewEvent.objects.filter(action="差评率异常", finished__isnull=True)
    assert not current.exists()
    refresh(store, set(), FRIDAY+timedelta(days=1))
    assert current.count() == 1
    policy.alerts["product_limits"]["percent"] = 25
    policy.save()
    refresh(store, set(), FRIDAY+timedelta(days=1))
    assert not current.exists()
    policy.alerts["product_limits"]["percent"] = 15
    policy.save()
    refresh(store, set(), FRIDAY+timedelta(days=1))
    assert current.count() == 1


def test_after_sales_manual_close_and_store_boundary(setup):
    from tests.test_sales_management import create_order, grant, create_scope
    from apps.sales_management.aftersales import READ, AftersalesCase
    from apps.sales_reviews.alerts import transition
    from rest_framework.exceptions import ValidationError
    _, actor, store, row = setup
    grant(actor, READ)
    order = create_order(store.tenant, store, "after")
    row.order_ref = order.external_order_id
    row.save()
    case = AftersalesCase.objects.create(store=store, tenant=store.tenant, order=order, source_key="local",
                                         return_status="pending")
    tenant, _, other, _ = create_scope("unrelated")
    foreign = AftersalesCase.objects.create(store=other, tenant=tenant, source_key="foreign")
    issue = detect(row, dict(DEFAULT, owner=actor.pk, auto_assign=True))
    with pytest.raises(ValidationError, match="售后单不可用"):
        transition(row, actor, "link_after", issue.version, after_id=foreign.pk)
    from apps.masterdata.models import StoreMaster
    second = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="other", name="other",
                                        country_code="PH", currency="PHP", timezone="Asia/Manila")
    other_order = create_order(store.tenant, store, "other-order")
    mismatch = AftersalesCase.objects.create(store=store, tenant=store.tenant, order=other_order, source_key="mismatch")
    with pytest.raises(ValidationError, match="售后单不可用"):
        transition(row, actor, "link_after", issue.version, after_id=mismatch.pk)
    wrong = AftersalesCase.objects.create(store=second, tenant=store.tenant, order=order, source_key="wrong")
    with pytest.raises(ValidationError, match="售后单不可用"):
        transition(row, actor, "link_after", issue.version, after_id=wrong.pk)
    issue = transition(row, actor, "link_after", issue.version, after_id=case.pk)
    with pytest.raises(ValidationError, match="尚未完成"):
        transition(row, actor, "resolve", issue.version, note="result")
    from tests.test_sales_management import create_run, NOW
    from apps.commerce.models import RefundReturn
    refund = RefundReturn.objects.create(tenant=store.tenant, store=store, platform=store.platform, sales_order=order,
        source_run=create_run(store.tenant, "refund_return", "after"), external_return_id="return-after",
        case_type="return_refund", raw_status="PENDING", normalized_status="pending", requested_at_utc=NOW,
        updated_at_utc=NOW, currency="PHP", refund_amount="20.0000", payload_hash="a"*64)
    case.return_status = "partial"
    case.save()
    with pytest.raises(ValidationError, match="尚未完成"):
        transition(row, actor, "resolve", issue.version, note="partial")
    case.refund = refund
    case.return_status = "received"
    case.save()
    issue.refresh_from_db()
    assert issue.state == "working"
    with pytest.raises(ValidationError):
        transition(row, actor, "resolve", issue.version, note=" ")
    with pytest.raises(ValidationError, match="关联退款尚未完成"):
        transition(row, actor, "resolve", issue.version, note="confirmed")
    refund.normalized_status = "completed"
    refund.save()
    done = transition(row, actor, "resolve", issue.version, note="confirmed")
    assert done.state == "resolved" and done.next_check is None
    reopened = transition(row, actor, "reopen", done.version)
    refund.normalized_status = "cancelled"
    refund.save()
    with pytest.raises(ValidationError, match="关联退款尚未完成"):
        transition(row, actor, "resolve", reopened.version, note="invalid")


def test_multilingual_rule_preview_only(setup):
    from apps.sales_reviews.models import ReviewSettings, ReviewReply
    from apps.sales_reviews.service import decision
    client, actor, store, row = setup
    row.stars, row.text = 4, "great"
    cfg = ReviewSettings(store=store, editor=actor, enabled_since=row.posted, auto_enabled=True,
        templates=[dict(name=name, language=lang, site=site, content=name)
                   for name, lang, site in [("one","en","PH"), ("two","en","PH"), ("three","id","ID")]],
        rules=[dict(template="one", alternatives=["two","three"], language="en", stars=[4,5], include=["great"],
                    exclude=["late"], priority=1, enabled=True, delay_minutes=15)])
    trace = {}
    first = decision(row, cfg, trace)
    assert first[0] == "auto" and first[1] in ("one","two")
    assert first == decision(row, cfg) and trace["delay_minutes"] == 15
    row.save()
    cfg.save()
    from tests.test_reviews_v3 import BASE
    detail = client.get(BASE, dict(view="detail", review=row.pk)).data["data"]
    assert detail["suggestion_trace"] == trace
    assert {item["name"] for item in detail["templates"]} == {"one","two"}
    row.text = "great but late"
    assert decision(row, cfg, trace)[0] == "manual" and "排除" in trace["reason"]
    row.text = "great"
    store.country_code = "ID"
    assert decision(row, cfg)[0] == "manual"
    store.country_code = "PH"
    cfg.rules[0]["language"] = ""
    assert decision(row, cfg)[0] == "manual"
    assert not ReviewReply.objects.exists()


def test_delay_preview_revalidates_without_queue(setup):
    from unittest.mock import patch
    from apps.sales_reviews.models import ReviewSettings, ReviewReply, ReviewEvent
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    row.stars, row.text = 5, "great"
    row.save()
    ReviewSettings.objects.create(store=store, editor=actor, enabled_since=row.posted, auto_enabled=True,
        templates=[dict(name="en", language="en", content="Thanks")],
        rules=[dict(template="en", language="en", stars=[5], include=[], exclude=[], priority=1,
                    enabled=True, delay_minutes=15)])
    url = f"{BASE}{store.pk}/preview/"
    with patch("apps.sales_reviews.workspace.client_for") as factory:
        auth = factory.return_value.authorization
        auth.platform, auth.platform_store_id, auth.expires_at = row.platform, row.shop, None
        data = {"ids":[row.pk]}
        initial = client.post(url, data, format="json").data["data"]["rows"][0]
        assert initial["delay_minutes"] == 15
        data["previous"] = {str(row.pk): initial["fingerprint"]}
        row.text = "refund"
        row.save()
        result = client.post(url, data, format="json").data["data"]["rows"][0]
        assert result["reason"] and not result["content"]
        row.text = "great"
        row.replied = True
        row.save()
        assert client.post(url, data, format="json").data["data"]["rows"][0]["reason"]
        with patch("apps.sales_reviews.api.stores",return_value=type(store).objects.none()):
            assert client.post(url, data, format="json").status_code in (403,404)
    assert not ReviewReply.objects.exists() and not ReviewEvent.objects.exists()


def test_followup_lifecycle_owner_version_and_boundaries(setup):
    from unittest.mock import patch
    from apps.sales_reviews.alerts import transition, scan_due
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from tests.test_reviews_v3 import user_for, grant, READ, MANAGE
    from rest_framework.exceptions import ValidationError
    _, actor, store, row = setup
    peer = user_for(store.tenant, "peer")
    for permission in (READ, MANAGE):
        grant(peer, permission)
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk)
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.replied = True
    row.first_seen_at = FRIDAY
    row.save()
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=FRIDAY):
        issue = detect(row, policy)
        a = transition(row, actor, "note", issue.version, note="internal marker")
        b = transition(row, actor, "assign", a.version, peer.pk)
        with pytest.raises(ValidationError, match="记录已变化"):
            transition(row, peer, "assign", a.version, actor.pk)
        b.refresh_from_db()
        assert b.owner_id == peer.pk
        c = transition(row, peer, "submit", b.version)
        d = transition(row, actor, "return", c.version, note="inspect")
        assert d.state == "working" and d.due == issue.due and d.started == FRIDAY
        row.refresh_from_db()
        assert row.replied
        with pytest.raises(ValidationError):
            transition(row, peer, "resolve", d.version, note=" ")
        done = transition(row, peer, "resolve", d.version, note="verified")
    with patch("apps.sales_reviews.alerts.timezone.now", return_value=FRIDAY+timedelta(days=2)):
        scan_due()
        new = transition(row, actor, "reopen", done.version)
        assert new.started == FRIDAY + timedelta(days=2)
        assert new.cycle == 2 and new.next_check > new.started
    assert not ReviewEvent.objects.filter(cycle=1, action="超时24小时升级").exists()
    assert ReviewEvent.objects.filter(action="退回", actor=actor, data__note="inspect").exists()
    assert ReviewEvent.objects.filter(action="转交", data__previous_owner=actor.pk).exists()


def test_translation_risk_and_freshness(setup):
    from hashlib import sha256
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewTranslation, ReviewSettings
    from apps.sales_reviews.alerts import translation
    from apps.sales_reviews.service import decision
    from django.utils import timezone
    _, actor, store, row = setup
    row.stars = 5
    row.first_seen_at = timezone.now()
    row.text = "great"
    row.save()
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, severe=["严重投诉"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    cached = ReviewTranslation.objects.create(review=row, source_digest=sha256(row.text.encode()).hexdigest(),
                                               chinese="严重投诉")
    assert translation(row) == translation(row) == ("严重投诉", "中文译文")
    issue = detect(row, policy)
    assert issue.level == 1 and row.stars == 5
    assert ReviewEvent.objects.filter(kind="alert", status="preview").exists()
    assert decision(row, ReviewSettings(store=store))[0] == "manual"
    cached.failed = True
    cached.save()
    assert translation(row) == ("", "翻译失败")
    row.text = "updated"
    assert translation(row)[0] == ""
    row.text = ""
    assert translation(row) == ("", "仅评分")


def test_new_case_severe_upgrade_and_dedup(setup):
    from apps.sales_reviews.alerts import transition
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewCase
    from django.utils import timezone
    _, actor, store, row = setup
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, severe=["fire"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.stars = 3
    row.first_seen_at = timezone.now()
    row.save()
    issue = detect(row, policy)
    transition(row, actor, "note", issue.version, note="preserved")
    row.text = "fire"
    row.save()
    for _ in range(2):
        updated = detect(row, policy)
    assert updated.due == issue.started + timedelta(hours=1)
    assert set(updated.reasons) == {"3 星", "fire"}
    assert ReviewCase.objects.count() == 1
    assert ReviewEvent.objects.filter(action="严重投诉升级").count() == 1
    assert ReviewEvent.objects.filter(data__note="preserved").exists()


def test_beijing_period_drills_and_old_issues(setup):
    from django.utils import timezone as clock
    from apps.sales_reviews.models import ProductReview
    from tests.test_reviews_v3 import BASE
    client, _, store, row = setup
    start = clock.now().astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    row.posted = start - timedelta(days=8)
    row.product = "item"
    row.save()
    for i, seconds in enumerate([0, 86399, 86400]):
        ProductReview.objects.create(store=store, shop="9", platform="shopee", product="item", stars=[5, 3, 4][i],
            external_id=str(i), posted=start + timedelta(seconds=seconds))
    def read(view, **kwargs):
        return client.get(BASE, dict(view=view, **kwargs)).data["data"]
    dates = dict(start=start.date().isoformat(), end=start.date().isoformat())
    summary = read("stats", **dates)
    assert summary["total"] == 2 and summary["avg"] == 4 and summary["good"] == summary["low"] == 1
    assert summary["trend"][0]["total"] == 2 and summary["trend"][0]["low"] == 1
    for key, metric in (("total", ""), ("valid", "valid"), ("good", "good"), ("low", "low")):
        rows = read("list", metric=metric, **dates)
        assert rows["count"] == summary[key] == len({r["id"] for r in rows["rows"]})
    for key, stage in (("open", "open"), ("overdue", "late")):
        rows = read("issues", stage=stage)
        assert rows["count"] == summary[key] and row.pk in [r["id"] for r in rows["rows"]]
    result = read("product", product="item", store_id=store.pk, **dates)
    assert result["week"]["avg"] == 4 and result["week"]["previous"] == 1
    assert result["products"]["rows"][0]["change"] == 3
    row.posted -= timedelta(days=20)
    row.save()
    result = read("product", product="item", store_id=store.pk, **dates)
    assert result["week"]["previous"] is None and result["products"]["rows"][0]["change"] is None


def test_correct_topics_and_resync(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    row.text = "wrong size"
    row.save()
    rules = {"规格": ["size"], "包装": ["package"], "设计": ["design"]}
    policy = dict(DEFAULT, topic_rules=rules)
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    issue = detect(row, policy)
    assert client.get(BASE, {"view":"stats"}).data["data"]["topics"] == {"规格": 1}
    data = dict(id=row.pk, operation="classify", version=issue.version, topics=["包装","设计","设计"])
    url = f"{BASE}{store.pk}/follow/"
    assert client.post(url, data, format="json").status_code == 200
    assert client.post(url, data, format="json").status_code == 400
    from unittest.mock import patch
    from apps.sales_reviews.models import ReviewSettings
    from apps.sales_reviews.service import synchronize
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=row.posted)
    with patch("apps.sales_reviews.service.client_for") as factory:
        api = factory.return_value
        api.authorization.platform = row.platform
        api.authorization.platform_store_id = row.shop
        api._request.return_value = {"response": {"more": False, "item_comment_list": [
            dict(comment_id=row.external_id, item_id="456", rating_star=1, model_sku="s",
                 comment="size", create_time=int(row.posted.timestamp()))]}}
        synchronize(cfg)
        synchronize(cfg)
    row.refresh_from_db()
    assert row.text == "size"
    assert ReviewEvent.objects.filter(kind="revision", data__text="wrong size").count() == 1
    assert client.get(BASE, {"view":"stats"}).data["data"]["topics"] == {"包装": 1, "设计": 1}
    for name, count in [("包装",1),("设计",1),("规格",0)]:
        assert client.get(BASE, {"view":"list","topic":name}).data["data"]["count"] == count
    assert ReviewEvent.objects.filter(review=row, actor=actor, action="修正问题分类").count() == 1


def test_cross_store_spu_explicit_only(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ProductReview
    from tests.test_reviews_v3 import BASE, grant, READ, user_for, client_for
    from apps.permissions.models import DataScope
    from django.utils import timezone
    client, _, store, row = setup
    tenant = store.tenant
    second = StoreMaster.objects.create(tenant=tenant, platform=store.platform, code="other", name="other",
                                        country_code="PH", currency="PHP", timezone="Asia/Manila")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="CROSS", product_name="Test")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="sku", product_name="Test")
    row.product, row.sku = "p", "s"
    row.save()
    for shop in (store, second):
        PlatformProductDetail.objects.create(tenant=tenant, store=shop, platform=shop.platform,
            platform_product_id="p", platform_variant_id="a", platform_sku="s", internal_sku=sku)
        ProductReview.objects.create(store=shop, product="p", sku="s", posted=timezone.now(),
                                     external_id="second", shop="shop", platform="shopee", stars=1)
    params = dict(view="product", spu=spu.pk, stores=f"{store.pk},{second.pk}")
    assert not client.get(BASE, params).data["data"].get("cross_alerts")
    params["cross_store"] = "1"
    merged = client.get(BASE, params).data["data"]["cross_alerts"]
    assert next(x for x in merged if x["name"]=="集中差评")["count"] == 3
    reader = user_for(tenant, "restricted")
    grant(reader, READ, DataScope.ScopeType.CUSTOM, {"store_ids":[str(store.pk)]})
    assert client_for(reader).get(BASE, params).status_code == 403


def test_product_preview_owner_and_subscriber_separation(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewReply
    from apps.sales_reviews.product_alerts import refresh
    from apps.integrations.models import FeishuDelivery
    from tests.test_reviews_v3 import user_for, grant, READ, MANAGE
    _, actor, store, row = setup
    lead = user_for(store.tenant, "lead")
    for permission in (READ, MANAGE):
        grant(lead, permission)
    policy = dict(DEFAULT, enabled=True, supervisor=lead.pk, channels=["feishu"], product_owners={"p":actor.pk},
                  event_rules={"低评分":{"enabled":True,"recipients":[lead.pk]}})
    config = ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.product = "p"
    row.posted = FRIDAY
    row.save()
    refresh(store, {"p"}, FRIDAY)
    routes = ReviewEvent.objects.get(kind="product_alert").data["routes"]
    assert {r["id"] for r in routes} == {actor.pk, lead.pk} and len(routes)==2
    assert all(r["reason"]=="应用连接未启用" for r in routes)
    config.alerts["event_rules"]["低评分"]["enabled"] = False
    config.save()
    refresh(store, {"p"}, FRIDAY)
    assert not ReviewEvent.objects.filter(kind="product_alert", finished__isnull=True).exists()
    assert not FeishuDelivery.objects.exists() and not ReviewReply.objects.exists()


def test_three_exports_and_formula_safety(setup):
    from io import BytesIO
    from openpyxl import load_workbook
    from tests.test_reviews_v3 import BASE, create_scope
    from apps.sales_reviews.models import ReviewEvent
    client, actor, store, row = setup
    from tests.test_sales_management import grant
    grant(actor, "sales_management.reviews.export")
    row.product = "=1+1"
    row.text = "=HYPERLINK(1)"
    row.save()
    other = create_scope("blocked")[2]
    for view in ("list", "issues", "stats"):
        params = dict(view=view, export="xlsx", stores=str(store.pk))
        response = client.get(BASE, params)
        assert response.status_code == 200
        workbook = load_workbook(BytesIO(response.content))
        sheet = workbook.active
        assert sheet.max_row == 2
        assert not any(c.data_type == "f" for c in sheet[2])
        assert any(c.value == row.product for c in sheet[2])
        if view != "stats":
            assert sheet["A2"].value == str(row.pk)
        params["stores"] = str(other.pk)
        assert client.get(BASE, params).status_code == 403
    assert ReviewEvent.objects.filter(kind="export").count() == 3


def test_report_bounds_scopes_and_backfill(setup):
    from unittest.mock import patch
    from apps.sales_reviews.models import ProductReview, ReviewEvent, ReviewPolicy, ReviewReply
    from apps.sales_reviews.reports import mark_reports
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    now = FRIDAY.replace(day=28, hour=9, minute=0)
    row.posted = now - timedelta(days=20)
    row.save()
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, reports_enabled=True)
    ReviewPolicy.objects.create(store=store, alerts=policy, editor=actor)
    detect(row, policy)
    def read(**params):
        with patch("apps.sales_reviews.workspace.timezone.now",return_value=now):
            return client.get(BASE, dict(view="report", **params)).data["data"]
    assert read(scope="store", stores=str(store.pk))["silent"]
    assert read()["open"] == 1
    for i, delta in enumerate((-1,0,86399,86400)):
        item = ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=f"r{i}",
            product="p", stars=1, posted=now.replace(hour=0)-timedelta(days=1)+timedelta(seconds=delta))
        detect(item, policy)
    for scope in ("company","store","owner"):
        data = read(scope=scope,stores=str(store.pk))
        assert data["total"] == data["distribution"]["1"] == 2
        assert not data["silent"] and data["top_low"][0]["low"] == 2
        assert {"shops","topics","previous","declines","open","overdue","owners","abnormal"} <= data.keys()
    week = read(period="weekly")
    assert week["start"] == "2026-12-21" and week["end"] == "2026-12-27" and week["total"] == 3
    mark_reports(now)
    mark_reports(now)
    events = ReviewEvent.objects.filter(kind="report", status="preview")
    assert events.count() == 2
    item.posted = now - timedelta(days=1)
    item.save()
    assert read()["total"] == 3
    mark_reports(now+timedelta(hours=1))
    assert events.count() == 2 and not ReviewReply.objects.exists()


def test_defaults_override_restore_and_stale_save(setup):
    from apps.masterdata.models import StoreMaster
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewEvent
    client, _, store, _ = setup
    other = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="other", name="other",
                                        country_code="PH", currency="PHP", timezone="Asia/Manila")
    def config(s):
        return client.get(BASE, {"view":"config", "store":s.pk}).data["data"]
    def save(s, cfg):
        return client.post(f"{BASE}{s.pk}/configure/", cfg, format="json")
    def publish(value):
        cfg = config(store)
        cfg["alerts"]["hours"][0] = value
        cfg.update(mode="defaults", sections=["clock"])
        assert save(store,cfg).status_code == 200
    publish(3)
    assert config(other)["alerts"]["hours"][0] == 3
    cfg = config(store)
    cfg["alerts"]["hours"][0] = 5
    assert save(store,cfg).status_code == 200
    assert save(store,cfg).status_code == 400
    publish(7)
    assert config(store)["alerts"]["hours"][0] == 5
    assert config(other)["alerts"]["hours"][0] == 7
    global_params = {"view":"config","store":store.pk,"mode":"defaults"}
    global_config = client.get(BASE, global_params).data["data"]
    assert global_config["alerts"]["hours"][0] == 7
    assert global_config["auto_enabled"] is False and global_config["scheduled"] is False
    assert "hours" in global_config["section_fields"]["clock"]
    from tests.test_reviews_v3 import grant, user_for, client_for, READ
    reader = user_for(store.tenant, "readonly-defaults")
    grant(reader, READ)
    assert client_for(reader).get(BASE, global_params).status_code == 403
    cfg = config(store)
    cfg.update(mode="restore", sections=["clock"])
    assert save(store,cfg).status_code == 200
    assert config(store)["alerts"]["hours"][0] == 7
    assert ReviewEvent.objects.filter(store=store, action="恢复继承").exists()


def test_bulk_copy_rechecks_permissions_and_disables_rules(setup):
    from apps.masterdata.models import StoreMaster
    from tests.test_reviews_v3 import BASE, create_scope
    from apps.sales_reviews.models import ReviewPolicy, ReviewSettings
    client, actor, store, _ = setup
    target = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="copy", name="copy",
                                         country_code="PH", currency="PHP", timezone="Asia/Manila")
    foreign = create_scope("external")[2]
    config = ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, owner=999999))
    ReviewSettings.objects.create(store=store, editor=actor, auto_enabled=True, scheduled=True,
        templates=[dict(name="A", language="en", content="Hi")],rules=[
            dict(template="A", stars=[5], priority=1, enabled=True, include=[],exclude=[])])
    url=f"{BASE}{store.pk}/copy/"
    payload = dict(version=0, targets=[target.pk, foreign.pk], sections=["notice","reply"])
    response = client.post(url,payload,format="json")
    assert response.status_code == 200
    assert all(r["reason"] for r in response.data["data"]["rows"])
    assert not ReviewSettings.objects.filter(store=target).exists()
    config.alerts.update(owner=actor.pk, auto_assign=True)
    config.save()
    planned=client.post(url,payload,format="json").data["data"]["rows"]
    assert not planned[0]["reason"] and planned[1]["reason"]
    changes = {d["field"]:d for d in planned[0]["differences"]}
    assert changes["owner"]["before"] is None and changes["owner"]["after"] == actor.pk
    assert changes["rules"]["after"][0]["enabled"] is False
    assert planned[0]["receivers"]["after"][0]["id"] == actor.pk
    assert "differences" not in planned[1] and "receivers" not in planned[1]
    payload.update(confirm=True, versions={str(target.pk):planned[0]["version"]})
    result=client.post(url,payload,format="json").data["data"]["rows"]
    assert result[0]["saved"] and result[1]["reason"]
    cfg=ReviewSettings.objects.get(store=target)
    assert not cfg.auto_enabled and not cfg.scheduled and not cfg.rules[0]["enabled"]
    assert client.post(url,payload,format="json").data["data"]["rows"][0]["reason"]


def test_preview_links_redacted_no_internal_notes(setup):
    from apps.sales_reviews.alerts import preview_card, transition
    from apps.sales_reviews.models import ReviewPolicy
    from unittest.mock import patch
    _, actor, store, row = setup
    policy = dict(DEFAULT, enabled=True, owner=actor.pk, auto_assign=True)
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.text = "buyer@example.invalid 12345678901 https://example.invalid/path"
    row.product = "P1"
    row.save()
    issue = detect(row, policy)
    transition(row, actor, "note", issue.version, note="private-marker")
    with patch("apps.integrations.feishu_delivery.system_url", side_effect=lambda p:"https://example.invalid"+p):
        preview = preview_card(row, issue, "product")
    assert len(preview["links"]) == 2
    assert len(preview["feishu"]["elements"][-1]["actions"]) == 2
    assert all(s not in str(preview) for s in ("buyer@", "12345678901", "private-marker", "/path"))
    assert not preview["delivery"]


def test_incremental_cold_item_one_and_zero(setup):
    from unittest.mock import patch
    from django.utils import timezone
    from apps.sales_reviews.service import synchronize
    from apps.sales_reviews.models import ProductReview, ReviewSettings, ReviewReply, ReviewEvent
    from tests.test_sales_management import create_order
    _, actor, store, _ = setup
    store.platform.platform_type = "lazada"
    store.platform.save(update_fields=["platform_type"])
    from tests.test_sales_management import create_run
    from functools import partial
    with patch("tests.test_sales_management.create_run", partial(create_run, platform="lazada")):
        create_order(store.tenant, store, "cold")
    now = timezone.now()
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=now-timedelta(minutes=6))
    data = dict(id=12345,product_id="PRODUCT-cold", order_id="ORDER-cold",review_type="PRODUCT_REVIEW",
                ratings={"product_rating":5},submit_time=int(now.timestamp()*1000),can_reply=True)
    def read(path, query):
        if "item_id" in query:
            assert query["item_id"] == "PRODUCT-cold"
            return {"data":{"id_list":[12345],"total":2,"page_size":1}}
        assert path == "/rest/review/seller/list/v2" and query["id_list"] == "[12345]"
        return {"data":{"review_list":[data]}}
    with patch("apps.sales_reviews.service.client_for") as factory, patch("apps.sales_reviews.service.post_reply") as send:
        api = factory.return_value
        api.authorization.platform = "lazada"
        api.authorization.platform_store_id = "9"
        api._request.side_effect = read
        result = synchronize(cfg)
        assert [result[k] for k in ("added","history_calls","detail_calls","limits")] == [1,2,1,0]
        assert ProductReview.objects.filter(store=store,external_id="12345").count()==1
        cfg.refresh_from_db()
        api._request.side_effect = None
        api._request.return_value={"success":True,"data":{"current":1,"page_size":10,"total":0}}
        with patch("apps.sales_reviews.platforms.timezone.now",return_value=now+timedelta(minutes=7)):
            result=synchronize(cfg)
        assert [result[k] for k in ("added","history_calls","detail_calls","limits")] == [0,1,0,0]
        assert result["coverage_complete"] and not result["earliest"] and not result["latest"]
        assert result["requested_until"] == (now+timedelta(minutes=7)).isoformat()
        send.assert_not_called()
    assert not ReviewReply.objects.exists() and not ReviewEvent.objects.filter(status="queued").exists()


def test_shopee_repeated_cursor_then_resume(setup):
    from unittest.mock import patch
    from django.utils import timezone
    from apps.sales_reviews.service import synchronize, ReviewUnavailable
    from apps.sales_reviews.models import ProductReview, ReviewSettings, ReviewReply
    _, actor, store, _ = setup
    start = timezone.now()-timedelta(days=1)
    cfg = ReviewSettings.objects.create(store=store,editor=actor,last_sync=start)
    def page(pk, more):
        item = dict(comment_id=pk,item_id=5,model_sku="sku",rating_star=5,create_time=int(start.timestamp()))
        return {"response":{"item_comment_list":[item],"more":more,"next_cursor":"c"}}
    with patch("apps.sales_reviews.service.client_for") as factory:
        api=factory.return_value
        api.authorization.platform="shopee"
        api.authorization.platform_store_id="9"
        api._request.side_effect=[page(101,True),page(102,True)]
        with pytest.raises(ReviewUnavailable,match="游标重复"):
            synchronize(cfg)
        cfg.refresh_from_db()
        assert cfg.last_sync==start
        api._request.side_effect=[page(101,True),page(102,False)]
        assert synchronize(cfg)["added"]==0
    assert ProductReview.objects.filter(external_id__in=["101","102"]).count()==2
    assert not ReviewReply.objects.exists()


@pytest.mark.parametrize("status,label",[("unknown","待核实"),("rejected","平台拒绝"),("sent","已回复")])
def test_receipt_is_not_resubmitted(setup,status,label):
    from unittest.mock import patch
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewReply
    client,actor,store,row=setup
    receipt=ReviewReply.objects.create(review=row,operator=actor,automatic=False,content="snapshot",status=status)
    detail=client.get(BASE,{"view":"detail","review":row.pk}).data["data"]
    assert detail["reply_state"]==label and detail["receipt"]["status"]==status
    with patch("apps.sales_reviews.service.post_reply") as send:
        for _ in range(2):
            assert client.post(f"{BASE}{store.pk}/reply/",dict(id=row.pk,content="again"),format="json").status_code in (400,403)
        send.assert_not_called()
    assert ReviewReply.objects.count()==1
    assert ReviewReply.objects.filter(pk=receipt.pk, created=receipt.created, operator=actor, content="snapshot",status=status).exists()


def test_offline_product_scan_no_platform_and_rule_recovery(setup):
    from unittest.mock import patch
    from django.utils import timezone as clock
    from apps.sales_reviews.models import ReviewPolicy, ReviewSettings, ReviewEvent, ProductReview
    from apps.sales_reviews.tasks import scan_product_alerts
    _, actor, store, row = setup
    now = clock.now()
    row.product, row.stars, row.imported_history, row.posted = "live", 2, False, now
    row.save()
    ProductReview.objects.create(store=store, product="history", shop="9", platform="shopee",
        posted=now, stars=1, external_id="archive", imported_history=True)
    cfg = ReviewSettings.objects.create(store=store, editor=actor, scheduled=False, status="平台限流")
    policy = ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True))
    events = ReviewEvent.objects.filter(kind="product_alert")
    with patch("apps.sales_reviews.service.client_for") as client, patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as queue:
        scan_product_alerts()
        scan_product_alerts()
        assert events.get().data["product"] == "live"
        assert events.get().status == "preview"
        policy.refresh_from_db()
        policy.alerts["product_limits"]["score"] = 1
        policy.save()
        scan_product_alerts()
        assert events.get().finished
        policy.alerts["product_limits"]["score"] = 4
        policy.alerts["enabled"] = False
        policy.save()
        scan_product_alerts()
        assert events.count() == 1
        policy.alerts["enabled"] = True
        policy.save()
        scan_product_alerts()
        assert events.count() == 2 and events.filter(finished__isnull=True).count() == 1
        client.assert_not_called()
        queue.assert_not_called()
    cfg.refresh_from_db()
    assert cfg.status == "平台限流" and cfg.last_sync is None


def test_cross_spu_monitor_recovery_and_revoke(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ProductReview, ReviewEvent, ReviewPolicy
    from apps.sales_reviews.tasks import scan_product_alerts
    from tests.test_reviews_v3 import BASE
    from django.utils import timezone as clock
    client, actor, store, row = setup
    tenant = store.tenant
    other = StoreMaster.objects.create(tenant=tenant, platform=store.platform, code="two", name="other",
                                       country_code="PH", currency="PHP", timezone="Asia/Manila")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="MON", product_name="test")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="mon", product_name="test")
    for shop in (store, other):
        PlatformProductDetail.objects.create(tenant=tenant, store=shop, platform=shop.platform,
            platform_product_id="p", platform_variant_id="a", platform_sku="s", internal_sku=sku)
        ProductReview.objects.create(store=shop, product="p", sku="s", posted=clock.now(), imported_history=False,
                                     external_id="mon", shop="shop", platform="shopee", stars=3)
    policy = ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True,
        product_limits={"burst": 2, "score": 1}, owner=actor.pk, supervisor=actor.pk))
    second = ReviewPolicy.objects.create(store=other, editor=actor, alerts=dict(DEFAULT, enabled=True, stars=[1, 2]))
    events = ReviewEvent.objects.filter(kind="cross_alert", action="集中差评")
    def scan():
        ReviewPolicy.objects.update(product_checked_at=None)
        scan_product_alerts()
    scan()
    assert not events.exists()
    policy.alerts["cross_stores"] = [other.pk]
    policy.save()
    scan()
    assert not events.exists()
    second.alerts["stars"].append(3)
    second.save()
    scan()
    scan()
    first = events.get()
    assert first.status == "preview" and first.data["count"] == 2
    assert first.data["routes"][0]["id"] == actor.pk and "主管" in first.data["routes"][0]["role"]
    params = dict(view="product", spu=spu.pk, stores=f"{store.pk},{other.pk}", cross_store="1")
    detail = client.get(BASE, params).data["data"]
    assert any(x["name"] == "集中差评" for x in detail["cross_alerts"])
    assert any(x["action"] == "集中差评" for x in detail["cross_history"])
    assert not client.get(BASE, {**params, "stores":str(store.pk)}).data["data"]["cross_history"]
    second.alerts = dict(policy.alerts, cross_stores=[store.pk])
    second.save()
    scan()
    assert events.count() == 1
    second.alerts["enabled"] = False
    second.save()
    scan()
    assert events.get().finished
    second.alerts["enabled"] = True
    second.save()
    from unittest.mock import patch
    reopened = {"alert": {"enabled": True, "since": clock.now().isoformat()}}
    ReviewPolicy.objects.filter(store__in=[store, other]).update(delivery=reopened)
    with patch("apps.sales_reviews.rules.OUTBOUND_ALLOWED", True), patch(
            "apps.sales_reviews.notifications.FeishuMessageService") as transport:
        scan()
        assert not events.get(finished=None).data["in_window"]
        assert not ReviewEvent.objects.filter(kind="delivery").exists()
        transport.assert_not_called()
    assert events.count() == 2
    second.alerts["product_limits"] = {"burst":1,"score":1}
    second.save()
    scan()
    assert events.filter(finished=None).count() == 2
    detail = client.get(BASE, params).data["data"]
    assert len({x["anchor"] for x in detail["cross_alerts"] if x["name"] == "集中差评"}) == 2
    second.alerts["product_limits"]["burst_hours"] = 1
    second.save()
    ProductReview.objects.filter(external_id="mon").update(posted=clock.now()-timedelta(hours=2))
    scan()
    remaining = events.get(finished=None)
    assert remaining.store_id == store.pk
    assert events.filter(store=other, finished__isnull=False).latest("pk").data["recovery"]
    detail = client.get(BASE, params).data["data"]
    assert [x["anchor"] for x in detail["cross_alerts"] if x["name"] == "集中差评"] == [store.code]
    actor.is_active = False
    actor.save()
    scan()
    assert not events.filter(finished__isnull=True).exists()


def test_mark_after_required_and_exchange_completion(setup):
    from apps.sales_management.registration_models import OrderRegistration
    from apps.sales_reviews.alerts import transition
    from tests.test_sales_management import create_order, grant
    from tests.test_reviews_v3 import BASE
    from rest_framework.exceptions import ValidationError
    client, actor, store, row = setup
    order = create_order(store.tenant, store, "replacement")
    row.order_ref = order.external_order_id
    row.save()
    issue = detect(row, dict(DEFAULT, owner=actor.pk, auto_assign=True))
    issue = transition(row, actor, "require_after", issue.version)
    issue.refresh_from_db()
    assert issue.needs_after
    with pytest.raises(ValidationError, match="关联"):
        transition(row, actor, "resolve", issue.version, note="done")
    registration = OrderRegistration.objects.create(tenant=store.tenant, store=store, order=order, kind="exchange",
        requested_by=actor, status="pending_update", idempotency_key="exchange-test")
    with pytest.raises(ValidationError, match="换货登记不可用"):
        transition(row, actor, "link_exchange", issue.version, after_id=registration.pk)
    grant(actor, "sales_management.exchange.view")
    issue = transition(row, actor, "link_exchange", issue.version, after_id=registration.pk)
    assert client.get(BASE, {"view":"detail","review":row.pk}).data["data"]["after_blocked"]
    with pytest.raises(ValidationError, match="换货尚未完成"):
        transition(row, actor, "resolve", issue.version, note="result")
    registration.status = "completed"
    registration.save()
    issue.refresh_from_db()
    assert issue.state == "working"
    assert not client.get(BASE, {"view":"detail","review":row.pk}).data["data"]["after_blocked"]
    with pytest.raises(ValidationError):
        transition(row, actor, "resolve", issue.version, note=" ")
    assert transition(row, actor, "resolve", issue.version, note="confirmed").state == "resolved"


def test_tiktok_api_and_legacy_scheduler_are_inert(setup):
    from unittest.mock import patch
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewEvent, ReviewSettings, ReviewReply
    from apps.sales_reviews.tasks import dispatch_review_sync, submit_sync
    from rest_framework.exceptions import ValidationError
    client, actor, store, row = setup
    store.platform.platform_type = "tiktok"
    store.platform.save()
    cfg = ReviewSettings.objects.create(store=store, editor=actor, scheduled=True)
    with patch("apps.sales_reviews.service.client_for") as read, patch("apps.sales_reviews.service.post_reply") as send, \
            patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue:
        for action in ("sync", "reply"):
            res = client.post(f"{BASE}{store.pk}/{action}/", {"id":row.pk,"content":"sample"}, format="json")
            assert res.status_code == 400 and "尚未核实" in str(res.data)
        dispatch_review_sync()
        with pytest.raises(ValidationError, match="尚未核实"):
            submit_sync(cfg, actor)
        read.assert_not_called()
        send.assert_not_called()
        enqueue.assert_not_called()
    assert not ReviewReply.objects.exists() and not ReviewEvent.objects.exists()


def test_first_seen_to_preview_latency(setup):
    from unittest.mock import patch
    from django.utils import timezone as clock
    from apps.sales_reviews.service import synchronize
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewSettings, ProductReview, ReviewReply
    _, actor, store, _ = setup
    now = clock.now()
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=now-timedelta(minutes=8))
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True, owner=actor.pk,
        auto_assign=True, channels=["internal","feishu"]))
    comment = dict(comment_id=782, item_id=53, model_sku="s", rating_star=1, create_time=int(now.timestamp()))
    with patch("apps.sales_reviews.service.client_for") as factory:
        api = factory.return_value
        api.authorization.platform = "shopee"
        api.authorization.platform_store_id = "9"
        api._request.return_value = {"response":{"item_comment_list":[comment],"more":False}}
        synchronize(cfg)
    row = ProductReview.objects.get(external_id="782")
    events = ReviewEvent.objects.filter(review=row, kind="alert")
    assert set(events.values_list("status", flat=True)) == {"preview"}
    assert {e.data["channel"] for e in events} == {"internal","feishu"}
    seconds = max((e.created-row.first_seen_at).total_seconds() for e in events)
    print(f"preview_seconds={seconds:.4f}")
    assert 0 <= seconds <= 60
    assert not ReviewReply.objects.exists()


def test_lazada_throttle_slows_remaining_reads():
    from unittest.mock import Mock, patch
    from apps.sales_reviews.platforms import _LazadaReviewReads
    gate = _LazadaReviewReads(Mock())
    with patch("time.monotonic", return_value=100) as clock, patch("time.sleep") as pause:
        gate.defer(2)
        clock.return_value = 102
        gate.request("GET", "https://example.invalid")
        gate.request("GET", "https://example.invalid")
        assert 0.25 < pause.call_args.args[0] <= 1


def test_report_independent_clock_scopes_and_silence(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent, ReviewReply
    from apps.sales_reviews.reports import mark_reports
    from tests.test_reviews_v3 import user_for, grant, READ, MANAGE
    _, actor, store, row = setup
    supervisor = user_for(store.tenant, "supervisor")
    grant(supervisor, READ)
    grant(supervisor, MANAGE)
    now = FRIDAY.replace(day=29, hour=10, minute=25)
    row.posted = now - timedelta(days=1)
    row.save()
    settings = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, supervisor=supervisor.pk,
        reports_enabled=True, report_time="10:25", weekly_time="11:10", weekly_day=2,
        report_scopes=["store","company","owner"])
    ReviewPolicy.objects.create(store=store, alerts=settings, editor=actor)
    detect(row, settings)
    events = ReviewEvent.objects.filter(kind="report")
    mark_reports(now.replace(hour=9, minute=0))
    assert not events.exists()
    mark_reports(now)
    mark_reports(now)
    assert {e.data["scope"] for e in events} == {"store", "company", "owner"}
    assert events.filter(status="preview", action="日报").count() == 3
    assert events.get(data__scope="company").actor_id == supervisor.pk
    assert events.get(data__scope="owner").actor_id == actor.pk
    mark_reports(now.replace(hour=11, minute=10))
    assert events.filter(status="skipped", action="周报").count() == 3
    assert not events.filter(status="queued").exists() and not ReviewReply.objects.exists()


def test_review_mapping_scoped_unlink_and_relink(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    from tests.test_reviews_v3 import BASE, grant
    from apps.sales_reviews.models import ReviewEvent
    client, actor, store, row = setup
    spu = ProductSPU.objects.create(tenant=store.tenant, spu_code="ABC", product_name="test")
    sku = ProductSKU.objects.create(tenant=store.tenant, spu=spu, sku_code="ABC-S", product_name="test")
    row.product, row.sku = "product", "small"
    row.save()
    original = PlatformProductDetail.objects.create(tenant=store.tenant, store=store, platform=store.platform,
        platform_product_id="product", platform_variant_id="a", platform_sku="small", internal_sku=sku)
    url = f"{BASE}{store.pk}/mapping/"
    params = dict(view="product", store_id=store.pk, product=row.product)
    def variant():
        data = client.get(BASE, params).data["data"]
        assert data["lifetime"]["total"] == 1
        return data["products"]["rows"][0]["variants"][0]
    change = dict(product=row.product, sku=row.sku, previous=sku.sku_code, code="")
    assert client.post(url, change, format="json").status_code == 403
    for code in ("products.master.view", "menu.products.products_master.view"):
        grant(actor, code)
    assert variant()["master_id"] == spu.pk
    for word,expected in [("ABC-S",1),("small",1),("product",1),("not-found",0)]:
        overview = client.get(BASE, dict(view="stats",product_search=word)).data["data"]
        assert overview["products"]["count"] == expected
    assert client.post(url, change, format="json").status_code == 400

    def preview():
        return client.post(url, dict(change, preview=True), format="json").data["data"]

    impact = preview()
    assert impact["affected"] == 1 and impact["skipped"] == 0
    assert impact["previous_spu"] == "ABC" and not impact["spu"]
    assert not ReviewEvent.objects.filter(kind="mapping").exists()
    assert variant()["master_id"] == spu.pk
    change["proof"] = impact["proof"]
    extra = type(row).objects.create(store=store, product=row.product, sku=row.sku, external_id="second",
        shop=row.shop, platform=row.platform, stars=3, posted=row.posted)
    assert client.post(url, change, format="json").status_code == 400
    extra.removed_at = row.posted
    extra.save()
    assert preview()["skipped"] == 1
    change["proof"] = preview()["proof"]
    assert client.post(url, change, format="json").status_code == 200
    assert variant()["internal"] is None
    assert client.get(BASE, dict(view="stats", group="unmapped")).data["data"]["total"] == 1
    assert client.post(url, change, format="json").status_code == 400
    change.update(previous="", code="unknown")
    assert client.post(url, change, format="json").status_code == 400
    change["code"] = sku.sku_code
    assert client.post(url, change, format="json").status_code == 400
    impact = preview()
    assert (impact["spu"], impact["sku"]) == ("ABC", "ABC-S")
    change["proof"] = impact["proof"]
    assert client.post(url, change, format="json").status_code == 200
    assert variant()["internal"] == sku.sku_code
    assert client.get(BASE, dict(view="product", spu=spu.pk)).data["data"]["lifetime"]["total"] == 1
    assert ReviewEvent.objects.filter(kind="mapping").count() == 2
    original.refresh_from_db()
    assert original.internal_sku_id == sku.pk


def test_high_star_complaint_and_private_note(setup):
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.alerts import preview_card, transition
    from apps.sales_reviews.models import ReviewSettings, ReviewPolicy, ReviewCase, ReviewReply, ReviewEvent
    client, actor, store, row = setup
    row.stars, row.text = 5, "Great, but one piece is missing."
    row.save()
    cfg = dict(DEFAULT, enabled=True, negative=["missing"], owner=actor.pk, auto_assign=True)
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=cfg)
    ReviewSettings.objects.create(store=store, editor=actor, enabled_since=row.posted, auto_enabled=True,
        templates=[dict(name="en", language="en", content="Thank you")],
        rules=[dict(template="en", language="en", stars=[5], include=["Great"], exclude=[], priority=1,
                    enabled=True, delay_minutes=15)])
    issue = detect(row, cfg)
    issue = transition(row, actor, "note", issue.version, note="private-marker")
    detect(row, cfg)
    assert ReviewCase.objects.count() == 1 and "missing" in issue.reasons
    data = client.post(f"{BASE}{store.pk}/preview/", {"ids":[row.pk]}, format="json").data["data"]["rows"][0]
    assert data["mode"] == "manual" and not data["content"] and "风险" in data["reason"]
    assert ReviewEvent.objects.filter(review=row, data__note="private-marker").exists()
    assert "private-marker" not in str([preview_card(row, issue, "首次预警"),data,row.text,row.response])
    stats = client.get(BASE, {"view":"stats"}).data["data"]
    assert stats["avg"] == 5 and stats["total"] == stats["good"] == 1
    assert not ReviewReply.objects.exists()


def test_shopee_video_cdn_rotation_is_not_a_review_edit(setup):
    from unittest.mock import patch
    from apps.sales_reviews.models import ReviewEvent, ReviewSettings
    from apps.sales_reviews.service import synchronize
    _, actor, store, row = setup
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=row.posted)
    first = "https://down-bs-ph.vod.susercontent.com/video/a.mp4"
    rotated = first.replace("down-bs-", "down-zl-")
    row.videos = [first]
    row.save(update_fields=["videos"])
    comment = dict(comment_id=int(row.external_id), item_id=51, model_sku="s", rating_star=row.stars,
                   comment=row.text, create_time=int(row.posted.timestamp()), video_url_list=[rotated])
    history = ReviewEvent.objects.filter(review=row, kind="revision")
    with patch("apps.sales_reviews.service.client_for") as factory:
        api = factory.return_value
        api.authorization.platform = "shopee"
        api.authorization.platform_store_id = row.shop
        api._request.return_value = {"response":{"item_comment_list":[comment],"more":False}}
        synchronize(cfg)
        assert not history.exists()
        row.refresh_from_db()
        assert row.videos == [rotated]
        for i, videos in enumerate(([rotated.replace("a.mp4", "b.mp4")],
                                    [first.replace("-ph.", "-sg.").replace("a.mp4", "b.mp4")], []), 1):
            comment["video_url_list"] = videos
            synchronize(cfg)
            assert history.count() == i
        assert history.order_by("pk").first().data["videos"] == [rotated]


def test_revised_review_loses_translation_preserves_evidence(setup):
    from hashlib import sha256
    from unittest.mock import patch
    from apps.sales_reviews.models import ReviewTranslation, ReviewEvent, ReviewSettings
    from apps.sales_reviews.service import synchronize
    from apps.sales_reviews.alerts import translation
    _, actor, store, row = setup
    ReviewTranslation.objects.create(review=row, source_digest=sha256(row.text.encode()).hexdigest(), chinese="旧译文")
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=row.posted)
    comment = dict(comment_id=int(row.external_id), item_id=51, model_sku="s", rating_star=2,
                   comment="Updated", create_time=int(row.posted.timestamp()))
    with patch("apps.sales_reviews.service.client_for") as factory:
        api = factory.return_value
        api.authorization.platform = "shopee"
        api.authorization.platform_store_id = row.shop
        api._request.return_value = {"response":{"item_comment_list":[comment],"more":False}}
        synchronize(cfg)
        synchronize(cfg)
    revision = ReviewEvent.objects.get(review=row, kind="revision")
    assert revision.data["text"] == row.text and revision.data["chinese"] == "旧译文"
    row.refresh_from_db()
    assert row.text == "Updated" and not translation(row)[0]


def test_enable_auto_requires_matching_trial(setup):
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewReply, ReviewSettings
    client, _, store, _ = setup
    url = f"{BASE}{store.pk}/"
    data = client.get(BASE, {"view":"config","store":store.pk}).data["data"]
    assert not data["auto_enabled"]
    data.update(stars=5, text="Good", auto_enabled=True,
        templates=[dict(name="hello", language="en", content="Hello")],
        rules=[dict(template="hello", language="en", stars=[5], priority=1, enabled=True, include=[], exclude=[])])
    def save():
        return client.post(url+"configure/", data, format="json").status_code
    assert save() == 400 and not ReviewSettings.objects.exists()
    from apps.sales_reviews.models import ProductReview
    from datetime import timedelta
    first = ProductReview.objects.get(store=store)
    for i in range(121):
        ProductReview.objects.create(store=store, shop=first.shop, platform=first.platform, external_id=f"trial{i}",
            posted=first.posted+timedelta(seconds=i+1), text="Great", stars=5 if i != 119 else 1,
            replied=i == 117, imported_history=i == 118)
    trial = client.post(url+"trial/", data, format="json").data["data"]
    assert trial["mode"] == "auto" and not trial["outbound"]
    batch = trial["batch"]
    assert batch["hits"] == 117 and len(batch["rows"]) == 120
    assert batch["rows"][0]["content"] == "Hello" and batch["rows"][0]["template"] == "hello"
    assert all(r["reason"] and not r["content"] for r in batch["rows"][1:4])
    assert not ReviewSettings.objects.exists() and not ReviewReply.objects.exists()
    data["trial_proof"] = trial["trial_proof"]
    data["templates"][0]["content"] = "Changed"
    assert save() == 400
    data["templates"][0]["content"] = "Hello"
    assert save() == 200 and not ReviewReply.objects.exists()


def test_normalized_platform_snapshot_fallback_and_explicit_removal(setup):
    from unittest.mock import patch
    from django.utils import timezone as clock
    from apps.sales_reviews.models import ReviewSettings, ReviewEvent, ProductReview, ReviewReply
    from apps.sales_reviews.service import synchronize, decision
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    row.product, row.stars, row.sku = "p", 5, "s"
    row.save()
    for i in range(9):
        ProductReview.objects.create(store=store, platform=row.platform, shop=row.shop, product="p", sku="s",
            external_id=f"extra-{i}", posted=row.posted, stars=4 if i<3 else 5)
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=clock.now()-timedelta(minutes=6))
    def summary():
        return client.get(BASE, {"view":"product","store_id":store.pk,"product":"p"}).data["data"]
    with patch("apps.sales_reviews.service.client_for") as factory, patch("apps.sales_reviews.service.shopee_rows") as read:
        api = factory.return_value
        api.authorization.platform = row.platform
        api.authorization.platform_store_id = row.shop
        def sync(**values):
            read.return_value = [(row.external_id,dict(product="p",sku="s",stars=5,posted=row.posted,
                text=row.text,replied=False,response="",**values))]
            synchronize(cfg)
        sync(official_rating=4.8)
        data = summary()
        assert data["lifetime"]["avg"] == 4.7 and data["rating"]["value"] == 4.8
        assert data["week"]["avg"] == 4.7
        assert data["trend"][-1]["stars"] == {4:3, 5:7}
        single = client.get(BASE, {"view":"product","store_id":store.pk,"product":"p","sku":"s"}).data["data"]
        assert single["rating"]["value"] == 4.7
        listing = client.get(BASE, {"view":"stats","group":"platform"}).data["data"]
        assert listing["products"]["rows"][0]["official"] == 4.8
        sync(official_rating=None)
        data = summary()
        assert data["rating"]["value"] == 4.7 and data["rating"]["source"] == "已同步评价加权"
        assert any(e["value"] == 4.8 for e in data["rating_history"])
        read.return_value = []
        synchronize(cfg)
        row.refresh_from_db()
        assert row.removed_at is None
        sync(confirmed_removed=True)
        sync(confirmed_removed=True)
        sync()
        row.refresh_from_db()
        assert row.removed_at and row.text == "Bad"
        assert ReviewEvent.objects.filter(kind="removed", review=row).count() == 1
        assert decision(row,cfg)[0] == "skip"
        detail = client.get(BASE, {"view":"detail","review":row.pk}).data["data"]
        assert detail["reply_state"] == "平台已删除" and detail["removed_at"]
        assert not ReviewReply.objects.exists()


def test_scoped_badges_old_cases_and_personal_order(setup):
    from django.utils import timezone as clock
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ProductReview
    from tests.test_reviews_v3 import BASE, user_for, grant, client_for, READ
    from apps.permissions.models import DataScope
    client, actor, store, first = setup
    other = StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code="other", name="other",
                                       country_code="PH", currency="PHP", timezone="Asia/Manila")
    now = clock.now()
    first.posted = now-timedelta(days=20)
    first.first_seen_at = now-timedelta(days=1)
    first.save()
    due = {}
    for n in range(5):
        row = first if n == 0 else ProductReview.objects.create(store=store if n==1 else other,
            shop="9", platform="shopee", stars=1, external_id=f"badge-{n}", first_seen_at=now-timedelta(minutes=n),
            posted=now)
        issue = detect(row, dict(DEFAULT, auto_assign=True, owner=actor.pk))
        due[row.pk] = issue.due
    def read(c, **params):
        return c.get(BASE, {"view":"issues","stage":"open",**params}).data["data"]
    selected = read(client,stores=str(store.pk))
    assert selected["count"] == 2 and selected["badge"] == 5
    assert selected["rows"][0]["id"] == first.pk
    today = now.astimezone(BJ).date().isoformat()
    dated = read(client,stores=str(store.pk),start=today,end=today)
    assert dated["count"] == 1 and dated["badge"] == 5
    mine = read(client, mine="1")
    assert [r["id"] for r in mine["rows"]] == sorted(due,key=due.get)
    reader = user_for(store.tenant, "limited")
    grant(reader, READ, DataScope.ScopeType.CUSTOM, {"store_ids":[str(store.pk)]})
    visible = read(client_for(reader))
    assert visible["count"] == visible["badge"] == 2


def test_card_clock_stop_and_reentry(setup):
    from unittest.mock import patch
    from django.utils import timezone as clock
    from apps.sales_reviews.alerts import transition, scan_due
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    initial = clock.now()
    row.first_seen_at = initial
    row.posted = initial-timedelta(days=1)
    row.save()
    policy = dict(DEFAULT, enabled=True, owner=actor.pk, auto_assign=True)
    config = ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    issue = detect(row, policy)
    def detail(at):
        with patch("apps.sales_reviews.alerts.timezone.now",return_value=at), patch(
                "apps.integrations.feishu_delivery.system_url", side_effect=lambda path: "https://example.invalid"+path):
            return client.get(BASE, {"view":"detail","review":row.pk}).data["data"]["card"]
    first = detail(initial)
    late = detail(initial+timedelta(hours=2))
    assert first["generated"] == initial and late["generated"] == initial+timedelta(hours=2)
    assert first["due"] == late["due"] == issue.due and late["countdown"] == "已到期"
    assert first["countdown"].startswith("剩余") and "北京时间" in str(first)
    config.alerts["enabled"] = False
    config.save()
    assert detail(initial)["blocked"] == "通知关闭"
    config.alerts.update(enabled=True,stars=[2,3])
    config.save()
    assert detail(initial)["blocked"] == "星级未启用"
    config.alerts.update(stars=[1,2,3])
    config.save()
    issue = transition(row,actor,"resolve",issue.version,note="resolved")
    count = ReviewEvent.objects.count()
    with patch("apps.sales_reviews.alerts.timezone.now",return_value=issue.due+timedelta(days=1)):
        scan_due()
    final = detail(issue.due+timedelta(days=1))
    assert final["blocked"] == "已解决" and final["routes"] == [] and final["receivable"] == 0
    assert final["links"] == first["links"] and ReviewEvent.objects.count() == count


def test_translation_reads_hit_cache_and_never_leak_into_reply(setup):
    from hashlib import sha256
    from apps.sales_reviews.models import ReviewTranslation, ReviewReply
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    def read():
        d = client.get(BASE, {"view":"detail", "review":row.pk}).data["data"]
        assert d["text"] == row.text and not d["suggestion"] and not d["response"]
        return d["chinese"],d["translation"]
    assert "未翻译" in read()[1]
    cached = ReviewTranslation.objects.create(review=row,source_digest=sha256(row.text.encode()).hexdigest(),chinese="不满意")
    assert read() == read() == ("不满意","中文译文")
    cached.failed = True
    cached.save()
    assert read() == ("","翻译失败")
    row.text = "New content"
    row.save()
    assert "失效" in read()[1]
    row.text=""
    row.save()
    assert read() == ("","仅评分")
    assert ReviewTranslation.objects.count() == 1 and not ReviewReply.objects.exists()


def test_feishu_roles_binding_and_unreachable_filter(setup):
    from apps.integrations.models import FeishuConnection, FeishuIdentity, FeishuConfigRule, FeishuDelivery
    from apps.sales_reviews.models import ReviewPolicy, ReviewReply
    from apps.sales_reviews.alerts import SCENE, routes
    from tests.test_reviews_v3 import BASE, user_for, READ, MANAGE, grant
    client, actor, store, row = setup
    unbound = user_for(store.tenant, "unbound")
    denied = user_for(store.tenant, "no_scope")
    for code in (READ,MANAGE):
        grant(unbound,code)
    for user in (actor,unbound):
        user.full_name = "same"
        user.save()
    policy = dict(DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, supervisor=actor.pk,
                  recipients=[actor.pk,unbound.pk,denied.pk], channels=["feishu","internal"])
    ReviewPolicy.objects.create(store=store,editor=actor,alerts=policy)
    detect(row, policy)
    def card():
        return client.get(BASE,{"view":"detail","review":row.pk}).data["data"]["card"]
    def count():
        return client.get(BASE,{"view":"issues","stage":"open","no_receiver":"1"}).data["data"]["count"]
    assert count() == 1 and "应用连接未启用" in str(card()["routes"])
    audit = dict(tenant=store.tenant,created_by=actor,updated_by=actor)
    FeishuConnection.objects.create(**audit,enabled=True,app_id="fixture",app_secret_ref="TEST_ONLY")
    assert "未绑定飞书" in str(card()["routes"])
    for user in (actor,denied):
        FeishuIdentity.objects.create(tenant=store.tenant,user=user,open_id=f"sample-{user.pk}")
    assert "未命中" in str(card()["routes"]) and count() == 1
    FeishuConfigRule.objects.create(**audit,kind="notification",name="fixture",code="fixture",enabled=True,
                                    config={"scene":SCENE,"recipient_user_ids":[actor.pk,unbound.pk,denied.pk]})
    preview = card()
    assert preview["receivable"] == 1 and count() == 0 and not preview["delivery"]
    assert not any(r["id"]==denied.pk for r in preview["routes"])
    current = routes(store, policy, actor.pk, "到期升级")
    for channel in ("internal","feishu"):
        person, = [r for r in current if r["id"]==actor.pk and r["channel"]==channel]
        assert all(role in person["role"] for role in ("负责人","指定接收人","主管"))
    staff = client.get(BASE,{"view":"config","store":store.pk}).data["data"]["staff"]
    assert len({p["name"] for p in staff if "same" in p["name"]}) == 2
    assert {p["id"] for p in staff} == {actor.pk,unbound.pk}
    assert not FeishuDelivery.objects.exists() and not ReviewReply.objects.exists()


def test_missing_revoked_and_active_staff_assignment(setup):
    from apps.sales_reviews.alerts import default_owner, stage_routes, transition
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from tests.test_reviews_v3 import BASE, user_for, READ, MANAGE, grant
    from apps.permissions.models import DataScope
    client, manager, store, row = setup
    user = user_for(store.tenant, "before")
    for code in (READ, MANAGE):
        grant(user, code, DataScope.ScopeType.CUSTOM, {"store_ids":[str(store.pk)]})
    policy = dict(DEFAULT, enabled=True,auto_assign=True)
    assert not default_owner(store,policy)
    store.operator = user
    assert default_owner(store,policy) == user
    user.is_active = False
    user.save()
    assert not default_owner(store, policy)
    user.is_active = True
    user.save()
    policy.update(owner=user.pk,recipients=[user.pk])
    ReviewPolicy.objects.create(store=store,editor=manager,alerts=policy)
    row.first_seen_at = row.posted+timedelta(days=1)
    row.save()
    issue = detect(row,policy)
    assert issue.owner_id == user.pk and issue.started == row.first_seen_at
    deadline = issue.due
    DataScope.objects.filter(role__code=f"{MANAGE}-{user.pk}").update(config={"store_ids":["999999"]})
    assert not default_owner(store, policy)
    detail = client.get(BASE, {"view":"detail","review":row.pk}).data["data"]
    assert user.pk not in {p["id"] for p in detail["staff"]}
    assert detail["card"]["owner_name"] == "需重新指派"
    lost = client.get(BASE, {"view":"issues","revoked":"1"}).data["data"]
    assert lost["handoff"]["revoked"] == 1 and lost["handoff"]["earliest"] == deadline
    assert [r["id"] for r in lost["rows"]] == [row.pk]
    for stage in ("unassigned","open"):
        assert client.get(BASE, {"view":"issues","stage":stage}).data["data"]["count"] == 1
    issue = transition(row,manager,"assign",issue.version,manager.pk)
    assert issue.due == deadline and issue.owner_id == manager.pk
    assert client.get(BASE, {"view":"issues","revoked":"1"}).data["data"]["count"] == 0
    assert all(r["id"] != user.pk for r in stage_routes(issue,"到期升级"))
    assert ReviewEvent.objects.filter(review=row, action="转交",data__previous_owner=user.pk).exists()


def test_readonly_all_mutations_rejected(setup):
    from tests.test_reviews_v3 import BASE, user_for, READ, grant, client_for
    from apps.sales_reviews.models import ReviewSettings, ReviewCase, ReviewPolicy, ReviewEvent, ReviewReply
    from unittest.mock import patch
    _, _, store, row = setup
    reader = user_for(store.tenant, "reader")
    grant(reader,READ)
    client = client_for(reader)
    assert client.get(BASE, {"view":"detail","review":row.pk}).data["data"]["manage"] is False
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue:
        for action in ("assign","configure","settings","sync","history","follow","copy","mapping","preview","reply"):
            assert client.post(f"{BASE}{store.pk}/{action}/",{"id":row.pk},format="json").status_code in (403,404)
        enqueue.assert_not_called()
    assert not any(m.objects.exists() for m in (ReviewSettings,ReviewCase,ReviewPolicy,ReviewEvent,ReviewReply))


def test_handoff_unassigned_unreachable_intersection_and_history(setup):
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.alerts import transition, preview_card
    from apps.sales_reviews.models import ReviewPolicy, ProductReview
    from django.utils import timezone as clock
    client, actor, store, row = setup
    cfg = dict(DEFAULT,enabled=True,channels=["feishu"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=cfg)
    now = clock.now()
    row.first_seen_at = now-timedelta(hours=3)
    row.save()
    first = detect(row,cfg)
    assert first.state == "unassigned"
    for i in range(3):
        other = ProductReview.objects.create(store=store,shop="9",platform="shopee",stars=1,
            external_id=f"handoff-{i}",posted=now-timedelta(hours=5),first_seen_at=now)
        issue = detect(other,dict(cfg,auto_assign=True,owner=actor.pk),historical=i==2)
        if i==1:
            issue = transition(other,actor,"resolve",issue.version,note="done")
            assert preview_card(other,issue,"test")["blocked"] == "已解决"
        if i==2:
            assert preview_card(other,issue,"test")["blocked"] == "历史回补"
    def read(stage):
        return client.get(BASE, {"view":"issues","stage":stage,"no_receiver":"1"}).data["data"]
    assert read("open")["count"] == 2
    for key in ("late","unassigned"):
        result = read(key)
        assert result["count"] == 1 and result["rows"][0]["id"] == row.pk
    assert not client.get(BASE,{"view":"detail","review":row.pk}).data["data"]["card"]["delivery"]


def test_cursor_task_history_recovery_and_no_outbound(setup):
    from unittest.mock import patch
    from django.utils import timezone as clock
    from apps.sales_reviews.models import ReviewEvent, ReviewSettings, ReviewReply, ReviewPolicy, ProductReview
    from apps.sales_reviews.tasks import sync_reviews, dispatch_review_sync
    from apps.integrations.models import FeishuDelivery
    from tests.test_reviews_v3 import BASE
    client, actor, store, _ = setup
    last = clock.now()-timedelta(hours=1)
    cfg = ReviewSettings.objects.create(store=store,editor=actor,scheduled=True,last_sync=last,auto_enabled=True,
        enabled_since=last, templates=[dict(name="en", language="en", content="Thanks")],
        rules=[dict(template="en", stars=[5], priority=1, enabled=True, include=[],exclude=[])])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT,enabled=True), sync_minutes=5)
    def page(pk,more,stars=5):
        item = dict(comment_id=pk,item_id=5,model_sku="s",comment="great",rating_star=stars,
                    create_time=int((last+timedelta(minutes=1)).timestamp()))
        return {"response":{"item_comment_list":[item],"more":more,"next_cursor":"c"}}
    def job():
        args = enqueue.call_args.kwargs["args"]
        sync_reviews(*args)
        sync_reviews(*args)
        cfg.refresh_from_db()
        return ReviewEvent.objects.get(pk=args[2])
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue, \
            patch("apps.sales_reviews.service.client_for") as factory, \
            patch("apps.sales_reviews.service.post_reply",side_effect=AssertionError) as send, \
            patch("apps.integrations.feishu_delivery.enqueue_rule",side_effect=AssertionError) as notice:
        api = factory.return_value
        api.authorization.platform, api.authorization.platform_store_id = "shopee","9"
        api._request.side_effect = [page(801,True),page(802,True)]
        dispatch_review_sync()
        dispatch_review_sync()
        assert enqueue.call_count == 1
        failed = job()
        assert failed.status == "failed" and "游标重复" in failed.data["reason"] and cfg.last_sync == last
        api._request.side_effect = [page(801,True),page(802,False)]
        assert client.post(f"{BASE}{store.pk}/sync/", {}, format="json").status_code == 200
        success = job()
        assert success.status == "success" and success.data["added"] == 0 and cfg.last_sync > last
        assert success.data["read_ms"] >= 0 and success.data["save_ms"] >= 0
        assert ProductReview.objects.filter(external_id__in=["801","802"]).count()==2
        recent = cfg.last_sync
        day = (last+timedelta(minutes=1)).astimezone(BJ).date().isoformat()
        api._request.side_effect = [page(803,False,1)]
        assert client.post(f"{BASE}{store.pk}/history/",{"start":day,"end":day},format="json").status_code == 200
        history = job()
        assert history.status=="success" and cfg.last_sync == recent and len(history.data["window"])==2
        assert history.data["sync_kind"] == "七日内补录"
        assert history.data["earliest"] == history.data["latest"]
        assert history.data["coverage_complete"] is True
        archived = ProductReview.objects.get(external_id="803")
        assert archived.imported_history and not hasattr(archived, "issue")
        send.assert_not_called()
        notice.assert_not_called()
    assert not ReviewReply.objects.exists() and not FeishuDelivery.objects.exists()
    assert not ReviewEvent.objects.filter(status__in=["queued","running","unknown"]).exists()


def test_rule_content_modes_and_manual_fallback(setup):
    from apps.sales_reviews.models import ReviewSettings, ReviewReply
    from apps.sales_reviews.service import decision
    _, actor, store, row = setup
    row.stars = 5
    rules = [dict(template="low", enabled=True, stars=[4,5],priority=10, include=[],exclude=[], content_mode="text"),
             dict(template="exact", enabled=True, stars=[4,5],priority=1, include=["good day"],exclude=["late parcel"],content_mode="text"),
             dict(template="empty", enabled=True, language="en", stars=[5], priority=2,include=[],exclude=[],content_mode="empty")]
    settings = ReviewSettings(store=store,editor=actor,auto_enabled=True,enabled_since=row.posted,
        templates=[dict(name=k,language="en",content=k) for k in ("low","exact","empty")],rules=rules)
    for stars, text, expected in [(5,"   ",("auto","empty")),(5,"Ｇｏｏｄ    DAY",("auto","exact")),
                                  (4,"GOOD day",("confirm","exact")),(5,"GOOD DAY late   PARCEL",("manual","")),
                                  (5,"OK",("auto","low")),(5,"REFUND",("manual",""))]:
        row.stars, row.text = stars,text
        trace = {}
        assert decision(row,settings,trace) == expected
        if expected[0]=="manual":
            assert trace["reason"]
        else:
            assert trace["template"] == expected[1] and trace["priority"] in (1,2,10)
    assert not ReviewReply.objects.exists()


def test_batch_reasons_and_unknown_receipt_recheck(setup):
    from unittest.mock import patch
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewSettings, ReviewReply, ProductReview
    client, actor, store, row = setup
    cfg = ReviewSettings.objects.create(store=store, editor=actor,templates=[dict(name="en",language="en",content="Thanks")],
        rules=[dict(template="en",stars=[5],enabled=True,priority=1,include=[],exclude=[])])
    items = [ProductReview.objects.create(store=store,platform=row.platform,shop=row.shop,posted=row.posted,stars=5,
        text=text,external_id=str(700+n),replied=n==2) for n,text in enumerate(("Great","Refund","Ok","Great"))]
    ReviewReply.objects.create(review=items[-1],operator=actor,automatic=False,content="snapshot",status="unknown")
    with patch("apps.sales_reviews.workspace.client_for") as factory, patch("apps.sales_reviews.service.post_reply") as send:
        auth = factory.return_value.authorization
        auth.platform, auth.platform_store_id, auth.expires_at = row.platform,row.shop,None
        def read():
            result = client.post(f"{BASE}{store.pk}/preview/",{"ids":[o.pk for o in items]},format="json")
            return {o["id"]:o for o in result.data["data"]["rows"]}
        data = read()
        assert data[items[0].pk]["content"]=="Thanks"
        assert "风险" in data[items[1].pk]["reason"] and data[items[2].pk]["reason"]=="已回复"
        for _ in range(2):
            receipt = read()[items[3].pk]
            assert "不可重发" in receipt["reason"] and not receipt["content"]
        cfg.templates = []
        cfg.save()
        assert "模板" in read()[items[0].pk]["reason"]
        send.assert_not_called()
    assert ReviewReply.objects.count()==1


def test_template_conflict_readonly_target_and_store_isolation(setup):
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ReviewSettings, ReviewReply, ReviewPolicy
    from apps.permissions.models import DataScope
    from tests.test_reviews_v3 import BASE, grant, READ, MANAGE, user_for, client_for
    _, actor, store, row = setup
    def shop(code):
        return StoreMaster.objects.create(tenant=store.tenant, platform=store.platform, code=code, name=code,
            country_code="PH",currency="PHP",timezone="Asia/Manila")
    target, readonly, valid = shop("conflict"),shop("read-only"),shop("valid")
    operator = user_for(store.tenant, "partial")
    grant(operator, READ)
    grant(operator, MANAGE, DataScope.ScopeType.CUSTOM, {"store_ids":[str(s.pk) for s in (store,target,valid)]})
    client = client_for(operator)
    template = dict(name="EN",language="en",content="Thanks",enabled=True)
    rule = dict(template="EN",enabled=True,stars=[5],priority=1,include=[],exclude=[])
    source = ReviewSettings.objects.create(store=store,editor=actor,scheduled=True,templates=[template],rules=[rule])
    existing = ReviewSettings.objects.create(store=target,editor=actor,templates=[dict(template,content="Original")])
    ReviewReply.objects.create(review=row,operator=actor,automatic=False,status="sent",content="snapshot")
    policy = ReviewPolicy.objects.create(store=store,editor=actor,alerts=dict(DEFAULT,owner=actor.pk))
    issue = detect(row,policy.alerts)
    due = issue.due
    url = f"{BASE}{store.pk}/"
    config = client.get(BASE,{"view":"config","store":store.pk}).data["data"]
    assert client.post(url+"configure/",dict(config,templates=[]),format="json").status_code==400
    config["alerts"]["hours"][0]=6
    assert client.post(url+"configure/",config,format="json").status_code==200
    source.refresh_from_db()
    issue.refresh_from_db()
    assert source.scheduled and source.templates == [template] and issue.due==due
    assert not ReviewPolicy.objects.filter(store=target).exists()
    payload = dict(version=1,sections=["reply"],targets=[target.pk,readonly.pk,valid.pk])
    result = client.post(url+"copy/",payload,format="json").data["data"]["rows"]
    assert "同名" in result[0]["reason"] and "只读" in result[1]["reason"] and not result[2]["reason"]
    payload.update(confirm=True,versions={str(r["id"]):r["version"] for r in result if "version" in r})
    actual = client.post(url+"copy/",payload,format="json").data["data"]["rows"]
    assert [r["saved"] for r in actual] == [False,False,True]
    copied = ReviewSettings.objects.get(store=valid)
    assert not copied.auto_enabled and not copied.scheduled and not copied.rules[0]["enabled"]
    assert not ReviewSettings.objects.filter(store=readonly).exists()
    existing.refresh_from_db()
    assert existing.templates[0]["content"] == "Original"
    assert ReviewReply.objects.get().content == "snapshot"


def test_single_review_trace_from_sync_to_reopen(setup):
    from unittest.mock import patch
    from django.utils import timezone as clock
    from tests.test_reviews_v3 import BASE, user_for, grant, READ, MANAGE
    from apps.sales_reviews.alerts import transition
    from apps.sales_reviews.models import ReviewPolicy, ReviewSettings, ProductReview, ReviewReply
    from apps.sales_reviews.tasks import sync_reviews
    client, actor, store, _ = setup
    other = user_for(store.tenant,"next")
    grant(other,READ)
    grant(other,MANAGE)
    now = clock.now()
    cfg = ReviewSettings.objects.create(store=store,editor=actor,last_sync=now-timedelta(minutes=10))
    ReviewPolicy.objects.create(store=store,editor=actor,alerts=dict(DEFAULT,enabled=True,auto_assign=True,
        owner=actor.pk,channels=["feishu"]))
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue,patch("apps.sales_reviews.service.client_for") as factory:
        api = factory.return_value
        api.authorization.platform,api.authorization.platform_store_id="shopee","9"
        comment = dict(comment_id=937,item_id=3,model_sku="s",rating_star=1,comment="damaged",create_time=int(now.timestamp()))
        api._request.return_value={"response":{"item_comment_list":[comment],"more":False}}
        result=client.post(f"{BASE}{store.pk}/sync/",{},format="json").data["data"]
        sync_reviews(*enqueue.call_args.kwargs["args"])
    review=ProductReview.objects.get(external_id="937")
    issue=transition(review,actor,"assign",review.issue.version,other.pk)
    for action in ("submit","resolve","reopen"):
        issue=transition(review,other,action,issue.version,note="contact user@example.invalid")
    detail=client.get(BASE,{"view":"detail","review":review.pk}).data["data"]
    events=detail["events"]
    assert {"首次同步","转交","提交复核","解决","重开"} <= {e["action"] for e in events}
    assert all(e["actor"] and e["created"] for e in events)
    assert next(e["data"]["task"] for e in events if e["kind"]=="source") == result["task"]
    assert any(e["status"]=="preview" and e["data"]["channel"]=="feishu" for e in events)
    assert "example.invalid" not in str(events)
    assert not ReviewReply.objects.exists() and not detail["card"]["delivery"]


def test_active_metrics_keep_history_but_alarms_ignore_history_and_deleted(setup):
    from django.utils import timezone
    from apps.sales_reviews.models import ProductReview, ReviewPolicy, ReviewEvent
    from apps.sales_reviews.product_alerts import refresh
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    now = timezone.now()
    row.product, row.stars, row.imported_history = "mix", 5, False
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True))
    for idx in range(3):
        ProductReview.objects.create(store=store, platform=row.platform, shop=row.shop, product="mix",
            external_id=f"archive-{idx}", posted=now, stars=1, imported_history=True)
    events = ReviewEvent.objects.filter(kind="product_alert", finished=None)
    refresh(store, {"mix"}, now, scheduled=True)
    assert not events.exists()
    row.stars = 1
    row.save()
    refresh(store, {"mix"}, now, scheduled=True)
    assert events.get().data["samples"] == 1
    row.removed_at = now
    row.save()
    refresh(store, {"mix"}, now, scheduled=True)
    assert not events.exists()
    assert client.get(BASE, {"view":"list"}).data["data"]["count"] == 3
    assert client.get(BASE, {"view":"product", "product":"mix", "store_id":store.pk}).data["data"]["lifetime"]["avg"] == 1
    assert client.get(BASE, {"view":"detail","review":row.pk}).data["data"]["removed_at"]


def test_retry_only_latest_failed_sync_in_its_original_scope(setup):
    from apps.sales_reviews.models import ReviewEvent, ReviewSettings
    from apps.sales_reviews.tasks import submit_sync
    from rest_framework.exceptions import ValidationError
    _, actor, store, _ = setup
    cfg = ReviewSettings.objects.create(store=store, editor=actor)
    fail = ReviewEvent.objects.create(store=store, kind="sync", status="failed", data={"window":[]})
    with pytest.raises(ValidationError):
        submit_sync(cfg, actor, retry=fail.pk, window=(FRIDAY, FRIDAY + timedelta(days=1)))
    from unittest.mock import patch
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as enqueue:
        result = submit_sync(cfg, actor, retry=fail.pk)
        enqueue.assert_called_once()
    assert result["task"] != fail.pk
    ReviewEvent.objects.filter(pk=result["task"]).update(status="success")
    with pytest.raises(ValidationError):
        submit_sync(cfg, actor, retry=fail.pk)
    assert ReviewEvent.objects.filter(kind="sync").count() == 2


def test_order_detail_requires_separate_order_scope(setup):
    from tests.test_reviews_v3 import BASE, grant
    from tests.test_sales_management import create_order
    client, actor, store, row = setup
    order = create_order(store.tenant, store, "linked")
    row.order_ref = order.external_order_id
    row.save()
    def detail():
        return client.get(BASE, {"view":"detail","review":row.pk}).data["data"]
    assert detail()["linked_order"] is None
    assert detail()["order_reason"] == "无订单查看权限"
    assert not detail()["order_id"] and not detail()["after_cases"]
    grant(actor,"sales_management.orders.view")
    assert detail()["linked_order"] == order.external_order_id
    assert detail()["order_id"] == order.pk
    assert detail()["order_status"] == order.normalized_status
    from apps.sales_management.aftersales import AftersalesCase, READ
    case = AftersalesCase.objects.create(store=store, tenant=store.tenant, order=order,
                                         source_key="local", return_status="pending")
    assert not detail()["after_cases"]
    grant(actor, READ)
    assert detail()["after_cases"][0]["id"] == case.pk
    row.order_ref = "unlinked"
    row.save()
    assert detail()["linked_order"] is None


def test_two_platform_three_variants_drill_and_empty_days(setup):
    from apps.products.models import ProductSKU, ProductSPU
    from apps.listings.models import PlatformProductDetail
    from apps.masterdata.models import StoreMaster, PlatformMaster
    from apps.sales_reviews.models import ProductReview
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    tenant = store.tenant
    platform = PlatformMaster.objects.create(tenant=tenant, code="lz", name="Lazada", platform_type="lazada")
    peer = StoreMaster.objects.create(tenant=tenant, platform=platform, code="lz", name="lz",
                                        country_code="PH", currency="PHP", timezone="Asia/Manila")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="RANGE", product_name="Test")
    day = row.posted.astimezone(BJ).date()
    ids = {}
    for index in range(3):
        code = f"size-{index}"
        sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code=code, product_name="Test")
        for shop in (store, peer):
            PlatformProductDetail.objects.create(tenant=tenant, store=shop, platform=shop.platform,
                platform_product_id="p", platform_variant_id=code, platform_sku=code, internal_sku=sku)
            item = ProductReview.objects.create(store=shop, product="p", sku=code, posted=row.posted,
                external_id=str(index), shop=shop.code, platform=shop.platform.platform_type, stars=index+1)
            ids[shop.pk,code] = item.pk
    params = dict(view="product", spu=spu.pk, start=day-timedelta(days=2), end=day)
    data = client.get(BASE, params).data["data"]
    assert [point["total"] for point in data["trend"]] == [0,0,6]
    assert len(data["comparison"]) == 6
    assert sorted((r["total"],r["avg"]) for r in data["sku_summary"]) == [(2,1),(2,2),(2,3)]
    assert {g["platform"]: (g["valid"],g["avg"]) for g in data["by_platform"]} == {
        "shopee":(3,2), "lazada":(3,2)}
    assert {g["store_id"]:g["total"] for g in data["by_store"]} == {store.pk:3,peer.pk:3}
    for group in data["by_platform"]:
        rows = client.get(BASE,dict(params,view="list",product_platform=group["platform"])).data["data"]["rows"]
        assert len(rows)==3 and all(r["platform"]==group["platform"] for r in rows)
    from apps.sales_reviews.models import ReviewPolicy
    ProductReview.objects.filter(pk__in=ids.values()).update(text="broken broken")
    ReviewPolicy.objects.create(store=peer, alerts={"topic_rules":{"质量":["defective"]}}, editor=actor)
    result = client.get(BASE, params).data["data"]
    assert result["keywords"]["broken"] == 3
    assert result["keyword_scores"]["broken"] == 2
    assert result["topic_scores"]["破损"] == 2
    hits = client.get(BASE,dict(params,view="list",keyword="broken")).data["data"]["rows"]
    assert {r["id"] for r in hits} == {pk for (s,k),pk in ids.items() if s==store.pk}
    for shop in (store,peer):
        scoped = client.get(BASE, dict(params, stores=shop.pk)).data["data"]
        assert len(scoped["comparison"]) == 3
        for variant in scoped["comparison"]:
            assert variant["platform"] == shop.platform.platform_type
            result = client.get(BASE, dict(params, view="list", store_id=shop.pk, product="p",
                sku=variant["sku"], stars=int(variant["avg"]), start=day)).data["data"]
            assert variant["total"] == result["count"] == 1
            assert result["rows"][0]["id"] == ids[shop.pk, variant["sku"]]
    empty = client.get(BASE, dict(view="stats", stores=peer.pk,
        start=day-timedelta(days=2), end=day-timedelta(days=1))).data["data"]
    assert empty["avg"] is None and empty["valid"] == 0
    assert [point["total"] for point in empty["trend"]] == [0,0]


def test_scanner_twenty_shop_budget_isolates_failure_and_drains(setup):
    from unittest.mock import patch
    from apps.masterdata.models import StoreMaster
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from apps.sales_reviews.tasks import scan_product_alerts
    from apps.sales_reviews.product_alerts import refresh
    _, actor, store, _ = setup
    shops = [store] + [StoreMaster.objects.create(tenant=store.tenant, platform=store.platform,
        code=f"drain{i}", name=f"drain{i}", country_code="PH", currency="PHP", timezone="Asia/Manila")
        for i in range(21)]
    for shop in shops:
        ReviewPolicy.objects.create(store=shop, editor=actor, alerts=dict(DEFAULT, enabled=True))
    def run(shop,*args,**kwargs):
        if shop == store:
            raise ValueError("private store data")
        refresh(shop,*args,**kwargs)
    with patch("apps.sales_reviews.product_alerts.refresh",side_effect=run) as action:
        scan_product_alerts()
        assert action.call_count == 20
        assert ReviewPolicy.objects.filter(product_checked_at=None).count() == 3
        scan_product_alerts()
        assert ReviewPolicy.objects.filter(product_checked_at=None).count() == 1
    event = ReviewEvent.objects.get(kind="scan_error")
    assert "private" not in str(event.data)
    ReviewEvent.objects.filter(pk=event.pk).update(created=event.created-timedelta(minutes=2))
    scan_product_alerts()
    assert not ReviewPolicy.objects.filter(product_checked_at=None).exists()
    event.refresh_from_db()
    assert event.finished


def test_recheck_coalesces_and_does_not_reclassify_existing_imports(setup):
    from unittest.mock import patch
    from apps.sales_reviews.models import ReviewSettings, ReviewPolicy, ReviewEvent
    from apps.sales_reviews.tasks import dispatch_review_sync, sync_reviews
    from django.utils import timezone as clock
    _, actor, store, row = setup
    store.platform.platform_type = "lazada"
    store.platform.save()
    row.platform, row.imported_history = "lazada", True
    row.save()
    cfg = ReviewSettings.objects.create(store=store, editor=actor, scheduled=True, last_sync=clock.now()-timedelta(hours=1))
    ReviewPolicy.objects.create(store=store, editor=actor, sync_minutes=10, alerts={"recheck_hours":12})
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async") as dispatch:
        dispatch_review_sync()
        dispatch_review_sync()
        dispatch.assert_called_once()
    job = ReviewEvent.objects.get(kind="sync")
    assert job.data["recheck"]
    with patch("apps.sales_reviews.service.client_for") as client, patch("apps.sales_reviews.service.lazada_rows") as read:
        api = client.return_value.authorization
        api.platform, api.platform_store_id = "lazada", row.shop
        read.return_value = [(row.external_id,dict(stars=2,posted=row.posted,text="edited",replied=False,response=""))]
        sync_reviews(cfg.pk,None,job.pk)
        assert read.call_args.args[2] is None
    job.refresh_from_db()
    row.refresh_from_db()
    assert job.status == "success" and row.imported_history and row.text == "edited"
    assert not hasattr(row, "issue")
    with patch("apps.sales_reviews.tasks.sync_reviews.apply_async"), patch(
            "apps.sales_reviews.tasks.timezone.now",return_value=clock.now()+timedelta(hours=1)):
        dispatch_review_sync()
    assert not ReviewEvent.objects.filter(kind="sync").latest("pk").data["recheck"]


def test_batch_reuse_translation_only_matching_current_store_and_digest(setup):
    from hashlib import sha256
    from apps.sales_reviews.models import ProductReview, ReviewTranslation, ReviewReply
    from tests.test_reviews_v3 import BASE
    client, actor, store, row = setup
    digest = sha256(row.text.encode()).hexdigest()
    ReviewTranslation.objects.create(review=row,source_digest=digest,chinese="不满意")
    def create(key,text):
        return ProductReview.objects.create(store=store,platform=row.platform,shop=row.shop,
            stars=1,posted=row.posted,external_id=key,text=text)
    same = create("same",row.text)
    missing = create("miss","Other")
    def retry():
        return client.post(f"{BASE}{store.pk}/translate/", {"ids":[row.pk,same.pk,missing.pk]},format="json").data["data"]
    assert retry() == {"cached":1,"copied":1,"unavailable":1}
    assert retry() == {"cached":2,"copied":0,"unavailable":1}
    assert same.translation.chinese == "不满意"
    row.text = "Changed"
    row.save()
    assert retry() == {"cached":1,"copied":0,"unavailable":2}
    assert ReviewTranslation.objects.count() == 2 and not ReviewReply.objects.exists()


def test_lazada_rate_limit_interrupts_waiting_worker_before_next_http():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from unittest.mock import Mock, patch
    from apps.sales_reviews.platforms import _LazadaReviewReads
    client = Mock()
    gate = _LazadaReviewReads(client)
    waiting, release = Event(), Event()
    pauses = []
    def sleep(delay):
        pauses.append(delay)
        waiting.set()
        assert release.wait(3)
    with patch("time.monotonic", return_value=100), patch("time.sleep", side_effect=sleep), ThreadPoolExecutor(2) as pool:
        gate.request("GET", "https://example.invalid")
        future = pool.submit(gate.request, "GET", "https://example.invalid")
        assert waiting.wait(2)
        throttle = pool.submit(gate.defer,2)
        try:
            throttle.result(timeout=1)
        finally:
            release.set()
        future.result(timeout=2)
    assert pauses == [0.25, 2]


def test_quick_counts_match_each_click_across_dates_and_custom_stars(setup):
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewPolicy, ProductReview
    client,actor,store,row=setup
    ReviewPolicy.objects.create(store=store, editor=actor, alerts={"stars":[1,2]})
    day = row.posted.astimezone(BJ).date()
    ProductReview.objects.create(store=store,platform=row.platform,shop=row.shop,external_id="old",
        posted=row.posted-timedelta(days=50),stars=1)
    ProductReview.objects.create(store=store,platform=row.platform,shop=row.shop,external_id="neutral",
        posted=row.posted,stars=3,replied=True,first_seen_at=row.posted)
    args = dict(view="list", stores=str(store.pk), start=day, end=day)
    data = client.get(BASE, dict(args,quick_counts="1")).data["data"]["quick_counts"]
    assert data == dict(all=2,low=1,openable=1,risk=1,open=2,late=1)
    for key,params in [("all",{}),("low",dict(metric="low")),("openable",dict(state="open")),
                       ("risk",dict(quick="risk")),("open",dict(quick="open")),("late",dict(quick="late"))]:
        base = dict(view="list", stores=str(store.pk)) if key in ("open","late") else args
        assert client.get(BASE,dict(base,**params)).data["data"]["count"] == data[key]


def test_unchanged_config_keeps_default_topics_and_alerts_inherited(setup):
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ReviewPolicy
    client, _, store, _ = setup
    cfg = client.get(BASE, {"view": "config", "store": store.pk}).json()["data"]
    cfg["alerts"].setdefault("event_rules", {})
    cfg["alerts"].setdefault("product_owners", {})
    url = f"{BASE}{store.pk}/configure/"
    assert client.post(url, cfg, format="json").status_code == 200
    assert ReviewPolicy.objects.get(store=store).overrides == []
    cfg = client.get(BASE, {"view": "config", "store": store.pk}).json()["data"]
    cfg["alerts"]["topic_rules"]["包装"].append("box")
    assert client.post(url, cfg, format="json").status_code == 200
    assert ReviewPolicy.objects.get(store=store).overrides == ["topics"]


def test_issue_archives_and_elapsed_day_do_not_redefine_escalation(setup):
    from tests.test_reviews_v3 import BASE
    from apps.sales_reviews.models import ProductReview
    from django.utils import timezone
    client, actor, store, row = setup
    now = timezone.now()
    row.first_seen_at = now - timedelta(hours=30)
    row.save()
    case = detect(row, dict(DEFAULT, enabled=True))
    case.due = now - timedelta(hours=25)
    case.snapshot = dict(case.snapshot, escalation_hours=48)
    case.save()
    legacy = ProductReview.objects.create(store=store, shop="9", platform="shopee", stars=2,
        external_id="archive-only", posted=now - timedelta(hours=2))
    def read(stage):
        return client.get(BASE, {"view":"issues", "stage":stage}).data["data"]
    assert [r["id"] for r in read("archive")["rows"]] == [legacy.pk]
    assert read("late24")["count"] == 0
    result = read("elapsed24")
    assert [r["id"] for r in result["rows"]] == [row.pk]
    assert result["handoff"]["elapsed24"] == result["handoff"]["legacy"] == 1


def test_unmatched_negative_categories_follow_store_rating_and_manual_correction(setup):
    from apps.sales_reviews.models import ProductReview, ReviewPolicy
    from apps.sales_reviews.workspace import PolicyInput
    from tests.test_reviews_v3 import BASE

    client, actor, store, row = setup
    categories = {"质量": ["broken"], "无内容差评": [], "其他": []}
    assert PolicyInput().validate_topic_rules(categories) == categories
    assert not PolicyInput(data={"topic_rules": {"质量": []}}, partial=True).is_valid()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts={
        "stars": [1, 2], "good": [4, 5], "topic_rules": categories})
    row.stars, row.text = 2, ""
    row.save()
    for text, stars, manual in [("bad", 1, None), ("broken", 2, None), ("ok", 3, None), ("", 2, "\n质量\n")]:
        ProductReview.objects.create(store=store, platform=row.platform, shop=row.shop, posted=row.posted,
            external_id=f"topic-{stars}-{text}", text=text, stars=stars, corrected_topics=manual)
    summary = client.get(BASE, {"view": "stats"}).data["data"]
    assert summary["topics"] == {"质量": 2, "无内容差评": 1, "其他": 1}
    for name, count in summary["topics"].items():
        result = client.get(BASE, {"view": "list", "topic": name}).data["data"]
        assert result["count"] == count
        assert all(r["topics"] == [name] for r in result["rows"])
