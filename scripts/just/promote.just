set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

run:
    [[ $GITHUB_REF == "refs/heads/rendered/$TARGET" ]]
    latest=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/rendered/$TARGET" --jq '.object.sha')
    [[ $latest == "$GITHUB_SHA" ]] || { echo 'Superseded plan' >&2; exit 1; }
    printf '%s' "$GH_TOKEN" | skopeo login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
    for image in "$NODE" "$DTK"; do
        [[ $image == "$REGISTRY/"*@sha256:* ]]
        skopeo copy --preserve-digests "docker://$image" "docker://${image%@*}:$TARGET"
        echo "$image" >> "$GITHUB_STEP_SUMMARY"
    done
