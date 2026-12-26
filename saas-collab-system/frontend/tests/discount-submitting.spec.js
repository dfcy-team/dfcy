import { expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';

vi.mock('../src/api/request', () => ({ default: async () => ({success:true, data:{rows:[]}}) }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({hasPermission:()=>true}) }));

it('shows an active write separately from an unresolved result', async () => {
  const w = mount(Workspace, {props:{platform:'shopee'}, global:{plugins:[ElementPlus]}});
  try {
    await flushPromises();
    const state = w.vm.$.setupState;
    state.record = {status:'running', rows:[
      {status:'uncertain', result:'submitting', message:'正在提交，结果须回查', target:{}},
      {status:'uncertain', message:'回查未确认', target:{}}
    ]};
    expect(state.countText({submitting:20, uncertain:1})).toBe('提交及回读中 20 · 待核对 1');
    expect(state.resultRows[0].failure).toBeFalsy();
    expect(state.resultRows[1].failure).toBeTruthy();
  } finally { w.unmount(); }
});
