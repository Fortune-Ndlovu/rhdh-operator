#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Run real Kind-based validation for a BYO-agent candidate.

Usage:
  .fullsend/rhdh/scripts/byo-nightly-validate.sh --workspace DIR --job-id ID

Notes:
  - This runs build + Kind + E2E and can take significant time.
  - Requires docker/podman, kind, kubectl, yq, skopeo, go, python3.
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
LOG="$WORKSPACE/logs/job-$JOB_ID.log"

[[ -f "$CONTEXT" ]] || { echo "Missing context: $CONTEXT" >&2; exit 1; }
[[ -f "$PATCH" ]] || { echo "Missing patch: $PATCH" >&2; exit 1; }
[[ -f "$RESULT" ]] || { echo "Missing result: $RESULT" >&2; exit 1; }
[[ -f "$LOG" ]] || { echo "Missing log: $LOG" >&2; exit 1; }

TARGET_SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["target_sha"])' "$CONTEXT")"
SOURCE_SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["source_sha"])' "$CONTEXT")"
RUN_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$CONTEXT")"
ATTEMPT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["attempt"])' "$CONTEXT")"
FROM_BRANCH="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["from_branch"])' "$CONTEXT")"
TO_BRANCH="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["to_branch"])' "$CONTEXT")"
SUITE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["suite"])' "$CONTEXT")"
REPOSITORY="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["repository"])' "$CONTEXT")"

REPOS_DIR="$WORKSPACE/repos"
BASELINE_DIR="$REPOS_DIR/baseline-$JOB_ID"
CANDIDATE_DIR="$REPOS_DIR/candidate-$JOB_ID"
VALIDATED_DIR="$WORKSPACE/validated/job-$JOB_ID"

mkdir -p "$REPOS_DIR" "$WORKSPACE/tmp" "$VALIDATED_DIR"

echo "Preparing baseline/candidate checkouts at target SHA $TARGET_SHA"
git -C "$REPO_ROOT" fetch --quiet --all --tags
if [[ ! -d "$BASELINE_DIR" ]]; then
  git -C "$REPO_ROOT" worktree add --detach "$BASELINE_DIR" "$TARGET_SHA"
fi
if [[ ! -d "$CANDIDATE_DIR" ]]; then
  git -C "$REPO_ROOT" worktree add --detach "$CANDIDATE_DIR" "$TARGET_SHA"
fi

echo "Running full validation script"
GITHUB_ACTIONS=true \
GITHUB_RUN_ID="$((900000000 + JOB_ID))" \
GITHUB_REPOSITORY="$REPOSITORY" \
RUNNER_TEMP="$WORKSPACE/tmp" \
CONTROL_DIR="$REPO_ROOT" \
BASELINE_DIR="$BASELINE_DIR" \
CANDIDATE_DIR="$CANDIDATE_DIR" \
CANDIDATE_PATCH="$PATCH" \
RESULT_FILE="$RESULT" \
ORIGINAL_LOG="$LOG" \
VALIDATED_DIR="$VALIDATED_DIR" \
UPGRADE_RUN_ID="$RUN_ID" \
UPGRADE_RUN_ATTEMPT="$ATTEMPT" \
UPGRADE_JOB_ID="$JOB_ID" \
UPGRADE_FROM_BRANCH="$FROM_BRANCH" \
UPGRADE_TO_BRANCH="$TO_BRANCH" \
SOURCE_SHA="$SOURCE_SHA" \
FAILURE_SUITE="$SUITE" \
bash "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_validate.sh"

echo "Validation complete. Outputs in: $VALIDATED_DIR"
