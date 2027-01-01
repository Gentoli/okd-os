set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

latest image:
    podman run --rm --pull=always "{{ image }}" bash -euc '
        dnf -q install -y dnf-plugins-core >&2
        dnf -q repoquery --latest-limit=1 --arch=x86_64 --qf "%{version}-%{release}" kernel-core
    '
