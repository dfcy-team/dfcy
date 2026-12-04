// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { requestApi } from '../src/api/request';
import InfluencerRequirements from '../src/views/influencers/InfluencerRequirements.vue';
import { compressRequirementImage, IMAGE_INPUT_LIMIT, IMAGE_UPLOAD_LIMIT } from '../src/views/influencers/requirementImageCompression';

vi.mock('../src/views/influencers/requirementImageCompression', async importOriginal => ({
  ...await importOriginal(),
  compressRequirementImage: vi.fn(),
}));

vi.mock('../src/api/request', () => ({
  requestApi: vi.fn(),
  fetchApiFile: vi.fn(),
}));

let wrapper;

function paste(selector, data) {
  const event = new Event('paste', { bubbles: true, cancelable: true });
  Object.defineProperty(event, 'clipboardData', { value: data });
  wrapper.get(selector).element.dispatchEvent(event);
  return event;
}

describe('requirement feedback image paste', () => {
  beforeEach(async () => {
    let next = 0;
    vi.stubGlobal('URL', {
      createObjectURL: vi.fn(() => `blob:fixture-${++next}`),
      revokeObjectURL: vi.fn(),
    });
    requestApi.mockReset();
    compressRequirementImage.mockReset();
    requestApi.mockResolvedValue({ success: true, data: { results: [], count: 0, page: 1 } });
    wrapper = mount(InfluencerRequirements);
    await flushPromises();
  });

  afterEach(() => {
    wrapper.unmount();
    vi.unstubAllGlobals();
  });

  it('previews a pasted screenshot and submits it through the existing attachment field', async () => {
    const image = new File(['screenshot'], 'clipboard.png', { type: 'image/png' });
    expect(paste('.paste-images', { files: [image] }).defaultPrevented).toBe(true);
    await wrapper.vm.$nextTick();
    expect(wrapper.findAll('figure img')).toHaveLength(1);
    await wrapper.get('input[required]').setValue('Example title');
    await wrapper.get('textarea').setValue('Example description');
    await wrapper.get('form').trigger('submit');
    await flushPromises();
    const submit = requestApi.mock.calls.find(([request]) => request.method === 'post')[0];
    expect(submit.data.getAll('images')).toEqual([image]);
  });

  it('preserves plain text paste and enforces the shared type, size and count limits', async () => {
    expect(paste('textarea', { files: [], items: [{ kind: 'string', type: 'text/plain' }] }).defaultPrevented).toBe(false);
    const input = wrapper.get('input[type=file]');
    const image = new File(['screenshot'], 'one.png', { type: 'image/png' });
    Object.defineProperty(input.element, 'files', { value: [image] });
    await input.trigger('change');
    const gif = new File(['gif'], 'a.gif', { type: 'image/gif' });
    paste('textarea', { files: [gif] });
    await wrapper.vm.$nextTick();
    expect(wrapper.findAll('figure img')).toHaveLength(1);
    expect(wrapper.get('[role=alert]').text()).toContain('JPG');
    const large = new File([new Uint8Array(IMAGE_INPUT_LIMIT + 1)], 'large.png', { type: 'image/png' });
    paste('.paste-images', { files: [large] });
    await wrapper.vm.$nextTick();
    expect(wrapper.findAll('figure img')).toHaveLength(1);
    expect(wrapper.get('[role=alert]').text()).toContain('10 MB');
    expect(compressRequirementImage).not.toHaveBeenCalled();
    const item = { kind: 'file', type: 'image/png', getAsFile: () => image };
    paste('.paste-images', { items: [item, item] });
    await wrapper.vm.$nextTick();
    expect(wrapper.findAll('figure img')).toHaveLength(3);
    paste('.paste-images', { files: [image] });
    await wrapper.vm.$nextTick();
    expect(wrapper.findAll('figure img')).toHaveLength(3);
    expect(wrapper.get('[role=alert]').text()).toContain('3 张');
  });

  it('waits for compression and submits the resulting image', async () => {
    let finishCompression;
    compressRequirementImage.mockImplementation(() => new Promise(resolve => { finishCompression = resolve; }));
    await wrapper.get('input[required]').setValue('Example');
    await wrapper.get('textarea').setValue('Details');
    const large = new File([new Uint8Array(10 * 1024 * 1024)], 'large.png', { type: 'image/png' });
    paste('.paste-images', { files: [large] });
    await wrapper.vm.$nextTick();
    expect(compressRequirementImage).toHaveBeenCalledWith(large);
    expect(wrapper.get('button[type=submit]').element.disabled).toBe(true);
    await wrapper.get('form').trigger('submit');
    expect(requestApi.mock.calls.some(([request]) => request.method === 'post')).toBe(false);
    const compressed = new File(['compressed'], 'large.jpg', { type: 'image/jpeg' });
    finishCompression(compressed);
    await flushPromises();
    expect(wrapper.get('button[type=submit]').element.disabled).toBe(false);
    await wrapper.get('form').trigger('submit');
    await flushPromises();
    expect(requestApi.mock.calls.find(([request]) => request.method === 'post')[0].data.getAll('images')).toEqual([compressed]);
  });

  it('blocks submission after failed compression until the user discards the batch', async () => {
    compressRequirementImage.mockRejectedValue(new Error('decode'));
    await wrapper.get('input[required]').setValue('Example');
    await wrapper.get('textarea').setValue('Details');
    const large = new File([new Uint8Array(IMAGE_UPLOAD_LIMIT + 1)], 'large.png', { type: 'image/png' });
    paste('.paste-images', { files: [large] });
    await flushPromises();
    expect(wrapper.get('[role=alert]').text()).toContain('2 MB');
    expect(wrapper.get('button[type=submit]').element.disabled).toBe(true);
    await wrapper.get('form').trigger('submit');
    expect(requestApi.mock.calls.some(([request]) => request.method === 'post')).toBe(false);
    await wrapper.get('.attachment-dismiss').trigger('click');
    expect(wrapper.get('button[type=submit]').element.disabled).toBe(false);
  });

  it('retries JPEG encoding when the first result exceeds the upload limit', async () => {
    const { compressRequirementImage: compress } = await vi.importActual('../src/views/influencers/requirementImageCompression');
    vi.stubGlobal('Image', class {
      naturalWidth = 4000;
      naturalHeight = 2000;
      set src(_value) { this.onload(); }
    });
    const context = { fillRect: vi.fn(), drawImage: vi.fn() };
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context);
    const toBlob = vi.spyOn(HTMLCanvasElement.prototype, 'toBlob')
      .mockImplementationOnce(callback => callback(new Blob([new Uint8Array(IMAGE_UPLOAD_LIMIT + 1)], { type: 'image/jpeg' })))
      .mockImplementationOnce(callback => callback(new Blob(['jpeg'], { type: 'image/jpeg' })));
    try {
      const result = await compress(new File(['original'], 'screenshot.png', { type: 'image/png' }));
      expect(context.drawImage).toHaveBeenCalledWith(expect.anything(), 0, 0, 2048, 1024);
      expect(toBlob).toHaveBeenCalledTimes(2);
      expect(result.name).toBe('screenshot.jpg');
      expect(result.size).toBeLessThanOrEqual(IMAGE_UPLOAD_LIMIT);
      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:fixture-1');
    } finally {
      getContext.mockRestore();
      toBlob.mockRestore();
    }
  });
});
