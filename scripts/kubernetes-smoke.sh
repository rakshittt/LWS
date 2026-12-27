#!/usr/bin/env bash
set -euo pipefail

# This drill creates disposable resources in the CI kind cluster only.
context=kind-lws-ci
namespace=lws-ci
chart=deploy/helm/lws
values=testdata/kubernetes/values.yaml
scratch=$(mktemp -d)
port_forward_pid=
trap 'if [[ -n "$port_forward_pid" ]]; then kill "$port_forward_pid" 2>/dev/null || true; fi; rm -rf "$scratch"' EXIT

kube() { kubectl --context "$context" -n "$namespace" "$@"; }
pg() { kube exec deployment/pg -- psql -v ON_ERROR_STOP=1 -U lws -d lws "$@"; }
wait_for_count() {
  local expected=$1
  for _ in {1..60}; do
    if [[ $(pg -Atc 'SELECT count(*) FROM requests') == "$expected" ]]; then return; fi
    sleep 1
  done
  echo "Expected $expected requests in the disposable ledger" >&2
  exit 1
}

if helm template lws "$chart" -f "$values" --set development.allowUnpinnedImages=false >/dev/null 2>&1; then
  echo "Expected mutable images to be rejected" >&2
  exit 1
fi
helm lint "$chart" -f "$values" \
  --set billing.openai.enabled=true,billing.openai.existingSecret=ci-openai \
  --set billing.anthropic.enabled=true,billing.anthropic.existingSecret=ci-anthropic \
  --set monitoring.serviceMonitor.enabled=true,monitoring.prometheusRule.enabled=true
kind load docker-image --name lws-ci lws-gateway:ci lws-worker:ci lws-console:ci
kube create namespace "$namespace"
kube create deployment pg --image=postgres:17.12-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73
kube set env deployment/pg POSTGRES_USER=lws POSTGRES_DB=lws POSTGRES_PASSWORD=fixture-db
kube expose deployment pg --port=5432 --target-port=5432
kube create deployment redis --image=redis:8.10.3-alpine@sha256:7958cfbb9d152f87dadfbc89f1b0b15938f0b81ff8982feb327476f4911935c3
kube expose deployment redis --port=6379 --target-port=6379
kube create configmap mock-provider --from-file=testdata/kubernetes/mock_provider.py
kube apply -f - <<'YAML'
apiVersion: apps/v1
kind: Deployment
metadata: {name: mock-provider}
spec:
  selector:
    matchLabels: {app: mock-provider}
  template:
    metadata:
      labels: {app: mock-provider}
    spec:
      containers:
        - name: mock
          image: lws-worker:ci
          imagePullPolicy: Never
          command: [python, /fixture/mock_provider.py]
          volumeMounts:
            - {name: mock, mountPath: /fixture, readOnly: true}
      volumes:
        - name: mock
          configMap: {name: mock-provider}
YAML
kube expose deployment mock-provider --port=8000 --target-port=8000
for deployment in pg redis mock-provider; do
  kube rollout status "deployment/$deployment" --timeout=180s
done
for _ in {1..30}; do
  if pg -Atc 'SELECT 1' > /dev/null 2>&1; then break; fi
  sleep 1
done
pg -Atc 'SELECT 1' > /dev/null

database=postgresql://lws:fixture-db@pg:5432/lws
kube create secret generic ci-gateway --from-literal=GW_API_KEY=fixture-gateway \
  --from-literal=OPENAI_API_KEY=fixture-provider --from-literal=GW_OPENAI_URL=http://mock-provider:8000 \
  --from-literal=GW_METRICS_TOKEN=fixture-metrics --from-literal=GW_REDIS_URL=redis://redis:6379/0
kube create secret generic ci-writer --from-literal="DATABASE_URL=$database?application_name=lws-writer" \
  --from-literal=GW_REDIS_URL=redis://redis:6379/0
kube create secret generic ci-console --from-literal="LWS_DASHBOARD_DATABASE_URL=$database" \
  --from-literal="LWS_BILLING_DATABASE_URL=$database" \
  --from-literal=LWS_DASHBOARD_PROXY_TOKEN=fixture-identity-proxy-token-32-characters
kube create secret generic ci-migrate --from-literal="DATABASE_URL=$database"

deploy() { helm upgrade --install lws "$chart" -f "$values" --kube-context "$context" --namespace "$namespace" --wait --timeout 5m; }
deploy
# Linux can inherit the setgid bit from an fsGroup volume. Check the access bits.
kube exec lws-gateway-0 -- sh -ec 'case "$(stat -c %a "$GW_SPOOL_DIR")" in 700|2700) ;; *) exit 1 ;; esac'
kube port-forward svc/lws-gateway 18080:8080 > "$scratch/forward.log" 2>&1 &
port_forward_pid=$!
curl -fsS --retry 10 --retry-connrefused http://127.0.0.1:18080/readyz

send_call() {
  curl -fsS --max-time 10 http://127.0.0.1:18080/v1/responses \
    -H 'Authorization: Bearer fixture-gateway' -H 'Content-Type: application/json' \
    -d '{"model":"gpt-5.4-mini","input":"synthetic","max_output_tokens":4}' >/dev/null
}
send_call
wait_for_count 1

# Simulate loss of Postgres connectivity while keeping the test database intact.
kube patch service pg -p '{"spec":{"selector":{"app":"offline"}}}'
pg -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = 'lws-writer'" >/dev/null
kube wait --for=condition=Ready=false pod -l app.kubernetes.io/component=writer --timeout=30s
send_call
kube patch service pg -p '{"spec":{"selector":{"app":"pg"}}}'
kube wait --for=condition=Ready=true pod -l app.kubernetes.io/component=writer --timeout=60s
wait_for_count 2

# The gateway still serves calls and replays its spool when Redis returns.
kube scale deployment/redis --replicas=0
kube wait --for=delete pod -l app=redis --timeout=60s
send_call
curl -fsS -H 'Authorization: Bearer fixture-metrics' http://127.0.0.1:18080/metrics > "$scratch/outage-metrics"
grep -qx 'lws_ledger_stream_available 0' "$scratch/outage-metrics"
kube scale deployment/redis --replicas=1
kube rollout status deployment/redis --timeout=60s
wait_for_count 3
curl -fsS -H 'Authorization: Bearer fixture-metrics' http://127.0.0.1:18080/metrics > "$scratch/recovered-metrics"
grep -qx 'lws_gateway_forward_started_total 3' "$scratch/recovered-metrics"
grep -qx 'lws_gateway_forward_finished_total 3' "$scratch/recovered-metrics"
grep -qx 'lws_gateway_delivery_dropped_total 0' "$scratch/recovered-metrics"
[[ $(pg -Atc "SELECT count(*) FROM requests WHERE recorded_at <= finished_at + interval '5 minutes'") == 3 ]]

deploy
wait_for_count 3
kube exec deployment/pg -- pg_dump -U lws -Fc lws > "$scratch/ledger.dump"
kube exec deployment/pg -- createdb -U lws lws_restore
kube exec -i deployment/pg -- pg_restore -U lws --exit-on-error --no-owner --no-privileges -d lws_restore < "$scratch/ledger.dump"
[[ $(kube exec deployment/pg -- psql -U lws -d lws_restore -Atc 'SELECT count(*) FROM requests') == 3 ]]

# Replace the legacy gateway with the billing profile, then enable reporting.
pilot() {
  helm upgrade lws "$chart" --reset-values -f "$values" -f "deploy/helm/$1.yaml" \
    --set reporting.existingSecret=ci-collector,corrections.enabled=true,corrections.existingSecret=ci-preview \
    --kube-context "$context" --namespace "$namespace" --wait --timeout 5m
  [[ -z "$(kube get service/lws-gateway --ignore-not-found -o name)" ]]
}
kube create secret generic ci-preview --from-literal="LWS_FINANCE_DATABASE_URL=$database"
kube create secret generic ci-collector --from-literal=GW_REDIS_URL=redis://redis:6379/0 \
  --from-literal='LWS_FEEDS_JSON=[{"id":"fixture-feed","project_id":"rehearsal","provider":"openai","scope_id":"proj_fixture","sha256":"0160784b83d024dde78cc4d73ca22ac2280756049e1ea4e80c8b01e3d593d163"}]'
kube create configmap fixture-proxy --from-file=testdata/pilot/proxy.py
kube apply -f - <<'YAML'
apiVersion: apps/v1
kind: Deployment
metadata: {name: identity}
spec:
  selector:
    matchLabels: {app: identity}
  template:
    metadata:
      labels: {app: identity}
    spec:
      automountServiceAccountToken: false
      containers:
        - name: proxy
          image: lws-worker:ci
          imagePullPolicy: Never
          command: [python, /fixture/proxy.py]
          env:
            - {name: FIXTURE_CONSOLE, value: lws-console}
            - name: LWS_DASHBOARD_PROXY_TOKEN
              valueFrom:
                secretKeyRef: {name: ci-console, key: LWS_DASHBOARD_PROXY_TOKEN}
          volumeMounts:
            - {name: fixture, mountPath: /fixture, readOnly: true}
      volumes:
        - name: fixture
          configMap: {name: fixture-proxy}
YAML
kube expose deployment identity --port=8089 --target-port=8089
kube rollout status deployment/identity --timeout=60s
kube patch deployment mock-provider -p '{"spec":{"template":{"metadata":{"labels":{"lws.local/report-to":"lws"}}}}}'
kube rollout status deployment/mock-provider --timeout=60s
pilot billing-only
kube exec -i deployment/pg -- psql -U lws -v ON_ERROR_STOP=1 -d lws < testdata/pilot/setup.sql
kube exec -i deployment/mock-provider -- python - billing-only kind < testdata/pilot/check.py
kube exec -i deployment/pg -- psql -U lws -v ON_ERROR_STOP=1 -d lws < testdata/pilot/direct.sql
pilot direct
kube exec -i deployment/mock-provider -- python - direct kind < testdata/pilot/check.py
wait_for_count 4
pilot direct
wait_for_count 4
kube create job --from=cronjob/lws-preview preview-test
kube wait --for=condition=complete job/preview-test --timeout=60s
pilot billing-only
[[ -z "$(kube get service/lws-collector --ignore-not-found -o name)" ]]
kube exec -i deployment/mock-provider -- python - disabled kind < testdata/pilot/check.py
wait_for_count 4
