from datetime import UTC, date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.domain.business_calendar.resolver import (
    BusinessHoursResolver,
    CanonicalHoliday,
    CanonicalInterval,
    ResolutionRules,
)

LIMA = ZoneInfo("America/Lima")  # UTC-5, no DST


def _rules(*holidays: CanonicalHoliday) -> ResolutionRules:
    weekdays: dict[int, tuple[CanonicalInterval, ...]] = {
        day: (
            CanonicalInterval(uuid4(), 9 * 60, 13 * 60),
            CanonicalInterval(uuid4(), 14 * 60, 18 * 60),
        )
        for day in range(1, 6)
    }
    return ResolutionRules(
        weekly=weekdays, exceptions=(), holidays=tuple(holidays), overrides=()
    )


def test_open_intervals_follow_weekly_schedule_in_business_timezone() -> None:
    # Tuesday 2026-12-08 00:00 Lima -> Wednesday 00:00 Lima.
    start = datetime(2026, 12, 8, 5, tzinfo=UTC)
    end = datetime(2026, 12, 9, 5, tzinfo=UTC)
    intervals = BusinessHoursResolver().open_intervals(_rules(), LIMA, start, end)
    assert intervals == [
        (datetime(2026, 12, 8, 14, tzinfo=UTC), datetime(2026, 12, 8, 18, tzinfo=UTC)),
        (datetime(2026, 12, 8, 19, tzinfo=UTC), datetime(2026, 12, 8, 23, tzinfo=UTC)),
    ]


def test_holidays_and_weekends_close_the_day() -> None:
    holiday = CanonicalHoliday(uuid4(), date(2026, 12, 8), "full_day", ())
    start = datetime(2026, 12, 8, 5, tzinfo=UTC)
    end = datetime(2026, 12, 9, 5, tzinfo=UTC)
    resolver = BusinessHoursResolver()
    assert resolver.open_intervals(_rules(holiday), LIMA, start, end) == []
    saturday = datetime(2026, 12, 12, 5, tzinfo=UTC)
    assert (
        resolver.open_intervals(
            _rules(), LIMA, saturday, datetime(2026, 12, 13, 5, tzinfo=UTC)
        )
        == []
    )


def test_interval_open_at_window_end_is_clipped() -> None:
    start = datetime(2026, 12, 8, 15, tzinfo=UTC)
    end = datetime(2026, 12, 8, 16, 30, tzinfo=UTC)
    assert BusinessHoursResolver().open_intervals(_rules(), LIMA, start, end) == [
        (start, end)
    ]
