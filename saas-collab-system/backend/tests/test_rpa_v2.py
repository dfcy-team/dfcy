import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.db import connection, connections
from django.utils import timezone

from apps.rpa import dispatch as d, integration_v1 as api
from apps.rpa.models import (RPAAccountLock, RPAAction, RPAAgent, RPAAgentGrant, RPADispatchPolicy,
                             RPAModule, RPAStoreBinding, RPATask, RPATaskAttempt)
from apps.rpa.stability_services import release_expired_account_locks
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db
V = json.loads(Path(api.__file__).with_name("vectors_v1.json").read_text())


def station_setup():
    tenant = Tenant.objects.create(name="Demo", code="preview")
    context = dict(tenant_id=tenant.pk, actor_id=1, trace_id="demo", identity="service")
    module = RPAModule.objects.create(tenant=tenant, code=api.MODULE, enabled=True, owner_id=1)
    action = RPAAction.objects.create(module=module, code=api.ACTION, enabled=True)
    agents = []
    for i in range(3):
        agent = RPAAgent.objects.create(tenant=tenant, name=str(i), execution_mode="production",
            client_version="2.0.0", identity_version=1, device_digest="fixture", capabilities=[api.ACTION],
            last_heartbeat_at=timezone.now())
        agents.append(agent)
        if i < 2:
            RPAAgentGrant.objects.create(agent=agent, action=action, granted_by_id=1, enabled=True)
        for s in range(i, 3):
            RPAStoreBinding.objects.create(agent=agent, store_id=str(101+s), environment_ref=str(s),
                seller_ref=str(100+s), verified_at=timezone.now(), status="verified", takeover=True)
    return context, agents, action


@pytest.fixture
def env(monkeypatch):
    context, agents, action = station_setup()
    adapter = Mock()
    adapter.authorize.return_value = dict(allowed=True, snapshot_version=1)
    adapter.apply_result.return_value = dict(receipt_id="demo")
    monkeypatch.setattr(api, "adapter", lambda: adapter)
    monkeypatch.setattr(api, "get_module_status", lambda code: "enabled")

    def submit(i=0, count=1, **changes):
        r = deepcopy(V["request"])
        r.update(business_id=str(501+i), store_id=str(101+i%3),
                 dedupe_key=f"{api.ACTION}:{501+i}:1", not_before=timezone.now().replace(microsecond=0,
                 second=0).isoformat(), deadline="2035-01-01T00:00:00Z")
        row = r["snapshot"]["rows"][0]
        r["snapshot"]["rows"] = [dict(row, sku_id=str(801+n), seller_sku=str(n)) for n in range(count)]
        r.update(changes)
        return api.submit(context=context, request=r)
    return SimpleNamespace(ctx=context, submit=submit, agents=agents, adapter=adapter, action=action)


def claim(agent, key="first"):
    return d.claim(agent=agent, request_id=key)


def args(agent, a):
    return dict(agent=agent, attempt_id=a["attempt_id"], generation=a["generation"])


def report(agent, a, diffs=0):
    kw = args(agent, a)
    n = len(a["request"]["snapshot"]["rows"])
    for seq, step in enumerate(api.STEPS, 1):
        event = dict(task_id=a["task_id"], attempt_no=a["attempt_no"], seq=seq, step_code=step,
            checked=n if seq >= 7 else 0, total=n, occurred_at=timezone.now().isoformat(), status="success")
        assert d.heartbeat(**kw, event=event)["ack"] == seq
    r = dict(V["result"], task_id=a["task_id"], business_id=a["request"]["business_id"],
             total=n, checked=n, differences=[dict(V["result"]["differences"][0], sku_id=str(801+i))
                                            for i in range(diffs)])
    return dict(**kw, result=r)


def test_three_stores(env):
    for i, size in enumerate(V["sizes"]):
        env.submit(i, size)
    a,b,c = env.agents
    x,y = claim(a),claim(b)
    assert claim(a) == x
    assert claim(c) is None and claim(b,"again") is None
    assert [x["request"]["store_id"], y["request"]["store_id"]] == ["101","102"]
    for agent, run, diff in [(a,x,0),(b,y,3)]:
        kw = report(agent,run,diff)
        assert not d.finish(**kw)["replayed"]
        assert d.finish(**kw)["replayed"]
        kw["result"]["checked"] = 0
        assert d.finish(**kw)["error"] == "RESULT_CONFLICT"
    d.finish(**report(a,claim(a,"next")))
    assert env.adapter.apply_result.call_count == 3
    assert sum(t.result["checked"] for t in RPATask.objects.all()) == 304
    assert sum(t.result["differences"] for t in RPATask.objects.all()) == 3


def test_contract(env):
    api.validate(V["request"])
    assert not env.submit()["replayed"] and env.submit()["replayed"]
    for changes in (dict(agent=2),dict(display_no="changed"),dict(schema_version=2)):
        with pytest.raises(api.IntegrationError):
            env.submit(**changes)
    assert not api.get_progress(context=dict(env.ctx, actor_id=2), task_ids=[RPATask.objects.get().pk])
    env.adapter.authorize.return_value = dict(allowed=False)
    assert not claim(env.agents[0])


def test_policy(env):
    a,b,_ = env.agents
    env.submit(1)
    p = RPADispatchPolicy.objects.create(action=env.action, mode="specified", target_agent=b)
    b.last_heartbeat_at = None
    b.save()
    assert not claim(a)
    p.mode,p.version = "preferred",2
    p.save()
    assert claim(a)
    assert RPATaskAttempt.objects.get().versions["fallback"]


def test_timeout(env):
    env.submit(1)
    env.submit(4)
    a,b,_ = env.agents
    x=claim(a)
    assert not claim(b)
    RPATaskAttempt.objects.update(lease_until=timezone.now()-timedelta(seconds=1))
    d.expire()
    release_expired_account_locks(timezone.now()+timedelta(hours=1))
    assert RPAAccountLock.objects.get().lock_status == "held"
    assert not claim(b)
    with pytest.raises(api.IntegrationError):
        d.heartbeat(**args(a,x))


def test_rollback(env):
    env.submit()
    a=env.agents[0]
    kw=report(a,claim(a))
    env.adapter.apply_result.side_effect = RuntimeError()
    with pytest.raises(api.IntegrationError, match="DELIVERY_PENDING"):
        d.finish(**kw)
    assert RPATask.objects.get().status == "running"
    env.adapter.apply_result.side_effect = None
    assert d.finish(**kw)["receipt_id"] == "demo"


@pytest.mark.django_db(transaction=True)
def test_race(env):
    if connection.vendor != "mysql":
        pytest.skip("requires InnoDB")
    env.submit(1)
    def run(a):
        try:
            return claim(a)
        finally:
            connections.close_all()
    with ThreadPoolExecutor(2) as pool:
        assert sum(bool(x) for x in pool.map(run,env.agents[:2])) == 1


def test_grant_revocation_and_old_generation(env):
    env.submit()
    a=env.agents[0]
    run=claim(a)
    kw=args(a,run)
    with pytest.raises(api.IntegrationError):
        d.heartbeat(**dict(kw,generation="stale"))
    RPAAgentGrant.objects.filter(agent=a).update(enabled=False)
    assert not d.heartbeat(**kw)["proceed"]
    assert RPATask.objects.get().status == "manual_required"


def test_legacy_and_device_boundaries(env):
    from rest_framework.test import APIClient
    client=APIClient()
    env.submit()
    key="x"*43
    a=env.agents[0]
    sample=f"{a.pk}.{key}"
    a.device_digest=d.digest(sample)
    a.save()
    path="/api/rpa/v2/tasks/claim/"
    body=dict(protocol_version=2,request_id="req")
    assert client.post(path,body,format="json",HTTP_AUTHORIZATION="Station "+sample).status_code == 403
    response=client.post(path,body,format="json",HTTP_AUTHORIZATION="RPA2 "+sample)
    assert response.status_code == 200
    assert response.data["data"]["task"]["action"] == api.ACTION
    assert client.get("/api/internal/rpa/tasks/",HTTP_AUTHORIZATION="RPA2 "+sample).status_code in (401,403)


def test_cancel_and_receipt(env):
    task=env.submit()["task_id"]
    api.cancel(context=env.ctx,task_id=task,request_id="demo",reason="test")
    assert claim(env.agents[0]) is None
    assert api.get_progress(context=env.ctx,task_ids=[task])[0]["status"]=="cancelled"
    assert api.get_receipt(context=env.ctx,task_id=task)["receipt_id"] is None


def test_legacy_export_is_inert(env):
    from apps.rpa.device_services import reconcile
    tenant_id = env.ctx["tenant_id"]
    record = dict(tenant_id=tenant_id,agent_id=env.agents[0].pk,store_id="104",
                  environment_ref="new",seller_ref="seller")
    rows = RPAStoreBinding.objects.filter(store_id="104")
    assert reconcile(tenant_id=tenant_id,records=[record])[0]["state"] == "pending"
    assert not rows.exists()
    for expected in ["pending","unchanged"]:
        assert reconcile(tenant_id=tenant_id,records=[record],apply=True)[0]["state"] == expected
    assert not rows.get().takeover
    assert reconcile(tenant_id=tenant_id,records=[dict(record,seller_ref="other")],apply=True)[0]["state"]=="conflict"
    assert rows.get().seller_ref=="seller"


def test_no_adapter_no_submission(env, monkeypatch):
    monkeypatch.setattr(api,"adapter",lambda:None)
    with pytest.raises(api.IntegrationError,match="ADAPTER_UNAVAILABLE"):
        env.submit()
    assert not RPATask.objects.exists()


def test_invalid_steps_and_partial_success(env):
    env.submit()
    a=env.agents[0]
    run=claim(a)
    event=dict(task_id=run["task_id"],attempt_no=1,seq=2,step_code="OPEN_ENV",status="success",
               occurred_at=timezone.now().isoformat(),checked=0,total=1)
    assert d.heartbeat(**args(a,run),event=event)["ack"]==0
    with pytest.raises(api.IntegrationError):
        d.heartbeat(**args(a,run),event=dict(event,seq=1))
    kw=report(a,run)
    with pytest.raises(api.IntegrationError):
        d.finish(**dict(kw,result=dict(kw["result"],checked=0)))
    assert not env.adapter.apply_result.called


@pytest.mark.parametrize("early", [False, True])
def test_single_store_takeover_and_release(env, early):
    from apps.integrations.models import (MarketplaceStoreAuthorization, PlatformIntegrationConfig,
        authorization_service_write, marketplace_identity_key, marketplace_store_binding_key)
    from apps.masterdata.models import PlatformMaster, StoreMaster
    from apps.rpa.agent_v2 import DeviceAPI
    from apps.rpa.models import RPATool
    from apps.audit.models import OperationLog
    from tests.test_ui_p3_rpa_management import create_user, grant, client_for

    agent = env.agents[0]
    tenant = agent.tenant
    owner = create_user(tenant, "operator")
    grant(owner, "rpa.bindings.manage", "rpa.dispatch.manage", "rpa.modules.manage")
    client = client_for(owner)
    platform = PlatformMaster.objects.create(tenant=tenant, code="lazada", name="Lazada", platform_type="lazada")
    shop = StoreMaster.objects.create(pk=101, tenant=tenant, platform=platform, code="LZ9PH",
                                      name="Test", country_code="PH", currency="PHP")
    cfg = PlatformIntegrationConfig.objects.create(tenant=tenant, platform="lazada", account_alias="Test",
        environment="pilot", status="verified", regions=["PH"], created_by=owner)
    identity = marketplace_identity_key("lazada", "PH", "100")
    with authorization_service_write():
        MarketplaceStoreAuthorization.objects.create(tenant=tenant, integration_config=cfg, store=shop,
            platform="lazada", region="PH", platform_store_id="100", platform_identity_key=identity,
            active_platform_identity_key=identity, active_store_binding_key=marketplace_store_binding_key(
                tenant.pk, "lazada", shop.pk), merchant_subject_id="demo", credential_id="fixture",
            token_id="fixture", status="active", authorized_at=timezone.now(), created_by=owner, updated_by=owner)
    original = dict(agent_id=agent.pk, shop="LAZADA9号店PH(运动)", mall="mall9", seller="100")
    if early:
        original = dict(agent_id=agent.pk, shop=original["shop"])
    tool = RPATool.objects.create(tenant=tenant, code="lazada-flash-101", name="Test", config=original)
    agent.rpastorebinding_set.filter(store_id="101").delete()
    others = list(agent.rpastorebinding_set.order_by("pk").values())
    path = f"/api/internal/rpa/devices/{agent.pk}/bindings/"
    payload = dict(store_id="101", version=0, op="takeover")
    outsider = create_user(Tenant.objects.create(name="Other", code="outside"), "outsider")
    grant(outsider, "rpa.bindings.manage")
    assert client_for(outsider).post(path, payload, format="json").status_code == 404
    limited = create_user(tenant, "limited")
    assert client_for(limited).post(path, payload, format="json").status_code == 403
    grant(limited, "rpa.bindings.manage", scope_type="custom",
          config={"rpa_device_ids":[agent.pk], "store_ids":[102]})
    assert client_for(limited).post(path, payload, format="json").status_code in (403, 404)
    assert client.post(path, dict(payload, seller_ref="999"), format="json").status_code == 400
    tool.config = dict(original, agent_id=env.agents[1].pk)
    tool.save()
    assert client.post(path, payload, format="json").status_code == 400
    tool.config = original
    tool.save()
    if early:
        from apps.rpa.device_services import stage_legacy_binding
        assert client.post(path, payload, format="json").status_code == 400
        row = dict(mall_id="mall9", mall_name=original["shop"], platform_name="lazada后台-菲律宾")
        def stage(pages, actor=owner):
            return stage_legacy_binding(actor=actor, agent_id=agent.pk, store_id="101", pages=pages)
        for pages in ([], [[row]*100], [[row, dict(row, mall_id="other")]],
                      [[row, dict(row, mall_name="LZ9PH", mall_id="other")]],
                      [[row, dict(row, mall_name="other")]], [[dict(row, platform_name="other")]],
                      [[dict(row, mall_name="LZ9PH")]]):
            with pytest.raises(api.IntegrationError):
                stage(pages)
        for actor in (limited, outsider):
            with pytest.raises(api.IntegrationError):
                stage([[row]], actor)
        assert not agent.rpastorebinding_set.filter(store_id="101").exists()
        staged = stage([[row]])
        assert not staged["takeover"] and staged["status"] == "pending"
        assert stage([[row]]) == staged
        payload["version"] = staged["version"]
    grant_row = RPAAgentGrant.objects.get(agent=agent, action=env.action)
    grant_row.enabled = False
    grant_row.save()
    assert client.post(path, payload, format="json").status_code == 400
    modules = "/api/internal/rpa/modules/lazada_flash/"
    assert client.patch(modules, dict(enabled=True, agents=[a.pk for a in env.agents[:2]],
                        version=env.action.version), format="json").status_code == 200
    assert client.post(path, payload, format="json").status_code == 200
    assert client.post(path, payload, format="json").status_code == 400
    b = agent.rpastorebinding_set.get(store_id="101")
    assert b.status == "pending" and b.takeover and not b.verified_at
    env.submit()
    assert claim(agent) is None
    def heartbeat():
        return DeviceAPI(op="heartbeat").execute(agent, dict(client_version="2.0.0", capabilities=[api.ACTION]), None)
    cfg.status = "disabled"
    cfg.save(update_fields=["status"])
    assert heartbeat()["pending"] == []
    cfg.status = "verified"
    cfg.save(update_fields=["status"])
    assert heartbeat()["pending"] == [dict(store_id="101", environment_ref="mall9")]
    def discover(seller):
        return DeviceAPI(op="discovery").execute(agent, dict(store_id="101", environment_ref="mall9",
                                                            seller_ref=seller), None)["status"]
    assert discover("999") == "conflict"
    assert claim(agent) is None
    b.refresh_from_db()
    assert client.post(path, dict(payload, op="recheck", version=b.version), format="json").status_code == 200
    assert discover("100") == "verified"
    assert heartbeat()["pending"] == []
    policy = f"/api/internal/rpa/actions/{env.action.pk}/policies/"
    assert client.patch(policy, dict(scope_key="store/101", mode="specified", version=0,
                        target_agent_id=agent.pk), format="json").status_code == 200
    tool.config = dict(original, mall="changed")
    tool.save()
    assert claim(agent) is None
    tool.config = original
    tool.save()
    job = claim(agent)
    assert job["environment_ref"] == "mall9"
    b.refresh_from_db()
    release = dict(payload, op="release", version=b.version)
    assert client.post(path, release, format="json").status_code == 400
    assert d.finish(**report(agent, job))["receipt_id"]
    assert client.post(path, release, format="json").status_code == 200
    b.refresh_from_db()
    assert not b.takeover and not b.verified_at and not heartbeat()["pending"]
    with pytest.raises(api.IntegrationError, match="FORBIDDEN"):
        discover("100")
    env.submit(3)
    assert claim(agent, "next") is None
    tool.refresh_from_db()
    assert tool.config == original
    assert list(agent.rpastorebinding_set.exclude(pk=b.pk).order_by("pk").values()) == others
    assert OperationLog.objects.filter(tenant=tenant, action__in=["binding.takeover","binding.release"]).count() == 2
