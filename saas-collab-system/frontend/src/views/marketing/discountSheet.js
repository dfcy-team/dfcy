import { copyConfig } from '../../api/discounts';

export const SHEET_LIMIT = 200;
export function sheetFields(isLz) {
  return ['store_id', ...(!isLz ? ['activity_ids'] : []), 'spu', 'spec1', 'spec2', 'price', ...(isLz ? ['time_mode', 'start', 'end'] : [])];
}
export function snapshotRows(rows) {
  return rows.map(row => ({ ...row, activity_ids: [...row.activity_ids], activities: [...row.activities] }));
}
export function hasSheetInput(row) {
  return Boolean(row.store_id || row.spu || row.spec1 || row.spec2 || row.price || row.start || row.end || row.time_mode === 'set');
}
export function assignSheetCell(row, field, value, stores, isLz) {
  if (field === 'store_id') {
    const chosen = stores.find(s => String(s.id) === String(value) || s.code === String(value).trim());
    if (value && !chosen) throw new Error(`未找到当前可选店铺：${value}`);
    if (chosen && !chosen.authorization?.read) throw new Error('店铺尚未授权，不能选择');
    if (row.store_id !== (chosen?.id ?? '')) {
      row.store_id = chosen?.id ?? '';
      row.activity_ids = []; row.activities = []; row.catalog = [];
      row.activitiesPending = Boolean(chosen && !isLz); row.loading = false;
      row.activityError = '';
      delete row.pendingActivityNames;
    }
  } else if (field === 'activity_ids') {
    row.activityError = '';
    if (Array.isArray(value)) {
      delete row.pendingActivityNames;
      row.activity_ids = [...value]; row.activitiesPending = false;
    } else {
      const names = String(value).split(/[、,，;]/).map(s => s.trim()).filter(Boolean);
      if (row.activitiesPending) { row.pendingActivityNames = names; row.activity_ids = []; return; }
      delete row.pendingActivityNames;
      if (names.some(name => name !== '全部进行中' && name !== '全部进行中活动' && !row.activities.some(a => String(a.id) === name || a.name === name))) {
        throw new Error('活动未加载或不属于当前店铺，请先选择店铺并等待活动读取完成');
      }
      row.activity_ids = names.some(s => ['全部进行中', '全部进行中活动'].includes(s)) ? row.activities.map(a => a.id) : row.activities.filter(a => names.includes(String(a.id)) || names.includes(a.name)).map(a => a.id);
      row.activitiesPending = false;
    }
  } else if (field === 'time_mode') {
    const mode = { '保留原时间': 'keep', '统一设置日期': 'set', keep: 'keep', set: 'set', '': 'keep' }[value];
    if (!mode) throw new Error('促销时间模式只能为保留原时间或统一设置日期');
    row.time_mode = mode;
  } else row[field] = String(value).trim();
}
export function pasteSheet(rows, text, start, column, fields, stores, isLz) {
  const lines = text.replace(/\r/g, '').split('\n');
  while (lines.length && lines.at(-1) === '') lines.pop();
  if (!lines.length) return rows;
  if (start + lines.length > SHEET_LIMIT) throw new Error(`每次最多 ${SHEET_LIMIT} 行，请拆分配置`);
  if (lines.some(line => line.split('\t').length > fields.length - column)) throw new Error('粘贴列超出输入范围，请检查起始列');
  const next = snapshotRows(rows);
  lines.forEach((line, offset) => {
    while (next.length <= start + offset) next.push(copyConfig({}, []));
    line.split('\t').forEach((value, index) => assignSheetCell(next[start + offset], fields[column + index], value, stores, isLz));
  });
  return next;
}
export function fillSheet(rows, selection, lastRow, fields, stores, isLz) {
  const next = snapshotRows(rows);
  const pattern = rows.slice(selection.r0, selection.r1 + 1);
  for (let index = selection.r1 + 1; index <= lastRow; index++) {
    const source = pattern[(index - selection.r1 - 1) % pattern.length];
    const target = next[index];
    if (selection.c0 > fields.indexOf('store_id') && fields.slice(selection.c0, selection.c1 + 1).includes('activity_ids') && target.store_id !== source.store_id) {
      throw new Error('活动不能跨店铺填充，请同时选择店铺列');
    }
    if (fields.slice(selection.c0, selection.c1 + 1).includes('store_id')) {
      target.activities = [...source.activities];
    }
    for (let col = selection.c0; col <= selection.c1; col++) {
      const field = fields[col];
      assignSheetCell(target, field, source[field], stores, isLz);
      if (field === 'store_id' && target.store_id === source.store_id && !isLz) {
        target.activities = [...source.activities];
        target.activity_ids = fields.slice(selection.c0, selection.c1 + 1).includes('activity_ids') ? [...source.activity_ids] : source.activities.map(a => a.id);
        target.activitiesPending = source.activitiesPending;
      }
    }
  }
  return next;
}
export function sheetIssues(rows, stores, isLz) {
  return rows.map((row, index) => {
    if (!hasSheetInput(row)) return [];
    const errors = [];
    const shop = stores.find(s => s.id === row.store_id);
    if (!shop) errors.push({ field: 'store_id', message: '请选择店铺' });
    else if (!shop.authorization?.read) errors.push({ field: 'store_id', message: '店铺尚未授权' });
    if (!isLz && (!row.activity_ids.length || row.activitiesPending)) errors.push({ field: 'activity_ids', message: row.activitiesPending ? '活动读取中' : '请选择活动' });
    if (!isLz && row.activityError) errors.push({ field: 'activity_ids', message: row.activityError });
    if (!row.spu.trim()) errors.push({ field: 'spu', message: '缺少SPU' });
    if (!row.price || !/^\d+(\.\d+)?$/.test(row.price) || !Number.isFinite(Number(row.price)) || Number(row.price) <= 0) errors.push({ field: 'price', message: '请输入有效价格' });
    else if (Number(row.price)>999999999999 || row.price.length>40 || (String(row.price).split('.')[1] || '').replace(/0+$/, '').length > (['VND','IDR','JPY'].includes(shop?.currency)?0:2)) errors.push({field:'price',message:'价格超出金额或币种精度限制'});
    if (isLz && row.time_mode === 'set') {
      if (!row.start && !row.end) errors.push({field:'start',message:'请至少填写一个日期，或选择保留'});
      for(const field of ['start','end']) if(row[field] && !Number.isFinite(Date.parse(row[field]))) errors.push({field,message:'日期无效'});
      if (row.start && row.end && row.start >= row.end) errors.push({ field: 'end', message: '结束时间须晚于开始时间' });
    }
    const peers = rows.filter((other, n) => n !== index && row.store_id && row.spu && other.store_id === row.store_id && other.spu.trim().toLowerCase() === row.spu.trim().toLowerCase() && other.spec1.trim().toLowerCase() === row.spec1.trim().toLowerCase() && other.spec2.trim().toLowerCase() === row.spec2.trim().toLowerCase() && (isLz || other.activity_ids.some(id => row.activity_ids.includes(id))));
    if (peers.length) errors.push({ field: 'price', message: peers.some(other => Number(other.price) !== Number(row.price) || (isLz && [other.time_mode, other.start, other.end].join('|') !== [row.time_mode, row.start, row.end].join('|'))) ? '同级配置冲突' : '重复配置' });
    return errors;
  });
}
