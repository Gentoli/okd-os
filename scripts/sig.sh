#!/usr/bin/env bash
set -euo pipefail
OS_VERSION=$EL
SIG_PROJECT=$COMPONENT
dnf install -y epel-release
if [[ "$OS_VERSION" == "9" ]]; then
  dnf install -y epel-next-release
fi
dnf config-manager --set-enabled crb
dnf makecache
dnf install -y \
  centpkg-sig \
  gcc \
  gcc-c++ \
  git \
  go-rpm-macros \
  golang \
  make \
  rpm-build
mkdir -p /etc/containers
cat > /etc/containers/storage.conf <<'EOF'
[storage]
driver = "overlay"
runroot = "/run/containers/storage"
graphroot = "/var/lib/containers/storage"
EOF
source_dir="$GITHUB_WORKSPACE/source/$SIG_PROJECT"
git init -q "$source_dir"
git -C "$source_dir" fetch --depth=1 "$SOURCE_URL" "$SOURCE_SHA"
# centpkg-sig (rpkg) requires HEAD to name a local branch.
git -C "$source_dir" checkout -q -b "c${OS_VERSION}s-sig-${SIG_PROJECT}" "$SOURCE_SHA"
cd "$source_dir"
centpkg-sig --name "$SIG_PROJECT" --namespace rpms sources
if [ ! -f "$SPEC" ] || [ ! -f sources ]; then
  echo "Expected $SPEC and the package sources manifest."
  exit 1
fi
topdir="$GITHUB_WORKSPACE/rpmbuild"
build_dir=$(mktemp -d)
trap 'rm -rf "$build_dir"' EXIT
mkdir -p "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
while IFS= read -r filename; do
  source_file="$filename"
  if [ ! -f "$source_file" ] && [ -f "SOURCES/$filename" ]; then
    source_file="SOURCES/$filename"
  fi
  if [ ! -f "$source_file" ]; then
    echo "Missing lookaside source: $filename"
    exit 1
  fi
  cp "$source_file" "$topdir/SOURCES/"
done < <(sed -nE 's/^[^ ]+ \(([^)]+)\) = .*/\1/p' sources)
if [ -d SOURCES ]; then
  cp -a SOURCES/. "$topdir/SOURCES/"
fi
dnf builddep -y "$SPEC"
# Keep Go's VCS stamping away from the outer workspace checkout by building
# outside it and disabling stamping for specs that preserve GOFLAGS.
export GOFLAGS="${GOFLAGS:+$GOFLAGS }-buildvcs=false"
rpmbuild -bb "$SPEC" \
  --define "_topdir $topdir" \
  --define "_builddir $build_dir" \
  --define "_sourcedir $topdir/SOURCES"
