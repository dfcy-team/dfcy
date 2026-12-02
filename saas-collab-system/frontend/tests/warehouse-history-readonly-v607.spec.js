import { flushPromises, mount } from '@vue/test-utils';
import { beforeEach, describe, expect, it, vi } from 'vitest';
const api = vi.hoisted(() => ({ fetchHistorySyncBatches: vi.fn() }));
vi.mock('../src/api/integrations', () => api);
import Panel from '../src/components/WarehouseHistorySummary.vue';
const box = { props: ['title'], template: '<section>{{ title }}<slot /></section>' };
const stubs = { ElDialog: box, ElAlert: box, ElButton: box, ElTable: box, ElTableColumn: true };
const response = id => ({ success: true, data: {
  kind: 'warehouse_history', job: { id }, window: { start_date: '2026-11-01', end_date: '2026-11-30', timezone: 'Asia/Shanghai' },
  execution_mode: 'night', is_enabled: false, order_limit: 10, budget_seconds: 20,
  discovery: { last_pk: 5, scan_exhausted: false, blocked_in_pass: 1 }, runs: [], coverage_certified: false
} });
beforeEach(() => vi.resetAllMocks());
describe('warehouse history readonly summary', () => {
  it('waits for opening and only reads the pinned job summary', async () => {
    api.fetchHistorySyncBatches.mockResolvedValue(response(7));
    const w = mount(Panel, { props: { modelValue: false, job: { id: 7 } }, global: { stubs } });
    expect(api.fetchHistorySyncBatches).not.toHaveBeenCalled();
    await w.setProps({ modelValue: true }); await flushPromises();
    expect(api.fetchHistorySyncBatches).toHaveBeenCalledExactlyOnceWith({ sync_job_id: 7, view: 'warehouse_history' });
    expect(w.text()).toContain('任务 #7'); expect(w.text()).toContain('扫描耗尽不代表全月补齐');
    expect(w.text()).not.toContain('创建批次'); w.unmount();
  });
  it('ignores late responses from a previously selected task', async () => {
    let finishOld;
    api.fetchHistorySyncBatches.mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve; })).mockResolvedValueOnce(response(8));
    const w = mount(Panel, { props: { modelValue: true, job: { id: 7 } }, global: { stubs } });
    await w.setProps({ job: { id: 8 } }); await flushPromises(); expect(w.text()).toContain('任务 #8');
    finishOld(response(7)); await flushPromises(); expect(w.text()).toContain('任务 #8'); expect(w.text()).not.toContain('任务 #7'); w.unmount();
  });
  it('rejects an unrelated generic batch response instead of treating it as coverage', async () => {
    api.fetchHistorySyncBatches.mockResolvedValue({ success: true, data: { batches: [] } });
    const w = mount(Panel, { props: { modelValue: true, job: { id: 7 } }, global: { stubs } }); await flushPromises();
    expect(w.text()).toContain('读取失败'); expect(w.text()).not.toContain('任务 #7'); w.unmount();
  });
});
