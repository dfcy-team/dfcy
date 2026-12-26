# Lazada 闪购业务侧 v1.0 交接

本分支基于 d0d4442f，仅含闪购业务。未启用任何店铺，未连接真实执行端。迁移 0003 只新增业务表。默认旧路径继续工作。禁止把此分支单独切到生产。

## 入口与权限

页面位于平台活动 → Lazada → 店内闪购 → 执行计划、执行批次。接口前缀为 /api/internal/marketing/flash-sales/lazada/。下表权限共用 marketing.flash_sales 前缀，均须匹配租户和店铺数据范围。

| 路径 | 方法 | 权限 |
|---|---|---|
| plans/、plans/{id}/ | GET | view，整份计划的店铺均可见。通知名单另需 configure |
| plans/、plans/{id}/ | POST 新建、PATCH 修改 | view、configure，启用另需 execute |
| batches/ | POST | view、execute，整批验证 |
| batches/、batches/{id}/ | GET | view，按可见子集重算 |
| batches/{id}/cancel/ | POST | 原发起人、execute，整批检查 |
| store-tasks/{id}/differences/ | GET | view，每页 50 条 |

手动请求使用 UUID。允许传 plan_id 和 version、stores 列表，或 parent_batch_id 和 store_ids。三类互斥。单店按 stores 长度 1 处理。已选来源必须同时提交 start 和 snapshot，前端初检失败的店铺传 skip=true，不另选商品。批次创建返回 202 和 id。未确认的同一请求沿用原编号，禁止从旧路径再次投递。旧计划映射入口为 plans.map_legacy(tenant_id)，不会自动执行，首次映射默认停用。

## 进程内契约

业务侧 rpa_adapter.py 仅调用 apps.rpa.integration_v1 的 submit、get_progress、get_receipt、cancel。上下文来自批次的租户、发起人和服务端追踪号。回调为 authorize(context, business_id, phase) 和 apply_result(context, result)，均用关键字调用。业务主键指向店铺任务，不能传店铺号替代。以下为虚构样例。

```json
{
  "schema_version":1, "module":"lazada_flash", "action":"lazada_flash_preview",
  "business_type":"lazada_flash_store_task", "business_id":"101",
  "batch_id":"20", "display_no":"FL-20", "store_id":"1",
  "snapshot_version":1, "dedupe_key":"lazada_flash_preview:101:1",
  "not_before":"2030-01-01T02:00:00+00:00", "deadline":"2030-01-01T04:00:00+00:00",
  "snapshot":{
    "source":"123", "slot":{"start":"2030-01-01T12:00:00+08:00","action":"ready","activity_ids":[]},
    "rows":[{"item_id":"1","sku_id":"2","seller_sku":"example","promotion":"100.00","price":"95.00","available":8,"sku_quantity":5}]
  }
}
```

截止时间为目标场次开始时刻。超过 5 分钟重新只读比对，禁止自动替换快照。计划按 Asia/Manila 解释，定时去重键只使用租户、计划和 UTC 应执行时刻。任务完成后回执与字段差异同事务保存。历史业务结果不依赖设备日志权限。

## 首轮隔离验证记录

- Django check 无问题，makemigrations lazada_flash --check --dry-run 无漂移。内存 SQLite 依次执行 0002 → 0003 → 0003 → 0002 → 0003 后，12 项业务测试通过。此为隔离空库结构演练，生产回退须保留已有历史数据。
- 后端 pytest --nomigrations 运行 test_lazada_business、automation、preview、rules、execution、workspace、bindings、checks、devices 对应的 Lazada 套件，54 项通过，其中包含上述 12 项。前端 vitest run Lazada lazadaFlash 共 41 项通过。
- 模拟一次三店请求，三条子任务各准备两次，服务只收到三次 submit。模拟只读请求每店 6 次，依次读取三类占用、结束活动、来源详情、商品。未接入真实 Lazada。
- 独立的回执样例按店铺 1、2、3 分别核验 128、96、80 个 SKU。店铺 2 有 3 个价格差异，其中 1 个还有库存差异，共 4 行。三次 success 对应通过、存在差异、通过，合计核验 304、一致 301。重复回执返回同一编号，冲突拒绝。
- 前端模拟离线后重试同一次三店批次，编号保持一致。验证了同一时刻重复扫描、显式回退时未决任务阻断、跨租户回执拒绝、卖家变更与只读模式拒绝领取。

## v1.0 隔离联调记录（2026-12-24）

只读取 RPA 分支 feat/rpa-station-p1 的 0b7093d9。在临时目录中保留该版本的 bindings.py、RPA 服务和 Windows 程序，叠加闪购业务代码。使用独立 MySQL 8.0 数据目录、禁用网络监听的本地命名管道。未启动真实浏览器、对外通知或生产任务。测试结束已关闭临时实例。

| 验证 | 结果 |
|---|---|
| MySQL 联合套件 | 35 项通过，含 7 项跨模块、13 项 RPA 原测试和 15 项闪购业务测试。联合用例位于 backend/tests/test_lazada_joint_v1.py，缺少 RPA v1 服务的独立分支会跳过联合文件 |
| 闪购回归 | 后端 57 项通过（含上述 15 项），前端 12 个文件 43 项通过 |
| 权限 | Django check、check_permission_manifest --check 通过。只更新闪购接口清单和总哈希，不新增授权 |
| 迁移 | 内存 SQLite 实际应用 RPA 0007，再执行闪购 0002 → 0003 → 0002 → 0003，闪购表数为 2 → 7 → 2 → 7，RPA 始终 15 张。MySQL 测试使用模型建表，未演练生产迁移 |

联合测试保留真实 submit、get_progress、cancel、get_receipt、authorize、apply_result。平台读取、人员与店铺授权、队列投递和浏览器页面为测试替身。A、B 各领取一家店，C 无授权无法领取。A 完成后领取第三家。三次 success 对应两家通过、一家有差异，304 个已核验、301 个一致、3 个差异 SKU、4 条差异明细。

- 已复现并修正取消和快照变化被统一归为 FORBIDDEN 的问题。排队任务取消后不再领取，在途取消遇到结果未知保留待人工，禁止展示成已取消。排队快照变化通过服务确认取消后转已过期。
- 同一手动请求并发重发、两次同时准备、双端竞争同一店铺、双调度扫描同一应执行时刻均验证唯一性。回执写入中途异常时双方数据库事务一起回退。模拟 Windows 端丢失成功响应后只重传回执，不重复浏览器步骤。
- 业务详情提供按权限和数据范围过滤的 /rpa/tasks/{id} 链接。反向入口为 /marketing/campaigns?activity=lazada-flash&batch={batch_id}。RPA 页面添加反向按钮归 RPA 侧，本分支未改动。
- RPA 共享向量用于校验字段和计数。模拟商品采用促销价 200.00，预览价 190.00，每 SKU 5 件。业务快照校验卖家授权，执行端核对绑定卖家与页面。v1 的 authorize 参数不含设备的 seller_ref，无法在业务回调中直接比对设备绑定和业务卖家，真实接管前须做绑定对账。

## 接管边界

1. 业务分支不内置 RPA 公共服务。合并候选仍需复核共享权限清单、真实执行端身份、双机和站斧页面、真实队列、通知及授权范围。隔离测试不替代真实环境验收。
2. LAZADA_FLASH_PREVIEW_ROUTES 为 JSON 对象，键为租户数字 ID、冒号、店铺数字 ID。非空时才注册 apps.lazada_flash.tasks.scan 每分钟扫描。通知开关 LAZADA_FLASH_SUMMARY_ENABLED 默认关闭，不补发关闭期间完成的批次。失败通知可单独重试 send_summary。
3. 未配置使用 legacy。接管前显式设置 drain，核对旧任务、最后触发时间、卖家绑定和在途回执，联合验收后才可设置 v1。回退同样先 drain，冻结新触发并核对所有未决任务，再显式设置 legacy。不要直接移除路由键。
4. 限购不在 v1 快照字段内，非零限购会被拒绝。当前未配置任何接管、未上线。
