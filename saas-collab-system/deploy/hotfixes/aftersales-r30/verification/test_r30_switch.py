import json, os, queue, threading
from pathlib import Path
from urllib.parse import urlsplit, unquote
import pytest
from playwright.sync_api import sync_playwright
from tests.test_order_aftersales import case_data
from tests.test_sales_management import client_for

UI=Path(os.environ['R19_TEST_UI'])
@pytest.mark.django_db
@pytest.mark.parametrize('decision',['reader'])
def test_filter_switch(decision,case_data):
    from django.utils import timezone
    user,wh,order,case=case_data
    mode='reader' if decision=='reader' else 'warehouse'
    case.pending_since=timezone.now()-timezone.timedelta(days=17)
    case.due_at=case.pending_since+timezone.timedelta(days=14)
    case.lookup_state='incomplete' if decision=='blocked' else 'matched'
    case.last_checked_at=timezone.now()
    case.requires_return=False
    case.return_status='not_required'
    case.save()
    from tests.test_sales_management import create_order
    for n in range(22):
        extra=create_order(user.tenant,order.store,'more-'+str(n))
        extra.normalized_status='cancelled'
        extra.save(update_fields=['normalized_status'])
    number=order.external_order_id
    client=client_for(user)
    measure_screen(client, 22)
    case.refresh_from_db()
    assert case.return_status=='not_required'


def measure_screen(client, total):
    mode='reader'
    jobs=queue.Queue()
    problems=[]
    results=[]
    calls=[]
    def browser():
        try:
            with sync_playwright() as pw:
                b=pw.chromium.launch(executable_path=os.environ.get('R19_CHROME'),headless=True,args=['--disable-background-networking','--disable-sync'])
                page=b.new_page(viewport={'width':1536,'height':960},service_workers='block')
                page.set_default_timeout(15000)
                page.on('response', lambda r: calls.append('list-response') if urlsplit(r.url).path.endswith('/aftersales/') and 'facets=1' not in r.url else None)
                page.on('pageerror',lambda e: problems.append(str(e)[:110]))
                def route(r):
                    req=r.request
                    loc=urlsplit(req.url)
                    if loc.netloc!='isolated.invalid':
                        problems.append('outside request')
                        return r.abort()
                    if loc.path=='/sales-management/returns':
                        return r.fulfill(content_type='text/html; charset=utf-8',body=(UI/'offline.html').read_text(encoding='utf-8-sig').replace('MODE_PLACEHOLDER',json.dumps(mode)))
                    if loc.path in ['/test.js','/isolated-entry.css']:
                        return r.fulfill(path=str(UI/loc.path[1:]))
                    if loc.path.startswith('/api/internal/commerce/aftersales/'):
                        if loc.path.endswith('/aftersales/'):
                            calls.append('stats' if 'facets=1' in loc.query else 'list')
                        if loc.path.endswith(('/options/','/settings/')):
                            calls.append('aux')
                        q=queue.Queue()
                        jobs.put((req.method,unquote(loc.path),loc.query,req.post_data,q))
                        status,body=q.get(timeout=10)
                        return r.fulfill(status=status,content_type='application/json',body=body)
                    problems.append('unhandled '+loc.path)
                    r.abort()
                page.route('**/*',route)
                page.add_init_script('''new MutationObserver((_,o)=>{
                    if (!window.listMs && document.querySelector("article.bill.record")) window.listMs=performance.now();
                    if (document.querySelector(".channel em")) { window.facetsMs=performance.now(); o.disconnect() }
                }).observe(document,{subtree:true,childList:true})''')
                page.goto('https://isolated.invalid/sales-management/returns')
                from playwright.sync_api import expect
                rows=page.locator('article.bill.record')
                expect(page.get_by_text('共 0 项',exact=True)).to_be_visible()
                expect(rows).to_have_count(0)
                page.locator('.workqueue').get_by_text('全部记录',exact=True).click()
                expect(rows).to_have_count(20, timeout=15000)
                page.locator('.channel em').first.wait_for()
                print('isolated-ms', page.evaluate('[window.listMs,window.facetsMs]'))
                expect(page.get_by_text(f'共 {total} 项', exact=True)).to_be_visible()
                with page.expect_response(lambda r: 'platform=shopee' in r.url) as filtered:
                    page.locator('.channel button').filter(has_text='Shopee').click()
                assert filtered.value.status == 200 and 'defer_count=1' in filtered.value.url
                expect(rows).to_have_count(20)
                expect(page.get_by_text('共 22 项', exact=True)).to_be_visible()
                page.locator('.channel button').first.click()
                expect(rows).to_have_count(20)
                if total == 22:
                    page.get_by_label('显示已确认无需回仓的取消订单').check()
                    expect(page.get_by_text('共 23 项',exact=True)).to_be_visible()
                    page.get_by_label('显示已确认无需回仓的取消订单').uncheck()
                    expect(page.get_by_text('共 22 项',exact=True)).to_be_visible()
                    with page.expect_response(lambda r:'sort=platform' in r.url) as result:
                        page.get_by_label('排序',exact=True).select_option('platform')
                    assert result.value.status==200
                    page.get_by_label('时间类型',exact=True).select_option('platform')

                    page.locator('.el-pagination .btn-next').click()
                    expect(rows).to_have_count(2)
                    page.locator('.el-pagination .btn-prev').click()
                    expect(rows).to_have_count(20)
                b.close()
        except Exception as exc:
            problems.append(str(exc)[:300])
    t=threading.Thread(target=browser,daemon=True)
    t.start()
    while t.is_alive():
        try:method,path,query,body,q=jobs.get(timeout=.1)
        except queue.Empty:continue
        if method=='GET':resp=client.get(path+'?'+query)
        elif method=='POST' and path.endswith('/timeout/'):
            resp=client.post(path,json.loads(body),format='json')
        else:
            problems.append('unexpected request')
            q.put((403,b'{}'))
            continue
        results.append((method,path,resp.status_code))
        q.put((resp.status_code,resp.content))
    print(results,problems)
    assert calls.count('stats') == 3
    assert not problems and all(s==200 for _,_,s in results)
    assert all(m=='GET' for m,_,_ in results)

