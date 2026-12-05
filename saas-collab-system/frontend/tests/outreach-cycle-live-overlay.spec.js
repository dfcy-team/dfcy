// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import { compile, defineComponent, nextTick, ref } from 'vue';

// Compile the actual detail template from the shipping SFC, not a copied renderer
// or a patcher tied to an unrelated historical production asset.
const source = readFileSync('src/views/influencers/OutreachTaskList.vue', 'utf8');
const start = source.indexOf('<section v-if="detailTask.outreach_cycle"');
if (start < 0) throw new Error('Missing actual outreach cycle detail section');
const end = source.indexOf('</section>', start);
if (end < 0) throw new Error('Unclosed outreach cycle detail section');
const render = compile(source.slice(start, end + '</section>'.length));
const mountDetail = cycle => {
  const detailTask = ref({ outreach_cycle: cycle });
  const wrapper = mount(defineComponent({
    setup: () => ({ detailTask, displaySentChannels: values => (values || []).join('、') }),
    render,
  }));
  return { wrapper, detailTask };
};

describe('actual outreach task cycle detail', () => {
  it('does not render a cycle panel without cycle evidence', () => {
    const { wrapper } = mountDetail(null);
    expect(wrapper.find('[aria-label="建联核心数据"]').exists()).toBe(false);
    wrapper.unmount();
  });
  it('renders observed applications without inventing invited counts or conversion', () => {
    const { wrapper } = mountDetail({ source: 'application_create_time', applications: 36, approved: 8,
      invited: null, sample_approval_rate: '22.22%', observation_date: '2026-12-04' });
    expect(wrapper.findAll('b').map(node => node.text())).toEqual(['待核验', '36', '8', '—', '22.22%', '—']);
    expect(wrapper.text()).toContain('缺少覆盖本周期的成功发送记录');
    expect(wrapper.text()).toContain('2026-12-04');
    wrapper.unmount();
  });
  it('keeps genuine zeros and updates the panel when another task is opened', async () => {
    const { wrapper, detailTask } = mountDetail({ invited: 0, applications: 0, approved: 0,
      creator_response_rate: '0%', sample_approval_rate: '0%', outreach_conversion_rate: '0%',
      baseline_complete: true, sent_source_channels: ['verified_log'] });
    expect(wrapper.findAll('b').map(node => node.text())).toEqual(['0', '0', '0', '0%', '0%', '0%']);
    expect(wrapper.text()).toContain('verified_log');
    detailTask.value = { outreach_cycle: null };
    await nextTick();
    expect(wrapper.find('section').exists()).toBe(false);
    wrapper.unmount();
  });
});
