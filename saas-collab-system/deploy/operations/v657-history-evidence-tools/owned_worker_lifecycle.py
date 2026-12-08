"""Injected lifecycle protocol. This module performs no Docker or filesystem I/O."""
import copy
import re
from owned_worker_contract import validate_created, validate_inspect

HEX=re.compile(r'^[0-9a-f]{64}$')

def advance(template,state,ops,save,guard):
    """Create/start at most once; uncertain outcomes are observation-only.

    ops provides create(template), find_owned(name, owner), inspect(cid), start(cid).
    save(state) must durably publish the exact state and return True. The caller
    owns a private singleton/CAS store and runtime/resource/window guards.
    """
    if not callable(save)or not callable(guard):raise ValueError('callbacks_required')
    if type(template)is not dict or template.get('container_id')is not None or template.get('generation')is not None:
        raise ValueError('uncreated_template_required')
    value=copy.deepcopy(state)if state is not None else dict(format='owned-worker-lifecycle.v1',template=copy.deepcopy(template),phase='new',container_id=None)
    if value.get('format')!='owned-worker-lifecycle.v1'or value.get('template')!=template:
        raise ValueError('lifecycle_binding_changed')
    phases={'new','create_intent','create_unknown','created','start_intent','start_unknown','running','terminal'}
    if value.get('phase')not in phases:raise ValueError('lifecycle_phase')
    def gate():
        if guard()is not True:raise ValueError('lifecycle_admission_lost')
    def persist(phase):
        value['phase']=phase
        if save(copy.deepcopy(value))is not True:raise ValueError('durable_state_required')
    def bound(cid,generation=None):
        if type(cid)is not str or not HEX.fullmatch(cid):raise ValueError('exact_container_id_required')
        return {**copy.deepcopy(template),'container_id':cid,'generation':generation}
    gate()
    if value['phase']=='terminal':return value
    if value['phase']=='new':
        persist('create_intent');gate()
        try:cid=ops.create(copy.deepcopy(template))
        except Exception:
            persist('create_unknown');return value
        bound(cid);value['container_id']=cid;persist('created')
    elif value['phase']in('create_intent','create_unknown'):
        # Exact owner/name discovery must reject duplicates. No create retry.
        cid=ops.find_owned(template['container_name'],template['owner_id'])
        if cid is None:return value
        bound(cid);value['container_id']=cid;persist('created')
    cid=value['container_id'];spec=bound(cid)
    observed=ops.inspect(cid)
    if value['phase']=='created':
        network=ops.inspect_network(spec['network']['id'])if callable(getattr(ops,'inspect_network',None))else None
        validate_created(spec,observed,network_witness=network);gate();persist('start_intent');gate()
        try:ops.start(cid)
        except Exception:
            persist('start_unknown');return value
        # Never infer successful startup from an HTTP response alone.
        observed=ops.inspect(cid)
    state_now=observed.get('State',{})
    if state_now.get('Running')is True:
        generation=[state_now.get('StartedAt'),state_now.get('Pid'),observed.get('RestartCount')]
        expected_generation=value.get('generation')
        if expected_generation is not None and expected_generation!=generation:raise ValueError('owned_worker_generation_changed')
        validate_inspect(bound(cid,generation),observed);gate()
        value['generation']=generation;persist('running');return value
    if value['phase']in('start_intent','start_unknown'):
        # A still-created container after uncertain start is not restarted.
        if state_now.get('Status')=='created':
            network=ops.inspect_network(spec['network']['id'])if callable(getattr(ops,'inspect_network',None))else None
            validate_created(spec,observed,network_witness=network);return value
    if state_now.get('Status')in('exited','dead'):
        if observed.get('Id')!=cid or observed.get('Image')!=template['image']or observed.get('Name')!='/'+template['container_name']:
            raise ValueError('terminal_container_identity_changed')
        value['terminal']={k:state_now.get(k)for k in ('ExitCode','OOMKilled','FinishedAt')}
        persist('terminal');return value
    raise ValueError('owned_worker_state_unknown')
