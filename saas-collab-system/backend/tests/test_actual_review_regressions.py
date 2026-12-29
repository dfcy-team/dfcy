import json
from decimal import Decimal
from unittest.mock import patch

import pytest
from apps.finance.warehouse_actual import apply_actual
from apps.finance.warehouse_bill_contract import POLICY
from apps.finance.warehouse_bill_matching import LocalOrderLookup
from apps.finance.warehouse_bill_uploads import process_job
from apps.finance.warehouse_fee_models import WarehouseBillUpload, WarehouseFee
from apps.permissions.services import check_user_permission
from django.core.files.uploadedfile import SimpleUploadedFile

from tests.test_actual_fee_v15 import actual
from tests.test_sales_management import client_for, create_order, grant, user_for
from tests.test_warehouse_bill_local_matching import archive, setup_order
from tests.test_warehouse_bill_uploads import URL, context, workbook  # noqa: F401
from tests.test_warehouse_file_registration import config

pytestmark = pytest.mark.django_db


def upload(c, rows, extra=None, name="nov.xlsx", prev=None, suffix="备注"):
    client, u, shop, w = c
    rule = config()
    rule["sheets"][0]["expected"]["C"] = suffix
    rule["sheets"][0].update(extra or {})
    amount = sum(Decimal(str(r[1])) for r in rows)
    binary = workbook(
        {
            "订单明细": [["订单号", "金额", suffix], *rows],
            "结算单": [
                ["项目", "金额"],
                ["处理费", float(amount)],
                ["仓租", 6],
                ["其他应收", 0],
                ["总额", float(amount + 6)],
            ],
        }
    )
    opts = dict(
        registration_mode=POLICY,
        actual_v15=True,
        order_warehouse=True,
        format_config=rule,
        warehouse_id=w.pk,
        country="PH",
        bill_month="2026-11",
    )
    if prev:
        opts["previous_upload"] = str(prev.pk)
    with patch("apps.finance.warehouse_bill_uploads.enqueue"):
        r = client.post(
            URL,
            dict(file=SimpleUploadedFile(name, binary), options=json.dumps(opts)),
            format="multipart",
        )
    assert r.status_code == 202, r.data
    job = WarehouseBillUpload.objects.get(pk=r.data["data"]["id"])
    process_job(str(job.pk), job.version, "parse")
    job.refresh_from_db()
    return job, binary


def call(c, j, operation, **p):
    j.refresh_from_db()
    with patch("apps.finance.warehouse_bill_uploads.enqueue"):
        return c[0].post(
            URL + str(j.pk) + "/",
            dict(operation=operation, version=j.version, **p),
            format="json",
        )


def test_importer_only(context):
    client, u, _, _ = context
    j, _ = upload(context, [["ORDER001", 4, "a"], ["OD-123", 3, "b"]])
    assert j.status == "ready", j.error
    assert not any(
        check_user_permission(u, "finance.warehouse_fees." + k)
        for k in ("edit", "export")
    )
    e = client.get(URL + str(j.pk) + "/errors/")
    csvbody = b"".join(e.streaming_content) if e.status_code == 200 else b""
    res = call(
        context,
        j,
        "edit",
        rows=[dict(number=1, changes={"amount": "3"})],
        reason="验证范围",
    )
    assert res.status_code == 403 and Decimal(j.rows.get(number=1).data["amount"]) == 4
    assert e.status_code == 403 and not csvbody


def test_mixed(context):
    client, u, shop, w = context
    grant(u, "finance.warehouse_fees.register")
    w2 = type(w).objects.create(
        tenant=u.tenant,
        country_code="PH",
        warehouse_type="third_party",
        code="PH-B",
        name="B",
    )
    for k in ["other1", "other2"]:
        x = create_order(u.tenant, shop, k)
        x.external_order_id = k
        x.save()
    j, _ = upload(
        context,
        [["ORDER001", 1, w.code], ["other1", 2, w2.code], ["other2", 3, None]],
        dict(
            warehouse_column="C", warehouse_header=1, warehouse_values=[w.code, w2.code]
        ),
        suffix="仓库",
    )
    assert j.status == "ready", j.error
    rows = [(i.status, i.data["warehouse_id"]) for i in j.rows.order_by("number")[:3]]
    res = call(context, j, "register", rows=[1, 2, 3], coverage_confirmed=True)
    assert (
        rows == [("valid", w.pk), ("valid", w2.pk), ("error", None)]
        and res.status_code == 400
    )
    assert (
        call(context, j, "register", rows=[1, 2], coverage_confirmed=True).status_code
        == 200
    )
    assert set(WarehouseFee.objects.values_list("warehouse_id", flat=True)) == {
        w.pk,
        w2.pk,
    }

    grant(u, "finance.warehouse_fees.edit")

    def fill(n):
        return call(
            context,
            j,
            "edit",
            rows=[dict(number=n, changes=dict(warehouse_id=w2.pk))],
            reason="账单补仓",
        )

    assert fill(1).status_code == 400
    assert fill(3).status_code == 200
    assert (
        call(context, j, "register", rows=[3], coverage_confirmed=True).status_code
        == 200
    )
    assert (
        WarehouseFee.objects.count() == 3
        and j.rows.get(number=1).data["warehouse_id"] == w.pk
    )

    from apps.finance.warehouse_bill_uploads import describe

    assert (
        call(context, j, "parse", options=describe(j)["overrides"]).status_code == 202
    )
    j.refresh_from_db()
    process_job(str(j.pk), j.version, "parse")
    j.refresh_from_db()
    assert j.status == "review" and j.revisions.get().counts.get("unchanged", 0) >= 3
    assert (
        call(
            context,
            j,
            "adopt_revision",
            revision=j.revisions.get().pk,
            reason="核对补仓行",
        ).status_code
        == 200
    )
    third = j.rows.get(number=3)
    assert (
        third.status == "existing"
        and third.data["warehouse_id"] == w2.pk
        and third.fee_id
    )
    assert WarehouseFee.objects.count() == 3


def test_netting(context):
    grant(context[1], "finance.warehouse_fees.register")
    j, _ = upload(
        context,
        [["ORDER001", 3.30, "W-1"], ["ORDER001", -1, "W-1"]],
        dict(group_by="C"),
        suffix="交易单号",
    )
    assert j.status == "ready", j.error
    row = j.rows.get(number=1)
    res = call(context, j, "register", rows=[1], coverage_confirmed=True)
    assert Decimal(row.data["amount"]) == Decimal("3.30") and res.status_code == 200
    credit = j.rows.get(number=2)
    assert (
        Decimal(credit.data["amount"]) == -1
        and credit.source["refund_pending"]
        and credit.status == "error"
    )
    assert (
        WarehouseFee.objects.count() == 1
        and WarehouseFee.objects.get().amount == Decimal("3.30")
    )


def test_conflict():
    u, store, a = setup_order()
    b = create_order(u.tenant, store, "second")
    number = "260831AASP4PQIW2JDM"
    archive(a, "", booking=number)
    archive(b, "TRACK00012")
    data = dict(kind="order", country="PH", external_order_id=number)
    s = dict(
        original_order_id=number,
        tracking_numbers=["TRACK00012"],
        raw_platform="Shopee",
        actual_v15=True,
    )
    lookup = LocalOrderLookup(u, [(data, s)])
    assert len(lookup.tracking["TRACK00012"]) == 1 and len(lookup.bookings[number]) == 1
    err = apply_actual(lookup, data, s)
    assert err and s["matching"]["status"] == "ambiguous" and not data.get("store_id")


def test_recheck(context):
    j = actual(context, "OD-900", total=82)
    r = call(context, j, "review_difference", decision="check", reason="仓库查漏")
    retry = call(context, j, "parse", options=j.overrides)
    assert r.status_code == 200 and retry.status_code == 202
    j.refresh_from_db()
    process_job(str(j.pk), j.version, "parse")
    j.refresh_from_db()
    assert j.status == "review"
    assert (
        call(
            context,
            j,
            "adopt_revision",
            revision=j.revisions.get().pk,
            reason="退回后重算",
        ).status_code
        == 200
    )
    j.refresh_from_db()
    assert j.summary.get("difference_reviews") and not WarehouseFee.objects.exists()


def test_ui_correct(context):
    j = actual(context)
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    fee = WarehouseFee.objects.get()
    from apps.finance.warehouse_fee_services import representation

    v = representation(fee)
    changes = {
        k: v[k]
        for k in "amount currency original_amount original_currency exchange_rate rate_date rate_source occurred_on note".split()
    }
    changes["amount"] = "3.0"
    url = f"/api/finance/warehouse-fees/{fee.pk}/correct/"

    def send(d):
        return (
            context[0]
            .post(
                url,
                dict(expected_version=fee.version, changes=d, reason="更正"),
                format="json",
            )
            .status_code
        )

    assert send(changes) == 200
    fee.refresh_from_db()
    assert fee.amount == 3 and send(dict(currency="PHP")) == 400


def test_manual_overwrite(context):
    client, u, shop, w = context
    j = actual(context, "OD-900")
    assert (
        call(
            context, j, "assign", rows=[1], store_id=shop.pk, reason="人工核实"
        ).status_code
        == 200
    )
    alt = type(shop).objects.create(
        tenant=u.tenant,
        platform=shop.platform,
        code="another",
        name="b",
        country_code="PH",
        currency="PHP",
        timezone="Asia/Manila",
    )
    x = create_order(u.tenant, alt, "later")
    x.external_order_id = "OD-900"
    x.save()
    res = call(
        context,
        j,
        "edit",
        rows=[dict(number=2, changes={"note": "更新备注"})],
        reason="备注",
    )
    row = j.rows.get(number=1)
    rr = call(context, j, "register", rows=[1], coverage_confirmed=True)
    assert (
        res.status_code == 200
        and row.status == "error"
        and row.source["assignment"]["store_id"] == shop.pk
    )
    assert (
        row.data["store_id"] != alt.pk
        and rr.status_code == 400
        and not WarehouseFee.objects.exists()
    )


def test_reupload(context):
    grant(context[1], "finance.warehouse_fees.register")
    j, _ = upload(context, [["ORDER001", 4, "v1"]])
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    k, _ = upload(context, [["ORDER001", 4, "v2"]], name="changed.xlsx")
    res = call(context, k, "register", rows=[1], coverage_confirmed=True)
    assert res.status_code == 400 and WarehouseFee.objects.count() == 1


def test_draft_credit(context):
    from tests.test_warehouse_fees import action, create

    client, u, shop, w = context
    for right in ("create", "register", "edit", "void", "view"):
        grant(u, "finance.warehouse_fees." + right)
    c = (*context, None)
    orig = action(
        c, create(c, amount="3.30", external_order_id="ORDER001"), "register"
    ).data["data"]

    def credit(no, amt):
        return action(
            c,
            orig,
            "refund",
            amount=amt,
            reference=no,
            bill_month="2026-09",
            reason="仓库退费",
        )

    draft = credit("TX1", "-3.30").data["data"]
    assert action(c, draft, "void", reason="草稿误填").status_code == 200
    assert credit("TX2", "-1.00").status_code == 201


def test_registered_version_second_user(context):
    client, u, shop, w = context
    for a in ["register", "edit"]:
        grant(u, "finance.warehouse_fees." + a)
    j, _ = upload(context, [["ORDER001", 4, "v1"]])
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    newer, binary = upload(
        context,
        [["OD-123", 3, "v2"], ["ORDER001", 4, "v2"]],
        name="revision.xlsx",
        prev=j,
    )
    assert newer.status == "review", newer.error
    rev = newer.revisions.get()
    res = call(context, newer, "adopt_revision", revision=rev.pk, reason="新版")
    assert res.status_code == 200, res.data
    assert newer.rows.get(number=2).fee_id == WarehouseFee.objects.get().pk
    b = user_for(u.tenant, "second")
    for a in ["register", "edit", "import"]:
        grant(b, "finance.warehouse_fees." + a)
    c = client_for(b)
    opts = dict(j.overrides)
    with patch("apps.finance.warehouse_bill_uploads.enqueue"):
        post = c.post(
            URL,
            dict(
                file=SimpleUploadedFile("revision.xlsx", binary),
                options=json.dumps(opts),
            ),
            format="multipart",
        )
    assert post.status_code == 202, post.data
    again = WarehouseBillUpload.objects.get(pk=post.data["data"]["id"])
    process_job(str(again.pk), again.version, "parse")
    again.refresh_from_db()
    assert again.file_hash == newer.file_hash
    rr = call((c, b, shop, w), again, "register", rows=[2], coverage_confirmed=True)
    assert rr.status_code == 400 and WarehouseFee.objects.count() == 1


def test_existing_selected_again(context):
    j = actual(context)
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    before = WarehouseFee.objects.count()
    res = call(context, j, "register", rows=[1, 2], coverage_confirmed=True)
    j.refresh_from_db()
    assert (
        res.status_code == 200 and j.summary["file_confirmation"]["selected_count"] == 1
    )
    assert (
        Decimal(j.summary["file_confirmation"]["selected_amount"]) == 6
        and WarehouseFee.objects.count() == before + 1
    )


def test_later_booking(context):
    from apps.commerce.models import SalesOrder
    from apps.finance.tasks import reconcile_actual_orders

    client, u, shop, w = context
    number = "260831AASP4PQIW2JDM"
    j = actual(context, number)
    r = call(context, j, "assign", rows=[1], store_id=shop.pk, reason="店铺回函")
    assert r.status_code == 200, r.data
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    formal = SalesOrder.objects.get(external_order_id="ORDER001")
    archive(formal, "", booking=number)
    link = reconcile_actual_orders.run()
    fee = WarehouseFee.objects.get()
    res = client.post(
        f"/api/finance/warehouse-fees/{fee.pk}/correct/",
        dict(expected_version=fee.version, changes={"amount": "3.20"}, reason="已核对"),
        format="json",
    )
    assert (
        link["changed"] == 1
        and fee.order_id == formal.pk
        and fee.source["original_order_id"] == number
    )
    assert fee.external_order_id == formal.external_order_id and res.status_code == 200


def test_cross_warehouse_first(context):
    client, u, shop, w = context
    j = actual(context)
    w2 = type(w).objects.create(
        tenant=u.tenant,
        country_code="PH",
        warehouse_type="third_party",
        code="PH-B",
        name="B",
    )
    a = j.rows.get(number=1)
    data = dict(a.data, warehouse_id=w2.pk, reference="WMS-SECOND")
    s = dict(a.source, row=41, source_rows=[41], original_data=data, billed_id=w2.pk)
    j.rows.create(number=3, data=data, source=s, status="valid")
    j.summary.update(file_total="14", order_detail_sum="8", warehouse_ids=[w.pk, w2.pk])
    j.processed = 3
    j.save()
    rr = call(context, j, "register", rows=[1, 3], coverage_confirmed=True)
    assert rr.status_code == 200 and WarehouseFee.objects.count() == 2
    assert all(
        "cross_warehouse" in f.source["flags"] for f in WarehouseFee.objects.all()
    )


def test_platform_filter(context):
    client, u, shop, w = context
    grant(u, "finance.warehouse_fees.view")
    j = actual(context, "OD-998")
    r = j.rows.get(number=1)
    r.source["raw_platform"] = "Shopee"
    r.save(update_fields=["source"])
    assert (
        call(
            context, j, "assign", rows=[1], country_only=True, reason="原单手工"
        ).status_code
        == 200
    )
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    base = "/api/finance/warehouse-fees/"
    item = client.get(base).data["data"]["results"][0]
    assert (
        item["platform"] == "shopee"
        and client.get(base, {"platform": item["platform"]}).data["data"]["count"] == 1
    )


def test_scope_narrowed(context):
    from apps.finance.warehouse_fee_import import fields_for
    from apps.permissions.models import DataScope

    client, u, shop, w = context
    grant(u, "finance.warehouse_fees.view")
    fields = fields_for("order")
    body = dict(
        country="PH",
        store_code=shop.code,
        warehouse_code=w.code,
        external_order_id="ORDER001",
        bill_number="HK",
        bill_month="2026-11",
        fee_item="代发",
        reference="V1",
        amount="2.00",
        currency="CNY",
    )
    posted = dict(
        kind="order",
        pasted="\t".join(t for key, t in fields)
        + "\n"
        + "\t".join(body.get(k, "") for k, t in fields),
    )
    base = "/api/finance/warehouse-fees/"
    preview = client.post(base + "import/", posted, format="multipart")
    assert preview.status_code == 200
    confirmed = client.post(
        base + "import/",
        dict(
            posted,
            sha256=preview.data["data"]["sha256"],
            confirm="true",
            selected="[2]",
        ),
        format="multipart",
    )
    assert confirmed.status_code == 200, confirmed.data
    alt = type(shop).objects.create(
        tenant=u.tenant,
        platform=shop.platform,
        code="regional",
        name="b",
        country_code="PH",
        currency="PHP",
        timezone="Asia/Manila",
    )
    DataScope.objects.filter(tenant=u.tenant).update(
        scope_type=DataScope.ScopeType.CUSTOM, config={"store_ids": [alt.pk]}
    )
    otherclient = client_for(type(u).objects.get(pk=u.pk))
    results = otherclient.get(base + "imports/")
    assert (
        otherclient.get(base).data["data"]["count"] == 0
        and b"ORDER001" not in results.content
    )


def test_failed_candidate_keeps_active_bill(context):
    j = actual(context)
    old = j.version
    with patch(
        "apps.finance.warehouse_bill_uploads.normalize_rows", side_effect=ValueError
    ):
        from tests.test_fee_revisions import candidate

        candidate(context[0], j)
    j.refresh_from_db()
    assert j.status == "ready" and j.error and j.version != old and j.rows.count() == 2
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )


def test_independent_documents(context):
    grant(context[1], "finance.warehouse_fees.register")
    j, _ = upload(
        context,
        [["ORDER001", 3.30, "W-1"], ["ORDER001", 1, "W-2"]],
        dict(group_by="C"),
        suffix="交易单号",
    )
    assert (
        call(context, j, "register", rows=[1, 2], coverage_confirmed=True).status_code
        == 200
    )
    assert WarehouseFee.objects.count() == 2


@pytest.mark.parametrize("amount", [4, 5])
def test_changed_copy_rent(context, amount):
    grant(context[1], "finance.warehouse_fees.register")
    j, _ = upload(context, [["ORDER001", 4, "v1"]])
    assert (
        call(context, j, "register", rows=[1, 2], coverage_confirmed=True).status_code
        == 200
    )
    k, _ = upload(context, [["ORDER001", amount, "v2"]], name="copy.xlsx")
    assert (
        call(context, k, "register", rows=[2], coverage_confirmed=True).status_code
        == 400
    )
    assert WarehouseFee.objects.count() == 2


@pytest.mark.parametrize("late", [False, True])
def test_queue_outcome(context, late):
    from apps.finance.warehouse_bill_uploads import enqueue

    j = actual(context)
    assert call(context, j, "parse", options=j.overrides).status_code == 202
    j.refresh_from_db()
    if late:
        process_job(str(j.pk), j.version, "parse")
    with patch(
        "apps.finance.tasks.process_warehouse_bill.apply_async", side_effect=OSError
    ):
        enqueue(j, "parse")
    j.refresh_from_db()
    assert j.status == ("review" if late else "ready") and j.rows.count() == 2


@pytest.mark.parametrize("registered", [False, True])
def test_formal_link_with_refund(context, registered):
    from apps.finance.tasks import reconcile_actual_orders
    from apps.commerce.models import SalesOrder
    from tests.test_warehouse_fees import action
    from apps.finance.warehouse_fee_services import representation

    _, u, shop, w = context
    for right in ("view", "create"):
        grant(u, "finance.warehouse_fees." + right)
    number = "260831AASP4PQIW2JDM"
    j = actual(context, number)
    assert (
        call(
            context, j, "assign", rows=[1], store_id=shop.pk, reason="店铺回函"
        ).status_code
        == 200
    )
    assert (
        call(context, j, "register", rows=[1], coverage_confirmed=True).status_code
        == 200
    )
    c = (*context, None)
    orig = representation(WarehouseFee.objects.get())
    draft = action(
        c,
        orig,
        "refund",
        amount="-1.00",
        reference="REF1",
        bill_month="2026-09",
        reason="退费",
    ).data["data"]
    if registered:
        assert action(c, draft, "register").status_code == 200
    order = SalesOrder.objects.get(external_order_id="ORDER001")
    archive(order, "", booking=number)
    assert reconcile_actual_orders.run()["changed"] == 1
    refund = WarehouseFee.objects.get(pk=draft["id"])
    assert (
        refund.external_order_id == order.external_order_id
        and refund.order_id == order.pk
    )
    assert refund.source["original_order_id"] == number
    if not registered:
        assert action(c, representation(refund), "register").status_code == 200
    assert WarehouseFee.objects.filter(status="registered").count() == 2


def test_fixed_draft_note(context):
    j = actual(context)
    assert call(context, j, "save_drafts", rows=[1]).status_code == 200
    fee = WarehouseFee.objects.get()
    url = f"/api/finance/warehouse-fees/{fee.pk}/edit/"

    def send(amount):
        return context[0].post(
            url,
            dict(
                expected_version=fee.version,
                changes=dict(amount=amount, occurred_on=None, note="核对"),
                reason="",
            ),
            format="json",
        )

    assert send("4.000000").status_code == 200
    fee.refresh_from_db()
    assert fee.note == "核对" and send("5").status_code == 400


@pytest.mark.parametrize("manual_first", [False, True])
def test_document_is_unique_across_manual_and_original(context, manual_first):
    from apps.finance.warehouse_fee_services import create_fee, operate
    from rest_framework.exceptions import APIException

    _, user, _, _ = context
    for right in ("create", "register"):
        grant(user, "finance.warehouse_fees." + right)
    job, _ = upload(
        context, [["ORDER001", 4, "W-1"]], dict(group_by="C"), suffix="交易单号"
    )
    data = dict(job.rows.get(number=1).data, reference="W-1")

    def register():
        return call(context, job, "register", rows=[1, 2], coverage_confirmed=True)

    if manual_first:
        fee, new = create_fee(user, data)
        assert new
        operate(user, fee.pk, "register", fee.version)
        assert register().status_code == 400 and WarehouseFee.objects.count() == 1
    else:
        assert register().status_code == 200
        with pytest.raises(APIException):
            create_fee(user, data)
        assert WarehouseFee.objects.count() == 2


def test_extra_line_does_not_duplicate_existing_rent(context):
    grant(context[1], "finance.warehouse_fees.register")
    first, _ = upload(context, [["ORDER001", 4, "v1"]])
    assert (
        call(
            context, first, "register", rows=[1, 2], coverage_confirmed=True
        ).status_code
        == 200
    )
    second, _ = upload(
        context, [["ORDER001", 4, "v2"], ["OD-123", 1, "v2"]], name="revised.xlsx"
    )
    assert second.status == "ready"
    assert (
        call(context, second, "register", rows=[3], coverage_confirmed=True).status_code
        == 400
    )
    assert WarehouseFee.objects.count() == 2
