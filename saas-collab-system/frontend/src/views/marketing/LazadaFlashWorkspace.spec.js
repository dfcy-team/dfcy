// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { it, expect, vi } from 'vitest';
import PlatformCampaigns from './PlatformCampaigns.vue';
import LazadaFlashWorkspace from './LazadaFlashWorkspace.vue';
import { flashRequest } from '../../api/lazadaFlash';

const state = vi.hoisted(() => ({ query: {}, flash: true, push: vi.fn() }));
vi.mock('vue-router', () => ({ useRoute: () => state, useRouter: () => state }));
vi.mock('../../stores/auth', () => ({ useAuthStore: () => ({
  hasPermission: code => code === 'marketing.flash_sales.view' && state.flash,
}) }));
vi.mock('../../api/lazadaFlash', () => ({ flashRequest: vi.fn() }));

it('opens flash sales from the Lazada section', async () => {
  const w = mount(PlatformCampaigns);
  const entry = w.get('[aria-labelledby="campaign-lazada"] button');
  expect(entry.text()).toContain('店内闪购');
  await entry.trigger('click');
  expect(state.push).toHaveBeenCalledWith({query: {activity: 'lazada-flash'}});
});

it('blocks direct access without flash permission', () => {
  state.query = {activity: 'lazada-flash'};
  state.flash = false;
  const w = mount(PlatformCampaigns);
  expect(w.find('[aria-labelledby="campaign-lazada"]').exists()).toBe(false);
  expect(flashRequest).not.toHaveBeenCalled();
});

it('discards stale activity responses after a store switch', async () => {
  let resolve;
  flashRequest.mockResolvedValueOnce({stores: [{id: 1, code: 'A'}, {id: 2, code: 'B'}]})
    .mockReturnValueOnce(new Promise(done => {resolve = done;}))
    .mockResolvedValueOnce({rows: [{id: 'new'}], total: 1});
  const w = mount(LazadaFlashWorkspace, { shallow: true });
  await flushPromises();
  w.vm.tab = '活动管理';
  await flushPromises();
  const select = w.getComponent({name: 'ElSelect'});
  select.vm.$emit('update:modelValue', 2);
  select.vm.$emit('change', 2);
  await flushPromises();
  resolve({rows: [{id: 'old'}], total: 1});
  await flushPromises();
  expect(w.getComponent({name: 'ElTable'}).props('data')).toEqual([{id: 'new'}]);
  expect(flashRequest).toHaveBeenLastCalledWith('lazada/', 'get', undefined, {store_id: 2, page: 1});
});

it('reads all pages by local start date and only offers free copy slots', async () => {
  const rows = Array.from({length:10},(_,i)=>({id:String(i),start:'2030-01-01 18:00:00'}));
  const match = {id:'11',start:'2030-01-02 00:00:00'};
  flashRequest.mockReset().mockResolvedValueOnce({stores:[{id:50}]})
    .mockResolvedValueOnce({total:11,rows}).mockResolvedValueOnce({total:11,rows:[match]}).mockResolvedValueOnce({total:11,rows})
    .mockResolvedValueOnce({total:11,rows:[match]})
    .mockResolvedValueOnce({scheduled:[],slots:[{start:'occupied',action:'conflict'},
      {start:'free',action:'ready',recommended:true}]});
  const w = mount(LazadaFlashWorkspace,{shallow:true});
  await flushPromises();
  w.vm.tab = '活动管理';
  w.vm.day = ['2030-01-02','2030-01-02'];
  await w.vm.load(1);
  expect(w.vm.rows).toEqual([match]);
  await w.vm.nearest(50,'11');
  expect(w.vm.target).toBe('free');
  expect(w.vm.copyOpen).toBe(true);
  expect(flashRequest.mock.calls.some(c=>c[1]==='post')).toBe(false);
  w.unmount();
});

it('keeps each source attached to the correct store in the combined activity view', async () => {
  const one={id:'22',start:'2030-01-01 00:00:00'};
  const two={id:'24',start:'2030-01-01 18:00:00'};
  flashRequest.mockReset().mockResolvedValueOnce({stores:[{id:1,code:'A'},{id:2,code:'B'}]})
    .mockResolvedValueOnce({rows:[],total:0})
    .mockResolvedValueOnce({rows:[one],total:1})
    .mockResolvedValueOnce({rows:[two],total:1});
  const w=mount(LazadaFlashWorkspace,{shallow:true});
  await flushPromises();
  w.vm.across=true;
  await w.vm.load(1);
  expect(w.vm.rows.map(r=>[r.storeId,r.id])).toEqual([[2,'24'],[1,'22']]);
  expect(flashRequest.mock.calls.some(c=>c[1]==='post')).toBe(false);
  w.unmount();
});
it('discovers takeover when opening records without reloading a mixed workspace', async () => {
  const stores = [{id: 1, code: 'A'}, {id: 2, code: 'B'}];
  flashRequest.mockResolvedValueOnce({stores}).mockResolvedValueOnce({rows: [], total: 0})
    .mockResolvedValueOnce({stores: [stores[0], {...stores[1], preview_route: 'v1'}]});
  const w = mount(LazadaFlashWorkspace, { shallow: true });
  await flushPromises();
  await w.findAll('nav button')[2].trigger('click');
  await flushPromises();
  expect(w.vm.managed).toBe(true);
  expect(w.vm.recordsMode).toBe('batch');
  w.unmount();
});

it('routes store results by the refreshed store and keeps legacy history accessible', async () => {
  const stores=[{id:1,code:'A',preview_route:'legacy'},{id:50,code:'B',preview_route:'v1'}];
  flashRequest.mockReset().mockResolvedValueOnce({stores}).mockResolvedValueOnce({rows:[],total:0})
    .mockResolvedValue({stores});
  const w=mount(LazadaFlashWorkspace,{shallow:true});
  await flushPromises();
  await w.vm.openRecords(50);
  expect(w.getComponent({name:'LazadaBatches'}).props('initialStore')).toBe(50);
  await w.vm.openRecords(1);
  expect(w.vm.recordsMode).toBe('activity');
  expect(w.vm.storeId).toBe(1);
  expect(flashRequest.mock.calls.every(c=>!c[1] || c[1]==='get')).toBe(true);
  w.unmount();
});

it('runs saved LZ9PH configuration once and keeps edit preview separate', async () => {
  const store={id:50,code:'LZ9PH',preview_route:'v1',bound:true,live_ready:true,run_state:'enabled'};
  flashRequest.mockReset().mockResolvedValue({stores:[store]});
  const w=mount(LazadaFlashWorkspace,{shallow:true});
  await flushPromises();
  const show=vi.fn();
  w.vm.batch={show};
  w.vm.previewStore();
  expect(show).toHaveBeenCalledWith([store]);
  flashRequest.mockClear().mockResolvedValue({id:123});
  await Promise.all([w.vm.runBatch([store]),w.vm.runBatch([store])]);
  expect(flashRequest).toHaveBeenCalledTimes(1);
  expect(flashRequest).toHaveBeenCalledWith('lazada/batches/','post',
    {mode:'live',store_ids:[50],request_id:expect.any(String)});
  expect(w.vm.batchId).toBe(123);
  expect(show).toHaveBeenCalledTimes(1);
  w.unmount();
});

it('counts visible bindings across mixed and fully managed shops',async()=>{
  const stores=[51,49,50].map(id=>({id,bound:true,preview_route:id===50?'v1':'legacy'}));
  flashRequest.mockReset().mockResolvedValue({stores,rows:[],total:0});
  const w=mount(LazadaFlashWorkspace,{shallow:true});
  await flushPromises();
  expect(w.vm.boundCount).toBe(3);
  w.vm.stores=stores.map(s=>({...s,preview_route:'v1'}));
  expect(w.vm.boundCount).toBe(3);
  w.vm.stores[0].run_state='deleted';
  w.vm.stores[1].bound=false;
  expect(w.vm.boundCount).toBe(1);
  w.unmount();
});
