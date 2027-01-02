import ReviewProduct from '../src/views/sales-management/ReviewProduct.vue'
import { shallowMount, flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi, beforeEach, afterEach } from 'vitest'
import ReviewConfig from '../src/views/sales-management/ReviewConfig.vue'
import ElementPlus, { ElMessageBox } from 'element-plus'
import SalesReviews from '../src/views/sales-management/SalesReviews.vue'
import ReviewSync from '../src/views/sales-management/ReviewSync.vue'
import ReviewEvidence from '../src/views/sales-management/ReviewEvidence.vue'
import ReviewCard from '../src/views/sales-management/ReviewCard.vue'
import ReviewDetail from '../src/views/sales-management/ReviewDetail.vue'

it('keeps past cards read-only and hides unavailable product thumbnails',async()=>{
  const card={site:'PH',stars:5,reasons:['broken'],topics:['包装'],text:'original',routes:[],links:{}}
  const w=mount(ReviewCard,{props:{history:card,row:{card:{...card,text:'updated'},picture:'/test.jpg'}}})
  expect(w.text()).toContain('历史预览')
  expect(w.text()).toContain('original')
  expect(w.find('a,button,img').exists()).toBe(false)
  await w.setProps({history:undefined})
  expect(w.text()).toContain('updated')
  expect(w.text()).toContain('命中 broken · 包装')
  expect(w.get('img').attributes('referrerpolicy')).toBe('no-referrer')
  await w.get('img').trigger('error')
  expect(w.find('img').exists()).toBe(false)
  await w.setProps({row:{card}})
  expect(w.find('img').exists()).toBe(false)
  w.unmount()
})

const request = vi.hoisted(() => vi.fn())
vi.mock('../src/api/request', () => ({ requestApi: request }))
const ok = data => ({ success: true, data })
const stores = [{ id:3, platform:'lazada', manage:true, name:'A' }, { id:7, platform:'shopee', manage:false, name:'B' }]
const global = { plugins:[ElementPlus] }
it('drills the reply base, handles zero and seeks in the same sorted scope',async()=>{
  const rows=[{id:1,images:[],manage:true}]
  const data={rows,count:66,reply_counts:{denominator:0,sent:0,open:0,unknown:1,restricted:0}}
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok(data))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.change('list')
  await flushPromises()
  expect(w.text()).toContain('评论回复率 —')
  await w.get('[data-state="reply_base"]').trigger('click')
  await flushPromises()
  expect(request.mock.lastCall[0].params.state).toBe('reply_base')
  w.vm.detail=1
  request.mockResolvedValueOnce(ok({id:66,page:3})).mockResolvedValueOnce(ok({...data,rows:[{id:66}]}))
  await w.vm.seekReply()
  expect(request.mock.calls.at(-2)[0].params).toMatchObject({next_reply:1,state:'reply_base',stores:'3,7'})
  expect(w.vm.detail).toBe(66)
  expect(w.vm.page).toBe(3)
  w.unmount()
})

it('separates global edits from shop overrides and publishes only changed sections',async()=>{
  const cfg=n=>({templates:[],rules:[],alerts:{hours:[n]},version:3,defaults_version:8,
    can_set_defaults:true,section_fields:{clock:['hours'],reply:['templates','rules']}})
  request.mockResolvedValueOnce(ok(cfg(5))).mockResolvedValueOnce(ok(cfg(7)))
  const w=shallowMount(ReviewConfig,{props:{store:stores[0],stores,tab:'templates'},global})
  await flushPromises()
  const prompt=vi.spyOn(ElMessageBox,'confirm')
  try{
    await w.vm.changeScope(true)
    expect(request.mock.lastCall[0].params.mode).toBe('defaults')
    expect(w.vm.cfg.alerts.hours[0]).toBe(7)
    w.vm.cfg.alerts.hours[0]=9
    expect(w.vm.changedSections).toEqual(['clock'])
    prompt.mockRejectedValueOnce('close')
    await w.vm.changeScope(false)
    expect(w.vm.cfg.alerts.hours[0]).toBe(9)
    prompt.mockResolvedValueOnce('confirm')
    request.mockResolvedValueOnce(ok({updated:1})).mockResolvedValueOnce(ok(cfg(9))).mockResolvedValueOnce(ok(cfg(5)))
    await w.vm.submit(false)
    expect(request.mock.calls.at(-2)[0].data).toMatchObject({sections:['clock'],mode:'defaults',defaults_version:8})
    await w.vm.changeScope(false)
    expect(w.vm.cfg.alerts.hours[0]).toBe(5)
    expect(request.mock.calls.filter(([r])=>r.method==='post')).toHaveLength(1)
  }finally{prompt.mockRestore();w.unmount()}
})

it('keeps edits between sections, invalidates trials and supports cancel, discard or save',async()=>{
  const config=()=>({templates:[],rules:[],version:1,alerts:{}})
  request.mockResolvedValueOnce(ok(config()))
  const w=shallowMount(ReviewConfig,{props:{store:stores[0],stores,tab:'templates'},global})
  await flushPromises()
  const prompt=vi.spyOn(ElMessageBox,'confirm')
  try{
    w.vm.addTemplate()
    await w.setProps({tab:'rules'})
    expect(w.vm.dirty).toBe(true)
    w.vm.trial={trial_proof:'draft',reasons:[]}
    w.vm.cfg.templates[0].name='edited'
    await flushPromises()
    expect(w.vm.trial).toBeNull()
    const event=new Event('beforeunload',{cancelable:true})
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    prompt.mockRejectedValueOnce('close')
    expect(await w.vm.leave()).toBe(false)
    expect(w.vm.cfg.templates[0].name).toBe('edited')
    prompt.mockRejectedValueOnce('cancel')
    expect(await w.vm.leave()).toBe(true)
    expect(w.vm.cfg.templates).toEqual([])
    w.vm.addTemplate()
    prompt.mockResolvedValueOnce('confirm')
    request.mockResolvedValueOnce(ok({version:2})).mockResolvedValueOnce(ok(config()))
    expect(await w.vm.leave()).toBe(true)
    expect(w.vm.dirty).toBe(false)
    expect(request.mock.calls.map(([r])=>r.method)).toEqual(['get','post','get'])
  }finally{prompt.mockRestore();w.unmount()}
})

it('rechecks only the same-store cache and keeps the buyer draft separate',async()=>{
  const row={id:7,manage:true,store:3,platform:'shopee',replied:false,text:'Good',translation:'翻译失败',events:[],templates:[]}
  request.mockResolvedValueOnce(ok(row)).mockResolvedValueOnce(ok({copied:1}))
    .mockResolvedValueOnce(ok({...row,chinese:'不错',translation:'中文译文'}))
  const w=shallowMount(ReviewDetail,{global,props:{id:7}})
  await flushPromises()
  w.vm.text='Thank you'
  await w.vm.checkCache()
  expect(w.vm.text).toBe('Thank you')
  expect(w.vm.row.chinese).toBe('不错')
  expect(request.mock.calls[1][0].data).toEqual({ids:[7]})
  expect(request.mock.calls[1][0].url).toMatch(/3\/translate\/$/)
  w.unmount()
})

it('suggests authorized shops on focus and selects the first site match by Enter',async()=>{
  const sample=stores.map((s,i)=>({...s,code:i?'S8':'L9',site:i?'SG':'PH',name:'同名店'}))
  request.mockResolvedValueOnce(ok({stores:sample})).mockResolvedValue(ok({rows:[],count:0}))
  const w=mount(SalesReviews,{global,attachTo:document.body})
  try{
    await flushPromises()
    const input=w.get('input[placeholder="搜索店铺编码或名称"]')
    input.element.focus()
    await flushPromises()
    expect(w.get('[role=listbox].shop-options').text()).toMatch(/S8\s+同名店（只读）\s*SG/)
    expect(w.find('.shop-options .active').exists()).toBe(false)
    await input.trigger('keydown',{key:'ArrowDown'})
    expect(w.get('.shop-options .active').attributes('id')).toBe('review-shop-0')
    await input.trigger('keydown',{key:'ArrowUp'})
    expect(w.get('.shop-options .active').attributes('id')).toBe('review-shop-1')
    await input.setValue('bad-code')
    await input.trigger('keydown',{key:'Enter'})
    expect(w.vm.selected).toEqual([3,7])
    expect(w.text()).toContain('没有匹配的店铺')
    await input.setValue('sg')
    await input.trigger('keydown',{key:'Enter'})
    await flushPromises()
    expect(w.vm.selected).toEqual([7])
    expect(request.mock.lastCall[0].params.stores).toBe('7')
  }finally{w.unmount()}
})

it('keeps same-name shops identifiable without hover and intersects handoff filters in either order',async()=>{
  const shops=stores.map((s,i)=>({...s,name:'同名店',site:i?'SG':'PH',code:i?'S8':'L9'}))
  request.mockImplementation(async({params:p})=>ok(!p.view?{stores:shops}:{rows:[],count:0,handoff:{}}))
  const w=shallowMount(SalesReviews,{global})
  try{
    await flushPromises()
    expect(w.get('[data-shop="3"]').text()).toContain('L9 · 同名店 · PH')
    await w.get('[data-shop="3"]').trigger('click')
    await w.get('[data-platform="shopee"]').trigger('click')
    await flushPromises()
    expect(w.vm.selected).toEqual([7])
    expect(w.vm.draft).toEqual([])
    w.vm.change('issues')
    for(const order of [['unassigned','late','no_receiver'],['no_receiver','late','unassigned']]){
      w.vm.reset()
      w.vm.query.level=1
      for(const key of order)w.vm.handoffFilter(key)
      await flushPromises()
      expect(request.mock.lastCall[0].params).toMatchObject({unassigned:'1',stage:'late',no_receiver:'1',level:1})
    }
  }finally{w.unmount()}
})

const sync = () => shallowMount(ReviewSync,{ props:{ stores, selected:[3,7] },global })
beforeEach(()=>{request.mockReset()})
afterEach(()=>vi.useRealTimers())

it('applies authorized scope, discards stale results and never sends while browsing', async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0,badge:2}))
  const w=mount(SalesReviews,{global})
  await flushPromises()
  expect(request.mock.calls[1][0].params.stores).toBe('3,7')
  let resolve
  request.mockImplementationOnce(()=>new Promise(done=>{resolve=done}))
  w.vm.change('issues')
  w.vm.draft=[3]
  w.vm.apply()
  await flushPromises()
  resolve(ok({rows:[],count:70,badge:70}))
  await flushPromises()
  expect(w.vm.result.count).toBe(0)
  expect(request.mock.lastCall[0].params.stores).toBe('3')
  expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true)
  expect(w.text()).toContain('差评管理')
  w.unmount()
})

it('keeps a read-only shop in scope across offline retry and keyboard focus',async()=>{
  request.mockResolvedValueOnce(ok({stores:[stores[1]]})).mockRejectedValueOnce(new Error('网络中断'))
    .mockResolvedValue(ok({rows:[],count:0,badge:0}))
  const w=mount(SalesReviews,{global,attachTo:document.body})
  try{
    await flushPromises()
    expect(w.text()).toContain('只读')
    expect(w.text()).toContain('网络中断')
    const retry=w.findAll('button').find(b=>b.text()==='重试')
    retry.element.focus()
    expect(document.activeElement).toBe(retry.element)
    await retry.trigger('click')
    await flushPromises()
    expect(w.text()).not.toContain('网络中断')
    expect(request.mock.calls.slice(1).map(([c])=>c.params.stores)).toEqual(['7','7'])
    expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true)
  }finally{w.unmount()}
})

it('shows the recorded sample denominators and omits unknown historical averages',async()=>{
  const snapshot={action:'评分下降',store_count:1,sample_count:4,rule:{limits:{drop:0.3}},rows:[]}
  request.mockResolvedValueOnce(ok({...snapshot,facts:{samples:2,previous:2,drop:1.5,points:6,previous_points:9}}))
    .mockResolvedValueOnce(ok({...snapshot,facts:{samples:2,previous:2,drop:1.5}}))
    .mockResolvedValueOnce(ok({...snapshot,action:'差评率异常',facts:{count:1,samples:2}}))
  const w=mount(ReviewEvidence,{global,props:{event:1,stores:'3'},attachTo:document.body})
  try{
    await flushPromises()
    expect(document.body.textContent).toContain('均分 4.50')
    expect(document.body.textContent).toContain('均分 3.00')
    await w.setProps({event:2})
    await flushPromises()
    expect(document.body.textContent).not.toContain('均分')
    expect(document.body.textContent).toContain('下降 1.50 分')
    await w.setProps({event:3})
    await flushPromises()
    expect(document.body.textContent).toContain('差评 1 / 2 条 · 差评率 50.00%')
    expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true)
  }finally{w.unmount()}
})

it('loads assignment options on demand and rejects late options for a different review',async()=>{
  const row={id:1,manage:true,events:[],templates:[],images:[],issue:{state:'working',reasons:[]}}
  request.mockResolvedValueOnce(ok(row))
  const w=shallowMount(ReviewDetail,{global,props:{id:1}})
  await flushPromises()
  expect(request.mock.lastCall[0].params.roster).toBe('defer')
  let finish
  request.mockImplementationOnce(()=>new Promise(done=>{finish=done}))
  const pending=w.vm.loadStaff(true)
  expect(request.mock.lastCall[0].params).toMatchObject({review:1,roster:'only'})
  request.mockResolvedValueOnce(ok({...row,id:2}))
  await w.setProps({id:2})
  await flushPromises()
  finish(ok({staff:[{id:42}]}))
  await pending
  expect(w.vm.row.staff).toBeUndefined()
  request.mockResolvedValueOnce(ok({staff:[{id:12}]}))
  await w.vm.loadStaff(true)
  expect(w.vm.row.staff).toEqual([{id:12}])
  w.unmount()
})

it('renders a suggestion without a send action',async()=>{
  request.mockResolvedValue(ok({id:1,manage:true,suggestion:'Thanks',events:[],templates:[],images:[]}))
  const w=shallowMount(ReviewDetail,{global,props:{id:1}})
  await flushPromises()
  expect(w.vm.text).toBe('Thanks')
  expect(w.vm.submit).toBeUndefined()
  expect(request.mock.calls.map(([c])=>c.method)).toEqual(['get'])
  w.unmount()
})

it.each(['success','failed'])('polls queued and running jobs to %s once',async status=>{
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']})
  request.mockResolvedValueOnce(ok({task:4,state:'queued'}))
    .mockResolvedValueOnce(ok({status:'queued'})).mockResolvedValueOnce(ok({status:'running'}))
    .mockResolvedValueOnce(ok({status}))
  const w=sync()
  const pending=w.vm.run()
  await w.vm.run()
  await vi.advanceTimersByTimeAsync(5000)
  await pending
  expect(w.vm.jobs[0].status).toBe(status)
  expect(request.mock.calls.filter(([c])=>c.method==='post')).toHaveLength(1)
  expect(request).toHaveBeenCalledTimes(4)
  w.unmount()
})

it('reuses recent Lazada success without polling',async()=>{
  const last=new Date().toISOString()
  request.mockResolvedValue(ok({state:'reused',reused_at:last}))
  const w=sync()
  await w.vm.run()
  expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.calls[0][0].data).toEqual({reuse_recent:true})
  expect(w.vm.jobs[0].last).toBe(last)
  w.unmount()
})

it('isolates preview failures by store and retries without treating errors as eligibility',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValueOnce(ok({rows:[],count:0}))
    .mockResolvedValueOnce(ok({rows:[{id:1,fingerprint:'before'}]}))
    .mockRejectedValueOnce(new Error('untrusted response'))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.checked=stores.map((s,i)=>({...s,manage:true,store:s.id,id:i+1}))
  await w.vm.preview()
  expect(w.vm.batch.map(g=>g.eligible)).toEqual([1,0])
  expect(w.vm.batch[1].list[0].reason).toContain('预览失败')
  request.mockResolvedValueOnce(ok({rows:[{id:1,reason:'已变更'}]}))
    .mockResolvedValueOnce(ok({rows:[{id:2,fingerprint:'now'}]}))
  await w.vm.preview(true)
  expect(w.vm.batch.map(g=>g.eligible)).toEqual([0,1])
  expect(request.mock.calls.at(-2)[0].data.previous).toEqual({'1':'before'})
  expect(request.mock.lastCall[0].data.previous).toBeUndefined()
  expect(request.mock.calls.slice(2).every(([o])=>o.url.endsWith('/preview/'))).toBe(true)
  w.unmount()
})

it('separates read-only stores and requests only previews',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValueOnce(ok({rows:[],count:0}))
    .mockResolvedValueOnce(ok({rows:[{id:1,content:'Thank you'}]}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.checked=stores.map((s,i)=>({...s,store:s.id,id:i+1}))
  await w.vm.preview()
  expect(w.vm.batch.map(g=>g.eligible)).toEqual([1,0])
  expect(request.mock.lastCall[0].url).toMatch(/3\/preview\/$/)
  expect(request).toHaveBeenCalledTimes(3)
  w.unmount()
})


it('keeps the applied scope until query, clears incompatible shops and resets',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0}))
  const w=mount(SalesReviews,{global})
  await flushPromises()
  w.vm.draft=[3]
  await w.vm.$nextTick()
  expect(w.vm.pending).toBe(true)
  expect(w.vm.selected).toEqual([3,7])
  expect(w.text()).toContain('尚未查询')
  w.vm.platform='shopee'
  w.vm.platformChanged()
  expect(w.vm.draft).toEqual([])
  w.vm.apply()
  expect(w.vm.selected).toEqual([7])
  w.vm.reset()
  expect(w.vm.selected).toEqual([3,7])
  w.unmount()
})

it('preserves both draft fields on cancelled navigation',async()=>{
  request.mockResolvedValue(ok({id:1,manage:true,events:[],templates:[],images:[]}))
  const w=shallowMount(ReviewDetail,{global,props:{id:1}})
  await flushPromises()
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(false)
  w.vm.text='reply'
  w.vm.note='internal'
  expect(w.vm.mayLeave()).toBe(false)
  expect([w.vm.text,w.vm.note]).toEqual(['reply','internal'])
  confirm.mockRestore()
  w.unmount()
})


it('continues across the page boundary and shows exact deadline states',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValueOnce(ok({})).mockResolvedValueOnce(ok({rows:[{id:30}],count:31}))
    .mockResolvedValueOnce(ok({rows:[{id:31}],count:31}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.change('list')
  await flushPromises()
  w.vm.detail=30
  expect(w.vm.hasNextPage).toBe(true)
  await w.vm.nextReview()
  expect(w.vm.detail).toBe(31)
  expect(w.vm.page).toBe(2)
  const now=Date.now()
  w.vm.now=now
  expect([-59000,0,1000].map(ms=>w.vm.remaining({due:new Date(now+ms).toISOString()})))
    .toEqual(['超时不足1分钟','已到期','剩余不足1分钟'])
  w.unmount()
})


it('limits sync to the applied range and explains every exclusion',async()=>{
  const shops=[...stores,{id:8,platform:'tiktok',manage:true,name:'C'},{id:9,platform:'shopee',manage:true,name:'D'}]
  const w=shallowMount(ReviewSync,{global,props:{stores:shops,selected:[3,7,8]}})
  expect(w.vm.ids).toEqual([3])
  expect(w.vm.shops.map(s=>s.id)).toEqual([3])
  expect(w.vm.excluded.map(s=>s.id)).toEqual([7,8])
  expect(request).not.toHaveBeenCalled()
  w.unmount()
})

it('rejects late detail and statistics responses after switching scope',async()=>{
  let resolve
  request.mockImplementationOnce(()=>new Promise(done=>{resolve=done})).mockResolvedValue(ok({id:2,events:[]}))
  const detail=shallowMount(ReviewDetail,{global,props:{id:1}})
  await detail.setProps({id:2})
  await flushPromises()
  resolve(ok({id:1,events:[]}))
  await flushPromises()
  expect(detail.vm.row.id).toBe(2)
  detail.unmount()
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValueOnce(ok({rows:[],count:0}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  request.mockImplementationOnce(()=>new Promise(done=>{resolve=done})).mockResolvedValueOnce(ok({total:7}))
  w.vm.change('stats')
  w.vm.draft=[7]
  w.vm.apply()
  await flushPromises()
  resolve(ok({total:3}))
  await flushPromises()
  expect(w.vm.result.total).toBe(7)
  expect(w.vm.selected).toEqual([7])
  w.unmount()
})

it('renders the authorized initial overview without a second request',async()=>{
  request.mockResolvedValueOnce(ok({stores,overview:{total:5,badge:2}}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.lastCall[0].params.initial).toBe('1')
  expect(w.vm.pending).toBe(false)
  expect(w.vm.result.total).toBe(5)
  expect(w.vm.badge).toBe(2)
  w.unmount()
})

it('opens a 30-day overview and immediately scopes platform and shop clicks', async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0}))
  const w=mount(SalesReviews,{global})
  await flushPromises()
  const initial=request.mock.calls[1][0].params
  expect(initial.view).toBe('stats')
  expect(Date.parse(initial.end)-Date.parse(initial.start)).toBe(29*86400000)
  expect(w.findAll('[role=tab]')).toHaveLength(5)
  await w.get('[data-shop="3"]').trigger('click')
  expect(request.mock.lastCall[0].params.stores).toBe('3')
  await w.get('[data-platform="shopee"]').trigger('click')
  expect(request.mock.lastCall[0].params.stores).toBe('7')
  expect(w.vm.draft).toEqual([])
  w.vm.change('issues')
  expect(request.mock.lastCall[0].params.start).toBeUndefined()
  w.unmount()
})

it('searches authorized shops by code/name and clears only within platform until reset',async()=>{
  const options=[{...stores[0],name:'同名',site:'PH',code:'L09'},{...stores[1],name:'同名',site:'SG',code:'S08'},
    {...stores[0],id:9,name:'备用',code:'L10'}]
  request.mockResolvedValueOnce(ok({stores:options})).mockResolvedValue(ok({rows:[],count:0}))
  const w=mount(SalesReviews,{global})
  await flushPromises()
  const search=w.get('input[placeholder="搜索店铺编码或名称"]')
  await search.setValue('同名')
  expect(w.findAll('[data-shop]')).toHaveLength(2)
  await search.setValue('l09')
  expect(w.findAll('[data-shop]')).toHaveLength(1)
  expect(w.get('[data-shop="3"]').attributes('title')).toContain('L09 · 同名 · PH')
  w.vm.page=5
  await w.get('[data-shop="3"]').trigger('click')
  expect(request.mock.lastCall[0].params).toMatchObject({page:1,stores:'3'})
  await w.get('[data-platform="shopee"]').trigger('click')
  expect(w.text()).toContain('已清除不属于当前平台的店铺')
  expect(request.mock.lastCall[0].params.stores).toBe('7')
  await w.get('[data-platform="lazada"]').trigger('click')
  await w.get('[data-shop="9"]').trigger('click')
  w.vm.chooseShop(null)
  expect(request.mock.lastCall[0].params.stores).toBe('3,9')
  w.vm.reset()
  const last=request.mock.lastCall[0].params
  expect(last.stores).toBe('3,7,9')
  expect(Date.parse(last.end)-Date.parse(last.start)).toBe(29*86400000)
  w.unmount()
})

it('retains three selected stores on collapse, excludes read-only sync and applies inline filters',async()=>{
  const options=[...stores,{id:9,name:'C',manage:true,platform:'shopee'}]
  request.mockResolvedValueOnce(ok({stores:options})).mockResolvedValue(ok({rows:[],count:0}))
  const w=mount(SalesReviews,{global})
  await flushPromises()
  w.vm.change('list')
  await flushPromises()
  const button=text=>w.findAll('.scope-row button').find(b=>b.text()===text)
  await button('多选').trigger('click')
  for(const id of [3,7,9])await w.get('[data-shop="'+id+'"]').trigger('click')
  await button('退出多选').trigger('click')
  expect(w.vm.selected).toEqual([3,7,9])
  expect(w.get('.shop-summary').text()).toContain('已选 3 家')
  await button('5 星').trigger('click')
  await button('有视频').trigger('click')
  expect(request.mock.lastCall[0].params).toMatchObject({stores:'3,7,9',stars:5,content:'videos'})
  const dialog=shallowMount(ReviewSync,{props:{stores:options,selected:w.vm.selected},global})
  expect(dialog.vm.ids).toEqual([3,9])
  expect(dialog.vm.excluded.map(s=>s.id)).toEqual([7])
  dialog.unmount()
  w.unmount()
})


it('drills each overview card and each trend with no invented empty-day score',async()=>{
  const {default:ReviewStats}=await import('../src/views/sales-management/ReviewStats.vue')
  const day={date:'2026-12-25',total:2,good:1,valid:2,low:1,avg:4}
  const data={...day,open:4,overdue:2,trend:[day,{date:'2026-12-26',total:0,low:0}]}
  const w=mount(ReviewStats,{props:{data},global})
  for(const card of w.findAll('.metrics button'))await card.trigger('click')
  expect(w.emitted('drill').map(e=>e[0])).toEqual([{}, {metric:'valid'}, {metric:'good'}, {metric:'low'}, {stage:'open'}, {stage:'late'}])
  for(const mode of ['total','rate','avg']){
    w.vm.mode=mode
    await w.vm.$nextTick()
    expect(w.findAll('circle')).toHaveLength(mode==='total'?2:1)
    await w.get('circle').trigger('click')
    expect(w.emitted('drill').at(-1)[0]).toEqual({start:day.date,end:day.date,metric:mode==='total'?undefined:'valid'})
  }
  await w.setProps({data:{...data,trend:[{...day,stars:{1:1}},{date:'2026-12-26',stars:{}}]}})
  w.vm.mode='star1'
  await w.vm.$nextTick()
  expect(w.get('circle').attributes('aria-label')).toContain('1 星 · 1 条')
  await w.get('circle').trigger('keydown.enter')
  expect(w.emitted('drill').at(-1)[0]).toEqual({start:day.date,end:day.date,stars:1})
  await w.get('[data-history]').trigger('click')
  expect(w.emitted('history')).toHaveLength(1)
  expect(w.text()).toContain('查看指标公式')
  w.unmount()
})


it('restores retained drafts only for the authorized employee and review',async()=>{
  const open=async key=>{
    request.mockResolvedValueOnce(ok({id:1,manage:true,draft_key:key,events:[],templates:[],images:[]}))
    const w=shallowMount(ReviewDetail,{global,props:{id:1}})
    await flushPromises()
    return w
  }
  const a=await open('A:1')
  a.vm.note='memo'
  a.vm.text='reply'
  a.unmount()
  for(const key of ['B:1','A:2']){
    const b=await open(key)
    expect([b.vm.note,b.vm.text]).toEqual(['',''])
    b.unmount()
  }
  const restored=await open('A:1')
  expect([restored.vm.note,restored.vm.text]).toEqual(['memo','reply'])
  restored.unmount()
})

it('distinguishes failed, unauthorized and unmatched shops without expanding scope',async()=>{
  request.mockRejectedValueOnce(new Error('timeout')).mockResolvedValueOnce(ok({stores:[]}))
      .mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0}))
  const w=mount(SalesReviews,{global})
  await flushPromises()
  expect(w.text()).toContain('店铺列表加载失败')
  expect(w.text()).not.toContain('没有匹配的店铺')
  await w.vm.initialize()
  expect(w.text()).toContain('暂无授权店铺')
  expect(request).toHaveBeenCalledTimes(2)
  await w.vm.initialize()
  await w.get('[data-shop="3"]').trigger('click')
  w.vm.searchShop='nothing here'
  await flushPromises()
  expect(w.text()).toContain('没有匹配的店铺')
  expect(w.vm.selected).toEqual([3])
  expect(request.mock.lastCall[0].params.stores).toBe('3')
  w.unmount()
})

it('shows acceptance only after a receipt and measures queue separately',async()=>{
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']})
  let accept
  request.mockImplementationOnce(()=>new Promise(resolve=>{accept=resolve}))
    .mockResolvedValueOnce(ok({id:27,status:'success',created:'2026-01-01T00:00:00Z',
      finished:'2026-01-01T00:00:03Z',data:{started:'2026-01-01T00:00:01Z',added:0,read:2}}))
  const w=sync()
  const pending=w.vm.run()
  expect(w.vm.jobs[0].status).toBe('提交中')
  accept(ok({task:27,state:'queued'}))
  await flushPromises()
  expect(w.vm.jobs[0].task).toBe(27)
  await vi.advanceTimersByTimeAsync(801)
  await pending
  expect(w.vm.jobs[0]).toMatchObject({status:'success',wait:'1.00',runtime:'2.00',storeId:3})
  w.unmount()
})

it.each([true,false])('links only Feishu managers to the notification rules: %s',async admin=>{
  const card={routes:[],links:{},delivery:false,receivable:0}
  request.mockResolvedValue(ok({id:1,manage:true,manage_feishu:admin,events:[],templates:[],images:[],card}))
  const w=mount(ReviewDetail,{global,props:{id:1},attachTo:document.body})
  try{
    await flushPromises()
    const root=document.body.querySelector('.el-drawer')
    expect(root.textContent).toContain('未投递')
    expect(root.textContent).toContain('群通知及原卡片更新未启用')
    expect(!!root.querySelector('a[href="/integrations/feishu?tab=notification"]')).toBe(admin)
    if(!admin)expect(root.textContent).toContain('联系飞书管理员')
  }finally{w.unmount()}
})

it('retains multiple stores after single store settings and resets all open count',async()=>{
  request.mockImplementation(async({params:p})=>ok(!p.view?{stores}:p.view==='config'?{templates:[],rules:[],alerts:{}}:
    {count:p.stores==='3'?2:5,badge:5,rows:[]}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.change('issues')
  w.vm.multi=true
  w.vm.draft=[3,7]
  w.vm.apply()
  w.vm.change('templates')
  w.vm.draft=[3]
  w.vm.apply()
  await flushPromises()
  expect(w.vm.selected).toEqual([3])
  w.vm.change('issues')
  await flushPromises()
  expect(w.vm.selected).toEqual([3,7])
  w.vm.draft=[3]
  w.vm.apply()
  await flushPromises()
  expect([w.vm.badge,w.vm.count]).toEqual([5,2])
  w.vm.reset()
  await flushPromises()
  expect([w.vm.badge,w.vm.count]).toEqual([5,5])
  expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true)
  w.unmount()
})

it('assigns disjoint staff by store and preserves each conflict without replay',async()=>{
  request.mockImplementation(async({params:p,data})=>{
    if(data)return ok({rows:data.items.map(i=>i.id===2?{id:i.id,reason:'版本冲突'}:{id:i.id,state:'working'})})
    if(!p.view)return ok({stores:stores.map(s=>({...s,manage:true}))})
    if(p.view==='config')return ok({staff:[{id:p.store+100,name:'same'}]})
    return ok({count:3,badge:3,rows:[]})
  })
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.change('issues')
  await flushPromises()
  w.vm.checked=[3,3,7].map((store,i)=>({store,id:i+1,issue:{version:1}}))
  await w.vm.assignDialog()
  expect(w.vm.assigning.staff).toEqual([])
  for(const g of w.vm.assigning.groups)g.owner=g.staff[0].id
  await w.vm.assign()
  expect(w.vm.assigning.results.map(r=>r.reason || r.state)).toEqual(['working','版本冲突','working'])
  expect(request.mock.calls.filter(([o])=>o.method==='post').map(([o])=>o.data.owner)).toEqual([103,107])
  w.unmount()
})

it('retries only the failed store, preserving successful and unknown jobs',async()=>{
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']})
  const managed=[3,7,8].map(id=>({id,name:'S'+id,manage:true,platform:'shopee'}))
  let attempts=0
  request.mockImplementation(async({url,method,params})=>{
    if(method==='post'){
      if(url.endsWith('/8/sync/'))return ok({state:'unknown',task:8})
      if(url.endsWith('/7/sync/'))attempts++
      return ok({state:'queued',task:url.endsWith('/3/sync/')?3:7})
    }
    const failed=params.task===7 && attempts===1
    return ok({status:failed?'failed':'success',data:{reason:failed?'限流':'',read:1,added:0}})
  })
  const w=shallowMount(ReviewSync,{global,props:{stores:managed,selected:[3,7,8]}})
  let p=w.vm.run()
  await vi.advanceTimersByTimeAsync(900)
  await p
  const jobs=w.vm.jobs
  expect(jobs.map(j=>j.status)).toEqual(['success','failed','unknown'])
  await w.vm.retry(jobs[2])
  p=w.vm.retry(jobs[1])
  await vi.advanceTimersByTimeAsync(900)
  await p
  expect(w.vm.jobs.map(j=>j.status)).toEqual(['success','success','unknown'])
  expect(request.mock.calls.filter(([o])=>o.method==='post')).toHaveLength(4)
  expect(attempts).toBe(2)
  w.unmount()
})

it('drops checked rows and late A responses after three seconds across scopes',async()=>{
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']})
  request.mockImplementation(async({params:p})=>{
    if(!p.view)return ok({stores})
    if(p.stores==='3' || p.review===3)await new Promise(done=>setTimeout(done,3000))
    const store=Number(p.review || p.stores)
    return ok({id:store,store,rows:[{id:store,store}],count:store,badge:store,total:store})
  })
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.draft=[3]
  w.vm.apply()
  w.vm.change('list')
  w.vm.checked=[{id:3,store:3}]
  w.vm.detail=3
  w.vm.draft=[7]
  w.vm.apply()
  const d=shallowMount(ReviewDetail,{global,props:{id:3}})
  await d.setProps({id:7})
  await vi.advanceTimersByTimeAsync(3100)
  expect(w.vm.checked).toEqual([])
  expect(w.vm.detail).toBeNull()
  expect([w.vm.count,w.vm.badge,w.vm.result.rows[0].store,d.vm.row.id]).toEqual([7,7,7,7])
  expect(request.mock.calls.every(([o])=>o.method==='get')).toBe(true)
  w.unmount()
  d.unmount()
})

it('refreshes two views across timeout and remote resolution while retaining the draft',async()=>{
  vi.useFakeTimers({toFake:['setInterval','clearInterval','Date']})
  vi.setSystemTime(new Date('2026-12-28T01:00:00Z'))
  const due=new Date(Date.now()+5000).toISOString()
  let resolved=false
  request.mockImplementation(async({params:p})=>{
    if(!p.view)return ok({stores})
    const issue={state:resolved?'resolved':'working',version:resolved?2:1,due}
    const row={id:8,store:3,issue,manage:true,events:[],templates:[],draft_key:'temp'}
    if(p.view==='detail')return ok(row)
    const show=!resolved && Date.now()<Date.parse(due)
    return ok({count:+show,badge:resolved?0:1,now:new Date().toISOString(),rows:show?[row]:[]})
  })
  const w=shallowMount(SalesReviews,{global}), d=shallowMount(ReviewDetail,{global,props:{id:8}})
  await flushPromises()
  w.vm.change('issues')
  w.vm.query={stage:'soon'}
  w.vm.apply()
  await flushPromises()
  d.vm.note='unsaved'
  expect(w.vm.count).toBe(1)
  await vi.advanceTimersByTimeAsync(15100)
  expect(w.vm.count).toBe(0)
  expect(w.vm.remaining(d.vm.row.issue)).toContain('超时')
  resolved=true
  await vi.advanceTimersByTimeAsync(15100)
  expect([w.vm.badge,d.vm.row.issue.state,d.vm.note,d.vm.changed]).toEqual([0,'resolved','unsaved',true])
  w.unmount()
  d.unmount()
})

it('restores only a manageable failed shop and its Beijing history dates from logs',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  const failed={id:19,kind:'sync',store_id:3,status:'failed',data:{window:['2026-12-23T16:00:00Z','2026-12-26T16:00:00Z']}}
  expect(w.vm.canRecover({...failed,store_id:7})).toBe(false)
  expect(w.vm.canRecover({...failed,status:'unknown'})).toBe(false)
  expect(w.vm.canRecover(failed)).toBe(true)
  w.vm.sync=failed
  await flushPromises()
  const props=w.findComponent(ReviewSync).props()
  expect(props.selected).toEqual([3])
  const dialog=shallowMount(ReviewSync,{global,props})
  expect(dialog.vm.range).toEqual(['2026-12-24','2026-12-26'])
  expect(request.mock.calls.some(([o])=>o.method==='post')).toBe(false)
  request.mockResolvedValueOnce(ok({task:20,state:'success'}))
  await dialog.vm.run()
  expect(request.mock.calls.at(-1)[0].data).toEqual({start:'2026-12-24',end:'2026-12-26',retry:19})
  dialog.unmount()
  w.unmount()
})

it('keeps low-score sort, page, stores and range after a day and SKU drill',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0,badge:0}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.tab='products'
  w.vm.query={group:'spu',sort:'avg'}
  w.vm.page=3
  const range=[...w.vm.range]
  w.vm.drill({store_id:3,sku:'same',product:'p',start:range[1],end:range[1],stars:1})
  await flushPromises()
  expect(request.mock.calls.at(-1)[0].params).toMatchObject({view:'list',store_id:3,sku:'same',stars:1,start:range[1],end:range[1],page:1})
  const scroll=vi.spyOn(window,'scrollTo').mockImplementation(()=>{})
  try{await w.vm.back()}finally{scroll.mockRestore()}
  expect(request.mock.calls.at(-1)[0].params).toMatchObject({view:'stats',group:'spu',sort:'avg',page:3,stores:'3,7',start:range[0],end:range[1]})
  w.unmount()
})

it('opens Feishu alerts for the applied stores and checks routes without creating delivery jobs',async()=>{
  const issue={state:'working',owner_name:'运营',bound:true}
  const row={id:81,store:3,manage:true,name:'A',product:'P1',issue}
  request.mockImplementation(async({params:p})=>ok(!p.view?{stores}:p.view==='config'?{manage_feishu:true}:
    p.view==='detail'?{...row,card:{receivable:2,routes:[],links:{}}}:p.view==='issues'?{rows:[row],count:1}:{rows:[],count:0}))
  const w=mount(SalesReviews,{global,attachTo:document.body})
  try{
    await flushPromises()
    const entry=w.findAll('button').find(b=>b.text()==='飞书预警')
    expect(entry).toBeTruthy()
    await entry.trigger('click')
    await flushPromises()
    const center=w.findComponent({name:'ReviewAlerts'})
    expect(center.exists()).toBe(true)
    expect(request.mock.calls.some(([c])=>c.params.view==='issues' && c.params.stage==='all' && c.params.stores==='3,7' && !c.params.start)).toBe(true)
    await center.vm.filter('missing')
    expect(request.mock.lastCall[0].params).toMatchObject({no_receiver:'1',stage:'open'})
    await center.vm.preview(row)
    expect(center.vm.card.card.receivable).toBe(2)
    await center.vm.filter('resolved')
    expect(center.vm.card).toBeNull()
    expect(request.mock.lastCall[0].params.stage).toBe('resolved')
    center.vm.$emit('history','alert')
    await flushPromises()
    expect(request.mock.lastCall[0].params).toMatchObject({view:'logs',kind:'alert',stores:'3,7'})
    expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true)
  }finally{w.unmount()}
})

it('rejects read-only card access and drops a late card after switching the alert filter',async()=>{
  let resolve
  request.mockImplementation(({params:p})=>p.view==='detail'?new Promise(done=>{resolve=done}):Promise.resolve(ok({rows:[],count:0})))
  const {default:ReviewAlerts}=await import('../src/views/sales-management/ReviewAlerts.vue')
  const w=shallowMount(ReviewAlerts,{global,props:{shops:stores,remaining:()=>''}})
  await flushPromises()
  const row={id:5,store:3,manage:true}
  await w.vm.preview({...row,store:7})
  expect(resolve).toBeUndefined()
  const delayed=w.vm.preview(row)
  await w.vm.filter('late')
  resolve(ok({...row,card:{text:'stale'}}))
  await delayed
  expect(w.vm.card).toBeNull()
  request.mockResolvedValueOnce(ok({...row,store:7,card:{text:'wrong store'}}))
  await w.vm.preview(row)
  expect(w.vm.card).toBeNull()
  expect(w.vm.error).toContain('核对')
  expect(request.mock.calls.every(([c])=>c.method==='get')).toBe(true)
  w.unmount()
})

it('restores the scrolling SaaS workspace after opening a product or drilling into reviews',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0,badge:0}))
  const host=document.createElement('main')
  host.id='workspace-content'
  document.body.append(host)
  const w=shallowMount(SalesReviews,{global,attachTo:host})
  try{
    await flushPromises()
    host.scrollTop=670
    w.vm.showProduct({store_id:3,product:'P',sku:'S'})
    await flushPromises()
    expect(host.scrollTop).toBe(0)
    expect(w.vm.productPage).toMatchObject({stores:'3',key:{product:'P',sku:'S'}})
    await w.vm.closeProduct()
    expect(host.scrollTop).toBe(670)
    const initial=[...w.vm.selected]
    w.vm.shopProblems(3)
    await flushPromises()
    expect(w.vm.selected).toEqual([3])
    expect(w.vm.listParams()).toMatchObject({view:'stats',stores:'3',problems:'1'})
    host.scrollTop=380
    w.vm.showProduct({store_id:3,product:'P'})
    host.scrollTop=75
    w.vm.filterProduct({stores:'3',store_id:3,product:'P'})
    await flushPromises()
    await w.vm.back()
    expect(host.scrollTop).toBe(380)
    await w.vm.back()
    expect(host.scrollTop).toBe(670)
    expect(w.vm.selected).toEqual(initial)
    w.vm.drill({store_id:3,product:'P'})
    await flushPromises()
    host.scrollTop=20
    await w.vm.back()
    expect(host.scrollTop).toBe(670)
  }finally{w.unmount();host.remove()}
})

it('opens all-store defaults only with the independent grant and shows mixed delivery',async()=>{
  const shops=stores.map((s,i)=>({...s,manage:true,delivery:{manual:!i,weekly:true}}))
  request.mockResolvedValueOnce(ok({stores:shops,can_set_defaults:true,overview:{}}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  w.vm.change('templates')
  await flushPromises()
  expect(w.getComponent(ReviewConfig).props('defaultsOnly')).toBe(true)
  expect(w.text()).toContain('人工回复 1/2')
  expect(w.text()).toContain('飞书周报 2/2')
  expect(w.text()).toContain('仅预览')
  w.vm.setScopeData({stores:shops,can_set_defaults:false})
  await flushPromises()
  expect(w.findComponent(ReviewConfig).exists()).toBe(false)
  expect(w.get('el-empty-stub').attributes('description')).toContain('没有全局设置权限')
  w.unmount()
})

it('saves delivery alone without propagating unrelated global sections',async()=>{
  const cfg={templates:[],rules:[],alerts:{},delivery:{manual:false,auto:false,alert:false,timeout:false,daily:false,weekly:false},
    defaults_version:2,version:1,can_set_defaults:true,section_fields:{clock:['hours']}}
  request.mockResolvedValueOnce(ok(cfg))
  const w=mount(ReviewConfig,{props:{store:stores[0],stores,tab:'templates',defaultsOnly:true},global})
  await flushPromises()
  const prompt=vi.spyOn(ElMessageBox,'confirm').mockResolvedValue('confirm')
  try{
    expect(request.mock.lastCall[0].params.mode).toBe('defaults')
    const controls=w.findAll('.el-radio-group')
    expect(controls).toHaveLength(6)
    await controls[0].findAll('input')[1].setValue()
    expect(w.vm.dirty).toBe(true)
    request.mockResolvedValueOnce(ok({updated:0})).mockResolvedValueOnce(ok(cfg))
    await w.vm.submit(false)
    expect(request.mock.calls.at(-2)[0].data).toMatchObject({update_delivery:true,sections:[],delivery:{manual:true,auto:false}})
    expect(w.vm.dirty).toBe(false)
  }finally{prompt.mockRestore();w.unmount()}
})

it('refreshes a read-only scope after an authorized management grant',async()=>{
  const initial=stores.map(s=>({...s,manage:false,readonly_reason:'缺少管理商品评论权限'}))
  request.mockResolvedValueOnce(ok({stores:initial,overview:{}}))
  const w=shallowMount(SalesReviews,{global:{...global,stubs:{...global.stubs,
    ReviewConfig:{name:'ReviewConfig',props:ReviewConfig.props,template:'<slot name="scope"/>'}
  }}})
  await flushPromises()
  w.vm.change('templates')
  await flushPromises()
  expect(w.text()).toContain('缺少管理商品评论权限')
  expect(w.findComponent(ReviewConfig).exists()).toBe(false)
  request.mockResolvedValueOnce(ok({stores:stores.map(s=>({...s,manage:true})),can_set_defaults:true}))
  await w.vm.recheckAccess()
  await flushPromises()
  expect(w.getComponent(ReviewConfig).props('defaultsOnly')).toBe(true)
  expect(w.text()).toContain('可管理 2 / 2')
  w.unmount()
})

it('records a receipt check without retrying delivery or reply',async()=>{
  request.mockResolvedValueOnce(ok({stores})).mockResolvedValue(ok({rows:[],count:0}))
  const w=shallowMount(SalesReviews,{global})
  const prompt=vi.spyOn(ElMessageBox,'prompt').mockRejectedValueOnce('cancel').mockResolvedValue({value:'核对记录'})
  try{
    await flushPromises()
    for(const [id,kind] of [[-42,'reply'],[24,'delivery']]){
      await w.vm.checkReceipt({id,kind,store_id:3})
      if(id<0)expect(request.mock.calls.some(([o])=>o.method==='post')).toBe(false)
    }
    const posts=request.mock.calls.map(([o])=>o).filter(o=>o.method==='post')
    expect(posts).toHaveLength(1)
    expect(posts[0].url).toContain('/3/check-receipt/')
    expect(posts[0].data).toEqual({id:24,kind:'delivery',note:'核对记录'})
  }finally{prompt.mockRestore();w.unmount()}
})

it('requires an explicit export grant for every selected store before confirmation',async()=>{
  request.mockResolvedValueOnce(ok({stores:[{...stores[0],can_export:true},stores[1]]}))
    .mockResolvedValue(ok({rows:[],count:1}))
  const w=shallowMount(SalesReviews,{global})
  await flushPromises()
  const confirm=vi.spyOn(ElMessageBox,'confirm').mockRejectedValue('cancel')
  try{
    for(const ids of [[],[3,7],[3,99]]){
      w.vm.selected=ids
      await w.vm.exportCurrent()
      expect(confirm).not.toHaveBeenCalled()
    }
    w.vm.selected=[3]
    await w.vm.exportCurrent()
    expect(confirm).toHaveBeenCalledOnce()
  }finally{confirm.mockRestore();w.unmount()}
})

it('keeps clock fields separate from reply templates without losing the draft',async()=>{
  const cfg={templates:[],rules:[],alerts:{hours:[2,4,8,8]},version:1,defaults_version:2,can_set_defaults:true,section_fields:{clock:['hours']}}
  request.mockResolvedValueOnce(ok(cfg))
  const w=mount(ReviewConfig,{props:{store:stores[0],stores,tab:'templates',defaultsOnly:true,navigate:true},global})
  try{
    await flushPromises()
    expect(w.findAll('nav [aria-pressed]')).toHaveLength(6)
    expect(w.find('[data-area="reply"]').exists()).toBe(true)
    const clock=w.findAll('nav button').find(b=>b.text().startsWith('处理时限'))
    await clock.trigger('click')
    expect(w.emitted('section').at(-1)).toEqual(['alerts'])
    await w.setProps({tab:'alerts'})
    expect(w.find('[data-area="clock"]').exists()).toBe(true)
    expect(w.find('[data-area="reply"]').exists()).toBe(false)
    expect(w.find('[data-area="notice"]').exists()).toBe(false)
    w.vm.cfg.alerts.hours[0]=6
    await w.setProps({tab:'templates'})
    expect(w.vm.cfg.alerts.hours[0]).toBe(6)
    expect(w.vm.dirty).toBe(true)
  }finally{w.unmount()}
})

it('keeps the same product and score source on all four detail tabs',async()=>{
  const period={avg:4,valid:2}
  request.mockResolvedValueOnce(ok({products:{rows:[{code:'test-sku',variants:[]}]},valid:2,low:1,
    lifetime:period,week:period,month:period,by_platform:[],comparison:[],trend:[],topics:{},keywords:{}}))
  const w=shallowMount(ReviewProduct,{props:{scope:{stores:'3',range:['2026-12-01','2026-12-30'],key:{product:'test-sku'}}},global})
  try{
    await flushPromises()
    for(const tab of ['商品概览','评价分析','买家评价','差评与售后']){
      if(tab==='买家评价'||tab==='差评与售后')request.mockResolvedValueOnce(ok({rows:[],total:0}))
      w.vm.change(tab)
      await flushPromises()
      const summary=w.get('.persistent-summary').text()
      expect(summary).toContain('test-sku')
      expect(summary).toContain('已同步评价加权')
      expect(summary).toContain('50.0%')
      expect(w.find('.comparison-grid').exists()).toBe(tab==='评价分析')
    }
  }finally{w.unmount()}
})

it('drills the newest seven nonempty product dates without mutating the full series',async()=>{
  const trend=Array.from({length:10},(_,i)=>({date:'2026-12-'+(10+i),total:i===8?0:1}))
  const period={avg:4,valid:9}
  request.mockResolvedValueOnce(ok({products:{rows:[]},trend,comparison:[],by_platform:[],lifetime:period,week:period,month:period}))
  const w=shallowMount(ReviewProduct,{props:{scope:{stores:'3',range:['2026-12-01','2026-12-30'],key:{product:'A'}}},global})
  try{
    await flushPromises()
    expect(w.vm.recentDates.map(r=>r.date.slice(-2))).toEqual(['19','17','16','15','14','13','12'])
    expect(w.vm.data.trend.map(r=>r.total)).toEqual([1,1,1,1,1,1,1,1,0,1])
    request.mockResolvedValueOnce(ok({rows:[],count:0}))
    const {date}=w.vm.recentDates[0]
    w.vm.change('买家评价',{start:date,end:date,stars:2})
    await flushPromises()
    expect(request.mock.calls.at(-1)[0].params).toMatchObject({product:'A',stores:'3',start:date,end:date,stars:2,page:1})
    request.mockResolvedValueOnce(ok({rows:[],count:0}))
    await w.get('select[aria-label="评价媒体"]').setValue('videos')
    await flushPromises()
    expect(request.mock.lastCall[0].params).toMatchObject({view:'list',content:'videos',start:date,end:date,product:'A',page:1})
  }finally{w.unmount()}
})

it.each([
  [{value:4.57,source:'已同步评价加权',at:null},'系统累计评分','4.57'],
  [{value:4.8,source:'shopee',at:'2026-12-29T04:00:00Z'},'平台累计评分','4.80'],
  [{value:null,source:'已同步评价加权',at:null},'系统累计评分','—']
])('uses the actual rating source for %o',async(rating,label,score)=>{
  const period={avg:rating.at?4.57:rating.value,valid:rating.value==null?0:10}
  request.mockResolvedValueOnce(ok({rating,products:{rows:[]},trend:[],comparison:[],by_platform:[],lifetime:period,week:period,month:period}))
  const w=shallowMount(ReviewProduct,{props:{scope:{stores:'3',range:['2026-12-01','2026-12-30'],key:{product:'A'}}},global})
  try{
    await flushPromises()
    const summary=w.get('.scores article')
    expect(summary.text()).toContain(label)
    expect(summary.get('strong').text()).toBe(score)
  }finally{w.unmount()}
})
