from django.urls import path

from . import views
from .tiktok_ads_views import tiktok_daily_spend
from .tiktok_weekly_export_views import export_tiktok_weekly_report
from .advertising_views import advertising_records


urlpatterns = [
    path("advertising/tiktok-daily-spend/", tiktok_daily_spend, name="tiktok-daily-spend"),
    path("advertising/tiktok-weekly-export/", export_tiktok_weekly_report, name="tiktok-weekly-export"),
    path("advertising/", advertising_records, name="analytics-advertising"),
    path("filters/", views.analytics_filters, name="analytics-filters"),
    path("overview/", views.analytics_overview, name="analytics-overview"),
    path("sales/", views.analytics_sales, name="analytics-sales"),
    path("inventory/", views.analytics_inventory, name="analytics-inventory"),
    path("metrics/", views.metric_definition_collection, name="analytics-metric-list"),
    path("metrics/<int:pk>/", views.metric_definition_detail, name="analytics-metric-detail"),
    path("aggregates/", views.metric_aggregate_collection, name="analytics-aggregate-list"),
    path("aggregates/<int:pk>/", views.metric_aggregate_detail, name="analytics-aggregate-detail"),
    path("aggregate-mock/", views.aggregate_mock, name="analytics-aggregate-mock"),
]
