"""Safety contracts for the pilot's checked-in workflow configuration."""

import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


class WorkflowSafetyTest(unittest.TestCase):
    def test_failed_nightlies_trigger_the_pilot_automatically(self):
        workflow = (ROOT / ".github/workflows/fullsend-nightly-upgrade.yaml").read_text()
        self.assertRegex(workflow, r"workflow_run:\s+workflows:\s+- Nightly checks\s+- Nightly checks \(Upgrade\)\s+types: \[completed\]")
        discovery = workflow.split("  discover:\n", 1)[1].split("    runs-on:", 1)[0]
        self.assertIn("github.event_name == 'workflow_run'", discovery)
        self.assertIn("github.event.workflow_run.conclusion == 'failure'", discovery)
        self.assertIn("github.event_name == 'workflow_dispatch'", workflow)
        self.assertNotIn("secrets: inherit", workflow)
        self.assertNotRegex(workflow, r"(?m)^\s+environment:")

    def test_nightly_pilot_has_no_jira_dependency(self):
        for path in (".github/workflows/fullsend-nightly-upgrade.yaml",
                     ".github/workflows/fullsend-upgrade-worker.yaml",
                     ".fullsend/rhdh/harness/operator-upgrade-diagnose.yaml",
                     ".fullsend/rhdh/agents/operator-upgrade-diagnose.md",
                     ".fullsend/rhdh/scripts/fullsend_upgrade_candidate.py",
                     ".fullsend/rhdh/scripts/fullsend_upgrade_publish.py"):
            with self.subTest(path=path):
                self.assertNotIn("jira", (ROOT / path).read_text().lower())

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


class WorkflowHandoffTest(unittest.TestCase):
    """Execute step bodies locally; configuration guards are not a live Actions test."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / ".fullsend").symlink_to(ROOT / ".fullsend", target_is_directory=True)
        self.workflow = (ROOT / ".github/workflows/fullsend-upgrade-worker.yaml").read_text()
        self.bindir = self.root / "bin"
        self.bindir.mkdir()
        gh = self.bindir / "gh"
        gh.write_text('#!/bin/sh\n[ "$1" = api ] || exit 1\n'
                      '[ "$2" = repos/org/repo/actions/jobs/7/logs ] || exit 1\n'
                      'cat "$LOG_FIXTURE"\n')
        gh.chmod(0o755)
        self.original = self.root / "original.log"
        self.env = dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}",
                        GITHUB_REPOSITORY="org/repo", UPGRADE_JOB_ID="7",
                        RUNNER_TEMP=str(self.root), LOG_FIXTURE=str(self.original),
                        GITHUB_OUTPUT=str(self.root / "step-output"),
                        GITHUB_STEP_SUMMARY=str(self.root / "step-summary"))

    def step(self, name):
        header = f"      - name: {name}\n"
        self.assertTrue(header in self.workflow, f"Missing workflow step: {name}")
        return self.workflow.split(header, 1)[1].split("\n      - ", 1)[0]

    def run_step(self, name):
        match = re.search(r"^        run: \|\n(.*)", self.step(name), re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(match)
        return subprocess.run(["bash", "-euo", "pipefail", "-c", textwrap.dedent(match.group(1))],
                              cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30)

    def test_multiple_failures_hand_off_before_the_agent_and_cannot_reach_publication(self):
        self.original.write_text("Summarizing 5 Failures:\n"
                                 "FAIL! -- 0 Passed | 5 Failed | 0 Pending | 3 Skipped\n")
        result = self.run_step("Check original E2E failure")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "step-output").read_text(), "supported=false\n")
        self.assertIn("5 failed specs", (self.root / "step-summary").read_text())
        for name in ("Diagnose and prepare candidate", "Extract eligible candidate"):
            self.assertIn("if: steps.preflight.outputs.supported == 'true'", self.step(name))
        validate = self.workflow.split("  validate:\n", 1)[1].split("  publish:\n", 1)[0]
        self.assertIn("needs.diagnose.outputs.eligible == 'true'", validate)
        self.assertIn("if: needs.validate.result == 'success'", self.workflow.split("  publish:\n", 1)[1])

    def test_single_original_failure_can_proceed_to_diagnosis(self):
        self.original.write_text("Summarizing 1 Failure:\n"
                                 "FAIL! -- 0 Passed | 1 Failed | 0 Pending | 0 Skipped\n")
        result = self.run_step("Check original E2E failure")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "step-output").read_text(), "supported=true\n")

    def record_diagnosis(self, classification="image", summary="Selected diagnosis", patch=None):
        run = self.root / "output/fullsend-run"
        selected = run / "iteration-1/output"
        later = run / "iteration-2/output"
        selected.mkdir(parents=True)
        later.mkdir(parents=True)
        result = {"classification": classification, "summary": summary,
                  "evidence": ["selected job log"], "failure_signature": "distinctive failure message"}
        (selected / "agent-result.json").write_text(json.dumps(result))
        if patch is not None:
            (selected / "candidate.patch").write_text(patch)
        (later / "agent-result.json").write_text(json.dumps(dict(result, summary="")))
        recorded = subprocess.run(
            [str(ROOT / ".fullsend/rhdh/scripts/record-validated-output.py")], cwd=run,
            env=dict(self.env, FULLSEND_VALIDATED_ITERATION_DIR=str(selected)),
            capture_output=True, text=True,
        )
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        return selected

    def test_selected_handoff_passes_through_the_real_extraction_step(self):
        self.record_diagnosis()
        result = self.run_step("Extract eligible candidate")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "step-output").read_text(), "eligible=false\n")
        self.assertIn("human triage", (self.root / "step-summary").read_text())
        self.assertEqual(list((self.root / "candidate").iterdir()), [])

    def test_malformed_handoff_fails_the_workflow_instead_of_reporting_success(self):
        self.record_diagnosis(summary="")
        result = self.run_step("Extract eligible candidate")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid summary", result.stderr)
        self.assertFalse((self.root / "step-output").exists())
        self.assertEqual(list((self.root / "candidate").iterdir()), [])

    def test_selected_patch_reaches_the_validation_handoff(self):
        repo = self.root / "target-repo"
        (repo / "pkg").mkdir(parents=True)
        (repo / "pkg/example.go").write_text("old\n")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        patch = ("diff --git a/pkg/example.go b/pkg/example.go\n--- a/pkg/example.go\n"
                 "+++ b/pkg/example.go\n@@ -1 +1 @@\n-old\n+new\n")
        self.record_diagnosis(classification="operator_regression", patch=patch)
        # External scanner transport only: this fixture contains no secrets.
        scanner = self.bindir / "fullsend"
        scanner.write_text('#!/bin/sh\n[ "$1" = scan ] && [ "$2" = output ] || exit 1\ncat\n')
        scanner.chmod(0o755)
        result = self.run_step("Extract eligible candidate")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = (self.root / "step-output").read_text()
        self.assertIn("eligible=true\n", output)
        self.assertRegex(output, r"patch_sha=[0-9a-f]{64}\nresult_sha=[0-9a-f]{64}\n")
        self.assertEqual((self.root / "candidate/candidate.patch").read_text(), patch)


if __name__ == "__main__":
    unittest.main()
