"""Persistent, bounded child runtime for parent-supervised history batches."""
import json
import os
import re
import time
import signal
from contextlib import contextmanager

MAX_COMMAND = 16 * 1024
MAX_BATCHES = 4096
MAX_SECONDS = 900
MAX_BATCH_IO_SECONDS = 90
_HEX = re.compile(r"^[0-9a-f]{64}$")
_JOB = re.compile(r"^[0-9a-f]{32}$")

# Captured by both writer bootstraps; readonly source capture stays unchanged.
CAPACITY_PROBE_SOURCE = r'''
CAPACITY_LIVE_LOCK = 'dfcy-oss-capacity-v1-live'
CAPACITY_READY_PREFIX = 'dfcy-oss-capacity-v1-ready-'
CAPACITY_QUERY = ("SELECT IS_USED_LOCK(%s), "
    "IS_USED_LOCK(CONCAT(%s,FLOOR(UNIX_TIMESTAMP()/15))), "
    "IS_USED_LOCK(CONCAT(%s,FLOOR(UNIX_TIMESTAMP()/15)-1))")
CAPACITY_PARAMS = (CAPACITY_LIVE_LOCK, CAPACITY_READY_PREFIX, CAPACITY_READY_PREFIX)
def capacity_permit_matches(row):
    return (isinstance(row,(tuple,list)) and len(row)==3
            and type(row[0]) is int and row[0]>0
            and any(type(v) is int and v==row[0] for v in row[1:]))
def capacity_available(connection):
    try:
        with connection.cursor() as cursor:
            cursor.execute(CAPACITY_QUERY,CAPACITY_PARAMS)
            return capacity_permit_matches(cursor.fetchone())
    except TimeoutError:
        raise
    except Exception:
        return False
'''
exec(compile(CAPACITY_PROBE_SOURCE,'<pinned-db-capacity-policy>','exec'),globals())


@contextmanager
def _batch_io_deadline(seconds=None):
    if seconds is None:seconds=MAX_BATCH_IO_SECONDS
    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError('unexpected_existing_alarm')
    previous = signal.getsignal(signal.SIGALRM)
    def expired(*_):raise TimeoutError('batch_io_deadline')
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:yield
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,previous)


def _strict_json(raw):
    if type(raw) is not bytes or len(raw) > MAX_COMMAND or not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ValueError("invalid_command_frame")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result
    return json.loads(raw[:-1].decode("utf-8"), object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_constant")))


def _write(write, flush, value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    if len(raw) > MAX_COMMAND:
        raise ValueError("response_too_large")
    pos = 0
    while pos < len(raw):
        count = write(raw[pos:])
        if type(count) is not int or count <= 0 or count > len(raw) - pos:
            raise OSError("incomplete_parent_write")
        pos += count
    flush()


def run_session(plan, session_nonce, reader, write, flush, connection=None,
                *, guard_factory=None, ops_factory=None, batch_runner=None,
                monotonic=None, window_open=None, admission_open=None, capacity_check=None):
    """Run commands until finish or fail-closed uncertainty; return structured status."""
    guard = None
    owned_connection = connection
    pinned_driver = None
    acquired = False
    batches = 0
    started = (monotonic or time.monotonic)()
    status = "failed"
    exit_code = 1
    try:
        # The production environment gate precedes every optional Django import.
        from controller import validate_plan, plan_sha256
        validate_plan(plan)
        if type(session_nonce) is not str or not _HEX.fullmatch(session_nonce):
            raise ValueError("invalid_session_nonce")
        if os.environ.get("DJANGO_SETTINGS_MODULE") != "cloud_prod_settings":
            raise RuntimeError("production_settings_required")
        alive = getattr(reader, "alive", None)
        readline = getattr(reader, "readline", None)
        if not callable(alive) or not callable(readline):
            raise ValueError("invalid_parent_reader")
        if owned_connection is None:
            from django.db import connections
            owned_connection = connections["default"]
        if guard_factory is None:
            from database_guard import DatabaseGuard
            guard_factory = DatabaseGuard
        if ops_factory is None:
            from django_ops import DjangoOps
            ops_factory = DjangoOps
        if batch_runner is None:
            from batch import run_batch
            batch_runner = run_batch
        if capacity_check is None:
            capacity_check = lambda: capacity_available(owned_connection)
        if not callable(capacity_check):
            raise ValueError('capacity_check_required')
        guard = guard_factory(owned_connection, pipe_alive=alive)
        if guard.acquire() is not True:
            raise RuntimeError("database_guard_acquire_failed")
        acquired = True
        pinned_driver = getattr(owned_connection, "connection", None)
        if pinned_driver is None:
            raise RuntimeError("database_session_not_pinned")
        psha = plan_sha256(plan)
        _write(write, flush, {"v": 1, "kind": "child_ready", "plan_sha256": psha,
                              "session_nonce": session_nonce, "pid": os.getpid()})
        jobs = {j["scope"]["job_id"]: j for j in plan["jobs"]}
        used_nonces = set()
        last_cursors = {}
        if window_open is None:
            from database_guard import night_window, admission_window
            window_open = night_window
            if admission_open is None:admission_open=admission_window
        if admission_open is None:admission_open=window_open
        deadline = started + MAX_SECONDS
        while True:
            try:
                bounded_read = getattr(reader,'readline_until',None)
                raw = bounded_read(MAX_COMMAND+1,deadline) if callable(bounded_read) else readline(MAX_COMMAND+1)
            except Exception:
                if (monotonic or time.monotonic)() >= deadline:
                    status,exit_code='drained',0
                    break
                raise
            frame = _strict_json(raw)
            if alive() is not True:
                raise RuntimeError("pipelined_or_lost_parent")
            if type(frame) is not dict or type(frame.get("v")) is not int or frame["v"] != 1:
                raise ValueError("invalid_command")
            if frame.get("plan_sha256") != psha or frame.get("session_nonce") != session_nonce:
                raise ValueError("command_binding_mismatch")
            kind = frame.get("kind")
            if kind == "finish" and set(frame) == {"v", "kind", "plan_sha256", "session_nonce"}:
                status, exit_code = "finished", 0
                break
            if kind != "run_batch" or set(frame) != {"v", "kind", "plan_sha256", "session_nonce", "nonce", "job_id", "after_id"}:
                raise ValueError("invalid_command_shape")
            nonce, job_id, after_id = frame["nonce"], frame["job_id"], frame["after_id"]
            if type(nonce) is not str or not _HEX.fullmatch(nonce) or type(job_id) is not str or not _JOB.fullmatch(job_id) or type(after_id) is not int:
                raise ValueError("invalid_batch_identity")
            if nonce in used_nonces:
                raise ValueError("batch_nonce_reused_or_limit")
            job = jobs.get(job_id)
            if job is None:
                raise ValueError("job_not_in_plan")
            scope = dict(job["scope"])
            if not scope["min_id"] - 1 <= after_id <= scope["max_id"]:
                raise ValueError("cursor_out_of_scope")
            if job_id in last_cursors and after_id != last_cursors[job_id]:
                raise ValueError("cursor_does_not_match_confirmed_state")
            from receipt_channel import ChildChannel
            channel = ChildChannel(readline, write, flush, plan_sha256=psha, job_id=job_id,
                                   nonce=nonce, scope=scope, after_id=after_id)
            with _batch_io_deadline(10):
                capacity_ok = capacity_check() is True
                if alive() is not True or guard.held() is not True:
                    raise RuntimeError('admission_lost')
            if batches >= MAX_BATCHES or (monotonic or time.monotonic)() >= deadline or admission_open() is not True or window_open() is not True or not capacity_ok:
                result={'status':'waiting','last_safe_id':after_id,'rows':0,'changed':0,'verified':0}
                _write(write,flush,{'v':1,'kind':'batch_result','plan_sha256':psha,
                    'session_nonce':session_nonce,'nonce':nonce,'job_id':job_id,
                    'result':result,'journal':channel.summary(),'outcome':'not_started','draining':True})
                status,exit_code='drained',0
                break
            used_nonces.add(nonce)
            ops = ops_factory(scope, held=guard.held, window_open=window_open,
                              record_intent=lambda meta: channel.append("intent", meta),
                              record_receipt=lambda meta: channel.append("receipt", meta),
                              allow_cancelled=(job["source_status"] == "cancelled"),expected_status=job['source_status'])
            with _batch_io_deadline():
                result = batch_runner(scope, after_id, ops, apply=True, max_rows=10, max_bytes=33_554_432)
            summary = channel.summary()
            last_cursors[job_id] = summary["last_safe_id"]
            batches += 1
            healthy = result.get('status') in ('batch_complete','exhausted_observed') and not summary['pending_intents']
            draining = healthy and (batches >= MAX_BATCHES or (monotonic or time.monotonic)() >= deadline)
            _write(write, flush, {"v": 1, "kind": "batch_result", "plan_sha256": psha,
                                  "session_nonce": session_nonce, "nonce": nonce, "job_id": job_id,
                                  "result": result, "journal": summary,
                                  'outcome':'quiescent' if healthy else 'needs_reconciliation','draining':draining})
            if not healthy:
                raise RuntimeError("batch_outcome_uncertain")
            if draining:
                status,exit_code='drained',0
                break
    except Exception as exc:
        status = "failed"
        # Keep returned diagnostics fixed and metadata-only.
        exit_code = 1
        error = type(exc).__name__
    finally:
        if acquired:
            try:
                if guard.release() is not True:
                    status, exit_code = "needs_reconciliation", 2
            except Exception:
                status, exit_code = "needs_reconciliation", 2
        if owned_connection is not None and pinned_driver is not None and getattr(owned_connection, "connection", None) is pinned_driver:
            try:
                owned_connection.close()
            except Exception:
                status, exit_code = "needs_reconciliation", 2
    out = {"status": status, "exit_code": int(exit_code), "batches": batches}
    if status == "failed":
        out["error_type"] = locals().get("error", "RuntimeError")
    return out
