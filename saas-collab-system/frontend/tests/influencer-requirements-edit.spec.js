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

it('hands the requirement context to page selection and opens its linked event after refresh', async () => {
  const start = vi.fn();
  const open = vi.fn();
  window.addEventListener('start-requirement-tracking', start);
  window.addEventListener('open-event-tracking', open);
  try {
    requestApi.mockResolvedValueOnce(list({ ...row, can_start_tracking: true, tracking_default_assignee_id: 7 }))
      .mockResolvedValueOnce(list({ ...row, tracking: { id: 22, status: 'confirming', assignee_name: 'Reviewer' } }));
    wrapper = mount(InfluencerRequirements);
    await flushPromises();
    await wrapper.findAll('article button').find(button => button.text() === '发起事件跟踪').trigger('click');
    expect(start.mock.calls[0][0].detail).toEqual({ id: 1, title: row.title, assigneeId: 7 });
    window.dispatchEvent(new Event('issue-tracking-updated'));
    await flushPromises();
    expect(wrapper.get('article').text()).toContain('待确认');
    await wrapper.findAll('article button').find(button => button.text() === '查看事件跟踪').trigger('click');
    expect(open.mock.calls[0][0].detail).toEqual({ issueId: 22 });
  } finally {
    window.removeEventListener('start-requirement-tracking', start);
    window.removeEventListener('open-event-tracking', open);
  }
});

it('creates feedback before requesting the shared tracking flow', async () => {
  const initial = list(row);
  initial.data.tracking_ready = true;
  const followup = list({ ...row, id: 12, title: 'New request', can_start_tracking: true });
  requestApi.mockResolvedValueOnce(initial)
    .mockResolvedValueOnce({ success: true, data: { id: 12 } }).mockResolvedValueOnce(followup);
  wrapper = mount(InfluencerRequirements, { global: { stubs: { TrackingFloat: true } } });
  await flushPromises();
  const form = wrapper.get('#new-requirement');
  await form.get('input[maxlength="120"]').setValue('New request');
  await form.get('textarea[maxlength="3000"]').setValue('Problem details');
  const launch = vi.fn();
  window.addEventListener('start-requirement-tracking', launch);
  try {
    form.element.dispatchEvent(new SubmitEvent('submit', {
      bubbles: true, cancelable: true, submitter: form.get('button[value="track"]').element,
    }));
    await flushPromises();
    expect(requestApi.mock.calls[1][0].method).toBe('post');
    expect(launch.mock.calls[0][0].detail).toMatchObject({ id: 12, title: 'New request' });
  } finally {
    window.removeEventListener('start-requirement-tracking', launch);
  }
});

it('groups card actions and sends the selected completer when submitting a request', async () => {
  const initial = list({ ...row, available_statuses: ['accepted'], image_ids: [101] });
  Object.assign(initial.data, { can_review: true, assignee_available: true });
  requestApi.mockResolvedValueOnce(initial)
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
  await picker.get('input').setValue('reviewer');
  await picker.get('button').trigger('click');
  await flushPromises();
  expect(requestApi.mock.calls[1][0].params).toEqual({ assignee_q: 'reviewer' });
  await picker.get('select').setValue('42');
  await form.trigger('submit');
  await flushPromises();
  expect(requestApi.mock.calls[2][0].data.get('assignee_id')).toBe('42');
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
