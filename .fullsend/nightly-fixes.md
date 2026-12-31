# Fullsend nightly fixes

Fullsend investigates failed E2E tests from this repository's `Nightly checks`
and `Nightly checks (Upgrade)` workflows. It opens a draft PR against the default
branch only if the fix passes unit tests, the unchanged operator reproduces
the failure and the fix passes the full E2E suite. A maintainer reviews and merges the PR.

If a proposed fix fails a Go test or an E2E spec, Fullsend gets one more
attempt on the same revisions. It receives the previous patch and failed
test names or locations. The replacement must pass all checks from scratch.
Setup failures and failures to reproduce the original bug stop the run.

## Enable after merge

1. Allow GitHub Actions to create pull requests and enable both nightly workflows.
2. In Settings → Secrets and variables → Actions, confirm that the secrets
   `FULLSEND_GCP_WIF_PROVIDER` and `FULLSEND_GCP_PROJECT_ID` are available.
3. Under Variables, set `FULLSEND_OPERATOR_UPGRADE_ENABLED` and
   `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED` to `true`.

## Test the pilot

1. Run **Nightly checks** on `main`. If one E2E test fails, check that
   **Fullsend nightly upgrade fixes** starts automatically. For a fixable
   operator bug, verify the draft PR links to the failed job and validation run.
2. To replay a failure, open **Fullsend nightly upgrade fixes → Run workflow**
   on `main`. Enter the failed nightly run ID as `failed_run_id`. Use a run
   with multiple E2E failures to verify that Fullsend stops before diagnosis.

For a controlled failure, use an isolated repository with Fullsend configured.
The nightly deploys the image in `dist/rhdh/install.yaml`. Build and publish
an image from the matching test source and update the installer there.
The upgrade to `main` also needs a working `release-2.1` branch and image.

## When to investigate manually

Multiple failures, setup failures and incomplete Ginkgo reports need human
review. Only a single failure inside an `[It]` test reaches diagnosis.
Release targets, an unconfirmed regression or a failed validation stop automatic
publication. If the base branch moves or a proposed branch already exists,
check the run summary and branch before retrying.

## Run local tests

```bash
python3 -m unittest discover -s .fullsend/rhdh/tests -v
```

These tests use fixtures. A live nightly is needed to verify the full workflow.
