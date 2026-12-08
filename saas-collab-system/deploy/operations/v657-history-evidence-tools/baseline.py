"""Streaming, bounded source baselines for selective history migration."""
import copy
import hashlib
import json

from batch import _validate_scope
from selective_transform import EVIDENCE_FIELDS

PAYLOAD_LIMIT = 33_554_432
ROW_KEYS = {"id", "job_id", "tenant_id", "country_id", "sku_id", "sku_code",
            "legacy_sku_code", "product_name", "suggested_quantity", "risk_level",
            "has_submitted_demand", "payload"}


class BaselineError(ValueError):
    pass


def _canonical(value, limit=None):
    def check(item):
        if item is None or type(item) in (str, bool, int, float):
            return
        if type(item) is list:
            for child in item:
                check(child)
            return
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                raise TypeError("non-string key")
            for child in item.values():
                check(child)
            return
        raise TypeError("non-JSON value")
    try:
        check(value)
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise BaselineError("value is not strict JSON") from exc
    if limit is not None and len(raw) > limit:
        raise BaselineError("payload exceeds 32 MiB")
    return raw


def _stream(domain):
    h = hashlib.sha256()
    h.update(b"replenishment-history-baseline\0" + domain + b"\0v1\0")
    return h


def build_baseline(scope, rows, *, semantic_reader=None):
    """Hash a single-use row iterator without retaining rows; return aggregate metadata only."""
    _validate_scope(scope)
    if semantic_reader is not None and not callable(semantic_reader):
        raise BaselineError("semantic_reader must be callable")
    ids, immutable = _stream(b"primary-keys"), _stream(b"immutable-rows")
    semantic = _stream(b'hydrated-payloads') if semantic_reader is not None else None
    count, prior = 0, scope["min_id"] - 1
    try:
        iterator = iter(rows)
        for row in iterator:
            if count >= scope["rows"]:
                raise BaselineError("extra rows beyond scoped count")
            if type(row) is not dict or set(row) != ROW_KEYS:
                raise BaselineError("invalid row shape")
            for name, maximum in (('sku_code',160),('legacy_sku_code',160),('product_name',240),('risk_level',32)):
                if type(row[name]) is not str or len(row[name]) > maximum:
                    raise BaselineError('invalid business column type or bound')
            for name in ('sku_id','suggested_quantity'):
                if name == 'suggested_quantity' and row[name] is None:continue
                if type(row[name]) is not int or not 0 <= row[name] <= 2**64-1:
                    raise BaselineError('invalid unsigned business integer')
            if type(row['has_submitted_demand']) is not bool:
                raise BaselineError('invalid business boolean')
            rid = row["id"]
            if type(rid) is not int or rid <= prior or rid < scope["min_id"] or rid > scope["max_id"] or rid > 2**63 - 1:
                raise BaselineError("row IDs must be strictly increasing within scope")
            if count == 0 and rid != scope["min_id"]:
                raise BaselineError("first row does not match scoped minimum")
            if (row["job_id"] != scope["job_id"] or type(row["tenant_id"]) is not int or
                    row["tenant_id"] != scope["tenant_id"] or type(row["country_id"]) is not int or
                    row["country_id"] != scope["country_id"]):
                raise BaselineError("row outside exact scope")
            payload = row["payload"]
            if type(payload) is not dict:
                raise BaselineError("payload must be object")
            _canonical(payload, PAYLOAD_LIMIT)
            if semantic_reader is not None:
                offered = copy.deepcopy(payload)
                before = _canonical(offered, PAYLOAD_LIMIT)
                try:
                    hydrated = semantic_reader(offered)
                except Exception as exc:
                    raise BaselineError("semantic reader failed") from exc
                if _canonical(offered, PAYLOAD_LIMIT) != before:
                    raise BaselineError("semantic reader mutated input")
                del before
                if type(hydrated) is not dict:
                    raise BaselineError("semantic reader must return object")
                hydrated_raw = _canonical(hydrated, PAYLOAD_LIMIT)
                if len(hydrated_raw)>1_048_576:hydrated_raw=None
                left, right = dict(payload), dict(hydrated)
                for field in EVIDENCE_FIELDS:
                    left.pop(field, None); right.pop(field, None)
                if _canonical(left, PAYLOAD_LIMIT) != _canonical(right, PAYLOAD_LIMIT):
                    raise BaselineError("semantic reader changed business payload")
                if hydrated_raw is None:
                    semantic.update(_canonical({'id':rid,'payload':hydrated}))
                else:
                    semantic.update(b'{"id":')
                    semantic.update(_canonical(rid))
                    semantic.update(b',"payload":')
                    semantic.update(hydrated_raw)
                    semantic.update(b'}')
                del hydrated_raw
                semantic.update(b'\n')
            stable = {k: v for k, v in row.items() if k != "payload"}
            stable["payload"] = {k: v for k, v in payload.items() if k not in EVIDENCE_FIELDS}
            ids.update(_canonical(rid)); ids.update(b"\n")
            immutable.update(_canonical(stable)); immutable.update(b"\n")
            count += 1; prior = rid
    except BaselineError:
        raise
    except Exception as exc:
        raise BaselineError("rows must be a readable iterator") from exc
    if count != scope["rows"] or prior != scope["max_id"]:
        raise BaselineError("row count or min/max coverage mismatch")
    result = {"scope": dict(scope), "rows": count,
            "primary_keys_sha256": ids.hexdigest(), "immutable_sha256": immutable.hexdigest()}
    if semantic is not None:result['semantic_sha256'] = semantic.hexdigest()
    return result


def verify_baseline(scope, rows, expected, *, plan_sha256, semantic_reader=None):
    """Compare actual stream with baseline and emit controller-compatible read-only proof."""
    if type(plan_sha256) is not str or len(plan_sha256) != 64 or any(c not in "0123456789abcdef" for c in plan_sha256):
        raise BaselineError("invalid plan_sha256")
    keys = {"scope", "rows", "primary_keys_sha256", "immutable_sha256"}
    if semantic_reader is not None:keys.add('semantic_sha256')
    if (type(expected) is not dict or set(expected) != keys
            or expected.get("scope") != scope or type(expected.get("rows")) is not int
            or expected["rows"] != scope.get("rows")):
        raise BaselineError("baseline scope mismatch")
    for key in keys - {'scope','rows'}:
        value = expected[key]
        if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise BaselineError("invalid baseline digest")
    actual = build_baseline(scope, rows, semantic_reader=semantic_reader)
    if actual["primary_keys_sha256"] != expected.get("primary_keys_sha256") or actual["immutable_sha256"] != expected.get("immutable_sha256"):
        raise BaselineError("baseline hash mismatch")
    if semantic_reader is not None and actual['semantic_sha256'] != expected['semantic_sha256']:
        raise BaselineError('hydrated evidence baseline mismatch')
    return {"plan_sha256": plan_sha256, "job_id": scope["job_id"], "status": "verified",
            "source_rows": scope["rows"], "target_rows": actual["rows"],
            "schema_diff_count": 0, "constraint_violations": 0, "mismatched_chunks": 0,
            "primary_keys_sha256": actual["primary_keys_sha256"],
            "immutable_sha256": actual["immutable_sha256"],
            "semantic_sha256": actual.get('semantic_sha256'), "read_only": True}
