// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { it, expect, vi } from 'vitest';
import ElementPlus from 'element-plus';
import LazadaBindings from './LazadaBindings.vue';
import { flashRequest } from '../../api/lazadaFlash';

vi.mock('../../api/lazadaFlash', () => ({ flashRequest: vi.fn() }));

it('loads binding status without writing, then requests matching only on explicit enable', async () => {
  const stores=[{id:1,code:'LZ1PH',state:'duplicate',shop:''}];
  flashRequest.mockResolvedValueOnce({enabled:false,online:false,stores})
    .mockResolvedValueOnce({requested:true}).mockResolvedValueOnce({enabled:true,online:true,stores});
  const wrapper=mount(LazadaBindings,{global:{plugins:[ElementPlus],stubs:{teleport:true}}});
  await wrapper.find('button').trigger('click');
  await flushPromises();
  expect(flashRequest.mock.calls).toEqual([['lazada/bindings/']]);
  expect(wrapper.text()).toContain('未收到近期心跳');
  await wrapper.findAll('button').find(b=>b.text()==='开启自动绑定').trigger('click');
  await flushPromises();
  expect(flashRequest.mock.calls.slice(1)).toEqual([['lazada/bindings/','post',{op:'enable'}],['lazada/bindings/']]);
  expect(wrapper.text()).toContain('关闭自动绑定');
  wrapper.unmount();
});

it('shows the active device and offers migration without generating a code on open', async () => {
  flashRequest.mockReset();
  flashRequest.mockResolvedValueOnce({device:'Office',paired:true,online:true,enabled:true,stores:[]});
  const wrapper=mount(LazadaBindings,{global:{plugins:[ElementPlus],stubs:{teleport:true}}});
  await wrapper.find('button').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('Office');
  expect(wrapper.text()).toContain('迁移到新电脑');
  expect(wrapper.text()).toContain('停用设备');
  expect(flashRequest.mock.calls).toEqual([['lazada/bindings/']]);
  wrapper.unmount();
});
