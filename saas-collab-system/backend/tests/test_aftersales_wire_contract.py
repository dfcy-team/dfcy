import json
import pytest
from apps.integrations.marketplace_order_push import parse_event
@pytest.mark.parametrize("platform,payload",[
 ("tiktok",{"type":12,"shop_id":"42","timestamp":1790000001,"data":{"order_id":"1","return_id":"2","return_role":"SYSTEM","return_type":"REFUND","return_status":"RETURN_OR_REFUND_REQUEST_COMPLETE","update_time":1790000000}}),
 ("lazada",{"message_type":10,"seller_id":"42","site":"lazada_ph","timestamp":1790000001,"data":{"trade_order_id":"1","trade_order_line_id":"2","reverse_order_id":"3","reverse_order_line_id":"4","reverse_status":"REFUND_SUCCESS","status_update_time":1790000000}})])
def test_official_return_wire_message_supported(platform,payload):
 event=parse_event(platform,json.dumps(payload).encode())
 assert event['kind']=='return_status'
 assert event['event_at'].timestamp()==1790000000
