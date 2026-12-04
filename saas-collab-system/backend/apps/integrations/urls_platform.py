from django.urls import path
from .best_glink_callbacks import receive as receive_best_glink

from .views import platform_health
from .shopee_order_push_views import receive as receive_shopee_order
from .marketplace_order_push import receive as receive_marketplace_order


urlpatterns = [
    path('best/glink/<int:config_id>/', receive_best_glink, name='best-glink-callback'),
    path('lazada/order-status/<int:config_id>/', receive_marketplace_order, {'platform': 'lazada'}, name='lazada-order-status-push'),
    path('tiktok/order-status/<int:config_id>/', receive_marketplace_order, {'platform': 'tiktok'}, name='tiktok-order-status-push'),
    path('shopee/order-status/<int:config_id>/', receive_shopee_order, name='shopee-order-status-push'),
    path("health/", platform_health, name="platform-health"),
]
