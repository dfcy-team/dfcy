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
