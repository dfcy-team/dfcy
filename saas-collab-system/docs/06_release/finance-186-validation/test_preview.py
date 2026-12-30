from pathlib import Path
import sys, ast, types
from unittest.mock import Mock
from types import SimpleNamespace as NS
for role in ['web', 'worker']:
    code=(Path(__file__).parent/role/'summary_schedule.py').read_text(encoding='utf8')
    module=types.ModuleType(role+'.summary_jobs')
    sys.modules[module.__name__]=module
    module.calculation_key=lambda dataset,kind,request: (dataset,kind,request)
    scope={'stores':[3,8]}
    parent=NS(pk=7,tenant_id=1,dataset=99,dataset_id=99,request={'_database_query':{'scope':scope},'filters':{'month':'2026-11'}})
    user=NS(tenant_id=1)
    spec={'scope':scope,'source_job':7}
    preview={'page':1,'page_size':20,'filters':{'month':'2026-11','_stores':['3','8']},'view':'sku'}
    query=Mock()
    row=NS(pk=8)
    query.filter.return_value.first.return_value=row
    module.job_data=Mock(return_value={'result':{'rows':list(range(13)),'total':13}})
    env=dict(__package__=role,Calculation=NS(objects=query),status_for=lambda *_:{})
    tree=ast.parse(code)
    tree.body=[n for n in tree.body if getattr(n,'name','')=='_complete_preview_page']
    exec(compile(tree,role,'exec'),env)
    fn=env['_complete_preview_page']
    assert fn(user,parent,scope,spec,preview,2,10)['result']['rows']==[10,11,12]
    module.job_data.assert_called_once_with(row,user)
    assert query.filter.call_args.kwargs['cache_key'][2]['_database_query']['source_job']==7
    assert fn(user,parent,{'stores':[8]},spec,preview,2,10) is None
    assert fn(user,parent,scope,spec,dict(preview,filters={'month':'2025-11'}),2,10) is None
    module.job_data.return_value={'result':{'rows':[1],'total':3}}
    assert fn(user,parent,scope,spec,preview,1,10) is None
    module.job_data.side_effect=PermissionError
    try: fn(user,parent,scope,spec,preview,1,10)
    except PermissionError: pass
    else: raise AssertionError('permission exception suppressed')
    print(role,'complete page, scope shrink, month, incomplete, permission OK')
