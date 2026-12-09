import html2canvas from 'html2canvas';
import { workspace, isVisibleBusinessElement, CAPTURE_EXCLUDED } from './capture';

const contains = (area, box) => box.left >= area.left - .5 && box.right <= area.right + .5 && box.top >= area.top - .5 && box.bottom <= area.bottom + .5;
function clippedArea(element, root, area) {
  const clip={...area};
  for(let el=element;el && el!==root;el=el.parentElement){
    const style=getComputedStyle(el),box=el.getBoundingClientRect();
    const sx=el.offsetWidth?box.width/el.offsetWidth:1,sy=el.offsetHeight?box.height/el.offsetHeight:1;
    const left=box.left+el.clientLeft*sx,top=box.top+el.clientTop*sy,right=left+el.clientWidth*sx,bottom=top+el.clientHeight*sy;
    if(/^(auto|scroll|hidden|clip)$/.test(style.overflowX || style.overflow)){clip.left=Math.max(clip.left,left);clip.right=Math.min(clip.right,right);}
    if(/^(auto|scroll|hidden|clip)$/.test(style.overflowY || style.overflow)){clip.top=Math.max(clip.top,top);clip.bottom=Math.min(clip.bottom,bottom);}
  }
  return clip;
}
export function snapshotText(root, area) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), lines = [];
  let node, count = 0;
  while ((node = walker.nextNode()) && count < 12000) {
    if (!node.textContent.trim() || !isVisibleBusinessElement(node.parentElement, root)) continue;
    const visibleArea=clippedArea(node.parentElement,root,area);
    const range = document.createRange(); range.selectNodeContents(node);
    if (![...range.getClientRects()].some(r => r.right > area.left && r.left < area.right && r.bottom > area.top && r.top < area.bottom)) continue;
    const glyphs = [];
    for (let i = 0; i < node.length && count < 12000;) {
      const character = String.fromCodePoint(node.textContent.codePointAt(i));
      range.setStart(node, i); range.setEnd(node, i + character.length); i += character.length;
      const boxes = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
      if (boxes.length && boxes.every(r => contains(visibleArea, r))) {
        glyphs.push({text: character, boxes: boxes.map(r => ({left:r.left-area.left, right:r.right-area.left, top:r.top-area.top, bottom:r.bottom-area.top}))}); count++;
      }
    }
    if (glyphs.length) lines.push(glyphs);
  }
  return lines;
}
export function selectedText(lines, region) {
  const area = {left:region.x, top:region.y, right:region.x+region.w, bottom:region.y+region.h};
  return lines.map(line => line.map(g => g.boxes.every(b => contains(area,b)) ? g.text : '\n').join('').replace(/[\t ]+/g,' ').trim()).filter(Boolean).join('\n').slice(0,12000);
}
export async function freezeWorkspace(screenshot = true) {
  const root = workspace(), b = root.getBoundingClientRect();
  const left = Math.max(0,b.left), top = Math.max(0,b.top), right = Math.min(innerWidth,b.right), bottom = Math.min(innerHeight,b.bottom);
  const area = {left,top,right,bottom,width:right-left,height:bottom-top};
  if (area.width < 2 || area.height < 2) throw new Error('当前页面不可采集，请先打开业务页面');
  const text = snapshotText(root,area);
  if (!screenshot) return {area,text,blob:null};
  const canvas = await html2canvas(root, {logging:false,scale:1,useCORS:true,allowTaint:false,
    x:area.left-b.left,y:area.top-b.top,width:area.width,height:area.height,
    ignoreElements:el => Boolean(el.closest('[data-html2canvas-ignore]')),
    onclone:(_document,cloneRoot) => {
      // Preserve layout: removing private controls shifts the frozen image relative to text coordinates.
      const hidden=CAPTURE_EXCLUDED;
      for(const el of cloneRoot.querySelectorAll(hidden)) {
        el.style.setProperty('visibility','hidden','important');
        for(const child of el.querySelectorAll('*'))child.style.setProperty('visibility','hidden','important');
      }
    },
  });
  const blob = await new Promise(resolve => canvas.toBlob(resolve,'image/png'));
  if (!blob?.size) throw new Error('截图失败，请重试或选择仅提取明细');
  return {area,text,blob};
}

export function drawAnnotations(ctx, shapes) {
  ctx.save(); ctx.strokeStyle='#dc2626'; ctx.fillStyle='#dc2626'; ctx.lineWidth=3; ctx.font='18px sans-serif'; ctx.textBaseline='top';
  for (const s of shapes) {
    if (s.mode==='redact') { ctx.fillStyle='#111827';ctx.fillRect(s.x,s.y,s.w,s.h);ctx.fillStyle='#dc2626'; }
    else if (s.mode==='text') ctx.fillText(s.text,s.x,s.y);
    else if (s.mode==='arrow') {
      const angle=Math.atan2(s.endY-s.y,s.endX-s.x), head=12;
      ctx.beginPath();ctx.moveTo(s.x,s.y);ctx.lineTo(s.endX,s.endY);
      ctx.moveTo(s.endX-head*Math.cos(angle-.5),s.endY-head*Math.sin(angle-.5));ctx.lineTo(s.endX,s.endY);ctx.lineTo(s.endX-head*Math.cos(angle+.5),s.endY-head*Math.sin(angle+.5));ctx.stroke();
    } else ctx.strokeRect(s.x,s.y,s.w,s.h);
  }
  ctx.restore();
}
