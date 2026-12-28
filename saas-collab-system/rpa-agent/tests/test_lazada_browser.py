import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
from lazada_flash_browser import BASE, Seller, execute, preview_copy


@pytest.mark.parametrize("edit", [True, False])
def test_seller_form(edit):
    slot = dict(start="2030-12-24 12:00:00", end="2030-12-24 18:00:00",
                activity_ids=["9"] if edit else [], action="check" if edit else "ready")
    rows = [dict(item_id="1", sku_id=str(i), seller_sku=f"S{i}", promotion="10.10",
                 price="9.60", sku_quantity=5) for i in range(292)]
    plan = dict(slot=slot, source="8", rows=rows, discount=5, stock=5)
    listing = f"""<input placeholder="营销ID"><table><tr><td>ID: {9 if edit else 8}</td>
    <td><button onclick="location.href='create?id={9 if edit else 8}'">{'编辑' if edit else '复制'}</button></td>
    <td>{'未开始' if edit else '已过期'}</td></tr></table>"""
    form = """<input placeholder="选择日期" value="2030-12-24"><button title="2030-12-24">24</button>
    <input placeholder="开始时间"><div>12:00</div><input placeholder="选择小时">
    <div class="time_popup_item">6</div><div>结束时间: 2030-12月-24 18:00:00</div>
    <input id="discount"><input id="stock"><input type="checkbox">
    <button>选择SKU (292)</button><button onclick="applyAll()">全部应用</button>
    <button onclick="window.submits++">提交</button>
    <script>window.submits=0;function applyAll(){
      if(discount.value==='5' && stock.value==='5') {
        for(const e of document.querySelectorAll('.price')) e.value='9.60';
        for(const e of document.querySelectorAll('.qty')) e.value='5';
      }}</script><table><tr><td>ID: 1</td></tr>""" + "".join(
        f"""<tr><td><input type="checkbox"></td><td>Seller SKU: S{i}</td>
        <td>₱10.10</td><td><input class="price"><input></td><td><input class="qty"></td>
        <td>5</td></tr>""" for i in range(292)) + "</table>"

    def call(op, **kwargs):
        if op == "guard":
            return slot
        if op == "lookup":
            return dict(hits=[dict(id="9", status="NOT_START")])
        assert op == "detail" and kwargs["id"] == "9"
        return dict(id="9", status="NOT_START", period_start_time=slot["start"],
                    period_end_time=slot["end"], sku_model_list=rows)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        def route(request):
            assert request.request.url.startswith(BASE)
            request.fulfill(content_type="text/html; charset=utf-8",
                            body=listing if request.request.url.endswith("/list") else form)
        page.route("**/*", route)
        if not edit:
            draft = dict(plan, rows=[dict(r, available=5) for r in rows])
            assert preview_copy(page, draft) == {"verified": 292, "stock_differences": []}
            assert page.evaluate("window.submits") == 0
            draft["rows"][0]["available"] = 6
            assert len(preview_copy(page, draft)["stock_differences"]) == 1
            assert page.evaluate("window.submits") == 0
        else:
            with pytest.raises(ValueError):
                preview_copy(page, plan)
        port = Seller(page, plan, call)
        page.set_default_timeout(2000)
        assert execute(port, slot, rows) == "verified"
        assert page.evaluate("window.submits") == 1
        page.locator(".qty").last.fill("4")
        with pytest.raises(ValueError):
            port.before_submit()
        assert page.evaluate("window.submits") == 1
        browser.close()


def test_resume_and_suspend_on_editor_failure():
    slot = dict(start="2030-12-24 12:00:00", end="2030-12-24 18:00:00",
                activity_ids=["9"], action="review")
    rows = [dict(item_id="1", sku_id="2", seller_sku="A", promotion="10", price="9.50", sku_quantity=5)]
    plan = dict(slot=slot, source="8", rows=rows, discount=5, stock=5)
    listing = """<input placeholder="营销ID"><table><tr><td>ID: 9</td>
      <td><button id="act"></button><button onclick="location.href='create?id=9'">编辑</button></td>
      <td id="state"></td></tr></table><div role="dialog" hidden id="modal">
      <span id="question"></span><button id="confirmBtn">确定</button></div>
      <script>
      function showState(){
        state.innerText=localStorage.active==='yes'?'未开始':'暂停';
        act.innerText=localStorage.active==='yes'?'暂停':'激活';
      }
      showState();
      act.onclick=()=>{question.innerText='你确定要'+act.innerText+'该活动吗？';modal.hidden=false};
      confirmBtn.onclick=()=>{localStorage.active=act.innerText==='激活'?'yes':'no';
        modal.hidden=true;showState()};
      </script>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8",
                   body=listing if route.request.url == BASE + "list" else "<div>编辑失败</div>"))

        def call(op, **kwargs):
            if op == "guard":
                return slot
            active = page.evaluate("localStorage.active") == "yes"
            if op == "lookup":
                return dict(hits=[dict(id="9", status="SUSPEND")]) if not active else None
            assert op == "detail"
            return dict(id="9", status="NOT_START" if active else "SUSPEND")

        port = Seller(page, plan, call)
        page.set_default_timeout(1200)
        assert execute(port, slot, rows, confirm_resume=True) == "failed_suspended"
        assert port.activated
        assert page.evaluate("localStorage.active") == "no"
        browser.close()


@pytest.mark.parametrize("scenario", ["empty", "verified", "difference", "failure"])
def test_preview_worker_never_claims_production(monkeypatch, tmp_path, scenario):
    from unittest.mock import MagicMock
    import requests
    import lazada_flash_browser as agent

    helper = MagicMock()
    helper.open_mall_webdriver_by_name.return_value = {"WebDriverPort": 11111}
    monkeypatch.setitem(sys.modules, "zhanfu_healthcheck", helper)
    monkeypatch.setattr(sys, "argv", ["worker", "--helper-dir", str(tmp_path), "--store-id", "3",
                                     "--store", "PH", "--shop", "example", "--preview"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("SAAS_ORIGIN", "https://example.invalid")
    monkeypatch.setenv("SAAS_RPA_ACCESS_TOKEN", "EXAMPLE_NOT_A_CREDENTIAL")
    ops = []

    def post(url, *, json, **kwargs):
        assert url.endswith("/lazada/3/worker/")
        assert json["store"] == "PH" and json["shop"] == "example"
        ops.append(json)
        response = MagicMock(status_code=200)
        payload = {"status": "empty"} if scenario == "empty" else {"task_id": 123, "store": "PH"}
        response.json.return_value = {"success": True, "data": payload}
        return response

    monkeypatch.setattr(requests, "post", post)
    pw = MagicMock()
    monkeypatch.setattr("playwright.sync_api.sync_playwright", pw)
    page = pw.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value.contexts[0].new_page.return_value
    differences = [{}] if scenario == "difference" else []
    inspect = MagicMock(return_value={"verified": 5, "stock_differences": differences})
    monkeypatch.setattr(agent, "preview_copy", inspect)
    if scenario == "failure":
        inspect.side_effect = ValueError
        with pytest.raises(ValueError):
            agent.main()
    else:
        assert agent.main() == (2 if differences else 0)
    if scenario == "empty":
        helper.open_mall_webdriver_by_name.assert_not_called()
        assert len(ops) == 1
    else:
        page.close.assert_called_once()
        assert [x["op"] for x in ops] == ["claim_draft", "finish_draft"]
        assert ops[-1]["verified"] == (0 if scenario == "failure" else 5)
        assert ops[-1]["differences"] == len(differences)

def test_login_redirect_and_english_list():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        login = "https://sellercenter.lazada.com.ph/apps/seller/login"
        page.route(BASE + "list", lambda r: r.fulfill(content_type="text/html", body=f"""
            <script>history.replaceState(null, '', '{login}')</script>
            <input type="password" value="fixture"><button onclick="location.href='{BASE}list?back'">Login</button>"""))
        page.route(BASE + "list?back", lambda r: r.fulfill(content_type="text/html", body="""
            <meta charset="UTF-8"><button>English</button><input placeholder="Promotion Id">
            <button onclick="document.querySelector('input').placeholder='营销ID'">简体中文</button>
            <table><tr><td>ID: 8</td></tr></table>"""))
        seller = Seller(page, {"slot": {"activity_ids": []}}, None)
        assert seller.row("8").inner_text() == "ID: 8"
        browser.close()


def test_register_redirects_only_to_official_login_then_returns_to_settings():
    from lazada_bindings import HOME, LOGIN, REGISTER, read_seller
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        visited = []

        def route(r):
            url = r.request.url.split("?")[0]
            visited.append(url)
            if url == LOGIN:
                r.fulfill(content_type="text/html; charset=utf-8", body=f"""<input type="password" value="fixture">
                    <button onclick="location.href='{HOME}apps/setting/index'">登录</button>""")
            elif len(visited) == 1:
                r.fulfill(content_type="text/html; charset=utf-8", body=f"""<script>history.replaceState(null, '', '{REGISTER}')</script>
                    <button>注册</button>""")
            else:
                r.fulfill(content_type="text/html; charset=utf-8", body="<div>卖家 ID: 12345</div>")
        page.route("**/*", route)
        assert read_seller(page) == "12345"
        assert visited == [HOME + "apps/setting/index", LOGIN, HOME + "apps/setting/index"]
        browser.close()

@pytest.mark.parametrize("html", [
    "<button>选择SKU (0)</button>",
    "<button hidden>选择SKU (1)</button>",
    "<button>选择SKU (2)</button>" * 2,
])
def test_sku_gate_rejects_invalid_controls(html):
    from playwright.sync_api import Error
    from lazada_flash_browser import wait_preview_sku
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(600)
        page.set_content(html)
        stats = {}
        with pytest.raises(Error):
            wait_preview_sku(page, stats)
        assert "未观测到接口的页面等待" in stats["segments"]
        browser.close()


@pytest.mark.parametrize("change", ["block", "replace", "hide"])
def test_sku_gate_survives_render_stall(change):
    from lazada_flash_browser import wait_preview_sku
    scripts = {
        "block": "const end = performance.now()+1400; while(performance.now()<end) {}",
        "replace": "b.remove(); setTimeout(()=>document.body.append(b.cloneNode(true)),1400)",
        "hide": "b.hidden=true; setTimeout(()=>b.hidden=false,1400)",
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.set_content("""<button hidden>选择SKU (270)</button>
            <script>const b = document.querySelector('button');
            setTimeout(()=>{b.hidden=false; setTimeout(()=>{%s},0)},300)</script>""" % scripts[change])
        stats = {}
        wait_preview_sku(page, stats)
        assert page.locator("button").is_visible()
        assert list(stats["clock"]) == ["SKU 采样初始化", "SKU 页面就绪", "SKU 定位与唯一性", "SKU 可见性复核"]
        if change == "block":
            assert stats["segments"]["主线程长任务重叠"] >= 1300
        if change == "replace":
            assert stats["replaced"]
        browser.close()


@pytest.mark.parametrize("mode", ["delay", "blocked", "duplicate", "remount", "late_echo"])
def test_preview_start_control_timing(mode):
    from playwright.sync_api import Error
    from lazada_flash_browser import select_preview_start
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(4000)
        page.set_content("""<input placeholder="开始时间" readonly>
            <section hidden><div class="time_popup_item">08:00</div>
            <div class="time_popup_item" id="target">18:00</div></section>
            <script>
              const mode='%s', field=document.querySelector('input'), menu=document.querySelector('section');
              if(mode==='remount'){
                const item=target;
                item.remove();
                document.body.insertAdjacentHTML('beforeend','<span hidden>18:00</span>');
                setTimeout(()=>menu.append(item),350);
              }
              window.clicks=0;
              if(mode==='duplicate') menu.append(target.cloneNode(true));
              field.onclick=()=>setTimeout(()=>menu.hidden=false,mode==='delay'?350:0);
              menu.onclick=e=>{
                window.clicks++;
                if(mode==='blocked'){const end=performance.now()+500;while(performance.now()<end){}}
                menu.hidden=true;
                setTimeout(()=>{
                  if(mode==='late_echo'){
                    const copy=field.cloneNode();copy.value=e.target.textContent;field.replaceWith(copy);
                  }else field.value=e.target.textContent;
                },mode==='late_echo'?5500:150);
              }
            </script>""" % mode)
        result = {}
        if mode == "duplicate":
            with pytest.raises(Error):
                select_preview_start(page, "18:00", result)
            assert page.locator("input").input_value() == ""
        else:
            select_preview_start(page, "18:00", result)
            assert page.locator("input").input_value() == "18:00"
            assert page.evaluate("window.clicks") == 1
            clock = result["clock"]
            if mode == "delay":
                assert clock["定位开始时间选项"] - clock["打开开始时间"] >= .3
            if mode == "blocked":
                assert result["segments"]["开始时间主线程长任务"] >= 450
        browser.close()


def test_preview_date_waits_for_remount_without_second_click():
    from contextlib import nullcontext
    from lazada_flash_browser import select_preview_date
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""<input placeholder="选择日期" readonly>
        <button title="2030-12-27">27</button><script>
        window.clicks = 0;
        document.querySelector('button').onclick = () => {
            window.clicks++;
            const field = document.querySelector('input');
            field.value = '2030-12-26';
            setTimeout(() => {
                const replacement = field.cloneNode();
                replacement.value = '2030-12-27';
                field.replaceWith(replacement);
            }, 5500);
        };
        </script>""")
        select_preview_date(page, "2030-12-27", nullcontext)
        assert page.evaluate("window.clicks") == 1
        assert page.locator("input").input_value() == "2030-12-27"
        browser.close()


def test_calendar_late_render_single_click():
    from contextlib import contextmanager
    from lazada_flash_browser import select_preview_date
    observed = {}

    @contextmanager
    def timer(name):
        stats = {}
        yield stats
        observed.update(stats)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""<input placeholder="选择日期"><button title="2030-12-27" hidden>27</button>
            <script>
            const day=document.querySelector("button"), input=document.querySelector("input");
            window.opens=0;window.picks=0;
            input.onclick=()=>{opens++;setTimeout(()=>day.hidden=false,5500)};
            day.onclick=()=>{picks++;input.value=day.title};
            </script>""")
        select_preview_date(page, "2030-12-27", timer)
        assert page.evaluate("[opens,picks]") == [1,1]
        assert observed["calendar"]["click"] is not None
        assert observed["calendar"]["after"] >= 5400
        browser.close()


def test_next_select_clears_placeholders_and_keeps_values_in_date_row():
    from lazada_flash_browser import _PREVIEW_FIELDS, select_preview_start
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_content("""<div class="next-select-values"><em>18:00</em></div>
          <div class="next-box">
            <div class="next-date-picker"><input placeholder="选择日期" value="2030-12-27"></div>
            <span class="next-select-values"><span class="next-select-trigger-search"><input placeholder="开始时间"></span></span>
            <span class="next-select-values"><span class="next-select-trigger-search"><input placeholder="选择小时"></span></span>
          </div>
          <div class="time_popup_item">18:00</div>
          <script>
            const [start,hours]=document.querySelectorAll('.next-box .next-select-values');
            function choose(control,value){
              control.querySelector('input').placeholder='';
              const em=document.createElement('em');em.textContent=value;control.prepend(em);
            }
            document.querySelector('.time_popup_item').onclick=e=>{
              e.target.hidden=true;choose(start,'18:00');
            };
          </script>""")
        stats = {}
        select_preview_start(page, "18:00", stats)
        assert stats["start_state"] == "二十四小时制 18:00"
        page.evaluate("choose(hours,'6')")
        read = "time => {" + _PREVIEW_FIELDS + "return [startState(),field('选择小时')]}"
        assert page.evaluate(read, "18:00") == ["二十四小时制 18:00", "6"]
        page.evaluate("start.querySelector('em').textContent='17:00'")
        assert page.evaluate(read, "18:00")[0] == "二十四小时制 17:00"
        page.evaluate("choose(start,'18:00'); hours.querySelector('em').hidden=true")
        assert page.evaluate(read, "18:00") == ["控件不可读", None]
        browser.close()


def test_sku_recheck_after_initial_wait_has_own_budget(monkeypatch):
    import lazada_flash_browser as browser_module
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(3000)
        page.set_content("<button>选择SKU (270)</button>")
        original = page.wait_for_function
        calls = 0

        def wait(*args, **kwargs):
            nonlocal calls
            result = original(*args, **kwargs)
            calls += 1
            if calls == 1:
                page.evaluate("""() => {
                    const b = document.querySelector('button');
                    b.remove();setTimeout(()=>document.body.append(b.cloneNode(true)),300);
                }""")
                now = browser_module.perf_counter
                monkeypatch.setattr(browser_module, "perf_counter", lambda: now() + 21)
            return result

        monkeypatch.setattr(page, "wait_for_function", wait)
        stats = {}
        browser_module.wait_preview_sku(page, stats)
        assert stats["replaced"] and page.locator("button").is_visible()
        browser.close()


def test_six_hour_preview_click_once_and_fail_closed():
    from contextlib import nullcontext
    from playwright.sync_api import Error
    from lazada_flash_browser import click_preview_six
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        wait = page.wait_for_function
        page.wait_for_function = lambda js, **kw: wait(js, **dict(kw, timeout=900))
        for mode in ("moving", "replace", "blocked", "disabled", "duplicate", "delayed"):
            page.set_content("""<input placeholder="选择小时"><div class="time_popup_item">5</div>
                <div class="time_popup_item" id="six" style="width:60px">6</div>
                <style>@keyframes shift{from{transform:translateX(1px)}to{transform:translateX(50px)}}</style>
                <script>
                window.clicks=[];
                document.onclick=e=>clicks.push(e.target.innerText);
                if('%s'==='moving')six.style.animation='shift 1s infinite linear';
                if('%s'==='disabled')six.setAttribute('aria-disabled','true');
                if('%s'==='duplicate')six.after(six.cloneNode(true));
                if(['blocked','replace','delayed'].includes('%s')){
                    const cover=document.createElement('div');
                    cover.style='position:fixed;inset:0;background:white';document.body.append(cover);
                    if('%s'==='replace')setTimeout(()=>six.replaceWith(six.cloneNode(true)),100);
                    if('%s'!=='blocked')setTimeout(()=>cover.remove(),250);
                }
                </script>""" % ((mode,)*6))
            if mode in ("disabled","blocked","duplicate"):
                with pytest.raises(Error):
                    click_preview_six(page, nullcontext)
                assert page.evaluate("clicks") == []
            else:
                click_preview_six(page, nullcontext)
                assert page.evaluate("clicks") == ["6"]
        browser.close()
