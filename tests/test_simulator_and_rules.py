"""Unit tests for fleet simulation, sweep-line overlaps, all 14 rules, and performance."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timezone

from cronherd.discover import ScheduledJob
from cronherd.rules import analyze_fleet
from cronherd.simulator import simulate_fleet


class TestSimulatorAndRules(unittest.TestCase):
    def test_cross_timezone_utc_collision_winter_vs_summer(self) -> None:
        jobs = [
            ScheduledJob(name="utc-job", schedule="0 12 * * *", source_path="a", line_number=1, source_kind="crontab", timezone="UTC", timezone_explicit=True),
            ScheduledJob(name="ny-job", schedule="0 7 * * *", source_path="b", line_number=1, source_kind="crontab", timezone="America/New_York", timezone_explicit=True),
        ]
        winter = simulate_fleet(jobs, start_utc=datetime(2026, 1, 10, 0, 0, tzinfo=timezone.utc), days=2, burst_threshold=2)
        self.assertEqual(winter.peak_same_minute, 2)
        self.assertTrue(len(winter.bursts) >= 2)

        summer = simulate_fleet(jobs, start_utc=datetime(2026, 7, 10, 0, 0, tzinfo=timezone.utc), days=2, burst_threshold=2)
        self.assertEqual(summer.peak_same_minute, 1)
        self.assertEqual(summer.bursts, [])

    def test_sweep_line_touching_vs_overlapping(self) -> None:
        touching = [
            ScheduledJob(name="a", schedule="0 0 * * *", source_path="f", line_number=1, source_kind="crontab", duration_minutes=15, group="db"),
            ScheduledJob(name="b", schedule="15 0 * * *", source_path="f", line_number=2, source_kind="crontab", duration_minutes=15, group="db"),
        ]
        sim_t = simulate_fleet(touching, start_utc=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), days=1)
        self.assertEqual(sim_t.group_overlaps, [])
        self.assertEqual(sim_t.peak_active_concurrency, 1)

        overlapping = [
            ScheduledJob(name="a", schedule="0 0 * * *", source_path="f", line_number=1, source_kind="crontab", duration_minutes=20, group="db"),
            ScheduledJob(name="b", schedule="15 0 * * *", source_path="f", line_number=2, source_kind="crontab", duration_minutes=15, group="db"),
        ]
        sim_o = simulate_fleet(overlapping, start_utc=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), days=1)
        self.assertEqual(sim_o.peak_active_concurrency, 2)
        self.assertEqual(len(sim_o.group_overlaps), 1)

    def test_all_fourteen_rules_triggered(self) -> None:
        jobs = [
            ScheduledJob(name="bad-syntax", schedule="99 * * * *", source_path="c", line_number=1, source_kind="crontab", timezone_explicit=True),
            ScheduledJob(name="dom-dow", schedule="0 9 13 * 5", source_path="c", line_number=2, source_kind="crontab", timezone_explicit=True),
            ScheduledJob(name="uneven", schedule="*/45 * * * *", source_path="c", line_number=3, source_kind="crontab", timezone_explicit=True),
            ScheduledJob(name="feb30", schedule="0 0 30 2 *", source_path="c", line_number=4, source_kind="crontab", timezone_explicit=True),
            ScheduledJob(name="dst-spring", schedule="30 2 * * *", source_path="c", line_number=5, source_kind="crontab", timezone="America/New_York", timezone_explicit=True),
            ScheduledJob(name="dst-fall", schedule="30 1 * * *", source_path="c", line_number=6, source_kind="crontab", timezone="America/New_York", timezone_explicit=True),
            ScheduledJob(name="herd-1", schedule="0 0 * * *", source_path="c", line_number=7, source_kind="crontab", duration_minutes=20, group="pg", timezone_explicit=True),
            ScheduledJob(name="herd-2", schedule="0 0 * * *", source_path="c", line_number=8, source_kind="crontab", duration_minutes=20, group="pg", timezone_explicit=True),
            ScheduledJob(name="herd-3", schedule="0 0 * * *", source_path="c", line_number=9, source_kind="crontab", duration_minutes=20, group="pg", timezone_explicit=True),
            ScheduledJob(name="self-ov", schedule="*/10 * * * *", source_path="c", line_number=10, source_kind="crontab", duration_minutes=15, timezone_explicit=True),
            ScheduledJob(name="gha-fast", schedule="*/2 * * * *", source_path=".github/workflows/a.yml", line_number=4, source_kind="github_actions", timezone_explicit=True),
            ScheduledJob(name="k8s-notz", schedule="5 4 * * *", source_path="k8s.yaml", line_number=6, source_kind="kubernetes", timezone="UTC", timezone_explicit=False),
            ScheduledJob(name="bad-tz", schedule="0 1 * * *", source_path="c", line_number=12, source_kind="crontab", timezone="Not/A_Timezone", timezone_explicit=True),
        ]
        report = analyze_fleet(
            jobs,
            start_utc=datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc),
            days=7,
            dst_days=366,
            max_concurrent=3,
        )
        found_ids = {f.rule_id for f in report.findings}
        expected = {f"CH{i:03d}" for i in range(1, 15)}
        self.assertEqual(found_ids, expected, f"Missing rules: {expected - found_ids}")

    def test_large_fleet_performance(self) -> None:
        jobs = [
            ScheduledJob(
                name=f"svc-{i}",
                schedule=f"{(i * 5) % 60} * * * *",
                source_path="fleet.cron",
                line_number=i + 1,
                source_kind="crontab",
                timezone="UTC",
                timezone_explicit=True,
                duration_minutes=2.0,
            )
            for i in range(200)
        ]
        t0 = time.perf_counter()
        sim = simulate_fleet(jobs, start_utc=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), days=7)
        elapsed = time.perf_counter() - t0
        self.assertEqual(sim.active_jobs, 200)
        self.assertEqual(sim.total_runs, 200 * 24 * 7)
        self.assertLess(elapsed, 2.0, f"200-job 7d simulation took too long: {elapsed:.2f}s")


if __name__ == "__main__":
    unittest.main()
