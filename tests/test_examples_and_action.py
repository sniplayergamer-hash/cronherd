"""Validation tests for action.yml Marketplace compliance and examples/ E2E execution."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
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


class TestExamplesAndAction(unittest.TestCase):
    def test_action_yml_marketplace_and_injection_safety(self) -> None:
        action_path = PROJECT_ROOT / "action.yml"
        self.assertTrue(action_path.is_file())
        text = action_path.read_text(encoding="utf-8")

        m_desc = re.search(r"^description:\s*['\"]?(.+?)['\"]?\s*$", text, re.MULTILINE)
        self.assertIsNotNone(m_desc, "action.yml must have a top-level description")
        desc = m_desc.group(1)  # type: ignore[union-attr]
        self.assertLess(len(desc), 125, f"action.yml description too long ({len(desc)} chars): {desc}")

        self.assertRegex(text, r"(?m)^branding:\s*$")
        self.assertRegex(text, r"(?m)^\s+icon:\s*['\"]?[a-z0-9-]+['\"]?\s*$")
        self.assertRegex(text, r"(?m)^\s+color:\s*['\"]?(white|yellow|blue|green|orange|red|purple|gray-dark)['\"]?\s*$")

        run_idx = text.find("run: |")
        self.assertNotEqual(run_idx, -1)
        run_block = text[run_idx:]
        self.assertNotIn("${{", run_block, "Do not interpolate ${{ ... }} directly inside run: block")

    def test_examples_directory_check_sim_stagger(self) -> None:
        examples_dir = PROJECT_ROOT / "examples"
        self.assertTrue(examples_dir.is_dir())

        r_check = _run_cli("check", str(examples_dir), "--start", "2026-03-01T00:00Z", "--format", "json", "--fail-on", "none")
        self.assertEqual(r_check.returncode, 0, r_check.stderr)
        data = json.loads(r_check.stdout)
        self.assertGreaterEqual(data["summary"]["active_jobs"], 5)
        self.assertGreaterEqual(data["summary"]["warnings"], 1)

        r_stag = _run_cli("stagger", str(examples_dir), "--start", "2026-03-01T00:00Z", "--max-concurrent", "1", "--format", "json")
        self.assertEqual(r_stag.returncode, 0, r_stag.stderr)
        sdata = json.loads(r_stag.stdout)
        self.assertLessEqual(sdata["after_peak"], sdata["before_peak"])


if __name__ == "__main__":
    unittest.main()
