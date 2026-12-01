import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import { warehouseItemPairs } from '../src/utils/orderPresentation';
import SalesOrderDetailPanel from '../src/components/SalesOrderDetailPanel.vue';

const line = (id, overrides = {}) => ({ id, seller_sku: 'TEST-SKU', platform_product_id: 'PRODUCT-1',
  platform_variant_id: 'VARIANT-1', internal_sku: 'INTERNAL-1', quantity: 1,
  currency: 'CNY', sale_unit_price: '80.54', line_total_amount: '80.54', ...overrides });
const order = (items = [line(1), line(2)], packages = [{ items: [{ sku: 'TEST-SKU', quantity: 2 }] }]) => ({
  id: 1, items, currency: 'CNY', store: {}, order_observations: {},
  warehouse_summary: { snapshot: { packages } },
});

describe('warehouse SKU group matching', () => {
  it('matches two distinct platform lines to one warehouse quantity without changing the inputs', () => {
    const data = order(), before = JSON.stringify(data);
    const pairs = warehouseItemPairs(data);
    expect(pairs).toHaveLength(1);
    expect(pairs[0].lines.map(item => item.id)).toEqual([1, 2]);
    expect(pairs[0]).toMatchObject({ quantity: 2, warehouseQuantity: 2, mismatch: false, quantityKnown: true });
    expect(pairs[0].matches).toHaveLength(1);
    expect(JSON.stringify(data)).toBe(before);
  });
  it('retains all split warehouse packages and compares their sum with the platform group', () => {
    const pairs = warehouseItemPairs(order(undefined, [
      { package_no: 'P1', items: [{ sku: 'TEST-SKU', quantity: 1 }] },
      { package_no: 'P2', items: [{ warehouse_sku: 'TEST-SKU', quantity: 1 }] },
    ]));
    expect(pairs).toHaveLength(1);
    expect(pairs[0].matches.map(item => item.package_no)).toEqual(['P1', 'P2']);
    expect(pairs[0]).toMatchObject({ quantity: 2, warehouseQuantity: 2, mismatch: false });
  });
  it('flags a quantity difference instead of manufacturing a per-line allocation', () => {
    const pair = warehouseItemPairs(order(undefined, [{ items: [{ sku: 'TEST-SKU', quantity: 3 }] }]))[0];
    expect(pair).toMatchObject({ quantity: 2, warehouseQuantity: 3, mismatch: true });
    expect(pair.matches[0].quantity).toBe(3);
  });
  it.each(['platform_product_id', 'platform_variant_id', 'internal_sku'])('does not merge conflicting %s identities', (field) => {
    const pairs = warehouseItemPairs(order([line(1), line(2, { [field]: 'OTHER' })]));
    expect(pairs.filter(pair => pair.line)).toHaveLength(2);
    expect(pairs.filter(pair => pair.line).every(pair => !pair.matches.length)).toBe(true);
    expect(pairs.filter(pair => !pair.line)).toHaveLength(1);
  });
  it('keeps repeated SKUs without product identity unresolved', () => {
    const items = [1, 2].map(id => ({ id, seller_sku: 'TEST-SKU', quantity: 1 }));
    expect(warehouseItemPairs(order(items)).filter(pair => pair.line).every(pair => !pair.matches.length)).toBe(true);
  });
  it('does not consume one warehouse item for two distinct platform SKU groups', () => {
    const pairs = warehouseItemPairs(order([line(1), line(2, { seller_sku: 'OTHER-SKU' })],
      [{ items: [{ sku: 'TEST-SKU', warehouse_sku: 'OTHER-SKU', quantity: 2 }] }]));
    expect(pairs.filter(pair => pair.line).every(pair => !pair.matches.length)).toBe(true);
  });
  it.each([null, '', 'invalid'])('keeps unknown quantities unresolved: %s', (quantity) => {
    const pair = warehouseItemPairs(order(undefined, [{ items: [{ sku: 'TEST-SKU', quantity }] }]))[0];
    expect(pair.quantityKnown).toBe(false);
    expect(pair.warehouseQuantity).toBeNull();
  });
  it('does not claim a match against a stale warehouse snapshot', () => {
    const data = order(); data.warehouse_summary.stale = true;
    expect(warehouseItemPairs(data).filter(pair => pair.line).every(pair => !pair.matches.length)).toBe(true);
  });
  it('shows both original line prices beside one warehouse total and counts both matched lines', () => {
    const wrapper = mount(SalesOrderDetailPanel, { props: { order: order() }, global: { stubs: {
      OrderWarehouseInfo: true, OrderStatusLog: true, OrderRegistrationLinks: true,
      ElButton: { template: '<button><slot /></button>' }, ElTag: { template: '<span><slot /></span>' },
    } } });
    expect(wrapper.findAll('.goods-row')).toHaveLength(1);
    expect(wrapper.findAll('.line-price')).toHaveLength(2);
    expect(wrapper.text()).toContain('2 条明细 · 合计数量 2');
    expect(wrapper.text()).toContain('SKU 一致 · 合计数量一致');
    expect(wrapper.text()).toContain('2 / 2 项已对应');
    expect(wrapper.text()).not.toContain('未确认对应的平台商品');
    wrapper.unmount();
  });
});
