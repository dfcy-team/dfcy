"""Resolve nickname-only TikTok drafts before the existing nightly video job."""
import hashlib
import time
from collections import Counter
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import write_operation_log
from apps.influencers.models import (
    Influencer, InfluencerPlatformAccount, InfluencerProfile, InfluencerUsernameAlias,
    SampleFulfillment, influencer_has_active_restriction, is_valid_tiktok_username,
    normalize_tiktok_username,
)
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.integrations.net_guard import PlatformHttpClient
from apps.integrations.readonly_clients import TikTokReadonlyClient
from apps.tenants.models import Tenant

OPEN = ("shipped", "delivered", "overdue")


def candidates(tenant_id, number=None):
    qs = SampleFulfillment.objects.filter(
        tenant_id=tenant_id, store__tenant_id=tenant_id, store__status="active",
        store__platform__code__iexact="tiktok", influencer__tenant_id=tenant_id,
        influencer__platform__iexact="tiktok", influencer__is_deleted=False,
        influencer__status="active", influencer__handle="", influencer__code__startswith="draft-",
        shipped_at__isnull=False, is_deleted=False, sample_order_no__regex=r"^[0-9]+$",
    ).exclude(external_product_id="")
    if number:
        return qs.filter(fulfillment_no=number, status__in=(*OPEN, "completed"))
    return qs.filter(status__in=OPEN)


def proof_for(sample):
    auth = MarketplaceStoreAuthorization.objects.select_related("integration_config", "store").get(
        tenant_id=sample.tenant_id, store_id=sample.store_id, platform="tiktok", status="active",
    )
    if "seller.affiliate_collaboration.read" not in (auth.scopes or ()):
        raise ValueError("scope")
    client = TikTokReadonlyClient(auth.integration_config, auth, http_client=PlatformHttpClient(max_retries=0))
    return client._request(
        "/affiliate_seller/202508/sample_applications/search", method="POST",
        query={"shop_cipher": auth.shop_cipher, "page_size": 12},
        body={"order_id": sample.sample_order_no},
    )


def signature(s):
    return (s.version, s.store_id, s.influencer_id, s.sample_order_no, s.external_product_id, s.status)


def verify(sample, payload, apply=False):
    data = payload.get("data") or {}
    rows = data.get("sample_applications") or []
    if payload.get("code") != 0 or data.get("next_page_token"):
        return "incomplete"
    if not rows:
        return "not_found"
    if any(str(r.get("order_id")) != sample.sample_order_no or not r.get("id") for r in rows):
        return "order_conflict"
    # Only use final platform fulfillment as evidence for a permanent account change.
    if any(r.get("status") != "COMPLETED" for r in rows):
        return "not_completed"
    handles = {normalize_tiktok_username((r.get("creator") or {}).get("username")) for r in rows}
    products = {str((r.get("product") or {}).get("id") or "") for r in rows}
    if len(handles) != 1:
        return "creator_conflict"
    handle = handles.pop()
    if not handle or handle.isdecimal() or not is_valid_tiktok_username(handle):
        return "invalid_handle"
    tid = sample.tenant_id
    with transaction.atomic():
        qs = candidates(tid, sample.fulfillment_no)
        profiles = Influencer.objects.filter(tenant_id=tid)
        if apply:
            Tenant.objects.select_for_update().get(pk=tid)
            qs = qs.select_for_update()
            profiles = profiles.select_for_update()
        current = qs.filter(pk=sample.pk).first()
        if not current or signature(current) != signature(sample):
            return "changed"
        creator = profiles.get(pk=current.influencer_id)
        if creator.handle or normalize_tiktok_username(creator.name) != handle:
            return "name_mismatch"
        required = set(current.items.values_list("external_product_id", flat=True))
        if (required | {current.external_product_id}) - {"", None} != products:
            return "product_conflict"
        if SampleFulfillment.objects.filter(
            tenant_id=tid, sample_order_no=current.sample_order_no, is_deleted=False,
        ).exclude(pk=current.pk).exists():
            return "duplicate_order"
        if influencer_has_active_restriction(creator):
            return "restricted"
        if InfluencerProfile.objects.filter(tenant_id=tid, influencer=creator).exclude(
            external_influencer_id="",
        ).exclude(external_influencer_id__isnull=True).exists():
            return "existing_id"
        others = profiles.filter(platform__iexact="tiktok").exclude(pk=creator.pk)
        digest = hashlib.sha256(handle.encode()).hexdigest()
        if others.filter(Q(canonical_handle_digest=digest) | Q(handle__iexact=handle)
                         | Q(name__iexact=handle) | Q(name__iexact="@"+handle)).exists():
            return "duplicate_identity"
        if InfluencerPlatformAccount.objects.filter(tenant_id=tid, platform__iexact="tiktok").filter(
            Q(influencer=creator) | Q(handle__iexact=handle)
        ).exists() or InfluencerUsernameAlias.objects.filter(tenant_id=tid).filter(
            Q(influencer=creator) | Q(username__iexact=handle)
        ).exists():
            return "alias_conflict"
        if not apply:
            return "verified"
        creator.handle = handle
        creator.save(update_fields=["handle", "updated_at"])
        creator.refresh_from_db()
        if creator.handle != handle or creator.canonical_handle_digest != digest:
            raise ValueError("readback")
        write_operation_log(
            tenant=creator.tenant, module="influencers", action="verified_sample_handle",
            object_type="influencer", object_id=creator.pk, before_data={"handle": ""},
            after_data={"handle": handle, "sample": current.fulfillment_no,
                        "application_ids": [str(r["id"]) for r in rows]},
        )
        return "filled"


class Command(BaseCommand):
    help = "Verify blank TikTok sample handles before video reconciliation (dry run by default)."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", type=int, required=True)
        parser.add_argument("--sample")
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true")

    def handle(self, **opts):
        limit = opts["limit"]
        if not 1 <= limit <= 150:
            raise CommandError("limit must be 1..150")
        day = timezone.localdate(timezone=ZoneInfo("Asia/Shanghai")).toordinal()
        grouped = {}
        for s in candidates(opts["tenant"], opts.get("sample")).order_by("pk"):
            grouped.setdefault(s.influencer_id, []).append(s)
        pool = [group[day % len(group)] for group in grouped.values()]
        # Keep the newest records in the rotation even as the pool changes.
        offset = day * limit % max(1, len(pool))
        counts = Counter()
        blocked = set()
        for sample in (pool[offset:] + pool[:offset])[:limit]:
            if sample.store_id in blocked:
                counts["deferred"] += 1
                continue
            try:
                payload = proof_for(sample)
                result = verify(sample, payload, opts["apply"])
            except Exception as exc:
                result = "failure_" + type(exc).__name__
            if result.startswith("failure_") or result == "incomplete":
                blocked.add(sample.store_id)
            counts[result] += 1
            self.stdout.write(f"{sample.fulfillment_no} {result}")
            if len(blocked) >= 3:
                break
            time.sleep(1)
        self.stdout.write(f"profiles={len(pool)} results={dict(counts)}")
        if blocked:
            raise CommandError("Unverified shops deferred; see summary")
