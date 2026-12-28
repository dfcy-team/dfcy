# Lazada 菲律宾站闪购单次执行

支持从 SaaS 页面下发，或由操作员从命令行直接执行。命令成功后活动会保持待开始状态，到点生效。禁止把正式执行命令用于试跑。

## 运行前

- 后端应用补丁和迁移，确认已配置菲律宾店铺授权、店铺时区、折扣百分比、库存和场次。正式执行要求 FLASH_SALES_LIVE_ENABLED 和 LAZADA_FLASH_LIVE_ENABLED 同时开启。预览环境保持后者关闭，不改动其他平台开关。
- 工作站安装 Python、requests 和 Playwright，准备已有的 zhanfu_healthcheck.py。先通过站斧登录对应店铺，卖家中心使用中文。确认店铺名称、SaaS 店铺编号和店铺代码一致。
- 操作员直接执行时，通过受控的进程环境注入 SAAS_ORIGIN 与 SAAS_OPERATOR_ACCESS_TOKEN。前者为 SaaS HTTPS 根地址，后者为具备该店铺查看和执行权限的内部操作员短期凭据。不要将凭据写入脚本、命令行或日志。只读 RPA 账号不能启动正式执行。
- 在平台活动的 Lazada 店内闪购中预览完整来源活动，核实可用数量。新建时选择已过期来源，编辑时也应指定含完整目标规格的来源。编辑会按来源重新选择规格，移除来源以外的规格。

## 站斧复制预览（不提交）

在店铺运行中点击「预览」，或在活动管理中选择已结束活动并点击「复制预览」。自动来源取已结束列表首屏中结束时间最晚的活动，若需指定其他商品清单，请按完整活动编号查询。先核对店铺、当地场次和 SKU 明细，再点「站斧复制核对（不提交）」。

使用下文的店铺绑定和执行端环境变量，保持正式开关关闭。工作站每次只领取一个独立预览任务。

```powershell
python agents/lazada_flash_browser.py --helper-dir "<站斧工具目录>" --store-id "<店铺编号>" --store "<店铺代码>" --shop "<站斧店铺名>" --preview
```

预览只填写已过期活动的副本。核对时间、促销价、实时库存、闪购价和活动库存后关闭临时页，不提交或激活。空队列不启动浏览器。若库存变化或未收到回执，在执行记录中核对原任务，再重新读取预览。预览与正式任务不可混用。

## 正式任务下发和站斧领取

1. 为同一租户配置已启用的 production 模式 RPAAgent 和专属 RPA 账号。创建 active 状态的 RPATool，code 使用 lazada-flash-<店铺编号>，config 形如 {"agent_id": 123, "shop": "示例站斧店铺名"}。编号为数据库主键。仅给经过核对的站斧环境配置绑定。
2. 执行端通过进程环境注入 SAAS_ORIGIN 和 SAAS_RPA_ACCESS_TOKEN，无需操作员凭据。执行以下命令每次只领取一场，可用工作站现有调度器按分钟调用，避免并发启动同一个站斧环境。

```powershell
python agents/lazada_flash_browser.py --helper-dir "<站斧工具目录>" --store-id "<店铺编号>" --store "<店铺代码>" --shop "<站斧店铺名>" --claim
```

3. 在 Lazada 店内闪购的店铺规则与场次预览中选择日期，预览场次，点击核对并执行。输入来源活动 ID，核对价格、场次和目标。恢复暂停活动须勾选确认。点击确认下发并正式执行后查看执行记录。
4. 预览和等待领取分别在五分钟后过期。执行中任务不自动重派，工作站掉线时先检查真实店铺状态。只读核对的工作站不能领取正式任务。

## 操作员直接执行命令

在 rpa-agent 目录运行。以下占位符必须替换，时间为店铺当地时间，折扣参数 5 表示促销价乘以 95%。

```powershell
python agents/lazada_flash_browser.py --helper-dir "<站斧工具目录>" --store-id "<店铺编号>" --store "<店铺代码>" --shop "<站斧店铺名>" --source "<来源活动ID>" --start "YYYY-MM-DD HH:00:00" --count "<预览可用数量>" --discount 5 --stock 5 --submit
```

新建无需目标参数。编辑待开始活动追加 --target "<目标活动ID>"。恢复暂停活动还要追加 --confirm-resume。恢复会先激活原活动，需预留充足时间处理失败。无权执行、数据不一致、活动重叠或非未来场次均会中止。

## 结果核对

- verified 表示平台详情和待开始列表已核对，包含逐项商品、规格、价格和库存校验。
- failed_suspended 表示操作失败，指定目标已回查为暂停且不在待开始及进行中列表。
- manual_required、网络异常或进程退出均需要人工核对。立即在卖家中心核对活动 ID、时段和状态，必要时暂停并回查，禁止直接重试。新建后无法确认归属时不会自动暂停。未完成或需人工核对的任务会阻止该店继续执行，管理员核实后通过既有任务管理流程处理。
- 不要使用单 SKU 更新接口补写。提交超时只回查，绝不自动重新提交。

## 离线验证

在项目根目录运行 python -m pytest rpa-agent/tests/test_lazada_browser.py。需要本机已安装 Playwright Chromium。测试拦截浏览器全部请求，使用本地模拟页面，无需站斧或真实授权。

## RPA2 正式执行的隔离验证

正式入口为 apps.rpa.integration_v1.create_live_task(*, context, request)。动作、设备能力和去重键前缀均使用 lazada_flash_live。仅允许没有既有活动的 ready 场次。预览授权无法领取正式任务。服务端 RPA_LAZADA_FLASH_LIVE_ENABLED 默认关闭，执行端仅在进程配置 DFCY_STATION_LAZADA_LIVE 为 1 时声明正式能力。模块授权与策略接口使用 action=lazada_flash_live 查询参数，省略时沿用预览。正式设备要求 2.1.0 及以上、独立授权和已核验接管的店铺。

业务适配器在 submit、claim、resume、before_submit 阶段接收 action 关键字，返回 allowed、store_id、snapshot_version、snapshot。设备通过 attempts/<id>/query/ 传入 generation、op 和 activity_id。lookup 仅查当前业务单的场次，detail 仅接受该次提交后唯一候选 ID。业务侧 live_query 负责限定租户、卖家、业务单和场次。

BEFORE_SUBMIT 通过后取消返回 SUBMISSION_STARTED，禁止重放提交。设备只读核对活动 ID、状态、起止时间、SKU、价格和数量，服务端再次校验后才接受 VERIFY_ACTIVITY 和成功结果。回传附 action、verified、activity_id。结果未知时进入人工队列，禁止自动重跑。丢失签收响应时只补传原报文。

隔离测试使用 SQLite、模拟业务适配器和拦截全部网络请求的浏览器页面。测试无需开启线上开关或配置真实设备。

- backend/tests/test_rpa_live_v2.py 覆盖授权、空场、回执、取消边界及设备协议联调。
- rpa-agent/tests/test_live_v2.py 覆盖页面填值、模拟点击、错误卖家、库存漂移、重复确认和活动明细不符。
