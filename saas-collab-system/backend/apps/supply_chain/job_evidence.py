"""Scoped application bridge; callers must authorize the job before construction."""
from collections import OrderedDict
from .evidence_codec import pack_payload, unpack_payload
from .raw_adapter import RawEvidenceAdapter, MAX_BYTES


class JobEvidence:
    def __init__(self, storage, *, namespace, actor_tenant_id, job_tenant_id,
                 job_country_id, write_enabled=False, cache_bytes=MAX_BYTES):
        if (type(actor_tenant_id) is not int or actor_tenant_id <= 0
                or type(job_tenant_id) is not int or job_tenant_id <= 0
                or actor_tenant_id != job_tenant_id):
            raise ValueError('Job tenant access mismatch')
        if type(job_country_id) is not int or job_country_id <= 0:
            raise ValueError('country_id must be a positive integer')
        if type(cache_bytes) is not int or not 0 <= cache_bytes <= MAX_BYTES:
            raise ValueError('Invalid request cache bound')
        if type(write_enabled) is not bool:
            raise ValueError('Write flag must be boolean')
        self._storage = storage
        self._namespace = namespace
        self._tenant_id, self._country_id = job_tenant_id, job_country_id
        self._adapter = None
        self.write_enabled = write_enabled
        self.cache = OrderedDict()
        self.cache_size = 0
        self.cache_limit = cache_bytes

    @property
    def adapter(self):
        # Inline and legacy-compressed rows do not need an OSS alias or namespace.
        # Resolve and validate them only when an external reference is accessed.
        if self._adapter is None:
            storage = self._storage() if callable(self._storage) else self._storage
            self._adapter = RawEvidenceAdapter(storage, namespace=self._namespace,
                tenant_id=self._tenant_id, country_id=self._country_id)
        return self._adapter

    def put_if_absent(self, key, data):
        cached = self.cache.get(key)
        if cached is not None and cached == data:
            self.cache.move_to_end(key)
            return
        # Only promote the bytes after the adapter has independently read back
        # and verified the immutable object. A failed write never warms cache.
        self.adapter.put_if_absent(key, data)
        self._cache_verified(key, data)

    def _cache_verified(self, key, data):
        if len(data) > self.cache_limit:
            return
        if key in self.cache:
            self.cache_size -= len(self.cache.pop(key))
        while self.cache and self.cache_size + len(data) > self.cache_limit:
            _, removed = self.cache.popitem(last=False)
            self.cache_size -= len(removed)
        self.cache[key] = data
        self.cache_size += len(data)

    def get(self, key, max_bytes):
        if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_BYTES:
            raise ValueError('Invalid evidence read bound')
        if key in self.cache:
            data = self.cache[key]
            self.cache.move_to_end(key)
            if len(data) > max_bytes:
                raise ValueError('Cached evidence exceeds read bound')
            return data
        data = self.adapter.get(key, max_bytes)
        self._cache_verified(key, data)
        return data

    def pack(self, payload):
        tenant, country = str(self._tenant_id), str(self._country_id)
        return pack_payload(payload, self if self.write_enabled else None,
                            tenant_id=tenant, country_id=country)

    def unpack(self, payload):
        tenant, country = str(self._tenant_id), str(self._country_id)
        return unpack_payload(payload, self, tenant_id=tenant, country_id=country)
