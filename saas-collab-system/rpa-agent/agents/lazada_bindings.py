"""PH discovery. Never submit a promotion or use browser credentials as identity."""
import json
import re
import requests


def environments():
    rows = []
    for page in range(1, 51):
        response = requests.post("http://localhost:45008", json={
            "module": "WebDriverModule", "action": "GetBrowserList",
            "args": json.dumps({"page": page, "limit": 100}),
        }, timeout=15, allow_redirects=False)
        response.raise_for_status()
        batch = response.json()["returnObj"]["data"]["mall_list"]
        if not isinstance(batch, list):
            raise ValueError
        rows.extend(batch)
        if len(batch) < 100:
            return rows
    raise ValueError("Incomplete environment list")


def match(rows, code):
    found = []
    for row in rows:
        if row.get("platform_name", "").lower() != "lazada后台-菲律宾":
            continue
        name = re.sub(r"\s+", "", row["mall_name"]).upper()
        number = re.fullmatch(r"(?:LAZADA|LZ)([1-9]\d*)(?:号店)?PH(?:[(（][^()（）]*[)）])?", name)
        if number and "LZ" + number[1] + "PH" == code.upper():
            found.append(row)
    if not found:
        return "missing", None
    if len(found) != 1 or sum(r["mall_name"] == found[0]["mall_name"] for r in rows) != 1:
        return "duplicate", None
    return "candidate", found[0]


HOME = "https://sellercenter.lazada.com.ph/"
LOGIN = HOME + "apps/seller/login"
REGISTER = HOME + "apps/register/index"


def ensure_login(page, target, ready):
    from urllib.parse import quote
    password = page.locator("input[type=password]:visible")
    if page.url.split("?")[0] == target:
        login_link = page.locator('a[href^="/apps/seller/login"]:visible')
        ready.or_(password).or_(login_link).first.wait_for(state="visible", timeout=15000)
    if page.url.split("?")[0] == REGISTER:
        page.goto(LOGIN + "?login=true&redirect_url=" + quote(target, safe=""),
                  wait_until="domcontentloaded", timeout=20000)
    if page.url.split("?")[0] == LOGIN:
        password.first.wait_for(timeout=10000)
        page.wait_for_function("""() => {
          const fields = document.querySelectorAll('input[type=password]');
          return fields.length === 1 && !!fields[0].value;
        }""", timeout=7000)
        if page.url.split("?")[0] != LOGIN or page.locator('iframe[src*="captcha"]:visible').count():
            raise ValueError("Manual login required")
        page.get_by_role("button", name=re.compile("^(Login|登录)$", re.I)).click(timeout=5000)
        page.wait_for_url(lambda url: url.startswith(HOME) and "/login" not in url, timeout=15000)
        if page.url.split("?")[0] == HOME:
            page.goto(target, wait_until="domcontentloaded", timeout=30000)
    if page.url.split("?")[0] != target:
        raise ValueError("Seller Center login required")


def read_seller(page):
    settings = HOME + "apps/setting/index"
    page.goto(settings, wait_until="domcontentloaded", timeout=30000)
    label = page.get_by_text(re.compile(r"^\s*(?:Seller\s*ID|卖家\s*ID|商家\s*ID)\s*[:：]?\s*\d+\s*$", re.I))
    ensure_login(page, settings, label)
    label.first.wait_for(state="visible", timeout=12000)
    if page.url.split("?")[0] != settings or label.count() != 1:
        raise ValueError
    return re.search(r"\d+", label.inner_text()).group()


def scan_one(rows, store, inspect):
    status, row = match(rows, store["code"])
    if not row:
        return {"state": status}
    try:
        mall = str(row["mall_id"])
        if not mall or row["mall_id"] is None:
            raise ValueError
        seller = inspect(row["mall_name"], mall)
        return dict(state="candidate", shop=row["mall_name"], mall=mall, seller=seller)
    except Exception:
        return {"state": "unverified"}

def preview_one(post, store, identity, page, preview, repeat=False):
    path = str(store["id"]) + "/worker/"
    payload = dict(store=store["code"], shop=identity["shop"], mall=identity["mall"], seller=identity["seller"])
    while True:
        plan = post(path, op="claim_draft", **payload)
        if plan.get("status") == "empty":
            return
        result = {"verified": 0, "stock_differences": []}
        try:
            if plan["store"] != store["code"] or read_seller(page) != identity["seller"]:
                raise ValueError
            result = preview(page, plan)
        finally:
            post(path, op="finish_draft", task_id=plan["task_id"], verified=result["verified"],
                 differences=len(result["stock_differences"]), **payload)
        if not repeat:
            return


def cycle(post, rows, open_page, preview, close_shop=None):
    work = post("discovery/", op="poll")
    for store in work["stores"]:
        pages = []

        def inspect(name, mall):
            page = open_page(name, mall)
            pages.append(page)
            return read_seller(page)

        try:
            result = scan_one(rows, store, inspect)
            reply = post("discovery/", op="report", id=store["id"], revision=work["revision"], **result)
            if store["preview"] and reply["state"] == "verified":
                preview_one(post, store, result, pages[0], preview, repeat=close_shop is not None)
        except Exception:
            print("Station check failed for store", store["id"])
        finally:
            if close_shop:
                close_shop()
                pages.clear()
            for page in pages:
                try:
                    if page.url.split("?")[0] == LOGIN:
                        continue
                    page.close()
                except Exception:
                    pass


def main():
    import argparse
    import contextlib
    import io
    import os
    from pathlib import Path
    import sys
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright
    from lazada_flash_browser import preview_copy

    parser = argparse.ArgumentParser()
    parser.add_argument("--helper-dir", type=Path, required=True)
    parser.add_argument("--watch", action="store_true", help="Poll every minute, previews only")
    args = parser.parse_args()
    sys.path.insert(0, str(args.helper_dir.resolve(strict=True)))
    import zhanfu_healthcheck as z
    origin = os.environ["SAAS_ORIGIN"].rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or parsed.path:
        raise ValueError

    def post(path, **body):
        response = requests.post(origin + "/api/internal/marketing/flash-sales/lazada/" + path,
                                 headers={"Authorization": "Bearer " + os.environ["SAAS_RPA_ACCESS_TOKEN"]},
                                 json=body, timeout=(5, 90), allow_redirects=False)
        if response.status_code != 200 or response.json().get("success") is not True:
            raise ValueError
        return response.json()["data"]

    with sync_playwright() as pw:
        def open_page(name, mall):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                info = z.open_mall_webdriver_by_name(name)
            if str(info["mall_id"]) != mall:
                raise ValueError
            browser = pw.chromium.connect_over_cdp(
                "http://127.0.0.1:" + str(int(info["WebDriverPort"])), timeout=12000)
            return browser.contexts[0].new_page()

        if not args.watch:
            cycle(post, environments(), open_page, preview_copy)
            return
        import time
        while True:
            try:
                cycle(post, environments(), open_page, preview_copy)
            except Exception:
                print("Station unavailable or not configured")
            time.sleep(60)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("站斧检测失败，请核对执行端和授权。")
