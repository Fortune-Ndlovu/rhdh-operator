# Fullsend nightly fixes

The pilot diagnoses failed `Nightly checks` and `Nightly checks (Upgrade)` runs.
It publishes a draft fix PR only after reproducing the baseline failure,
validating the candidate, and ensuring public Jira tracking.

## Run the pilot in GitHub Actions

A maintainer dispatches `fullsend-nightly-upgrade.yaml` with `failed_run_id`
set to a completed failed nightly run from this repository. The workflow must
be available on the default branch. Scheduled failures alone do not start it.

Set `FULLSEND_OPERATOR_UPGRADE_ENABLED=true` to enable diagnosis. Both that
variable and `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED=true` must be set for
validation and draft publication. Only default-branch targets can be published;
other targets and non-fixable diagnoses require human triage.

Publication serializes Jira handling across source runs. It checks public
visibility before pushing and records the Jira key in the candidate commit.
A retry can resume an identical remote branch without force-pushing. A changed
base, changed patch, or missing association requires human review.

## Test locally

For local agent rehearsals, use the separately installed `fullsend-rehearse`
skill from the RHDH skills collection. Rehearsal results do not replace the
production workflow's validation and publication gates.

Run the pilot's regression tests with:

```bash
python3 -m unittest discover -s .fullsend/rhdh/scripts -p 'test_fullsend_upgrade_*.py' -v
```
