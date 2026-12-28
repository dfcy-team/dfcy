from unittest.mock import patch

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.accounts.models import CustomUser
from apps.lazada_flash import bindings
from apps.lazada_flash.devices import DeviceAdmin, PairDevice, POLICY
from apps.lazada_flash.lazada_execution import LazadaWorker
from apps.rpa.models import RPAAgent, RPATool
from apps.tenants.models import Tenant


@pytest.mark.django_db
def test_pair_expire_replay_migrate_and_revoke(monkeypatch):
    tenant = Tenant.objects.create(code="station", name="Test")
    owner = CustomUser.objects.create_user(username="op", tenant=tenant)
    user = CustomUser.objects.create_user(username="robot", tenant=tenant, user_type="rpa")
    agent = RPAAgent.objects.create(tenant=tenant, user=user, name="local", execution_mode="production")
    policy = RPATool.objects.create(tenant=tenant, code=POLICY, name="Station",
                                    config=dict(agent=agent.pk, owner=owner.pk, revision=1, enabled=True))
    RPATool.objects.create(tenant=tenant, code="lazada-flash-7", name="Store",
                           config={"agent_id": agent.pk, "shop": "LZ7PH"})
    monkeypatch.setattr(bindings, "station", lambda u: agent)
    factory = APIRequestFactory()

    def admin(op, actor=owner):
        req = factory.post("/", {"op": op}, format="json")
        force_authenticate(req, user=actor)
        return DeviceAdmin.as_view()(req)

    def pair(code):
        req = factory.post("/", {"code": code, "name": "Office"}, format="json")
        return PairDevice.as_view()(req)

    def worker(key, op="claim_draft"):
        req = factory.post("/", {"op": op, "shop": "LZ7PH", "store": "LZ7PH"}, format="json",
                           HTTP_AUTHORIZATION="Station " + key)
        return LazadaWorker.as_view()(req, store_id=7)

    assert admin("issue", user).status_code == 403
    expired = admin("issue").data["data"]["code"]
    policy.refresh_from_db()
    policy.config["pair"]["until"] = 1
    policy.save()
    assert pair(expired).status_code == 403
    ticket = admin("issue")
    assert ticket["Cache-Control"] == "no-store"
    code = ticket.data["data"]["code"]
    policy.refresh_from_db()
    assert code not in str(policy.config)
    response = pair(code)
    assert response.status_code == 200
    first = response.data["data"]["credential"]
    assert pair(code).status_code == 403
    assert worker(first).data["data"]["status"] == "empty"
    assert worker(first, "claim").status_code == 403
    assert worker(first, "guard").status_code == 403
    req = factory.post("/", {"op":"claim_draft", "shop":"LZ7PH", "store":"LZ7PH"}, format="json")
    force_authenticate(req, user=user)
    assert LazadaWorker.as_view()(req, store_id=7).status_code == 403
    transfer = admin("issue").data["data"]["code"]
    with patch("apps.lazada_flash.devices.busy", return_value=True):
        assert pair(transfer).status_code == 400
        assert admin("disable").status_code == 400
    assert worker(first).status_code == 200
    second = pair(transfer).data["data"]["credential"]
    assert worker(first).status_code == 403
    assert worker(second).status_code == 200
    policy.refresh_from_db()
    assert second not in str(policy.config)
    cancelled = admin("issue").data["data"]["code"]
    assert admin("cancel").status_code == 200
    assert pair(cancelled).status_code == 403
    assert admin("disable").status_code == 200
    assert worker(second).status_code == 403
