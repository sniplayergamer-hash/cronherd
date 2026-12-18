"""Unit tests for multi-format discovery, Unicode paths, corrupt inputs, and security limits."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cronherd.discover import (
    MAX_FILE_BYTES,
    discover_path,
    parse_cronherd_json_text,
    parse_crontab_text,
    parse_github_actions_text,
    parse_kubernetes_cronjobs_text,
    parse_vercel_json_text,
    parse_wrangler_text,
)


class TestDiscovery(unittest.TestCase):
    def test_all_six_formats_in_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "crontab").write_text(
                "CRON_TZ=Europe/Istanbul\n"
                "# cronherd: name=gece-yedekleme duration=15m group=veritabani\n"
                "0 3 * * * /opt/yedekle.sh\n"
                "@hourly /opt/temizle.sh\n",
                encoding="utf-8",
            )
            wf = root / ".github" / "workflows"
            wf.mkdir(parents=True)
            (wf / "ci-sync.yml").write_text(
                "name: 'Veri Senkronizasyonu'\n"
                "on:\n"
                "  push:\n"
                "    branches: [main]\n"
                "  schedule:\n"
                "    - cron: '*/15 * * * *' # cronherd: duration=5m\n"
                "    - cron: \"0 0 * * *\"\n",
                encoding="utf-8",
            )
            (root / "k8s-crons.yaml").write_text(
                "apiVersion: batch/v1\n"
                "kind: CronJob\n"
                "metadata:\n"
                "  name: fatura-ozeti\n"
                "  namespace: finans\n"
                "spec:\n"
                "  schedule: '0 4 * * *'\n"
                "  timeZone: 'Europe/Berlin'\n"
                "  concurrencyPolicy: Forbid\n"
                "---\n"
                "apiVersion: batch/v1\n"
                "kind: CronJob\n"
                "metadata:\n"
                "  name: paused-job\n"
                "spec:\n"
                "  schedule: '*/5 * * * *'\n"
                "  suspend: true\n",
                encoding="utf-8",
            )
            (root / "vercel.json").write_text(
                '{"crons": [{"path": "/api/cron/digest", "schedule": "0 6 * * *"}]}',
                encoding="utf-8",
            )
            (root / "wrangler.jsonc").write_text(
                '// Cloudflare worker config\n'
                '{\n'
                '  "name": "edge-cleaner",\n'
                '  /* block comment */\n'
                '  "triggers": { "crons": ["*/10 * * * *"] }\n'
                '}\n',
                encoding="utf-8",
            )
            (root / "cronherd.json").write_text(
                '{"timezone": "UTC", "jobs": [{"name": "rapor-üret", "schedule": "0 5 * * *", "duration": "25m", "group": "veritabani"}]}',
                encoding="utf-8",
            )

            res = discover_path(root)
            kinds = {j.source_kind for j in res.jobs}
            self.assertEqual(
                kinds,
                {"crontab", "github_actions", "kubernetes", "vercel", "cloudflare", "cronherd_json"},
            )
            self.assertEqual(len(res.jobs), 9)

            by_name = {j.name: j for j in res.jobs}
            self.assertEqual(by_name["gece-yedekleme"].timezone, "Europe/Istanbul")
            self.assertEqual(by_name["gece-yedekleme"].duration_minutes, 15.0)
            self.assertEqual(by_name["finans/fatura-ozeti"].concurrency_policy, "Forbid")
            self.assertTrue(by_name["paused-job"].suspended)
            self.assertEqual(by_name["rapor-üret"].group, "veritabani")

    def test_empty_and_corrupt_inputs_do_not_crash(self) -> None:
        self.assertEqual(parse_crontab_text("", "empty"), [])
        self.assertEqual(parse_github_actions_text(":::bad:::yaml:::", "bad.yml"), [])
        self.assertEqual(parse_kubernetes_cronjobs_text("kind: Deployment\n", "dep.yaml"), [])
        self.assertEqual(parse_vercel_json_text("{broken json", "vercel.json"), [])
        self.assertEqual(parse_wrangler_text("[triggers\ncrons = [", "wrangler.toml"), [])
        self.assertEqual(parse_cronherd_json_text("null", "cronherd.json"), [])

        res = discover_path("/nonexistent/path/for/cronherd_test")
        self.assertEqual(res.jobs, [])
        self.assertEqual(len(res.warnings), 1)

    def test_symlink_escape_and_oversized_file_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td_outer, tempfile.TemporaryDirectory() as td_root:
            secret_file = Path(td_outer) / "crontab"
            secret_file.write_text("0 0 * * * /secret\n", encoding="utf-8")

            root = Path(td_root)
            link_path = root / "escape.cron"
            os.symlink(secret_file, link_path)

            big_file = root / "huge.cron"
            big_file.write_text("#" * (MAX_FILE_BYTES + 100), encoding="utf-8")

            res = discover_path(root)
            self.assertEqual(res.jobs, [])
            self.assertTrue(any("symlink" in w.lower() for w in res.warnings))
            self.assertTrue(any("exceeds" in w.lower() for w in res.warnings))


if __name__ == "__main__":
    unittest.main()
