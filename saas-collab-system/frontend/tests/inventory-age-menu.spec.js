import { describe, expect, it } from 'vitest';
import { canAccessPath, filterSidebarMenuItems, flattenMenuItems, findMenuLabel, menuItems } from '../src/router/menu';
const code='menu.sales_management.inventory_age_turnover.view';
describe('库龄与周转菜单授权',()=>{
 it('库龄菜单紧跟库存工作台',()=>{
  const paths=flattenMenuItems(menuItems).map(m=>m.path);
  expect(paths.indexOf('/inventory/age-turnover')).toBe(paths.indexOf('/inventory/workbench')+1);
 });
 it('仅菜单权限即可显示并进入，无需库存销售采购权限',()=>{
  const user={user_type:'internal',permissions:[],menu_permission_codes:[code],action_permission_codes:[]};
  expect(canAccessPath(user,'/inventory/age-turnover')).toBe(true);
  expect(flattenMenuItems(filterSidebarMenuItems(user)).some(m=>m.path==='/inventory/age-turnover')).toBe(true);
  expect(findMenuLabel('/inventory/age-turnover')).toBe('库龄与周转分析');
 });
 it('只有业务权限不能替代菜单权限',()=>{
  const user={user_type:'internal',permissions:['sales_management.view','sales_management.skus.view'],menu_permission_codes:[],action_permission_codes:['sales_management.view','sales_management.skus.view']};
  expect(canAccessPath(user,'/inventory/age-turnover')).toBe(false);
 });
});
