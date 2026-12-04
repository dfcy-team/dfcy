# 已部署折扣SKU与闪购通道回收（第三组）

来源对话：阿里云热修复发布（01a1a994-526a-7242-aa19-dad9f5e1d275）。依赖第二组#710及第一组#709。实际部署 discount-channel-20261202-r3，2026-12-02 16:29北京时间。

按冻结delivery/source的九项源码/测试回收：SP/TK/LZ按SPU-规格1-规格2匹配Seller SKU，空规格为批量范围，空SKU明确提示；同步/租约重排复用shopee-flash-sync，写入/回查复用shopee-flash。保留既有180秒同步预算。共享base.py仅移植折扣路由，绝不复制整个生产配置。

生产已有闪购角色接入合同：必须包含本PR链的完整discounts app、catalog中的marketing.discounts三权限、resource_policies的店铺维度、21项折扣endpoint methods；这些均已随第一组源码/快照回收。不在统一应用再次append已安装app。API与现有闪购角色使用相同的四项DISCOUNTS_*环境变量；开关默认关闭，真实值留在服务器环境。保留现有闪购worker的队列、并发、挂载、资源与隔离合同，不把折扣投到销售sync、不新增独立worker。主production-compose当前不描述线上闪购overlay，正式打包须保留实际既有overlay链和角色，不得只用基础Compose替代线上拓扑。

本轮隔离后端123项、前端42项、VITE_USE_MOCK=false完整构建通过。历史API/闪购候选各155项；两条实际通道消费已完成批次的幂等空操作均SUCCESS，0平台调用、0价格写入。只证明路由/消费，不代表真实改价或全店完整同步验收。TK/LZ及正式页面交互仍待验收。

源码与冻结包逐文件哈希对照保留本机审计目录。无迁移，无生产配置/凭据/业务数据/编译dist。Draft，未合并、未重新部署，待用户验收、未正式登记。
