from django.urls import path

from .agent_v2 import DeviceAPI, PairLimit
from .views import (
    append_task_log,
    append_task_screenshot,
    claim_task,
    complete_task,
    fail_task,
    health,
    task_heartbeat,
)


urlpatterns = [
    path("health/", health, name="rpa-health"),
    path("tasks/claim/", claim_task, name="rpa-task-claim"),
    path("tasks/<int:task_id>/heartbeat/", task_heartbeat, name="rpa-task-heartbeat"),
    path("tasks/<int:task_id>/logs/", append_task_log, name="rpa-task-logs"),
    path("tasks/<int:task_id>/screenshots/", append_task_screenshot, name="rpa-task-screenshots"),
    path("tasks/<int:task_id>/complete/", complete_task, name="rpa-task-complete"),
    path("tasks/<int:task_id>/fail/", fail_task, name="rpa-task-fail"),
    path("v2/pair/", DeviceAPI.as_view(op="pair", throttle_classes=[PairLimit])),
    path("v2/heartbeat/", DeviceAPI.as_view(op="heartbeat")),
    path("v2/discovery/", DeviceAPI.as_view(op="discovery")),
    path("v2/tasks/claim/", DeviceAPI.as_view(op="claim")),
    path("v2/attempts/<int:attempt_id>/heartbeat/", DeviceAPI.as_view(op="renew")),
    path("v2/attempts/<int:attempt_id>/events/", DeviceAPI.as_view(op="events")),
    path("v2/attempts/<int:attempt_id>/query/", DeviceAPI.as_view(op="query")),
    path("v2/attempts/<int:attempt_id>/finish/", DeviceAPI.as_view(op="finish")),
]
