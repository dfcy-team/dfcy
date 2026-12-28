"""Prepare an offline runner copy; do not install or change the timer."""
from pathlib import Path
import sys

from combined_candidate import BASE, MODULES, check

ANCHOR = b"        if not apply: return 'create_candidate',None\n"
GUARD = b"        if matches or sample_query.filter(tenant=tenant,sample_order_no=row['order']).exists(): return 'record_exists_now',None"
CROSS_STORE = b"        if sample_query.filter(tenant=tenant,sample_order_no=row['order']).exclude(store=store).exists(): return 'cross_store_order',None"
SKIP = b"        if oid not in known and ids[oid]==1 and oid.isascii() and oid.isdecimal():"
SELECT = b"""        if ((oid not in known or (sale.store_id,oid) in pending_orders)
                and ids[oid]==1 and oid.isascii() and oid.isdecimal()):"""
LOOP = b"    for sale in recent:\n"
PENDING = b"""    pending_orders = set(samples.filter(sample_order_no__in=list(ids), source='manual',
        link_type='DRJL', status='pending', is_deleted=False, outreach_task__isnull=False
        ).values_list('store_id','sample_order_no'))
"""
INSERT = b"""        from apps.influencers.sample_reconcile import reconcile_verified
        candidates = matches or list(sample_query.filter(
            tenant=tenant, store=store, influencer=creator, external_product_id=row['product'],
            is_deleted=False, sample_order_no='', source='manual', link_type='DRJL',
            status='pending').order_by('pk')[:2])
        if candidates:
            bd = candidates[0]
            if (len(candidates) != 1 or not creator.handle or not bd.outreach_task_id
                    or bd.is_deleted or bd.source != 'manual' or bd.link_type != 'DRJL'
                    or bd.influencer_id != creator.pk or bd.external_product_id != row['product']
                    or not bd.sample_sent_at or not row['product']
                    or bd.status != 'pending' or bd.owner_id == owner.pk or bd.shipped_at
                    or not row.get('warehouse_source')):
                return 'ambiguous_sample',None
            lines_bd = list(bd.items.all())
            if lines_bd:
                if (sum(i.quantity for i in lines_bd) != row['quantity']
                        or any(i.warehouse_id not in (None, warehouse.pk) for i in lines_bd)):
                    return 'sample_conflict',None
                if any(i.sku_id or i.requested_sku for i in lines_bd):
                    expected = Counter((s.pk, l['quantity']) for l,s in checked)
                    if Counter((i.sku_id,i.quantity) for i in lines_bd) != expected:
                        return 'sample_conflict',None
            # The live helper locates blank orders by the BD registration day.
            # The warehouse chronology was checked independently against the real sale above.
            result = reconcile_verified(tenant=tenant, store=store, creator=creator,
                product=row['product'], order=row['order'], sent_at=sent_at if matches else bd.sample_sent_at,
                shipped_at=shipped_at,
                warehouse=warehouse, checked=checked, actor=owner, apply=apply)
            if apply and result == 'refreshed_bd' and not SampleFulfillment.objects.filter(
                    tenant=tenant, pk=bd.pk, is_deleted=False, owner_id=bd.owner_id,
                    outreach_task_id=bd.outreach_task_id, sample_order_no=row['order'],
                    status='shipped', shipped_at=shipped_at).exists():
                raise ValueError('BD sample readback failed')
            return result or 'sample_conflict',None
"""


def prepare(source, module, output):
    original = source.read_bytes()
    check(original, BASE, "runner.py")
    check(module.read_bytes(), MODULES["sample_reconcile.py"], "sample_reconcile.py")
    candidate = original
    for old, new in ((GUARD, CROSS_STORE), (LOOP, PENDING + LOOP), (SKIP, SELECT), (ANCHOR, INSERT + ANCHOR)):
        if candidate.count(old) != 1:
            raise ValueError("runner anchor mismatch")
        candidate = candidate.replace(old, new)
    compile(candidate, "runner.py", "exec")
    with output.open("xb") as f:
        f.write(candidate)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
