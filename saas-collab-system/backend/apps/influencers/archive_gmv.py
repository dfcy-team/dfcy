"""Read only the local order ledger. No platform calls and no writes to creator profiles."""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Case, F, Q, When
from django.utils import timezone

from apps.commerce.models import RefundReturnItem

from .attribution import _RateResolver, _local_date, _quantized
from .models import (
    AffiliateImportState, AffiliateOrderRevision, AffiliateOrderSnapshot, ArchiveGmvSnapshot,
    Influencer, identity_digest, normalize_tiktok_username,
)
from .scopes import has_all_scope
from .settlement import INELIGIBLE, NO_REFUND_MARKERS, REFUND_MARKERS, SETTLED, TO_SETTLE, refund_marker

BEIJING = ZoneInfo("Asia/Shanghai")
SOURCE = "archive_gmv_v1"
BATCH = 200


def can_read_gmv(user):
    return all(has_all_scope(user, code) for code in (
        "influencers.view", "influencers.outreach.view", "influencers.fulfillment.view",
    ))


def with_archive_gmv(queryset):
    # A renamed handle must never inherit the previous account's cached sales.
    return queryset.annotate(
        _net_gmv=Case(When(
            platform__iexact="tiktok", archive_gmv__handle_digest=F("canonical_handle_digest"),
            then=F("archive_gmv__amount_cny"),
        )),
        _net_orders=F("archive_gmv__order_count"),
        _gmv_updated=F("archive_gmv__updated_at"),
    )


def _refunds(tenant):
    # Only terminal refunds tied to the exact sale line, store, SKU and currency.
    items = RefundReturnItem.objects.filter(
        refund_return__tenant=tenant, refund_return__normalized_status__in=("completed", "refund_success"),
        sales_order_item__sales_order__tenant=tenant,
        sales_order_item__sales_order_id=F("refund_return__sales_order_id"),
        sales_order_item__sales_order__store_id=F("refund_return__store_id"),
        sales_order_item__sales_order__platform_id=F("refund_return__platform_id"),
        sales_order_item__currency=F("currency"), refund_return__currency=F("currency"),
        refund_amount__gt=0,
    ).exclude(sales_order_item__platform_variant_id="").order_by().values_list(
        "refund_return__store_id", "sales_order_item__sales_order__external_order_id",
        "sales_order_item__platform_variant_id", "currency", "refund_amount",
        "refund_return__external_refund_id", "refund_return__external_return_id",
        "sales_order_item_id", "external_return_item_id",
    )
    amounts, seen = defaultdict(Decimal), set()
    for store, order, sku, currency, amount, refund, case, line, item in items.iterator():
        key = (store, order, sku, currency)
        event = (key, refund or case, line, item)
        if event not in seen:
            amounts[key] += amount
            seen.add(event)
    return amounts


def _totals(lines, refunds, rates):
    orders, total, known = set(), Decimal(0), False
    for row in lines:
        store, order, sku, currency, base, settlement, returned, status, when = row
        marker = refund_marker(returned)
        if (status.upper() in {"CANCELLED", "CANCELED", "UNPAID"} or marker in REFUND_MARKERS
                or settlement == INELIGIBLE):
            known = known or settlement is not None
            continue
        if settlement not in (SETTLED, TO_SETTLE) or marker not in NO_REFUND_MARKERS:
            continue
        if base is None or base < 0:
            return None
        known = True
        net = max(Decimal(0), base - refunds.get((store, order, sku, currency), 0))
        if net:
            amount, _ = rates.convert(net, currency, "CNY", _local_date(when))
            if amount is None:
                return None
            total += amount
            orders.add((store, order))
    return (_quantized(total), len(orders)) if known else (None, 0)


def _changed_handles(tenant, orders, since, daily):
    changed = set(orders.filter(updated_at__gte=since).values_list("creator_username_normalized", flat=True))
    if daily:
        changed.update(orders.filter(data_time__gte=daily).values_list("creator_username_normalized", flat=True))
    # If the associated creator changed, both sides of the correction need a rebuild.
    changed.update(AffiliateOrderRevision.objects.filter(
        tenant=tenant, changed_at__gte=since,
    ).order_by().values_list("before_values__creator_username_normalized", flat=True))
    changed.update(Influencer.objects.filter(
        tenant=tenant, updated_at__gte=since, platform__iexact="tiktok",
    ).order_by().values_list("handle", flat=True))
    changed_refunds = RefundReturnItem.objects.filter(
        Q(updated_at__gte=since) | Q(refund_return__updated_at__gte=since),
        refund_return__tenant=tenant, sales_order_item__sales_order__tenant=tenant,
    ).order_by().values_list("sales_order_item__sales_order__external_order_id", flat=True)
    ids = set(changed_refunds)
    if ids:
        changed.update(orders.filter(order_id__in=ids).values_list("creator_username_normalized", flat=True))
    return {normalize_tiktok_username(name) for name in changed if name}


def _rebuild(tenant, orders, handles, dry_run):
    creators = Influencer.objects.filter(
        tenant=tenant, is_deleted=False, platform__iexact="tiktok",
    ).exclude(handle="").order_by().values_list("pk", "handle", "canonical_handle_digest")
    owners = defaultdict(list)
    for pk, name, digest in creators.iterator():
        key = normalize_tiktok_username(name)
        if key and (handles is None or key in handles):
            owners[key].append((pk, digest))
    stats = dict(candidates=len(owners), changed=0, incomplete=0, ambiguous=0, positive=0)
    if not owners:
        return stats
    refunds, rates = _refunds(tenant), _RateResolver(tenant)
    names = sorted(owners)
    for offset in range(0, len(names), BATCH):
        batch = names[offset:offset+BATCH]
        usernames = batch + ["@" + name for name in batch]
        facts = orders.filter(creator_username_normalized__in=usernames).values_list(
            "creator_username_normalized", "store_id", "order_id", "sku_id", "currency",
            "estimated_commission_base", "settlement_status", "fully_returned", "order_status",
            "data_time", "updated_at", "pk",
        )
        current = defaultdict(dict)
        for name, *row, updated, pk in facts.iterator():
            handle = normalize_tiktok_username(name)
            store, order, sku = row[:3]
            if not store or not order or not sku or handle not in owners:
                continue
            # Source replays of the same SKU are revisions, not additional sales.
            identity = store, order, sku
            rank = (row[5] is not None, updated, pk)
            if identity not in current[handle] or rank > current[handle][identity][0]:
                current[handle][identity] = rank, row
        existing = ArchiveGmvSnapshot.objects.filter(
            influencer__tenant=tenant, influencer_id__in=[pk for name in batch for pk, _ in owners[name]],
        ).in_bulk()
        writes = []
        for name in batch:
            matches = owners[name]
            result = (None, 0)
            if len(matches) != 1 or matches[0][1] != identity_digest(name):
                stats["ambiguous"] += 1
            else:
                result = _totals((row for _, row in current[name].values()), refunds, rates)
            if result is None:
                stats["incomplete"] += 1
                continue
            amount, count = result
            stats["positive"] += int(bool(amount))
            for pk, digest in matches:
                previous = existing.get(pk)
                if previous is None and amount is None:
                    continue
                if previous and (previous.handle_digest, previous.amount_cny, previous.order_count) == (
                    digest, amount, count,
                ):
                    continue
                writes.append(ArchiveGmvSnapshot(
                    influencer_id=pk, handle_digest=digest or "", amount_cny=amount, order_count=count,
                ))
        stats["changed"] += len(writes)
        if writes and not dry_run:
            ArchiveGmvSnapshot.objects.bulk_create(
                writes, update_conflicts=True,
                update_fields=["handle_digest", "amount_cny", "order_count", "updated_at"],
                **_upsert_target(),
            )
    return stats


def _upsert_target():
    from django.db import connection

    return {"unique_fields": ["influencer"]} if connection.features.supports_update_conflicts_with_target else {}


def refresh_archive_gmv(tenant, *, dry_run=True, full=False, now=None):
    now = now or timezone.now()
    local = now.astimezone(BEIJING)
    cutoff = datetime.combine(local.date(), time(6, 30), tzinfo=BEIJING)
    orders = AffiliateOrderSnapshot.objects.filter(tenant=tenant, store__tenant=tenant).order_by()
    with transaction.atomic():
        states = AffiliateImportState.objects.filter(tenant=tenant, source=SOURCE)
        if dry_run:
            state = states.first() or AffiliateImportState(tenant=tenant, source=SOURCE)
        else:
            state, _ = states.select_for_update(nowait=True).get_or_create(tenant=tenant, source=SOURCE)
        last = state.last_data_time
        if last and last > now:
            raise ValueError("Archive GMV checkpoint ahead of clock")
        if local < cutoff:
            cutoff -= timedelta(days=1)
        daily = not last or last < cutoff
        monthly = state.cursor != cutoff.strftime("%Y-%m")
        full = full or not last or monthly
        handles = None if full else _changed_handles(
            tenant, orders, last - timedelta(minutes=15), cutoff - timedelta(days=30) if daily else None,
        )
        stats = _rebuild(tenant, orders, handles, dry_run)
        if not dry_run:
            state.last_data_time = now
            state.last_row_count = stats["changed"]
            state.last_rejected_count = stats["incomplete"] + stats["ambiguous"]
            if full:
                state.cursor = cutoff.strftime("%Y-%m")
            state.save(update_fields=["last_data_time", "cursor", "last_row_count", "last_rejected_count", "updated_at"])
        return dict(stats, mode="full" if full else "rolling" if daily else "delta", dry_run=dry_run)
