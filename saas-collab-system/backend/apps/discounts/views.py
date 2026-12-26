import json
import uuid

from django.db.models import F
from django.db.models import Case, Count, IntegerField, Q, Value, When
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.common.responses import error_response, success_response
from apps.integrations.models import MarketplaceStoreAuthorization
from .models import Activity, Attempt, Batch, Item, Preview, public_attempt_target
from .permissions import DiscountMutationPermission, DiscountViewPermission, require_stores, stores_for
from .provider import capability
from .sync_state import store_sync_states
from .services import ACTIVITY_FIELDS, ITEM_FIELDS, plain_item, preview, recover, retry, submit, sync
from .serializers import PreviewSerializer
from . import records, notice, drafts


def number(value, default=1, maximum=1000000):
    try:
        n = int(value if value is not None else default)
    except (ValueError, TypeError):
        raise ValidationError("分页参数无效。") from None
    if not 1 <= n <= maximum:
        raise ValidationError("分页参数超出范围。")
    return n


def page(rows, request, fields=None, *, page_key="page", page_size=None):
    index = number(request.query_params.get(page_key))
    size = page_size or number(request.query_params.get("page_size"), 50, 100)
    # Existence of the next page avoids a full-range COUNT on every query.
    rows = rows.values(*fields) if fields else rows
    data = list(rows[(index - 1) * size:index * size + 1])
    return {"rows": data[:size], "more": len(data) > size, "page": index}


def batch_row(batch):
    return {"id": str(batch.pk), "source": batch.source, "status": batch.status, "message": batch.message,
            "created_at": batch.created_at, "finished_at": batch.finished_at, "parent_id": str(batch.parent_id) if batch.parent_id else None}


class Workspace(APIView):
    permission_classes = [IsAuthenticated, DiscountViewPermission]

    def get(self, request, platform):
        if "draft" in request.query_params:
            return success_response(drafts.read(request.user,platform,request.query_params["draft"],number(request.query_params.get("page"))))
        rows = page(stores_for(request.user, platform).order_by("code"), request,
                    ["id", "code", "name", "currency", "timezone", "status"])
        ids = [s["id"] for s in rows["rows"]]
        auths = list(MarketplaceStoreAuthorization.objects.filter(tenant=request.user.tenant, store_id__in=ids,
            platform=platform).select_related("integration_config")[:1000])
        counts = dict(Activity.objects.filter(tenant=request.user.tenant, store_id__in=ids).values_list("store_id").annotate(n=Count("id")))
        states = store_sync_states(request.user.tenant, platform, ids)
        from types import SimpleNamespace
        for store in rows["rows"]:
            store["authorization"] = capability(SimpleNamespace(pk=store["id"]), platform, auths)
            store["activity_count"] = counts.get(store["id"], 0)
            store["sync"] = states.get(store["id"], {"status": "never", "last_success_at": None, "stale": True, "validation": {}})
            auth = store["authorization"]
            validation = store["sync"]["validation"]
            if store["status"] != "active":
                auth.update(read=False, write=False, validated=False, label="店铺未启用")
            if auth["read"]:
                passed = validation.get("status") == "passed"
                auth.update(validated=passed, checked_at=validation.get("checked_at"),
                    label="读取验证通过" if passed else "读取验证失败" if validation.get("status") == "failed" else "已授权，尚未验证",
                    validation_message=validation.get("message", ""))
        return success_response(rows)


class Activities(APIView):
    permission_classes = [IsAuthenticated, DiscountViewPermission]

    def get(self, request, platform):
        if platform == "lazada":
            return self.lazada(request)
        rows = Activity.objects.filter(tenant=request.user.tenant, platform=platform,
            store__in=stores_for(request.user, platform)).annotate(
                status_order=Case(When(status="ongoing", then=Value(0)), When(status="upcoming", then=Value(1)),
                    When(status="expired", then=Value(2)), default=Value(3), output_field=IntegerField()),
            ).order_by("status_order", "-start", "-pk")
        if request.query_params.get("store_id"):
            rows = rows.filter(store_id=number(request.query_params["store_id"]))
        state = request.query_params.get("status", "all")
        if state != "all":
            rows = rows.filter(status=state)
        if request.query_params.get("quick") == "1" and platform != "lazada":
            rows = rows.filter(status="ongoing", kind="FIXED_PRICE")
            if platform in {"shopee", "tiktok"} and request.query_params.get("store_id"):
                latest = Attempt.objects.filter(batch__tenant=request.user.tenant, batch__platform=platform,
                    batch__source="sync", store_id=number(request.query_params["store_id"]),
                    status="succeeded", target__scope="quick").order_by("-finished_at", "-pk").first()
                if latest:
                    newer_full = Attempt.objects.filter(batch__tenant=request.user.tenant, batch__platform=platform,
                        batch__source="sync", store_id=latest.store_id, status="succeeded", finished_at__gt=latest.finished_at).filter(
                            Q(target__scope="full") | ~Q(target__has_key="scope")).exists()
                    if not newer_full:
                        rows = rows.filter(external_id__in=latest.target.get("headers", []))
        term = str(request.query_params.get("search") or "").strip()[:255]
        field = request.query_params.get("field", "name")
        if field not in {"name", "external_id", "seller_sku"}:
            raise ValidationError("搜索字段无效。")
        if term:
            lookup = "exact" if request.query_params.get("mode") == "exact" else "icontains"
            if field == "seller_sku":
                rows = rows.filter(pk__in=Item.objects.filter(activity__in=rows, **{f"seller_sku__{lookup}": term}).values("activity_id"))
            else:
                rows = rows.filter(**{f"{field}__{lookup}": term})
        rows = rows.annotate(item_count=Count("items"))
        data = page(rows, request, [*ACTIVITY_FIELDS, "platform", "synced_at", "store__code", "store__timezone", "item_count", "items_available"])
        for row in data["rows"]:
            if not row["items_available"]:
                row["item_count"] = None
        return success_response(data)

    def lazada(self, request):
        rows = Item.objects.filter(activity__tenant=request.user.tenant, activity__platform="lazada",
            activity__store__in=stores_for(request.user, "lazada"))
        if request.query_params.get("store_id"):
            rows = rows.filter(activity__store_id=number(request.query_params["store_id"]))
        state = request.query_params.get("status", "all")
        if state != "all":
            rows = rows.filter(promotion_status=state)
        field = request.query_params.get("field", "name")
        fields = {"name": "spu", "external_id": "activity__external_id", "seller_sku": "seller_sku"}
        if field not in fields:
            raise ValidationError("搜索字段无效。")
        term = str(request.query_params.get("search") or "").strip()[:255]
        if term:
            rows = rows.filter(**{fields[field] + ("__exact" if request.query_params.get("mode") == "exact" else "__icontains"): term})
        data = page(rows.order_by("-activity__synced_at", "id"), request,
                    ["id", "activity_id", *ITEM_FIELDS, "promotion_status", "activity__name", "activity__store_id", "activity__store__code", "activity__store__timezone"])
        for row in data["rows"]:
            row.update(row_key=row["id"], id=row["activity_id"], name=row["activity__name"], store_id=row["activity__store_id"],
                       store__code=row["activity__store__code"], store__timezone=row["activity__store__timezone"],
                       sale_start=row["start"], sale_end=row["end"], start=None, end=None, kind="FIXED_PRICE",
                       status=row["promotion_status"], item_count=1)
        return success_response(data)


class Items(APIView):
    permission_classes = [IsAuthenticated, DiscountViewPermission]

    def get(self, request, platform, pk):
        activity = Activity.objects.filter(tenant=request.user.tenant, platform=platform, pk=pk,
            store__in=stores_for(request.user, platform)).first()
        if not activity:
            raise ValidationError("活动不存在或无权查看。")
        if not activity.items_available:
            raise ValidationError("此历史活动的商品明细未完整获取，数量未知（不代表零）；请同步后重试。")
        rows = activity.items.order_by("product_id", "sku_id")
        term = str(request.query_params.get("search") or "").strip()[:255]
        if term:
            rows = rows.filter(Q(seller_sku__icontains=term) | Q(spu__icontains=term))
        if request.query_params.get("product_id"):
            rows = rows.filter(product_id=request.query_params["product_id"])
        data = page(rows, request, ITEM_FIELDS)
        data["rows"] = [plain_item(r) for r in data["rows"]]
        data["activity"] = {k: getattr(activity, k) for k in ACTIVITY_FIELDS}
        return success_response(data)


class Catalog(APIView):
    permission_classes = [IsAuthenticated, DiscountViewPermission]

    def get(self, request, platform):
        store = require_stores(request.user, platform, [number(request.query_params.get("store_id"))])[0]
        rows = Item.objects.filter(activity__tenant=request.user.tenant, activity__store=store, activity__platform=platform)
        if platform != "lazada" and request.query_params.get("purpose") != "create":
            try:
                ids = [int(v) for v in request.query_params.get("activity_ids", "").split(",") if v]
            except ValueError:
                raise ValidationError("活动选择无效。") from None
            if not ids or len(ids) > 200:
                return success_response({"rows": [], "more": False, "page": 1})
            rows = rows.filter(activity_id__in=ids, activity__kind="FIXED_PRICE", activity__status="ongoing")
        if request.query_params.get("product_id"):
            product_id = str(request.query_params["product_id"])
            if not product_id.isdigit() or len(product_id) > 20:
                raise ValidationError("商品ID无效。")
            rows = rows.filter(product_id=product_id)
        term = str(request.query_params.get("search") or "").strip()[:255]
        if term:
            rows = rows.filter(Q(spu__istartswith=term) | Q(seller_sku__istartswith=term))
        return success_response(page(rows.order_by("activity_id", "seller_sku", "pk"), request, ITEM_FIELDS))


def retired_quick_preview():
    # Old tabs display the envelope message only for 2xx responses. Never issue a preview ID.
    return error_response("DISCOUNT_QUICK_PREVIEW_RETIRED",
        "快速改价已更新，本次请求未执行。请先复制表格内容，再刷新页面，核对后重新预览。", status=200)


class Mutation(APIView):
    permission_classes = [IsAuthenticated, DiscountMutationPermission]

    def post(self, request, platform, operation):
        data = request.data
        if not isinstance(data, dict) or len(json.dumps(data, ensure_ascii=False).encode()) > 256 * 1024:
            raise ValidationError("请求格式无效或超过256KiB。")
        if operation == "draft":
            return success_response(drafts.mutate(request.user, platform, data))
        if operation == "preview":
            allowed = {"request_id", "source", "configs", "store_id", "activity_id", "op", "after", "items"}
            if set(data) - allowed:
                raise ValidationError("预览包含不支持的字段。")
            serializer = PreviewSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            if serializer.validated_data["source"] == "quick":
                ids = {row["store_id"] for row in serializer.validated_data["configs"]}
                require_stores(request.user, platform, sorted(ids), "execute")
                return retired_quick_preview()
            obj = preview(request.user, platform, serializer.validated_data)
            return success_response({"id": str(obj.pk), "targets": obj.targets, "expires_at": obj.expires_at})
        try:
            request_id = uuid.UUID(str(data.get("request_id")))
        except (ValueError, TypeError):
            raise ValidationError("缺少有效的请求编号。") from None
        if operation == "sync":
            obj = sync(request.user, platform, data.get("store_ids"), request_id, data.get("scope", "full"))
        elif operation == "submit" and data.get("source") == "quick":
            if set(data) - {"source", "configs", "request_id", "row_numbers", "draft"}:
                raise ValidationError("快速改价包含不支持的字段。")
            serializer = PreviewSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            obj = drafts.submit(request.user, platform, serializer.validated_data, request_id, data.get("row_numbers"), data.get("draft"))
        elif operation == "submit" and data.get("source") == "restore":
            if set(data) != {"source", "batch_id", "attempt_ids", "request_id"}:
                raise ValidationError("恢复只接受原批次、明细编号和请求编号。")
            obj = records.restore(request.user, platform, self.batch_id(data), request_id, data["attempt_ids"])
        elif operation == "submit":
            try:
                preview_id = uuid.UUID(str(data.get("preview_id")))
            except (ValueError, TypeError):
                raise ValidationError("预览编号无效。") from None
            if Preview.objects.filter(pk=preview_id, tenant=request.user.tenant, user=request.user,
                                      platform=platform, source="quick").exists():
                return retired_quick_preview()
            obj = submit(request.user, platform, preview_id, request_id)
        elif operation == "retry":
            obj = retry(request.user, platform, self.batch_id(data), request_id)
        elif operation == "verify":
            obj = retry(request.user, platform, self.batch_id(data), request_id, verify=True)
        elif operation == "recover":
            obj = recover(request.user, platform, self.batch_id(data))
        else:
            raise ValidationError("不支持此操作。")
        return success_response(batch_row(obj), status=202)

    @staticmethod
    def batch_id(data):
        try:
            return uuid.UUID(str(data.get("batch_id")))
        except (ValueError, TypeError):
            raise ValidationError("批次编号无效。") from None


def record_summaries(batches, visible):
    ids = [row["id"] for row in batches]
    # Only aggregate the requested batch page and visible stores; never load target snapshots here.
    summaries = {str(pk): {"counts": {}, "result_counts": {}, "stores": set(), "skus": set(), "target_count": 0} for pk in ids}
    attempts = Attempt.objects.filter(batch_id__in=ids, store__in=visible)
    for batch_id, store_id, code, status, result, count in attempts.values_list(
            "batch_id", "store_id", "store__code", "status", records.outcome()).annotate(n=Count("id")).iterator(chunk_size=100):
        summary = summaries[str(batch_id)]
        summary["counts"][status] = summary["counts"].get(status, 0) + count
        summary["result_counts"][result] = summary["result_counts"].get(result, 0) + count
        summary["stores"].add(store_id)
        summary["store_code"] = min(summary.get("store_code", code), code)
        summary["target_count"] += count
    for batch_id, store_id, product_id, sku_id in attempts.values_list("batch_id", "store_id", "target__product_id", "target__sku_id").distinct().iterator(chunk_size=100):
        if sku_id is not None:
            summaries[str(batch_id)]["skus"].add((store_id, product_id, sku_id))
    notifications = notice.status_for(ids)
    config_rows = {}
    for batch_id, nums in attempts.filter(batch__source__in=["quick","restore"]).order_by().values_list(
            "batch_id","target__rows").iterator(chunk_size=100):
        config_rows.setdefault(str(batch_id),set()).update(nums or [])
    for batch_id, configs in Batch.objects.filter(pk__in=ids,preview__source="record").values_list("pk","preview__request__configs"):
        stores = summaries[str(batch_id)]["stores"]
        config_rows[str(batch_id)] = [r for r in configs if r.get("store_id") in stores]
    for row in batches:
        row["notification"] = notifications.get(str(row["id"]))
        row["config_count"] = len(config_rows.get(str(row["id"]),[]))
        summary = summaries[str(row["id"])]
        row.update(actor=row.pop("user__username", ""), counts=summary["counts"], store_count=len(summary["stores"]),
                   store_code=summary.get("store_code", ""), result_counts=summary["result_counts"],
                   sku_count=len(summary["skus"]), target_count=summary["target_count"])
    return batches


def annotate_shopee_status(tenant_id, rows):
    from apps.listings.models import PlatformProductDetail

    candidates = []
    for row in rows:
        if row["status"] != "failed" or "code=discount.item_status_invalid" not in (row["message"] or "").replace("。", " ").split():
            continue
        target = row["target"]
        if target.get("product_id") and target.get("sku_id"):
            candidates.append((row, (row["store_id"], str(target["product_id"]), str(target["sku_id"]))))
    if not candidates:
        return
    unlisted = set(PlatformProductDetail.objects.filter(
        tenant_id=tenant_id, store_id__in={key[0] for _, key in candidates},
        platform_id=F("store__platform_id"), source="api", sales_status="UNLIST",
        platform_variant_id__in={key[2] for _, key in candidates},
    ).order_by().values_list("store_id", "platform_product_id", "platform_variant_id"))
    for row, key in candidates:
        if key in unlisted:
            row["message"] += " 商品已下架"


class Batches(APIView):
    permission_classes = [IsAuthenticated, DiscountViewPermission]

    def get(self, request, platform, pk=None):
        visible = stores_for(request.user, platform)
        rows = Batch.objects.filter(tenant=request.user.tenant, platform=platform,
            attempts__store__in=visible).distinct().order_by("-created_at", "-pk")
        fields = ["id", "source", "status", "message", "created_at", "finished_at", "parent_id", "user__username"]
        if pk:
            obj = rows.select_related("user").filter(pk=pk).first()
            if not obj:
                raise ValidationError("执行记录不存在或无权查看。")
            attempts = obj.attempts.filter(store__in=visible)
            if request.query_params.get("progress"):
                counts, results = {}, {}
                for status, result, n in attempts.order_by().values_list("status", records.outcome()).annotate(n=Count("pk")):
                    counts[status] = counts.get(status, 0) + n
                    results[result] = results.get(result, 0) + n
                progress = None
                if obj.source == "quick_check":
                    progress = attempts.filter(status="queued").order_by("store_id", "pk").values(
                        "id", "store__code", "message").first()
                return success_response({**batch_row(obj), "checking": progress, "counts": counts, "result_counts": results, "parent_id": None})
            summary = {}
            if request.query_params.get("summary"):
                summary["configs"] = records.lines(obj, attempts)
                summary["result_counts"] = records.result_counts(attempts)
                summary["notification"] = notice.status_for([pk]).get(str(pk))
            attempts = records.detail_filter(attempts,request.query_params)
            detail = page(attempts.order_by("pk"), request, ["id"])
            ids = [row["id"] for row in detail["rows"]]
            # MySQL filesort can retain the large JSON checkpoint even when only
            # JSON progress is selected. Sort IDs first; fetch progress unsorted.
            projected = attempts.filter(pk__in=ids).order_by().annotate(
                public_target=public_attempt_target(), result=records.outcome()).values(
                "id", "store_id", "store__code", "public_target", "status", "result", "message", "created_at", "finished_at")
            by_id = {row["id"]: row for row in projected}
            detail["rows"] = [by_id[pk] for pk in ids if pk in by_id]
            for row in detail["rows"]:
                row["target"] = row.pop("public_target")
                if obj.source == "quick" and row["status"] == "succeeded" and obj.status not in ("running","queued"):
                    try:
                        row["reversible"] = records.reversible(row["target"])
                    except ValueError:
                        row["reversible"] = False
            if platform == "shopee":
                annotate_shopee_status(obj.tenant_id, detail["rows"])
            # Direct retry links are paginated; parent navigation permits arbitrarily long chains.
            history = page(rows.filter(parent_id=obj.pk).order_by("created_at"), request, fields, page_key="history_page", page_size=20)
            record_summaries(history["rows"], visible)
            parent_id = str(obj.parent_id) if obj.parent_id and rows.filter(pk=obj.parent_id).exists() else None
            result = {}
            if obj.source == "preview_read" and obj.status == "succeeded" and obj.user_id == request.user.pk:
                from .preview_read import preview_id
                saved = Preview.objects.filter(pk=preview_id(obj.pk), tenant=request.user.tenant, user=request.user).first()
                if saved:
                    result["preview"] = {"id": str(saved.pk), "targets": saved.targets, "expires_at": saved.expires_at}
            return success_response({**batch_row(obj), **summary, **detail, **result, "actor": obj.user.username, "parent_id": parent_id,
                                     "history": history["rows"], "history_more": history["more"], "history_page": history["page"]})
        rows = records.filtered(rows, visible, request.query_params, request.user)
        source = request.query_params.get("source")
        if source:
            if source not in {"quick", "manage", "sync", "verify", "preview_read", "restore"}:
                raise ValidationError("记录来源无效。")
            rows = rows.filter(source__in=["quick", "quick_check"]) if source == "quick" else rows.filter(source=source)
        # Count distinct batches across all pages, before applying the selected status.
        counts = None
        if request.query_params.get("stats") == "1":
            counts = dict(rows.order_by().values_list("status").annotate(n=Count("pk", distinct=True)))
        status = request.query_params.get("status")
        if status:
            groups = {"in_progress": ["queued", "running"], "errors": ["failed", "dispatch_failed"]}
            rows = rows.filter(status__in=groups.get(status, [status]))
        data = page(rows, request, fields, page_size=20)
        if counts is not None:
            data["status_counts"] = counts
        record_summaries(data["rows"], visible)
        return success_response(data)
