# 订单热修复源码回收与验证

2026-12-04。本 PR 回收本侧对话已部署、尚未登记 PR 的订单修复。目标为
`release/v583-cloud-integrated-20261129`，整理基线为 `38aebdca`。
不是再次部署、合并、版本升级或正式热修复批次登记。批次仍待用户验收。

## 回收范围

1. Shopee、TikTok、Lazada 统一订单状态：退款、部分退款及退货直接进入订单主状态与筛选，保留原始状态和财务事实，不回填订单。
2. 依据平台退款终态和同币种有效退款金额区分退款中、部分退款、已退款；证据不足保持待核实。Shopee ACCEPTED 表示平台确认退款，不代表银行到账时间。
3. 详情请求取消、10 秒请求超时与 12 秒界面兜底、重试及迟到响应保护；综合搜索优先完整订单号和 SKU 索引，限制候选集合与内存使用。
4. 日志加入退款申请、平台确认退款、售后状态、订单状态与物流事实；保留租户、平台、店铺和订单隔离。无准确节点时间时明确缺失，绝不用更新时间、接收时间代替。
5. 三平台订单、物流、售后签名推送接入：有界解析、授权范围检查、持久化后确认、事件去重与来源追溯；Shopee 短时配置验证 ACK 不生成业务事件。凭据和平台订阅配置不进入 Git。
6. 显式、逐售后单、有调用预算的只读历史补查；不由页面触发历史扫描。Lazada 普通沟通记录继续归档，但在计数、分页前排除出业务日志。
7. 已观测状态中文化，保留原始码。物流签收、买家寄回、审核通过、平台确认退款与退款成功分别表达，未知码不猜测含义。
8. 国家筛选、统一状态多选；导出复用同一筛选与权限。后台每批最多 10,000 单，同一订单不跨批，CSV 打 ZIP 并生成计数和哈希清单；导出保留来源币种。
9. 导出进度、失败信息及完成文件下载；复用已有审计下载授权和完整性验证。独立 `sales-exports` 队列，并发/prefetch 1、solo、384 MiB、0.5 CPU，共享已有私有导出卷。代码执行 300 秒截止、8 秒单条 SQL 上限及 32 MiB 文件上限，不能依赖 solo 的 Celery 原生任务超时。

旧 PR #646、#648、#678 对应的既有订单恢复、查询及 SKU 分组不是本次重新登记范围。
没有纳入本主对话其他广告、折扣、仓库、财务或达人补丁。

## 源码与生产核对

在独立 checkout 应用各批 before/source 增量，未提交长期脏工作区，也没有整份复制生产共享模块。
`views.py` 的后续导出增量只取 `filtered_order_records`、`SalesOrderCollectionView`、`SalesExportCollectionView`；此前本批详情修改另行保留。

12 月 4 日 PR 整理期间再次只读回读 26 个生产后端文件：21 个 Python AST 与 PR 完整一致。
另外 5 个文件的不同部分为非本批内容：commerce 模型的库存字段，integrations 模型的平台/任务扩展，reports 模型和任务的 TikTok 周报扩展，以及 sales views 的库存分析函数。
本批对应类、字段和函数保留一致；这些外部差异未冒充本批提交。正式打包必须再与其来源 PR 合并，不可把本 PR checkout 当完整生产快照覆盖云端。

该次只读检查 API 容器为 `4f9c760002867ff69df2792b01370612fd5795cb40a7c7674c41042036b798ea`，
镜像为 `sha256:39dc40c4ff0b8610e3c32f180e4040abbd8799e11261a9c8e41b9e98fadcd7ae`。
部分修复在可写层，单看镜像或 OCI 提交不能判断是否包含。
最新两个中文状态模块的生产字节哈希分别为：

- aftersales_events.py：`b93f93c44843e728cd799935c0d25a9401e6491c59f0eedd32e3309bcfdafbb7`。
- order_logistics_events.py：`40b910823bbab8677abd71e2c1fb06678529acb8cbc468b52ef599aa53b0e414`。

仓库源码统一 LF；换行不同不代表业务代码不同。前端采用作者源码增量回收，原热修复的选择性静态制品、importmap、非目标资源保留检查单独留证，未把整站 dist 放入本 PR。

## 本次合并验证

- 后端 21 个相关测试文件：273 项通过，使用现有 `config.settings.settlement_test`、SQLite、`--nomigrations`，数据为合成夹具，不连接生产数据库、平台或 broker。
- 前端 8 个相关测试文件：52 项通过，覆盖详情关闭重开/取消/超时、统一查询、日志、包裹、仓库以及国家多状态 ZIP 和审计下载调用。
- `VITE_USE_MOCK=false npm run build` 通过，含菜单权限和既有热修复保留检查；构建仅本机执行。
- `makemigrations commerce integrations reports --check --dry-run --settings=config.settings.settlement_test` 无漂移。上述 SQLite 回归不是 MySQL 在线 DDL 重演。
- 使用纯合成环境解析完整生产 Compose：导出队列、solo、384 MiB/0.5 CPU、继承 worker 挂载及 API 共用导出卷均通过；没有启动容器。
- `git diff --check` 通过。测试中一处旧物流夹具补齐 `platform='shopee'`，生产逻辑未因测试改写。

可复跑后端命令：

```powershell
python -m pytest --ds=config.settings.settlement_test --nomigrations tests/test_unified_order_state.py tests/test_shopee_refund_completion.py tests/test_order_search_performance.py tests/test_order_search_indexes.py tests/test_order_refund_events.py tests/test_aftersales_event_api.py tests/test_aftersales_push_events.py tests/test_aftersales_signature_contract.py tests/test_aftersales_wire_contract.py tests/test_callback_bootstrap.py tests/test_order_logistics_push.py tests/test_order_filters_export.py tests/test_sales_archive_exports.py tests/test_shopee_setup_probe.py tests/test_order_log_business_nodes.py tests/test_order_event_status_labels.py tests/test_sales_management.py tests/test_order_workspace_filters.py tests/test_sales_order_sorting.py tests/test_sales_order_event_scope.py tests/test_order_warehouse_lookup.py -q
```

## 已有云端验证及限制

- 搜索截图订单约 0.259 秒、详情约 0.059 秒；用户确认详情正常显示且关闭重开正常。这不自动代表后续全部推送及导出验收。
- 三平台退款筛选与汇总、准确时间缺失提示及真实只读订单事件检查通过；具体计数是当时快照，不能当实时值。
- 正式 ZIP：57,532 单、99,916 明细、6 批，5,448,884 字节，19.399 秒；服务端审计下载及哈希检查通过。正式页面申请任务通过。最终浏览器下载按钮已有隔离合成文件验证，真实文件最终浏览器保存仍缺用户确认。
- Shopee 官方订阅读回 Normal、3/4/29 已启用；TikTok 21/21 授权店铺的 4 类订阅已读回；Lazada 控制台曾保存并重开核对 0/10/14，后续实际三类事件均有合法样本。
- 10 类真实签名推送样本已入库并在订单事件接口读取；TikTok 独立取消事件、包裹更新事件仍缺自然业务样本，不能以普通订单状态或退货寄回状态替代。
- 最新中文化有 42 组实际渲染对比，仅标题变化；实际浏览器检查三平台代表订单。不是 42 个状态逐一打开页面验收。
- 推送事实用于订单详情日志及来源时间展示，订单主数据仍沿用已有采集。没有宣称推送自动回写全部订单主表。
- PR 整理时主机可用内存 1175 MiB、memory PSI avg10 为 0，API OOMKilled=false。此次只读回读，没有在服务器构建、重载或切换；该瞬时数值不代表历史或未来无压力。

## 迁移、编排与后续发布

本批已在云端执行并留证的迁移是 commerce `0018_order_state_search_indexes`、`0019_order_package_presence_index` 和 integrations `0073_aftersales_event_provenance`，本次只回收源码，不重复执行。
0073 依赖基线已有 0072_finance_handoff；commerce 索引迁移有定义漂移检查、锁等待限制及在线 DDL，正式发布仍须按当前数据库图核查。
新增导出 worker 的编排在 canonical production-compose 中回收；使用其他 overlay 链的生产必须等价保留队列、资源与私有卷合同，不能误投 sync/闪购/background。

最新推送/日志的生产证据位于 operations 下 `aftersales-push-20261203-*`、`order-logistics-push-20261203-*`、`order-push-completion-20261203-*`、`order-log-cleanup-20261204-r2`、`other-order-status-labels-20261204-r1`；筛选导出位于 `orders-filter-export-20261203-r4/r5`。本机脱敏材料分别在同名 outputs 目录，敏感原始配置仅留远端私有目录。
既有旧镜像/容器与漂移保护回滚点仍需按实际现状重新核对；不能无条件恢复早期整包覆盖后来热修复。

本次 PR 登记不代替用户验收。没有修改 releaseNotes、正式版本指针或热修复台账，也没有合并 PR。
