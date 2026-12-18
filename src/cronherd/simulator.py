"""Multi-timezone UTC fleet timeline simulator and sweep-line overlap engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .cron import CronError, CronExpression, parse_cron
from .discover import ScheduledJob
from .tz import validate_timezone

MAX_RUNS_PER_JOB_DEFAULT = 20000


@dataclass(frozen=True)
class BurstEvent:
    utc_time: datetime
    count: int
    job_names: tuple[str, ...]
    job_indices: tuple[int, ...]


@dataclass(frozen=True)
class OverlapEvent:
    utc_start: datetime
    utc_end: datetime
    concurrency: int
    job_names: tuple[str, ...]
    job_indices: tuple[int, ...] = field(default_factory=tuple)
    group: str | None = None


@dataclass
class SimulationResult:
    start_utc: datetime
    end_utc: datetime
    days: int
    total_jobs: int
    active_jobs: int
    total_runs: int
    peak_same_minute: int
    peak_same_minute_utc: datetime | None
    peak_active_concurrency: int
    peak_active_utc: datetime | None
    minute_histogram: list[int]  # length 60 (UTC minute 0..59)
    total_burst_minutes: int = 0
    bursts: list[BurstEvent] = field(default_factory=list)
    overlaps: list[OverlapEvent] = field(default_factory=list)
    group_overlaps: list[OverlapEvent] = field(default_factory=list)
    job_run_counts: dict[int, int] = field(default_factory=dict)
    parsed_expressions: dict[int, CronExpression] = field(default_factory=dict)
    parse_errors: dict[int, str] = field(default_factory=dict)
    tz_errors: dict[int, str] = field(default_factory=dict)


def _sweep_overlaps(
    intervals: list[tuple[datetime, datetime, int, str]],
    group: str | None = None,
    max_events: int = 25,
) -> tuple[int, datetime | None, list[OverlapEvent]]:
    """O(M log M) sweep-line algorithm for exact peak active concurrency and overlap windows."""
    if not intervals:
        return 0, None, []

    events: list[tuple[datetime, int, int, str]] = []
    for start, end, idx, name in intervals:
        if end <= start:
            continue
        events.append((start, 1, idx, name))
        events.append((end, 0, idx, name))

    if not events:
        return 0, None, []

    events.sort(key=lambda e: (e[0], e[1], e[2]))

    active: dict[int, str] = {}
    peak = 0
    peak_utc: datetime | None = None
    overlaps: list[OverlapEvent] = []

    i = 0
    n = len(events)
    while i < n:
        ts = events[i][0]
        while i < n and events[i][0] == ts:
            _, kind, jidx, jname = events[i]
            if kind == 0:
                active.pop(jidx, None)
            else:
                active[jidx] = jname
            i += 1

        cur_count = len(active)
        if cur_count > peak:
            peak = cur_count
            peak_utc = ts

        if cur_count >= 2 and i < n and len(overlaps) < max_events:
            next_ts = events[i][0]
            if next_ts > ts:
                ordered = sorted(active.items(), key=lambda kv: (kv[1], kv[0]))
                indices = tuple(k for k, _ in ordered)
                names = tuple(v for _, v in ordered)
                if not overlaps or overlaps[-1].utc_end != ts or overlaps[-1].job_indices != indices:
                    overlaps.append(
                        OverlapEvent(
                            utc_start=ts,
                            utc_end=next_ts,
                            concurrency=cur_count,
                            job_names=names,
                            job_indices=indices,
                            group=group,
                        )
                    )

    return peak, peak_utc, overlaps


def simulate_fleet(
    jobs: list[ScheduledJob],
    start_utc: datetime | None = None,
    days: int = 7,
    burst_threshold: int = 2,
    max_runs_per_job: int = MAX_RUNS_PER_JOB_DEFAULT,
    max_bursts_reported: int = 50,
) -> SimulationResult:
    """Simulate a fleet of scheduled jobs across their timezones into a unified UTC timeline."""
    if start_utc is None:
        now = datetime.now(timezone.utc)
        start_utc = now.replace(minute=0, second=0, microsecond=0)
    elif start_utc.tzinfo is None:
        start_utc = start_utc.replace(tzinfo=timezone.utc)
    else:
        start_utc = start_utc.astimezone(timezone.utc)

    days = max(1, min(int(days), 366))
    end_utc = start_utc + timedelta(days=days)

    parsed_expressions: dict[int, CronExpression] = {}
    parse_errors: dict[int, str] = {}
    tz_errors: dict[int, str] = {}
    minute_buckets: dict[datetime, list[int]] = defaultdict(list)
    minute_histogram = [0] * 60
    job_run_counts: dict[int, int] = {}
    all_intervals: list[tuple[datetime, datetime, int, str]] = []
    group_intervals: dict[str, list[tuple[datetime, datetime, int, str]]] = defaultdict(list)

    active_jobs = 0
    total_runs = 0

    for idx, job in enumerate(jobs):
        if job.suspended:
            continue

        tz_ok, tz_err = validate_timezone(job.timezone)
        if not tz_ok:
            tz_errors[idx] = tz_err or f"Invalid timezone: {job.timezone}"
            continue

        try:
            expr = parse_cron(job.schedule)
        except CronError as exc:
            parse_errors[idx] = str(exc)
            continue

        parsed_expressions[idx] = expr
        active_jobs += 1

        runs = 0
        dur_delta = timedelta(minutes=job.duration_minutes) if job.duration_minutes > 0 else None
        for run_utc in expr.iter_runs_utc(start_utc, end_utc, tz_name=job.timezone, max_runs=max_runs_per_job):
            minute_buckets[run_utc].append(idx)
            minute_histogram[run_utc.minute] += 1
            runs += 1
            if dur_delta is not None:
                interval = (run_utc, run_utc + dur_delta, idx, job.name)
                all_intervals.append(interval)
                if job.group:
                    group_intervals[job.group].append(interval)
        job_run_counts[idx] = runs
        total_runs += runs

    peak_same_minute = 0
    peak_same_minute_utc: datetime | None = None
    all_bursts: list[BurstEvent] = []

    for utc_dt, jindices in sorted(minute_buckets.items()):
        cnt = len(jindices)
        if cnt > peak_same_minute:
            peak_same_minute = cnt
            peak_same_minute_utc = utc_dt
        if cnt >= burst_threshold:
            all_bursts.append(
                BurstEvent(
                    utc_time=utc_dt,
                    count=cnt,
                    job_names=tuple(jobs[i].name for i in jindices),
                    job_indices=tuple(jindices),
                )
            )

    total_burst_minutes = len(all_bursts)
    all_bursts.sort(key=lambda b: (-b.count, b.utc_time))
    bursts = all_bursts[:max_bursts_reported]

    peak_active, peak_active_utc, overlaps = _sweep_overlaps(all_intervals, group=None)
    group_overlaps: list[OverlapEvent] = []
    for grp, g_intervals in sorted(group_intervals.items()):
        _, _, g_ov = _sweep_overlaps(g_intervals, group=grp, max_events=10)
        group_overlaps.extend(g_ov)

    if peak_active == 0 and peak_same_minute > 0:
        peak_active = peak_same_minute
        peak_active_utc = peak_same_minute_utc

    return SimulationResult(
        start_utc=start_utc,
        end_utc=end_utc,
        days=days,
        total_jobs=len(jobs),
        active_jobs=active_jobs,
        total_runs=total_runs,
        peak_same_minute=peak_same_minute,
        peak_same_minute_utc=peak_same_minute_utc,
        peak_active_concurrency=peak_active,
        peak_active_utc=peak_active_utc,
        minute_histogram=minute_histogram,
        total_burst_minutes=total_burst_minutes,
        bursts=bursts,
        overlaps=overlaps,
        group_overlaps=group_overlaps,
        job_run_counts=job_run_counts,
        parsed_expressions=parsed_expressions,
        parse_errors=parse_errors,
        tz_errors=tz_errors,
    )
