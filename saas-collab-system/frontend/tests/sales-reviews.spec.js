import { shallowMount, flushPromises } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import SalesReviews from '../src/views/sales-management/SalesReviews.vue'

const request = vi.hoisted(() => vi.fn())
vi.mock('../src/api/request', () => ({ requestApi: request }))

it('loads only the selected store and never submits a reply while browsing', async () => {
  request.mockResolvedValueOnce({ success: true, data: { stores: [
    { id: 7, platform: 'shopee', name: 'A' }, { id: 9, platform: 'tiktok', name: 'B' }
  ] } }).mockResolvedValue({ success: true, data: { rows: [], count: 0, manage: false, settings: null } })
  const wrapper = shallowMount(SalesReviews, { global: { directives: { loading: () => {} } } })
  expect(wrapper.vm.date('2026-12-20T16:00:00Z')).toContain('2026/12/21')
  await flushPromises()
  expect(request.mock.calls[1][0].url).toBe('/api/internal/sales-management/reviews/7/')
  expect(wrapper.vm.manage).toBe(false)
  wrapper.vm.platform = 'tiktok'
  wrapper.vm.switchStore(9)
  await flushPromises()
  expect(request).toHaveBeenCalledTimes(2)
  expect(request.mock.calls.every(([config]) => config.method === 'get')).toBe(true)
  expect(wrapper.html()).toContain('暂不可同步或回复')
  wrapper.unmount()
})

it('requires confirmation for a suggested reply and sends it only once', async () => {
  request.mockReset()
  const data = { rows: [], count: 0, manage: true, settings: { templates: [], rules: [], auto_enabled: false } }
  request.mockResolvedValueOnce({ success: true, data: { stores: [{ id: 3, platform: 'lazada', name: 'B' }] } })
    .mockResolvedValueOnce({ success: true, data })
    .mockResolvedValueOnce({ success: true, data: { status: 'sent' } })
    .mockResolvedValue({ success: true, data })
  const wrapper = shallowMount(SalesReviews, { global: { directives: { loading: () => {} } } })
  await flushPromises()
  wrapper.vm.openReply({ id: 19, stars: 4, suggested: 'Thanks' })
  expect(wrapper.vm.content).toBe('Thanks')
  expect(request).toHaveBeenCalledTimes(2)
  const payload = { id: 19, content: 'Thanks!' }
  await Promise.all([wrapper.vm.submit('reply', payload), wrapper.vm.submit('reply', payload)])
  expect(request.mock.calls.filter(([c]) => c.method === 'post')).toEqual([[
    { method: 'post', url: '/api/internal/sales-management/reviews/3/reply/', data: payload }
  ]])
  wrapper.unmount()
})

it.each(['已同步 0 条', '同步未完成'])('polls through queue and running states until %s', async status => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  request.mockReset()
  const page = status => ({ success: true, data: { status, manage: true, rows: [], settings: { rules: [], templates: [] } } })
  request.mockResolvedValueOnce({ success: true, data: { stores: [{ id: 3, platform: 'lazada' }] } })
    .mockResolvedValueOnce(page('已同步 1 条')).mockResolvedValueOnce({ success: true })
    .mockResolvedValueOnce(page('已同步 1 条')).mockResolvedValueOnce(page('同步中')).mockResolvedValue(page(status))
  const wrapper = shallowMount(SalesReviews, { global: { directives: { loading: () => {} } } })
  try {
    await flushPromises()
    await wrapper.vm.submit('sync')
    await flushPromises()
    await wrapper.vm.submit('sync')
    await vi.advanceTimersByTimeAsync(5000)
    expect(wrapper.vm.result.status).toBe(status)
    expect(request.mock.calls.filter(([c]) => c.method === 'post')).toHaveLength(1)
    expect(request).toHaveBeenCalledTimes(6)
  } finally {
    wrapper.unmount()
    vi.useRealTimers()
  }
})

it('shows the recent Lazada result without polling or queuing another task', async () => {
  request.mockReset()
  const last_sync = '2026-12-26T07:07:09Z'
  const page = { success: true, data: { last_sync, status: '已同步 0 条', manage: true, rows: [], settings: { rules: [], templates: [] } } }
  request.mockResolvedValueOnce({ success: true, data: { stores: [{ id: 3, platform: 'lazada' }] } })
    .mockResolvedValueOnce(page).mockResolvedValueOnce({ success: true, data: { reused_at: last_sync } })
    .mockResolvedValue(page)
  const wrapper = shallowMount(SalesReviews, { global: { directives: { loading: () => {} } } })
  await flushPromises()
  await wrapper.vm.submit('sync')
  await flushPromises()
  expect(wrapper.vm.syncing).toBe(false)
  expect(request.mock.calls[2][0].data).toEqual({ reuse_recent: true })
  expect(wrapper.vm.result.last_sync).toBe(last_sync)
  wrapper.unmount()
})
