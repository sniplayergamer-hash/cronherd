"""Unit tests for IANA timezone validation and DST gap/fold detection."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from cronherd.cron import parse_cron
from cronherd.tz import analyze_dst_hazards, find_dst_transitions, validate_timezone


class TestTimezoneAndDST(unittest.TestCase):
    def test_validate_timezone(self) -> None:
        for ok_tz in ("UTC", "America/New_York", "Europe/Istanbul", "Europe/Berlin", "Australia/Lord_Howe"):
            ok, err = validate_timezone(ok_tz)
            self.assertTrue(ok, f"Expected {ok_tz} valid, got {err}")

        for bad_tz in ("", "   ", "Mars/Olympus", "America/New York"):
            ok, _ = validate_timezone(bad_tz)
            self.assertFalse(ok)

    def test_dst_transitions_ny_and_istanbul(self) -> None:
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        end = datetime(2027, 1, 1, tzinfo=timezone.utc)

        ny = find_dst_transitions("America/New_York", start, end)
        self.assertEqual(len(ny), 2)
        self.assertEqual(ny[0].kind, "spring_gap")
        self.assertEqual(ny[0].delta_minutes, 60)
        self.assertEqual(ny[1].kind, "fall_fold")
        self.assertEqual(ny[1].delta_minutes, -60)

        ist = find_dst_transitions("Europe/Istanbul", start, end)
        self.assertEqual(ist, [])

    def test_half_hour_dst_lord_howe(self) -> None:
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        end = datetime(2027, 1, 1, tzinfo=timezone.utc)
        lh = find_dst_transitions("Australia/Lord_Howe", start, end)
        self.assertEqual(len(lh), 2)
        deltas = sorted(t.delta_minutes for t in lh)
        self.assertEqual(deltas, [-30, 30])

    def test_dst_hazards_and_spring_gap_skip(self) -> None:
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        end = datetime(2027, 1, 1, tzinfo=timezone.utc)

        expr_spring = parse_cron("30 2 * * *")
        hazards = analyze_dst_hazards(expr_spring, "America/New_York", start, end)
        self.assertTrue(any(h.kind == "spring_gap" and "2026-03-08 02:30" in h.affected_local_time for h in hazards))

        runs = list(
            expr_spring.iter_runs_utc(
                datetime(2026, 3, 7, 0, 0, tzinfo=timezone.utc),
                datetime(2026, 3, 10, 0, 0, tzinfo=timezone.utc),
                tz_name="America/New_York",
            )
        )
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0], datetime(2026, 3, 7, 7, 30, tzinfo=timezone.utc))
        self.assertEqual(runs[1], datetime(2026, 3, 9, 6, 30, tzinfo=timezone.utc))

        expr_fall = parse_cron("30 1 * * *")
        hazards_fall = analyze_dst_hazards(expr_fall, "America/New_York", start, end)
        self.assertTrue(any(h.kind == "fall_fold" and "2026-11-01 01:30" in h.affected_local_time for h in hazards_fall))


if __name__ == "__main__":
    unittest.main()
