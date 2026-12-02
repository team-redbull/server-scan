{{- /* Emit "true" or nothing: a bare `and` returns the string "false", which every Helm `if` reads as truthy. */ -}}
{{- define "serverScan.composeMongoUri" -}}
{{- if and .Values.mongodb.enabled (not .Values.mongodb.auth.existingSecret) -}}true{{- end -}}
{{- end -}}

{{- define "serverScan.composeRedisUri" -}}
{{- if and .Values.redis.enabled (not .Values.redis.auth.existingSecret) -}}true{{- end -}}
{{- end -}}

{{- define "serverScan.mongoSecret" -}}
{{- if include "serverScan.composeMongoUri" . -}}
{{ .Release.Name }}-bundled-db
{{- else -}}
{{ .Values.db.secretName }}
{{- end -}}
{{- end -}}

{{- define "serverScan.redisSecret" -}}
{{- if include "serverScan.composeRedisUri" . -}}
{{ .Release.Name }}-bundled-db
{{- else -}}
{{ .Values.db.secretName }}
{{- end -}}
{{- end -}}

{{- /* The API and both prune CronJobs. The prunes need the cursor secret too, or Settings refuses to start. */ -}}
{{- define "serverScan.dbEnv" -}}
- name: INVENTORY_MONGO_URI
  valueFrom:
    secretKeyRef:
      name: {{ include "serverScan.mongoSecret" . }}
      key: mongo-uri
- name: INVENTORY_REDIS_URI
  valueFrom:
    secretKeyRef:
      name: {{ include "serverScan.redisSecret" . }}
      key: redis-uri
{{- if or .Values.backend.cursorSecret .Values.backend.existingCursorSecret }}
- name: INVENTORY_CURSOR_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ .Values.backend.existingCursorSecret | default (printf "%s-cursor-secret" .Release.Name) }}
      key: cursor-secret
{{- end }}
{{- include "serverScan.warrantyEnv" . | nindent 0 }}
{{- end -}}

{{- /* Blank tag means the chart's appVersion. Never `latest` — see deploy/README.md. */ -}}
{{- define "serverScan.apiImage" -}}
{{ .Values.backend.image.repository }}:{{ .Values.backend.image.tag | default .Chart.AppVersion }}
{{- end -}}

{{- define "serverScan.frontendImage" -}}
{{ .Values.frontend.image.repository }}:{{ .Values.frontend.image.tag | default .Chart.AppVersion }}
{{- end -}}

{{- /*
`GET /servers/available`'s per-manager recheck timeouts, `TYPE:seconds,...`, from `recheck.timeouts`
(ADR-0032). A type the map lacks keeps the shared 15 s default. A values file with no `recheck`
block at all (the platform repo's, until it adds one) gets values.yaml's defaults, not nothing.
*/ -}}
{{- define "serverScan.recheckTimeouts" -}}
{{- $t := dict "UCS_CENTRAL" 240 "INTERSIGHT" 10 -}}
{{- if kindIs "map" .Values.recheck }}{{- $t = .Values.recheck.timeouts | default dict }}{{- end -}}
{{- $parts := list -}}
{{- range $type, $seconds := $t }}{{- $parts = append $parts (printf "%s:%v" $type $seconds) }}{{- end -}}
{{- join "," $parts -}}
{{- end -}}

{{- /* The operator's warranty collection (ADR-0070). Every key is optional: the platform repo's values.yaml may lack `warranty`. No URI = warranty off. */ -}}
{{- define "serverScan.warrantyEnv" -}}
{{- $w := .Values.warranty | default dict -}}
{{- if or $w.mongoUri $w.existingSecret }}
- name: INVENTORY_WARRANTY_MONGO_URI
  valueFrom:
    secretKeyRef:
      name: {{ $w.existingSecret | default (printf "%s-warranty-db" .Release.Name) }}
      key: {{ $w.existingSecretKey | default "mongo-uri" }}
{{- end }}
- name: INVENTORY_WARRANTY_DATABASE
  value: {{ $w.database | default "MongoDB-Nitur" | quote }}
- name: INVENTORY_WARRANTY_COLLECTION
  value: {{ $w.collection | default "warranty-excel-new" | quote }}
- name: INVENTORY_WARRANTY_EXPIRING_DAYS
  value: {{ ternary $w.expiringDays 90 (hasKey $w "expiringDays") | quote }}
{{- end -}}

{{- /* The aci-map CronJob's live-editable knobs as JSON, variable name -> value. One place for the ConfigMap and the CronJob env. A key absent from the platform repo's values falls back to the built-in default. */}}
{{- define "serverScan.aciTuning" -}}
{{- $aci := .Values.aci | default dict -}}
{{- $waits := ternary $aci.rateLimitWaitsSeconds (list 70 300 600) (hasKey $aci "rateLimitWaitsSeconds") -}}
{{- dict
  "INVENTORY_ACI_CACHED_SERVER_CONCURRENCY" (ternary $aci.cachedServerConcurrency 4 (hasKey $aci "cachedServerConcurrency") | toString)
  "INVENTORY_ACI_INTERFACE_CONCURRENCY" (ternary $aci.interfaceConcurrency 4 (hasKey $aci "interfaceConcurrency") | toString)
  "INVENTORY_ACI_RATE_LIMIT_WAITS_SECONDS" (join "," ($waits | toStrings))
  "INVENTORY_ACI_PORT_ERROR_GRACE_SECONDS" (ternary $aci.portErrorGraceSeconds 1800 (hasKey $aci "portErrorGraceSeconds") | toString)
  "INVENTORY_ACI_WRITE_ATTEMPTS" (ternary $aci.writeAttempts 3 (hasKey $aci "writeAttempts") | toString)
  "INVENTORY_ACI_CREDENTIAL_RELOAD_SECONDS" (ternary $aci.credentialReloadSeconds 60 (hasKey $aci "credentialReloadSeconds") | toString)
  "INVENTORY_ACI_MAX_BAD_LOGINS" (ternary $aci.maxBadLogins 3 (hasKey $aci "maxBadLogins") | toString)
  "INVENTORY_ACI_BCS_TIMEOUT_SECONDS" (ternary $aci.bcsTimeoutSeconds 30 (hasKey $aci "bcsTimeoutSeconds") | toString)
  | toJson -}}
{{- end }}
