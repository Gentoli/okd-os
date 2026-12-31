#!/usr/bin/env bash
set -euo pipefail
podman run --rm --pull=always "$1" bash -euc '
    dnf -q install -y dnf-plugins-core >&2
    dnf -q repoquery --latest-limit=1 --arch=x86_64 --qf "%{version}-%{release}" kernel-core
'
