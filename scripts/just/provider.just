set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

topdir := env("GITHUB_WORKSPACE", "") / "rpmbuild"

# Run in the pinned OpenShift checkout. These specs use Source0: %{name}.tar.gz
# and expect %setup to unpack a name-version directory.
build: sources rpmbuild

# Validate the spec's Source0 and archive HEAD into the RPM source directory.
sources:
    mkdir -p "{{ topdir }}/SOURCES"
    read -r name version source < <(rpmspec -q --srpm --qf '%{NAME} %{VERSION} %{SOURCE}\n' "$SPEC")
    [[ $name == "$COMPONENT" && $source == "$name.tar.gz" ]]
    git archive --prefix="$name-$version/" --format=tar.gz -o "{{ topdir }}/SOURCES/$source" HEAD

# Build the provider RPM from the archived sources.
rpmbuild $GOFLAGS=(if env("GOFLAGS", "") == "" { "-buildvcs=false" } else { env("GOFLAGS") + " -buildvcs=false" }):
    build_dir=$(mktemp -d)
    trap 'rm -rf "$build_dir"' EXIT

    # Dependencies run in separate shells; re-read the spec for the version define.
    read -r name version source < <(rpmspec -q --srpm --qf '%{NAME} %{VERSION} %{SOURCE}\n' "$SPEC")

    # Keep Go's automatic VCS stamping away from the outer workspace checkout: it
    # would inspect that unrelated repository and fail (or record the wrong
    # revision). Build outside the checkout and disable stamping for specs that
    # preserve GOFLAGS.
    # The provider specs add the leading v themselves.
    rpmbuild -bb "$SPEC" --define "_topdir {{ topdir }}" --define "_builddir $build_dir" \
      --define "commit $SOURCE_SHA" --define "build_ldflags %{nil}" \
      --define "os_git_vars OS_GIT_VERSION='$version+${SOURCE_SHA:0:7}' OS_GIT_COMMIT='$SOURCE_SHA' OS_GIT_TREE_STATE='clean'"
