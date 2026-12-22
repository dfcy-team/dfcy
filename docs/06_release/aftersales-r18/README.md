# 订单售后 R18 查仓修复

按开发 A 授权提审，依赖已上线 #781、#782。main 尚无前置源码，沿用 #782 的增量补丁交付。PR 的 CI 不直接运行补丁内测试。未上线，禁止开启平台真实写入。

| 模块与功能 | 文件及授权依据 | 线上基线与拟改动 | 依赖和风险 | 测试证据与回退点 |
|---|---|---|---|---|
| 极风实收 | apps/sales_management/return_lookup.py，沿用售后查仓授权 | #782 上仅对状态 4、无完成时间、实收大于零、三项品质均为整数零的行保留实收，品质待核 | 沿用现有收货及分配逻辑，不生成完成时间。非零不平仍拦截。回退代码不会撤销收货记录 | 脱敏结构隔离测试，恢复各服务原文件，复核新增收货关联 |
| 百世只读 | 同文件，现有权限和仓库范围 | 仅两个 GLINK ASN 读取动作遇明确 timeout_uncertain 最多重试一次 | 每次重走查询鉴权。历史异常根因未证实，异常链缺失则不重试，冲突及权限拒绝保持拦截 | 测试双层异常、重复超时和写入拦截，回退同上 |

## 验证与上线条件

SQLite 隔离测试 168 项通过，含 test_aftersales_r18、test_aftersales_r17、test_aftersales_return_lookup、test_order_aftersales、test_aftersales_glink_cost、test_jifeng_return_not_found、test_aftersales_r11、test_return_evidence、test_best_glink。外部调用模拟。未验证 R18 线上自然调度。

changes.patch 以服务源码根为基准，按 sha256.json 校验 LF 原始和候选摘要。在隔离副本执行 git -c core.autocrlf=false apply，反向加 -R。仅部署 return_lookup.py，不部署测试。CI 全绿及 wudy 批准最终提交后，取锁复核 API、控制、普通同步服务的基线，备份后逐个切换，遇漂移停止。回退前比对候选摘要。保留其他热修复和查仓配置，不改定时任务、数据库结构、历史期限及平台写入开关。复测健康、队列、权限和自然调度。
