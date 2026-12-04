import assert from 'node:assert/strict';
import { test } from 'vitest';

import { creatorMarketCode, creatorMarketLabel } from '../src/views/influencers/creatorMarket.js';

test('renders one label for country codes and legacy single-country aliases', () => {
  assert.equal(creatorMarketLabel(' ph '), '菲律宾');
  assert.equal(creatorMarketCode('马来西亚'), 'MY');
  assert.equal(creatorMarketCode('United States'), 'US');
});

test('never guesses a market for a legacy multi-market record', () => {
  assert.equal(creatorMarketCode('马来西亚、菲律宾'), '');
  assert.equal(creatorMarketLabel('马来西亚、菲律宾'), '待核验');
  assert.equal(creatorMarketLabel('MY/PH'), '待核验');
  assert.equal(creatorMarketLabel(''), '—');
});
