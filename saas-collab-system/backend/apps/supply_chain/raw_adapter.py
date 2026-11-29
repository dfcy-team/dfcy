"""Standalone adapter from evidence codec keys to immutable RAW objects."""
import base64
import gzip
import hashlib
import json
import re
from io import BytesIO

MAX_BYTES = 8 * 1024 * 1024
MAX_ENVELOPE_BYTES = 12 * 1024 * 1024
SCHEMA = "replenishment-evidence-raw-v1"
_NAMESPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_LOGICAL = re.compile(r"replenishment-evidence/v1/([0-9a-f]{64})/([0-9a-f]{64})\Z")
_PHYSICAL = re.compile(r"raw/[A-Za-z0-9][A-Za-z0-9._-]{0,63}/tenant-[1-9][0-9]*/[0-9a-f]{32}\.json\.gz\Z")


class RawAdapterError(ValueError):
    pass


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


class RawEvidenceAdapter:
    """Expose put_if_absent/get for evidence_codec over injected RAW storage.

    Storage must provide immutable ``save(key, BytesIO)`` and ``open(key, "rb")``.
    """
    def __init__(self, storage, *, namespace, tenant_id, country_id):
        if not isinstance(namespace, str) or not _NAMESPACE.fullmatch(namespace):
            raise RawAdapterError("invalid RAW namespace")
        if type(tenant_id) is not int or tenant_id <= 0:
            raise RawAdapterError("tenant_id must be a positive integer")
        if type(country_id) is not int or country_id <= 0:
            raise RawAdapterError("country_id must be a positive integer")
        self.storage, self.namespace = storage, namespace
        self.tenant_id, self.country_id = tenant_id, country_id

    @property
    def scope(self):
        return str(self.tenant_id), str(self.country_id)

    def _identity(self, logical_key, value=None):
        match = _LOGICAL.fullmatch(logical_key) if isinstance(logical_key, str) else None
        if not match:
            raise RawAdapterError("invalid logical evidence key")
        scope_hash, digest = match.groups()
        expected_scope = hashlib.sha256(_canonical(list(self.scope))).hexdigest()
        if scope_hash != expected_scope:
            raise RawAdapterError("logical evidence scope mismatch")
        if value is not None and (not isinstance(value, bytes) or len(value) > MAX_BYTES or hashlib.sha256(value).hexdigest() != digest):
            raise RawAdapterError("logical evidence digest mismatch")
        return digest

    def physical_key(self, logical_key):
        self._identity(logical_key)
        object_id = hashlib.sha256(_canonical([SCHEMA, logical_key])).hexdigest()[:32]
        key = f"raw/{self.namespace}/tenant-{self.tenant_id}/{object_id}.json.gz"
        if not _PHYSICAL.fullmatch(key):
            raise RawAdapterError("invalid physical RAW key")
        return key

    def reference(self, logical_key):
        """Descriptor for future typed backup integration; no backup is performed."""
        return {"storage": "RAW", "namespace": self.namespace, "tenant_id": self.tenant_id,
                "country_id": self.country_id, "schema": SCHEMA,
                "object_key": self.physical_key(logical_key), "logical_key": logical_key}

    def _encode(self, key, data):
        digest = self._identity(key, data)
        envelope = {"schema": SCHEMA, "logical_key": key, "tenant_id": self.tenant_id,
                    "country_id": self.country_id, "sha256": digest, "byte_size": len(data),
                    "payload_base64": base64.b64encode(data).decode("ascii")}
        encoded = gzip.compress(_canonical(envelope), mtime=0)
        if len(encoded) > MAX_ENVELOPE_BYTES:
            raise RawAdapterError("encoded evidence envelope exceeds limit")
        return encoded

    def _decode(self, key, compressed, max_bytes):
        try:
            if not isinstance(compressed, bytes) or len(compressed) > MAX_ENVELOPE_BYTES:
                raise ValueError
            with gzip.GzipFile(fileobj=BytesIO(compressed)) as stream:
                raw = stream.read(MAX_ENVELOPE_BYTES + 1)
            if len(raw) > MAX_ENVELOPE_BYTES:
                raise ValueError
            env = json.loads(raw.decode("utf-8"))
            fields = {"schema", "logical_key", "tenant_id", "country_id", "sha256", "byte_size", "payload_base64"}
            if not isinstance(env, dict) or set(env) != fields or _canonical(env) != raw:
                raise ValueError
            digest = self._identity(key)
            if (env["schema"] != SCHEMA or env["logical_key"] != key
                    or type(env["tenant_id"]) is not int or env["tenant_id"] != self.tenant_id
                    or type(env["country_id"]) is not int or env["country_id"] != self.country_id
                    or env["sha256"] != digest
                    or type(env["byte_size"]) is not int or not 0 <= env["byte_size"] <= min(max_bytes, MAX_BYTES)):
                raise ValueError
            data = base64.b64decode(env["payload_base64"], validate=True)
            if len(data) != env["byte_size"] or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError
            return data
        except Exception as exc:
            raise RawAdapterError("missing or invalid immutable evidence object") from exc

    def put_if_absent(self, key, value):
        encoded = self._encode(key, value)
        path = self.physical_key(key)
        try:
            saved = self.storage.save(path, BytesIO(encoded))
            if saved != path:
                raise RawAdapterError("RAW storage changed immutable key")
            if self.get(key, MAX_BYTES) != value:
                raise RawAdapterError("RAW object read-back mismatch")
        except Exception:
            # Upload may have committed before its response was lost; independently verify.
            self.get(key, MAX_BYTES)

    def get(self, key, max_bytes):
        if type(max_bytes) is not int or max_bytes < 0:
            raise RawAdapterError("invalid read bound")
        path = self.physical_key(key)
        try:
            with self.storage.open(path, "rb") as source:
                compressed = source.read(MAX_ENVELOPE_BYTES + 1)
        except Exception as exc:
            raise RawAdapterError("missing or invalid immutable evidence object") from exc
        if len(compressed) > MAX_ENVELOPE_BYTES:
            raise RawAdapterError("missing or invalid immutable evidence object")
        return self._decode(key, compressed, max_bytes)
