"""One-shot, read-only admission check against the pinned writer capacity policy."""
import base64
import json
import subprocess


def capacity_preflight(owned_spec, engine, guard, *, runner=subprocess.run):
    from owned_worker_contract import validate_inspect, validate_spec
    validate_spec(owned_spec)
    spec = owned_spec
    if not callable(guard) or guard() is not True:
        raise ValueError("CAPACITY_GUARD_REQUIRED")
    before_raw = engine.inspect_container(spec["container_id"])
    validate_inspect(spec, before_raw)
    from child_runtime import CAPACITY_PROBE_SOURCE
    encoded_source = base64.b64encode(CAPACITY_PROBE_SOURCE.encode("utf-8")).decode("ascii")
    program = '''import base64,signal,sys
signal.alarm(10)
sys.path.insert(0,"/app")
import os
os.environ["DJANGO_SETTINGS_MODULE"]="cloud_prod_settings"
import django
django.setup()
from django.db import connections
exec(compile(base64.b64decode(SOURCE),"<pinned-capacity-probe>","exec"),globals())
connection=connections["default"]
try:
    with connection.cursor() as cursor:cursor.execute("SET SESSION MAX_EXECUTION_TIME=2000")
    connection.set_autocommit(False)
    with connection.cursor() as cursor:cursor.execute("START TRANSACTION READ ONLY")
    permit=capacity_available(connection)
    if permit is not True:raise RuntimeError("CAPACITY_NOT_AVAILABLE")
    print('{"business_rows_read":0,"db_writes":0,"permit":true}')
finally:
    try:connection.rollback()
    finally:connection.close()
'''.replace("SOURCE", repr(encoded_source))
    compile(program, "<owned-capacity-preflight>", "exec")
    try:
        result = runner(["docker", "exec", spec["container_id"], "python", "-I", "-B", "-c", program],
                        capture_output=True, text=True, timeout=15)
    except Exception as exc:
        raise ValueError("CAPACITY_PREFLIGHT_UNAVAILABLE") from exc
    if result.returncode != 0 or len(result.stdout.encode("utf-8")) > 4096:
        raise ValueError("CAPACITY_PREFLIGHT_UNAVAILABLE")
    try:
        metadata = json.loads(result.stdout)
    except Exception as exc:
        raise ValueError("CAPACITY_PREFLIGHT_OUTPUT_INVALID") from exc
    if metadata != {"business_rows_read": 0, "db_writes": 0, "permit": True}:
        raise ValueError("CAPACITY_PREFLIGHT_DENIED")
    after_raw = engine.inspect_container(spec["container_id"])
    try:
        validate_inspect(spec, after_raw)
    except Exception as exc:
        raise ValueError("OWNED_WORKER_CHANGED_DURING_PREFLIGHT") from exc
    if guard() is not True or after_raw != before_raw:
        raise ValueError("OWNED_WORKER_CHANGED_DURING_PREFLIGHT")
    return metadata

