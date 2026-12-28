import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fullsend_upgrade_candidate import check_git_paths, check_patch, check_result, find_candidate


PATCH = """diff --git a/pkg/example.go b/pkg/example.go
--- a/pkg/example.go
+++ b/pkg/example.go
@@ -1 +1 @@
-old
+new
"""


class CandidateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "pkg").mkdir()
        (self.root / "pkg/example.go").write_text("old\n", encoding="utf-8")

    def test_allows_existing_go_file(self):
        self.assertEqual(check_patch(PATCH, self.root), ["pkg/example.go"])

    def test_rejects_sensitive_paths_and_modes(self):
        cases = [PATCH.replace("pkg/example.go", ".github/workflows/x.go"),
                 PATCH.replace("pkg/example.go", "pkg/../example.go"),
                 PATCH.replace("pkg/example.go", "pkg/example_test.go"),
                 PATCH.replace("pkg/example.go", "tests/e2e/example.go"),
                 PATCH.replace("--- a/", "new file mode 120000\n--- a/"),
                 PATCH.replace("+new", "+Skip(\"unsafe\")"),
                 PATCH.replace("-old", "- It(\"a test\", func() {})"),
                 PATCH.replace("b/pkg/example.go", "b/pkg/other.go", 1)]
        for patch in cases:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                check_patch(patch, self.root)

    def test_rejects_symlink(self):
        path = self.root / "pkg/example.go"
        path.unlink()
        path.symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            check_patch(PATCH, self.root)

    def test_uses_validated_iteration_and_hands_off_non_fixable(self):
        for iteration, classification in [(1, "operator_regression"), (2, "image")]:
            output = self.root / f"output/fullsend-run/iteration-{iteration}/output"
            output.mkdir(parents=True)
            (output / "agent-result.json").write_text(json.dumps({"classification": classification}))
            (output / "candidate.patch").write_text(PATCH)
        (self.root / "output/fullsend-run/validated-output.json").write_text(
            '{"output":"iteration-2/output"}'
        )
        self.assertIsNone(find_candidate(self.root / "output")[0])

    def test_finds_fixable_patch(self):
        output = self.root / "output/fullsend-run/iteration-1/output"
        output.mkdir(parents=True)
        (output / "agent-result.json").write_text('{"classification":"operator_regression"}')
        (output / "candidate.patch").write_text(PATCH)
        (self.root / "output/fullsend-run/validated-output.json").write_text(
            '{"output":"iteration-1/output"}'
        )
        self.assertEqual(find_candidate(self.root / "output")[0], output / "candidate.patch")

    def test_git_numstat_rejects_unlisted_unified_diff(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        patch = self.root / "candidate.patch"
        patch.write_text(PATCH, encoding="utf-8")
        check_git_paths(str(self.root), str(patch), ["pkg/example.go"])
        patch.write_text(PATCH + "--- a/.github/workflows/unsafe.yml\n"
                         "+++ b/.github/workflows/unsafe.yml\n@@ -1 +1 @@\n-old\n+new\n",
                         encoding="utf-8")
        with self.assertRaises(ValueError):
            check_git_paths(str(self.root), str(patch), ["pkg/example.go"])

    def test_only_anonymously_found_jira_can_be_reported(self):
        result = {"classification": "operator_regression", "summary": "Upgrade fails",
                  "evidence": ["job log"], "jira_status": "candidates_found",
                  "failure_signature": "a distinctive failure", "related_jira": ["RHDHBUGS-123"]}
        jira = {"status": "candidates_found", "public_candidates": [{"key": "RHDHBUGS-123"}]}
        check_result(result, jira)
        with self.assertRaises(ValueError):
            check_result(dict(result, related_jira=["RHIDP-999"]), jira)
        with self.assertRaises(ValueError):
            check_result(dict(result, jira_status="no_candidates"), jira)


class CandidateCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        (self.repo / "pkg").mkdir(parents=True)
        (self.repo / "pkg/example.go").write_text("old\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.artifact = self.root / "output"
        self.run = self.artifact / "fullsend-run"
        self.destination = self.root / "candidate"
        self.destination.mkdir()
        self.jira = self.root / "jira.json"
        self.jira.write_text('{"status":"unavailable","public_candidates":[]}', encoding="utf-8")

    def write_output(self, iteration, **overrides):
        output = self.run / f"iteration-{iteration}/output"
        output.mkdir(parents=True)
        result = {"classification": "operator_regression", "summary": "Use the validated diagnosis",
                  "evidence": ["selected job log"], "jira_status": "unavailable",
                  "related_jira": [], "failure_signature": "a distinctive failure"}
        result.update(overrides)
        (output / "agent-result.json").write_text(json.dumps(result), encoding="utf-8")
        (output / "candidate.patch").write_text(PATCH, encoding="utf-8")
        return output

    def extract(self):
        return subprocess.run(
            [sys.executable, str(Path(__file__).with_name("fullsend_upgrade_candidate.py")),
             "extract", "--repo", str(self.repo), "--artifact", str(self.artifact),
             "--patch", str(self.destination / "candidate.patch"),
             "--result", str(self.destination / "agent-result.json"), "--jira", str(self.jira)],
            capture_output=True, text=True,
        )

    def test_extracts_the_validated_iteration_not_the_last_iteration(self):
        selected = self.write_output(1)
        self.write_output(2, classification="image", summary="")
        (self.run / "validated-output.json").write_text(
            '{"output":"iteration-1/output"}', encoding="utf-8"
        )
        result = self.extract()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.destination / "candidate.patch").read_bytes(),
                         (selected / "candidate.patch").read_bytes())
        self.assertEqual(json.loads((self.destination / "agent-result.json").read_text())["summary"],
                         "Use the validated diagnosis")

    def test_rejects_malformed_handoff_instead_of_accepting_it_as_ineligible(self):
        self.write_output(1, classification="image", summary="")
        (self.run / "validated-output.json").write_text('{"output":"iteration-1/output"}')
        result = self.extract()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("invalid summary", result.stderr)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_trusted_postscript_records_the_selection_used_by_extraction(self):
        selected = self.write_output(1)
        self.write_output(2, classification="image", summary="")
        fullsend = Path(__file__).resolve().parents[2]
        harness = fullsend / "rhdh/harness/operator-upgrade-diagnose.yaml"
        match = re.search(r"^post_script: (\S+)$", harness.read_text(), re.MULTILINE)
        self.assertIsNotNone(match, "The harness must record Fullsend's validated selection")
        recorded = subprocess.run(
            [str(fullsend / match.group(1))], cwd=self.run,
            env=dict(os.environ, FULLSEND_VALIDATED_ITERATION_DIR=str(selected)),
            capture_output=True, text=True,
        )
        self.assertEqual(recorded.returncode, 0, recorded.stdout + recorded.stderr)
        self.assertEqual(json.loads((self.run / "validated-output.json").read_text()),
                         {"output": "iteration-1/output"})
        extracted = self.extract()
        self.assertEqual(extracted.returncode, 0, extracted.stdout + extracted.stderr)

    def test_rejects_a_non_object_diagnosis_with_a_clear_error(self):
        selected = self.write_output(1)
        (selected / "agent-result.json").write_text("[]", encoding="utf-8")
        (self.run / "validated-output.json").write_text('{"output":"iteration-1/output"}')
        result = self.extract()
        self.assertEqual(result.returncode, 1)
        self.assertIn("diagnosis must be a JSON object", result.stderr)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_missing_selection_never_falls_back_to_an_available_iteration(self):
        self.write_output(1)
        result = self.extract()
        self.assertEqual(result.returncode, 1)
        self.assertIn("did not record its validated output", result.stderr)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_invalid_selection_cannot_choose_output_outside_the_run(self):
        self.write_output(1)
        for value in ("../iteration-1/output", "/tmp/iteration-1/output", "iteration-0/output",
                      "iteration-1/output/..", None):
            with self.subTest(output=value):
                (self.run / "validated-output.json").write_text(json.dumps({"output": value}))
                result = self.extract()
                self.assertEqual(result.returncode, 1)
                self.assertIn("invalid validated output record", result.stderr)
                self.assertEqual(list(self.destination.iterdir()), [])

    def test_symlinked_selected_diagnosis_is_rejected(self):
        selected = self.write_output(1)
        (self.run / "validated-output.json").write_text('{"output":"iteration-1/output"}')
        result = selected / "agent-result.json"
        result.rename(self.root / "unvalidated.json")
        result.symlink_to(self.root / "unvalidated.json")
        extracted = self.extract()
        self.assertEqual(extracted.returncode, 1)
        self.assertIn("not a regular output file", extracted.stderr)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_handoff_cannot_report_unverified_jira_keys(self):
        self.write_output(1, classification="image", related_jira=["RHDHBUGS-123"])
        (self.run / "validated-output.json").write_text('{"output":"iteration-1/output"}')
        result = self.extract()
        self.assertEqual(result.returncode, 1)
        self.assertIn("not found by anonymous search", result.stderr)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_postscript_rejects_missing_or_outside_runner_selection(self):
        selected = self.write_output(1)
        script = Path(__file__).with_name("record-validated-output.py")
        base = {key: value for key, value in os.environ.items()
                if key != "FULLSEND_VALIDATED_ITERATION_DIR"}
        for value in (None, str(self.root / "iteration-1/output"), "iteration-1/output"):
            with self.subTest(selection=value):
                env = dict(base, **({"FULLSEND_VALIDATED_ITERATION_DIR": value} if value else {}))
                result = subprocess.run([str(script)], cwd=self.run, env=env,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertFalse((self.run / "validated-output.json").exists())
        env = dict(base, FULLSEND_VALIDATED_ITERATION_DIR=str(selected))
        recorded = subprocess.run([str(script)], cwd=self.run, env=env, capture_output=True, text=True)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        again = subprocess.run([str(script)], cwd=self.run, env=env, capture_output=True, text=True)
        self.assertEqual(again.returncode, 1, "An existing selection must not be overwritten")
        self.assertEqual(json.loads((self.run / "validated-output.json").read_text()),
                         {"output": "iteration-1/output"})


if __name__ == "__main__":
    unittest.main()
