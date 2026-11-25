#!/usr/bin/env bash
# Post-deploy smoke checks for the shared Airflow 3 release.
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
require_env ENV
OUTPUTS="build/${ENV}/tf-outputs.json"
tf_out() { jq -er ".${1}.value" "${OUTPUTS}"; }
NAMESPACE="$(tf_out kubernetes_namespace)"
AKS_NAME="$(tf_out aks_name)"
AKS_RESOURCE_GROUP="$(tf_out aks_resource_group_name)"
export NAMESPACE AKS_NAME AKS_RESOURCE_GROUP

az_login
install_kube_tools
kube_context

for d in airflow3-scheduler airflow3-api-server airflow3-dag-processor; do
  kubectl -n "${NAMESPACE}" rollout status "deployment/${d}" --timeout=300s
done
kubectl -n "${NAMESPACE}" rollout status statefulset/airflow3-triggerer --timeout=300s

exec_af() { kubectl -n "${NAMESPACE}" exec deploy/airflow3-scheduler -c scheduler -- "$@"; }
exec_af airflow jobs check --job-type SchedulerJob --allow-multiple --limit 5
exec_af airflow teams verify
exec_af airflow dags list-import-errors

kubectl -n "${NAMESPACE}" port-forward svc/airflow3-api-server 18080:8080 >/dev/null 2>&1 &
PF=$!
trap 'kill ${PF} 2>/dev/null || true' EXIT
for _ in $(seq 1 20); do curl -fsS http://127.0.0.1:18080/api/v2/monitor/health >/dev/null 2>&1 && break; sleep 2; done
health="$(curl -fsS http://127.0.0.1:18080/api/v2/monitor/health)"
log INFO "health: ${health}"
jq -e '.metadatabase.status == "healthy" and .scheduler.status == "healthy"' <<<"${health}" >/dev/null \
  || die "API health check reports an unhealthy component"
log INFO "verify OK for ${ENV}"
