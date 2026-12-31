import { requestApi } from '../../api/request'
import { ElMessage } from 'element-plus'

const base = '/api/internal/sales-management/reviews/'
async function call(options) {
  try {
    const r = await requestApi(options)
    if (!r.success) throw new Error(r.message || '操作失败')
    return r.data
  } catch (error) {
    ElMessage.error(error.message)
    throw error
  }
}
export const deliveryLabels = {manual:'人工回复',auto:'自动回复',alert:'飞书差评预警',timeout:'飞书超时提醒',daily:'飞书日报',weekly:'飞书周报'}
export const get = params => call({ method: 'get', url: base, params })
export const post = (id, action, data) => call({ method: 'post', url: base + id + '/' + action + '/', data })
export const date = (offset = 0) => new Date(Date.now() + 28800000 - offset * 86400000).toISOString().slice(0, 10)
export const beijingMinute = value => value && Number.isFinite(Date.parse(value))
  ? new Date(Date.parse(value)+8*3600000).toISOString().slice(0,16).replace('T',' ') : '—'
export const stamp = value => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '—'
export const levels = ['', '紧急', '高优先', '普通', '关键词']
export const stages = { open: '未解决', late: '已超时', late24: '达到升级时限', backlog: '待扫描', soon: '即将超时', unassigned: '待分配', working: '跟进中', checking: '待复核', resolved: '已解决', all: '全部' }
export const actions = { assign: '分配 / 转交', note: '内部备注', submit: '提交复核', return: '退回', resolve: '解决', reopen: '重开' }
export const allowed = { unassigned: ['assign','note'], working: ['assign','note','submit','resolve'], checking: ['assign','note','return','resolve'], resolved: ['reopen'] }
export const kinds = { delivery:'飞书投递', receipt:'回执核查', translation:'翻译缓存', scan_error:'商品预警重算失败', source:'入库记录',mapping:'规格关联',removed:'平台删除',rating:'累计评分快照',report:'汇总预览',export:'导出',revision:'原评变更',product_alert:'商品异常预览', sync: '同步', issue: '差评', alert: '预警预览', config: '配置', reply: '回复' }
export const states = { unattempted:'未通知 · 尚未尝试', sent:'已回复', rejected:'平台拒绝', pending:'待核实', queued:'排队中', running:'同步中', unknown:'结果待核实', success:'已完成', failed:'失败', skipped:'已跳过', reused:'复用五分钟内成功结果', preview:'仅预览', saved:'已保存', ...stages }
