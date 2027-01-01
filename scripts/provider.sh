#!/usr/bin/env bash
# Run in the pinned OpenShift checkout. These specs use Source0: %{name}.tar.gz
# and expect %setup to unpack a name-version directory.
set -euo pipefail
topdir="$GITHUB_WORKSPACE/rpmbuild"
mkdir -p "$topdir/SOURCES"
read -r name version source < <(rpmspec -q --srpm --qf '%{NAME} %{VERSION} %{SOURCE}\n' "$SPEC")
[[ $name == "$COMPONENT" && $source == "$name.tar.gz" ]]
git archive --prefix="$name-$version/" --format=tar.gz -o "$topdir/SOURCES/$source" HEAD

# rpmbuild extracts sources below the outer workspace checkout. Go's automatic
# VCS stamping would inspect that unrelated repository and fail (or record the
# wrong revision), so build with explicit version metadata only.
export GOFLAGS="${GOFLAGS:+$GOFLAGS }-buildvcs=false"

# The provider specs add the leading v themselves.
rpmbuild -bb "$SPEC" --define "_topdir $topdir" \
  --define "commit $SOURCE_SHA" --define "build_ldflags %{nil}" \
  --define "os_git_vars OS_GIT_VERSION='$version+${SOURCE_SHA:0:7}' OS_GIT_COMMIT='$SOURCE_SHA' OS_GIT_TREE_STATE='clean'"
