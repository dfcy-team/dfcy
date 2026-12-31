from datetime import timedelta
from unittest.mock import patch

import pytest

from apps.sales_reviews.alerts import DEFAULT, detect
from apps.sales_reviews.models import ProductReview, ReviewReply
from tests.test_reviews_v3 import BASE, setup  # noqa: F401
from tests.test_reviews_v4 import FRIDAY, WORK

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("holidays, minutes", [([], 120), (["2026-12-28"], 30)])
def test_report_counts_work_minutes_from_cycle_calendar(setup, holidays, minutes):
    client, actor, _, row = setup
    row.first_seen_at = FRIDAY
    issue = detect(row, dict(DEFAULT, enabled=True, owner=actor.pk, auto_assign=True,
                             calendar=dict(WORK, holidays=holidays)))
    issue.state = "resolved"
    issue.resolved = FRIDAY.replace(day=28, hour=10, minute=30)
    issue.save()
    with patch("apps.sales_reviews.workspace.timezone.now", return_value=FRIDAY.replace(day=29)):
        result = client.get(BASE, {"view": "report"}).data["data"]
    assert result["owners"][0]["minutes"] == minutes


def test_reply_breakdown_and_filtered_ids(setup):
    client, actor, store, first = setup
    def add(key, replied):
        return ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=key,
                                            posted=first.posted, stars=2, replied=replied)
    answered = add("sent", True)
    unknown = add("unknown", None)
    blocked = add("blocked", False)
    ReviewReply.objects.create(review=blocked, operator=actor, status="rejected", content="test")
    def read(**extra):
        return client.get(BASE, dict(view="list", quick_counts="1", **extra)).data["data"]
    assert read()["reply_counts"] == dict(sent=1, open=1, restricted=1, unknown=1, denominator=2)
    for key, item in [("sent", answered), ("open", first), ("restricted", blocked), ("unknown", unknown)]:
        assert [r["id"] for r in read(state=key)["rows"]] == [item.pk]
    assert read(state="sent")["reply_counts"] == read()["reply_counts"]
    assert read(stars=5)["reply_counts"]["denominator"] == 0
    unknown.reply_restricted = True
    unknown.save()
    assert read()["reply_counts"] == dict(sent=1, open=1, restricted=2, unknown=0, denominator=2)
    assert read(state="unknown")["count"] == 0


def test_next_reply_skips_two_pages_and_stays_in_order(setup):
    client, _, store, first = setup
    for index in range(1, 66):
        last = ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=str(1000+index),
            posted=first.posted+timedelta(seconds=index), stars=1, replied=None if index<65 else False)
    def read(pk):
        return client.get(BASE, dict(view="list", sort="posted", next_reply=pk)).data["data"]
    assert read(first.pk) == {"id": last.pk, "page": 3}
    assert read(last.pk) == {"id": None, "page": None}


def test_completion_uses_issue_creation_cohort_and_owner_drills(setup):
    client, actor, store, first = setup
    observed = FRIDAY.replace(day=28, hour=10, minute=30)
    def case(review, created, closed):
        review.first_seen_at = FRIDAY
        review.save()
        issue = detect(review, dict(DEFAULT, enabled=True, owner=actor.pk, auto_assign=True, calendar=WORK))
        issue.found = created
        if closed:
            issue.state = "resolved"
            issue.resolved = observed
        issue.save()
        return issue

    done = case(first, FRIDAY, True)
    for key in ("prior", "late"):
        row = ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=key,
                                           posted=FRIDAY-timedelta(days=10), stars=1, replied=False)
        case(row, FRIDAY if key=="late" else FRIDAY-timedelta(days=1), key=="prior")
    def read(**extra):
        params = dict(view="issues", date_field="found", start="2026-12-25", end="2026-12-25", stage="all")
        with patch("apps.sales_reviews.workspace.timezone.now", return_value=observed+timedelta(days=1)):
            return client.get(BASE, params | extra).data["data"]
    cohort = read()["cohort"]
    assert [cohort[k] for k in ("total", "done", "late")] == [2, 1, 1]
    assert cohort["owners"][0]["minutes"] == 120
    assert [r["id"] for r in read(stage="resolved", owner_id=actor.pk)["rows"]] == [first.pk]
    assert [r["id"] for r in read(stage="late")["rows"]] == [row.pk]
    done.state, done.resolved, done.started = "assigned", None, observed
    done.save()
    assert read()["cohort"]["done"] == 0
    assert read()["cohort"]["total"] == 2


def test_alert_evidence_keeps_trigger_sample_and_paginates_old_history(setup):
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from apps.sales_reviews.product_alerts import refresh
    client, actor, store, row = setup
    row.product, row.posted, row.stars = "sample", FRIDAY, 1
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True,
                                product_limits={"burst": 1, "score": 1}))
    refresh(store, {"sample"}, FRIDAY)
    event = ReviewEvent.objects.get(kind="product_alert", action="集中差评")
    row.stars = 5
    row.save()
    refresh(store, {"sample"}, FRIDAY+timedelta(hours=1))
    ReviewEvent.objects.bulk_create([ReviewEvent(store=store, kind="product_alert", action="低评分",
        status="preview", data={"product":"sample","topic":""}) for _ in range(50)])
    result = client.get(BASE, dict(view="product", store_id=store.pk, product=row.product, history_page=2)).data["data"]
    assert result["history_total"] == 51
    entry, = result["history"]
    assert entry["id"] == event.pk and entry["recovery"]
    assert entry["rule"]["limits"]["burst"] == 1 and entry["sample_count"] == 1
    data = client.get(BASE, dict(view="evidence", event=event.pk)).data["data"]
    assert data["rows"][0]["id"] == row.pk and data["rows"][0]["stars"] == 5
    assert data["rows"][0]["trigger_stars"] == 1
    assert not client.get(BASE, dict(view="evidence", event=event.pk+1)).data["data"]["rows"]


def test_supervisor_report_employee_scope_and_drills(setup):
    from apps.sales_reviews.models import ReviewPolicy
    from tests.test_reviews_v3 import user_for, grant, READ, MANAGE
    client, actor, store, row = setup
    employee = user_for(store.tenant, "staff")
    grant(employee, READ)
    grant(employee, MANAGE)
    cfg = dict(DEFAULT, enabled=True, auto_assign=True, owner=employee.pk, supervisor=actor.pk)
    policy = ReviewPolicy.objects.create(store=store, alerts=cfg, editor=actor)
    row.posted = FRIDAY
    row.save()
    detect(row, cfg)
    def read(**params):
        with patch("apps.sales_reviews.workspace.timezone.now",return_value=FRIDAY+timedelta(days=1)):
            return client.get(BASE, dict(view="report", scope="owner", employee=employee.pk, **params))
    from apps.sales_reviews.models import ReviewEvent
    for i, key in enumerate([row.product, "other-product"]):
        ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=f"other-{i}",
                                     posted=FRIDAY, stars=1, product=key)
        ReviewEvent.objects.create(store=store, action="集中差评", kind="product_alert",
                                   status="preview", data={"product": key})
    summary = read().data["data"]
    assert [p["product"] for p in summary["abnormal"]] == [row.product]
    for drill in ("product", "incident", "store_low"):
        result = read(drill=drill, store_id=store.pk, product=row.product).data["data"]
        assert [r["id"] for r in result["rows"]] == [row.pk]
    assert summary["total"] == 1 and summary["employees"][0]["id"] == employee.pk
    assert summary["platforms"][0]["total"] == 1
    assert read(drill="stars", stars=row.stars).data["data"]["rows"][0]["id"] == row.pk
    assert read(drill="open").data["data"]["count"] == 1
    policy.alerts["supervisor"] = None
    policy.save()
    assert read().status_code == 403


def test_two_incidents_one_product_and_distinct_evidence(setup):
    from apps.sales_reviews.models import ReviewPolicy
    from apps.sales_reviews.product_alerts import refresh
    client, actor, store, row = setup
    row.product, row.posted, row.stars = "joint", FRIDAY, 1
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True,
                                product_limits={"burst": 1}))
    refresh(store, {"joint"}, FRIDAY)
    ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id="clean",
                                 posted=FRIDAY, stars=5, product="clean")
    with patch("apps.sales_reviews.workspace.timezone.now",return_value=FRIDAY+timedelta(minutes=2)):
        params = dict(view="stats", group="platform", stores=store.pk)
        assert client.get(BASE, params).data["data"]["products"]["count"] == 2
        for filters in (dict(problems="1"), dict(anomalies="集中差评,低评分")):
            items = client.get(BASE, dict(params, **filters)).data["data"]["products"]
            assert items["count"] == 1 and items["rows"][0]["product_key"] == "joint"
    with patch("apps.sales_reviews.workspace.timezone.now",return_value=FRIDAY+timedelta(minutes=2)):
        result = client.get(BASE, dict(view="product", store_id=store.pk, product=row.product)).data["data"]
    assert len(result["abnormal"]) == 1
    assert set(result["abnormal"][0]["labels"]) == {"集中差评","低评分"}
    assert result["history_total"] == 2
    for entry in result["history"]:
        data = client.get(BASE, dict(view="evidence", event=entry["id"])).data["data"]
        assert data["rule"] and data["action"] == entry["action"]
        assert [r["id"] for r in data["rows"]] == [row.pk]


def test_daily_report_weights_stores_and_keeps_decline_windows_and_sample_ids(setup):
    from apps.masterdata.models import StoreMaster
    client, _, store, row = setup
    second = StoreMaster.objects.get(pk=store.pk)
    second.pk, second.code, second.name = None, "other-test", "other-test"
    second.save()
    row.product, row.posted, row.stars, row.text = "same", FRIDAY, 1, "packaging"
    row.save()
    for n, (shop, age, stars) in enumerate([(store, 1, 5), (second, 0, 5), (second, 0, 5)]):
        ProductReview.objects.create(store=shop, shop=str(shop.pk), platform="shopee", external_id=f"rank-{n}",
                                     product="same", posted=FRIDAY-timedelta(days=age), stars=stars)
    def read(**params):
        with patch("apps.sales_reviews.workspace.timezone.now", return_value=FRIDAY+timedelta(days=1)):
            return client.get(BASE, dict(view="report", **params)).data["data"]
    data = read()
    assert data["total"] == 3 and data["avg"] == pytest.approx(11/3)
    assert len(data["top_low"]) == len(data["declines"]) == 1
    assert data["declines"][0]["drop"] == 4 and data["declines"][0]["store_id"] == store.pk
    assert read(scope="store", stores=second.pk)["previous"]["valid"] == 0
    assert read(drill="product", store_id=second.pk, product="same")["count"] == 2
    assert [r["id"] for r in read(drill="topic", topic="包装")["rows"]] == [row.pk]


def test_evidence_freezes_both_periods_and_numerator_after_score_edit(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    from apps.sales_reviews.product_alerts import refresh
    client, actor, store, row = setup
    row.product, row.posted, row.stars = "compare", FRIDAY, 1
    row.save()
    for n, (age, stars) in enumerate([(8,5), (8,4), (1,5)]):
        ProductReview.objects.create(store=store, shop="9", platform="shopee", product=row.product,
                                     posted=FRIDAY-timedelta(days=age), stars=stars, external_id=f"alert-{n}")
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True,
                                product_limits={"samples":2}))
    refresh(store, {row.product}, FRIDAY)
    row.stars = 5
    row.save()
    def read(action):
        event = ReviewEvent.objects.get(kind="product_alert", action=action)
        return client.get(BASE, dict(view="evidence", event=event.pk)).data["data"]
    delta = read("评分下降")
    assert delta["facts"] == dict(samples=2, previous=2, points=6, previous_points=9, drop=1.5)
    assert delta["sample_count"] == 4 and delta["rule"]["current_start"]
    assert read("差评率异常")["facts"] == dict(count=1, samples=2)


def test_deferred_roster_skips_enumeration_until_requested(setup):
    client, actor, store, row = setup
    params = dict(view="detail", review=row.pk)
    with patch("apps.sales_reviews.workspace.staff", side_effect=AssertionError):
        result = client.get(BASE, dict(params, roster="defer")).data["data"]
        assert "staff" not in result and result["id"] == row.pk
    members = client.get(BASE, dict(params, roster="only")).data["data"]
    assert list(members) == ["staff"] and actor.pk in {u["id"] for u in members["staff"]}
    assert client.get(BASE, dict(params, roster="only", stores=store.pk+999)).status_code == 403


def test_topic_product_drill_and_stable_order_across_pages(setup):
    client, actor, store, seed = setup
    seed.product, seed.text, seed.stars, seed.posted = "P", "packaging", 1, FRIDAY
    seed.save()
    closed = detect(seed, dict(DEFAULT, enabled=True))
    closed.state = "resolved"
    closed.due = FRIDAY-timedelta(days=1)
    closed.resolved = FRIDAY
    closed.save()
    ids = []
    for i in range(32):
        row = ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id=f"sort-{i}",
            stars=2, product="P", sku="blue", posted=FRIDAY, text="packaging packaging")
        ids.append(row.pk)
    ProductReview.objects.create(store=store, platform="shopee", shop="9", external_id="no-topic",
                                 product="P", posted=FRIDAY, stars=5, text="fine")
    def read(view, **kw):
        return client.get(BASE, dict(view=view, topic="包装", stores=store.pk,
                                     start="2026-12-25", end="2026-12-25", **kw)).data["data"]
    assert read("stats", group="platform")["products"]["rows"][0]["total"] == 33
    assert read("product", store_id=store.pk, product="P")["total"] == 33
    for view in ("list", "issues"):
        for sort, expected in (("deadline", ids[::-1]+[seed.pk]), ("stars", [seed.pk]+ids[::-1])):
            actual = [r["id"] for page in (1,2) for r in read(view, stage="all", sort=sort, page=page)["rows"]]
            assert actual == expected


def test_calendar_preview_matches_draft_not_saved_settings(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewEvent
    client, actor, store, row = setup
    data = client.get(BASE, dict(view="config", store=store.pk)).data["data"]
    data["alerts"]["calendar"] = WORK
    data.update(stars=1, text="", trial_start=FRIDAY.isoformat())
    result = client.post(f"{BASE}{store.pk}/trial/",data,format="json").data["data"]
    assert result["clock"]["due"] == FRIDAY.replace(day=28,hour=10,minute=30).isoformat()
    assert not ReviewPolicy.objects.exists() and not ReviewEvent.objects.exists()


def test_single_product_official_low_score_and_fallback(setup):
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from apps.sales_reviews.product_alerts import refresh
    client, actor, store, row = setup
    row.product, row.stars, row.posted = "rated", 5, FRIDAY
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(DEFAULT, enabled=True))
    def rate(value):
        ReviewEvent.objects.create(store=store, kind="rating", action="累计评分快照",
            status="saved", data=dict(product="rated", value=value, platform="shopee"))
        refresh(store, {"rated"}, FRIDAY)
        return client.get(BASE,dict(view="product",store_id=store.pk,product="rated")).data["data"]
    events = ReviewEvent.objects.filter(kind="product_alert", action="低评分", finished=None)
    assert rate(4.50)["rating"]["value"] == 4.50 and not events.exists()
    data = rate(4.49)
    event = events.get()
    assert event.data["source"] == "平台官方累计" and event.data["official"] == data["rating"]["value"] == 4.49
    assert data["history"][0]["sample_count"] == 0
    assert data["rating"]["at"] != data["as_of"]
    assert rate(None)["rating"]["value"] == 5 and not events.exists()


def test_historical_card_is_redacted_immutable_and_silent(setup):
    from apps.integrations.models import FeishuDelivery
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy
    from apps.sales_reviews.alerts import transition
    client, actor, store, row = setup
    policy = dict(DEFAULT, enabled=True, severe=["broken"], owner=actor.pk, auto_assign=True,
                  channels=["internal", "feishu"])
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=policy)
    row.stars, row.text = 5, "broken packaging a@example.invalid 12345678901"
    row.save()
    issue = detect(row, policy)
    before = ReviewEvent.objects.filter(review=row, kind="alert").first()
    listed = client.get(BASE, dict(view="list")).data["data"]["rows"][0]
    assert listed["sentiment"] == "good" and "包装" in listed["topics"]
    assert listed["issue"]["reasons"] == issue.reasons
    snapshot = before.data["card"]
    assert snapshot["stars"] == 5 and "broken" in snapshot["reasons"]
    assert snapshot["site"] == store.country_code and "包装" in snapshot["topics"]
    assert "12345678901" not in str(snapshot) and "example.invalid" not in str(snapshot)
    row.text = "updated"
    row.save()
    transition(row, actor, "resolve", issue.version, note="internal-only")
    logs = client.get(BASE, dict(view="logs", kind="alert")).data["data"]["rows"]
    prior = next(r for r in logs if r["id"] == before.pk)
    assert prior["data"]["card"] == snapshot and prior["status"] == "preview"
    assert "internal-only" not in str(prior)
    latest = client.get(BASE, dict(view="detail", review=row.pk)).data["data"]["card"]
    assert latest["blocked"] == "已解决" and not latest["delivery"]
    assert not FeishuDelivery.objects.exists() and not ReviewReply.objects.exists()

def test_logs_separate_cache_activity_and_safe_config_changes(setup):
    client, actor, store, row = setup
    cfg = client.get(BASE, dict(view="config", store=store.pk)).data["data"]
    cfg["alerts"].update(escalation_hours=6, severe=["test@example.invalid"])
    assert client.post(f"{BASE}{store.pk}/configure/", cfg, format="json").status_code == 200
    assert client.post(f"{BASE}{store.pk}/translate/", dict(ids=[row.pk]), format="json").status_code == 200
    def logs(kind):
        return client.get(BASE, dict(view="logs", kind=kind, actor=actor.username)).data["data"]["rows"]
    activity, = logs("translation")
    assert activity["status"] == "skipped" and activity["data"]["unavailable"] == 1
    assert row.text not in str(activity["data"])
    settings, = logs("config")
    assert settings["data"]["diff"]["alerts.escalation_hours"] == [24, 6]
    assert "test@example.invalid" not in str(settings)
    assert settings["data"]["diff"]["alerts.severe"][1] == ["＊＊＊"]


def test_snapshot_reconciles_ingestion_reports_three_exports_and_previews(setup):
    from io import BytesIO
    from openpyxl import load_workbook
    from django.utils import timezone
    from apps.integrations.models import FeishuDelivery
    from apps.sales_reviews.models import ReviewEvent, ReviewPolicy, ReviewSettings
    from apps.sales_reviews.tasks import BJ, sync_reviews
    client, actor, store, seed = setup
    from tests.test_sales_management import grant
    grant(actor, "sales_management.reviews.export")
    now = timezone.now().astimezone(BJ)
    seed.posted = now - timedelta(days=10)
    seed.first_seen_at = seed.posted
    seed.save()
    at = (now - timedelta(days=1)).replace(hour=12)
    cfg = ReviewSettings.objects.create(store=store, editor=actor, last_sync=now-timedelta(days=2))
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(
        DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, channels=["internal"]))
    comments = [dict(comment_id=200+i, item_id=50+i, model_sku="a", rating_star=i%5+1,
                     create_time=int(at.timestamp()), comment="packaging") for i in range(35)]
    with patch("apps.sales_reviews.service.client_for") as factory:
        api = factory.return_value
        api.authorization.platform, api.authorization.platform_store_id = "shopee", "9"
        api._request.return_value = {"response": {"item_comment_list": comments, "more": False}}
        sync_reviews(cfg.pk, actor.pk)
    imported = ProductReview.objects.exclude(pk=seed.pk)
    assert set(imported.values_list("external_id", flat=True)) == {str(c["comment_id"]) for c in comments}
    all_ids = set(imported.values_list("pk", flat=True))
    low = set(imported.filter(stars__lte=3).values_list("pk", flat=True))
    assert len(all_ids) == 35 and len(low) == 21
    def read(view, **extra):
        return client.get(BASE, dict(view=view, stores=str(store.pk), start=at.date(), end=at.date(), **extra))
    for view in ("stats", "report"):
        summary = read(view).data["data"]
        assert (summary["total"], summary["low"], summary["avg"], summary["good"]) == (35, 21, 3, 14)
        assert summary["topics"]["包装"] == 35
    for view, expected in [("list", all_ids), ("issues", low)]:
        assert {r["id"] for p in [1,2] for r in read(view, page=p).data["data"]["rows"]} == expected
        sheet = load_workbook(BytesIO(read(view, export="xlsx").content)).active
        assert {int(r[0]) for r in list(sheet.values)[1:]} == expected
    products = list(load_workbook(BytesIO(read("stats", export="xlsx").content)).active.values)[1:]
    assert len(products) == 35 and sum(r[4] for r in products) == 35 and sum(r[6] for r in products) == 21
    events = ReviewEvent.objects.filter(kind="alert", status="preview")
    assert set(events.values_list("review_id", flat=True)) == low and events.count() == len(low)
    assert not FeishuDelivery.objects.exists() and not ReviewReply.objects.exists()


def test_independent_product_windows_and_saved_limits(setup):
    from apps.sales_reviews.product_alerts import evaluate
    client, _, store, row = setup
    config = client.get(BASE, dict(view="config", store=store.pk)).data["data"]
    limits = config["alerts"]["product_limits"]
    limits.update(burst_hours=2, sustained_days=3, rate_days=1, topic_days=5, drop_days=2,
                  burst=1, sustained=2, samples=2, percent=10, topic=3, drop=0.5)
    def save():
        return client.post(f"{BASE}{store.pk}/configure/", config, format="json")
    limits["burst_hours"] = 0
    assert save().status_code == 400
    limits["burst_hours"] = 2
    assert save().status_code == 200
    saved = client.get(BASE, dict(view="config", store=store.pk)).data["data"]["alerts"]
    assert saved["product_limits"]["rate_days"] == 1
    samples = [(FRIDAY-timedelta(hours=2),1,"broken"), (FRIDAY-timedelta(days=1),1,"broken"),
               (FRIDAY-timedelta(days=3),5,""), (FRIDAY-timedelta(days=4),1,"broken")]
    hits = evaluate(samples, FRIDAY, saved)
    assert ("集中差评","") not in hits and ("差评率异常","") not in hits
    assert hits["持续差评",""]["count"] == 2 and hits["同类投诉","破损"]["count"] == 3
    assert hits["评分下降",""]["drop"] == 4
    hits = evaluate(samples + [(FRIDAY,1,"")], FRIDAY, saved)
    assert hits["集中差评",""]["count"] == 1 and hits["差评率异常",""]["samples"] == 2


def test_initial_scope_and_overview_share_one_authorized_snapshot(setup):
    from tests.test_reviews_v3 import create_scope
    client, _, store, row = setup
    hidden = create_scope("other")[2]
    ProductReview.objects.create(store=hidden, platform="shopee", shop="9", stars=1,
                                 external_id="not-visible", posted=row.posted)
    params = {"initial":"1", "start":row.posted.date()-timedelta(days=1), "end":row.posted.date()+timedelta(days=1)}
    data = client.get(BASE, params).data["data"]
    assert {s["id"] for s in data["stores"]} == {store.pk}
    assert data["overview"]["total"] == 1
    assert data["overview"]["badge"] == data["overview"]["open"]
    assert "overview" not in client.get(BASE).data["data"]


def test_event_channel_overrides_do_not_change_other_stages_or_deliver(setup):
    from apps.integrations.models import FeishuDelivery
    from apps.sales_reviews.alerts import stage_routes
    from apps.sales_reviews.models import ReviewEvent
    client, actor, store, row = setup
    cfg = client.get(BASE, dict(view="config", store=store.pk)).data["data"]
    cfg["alerts"].update(enabled=True, owner=actor.pk, auto_assign=True, channels=["internal"],
                         channel_rules={"即将超时":["feishu"],"持续超时":["internal","feishu"],
                                        "转交":["feishu"],"日报":["feishu"]})
    url = f"{BASE}{store.pk}/configure/"
    cfg["alerts"]["channel_rules"]["未知"] = ["internal"]
    assert client.post(url,cfg,format="json").status_code == 400
    del cfg["alerts"]["channel_rules"]["未知"]
    assert client.post(url,cfg,format="json").status_code == 200
    policy = client.get(BASE, dict(view="config", store=store.pk)).data["data"]["alerts"]
    assert policy["channel_rules"]["日报"] == ["feishu"]
    issue = detect(row, policy)
    for stage, expected in [("首次预警",{"internal"}),("即将超时",{"feishu"}),("到期升级",{"internal"}),
                            ("转交",{"feishu"}),("超时提醒 3",{"internal","feishu"})]:
        assert {r["channel"] for r in stage_routes(issue, stage)} == expected
    assert not ReviewEvent.objects.filter(kind="alert").exclude(status="preview").exists()
    assert not FeishuDelivery.objects.exists()


def test_topic_severity_preserves_rating_and_strongest_reason(setup):
    from apps.sales_reviews.alerts import risk, limit_hours
    cfg = dict(DEFAULT, topic_levels={"包装":"normal","破损":"severe"})
    assert risk(5,"Great",cfg) == (None,[])
    level, reasons = risk(5,"broken packaging",cfg)
    assert level == 1 and limit_hours(cfg,level,reasons) == 1
    assert "严重投诉 · 破损" in reasons and "风险 · 包装" in reasons
    assert risk(5,"packaging",cfg)[0] == 4
    assert risk(5,"broken packaging",DEFAULT) == (None,[])


def test_ordinary_review_manual_topics_check_stale_edits_and_no_queue(setup):
    from apps.sales_reviews.models import ReviewPolicy, ReviewCase, ReviewEvent
    client, actor, store, row = setup
    row.stars, row.text, row.first_seen_at = 5, "fine", row.posted
    row.save()
    ReviewPolicy.objects.create(store=store, editor=actor, alerts=dict(
        DEFAULT, enabled=True, auto_assign=True, owner=actor.pk, topic_levels={"破损":"severe"}))
    url = f"{BASE}{store.pk}/follow/"
    data = dict(id=row.pk, version=0, operation="classify", previous_topics=[], topics=["包装"])
    assert client.post(url, data, format="json").status_code == 200
    assert not ReviewCase.objects.exists()
    data["topics"] = ["破损"]
    assert client.post(url, data, format="json").status_code == 400
    data["previous_topics"] = ["包装"]
    assert client.post(url, data, format="json").status_code == 200
    row.refresh_from_db()
    assert row.stars == 5 and row.issue.due == row.first_seen_at + timedelta(hours=1)
    assert ReviewEvent.objects.filter(action="修正问题分类").count() == 2
    assert not ReviewEvent.objects.filter(kind="alert").exclude(status="preview").exists()
    assert not ReviewReply.objects.exists()

def test_export_without_view_does_not_fall_back_to_store_options(setup):
    client, _, _, _ = setup
    assert client.get(BASE, {"export": "xlsx"}).status_code == 400
