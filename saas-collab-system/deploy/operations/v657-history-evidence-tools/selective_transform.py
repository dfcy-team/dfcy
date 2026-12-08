"""Pure, verified transform for the two selectively offloaded evidence fields."""
import base64
import copy
import hashlib
import json
import zlib

EVIDENCE_FIELDS = ("source_run_ids", "sales_archive_issues")
LEGACY_MARKER = "__zlib_json_v1__"
DEFAULT_MAX_PAYLOAD_BYTES = 33_554_432


class TransformError(ValueError):
    """Input, callback, or verification failure; no approved payload is returned."""


def _canonical(value, limit, label):
    def strict(item):
        if item is None or type(item) in (str, bool, int, float):
            return
        if type(item) is list:
            for child in item:
                strict(child)
            return
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                raise TypeError("JSON object keys must be strings")
            for child in item.values():
                strict(child)
            return
        raise TypeError("value is not a JSON type")
    try:
        strict(value)
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise TransformError(f"{label} is not strict JSON") from exc
    if len(raw) > limit:
        raise TransformError(f"{label} exceeds byte limit")
    return raw


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _bounded_legacy_check(payload, limit):
    for field in EVIDENCE_FIELDS:
        value = payload.get(field)
        if not isinstance(value, dict) or LEGACY_MARKER not in value:
            continue
        if set(value) != {LEGACY_MARKER} or not isinstance(value[LEGACY_MARKER], str):
            raise TransformError(f"malformed legacy wrapper in {field}")
        try:
            compressed = base64.b64decode(value[LEGACY_MARKER], validate=True)
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(compressed, limit + 1)
        except (ValueError, zlib.error) as exc:
            raise TransformError(f"invalid legacy stream in {field}") from exc
        if len(decoded) > limit or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
            raise TransformError(f"legacy stream exceeds limit or is malformed in {field}")
        _canonical(json.loads(decoded.decode("utf-8")), limit, f"legacy {field}")


def _object(value, label, limit):
    if not isinstance(value, dict):
        raise TransformError(f"{label} callback must return a dict")
    _canonical(value, limit, label)
    return value


def _same_except_fields(left, right):
    a, b = dict(left), dict(right)
    for field in EVIDENCE_FIELDS:
        a.pop(field, None)
        b.pop(field, None)
    return _canonical(a, 2**63 - 1, "payload keys") == _canonical(b, 2**63 - 1, "payload keys")


def transform(payload, *, reader, writer, fresh_reader, max_payload_bytes=DEFAULT_MAX_PAYLOAD_BYTES):
    """Hydrate, pack, and independently read back while proving business data stable.

    Callbacks each receive an isolated deep copy. ``fresh_reader`` must represent a
    newly initialized reader/cache, as supplied by the caller.
    """
    if type(max_payload_bytes) is not int or max_payload_bytes < 0:
        raise TransformError("max_payload_bytes must be a nonnegative integer")
    _object(payload, "input", max_payload_bytes)
    original = copy.deepcopy(payload)
    original_raw = _canonical(original, max_payload_bytes, "input")
    _bounded_legacy_check(original, max_payload_bytes)

    def invoke(callback, arg, label):
        offered = copy.deepcopy(arg)
        offered_before = copy.deepcopy(offered)
        try:
            result = callback(offered)
        except Exception as exc:
            raise TransformError(f"{label} callback failed") from exc
        if _canonical(offered, max_payload_bytes, f"{label} callback input") != _canonical(offered_before, max_payload_bytes, f"{label} callback input snapshot"):
            raise TransformError(f"{label} callback mutated its input")
        return _object(result, f"{label} result", max_payload_bytes)

    hydrated = invoke(reader, original, "reader")
    hydrated = copy.deepcopy(hydrated)
    hydrated_raw = _canonical(hydrated, max_payload_bytes, "hydrated payload")
    if not _same_except_fields(original, hydrated):
        raise TransformError("reader changed non-evidence payload")
    business_raw = _canonical({k: v for k, v in hydrated.items() if k not in EVIDENCE_FIELDS}, max_payload_bytes, "immutable business payload")

    packed = invoke(writer, hydrated, "writer")
    packed = copy.deepcopy(packed)
    packed_raw = _canonical(packed, max_payload_bytes, "packed payload")
    if not _same_except_fields(hydrated, packed):
        raise TransformError("writer changed non-evidence payload")

    readback = invoke(fresh_reader, packed, "fresh reader")
    readback = copy.deepcopy(readback)
    readback_raw = _canonical(readback, max_payload_bytes, "fresh readback")
    if readback_raw != hydrated_raw:
        raise TransformError("fresh readback does not match hydrated payload")
    if _canonical({k: v for k, v in readback.items() if k not in EVIDENCE_FIELDS}, max_payload_bytes, "readback business payload") != business_raw:
        raise TransformError("immutable business payload changed")

    return {
        "payload": packed,
        "before_raw_sha256": _hash(original_raw),
        "after_raw_sha256": _hash(packed_raw),
        "before_semantic_sha256": _hash(hydrated_raw),
        "after_semantic_sha256": _hash(readback_raw),
        "immutable_business_sha256": _hash(business_raw),
        "before_bytes": len(original_raw),
        "after_bytes": len(packed_raw),
        "semantic_bytes": len(hydrated_raw),
        "changed": original_raw != packed_raw,
    }
