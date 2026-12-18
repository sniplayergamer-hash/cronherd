"""Unit tests for cronherd.cron parser, validator, and UTC run iterator."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from cronherd.cron import CronError, parse_cron


class TestCronParser(unittest.TestCase):
    def test_basic_five_field_and_macros(self) -> None:
        e = parse_cron("*/15 * * * *")
        self.assertEqual(e.minutes, frozenset({0, 15, 30, 45}))
        self.assertEqual(len(e.hours), 24)
        self.assertFalse(e.dom_restricted)
        self.assertFalse(e.dow_restricted)
        self.assertEqual(e.min_interval_minutes(), 15)

        daily = parse_cron("@daily")
        self.assertTrue(daily.is_macro)
        self.assertEqual(daily.normalized, "0 0 * * *")
        self.assertEqual(daily.min_interval_minutes(), 1440)

        hourly = parse_cron("@HOURLY")
        self.assertEqual(hourly.normalized, "0 * * * *")
        self.assertEqual(hourly.min_interval_minutes(), 60)

    def test_named_months_and_weekdays_and_sunday_7(self) -> None:
        e = parse_cron("30 8 * JAN,DEC MON-FRI")
        self.assertEqual(e.months, frozenset({1, 12}))
        self.assertEqual(e.dows, frozenset({1, 2, 3, 4, 5}))

        sun7 = parse_cron("0 0 * * 7")
        self.assertEqual(sun7.dows, frozenset({0}))

        fri_sun = parse_cron("0 0 * * FRI-SUN")
        self.assertEqual(fri_sun.dows, frozenset({5, 6, 0}))

    def test_vixie_start_slash_step(self) -> None:
        e = parse_cron("5/15 * * * *")
        self.assertEqual(e.minutes, frozenset({5, 20, 35, 50}))

    def test_invalid_expressions(self) -> None:
        bad = [
            "",
            "   ",
            "* * * *",
            "0 0 0 * * *",
            "@reboot",
            "@every_5m",
            "60 * * * *",
            "* 24 * * *",
            "* * 0 * *",
            "* * 32 * *",
            "* * * 13 *",
            "* * * * 8",
            "50-10 * * * *",
            "*/0 * * * *",
            "*/61 * * * *",
            "1,,2 * * * *",
            "0 0 * * *\x00",
            "0 " * 300,
        ]
        for expr in bad:
            with self.subTest(expr=expr[:30]):
                with self.assertRaises(CronError):
                    parse_cron(expr)

    def test_dom_dow_or_semantics(self) -> None:
        e = parse_cron("0 9 13 * 5")
        self.assertTrue(e.has_dom_dow_or_trap)
        runs = list(
            e.iter_runs_utc(
                datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
                datetime(2026, 1, 15, 0, 0, tzinfo=timezone.utc),
                tz_name="UTC",
            )
        )
        run_days = [r.day for r in runs]
        self.assertIn(2, run_days)
        self.assertIn(9, run_days)
        self.assertIn(13, run_days)

    def test_uneven_step_detection(self) -> None:
        e = parse_cron("*/45 * * * *")
        self.assertEqual(len(e.uneven_steps), 1)
        self.assertEqual(e.uneven_steps[0].step, 45)
        self.assertEqual(e.minutes, frozenset({0, 45}))

        e_ok = parse_cron("*/15 * * * *")
        self.assertEqual(e_ok.uneven_steps, ())

        e_hr = parse_cron("0 */7 * * *")
        self.assertEqual(len(e_hr.uneven_steps), 1)
        self.assertEqual(e_hr.uneven_steps[0].field_name, "hour")

    def test_impossible_and_rare_dates(self) -> None:
        self.assertTrue(parse_cron("0 0 30 2 *").is_impossible_date)
        self.assertTrue(parse_cron("0 0 31 4,6,9,11 *").is_impossible_date)
        self.assertFalse(parse_cron("0 0 29 2 *").is_impossible_date)
        self.assertTrue(parse_cron("0 0 29 2 *").is_leap_day_only)

        e31 = parse_cron("0 0 31 * *")
        self.assertEqual(e31.skipped_months_for_dom, (2, 4, 6, 9, 11))

    def test_explain_readable(self) -> None:
        self.assertIn("Every 15 minutes", parse_cron("*/15 * * * *").explain())
        self.assertIn("OR day-of-week", parse_cron("0 9 13 * 5").explain())


if __name__ == "__main__":
    unittest.main()
