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


class Command(BaseCommand):
    help = "同步已启用的 Lazada 菲律宾广告，重复批次自动跳过"

    def add_arguments(self, parser):
        parser.add_argument("--due", action="store_true", required=True)
        parser.add_argument("--store", type=int, required=True)

        parser.add_argument("--history", nargs="?", const="yesterday", help="昨日或指定日期的全站推广小时累计值")

    def handle(self, *args, **options):
        now = timezone.localtime(timezone.now(), ZONE)
        history = options["history"]
        if history:
            day = now.date() - timedelta(days=1) if history == "yesterday" else date.fromisoformat(history)
            if day >= now.date() or now.time() < time(23, 30):
                raise CommandError("仅在 23:30 后采集历史日期")
        if now.time() < time(2, 10):
            return
        states = LazadaAdsState.objects.filter(
            enabled=True, store_id=options["store"]
        ).defer("published", "pending").select_related("actor", "authorization")
        failures = 0
        for state in states:
            auth = state.authorization
            if auth.status != "active" or (auth.expires_at and auth.expires_at <= now):
                LazadaAdsState.objects.filter(pk=state.pk).update(last_error="店铺授权已过期或停用，请重新授权。")
                self.stdout.write(f"{state.store_id} 授权失效，未请求平台")
                continue
            try:
                if history:
                    calls = collect_history(state, day)
                    self.stdout.write(f"{state.store_id} {day} 小时核对通过，请求 {calls} 次")
                    continue
                calls = sync_store(state.actor, auth.pk, now.date())
                if state.intraday and now.time() >= time(12, 10):
                    calls += sync_store(state.actor, auth.pk, now.date(), "intraday")
                self.stdout.write(f"{state.store_id} 请求 {calls} 次")
            except Exception:
                failures += 1
                self.stderr.write(f"{state.store_id} 未完成，请核查权限与同步状态")
        if failures:
            raise CommandError(f"{failures} 家店同步未完成")
