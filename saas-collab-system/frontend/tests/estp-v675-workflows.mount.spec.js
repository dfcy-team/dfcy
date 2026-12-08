import { mount, flushPromises } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import ElementPlus from 'element-plus';
const calls = vi.hoisted(() => ({ request: vi.fn(), subject: vi.fn(), settings: vi.fn() }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ hasPermission: () => true, currentUser: {id: 1} }) }));
vi.mock('vue-router', () => ({ useRoute: () => ({query:{}}), useRouter: () => ({push:vi.fn()}) }));
vi.mock('../src/api/request', () => ({requestApi:calls.request}));
vi.mock('../src/api/integrations', async original => {
  const module = await original();
  return Object.fromEntries(Object.entries(module).map(([key,value]) => [key,
    key === 'fetchSubjectApiAccess' ? calls.subject : key === 'fetchProductionIntegrationSettings' ? calls.settings :
    typeof value === 'function' ? vi.fn(async () => ({success:true,data:{}})) : value]));
});
import ProductionPage from '../src/views/settings/ProductionIntegrationSettings.vue';
import SubjectDialog from '../src/components/SubjectApiAccessDialog.vue';
import Connection from '../src/views/settings/EstpConnectionSettings.vue';
import Status from '../src/views/settings/EstpVirtualStatus.vue';
const wrappers=[];
afterEach(() => {wrappers.splice(0).forEach(w => w.unmount()); vi.clearAllMocks();document.body.innerHTML='';});
function mountPage(Component, options={}) {
  global.ResizeObserver=class{observe(){}unobserve(){}disconnect(){}};
  const w=mount(Component,{attachTo:document.body,...options,global:{plugins:[ElementPlus],...(options.global||{})}});
  wrappers.push(w); return w;
}
const state={base_url:'https://openapi2.szestp.com/api/OpenApi/',version:1,token_configured:true};

it('renders nine distinct platform cards and sends only the ESTP contract sidecar',async()=>{
  calls.settings.mockResolvedValue({success:true,data:{}});
  const w=mountPage(ProductionPage);await flushPromises();
  const cards=w.findAll('.platform-card');expect(cards).toHaveLength(9);
  const titles=cards.map(c=>c.find('header strong').text());expect(new Set(titles).size).toBe(9);
  expect(titles.join(' ')).toContain('华磊');expect(titles.join(' ')).toContain('Ozon');expect(titles.join(' ')).toContain('Wildberries');
  const estp=cards.find(c=>c.text().includes('ESTP 易速菲'));
  expect(estp.text()).toContain('仓库档案 · ESTP API 接入');
  expect(estp.text()).not.toContain('店铺凭据绑定');
  expect(estp.findAll('input[type="password"]')).toHaveLength(0);
  w.vm.form.platforms.estp_wms.contract_approved=true;
  w.vm.form.platforms.hualei_wms.contract_approved=true;
  const payload=w.vm.buildPayload();
  expect(payload.platforms.estp_wms).toEqual({contract_approved:true});
  expect(payload.platforms.hualei_wms.contract_approved).toBe(true);
  expect(payload).not.toHaveProperty('token');
});

it('uses the ESTP-only warehouse dialog without making legacy subject requests',async()=>{
  calls.request.mockResolvedValue({success:true,data:state});
  const w=mountPage(SubjectDialog,{props:{modelValue:true,subjectType:'warehouse',row:{id:17,service_platform_integration_key:'estp_wms'}},
    global:{plugins:[ElementPlus],stubs:{'el-dialog':{props:['modelValue'],template:'<div v-if="modelValue"><slot /></div>'}}}});
  await flushPromises();
  expect(w.findComponent(Connection).exists()).toBe(true);
  expect(calls.subject).not.toHaveBeenCalled();
  expect(calls.request).toHaveBeenCalledWith(expect.objectContaining({method:'get',url:'/api/internal/integrations/warehouses/17/estp-access/',noMockFallback:true}));
});

it('clears saved credential input and submits mapping for the selected warehouse without an order request',async()=>{
  calls.request.mockImplementation(async request => ({success:true,data:request.url.endsWith('/submit/')?{version_id:8}:{...state,version:2}}));
  const w=mountPage(Connection,{props:{warehouseId:17}});await flushPromises();
  w.vm.token='test-only-credential';await w.vm.save();await flushPromises();
  expect(w.vm.token).toBe('');expect(w.text()).not.toContain('test-only-credential');
  w.vm.stockId='9';w.vm.countryId='7';w.vm.reason='Synthetic mapping request';
  await w.vm.submitApproval();
  expect(calls.request).toHaveBeenCalledWith(expect.objectContaining({method:'post',url:'/api/internal/integrations/warehouses/17/estp-production/submit/',data:{stock_id:'9',country_id:'7',reason:'Synthetic mapping request'}}));
  expect(calls.request.mock.calls.some(([request])=>request.url.includes('production-order'))).toBe(false);
});

it('shows formal status while order and synchronization remain closed',async()=>{
  calls.request.mockResolvedValue({success:true,data:{formal_base_url:state.base_url,formal_address_configured:true,token_configured:false,bound_warehouse_count:2,approved_warehouse_count:0,production_order_enabled:false}});
  const w=mountPage(Status,{props:{mode:'config'}});await flushPromises();
  expect(w.text()).toContain('正式接入');expect(w.text()).toContain('未配置');expect(w.text()).toContain('关闭');
  expect(calls.request).toHaveBeenCalledWith(expect.objectContaining({url:'/api/internal/integrations/warehouse-api/estp/status/'}));
});
