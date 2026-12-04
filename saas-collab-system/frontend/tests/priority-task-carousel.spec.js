import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import { createElementBlock, createVNode, defineComponent, nextTick, openBlock, ref } from 'vue';
import PriorityTaskCarousel from '../src/views/influencers/PriorityTaskCarousel.vue';
import { installPriorityCarousel } from '../scripts/priority-carousel-hotfix.mjs';

describe('priority task carousel', () => {
  it('updates live hotfix component props inside a compiled parent block', async () => {
    const groups = ref({ urgent: [], high: [] });
    const source = installPriorityCarousel('function renderPriority(){return null;}\nfunction renderActivity(){}', '/assets/PriorityTaskCarousel-abc123.js');
    const factory = new Function('u', 'PriorityTaskCarousel', 'priorityTasks', 'activityLoading', 'activityError', 'priorityLoadError', source.slice(source.indexOf('\n') + 1) + '\nreturn renderPriority;');
    const render = factory(createVNode, PriorityTaskCarousel, groups, ref(false), ref(false), ref(false));
    const wrapper = mount(defineComponent({ setup: () => () => { openBlock(); return createElementBlock('main', null, [render()]); } }));
    expect(wrapper.text()).toContain('暂无重点建联任务');
    groups.value = { urgent: [{ id: 1, task_no: 'A', task_name: 'Loaded' }], high: [] };
    await nextTick();
    expect(wrapper.find('.task').text()).toContain('Loaded');
    wrapper.unmount();
  });
  it('shows one task per priority and rotates each group independently', async () => {
    const wrapper = mount(PriorityTaskCarousel, { props: { groups: {
      urgent: [{ id: 1, task_no: 'A', task_name: 'First' }],
      high: [2, 3].map(id => ({ id, task_no: String(id), task_name: 'High priority' })),
      normal: [4, 5].map(id => ({ id, task_no: String(id), task_name: 'Normal priority' })),
    } } });
    const taskNos = () => wrapper.findAll('.task strong').map(node => node.text());
    expect(taskNos()).toEqual(['A', '2', '4']);
    expect(wrapper.find('[aria-label="下一条紧急任务"]').exists()).toBe(false);
    await wrapper.get('[aria-label="下一条高任务"]').trigger('click');
    expect(taskNos()).toEqual(['A', '3', '4']);
    await wrapper.get('[aria-label="上一条普通任务"]').trigger('click');
    expect(taskNos()).toEqual(['A', '3', '5']);
    await wrapper.get('[aria-label="下一条高任务"]').trigger('click');
    expect(taskNos()).toEqual(['A', '2', '5']);
    await wrapper.setProps({ groups: { urgent: [], high: [] } });
    expect(wrapper.findAll('.task')).toHaveLength(0);
    expect(wrapper.text()).toContain('暂无重点建联任务');
    wrapper.unmount();
  });
});
