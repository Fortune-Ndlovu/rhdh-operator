#!/usr/bin/env python3
"""Publish only a candidate bound to a successful, isolated upgrade validation."""

import hashlib
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from fullsend_upgrade_candidate import check_git_paths, check_patch
from fullsend_upgrade_jira import ensure_issue


SHA = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def validate_metadata(data, env, patch_bytes, result_bytes):
    required = {"repository", "run_id", "attempt", "job_id", "from_branch", "to_branch",
                "target_sha", "source_sha", "patch_sha256", "result_sha256", "classification", "suite"}
    if not isinstance(data, dict) or set(data) != required:
        raise ValueError("invalid validation metadata")
    expected = {"repository": env["GITHUB_REPOSITORY"], "run_id": int(env["UPGRADE_RUN_ID"]),
                "attempt": int(env["UPGRADE_RUN_ATTEMPT"]), "job_id": int(env["UPGRADE_JOB_ID"]),
                "from_branch": env["UPGRADE_FROM_BRANCH"], "to_branch": env["UPGRADE_TO_BRANCH"],
                "suite": env["FAILURE_SUITE"]}
    if any(data[key] != value for key, value in expected.items()):
        raise ValueError("validation belongs to a different run or branch pair")
    if (not REPOSITORY.fullmatch(data["repository"]) or data["to_branch"] != env["DEFAULT_BRANCH"]
            or not SHA.fullmatch(data["target_sha"]) or not SHA.fullmatch(data["source_sha"])):
        raise ValueError("invalid repository, commit or unapproved release target")
    if (data["target_sha"] != env["EXPECTED_TARGET_SHA"] or data["source_sha"] != env["EXPECTED_SOURCE_SHA"]
            or data["patch_sha256"] != env["EXPECTED_PATCH_SHA"]
            or data["result_sha256"] != env["EXPECTED_RESULT_SHA"]):
        raise ValueError("validation does not match the diagnosis job")
    if data["classification"] != "operator_regression":
        raise ValueError("diagnosis is not eligible for a fix")
    if data["suite"] not in ("upgrade", "nightly_e2e"):
        raise ValueError("unknown validation suite")
    if hashlib.sha256(patch_bytes).hexdigest() != data["patch_sha256"]:
        raise ValueError("candidate differs from validated patch")
    if hashlib.sha256(result_bytes).hexdigest() != data["result_sha256"]:
        raise ValueError("diagnosis differs from validated result")


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def ensure_jira_issue(metadata, result, run_url, existing_key=None, opener=None):
    signature = result.get("failure_signature")
    if not isinstance(signature, str) or not signature.strip():
        raise ValueError("diagnosis is missing a failure signature for Jira lookup")
    context = {
        "repository": metadata["repository"],
        "suite": metadata["suite"],
        "from_branch": metadata["from_branch"],
        "to_branch": metadata["to_branch"],
        "failure_signature": signature.strip(),
        "run_url": run_url,
        "job_url": f"{run_url}/job/{metadata['job_id']}",
    }
    if existing_key:
        context["existing_issue_key"] = existing_key
    jira = ensure_issue(
        os.environ.get("FULLSEND_JIRA_TOKEN", ""),
        os.environ.get("FULLSEND_JIRA_EMAIL", ""),
        context,
        **({"opener": opener} if opener is not None else {}),
    )
    if jira.get("status") not in {"existing", "created"} or not isinstance(jira.get("issue_key"), str):
        raise ValueError(f"Jira issue was not ensured: {jira.get('reason', 'unknown error')}")
    return jira["issue_key"], jira["status"]


def main(opener=None):
    repo_dir = Path(os.environ["TARGET_REPO_DIR"]).resolve()
    artifact = Path(os.environ["VERIFIED_ARTIFACT_DIR"]).resolve()
    patch = artifact / "candidate.patch"
    metadata = json.loads((artifact / "validation.json").read_text(encoding="utf-8"))
    result_bytes = (artifact / "agent-result.json").read_bytes()
    result = json.loads(result_bytes)
    patch_bytes = patch.read_bytes()
    validate_metadata(metadata, os.environ, patch_bytes, result_bytes)
    if result.get("classification") != metadata["classification"]:
        raise ValueError("diagnosis and validation classifications differ")
    summary = result.get("summary")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 4096:
        raise ValueError("missing diagnosis summary")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    if server != "https://github.com":
        raise ValueError("unsupported GitHub server")
    paths = check_patch(patch_bytes.decode("utf-8"), repo_dir)
    check_git_paths(str(repo_dir), str(patch), paths)
    run("git", "apply", "--check", "--", str(patch), cwd=repo_dir)
    local_sha = run("git", "rev-parse", "HEAD", cwd=repo_dir)
    remote_sha = run("gh", "api", f"repos/{metadata['repository']}/branches/{metadata['to_branch']}",
                     "--jq", ".commit.sha")
    if local_sha != metadata["target_sha"] or remote_sha != local_sha:
        raise ValueError("target branch moved since candidate validation")
    branch = f"fullsend/upgrade-{metadata['run_id']}-{metadata['attempt']}-{metadata['job_id']}"
    remote_branch = run("git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}", cwd=repo_dir)
    run("git", "checkout", "-b", branch, cwd=repo_dir)
    run("git", "apply", "--", str(patch), cwd=repo_dir)
    run("git", "add", "--", *paths, cwd=repo_dir)
    existing_key = None
    if remote_branch:
        remote_commit = remote_branch.split()[0]
        if not SHA.fullmatch(remote_commit):
            raise ValueError("invalid existing branch revision")
        run("git", "fetch", "--no-tags", "origin", f"refs/heads/{branch}", cwd=repo_dir)
        if (run("git", "show", "-s", "--format=%P", remote_commit, cwd=repo_dir) != local_sha
                or run("git", "show", "-s", "--format=%T", remote_commit, cwd=repo_dir)
                != run("git", "write-tree", cwd=repo_dir)):
            raise ValueError("existing candidate branch differs; human review required")
        message = run("git", "show", "-s", "--format=%B", remote_commit, cwd=repo_dir)
        keys = re.findall(r"^Fullsend-Jira: ((?:RHDHBUGS|RHIDP)-[1-9][0-9]*)$", message, re.MULTILINE)
        if len(keys) != 1:
            raise ValueError("existing candidate branch has no unique Jira association")
        existing_key = keys[0]
    existing = run("gh", "pr", "list", "--repo", metadata["repository"], "--state", "all",
                   "--head", branch, "--base", metadata["to_branch"], "--json", "number", "--jq", ". | length")
    if existing != "0":
        print("Candidate PR already exists; no changes made")
        return

    run_url = f"{server}/{metadata['repository']}/actions/runs/{metadata['run_id']}"
    jira_options = {"opener": opener} if opener is not None else {}
    if existing_key:
        jira_key, jira_status = ensure_jira_issue(metadata, result, run_url, existing_key=existing_key, **jira_options)
    else:
        jira_key, jira_status = ensure_jira_issue(metadata, result, run_url, **jira_options)
    if not remote_branch:
        run("git", "-c", "user.name=github-actions[bot]", "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", "fix: address nightly operator failure", "-m", f"Fullsend-Jira: {jira_key}", cwd=repo_dir)
        run("gh", "auth", "setup-git")
        run("git", "push", "origin", f"HEAD:refs/heads/{branch}", cwd=repo_dir)
    # Refuse to open a PR if the base changed during the push. The new branch is
    # left in place for a maintainer; never force-push or delete it.
    remote_sha = run("gh", "api", f"repos/{metadata['repository']}/branches/{metadata['to_branch']}",
                     "--jq", ".commit.sha")
    if remote_sha != local_sha:
        raise ValueError("target branch moved after push; branch retained without a PR")
    validation_url = f"{server}/{metadata['repository']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    quoted_summary = "\n".join("> " + html.escape(line).replace("@", "@\u200b")
                               for line in summary.strip().splitlines())
    suite_description = (f"Upgrade: `{metadata['from_branch']}` → `{metadata['to_branch']}`"
                         if metadata["suite"] == "upgrade" else f"Nightly E2E: `{metadata['to_branch']}`")
    test_command = "make test-e2e-upgrade" if metadata["suite"] == "upgrade" else "make test-e2e"
    body = (
        "## Description\n\n"
        "Automated fix candidate for a nightly operator failure, produced only after reproducing the baseline failure and validating the candidate patch.\n\n"
        f"Agent diagnosis (verify during review):\n\n{quoted_summary}\n\n"
        "## Which issue(s) does this PR fix or relate to\n\n"
        f"https://redhat.atlassian.net/browse/{jira_key}\n\n"
        "## PR acceptance criteria\n\n"
        "- [x] Tests\n"
        "- [ ] Documentation\n\n"
        "## How to test changes / Special notes to the reviewer\n\n"
        f"- Failed run: {run_url} (attempt {metadata['attempt']}, job {metadata['job_id']})\n"
        f"- {suite_description}\n"
        f"- Jira handling: `{jira_status}`\n"
        f"- Classification: `{metadata['classification']}`\n"
        f"- Source / target commits: `{metadata['source_sha']}` / `{metadata['target_sha']}`\n"
        f"- Validation: {validation_url} — baseline failed and candidate passed `{test_command}`.\n\n"
        "Source and target revisions were resolved after the failed run; image tags may have moved.\n\n"
        "## Container Images\n\n"
        "Container images are built and pushed to Quay automatically when relevant files change.\n"
        "Image links will be posted in a PR comment once the push completes.\n"
    )
    if result.get("related_jira"):
        body += "\nAdditional related public Jira candidates from diagnosis (verify relevance):\n"
        body += "".join(f"- https://redhat.atlassian.net/browse/{key}\n" for key in result["related_jira"])
    body_file = artifact / "pr-body.md"
    body_file.write_text(body, encoding="utf-8")
    url = run("gh", "pr", "create", "--repo", metadata["repository"], "--head", branch,
              "--base", metadata["to_branch"], "--draft", "--title",
              "fix: address nightly operator failure", "--body-file", str(body_file))
    print(f"Opened draft PR: {url}")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"Draft PR not published: {exc}", file=sys.stderr)
        sys.exit(1)
