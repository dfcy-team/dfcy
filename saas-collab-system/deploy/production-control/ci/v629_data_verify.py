"""Aggregate-only verifier on the actual VM; session-wide read-only database connection."""
import os,json,hashlib,decimal,datetime,base64,sys,pathlib,re
if sys.flags.optimize:raise RuntimeError('Optimized Python disables verification assertions')
def norm(v):
 if isinstance(v,bytes):return {'bytes':base64.b64encode(v).decode()}
 if isinstance(v,(decimal.Decimal,datetime.date,datetime.datetime,datetime.time)):return str(v)
 return v
def digest(v):return hashlib.sha256(json.dumps(v,sort_keys=True,separators=(',',':'),default=norm).encode()).hexdigest()
def snapshot():
 os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings.prod')
 import MySQLdb,MySQLdb.cursors
 from django.db import connection as configured
 configured.ensure_connection()
 connection=configured.connection
 with connection.cursor() as read_only:read_only.execute('SET SESSION TRANSACTION READ ONLY')
 q=lambda name:'`'+name.replace('`','``')+'`';result={'tables':{},'nodes':[],'columns':[],'checks':[],'keys':[],'indexes':[],'constraints':[],'table_names':[]}
 with connection.cursor() as c:
  c.execute('SET SESSION TRANSACTION READ ONLY');c.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
  try:
   c.execute('SELECT DATABASE()');result['database_name']=c.fetchone()[0]
   assert isinstance(result['database_name'],str)and result['database_name'],'database identity unavailable'
   c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE' ORDER BY table_name");result['table_names']=sorted(r[0]for r in c.fetchall())
   c.execute("SELECT table_name,constraint_name,constraint_type,enforced FROM information_schema.table_constraints WHERE table_schema=DATABASE() ORDER BY table_name,constraint_name");result['constraints']=[list(r)for r in c.fetchall()]
   c.execute("SELECT table_name,column_name,column_type,is_nullable,column_default,extra,character_set_name,collation_name,generation_expression FROM information_schema.columns WHERE table_schema=DATABASE() ORDER BY table_name,ordinal_position")
   columns=c.fetchall();result['columns']=[list(x) for x in columns]
   c.execute("SELECT tc.table_name,tc.constraint_name,cc.check_clause FROM information_schema.table_constraints tc JOIN information_schema.check_constraints cc USING(constraint_schema,constraint_name) WHERE tc.table_schema=DATABASE() AND tc.constraint_type='CHECK' ORDER BY tc.table_name,tc.constraint_name")
   result['checks']=[list(x) for x in c.fetchall()]
   c.execute("SELECT table_name,constraint_name,column_name,ordinal_position,referenced_table_name,referenced_column_name FROM information_schema.key_column_usage WHERE table_schema=DATABASE() ORDER BY table_name,constraint_name,ordinal_position");result['keys']=[list(x) for x in c.fetchall()]
   c.execute("SELECT table_name,index_name,non_unique,seq_in_index,column_name,sub_part,index_type FROM information_schema.statistics WHERE table_schema=DATABASE() ORDER BY table_name,index_name,seq_in_index");result['indexes']=[list(x) for x in c.fetchall()]
   c.execute("SELECT table_name,engine,table_collation,row_format,create_options FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE' ORDER BY table_name");result['table_properties']=[list(x) for x in c.fetchall()]
   c.execute("SELECT table_name,constraint_name,referenced_table_name,unique_constraint_schema,update_rule,delete_rule FROM information_schema.referential_constraints WHERE constraint_schema=DATABASE() ORDER BY table_name,constraint_name");result['foreign_key_rules']=[list(x) for x in c.fetchall()]
   c.execute("SELECT table_name,index_name,seq_in_index,collation,is_visible,expression FROM information_schema.statistics WHERE table_schema=DATABASE() ORDER BY table_name,index_name,seq_in_index");result['index_details']=[list(x) for x in c.fetchall()]
   c.execute("SELECT default_character_set_name,default_collation_name FROM information_schema.schemata WHERE schema_name=DATABASE()");result['database_defaults']=list(c.fetchone())
   c.execute('SELECT app,name FROM django_migrations ORDER BY app,name');result['nodes']=[list(x) for x in c.fetchall()]
   c.execute('SELECT id,app,name,applied FROM django_migrations ORDER BY id');result['migration_records']=[[norm(v) for v in x] for x in c.fetchall()]
   result['metadata_rows']={}
   for table in ('permissions_permission','django_content_type','auth_permission'):
    names=[x[1] for x in columns if x[0]==table]
    c.execute('SELECT '+','.join(map(q,names))+' FROM '+q(table)+' ORDER BY id')
    result['metadata_rows'][table]=[dict(zip(names,[norm(v) for v in row])) for row in c.fetchall()]
   tables=result['table_names'];result['table_names_sha256']=digest(tables);result['applied_nodes_sha256']=digest([{'app':a,'name':n}for a,n in sorted(result['nodes'])])
   for table in tables:
    if table=='django_migrations':continue
    names=[x[1] for x in columns if x[0]==table]
    c.execute('SELECT COUNT(*) FROM '+q(table));row_count=c.fetchone()[0]
    if not (table=='supply_chain_paymentvoucher' or table=='django_content_type' or table.startswith(('accounts_', 'permissions_', 'tenants_', 'auth_'))):
     result['tables'][table]={'rows':row_count};continue
    sc=connection.cursor(MySQLdb.cursors.SSCursor)
    sc.execute('SELECT '+','.join(map(q,names))+' FROM '+q(table))
    chunks=[[0,0] for _ in range(256)];count=0
    while True:
     rows=sc.fetchmany(1000)
     if not rows:break
     for row in rows:
      rh=digest(row);bucket=chunks[int(rh[:2],16)];bucket[0]+=1;bucket[1]=(bucket[1]+int(rh,16))%(1<<256)
     count+=len(rows)
    sc.close()
    result['tables'][table]={'rows':count,'chunks':chunks}
   if any(x[0]=='supply_chain_paymentvoucher' and x[1]=='supplier_deposit_id' for x in columns):
    c.execute('SELECT COUNT(*) FROM supply_chain_paymentvoucher WHERE supplier_deposit_id IS NOT NULL')
    result['new_deposit_parent_rows']=c.fetchone()[0]
    clause=next(r[2] for r in result['checks'] if r[0]=='supply_chain_paymentvoucher' and r[1]=='sc2_voucher_one_parent')
    truth=[]
    for mask in range(8):
     values=[1 if mask & (1<<i) else None for i in range(3)]
     c.execute('SELECT ('+clause+') FROM (SELECT %s AS payment_id,%s AS settlement_revision_id,%s AS supplier_deposit_id) AS voucher',values)
     value=c.fetchone()[0];assert type(value)is int and value in (0,1),'CHECK returned UNKNOWN or nonboolean'
     truth.append(bool(value))
    result['voucher_parent_truth_table']=truth
  finally:connection.rollback()
 return result

def compare(before,after):
 table='supply_chain_paymentvoucher'
 assert before['table_names']==after['table_names'],'table names drift'
 assert before['tables']==after['tables'],'business row counts or targeted hashes differ'
 expected=['supply_chain','0090_supplier_deposit_vouchers']
 assert sorted(after['nodes'])==sorted(before['nodes']+[expected]),'unexpected migration nodes'
 assert len(before['nodes'])==562 and len(after['nodes'])==563
 assert before['migration_records']==[r for r in after['migration_records'] if r[1:3]!=expected],'prior migration records changed'
 added=[r for r in after['columns'] if r[0]==table and r[1]=='supplier_deposit_id']
 assert len(added)==1 and added[0][3]=='YES','new nullable deposit FK missing'
 assert [r for r in after['columns'] if not(r[0]==table and r[1]=='supplier_deposit_id')]==before['columns'],'unrelated column drift'
 assert after.get('new_deposit_parent_rows')==0,'old vouchers unexpectedly acquired deposit parents'
 assert after.get('voucher_parent_truth_table')==[False,True,True,False,True,False,False,False],'voucher parent CHECK does not enforce exactly one of three parents'
 for field in ('keys','indexes','checks','constraints'):
  assert [r for r in before[field] if r[0]!=table]==[r for r in after[field] if r[0]!=table],field+' unrelated schema drift'
 oldkeys=[r for r in before['keys'] if r[0]==table];newkeys=[r for r in after['keys'] if r[0]==table]
 assert all(r in newkeys for r in oldkeys),'old voucher key changed'
 extra=[r for r in newkeys if r not in oldkeys]
 fk=[r for r in extra if r[2]=='supplier_deposit_id' and r[4]=='supply_chain_supplierdepositentry' and r[5]=='id']
 unique=[r for r in extra if r[1]=='sc2_voucher_deposit_key']
 assert len(extra)==4 and len(fk)==1 and [r[2] for r in unique]==['tenant_id','supplier_deposit_id','idempotency_key'],'unexpected voucher key delta'
 oldindexes=[r for r in before['indexes'] if r[0]==table];newindexes=[r for r in after['indexes'] if r[0]==table]
 assert all(r in newindexes for r in oldindexes),'old voucher index changed'
 extraidx=[r for r in newindexes if r not in oldindexes]
 assert len(extraidx)==4,'unexpected voucher index delta'
 uniqueidx=[r for r in extraidx if r[1]=='sc2_voucher_deposit_key']
 assert [r[2:] for r in uniqueidx]==[[0,i+1,col,None,'BTREE']for i,col in enumerate(['tenant_id','supplier_deposit_id','idempotency_key'])],'deposit key not exact UNIQUE index'
 fkidx=[r for r in extraidx if r[1]!='sc2_voucher_deposit_key'];assert len(fkidx)==1 and fkidx[0][2:]==[1,1,'supplier_deposit_id',None,'BTREE'],'unexpected FK index'
 oldconstraints=[r for r in before['constraints']if r[0]==table];newconstraints=[r for r in after['constraints']if r[0]==table]
 assert all(r in newconstraints for r in oldconstraints),'old constraint identity/type/enforcement changed'
 additions=[r for r in newconstraints if r not in oldconstraints]
 assert sorted((r[2],r[3])for r in additions)==[('FOREIGN KEY','YES'),('UNIQUE','YES')],'new constraint type/enforcement mismatch'
 assert [r for r in additions if r[1]=='sc2_voucher_deposit_key']==[[table,'sc2_voucher_deposit_key','UNIQUE','YES']]
 assert [r for r in newconstraints if r[1]=='sc2_voucher_one_parent']==[[table,'sc2_voucher_one_parent','CHECK','YES']],'parent CHECK must be enforced'
 oldchecks=[r for r in before['checks'] if r[1]!='sc2_voucher_one_parent'];newchecks=[r for r in after['checks'] if r[1]!='sc2_voucher_one_parent']
 assert oldchecks==newchecks,'unrelated check constraint changed'
 matches=[r for r in after['checks'] if r[0]==table and r[1]=='sc2_voucher_one_parent'];assert len(matches)==1
 clause=matches[0][2].lower();assert all(name in clause for name in ('payment_id','settlement_revision_id','supplier_deposit_id')),'three-parent check missing'
 rows=sum(t['rows'] for t in before['tables'].values())
 return {'status':'PASS','source_rows':rows,'target_rows':rows,'schema_diff_count':1,'constraint_violations':0,'mismatched_chunks':0,'sample_artifact':None,'recommended_action':'0090 schema-only rehearsal verified; no production acceptance inferred','tables':len(before['table_names']),'migration_nodes':563,'business_row_counts_unchanged':True,'targeted_voucher_and_auth_hashes_unchanged':True,'scope':'all table counts/schema; voucher and auth hashes, not full business-row hash'}

V629_NODES=[('commerce','0020_warehouse_document_observations'),('commerce','0021_warehousecatalogueitem'),('integrations','0073_hualei_wms_platform'),('integrations','0074_merge_hualei_aftersales'),('integrations','0075_align_live_readonly_resources'),('integrations','0076_hualei_document_resources'),('integrations','0077_alter_syncjob_resource_type'),('permissions','0057_inventory_age_turnover_menu'),('supply_chain','0091_historical_shipment_tax_revision')]
V629_TABLES={'commerce_warehousedocument','commerce_warehousedocumentline','commerce_warehousecatalogueitem','supply_chain_historicalshipmenttaxrevision'}
V629_PERMISSION='menu.sales_management.inventory_age_turnover.view'

def check_expression(expression):
 # Canonicalize only the reviewed CHECK grammar, preserving boolean grouping.
 # Unknown SQL fails closed instead of being reduced to a name/token check.
 # INFORMATION_SCHEMA quotes charset-prefixed enum literals with escaped
 # delimiters. Decode only the reviewed identifier-like literal grammar.
 expression=re.sub(r"(_utf8mb[34])\\+'([A-Za-z_]+)\\+'",lambda m:m[1]+"'"+m[2]+"'",expression)
 tokens=[];pos=0
 pattern=re.compile(r"\s+|`[^`]+`|'(?:''|[^'])*'|>=|<=|<>|!=|[=<>(),]|[A-Za-z_][A-Za-z_0-9]*|-?\d+(?:\.\d+)?")
 for match in pattern.finditer(expression):
  assert match.start()==pos,'unsupported CHECK syntax';pos=match.end();token=match.group()
  if token.isspace() or token.lower() in ('_utf8mb4','_utf8mb3'):continue
  tokens.append(token.lower() if not token.startswith("'") else token)
 assert not expression[pos:].strip(),'trailing CHECK syntax'
 index=0
 def take():
  nonlocal index
  value=tokens[index];index+=1;return value
 def accept(value):
  nonlocal index
  if index<len(tokens) and tokens[index]==value:index+=1;return True
  return False
 def value():
  if accept('('):
   node=logical_or();assert accept(')');return node
  token=take()
  if token.startswith('`'):return ('field',token[1:-1])
  if token.startswith("'"):return ('string',token[1:-1].replace("''","'"))
  if re.fullmatch(r'-?\d+(?:\.\d+)?',token):return ('number',str(decimal.Decimal(token).normalize()))
  if token=='null':return ('null',)
  assert re.fullmatch('[a-z_][a-z_0-9]*',token);return ('field',token)
 def predicate():
  left=value()
  if accept('is'):
   negative=accept('not');assert accept('null');return ('is_not_null' if negative else 'is_null',left)
  if accept('in'):
   assert accept('(');items=[value()]
   while accept(','):items.append(value())
   assert accept(')');return ('in',left,tuple(items))
  if index<len(tokens) and tokens[index] in ('>=','<=','<>','!=','=','>','<'):
   operator=take();return (operator,left,value())
  return left
 def logical_and():
  nodes=[predicate()]
  while accept('and'):nodes.append(predicate())
  return nodes[0] if len(nodes)==1 else ('and',tuple(nodes))
 def logical_or():
  nodes=[logical_and()]
  while accept('or'):nodes.append(logical_and())
  return nodes[0] if len(nodes)==1 else ('or',tuple(nodes))
 result=logical_or();assert index==len(tokens),'unconsumed CHECK syntax';return result
def verify_column(expected,observed,database_defaults):
 typ=expected['db_type'].lower().replace('integer','int').replace('numeric','decimal')
 auto_increment='auto_increment' in typ
 typ=re.sub(r'\s+','',typ.replace('auto_increment',''));typ={'bool':'tinyint(1)'}.get(typ,typ)
 actual_type=re.sub(r'\s+','',observed[2].lower())
 assert observed[1]==expected['column'] and actual_type==typ and observed[3]==('YES' if expected['nullable'] else 'NO'), 'column contract: '+expected['column']
 assert observed[4] is None and observed[8]=='','unexpected database default/generated expression'
 assert observed[5].lower()==('auto_increment' if auto_increment else ''),'column EXTRA contract'
 if typ.startswith(('char(','varchar(')) or typ in ('text','longtext','mediumtext','tinytext'):
  assert observed[6:8]==database_defaults,'column charset/collation contract'

def verify_foreign_key_rules(rules,table,constraint,referenced_table,database_name):
 assert isinstance(database_name,str)and database_name,'actual database name required'
 assert rules==[[table,constraint,referenced_table,database_name,'NO ACTION','NO ACTION']],'foreign key actions/schema'

def compare629(before,after,contract):
 assert before['database_name']==after['database_name'] and isinstance(after['database_name'],str)and after['database_name'],'actual database identity changed'
 assert set(contract)==V629_TABLES
 assert len(before['table_names'])==441 and len(before['nodes'])==563
 assert len(after['table_names'])==445 and len(after['nodes'])==572
 assert set(after['table_names'])==set(before['table_names'])|V629_TABLES
 assert {tuple(n) for n in after['nodes']}=={tuple(n) for n in before['nodes']}|set(V629_NODES)
 assert before['migration_records']==[r for r in after['migration_records'] if tuple(r[1:3]) not in V629_NODES], 'old migration records changed'
 assert before['database_defaults']==after['database_defaults']
 for k in ('columns','keys','indexes','checks','constraints','table_properties','foreign_key_rules','index_details'):
  assert before[k]==[r for r in after[k] if r[0] not in V629_TABLES], 'existing schema drift: '+k
 metadata={'permissions_permission','django_content_type','auth_permission'}
 for table,old in before['tables'].items():
  if table not in metadata:assert old==after['tables'][table], 'existing rows/hash changed: '+table
 for table in V629_TABLES:assert after['tables'][table]['rows']==0,'unexpected new business rows: '+table
 additions={}
 for table in metadata:
  old=before['metadata_rows'][table];new=after['metadata_rows'][table]
  byid={r['id']:r for r in new}
  assert all(byid.get(r['id'])==r for r in old),'old metadata altered: '+table
  oldids={r['id'] for r in old};additions[table]=[r for r in new if r['id'] not in oldids]
 added=additions['permissions_permission']
 assert len(added)==1 and added[0]['code']==V629_PERMISSION
 expected={'name':'库龄与周转分析','module':'sales_management','action':'inventory_age_turnover.view','description':'显示库龄与周转分析入口','permission_type':'menu'}
 assert all(added[0][k]==v for k,v in expected.items()),'new menu definition mismatch'
 value=added[0]['metadata'];value=json.loads(value) if isinstance(value,str) else value
 assert value=={'path':'/inventory/age-turnover','route':'/inventory/age-turnover','resource':'inventory_age_turnover','parent':'库存管理','action_codes':[],'source':'frontend/src/router/menu.js','status':'active'}
 ct=additions['django_content_type'];labels={m['model_label'].lower() for m in contract.values()}
 assert len(ct)==4 and {r['app_label']+'.'+r['model'] for r in ct}==labels
 ctids={r['id']:r['model'] for r in ct}
 perms=additions['auth_permission']
 assert len(perms)==16
 assert {(r['content_type_id'],r['codename']) for r in perms}=={(pk,action+'_'+model) for pk,model in ctids.items() for action in ('add','change','delete','view')}
 verbose={m['model_label'].lower():m['verbose_name'] for m in contract.values()}
 ctlabels={r['id']:r['app_label']+'.'+r['model'] for r in ct}
 assert all(r['name']=='Can '+r['codename'].split('_',1)[0]+' '+verbose[ctlabels[r['content_type_id']]] for r in perms),'default auth permission name drift'
 for table,model in contract.items():
  props=next(r for r in after['table_properties'] if r[0]==table)
  assert props[1]=='InnoDB' and props[2]==after['database_defaults'][1],'new table storage contract'
  indexes={}
  for r in after['indexes']:
   if r[0]==table:indexes.setdefault(r[1],[]).append(r)
  assert [r[4] for r in indexes['PRIMARY']]==[f['column'] for f in model['fields'] if f['primary_key']],'primary key contract'
  assert all(r[2]==0 for r in indexes['PRIMARY']),'primary index must be unique'
  for name,rows in indexes.items():
   assert all(r[5] is None and r[6]=='BTREE' for r in rows),'prefix or non-BTREE index'
   details=[r for r in after['index_details'] if r[0]==table and r[1]==name]
   assert len(details)==len(rows) and all(r[3:]==['A','YES',None] for r in details),'index direction/visibility/expression contract'
  actual=[r for r in after['columns'] if r[0]==table]
  assert len(actual)==len(model['fields'])
  by_column={r[1]:r for r in actual}
  assert set(by_column)=={f['column'] for f in model['fields']},'new table column names mismatch'
  for expected in model['fields']:
   observed=by_column[expected['column']]
   verify_column(expected,observed,after['database_defaults'])
   if expected['references']:
    matches=[r for r in after['keys'] if r[0]==table and r[2]==expected['column'] and r[4:6]==expected['references']]
    assert len(matches)==1,'foreign key contract'
    fk=matches[0];assert [r for r in after['keys'] if r[0]==table and r[1]==fk[1]]==[fk],'composite foreign key drift'
    rules=[r for r in after['foreign_key_rules'] if r[0]==table and r[1]==fk[1]]
    verify_foreign_key_rules(rules,table,fk[1],expected['references'][0],after['database_name'])
   if expected['db_index']:
    assert any(rows[0][4]==expected['column'] for rows in indexes.values()),'missing field/FK index coverage'
   if expected['unique'] and not expected['primary_key']:
    assert any([r[4] for r in rows]==[expected['column']] and all(r[2]==0 for r in rows) for rows in indexes.values()),'field unique contract'
  constraints={r[1]:r for r in after['constraints'] if r[0]==table}
  expected_count=1+len(model['constraints'])+sum(bool(f.get('db_check')) for f in model['fields'])+sum(bool(f['references'])+bool(f['unique'] and not f['primary_key']) for f in model['fields'])
  assert len(constraints)==expected_count,'unexpected new table constraints'
  named={x['name'] for x in model['constraints']}
  implicit_checks=[check_expression(r[2]) for r in after['checks'] if r[0]==table and r[1] not in named]
  for check in (r for r in after['checks'] if r[0]==table and r[1] not in named):
   assert constraints.get(check[1],[])[2:]==['CHECK','YES'],'implicit CHECK is missing or unenforced'
  expected_checks=[check_expression(f['db_check']) for f in model['fields'] if f.get('db_check')]
  assert sorted(map(repr,implicit_checks))==sorted(map(repr,expected_checks)),'implicit field CHECK contract'
  for expected in model['constraints']:
   row=constraints.get(expected['name']);kind='CHECK' if expected['type']=='CheckConstraint' else 'UNIQUE'
   assert row and row[2:]==[kind,'YES'],'named constraint missing or unenforced'
   if kind=='CHECK':
    clause=next(r[2] for r in after['checks'] if r[0]==table and r[1]==expected['name'])
    reference=expected['sql'].split(' CHECK ',1)[1]
    assert check_expression(clause)==check_expression(reference),'CHECK semantics differ: '+expected['name']
   else:
    reference=expected['sql'].split(' UNIQUE ',1)[1]
    columns=re.findall(r'`([^`]+)`',reference)
    keys=[r[2] for r in after['keys'] if r[0]==table and r[1]==expected['name']]
    assert keys==columns,'unique key columns differ'
  for expected in model['indexes']:
   rows=[r for r in after['indexes'] if r[0]==table and r[1]==expected['name']]
   columns={f['column'].removesuffix('_id'):f['column'] for f in model['fields']}
   assert [r[4] for r in rows]==[columns.get(f,f) for f in expected['fields']],'declared index mismatch'
   assert all(r[2]==1 and r[5] is None and r[6]=='BTREE' for r in rows),'declared nonunique BTREE contract'
 rows=sum(v['rows'] for v in before['tables'].values())
 return {'status':'PASS','source_rows':rows,'target_rows':sum(v['rows'] for v in after['tables'].values()),'tables':445,'migration_nodes':572,'schema_diff_count':4,'constraint_violations':0,'constraint_violation_scope':'four empty new model tables; existing constraint definitions unchanged, old data not globally rescanned','mismatched_chunks':0,'sample_artifact':None,'new_permission_definitions':[V629_PERMISSION],'old_role_grants_unchanged':True,'targeted_voucher_auth_hashes_unchanged':True,'scope':'all existing table counts/schema; voucher/auth/grant chunks; exact new metadata and empty model tables','recommended_action':'actual migration data comparison only; runtime/UI/backup and registration gates still required'}

if __name__=='__main__':
 if sys.argv[1]=='snapshot':
  target=pathlib.Path(sys.argv[2]);raw=json.dumps(snapshot(),default=norm).encode();fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
  with os.fdopen(fd,'wb')as f:f.write(raw);f.flush();os.fsync(f.fileno())
 elif sys.argv[1]=='compare629':print(json.dumps(compare629(json.loads(pathlib.Path(sys.argv[2]).read_text(encoding='utf8')),json.loads(pathlib.Path(sys.argv[3]).read_text(encoding='utf8')),json.loads(pathlib.Path(sys.argv[4]).read_text(encoding='utf8')))))
 elif sys.argv[1]=='compare':raise SystemExit('V607 compare disabled for V629; use compare629 with reviewed contract and bound row evidence')
