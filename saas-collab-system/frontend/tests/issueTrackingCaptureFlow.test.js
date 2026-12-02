import {mount,flushPromises} from '@vue/test-utils';
import {describe,it,expect,vi,afterEach} from 'vitest';
import CaptureFlow from '../src/components/issueTracking/CaptureFlow.vue';

const FormStub={props:['initialDescription','initialScreenshot','hideCapture'],template:'<div data-form />'};
const stubs={ElButton:{props:['disabled'],template:'<button :disabled="disabled"><slot/></button>'},ElInput:{props:['modelValue'],template:'<textarea :value="modelValue"/>'},ElImage:{props:['src'],template:'<img :src="src" />'},ElAlert:true};
const wrappers=[];
URL.createObjectURL=vi.fn().mockReturnValue('blob:test');URL.revokeObjectURL=vi.fn();
afterEach(()=>{wrappers.splice(0).forEach(w=>w.unmount());vi.restoreAllMocks();});
function mountFlow(props){const w=mount(CaptureFlow,{props:{context:{},candidates:{users:[],departments:[]},...props},global:{stubs:{...stubs,IssueForm:FormStub}}});wrappers.push(w);return w;}
describe('已确认页面圈选进入跟踪表单',()=>{
  it('把初始截图直接带入IssueForm，并保留确认的说明',async()=>{
    const image=new window.Blob(['confirmed'],{type:'image/png'});URL.createObjectURL.mockReturnValue('blob:confirmed');
    const w=mountFlow({canContinue:true,initialImage:image,initialDescription:'订单 42'});
    expect(w.find('img').attributes('src')).toBe('blob:confirmed');
    await w.findAll('button').find(b=>b.text().includes('下一步')).trigger('click');await flushPromises();
    expect(w.findComponent(FormStub).props()).toMatchObject({initialScreenshot:image,initialDescription:'订单 42',hideCapture:true});
  });
  it('办理人不可用时不允许进入IssueForm，候选就绪后可以继续',async()=>{
    const w=mountFlow({canContinue:false,initialImage:new window.Blob(['ok'],{type:'image/png'})});
    const next=w.findAll('button').find(b=>b.text().includes('下一步'));
    expect(next.attributes('disabled')).toBeDefined();await next.trigger('click');await flushPromises();
    expect(w.findComponent(FormStub).exists()).toBe(false);
    await w.setProps({canContinue:true});await next.trigger('click');await flushPromises();
    expect(w.findComponent(FormStub).exists()).toBe(true);
  });
});
