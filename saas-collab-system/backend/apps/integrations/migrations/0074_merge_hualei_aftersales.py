from django.db import migrations

class Migration(migrations.Migration):
    # VM-specific existing webhook branch, not the cloud aftersales branch.
    dependencies = [('integrations', '0073_hualei_wms_platform'), ('integrations', '0074_v551_webhook_order_identity_vm')]
    operations = []
