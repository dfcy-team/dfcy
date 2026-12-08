import { mount, flushPromises } from '@vue/test-utils';
import { nextTick } from 'vue';
import { it, expect, vi } from 'vitest';
import ElementPlus from 'element-plus';
vi.mock('../src/api/products', async original => {const m=await original();return Object.fromEntries(Object.entries(m).map(([k,v])=>[k,typeof v==='function'?vi.fn(async()=>({success:true,data:{results:[],count:0}})):v]));});
vi.mock('../src/stores/auth',()=>({useAuthStore:()=>({currentUser:{is_superuser:false},hasPermission:()=>true})}));
import Page from '../src/views/products/ProductMasterList.vue';
global.ResizeObserver=class{observe(){}unobserve(){}disconnect(){}};
it('current source parent opens and closes assignment through reactive v-model',async()=>{
 const Dialog={props:['modelValue'],emits:['update:modelValue'],template:'<div v-if="modelValue" data-testid="assignment-dialog"><button @click="$emit(\'update:modelValue\',false)">关闭</button></div>'};
 const w=mount(Page,{attachTo:document.body,global:{plugins:[ElementPlus],stubs:{SpuAssignmentDialog:Dialog,SkuGenerationDialog:true,RouterLink:true}}});
 try{await flushPromises();const b=w.findAll('button').find(b=>b.text()==='管理SPU负责人');expect(b).toBeTruthy();await b.trigger('click');await nextTick();expect(w.find('[data-testid="assignment-dialog"]').exists()).toBe(true);await w.find('[data-testid="assignment-dialog"] button').trigger('click');await nextTick();expect(w.find('[data-testid="assignment-dialog"]').exists()).toBe(false);}finally{w.unmount();}
});
