import { mount } from '@vue/test-utils';
import { describe, it, expect } from 'vitest';
import Chart from '../src/views/sales-management/BoardHourlyTrend.vue';
describe('hourly comparison', () => {
  it('renders hourly bars and cumulative values without creating missing hours', async () => {
    const wrapper = mount(Chart, { props: { current: [{date:'01:00',sales_amount:'10',order_count:1},{date:'03:00',sales_amount:'20',order_count:2}], previous: [{date:'01:00',sales_amount:'5',order_count:3}], metric:'sales_amount',unit:'PHP' } });
    expect(wrapper.findAll('rect title')).toHaveLength(3);
    expect(wrapper.findAll('rect[tabindex="0"]')).toHaveLength(24);
    expect(wrapper.findAll('circle')).toHaveLength(2);
    expect(wrapper.text()).toContain('今日累计：30 PHP');
    expect(wrapper.text()).toContain('昨日 01:00：5 PHP');
    expect(wrapper.text()).toContain('23:00');
    await wrapper.setProps({metric:'order_count',unit:'单'});
    expect(wrapper.text()).toContain('今日累计：3 单');
    expect(wrapper.find('svg').attributes('aria-label')).toContain('订单量');
  });
});

describe('hourly advertising overlay', () => {
  const props = {
    current:[{date:'01:00',sales_amount:'9999',order_count:4}], previous:[],
    metric:'sales_amount', unit:'CNY',
    advertising:{hours:[
      {hour:1,expense:'10.125',matched_sales_amount:'50.625'},
      {hour:2,expense:'0',matched_sales_amount:'20'},
      {hour:4,expense:'12',matched_sales_amount:null},
      {hour:5,expense:null,matched_sales_amount:'0'},
    ]},
  };
  it('uses matched sales only, separates zero from missing, and leaves gaps', async () => {
    const w = mount(Chart,{props});
    expect(w.find('.expense-curve').exists()).toBe(false);
    expect(w.find('.roi-curve').exists()).toBe(false);
    await w.get('.spend').trigger('click');
    await w.get('.roi').trigger('click');
    expect(w.get('.expense-curve path').attributes('d').match(/M/g)).toHaveLength(2);
    expect(w.findAll('.roi-curve circle')).toHaveLength(1);
    const hits = w.findAll('rect[tabindex]');
    await hits[1].trigger('focus');
    const tip = () => w.get('[role=tooltip]').text();
    expect(tip()).toContain('10.13 CNY');
    expect(tip()).toContain('5.00 倍');
    expect(tip()).toContain('20.00%');
    await hits[2].trigger('focus');
    expect(tip()).toContain('0.00 CNY');
    expect(tip()).toContain('ROI 不可计算');
    await hits[3].trigger('focus');
    expect(tip()).toContain('暂无小时数据');
    await hits[4].trigger('focus');
    expect(tip()).toContain('12.00 CNY');
    expect(tip()).toContain('ROI 不可计算');
    await hits[4].trigger('blur');
    expect(w.find('[role=tooltip]').exists()).toBe(false);
    await w.setProps({metric:'order_count', unit:'单'});
    expect(w.findAll('button')).toHaveLength(0);
    expect(w.find('.expense-curve').exists()).toBe(false);
    w.unmount();
  });
  it('does not infer hourly sales from the board total on legacy responses', () => {
    const w = mount(Chart,{props:{...props,advertising:{hours:[{hour:1,expense:100}]}}});
    expect(w.findAll('rect[tabindex]')[1].attributes('aria-label')).toContain('ROI 不可计算');
    w.unmount();
  });
});
