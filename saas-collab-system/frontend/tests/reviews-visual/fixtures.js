const stores = [{ id: 3, code: 'L9', platform: 'lazada', site: 'PH', name: 'Test', manage: true }]
const rows = [1, 2, 3].map(id => ({
  id, store: 3, name: 'Test', site: 'PH', platform: 'lazada', stars: 4,
  posted: '2026-12-30T01:00:00Z', product: 'A', sku: 'B', title: 'Sample '.repeat(20),
  text: 'Short review', images: [], videos: [], manage: true, replied: false
}))
const period = { valid: 3, avg: 4 }
const stats = {
  ...period, total: 3, good: 3, low: 0, open: 0, overdue: 0, lifetime: period, week: period, month: period,
  by_platform: [], by_store: [], comparison: [], trend: [], topics: {}, keywords: {}, abnormal: [],
  products: { count: 1, rows: [{ ...period, total: 3, title: 'Sample', shop_key: 3, product_key: 'A', variants: [] }] }
}

export async function requestApi({ method, params }) {
  if (method !== 'get') throw Error('Visual tests are read-only')
  const list = { rows, count: rows.length, reply_counts: { denominator: 3, open: 3, sent: 0, restricted: 0, unknown: 0 } }
  const events=['新增差评','严重投诉','集中差评','持续差评','差评率异常','低评分','评分下降','同类投诉']
  const config={
    section_fields:{base:["sync_minutes"]},can_set_defaults:true, version:1, defaults_version:1, templates:[], rules:[], staff:[],
    events, channel_events:[...events,'即将超时','到期升级','日报','周报'], sync_minutes:10,
    alerts:{stars:[1,2],good:[4,5],channels:['internal'],negative:[],severe:[],recipients:[],
      topic_rules:{质量:['broken']},product_limits:{},hours:[2,4,8,8],severe_hours:1,report_scopes:['store']}
  }
  const views = { stats, product: stats, list, detail: rows[0], issues: {...list,badge:3,handoff:{actual:0,legacy:3,elapsed24:1}}, config }
  return { success: true, data: params.view ? views[params.view] : { stores, overview: stats, can_set_defaults:true } }
}
export function downloadApiFile() { throw Error('No exports in visual tests') }
