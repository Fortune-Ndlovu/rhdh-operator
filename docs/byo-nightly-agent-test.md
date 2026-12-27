# BYO-agent real test environment (RHIDP-18838)

This runbook sets up a **real** test harness around the nightly-failure pilot
without requiring Fullsend credentials. Your own agent produces
`candidate.patch` and `agent-result.json`; the same repository guardrails,
validation script, Jira ensure logic, and PR-body rules are then applied.

## What I created

I added three helper scripts:

- `scripts/byo-nightly-setup.sh`
- `scripts/byo-nightly-verify.sh`
- `scripts/byo-nightly-validate.sh`

They use the existing pilot scripts under `.fullsend/rhdh/scripts/`.

## How I created the environment

From repository root (auto-pick latest failed nightly with an eligible E2E
candidate):

```bash
scripts/byo-nightly-setup.sh --repo rhdh-parasol/rhdh-operator --default-branch main
```

To force a specific run instead:

```bash
scripts/byo-nightly-setup.sh \
  --repo rhdh-parasol/rhdh-operator \
  --run-id 37719916746 \
  --default-branch main
```

This creates a workspace at:

`/tmp/opencode/rhdh-operator-byo-nightly-37719916746`

and prepares:

- `input/discovery.out` and `input/discovery-summary.md`
- `candidate-contexts/job-113124974273.json`
- `logs/job-113124974273.log` (real failed job log)
- `agent-output/job-113124974273/agent-result.template.json`
- `input/jira.env.template`
- `NEXT_STEPS.md`

The selected candidate for this run is:

- `run_id`: `37719916746`
- `job_id`: `113124974273`
- `suite`: `nightly_e2e`
- `from_branch`: `main`
- `to_branch`: `main`

## Use your Jira credentials

Use the same token as your Atlassian MCP token:

```bash
export FULLSEND_JIRA_EMAIL="<your-email>"
export FULLSEND_JIRA_TOKEN="<same-token-you-use-in-atlassian-mcp>"
```

Do not commit these values.

## Real test flow

1. Have your own agent read:
   - `candidate-contexts/job-113124974273.json`
   - `logs/job-113124974273.log`

2. Agent writes:
   - `agent-output/job-113124974273/candidate.patch`
   - `agent-output/job-113124974273/agent-result.json`

3. Run guardrail + Jira ensure checks:

```bash
scripts/byo-nightly-verify.sh \
  --workspace /tmp/opencode/rhdh-operator-byo-nightly-37719916746 \
  --job-id 113124974273
```

4. Run full Kind-based validation (real build + real e2e run):

```bash
scripts/byo-nightly-validate.sh \
  --workspace /tmp/opencode/rhdh-operator-byo-nightly-37719916746 \
  --job-id 113124974273
```

If step 4 succeeds, you have a real end-to-end BYO-agent validation of the
same path the workflow uses before draft-PR publication.
