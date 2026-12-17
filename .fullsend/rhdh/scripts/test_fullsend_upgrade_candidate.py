import json
import subprocess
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

    def test_uses_last_iteration_and_hands_off_non_fixable(self):
        for iteration, classification in [(1, "operator_regression"), (2, "image")]:
            output = self.root / f"output/fullsend-run/iteration-{iteration}/output"
            output.mkdir(parents=True)
            (output / "agent-result.json").write_text(json.dumps({"classification": classification}))
            (output / "candidate.patch").write_text(PATCH)
        self.assertIsNone(find_candidate(self.root / "output")[0])

    def test_finds_fixable_patch(self):
        output = self.root / "output/fullsend-run/iteration-1/output"
        output.mkdir(parents=True)
        (output / "agent-result.json").write_text('{"classification":"operator_regression"}')
        (output / "candidate.patch").write_text(PATCH)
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


if __name__ == "__main__":
    unittest.main()
