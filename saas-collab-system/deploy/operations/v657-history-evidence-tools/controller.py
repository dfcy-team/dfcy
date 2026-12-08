"""Pure durable one-step controller for selective replenishment history work."""
import copy
import hashlib
import json
import re

from batch import _validate_scope

HEX = re.compile(r"^[0-9a-f]{64}$")
UUID = re.compile(r"^[0-9a-f]{32}$")
PLAN_FORMAT = "replenishment-selective-history-plan.v1"
PLAN_KEYS = {"format", "application_image", "backend_id", "inventory_sha256",
             "backup_success_sha256", "baseline_sha256", "code_sha256", "jobs"}


class ControllerError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256(value):
    return hashlib.sha256(value).hexdigest()


def plan_sha256(plan):
    validate_plan(plan)
    return sha256(canonical(plan))


def _hash(value, name):
    if type(value) is not str or not HEX.fullmatch(value):
        raise ControllerError("invalid " + name)


def validate_plan(plan):
    if type(plan) is not dict or set(plan) != PLAN_KEYS or plan.get("format") != PLAN_FORMAT:
        raise ControllerError("invalid plan shape or format")
    if type(plan["application_image"]) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", plan["application_image"]):
        raise ControllerError("invalid application_image")
    if type(plan["backend_id"]) is not str or not HEX.fullmatch(plan["backend_id"]):
        raise ControllerError("invalid backend_id")
    for k in ("inventory_sha256", "backup_success_sha256", "baseline_sha256"):
        _hash(plan[k], k)
    if type(plan["code_sha256"]) is not dict or not plan["code_sha256"]:
        raise ControllerError("invalid code_sha256")
    for name, digest in plan["code_sha256"].items():
        if type(name) is not str or not name.endswith(".py") or "/" in name or "\\" in name:
            raise ControllerError("invalid code map filename")
        _hash(digest, "code hash")
    if type(plan["jobs"]) is not list or not plan["jobs"]:
        raise ControllerError("jobs must be nonempty")
    seen = set()
    for job in plan["jobs"]:
        if type(job) is not dict or set(job) != {"scope", "source_status", "primary_keys_sha256", "immutable_sha256", "semantic_sha256"}:
            raise ControllerError("invalid job shape")
        try: _validate_scope(job["scope"])
        except Exception as exc: raise ControllerError("invalid job scope") from exc
        if job["scope"]["rows"] <= 0 or job["scope"]["job_id"] in seen:
            raise ControllerError("empty or duplicate job")
        seen.add(job["scope"]["job_id"])
        if job["source_status"] not in ("completed", "expired", "cancelled"):
            raise ControllerError("invalid source status")
        _hash(job["primary_keys_sha256"], "primary_keys_sha256")
        _hash(job["immutable_sha256"], "immutable_sha256")
        _hash(job['semantic_sha256'], 'semantic_sha256')


def initial_state(plan):
    validate_plan(plan)
    return {"plan_sha256": sha256(canonical(plan)), "jobs": {
        j["scope"]["job_id"]: {"cursor": j["scope"]["min_id"] - 1, "verified_rows": 0,
        "changed_rows": 0, "status": "ready", "proof": None} for j in plan["jobs"]},
        "restore_verified": False, "inflight": None,
        "status": "ready", "post_migration_full_backup_verified": False}


def _check_state(plan, state):
    if type(state) is not dict or state.get("plan_sha256") != sha256(canonical(plan)):
        raise ControllerError("state plan binding mismatch")
    if (state.get('restore_verified') is not False or
            state.get('post_migration_full_backup_verified') is not False):
        raise ControllerError('unproven recovery or post-migration backup claim')
    expected = {j["scope"]["job_id"] for j in plan["jobs"]}
    if type(state.get("jobs")) is not dict or set(state["jobs"]) != expected:
        raise ControllerError("state job set mismatch")
    for job in plan["jobs"]:
        scope = job["scope"]; item = state["jobs"][scope["job_id"]]
        if type(item) is not dict: raise ControllerError("invalid job state")
        cur, rows, changed = item.get("cursor"), item.get("verified_rows"), item.get("changed_rows")
        if type(cur) is not int or not scope["min_id"] - 1 <= cur <= scope["max_id"] or type(rows) is not int or not 0 <= rows <= scope["rows"] or type(changed) is not int or not 0 <= changed <= rows:
            raise ControllerError("invalid job counters")
        status = item.get("status")
        proof = item.get("proof")
        if status == "verified":
            if cur != scope["max_id"] or rows != scope["rows"] or not _valid_proof(proof, plan, job):
                raise ControllerError("verified state lacks matching independent proof")
        elif status not in ("ready", "waiting", "running") or proof is not None:
            raise ControllerError("invalid unverified job state")


def _valid_proof(proof, plan, job):
    if type(proof) is not dict:
        return False
    rows = job["scope"]["rows"]
    return (proof.get("status") == "verified" and proof.get("plan_sha256") == sha256(canonical(plan))
        and proof.get("job_id") == job["scope"]["job_id"]
        and type(proof.get("source_rows")) is int and proof["source_rows"] == rows
        and type(proof.get("target_rows")) is int and proof["target_rows"] == rows
        and all(type(proof.get(k)) is int and proof[k] == 0 for k in ("schema_diff_count", "constraint_violations", "mismatched_chunks"))
        and proof.get("primary_keys_sha256") == job["primary_keys_sha256"]
        and proof.get("immutable_sha256") == job["immutable_sha256"]
        and proof.get('semantic_sha256') == job['semantic_sha256']
        and proof.get("read_only") is True)


def _save(ops, state):
    ack = ops.save(state)
    if ack != sha256(canonical(state)):
        raise ControllerError("durable state acknowledgement mismatch")


def advance(plan, state, ops, nonce_factory):
    """Perform at most one child action, guarded by acknowledged durable state."""
    validate_plan(plan); state = copy.deepcopy(state); _check_state(plan, state)
    if state.get("inflight") is not None or state.get("status") == "needs_reconciliation":
        return state
    psha = sha256(canonical(plan))
    if ops.authorized(psha) is not True or ops.held() is not True:
        state["status"] = "waiting"; return state
    admission = ops.admission(plan)
    expected_adm = {"status": "verified", "plan_sha256": psha, "backup_success_sha256": plan["backup_success_sha256"],
      "baseline_sha256": plan["baseline_sha256"], "application_image": plan["application_image"], "backend_id": plan["backend_id"]}
    if type(admission) is not dict or admission != expected_adm:
        state["status"] = "blocked"; return state
    entry = next((j for j in plan["jobs"] if state["jobs"][j["scope"]["job_id"]]["status"] != "verified"), None)
    if entry is None:
        state["status"] = "migration_finished_post_backup_required"
        state["post_migration_full_backup_verified"] = False; state["restore_verified"] = False
        return state
    job_id = entry["scope"]["job_id"]; js = state["jobs"][job_id]
    verify = js["cursor"] == entry["scope"]["max_id"] and js["verified_rows"] == entry["scope"]["rows"]
    action = "verify_job" if verify else "run_batch"
    if verify:
        try:
            prepared = ops.prepare_verification(entry)
        except Exception:
            state['status'] = 'needs_reconciliation'
            try: _save(ops, state)
            except Exception: pass
            return state
        if prepared is not True:
            state['status'] = 'waiting'
            return state
    if action == "run_batch" and ops.window_open() is not True:
        state["status"] = "waiting"; return state
    if action == "run_batch":
        prepare_batch = getattr(ops, "prepare_batch", None)
        if callable(prepare_batch):
            try:
                prepared = prepare_batch(entry, js["cursor"])
            except Exception:
                state["inflight"] = None; state["status"] = "needs_reconciliation"
                try: _save(ops, state)
                except Exception: pass
                return state
            if prepared is not True:
                state["inflight"] = None; state["status"] = "waiting"
                try: _save(ops, state)
                except Exception: state["status"] = "needs_reconciliation"
                return state
    nonce = nonce_factory()
    if type(nonce) is not str or not HEX.fullmatch(nonce): raise ControllerError("invalid nonce")
    intent = {"job_id": job_id, "nonce": nonce, "action": action, "before_cursor": js["cursor"]}
    state["inflight"] = intent; state["status"] = "running"
    try: _save(ops, state)
    except Exception: return state
    try:
        launch_ok = (ops.authorized(psha) is True and ops.held() is True
                     and (ops.verify_prepare_window() is True if verify else ops.window_open() is True))
    except Exception:
        launch_ok = False
    if not launch_ok:
        state["inflight"] = None; state["status"] = "waiting"
        try: _save(ops, state)
        except Exception: state["inflight"] = intent; state["status"] = "needs_reconciliation"
        return state
    try:
        result = ops.verify_job(entry, nonce) if verify else ops.run_batch(entry, js["cursor"], nonce)
    except Exception:
        state["status"] = "needs_reconciliation"; return state
    if verify:
        not_started = {'status':'verification_not_started','job_id':job_id,
                       'nonce':nonce,'exec_started':False}
        if type(result)is dict and result==not_started and type(result.get('exec_started'))is bool:
            state['inflight']=None;state['status']='waiting'
            try: _save(ops,state)
            except Exception: state['inflight']=intent;state['status']='needs_reconciliation'
            return state
        proof = result
        if not _valid_proof(proof, plan, entry):
            state["status"] = "needs_reconciliation"; return state
        js["status"] = "verified"; js["proof"] = copy.deepcopy(proof)
        state["inflight"] = None
        state["status"] = "migration_finished_post_backup_required" if all(x["status"] == "verified" for x in state["jobs"].values()) else "ready"
        try: _save(ops, state)
        except Exception: state["inflight"] = intent; state["status"] = "needs_reconciliation"
        return state
    wrapper = result
    try:
        journal = wrapper["journal"]; batch = wrapper["result"]
        if journal["plan_sha256"] != psha or journal["job_id"] != job_id or journal["nonce"] != nonce: raise ValueError()
        ackrows, changes, safe = journal["acknowledged_rows"], journal["changed_rows"], journal["last_safe_id"]
        if type(ackrows) is not int or not 0 <= ackrows <= 10 or type(changes) is not int or not 0 <= changes <= ackrows or type(safe) is not int or journal["pending_intents"] != 0: raise ValueError()
        if batch.get("status") == "readonly_batch_observed":
            if safe != js["cursor"]: raise ValueError()
            if ackrows != 0 or changes != 0 or batch.get("verified") != 0: raise ValueError()
            state["inflight"] = None; state["status"] = "ready"
            try: _save(ops, state)
            except Exception: state["inflight"] = intent; state["status"] = "needs_reconciliation"
            return state
        if batch.get("verified") != ackrows or batch.get("changed") != changes or batch.get("last_safe_id") != safe: raise ValueError()
        if ackrows and (type(journal.get("last_ack_sha256")) is not str or not HEX.fullmatch(journal["last_ack_sha256"])): raise ValueError()
        if batch.get("status") not in ("batch_complete", "exhausted_observed", "waiting", "blocked"): raise ValueError()
        if ackrows == 0:
            if safe != js["cursor"]: raise ValueError()
        elif safe <= js["cursor"] or safe > entry["scope"]["max_id"]:
            raise ValueError()
        if js["verified_rows"] + ackrows > entry["scope"]["rows"]: raise ValueError()
        if batch['status'] == 'exhausted_observed' and (safe != entry['scope']['max_id'] or
                js['verified_rows'] + ackrows != entry['scope']['rows']): raise ValueError()
    except Exception:
        state["status"] = "needs_reconciliation"; return state
    js["cursor"] = safe; js["verified_rows"] += ackrows; js["changed_rows"] += changes
    state["inflight"] = None; state["status"] = "waiting" if batch["status"] in ("waiting", "blocked") else "ready"
    try: _save(ops, state)
    except Exception: state["inflight"] = intent; state["status"] = "needs_reconciliation"
    return state
