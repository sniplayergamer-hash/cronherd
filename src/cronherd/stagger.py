"""Deterministic cadence-preserving phase-shift stagger optimizer."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from .cron import CronError, parse_cron
from .discover import ScheduledJob
from .simulator import simulate_fleet

_PRIME_PRIORITY: tuple[int, ...] = (
    3, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59,
    2, 4, 8, 14, 16, 22, 26, 28, 32, 34, 38, 44, 46, 52, 56, 58,
    1, 6, 9, 12, 18, 21, 24, 27, 33, 36, 39, 42, 48, 49, 51, 54, 57,
    5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 0,
)

_STEP_RE = re.compile(r"^(?:\*|(\d+)-59)/(\d+)$")


@dataclass(frozen=True)
class StaggerProposal:
    job_name: str
    source_path: str
    line_number: int
    source_kind: str
    timezone: str
    old_schedule: str
    new_schedule: str
    offset_minutes: int
    reason: str


@dataclass
class StaggerPlan:
    days: int
    before_peak: int
    after_peak: int
    before_burst_minutes: int
    after_burst_minutes: int
    proposals: list[StaggerProposal] = field(default_factory=list)


def _extract_shiftable_minute_pattern(normalized_expr: str) -> tuple[str, int, int] | None:
    """Detect whether the minute field can be cleanly phase-shifted while preserving exact cadence."""
    min_field = normalized_expr.split(" ")[0]
    if min_field.isdigit():
        return ("fixed", int(min_field), 60)

    m = _STEP_RE.match(min_field)
    if m:
        start_val = int(m.group(1)) if m.group(1) is not None else 0
        step = int(m.group(2))
        if 2 <= step <= 30 and 60 % step == 0 and 0 <= start_val < step:
            return ("step", start_val, step)

    return None


def _build_shifted_expression(
    normalized_expr: str,
    kind: str,
    new_offset: int,
    period: int,
    explicit_list: bool = False,
) -> str:
    parts = normalized_expr.split(" ")
    if kind == "fixed":
        parts[0] = str(new_offset)
    else:
        if explicit_list:
            vals = [str(m) for m in range(new_offset, 60, period)]
            parts[0] = ",".join(vals)
        elif new_offset == 0:
            parts[0] = f"*/{period}"
        else:
            parts[0] = f"{new_offset}-59/{period}"
    return " ".join(parts)


def _candidate_offsets(period: int, avoid_zero: bool) -> list[int]:
    order = [o for o in _PRIME_PRIORITY if o < period]
    seen = set(order)
    for o in range(period):
        if o not in seen:
            order.append(o)
    if avoid_zero and 0 in order:
        order.remove(0)
        order.append(0)
    return order


def optimize_stagger(
    jobs: list[ScheduledJob],
    start_utc: datetime | None = None,
    days: int = 7,
    max_concurrent: int = 1,
    explicit_list: bool = False,
) -> StaggerPlan:
    """Compute cadence-preserving minute phase shifts to minimize peak fleet concurrency."""
    if start_utc is None:
        start_utc = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    elif start_utc.tzinfo is None:
        start_utc = start_utc.replace(tzinfo=timezone.utc)
    else:
        start_utc = start_utc.astimezone(timezone.utc)

    days = max(1, min(int(days), 31))
    end_utc = start_utc + timedelta(days=days)
    target = max(1, int(max_concurrent))

    before_sim = simulate_fleet(jobs, start_utc=start_utc, days=days, burst_threshold=target + 1)
    before_bursts = before_sim.total_burst_minutes

    occupancy: Counter[datetime] = Counter()
    job_runs: dict[int, list[datetime]] = {}
    for idx, expr in before_sim.parsed_expressions.items():
        runs = list(expr.iter_runs_utc(start_utc, end_utc, tz_name=jobs[idx].timezone))
        job_runs[idx] = runs
        for r in runs:
            occupancy[r] += 1

    candidate_indices: list[int] = []
    for idx, runs in job_runs.items():
        job = jobs[idx]
        expr = before_sim.parsed_expressions[idx]
        if _extract_shiftable_minute_pattern(expr.normalized) is None:
            continue
        in_burst = any(occupancy[r] > target for r in runs)
        gha_zero = job.source_kind == "github_actions" and 0 in expr.minutes
        if in_burst or gha_zero:
            candidate_indices.append(idx)

    candidate_indices.sort(key=lambda i: (-len(job_runs[i]), jobs[i].source_path, jobs[i].line_number))

    updated_jobs = list(jobs)
    proposals: list[StaggerProposal] = []

    for idx in candidate_indices:
        job = updated_jobs[idx]
        expr = before_sim.parsed_expressions[idx]
        pattern = _extract_shiftable_minute_pattern(expr.normalized)
        if pattern is None:
            continue

        kind, cur_offset, period = pattern
        cur_runs = job_runs[idx]
        cur_peak_for_job = max((occupancy[r] for r in cur_runs), default=0)
        gha_zero = job.source_kind == "github_actions" and 0 in expr.minutes
        if cur_peak_for_job <= target and not gha_zero:
            continue

        for r in cur_runs:
            occupancy[r] -= 1
            if occupancy[r] <= 0:
                del occupancy[r]

        best_offset = cur_offset
        best_expr_str = job.schedule
        best_runs = cur_runs
        best_score: tuple[int, int, int] | None = None

        avoid_zero = job.source_kind == "github_actions"
        for cand_offset in _candidate_offsets(period, avoid_zero=avoid_zero):
            cand_str = _build_shifted_expression(
                expr.normalized, kind, cand_offset, period, explicit_list=explicit_list
            )
            try:
                cand_expr = parse_cron(cand_str)
            except CronError:
                continue
            cand_runs = list(cand_expr.iter_runs_utc(start_utc, end_utc, tz_name=job.timezone))
            if not cand_runs:
                continue
            max_after = max(occupancy[r] + 1 for r in cand_runs)
            excess = sum(max(0, (occupancy[r] + 1) - target) for r in cand_runs)
            zero_penalty = 1 if (avoid_zero and 0 in cand_expr.minutes) else 0
            score = (max_after, excess, zero_penalty)
            if best_score is None or score < best_score:
                best_score = score
                best_offset = cand_offset
                best_expr_str = cand_str
                best_runs = cand_runs
                if score == (1, 0, 0):
                    break

        for r in best_runs:
            occupancy[r] += 1
        job_runs[idx] = best_runs

        if best_offset != cur_offset:
            reason = (
                "Avoid GitHub Actions :00 UTC queue congestion and reduce burst overlap"
                if gha_zero
                else f"Reduce same-minute burst concurrency (was {cur_peak_for_job} concurrent)"
            )
            updated_jobs[idx] = replace(job, schedule=best_expr_str)
            proposals.append(
                StaggerProposal(
                    job_name=job.name,
                    source_path=job.source_path,
                    line_number=job.line_number,
                    source_kind=job.source_kind,
                    timezone=job.timezone,
                    old_schedule=job.schedule,
                    new_schedule=best_expr_str,
                    offset_minutes=best_offset,
                    reason=reason,
                )
            )

    after_sim = simulate_fleet(updated_jobs, start_utc=start_utc, days=days, burst_threshold=target + 1)

    return StaggerPlan(
        days=days,
        before_peak=before_sim.peak_same_minute,
        after_peak=after_sim.peak_same_minute,
        before_burst_minutes=before_bursts,
        after_burst_minutes=after_sim.total_burst_minutes,
        proposals=proposals,
    )
