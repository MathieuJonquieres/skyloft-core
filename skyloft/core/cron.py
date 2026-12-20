"""Five-field cron expressions, without a dependency.

``minute hour day-of-month month day-of-week`` with ``*``, ``a-b``, ``*/n``, ``a-b/n`` and
comma lists. Day of week is 0-6 (Sunday = 0, 7 also accepted). As in classic cron, when
both day fields are restricted a day matches if either matches.

Times are evaluated as wall-clock time in the schedule's time zone. A time skipped by a
DST change does not fire that day; a repeated hour fires once.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from skyloft.core.errors import SkyloftError

FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))
HORIZON_DAYS = 366 * 5


class CronError(SkyloftError):
    pass


def _field(text: str, name: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        try:
            step = int(step_text) if step_text else 1
            if base == "*":
                start, end = low, high
            elif "-" in base:
                a, b = base.split("-", 1)
                start, end = int(a), int(b)
            else:
                start = end = int(base)
                if step_text:
                    end = high
        except ValueError:
            raise CronError(f"cron: {name}: '{part}' is not a number, range or step") from None
        if step < 1 or start < low or end > high or start > end:
            raise CronError(f"cron: {name}: '{part}' is outside {low}-{high}")
        values.update(range(start, end + 1, step))
    return frozenset(values)


@dataclass(frozen=True, slots=True)
class Cron:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    day_restricted: bool
    weekday_restricted: bool

    @classmethod
    def parse(cls, expression: str) -> Cron:
        parts = expression.split()
        if len(parts) != 5:
            raise CronError(
                f"cron: '{expression}' has {len(parts)} field(s), expected 5\n"
                f"  hint: minute hour day month weekday, e.g. '0 3 * * *' for 03:00 daily"
            )
        sets = [_field(p, n, lo, hi) for p, (n, lo, hi) in zip(parts, FIELDS, strict=True)]
        weekdays = frozenset(0 if d == 7 else d for d in sets[4])
        return cls(
            expression,
            sets[0],
            sets[1],
            sets[2],
            sets[3],
            weekdays,
            parts[2] != "*",
            parts[4] != "*",
        )

    def _day_matches(self, day: datetime) -> bool:
        dom = day.day in self.days
        dow = (day.isoweekday() % 7) in self.weekdays
        if self.day_restricted and self.weekday_restricted:
            return dom or dow
        return dom and dow

    def next_after(self, after: datetime, tz: str = "UTC") -> datetime:
        """First matching minute strictly after ``after`` (aware), returned in UTC."""
        zone = zone_info(tz)
        local = after.astimezone(zone).replace(tzinfo=None, second=0, microsecond=0)
        current = local + timedelta(minutes=1)
        limit = local + timedelta(days=HORIZON_DAYS)
        while current <= limit:
            if current.month not in self.months:
                year, month = divmod(current.month, 12)
                current = current.replace(
                    year=current.year + year, month=month + 1, day=1, hour=0, minute=0
                )
                continue
            if not self._day_matches(current):
                current = (current + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if current.hour not in self.hours:
                current = (current + timedelta(hours=1)).replace(minute=0)
                continue
            if current.minute not in self.minutes:
                current += timedelta(minutes=1)
                continue
            aware = current.replace(tzinfo=zone)
            # Skip wall times that do not exist (DST gap): they do not round-trip.
            if aware.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == current:
                return aware.astimezone(UTC)
            current += timedelta(minutes=1)
        raise CronError(f"cron: '{self.expression}' never fires within {HORIZON_DAYS} days")


def zone_info(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise CronError(
            f"timezone: '{tz}' is unknown\n  hint: use an IANA name such as 'Europe/Paris' or 'UTC'"
        ) from None
