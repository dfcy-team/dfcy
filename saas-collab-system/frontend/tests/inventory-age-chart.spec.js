vi.stubGlobal('ResizeObserver',class{observe(){} disconnect(){}});
import{describe,it,expect,vi}from'vitest';import{mount}from'@vue/test-utils';import Chart from'../src/views/inventory/InventoryAgeChart.vue';
describe('age dual axis chart',()=>{it('renders direct labels, independent axes and keyboard selection without a table',async()=>{const w=mount(Chart,{props:{data:{missing_cost_units:2,buckets:[{key:'0_30',label:'0–30天',units:10,value_rmb:'20.00',missing_cost_units:2},{key:'unknown',label:'库龄未知',units:3,value_rmb:null,missing_cost_units:3}]}}});expect(w.text()).toContain('库存数量（件）');expect(w.text()).toContain('人民币元');expect(w.text()).toContain('双轴独立刻度');expect(w.text()).toContain('¥20.00');expect(w.find('table').exists()).toBe(false);expect(w.findAll('circle')).toHaveLength(1);await w.find('[role=button]').trigger('keydown.enter');expect(w.emitted('select')[0][0].key).toBe('0_30');});it('does not fabricate zero money when all costs missing',()=>{const w=mount(Chart,{props:{data:{buckets:[{key:'unknown',label:'未知',units:4,value_rmb:null}]}}});expect(w.findAll('circle')).toHaveLength(0);expect(w.text()).toContain('暂无已确认人民币货值');});});

it('uses rounded independent scales and keeps quantity and value labels apart',()=>{
 const w=mount(Chart,{props:{data:{buckets:[{key:'0_30',label:'0–30天',units:218362,value_rmb:'3480870.05'},{key:'unknown',label:'库龄未知',units:0,value_rmb:'0.00'}]}}});
 expect(w.text()).toContain('万件');expect(w.text()).toContain('人民币万元');
 const groups=w.findAll('g[role=button]');for(const group of groups){const quantity=Number(group.find('.quantity-label').attributes('y'));const value=Number(group.find('.value-label').attributes('y'));expect(quantity-value).toBeGreaterThanOrEqual(23)}
 expect(w.find('svg').attributes('viewBox').split(' ').at(-1)).toBe('270');
 const ticks=w.findAll('g:not([role]) .quantity-axis').map(n=>n.text());expect(ticks).toEqual(['0','7.5','15','22.5','30']);
});
