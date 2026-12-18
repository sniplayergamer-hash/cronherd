"""IANA timezone validation and DST spring-forward gap / fall-back fold detection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .cron import CronExpression


@dataclass(frozen=True)
class DSTTransition:
    tz_name: str
    utc_time: datetime
    offset_before_minutes: int
    offset_after_minutes: int
    delta_minutes: int  # >0 = spring-forward gap, <0 = fall-back fold
    local_before: datetime
    local_after: datetime

    @property
    def kind(self) -> str:
        return "spring_gap" if self.delta_minutes > 0 else "fall_fold"


@dataclass(frozen=True)
class DSTHazard:
    tz_name: str
    kind: str  # "spring_gap" | "fall_fold"
    transition_utc: datetime
    affected_local_time: str  # e.g. "2026-03-08 02:30"
    delta_minutes: int
    detail: str


def validate_timezone(tz_name: str) -> tuple[bool, str | None]:
    """Validate an IANA timezone name using stdlib zoneinfo with strict path-traversal guards."""
    if not tz_name or not isinstance(tz_name, str):
        return False, "Timezone name is empty"
    cleaned = tz_name.strip()
    if not cleaned:
        return False, "Timezone name is empty"
    if len(cleaned) > 128:
        return False, "Timezone name exceeds maximum length (128)"
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        return False, f"Invalid control or whitespace characters in timezone '{cleaned}'"
    if cleaned.startswith("/") or cleaned.startswith("\\") or ".." in cleaned or "\\" in cleaned:
        return False, f"Invalid path characters in timezone '{cleaned}'"
    try:
        ZoneInfo(cleaned)
        return True, None
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        return False, f"Unknown IANA timezone '{cleaned}': {exc}"


def _utc_offset_minutes(tz: ZoneInfo, utc_dt: datetime) -> int:
    offset = utc_dt.astimezone(tz).utcoffset()
    if offset is None:
        return 0
    return int(offset.total_seconds() // 60)


def find_dst_transitions(
    tz_name: str,
    start_utc: datetime,
    end_utc: datetime,
) -> list[DSTTransition]:
    """Find all UTC offset transitions in [start_utc, end_utc) for an IANA timezone."""
    if start_utc.tzinfo is None:
        start_utc = start_utc.replace(tzinfo=timezone.utc)
    else:
        start_utc = start_utc.astimezone(timezone.utc)
    if end_utc.tzinfo is None:
        end_utc = end_utc.replace(tzinfo=timezone.utc)
    else:
        end_utc = end_utc.astimezone(timezone.utc)

    if end_utc <= start_utc:
        return []

    tz = ZoneInfo(tz_name)
    transitions: list[DSTTransition] = []

    step = timedelta(hours=6)
    probe = start_utc
    prev_offset = _utc_offset_minutes(tz, probe)

    while probe < end_utc:
        nxt = min(probe + step, end_utc)
        nxt_offset = _utc_offset_minutes(tz, nxt)
        if nxt_offset != prev_offset:
            lo = probe
            hi = nxt
            while (hi - lo) > timedelta(minutes=1):
                mid = lo + (hi - lo) // 2
                mid = mid.replace(second=0, microsecond=0)
                if mid <= lo:
                    mid = lo + timedelta(minutes=1)
                if _utc_offset_minutes(tz, mid) == prev_offset:
                    lo = mid
                else:
                    hi = mid
            before_utc = hi - timedelta(minutes=1)
            transitions.append(
                DSTTransition(
                    tz_name=tz_name,
                    utc_time=hi,
                    offset_before_minutes=prev_offset,
                    offset_after_minutes=nxt_offset,
                    delta_minutes=nxt_offset - prev_offset,
                    local_before=before_utc.astimezone(tz),
                    local_after=hi.astimezone(tz),
                )
            )
            prev_offset = nxt_offset
        probe = nxt

    return transitions


def analyze_dst_hazards(
    expr: CronExpression,
    tz_name: str,
    start_utc: datetime,
    end_utc: datetime,
    max_hazards: int = 10,
) -> list[DSTHazard]:
    """Detect whether a cron expression lands inside DST spring-forward gaps or fall-back folds."""
    ok, _ = validate_timezone(tz_name)
    if not ok or expr.is_impossible_date:
        return []

    transitions = find_dst_transitions(tz_name, start_utc, end_utc)
    if not transitions:
        return []

    hazards: list[DSTHazard] = []
    for tr in transitions:
        if len(hazards) >= max_hazards:
            break
        if tr.delta_minutes > 0:
            gap_start_naive = tr.local_before.replace(tzinfo=None) + timedelta(minutes=1)
            gap_end_naive = tr.local_after.replace(tzinfo=None)
            cursor = gap_start_naive
            while cursor < gap_end_naive:
                if expr.matches_local(cursor):
                    hazards.append(
                        DSTHazard(
                            tz_name=tz_name,
                            kind="spring_gap",
                            transition_utc=tr.utc_time,
                            affected_local_time=cursor.strftime("%Y-%m-%d %H:%M"),
                            delta_minutes=tr.delta_minutes,
                            detail=(
                                f"Wall time {cursor.strftime('%Y-%m-%d %H:%M')} does not exist in {tz_name} "
                                f"(DST spring-forward +{tr.delta_minutes}m at {tr.utc_time.strftime('%Y-%m-%dT%H:%MZ')}); "
                                f"job may be skipped or coalesced depending on scheduler."
                            ),
                        )
                    )
                    break
                cursor += timedelta(minutes=1)
        elif tr.delta_minutes < 0:
            fold_start_naive = tr.local_after.replace(tzinfo=None)
            fold_end_naive = fold_start_naive + timedelta(minutes=abs(tr.delta_minutes))
            cursor = fold_start_naive
            while cursor < fold_end_naive:
                if expr.matches_local(cursor):
                    hazards.append(
                        DSTHazard(
                            tz_name=tz_name,
                            kind="fall_fold",
                            transition_utc=tr.utc_time,
                            affected_local_time=cursor.strftime("%Y-%m-%d %H:%M"),
                            delta_minutes=tr.delta_minutes,
                            detail=(
                                f"Wall time {cursor.strftime('%Y-%m-%d %H:%M')} occurs twice in {tz_name} "
                                f"(DST fall-back {tr.delta_minutes}m at {tr.utc_time.strftime('%Y-%m-%dT%H:%MZ')}); "
                                f"job risks duplicate execution or 1-hour drift across schedulers."
                            ),
                        )
                    )
                    break
                cursor += timedelta(minutes=1)

    return hazards
