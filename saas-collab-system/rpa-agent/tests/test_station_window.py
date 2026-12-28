import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
import flash_station as station
import lazada_bindings as legacy


@pytest.mark.parametrize("already_open", [True, False])
def test_owner_and_handoff(monkeypatch, already_open):
    with sync_playwright() as pw:
        browser = pw.chromium.launch() if already_open else None
        initial = None

        def connect(pw, mall):
            nonlocal browser, initial
            if browser is None:
                browser = pw.chromium.launch()
            if initial is None:
                context = browser.new_context()
                initial = context.new_page()
            return browser.contexts[0]

        if not hasattr(station.ctypes, "windll"):
            monkeypatch.setattr(station, "browser_processes", lambda: None if already_open else set())
        open_shop = Mock(side_effect=connect)
        monkeypatch.setattr(station, "open_shop", open_shop)
        with station.ShopWindow(pw) as shop:
            first = shop.page("101", "mall", "seller")
            manual = first.context.new_page()
            second = shop.page("101", "mall", "seller")
            assert first.is_closed() and not second.is_closed()
            assert not initial.is_closed() and open_shop.call_count == 1
            final = shop.page("102", "other", "other-seller")
            assert second.is_closed() and open_shop.call_count == 2
            assert initial.is_closed() != already_open
        assert final.is_closed() and not manual.is_closed()
        browser.close()


def test_legacy_consecutive(monkeypatch):
    plans = iter([dict(task_id=i, store="LZ9PH") for i in (1, 2)] + [dict(status="empty")])
    done = []
    def post(path, op, **data):
        if op == "claim_draft":
            return next(plans)
        done.append(data["task_id"])
        return {}
    monkeypatch.setattr(legacy,"read_seller",lambda page:"seller")
    store = dict(id=9, code="LZ9PH")
    identity = dict(shop="test", mall="mall", seller="seller")
    preview = Mock(return_value=dict(verified=1,stock_differences=[]))
    legacy.preview_one(post,store,identity,Mock(),preview,repeat=True)
    assert done == [1,2]


def test_uncertain_owner_on_failure(monkeypatch):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        original = browser.new_context().new_page()
        monkeypatch.setattr(station, "browser_processes", lambda: None)
        monkeypatch.setattr(station, "open_shop", lambda *args: original.context)
        with pytest.raises(RuntimeError):
            with station.ShopWindow(pw) as shop:
                task = shop.page("101", "mall", "seller")
                raise RuntimeError("interrupted")
        assert task.is_closed() and not original.is_closed()
        browser.close()


@pytest.mark.parametrize("receipt", [True, False])
def test_queue_stops_without_receipt(monkeypatch, tmp_path, receipt):
    import threading
    import requests
    import preview_v2
    import lazada_flash_browser

    queue = iter(["101", "101", "102", None])
    finished, opened, pages = [], [], []

    def connect(pw, mall):
        opened.append(mall)
        return pw.chromium.launch().new_context()

    def send(url, json, **kwargs):
        data = {}
        if url.endswith("tasks/claim/"):
            store = next(queue)
            task_id = str(len(finished) + 1)
            data["task"] = None if not store else dict(
                action="lazada_flash_preview", environment_ref=store, seller_ref="seller",
                task_id=task_id, attempt_id=task_id, attempt_no=1, generation="test",
                request=dict(store_id=store, snapshot_version=1, business_id=task_id, snapshot=dict(rows=[])))
        elif url.endswith("events/"):
            data = dict(proceed=True, ack=json["event"]["seq"])
        elif url.endswith("finish/"):
            assert json["result"]["status"] == "success"
            finished.append(json["result"]["task_id"])
            if receipt:
                data["receipt_id"] = "accepted"
        response = Mock(status_code=200)
        response.json.return_value = dict(success=True, data=data)
        return response

    monkeypatch.setattr(requests, "post", send)
    monkeypatch.setattr(station, "KEY", tmp_path / "fixture.dat")
    monkeypatch.setattr(station, "protect", lambda data: data)
    monkeypatch.setattr(station, "open_shop", connect)
    monkeypatch.setattr(legacy, "read_seller", lambda page: "seller")
    monkeypatch.setattr(lazada_flash_browser, "inspect_copy", lambda page, *_, timer: pages.append(page) or [])
    preview_v2.station_round("fixture", threading.Event(), station)
    assert finished == (["1", "2", "3"] if receipt else ["1"])
    assert opened == (["101", "102"] if receipt else ["101"])
    assert all(p.is_closed() for p in pages)
    assert station.KEY.with_suffix(".preview").exists() != receipt
    timings = (tmp_path / "preview-timing.log").read_text(encoding="utf-8")
    assert timings.count("结果回传") == len(finished)
    assert ("已签收" if receipt else "未确认") in timings


def test_v2_idle_worker_heartbeat(monkeypatch, tmp_path):
    import queue
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import preview_v2

    notices = queue.Queue()
    monkeypatch.setattr(station, "NOTICE", notices)
    monkeypatch.setattr(station, "KEY", tmp_path / "fixture.dat")
    def reply(url, **kwargs):
        data = {"protocol_version": 2, "pending": []} if url.endswith("heartbeat/") else {"task": None}
        return Mock(status_code=200, json=lambda: {"success": True, "data": data})

    monkeypatch.setattr(station.requests, "post", reply)
    with ThreadPoolExecutor(max_workers=1) as pool:
        for _ in range(2):
            pool.submit(preview_v2.station_round, "fixture", threading.Event(), station).result(timeout=15)
            assert notices.get_nowait()[0] == "beat"
            assert notices.empty()
        monkeypatch.setattr(station.requests, "post", Mock(return_value=Mock(
            status_code=200, json=lambda: {"success": False})))
        with pytest.raises(ValueError):
            pool.submit(preview_v2.station_round, "fixture", threading.Event(), station).result(timeout=15)
        assert notices.empty()
