# oc adm release info --image-for stream-coreos
ARG BASE_IMAGE=quay.io/okd/scos-content@sha256:ea9c3617059d50829367a3b6fad651bfee2513986828cf1a181bfea5f0818643
FROM ${BASE_IMAGE}

ARG STREAM_MAJOR=10
ARG VERSION="6.12.0-250.el10"
ARG REPLACE_KERNEL=true

RUN set -eux; \
    if [ "$REPLACE_KERNEL" = true ]; then \
        kernel_version="${VERSION%%-*}"; \
        kernel_release="${VERSION#*-}"; \
        baseos="https://kojihub.stream.centos.org/kojifiles/packages/kernel/${kernel_version}/${kernel_release}/x86_64"; \
        curl -fsSLo /tmp/kernel-$VERSION.x86_64.rpm "$baseos/kernel-$VERSION.x86_64.rpm"; \
        curl -fsSLo /tmp/kernel-core-$VERSION.x86_64.rpm "$baseos/kernel-core-$VERSION.x86_64.rpm"; \
        curl -fsSLo /tmp/kernel-modules-$VERSION.x86_64.rpm "$baseos/kernel-modules-$VERSION.x86_64.rpm"; \
        curl -fsSLo /tmp/kernel-modules-core-$VERSION.x86_64.rpm "$baseos/kernel-modules-core-$VERSION.x86_64.rpm"; \
        curl -fsSLo /tmp/kernel-modules-extra-$VERSION.x86_64.rpm "$baseos/kernel-modules-extra-$VERSION.x86_64.rpm"; \
        rpm-ostree override replace \
            /tmp/kernel-$VERSION.x86_64.rpm \
            /tmp/kernel-core-$VERSION.x86_64.rpm \
            /tmp/kernel-modules-$VERSION.x86_64.rpm \
            /tmp/kernel-modules-core-$VERSION.x86_64.rpm \
            /tmp/kernel-modules-extra-$VERSION.x86_64.rpm; \
        rm -f \
            /tmp/kernel-$VERSION.x86_64.rpm \
            /tmp/kernel-core-$VERSION.x86_64.rpm \
            /tmp/kernel-modules-$VERSION.x86_64.rpm \
            /tmp/kernel-modules-core-$VERSION.x86_64.rpm \
            /tmp/kernel-modules-extra-$VERSION.x86_64.rpm; \
    fi; \
    rpm-ostree cleanup -m; \
    ostree container commit
