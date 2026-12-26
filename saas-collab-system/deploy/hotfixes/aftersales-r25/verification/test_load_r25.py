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
def test_list_before_facets(decision,case_data):
    from django.utils import timezone
    user,wh,order,case=case_data
    mode='reader' if decision=='reader' else 'warehouse'
    case.pending_since=timezone.now()-timezone.timedelta(days=17)
    case.due_at=case.pending_since+timezone.timedelta(days=14)
    case.lookup_state='incomplete' if decision=='blocked' else 'matched'
    case.last_checked_at=timezone.now()
    case.return_status='review'
    case.save()
    from tests.test_sales_management import create_order
    for n in range(22):
        extra=create_order(user.tenant,order.store,'more-'+str(n))
        extra.normalized_status='cancelled'
        extra.save(update_fields=['normalized_status'])
    number=order.external_order_id
    client=client_for(user)
    jobs=queue.Queue()
    problems=[]
    results=[]
    calls=[]
    def browser():
        try:
            with sync_playwright() as pw:
                b=pw.chromium.launch(executable_path=os.environ.get('R19_CHROME'),headless=True,args=['--disable-background-networking','--disable-sync'])
                page=b.new_page(viewport={'width':1536,'height':960},service_workers='block')
                page.set_default_timeout(5500)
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
                expect(rows).to_have_count(20)
                page.locator('.channel em').first.wait_for()
                print('isolated-ms', page.evaluate('[window.listMs,window.facetsMs]'))
                page.locator('.el-pagination .btn-next').click()
                expect(rows).to_have_count(3)
                page.locator('.el-pagination .btn-prev').click()
                expect(rows).to_have_count(20)
                page.locator('.channel em').first.wait_for()
                assert page.locator('.listgrid.head>div').count()==8
                page.get_by_role('searchbox',name='综合搜索').fill(number)
                with page.expect_response(lambda res: 'external_order_id='+number in res.url):
                    page.get_by_role('button',name='查询',exact=True).first.click()
                expect(rows).to_have_count(1)
                page.get_by_role('button',name='重置',exact=True).first.click()
                expect(rows).to_have_count(20)
                page.get_by_role('searchbox',name='综合搜索').fill(number)
                page.get_by_role('button',name='查询',exact=True).first.click()
                expect(rows).to_have_count(1)
                page.get_by_role('button',name='人工核对',exact=True).first.click()
                drawer=page.locator('.el-drawer:visible').last
                drawer.locator('h2').wait_for()
                submit=drawer.get_by_role('button',name='确认本地处理')
                if decision=='reader':
                    assert not submit.count()
                elif decision=='blocked':
                    drawer.get_by_text('请先核对到期后的查仓结果和商品差异').first.wait_for()
                    assert not submit.count()
                else:
                    drawer.get_by_text('请选择处理方式',exact=True).click()
                    page.locator('.el-select-dropdown__list:visible').get_by_text({'extend':'延期跟踪','lost':'丢失或无法回收','waived':'无需入库'}[decision],exact=True).click()
                    drawer.get_by_placeholder('填写处理依据').fill('隔离测试')
                    with page.expect_response(lambda res:res.url.endswith('/timeout/')):
                        submit.evaluate('(b)=>{b.click();b.click()}')
                    page.wait_for_timeout(300)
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
    assert calls[:3] == ['list', 'list-response', 'stats'] and calls.count('stats') == 1
    assert not problems and all(s==200 for _,_,s in results)
    assert sum(m=='POST' for m,p,s in results)==int(decision not in ('blocked','reader'))
    case.refresh_from_db()
    assert case.return_status==dict(extend='pending',lost='failed',waived='waived',blocked='review',reader='review')[decision]
