import { shallowMount, flushPromises } from '@vue/test-utils';
import { describe,it,expect,vi } from 'vitest';
const api=vi.hoisted(()=>({fetchAssignmentOptions:vi.fn(),fetchSpuAssignment:vi.fn(),saveSpuAssignment:vi.fn(),previewAssignmentImport:vi.fn(),confirmAssignmentImport:vi.fn(),downloadAssignmentTemplate:vi.fn()}));
vi.mock('../src/api/productAssignments',()=>api);
vi.mock('../src/api/products',()=>({fetchProductMasterList:vi.fn(async()=>({success:true,data:[{id:2,spu_code:'NEW',legacy_spu_code:'OLD'}]}))}));
import Dialog from '../src/components/products/SpuAssignmentDialog.vue';
describe('SPU assignment',()=>{it('loads multiple owners and saves selected people by ids',async()=>{
api.fetchAssignmentOptions.mockResolvedValue({success:true,data:[{id:1,name:'张三'},{id:2,name:'李四'}]});api.fetchSpuAssignment.mockResolvedValue({success:true,data:{owner_ids:[1,2],leader_id:2}});api.saveSpuAssignment.mockResolvedValue({success:true});
const w=shallowMount(Dialog,{props:{modelValue:false}});await w.setProps({modelValue:true});await flushPromises();w.vm.selected=2;await w.vm.load();expect(w.vm.owners).toEqual([1,2]);expect(w.vm.leader).toBe(2);w.vm.owners=[2];w.vm.leader=null;await w.vm.save();expect(api.saveSpuAssignment).toHaveBeenCalledWith(2,{owner_ids:[2],leader_id:null});expect(w.emitted('saved')).toHaveLength(1);
});});
it('previews Excel and sends original rows only after valid confirmation, retaining failed input',async()=>{
const rows=[{spu_code:'NEW',legacy_spu_code:'OLD',owner_names:'张三;李四',leader_name:''}];
api.previewAssignmentImport.mockResolvedValue({success:true,data:{rows,results:[{row_number:2,status:'error',errors:['人员不存在']}],valid:false,error_count:1}});
const w=shallowMount(Dialog,{props:{modelValue:true}});const event={target:{files:[new File(['excel'],'owners.xlsx')],value:'file'}};await w.vm.previewFile(event);await w.vm.importRows();expect(api.confirmAssignmentImport).not.toHaveBeenCalled();
api.previewAssignmentImport.mockResolvedValue({success:true,data:{rows,results:[{row_number:2,status:'ready',errors:[]}],valid:true,error_count:0}});await w.vm.previewFile(event);api.confirmAssignmentImport.mockResolvedValue({success:false,message:'服务器拒绝'});await w.vm.importRows();expect(api.confirmAssignmentImport).toHaveBeenCalledWith(rows);expect(w.vm.preview.rows).toEqual(rows);expect(w.vm.error).toBe('服务器拒绝');
});
