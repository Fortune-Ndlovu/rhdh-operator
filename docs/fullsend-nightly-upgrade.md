# Fullsend nightly upgrade diagnosis pilot

This is the **read-only first stage** of RHIDP-18838, not a complete automatic
fix pilot. It discovers failed nightly upgrade test jobs and runs a Fullsend
diagnosis. It does not reproduce the failure, modify code, create a fix branch,
or open a PR. Do not enable it as a replacement for human triage.

## How it runs

`.github/workflows/fullsend-nightly-upgrade.yaml` listens for completion of
`Nightly checks (Upgrade)` and, when the repository variable
`FULLSEND_OPERATOR_UPGRADE_ENABLED` is `true`, inspects failed runs from this
repository's default branch. It reads all job pages for the actual run attempt.
It dispatches one diagnostic agent per failed upgrade-test step, retaining the
run ID, attempt, job ID, and exact branch pair. Failed setup steps are reported
in the discovery job summary instead. Successful jobs, including green jobs
that skipped because images were unavailable, do not start an agent.

The Fullsend composite action is invoked directly, rather than through a
GitHub issue: the pinned reusable dispatch workflow requires a work-item URL,
and GitHub issues are disabled in the upstream operator repository. The
diagnostic agent has read-only GitHub network access. The workflow needs the
repository's Fullsend mint, Vertex WIF settings, and triage App access to work;
their availability has not been verified by this change.

The optional `FULLSEND_JIRA_TOKEN` and `FULLSEND_JIRA_EMAIL` credentials are used
by a runner-side Jira search. To avoid leaking private Jira data into public
Actions logs or artifacts, the sandbox receives only a coarse search status,
not issue keys, titles, descriptions, or credentials. The query is deliberately
broad: finding candidates does **not** prove a related issue exists, and a
maintainer must review the matches in Jira. A failed or unavailable search is
reported as unavailable, not as no matches. OAuth client credentials are not
supported by this first stage.

## Stop and limitations

Set `FULLSEND_OPERATOR_UPGRADE_ENABLED` to `false` (or remove it) to stop new
diagnoses. Cancel an active Actions run to stop an in-progress diagnosis.
The existing `/fs-fix-stop` PR command is separate and does not cancel these
diagnostic jobs. No release branch is modified by this stage. Missing target
branches, credentials, retained logs, or Fullsend infrastructure can prevent
diagnosis; inspect the workflow run in those cases.

Before an automated fix is enabled, implement and verify an isolated,
candidate-specific reproduction and `make test-e2e-upgrade` validation path,
a trusted publisher that creates **draft** PRs only after validation, explicit
release-branch approval, reliable Jira matching without exposing restricted
issues, and duplicate/run-cost controls. The stock Fullsend code agent's
post-script creates a regular PR, so it must not be enabled for this pilot
unchanged. Running the existing nightly against its published target image does
not validate an agent's candidate source change.

`.fullsend/config.yaml` is managed by `fullsend repos`. The custom agent
registration must also be added to the fleet manifest; otherwise a future
regeneration may remove it.

## Local checks

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts -p 'test_fullsend_upgrade_*.py' -v
actionlint .github/workflows/fullsend-nightly-upgrade.yaml
```
