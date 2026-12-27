#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Verify BYO-agent outputs against the same guardrails used by the worker.

Usage:
  .fullsend/rhdh/scripts/byo-nightly-verify.sh --workspace DIR --job-id ID
EOF
}

WORKSPACE=""
JOB_ID=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace)
      WORKSPACE="$2"; shift 2 ;;
    --job-id)
      JOB_ID="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1 ;;
  esac
done

if [[ -z "$WORKSPACE" || -z "$JOB_ID" ]]; then
  usage
  exit 1
fi

REPO_ROOT="$(git rev-parse --show-toplevel)"
CONTEXT="$WORKSPACE/candidate-contexts/job-$JOB_ID.json"
PATCH="$WORKSPACE/agent-output/job-$JOB_ID/candidate.patch"
RESULT="$WORKSPACE/agent-output/job-$JOB_ID/agent-result.json"
JIRA_EVIDENCE="$WORKSPACE/input/upgrade-jira-evidence.json"

[[ -f "$CONTEXT" ]] || { echo "Missing context: $CONTEXT" >&2; exit 1; }
[[ -f "$PATCH" ]] || { echo "Missing patch: $PATCH" >&2; exit 1; }
[[ -f "$RESULT" ]] || { echo "Missing result: $RESULT" >&2; exit 1; }
[[ -f "$JIRA_EVIDENCE" ]] || { echo "Missing Jira evidence: $JIRA_EVIDENCE" >&2; exit 1; }

echo "Checking patch scope and applyability"
python3 "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_candidate.py" check --repo "$REPO_ROOT" --patch "$PATCH"

echo "Checking diagnosis result schema and Jira key safety"
python3 - "$REPO_ROOT" "$RESULT" "$JIRA_EVIDENCE" <<'PY'
import importlib.util
import json
import pathlib
import sys

repo = pathlib.Path(sys.argv[1])
result_path = pathlib.Path(sys.argv[2])
jira_path = pathlib.Path(sys.argv[3])

candidate_spec = importlib.util.spec_from_file_location(
    "candidate", repo / ".fullsend/rhdh/scripts/fullsend_upgrade_candidate.py"
)
candidate = importlib.util.module_from_spec(candidate_spec)
candidate_spec.loader.exec_module(candidate)

result = json.loads(result_path.read_text(encoding="utf-8"))
jira = json.loads(jira_path.read_text(encoding="utf-8"))
candidate.check_result(result, jira)
print("Result checks passed")
PY

echo "Preparing Jira ensure context"
python3 - "$CONTEXT" "$RESULT" "$WORKSPACE/input/jira-context-job-$JOB_ID.json" <<'PY'
import json
import pathlib
import sys

ctx = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
res = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))

out = {
    "repository": ctx["repository"],
    "suite": ctx["suite"],
    "from_branch": ctx["from_branch"],
    "to_branch": ctx["to_branch"],
    "failure_signature": res["failure_signature"],
    "run_url": ctx["run_url"],
    "job_url": ctx["job_url"],
}

pathlib.Path(sys.argv[3]).write_text(json.dumps(out, indent=2), encoding="utf-8")
PY

if [[ -n "${FULLSEND_JIRA_TOKEN:-}" && -n "${FULLSEND_JIRA_EMAIL:-}" ]]; then
  echo "Ensuring Jira issue (reuse existing or create RHDHBUGS)"
  python3 "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_jira.py" ensure \
    "$WORKSPACE/input/jira-ensure-job-$JOB_ID.json" \
    --context "$WORKSPACE/input/jira-context-job-$JOB_ID.json"
  echo "Wrote: $WORKSPACE/input/jira-ensure-job-$JOB_ID.json"
else
  echo "Skipping Jira ensure: FULLSEND_JIRA_TOKEN and FULLSEND_JIRA_EMAIL are not both set"
fi

echo "Verify stage complete"
