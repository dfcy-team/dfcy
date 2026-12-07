"""Fail-closed fixed-path request bridge for the V656 production runtime."""
import argparse
import hashlib
import json
import os
import pathlib
import re
import stat
import selectors
import time
import sys
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
RUNTIME = HERE / "v656_runtime.py"
BINDING = pathlib.Path("/opt/saas-collab/release-control/unified/ci-control/v656/runtime-binding.json")
CONTROL = BINDING.parent.parent
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
SHA64 = re.compile(r"[0-9a-f]{64}\Z")
RUN_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
ACTIONS = {"ready-v656": "ready", "deploy-v656": "deploy", "health-v656": "health", "rollback-v656": "rollback"}
FLAGS = {"run-id", "attempt", "control-sha", "manifest-sha256", "binding-sha256"}


def parse_request(argv):
    if not argv or argv[0] not in {*ACTIONS,'binding-v656'}:
        raise ValueError("unsupported operation")
    values = {}
    for item in argv[1:]:
        if not item.startswith("--") or item.count("=") != 1:
            raise ValueError("malformed option")
        key, value = item[2:].split("=", 1)
        if key not in FLAGS or key in values or not value:
            raise ValueError("unknown, duplicate, or empty option")
        values[key] = value
    required=FLAGS-{'binding-sha256'}if argv[0]=='binding-v656'else FLAGS
    if set(values) != required:
        raise ValueError("incomplete request")
    if not RUN_ID.fullmatch(values["run-id"]):
        raise ValueError("invalid run id")
    if values["attempt"] != "1":
        raise ValueError("attempt must be one")
    if not SHA40.fullmatch(values["control-sha"]):
        raise ValueError("invalid control sha")
    if not SHA64.fullmatch(values["manifest-sha256"]) or ('binding-sha256'in values and not SHA64.fullmatch(values["binding-sha256"])):
        raise ValueError("invalid sha256")
    return ('binding'if argv[0]=='binding-v656'else ACTIONS[argv[0]]), values


def read_binding(path, expected_sha):
    if path != BINDING or not path.is_absolute():
        raise ValueError("binding path is fixed")
    for directory in reversed(path.parents):
        info = os.lstat(directory)
        allowed={0}
        if not directory.is_relative_to(CONTROL) and info.st_uid!=0:
            import pwd
            allowed.add(pwd.getpwnam('dfcy01').pw_uid)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in allowed or stat.S_IMODE(info.st_mode) & 0o022:
            raise ValueError("binding directory ownership or mode")
        writable=subprocess.run(['sudo','-u','dfcy-ci','test','-w',str(directory)],capture_output=True,timeout=10)
        if writable.returncode not in (0,1) or writable.returncode==0:
            raise ValueError('CI-writable or unknown binding ancestor')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("binding ownership or mode")
        raw = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("binding size limit")
    finally:
        os.close(fd)
    if expected_sha is not None and hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("binding digest mismatch")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("binding must be an object")
    return value


def validate_binding(value, values):
    if type(value.get("official_run")) is not int or value["official_run"] != int(values["run-id"]):
        raise ValueError("official run mismatch")
    if value.get("control_sha") != values["control-sha"]:
        raise ValueError("control sha mismatch")
    if value.get("manifest_sha256") != values["manifest-sha256"]:
        raise ValueError("manifest sha mismatch")


def execute(action, values, runtime=None, token=None, service=None):
    binding = read_binding(BINDING, values["binding-sha256"])
    validate_binding(binding, values)
    if runtime is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("v656_runtime", RUNTIME)
        runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime)
    reviewed = runtime.load(str(BINDING), values["binding-sha256"])
    validate_binding(reviewed, values)
    if action in ('deploy','rollback'):
        if service is None:
            import importlib.util
            spec=importlib.util.spec_from_file_location('v656_service',HERE/'v656_service.py');service=importlib.util.module_from_spec(spec);spec.loader.exec_module(service)
        return service.execute(reviewed,action,str(BINDING),values['binding-sha256'],token)
    if token is None:return runtime.execute(action, reviewed)
    return runtime.execute(action, reviewed, token=token)


def registry_token(fd=0):
    """Only the fixed ready/deploy operations consume a bounded stdin secret."""
    deadline=time.monotonic()+30;raw=bytearray()
    with selectors.DefaultSelector()as ready:
        ready.register(fd,selectors.EVENT_READ)
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0 or not ready.select(remaining):raise ValueError('registry stdin timeout')
            data=os.read(fd,min(4096,16385-len(raw)))
            if not data:break
            raw.extend(data)
            if len(raw)>16384:raise ValueError('registry stdin limit')
    if not raw or any(c in raw for c in (0,10,13)):raise ValueError('invalid registry stdin')
    return bytes(raw)


def main(argv=None):
    argv = list(os.sys.argv[1:] if argv is None else argv)
    if not argv:
        raise ValueError("operation required")
    action, values = parse_request(argv)
    if action=='binding':
        try:binding=read_binding(BINDING,None)
        except FileNotFoundError:
            print(json.dumps({'status':'RUNTIME_BINDING_NOT_AVAILABLE'}));return
        validate_binding(binding,values)
        pin=hashlib.sha256(BINDING.read_bytes()).hexdigest()
        import importlib.util
        spec=importlib.util.spec_from_file_location('v656_runtime',RUNTIME);runtime=importlib.util.module_from_spec(spec);spec.loader.exec_module(runtime)
        reviewed=runtime.load(str(BINDING),pin);validate_binding(reviewed,values)
        print(json.dumps({'status':'RUNTIME_BINDING_AVAILABLE','source_sha':reviewed['source'],'official_run_id':int(values['run-id']),'attempt':1,'control_sha':values['control-sha'],'manifest_sha256':values['manifest-sha256'],'backend_image_id':reviewed['candidate_config_images']['backend'],'frontend_image_id':reviewed['candidate_config_images']['frontend'],'binding_sha256':pin},sort_keys=True));return
    token=registry_token()if action in ('ready','deploy')else None
    try:execute(action, values, token=token)
    finally:token=None
    statuses={'ready':'ARTIFACT_READY_NOT_DEPLOYED','deploy':'RUNTIME_SWITCHED_PENDING_DATA_UI_LEDGER','health':'RUNTIME_HEALTHY','rollback':'PARENT_APPLICATION_RESTORED_NO_REVERSE_MIGRATION'}
    print(json.dumps({'status':statuses[action],'source_sha':'84bd0f9a01e8f0e484625b0fe0ec5014e7deee14','official_run_id':int(values['run-id']),'attempt':1,'control_sha':values['control-sha'],'manifest_sha256':values['manifest-sha256'],'binding_sha256':values['binding-sha256']},sort_keys=True))


if __name__ == "__main__":
    main()
