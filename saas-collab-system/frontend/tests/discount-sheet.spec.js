import { describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { defineComponent } from 'vue';
import { copyConfig } from '../src/api/discounts';
import { assignSheetCell, fillSheet, pasteSheet, sheetFields, sheetIssues } from '../src/views/marketing/discountSheet';
import DiscountQuickSheet from '../src/views/marketing/DiscountQuickSheet.vue';

const stores=[{id:1,code:'SP1',authorization:{read:true,label:'读取通过'}},{id:2,code:'SP2',authorization:{read:true,label:'读取通过'}}];
const activities=[{id:10,name:'活动甲'},{id:11,name:'活动乙'}];
const row=(extra={})=>({...copyConfig({},[]),...extra});
const fields=sheetFields(false);
describe('discount sheet data operations',()=>{
  it('pastes Excel with blank first specification without shifting columns',()=>{
    const result=pasteSheet([row()], 'HY271\t\tI\t600\nHY271\t\tJ\t670\n',0,2,fields,stores,false);
    expect(result).toHaveLength(2);expect(result[0]).toMatchObject({spu:'HY271',spec1:'',spec2:'I',price:'600'});
    expect(result[1]).toMatchObject({spec2:'J',price:'670'});
  });
  it('rejects an overflowing paste atomically',()=>{
    const original=[row({price:'50'})];
    expect(()=>pasteSheet(original,'600\textra',0,5,fields,stores,false)).toThrow('范围');
    expect(original[0].price).toBe('50');
    expect(()=>pasteSheet(original,Array(201).fill('A').join('\n'),0,2,fields,stores,false)).toThrow('200');
  });
  it('resolves store codes and never carries old-store activity identities',()=>{
    const r=row({store_id:1,activity_ids:[10],activities});assignSheetCell(r,'store_id','SP2',stores,false);
    expect(r).toMatchObject({store_id:2,activity_ids:[],activities:[],activitiesPending:true});
  });
  it('repeats selected rows without incrementing prices and refuses cross-store activities',()=>{
    const rows=[row({price:'600'}),row({price:'670'}),row(),row()];
    const next=fillSheet(rows,{r0:0,r1:1,c0:5,c1:5},3,fields,stores,false);
    expect(next.map(r=>r.price)).toEqual(['600','670','600','670']);expect(rows[2].price).toBe('');
    expect(()=>fillSheet([row({store_id:1,activity_ids:[10],activities}),row({store_id:2})],{r0:0,r1:0,c0:1,c1:1},1,fields,stores,false)).toThrow('跨店铺');
  });
  it('allows specific-over-SPU rules while blocking equal-priority conflicts',()=>{
    const general=row({store_id:1,activity_ids:[10],spu:'ABC',price:'10'}),specific=row({...general,key:'specific',spec2:'I',price:'12'});
    expect(sheetIssues([general,specific],stores,false)).toEqual([[],[]]);
    expect(sheetIssues([general,row({...general,price:'11'})],stores,false)[0]).toContainEqual({field:'price',message:'同级配置冲突'});
    expect(sheetIssues([row()],stores,false)).toEqual([[]]);
  });
  it('preserves Lazada date intent on fill and clear',()=>{
    const lzFields=sheetFields(true),first=row({store_id:1,time_mode:'set',start:'2026-12-08T10:00',end:'2026-12-09T10:00'});
    const next=fillSheet([first,row()],{r0:0,r1:0,c0:5,c1:7},1,lzFields,stores,true);
    expect(next[1]).toMatchObject({time_mode:'set',start:first.start,end:first.end});
    assignSheetCell(next[1],'start','',stores,true);expect(next[1].end).toBe(first.end);
  });
});
const button=defineComponent({props:['disabled'],emits:['click'],template:'<button :disabled="disabled" @click="$emit(\'click\',$event)"><slot/></button>'});
function setup(initial=[row()],options={},teleport=true){
  const loader=vi.fn().mockResolvedValue(activities);
  const wrapper=mount(DiscountQuickSheet,{props:{modelValue:initial,stores,canExecute:true,priceLabel:()=> '待预览',loadActivities:loader,...options},global:{stubs:{ElButton:button,teleport}}});
  wrapper.vm.$.emit = new Proxy(wrapper.vm.$.emit, {apply(target,thisArg,args){const result=Reflect.apply(target,thisArg,args);if(args[0]==='update:modelValue')wrapper.setProps({modelValue:args[1]});return result;}});
  return {wrapper,loader};
}
const click=async(w,text)=>w.findAll('button').find(b=>b.text()===text).trigger('click');
describe('discount sheet interaction',()=>{
  it.each([['spu','HYYL510'],['spec1','01'],['spec2','120'],['price','229']])('keeps the first typed character in %s',async(field,value)=>{
    const {wrapper:w}=setup([row({[field]:'old'})]);
    try {
      const cell=w.get(`[data-row="0"][data-col="${fields.indexOf(field)}"]`);
      await cell.trigger('pointerdown');
      await cell.get('.cell-focus').trigger('keydown',{key:value[0]});
      await flushPromises();
      const input=w.get('input.cell-editor');
      expect(input.element.value).toBe(value[0]);
      expect([input.element.selectionStart,input.element.selectionEnd]).toEqual([1,1]);
      input.element.setRangeText(value.slice(1));
      await input.trigger('input');
      await input.trigger('keydown',{key:'Tab'});
      expect(w.props('modelValue')[0][field]).toBe(value);
    } finally { w.unmount(); }
  });
  it.each(['dblclick','enter'])('selects existing text on %s without changing the value',async(mode)=>{
    const {wrapper:w}=setup([row({spec1:'01'})]);
    try {
      const cell=w.get('[data-row="0"][data-col="3"]');
      if(mode==='dblclick')await cell.trigger('dblclick');
      else await cell.get('.cell-focus').trigger('keydown',{key:'Enter'});
      await flushPromises();
      const input=w.get('input.cell-editor').element;
      expect(input.value).toBe('01');
      expect([input.selectionStart,input.selectionEnd]).toEqual([0,2]);
    } finally { w.unmount(); }
  });
  it('renders the real popover outside the sheet and keeps it within the viewport',async()=>{
    const bounds=vi.spyOn(HTMLElement.prototype,'getBoundingClientRect').mockImplementation(function(){
      return this.classList.contains('sheet-popover')?{height:340,width:290}:
        {left:window.innerWidth-60,top:window.innerHeight-68,bottom:window.innerHeight-38,width:100,height:30};
    });
    const {wrapper:w}=setup([row()],{},false);
    try{
      await w.find('[data-row="0"][data-col="0"]').trigger('dblclick');await flushPromises();
      const menu=document.querySelector('body > .sheet-popover');expect(menu).not.toBeNull();
      expect(w.element.contains(menu)).toBe(false);
      expect(parseFloat(menu.style.left)).toBeLessThanOrEqual(window.innerWidth-290-8);
      expect(parseFloat(menu.style.top)).toBe(window.innerHeight-68-340-4);
      menu.querySelector('.sheet-options').dispatchEvent(new Event('scroll'));
      expect(document.querySelector('body > .sheet-popover')).toBe(menu);
      window.dispatchEvent(new Event('resize'));await flushPromises();
      expect(document.querySelector('body > .sheet-popover')).toBeNull();
      await w.find('[data-row="0"][data-col="0"]').trigger('dblclick');await flushPromises();
      window.dispatchEvent(new Event('scroll'));await flushPromises();
      expect(document.querySelector('body > .sheet-popover')).toBeNull();
    }finally{w.unmount();bounds.mockRestore();}
    expect(document.querySelector('body > .sheet-popover')).toBeNull();
  });
  it('accepts manual counts with Enter and rejects invalid or overflowing counts',async()=>{
    const {wrapper:w}=setup();const count=w.find('input[aria-label="增加行数"]');
    await count.setValue('7');await count.trigger('keydown.enter');await flushPromises();expect(w.props('modelValue')).toHaveLength(8);
    for(const invalid of ['','0','-1','1.5']){await count.setValue(invalid);await click(w,'＋ 增加行');await flushPromises();expect(w.props('modelValue')).toHaveLength(8);expect(w.text()).toContain('大于0的整数');}
    await count.setValue('193');await click(w,'＋ 增加行');await flushPromises();expect(w.props('modelValue')).toHaveLength(8);expect(w.text()).toContain('最多 200 行');
    await count.setValue('192');await click(w,'＋ 增加行');await flushPromises();expect(w.props('modelValue')).toHaveLength(200);w.unmount();
  });

  it('pastes store and named activities together, resolving only after the store directory',async()=>{
    const {wrapper:w,loader}=setup();
    await w.find('[data-row="0"][data-col="0"]').trigger('pointerdown');await w.find('[data-row="0"][data-col="0"] button').trigger('paste',{clipboardData:{getData:()=> 'SP1\t活动乙\tHY271\t\tI\t600\nSP1\t\tHY271\t\tJ\t670'}});await flushPromises();
    expect(loader).toHaveBeenCalledTimes(1);expect(w.props('modelValue')).toHaveLength(2);
    expect(w.props('modelValue')[0]).toMatchObject({store_id:1,activity_ids:[11],spu:'HY271',spec1:'',spec2:'I',price:'600',activitiesPending:false});
    expect(w.props('modelValue')[1]).toMatchObject({store_id:1,activity_ids:[],spec2:'J'});w.unmount();
  });
  it('blocks a pasted activity from another store after the directory is read',async()=>{
    const {wrapper:w}=setup();
    await w.find('[data-row="0"][data-col="0"]').trigger('pointerdown');await w.find('[data-row="0"][data-col="0"] button').trigger('paste',{clipboardData:{getData:()=> 'SP1\t别店活动\tHY271\t\tI\t600'}});await flushPromises();
    expect(w.props('modelValue')[0]).toMatchObject({store_id:1,activity_ids:[],activitiesPending:false});
    expect(w.props('modelValue')[0].activityError).toContain('不属于');expect(w.findAll('button').find(b=>b.text()==='预览改价').attributes('disabled')).toBeDefined();w.unmount();
  });
  it('rejects unauthorized stores from pasted and existing rows',()=>{
    const denied={id:3,code:'SP3',authorization:{read:false}};
    expect(()=>assignSheetCell(row(),'store_id','SP3',[...stores,denied],false)).toThrow('尚未授权');
    expect(sheetIssues([row({store_id:3,spu:'A',price:'1',activity_ids:[10]})],[...stores,denied],false)[0]).toContainEqual({field:'store_id',message:'店铺尚未授权'});
  });
  it('refreshes an expired 24-hour directory before allowing activity selection',async()=>{
    const {wrapper:w,loader}=setup();
    await w.find('[data-row="0"][data-col="0"]').trigger('dblclick');
    await w.findAll('.sheet-options button').find(b=>b.text().startsWith('SP1')).trigger('click');await flushPromises();
    const clock=vi.spyOn(Date,'now').mockReturnValue(Date.now()+24*60*60*1000+1);
    try{
      await w.find('[data-row="0"][data-col="1"]').trigger('dblclick');await flushPromises();
      expect(loader).toHaveBeenCalledTimes(2);expect(w.find('.sheet-popover').exists()).toBe(false);
      expect(w.props('modelValue')[0].activity_ids).toEqual([10,11]);
    }finally{clock.mockRestore();w.unmount();}
  });
  it('does not dispatch queued directories after unmount',async()=>{
    const {wrapper:w,loader}=setup();let done;loader.mockImplementationOnce(()=>new Promise(r=>{done=r;}));
    await w.find('[data-row="0"][data-col="0"]').trigger('pointerdown');await w.find('[data-row="0"][data-col="0"] button').trigger('paste',{clipboardData:{getData:()=> 'SP1\nSP2'}});await flushPromises();
    w.unmount();done(activities);await flushPromises();expect(loader).toHaveBeenCalledTimes(1);
  });
  it('adds and deletes rows, clears with confirmation and can undo',async()=>{
    const {wrapper:w}=setup([row({spu:'ABC'})]);
    await w.find('input[aria-label="增加行数"]').setValue('100');await click(w,'＋ 增加行');await flushPromises();
    expect(w.props('modelValue')).toHaveLength(101);expect(w.findAll('tbody tr')).toHaveLength(50);
    await click(w,'清空全部');expect(w.props('modelValue')[0].spu).toBe('ABC');
    await click(w,'确认清空');await flushPromises();expect(w.props('modelValue')[0].spu).toBe('');expect(w.props('modelValue')).toHaveLength(101);
    await click(w,'撤销');await flushPromises();expect(w.props('modelValue')[0].spu).toBe('ABC');
    await w.find('input[aria-label="选择第1行"]').setValue(true);await click(w,'删除行');await flushPromises();expect(w.props('modelValue')).toHaveLength(100);w.unmount();
  });
  it('single click selects without opening a menu; double click edits; shop directory is reused',async()=>{
    const {wrapper:w,loader}=setup([row(),row()]);
    await w.find('[data-row="0"][data-col="0"]').trigger('pointerdown');expect(w.find('.sheet-popover').exists()).toBe(false);
    for(const index of [0,1]){await w.find(`[data-row="${index}"][data-col="0"]`).trigger('dblclick');await flushPromises();await w.findAll('.sheet-options button').find(b=>b.text().startsWith('SP1')).trigger('click');await flushPromises();}
    expect(loader).toHaveBeenCalledTimes(1);expect(w.props('modelValue').map(r=>r.activity_ids)).toEqual([[10,11],[10,11]]);w.unmount();
  });
  it('pastes without catalog requests and excludes empty rows from preview',async()=>{
    const {wrapper:w,loader}=setup([row({store_id:1,activities,activity_ids:[10]}),row()]);
    await w.find('[data-row="0"][data-col="2"]').trigger('pointerdown');
    await w.find('[data-row="0"][data-col="2"] button').trigger('paste',{clipboardData:{getData:()=> 'HY271\t\tI\t600'}});await flushPromises();
    expect(loader).not.toHaveBeenCalled();await click(w,'预览改价');
    expect(w.emitted('preview')[0][0]).toHaveLength(1);expect(w.emitted('preview')[0][0][0]).toMatchObject({spec1:'',spec2:'I',price:'600'});w.unmount();
  });
  it('does not accept edits while a request is running',async()=>{
    const {wrapper:w}=setup([row({spu:'ABC'})],{disabled:true});await w.find('[data-row="0"][data-col="2"]').trigger('dblclick');expect(w.find('.cell-editor').exists()).toBe(false);expect(w.emitted('update:modelValue')).toBeUndefined();w.unmount();
  });
  it('keeps Lazada dates read-only until explicit set mode, and sends no activity read',async()=>{
    const {wrapper:w,loader}=setup([row()],{isLz:true});
    await w.find('[data-row="0"][data-col="6"]').trigger('dblclick');expect(w.find('.cell-editor').exists()).toBe(false);expect(w.text()).toContain('默认保留平台原时间');
    await w.find('[data-row="0"][data-col="5"]').trigger('dblclick');await w.findAll('.sheet-options button').find(b=>b.text()==='统一设置日期').trigger('click');await flushPromises();
    await w.find('[data-row="0"][data-col="6"]').trigger('dblclick');expect(w.find('.cell-editor').attributes('type')).toBe('datetime-local');
    expect(loader).not.toHaveBeenCalled();w.unmount();
  });
  it('serializes different-store activity reads when pasting many stores',async()=>{
    const {wrapper:w,loader}=setup();let resolveFirst;
    loader.mockImplementationOnce(()=>new Promise(resolve=>{resolveFirst=resolve;}));
    await w.find('[data-row="0"][data-col="0"]').trigger('pointerdown');await w.find('[data-row="0"][data-col="0"] button').trigger('paste',{clipboardData:{getData:()=> 'SP1\nSP2'}});await flushPromises();
    expect(loader).toHaveBeenCalledTimes(1);resolveFirst(activities);await flushPromises();expect(loader).toHaveBeenCalledTimes(2);w.unmount();
  });
});
