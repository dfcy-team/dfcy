from pathlib import Path
from types import SimpleNamespace as NS,ModuleType
import sys,tempfile,base64,zlib,json,time,subprocess
root=Path(__file__).parent
def module(role):
 m=ModuleType(role)
 m.__package__=role
 s=(root/role/'summary_order_index.py').read_text()
 for key in ['summary_memory','summary_service','summary_schedule']:sys.modules[role+'.'+key]=m
 m.private_root=lambda:Path(folder)
 m.batch_headroom_mb=lambda **kw:200
 m.MemoryBudgetExceeded=MemoryError
 m.source_info=lambda parent:dict(sha256=parent.hash,order_index=True)
 exec(s,m.__dict__)
 return m
with tempfile.TemporaryDirectory() as folder:
 w,b=module('worker'),module('web')
 filters=dict(month='2026-11',period_type='month',_stores=['8','9'])
 spec=dict(scope=dict(stores=[8,9]))
 parent=NS(pk=180,hash='abc',request=dict(filters=filters,_database_query=spec))
 native=(root/'worker/summary_native.cjs').read_text()
 js="const {deflateSync}=require('zlib');"+native[native.index('function packOrderBlocks'):native.index('function catalogSkuRows')]+"""
 const inp=JSON.parse(require('fs').readFileSync(0,'utf8'));
 const rows=Array.from({length:inp.n},(_,i)=>({identity:{order:'',shop:'A',currency:'PHP'},key:inp.view+(i+inp.offset),confirmed_absences:{adjustment:true},values:{sales:'0.13'},profits:{operations:'0.12',finance:'0.11'},summary_partial:false,compositions:{sales:'0.13'}}));
 console.log(JSON.stringify(packOrderBlocks(rows,x=>x,inp,{item_gaps:[]},inp.total,inp.page)));
 """
 import ast
 from datetime import datetime
 source=root/'worker/summary_read_query.py'
 tree=ast.parse(source.read_text())
 tree.body=[f for f in tree.body if isinstance(f,ast.FunctionDef) and f.name in ('_display_index','execute')]
 sys.modules['django.conf']=NS(settings=NS())
 for name in ('summary_native','summary_jobs','summary_order_index'):
  sys.modules['worker.'+name]=w
 for name in ('CalculationBusy','CalculationMemoryLimit','SnapshotMemoryWait','materialization_guard',
              'node_heap_mb','source_worker_budget_mb','calculation_key'):
  setattr(w,name,None)
 w.SimpleNamespace=NS
 w.query_accounting_state=lambda *args:None
 w.accounting_source_scope=lambda scope,state:scope
 w.read_source=lambda user,pk:(parent,dict(file='frozen',sha256=parent.hash,read_at='time'))
 (Path(folder)/'frozen').touch()
 parent.finished_at=datetime.now()
 exec(compile(tree,str(source),'exec'),w.__dict__)
 for view in ['country','store','detail','sku','product_link','order']:
  total=1013
  header=dict(view=view,total=total,rows=[],summary_totals=[],page_size=20)
  offsets=[]
  def read(page,size,dictionary):
   offset=(page-1)*size
   offsets.append(offset)
   if len(offsets)==2:raise MemoryError
   if view in ('country','store','detail'):
    rows=[dict(key=view+str(i),values={'sales':'0.13'},compositions={'sales':'0.13'},confirmed_absences={'adjustment':True}) for i in range(offset,min(total,offset+size))]
    return w.pack_display_page(dict(page=page,total=total,rows=rows),dictionary)
   data=dict(order_index_dictionary=dictionary,page=page,total=total,offset=offset,n=min(size,total-offset),view=view)
   return json.loads(subprocess.check_output(['node','-e',js],input=json.dumps(data).encode()))
  try:w.build_index(180,'abc',header,read,staged=True)
  except MemoryError:pass
  assert not w.index_path(180,view).exists()
  w.build_index(180,'abc',header,read,staged=True)
  assert offsets[:3]==([0,100,100] if view=='product_link' else [0,400,400])
  req=dict(action='table',view=view,scope='store',mode='operations',filters=filters,page_size=20,page=2)
  start=time.monotonic()
  for reader in [b,w]:
   for size in [20,50,100]:
    rows=[]
    for n in range(1,(total+size-1)//size+1):
     r=reader.read_index(parent,spec,dict(req,page=n,page_size=size))
     rows.extend(r['rows'])
    assert [x['key'] for x in rows]==[view+str(i) for i in range(total)]
    assert all(x['values']['sales']==x['compositions']['sales'] for x in rows)
   exported=[row for page in reader.iter_order_export(parent,spec,req,100) for row in page['rows']]
   assert len(exported)==total and all(row['confirmed_absences']['adjustment'] for row in exported)
   for extra in [dict(_stores=['9']),dict(report_currency='CNY'),dict(month='2026-10'),dict(sku='x'),dict(attribution='pending')]:
    assert reader.read_index(parent,spec,dict(req,filters={**filters,**extra})) is None
   parent.hash='different'
   assert reader.read_index(parent,spec,req) is None
   parent.hash='abc'
  print(view,total,'ok',round(time.monotonic()-start,3))


  from concurrent.futures import ThreadPoolExecutor
  from statistics import quantiles
  def concurrent_page(i):
   size=(20,50,100)[i%3]
   page=1+(i//3)%((total+size-1)//size)
   first=(page-1)*size
   result=(b,w)[i%2].read_index(parent,spec,dict(req,page=page,page_size=size))
   assert [x['key'] for x in result['rows']]==[view+str(k) for k in range(first,min(total,first+size))]
   assert all(x['values']['sales']==x['compositions']['sales'] for x in result['rows'])
  with ThreadPoolExecutor(max_workers=8) as pool:
   list(pool.map(concurrent_page,range(312)))
  print(view,'312 concurrent page checks OK')
  for label,opts in [('first',{'page':1}),('next',{'page':2})]:
   samples=[]
   for _ in range(100):
    begin=time.perf_counter()
    assert len(b.read_index(parent,spec,dict(req,**opts))['rows'])==20
    samples.append((time.perf_counter()-begin)*1000)
   print(view,label,'P95 ms',round(quantiles(samples,n=100,method='inclusive')[94],3))
  print(view,'index bytes',w.index_path(180,view).stat().st_size)
  import sqlite3
  with sqlite3.connect(w.index_path(180,view)) as db:
   db.execute('DELETE FROM bodies WHERE position=0')
  db.close()
  for reader in [b,w]:
   try: list(reader.iter_order_export(parent,spec,req,100))
   except ValueError: pass
   else: raise AssertionError('partial export accepted')

  # A background query rebuilds a missing index once. Queued siblings reuse it.
  parent.pk+=1
  calls=[]
  def query(derived,payload,**kw):
   calls.append(payload['page'])
   if payload.get('order_index_rows'):
    return read(payload['page'],payload['page_size'],payload['order_index_dictionary'])
   start=(payload['page']-1)*payload['page_size']
   return dict(header,page=payload['page'],rows=[{'key':view+str(i)}
       for i in range(start,min(total,start+payload['page_size']))])
  w.query=query
  data=NS(tenant_id=1,pk=2,accounting_state=None)
  payload=dict(req,_database_query=dict(spec,settings=[],source_job=parent.pk,accounting_history_version=1))
  assert w.execute(data,None,payload)['rows'][0]['key']==view+'20'
  assert calls
  calls.clear()
  assert w.execute(data,None,dict(payload,page=3))['rows'][0]['key']==view+'40'
  assert calls==[]
  print(view,'async repair and cached read OK')
  parent.pk=180
