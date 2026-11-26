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

{{- define "team.image" -}}
{{ required "image.repository is required" .Values.image.repository }}:{{ required "image.tag is required" .Values.image.tag }}
{{- end }}

{{/* Pod/container security for every team pod (PSA "restricted"). */}}
{{- define "team.podSecurity" -}}
runAsNonRoot: true
runAsUser: 50000
runAsGroup: 0
fsGroup: 0
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{- define "team.containerSecurity" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: ["ALL"]
{{- end }}

{{/*
Env of the team's dag-processor and triggerer: the same set the chart gives its own
dag-processor/triggerer (chart 1.22.0 rendered output), minus the Celery broker URL. These
two components hold metadata-DB credentials; task pods never do.
*/}}
{{- define "team.controlEnv" -}}
- name: AIRFLOW_HOME
  value: /opt/airflow
- name: AIRFLOW__LOGGING__REMOTE_LOG_CONN_ID
  value: wasb_default
- name: AIRFLOW_CONN_WASB_DEFAULT
  value: {{ required "wasbConnection is required" .Values.wasbConnection | squote }}
- name: AIRFLOW__CORE__FERNET_KEY
  valueFrom: { secretKeyRef: { name: {{ .Values.secrets.fernetKey }}, key: fernet-key } }
- name: AIRFLOW__DATABASE__SQL_ALCHEMY_CONN
  valueFrom: { secretKeyRef: { name: {{ .Values.secrets.metadata }}, key: connection } }
- name: AIRFLOW_CONN_AIRFLOW_DB
  valueFrom: { secretKeyRef: { name: {{ .Values.secrets.metadata }}, key: connection } }
- name: AIRFLOW__API__SECRET_KEY
  valueFrom: { secretKeyRef: { name: {{ .Values.secrets.apiSecretKey }}, key: api-secret-key } }
{{- end }}

{{/* Waits for `airflow db migrate` like the chart's own components do. */}}
{{- define "team.waitForMigrations" -}}
- name: wait-for-airflow-migrations
  image: {{ include "team.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  args: ["airflow", "db", "check-migrations", "--migration-wait-timeout=60"]
  securityContext:
    {{- include "team.containerSecurity" . | nindent 4 }}
  envFrom:
    - configMapRef:
        name: {{ .Values.platformConfigMap }}
  env:
    {{- include "team.controlEnv" . | nindent 4 }}
  volumeMounts:
    - name: config
      mountPath: /opt/airflow/airflow.cfg
      subPath: airflow.cfg
      readOnly: true
{{- end }}

{{- define "team.livenessProbe" -}}
initialDelaySeconds: 10
timeoutSeconds: 20
failureThreshold: 5
periodSeconds: 60
exec:
  command:
    - sh
    - -c
    - |
      CONNECTION_CHECK_MAX_COUNT=0 AIRFLOW__LOGGING__LOGGING_LEVEL=ERROR exec /entrypoint \
      airflow jobs check --local --job-type {{ . }}
{{- end }}

{{- define "team.labels" -}}
app.kubernetes.io/part-of: airflow3
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
airflow3.platform/team: {{ include "team.env" . }}
{{- end }}
