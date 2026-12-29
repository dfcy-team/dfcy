from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from playwright.sync_api import sync_playwright, expect
ui=Path(__file__).parent/'ui'
blocked=[]; calls=[]
with sync_playwright() as p:
 b=p.chromium.launch(executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe',headless=True,args=['--disable-background-networking'])
 page=b.new_page(service_workers='block',viewport={'width':1580,'height':880})
 page.on('pageerror',lambda e:blocked.append(type(e).__name__))
 def route(r):
  loc=urlsplit(r.request.url)
  if loc.netloc!='isolated.invalid' or r.request.method!='GET':
   blocked.append('unexpected');return r.abort()
  if loc.path=='/':return r.fulfill(content_type='text/html',body=(ui/'offline.html').read_text(encoding='utf-8-sig').replace('MODE_PLACEHOLDER','"shopee"'))
  if loc.path in ['/test.js','/isolated-entry.css']:return r.fulfill(path=str(ui/loc.path[1:]))
  params=parse_qs(loc.query)
  data={}
  if loc.path.endswith('/settings/'):
   data={'options':[dict(id=k+1,name='W'+str(k),provider='best_ecapi' if k else 'jifeng_wms',settings=dict(query_path='GLINK_BATCH_QUERY_ASN_NOTIFY' if k else '/api/inbound/return/getSingle',is_enabled=k<9,warehouse_bound=True,last_error_code='AFTERSALES_MISSING_RETURN_LOOKUP' if k<4 else '')) for k in range(10)]}
  elif loc.path.endswith('/options/'):
   data={'stores':[dict(id=i,code='TEST-'+str(i),platform_type=x) for i,x in enumerate(['ozon','lazada','shopee','tiktok'],1)],'carriers':[]}
  elif 'facets' in params:data={'facets':{'shopee':{'store_id':{'3':1},'type_group':{'return_refund':1},'phase_group':{'pending':1},'route':{'partial':1},'stock_group':{'partial':1}},'tiktok':{'store_id':{}}}}
  elif loc.path.endswith('/aftersales/'):
   calls.append(params)
   data={'results':[dict(route='partial',stock_group='partial',external_return_id='R-10001',currency='PHP',refund_amount='2.50',country='PH',type_group='return_refund',warehouse_name='模拟仓',source_at='2026-12-15T03:30:00Z',response_deadline='2026-12-16T03:30:00Z',reason='商品损坏',products=[dict(sku='DEMO-001',quantity=3,name='模拟商品')],source_type='refund_return',phase_group='pending',receipts=[dict(sku='DEMO-001',at='2026-12-15T05:15:00Z',quality=dict(good=1,bad=1,destroyed=0),pending_bad=1)],source_key='refund:1',external_order_id='TEST-1',store={'code':'TEST'},platform='shopee',buyer_offer=dict(kind='RETURN_REFUND',amount='2.50',currency='PHP'),reverse_legs=[dict(number='TR29',status='IN_TRANSIT')],return_status='partial',tracking=dict(requires_return=True,approval_pending=True,lines=[dict(expected=3,received=2,remaining=1)]))],'count':1}
  elif loc.path.endswith('/receipts/'):data={'results':[],'count':0}
  else:data={'warehouses':[]}
  r.fulfill(json={'code':'OK','message':'success','success':True,'data':data})
 page.route('**/*',route)
 page.goto('https://isolated.invalid/')

 expect(page.locator('article.record')).to_have_count(1)
 assert calls[0].get('phase_group')==['pending'] and calls[0].get('sort')==['platform'], calls
 expect(page.locator('.channel button').nth(1)).to_contain_text('Shopee')
 expect(page.locator('.channel button').nth(2)).to_contain_text('TikTok')
 expect(page.locator('.channel button').nth(3)).to_contain_text('Lazada')
 expect(page.locator('article.record')).to_contain_text('不良待核价 1 件')
 expect(page.locator('article.record')).to_contain_text('核对买家方案')
 expect(page.locator('article.record')).to_contain_text('待核对退货批准时间，未计时')
 expect(page.locator('article.record')).to_contain_text('TR29')
 for name,kind in [('取消订单','cancelled'),('全部记录',None),('待卖家处理','refund_return')]:
  with page.expect_response(lambda x: x.url.split('?')[0].endswith('aftersales/') and 'facets' not in x.url):
   page.locator('.workqueue').get_by_text(name,exact=True).click()
  assert calls[-1].get('source_type')==([kind] if kind else None)
  if kind!='refund_return':assert 'phase_group' not in calls[-1]
 page.get_by_role('button',name='平台规则与示例').click()
 for word in ['提议金额','仓库实收','逐行核对']:
  expect(page.locator('.el-drawer:visible')).to_contain_text(word)
 page.keyboard.press('Escape')
 page.locator('.el-drawer:visible').wait_for(state='hidden')
 page.wait_for_timeout(350)
 page.screenshot(path=str(ui.parent/'preview.png'),full_page=True)
 page.get_by_role('button',name='查仓设置').click()
 for name,hint in [('W0 · 极风','唯一已发货 ERP 单号'),('W1 · 百世','已确认的百世退货单号')]:
  page.locator('.sync-settings .el-select').click()
  page.get_by_role('option',name=name,exact=True).click()
  expect(page.locator('.sync-settings')).to_contain_text(hint,timeout=3500)
 assert not blocked,blocked
 print('R31 landing, channels, shortcuts, quality and offer passed')
 b.close()
