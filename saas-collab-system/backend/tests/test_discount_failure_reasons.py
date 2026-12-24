from unittest.mock import patch
from types import SimpleNamespace
import pytest
from apps.discounts import provider
from apps.integrations.net_guard import HttpResponse
from tests.test_discount_lazada_diagnostic import call_lz, FAKE


def test_unlisted_status_is_scoped_to_rejected_item_and_variant():
    from apps.discounts.views import annotate_shopee_status
    msg = "平台逐项拒绝。code=discount.item_status_invalid"
    rows = [dict(store_id=store, status="failed", message=msg,
                 target={"product_id": pid, "sku_id": sku})
            for store, pid, sku in [(1,"10","20"), (2,"10","20"), (1,"11","20"), (1,"10","21")]]
    with patch("apps.listings.models.PlatformProductDetail.objects.filter") as lookup:
        lookup.return_value.order_by.return_value.values_list.return_value = [(1, "10", "20")]
        annotate_shopee_status(8, rows)
        assert lookup.call_count == 1
        assert lookup.call_args.kwargs["tenant_id"] == 8
        assert lookup.call_args.kwargs["sales_status"] == "UNLIST"
        assert lookup.call_args.kwargs["source"] == "api"
        assert "商品已下架" in rows[0]["message"]
        assert all(row["message"] == msg for row in rows[1:])
        annotate_shopee_status(8, [dict(rows[0], message="平台逐项拒绝")])
        assert lookup.call_count == 1


@pytest.mark.parametrize("msg,expected", [
    ("below the minimum price", "低于平台最低价"),
    ("SKU_PRICE is locked by campaign", "平台提示价格锁定"),
    ("SKU_PRICE cannot be updated", "SKU_PRICE"),
    ("SKU_PRICE is not locked", "SKU_PRICE"),
    ("SELLER_NOT_PERMITTED", "卖家权限受限"),
    ("SpecialPrice must be lower than price", "促销价须低于原价"),
])
def test_lazada_codes(call_lz,msg,expected):
    with pytest.raises(provider.PlatformFailure) as result:
        call_lz(200, {"code":"501","detail":[{"code":"E0501","message":msg+" "+FAKE}]})
    text = str(result.value)
    assert "code=E0501" in text and expected in text and FAKE not in text
    if "is locked" not in msg:
        assert "锁定" not in text


@pytest.mark.parametrize("platform,payload,hint",[
    ("shopee",'{"error":"error_param","message":"FAKE_RAW","error_message":"promotion conflict"}',"促销活动冲突"),
    ("tiktok",'{"code":123456,"message":"FAKE_RAW","reason":"insufficient stock"}',"可用库存不足"),
    ("shopee",'{"error":"error_auth","message":"FAKE_RAW"}',"授权"),
    ("shopee",'{"error":"error_param","message":"invalid model_id FAKE_RAW"}',"model_id"),
    ("tiktok",'{"code":36009004,"message":"products is required FAKE_RAW"}',"products"),
    ("tiktok",'{"code":106001,"message":"invalid signature FAKE_RAW"}',"签名"),
    ("shopee",'{"error":"FAKE_RAW","message":"FAKE_RAW"}',"拒绝"),
])
def test_rejection(settings, platform, payload, hint):
    settings.DISCOUNTS_APPROVED_PLATFORMS=[platform]
    settings.DISCOUNTS_LIVE_ENABLED=settings.DISCOUNTS_WRITE_ENABLED=True
    cfg=SimpleNamespace(network_enabled=True,status="verified",sync_read_enabled=True,platform_config={"app_key":"FAKE","partner_id":1})
    auth=SimpleNamespace(integration_config=cfg,scopes=["seller.promotion.write"],platform_store_id=1,shop_cipher="FAKE")
    obj=provider.DiscountAdapter(SimpleNamespace(business_model="local"),platform)
    path,method=("/api/v2/discount/update_discount_item","POST") if platform=="shopee" else (provider.TK_BASE+"/100/products","PUT")
    with patch.object(provider,"authorization",return_value=auth),patch.object(provider,"require_live_mode"),\
         patch.object(obj,"_pace"),patch.object(provider,"retrieve_marketplace_credentials",return_value=(FAKE,FAKE)),\
         patch.object(provider,"get_runtime_platform_config",return_value={"api_host":sorted(provider.HOSTS[platform])[0]}),\
         patch("apps.integrations.net_guard.assert_host_allowed"),patch.object(provider,"gateway_transport",return_value=HttpResponse(200,{},payload)) as wire,\
         pytest.raises(provider.PlatformFailure) as result:
        obj.call(path,method,body={},write=True)
    assert wire.call_count==1 and not result.value.uncertain
    assert hint in str(result.value) and "FAKE" not in str(result.value) and "写入" in str(result.value)


def test_shopee_per_model():
    obj=provider.DiscountAdapter(None,"shopee")
    rows=[{"external_id":"10","product_id":"11","sku_id":str(i),"after":{"price":"19"}} for i in (1,2)]
    with patch.object(obj,"call",return_value={"error_list":[{"item_id":11,"model_id":2,"fail_message":"invalid price FAKE_RAW"}]}):
        assert obj.write_prices(rows)=={("11","2")}
    assert "价格" in obj.price_errors[("11","2")] and ("11","1") not in obj.price_errors
    assert "FAKE" not in str(obj.price_errors)


def test_detail_only_and_redaction():
    assert provider._shopee_reason({"fail_error_code": 321, "fail_reason": "below the minimum price FAKE_RAW"}) == "code=321 低于平台最低价"
    assert "FAKE" not in provider._shopee_reason({"error": "FAKE_RAW", "reason": "FAKE_RAW"})
    assert not provider._platform_hint({"message": "not below the minimum price"})


def test_unknown_platform_errors_do_not_create_identifiers():
    row = {"error": "FAKE_RAW", "code": "FAKE_RAW", "request_id": "FAKE_RAW"}
    assert provider._shopee_reason(row) == "未识别平台错误码"
    assert provider._lazada_diagnostic(None, row) == "未识别平台错误码"
    assert provider._shopee_reason({"fail_error": "discount.invalid_price"}) == "code=discount.invalid_price 价格无效"


def test_shopee_preserves_item_codes_and_hints():
    adapter = provider.DiscountAdapter(None, "shopee")
    rows = [{"external_id": "10", "product_id": "11", "sku_id": str(i), "after": {"price": "19"}} for i in (1, 2)]
    errors = [
        {"item_id": 11, "model_id": 1, "error": "unknown", "fail_error_code": "discount.price-rule_not_met_for_this_product", "fail_message": "promotion conflict"},
        {"item_id": 11, "model_id": 2, "fail_error": "invalid price", "error_code": "00123456789"},
    ]
    with patch.object(adapter, "call", return_value={"error_list": errors}):
        assert adapter.write_prices(rows) == {("11", "1"), ("11", "2")}
    assert adapter.price_errors[("11", "1")] == "code=discount.price-rule_not_met_for_this_product 促销活动冲突"
    assert adapter.price_errors[("11", "2")] == "code=00123456789 价格无效"


def test_shopee_suppresses_sensitive_text_without_masking_valid_code():
    for bad in ("discount.access_token_FAKE", "https://example.invalid/?secret=FAKE", "error_FAKE="):
        assert provider._shopee_reason({"fail_error": bad, "code": "D-405"}) == "code=D-405"
        assert "FAKE" not in provider._shopee_reason({"fail_error": bad})
    assert provider._shopee_reason({"fail_error": "discount.model_not_eligible"}) == "code=discount.model_not_eligible"


@pytest.mark.parametrize("code", ["-10001", "shop.price_range.invalid", "PRICE_RANGE_EXCEEDED", "model.not_eligible"])
def test_shopee_structured_code_formats(code):
    assert provider._shopee_reason({"fail_error_code": code}) == "code=" + code


def test_shopee_item_message_kept_only_for_business_language():
    reason = "This item is already in another discount promotion."
    row = {"fail_error": "discount.item_ineligible", "fail_message": reason}
    assert provider._shopee_reason(row) == "code=discount.item_ineligible Shopee: " + reason
    assert provider._shopee_reason({"fail_error": reason}) == "Shopee: " + reason
    for unsafe in (" FAKE_RAW", " token", " 123456", " https://example.invalid"):
        assert provider._shopee_reason({**row, "fail_message": reason + unsafe}) == "code=discount.item_ineligible"
