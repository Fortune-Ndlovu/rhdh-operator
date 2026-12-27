# Fullsend nightly operator fix pilot

This pilot is intended to turn an operator regression in a failed nightly E2E
test into a **draft** PR, after reproducing the failure and testing the proposed fix.
The new fix path has not yet been exercised end to end. Do not enable automatic
fixes until a maintainer has reviewed the runner isolation and tested the full
flow in a disposable repository.

## How it works

`.github/workflows/fullsend-nightly-upgrade.yaml` inspects failed `Nightly checks
(Upgrade)` and `Nightly checks` runs when `FULLSEND_OPERATOR_UPGRADE_ENABLED=true`.
It currently selects only failures in the E2E test step of either workflow,
and keeps the run, attempt, job, suite and branch or branch pair. Failed setup
steps, lint, unit and integration tests, and missing evidence are recorded in the workflow
summary; they do not automatically notify or assign anyone. Each selected
job gets a separate worker in `.github/workflows/fullsend-upgrade-worker.yaml`.
For a controlled test, a maintainer can also manually dispatch this workflow
with `failed_run_id`, such as Parasol run `37719916746`. The workflow fetches
and checks the run and its jobs from GitHub; a supplied run must be a completed,
failed nightly from the same repository's default branch. Manual replay uses
the same opt-in, classification, reproduction and draft-publication rules as
automatic discovery. This is not a guarantee that an old failure will still
reproduce or result in a PR.

Fullsend diagnoses the log and may propose a patch. The runner accepts only
changes to existing non-test Go files in `internal/controller/` or `pkg/`.
Image, infrastructure, test-only, ambiguous, and out-of-scope failures need a
human. An agent classification alone is not evidence of a valid fix.

With the separate `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED=true` opt-in, and only
for a target equal to the repository's default branch, a read-only validation
job builds baseline and candidate images. It creates a fresh Kind cluster for
each and runs the unchanged baseline E2E suite against each image: `make
test-e2e-upgrade` for upgrade failures, or `make test-e2e` for regular nightly
E2E failures. The
baseline must fail with a literal signature found in the original log; the
candidate must pass with at least one test executed. The source manifest is
resolved to a commit, and its operator image is pinned to a digest for both
runs for the upgrade suite. Missing evidence, an unreproduced failure, or a failed test stops the
path without a PR. The source and target commits are resolved after the original
nightly, so neither those commits nor the source image digest prove what the
original nightly used. Human review must check that limitation.

The publisher runs in a separate job with write permissions. It checks the
validated patch and diagnosis hashes against the diagnosis job; the diagnosis
job also rejects output altered by Fullsend's secret scanner. Secret scanning is
not a guarantee that a patch contains no sensitive information. The publisher refuses an
advanced target branch or an existing candidate branch, and creates a draft PR.
It never merges. If the target advances immediately after the push, the branch
is left for a maintainer and no PR is opened. The repository must permit Actions
to create pull requests. This path has not been tested with a real token.

## Jira and privacy

The optional `FULLSEND_JIRA_TOKEN` and `FULLSEND_JIRA_EMAIL` are used only on
the runner. The diagnosis agent gets only coarse search status plus anonymous
candidate keys and titles; it never receives Jira credentials or authenticated
issue payloads. It can suggest up to three possible related issues, and the
runner rejects any key that was not present in the anonymous result.

Before publishing a draft PR, the trusted runner computes a deterministic
failure fingerprint from repository, suite, branch pair, and failure signature.
It first searches for an open Jira issue carrying that fingerprint. If found,
the PR links that issue. If not found, it creates a new `RHDHBUGS` bug and then
links it. If Jira cannot be searched or the bug cannot be created, publishing
stops and the workflow hands off to a human.

## Limits and stop controls

- Release-branch fixes are handed off: no approval rule has been agreed for
  them. The default-branch-only check is also enforced by the publisher.
- The normal nightly's lint, unit-test and integration-test failures are not
  yet eligible for automatic fixes. Supporting them requires reproducing and
  validating the specific failed check, not substituting an unrelated E2E test.
- The candidate is untrusted code. The validation job has only read access and
  no Jira or publishing credentials, but it runs on a GitHub-hosted runner with
  Kind and Docker. Runner and cluster isolation must be reviewed before the fix
  opt-in is enabled; hash checks alone do not prove isolation.
- The Fullsend agent, Jira credentials, Kind execution, and GitHub draft-PR
  creation have not been tested live. The signature match is a conservative
  heuristic, not proof that two failures have the same root cause.
- The nightly and this worker both require the named branches in the repository
  running the workflow. At the time of this change, `rhdh-parasol/rhdh-operator`
  has no `release-*` branches, so its nightly matrix cannot exercise these paths
  until those branches are supplied or the pilot design is changed. Release
  branches are **not** needed for a controlled `main` → `main` smoke test. The
  nightly workflow provides a manual `main_only` input for that test; scheduled
  runs still use the release matrix. A successful run will not start the agent,
  and the smoke test does not prove a release-to-release upgrade works. The
  workflow and agent must be available in the repository before this can be
  tested there.
- When the agent cannot make a fix, the workflow records the outcome in Actions;
  it does not notify or assign a maintainer.
- Remove or set `FULLSEND_OPERATOR_UPGRADE_ENABLED=false` to stop new discovery;
  cancel an active Actions run to stop work already started. The separate
  `/fs-fix-stop` PR command does not cancel this workflow. Remove or set
  `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED=false` to disable new fix validation.
- The fixed branch name deduplicates retries of the same job attempt; it does
  not deduplicate related failures across different nightly runs.
- `.fullsend/config.yaml` is managed by `fullsend repos`. Add the custom agent
  to the fleet manifest as well or regeneration may remove it.

## Local checks

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s .fullsend/rhdh/scripts -p 'test_fullsend_upgrade_*.py' -v
actionlint .github/workflows/fullsend-nightly-upgrade.yaml .github/workflows/fullsend-upgrade-worker.yaml
shellcheck .fullsend/rhdh/scripts/fullsend_upgrade_validate.sh
fullsend lint operator-upgrade-diagnose --strict --fullsend-dir .fullsend
```

The validation flow unit tests use fake tools. They do not run Kind, build an
image, contact Jira, or create a PR.
