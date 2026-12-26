"""Pure, bounded matching and money rules. No credentials or platform calls."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from datetime import datetime
from zoneinfo import ZoneInfo

from rest_framework.exceptions import ValidationError

MAX_TARGETS = 2000
MAX_CONFIGS = 200


def digest(value):
    serialized = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    checksum = hashlib.sha256()
    for start in range(0, len(serialized), 65536):
        checksum.update(serialized[start:start + 65536].encode())
    return checksum.hexdigest()


def money(value, currency, *, original=None):
    if isinstance(value, bool):
        raise ValueError("价格无效")
    try:
        number = Decimal(str(value))
        quantum = Decimal("1") if currency in {"VND", "IDR", "JPY"} else Decimal("0.01")
        if not number.is_finite() or number <= 0 or number > Decimal("999999999999"):
            raise ValueError("价格必须为有效正数")
        if number.quantize(quantum) != number:
            raise ValueError("价格小数位超出币种精度")
        if original is not None and number >= Decimal(str(original)):
            raise ValueError("促销价必须低于原价")
        return format(number, "f")
    except (InvalidOperation, TypeError):
        raise ValueError("价格无效") from None


def text(value):
    return str(value or "").strip().casefold()


def code(value):
    return str(value if value is not None else "").strip()


def observe(evidence, rules, item, platform):
    sku = code(item.get("seller_sku"))
    if not sku:
        evidence["gap"] = True
        return
    for rule in rules:
        spu = code(rule.get("spu"))
        if sku == spu or sku.startswith(spu + "-"):
            key = str(rule.get("_row"))
            if matches(rule, item, platform):
                evidence[key] = "exact"
            else:
                evidence.setdefault(key, "spu")
                if len(sku) <= 100 and sku.isprintable():
                    samples = evidence.setdefault("samples", {}).setdefault(key, [])
                    if len(samples) < 2 and sku not in samples:
                        samples.append(sku)


def unmatched(evidence, rule):
    found = evidence.get(str(rule.get("_row")))
    examples = evidence.get("samples", {}).get(str(rule.get("_row")), [])
    hint = "；实际编码示例：" + "、".join(examples) if examples else ""
    if evidence.get("gap"):
        return "来源不完整，无法确认是否匹配" + hint
    if found == "exact" and evidence.get("catalogue"):
        return "商品已找到，未参加所选活动"
    if found == "spu":
        return "已找到SPU，规格不符，请核对Seller SKU原始编码" + hint
    if evidence.get("catalogue"):
        return "店铺商品目录中查无商品"
    return "所选活动中未匹配到商品，店铺商品范围未知"


def matches(rule, item, platform):
    spu = code(rule.get("spu"))
    sku = code(item.get("seller_sku"))
    if not spu or not sku or (sku != spu and not sku.startswith(spu + "-")):
        return False
    spec1, spec2 = code(rule.get("spec1")), code(rule.get("spec2"))
    if spec1 and spec2:
        prefix, suffix = f"{spu}-{spec1}-", f"-{spec2}"
        if sku == prefix + spec2:
            return True
        # Allow exactly one extra, non-empty segment between the specified ends.
        middle = sku[len(prefix):-len(suffix)]
        return sku.startswith(prefix) and sku.endswith(suffix) and bool(middle.strip()) and "-" not in middle
    tail = sku[len(spu) + 1:]
    if spec1:
        return tail == spec1 or tail.startswith(spec1 + "-")
    if spec2:
        return tail == spec2 or tail.endswith("-" + spec2)
    return True


def quick_targets(configs, activities, items, stores, platform, evidence=None):
    if not isinstance(configs, list) or not 1 <= len(configs) <= MAX_CONFIGS:
        raise ValidationError("配置行须为1至200行。")
    targets = []
    matched = set()
    groups = {}
    for source_index, item in enumerate(items):
        if source_index >= 20000:
            raise ValidationError("来源候选超过20000个SKU，请缩小SPU或活动范围；未返回部分预览。")
        activity = activities[item["activity_id"]]
        candidates = [(index, rule) for index, rule in enumerate(configs)
                      if rule.get("store_id") == activity["store_id"]
                      and (platform == "lazada" or activity["id"] in rule.get("activity_ids", []))
                      and matches(rule, item, platform)]
        if not candidates:
            continue
        matched.update(i for i, _ in candidates)
        def rank(rule):
            first, last = code(rule.get("spec1")), code(rule.get("spec2"))
            if first and last:
                return 3 if code(item["seller_sku"]) == f"{code(rule['spu'])}-{first}-{last}" else 2
            return int(bool(first or last))

        priority = max(rank(r) for _, r in candidates)
        winners = [(i, r) for i, r in candidates if rank(r) == priority]
        target = {"store_id": activity["store_id"], "activity_id": activity["id"],
                  "external_id": activity["external_id"], "activity_name": activity["name"],
                  "product_id": item.get("product_id"), "sku_id": item.get("sku_id"),
                  "seller_sku": item["seller_sku"], "op": "price", "before": item,
                  "rows": [i + 1 for i, _ in winners], "status": "ready", "message": ""}
        target.update(kind=activity["kind"], product_level=activity.get("product_level", "VARIATION"), revision=activity.get("revision"))
        target["activity_before"] = {k: activity.get(k) for k in ("name", "start", "end", "kind", "status")}
        rule = winners[0][1]
        color = code(item.get("spec1")).split()
        actual = color[-1].casefold() if color else ""
        colors = {"coffee", "beige", "black", "white", "red", "blue", "pink", "grey", "gray", "green", "khaki"}
        encoded = set(item["seller_sku"].casefold().split("-")) & colors
        mismatch = actual in colors and encoded and actual not in encoded
        specified = bool(code(rule.get("spec1")) or encoded.intersection(code(rule.get("spu")).casefold().split("-")))
        if priority == 2:
            # A segment range (wood-*) does not select the intervening color.
            specified = bool(colors.intersection(code(rule.get("spec1")).casefold().split("-"))
                             or encoded.intersection(code(rule.get("spu")).casefold().split("-")))
        groups.setdefault((activity["store_id"], activity["id"], item["seller_sku"]), []).append((target, specified))
        if mismatch:
            target["warning"] = "编码颜色与实际规格疑似不符"
        if len(winners) > 1:
            lines = "、".join(str(r.get("_row", i + 1)) for i, r in winners)
            target.update(status="conflict", message=f"相同优先级配置重复命中，第{lines}行冲突")
        elif code(item.get("product_id")) in ("", "0", "None") or code(item.get("sku_id")) in ("", "None"):
            target.update(status="blocked", message="来源不完整，缺少平台商品或规格标识")
        elif specified and (mismatch or (encoded and not actual)):
            target.update(status="blocked", message="指定颜色与实际规格无法核实，暂停该项")
        elif platform != "lazada" and (activity["status"] != "ongoing" or activity["kind"] != "FIXED_PRICE"):
            target.update(status="blocked", message="快速改价仅支持进行中的固定促销价活动")
        elif platform == "tiktok" and activity.get("product_level") == "PRODUCT" and priority:
            target.update(status="blocked", message="商品级活动不能单独修改规格价格")
        elif item.get("original_price") is None or item.get("price") is None:
            target.update(status="blocked", message="原价或原促销价未完整读取，不能提交改价")
        else:
            try:
                price = money(winners[0][1].get("price"), stores[activity["store_id"]].currency,
                              original=item.get("original_price"))
                target["after"] = {**item, "price": price}
                rule = winners[0][1]
                if platform == "lazada" and rule.get("time_mode", "keep") == "set":
                    if not rule.get("start") and not rule.get("end"):
                        raise ValueError("统一设置日期时须填写至少一个日期；不改时间请选择保留")
                    for field in ("start", "end"):
                        value = rule.get(field) or item.get(field, "")
                        target["after"][field] = value
                    dates = []
                    for field in ("start", "end"):
                        value = target["after"].get(field)
                        if value:
                            try:
                                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                                dates.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo(stores[activity["store_id"]].timezone)))
                            except (ValueError, KeyError):
                                raise ValueError("促销时间格式或店铺时区无效") from None
                    if len(dates) == 2 and dates[0] >= dates[1]:
                        raise ValueError("结束时间须晚于开始时间")
                if item.get("price") is not None and Decimal(str(item["price"])) == Decimal(price) and all(
                        item.get(k, "") == target["after"].get(k, "") for k in ("start", "end")):
                    target.update(status="noop", message="无需修改")
            except ValueError as exc:
                target.update(status="blocked", message=str(exc))
        targets.append(target)
        if len(targets) > MAX_TARGETS:
            raise ValidationError("匹配超过2000个活动SKU，请缩小范围；未返回部分预览。")
    for group in groups.values():
        if len(group) < 2:
            continue
        ambiguous = len({code(t["before"].get("spec1")) for t, _ in group}) > 1
        for t, specified in group:
            t["warning"] = "同一Seller SKU对应多个平台规格" + ("，" + t["warning"] if t.get("warning") else "")
            if ambiguous and specified and t["status"] in ("ready", "noop"):
                t.update(status="blocked", message="指定颜色对应多个实际规格，暂停该项")
    for index, rule in enumerate(configs):
        if index not in matched:
            targets.append({"store_id": rule["store_id"], "rows": [index + 1], "status": "skipped",
                            "message": unmatched(evidence or {}, rule), "spu": rule.get("spu"), "op": "price"})
    return targets
