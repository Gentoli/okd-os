#!/usr/bin/env bash
# Exercise actual rpm headers, repodata and an isolated RPM database, without root.
set -euo pipefail
project=$PWD
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/{os,packages,db}
for file in c9s.repo packages-openshift.yaml build-node-image.sh; do
    git show "origin/okd/os-4.22:$file" > "$tmp/os/$file"
done
python3 scripts/os-policy.py "$tmp/os/build-node-image.sh"
cd "$tmp"
export PROVIDERS="ecr-credential-provider acr-credential-provider gcr-credential-provider crio-credential-provider"
export STRATEGY=compose OKD_VERSION=4.22 REPO_VERSION=9.8
names="cri-o cri-tools conmon-rs openshift-clients openshift-kubelet $PROVIDERS"
build() {
    local pkg=$1
    cat > "$pkg.spec" <<EOF
Name: $pkg
Version: 1
Release: 1.el9
Summary: Integration fixture
License: MIT
BuildArch: noarch
AutoReqProv: no
%description
Test package
%install
mkdir -p %{buildroot}/usr/share/okd-test
echo "$2" > %{buildroot}/usr/share/okd-test/$pkg
%files
/usr/share/okd-test/$pkg
EOF
    rpmbuild --quiet --define "_topdir $tmp" --define "_rpmdir $tmp/packages" \
        --define '__os_install_post %{nil}' --define '__check_files %{nil}' -bb "$pkg.spec"
}
for name in $names; do build "$name" local; done
python3 "$project/scripts/repository.py"
(cd repo && sha256sum --check --quiet checksums)
test -s repo/repodata/repomd.xml
mapfile -t required < <(cut -d' ' -f1 repo/expected)
rpm --dbpath "$tmp/db" -i --justdb --nodeps --noscripts repo/*.rpm
inventory() {
    rpm --dbpath "$tmp/db" -q --qf "$(cat repo/query)" "${required[@]}" > installed
}
inventory
diff -u repo/expected installed
# Same name, epoch, version, release and architecture, but different contents.
build cri-o substitute
rpm --dbpath "$tmp/db" -U --replacepkgs --justdb --nodeps --noscripts packages/noarch/cri-o-*.rpm
inventory
if cmp -s repo/expected installed; then
    echo "Substitution went undetected" >&2
    exit 1
fi
echo 'Verified local inventory and detected same-version substitution.'
