"""Deterministic 14-rule cron fleet auditing engine (CH001-CH014)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .discover import ScheduledJob
from .simulator import SimulationResult, simulate_fleet
from .tz import analyze_dst_hazards

RULE_CATALOG: dict[str, tuple[str, str]] = {
    "CH001": ("Invalid cron syntax", "Cron expression failed 5-field POSIX/Vixie syntax validation."),
    "CH002": ("DOM + DOW OR-semantics trap", "Setting both day-of-month and day-of-week runs on EITHER date, not only their intersection."),
    "CH003": ("Uneven step cadence", "Step divisor does not evenly divide field span, causing alternating uneven intervals."),
    "CH004": ("Impossible or rare calendar date", "Day-of-month + month combination never fires or silently skips shorter months."),
    "CH005": ("DST spring-forward skipped run", "Local wall time falls inside a non-existent DST spring-forward gap."),
    "CH006": ("DST fall-back ambiguous run", "Local wall time occurs twice during a DST fall-back fold."),
    "CH007": ("Thundering herd burst", "Multiple jobs fire at the exact same UTC minute, exceeding concurrency threshold."),
    "CH008": ("Self-overlap / re-entrancy risk", "Declared job duration meets or exceeds minimum interval, or K8s CronJob allows concurrent overlap."),
    "CH009": ("Cross-job duration overlap", "Multiple jobs with declared durations execute concurrently (especially on a shared resource group)."),
    "CH010": ("GitHub Actions :00 congestion", "GitHub Actions workflows scheduled at minute :00 experience heavy platform queue delays."),
    "CH011": ("GitHub Actions sub-5-minute schedule", "GitHub Actions does not support schedules more frequent than every 5 minutes."),
    "CH012": ("Unpinned timezone", "Job relies on implicit scheduler default timezone instead of an explicit IANA timezone."),
    "CH013": ("Duplicate schedule", "Identical cron expression and timezone declared by multiple jobs."),
    "CH014": ("Invalid IANA timezone", "Timezone string is not a valid IANA zoneinfo identifier."),
}

SEVERITY_RANK: dict[str, int] = {"error": 3, "warning": 2, "info": 1}


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str  # "error" | "warning" | "info"
    message: str
    source_path: str
    line_number: int
    job_name: str
    schedule: str = ""
    suggestion: str | None = None


@dataclass
class AnalysisReport:
    jobs: list[ScheduledJob]
    simulation: SimulationResult
    findings: list[Finding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "info")


def analyze_fleet(
    jobs: list[ScheduledJob],
    start_utc: datetime | None = None,
    days: int = 7,
    dst_days: int = 366,
    max_concurrent: int = 3,
    require_tz: bool = False,
    warnings: list[str] | None = None,
) -> AnalysisReport:
    """Run full fleet simulation, DST audit, and all 14 deterministic rules."""
    if start_utc is None:
        start_utc = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    elif start_utc.tzinfo is None:
        start_utc = start_utc.replace(tzinfo=timezone.utc)
    else:
        start_utc = start_utc.astimezone(timezone.utc)

    sim = simulate_fleet(
        jobs,
        start_utc=start_utc,
        days=days,
        burst_threshold=max(2, max_concurrent),
        max_bursts_reported=500,
    )

    findings: list[Finding] = []
    dst_end = start_utc + timedelta(days=max(1, min(dst_days, 732)))
    seen_signatures: dict[tuple[str, str], list[ScheduledJob]] = defaultdict(list)
    job_by_name: dict[str, ScheduledJob] = {j.name: j for j in jobs}

    for idx, job in enumerate(jobs):
        if job.suspended:
            continue

        if idx in sim.tz_errors:
            findings.append(
                Finding(
                    rule_id="CH014",
                    severity="error",
                    message=sim.tz_errors[idx],
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Use a valid IANA timezone name such as 'UTC', 'America/New_York', or 'Europe/Berlin'.",
                )
            )
            continue

        if idx in sim.parse_errors:
            err_msg = sim.parse_errors[idx]
            sev = "info" if "@reboot" in job.schedule.lower() else "error"
            findings.append(
                Finding(
                    rule_id="CH001",
                    severity=sev,
                    message=err_msg,
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                )
            )
            continue

        expr = sim.parsed_expressions[idx]
        seen_signatures[(expr.normalized, job.timezone)].append(job)

        if expr.has_dom_dow_or_trap:
            findings.append(
                Finding(
                    rule_id="CH002",
                    severity="warning",
                    message=(
                        f"Both day-of-month and day-of-week are set in '{job.schedule}': "
                        "POSIX/Vixie cron triggers on EITHER condition (OR), not only their intersection."
                    ),
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Use '*' in either day-of-month or day-of-week and guard the other condition in the script if AND is intended.",
                )
            )

        for step_info in expr.uneven_steps:
            findings.append(
                Finding(
                    rule_id="CH003",
                    severity="warning",
                    message=(
                        f"Uneven step '{step_info.token}' in {step_info.field_name} field: "
                        f"{step_info.step} does not divide {step_info.field_span}, causing alternating gaps."
                    ),
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Choose a divisor of 60 (for minutes: 2, 3, 4, 5, 6, 10, 12, 15, 20, 30) or 24 (for hours: 2, 3, 4, 6, 8, 12).",
                )
            )

        if expr.is_impossible_date:
            findings.append(
                Finding(
                    rule_id="CH004",
                    severity="error",
                    message=f"Impossible calendar date in '{job.schedule}': no calendar date matches this month/day combination.",
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                )
            )
        elif expr.is_leap_day_only:
            findings.append(
                Finding(
                    rule_id="CH004",
                    severity="warning",
                    message=f"Leap-day-only schedule '{job.schedule}' only fires on February 29 (once every 4 years).",
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                )
            )
        elif expr.skipped_months_for_dom:
            months_str = ",".join(str(m) for m in expr.skipped_months_for_dom)
            findings.append(
                Finding(
                    rule_id="CH004",
                    severity="warning",
                    message=(
                        f"Day-of-month in '{job.schedule}' silently skips shorter months ({months_str}) in common years."
                    ),
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Use day 1..28 for guaranteed monthly execution across all months.",
                )
            )

        if job.timezone.upper() not in ("UTC", "ETC/UTC", "GMT"):
            hazards = analyze_dst_hazards(expr, job.timezone, start_utc, dst_end)
            seen_kinds: set[str] = set()
            for hz in hazards:
                if hz.kind in seen_kinds:
                    continue
                seen_kinds.add(hz.kind)
                if hz.kind == "spring_gap":
                    findings.append(
                        Finding(
                            rule_id="CH005",
                            severity="warning",
                            message=hz.detail,
                            source_path=job.source_path,
                            line_number=job.line_number,
                            job_name=job.name,
                            schedule=job.schedule,
                            suggestion="Pin the schedule to UTC or move the local hour outside the 01:00-03:59 DST transition window.",
                        )
                    )
                elif hz.kind == "fall_fold":
                    findings.append(
                        Finding(
                            rule_id="CH006",
                            severity="warning",
                            message=hz.detail,
                            source_path=job.source_path,
                            line_number=job.line_number,
                            job_name=job.name,
                            schedule=job.schedule,
                            suggestion="Pin the schedule to UTC or ensure the job is idempotent / uses a lock.",
                        )
                    )

        min_gap = expr.min_interval_minutes(tz_name=job.timezone, sample_start=start_utc)
        if min_gap is not None and job.duration_minutes > 0 and job.duration_minutes >= min_gap:
            findings.append(
                Finding(
                    rule_id="CH008",
                    severity="warning",
                    message=(
                        f"Self-overlap risk: declared duration ({job.duration_minutes:.1f}m) >= "
                        f"minimum interval ({min_gap}m) for '{job.schedule}'."
                    ),
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Increase interval, shorten job runtime, or enforce concurrencyPolicy: Forbid / flock.",
                )
            )
        elif (
            job.source_kind == "kubernetes"
            and (job.concurrency_policy or "Allow") == "Allow"
            and min_gap is not None
            and min_gap <= 5
        ):
            findings.append(
                Finding(
                    rule_id="CH008",
                    severity="warning",
                    message=(
                        f"Kubernetes CronJob '{job.name}' runs every {min_gap}m with concurrencyPolicy=Allow; "
                        "slow runs can pile up pods."
                    ),
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Set spec.concurrencyPolicy: Forbid or Replace.",
                )
            )

        if job.source_kind == "github_actions":
            if min_gap is not None and min_gap < 5:
                findings.append(
                    Finding(
                        rule_id="CH011",
                        severity="error",
                        message=(
                            f"GitHub Actions schedule '{job.schedule}' runs every {min_gap}m, "
                            "which is below GitHub's 5-minute minimum interval."
                        ),
                        source_path=job.source_path,
                        line_number=job.line_number,
                        job_name=job.name,
                        schedule=job.schedule,
                        suggestion="Use an interval of at least 5 minutes (e.g. '3-59/5 * * * *').",
                    )
                )
            if 0 in expr.minutes:
                findings.append(
                    Finding(
                        rule_id="CH010",
                        severity="info",
                        message=(
                            f"GitHub Actions workflow '{job.name}' fires at minute :00 UTC, "
                            "which suffers from platform-wide top-of-hour queue delays."
                        ),
                        source_path=job.source_path,
                        line_number=job.line_number,
                        job_name=job.name,
                        schedule=job.schedule,
                        suggestion="Offset to an off-peak minute (e.g. :07, :13, :23, :37) using 'cronherd stagger'.",
                    )
                )

        if not job.timezone_explicit and (require_tz or job.source_kind == "kubernetes"):
            findings.append(
                Finding(
                    rule_id="CH012",
                    severity="warning" if require_tz else "info",
                    message=(
                        f"Job '{job.name}' ({job.source_kind}) does not explicitly pin a timezone; "
                        "assuming UTC for simulation."
                    ),
                    source_path=job.source_path,
                    line_number=job.line_number,
                    job_name=job.name,
                    schedule=job.schedule,
                    suggestion="Set spec.timeZone (Kubernetes) or CRON_TZ=UTC (crontab) explicitly.",
                )
            )

    burst_groups: dict[tuple[int, ...], list] = defaultdict(list)
    for burst in sim.bursts:
        if burst.count >= max_concurrent:
            burst_groups[burst.job_indices].append(burst)

    sorted_burst_groups = sorted(
        burst_groups.values(),
        key=lambda blist: (-blist[0].count, -len(blist), blist[0].utc_time),
    )
    for blist in sorted_burst_groups[:10]:
        rep = blist[0]
        first_job = jobs[rep.job_indices[0]]
        sev = "error" if rep.count >= max_concurrent * 2 else "warning"
        freq_note = f" ({len(blist)}x in {sim.days}d window)" if len(blist) > 1 else ""
        findings.append(
            Finding(
                rule_id="CH007",
                severity=sev,
                message=(
                    f"Thundering herd: {rep.count} jobs fire simultaneously at "
                    f"{rep.utc_time.strftime('%Y-%m-%dT%H:%MZ')}{freq_note} "
                    f"(threshold={max_concurrent}): {', '.join(rep.job_names[:6])}"
                    + (f" (+{rep.count - 6} more)" if rep.count > 6 else "")
                ),
                source_path=first_job.source_path,
                line_number=first_job.line_number,
                job_name=first_job.name,
                schedule=first_job.schedule,
                suggestion="Run 'cronherd stagger' to compute cadence-preserving minute offsets.",
            )
        )

    reported_group_keys: set[tuple[str | None, tuple[str, ...]]] = set()
    for ov in sim.group_overlaps:
        key = (ov.group, ov.job_names)
        if key in reported_group_keys:
            continue
        reported_group_keys.add(key)
        anchor = jobs[ov.job_indices[0]] if ov.job_indices else job_by_name.get(ov.job_names[0])
        findings.append(
            Finding(
                rule_id="CH009",
                severity="warning",
                message=(
                    f"Resource group '{ov.group}' contention: {ov.concurrency} jobs overlap from "
                    f"{ov.utc_start.strftime('%Y-%m-%dT%H:%MZ')} to {ov.utc_end.strftime('%H:%MZ')} "
                    f"({', '.join(ov.job_names)})."
                ),
                source_path=anchor.source_path if anchor else "",
                line_number=anchor.line_number if anchor else 1,
                job_name=ov.job_names[0],
                schedule=anchor.schedule if anchor else "",
                suggestion="Stagger jobs sharing this resource group or increase separation.",
            )
        )

    for (norm_expr, tz_name), dup_jobs in sorted(seen_signatures.items()):
        if len(dup_jobs) >= 2:
            names = ", ".join(j.name for j in dup_jobs[:5])
            extra = f" (+{len(dup_jobs) - 5} more)" if len(dup_jobs) > 5 else ""
            findings.append(
                Finding(
                    rule_id="CH013",
                    severity="info",
                    message=f"{len(dup_jobs)} jobs share identical schedule '{norm_expr}' ({tz_name}): {names}{extra}.",
                    source_path=dup_jobs[0].source_path,
                    line_number=dup_jobs[0].line_number,
                    job_name=dup_jobs[0].name,
                    schedule=norm_expr,
                    suggestion="Stagger start minutes if these jobs hit shared infrastructure.",
                )
            )

    findings.sort(key=lambda f: (-SEVERITY_RANK.get(f.severity, 0), f.rule_id, f.source_path, f.line_number))

    return AnalysisReport(
        jobs=jobs,
        simulation=sim,
        findings=findings,
        warnings=list(warnings or []),
    )
