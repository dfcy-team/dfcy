from django.db import migrations,models
import django.db.models.deletion
class Migration(migrations.Migration):
    dependencies=[('inventory_notifications','0004_delivery_provider_target_digest')]
    operations=[migrations.AddField(model_name='report',name='spu_projection',field=models.JSONField(null=True,blank=True)),migrations.CreateModel(name='ReportSPUCase',fields=[('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),('group_key',models.CharField(max_length=80)),('created_at',models.DateTimeField(auto_now_add=True)),('issue',models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name='inventory_spu_case',to='issue_tracking.issue')),('report',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name='spu_cases',to='inventory_notifications.report'))],options={'constraints':[models.UniqueConstraint(fields=('report','group_key'),name='inventory_report_spu_case_unique')]})]
