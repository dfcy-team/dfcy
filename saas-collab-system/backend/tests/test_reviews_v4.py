from datetime import datetime, timedelta, timezone

import pytest

from apps.sales_reviews.alerts import DEFAULT, detect, phase, warning_at
from tests.test_reviews_v3 import setup  # noqa: F401

BJ = timezone(timedelta(hours=8))
FRIDAY = datetime(2026, 12, 25, 17, 30, tzinfo=BJ)
WORK = dict(days=[1, 2, 3, 4, 5], slots=[["09:00", "18:00"]], holidays=[], extra=[])
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("changes,day", [({}, 28), ({"holidays": ["2026-12-28"]}, 29),
                                         ({"extra": ["2026-12-26"]}, 26)])
def test_calendar(setup, changes, day):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.posted = FRIDAY - timedelta(days=1)
    row.stars = 1
    issue = detect(row, dict(DEFAULT, calendar={**WORK, **changes}))
    assert issue.started == FRIDAY
    assert issue.due == FRIDAY.replace(day=day, hour=10)
    assert warning_at(issue) == issue.due - timedelta(minutes=24)
    assert phase(issue, issue.due)[0] == "到期升级"
    assert phase(issue, issue.due + timedelta(hours=4))[0] == "超时提醒 1"


@pytest.mark.parametrize("stars,text,hours", [(5, "urgent", 1), (1, "", 2), (2, "", 4),
                                               (3, "", 8), (5, "bad", 8)])
def test_priority(setup, stars, text, hours):
    row = setup[-1]
    row.first_seen_at = FRIDAY.replace(hour=10, minute=0)
    row.posted = row.first_seen_at - timedelta(days=1)
    row.stars, row.text = stars, text
    issue = detect(row, dict(DEFAULT, negative=["bad"], severe=["urgent"]))
    assert issue.due == row.first_seen_at + timedelta(hours=hours)
    assert row.stars == stars


def test_history_and_neutral(setup):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.imported_history = True
    row.stars = 1
    assert detect(row, DEFAULT, historical=True) is None
    row.imported_history = False
    row.stars = 3
    assert detect(row, dict(DEFAULT, stars=[1, 2])) is None


def test_calendar_snapshot(setup):
    row = setup[-1]
    row.first_seen_at = FRIDAY
    row.stars = 1
    original = detect(row, dict(DEFAULT, calendar=WORK))
    changed = dict(DEFAULT, hours=[1, 2, 3, 4])
    assert detect(row, changed).due == original.due
    row.pk = None
    row.external_id = "9999888"
    row.save()
    assert detect(row, changed).due == FRIDAY + timedelta(hours=1)


def test_calendar_boundaries():
    from apps.sales_reviews.workspace import CalendarInput
    from apps.sales_reviews.worktime import advance
    for slots in ([], [["09:00", "09:00"]], [["22:00", "03:00"], ["02:00", "07:00"]]):
        assert not CalendarInput(data=dict(WORK, slots=slots)).is_valid()
    overnight = CalendarInput(data=dict(WORK, slots=[["22:00", "03:00"]]))
    assert overnight.is_valid()
    assert advance(FRIDAY, timedelta(hours=4), overnight.validated_data) == FRIDAY.replace(
        day=26, hour=2, minute=0)
