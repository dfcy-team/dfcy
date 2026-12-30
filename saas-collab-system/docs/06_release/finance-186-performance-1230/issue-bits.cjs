const assert=require('node:assert/strict'),fs=require('node:fs');
const src=fs.readFileSync(process.argv[2],'utf8');
const selected=Function(src.slice(src.indexOf('function selectedItemFacts'),src.indexOf('function sameSelectedFacts'))+src.slice(src.indexOf('function appendIssues('),src.indexOf('function fieldIssues('))+';return selectedItemFacts')();
const rows=Array.from({length:256},(_,i)=>({amount:0,kind:'order_fee'}));
rows[7].amount=null; rows[8].status='pending'; rows[31].fx_pending=true;
rows[32].cost_calculation={components:[{reasons:['missing']}]};rows[255].statistics_date_reason='check';
const ledger={*batches(){for(const i of [0,1,32768])yield [i,rows]}};
const it=selected(ledger,()=>true,f=>f,{});
for(const f of it){
 const pos=it.locate(f);
 assert.equal(it.issueRecord(pos)?.length===0,pos<32768*65536&&![7,8,31,32,255].includes(pos%65536));
}
assert.equal(Boolean(it.issueRecord(256)),false);
console.log('768 positions checked');
