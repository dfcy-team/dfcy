import {mount,flushPromises} from '@vue/test-utils';
import {it,expect,vi} from 'vitest';
import Editor from '../src/components/supply-chain/HistoricalTaxEditor.vue';
const stubs={'el-button':{template:'<button><slot/></button>'},'el-dialog':{props:['modelValue'],template:'<section v-if="modelValue"><slot/><slot name="footer"/></section>'},'el-form':{template:'<form><slot/></form>'},'el-form-item':{template:'<div><slot/></div>'},'el-input':true,'el-table':true,'el-table-column':true,'el-alert':{props:['title'],template:'<p role="alert">{{title}}</p>'}};
it('retains the dialog and server error when a previously previewed revision is rejected',async()=>{
 const request=vi.fn().mockResolvedValueOnce({success:true,data:{can_manage:true,history:[],source_version:2,version:0,summary:{}}})
 .mockResolvedValueOnce({success:true,data:{due_amount:'10'}})
 .mockResolvedValueOnce({success:false,message:'税费版本已变化，请刷新。'});
 const w=mount(Editor,{props:{id:7,canManage:true,request},global:{stubs}});
 const click=async text=>{await w.findAll('button').find(b=>b.text()===text).trigger('click');await flushPromises();};
 await click('维护历史税费');await click('预览');await click('确认保存');
 expect(request).toHaveBeenCalledTimes(3);
 expect(w.find('section').exists()).toBe(true);
 expect(w.text()).toContain('税费版本已变化');
 expect(w.emitted('updated')).toBeUndefined();w.unmount();
});
