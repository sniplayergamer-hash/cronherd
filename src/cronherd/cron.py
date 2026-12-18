"""Zero-dependency POSIX/Vixie 5-field cron parser, validator, and evaluator."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterator
from zoneinfo import ZoneInfo

MAX_EXPR_LENGTH = 512

MACROS: dict[str, str] = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

UNSUPPORTED_MACROS: frozenset[str] = frozenset({"@reboot"})

MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

DOW_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

DAYS_IN_MONTH_MAX: dict[int, int] = {
    1: 31,
    2: 29,
    3: 31,
    4: 30,
    5: 31,
    6: 30,
    7: 31,
    8: 31,
    9: 30,
    10: 31,
    11: 30,
    12: 31,
}

_FIELD_SPECS: tuple[tuple[str, int, int, dict[str, int] | None], ...] = (
    ("minute", 0, 59, None),
    ("hour", 0, 23, None),
    ("day-of-month", 1, 31, None),
    ("month", 1, 12, MONTH_NAMES),
    ("day-of-week", 0, 7, DOW_NAMES),
)

_TOKEN_RE = re.compile(r"^[A-Za-z0-9*,/\-]+$")


class CronError(ValueError):
    """Raised when a cron expression is syntactically or semantically invalid."""


@dataclass(frozen=True)
class UnevenStepInfo:
    field_name: str
    token: str
    step: int
    field_span: int


@dataclass(frozen=True)
class CronExpression:
    raw: str
    normalized: str
    minutes: frozenset[int]
    hours: frozenset[int]
    doms: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]  # 0=Sunday .. 6=Saturday
    dom_restricted: bool
    dow_restricted: bool
    is_macro: bool = False
    uneven_steps: tuple[UnevenStepInfo, ...] = field(default_factory=tuple)

    @property
    def has_dom_dow_or_trap(self) -> bool:
        """True when both day-of-month and day-of-week are restricted (POSIX OR semantics)."""
        return self.dom_restricted and self.dow_restricted

    @property
    def is_impossible_date(self) -> bool:
        """True when no calendar date can ever match the month + day-of-month combination."""
        if not self.dom_restricted:
            return False
        for m in self.months:
            max_day = DAYS_IN_MONTH_MAX[m]
            if any(d <= max_day for d in self.doms):
                return False
        return True

    @property
    def skipped_months_for_dom(self) -> tuple[int, ...]:
        """Months in self.months that have fewer days than the minimum requested DOM."""
        if not self.dom_restricted:
            return ()
        min_dom = min(self.doms)
        if min_dom <= 28:
            return ()
        skipped: list[int] = []
        for m in sorted(self.months):
            common_max = 28 if m == 2 else DAYS_IN_MONTH_MAX[m]
            if not any(d <= common_max for d in self.doms):
                skipped.append(m)
        return tuple(skipped)

    @property
    def is_leap_day_only(self) -> bool:
        """True if the expression only matches February 29."""
        return self.dom_restricted and self.months == frozenset({2}) and self.doms == frozenset({29})

    def matches_day(self, year: int, month: int, day: int) -> bool:
        """Return True if the given calendar date matches month, DOM, and DOW rules."""
        if month not in self.months:
            return False
        cron_dow = (datetime(year, month, day).weekday() + 1) % 7
        dom_match = day in self.doms
        dow_match = cron_dow in self.dows
        if self.dom_restricted and self.dow_restricted:
            return dom_match or dow_match
        return dom_match and dow_match

    def matches_local(self, dt: datetime) -> bool:
        """Return True if a local wall-clock datetime matches this cron expression."""
        return (
            dt.minute in self.minutes
            and dt.hour in self.hours
            and self.matches_day(dt.year, dt.month, dt.day)
        )

    def iter_runs_utc(
        self,
        start_utc: datetime,
        end_utc: datetime,
        tz_name: str = "UTC",
        max_runs: int | None = None,
    ) -> Iterator[datetime]:
        """Yield exact UTC fire datetimes in [start_utc, end_utc) evaluated in `tz_name`."""
        if start_utc.tzinfo is None:
            start_utc = start_utc.replace(tzinfo=timezone.utc)
        else:
            start_utc = start_utc.astimezone(timezone.utc)
        if end_utc.tzinfo is None:
            end_utc = end_utc.replace(tzinfo=timezone.utc)
        else:
            end_utc = end_utc.astimezone(timezone.utc)
        if end_utc <= start_utc or self.is_impossible_date:
            return

        tz = ZoneInfo(tz_name)
        sorted_hours = sorted(self.hours)
        sorted_minutes = sorted(self.minutes)

        local_start_date = (start_utc.astimezone(tz) - timedelta(days=1)).date()
        local_end_date = (end_utc.astimezone(tz) + timedelta(days=1)).date()

        emitted = 0
        current_date = local_start_date
        seen_utc: set[datetime] = set()

        while current_date <= local_end_date:
            year = current_date.year
            month = current_date.month
            day = current_date.day

            if month not in self.months:
                if month == 12:
                    current_date = current_date.replace(year=year + 1, month=1, day=1)
                else:
                    current_date = current_date.replace(month=month + 1, day=1)
                continue

            if self.matches_day(year, month, day):
                for hour in sorted_hours:
                    for minute in sorted_minutes:
                        local_dt = datetime(year, month, day, hour, minute, 0, tzinfo=tz, fold=0)
                        utc_dt = local_dt.astimezone(timezone.utc)
                        roundtrip = utc_dt.astimezone(tz)
                        if (
                            roundtrip.year != year
                            or roundtrip.month != month
                            or roundtrip.day != day
                            or roundtrip.hour != hour
                            or roundtrip.minute != minute
                        ):
                            continue
                        if start_utc <= utc_dt < end_utc and utc_dt not in seen_utc:
                            seen_utc.add(utc_dt)
                            yield utc_dt
                            emitted += 1
                            if max_runs is not None and emitted >= max_runs:
                                return

            current_date += timedelta(days=1)

    def min_interval_minutes(
        self,
        tz_name: str = "UTC",
        sample_start: datetime | None = None,
    ) -> int | None:
        """Compute the minimum gap in minutes between consecutive runs over a sample window."""
        if self.is_impossible_date:
            return None
        start = sample_start or datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(days=400)
        prev: datetime | None = None
        min_gap: int | None = None
        for run in self.iter_runs_utc(start, end, tz_name=tz_name, max_runs=200):
            if prev is not None:
                gap = int((run - prev).total_seconds() // 60)
                if gap > 0 and (min_gap is None or gap < min_gap):
                    min_gap = gap
                    if min_gap == 1:
                        return 1
            prev = run
        return min_gap

    def explain(self) -> str:
        """Return a concise human-readable explanation of this cron expression."""
        parts = self.normalized.split()
        min_f, hr_f, dom_f, mon_f, dow_f = parts
        pieces: list[str] = []

        if min_f == "*" and hr_f == "*":
            pieces.append("Every minute")
        elif min_f.startswith("*/") and hr_f == "*":
            pieces.append(f"Every {min_f[2:]} minutes")
        elif hr_f == "*":
            pieces.append(f"At minute {min_f} of every hour")
        elif hr_f.startswith("*/"):
            pieces.append(f"At minute {min_f}, every {hr_f[2:]} hours")
        else:
            pieces.append(f"At {hr_f}:{min_f.zfill(2) if min_f.isdigit() else min_f}")

        if self.dom_restricted and self.dow_restricted:
            pieces.append(f"on day-of-month {dom_f} OR day-of-week {dow_f}")
        elif self.dom_restricted:
            pieces.append(f"on day-of-month {dom_f}")
        elif self.dow_restricted:
            pieces.append(f"on day-of-week {dow_f}")

        if mon_f != "*":
            pieces.append(f"in month {mon_f}")

        return ", ".join(pieces)


def _parse_atom(token: str, min_val: int, max_val: int, names: dict[str, int] | None, field_name: str) -> int:
    low = token.lower()
    if names and low in names:
        return names[low]
    if not token.isdigit():
        raise CronError(f"Invalid value '{token}' in {field_name} field")
    val = int(token)
    if val < min_val or val > max_val:
        raise CronError(f"Value {val} out of range [{min_val}..{max_val}] in {field_name} field")
    return val


def _parse_field(
    raw_field: str,
    field_name: str,
    min_val: int,
    max_val: int,
    names: dict[str, int] | None,
    uneven_out: list[UnevenStepInfo],
) -> tuple[frozenset[int], bool]:
    """Parse a single cron field into (matching_values, is_restricted)."""
    if not raw_field:
        raise CronError(f"Empty {field_name} field")
    if not _TOKEN_RE.match(raw_field):
        raise CronError(f"Unsupported characters in {field_name} field: '{raw_field}'")

    is_restricted = raw_field != "*"
    values: set[int] = set()
    field_span = (max_val - min_val + 1) if field_name != "day-of-week" else 7

    for part in raw_field.split(","):
        if not part:
            raise CronError(f"Empty list item in {field_name} field: '{raw_field}'")

        step = 1
        base = part
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[0] or not pieces[1]:
                raise CronError(f"Invalid step syntax '{part}' in {field_name} field")
            base, step_str = pieces
            if not step_str.isdigit():
                raise CronError(f"Invalid step '{step_str}' in {field_name} field")
            step = int(step_str)
            if step <= 0:
                raise CronError(f"Step must be >= 1 in {field_name} field: '{part}'")
            if step > field_span:
                raise CronError(f"Step {step} exceeds span ({field_span}) in {field_name} field: '{part}'")

        if base == "*":
            start, end = min_val, max_val
            if field_name == "day-of-week":
                end = 6
            if step > 1 and field_name in ("minute", "hour") and (field_span % step != 0):
                uneven_out.append(UnevenStepInfo(field_name, part, step, field_span))
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2 or not bounds[0] or not bounds[1]:
                raise CronError(f"Invalid range '{base}' in {field_name} field")
            start = _parse_atom(bounds[0], min_val, max_val, names, field_name)
            end = _parse_atom(bounds[1], min_val, max_val, names, field_name)
            if field_name == "day-of-week" and end == 0 and start > 0 and bounds[1].lower() == "sun":
                end = 7
            if start > end:
                raise CronError(f"Reversed range '{base}' in {field_name} field")
            if (
                step > 1
                and field_name in ("minute", "hour")
                and start == min_val
                and end == max_val
                and (field_span % step != 0)
            ):
                uneven_out.append(UnevenStepInfo(field_name, part, step, field_span))
        else:
            val = _parse_atom(base, min_val, max_val, names, field_name)
            if "/" in part:
                start = val
                end = 6 if field_name == "day-of-week" else max_val
            else:
                start = val
                end = val

        for v in range(start, end + 1, step):
            if field_name == "day-of-week" and v == 7:
                values.add(0)
            else:
                values.add(v)

    if not values:
        raise CronError(f"Field {field_name} matched no values: '{raw_field}'")

    if raw_field == "*/1":
        is_restricted = False

    return frozenset(values), is_restricted


def parse_cron(expression: str) -> CronExpression:
    """Parse and validate a 5-field cron expression or standard @macro."""
    if not isinstance(expression, str):
        raise CronError("Cron expression must be a string")
    raw = expression.strip()
    if not raw:
        raise CronError("Cron expression is empty")
    if len(raw) > MAX_EXPR_LENGTH:
        raise CronError(f"Cron expression exceeds maximum length ({MAX_EXPR_LENGTH} chars)")
    if any(ord(ch) < 32 and ch not in ("\t",) for ch in raw):
        raise CronError("Cron expression contains control characters")

    low = raw.lower()
    is_macro = False
    if low in UNSUPPORTED_MACROS:
        raise CronError(f"Macro '{raw}' is event-driven (boot time) and has no fixed calendar schedule")
    if low in MACROS:
        normalized = MACROS[low]
        is_macro = True
    elif low.startswith("@"):
        raise CronError(f"Unknown cron macro '{raw}'")
    else:
        normalized = " ".join(raw.split())

    fields = normalized.split(" ")
    if len(fields) != 5:
        hint = " (6/7-field Quartz/seconds syntax is not supported in v0.1)" if len(fields) in (6, 7) else ""
        raise CronError(f"Expected 5 cron fields, got {len(fields)}: '{raw}'{hint}")

    uneven: list[UnevenStepInfo] = []
    parsed_sets: list[frozenset[int]] = []
    restricted_flags: list[bool] = []

    for field_text, (fname, fmin, fmax, fnames) in zip(fields, _FIELD_SPECS):
        vals, restricted = _parse_field(field_text, fname, fmin, fmax, fnames, uneven)
        parsed_sets.append(vals)
        restricted_flags.append(restricted)

    return CronExpression(
        raw=raw,
        normalized=normalized,
        minutes=parsed_sets[0],
        hours=parsed_sets[1],
        doms=parsed_sets[2],
        months=parsed_sets[3],
        dows=parsed_sets[4],
        dom_restricted=restricted_flags[2],
        dow_restricted=restricted_flags[4],
        is_macro=is_macro,
        uneven_steps=tuple(uneven),
    )


def days_in_month(year: int, month: int) -> int:
    """Helper returning the number of days in (year, month)."""
    return calendar.monthrange(year, month)[1]
