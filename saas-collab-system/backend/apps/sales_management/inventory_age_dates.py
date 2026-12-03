"""Pure helpers for deriving inventory receipt age dates from document numbers."""

from datetime import date, datetime, time
import re
from zoneinfo import ZoneInfo


_HISTORICAL_CUTOFF = date(2026, 12, 1)
_SEPARATORS = {"none": "", "-": "-", "_": "_"}


def decode_document_date(number, rule, country_code):
    """Return the full YYYYMMDD date encoded by a numbering rule, or ``None``.

    The entire number must match the configured country prefix, document prefix,
    separator, date and fixed-width positive sequence. Ambiguous or partial date
    formats are deliberately unsupported.
    """
    if not isinstance(number, str) or not number or not isinstance(rule, dict):
        return None
    if rule.get("date_format") != "YYYYMMDD":
        return None

    prefix = rule.get("prefix")
    width = rule.get("sequence_width")
    separator_name = rule.get("separator")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Z][A-Z0-9]{0,11}", prefix):
        return None
    if isinstance(width, bool) or not isinstance(width, int) or not 3 <= width <= 8:
        return None
    if separator_name not in _SEPARATORS:
        return None

    fixed_parts = []
    if rule.get("include_country"):
        if not isinstance(country_code, str) or not country_code:
            return None
        mappings = rule.get("country_prefixes", {})
        if not isinstance(mappings, dict):
            return None
        country_prefix = mappings.get(country_code, country_code)
        if not isinstance(country_prefix, str) or not re.fullmatch(r"[A-Z][A-Z0-9]{0,7}", country_prefix):
            return None
        fixed_parts.append(country_prefix)
    fixed_parts.append(prefix)
    separator = re.escape(_SEPARATORS[separator_name])
    expression = separator.join(re.escape(part) for part in fixed_parts)
    if expression:
        expression += separator
    expression += rf"(?P<encoded_date>\d{{8}}){separator}(?P<sequence>\d{{{width}}})"
    match = re.fullmatch(expression, number)
    if not match or int(match.group("sequence")) <= 0:
        return None
    try:
        return date(int(match.group("encoded_date")[:4]), int(match.group("encoded_date")[4:6]),
                    int(match.group("encoded_date")[6:8]))
    except ValueError:
        return None


def _localized_datetime(value, timezone):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    zone = ZoneInfo(timezone)
    if value.tzinfo is None:
        return value.replace(tzinfo=zone)
    return value.astimezone(zone)


def _result(value, date_source, issue=None):
    return {"value": value.isoformat() if value else None, "date_source": date_source, "issue": issue}


def receipt_age_time(*, number, rule, country_code, confirmed_at, arrived_at=None,
                     business_timezone="Asia/Shanghai"):
    """Choose the receipt timestamp used by historical inventory-age reporting.

    Before 2026-12-01, a valid encoded document date is the business-local
    midnight. From the cutoff onward, confirmation time is authoritative, with
    arrival time as a labeled fallback. No system-created timestamp is accepted.
    """
    document_date = decode_document_date(number, rule, country_code)
    enabled = isinstance(rule, dict) and bool(rule.get("enabled"))
    if document_date is not None and document_date < _HISTORICAL_CUTOFF:
        zone = ZoneInfo(business_timezone)
        midnight = datetime.combine(document_date, time.min, tzinfo=zone)
        return _result(midnight, "历史单据日期（按编号规则）")

    if enabled and document_date is None:
        return _result(None, "单据日期无法解析", "document_date_unparsed")

    confirmed = _localized_datetime(confirmed_at, business_timezone)
    arrived = _localized_datetime(arrived_at, business_timezone)
    primary = confirmed if confirmed is not None else arrived
    if primary is None:
        return _result(None, "入库日期缺失", "receipt_date_missing")
    if primary.date() < _HISTORICAL_CUTOFF:
        return _result(None, "历史单据日期未知", "document_date_unparsed")
    if confirmed is not None:
        return _result(confirmed, "确认日期")
    return _result(arrived, "到仓日期（确认日期缺失，待核验）", "confirmed_date_missing")
