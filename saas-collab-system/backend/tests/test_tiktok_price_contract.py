from apps.discounts import provider
import pytest
from rest_framework.exceptions import ValidationError


def enrich(product_level):
    adapter = provider.DiscountAdapter(None, "tiktok")
    product = {"skus": [{"id": "2", "seller_sku": "FAKE-Pink-120",
                         "price": {"currency": "PHP", "sale_price": "600", "tax_exclusive_price": "550"},
                         "sales_attributes": [{"value_name": "Pink"}, {"value_name": "120"}]}]}
    adapter.call = lambda *args, **kwargs: product
    item = {"product_id": "1", "sku_id": "2" if product_level == "VARIATION" else "0",
            "seller_sku": "", "spu": "", "spec1": "", "spec2": "", "original_price": None}
    adapter.enrich([item])
    return item


def test_variation_uses_display_sale_price():
    item = enrich("VARIATION")
    assert item["original_price"] == "600"
    assert item["seller_sku"] == "FAKE-Pink-120"
    assert (item["spec1"], item["spec2"]) == ("Pink", "120")


def test_product_level_uses_display_sale_price():
    assert enrich("PRODUCT")["original_price"] == "600"


@pytest.mark.parametrize("price, expected", [
    ({"sale_price": "600", "amount": "700", "tax_exclusive_price": "550"}, "600"),
    ({"amount": "700"}, "700"),
    ({"tax_exclusive_price": "550"}, None),
    ({}, None),
    ({"sale_price": None, "amount": "700"}, None),
])
def test_price_contract_preserves_missing_values(price, expected):
    assert provider._tiktok_original_price(price) == expected


def test_invalid_display_price_is_rejected():
    with pytest.raises(ValidationError):
        provider._tiktok_original_price({"sale_price": "NaN", "amount": "700"})
