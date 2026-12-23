from decimal import Decimal
from apps.sales_management.board_declines import _campaign_metrics

def test_campaign_conversion():
    row = _campaign_metrics("x", {"expense":"100","direct_cr":"0.02","clicks":0,"direct_roi":"2.84","impression":None,"direct_order":"bad"}, Decimal("0.12"))
    assert Decimal(row["expense"]) == 12 and Decimal(row["direct_cr"]) == 2
    assert Decimal(row["direct_roi"]) == Decimal("2.84") and Decimal(row["clicks"]) == 0
    assert "impression" not in row and "direct_order" not in row
