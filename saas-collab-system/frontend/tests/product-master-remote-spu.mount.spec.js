import {mount,flushPromises} from '@vue/test-utils';
import {nextTick} from 'vue';import {it,expect,vi}from'vitest';import ElementPlus,{ElSelect}from'element-plus';
const {fetchList}=vi.hoisted(()=>({fetchList:vi.fn(async(params)=>({success:true,data:{results:params?.search==='102030005'?[{id:387,spu_code:'102030005',product_name:'舒棉绒沙发巾',product_type:'standard',category_node:47}]:[],count:1}}))}));
vi.mock('../src/api/products',async original=>{const m=await original();return Object.fromEntries(Object.entries(m).map(([key,value])=>[key,key==='fetchProductMasterList'?fetchList:typeof value==='function'?vi.fn(async()=>({success:true,data:{results:[]}})):value]));});
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({currentUser:{is_superuser:false},hasPermission:()=>true})}));
import Page from '../src/views/products/ProductMasterList.vue';
it('searches and selects an SPU in one remote dropdown then finds the selected target',async()=>{
 global.ResizeObserver=class{observe(){}unobserve(){}disconnect(){}};
 const wrapper=mount(Page,{attachTo:document.body,global:{plugins:[ElementPlus],stubs:{SkuGenerationDialog:true,RouterLink:true}}});await flushPromises();
 wrapper.vm.createForm.spu_mode='existing';wrapper.vm.createOpen=true;await nextTick();await flushPromises();
 const select=wrapper.findAllComponents(ElSelect).find(s=>s.props('remote'));
 expect(select).toBeTruthy();expect(select.props('filterable')).toBe(true);
 await select.find('input').setValue('102030005');await new Promise(r=>setTimeout(r,700));await flushPromises();
 expect(fetchList).toHaveBeenCalledWith(expect.objectContaining({search:'102030005',page_size:100}));
 expect(select.findAllComponents({name:'ElOption'}).some(o=>o.props('value')===387)).toBe(true);
 wrapper.vm.categories=[{id:47,level:3,is_active:true,parent:17}];
 select.vm.$emit('update:modelValue',387);await nextTick();
 await wrapper.vm.saveProduct();await nextTick();
 expect(wrapper.vm.skuTarget.id).toBe(387);
 expect(wrapper.vm.skuTarget.spu_code).toBe('102030005');
 wrapper.unmount();
});

