#!/usr/bin/env bash
set -euo pipefail
# The REST API returns recent releases first. Stop on the first page with a stable match.
version=$1
for page in {1..20}; do
    releases=$(gh api "repos/okd-project/okd/releases?per_page=100&page=$page")
    release=$(jq -c --arg v "$version." '
        [.[] | select(.draft == false and .prerelease == false)
         | select(.tag_name | startswith($v) and test("^4\\.[0-9]+\\.[0-9]+-okd-scos\\.[0-9]+$"))]
         | max_by(.published_at) // empty' <<<"$releases")
    [[ -z $release ]] || break
    [[ $(jq length <<<"$releases") == 100 ]] || break
done
[[ -n $release ]] || { echo "No stable OKD $version release" >&2; exit 1; }
tag=$(jq -er .tag_name <<<"$release")
payload=$(jq -er '.body | capture("Pull From:\\s*(?<image>\\S+)").image' <<<"$release")
[[ $payload =~ ^quay.io/okd/scos-release@sha256:[a-f0-9]{64}$ ]]
revision=$(gh api "repos/okd-project/okd/commits/$tag" --jq .sha)
# Inspect one payload document. A failed pull must never select the fallback path.
release_info=$(oc adm release info -o json "$payload")
component() {
    jq -r --arg name "$1" '.references.spec.tags[] | select(.name == $name) | .from.name' <<<"$release_info"
}
stream() {
    [[ $1 =~ ^quay.io/okd/[a-z0-9._/-]+@sha256:[a-f0-9]{64}$ ]]
    skopeo inspect --no-tags "docker://$1" | jq -r '.Labels["com.coreos.stream"] // ""'
}
node=$(component stream-coreos)
dtk=$(component driver-toolkit)
node_stream=
dtk_stream=
if [[ -n $node ]]; then
    node_stream=$(stream "$node")
    [[ -n $node_stream ]] || { echo 'Missing node stream label' >&2; exit 1; }
fi
if [[ -n $dtk ]]; then dtk_stream=$(stream "$dtk"); fi
printf 'RELEASE_TAG=%s\nRELEASE_SHA=%s\nPAYLOAD=%s\n' "$tag" "$revision" "$payload"
printf 'UPSTREAM=%s\nNODE_STREAM=%s\nTOOLKIT=%s\nDTK_STREAM=%s\n' "$node" "$node_stream" "$dtk" "$dtk_stream"
