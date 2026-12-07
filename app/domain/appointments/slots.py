"""Pure slot computation for PRD-025. No I/O, all instants in UTC."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

Interval = tuple[datetime, datetime]


@dataclass(frozen=True)
class SlotRules:
    duration: timedelta
    buffer: timedelta
    min_notice: timedelta
    max_advance: timedelta
    step: timedelta


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("instants must be timezone-aware")
    return value.astimezone(UTC)


def _overlaps(start: datetime, end: datetime, busy: Iterable[Interval]) -> bool:
    return any(start < busy_end and busy_start < end for busy_start, busy_end in busy)


def _align(instant: datetime, step: timedelta) -> datetime:
    """Round up to the next multiple of `step` since the UTC epoch hour."""
    hour = instant.replace(minute=0, second=0, microsecond=0)
    elapsed = instant - hour
    steps = -(-elapsed // step)
    return hour + steps * step


def compute_slots(
    *,
    rules: SlotRules,
    now: datetime,
    window_start: datetime,
    window_end: datetime,
    open_intervals: Iterable[Interval],
    busy: Iterable[Interval],
) -> list[Interval]:
    """Starts fully inside one open interval, padded by buffer against busy time."""
    now = _utc(now)
    earliest = max(_utc(window_start), now + rules.min_notice)
    latest_start = min(_utc(window_end), now + rules.max_advance)
    padded_busy = [
        (_utc(start) - rules.buffer, _utc(end) + rules.buffer) for start, end in busy
    ]
    slots: list[Interval] = []
    for open_start, open_end in sorted(
        (_utc(start), _utc(end)) for start, end in open_intervals
    ):
        cursor = _align(max(open_start, earliest), rules.step)
        while cursor + rules.duration <= _utc(open_end) and cursor <= latest_start:
            end = cursor + rules.duration
            if not _overlaps(cursor, end, padded_busy):
                slots.append((cursor, end))
            cursor += rules.step
    return slots


def slot_is_bookable(
    *,
    rules: SlotRules,
    now: datetime,
    start: datetime,
    open_intervals: Iterable[Interval],
    busy: Iterable[Interval],
) -> bool:
    start = _utc(start)
    end = start + rules.duration
    now = _utc(now)
    if start < now + rules.min_notice or start > now + rules.max_advance:
        return False
    if not any(
        _utc(open_start) <= start and end <= _utc(open_end)
        for open_start, open_end in open_intervals
    ):
        return False
    padded = [(_utc(s) - rules.buffer, _utc(e) + rules.buffer) for s, e in busy]
    return not _overlaps(start, end, padded)
