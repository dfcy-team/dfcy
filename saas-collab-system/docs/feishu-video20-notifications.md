# 视频生产台（20 号机）接入 SaaS 飞书本人通知

**交付状态：开发联调版。未确认生产上线、未签发正式程序凭据、未真实试发。** 先用模拟数据开发，等 SaaS 通知正式版本、程序身份和本人绑定就绪后，先做只读预检。不要补发历史异常。

| 用途 | 方法与地址 |
| --- | --- |
| 计划生产域名 | `https://xtsy.dingfengchuangyu.com`（中国版飞书） |
| 预检或提交 | `POST /api/internal/integrations/feishu/video-notifications/` |
| 精确查回执 | `GET /api/internal/integrations/feishu/video-notifications/{event_id}/` |
| 绑定维护（仅 SaaS 管理员） | `POST /api/internal/integrations/feishu/video-bindings/` |

**20 号机只使用前两个业务接口。** 谁提交任务，只私聊谁。没有群聊、抄送、主管升级、代发或默认接收人。飞书应用密钥、Open ID 和飞书访问凭证保留在 SaaS。通知失败不得影响上传、发布或挂商品。

## 一、20 号机先做预检

与初稿不同：沿用 SaaS 程序身份的 **HTTPS + HTTP Basic**，不是个人账号，不用 Bearer。使用专用 `client_id` 和 `client_secret`，凭据由受控密钥库注入后台进程。不得把凭据写入代码、前端、URL、日志或聊天。接口不接受浏览器登录、其他只读密钥、接收人字段或任意正文。来源固定为 `video_dashboard_20`，租户由服务身份确定。

以下为模拟数据。将 JSON 作为 `notice.json` 提供给示例；接入环境时将 `video_user_id` 换成**已确认绑定的本人测试账号**。首轮保持 `dry_run: true`。

```json
{
  "dry_run": true,
  "event_id": "12dfc9fe-a701-443c-9816-4d015b235da9",
  "incident_id": "6c00bdf3-944e-422b-b66f-47cb7eeb511b",
  "phase": "opened",
  "video_user_id": "42",
  "event_type": "gmv_not_collected",
  "first_seen_at": "2026-12-24T08:00:00+08:00",
  "occurred_at": "2026-12-24T08:35:00+08:00",
  "shop_code": "TK3PH",
  "advertiser_id": "7651940537888440327",
  "campaign_id": "1876752725083330",
  "affected_count": 18,
  "accounts": [
    {"handle": "@demo_a", "count": 6},
    {"handle": "@demo_b", "count": 6},
    {"handle": "@demo_c", "count": 6}
  ],
  "examples": [{"task_id": "demo-001", "vid": "curtains-1127", "post_id": "7722370661380820242", "product_id": "1735320540349826559"}],
  "evidence": "possible_missing",
  "detail_path": "/tiktok-upload"
}
```

### Python 示例（默认只能预检）

依赖 Python 3、requests。脚本不会自动重试、不会打印凭据，也不会把请求重定向到其他地址。预览含业务信息，只在受控终端核对。

```python
import json
import os
from uuid import UUID
import requests

URL = "https://xtsy.dingfengchuangyu.com/api/internal/integrations/feishu/video-notifications/"
AUTH = (os.environ["VIDEO_NOTICE_CLIENT_ID"], os.environ["VIDEO_NOTICE_CLIENT_SECRET"])

def api(method, url, *, body=None):
    response = requests.request(method, url, auth=AUTH, json=body,
                                allow_redirects=False, timeout=(5, 15))
    if response.status_code not in (200, 202):
        code = "HTTP_" + str(response.status_code)
        try:
            error = response.json()
            code = error.get("error", {}).get("code", code)
        except (ValueError, AttributeError):
            pass
        raise RuntimeError(response.status_code, code, response.headers.get("Retry-After"))
    return response.json()["data"]

def preview(event):
    return api("POST", URL, body={**event, "dry_run": True})

def receipt(event_id):
    return api("GET", URL + str(UUID(event_id)) + "/")

if __name__ == "__main__":
    with open("notice.json", encoding="utf-8-sig") as f:
        event = json.load(f)
    result = preview(event)
    print(result["status"], result["recipient_masked"], result["preview"])
```

**预检**返回 HTTP 200，示意：`{"data":{"status":"ready","recipient_masked":"张*","preview":"【视频生产台 · 异常】…"}}`。预检校验本地权限、绑定和模板，不入队、不占正式事件号，不验证飞书实际可达性。预检会正常计入服务访问限流。

**正式提交**须另行确认测试本人和可投递范围。将最终请求和事件号先持久化，再显式执行 `api("POST", URL, body={**event, "dry_run": False})`。正式路径不是旧规则的 `notifications/{id}/run/`。成功 HTTP 202，示意：

```json
{"data":{"event_id":"12dfc9fe-a701-443c-9816-4d015b235da9","operation_id":"1001","status":"queued","deduplicated":false,"message_id":null,"sent_at":null,"error_code":null,"reason":null,"retryable":false}}
```

**查回执**：调用 `receipt(event["event_id"])`。返回 HTTP 200，示意：

```json
{"data":{"event_id":"12dfc9fe-a701-443c-9816-4d015b235da9","operation_id":"1001","status":"sent","message_id":"om_demo","sent_at":"2026-12-24T00:35:10+00:00","error_code":null,"reason":null,"retryable":false}}
```

顶层还可能有 `success/code/message`。把 `operation_id` 当不透明字符串。只认 `data.status`，HTTP 202 不代表已发送。

## 二、字段与任务归属

| 字段 | 约束 |
| --- | --- |
| dry_run | 必填 JSON 布尔值，字符串 "false" 无效。 |
| video_user_id | 必填字符串，原始 `ai_video_users.id`，1–32 位正整数文本，无前导零。组合和只发视频取原单 owner_id，正常挂车从原提交记录取得。不能使用补单人、当前操作人、姓名、SaaS 数字 ID 或广告户负责人。 |
| event_id / incident_id | 必填标准 UUID 字符串。一轮异常固定 incident_id；每阶段单独一个 event_id，重试保持原值。 |
| phase / event_type | 必填。阶段为 opened、reminder、resolved。类型见下表，不能在同一轮中换类型。 |
| first_seen_at / occurred_at | 必填带时区 ISO 8601 时间，前者不得晚于后者。 |
| shop_code | 必填，1–48 位英文字母、数字、短横线或下划线。 |
| advertiser_id / campaign_id | 仅 GMV 类两项都必填；其他类型无值就省略。数字字符串 1–64 位，整轮保持一致。 |
| affected_count / accounts | 必填。1–100 个本人的账号，按 handle 汇总，去掉 @ 后不区分大小写查重，单行 count 为 1–1000000 整数，总和必须相等。handle 可带 @，主体限字母数字、下划线和英文点，首位不能为点，最多 64 位。 |
| examples | 可省，最多 3 条。仅 task_id、vid、post_id、product_id 字符串。前两项限中英文、数字、下划线和短横线 1–96 位，后两项限数字 1–64 位。无值省略。 |
| evidence / detail_path | 可省。evidence 可为 confirmed；仅 gmv_not_collected 可用 possible_missing。detail_path 只接受 /tiktok-upload。消息固定引导「公司内网 → 视频生产台 → TK 每日上传 → 上传计划」。 |

20 号机每 5 分钟检查一次。**不同提交人必须分请求**，SaaS 不读取视频库，调用端必须从原任务取负责人，迁移和重试保留原提交人。拒绝 open_id、chat_id、任意卡片、外部链接和其他未声明字段。

商品挂载待核对、已挂商品待 GMV Max 收录可合并为 video_summary，shop_code 固定 SUMMARY。items 每批 1 至 100 个不同作品，字段为 owner（等于 video_user_id）、shop、handle（小写无 @）、product、post、vid 和 type（temporary_error 或 gmv_not_collected）。按店铺、商品、账号汇总，accounts 及 affected_count 必须与明细相符。其他事件仍按原模板发送。

可附 note 自定义纯文字（至多 500 字，不含链接、@ 或标签），不能修改收件人。test=true 仅标识测试，预览必须设置 dry_run=true；正式试发仅限已核实本人，先预览，再用同一事件号提交一次，状态不明按事件号查询，不生成新事件重发。新增同事先核实视频账号和 SaaS 本人绑定，禁止绑定共享账号。

| event_type | 由 20 号机判断何时首次提交 |
| --- | --- |
| gmv_not_collected | 商品关联已确认，超过 30 分钟没有收录回执；猜测未勾选只能标 possible_missing。 |
| gmv_account_missing | 仅平台明确确认计划未包含原账号。 |
| product_link_failed | 自动重试仍失败；无商品任务不通知。 |
| auth_invalid | 明确撤权或授权失效，超时不算。 |
| temporary_error | 网络或接口问题重试后持续 30 分钟。 |
| upload_unknown | 结果不明，先查主页及原回执，不直接重发。 |
| publish_failed | 明确未发布且自动恢复失败，引导查看原任务原因。 |

正常等待、刚发布、滚动 24 小时满 15 条顺延均不发。IN_QUEUE 不是已消耗。首次通知后满 2 小时仍异常，最多一次 reminder。部分恢复只更新剩余数量，全部确认恢复后发一次 resolved，携带实际恢复数量。查询失败或记录消失不算恢复。新一轮使用全新的 incident_id。

## 三、去重和故障处理

- 同事件同内容重放返回原 operation_id 和当前状态，`deduplicated=true`。时间、数组顺序、账号和数量等不要重算。首次从未发出的恢复不单发；恢复先到会拦截滞后提醒。每阶段限一个固定事件号。
- POST 超时或 5xx：先 GET 同一个 event_id。能查到则以回执为准；明确返回 404 EVENT_NOT_FOUND 后才允许**原样同号**重试。网关 HTML 404、查单超时不算未受理。
- queued、sending：只轮询，不重复 POST。sent 表示飞书返回消息 ID，不是已读。skipped：查看原因，不改发其他人。failed：按 error_code 和 retryable 处理。unknown 或 PRIOR_UNCONFIRMED：保留原事件，先人工核对，禁止换号补发。服务端明确遇到平台限流时最多尝试三次，复用同一消息去重键。
- 受控业务错误返回 `{"request_id":"…","error":{"code":"VIDEO_USER_UNMAPPED","message":"…","retryable":false}}`。网关错误或非 JSON 另按结果不明处理。

| HTTP / 回执错误码 | 处理 |
| --- | --- |
| 401 UNAUTHORIZED / 403 FORBIDDEN | 停止调用，检查程序身份、授权状态、有效期和来源出口。 |
| 422 VIDEO_USER_UNMAPPED、IDENTITY_AMBIGUOUS、USER_DISABLED、FEISHU_UNBOUND、BINDING_CHANGED | 只向提交人显示站内提示，核对绑定；不得自动转发。 |
| 422 APP_DISABLED / INVALID_REQUEST | 检查应用连接或请求字段。 |
| 409 IDEMPOTENCY_CONFLICT、INCIDENT_CONFLICT、PHASE_CONFLICT、OPEN_REQUIRED | 核对原始事件、阶段和归属，不生成新号绕过。 |
| 429 RATE_LIMITED | 按 Retry-After 秒数等待，避免每个账号独立轮询。 |
| BOT_PERMISSION_DENIED、BOT_OUT_OF_SCOPE、PROVIDER_BUSY、SEND_UNCONFIRMED | 分别核对应用权限、可用范围、限流和不明回执。 |

## 四、SaaS 管理员配置（不给 20 号机管理员权限）

1. 确认「授权中心 → 飞书协同 → 应用连接」已启用，机器人有应用发信权限且本人在可用范围；在「身份映射」核实具体本人。不要调整其他通知规则。
2. 使用 SaaS 管理员既有管理端身份，通过 `POST /api/internal/integrations/internal-api-clients/` 新建专用程序身份。示例中出口为文档保留地址，务必替换为实际获批的来源 CIDR。不要把通用只读客户端改成通知客户端。

   `{"name":"video_dashboard_20","caller_type":"internal_system","resources":["video_dashboard_20"],"allowed_cidrs":["192.0.2.20/32"],"rate_limit_per_minute":60,"page_size_limit":100}`

3. 初始为未审批、停用。由不同的有审核权限的账号对上述路径下 `{id}/review/` POST `{"decision":"approve"}`，再由管理人员向 `{id}/status/` POST `{"status":"active"}`。一次性凭据仅经获批密钥库分发；用 `{id}/rotate/` 加唯一 Idempotency-Key 轮换，用 status=disabled 停用。身份只能预检、提交、查本来源回执，不提供通讯录、SSO 或只读数据权限。
4. 由具备 `feishu.identity.manage` 权限的本租户管理员向 `/api/internal/integrations/feishu/video-bindings/` POST。此处是管理 API，不是假设已有的视频账号绑定页面。先提交 `{"action":"inspect","video_user_id":"42","system_user_id":123}`，核对返回的用户名、姓名、应用及飞书 ID 尾号，并与生产台原用户人工确认。再用同一管理员提交 `{"action":"bind","video_user_id":"42","system_user_id":123,"confirmation":"上一步返回的 data.confirmation"}`。两端编号无对应规律，禁止猜测。停用传 `{"action":"disable","video_user_id":"42","system_user_id":123}`。换绑、停用后旧消息不转发。审计与投递在「运行与事件」查阅。
5. 上线时先核实目标版本、备份与数据库迁移计划，应用 `integrations.0063_video_notification_outbox` 后再切换后端及已有飞书投递进程。试运行仅限 dry_run。回退时先暂停 20 号机调用并停用程序身份，核对在途消息后恢复上个后端和投递进程；保留新增表与幂等记录，不删历史数据。恢复前不要重放未确认的消息。

## 五、交接与验收记录

- 基线：`17e6484016`。本地 SQLite 完整迁移回归：119 通过、1 跳过。范围包含视频通知、原飞书 API 与投递、内部程序身份、业务提醒、权限清单。跳过的内存库并发项已用独立磁盘 SQLite（IMMEDIATE）双线程补测，专项共 19 项全部通过。尚未验证 MySQL 行锁。
- 空白 SQLite 隔离环境单独演练 0063 正向、反向、再次正向成功。权限清单检查通过。本文 JSON 已通过契约校验，Python 预检和查单已用模拟响应验证，不含真实外发。
- 发布前核对：生产数据库迁移前序、备份、后端和队列进程发布路径、实际版本号。发布后先验证无凭据拒绝，再用获批服务身份核验一名已绑定本人：确认预览及零投递。仅经另行确认后试发一条，核对原事件号、运行记录、飞书消息 ID 和本人实际收件。以上生产步骤不属于本地测试结果。
