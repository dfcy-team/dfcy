"""Read-only index and replay validation for retained owned-v1 source proofs."""
import copy
import hashlib
import json
import re

import owned_source_proof_v3 as source

FORMAT = "owned-retained-source-jobs.v3"
ROOT = "/opt/saas-collab/production/operations/owned-history-worker-v1"
KEYS = {"format", "inventory_sha256", "result_root", "manifests", "jobs"}
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX32 = re.compile(r"^[0-9a-f]{32}$")


def _need(ok, why):
    if not ok:
        raise ValueError(why)


def _sha(v):
    return type(v) is str and HEX64.fullmatch(v) is not None


def _canonical(v):
    try:
        return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise ValueError("canonical_json") from None


def _digest(v):
    return hashlib.sha256(_canonical(v)).hexdigest()


def _ids(v, name):
    _need(type(v) in (set, frozenset, list, tuple), name)
    vals = list(v)
    _need(all(type(x) is str and HEX32.fullmatch(x) for x in vals) and len(vals) == len(set(vals)), name)
    return set(vals)


def validate_index(doc, expected_sha, inventory_sha, allowed_job_ids, legacy_job_ids):
    _need(_sha(expected_sha) and _sha(inventory_sha), "sha")
    allowed, legacy = _ids(allowed_job_ids, "allowed_job_ids"), _ids(legacy_job_ids, "legacy_job_ids")
    _need(type(doc) is dict and set(doc) == KEYS and doc.get("format") == FORMAT, "index_shape")
    _need(doc["inventory_sha256"] == inventory_sha, "index_inventory")
    manifests, jobs = doc["manifests"], doc["jobs"]
    _need(type(manifests) is dict and 1 <= len(manifests) <= 25, "manifests_shape")
    _need(type(jobs) is dict and 1 <= len(jobs) <= 25, "jobs_shape")
    _need(set(jobs).issubset(allowed) and not (set(jobs) & legacy), "job_scope")
    owners = set()
    for digest, manifest in manifests.items():
        _need(_sha(digest) and source.validate_manifest(manifest) is True, "manifest")
        _need(manifest["inventory_sha256"] == inventory_sha and _digest(manifest) == digest, "manifest_digest")
        owners.add(manifest["execution_contract"]["owner_id"])
    _need(len(owners) == 1, "manifest_owner")
    owner = next(iter(owners))
    _need(doc["result_root"] == f"{ROOT}/{owner}/source-v3/results", "result_root")
    for job_id, rec in jobs.items():
        _need(type(job_id) is str and HEX32.fullmatch(job_id), "job_id")
        _need(type(rec) is dict and set(rec) == {"receipt_sha256", "manifest_sha256"}, "job_record")
        _need(_sha(rec["receipt_sha256"]) and _sha(rec["manifest_sha256"])
              and rec["manifest_sha256"] in manifests, "job_digest")
        _need(manifests[rec["manifest_sha256"]]["execution_contract"]["owner_id"] == owner, "job_owner")
    _need(_digest(doc) == expected_sha, "index_digest")
    return copy.deepcopy(doc)


def verify_retained_job(doc, pin, inventory_sha, allowed, legacy, entry, raw,
                        verify_execution, read_ticket):
    idx = validate_index(doc, pin, inventory_sha, allowed, legacy)
    _need(type(entry) is dict and set(entry) == {"scope", "source_status"}, "entry")
    source._validate_entry(entry)
    job = entry["scope"]["job_id"]
    _need(job in idx["jobs"], "job_not_indexed")
    rec = idx["jobs"][job]
    _need(type(raw) is bytes and len(raw) <= 1024 * 1024, "receipt_size")
    _need(hashlib.sha256(raw).hexdigest() == rec["receipt_sha256"], "receipt_raw_digest")
    try:
        receipt = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ValueError("receipt_json") from None
    _need(type(receipt) is dict, "receipt_shape")
    baseline = receipt.get("baseline")
    _need(type(baseline) is dict and set(baseline) == {
        "scope", "rows", "primary_keys_sha256", "immutable_sha256", "semantic_sha256"
    }, "baseline_keys")
    _need(baseline.get("scope") == entry["scope"]
          and type(baseline.get("rows")) is int
          and baseline["rows"] == entry["scope"]["rows"], "baseline_scope")
    _need(all(_sha(baseline[k]) for k in ("primary_keys_sha256", "immutable_sha256", "semantic_sha256")), "baseline_sha")
    manifest = idx["manifests"][rec["manifest_sha256"]]
    wrapper = {"format": source.WRAPPER_FORMAT, "source_receipt": receipt,
               "source_receipt_sha256": _digest(receipt), "manifest_sha256": rec["manifest_sha256"]}
    _need(_canonical(receipt) == raw, "receipt_canonical_bytes")
    source.verify_owned(manifest['registry_root'], manifest, entry, wrapper, verify_execution, read_ticket)
    return copy.deepcopy(receipt)


def _pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate_json_key")
        result[k] = v
    return result


def _constant(_v):
    raise ValueError("non_finite_json")
