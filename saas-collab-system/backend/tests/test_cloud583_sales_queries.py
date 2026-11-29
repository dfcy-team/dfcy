import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.masterdata.models import StoreMaster
from tests.test_sales_realtime_board import DAY, _fixture, _order


URL = "/api/internal/commerce/sales-operations/"


@pytest.mark.django_db
def test_store_aggregate_is_materialized_once_and_summary_stays_unpaginated():
    user, tenant, platform, store, run, client = _fixture("cloud583-single-store-aggregate")
    _order(tenant, platform, store, run, "main", amount="30")
    extra = StoreMaster.objects.create(
        tenant=tenant, platform=platform, code="extra", name="Extra", country_code="PH",
        currency=store.currency, timezone="Asia/Manila",
    )
    _order(tenant, platform, extra, run, "extra", amount="5")

    with CaptureQueriesContext(connection) as captured:
        first = client.get(URL, {"date_from": DAY, "date_to": DAY, "page_size": 1})
        second = client.get(URL, {"date_from": DAY, "date_to": DAY, "page": 2, "page_size": 1})

    assert first.status_code == second.status_code == 200
    first_data, second_data = first.json()["data"], second.json()["data"]
    assert [row["sales_amount"] for row in first_data["rows"]] == ["30"]
    assert [row["sales_amount"] for row in second_data["rows"]] == ["5"]
    assert first_data["has_next"] is True and second_data["has_next"] is False
    assert first_data["currency_groups"][0]["sales_amount"] == "35"
    assert second_data["currency_groups"][0]["sales_amount"] == "35"

    aggregate_queries = [
        query["sql"].upper() for query in captured
        if "GROUP BY" in query["sql"].upper() and '"STORE_ID"' in query["sql"].upper()
        and '"ORDER_TOTAL_AMOUNT"' in query["sql"].upper()
    ]
    assert len(aggregate_queries) == 2, "one store-group aggregate query per request"
    assert all("LIMIT" not in sql for sql in aggregate_queries)
