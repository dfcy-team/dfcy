import { describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import {
  creatorAvatarUrl, creatorMetricCount, creatorCategoryIds, creatorGmv, creatorMetricTime,
  safeCreatorAvatar,
} from '../src/views/influencers/creatorApiPresentation';

const api = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock('../src/api/request', () => ({ requestApi: api.request, requestWithMockFallback: api.request }));
vi.mock('../src/stores/auth', () => ({ useAuthStore: () => ({ hasPermission: () => true }) }));
import Library from '../src/views/influencers/InfluencerResourceLibrary.vue';

const image = 'https://p16.tiktokcdn.com/avatar.png';
const at = '2026-12-12T02:00:00Z';
const snapshot = {
  store_id: 1, external_influencer_id: '123456789', username: 'creator.one', nickname: 'Creator',
  identity_status: 'matched', selection_region: 'PH', fetched_at: at, follower_count: 25,
  avatar_url: image, category_ids: ['123', '456'], avg_ec_video_view_count: 100, avg_ec_live_uv: 0,
  gmv: { amount: '10.20', currency: 'PHP' }, metric_observed_at: { avatar_url: at, gmv: at },
};
const row = {
  id: 7, platform: 'TikTok', nickname_id: 'creator.one', account_nickname: 'Creator', status: 'active',
  profile: { external_influencer_id: '123456789', historical_performance: {
    tiktok_creator_api_snapshots: { 1: { ...snapshot, snapshot_id: 3, metrics: { avatar_url: image } } },
  } },
};

describe('verified TikTok API metric display', () => {
  it('selects only a matching, trusted avatar from the newest observation', () => {
    expect(creatorAvatarUrl(row)).toBe(image);
    expect(creatorAvatarUrl({ ...row, nickname_id: 'different' })).toBe('');
    expect(creatorAvatarUrl({ ...row, nickname_id: '' })).toBe('');
    expect(creatorAvatarUrl({ ...row, platform: 'Shopee' })).toBe('');
    expect(safeCreatorAvatar('https://tiktokcdn.com.evil.test/anything')).toBe('');
    expect(safeCreatorAvatar('http://p16.tiktokcdn.com/a.png')).toBe('');
  });

  it('distinguishes missing, zero, and precise money without converting currencies', () => {
    expect(creatorMetricCount(null)).toBe('未返回');
    expect(creatorMetricCount(0)).toBe('0');
    expect(creatorCategoryIds(undefined)).toBe('未返回');
    expect(creatorCategoryIds([])).toBe('无类目');
    expect(creatorGmv(snapshot.gmv)).toBe('10.20 PHP');
    expect(creatorGmv(null)).toBe('未返回');
    expect(creatorMetricTime(snapshot, 'gmv')).toContain('10:00');
    expect(creatorMetricTime(snapshot, 'category_ids')).toBe('');
  });

  it('renders list avatar and detail metrics using existing API responses only', async () => {
    api.request.mockImplementation(({ url }) => Promise.resolve({ success: true, data:
      url.endsWith('/tiktok-creator/') ? { snapshots: [snapshot], stores: [] }
        : url.endsWith('/influencers/') ? { count: 1, results: [row] }
          : url.endsWith('/influencers/7/') ? row : { results: [] } }));
    const slot = { template: '<div><slot /></div>' };
    const stubs = {
      'el-card': slot, 'el-drawer': slot, 'el-dialog': true,
      'el-table': slot, 'el-table-column': { props: ['label'], setup(_props, { slots }) {
        return () => slots.default?.({ row });
      } },
      'el-descriptions': slot, 'el-descriptions-item': { props: ['label'], template: '<div>{{ label }}<slot /></div>' },
      'el-button': { template: '<button><slot /></button>' },
      'el-tag': slot, 'el-input': true, 'el-select': true, 'el-option': true, 'el-checkbox': true,
      'el-pagination': true, 'el-alert': true, 'el-timeline': true,
    };
    const wrapper = mount(Library, { global: { stubs } });
    await flushPromises();
    expect(wrapper.find('img[src="' + image + '"]').exists()).toBe(true);
    await wrapper.vm.openDetail(row);
    await flushPromises();
    expect(wrapper.text()).toContain('平均电商视频播放量100');
    expect(wrapper.text()).toContain('平均电商直播独立观众数0');
    expect(wrapper.text()).toContain('10.20 PHP');
    expect(wrapper.text()).toContain('123、456');
    expect(wrapper.findAll('img[src="' + image + '"]')).toHaveLength(2);
    expect(api.request.mock.calls.filter(([config]) => config.url.endsWith('/tiktok-creator/'))).toHaveLength(1);
    wrapper.unmount();
  });
});
