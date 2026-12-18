"""Unit tests for stagger optimizer and Text/JSON/SARIF reporters."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from cronherd.discover import ScheduledJob
from cronherd.reporters import (
    format_json_report,
    format_sarif_report,
    format_stagger_json,
    format_stagger_text,
    format_text_report,
)
from cronherd.rules import analyze_fleet
from cronherd.stagger import optimize_stagger


class TestStaggerAndReporters(unittest.TestCase):
    def test_stagger_flattens_thundering_herd(self) -> None:
        jobs = [
            ScheduledJob(name=f"job-{i}", schedule="*/15 * * * *", source_path="crontab", line_number=i + 1, source_kind="crontab", timezone="UTC", timezone_explicit=True)
            for i in range(5)
        ] + [
            ScheduledJob(name="gha-nightly", schedule="0 0 * * *", source_path=".github/workflows/n.yml", line_number=4, source_kind="github_actions", timezone="UTC", timezone_explicit=True)
        ]
        start = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)
        plan = optimize_stagger(jobs, start_utc=start, days=7, max_concurrent=1)

        self.assertEqual(plan.before_peak, 6)
        self.assertEqual(plan.after_peak, 1)
        self.assertEqual(plan.after_burst_minutes, 0)
        self.assertGreaterEqual(len(plan.proposals), 5)

        gha_prop = [p for p in plan.proposals if p.job_name == "gha-nightly"]
        self.assertEqual(len(gha_prop), 1)
        self.assertNotEqual(gha_prop[0].offset_minutes, 0)

        plan_list = optimize_stagger(jobs, start_utc=start, days=3, max_concurrent=1, explicit_list=True)
        self.assertTrue(any("," in p.new_schedule for p in plan_list.proposals))

        data = json.loads(format_stagger_json(plan))
        self.assertEqual(data["before_peak"], 6)
        self.assertEqual(data["after_peak"], 1)
        self.assertIn("6 -> 1", format_stagger_text(plan))

    def test_reporters_text_json_sarif(self) -> None:
        jobs = [
            ScheduledJob(name="görev-1", schedule="0 9 13 * 5", source_path="dir\\crontab", line_number=3, source_kind="crontab", timezone="UTC", timezone_explicit=True),
        ]
        report = analyze_fleet(jobs, start_utc=datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc), days=7)

        txt = format_text_report(report)
        self.assertIn("CH002", txt)
        self.assertIn("UTC Minute-of-Hour Heatmap", txt)

        jdata = json.loads(format_json_report(report))
        self.assertEqual(jdata["summary"]["warnings"], 1)
        self.assertEqual(len(jdata["minute_histogram"]), 60)

        sarif = json.loads(format_sarif_report(report))
        self.assertEqual(sarif["version"], "2.1.0")
        self.assertEqual(len(sarif["runs"][0]["tool"]["driver"]["rules"]), 14)
        uri = sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertEqual(uri, "dir/crontab")


if __name__ == "__main__":
    unittest.main()
