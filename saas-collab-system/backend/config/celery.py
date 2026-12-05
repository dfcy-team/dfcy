import os

from celery import Celery


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("config", include=["apps.sales_management.board_availability", "apps.products.monthly_cost_schedule", "apps.sales_management.inventory_age_schedule", "apps.inventory_notifications.tasks", "apps.commerce.inventory_batch_tasks", "apps.sales_management.inventory_dashboard_precompute_tasks"])
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@app.task(bind=True)
def debug_task(self):
    print(f"Request: {self.request!r}")
