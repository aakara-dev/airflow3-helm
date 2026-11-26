#!/usr/bin/env bash
# Deploy the shared Airflow 3 release and one helm/airflow-team release per team_env.
# Inputs: ENV (nonprod|prod), build/<env>/ from the render + terraform-apply jobs.
# Order: Key Vault CSI secret sync -> bootstrap pre (migrate + teams) -> team releases
# (ServiceAccounts + pod templates) -> core release -> bootstrap post.
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
require_env ENV
CHART_VERSION="1.22.0"
RELEASE="airflow3"
BUILD="build/${ENV}"
OUTPUTS="${BUILD}/tf-outputs.json"
[[ -f "${OUTPUTS}" ]] || die "${OUTPUTS} missing (artifact from terraform-apply)"

tf_out() { jq -er ".${1}.value" "${OUTPUTS}"; }
NAMESPACE="$(tf_out kubernetes_namespace)"
AKS_NAME="$(tf_out aks_name)"
AKS_RESOURCE_GROUP="$(tf_out aks_resource_group_name)"
KEY_VAULT_NAME="$(tf_out key_vault_name)"
ACR_LOGIN_SERVER="$(tf_out acr_login_server)"
export NAMESPACE AKS_NAME AKS_RESOURCE_GROUP KEY_VAULT_NAME
TAG="$(image_tag)"
IMAGE="${ACR_LOGIN_SERVER}/airflow3-platform:${TAG}"

az_login
install_helm
install_kube_tools
kube_context

az acr repository show --name "${ACR_LOGIN_SERVER%%.*}" --image "airflow3-platform:${TAG}" --output none \
  || die "image airflow3-platform:${TAG} not found in ACR; did build-image run?"

# Namespace (Pod Security labels) and PriorityClasses.
# shellcheck disable=SC2016
envsubst '${NAMESPACE}' < helm/platform/namespace.yaml | kubectl apply -f -

# Secrets come from Key Vault through the CSI driver; CI never reads secret values.
require_kv_csi
log INFO "applying Key Vault CSI secret sync (vault ${KEY_VAULT_NAME})"
kv() { jq -er ".key_vault_secret_names.value[\"${1}\"]" "${OUTPUTS}"; }
SECRET_SYNC_CLIENT_ID="$(tf_out secret_sync_client_id)"
TENANT_ID="$(tf_out tenant_id)"
KV_METADATA_CONNECTION="$(kv metadata-connection)"
KV_FERNET_KEY="$(kv fernet-key)"
KV_API_SECRET_KEY="$(kv api-secret-key)"
KV_JWT_SECRET="$(kv jwt-secret)"
KV_REDIS_PASSWORD="$(kv redis-password)"
KV_BROKER_URL="$(kv broker-url)"
KV_RESULT_BACKEND_URL="$(kv result-backend-url)"
KV_ENTRA_CLIENT_SECRET="$(kv entra-client-secret)"
export SECRET_SYNC_CLIENT_ID TENANT_ID KV_METADATA_CONNECTION KV_FERNET_KEY KV_API_SECRET_KEY \
  KV_JWT_SECRET KV_REDIS_PASSWORD KV_BROKER_URL KV_RESULT_BACKEND_URL KV_ENTRA_CLIENT_SECRET
# Literal variable list so envsubst leaves anything else untouched.
# shellcheck disable=SC2016
envsubst '${NAMESPACE} ${SECRET_SYNC_CLIENT_ID} ${TENANT_ID} ${KEY_VAULT_NAME} ${KV_METADATA_CONNECTION} ${KV_FERNET_KEY} ${KV_API_SECRET_KEY} ${KV_JWT_SECRET} ${KV_REDIS_PASSWORD} ${KV_BROKER_URL} ${KV_RESULT_BACKEND_URL} ${KV_ENTRA_CLIENT_SECRET}' \
  < helm/platform/secret-sync.yaml | kubectl apply -f -
if ! kubectl -n "${NAMESPACE}" rollout status deployment/airflow3-secret-sync --timeout=300s; then
  kubectl -n "${NAMESPACE}" describe pod -l app.kubernetes.io/name=airflow3-secret-sync | tail -30 || true
  die "secret sync pod not ready (check the CSI mount events above: identity, Key Vault RBAC, secret names)"
fi
# Synced Secrets appear shortly after the mount succeeds.
for secret in airflow3-metadata airflow3-fernet-key airflow3-api-secret-key airflow3-jwt-secret \
  airflow3-redis-password airflow3-broker-url airflow3-result-backend airflow3-entra-oidc; do
  for _ in $(seq 1 30); do
    kubectl -n "${NAMESPACE}" get secret "${secret}" >/dev/null 2>&1 && break
    sleep 2
  done
  kubectl -n "${NAMESPACE}" get secret "${secret}" >/dev/null 2>&1 || die "secret ${secret} was not synced from Key Vault"
done
log INFO "platform secrets present"

kubectl -n "${NAMESPACE}" get secret airflow3-tls >/dev/null \
  || die "TLS secret airflow3-tls missing in ${NAMESPACE} (cert-manager or pre-provisioned certificate)"

[[ -f "${BUILD}/tf-values.yaml" ]] || die "${BUILD}/tf-values.yaml missing (artifact from render-tf-values)"
[[ -f "${BUILD}/team-chart-values.yaml" ]] || die "${BUILD}/team-chart-values.yaml missing (artifact from render-tf-values)"

kubectl -n "${NAMESPACE}" create configmap airflow3-team-bootstrap \
  --from-file=teams.txt="${BUILD}/teams.txt" --dry-run=client -o yaml | kubectl apply -f - >/dev/null

run_bootstrap() {
  local phase="$1" job="airflow3-team-bootstrap-${1}"
  kubectl -n "${NAMESPACE}" delete job "${job}" --ignore-not-found --wait=true
  # Literal variable list: envsubst must not touch the Job's own ${TEAMS[*]} / ${team}.
  # shellcheck disable=SC2016
  (export IMAGE NAMESPACE PHASE="${phase}"; envsubst '${IMAGE} ${PHASE} ${NAMESPACE}' < helm/bootstrap/team-bootstrap-job.yaml) \
    | kubectl apply -f -
  if ! kubectl -n "${NAMESPACE}" wait --for=condition=complete "job/${job}" --timeout=900s; then
    kubectl -n "${NAMESPACE}" logs "job/${job}" --tail=200 || true
    die "bootstrap phase ${phase} failed"
  fi
  kubectl -n "${NAMESPACE}" logs "job/${job}" --tail=50
}

# Teams must exist before the scheduler starts with the per-team executor config.
log INFO "bootstrap pre-phase (db migrate + create teams)"
run_bootstrap pre

log INFO "helm upgrade ${RELEASE} (chart ${CHART_VERSION}, image ${TAG})"
helm repo add apache-airflow https://airflow.apache.org --force-update >/dev/null
helm upgrade --install "${RELEASE}" apache-airflow/airflow \
  --version "${CHART_VERSION}" \
  --namespace "${NAMESPACE}" \
  --values helm/values-base.yaml \
  --values "helm/values-${ENV}.yaml" \
  --values "${BUILD}/team-values.yaml" \
  --values "${BUILD}/tf-values.yaml" \
  --set-string "defaultAirflowTag=${TAG}" \
  --set-file apiServer.apiServerConfig=helm/webserver_config.py \
  --rollback-on-failure --wait --timeout 20m

# Per-team releases (dag-processor, triggerer, KubernetesExecutor SA + pod template,
# NetworkPolicies) after the core release: their pods mount its airflow3-config ConfigMap.
# The scheduler's pod-template mounts are optional and fill in once these ConfigMaps exist.
while IFS= read -r team_env; do
  [[ -n "${team_env}" ]] || continue
  team_release="${RELEASE}-${team_env//_/-}"
  log INFO "helm upgrade ${team_release} (helm/airflow-team)"
  helm upgrade --install "${team_release}" helm/airflow-team \
    --namespace "${NAMESPACE}" \
    --values helm/airflow-team/values.yaml \
    --values "helm/airflow-team/values-${ENV}.yaml" \
    --values "${BUILD}/team-chart-values.yaml" \
    --set-string "teamEnv=${team_env}" \
    --set-string "image.tag=${TAG}" \
    --rollback-on-failure --wait --timeout 10m
done < "${BUILD}/teams.txt"

log INFO "bootstrap post-phase (teams sync + roles + verify)"
run_bootstrap post
