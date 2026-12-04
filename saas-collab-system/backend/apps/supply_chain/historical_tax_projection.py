"""Latest historical tax revisions, falling back to immutable imported snapshots."""
from .cost_models import HistoricalShipmentTaxRevision, ShipmentPayableTax

def latest_tax_rows(tenant_id, shipment_ids):
    rows = {r.shipment_id:r for r in ShipmentPayableTax.objects.filter(tenant_id=tenant_id,shipment_id__in=shipment_ids)}
    for r in HistoricalShipmentTaxRevision.objects.filter(tenant_id=tenant_id,shipment_id__in=shipment_ids).order_by('shipment_id','sequence'):
        rows[r.shipment_id]=r
    return rows

def current_tax(obj):
    revision=HistoricalShipmentTaxRevision.objects.filter(tenant_id=obj.tenant_id,shipment=obj).order_by('-sequence').first()
    return revision or ShipmentPayableTax.objects.filter(tenant_id=obj.tenant_id,shipment=obj).first()
