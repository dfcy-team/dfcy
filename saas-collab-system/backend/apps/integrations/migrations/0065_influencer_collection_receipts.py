from django.db import migrations, models
from django.db.migrations.recorder import MigrationRecorder
import django.db.models.deletion


class CreateReceipts(migrations.CreateModel):
    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        db = schema_editor.connection
        if ("integrations", "0063_native_collection_receipts") not in MigrationRecorder(db).applied_migrations():
            return super().database_forwards(app_label, schema_editor, from_state, to_state)
        # The production migration predates the GitHub branch merge. Never recreate its table.
        model = to_state.apps.get_model(app_label, self.name)
        table = model._meta.db_table
        with db.cursor() as cursor:
            columns = db.introspection.get_table_description(cursor, table)
            keys = db.introspection.get_constraints(cursor, table)
        if ({col.name for col in columns} != {field.column for field in model._meta.local_fields}
                or not any(k["unique"] and list(k["columns"]) == ["sync_run_id", "unit_key"] for k in keys.values())
                or not any(k.get("foreign_key") == ("integrations_syncrun", "id") and
                           list(k["columns"]) == ["sync_run_id"] for k in keys.values())):
            raise RuntimeError("Existing collection receipt schema differs; reconcile before continuing.")

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if ("integrations", "0063_native_collection_receipts") not in MigrationRecorder(schema_editor.connection).applied_migrations():
            super().database_backwards(app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):
    dependencies = [("integrations", "0064_merge_video_spu")]
    operations = [
        migrations.AlterField(
            model_name="connectioncapability", name="capability_code",
            field=models.CharField(max_length=30, choices=[
                ("PRODUCT", "Product"), ("CATEGORY", "Category"), ("LISTING", "Listing"),
                ("PRICE", "Price"), ("ORDER", "Order"), ("INVENTORY", "Inventory"),
                ("FULFILLMENT", "Fulfillment"), ("WAREHOUSE", "Warehouse"),
                ("RETURN_REFUND", "Return and refund"), ("SETTLEMENT", "Settlement"),
                ("PAYMENT", "Payment"), ("ADVERTISING", "Advertising"), ("AFFILIATE", "Affiliate"),
                ("CREATOR", "TikTok creator"), ("VIDEO", "TikTok video"),
                ("REVIEW", "Review"), ("REPORT", "Report"), ("WEBHOOK", "Webhook")]),
        ),
        migrations.AlterField(
            model_name="syncjob", name="resource_type",
            field=models.CharField(max_length=40, choices=[
                ("advertising_report", "Advertising report"), ("platform_product", "Platform product"),
                ("sales_order", "Sales order"), ("affiliate_order", "Affiliate order"),
                ("creator_profile", "TikTok creator profile"), ("video_metrics", "TikTok video metrics"),
                ("refund_return", "Refund or return"), ("inventory_snapshot", "Inventory snapshot"),
                ("inbound", "Inbound"), ("shipment", "Shipment"),
                ("settlement_bill", "Settlement bill"), ("withdrawal", "Withdrawal"),
                ("mock_record", "Mock record")]),
        ),
        CreateReceipts(name="CollectionUnitReceipt", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("unit_key", models.CharField(max_length=80)),
            ("result", models.JSONField(default=dict)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("sync_run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                related_name="collection_receipts", to="integrations.syncrun")),
        ], options={"constraints": [models.UniqueConstraint(
            fields=("sync_run", "unit_key"), name="uniq_collection_run_unit")]}),
    ]
