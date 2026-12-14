{{- define "caltrop.image" -}}
{{- $root := index . 0 -}}{{- $name := index . 1 -}}
{{- if $root.Values.image.registry -}}
{{ printf "%s/%s:%s" $root.Values.image.registry (base $name) $root.Values.image.tag }}
{{- else -}}
{{ printf "%s:%s" $name $root.Values.image.tag }}
{{- end -}}
{{- end -}}

{{- define "caltrop.coreImage" -}}{{ include "caltrop.image" (list . .Values.image.core) }}{{- end -}}
{{- define "caltrop.boxImage" -}}{{ include "caltrop.image" (list . .Values.image.box) }}{{- end -}}

{{- define "caltrop.labels" -}}
app.kubernetes.io/part-of: caltrop
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{/* Restricted Pod Security settings for every trusted service pod. */}}
{{- define "caltrop.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
seccompProfile: {type: RuntimeDefault}
{{- end -}}

{{- define "caltrop.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: {drop: ["ALL"]}
{{- end -}}

{{- define "caltrop.redisHost" -}}redis.{{ .Values.namespaces.system }}.svc.cluster.local{{- end -}}

{{/* Redis connection env vars; the Secret `redis-auth` exists in the system and grading namespaces. */}}
{{- define "caltrop.redisEnv" -}}
- {name: REDIS_HOST, value: {{ include "caltrop.redisHost" . | quote }}}
- {name: REDIS_PORT, value: "6379"}
- {name: REDIS_PASSWORD, valueFrom: {secretKeyRef: {name: redis-auth, key: password}}}
{{- end -}}

{{- define "caltrop.redisPassword" -}}
{{- if .Values.redis.password -}}
{{ .Values.redis.password }}
{{- else -}}
{{- $s := lookup "v1" "Secret" .Values.namespaces.system "redis-auth" -}}
{{- if and $s $s.data -}}
{{ index $s.data "password" | b64dec }}
{{- else -}}
{{ randAlphaNum 32 }}
{{- end -}}
{{- end -}}
{{- end -}}
