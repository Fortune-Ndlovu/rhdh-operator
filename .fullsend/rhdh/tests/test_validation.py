"""Exercise validation control flow with fake tools; this is not a Kind test."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
FAKE_TOOL = r'''#!/usr/bin/env python3
import json, os, sys
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
if name in {"make", "kind"} and "TOOLS_TRACE_FILE" in os.environ:
    with open(os.environ["TOOLS_TRACE_FILE"], "a", encoding="utf-8") as stream:
        stream.write(name + " " + " ".join(args) + "\n")
if name == "make" and any(key in os.environ for key in ("GH_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS")):
    print("Runner credentials reached a build/test process", file=sys.stderr)
    sys.exit(8)
if name == "git":
    if "rev-parse" in args:
        print("a" * 40)
    elif "--numstat" in args:
        sys.stdout.buffer.write(b"1\t1\tpkg/example.go\0")
elif name == "kubectl" and args[:2] == ["config", "current-context"]:
    print("kind-fullsend-upgrade-101-7")
elif name == "curl":
    print("kind: Deployment")
elif name == "yq" and "-i" not in args:
    print("registry.example.test/operator:old")
elif name == "skopeo":
    print("sha256:" + "c" * 64)
elif name == "make" and ("test-e2e-upgrade" in args or "test-e2e" in args):
    candidate = "candidate" in os.environ["IMG"]
    if "test-e2e" in args and (os.environ.get("BACKSTAGE_OPERATOR_TESTS_K8S_CREATE_INGRESS") != "true"
                               or "TO_OPERATOR_MANIFEST" in os.environ):
        sys.exit(3)
    with open(os.environ["TRACE_FILE"], "a", encoding="utf-8") as stream:
        stream.write(os.getcwd() + "\n" + os.environ["OPERATOR_MANIFEST"] + "\n" + args[0] + "\n")
    report_arg = os.environ.get("GINKGO_TEST_ARGS", "")
    if report_arg.startswith("--json-report="):
        failed = (not candidate and os.environ.get("BASELINE_PASSES") != "1") or (candidate and os.environ.get("CANDIDATE_FAILS") == "1")
        state = "failed" if failed else ("skipped" if candidate and os.environ.get("CANDIDATE_SKIPS") else "passed")
        report = [{"SuiteSucceeded": not failed, "SuiteHasProgrammaticFocus": bool(candidate and os.environ.get("CANDIDATE_FOCUS")),
                   "SpecReports": [{"State": state, "LeafNodeText": "preserves existing instances during upgrade",
                                    "ContainerHierarchyTexts": ["Operator upgrade with existing instances"],
                                    "NumAttempts": int(os.environ.get("CANDIDATE_ATTEMPTS", "1")) if candidate else 1,
                                    "Failure": {"Message": os.environ.get("REPORTED_ERROR", "distinctive failure message")}}]}]
        with open(report_arg.split("=", 1)[1], "w") as stream:
            json.dump(report, stream)
    if not candidate and os.environ.get("BASELINE_PASSES") != "1":
        print("[FAIL] Operator upgrade with existing instances")
        print("distinctive failure message")
        sys.exit(1)
    if candidate and os.environ.get("CANDIDATE_FAILS") == "1":
        print("candidate error message\nAuthorization: Bearer sample-private-value")
        sys.exit(1)
    print("SUCCESS! -- 1 Passed | 0 Failed | 0 Pending | 0 Skipped")
'''


class ValidationFlowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        bindir = self.root / "bin"
        bindir.mkdir()
        tool = bindir / "fake-tool"
        tool.write_text(FAKE_TOOL, encoding="utf-8")
        tool.chmod(0o755)
        for name in ("git", "kubectl", "kind", "curl", "yq", "skopeo", "make"):
            (bindir / name).symlink_to(tool)
        control = self.root / "control"
        control_scripts = control / ".fullsend/rhdh/scripts"
        control_scripts.mkdir(parents=True)
        shutil.copyfile(SCRIPT_DIR / "fullsend_upgrade_failure.py", control_scripts / "fullsend_upgrade_failure.py")
        (control / "hack").mkdir()
        calico = control / "hack/install-calico.sh"
        calico.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        calico.chmod(0o755)
        for name in ("baseline", "candidate"):
            (self.root / name / "pkg").mkdir(parents=True)
            (self.root / name / "pkg/example.go").write_text("old\n", encoding="utf-8")
        self.patch = self.root / "candidate.patch"
        self.patch.write_text("diff --git a/pkg/example.go b/pkg/example.go\n--- a/pkg/example.go\n"
                              "+++ b/pkg/example.go\n@@ -1 +1 @@\n-old\n+new\n", encoding="utf-8")
        result = self.root / "result.json"
        result.write_text(json.dumps({"classification": "operator_regression",
                                      "failure_signature": "distinctive failure message"}), encoding="utf-8")
        original = self.root / "original.log"
        title = "Operator upgrade with existing instances [It] preserves existing instances during upgrade"
        original.write_text(f"• [FAILED] [10.000 seconds]\n{title}\n"
                            "  [FAILED] distinctive failure message\n  In [It] at: upgrade.go:97\n"
                            "------------------------------\n"
                            f"Summarizing 1 Failure:\n  [FAIL] {title}\n"
                            "FAIL! -- 0 Passed | 1 Failed | 0 Pending | 0 Skipped\n", encoding="utf-8")
        self.env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", GITHUB_ACTIONS="true",
                        GITHUB_RUN_ID="101", GITHUB_REPOSITORY="org/repo", RUNNER_TEMP=str(self.root),
                        CONTROL_DIR=str(control), BASELINE_DIR=str(self.root / "baseline"),
                        CANDIDATE_DIR=str(self.root / "candidate"), CANDIDATE_PATCH=str(self.patch),
                        RESULT_FILE=str(result), ORIGINAL_LOG=str(original), VALIDATED_DIR=str(self.root / "validated"),
                        UPGRADE_RUN_ID="42", UPGRADE_RUN_ATTEMPT="1", UPGRADE_JOB_ID="7",
                        UPGRADE_FROM_BRANCH="release-2.1", UPGRADE_TO_BRANCH="main", SOURCE_SHA="b" * 40,
                        FAILURE_SUITE="upgrade", TRACE_FILE=str(self.root / "tests-run.txt"))

    def run_validation(self, **env):
        return subprocess.run(["bash", str(SCRIPT_DIR / "fullsend_upgrade_validate.sh")],
                              env=dict(self.env, **env), capture_output=True, text=True, timeout=30)

    def test_reproduced_then_passed_stages_only_the_tested_candidate(self):
        result = self.run_validation()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "validated/candidate.patch").read_bytes(), self.patch.read_bytes())
        self.assertEqual((self.root / "validated/agent-result.json").read_bytes(), Path(self.env["RESULT_FILE"]).read_bytes())
        self.assertEqual(sorted(p.name for p in (self.root / "validated").iterdir()), ["agent-result.json", "candidate.patch"])
        runs = (self.root / "tests-run.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(runs[0], runs[3])  # Both runs use the unchanged test checkout.
        self.assertIn("baseline/dist/", runs[1])
        self.assertIn("candidate/dist/", runs[4])
        self.assertEqual(runs[2::3], ["test-e2e-upgrade", "test-e2e-upgrade"])

    def test_nightly_uses_regular_e2e_suite(self):
        result = self.run_validation(FAILURE_SUITE="nightly_e2e")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runs = (self.root / "tests-run.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(runs[2::3], ["test-e2e", "test-e2e"])

    def test_multiple_original_failures_hand_off_before_building_or_creating_a_cluster(self):
        Path(self.env["ORIGINAL_LOG"]).write_text(
            "preserves existing instances during upgrade\ndistinctive failure message\n"
            "Summarizing 5 Failures:\n"
            "FAIL! -- 0 Passed | 5 Failed | 0 Pending | 3 Skipped\n"
        )
        trace = self.root / "build-and-cluster-tools.log"
        result = self.run_validation(FAILURE_SUITE="nightly_e2e", TOOLS_TRACE_FILE=str(trace))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("5 failed specs", result.stdout)
        self.assertIn("human triage", result.stdout)
        self.assertFalse(trace.exists(), "Preflight must stop before make or kind is invoked")
        self.assertFalse((self.root / "validated").exists())

    def test_baseline_must_fail_and_candidate_must_pass(self):
        for options in ({"BASELINE_PASSES": "1"}, {"CANDIDATE_FAILS": "1"}):
            with self.subTest(options=options):
                result = self.run_validation(**options)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((self.root / "validated").exists())

    def test_unknown_suite_cannot_write_validation(self):
        result = self.run_validation(FAILURE_SUITE="unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "validated").exists())

    def test_skips_focus_or_retrying_the_failed_spec_cannot_pass_validation(self):
        for env in ({"CANDIDATE_SKIPS": "1"}, {"CANDIDATE_FOCUS": "1"}, {"CANDIDATE_ATTEMPTS": "2"}):
            with self.subTest(env=env):
                result = self.run_validation(**env)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((self.root / "validated").exists())

    def test_suite_heading_is_not_a_failure_signature(self):
        heading = "[FAIL] Operator upgrade with existing instances"
        Path(self.env["RESULT_FILE"]).write_text(json.dumps({"classification": "operator_regression", "failure_signature": heading}))
        Path(self.env["ORIGINAL_LOG"]).write_text(heading + "\noriginal unrelated error\n")
        result = self.run_validation()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "validated").exists())

    def test_signature_in_output_but_not_failure_message_is_rejected(self):
        result = self.run_validation(REPORTED_ERROR="a different underlying error")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "validated").exists())

    def test_validation_does_not_inherit_runner_credentials(self):
        result = self.run_validation(GH_TOKEN="dummy-private-value", GOOGLE_APPLICATION_CREDENTIALS="/unused/credentials")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_raw_failure_logs_are_not_staged_or_printed(self):
        result = self.run_validation(CANDIDATE_FAILS="1")
        self.assertNotEqual(result.returncode, 0)
        log = self.root / "upgrade-candidate.log"
        self.assertTrue(log.is_file())
        self.assertIn("candidate error message", log.read_text())
        self.assertNotIn("sample-private-value", result.stdout + result.stderr)
        self.assertFalse((self.root / "validated").exists())
        self.assertFalse((self.root / "upgrade-diagnostics").exists())


if __name__ == "__main__":
    unittest.main()
