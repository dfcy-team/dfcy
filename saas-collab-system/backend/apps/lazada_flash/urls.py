from django.urls import path

from .transitions import ActivityTransition
from .devices import DeviceAdmin, PairDevice
from .bindings import Bindings, Discovery
from .lazada_execution import LazadaExecution, LazadaWorker
from .lazada_preview import LazadaSkuPreview
from .lazada_checks import LazadaChecks
from .lazada_views import LazadaWorkspace, LazadaRules, LazadaSlots

from .plans import PlanDetail, Plans
from .batches import Batches, BatchDetail, Cancel, Differences, RetryNotice

urlpatterns = [
    path("lazada/<int:store_id>/transition/", ActivityTransition.as_view()),
    path("lazada/plans/", Plans.as_view()),
    path("lazada/plans/<int:pk>/", PlanDetail.as_view()),
    path("lazada/batches/", Batches.as_view()),
    path("lazada/batches/<int:pk>/", BatchDetail.as_view()),
    path("lazada/batches/<int:pk>/notify/", RetryNotice.as_view()),
    path("lazada/batches/<int:pk>/cancel/", Cancel.as_view()),
    path("lazada/store-tasks/<int:pk>/differences/", Differences.as_view()),
    path("lazada/device/", DeviceAdmin.as_view()),
    path("lazada/pair/", PairDevice.as_view()),
    path("lazada/bindings/", Bindings.as_view()),
    path("lazada/discovery/", Discovery.as_view()),
    path("lazada/<int:store_id>/sku-preview/", LazadaSkuPreview.as_view()),
    path("lazada/<int:store_id>/execution/", LazadaExecution.as_view()),
    path("lazada/<int:store_id>/worker/", LazadaWorker.as_view()),
    path("lazada/", LazadaWorkspace.as_view()),
    path("lazada/<int:store_id>/rules/", LazadaRules.as_view()),
    path("lazada/<int:store_id>/slots/", LazadaSlots.as_view()),
    path("lazada/<int:store_id>/checks/", LazadaChecks.as_view()),
]
