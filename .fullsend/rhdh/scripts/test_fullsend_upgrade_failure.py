"""Exercise the original-log eligibility command, not a live E2E reproduction."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class OriginalFailureCommandTest(unittest.TestCase):
    def run_preflight(self, text):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "original.log"
            log.write_text(text, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(Path(__file__).with_name("fullsend_upgrade_failure.py")),
                 "--preflight-log", str(log)], capture_output=True, text=True,
            )

    def test_timestamped_coloured_single_failure_is_eligible(self):
        result = self.run_preflight(
            "2026-10-08T03:00:00.0000000Z SUCCESS! -- 5 Passed | 0 Failed | 0 Pending | 0 Skipped\n"
            "2026-10-08T03:40:20.8892002Z \x1b[91mSummarizing 1 Failure:\x1b[0m\n"
            "2026-10-08T03:40:20.8893224Z   [FAIL] Backstage Operator E2E [It] should handle CR as expected\n"
            "2026-10-08T03:40:20.8903037Z \x1b[91mFAIL!\x1b[0m -- 0 Passed | 1 Failed | 0 Pending | 3 Skipped\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("one identifiable failed spec", result.stdout)

    def test_missing_incomplete_or_conflicting_counts_require_human_triage(self):
        for text in ("", "distinctive failure message\n",
                     "Summarizing 1 Failure:\n",
                     "FAIL! -- 0 Passed | 1 Failed | 0 Pending\n",
                     "Summarizing 2 Failures:\nFAIL! -- 0 Passed | 1 Failed | 0 Pending\n",
                     "Summarizing 1 Failure:\nSUCCESS! -- 1 Passed | 0 Failed | 0 Pending\n",
                     "Summarizing 1 Failure:\nFAIL! -- 0 Passed | 1 Failed | 0 Pending\n"
                     "Summarizing 2 Failures:\n"):
            with self.subTest(log=text):
                result = self.run_preflight(text)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("no reliable failure count", result.stdout)
                self.assertIn("human triage", result.stdout)


if __name__ == "__main__":
    unittest.main()
