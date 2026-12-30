import json
from pathlib import Path
from collections import Counter
from datetime import datetime
from unittest.mock import patch
import pytest
from django.db import connection
from apps.sales_management import aftersales as a, aftersales_api as api, tasks
from tests.test_order_aftersales import case_data


@pytest.mark.django_db
def test_replay(case_data):
    assert connection.vendor == 'sqlite' and 'memory' in str(connection.settings_dict['NAME'])
    user, wh, order, original = case_data
    from tests.test_sales_management import create_run
    run=create_run(user.tenant,'refund_return','replay')
    import os
    rows=json.loads(Path(os.environ['R19_REPLAY_FILE']).read_text(encoding='utf8'))
    assert len(rows)==681
    now=datetime.fromisoformat('2026-12-22T05:57:14+00:00')
    dt=lambda v:datetime.fromisoformat(v) if v else None
    counts=Counter()
    stored={}
    conflicts=[]
    with patch.object(a.timezone,'now',return_value=now):
        for i,(s,lookup,start,due,timed,refund,q,mismatch,checked) in enumerate(rows):
            name='sample-'+str(i)
            rf=None
            if refund:
                rf=a.RefundReturn(tenant=user.tenant,store=order.store,platform=order.platform,
                    source_run=run,raw_status="test",payload_hash="a"*64,external_return_id=name,case_type=refund[1],
                    normalized_status=refund[0],requested_at_utc=now,updated_at_utc=now,currency='USD')
                a.RefundReturn.objects.bulk_create([rf])
            x=a.AftersalesCase.objects.create(tenant=user.tenant,store=order.store,warehouse=wh,
                source_key=name,tracking_no=name,order=order,refund=rf,requires_return=True,return_status=s,
                lookup_state=lookup,pending_since=dt(start),due_at=dt(due),timed_out_at=dt(timed),
                expected_skus={str(j):n for j,(n,r) in enumerate(q)},last_checked_at=dt(checked))
            for j,(n,r) in enumerate(q):
                if r:
                    rec=a.WarehouseReturnReceipt.objects.create(tenant=user.tenant,warehouse=wh,return_no=name+'-'+str(j),received_at=now)
                    line=a.WarehouseReturnLine.objects.create(receipt=rec,sku=str(j),received_quantity=r)
                    a.ReturnAllocation.objects.create(case=x,line=line,case_sku=str(j),quantity=r)
            a.refresh_case(x,now=now)
            assert api.case_data(x)['return_status']==x.return_status
            assert not timed or x.timed_out_at==dt(timed)
            if refund:
                assert x.due_at==dt(due)
                if s!='received':
                    assert x.return_status=='review'
                    assert not api.case_data(x)['can_review_timeout']
            elif start:assert x.due_at==a.calendar_deadline(dt(start))
            if mismatch:conflicts.append((x.pk,name,mismatch))
            counts[s,x.return_status]+=1
            stored[x.pk]=(x.return_status,x.version,x.timed_out_at,x.due_at)
        print('refresh',counts)
        tasks.dispatch_aftersales_sync.run()
        for x in a.AftersalesCase.objects.filter(pk__in=stored).select_related('refund'):
            a.refresh_case(x,now=now)
            assert stored[x.pk]==(x.return_status,x.version,x.timed_out_at,x.due_at)
        print('rebased',a.OperationLog.objects.filter(action='return_deadline_rebased').count())
        assert sum(counts.values())==681 and counts['failed','review']==585 and counts['received','received']==7
        assert not any(after=='failed' for before,after in counts)
        for pk,name,lines in conflicts:
            rec=a.WarehouseReturnReceipt.objects.create(tenant=user.tenant,warehouse=wh,return_no=name,tracking_no=name,received_at=now)
            for idx,quantity in enumerate(lines):
                a.WarehouseReturnLine.objects.create(receipt=rec,sku='unmapped-'+str(idx),received_quantity=quantity)
            with patch.object(a,'resolve_inventory_sku',return_value=(None,None)):
                a.auto_allocate(user,rec)
            a.record_lookup(pk,'matched')
            assert a.AftersalesCase.objects.filter(pk=pk,lookup_state='conflict',return_status='review').exists()
        print('with conflict',Counter(a.AftersalesCase.objects.filter(pk__in=stored).values_list('return_status',flat=True)))
        assert len(conflicts)==2
        assert a.OperationLog.objects.filter(action='return_deadline_rebased').count()==1
        assert Counter(a.AftersalesCase.objects.filter(pk__in=stored).values_list('return_status',flat=True))=={'review':674,'received':7}
