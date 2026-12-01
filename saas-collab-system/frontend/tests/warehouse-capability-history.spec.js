import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { reactive } from 'vue';
import Matrix from '../src/components/WarehouseCapabilityMatrix.vue';

const api = vi.hoisted(() => ({ fetch: vi.fn(), check: vi.fn() }));
const route = reactive({ query: { warehouse_id: '7' } });
vi.mock('../src/api/integrations', () => ({ fetchWarehouseAuthorizations: api.fetch, checkJifengWarehouse: api.check }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ hasPermission: () => true }) }));
vi.mock('vue-router', () => ({ useRoute: () => route, useRouter: () => ({ push: vi.fn() }) }));

const row = (id, status = 'active') => ({ id, status, warehouse_name: '合成仓', warehouse_code: 'TEST', config_name: '合成配置', external_warehouse_code: 'TEST-A', read_enabled: true, validation_status: 'verified', provider: 'jifeng_wms', oauth_token_available: true, integration_config_id: 47 });
const good = results => ({ success: true, data: { results, count: results.length } });
let wrapper;
beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  api.fetch.mockReset(); api.check.mockReset();
  api.fetch.mockResolvedValue(good([row(9)]));
});
afterEach(() => { wrapper?.unmount(); vi.unstubAllGlobals(); });

it('默认在服务器分页查询有效授权，历史可查且不调用任何检查操作', async () => {
  wrapper = mount(Matrix); await flushPromises();
  expect(api.fetch).toHaveBeenLastCalledWith({ page: 1, page_size: 20, status: 'active', warehouse_id: '7' });
  api.fetch.mockResolvedValue(good([row(7, 'revoked'), row(9)]));
  await wrapper.find('[aria-label="仓库授权记录"]').setValue(''); await flushPromises();
  expect(api.fetch).toHaveBeenLastCalledWith({ page: 1, page_size: 20, warehouse_id: '7' });
  expect(wrapper.findAll('.el-table__body tbody tr')).toHaveLength(2);
  const buttons = wrapper.findAll('.el-table__body tbody tr')[0].findAll('button');
  expect(buttons.find(b => b.text() === '只读检查').attributes('disabled')).toBeDefined();
  expect(api.check).not.toHaveBeenCalled();
});

it('实际表格11列与表头一一对应，不将仓库编码渲染到授权状态列', async () => {
  wrapper = mount(Matrix); await flushPromises();
  const headers = wrapper.findAll('.el-table__header thead th').map(c => c.text());
  const cells = wrapper.findAll('.el-table__body tbody tr')[0].findAll('td').map(c => c.text());
  expect(headers).toHaveLength(11); expect(cells).toHaveLength(headers.length);
  expect(cells[headers.indexOf('接入配置')]).toBe('合成配置');
  expect(cells[headers.indexOf('授权状态')]).toBe('有效');
  expect(cells[headers.indexOf('服务商仓库编码')]).toBe('TEST-A');
  expect(cells[headers.indexOf('写入')]).toBe('关闭');
});

it('历史响应迟到时不能覆盖已切回的有效授权列表', async () => {
  wrapper = mount(Matrix); await flushPromises();
  let late; api.fetch.mockImplementationOnce(() => new Promise(resolve => { late = resolve; }));
  await wrapper.find('select').setValue('revoked');
  api.fetch.mockResolvedValue(good([row(9)]));
  await wrapper.find('select').setValue('active'); await flushPromises();
  late(good([row(7, 'revoked')])); await flushPromises();
  const body = wrapper.find('.el-table__body').text();
  expect(body).toContain('有效'); expect(body).not.toContain('已撤销');
});
