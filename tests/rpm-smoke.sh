#!/usr/bin/env bash
# Exercise actual rpm headers, repodata and an isolated RPM database, without root.
set -euo pipefail
project=$PWD
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/{os,packages,db}
ref=okd/os-4.22
git show-ref --verify --quiet "refs/heads/$ref" || ref="origin/$ref"
for file in c9s.repo packages-openshift.yaml; do
    git show "$ref:$file" > "$tmp/os/$file"
done
cd "$tmp"
export PROVIDERS="ecr-credential-provider acr-credential-provider gcr-credential-provider crio-credential-provider"
export STRATEGY=compose OKD_VERSION=4.22 REPO_VERSION=9.8
# Exercise the provider archive layout and rpmbuild command with a prepatched spec.
(
    export COMPONENT=crio-credential-provider SPEC=crio-credential-provider.spec
    export GITHUB_WORKSPACE="$tmp"
    git init -q source
    cd source
    echo local > payload
    cat > "$SPEC" <<'EOF'
%global __os_install_post %{nil}
%{!?version: %global version 0.1.2}
%{!?release: %global release 1}
Name: crio-credential-provider
Provides: ose-crio-credential-provider
Version: %{version}
Release: %{release}%{?dist}
Summary: Provider fixture
License: MIT
BuildArch: noarch
Source0: %{name}.tar.gz
%description
Provider fixture
%prep
%setup -q
%install
install -Dm644 payload %{buildroot}/usr/share/okd-test/%{name}
%files
/usr/share/okd-test/%{name}
EOF
    git add payload "$SPEC"
    git -c user.name=Test -c user.email=test@example.org commit -qm fixture
    SOURCE_SHA=$(git rev-parse HEAD)
    export SOURCE_SHA
    just --justfile "$project/justfile" provider build
    rpm -qp --provides ../rpmbuild/RPMS/noarch/*.rpm | grep -Fx ose-crio-credential-provider
    cp ../rpmbuild/RPMS/noarch/*.rpm ../packages/
)
names="cri-o cri-tools conmon-rs openshift-clients openshift-kubelet ${PROVIDERS% crio-credential-provider}"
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
query=$(cat repo/query)
if ! rpm --querytags | grep -qx PAYLOADDIGEST; then
    query=${query/PAYLOADDIGEST/PAYLOADSHA256}
fi
inventory() {
    rpm --dbpath "$tmp/db" -q --qf "$query" "${required[@]}" > installed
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
