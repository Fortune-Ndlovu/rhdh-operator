# BYO nightly agent test

Test a candidate fix against a real failed nightly run without Fullsend credentials. The helpers check the agent's patch, reproduce the failure in Kind, and run the same test against the candidate. This local flow does not push a branch or open a PR.

Setup and offline verification need no Jira credentials. The optional Jira step can create an issue, so run it only after reviewing the diagnosis and validation results.

## 1) Prepare workspace from latest failed nightly

```bash
WORKSPACE=$(mktemp -d /tmp/opencode/rhdh-operator-byo-nightly.XXXXXX)
.fullsend/rhdh/scripts/byo-nightly-setup.sh --repo rhdh-parasol/rhdh-operator --default-branch main --workspace "$WORKSPACE"
source "$WORKSPACE/resume.env"
printf 'WORKSPACE=%s\nJOB_ID=%s\n' "$WORKSPACE" "${JOB_ID:-choose a job from candidate-contexts}"
```

For a specific run, use a fresh workspace and add `--run-id <RUN_ID>` to setup. Setup refuses to overwrite a nonempty workspace.

### Resume after opening a new terminal

Shell history does not restore variables. Use the absolute path printed by setup:

```bash
source /absolute/path/to/your/workspace/resume.env
```

For a workspace created before `resume.env` existed, set `WORKSPACE` and `JOB_ID` again. Replace the example job number with the number in `candidate-contexts/job-<number>.json`:

```bash
WORKSPACE=/tmp/opencode/rhdh-operator-byo-nightly-latest
JOB_ID=12345
```

Do not rerun setup to resume. If several jobs appear in `candidate-contexts/`, choose one explicitly and set its numeric `JOB_ID`. Do not copy the terminal's `$` prompt into a command.

## 2) Run your own agent without Jira credentials

Before launching your agent, remove exported Jira credentials from its shell:

```bash
unset FULLSEND_JIRA_TOKEN FULLSEND_JIRA_EMAIL FULLSEND_JIRA_CLIENT_ID FULLSEND_JIRA_CLIENT_SECRET
: "${WORKSPACE:?Restore WORKSPACE first}" "${JOB_ID:?Select JOB_ID first}"
```

Agent reads:

- `$WORKSPACE/candidate-contexts/job-$JOB_ID.json`
- `$WORKSPACE/logs/job-$JOB_ID.log`

Agent must write:

- `$WORKSPACE/agent-output/job-$JOB_ID/candidate.patch`
- `$WORKSPACE/agent-output/job-$JOB_ID/agent-result.json`

Expected `agent-result.json` fields:

- `classification`
- `summary`
- `evidence`
- `jira_status`
- `related_jira`
- `failure_signature`

Use a literal error from the failed spec for `failure_signature`, not a suite heading such as `[FAIL] Operator upgrade with existing instances`. Read `jira_status` from `$WORKSPACE/input/upgrade-jira-evidence.json`. Only anonymously visible candidates from that file may appear in `related_jira`.

## 3) Check the patch and result offline

```bash
: "${WORKSPACE:?Restore WORKSPACE first}" "${JOB_ID:?Select JOB_ID first}"
.fullsend/rhdh/scripts/byo-nightly-verify.sh --workspace "$WORKSPACE" --job-id "$JOB_ID" --skip-jira
```

This checks scope, the result schema, and patch applicability at the recorded target SHA. `--skip-jira` makes no Jira request and does not claim Jira success.

## 4) Run real Kind validation

```bash
: "${WORKSPACE:?Restore WORKSPACE first}" "${JOB_ID:?Select JOB_ID first}"
.fullsend/rhdh/scripts/byo-nightly-validate.sh --workspace "$WORKSPACE" --job-id "$JOB_ID"
```

This runs the pilot's build, Kind, and E2E validation. It checks the actual Ginkgo failure message and requires the reproduced spec to pass on its first candidate attempt. It removes inherited Jira/GitHub credentials from validation processes. Redacted logs and report paths are printed even when validation fails.

## 5) Check or create Jira tracking, if approved

This step can create an `RHDHBUGS` issue. It stops on ambiguous matches, unavailable Jira, or a restricted issue that cannot be linked publicly. Keep these credentials out of the agent's environment and shell history:

```bash
read -rp 'Jira email (empty for Bearer auth): ' jira_email
read -rsp 'Jira API token: ' jira_token
printf '\n'
FULLSEND_JIRA_EMAIL="$jira_email" FULLSEND_JIRA_TOKEN="$jira_token" \
  .fullsend/rhdh/scripts/byo-nightly-verify.sh --workspace "$WORKSPACE" --job-id "$JOB_ID"
unset jira_email jira_token
```

Jira failures return a nonzero exit status. Fullsend-created issues carry an exact fingerprint label and the full repository/workflow/job/step/branch/error context. Ambiguous older issues need a maintainer to confirm or add that context before reuse.

## Run the pilot in GitHub Actions

The workflow is maintainer-dispatched only. A maintainer selects a completed failed run with the `failed_run_id` input of `fullsend-nightly-upgrade.yaml`. Both `FULLSEND_OPERATOR_UPGRADE_ENABLED` and `FULLSEND_OPERATOR_UPGRADE_FIX_ENABLED` must be `true` for validation and draft publication. Scheduled failures alone do not start the fix flow.

Publication serializes Jira handling across source runs. It checks public visibility before pushing, and records the Jira key in the candidate commit. A retry can resume an identical remote branch without force-pushing. A changed base, changed patch, or missing association requires human review.

## Success criteria

- Steps 3 and 4 exit 0.
- If Jira tracking is tested, step 5 exits 0 and its result reports `existing` or `created`.
- Validation artifacts are written under:
  - `$WORKSPACE/validated/job-$JOB_ID/`
