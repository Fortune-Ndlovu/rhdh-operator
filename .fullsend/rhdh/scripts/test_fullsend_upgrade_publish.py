import hashlib
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fullsend_upgrade_publish import main, validate_metadata


class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.patch = b"example patch"
        self.result = b"example result"
        self.env = {"GITHUB_REPOSITORY": "org/repo", "UPGRADE_RUN_ID": "42",
                    "UPGRADE_RUN_ATTEMPT": "1", "UPGRADE_JOB_ID": "7",
                    "UPGRADE_FROM_BRANCH": "release-2.1", "UPGRADE_TO_BRANCH": "main",
                    "DEFAULT_BRANCH": "main", "FAILURE_SUITE": "upgrade"}
        self.metadata = {"repository": "org/repo", "run_id": 42, "attempt": 1,
                         "job_id": 7, "from_branch": "release-2.1", "to_branch": "main",
                         "target_sha": "a" * 40, "source_sha": "b" * 40,
                         "patch_sha256": hashlib.sha256(self.patch).hexdigest(),
                         "result_sha256": hashlib.sha256(self.result).hexdigest(),
                         "classification": "operator_regression", "suite": "upgrade"}
        self.env.update(EXPECTED_TARGET_SHA=self.metadata["target_sha"],
                        EXPECTED_SOURCE_SHA=self.metadata["source_sha"],
                        EXPECTED_PATCH_SHA=self.metadata["patch_sha256"],
                        EXPECTED_RESULT_SHA=self.metadata["result_sha256"])

    def test_matching_validation(self):
        validate_metadata(self.metadata, self.env, self.patch, self.result)

    def test_rejects_wrong_run_branch_sha_or_patch(self):
        for key, value in [("run_id", 43), ("target_sha", "bad"), ("source_sha", "bad"),
                           ("to_branch", "release-2.1"), ("classification", "image"),
                           ("classification", "test_bug"),
                           ("suite", "unknown"),
                           ("patch_sha256", "0" * 64), ("result_sha256", "0" * 64),
                           ("repository", "other/repo")]:
            data = dict(self.metadata)
            data[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_metadata(data, self.env, self.patch, self.result)

    def test_rejects_unapproved_release_target(self):
        env = dict(self.env, UPGRADE_TO_BRANCH="release-2.1")
        data = dict(self.metadata, to_branch="release-2.1")
        with self.assertRaises(ValueError):
            validate_metadata(data, env, self.patch, self.result)

    def test_accepts_nightly_suite_and_binds_it_to_the_job(self):
        data = dict(self.metadata, suite="nightly_e2e")
        env = dict(self.env, FAILURE_SUITE="nightly_e2e")
        validate_metadata(data, env, self.patch, self.result)
        with self.assertRaises(ValueError):
            validate_metadata(data, self.env, self.patch, self.result)

    def test_publish_is_draft_and_checks_base_before_push(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, artifact = root / "repo", root / "artifact"
            repo.mkdir()
            artifact.mkdir()
            result = json.dumps({"classification": "operator_regression", "summary": "A failure",
                                 "related_jira": ["RHDHBUGS-123"],
                                 "failure_signature": "[FAIL] Operator upgrade with existing instances"}).encode()
            (artifact / "candidate.patch").write_bytes(self.patch)
            (artifact / "agent-result.json").write_bytes(result)
            metadata = dict(self.metadata, result_sha256=hashlib.sha256(result).hexdigest())
            (artifact / "validation.json").write_text(json.dumps(metadata), encoding="utf-8")
            env = dict(self.env, TARGET_REPO_DIR=str(repo), VERIFIED_ARTIFACT_DIR=str(artifact),
                       EXPECTED_RESULT_SHA=metadata["result_sha256"], GITHUB_RUN_ID="99")
            calls = []

            def fake_run(*args, cwd=None):
                calls.append(args)
                if args[:3] == ("git", "rev-parse", "HEAD") or args[:2] == ("gh", "api"):
                    return "a" * 40
                if args[:3] == ("gh", "pr", "list"):
                    return "0"
                if args[:3] == ("gh", "pr", "create"):
                    return "https://github.com/org/repo/pull/1"
                return ""

            def fake_jira(*args):
                calls.append(("jira", "ensure"))
                return "RHDHBUGS-123", "existing"

            with patch.dict(os.environ, env, clear=True), patch("fullsend_upgrade_publish.run", side_effect=fake_run), \
                 patch("fullsend_upgrade_publish.check_patch", return_value=["pkg/example.go"]), \
                 patch("fullsend_upgrade_publish.check_git_paths"), \
                  patch("fullsend_upgrade_publish.ensure_jira_issue", side_effect=fake_jira), \
                 contextlib.redirect_stdout(io.StringIO()):
                main()
            create = next(call for call in calls if call[:3] == ("gh", "pr", "create"))
            self.assertIn("--draft", create)
            self.assertLess(next(i for i, c in enumerate(calls) if c[:2] == ("gh", "api")),
                            next(i for i, c in enumerate(calls) if c[:2] == ("git", "push")))
            self.assertLess(calls.index(("jira", "ensure")),
                            next(i for i, c in enumerate(calls) if c[:2] == ("git", "push")))
            body = (artifact / "pr-body.md").read_text(encoding="utf-8")
            self.assertIn("## Which issue(s) does this PR fix or relate to", body)
            self.assertIn("https://redhat.atlassian.net/browse/RHDHBUGS-123", body)

    def test_matching_remote_branch_can_resume_without_another_push(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, artifact = root / "repo", root / "artifact"
            repo.mkdir()
            artifact.mkdir()
            result = json.dumps({"classification": "operator_regression", "summary": "A failure",
                                 "related_jira": [], "failure_signature": "database migration was rejected"}).encode()
            (artifact / "candidate.patch").write_bytes(self.patch)
            (artifact / "agent-result.json").write_bytes(result)
            metadata = dict(self.metadata, result_sha256=hashlib.sha256(result).hexdigest())
            (artifact / "validation.json").write_text(json.dumps(metadata))
            env = dict(self.env, TARGET_REPO_DIR=str(repo), VERIFIED_ARTIFACT_DIR=str(artifact),
                       EXPECTED_RESULT_SHA=metadata["result_sha256"], GITHUB_RUN_ID="99")
            calls = []
            def fake_run(*args, cwd=None):
                calls.append(args)
                if args[:3] == ("git", "rev-parse", "HEAD") or args[:2] == ("gh", "api"):
                    return "a" * 40
                if args[:2] == ("git", "ls-remote"):
                    return "c" * 40 + "\trefs/heads/fullsend/upgrade-42-1-7"
                if args[:2] == ("git", "write-tree") or "--format=%T" in args:
                    return "d" * 40
                if "--format=%P" in args:
                    return "a" * 40
                if "--format=%B" in args:
                    return "fix: failure\n\nFullsend-Jira: RHDHBUGS-123"
                if args[:3] == ("gh", "pr", "list"):
                    return "0"
                if args[:3] == ("gh", "pr", "create"):
                    return "https://github.com/org/repo/pull/1"
                return ""
            with patch.dict(os.environ, env, clear=True), patch("fullsend_upgrade_publish.run", side_effect=fake_run), \
                 patch("fullsend_upgrade_publish.check_patch", return_value=["pkg/example.go"]), \
                 patch("fullsend_upgrade_publish.check_git_paths"), \
                 patch("fullsend_upgrade_publish.ensure_jira_issue", return_value=("RHDHBUGS-123", "existing")) as jira, \
                 contextlib.redirect_stdout(io.StringIO()):
                main()
            self.assertFalse(any(call[:2] == ("git", "push") for call in calls))
            self.assertTrue(any(call[:3] == ("gh", "pr", "create") for call in calls))
            self.assertEqual(jira.call_args.kwargs["existing_key"], "RHDHBUGS-123")


if __name__ == "__main__":
    unittest.main()
