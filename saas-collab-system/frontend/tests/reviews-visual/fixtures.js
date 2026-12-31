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
  const views = { stats, product: stats, list, detail: rows[0], issues: list }
  return { success: true, data: params.view ? views[params.view] : { stores, overview: stats } }
}
export function downloadApiFile() { throw Error('No exports in visual tests') }
