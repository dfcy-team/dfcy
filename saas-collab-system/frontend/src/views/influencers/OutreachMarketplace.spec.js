// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import ElementPlus from 'element-plus';
import OutreachMarketplace from './OutreachMarketplace.vue';
import { outreachMarketplace } from '../../api/influencers';

vi.mock('../../api/influencers', () => ({ outreachMarketplace: vi.fn() }));

it('keeps one selection across pages and saves a draft without sending', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const person = { uid: 'one', username: 'alice', ticket: 'signature', categories: ['1'] };
  const context = crypto.randomUUID();
  outreachMarketplace.mockImplementation(async (_, action) => ({
    success: true,
    data: {
      load: { revision: 0, context_token: context },
      categories: [{ id: '1', label: '家纺布艺' }],
      search: { items: [person], cursor: 'next', scanned: 20 },
      save: { revision: 1 },
    }[action],
  }));
  const wrapper = mount(OutreachMarketplace, {
    props: { task: { id: 8, external_product_id: '1738746262694823447', store_name: 'PH' } },
    attachTo: document.body,
    global: { plugins: [ElementPlus] },
  });
  async function click(name) {
    Array.from(document.querySelectorAll('button')).find(btn => btn.textContent.trim() === name).click();
    await flushPromises();
  }
  try {
    await click('筛选达人与建联');
    await click('查找达人');
    await click('选中本页');
    await click('下一页');
    await click('选中本页');
    expect(document.body.textContent).toContain('已选 1 / 500');
    await click('配置话术');
    const textarea = document.querySelector('textarea');
    textarea.value = 'Hello';
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
    await flushPromises();
    await click('保存草稿');
    expect(outreachMarketplace.mock.calls.map(call => call[1])).toEqual(['load', 'categories', 'search', 'search', 'save']);
    expect(outreachMarketplace.mock.lastCall[2].selected).toEqual(['signature']);
    expect(outreachMarketplace.mock.lastCall[2].context_token).toBe(context);
  } finally {
    wrapper.unmount();
    vi.unstubAllGlobals();
  }
});
