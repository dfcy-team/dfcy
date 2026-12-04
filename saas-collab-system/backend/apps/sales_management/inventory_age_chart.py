"""Six disjoint age bands, valued only with confirmed RMB costs."""
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
BUCKETS=[('0_30','0–30天',0,30),('31_60','31–60天',31,60),('61_90','61–90天',61,90),('91_120','91–120天',91,120),('over120','121天以上',121,None),('unknown','库龄未知',None,None)]
def bucket_units(row):
    out={key:0 for key,*_ in BUCKETS};remaining=max(0,row['on_hand'])
    for batch in row['age'].get('batches',[]):
        qty=min(remaining,max(0,batch.get('remaining_units',0)));age=batch.get('age_days');remaining-=qty
        key=next((k for k,_,lo,hi in BUCKETS if lo is not None and age is not None and lo<=age and (hi is None or age<=hi)),'unknown');out[key]+=qty
    out['unknown']+=remaining
    return out

def row_values(row):
    units=bucket_units(row);cost=row.get('stock_cost') or {};amount=cost.get('amount');currency=(cost.get('currency') or '').upper()
    known=amount is not None and currency in {'CNY','RMB','人民币'}
    total=Decimal(str(amount)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP) if known else None
    values={k:None for k in units}
    if known and row['on_hand']>0:
        allocated=Decimal(0);keys=[k for k in units if units[k]]
        for k in keys[:-1]:values[k]=(total*Decimal(units[k])/Decimal(row['on_hand'])).quantize(Decimal('.01'),rounding=ROUND_DOWN);allocated+=values[k]
        if keys:values[keys[-1]]=total-allocated
    return units,values,known,amount is not None and not known

def chart_data(rows):
    result=[{'key':k,'label':label,'units':0,'value_rmb':None,'missing_cost_units':0,'non_rmb_units':0} for k,label,*_ in BUCKETS]
    for row in rows:
        units,values,known,foreign=row_values(row)
        for b in result:
            k=b['key'];b['units']+=units[k]
            if values[k] is not None:b['value_rmb']=(b['value_rmb'] or Decimal(0))+values[k]
            if not known:b['non_rmb_units' if foreign else 'missing_cost_units']+=units[k]
    for b in result:
        if b['value_rmb'] is not None:b['value_rmb']=str(b['value_rmb'])
    return {'buckets':result,'currency':'CNY','missing_cost_units':sum(b['missing_cost_units'] for b in result),'non_rmb_units':sum(b['non_rmb_units'] for b in result)}
