import { expect, it } from 'vitest';
import { csv, filterRows, cell } from './outreachCrm';

const rows = [
  {source:'a',store:1,success:0,fields:{发送成功次数:'0',是否运行完成:'否',商品ID:'1730934384725494271',商品类目:['家电'],建联话术:'=BAD()'}},
  {source:'b',store:1,success:null,fields:{发送成功次数:null,创建时间:1798595491000}},
  {source:null,store:2,success:null,fields:{建联话术:'桌布'}},
];
const query = {keyword:'',min:'',max:'',status:'all'};
it('filters unknown, zero and local plans separately', () => {
  expect(filterRows(rows,{...query,measure:'发送成功次数',max:'0'})).toEqual([rows[0]]);
  expect(filterRows(rows,{...query,status:'missing'})).toEqual([rows[1]]);
  expect(filterRows(rows,{...query,status:'local',keyword:'桌布'})).toEqual([rows[2]]);
  expect(filterRows(rows,{...query,category:'家电',shop:1})).toEqual([rows[0]]);
});
it('exports complete IDs, quotes formulas and preserves blanks', () => {
  const result = csv(rows,['商品ID','建联话术']);
  expect(result).toContain('1730934384725494271');
  expect(result).toContain("'=BAD()");
  expect(cell(rows[1],'发送成功次数')).toBe('');
  expect(cell(rows[1],'创建时间')).toContain('09:51');
});
