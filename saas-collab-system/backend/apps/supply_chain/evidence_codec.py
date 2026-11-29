"""Standalone candidate codec for large replenishment evidence fields.

This module is deliberately not wired into production. Store implements
put_if_absent(key: str, value: bytes) and bounded get(key, max_bytes), which
must return no more than max_bytes + 1 bytes.
"""
import base64
import hashlib
import json
import zlib

MARKER = "__zlib_json_v1__"
REFERENCE = "__object_json_v1__"
FIELDS = ("source_run_ids", "sales_archive_issues")
MAX_READ_BYTES = 8 * 1024 * 1024


class EvidenceError(ValueError):
    pass


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _scope(tenant_id, country_id):
    if not isinstance(tenant_id, str) or not tenant_id or not isinstance(country_id, str) or not country_id:
        raise EvidenceError("tenant and country scope are required")
    return tenant_id, country_id


def pack_payload(payload, store=None, *, tenant_id=None, country_id=None, threshold=512):
    """Copy payload, optionally externalizing only eligible large evidence."""
    result = payload.copy()
    if store is not None:
        tenant_id, country_id = _scope(tenant_id, country_id)
    for field in FIELDS:
        value = payload.get(field)
        if isinstance(value, dict) and REFERENCE in value:
            raise EvidenceError('object references cannot be supplied as new evidence')
        if not isinstance(value, (list, dict)) or not value:
            continue
        if isinstance(value, dict) and (MARKER in value or REFERENCE in value):
            if value.keys() not in ({MARKER}, {REFERENCE}):
                raise EvidenceError("malformed reserved evidence marker")
            continue
        raw = _encode(value)
        # The object-reference format is bounded. Preserve the legacy inline
        # zlib representation for evidence too large to externalize.
        if len(raw) > MAX_READ_BYTES:
            compressed = base64.b64encode(zlib.compress(raw, 1)).decode("ascii")
            result[field] = {MARKER: compressed}
            continue
        if len(raw) < threshold:
            if len(raw) >= 512:
                compressed = base64.b64encode(zlib.compress(raw, 1)).decode("ascii")
                if len(compressed) + len(MARKER) + 7 < len(raw):
                    result[field] = {MARKER: compressed}
            continue
        if store is None:
            compressed = base64.b64encode(zlib.compress(raw, 1)).decode("ascii")
            if len(compressed) + len(MARKER) + 7 < len(raw):
                result[field] = {MARKER: compressed}
            continue
        digest = hashlib.sha256(raw).hexdigest()
        # Hash tenant and country to avoid leaking identifiers into object keys.
        scope_hash = hashlib.sha256(_encode([tenant_id, country_id])).hexdigest()
        key = f"replenishment-evidence/v1/{scope_hash}/{digest}"
        store.put_if_absent(key, raw)
        stored = store.get(key, MAX_READ_BYTES)
        if not isinstance(stored, bytes) or len(stored) != len(raw) or hashlib.sha256(stored).hexdigest() != digest:
            raise EvidenceError("stored evidence verification failed")
        result[field] = {REFERENCE: {"version": 1, "key": key, "sha256": digest, "byte_count": len(raw), "tenant_id": tenant_id, "country_id": country_id}}
    return result


def unpack_payload(payload, store=None, *, tenant_id=None, country_id=None, max_read_bytes=MAX_READ_BYTES):
    """Hydrate legacy compressed values and strict, scope-bound object refs."""
    result = payload
    for field in FIELDS:
        value = payload.get(field)
        if not isinstance(value, dict):
            continue
        if value.keys() == {MARKER}:
            if result is payload:
                result = payload.copy()
            decoder = zlib.decompressobj()
            raw = decoder.decompress(base64.b64decode(value[MARKER], validate=True))
            raw += decoder.flush()
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise EvidenceError('invalid or trailing legacy evidence stream')
            result[field] = json.loads(raw)
            continue
        if MARKER in value:
            raise EvidenceError("malformed legacy evidence marker")
        if REFERENCE in value and value.keys() != {REFERENCE}:
            raise EvidenceError("malformed evidence reference wrapper")
        if value.keys() != {REFERENCE}:
            continue
        ref = value[REFERENCE]
        required = {"version", "key", "sha256", "byte_count", "tenant_id", "country_id"}
        if not isinstance(ref, dict) or set(ref) != required or type(ref["version"]) is not int or ref["version"] != 1:
            raise EvidenceError("malformed evidence reference")
        tenant_id, country_id = _scope(tenant_id, country_id)
        if ref["tenant_id"] != tenant_id or ref["country_id"] != country_id:
            raise EvidenceError("evidence reference scope mismatch")
        if type(ref["byte_count"]) is not int or ref["byte_count"] < 0 or ref["byte_count"] > max_read_bytes:
            raise EvidenceError("evidence reference exceeds read limit")
        if not isinstance(ref["sha256"], str) or len(ref["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in ref["sha256"]):
            raise EvidenceError("malformed evidence digest")
        scope_hash = hashlib.sha256(_encode([tenant_id, country_id])).hexdigest()
        expected_key = f"replenishment-evidence/v1/{scope_hash}/{ref['sha256']}"
        if ref["key"] != expected_key or not isinstance(ref["key"], str):
            raise EvidenceError("malformed evidence key")
        if store is None:
            raise EvidenceError("store required to hydrate evidence")
        raw = store.get(ref["key"], max_read_bytes)
        if not isinstance(raw, bytes) or len(raw) > max_read_bytes or len(raw) != ref["byte_count"]:
            raise EvidenceError("missing, oversized, or length-mismatched evidence")
        if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
            raise EvidenceError("evidence digest mismatch")
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvidenceError("invalid evidence JSON") from exc
        if not isinstance(decoded, (list, dict)):
            raise EvidenceError('evidence JSON must be a list or object')
        if result is payload:
            result = payload.copy()
        result[field] = decoded
    return result
