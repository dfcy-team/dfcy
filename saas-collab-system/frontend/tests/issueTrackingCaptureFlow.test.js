import { mount, flushPromises } from '@vue/test-utils';
import { it, expect, vi, afterEach } from 'vitest';
import CaptureFlow from '../src/components/issueTracking/CaptureFlow.vue';
import TrackingFloat from '../src/components/issueTracking/TrackingFloat.vue';
import { freezeWorkspace } from '../src/components/issueTracking/pageRegion';
import { tracking } from '../src/api/issueTracking';

vi.mock('../src/components/issueTracking/pageRegion', () => ({ freezeWorkspace: vi.fn() }));
vi.mock('../src/api/issueTracking', () => ({ tracking: vi.fn() }));
vi.mock('vue-router', () => ({ useRoute: () => ({ path: '/influencers/requirements' }) }));
const FormStub = { props: ['context', 'initialDescription', 'initialScreenshot', 'hideCapture', 'requirementDraft'], template: '<div data-form />' };
const region = { props: ['frame'], template: '<div data-region />' };
const base = {
  ElButton: { props: ['disabled', 'loading'], template: '<button :disabled="disabled"><slot/></button>' },
  ElAlert: { props: ['title'], template: '<p role="alert">{{ title }}</p>' },
  ElInput: { props: ['modelValue'], template: '<textarea :value="modelValue" @input="$emit(\'update:modelValue\',$event.target.value)" />' },
  ElDrawer: { props: ['modelValue'], template: '<aside v-if="modelValue"><slot/></aside>' },
  ElImage: true, PageRegionCapture: region, IssueForm: FormStub,
};
const wraps = [];
function render(component, options) {
  const wrapper = mount(component, { ...options, global: { stubs: base, ...options?.global } });
  wraps.push(wrapper);
  return wrapper;
}
afterEach(() => {
  wraps.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  vi.resetAllMocks();
  document.querySelectorAll('[data-test-dialog]').forEach(el => el.remove());
});

it('passes the confirmed region and requirement assignment to the same handling form', async () => {
  const draft = { title: 'Feedback', assigneeId: 7 };
  const w = render(CaptureFlow, {
    props: { candidates: { users: [], departments: [] }, canContinue: true, initialDescription: '选区明细', requirementDraft: draft },
  });
  await w.findAll('button').find(x => x.text().startsWith('下一步')).trigger('click');
  expect(w.findComponent(FormStub).props('initialDescription')).toBe('选区明细');
  expect(w.findComponent(FormStub).props('hideCapture')).toBe(true);
  expect(w.findComponent(FormStub).props('requirementDraft')).toEqual(draft);
  await w.findAll('button').find(x => x.text() === '返回采集内容').trigger('click');
  expect(w.get('textarea').element.value).toBe('选区明细');
});

it('keeps handling disabled while candidate loading has not succeeded', () => {
  const w = render(CaptureFlow, { props: { initialDescription: '选区明细', canContinue: false } });
  expect(w.findAll('button').find(x => x.text().startsWith('下一步')).attributes('disabled')).toBeDefined();
});

it('starts a requirement by selecting a region before requesting handlers; candidate errors can be retried', async () => {
  const path = '/influencers/requirements';
  tracking.mockResolvedValueOnce({ rules: [{ menu_key: path, enabled: true, scope: 'record' }] })
    .mockRejectedValueOnce(new Error('候选暂不可用')).mockResolvedValue({ users: [{ id: 7 }], departments: [] });
  freezeWorkspace.mockResolvedValue({});
  const w = render(TrackingFloat, { props: { requirementsOnly: true } });
  await flushPromises();
  window.dispatchEvent(new CustomEvent('start-requirement-tracking', { detail: { id: 12, title: 'Feedback', assigneeId: 7 } }));
  await flushPromises();
  expect(w.get('[data-region]').exists()).toBe(true);
  expect(w.find('aside').exists()).toBe(false);
  expect(tracking).toHaveBeenCalledTimes(1);
  w.findComponent(region).vm.$emit('selected', { image: null, text: 'Selected content' });
  await flushPromises();
  expect(tracking).toHaveBeenLastCalledWith('candidates/', 'get', null, expect.objectContaining({
    record_type: 'influencer_requirement', record_id: '12', menu_key: path,
  }));
  expect(w.text()).toContain('候选暂不可用');
  await w.findAll('button').find(x => x.text() === '重新加载办理人').trigger('click');
  await flushPromises();
  await w.findAll('button').find(x => x.text().startsWith('下一步')).trigger('click');
  expect(w.findComponent(FormStub).props('requirementDraft')).toEqual({ title: 'Feedback', assigneeId: 7 });
});

it('ignores requirement launch when the menu is configured for page only', async () => {
  tracking.mockResolvedValue({ rules: [{ menu_key: '/influencers/requirements', enabled: true, scope: 'page' }] });
  render(TrackingFloat, { props: { requirementsOnly: true } });
  await flushPromises();
  window.dispatchEvent(new CustomEvent('start-requirement-tracking', { detail: { id: 12 } }));
  await flushPromises();
  expect(freezeWorkspace).not.toHaveBeenCalled();
});

it('hides the floating entry while another business dialog is visible', async () => {
  tracking.mockResolvedValue({ rules: [{ menu_key: '/influencers/requirements', enabled: true, scope: 'both' }] });
  const w = render(TrackingFloat);
  await flushPromises();
  expect(parseInt(w.get('.tracking-float').element.style.bottom)).toBeGreaterThanOrEqual(140);
  const dialog = document.createElement('section');
  dialog.setAttribute('role', 'dialog');
  dialog.setAttribute('data-test-dialog', '');
  dialog.style.opacity = '1';
  dialog.getBoundingClientRect = () => ({ width: 500, height: 400 });
  document.body.append(dialog);
  await flushPromises();
  expect(w.find('.tracking-float').exists()).toBe(false);
});
