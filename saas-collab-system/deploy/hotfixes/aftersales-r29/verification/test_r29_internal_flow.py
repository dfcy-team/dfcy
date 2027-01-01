import os, json, queue, threading
from pathlib import Path
from urllib.parse import unquote, urlsplit
import pytest
from django.db import connection
from playwright.sync_api import sync_playwright, expect
from tests.test_sales_management import client_for, create_order
from tests.test_order_aftersales import case_data,receipt,ingest_receipt
from apps.sales_management.aftersales_models import ReturnAllocation

@pytest.mark.django_db
def test_internal_flow(case_data):
    assert connection.vendor=='sqlite' and 'memory' in connection.settings_dict['NAME']
    user, warehouse, order, case=case_data
    other=create_order(user.tenant,order.store,'registration')
    number=other.external_order_id
    received,_=ingest_receipt(user,warehouse,receipt(order,warehouse,quantity=2),auto_match=False)
    client=client_for(user)
    ui=Path(os.environ['R19_TEST_UI'])
    jobs=queue.Queue()
    issues=[]
    calls=[]
    def browser():
        try:
            with sync_playwright() as pw:
                b=pw.chromium.launch(executable_path=os.environ['R19_CHROME'],headless=True,args=['--disable-background-networking','--disable-sync'])
                page=b.new_page(service_workers='block')
                page.set_default_timeout(5000)
                page.on('pageerror',lambda e:issues.append(str(e)[:100]))
                def route(r):
                    req=r.request
                    loc=urlsplit(req.url)
                    if loc.netloc!='isolated.invalid':
                        issues.append('outside request')
                        return r.abort()
                    if loc.path=='/':
                        return r.fulfill(content_type='text/html; charset=utf-8',body=(ui/'offline.html').read_text(encoding='utf-8-sig').replace('MODE_PLACEHOLDER','"warehouse"'))
                    if loc.path in ['/test.js','/isolated-entry.css']:
                        return r.fulfill(path=str(ui/loc.path[1:]))
                    q=queue.Queue()
                    jobs.put((req.method,unquote(loc.path),loc.query,req.post_data,q))
                    status,body=q.get(timeout=10)
                    return r.fulfill(status=status,content_type='application/json',body=body)
                page.route('**/*',route)
                page.goto('https://isolated.invalid/')
                page.get_by_role('tab',name='待匹配回仓').click()
                page.get_by_text('关联订单',exact=True).first.click()
                d=page.locator('.el-dialog:visible')
                d.get_by_text('查找',exact=True).click()
                for sel in [d.locator('.el-select').first,d.locator('.el-select').last]:
                    sel.click()
                    page.locator('.el-select-dropdown__item:visible:not(.is-selected)').first.click()
                    expect(page.locator('.el-select-dropdown__item:visible')).to_have_count(0)
                d.locator('textarea').fill('check')
                d.get_by_text('确认关联（不改库存）').click()
                page.get_by_text('解除关联',exact=True).first.click()
                prompt=page.locator('.el-message-box:visible')
                prompt.locator('input').fill('correction')
                prompt.locator('button.el-button--primary').click()
                expect(page.get_by_text('未关联',exact=True).first).to_be_visible()
                page.get_by_text('人工登记',exact=True).click()
                dr=page.locator('.el-drawer:visible')
                dr.get_by_placeholder('输入完整订单号').fill(number)
                dr.get_by_text('查询',exact=True).click()
                dr.locator('.el-select').first.click()
                page.locator('.el-select-dropdown__item:visible').first.click()
                dr.locator('textarea').fill('test')
                dr.get_by_placeholder('最多两位小数，提交时核对剩余可申请金额').fill('2.50')
                dr.get_by_text('提交登记').click()
                dr.get_by_text('内部受理',exact=True).click()
                page.locator('.el-message-box:visible button.el-button--primary').click()
                expect(dr.get_by_text('已受理',exact=True)).to_be_visible()
                b.close()
        except Exception as e:
            issues.append(str(e)[:550])
    t=threading.Thread(target=browser,daemon=True)
    t.start()
    while t.is_alive():
        try:method,path,query,body,q=jobs.get(timeout=.1)
        except queue.Empty:continue
        assert path.startswith('/api/internal/commerce/aftersales/')
        if method=='GET':resp=client.get(path+'?'+query)
        elif method=='POST' and path.endswith(('/allocate/','/unlink/','/requests/','/requests/1/')):
            calls.append(path)
            resp=client.post(path,json.loads(body),format='json')
        else:
            issues.append('blocked '+path);q.put((403,b'{}'));continue
        if resp.status_code!=200:issues.append((path,resp.status_code))
        q.put((resp.status_code,resp.content))
    assert not issues,issues
    assert len(calls)==4 and not ReturnAllocation.objects.filter(case=case).exists()
    assert not other.refund_returns.exists()

