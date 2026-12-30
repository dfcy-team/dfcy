const fs = require('node:fs');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
const api = {};
new Function('require', 'module', source + '\nmodule.exports={spillSkuMembers,NativeItem};')(
  id => id.startsWith('node:') ? require(id) : {}, api);
const {spillSkuMembers, NativeItem} = api.exports;
const facts = {locate: x => x, needsAlternate: i => i !== 0};
const spool = spillSkuMembers(facts);
const offsets = [];
for (const [i, kind] of ['sales','advertising','adjustment'].entries()) {
  spool.append(offsets, new NativeItem(i, {id:i}, [120,-15,6][i], null), [kind,i===2?'pending':'ok']);
}
const members = spool.members(offsets);
assert.deepEqual([...members.alternatePositions()], [1,2]);
assert.equal(members[0].amount,120);
assert.equal([...members].reduce((n,m)=>n+m.amount,0),111);
assert.equal(members.at(1).fact.kind,'advertising');
assert.equal(members.at(2).fact.status,'pending');
const original = Buffer.allocUnsafe;
try {
  Buffer.allocUnsafe = () => { throw Error('allocation before validation'); };
  for (const pair of [[0,0x80000000],[0,0xffffffff],[0xffffffff,1],[0,0x7fffffff],[]]) {
    assert.throws(()=>spool.members(pair).at(0), /Invalid SKU group range/);
  }
} finally { Buffer.allocUnsafe = original; }
console.log('mixed members, projections, flagged lengths, invalid ranges OK');
