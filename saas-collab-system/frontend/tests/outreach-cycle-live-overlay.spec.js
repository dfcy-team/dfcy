import assert from 'node:assert/strict';
import { test } from 'vitest';
import { prepareOutreachCycleAsset, renderOutreachCyclePilot } from '../scripts/prepare-outreach-cycle-live-overlay.mjs';

const h = (tag, props, children) => ({ tag, props, children });

test('the pilot card renders only verified window data from the task detail API', () => {
  assert.equal(renderOutreachCyclePilot(h, { applications: 36 }), null);
  const card = renderOutreachCyclePilot(h, {
    source: 'application_create_time', applications: 36, approved: 8, invited: null,
    sample_approval_rate: '22.22%', observation_date: '2026-12-04',
  });
  const values = card.children[1].children.map((entry) => entry.children[1].children);
  assert.deepEqual(values, ['待核验', '36', '8', '—', '22.22%', '—']);
  assert.match(card.children[3].children, /缺少成功发送记录/);
});

test('an unfamiliar live build cannot be patched', () => {
  assert.throws(() => prepareOutreachCycleAsset(Buffer.from('not the live asset')), /reviewed baseline/);
});
