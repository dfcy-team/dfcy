import { shallowMount, flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi, beforeEach, afterEach } from 'vitest'
import ElementPlus from 'element-plus'
import SalesReviews from '../src/views/sales-management/SalesReviews.vue'
import ReviewSync from '../src/views/sales-management/ReviewSync.vue'
import ReviewDetail from '../src/views/sales-management/ReviewDetail.vue'

const request = vi.hoisted(() => vi.fn())
vi.mock('../src/api/request', () => ({ requestApi: request }))
const ok = data => ({ success: true, data })
const stores = [{ id:3, platform:'lazada', manage:true, name:'A' }, { id:7, platform:'shopee', manage:false, name:'B' }]
const global = { plugins:[ElementPlus] }
const sync = () => shallowMount(ReviewSync,{ props:{ stores, selected:[3,7] },global })
beforeEach(()=>request.mockReset())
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
