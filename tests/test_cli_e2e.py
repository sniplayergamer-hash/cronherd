"""End-to-end subprocess CLI tests for `python -m cronherd`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT / "src")
    return subprocess.run(
        [sys.executable, "-m", "cronherd", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )


class TestCLIEndToEnd(unittest.TestCase):
    def test_version_and_explain(self) -> None:
        r_ver = _run_cli("version")
        self.assertEqual(r_ver.returncode, 0)
        self.assertIn("cronherd 0.1.0", r_ver.stdout)

        r_exp = _run_cli("explain", "30 2 * * *", "--tz", "America/New_York", "--start", "2026-03-01T00:00Z", "--format", "json")
        self.assertEqual(r_exp.returncode, 0)
        data = json.loads(r_exp.stdout)
        self.assertEqual(data["timezone"], "America/New_York")
        self.assertTrue(any(h["kind"] == "spring_gap" for h in data["dst_hazards"]))

        r_bad = _run_cli("explain", "99 * * * *")
        self.assertEqual(r_bad.returncode, 2)

    def test_check_sim_stagger_on_unicode_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sub = Path(td) / "çalışma_görevleri"
            sub.mkdir()
            (sub / "crontab").write_text(
                "CRON_TZ=UTC\n"
                "# cronherd: name=ödeme-kontrol\n"
                "*/15 * * * * /opt/pay.sh\n"
                "# cronherd: name=stok-güncelle\n"
                "*/15 * * * * /opt/stock.sh\n"
                "# cronherd: name=rapor-al\n"
                "*/15 * * * * /opt/report.sh\n",
                encoding="utf-8",
            )

            r_check = _run_cli("check", str(sub), "--start", "2026-03-01T00:00Z", "--max-concurrent", "3", "--fail-on", "warning")
            self.assertEqual(r_check.returncode, 1)
            self.assertIn("CH007", r_check.stdout)
            self.assertIn("ödeme-kontrol", r_check.stdout)

            r_none = _run_cli("check", str(sub), "--start", "2026-03-01T00:00Z", "--fail-on", "none", "--format", "sarif")
            self.assertEqual(r_none.returncode, 0)
            sarif = json.loads(r_none.stdout)
            self.assertEqual(sarif["version"], "2.1.0")

            r_sim = _run_cli("sim", str(sub), "--start", "2026-03-01T00:00Z", "--format", "json")
            self.assertEqual(r_sim.returncode, 0)
            sim_data = json.loads(r_sim.stdout)
            self.assertEqual(sim_data["peak_same_minute"], 3)

            r_stag = _run_cli("stagger", str(sub), "--start", "2026-03-01T00:00Z", "--max-concurrent", "1", "--format", "json")
            self.assertEqual(r_stag.returncode, 0)
            stag_data = json.loads(r_stag.stdout)
            self.assertEqual(stag_data["before_peak"], 3)
            self.assertEqual(stag_data["after_peak"], 1)


if __name__ == "__main__":
    unittest.main()
