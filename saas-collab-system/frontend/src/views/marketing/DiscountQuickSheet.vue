<template>
  <div class="discount-sheet" @keydown="keyDown" @copy="copySelection" @paste="pasteSelection">
    <div class="sheet-toolbar">
      <el-button :disabled="disabled" @click="addRows">＋ 增加行</el-button>
      <label class="add-count"><input v-model="addCount" type="number" min="1" :max="Math.max(0,SHEET_LIMIT-modelValue.length)" step="1" inputmode="numeric" aria-label="增加行数" :disabled="disabled" @keydown.enter.prevent="addRows()" /><span>行</span></label>
      <el-button :disabled="disabled" @click="fillDown">向下填充</el-button>
      <el-button :disabled="disabled || !history.length" @click="undo">撤销</el-button>
      <el-button :disabled="disabled" @click="deleteRows">删除行</el-button>
      <el-button :disabled="disabled" @click="clearCells">清空选区</el-button>
      <el-button :disabled="disabled" @click="confirmClear = true">清空全部</el-button>
      <label><input v-model="onlyProblems" type="checkbox" @change="page = 1" />问题行</label>
    </div>
    <div v-if="checked.size" class="sheet-bulk">
      <span>已选 {{ checked.size }} 行</span>
      <select v-model="bulkField" aria-label="批量修改字段"><option value="store_id">店铺</option><option v-if="!isLz" value="activity_ids">活动</option><option value="price">目标价</option></select>
      <select v-if="bulkField === 'store_id'" v-model="bulkValue" aria-label="批量店铺"><option value="">请选择</option><option v-for="s in stores" :key="s.id" :value="s.id" :disabled="!s.authorization?.read">{{ s.code }}</option></select>
      <input v-else v-model="bulkValue" :placeholder="bulkField === 'price' ? '目标价' : '活动名称，多个用、分隔'" aria-label="批量修改值" />
      <el-button :disabled="disabled" @click="applyBulk">应用到选中行</el-button><el-button @click="checked = new Set()">取消选择</el-button>
    </div>
    <div v-if="confirmClear" class="sheet-confirm" role="alert"><span>清空全部输入并保留行数？不影响平台商品及已执行记录。</span><el-button @click="confirmClear = false">取消</el-button><el-button :disabled="disabled" type="danger" @click="clearAll">确认清空</el-button></div>
    <div ref="scroller" class="sheet-scroll" @scroll="closePopover">
      <table class="quick-table sheet-table" aria-label="快速改价表格"><thead><tr>
        <th class="row-number"><input type="checkbox" aria-label="全选本页" :checked="visibleRows.length > 0 && visibleRows.every(({ row }) => checked.has(row.key))" @change="selectPage($event.target.checked)" /></th>
        <th v-for="field in fields" :key="field">{{ fieldNames[field] }}</th><th>原价</th><th>原折扣价</th><th>校验</th>
      </tr></thead><tbody>
        <tr v-for="{row,index} in visibleRows" :id="`discount-config-${index+1}`" :key="row.key">
          <td class="row-number" @contextmenu.prevent="selectRow(row)"><input type="checkbox" :aria-label="`选择第${index+1}行`" :checked="checked.has(row.key)" @change="selectRow(row,$event.target.checked)" /><small>{{ index+1 }}</small></td>
          <td v-for="(field,col) in fields" :key="field" :data-row="index" :data-col="col" :class="cellClasses(index,col,field)" @pointerdown="startSelection($event,index,col)" @pointerenter="extendSelection(index,col)" @dblclick="editCell(index,col)">
            <input v-if="editing?.key === row.key && editing?.field === field" ref="cellInput" :value="editText" @input="editText=$event.target.value" class="cell-editor" :type="['start','end'].includes(field) ? 'datetime-local' : 'text'" :aria-label="`编辑${fieldNames[field]}`" @pointerdown.stop @keydown.stop="editorKey" @blur="commitEdit" />
            <button v-else class="cell-focus" :aria-label="`第${index+1}行${fieldNames[field]}：${cellText(row,field) || '空'}`" :disabled="disabled" @click="focusCell(index,col,$event)" @keydown.enter.prevent.stop="editCell(index,col)">
              <template v-if="field === 'store_id'"><span v-if="row.store_id" class="cell-tag">{{ shop(row.store_id)?.code || '店铺不可用' }}</span><span v-else class="muted">选择店铺</span></template>
              <template v-else-if="field === 'activity_ids'"><span v-if="row.activitiesPending" class="muted">读取中…</span><span v-else-if="row.activity_ids.length" class="cell-tag activities-tag">{{ cellText(row,field) }}</span></template>
              <span v-else>{{ cellText(row,field) }}</span>
            </button>
            <button v-if="isHandle(index,col)" class="sheet-fill-handle" aria-label="拖动向下填充" :disabled="disabled || onlyProblems" @pointerdown.stop.prevent="startFill" @click.stop.prevent />
          </td>
          <td class="sheet-price">{{ priceLabel(index+1,'original_price') }}<small>{{ shop(row.store_id)?.currency || '店铺原币' }}</small></td>
          <td class="sheet-price">{{ priceLabel(index+1,'price') }}<el-button link type="primary" :disabled="!hasPreview" @click="$emit('prices',index+1)">展开价格</el-button></td>
          <td class="sheet-validation"><button v-if="issues[index].length" class="issue-button" @click="locateIssue(index)">{{ issues[index].map(e=>e.message).join('、') }}</button><span v-else class="muted">{{ hasSheetInput(row) ? '通过' : '待输入' }}</span></td>
        </tr>
        <tr v-if="!visibleRows.length"><td :colspan="fields.length+4">没有符合条件的记录</td></tr>
      </tbody></table>
    </div>
    <div class="sheet-toolbar sheet-bottom"><el-button :disabled="disabled" @click="addRows(1)">＋ 新增记录</el-button><span>{{ modelValue.length }} 行 · 已填 {{ filledCount }} 行 · 问题 {{ problemCount }} 行</span><span class="sheet-grow" /><el-button :disabled="page <= 1" @click="page--">上一页</el-button><span>{{ page }} / {{ pages }}</span><el-button :disabled="page >= pages" @click="page++">下一页</el-button></div>
    <p class="sheet-message" aria-live="polite">{{ message || '单击选中，双击编辑；可直接粘贴Excel。具体规格优先；原价列只读。' }}</p>
    <div v-if="isLz" class="sheet-time-hint">促销时间默认保留；设置日期时，留空字段沿用已有值，不能清空已有日期。</div>
    <div class="quick-footer"><span>未匹配项不自动加入活动；空白行不提交。</span><el-button type="primary" :disabled="disabled || !canExecute || !filledCount || problemCount > 0" @click="emitPreview">预览改价</el-button></div>
    <Teleport to="body"><div v-if="popover" ref="popoverElement" class="sheet-popover" :style="popoverStyle" @keydown.esc.stop.prevent="closePopover">
      <label>{{ fieldNames[popover.field] }}<input ref="searchInput" v-model="searchText" aria-label="搜索选项" placeholder="搜索" /></label>
      <div class="sheet-options" v-if="popover.field === 'store_id'"><button v-for="s in filteredStores" :key="s.id" @click="chooseStore(s.id)">{{ s.code }} · {{ s.authorization.label }}</button><span v-if="!filteredStores.length">没有匹配店铺</span><button @click="chooseStore('')">清空店铺</button></div>
      <div class="sheet-options" v-else-if="popover.field === 'activity_ids'"><div><button @click="chooseActivities(true)">全选</button><button @click="chooseActivities(false)">清空</button></div><label v-for="a in filteredActivities" :key="a.id"><input type="checkbox" :checked="popoverRow.activity_ids.includes(a.id)" @change="toggleActivity(a.id,$event.target.checked)" />{{ a.name }}</label><span v-if="!filteredActivities.length">暂无可选进行中活动</span></div>
      <div class="sheet-options" v-else><button @click="chooseMode('keep')">保留原时间</button><button @click="chooseMode('set')">统一设置日期</button></div>
      <button @click="closePopover">完成</button>
    </div></Teleport>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { copyConfig } from '../../api/discounts';
import { assignSheetCell, fillSheet, hasSheetInput, pasteSheet, sheetFields, sheetIssues, snapshotRows, SHEET_LIMIT } from './discountSheet';

const props = defineProps({ modelValue: { type: Array, required: true }, stores: { type: Array, default: () => [] }, isLz: Boolean, disabled: Boolean, canExecute: Boolean, hasPreview: Boolean, priceLabel: { type: Function, required: true }, loadActivities: { type: Function, required: true } });
const emit = defineEmits(['update:modelValue','preview','prices']);
const fields = computed(() => sheetFields(props.isLz));
const fieldNames = { store_id:'店铺', activity_ids:'改动活动', spu:'SPU', spec1:'规格1（可空）', spec2:'规格2（可空）', price:'目标促销价', time_mode:'促销时间', start:'开始时间', end:'结束时间' };
const scroller = ref(), cellInput = ref(), popoverElement = ref(), searchInput = ref();
const page = ref(1), addCount = ref(1), checked = ref(new Set()), history = ref([]), onlyProblems = ref(false), confirmClear = ref(false), message = ref('');
const selection = ref({ r0:0,r1:0,c0:0,c1:0 }), pivot = ref({row:0,col:0}), dragging = ref(false), filling = ref(null), editing = ref(null), editText = ref('');
const bulkField = ref('store_id'), bulkValue = ref(''), popover = ref(null), popoverStyle = ref({}), searchText = ref('');
const issues = computed(() => sheetIssues(props.modelValue, props.stores, props.isLz));
const filledCount = computed(() => props.modelValue.filter(hasSheetInput).length);
const problemCount = computed(() => issues.value.filter(e => e.length).length);
const filteredRows = computed(() => props.modelValue.map((row,index)=>({row,index})).filter(({index})=>!onlyProblems.value || issues.value[index].length));
const pages = computed(() => Math.max(1,Math.ceil(filteredRows.value.length/50)));
const visibleRows = computed(() => filteredRows.value.slice((page.value-1)*50,page.value*50));
const popoverRow = computed(() => props.modelValue.find(row=>row.key===popover.value?.key));
const filteredStores = computed(() => props.stores.filter(s=>s.authorization?.read && `${s.code} ${s.name || ''}`.toLowerCase().includes(searchText.value.toLowerCase())));
const filteredActivities = computed(() => (popoverRow.value?.activities || []).filter(a=>a.name.toLowerCase().includes(searchText.value.toLowerCase())));
const directory = new Map(); let directoryTail=Promise.resolve(), mounted = true, animation = 0, pointer = null, suppressClick = false;

function shop(id) { return props.stores.find(s=>s.id===id); }
function cellText(row,field) {
  if(field==='store_id')return shop(row.store_id)?.code || '';
  if(field==='activity_ids')return row.activity_ids.map(id=>row.activities.find(a=>a.id===id)?.name || String(id)).join('、');
  if(field==='time_mode')return row.time_mode==='set'?'统一设置日期':'保留原时间';
  return row[field] || '';
}
function inRange(row,col,s=selection.value) { return row>=s.r0&&row<=s.r1&&col>=s.c0&&col<=s.c1; }
function cellClasses(row,col,field) {
  const s=selection.value;
  return { 'sheet-cell':true,'cell-selected':inRange(row,col),'cell-anchor':row===pivot.value.row&&col===pivot.value.col,'selection-top':inRange(row,col)&&row===s.r0,'selection-bottom':inRange(row,col)&&row===s.r1,'selection-left':inRange(row,col)&&col===s.c0,'selection-right':inRange(row,col)&&col===s.c1,'cell-invalid':issues.value[row]?.some(e=>e.field===field),'fill-target':filling.value&&row>filling.value.source.r1&&row<=filling.value.to&&col>=filling.value.source.c0&&col<=filling.value.source.c1 };
}
function isHandle(row,col) { return !disabledEdit()&&!filling.value&&row===selection.value.r1&&col===selection.value.c1; }
function disabledEdit() { return props.disabled || Boolean(editing.value); }
function remember() { history.value.push(snapshotRows(props.modelValue)); if(history.value.length>15)history.value.shift(); }
function commit(next,text) { if(props.disabled)return; remember(); emit('update:modelValue',next); if(text)message.value=text; hydrate(next); }
function attempt(fn) { try { fn(); } catch(e) { message.value=e.message; } }
function directoryFor(id) {
  if(directory.get(id)?.expires && directory.get(id).expires<=Date.now())directory.delete(id);
  if(!directory.has(id)) {
    const entry={expires:0,pending:null};
    const pending=directoryTail.then(()=>{if(!mounted)throw new DOMException('Aborted','AbortError');return props.loadActivities(id);}).then(rows=>{entry.expires=Date.now()+24*60*60*1000;return rows;}).catch(e=>{directory.delete(id);throw e;});
    entry.pending=pending;directoryTail=pending.catch(()=>{});directory.set(id,entry);
  }
  return directory.get(id).pending;
}
function refreshDirectory(id) {
  if(directory.has(id) && !directory.get(id).expires)return;
  directory.delete(id);
  const next=props.modelValue.map(row=>row.store_id===id?{...row,activitiesPending:true,keepActivities:true,activityError:''}:row);
  emit('update:modelValue',next);hydrate(next);
}
function hydrate(next) {
  for(const id of new Set(next.filter(r=>r.activitiesPending).map(r=>r.store_id))) {
    directoryFor(id).then(activities=>{
      if(!mounted)return;
      let changed=false;
      const updated=props.modelValue.map(row=>{
        if(row.store_id!==id||!row.activitiesPending)return row;changed=true;
        const {keepActivities,pendingActivityNames,...rest}=row;
        const next={...rest,activities:[...activities],activity_ids:keepActivities?row.activity_ids.filter(id=>activities.some(a=>a.id===id)):activities.map(a=>a.id),activitiesPending:false,activityError:''};
        if(pendingActivityNames)try{assignSheetCell(next,'activity_ids',pendingActivityNames.join('、'),props.stores,props.isLz);}catch(e){next.activity_ids=[];next.activityError=e.message;}
        return next;
      });
      if(changed)emit('update:modelValue',updated);
    }).catch(e=>{if(mounted){message.value=e.message || '活动读取失败，双击活动单元格重试';emit('update:modelValue',props.modelValue.map(row=>row.store_id===id&&row.activitiesPending?{...row,activitiesPending:false,activityError:message.value}:row));}});
  }
}
function addRows(count) {
  const n=typeof count==='number'?count:Number(addCount.value);
  if(!Number.isSafeInteger(n)||n<1){message.value='增加行数请输入大于0的整数';return;}
  if(props.modelValue.length+n>SHEET_LIMIT){message.value=`每次最多 ${SHEET_LIMIT} 行，请拆分配置`;return;}
  const first=props.modelValue.length; commit([...props.modelValue,...Array.from({length:n},()=>copyConfig({},[]))],`已增加 ${n} 行`); onlyProblems.value=false;page.value=Math.floor(first/50)+1;
}
function selectRow(row,value=true) { const next=new Set(checked.value);if(value)next.add(row.key);else next.delete(row.key);checked.value=next; }
function selectPage(value) { visibleRows.value.forEach(({row})=>selectRow(row,value)); }
function targetIndices() { return checked.value.size?props.modelValue.flatMap((r,i)=>checked.value.has(r.key)?[i]:[]):Array.from({length:selection.value.r1-selection.value.r0+1},(_,i)=>selection.value.r0+i); }
function deleteRows() { const remove=new Set(targetIndices());const next=props.modelValue.filter((r,i)=>!remove.has(i));commit(next.length?next:[copyConfig({},[])],`已删除 ${remove.size} 行，可撤销`);checked.value=new Set();closePopover(); }
function clearCells() { attempt(()=>{const next=snapshotRows(props.modelValue),s=selection.value;for(const i of targetIndices())for(let c=checked.value.size?0:s.c0;c<=(checked.value.size?fields.value.length-1:s.c1);c++)assignSheetCell(next[i],fields.value[c],'',props.stores,props.isLz);commit(next,'已清空内容，行数保留');}); }
function clearAll() { commit(props.modelValue.map(()=>copyConfig({},[])),'已清空全部输入，保留行数，可撤销');confirmClear.value=false;checked.value=new Set();onlyProblems.value=false; }
function undo() { if(props.disabled||!history.value.length)return;const next=history.value.pop();emit('update:modelValue',next);hydrate(next);message.value='已撤销上次输入操作';closePopover(); }
function applyBulk() { attempt(()=>{if(bulkValue.value===''){message.value='请先填写批量修改值';return;}const next=snapshotRows(props.modelValue);for(const row of next)if(checked.value.has(row.key))assignSheetCell(row,bulkField.value,bulkValue.value,props.stores,props.isLz);commit(next,`已修改 ${checked.value.size} 行的${fieldNames[bulkField.value]}`);}); }
function startSelection(event,row,col) {
  if(props.disabled||event.target.closest('input'))return;
  event.preventDefault();closePopover();
  if(!event.shiftKey)pivot.value={row,col};
  selection.value={r0:Math.min(row,pivot.value.row),r1:Math.max(row,pivot.value.row),c0:Math.min(col,pivot.value.col),c1:Math.max(col,pivot.value.col)};
  dragging.value=true;pointer={x:event.clientX,y:event.clientY};event.currentTarget.querySelector('.cell-focus')?.focus({preventScroll:true});
}
function extendSelection(row,col) { if(!dragging.value)return;suppressClick=true;selection.value={r0:Math.min(row,pivot.value.row),r1:Math.max(row,pivot.value.row),c0:Math.min(col,pivot.value.col),c1:Math.max(col,pivot.value.col)}; }
function focusCell(row,col,event) { if(suppressClick||event.detail)return;pivot.value={row,col};selection.value={r0:row,r1:row,c0:col,c1:col}; }
function editCell(index,col,initial) {
  if(props.disabled)return;const row=props.modelValue[index],field=fields.value[col];pivot.value={row:index,col};
  if(['start','end'].includes(field)&&row.time_mode!=='set'){message.value='请先将促销时间切换为统一设置日期；默认保留平台原时间';return;}
  if(['store_id','activity_ids','time_mode'].includes(field)) {
    if(field==='activity_ids' && row.activityError && !directory.has(row.store_id)){refreshDirectory(row.store_id);message.value='正在重试活动读取';return;}
    if(field==='activity_ids' && directory.get(row.store_id)?.expires<=Date.now()){refreshDirectory(row.store_id);message.value='活动目录已超过24小时，正在重新核对同步';return;}
    if(field==='activity_ids'&&(!row.store_id||row.activitiesPending)){message.value='请先选择店铺并等待活动读取完成';return;}
    const td=scroller.value.querySelector(`[data-row="${index}"][data-col="${col}"]`),rect=td.getBoundingClientRect();
    popover.value={key:row.key,field};searchText.value='';popoverStyle.value={visibility:'hidden',maxHeight:`${Math.max(0,window.innerHeight-16)}px`};
    nextTick(()=>{
      if(popover.value?.key!==row.key||popover.value?.field!==field||!popoverElement.value)return;
      const below=window.innerHeight-rect.bottom-12,above=rect.top-12;
      const height=Math.min(popoverElement.value.getBoundingClientRect().height,Math.max(0,below,above));
      const top=below>=height||below>=above?rect.bottom+4:rect.top-height-4;
      popoverStyle.value={left:`${Math.max(8,Math.min(rect.left,window.innerWidth-306))}px`,top:`${Math.max(8,Math.min(top,window.innerHeight-height-8))}px`,maxHeight:`${Math.max(0,below,above)}px`};
      searchInput.value?.focus();
    });return;
  }
  editing.value={key:row.key,field};editText.value=initial??String(row[field]||'');nextTick(()=>{const input=Array.isArray(cellInput.value)?cellInput.value[0]:cellInput.value;input?.focus();if(!['start','end'].includes(field))input?.select();});
}
function commitEdit() {
  if(!editing.value)return;const {key,field}=editing.value;editing.value=null;
  const row=props.modelValue.find(r=>r.key===key);if(!row||String(row[field]||'')===editText.value.trim())return;
  attempt(()=>{const next=snapshotRows(props.modelValue);assignSheetCell(next.find(r=>r.key===key),field,editText.value,props.stores,props.isLz);commit(next);});
}
function editorKey(event) { if(event.key==='Escape'){editing.value=null;focusCurrent();}else if(['Enter','Tab'].includes(event.key)){event.preventDefault();commitEdit();move(event.key==='Enter'?1:0,event.key==='Tab'?(event.shiftKey?-1:1):0);} }
function focusCurrent() { nextTick(()=>scroller.value?.querySelector(`[data-row="${pivot.value.row}"][data-col="${pivot.value.col}"] .cell-focus`)?.focus({preventScroll:true})); }
function move(dr,dc,extend=false) {
  let row=(extend?selection.value.r1:pivot.value.row)+dr,col=(extend?selection.value.c1:pivot.value.col)+dc;
  if(col<0){col=fields.value.length-1;row--;}if(col>=fields.value.length){col=0;row++;}row=Math.max(0,Math.min(props.modelValue.length-1,row));
  if(extend)selection.value={r0:Math.min(row,pivot.value.row),r1:Math.max(row,pivot.value.row),c0:Math.min(col,pivot.value.col),c1:Math.max(col,pivot.value.col)};
  else {pivot.value={row,col};selection.value={r0:row,r1:row,c0:col,c1:col};}
  if(!onlyProblems.value)page.value=Math.floor(row/50)+1;focusCurrent();
}
function keyDown(event) {
  if(!event.target.closest('.sheet-cell')||event.target.matches('input,select')||popover.value)return;
  const mod=event.ctrlKey||event.metaKey;
  if(mod&&event.key.toLowerCase()==='z'){event.preventDefault();undo();return;}
  if(['Delete','Backspace'].includes(event.key)){event.preventDefault();clearCells();return;}
  if(event.key==='Escape'){filling.value=null;dragging.value=false;return;}
  if(event.key==='Enter'){event.preventDefault();editCell(pivot.value.row,pivot.value.col);return;}
  if(event.key==='Tab'||event.key.startsWith('Arrow')){event.preventDefault();move(event.key==='ArrowDown'?1:event.key==='ArrowUp'?-1:0,event.key==='ArrowLeft'?-1:event.key==='ArrowRight'?1:event.key==='Tab'?(event.shiftKey?-1:1):0,event.shiftKey&&event.key!=='Tab');return;}
  if(!mod&&!event.altKey&&event.key.length===1){event.preventDefault();editCell(pivot.value.row,pivot.value.col,event.key);}
}
function copySelection(event) { if(!event.target.closest('.sheet-cell')||event.target.matches('input'))return;const s=selection.value,lines=[];for(let i=s.r0;i<=s.r1;i++)lines.push(fields.value.slice(s.c0,s.c1+1).map(f=>cellText(props.modelValue[i],f)).join('\t'));event.clipboardData?.setData('text/plain',lines.join('\n'));event.preventDefault();message.value='已复制选区'; }
function pasteSelection(event) {
  if(event.target.closest('.sheet-popover')||!event.target.closest('.sheet-cell'))return;
  const text=event.clipboardData?.getData('text/plain');if(text==null)return;event.preventDefault();
  if(editing.value){editing.value=null;}
  attempt(()=>{const next=pasteSheet(props.modelValue,text,pivot.value.row,pivot.value.col,fields.value,props.stores,props.isLz);commit(next,'粘贴完成，空规格已保留');});
}
function startFill(event) { if(disabledEdit()||onlyProblems.value)return;closePopover();dragging.value=false;filling.value={source:{...selection.value},to:selection.value.r1};pointer={x:event.clientX,y:event.clientY};suppressClick=true;startAutoScroll(); }
function fillDown() { if(selection.value.r0===selection.value.r1){message.value='请框选至少两行，或拖动右下角手柄向下填充';return;}attempt(()=>{const s={...selection.value,r1:selection.value.r0};commit(fillSheet(props.modelValue,s,selection.value.r1,fields.value,props.stores,props.isLz),'已向下填充，可撤销');}); }
function pointerMove(event) {
  pointer={x:event.clientX,y:event.clientY};if(!filling.value&&!dragging.value)return;
  const td=document.elementFromPoint(event.clientX,event.clientY)?.closest('.sheet-cell');
  if(td&&scroller.value.contains(td)){const row=Number(td.dataset.row),col=Number(td.dataset.col);if(filling.value)filling.value.to=Math.max(filling.value.source.r1,row);else extendSelection(row,col);}
  startAutoScroll();
}
function startAutoScroll() { if(animation)return;animation=requestAnimationFrame(autoScroll); }
function autoScroll() {
  animation=0;if((!filling.value&&!dragging.value)||!pointer||!scroller.value)return;
  const rect=scroller.value.getBoundingClientRect(),dy=pointer.y>rect.bottom-30?16:pointer.y<rect.top+30?-16:0,dx=pointer.x>rect.right-30?16:pointer.x<rect.left+30?-16:0;
  if(dy||dx){scroller.value.scrollBy(dx,dy);const td=document.elementFromPoint(Math.max(rect.left+5,Math.min(rect.right-5,pointer.x)),Math.max(rect.top+40,Math.min(rect.bottom-5,pointer.y)))?.closest('.sheet-cell');if(td&&scroller.value.contains(td)){if(filling.value)filling.value.to=Math.max(filling.value.source.r1,Number(td.dataset.row));else extendSelection(Number(td.dataset.row),Number(td.dataset.col));}startAutoScroll();}
}
function pointerUp() { dragging.value=false;if(filling.value){const {source,to}=filling.value;filling.value=null;if(to>source.r1)attempt(()=>{commit(fillSheet(props.modelValue,source,to,fields.value,props.stores,props.isLz),`已填充 ${to-source.r1} 行，可撤销`);selection.value={...source,r1:to};});}if(animation)cancelAnimationFrame(animation);animation=0;setTimeout(()=>suppressClick=false,0); }
function cancelPointer() { filling.value=null;dragging.value=false;if(animation)cancelAnimationFrame(animation);animation=0; }
function chooseStore(id) { const key=popover.value?.key;attempt(()=>{const next=snapshotRows(props.modelValue);const row=next.find(r=>r.key===key);if(!row)return;assignSheetCell(row,'store_id',id,props.stores,props.isLz);if(id&&!props.isLz&&row.activitiesPending!==true&&!row.activities.length)row.activitiesPending=true;commit(next);closePopover();}); }
function chooseActivities(all) { if(!popoverRow.value)return;const next=snapshotRows(props.modelValue),row=next.find(r=>r.key===popover.value.key);row.activity_ids=all?row.activities.map(a=>a.id):[];row.activitiesPending=false;row.activityError='';commit(next); }
function toggleActivity(id,selected) { const next=snapshotRows(props.modelValue),row=next.find(r=>r.key===popover.value.key);row.activity_ids=selected?[...new Set([...row.activity_ids,id])]:row.activity_ids.filter(v=>v!==id);row.activitiesPending=false;row.activityError='';commit(next); }
function chooseMode(mode) { const next=snapshotRows(props.modelValue);next.find(r=>r.key===popover.value.key).time_mode=mode;commit(next);closePopover(); }
function closePopover() { popover.value=null; }
function viewportChanged(event) { if(event.type==='scroll'&&event.target instanceof Node&&popoverElement.value?.contains(event.target))return;closePopover(); }
function outside(event) { if(popover.value&&!popoverElement.value?.contains(event.target)&&!event.target.closest('.sheet-cell'))closePopover(); }
function locateIssue(index) { const issue=issues.value[index][0];if(!issue)return;pivot.value={row:index,col:fields.value.indexOf(issue.field)};selection.value={r0:index,r1:index,c0:pivot.value.col,c1:pivot.value.col};message.value=`第 ${index+1} 行：${issues.value[index].map(e=>e.message).join('、')}`;focusCurrent(); }
function emitPreview() { const expired=[...directory].filter(([,entry])=>entry.expires && entry.expires<=Date.now()).map(([id])=>id);if(expired.length){expired.forEach(refreshDirectory);message.value='活动目录已超过24小时，正在重新核对同步';return;}if(!props.disabled&&filledCount.value&&!problemCount.value)emit('preview',props.modelValue.filter(hasSheetInput)); }
function focusRow(index) { const row=Math.max(0,Math.min(props.modelValue.length-1,index));onlyProblems.value=false;page.value=Math.floor(row/50)+1;pivot.value={row,col:0};selection.value={r0:row,r1:row,c0:0,c1:0};nextTick(()=>{scroller.value?.querySelector(`[data-row="${row}"]`)?.scrollIntoView({block:'center'});focusCurrent();}); }
defineExpose({ focusRow, refreshDirectory });
watch(()=>props.modelValue.length,()=>{page.value=Math.min(page.value,pages.value);const last=props.modelValue.length-1;pivot.value.row=Math.max(0,Math.min(last,pivot.value.row));selection.value={...selection.value,r0:Math.max(0,Math.min(last,selection.value.r0)),r1:Math.max(0,Math.min(last,selection.value.r1))};checked.value=new Set([...checked.value].filter(key=>props.modelValue.some(row=>row.key===key)));});
onMounted(()=>{window.addEventListener('pointermove',pointerMove);window.addEventListener('pointerup',pointerUp);window.addEventListener('pointercancel',cancelPointer);document.addEventListener('pointerdown',outside);window.addEventListener('scroll',viewportChanged,true);window.addEventListener('resize',viewportChanged);});
onBeforeUnmount(()=>{mounted=false;cancelPointer();window.removeEventListener('pointermove',pointerMove);window.removeEventListener('pointerup',pointerUp);window.removeEventListener('pointercancel',cancelPointer);document.removeEventListener('pointerdown',outside);window.removeEventListener('scroll',viewportChanged,true);window.removeEventListener('resize',viewportChanged);directory.clear();});
</script>

<style scoped>
.discount-sheet{position:relative;margin-top:18px;border:1px solid var(--el-border-color-lighter);border-radius:10px;background:var(--el-bg-color);color:var(--el-text-color-primary)}
.sheet-toolbar,.sheet-bulk,.sheet-confirm{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:12px 14px}.sheet-toolbar .el-button+.el-button{margin-left:0}.sheet-toolbar label{display:flex;align-items:center;gap:5px;margin-left:auto;font-size:13px}.sheet-bulk{background:var(--el-color-primary-light-9)}.sheet-grow{flex:1}.sheet-bottom{font-size:12px;color:var(--el-text-color-regular)}
select,.sheet-bulk input,.sheet-popover input:not([type=checkbox]){font:inherit;color:inherit;background:var(--el-bg-color);border:1px solid var(--el-border-color);border-radius:5px;padding:7px;max-width:100%}.sheet-bulk input{width:220px}.sheet-scroll{overflow:auto;max-height:480px;border-block:1px solid var(--el-border-color-lighter)}
.sheet-table{border-collapse:separate;border-spacing:0;min-width:1100px;width:100%;table-layout:fixed;font-size:13px;user-select:none}.sheet-table th{position:sticky;top:0;z-index:2;background:var(--el-fill-color-light);text-align:left;font-weight:500;color:var(--el-text-color-regular);padding:9px}.sheet-table td,.sheet-table th{border-right:1px solid var(--el-border-color-lighter);border-bottom:1px solid var(--el-border-color-lighter)}.sheet-table td{height:45px;position:relative;padding:0}.sheet-table th{width:115px}.sheet-table th:nth-child(3){width:175px}.sheet-table th:last-child{width:170px}.sheet-table .row-number{width:52px;position:sticky;left:0;background:var(--el-fill-color-light);z-index:1;text-align:center}.sheet-table th.row-number{z-index:3}.row-number small{font-size:11px;color:var(--el-text-color-secondary);margin-left:3px}
.cell-focus{display:block;border:0;background:transparent;color:inherit;width:100%;height:100%;min-height:44px;text-align:left;font:inherit;padding:9px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.cell-focus:focus-visible{outline:2px solid var(--el-color-primary);outline-offset:-2px}.cell-tag{display:inline-block;padding:1px 6px;border-radius:4px;background:var(--el-color-primary-light-9);color:var(--el-color-primary);max-width:100%;overflow:hidden;text-overflow:ellipsis;vertical-align:middle}.activities-tag{color:var(--el-text-color-regular);background:var(--el-fill-color)}.muted{color:var(--el-text-color-secondary)}
.cell-selected{background:var(--el-color-primary-light-9)}.cell-anchor{outline:2px solid var(--el-color-primary);outline-offset:-2px}.selection-top{border-top:1px solid var(--el-color-primary)!important}.selection-bottom{border-bottom:1px solid var(--el-color-primary)!important}.selection-left{border-left:1px solid var(--el-color-primary)!important}.selection-right{border-right:1px solid var(--el-color-primary)!important}.cell-invalid{box-shadow:inset 0 -2px var(--el-color-danger)}.fill-target{background:var(--el-color-primary-light-8);outline:1px dashed var(--el-color-primary);outline-offset:-1px}.sheet-fill-handle{position:absolute;right:1px;bottom:1px;width:11px;height:11px;min-height:0;padding:0;border:1px solid var(--el-bg-color);background:var(--el-color-primary);z-index:2;cursor:crosshair;touch-action:none}
.cell-editor{position:absolute;inset:0;width:100%;height:100%;border:2px solid var(--el-color-primary);background:var(--el-bg-color);color:inherit;font:inherit;padding:7px;box-sizing:border-box}.sheet-price{padding:6px 9px!important;color:var(--el-text-color-regular);background:var(--el-fill-color-lighter)}.sheet-price small{display:block;font-size:11px}.sheet-price :deep(.el-button){font-size:12px}.sheet-validation{padding:7px!important;font-size:12px}.issue-button{border:0;background:none;color:var(--el-color-danger);font:inherit;text-align:left;padding:0}.sheet-message,.sheet-time-hint{margin:0;padding:6px 14px;font-size:12px;color:var(--el-text-color-regular)}.quick-footer{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:12px 14px;font-size:12px;color:var(--el-text-color-regular)}
.sheet-popover{position:fixed;box-sizing:border-box;display:flex;flex-direction:column;width:290px;max-width:calc(100vw - 16px);z-index:3000;padding:12px;border:1px solid var(--el-border-color);border-radius:8px;background:var(--el-bg-color);color:var(--el-text-color-primary);font-size:13px;box-shadow:var(--el-box-shadow-light);overflow:auto}.sheet-popover>label{display:flex;flex-direction:column;gap:8px;flex-shrink:0}.sheet-popover>button{flex-shrink:0}.sheet-options{display:flex;flex-direction:column;gap:8px;max-height:230px;min-height:0;overflow:auto;margin:10px 0}.sheet-options label{display:flex;align-items:center;gap:6px}.sheet-popover button{font:inherit;color:inherit;background:var(--el-bg-color);border:1px solid var(--el-border-color);border-radius:5px;padding:6px 9px;text-align:left}.sheet-confirm{background:var(--el-color-warning-light-9);font-size:13px}
@media(max-width:600px){.sheet-toolbar{padding:10px}.sheet-toolbar label{margin-left:0}.sheet-bulk input{width:100%}.sheet-scroll{max-height:420px}}
.sheet-toolbar .add-count{margin-left:0}.add-count input{width:76px;padding:7px;border:1px solid var(--el-border-color);border-radius:5px;font:inherit;color:inherit;background:var(--el-bg-color)}
</style>
