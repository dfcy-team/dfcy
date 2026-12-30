const assert=require("node:assert/strict"),path=require("node:path");
const [before,after]=process.argv.slice(2).map(p=>require(path.resolve(p)).fieldIssues);
const s={labels:{},rates:{read(g,k){return {partial:k==="other",amount:null}}}};
for(const link of [true,false]){
 let visits=0;
 const members={*[Symbol.iterator](){
  visits++;
  for(const [kind,status,amount] of [["sales","reference",null],["sales","posted",0],["fee","pending",null],["cost","posted",null]]){
   const fact={kind,status,amount,description:"missing "+kind};
   if(kind==="cost")fact.cost_calculation={components:[{reasons:Array.from({length:12},(_,i)=>"cost"+i)}]};
   yield {fact};
  }
 }};
 const g=link?{skus:[{members}]}:{members};
 const keys=["sales","fee","other","cost","unknown"];
 const expected=keys.map(k=>before(s,g,k,true));
 assert.equal(visits,5);
 visits=0;
 const cache=new Map();
 assert.deepEqual(keys.map(k=>after(s,g,k,true,cache)),expected);
 assert.equal(visits,1);
}
console.log("SKU/link fields identical; member passes 5 -> 1");
