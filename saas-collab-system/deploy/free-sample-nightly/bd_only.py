"""Prepare an offline runner copy; do not install or change the timer."""
from pathlib import Path
import sys

from combined_candidate import BASE, MODULES, check

ANCHOR = b"        if not apply: return 'create_candidate',None\n"
INSERT = b"""        from apps.influencers.sample_reconcile import day_window, reconcile_verified
        candidates = list(sample_query.filter(
            tenant=tenant, store=store, influencer=creator, external_product_id=row['product'],
            is_deleted=False, sample_order_no='', source='manual', link_type='DRJL',
            **day_window(sent_at)).order_by('pk')[:2])
        if candidates:
            bd = candidates[0]
            if (len(candidates) != 1 or not creator.handle or not bd.outreach_task_id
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
            result = reconcile_verified(tenant=tenant, store=store, creator=creator,
                product=row['product'], order=row['order'], sent_at=sent_at, shipped_at=shipped_at,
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
    if original.count(ANCHOR) != 1:
        raise ValueError("runner anchor mismatch")
    candidate = original.replace(ANCHOR, INSERT + ANCHOR)
    compile(candidate, "runner.py", "exec")
    with output.open("xb") as f:
        f.write(candidate)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
