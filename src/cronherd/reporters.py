"""Output reporters: human-readable text + ASCII heatmap, JSON, and SARIF 2.1.0."""

from __future__ import annotations

import json
from typing import Any

from . import __version__
from .rules import RULE_CATALOG, AnalysisReport
from .stagger import StaggerPlan

_HEAT_CHARS = " .:-=+*#@"


def render_minute_heatmap(histogram: list[int]) -> str:
    """Render a compact 60-minute ASCII intensity heatmap (minutes :00 through :59)."""
    if not histogram or len(histogram) != 60:
        return ""
    peak = max(histogram)
    if peak <= 0:
        return "UTC minute heatmap (:00..:59): [no runs in simulation window]"

    chars: list[str] = []
    for count in histogram:
        if count == 0:
            chars.append(".")
        else:
            idx = int(round((count / peak) * (len(_HEAT_CHARS) - 2))) + 1
            idx = max(1, min(len(_HEAT_CHARS) - 1, idx))
            chars.append(_HEAT_CHARS[idx])

    top_minutes = sorted(
        [(c, m) for m, c in enumerate(histogram) if c > 0],
        key=lambda x: (-x[0], x[1]),
    )[:5]
    top_str = ", ".join(f":{m:02d} ({c} runs)" for c, m in top_minutes)

    lines = [
        "UTC Minute-of-Hour Heatmap (:00..:59):",
        "  0         1         2         3         4         5",
        "  012345678901234567890123456789012345678901234567890123456789",
        f"  {''.join(chars)}",
        f"  Hottest minutes: {top_str}",
    ]
    return "\n".join(lines)


def format_text_report(report: AnalysisReport, show_heatmap: bool = True) -> str:
    """Render a concise, actionable terminal report."""
    sim = report.simulation
    lines: list[str] = [
        f"cronherd v{__version__} — Fleet Simulation & Audit",
        f"Window: {sim.start_utc.strftime('%Y-%m-%d %H:%MZ')} -> {sim.end_utc.strftime('%Y-%m-%d %H:%MZ')} ({sim.days}d)",
        (
            f"Jobs: {sim.active_jobs} active / {sim.total_jobs} total | "
            f"Runs: {sim.total_runs} | "
            f"Peak same-minute: {sim.peak_same_minute} | "
            f"Peak active concurrency: {sim.peak_active_concurrency}"
        ),
        (
            f"Findings: {report.error_count} error(s), "
            f"{report.warning_count} warning(s), "
            f"{report.info_count} info"
        ),
    ]

    if sim.peak_same_minute_utc is not None and sim.peak_same_minute >= 2:
        lines.append(f"Peak burst timestamp: {sim.peak_same_minute_utc.strftime('%Y-%m-%dT%H:%MZ')}")

    if report.warnings:
        lines.append("")
        lines.append("Discovery warnings:")
        for w in report.warnings:
            lines.append(f"  - {w}")

    if show_heatmap and sim.total_runs > 0:
        lines.append("")
        lines.append(render_minute_heatmap(sim.minute_histogram))

    if report.findings:
        lines.append("")
        lines.append("Findings:")
        for f in report.findings:
            loc = f"{f.source_path}:{f.line_number}" if f.source_path else f.job_name
            lines.append(f"  [{f.severity.upper()}] {f.rule_id} {loc} ({f.job_name})")
            lines.append(f"    {f.message}")
            if f.suggestion:
                lines.append(f"    Fix: {f.suggestion}")
    else:
        lines.append("")
        lines.append("No issues detected.")

    return "\n".join(lines)


def format_json_report(report: AnalysisReport) -> str:
    """Serialize AnalysisReport as deterministic JSON."""
    sim = report.simulation
    payload: dict[str, Any] = {
        "version": __version__,
        "window": {
            "start_utc": sim.start_utc.isoformat(),
            "end_utc": sim.end_utc.isoformat(),
            "days": sim.days,
        },
        "summary": {
            "total_jobs": sim.total_jobs,
            "active_jobs": sim.active_jobs,
            "total_runs": sim.total_runs,
            "peak_same_minute": sim.peak_same_minute,
            "peak_same_minute_utc": sim.peak_same_minute_utc.isoformat() if sim.peak_same_minute_utc else None,
            "peak_active_concurrency": sim.peak_active_concurrency,
            "peak_active_utc": sim.peak_active_utc.isoformat() if sim.peak_active_utc else None,
            "errors": report.error_count,
            "warnings": report.warning_count,
            "info": report.info_count,
        },
        "minute_histogram": sim.minute_histogram,
        "bursts": [
            {
                "utc_time": b.utc_time.isoformat(),
                "count": b.count,
                "jobs": list(b.job_names),
            }
            for b in sim.bursts
        ],
        "findings": [
            {
                "rule_id": f.rule_id,
                "severity": f.severity,
                "message": f.message,
                "source_path": f.source_path,
                "line_number": f.line_number,
                "job_name": f.job_name,
                "schedule": f.schedule,
                "suggestion": f.suggestion,
            }
            for f in report.findings
        ],
        "discovery_warnings": report.warnings,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def format_sarif_report(report: AnalysisReport) -> str:
    """Serialize AnalysisReport as SARIF 2.1.0 for GitHub Code Scanning."""
    level_map = {"error": "error", "warning": "warning", "info": "note"}
    rules_list = [
        {
            "id": rule_id,
            "shortDescription": {"text": title},
            "fullDescription": {"text": desc},
        }
        for rule_id, (title, desc) in sorted(RULE_CATALOG.items())
    ]

    results_list = []
    for f in report.findings:
        uri = f.source_path.replace("\\", "/") if f.source_path else "unknown"
        results_list.append(
            {
                "ruleId": f.rule_id,
                "level": level_map.get(f.severity, "warning"),
                "message": {"text": f"{f.job_name}: {f.message}"},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri},
                            "region": {"startLine": max(1, int(f.line_number))},
                        }
                    }
                ],
            }
        )

    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "cronherd",
                        "version": __version__,
                        "informationUri": "https://github.com/sniplayergamer-hash/cronherd",
                        "rules": rules_list,
                    }
                },
                "results": results_list,
            }
        ],
    }
    return json.dumps(sarif, indent=2, ensure_ascii=False)


def format_stagger_text(plan: StaggerPlan) -> str:
    """Render human-readable stagger optimization proposals."""
    lines = [
        f"cronherd v{__version__} — Stagger Optimization Plan ({plan.days}d window)",
        (
            f"Peak same-minute concurrency: {plan.before_peak} -> {plan.after_peak} | "
            f"Burst windows: {plan.before_burst_minutes} -> {plan.after_burst_minutes}"
        ),
    ]
    if not plan.proposals:
        lines.append("")
        lines.append("No stagger changes needed — fleet is already within target concurrency.")
        return "\n".join(lines)

    lines.append("")
    lines.append(f"Proposed cadence-preserving shifts ({len(plan.proposals)}):")
    for p in plan.proposals:
        lines.append(f"  - {p.source_path}:{p.line_number} ({p.job_name}) [{p.timezone}]")
        lines.append(f"      {p.old_schedule}  ==>  {p.new_schedule}")
        lines.append(f"      Why: {p.reason}")
    return "\n".join(lines)


def format_stagger_json(plan: StaggerPlan) -> str:
    """Serialize StaggerPlan as JSON."""
    payload = {
        "version": __version__,
        "days": plan.days,
        "before_peak": plan.before_peak,
        "after_peak": plan.after_peak,
        "before_burst_minutes": plan.before_burst_minutes,
        "after_burst_minutes": plan.after_burst_minutes,
        "proposals": [
            {
                "job_name": p.job_name,
                "source_path": p.source_path,
                "line_number": p.line_number,
                "source_kind": p.source_kind,
                "timezone": p.timezone,
                "old_schedule": p.old_schedule,
                "new_schedule": p.new_schedule,
                "offset_minutes": p.offset_minutes,
                "reason": p.reason,
            }
            for p in plan.proposals
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)
