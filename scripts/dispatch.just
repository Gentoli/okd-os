set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

workspace := env("GITHUB_WORKSPACE", invocation_directory())
parent_state := env("RUNNER_TEMP", "/tmp") / "dispatch-parent"
commit_state := env("RUNNER_TEMP", "/tmp") / "dispatch-commit"
skip_state := env("RUNNER_TEMP", "/tmp") / "dispatch-skip"
head_state := env("RUNNER_TEMP", "/tmp") / "head"
key := if env("BUILD_MODE", "") == "release" { env("TARGET", "") } else { env("BUILD_MODE", "") + "-" + env("TARGET", "") }
branch := "refs/heads/rendered/" + key

run: prepare publish push

[working-directory(workspace)]
prepare:
    gh auth setup-git
    rm -f "{{ parent_state }}" "{{ commit_state }}" "{{ skip_state }}"
    parent=
    if git ls-remote --exit-code --heads origin "{{ branch }}" > "{{ head_state }}"; then
        git fetch --no-tags origin "{{ branch }}"
        parent=$(git rev-parse FETCH_HEAD)
    elif [[ $? != 2 ]]; then
        exit 1
    fi
    # Don't let an old scan replace a newer graph after a slow rebase.
    current=$(gh api "repos/$GITHUB_REPOSITORY/commits/$GITHUB_REF_NAME" --jq '.sha')
    [[ $current == "$GITHUB_SHA" ]] || { echo "Default branch advanced. Hydrate again." >&2; exit 1; }
    printf '%s' "$parent" > "{{ parent_state }}"

[working-directory(workspace)]
publish:
    parent=$(<"{{ parent_state }}")
    commit=$(just stage run "$parent")
    if [[ $commit == "$parent" && "$FORCE" != true && "$BUILD_MODE" == release ]]; then
        sudo apt-get update && sudo apt-get install -y skopeo
        printf '%s' "$REGISTRY_TOKEN" | skopeo login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
        current_pair=true
        pair=
        for name in stream-coreos driver-toolkit; do
            labels=$(skopeo inspect --no-tags --retry-times 3 \
                --format '{{{{index .Labels "org.opencontainers.image.revision"}}|{{{{index .Labels "pw.dos.okd.pair"}}' \
                "docker://ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/$name:$TARGET") || labels=
            revision=
            image_pair=
            if [[ $labels == *"|"* ]]; then
                revision=${labels%%|*}
                image_pair=${labels#*|}
            fi
            if [[ $revision != "$commit" || -z $image_pair ]]; then
                current_pair=false
            fi
            if [[ -z $pair ]]; then
                pair=$image_pair
            elif [[ $image_pair != "$pair" ]]; then
                current_pair=false
            fi
        done
        if [[ $current_pair == true && -n $pair ]]; then
            echo "Both $TARGET tags already use $commit" >> "$GITHUB_STEP_SUMMARY"
            : > "{{ skip_state }}"
            exit 0
        fi
    fi
    printf '%s' "$commit" > "{{ commit_state }}"

[working-directory(workspace)]
push:
    if [[ -e "{{ skip_state }}" ]]; then
        exit 0
    fi
    parent=$(<"{{ parent_state }}")
    commit=$(<"{{ commit_state }}")
    if [[ $commit == $parent ]]; then
        tree=$(git rev-parse "$commit^{tree}")
        commit=$(git -c user.name='OKD pipeline' -c user.email='okd-os@users.noreply.github.com' \
            commit-tree "$tree" -p "$parent" -m "Hydrate $TARGET from $GITHUB_SHA")
    fi
    git push origin "$commit:{{ branch }}"
    echo "Pushed rendered/{{ key }} at [$commit]($GITHUB_SERVER_URL/$GITHUB_REPOSITORY/tree/$commit)" >> "$GITHUB_STEP_SUMMARY"
