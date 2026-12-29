from django.urls import path
from . import views
from .lazada_execution import LazadaExecution, LazadaWorker
from .lazada_preview import LazadaSkuPreview
from .lazada_checks import LazadaChecks
from .lazada_views import LazadaWorkspace, LazadaRules, LazadaSlots

urlpatterns = [
    path("lazada/<int:store_id>/sku-preview/", LazadaSkuPreview.as_view()),
    path("lazada/<int:store_id>/execution/", LazadaExecution.as_view()),
    path("lazada/<int:store_id>/worker/", LazadaWorker.as_view()),
    path("lazada/", LazadaWorkspace.as_view()),
    path("lazada/<int:store_id>/rules/", LazadaRules.as_view()),
    path("lazada/<int:store_id>/slots/", LazadaSlots.as_view()),
    path("lazada/<int:store_id>/checks/", LazadaChecks.as_view()),
    path("workspace/", views.Workspace.as_view()),
    path("configs/<int:store_id>/", views.ConfigDetail.as_view()),
    path("batches/", views.Batches.as_view()),
    path("batches/<uuid:pk>/", views.BatchDetail.as_view()),
    path("activities/<int:pk>/source/", views.CopySource.as_view()),
    path("activities/<int:pk>/", views.ActivityDetail.as_view()),
    path("previews/", views.Previews.as_view()),
    path("plans/", views.Plans.as_view()),
    path("plans/<int:pk>/", views.Plans.as_view()),
    path("notifications/", views.NotificationSettings.as_view()),
]
