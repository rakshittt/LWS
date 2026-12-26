{{- define "lws.name" -}}
{{- if gt (len .Release.Name) 28 -}}
{{- printf "%s-%s" (trunc 19 .Release.Name | trimSuffix "-") (sha256sum .Release.Name | trunc 8) -}}
{{- else -}}
{{- .Release.Name -}}
{{- end -}}
{{- end -}}

{{- define "lws.selector" -}}
app.kubernetes.io/name: lws
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "lws.image" -}}
{{- $ref := required (printf "set images.%s to the image reference" .component) (index .root.Values.images .component) -}}
{{- if and (not .root.Values.development.allowUnpinnedImages) (not (regexMatch `^.+@sha256:[a-f0-9]{64}$` $ref)) -}}
{{- fail (printf "images.%s must include a sha256 digest" .component) -}}
{{- end -}}
{{- $ref | quote -}}
{{- end -}}

{{- define "lws.podSecurity" -}}
automountServiceAccountToken: false
securityContext:
  runAsNonRoot: true
  runAsUser: 65532
  runAsGroup: 65532
  fsGroup: 65532
  fsGroupChangePolicy: OnRootMismatch
  seccompProfile:
    type: RuntimeDefault
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.nodeSelector }}
nodeSelector: {{ toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "lws.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: [ALL]
{{- end -}}
