from datetime import date, datetime, timezone

import pytest

from apps.sales_management.inventory_age_dates import decode_document_date, receipt_age_time


@pytest.fixture
def production_rule():
    return {
        "enabled": True,
        "include_country": True,
        "country_prefixes": {},
        "prefix": "IN",
        "date_format": "YYYYMMDD",
        "separator": "none",
        "sequence_width": 3,
    }


def test_decode_production_rule_and_exact_country(production_rule):
    assert decode_document_date("PHIN20261117007", production_rule, "PH") == date(2026, 11, 17)
    assert decode_document_date("USIN20261117007", production_rule, "PH") is None


def test_decode_custom_country_prefix_and_separator(production_rule):
    production_rule.update(country_prefixes={"PH": "P1"}, separator="-")
    assert decode_document_date("P1-IN-20261117-007", production_rule, "PH") == date(2026, 11, 17)
    assert decode_document_date("PH-IN-20261117-007", production_rule, "PH") is None


@pytest.mark.parametrize("number", [
    "PHIN20260230007",  # invalid calendar date
    "PHIN20261117000",  # zero sequence
    "PHIN2026111707",   # wrong sequence width
    "XPHIN20261117007", # extra leading text
    "PHIN20261117007x", # extra trailing text
])
def test_rejects_invalid_or_partial_numbers(production_rule, number):
    assert decode_document_date(number, production_rule, "PH") is None


@pytest.mark.parametrize("date_format,number", [
    ("YYMMDD", "PHIN261117007"),
    ("YYYYMM", "PHIN202611007"),
    ("YYYY", "PHIN2026007"),
    ("none", "PHIN007"),
])
def test_rejects_ambiguous_or_incomplete_date_formats(production_rule, date_format, number):
    production_rule["date_format"] = date_format
    assert decode_document_date(number, production_rule, "PH") is None


def test_historical_date_uses_encoded_date_midnight_even_if_confirmation_differs(production_rule):
    result = receipt_age_time(
        number="PHIN20261117007", rule=production_rule, country_code="PH",
        confirmed_at=datetime(2026, 11, 25, 9, 30, tzinfo=timezone.utc),
    )
    assert result == {
        "value": "2026-11-17T00:00:00+08:00",
        "date_source": "历史单据日期（按编号规则）",
        "issue": None,
    }


def test_cutoff_date_uses_confirmation_time_in_business_timezone(production_rule):
    result = receipt_age_time(
        number="PHIN20261201007", rule=production_rule, country_code="PH",
        confirmed_at=datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc),
    )
    assert result["value"] == "2026-12-01T10:00:00+08:00"
    assert result["date_source"] == "确认日期"


def test_historical_date_uses_requested_business_timezone(production_rule):
    result = receipt_age_time(
        number="PHIN20261117007", rule=production_rule, country_code="PH",
        confirmed_at=None, business_timezone="UTC",
    )
    assert result["value"] == "2026-11-17T00:00:00+00:00"


def test_enabled_unparseable_rule_does_not_guess_from_confirmation(production_rule):
    result = receipt_age_time(
        number="legacy-123", rule=production_rule, country_code="PH",
        confirmed_at=datetime(2026, 12, 2, 9),
    )
    assert result["value"] is None
    assert result["issue"] == "document_date_unparsed"


@pytest.mark.parametrize("rule", [None, {"enabled": False}])
def test_missing_or_disabled_rule_only_uses_recent_confirmation(rule):
    recent = receipt_age_time(
        number="legacy", rule=rule, country_code="PH",
        confirmed_at=datetime(2026, 12, 2, 9),
    )
    old = receipt_age_time(
        number="legacy", rule=rule, country_code="PH",
        confirmed_at=datetime(2026, 11, 30, 9),
    )
    assert recent["value"] == "2026-12-02T09:00:00+08:00"
    assert old["value"] is None
    assert old["issue"] == "document_date_unparsed"


def test_recent_arrival_is_labeled_fallback_when_confirmation_missing():
    result = receipt_age_time(
        number="legacy", rule=None, country_code="PH", confirmed_at=None,
        arrived_at="2026-12-02T09:00:00+08:00",
    )
    assert result["value"] == "2026-12-02T09:00:00+08:00"
    assert result["date_source"] == "到仓日期（确认日期缺失，待核验）"
    assert result["issue"] == "confirmed_date_missing"
