"""Immutable image pull and rendered Compose admission for V656."""
import base64
import hashlib
import json
import os
import re
import stat
import tempfile

SOURCE = "84bd0f9a01e8f0e484625b0fe0ec5014e7deee14"
REF = re.compile(r"[A-Za-z0-9._:/-]+@sha256:[0-9a-f]{64}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")


def need(ok, message):
    if not ok:
        raise ValueError(message)


def _service_contract(c, parent):
    services = c["parent_app_services"] if parent else c["app_services"]
    refs = c["parent_refs"] if parent else c["candidate_refs"]
    images = c["parent_images"] if parent else c["candidate_images"]
    need(len(services) == (13 if parent else 16) and len(set(services)) == len(services), "service count/uniqueness")
    need(set(refs) == set(services) and set(images) == set(services), "complete image map")
    need(len(c["protected_roles"]) == 4, "protected role count")
    compose_files = c["parent_compose_files"] if parent else c["compose_files"]
    need(len(compose_files) == (96 if parent else 98), "frozen Compose chain length")
    if not parent:
        need([os.path.basename(x) for x in compose_files[-3:]] ==
             ["production-inventory-v656.yml", "production-sales-exports-v656.yml", "production-images-v656.json"], "V656 overlay chain")
    else:need(os.path.basename(compose_files[-1]) == 'production-parent-images-v629.json', 'parent persistent image pins')
    need(c['compose_files'][:-3] == c['parent_compose_files'][:-1], 'original95 chain preserved exactly')
    protected_refs = c["protected_refs"]
    need(set(c["protected_roles"]) <= set(protected_refs), "protected image refs missing")
    need(len(set(refs.values())) == 2, "exactly two immutable application refs required")
    for ref in refs.values():
        need(REF.fullmatch(ref) is not None, "mutable or malformed image reference")
    for image in images.values():
        need(IMAGE_ID.fullmatch(image) is not None, "malformed local image ID")
    for role in c["protected_roles"]:
        need(REF.fullmatch(protected_refs[role]) is not None or IMAGE_ID.fullmatch(protected_refs[role]) is not None, "protected image reference must be immutable")
    return services, refs, images



def oci_identity(c, role):
    need(isinstance(c.get('oci_image_proofs'), dict) and role in c['oci_image_proofs'], 'OCI proofs required')
    proof = c['oci_image_proofs'][role]
    def unique(pairs):
        result = {}
        for key, value in pairs:
            need(key not in result, 'duplicate OCI JSON key')
            result[key] = value
        return result
    def decode(key):
        need(isinstance(proof[key], str) and 0 < len(proof[key]) <= 1400000, 'encoded OCI bound')
        raw = base64.b64decode(proof[key], validate=True)
        need(0 < len(raw) <= 1048576, 'OCI proof size')
        return json.loads(raw, object_pairs_hook=unique), 'sha256:' + hashlib.sha256(raw).hexdigest()
    index, index_id = decode('index_b64')
    child, child_id = decode('manifest_b64')
    need(index.get('schemaVersion') == 2 and child.get('schemaVersion') == 2, 'OCI schema')
    matches = [m for m in index.get('manifests', []) if m.get('platform', {}).get('os') == 'linux' and m.get('platform', {}).get('architecture') == 'amd64']
    need(len(matches) == 1 and matches[0]['digest'] == child_id, 'unique amd64 child digest')
    descriptor = matches[0]
    need(descriptor.get('platform') == {'os': 'linux', 'architecture': 'amd64'}, 'exact platform')
    need(index.get('mediaType') == 'application/vnd.oci.image.index.v1+json', 'index media type')
    need(child.get('mediaType') == descriptor.get('mediaType') == 'application/vnd.oci.image.manifest.v1+json', 'child media type')
    need(descriptor.get('size') == len(base64.b64decode(proof['manifest_b64'], validate=True)), 'child size')
    config = child.get('config', {})
    need(config.get('mediaType') == 'application/vnd.oci.image.config.v1+json' and type(config.get('size')) is int and 0 < config['size'] <= 1048576, 'config descriptor')
    config_id = child.get('config', {}).get('digest')
    need(isinstance(config_id, str) and IMAGE_ID.fullmatch(config_id), 'OCI config digest')
    need(c['candidate_refs'][role].split('@')[1] == index_id == c['candidate_images'][role], 'OCI index binding')
    need(c['candidate_platform_images'][role] == child_id and c['candidate_config_images'][role] == config_id, 'OCI child/config binding')
    return index_id, child_id, config_id


def verify_daemon(c, role, runner, env=None):
    index_id, child_id, config_id = oci_identity(c, role)
    ref = c['candidate_refs'][role]
    def record(args):
        rows = json.loads(runner(args, timeout=30, **({'env': env} if env is not None else {})))
        need(isinstance(rows, list) and len(rows) == 1, 'image inspect cardinality')
        return rows[0]
    default = record(['docker', 'image', 'inspect', ref])
    platform = record(['docker', 'image', 'inspect', '--platform', 'linux/amd64', ref])
    need(default.get('Id') == index_id and default.get('Descriptor', {}).get('digest') == index_id, 'daemon index identity')
    need(ref in default.get('RepoDigests', []), 'daemon repo digest mismatch')
    need(platform.get('Id') == child_id and platform.get('Descriptor', {}).get('digest') == child_id, 'daemon platform identity')
    need(platform.get('Architecture') == 'amd64' and platform.get('Os') == 'linux', 'daemon platform architecture')
    need((platform.get('Config', {}).get('Labels') or {}).get('org.opencontainers.image.revision') == SOURCE, 'image source revision mismatch')
    return index_id, child_id, config_id


def pull_and_verify(c, token_bytes, runner):
    """Pull two pinned candidate refs, verify daemon identity, and erase auth config."""
    _, refs, images = _service_contract(c, parent=False)
    token = token_bytes.encode() if isinstance(token_bytes, str) else token_bytes
    need(isinstance(token, bytes) and 0 < len(token) <= 16384 and b"\0" not in token, "invalid registry token")
    user = c.get("registry_user", "")
    need(isinstance(user, str) and USER.fullmatch(user), "invalid registry user")
    unique_refs = sorted(set(refs.values()))
    need(len(unique_refs) == 2, "candidate refs must resolve to backend/frontend pair")
    with tempfile.TemporaryDirectory(prefix="v656-docker-config-") as config:
        info = os.stat(config, follow_symlinks=False)
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
             "temporary Docker config ownership/mode")
        env = {"DOCKER_CONFIG": config}
        try:
            runner(["docker", "login", "ghcr.io", "--username", user, "--password-stdin"],
                   input=token, timeout=60, env=env)
            for ref in unique_refs:
                runner(["docker", "pull", ref], timeout=900, env=env)
            for ref in unique_refs:
                role = 'frontend' if ref == refs['frontend'] else 'backend'
                verify_daemon(c, role, runner, env)
        finally:
            # TemporaryDirectory removes any docker credential/config material on all paths.
            pass
    return {"candidate_refs": unique_refs, "candidate_image_ids": sorted(set(images.values()))}


def verify_rendered(c, compose_argv, runner, parent=False):
    """Validate Compose's rendered JSON against exact approved service/image maps."""
    if not isinstance(compose_argv, (list, tuple)) or not compose_argv or any(not isinstance(x, str) for x in compose_argv):
        raise ValueError("fixed Compose argv required")
    services, refs, _ = _service_contract(c, parent)
    expected = dict(refs)
    protected_services = c.get("protected_services", c["protected_roles"])
    for service in protected_services:
        expected[service] = c["protected_refs"][service]
    allow = set(c["parent_rendered_services"] if parent else c["rendered_services"])
    need(set(services) <= allow and set(expected) <= allow, "rendered service allowlist incomplete")
    compose_files = c["parent_compose_files"] if parent else c["compose_files"]
    expected_env = c["parent_env_file"] if parent else c["env_file"]
    need("--env-file" in compose_argv and compose_argv[compose_argv.index("--env-file") + 1] == expected_env,
         "Compose env-file identity")
    supplied_files = [compose_argv[i + 1] for i, token in enumerate(compose_argv[:-1]) if token == "-f"]
    need(supplied_files == compose_files, "Compose file chain identity")
    raw = runner([*compose_argv, "config", "--format", "json"], timeout=60)
    rendered = json.loads(raw)
    actual = rendered.get("services")
    need(isinstance(actual, dict) and set(actual) == allow, "unexpected rendered Compose service set")
    for service, ref in expected.items():
        need(actual[service].get("image") == ref, "rendered image mismatch: " + service)
        if not parent and service in services:
            need(actual[service].get('platform') == 'linux/amd64', 'candidate platform must be linux/amd64: ' + service)
    # Any explicitly approved non-app service must be non-running one-shot migration only.
    extras = allow - set(expected)
    need(extras <= {"migrate"}, "unapproved rendered service")
    if 'migrate' in extras:
        need(actual['migrate'].get('image') == refs['backend'], 'migration image differs from backend')
        need(actual['migrate'].get('restart', 'no') == 'no', 'migration must be one-shot')
    config_sha = hashlib.sha256(json.dumps(rendered, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"rendered_services": sorted(allow), "compose_sha256": config_sha, "parent": bool(parent)}
