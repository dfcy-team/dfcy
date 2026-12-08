"""Background-published transit summary. GET never recomputes capital."""
import hashlib
import json
from django.utils import timezone
DIMENSIONS = ('site_code','country','country_id','warehouse_id','warehouse_ids','category_id','sku_id','include_virtual','search')
def summary_key(actor, params):
    # Preserve caller identity: sharing tenant-wide cache would widen scoped reads.
    spec = {key: str(params.get(key, '')) for key in DIMENSIONS}
    spec['tenant_id'] = actor.tenant_id
    spec['actor_id'] = actor.pk
    return 'inventory-capital-transit-v1:' + hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()
def publish_transit_summary(actor, params, cache):
    from .inventory_capital_metrics import transit_for
    transit = transit_for(actor, params)
    payload = {'transit': transit, 'updated_at': timezone.now().isoformat(), 'status':'ready'}
    cache.set(summary_key(actor, params), payload, timeout=86400)
    return payload
def read_transit_summary(actor, params, cache):
    return cache.get(summary_key(actor, params)) or {'status':'pending','transit':None,'updated_at':None}

def estimated_age_from_report(actor, params, allowed_pairs, current_quantities=None):
    """Reuse existing FIFO report cache; permission pairs must come from core scope."""
    from .inventory_age_cache_reading import _get_report_cache, _report_key
    payload = _get_report_cache().get(_report_key(actor.tenant_id, int(params.get('days') or 30), actor))
    if not payload:
        return {'status':'pending','basis':'FIFO估算','is_batch_age':False,'reason':'report_cache_pending'}
    buckets = dict.fromkeys(('0_30','31_60','61_90','91_150','151_plus'),0)
    unknown = matched = positions = invalid = 0
    seen = set(); mismatched = set(); quantity_unknown = set()
    for row in payload.get('rows', []):
        if (row.get('warehouse_id'),row.get('sku_id')) not in allowed_pairs:
            continue
        site = params.get('site_code') or params.get('country')
        if site and row.get('country_code','').casefold() != str(site).casefold():
            continue
        if params.get('warehouse_id') and row.get('warehouse_id') != int(params['warehouse_id']):
            continue
        pair = (row.get('warehouse_id'),row.get('sku_id'))
        if pair in seen: continue
        seen.add(pair)
        current = (current_quantities or {}).get(pair)
        if current is None or row.get('on_hand') is None:
            quantity_unknown.add(pair)
        elif str(current) != str(row['on_hand']):
            from decimal import Decimal
            if Decimal(str(current)) != Decimal(str(row['on_hand'])): mismatched.add(pair)
        positions += 1
        age = row.get('age') or {}
        if age.get('unknown_units') is None: quantity_unknown.add(pair)
        unknown += age.get('unknown_units') or 0
        for batch in age.get('batches',[]):
            days,qty = batch.get('age_days'),batch.get('remaining_units')
            if days is None or qty is None or days < 0 or qty < 0:
                invalid += 1
                continue
            key = '0_30' if days<=30 else '31_60' if days<=60 else '61_90' if days<=90 else '91_150' if days<=150 else '151_plus'
            buckets[key] += qty
            matched += qty
    missing = set(allowed_pairs)-seen
    complete = not (missing or mismatched or quantity_unknown or invalid or unknown)
    return {'status':'estimated' if matched and complete else 'partial' if matched else 'unknown',
        'basis':'既有库龄报表FIFO估算；非真实批次追踪','is_batch_age':False,
        'buckets':buckets if matched else None,'unknown_units':unknown if not quantity_unknown else None,'matched_units':matched if seen else None,
        'time_basis':'report_as_of','coverage':{'expected_pairs':len(allowed_pairs),'matched_pairs':len(seen),'missing_pairs':len(missing),'quantity_mismatch_pairs':len(mismatched),'quantity_unknown_pairs':len(quantity_unknown),'invalid_batches':invalid,'current_quantity_reconciled':bool(matched and complete)},
        'position_count':positions,'updated_at':payload.get('as_of'),'data_as_of':payload.get('data_as_of'),
        'source':'inventory_age_turnover_report_cache'}
