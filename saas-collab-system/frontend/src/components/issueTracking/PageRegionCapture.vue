<template>
  <Teleport to="body">
    <div ref="overlay" class="tracking-region-overlay" role="dialog" aria-modal="true" aria-label="页面圈选与标记" tabindex="-1" data-html2canvas-ignore @wheel.prevent @touchmove.prevent>
      <canvas ref="canvas" class="page-frame" :style="frameStyle" aria-label="原页面圈选标记区域" @pointerdown="start" @pointermove="move" @pointerup="finish" @pointercancel="cancelDrag" />
      <div class="region-toolbar" :class="{'toolbar-bottom':toolbarBottom}" @pointerdown.stop>
        <strong>{{region ? '标记选区后确认' : '在原页面拖动圈选区域'}}</strong>
        <span class="hint">{{frame.blob ? '截图保持原页面位置；请检查跨域图片是否完整' : '当前仅提取选区可见文字'}}</span>
        <div class="region-actions">
          <template v-if="region && frame.blob">
            <button v-for="tool in tools" :key="tool.value" :disabled="busy" :aria-pressed="mode===tool.value" @click="mode=tool.value">{{tool.label}}</button>
            <button :disabled="busy || !shapes.length" @click="undo">撤销</button>
          </template>
          <button v-if="region" :disabled="busy" @click="reset">重新框选</button>
          <button class="confirm" :disabled="!region || busy || !ready" @click="confirm">{{busy?'正在处理…':'确认并进入跟踪'}}</button>
          <button @click="$emit('cancel')">取消（Esc）</button>
          <button @click="toolbarBottom=!toolbarBottom">{{toolbarBottom?'工具栏移到顶部':'工具栏移到底部'}}</button>
        </div>
        <label v-if="region && frame.blob"><input v-model="includeText" type="checkbox" :disabled="busy || hasRedaction" /> 同时提取选区明细</label>
        <label v-if="region && mode==='text'">标注文字 <input v-model="label" :disabled="busy" maxlength="80" placeholder="输入文字后，点击选区放置" /></label>
        <span v-if="hasRedaction" class="hint">已遮挡内容，本次不提取明细并清空当前说明；进入表单后可重新补充说明。</span>
        <span v-if="error" role="alert">{{error}}</span>
      </div>
    </div>
  </Teleport>
</template>
<script setup>
import {computed,ref,onMounted,onBeforeUnmount} from 'vue';
import {drawAnnotations,selectedText} from './pageRegion';
const props=defineProps({frame:{type:Object,required:true}}), emit=defineEmits(['selected','cancel']);
const overlay=ref(null),toolbarBottom=ref(false),canvas=ref(null),region=ref(null),mode=ref('mark'),shapes=ref([]),label=ref(''),includeText=ref(true),busy=ref(false),ready=ref(false),error=ref('');
const tools=[{value:'mark',label:'矩形'},{value:'arrow',label:'箭头'},{value:'text',label:'文字'},{value:'redact',label:'遮挡'}];
const hasRedaction=computed(()=>shapes.value.some(s=>s.mode==='redact'));
const frameStyle=computed(()=>({left:`${props.frame.area.left}px`,top:`${props.frame.area.top}px`,width:`${props.frame.area.width}px`,height:`${props.frame.area.height}px`}));
let bitmap=null, origin=null, preview=null, url, alive=true, previousFocus, oldBody, oldHtml;
function rect(a,b){return {x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),w:Math.abs(a.x-b.x),h:Math.abs(a.y-b.y)};}
function draw(){
  if(!canvas.value) return;
  const ctx=canvas.value.getContext('2d'), {width,height}=props.frame.area;
  ctx.clearRect(0,0,width,height);if(bitmap)ctx.drawImage(bitmap,0,0,width,height);
  const r=region.value || preview;
  if(r){
    ctx.save();ctx.fillStyle='#0f172a66';ctx.beginPath();ctx.rect(0,0,width,height);ctx.rect(r.x,r.y,r.w,r.h);ctx.fill('evenodd');ctx.restore();
    ctx.save();ctx.beginPath();ctx.rect(r.x,r.y,r.w,r.h);ctx.clip();drawAnnotations(ctx,[...shapes.value,...(region.value && preview?[preview]:[])]);ctx.restore();
    ctx.strokeStyle='#2563eb';ctx.lineWidth=2;ctx.strokeRect(r.x,r.y,r.w,r.h);
  }
}
function point(e){const b=canvas.value.getBoundingClientRect(),a=props.frame.area;let x=Math.max(0,Math.min(a.width,e.clientX-b.left)),y=Math.max(0,Math.min(a.height,e.clientY-b.top));if(region.value){const r=region.value;x=Math.max(r.x,Math.min(r.x+r.w,x));y=Math.max(r.y,Math.min(r.y+r.h,y));}return{x,y};}
function start(e){
  if(!ready.value || busy.value || e.button>0)return;
  if(region.value && !props.frame.blob)return;
  const p=point(e);
  if(region.value && mode.value==='text'){if(label.value.trim()){shapes.value.push({...p,mode:'text',text:label.value.trim()});draw();}else error.value='请先输入标注文字';return;}
  error.value='';origin=p;canvas.value.setPointerCapture?.(e.pointerId);
}
function move(e){if(!origin)return;const p=point(e);preview=region.value && mode.value==='arrow'?{x:origin.x,y:origin.y,endX:p.x,endY:p.y,mode:'arrow'}:{...rect(origin,p),mode:mode.value};draw();}
function finish(e){if(!origin)return;move(e);if(!region.value){if(preview.w>=8&&preview.h>=8)region.value={...preview};else error.value='选区太小，请重新拖动圈选';}else if(preview.mode==='arrow'?Math.hypot(preview.endX-preview.x,preview.endY-preview.y)>3:preview.w>2&&preview.h>2)shapes.value.push({...preview});origin=preview=null;draw();}
function cancelDrag(){origin=preview=null;draw();}
function undo(){if(busy.value)return;shapes.value.pop();draw();}
function reset(){if(busy.value)return;region.value=null;shapes.value=[];origin=preview=null;error.value='';draw();}
async function confirm(){
  if(!region.value||busy.value)return;busy.value=true;error.value='';
  try{
    const r={...region.value},redacted=hasRedaction.value;const text=(!props.frame.blob||includeText.value)&&!redacted?selectedText(props.frame.text,r):'';
    let file=null;
    if(bitmap){
      const out=document.createElement('canvas');out.width=Math.ceil(r.w);out.height=Math.ceil(r.h);const ctx=out.getContext('2d');
      ctx.drawImage(bitmap,r.x*bitmap.width/props.frame.area.width,r.y*bitmap.height/props.frame.area.height,r.w*bitmap.width/props.frame.area.width,r.h*bitmap.height/props.frame.area.height,0,0,r.w,r.h);
      ctx.save();ctx.translate(-r.x,-r.y);drawAnnotations(ctx,shapes.value);ctx.restore();
      const blob=await new Promise(resolve=>out.toBlob(resolve,'image/png'));if(!blob?.size)throw new Error('图片导出失败，请重试');
      if(blob.size>10*1024*1024)throw new Error('截图超过10MB，请缩小选区');file=new File([blob],'tracking-region.png',{type:'image/png'});
    }
    if(!file&&!text.trim())throw new Error('选区内没有可提取的文字，请重新圈选');
    if(alive)emit('selected',{image:file,text,redacted});
  }catch(e){if(alive)error.value=e.message;}finally{if(alive)busy.value=false;}
}
function key(e){if(e.key==='Escape'){e.preventDefault();e.stopImmediatePropagation();emit('cancel');}else if(e.key==='Tab'){const fields=[...overlay.value.querySelectorAll('button:not(:disabled),input:not(:disabled)')];const first=fields[0],last=fields.at(-1);if(e.shiftKey&&(document.activeElement===first||document.activeElement===overlay.value)){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}}}
function resize(){emit('cancel');}
onMounted(async()=>{
  previousFocus=document.activeElement;oldBody=document.body.style.overflow;oldHtml=document.documentElement.style.overflow;document.body.style.overflow='hidden';document.documentElement.style.overflow='hidden';
  window.addEventListener('keydown',key,true);window.addEventListener('resize',resize);overlay.value.focus();
  canvas.value.width=Math.ceil(props.frame.area.width);canvas.value.height=Math.ceil(props.frame.area.height);
  try{if(props.frame.blob){url=URL.createObjectURL(props.frame.blob);const img=new Image();img.src=url;await img.decode();if(!alive)return;bitmap=img;}ready.value=true;draw();}catch{if(alive)error.value='截图读取失败，请取消后重试';}
});
onBeforeUnmount(()=>{alive=false;if(url)URL.revokeObjectURL(url);document.body.style.overflow=oldBody;document.documentElement.style.overflow=oldHtml;window.removeEventListener('keydown',key,true);window.removeEventListener('resize',resize);if(previousFocus?.isConnected)previousFocus.focus();});
</script>
<style scoped>
.tracking-region-overlay{position:fixed;inset:0;z-index:10000;touch-action:none;outline:none;overscroll-behavior:contain}.page-frame{position:fixed;cursor:crosshair;touch-action:none}.region-toolbar{position:fixed;top:8px;right:12px;z-index:1;display:flex;flex-direction:column;gap:8px;max-width:min(720px,calc(100vw - 40px));max-height:calc(100vh - 32px);overflow:auto;padding:12px;background:#fff;color:#18324f;border:1px solid #d4deec;border-radius:8px;box-shadow:0 4px 20px #172a4640;font-size:13px}.region-actions{display:flex;flex-wrap:wrap;gap:6px}button{border:1px solid #cad5e5;border-radius:4px;background:white;padding:6px 10px;cursor:pointer;color:#18324f}button[aria-pressed=true],button.confirm{background:#2563eb;color:white;border-color:#2563eb}button:disabled{opacity:.45;cursor:default}.hint{font-size:12px;color:#64748b}input[type=text],input:not([type]){padding:5px;border:1px solid #cad5e5;border-radius:3px}span[role=alert]{color:#b91c1c}
.region-toolbar.toolbar-bottom{top:auto;bottom:8px}
</style>
