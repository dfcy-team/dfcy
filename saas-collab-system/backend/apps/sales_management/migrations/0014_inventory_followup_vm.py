import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales_management", "0013_warehouse_lookup_requested_index"),
        ("tenants", "0002_department_leader_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.CreateModel(
        name="InventoryFollowup",
        fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("title", models.CharField(max_length=200)),
            ("status", models.CharField(choices=[("pending", "待处理"), ("in_progress", "处理中"), ("completed", "已完成")], default="pending", max_length=20)),
            ("site_code", models.CharField(max_length=8)),
            ("warehouse_id", models.PositiveBigIntegerField(blank=True, null=True)),
            ("reference_no", models.CharField(blank=True, max_length=100)),
            ("note", models.TextField(blank=True)),
            ("events", models.JSONField(blank=True, default=list)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("updated_at", models.DateTimeField(auto_now=True)),
            ("assignee", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="inventory_followups", to=settings.AUTH_USER_MODEL)),
            ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_inventory_followups", to=settings.AUTH_USER_MODEL)),
            ("tenant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="inventory_followups", to="tenants.tenant")),
        ],
        options={"ordering": ["-updated_at", "-pk"], "indexes": [models.Index(fields=["tenant", "status", "updated_at"], name="sales_mgmt_tenant__ae3382_idx")]},
    )]
