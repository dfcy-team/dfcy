import {describe,it,expect,vi,beforeEach} from 'vitest';
import {mount,flushPromises} from '@vue/test-utils';
import {dateFilters} from '../src/components/issueTracking/filters';
import TrackingFloat from '../src/components/issueTracking/TrackingFloat.vue';
const {freezeWorkspace}=vi.hoisted(()=>({freezeWorkspace:vi.fn()}));
vi.mock('../src/components/issueTracking/pageRegion',()=>({freezeWorkspace}));
vi.mock('vue-router',()=>({useRoute:()=>({path:'/test',fullPath:'/test'})}));
vi.mock('../src/api/issueTracking',()=>({tracking:vi.fn().mockResolvedValue({rules:[{menu_key:'/test',enabled:true,scope:'both'}],users:[],departments:[]})}));
vi.mock('../src/components/issueTracking/CaptureFlow.vue',()=>({default:{emits:['reselect'],template:'<button data-reselect @click="$emit(\'reselect\')">重新选择</button>'}}));
vi.mock('../src/components/issueTracking/PageRegionCapture.vue',()=>({default:{props:['frame'],emits:['selected','cancel'],template:'<button data-select @click="$emit(\'selected\',{image:null,text:\'已圈选\',redacted:false})">圈选完成</button>'}}));
function float(){return mount(TrackingFloat,{global:{stubs:{ElButton:{template:'<button><slot/></button>'},ElDrawer:{props:['modelValue'],emits:['closed'],template:'<aside v-if="modelValue"><slot/></aside>'}}}});}
describe('跟踪入口交互',()=>{
 beforeEach(()=>freezeWorkspace.mockResolvedValue({area:{left:0,top:0,width:100,height:100},blob:null,text:[]}));
 it('结束日期含北京时间全天；显式历史查询不截断30天',()=>{const f=dateFilters(['2026-01-01','2026-01-31'],'closed');expect(f.created_before).toBe('2026-01-31T23:59:59.999999+08:00');expect(f.all_history).toBe('true');expect(f.closed_after).toBeUndefined();expect(dateFilters(null,'closed',true).all_history).toBe('true');});
 it('普通点击先准备原页面圈选，确认选区后才打开抽屉',async()=>{const w=float();await flushPromises();await w.get('.tracking-float button').trigger('click');await flushPromises();expect(freezeWorkspace).toHaveBeenCalledWith(true);expect(w.find('[data-select]').exists()).toBe(true);expect(w.find('aside').exists()).toBe(false);await w.get('[data-select]').trigger('click');await flushPromises();expect(w.find('aside').exists()).toBe(true);expect(w.text()).toContain('重新选择');w.unmount();});
 it('拖动悬浮入口时不触发圈选，普通点击触发圈选',async()=>{const w=float();await flushPromises();freezeWorkspace.mockClear();const box=w.get('.tracking-float'),capture=vi.fn();box.element.setPointerCapture=capture;await box.trigger('pointerdown',{clientX:10,clientY:10,pointerId:1});await box.trigger('pointermove',{clientX:30,clientY:30,pointerId:1});await box.trigger('pointerup');expect(capture).toHaveBeenCalled();expect(freezeWorkspace).not.toHaveBeenCalled();w.unmount();const click=float();await flushPromises();freezeWorkspace.mockClear();await click.get('.tracking-float button').trigger('click');await flushPromises();expect(freezeWorkspace).toHaveBeenCalledTimes(1);click.unmount();});
});
