from .platform_stock_views import PlatformWarehouseStockView, PlatformWarehouseStockOptionsView
from django.urls import path
from .inventory_observation_views import InventoryObservationSettingsView

from .code_rule_views import ArchiveCodeRuleView
from .views import MasterDataCollectionView, MasterDataDetailView, MasterDataStatusView, PlatformCatalogView, PlatformSiteMigrationView, StorePersonOptionsView


urlpatterns = [
    path("platform-stock-warehouses/", PlatformWarehouseStockOptionsView.as_view(), name="platform-stock-warehouse-options"),
    path("warehouses/<int:pk>/regional-stock/", PlatformWarehouseStockView.as_view(), name="platform-warehouse-stock"),
    path("inventory-observation-settings/", InventoryObservationSettingsView.as_view(), name="inventory-observation-settings"),
    path("archive-code-rules/", ArchiveCodeRuleView.as_view(), name="archive-code-rules"),
    path("platforms/catalog/", PlatformCatalogView.as_view(), name="platform-catalog"),
    path("store-person-options/", StorePersonOptionsView.as_view(), name="store-person-options"),
    path("platform-sites/migration-preview/", PlatformSiteMigrationView.as_view(), name="platform-site-migration"),
    path("<str:resource>/", MasterDataCollectionView.as_view(), name="master-data-collection"),
    path("<str:resource>/<int:pk>/", MasterDataDetailView.as_view(), name="master-data-detail"),
    path("<str:resource>/<int:pk>/status/", MasterDataStatusView.as_view(), name="master-data-status"),
]
