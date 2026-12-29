# Fullsend nightly fixes

The pilot handles eligible failed `Nightly checks` and `Nightly checks (Upgrade)`
runs. It publishes a draft fix PR only after reproducing the baseline failure,
validating the candidate, and scanning the proposed output for secrets.

## Run the pilot in GitHub Actions

`fullsend-nightly-upgrade.yaml` listens for completed `Nightly checks` and
`Nightly checks (Upgrade)` runs in the same repository. Successful or cancelled
runs do not start diagnosis. A failed run automatically proceeds through job
selection, diagnosis, validation, and draft publication when eligible; no
per-run maintainer approval is required. A human reviews and merges the PR.

The workflow must be available on the default branch. For troubleshooting,
it can also be dispatched manually with `failed_run_id` set to a completed
failed nightly run from this repository. Parasol does not receive upstream's
completion events; each repository listens to its own nightlies.

Set `FULLSEND_OPERATOR_UPGRADE_ENABLED=true` to enable diagnosis. Both that
variable and `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED=true` must be set for
validation and draft publication. Only default-branch targets can be published;
other targets and non-fixable diagnoses require human triage.

Jira integration is deferred until an approved automation account is available.
The pilot does not search, create, or link Jira issues and needs no Jira secrets.
Generated PRs link directly to the failed nightly job and the validation run.

Before diagnosis, the workflow checks that the selected job's final Ginkgo
failure summary and result agree on exactly one failed spec. Multiple failures,
missing summaries, or conflicting counts require human triage before the agent,
builds, or clusters run. The validation script repeats this check before building.
This deliberately limits regular nightly support; it does not focus or skip tests
to turn a multi-failure run into a fix candidate.

## What remains local

GitHub's `github-script` action selects failed jobs through its paginated Actions
client. Fullsend uses its pinned shared JSON Schema validator for all diagnoses,
including human handoffs. Each job gets one agent attempt: malformed output stops
the run rather than starting another attempt. The workflow accepts only that
single output directory, so no iteration recorder or custom extractor is needed.

Only two operator-specific scripts remain in `rhdh/scripts/`: the patch/Ginkgo
evidence checks and the baseline/candidate Kind test runner. The workflow uses
standard `git` and `gh pr create --draft` commands to publish. There is no local
discovery or publication helper, custom result validator, or lifecycle framework.

Job dependencies, same-run artifacts, and hashes bind the validated patch and
diagnosis to publication; there is no second validation-metadata format. Only the
scanned patch and diagnosis are transferred. Raw validation logs stay on the
disposable runner and are not uploaded; the custom log redactor has been removed.

Publication serializes remote branch and PR updates across source runs. Existing
branches or PRs stop publication without changes, including after a partially
completed push. A maintainer must handle those retries. A moved base also stops
publication; the workflow never force-pushes or automatically rebases a tested patch.

## Test locally

For local agent rehearsals, use the separately installed `fullsend-rehearse`
skill from the RHDH skills collection. Rehearsal results do not replace the
production workflow's validation and publication gates.

A native pilot must still show a genuine baseline failure and a passing candidate
with the same full E2E suite. Local fixture tests do not establish Fullsend
runtime or draft-publication readiness.

Run the pilot's regression tests with:

```bash
python3 -m unittest discover -s .fullsend/rhdh/tests -v
```
