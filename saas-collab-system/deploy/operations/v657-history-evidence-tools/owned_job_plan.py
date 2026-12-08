"""Narrow one frozen 104-job template without resetting any existing plan.

Each new job can bind the current successful daily backup. A published plan's
backup, scopes and cursors remain immutable; it is never edited or restarted.
Backup success/HEAD admission remains the caller's separate mandatory gate.
"""
import copy,re
from controller import validate_plan,plan_sha256
from materials import digest,scopes
INVENTORY_SHA256='5fb369c9aee1c1697d78aa11f73200bca068d2246d1b18f20cc7a5041fe0dc19'
SELECTED_TEMPLATE='owned-single-job-template.v2'
SELECTED_SOURCE='owned-per-job-source.v2'


def validate_selected_document(inventory,document):
    if digest(inventory)!=INVENTORY_SHA256 or len(inventory.get('jobs',[]))!=104 or inventory.get('total_rows')!=660343:
        raise ValueError('ORIGINAL_SELECTED_INVENTORY_REQUIRED')
    entries=scopes(inventory,allow_cancelled=False)
    if (type(document)is not dict or document.get('format')!=SELECTED_SOURCE
            or document.get('inventory_sha256')!=INVENTORY_SHA256
            or type(document.get('original_jobs'))is not int or document['original_jobs']!=104
            or type(document.get('original_rows'))is not int or document['original_rows']!=660343
            or document.get('read_only')is not True or document.get('migration_started')is not False
            or document.get('restore_verified')is not False
            or type(document.get('origin'))is not dict or not document['origin']
            or type(document.get('jobs'))is not list or len(document['jobs'])!=1):
        raise ValueError('EXPLICIT_SELECTED_SOURCE_REQUIRED')
    job=document['jobs'][0]
    if type(job)is not dict or set(job)!={'source_status','scope','rows','primary_keys_sha256','immutable_sha256','semantic_sha256'}:
        raise ValueError('SELECTED_FULL_BASELINE_REQUIRED')
    matches=[entry for entry in entries if entry['scope']==job['scope']and entry['source_status']==job['source_status']]
    if len(matches)!=1 or type(job['rows'])is not int or job['rows']!=job['scope']['rows']or type(document.get('rows'))is not int or document['rows']!=job['rows']:
        raise ValueError('SELECTED_BASELINE_SCOPE_CHANGED')
    for key in ('primary_keys_sha256','immutable_sha256','semantic_sha256'):
        if type(job[key])is not str or not re.fullmatch('[0-9a-f]{64}',job[key]):raise ValueError('SELECTED_BASELINE_DIGEST_REQUIRED')
    return copy.deepcopy(job)


def selected_job_template(inventory,document,backup_success_sha256,code_sha256,execution_backend):
    job=validate_selected_document(inventory,document)
    plan=dict(format='replenishment-selective-history-plan.v1',application_image=execution_backend['image'],
              backend_id=execution_backend['id'],inventory_sha256=INVENTORY_SHA256,
              backup_success_sha256=backup_success_sha256,baseline_sha256=digest(document),
              code_sha256=copy.deepcopy(code_sha256),jobs=[{k:v for k,v in job.items()if k!='rows'}])
    validate_plan(plan)
    result=dict(format=SELECTED_TEMPLATE,original_inventory=copy.deepcopy(inventory),source_document=copy.deepcopy(document),plan=plan)
    _selected_template_plan(result)
    return result


def _selected_template_plan(template):
    if type(template)is not dict or set(template)!={'format','original_inventory','source_document','plan'}or template['format']!=SELECTED_TEMPLATE:
        raise ValueError('EXPLICIT_SELECTED_TEMPLATE_REQUIRED')
    job=validate_selected_document(template['original_inventory'],template['source_document'])
    plan=template['plan'];validate_plan(plan)
    if (plan['inventory_sha256']!=INVENTORY_SHA256 or plan['baseline_sha256']!=digest(template['source_document'])
            or plan['jobs']!=[{k:v for k,v in job.items()if k!='rows'}]):raise ValueError('SELECTED_TEMPLATE_SOURCE_CHANGED')
    return plan

def one_job_plan(template,job_id,backup_success_sha256):
    if template.get('format')==SELECTED_TEMPLATE:
        original=_selected_template_plan(template)
        if original['jobs'][0]['scope']['job_id']!=job_id:raise ValueError('JOB_OUTSIDE_SELECTED_SOURCE')
        if type(backup_success_sha256)is not str or not re.fullmatch('[0-9a-f]{64}',backup_success_sha256):raise ValueError('BACKUP_SUCCESS_HASH_REQUIRED')
        result=copy.deepcopy(original);result['backup_success_sha256']=backup_success_sha256
        validate_plan(result);return result
    validate_plan(template)
    if template['inventory_sha256']!=INVENTORY_SHA256 or len(template['jobs'])!=104 or sum(j['scope']['rows']for j in template['jobs'])!=660343:
        raise ValueError('ORIGINAL_104_JOB_TEMPLATE_REQUIRED')
    if any(j['source_status']not in ('completed','expired')for j in template['jobs']):raise ValueError('ORIGINAL_STATUS_SCOPE_REQUIRED')
    if type(backup_success_sha256)is not str or re.fullmatch('[0-9a-f]{64}',backup_success_sha256)is None:raise ValueError('BACKUP_SUCCESS_HASH_REQUIRED')
    selected=[j for j in template['jobs']if j['scope']['job_id']==job_id]
    if len(selected)!=1:raise ValueError('JOB_OUTSIDE_ORIGINAL_SCOPE')
    result=copy.deepcopy(template);result['jobs']=copy.deepcopy(selected);result['backup_success_sha256']=backup_success_sha256
    validate_plan(result)
    return result

def lineage(template,plan):
    validate_plan(plan)
    if template.get('format')==SELECTED_TEMPLATE:
        expected=one_job_plan(template,plan['jobs'][0]['scope']['job_id'],plan['backup_success_sha256'])
        if len(plan['jobs'])!=1 or expected!=plan:raise ValueError('SELECTED_JOB_PLAN_DELTA_NOT_ALLOWED')
        return dict(format='owned-single-job-plan-lineage.v2',template_sha256=digest(template),
                    plan_sha256=plan_sha256(plan),job_id=plan['jobs'][0]['scope']['job_id'],
                    original_jobs=104,original_rows=660343,evidence_jobs=1,evidence_rows=plan['jobs'][0]['scope']['rows'],
                    source_document_sha256=plan['baseline_sha256'],backup_success_sha256=plan['backup_success_sha256'],existing_plans_rewritten=False)
    if len(plan['jobs'])!=1 or one_job_plan(template,plan['jobs'][0]['scope']['job_id'],plan['backup_success_sha256'])!=plan:raise ValueError('JOB_PLAN_DELTA_NOT_ALLOWED')
    return dict(format='owned-single-job-plan-lineage.v1',template_sha256=plan_sha256(template),plan_sha256=plan_sha256(plan),job_id=plan['jobs'][0]['scope']['job_id'],original_jobs=104,original_rows=660343,backup_success_sha256=plan['backup_success_sha256'],existing_plans_rewritten=False)
