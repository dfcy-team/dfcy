"""Narrow Docker Engine adapter for the independently owned history worker."""
import json
import re
from urllib.parse import quote, urlencode

from owned_worker_contract import HEX, OWNER, _absolute, _relative_py, _sha


_ENV_KEYS = {
    'DB_HOST', 'DB_PORT', 'DB_NAME', 'DB_USER', 'DB_PASSWORD',
    'DJANGO_SETTINGS_MODULE', 'PAYMENT_VOUCHER_STORAGE_ALIAS',
    'TIKTOK_VIDEO_EVIDENCE_STORAGE_ALIAS', 'PYTHONDONTWRITEBYTECODE',
    'DJANGO_SECRET_KEY','DB_ENGINE','DB_LOCK_WAIT_TIMEOUT_SECONDS',
    'RAW_OSS_BUCKET','RAW_OSS_ENDPOINT','RAW_OSS_REGION','RAW_OSS_CREDENTIAL_FILE',
    'RAW_OSS_CONNECT_TIMEOUT','RAW_OSS_READ_TIMEOUT',
    'RAW_PAYLOAD_STORAGE_ALIAS','RAW_PAYLOAD_STORAGE_NAMESPACE',
    'SUPPLY_CHAIN_TIME_ZONE','INTEGRATION_ENCRYPTION_PROVIDER',
}
_NAME = re.compile(r'^dfcy-history-worker-[0-9a-f]{32}$')
_WORKER_LABEL = 'dfcy.owned-history-worker'
_COMMAND_V1_V2 = ['-I', '-B', '-c', 'import time; time.sleep(30600)']
_COMMAND_V3 = ['-I', '-B', '-c', 'import time; time.sleep(604800)']


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _validate_template(template):
    """Validate an uncreated template without inventing a container identity."""
    keys = {'format', 'owner_id', 'container_name', 'container_id', 'image',
            'generation', 'network', 'code_sha256', 'schema_sha256',
            'codec_sha256', 'mounts'}
    _need(type(template) is dict, 'template_shape')
    profile=template.get('format')
    extended=profile in ('owned-history-worker.v2','owned-history-worker.v3')
    _need(set(template)==(keys|{'cleared_image_label_keys'} if extended else keys), 'template_shape')
    if extended:
        cleared=template['cleared_image_label_keys']
        _need(type(cleared)is list and 1<=len(cleared)<=128 and all(type(k)is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}',k)and k!=_WORKER_LABEL for k in cleared)and len(set(cleared))==len(cleared),'cleared_image_labels')
    owner = template['owner_id']
    _need(type(owner) is str and OWNER.fullmatch(owner) is not None, 'owner_id')
    _need(profile in ('owned-history-worker.v1','owned-history-worker.v2','owned-history-worker.v3'), 'spec_format')
    _need(template['container_name'] == 'dfcy-history-worker-' + owner
          and _NAME.fullmatch(template['container_name']) is not None,
          'container_name')
    _need(template['container_id'] is None and template['generation'] is None,
          'uncreated_template_required')
    _need(type(template['image']) is str and
          re.fullmatch(r'sha256:[0-9a-f]{64}', template['image']) is not None,
          'image')
    network = template['network']
    _need(type(network) is dict and set(network) == {'name', 'id'}
          and network['name'] == 'saas-production-network'
          and _sha(network['id']), 'network')
    codes = template['code_sha256']
    _need(type(codes) is dict and bool(codes), 'code_map')
    for path, digest in codes.items():
        _need(_relative_py(path) and _sha(digest), 'code_entry')
    _need(_sha(template['schema_sha256']) and _sha(template['codec_sha256']),
          'schema_codec')
    mounts = template['mounts']
    _need(type(mounts) is list, 'mounts')
    targets = set()
    forbidden = {'/app', '/var/run/docker.sock', '/run/docker.sock'}
    for mount in mounts:
        _need(type(mount) is dict and
              set(mount) == {'source', 'target', 'type', 'readonly'},
              'mount_shape')
        source, target = mount['source'], mount['target']
        _need(_absolute(source) and not source.endswith('/docker.sock')
              and _absolute(target) and target not in forbidden
              and not target.startswith(('/app/var/', '/app/media/'))
              and not target.endswith('/docker.sock') and target not in targets,
              'mount_path')
        _need(mount['type'] in ('bind', 'volume') and mount['readonly'] is True,
              'mount_must_be_readonly')
        targets.add(target)
    return True


def _validated_environment(environment):
    _need(type(environment) is dict, 'environment_shape')
    _need(set(environment).issubset(_ENV_KEYS), 'environment_key')
    values = {}
    for key, value in environment.items():
        _need(type(value) is str and '\x00' not in value, 'environment_value')
        values[key] = value
    required = {
        'DB_HOST': '10.20.20.226',
        'DB_NAME': 'saas_collab_production',
        'DJANGO_SETTINGS_MODULE': 'cloud_prod_settings',
        'PAYMENT_VOUCHER_STORAGE_ALIAS': 'raw_oss',
        'TIKTOK_VIDEO_EVIDENCE_STORAGE_ALIAS': 'raw_oss',
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    for key, expected in required.items():
        _need(values.get(key) == expected, 'environment_target')
    _need(bool(values.get('DB_USER')) and bool(values.get('DB_PASSWORD')),
          'database_credentials_required')
    if 'DB_ENGINE'in values:_need(values['DB_ENGINE']=='django.db.backends.mysql','database_engine')
    if 'RAW_OSS_BUCKET'in values:_need(values['RAW_OSS_BUCKET']=='dfcy-saas-raw-prod-usw1','raw_bucket_target')
    if 'RAW_OSS_CREDENTIAL_FILE'in values:_need(values['RAW_OSS_CREDENTIAL_FILE']=='/run/secrets/raw_oss_credentials.json','raw_credential_mount')
    if 'RAW_PAYLOAD_STORAGE_ALIAS'in values:_need(values['RAW_PAYLOAD_STORAGE_ALIAS']=='raw_oss','raw_storage_alias')
    _need(values.get('DB_PORT', '3306').isdigit()
          and 1 <= int(values.get('DB_PORT', '3306')) <= 65535,
          'database_port')
    return values


def build_payload(template, environment):
    """Build an exact isolated worker container request; performs no I/O."""
    _validate_template(template)
    env = _validated_environment(environment)
    host_config = {
        'ReadonlyRootfs': True,
        'Memory': 512 * 1024**2,
        'MemorySwap': 512 * 1024**2,
        'NanoCpus': 1000000000 if template['format'] == 'owned-history-worker.v3' else 500000000,
        'PidsLimit': 64,
        'CapDrop': ['ALL'],
        'SecurityOpt': ['no-new-privileges'],
        'LogConfig': {'Type': 'none', 'Config': {}},
        'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
        'AutoRemove': False,
        'PublishAllPorts': False,
        'PortBindings': {},
        'VolumesFrom': [],
        'NetworkMode': template['network']['name'],
        'Tmpfs': {'/tmp': 'rw,noexec,nosuid,nodev,size=32m'},
        'Mounts': [
            {'Type': mount['type'], 'Source': mount['source'],
             'Target': mount['target'], 'ReadOnly': True}
            for mount in template['mounts']
        ],
    }
    return {
        'Image': template['image'],
        'WorkingDir': '/app',
        'User': '0:0',
        'Entrypoint': ['python'],
        'Cmd': list(_COMMAND_V3 if template['format'] == 'owned-history-worker.v3' else _COMMAND_V1_V2),
        'Env': [key + '=' + env[key] for key in sorted(env)],
        'Labels': {**{key:''for key in template.get('cleared_image_label_keys',[])},_WORKER_LABEL: template['owner_id']},
        'Volumes': {},
        'ExposedPorts': {},
        'HostConfig': host_config,
        'NetworkingConfig': {
            'EndpointsConfig': {
                template['network']['name']: {'NetworkID': template['network']['id']}
            }
        },
    }


class OwnedWorkerOps:
    """Injected Engine API adapter. It never retries ambiguous mutations."""

    def __init__(self, engine, environment):
        _need(engine is not None and callable(getattr(engine, '_request', None))
              and callable(getattr(engine, 'inspect_container', None)),
              'engine_interface')
        self.engine = engine
        self.environment = _validated_environment(environment)

    def create(self, template):
        payload = build_payload(template, self.environment)
        name = template['container_name']
        path = '/containers/create?name=' + quote(name, safe='')
        result = self.engine._request('POST', path, payload, 201)
        _need(type(result) is dict and type(result.get('Id')) is str
              and HEX.fullmatch(result['Id']) is not None, 'create_response')
        return result['Id']

    def find_owned(self, name, owner):
        _need(type(name) is str and _NAME.fullmatch(name) is not None,
              'container_name')
        _need(type(owner) is str and OWNER.fullmatch(owner) is not None
              and name == 'dfcy-history-worker-' + owner, 'owner_id')
        filters = json.dumps({'label': [_WORKER_LABEL + '=' + owner],
                              'name': [name]}, separators=(',', ':'), sort_keys=True)
        query = urlencode({'all': '1', 'filters': filters})
        rows = self.engine._request('GET', '/containers/json?' + query, None, 200)
        _need(type(rows) is list, 'list_response')
        exact = []
        for row in rows:
            _need(type(row) is dict and type(row.get('Id')) is str
                  and HEX.fullmatch(row['Id']) is not None
                  and type(row.get('Names')) is list
                  and type(row.get('Labels')) is dict, 'list_entry')
            if ('/' + name in row['Names']
                    and row['Labels'].get(_WORKER_LABEL) == owner):
                exact.append(row['Id'])
        inspected = []
        for cid in exact:
            detail = self.inspect(cid)
            config = detail.get('Config') if type(detail) is dict else None
            labels = config.get('Labels') if type(config) is dict else None
            image = config.get('Image') if type(config) is dict else None
            _need(detail.get('Name') == '/' + name and
                  type(labels)is dict and labels.get(_WORKER_LABEL)==owner
                  and all(k==_WORKER_LABEL or v==''for k,v in labels.items()) and
                  type(image) is str and
                  re.fullmatch(r'sha256:[0-9a-f]{64}', image) is not None and
                  detail.get('Image') == image, 'owned_identity')
            inspected.append(cid)
        _need(len(inspected) <= 1, 'duplicate_owned_containers')
        return inspected[0] if inspected else None

    def inspect(self, cid):
        _need(type(cid) is str and HEX.fullmatch(cid) is not None,
              'container_id')
        result = self.engine.inspect_container(cid)
        _need(type(result) is dict and result.get('Id') == cid,
              'inspect_response')
        return result

    def inspect_network(self, network_id):
        _need(type(network_id)is str and HEX.fullmatch(network_id)is not None,'network_id')
        result=self.engine._request('GET','/networks/'+network_id,None,200)
        _need(type(result)is dict and result.get('Id')==network_id,'network_inspect_response')
        return result

    def start(self, cid):
        _need(type(cid) is str and HEX.fullmatch(cid) is not None,
              'container_id')
        # Exactly one request. Any timeout remains ambiguous and is propagated.
        return self.engine._request('POST', '/containers/' + cid + '/start',
                                    None, 204)
