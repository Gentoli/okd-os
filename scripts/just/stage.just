set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

# Create a sibling commit with no checkout or mutation of the caller's index.
run $parent='':
    sandbox=$(mktemp -d)
    export GIT_INDEX_FILE="$sandbox/index"
    git read-tree --empty
    git add -f -- Dockerfile Dockerfile.dtk justfile scripts/just/{check-kernel,image,install,kola,promote,provider,sig}.just scripts/{provenance,repository,versions}.py
    oid=$(git hash-object -w out/build.yaml)
    git update-index --add --cacheinfo "100644,$oid,.github/workflows/build.yaml"
    tree=$(git write-tree)
    parents=()
    if [[ -n $parent ]]; then
        if [[ $(git rev-parse "$parent^{tree}") == "$tree" ]]; then
            echo "$parent"
            exit 0
        fi
        parents=(-p "$parent")
    fi
    git -c user.name='OKD pipeline' -c user.email='okd-os@users.noreply.github.com' commit-tree "$tree" "${parents[@]}" -m "Hydrate $TARGET from $GITHUB_SHA"
