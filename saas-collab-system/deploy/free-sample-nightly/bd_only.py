"""Prepare an offline runner copy; do not install or change the timer."""
import hashlib
from pathlib import Path
import sys

from combined_candidate import BASE, MODULES, check

BD_831 = "4c3bac055a793c6bc8d2cebc05958f67c201b9ac3b8b9891ed652e8e6ed4a44a"

ANCHOR = b"        if not apply: return 'create_candidate',None\n"
CREATE = b"@transaction.atomic\ndef create_verified(row, apply):"
FILL = b'            blank_items = all("item_id" in r for r in expected["items"])'
SYNC = b'                attribution.sync_sample_sku_snapshot(tenant=tenant,fulfillment=saved)\n'
PROTECT = b"""def bd_facts(sample):
    from apps.influencers.models import BdSampleAttributionSnapshot, VideoResult
    snapshot = BdSampleAttributionSnapshot.objects.select_for_update().get(
        tenant_id=sample.tenant_id, fulfillment_id=sample.pk, owner_id=sample.owner_id,
        influencer_id=sample.influencer_id, store_id=sample.store_id)
    videos = tuple(VideoResult.objects.select_for_update().filter(
        tenant_id=sample.tenant_id, sample_fulfillment_id=sample.pk
    ).order_by('pk').values_list('pk', 'outreach_task_id'))
    return (sample.owner_id, sample.outreach_task_id, sample.outreach_target_id,
            sample.sample_sent_at, sample.video_deadline_at, sample.finalized_at,
            sample.source, sample.link_type, sample.type_no, sample.external_product_id,
            snapshot.pk, videos)


def verify_bd(sample, facts, order, status, shipped):
    sample.refresh_from_db()
    if (sample.is_deleted or sample.status != status or sample.shipped_at != shipped
            or sample.sample_order_no != order or bd_facts(sample) != facts
            or SampleFulfillment.objects.filter(tenant_id=sample.tenant_id, store_id=sample.store_id,
                sample_order_no=order, is_deleted=False).count() != 1):
        raise ValueError('BD fulfillment or attribution changed')


"""
BEFORE_FILL = b"""            guard = None
            if sample.source == 'manual' and sample.link_type == 'DRJL':
                guard = (bd_facts(sample), sample.sample_order_no, sample.status, sample.shipped_at)
"""
AFTER_FILL = b"""            if guard is not None:
                verify_bd(sample, *guard)
"""
GUARD = b"        if matches or sample_query.filter(tenant=tenant,sample_order_no=row['order']).exists(): return 'record_exists_now',None"
CROSS_STORE = b"        if sample_query.filter(tenant=tenant,sample_order_no=row['order']).exclude(store=store).exists(): return 'cross_store_order',None"
SKIP = b"        if oid not in known and ids[oid]==1 and oid.isascii() and oid.isdecimal():"
SELECT = b"""        if ((oid not in known or (sale.store_id,oid) in pending_orders)
                and ids[oid]==1 and oid.isascii() and oid.isdecimal()):"""
LOOP = b"    for sale in recent:\n"
PENDING_831 = b"""    pending_orders = set(samples.filter(sample_order_no__in=list(ids), source='manual',
        link_type='DRJL', status='pending', is_deleted=False, outreach_task__isnull=False
        ).values_list('store_id','sample_order_no'))
"""
PENDING = PENDING_831 + b"""    from django.db.models import Q as BDQuery
    # Manual entry of the order number marks a sample shipped before SKU enrichment.
    pending_orders.update(samples.filter(
        BDQuery(items__sku__isnull=True) | BDQuery(items__warehouse__isnull=True),
        sample_order_no__in=list(ids), source='manual', link_type='DRJL', status='shipped',
        shipped_at__isnull=False, is_deleted=False, outreach_task__isnull=False,
        bd_attribution_snapshot__isnull=False, bd_attribution_snapshot__order_attribution_snapshots__isnull=True,
        bd_video_attributions__isnull=True,
    ).values_list('store_id','sample_order_no'))
"""
INSERT = b"""        from apps.influencers.sample_reconcile import reconcile_verified
        candidates = matches or list(sample_query.filter(
            tenant=tenant, store=store, influencer=creator, external_product_id=row['product'],
            is_deleted=False, sample_order_no='', source='manual', link_type='DRJL',
            status__in=['pending','shipped','delivered','completed','published','live_creator','overdue']
        ).order_by('pk')[:2])
        if candidates:
            bd = candidates[0]
            pending = bd.status == 'pending' and not bd.shipped_at
            shipped = (matches and bd.status == 'shipped' and bd.shipped_at
                       and bd.sample_order_no == row['order'] and bd.store_id == store.pk)
            if (len(candidates) != 1 or not creator.handle or not bd.outreach_task_id
                    or bd.is_deleted or bd.source != 'manual' or bd.link_type != 'DRJL'
                    or bd.influencer_id != creator.pk or bd.external_product_id != row['product']
                    or not bd.sample_sent_at or not row['product']
                    or not (pending or shipped) or bd.owner_id == owner.pk
                    or not row.get('warehouse_source')):
                return 'ambiguous_sample',None
            lines_bd = list(bd.items.all())
            if shipped and lines_bd and all(i.sku_id and i.warehouse_id for i in lines_bd):
                return 'bd_unchanged',None
            if lines_bd:
                if (sum(i.quantity for i in lines_bd) != row['quantity']
                        or any(i.warehouse_id not in (None, warehouse.pk) for i in lines_bd)):
                    return 'sample_conflict',None
                if any(i.sku_id or i.requested_sku for i in lines_bd):
                    # A mixed order can contain both linked and typed SKUs. Resolve
                    # text only against this exact order, never by a global code.
                    outbound = {}
                    for line, sku in checked:
                        outbound.setdefault(line['sku'].strip().casefold(), set()).add(sku.pk)
                    resolved = Counter()
                    for item in lines_bd:
                        sku_id = item.sku_id
                        if not sku_id:
                            code = (item.requested_sku or '').strip().casefold()
                            if not matches or not code or len(outbound.get(code, ())) != 1:
                                return 'sample_conflict',None
                            sku_id = next(iter(outbound[code]))
                        resolved[(sku_id, item.quantity)] += 1
                    if resolved != Counter((s.pk, l['quantity']) for l,s in checked):
                        return 'sample_conflict',None
            # The live helper locates blank orders by the BD registration day.
            # The warehouse chronology was checked independently against the real sale above.
            facts = bd_facts(bd) if apply else None
            if apply and bd.video_deadline_at is None:
                from apps.influencers.sample_reconcile import _bd_deadline
                facts = facts[:4] + (_bd_deadline(bd),) + facts[5:]
            result = reconcile_verified(tenant=tenant, store=store, creator=creator,
                product=row['product'], order=row['order'], sent_at=sent_at if matches else bd.sample_sent_at,
                shipped_at=shipped_at,
                warehouse=warehouse, checked=checked, actor=owner, apply=apply)
            if apply and result == 'refreshed_bd':
                verify_bd(bd, facts, row['order'], 'shipped', shipped_at)
            return result or 'sample_conflict',None
"""


def prepare(source, module, output):
    original = source.read_bytes()
    check(module.read_bytes(), MODULES["sample_reconcile.py"], "sample_reconcile.py")
    if hashlib.sha256(original).hexdigest() == BD_831:
        # Only the two known #831 blocks are replaced.
        if original.count(PENDING_831) != 1:
            raise ValueError("BD order selection anchor mismatch")
        begin = original.index(INSERT.splitlines(keepends=True)[0])
        end = original.index(ANCHOR, begin)
        candidate = original[:begin] + INSERT + original[end:]
        candidate = candidate.replace(PENDING_831, PENDING, 1)
    else:
        check(original, BASE, "runner.py")
        candidate = original
        for old, new in ((CREATE, PROTECT + CREATE), (FILL, BEFORE_FILL + FILL), (SYNC, SYNC + AFTER_FILL),
                         (GUARD, CROSS_STORE), (LOOP, PENDING + LOOP), (SKIP, SELECT), (ANCHOR, INSERT + ANCHOR)):
            if candidate.count(old) != 1:
                raise ValueError("runner anchor mismatch")
            candidate = candidate.replace(old, new)
    compile(candidate, "runner.py", "exec")
    with output.open("xb") as f:
        f.write(candidate)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
