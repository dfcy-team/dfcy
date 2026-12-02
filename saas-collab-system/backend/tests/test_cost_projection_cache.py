from django.db import connection
from django.test.utils import CaptureQueriesContext
from apps.supply_chain import cost_ledger
from tests.test_supply_chain_v2_foundation import world
from tests.test_supply_chain_v2_costs import received_pilot, calculate


def test_request_projection_cache_preserves_output_and_reuses_warehouse(world):
    buyer, api, shipment, batch_id, _ = received_pilot(world)
    calculate(api, 'batch', batch_id)
    entry = cost_ledger.entries_for(buyer, history=True).filter(
        cost_version__batch_id=batch_id).first()
    assert entry is not None
    warehouse_id = entry.receipt_line.receipt.warehouse_id
    entry._projection_warehouse_id = warehouse_id
    # Older full-receipt fixtures do not all contain this projection metadata.
    # Synthetic allocation evidence isolates projection behavior from accounting.
    entry.cost_version.summary = {**entry.cost_version.summary, 'receipt_cost_allocations': [{
        'shipment_line_id': entry.shipment_line_id, 'warehouse_id': warehouse_id,
        'actual_quantity': 1, 'received_goods_amount': '10',
        'received_collection_fee': '2', 'received_freight_fee': '3',
        'clearance_fee': None, 'received_total': None,
    }]}
    entry.has_newer = True
    baseline = cost_ledger.serialize(entry, {})
    cache = {}
    with CaptureQueriesContext(connection) as queries:
        first = cost_ledger.serialize(entry, {}, projection_cache=cache)
        second = cost_ledger.serialize(entry, {}, projection_cache=cache)
    assert first == second == baseline
    warehouse_reads = [q for q in queries if 'FROM "masterdata_warehousemaster"' in q['sql']]
    assert len(warehouse_reads) == 1
    assert first['received_total'] is None
    assert first['warehouse_id'] == warehouse_id
