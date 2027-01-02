"""Exercise the original-log eligibility command, not a live E2E reproduction."""

import subprocess
import json
import sys
import tempfile
import unittest
from pathlib import Path

import jsonschema


RHDH = Path(__file__).resolve().parents[1]
SCRIPT = RHDH / "scripts/fullsend_upgrade_failure.py"
SCHEMA = json.loads((RHDH / "schemas/operator-upgrade-result.schema.json").read_text())


class OriginalFailureCommandTest(unittest.TestCase):
    def run_preflight(self, text):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "original.log"
            log.write_text(text, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT),
                 "--preflight-log", str(log)], capture_output=True, text=True,
            )

    def test_timestamped_coloured_single_failure_is_eligible(self):
        result = self.run_preflight(
            "2026-10-08T03:00:00.0000000Z SUCCESS! -- 5 Passed | 0 Failed | 0 Pending | 0 Skipped\n"
            "2026-10-08T03:40:20.0000000Z • [FAILED] [10.000 seconds]\n"
            "2026-10-08T03:40:20.0000001Z Backstage Operator E2E [It] should handle CR as expected\n"
            "2026-10-08T03:40:20.0000002Z   [FAILED] expected pod to be running\n"
            "2026-10-08T03:40:20.0000003Z   In [It] at: e2e_test.go:142\n"
            "2026-10-08T03:40:20.8892002Z \x1b[91mSummarizing 1 Failure:\x1b[0m\n"
            "2026-10-08T03:40:20.8893224Z   [FAIL] Backstage Operator E2E [It] should handle CR as expected\n"
            "2026-10-08T03:40:20.8903037Z \x1b[91mFAIL!\x1b[0m -- 0 Passed | 1 Failed | 0 Pending | 3 Skipped\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "expected pod to be running\n")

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


class ReproductionTest(unittest.TestCase):
    def setUp(self):
        self.leaf = "should handle CR as expected"
        self.case = "when applying minimal with no spec (examples/bs1.yaml)"
        self.signature = "expected pod to be running"
        title = f"Backstage Operator E2E Examples CRs {self.case} [It] {self.leaf}"
        self.log = (
            f"• [FAILED] [611.074 seconds]\n{title}\n"
            f"  [FAILED] {self.signature}\n  In [It] at: e2e_test.go:142\n"
            "------------------------------\n"
            "Summarizing 1 Failure:\n"
            f"  [FAIL] {title}\n"
            "FAIL! -- 4 Passed | 1 Failed | 0 Pending | 3 Skipped\n"
        )

    def reproduce(self, case, log):
        spec = {"State": "failed", "LeafNodeText": self.leaf,
                "ContainerHierarchyTexts": ["Backstage Operator E2E", "Examples CRs", case],
                "Failure": {"Message": self.signature}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "result").write_text(json.dumps({"failure_signature": self.signature}))
            (root / "baseline").write_text(json.dumps([{"SuiteSucceeded": False, "SpecReports": [spec]}]))
            (root / "log").write_text(log)
            return subprocess.run([sys.executable, str(SCRIPT), "result", "--baseline", "baseline",
                                   "--original-log", "log"], cwd=root, text=True, capture_output=True)

    def test_same_leaf_and_error_in_different_case_are_rejected(self):
        other = "when applying raw-runtime-config (examples/raw-runtime-config.yaml)"
        result = self.reproduce(other, self.log)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_signature_outside_failed_spec_is_rejected(self):
        log = self.signature + "\n" + self.log.replace(self.signature, "different error")
        result = self.reproduce(self.case, log)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_final_summary_must_match_even_when_detail_matches(self):
        details, summary = self.log.split("Summarizing")
        log = details + "Summarizing" + summary.replace(self.case, "when applying another example")
        result = self.reproduce(self.case, log)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_retry_timeline_cannot_supply_signature(self):
        log = self.log.replace(f"  [FAILED] {self.signature}",
                               f"  Timeline >>\n  {self.signature}\n  << Timeline\n  [FAILED] different error")
        result = self.reproduce(self.case, log)
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_matching_timestamped_failure_is_accepted(self):
        log = self.log.replace("[FAIL]", "\x1b[91m[FAIL]\x1b[0m")
        result = self.reproduce(self.case, "".join(
            "2026-10-08T03:40:20.8893224Z " + line for line in log.splitlines(True)))
        self.assertEqual(result.returncode, 0, result.stderr)


class DiagnosisSchemaTest(unittest.TestCase):
    def test_schema_is_valid(self):
        jsonschema.Draft202012Validator.check_schema(SCHEMA)

    def test_handoff_and_fixable_results(self):
        for classification in ("needs_human", "image", "infrastructure", "test_bug", "operator_regression"):
            jsonschema.validate({"classification": classification, "summary": "Job failed",
                                 "evidence": ["Selected job log"],
                                 "failure_signature": "a distinctive error message"}, SCHEMA)
        jsonschema.validate({"classification": "needs_human", "summary": "Log unavailable",
                             "evidence": ["Download failed"], "failure_signature": ""}, SCHEMA)

    def test_malformed_results_are_rejected_including_handoffs(self):
        good = {"classification": "operator_regression", "summary": "Job failed",
                "evidence": ["Selected job log"], "failure_signature": "a distinctive error message"}
        for update in ({"summary": ""}, {"summary": "   "}, {"evidence": []}, {"evidence": [" "]},
                       {"unexpected": "value"}, {"classification": "unknown"}, {"failure_signature": "short"},
                       {"failure_signature": "two\nlines of errors"}, {"failure_signature": " " * 20},
                       {"classification": "image", "summary": ""}):
            with self.subTest(update=update), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(dict(good, **update), SCHEMA)


class OperatorPatchTest(unittest.TestCase):
    PATCH = ("diff --git a/pkg/example.go b/pkg/example.go\n--- a/pkg/example.go\n"
             "+++ b/pkg/example.go\n@@ -1 +1 @@\n-old\n+new\n")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "pkg").mkdir()
        (self.root / "pkg/example.go").write_text("old\n")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def check(self, patch):
        path = self.root / "candidate.patch"
        path.write_text(patch)
        return subprocess.run([sys.executable, str(SCRIPT), "--repo", str(self.root), "--patch", str(path)],
                              text=True, capture_output=True)

    def test_existing_operator_file_is_accepted(self):
        result = self.check(self.PATCH)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scope_and_test_selection_changes_are_rejected(self):
        for patch in (self.PATCH.replace("pkg/example.go", path) for path in
                      (".github/workflows/example.go", "pkg/../example.go", "pkg/example_test.go", "tests/e2e/example.go")):
            with self.subTest(patch=patch):
                self.assertNotEqual(self.check(patch).returncode, 0)
        for patch in ("", self.PATCH.replace("--- a/", "new file mode 120000\n--- a/"),
                      self.PATCH.replace("+new", '+Skip("unsafe")'),
                      self.PATCH.replace("-old", '-It("a test", func() {})'),
                      self.PATCH.replace("b/pkg/example.go", "b/pkg/other.go", 1),
                      self.PATCH + "--- a/unsafe.go\n+++ b/unsafe.go\n@@ -1 +1 @@\n-old\n+new\n"):
            with self.subTest(patch=patch):
                self.assertNotEqual(self.check(patch).returncode, 0)

    def test_symlinks_and_nonapplicable_patches_are_rejected(self):
        self.assertNotEqual(self.check(self.PATCH.replace("-old", "-wrong baseline")).returncode, 0)
        path = self.root / "pkg/example.go"
        path.unlink()
        path.symlink_to("/etc/passwd")
        self.assertNotEqual(self.check(self.PATCH).returncode, 0)


if __name__ == "__main__":
    unittest.main()
