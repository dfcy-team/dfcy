"""Beijing business time. Slots are half-open and belong to their start date."""
from datetime import datetime, time, timedelta, timezone

BJ = timezone(timedelta(hours=8))
DAY = timedelta(days=1)


def periods(start, calendar, end=None):
    day = start.astimezone(BJ).date() - DAY
    holidays, extra = set(calendar["holidays"]), set(calendar["extra"])
    while not end or day <= end.astimezone(BJ).date():
        key = day.isoformat()
        if key in extra or (day.isoweekday() in calendar["days"] and key not in holidays):
            for left, right in calendar["slots"]:
                a = datetime.combine(day, time.fromisoformat(left), BJ)
                b = datetime.combine(day, time.fromisoformat(right), BJ)
                if b < a:
                    b += DAY
                if end:
                    b = min(b, end)
                if b > max(start, a):
                    yield max(start, a), b
        day += DAY


def advance(start, duration, calendar):
    if not calendar or not duration:
        return start + duration
    for a, b in periods(start, calendar):
        if duration <= b - a:
            return a + duration
        duration -= b - a


def elapsed(start, end, calendar):
    if not calendar:
        return end - start
    return sum((b - a for a, b in periods(start, calendar, end)), timedelta())
