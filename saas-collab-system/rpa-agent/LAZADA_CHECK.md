# Lazada 闪购核对执行端

此版本每次领取一条只读核对任务。只读取店铺闪购列表和详情，不提交、暂停或激活活动。网页需使用简体中文。已验证菲律宾站。

## 接入

1. SaaS 端使用已绑定到本租户的演练模式 RPA 账号。站斧按现有自动化方式启动，店铺已登录。
2. Windows 执行环境需要 Python、requests、Playwright 及现有的 zhanfu_healthcheck.py。通过受控运行环境注入 SAAS_ORIGIN 和 SAAS_RPA_ACCESS_TOKEN，前者为 HTTPS 站点根地址，后者为执行端账号的有效访问令牌。不要写入代码、参数或日志。
3. 在「平台活动 → Lazada → 店内闪购」选择活动，点击「站斧核对」。需要闪购查看和执行权限。
4. 在受控执行环境运行以下示例。店铺编码与站斧名称必须指向同一店铺，脚本目录应来自可信本地安装。

```powershell
python -B rpa-agent/agents/lazada_flash_check.py --store EXAMPLE --shop "示例店铺" --helper-dir "C:\Example\helpers"
```

5. 在「站斧核对记录」查看下发时的 API 数据与站斧反馈。reported 表示反馈完成，是否一致以 SaaS 核对记录为准。empty 表示当前店铺暂无待领取任务。出现失败或回传超时时先核对任务状态。

## 发布范围

补丁相对于本次工作目录的 cloud-reference 生成。平台活动页基线按线上编译资源与本地 Vue 文件还原，合并时请保留线上资源映射与其他平台入口。上线前须在目标分支验证打包及路由，应用 flash_sales 0007_lazada_rule 迁移，并通过绑定的演练账号验证 HTTPS 领取和回传。此次未部署常驻进程或开放生产写入。
