"""Local pages and mocked RPA endpoints only."""
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
import live_v2 as live
import preview_v2 as runner
from lazada_flash_browser import BASE


@pytest.mark.parametrize("case", ["success", "occupied", "wrong_stock", "wrong_seller", "replayed", "unknown", "wrong_detail"])
def test_live_once(case, monkeypatch):
    row = dict(item_id="1", sku_id="2", seller_sku="A", promotion="10.00", price="8.50",
               sku_quantity=3, available=6 if case == "wrong_stock" else 5)
    snapshot = dict(source="9", rows=[row], slot=dict(start="2030-12-27T18:00:00+08:00",
                                                     action="ready", activity_ids=[]))
    job = dict(action=runner.LIVE, task_id="1", attempt_id="1", generation="fixture", attempt_no=1,
               seller_ref="demo", request=dict(action=runner.LIVE, snapshot=snapshot, business_id="1", snapshot_version=1))
    messages, results, saved = [], [], []
    monkeypatch.setattr(live, "sleep", lambda seconds: None)
    monkeypatch.setattr(live, "read_seller", lambda p: "other" if case == "wrong_seller" else "demo")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_context().new_page()
        page.context.route("**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body="""
        <table><tr><td></td><td></td><td>已过期</td><td>复制</td></tr></table>
        <button>选择SKU (1)</button>
        <input placeholder="选择日期" value="2030-12-27"><div title="2030-12-27">27</div>
        <input placeholder="开始时间"><div>18:00</div><input placeholder="选择小时">
        <div class="time_popup_item">6</div><div>结束时间: 2030-12-28 00:00:00</div>
        <table><tr><td>ID: 1</td></tr><tr><td><input type="checkbox"></td><td>Seller SKU: A</td>
        <td>₱10.00</td><td><input value="7"><input></td><td><input value="2"></td><td>5</td></tr></table>
        <button onclick="window.sent++">提交</button><script>window.sent=0</script>"""))
        page.goto(BASE+"create")
        monkeypatch.setattr(live.Seller, "row", lambda self, key: page.locator("tr").first)

        def post(path, **kw):
            if path == "heartbeat/":
                assert runner.LIVE in kw["capabilities"]
                return {}
            if path == "tasks/claim/":
                return {"task":job}
            if path.endswith("events/"):
                e = kw["event"]
                messages.append(e["step_code"])
                return dict(proceed=True, ack=e["seq"], replayed=case=="replayed" and e["step_code"]=="BEFORE_SUBMIT")
            if path.endswith("query/"):
                if kw["op"] == "lookup":
                    found = case == "occupied" or (page.evaluate("sent") and case != "unknown")
                    return dict(hits=[dict(id="92",status="NOT_START")] if found else [])
                return dict(id="92",status="NOT_START",period_start_time="2030-12-27 18:00:00",
                            period_end_time="2030-12-28 00:00:00",sku_model_list=[] if case=="wrong_detail" else [row])
            results.append(kw["result"])
            return {"receipt_id":"local"}

        def execute(job, step, query):
            step("OPEN_ENV")
            step("VERIFY_SELLER")
            return live.create_activity(page, job, step, query)

        runner.run(post, threading.Event(), lambda: None, saved.append, Mock(), execute_live=execute)
        result, = results
        assert page.evaluate("sent") == int(case in ("success", "unknown", "wrong_detail"))
        assert result["verified"] is (case=="success")
        assert result["activity_id"] == ("92" if case=="success" else "")
        assert saved[-1] is None
        if case=="success":
            assert result["status"]=="success" and messages[-2:] == ["VERIFY_ACTIVITY", "REPORT"]
        elif case in ("unknown","wrong_detail","replayed"):
            assert result["status"]=="manual_required" and result["error_code"]=="RESULT_UNKNOWN"
        else:
            assert result["status"] != "success"
        browser.close()
