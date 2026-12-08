"""Durable bounded metadata journal for replenishment row audit events (Linux)."""
import hashlib
import json
import os
import re
import stat

from batch import BatchError, _validate_scope

try:
    import fcntl
except ImportError:  # Module remains importable so platform-skipped tests can load.
    fcntl = None

_HEX = re.compile(r"^[0-9a-f]{64}$")
_ZERO = "0" * 64
_META = {"id", "scope", "before_sha256", "after_sha256", "semantic_sha256",
         "business_sha256", "before_bytes", "after_bytes", "semantic_bytes"}
_MAX_RECORD = 16 * 1024
_RECEIPT_RESERVATION = 16 * 1024
_FORMAT = "replenishment-audit-v1"


class AuditSegmentError(ValueError):
    pass


class AppendUnknown(AuditSegmentError):
    """A write may have reached disk; this writer is poisoned."""


def _canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _valid_metadata(meta):
    if type(meta) is not dict or set(meta) != _META:
        raise AuditSegmentError("metadata keys must exactly match batch metadata")
    try:
        _validate_scope(meta["scope"])
    except (BatchError, KeyError) as exc:
        raise AuditSegmentError("invalid scope") from exc
    if type(meta["id"]) is not int or meta["id"] <= 0 or meta["id"] > 2**63 - 1:
        raise AuditSegmentError("invalid id")
    if not meta["scope"]["min_id"] <= meta["id"] <= meta["scope"]["max_id"]:
        raise AuditSegmentError("id outside scope")
    for k in ("before_sha256", "after_sha256", "semantic_sha256", "business_sha256"):
        if type(meta[k]) is not str or not _HEX.fullmatch(meta[k]):
            raise AuditSegmentError("invalid metadata hash")
    for k in ("before_bytes", "after_bytes", "semantic_bytes"):
        if type(meta[k]) is not int or meta[k] < 0 or meta[k] > 33_554_432:
            raise AuditSegmentError("invalid byte count")


def _path_check(path):
    path = os.fspath(path)
    if type(path)is not str or not os.path.isabs(path):raise AuditSegmentError('absolute path required')
    path = os.path.abspath(path)
    cur = os.path.sep
    for part in path.split(os.path.sep)[1:-1]:
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise AuditSegmentError("symlink ancestor refused")
    return path


def _digest(record):
    return hashlib.sha256(_canonical(record)).hexdigest()


def inspect(path, *, max_bytes=64 * 1024 * 1024):
    """Stream-verify a segment, preserving malformed files untouched."""
    path = _path_check(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > max_bytes:
            raise AuditSegmentError("unsafe or oversized segment")
        counts, pending = {"intent": 0, "receipt": 0}, {}
        prev, seq, total, header_plan = _ZERO, 0, 0, None
        with os.fdopen(os.dup(fd), "rb") as f:
            while True:
                line = f.readline(_MAX_RECORD + 1)
                if not line:
                    break
                total += len(line)
                if total > max_bytes or len(line) > _MAX_RECORD or not line.endswith(b"\n"):
                    raise AuditSegmentError("oversized or torn record")
                try:
                    rec = json.loads(line[:-1].decode("utf-8"))
                except Exception as exc:
                    raise AuditSegmentError("invalid JSON record") from exc
                if type(rec) is not dict or _canonical(rec) + b"\n" != line:
                    raise AuditSegmentError("record is not canonical JSON")
                if set(rec) != {"seq", "prev_sha256", "event", "metadata", "digest"}:
                    raise AuditSegmentError("invalid record shape")
                digest = rec.pop("digest")
                if (type(rec["seq"]) is not int or rec["seq"] != seq or
                        type(rec["prev_sha256"]) is not str or rec["prev_sha256"] != prev or
                        type(digest) is not str or not _HEX.fullmatch(digest) or _digest(rec) != digest):
                    raise AuditSegmentError("broken hash chain")
                if seq == 0:
                    h = rec["metadata"]
                    if (rec["event"] != "header" or type(h) is not dict or
                            set(h) != {"format", "plan_sha256"} or h["format"] != _FORMAT or
                            type(h["plan_sha256"]) is not str or not _HEX.fullmatch(h["plan_sha256"])):
                        raise AuditSegmentError("invalid header")
                    header_plan=h['plan_sha256']
                else:
                    event, meta = rec["event"], rec["metadata"]
                    if event == "intent":
                        _valid_metadata(meta)
                        if len(pending) >= 10 or meta["id"] in pending:
                            raise AuditSegmentError("too many or duplicate pending intents")
                        pending[meta["id"]] = (meta, digest)
                    elif event == "receipt":
                        if type(meta) is not dict or meta.get("status") not in ("verified", "changed"):
                            raise AuditSegmentError("invalid receipt")
                        status = meta["status"]
                        fields = _META | {"status"} if status == "verified" else _META | {"intent_ack", "status"}
                        raw = {k: v for k, v in meta.items() if k not in {"status", "intent_ack"}}
                        _valid_metadata(raw)
                        if set(meta) != fields:
                            raise AuditSegmentError("invalid receipt fields")
                        if status == "verified":
                            if raw['id']in pending:raise AuditSegmentError('verified receipt conflicts with unresolved intent')
                            if raw["before_sha256"] != raw["after_sha256"]:
                                raise AuditSegmentError("verified receipt hash mismatch")
                        else:
                            prior = pending.get(raw["id"])
                            if (not prior or prior[0] != raw or type(meta["intent_ack"]) is not str or
                                    meta["intent_ack"] != prior[1]):
                                raise AuditSegmentError("receipt does not match intent")
                            del pending[raw["id"]]
                    else:
                        raise AuditSegmentError("invalid event")
                    counts[event] += 1
                prev, seq = digest, seq + 1
        if seq == 0:
            raise AuditSegmentError("empty segment")
        after = os.fstat(fd)
        path_st = os.stat(path, follow_symlinks=False)
        identity=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_nlink)
        if identity(st)!=identity(after)or identity(after)!=identity(path_st):
            raise AuditSegmentError("segment changed during inspection")
        return {"records": seq, "intents": counts["intent"], "receipts": counts["receipt"],
                "last_sha256": prev, "plan_sha256": header_plan,
                "pending": [{"metadata": m, "ack": a} for m, a in pending.values()],
                "durability_verified": False}
    finally:
        os.close(fd)


class Segment:
    def __init__(self, path, plan_sha256, guard, max_bytes=64 * 1024 * 1024, resume=False):
        if type(resume)is not bool:raise AuditSegmentError('resume must be boolean')
        if fcntl is None:
            raise AuditSegmentError("Segment requires Linux flock")
        if type(plan_sha256) is not str or not _HEX.fullmatch(plan_sha256):
            raise AuditSegmentError("invalid plan hash")
        if not callable(guard):
            raise AuditSegmentError("guard must be callable")
        if type(max_bytes) is not int or max_bytes < 1024 or max_bytes > 64 * 1024 * 1024:
            raise AuditSegmentError("invalid segment budget")
        self.path, self.max_bytes, self.poisoned, self.guard = _path_check(path), max_bytes, False, guard
        flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        if not resume:
            flags |= os.O_CREAT | os.O_EXCL
        self.fd = os.open(self.path, flags, 0o600)
        try:
            st = os.fstat(self.fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise AuditSegmentError("segment must be regular single-link file")
            self.expected_size,self.expected_mtime=st.st_size,st.st_mtime_ns
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._pin()
            if resume:
                result = inspect(self.path, max_bytes=max_bytes)
                if result["pending"]:
                    raise AuditSegmentError("resume requires no unresolved intent")
                if result["plan_sha256"] != plan_sha256:
                    raise AuditSegmentError("plan hash mismatch")
                self._guard()
                dfd = os.open(os.path.dirname(self.path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
                try:
                    self._guard()
                    self._pin()
                    os.fsync(self.fd)
                    self._guard()
                    os.fsync(dfd)
                    self._guard()
                    self._pin()
                    if os.fstat(self.fd).st_size != st.st_size:
                        raise AuditSegmentError("segment changed during resume sync")
                except Exception as exc:
                    self.poisoned = True
                    raise AuditSegmentError("resume durability confirmation failed") from exc
                finally:
                    os.close(dfd)
                self.seq, self.prev = result["records"], result["last_sha256"]
                self.pending = {p["metadata"]["id"]: (p["metadata"], p["ack"]) for p in result["pending"]}
                self.durability_ready = True
            else:
                self.seq, self.prev = 0, _ZERO
                self.pending = {}
                self._append("header", {"format": _FORMAT, "plan_sha256": plan_sha256})
                try:
                    self._guard()
                    dfd = os.open(os.path.dirname(self.path), os.O_RDONLY)
                    try:
                        os.fsync(dfd)
                    finally:
                        os.close(dfd)
                except Exception as exc:
                    self.poisoned = True
                    raise AppendUnknown("directory sync outcome unknown") from exc
                self.durability_ready = True
        except Exception:
            os.close(self.fd)
            raise

    def _pin(self,verify_content=True):
        st = os.stat(self.path, follow_symlinks=False)
        fst = os.fstat(self.fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or (st.st_dev, st.st_ino) != (fst.st_dev, fst.st_ino):
            self.poisoned=True
            raise AuditSegmentError("segment path identity changed")
        if verify_content and (fst.st_size!=self.expected_size or fst.st_mtime_ns!=self.expected_mtime):
            self.poisoned=True
            raise AppendUnknown('segment changed outside acknowledged appends')

    def _guard(self):
        try:
            if self.guard() is not True:
                raise AuditSegmentError("live guard is not strict True")
        except Exception as exc:
            raise AuditSegmentError("live guard failed") from exc

    @property
    def remaining_bytes(self):
        return self.max_bytes - os.fstat(self.fd).st_size

    def can_start_row(self):
        return self.remaining_bytes >= 2 * _MAX_RECORD + len(self.pending) * _RECEIPT_RESERVATION

    def _append(self, event, metadata):
        if self.poisoned:
            raise AppendUnknown("writer is poisoned")
        self._pin()
        self._guard()
        expected_size = self.expected_size
        if expected_size + 1 > self.max_bytes:
            raise AuditSegmentError("segment budget exhausted")
        body = {"seq": self.seq, "prev_sha256": self.prev, "event": event, "metadata": metadata}
        digest = _digest(body)
        wire = _canonical(dict(body, digest=digest)) + b"\n"
        if len(wire) > _MAX_RECORD or expected_size + len(wire) > self.max_bytes:
            raise AuditSegmentError("segment budget exhausted")
        try:
            self._pin()
            if os.fstat(self.fd).st_size != expected_size:
                raise OSError("unexpected segment size")
            view = memoryview(wire)
            while view:
                written = os.write(self.fd, view)
                if written <= 0:
                    raise OSError("zero length write")
                view = view[written:]
            self._guard()
            os.fsync(self.fd)
            self._pin(verify_content=False)
            if os.fstat(self.fd).st_size!=expected_size+len(wire):raise OSError('unexpected appended size')
            os.lseek(self.fd, expected_size, os.SEEK_SET)
            if os.read(self.fd, len(wire)) != wire:
                raise OSError("tail readback mismatch")
            self._guard()
        except Exception as exc:
            self.poisoned = True
            raise AppendUnknown("append outcome unknown; reconcile segment") from exc
        self.seq, self.prev = self.seq + 1, digest
        self.expected_size=expected_size+len(wire)
        self.expected_mtime=os.fstat(self.fd).st_mtime_ns
        return digest

    def record_intent(self, metadata):
        metadata=json.loads(_canonical(metadata))
        _valid_metadata(metadata)
        if len(self.pending) >= 10 or metadata["id"] in self.pending:
            raise AuditSegmentError("too many or duplicate pending intents")
        prospective = dict(metadata, intent_ack="0" * 64, status="changed")
        if len(_canonical({"seq": self.seq + 1, "prev_sha256": "0" * 64, "event": "receipt",
                           "metadata": prospective, "digest": "0" * 64}) + b"\n") > _MAX_RECORD:
            raise AuditSegmentError("matching receipt cannot fit a record")
        intent_wire = _canonical({"seq": self.seq, "prev_sha256": self.prev, "event": "intent",
                                  "metadata": metadata, "digest": "0" * 64}) + b"\n"
        if self.expected_size + len(intent_wire) + (len(self.pending) + 1) * _RECEIPT_RESERVATION > self.max_bytes:
            raise AuditSegmentError("insufficient budget for intent and receipt reservations")
        ack = self._append("intent", metadata)
        self.pending[metadata["id"]] = (metadata, ack)
        return ack

    def record_receipt(self, receipt):
        receipt=json.loads(_canonical(receipt))
        if type(receipt) is not dict or receipt.get("status") not in ("verified", "changed"):
            raise AuditSegmentError("invalid receipt")
        status = receipt["status"]
        meta = {k: v for k, v in receipt.items() if k not in {"status", "intent_ack"}}
        _valid_metadata(meta)
        if status == "verified":
            if meta['id']in self.pending:raise AuditSegmentError('verified receipt conflicts with unresolved intent')
            if set(receipt) != _META | {"status"} or meta["before_sha256"] != meta["after_sha256"]:
                raise AuditSegmentError("invalid verified receipt")
            if self.remaining_bytes - len(_canonical({"seq": self.seq, "prev_sha256": self.prev,
                    "event": "receipt", "metadata": receipt, "digest": "0" * 64}) + b"\n") < len(self.pending) * _RECEIPT_RESERVATION:
                raise AuditSegmentError("verified receipt would consume reserved capacity")
        else:
            if set(receipt) != _META | {"intent_ack", "status"}:
                raise AuditSegmentError("invalid changed receipt")
            prior = self.pending.get(meta["id"])
            if not prior or prior[0] != meta or receipt["intent_ack"] != prior[1]:
                raise AuditSegmentError("receipt does not match intent")
            if type(receipt["intent_ack"]) is not str or not _HEX.fullmatch(receipt["intent_ack"]):
                raise AuditSegmentError("invalid intent ack")
            if len(_canonical({"seq": self.seq, "prev_sha256": self.prev, "event": "receipt",
                               "metadata": receipt, "digest": "0" * 64}) + b"\n") > _RECEIPT_RESERVATION:
                raise AuditSegmentError("receipt exceeds reserved capacity")
        ack = self._append("receipt", receipt)
        if status == "changed":
            del self.pending[meta["id"]]
        return ack

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
