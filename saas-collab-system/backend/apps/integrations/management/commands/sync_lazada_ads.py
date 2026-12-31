from datetime import date, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.integrations.lazada_ads_sync import ZONE, sync_store, execute_operation, number, ratio, require, scoped_authorizations
from apps.integrations.lazada_api_models import LazadaAdsState, LazadaAdsPeriod, LazadaApiSnapshot


def collect_history(state, day, *, cache_only=False):
    """Save purchase-attributed cumulative points only after matching both daily totals."""
    shop = state.published["stores"][0]
    key = day.isoformat()
    days = state.published["days"]
    require(key in days and shop["id"] == state.store_id)
    idx = days.index(key)
    totals = {k: shop["order"]["series"][k][idx] for k in ("spend", "revenue")}
    periods = LazadaAdsPeriod.objects.filter(state=state, kind="smax_history", start=day, end=day)
    previous = periods.first()
    if previous and previous.data["totals"] == totals:
        return 0
    actor = state.actor
    require(actor.is_active and actor.tenant_id == state.tenant_id and scoped_authorizations(
        actor, execute=True).filter(pk=state.authorization_id, store_id=state.store_id,
                                    region="PH", store__currency="PHP").exists())
    series = {}
    calls = 0
    for field, metric in (("spend", 1), ("revenue", 6)):
        params = dict(startDate=key, endDate=key, metricType=metric, attributionType=2, useRtTable=True)
        snaps = LazadaApiSnapshot.objects.filter(
            tenant_id=state.tenant_id, authorization_id=state.authorization_id,
            operation="smax_ad_metrics", status="succeeded", parameters=params)
        snap = snaps.order_by("-pk").first()

        def matches(result):
            values = result.get("metricList", [])
            return (result.get("hourList") == [str(i) for i in range(24)] and len(values) == 24
                    and all(v is not None for v in values) and number(values[-1]) == totals[field])

        if not snap or not matches(snap.response["result"]):
            if cache_only:
                return 0
            res = execute_operation(actor=actor, authorization_id=state.authorization_id,
                                    name="smax_ad_metrics", payload=params)
            calls += 1
            require(res["status"] == "succeeded")
            snap = snaps.get(pk=res["id"])
        result = snap.response["result"]
        require(matches(result))
        series[field] = list(map(number, result["metricList"]))
    series["roi"] = list(map(ratio, series["revenue"], series["spend"]))
    LazadaAdsPeriod.objects.update_or_create(
        state=state, kind="smax_history", start=day, end=day,
        defaults={"data": {"series": series, "totals": totals,
                           "time": timezone.localtime(timezone.now(), ZONE).strftime("%Y/%m/%d %H:%M")}})
    return calls


def refresh_pair(state, now):
    from django.db import transaction

    day = now.date()
    key = day.isoformat()
    require(state.synced_day == day and state.published["today"] == key)
    shop = state.published["stores"][0]
    require(shop["id"] == state.store_id and state.intraday)
    current = shop["order"].get("today")
    if not current:
        return sync_store(state.actor, state.authorization_id, day, "intraday")
    stamp = now.strftime("%Y/%m/%d %H:%M")
    if current["time"][:13] == stamp[:13]:
        return 0
    require(state.actor.is_active and scoped_authorizations(state.actor, execute=True).filter(
        pk=state.authorization_id, store_id=state.store_id, region="PH", store__currency="PHP").exists())
    pair = {}
    calls = 0
    for field, metric in (("spend", 1), ("revenue", 6)):
        params = dict(startDate=key, endDate=key, metricType=metric, attributionType=2, useRtTable=True)
        snaps = LazadaApiSnapshot.objects.filter(
            tenant_id=state.tenant_id, authorization_id=state.authorization_id,
            operation="smax_ad_metrics", status="succeeded", parameters=params,
            created_at__gte=now.replace(minute=0, second=0, microsecond=0))
        snap = snaps.order_by("-pk").first()
        if not snap:
            res = execute_operation(actor=state.actor, authorization_id=state.authorization_id,
                                    name="smax_ad_metrics", payload=params)
            calls += 1
            require(res["status"] == "succeeded")
            snap = snaps.get(pk=res["id"])
        result = snap.response["result"]
        values = list(map(number, result["metricList"]))
        require(len(current["hours"]) <= len(values) <= now.hour + 1 and
                result["hourList"] == list(map(str, range(len(values)))))
        pair[field] = values
    require(len(pair["spend"]) == len(pair["revenue"]))
    pair["roi"] = list(map(ratio, pair["revenue"], pair["spend"]))
    with transaction.atomic():
        locked = LazadaAdsState.objects.select_for_update().get(
            pk=state.pk, enabled=True, intraday=True, authorization_id=state.authorization_id, synced_day=day)
        require(not locked.locked_until or locked.locked_until <= now)
        item = locked.published["stores"][0]
        live = item["order"]["today"]
        require(live["time"] == current["time"])
        if "fullTime" not in live:
            # Preserve the full sample before replacing spend with the newer pair.
            overview = live["overview"]
            live["fullSpend"] = overview["spend"]
            if overview.get("storeOrders") is not None:
                spend, orders = overview["spend"], overview["storeOrders"]
                overview.update(
                    cpm=1000 * spend / overview["impressions"] if overview["impressions"] else None,
                    storeCvr=100 * orders / overview["clicks"] if overview["clicks"] else None,
                    cpo=spend / orders if orders else None,
                )
            live["fullTime"] = live["time"]
        live["time"] = stamp
        live["hours"] = list(map(str, range(len(pair["spend"]))))
        live["series"].update(pair)
        for k, values in live["series"].items():
            if k in pair:
                live["overview"][k] = values[-1]
            else:
                values.extend([None] * (len(live["hours"]) - len(values)))
        locked.save(update_fields=["published"])
        LazadaAdsPeriod.objects.update_or_create(state=locked, kind="hourly", start=day, end=day,
            defaults={"data": {k: item[k]["today"] for k in ("order", "click", "sd")}})
    return calls


class Command(BaseCommand):
    help = "同步已启用的 Lazada 菲律宾广告，重复批次自动跳过"

    def add_arguments(self, parser):
        parser.add_argument("--due", action="store_true", required=True)
        parser.add_argument("--store", type=int, required=True)

        parser.add_argument("--pair", action="store_true")
        parser.add_argument("--morning", action="store_true")
        parser.add_argument("--history", nargs="?", const="yesterday", help="昨日或指定日期的全站推广小时累计值")

    def handle(self, *args, **options):
        now = timezone.localtime(timezone.now(), ZONE)
        history = options["history"]
        if options["morning"] and (history != "yesterday" or now.hour != 8):
            raise CommandError("仅限早间核对昨日数据")
        if options["pair"] and (history or now.hour not in (14, 18, 22)):
            raise CommandError("仅限盘中增量时段")
        if history:
            day = now.date() - timedelta(days=1) if history == "yesterday" else date.fromisoformat(history)
            if day >= now.date() or (not options["morning"] and now.time() < time(23, 30)):
                raise CommandError("仅在 23:30 后采集历史日期")
        if now.time() < time(2, 10):
            return
        states = LazadaAdsState.objects.filter(
            enabled=True, store_id=options["store"]
        ).defer("published", "pending").select_related("actor", "authorization")
        failures = 0
        for state in states:
            from apps.integrations.lazada_managed import execution
            key = f"lz:{now:%Y%m%d%H%M}:{history or 'today'}"
            try:
                with execution(state, key) as run:
                    if run is None:
                        continue
                    if options["pair"]:
                        if state.intraday:
                            self.stdout.write(f"{state.store_id} 盘中请求 {refresh_pair(state, now)} 次")
                        continue
                    if history:
                        if options["morning"] and state.synced_day != now.date():
                            continue
                        calls = collect_history(state, day, cache_only=options['morning'])
                        self.stdout.write(f"{state.store_id} {day} 小时核对任务结束，请求 {calls} 次")
                        continue
                    calls = sync_store(state.actor, state.authorization_id, now.date())
                    if state.intraday and now.time() >= time(10, 0):
                        calls += sync_store(state.actor, state.authorization_id, now.date(), "intraday")
                    self.stdout.write(f"{state.store_id} 请求 {calls} 次")
            except Exception:
                failures += 1
                self.stderr.write(f"{state.store_id} 未完成，请核查权限与同步状态")
        if failures:
            raise CommandError(f"{failures} 家店同步未完成")
