import {describe,it,expect,vi,afterEach} from 'vitest';
import {selectedText,snapshotText,freezeWorkspace} from '../src/components/issueTracking/pageRegion';
import html2canvas from 'html2canvas';
vi.mock('html2canvas',()=>({default:vi.fn()}));
afterEach(()=>{vi.restoreAllMocks();vi.clearAllMocks();document.querySelector('#workspace-content')?.remove();});

const glyph=(text,left,right=left+5)=>({text,boxes:[{left,right,top:2,bottom:8}]});
describe('原页面选区文字提取',()=>{
  it('只保留完全落在选区内的字符，部分相交的字符串不泄漏',()=>{
    const text=selectedText([[glyph('密',-3),glyph('钥',2),glyph('值',8),glyph('尾',17)]],{x:0,y:0,w:15,h:10});
    expect(text).toBe('钥值');
  });
  it('不同来源中相同的值都会保留',()=>{
    const text=selectedText([[glyph('重',0),glyph('复',6)],[glyph('重',0),glyph('复',6)]],{x:0,y:0,w:30,h:10});
    expect(text).toBe('重复\n重复');
  });
  it('aria-hidden 内容同时从文字和截图隐藏，截图仍保留原始布局节点',async()=>{
    const root=document.createElement('main'),privateEl=document.createElement('div');root.id='workspace-content';privateEl.setAttribute('aria-hidden','true');privateEl.textContent='隐藏金额';root.append(privateEl);document.body.append(root);
    vi.spyOn(root,'getBoundingClientRect').mockReturnValue({left:0,top:0,right:100,bottom:100,width:100,height:100});vi.spyOn(privateEl,'getBoundingClientRect').mockReturnValue({left:1,top:1,right:50,bottom:20,width:49,height:19});
    expect(snapshotText(root,{left:0,top:0,right:100,bottom:100})).toEqual([]);
    html2canvas.mockImplementation(async (element,options)=>{
      const clone=element.cloneNode(true);options.onclone(document,clone);
      expect(clone.children).toHaveLength(1);
      expect(clone.firstElementChild.style.visibility).toBe('hidden');
      return {toBlob:callback=>callback(new Blob(['png']))};
    });
    const frame=await freezeWorkspace(true);expect(frame.blob.size).toBeGreaterThan(0);root.remove();
  });
  it('文本字符被滚动容器内边框与裁剪边界遮住时不进入采集',()=>{
    const root=document.createElement('main'),scroller=document.createElement('div'),span=document.createElement('span');root.id='workspace-content';scroller.style.overflow='auto';span.textContent='AB';scroller.append(span);root.append(scroller);document.body.append(root);
    vi.spyOn(root,'getBoundingClientRect').mockReturnValue({left:0,top:0,right:200,bottom:100,width:200,height:100});vi.spyOn(scroller,'getBoundingClientRect').mockReturnValue({left:10,top:10,right:110,bottom:70,width:100,height:60});
    Object.defineProperties(scroller,{offsetWidth:{value:100},offsetHeight:{value:60},clientLeft:{value:2},clientTop:{value:2},clientWidth:{value:80},clientHeight:{value:40}});
    vi.spyOn(span,'getBoundingClientRect').mockReturnValue({left:80,top:20,right:100,bottom:35,width:20,height:15});
    const range={start:0,end:2,selectNodeContents(){this.start=0;this.end=2;},setStart(_n,i){this.start=i;},setEnd(_n,i){this.end=i;},getClientRects(){return [{left:this.start===0&&this.end===2?80:80+this.start*10,right:this.start===0&&this.end===2?100:90+this.start*10,top:20,bottom:35,width:10,height:15}];}};
    vi.spyOn(document,'createRange').mockReturnValue(range);
    expect(snapshotText(root,{left:0,top:0,right:200,bottom:100})).toEqual([[{text:'A',boxes:[{left:80,right:90,top:20,bottom:35}]}]]);root.remove();
  });
});
