// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import { requestApi } from '../src/api/request';
import InfluencerRequirements from '../src/views/influencers/InfluencerRequirements.vue';

vi.mock('../src/api/request', () => ({ requestApi: vi.fn(), fetchApiFile: vi.fn() }));

const row = {
  id: 1, title: 'Initial title', description: 'Initial details', created_at: '2026-11-20T06:50:00Z',
  can_edit: true, content_revision: 'a'.repeat(64), status: 'pending',
};
let wrapper;
function list(item) {
  return { success: true, data: { results: [item], count: 1, page: 1, task_dispatch_available: true } };
}
function editButton() {
  return wrapper.findAll('article button').find(button => button.text() === '修改');
}
afterEach(() => {
  wrapper?.unmount();
  requestApi.mockReset();
});

it('lets a non-reviewer with row edit permission save title and details only', async () => {
  requestApi.mockResolvedValueOnce(list(row))
    .mockResolvedValueOnce({ success: true })
    .mockResolvedValueOnce(list({ ...row, title: 'New title' }));
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  await editButton().trigger('click');
  const form = wrapper.get('form[aria-label="修改需求"]');
  await form.get('input').setValue('New title');
  await form.trigger('submit');
  await flushPromises();
  expect(requestApi).toHaveBeenNthCalledWith(2, {
    method: 'patch', url: '/api/internal/influencers/requirements/1/content/',
    data: { title: 'New title', description: 'Initial details', content_revision: row.content_revision },
  });
  expect(wrapper.get('article h3').text()).toBe('New title');
});

it('does not display editing when the API has no per-row edit grant', async () => {
  requestApi.mockResolvedValue(list({ ...row, can_edit: undefined, content_revision: undefined }));
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  expect(editButton()).toBeUndefined();
});

it('keeps a conflicting draft visible without allowing it to overwrite the latest revision', async () => {
  requestApi.mockResolvedValueOnce(list(row))
    .mockResolvedValueOnce({ success: false, http_status: 409 })
    .mockResolvedValueOnce(list({ ...row, title: 'Changed elsewhere', content_revision: 'b'.repeat(64) }));
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  await editButton().trigger('click');
  const form = wrapper.get('form[aria-label="修改需求"]');
  await form.get('input').setValue('My draft');
  await form.trigger('submit');
  await flushPromises();
  expect(wrapper.get('article h3').text()).toBe('Changed elsewhere');
  expect(form.get('input').element.value).toBe('My draft');
  expect(form.get('button[type=submit]').element.disabled).toBe(true);
  expect(requestApi).toHaveBeenCalledTimes(3);
});
