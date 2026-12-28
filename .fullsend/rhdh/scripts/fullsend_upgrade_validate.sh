#!/usr/bin/env bash
# Run only on the isolated, read-only GitHub Actions validation runner.
set -euo pipefail

# Inherited credentials are not needed to build or run the isolated candidate.
# Keep them out of every child process.
while IFS= read -r name; do
  case "$name" in
    FULLSEND_JIRA_*|FULLSEND_GCP_*|FULLSEND_GITHUB_*|GH_TOKEN|GITHUB_TOKEN|GH_ENTERPRISE_TOKEN|GITHUB_ENTERPRISE_TOKEN|PUSH_TOKEN|REVIEW_TOKEN|GOOGLE_APPLICATION_CREDENTIALS|GCP_OIDC_TOKEN_FILE|ACTIONS_ID_TOKEN_REQUEST_TOKEN|ACTIONS_ID_TOKEN_REQUEST_URL)
      unset "$name" ;;
  esac
done < <(compgen -e)

: "${GITHUB_ACTIONS:?}" "${GITHUB_RUN_ID:?}" "${GITHUB_REPOSITORY:?}"
: "${RUNNER_TEMP:?}" "${CONTROL_DIR:?}" "${BASELINE_DIR:?}" "${CANDIDATE_DIR:?}"
: "${CANDIDATE_PATCH:?}" "${RESULT_FILE:?}" "${ORIGINAL_LOG:?}" "${VALIDATED_DIR:?}"
: "${UPGRADE_RUN_ID:?}" "${UPGRADE_RUN_ATTEMPT:?}" "${UPGRADE_JOB_ID:?}"
: "${UPGRADE_FROM_BRANCH:?}" "${UPGRADE_TO_BRANCH:?}" "${SOURCE_SHA:?}" "${FAILURE_SUITE:?}"
[[ "${GITHUB_ACTIONS}" == true && "${SOURCE_SHA}" =~ ^[0-9a-f]{40}$ ]]
[[ "${GITHUB_RUN_ID}" =~ ^[0-9]+$ && "${UPGRADE_JOB_ID}" =~ ^[0-9]+$ ]]
[[ "${FAILURE_SUITE}" == upgrade || "${FAILURE_SUITE}" == nightly_e2e ]]

# Match the pilot's single-spec baseline gate before any build or cluster work.
python3 "${CONTROL_DIR}/.fullsend/rhdh/scripts/fullsend_upgrade_failure.py" --preflight-log "${ORIGINAL_LOG}"

# This runner must not use its inherited kubeconfig or a shared cluster.
export KUBECONFIG="${RUNNER_TEMP}/fullsend-upgrade.kubeconfig"
cluster="fullsend-upgrade-${GITHUB_RUN_ID}-${UPGRADE_JOB_ID}"
created=false
cleanup() {
  local status=$?
  if [[ "${created}" == true ]]; then
    kind delete cluster --name "${cluster}" || echo 'Could not delete validation cluster' >&2
  fi
  if ! python3 "${CONTROL_DIR}/.fullsend/rhdh/scripts/fullsend_upgrade_logs.py" \
    "${RUNNER_TEMP}" "${RUNNER_TEMP}/upgrade-diagnostics"; then
    echo 'Could not retain redacted validation diagnostics' >&2
    status=1
  fi
  echo "Validation diagnostics: ${RUNNER_TEMP}/upgrade-diagnostics"
  exit "$status"
}
trap cleanup EXIT

baseline_sha=$(git -C "${BASELINE_DIR}" rev-parse HEAD)
candidate_sha=$(git -C "${CANDIDATE_DIR}" rev-parse HEAD)
[[ "${baseline_sha}" =~ ^[0-9a-f]{40}$ && "${baseline_sha}" == "${candidate_sha}" ]]
patch_sha=$(sha256sum "${CANDIDATE_PATCH}" | cut -d' ' -f1)
result_sha=$(sha256sum "${RESULT_FILE}" | cut -d' ' -f1)
signature=$(python3 -c 'import json,sys; x=json.load(open(sys.argv[1])); print(x["failure_signature"])' "${RESULT_FILE}")
python3 "${CONTROL_DIR}/.fullsend/rhdh/scripts/fullsend_upgrade_failure.py" "${RESULT_FILE}"
[[ ${#signature} -ge 12 && ${#signature} -le 300 && "${signature}" != *$'\n'* ]]
grep -Fq -- "${signature}" "${ORIGINAL_LOG}" || { echo 'Original log does not contain the failure signature'; exit 1; }

source_manifest=""
if [[ "${FAILURE_SUITE}" == upgrade ]]; then
  source_url="https://raw.githubusercontent.com/${GITHUB_REPOSITORY}/${SOURCE_SHA}/dist/rhdh/install.yaml"
  source_manifest="${RUNNER_TEMP}/source-operator-manifest.yaml"
  curl --proto '=https' --proto-redir '=https' -fsSL "${source_url}" > "${source_manifest}"
  from_image=$(yq 'select(.kind == "Deployment" and .metadata.labels.app == "rhdh-operator") | .spec.template.spec.containers[0].image' "${source_manifest}")
  [[ -n "${from_image}" && "${from_image}" != null ]]
  digest=$(skopeo inspect --format '{{.Digest}}' "docker://${from_image}")
  [[ "${digest}" =~ ^sha256:[0-9a-f]{64}$ ]]
  # Pin the source image as well as the manifest so the two runs use the same image.
  FROM_IMAGE_REF=$(python3 - "${from_image}" "${digest}" <<'PY'
import sys
ref = sys.argv[1].split('@', 1)[0]
last = ref.rsplit('/', 1)[-1]
if ':' in last:
    ref = ref.rsplit(':', 1)[0]
print(ref + '@' + sys.argv[2])
PY
  )
  export FROM_IMAGE_REF
  yq -i '(select(.kind == "Deployment" and .metadata.labels.app == "rhdh-operator") | .spec.template.spec.containers[0].image) = strenv(FROM_IMAGE_REF)' "${source_manifest}"
fi

config="${RUNNER_TEMP}/fullsend-upgrade-kind.yaml"
cat > "${config}" <<'EOF'
apiVersion: kind.x-k8s.io/v1alpha4
kind: Cluster
networking:
  disableDefaultCNI: true
  podSubnet: "192.168.0.0/16"
nodes:
  - role: control-plane
    extraPortMappings:
      - {containerPort: 80, hostPort: 80, protocol: TCP}
      - {containerPort: 443, hostPort: 443, protocol: TCP}
EOF

start_cluster() {
  if kind get clusters | grep -Fxq -- "${cluster}"; then
    echo 'Validation cluster name already exists; refusing to replace it.' >&2
    exit 1
  fi
  kind create cluster --name "${cluster}" --config "${config}" --wait 0
  created=true
  [[ "$(kubectl config current-context)" == "kind-${cluster}" ]]
  "${CONTROL_DIR}/hack/install-calico.sh"
  kubectl apply -f https://kind.sigs.k8s.io/examples/ingress/deploy-ingress-nginx.yaml
  kubectl wait --namespace ingress-nginx --for=condition=ready pod \
    --selector=app.kubernetes.io/component=controller --timeout=90s
}

run_test() {
  local test_dir="$1" manifest_dir="$2" image="$3" report="$4"
  local target=test-e2e-upgrade
  local -a suite_env=()
  if [[ "${FAILURE_SUITE}" == nightly_e2e ]]; then
    target=test-e2e
    suite_env=(BACKSTAGE_OPERATOR_TESTS_K8S_CREATE_INGRESS=true
      BACKSTAGE_OPERATOR_TESTS_K8S_INGRESS_DOMAIN=127.0.0.1.sslip.io
      "BACKSTAGE_OPERATOR_TESTS_APP_REACHABILITY_TIMEOUT=${NIGHTLY_REACHABILITY_TIMEOUT:-}")
  else
    suite_env=("FROM_OPERATOR_MANIFEST=${source_manifest}"
      "TO_OPERATOR_MANIFEST=${manifest_dir}/dist/rhdh/install.yaml")
  fi
  # Do not pass the runner's output and environment file paths to candidate code.
  (cd "${test_dir}" && env -u GITHUB_OUTPUT -u GITHUB_ENV -u GITHUB_PATH -u GITHUB_STATE \
    -u GITHUB_STEP_SUMMARY -u GH_TOKEN -u GITHUB_TOKEN \
    CONTAINER_ENGINE=docker BACKSTAGE_OPERATOR_TESTS_PLATFORM=kind \
    BACKSTAGE_OPERATOR_TESTS_KIND_CLUSTER="${cluster}" PROFILE=rhdh \
    "${suite_env[@]}" \
    "GINKGO_TEST_ARGS=--json-report=${report}" \
    OPERATOR_MANIFEST="${manifest_dir}/dist/rhdh/install.yaml" IMG="${image}" \
    make "${target}")
}

baseline_image="localhost/rhdh-operator:fullsend-baseline-${GITHUB_RUN_ID}-${UPGRADE_JOB_ID}"
candidate_image="localhost/rhdh-operator:fullsend-candidate-${GITHUB_RUN_ID}-${UPGRADE_JOB_ID}"
(cd "${BASELINE_DIR}" && env -u GH_TOKEN -u GITHUB_TOKEN CONTAINER_ENGINE=docker \
  make image-build build-installer PROFILE=rhdh IMG="${baseline_image}")
start_cluster
kind load docker-image --name "${cluster}" "${baseline_image}"
set +e
run_test "${BASELINE_DIR}" "${BASELINE_DIR}" "${baseline_image}" "${RUNNER_TEMP}/upgrade-baseline.json" >"${RUNNER_TEMP}/upgrade-baseline.log" 2>&1
baseline_status=$?
set -e
expected_failure='[FAIL]'
if [[ "${FAILURE_SUITE}" == upgrade ]]; then
  expected_failure='[FAIL] Operator upgrade with existing instances'
fi
python3 "${CONTROL_DIR}/.fullsend/rhdh/scripts/fullsend_upgrade_failure.py" "${RESULT_FILE}" \
  --baseline "${RUNNER_TEMP}/upgrade-baseline.json" --original-log "${ORIGINAL_LOG}"
if [[ "${baseline_status}" -eq 0 ]] || \
   ! grep -Fq "${expected_failure}" "${RUNNER_TEMP}/upgrade-baseline.log" || \
   ! grep -Fq -- "${signature}" "${RUNNER_TEMP}/upgrade-baseline.log"; then
  echo 'Baseline did not reproduce the same E2E failure; hand off without a PR.'
  exit 1
fi

kind delete cluster --name "${cluster}"
created=false
python3 "${CONTROL_DIR}/.fullsend/rhdh/scripts/fullsend_upgrade_candidate.py" check --repo "${CANDIDATE_DIR}" --patch "${CANDIDATE_PATCH}"
git -C "${CANDIDATE_DIR}" apply -- "${CANDIDATE_PATCH}"
(cd "${CANDIDATE_DIR}" && env -u GITHUB_OUTPUT -u GITHUB_ENV -u GITHUB_PATH -u GITHUB_STATE \
  -u GITHUB_STEP_SUMMARY -u GH_TOKEN -u GITHUB_TOKEN CONTAINER_ENGINE=docker \
  make image-build build-installer PROFILE=rhdh IMG="${candidate_image}")
start_cluster
kind load docker-image --name "${cluster}" "${candidate_image}"
# Use the unchanged baseline test checkout, not candidate-controlled test code.
run_test "${BASELINE_DIR}" "${CANDIDATE_DIR}" "${candidate_image}" "${RUNNER_TEMP}/upgrade-candidate.json" >"${RUNNER_TEMP}/upgrade-candidate.log" 2>&1
if ! grep -Eq 'SUCCESS! -- [1-9][0-9]* Passed \| 0 Failed \| 0 Pending' "${RUNNER_TEMP}/upgrade-candidate.log"; then
  echo 'Candidate did not produce an executed, passing E2E spec; hand off without a PR.'
  exit 1
fi
python3 "${CONTROL_DIR}/.fullsend/rhdh/scripts/fullsend_upgrade_failure.py" "${RESULT_FILE}" \
  --baseline "${RUNNER_TEMP}/upgrade-baseline.json" --original-log "${ORIGINAL_LOG}" \
  --candidate "${RUNNER_TEMP}/upgrade-candidate.json"
[[ "$(sha256sum "${CANDIDATE_PATCH}" | cut -d' ' -f1)" == "${patch_sha}" ]]
[[ "$(sha256sum "${RESULT_FILE}" | cut -d' ' -f1)" == "${result_sha}" ]]
mkdir -p "${VALIDATED_DIR}"
cp "${CANDIDATE_PATCH}" "${VALIDATED_DIR}/candidate.patch"
cp "${RESULT_FILE}" "${VALIDATED_DIR}/agent-result.json"
TARGET_SHA="${baseline_sha}" PATCH_SHA256="${patch_sha}" RESULT_SHA256="${result_sha}" python3 - "${VALIDATED_DIR}/validation.json" <<'PY'
import json, os, sys
e = os.environ
with open(e['RESULT_FILE'], encoding='utf-8') as stream:
    classification = json.load(stream)['classification']
data = {'repository': e['GITHUB_REPOSITORY'], 'run_id': int(e['UPGRADE_RUN_ID']),
        'attempt': int(e['UPGRADE_RUN_ATTEMPT']), 'job_id': int(e['UPGRADE_JOB_ID']),
        'from_branch': e['UPGRADE_FROM_BRANCH'], 'to_branch': e['UPGRADE_TO_BRANCH'],
        'target_sha': e['TARGET_SHA'], 'source_sha': e['SOURCE_SHA'],
        'patch_sha256': e['PATCH_SHA256'], 'result_sha256': e['RESULT_SHA256'],
        'classification': classification, 'suite': e['FAILURE_SUITE']}
with open(sys.argv[1], 'w', encoding='utf-8') as stream:
    json.dump(data, stream)
PY
echo 'Baseline reproduced; candidate passed the selected E2E test.'
