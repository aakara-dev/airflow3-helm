{{/* team_env, validated: <team>_<subenv> with no further "_" (see config/teams.yaml). */}}
{{- define "team.env" -}}
{{- $t := required "teamEnv is required (e.g. cat_dev)" .Values.teamEnv -}}
{{- if not (regexMatch "^[a-z][a-z0-9]{1,20}_[a-z][a-z0-9]{1,9}$" $t) -}}
{{- fail (printf "teamEnv %q must be <team>_<subenv> matching ^[a-z][a-z0-9]{1,20}_[a-z][a-z0-9]{1,9}$" $t) -}}
{{- end -}}
{{- $t -}}
{{- end }}

{{/* Kubernetes-safe name: cat_dev -> cat-dev. Must match scripts/render_team_config.py k8s_name. */}}
{{- define "team.k8sName" -}}
{{- include "team.env" . | replace "_" "-" -}}
{{- end }}

{{/* Must match terraform/identity.tf team_federations ("airflow3-team-<k8s>"). */}}
{{- define "team.serviceAccount" -}}
airflow3-team-{{ include "team.k8sName" . }}
{{- end }}

{{- define "team.clientId" -}}
{{- $t := include "team.env" . -}}
{{- $id := index .Values.workloadIdentityClientIds $t -}}
{{- required (printf "workloadIdentityClientIds has no entry for %s (terraform output team_workload_identity_client_ids)" $t) $id -}}
{{- end }}

{{- define "team.labels" -}}
app.kubernetes.io/part-of: airflow3
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
airflow3.platform/team: {{ include "team.env" . }}
{{- end }}
