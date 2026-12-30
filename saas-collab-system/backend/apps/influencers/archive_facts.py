"""Enrich an already permission-filtered page, never fetch contacts or order details."""
from django.db.models import Exists, Max, OuterRef

from .models import BdOrderAttributionSnapshot, Influencer, SampleFulfillment, TikTokCreatorProfileSnapshot
from .scopes import filter_queryset, has_all_scope
from .settlement import NO_REFUND_MARKERS, SETTLED


def enrich_archives(user, rows):
    ids = [row["id"] for row in rows]
    if not ids:
        return
    tenant = user.tenant_id
    samples = filter_queryset(user, SampleFulfillment.objects.filter(
        influencer_id__in=ids, is_deleted=False,
    ).exclude(status=SampleFulfillment.Status.CANCELLED), "influencers.fulfillment.view")
    partners = set(samples.order_by().values_list("influencer_id", flat=True).distinct())
    buyers = set()
    if partners:
        visible = filter_queryset(user, samples, "influencers.outreach.view")
        settled = BdOrderAttributionSnapshot.objects.filter(
            tenant_id=tenant, influencer_id=OuterRef("pk"), sample_attribution__tenant_id=tenant,
            sample_attribution__fulfillment_id__in=visible.order_by().values("pk"),
            order_snapshot__tenant_id=tenant, order_snapshot__settlement_status=SETTLED,
            order_snapshot__fully_returned__in=NO_REFUND_MARKERS,
        )
        # Probe the snapshot index once per visible creator, stopping at the first qualifying order.
        flags = Influencer.objects.filter(tenant_id=tenant, pk__in=partners).order_by().values_list(
            "pk", Exists(settled),
        )
        buyers = {pk for pk, has_order in flags if has_order}

    times = {}
    if has_all_scope(user, "influencers.view"):
        snapshots = TikTokCreatorProfileSnapshot.objects.filter(
            tenant_id=tenant, influencer_id__in=ids, identity_status="matched",
        )
        times = dict(snapshots.order_by().values("influencer_id").annotate(
            latest=Max("fetched_at")).values_list("influencer_id", "latest"))
    for row in rows:
        key = row["id"]
        row["has_valid_sample"] = key in partners
        row["has_settled_order"] = key in buyers
        row["account_fetched_at"] = times.get(key)
