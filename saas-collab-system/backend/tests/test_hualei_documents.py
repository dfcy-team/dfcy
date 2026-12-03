import pytest
from rest_framework.exceptions import ValidationError
from apps.integrations.hualei_document_contract import INBOUND_RESOURCE as INBOUND, SHIPMENT_RESOURCE as SHIPMENT, document_scope, parse_document, query_pages, cursor_index, quantity


def parse(row, resource=INBOUND):
    return parse_document(row, resource, warehouse_code="KIT05", partner_code="S7732", observed_at="2026-12-03T00:00:00Z", query_reference_no="PLATFORM-REF")


def test_deferred_platform_references():
    assert document_scope(SHIPMENT, {}, allow_incomplete=True) == {"order_numbers": []}
    with pytest.raises(ValidationError): document_scope(SHIPMENT, {})
    assert query_pages(SHIPMENT, {"order_numbers": ["A", "B"]}) == [{"lstOrderNo": ["A"]}, {"lstOrderNo": ["B"]}]


def test_transfer_partial_duplicates_unknown_quantity_and_raw_time():
    result = parse({"success": True, "order": {"customerCode": "S7732", "warehouseCode": "KIT05", "orderNo": "IN1", "inStorageType": 2, "transferWarehouseCode": "KIT07", "createTime": "2026-12-01 09:00:00"}, "boxs": [{"custBoxNo": "B", "items": [{"sku": "S7732-SKU", "qty": 1}, {"sku": "S7732-SKU", "qty": 2}]}]})
    assert result["coverage"] == "transfer_inbound_only"
    assert result["created_time_raw"] == "2026-12-01 09:00:00"
    assert [x["quantity"] for x in result["lines"]] == [1, 2]
    assert all(x["received_quantity"] is None for x in result["lines"])
    assert "source_warehouse_id" not in result


def test_business_status_separate_from_shipped():
    result = parse({"success": True, "warehouseCode": "KIT05", "orderNo": "FBA1", "statusCode": 60, "shipped": False, "boxes": []}, SHIPMENT)
    assert result["status_code"] == "60" and result["shipped"] is False
    assert result["query_reference_no"] == "PLATFORM-REF"
    with pytest.raises(ValidationError): parse({"success": True, "warehouseCode": "KIT09"}, SHIPMENT)


def test_cursor_and_time_scope():
    scope = document_scope(INBOUND, {"start_update_time": "2026-12-01 00:00:00", "end_update_time": "2026-12-03 00:00:00"})
    assert len(query_pages(INBOUND, scope)) == 2
    _, fingerprint = cursor_index(None, INBOUND, scope, "KIT05", 2)
    cursor = f"hualei-doc-v1:{fingerprint}:1"
    assert cursor_index(cursor, INBOUND, scope, "KIT05", 2)[0] == 1
    with pytest.raises(ValidationError): cursor_index(cursor, INBOUND, scope, "KIT07", 2)


@pytest.mark.parametrize("value", [True, -1, 1.2, "1.2", 9223372036854775808])
def test_invalid_quantity(value):
    with pytest.raises(ValidationError): quantity(value, "qty")


def test_document_transport_gate_and_write_rejection(monkeypatch, settings):
    from tests.test_hualei_wms import client
    from rest_framework.exceptions import PermissionDenied
    c, http = client()
    monkeypatch.setattr(c, "preflight", lambda: None)
    settings.HUALEI_WMS_DOCUMENTS_ENABLED = False
    with pytest.raises(PermissionDenied): c._request("searchFbaOrder", '{"lstOrderNo":["A"]}')
    assert not http.calls
    settings.HUALEI_WMS_DOCUMENTS_ENABLED = True
    with pytest.raises(PermissionDenied): c._request("createAuditFbaOrder", "{}")
    assert not http.calls


@pytest.mark.django_db
def test_document_adapter_roundtrip_and_readonly_api(settings):
    from apps.commerce.tests.test_warehouse_documents import WarehouseDocumentStorageTests
    from apps.integrations.hualei_documents import HualeiDocumentAdapter
    from apps.integrations.adapters import get_adapter_for_config
    from apps.integrations.warehouse_document_api import collection, detail
    from rest_framework.test import APIRequestFactory, force_authenticate
    ctx = WarehouseDocumentStorageTests(); ctx.setUp()
    adapter = get_adapter_for_config(ctx.config, ctx.job.resource_type)
    assert isinstance(adapter, HualeiDocumentAdapter)
    adapter.bind_run(ctx.run)
    record = parse({"success": True, "order": {"customerCode": "S7732", "warehouseCode": "KIT05", "orderNo": "IN1", "inStorageType": 2}, "items": [{"sku": "S7732-SKU", "qty": 3}]})
    assert adapter.persist_records(ctx.job, [record])[0]["action"] == "created"
    assert adapter.persist_records(ctx.job, [record])[0]["action"] == "skipped"
    ctx.actor.is_superuser=True; ctx.actor.save(update_fields=["is_superuser"])
    request=APIRequestFactory().get("/", {"category":"transfer_inbound"})
    force_authenticate(request,user=ctx.actor)
    response=collection(request)
    assert response.status_code == 200, response.data
    payload=response.data["data"]
    assert payload["count"] == 1 and payload["results"][0]["coverage"] == "transfer_inbound_only"
    pk=payload["results"][0]["id"]
    request=APIRequestFactory().get("/"); force_authenticate(request,user=ctx.actor)
    response=detail(request,pk)
    assert response.status_code == 200 and response.data["data"]["lines"][0]["quantity"] == 3


@pytest.mark.parametrize("version", [[], {}, True, None])
def test_malformed_version_returns_validation_error(version):
    with pytest.raises(ValidationError): document_scope(INBOUND, {"inbound_api_version":version}, allow_incomplete=True)


@pytest.mark.django_db
def test_scope_update_uses_serializer_timestamp_and_resets_cursors():
    from apps.commerce.tests.test_warehouse_documents import WarehouseDocumentStorageTests
    from apps.integrations.serializers import SyncJobSerializer
    from apps.integrations.warehouse_document_api import query_scope
    from apps.integrations.models import SyncJob, SyncCursor, IntegrationAuditLog
    from apps.integrations.sync_policy import resolve_job_scope
    from rest_framework.test import APIRequestFactory, force_authenticate
    ctx=WarehouseDocumentStorageTests(); ctx.setUp()
    ctx.actor.is_superuser=True; ctx.actor.save(update_fields=["is_superuser"])
    ctx.run.status="success"; ctx.run.save(update_fields=["status"])
    ctx.job.status=SyncJob.Status.DISABLED; ctx.job.is_enabled=False; ctx.job.save()
    assert resolve_job_scope(ctx.job)["documents"]["order_numbers"] == []
    cursor=SyncCursor.objects.create(tenant=ctx.tenant,sync_job=ctx.job,cursor_key="default",cursor_value="old")
    req=APIRequestFactory().get("/"); req.user=ctx.actor
    serialized=SyncJobSerializer(ctx.job,context={"request":req}).data
    request=APIRequestFactory().put("/", {"document_query":{"order_numbers":["IN1"]}, "expected_updated_at":serialized["updated_at"]},format="json")
    force_authenticate(request,user=ctx.actor)
    response=query_scope(request,ctx.job.pk)
    assert response.status_code == 200, response.data
    assert not SyncCursor.objects.filter(pk=cursor.pk).exists()
    assert IntegrationAuditLog.objects.filter(action="warehouse_document_query_changed").count() == 1
    ctx.job.refresh_from_db()
    assert ctx.job.sync_scope["documents"]["order_numbers"] == ["IN1"]
    assert not ctx.job.is_enabled and ctx.job.max_retry_count == 0



@pytest.mark.django_db
def test_formal_create_deferred_shipment_task_and_gate(monkeypatch):
    from apps.commerce.tests.test_warehouse_documents import WarehouseDocumentStorageTests
    from apps.integrations.views import sync_job_collection
    from apps.integrations.models import SyncJob
    from apps.integrations.hualei_documents import HualeiDocumentAdapter
    from rest_framework.test import APIRequestFactory, force_authenticate
    ctx=WarehouseDocumentStorageTests();ctx.setUp()
    ctx.actor.is_superuser=True;ctx.actor.save(update_fields=["is_superuser"])
    monkeypatch.setattr("apps.integrations.warehouse_credential_service.require_verified_warehouse",lambda auth:None)
    request=APIRequestFactory().post("/", {"integration_config_id":ctx.config.pk,"warehouse_authorization_id":ctx.auth.pk,
        "resource_type":SHIPMENT,"schedule_type":"manual","is_enabled":False},format="json")
    force_authenticate(request,user=ctx.actor)
    response=sync_job_collection(request)
    assert response.status_code == 201, response.data
    job=SyncJob.objects.get(pk=response.data["data"]["id"])
    assert not job.is_enabled and job.status == "disabled" and job.max_retry_count == 0
    assert job.sync_scope == {"execution_mode":"live_readonly","documents":{"order_numbers":[]}}
    with pytest.raises(ValidationError,match="待平台"):
        HualeiDocumentAdapter(ctx.config).validate_configuration(job)
