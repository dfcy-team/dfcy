"""PH Lazada advertising. Only explicit jobs read the platform. Views read a published batch."""
import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .lazada_advertising import import_report_pair
from .lazada_api_service import execute_operation, scoped_authorizations
from .lazada_api_models import LazadaAdsState, LazadaAdsPeriod, LazadaApiSnapshot

ZONE = ZoneInfo("Asia/Manila")
FIELDS = "spend impressions clicks ctr unitsSold revenue cpc roi storeOrders storeA2c".split()
SD = {"bizCode": "sponsoredSearch"}


def number(value):
    n = Decimal(str(value).removeprefix("PHP ").replace(",", "").rstrip("%"))
    if not n.is_finite() or n < 0 or n >= 10**16:
        raise ValidationError("广告指标无效")
    return float(n)


def ratio(a, b):
    if b:
        return float((Decimal(str(a)) / Decimal(str(b))).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def require(ok):
    if not ok:
        raise ValidationError("广告响应不完整或与汇总不符，保留上次结果")


def pick(row, fields):
    return {k: row.get(k) for k in fields.split()}


class Batch:
    def __init__(self, state, day, mode):
        self.state, self.day, self.mode = state, day, mode
        self.days = [self.date(i) for i in range(180, 0, -1)]
        self.stamp = timezone.localtime(timezone.now(), ZONE).strftime("%Y/%m/%d %H:%M")
        self.pairs = []
        self.images = {}
        self.calls = 0
        self.cache = state.pending
        self.previous = state.published.get("stores", [{}])[0] if state.synced_day else {}

    def date(self, offset):
        return (self.day - timedelta(days=offset)).isoformat()

    def request(self, name, params):
        s = self.state
        key = hashlib.sha256(json.dumps([name, params], sort_keys=True).encode()).hexdigest()
        if key in self.cache:
            return LazadaApiSnapshot.objects.get(pk=self.cache[key], tenant_id=s.tenant_id,
                authorization_id=s.authorization_id, operation=name, status="succeeded")
        self.calls += 1
        res = execute_operation(actor=s.actor, authorization_id=s.authorization_id, name=name, payload=params)
        if res["status"] != "succeeded":
            raise ValidationError("Lazada 只读请求失败")
        snap = LazadaApiSnapshot.objects.get(pk=res["id"], tenant_id=s.tenant_id, authorization_id=s.authorization_id)
        require("result" in snap.response and snap.response["result"] is not None)
        self.cache[key] = snap.pk
        require(LazadaAdsState.objects.filter(pk=s.pk, lease=s.lease).update(
            pending=self.cache, locked_until=timezone.now()+timedelta(minutes=10)) == 1)
        return snap

    def overview(self, n, end=1, attr=2):
        return self.request("smax_ad_overview" if attr else "ad_overview", {
            "startDate": self.date(end+n-1), "endDate": self.date(end),
            "lastStartDate": self.date(end+2*n-1), "lastEndDate": self.date(end+n),
            "useRtTable": end == 0, **({"attributionType": attr} if attr else SD)})

    def metric(self, i, n, end=1, attr=2):
        snap = self.request("smax_ad_metrics" if attr else "ad_metrics", {
            "startDate": self.date(end+n-1), "endDate": self.date(end), "useRtTable": end == 0,
            "metricType": i, **({"attributionType": attr} if attr else SD)})
        data = snap.response["result"]
        values = list(map(number, data["metricList"]))
        if end:
            dates = [datetime.fromtimestamp(int(t)/1000, ZONE).date().isoformat() for t in data["dateList"]]
            require(len(values) == n and dates == [self.date(j) for j in range(end+n-1,end-1,-1)])
        else:
            require(0 < len(values) <= 24 and list(map(int, data["hourList"])) == list(range(len(values))))
        return snap, values

    def smax(self, full):
        n = 180 if full else 30
        spend = []
        for end in range(n-29, 0, -30):
            overview = self.overview(30, end)
            daily, values = self.metric(1, 30, end)
            require(sum(Decimal(str(v)) for v in values) ==
                    Decimal(str(overview.response["result"]["reportOverviewDetailDTO"]["spend"])))
            self.pairs.append((overview, daily))
            spend.extend(values)
        traffic = {"spend": spend}
        for i in (2, 3, 4):
            traffic[FIELDS[i-1]] = self.metric(i, n)[1]
        reports = {}
        for label, attr in (("order", 2), ("click", 1)):
            series = dict(traffic)
            for i in (5, 6, 9, 10):
                series[FIELDS[i-1]] = self.metric(i, n, attr=attr)[1]
            series["roi"] = list(map(ratio, series["revenue"], spend))
            series["cpc"] = list(map(ratio, spend, series["clicks"]))
            if not full:
                old = self.previous[label]["series"]
                for k in series:
                    series[k] = old[k][1:151] + series[k]
                    require(len(series[k]) == 180)
            reports[label] = {"series": series}
        return reports

    def discovery(self, full):
        series, summaries, zeros = {}, {}, []
        prior = self.previous.get("sd", {}).get("series", {})
        if not full and all(len(prior.get(k, [])) == 180 and (k == "impressions" or
                all(x == 0 for x in prior[k][1:])) for k in FIELDS[:8]):
            checks = [self.overview(n, attr=None).response["result"] for n in (1, 90)]
            totals = [c[tag] for c in checks for tag in ("reportOverviewDetailDTO","lastReportOverviewDetailDTO")]
            if all(number(t[k]) == 0 for t in totals for k in FIELDS[:8] if k != "impressions"):
                series = {k: prior[k][1:]+[number(totals[0][k])] for k in FIELDS[:8]}
                if any(series["impressions"]) or any(number(t["impressions"]) for t in totals):
                    series["impressions"] = self.metric(2, 180, attr=None)[1]
        if not series:
            series = {k: self.metric(i, 180, attr=None)[1] for i,k in enumerate(FIELDS[:8],1)}
        for n in (1, 7, 30, 90):
            span = self.date(n)+"/"+self.date(1)
            if not any(any(v[-2*n:]) for v in series.values()):
                zeros.append(span)
                continue
            native = self.overview(n, attr=None).response["result"]
            for offset, tag in enumerate(("reportOverviewDetailDTO","lastReportOverviewDetailDTO")):
                detail = native[tag]
                for k in ("spend","revenue","unitsSold","clicks","impressions"):
                    vals = series[k][180-(offset+1)*n:180-offset*n]
                    require(sum(Decimal(str(v)) for v in vals) == Decimal(str(number(detail[k]))))
                summaries[self.date(n*(1+offset))+"/"+self.date(1+n*offset)] = {k:number(detail[k]) for k in FIELDS[:8]}
        return {"series": series, "summaries": summaries, "zeroRanges": zeros}

    def pages(self, operation, params, identity):
        rows, total = [], None
        for page in range(1, 101):
            payload = self.request(operation, dict(params, pageNo=page, pageSize=100)).response
            body = payload["result"] if isinstance(payload["result"],dict) else payload
            count = int(body["totalCount"])
            if total is None:
                total = count
            require(total == count and isinstance(body["result"],list))
            rows.extend(body["result"])
            require(len(rows) == len({r[identity] for r in rows}) <= total)
            if len(rows) == total:
                return rows
            require(body["result"])
        raise ValidationError("广告分页超出安全范围")

    def image(self, row):
        for key in ("imageUrl", "productImageUrl", "itemImageUrl", "image", "itemPic", "productImage"):
            url = str(row.get(key, "")).split("?")[0]
            if re.fullmatch(r"https://[a-zA-Z0-9.-]+\.(?:slatic\.net|lazcdn\.com|alicdn\.com)/[A-Za-z0-9./_-]+", url):
                self.images[str(row["itemId"])] = url
                break

    def items(self, cid, n, full):
        end = int(n != 0)
        params = dict(campaignId=cid, startDate=self.date(n), endDate=self.date(end))
        raw = self.pages("ads_groups", {**params, **SD}, "itemId")
        rows = []
        for r in raw:
            if not number(r["impressions"]):
                continue
            x = {k:number(r[k]) for k in "spend clicks impressions ctr cpc storeRevenue storeOrders storeRoi productOrders".split()}
            x.update(itemId=r["itemId"], adgroupId=r["adgroupId"], exposedName=r["adgroupName"],
                     productRevenue=number(r["revenue"]), productUnitSold=number(r["unitsSold"]))
            for scope in ("store", "product"):
                x[scope+"Cvr"] = 100*x[scope+"Orders"]/x["clicks"] if x["clicks"] else None
            self.image(r)
            rows.append(x)
        record = dict(campaignId=cid, rows=sorted(rows,key=lambda x:-x["spend"]), time=self.stamp)
        if n == 1 or (n == 90 and full):
            total = Decimal(0)
            for first in ([1] if n == 1 else [90,60,30]):
                q = dict(params, startDate=self.date(first), endDate=self.date(max(1,first-29)), useRtTable=False)
                report = self.pages("ads_campaign_report", q, "campaignId")
                require(len(report)==1 and report[0]["campaignId"]==cid)
                total += Decimal(str(number(report[0]["spend"])))
            record["partial"] = total != sum(Decimal(str(r["spend"])) for r in rows)
        elif n == 90 and any(v.get("partial") for key,v in self.previous.get("exposed",{}).items()
                if key == self.date(91)+"/"+self.date(2)):
            record["partial"] = True
        return params["startDate"]+"/"+params["endDate"],record

    def advice(self):
        s = self.state
        snapshots = LazadaApiSnapshot.objects.filter(
            tenant_id=s.tenant_id, authorization_id=s.authorization_id, operation="ads_smax_advice")
        latest = snapshots.order_by("-pk").first()
        fallback = self.previous.get("advice")
        try:
            if not latest or latest.created_at <= timezone.now() - timedelta(days=7 if latest.status == "succeeded" else 1):
                latest = self.request("ads_smax_advice", {})
            if latest.status != "succeeded":
                return fallback
            raw = latest.response["result"]
            require(isinstance(raw, dict) and raw.get("sugBiddingType") in ("troi", "bcb", "mcb"))
            metrics = {k: number(raw[k]) for k in ("smaxSugMaxCpc", "prefilledMaxCpc", "avgClicksPerOrder")}
            return dict(metrics, sugBiddingType=raw["sugBiddingType"],
                        time=timezone.localtime(latest.created_at, ZONE).strftime("%Y/%m/%d %H:%M"))
        except (ValidationError, TimeoutError, PermissionDenied, KeyError, TypeError, ArithmeticError, ValueError):
            return fallback

    def collect(self):
        s = self.state
        full = (s.synced_day != self.day-timedelta(days=1) or not s.checked_day or
                (self.day-s.checked_day).days >= 7 or self.day.weekday()==0)
        shop = dict(id=s.store_id, name=s.store.name, settingsTime=self.stamp, **self.smax(full))
        shop["sd"] = self.discovery(full)
        campaigns = self.request("ads_smax_list", {}).response["result"]
        aa = [c for c in campaigns if str(c["sceneId"]) == "12021"]
        require(len(aa) <= 1)
        shop.update(campaigns=[], excluded=[], exposed={})
        if aa:
            c = aa[0]
            cid = c["campaignId"]
            shop["campaigns"] = [dict(pick(c,"campaignId campaignName biddingType onlineStatus switchStatus startDate sceneId"),
                dayBudget=c["budgetViewDTO"]["dayBudget"],targetRoi=c["userProperties"].get("_iop_roas"))]
            excluded = self.request("ads_excluded", {"campaignId":cid}).response["result"]
            for row in excluded:
                self.image(row)
            shop["excluded"] = [pick(x,"itemId itemName campaignId quantity retailPrice") for x in excluded]
            shop["exposed"] = dict(self.items(cid,n,full) for n in (1,7,30,90))
            yesterday = self.date(1)
            rows = shop["exposed"][yesterday+"/"+yesterday]["rows"]
            require(shop["order"]["series"]["spend"][-1] > 0 or not any(r["spend"] for r in rows))
            # Keep previously verified non-rolling ranges while still in the daily window.
            for span, record in s.published.get("stores", [{}])[0].get("exposed", {}).items():
                start, end = map(datetime.fromisoformat, span.split("/"))
                if (record["campaignId"] == cid and (record.get("fixedRange") or (end-start).days+1 not in (1,7,30,90))
                        and start.date().isoformat() >= self.days[0]):
                    shop["exposed"][span] = record
                    for row in record["rows"]:
                        item = str(row["itemId"])
                        if item in s.published["images"]:
                            self.images.setdefault(item, s.published["images"][item])
        rows = self.pages("campaigns", dict(SD,startDate=self.date(30),endDate=self.date(1)), "campaignId")
        shop["sdCampaigns"] = [pick(x,"campaignId campaignName status campaignSwitchStatus dailyBudget startDate") for x in rows]
        shop["advice"] = self.advice()
        if full:
            s.checked_day = self.day
        return dict(days=self.days,today=self.date(0),stores=[shop],images=self.images,source="daily")

    def live(self):
        data = self.state.published
        shop = data["stores"][0]
        require(data["today"] == self.date(0))
        traffic = {FIELDS[i-1]: self.metric(i, 1, 0, 2)[1] for i in (1, 2, 3)}
        hours = [str(j) for j in range(len(traffic["spend"]))]
        for label, attr in (("order", 2), ("click", 1), ("sd", None)):
            if attr:
                series = dict(traffic)
                for i in (5, 6, 9, 10):
                    series[FIELDS[i-1]] = self.metric(i, 1, 0, attr)[1]
            else:
                detail = self.overview(1, 0, None).response["result"]["reportOverviewDetailDTO"]
                series = {}
                for i in (1, 2, 3, 5, 6):
                    key = FIELDS[i-1]
                    # Nonnegative cumulative counts with a zero total are zero at every hour.
                    series[key] = self.metric(i, 1, 0, None)[1] if number(detail[key]) else [0.0] * len(hours)
            require(all(len(values) == len(hours) for values in series.values()))
            series["ctr"] = [ratio(100*c, n) for c, n in zip(series["clicks"], series["impressions"])]
            series["cpc"] = list(map(ratio, series["spend"], series["clicks"]))
            series["roi"] = list(map(ratio, series["revenue"], series["spend"]))
            shop[label]["today"] = dict(series=series, hours=hours, time=self.stamp,
                overview={key: values[-1] for key, values in series.items()})
        if shop["campaigns"]:
            key, value = self.items(shop["campaigns"][0]["campaignId"],0,False)
            shop["exposed"][key] = value
        data["images"].update(self.images)
        data["source"] = "intraday"
        return data


def publish(state, data, day, mode):
    shop = data["stores"][0]
    def save(kind, start, end, values):
        LazadaAdsPeriod.objects.update_or_create(state=state,kind=kind,start=start,end=end,defaults={"data":values})
    if mode == "daily":
        for i,dt in enumerate(data["days"]):
            if state.checked_day == day or i>=150:
                save("daily",dt,dt,{l:{k:v[i] for k,v in shop[l]["series"].items()} for l in ("order","click","sd")})
        save("settings",day,day,pick(shop,"campaigns excluded sdCampaigns advice"))
        state.synced_day = day
    else:
        save("hourly",day,day,{l:shop[l]["today"] for l in ("order","click","sd")})
    for span,report in shop["exposed"].items():
        if mode=="daily" or span.startswith(str(day)+"/"):
            save("items",*span.split("/"),report)
    state.published = data
    state.pending = {}
    state.last_error = ""
    state.lease = state.locked_until = None
    state.save()


def sync_store(actor, authorization_id, day, mode="daily"):
    auth = scoped_authorizations(actor,execute=True).filter(pk=authorization_id,region="PH",
        store__tenant_id=actor.tenant_id,store__currency="PHP",integration_config__tenant_id=actor.tenant_id).first()
    if not auth or not actor.is_active:
        raise PermissionDenied()
    if auth.status!="active" or (auth.expires_at and auth.expires_at<=timezone.now()):
        raise ValidationError("店铺授权已失效")
    require(mode in ("daily","intraday") and day<=timezone.localtime(timezone.now(),ZONE).date())
    now = timezone.now()
    with transaction.atomic():
        state,_ = LazadaAdsState.objects.select_for_update().get_or_create(tenant_id=actor.tenant_id,
            store=auth.store,defaults={"actor":actor,"authorization":auth})
        if state.locked_until and state.locked_until>now:
            raise ValidationError("该店同步中")
        if state.synced_day and state.synced_day>day:
            raise ValidationError("禁止覆盖更新的批次")
        if state.authorization_id==auth.pk and state.synced_day==day and (
                mode=="daily" or state.published.get("source")=="intraday"):
            return 0
        if mode=="intraday":
            require(state.synced_day==day and state.authorization_id==auth.pk)
        batch_key = f"{day}/{mode}/{auth.pk}/{actor.pk}"
        if state.pending.get("batch") != batch_key:
            state.pending = {"batch":batch_key}
        if state.authorization_id != auth.pk:
            state.checked_day = None
        state.authorization, state.actor = auth, actor
        state.locked_until, state.lease = now+timedelta(minutes=10),uuid.uuid4()
        state.save()
    lease = state.lease
    batch = Batch(state, day, mode)
    try:
        data = batch.collect() if mode=="daily" else batch.live()
        with transaction.atomic():
            LazadaAdsState.objects.select_for_update().get(pk=state.pk,lease=lease)
            for overview,daily in batch.pairs:
                import_report_pair(actor=actor,overview=overview,daily=daily)
            publish(state,data,day,mode)
        return batch.calls
    except Exception as exc:
        # Preserve completed pages on transport failures. Discard invalid business data.
        updates = {} if isinstance(exc,TimeoutError) or getattr(exc,"detail",None)==["Lazada 只读请求失败"] else {"pending":{}}
        LazadaAdsState.objects.filter(pk=state.pk,lease=lease).update(
            last_error="同步未完成，已保留上次数据",lease=None,locked_until=None,**updates)
        raise
