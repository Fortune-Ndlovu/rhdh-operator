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

## Verify the pilot in Parasol

1. Enable diagnosis first and leave `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED`
   unset or false. Confirm Actions and both nightly workflows are enabled.
2. Dispatch **Fullsend nightly upgrade fixes** on the default branch with
   `failed_run_id=37719916746` while its job log is available. The five failed
   specs should produce a human handoff before diagnosis. If the log has expired,
   use a recent same-repository nightly with multiple failed E2E specs.
3. For a full run, use a real single-spec operator regression or an isolated
   pilot repository with its own configured Actions and Fullsend access. The
   regular nightly deploys the image in `dist/rhdh/install.yaml`. For a fixture,
   build and publish a test image from the matching regression source and
   reference it in the isolated repository's default-branch installer. Avoid
   introducing a regression on shared main. For the upgrade path to main,
   ensure the pilot also has `release-2.1` with a usable installer and image.
4. Dispatch the nightly on the default branch. Confirm automatic diagnosis
   selects the failed E2E job. Enable the fix variable and replay that run ID
   once. Check that the baseline matches the final failed spec's full Ginkgo
   hierarchy and error, the same suite passes with the fix, and a draft PR
   links to both jobs. A missing or ambiguous match must stop publication.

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
