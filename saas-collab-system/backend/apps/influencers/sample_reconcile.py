"""One TikTok shipment per store/order; never transfer a BD's claim by nickname."""
from datetime import timedelta, timezone as dt_timezone

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import BDVideoAttribution, BdSampleAttributionSnapshot, SampleFulfillment
from .scopes import filter_queryset

IMPORTS = ("tiktok_ph_free_sample_api", "tiktok_myth_free_sample_api")
SYSTEM_USER = "tiktok_sample_system_import"
BJ = dt_timezone(timedelta(hours=8))


def conflict(reason):
    raise ValidationError({"sample_order_no": reason}, code="conflict")


def system_sample(row):
    return (row.source in IMPORTS and row.link_type == "direct" and not row.outreach_task_id
            and row.owner.username == SYSTEM_USER and row.owner.tenant_id == row.tenant_id)


def locked_snapshot(row):
    snap = BdSampleAttributionSnapshot.objects.select_for_update().filter(
        tenant_id=row.tenant_id, fulfillment=row, store_id=row.store_id,
        owner_id=row.owner_id, influencer_id=row.influencer_id, product_id=row.external_product_id,
    ).first()
    if not snap or snap.order_attribution_snapshots.exists() or BDVideoAttribution.objects.filter(
        sample_fulfillment=row
    ).exists():
        conflict("绩效快照缺失、归属不一致或已有下游归因，请人工核对。")
    return snap


def sync_snapshot(row, snap):
    first = row.items.filter(tenant_id=row.tenant_id).order_by("pk").first()
    snap.owner_id = row.owner_id
    snap.sample_status = row.status
    snap.shipped_at = row.shipped_at
    snap.sampled_at = row.sample_sent_at
    snap.sku_id = first.requested_sku or "" if first else ""
    snap.cost_amount = row.calculated_cost
    snap.legacy_inferred = False
    snap.save(update_fields=["owner", "sample_status", "shipped_at", "sampled_at", "sku_id",
                             "cost_amount", "legacy_inferred", "updated_at"])


def day_window(stamp):
    start = stamp.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    return {"sample_sent_at__gte": start, "sample_sent_at__lt": start + timedelta(days=1)}


def claim_existing(*, user, task, target, influencer, owner, store, product, data, request_key, request_hash):
    from .services import (_audit, _cas_state_update, _normalize_quick_tags, next_number, reserve_number,
                           recompute_outreach_task_completion)

    if store.platform.platform_type != "tiktok" or data.get("source", "manual") != "manual" or not task:
        return None
    order = str(data.get("sample_order_no") or "").strip()
    rows = SampleFulfillment.objects.select_for_update().filter(tenant=user.tenant, store=store)
    if order:
        candidates = rows.filter(sample_order_no=order, is_deleted=False)
        if not candidates.exists() and rows.filter(sample_order_no=order).exists():
            conflict("订单已归档，请核对后再提交。")
    elif task and product and influencer.handle:
        # No order number: a verified profile id and a single same-day shipment are mandatory.
        candidates = rows.filter(influencer=influencer, external_product_id=product, source__in=IMPORTS,
                                 is_deleted=False, **day_window(timezone.now())).exclude(sample_order_no="")
    else:
        return None
    hits = list(candidates.order_by("pk")[:2])
    if not hits:
        return None
    if len(hits) != 1:
        conflict("存在多个候选，请核对样品订单号。")
    row = hits[0]
    if row.is_deleted or not filter_queryset(user, rows, "influencers.fulfillment.manage").filter(pk=row.pk).exists():
        conflict("该订单不可认领，请核对店铺及数据范围。")
    if (not product or row.influencer_id != influencer.pk or row.external_product_id != product
            or row.items.exclude(external_product_id__in=["", product]).exists()):
        conflict("订单对应的达人或商品不一致，请核对后再提交。")
    if not order and rows.filter(sample_order_no=row.sample_order_no, is_deleted=False).exclude(pk=row.pk).exists():
        conflict("订单已有多条记录，请先核对。")
    if not system_sample(row):
        if (task and row.owner_id == owner.pk == user.pk and row.outreach_task_id == task.pk
                and row.outreach_target_id == getattr(target, "pk", None) and row.link_type == "DRJL"):
            return row
        conflict("该订单已登记或由其他负责人认领，不能重复创建。")
    if owner.pk != user.pk or row.status in ("cancelled", "blacklisted"):
        conflict("请由建联任务负责人认领有效系统订单。")
    snap = locked_snapshot(row)
    before = {"owner": row.owner_id, "type_no": row.type_no, "source": row.source,
              "link_type": row.link_type, "version": row.version, "original_request": row.request_key}
    tags = _normalize_quick_tags(data.get("quick_tags", []))
    notes = str(data.get("notes") or "").strip()
    # Preserve source/external_id for the importer and keep verified SKU, shipping and deadlines.
    number = next_number(user.tenant, "type", "DRJL")
    reserve_number(row, "type", number)
    _cas_state_update(
        row, tenant=user.tenant, expected_status=row.status, expected_version=row.version,
        owner=owner, outreach_task=task, outreach_target=target, link_type="DRJL",
        type_no=number, request_key=request_key, request_hash=request_hash,
        notes=notes or row.notes, quick_tags=tags or row.quick_tags, version=row.version + 1, updated_at=timezone.now(),
    )
    sync_snapshot(row, snap)
    _audit(user, "claim_imported_sample", "sample_fulfillment", row, before=before,
           after={"owner": owner.pk, "task": task.pk, "type_no": row.type_no})
    recompute_outreach_task_completion(user=user, task=task)
    return row


def _bd_deadline(row):
    from .services import sample_video_overdue_days

    # Warehouse corrections must not restart a BD's fulfillment window.
    return row.video_deadline_at or row.sample_sent_at + timedelta(days=sample_video_overdue_days(row.tenant_id))


@transaction.atomic
def reconcile_verified(*, tenant, store, creator, product, order, sent_at, shipped_at, warehouse,
                       checked, actor, apply):
    """Called only by the warehouse-verified runner with the tenant lock already held."""
    from .services import _audit, _cas_state_update, _recalculate_sample_costs
    from .models import FulfillmentStatusEvent

    rows = SampleFulfillment.objects.filter(tenant=tenant, store=store)
    if apply:
        rows = rows.select_for_update()
    match = list(rows.filter(sample_order_no=order, is_deleted=False)[:2])
    if not match and rows.filter(sample_order_no=order).exists():
        return "archived_sample"
    if not match and creator and creator.handle:
        match = list(rows.filter(sample_order_no="", influencer=creator, external_product_id=product,
                                 source="manual", link_type="DRJL", is_deleted=False,
                                 **day_window(sent_at))[:2])
    if not match:
        return None
    if len(match) != 1 or not creator or shipped_at < sent_at:
        return "ambiguous_sample"
    row = match[0]
    if (row.is_deleted or row.source != "manual" or row.link_type != "DRJL" or not row.outreach_task_id
            or row.influencer_id != creator.pk or row.external_product_id != product
            or row.status in ("cancelled", "blacklisted") or not checked
            or row.items.exclude(external_product_id__in=["", product]).exists()):
        return "sample_conflict"
    if not apply:
        return "would_refresh_bd"
    actual = sorted((sku.pk, line["sku"], line["quantity"], warehouse.pk) for line, sku in checked)
    existing = list(row.items.order_by("sku_id", "requested_sku", "quantity", "warehouse_id")
                    .values_list("sku_id", "requested_sku", "quantity", "warehouse_id"))
    if (row.sample_order_no == order and row.shipped_at == shipped_at and row.status != "pending"
            and actual == existing):
        return "bd_unchanged"
    snap = locked_snapshot(row)
    before = {"owner": row.owner_id, "status": row.status, "version": row.version,
              "items": list(row.items.values("warehouse_id", "requested_sku", "quantity"))}
    pending = row.status == "pending"
    _cas_state_update(row, tenant=tenant, expected_status=row.status, expected_version=row.version,
                      sample_order_no=order, shipped_at=shipped_at, status="shipped" if pending else row.status,
                      video_deadline_at=_bd_deadline(row),
                      version=row.version + 1, updated_at=timezone.now())
    if pending:
        FulfillmentStatusEvent.objects.create(tenant=tenant, fulfillment=row, actor=actor,
            from_status="pending", to_status="shipped", reason="verified_sample_order")
    row = _recalculate_sample_costs(user=actor, fulfillment=row, item_payloads=[
        dict(warehouse=warehouse, sku=sku, requested_sku=line["sku"], quantity=line["quantity"],
             external_product_id=product, site_code=store.country_code) for line, sku in checked])
    sync_snapshot(row, snap)
    _audit(actor, "verified_bd_sample", "sample_fulfillment", row, before=before,
           after={"order": order, "owner": row.owner_id, "version": row.version})
    return "refreshed_bd"


@transaction.atomic
def merge_reviewed_pair(*, actor, keep_no, import_no, versions, apply=False):
    """Offline maintenance only. Never called by the API or scheduled import."""
    from .models import FulfillmentStatusEvent, VideoResult
    from .services import _audit, _cas_state_update, _lock_tenant

    if not actor.is_active or not actor.is_superuser or not actor.tenant_id:
        conflict("需要租户维护授权。")
    _lock_tenant(actor)
    rows = SampleFulfillment.objects.select_for_update().filter(tenant=actor.tenant, is_deleted=False)
    keep = rows.get(fulfillment_no=keep_no)
    old = rows.get(fulfillment_no=import_no)
    if (not system_sample(old) or keep.source != "manual" or keep.link_type != "DRJL"
            or not keep.outreach_task_id or keep.owner.username == SYSTEM_USER
            or keep.store.platform.platform_type != "tiktok" or not keep.sample_order_no.strip()
            or not keep.external_product_id or not keep.influencer_id
            or (keep.version, old.version) != tuple(versions)
            or keep.status != "shipped" or old.status not in ("shipped", "completed")
            or not old.shipped_at or keep.calculated_cost != old.calculated_cost
            or any(getattr(keep, key) != getattr(old, key) for key in (
                "store_id", "sample_order_no", "influencer_id", "external_product_id"))
            or rows.filter(store=keep.store, sample_order_no=keep.sample_order_no).count() != 2):
        conflict("订单版本、身份、金额或进度不符合合并条件。")

    def lines(row):
        return list(row.items.select_for_update().order_by("requested_sku").values_list(
            "sku_id", "warehouse_id", "requested_sku", "quantity", "unit_cost", "external_product_id"))

    items = lines(keep)
    if (not items or items != lines(old) or any(not all(line[:4]) or line[5] not in (
            "", keep.external_product_id) for line in items)):
        conflict("出库明细不一致。")
    snap = locked_snapshot(keep)
    locked_snapshot(old)
    videos = list(VideoResult.objects.select_for_update().filter(sample_fulfillment=old))
    if any(v.tenant_id != keep.tenant_id or v.influencer_id != keep.influencer_id
           or v.store_id not in (None, keep.store_id) or v.outreach_task_id not in (None, keep.outreach_task_id)
           for v in videos):
        conflict("履约视频归属冲突。")
    if not apply:
        return {"status": old.status, "videos": len(videos)}
    now = timezone.now()
    before = {"import_id": old.pk, "status": keep.status, "shipped_at": str(keep.shipped_at),
              "deadline": str(keep.video_deadline_at), "videos": [v.pk for v in videos]}
    _cas_state_update(keep, tenant=actor.tenant, expected_status=keep.status, expected_version=keep.version,
                      status=old.status, shipped_at=old.shipped_at, finalized_at=old.finalized_at,
                      video_deadline_at=_bd_deadline(keep), version=keep.version + 1, updated_at=now)
    for video in videos:
        video.sample_fulfillment = keep
        video.outreach_task_id = keep.outreach_task_id
        video.save(update_fields=["sample_fulfillment", "outreach_task", "updated_at"])
    if keep.status == "completed":
        FulfillmentStatusEvent.objects.create(tenant=actor.tenant, fulfillment=keep, actor=actor,
            from_status="shipped", to_status="completed", reason="verified_import_merge")
    # Retain source, historical events and snapshot for audit; attribution excludes archived samples.
    _cas_state_update(old, tenant=actor.tenant, expected_status=old.status, expected_version=old.version,
                      is_deleted=True, deleted_at=now, deleted_by=actor, version=old.version + 1, updated_at=now)
    sync_snapshot(keep, snap)
    _audit(actor, "merge_imported_sample", "sample_fulfillment", keep, before=before,
           after={"archived": old.pk, "status": keep.status, "owner": keep.owner_id})
    return keep
