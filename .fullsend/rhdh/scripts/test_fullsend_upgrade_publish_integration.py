"""Exercise publication retries with disposable local Git repositories."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fullsend_upgrade_publish import main as publish


class PublicationRetryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "pkg").mkdir()
        (self.repo / "pkg/example.go").write_text("old\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "baseline",
        )
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.workspace = self.root / "workspace"
        output = self.workspace / "agent-output/job-7"
        output.mkdir(parents=True)
        (output / "candidate.patch").write_text(
            "diff --git a/pkg/example.go b/pkg/example.go\n--- a/pkg/example.go\n+++ b/pkg/example.go\n@@ -1 +1 @@\n-old\n+new\n"
        )
        (output / "agent-result.json").write_text(
            json.dumps(
                {
                    "classification": "operator_regression",
                    "summary": "Database failure",
                    "evidence": ["job log"],
                    "failure_signature": "database migration was rejected",
                    "jira_status": "unavailable",
                    "related_jira": [],
                }
            )
        )
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("FULLSEND_JIRA_")
        }

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], text=True, stderr=subprocess.PIPE
        )

    def test_publication_resumes_a_real_git_branch_without_creating_another_issue(self):
        self.git("checkout", "--detach", self.sha)
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "HEAD:refs/heads/main")
        artifact = self.workspace / "agent-output/job-7"
        patch_bytes = (artifact / "candidate.patch").read_bytes()
        result_bytes = (artifact / "agent-result.json").read_bytes()
        patch_hash, result_hash = (
            hashlib.sha256(patch_bytes).hexdigest(),
            hashlib.sha256(result_bytes).hexdigest(),
        )
        metadata = {
            "repository": "org/repo",
            "run_id": 42,
            "attempt": 1,
            "job_id": 7,
            "from_branch": "release-2.1",
            "to_branch": "main",
            "suite": "upgrade",
            "target_sha": self.sha,
            "source_sha": self.sha,
            "classification": "operator_regression",
            "patch_sha256": patch_hash,
            "result_sha256": result_hash,
        }
        (artifact / "validation.json").write_text(json.dumps(metadata))
        env = dict(
            self.env,
            GITHUB_REPOSITORY="org/repo",
            GITHUB_RUN_ID="99",
            UPGRADE_RUN_ID="42",
            UPGRADE_RUN_ATTEMPT="1",
            UPGRADE_JOB_ID="7",
            UPGRADE_FROM_BRANCH="release-2.1",
            UPGRADE_TO_BRANCH="main",
            DEFAULT_BRANCH="main",
            FAILURE_SUITE="upgrade",
            EXPECTED_TARGET_SHA=self.sha,
            EXPECTED_SOURCE_SHA=self.sha,
            EXPECTED_PATCH_SHA=patch_hash,
            EXPECTED_RESULT_SHA=result_hash,
            VERIFIED_ARTIFACT_DIR=str(artifact),
            TARGET_REPO_DIR=str(self.repo),
            FULLSEND_JIRA_TOKEN="dummy",
            FULLSEND_JIRA_EMAIL="user@example.com",
        )
        description = "\n".join(
            [
                "Repository: org/repo",
                "Workflow: Nightly checks (Upgrade)",
                "Job: E2E Upgrade: release-2.1 => main",
                "Step: Run E2E tests (RHDH Operator Upgrade path: release-2.1 => main)",
                "Branch pair: release-2.1 => main",
                "Failure signature: database migration was rejected",
            ]
        )
        created = []

        def opener(request, timeout):
            if request.full_url.endswith("/search/jql"):
                response = {"issues": [], "isLast": True}
            elif request.full_url.endswith("/versions"):
                response = []
            elif request.full_url.endswith("/issue"):
                created.append(json.loads(request.data))
                response = {"key": "RHDHBUGS-123"}
            else:
                response = {
                    "key": "RHDHBUGS-123",
                    "fields": {
                        "description": description,
                        "status": {"statusCategory": {"key": "new"}},
                    },
                }
            return io.BytesIO(json.dumps(response).encode())

        real_output = subprocess.check_output
        attempts = []

        def output(command, **kwargs):
            if command[0] != "gh":
                return real_output(command, **kwargs)
            if command[1] == "api":
                return self.sha
            if command[1:3] == ("pr", "list"):
                return "0"
            if command[1:3] == ("pr", "create"):
                attempts.append(command)
                if len(attempts) == 1:
                    raise subprocess.CalledProcessError(1, command)
                return "https://github.com/org/repo/pull/1"
            return ""

        with (
            patch.dict(os.environ, env, clear=True),
            patch("subprocess.check_output", side_effect=output),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                publish(opener=opener)
            pushed = self.git(
                "ls-remote", "--heads", "origin", "refs/heads/fullsend/upgrade-42-1-7"
            )
            retry = self.root / "retry"
            subprocess.run(
                ["git", "clone", "-q", "--branch", "main", str(remote), str(retry)],
                check=True,
            )
            os.environ["TARGET_REPO_DIR"] = str(retry)
            publish(opener=opener)
            self.assertEqual(
                self.git(
                    "ls-remote",
                    "--heads",
                    "origin",
                    "refs/heads/fullsend/upgrade-42-1-7",
                ),
                pushed,
            )
        self.assertEqual(len(created), 1)
        self.assertEqual(len(attempts), 2)


if __name__ == "__main__":
    unittest.main()
