#!/usr/bin/env bash
set -euo pipefail
gh auth setup-git
key=$TARGET
if [[ $BUILD_MODE != release ]]; then key="$BUILD_MODE-$TARGET"; fi
branch="refs/heads/rendered/$key"
parent=
if git ls-remote --exit-code --heads origin "$branch" > "$RUNNER_TEMP/head"; then
    git fetch --no-tags origin "$branch"
    parent=$(git rev-parse FETCH_HEAD)
elif [[ $? != 2 ]]; then
    exit 1
fi
# Don't let an old scan replace a newer graph after a slow rebase.
current=$(gh api "repos/$GITHUB_REPOSITORY/commits/$GITHUB_REF_NAME" --jq '.sha')
[[ $current == "$GITHUB_SHA" ]] || { echo "Default branch advanced. Hydrate again." >&2; exit 1; }
commit=$(bash scripts/stage.sh "$parent")
if [[ $commit == "$parent" && $FORCE != true && $BUILD_MODE == release ]]; then
    sudo apt-get update && sudo apt-get install -y skopeo
    printf '%s' "$REGISTRY_TOKEN" | skopeo login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
    current_pair=true
    for name in stream-coreos driver-toolkit; do
        revision=$(skopeo inspect --no-tags --format '{{index .Labels "org.opencontainers.image.revision"}}' \
            "docker://ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/$name:$TARGET") || revision=
        if [[ $revision != "$commit" ]]; then current_pair=false; fi
    done
    if [[ $current_pair == true ]]; then
        echo "Both $TARGET tags already use $commit" >> "$GITHUB_STEP_SUMMARY"
        exit 0
    fi
fi
if [[ $commit == "$parent" ]]; then
    tree=$(git rev-parse "$commit^{tree}")
    commit=$(git -c user.name='OKD pipeline' -c user.email='okd-os@users.noreply.github.com' \
        commit-tree "$tree" -p "$parent" -m "Hydrate $TARGET from $GITHUB_SHA")
fi
git push origin "$commit:$branch"
echo "Pushed rendered/$key at [$commit]($GITHUB_SERVER_URL/$GITHUB_REPOSITORY/tree/$commit)" >> "$GITHUB_STEP_SUMMARY"
