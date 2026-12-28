"""Isolated RPA2 service tests. No Lazada or device connections."""
from copy import deepcopy

import pytest
from django.utils import timezone

from apps.rpa import dispatch as d, integration_v1 as api
from apps.rpa.models import RPAAction, RPAAgentGrant, RPATask
from .test_rpa_v2 import V, args, claim, env

pytestmark = pytest.mark.django_db


@pytest.fixture
def live(env, settings):
    settings.RPA_LAZADA_FLASH_LIVE_ENABLED = True
    action = RPAAction.objects.create(module=env.action.module, code=api.LIVE, enabled=True, risk="live")
    agent = env.agents[0]
    agent.client_version = "2.1.0"
    agent.capabilities = [api.ACTION, api.LIVE]
    agent.save()
    env.grant = RPAAgentGrant.objects.create(agent=agent, action=action, enabled=True, granted_by_id=1)
    r = deepcopy(V["request"])
    r.update(action=api.LIVE, dedupe_key=api.LIVE+":501:1", not_before="2020-01-01T00:00:00Z")
    r["snapshot"]["rows"][0]["price"] = "180.00"
    env.adapter.authorize.return_value.update(snapshot=deepcopy(r["snapshot"]), store_id=r["store_id"])
    env.req = r
    env.create = lambda: api.create_live_task(context=env.ctx, request=r)
    env.agent = agent
    return env


def test_live_closed_and_separate(live, settings):
    settings.RPA_LAZADA_FLASH_LIVE_ENABLED = False
    with pytest.raises(api.IntegrationError):
        live.create()
    settings.RPA_LAZADA_FLASH_LIVE_ENABLED = True
    with pytest.raises(api.IntegrationError):
        api.submit(context=live.ctx, request=live.req)
    assert not live.create()["replayed"] and live.create()["replayed"]
    live.grant.enabled = False
    live.grant.save()
    assert claim(live.agent) is None
    live.grant.enabled = True
    live.grant.save()
    live.agent.capabilities = [api.ACTION]
    live.agent.save()
    assert claim(live.agent) is None


@pytest.mark.parametrize("key", ["store_id", "snapshot"])
def test_authority(live, key):
    live.adapter.authorize.return_value[key] = None
    with pytest.raises(api.IntegrationError):
        live.create()
    assert not RPATask.objects.exists()


def test_live_receipt(live):
    live.create()
    job = claim(live.agent)
    assert job["action"] == api.LIVE
    kw = args(live.agent, job)
    def query(op, response, key=""):
        live.adapter.live_query.return_value = response
        return d.live_query(**kw, op=op, activity_id=key)

    for seq, step in enumerate(api.LIVE_STEPS, 1):
        event = dict(task_id=job["task_id"], attempt_no=1, seq=seq, step_code=step,
            checked=int(seq >= 7), total=1, occurred_at=timezone.now().isoformat(), status="success")
        if step == "BEFORE_SUBMIT":
            with pytest.raises(api.IntegrationError):
                d.heartbeat(**kw, event=event)
            query("lookup", {"hits":[]})
        if step == "VERIFY_ACTIVITY":
            stopped = api.cancel(context=live.ctx, task_id=job["task_id"], request_id="late", reason="test")
            assert stopped["reason"] == "SUBMISSION_STARTED" and not stopped["cancel_requested"]
            with pytest.raises(api.IntegrationError):
                d.heartbeat(**kw, event=event)
            query("lookup", {"hits":[dict(id="900", status="NOT_START")]})
            detail = dict(id="900", status="NOT_START", period_start_time="2030-01-01 12:00:00",
                period_end_time="2030-01-01 18:00:00", sku_model_list=live.req["snapshot"]["rows"])
            with pytest.raises(api.IntegrationError):
                query("detail", dict(detail, sku_model_list=[]), "900")
            query("detail", detail, "900")
        assert d.heartbeat(**kw, event=event)["ack"] == seq
    result = dict(V["result"], task_id=job["task_id"], action=api.LIVE, activity_id="900", verified=True,
                  differences=[])
    for bad in (dict(verified=False),dict(activity_id="901"),dict(checked=0)):
        with pytest.raises(api.IntegrationError):
            d.finish(**kw, result=dict(result, **bad))
    assert not d.finish(**kw, result=result)["replayed"]
    assert d.finish(**kw, result=result)["replayed"]
    assert live.adapter.apply_result.call_count == 1
    assert all(c.kwargs["action"] == api.LIVE for c in live.adapter.authorize.call_args_list)
    assert "before_submit" in {c.kwargs["phase"] for c in live.adapter.authorize.call_args_list}
    assert api.get_receipt(context=live.ctx,task_id=job["task_id"])["verified"]


@pytest.mark.parametrize("outcome", ["success", "lost_reply", "unknown"])
def test_runner_to_service(live, outcome):
    import importlib.util
    import threading
    from apps.rpa.agent_v2 import DeviceAPI
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "rpa-agent/agents/preview_v2.py"
    spec = importlib.util.spec_from_file_location("station_runner", path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    live.create()
    submitted, saved = [], []

    def post(path, **body):
        parts = path.strip("/").split("/")
        op = parts[-1]
        attempt = parts[1] if parts[0] == "attempts" else None
        if op == "query":
            if body["op"] == "lookup":
                data = {"hits":[dict(id="7001", status="NOT_START")] if submitted else []}
            else:
                data = dict(id="7001", status="NOT_START", period_start_time="2030-01-01 12:00:00",
                            period_end_time="2030-01-01 18:00:00", sku_model_list=live.req["snapshot"]["rows"])
            live.adapter.live_query.return_value = data
        reply = DeviceAPI(op=op).execute(live.agent, body, attempt)
        if op == "finish" and outcome == "lost_reply" and not reply["replayed"]:
            raise ConnectionError()
        return reply

    def execute(job, step, query):
        assert job["request"] == live.req
        for code in api.LIVE_STEPS[1:7]:
            step(code)
        assert query("lookup") == {"hits":[]}
        step("BEFORE_SUBMIT")
        submitted.append(True)
        if outcome == "unknown":
            raise TimeoutError()
        activity = query("lookup")["hits"][0]["id"]
        return query("detail", activity)["id"]

    def run():
        runner.run(post, threading.Event(), lambda: saved[-1] if saved else None, saved.append,
                   None, execute_live=execute)

    if outcome == "lost_reply":
        with pytest.raises(ConnectionError):
            run()
    run()
    assert saved[-1] is None and submitted == [True]
    assert live.adapter.apply_result.call_count == 1
    task = RPATask.objects.get(task_type=api.LIVE)
    assert task.delivery_state == "delivered" and task.attempts.count() == 1
    if outcome == "unknown":
        assert task.status == "manual_required" and task.wait_reason == "RESULT_UNKNOWN"
    else:
        assert task.status == "success" and task.result["activity_id"] == "7001"


@pytest.mark.parametrize("change", ["cancel", "revoke", "switch", "lease", "wrong_device"])
def test_live_fences(live, settings, change):
    from datetime import timedelta
    live.create()
    job = claim(live.agent)
    kw = args(live.agent, job)
    task = RPATask.objects.get(task_type=api.LIVE)
    if change == "wrong_device":
        with pytest.raises(api.IntegrationError):
            d.live_query(**args(live.agents[1], job), op="lookup", activity_id="")
        live.adapter.live_query.assert_not_called()
        return
    if change == "cancel":
        assert api.cancel(context=live.ctx, task_id=task.pk, request_id="stop", reason="test")["cancel_requested"]
    elif change == "revoke":
        live.grant.enabled = False
        live.grant.save()
    elif change == "switch":
        settings.RPA_LAZADA_FLASH_LIVE_ENABLED = False
    else:
        task.attempts.update(lease_until=timezone.now()-timedelta(seconds=1))
    assert not d.heartbeat(**kw)["proceed"]
    assert claim(live.agent, "no-second-attempt") is None
    task.refresh_from_db()
    assert task.attempts.count() == 1 and task.status == "manual_required"
    live.adapter.apply_result.assert_not_called()
