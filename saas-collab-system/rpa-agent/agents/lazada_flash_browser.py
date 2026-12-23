"""Zhanfu Seller Center adapter. All marketplace writes go through the PH UI."""
import re
from datetime import datetime
from decimal import Decimal
from time import sleep
from urllib.parse import urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout

from lazada_flash_execution import contents, execute

BASE = "https://sellercenter.lazada.com.ph/apps/promotion/storeFlashSale/"
READ_ROWS = r"""root => {
  let item;
  const rows = [];
  for (const tr of root.querySelectorAll('tr')) {
    const text = tr.innerText;
    if (!text.includes('Seller SKU:')) {
      const match = text.match(/ID:\s*(\d+)/);
      if (match) item = match[1];
      continue;
    }
    const input = tr.querySelectorAll('input');
    const dialog = root.getAttribute('role') === 'dialog';
    rows.push([item, tr.cells[1].innerText.split('\n')[0].split('Seller SKU:')[1].trim(),
      tr.cells[dialog ? 3 : 2].innerText.replace(/[₱,]/g,'').trim(),
      tr.cells[dialog ? 4 : 5].innerText.replace(/,/g,'').trim(),
      input[0].checked, dialog ? '' : input[1].value.replace(/,/g,''),
      dialog ? '' : input[3].value]);
  }
  return rows;
}"""


def read_rows(root):
    rows = root.evaluate(READ_ROWS)
    if not rows or any(not r[0] or not r[1] for r in rows) or len({tuple(r[:2]) for r in rows}) != len(rows):
        raise ValueError("unrecognized SKU table")
    return rows


def button(root, name):
    return root.get_by_role("button", name=name, exact=True)


class Seller:
    def __init__(self, page, plan, call):
        self.page, self.plan, self.call = page, plan, call
        self.target = next(iter(plan["slot"]["activity_ids"]), None)
        self.activated = self.submitted = False
        page.set_default_timeout(20000)

    def current_slot(self):
        return self.call("guard", activated=self.activated)

    def row(self, key):
        p = self.page
        p.goto(BASE + "list", wait_until="domcontentloaded")
        if p.url.split("?")[0] == "https://sellercenter.lazada.com.ph/apps/seller/login":
            password = p.locator('input[type=password]:visible')
            password.wait_for()
            if not password.evaluate("e => !!e.value"):
                raise ValueError("Seller Center login required")
            button(p, "Login").click()
            p.wait_for_url(re.compile("^" + re.escape(BASE + "list") + r"(?:\?|$)"))
        if p.url.split("?")[0] != BASE + "list" or not re.fullmatch("[0-9]{1,24}", key):
            raise ValueError
        search = p.get_by_placeholder("营销ID", exact=True)
        english = p.get_by_placeholder("Promotion Id", exact=True)
        search.or_(english).first.wait_for()
        if english.is_visible():
            p.get_by_text("English", exact=True).click()
            p.get_by_text("简体中文", exact=True).click()
        search.fill(key)
        search.press("Enter")
        row = p.get_by_role("row").filter(has_text=re.compile(r"ID:\s*" + key + r"(?!\d)"))
        row.wait_for()
        return row

    def lifecycle(self, key, action, before, after):
        row = self.row(key)
        state = row.locator("td").nth(2)
        if state.inner_text().strip() == after and action == "暂停":
            return
        if state.inner_text().strip() != before:
            raise ValueError
        row.get_by_text(action, exact=True).click()
        modal = self.page.get_by_role("dialog").filter(has_text=re.compile("确定要" + action + "该活动"))
        button(modal, "确定").click()
        row.get_by_text(after, exact=True).wait_for()

    def activate(self, key):
        self.lifecycle(key, "激活", "暂停", "未开始")
        self.activated = True

    def pause(self, key):
        self.submitted = False
        self.lifecycle(key, "暂停", "未开始", "暂停")

    def detail(self, key):
        for attempt in range(5):
            if attempt:
                sleep(2)
            detail = self.call("detail", id=key)
            if not self.submitted or contents(detail["sku_model_list"]) == contents(self.plan["rows"]):
                break
        return detail

    def absent_from_active_lists(self, key):
        return not any(r["id"] == key and r["status"] in ("NOT_START", "ONGOING")
                       for r in self.call("lookup")["hits"])

    def identify_created(self):
        for attempt in range(5):
            if attempt:
                sleep(2)
            hits = self.call("lookup")["hits"]
            if len(hits) == 1 and hits[0]["status"] == "NOT_START":
                key = hits[0]["id"]
                if contents(self.call("detail", id=key)["sku_model_list"]) == contents(self.plan["rows"]):
                    self.target = key
                    return key
        return None

    def select(self, wanted):
        p = self.page
        body = p.locator("body")
        current = read_rows(body)
        extras = [i for i, r in enumerate(current) if tuple(r[:2]) not in wanted]
        if extras:
            rows = p.locator("tr").filter(has_text="Seller SKU:")
            for i, r in enumerate(current):
                if r[4] != (i in extras):
                    rows.nth(i).locator('input[type="checkbox"]').set_checked(i in extras, force=True)
            p.locator("button").filter(has_text="删除").first.click()
            modal = p.get_by_role("dialog").filter(has_text=re.compile(r"删除这\s*" + str(len(extras)) + r"\s*个商品"))
            button(modal, "确认").click()
            modal.wait_for(state="hidden")
        if set(wanted) - {tuple(r[:2]) for r in current}:
            p.locator("button").filter(has_text="选择SKU").click()
            dlg = p.get_by_role("dialog")
            seen = set()
            while True:
                table = dlg.locator("tr").filter(has_text="Seller SKU:")
                table.first.wait_for()
                data = read_rows(dlg)
                first = tuple(data[0][:2])
                if first in seen:
                    raise ValueError
                seen.add(first)
                for i, (item, sku, promo, available, selected, _, _) in enumerate(data):
                    want = wanted.get((item, sku))
                    if want and (Decimal(promo) != Decimal(want["promotion"]) or int(available) < want["sku_quantity"]):
                        raise ValueError
                    if selected != bool(want):
                        table.nth(i).locator('input[type="checkbox"]').set_checked(bool(want), force=True)
                nxt = dlg.locator("button.next-next")
                if not nxt.count() or nxt.is_disabled():
                    break
                previous = table.first.inner_text()
                nxt.click()
                p.wait_for_function("""v => [...document.querySelectorAll('[role=dialog] tr')]
                  .some(r => r.innerText.includes('Seller SKU:') && r.innerText !== v)
                  && [...document.querySelectorAll('[role=dialog] tr')]
                  .find(r => r.innerText.includes('Seller SKU:'))?.innerText !== v""", arg=previous)
            button(dlg, "确定").click()
            dlg.wait_for(state="hidden")
        if {tuple(r[:2]) for r in read_rows(body)} != set(wanted):
            raise ValueError

    def verify(self):
        p, slot = self.page, self.plan["slot"]
        if p.url.split("?")[0] != BASE + "create":
            raise ValueError
        if self.target and not re.search(r"(?<!\d)" + self.target + r"(?!\d)", urlsplit(p.url).query):
            raise ValueError
        start, end = map(datetime.fromisoformat, (slot["start"], slot["end"]))
        if p.locator("input").first.input_value() != start.strftime("%Y-%m-%d"):
            raise ValueError
        text = p.locator("body").inner_text().replace("月", "")
        if not re.search(start.strftime("%H:%M") + r"\s+6\s+结束时间[:：]\s*" + str(end), text):
            raise ValueError
        wanted = {(r["item_id"], r["seller_sku"]): r for r in self.plan["rows"]}
        actual = []
        for item, sku, promo, available, _, price, qty in read_rows(p.locator("body")):
            r = wanted[item, sku]
            if int(available) < r["sku_quantity"] or Decimal(promo) != Decimal(r["promotion"]):
                raise ValueError
            actual.append(dict(r, price=price, sku_quantity=qty))
        if contents(actual) != contents(self.plan["rows"]):
            raise ValueError
        return actual

    def prepare(self, target, slot, rows):
        p = self.page
        row = self.row(target or self.plan["source"])
        if row.locator("td").nth(2).inner_text().strip() != ("未开始" if target else "已过期"):
            raise ValueError
        row.get_by_text("编辑" if target else "复制", exact=True).click()
        p.wait_for_url(BASE + "create**")
        p.locator("button").filter(has_text=re.compile(r"选择SKU\s*\([1-9]\d*\)")).wait_for()
        if not target:
            p.get_by_placeholder("选择日期").click()
            p.locator('[title="' + slot["start"][:10] + '"]:visible').click()
            p.get_by_placeholder("开始时间").click()
            p.get_by_text(slot["start"][11:16], exact=True).click()
            p.get_by_placeholder("选择小时").click()
            p.locator(".time_popup_item:visible").filter(has_text=re.compile("^6$")).click()
        self.select({(r["item_id"], r["seller_sku"]): r for r in rows})
        p.locator('input[type="checkbox"]').first.check(force=True)
        for index, field in ((3, "discount"), (4, "stock")):
            box = p.locator("input").nth(index)
            box.fill(str(self.plan[field]))
            box.press("Tab")
        button(p, "全部应用").click()
        if any("limit" in r for r in rows):
            if target or self.call is not None:
                raise ValueError("manual overrides are preview-only")
            wanted = {(r["item_id"], r["seller_sku"]): r for r in rows}
            table = p.locator("tr").filter(has_text="Seller SKU:")
            for index, current in enumerate(read_rows(p.locator("body"))):
                r = wanted[tuple(current[:2])]
                boxes = table.nth(index).locator("input")
                for col, value in ((1, r["price"]), (3, r["sku_quantity"]), (2, r["limit"])):
                    field = boxes.nth(col)
                    previous = field.input_value().replace(",", "") or "0"
                    if Decimal(previous) != Decimal(str(value)):
                        field.fill(str(value))
                        field.press("Tab")
                if int(boxes.nth(2).input_value() or 0) != r["limit"]:
                    raise ValueError("purchase limit mismatch")
        return self.verify()

    def before_submit(self):
        expected = self.plan["slot"]
        if self.activated:
            expected = dict(expected, action="check")
        if self.current_slot() != expected:
            raise ValueError
        self.verify()

    def submit(self):
        try:
            self.submitted = True
            button(self.page, "提交").click()
        except BrowserTimeout as exc:
            raise TimeoutError from exc


def preview_copy(page, plan):
    """Only fill a new copy in a disposable tab. No task, activation or submit."""
    slot, rows = plan["slot"], plan["rows"]
    if slot["action"] != "ready" or slot["activity_ids"] or not rows:
        raise ValueError("preview requires an empty slot")
    wanted = {(r["item_id"], r["seller_sku"]): r for r in rows}
    if len(wanted) != len(rows):
        raise ValueError("duplicate seller SKU")
    seller = Seller(page, plan, None)
    seller.prepare(None, slot, rows)
    actual = read_rows(page.locator("body"))
    if {tuple(r[:2]) for r in actual} != set(wanted):
        raise ValueError("incomplete preview")
    differences = []
    for item, sku, promo, available, _, price, qty in actual:
        r = wanted[item, sku]
        if (Decimal(promo) != Decimal(r["promotion"]) or Decimal(price) != Decimal(r["price"])
                or int(qty) != r["sku_quantity"] or int(available) < int(qty)):
            raise ValueError("draft changed")
        if int(available) != r["available"]:
            differences.append(dict(sku_id=r["sku_id"], api=r["available"], browser=int(available)))
    return {"verified": len(actual), "stock_differences": differences}


def main():
    import argparse
    import contextlib
    import io
    import os
    import sys
    from pathlib import Path

    import requests
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser()
    parser.add_argument("--helper-dir", type=Path, required=True)
    parser.add_argument("--store-id", type=int, required=True)
    for name in ("store", "shop"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--source")
    parser.add_argument("--start")
    for name in ("discount", "stock", "count"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument("--target")
    parser.add_argument("--confirm-resume", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--submit", action="store_true")
    mode.add_argument("--claim", action="store_true")
    args = parser.parse_args()
    if args.preview and (args.target or args.confirm_resume or args.source or args.start):
        parser.error("预览只领取独立的只读队列")
    if args.submit and not all((args.source, args.start, args.discount, args.stock, args.count)):
        parser.error("直接执行需指定来源、时间、优惠幅度、库存与数量")
    if args.submit and not os.environ.get("SAAS_LAZADA_PREVIEW_TICKET"):
        parser.error("直接执行需提供已核对方案的预览凭证")
    if args.confirm_resume and not args.target:
        parser.error("恢复必须指定目标活动")
    origin = os.environ["SAAS_ORIGIN"].rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or parsed.path:
        raise ValueError
    endpoint = "worker" if args.claim or args.preview else "execution"
    url = origin + f"/api/internal/marketing/flash-sales/lazada/{args.store_id}/{endpoint}/"
    headers = {"Authorization": "Bearer " + os.environ["SAAS_RPA_ACCESS_TOKEN" if args.claim or args.preview else "SAAS_OPERATOR_ACCESS_TOKEN"]}
    task_id = None

    def call(op, **data):
        if args.preview and op not in ("claim_draft", "finish_draft"):
            raise ValueError
        if args.claim or args.preview:
            data.update(shop=args.shop, store=args.store)
        response = requests.post(url, headers=headers, json=dict(data, op=op, task_id=task_id),
                                 timeout=(5, 90), allow_redirects=False)
        if response.status_code != 200 or response.json().get("success") is not True:
            raise ValueError
        return response.json()["data"]

    sys.path.insert(0, str(args.helper_dir.resolve(strict=True)))
    import zhanfu_healthcheck as z
    def open_browser(pw):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            info = z.open_mall_webdriver_by_name(args.shop)
        browser = pw.chromium.connect_over_cdp(
            "http://127.0.0.1:" + str(int(info["WebDriverPort"])), timeout=12000)
        return browser.contexts[0].new_page()

    if args.preview:
        plan = call("claim_draft", poll_schedule=True)
        if plan.get("status") == "empty":
            print("empty")
            return 0
        task_id = plan["task_id"]
        report = {"verified": 0, "stock_differences": []}
        try:
            if plan["store"] != args.store:
                raise ValueError
            with sync_playwright() as pw:
                page = open_browser(pw)
                try:
                    report = preview_copy(page, plan)
                finally:
                    page.close()
        finally:
            differences = len(report["stock_differences"])
            call("finish_draft", verified=report["verified"], differences=differences)
        print("preview", task_id, "checked", report["verified"], "stock differences", differences)
        return 2 if differences else 0

    with sync_playwright() as pw:
        page = open_browser(pw)
        try:
            if args.claim:
                plan = call("claim")
                if plan.get("status") in ("empty", "expired"):
                    print(plan["status"])
                    return 0
                if plan["store"] != args.store:
                    raise ValueError
                args.confirm_resume = plan["slot"]["action"] == "review"
            else:
                action = "review" if args.confirm_resume else "check" if args.target else "ready"
                plan = call("begin", ticket=os.environ["SAAS_LAZADA_PREVIEW_TICKET"],
                            source=args.source, store=args.store, start=args.start, action=action,
                            targets=[args.target] if args.target else [], confirm_resume=args.confirm_resume,
                            count=args.count, discount=args.discount, stock=args.stock)
            task_id = plan["task_id"]
            port = Seller(page, plan, call)
            outcome = "manual_required"
            try:
                outcome = execute(port, plan["slot"], plan["rows"], confirm_resume=args.confirm_resume)
            finally:
                outcome = call("finish", outcome=outcome, id=port.target or "")["outcome"]
                print(task_id, outcome, port.target or "-")
            return 0 if outcome == "verified" else 1
        finally:
            page.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit("执行未确认，请核对 SaaS 任务和店铺活动，勿重复提交。")
