#!/usr/bin/env bash
set -euo pipefail
platform=${PLATFORM:-both}
revision=$(jq -r .gerbilRevision tools/toolchain/profile.json)
[[ -z "${UPSTREAM_REF:-}" || "$UPSTREAM_REF" == "$revision" ]] || exit 1
commit=$(git rev-parse HEAD)
source_run=${SOURCE_RUN:-}
[[ "$source_run" =~ ^[0-9]+$ ]] || {
  echo "Release requires a verified passing main CI run ID (SOURCE_RUN)" >&2
  exit 1
}
gh api "repos/${GITHUB_REPOSITORY:?}/actions/runs/$source_run" \
  --jq '{head_sha,head_branch,conclusion,name,event}' | \
  jq -e --arg sha "$commit" '.head_sha == $sha and .head_branch == "main" and
    .conclusion == "success" and .name == "CI" and .event == "push"' >/dev/null
matrix=$(jq -cn --arg platform "$platform" \
  '{include:[{platform:"linux-x86_64",runner:"ubuntu-latest",os:"Linux"},
             {platform:"darwin-aarch64",runner:"ubuntu-latest",os:"macOS"}] |
    map(select($platform == "both" or .platform == $platform))}')
[[ $(jq '.include|length' <<< "$matrix") -gt 0 ]] || exit 1
printf 'matrix=%s\ncommit=%s\nsource_run=%s\n' "$matrix" "$commit" "$source_run" >> "${GITHUB_OUTPUT:?}"
