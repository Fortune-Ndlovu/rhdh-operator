import io
import json
import unittest
import urllib.error

from fullsend_upgrade_jira import public_candidates, search


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class JiraSearchTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
