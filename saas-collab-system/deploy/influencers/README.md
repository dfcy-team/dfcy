# 达人模块后端挂载输入

本适配器只生成配置候选，不能授权、重建容器、修改生产挂载或分发数据。生产配置须独立审核。选择下列一种模式，每种模式使用独立的全新目录，不得混用。

## 先核对来源版本

在隔离目录内使用 GitHub 实时查询得到的完整 PR 提交号和对应提交的原始 Git 文件（不转换换行），不要从本工具常量回填观测值。单独统计只查 #774，联合准备必须同时核对 #756。

    python -B mount_inputs.py verify-sources READER_HEAD outreach_sends.py
    python -B mount_inputs.py verify-sources READER_HEAD outreach_sends.py --import-head IMPORT_HEAD --import-patch sample-import-identity.patch

提交或内容变化须重新核对来源。该命令仅核对输入，不写配置或签发权限；不能代替实际运行版本、启动配置和回退验证。

## 单独接入建联发送统计（#774）

使用下文约定的完整汇总快照、STAGE 和 MOUNT_ROOT。只为经核验包含 #774 固定读取器及对应接口、页面的应用制品准备输入，不需要导入补丁或更新 #756、#755、#768。不得覆盖 #767 的申请统计或改写去重人数。

    python -B mount_inputs.py prepare-sends STAGE SNAPSHOT MOUNT_ROOT
    python -B mount_inputs.py refresh-sends STAGE SNAPSHOT MOUNT_ROOT

首次仅用 prepare-sends，日常更新仅用 refresh-sends。执行器使用 sends-bindings.json，最终渲染结果相对原配置只能增加 backend 的 metrics 只读目录及 OUTREACH_SEND_DB，原有导入挂载必须保持不变。核对 reader_head、overlay 和导出摘要，验证下文通用的切换、回退及数据隔离要求。没有归属证据不能显示为零，发送次数不替代去重达人数。

### 只读挂载核验与回退

执行器在同一发布锁内分别渲染原配置（before）、原配置叠加 sends-bindings.json（candidate）及独立保留的回退配置（recovery）。将三个 Compose JSON 对象和 live 对象放入同一 JSON，经内存管道交给下面命令，不落盘、不记录展开内容。不能仅凭容器标签中的旧文件路径重建，也不能用同一份渲染结果充当运行证据。

- live.container_id、image_id、mounts 分别取当前 backend 容器 inspect 的 Id、Image、Mounts。挂载需包含 Type、Destination、RW 及 bind 的 Source 或命名卷的 Name；不传完整检查结果或环境变量。
- live.config_hash 取同一容器的 com.docker.compose.config-hash 标签。rendered_hash 取与 before 同项目、同文件和同环境的 compose config --hash backend 输出的哈希字段。resolved_image_id 取 before 的 backend 镜像引用在本机解析出的镜像 ID。缺少证据或不一致时停止，不得手工补值。
- 对比真实挂载目标、来源、类型及读写属性，再检查统计目录、环境变量和其他服务的差异。切换前须在锁内重新核对容器 ID 和挂载摘要，另外核实实际启动命令、环境、可写层热修和恢复点。CONFIG_ROUNDTRIP_VERIFIED 仅表示配置对比通过，并非容器或业务回退证明。

    python -B mount_inputs.py verify-sends-config MOUNT_ROOT

首次接入没有上一份快照。应用或挂载变更失败时必须由正式执行器恢复保留的上一版应用和原启动配置，检查原送样挂载、权限及页面，不能以快照回退替代服务恢复。后续仅刷新汇总库时记录 refresh-sends 输出的 digest 和 previous_digest，先用受保护的上一笔成功回执核对 previous_digest。若该次刷新后业务验收失败，在同一发布锁内只回退匹配的两版：

    python -B mount_inputs.py rollback-sends STAGE MOUNT_ROOT CURRENT_DIGEST PREVIOUS_DIGEST

仅接受同一独立候选目录中有效、严格更早且未超过 30 小时的上一份导出。回退标记先于原子替换落盘，失败或回退后都停止此目录后续自动写入。FEED_RESTORED_HELD 表示已读回旧版摘要，仍需核对接口和页面。发生中断先比对实际摘要和受保护回执，不删除标记或自动重试；修复后以新目录重新核验并切换。未改动其他挂载、原始数据或数据库结构。

## 联合准备（#756、#774）

使用 #756 与 #774 的固定提交，并与 #755、#768 联合验证后的应用制品绑定；不是单独上线两个文件。

在隔离目录使用 Python 3.11+ 和 Git。取当前后端实际只读挂载的 sample_import.py 副本、#756 提交中 deploy/influencers/sample-import-identity.patch 的 **Git 原始字节**（不要转换行尾）、每日任务生成的 outreach-totals.sqlite3。绝不传入原始 outreach-sends.sqlite3、飞书凭据或源记录。仅接受可信导出端交付的完整、已关闭、无 WAL 的单文件快照。

    python -B -m unittest -v test_mount_inputs
    python -B mount_inputs.py prepare STAGE SNAPSHOT SOURCE PATCH MOUNT_ROOT

STAGE 为执行器分配的全新私有候选目录。MOUNT_ROOT 为审核指定的对应绝对 Linux 目录，不是当前生产配置目录。核对输出的固定提交、前后 SHA256、配置和数据摘要。只允许 PREPARED_NOT_DEPLOYED 的完整候选进入隔离验证。导入源文件仅在临时副本应用补丁，验证可逆后才写新文件。保留原文件和旧容器配置。

## 联合验收与通用切换要求

- 使用受控执行器将 backend-bindings.json 作为最终 Compose 覆盖片段，不能仅用它启动服务。检查最终渲染结果与运行实例的差异，只有 backend 的两个只读目标和 OUTREACH_SEND_DB 应变化；禁止创建缺失路径。导入目标只能有一条挂载，metrics 必须挂载目录而非单文件。验证服务实际 UID/GID 可读，并保留原有所有挂载和运行时热修。不要把含敏感值的展开配置写入回执。
- 验证应用包含 #774 读取器及 #767 的原统计、#756 同名识别、#768 空市场签名和 #755 原有权限检查；检查目标页面、任务范围、错店拒绝、未知次数保留空值和重复昵称拦截。只在隔离环境使用写入测试。不得对线上执行模拟下单或补跑。
- 容器挂载和环境变量变化需要受控切换，不是进程重载。保存恢复点和上一版本启动输入，持有公共部署锁后再次核对基线、权限、构建摘要和任务，任一项漂移则重新准备。技术切换由既有获准执行器完成。失败恢复上一完整应用和启动输入，检查原导入挂载与统计状态。结果不明先读回执，不重发。

## 每日数据接入

由获准的数据接入任务在北京时间 23:30 采集、核验完毕后，使用可信传输和独立暂存目录交付同名快照，先核对导出摘要。仅处理 2026 年 11 月至 12 月；2027 年 1 月 1 日只允许收尾，不导入一月统计。成功次数不是去重人数。采集失败不调用接入。

联合模式使用以下命令，单独统计模式使用上文的 refresh-sends：

    python -B mount_inputs.py refresh STAGE SNAPSHOT

在授权批次对应的可信目录内调用，接入与切换共用发布锁，不接受客户自定义目录。仅替换 metrics 下的汇总库，不需要重启；不得原地修改打开中的 SQLite 文件。旧版备份位于挂载目录外 previous-totals.sqlite3。重复同一版本无操作；快照不完整、过期、时间倒退、同时间不同内容或并发写入均拒绝。锁残留时先核对原进程和回执。校验失败保留上一版；发布后业务验收失败由执行器按已留存的摘要和审批恢复，禁止伪造时间戳。核验任务窗口和展示的最后采集时间，不回传客户明细。
