import base64
import json
import zlib
from types import SimpleNamespace

import pytest
from django.test import override_settings

from apps.supply_chain.django_evidence import for_job
from apps.supply_chain.snapshot_payload import pack_payload, unpack_payload


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.saves = 0

    def save(self, name, content):
        self.saves += 1
        self.objects[name] = content.read()
        return name

    def open(self, name, mode="rb"):
        from io import BytesIO
        return BytesIO(self.objects[name])


def _scoped_job():
    return SimpleNamespace(tenant_id=7, country_id=11)


@override_settings(REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False,
                   REPLENISHMENT_EVIDENCE_STORAGE_ALIAS="raw_oss",
                   RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test")
def test_reads_json_and_legacy_zlib_with_oss_write_disabled():
    storage = MemoryStorage()
    actor = SimpleNamespace(tenant_id=7)
    evidence = for_job(actor, _scoped_job(), storages={"raw_oss": storage})
    plain = {"source_run_ids": ["run-1"]}
    assert unpack_payload(plain, evidence=evidence) == plain
    old_value = {"source_run_ids": ["r" * 20] * 80}
    raw = json.dumps(old_value["source_run_ids"], ensure_ascii=False, separators=(",", ":")).encode()
    legacy = {"source_run_ids": {"__zlib_json_v1__": base64.b64encode(zlib.compress(raw, 1)).decode()}}
    assert unpack_payload(legacy, evidence=evidence) == old_value
    packed = pack_payload({"source_run_ids": ["run"] * 500}, evidence=evidence)
    assert storage.saves == 0
    assert "__object_json_v1__" not in repr(packed)


def test_factory_rejects_cross_tenant_and_invalid_country_scope():
    storage = MemoryStorage()
    with pytest.raises(ValueError, match="tenant access mismatch"):
        for_job(SimpleNamespace(tenant_id=8), _scoped_job(), settings=SimpleNamespace(
            REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False), storages={"raw_oss": storage})
    from apps.supply_chain.raw_adapter import RawEvidenceAdapter
    with pytest.raises(ValueError, match="country_id"):
        RawEvidenceAdapter(storage, namespace="cloud583-test", tenant_id=7, country_id=0)


def test_scoped_unpack_reads_existing_oss_reference_without_write_flag():
    storage = MemoryStorage()
    actor = SimpleNamespace(tenant_id=7)
    job = _scoped_job()
    writer = for_job(actor, job, settings=SimpleNamespace(REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=True,
        RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={"raw_oss": storage})
    original = {"sales_archive_issues": [{"issue": "historical"}] * 100}
    packed = pack_payload(original, evidence=writer)
    assert storage.saves == 1
    reader = for_job(actor, job, settings=SimpleNamespace(REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False,
        RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={"raw_oss": storage})
    assert unpack_payload(packed, evidence=reader) == original
    assert storage.saves == 1
    other_country = SimpleNamespace(tenant_id=7, country_id=12)
    wrong_scope = for_job(actor, other_country, settings=SimpleNamespace(
        REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False,
        RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={"raw_oss": storage})
    with pytest.raises(ValueError):
        unpack_payload(packed, evidence=wrong_scope)
