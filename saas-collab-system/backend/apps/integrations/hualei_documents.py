"""Read-only Hualei document queries and sync adapter; never creates orders."""
import json
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .adapters import ProductionReadonlyAdapter
from .hualei_wms import HualeiWmsClient
from .hualei_document_contract import (
    DOCUMENT_RESOURCES, INBOUND_RESOURCE, SHIPMENT_RESOURCE,
    cursor_index, document_scope, parse_document, query_pages,
)


class HualeiDocumentClient(HualeiWmsClient):
    def preflight(self):
        if not getattr(settings, "HUALEI_WMS_DOCUMENTS_ENABLED", False):
            raise PermissionDenied("华磊单据只读接入尚未开启。")
        super().preflight()

    def fetch_documents(self, resource, scope, cursor=None):
        scope = document_scope(resource, scope)
        pages = query_pages(resource, scope)
        warehouse = self.authorization.external_warehouse_code
        index, fingerprint = cursor_index(cursor, resource, scope, warehouse, len(pages))
        method = "searchFbaOrder" if resource == SHIPMENT_RESOURCE else (
            "searchInStorageOrderNew" if scope["inbound_api_version"] == "new" else "searchInStorageOrder")
        body = pages[index]
        rows = self._request(method, json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        if len(rows) > 2000:
            raise ValidationError("单次单据结果过多，请缩小查询范围；未猜测分页参数。")
        if body.get("lstOrderNo") and len(rows) != 1:
            raise ValidationError("按单号查询未返回唯一查询结果，请核对平台参考号。")
        observed_at = timezone.now().isoformat()
        records = []
        for row in rows:
            record = parse_document(row, resource, warehouse_code=warehouse,
                partner_code=self.config.platform_config["partner_code"], observed_at=observed_at,
                query_reference_no=(body.get("lstOrderNo") or [""])[0])
            if record is None and body.get("lstOrderNo"):
                raise ValidationError("查询单号不属于当前授权仓库，未写入单据。")
            if record is not None:
                records.append(record)
        # Duplicate canonical documents in a response are not independent facts.
        identities = [record["external_id"] for record in records]
        if len(identities) != len(set(identities)):
            raise ValidationError("华磊查询返回重复单据号，未合并不明身份的单据。")
        return {"records": records,
                "next_cursor": f"hualei-doc-v1:{fingerprint}:{index + 1}" if index + 1 < len(pages) else "",
                "raw_responses": [],
                "document_coverage": {"provider_pagination_documented": False,
                    "provider_result_limit_confirmed": False,
                    "source_timezone_confirmed": False,
                    "transfer_chain": "inbound_only_full_transfer_pending",
                    "platform_shipments": "reference_lookup_only",
                    "query_page": index + 1, "query_pages": len(pages),
                    "other_warehouse_documents_excluded": len(rows) - len(records)}}


class HualeiDocumentAdapter(ProductionReadonlyAdapter):
    adapter_name = "hualei-document-readonly"

    def validate_configuration(self, sync_job):
        if sync_job.resource_type not in DOCUMENT_RESOURCES or not sync_job.warehouse_authorization_id:
            raise ValidationError("华磊单据任务必须绑定具体仓库。")
        if sync_job.schedule_type != "manual" or sync_job.max_retry_count != 0:
            raise ValidationError("单据查询当前仅支持手动执行且禁止自动重试。")
        # Resolve and validate explicit WMS query bounds before secret/network work.
        document_scope(sync_job.resource_type, sync_job.sync_scope.get("documents") or {})
        super().validate_configuration(sync_job)

    def _client(self):
        if self.client is None:
            if not self.warehouse_authorization:
                raise ValidationError("华磊单据任务缺少仓库授权。")
            self.client = HualeiDocumentClient(self.config, self.warehouse_authorization)
        self.client.resource_type = self.resource_type
        return self.client

    def fetch_page(self, sync_job, cursor_value=None):
        return self._client().fetch_documents(sync_job.resource_type, self.scope["documents"], cursor_value)

    def normalize_record(self, record):
        return dict(record)

    def persist_record(self, sync_job, record):
        from apps.commerce.warehouse_documents import upsert_warehouse_document
        return upsert_warehouse_document(sync_job=sync_job, source_run=self._require_run(), document=record)

    def persist_records(self, sync_job, records):
        return [self.persist_record(sync_job, record) for record in records]

    def after_page_persist(self, sync_job, page, results):
        run = self._require_run()
        run.masked_log = {**(run.masked_log or {}), "warehouse_document_coverage": page["document_coverage"]}
