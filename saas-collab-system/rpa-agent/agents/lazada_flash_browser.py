"""Zhanfu Seller Center adapter. All marketplace writes go through the PH UI."""
import re
from contextlib import nullcontext, suppress
from datetime import datetime
from decimal import Decimal
from time import perf_counter, sleep
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout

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


def _sku_probe(page):
    # Retain timestamps only. Requests can overlap and may include unrelated page traffic.
    return page.evaluate_handle(r"""() => {
        const s = {start: performance.now(), text: null};
        s.ready = new Promise(resolve => { s.resolve = resolve; });
        s.requests = [];
        s.blocks = [];
        if (PerformanceObserver.supportedEntryTypes.includes('longtask')) {
            s.longTasks = new PerformanceObserver(list => s.blocks.push(...list.getEntries()));
            s.longTasks.observe({type:'longtask'});
        }
        const collect = entries => {
            for (const r of entries) {
                if (r.initiatorType === 'fetch' || r.initiatorType === 'xmlhttprequest')
                    s.requests.push({startTime:r.startTime, responseEnd:r.responseEnd});
            }
        };
        s.network = new PerformanceObserver(list => collect(list.getEntries()));
        s.network.observe({type:'resource'});
        s.cleanup = () => {
            s.observer.disconnect();
            cancelAnimationFrame(s.frame);
            if (s.longTasks) {
                s.blocks.push(...s.longTasks.takeRecords());
                s.longTasks.disconnect();
            }
            clearInterval(s.fallback);
            collect(s.network.takeRecords());
            s.network.disconnect();
        };
        const check = () => {
            s.frame = 0;
            for (const el of document.querySelectorAll('button')) {
                if (!/选择SKU\s*\([1-9]\d*\)/.test(el.textContent)) continue;
                if (s.text === null) {
                    s.text = performance.now();
                    s.initial = el;
                }
                if (el.getClientRects().length && getComputedStyle(el).visibility === 'visible') {
                    if (!s.first) {
                        s.first = el;
                        s.signalled = performance.now();
                        s.observer.disconnect();
                        clearInterval(s.fallback);
                        s.resolve(true);
                    }
                    return;
                }
            }
        };
        s.observer = new MutationObserver(() => {
            if (!s.frame && !s.first) s.frame = requestAnimationFrame(check);
        });
        s.observer.observe(document.documentElement, {childList:true, subtree:true, characterData:true,
            attributes:true, attributeFilter:['hidden','class','style']});
        // Stylesheets can change visibility without any DOM mutation.
        s.fallback = setInterval(() => { if (!s.first) check(); }, 250);
        check();
        return s;
    }""")


def wait_preview_sku(page, status):
    stats = status if isinstance(status, dict) else {}
    clock = stats["clock"] = {}
    start = perf_counter()
    state = None
    stage = "SKU 采样初始化"
    try:
        state = _sku_probe(page)
        clock[stage] = perf_counter()
        stage = "SKU 页面就绪"
        page.wait_for_function("s => s.ready", arg=state)
        clock[stage] = perf_counter()
        stage = "SKU 定位与唯一性"
        # Re-query in the page after the first render. Avoid scanning the large
        # SKU table via Playwright XPath and recheck ownership after remounts.
        page.wait_for_function(r"""s => {
            s.buttons = () => [...document.querySelectorAll('button')].filter(el =>
                /选择SKU\s*\([1-9]\d*\)/.test(el.textContent));
            return s.buttons().length === 1;
        }""", arg=state, polling=100)
        clock[stage] = perf_counter()
        stage = "SKU 可见性复核"
        page.wait_for_function("""s => {
            const nodes = s.buttons();
            if (nodes.length !== 1 || !nodes[0].isConnected) return false;
            const el = nodes[0], rect = el.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0 && getComputedStyle(el).visibility === 'visible';
        }""", arg=state, polling=100)
    except BrowserTimeout:
        stats["failure"] = stage + "超时"
        raise
    except BrowserError:
        stats["failure"] = stage + "异常"
        raise
    finally:
        clock[stage] = perf_counter()
        if state is not None:
            _collect_sku_probe(state, stats)


def _collect_sku_probe(state, status):
    # A diagnostic read must not mask a failed selector or break a valid preview.
    with suppress(BrowserError):
        parts = state.evaluate(r"""s => {
            s.cleanup();
            const ready = performance.now();
            const textAt = s.text ?? ready;
            const requests = s.requests.filter(r => r.responseEnd > s.start && r.responseEnd <= textAt);
            let cursor = s.start, active = 0;
            for (const r of requests.sort((a,b) => a.startTime - b.startTime)) {
                active += Math.max(0, r.responseEnd - Math.max(cursor, r.startTime));
                cursor = Math.max(cursor, r.responseEnd);
            }
            const parts = s.text === null ? {} : {'SKU 控件等待': ready - textAt};
            if (s.signalled) parts['SKU 首次可见后等待'] = ready - s.signalled;
            if (requests.length) {
                parts['接口请求活跃'] = active;
                parts['请求前及间隙'] = cursor - s.start - active;
                parts['响应后页面渲染'] = textAt - cursor;
            } else {
                parts['未观测到接口的页面等待'] = textAt - s.start;
            }
            if (s.longTasks)
                parts['主线程长任务重叠'] = s.blocks.reduce((ms, e) =>
                    ms + Math.max(0, Math.min(ready, e.startTime + e.duration) - Math.max(s.start,e.startTime)), 0);
            if (s.longTasks && s.signalled)
                parts['SKU 首次可见后长任务'] = s.blocks.reduce((ms, e) =>
                    ms + Math.max(0, Math.min(ready, e.startTime + e.duration) - Math.max(s.signalled,e.startTime)), 0);
            const buttons = [...document.querySelectorAll('button')].filter(el =>
                /选择SKU\s*\([1-9]\d*\)/.test(el.textContent));
            return {parts, replaced: !!s.initial && !s.initial.isConnected, duplicate: buttons.length > 1};
        }""")
        if isinstance(status, dict) and isinstance(parts, dict):
            status["segments"] = parts["parts"]
            status["replaced"] = parts["replaced"]
            status["duplicate"] = parts["duplicate"]
    with suppress(BrowserError):
        state.dispose()


# Re-read the controls after each render. An empty value can be a text-only
# layout, while a missing, hidden or ambiguous field must never pass.
_PREVIEW_FIELDS = r"""
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
    const dates = document.querySelectorAll('input[placeholder="选择日期"]');
    const box = dates.length === 1 && dates[0].closest('.next-date-picker')?.parentElement;
    const controls = box && box.querySelectorAll('.next-select-values');
    const field = name => {
        // Next Select clears the search placeholder on selection. Its direct
        // em child, scoped to the date row, holds the committed display value.
        if (name !== '选择日期' && controls?.length) {
            if (controls.length !== 2 || !visible(dates[0])) return null;
            const control = controls[name === '开始时间' ? 0 : 1];
            const inputs = control.querySelectorAll('.next-select-trigger-search input');
            const labels = control.querySelectorAll(':scope > em');
            if (!visible(control) || inputs.length !== 1 || labels.length !== 1 || !visible(labels[0]))
                return null;
            const input = inputs[0], label = labels[0].innerText.trim();
            if ((input.placeholder && input.placeholder !== name) || input.value.trim() ||
                input.getAttribute('aria-expanded') === 'true' || !label) return null;
            return label;
        }
        const nodes = document.querySelectorAll('input[placeholder="' + name + '"]');
        return nodes.length === 1 && visible(nodes[0]) ? nodes[0].value.trim() : null;
    };
    const startState = () => {
        const value = field('开始时间');
        if (value === null) return '控件不可读';
        const input = document.querySelector('input[placeholder="开始时间"]');
        if (input?.getAttribute('aria-expanded') === 'true' ||
            [...document.querySelectorAll('.time_popup_item')].some(el =>
                el.getClientRects().length && getComputedStyle(el).visibility === 'visible' &&
                /\d[:：]\d/.test(el.textContent))) return '弹层未关闭';
        if (!value) {
            // Legacy text layout. Never accept a time elsewhere in the SKU table.
            const label = input.nextElementSibling;
            if (!label || !label.getClientRects().length || getComputedStyle(label).visibility !== 'visible'
                || label.matches('.time_popup_item,[role=option]') || label.innerText?.trim() !== time)
                return '空值';
            return '文本 ' + time;
        }
        const m = /^(\d{1,2}):(\d{2})(?::00)?(?:\s*(AM|PM))?$/i.exec(value.replace(/：/g, ':'));
        if (!m || +m[2] > 59 || (m[3] ? +m[1] < 1 || +m[1] > 12 : +m[1] > 23))
            return '格式不符';
        const h = m[3] ? +m[1] % 12 + (m[3].toUpperCase() === 'PM' ? 12 : 0) : +m[1];
        return (m[3] ? '十二小时制 ' : '二十四小时制 ') + String(h).padStart(2,'0') + ':' + m[2];
    };
"""


def select_preview_start(page, time, status):
    stats = status if isinstance(status, dict) else {}
    clock = stats["clock"] = {}
    stage = "开始时间采样初始化"
    probe = None
    try:
        probe = page.evaluate_handle("""() => {
            if (!PerformanceObserver.supportedEntryTypes.includes('longtask')) return null;
            const s = {ms:0};
            s.observer = new PerformanceObserver(list => {
                for (const entry of list.getEntries()) s.ms += entry.duration;
            });
            s.observer.observe({type:'longtask'});
            return s;
        }""")
        clock[stage] = perf_counter()
        stage = "打开开始时间"
        page.locator('xpath=//input[@placeholder="开始时间"]').click(no_wait_after=True)
        clock[stage] = perf_counter()
        stage = "定位开始时间选项"
        # The popup may be mounted asynchronously. Prefer its exact visible option.
        pattern = re.compile(r"^\s*" + re.escape(time) + r"\s*$")
        option = page.locator(".time_popup_item:visible").filter(has_text=pattern)
        try:
            option.wait_for(state="visible", timeout=1500)
        except BrowserTimeout:
            # Older layouts render bare text. Do not fall back for a time menu.
            if not page.locator(".time_popup_item").filter(has_text=re.compile(r"\d\d?:\d\d")).count():
                option = page.get_by_text(time, exact=True)
            option.wait_for(state="visible", timeout=18500)
        clock[stage] = perf_counter()
        stage = "点击开始时间"
        # Keep native actionability checks and a separate budget for the single click.
        option.click(no_wait_after=True, timeout=20000)
        clock[stage] = perf_counter()
        stage = "开始时间回显"
        # Some forms render selected time as text. The full slot is checked after duration.
        confirmed = page.wait_for_function("time => {" + _PREVIEW_FIELDS + """
            const state = startState();
            return state.endsWith(' ' + time) && state;
        }""", arg=time, polling=100, timeout=15000)
        stats["start_state"] = confirmed.json_value()
        confirmed.dispose()
    except BrowserTimeout as exc:
        stats["failure"] = stage + "超时"
        if stage == "开始时间回显":
            with suppress(BrowserError):
                stats["start_state"] = page.evaluate("time => {" + _PREVIEW_FIELDS + "return startState()}", time)
            raise ValueError("PAGE_CHANGED") from exc
        raise
    except BrowserError:
        stats["failure"] = stage + "异常"
        raise
    finally:
        clock[stage] = perf_counter()
        if probe is not None:
            with suppress(BrowserError):
                ms = probe.evaluate("""s => {
                    if (!s) return null;
                    for (const entry of s.observer.takeRecords()) s.ms += entry.duration;
                    s.observer.disconnect();
                    return s.ms;
                }""")
                stats["segments"] = {"开始时间主线程长任务": ms}
            with suppress(BrowserError):
                probe.dispose()


def click_preview_six(page, timer):
    # A moving popup can stay actionable without ever settling for two frames.
    # Poll without side effects, then recheck the same node and hit point once.
    check = r"""
        const options = [...document.querySelectorAll('.time_popup_item')].filter(el =>
            el.textContent.trim() === '6' && el.getClientRects().length &&
            getComputedStyle(el).visibility === 'visible');
        if (options.length !== 1) return false;
        const el = options[0];
        if (el.closest('[disabled],[aria-disabled=true],[inert],a,button,input,[role=link]') ||
            getComputedStyle(el).pointerEvents === 'none') return false;
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
        if (!hit || !el.contains(hit)) return false;
    """
    with timer("定位六小时选项"):
        option = page.locator(".time_popup_item:visible").filter(has_text=re.compile(r"^\s*6\s*$"))
        option.wait_for(state="visible", timeout=20000)
        option.evaluate("el => el.scrollIntoView({block:'nearest',inline:'nearest'})")
    with timer("点击六小时选项"):
        target = page.wait_for_function("() => {" + check + "return el;}", polling=100, timeout=20000)
        try:
            if not target.evaluate("node => {" + check + """
                if (node !== el) return false;
                el.click();
                return true;
            }"""):
                raise ValueError("PAGE_CHANGED")
        finally:
            with suppress(BrowserError):
                target.dispose()


def select_preview_date(page, date, timer):
    field = page.locator('input[placeholder="选择日期"]')
    # Distinguish browser input latency from rendering without storing page content.
    probe = page.evaluate_handle("""() => {
        const s = {start:performance.now(), hidden:document.hidden, busy:0};
        s.click = e => {
            if (e.target.matches('input[placeholder="选择日期"]')) s.at = performance.now();
        };
        document.addEventListener('click', s.click, true);
        if (PerformanceObserver.supportedEntryTypes.includes('longtask')) {
            s.observer = new PerformanceObserver(list => {
                for (const e of list.getEntries()) s.busy += e.duration;
            });
            s.observer.observe({type:'longtask'});
        }
        return s;
    }""")
    try:
        with timer("打开日期控件"):
            field.click(timeout=20000)
        with timer("日历渲染"):
            page.wait_for_function(
                r"""() => Array.prototype.some.call(document.querySelectorAll('[title^="20"]'), el =>
                    /^\d{4}-\d{2}-\d{2}$/.test(el.title) && el.getClientRects().length &&
                    getComputedStyle(el).visibility === 'visible')""",
                polling=100, timeout=15000,
            )
    finally:
        with timer("日历采样收尾") as stats, suppress(BrowserError):
            metrics = probe.evaluate("""s => {
                document.removeEventListener('click', s.click, true);
                for (const e of s.observer?.takeRecords() || []) s.busy += e.duration;
                s.observer?.disconnect();
                return {hidden:s.hidden || document.hidden, busy:s.observer ? s.busy : null,
                    click:s.at == null ? null : s.at-s.start,
                    after:s.at == null ? null : performance.now()-s.at};
            }""")
            if isinstance(stats, dict):
                stats["calendar"] = metrics
            probe.dispose()
    with timer("定位目标日期"):
        day = page.locator('[title="' + date + '"]:visible')
        day.wait_for(timeout=15000)
    with timer("点击目标日期"):
        if day.evaluate("""el => !!el.closest('[disabled], [aria-disabled="true"], .ant-picker-cell-disabled')"""):
            raise ValueError("STALE_SNAPSHOT")
        day.click(timeout=20000)
    with timer("确认选中日期"):
        try:
            # The date input can be remounted while the SKU table renders. Never click twice.
            page.wait_for_function(
                """date => {
                    const inputs = document.querySelectorAll('input[placeholder="选择日期"]');
                    if (inputs.length !== 1 || inputs[0].value !== date) return false;
                    const field = inputs[0];
                    return field.getClientRects().length > 0 && getComputedStyle(field).visibility === 'visible';
                }""",
                arg=date, polling=100, timeout=15000,
            )
        except BrowserTimeout as exc:
            raise ValueError("PAGE_CHANGED") from exc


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
        from lazada_bindings import ensure_login
        search = p.get_by_placeholder("营销ID", exact=True)
        english = p.get_by_placeholder("Promotion Id", exact=True)
        ensure_login(p, BASE + "list", search.or_(english))
        if not re.fullmatch("[0-9]{1,24}", key):
            raise ValueError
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

    def prepare(self, target, slot, rows, *, inspect_step=None, timer=nullcontext):
        p = self.page
        row = self.row(target or self.plan["source"])
        if row.locator("td").nth(2).inner_text().strip() != ("未开始" if target else "已过期"):
            raise ValueError
        if inspect_step:
            if target or self.call:
                raise ValueError("STALE_SNAPSHOT")
            inspect_step("LOCATE_SOURCE")
            with timer("标签页前置"):
                p.bring_to_front()
        with timer("复制来源活动"):
            row.get_by_text("编辑" if target else "复制", exact=True).click(no_wait_after=bool(inspect_step))
        with timer("页面跳转"):
            p.wait_for_url(BASE + "create**", wait_until="domcontentloaded" if inspect_step else "load")
        with timer("SKU 加载") as timing:
            if inspect_step:
                wait_preview_sku(p, timing)
            else:
                p.locator("button").filter(has_text=re.compile(r"选择SKU\s*\([1-9]\d*\)")).wait_for()
        if not target:
            if inspect_step:
                select_preview_date(p, slot["start"][:10], timer)
            else:
                p.get_by_placeholder("选择日期").click()
                p.locator('[title="' + slot["start"][:10] + '"]:visible').click()
            with timer("选择开始时间") as timing:
                if inspect_step:
                    select_preview_start(p, slot["start"][11:16], timing)
                else:
                    p.get_by_placeholder("开始时间").click()
                    p.get_by_text(slot["start"][11:16], exact=True).click()
            with timer("选择时长"):
                hours = p.get_by_placeholder("选择小时")
                six = p.locator(".time_popup_item:visible").filter(has_text=re.compile("^6$"))
                if inspect_step:
                    with timer("打开时长控件"):
                        hours.click(timeout=20000)
                    click_preview_six(p, timer)
                else:
                    hours.click()
                    six.click()
        if inspect_step:
            start, end = map(datetime.fromisoformat, (slot["start"], slot["end"]))
            verify_slot(p, start, end, timer)
            inspect_step("CHECK_SLOT")
            wanted = {(r["item_id"], r["seller_sku"]) for r in rows}
            with timer("读取 SKU 明细"):
                return [r for r in read_rows(p.locator("body")) if tuple(r[:2]) in wanted]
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


def inspect_copy(page, snapshot, step, *, timer=nullcontext):
    from datetime import timedelta, timezone
    slot = snapshot["slot"]
    if slot["action"] != "ready" or slot["activity_ids"]:
        raise ValueError("STALE_SNAPSHOT")
    start = datetime.fromisoformat(slot["start"].replace("Z", "+00:00"))
    start = start.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
    local = dict(slot, start=start.isoformat(), end=(start+timedelta(hours=6)).isoformat())
    return Seller(page, snapshot, None).prepare(None, local, snapshot["rows"], inspect_step=step, timer=timer)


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


def verify_slot(p, start, end, timer=nullcontext):
    # Selected options may disappear from innerText when the popup closes.
    try:
        with timer("场次校验"):
            p.wait_for_function(
                """([url, date, time, end]) => {""" + _PREVIEW_FIELDS + r"""
                    if (location.href.split('?')[0] !== url || field('选择日期') !== date) return false;
                    const start = field('开始时间'), hours = field('选择小时');
                    if (start === null || hours === null) return false;
                    if (!startState().endsWith(' ' + time)) return false;
                    if ((start || hours) && hours !== '6') return false;
                    const text = (controls?.length ? box : document.body).innerText.replace(/(\d{4}-\d{2})月-/g, '$1-').replace(/\s+/g, ' ');
                    const parts = text.split(/结束时间[:：] */);
                    if (parts.length !== 2 || parts[1].split(' ', 2).join(' ') !== end) return false;
                    if (hours) return true;
                    return (' ' + parts[0].trimEnd()).endsWith(' ' + time + ' 6');
                }""",
                arg=[BASE + "create", start.strftime("%Y-%m-%d"), start.strftime("%H:%M"), str(end)],
                polling=150, timeout=15000,
            )
    except BrowserTimeout as exc:
        raise ValueError("PAGE_CHANGED") from exc
