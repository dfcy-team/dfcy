import {ref} from 'vue';
import {flashRequest} from '../../api/lazadaFlash';

export function useActivityList({stores,storeId,current,rows,total,busy,error,page,filter,search,notice,day,picked,dated,labels,across}) {
  let generation=0;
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
    picked.value = [];
    if ((day.value || across.value) && cached && !busy.value) {
      page.value = next;
      rows.value = dated.value.slice((next-1)*10,next*10);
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
        const params={store_id:store.id,page:collect?1:next};
        if (filter.value) params.status=filter.value;
        if (search.value) params.activity_id=search.value;
        const data=await flashRequest('lazada/','get',undefined,{...params});
        if (turn!==generation) return;
        if (!collect) {
          synced.value={};
          readTime.value=record(search.value || (labels[filter.value] || '全部')+' · 第 '+next+' 页',data.rows.length);
          rows.value=data.rows;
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
      page.value=Math.min(next,Math.ceil(total.value/10) || 1);
      rows.value=dated.value.slice((page.value-1)*10,page.value*10);
    } catch (e) {
      if (turn === generation) error.value = e.message || '读取闪购失败';
    } finally {
      if (turn === generation) busy.value = false;
    }
  }
  return {logs,synced,readTime,sourceMode,logOpen,rangeOpen,syncRange,future,syncPicked,load};
}
