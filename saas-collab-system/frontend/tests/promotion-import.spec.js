import { describe, it, expect } from 'vitest';
import { promotionRows } from '../src/components/promotionImport';

describe('推广支出导入', () => {
  it('reads store and date for expenses without platform orders', () => {
    const [row] = promotionRows([['订单号', '店铺编码', '登记日期', '实付金额', '汇率'],
      ['001', 'SP5TH', new Date('2026-04-11T00:00:00Z'), 443, 4.82]]);
    expect(row).toMatchObject({ store_code: 'SP5TH', expense_date: '2026-04-11', order_amount: '443' });
  });
  it('reads the shared template without rounding rates or losing leading zeroes', () => {
    const rows = promotionRows([['通用模板'], [], [], ['订单号', '实付金额（当地币）', '汇率', '单价（元）', '空包费（元）'],
      ['00123', 915, 9.1512345678, null, 0], ['00124', null, 9, 7, 1]]);
    expect(rows[0]).toMatchObject({ line: 5, number: '00123', order_amount: '915', exchange_rate: '9.1512345678', empty_fee: '0' });
    expect(rows[1].order_amount).toBe('');
  });
  it('maps legacy columns, flags duplicate rows across batches and preserves missing rates for correction', () => {
    const rows = promotionRows([['订单号', '店铺简写', '货款', '空包', '单价', '汇率', '总价'],
      ['A', 'SP8', 300, 2, 7, 8.8, 99], ...Array.from({ length: 500 }, (_, i) => ['B' + i]), ['A']]);
    expect(rows[0]).toMatchObject({ order_amount: '300', empty_fee: '2', unit_price: '7', exchange_rate: '8.8' });
    expect(rows[0].blocked).toBeTruthy();
    expect(rows[501].blocked).toBeTruthy();
    expect(rows[1].exchange_rate).toBe('');
  });
});
