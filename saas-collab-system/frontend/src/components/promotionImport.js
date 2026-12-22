const text = value => String(value ?? '').trim();

export function promotionRows(data) {
  const header = data.findIndex(row => row.some(cell => /^(平台)?订单号$/.test(text(cell))));
  if (header < 0) throw new Error('当前工作表没有订单号列，请切换工作表。');
  const titles = data[header].map(cell => text(cell).replace(/\s/g, '').replace(/[（(].*$/, ''));
  const column = (...names) => titles.findIndex(title => names.includes(title));
  const number = column('订单号', '平台订单号');
  const amount = column('实付金额', '登记实付', '货款', '实付');
  const rate = column('汇率', '登记汇率');
  const unit = column('单价'), empty = column('空包费', '空包');
  const counts = new Map(), rows = [];
  data.slice(header + 1).forEach((row, i) => {
    const id = text(row[number]);
    if (!id || ['合计', '总计', '订单号'].includes(id)) return;
    counts.set(id, (counts.get(id) || 0) + 1);
    rows.push({ number: id, line: header + i + 2, order_amount: text(row[amount]),
      exchange_rate: text(row[rate]), unit_price: text(row[unit]), empty_fee: text(row[empty]),
      blocked: typeof row[number] === 'number' && !Number.isSafeInteger(row[number]) ? '请将原始订单号按文本填写' : '' });
  });
  if (!rows.length) throw new Error('当前工作表没有订单，请从表头下方开始填写。');
  for (const row of rows) {
    if (counts.get(row.number) > 1) row.blocked = '工作表内重复，请核对原文件';
  }
  return rows;
}
