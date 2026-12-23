const {itemMembers}=require(process.argv[2]),assert=require('node:assert/strict');
const f={store_id:1,external_order_id:'order',platform:'tiktok',country:'PH',store_code:'test',currency:'PHP',kind:'shop_adjustment',date:'2026-11-03',month:'2026-11',amount:'-1.239721',source_proof:{posting_id:1},hierarchy_allocation:{method:'period_order_sales_share'}};
const l={platform_product_id:'p1',quantity:1,internal_sku_id:12,seller_sku:'A',currency:'PHP'};
function test(fact,lines,yes){
 let s={c:{HTML2_SKU_ORDER_SALES:{orders:{'1|order':lines}}},counted:()=>true};
 const r=itemMembers(s,[fact]);assert.equal(r.length,1);assert.equal(r[0].amounts[fact.kind],-1239721n);assert.equal(!!r[0].product_link_id,yes);
}
test(f,[l],true);test({...f,kind:'sales'},[l],true);
test(f,[],false);test({...f,source_proof:{}},[l],false);test({...f,platform:'shopee'},[l],false);
test(f,[{...l,currency:'MYR'}],false);test(f,[l,{...l,internal_sku_id:13}],false);
test({...f,hierarchy_allocation:null},[l],false);console.log('8 checks passed');
