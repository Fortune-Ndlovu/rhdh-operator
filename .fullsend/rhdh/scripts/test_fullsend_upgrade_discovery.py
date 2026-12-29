import copy
import json
import re
import unittest
from pathlib import Path

from fullsend_upgrade_discovery import resolve_event, select_jobs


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
                                  "from_branch": "release-2.1", "to_branch": "main", "suite": "upgrade"}])
        self.assertEqual(handoff, [])

    def test_failed_main_to_main_test_is_selectable(self):
        matrix, handoff = self.select([job(source="main", target="main")])
        self.assertEqual(matrix, [{"run_id": 42, "attempt": 1, "job_id": 7,
                                  "from_branch": "main", "to_branch": "main", "suite": "upgrade"}])
        self.assertEqual(handoff, [])

    def test_nightly_e2e_only(self):
        run = event()
        run["workflow_run"]["path"] = ".github/workflows/nightly.yaml"
        nightly = {"id": 9, "name": "Nightly Tests on main", "conclusion": "failure",
                   "steps": [{"name": "Run E2E tests", "conclusion": "failure"}]}
        selected, handoff = self.select([nightly], run)
        self.assertEqual(selected, [{"run_id": 42, "attempt": 1, "job_id": 9,
                                     "from_branch": "main", "to_branch": "main", "suite": "nightly_e2e"}])
        self.assertEqual(handoff, [])
        nightly["steps"][0]["name"] = "Test"
        selected, handoff = self.select([nightly], run)
        self.assertEqual(selected, [])
        self.assertIn("needs human", handoff[0])

    def test_manual_replay_fetches_and_verifies_the_run(self):
        run = event()["workflow_run"]
        paths = []
        def fetch(path):
            paths.append(path)
            return run
        replay = resolve_event({}, "workflow_dispatch", "org/repo", "42", fetch)
        self.assertEqual(paths, ["repos/org/repo/actions/runs/42"])
        self.assertEqual(self.select([job()], replay)[0][0]["run_id"], 42)
        for run_id in ("0", "42/attempts/1", "-1"):
            with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                resolve_event({}, "workflow_dispatch", "org/repo", run_id, fetch)
        with self.assertRaises(ValueError):
            resolve_event({}, "workflow_dispatch", "org/repo", "43", fetch)
        run["head_repository"]["full_name"] = "other/repo"
        with self.assertRaises(ValueError):
            self.select([job()], replay)

    def test_workflow_completion_uses_the_event_run_without_a_manual_id(self):
        original = event()
        def unexpected_fetch(path):
            self.fail(f"The completion event already identifies the run: {path}")
        resolved = resolve_event(original, "workflow_run", "org/repo", "", unexpected_fetch)
        self.assertIs(resolved, original)
        self.assertEqual(self.select([job()], resolved)[0][0]["run_id"], 42)

    def test_nightly_main_only_input_preserves_release_matrix(self):
        workflow = (Path(__file__).resolve().parents[3] /
                    ".github/workflows/nightly-upgrade-test.yaml").read_text(encoding="utf-8")
        match = re.search(r"fromJSON\(inputs\.main_only\s*&&\s*'([^']+)'\s*\|\|\s*'([^']+)'\)",
                          workflow, re.DOTALL)
        self.assertIsNotNone(match)
        smoke, release = (json.loads(value) for value in match.groups())
        self.assertEqual(smoke, [{"from_branch": "main", "to_branch": "main"}])
        self.assertEqual(release, [
            {"from_branch": "release-1.8", "to_branch": "release-1.9"},
            {"from_branch": "release-1.9", "to_branch": "release-1.10"},
            {"from_branch": "release-1.10", "to_branch": "release-2.1"},
            {"from_branch": "release-2.1", "to_branch": "main"},
        ])

    def test_setup_failure_is_handoff(self):
        selected, handoff = self.select([job(step="Create Kind cluster")])
        self.assertEqual(selected, [])
        self.assertIn("needs human", handoff[0])

    def test_image_skip_does_not_select(self):
        selected, _ = self.select([job(conclusion="success")])
        self.assertEqual(selected, [])

    def test_wrong_or_untrusted_event_rejected(self):
        for field, value in [("path", "other.yaml"), ("event", "pull_request"),
                             ("conclusion", "success"), ("conclusion", "cancelled"),
                             ("status", "in_progress"), ("head_branch", "other"),
                             ("repository", {"full_name": "other/repo"})]:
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
