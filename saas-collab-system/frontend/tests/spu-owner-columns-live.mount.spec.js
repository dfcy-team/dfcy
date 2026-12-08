import { mount, flushPromises } from '@vue/test-utils';
import { nextTick } from 'vue';
import { it, expect, vi } from 'vitest';
import ElementPlus from 'element-plus';
vi.mock('../src/api/products', async original => {const m=await original();return Object.fromEntries(Object.entries(m).map(([k,v])=>[k,typeof v==='function'?vi.fn(async()=>({success:true,data:{results:[],count:0}})):v]));});
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({currentUser:{is_superuser:false},hasPermission:()=>true})}));
import Page from '../src/views/products/ProductMasterList.vue';
global.ResizeObserver=class{observe(){}unobserve(){}disconnect(){}};
it('current source renders owners, leader and unassigned placeholders',async()=>{
 const w=mount(Page,{attachTo:document.body,global:{plugins:[ElementPlus],stubs:{SpuAssignmentDialog:true,SkuGenerationDialog:true,RouterLink:true}}});
 try{await flushPromises();w.vm.rows=[{id:1,spu_code:'A',owner_names:['张三','李四'],leader_name:'王五'},{id:2,spu_code:'B',owner_names:[],leader_name:''}];await nextTick();await new Promise(r=>setTimeout(r,100));expect(w.text()).toContain('张三、李四');expect(w.text()).toContain('王五');expect(w.text()).toContain('未设置');}finally{w.unmount();}
});
