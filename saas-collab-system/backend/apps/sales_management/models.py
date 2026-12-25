"""Sales-owned operating demand and compatibility imports for customer facts.

Customer sales facts, sync state, quality checks, and exports remain in their
canonical applications; operating demand is owned by sales management.
"""

from apps.commerce.models import (
    InventorySnapshot,
    RefundReturn,
    RefundReturnItem,
    SalesOrder,
    SalesOrderItem,
)
from apps.integrations.models import APIDataQualityCheck, SyncCursor, SyncJob, SyncRun
from apps.reports.models import ReportExportRequest
from .review_models import ProductReview, ReviewReply, ReviewSettings  # noqa: F401
from .registration_models import OrderRegistration, PendingOrderDetail, RegistrationEvidence, RegistrationImportBatch
from .operating_models import OperatingOrder, OperatingOrderLine, OperatingSuggestion
from .aftersales_models import AftersalesCase, WarehouseReturnReceipt, WarehouseReturnLine, ReturnAllocation, AftersalesSyncSettings
from .snapshot_models import SalesNineSnapshot
from .warehouse_order_models import OrderWarehouseLookup, WarehouseOutboundLine


SalesOrderLine = SalesOrderItem
SalesReturn = RefundReturn
DataQualityIssue = APIDataQualityCheck
SalesExportRequest = ReportExportRequest
SyncSource = SyncJob


__all__ = [
    "APIDataQualityCheck",
    "DataQualityIssue",
    "InventorySnapshot",
    "OperatingOrder",
    "OperatingOrderLine",
    "OperatingSuggestion",
    "RefundReturn",
    "RefundReturnItem",
    "ReportExportRequest",
    "SalesExportRequest",
    "SalesOrder",
    "SalesOrderItem",
    "SalesOrderLine",
    "SalesNineSnapshot",
    "SalesReturn",
    "SyncCursor",
    "SyncJob",
    "SyncRun",
    "SyncSource",
]
