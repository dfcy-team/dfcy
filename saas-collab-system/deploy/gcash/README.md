# GCash 退款登记统一打包检查

本候选整合 #548、#757、#758、#759、#770、#771、#772 和 #795。不要顺序覆盖旧 PR。生产回执为 cloud-gcash-refunds-20261218 和 cloud-gcash-refunds-20261222。

在隔离目录组装完整候选后，从本目录执行 `python verify.py <候选目录下的saas-collab-system>`。脚本只读，失败须停止打包并核对差异。清单覆盖九个后端文件和六个前端源文件，忽略换行格式和文件末尾空白。后续合法改动需逐项复核、回归后更新相应摘要，不得直接用待检查目录生成新基线。

## 生产与主线差异

主线开发环境以 0016 为迁移前置。生产组装必须保留已生效的以下三个文件。直接校验未适配的主线应报告这三个差异。

- sales_management/apps.py 同时注册 gcash_links 和 warehouse_order_signals，必须保留仓库信号及其依赖。
- sales_management/registration_views.py 保留换货登记停写保护。
- sales_management/migrations/0023_gcash_brand_scope.py 保留生产依赖 0022_return_quality 及完整迁移链。生产已执行 0023，禁止重放。核对唯一迁移末端及店铺允许为空。

同时检查原有五分钟 link_gcash_refunds 调度仍指向实际后端。运行 test_gcash_backfill_link、test_gcash_media、test_registration_backfill、test_registration_import 和 order-registrations.spec.js。复核店铺和租户隔离、批量同步后重复核对、预览无写入、品牌费用只计一次、旧付款图查重、备注图例外。切换前核对最新生产基线、权限、其他模块及回退点。源文件检查不替代构建后实际页面、接口和任务验收。
