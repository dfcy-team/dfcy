"""Read-only source-baseline proof bound to the independently owned worker."""
import hashlib
import json
import re
import copy

from owned_worker_contract import validate_spec


FORMAT = "replenishment-owned-target-host.v1"
WRAPPER_FORMAT = "owned-replenishment-source-baseline.v1"
RECEIPT_FORMAT = "replenishment-source-baseline-receipt.v1"
REGISTRY_ROOT = "/opt/saas-collab/production/.replenishment-owned-migration-v1/target-verification"
LOCK_PATHS = [
    "/var/lock/dfcy-production-deploy.lock",
    "/opt/saas-collab/production/.paired-daily-v1/controller.lock",
]
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")

# Fixed identities; release-specific manifests pin their current content hashes.
APPLICATION_FILES = {
    "apps/sales_management/operating.py",
    "apps/supply_chain/django_evidence.py",
    "apps/supply_chain/evidence_codec.py",
    "apps/supply_chain/job_evidence.py",
    "apps/supply_chain/raw_adapter.py",
    "apps/supply_chain/replenishment.py",
    "apps/supply_chain/replenishment_jobs.py",
    "apps/supply_chain/snapshot_payload.py",
}
CODE_FILES = {
    "atomic_metadata.py", "baseline.py", "baseline_django.py", "batch.py",
    "database_guard.py", "django_ops.py", "engine_client.py",
    "exec_guardian.py", "guardian_runtime.py", "pipe_input.py",
    "selective_transform.py",
}
MANIFEST_KEYS = {
    "format", "inventory_sha256", "backend", "code_sha256",
    "application_files", "allow_cancelled", "registry_root",
    "execution_contract", "compatibility_sha256", "lock_paths",
}


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _sha(value):
    return type(value) is str and HEX64.fullmatch(value) is not None


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise ValueError("canonical_json") from None


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _validate_entry(entry):
    _need(type(entry) is dict and set(entry) in ({"scope", "source_status"}, {"scope", "source_status", "primary_keys_sha256", "immutable_sha256", "semantic_sha256"}), "entry_shape")
    scope = entry["scope"]
    _need(type(scope) is dict and set(scope) == {
        "job_id", "tenant_id", "country_id", "min_id", "max_id", "rows"
    }, "entry_scope")
    _need(type(scope["job_id"]) is str and HEX32.fullmatch(scope["job_id"]), "entry_job_id")
    for key in ("tenant_id", "country_id", "min_id", "max_id", "rows"):
        _need(type(scope[key]) is int and scope[key] > 0, "entry_scope_integer")
    _need(scope["min_id"] <= scope["max_id"] <= 2**63 - 1, "entry_scope_bounds")
    _need(scope["rows"] <= scope["max_id"] - scope["min_id"] + 1, "entry_scope_rows")
    _need(type(entry["source_status"]) is str and entry["source_status"] in
          ("completed", "expired"), "entry_status")
    if len(entry)==5:
        for key in ("primary_keys_sha256","immutable_sha256","semantic_sha256"):
            _need(_sha(entry[key]), "entry_hash")
    return True


def validate_target_manifest(manifest):
    """Validate actual target identity, then reuse the exact owned-source pin schema."""
    _need(type(manifest) is dict and set(manifest) == MANIFEST_KEYS, "manifest_shape")
    _need(manifest["format"] == FORMAT, "manifest_format")
    _need(_sha(manifest["inventory_sha256"]), "manifest_inventory")
    _need(manifest["allow_cancelled"] is False, "manifest_cancelled")
    _need(manifest["registry_root"] == REGISTRY_ROOT, "manifest_registry")
    _need(type(manifest["lock_paths"]) is list and manifest["lock_paths"] == LOCK_PATHS,
          "manifest_lock_paths")
    _need(_sha(manifest["compatibility_sha256"]), "manifest_compatibility")
    app = manifest["application_files"]
    _need(type(app) is dict and set(app) == APPLICATION_FILES
          and all(_sha(value) for value in app.values()), "manifest_application_files")
    code = manifest["code_sha256"]
    _need(type(code) is dict and set(code) == CODE_FILES
          and all(_sha(value) for value in code.values()), "manifest_code_files")

    spec = manifest["execution_contract"]
    _need(validate_spec(spec) is True, "manifest_execution_contract")
    backend = manifest["backend"]
    _need(type(backend) is dict and set(backend) == {"id", "image", "generation"}
          and backend == {
              "id": spec["container_id"],
              "image": spec["image"],
              "generation": spec["generation"],
          }, "manifest_backend")
    _canonical(manifest)
    return True


validate_manifest = validate_target_manifest

def _validate_receipt(manifest, entry, receipt, expected_sha256):
    _need(type(receipt) is dict and receipt.get("format") == RECEIPT_FORMAT,
          "source_receipt_format")
    _need(_sha(expected_sha256)
          and hashlib.sha256(_canonical(receipt)).hexdigest() == expected_sha256,
          "source_receipt_sha256")
    _need(receipt.get("inventory_sha256") == manifest["inventory_sha256"], "receipt_inventory")
    _need(receipt.get("source_status") == entry["source_status"], "receipt_status")
    baseline = receipt.get("baseline")
    _need(type(baseline) is dict and baseline.get("scope") == entry["scope"], "receipt_scope")
    _need(type(baseline.get("rows")) is int
          and baseline["rows"] == entry["scope"]["rows"], "receipt_rows")
    _need(receipt.get("read_only") is True, "receipt_read_only")
    _need(receipt.get("migration_started") is False, "receipt_migration_started")
    _need(receipt.get("restore_verified") is False, "receipt_restore_verified")
    _need(receipt.get("capture_manifest_sha256") == _digest(manifest), "receipt_manifest")
    _need(type(receipt.get("nonce")) is str and HEX64.fullmatch(receipt["nonce"]),
          "receipt_nonce")
    _need(type(receipt.get("exec_id")) is str and HEX64.fullmatch(receipt["exec_id"]),
          "receipt_exec_id")
    _need(type(receipt.get("envelope")) is dict, "receipt_envelope")
    return receipt["nonce"]


def _validate_ticket(ticket, manifest, receipt, nonce):
    keys = {
        "version", "plan_sha256", "nonce", "exec_id", "container_id", "image",
        "container_started_at", "command_sha256", "lock_witnesses",
    }
    _need(type(ticket) is dict and set(ticket) == keys, "guardian_ticket_shape")
    backend = manifest["backend"]
    _need(type(ticket["version"]) is int and ticket["version"] == 1,
          "guardian_ticket_version")
    _need(ticket["nonce"] == nonce and ticket["exec_id"] == receipt["exec_id"],
          "guardian_ticket_nonce")
    _need(ticket["container_id"] == backend["id"] and ticket["image"] == backend["image"]
          and ticket["container_started_at"] == backend["generation"][0],
          "guardian_ticket_worker")
    _need(ticket["plan_sha256"] == receipt.get("execution_sha256")
          and ticket["command_sha256"] == receipt.get("command_sha256"),
          "guardian_ticket_execution")
    witnesses = ticket["lock_witnesses"]
    _need(type(witnesses) is list and len(witnesses) == 2, "guardian_lock_witnesses")
    _need(all(type(item) is dict and set(item) == {"path", "dev", "ino"}
              for item in witnesses), "guardian_lock_witness_shape")
    _need([item["path"] for item in witnesses] == LOCK_PATHS, "guardian_lock_paths")
    identities = []
    for item in witnesses:
        _need(type(item["dev"]) is int and item["dev"] >= 0
              and type(item["ino"]) is int and item["ino"] > 0, "guardian_lock_identity")
        identities.append((item["dev"], item["ino"]))
    _need(identities[0] != identities[1], "guardian_locks_not_distinct")
    return True


def verify_target(root, manifest, entry, record, verify_execution, read_ticket):
    """Verify receipt bytes, actual guardian execution, and its two lock witnesses."""
    validate_target_manifest(manifest)
    _validate_entry(entry)
    _need(type(record) is dict, "target_record_shape")
    receipt = record
    nonce = _validate_receipt(manifest, entry, receipt, _digest(receipt))
    _need(callable(verify_execution) and callable(read_ticket), "proof_callbacks")

    try:
        verified = verify_execution(root, copy.deepcopy(manifest),
                                    copy.deepcopy(entry), copy.deepcopy(receipt))
    except Exception:
        raise ValueError("execution_verifier_error") from None
    _need(verified is True, "execution_verification")

    try:
        ticket = read_ticket(root, nonce)
    except Exception:
        raise ValueError("guardian_ticket_read_error") from None
    _validate_ticket(ticket, manifest, receipt, nonce)
    return True
