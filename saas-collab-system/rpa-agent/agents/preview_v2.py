"""Preview-only runner. The persisted envelope is retried before any new browser work."""
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal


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


def run(post, stop, load, persist, inspect, discover=None):
    pending = load()
    if pending:
        receipt = post(pending["path"], **pending["body"])
        if receipt.get("receipt_id"):
            persist(None)
        return
    hello = dict(client_version="2.0.0", capabilities=["lazada_flash_preview"])
    health = post("heartbeat/", **hello)
    if discover and health.get("pending") and not stop.is_set():
        discover(health["pending"][0])
        return
    if stop.is_set():
        return
    job = post("tasks/claim/", request_id=uuid.uuid4().hex)["task"]
    if not job:
        return
    if job["action"] != "lazada_flash_preview":
        raise ValueError("UNSUPPORTED_VERSION")
    request = job["request"]
    total = len(request["snapshot"]["rows"])
    root = "attempts/"+job["attempt_id"]+"/"
    done = threading.Event()
    lost = threading.Event()
    steps = []

    def renew():
        while not done.wait(20):
            try:
                if not post(root+"heartbeat/", generation=job["generation"])["proceed"]:
                    lost.set()
                    return
                post("heartbeat/", **hello)
            except Exception:
                lost.set()
                return

    def step(code):
        if stop.is_set() or lost.is_set():
            raise InterruptedError()
        event = dict(task_id=job["task_id"], attempt_no=job["attempt_no"], step_code=code,
                     seq=len(steps)+1, status="success", occurred_at=now(), total=total,
                     checked=total if code in ("CHECK_STOCK","REPORT") else 0)
        reply = post(root+"events/", generation=job["generation"], event=event)
        if not reply["proceed"] or reply["ack"] != event["seq"]:
            raise InterruptedError()
        steps.append(code)

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    result = dict(schema_version=1, task_id=job["task_id"], business_id=request["business_id"],
                  snapshot_version=request["snapshot_version"], attempt_no=job["attempt_no"], total=total)
    try:
        step("CLAIM")
        actual = inspect(job, step)
        differences = compare(request["snapshot"]["rows"], actual)
        step("CHECK_ITEMS")
        step("CHECK_STOCK")
        step("REPORT")
        result.update(status="success", checked=total, differences=differences)
    except InterruptedError:
        return
    except Exception as exc:
        code = str(exc) if str(exc) in ("LOGIN_REQUIRED","SCOPE_CHANGED","STALE_SNAPSHOT") else "PAGE_CHANGED"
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
