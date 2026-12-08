"""Bounded, injected orchestration for one replenishment history batch."""
import hashlib
import json
import re

from selective_transform import transform


_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_UUID32 = re.compile(r"^[0-9a-f]{32}$")
_SCOPE_KEYS = {"job_id", "tenant_id", "country_id", "min_id", "max_id", "rows"}


class BatchError(ValueError):
    pass


def _integer(value, name, *, positive=False):
    if type(value) is not int or (positive and value <= 0) or value < 0:
        raise BatchError(f"invalid {name}")


def _canonical(value):
    def strict(item):
        if item is None or type(item) in (str, bool, int, float):
            return
        if type(item) is list:
            for child in item:
                strict(child)
            return
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                raise TypeError("non-string key")
            for child in item.values():
                strict(child)
            return
        raise TypeError("non-JSON value")
    strict(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _validate_scope(scope):
    if type(scope) is not dict or set(scope) != _SCOPE_KEYS:
        raise BatchError("scope must have exact required keys")
    if type(scope["job_id"]) is not str or not _UUID32.fullmatch(scope["job_id"]):
        raise BatchError("invalid job_id")
    for key in ("tenant_id", "country_id", "min_id", "max_id"):
        _integer(scope[key], key, positive=True)
    _integer(scope["rows"], "rows")
    if scope["min_id"] > 2**63 - 1 or scope["max_id"] > 2**63 - 1:
        raise BatchError("id bounds exceed supported range")
    if scope["max_id"] < scope["min_id"]:
        raise BatchError("invalid id bounds")


def _gate(ops):
    try:
        held, open_ = ops.held(), ops.window_open()
    except Exception:
        return False, "blocked"
    if held is not True:
        return False, "waiting"
    if open_ is not True:
        return False, "blocked"
    return True, None


def run_batch(scope, after_id, ops, apply=False, max_rows=10, max_bytes=33_554_432):
    """Read and validate a single batch, then optionally transform/CAS each row."""
    _validate_scope(scope)
    _integer(after_id, "after_id")
    _integer(max_rows, "max_rows", positive=True)
    _integer(max_bytes, "max_bytes", positive=True)
    if max_rows > 10 or max_bytes > 33_554_432:
        raise BatchError("batch limits exceed supported ceilings")
    if type(apply) is not bool or after_id < scope["min_id"] - 1 or after_id > scope["max_id"]:
        raise BatchError("invalid batch arguments")
    safe_id = after_id
    allowed, status = _gate(ops)
    if not allowed:
        return {"status": status, "last_safe_id": safe_id, "rows": 0, "changed": 0, "verified": 0}
    rows = ops.read_rows(dict(scope), after_id, max_rows)
    if type(rows) is not list or len(rows) > max_rows or len(rows)>scope['rows']:
        raise BatchError("read_rows must return a bounded list")
    total = 0
    prior = after_id
    normalized = []
    for row in rows:
        if type(row) is not dict or set(row) != {"id", "job_id", "tenant_id", "country_id", "payload"}:
            raise BatchError("invalid row shape")
        _integer(row["id"], "row id", positive=True)
        if row["id"] > 2**63 - 1:
            raise BatchError("row id exceeds supported range")
        _integer(row["tenant_id"], "row tenant_id", positive=True)
        _integer(row["country_id"], "row country_id", positive=True)
        if (row["id"] <= prior or row["id"] > scope["max_id"] or row["id"] < scope["min_id"] or
            row["job_id"] != scope["job_id"] or row["tenant_id"] != scope["tenant_id"] or row["country_id"] != scope["country_id"]):
            raise BatchError("row outside exact ordered scope")
        if type(row["payload"]) is not dict:
            raise BatchError("payload must be object")
        try:
            raw = _canonical(row["payload"])
        except (TypeError, ValueError, UnicodeError) as exc:
            raise BatchError("payload is not strict JSON") from exc
        total += len(raw)
        if total > max_bytes:
            raise BatchError("batch original payload bytes exceed limit")
        normalized.append((row, raw))
        prior = row["id"]

    changed = 0
    verified = 0
    if not apply:
        allowed, status = _gate(ops)
        if not allowed:
            return {"status":status,"last_safe_id":after_id,"rows":len(normalized),"changed":0,"dry_run":True}
        observed=[{"id":row["id"],"sha256":_hash(raw)}for row,raw in normalized]
        return {"status":"readonly_batch_observed","last_safe_id":after_id,
                "last_observed_id":prior,"rows":len(normalized),"changed":0,"verified":0,
                "source_rows_validated":len(normalized),"source_chunk_sha256":_hash(_canonical(observed)),"dry_run":True}
    for row, before_raw in normalized:
        allowed, status = _gate(ops)
        if not allowed:
            return {"status": status, "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
        before_hash = _hash(before_raw)
        write_attempted = False
        try:
            reader, writer, fresh_reader = ops.bridges(row)
            def guarded_writer(payload):
                nonlocal write_attempted
                permitted, _ = _gate(ops)
                if not permitted:
                    raise BatchError('writer_admission_denied')
                write_attempted = True
                return writer(payload)
            result = transform(row["payload"], reader=reader, writer=guarded_writer, fresh_reader=fresh_reader, max_payload_bytes=max_bytes)
        except Exception:
            return {"status": "needs_reconciliation" if write_attempted else "blocked", "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
        after_payload = result["payload"]
        identity = {k: row[k] for k in ("id", "job_id", "tenant_id", "country_id")}
        metadata = {"id": row["id"], "scope": dict(scope), "before_sha256": before_hash,
                    "after_sha256": result["after_raw_sha256"], "semantic_sha256": result["after_semantic_sha256"],
                    "business_sha256": result["immutable_business_sha256"], "before_bytes": len(before_raw),
                    "after_bytes": result["after_bytes"], "semantic_bytes": result["semantic_bytes"]}
        if result["changed"]:
            allowed, status = _gate(ops)
            if not allowed:
                return {"status": "needs_reconciliation" if write_attempted else status, "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
            try:
                ack = ops.record_intent(metadata)
            except Exception:
                ack = None
            if type(ack) is not str or not _HEX64.fullmatch(ack):
                return {"status": "needs_reconciliation", "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
            allowed, status = _gate(ops)
            if not allowed:
                return {"status": "needs_reconciliation", "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
            try:
                cas = ops.compare_and_swap(identity, before_hash, after_payload)
            except Exception:
                cas = None
            if cas is not True:
                return {"status": "needs_reconciliation", "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
            changed += 1
            receipt = dict(metadata, intent_ack=ack, status="changed")
            try:
                receipt_ack = ops.record_receipt(receipt)
            except Exception:
                receipt_ack = None
            if type(receipt_ack) is not str or not _HEX64.fullmatch(receipt_ack):
                return {"status": "needs_reconciliation", "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
        else:
            receipt = dict(metadata, status="verified")
            try:
                receipt_ack = ops.record_receipt(receipt)
            except Exception:
                receipt_ack = None
            if type(receipt_ack) is not str or not _HEX64.fullmatch(receipt_ack):
                return {"status": "needs_reconciliation", "last_safe_id": safe_id, "rows": len(normalized), "changed": changed, "verified": verified}
        verified += 1
        safe_id = row["id"]
    return {"status": "exhausted_observed" if len(rows) < max_rows else "batch_complete",
            "last_safe_id": safe_id, "rows": len(rows), "changed": changed, "verified": verified}
