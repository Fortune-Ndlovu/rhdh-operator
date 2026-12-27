# BYO-agent real test runbook (RHIDP-18838)

This is the exact copy/paste flow to run a real BYO-agent test.

## 1) Prepare workspace from latest failed nightly

```bash
cd /home/fndlovu/Documents/RHIDP-18838-pilot-maintainer-triggered-fullsend-fixes-for-nightly-operator-upgrade-failures/parasol-operator/rhdh-operator

WORKSPACE=/tmp/opencode/rhdh-operator-byo-nightly-latest
.fullsend/rhdh/scripts/byo-nightly-setup.sh --repo rhdh-parasol/rhdh-operator --default-branch main --workspace "$WORKSPACE"

JOB_ID=$(basename "$(ls "$WORKSPACE"/candidate-contexts/job-*.json | head -n1)" .json | sed 's/^job-//')
echo "WORKSPACE=$WORKSPACE"
echo "JOB_ID=$JOB_ID"
```

If you need a specific run instead of auto-pick:

```bash
.fullsend/rhdh/scripts/byo-nightly-setup.sh --repo rhdh-parasol/rhdh-operator --run-id <RUN_ID> --default-branch main --workspace "$WORKSPACE"
```

## 2) Set Jira credentials (same token as Atlassian MCP)

```bash
export FULLSEND_JIRA_EMAIL="fndlovu@redhat.com"
export FULLSEND_JIRA_TOKEN="<same-token-you-use-in-atlassian-mcp>"
```

## 3) Run your own agent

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

## 4) Run guardrails and Jira ensure

```bash
.fullsend/rhdh/scripts/byo-nightly-verify.sh --workspace "$WORKSPACE" --job-id "$JOB_ID"
```

This checks patch scope, result schema, and Jira dedupe/create behavior.

## 5) Run real Kind validation

```bash
.fullsend/rhdh/scripts/byo-nightly-validate.sh --workspace "$WORKSPACE" --job-id "$JOB_ID"
```

This runs real build + Kind + E2E validation using the same validation script as the pilot path.

## Success criteria

- Step 4 exits 0.
- Step 5 exits 0.
- Validation artifacts are written under:
  - `$WORKSPACE/validated/job-$JOB_ID/`
