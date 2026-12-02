import {mount,flushPromises} from '@vue/test-utils';
import {afterEach,describe,it,expect,vi} from 'vitest';
import PageRegionCapture from '../src/components/issueTracking/PageRegionCapture.vue';
const ctx={clearRect:vi.fn(),drawImage:vi.fn(),save:vi.fn(),restore:vi.fn(),beginPath:vi.fn(),rect:vi.fn(),fill:vi.fn(),strokeRect:vi.fn(),clip:vi.fn(),translate:vi.fn(),fillRect:vi.fn(),moveTo:vi.fn(),lineTo:vi.fn(),stroke:vi.fn(),fillText:vi.fn()};
const old={context:HTMLCanvasElement.prototype.getContext,toBlob:HTMLCanvasElement.prototype.toBlob,create:URL.createObjectURL,revoke:URL.revokeObjectURL,Image:globalThis.Image};
afterEach(()=>{HTMLCanvasElement.prototype.getContext=old.context;HTMLCanvasElement.prototype.toBlob=old.toBlob;URL.createObjectURL=old.create;URL.revokeObjectURL=old.revoke;globalThis.Image=old.Image;document.body.querySelectorAll('.tracking-region-overlay').forEach(el=>el.remove());});
describe('圈选遮挡与覆盖层清理',()=>{
 it('导出等待期间锁定编辑控件，撤销不能移除遮挡且结果保持 redacted',async()=>{
  HTMLCanvasElement.prototype.getContext=()=>ctx;let finishExport;HTMLCanvasElement.prototype.toBlob=function(cb){finishExport=cb;};
  URL.createObjectURL=vi.fn().mockReturnValue('blob:frame');URL.revokeObjectURL=vi.fn();globalThis.Image=class{set src(v){}async decode(){}};
  const w=mount(PageRegionCapture,{props:{frame:{area:{left:0,top:0,width:100,height:100},blob:new window.Blob(['frame']),text:[]}},attachTo:document.body});await flushPromises();
  const canvas=document.body.querySelector('canvas');canvas.getBoundingClientRect=()=>({left:0,top:0});const drag=async(x,y,X,Y)=>{canvas.dispatchEvent(new MouseEvent('pointerdown',{clientX:x,clientY:y,button:0,bubbles:true}));canvas.dispatchEvent(new MouseEvent('pointermove',{clientX:X,clientY:Y,button:0,bubbles:true}));canvas.dispatchEvent(new MouseEvent('pointerup',{clientX:X,clientY:Y,button:0,bubbles:true}));await flushPromises();};
  await drag(10,10,60,60);[...document.body.querySelectorAll('button')].find(b=>b.textContent==='遮挡').click();await drag(20,20,30,30);
  const undo=[...document.body.querySelectorAll('button')].find(b=>b.textContent==='撤销');expect(undo.disabled).toBe(false);
  [...document.body.querySelectorAll('button')].find(b=>b.textContent==='确认并进入跟踪').click();await flushPromises();
  expect(finishExport).toBeTypeOf('function');expect([...document.body.querySelectorAll('button')].filter(b=>['矩形','箭头','文字','遮挡','撤销','重新框选'].includes(b.textContent)).every(b=>b.disabled)).toBe(true);
  finishExport(new window.Blob(['png'],{type:'image/png'}));await flushPromises();expect(w.emitted('selected')?.[0][0]).toMatchObject({text:'',redacted:true});w.unmount();
 });
 it('Esc 取消后卸载会恢复原页面滚动并释放覆盖层资源',async()=>{
  HTMLCanvasElement.prototype.getContext=()=>ctx;URL.createObjectURL=vi.fn().mockReturnValue('blob:frame');URL.revokeObjectURL=vi.fn();globalThis.Image=class{set src(v){}async decode(){}};
  const bodyBefore=document.body.style.overflow,htmlBefore=document.documentElement.style.overflow;const w=mount(PageRegionCapture,{props:{frame:{area:{left:0,top:0,width:100,height:100},blob:new window.Blob(['frame']),text:[]}},attachTo:document.body});await flushPromises();
  expect(document.body.style.overflow).toBe('hidden');window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));expect(w.emitted('cancel')).toHaveLength(1);w.unmount();expect(document.body.style.overflow).toBe(bodyBefore);expect(document.documentElement.style.overflow).toBe(htmlBefore);expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:frame');
 });
});
