from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from apps.lazada_flash.bindings import identity

station = run_path(str(Path(__file__).resolve().parents[2] / "rpa-agent/agents/lazada_bindings.py"))
row = dict(platform_name="lazada后台-菲律宾", mall_name="LAZADA10号店PH(家居）", mall_id="10")
shop = SimpleNamespace(code="LZ10PH")
auth = SimpleNamespace(platform_store_id="123")
report = dict(state="candidate", seller="123", mall="10", shop=row["mall_name"])


def test_unique_ph_match_only():
    match = station["match"]
    assert match([row], "lz10ph") == ("candidate", row)
    assert match([row], "LZ1PH") == ("missing", None)
    assert match([row, dict(row, mall_id="11")], "LZ10PH") == ("duplicate", None)
    assert match([dict(row, platform_name="Shopee")], "LZ10PH") == ("missing", None)
    assert match([dict(row, mall_name=" LZ 10 PH ")], "LZ10PH")[0] == "candidate"


@pytest.mark.parametrize("change", [dict(seller="124"), dict(seller=""), dict(shop="LZ1PH"), dict(shop="LZ10MY")])
def test_no_binding_on_mismatch(change):
    assert identity(shop, auth, dict(report, **change), None) == "mismatch"


def test_binding_preserves_existing_environment():
    assert identity(shop, auth, report, None) == "verified"
    assert identity(shop, None, report, None) == "mismatch"
    assert identity(shop, auth, report, dict(shop=row["mall_name"], mall="2")) == "conflict"
    assert identity(shop, auth, report, dict(shop=row["mall_name"])) == "verified"


def test_serial_preview_skips_missing_and_rechecks_identity():
    jobs = [dict(id=i, code=f"LZ{i}PH", preview=True) for i in (1, 10)]
    post = Mock(side_effect=[dict(stores=jobs, revision=1), dict(state="missing"), dict(state="verified"),
                             dict(store="LZ10PH", task_id=7), {}])
    page, preview = Mock(url="https://sellercenter.lazada.com.ph/apps/setting/index"), Mock()
    with patch.dict(station["cycle"].__globals__, read_seller=Mock(side_effect=["123", "999"])):
        station["cycle"](post, [row], Mock(return_value=page), preview)
    preview.assert_not_called()
    page.close.assert_called_once()
    assert [c.kwargs["op"] for c in post.call_args_list] == [
        "poll", "report", "report", "claim_draft", "finish_draft"]
    assert post.call_args.kwargs["verified"] == 0


@pytest.mark.django_db
def test_discovery_requires_operator_and_fresh_report(monkeypatch):
    from apps.accounts.models import CustomUser
    from apps.lazada_flash import bindings as api
    from apps.rpa.models import RPAAgent, RPATool
    from apps.tenants.models import Tenant
    from rest_framework.exceptions import PermissionDenied

    tenant = Tenant.objects.create(code="bind", name="Demo")
    owner = CustomUser.objects.create_user(username="owner", tenant=tenant)
    user = CustomUser.objects.create_user(username="agent", tenant=tenant, user_type="rpa")
    agent = RPAAgent.objects.create(tenant=tenant, user=user, name="agent", execution_mode="production")
    anchor = RPATool.objects.create(tenant=tenant, code="lazada-flash-9", name="old",
                                    config={"agent_id": agent.pk, "shop": "LZ9PH"})
    store = SimpleNamespace(pk=10, code="LZ10PH", tenant_id=tenant.pk)
    allowed = Mock()
    allowed.values_list.return_value = [9, 10]
    allowed.order_by.return_value = [store]
    allowed.select_for_update.return_value = Mock(spec=["get"])
    allowed.select_for_update.return_value.get.return_value = store
    monkeypatch.setattr(api, "scope", lambda u: allowed)
    monkeypatch.setattr(api, "authorized", lambda s: auth)
    monkeypatch.setattr(api, "audit", Mock())

    def setup(op):
        api.Bindings().post(SimpleNamespace(user=owner, data={"op": op}))

    def worker(op, **payload):
        return api.Discovery().post(SimpleNamespace(user=user, data=dict(op=op, **payload))).data["data"]

    setup("scan")
    revision = worker("poll")["revision"]
    assert worker("report", id=10, revision=revision, **report)["state"] == "matched"
    assert RPATool.objects.filter(code="lazada-flash-10").count() == 0
    setup("enable")
    work = worker("poll")
    with pytest.raises(PermissionDenied):
        worker("report", id=10, revision=revision, **report)
    assert worker("report", id=10, revision=work["revision"], **report)["state"] == "verified"
    assert RPATool.objects.get(code="lazada-flash-10").config["mall"] == "10"
    with pytest.raises(PermissionDenied):
        worker("report", id=10, revision=work["revision"], **report)
    assert worker("poll")["stores"] == []
    anchor.refresh_from_db()
    assert anchor.config == {"agent_id": agent.pk, "shop": "LZ9PH"}
