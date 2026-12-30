# 建联 CRM

入口：达人管理 / 建联任务 / 建联 CRM / 私信建联或邀请函。使用原建联查看、管理权限和当前租户店铺范围。
默认导入私信表；邀请函为单独来源，必须显式指定 --channel invite，不能与私信混用。飞书 0.07 对应界面 7%，有效期按天记录。
飞书来源行只读。复制会生成新的 SaaS 计划，不继承下发人、创建时间、父记录或发送状态。
个人视图只保留本机浏览器的显示和筛选设置。数据表不调用私信、邀请或定时发送服务。

## 导入

先按受控发布流程核实 0067_outreach_delivery 已生效，再应用 0068_outreach_crm。
在后端运行下列命令。先预检并核对各计数，通过后才加 --apply。

```sh
python manage.py import_outreach_crm --tenant 1 --from-feishu
python manage.py import_outreach_crm --tenant 1 --from-feishu --apply
```

使用租户已有飞书连接读取指定表格视图，不回写飞书。应用须具有该表读取权限。
若连接不可用，可从已授权的读取通道将完整 UTF-8 JSON 快照经标准输入传入：
`python manage.py import_outreach_crm --tenant 1 < snapshot.json`，确认后再加 --apply。
快照结构：table 为 tbldTJ6Oe5Q0BmEh，view 为 vewB3cWsie，total 为视图记录总数，
items 为各页原始 record_id 和 fields 的记录数组。不得提交快照、令牌或业务话术至仓库。

- created、updated、unchanged 分别为新增、更新、未变；重跑按租户和飞书记录 ID 识别。
- missing_store、unmatched_store、store_changed 需在来源核对，不推测店铺，不把无店铺行展示给业务用户。
- 总数不符、重复 ID 或分页中断应停止。原表删除不会自动删除系统历史。
- 验收：同一快照再次预检应无新增和更新；按店铺抽查商品 ID、话术、下发人、成功次数的空值与 0。
- 回退：停用导入，恢复原前后端入口，保留兼容表；不自动删除计划、修改原表或重发。
