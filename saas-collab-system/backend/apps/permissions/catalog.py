from functools import lru_cache


PERMISSION_DEFINITIONS = (
    *({"code": f"marketing.discounts.{action}", "name": f"{label}折扣活动", "module": "marketing",
       "action": f"discounts.{action}", "description": "仅当前租户及授权店铺；平台商城授权、接口权限与操作范围独立校验。"}
      for action, label in (("view", "查看"), ("sync", "同步"), ("execute", "执行"))),
    {"code": "issue_tracking.configure", "name": "配置事项跟踪", "module": "system", "action": "issue_tracking.configure", "description": "配置当前租户的菜单跟踪规则及部门管辖授权。"},
    *({"code": f"marketing.flash_sales.{action}", "name": f"{label}店内闪购", "module": "marketing",
       "action": f"flash_sales.{action}", "description": "仅当前租户授权店铺；查看不授予平台写入权限。"}
      for action, label in (("view", "查看"), ("configure", "配置"), ("execute", "执行"),
                            ("delete", "删除"), ("plans", "管理计划"), ("notifications", "管理全局通知"))),
    {"code": "sales_management.aftersales.manage", "name": "管理订单售后回仓", "module": "sales_management",
     "action": "aftersales.manage", "description": "配置本地回仓同步、导入仓库实收记录及人工匹配；不执行平台退款、仓库写单或库存调整。"},
    *(
        {"code": f"finance.warehouse_fees.{action}", "name": f"{label}处理费登记", "module": "finance",
         "action": f"warehouse_fees.{action}", "description": "按国家、仓库和店铺授权登记仓库费用，不发起付款或修改销售订单。"}
        for action, label in (("view", "查看"), ("create", "新建"), ("edit", "更正"), ("register", "确认"),
                              ("void", "作废"), ("import", "导入"), ("export", "导出"))
    ),
    *({"code": f"system.demo_sync.{action}", "name": label, "module": "system",
       "action": f"demo_sync.{action}", "description": "开发数据快照专用授权；限当前租户和获准开发环境。"}
      for action, label in (("view", "查看开发环境数据同步"), ("manage", "管理开发同步环境"),
                            ("run", "执行开发数据快照"), ("download", "下载开发数据快照"))),
    {"code": "sales_management.supply_summary.view", "name": "查看国家商品供应数量汇总", "module": "sales_management",
     "action": "supply_summary.view", "description": "按授权国家和库存商品范围查看互斥供应数量，不包含采购单价、供应商信息和单据明细；须独立授权。"},
    {"code": "supply.v2.notify", "name": "管理供应商外部群自动投递", "module": "supply",
     "action": "v2.notify", "description": "独立授权配置发送通道、群绑定、验收启用、通知重试及送达证据；不自动授予现有角色。"},
    {"code": "sales_management.operating_orders.view", "name": "查看运营订货单", "module": "sales_management",
     "action": "operating_orders.view", "description": "查看授权范围内按国家下单的运营订货需求。"},
    {"code": "sales_management.operating_orders.manage", "name": "维护运营订货单", "module": "sales_management",
     "action": "operating_orders.manage", "description": "新货建单、库销比建议核对与提交；不授予供应链采购权限。"},
    {"code": "supply.v2.view", "name": "查看新版供应链", "module": "supply",
     "action": "v2.view", "description": "查看当前租户及授权数据范围内的新版供应链单据。"},
    {"code": "supply.v2.manage", "name": "维护新版供应链", "module": "supply",
     "action": "v2.manage", "description": "操作新版供应链单据；不授予生产发布或外部群发送权限。"},
    *(
        {"code": f"{prefix}.{action}", "name": f"{label}{title}", "module": prefix.split(".")[0],
         "action": f"{prefix.split('.')[-1]}.{action}", "description": "仅限当前租户和店铺范围的内部登记，不触发平台、仓库或付款操作。"}
        for prefix, title in (("sales_management.exchange", "换货登记"), ("sales_management.promotion", "订单推广登记"), ("finance.gcash", "GCash退款登记"))
        for action, label in (("view", "查看"), ("create", "新建"), ("edit", "修改"), ("import", "导入"), ("export", "导出"),
                              *((("sensitive", "查看敏感信息"),) if prefix == "finance.gcash" else (("submit", "提交审批"), ("approve", "审批"))))
    ),
    {"code": "integrations.history.view", "name": "查看历史补采批次", "module": "integrations",
     "action": "history.view", "description": "查看当前租户和店铺数据范围内的历史补采进度。"},
    {"code": "integrations.history.manage", "name": "管理历史补采批次", "module": "integrations",
     "action": "history.manage", "description": "管理订单、退货退款、财务与广告补采：创建、暂停、继续、执行时段、失败诊断与重试、状态核对；须同时具备真实只读同步权限。单任务操作限定当前店铺；整批调整要求全部店铺均在授权数据范围内。"},
    *(
        {"code": code, "name": name, "module": "integrations", "action": action, "description": description}
        for code, name, action, description in (
            ("integrations.internal_api_client.view", "查看内部 API 调用方", "internal_api_client.view", "查看当前租户的内部只读 API 调用方脱敏配置。"),
            ("integrations.internal_api_client.manage", "管理内部 API 调用方", "internal_api_client.manage", "创建、更新和启停当前租户的调用方。"),
            ("integrations.internal_api_client.approve", "审核内部 API 调用方", "internal_api_client.approve", "审核当前租户的只读 API 调用方配置。"),
            ("integrations.internal_api_client.rotate", "轮换内部 API 密钥", "internal_api_client.rotate", "轮换调用方密钥，明文仅在当次返回。"),
            ("integrations.internal_api_client.audit.view", "查看内部 API 审计", "internal_api_client.audit.view", "查看当前租户的不可变配置审计记录。"),
            ("integrations.developer_app.view", "查看开发者应用", "developer_app.view", "查看本人开发者应用与接口目录。"),
            ("integrations.developer_app.manage", "管理开发者应用", "developer_app.manage", "提交和维护本人开发者应用。"),
        )
    ),
    {
        "code": "feishu.view", "name": "查看飞书协同", "module": "feishu",
        "action": "view", "description": "查看当前租户的飞书协同配置与运行记录。",
    },
    *(
        {"code": code, "name": name, "module": "feishu", "action": action, "description": description}
        for code, name, action, description in (
            ("feishu.connection.manage", "管理飞书连接", "connection.manage", "维护飞书应用连接及托管凭据引用。"),
            ("feishu.identity.manage", "管理飞书身份", "identity.manage", "维护系统用户与飞书身份映射。"),
            ("feishu.notification.manage", "管理飞书通知", "notification.manage", "维护飞书通知规则。"),
            ("feishu.report.manage", "管理飞书报表", "report.manage", "维护飞书报表推送规则。"),
            ("feishu.approval.manage", "管理飞书审批", "approval.manage", "维护本地审批与飞书审批映射。"),
            ("feishu.operations.view", "查看飞书运行记录", "operations.view", "查看飞书脱敏运行与事件记录。"),
            ("feishu.operations.retry", "重试飞书失败任务", "operations.retry", "授权重试可补偿的飞书失败任务。"),
        )
    ),
    {
        "code": "listings.product_detail.view",
        "name": "查看平台商品明细数据",
        "module": "listings",
        "action": "product_detail.view",
        "description": "查看当前租户的平台、站点、店铺商品变种明细。",
    },
    {
        "code": "listings.product_detail.manage",
        "name": "维护平台商品明细数据",
        "module": "listings",
        "action": "product_detail.manage",
        "description": "新增或编辑平台商品明细及内部 SKU 关联。",
    },
    {
        "code": "listings.product_detail.import",
        "name": "导入平台商品明细数据",
        "module": "listings",
        "action": "product_detail.import",
        "description": "导入 CSV/XLSX 平台商品明细并按行返回错误，支持 dry-run。",
    },
    {
        "code": "development.product_archive.view",
        "name": "查看开发产品档案",
        "module": "development",
        "action": "product_archive.view",
        "description": "查看当前租户和数据范围内的开发产品档案。",
    },
    {
        "code": "development.product_archive.manage",
        "name": "维护开发产品档案",
        "module": "development",
        "action": "product_archive.manage",
        "description": "创建和维护虚拟测品阶段的开发产品档案。",
    },
    {
        "code": "development.product_archive.confirm",
        "name": "确认并转正开发产品档案",
        "module": "development",
        "action": "product_archive.confirm",
        "description": "确认测品并显式转为内部正式商品档案。",
    },
    {
        "code": "products.research.view",
        "name": "View product research",
        "module": "products",
        "action": "research.view",
        "description": "View tenant and data-scope filtered product research records.",
    },
    {
        "code": "products.research.manage",
        "name": "Manage product research",
        "module": "products",
        "action": "research.manage",
        "description": "Create and update authorized product research records.",
    },
    {
        "code": "products.master.view",
        "name": "View product master data",
        "module": "products",
        "action": "master.view",
        "description": "View tenant and data-scope filtered SPU and SKU records.",
    },
    {
        "code": "products.master.manage",
        "name": "Manage product master data",
        "module": "products",
        "action": "master.manage",
        "description": "Create and update authorized SPU and SKU records.",
    },
    {
        "code": "products.master.freeze",
        "name": "Freeze product codes",
        "module": "products",
        "action": "master.freeze",
        "description": "Freeze authorized SPU and SKU codes without changing lifecycle state.",
    },
    *(
        {"code": code, "name": name, "module": "products", "action": action, "description": description}
        for code, name, action, description in (
            ("products.cost.view", "查看商品成本", "cost.view", "查看当前租户 SKU 的历史和时点成本。"),
            ("products.cost.manage", "维护商品成本", "cost.manage", "追加当前租户 SKU 的商品成本版本。"),
            ("products.cost.backfill", "生成商品成本回填预览", "cost.backfill", "预览系统计算的待核对商品成本，不直接写入。"),
            ("products.cost.approve", "确认商品成本", "cost.approve", "确认商品成本版本并使其进入时态计算。"),
        )
    ),
    {
        "code": "products.category.view", "name": "查看商品分类", "module": "products",
        "action": "category.view", "description": "查看当前租户的商品分类。",
    },
    {
        "code": "products.category.manage", "name": "维护商品分类", "module": "products",
        "action": "category.manage", "description": "新增和维护商品三级分类。",
    },
    {
        "code": "products.color.view", "name": "查看颜色字典", "module": "products",
        "action": "color.view", "description": "查看当前租户的颜色编码字典。",
    },
    {
        "code": "products.color.manage", "name": "维护颜色字典", "module": "products",
        "action": "color.manage", "description": "新增和维护颜色编码。",
    },
    {
        "code": "products.attribute.view", "name": "查看商品属性", "module": "products",
        "action": "attribute.view", "description": "查看末级分类的 SKU 属性定义。",
    },
    {
        "code": "products.attribute.manage", "name": "维护商品属性", "module": "products",
        "action": "attribute.manage", "description": "维护末级分类的 SKU 属性及编码顺序。",
    },
    {
        "code": "products.specification.view", "name": "查看商品规格", "module": "products",
        "action": "specification.view", "description": "查看末级分类的 SKU 规格维度。",
    },
    {
        "code": "products.specification.manage", "name": "维护商品规格", "module": "products",
        "action": "specification.manage", "description": "维护末级分类的 SKU 规格维度及编码顺序。",
    },
    {
        "code": "products.bundle.view", "name": "查看组合商品", "module": "products",
        "action": "bundle.view", "description": "查看由现有 SKU 组成的组合 SKU。",
    },
    {
        "code": "products.bundle.manage", "name": "维护组合商品", "module": "products",
        "action": "bundle.manage", "description": "创建组合 SKU 并维护其现有 SKU 组成明细。",
    },
    {
        "code": "purchasing.orders.view",
        "name": "View purchase orders",
        "module": "purchasing",
        "action": "orders.view",
        "description": "View tenant and data-scope filtered purchase orders.",
    },
    {
        "code": "purchasing.orders.manage",
        "name": "Manage purchase orders",
        "module": "purchasing",
        "action": "orders.manage",
        "description": "Create and update authorized purchase order drafts; no automatic procurement.",
    },
    {
        "code": "workflow.approvals.view",
        "name": "View workflow approvals",
        "module": "workflow",
        "action": "approvals.view",
        "description": "View tenant and permission-specific data-scope filtered approvals.",
    },
    {
        "code": "workflow.approvals.submit",
        "name": "Submit workflow approvals",
        "module": "workflow",
        "action": "approvals.submit",
        "description": "Submit business approval requests governed by published workflow rules.",
    },
    {
        "code": "workflow.approvals.manage",
        "name": "Manage approval flows",
        "module": "workflow",
        "action": "approvals.manage",
        "description": "Create and publish immutable versioned payment approval rules.",
    },
    {
        "code": "workflow.approvals.review",
        "name": "Review workflow approvals",
        "module": "workflow",
        "action": "approvals.review",
        "description": "Approve or reject authorized approvals with requester/reviewer separation.",
    },
    {
        "code": "workflow.approvals.withdraw",
        "name": "Withdraw workflow approvals",
        "module": "workflow",
        "action": "approvals.withdraw",
        "description": "Withdraw the actor's own pending approval requests.",
    },
    {
        "code": "workflow.exceptions.view",
        "name": "View workflow exceptions",
        "module": "workflow",
        "action": "exceptions.view",
        "description": "View tenant and module scoped exception records.",
    },
    {
        "code": "workflow.exceptions.manage",
        "name": "Manage workflow exceptions",
        "module": "workflow",
        "action": "exceptions.manage",
        "description": "Assign, resolve and close authorized exception records.",
    },
    {
        "code": "workflow.collaboration.view",
        "name": "View collaboration feedback",
        "module": "workflow",
        "action": "collaboration.view",
        "description": "View masked mock collaboration feedback awaiting confirmation.",
    },
    {
        "code": "workflow.collaboration.confirm",
        "name": "Confirm collaboration feedback",
        "module": "workflow",
        "action": "collaboration.confirm",
        "description": "Confirm or reject mock feedback without directly writing business state.",
    },
    {
        "code": "rpa.tasks.view",
        "name": "View RPA tasks and runs",
        "module": "rpa",
        "action": "tasks.view",
        "description": "View tenant and data-scope filtered RPA task and run metadata.",
    },
    {
        "code": "rpa.tasks.manage",
        "name": "Manage RPA manual queue",
        "module": "rpa",
        "action": "tasks.manage",
        "description": "Assign manual review and authorize mock-only retries without executing platform actions.",
    },
    {
        "code": "rpa.devices.view",
        "name": "View RPA devices",
        "module": "rpa",
        "action": "devices.view",
        "description": "View masked tenant and data-scope filtered RPA device metadata.",
    },
    {
        "code": "rpa.devices.dry_run",
        "name": "Run RPA device dry-run checks",
        "module": "rpa",
        "action": "devices.dry_run",
        "description": "Run audited local checks that never connect to a real platform or execute browser automation.",
    },
    {
        "code": "rpa.stability.view",
        "name": "View RPA stability evidence",
        "module": "rpa",
        "action": "stability.view",
        "description": "View account locks, masked page signatures, and task/run state summaries.",
    },
    {
        "code": "reports.view",
        "name": "View report catalog and exports",
        "module": "reports",
        "action": "view",
        "description": "View tenant and data-scope filtered report metadata.",
    },
    {
        "code": "reports.export",
        "name": "Request report exports",
        "module": "reports",
        "action": "export",
        "description": "Create audited placeholder report export requests.",
    },
    {
        "code": "reports.download",
        "name": "Download audited report placeholders",
        "module": "reports",
        "action": "download",
        "description": "Request short-lived placeholder download references with tenant, data-scope and audit checks.",
    },
    {
        "code": "config.view",
        "name": "View configuration",
        "module": "config",
        "action": "view",
        "description": "View authorized tenant configuration metadata and masked values.",
    },
    {
        "code": "config.manage",
        "name": "Manage tenant configuration",
        "module": "config",
        "action": "manage",
        "description": "Create versioned tenant configuration values.",
    },
    {
        "code": "config.approve",
        "name": "Approve configuration",
        "module": "config",
        "action": "approve",
        "description": "Approve configuration versions with creator/approver separation.",
    },
    {
        "code": "config.rollback",
        "name": "Rollback configuration",
        "module": "config",
        "action": "rollback",
        "description": "Create a new configuration version from authorized history.",
    },
    {
        "code": "config.system.manage",
        "name": "Manage system configuration",
        "module": "config",
        "action": "system.manage",
        "description": "Access restricted system-scope configuration versions.",
    },
    {
        "code": "products.lifecycle.view",
        "name": "View product lifecycle reviews",
        "module": "products",
        "action": "lifecycle.view",
        "description": "View tenant and data-scope filtered lifecycle reviews and decisions.",
    },
    {
        "code": "products.lifecycle.evaluate",
        "name": "Evaluate product lifecycle",
        "module": "products",
        "action": "lifecycle.evaluate",
        "description": "Generate mock product lifecycle recommendations.",
    },
    {
        "code": "products.lifecycle.confirm",
        "name": "Confirm product lifecycle reviews",
        "module": "products",
        "action": "lifecycle.confirm",
        "description": "Confirm or reject standard lifecycle recommendations.",
    },
    {
        "code": "products.lifecycle.high_risk_confirm",
        "name": "Confirm high-risk lifecycle reviews",
        "module": "products",
        "action": "lifecycle.high_risk_confirm",
        "description": "Confirm clearance, stopped, or archived lifecycle recommendations.",
    },
    {
        "code": "replenishment.view",
        "name": "View replenishment recommendations",
        "module": "replenishment",
        "action": "view",
        "description": "View tenant and data-scope filtered replenishment recommendations.",
    },
    {
        "code": "replenishment.evaluate",
        "name": "Evaluate replenishment recommendations",
        "module": "replenishment",
        "action": "evaluate",
        "description": "Generate mock replenishment recommendations without creating purchase orders.",
    },
    {
        "code": "replenishment.review",
        "name": "Review replenishment recommendations",
        "module": "replenishment",
        "action": "review",
        "description": "Accept or reject recommendations without executing procurement.",
    },
    {
        "code": "alerts.view",
        "name": "View operational alerts",
        "module": "alerts",
        "action": "view",
        "description": "View tenant and data-scope filtered operational alerts.",
    },
    {
        "code": "alerts.evaluate",
        "name": "Evaluate operational alerts",
        "module": "alerts",
        "action": "evaluate",
        "description": "Run mock tenant-scoped inventory alert evaluations.",
    },
    {
        "code": "alerts.manage",
        "name": "Manage operational alerts",
        "module": "alerts",
        "action": "manage",
        "description": "Assign, silence, handle, and close tenant-scoped operational alerts.",
    },
    {
        "code": "analytics.view",
        "name": "View analytics",
        "module": "analytics",
        "action": "view",
        "description": "View tenant-scoped metric definitions and read-only BI aggregates.",
    },
    {
        "code": "analytics.calculate",
        "name": "Calculate analytics",
        "module": "analytics",
        "action": "calculate",
        "description": "Run tenant-scoped mock BI metric aggregation.",
    },
    {
        "code": "analytics.manage",
        "name": "Manage analytics definitions",
        "module": "analytics",
        "action": "manage",
        "description": "Create audited versions of tenant-scoped analytics metric definitions.",
    },
    {
        "code": "sales_management.view",
        "name": "查看销售总览",
        "module": "sales_management",
        "action": "view",
        "description": "查看当前租户和数据范围内的销售总览指标。",
    },
    {
        "code": "sales_management.orders.view",
        "name": "查看销售订单",
        "module": "sales_management",
        "action": "orders.view",
        "description": "查看当前租户和数据范围内的销售订单及明细。",
    },
    {
        "code": "sales_management.returns.view",
        "name": "查看订单售后",
        "module": "sales_management",
        "action": "returns.view",
        "description": "查看当前租户和数据范围内的退款、退货及取消记录。",
    },
    {
        "code": "sales_management.stores.view",
        "name": "查看门店销售",
        "module": "sales_management",
        "action": "stores.view",
        "description": "查看当前租户和数据范围内的门店销售表现。",
    },
    {
        "code": "sales_management.skus.view",
        "name": "查看 SKU 销售",
        "module": "sales_management",
        "action": "skus.view",
        "description": "查看当前租户和数据范围内的 SKU 销售表现。",
    },
    {
        "code": "sales_management.export",
        "name": "导出销售明细",
        "module": "sales_management",
        "action": "export",
        "description": "按当前租户、角色和数据范围申请销售数据导出。",
    },
    {
        "code": "sales_management.data_quality.view",
        "name": "查看销售数据质量",
        "module": "sales_management",
        "action": "data_quality.view",
        "description": "查看销售同步新鲜度、失败、重复和映射质量问题。",
    },
    {
        "code": "sales_management.sync.view",
        "name": "查看销售数据同步",
        "module": "sales_management",
        "action": "sync.view",
        "description": "查看销售数据来源、同步运行和同步水位信息。",
    },
    {
        "code": "finance.view",
        "name": "View finance data",
        "module": "finance",
        "action": "view",
        "description": "View finance statements, withdrawals, receipts, matches, and exceptions.",
    },
    {
        "code": "finance.export",
        "name": "Export finance data",
        "module": "finance",
        "action": "export",
        "description": "Export authorized finance data.",
    },
    {
        "code": "finance.import",
        "name": "Import finance data",
        "module": "finance",
        "action": "import",
        "description": "Import authorized finance data, including phase 2 demo fixtures.",
    },
    {
        "code": "finance.reconcile",
        "name": "Reconcile finance data",
        "module": "finance",
        "action": "reconcile",
        "description": "Run and review finance reconciliation suggestions.",
    },
    {
        "code": "finance.exception.handle",
        "name": "Handle finance exceptions",
        "module": "finance",
        "action": "exception.handle",
        "description": "Handle finance reconciliation exceptions.",
    },
    {
        "code": "integrations.view",
        "name": "View integrations",
        "module": "integrations",
        "action": "view",
        "description": "View integration configuration metadata and synchronization runs.",
    },
    {
        "code": "integrations.manage",
        "name": "Manage integrations",
        "module": "integrations",
        "action": "manage",
        "description": "Create, update, verify, or disable integration configurations and jobs.",
    },
    {
        "code": "integrations.rotate",
        "name": "Rotate integration credentials",
        "module": "integrations",
        "action": "rotate",
        "description": "Rotate encrypted integration credentials.",
    },
    {
        "code": "integrations.run",
        "name": "Run integration synchronization",
        "module": "integrations",
        "action": "run",
        "description": "Run phase 2 mock integration synchronization jobs.",
    },
    {
        "code": "integrations.run_live_readonly",
        "name": "Run live readonly synchronization",
        "module": "integrations",
        "action": "run_live_readonly",
        "description": "Queue an approved production readonly synchronization job.",
    },
    *(
        {
            "code": f"integrations.{suffix}",
            "name": name,
            "module": "integrations",
            "action": suffix,
            "description": description,
        }
        for suffix, name, description in (
            ("store.view", "View marketplace store authorizations", "View tenant-scoped store authorization metadata."),
            ("store.authorize", "Authorize marketplace stores", "Create a controlled marketplace store authorization."),
            ("store.revoke", "Revoke marketplace store authorizations", "Revoke a store authorization with an audit record."),
            ("store.sync", "Synchronize marketplace stores", "Request an approved store synchronization action."),
            ("store.retry", "Retry marketplace store operations", "Retry a failed marketplace store operation."),
            (
                "store_mapping.view",
                "查看店铺平台关联",
                "查看当前租户店铺与平台店铺身份的映射关系、状态和验证信息。",
            ),
            (
                "store_mapping.manage",
                "维护店铺平台关联",
                "创建、更新或停用当前租户店铺与平台店铺身份的映射关系。",
            ),
            (
                "product_mapping.view",
                "查看商品 SKU 映射",
                "查看当前租户平台商品变体与内部 SKU 的映射决策及状态。",
            ),
            (
                "product_mapping.manage",
                "维护商品 SKU 映射建议",
                "创建商品映射建议、更新建议或停用平台商品映射。",
            ),
            (
                "product_mapping.confirm",
                "确认商品 SKU 映射",
                "人工确认平台商品变体与内部 SKU 的映射，并记录确认审计。",
            ),
            (
                "warehouse.view",
                "查看仓库 API 授权",
                "查看当前租户仓库与库存 API 接入配置的脱敏授权关系；不读取或导出凭据。",
            ),
            (
                "warehouse.authorize",
                "绑定仓库 API 配置",
                "将当前租户已托管且通过校验的库存 API 配置绑定到仓库；不接收或回显原始凭据。",
            ),
            (
                "warehouse.revoke",
                "解除仓库 API 绑定",
                "撤销当前租户仓库的库存 API 授权绑定并记录审计；不删除接入配置或凭据。",
            ),
            ("credential.rotate", "轮换 API/WMS 凭据", "只轮换 API/WMS 连接器的受控凭据引用或密钥版本，不读取、导出原始凭据；不授予连接配置创建、更新、验证或停用权限。"),
            ("config.view", "查看 API/WMS 连接配置", "查看当前租户的实际连接器配置元数据和脱敏状态；不读取或导出凭据，也不代表拥有创建、更新、验证或停用权限。"),
            ("config.create", "创建 API/WMS 连接配置", "为当前租户创建实际连接器配置草稿并登记服务商连接信息；不授予更新、验证、停用或凭据轮换权限。"),
            ("config.update", "更新 API/WMS 连接配置", "更新当前租户已授权的实际连接器非敏感配置；不改变仓储业务分类，不读取凭据，也不授予验证、停用或凭据轮换权限。"),
            ("config.verify", "验证 API/WMS 连接配置", "对当前租户的实际连接器配置执行受控连接验证并记录结果；不授予修改配置、停用连接或轮换凭据权限。"),
            ("config.disable", "停用 API/WMS 连接配置", "停用当前租户的实际连接器配置并阻止后续接入任务使用；不删除平台档案、不清理凭据，也不授予凭据轮换权限。"),
            ("credential.clear", "Clear API platform credentials", "Revoke and clear custody references after confirmation."),
            ("audit.view", "View integration audit logs", "View redacted tenant-scoped integration audit records."),
        )
    ),
    {
        "code": "suppliers.performance.view",
        "name": "View supplier performance",
        "module": "suppliers",
        "action": "performance.view",
        "description": "View supplier performance within the assigned data scope.",
    },
    {
        "code": "suppliers.performance.calculate",
        "name": "Calculate supplier performance",
        "module": "suppliers",
        "action": "performance.calculate",
        "description": "Calculate phase 2 mock supplier performance snapshots.",
    },
    {
        "code": "products.status.view",
        "name": "View product status",
        "module": "products",
        "action": "status.view",
        "description": "View product status recommendations and transitions.",
    },
    {
        "code": "products.status.evaluate",
        "name": "Evaluate product status",
        "module": "products",
        "action": "status.evaluate",
        "description": "Generate product status recommendations from phase 2 mock metrics.",
    },
    {
        "code": "products.status.confirm",
        "name": "Confirm product status",
        "module": "products",
        "action": "status.confirm",
        "description": "Confirm or reject standard product status recommendations.",
    },
    {
        "code": "products.status.high_risk_confirm",
        "name": "Confirm high-risk product status",
        "module": "products",
        "action": "status.high_risk_confirm",
        "description": "Confirm clearance, stopped, or archived product status recommendations.",
    },
    {
        "code": "system.organization.view",
        "name": "View organization directory",
        "module": "system",
        "action": "organization.view",
        "description": "View tenant-scoped departments and organization structure.",
    },
    {
        "code": "system.organization.manage",
        "name": "Manage organization directory",
        "module": "system",
        "action": "organization.manage",
        "description": "Create and update tenant-scoped departments.",
    },
    {
        "code": "system.users.view",
        "name": "View user directory",
        "module": "system",
        "action": "users.view",
        "description": "View masked tenant-scoped user account metadata.",
    },
    {
        "code": "system.users.manage",
        "name": "Manage user directory",
        "module": "system",
        "action": "users.manage",
        "description": "Create, activate, deactivate, and assign roles to tenant users.",
    },
    {
        "code": "system.roles.view",
        "name": "View roles and permissions",
        "module": "system",
        "action": "roles.view",
        "description": "View tenant roles, permission catalog, and data scopes.",
    },
    {
        "code": "system.roles.manage",
        "name": "Manage roles and permissions",
        "module": "system",
        "action": "roles.manage",
        "description": "Create roles and update tenant role permissions and data scopes.",
    },
    {
        "code": "masterdata.view",
        "name": "查看基础档案与连接器识别",
        "module": "masterdata",
        "action": "view",
        "description": "查看当前租户的平台、站点、店铺、仓库和供应商基础档案，以及仓储业务分类、服务商名称和连接器识别结果；不包含实际连接器配置或凭据内容。",
    },
    {
        "code": "masterdata.manage",
        "name": "维护基础档案与服务商标识",
        "module": "masterdata",
        "action": "manage",
        "description": "创建、更新、启停当前租户的平台、站点、店铺、仓库和供应商基础档案，并维护仓储业务分类与服务商识别信息；不授予实际连接器配置或凭据轮换操作，分别需要 integrations.config.* 和 integrations.credential.rotate。",
    },
    {
        "code": "masterdata.settings.view",
        "name": "查看基础档案设置",
        "module": "masterdata",
        "action": "settings.view",
        "description": "查看当前租户的基础档案选项设置。",
    },
    {
        "code": "masterdata.settings.manage",
        "name": "维护基础档案设置",
        "module": "masterdata",
        "action": "settings.manage",
        "description": "维护当前租户的基础档案选项设置。",
    },
    {
        "code": "influencers.requirements.submit",
        "name": "提交达人模块需求反馈",
        "module": "influencers",
        "action": "requirements.submit",
        "description": "Submit feedback and view your own requests.",
    },
    {
        "code": "influencers.requirements.review",
        "name": "汇总查看达人模块需求反馈",
        "module": "influencers",
        "action": "requirements.review",
        "description": "Review requests within the current tenant.",
    },
    {
        "code": "influencers.view",
        "name": "View influencers",
        "module": "influencers",
        "action": "view",
        "description": "View tenant-scoped influencer profiles and masked contact details.",
    },
    {
        "code": "influencers.manage",
        "name": "Manage influencers",
        "module": "influencers",
        "action": "manage",
        "description": "Create, update, activate, and deactivate tenant-scoped influencer profiles.",
    },
    {
        "code": "influencers.outreach.view", "name": "View outreach tasks",
        "module": "influencers", "action": "outreach.view",
        "description": "View tenant-scoped influencer outreach tasks.",
    },
    {
        "code": "influencers.outreach.manage", "name": "Manage outreach tasks",
        "module": "influencers", "action": "outreach.manage",
        "description": "Create and transition audited tenant-scoped outreach tasks.",
    },
    {
        "code": "influencers.fulfillment.view", "name": "View sample fulfillment",
        "module": "influencers", "action": "fulfillment.view",
        "description": "View tenant-scoped sample fulfillment records.",
    },
    {
        "code": "influencers.fulfillment.manage", "name": "Manage sample fulfillment",
        "module": "influencers", "action": "fulfillment.manage",
        "description": "Create idempotent sample requests and transition fulfillment status.",
    },
    {
        "code": "influencers.catalog.view", "name": "View influencer product prices",
        "module": "influencers", "action": "catalog.view",
        "description": "Query tenant, store and site scoped SKU price snapshots.",
    },
    {
        "code": "security.operations.view",
        "name": "View security operations",
        "module": "security",
        "action": "operations.view",
        "description": "View masked credential metadata and tenant operation audit summaries.",
    },
    {
        "code": "audit.operation_logs.view",
        "name": "View operation audit logs",
        "module": "audit",
        "action": "operation_logs.view",
        "description": "View redacted operation logs within the tenant and assigned data scope.",
    },
    {
        "code": "audit.operation_logs.export",
        "name": "Export operation audit logs",
        "module": "audit",
        "action": "operation_logs.export",
        "description": "Export redacted operation-log metadata within the tenant and assigned data scope.",
    },
    {
        "code": "governance.api.view", "name": "View API contracts", "module": "governance",
        "action": "api.view", "description": "View tenant and data-scope filtered API contracts.",
    },
    {
        "code": "governance.api.check", "name": "Check API contracts", "module": "governance",
        "action": "api.check", "description": "Run fixed dry-run API contract checks without business writes.",
    },
    {
        "code": "governance.assistants.view", "name": "View assistant governance", "module": "governance",
        "action": "assistants.view", "description": "View assistant capability and safety definitions.",
    },
    {
        "code": "governance.assistants.evaluate", "name": "Evaluate assistant definitions", "module": "governance",
        "action": "assistants.evaluate", "description": "Run fixed assistant governance dry-runs without tool execution.",
    },
    {
        "code": "pilot.readiness.view", "name": "View pilot readiness", "module": "pilot",
        "action": "readiness.view", "description": "View controlled pilot readiness evidence.",
    },
    {
        "code": "pilot.topology.view", "name": "View pilot topology", "module": "pilot",
        "action": "topology.view", "description": "View masked controlled-pilot topology metadata.",
    },
    {
        "code": "pilot.topology.verify", "name": "Verify pilot topology", "module": "pilot",
        "action": "topology.verify", "description": "Run fixed topology dry-run validation without remote execution.",
    },
    {
        "code": "pilot.performance.view", "name": "View pilot performance", "module": "pilot",
        "action": "performance.view", "description": "View scoped pilot performance records without external execution.",
    },
    {
        "code": "pilot.performance.plan", "name": "Plan pilot performance", "module": "pilot",
        "action": "performance.plan", "description": "Plan scoped pilot performance records without external execution.",
    },
    {
        "code": "pilot.performance.review", "name": "Review pilot performance", "module": "pilot",
        "action": "performance.review", "description": "Review scoped pilot performance records without external execution.",
    },
    {
        "code": "pilot.performance.record", "name": "Record pilot performance", "module": "pilot",
        "action": "performance.record", "description": "Record scoped pilot performance records without external execution.",
    },
    {
        "code": "pilot.performance.execute", "name": "Execute pilot performance", "module": "pilot",
        "action": "performance.execute", "description": "Execute approved pilot performance runs through the allow-listed runner.",
    },
    {
        "code": "pilot.performance.cancel", "name": "Cancel pilot performance", "module": "pilot",
        "action": "performance.cancel", "description": "Cancel scoped pilot performance records without external execution.",
    },
    {
        "code": "pilot.recovery.view", "name": "View recovery plans", "module": "pilot",
        "action": "recovery.view", "description": "View authorized recovery plans and drill evidence.",
    },
    {
        "code": "pilot.recovery.plan", "name": "Plan recovery drills", "module": "pilot",
        "action": "recovery.plan", "description": "Create and submit recovery plans without executing infrastructure commands.",
    },
    {
        "code": "pilot.recovery.review", "name": "Review recovery plans", "module": "pilot",
        "action": "recovery.review", "description": "Approve or reject recovery plans with separation of duties.",
    },
    {
        "code": "pilot.recovery.record", "name": "Record recovery evidence", "module": "pilot",
        "action": "recovery.record", "description": "Record externally performed recovery drill outcomes.",
    },
    {
        "code": "pilot.recovery.execute", "name": "Execute recovery drills", "module": "pilot",
        "action": "recovery.execute", "description": "Execute approved recovery plans through the allow-listed runner.",
    },
    {
        "code": "pilot.release.view", "name": "View release plans", "module": "pilot",
        "action": "release.view", "description": "View authorized controlled-pilot release plans.",
    },
    {
        "code": "pilot.release.plan", "name": "Plan pilot releases", "module": "pilot",
        "action": "release.plan", "description": "Create release plans without performing deployment.",
    },
    {
        "code": "pilot.release.review", "name": "Review pilot releases", "module": "pilot",
        "action": "release.review", "description": "Approve or reject controlled-pilot release plans.",
    },
    {
        "code": "pilot.release.record", "name": "Record release evidence", "module": "pilot",
        "action": "release.record", "description": "Record externally performed release outcomes.",
    },
    {
        "code": "pilot.release.execute", "name": "Execute pilot releases", "module": "pilot",
        "action": "release.execute", "description": "Deploy approved pilot releases through the allow-listed runner.",
    },
    {
        "code": "pilot.release.rollback", "name": "Review and record rollback", "module": "pilot",
        "action": "release.rollback", "description": "Approve and record externally performed rollback outcomes.",
    },
    {
        "code": "pilot.release.rollback.execute", "name": "Execute pilot rollbacks", "module": "pilot",
        "action": "release.rollback.execute", "description": "Roll back approved pilot releases through the allow-listed runner.",
    },
    {
        "code": "pilot.capacity.view", "name": "View pilot capacity", "module": "pilot",
        "action": "capacity.view", "description": "View tenant and scope filtered capacity observations.",
    },
    {
        "code": "pilot.control.view", "name": "View pilot control room", "module": "pilot",
        "action": "control.view", "description": "View masked production-pilot readiness evidence.",
    },
    {
        "code": "pilot.security_review.view", "name": "View pilot security reviews", "module": "pilot",
        "action": "security_review.view", "description": "View scoped security review evidence.",
    },
    {
        "code": "pilot.security_review.plan", "name": "Plan pilot security reviews", "module": "pilot",
        "action": "security_review.plan", "description": "Create and submit scoped security reviews.",
    },
    {
        "code": "pilot.security_review.review", "name": "Review pilot security reviews", "module": "pilot",
        "action": "security_review.review", "description": "Approve or reject security reviews with separation of duties.",
    },
    # Global listing workbench permissions.  Legacy profile/template codes are
    # retained and accepted by the listings permission adapters.
    {
        "code": "listings.workbench.view", "name": "查看全球刊登工作台", "module": "listings",
        "action": "workbench.view", "description": "查看租户范围内的全球刊登商品、店铺和模板选择器。",
    },
    {
        "code": "listings.workbench.manage", "name": "管理全球刊登工作台", "module": "listings",
        "action": "workbench.manage", "description": "批量生成租户范围内的刊登草稿。",
    },
    {
        "code": "listings.mapping.view", "name": "查看平台类目与属性映射", "module": "listings",
        "action": "mapping.view", "description": "查看租户范围内的平台类目及商品属性映射。",
    },
    {
        "code": "listings.mapping.manage", "name": "维护平台类目与属性映射", "module": "listings",
        "action": "mapping.manage", "description": "维护租户范围内的平台类目及商品属性映射。",
    },
    {
        "code": "listings.task.view", "name": "查看刊登任务与日志", "module": "listings",
        "action": "task.view", "description": "查看刊登任务、步骤日志和异常。",
    },
    {
        "code": "listings.task.manage", "name": "管理刊登任务", "module": "listings",
        "action": "task.manage", "description": "发起、重试或记录刊登执行任务；不代表已接通外部平台。",
    },
    {
        "code": "listings.publish.production", "name": "确认生产刊登", "module": "listings",
        "action": "publish.production", "description": "二次确认生产模式的刊登任务。",
    },
    *(
        {
            "code": f"pilot.{resource}.{action}",
            "name": f"{action.title()} pilot {resource.replace('_', ' ')}",
            "module": "pilot",
            "action": f"{resource}.{action}",
            "description": f"{action.title()} scoped pilot {resource.replace('_', ' ')} records without external execution.",
        }
        for resource, actions in (
            ("verification", ("view", "plan", "review", "record", "cancel")),
            ("performance", ("view", "plan", "review", "record", "cancel")),
            ("entry", ("view", "plan", "review")),
        )
        for action in actions
    ),
)


MENU_PERMISSION_DEFINITIONS = (
    {
        "code": "menu.system.tenants.view",
        "name": "查看租户管理",
        "module": "system",
        "action": "tenants.view",
        "description": "查看平台租户目录并进入目标租户的权限配置。",
        "permission_type": "menu",
        "metadata": {"path": "/system/tenants", "resource": "tenants"},
    },
    {
        "code": "menu.system.organization.view",
        "name": "查看组织架构菜单",
        "module": "system",
        "action": "organization.view",
        "description": "显示系统管理中的组织架构入口。",
        "permission_type": "menu",
        "metadata": {"path": "/system/departments", "resource": "departments"},
    },
    {
        "code": "menu.system.users.view",
        "name": "查看用户目录菜单",
        "module": "system",
        "action": "users.view",
        "description": "显示系统管理中的用户目录入口。",
        "permission_type": "menu",
        "metadata": {"path": "/system/users", "resource": "users"},
    },
    {
        "code": "menu.system.roles.view",
        "name": "查看角色权限菜单",
        "module": "system",
        "action": "roles.view",
        "description": "显示系统管理中的角色权限入口。",
        "permission_type": "menu",
        "metadata": {"path": "/system/roles", "resource": "roles"},
    },
    {
        "code": "menu.system.security_operations.view",
        "name": "查看安全运维菜单",
        "module": "system",
        "action": "security_operations.view",
        "description": "显示系统管理中的安全运维入口。",
        "permission_type": "menu",
        "metadata": {"path": "/system/security-operations", "resource": "security_operations"},
    },
)

FIELD_PERMISSION_DEFINITIONS = (
    {
        "code": "field.system.users.full_name.view",
        "name": "查看用户姓名字段",
        "module": "system",
        "action": "users.full_name.view",
        "description": "显示用户目录中的姓名字段；不影响敏感字段脱敏。",
        "permission_type": "field",
        "metadata": {"resource": "users", "field": "full_name", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.users.department.view",
        "name": "查看用户部门字段",
        "module": "system",
        "action": "users.department.view",
        "description": "显示用户目录中的部门字段。",
        "permission_type": "field",
        "metadata": {"resource": "users", "field": "department_name", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.users.roles.view",
        "name": "查看用户角色字段",
        "module": "system",
        "action": "users.roles.view",
        "description": "显示用户目录中的角色绑定字段。",
        "permission_type": "field",
        "metadata": {"resource": "users", "field": "roles", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.users.status.view",
        "name": "查看用户状态字段",
        "module": "system",
        "action": "users.status.view",
        "description": "显示用户目录中的启用状态字段。",
        "permission_type": "field",
        "metadata": {"resource": "users", "field": "is_active", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.tenants.name.view",
        "name": "查看租户名称字段",
        "module": "system",
        "action": "tenants.name.view",
        "description": "显示租户管理中的租户名称。",
        "permission_type": "field",
        "metadata": {"resource": "tenants", "field": "name", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.tenants.code.view",
        "name": "查看租户编码字段",
        "module": "system",
        "action": "tenants.code.view",
        "description": "显示租户管理中的租户编码。",
        "permission_type": "field",
        "metadata": {"resource": "tenants", "field": "code", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.tenants.status.view",
        "name": "查看租户状态字段",
        "module": "system",
        "action": "tenants.status.view",
        "description": "显示租户管理中的状态。",
        "permission_type": "field",
        "metadata": {"resource": "tenants", "field": "status", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.roles.name.view",
        "name": "查看角色名称字段",
        "module": "system",
        "action": "roles.name.view",
        "description": "显示角色管理中的角色名称。",
        "permission_type": "field",
        "metadata": {"resource": "roles", "field": "name", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.roles.code.view",
        "name": "查看角色编码字段",
        "module": "system",
        "action": "roles.code.view",
        "description": "显示角色管理中的角色编码。",
        "permission_type": "field",
        "metadata": {"resource": "roles", "field": "code", "operation": "view", "sensitive": False},
    },
    {
        "code": "field.system.roles.status.view",
        "name": "查看角色状态字段",
        "module": "system",
        "action": "roles.status.view",
        "description": "显示角色管理中的角色状态。",
        "permission_type": "field",
        "metadata": {"resource": "roles", "field": "status", "operation": "view", "sensitive": False},
    },
)


# ``MENU_PERMISSION_DEFINITIONS`` is retained as the migration-era baseline
# for backwards compatibility.  New menu entries must not be added here: the
# frontend sidebar declaration is the auditable menu registration source and
# is loaded by ``runtime_permission_definitions`` below.  Keeping the static
# tuple available also lets historical migrations and package consumers import
# the catalog without executing JavaScript during Django app startup.
INVENTORY_ACTION_PERMISSION_DEFINITIONS = (
    {
        "code": "inventory.settings.manage", "name": "维护库存自动提醒设置",
        "module": "sales_management", "action": "settings.manage",
        "permission_type": "action", "description": "维护库存自动提醒设置",
        "metadata": {"path": "/inventory/settings", "route": "/inventory/settings",
                     "resource": "inventory_settings", "parent": "库存管理",
                     "action_codes": [], "source": "frontend/src/router/menu.js", "status": "active"},
    },
    {
        "code": "inventory.followup.manage", "name": "管理库存处理跟踪",
        "module": "inventory", "action": "followup.manage", "permission_type": "action",
        "description": "在当前租户及库存数据范围内登记和更新库存处理跟踪。", "metadata": {},
    },
    {
        "code": "inventory.lot.manage", "name": "管理真实库存批次证据",
        "module": "inventory", "action": "lot.manage", "permission_type": "action",
        "description": "提交经核对的仓库SKU完整批次余额证据", "metadata": {},
    },
)
BASE_PERMISSION_DEFINITIONS = PERMISSION_DEFINITIONS + FIELD_PERMISSION_DEFINITIONS + INVENTORY_ACTION_PERMISSION_DEFINITIONS
ALL_PERMISSION_DEFINITIONS = PERMISSION_DEFINITIONS + MENU_PERMISSION_DEFINITIONS + FIELD_PERMISSION_DEFINITIONS


@lru_cache(maxsize=1)
def _load_runtime_menu_definitions():
    from .menu_registry import load_menu_permission_definitions

    return tuple(load_menu_permission_definitions())


def clear_runtime_permission_cache():
    """Clear the process-local menu snapshot after a source reload in tests."""
    _load_runtime_menu_definitions.cache_clear()


def runtime_permission_definitions(menu_definitions=None):
    """Return the current application catalog with menus from the frontend.

    Action and field permissions remain Python-owned and therefore preserve
    the existing API/data contracts.  Menu permissions are intentionally
    loaded from ``frontend/src/router/menu.js`` so adding or renaming a route
    cannot silently leave the administrator permission matrix stale.  The
    optional argument is useful for tests and release tooling that already
    loaded the source registry; omitting it performs the normal lazy load.
    """
    if menu_definitions is None:
        menu_definitions = _load_runtime_menu_definitions()
    import json
    from pathlib import Path
    legacy = json.loads(Path(__file__).with_name("legacy_permission_catalog.json").read_text(encoding="utf-8"))["permissions"]
    merged = []
    by_code = {}
    for definition in (*tuple(legacy), *BASE_PERMISSION_DEFINITIONS, *tuple(menu_definitions or ())):
        code = definition.get("code")
        if not code:
            continue
        # A source declaration wins over a legacy row with the same stable
        # code.  This keeps explicit menu metadata (path/name/status) current
        # while action/field codes continue to use their Python catalog.
        if code in by_code:
            merged[by_code[code]] = definition
            continue
        by_code[code] = len(merged)
        merged.append(definition)
    return tuple(merged)


def permission_defaults(definition):
    return {key: value for key, value in definition.items() if key != "code"}


# ``Permission.name`` predates the Chinese administration UI and a number of
# migration increments still seed English names.  Keep the API/code contract
# stable, while exposing one canonical Chinese label for the permission
# matrix.  Codes that are added by a later increment can use the deterministic
# fallback in ``permission_display_name`` until their product label is added.
PERMISSION_DISPLAY_NAMES_ZH = {
    "feishu.view": "查看飞书协同",
    "feishu.connection.manage": "管理飞书连接",
    "feishu.identity.manage": "管理飞书身份",
    "feishu.notification.manage": "管理飞书通知",
    "feishu.report.manage": "管理飞书报表",
    "feishu.approval.manage": "管理飞书审批",
    "feishu.operations.view": "查看飞书运行记录",
    "feishu.operations.retry": "重试飞书失败任务",
    "products.research.view": "查看商品调研",
    "products.research.manage": "管理商品调研",
    "products.master.view": "查看商品主数据",
    "products.master.manage": "管理商品主数据",
    "products.master.freeze": "冻结商品编码",
    "products.category.view": "查看商品分类",
    "products.category.manage": "维护商品分类",
    "products.color.view": "查看颜色字典",
    "products.color.manage": "维护颜色字典",
    "products.attribute.view": "查看商品属性",
    "products.attribute.manage": "维护商品属性",
    "products.specification.view": "查看商品规格",
    "products.specification.manage": "维护商品规格",
    "products.bundle.view": "查看组合商品",
    "products.bundle.manage": "维护组合商品",
    "purchasing.orders.view": "查看采购订单",
    "purchasing.orders.manage": "管理采购订单",
    "workflow.approvals.view": "查看审批流程",
    "workflow.approvals.submit": "提交审批流程",
    "workflow.approvals.review": "审核审批流程",
    "workflow.approvals.withdraw": "撤回审批流程",
    "workflow.exceptions.view": "查看流程异常",
    "workflow.exceptions.manage": "处理流程异常",
    "workflow.collaboration.view": "查看协同反馈",
    "workflow.collaboration.confirm": "确认协同反馈",
    "rpa.tasks.view": "查看 RPA 任务",
    "rpa.tasks.manage": "管理 RPA 任务",
    "rpa.devices.view": "查看 RPA 设备",
    "rpa.devices.dry_run": "执行 RPA 演练",
    "rpa.stability.view": "查看 RPA 稳定性",
    "reports.view": "查看报表目录",
    "reports.export": "导出报表",
    "reports.download": "下载报表",
    "config.view": "查看系统配置",
    "config.manage": "管理系统配置",
    "config.approve": "审批系统配置",
    "config.rollback": "回滚系统配置",
    "config.system.manage": "管理系统级配置",
    "products.lifecycle.view": "查看商品生命周期",
    "products.lifecycle.evaluate": "评估商品生命周期",
    "products.lifecycle.confirm": "确认商品生命周期",
    "products.lifecycle.high_risk_confirm": "确认高风险生命周期",
    "replenishment.view": "查看补货建议",
    "replenishment.evaluate": "评估补货建议",
    "replenishment.review": "审核补货建议",
    "alerts.view": "查看运营预警",
    "alerts.evaluate": "评估运营预警",
    "alerts.manage": "管理运营预警",
    "analytics.view": "查看分析数据",
    "analytics.calculate": "计算分析数据",
    "analytics.manage": "管理分析定义",
    "sales_management.view": "查看销售总览",
    "sales_management.orders.view": "查看销售订单",
    "sales_management.returns.view": "查看订单售后",
    "sales_management.stores.view": "查看门店销售",
    "sales_management.skus.view": "查看 SKU 销售",
    "sales_management.export": "导出销售明细",
    "sales_management.data_quality.view": "查看销售数据质量",
    "sales_management.sync.view": "查看销售数据同步",
    "finance.view": "查看财务数据",
    "finance.export": "导出财务数据",
    "finance.import": "导入财务数据",
    "finance.reconcile": "对账财务数据",
    "finance.exception.handle": "处理财务异常",
    "integrations.view": "查看集成配置",
    "integrations.manage": "管理集成配置",
    "integrations.rotate": "轮换集成凭据",
    "integrations.run": "运行集成同步",
    "integrations.run_live_readonly": "运行生产只读同步",
    "integrations.store.view": "查看平台店铺授权",
    "integrations.store.authorize": "授权平台店铺",
    "integrations.store.revoke": "撤销平台店铺授权",
    "integrations.store.sync": "同步平台店铺",
    "integrations.store.retry": "重试平台店铺操作",
    "integrations.store_mapping.view": "查看店铺平台关联",
    "integrations.store_mapping.manage": "维护店铺平台关联",
    "integrations.product_mapping.view": "查看商品 SKU 映射",
    "integrations.product_mapping.manage": "维护商品 SKU 映射建议",
    "integrations.product_mapping.confirm": "确认商品 SKU 映射",
    "integrations.warehouse.view": "查看仓库 API 授权",
    "integrations.warehouse.authorize": "绑定仓库 API 配置",
    "integrations.warehouse.revoke": "解除仓库 API 绑定",
    "integrations.credential.rotate": "轮换 API/WMS 凭据",
    "integrations.config.view": "查看 API/WMS 连接配置",
    "integrations.config.create": "创建 API/WMS 连接配置",
    "integrations.config.update": "更新 API/WMS 连接配置",
    "integrations.config.verify": "验证 API/WMS 连接配置",
    "integrations.config.disable": "停用 API/WMS 连接配置",
    "integrations.credential.clear": "清理 API 平台凭据",
    "integrations.audit.view": "查看集成审计日志",
    "suppliers.performance.view": "查看供应商绩效",
    "suppliers.performance.calculate": "计算供应商绩效",
    "products.status.view": "查看商品状态",
    "products.status.evaluate": "评估商品状态",
    "products.status.confirm": "确认商品状态",
    "products.status.high_risk_confirm": "确认高风险商品状态",
    "system.organization.view": "查看组织架构",
    "system.organization.manage": "管理组织架构",
    "system.users.view": "查看用户目录",
    "system.users.manage": "管理用户目录",
    "system.roles.view": "查看角色与权限",
    "system.roles.manage": "管理角色与权限",
    "masterdata.view": "查看基础档案与连接器识别",
    "masterdata.manage": "维护基础档案与服务商标识",
    "masterdata.settings.view": "查看基础档案设置",
    "masterdata.settings.manage": "维护基础档案设置",
    "influencers.view": "查看达人目录",
    "influencers.manage": "管理达人目录",
    "influencers.outreach.view": "查看达人触达任务",
    "influencers.outreach.manage": "管理达人触达任务",
    "influencers.fulfillment.view": "查看样品履约",
    "influencers.fulfillment.manage": "管理样品履约",
    "influencers.catalog.view": "查看达人商品价格",
    "security.operations.view": "查看安全运维",
    "audit.operation_logs.view": "查看操作审计日志",
    "audit.operation_logs.export": "导出操作审计日志",
    "governance.api.view": "查看 API 合同",
    "governance.api.check": "检查 API 合同",
    "governance.assistants.view": "查看助手治理",
    "governance.assistants.evaluate": "评估助手定义",
    "pilot.readiness.view": "查看试点就绪度",
    "pilot.topology.view": "查看试点拓扑",
    "pilot.topology.verify": "验证试点拓扑",
    "pilot.performance.view": "查看试点性能",
    "pilot.performance.plan": "规划试点性能",
    "pilot.performance.review": "审核试点性能",
    "pilot.performance.record": "记录试点性能",
    "pilot.performance.execute": "执行试点性能",
    "pilot.performance.cancel": "取消试点性能",
    "pilot.recovery.view": "查看恢复计划",
    "pilot.recovery.plan": "规划恢复演练",
    "pilot.recovery.review": "审核恢复计划",
    "pilot.recovery.record": "记录恢复证据",
    "pilot.release.view": "查看发布计划",
    "pilot.release.plan": "规划试点发布",
    "pilot.release.review": "审核试点发布",
    "pilot.release.record": "记录发布证据",
    "pilot.release.execute": "执行试点发布",
    "pilot.release.rollback": "审核并记录回滚",
    "pilot.release.rollback.execute": "执行试点回滚",
    "pilot.capacity.view": "查看试点容量",
    "pilot.control.view": "查看试点控制台",
    "pilot.security_review.view": "查看试点安全评审",
    "pilot.security_review.plan": "规划试点安全评审",
    "pilot.security_review.review": "审核试点安全评审",
    "listings.workbench.view": "查看全球刊登工作台",
    "listings.workbench.manage": "管理全球刊登工作台",
    "listings.mapping.view": "查看平台类目与属性映射",
    "listings.mapping.manage": "维护平台类目与属性映射",
    "listings.task.view": "查看刊登任务与日志",
    "listings.task.manage": "管理刊登任务",
    "listings.publish.production": "确认生产刊登",
}


_PERMISSION_MODULE_NAMES_ZH = {
    "supply": "供应链协同",
    "feishu": "飞书协同",
    "products": "商品",
    "purchasing": "采购",
    "workflow": "流程",
    "rpa": "RPA",
    "reports": "报表",
    "config": "配置",
    "replenishment": "补货",
    "alerts": "预警",
    "analytics": "分析",
    "sales_management": "销售管理",
    "finance": "财务",
    "integrations": "集成",
    "suppliers": "供应商",
    "system": "系统",
    "masterdata": "基础档案",
    "influencers": "达人",
    "security": "安全",
    "audit": "审计",
    "governance": "治理",
    "pilot": "试点",
    "listings": "刊登",
}
_PERMISSION_ACTION_NAMES_ZH = {
    "view": "查看",
    "manage": "管理",
    "create": "创建",
    "update": "更新",
    "calculate": "计算",
    "evaluate": "评估",
    "review": "审核",
    "confirm": "确认",
    "submit": "提交",
    "withdraw": "撤回",
    "export": "导出",
    "import": "导入",
    "download": "下载",
    "run": "运行",
    "plan": "规划",
    "record": "记录",
    "verify": "验证",
    "cancel": "取消",
    "rollback": "回滚",
    "rotate": "轮换",
    "freeze": "冻结",
    "handle": "处理",
    "dry_run": "执行演练",
}
_PERMISSION_RESOURCE_NAMES_ZH = {
    "research": "商品调研",
    "master": "商品主数据",
    "orders": "采购订单",
    "approvals": "审批流程",
    "exceptions": "流程异常",
    "collaboration": "协同反馈",
    "tasks": "任务",
    "devices": "设备",
    "stability": "稳定性",
    "roles": "角色与权限",
    "users": "用户目录",
    "organization": "组织架构",
    "readiness": "试点就绪度",
    "topology": "试点拓扑",
    "recovery": "恢复计划",
    "release": "试点发布",
    "capacity": "试点容量",
    "control": "试点控制台",
    "security_review": "试点安全评审",
    "verification": "验证运行",
    "performance": "性能运行",
    "entry": "准入决策",
}


def permission_display_name(code, fallback=""):
    """Return a stable Chinese label without changing the permission code."""
    if code in PERMISSION_DISPLAY_NAMES_ZH:
        return PERMISSION_DISPLAY_NAMES_ZH[code]
    if fallback and any("\u4e00" <= char <= "\u9fff" for char in str(fallback)):
        return fallback

    parts = str(code or "").split(".")
    action = parts[-1] if parts else ""
    resource = parts[-2] if len(parts) > 1 else ""
    module = parts[0] if parts else ""
    action_label = _PERMISSION_ACTION_NAMES_ZH.get(action, "配置")
    resource_label = _PERMISSION_RESOURCE_NAMES_ZH.get(resource, resource.replace("_", " "))
    module_label = _PERMISSION_MODULE_NAMES_ZH.get(module, module)
    if resource_label:
        return f"{action_label}{resource_label}"
    return f"{action_label}{module_label}"
