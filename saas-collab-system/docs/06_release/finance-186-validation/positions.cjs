const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[2],'utf8');
const api={};
new Function('require','module',source+'\nmodule.exports={series,writeSeries};')(require,api);
const root=fs.mkdtempSync(path.join(require('node:os').tmpdir(),'finance-fd-test-'));
const data=Array.from({length:512},(_,i)=>({i,amount:BigInt(i-200)}));
const chunks=api.exports.writeSeries(root,data);
const readers=Array.from({length:6},()=>api.exports.series(root,chunks));
const fds=()=>fs.readdirSync('/proc/self/fd').flatMap(fd=>{
 try{return fs.readlinkSync('/proc/self/fd/'+fd).includes('finance-positions-')?[fs.fstatSync(+fd).blocks*512]:[];}
 catch(e){if(e.code!=='ENOENT')throw e;return [];}
});
try{
 let peak=0;
 for(let round=0;round<3;round++){
  for(const r of readers)for(const i of [0,255,256,511])assert.deepEqual(r.readPosition(i>>8,i%256),data[i]);
  if(process.platform==='linux'){
   const files=fds();assert.equal(files.length,6);
   peak=Math.max(peak,files.reduce((a,b)=>a+b,0));
  }
  for(const r of readers){r.close();r.close();}
  for(const r of readers)assert.throws(()=>r.readPosition(0,999),/Invalid ledger position/);
  if(process.platform==='linux')assert.equal(fds().length,0);
 }
 console.log('position readers closed, peak allocated bytes',peak);
}finally{for(const r of readers)r.close?.();for(const c of chunks)fs.unlinkSync(path.join(root,c.hash+'.gz'));fs.rmdirSync(root);}
