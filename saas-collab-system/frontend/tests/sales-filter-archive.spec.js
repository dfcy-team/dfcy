import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ fetchSalesPage: vi.fn(), fetchSalesFilters: vi.fn(), fetchSalesOrderDetail: vi.fn(), fetchOrderWorkspaceSummary: vi.fn(), createSalesExport: vi.fn() }));
const transport = vi.hoisted(() => ({ requestApi: vi.fn(), downloadApiFile: vi.fn(), formatApiError: vi.fn() }));
vi.mock('../src/api/salesManagement', () => api);
vi.mock('../src/api/request', () => transport);
vi.mock('../src/api/feishuReminders', () => ({ reminderOptions: vi.fn().mockResolvedValue({ data: {} }) }));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => ({ query: {} }) }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ currentUser: { permissions: ['reports.download'] }, hasPermission: () => true }) }));
import SalesWorkspace from '../src/views/sales-management/SalesWorkspace.vue';

let wrapper;
beforeEach(() => {
  vi.clearAllMocks();
  api.fetchSalesFilters.mockResolvedValue({ success: true, data: { stores: [{ id: 1, region: 'PH' }] } });
  api.fetchSalesPage.mockResolvedValue({ success: true, data: { results: [] } });
});
afterEach(() => wrapper?.unmount());

async function page() {
  wrapper = mount(SalesWorkspace, { props: { mode: 'orders' }, global: {
    stubs: { ElTable: true, ElTableColumn: true, ElDatePicker: true, ElSelect: true, ElOption: true,
      ElDialog: true, ElDrawer: true, ElPagination: true, ElInput: true },
    directives: { loading: () => {} },
  } });
  await flushPromises();
}

it('exports the same country and multiple unified statuses as the order query', async () => {
  await page();
  wrapper.vm.query.region = 'PH';
  wrapper.vm.query.status = ['refunded', 'refunding'];
  api.createSalesExport.mockResolvedValue({ success: true, data: { job_id: 42, status: 'completed', export: { id: 9 } } });
  await wrapper.vm.submitExport();
  expect(api.createSalesExport.mock.lastCall[0]).toMatchObject({ file_format: 'zip', filters: {
    region: 'PH', order_statuses: ['refunded', 'refunding'], unified_status: 'true',
  } });
  expect(api.createSalesExport.mock.lastCall[0].filters).not.toHaveProperty('page');
  expect(wrapper.vm.exportProgress).toContain('生成完成');
});

it('downloads only through the existing audited grant and download helper', async () => {
  await page();
  transport.requestApi.mockResolvedValue({ success: true, data: { download_reference: '/synthetic-signed-download' } });
  transport.downloadApiFile.mockResolvedValue({ success: true });
  await wrapper.vm.downloadSalesExport({ id: 9, status: 'completed', file_format: 'zip' });
  expect(transport.requestApi.mock.lastCall[0]).toMatchObject({ method: 'post', url: '/api/report/exports/9/download/' });
  expect(transport.downloadApiFile).toHaveBeenCalledWith('/synthetic-signed-download', 'sales-details-9.zip');
});

it('does not download a placeholder or an unfinished export', async () => {
  await page();
  await wrapper.vm.downloadSalesExport({ id: 9, status: 'running', file_format: 'zip' });
  expect(transport.requestApi).not.toHaveBeenCalled();
  transport.requestApi.mockResolvedValue({ success: true, data: { placeholder_only: true } });
  await wrapper.vm.downloadSalesExport({ id: 9, status: 'completed', file_format: 'zip' });
  expect(transport.downloadApiFile).not.toHaveBeenCalled();
});
