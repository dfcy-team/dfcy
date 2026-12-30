"""Run beside isolated web/worker candidates. No network, broker or database."""
from pathlib import Path
import sys,ast,types,uuid,json,hashlib,functools,tempfile
from datetime import datetime
from unittest.mock import MagicMock
from types import SimpleNamespace as NS
from contextlib import nullcontext

root=Path(__file__).parent
for role in ['web','worker']:
    obj=types.ModuleType(role)
    obj.__package__=role
    for name in ['summary_jobs','summary_read_query','summary_scopes','summary_service']:
        sys.modules[role+'.'+name]=obj
    sys.modules['apps.tenants.models']=obj
    obj.Tenant=MagicMock()
    obj.transaction=NS(atomic=nullcontext)
    obj.Snapshot=MagicMock()
    obj.require_access=lambda u:None
    obj.check_job_scope=lambda j,u:None
    obj.current_dataset=lambda j:True
    obj.seed_for=lambda u:None
    obj.source_contract=lambda:'posted-v1'
    obj.settings_version=lambda tenant:[1,2]
    obj.accounting_scope=lambda user,scope:(scope,[1,2])
    obj.unpack_values=lambda v:v
    obj.query_accounting_state=lambda u,v:NS(values={'html2-profit-closed-periods-v1':json.dumps({
        '2026-10':{'adjustmentMonth':'2026-11','rows':[]}})})
    obj.query_scope=lambda user,filters:{'from':filters['month']+'-01','to':filters['month']+'-30','stores':[8,9]}
    obj.QUEUE_META='meta'
    obj.__dict__.update(dict(uuid=uuid,json=json,datetime=datetime,ValidationError=ValueError,Path=Path,hashlib=hashlib,lru_cache=functools.lru_cache,_PUBLISHED_READ_BASELINES={}))
    for file in ['summary_schedule.py','summary_jobs.py']:
        tree=ast.parse((root/role/file).read_text(encoding='utf8'))
        tree.body=[f for f in tree.body if isinstance(f,ast.FunctionDef) and f.name in {
            'request_changed_months','request_build','publish','rules_fingerprint'}]
        exec(compile(tree,file,'exec'),obj.__dict__)
    user=NS(pk=1,tenant_id=1,tenant=1)
    store=NS(pk=1,active_job='previous',pending_job=None,save=lambda **kw:None)
    obj.register_scope=lambda u,s:store
    obj.Snapshot.objects.select_for_update().select_related().defer().get.return_value=store
    obj.Snapshot.objects.select_for_update().get.return_value=store
    obj.Snapshot.objects.filter().values_list().iterator.side_effect=lambda **kw:iter([
        ({'stores':[8]},None,'2026-11'),({'stores':[9]},'2026-11',None),
        ({'stores':[8,9]},None,'2026-11'),({'stores':[8,10]},None,'2026-11')])
    jobs=[]
    def create(seed,user,payload):
        job=NS(pk=len(jobs)+1,request=payload,status='running',tenant_id=1,actor_id=1)
        jobs.append(job)
        return job
    obj.request_calculation=create
    build=obj.request_build
    calls=[]
    def record(user,scope,**kw):
        calls.append((scope['from'][:7],tuple(scope['stores'])))
        return NS(pk=len(calls))
    obj.request_build=record
    event={'month':'2026-12','original_months':['2026-10'],'stores':[8],'isolated':True,'kind':'refund'}
    result=obj.request_changed_months(user,[event,event],revision=10)
    assert result['closed']==['2026-10'] and calls==[('2026-11',(8,)),('2026-11',(8,9)),('2026-12',(8,))]
    for kind in ('cost','exchange','ads','adjustment'):
        calls.clear()
        obj.request_changed_months(user,[dict(event,kind=kind)],revision=11)
        assert calls==[('2026-11',(8,)),('2026-11',(8,9)),('2026-11',(9,)),('2026-12',(8,9))]
    calls.clear()
    obj.request_changed_months(user,[dict(event,stores=[10])],revision=12)
    assert not calls
    obj.request_build=build
    def request(rev):
        return build(user,{'from':'2026-11-01','to':'2026-11-30','stores':[8,9]},source_revision=rev,expected_settings=[1,2])
    older=request(10)
    assert request(10) is older
    newer=request(11)
    assert newer is not older and request(10) is newer
    store.pending_job_id=newer.pk
    try:obj.publish(older,{},[],None)
    except ValueError:pass
    else:raise AssertionError('superseded publication')
    assert store.active_job=='previous'
    newer.status='failed'
    retry=request(11)
    assert retry is not newer and store.active_job=='previous'
    store.pending_job_id=retry.pk
    obj.publish(retry,{},[],None)
    retry.status='ready'
    assert store.active_job is retry and request(11) is retry
    with tempfile.TemporaryDirectory() as temp:
        tmp=Path(temp)
        archive=tmp/'published_read_baseline/finance186'
        archive.mkdir(parents=True)
        files=['summary_schedule.py']+(['summary_read_query.py','summary_order_ledger.cjs'] if role=='worker' else [])
        stamp=tuple((str(tmp/name),) for name in files)
        h=hashlib.sha256()
        for name in files:
            (tmp/name).write_bytes((root/role/name).read_bytes())
            data=(root/('previous-'+role)/name).read_bytes()
            (archive/name).write_bytes(data)
            h.update(data)
        assert obj.rules_fingerprint(stamp)==h.hexdigest()
        (archive/files[0]).write_bytes(b'changed')
        obj.rules_fingerprint.cache_clear()
        try:obj.rules_fingerprint(stamp)
        except ValueError:pass
        else:raise AssertionError('bad baseline')
    print(role,'verified closed months, refund, costs, ads, rates, permission shrink, duplicate, supersession, retry, digest')
