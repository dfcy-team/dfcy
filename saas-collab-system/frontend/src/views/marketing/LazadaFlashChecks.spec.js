// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, vi, it } from 'vitest';
import { flashRequest } from '../../api/lazadaFlash';
import LazadaFlashChecks from './LazadaFlashChecks.vue';

vi.mock('../../api/lazadaFlash', () => ({flashRequest: vi.fn()}));

it('coalesces check clicks and stops polling when leaving the store', async () => {
  vi.useFakeTimers();
  try {
    const row = {activity_id: '123', status: 'running'};
    flashRequest.mockResolvedValueOnce(row).mockResolvedValueOnce({rows: [row]});
    const w = mount(LazadaFlashChecks, {props: {storeId: 3}, shallow: true});
    await Promise.all([w.vm.enqueue('123'), w.vm.enqueue('123')]);
    await flushPromises();
    expect(flashRequest.mock.calls).toEqual([
      ['lazada/3/checks/', 'post', {activity_id: '123'}], ['lazada/3/checks/'],
    ]);
    expect(w.vm.pending('123')).toBe(true);
    w.unmount();
    await vi.advanceTimersByTimeAsync(6000);
    expect(flashRequest).toHaveBeenCalledTimes(2);
  } finally {
    vi.useRealTimers();
  }
});
