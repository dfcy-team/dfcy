"""System-run bridge for bounded, tenant-scoped creator and video collection."""
from datetime import date, timedelta
from time import sleep
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.influencers.models import TikTokCreatorProfileSnapshot
from apps.influencers.scopes import allowed_countries
from apps.influencers.tiktok_creator_rotation import MARKETS, plan_market_rotation
from .adapters import ProductionReadonlyAdapter
from .models import CollectionUnitReceipt, SyncCursor, SyncJob


def _rotation_policy(policy):
    rotation = policy.get("market_rotation")
    keys = {"batch_size", "shard_count", "shard_index"}
    if (not isinstance(rotation, dict) or set(rotation) not in (keys, keys | {"verified_version"})
            or "influencer_ids" in policy):
        raise ValidationError("COLLECTION_ROTATION_POLICY_INVALID")
    limit, count, index = (rotation[k] for k in ("batch_size", "shard_count", "shard_index"))
    max_batch = 20 if "verified_version" in rotation else 10
    if (any(type(v) is not int for v in (limit, count, index))
            or not 1 <= limit <= max_batch or not 1 <= count <= 10 or not 0 <= index < count):
        raise ValidationError("COLLECTION_ROTATION_POLICY_INVALID")
    if "verified_version" in rotation and rotation["verified_version"] not in ("202508", "202608"):
        raise ValidationError("COLLECTION_CREATOR_DETAIL_VERSION_INVALID")
    return dict(rotation)


def _rotation_cursor(job, rotation):
    prefix = "creator-verified-v1" if rotation.get("verified_version") else "creator-market-v1"
    key = f"{prefix}:{rotation['store_id']}:{rotation['market']}:{rotation['shard_count']}:{rotation['shard_index']}"
    return SyncCursor.objects.filter(tenant_id=job.tenant_id, sync_job_id=job.pk, cursor_key=key), key


def _rotation_position(queryset):
    value = queryset.values_list("cursor_value", flat=True).first()
    if value is None:
        return 0
    if not value.isascii() or not value.isdecimal() or len(value) > 20:
        raise ValidationError("COLLECTION_ROTATION_POSITION_INVALID")
    return int(value)


def _rotation_ids(job, rotation, after, limit, *, priority_job=None, exclude_ids=(), missing_id_first=False,
                  legacy_metrics=False, refresh_only=False):
    return plan_market_rotation(tenant_id=job.tenant_id, market=rotation["market"], after=after, limit=limit,
                                shard_count=rotation["shard_count"], shard_index=rotation["shard_index"],
                                verified_store_id=rotation["store_id"] if rotation.get("verified_version") else None,
                                priority_job=priority_job, exclude_ids=exclude_ids, missing_id_first=missing_id_first,
                                legacy_metrics=legacy_metrics, refresh_only=refresh_only)


def _rotation_batch(job, rotation, origin):
    limit = rotation["batch_size"]
    priority = []
    if job.store_authorization_id and not rotation.get("verified_version"):
        # Leave room for verified refreshes and regular rotation during a draft backlog.
        priority = _rotation_ids(job, rotation, 0, max(1, limit // 2), priority_job=job, missing_id_first=True)
        # Prefer cached Open IDs while reserving space for new handle searches.
        detail_slots = limit - (limit + 4) // 5 - len(priority)
        if detail_slots > 0:
            # Drain pre-metrics snapshots without advancing the regular cursor.
            legacy = []
            if limit >= 5:
                slots = min(detail_slots, limit * 2 // 5)
                legacy = _rotation_ids(job, rotation, 0, slots, priority_job=job,
                                       exclude_ids=priority, refresh_only=True)
                if not legacy:
                    legacy = _rotation_ids(job, rotation, 0, slots, priority_job=job,
                                           exclude_ids=priority, legacy_metrics=True)
            if len(legacy) < detail_slots:
                priority += _rotation_ids(job, rotation, 0, detail_slots - len(legacy),
                                          priority_job=job, exclude_ids=priority + legacy)
            priority += legacy
    rest = limit - len(priority)
    if not rest:
        return priority, []
    regular = _rotation_ids(job, rotation, origin, rest, exclude_ids=priority)
    if not regular and origin:
        regular = _rotation_ids(job, rotation, 0, rest, exclude_ids=priority)
    return priority, regular


def collection_plan(policy, resource, today):
    if not isinstance(policy, dict) or type(policy.get("actor_id")) is not int or policy["actor_id"] <= 0:
        raise ValidationError("COLLECTION_ACTOR_REQUIRED")
    if resource == "video_metrics":
        page_size = policy.get("page_size", 10)
        if type(page_size) is not int or not 1 <= page_size <= 50:
            raise ValidationError("COLLECTION_PAGE_SIZE_INVALID")
        days = policy.get("recent_days", 1)
        if type(days) is not int or not 1 <= days <= 2:
            raise ValidationError("COLLECTION_DAY_LIMIT")
        units = [(today - timedelta(days=i)).isoformat() for i in range(days, 0, -1)]
    elif resource == "creator_profile":
        if "market_rotation" in policy:
            return {"actor_id": policy["actor_id"], "resource": resource, "units": [],
                    "rotation": _rotation_policy(policy)}
        ids = policy.get("influencer_ids")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 100
                or any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids)):
            raise ValidationError("COLLECTION_EXPLICIT_IDENTITIES_REQUIRED")
        units = [str(i) for i in sorted(ids)]
    else:
        raise ValidationError("COLLECTION_RESOURCE_INVALID")
    plan = {"actor_id": policy["actor_id"], "resource": resource, "units": units}
    if resource == "video_metrics":
        plan["page_size"] = page_size
    return plan


class TikTokCollectionAdapter(ProductionReadonlyAdapter):
    adapter_name = "tiktok-system-collection"

    def validate_configuration(self, job):
        super().validate_configuration(job)
        from .creator_video_capability import require_collection_capability
        require_collection_capability(self.authorization, "VIDEO" if job.resource_type == "video_metrics" else "CREATOR")
        policy = (job.sync_scope or {}).get("collection")
        store_timezone = ZoneInfo(self.authorization.store.timezone)
        reference = getattr(job, "_video_scheduled_at", None) or timezone.now()
        plan = collection_plan(policy, job.resource_type, reference.astimezone(store_timezone).date())
        history_day = getattr(job, "_history_video_day", None)
        if history_day is not None:
            today = timezone.now().astimezone(store_timezone).date()
            if not today - timedelta(days=30) <= history_day < today:
                raise ValidationError("VIDEO_HISTORY_DAY_OUTSIDE_LAST_30_COMPLETE_DAYS")
            plan["units"] = [history_day.isoformat()]
        elif job.resource_type == "video_metrics" and "recovery_start" in policy:
            from apps.influencers.models import TikTokVideoSyncBatch
            from apps.influencers.tiktok_video_sync import VERSION

            today = timezone.now().astimezone(ZoneInfo(self.authorization.store.timezone)).date()
            first = max(date.fromisoformat(policy["recovery_start"]), today - timedelta(days=30))
            latest = today - timedelta(days=2)
            if first > latest or policy.get("recent_days", 1) != 1:
                raise ValidationError("VIDEO_RECOVERY_WINDOW_INVALID")
            done = set(TikTokVideoSyncBatch.objects.filter(
                tenant_id=job.tenant_id, store_id=self.authorization.store_id,
                api_version=VERSION, status="completed", window_start__gte=first,
                window_start__lte=latest,
            ).values_list("window_start", flat=True))
            candidates = (first + timedelta(days=i) for i in range((latest - first).days + 1))
            # One day per run avoids carrying a day cursor into another run.
            plan["units"] = [next((day for day in candidates if day not in done), latest).isoformat()]
        self.actor = get_user_model().objects.filter(
            pk=plan["actor_id"], tenant_id=job.tenant_id, is_active=True).first()
        if self.actor is None:
            raise ValidationError("COLLECTION_ACTOR_UNAVAILABLE")
        frozen = (getattr(job, "_frozen_sync_scope", None) or {}).get("collection_plan")
        rotation = plan.get("rotation")
        if rotation is not None:
            market = str(self.authorization.region or "").strip().upper()
            if market not in MARKETS or market != str(self.authorization.store.country_code or "").strip().upper():
                raise ValidationError("COLLECTION_ROTATION_MARKET_INVALID")
            allowed = allowed_countries(self.actor, "influencers.view")
            if self.actor.user_type != "internal" or (allowed is not None and market not in allowed):
                raise PermissionDenied("COLLECTION_ROTATION_MARKET_SCOPE_REQUIRED")
            if rotation.get("verified_version"):
                allowed = allowed_countries(self.actor, "influencers.manage")
                if allowed is not None and market not in allowed:
                    raise PermissionDenied("COLLECTION_ROTATION_WRITE_SCOPE_REQUIRED")
            rotation.update(market=market, store_id=self.authorization.store_id)
        if frozen is not None:
            if frozen.get("actor_id") != plan["actor_id"] or frozen.get("resource") != job.resource_type:
                raise ValidationError("COLLECTION_SOURCE_CHANGED")
            frozen_rotation = frozen.get("rotation")
            frozen_policy = {k: v for k, v in frozen_rotation.items() if k != "origin"} if frozen_rotation else None
            if rotation != frozen_policy:
                raise ValidationError("COLLECTION_SOURCE_CHANGED")
            plan = frozen
        elif rotation is not None:
            cursor, _ = _rotation_cursor(job, rotation)
            origin = _rotation_position(cursor)
            priority, regular = _rotation_batch(job, rotation, origin)
            rotation["origin"] = origin
            plan["units"] = [str(pk) for pk in priority + regular]
            if priority:
                plan["priority_count"] = len(priority)
        self.scope["collection_plan"] = plan
        if job.resource_type == "creator_profile" and not plan.get("rotation"):
            # Initial migration only refreshes identities already evidenced for this store.
            ids = {int(i) for i in plan["units"]}
            evidenced = set(TikTokCreatorProfileSnapshot.objects.filter(
                tenant_id=job.tenant_id, store_id=self.authorization.store_id,
                influencer_id__in=ids).values_list("influencer_id", flat=True))
            if evidenced != ids:
                raise ValidationError("COLLECTION_STORE_EVIDENCE_REQUIRED")

    def _receipt(self, job, key, result, *, rotation=None, previous=None, unit=None):
        run = self._require_run()
        with transaction.atomic():
            locked = SyncJob.objects.select_for_update().get(pk=job.pk, tenant_id=job.tenant_id)
            if (not locked.is_enabled or locked.status != "running" or locked.lock_token != run.run_id
                    or not locked.lock_expires_at or locked.lock_expires_at <= timezone.now()):
                raise ValidationError("COLLECTION_LEASE_LOST")
            receipt, created = CollectionUnitReceipt.objects.get_or_create(
                sync_run=run, unit_key=key, defaults={"result": result})
            if not created and receipt.result != result:
                raise ValidationError("COLLECTION_RECEIPT_CONFLICT")
            if created and rotation is not None:
                query, cursor_key = _rotation_cursor(locked, rotation)
                if _rotation_position(query) != previous:
                    raise ValidationError("COLLECTION_ROTATION_STATE_CHANGED")
                SyncCursor.objects.update_or_create(
                    tenant_id=job.tenant_id, sync_job_id=job.pk, cursor_key=cursor_key,
                    defaults={"cursor_value": str(unit)},
                )
            return receipt

    def fetch_page(self, job, cursor_value=None):
        run = self._require_run()
        plan = self.scope["collection_plan"]
        rotation = plan.get("rotation")
        prefix = f"collection:{run.run_id}:"
        if rotation and not plan["units"] and not cursor_value:
            return {"records": [], "next_cursor": ""}
        if not cursor_value:
            index = 0
        else:
            if not isinstance(cursor_value, str) or not cursor_value.startswith(prefix):
                raise ValidationError("COLLECTION_CURSOR_INVALID")
            suffix = cursor_value[len(prefix):]
            if not suffix.isascii() or not suffix.isdecimal() or len(suffix) > 3:
                raise ValidationError("COLLECTION_CURSOR_INVALID")
            index = int(suffix)
        if not 0 <= index < len(plan["units"]):
            raise ValidationError("COLLECTION_CURSOR_INVALID")
        unit = plan["units"][index]
        key = f"{job.resource_type}:{unit}"
        receipt = CollectionUnitReceipt.objects.filter(sync_run=run, unit_key=key).first()
        if receipt is None:
            priority_count = plan.get("priority_count", 0)
            if rotation and index >= priority_count:
                previous = int(plan["units"][index - 1]) if index > priority_count else rotation["origin"]
                query, _ = _rotation_cursor(job, rotation)
                if _rotation_position(query) != previous:
                    raise ValidationError("COLLECTION_ROTATION_STATE_CHANGED")
                callback = lambda result: self._receipt(
                    job, key, result, rotation=rotation, previous=previous, unit=unit,
                )
            else:
                callback = lambda result: self._receipt(job, key, result)
            if job.resource_type == "video_metrics":
                from apps.influencers.tiktok_video_sync import run_day
                run_day(self.actor, self.authorization.store_id, date.fromisoformat(unit),
                        apply=True, refresh=False, commit_receipt=callback,
                        page_size=plan.get("page_size", 10), page_delay_seconds=2)
            else:
                from apps.influencers.tiktok_creator_lookup import lookup_tiktok_creator
                version = rotation.get("verified_version") if rotation else None
                eligible = (not rotation or _rotation_ids(job, rotation, int(unit) - 1, 1) == [int(unit)])
                if (not eligible and not version and job.store_authorization_id):
                    eligible = _rotation_ids(job, rotation, int(unit) - 1, 1, priority_job=job,
                                             missing_id_first=True) == [int(unit)]
                    if not eligible and index < priority_count:
                        eligible = _rotation_ids(job, rotation, int(unit) - 1, 1, priority_job=job,
                                                 refresh_only=True) == [int(unit)]
                if not eligible:
                    result = {"status": "candidate", "reason": "rotation_candidate_no_longer_eligible"}
                else:
                    if version:
                        sleep(2)
                    result = lookup_tiktok_creator(actor=self.actor, influencer_id=int(unit),
                        store_id=self.authorization.store_id, commit_receipt=callback, search_handle=not version,
                        **({"lookup_job_id": job.pk} if rotation and not version else {}),
                        **({"verified_version": version} if version else {}))
                if result.get("status") == "candidate":
                    outcome = {"created": 0, "updated": 0, "skipped": 1,
                               "identity_status": "candidate", "reason": result.get("reason"),
                               "candidate": result.get("candidate", {})}
                    if result.get("reason") == "handle_only_unverified":
                        outcome["candidate_store_id"] = self.authorization.store_id
                    callback(outcome)
            receipt = CollectionUnitReceipt.objects.get(sync_run=run, unit_key=key)
        return {"records": [{"unit_key": key}], "receipt_id": receipt.pk,
                "next_cursor": prefix + str(index + 1) if index + 1 < len(plan["units"]) else ""}

    def normalize_record(self, record):
        return record

    def persist_record(self, job, record):
        return {"action": "skipped", "idempotency_key": record["unit_key"]}

    def after_page_persist(self, job, page, results):
        run = self._require_run()
        receipts = list(CollectionUnitReceipt.objects.filter(sync_run=run).values_list("result", flat=True))
        run.created_count = sum(r.get("created", 0) for r in receipts)
        run.updated_count = sum(r.get("updated", 0) for r in receipts)
        run.skipped_count = sum(r.get("skipped", 0) for r in receipts)
        run.fetched_count = run.created_count + run.updated_count + run.skipped_count
        run.masked_log = {**(run.masked_log or {}), "collection_progress": {
            "completed_units": len(receipts), "total_units": len(self.scope["collection_plan"]["units"]),
            "matched": sum(r.get("identity_status") == "matched" for r in receipts),
            "unverified": sum(r.get("identity_status") not in (None, "matched") for r in receipts),
            "count_unit": "video_daily_metric" if job.resource_type == "video_metrics" else "creator_snapshot",
        }}
        if job.resource_type == "creator_profile":
            from apps.influencers.creator_api_snapshot import FIELDS
            verified = [r.get("creator_api_metrics") or {} for r in receipts if r.get("identity_status") == "matched"]
            run.masked_log["collection_progress"]["api_metric_coverage"] = {
                field: sum(field in item for item in verified) for field in FIELDS
            }
