"""Run the checked-in Actions step bodies with local Git and fixture API clients."""

import copy
import hashlib
import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
ENTRY = (ROOT / ".github/workflows/fullsend-nightly-upgrade.yaml").read_text()
WORKER = (ROOT / ".github/workflows/fullsend-upgrade-worker.yaml").read_text()
HARNESS = (ROOT / ".fullsend/rhdh/harness/operator-upgrade-diagnose.yaml").read_text()
PATCH = ("diff --git a/pkg/example.go b/pkg/example.go\n--- a/pkg/example.go\n"
         "+++ b/pkg/example.go\n@@ -1 +1 @@\n-old\n+new\n")

SINGLE_FAILURE = ("• [FAILED] [10.000 seconds]\nOperator [It] reconciles instances\n"
                  "  [FAILED] earlier attempt\n  << Timeline\n"
                  "  [FAILED] a distinctive error message\n  got Pending\n  In [It] at: example.go:42\n"
                  "Summarizing 1 Failure:\n  [FAIL] Operator [It] reconciles instances\n"
                  "FAIL! -- 0 Passed | 1 Failed | 0 Pending\n")

def step(name, workflow=WORKER):
    return re.split(r"\n(?=      - |  [\w-]+:\n)", workflow.split(f"      - name: {name}\n", 1)[1], maxsplit=1)[0]


def body(name, workflow=WORKER, field="run"):
    return textwrap.dedent(re.search(rf"^ +{field}: \|\n(.*)", step(name, workflow), re.M | re.S)[1])


NODE_CLIENT = r"""
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const outputs = {}, requests = [], notices = [];
const github = {rest: {actions: {
  getWorkflowRun: async args => {requests.push(args); return {data: input.run};},
  listJobsForWorkflowRunAttempt: 'list-attempt-jobs',
}}, paginate: async (route, args) => {requests.push({route, ...args}); return input.jobs;}};
const core = {setOutput: (key, value) => outputs[key] = value,
  notice: text => notices.push(text), summary: {addRaw() {return this;}, async write() {}}};
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
new AsyncFunction('github', 'context', 'core', input.code)(github, input.context, core)
  .then(() => console.log(JSON.stringify({outputs, requests, notices})))
  .catch(error => {console.error(error.message); process.exitCode = 1;});
"""


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.context = {"repo": {"owner": "org", "repo": "repo"}, "eventName": "workflow_run", "payload": {
            "action": "completed", "repository": {"full_name": "org/repo", "default_branch": "main"},
            "workflow_run": {"id": 42, "run_attempt": 2, "status": "completed", "conclusion": "failure",
                             "path": ".github/workflows/nightly-upgrade-test.yaml", "head_branch": "main",
                             "event": "schedule", "repository": {"full_name": "org/repo"},
                             "head_repository": {"full_name": "org/repo"}}}}
        self.job = {"id": 7, "name": "E2E Upgrade: release-2.1 => main", "conclusion": "failure", "steps": [
            {"name": "Run E2E tests (RHDH Operator Upgrade path: release-2.1 => main)", "conclusion": "failure"}]}

    def discover(self, context=None, jobs=None, replay="", run=None):
        payload = {"code": body("Find failed upgrade test jobs", ENTRY, "script"),
                   "context": context or self.context, "jobs": [self.job] if jobs is None else jobs,
                   "run": run or self.context["payload"]["workflow_run"]}
        return subprocess.run(["node", "-e", NODE_CLIENT], input=json.dumps(payload), text=True,
                              capture_output=True, env=dict(os.environ, FAILED_RUN_ID=replay), timeout=10)

    def test_selects_attempt_specific_upgrade_job(self):
        result = self.discover()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(json.loads(data["outputs"]["matrix"])["include"], [{"run_id": 42, "attempt": 2,
            "job_id": 7, "from_branch": "release-2.1", "to_branch": "main", "suite": "upgrade"}])
        self.assertEqual(data["requests"], [{"route": "list-attempt-jobs", "owner": "org", "repo": "repo",
                                           "run_id": 42, "attempt_number": 2, "per_page": 100}])

    def test_selects_regular_nightly_and_preserves_release_targets(self):
        self.context["payload"]["workflow_run"]["path"] = ".github/workflows/nightly.yaml"
        self.job.update(name="Nightly Tests on release-2.1", steps=[{"name": "Run E2E tests", "conclusion": "failure"}])
        result = self.discover()
        self.assertEqual(result.returncode, 0, result.stderr)
        selected = json.loads(json.loads(result.stdout)["outputs"]["matrix"])["include"][0]
        self.assertEqual((selected["to_branch"], selected["suite"]), ("release-2.1", "nightly_e2e"))

    def test_manual_replay_fetches_and_checks_identity(self):
        self.context["eventName"] = "workflow_dispatch"
        self.assertEqual(self.discover(replay="42").returncode, 0)
        for run_id in ("", "0", "42/attempts/2", "43"):
            with self.subTest(run_id=run_id):
                self.assertNotEqual(self.discover(replay=run_id).returncode, 0)

    def test_untrusted_run_is_rejected(self):
        for key, value in (("path", "other.yaml"), ("event", "pull_request"), ("status", "in_progress"),
                           ("conclusion", "success"), ("conclusion", "cancelled"), ("head_branch", "other"),
                           ("repository", {"full_name": "fork/repo"}), ("head_repository", {"full_name": "fork/repo"}),
                           ("id", 0), ("run_attempt", -1)):
            context = copy.deepcopy(self.context)
            context["payload"]["workflow_run"][key] = value
            with self.subTest(key=key, value=value):
                self.assertNotEqual(self.discover(context=context).returncode, 0)

    def test_unknown_duplicate_or_missing_step_evidence_stops_selection(self):
        for jobs in ([dict(self.job, name="Unknown job")], [dict(self.job, steps=None)], [self.job, self.job]):
            with self.subTest(jobs=jobs):
                self.assertNotEqual(self.discover(jobs=jobs).returncode, 0)

    def test_setup_failures_and_successful_jobs_are_not_candidates(self):
        for jobs in ([], [dict(self.job, conclusion="success")],
                     [dict(self.job, steps=[{"name": "Create cluster", "conclusion": "failure"}])]):
            result = self.discover(jobs=jobs)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["outputs"]["has_candidates"], "false")


class WorkflowStepTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / ".fullsend").symlink_to(ROOT / ".fullsend", target_is_directory=True)
        self.repo = self.root / "target-repo"
        (self.repo / "pkg").mkdir(parents=True)
        (self.repo / "pkg/example.go").write_text("old\n")
        self.bindir = self.root / "bin"
        self.bindir.mkdir()
        self.env = dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}", RUNNER_TEMP=str(self.root),
                        GITHUB_OUTPUT=str(self.root / "step-output"), GITHUB_STEP_SUMMARY=str(self.root / "summary"),
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0="/dev/null", GIT_ALLOW_PROTOCOL="file",
                        GITHUB_REPOSITORY="org/repo", GITHUB_RUN_ID="101", UPGRADE_RUN_ID="42", UPGRADE_RUN_ATTEMPT="2",
                        UPGRADE_JOB_ID="7", UPGRADE_FROM_BRANCH="release-2.1", UPGRADE_TO_BRANCH="main",
                        DEFAULT_BRANCH="main", FAILURE_SUITE="upgrade", TARGET_REPO_DIR=str(self.repo),
                        CANDIDATE_DIR=str(self.root / "candidate-input"))
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "baseline")
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.env.update(EXPECTED_TARGET_SHA=self.sha, EXPECTED_SOURCE_SHA=self.sha)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True, env=self.env, stderr=subprocess.PIPE)

    def tool(self, name, contents):
        path = self.bindir / name
        path.write_text(contents)
        path.chmod(0o755)

    def run_step(self, name, **env):
        return subprocess.run(["bash", "-euo", "pipefail", "-c", body(name)], cwd=self.root,
                              env=dict(self.env, **env), text=True, capture_output=True, timeout=30)

    def output(self, classification="operator_regression", iteration=1):
        output = self.root / f"output/run/iteration-{iteration}/output"
        output.mkdir(parents=True)
        (output / "candidate.patch").write_text(PATCH)
        (output / "agent-result.json").write_text(json.dumps({"classification": classification,
            "summary": "Failure", "evidence": ["Job log"], "failure_signature": "a distinctive error message"}))
        (self.root / "original-upgrade.log").write_text(SINGLE_FAILURE)
        return output

    def test_only_single_it_failures_reach_diagnosis(self):
        self.tool("gh", '#!/bin/sh\n[ "$2" = "--allow-escape-sequences" ] || exit 1\ncat "$RUNNER_TEMP/original.log"\n')
        single = SINGLE_FAILURE
        for text, expected in ((single, "true"), (single.replace("[It]", "[BeforeEach]"), "false"),
                               (single.replace("1 Fail", "5 Fail"), "false"), ("unknown", "false")):
            (self.root / "step-output").unlink(missing_ok=True)
            (self.root / "original.log").write_text(text)
            result = self.run_step("Check original E2E failure")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((self.root / "step-output").read_text(), f"supported={expected}\n")
            if expected == "true":
                self.assertEqual((self.root / "upgrade-preflight.txt").read_text(),
                                 "a distinctive error message\n  got Pending\n")

    def test_single_output_is_scanned_and_staged(self):
        output = self.output()
        self.tool("fullsend", '#!/bin/sh\n[ "$1 $2" = "scan output" ] || exit 1\ncat\n')
        result = self.run_step("Extract eligible candidate")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "candidate/candidate.patch").read_bytes(), (output / "candidate.patch").read_bytes())
        self.assertIn("eligible=true\n", (self.root / "step-output").read_text())

    def test_retry_keeps_original_signature_and_updated_summary(self):
        output = self.output()
        self.tool("fullsend", '#!/bin/sh\ncat\n')
        previous = self.root / "previous"
        previous.mkdir()
        result = output / "agent-result.json"
        result.rename(previous / result.name)
        retry = json.loads((previous / result.name).read_text())
        retry.update(summary="Revised fix", failure_signature="Timed out after 900.003s.")
        result.write_text(json.dumps(retry))
        step = self.run_step("Extract eligible candidate", UPGRADE_FAILED_TESTS="TestMerge")
        self.assertEqual(step.returncode, 0, step.stderr)
        staged = json.loads((self.root / "candidate/agent-result.json").read_text())
        self.assertEqual(staged["failure_signature"], "a distinctive error message")
        self.assertEqual(staged["summary"], "Revised fix")

    def test_secret_scanner_changes_stop_the_handoff(self):
        self.output()
        self.tool("fullsend", '#!/bin/sh\ncat >/dev/null\necho REDACTED\n')
        result = self.run_step("Extract eligible candidate")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "step-output").exists())

    def test_multiple_iterations_are_rejected_rather_than_selecting_the_latest(self):
        self.output()
        self.output(iteration=2)
        self.assertNotEqual(self.run_step("Extract eligible candidate").returncode, 0)
        self.assertFalse((self.root / "candidate").exists())

    def test_symlinked_result_is_rejected_before_handoff(self):
        output = self.output()
        result = output / "agent-result.json"
        result.rename(self.root / "untrusted.json")
        result.symlink_to(self.root / "untrusted.json")
        self.assertNotEqual(self.run_step("Extract eligible candidate").returncode, 0)
        self.assertFalse((self.root / "candidate").exists())

    def test_nonfixable_diagnosis_hands_off_without_staging_a_patch(self):
        self.output(classification="image")
        result = self.run_step("Extract eligible candidate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "step-output").read_text(), "eligible=false\n")
        self.assertFalse((self.root / "candidate").exists())

    def prepare_unit_tests(self):
        inputs = self.root / "candidate-input"
        inputs.mkdir()
        (inputs / "candidate.patch").write_text(PATCH)
        (self.repo / "hack").mkdir()
        setup = self.repo / "hack/copy-local-dynamic-plugins.sh"
        setup.write_text("#!/bin/sh\nexit 0\n")
        setup.chmod(0o755)
        self.tool("make", '#!/bin/sh\n[ "$1" = local-dynamic-plugins ]\n')

    def test_unit_test_failure_stops_the_patched_candidate(self):
        self.prepare_unit_tests()
        self.tool("go", '#!/bin/sh\n[ "$(cat pkg/example.go)" = new ] || exit 1\n'
                  '[ "$*" = "test ./pkg/... ./internal/controller/..." ] || exit 2\nexit 17\n')
        result = self.run_step("Test candidate packages", EXPECTED_PATCH_SHA=hashlib.sha256(PATCH.encode()).hexdigest())
        self.assertEqual(result.returncode, 17, result.stderr)

    def test_successful_package_tests_cannot_write_step_outputs(self):
        self.prepare_unit_tests()
        self.tool("go", '#!/bin/sh\n[ -z "$GITHUB_OUTPUT" ] && [ -z "$GITHUB_ENV" ]\n')
        result = self.run_step("Test candidate packages", EXPECTED_PATCH_SHA=hashlib.sha256(PATCH.encode()).hexdigest())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "step-output").read_text(), "passed=true\n")

    def test_only_first_go_failure_returns_test_names(self):
        self.prepare_unit_tests()
        self.tool("go", '#!/bin/sh\necho "--- FAIL: TestMerge (0.01s)"\necho "private details"\nexit 1\n')
        output = self.root / "step-output"
        for previous in ("", "TestMerge"):
            result = self.run_step("Test candidate packages", UPGRADE_FAILED_TESTS=previous,
                                   EXPECTED_PATCH_SHA=hashlib.sha256(PATCH.encode()).hexdigest())
            if previous:
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(output.exists())
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.read_text(), "failed_tests=TestMerge\n")
                output.unlink()
                self.git("restore", "--source=HEAD", "--staged", "--worktree", "pkg/example.go")

    def test_e2e_retry_needs_a_failed_candidate_spec(self):
        self.publication()
        self.env.update(CANDIDATE_PATCH=str(self.root / "candidate-input/candidate.patch"),
                        RESULT_FILE=str(self.root / "candidate-input/agent-result.json"))
        # Use the real outer shell and a failing validation script.
        command = body("Reproduce baseline and validate candidate").replace(
            "bash .fullsend/rhdh/scripts/fullsend_upgrade_validate.sh", "false")

        def validate(previous=""):
            return subprocess.run(["/bin/bash", "-c", command], cwd=self.root, capture_output=True,
                                  env=dict(self.env, UPGRADE_FAILED_TESTS=previous))

        self.assertNotEqual(validate().returncode, 0)
        spec = {"State": "failed", "LeafNodeLocation": {"FileName": "/repo/e2e_test.go", "LineNumber": 42},
                "Failure": {"Message": "private details"}}
        (self.root / "upgrade-candidate.json").write_text(json.dumps([{"SpecReports": [spec]}]))
        self.assertNotEqual(validate("TestMerge").returncode, 0)
        self.assertEqual(validate().returncode, 0)
        self.assertEqual((self.root / "step-output").read_text(), "failed_tests=e2e_test.go:42\n")

    def publication(self):
        artifact = self.root / "candidate-input"
        artifact.mkdir()
        (artifact / "candidate.patch").write_text(PATCH)
        (artifact / "agent-result.json").write_text('{"classification":"operator_regression"}')
        for name, key in (("candidate.patch", "EXPECTED_PATCH_SHA"), ("agent-result.json", "EXPECTED_RESULT_SHA")):
            self.env[key] = hashlib.sha256((artifact / name).read_bytes()).hexdigest()
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True, env=self.env)
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.tool("gh", '''#!/usr/bin/env python3
import os, pathlib, subprocess, sys
e, args = os.environ, sys.argv[1:]
with open(e['RUNNER_TEMP'] + '/gh-calls', 'a') as stream:
    stream.write(' '.join(args) + '\\n')
if args[0] == 'api':
    pushed = subprocess.check_output(['git', 'ls-remote', '--heads', 'origin', 'refs/heads/fullsend/upgrade-42-2-7'])
    print('b' * 40 if e.get('MOVE_BEFORE_PUSH') or (e.get('MOVE_AFTER_PUSH') and pushed) else e['EXPECTED_TARGET_SHA'])
elif args[:2] == ['pr', 'list']:
    print(e.get('EXISTING_PR', '0'))
elif args[:2] == ['pr', 'create']:
    if '--draft' not in args: sys.exit(9)
    print('https://github.com/org/repo/pull/1')
elif args != ['auth', 'setup-git']:
    sys.exit(8)
''')

    def test_publication_pushes_only_validated_patch_and_opens_a_draft(self):
        self.publication()
        result = self.run_step("Publish draft PR")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("refs/heads/fullsend/upgrade-42-2-7", self.git("ls-remote", "--heads", "origin"))
        self.assertEqual(self.git("show", "HEAD:pkg/example.go"), "new\n")
        self.assertIn("pr create", (self.root / "gh-calls").read_text())
        body_text = (self.root / "pr-body.md").read_text()
        self.assertIn("https://github.com/org/repo/actions/runs/42/job/7", body_text)
        self.assertNotIn("jira", body_text.lower())
        # Replays leave the published branch untouched; they do not update or force-push it.
        before = self.git("ls-remote", "--heads", "origin")
        self.assertNotEqual(self.run_step("Publish draft PR").returncode, 0)
        self.assertEqual(self.git("ls-remote", "--heads", "origin"), before)

    def test_changed_hash_release_target_or_moving_base_stops_before_push(self):
        self.publication()
        before = self.git("ls-remote", "--heads", "origin")
        for env in ({"EXPECTED_PATCH_SHA": "0" * 64}, {"EXPECTED_RESULT_SHA": "0" * 64},
                    {"UPGRADE_TO_BRANCH": "release-2.1"}, {"MOVE_BEFORE_PUSH": "1"}, {"EXISTING_PR": "1"}):
            with self.subTest(env=env):
                self.assertNotEqual(self.run_step("Publish draft PR", **env).returncode, 0)
                self.assertEqual(self.git("ls-remote", "--heads", "origin"), before)

    def test_base_moving_after_push_leaves_branch_without_creating_pr(self):
        self.publication()
        result = self.run_step("Publish draft PR", MOVE_AFTER_PUSH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refs/heads/fullsend/upgrade-42-2-7", self.git("ls-remote", "--heads", "origin"))
        self.assertNotIn("pr create", (self.root / "gh-calls").read_text())

    def test_remote_lookup_error_stops_before_publication(self):
        self.publication()
        self.git("remote", "set-url", "origin", str(self.root / "missing.git"))
        result = self.run_step("Publish draft PR")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "gh-calls").exists())
        self.assertEqual(self.git("branch", "--show-current").strip(), "main")


class WorkflowContractTest(unittest.TestCase):
    def test_validation_and_publication_share_the_scanned_candidate(self):
        self.assertEqual(WORKER.count("uses: actions/upload-artifact@"), 1)
        for job in ("diagnose", "unit_tests", "validate", "publish"):
            section = re.split(r"^  \w+:$", WORKER.split(f"  {job}:\n", 1)[1], maxsplit=1, flags=re.M)[0]
            self.assertIn("name: upgrade-candidate-${{ inputs.job_id }}", section)

    def test_native_handoff_keeps_required_gates(self):
        self.assertRegex(ENTRY, r"workflow_run:\s+workflows:\s+- Nightly checks\s+- Nightly checks \(Upgrade\)\s+types: \[completed\]")
        self.assertIn("github.event.workflow_run.conclusion == 'failure'", ENTRY)
        self.assertIn("github.event_name == 'workflow_dispatch'", ENTRY)
        self.assertRegex(HARNESS, r"privilege_levels:\s+default: read")
        self.assertRegex(HARNESS, r"max_iterations: 1\s")
        self.assertIn("/scripts/validate-output-schema.sh#sha256=", HARNESS)
        self.assertNotIn("post_script:", HARNESS)
        self.assertIn("src: ${RUNNER_TEMP}/original-upgrade.log\n    dest: /tmp/nightly.log", HARNESS)
        self.assertNotIn("GH_TOKEN", HARNESS)
        for name in ("Diagnose and prepare candidate", "Extract eligible candidate"):
            self.assertIn("if: steps.preflight.outputs.supported == 'true'", step(name))
        unit_tests = WORKER.split("  unit_tests:\n", 1)[1].split("  validate:\n", 1)[0]
        self.assertIn("  validate:\n    needs: [diagnose, unit_tests]", WORKER)
        validation = WORKER.split("  validate:\n", 1)[1].split("  publish:\n", 1)[0]
        self.assertIn("gh api --allow-escape-sequences", validation)
        self.assertIn("needs.diagnose.outputs.eligible == 'true'", unit_tests)
        self.assertIn("vars.FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED == 'true'", unit_tests)
        self.assertIn("inputs.to_branch == github.event.repository.default_branch", unit_tests)
        self.assertIn("if: needs.unit_tests.outputs.passed == 'true'", WORKER)
        self.assertIn("needs.validate.outputs.passed == 'true'", WORKER)
        attempts = (ROOT / ".github/workflows/fullsend-upgrade-job.yaml").read_text()
        self.assertEqual(attempts.count("uses: ./.github/workflows/fullsend-upgrade-worker.yaml"), 2)
        self.assertIn("if: needs.first.outputs.failed_tests != ''", attempts)
        for text in (ENTRY, WORKER, HARNESS):
            self.assertNotIn("jira", text.lower())
            self.assertNotIn("secrets: inherit", text)
            self.assertNotRegex(text, r"(?m)^\s+environment:")
        self.assertNotIn("upgrade-diagnostics", WORKER)
        self.assertNotIn("--force", body("Publish draft PR"))


if __name__ == "__main__":
    unittest.main()
