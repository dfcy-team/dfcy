"""Read-only TikTok search and task-owned drafts. No outbound delivery."""
from itertools import chain
from time import monotonic

from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError, PermissionDenied, APIException
from rest_framework.throttling import UserRateThrottle

from apps.common.responses import success_response
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.integrations.production_settings import get_runtime_platform_config

from .models import OutreachTask, OutreachDraft, InfluencerRestriction, InfluencerPlatformAccount, normalize_tiktok_username
from .scopes import require_scope
from .target_invites import api, fetch
from .views import ScopedInfluencerView, DeclaredApplicationPermission


class Criteria(serializers.Serializer):
    no_invite = serializers.BooleanField(default=False)
    post_rate = serializers.ChoiceField(choices=["", "OK", "GOOD", "BETTER"], default="")
    keyword = serializers.CharField(max_length=100, allow_blank=True, default="")
    categories = serializers.ListField(child=serializers.RegexField(r"^[0-9]{1,20}$"), max_length=20, default=list)
    followers = serializers.IntegerField(min_value=0, max_value=2000000000, default=1000)
    gmv = serializers.BooleanField(default=True)
    sales = serializers.BooleanField(default=True)
    views = serializers.IntegerField(min_value=0, max_value=2000000000, default=100)
    live = serializers.IntegerField(min_value=0, max_value=2000000000, default=0)
    gender = serializers.ChoiceField(choices=["", "MALE", "FEMALE"], default="")
    skip = serializers.IntegerField(min_value=0, max_value=1000, default=0)


class Plan(serializers.Serializer):
    crm_id = serializers.IntegerField(min_value=1, allow_null=True, default=None)
    historical = serializers.IntegerField(min_value=0, max_value=499, default=0)
    limit = serializers.IntegerField(min_value=1, max_value=500)
    channel = serializers.ChoiceField(choices=["im", "invite", "both"])
    invite_message = serializers.CharField(max_length=500, allow_blank=True, default="")
    # Imported seller-center drafts may fall below the API's send minimum.
    rate = serializers.IntegerField(min_value=0, max_value=10000, allow_null=True, default=None)
    ads_rate = serializers.IntegerField(min_value=0, max_value=10000, allow_null=True, default=None)
    expires = serializers.IntegerField(min_value=0, allow_null=True, default=None)
    email = serializers.EmailField(allow_blank=True, default="")
    free_sample = serializers.BooleanField(default=False)
    message = serializers.CharField(max_length=2000)
    message2 = serializers.CharField(max_length=2000, allow_blank=True, default="")
    product2 = serializers.RegexField(r"^[0-9]{1,25}$", allow_blank=True, default="")
    days = serializers.IntegerField(min_value=0, max_value=365)
    no_invite = serializers.BooleanField(default=False)
    posting = serializers.CharField(max_length=30, allow_blank=True, default="")
    commission = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=100, allow_null=True, default=None)
    content = serializers.ChoiceField(choices=["all", "video", "live"], default="all")
    engagement = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=100, allow_null=True, default=None)
    brand = serializers.BooleanField(default=False)
    image = serializers.URLField(max_length=1000, allow_blank=True, default="")

    def validate(self, data):
        if bool(data["message2"]) != bool(data["product2"]):
            raise ValidationError("第二条话术和第二个商品 ID 需要一起填写")
        return data


class SearchRequest(serializers.Serializer):
    filters = Criteria()
    cursor = serializers.CharField(max_length=4096, allow_blank=True, default="")


class SaveRequest(serializers.Serializer):
    context_token = serializers.CharField(max_length=1024)
    filters = Criteria()
    plan = Plan()
    selected = serializers.ListField(child=serializers.CharField(max_length=4096), max_length=500)
    revision = serializers.IntegerField(min_value=0)


class MarketplaceThrottle(UserRateThrottle):
    scope = "influencer_marketplace"
    rate = "30/min"


def binding(task):
    return [task.tenant_id, task.pk, task.store_id, task.external_product_id]


def signed(task, filters, value, kind):
    return signing.dumps([binding(task), filters, value], salt="bd.market." + kind, compress=True)


def decode(task, filters, token, kind):
    try:
        scope, criteria, value = signing.loads(token, salt="bd.market." + kind, max_age=3600)
    except signing.BadSignature:
        raise ValidationError("候选凭证失效，请重新筛选")
    if scope != binding(task) or criteria != filters:
        raise ValidationError("任务或筛选已变化，请重新筛选")
    return value


def blocked(task):
    names = InfluencerRestriction.objects.filter(
        tenant_id=task.tenant_id, is_blacklisted=True, influencer__platform__iexact="tiktok",
    ).values_list("influencer__handle", flat=True)
    aliases = InfluencerPlatformAccount.objects.filter(
        tenant_id=task.tenant_id, platform="tiktok", is_active=True, influencer__restrictions__is_blacklisted=True,
        influencer__restrictions__tenant_id=task.tenant_id,
    ).values_list("handle", flat=True)
    return {normalize_tiktok_username(n) for n in chain(names, aliases)}


def market_request(task):
    auth = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=task.tenant_id, store_id=task.store_id, platform="tiktok", status="active",
    ).first()
    if not auth or "seller.creator_marketplace.read" not in auth.scopes or not (
        get_runtime_platform_config("tiktok").get("affiliate_seller_creator_read_approved")
    ):
        raise PermissionDenied("店铺未开通达人市场读取权限")
    try:
        return api(task)
    except PermissionError:
        raise PermissionDenied("联盟读取未启用")


def query(task, path, params, body):
    request = market_request(task)
    try:
        return request(path, params, body)
    except Exception as exc:
        raise APIException("TikTok 查询失败，请核对授权和平台额度后重试") from exc


def recently_invited(task):
    product = str(task.external_product_id or "")
    if not product.isdigit():
        raise ValidationError("缺少有效商品 ID，无法核对邀请历史")
    key = f"bd:invited90:v1:{task.tenant_id}:{task.store_id}:{product}"
    try:
        saved = cache.get(key)
        if saved is not None:
            return saved
        request = market_request(task)
        deadline = monotonic() + 40

        def read(*args):
            if monotonic() >= deadline:
                raise TimeoutError
            return request(*args)

        end = int(timezone.now().timestamp())
        # Only cache complete snapshots. Delivery still checks live history.
        people = {uid for _, batch in fetch(read, product, end - 90 * 86400, end) for uid in batch}
        cache.set(key, people, timeout=180)
        return people
    except PermissionDenied:
        raise
    except Exception as exc:
        raise APIException("同商品近 90 天邀请明细未核对完整，请稍后重试") from exc


def search(task, filters, cursor):
    params = {"page_size": 20}
    body = {}
    offset = 0
    if cursor:
        token, key, offset = decode(task, filters, cursor, "page")
        params["page_token"] = token
        body["search_key"] = key
    if filters["keyword"]:
        body["keyword"] = filters["keyword"]
    if filters["followers"]:
        body["follower_demographics"] = {"count_range": {"count_ge": filters["followers"]}}
    if filters["gmv"]:
        body["gmv_ranges"] = ["GMV_RANGE_10000_AND_ABOVE"]
    if filters["sales"]:
        body["units_sold_ranges"] = ["UNITS_SOLD_RANGE_1000_AND_ABOVE"]
    if filters["categories"]:
        body["category"] = [{"id": key} for key in filters["categories"]]
    affiliate = {}
    if filters.get("no_invite"):
        affiliate["not_invited_l90_days"] = True
    if filters.get("post_rate"):
        affiliate["post_rate"] = filters["post_rate"]
    if affiliate:
        body["affiliate_data"] = affiliate
    data = query(task, "/affiliate_seller/202608/marketplace_creators/search", params, body)
    page = data.get("creators")
    if not isinstance(page, list):
        raise APIException("平台未返回达人列表")
    seen, denied, items = set(), blocked(task), []
    prior = recently_invited(task) if filters.get("no_invite") and page else set()
    excluded = set()
    for rank, row in enumerate(page, offset + 1):
        uid, name = row.get("creator_open_id"), normalize_tiktok_username(row.get("username") or "")
        if not uid or not name or name in denied or uid in seen or rank <= filters["skip"]:
            continue
        categories = [str(k) for k in row.get("category_ids") or []]
        if filters["categories"] and not set(filters["categories"]).intersection(categories):
            continue
        demo = row.get("top_follower_demographics") or {}
        gender = demo.get("major_gender")
        if isinstance(gender, dict):
            gender = gender.get("gender")
        if filters["gender"] and gender != filters["gender"]:
            continue
        stats = {"followers": row.get("follower_count"), "views": row.get("avg_ec_video_view_count"),
                 "live": row.get("avg_ec_live_uv")}
        if any(filters[k] and (v is None or int(v) < filters[k]) for k,v in stats.items()):
            continue
        gmv = row.get("gmv") or {}
        value = dict(stats, uid=uid, username=name, categories=categories,
                     gmv=gmv.get("amount"), currency=gmv.get("currency"), rank=rank)
        seen.add(uid)
        if uid in prior:
            excluded.add(uid)
            continue
        items.append(dict(value, ticket=signed(task, filters, value, "person")))
    token = data.get("next_page_token")
    if token and (not data.get("search_key") or token == params.get("page_token")):
        raise APIException("平台分页异常，请重新查询")
    next_page = signed(task, filters, [token, data["search_key"], offset+len(page)], "page") if token else ""
    return {"items": items, "cursor": next_page, "scanned": offset+len(page), "excluded": len(excluded)}


def present(task, draft):
    if not draft:
        return {"revision": 0}
    if draft.binding != binding(task):
        return {"revision": draft.revision, "warning": "店铺或商品已变更，重新保存将替换原草稿"}
    # Old selections were not screened by the platform for these two conditions.
    filters = {"no_invite": False, "post_rate": "", **draft.filters}
    return {"revision": draft.revision, "filters": filters, "plan": {k:v for k,v in draft.plan.items() if k != "_review"},
            "selected": [dict(row, ticket=signed(task, filters, row, "person")) for row in draft.selected],
            "updated_at": draft.updated_at}


class MarketplaceView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = write_permission_code = "influencers.outreach.manage"
    throttle_classes = [MarketplaceThrottle]

    def post(self, request, pk, action):
        require_scope(request.user, self.write_permission_code)
        task = self.scoped_object(request, OutreachTask, tenant=request.user.tenant, pk=pk, is_deleted=False,
                                  store__platform__platform_type="tiktok", status__in=["pending", "in_progress"])
        if not task.external_product_id or not task.external_product_id.isdigit():
            raise ValidationError("需要有效的 TikTok 商品 ID")
        if action == "load":
            from .outreach_delivery import delivery_info
            draft = OutreachDraft.objects.filter(task=task).first()
            data = present(task, draft)
            data.update(delivery_info(task, draft, request.user))
            data["context_token"] = signed(task, {}, None, "context")
            return success_response(data)
        if action == "invite-history":
            from .outreach_delivery import historical_count
            crm_id = serializers.IntegerField(min_value=1).run_validation(request.data.get("crm_id"))
            return success_response({"historical": historical_count(task, crm_id)})
        if action == "approve":
            from .outreach_delivery import approve_draft
            return success_response(approve_draft(task, request.user, request.data.get("approval")))
        if action == "batch":
            from .outreach_delivery import deliver_batch
            return success_response(deliver_batch(task, request.user, request.data.get("approval")))
        if action == "deliver":
            from .outreach_delivery import deliver
            return success_response(deliver(task, request.user, request.data.get("approval")))
        if action == "categories":
            data = query(task, "/product/202309/categories", {"locale":"zh-CN"}, None)
            return success_response([{"id":str(c["id"]), "label":c["local_name"]}
                                     for c in data["categories"] if str(c["parent_id"]) == "0"])
        if action == "search":
            form = SearchRequest(data=request.data)
            form.is_valid(raise_exception=True)
            return success_response(search(task, **form.validated_data))
        if action != "save":
            raise ValidationError("不支持的操作")
        form = SaveRequest(data=request.data)
        form.is_valid(raise_exception=True)
        fields = form.validated_data
        decode(task, {}, fields["context_token"], "context")
        filters = fields["filters"]
        selected = {}
        for ticket in fields["selected"]:
            row = decode(task, filters, ticket, "person")
            selected[row["uid"]] = row
        if len(selected) + fields["plan"]["historical"] > fields["plan"]["limit"]:
            raise ValidationError("已选人数与历史人数之和超过计划上限")
        with transaction.atomic():
            current = self.scoped_object(request, OutreachTask.objects.select_for_update(), tenant=request.user.tenant,
                                         pk=pk, is_deleted=False, status__in=["pending","in_progress"])
            if binding(task) != binding(current):
                raise ValidationError("任务已变化，请重新加载")
            denied = blocked(current)
            if any(r["username"] in denied for r in selected.values()):
                raise ValidationError("部分达人已拉黑，请移除后保存")
            draft = OutreachDraft.objects.filter(task=current).first() or OutreachDraft(task=current)
            if draft.revision != fields["revision"]:
                raise ValidationError("其他人已保存此草稿，请重新打开")
            draft.revision += 1
            draft.binding = binding(current)
            draft.filters = filters
            draft.plan = form.data["plan"]
            draft.selected = list(selected.values())
            draft.editor_id = request.user.pk
            draft.updated_at = timezone.now()
            draft.save()
        return success_response(present(task, draft))
