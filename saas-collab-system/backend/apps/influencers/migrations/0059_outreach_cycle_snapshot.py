import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("influencers", "0058_requirement_documents"),
    ]
    operations = [
        migrations.CreateModel(
            name="OutreachCycleSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("product_id", models.CharField(max_length=160)),
                ("cycle_started_at", models.DateTimeField()),
                ("window_completed_at", models.DateTimeField(blank=True, null=True)),
                ("business_date", models.DateField()),
                ("captured_at", models.DateTimeField()),
                ("kind", models.CharField(choices=[("baseline", "Baseline"), ("periodic", "Periodic"), ("final", "Final"), ("window_final", "Window final"), ("review", "Window review"), ("pending_day", "Daily pending")], max_length=12)),
                ("applications", models.JSONField(blank=True, default=list)),
                ("task", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="cycle_snapshots", to="influencers.outreachtask")),
                ("store", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="masterdata.storemaster")),
                ("tenant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="tenants.tenant")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("task", "cycle_started_at", "store", "product_id", "business_date", "kind"),
                                            name="uniq_outreach_cycle_snapshot"),
                ],
            },
        ),
    ]
