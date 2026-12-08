"""Read-only admission contract for the reviewed fourteen-role deployment."""

ROLES = frozenset({
    'backend', 'celery', 'celery-background', 'celery-history', 'celery-control',
    'celery-flash', 'celery-flash-control', 'celery-flash-notify', 'celery-beat',
    'celery-finance-summary', 'celery-warehouse-orders', 'celery-credentials',
    'celery-video-v447-v3', 'cost-worker',
})
FLAGS = ('TIKTOK_VIDEO_EVIDENCE_STORAGE_ALIAS', 'PAYMENT_VOUCHER_STORAGE_ALIAS')
ALIASES = dict.fromkeys(FLAGS, 'raw_oss')
SPECIAL_CONTAINER_NAMES = {'cost-worker': '/production-celery-cost-1'}


def _valid_image(image):
    return (isinstance(image, str) and len(image) == 71 and image.startswith('sha256:')
            and all(char in '0123456789abcdef' for char in image[7:]))


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or set(manifest) != ROLES:
        raise RuntimeError('ROLE_SCOPE_INCOMPLETE')
    for role, binding in manifest.items():
        if not isinstance(binding, dict) or set(binding) != {'image', 'aliases'}:
            raise RuntimeError('ROLE_BINDING_INVALID')
        if not _valid_image(binding.get('image')):
            raise RuntimeError('ROLE_IMAGE_INVALID')
        if binding.get('aliases') != ALIASES:
            raise RuntimeError('ROLE_WRITE_FLAGS_INCOMPLETE')


def _container_name(role):
    return SPECIAL_CONTAINER_NAMES.get(role, '/production-' + role + '-1')


def validate_runtime(manifest, containers):
    """Validate supplied snapshots only; performs no Docker or host access."""
    validate_manifest(manifest)
    if not isinstance(containers, (list, tuple)):
        raise RuntimeError('ROLE_RUNTIME_SCOPE_INVALID')
    actual = {}
    for container in containers:
        if not isinstance(container, dict):
            raise RuntimeError('ROLE_RUNTIME_SCOPE_INVALID')
        config = container.get('Config')
        if not isinstance(config, dict):
            raise RuntimeError('ROLE_RUNTIME_SCOPE_INVALID')
        labels = config.get('Labels')
        if not isinstance(labels, dict):
            raise RuntimeError('ROLE_RUNTIME_SCOPE_INVALID')
        role = labels.get('com.docker.compose.service')
        if not isinstance(role, str) or role not in ROLES or role in actual:
            raise RuntimeError('ROLE_RUNTIME_SCOPE_INVALID')
        if container.get('Name') != _container_name(role):
            raise RuntimeError('ROLE_CONTAINER_CHANGED')
        state = container.get('State')
        if not isinstance(state, dict) or state.get('Running') is not True:
            raise RuntimeError('ROLE_NOT_RUNNING')
        env = config.get('Env')
        if not isinstance(env, (list, tuple)) or any(not isinstance(item, str) for item in env):
            raise RuntimeError('ROLE_RUNTIME_BINDING_CHANGED')
        env_values = {}
        for item in env:
            if '=' in item:
                key, value = item.split('=', 1)
                if key in FLAGS:
                    if key in env_values:
                        raise RuntimeError('ROLE_RUNTIME_BINDING_CHANGED')
                    env_values[key] = value
        actual[role] = {
            'image': container.get('Image'),
            'aliases': {flag: env_values.get(flag, '') for flag in FLAGS},
        }
    if set(actual) != ROLES:
        raise RuntimeError('ROLE_RUNTIME_SCOPE_INVALID')
    if actual != manifest:
        raise RuntimeError('ROLE_RUNTIME_BINDING_CHANGED')
