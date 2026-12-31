#!/usr/bin/env bash
# Run in a disposable checkout. No fork code is executed here.
set -euo pipefail
read -r url branch revision target extra <<<"$REQUEST"
[[ -z $extra && $revision =~ ^[0-9a-f]{40}$ ]]
case "$target" in
    coreos/c9s) [[ $url == https://github.com/coreos/rhel-coreos-config.git && $branch == main ]] ;;
    okd/os-4.*) [[ $url == https://github.com/openshift/os.git && $target == okd/os-"${branch#release-}" ]] ;;
    rpms/*) [[ $url =~ ^https://gitlab.com/CentOS/cloud/rpms/(cri-o|cri-tools).git$ && $target == rpms/"${BASH_REMATCH[1]}"-el9-* ]] ;;
    *) exit 1 ;;
esac
git check-ref-format "refs/heads/$target"
git check-ref-format "refs/heads/$branch"
work="$RUNNER_TEMP/fork"
git init -q "$work"
cd "$work"
git config user.name 'OKD source maintenance'
git config user.email 'okd-os@users.noreply.github.com'
git remote add origin "$FORK_URL"
git fetch --no-tags "$url" "refs/heads/$branch"
upstream=$(git rev-parse FETCH_HEAD)
[[ $revision == "$upstream" ]] || { echo 'Source moved during hydration. Resolve again.' >&2; exit 1; }
# A maintained fork must have a reviewed seed. Never guess compatibility changes.
git fetch --no-tags origin "refs/heads/$target"
old=$(git rev-parse FETCH_HEAD)
marker=$(git log --first-parent --fixed-strings --grep="PATCH/$branch" -1 --format=%H "$old")
[[ -n $marker && $(git show -s --format=%s "$marker") == "PATCH/$branch" ]] ||
    { echo "Missing PATCH/$branch on $target" >&2; exit 1; }
base=$(git rev-parse "$marker^")
if [[ $base == "$revision" ]]; then
    git checkout -q --detach "$old"
else
    git merge-base --is-ancestor "$base" "$revision" ||
        { echo 'Upstream diverged. Refusing to roll back the fork.' >&2; exit 1; }
    git checkout -q --detach "$revision"
    git cherry-pick --keep-redundant-commits "$base..$old"
fi
if [[ $target == okd/os-* ]]; then
    # The secret contains the complete repository policy shared with the install test.
    python3 "$GITHUB_WORKSPACE/scripts/os-policy.py" build-node-image.sh
    if ! git diff --quiet -- build-node-image.sh packages-openshift.yaml; then
        git commit -m 'OKD: apply tested repo policy and preserve DNF history' -- build-node-image.sh packages-openshift.yaml
    fi
fi
head=$(git rev-parse HEAD)
{
    echo "target=$target"
    echo "old=$old"
    echo "work=$work"
    echo "head=$head"
    echo "base=$revision"
    echo "stage=staging/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT/$target"
} >>"$GITHUB_OUTPUT"
