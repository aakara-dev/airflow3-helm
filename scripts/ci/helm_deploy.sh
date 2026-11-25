#!/usr/bin/env bash
# Deploy the shared Airflow 3 release for one environment.
# Inputs: ENV (nonprod|prod), build/<env>/ from the render + terraform-apply jobs.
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

kubectl create namespace "${NAMESPACE}" --dry-run=client -o yaml | kubectl apply -f - >/dev/null

log INFO "syncing secrets from Key Vault ${KEY_VAULT_NAME}"
kv() { jq -er ".key_vault_secret_names.value[\"${1}\"]" "${OUTPUTS}"; }
sync_secret airflow3-metadata connection "$(kv metadata-connection)"
sync_secret airflow3-fernet-key fernet-key "$(kv fernet-key)"
sync_secret airflow3-api-secret-key api-secret-key "$(kv api-secret-key)"
sync_secret airflow3-jwt-secret jwt-secret "$(kv jwt-secret)"
sync_secret airflow3-redis-password password "$(kv redis-password)"
sync_secret airflow3-broker-url connection "$(kv broker-url)"
sync_secret airflow3-entra-oidc client-secret "$(kv entra-client-secret)"
kubectl -n "${NAMESPACE}" get secret airflow3-tls >/dev/null \
  || die "TLS secret airflow3-tls missing in ${NAMESPACE} (cert-manager or pre-provisioned certificate)"

[[ -f "${BUILD}/tf-values.yaml" ]] || die "${BUILD}/tf-values.yaml missing (artifact from render-tf-values)"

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

log INFO "bootstrap post-phase (teams sync + roles + verify)"
run_bootstrap post
