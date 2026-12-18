"""cronherd — Offline cron fleet simulator, DST hazard auditor, and stagger optimizer."""

from __future__ import annotations

__version__ = "0.1.0"

from .cron import CronError, CronExpression, parse_cron
from .discover import DiscoveryResult, ScheduledJob, discover_path, discover_paths
from .reporters import (
    format_json_report,
    format_sarif_report,
    format_stagger_json,
    format_stagger_text,
    format_text_report,
    render_minute_heatmap,
)
from .rules import RULE_CATALOG, AnalysisReport, Finding, analyze_fleet
from .simulator import BurstEvent, OverlapEvent, SimulationResult, simulate_fleet
from .stagger import StaggerPlan, StaggerProposal, optimize_stagger
from .tz import DSTHazard, DSTTransition, analyze_dst_hazards, find_dst_transitions, validate_timezone

__all__ = [
    "__version__",
    "CronError",
    "CronExpression",
    "parse_cron",
    "DSTHazard",
    "DSTTransition",
    "analyze_dst_hazards",
    "find_dst_transitions",
    "validate_timezone",
    "DiscoveryResult",
    "ScheduledJob",
    "discover_path",
    "discover_paths",
    "BurstEvent",
    "OverlapEvent",
    "SimulationResult",
    "simulate_fleet",
    "RULE_CATALOG",
    "AnalysisReport",
    "Finding",
    "analyze_fleet",
    "StaggerPlan",
    "StaggerProposal",
    "optimize_stagger",
    "format_text_report",
    "format_json_report",
    "format_sarif_report",
    "format_stagger_text",
    "format_stagger_json",
    "render_minute_heatmap",
]
