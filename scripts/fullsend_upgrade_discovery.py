#!/usr/bin/env python3
"""Find failed operator upgrade test jobs without trusting job-provided code."""

import json
import os
import re
import subprocess
import sys


WORKFLOW = ".github/workflows/nightly-upgrade-test.yaml"
NIGHTLY_WORKFLOW = ".github/workflows/nightly.yaml"
JOB = re.compile(r"^E2E Upgrade: (release-\d+\.\d+|main) => (release-\d+\.\d+|main)$")
NIGHTLY_JOB = re.compile(r"^Nightly Tests on (release-\d+\.\d+|main)$")


def select_jobs(event, repository, default_branch, pages):
    """Return a matrix and handoff reasons; reject malformed or untrusted input."""
    run = event.get("workflow_run") or {}
    if (
        event.get("action") != "completed"
        or run.get("status") != "completed"
        or run.get("conclusion") != "failure"
        or run.get("path") not in (WORKFLOW, NIGHTLY_WORKFLOW)
        or (run.get("repository") or {}).get("full_name") != repository
        or (run.get("head_repository") or {}).get("full_name") != repository
        or run.get("head_branch") != default_branch
        or run.get("event") not in ("schedule", "workflow_dispatch")
    ):
        raise ValueError("not a trusted failed nightly upgrade run")
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
        raise ValueError("run ID or attempt is missing or invalid")
    if not isinstance(pages, list) or not pages:
        raise ValueError("job pages are missing")
    expected = pages[0].get("total_count")
    if type(expected) is not int or expected < 0:
        raise ValueError("job count is missing")
    jobs = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("jobs"), list):
            raise ValueError("invalid job page")
        jobs.extend(page["jobs"])
    if len(jobs) != expected:
        raise ValueError("incomplete job list")

    selected, handoffs, seen = [], [], set()
    for job in jobs:
        if job.get("conclusion") != "failure":
            continue
        name, job_id = job.get("name", ""), job.get("id")
        job_pattern = JOB if run["path"] == WORKFLOW else NIGHTLY_JOB
        match = job_pattern.fullmatch(name) if isinstance(name, str) else None
        if not match or type(job_id) is not int or job_id < 1 or job_id in seen:
            raise ValueError("unrecognised or duplicate failed job")
        seen.add(job_id)
        if run["path"] == WORKFLOW:
            source, target = match.groups()
            suite = "upgrade"
            expected_step = f"Run E2E tests (RHDH Operator Upgrade path: {source} => {target})"
        else:
            source = target = match.group(1)
            suite = "nightly_e2e"
            expected_step = "Run E2E tests"
        steps = job.get("steps")
        if not isinstance(steps, list):
            raise ValueError("failed job has no step evidence")
        failed = [s.get("name") for s in steps if s.get("conclusion") == "failure"]
        if expected_step not in failed:
            label = f"{source} => {target}" if suite == "upgrade" else target
            handoffs.append(f"{label}: failed outside the supported E2E test; needs human triage")
            continue
        selected.append({"run_id": run_id, "attempt": attempt, "job_id": job_id,
                         "from_branch": source, "to_branch": target, "suite": suite})
    if not seen:
        handoffs.append("Run failed but no failed matrix job could be identified; needs human triage")
    return selected, handoffs


def resolve_event(event, event_name, repository, failed_run_id, fetch_run):
    """A manual replay gets its event from GitHub, never from supplied job data."""
    if event_name == "workflow_run":
        return event
    if event_name != "workflow_dispatch" or not re.fullmatch(r"[1-9][0-9]*", failed_run_id):
        raise ValueError("invalid manual replay request")
    run = fetch_run(f"repos/{repository}/actions/runs/{failed_run_id}")
    if not isinstance(run, dict) or type(run.get("id")) is not int or run["id"] != int(failed_run_id):
        raise ValueError("manual replay run identity mismatch")
    return {"action": "completed", "workflow_run": run}


def main():
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as stream:
        event = json.load(stream)
    repository = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("invalid repository")
    def fetch_run(path):
        return json.loads(subprocess.check_output(["gh", "api", path], text=True))
    event = resolve_event(event, os.environ["GITHUB_EVENT_NAME"], repository,
                          os.environ.get("FAILED_RUN_ID", ""), fetch_run)
    run = event.get("workflow_run") or {}
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
        raise ValueError("invalid run ID or attempt")
    path = f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    result = subprocess.run(["gh", "api", "--paginate", "--slurp", path], check=True,
                            capture_output=True, text=True)
    selected, handoffs = select_jobs(event, repository, os.environ["DEFAULT_BRANCH"],
                                     json.loads(result.stdout))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"has_candidates={'true' if selected else 'false'}\n")
        output.write(f"matrix={json.dumps({'include': selected}, separators=(',', ':'))}\n")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write("## Nightly operator upgrade failure\n\n")
        summary.write(f"Run: {run_id}, attempt: {attempt}. Eligible failed test jobs: {len(selected)}.\n\n")
        for reason in handoffs:
            summary.write(f"- {reason}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Upgrade discovery stopped: {exc}", file=sys.stderr)
        sys.exit(1)
