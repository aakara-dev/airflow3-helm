#!/usr/bin/env bash
# Shared helpers for platform CI jobs. Sourced, not executed.
set -euo pipefail

log() { printf '%s | %-5s | %s\n' "$(date -u +%FT%TZ)" "$1" "${*:2}"; }
die() { log ERROR "$*"; exit 1; }

require_env() {
  local v
  for v in "$@"; do [[ -n "${!v:-}" ]] || die "required variable ${v} is not set"; done
}

# Image tag = Airflow/Python version + last commit that touched docker/. Build and deploy
# compute the same value, so deploy never depends on a build in the same pipeline.
image_tag() {
  local sha
  sha="$(git log -1 --format=%h -- docker/)"
  [[ -n "${sha}" ]] || die "cannot compute image tag: no commit touches docker/ (shallow clone? set GIT_DEPTH: 0)"
  printf '3.4.0-py3.12-%s' "${sha}"
}

# Secretless: GitLab OIDC id_token (job `id_tokens: GITLAB_OIDC_TOKEN`) exchanged through a
# federated credential on the deployment app registration. No client secret exists.
az_login() {
  require_env ARM_CLIENT_ID ARM_TENANT_ID ARM_SUBSCRIPTION_ID GITLAB_OIDC_TOKEN
  az login --service-principal --username "${ARM_CLIENT_ID}" --federated-token "${GITLAB_OIDC_TOKEN}" \
    --tenant "${ARM_TENANT_ID}" --output none
  az account set --subscription "${ARM_SUBSCRIPTION_ID}"
  log INFO "az account: $(az account show --query '{name:name,id:id}' -o tsv | tr '\t' ' ')"
}

# Pinned tool versions. Helm is verified against the published sha256.
HELM_VERSION="${HELM_VERSION:-v4.3.2}"
KUBECTL_VERSION="${KUBECTL_VERSION:-v1.33.4}"
KUBELOGIN_VERSION="${KUBELOGIN_VERSION:-v0.2.10}"

install_helm() {
  command -v helm >/dev/null && return 0
  local tgz="helm-${HELM_VERSION}-linux-amd64.tar.gz" tmp
  tmp="$(mktemp -d)"
  curl -fsSL -o "${tmp}/${tgz}" "https://get.helm.sh/${tgz}"
  curl -fsSL -o "${tmp}/${tgz}.sha256sum" "https://get.helm.sh/${tgz}.sha256sum"
  (cd "${tmp}" && sha256sum -c "${tgz}.sha256sum")
  tar -xzf "${tmp}/${tgz}" -C "${tmp}"
  install -m 0755 "${tmp}/linux-amd64/helm" /usr/local/bin/helm
  helm version --short
}

install_kube_tools() {
  command -v kubectl >/dev/null && command -v kubelogin >/dev/null && return 0
  az aks install-cli --client-version "${KUBECTL_VERSION}" --kubelogin-version "${KUBELOGIN_VERSION}" --only-show-errors
}

# Fetch AKS credentials and refuse to continue unless the context is the expected cluster.
kube_context() {
  require_env AKS_NAME AKS_RESOURCE_GROUP
  az aks get-credentials --name "${AKS_NAME}" --resource-group "${AKS_RESOURCE_GROUP}" --overwrite-existing --only-show-errors
  kubelogin convert-kubeconfig -l azurecli
  local ctx
  ctx="$(kubectl config current-context)"
  [[ "${ctx}" == "${AKS_NAME}" ]] || die "kube context '${ctx}' is not the expected cluster '${AKS_NAME}'"
  log INFO "kube context: ${ctx}"
}

# The Key Vault CSI driver (AKS add-on azure-keyvault-secrets-provider) must be installed:
# platform secrets reach the cluster only through it (helm/platform/secret-sync.yaml).
require_kv_csi() {
  kubectl get csidriver secrets-store.csi.k8s.io >/dev/null 2>&1 \
    || die "CSI driver secrets-store.csi.k8s.io missing: enable the AKS add-on azure-keyvault-secrets-provider"
  kubectl get crd secretproviderclasses.secrets-store.csi.x-k8s.io >/dev/null 2>&1 \
    || die "SecretProviderClass CRD missing: enable the AKS add-on azure-keyvault-secrets-provider"
}
