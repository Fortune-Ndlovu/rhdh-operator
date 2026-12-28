import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from fullsend_upgrade_jira import ensure_issue, public_candidates, search


DESCRIPTION = "\n".join([
    "Repository: org/repo", "Workflow: Nightly checks (Upgrade)",
    "Job: E2E Upgrade: release-2.1 => main",
    "Step: Run E2E tests (RHDH Operator Upgrade path: release-2.1 => main)",
    "Branch pair: release-2.1 => main",
    "Failure signature: [FAIL] Operator upgrade with existing instances",
])


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class JiraSearchTest(unittest.TestCase):
    def test_ensure_command_fails_without_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "context.json").write_text("{}")
            env = {key: value for key, value in os.environ.items() if not key.startswith("FULLSEND_JIRA_")}
            command = subprocess.run([sys.executable, str(Path(__file__).with_name("fullsend_upgrade_jira.py")),
                                      "ensure", str(root / "result.json"), "--context", str(root / "context.json")],
                                     env=env, capture_output=True, text=True)
            self.assertNotEqual(command.returncode, 0)
            self.assertEqual(json.loads((root / "result.json").read_text())["status"], "unavailable")

    def test_restricted_match_never_leaves_helper(self):
        context = {"repository": "org/repo", "suite": "upgrade", "from_branch": "release-2.1",
                   "to_branch": "main", "failure_signature": "[FAIL] Operator upgrade with existing instances"}
        def opener(request, timeout):
            if "/search/jql" in request.full_url:
                return Response(json.dumps({"issues": [{"key": "RHDHBUGS-888", "fields": {"description": DESCRIPTION}}]}).encode())
            self.assertIsNone(request.get_header("Authorization"))
            raise urllib.error.HTTPError(request.full_url, 404, "not visible", {}, None)
        result = ensure_issue("dummy", "user@example.com", context, opener)
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("RHDHBUGS-888", json.dumps(result))

    def test_keyword_hit_without_matching_context_requires_human_review(self):
        context = {"repository": "org/repo", "suite": "upgrade", "from_branch": "release-2.1",
                   "to_branch": "main", "failure_signature": "database migration was rejected"}
        def opener(request, timeout):
            payload = json.loads(request.data) if request.data else {}
            if "/search/jql" in request.full_url:
                if "FULLSEND_FINGERPRINT" in payload["jql"] or "labels =" in payload["jql"]:
                    return Response(b'{"issues":[],"isLast":true}')
                return Response(b'{"issues":[{"key":"RHDHBUGS-123","fields":{"summary":"unrelated upgrade failure"}}],"isLast":true}')
            self.fail("Unverified candidate must not cause another API operation")
        result = ensure_issue("dummy", "user@example.com", context, opener)
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("RHDHBUGS-123", json.dumps(result))

    def test_missing_token(self):
        self.assertEqual(search("", "")["status"], "unavailable")

    def test_candidates_are_not_disclosed(self):
        def opener(request, timeout):
            self.assertEqual(request.full_url, "https://redhat.atlassian.net/rest/api/3/search/jql")
            self.assertEqual(timeout, 20)
            return Response(json.dumps({"issues": [{"id": "123", "key": "SECRET-123"}]}).encode())
        result = search("token", "user@example.com", opener)
        self.assertEqual(result["status"], "candidates_found")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertNotIn("token", json.dumps(result))

    def test_empty_and_failed_search(self):
        self.assertEqual(search("token", "", lambda *_a, **_k: Response(b'{"issues":[]}'))["status"],
                         "no_candidates")

        def failing(*_args, **_kwargs):
            raise urllib.error.URLError("failure")

        self.assertEqual(search("token", "", failing)["status"], "unavailable")

    def test_public_search_never_sends_credentials(self):
        def opener(request, timeout):
            self.assertIsNone(request.get_header("Authorization"))
            return Response(json.dumps({"issues": [
                {"key": "RHDHBUGS-123", "fields": {"summary": "Upgrade fails"}},
                {"key": "SECRET-123", "fields": {"summary": "not allowed"}},
            ]}).encode())
        self.assertEqual(public_candidates(opener), [{"key": "RHDHBUGS-123", "summary": "Upgrade fails"}])

    def test_ensure_issue_reuses_existing_bug(self):
        context = {
            "repository": "org/repo",
            "suite": "upgrade",
            "from_branch": "release-2.1",
            "to_branch": "main",
            "failure_signature": "[FAIL] Operator upgrade with existing instances",
            "run_url": "https://github.com/org/repo/actions/runs/123",
            "job_url": "https://github.com/org/repo/actions/runs/123/job/456",
        }

        def opener(request, timeout):
            body = json.loads(request.data.decode()) if request.data else {}
            if request.full_url.endswith("/search/jql"):
                return Response(json.dumps({"issues": [{"key": "RHDHBUGS-888", "fields": {"description": DESCRIPTION}}]}).encode())
            if request.full_url.endswith("/RHDHBUGS-888?fields=key"):
                self.assertIsNone(request.get_header("Authorization"))
                return Response(b'{"key":"RHDHBUGS-888"}')
            self.fail(f"unexpected request: {request.full_url}")

        result = ensure_issue("token", "user@example.com", context, opener)
        self.assertEqual(result["status"], "existing")
        self.assertEqual(result["issue_key"], "RHDHBUGS-888")

    def test_ensure_issue_creates_bug_when_missing(self):
        context = {
            "repository": "org/repo",
            "suite": "upgrade",
            "from_branch": "release-2.1",
            "to_branch": "main",
            "failure_signature": "[FAIL] Operator upgrade with existing instances",
            "run_url": "https://github.com/org/repo/actions/runs/123",
            "job_url": "https://github.com/org/repo/actions/runs/123/job/456",
        }

        def opener(request, timeout):
            body = json.loads(request.data.decode()) if request.data else {}
            if request.full_url.endswith("/search/jql"):
                return Response(json.dumps({"issues": []}).encode())
            if request.full_url.endswith("/project/RHDHBUGS/versions"):
                return Response(json.dumps([
                    {"id": "42", "name": "2.2.0", "released": False, "archived": False}
                ]).encode())
            if request.full_url.endswith("/issue"):
                payload = json.loads(request.data.decode())
                self.assertEqual(payload["fields"]["project"]["key"], "RHDHBUGS")
                return Response(json.dumps({"key": "RHDHBUGS-999"}).encode())
            if request.full_url.endswith("/RHDHBUGS-999?fields=key"):
                self.assertIsNone(request.get_header("Authorization"))
                return Response(b'{"key":"RHDHBUGS-999"}')
            self.fail(f"unexpected request: {request.full_url}")

        with patch.dict(os.environ, {}, clear=True):
            result = ensure_issue("token", "user@example.com", context, opener)
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["issue_key"], "RHDHBUGS-999")


if __name__ == "__main__":
    unittest.main()
