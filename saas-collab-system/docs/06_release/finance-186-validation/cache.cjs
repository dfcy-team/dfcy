const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'ledger-cache-'));
const api={}, source=fs.readFileSync(process.argv[2],'utf8');
let reads=0;
const instrumented={...fs,readFileSync(...args){reads++;return fs.readFileSync(...args);}};
new Function('require','module',source+'\nmodule.exports={series,writeSeries};')(
 name=>name==='node:fs'?instrumented:require(name),api);
const rows=Array.from({length:257},(_,i)=>({i,amount:BigInt(i)}));
const chunks=api.exports.writeSeries(root,rows);
const ledger=api.exports.series(root,chunks,undefined,true);
try{
 const first=ledger.readChunk(0);
 first[0].amount=42n;
 assert.deepEqual(ledger.readChunk(0)[0],rows[0]);
 assert.equal(reads,1);
 assert.deepEqual(ledger.readPosition(0,0),rows[0]);
 assert.equal(reads,1);
 ledger.close();
 assert.deepEqual(ledger.readChunk(0)[0],rows[0]);
 assert.equal(reads,2);
 const oversized=api.exports.series(root,[...chunks,{bytes:24*1024*1024}],undefined,true);
 oversized.readChunk(0);oversized.readChunk(0);
 assert.equal(reads,4);
 const file=path.join(root,chunks[0].hash+'.gz');
 const data=fs.readFileSync(file);
 data[0]^=1;
 fs.writeFileSync(file,data);
 fs.utimesSync(file,1,1);
 assert.throws(()=>ledger.readChunk(0),/checksum/);
 fs.unlinkSync(file);
 assert.throws(()=>ledger.readChunk(0),{code:'ENOENT'});
 console.log('immutable segment cache, budget, independent decoding, invalidation and close OK');
}finally{
 ledger.close();
 for(const chunk of chunks)fs.rmSync(path.join(root,chunk.hash+'.gz'),{force:true});
 fs.rmdirSync(root);
}

const dir=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'ledger-evidence-'));
const shared=require('node:crypto').randomBytes(32768);
const entries=Array.from({length:256},(_,i)=>({i,advertising_evidence:i===1?null:i===2?{other:true}:shared}));
const files=api.exports.writeSeries(dir,entries);
const positions=api.exports.series(dir,files);
const write=instrumented.writeSync;
let written=0;
instrumented.writeSync=(...args)=>{const n=write(...args);written+=n;return n;};
try{
 const row=positions.readPosition(0,0);
 assert.deepEqual(row,entries[0]);
 row.advertising_evidence[0]^=1;
 for(const i of [0,1,2,255])assert.deepEqual(positions.readPosition(0,i),entries[i]);
 assert.ok(written<128*1024,'shared evidence duplicated in position file');
 console.log('shared advertising evidence, distinct rows and independent reads OK');
}finally{
 positions.close();
 for(const chunk of files)fs.unlinkSync(path.join(dir,chunk.hash+'.gz'));
 fs.rmdirSync(dir);
}
