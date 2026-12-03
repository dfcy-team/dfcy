import unittest
from datetime import date

from apps.sales_management.inventory_age_math import estimate_age, forecast_metrics, turnover_metrics


class InventoryAgeMathTests(unittest.TestCase):
    def test_age_allocates_latest_first_and_leaves_unmatched_stock_unknown(self):
        result = estimate_age(12, [
            {"inbound_id": 1, "inbound_number": "old", "inbound_date": "2025-01-01", "date_source": "posted", "received_units": 8},
            {"inbound_id": 2, "inbound_number": "new", "inbound_date": date(2025, 1, 10), "date_source": "posted", "received_units": 3},
        ], "2025-01-11")
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["matched_units"], result["unknown_units"]), (11, 1))
        self.assertEqual(result["average_days"], 7.55)
        self.assertEqual([(b["inbound_number"], b["remaining_units"]) for b in result["batches"]], [("new", 3), ("old", 8)])

    def test_excludes_future_and_invalid_receipts_and_boundary_is_strict(self):
        result = estimate_age(3, [
            {"inbound_id": 1, "inbound_date": "2025-01-01", "received_units": 1},
            {"inbound_id": 2, "inbound_date": "2025-01-02", "received_units": 1},
            {"inbound_id": 3, "inbound_date": "2025-07-02", "received_units": 3},
            {"inbound_id": 4, "inbound_date": "not-a-date", "received_units": 4},
        ], "2025-07-01")
        self.assertEqual(result["over180_units"], 1)
        self.assertEqual([i["code"] for i in result["issues"]], ["future_inbound_date", "invalid_inbound_date"])

    def test_turnover_distinguishes_no_sales_from_incomplete_coverage(self):
        self.assertEqual(turnover_metrics(20, 0, 30, 30)["status"], "no_sales")
        missing = turnover_metrics(20, 10, 30, 29)
        self.assertEqual((missing["status"], missing["days"]), ("insufficient_data", None))
        self.assertEqual(turnover_metrics(20, 10, 30, 30)["days"], 60)

    def test_forecast_requires_complete_windows_and_uses_fixed_weights(self):
        self.assertEqual(forecast_metrics(100, {"7": 14, "15": 15}, True)["status"], "insufficient_data")
        result = forecast_metrics(100, {"7": 14, "15": 15, "30": 30}, True)
        self.assertEqual(result["weighted_daily_sales"], 1.5)
        self.assertEqual(result["days"], 66.67)
        self.assertEqual(forecast_metrics(100, {"7": 0, "15": 0, "30": 0})["status"], "no_sales")
        self.assertEqual(forecast_metrics(100, {"7": -1, "15": 1, "30": 1})["status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
