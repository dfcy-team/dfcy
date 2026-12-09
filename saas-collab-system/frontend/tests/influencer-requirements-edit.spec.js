// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import { requestApi, fetchApiFile } from '../src/api/request';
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
  fetchApiFile.mockReset();
  vi.unstubAllGlobals();
});

it('groups card actions and sends the selected completer when submitting a request', async () => {
  const initial = list({ ...row, available_statuses: ['accepted'], image_ids: [101] });
  Object.assign(initial.data, { can_review: true, assignee_available: true });
  requestApi.mockResolvedValueOnce(initial)
    .mockResolvedValueOnce({ success: true, data: { results: [{ id: 41, username: 'default-reviewer' }] } })
    .mockResolvedValueOnce({ success: true, data: { results: [{ id: 42, username: 'reviewer' }] } })
    .mockResolvedValueOnce({ success: true }).mockResolvedValueOnce(initial);
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  expect(wrapper.get('article .progress-actions').findAll('button').map(button => button.text()))
    .toEqual(['修改', '我来接收', '编辑任务安排和评估', '查看图片（1）']);
  const form = wrapper.get('#new-requirement');
  await form.get('input[maxlength="120"]').setValue('New title');
  await form.get('textarea[maxlength="3000"]').setValue('Details');
  const picker = form.get('.assignee-picker');
  expect(requestApi.mock.calls[1][0].params).toEqual({ assignee_q: '' });
  expect(picker.get('select').text()).toContain('default-reviewer');
  await picker.get('input').setValue('reviewer');
  await picker.get('button').trigger('click');
  await flushPromises();
  expect(requestApi.mock.calls[2][0].params).toEqual({ assignee_q: 'reviewer' });
  await picker.get('select').setValue('42');
  await form.trigger('submit');
  await flushPromises();
  expect(requestApi.mock.calls[3][0].data.get('assignee_id')).toBe('42');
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

it('hides legacy ratings and saves task arrangements without sending a rating', async () => {
  const page = list({ ...row, rating: 'high' });
  page.data.can_review = true;
  requestApi.mockResolvedValueOnce(page).mockResolvedValueOnce({ success: true }).mockResolvedValueOnce(page);
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  expect(wrapper.get('article').text()).not.toContain('评分');
  await wrapper.get('.evaluation-toggle').trigger('click');
  const form = wrapper.get('form[aria-label="编辑任务安排和评估"]');
  expect(form.find('[name="rating"]').exists()).toBe(false);
  await form.get('textarea[name="problem_solved"]').setValue('Keep task arrangements editable');
  await form.trigger('submit');
  await flushPromises();
  expect(requestApi).toHaveBeenNthCalledWith(2, expect.objectContaining({
    method: 'patch',
    url: '/api/internal/influencers/requirements/1/progress/',
    data: expect.objectContaining({ problem_solved: 'Keep task arrangements editable' }),
  }));
  expect(requestApi.mock.calls[1][0].data).not.toHaveProperty('rating');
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

it('saves reordered original images and replacements as one multipart edit', async () => {
  vi.stubGlobal('URL', { createObjectURL: vi.fn(() => 'blob:preview'), revokeObjectURL: vi.fn() });
  fetchApiFile.mockResolvedValue({ success: false });
  const initial = list({ ...row, image_ids: [101, 102, 103] });
  initial.data.image_edit_available = true;
  const refreshed = list({ ...row, image_ids: [102, 101, 104] });
  refreshed.data.image_edit_available = true;
  requestApi.mockResolvedValueOnce(initial).mockResolvedValueOnce({ success: true }).mockResolvedValueOnce(refreshed);
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  await editButton().trigger('click');
  const form = wrapper.get('form[aria-label="修改需求"]');
  await form.findAll('li')[1].findAll('button')[0].trigger('click');
  await form.findAll('li')[2].findAll('button')[2].trigger('click');
  const file = new File(['new'], 'new.png', { type: 'image/png' });
  const input = form.get('input[type=file]');
  Object.defineProperty(input.element, 'files', { value: [file] });
  await input.trigger('change');
  await flushPromises();
  await form.trigger('submit');
  await flushPromises();
  const config = requestApi.mock.calls.find(([request]) => request.method === 'patch')[0];
  expect(config.data.get('image_order')).toBe('[102,101,"new:0"]');
  expect(config.data.getAll('images')).toEqual([file]);
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:preview');
});

it('adds a document on edit without rewriting the existing picture order', async () => {
  const page = list({ ...row, image_ids: [101], documents: [{ id: 6, filename: 'old.pdf', size_bytes: 2048 }] });
  page.data.document_upload_available = true;
  requestApi.mockResolvedValueOnce(page).mockResolvedValueOnce({ success: true }).mockResolvedValueOnce(page);
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  expect(wrapper.get('.document-list').text()).toContain('old.pdf');
  await editButton().trigger('click');
  const form = wrapper.get('form[aria-label="修改需求"]');
  const doc = new File(['report'], 'new.pdf', { type: 'application/pdf' });
  const input = form.get('input[type=file]');
  Object.defineProperty(input.element, 'files', { value: [doc] });
  await input.trigger('change');
  await form.trigger('submit');
  await flushPromises();
  const config = requestApi.mock.calls.find(([request]) => request.method === 'patch')[0];
  expect(config.data.getAll('documents')).toEqual([doc]);
  expect(config.data.has('image_order')).toBe(false);
  expect(config.data.has('images')).toBe(false);
});

it('manages pictures from the card while keeping the open evaluation draft', async () => {
  vi.stubGlobal('URL', { createObjectURL: vi.fn(() => 'blob:preview'), revokeObjectURL: vi.fn() });
  fetchApiFile.mockResolvedValue({ success: false });
  const initial = list({ ...row, image_ids: [101, 102, 103] });
  const refreshed = list({ ...row, image_ids: [102, 101, 104] });
  for (const page of [initial, refreshed]) {
    Object.assign(page.data, { can_review: true, image_edit_available: true, document_upload_available: true });
  }
  requestApi.mockResolvedValueOnce(initial).mockResolvedValueOnce({ success: true }).mockResolvedValueOnce(refreshed);
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  await wrapper.get('.evaluation-toggle').trigger('click');
  const evaluation = wrapper.get('form[aria-label="编辑任务安排和评估"]');
  const reason = evaluation.get('textarea');
  await reason.setValue('Unsaved evaluation');
  await wrapper.get('section[aria-label="需求图片"] button').trigger('click');
  const form = wrapper.get('form[aria-label="编辑需求图片"]');
  expect(form.find('textarea').exists()).toBe(false);
  expect(form.findAll('input[type=file]')).toHaveLength(1);
  expect(evaluation.get('button[type=submit]').element.disabled).toBe(true);
  await form.findAll('li')[1].findAll('button')[0].trigger('click');
  await form.findAll('li')[2].findAll('button')[2].trigger('click');
  const file = new File(['new'], 'new.png', { type: 'image/png' });
  const input = form.get('input[type=file]');
  Object.defineProperty(input.element, 'files', { value: [file] });
  await input.trigger('change');
  await flushPromises();
  await form.trigger('submit');
  await flushPromises();
  const patches = requestApi.mock.calls.map(([request]) => request).filter(request => request.method === 'patch');
  expect(patches).toHaveLength(1);
  expect(patches[0].data.get('image_order')).toBe('[102,101,"new:0"]');
  expect(patches[0].data.getAll('images')).toEqual([file]);
  expect(patches[0].data.get('title')).toBe(row.title);
  expect(patches[0].data.get('description')).toBe(row.description);
  expect(patches[0].data.get('content_revision')).toBe(row.content_revision);
  expect(reason.element.value).toBe('Unsaved evaluation');
  expect(evaluation.get('button[type=submit]').element.disabled).toBe(false);
});

it('submits a document with a new requirement', async () => {
  const page = list(row);
  page.data.document_upload_available = true;
  requestApi.mockResolvedValueOnce(page).mockResolvedValueOnce({ success: true }).mockResolvedValueOnce(page);
  wrapper = mount(InfluencerRequirements);
  await flushPromises();
  const form = wrapper.get('#new-requirement');
  await form.get('input[required]').setValue('New request');
  await form.get('textarea').setValue('New details');
  const input = form.get('input[accept^=".pdf"]');
  const doc = new File(['report'], 'report.xlsx');
  Object.defineProperty(input.element, 'files', { value: [doc] });
  await input.trigger('change');
  await form.trigger('submit');
  await flushPromises();
  const config = requestApi.mock.calls.find(([request]) => request.method === 'post')[0];
  expect(config.data.getAll('documents')).toEqual([doc]);
});
