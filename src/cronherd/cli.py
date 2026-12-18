"""Command-line interface for cronherd."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

from . import __version__
from .cron import CronError, parse_cron
from .discover import discover_paths
from .reporters import (
    format_json_report,
    format_sarif_report,
    format_stagger_json,
    format_stagger_text,
    format_text_report,
    render_minute_heatmap,
)
from .rules import analyze_fleet
from .simulator import simulate_fleet
from .stagger import optimize_stagger
from .tz import analyze_dst_hazards, validate_timezone


def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def _parse_start_arg(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SystemExit(f"cronherd: invalid --start timestamp '{raw}': {exc}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _cmd_check(args: argparse.Namespace) -> int:
    targets = args.paths or ["."]
    disc = discover_paths(targets)
    start_utc = _parse_start_arg(args.start)

    report = analyze_fleet(
        disc.jobs,
        start_utc=start_utc,
        days=_clamp_int(args.days, 1, 366),
        dst_days=_clamp_int(args.dst_days, 1, 732),
        max_concurrent=_clamp_int(args.max_concurrent, 1, 1000),
        require_tz=args.require_tz,
        warnings=disc.warnings,
    )

    if args.format == "json":
        print(format_json_report(report))
    elif args.format == "sarif":
        print(format_sarif_report(report))
    else:
        print(format_text_report(report, show_heatmap=not args.no_heatmap))

    if args.fail_on == "none":
        return 0
    if args.fail_on == "warning" and (report.error_count > 0 or report.warning_count > 0):
        return 1
    if args.fail_on == "error" and report.error_count > 0:
        return 1
    return 0


def _cmd_sim(args: argparse.Namespace) -> int:
    targets = args.paths or ["."]
    disc = discover_paths(targets)
    start_utc = _parse_start_arg(args.start)
    top_n = _clamp_int(args.top, 1, 200)
    burst_threshold = _clamp_int(args.burst_threshold, 2, 1000)

    sim = simulate_fleet(
        disc.jobs,
        start_utc=start_utc,
        days=_clamp_int(args.days, 1, 366),
        burst_threshold=burst_threshold,
    )

    if args.format == "json":
        payload = {
            "version": __version__,
            "window": {
                "start_utc": sim.start_utc.isoformat(),
                "end_utc": sim.end_utc.isoformat(),
                "days": sim.days,
            },
            "total_jobs": sim.total_jobs,
            "active_jobs": sim.active_jobs,
            "total_runs": sim.total_runs,
            "peak_same_minute": sim.peak_same_minute,
            "peak_same_minute_utc": sim.peak_same_minute_utc.isoformat() if sim.peak_same_minute_utc else None,
            "peak_active_concurrency": sim.peak_active_concurrency,
            "minute_histogram": sim.minute_histogram,
            "bursts": [
                {"utc_time": b.utc_time.isoformat(), "count": b.count, "jobs": list(b.job_names)}
                for b in sim.bursts[:top_n]
            ],
            "discovery_warnings": disc.warnings,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    lines = [
        f"cronherd v{__version__} — Timeline Simulation ({sim.days}d)",
        f"Window: {sim.start_utc.strftime('%Y-%m-%d %H:%MZ')} -> {sim.end_utc.strftime('%Y-%m-%d %H:%MZ')}",
        (
            f"Active jobs: {sim.active_jobs}/{sim.total_jobs} | "
            f"Total runs: {sim.total_runs} | "
            f"Peak same-minute: {sim.peak_same_minute} | "
            f"Peak active: {sim.peak_active_concurrency}"
        ),
        "",
        render_minute_heatmap(sim.minute_histogram),
    ]
    if sim.bursts:
        lines.append("")
        lines.append(f"Top collision bursts (threshold >= {burst_threshold}):")
        for b in sim.bursts[:top_n]:
            lines.append(f"  - {b.utc_time.strftime('%Y-%m-%dT%H:%MZ')}: {b.count} jobs ({', '.join(b.job_names[:6])})")
    else:
        lines.append("")
        lines.append(f"No bursts with >= {burst_threshold} simultaneous jobs.")
    print("\n".join(lines))
    return 0


def _cmd_stagger(args: argparse.Namespace) -> int:
    targets = args.paths or ["."]
    disc = discover_paths(targets)
    start_utc = _parse_start_arg(args.start)
    plan = optimize_stagger(
        disc.jobs,
        start_utc=start_utc,
        days=_clamp_int(args.days, 1, 31),
        max_concurrent=_clamp_int(args.max_concurrent, 1, 1000),
        explicit_list=args.explicit_list,
    )
    if args.format == "json":
        print(format_stagger_json(plan))
    else:
        print(format_stagger_text(plan))
    return 0


def _cmd_explain(args: argparse.Namespace) -> int:
    ok, tz_err = validate_timezone(args.tz)
    if not ok:
        print(f"cronherd: {tz_err}", file=sys.stderr)
        return 2
    try:
        expr = parse_cron(args.expression)
    except CronError as exc:
        print(f"cronherd: {exc}", file=sys.stderr)
        return 2

    next_n = _clamp_int(args.next, 1, 100)
    start_utc = _parse_start_arg(args.start) or datetime.now(timezone.utc).replace(second=0, microsecond=0)
    end_utc = start_utc + timedelta(days=366)
    next_runs = list(expr.iter_runs_utc(start_utc, end_utc, tz_name=args.tz, max_runs=next_n))
    hazards = analyze_dst_hazards(expr, args.tz, start_utc, end_utc)

    if args.format == "json":
        payload = {
            "raw": expr.raw,
            "normalized": expr.normalized,
            "timezone": args.tz,
            "explanation": expr.explain(),
            "dom_dow_or_trap": expr.has_dom_dow_or_trap,
            "uneven_steps": [u.token for u in expr.uneven_steps],
            "impossible_date": expr.is_impossible_date,
            "next_runs_utc": [r.isoformat() for r in next_runs],
            "dst_hazards": [
                {"kind": h.kind, "local_time": h.affected_local_time, "transition_utc": h.transition_utc.isoformat()}
                for h in hazards
            ],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"Expression : {expr.raw} (normalized: {expr.normalized})")
    print(f"Timezone   : {args.tz}")
    print(f"Summary    : {expr.explain()}")
    if expr.has_dom_dow_or_trap:
        print("Warning    : DOM + DOW OR-semantics trap (fires on EITHER day-of-month OR day-of-week)")
    if expr.uneven_steps:
        print("Warning    : Uneven step(s): " + ", ".join(u.token for u in expr.uneven_steps))
    if expr.is_impossible_date:
        print("Warning    : Impossible calendar date (never fires)")
    if hazards:
        for h in hazards[:2]:
            print(f"DST Hazard : [{h.kind}] {h.detail}")
    if next_runs:
        print(f"Next {len(next_runs)} run(s) (UTC):")
        for r in next_runs:
            print(f"  - {r.strftime('%Y-%m-%dT%H:%MZ')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cronherd",
        description="Zero-dependency offline cron fleet simulator, DST hazard auditor, and stagger optimizer.",
    )
    sub = parser.add_subparsers(dest="command")

    p_check = sub.add_parser("check", help="Audit cron schedules for collisions, DST hazards, and semantic footguns.")
    p_check.add_argument("paths", nargs="*", help="Files or directories to scan (default: current directory).")
    p_check.add_argument("--days", type=int, default=7, help="Fleet collision simulation window in days (1-366, default: 7).")
    p_check.add_argument("--dst-days", type=int, default=366, help="DST transition lookahead in days (1-732, default: 366).")
    p_check.add_argument("--max-concurrent", type=int, default=3, help="Burst warning threshold (default: 3).")
    p_check.add_argument("--require-tz", action="store_true", help="Flag jobs without an explicit timezone.")
    p_check.add_argument("--format", choices=("text", "json", "sarif"), default="text", help="Output format.")
    p_check.add_argument("--fail-on", choices=("error", "warning", "none"), default="error", help="Exit non-zero threshold.")
    p_check.add_argument("--no-heatmap", action="store_true", help="Hide ASCII minute heatmap in text output.")
    p_check.add_argument("--start", default=None, help="ISO-8601 UTC start timestamp for deterministic runs.")
    p_check.set_defaults(func=_cmd_check)

    p_sim = sub.add_parser("sim", help="Simulate fleet timeline, minute heatmap, and collision bursts.")
    p_sim.add_argument("paths", nargs="*", help="Files or directories to scan (default: current directory).")
    p_sim.add_argument("--days", type=int, default=7, help="Simulation window in days (1-366, default: 7).")
    p_sim.add_argument("--burst-threshold", type=int, default=2, help="Minimum simultaneous jobs to list as burst.")
    p_sim.add_argument("--top", type=int, default=15, help="Maximum burst windows to print (1-200).")
    p_sim.add_argument("--format", choices=("text", "json"), default="text", help="Output format.")
    p_sim.add_argument("--start", default=None, help="ISO-8601 UTC start timestamp.")
    p_sim.set_defaults(func=_cmd_sim)

    p_stag = sub.add_parser("stagger", help="Compute cadence-preserving minute phase shifts to flatten bursts.")
    p_stag.add_argument("paths", nargs="*", help="Files or directories to scan (default: current directory).")
    p_stag.add_argument("--days", type=int, default=7, help="Simulation window in days (1-31, default: 7).")
    p_stag.add_argument("--max-concurrent", type=int, default=1, help="Target max simultaneous jobs per minute (default: 1).")
    p_stag.add_argument("--explicit-list", action="store_true", help="Emit explicit minute lists (e.g. 3,18,33,48) instead of 3-59/15.")
    p_stag.add_argument("--format", choices=("text", "json"), default="text", help="Output format.")
    p_stag.add_argument("--start", default=None, help="ISO-8601 UTC start timestamp.")
    p_stag.set_defaults(func=_cmd_stagger)

    p_exp = sub.add_parser("explain", help="Explain a single cron expression, next runs, and DST hazards.")
    p_exp.add_argument("expression", help="5-field cron expression or @macro.")
    p_exp.add_argument("--tz", default="UTC", help="IANA timezone (default: UTC).")
    p_exp.add_argument("--next", type=int, default=5, help="Number of upcoming UTC runs to show (1-100, default: 5).")
    p_exp.add_argument("--format", choices=("text", "json"), default="text", help="Output format.")
    p_exp.add_argument("--start", default=None, help="ISO-8601 UTC start timestamp.")
    p_exp.set_defaults(func=_cmd_explain)

    p_ver = sub.add_parser("version", help="Print cronherd version.")
    p_ver.set_defaults(func=lambda _a: (print(f"cronherd {__version__}"), 0)[1])

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
