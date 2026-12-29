import { flushPromises, mount as fullMount, shallowMount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';

const request = vi.hoisted(() => vi.fn());
const auth = vi.hoisted(() => ({ hasPermission: vi.fn() }));
const confirm = vi.hoisted(() => vi.fn());
vi.mock('../src/api/request', () => ({ requestApi: request, downloadApiFile: vi.fn() }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => auth }));
vi.mock('element-plus', async original => ({ ...await original(), ElMessageBox: { confirm } }));
import WarehouseBillUpload from '../src/components/WarehouseBillUpload.vue';
import ElementPlus from 'element-plus';

const BASE = '/api/finance/warehouse-fees/original-bills/';
const ready = { id: 'job-id', status: 'ready', file_name: '原账单.xlsx', version: 2, processed: 5,
  counts: { valid: 4, error: 1 }, count: 5, results: [], overrides: {}, summary: { country: 'PH', bill_month: '2026-09' } };
const props = { options: { countries: [{ code: 'PH', name: '菲律宾' }], warehouses: [{ id: 1, code: 'WH', name: '历史仓', country: 'PH' }], stores: [], currencies: ['CNY', 'PHP'] } };
const previewRow = { number: 1, status: 'valid', match_status: 'unmatched',
  data: { kind: 'order', country: 'PH', store_id: null, warehouse_id: 1, external_order_id: '00012345678901234567890',
    fee_item: '出库处理费', amount: '2.600000', currency: 'CNY', occurred_on: null, note: '' },
  source: { sheet: '库内操作费', row: 82, raw_store: '原店', raw_warehouse: '原仓' } };
let wrapper;
beforeEach(() => {
  vi.clearAllMocks(); auth.hasPermission.mockReturnValue(true); confirm.mockResolvedValue('confirm');
  request.mockImplementation(async config => ({ success: true, data: config.url === BASE && !config.method ? { results: [ready] } : structuredClone(ready) }));
});
afterEach(() => { wrapper?.unmount(); vi.useRealTimers(); });
async function mount() {
  wrapper = shallowMount(WarehouseBillUpload, { props, global: { stubs: {
    ElCollapse: { template: '<div data-test="mapping-panel"><slot /></div>' },
    ElCollapseItem: { props: ['title'], template: '<div><span>{{ title }}</span><slot /></div>' },
    ElButton: { template: '<button><slot /></button>' },
  } } });
  await flushPromises(); return wrapper;
}

describe('original warehouse bill uploads', () => {
  it('excludes completed rows and denies edits and exports to import-only operators', async () => {
    auth.hasPermission.mockImplementation(code => code === 'finance.warehouse_fees.import');
    await mount();
    wrapper.vm.job = { ...structuredClone(ready), summary: { actual_v15: true } };
    expect(wrapper.vm.editable).toBe(false);
    expect(wrapper.vm.canExport).toBe(false);
    expect(wrapper.vm.canProcessRow({ status: 'existing' })).toBe(false);
    expect(wrapper.vm.canProcessRow({ status: 'valid' })).toBe(true);
  });
  it('offers warehouse completion only on unprocessed rows of a partial bill', async () => {
    await mount();
    wrapper.vm.job = { ...structuredClone(ready), summary:{ actual_v15: true }, counts: { existing: 1 } };
    const missing = { ...previewRow, status:'error', data:{ ...previewRow.data, warehouse_id:null } };
    expect(wrapper.vm.canFillWarehouse(missing)).toBe(true);
    expect(wrapper.vm.canFillWarehouse({ ...missing, fee_id:1 })).toBe(false);
    wrapper.vm.startEdit(missing);
    expect(wrapper.vm.editRow.number).toBe(1);
  });
  it('reviews an actual difference as evidence without posting it', async () => {
    await mount();
    wrapper.vm.job = { ...structuredClone(ready), overrides: { registration_mode: 'file_settlement_v2' },
      summary: { actual_v15:true, warehouse_ids:[1], processing_difference:'72.000000', difference_state:'confirmation_required' } };
    await flushPromises();
    const panel = wrapper.get('[aria-label="正差额独立复核"]');
    expect(panel.text()).toContain('保存复核');
    expect(panel.text()).not.toContain('确认分配并登记差额');
    Object.assign(wrapper.vm.reviewForm, { decision:'add', reason:'核实', kind:'other', reference:'V1',
      amount:'72', fee_item:'运费', warehouse_id:1, external_order_id:'old' });
    await wrapper.vm.reviewDifference();
    expect(request.mock.calls.filter(([c]) => c.method === 'post').map(([c]) => c.data)).toEqual([
      {operation:'review_difference', version:2, decision:'add', reason:'核实', kind:'other', reference:'V1',
        amount:'72', fee_item:'运费', warehouse_id:1, external_order_id:''}]);
  });
  it('separates the processing difference from the invoice reconciliation', async () => {
    await mount();
    wrapper.vm.job = { ...structuredClone(ready), overrides: { registration_mode: 'file_settlement_v2' },
      summary: { file_total:'10073.236984', file_order_total:'6838.600000',
        effective_order_total:'6766.600000', file_other_total:'3234.636984',
        processing_difference:'72.000000', net_difference:'0.000000' } };
    await flushPromises();
    const reconciliation = wrapper.get('[aria-label="处理费差额核对"]');
    expect(reconciliation.text()).toContain('6766.60');
    expect(reconciliation.text()).toContain('72.00');
    expect(wrapper.text()).not.toContain('结算未覆盖差额');
    expect(wrapper.text()).toContain('其他费用（不含差额）');
    expect(wrapper.text()).toContain('仅预览不登记');
  });
  it('shows the file chooser before a file is selected without empty review columns or writes', async () => {
    await mount();
    expect(wrapper.find('[aria-label="等待选择账单"]').exists()).toBe(true);
    expect(wrapper.text()).toContain('原始仓库账单');
    expect(wrapper.find('.review-queue').exists()).toBe(false);
    expect(wrapper.find('.row-evidence').exists()).toBe(false);
    expect(wrapper.text()).toContain('上传和解析只生成预览，不会自动登记费用');
    expect(request.mock.calls.every(([c]) => !c.method)).toBe(true);
    wrapper.vm.job = structuredClone(ready); await flushPromises();
    expect(wrapper.find('[aria-label="等待选择账单"]').exists()).toBe(false);
  });
  it('renders the C business columns, focuses source evidence and opens format configuration separately', async () => {
    const second = { ...structuredClone(previewRow), number: 2, status: 'error', error: '订单待匹配', source: { sheet: '其他费用', row: 10 }, data: { ...previewRow.data, kind: 'other', fee_item: '耗材', amount: '6.000000' } };
    const fileJob = { ...structuredClone(ready), overrides: { registration_mode: 'file_settlement_v2' }, results: [structuredClone(previewRow), second] };
    request.mockImplementation(async config => ({ success: true, data: config.url === BASE ? { results: [fileJob] } : fileJob }));
    wrapper = fullMount(WarehouseBillUpload, { props, global: { plugins: [ElementPlus], stubs: { WarehouseBillFormat: { template: '<div>独立格式编辑器</div>' } } } });
    await flushPromises(); await wrapper.vm.selectHistory('job-id'); await flushPromises();
    const main = wrapper.get('.preview-main');
    expect(main.find('[aria-label="原文件结算核对"]').exists()).toBe(true);
    expect(main.find('.file-confirmation').exists()).toBe(true);
    const table = wrapper.get('[aria-label="原账单业务明细"]');
    for (const label of ['仓库', '国家', '店铺／费用名称', '订单号', '金额（CNY）', '来源月份', '状态']) expect(table.text()).toContain(label);
    expect(wrapper.get('[aria-label="当前行依据"]').text()).toContain('其他费用 · 第 10 行');
    await wrapper.get('[aria-label="核对第1条"]').trigger('click');
    expect(wrapper.get('[aria-label="当前行依据"]').text()).toContain('库内操作费 · 第 82 行');
    await wrapper.findAll('button').find(b => b.text() === '编辑本行').trigger('click');
    const amount = wrapper.get('[aria-label="编辑结算金额"]');
    expect(amount.element.value).toBe('2.600000');
    await amount.setValue('3.123456');
    await wrapper.get('[aria-label="核对第2条"]').trigger('click');
    expect(wrapper.vm.focusedRow.number).toBe(1);
    await wrapper.findAll('button').find(b => b.text() === '取消').trigger('click');
    await wrapper.findAll('button').find(b => b.text() === '新增取数逻辑 / 修改已保存逻辑').trigger('click');
    expect(wrapper.find('[aria-label="账单取数逻辑配置"]').exists()).toBe(true);
    expect(wrapper.find('[aria-label="原账单业务明细"]').exists()).toBe(false);
    await wrapper.findAll('button').find(b => b.text() === '返回批量核对').trigger('click');
    expect(wrapper.find('[aria-label="原账单业务明细"]').exists()).toBe(true);
    expect(request.mock.calls.every(([c]) => !c.method)).toBe(true);
  });
  it('provides a pending-review filter and blocks unlinked-order copy from suggesting registration', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready); await flushPromises(); request.mockClear();
    await wrapper.get('[aria-label="查看待核对区"]').trigger('click');
    expect(request).toHaveBeenCalledWith(expect.objectContaining({ params: expect.objectContaining({ status: 'error' }) }));
    const source = readFileSync('src/components/WarehouseBillUpload.vue', 'utf8');
    expect(source).toContain('未关联本地 SaaS 订单，待核对，暂不登记');
    expect(source).not.toContain('不影响登记');
  });
  it('requires explicit confirmation and permissions to register the invoice total', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), summary: { ...ready.summary,
      settlement: { valid: true, total: '120.000000', currency: 'CNY' } } };
    request.mockClear(); await wrapper.vm.confirmSettlement();
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('120.000000 CNY'), '确认结算登记');
    expect(request).toHaveBeenCalledWith(expect.objectContaining({ method: 'post',
      data: { operation: 'settle', version: 2 } }));
    wrapper.vm.job = { ...structuredClone(ready), summary: { settlement: { valid: true } } };
    auth.hasPermission.mockReturnValue(false); request.mockClear();
    await wrapper.vm.confirmSettlement(); expect(request).not.toHaveBeenCalled();
  });
  it('registers covered details without authorizing any positive difference', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), overrides:{ registration_mode:'file_settlement_v2' },
      summary:{ country:'PH', validation:{blocking:false}, difference_state:'confirmation_required' } };
    wrapper.vm.selectedRows = [{ ...previewRow, status:'valid' }]; request.mockClear();
    await wrapper.vm.confirmFile(); expect(request).not.toHaveBeenCalled();
    wrapper.vm.coverageConfirmed = true; await wrapper.vm.confirmFile();
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('正差额另行复核'), '确认原文件费用');
    expect(request).toHaveBeenCalledWith(expect.objectContaining({data:{operation:'register',version:2,rows:[1],coverage_confirmed:true}}));
  });
  it('never registers blocked batches and never invokes legacy settlement for a new file', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), overrides:{registration_mode:'file_settlement_v2'},
      summary:{validation:{blocking:true}, settlement:{valid:true},difference_state:'no_fee'} };
    wrapper.vm.coverageConfirmed = true; wrapper.vm.selectedRows = [previewRow]; request.mockClear();
    await wrapper.vm.confirmFile(); await wrapper.vm.confirmSettlement(); expect(request).not.toHaveBeenCalled();
  });
  it('saves only selected drafts and never sends registration acknowledgements or all-valid import', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), overrides:{registration_mode:'file_settlement_v2'}, summary:{country:'PH',validation:{blocking:true}} };
    wrapper.vm.selectedRows = [{...structuredClone(previewRow),number:2}]; request.mockClear();
    await wrapper.vm.saveSelectedDrafts();
    const writes = request.mock.calls.filter(([c])=>c.method);
    expect(writes).toHaveLength(1);
    expect(writes[0][0].data).toEqual({operation:'save_drafts',version:2,rows:[2]});
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('不确认登记，也不生成补差'), '保存所选草稿');
  });
  it('loads personal history without automatically uploading or creating fees', async () => {
    await mount(); expect(wrapper.vm.history).toHaveLength(1);
    expect(request.mock.calls.every(([c]) => !c.method && c.noMockFallback)).toBe(true);
  });
  it('uploads from the format entry and opens configuration without parsing', async () => {
    await mount(); request.mockClear();
    const uploaded = { ...structuredClone(ready), overrides:{registration_mode:'file_settlement_v2'}, summary:{awaiting_parse:true} };
    request.mockImplementation(async c => ({success:true, data:c.url === BASE && !c.method ? {results:[uploaded]} : uploaded}));
    wrapper.vm.chooseFile('format');
    const event = { target: { files: [new File(['xlsx'], '原账单.xlsx')], value: 'selected' } };
    await wrapper.vm.upload(event);
    expect(request).toHaveBeenCalledWith(expect.objectContaining({ method: 'post', url: BASE, timeout: 300000, data: expect.any(FormData) }));
    const write = request.mock.calls.filter(([c]) => c.method);
    expect(write).toHaveLength(1); expect(JSON.parse(write[0][0].data.get('options'))).toEqual({ registration_mode: 'file_settlement_v2', saved_rules_only:true, order_warehouse:true, actual_v15:true });
    expect(write[0][0].data.get('defer_parse')).toBe('true');
    expect(wrapper.get('[aria-label="账单取数逻辑配置"]').exists()).toBe(true);
    expect(wrapper.find('[aria-label="选择解析方式"]').exists()).toBe(false);
    expect(wrapper.find('.review-queue').exists()).toBe(false);
    expect(event.target.value).toBe('');
  });
  it('requires explicit valid-only selection and confirmation before importing drafts', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready); request.mockClear();
    await wrapper.vm.confirmImport(); expect(request).not.toHaveBeenCalled();
    wrapper.vm.validOnly = true; await wrapper.vm.confirmImport();
    expect(confirm).toHaveBeenCalledOnce();
    expect(request).toHaveBeenCalledWith(expect.objectContaining({ method: 'post', url: BASE + 'job-id/', data: { operation: 'import', version: 2, valid_only: true } }));
  });
  it('keeps mapping local to this job and sends its preview version on reparse', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready); wrapper.vm.settings.warehouses = { '旧仓名称': 1 }; request.mockClear();
    await wrapper.vm.reparse();
    expect(request).toHaveBeenCalledWith(expect.objectContaining({ method: 'post', url: BASE + 'job-id/', data: { operation: 'parse', version: 2, options: { warehouses: { '旧仓名称': 1 }, stores: {} } } }));
    expect(request.mock.calls.every(([c]) => c.url.startsWith(BASE))).toBe(true);
  });
  it('keeps store and warehouse mapping without manual identification fields', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), summary: { ...ready.summary,
      unresolved: { warehouses: [{ name: '旧仓名称', count: 1 }], stores: [{ name: '旧店铺名称', count: 1 }] } } };
    await flushPromises();
    expect(wrapper.text()).toContain('本账单店铺与仓库映射');
    expect(wrapper.find('[aria-label="映射仓库旧仓名称"]').exists()).toBe(true);
    expect(wrapper.find('[aria-label="映射店铺旧店铺名称"]').exists()).toBe(true);
    for (const label of ['补充国家', '补充账单月份', '确认结算币种']) expect(wrapper.find(`[aria-label="${label}"]`).exists()).toBe(false);
    expect(wrapper.text()).not.toContain('补充识别信息');
    expect(wrapper.text()).not.toContain('按补充信息重新解析');
    expect(wrapper.get('[aria-label="应用本账单店铺与仓库映射"]').text()).toBe('应用映射（不导入）');
  });
  it('hides the mapping panel when no unresolved stores or warehouses remain', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), summary: { ...ready.summary,
      unresolved: { warehouses: [], stores: [] } } };
    await flushPromises();
    expect(wrapper.find('[data-test="mapping-panel"]').exists()).toBe(false);
    wrapper.vm.job = { ...structuredClone(ready), status: 'failed', summary: {}, error: '账单未注明结算币种，请补充确认' };
    await flushPromises();
    expect(wrapper.find('[data-test="mapping-panel"]').exists()).toBe(false);
    expect(wrapper.find('[aria-label="确认结算币种"]').exists()).toBe(false);
    expect(wrapper.find('el-alert-stub[title="账单未注明结算币种，请补充确认"]').exists()).toBe(true);
  });
  it('preserves saved identification overrides when applying mappings without importing', async () => {
    await mount();
    const saved = { ...structuredClone(ready), overrides: { country: 'PH', bill_month: '2026-09', currency: 'CNY' },
      summary: { ...ready.summary, unresolved: { warehouses: [{ name: '旧仓名称', count: 1 }], stores: [] } } };
    request.mockResolvedValue({ success: true, data: saved });
    await wrapper.vm.selectHistory('job-id');
    wrapper.vm.settings.warehouses = { '旧仓名称': 1 }; request.mockClear();
    await wrapper.get('[aria-label="应用本账单店铺与仓库映射"]').trigger('click'); await flushPromises();
    const writes = request.mock.calls.filter(([c]) => c.method);
    expect(writes).toHaveLength(1);
    expect(writes[0][0]).toEqual(expect.objectContaining({ method: 'post', url: BASE + 'job-id/', data: {
      operation: 'parse', version: 2, options: { country: 'PH', bill_month: '2026-09', currency: 'CNY', warehouses: { '旧仓名称': 1 }, stores: {} },
    } }));
  });
  it('rejects oversize or non-xlsx files without sending them', async () => {
    await mount(); request.mockClear();
    await wrapper.vm.upload({ target: { files: [{ name: 'huge.xlsx', size: 129 * 1024 * 1024 }] } });
    expect(request).not.toHaveBeenCalled(); expect(wrapper.vm.error).toContain('128MB');
  });
  it('blocks handlers after losing import permission', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready); wrapper.vm.validOnly = true;
    auth.hasPermission.mockReturnValue(false); request.mockClear();
    await wrapper.vm.confirmImport(); await wrapper.vm.reparse();
    expect(request).not.toHaveBeenCalled();
  });
  it('clears polling when the dialog is destroyed', async () => {
    vi.useFakeTimers(); await mount(); wrapper.vm.job = { ...ready, status: 'parsing' };
    request.mockResolvedValue({ success: true, data: { ...ready, status: 'parsing' } });
    await wrapper.vm.refresh(); request.mockClear(); wrapper.unmount();
    await vi.advanceTimersByTimeAsync(10000); expect(request).not.toHaveBeenCalled();
    wrapper = null;
  });
  it('polls through workbook reading and local matching until results are ready', async () => {
    vi.useFakeTimers(); await mount();
    wrapper.vm.job = { ...structuredClone(ready), status:'parsing', processed:0 };
    request.mockResolvedValueOnce({success:true,data:{...structuredClone(ready),status:'parsing',processed:0,
      summary:{progress:{stage:'reading',sheet:'代发费',scanned:10000}}}});
    await wrapper.vm.refresh(); expect(wrapper.vm.progressText).toContain('已扫描 10000 行');
    expect(wrapper.vm.progressText).not.toContain('已处理 0');
    request.mockResolvedValueOnce({success:true,data:{...structuredClone(ready),status:'parsing',processed:1000,
      summary:{progress:{stage:'matching',total:2000}}}});
    await vi.advanceTimersByTimeAsync(2500); expect(wrapper.vm.progressText).toContain('1000 / 2000');
    request.mockResolvedValueOnce({success:true,data:structuredClone(ready)});
    await vi.advanceTimersByTimeAsync(2500); expect(wrapper.vm.job.status).toBe('ready');
    request.mockClear(); await vi.advanceTimersByTimeAsync(5000); expect(request).not.toHaveBeenCalled();
  });
  it('edits the effective row as text, sends a version, and never imports automatically', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), counts: { valid: 1 }, results: [structuredClone(previewRow)] };
    wrapper.vm.startEdit(wrapper.vm.job.results[0]);
    wrapper.vm.editForm.amount = '3.123456'; wrapper.vm.editReason = '核对金额';
    expect(wrapper.vm.job.results[0].data.amount).toBe('2.600000');
    request.mockClear(); await wrapper.vm.saveEdit();
    const writes = request.mock.calls.filter(([c]) => c.method);
    expect(writes).toHaveLength(1);
    expect(writes[0][0].data).toEqual({ operation: 'edit', version: 2,
      rows: [{ number: 1, changes: { amount: '3.123456' } }], reason: '核对金额' });
    expect(wrapper.vm.editRow).toBe(null);
  });
  it('keeps unsaved row edits after save failure and prevents import while editing', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready); wrapper.vm.startEdit(previewRow);
    wrapper.vm.editForm.external_order_id = '00009876543210987654321'; wrapper.vm.editReason = '核对订单';
    request.mockRejectedValue(new Error('保存失败')); request.mockClear();
    await wrapper.vm.confirmImport(); expect(request).not.toHaveBeenCalled();
    await wrapper.vm.saveEdit();
    expect(wrapper.vm.editForm.external_order_id).toBe('00009876543210987654321');
    expect(wrapper.vm.editRow.number).toBe(1); expect(wrapper.vm.error).toContain('保存失败');
  });
  it('limits batch edits to the explicitly selected rows and allowed fields', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready);
    wrapper.vm.selectedRows = [structuredClone(previewRow), { ...structuredClone(previewRow), number: 3 }];
    wrapper.vm.batchField = 'warehouse_id'; wrapper.vm.batchValue = 1; wrapper.vm.batchReason = '已核实仓库';
    request.mockClear(); await wrapper.vm.saveBatch();
    expect(confirm).toHaveBeenCalledOnce();
    const write = request.mock.calls.find(([c]) => c.method)[0];
    expect(write.data.rows).toEqual([{ number: 1, changes: { warehouse_id: 1 } }, { number: 3, changes: { warehouse_id: 1 } }]);
    wrapper.vm.selectedRows = [previewRow]; wrapper.vm.batchField = 'amount'; request.mockClear();
    await wrapper.vm.saveBatch(); expect(request).not.toHaveBeenCalled();
  });
  it('locks previews after any row has been imported or while a worker is running', async () => {
    await mount(); wrapper.vm.job = { ...structuredClone(ready), counts: { created: 1, valid: 3 } };
    wrapper.vm.startEdit(previewRow); expect(wrapper.vm.editRow).toBe(null);
    wrapper.vm.job = { ...structuredClone(ready), status: 'parsing' };
    wrapper.vm.startEdit(previewRow); expect(wrapper.vm.editRow).toBe(null);
    auth.hasPermission.mockReturnValue(false); wrapper.vm.job = structuredClone(ready);
    wrapper.vm.startEdit(previewRow); expect(wrapper.vm.editRow).toBe(null);
  });
  it('requires confirmation before discarding dirty edits and cleans unload listeners', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready); wrapper.vm.startEdit(previewRow); wrapper.vm.editForm.note = '未保存';
    confirm.mockRejectedValue('cancel');
    expect(await wrapper.vm.canLeave()).toBe(false);
    expect(wrapper.vm.editRow).not.toBe(null);
    const event = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    confirm.mockResolvedValue('confirm'); expect(await wrapper.vm.canLeave()).toBe(true);
    wrapper.unmount(); wrapper = null;
    const clean = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
  });
  it('uses null for a cleared date and blocks a batch store assignment to country fees', async () => {
    await mount(); wrapper.vm.job = structuredClone(ready);
    wrapper.vm.startEdit({ ...previewRow, data: { ...previewRow.data, occurred_on: '2026-09-01' } });
    wrapper.vm.editForm.occurred_on = ''; request.mockClear(); await wrapper.vm.saveEdit();
    expect(request.mock.calls.find(([c]) => c.method)[0].data.rows).toEqual([{ number: 1, changes: { occurred_on: null } }]);
    wrapper.vm.selectedRows = [{ ...previewRow, data: { ...previewRow.data, kind: 'other' } }];
    wrapper.vm.batchField = 'store_id'; wrapper.vm.batchValue = 1; wrapper.vm.batchReason = '不应设置'; request.mockClear();
    await wrapper.vm.saveBatch(); expect(request).not.toHaveBeenCalled(); expect(wrapper.vm.error).toContain('国家级');
  });
});

it('offers direct parsing and a separate format file selection entry', async () => {
 await mount();
 expect(wrapper.text()).not.toContain('上传原始 Excel 账单');
 expect(wrapper.text()).toContain('直接解析');
 await wrapper.findAll('button').find(b=>b.text()==='新增取数逻辑 / 修改已保存逻辑').trigger('click');
 expect(wrapper.get('[aria-label="账单取数逻辑配置"]').text()).toContain('选择 Excel 文件');
 expect(request.mock.calls.every(([c])=>!c.method)).toBe(true);
 await wrapper.findAll('button').find(b=>b.text()==='返回批量核对').trigger('click');
 expect(wrapper.text()).toContain('直接解析');
});
it('uploads first and keeps country and month in the current bill page', async () => {
 await mount(); request.mockClear();
 const queued={...structuredClone(ready),status:'ready',summary:{awaiting_parse:true},overrides:{registration_mode:'file_settlement_v2'}};
 request.mockImplementation(async c=>({success:true,data:c.url===BASE&&!c.method?{results:[queued]}:queued}));
 wrapper.vm.settings.country='PH';wrapper.vm.settings.bill_month='2026-09';
 await wrapper.vm.upload({target:{files:[new File(['xlsx'],'直接解析.xlsx')],value:'selected'}});
 const writes=request.mock.calls.filter(([c])=>c.method);
 expect(writes).toHaveLength(1);expect(writes[0][0].data.get('defer_parse')).toBe('true');
 expect(wrapper.vm.formatVisible).toBe(false);expect(wrapper.vm.job.status).toBe('ready');
 expect(wrapper.get('[aria-label="账单解析信息"]').exists()).toBe(true);
 expect(wrapper.vm.settings.country).toBe('');expect(wrapper.vm.settings.bill_month).toBe('');
});
it('starts parsing an existing deferred upload when chosen through direct parsing', async () => {
 await mount();request.mockClear();
 const uploaded={...structuredClone(ready),summary:{awaiting_parse:true},overrides:{registration_mode:'file_settlement_v2'}};
 request.mockImplementation(async c=>({success:true,data:c.url===BASE&&!c.method?{results:[uploaded]}:uploaded}));
 wrapper.vm.settings.country='PH';wrapper.vm.settings.bill_month='2026-09';
 await wrapper.vm.upload({target:{files:[new File(['xlsx'],'原账单.xlsx')],value:'selected'}});
 wrapper.vm.settings.country='PH';wrapper.vm.settings.bill_month='2026-09';
 await wrapper.vm.reparse();
 expect(request.mock.calls.filter(([c])=>c.method)).toHaveLength(1);
 await wrapper.vm.reparse();
 const writes=request.mock.calls.filter(([c])=>c.method);
 expect(writes).toHaveLength(2);expect(writes[1][0].data.operation).toBe('parse');
});

it('lets users replace the file inside format configuration and respects unsaved edits', async () => {
 await mount();
 wrapper.vm.job={...structuredClone(ready),overrides:{registration_mode:'file_settlement_v2'}};
 wrapper.vm.formatVisible=true;await flushPromises();
 expect(wrapper.get('[aria-label="账单取数逻辑配置"]').text()).toContain('更换 Excel 文件');
 const click=vi.spyOn(wrapper.get('input[type="file"]').element,'click');
 wrapper.vm.formatEditor={canLeave:vi.fn().mockResolvedValue(false)};
 await wrapper.vm.chooseFormatFile();expect(click).not.toHaveBeenCalled();
 wrapper.vm.formatEditor.canLeave.mockResolvedValue(true);
 await wrapper.vm.chooseFormatFile();expect(click).toHaveBeenCalledOnce();
 expect(wrapper.vm.uploadIntent).toBe('format');
});

it('requires manual country and month before direct parsing',async()=>{
 await mount();request.mockClear();
 await wrapper.vm.upload({target:{files:[new File(['xlsx'],'2026年9月菲律宾.xlsx')],value:'selected'}});
 expect(request.mock.calls.filter(([c])=>c.method)).toHaveLength(1);
 request.mockClear();await wrapper.vm.reparse();
 expect(request).not.toHaveBeenCalled();expect(wrapper.vm.error).toContain('请先填写国家和账单月份');
});

it('asks for country and month inline only after clicking preview',async()=>{
 await mount();
 wrapper.vm.job={...structuredClone(ready),summary:{awaiting_parse:true},overrides:{registration_mode:'file_settlement_v2',order_warehouse:true}};
 wrapper.vm.settings.order_warehouse=true;await flushPromises();request.mockClear();
 expect(wrapper.findComponent({name:'ElForm'}).exists()).toBe(false);
 await wrapper.vm.beginPreview();await flushPromises();
 expect(wrapper.findComponent({name:'ElForm'}).exists()).toBe(true);
 expect(request).not.toHaveBeenCalled();
 wrapper.vm.settings.country='PH';wrapper.vm.settings.bill_month='2026-09';
 await wrapper.vm.beginPreview();
 expect(request).toHaveBeenCalledWith(expect.objectContaining({method:'post',data:expect.objectContaining({operation:'parse',options:expect.objectContaining({country:'PH',bill_month:'2026-09'})})}));
});

it('requires explicit mixed difference allocation confirmation and sends exact amounts', async () => {
  await mount();
  wrapper.vm.job = { ...structuredClone(ready), overrides:{registration_mode:'file_settlement_v2'}, summary:{country:'PH',mixed_warehouses:true,warehouse_ids:[1,2],difference_state:'confirmation_required',processing_difference:'2'} };
  await flushPromises(); request.mockClear();
  await wrapper.vm.confirmAllocation(); expect(request).not.toHaveBeenCalled();
  wrapper.vm.allocationAmounts[1] = '1.25'; wrapper.vm.allocationAmounts[2] = '0.75';
  wrapper.vm.allocationReason = '核对仓库明细'; wrapper.vm.allocationConfirmed = true;
  await wrapper.vm.confirmAllocation();
  expect(request).toHaveBeenCalledWith(expect.objectContaining({method:'post',data:expect.objectContaining({operation:'allocate_difference',version:2,allocations:[{warehouse_id:1,amount:'1.25'},{warehouse_id:2,amount:'0.75'}],coverage_confirmed:true,difference_confirmed:true})}));
});

it('shows an indeterminate read stage and a measured matching percentage', async () => {
  await mount();
  wrapper.vm.job = {...structuredClone(ready),status:'parsing',overrides:{country:'MY',bill_month:'2026-10'},summary:{progress:{stage:'reading',scanned:5000}}};
  await flushPromises();
  expect(wrapper.vm.parseDeterminate).toBe(false);
  expect(wrapper.get('[aria-label="账单解析进度"]').text()).toContain('不代表完成百分比');
  expect(wrapper.text()).toContain('MY · 2026-10');
  wrapper.vm.job = {...wrapper.vm.job,processed:12000,summary:{progress:{stage:'matching',total:13491}}};
  await flushPromises();
  expect(wrapper.vm.parseDeterminate).toBe(true);
  expect(wrapper.vm.parsePercentage).toBe(88);
  expect(wrapper.get('[aria-label="账单解析进度"]').text()).toContain('12000 / 13491');
  wrapper.vm.job = {...wrapper.vm.job,status:'ready'}; await flushPromises();
  expect(wrapper.find('[aria-label="账单解析进度"]').exists()).toBe(false);
});

it('shows historical country and month before a reparse request can be submitted', async () => {
  await mount();
  wrapper.vm.job = {...structuredClone(ready),counts:{valid:1},overrides:{registration_mode:'file_settlement_v2',order_warehouse:true,country:'MY',bill_month:'2026-10'}};
  wrapper.vm.settings.country = 'MY'; wrapper.vm.settings.bill_month = '2026-10'; wrapper.vm.settings.order_warehouse = true;
  request.mockClear(); await wrapper.vm.reparse(); await flushPromises();
  expect(request).not.toHaveBeenCalled();
  expect(wrapper.get('[aria-label="重新解析前确认账单归属"]').text()).toContain('上次填写');
  wrapper.vm.settings.bill_month = '2026-09';
  await wrapper.vm.reparse();
  expect(request).toHaveBeenCalledWith(expect.objectContaining({method:'post',data:expect.objectContaining({operation:'parse',options:expect.objectContaining({country:'MY',bill_month:'2026-09'})})}));
});

it('shows an unavailable difference as pending review instead of zero for incomplete amounts', async () => {
  await mount();
  wrapper.vm.job = {...structuredClone(ready),overrides:{registration_mode:'file_settlement_v2'},summary:{file_total:'4634.4',effective_order_total:'4628.4',effective_other_total:'6',processing_difference:null,validation:{blocking:true,items:[{code:'incomplete_amounts',level:'batch',message:'原金额无法完整读取'}]}}};
  await flushPromises();
  const formula=wrapper.get('[aria-label="处理费差额核对"]');
  expect(formula.text()).toContain('订单明细合计（未完整）');
  expect(formula.findAll('strong').at(-1).text()).toBe('待核对');
  expect(wrapper.vm.canConfirmFile).toBe(false);
  wrapper.vm.job.summary.processing_difference='0.000000';await flushPromises();
  expect(formula.findAll('strong').at(-1).text()).toBe('待核对');
  wrapper.vm.job.summary.validation.items=[];
  await flushPromises();expect(formula.findAll('strong').at(-1).text()).toBe('0.00');
});


it('does not allow candidate rows to become drafts or registered fees', async () => {
  await mount();
  wrapper.vm.job = { ...structuredClone(ready), status: 'review', overrides: { registration_mode: 'file_settlement_v2' },
    summary: { candidate: { id: 9 } }, revisions: [{ id: 9, state: 'review' }] };
  wrapper.vm.selectedRows = [previewRow];
  wrapper.vm.coverageConfirmed = true;
  request.mockClear();
  await wrapper.vm.confirmFile();
  await wrapper.vm.saveSelectedDrafts();
  expect(request).not.toHaveBeenCalled();
  expect(wrapper.text()).toContain('候选版待复核');
});


it('prepares multiple original bills independently without registering them',async()=>{
  await mount();
  request.mockImplementation(async c => {
    if (!c.method) return {success:true,data:{results:[]}};
    const file = c.data.get('file');
    if (file.name === 'bad.xlsx') throw new Error('无法读取');
    return {success:true,data:{id:file.name,file_name:file.name,summary:{awaiting_parse:true}}};
  });
  await wrapper.vm.upload({target:{files:['first.xlsx','bad.xlsx','second.xlsx'].map(name=>new File(['test'],name)),value:'chosen'}});
  expect(request.mock.calls.filter(([r])=>r.method==='post')).toHaveLength(3);
  expect(wrapper.text()).toContain('first.xlsx');
  expect(wrapper.text()).toContain('second.xlsx');
  expect(wrapper.text()).toContain('无法读取');
});
