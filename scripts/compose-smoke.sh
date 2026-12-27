#!/usr/bin/env bash
set -euo pipefail

# CI-only throwaway database, no implicit environment file or external network.
project="lws-test-${GITHUB_RUN_ID:-$$}"
compose() {
  # Keep the Compose file's directory as the base for ../../testdata and the build context.
  docker compose --env-file /dev/null -p "$project" -f deploy/compose/compose.pilot.yaml --profile "$profile" "$@"
}
for profile in billing-only direct; do
  trap 'compose down --volumes' EXIT
  compose config --format json | jq -e --arg root "$PWD" '
    .services.migrate.build.context == $root and
    any(.services.migrate.volumes[]; .target == "/fixture" and .source == ($root + "/testdata/pilot") and .read_only)
  ' >/dev/null || { echo "Invalid pilot build or fixture path for $profile" >&2; exit 1; }
  compose up --no-build -d
  compose exec -T identity python /fixture/check.py "$profile"
  if [[ "$profile" == direct ]]; then
    compose stop collector
    compose exec -T identity python /fixture/check.py disabled
  fi
  compose down --volumes
  trap - EXIT
done
