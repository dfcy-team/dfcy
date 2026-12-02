from django.db import migrations, models


def check_legacy_rollback(apps, schema_editor):
    Batch = apps.get_model("supply_chain", "DispatchBatch")
    allowed = models.Q(status="active") | models.Q(
        status="cancelled", stage="unmarked", departed_at__isnull=True,
        arrived_port_at__isnull=True, arrived_warehouse_at__isnull=True)
    if Batch.objects.using(schema_editor.connection.alias).exclude(allowed).exists():
        raise RuntimeError("Cannot restore pre-departure cancellation constraint while historical cancelled batches exist; retain migration and recover using forward repair.")


class Migration(migrations.Migration):
    dependencies = [("supply_chain", "0087_arrival_unreceived_reminder_days")]
    operations = [
        migrations.RemoveConstraint(model_name="dispatchbatch", name="sc2_cancel_before_departure"),
        migrations.AddConstraint(model_name="dispatchbatch", constraint=models.CheckConstraint(
            condition=models.Q(status__in=["active", "cancelled"]), name="sc2_dispatch_status_valid")),
        migrations.RunPython(migrations.RunPython.noop, reverse_code=check_legacy_rollback),
    ]
