{{- define "scraper.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "scraper.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "scraper.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "scraper.labels" -}}
app.kubernetes.io/name: {{ include "scraper.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "scraper.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag }}
{{- end -}}

{{- define "scraper.workerStream" -}}
{{ printf "%s:%s" .root.Values.redis.streams.taskPrefix .parserType }}
{{- end -}}

{{- define "scraper.validateRuntimeDefaults" -}}
{{- $defaults := .Values.workerDefaults -}}
{{- $leaseSeconds := float64 $defaults.taskLeaseRenewIntervalSeconds -}}
{{- $timeoutSeconds := float64 $defaults.taskTimeoutSeconds -}}
{{- $reclaimMilliseconds := float64 $defaults.pendingReclaimMinIdleMs -}}
{{- if ge $leaseSeconds $timeoutSeconds -}}
{{- fail "workerDefaults.taskLeaseRenewIntervalSeconds должен быть меньше workerDefaults.taskTimeoutSeconds" -}}
{{- end -}}
{{- if ge (mulf $timeoutSeconds 1000.0) $reclaimMilliseconds -}}
{{- fail "workerDefaults.taskTimeoutSeconds должен быть меньше workerDefaults.pendingReclaimMinIdleMs" -}}
{{- end -}}
{{- if ge (mulf $leaseSeconds 1000.0) $reclaimMilliseconds -}}
{{- fail "workerDefaults.taskLeaseRenewIntervalSeconds должен быть меньше workerDefaults.pendingReclaimMinIdleMs" -}}
{{- end -}}
{{- end -}}

{{- define "scraper.validateBaseSecurity" -}}
{{- $container := .Values.containerSecurityContext -}}
{{- $pod := .Values.podSecurityContext -}}
{{- if not (eq (get $container "allowPrivilegeEscalation") false) -}}
{{- fail "containerSecurityContext.allowPrivilegeEscalation обязан оставаться false" -}}
{{- end -}}
{{- if not (eq (get $container "privileged") false) -}}
{{- fail "containerSecurityContext.privileged обязан оставаться false" -}}
{{- end -}}
{{- if not (eq (get $container "readOnlyRootFilesystem") true) -}}
{{- fail "containerSecurityContext.readOnlyRootFilesystem обязан оставаться true" -}}
{{- end -}}
{{- if not (eq (get $container "runAsNonRoot") true) -}}
{{- fail "базовый containerSecurityContext.runAsNonRoot обязан оставаться true" -}}
{{- end -}}
{{- $dropped := dig "capabilities" "drop" (list) $container -}}
{{- if not (has "ALL" $dropped) -}}
{{- fail "containerSecurityContext.capabilities.drop обязан содержать ALL" -}}
{{- end -}}
{{- $added := dig "capabilities" "add" (list) $container -}}
{{- if gt (len $added) 0 -}}
{{- fail "базовый containerSecurityContext не может добавлять Linux capabilities" -}}
{{- end -}}
{{- if not (eq (get $pod "runAsNonRoot") true) -}}
{{- fail "базовый podSecurityContext.runAsNonRoot обязан оставаться true" -}}
{{- end -}}
{{- if ne (dig "seccompProfile" "type" "" $pod) "RuntimeDefault" -}}
{{- fail "podSecurityContext.seccompProfile.type обязан быть RuntimeDefault" -}}
{{- end -}}
{{- end -}}
