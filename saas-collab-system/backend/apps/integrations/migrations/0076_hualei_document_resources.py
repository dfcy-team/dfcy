from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("integrations", "0075_align_live_readonly_resources")]

    operations = [
        migrations.AlterField(
            model_name="syncjob", name="resource_type",
            field=models.CharField(max_length=40, choices=[
                ("advertising_report", "Advertising report"), ("gmv_max_report", "TikTok GMV Max"),
                ("platform_product", "Platform product"), ("sales_order", "Sales order"),
                ("affiliate_order", "Affiliate order"), ("creator_profile", "TikTok creator profile"),
                ("video_metrics", "TikTok video metrics"), ("refund_return", "Refund or return"),
                ("inventory_snapshot", "Inventory snapshot"),
                ("warehouse_inbound_documents", "Warehouse inbound documents"),
                ("warehouse_platform_shipments", "Warehouse platform shipments"),
                ("warehouse_order_lookup", "Order warehouse lookup"),
                ("warehouse_order_history_lookup", "Historical order warehouse lookup"),
                ("warehouse_catalogue", "Warehouse catalogue"), ("inbound", "Inbound"),
                ("shipment", "Shipment"), ("settlement_bill", "Settlement bill"),
                ("withdrawal", "Withdrawal"), ("mock_record", "Mock record"),
            ]),
        ),
    ]
