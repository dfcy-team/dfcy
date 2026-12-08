import { beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import InventoryAgeTurnover from '../src/views/inventory/InventoryAgeTurnover.vue';
import { fetchInventoryAgeTurnover, exportInventoryAgeTurnover } from '../src/api/inventoryAgeTurnover';

vi.mock('../src/api/inventoryAgeTurnover', () => ({
  fetchInventoryAgeTurnover: vi.fn(), exportInventoryAgeTurnover: vi.fn()
}));

const payload = { rows: [{ key: 'a', sku_code: 'SKU-A', product_name: '测试商品', on_hand: 4, available: 3, age: { status: 'estimated', average_days: 30, oldest_days: 200, over180_units: 1, unknown_units: 0, batches: [{ inbound_id: 1, inbound_date: '2026-01-01', remaining_units: 4, age_days: 200 }] }, turnover: { status: 'available', days: 90, average_inventory: 3, daily_sales: 1 }, forecast: { status: 'available', days: 40, available_inventory: 480, weighted_daily_sales: 12, windows: { '7': 84, '15': 180, '30': 360 } } }], summary: { on_hand: 4, over180_units: 1, slow_units: 1, unknown_units: 0, excluded_units: 2, excluded_skus: [{ sku_code: 'X', units: 2 }] }, total: 1, page: 1, page_size: 20, options: { countries: [{ code: 'PH', name: '菲律宾' }], warehouses: [{ id: 2, name: '马尼拉仓', country_code: 'PH' }] }, as_of: '2026-12-03', scope: { age: 'warehouse', turnover: 'country' } };

describe('库龄与周转分析', () => {
  beforeEach(() => { vi.clearAllMocks(); fetchInventoryAgeTurnover.mockResolvedValue({ success: true, data: payload }); });

  it('加载服务端数据，切换历史窗口触发查询并展开双口径依据', async () => {
    const wrapper = mount(InventoryAgeTurnover);
    await flushPromises();
    expect(fetchInventoryAgeTurnover).toHaveBeenCalledWith(expect.objectContaining({ days: 30, page: 1, page_size: 20 }));
    expect(wrapper.text()).toContain('4 件');
    expect(wrapper.text()).toContain('40天');
    expect(wrapper.text()).not.toContain('360天');
    const buttons = wrapper.findAll('button');
    await buttons.find(b => b.text() === '近30天').trigger('click');
    await flushPromises();
    expect(fetchInventoryAgeTurnover).toHaveBeenLastCalledWith(expect.objectContaining({ days: 30 }));
    await wrapper.find('.disclosure').trigger('click');
    expect(wrapper.text()).toContain('入库批次（估算）');
    expect(wrapper.text()).toContain('实际平均日净销量');
    expect(wrapper.text()).toContain('40天');
    expect(wrapper.text()).toContain('360件');
  });

  it('显示错误与空态，提供排除清单和导出入口', async () => {
    fetchInventoryAgeTurnover.mockResolvedValueOnce({ success: false, message: '服务暂不可用' });
    const wrapper = mount(InventoryAgeTurnover);
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain('服务暂不可用');
    fetchInventoryAgeTurnover.mockResolvedValueOnce({ success: true, data: { ...payload, rows: [], total: 0 } });
    await wrapper.get('[role="alert"] button').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toContain('暂无符合条件的库存记录');
    await wrapper.get('.report footer button').trigger('click');
    expect(wrapper.text()).toContain('SKU');
    expect(exportInventoryAgeTurnover).not.toHaveBeenCalled();
  });

  it('显示数据截止和计算时间；刷新失败时保留最近成功结果', async () => {
    fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...payload,data_as_of:'2026-12-02T00:00:00Z',generated_at:'2026-12-03T01:00:00Z',refresh:{status:'fresh',stale:false,scheduled_every_minutes:60}}});
    const wrapper=mount(InventoryAgeTurnover);await flushPromises();
    expect(wrapper.text()).toContain('数据已更新');
    expect(wrapper.text()).toContain('库存快照截至 2026/12/2');
    expect(wrapper.text()).toContain('计算完成 2026/12/3');
    fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...payload,rows:payload.rows,refresh:{status:'failed',stale:true,scheduled_every_minutes:60}}});
    await wrapper.get('form').trigger('submit');await flushPromises();
    expect(wrapper.text()).toContain('自动更新失败');
    expect(wrapper.text()).toContain('测试商品');
  });

  it('首次加载失败但服务端提供最近成功快照时仍展示其数据', async () => {
    fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...payload,refresh:{status:'failed',stale:true,scheduled_every_minutes:60}}});
    const wrapper=mount(InventoryAgeTurnover);await flushPromises();
    expect(wrapper.text()).toContain('自动更新失败');
    expect(wrapper.text()).toContain('测试商品');
  });
});

it('首次202计算中自动轮询，离开页面停止轮询', async () => {
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
  try {
    fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,code:'REPORT_BUILDING',data:{pending:true,retry_after:3}}).mockResolvedValue({success:true,data:payload});
    const wrapper=mount(InventoryAgeTurnover);await flushPromises();
    expect(wrapper.text()).toContain('报表首次计算中');
    await vi.advanceTimersByTimeAsync(3000);await flushPromises();
    expect(wrapper.text()).toContain('40天');
    const count=fetchInventoryAgeTurnover.mock.calls.length;
    wrapper.unmount();await vi.advanceTimersByTimeAsync(10000);
    expect(fetchInventoryAgeTurnover.mock.calls.length).toBe(count);
  } finally {vi.useRealTimers();}
});

it('已展示快照在后台刷新时保留并轮询到新计算结果', async () => {
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
  try {
    fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...payload,generated_at:'2026-12-03T01:00:00Z',refresh:{status:'refreshing',stale:true,scheduled_every_minutes:60}}}).mockResolvedValueOnce({success:true,data:{...payload,rows:[{...payload.rows[0],product_name:'刷新后商品'}],generated_at:'2026-12-03T02:00:00Z',refresh:{status:'fresh',stale:false,scheduled_every_minutes:60}}});
    const wrapper=mount(InventoryAgeTurnover);await flushPromises();
    expect(wrapper.text()).toContain('后台正在更新');expect(wrapper.text()).toContain('测试商品');
    await vi.advanceTimersByTimeAsync(3000);await flushPromises();
    expect(wrapper.text()).toContain('刷新后商品');expect(wrapper.text()).toContain('数据已更新');
    wrapper.unmount();
  } finally {vi.useRealTimers();}
});

it('切换窗口遇到冷202时清除其他窗口旧结果', async () => {
  vi.useFakeTimers({toFake:['setTimeout','clearTimeout']});
  try {
    fetchInventoryAgeTurnover.mockResolvedValueOnce({success:true,data:{...payload,generated_at:'2026-12-03T01:00:00Z'}})
      .mockResolvedValueOnce({success:true,code:'REPORT_BUILDING',data:{pending:true,retry_after:3}});
    const wrapper=mount(InventoryAgeTurnover);await flushPromises();
    expect(wrapper.text()).toContain('测试商品');
    await wrapper.get('button').trigger('click');
    const window90=wrapper.findAll('button').find(button=>button.text()==='近90天');
    await window90.trigger('click');await flushPromises();
    expect(wrapper.text()).not.toContain('测试商品');
    expect(wrapper.text()).toContain('报表首次计算中');
    wrapper.unmount();
  } finally {vi.useRealTimers();}
});

// V667 displays observed values while retaining partial coverage provenance.
it('shows an available partial-window value without labelling it complete', async () => {
  fetchInventoryAgeTurnover.mockResolvedValue({success:true,data:{...payload,rows:[{
    ...payload.rows[0],age:{status:'estimated',oldest_days:20,average_days:20},
    turnover:{status:'partial',days:60,coverage_complete:false,covered_days:29,days_in_period:30},
  }]}});
  const wrapper=mount(InventoryAgeTurnover);await flushPromises();
  expect(wrapper.text()).toContain('60天');
  expect(wrapper.text()).toContain('部分记录');
  wrapper.unmount();
});
