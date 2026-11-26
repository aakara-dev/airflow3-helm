#!/usr/bin/env bash
# Deploy the shared Airflow 3 release for one environment.
# Inputs: ENV (nonprod|prod), build/<env>/tf-outputs.json + tf-values.yaml (terraform jobs).
# Order: k8s/ manifests (namespace, ServiceAccounts, Key Vault CSI secret sync) -> bootstrap
# pre (db migrate + create teams) -> helm release -> bootstrap post (team roles).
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

# Plain manifests from k8s/. Literal variable list so envsubst touches nothing else.
WORKLOAD_IDENTITY_CLIENT_ID="$(tf_out workload_identity_client_id)"
TENANT_ID="$(tf_out tenant_id)"
SECRET_PREFIX="$(tf_out key_vault_secret_names | jq -er '."fernet-key" | sub("fernet-key$"; "")')"
export WORKLOAD_IDENTITY_CLIENT_ID TENANT_ID SECRET_PREFIX
apply_manifest() {
  # shellcheck disable=SC2016
  envsubst '${NAMESPACE} ${WORKLOAD_IDENTITY_CLIENT_ID} ${TENANT_ID} ${KEY_VAULT_NAME} ${SECRET_PREFIX}' <"$1" \
    | kubectl apply -f -
}
apply_manifest k8s/namespace.yaml
apply_manifest k8s/serviceaccounts.yaml

# Secrets: Key Vault -> Kubernetes through the CSI driver; CI never reads secret values.
kubectl get crd secretproviderclasses.secrets-store.csi.x-k8s.io >/dev/null 2>&1 \
  || die "Key Vault CSI driver missing: enable the AKS add-on azure-keyvault-secrets-provider"
apply_manifest k8s/secret-sync.yaml
kubectl -n "${NAMESPACE}" rollout status deployment/airflow3-secret-sync --timeout=300s \
  || die "secret sync pod not ready: kubectl -n ${NAMESPACE} describe pod -l app.kubernetes.io/name=airflow3-secret-sync"
for secret in airflow3-metadata airflow3-fernet-key airflow3-api-secret-key airflow3-jwt-secret \
  airflow3-redis-password airflow3-broker-url airflow3-entra-oidc; do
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

# Team list for the bootstrap Job, taken from AIRFLOW_PLATFORM_TEAM_ENVS in values-<env>.yaml.
TEAMS="$(sed -n 's/^ *AIRFLOW_PLATFORM_TEAM_ENVS: *"\(.*\)" *$/\1/p' "helm/values-${ENV}.yaml" | tr ',' '\n')"
[[ -n "${TEAMS}" ]] || die "AIRFLOW_PLATFORM_TEAM_ENVS not found in helm/values-${ENV}.yaml"
log INFO "teams: $(tr '\n' ' ' <<<"${TEAMS}")"
kubectl -n "${NAMESPACE}" create configmap airflow3-team-bootstrap \
  --from-literal=teams.txt="${TEAMS}" --dry-run=client -o yaml | kubectl apply -f - >/dev/null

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
  --values "${BUILD}/tf-values.yaml" \
  --set-string "defaultAirflowTag=${TAG}" \
  --set-file apiServer.apiServerConfig=helm/webserver_config.py \
  --rollback-on-failure --wait --timeout 20m

log INFO "bootstrap post-phase (teams sync + roles + verify)"
run_bootstrap post
