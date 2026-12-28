"""Run one read-only Lazada flash sale check on a bound Windows workstation."""
import argparse
import contextlib
import io
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


HOSTS = {"PH": "sellercenter.lazada.com.ph", "MY": "sellercenter.lazada.com.my",
         "SG": "sellercenter.lazada.sg", "TH": "sellercenter.lazada.co.th",
         "VN": "sellercenter.lazada.vn", "ID": "sellercenter.lazada.co.id"}
STATES = {"暂停": "SUSPEND", "未开始": "NOT_START", "进行中": "ONGOING", "已过期": "FINISH"}


def inspect_activity(page, region, activity_id):
    host = HOSTS[region]
    if not re.fullmatch(r"[0-9]{1,24}", activity_id):
        raise ValueError
    page.set_default_timeout(20000)
    page.goto("https://" + host + "/apps/promotion/storeFlashSale/list", wait_until="domcontentloaded")
    if urlsplit(page.url).netloc != host or not page.url.startswith("https://"):
        raise ValueError
    search = page.get_by_placeholder("营销ID", exact=True)
    search.fill(activity_id)
    search.press("Enter")
    row = page.get_by_role("row").filter(has_text=re.compile(r"ID:\s*" + activity_id + r"(?!\d)"))
    row.wait_for()
    status = STATES[row.locator("td").nth(2).inner_text().strip()]
    # Only open the details page. No form fields or lifecycle controls are touched.
    row.get_by_text(re.compile("^(查看|编辑)$")).click()
    page.wait_for_url("https://" + host + "/apps/promotion/storeFlashSale/create**")
    if urlsplit(page.url).netloc != host or not re.search(r"(?<!\d)" + activity_id + r"(?!\d)", page.url):
        raise ValueError
    button = page.locator("button").filter(has_text=re.compile(r"选择SKU\s*\([1-9]\d*\)"))
    button.wait_for()
    count = int(re.search(r"\((\d+)\)", button.inner_text())[1])
    if page.locator("tr").filter(has_text="Seller SKU:").count() != count:
        raise ValueError
    return {"activity_id": activity_id, "status": status, "sku_count": count}


def check_shop(shop, payload):
    import zhanfu_healthcheck as z
    from playwright.sync_api import sync_playwright
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        info = z.open_mall_webdriver_by_name(shop)
    port = int(info["WebDriverPort"])
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=12000)
        page = browser.contexts[0].new_page()
        try:
            return inspect_activity(page, payload["region"], payload["activity_id"])
        finally:
            page.close()


def run_one(post, code, shop, inspect=check_shop):
    queue = "lazada-flash-check:" + code
    task = post("claim/", {"queue_key": queue})
    if task.get("status") == "empty":
        return "empty"
    if task.get("task_type") != "lazada_flash_check" or type(task.get("task_id")) is not int:
        raise ValueError
    prefix = str(task["task_id"]) + "/"
    if post(prefix + "heartbeat/", {}).get("continue_running") is not True:
        return "stopped"
    try:
        data = task["payload"]
        if data["queue_key"] != queue or data["account_alias"] != code or data["platform"] != "lazada":
            raise ValueError
        result = inspect(shop, data)
    except Exception:
        post(prefix + "fail/", {"error_code": "CHECK_FAILED", "message": "请核对店铺绑定、登录状态和活动详情。"})
        return "failed"
    post(prefix + "complete/", {"result": result})
    return "reported"


def main():
    import requests
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", required=True)
    parser.add_argument("--shop", required=True)
    parser.add_argument("--helper-dir", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.helper_dir.resolve(strict=True)))
    origin = os.environ["SAAS_ORIGIN"].rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or parsed.path:
        raise ValueError
    headers = {"Authorization": "Bearer " + os.environ["SAAS_RPA_ACCESS_TOKEN"]}

    def post(path, data):
        response = requests.post(origin + "/api/rpa/tasks/" + path, json=data, headers=headers,
                                 timeout=(5, 20), allow_redirects=False)
        response.raise_for_status()
        if response.status_code != 200 or response.json().get("success") is not True:
            raise ValueError
        return response.json()["data"]

    result = run_one(post, args.store, args.shop)
    print(result)
    return 0 if result in ("empty", "reported") else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit("站斧核对未完成，请在 SaaS 中检查任务状态。")
