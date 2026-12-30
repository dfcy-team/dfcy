export function cell(row, key) {
  const value = row.fields[key];
  if (Array.isArray(value)) return value.join('、');
  if (key === '创建时间' && value) return new Date(value).toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' });
  return value == null ? '' : String(value);
}

export function filterRows(rows, query) {
  const word = query.keyword.trim().toLowerCase();
  return rows.filter(row => {
    if (query.shop && row.store !== query.shop) return false;
    const done = cell(row, '是否运行完成');
    if (query.status === 'local' && row.source) return false;
    if (query.status === 'done' && done !== '是') return false;
    if (query.status === 'open' && done !== '否') return false;
    if (query.status === 'missing' && (done || !row.source)) return false;
    if (query.category && !row.fields['商品类目']?.includes(query.category)) return false;
    if (query.measure && (query.min !== '' || query.max !== '')) {
      const raw = query.measure === '发送成功次数' ? String(row.success ?? '') : cell(row, query.measure);
      if (!raw || !Number.isFinite(Number(raw))) return false;
      if (query.min !== '' && Number(raw) < Number(query.min)) return false;
      if (query.max !== '' && Number(raw) > Number(query.max)) return false;
    }
    return !word || Object.keys(row.fields).some(k => cell(row, k).toLowerCase().includes(word));
  });
}

export function csv(rows, keys) {
  function quote(value) {
    if (/^\s*[=+@-]/.test(value) || /^[\t\r\n]/.test(value)) value = "'" + value;
    else if (/^\d{15,}$/.test(value)) value = '\t' + value;
    return '"' + value.replaceAll('"', '""') + '"';
  }
  return '\ufeff' + [keys.map(quote).join(','), ...rows.map(row =>
    keys.map(key => quote(cell(row, key))).join(','))].join('\r\n');
}
