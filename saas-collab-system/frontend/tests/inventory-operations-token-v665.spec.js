import fs from 'node:fs';
import vm from 'node:vm';
import { it, expect } from 'vitest';

it('pins list/summary batches, ignores old replies and invalidates on actor changes', async () => {
  const source = fs.readFileSync('src/components/inventory/CountryInventoryDecisions.vue', 'utf8');
  const start = source.indexOf('const operationsPublicTokens=new Map(),');
  expect(start).toBeGreaterThan(0);
  const code = source.slice(start, source.indexOf('</script>', start));
  const calls = [];
  const auth = {currentUser: {id: 1, authorization_version: 1}, authorizationStale: false};
  const context = {Map, JSON, auth, sessionStorage: {getItem: () => ''},
    api: {fetchCountryInventoryDecisions: params => new Promise(resolve => calls.push({params, resolve}))}};
  vm.createContext(context); vm.runInContext(code, context);
  const params = {country_id: 1, mapped_only: true, target_days: 60, window_days: 30};
  const reply = token => ({success: true, data: {inventory_source: {inventory_token: token}}});
  let request = context.operationsPublicRequest(params);
  calls.shift().resolve(reply('T1')); await request;
  const old = context.operationsPublicRequest({...params, offset: 20});
  expect(calls[0].params.inventory_token).toBe('T1');
  vm.runInContext('operationsResetTokens()', context);
  request = context.operationsPublicRequest(params);
  expect(calls[1].params.inventory_token).toBeUndefined();
  calls[1].resolve(reply('T2')); await request;
  calls[0].resolve(reply('T1')); await old; calls.splice(0);
  request = context.operationsPublicRequest({...params, read_projection: 'summary'});
  expect(calls[0].params.inventory_token).toBe('T2');
  calls.shift().resolve(reply('T2')); await request;
  auth.currentUser.id = 2;
  request = context.operationsPublicRequest(params);
  expect(calls[0].params.inventory_token).toBeUndefined();
  calls.shift().resolve(reply('T3')); await request;
  auth.currentUser.authorization_version = 2;
  request = context.operationsPublicRequest(params);
  expect(calls[0].params.inventory_token).toBeUndefined();
  calls.shift().resolve(reply('T4')); await request;
  expect(source).toContain("if (props.mode === 'operations') operationsResetTokens()");
});
