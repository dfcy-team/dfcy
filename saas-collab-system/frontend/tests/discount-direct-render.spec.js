import { expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import ElementPlus from 'element-plus';
const request=vi.hoisted(()=>vi.fn());
vi.mock('../src/api/request',()=>({default:request}));
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({hasPermission:()=>true})}));
import Workspace from '../src/views/marketing/DiscountWorkspace.vue';
import { copyConfig } from '../src/api/discounts';

it.each(['shopee','tiktok','lazada'])('renders %s local confirmation and price history with actual Element components',async platform=>{
  const store={id:1,code:'TEST',currency:'PHP',timezone:'Asia/Manila',authorization:{read:true,write:true}};
  const target={op:'price',seller_sku:'TEST-A-80',rows:[2],before:{price:'320',original_price:'400'},after:{price:'312'},readback_price:'312',currency:'PHP'};
  request.mockReset().mockImplementation(async c=>{
    if(c.url.endsWith('workspace/'))return {success:true,data:{rows:[store]}};
    if(c.url.endsWith('draft/'))return {success:true,data:{id:'sheet',revision:'v1'}};
    if(c.url.endsWith('submit/'))return {success:true,data:{id:'test'}};
    if(c.url.endsWith('batches/test/'))return {success:true,data:{id:'test',source:'quick',status:'succeeded',rows:[{store_id:1,store__code:'TEST',status:'succeeded',target}]}};
    return {success:true,data:{rows:[]}};
  });
  const w=mount(Workspace,{props:{platform},attachTo:document.body,global:{plugins:[ElementPlus]}});
  try{
    await flushPromises();
    const state=w.vm.$.setupState;
    state.configs=[copyConfig({},[]),{...copyConfig({},[]),store_id:1,activity_ids:platform==='lazada'?[]:[3],activities:[{id:3,name:'TEST-ACT'}],spu:'TEST',spec2:'80',price:'312'}];
    await flushPromises();
    const sheet=w.find('.sheet-table');
    expect(sheet.text()).not.toContain('原价');expect(sheet.text()).not.toContain('原折扣价');
    expect(sheet.text()).toContain('PHP');
    request.mockClear();
    await w.find('.quick-footer button').trigger('click');await flushPromises();
    expect(request).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain('仅检查了填写内容');
    const button=[...document.body.querySelectorAll('button')].find(b=>b.textContent.trim()==='确认执行');
    expect(button).toBeTruthy();button.click();await flushPromises();await flushPromises();
    expect(request.mock.calls.filter(([c])=>c.method==='post').map(([c])=>c.url.split('/').at(-2))).toEqual(['draft','submit']);
    const table=document.querySelector('.execution-items');
    const headers=[...table.querySelectorAll('thead th')].map(el=>el.textContent.trim());
    const cells=[...table.querySelectorAll('tbody tr:first-child td')].map(el=>el.textContent.trim());
    expect(cells[headers.indexOf('原折扣价')]).toBe('320');
    expect(cells[headers.indexOf('回读价')]).toBe('312');
    expect(document.body.textContent).toContain('第 2 行');
  }finally{w.unmount();document.body.innerHTML='';}
});
