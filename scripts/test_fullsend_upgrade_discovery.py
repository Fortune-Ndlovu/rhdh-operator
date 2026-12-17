import copy
import unittest

from fullsend_upgrade_discovery import select_jobs


def event():
    return {"action": "completed", "workflow_run": {
        "id": 42, "run_attempt": 1, "status": "completed", "conclusion": "failure",
        "path": ".github/workflows/nightly-upgrade-test.yaml", "head_branch": "main",
        "event": "schedule", "repository": {"full_name": "org/repo"},
        "head_repository": {"full_name": "org/repo"}}}


def job(source="release-2.1", target="main", conclusion="failure", step=None):
    name = f"E2E Upgrade: {source} => {target}"
    return {"id": 7, "name": name, "conclusion": conclusion, "steps": [{
        "name": step or f"Run E2E tests (RHDH Operator Upgrade path: {source} => {target})",
        "conclusion": "failure" if conclusion == "failure" else "success"}]}


class DiscoveryTest(unittest.TestCase):
    def select(self, jobs, run=None):
        return select_jobs(run or event(), "org/repo", "main", [{"total_count": len(jobs), "jobs": jobs}])

    def test_failed_test_only(self):
        matrix, handoff = self.select([job()])
        self.assertEqual(matrix, [{"run_id": 42, "attempt": 1, "job_id": 7,
                                  "from_branch": "release-2.1", "to_branch": "main"}])
        self.assertEqual(handoff, [])

    def test_setup_failure_is_handoff(self):
        selected, handoff = self.select([job(step="Create Kind cluster")])
        self.assertEqual(selected, [])
        self.assertIn("needs human", handoff[0])

    def test_image_skip_does_not_select(self):
        selected, _ = self.select([job(conclusion="success")])
        self.assertEqual(selected, [])

    def test_wrong_or_untrusted_event_rejected(self):
        for field, value in [("path", "other.yaml"), ("event", "pull_request"),
                             ("conclusion", "success"), ("head_branch", "other")]:
            run = event()
            run["workflow_run"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.select([job()], run)
        run = event()
        run["workflow_run"]["head_repository"]["full_name"] = "fork/repo"
        with self.assertRaises(ValueError):
            self.select([job()], run)

    def test_missing_evidence_and_unknown_jobs_fail_closed(self):
        broken = job()
        broken.pop("steps")
        with self.assertRaises(ValueError):
            self.select([broken])
        broken = job()
        broken["name"] = "something unexpected"
        with self.assertRaises(ValueError):
            self.select([broken])

    def test_incomplete_pagination_fails_closed(self):
        with self.assertRaises(ValueError):
            select_jobs(event(), "org/repo", "main", [{"total_count": 2, "jobs": [job()]}])

    def test_two_pages_and_duplicate_job(self):
        other = job("release-1.10", "release-2.1")
        other["id"] = 8
        pages = [{"total_count": 2, "jobs": [job()]}, {"total_count": 2, "jobs": [other]}]
        self.assertEqual(len(select_jobs(event(), "org/repo", "main", pages)[0]), 2)
        pages[1]["jobs"] = [copy.deepcopy(pages[0]["jobs"][0])]
        with self.assertRaises(ValueError):
            select_jobs(event(), "org/repo", "main", pages)


if __name__ == "__main__":
    unittest.main()
