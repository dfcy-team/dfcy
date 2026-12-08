"""Strict, read-only validation for per-job historical receipt lineage."""

import copy
import hashlib
import json
import re
from datetime import datetime


INDEX_FORMAT = "retained-history-jobs.v1"
MANIFEST_FORMAT = "replenishment-baseline-host-review.v1"
RECEIPT_FORMAT = "replenishment-source-baseline-receipt.v1"
INDEX_KEYS = {"format", "inventory_sha256", "manifests", "jobs"}
MANIFEST_KEYS = {
    "format", "inventory_sha256", "backend", "code_sha256",
    "application_files", "allow_cancelled", "registry_root",
}
JOB_KEYS = {"receipt_sha256", "manifest_sha256", "execution_root", "verification_format"}
HEX64 = re.compile(r"^[0-9a-f]{64}$")
JOB_ID = re.compile(r"^[0-9a-f]{32}$")


def _need(ok, reason):
    if not ok:
        raise ValueError(reason)


def _sha(value):
    return type(value) is str and HEX64.fullmatch(value) is not None


def _canonical(value):
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise ValueError("canonical_json") from None


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _absolute(path):
    return (
        type(path) is str and path.startswith("/") and "\\" not in path
        and "\x00" not in path and ".." not in path.split("/")
        and "." not in path.split("/")
        and all(part for part in path.split("/")[1:])
    )


def _pairs_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non_finite_json")


def _parse_receipt(raw):
    _need(type(raw) is bytes and len(raw) <= 1024 * 1024, "receipt_size")
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ValueError("receipt_json") from None
    _need(type(value) is dict, "receipt_shape")
    return value


def _validate_id_set(values, field):
    _need(type(values) in (set, frozenset, list, tuple), field)
    ids = list(values)
    _need(all(type(item) is str and JOB_ID.fullmatch(item) for item in ids), field)
    _need(len(set(ids)) == len(ids), field)
    return set(ids)


def _validate_manifest(manifest, inventory_sha256):
    _need(type(manifest) is dict and set(manifest) == MANIFEST_KEYS, "manifest_shape")
    _need(manifest["format"] == MANIFEST_FORMAT, "manifest_format")
    _need(manifest["inventory_sha256"] == inventory_sha256, "manifest_inventory")
    _need(type(manifest["allow_cancelled"]) is bool, "manifest_allow_cancelled")
    _need(_absolute(manifest["registry_root"]), "manifest_registry_root")

    backend = manifest["backend"]
    _need(type(backend) is dict and set(backend) == {"id", "image", "generation"}, "manifest_backend")
    _need(_sha(backend["id"]), "manifest_backend_id")
    _need(type(backend["image"]) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", backend["image"]), "manifest_backend_image")
    generation = backend["generation"]
    _need(type(generation) is list and len(generation) == 3, "manifest_generation")
    _need(type(generation[0]) is str, "manifest_generation_time")
    try:
        _need(datetime.fromisoformat(generation[0].replace("Z", "+00:00")).tzinfo is not None, "manifest_generation_time")
    except ValueError:
        raise ValueError("manifest_generation_time") from None
    _need(type(generation[1]) is int and generation[1] > 0, "manifest_generation_pid")
    _need(type(generation[2]) is int and generation[2] >= 0, "manifest_generation_restarts")

    for field in ("code_sha256", "application_files"):
        mapping = manifest[field]
        _need(type(mapping) is dict and bool(mapping), "manifest_" + field)
        _need(all(type(path) is str and path and "\x00" not in path and _sha(digest)
                  for path, digest in mapping.items()), "manifest_" + field + "_entry")
    # Reject non-JSON values and NaN anywhere in otherwise opaque pinned maps.
    _canonical(manifest)


def validate_index(document, expected_sha256, inventory_sha256, allowed_job_ids):
    """Validate the complete canonical index and return an isolated deep copy."""
    _need(_sha(expected_sha256), "expected_sha256")
    _need(_sha(inventory_sha256), "inventory_sha256")
    allowed = _validate_id_set(allowed_job_ids, "allowed_job_ids")
    _need(type(document) is dict and set(document) == INDEX_KEYS, "index_shape")
    _need(document["format"] == INDEX_FORMAT, "index_format")
    _need(document["inventory_sha256"] == inventory_sha256, "index_inventory")
    manifests = document["manifests"]
    jobs = document["jobs"]
    _need(type(manifests) is dict and 1 <= len(manifests) <= 104, "manifests_shape")
    _need(type(jobs) is dict and 1 <= len(jobs) <= 104, "jobs_shape")
    _need(set(jobs).issubset(allowed), "job_not_allowed")

    for manifest_sha, manifest in manifests.items():
        _need(_sha(manifest_sha), "manifest_sha256")
        _validate_manifest(manifest, inventory_sha256)
        _need(_digest(manifest) == manifest_sha, "manifest_digest")

    for job_id, record in jobs.items():
        _need(type(job_id) is str and JOB_ID.fullmatch(job_id), "job_id")
        _need(type(record) is dict and set(record) == JOB_KEYS, "job_record_shape")
        _need(_sha(record["receipt_sha256"]), "receipt_sha256")
        manifest_sha = record["manifest_sha256"]
        _need(_sha(manifest_sha) and manifest_sha in manifests, "job_manifest")
        root = record["execution_root"]
        _need(_absolute(root) and root == manifests[manifest_sha]["registry_root"], "job_execution_root")
        _need(record["verification_format"] == RECEIPT_FORMAT, "verification_format")

    _need(_digest(document) == expected_sha256, "index_digest")
    return copy.deepcopy(document)


def verify_retained_job(document, expected_sha256, inventory_sha256,
                        allowed_job_ids, entry, receipt_raw, verify_execution):
    """Verify one receipt against its own pinned manifest and execution root."""
    index = validate_index(document, expected_sha256, inventory_sha256, allowed_job_ids)
    _need(type(entry) is dict and type(entry.get("scope")) is dict, "entry_scope")
    job_id = entry["scope"].get("job_id")
    _need(type(job_id) is str and JOB_ID.fullmatch(job_id), "entry_job_id")
    _need(type(entry.get("source_status")) is str and bool(entry["source_status"]), "entry_source_status")
    _need(job_id in index["jobs"], "job_not_indexed")
    _need(callable(verify_execution), "execution_verifier")

    indexed = index["jobs"][job_id]
    _need(type(receipt_raw) is bytes and len(receipt_raw) <= 1024 * 1024, "receipt_size")
    _need(hashlib.sha256(receipt_raw).hexdigest() == indexed["receipt_sha256"], "receipt_digest")
    receipt = _parse_receipt(receipt_raw)
    manifest_sha = indexed["manifest_sha256"]
    _need(receipt.get("format") == RECEIPT_FORMAT, "receipt_format")
    _need(receipt.get("inventory_sha256") == inventory_sha256, "receipt_inventory")
    _need(receipt.get("source_status") == entry["source_status"], "receipt_source_status")
    baseline = receipt.get("baseline")
    _need(type(baseline) is dict, "receipt_baseline")
    scope = baseline.get("scope")
    _need(type(scope) is dict and scope == entry["scope"], "receipt_scope")
    _need(type(scope.get("rows")) is int, "receipt_scope_rows")
    _need(type(baseline.get("rows")) is int and baseline["rows"] == scope.get("rows"), "receipt_rows")
    _need(receipt.get("read_only") is True, "receipt_read_only")
    _need(receipt.get("migration_started") is False, "receipt_migration_started")
    _need(receipt.get("restore_verified") is False, "receipt_restore_verified")
    _need(receipt.get("capture_manifest_sha256") == manifest_sha, "receipt_manifest")
    _canonical(receipt)

    manifest = index["manifests"][manifest_sha]
    try:
        verified = verify_execution(indexed["execution_root"], copy.deepcopy(manifest),
                                    copy.deepcopy(entry), copy.deepcopy(receipt))
    except Exception:
        raise ValueError("execution_verifier_error") from None
    _need(verified is True, "execution_verification")
    return receipt
