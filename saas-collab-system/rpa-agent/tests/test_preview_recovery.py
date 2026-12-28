import sys
import threading
from pathlib import Path
from unittest.mock import Mock, MagicMock

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
import preview_v2 as v


def test_lost_step_ack_and_finish_reply():
    saved, events, results, calls = [], [], [], []
    def post(path, **data):
        calls.append(path)
        if path == "heartbeat/":
            return {}
        if path == "tasks/claim/":
            return {"task": dict(action="lazada_flash_preview", task_id="1", attempt_no=1,
                attempt_id="fixture", generation="test", request=dict(business_id="demo",
                snapshot_version=1, snapshot={"rows": []}))}
        if path.endswith("events/"):
            event = data["event"]
            events.append(event.copy())
            if len(events) == 2:
                raise requests.ReadTimeout()
            return dict(proceed=True, ack=event["seq"])
        results.append(data["result"].copy())
        if len(results) == 1:
            raise requests.ConnectionError()
        return {"receipt_id":"ok"}

    def inspect(job, step):
        for code in ("OPEN_ENV","VERIFY_SELLER","LOCATE_SOURCE","CHECK_SLOT"):
            step(code)
        return []
    args = post, threading.Event(), lambda: saved[-1] if saved else None, saved.append, Mock(side_effect=inspect)
    with pytest.raises(requests.ConnectionError):
        v.run(*args)
    assert events[1] == events[2] and results[0]["status"] == "success"
    v.run(*args)
    assert calls[-2:] == ["heartbeat/", "attempts/fixture/finish/"]
    assert results[0] == results[1] and saved[-1] is None
    assert calls.count("tasks/claim/") == args[-1].call_count == 1


@pytest.mark.parametrize("status,code", [(400,"INVALID_PAYLOAD"),(409,"LEASE_LOST"),(503,"DELIVERY_PENDING")])
def test_pending_heartbeat_and_rejection(tmp_path, monkeypatch, status, code):
    client = MagicMock()
    client.KEY = tmp_path / "fixture.dat"
    client.V2 = "https://fixture.invalid/"
    client.protect = lambda data, *args: data
    f = client.KEY.with_suffix(".preview")
    raw = b'{"path":"attempts/demo/finish/","body":{"result":{"task_id":"22"}}}'
    f.write_bytes(raw)
    paths = []
    def send(url, **kw):
        paths.append(url[len(client.V2):])
        ok = paths[-1] == "heartbeat/"
        response = Mock(status_code=200 if ok else status)
        response.json.return_value = dict(success=ok, code=code, data={"protocol_version":2})
        if not ok:
            response.raise_for_status.side_effect = requests.HTTPError(response=response)
        return response
    monkeypatch.setattr(requests,"post",send)
    v.station_round("fixture", threading.Event(), client)
    assert paths == ["heartbeat/","attempts/demo/finish/"]
    assert any(call.args[0][0] == "beat" for call in client.NOTICE.put.call_args_list)
    if status == 503:
        assert f.read_bytes() == raw
    else:
        assert not f.exists() and next(tmp_path.glob("*.rejected")).read_bytes() == raw


def test_restart_with_uncertain_event_does_not_reopen_browser():
    event = dict(task_id="9", seq=2, step_code="OPEN_ENV", occurred_at="fixture")
    saved = [dict(path="attempts/demo/events/", body=dict(generation="g",event=event),
                  base=dict(task_id="9", total=1))]
    calls = []
    def post(path, **data):
        calls.append(path)
        if path == "heartbeat/":
            return {}
        if path.endswith("events/"):
            assert data["event"] == event
            return {"proceed":True, "ack":2}
        assert data["result"]["last_success_step"] == "OPEN_ENV"
        assert data["result"]["status"] == "manual_required"
        assert data["result"]["error_code"] == "RESULT_UNKNOWN"
        return {"receipt_id":"ok"}
    inspect = Mock()
    v.run(post, threading.Event(), lambda:saved[-1], saved.append, inspect)
    assert saved[-1] is None and not inspect.called
    assert calls == ["heartbeat/","attempts/demo/events/","attempts/demo/finish/"]


def test_disabled_event_is_not_reported_as_a_page_failure():
    saved = []
    def post(path, **data):
        if path == "heartbeat/":
            return {}
        if path == "tasks/claim/":
            return {"task":dict(action="lazada_flash_preview", task_id="1", attempt_no=1,
                attempt_id="fixture", generation="g", request=dict(business_id="x",
                snapshot_version=1,snapshot={"rows":[]}))}
        assert path.endswith("events/")
        raise PermissionError()
    with pytest.raises(PermissionError):
        v.run(post,threading.Event(),lambda:None,saved.append,Mock())
    assert saved[-1]["path"].endswith("events/")


@pytest.mark.parametrize("mode", ["wrong", "missing", "stale", "open"])
def test_preview_start_error_receipt(mode):
    from playwright.sync_api import sync_playwright
    from lazada_flash_browser import inspect_copy, select_preview_start
    job = dict(action="lazada_flash_preview", task_id="1", attempt_no=1,
               attempt_id="fixture", generation="test", request=dict(business_id="demo",
               snapshot_version=1, snapshot={"rows": [], "slot": {"action": "ready", "activity_ids": ["1"]}}))
    results = []

    def post(path, **data):
        if path == "heartbeat/":
            return {}
        if path == "tasks/claim/":
            return {"task": job}
        if path.endswith("events/"):
            return dict(proceed=True, ack=data["event"]["seq"])
        results.append(data["result"])
        return {"receipt_id": "ok"}

    def inspect(task, step):
        if mode == "stale":
            inspect_copy(None, task["request"]["snapshot"], step)
        for code in ("OPEN_ENV", "VERIFY_SELLER", "LOCATE_SOURCE"):
            step(code)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.set_content("""<input placeholder="开始时间"><div class="time_popup_item"
                onclick="const f=document.querySelector('input');this.hidden='%s'!=='open';
                if ('%s'==='missing') f.remove();else f.value='%s'">18:00</div><p>18:00</p>"""
                % (mode, mode, "17:00" if mode == "wrong" else "18:00"))
            wait = page.wait_for_function
            page.wait_for_function = lambda js, **kw: wait(js, **dict(kw, timeout=300))
            select_preview_start(page, "18:00", stats)
        return []

    stats = {}
    v.run(post, threading.Event(), lambda: None, Mock(), inspect)
    result, = results
    if mode == "stale":
        assert (result["status"], result["error_code"]) == ("failed", "STALE_SNAPSHOT")
    else:
        assert (result["status"], result["error_code"]) == ("manual_required", "PAGE_CHANGED")
        assert result["last_success_step"] == "LOCATE_SOURCE"
        assert stats["start_state"] == {"wrong": "二十四小时制 17:00", "missing": "控件不可读",
                                        "open": "弹层未关闭"}[mode]
    assert result["checked"] == 0
