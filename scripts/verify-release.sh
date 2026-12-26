#!/usr/bin/env bash
# Run from a trusted checkout. Arguments: extracted artifact directory, owner/repo, tag.
set -euo pipefail
root=${1:?Pass the extracted release directory}
repo=${2:?Pass the trusted GitHub owner/repo}
tag=${3:?Pass the approved release tag}
[[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ && "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9][A-Za-z0-9.-]*)?$ ]] || exit 1
signer=(--certificate-identity "https://github.com/$repo/.github/workflows/release.yml@refs/tags/$tag"
        --certificate-oidc-issuer https://token.actions.githubusercontent.com)
for name in release-values.yaml billing-only.yaml direct.yaml "lws-${tag#v}.tgz" lws-python.tar.gz lws-typescript.tar.gz; do
  file="$root/$name"
  if [[ ! -s "$file" || ! -s "$file.bundle" ]]; then
    echo "Missing artifact or signature for $name" >&2
    exit 1
  fi
  cosign verify-blob "${signer[@]}" --bundle "$file.bundle" "$file"
done
# Accept only the exact three SHA-pinned references emitted by release.yml.
repository=$(printf '%s' "$repo" | tr '[:upper:]' '[:lower:]')
for component in gateway worker console; do
  image=$(sed -n "s/^  $component: \"\(.*\)\"$/\1/p" "$root/release-values.yaml")
  prefix="ghcr.io/$repository/$component@sha256:"
  digest=${image#"$prefix"}
  if [[ "$image" != "$prefix$digest" || ! "$digest" =~ ^[a-f0-9]{64}$ ]]; then
    echo "Unexpected image reference for $component" >&2
    exit 1
  fi
  cosign verify "${signer[@]}" "$image" >/dev/null
  cosign verify-attestation "${signer[@]}" --type spdxjson "$image" >/dev/null
done
echo "Verified signed source archives, chart, profiles, images and SPDX attestations."
