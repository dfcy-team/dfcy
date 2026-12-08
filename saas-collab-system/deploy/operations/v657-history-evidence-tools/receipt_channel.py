"""Bounded JSON bridge between a child migration and its durable journal host."""
import hashlib
import json
import re

from audit_segment import _valid_metadata
from batch import _validate_scope

MAX_FRAME = 16 * 1024
_HEX = re.compile(r"^[0-9a-f]{64}$")
_JOB = re.compile(r"^[0-9a-f]{32}$")
_BASE = {"v", "plan_sha256", "job_id", "nonce", "seq", "kind", "metadata"}


class ChannelError(ValueError):
    pass


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _identity(frame):
    if (type(frame) is not dict or set(frame) != _BASE or frame.get("v") != 1 or
            type(frame.get("plan_sha256")) is not str or not _HEX.fullmatch(frame["plan_sha256"]) or
            type(frame.get("job_id")) is not str or not _JOB.fullmatch(frame["job_id"]) or
            type(frame.get("nonce")) is not str or not _HEX.fullmatch(frame["nonce"]) or
            type(frame.get("seq")) is not int or frame["seq"] < 1 or frame.get("kind") not in ("intent", "receipt")):
        raise ChannelError("invalid frame")
    meta = frame["metadata"]
    try:
        _valid_metadata({k: v for k, v in meta.items() if k not in {"intent_ack", "status"}})
    except Exception as exc:
        raise ChannelError("invalid metadata") from exc
    if frame["kind"] == "intent":
        if set(meta) != {"id", "scope", "before_sha256", "after_sha256", "semantic_sha256", "business_sha256", "before_bytes", "after_bytes", "semantic_bytes"}:
            raise ChannelError("invalid metadata")
    else:
        if meta.get("status") == "verified":
            valid = set(meta) == _valid_keys() | {"status"} and meta.get("before_sha256") == meta.get("after_sha256")
        elif meta.get("status") == "changed":
            valid = (set(meta) == _valid_keys() | {"intent_ack", "status"} and
                     type(meta.get("intent_ack")) is str and _HEX.fullmatch(meta["intent_ack"]))
        else: valid = False
        if not valid: raise ChannelError("invalid metadata")
    if meta.get("scope", {}).get("job_id") != frame["job_id"]:
        raise ChannelError("invalid identity")
    return _json(frame)


def _valid_keys():
    return {"id", "scope", "before_sha256", "after_sha256", "semantic_sha256", "business_sha256", "before_bytes", "after_bytes", "semantic_bytes"}


def _read(readline):
    raw = readline(MAX_FRAME + 1)
    if type(raw) is not bytes or len(raw) > MAX_FRAME or not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ChannelError("invalid frame")
    try:
        def pairs(items):
            out = {}
            for k, v in items:
                if k in out: raise ValueError("duplicate key")
                out[k] = v
            return out
        return json.loads(raw[:-1].decode("utf-8"), object_pairs_hook=pairs)
    except Exception as exc:
        raise ChannelError("invalid frame") from exc


class ChildChannel:
    def __init__(self, readline, write, flush, *, plan_sha256, job_id, nonce, scope, after_id):
        self.readline, self.write, self.flush = readline, write, flush
        _validate_scope(scope)
        if scope["job_id"] != job_id or type(after_id) is not int or not scope["min_id"] - 1 <= after_id <= scope["max_id"]:
            raise ChannelError("invalid journal cursor")
        self.scope, self.cursor = dict(scope), after_id
        self.plan, self.job, self.nonce = plan_sha256, job_id, nonce
        self.seq, self.poisoned = 0, False
        self.rows, self.changed, self.verified, self.last_safe_id, self.pending = 0, 0, 0, after_id, {}
        self.last_ack_sha256 = None

    def append(self, kind, metadata):
        if self.poisoned: raise ChannelError("channel poisoned")
        if kind == "receipt" and self.rows >= 10: raise ChannelError("batch limit reached")
        if kind == "intent" and len(self.pending) >= 10: raise ChannelError("batch limit reached")
        self.seq += 1
        req = {"v": 1, "plan_sha256": self.plan, "job_id": self.job, "nonce": self.nonce,
               "seq": self.seq, "kind": kind, "metadata": metadata}
        try:
            if metadata.get("scope") != self.scope or metadata.get("id", 0) <= self.last_safe_id:
                raise ChannelError("invalid row ordering or scope")
            if kind == "intent" and (metadata["id"] in self.pending or metadata["id"] <= self.last_safe_id):
                raise ChannelError("duplicate or replayed intent")
            if kind == "receipt" and metadata["status"] == "changed":
                prior = self.pending.get(metadata["id"])
                if not prior or prior[0] != {k:v for k,v in metadata.items() if k not in {"intent_ack","status"}} or prior[1] != metadata["intent_ack"]:
                    raise ChannelError("receipt does not match intent")
            raw = _identity(req) + b"\n"
            if len(raw) > MAX_FRAME: raise ChannelError("oversized frame")
            pos = 0
            while pos < len(raw):
                n = self.write(raw[pos:])
                if type(n) is not int or n <= 0 or n > len(raw) - pos: raise ChannelError("incomplete write")
                pos += n
            self.flush()
            ack = _read(self.readline)
            proof = hashlib.sha256(raw[:-1]).hexdigest()
            if (type(ack) is not dict or set(ack) != {"v", "plan_sha256", "job_id", "nonce", "seq", "request_sha256", "append_sha256"} or
                    type(ack["v"]) is not int or ack["v"] != 1 or ack["plan_sha256"] != self.plan or ack["job_id"] != self.job or ack["nonce"] != self.nonce or
                    type(ack["seq"]) is not int or ack["seq"] != self.seq or ack["request_sha256"] != proof or type(ack["append_sha256"]) is not str or not _HEX.fullmatch(ack["append_sha256"])):
                raise ChannelError("ack mismatch")
            self.last_ack_sha256 = ack["append_sha256"]
            if kind == "intent": self.pending[metadata["id"]] = ({k:v for k,v in metadata.items()}, ack["append_sha256"])
            else:
                self.rows += 1
                self.last_safe_id = metadata["id"]
                if metadata["status"] == "changed": self.changed += 1; self.pending.pop(metadata["id"], None)
                else: self.verified += 1
            return ack["append_sha256"]
        except Exception as exc:
            self.poisoned = True
            if isinstance(exc, ChannelError): raise
            raise ChannelError("channel outcome unknown") from None

    def summary(self):
        return {"acknowledged_rows": self.rows, "changed_rows": self.changed,
                "last_safe_id": self.last_safe_id, "pending_intents": len(self.pending),
                "last_ack_sha256": self.last_ack_sha256, "verified_rows": self.verified}


class ParentChannel:
    """Serve one request; caller owns transport and durable Segment."""
    def __init__(self, readline, write, flush, segment, *, plan_sha256, job_id, nonce, scope, after_id, guard):
        self.readline, self.write, self.flush, self.segment = readline, write, flush, segment
        _validate_scope(scope)
        if scope["job_id"] != job_id or type(after_id) is not int or not scope["min_id"] - 1 <= after_id <= scope["max_id"]:
            raise ChannelError("invalid journal cursor")
        self.scope, self.cursor = dict(scope), after_id
        if not callable(guard): raise ChannelError("guard required")
        self.guard = guard
        self.plan, self.job, self.nonce, self.seq = plan_sha256, job_id, nonce, 0
        self.rows, self.changed, self.verified, self.last_safe_id, self.pending = 0, 0, 0, after_id, {}
        self.last_ack_sha256 = None
        self.poisoned = False

    def serve_one(self):
        if self.poisoned: raise ChannelError("channel poisoned")
        try:
            req = _read(self.readline)
            wire = _identity(req)
            if (req["plan_sha256"] != self.plan or req["job_id"] != self.job or req["nonce"] != self.nonce or req["seq"] != self.seq + 1):
                raise ChannelError("identity or sequence mismatch")
            meta = req["metadata"]
            if meta["scope"] != self.scope or meta["id"] <= self.last_safe_id:
                raise ChannelError("invalid row ordering or scope")
            if req["kind"] == "intent" and (len(self.pending) >= 10 or meta["id"] in self.pending): raise ChannelError("duplicate or excessive intent")
            if req["kind"] == "receipt" and self.rows >= 10: raise ChannelError("batch limit reached")
            if req["kind"] == "receipt" and meta["status"] == "changed":
                prior = self.pending.get(meta["id"])
                if not prior or prior[0] != {k:v for k,v in meta.items() if k not in {"intent_ack","status"}} or prior[1] != meta["intent_ack"]:
                    raise ChannelError("receipt does not match intent")
            digest = hashlib.sha256(wire).hexdigest()
            method = self.segment.record_intent if req["kind"] == "intent" else self.segment.record_receipt
            if self.guard() is not True: raise ChannelError("guard unavailable")
            durable_ack = method(req["metadata"])
            if type(durable_ack) is not str or not _HEX.fullmatch(durable_ack):
                raise ChannelError("durable append unacknowledged")
            ack = {"v": 1, "plan_sha256": self.plan, "job_id": self.job, "nonce": self.nonce,
                   "seq": req["seq"], "request_sha256": digest, "append_sha256": durable_ack}
            if self.guard() is not True: raise ChannelError("guard unavailable")
            out = _json(ack) + b"\n"; pos = 0
            while pos < len(out):
                n = self.write(out[pos:])
                if type(n) is not int or n <= 0 or n > len(out)-pos: raise ChannelError("incomplete write")
                pos += n
            self.flush(); self.seq += 1; self.last_ack_sha256 = durable_ack
            if req["kind"] == "intent": self.pending[meta["id"]] = (dict(meta), durable_ack)
            else:
                self.rows += 1; self.last_safe_id = meta["id"]
                if meta["status"] == "changed": self.changed += 1; self.pending.pop(meta["id"], None)
                else: self.verified += 1
            return durable_ack
        except Exception:
            self.poisoned = True
            raise

    def summary(self):
        return {"acknowledged_rows": self.rows, "changed_rows": self.changed,
                "last_safe_id": self.last_safe_id, "pending_intents": len(self.pending),
                "last_ack_sha256": self.last_ack_sha256, "verified_rows": self.verified}
