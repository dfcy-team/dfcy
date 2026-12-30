const fs=require('node:fs'),assert=require('node:assert/strict');
const s=fs.readFileSync(process.argv[2],'utf8');
const adapt=Function(s.slice(s.indexOf('function warehouseProfitRules('),s.indexOf('async function readDocument('))+';return warehouseProfitRules')();
const text="const out=[];for(const [key,date] of first){if(latestCosts.has(key))continue;const sale=input.find(f=>identity(f)===key&&f.kind==='sales');out.push([key,date,sale?.id,sale?.amount])}return out;";
const revised=adapt(text);
assert(revised.includes('missingSales'));
const id=f=>[f.tenant,f.store,f.order].join('|');
function run(body,input,first,known){return Function('identity','input','first','latestCosts',body)(id,input,first,known)}
for(let i=0;i<16;i++){
 const rows=[null,0,-1,8].flatMap((amount,n)=>[1,2].flatMap(tenant=>[1,2].map(store=>({tenant,store,order:1,amount,id:n,kind:'sales'}))));
 const first=new Map(rows.map(f=>[id(f),'2026-11-13']));first.set('1|1|2','2026-11-01');
 const known=new Set([...first.keys()].filter((_,j)=>i&(1<<j)));
 rows.unshift({...rows[0],id:99,kind:'refund'});
 assert.deepEqual(run(text,rows,first,known),run(revised,rows,first,known));
}
console.log('16 cases passed');
