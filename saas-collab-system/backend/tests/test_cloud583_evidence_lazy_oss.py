import pytest
from types import SimpleNamespace

from apps.supply_chain.django_evidence import for_job
from apps.supply_chain.evidence_codec import REFERENCE, pack_payload, unpack_payload


def _job(tenant=7, country=11):
    return SimpleNamespace(tenant_id=tenant, country_id=country)


def test_inline_and_legacy_payloads_need_no_oss_alias_or_namespace():
    evidence = for_job(SimpleNamespace(tenant_id=7), _job(), settings=SimpleNamespace(
        REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False))
    inline = {"source_run_ids": ["run-1"]}
    assert evidence.unpack(inline) == inline
    packed = evidence.pack({"source_run_ids": ["r" * 40] * 30})
    assert evidence.unpack(packed)["source_run_ids"] == ["r" * 40] * 30


@pytest.mark.parametrize('tenant,country', [(True, 11), (7, True), (7, 0), (7, None)])
def test_lazy_inline_still_requires_valid_scope(tenant, country):
    with pytest.raises(ValueError):
        for_job(SimpleNamespace(tenant_id=7), _job(tenant, country),
                settings=SimpleNamespace(REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False))


def test_external_reference_resolves_oss_only_when_needed_and_fails_closed():
    actor = SimpleNamespace(tenant_id=7)
    job = _job()
    storage = _MemoryStorage()
    writer = for_job(actor, job, settings=SimpleNamespace(
        REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=True,
        RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={"raw_oss": storage})
    original = {"source_run_ids": ["run"] * 100}
    external = writer.pack(original)
    assert external["source_run_ids"].keys() == {REFERENCE}

    missing_alias = for_job(actor, job, settings=SimpleNamespace(
        REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False,
        RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={})
    with pytest.raises(Exception):
        missing_alias.unpack(external)

    reader = for_job(actor, job, settings=SimpleNamespace(
        REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False,
        RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={"raw_oss": storage})
    assert reader.unpack(external) == original
    bad_hash = {"source_run_ids": {REFERENCE: dict(external["source_run_ids"][REFERENCE], sha256="0" * 64)}}
    with pytest.raises(ValueError):
        reader.unpack(bad_hash)
    with pytest.raises(ValueError, match="tenant access mismatch"):
        for_job(SimpleNamespace(tenant_id=8), job, settings=SimpleNamespace(
            REPLENISHMENT_EVIDENCE_OSS_WRITE_ENABLED=False,
            RAW_PAYLOAD_STORAGE_NAMESPACE="cloud583-test"), storages={"raw_oss": storage})


class _MemoryStorage:
    def __init__(self):
        self.objects = {}

    def save(self, name, content):
        self.objects[name] = content.read()
        return name

    def open(self, name, mode="rb"):
        from io import BytesIO
        return BytesIO(self.objects[name])
