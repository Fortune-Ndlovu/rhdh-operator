#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Prepare a real BYO-agent workspace from an actual failed nightly run.

Usage:
  .fullsend/rhdh/scripts/byo-nightly-setup.sh [--repo owner/name] [--run-id ID] [--workspace DIR] [--default-branch BRANCH]

Defaults:
  --repo            rhdh-parasol/rhdh-operator
  --run-id          (auto-picks latest failed nightly with eligible E2E candidate)
  --workspace       /tmp/opencode/rhdh-operator-byo-nightly-<resolved-run-id>
  --default-branch  main
EOF
}

REPO="rhdh-parasol/rhdh-operator"
RUN_ID=""
DEFAULT_BRANCH="main"
WORKSPACE=""
RUN_LIMIT="40"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      REPO="${2:?Missing --repo value}"; shift 2 ;;
    --run-id)
      RUN_ID="${2:?Missing --run-id value}"; shift 2 ;;
    --workspace)
      WORKSPACE="${2:?Missing --workspace value}"; shift 2 ;;
    --default-branch)
      DEFAULT_BRANCH="${2:?Missing --default-branch value}"; shift 2 ;;
    --run-limit)
      RUN_LIMIT="${2:?Missing --run-limit value}"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1 ;;
  esac
done

# Never overwrite prior contexts, agent outputs, or validation evidence.
if [[ -n "$WORKSPACE" && -e "$WORKSPACE" ]] &&
   [[ ! -d "$WORKSPACE" || -n "$(find "$WORKSPACE" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  echo 'Workspace is not empty. Resume it without rerunning setup, or choose a fresh --workspace.' >&2
  exit 1
fi

REPO_ROOT="$(git rev-parse --show-toplevel)"
latest_failed_runs() {
  local nightly_json upgrade_json
  nightly_json="$(gh run list --repo "$REPO" --workflow "Nightly checks" --limit "$RUN_LIMIT" --json databaseId,createdAt,conclusion,status,event,headBranch 2>/dev/null || echo '[]')"
  upgrade_json="$(gh run list --repo "$REPO" --workflow "Nightly checks (Upgrade)" --limit "$RUN_LIMIT" --json databaseId,createdAt,conclusion,status,event,headBranch 2>/dev/null || echo '[]')"
  python3 - "$nightly_json" "$upgrade_json" "$DEFAULT_BRANCH" <<'PY'
import json
import sys

nightly = json.loads(sys.argv[1])
upgrade = json.loads(sys.argv[2])
branch = sys.argv[3]

runs = []
for entry in nightly + upgrade:
    if (entry.get("conclusion") == "failure"
        and entry.get("status") == "completed"
        and entry.get("event") in {"schedule", "workflow_dispatch"}
        and entry.get("headBranch") == branch
        and isinstance(entry.get("databaseId"), int)):
        runs.append(entry)

runs.sort(key=lambda item: item.get("createdAt", ""), reverse=True)
for item in runs:
    print(item["databaseId"])
PY
}

run_discovery() {
  local run_id="$1" event_path="$2" output_path="$3" summary_path="$4"
  printf '{}' > "$event_path"
  : > "$output_path"
  : > "$summary_path"
  GITHUB_EVENT_PATH="$event_path" \
  GITHUB_REPOSITORY="$REPO" \
  GITHUB_EVENT_NAME="workflow_dispatch" \
  DEFAULT_BRANCH="$DEFAULT_BRANCH" \
  FAILED_RUN_ID="$run_id" \
  GITHUB_OUTPUT="$output_path" \
  GITHUB_STEP_SUMMARY="$summary_path" \
  python3 "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_discovery.py"
}

if [[ -z "$RUN_ID" ]]; then
  echo "Resolving latest failed nightly run with an eligible E2E candidate"
  PROBE_DIR="$(mktemp -d /tmp/opencode/rhdh-operator-byo-probe.XXXXXX)"
  trap 'rm -rf "$PROBE_DIR"' EXIT
  while IFS= read -r candidate_run; do
    [[ -n "$candidate_run" ]] || continue
    echo "- probing run $candidate_run"
    run_discovery "$candidate_run" "$PROBE_DIR/event.json" "$PROBE_DIR/out" "$PROBE_DIR/summary" || continue
    if grep -q '^has_candidates=true$' "$PROBE_DIR/out"; then
      RUN_ID="$candidate_run"
      break
    fi
  done < <(latest_failed_runs)
  if [[ -z "$RUN_ID" ]]; then
    echo "No recent failed nightly run had an eligible failed E2E candidate." >&2
    echo "Use --run-id <ID> to force a specific run for investigation." >&2
    exit 1
  fi
  rm -rf "$PROBE_DIR"
  trap - EXIT
fi

if [[ -z "$WORKSPACE" ]]; then
  WORKSPACE="/tmp/opencode/rhdh-operator-byo-nightly-${RUN_ID}"
fi

if [[ -e "$WORKSPACE" ]] &&
   [[ ! -d "$WORKSPACE" || -n "$(find "$WORKSPACE" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  echo 'Workspace is not empty. Resume it without rerunning setup, or choose a fresh --workspace.' >&2
  exit 1
fi
umask 077
mkdir -p "$WORKSPACE"/{input,logs,candidate-contexts,agent-output,tmp,validated}
WORKSPACE="$(realpath "$WORKSPACE")"

EVENT_PATH="$WORKSPACE/input/event.json"
OUTPUT_PATH="$WORKSPACE/input/discovery.out"
SUMMARY_PATH="$WORKSPACE/input/discovery-summary.md"
MATRIX_PATH="$WORKSPACE/input/matrix.json"

echo "Running discovery against run $RUN_ID in $REPO"
run_discovery "$RUN_ID" "$EVENT_PATH" "$OUTPUT_PATH" "$SUMMARY_PATH"

MATRIX_LINE="$(grep '^matrix=' "$OUTPUT_PATH" || true)"
if [[ -z "$MATRIX_LINE" ]]; then
  echo "Discovery did not produce a matrix output" >&2
  exit 1
fi
printf '%s\n' "${MATRIX_LINE#matrix=}" > "$MATRIX_PATH"

python3 - "$MATRIX_PATH" "$WORKSPACE" "$REPO" <<'PY'
import json
import pathlib
import shlex
import subprocess
import sys

matrix_path = pathlib.Path(sys.argv[1])
workspace = pathlib.Path(sys.argv[2])
repo = sys.argv[3]
matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
include = matrix.get("include", [])
if not include:
    sys.exit("No eligible failed E2E jobs were found in this run.")

for item in include:
    run_id = item["run_id"]
    attempt = item["attempt"]
    job_id = item["job_id"]
    from_branch = item["from_branch"]
    to_branch = item["to_branch"]
    suite = item["suite"]

    source_sha = subprocess.check_output(
        ["gh", "api", f"repos/{repo}/branches/{from_branch}", "--jq", ".commit.sha"], text=True
    ).strip()
    target_sha = subprocess.check_output(
        ["gh", "api", f"repos/{repo}/branches/{to_branch}", "--jq", ".commit.sha"], text=True
    ).strip()

    run_url = f"https://github.com/{repo}/actions/runs/{run_id}"
    job_url = f"{run_url}/job/{job_id}"

    context = {
        "repository": repo,
        "run_id": run_id,
        "attempt": attempt,
        "job_id": job_id,
        "from_branch": from_branch,
        "to_branch": to_branch,
        "suite": suite,
        "source_sha": source_sha,
        "target_sha": target_sha,
        "run_url": run_url,
        "job_url": job_url,
    }

    context_path = workspace / "candidate-contexts" / f"job-{job_id}.json"
    context_path.write_text(json.dumps(context, indent=2), encoding="utf-8")

    out_dir = workspace / "agent-output" / f"job-{job_id}"
    out_dir.mkdir(parents=True, exist_ok=True)

    result_template = {
        "classification": "operator_regression",
        "summary": "Fill in your diagnosis summary",
        "evidence": [
            "Add 1-20 concrete evidence lines from the failed job log"
        ],
        "jira_status": "unavailable",
        "related_jira": [],
        "failure_signature": "Add one distinctive failure line from logs"
    }
    (out_dir / "agent-result.template.json").write_text(
        json.dumps(result_template, indent=2), encoding="utf-8"
    )

print(f"Prepared {len(include)} candidate context(s).")
resume = "WORKSPACE=" + shlex.quote(str(workspace)) + "\n"
if len(include) == 1:
    resume += f"JOB_ID={include[0]['job_id']}\n"
else:
    resume += "unset JOB_ID\n# Select a job from candidate-contexts before continuing.\n"
(workspace / "resume.env").write_text(resume, encoding="utf-8")
PY

env -u FULLSEND_JIRA_TOKEN -u FULLSEND_JIRA_EMAIL \
  GITHUB_REPOSITORY="$REPO" \
  python3 "$REPO_ROOT/.fullsend/rhdh/scripts/fullsend_upgrade_jira.py" search "$WORKSPACE/input/upgrade-jira-evidence.json"

while IFS= read -r context_file; do
  job_id="$(basename "$context_file" .json | sed 's/^job-//')"
  echo "Fetching log for job $job_id"
  gh api --allow-escape-sequences "repos/$REPO/actions/jobs/$job_id/logs" > "$WORKSPACE/logs/job-$job_id.log"
done < <(find "$WORKSPACE/candidate-contexts" -name 'job-*.json' | sort)

DEFAULT_EMAIL="$(git config --get user.email || true)"
cat > "$WORKSPACE/input/jira.env.template" <<EOF
# Copy this file to jira.env and fill values before running ensure-jira.
# Supply these only to the Jira verification command, never to an agent.
FULLSEND_JIRA_EMAIL=${DEFAULT_EMAIL}
FULLSEND_JIRA_TOKEN=
EOF

cat > "$WORKSPACE/NEXT_STEPS.md" <<'EOF'
# BYO-agent next steps

1. Pick one context in `candidate-contexts/job-<job_id>.json`.
   In a new terminal, restore non-secret variables with `source <workspace>/resume.env`.
2. Read the matching log in `logs/job-<job_id>.log`.
3. Have your own agent produce:
   - `agent-output/job-<job_id>/candidate.patch`
   - `agent-output/job-<job_id>/agent-result.json`
4. Run:

```bash
.fullsend/rhdh/scripts/byo-nightly-verify.sh --workspace <workspace> --job-id <job_id> --skip-jira
```

5. If verify passes, run real Kind validation:

```bash
.fullsend/rhdh/scripts/byo-nightly-validate.sh --workspace <workspace> --job-id <job_id>
```
EOF

echo
echo "Workspace ready: $WORKSPACE"
echo "Read: $WORKSPACE/NEXT_STEPS.md"
echo "After opening a new terminal: source $(printf '%q' "$WORKSPACE/resume.env")"
