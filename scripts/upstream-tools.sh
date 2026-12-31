#!/usr/bin/env bash
set -euo pipefail
OS_VERSION=$EL
dnf install -y dnf-plugins-core epel-release
if [[ "$OS_VERSION" == "9" ]]; then
  dnf install -y epel-next-release
fi
dnf config-manager --set-enabled crb
dnf makecache
dnf install -y \
  git \
  rpm-build \
  rsync \
  createrepo \
  gcc \
  gcc-c++ \
  make \
  golang \
  krb5-devel \
  bsdtar \
  systemd \
  cargo \
  findutils
export GOTOOLCHAIN=auto
go install \
  github.com/josephspurrier/goversioninfo/cmd/goversioninfo@latest
echo "$(go env GOPATH)/bin" >> "$GITHUB_PATH"
