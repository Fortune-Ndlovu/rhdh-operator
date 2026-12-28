"""Safety contracts for the pilot's checked-in workflow configuration."""

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


class WorkflowSafetyTest(unittest.TestCase):
    def test_fix_execution_requires_a_maintainer_dispatch(self):
        workflow = (ROOT / ".github/workflows/fullsend-nightly-upgrade.yaml").read_text()
        self.assertNotIn("  workflow_run:", workflow)
        self.assertIn("github.event_name == 'workflow_dispatch'", workflow)
        self.assertNotIn("secrets: inherit", workflow)

    def test_diagnosis_uses_read_credentials_without_reminting(self):
        harness = (ROOT / ".fullsend/rhdh/harness/operator-upgrade-diagnose.yaml").read_text()
        self.assertRegex(harness, r"privilege_levels:\s+default: read")
        workflow = (ROOT / ".github/workflows/fullsend-upgrade-worker.yaml").read_text()
        diagnosis = workflow.split("  validate:\n", 1)[0]
        self.assertNotIn("mint-url:", diagnosis)

    def test_publication_serializes_different_failed_runs(self):
        workflow = (ROOT / ".github/workflows/fullsend-upgrade-worker.yaml").read_text()
        publish = workflow.split("  publish:\n", 1)[1]
        concurrency = re.search(r"^    concurrency:\n(.*?)(?=^    \w)", publish, re.DOTALL | re.MULTILINE)
        self.assertIsNotNone(concurrency)
        self.assertIn("github.repository", concurrency.group(1))
        self.assertNotRegex(concurrency.group(1), r"inputs\.(?:run_id|attempt|job_id)")


if __name__ == "__main__":
    unittest.main()
