"""Bind actual inventory and full source baselines into a reviewable history plan.

No I/O, approval, installation or migration occurs in this module.
"""
import copy
import hashlib
import re

from baseline import _canonical
from batch import _validate_scope
from controller import validate_plan, PLAN_FORMAT

FORMAT='replenishment-source-baselines.v1'
HEX=re.compile(r'^[0-9a-f]{64}$')


def digest(value):return hashlib.sha256(_canonical(value)).hexdigest()


def _hash(value):
    if type(value)is not str or not HEX.fullmatch(value):raise ValueError('invalid_digest')


def scopes(inventory, *, allow_cancelled):
    if type(allow_cancelled)is not bool:raise ValueError('cancelled_decision_required')
    if (type(inventory)is not dict or inventory.get('database_changed')is not False
        or inventory.get('migration_started')is not False or type(inventory.get('jobs'))is not list
        or not inventory['jobs']):raise ValueError('actual_readonly_inventory_required')
    _hash(inventory.get('source_backend_id'))
    if not re.fullmatch(r'sha256:[0-9a-f]{64}',inventory.get('source_image','')):raise ValueError('invalid_inventory_image')
    seen=set();result=[];counts={};total=0
    for entry in inventory['jobs']:
        if type(entry)is not dict or set(entry)!={'job_id','tenant_id','country_id','min_id','max_id','rows','status'}:
            raise ValueError('inventory_scope_shape')
        scope={k:v for k,v in entry.items()if k!='status'};_validate_scope(scope)
        if scope['rows']<=0 or scope['job_id']in seen:raise ValueError('empty_or_duplicate_job')
        seen.add(scope['job_id']);status=entry['status']
        if status not in ('completed','expired','cancelled'):raise ValueError('active_or_unknown_job')
        if status=='cancelled'and not allow_cancelled:raise ValueError('cancelled_scope_requires_opt_in')
        result.append({'scope':scope,'source_status':status})
        counts[status]=counts.get(status,0)+scope['rows'];total+=scope['rows']
    if type(inventory.get('total_rows'))is not int or total!=inventory['total_rows']or counts!=inventory.get('rows_by_status'):
        raise ValueError('inventory_aggregate_mismatch')
    return result


def baseline_document(inventory, inventory_sha256, baselines, *, allow_cancelled=False):
    """Require all declared jobs, full immutable columns and hydrated semantics."""
    _hash(inventory_sha256)
    if digest(inventory)!=inventory_sha256:raise ValueError('inventory_hash_mismatch')
    entries=scopes(inventory,allow_cancelled=allow_cancelled)
    if type(baselines)is not list or len(baselines)!=len(entries):raise ValueError('incomplete_baseline_set')
    indexed={}
    expected_keys={'scope','rows','primary_keys_sha256','immutable_sha256','semantic_sha256'}
    for item in baselines:
        if type(item)is not dict or set(item)!=expected_keys:raise ValueError('full_semantic_baseline_required')
        _validate_scope(item['scope']);jid=item['scope']['job_id']
        if jid in indexed:raise ValueError('duplicate_baseline')
        if type(item['rows'])is not int or item['rows']!=item['scope']['rows']:raise ValueError('baseline_row_count')
        for key in expected_keys-{'scope','rows'}:_hash(item[key])
        indexed[jid]=item
    ordered=[]
    for entry in entries:
        item=indexed.get(entry['scope']['job_id'])
        if item is None or item['scope']!=entry['scope']:raise ValueError('baseline_scope_mismatch')
        ordered.append({'source_status':entry['source_status'],**copy.deepcopy(item)})
    return {'format':FORMAT,'inventory_sha256':inventory_sha256,
        'backend_id':inventory['source_backend_id'],'application_image':inventory['source_image'],
        'allow_cancelled':allow_cancelled,'jobs':ordered,'rows':inventory['total_rows'],
        'read_only':True,'migration_started':False}


def make_plan(inventory,inventory_sha256,document,document_sha256,backup_success_sha256,code_sha256,*,allow_cancelled=False,execution_backend=None):
    """Only an exact full baseline can become a plan; this does not approve it."""
    for value in(inventory_sha256,document_sha256,backup_success_sha256):_hash(value)
    if type(document)is not dict or digest(document)!=document_sha256:raise ValueError('baseline_document_hash_mismatch')
    if type(document.get('jobs'))is not list:raise ValueError('baseline_document_jobs_required')
    baselines=[]
    for job in document['jobs']:
        if type(job)is not dict:raise ValueError('baseline_job_shape')
        baselines.append({k:v for k,v in job.items()if k!='source_status'})
    rebuilt=baseline_document(inventory,inventory_sha256,baselines,allow_cancelled=allow_cancelled)
    if _canonical(rebuilt)!=_canonical(document):raise ValueError('baseline_document_binding_mismatch')
    jobs=[{'scope':j['scope'],'source_status':j['source_status'],
        **{k:j[k]for k in('primary_keys_sha256','immutable_sha256','semantic_sha256')}}for j in document['jobs']]
    plan={'format':PLAN_FORMAT,'application_image':document['application_image'],'backend_id':document['backend_id'],
        'inventory_sha256':inventory_sha256,'backup_success_sha256':backup_success_sha256,
        'baseline_sha256':document_sha256,'code_sha256':copy.deepcopy(code_sha256),'jobs':copy.deepcopy(jobs)}
    if execution_backend is not None:
        # Scope/document keep their historical inventory-origin identity. The
        # caller has separately validated the current execution capture lineage.
        from datetime import datetime
        import re
        value=execution_backend
        if (type(value)is not dict or set(value)!={'id','image','generation'}
            or type(value['id'])is not str or not re.fullmatch('[0-9a-f]{64}',value['id'])
            or type(value['image'])is not str or not re.fullmatch('sha256:[0-9a-f]{64}',value['image'])
            or type(value['generation'])is not list or len(value['generation'])!=3
            or type(value['generation'][0])is not str
            or type(value['generation'][1])is not int or value['generation'][1]<=0
            or type(value['generation'][2])is not int or value['generation'][2]<0):
            raise ValueError('execution_backend_invalid')
        try:
            if datetime.fromisoformat(value['generation'][0].replace('Z','+00:00')).tzinfo is None:raise ValueError()
        except ValueError:raise ValueError('execution_backend_generation_invalid')from None
        plan['backend_id']=value['id'];plan['application_image']=value['image']
    validate_plan(plan)
    return plan
