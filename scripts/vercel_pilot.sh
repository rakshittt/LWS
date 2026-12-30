#!/usr/bin/env bash
# Package only the web app. Never import the checkout's .env or ship the repository.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
root=$PWD
mode=${1:---check}
stage=$(mktemp -d "${TMPDIR:-/tmp}/lws-vercel.XXXXXXXX")
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$stage"' EXIT
export VERCEL_TELEMETRY_DISABLED=1
vc=${VERCEL_CLI:-vercel}
[[ $("$vc" --version | tail -1) == 69.10.0 ]] || { echo 'Use vercel@69.10.0' >&2; exit 1; }
cp vercel.json pyproject.toml uv.lock "$stage/"
python3 - "$stage" <<'PY'
from pathlib import Path
import shutil
import sys
for name in ("lws", "prices", "sdks"):
    shutil.copytree(name, Path(sys.argv[1]) / name,
                    ignore=shutil.ignore_patterns("__pycache__", "test_*.py", ".env*", "*.pyc"))
PY
cd "$stage"
case "$mode" in
  --check)
    unset VERCEL_ORG_ID VERCEL_PROJECT_ID VERCEL_TOKEN
    mkdir .vercel
    # Offline project metadata for a local preview. Never link or publish this fixture.
    printf '%s\n' '{"projectId":"prj_localfixture","orgId":"team_localfixture","projectName":"lws-local","settings":{"nodeVersion":"24.x","rootDirectory":null,"createdAt":1766000000000}}' > .vercel/project.json
    "$vc" build --standalone
    ;;
  --publish)
    [[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REF:-} == refs/tags/v* ]] || exit 1
    : "${VERCEL_ORG_ID:?}" "${VERCEL_PROJECT_ID:?}" "${VERCEL_TOKEN:?}"
    "$vc" pull --yes --environment=production --token "$VERCEL_TOKEN"
    "$vc" build --prod --standalone
    ;;
  *) exit 2 ;;
esac
python3 "$root/scripts/check_vercel.py" .vercel/output
if [[ $mode == --publish ]]; then
    "$vc" deploy --prebuilt --prod --token "$VERCEL_TOKEN"
fi
