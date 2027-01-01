from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from playwright.sync_api import sync_playwright, expect
ui=Path(__file__).parent/'ui'
blocked=[]; calls=[]
with sync_playwright() as p:
 b=p.chromium.launch(executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe',headless=True,args=['--disable-background-networking'])
 page=b.new_page(service_workers='block')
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
   data={'options':[dict(id=k+1,name='W'+str(k),provider='best_ecapi',settings=dict(is_enabled=k<9,warehouse_bound=True,last_error_code='AFTERSALES_MISSING_RETURN_LOOKUP' if k<4 else '')) for k in range(10)]}
  elif loc.path.endswith('/options/'):
   data={'stores':[dict(id=i,code='TEST',platform_type=x) for i,x in enumerate(['ozon','lazada','shopee','tiktok'],1)],'carriers':[]}
  elif 'facets' in params:data={'facets':{'shopee':{'store_id':{'1':1}},'tiktok':{'store_id':{'2':2}}}}
  elif '/decisions/' in loc.path:
   checks.append(loc.path)
   data=dict(production=True,options=[dict(name=action,label=label,reasons=[])],message='仅限本单')
  elif loc.path.endswith('/aftersales/'):
   calls.append(params)
   data={'results':[dict(source_type='refund_return',phase_group='pending',type_group='return_refund',reverse_case_status=reverse,receipts=[dict(quality=dict(good=1,bad=1,destroyed=0),pending_bad=1)],source_key='refund:1',external_order_id='TEST-1',store={'code':'TEST'},platform=platform,buyer_offer=dict(kind='RETURN_REFUND',amount='2.50',currency='PHP'),reverse_legs=[dict(number='TR29',status='IN_TRANSIT')],return_status='partial',tracking=dict(requires_return=True,lines=[dict(expected=3,received=2,remaining=1)]))],'count':1}
  elif loc.path.endswith('/receipts/'):data={'results':[],'count':0}
  else:data={'warehouses':[]}
  r.fulfill(json={'code':'OK','message':'success','success':True,'data':data})
 page.route('**/*',route)

 checks=[]
 for platform,reverse,link,action,label in [
   ('shopee','','核对买家方案','accept','接受买家方案'),
   ('tiktok','BUYER_SHIPPED_ITEM','核对收货退款','approve_received','收货后同意退款'),
   ('lazada','','核对退货申请','approve_return','同意退货')]:
  before=len(checks)
  page.goto('https://isolated.invalid/')
  button=page.get_by_role('button',name=link,exact=True)
  expect(button).to_be_visible()
  assert len(checks)==before
  button.click()
  dialog=page.get_by_role('dialog')
  expect(dialog).to_contain_text(label)
  expect(dialog).to_contain_text('提交后可能产生真实退款')
  dialog.get_by_role('button',name='取消').click()
  expect(dialog).not_to_be_visible()
  assert len(checks)==before+1
  print(platform,'direct review, confirmation, cancel OK')
  if platform=='lazada':
   page.get_by_text('收起处理',exact=True).click()
   page.get_by_text('核对拒绝退货资格',exact=True).click()
   expect(page.get_by_text('本单暂不支持所选操作',exact=False)).to_be_visible()
   expect(dialog).not_to_be_visible()
 assert not blocked,blocked
 b.close()
