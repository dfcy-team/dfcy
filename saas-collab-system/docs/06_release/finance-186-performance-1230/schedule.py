from pathlib import Path
from textwrap import dedent
import sys,types
def exercise(root,views,share,rows,existing):
 src=Path(root+'/summary_read_query.py').read_text('utf8')
 snippet=dedent(src[src.index("        result = snapshot_checkpoint(checkpoint.with_suffix('.store.gz')"):src.index("    else:\n        result = query(derived, calculation)")])
 previews=[{'view':v,'page_size':20} for v in views]
 count=0;active=False;calls=[]
 def query(x,payload,release=False,snapshot_stage=None):
  nonlocal count,active
  if not active:count+=1
  calls.append(payload['view'])
  active=not(release or payload.get('order_index_preview') and rows<=20)
  return {'total':rows,'tag':payload['view'],'order_index_deferred_totals':payload['view']=='order' and rows>20}
 def build_index(j,s,page,fn,staged):
  for i in range(1,(rows+19)//20+1):fn(i,20,None)
  return {'valid':True}
 sys.modules['dummy.summary_order_index']=types.SimpleNamespace(build_index=build_index,published_order_totals=lambda *_:[])
 env={**locals(),'__package__':'dummy','checkpoint':Path('c.db'),'info':dict(sha256='sample',source_manifest_sha256='sample'),'snapshot_job_id':1,'staged':share,'calculation':dict(view='store'),'derived':None,'prepared_pages':[],'run_stage':lambda _,f:f(),'snapshot_checkpoint':lambda path,sha,fn: {'total':rows,'tag':path.stem.split('.')[-1]} if path.stem.split('.')[-1] in existing else fn()}
 exec(snippet,env)
 assert [pair[1]['tag'] for pair in env['prepared_pages']]==views
 return count,calls,env['prepared_pages']
for views in [['country','order','sku','product_link','detail'],['country','sku'],['order']]:
 for share in [False,True]:
  for rows in [1,61]:
   for existing in [set(),{'country','store'},{'sku','detail'}]:
    a,b=[exercise(d,views,share,rows,existing) for d in (sys.argv[1],sys.argv[2])]
    assert a[2]==b[2] and sorted(a[1])==sorted(b[1]) and b[0]<=a[0]
    if len(views)==5 and share and not existing:print(rows,a[0],b[0],a[1],b[1])
print('36 checks OK, scheduling test doubles only')
