#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Verify BYO-agent outputs against the same guardrails used by the worker.

Usage:
  .fullsend/rhdh/scripts/byo-nightly-verify.sh --workspace DIR --job-id ID [--skip-jira]

--skip-jira checks the patch/result offline and does not claim Jira success.
EOF
}

WORKSPACE=""
JOB_ID=""
SKIP_JIRA=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace)
      WORKSPACE="${2:?Missing --workspace value}"; shift 2 ;;
    --job-id)
      JOB_ID="${2:?Missing --job-id value}"; shift 2 ;;
    --skip-jira)
      SKIP_JIRA=true; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1 ;;
  esac
done

if [[ -z "$WORKSPACE" || -z "$JOB_ID" ]]; then
  echo 'Set --workspace and --job-id again when resuming in a new terminal.' >&2
  usage
  exit 1
fi
[[ "$JOB_ID" =~ ^[1-9][0-9]*$ ]] || { echo 'Invalid job ID' >&2; exit 1; }
WORKSPACE="$(realpath "$WORKSPACE")"

REPO_ROOT="$(git rev-parse --show-toplevel)"
CONTEXT="$WORKSPACE/candidate-contexts/job-$JOB_ID.json"
PATCH="$WORKSPACE/agent-output/job-$JOB_ID/candidate.patch"
RESULT="$WORKSPACE/agent-output/job-$JOB_ID/agent-result.json"
JIRA_EVIDENCE="$WORKSPACE/input/upgrade-jira-evidence.json"

[[ -f "$CONTEXT" ]] || { echo "Missing context: $CONTEXT" >&2; exit 1; }
[[ -f "$PATCH" ]] || { echo "Missing patch: $PATCH" >&2; exit 1; }
[[ -f "$RESULT" ]] || { echo "Missing result: $RESULT" >&2; exit 1; }
[[ -f "$JIRA_EVIDENCE" ]] || { echo "Missing Jira evidence: $JIRA_EVIDENCE" >&2; exit 1; }

TARGET_SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["target_sha"])' "$CONTEXT")"
[[ "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid target SHA' >&2; exit 1; }
if ! git -C "$REPO_ROOT" cat-file -e "${TARGET_SHA}^{commit}" 2>/dev/null; then
  repository="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["repository"])' "$CONTEXT")"
  [[ "$repository" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || exit 1
  git -C "$REPO_ROOT" fetch --quiet "https://github.com/${repository}.git" "$TARGET_SHA"
fi
VERIFY_REPO="$(mktemp -d)"
cleanup() {
  git -C "$REPO_ROOT" worktree remove "$VERIFY_REPO" 2>/dev/null || rmdir "$VERIFY_REPO" 2>/dev/null || true
}
trap cleanup EXIT
git -C "$REPO_ROOT" -c core.hooksPath=/dev/null worktree add --detach "$VERIFY_REPO" "$TARGET_SHA"
echo "Checking patch scope and applicability at $TARGET_SHA"
python3 "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_candidate.py" check --repo "$VERIFY_REPO" --patch "$PATCH"

echo "Checking diagnosis result schema and Jira key safety"
python3 - "$REPO_ROOT" "$RESULT" "$JIRA_EVIDENCE" <<'PY'
import importlib.util
import json
import pathlib
import sys

repo = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(repo / ".fullsend/rhdh/scripts"))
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
if result["classification"] != "operator_regression":
    raise ValueError("diagnosis is not eligible for an automatic fix")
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

if [[ "$SKIP_JIRA" == true ]]; then
  echo 'Offline verification complete; Jira was not checked.'
  exit 0
fi
if [[ -n "${FULLSEND_JIRA_TOKEN:-}" ]]; then
  echo "Ensuring Jira issue (reuse existing or create RHDHBUGS)"
  lock_dir="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir)"
  flock "$lock_dir/fullsend-jira.lock" python3 "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_jira.py" ensure \
    "$WORKSPACE/input/jira-ensure-job-$JOB_ID.json" \
    --context "$WORKSPACE/input/jira-context-job-$JOB_ID.json"
  echo "Wrote: $WORKSPACE/input/jira-ensure-job-$JOB_ID.json"
else
  echo 'Jira was not ensured: supply FULLSEND_JIRA_TOKEN for this command, or use --skip-jira for an offline check.' >&2
  exit 1
fi

echo "Verify stage complete"
