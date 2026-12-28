# Fullsend nightly fixes

The pilot handles eligible failed `Nightly checks` and `Nightly checks (Upgrade)`
runs. It publishes a draft fix PR only after reproducing the baseline failure,
validating the candidate, and ensuring public Jira tracking.

## Run the pilot in GitHub Actions

A maintainer dispatches `fullsend-nightly-upgrade.yaml` with `failed_run_id`
set to a completed failed nightly run from this repository. The workflow must
be available on the default branch. Scheduled failures alone do not start it.

Set `FULLSEND_OPERATOR_UPGRADE_ENABLED=true` to enable diagnosis. Both that
variable and `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED=true` must be set for
validation and draft publication. Only default-branch targets can be published;
other targets and non-fixable diagnoses require human triage.

Before diagnosis, the workflow checks that the selected job's final Ginkgo
failure summary and result agree on exactly one failed spec. Multiple failures,
missing summaries, or conflicting counts require human triage before the agent,
builds, or clusters run. The validation script repeats this check before building.
This deliberately limits regular nightly support; it does not focus or skip tests
to turn a multi-failure run into a fix candidate.

Fullsend's trusted post-script records the validated iteration in
`output/<run>/validated-output.json`. Extraction requires that record, even if
only one iteration exists; it never guesses from the latest directory. It checks
every diagnosis against the schema and runner's Jira evidence, including human
handoffs. Preserve the record with the run outputs when rehearsing extraction.

Publication serializes Jira handling across source runs. It checks public
visibility before pushing and records the Jira key in the candidate commit.
A retry can resume an identical remote branch without force-pushing. A changed
base, changed patch, or missing association requires human review.

## Test locally

For local agent rehearsals, use the separately installed `fullsend-rehearse`
skill from the RHDH skills collection. Rehearsal results do not replace the
production workflow's validation and publication gates.

A native pilot must still show a genuine baseline failure and a passing candidate
with the same full E2E suite. Local fixture tests do not establish Fullsend
runtime, Jira, or draft-publication readiness.

Run the pilot's regression tests with:

```bash
python3 -m unittest discover -s .fullsend/rhdh/scripts -p 'test_fullsend_upgrade_*.py' -v
```
