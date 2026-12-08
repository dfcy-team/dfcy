import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
const api = vi.hoisted(() => ({ requestApi: vi.fn(), fetchApiFile: vi.fn() }));
vi.mock('../src/api/request', () => api);
import Page from '../src/views/influencers/InfluencerRequirements.vue';

afterEach(() => vi.restoreAllMocks());
describe('requirement images', () => {
  it('shows the tenant record count and puts the list before the submission panel', async () => {
    api.requestApi.mockResolvedValue({ success: true, data: {
      results: [{ id: 4, title: 'Sample request', description: 'Details', created_at: '2026-01-01T00:00:00Z' }],
      page: 1, count: 24, can_review: true,
    } });
    const wrapper = mount(Page, { attachTo: document.body });
    await flushPromises();
    expect(wrapper.get('.total-badge').text()).toBe('共 24 条');
    expect(wrapper.get('.desk-workspace').element.firstElementChild).toBe(wrapper.get('.requirement-list').element);
    expect(wrapper.get('article h3').text()).toBe('Sample request');
    expect(wrapper.find('.evaluation-toggle').exists()).toBe(false);
    expect(wrapper.find('.priority-badge').exists()).toBe(false);
    await wrapper.get('.desk-banner a').trigger('click');
    expect(document.activeElement).toBe(wrapper.get('#new-requirement input[required]').element);
    wrapper.unmount();
  });

  it('edits the dispatcher, priority and evaluation without changing content or status', async () => {
    const row = { id: 7, title: 'Example', description: 'Details', created_at: '2026-01-01T00:00:00Z',
      status: 'completed', available_statuses: ['in_progress'] };
    api.requestApi.mockImplementation(async config => {
      if (config.params?.dispatcher_q) {
        return { success: true, data: { results: [{ id: 9, full_name: '派发员', username: 'dispatcher' }] } };
      }
      if (config.method === 'patch') {
        Object.assign(row, config.data);
        row.dispatcher__full_name = '派发员';
        return { success: true };
      }
      return { success: true, data: { results: [{ ...row }], page: 1, count: 1, can_review: true, task_dispatch_available: true } };
    });
    const wrapper = mount(Page);
    await flushPromises();
    expect(wrapper.get('.progress-actions button').text()).toBe('重新打开');
    await wrapper.get('.evaluation-toggle').trigger('click');
    await wrapper.get('.evaluation-form select').setValue('high');
    await wrapper.get('.dispatcher-search input').setValue('派发');
    await wrapper.get('.dispatcher-search button').trigger('click');
    await flushPromises();
    await wrapper.get('[name=dispatcher]').setValue('9');
    await wrapper.get('[name=priority]').setValue('urgent');
    await wrapper.get('[name=problem_solved]').setValue('减少重复录入');
    await wrapper.get('.evaluation-form input[type=number]').setValue('15');
    await wrapper.get('.evaluation-form').trigger('submit');
    await flushPromises();
    expect(api.requestApi).toHaveBeenCalledWith({ method: 'patch',
      url: '/api/internal/influencers/requirements/7/progress/',
      data: { dispatcher_id: 9, priority: 'urgent',
        rating: 'high', problem_solved: '减少重复录入', estimated_minutes_saved: 15 } });
    expect(wrapper.get('.rating-badge').text()).toContain('高');
    expect(wrapper.get('article').text()).toContain('15 分钟');
    expect(wrapper.get('article').text()).toContain('派发员');
    expect(wrapper.get('article').text()).toContain('紧急');
    expect(wrapper.get('.progress-badge').text()).toBe('已完成');
    expect(wrapper.get('.card-details').text()).toContain('Details');
    wrapper.unmount();
  });

  it('renders progress and records the acceptance through the reviewer action', async () => {
    const row = { id: 5, title: 'Example', description: 'Details', created_at: '2026-01-01T00:00:00Z',
      author__full_name: '发布者甲', status: 'pending', available_statuses: ['accepted'] };
    api.requestApi.mockImplementation(async config => {
      if (config.method === 'patch') {
        Object.assign(row, { status: 'accepted', accepted_by__full_name: '接收者乙',
          accepted_at: '2026-01-01T01:00:00Z', available_statuses: ['in_progress', 'completed'] });
        return { success: true };
      }
      return { success: true, data: { results: [{ ...row }], page: 1, count: 1, can_review: true, task_dispatch_available: true } };
    });
    const wrapper = mount(Page);
    await flushPromises();
    expect(wrapper.get('article').text()).toContain('发布者甲');
    expect(wrapper.get('article').text()).toContain('未接收');
    await wrapper.get('.progress-actions button').trigger('click');
    await flushPromises();
    expect(api.requestApi).toHaveBeenCalledWith({ method: 'patch',
      url: '/api/internal/influencers/requirements/5/progress/', data: { status: 'accepted' } });
    expect(wrapper.get('.progress-badge').text()).toBe('已接收');
    expect(wrapper.get('article').text()).toContain('接收者乙');
    expect(wrapper.get('.progress-actions').text()).toContain('标记完成');
    wrapper.unmount();
  });

  it('previews, submits multipart images, and loads saved images through authenticated API', async () => {
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, writable: true, value: vi.fn(() => 'blob:fixture') });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: vi.fn() });
    api.requestApi.mockImplementation(async config => config.method === 'post'
      ? { success: true, data: { id: 1 } }
      : { success: true, data: { results: [{ id: 1, title: 'Saved', description: 'Details', created_at: '2026-01-01T00:00:00Z', image_ids: [4] }], count: 1, page: 1, can_review: false } });
    api.fetchApiFile.mockResolvedValue({ success: true, blob: new Blob(['fixture']) });
    const wrapper = mount(Page);
    await flushPromises();
    await wrapper.get('input[maxlength="120"]').setValue('Title');
    await wrapper.get('textarea').setValue('Description');
    const file = new File(['fixture'], 'screenshot.png', { type: 'image/png' });
    const input = wrapper.get('input[type="file"]');
    Object.defineProperty(input.element, 'files', { value: [file] });
    await input.trigger('change');
    expect(wrapper.findAll('figure img')).toHaveLength(1);
    await wrapper.get('form').trigger('submit');
    await flushPromises();
    const sent = api.requestApi.mock.calls.find(([config]) => config.method === 'post')[0];
    expect(sent.data).toBeInstanceOf(FormData);
    expect(sent.data.get('images').name).toBe('screenshot.png');
    expect(wrapper.findAll('figure')).toHaveLength(0);
    await wrapper.get('article button').trigger('click');
    await flushPromises();
    expect(api.fetchApiFile).toHaveBeenCalledWith('/api/internal/influencers/requirements/1/images/4/?variant=preview', {
      timeout: 12000, signal: expect.any(AbortSignal),
    });
    expect(wrapper.findAll('article img')).toHaveLength(1);
    const dialog = wrapper.get('dialog').element;
    Object.defineProperty(dialog, 'showModal', { value: vi.fn() });
    await wrapper.get('button[aria-label="查看原图"]').trigger('click');
    await flushPromises();
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(api.fetchApiFile).toHaveBeenLastCalledWith('/api/internal/influencers/requirements/1/images/4/', {
      timeout: 15000, signal: expect.any(AbortSignal),
    });
    wrapper.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalled();
  });

  it('loads attachments concurrently and retries only the missing image', async () => {
    api.fetchApiFile.mockReset();
    const page = { success: true, data: {
      results: [{ id: 1, title: 'Saved', description: 'Details', created_at: '2026-01-01T00:00:00Z', image_ids: [4, 5] }],
      count: 1, page: 1,
    } };
    api.requestApi.mockResolvedValue(page);
    const finish = {};
    api.fetchApiFile.mockImplementation(url => new Promise(resolve => { finish[url.split('/').at(-2)] = resolve; }));
    URL.createObjectURL.mockImplementationOnce(() => 'blob:fast').mockImplementationOnce(() => 'blob:retry');
    const wrapper = mount(Page);
    await flushPromises();
    await wrapper.get('article button').trigger('click');
    expect(api.fetchApiFile).toHaveBeenCalledTimes(2);
    finish[5]({ success: true, blob: new Blob(['fast']) });
    await flushPromises();
    expect(wrapper.get('article img').attributes('src')).toBe('blob:fast');
    expect(wrapper.get('article button').element.disabled).toBe(true);
    finish[4]({ success: false });
    await flushPromises();
    expect(wrapper.get('article img').attributes('src')).toBe('blob:fast');
    expect(wrapper.get('article button').text()).toBe('重试未加载图片');
    await wrapper.get('article button').trigger('click');
    expect(api.fetchApiFile).toHaveBeenCalledTimes(3);
    expect(api.fetchApiFile.mock.lastCall[0]).toContain('/images/4/');
    finish[4]({ success: true, blob: new Blob(['retry']) });
    await flushPromises();
    expect(wrapper.findAll('article img').map(img => img.attributes('src'))).toEqual(['blob:retry', 'blob:fast']);
    wrapper.unmount();
  });
});
