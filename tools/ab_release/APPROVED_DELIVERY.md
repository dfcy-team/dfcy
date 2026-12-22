# 自动切换适配器（待生产端接入，默认不运行）

只在受保护的生产执行器内安装已审版本。不得从业务 PR 导入代码或从请求接收 host、路径、命令、角色或密钥。新增工作流仅跑隔离测试，不发布。

生产端须提供以下接口：

1. 在受控服务完成独立制品验证并封存后，从本地已认证连接取得 SO_PEERCRED，传入 on_sealed(peer_uid, number, host)。禁止从 HTTP、PR 评论或工作流输入获取 UID。没有可信身份映射即拒绝。沿用 transaction.py 的角色映射；新开发者须由发布负责人绑定，不共享账号。
2. read_verified_seal(role, number) 从受保护存储验证并返回对应的未执行批次。除原计划 role/pr/head/generation/before/after/artifact/recovery 外，须含 author、base、review（审核记录 ID）、issued_at/expires_at（Unix 秒，最长 900 秒）、publish=true、verdict=CHECKED_NOT_DEPLOYED。review-only 制品及 GitHub 查询结果不适用。
3. authorize_auto_delivery(seal) 仅在发布负责人明确启用自动切换、作者及当前身份授权匹配、无历史重复/未解决讨论/未批准的专项变更、当前制品及实际运行角色测试、健康、回退证明齐备时返回 True。所有人的普通变更走同一规则；不可用常量代替检查。保留原 verify_and_prepare、ready、fingerprint、switch 和 healthy 实现及生产锁。
4. 使用受限只读 GitHub 身份复查当前 main、提交、独立审核和必需 CI。切换失败或结果不明先查账，不能自动重试。沿用原回退路径；成功回执仅表示技术切换，不表示业务验收。

接入前先在隔离环境验证真实运行角色、服务健康、重复调用和回退；本 PR 不修改现有角色、审批、执行器配置或生产文件。
