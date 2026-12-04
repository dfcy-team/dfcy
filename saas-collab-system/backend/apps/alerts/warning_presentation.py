"""Shared snapshot presentation; summaries are computed once by the worker."""
from decimal import Decimal, InvalidOperation

def metric(value):
    if value is None or isinstance(value, bool): return None
    try:
        result=Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError): return None

FLAGS=('forecast_stockout','key_variant_shortage','supply_risk','excess_stock','new_product')

def warning_priority(item, warning_type='all'):
    """Stable priority from persisted summary fields; absent metrics sort last."""
    flags=set(item.get('warnings') or [])
    date=item.get('first_shortage_date')
    shortage=metric(item.get('maximum_shortage_quantity'))
    gap_rank=(0,-shortage) if shortage is not None else (1,0)
    key_count=metric(item.get('key_variant_shortage_count'))
    key_rank=(0,-key_count) if key_count is not None else (1,0)
    excess=metric(item.get('available_stock_total'))
    excess_rank=(0,-excess) if excess is not None else (1,0)
    sku_id=item.get('sku_id') or item.get('spu_id') or 0
    if warning_type == 'forecast_stockout':
        return (0 if date else 1, date or '9999-12-31', gap_rank, sku_id)
    if warning_type == 'key_variant_shortage':
        return (key_rank, 0 if date else 1, date or '9999-12-31', sku_id)
    if warning_type == 'supply_risk':
        return (0 if 'forecast_stockout' in flags else 1, 0 if date else 1,
                date or '9999-12-31', gap_rank, sku_id)
    if warning_type == 'excess_stock':
        return (excess_rank, sku_id)
    if warning_type == 'new_product':
        has_shortage=shortage
        return (0 if has_shortage is not None and has_shortage>0 else 1,
                0 if date else 1, date or '9999-12-31', gap_rank, sku_id)
    return (0 if date else 1, date or '9999-12-31',
            0 if 'key_variant_shortage' in flags else 1, gap_rank, sku_id)

def summarize_spus(items):
    grouped={}
    for item in items:
        p=item['payload'];key=item['spu_id']
        if key is None:continue
        key=str(key);w=p.get('warning') or {}
        if key not in grouped:
            grouped[key]={'spu_id':item['spu_id'],'product_name':p.get('spu_name',p.get('product_name','')),'spu_code':p.get('spu_code',''),'legacy_spu_code':p.get('legacy_spu_code',''),'image_preview_url':p.get('image_preview_url',''),'sku_count':0,'warnings':[],'first_shortage_date':None,'shortage_sku_count':0,'confidence':'complete','incomplete_sku_count':0}
        g=grouped[key];g['sku_count']+=1
        g['incomplete_sku_count']+=w.get('state')=='unavailable'
        for f in FLAGS:
            if item[f] and f not in g['warnings']:g['warnings'].append(f)
        if w.get('confidence')=='reference':g['confidence']='reference'
        if not g['image_preview_url'] and p.get('image_preview_url'):g['image_preview_url']=p['image_preview_url']
        first=w.get('first_shortage_date')
        if first and (not g['first_shortage_date'] or first<g['first_shortage_date']):g['first_shortage_date']=first
        g['shortage_sku_count']+=bool(item['forecast_stockout'])
    return grouped
