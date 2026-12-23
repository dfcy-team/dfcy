# 自动切换适配器（待生产端接入，默认不运行）

只在受保护的生产执行器内安装已审版本。不得从业务 PR 导入代码或从请求接收 host、路径、命令、角色或密钥。新增工作流仅跑隔离测试，不发布。

## 已有逐项审核通道

生产端须提供以下接口。没有 mode 的历史封存件一律沿用此通道，不允许客户端选用策略：

1. 在受控服务完成独立制品验证并封存后，从本地已认证连接取得 SO_PEERCRED，传入 on_sealed(peer_uid, number, host)。禁止从 HTTP、PR 评论或工作流输入获取 UID。没有可信身份映射即拒绝。沿用 transaction.py 的角色映射；新开发者须由发布负责人绑定，不共享账号。
2. read_verified_seal(role, number) 从受保护存储验证并返回对应的未执行批次。除原计划 role/pr/head/generation/before/after/artifact/recovery 外，须含 author、base、review（审核记录 ID）、issued_at/expires_at（Unix 秒，最长 900 秒）、publish=true、verdict=CHECKED_NOT_DEPLOYED。review-only 制品及 GitHub 查询结果不适用。
3. authorize_auto_delivery(seal) 仅在发布负责人明确启用自动切换、作者及当前身份授权匹配、无历史重复/未解决讨论/未批准的专项变更、当前制品及实际运行角色测试、健康、回退证明齐备时返回 True。所有人的普通变更走同一规则；不可用常量代替检查。保留原 verify_and_prepare、ready、fingerprint、switch 和 healthy 实现及生产锁。
4. 使用受限只读 GitHub 身份复查当前 main、提交、独立审核和必需 CI。切换失败或结果不明先查账，不能自动重试。沿用原回退路径；成功回执仅表示技术切换，不表示业务验收。

## 预授权普通业务的自动通道

这是服务端适配代码，不是已安装的服务。只对正式站独立核准并启用的普通业务省去逐 PR 人工确认。不改变 GitHub 分支保护、审核意见、特殊变更审批要求或任何已有批次的状态。仅运行 GitHub Actions 测试不会启用部署。

1. 已授权的接收服务订阅 GitHub 的 workflow_run 事件，只接受原始请求体和 X-Hub-Signature-256。限制请求体大小，在内部可信队列中处理；不得转发客户端自选身份、命令或路径。调用 ci_delivery.on_workflow_run(peer_uid, body, signature, host)，其中 peer_uid 仍由已认证的本地连接提供。host.workflow_run_key() 只能从受保护配置取该仓库的专用密钥。未配置时不启用。签名协议见 [GitHub 文档](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)。
2. 服务端只读回查两个 CI 工作流、10 项检查及额外检查、提交状态、具体 PR、文件范围、原始作者、当前 main 和反对意见。不是同仓、提交过期、源工作流不符、缺检查或状态不确定时停止。特殊文件和非业务变更由原路径处理。文件路径只是初筛，服务端仍需逐项核定实际增量和风险，不能只按文件名放行。
3. read_verified_seal 仅在确认无任何封存件或在途记录时返回 None，读取失败须抛错。此时 authorize_ci_request(role, snapshot) 必须按已绑定的开发身份、仓库和作用域做授权。enqueue_ci_once(role, snapshot) 必须在站内同一事务中复查暂停、已发布和未知结果记录，按仓库、PR、提交、主线去重。仅可返回 QUEUED、DUPLICATE、HELD 或 NOT_ENABLED；都不表示上线。不得以新 run ID 消除旧暂停。
4. 由正式站独立验真、隔离构建、备份和封存。CI 模式的封存件由受保护的正式站签发，带 mode=ci、review=null、policy_digest 和升序 ci_runs，其余字段、时限及身份要求不变。封存完成回调 on_sealed。read_verified_ci_authorization(role, pr, generation) 必须重新验证独立授权来源、签名、时效、当前策略、风险、暂停台账，绑定仓库、作者、角色、PR、基线、提交、制品、恢复点、代次及两条工作流。仅未暂停的普通业务有效；不接受 webhook、客户端或制品自报的授权。
5. 切换前在原事务锁内再次检查 GitHub、正式站和现场指纹。锁冲突、健康异常、结果未知均不得重发。没有最新主线或批次已处于 HOLD_NO_RETRY 时由正式站维护流程对账，不在适配器中修订绑定或恢复队列。

接入前先在隔离环境验证真实运行角色、服务健康、重复调用和回退。接收服务、受保护配置、正式站队列及策略实现仍需单独安装验证，本 PR 不安装这些设施。
