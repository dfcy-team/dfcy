import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents"))
from lazada_flash_browser import BASE, Seller, execute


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
