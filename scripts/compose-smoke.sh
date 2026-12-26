#!/usr/bin/env bash
set -euo pipefail

# CI-only throwaway database, no implicit environment file or external network.
project="lws-test-${GITHUB_RUN_ID:-$$}"
compose() {
  docker compose --project-directory . --env-file /dev/null -p "$project" -f deploy/compose/compose.pilot.yaml --profile "$profile" "$@"
}
for profile in billing-only direct; do
  trap 'compose down --volumes' EXIT
  compose config --quiet
  compose up --no-build -d
  compose exec -T identity python /fixture/check.py "$profile"
  if [[ "$profile" == direct ]]; then
    compose stop collector
    compose exec -T identity python /fixture/check.py disabled
  fi
  compose down --volumes
  trap - EXIT
done
