# 看板刷新与公共库存调度生产热修

两个服务分别在生产运行清单中定义。打包时把 `board-inventory-health.override.json` 中对应的服务配置合入各自的清单，保留原有镜像、队列和挂载。不要将此文件单独作为完整 Compose 清单启动。

- `realtime-board-refresh` 只消费 `realtime_board`，因此仅在该进程关闭闪购 worker 和平台只读同步开关。其他 worker 的凭据校验不受影响。
- `public-inventory-beat` 使用持久化调度器。健康检查核对 PID 对应的 Beat 进程和最近 12 分钟内更新的调度文件。发布后通过调度和消费日志核对业务投递，另通过数据库核对最新仓库批次。

回滚时恢复对应服务上一次运行清单。替换 Beat 前先停止旧实例，避免同一调度计划重复投递。
