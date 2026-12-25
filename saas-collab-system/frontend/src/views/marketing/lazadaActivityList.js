import {ref} from 'vue';
import {flashRequest} from '../../api/lazadaFlash';

export function useActivityList({stores,storeId,current,rows,total,busy,error,page,filter,search,notice,day,picked,dated,labels,across}) {
  let generation=0;
  const pageSize=ref(25), activityTable=ref(null);
  const logs=ref([]), synced=ref({}), readTime=ref(''), sourceMode=ref(false);
  const logOpen=ref(false), rangeOpen=ref(false), syncRange=ref(null);
  function record(scope,count) {
    const time=new Date().toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}).split(' ')[1];
    logs.value.unshift({code:across.value?'全部店铺':current.value?.code,scope,count,time});
    return time;
  }
  function future(n) {
    const today=new Date().toLocaleDateString('sv-SE',{timeZone:current.value.timezone});
    const last=new Date(today+'T00:00:00Z');
    last.setUTCDate(last.getUTCDate()+n-1);
    day.value=[today,last.toISOString().slice(0,10)];
    load(1);
  }
  async function syncPicked(selection=picked.value) {
    const turn = ++generation;
    busy.value = true;
    notice.value = '';
    const selected = [...selection];
    try {
      for (const row of selected) {
        const data = await flashRequest('lazada/', 'get', undefined, {store_id:row.storeId || storeId.value,page:1,activity_id:row.id});
        if (turn !== generation) return;
        if (data.rows[0]?.id !== row.id) throw new Error('活动已变化，请重新查询');
        Object.assign(row, data.rows[0]);
      }
      const time=record('指定活动',selected.length);
      selected.forEach(row=>{synced.value[row.id]=time;});
      notice.value = '已同步 ' + selected.length + ' 场活动';
      if (filter.value || day.value || across.value) await load(1);
    } catch (e) {
      if (turn === generation) notice.value = e.message || '部分活动同步失败';
    } finally { if (turn === generation) busy.value = false; }
  }
  async function load(next, cached = false) {
    if (!cached) { activityTable.value?.clearSelection?.(); picked.value=[]; }
    if ((day.value || across.value) && cached && !busy.value) {
      page.value = next;
      rows.value = dated.value.slice((next-1)*pageSize.value,next*pageSize.value);
      return;
    }
    const turn = ++generation;
    busy.value = true;
    rows.value = [];
    total.value = 0;
    error.value = '';
    page.value = next;
    try {
      const scope=across.value ? stores.value : [current.value];
      const combined=[];
      const collect=Boolean(day.value || across.value);
      for (const store of scope) {
        const first=(next-1)*pageSize.value;
        const params={store_id:store.id,page:collect?1:Math.floor(first/10)+1};
        if (filter.value) params.status=filter.value;
        if (search.value) params.activity_id=search.value;
        const data=await flashRequest('lazada/','get',undefined,{...params});
        if (turn!==generation) return;
        if (!collect) {
          const chunk=[...data.rows];
          const offset=first%10;
          while (chunk.length<offset+pageSize.value && first-offset+chunk.length<data.total) {
            const more=await flashRequest('lazada/','get',undefined,{...params,page:++params.page});
            if(turn!==generation) return;
            if (!more.rows.length || more.total!==data.total) throw new Error('活动列表已变化，请重新同步');
            chunk.push(...more.rows);
          }
          if (new Set(chunk.map(r=>r.id)).size!==chunk.length) throw new Error('活动列表已变化，请重新同步');
          const visible=chunk.slice(offset,offset+pageSize.value);
          synced.value={};
          readTime.value=record(search.value || (labels[filter.value] || '全部')+' · 第 '+next+' 页',visible.length);
          rows.value=visible;
          total.value=data.total;
          return;
        }
        const all=[...data.rows];
        if (data.total>500) throw new Error(store.code+' 超过 500 场，请按状态或完整编号缩小范围后再同步');
        while (all.length<data.total) {
          params.page++;
          const more=await flashRequest('lazada/','get',undefined,{...params});
          if (turn!==generation) return;
          if (!more.rows.length || more.total!==data.total) throw new Error('活动列表已变化，请重新同步');
          all.push(...more.rows);
        }
        if (new Set(all.map(r=>r.id)).size!==data.total) throw new Error('活动列表不完整，请重新同步');
        for (const row of all) {
          const date=row.start.slice(0,10);
          if (day.value && (date<day.value[0] || date>day.value[1])) continue;
          combined.push(across.value ? {...row,storeId:store.id,code:store.code} : row);
        }
      }
      dated.value=combined.sort((a,b)=>b.start.localeCompare(a.start));
      synced.value={};
      readTime.value=record(day.value?.join(' 至 ') || labels[filter.value] || '全部场次',combined.length);
      total.value=combined.length;
      page.value=Math.min(next,Math.ceil(total.value/pageSize.value) || 1);
      rows.value=dated.value.slice((page.value-1)*pageSize.value,page.value*pageSize.value);
    } catch (e) {
      if (turn === generation) error.value = e.message || '读取闪购失败';
    } finally {
      if (turn === generation) busy.value = false;
    }
  }
  return {pageSize,activityTable,logs,synced,readTime,sourceMode,logOpen,rangeOpen,syncRange,future,syncPicked,load};
}
