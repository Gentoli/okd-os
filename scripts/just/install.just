set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

run: prepare install verify

prepare:
    (cd repo && sha256sum --check checksums)
    ln -s "$PWD/repo" /run/okd-rpms
    mkdir -p rpm-test-report
    if [[ $STRATEGY == compose ]]; then
        # Exclude stock image repos. Only the OS manifest's tested set may participate.
        mkdir -p /tmp/okd-repos
        cp repo/okd.repo /tmp/okd-repos/
    else
        cp repo/okd.repo /etc/yum.repos.d/
    fi

install:
    if [[ $STRATEGY == compose ]]; then
        opts=(--setopt=reposdir=/tmp/okd-repos)
    else
        opts=(--enablerepo=crb)
    fi
    mapfile -t packages < <(cut -d' ' -f1 repo/expected)
    dnf "${opts[@]}" install -y "${packages[@]}" | tee rpm-test-report/transaction

verify:
    mapfile -t packages < <(cut -d' ' -f1 repo/expected)
    rpm -q --qf "$(cat repo/query)" "${packages[@]}" > rpm-test-report/installed
    diff -u repo/expected rpm-test-report/installed
    for provider in ose-{aws-ecr,azure-acr,gcp-gcr}-image-credential-provider; do
        rpm -q --whatprovides "$provider"
    done
    if [[ $OKD_VERSION == 4.22 ]]; then rpm -q --whatprovides ose-crio-credential-provider; fi
    python3 scripts/versions.py
