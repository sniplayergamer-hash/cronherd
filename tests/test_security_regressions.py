"""Adversarial security & edge-case regression tests."""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from cronherd.cli import main
from cronherd.discover import (
    _ANNOTATION_RE,
    _CRON_ENV_RE,
    _YAML_CRON_RE,
    _YAML_KV_RE,
    ScheduledJob,
    _strip_jsonc_comments,
    discover_path,
    parse_crontab_text,
    parse_github_actions_text,
    parse_kubernetes_cronjobs_text,
)
from cronherd.stagger import optimize_stagger
from cronherd.tz import validate_timezone


class TestSecurityRegressions(unittest.TestCase):
    def test_redos_resilience_on_pathological_inputs(self) -> None:
        payloads = [
            " " * 50000 + "a" * 50000 + ":",
            "- cron: " + " " * 50000 + "x",
            "# cronherd: " + "a=" * 20000 + "!",
            "CRON_TZ=" + "'" * 50000,
            "/* " + "*" * 50000,
        ]
        for p in payloads:
            t0 = time.perf_counter()
            _YAML_KV_RE.match(p)
            _YAML_CRON_RE.match(p)
            _ANNOTATION_RE.search(p)
            _CRON_ENV_RE.match(p)
            _strip_jsonc_comments(p)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self.assertLess(elapsed_ms, 250.0, f"Pathological input took {elapsed_ms:.1f}ms")

    def test_timezone_path_traversal_and_null_byte_rejected(self) -> None:
        for bad in ("../../etc/passwd", "/etc/passwd", "America/../../etc/passwd", "UTC\x00", "A" * 200):
            ok, _ = validate_timezone(bad)
            self.assertFalse(ok, f"Expected {bad!r} to be rejected")

    def test_yaml_escaped_single_quote_and_4space_k8s(self) -> None:
        gha = "name: 'It''s Nightly'\non:\n  schedule:\n    - cron: '*/15 * * * *'\n"
        jobs = parse_github_actions_text(gha, ".github/workflows/a.yml")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].name, "It's Nightly")

        k8s_4space = (
            "apiVersion: batch/v1\n"
            "kind: CronJob\n"
            "metadata:\n"
            "    name: four-space-job\n"
            "    namespace: ops\n"
            "spec:\n"
            "    schedule: '0 3 * * *'\n"
            "    timeZone: 'Europe/Istanbul'\n"
        )
        kjobs = parse_kubernetes_cronjobs_text(k8s_4space, "k8s4.yaml")
        self.assertEqual(len(kjobs), 1)
        self.assertEqual(kjobs[0].name, "ops/four-space-job")
        self.assertEqual(kjobs[0].timezone, "Europe/Istanbul")

    def test_corrupt_json_and_toml_emit_warnings_not_silence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "vercel.json").write_text("{broken json", encoding="utf-8")
            (root / "wrangler.toml").write_text("[triggers\ncrons = [", encoding="utf-8")
            res = discover_path(root)
            self.assertEqual(res.jobs, [])
            self.assertGreaterEqual(len(res.warnings), 2)

    def test_crontab_inline_env_secret_not_captured_as_job_name(self) -> None:
        jobs = parse_crontab_text(
            "0 1 * * * API_KEY=super_secret_token /opt/bin/sync.sh\n",
            "crontab",
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].name, "/opt/bin/sync.sh")
        self.assertIsNone(jobs[0].command)

    def test_cli_explain_next_clamped(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["explain", "* * * * *", "--next", "999999", "--start", "2026-01-01T00:00Z", "--format", "json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(len(data["next_runs_utc"]), 100)

    def test_stagger_burst_minutes_not_truncated_at_50(self) -> None:
        jobs = [
            ScheduledJob(name="a", schedule="*/15 * * * *", source_path="c", line_number=1, source_kind="crontab"),
            ScheduledJob(name="b", schedule="*/15 * * * *", source_path="c", line_number=2, source_kind="crontab"),
        ]
        plan = optimize_stagger(jobs, start_utc=datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc), days=7, max_concurrent=1)
        self.assertEqual(plan.before_burst_minutes, 672)
        self.assertEqual(plan.after_burst_minutes, 0)


if __name__ == "__main__":
    unittest.main()
