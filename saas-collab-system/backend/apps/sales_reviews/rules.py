"""Select a reply action from enabled rules. Lower priority numbers run first."""

from dataclasses import dataclass
from unicodedata import normalize

from django.conf import settings

# Independent deployment interlock. Tenant preferences cannot release a preview environment.
OUTBOUND_ALLOWED = getattr(settings, "SALES_REVIEWS_DELIVERY_ENABLED", False) is True

MANUAL_TERMS = (
    "退款", "投诉", "质量问题", "破损", "差评", "refund", "complaint", "complain",
    "broken", "defective", "poor quality", "damaged", "return item", "sira",
    "rusak", "pengembalian dana", "komplain", "hoàn tiền", "khiếu nại", "คืนเงิน",
)


@dataclass(frozen=True)
class ReplyRule:
    store_id: int
    platform: str
    template: str
    stars: tuple[int, ...] = (4, 5)
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    priority: int = 100
    name: str = ""
    language: str = ""
    delay_minutes: int = 0
    content_mode: str = "legacy"


def _normalize(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def decide_reply(*, store_id, platform, stars, text, replied, rules, auto_enabled=False, trace=None):
    if replied is not False:
        return "skip", ""
    if stars not in (4, 5) or text is None:
        return "manual", ""

    content = _normalize(text)

    def matches(terms):
        return any(_normalize(term) in content for term in terms if term.strip())

    candidates = [
        rule for rule in rules
        if rule.store_id == store_id and rule.platform == platform and stars in rule.stars
    ]
    if matches(MANUAL_TERMS) or any(matches(rule.exclude) for rule in candidates):
        if trace is not None:
            trace["reason"] = "命中风险词或排除词"
        return "manual", ""
    for rule in sorted(candidates, key=lambda item: item.priority):
        if (rule.content_mode == "text" and not content) or (rule.content_mode == "empty" and content):
            continue
        if rule.include and not matches(rule.include):
            continue
        if not rule.template.strip():
            if trace is not None:
                trace["reason"] = "缺少匹配站点及语言的有效模板"
            return "manual", ""
        accepts_empty = rule.content_mode in ("empty", "all") and rule.language
        action = "auto" if (stars == 5 or rule.language) and auto_enabled and (content or accepts_empty) else "confirm"
        if trace is not None:
            trace.update(template=rule.name, priority=rule.priority, delay_minutes=rule.delay_minutes)
        return action, rule.template
    if trace is not None:
        trace["reason"] = "无匹配的启用规则或模板"
    return "manual", ""
