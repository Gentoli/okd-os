#!/usr/bin/env bash
# Run in the pinned OpenShift checkout. These specs use Source0: %{name}.tar.gz
# and expect %setup to unpack a name-version directory.
set -euo pipefail
topdir="$GITHUB_WORKSPACE/rpmbuild"
mkdir -p "$topdir/SOURCES"
read -r name version source < <(rpmspec -q --srpm --qf '%{NAME} %{VERSION} %{SOURCE}\n' "$SPEC")
[[ $name == "$COMPONENT" && $source == "$name.tar.gz" ]]
git archive --prefix="$name-$version/" --format=tar.gz -o "$topdir/SOURCES/$source" HEAD

# The provider specs add the leading v themselves.
rpmbuild -bb "$SPEC" --define "_topdir $topdir" \
  --define "commit $SOURCE_SHA" --define "build_ldflags %{nil}" \
  --define "os_git_vars OS_GIT_VERSION='$version+${SOURCE_SHA:0:7}' OS_GIT_COMMIT='$SOURCE_SHA' OS_GIT_TREE_STATE='clean'"
