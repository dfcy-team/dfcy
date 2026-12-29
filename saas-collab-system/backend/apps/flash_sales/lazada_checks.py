from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.common.responses import error_response, success_response
from apps.integrations.readonly_clients import LazadaReadonlyClient
from apps.rpa.models import RPATask
from .lazada_views import authorization, lazada_store
from .permissions import visible_stores
from .services import audit
from .views import FlashView


TASK = "lazada_flash_check"
ACTIVE = ("pending", "claimed", "running", "retrying")


def checks(store):
    return RPATask.objects.filter(tenant_id=store.tenant_id, task_type=TASK,
                                  business_type="lazada_store", business_id=str(store.pk))


def summary(task):
    expected = task.payload
    observed = task.result.get("result", {})
    if not isinstance(observed, dict):
        observed = {}
    match = None
    if task.status == RPATask.Status.SUCCESS:
        match = all(observed.get(k) == expected[k] for k in ("activity_id", "status", "sku_count"))
    return {"id": task.pk, "activity_id": expected["activity_id"], "status": task.status,
            "created_at": task.created_at, "matched": match,
            "expected_count": expected["sku_count"], "expected_status": expected["status"],
            "actual_count": observed.get("sku_count"), "actual_status": observed.get("status")}


class LazadaChecks(FlashView):
    def get(self, request, store_id):
        store = lazada_store(request.user, store_id)
        return success_response({"rows": [summary(t) for t in checks(store).order_by("-id")[:20]]})

    def post(self, request, store_id):
        store = lazada_store(request.user, store_id)
        get_object_or_404(visible_stores(request.user, "execute"), pk=store.pk)
        key = serializers.RegexField(r"^[0-9]{1,24}$").run_validation(request.data.get("activity_id"))
        active = checks(store).filter(status__in=ACTIVE, payload__activity_id=key).first()
        if active:
            return success_response(summary(active))
        auth = authorization(request, store)
        try:
            client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
            response = client._request("/rest/promotion/storeflashsale/get", {"id": key})
            if str(response["success"]).lower() != "true" or str(response["data"]["id"]) != key:
                raise ValueError
            activity = response["data"]
            count = len(activity["sku_model_list"])
            state = activity["status"]
        except (ValidationError, ValueError, TypeError, KeyError, OSError):
            return error_response("LAZADA_READ_FAILED", "无法核实该店铺的闪购活动，未下发任务。", status=502)
        with transaction.atomic():
            get_object_or_404(visible_stores(request.user, "execute").filter(
                platform__platform_type="lazada", status="active").select_for_update(), pk=store.pk)
            active = checks(store).filter(status__in=ACTIVE, payload__activity_id=key).first()
            if active:
                return success_response(summary(active))
            task = RPATask.objects.create(
                tenant_id=store.tenant_id, task_type=TASK, business_type="lazada_store",
                business_id=str(store.pk), execution_mode=RPATask.ExecutionMode.DRY_RUN, max_retry_count=0,
                payload={"platform": "lazada", "queue_key": "lazada-flash-check:" + store.code,
                         "account_alias": store.code, "region": auth.region, "activity_id": key,
                         "status": state, "sku_count": count},
            )
            audit(request.user, "lazada_flash_check", task, {"store_id": store.pk, "activity_id": key})
        return success_response(summary(task))
