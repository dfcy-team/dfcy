"""Video workstation notices, restricted to the bound submitter."""
from collections import Counter
import hashlib
import json
import re
from uuid import UUID

from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware


class NoticeError(Exception):
    def __init__(self, code, message, status=422, *, retryable=False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable


TEMPLATES = {
    "gmv_not_collected": ("已挂商品，等待 GMV Max 收录超过 30 分钟",
                          "请在原计划 → 管理素材 → TikTok 账号核对，请勿重复发布或挂商品。"),
    "gmv_account_missing": ("平台确认原计划未包含发布账号", "请核对原计划中的账号，不要重复发布。"),
    "product_link_failed": ("商品关联重试后仍失败", "请核对原作品商品关联状态和失败回执。"),
    "auth_invalid": ("平台确认授权已失效", "请核对原账号授权并按需重新授权。"),
    "temporary_error": ("网络或接口异常已持续 30 分钟", "请检查连接和最新回执，避免重复提交。"),
    "upload_unknown": ("上传结果待确认", "请先查主页和原任务回执，切勿直接重发。"),
    "publish_failed": ("平台确认未发布，自动恢复未成功", "请查看原任务的失败原因并核对发布条件。"),
}
PHASES = {"opened": "异常", "reminder": "仍未恢复", "resolved": "已恢复"}
REQUIRED = {"dry_run", "event_id", "incident_id", "phase", "video_user_id", "event_type",
            "first_seen_at", "occurred_at", "shop_code", "affected_count", "accounts"}
OPTIONAL = {"advertiser_id", "campaign_id", "examples", "evidence", "detail_path"}
EXAMPLE_KEYS = {"task_id", "vid", "post_id", "product_id"}
USER_ID = re.compile(r"[1-9][0-9]{0,31}")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def require(ok, field):
    if not ok:
        raise NoticeError("INVALID_REQUEST", f"请检查字段：{field}")


def numeric_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,64}", value)


def validate(body):
    require(isinstance(body, dict), "请求字段")
    summary = body.get("event_type") == "video_summary"
    extra = {"items", "note", "test"} if summary else OPTIONAL
    require(REQUIRED <= body.keys() <= REQUIRED | extra, "请求字段")
    require(type(body["dry_run"]) is bool, "dry_run")
    require(isinstance(body["video_user_id"], str) and USER_ID.fullmatch(body["video_user_id"]), "video_user_id")
    for key in ("event_id", "incident_id"):
        try:
            require(isinstance(body[key], str) and str(UUID(body[key])) == body[key].lower(), key)
            body[key] = body[key].lower()
        except ValueError:
            require(False, key)
    dates = []
    for key in ("first_seen_at", "occurred_at"):
        try:
            dt = parse_datetime(body[key]) if isinstance(body[key], str) else None
        except (ValueError, OverflowError):
            dt = None
        require(dt and is_aware(dt), key)
        dates.append(dt)
    require(dates[0] <= dates[1], "occurred_at")
    require(isinstance(body["shop_code"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", body["shop_code"]), "shop_code")
    event = body["event_type"]
    require(isinstance(event, str) and (summary or event in TEMPLATES), "event_type")
    require(isinstance(body["phase"], str) and body["phase"] in PHASES, "phase")
    for key in ("advertiser_id", "campaign_id"):
        if key in body or event.startswith("gmv_"):
            require(numeric_id(body.get(key)), key)
    if "evidence" in body:
        require(body["evidence"] == "confirmed" or
                (body["evidence"] == "possible_missing" and event == "gmv_not_collected"), "evidence")
    require(body.get("detail_path", "/tiktok-upload") == "/tiktok-upload", "detail_path")
    accounts = body["accounts"]
    require(isinstance(accounts, list) and 1 <= len(accounts) <= 100, "accounts")
    seen = set()
    for row in accounts:
        require(isinstance(row, dict) and row.keys() == {"handle", "count"}, "accounts")
        name = row["handle"]
        require(isinstance(name, str) and re.fullmatch(r"@?[A-Za-z0-9_][A-Za-z0-9_.]{0,63}", name), "handle")
        normalized = name.lstrip("@").lower()
        require(normalized not in seen, "重复账号")
        seen.add(normalized)
        require(type(row["count"]) is int and 1 <= row["count"] <= 1000000, "count")
    require(type(body["affected_count"]) is int and sum(a["count"] for a in accounts) == body["affected_count"],
            "affected_count")
    if summary:
        _validate_summary(body)
    examples = body.get("examples", [])
    require(isinstance(examples, list) and len(examples) <= 3, "examples")
    for example in examples:
        require(isinstance(example, dict) and 0 < len(example) and example.keys() <= EXAMPLE_KEYS, "examples")
        for key, val in example.items():
            require(numeric_id(val) if key in ("product_id", "post_id") else
                    isinstance(val, str) and re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]{1,96}", val), key)


def _validate_summary(body):
    require(body["shop_code"] == "SUMMARY" and type(body.get("test", False)) is bool, "summary")
    note = body.get("note", "")
    require(isinstance(note, str) and len(note) <= 500 and
            all(c.isprintable() or c == "\n" for c in note) and
            not re.search(r"[:：]//|www\.|[<>@]|\w+\.[a-z]{2,}\b", note, re.I), "note")
    items = body.get("items")
    require(isinstance(items, list) and 1 <= len(items) <= 100, "items")
    counts, posts = Counter(), set()
    for row in items:
        require(isinstance(row, dict) and set(row) == {
            "owner", "shop", "handle", "product", "post", "vid", "type"}, "item")
        require(row["owner"] == body["video_user_id"], "owner")
        require(row["type"] in ("gmv_not_collected", "temporary_error"), "type")
        require(numeric_id(row["product"]) and numeric_id(row["post"]) and row["post"] not in posts, "post")
        posts.add(row["post"])
        for field, pattern in (("shop", r"[A-Za-z0-9_-]{1,48}"), ("vid", r"[A-Za-z0-9_一-鿿-]{1,96}"),
                               ("handle", r"[a-z0-9_][a-z0-9_.]{0,63}")):
            require(isinstance(row[field], str) and re.fullmatch(pattern, row[field]), field)
        counts[row["handle"]] += 1
    require(counts == {a["handle"].lstrip("@").lower(): a["count"] for a in body["accounts"]}, "counts")
    require(len(_summary(body).encode()) <= 16000, "消息过长")


def _shop(code):
    match = re.fullmatch(r"TK(KJ)?(\d+)(PH|MY|TH|VN|ID|SG)", code)
    if not match:
        return code
    cross, number, region = match.groups()
    country = dict(PH="菲律宾", MY="马来西亚", TH="泰国", VN="越南", ID="印尼", SG="新加坡")[region]
    return f"{country}{'跨境' if cross else ''}{number}号店"


def _summary(body):
    phase = body["phase"]
    title = "测试，仅演示，无需操作" if body.get("test") else PHASES[phase]
    lines = [f"【视频生产台 · {title}】共 {body['affected_count']} 条视频"]
    if phase == "resolved":
        return lines[0] + "\n本轮商品挂载或 GMV Max 收录异常已恢复，无需操作。"
    if body.get("note"):
        lines.append(body["note"])
    links, groups = [], {}
    for row in body["items"]:
        shop = _shop(row["shop"])
        if row["type"] == "temporary_error":
            links.append(f"{shop}｜@{row['handle']} {row['vid']}，作品 ID {row['post']}，商品 {row['product']}")
        else:
            groups.setdefault((shop, row["product"]), Counter())[row["handle"]] += 1
    if links:
        lines.extend([f"请核对以下 {len(links)} 条视频，没挂商品就补挂，已挂不用再挂。", *links])
    if groups:
        lines.append(f"{len(body['items']) - len(links)} 条已挂商品，请核对 GMV Max 原计划，补选漏掉的账号。")
        for (shop, product), handles in groups.items():
            lines.append(f"{shop}｜商品 {product}｜" + "、".join(f"@{h} {n} 条" for h, n in handles.items()))
    return "\n".join([*lines, "不用重发视频，处理后系统会自动核对。"])


def render(body):
    if body["event_type"] == "video_summary":
        return _summary(body)
    title, advice = TEMPLATES[body["event_type"]]
    phase = body["phase"]
    lines = [f"【视频生产台 · {PHASES[phase]}】{body['shop_code']} · {body['affected_count']} 条视频"]
    if phase == "resolved":
        lines.append(f"本轮异常已确认恢复。原异常：{title}。")
    else:
        lines.append(title + "。")
    ids = [f"{label} {body[key]}" for label, key in (("广告户", "advertiser_id"), ("计划", "campaign_id")) if key in body]
    if ids:
        lines.append(" · ".join(ids))
    lines.append("、".join(f"@{a['handle'].lstrip('@')} {a['count']} 条" for a in body["accounts"]))
    if phase != "resolved":
        if body.get("evidence") == "possible_missing":
            lines.append("疑似未勾选，请核对。")
        lines.append(advice)
    for row in body.get("examples", []):
        lines.append(" · ".join(f"{label} {row[k]}" for k, label in (
            ("task_id", "任务"), ("vid", "VID"), ("post_id", "作品"), ("product_id", "商品")) if k in row))
    lines.append("公司内网：http://192.168.2.20:3000/tiktok-upload\n视频生产台 → TK 每日上传 → 上传计划")
    return "\n".join(lines)
