"""Strict pure validation for an independently owned history worker."""
import re
from datetime import datetime

SPEC_KEYS = {'format','owner_id','container_name','container_id','image','generation',
             'network','code_sha256','schema_sha256','codec_sha256','mounts'}
HEX = re.compile(r'^[0-9a-f]{64}$')
OWNER = re.compile(r'^[0-9a-f]{32}$')


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _sha(value):
    return type(value) is str and HEX.fullmatch(value) is not None


def _absolute(path):
    return (type(path) is str and path.startswith('/') and '\\' not in path
            and '\x00' not in path and '..' not in path.split('/')
            and all(part not in ('', '.') for part in path.split('/')[1:]))


def _relative_py(path):
    parts = path.split('/') if type(path) is str else []
    return (type(path) is str and bool(path) and not path.startswith('/')
            and '\\' not in path and '\x00' not in path
            and all(part not in ('', '.', '..') for part in parts)
            and path.endswith('.py'))


def _validate_spec(spec, allow_created=False):
    _need(type(spec) is dict, 'spec_shape')
    profile=spec.get('format')
    extended=profile in ('owned-history-worker.v2','owned-history-worker.v3')
    _need(set(spec)==(SPEC_KEYS|{'cleared_image_label_keys'} if extended else SPEC_KEYS), 'spec_shape')
    _need(profile in ('owned-history-worker.v1','owned-history-worker.v2','owned-history-worker.v3'), 'spec_format')
    if extended:
        keys=spec['cleared_image_label_keys']
        _need(type(keys)is list and 1<=len(keys)<=128 and all(type(k)is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}',k)and k!='dfcy.owned-history-worker'for k in keys)and len(set(keys))==len(keys),'cleared_image_labels')
    owner = spec['owner_id']
    _need(type(owner) is str and OWNER.fullmatch(owner), 'owner_id')
    _need(spec['container_name'] == 'dfcy-history-worker-' + owner, 'container_name')
    _need(type(spec['container_id']) is str and HEX.fullmatch(spec['container_id']), 'container_id')
    _need(type(spec['image']) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', spec['image']), 'image')
    gen = spec['generation']
    if allow_created and gen is None:
        pass
    else:
        _need(type(gen) is list and len(gen) == 3 and type(gen[0]) is str and type(gen[1]) is int and gen[1] > 0 and type(gen[2]) is int and gen[2] >= 0, 'generation')
        try:
            _need(datetime.fromisoformat(gen[0].replace('Z', '+00:00')).tzinfo is not None, 'generation_time')
        except ValueError:
            raise ValueError('generation_time') from None
    net = spec['network']
    _need(type(net) is dict and set(net) == {'name','id'} and net['name'] == 'saas-production-network' and _sha(net['id']), 'network')
    codes = spec['code_sha256']
    _need(type(codes) is dict and bool(codes), 'code_map')
    for path, digest in codes.items():
        _need(_relative_py(path) and _sha(digest), 'code_entry')
    _need(_sha(spec['schema_sha256']) and _sha(spec['codec_sha256']), 'schema_codec')
    mounts = spec['mounts']
    _need(type(mounts) is list, 'mounts')
    targets = set()
    forbidden = {'/app','/var/run/docker.sock','/run/docker.sock'}
    for m in mounts:
        _need(type(m) is dict and set(m) == {'source','target','type','readonly'}, 'mount_shape')
        target = m['target']
        _need(_absolute(m['source']) and not m['source'].endswith('/docker.sock')
              and _absolute(target) and target not in forbidden
              and not target.startswith(('/app/var/', '/app/media/'))
              and not target.endswith('/docker.sock') and target not in targets, 'mount_path')
        _need(type(m['type']) is str and m['type'] in ('bind','volume'), 'mount_type')
        _need(m['readonly'] is True, 'mount_must_be_readonly')
        targets.add(m['target'])
    return True


def validate_spec(spec):
    """Validate a spec for a running worker (positive PID is required)."""
    return _validate_spec(spec)


def _validate_config(spec, inspection, *, created_network_witness=None):
    _need(type(inspection) is dict, 'inspect_shape')
    cfg=inspection.get('Config'); state=inspection.get('State'); host=inspection.get('HostConfig')
    _need(type(cfg) is dict and type(state) is dict and type(host) is dict, 'inspect_sections')
    _need(inspection.get('Id') == spec['container_id'] and inspection.get('Name') == '/' + spec['container_name'] and inspection.get('Image') == spec['image'], 'container_identity')
    labels=cfg.get('Labels')
    expected_labels={k:''for k in spec.get('cleared_image_label_keys',[])}
    expected_labels['dfcy.owned-history-worker']=spec['owner_id']
    _need(labels == expected_labels, 'owner_label')
    _need(cfg.get('Image') == spec['image'] and cfg.get('WorkingDir') == '/app' and cfg.get('Volumes') in (None,{}), 'container_config')
    if spec['format']=='owned-history-worker.v3':
        _need(cfg.get('Entrypoint')==['python']and cfg.get('Cmd')==['-I','-B','-c','import time; time.sleep(604800)'],'idle_command')
    _need(host.get('NetworkMode') == spec['network']['name'], 'network_mode')
    _need(host.get('ReadonlyRootfs') is True and host.get('Privileged') is False and host.get('CapDrop') == ['ALL'], 'security')
    _need(host.get('SecurityOpt') == ['no-new-privileges'], 'security_opt')
    expected_nano_cpus = 1000000000 if spec['format'] == 'owned-history-worker.v3' else 500000000
    _need(host.get('Memory') == 512*1024**2 and host.get('MemorySwap') == 512*1024**2 and host.get('NanoCpus') == expected_nano_cpus and host.get('PidsLimit') == 64, 'resources')
    log_cfg = host.get('LogConfig')
    _need(type(log_cfg) is dict and log_cfg.get('Type') == 'none'
          and host.get('PortBindings') == {} and host.get('VolumesFrom') in (None,[])
          and host.get('AutoRemove') is False and host.get('PublishAllPorts') is False
          and host.get('RestartPolicy') == {'Name': 'no', 'MaximumRetryCount': 0}, 'host_config')
    net_settings=inspection.get('NetworkSettings')
    _need(type(net_settings) is dict, 'network_settings')
    networks=net_settings.get('Networks')
    _need(type(networks) is dict and set(networks)=={spec['network']['name']}, 'network_identity')
    actual_network=networks[spec['network']['name']].get('NetworkID')
    if actual_network!=spec['network']['id']:
        _need(actual_network=='' and type(created_network_witness)is dict
              and inspection['State'].get('Status')=='created'
              and inspection['State'].get('Running')is False
              and created_network_witness.get('Id')==spec['network']['id']
              and created_network_witness.get('Name')==spec['network']['name'], 'network_identity')
    expected={(m['source'],m['target'],m['type'],False) for m in spec['mounts']}
    actual=set()
    observed_mounts = inspection.get('Mounts')
    _need(type(observed_mounts) is list, 'mounts_missing')
    for m in observed_mounts:
        _need(type(m) is dict, 'mount_inspect_shape')
        actual.add((m.get('Source'),m.get('Destination'),m.get('Type'),m.get('RW')))
    _need(actual == expected and len(observed_mounts) == len(expected), 'mount_identity')
    return True


def validate_created(spec, inspection, *, network_witness=None):
    """Validate the actual Docker create result before any start call."""
    _validate_spec(spec, allow_created=True)
    _need(spec['generation'] is None, 'created_generation_must_be_none')
    _validate_config(spec, inspection,created_network_witness=network_witness)
    state = inspection['State']
    _need(inspection.get('State', {}).get('Status') == 'created'
          and state.get('Running') is False and state.get('Pid') == 0
          and inspection.get('RestartCount') == 0, 'container_not_created')
    started = state.get('StartedAt')
    _need(started in (None, '', '0001-01-01T00:00:00Z'), 'created_already_started')
    return True


def validate_inspect(spec, inspection):
    """Validate a running worker; created/stopped containers never pass."""
    validate_spec(spec)
    _validate_config(spec, inspection)
    state=inspection['State']
    _need(state.get('Running') is True and state.get('StartedAt') == spec['generation'][0]
          and state.get('Pid') == spec['generation'][1]
          and inspection.get('RestartCount') == spec['generation'][2], 'container_generation')
    return True
