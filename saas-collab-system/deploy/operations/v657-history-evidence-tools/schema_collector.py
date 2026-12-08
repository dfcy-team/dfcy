"""Schema-only collector inside a caller-owned read-only transaction."""
import json

def collect_schema(connection,readonly_guard):
 if not callable(readonly_guard)or readonly_guard()is not True:raise ValueError('READONLY_TRANSACTION_GUARD_REQUIRED')
 if getattr(connection,'in_atomic_block',False)is not True or connection.get_autocommit()is not False:raise ValueError('OWNED_TRANSACTION_REQUIRED')
 names=['supply_chain_replenishmentcalculationrow','supply_chain_replenishmentcalculationjob','influencers_tiktokvideosyncevidence','supply_chain_paymentvoucher']
 allowed=','.join("'"+n+"'"for n in names);where='TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN ('+allowed+')'
 queries=["SET SESSION MAX_EXECUTION_TIME=5000","START TRANSACTION READ ONLY",
 "SELECT JSON_OBJECT('kind','column','table',TABLE_NAME,'name',COLUMN_NAME,'type',COLUMN_TYPE,'nullable',IS_NULLABLE='YES','collation',COLLATION_NAME,'ordinal',ORDINAL_POSITION,'default',COLUMN_DEFAULT,'extra',EXTRA,'generation',GENERATION_EXPRESSION) FROM information_schema.COLUMNS WHERE "+where+" ORDER BY TABLE_NAME,ORDINAL_POSITION",
 "SELECT JSON_OBJECT('kind','index','table',TABLE_NAME,'name',INDEX_NAME,'column',COLUMN_NAME,'seq',SEQ_IN_INDEX,'unique',NON_UNIQUE=0,'type',INDEX_TYPE,'prefix',SUB_PART,'order',COLLATION,'visible',IS_VISIBLE,'expression',EXPRESSION) FROM information_schema.STATISTICS WHERE "+where+" ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX",
 "SELECT JSON_OBJECT('kind','fk','table',TABLE_NAME,'name',CONSTRAINT_NAME,'column',COLUMN_NAME,'seq',ORDINAL_POSITION,'referenced_table',REFERENCED_TABLE_NAME,'referenced_column',REFERENCED_COLUMN_NAME) FROM information_schema.KEY_COLUMN_USAGE WHERE "+where+" AND REFERENCED_TABLE_NAME IS NOT NULL ORDER BY TABLE_NAME,CONSTRAINT_NAME,ORDINAL_POSITION",
 "SELECT JSON_OBJECT('kind','fk_rule','table',TABLE_NAME,'name',CONSTRAINT_NAME,'update_rule',UPDATE_RULE,'delete_rule',DELETE_RULE) FROM information_schema.REFERENTIAL_CONSTRAINTS WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME IN ("+allowed+") ORDER BY TABLE_NAME,CONSTRAINT_NAME",
 "SELECT JSON_OBJECT('kind','trigger','table',EVENT_OBJECT_TABLE,'name',TRIGGER_NAME,'timing',ACTION_TIMING,'event',EVENT_MANIPULATION,'statement_sha256',SHA2(ACTION_STATEMENT,256)) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE() AND EVENT_OBJECT_TABLE IN ("+allowed+") ORDER BY EVENT_OBJECT_TABLE,TRIGGER_NAME","ROLLBACK"]
 result_lines=[]
 with connection.cursor()as cursor:
  # Pin related table metadata for this transaction; no business rows returned.
  for name in names:
   if readonly_guard()is not True:raise ValueError('READONLY_GUARD_LOST')
   cursor.execute('SELECT 1 FROM `'+name+'` LIMIT 0')
  for query in queries[2:-1]:
   if readonly_guard()is not True:raise ValueError('READONLY_GUARD_LOST')
   cursor.execute(query);rows=cursor.fetchall()
   if len(rows)>4096:raise ValueError('SCHEMA_METADATA_BOUND')
   result_lines.extend(row[0]for row in rows)
 if len(result_lines)>8192:raise ValueError('SCHEMA_METADATA_BOUND')
 schema={n:dict(columns=[],indexes=[],foreign_keys=[],triggers=[])for n in names};indices={};fks={};rules={}
 for line in result_lines:
  r=json.loads(line);kind=r.pop('kind');table=r.pop('table')
  if kind=='column':r['nullable']=bool(r['nullable']);schema[table]['columns'].append(r)
  elif kind=='index':indices.setdefault((table,r['name']),[]).append(r)
  elif kind=='fk':fks.setdefault((table,r['name']),[]).append(r)
  elif kind=='fk_rule':rules[(table,r['name'])]=r
  else:schema[table]['triggers'].append(r)
 for(table,name),parts in indices.items():
  parts.sort(key=lambda x:x['seq']);schema[table]['indexes'].append(dict(name=name,columns=[p['column']for p in parts],unique=bool(parts[0]['unique']),type=parts[0]['type'],parts=[{k:v for k,v in p.items()if k not in('name','seq','unique','type')}for p in parts]))
 for(table,name),parts in fks.items():
  parts.sort(key=lambda x:x['seq']);schema[table]['foreign_keys'].append(dict(name=name,columns=[p['column']for p in parts],referenced_table=parts[0]['referenced_table'],referenced_columns=[p['referenced_column']for p in parts],update_rule=rules[(table,name)]['update_rule'],delete_rule=rules[(table,name)]['delete_rule']))
 if any(not s['columns']for s in schema.values()):raise ValueError('REQUIRED_TABLE_MISSING')
 if readonly_guard()is not True:raise ValueError('READONLY_GUARD_LOST')
 return schema
