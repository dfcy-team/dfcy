import { shallowMount, flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import WarehouseBillPlans from '../src/components/WarehouseBillPlans.vue';

describe('warehouse fee task centre', () => {
  it('shows nonblocking multi-file rows and clears the overlay after a selection change', async () => {
    const files = ['a','b'].map(id => ({ id, version:1, file_name:id, summary:{actual_v15:true}, status:'ready' }));
    const plan = {selected:2, amount:'9', batches:2, files:files.map(f => ({...f, name:f.id, cross_rows:[7]}))};
    const api = vi.fn(async ({data}) => data ? plan : {results:[]});
    const wrapper = shallowMount(WarehouseBillPlans, {props:{files, api, url:'/bills/'}});
    await flushPromises();
    wrapper.vm.ids = ['a','b'];
    await wrapper.vm.preview(); await flushPromises();
    expect(wrapper.text()).toContain('跨仓收费 1 行');
    expect(wrapper.emitted('preview').at(-1)[0]).toEqual(plan.files);
    wrapper.vm.ids = ['a']; await flushPromises();
    expect(wrapper.emitted('preview').at(-1)[0]).toEqual([]);
    wrapper.unmount();
  });
  it('invalidates previews on a changed bill and restores the failed task from server receipts', async () => {
    const file = { id:'one', version:3, summary:{actual_v15:true}, status:'ready', file_name:'demo.xlsx' };
    const result = { id:'plan', state:'preview', files:[{id:'one', name:'demo.xlsx', excluded:4, difference:'72.00'}],
      batches:3, amount:'1210.800000', selected:1009, receipts:[] };
    const failed = {...result, done:500, done_amount:'605', next:2, state:'failed', receipts:[{number:1,amount:'605'}]};
    const api = vi.fn(async ({data}) => data?.operation === 'plan_preview' ? result : data ? failed : {results:[failed]});
    const wrapper = shallowMount(WarehouseBillPlans, {props:{files:[file], api, url:'/bills/'}});
    await flushPromises();
    expect(wrapper.text()).toContain('已办 500');
    wrapper.vm.ids = ['one']; wrapper.vm.kind = 'order';
    await wrapper.vm.preview(); await flushPromises();
    expect(api).toHaveBeenCalledWith(expect.objectContaining({data:{operation:'plan_preview',files:[{id:'one', version:3, kind:'order'}]}}));
    expect(wrapper.text()).toContain('1210.80');
    await wrapper.vm.submit(wrapper.vm.plan, 'plan_start');
    expect(api.mock.calls.some(([c]) => c.data?.operation === 'plan_start')).toBe(false);
    wrapper.vm.checked = true;
    await wrapper.setProps({files:[{...file, version:4}]});
    expect(wrapper.vm.plan).toBeNull();
    expect(wrapper.vm.checked).toBe(false);
    await wrapper.vm.submit(failed,'plan_resume');
    expect(api).toHaveBeenCalledWith(expect.objectContaining({data:{operation:'plan_resume',plan:'plan',coverage_confirmed:true}}));
    wrapper.unmount();
  });
});
