"""RPA2 runner. Live execution is opt-in. The persisted envelope is retried before any new browser work."""
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import requests


class Rejected(Exception):
    """The server explicitly rejected an envelope that cannot be replayed."""


TRANSIENT = (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError,
             requests.exceptions.JSONDecodeError)


def now():
    return datetime.now(timezone.utc).isoformat()


def compare(rows, actual):
    wanted = {(r["item_id"], r["seller_sku"]):r for r in rows}
    if len(actual) != len(rows) or set(wanted) != {tuple(r[:2]) for r in actual}:
        raise ValueError("PAGE_CHANGED")
    diffs = []
    for item, sku, promo, available, selected, price, qty in actual:
        row = wanted[item, sku]
        for field, value in (("promotion",promo), ("price",price), ("sku_quantity",qty), ("available",available)):
            expected = row[field]
            parsed = int(value) if type(expected) is int else Decimal(value)
            if parsed != Decimal(expected):
                diffs.append(dict(sku_id=row["sku_id"], field=field, expected=expected,
                                  actual=parsed if type(expected) is int else format(parsed,"f")))
    return diffs


LIVE = "lazada_flash_live"


def run(post, stop, load, persist, inspect, discover=None, execute_live=None):
    hello = dict(client_version="2.0.0", capabilities=["lazada_flash_preview"])
    if execute_live:
        hello.update(client_version="2.1.0", capabilities=["lazada_flash_preview", LIVE])
    health = post("heartbeat/", **hello)
    pending = load()
    if pending:
        if "event" in pending["body"]:
            # The browser session ended. Reconcile the original sequence without reopening it.
            event = pending["body"]["event"]
            ack = post(pending["path"], **pending["body"])
            if not ack.get("proceed") or ack.get("ack") != event["seq"]:
                raise Rejected()
            result = dict(pending["base"], status="manual_required", checked=0, differences=[],
                          last_success_step=event["step_code"], error_code="RESULT_UNKNOWN", finished_at=now())
            pending = dict(path=pending["path"].removesuffix("events/")+"finish/",
                           body=dict(generation=pending["body"]["generation"], result=result))
            persist(pending)
        receipt = post(pending["path"], **pending["body"])
        if receipt.get("receipt_id"):
            persist(None)
        return
    if discover and health.get("pending") and not stop.is_set():
        discover(health["pending"][0])
        return
    if stop.is_set():
        return
    job = post("tasks/claim/", request_id=uuid.uuid4().hex)["task"]
    if not job:
        return
    live = job["action"] == LIVE
    if live and (not execute_live or job["request"].get("action") != LIVE or job["attempt_no"] != 1):
        raise ValueError("UNSUPPORTED_VERSION")
    if not live and job["action"] != "lazada_flash_preview":
        raise ValueError("UNSUPPORTED_VERSION")
    request = job["request"]
    total = len(request["snapshot"]["rows"])
    root = "attempts/"+job["attempt_id"]+"/"
    done = threading.Event()
    lost = threading.Event()
    steps = []
    sending_step = False

    def renew():
        while not done.wait(20):
            try:
                post("heartbeat/", **hello)
            except TRANSIENT:
                pass
            except Exception:
                lost.set()
                return
            try:
                if not post(root+"heartbeat/", generation=job["generation"])["proceed"]:
                    lost.set()
                    return
            except TRANSIENT:
                continue
            except Exception:
                lost.set()
                return

    def step(code):
        nonlocal sending_step
        if stop.is_set() or lost.is_set():
            raise InterruptedError()
        event = dict(task_id=job["task_id"], attempt_no=job["attempt_no"], step_code=code,
                     seq=len(steps)+1, status="success", occurred_at=now(), total=total,
                     checked=total if code in ("CHECK_STOCK", "BEFORE_SUBMIT", "VERIFY_ACTIVITY", "REPORT") else 0)
        body = dict(generation=job["generation"], event=event)
        sending_step = True
        persist(dict(path=root+"events/", body=body, base=result.copy()))
        for delay in (0, 1, 3):
            if stop.wait(delay) or lost.is_set():
                raise InterruptedError()
            try:
                reply = post(root+"events/", **body)
                break
            except TRANSIENT:
                if delay == 3:
                    raise
        if not reply.get("proceed") or reply.get("ack") != event["seq"]:
            raise Rejected()
        # Keep the checkpoint until the next step or the final envelope replaces it.
        steps.append(code)
        sending_step = False
        if code == "BEFORE_SUBMIT" and (reply.get("replayed") or stop.is_set() or lost.is_set()):
            raise ValueError("RESULT_UNKNOWN")

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    result = dict(schema_version=1, task_id=job["task_id"], business_id=request["business_id"],
                  snapshot_version=request["snapshot_version"], attempt_no=job["attempt_no"], total=total)
    if live:
        result.update(action=LIVE, activity_id="", verified=False)

    def query(op, activity_id=""):
        if lost.is_set() or stop.is_set():
            raise InterruptedError()
        return post(root+"query/", generation=job["generation"], op=op, activity_id=activity_id)

    try:
        step("CLAIM")
        if live:
            activity = execute_live(job, step, query)
            step("VERIFY_ACTIVITY")
            differences = []
        else:
            actual = inspect(job, step)
            differences = compare(request["snapshot"]["rows"], actual)
            step("CHECK_ITEMS")
            step("CHECK_STOCK")
        step("REPORT")
        if live:
            result.update(activity_id=activity, verified=True)
        result.update(status="success", checked=total, differences=differences)
    except InterruptedError:
        return
    except Exception as exc:
        if sending_step:
            raise
        code = str(exc) if str(exc) in ("LOGIN_REQUIRED","SCOPE_CHANGED","STALE_SNAPSHOT") else "PAGE_CHANGED"
        if live and "BEFORE_SUBMIT" in steps:
            code = "RESULT_UNKNOWN"
        result.update(status="failed" if code == "STALE_SNAPSHOT" else "manual_required",
                      checked=0, differences=[], error_code=code, last_success_step=steps[-1] if steps else "")
    finally:
        done.set()
        thread.join()
    result["finished_at"] = now()
    pending = dict(path=root+"finish/", body=dict(generation=job["generation"], result=result))
    persist(pending)
    if post(pending["path"], **pending["body"]).get("receipt_id"):
        persist(None)
        return result["status"] == "success"


def station_round(key, stop, client):
    from lazada_bindings import read_seller
    from lazada_flash_browser import inspect_copy

    saved = client.KEY.with_suffix(".preview")
    def persist(value):
        if value is None:
            saved.unlink(missing_ok=True)
        else:
            client.save(saved, client.protect(json.dumps(value).encode()))

    def load():
        return json.loads(client.protect(saved.read_bytes(), True)) if saved.exists() else None

    @contextmanager
    def timed(task_id, label):
        started = time.perf_counter()
        status = {}
        outcome = "中断"
        try:
            yield status
            outcome = status.get("outcome", "完成")
        finally:
            ended = time.perf_counter()
            elapsed = (ended - started) * 1000
            lines = [f"任务 {task_id} · {label} · {outcome} · {elapsed:.0f} ms"]
            if "calendar" in status:
                calendar = status["calendar"]
                visibility = "后台" if calendar["hidden"] else "前台"
                lines.append(f"任务 {task_id} · 日历页面 · {visibility}")
                for key, name in (("click", "日期点击送达"), ("after", "日期点击后等待"), ("busy", "日历主线程长任务")):
                    ms = calendar[key]
                    value = "未观测到" if ms is None else f"{ms:.0f} ms"
                    lines.append(f"任务 {task_id} · {name} · {value}")
            if "clock" in status:
                # Round cumulative boundaries so these stages sum to the wall time exactly.
                previous = 0
                tail = "SKU 采样收尾" if label == "SKU 加载" else "开始时间收尾"
                for stage, stamp in (*status["clock"].items(), (tail, ended)):
                    current = round((stamp - started) * 1000)
                    lines.append(f"任务 {task_id} · {stage} · {current - previous} ms")
                    previous = current
                if status.get("start_state"):
                    lines.append(f"任务 {task_id} · 开始时间控件 · {status['start_state']}")
                if status.get("failure"):
                    lines.append(f"任务 {task_id} · {status['failure']}")
                if status.get("replaced"):
                    lines.append(f"任务 {task_id} · SKU 原控件已移除")
                if status.get("duplicate"):
                    lines.append(f"任务 {task_id} · SKU 控件重复")
            for part in ("请求前及间隙", "接口请求活跃", "响应后页面渲染", "未观测到接口的页面等待", "SKU 控件等待",
                         "主线程长任务重叠", "SKU 首次可见后等待", "SKU 首次可见后长任务", "开始时间主线程长任务"):
                ms = status.get("segments", {}).get(part)
                if isinstance(ms, (int, float)):
                    lines.append(f"任务 {task_id} · {part} · {outcome} · {ms:.0f} ms")
            for line in lines:
                client.NOTICE.put(("log", line))
            path = client.KEY.with_name("preview-timing.log")
            try:
                if path.exists() and path.stat().st_size >= 512 * 1024:
                    path.replace(path.with_suffix(".log.1"))
                with path.open("a", encoding="utf-8") as log:
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S ")
                    log.writelines(stamp + line + "\n" for line in lines)
            except OSError:
                pass

    def post(path, **data):
        if path.endswith("events/"):
            event = data["event"]
            with timed(event["task_id"], "步骤回传 " + event["step_code"]) as status:
                reply = send(path, **data)
                if not reply.get("proceed") or reply.get("ack") != event["seq"]:
                    status["outcome"] = "未确认"
                return reply
        if path.endswith("finish/"):
            with timed(data["result"]["task_id"], "结果回传") as status:
                reply = send(path, **data)
                status["outcome"] = "已签收" if reply.get("receipt_id") else "未确认"
                return reply
        return send(path, **data)

    def send(path, **data):
        response = requests.post(client.V2+path, headers={"Authorization":"RPA2 "+key},
                                 json=dict(protocol_version=2, **data),
                                 timeout=(5,30 if path.endswith(("events/", "finish/")) else 12),
                                 allow_redirects=False)
        if response.status_code in (401,403):
            raise client.Disabled
        if path.endswith(("events/", "finish/")) and response.status_code in (400,409):
            if response.json().get("code") in ("INVALID_PAYLOAD", "LEASE_LOST", "RESULT_CONFLICT",
                                                "DUPLICATE_CONFLICT", "DEADLINE_EXCEEDED", "SCOPE_CHANGED"):
                raise Rejected()
        if response.status_code in (408,429,500,502,503,504):
            raise requests.ConnectionError()
        response.raise_for_status()
        body = response.json()
        if not body.get("success"):
            raise ValueError
        if path == "heartbeat/" and body["data"].get("protocol_version") == 2:
            client.NOTICE.put(("beat", time.strftime("%H:%M:%S")))
        return body["data"]

    def verified_page(job, step):
        page = shop.page(job["request"]["store_id"], job["environment_ref"], job["seller_ref"])
        step("OPEN_ENV")
        try:
            seller = read_seller(page)
        except Exception:
            raise ValueError("LOGIN_REQUIRED") from None
        if seller != job["seller_ref"]:
            raise ValueError("SCOPE_CHANGED")
        step("VERIFY_SELLER")
        return page

    def execute_live(job, step, query):
        from live_v2 import create_activity
        page = verified_page(job, step)
        return create_activity(page, job, step, query)

    def inspect(job, step):
        page = verified_page(job, step)
        return inspect_copy(page, job["request"]["snapshot"], step,
                            timer=lambda label: timed(job["task_id"], label))

    def discover(binding):
        shop.close()
        page = shop.page(binding.get("store_id"), binding["environment_ref"], None)
        post("discovery/", **binding, seller_ref=read_seller(page))

    with client.sync_playwright() as pw, client.ShopWindow(pw) as shop:
        try:
            extra = {}
            if os.getenv("DFCY_STATION_LAZADA_LIVE") == "1":
                extra["execute_live"] = execute_live
            while not stop.is_set() and run(post, stop, load, persist, inspect, discover, **extra):
                pass
        except Rejected:
            saved.rename(saved.with_suffix(f".{uuid.uuid4().hex}.rejected"))
            client.NOTICE.put(("log", "服务端拒绝回传，已保留加密记录，需人工核对。"))
        except TRANSIENT:
            if not saved.exists():
                raise
            client.NOTICE.put(("log", "回传暂未确认，已保留记录，下一轮先更新心跳再补传。"))
