# oc adm release info --image-for stream-coreos
ARG BASE_IMAGE=quay.io/okd/scos-content@sha256:ea9c3617059d50829367a3b6fad651bfee2513986828cf1a181bfea5f0818643
FROM ${BASE_IMAGE}

ARG STREAM_MAJOR=10
ARG VERSION="6.12.0-250.el10"
ARG REPLACE_KERNEL=true

RUN set -eux; \
    if [ -f /usr/lib/tmpfiles.d/openshift.conf ] && \
        grep -q '^L /opt/cni - - - - \.\./\.\./usr/lib/opt/cni$' \
            /usr/lib/tmpfiles.d/openshift.conf; then \
        sed -i 's|^L /opt/cni - - - - \.\./\.\./usr/lib/opt/cni$|L /opt/cni - - - - ../../var/lib/cni|' \
            /usr/lib/tmpfiles.d/openshift.conf; \
    fi; \
    if [ ! -e /etc/containers/policy.json ] && \
        [ -f /usr/share/containers/policy.json ]; then \
        install -d /usr/lib/tmpfiles.d; \
        printf '%s\n' \
            'd /etc/containers 0755 root root - -' \
            'L /etc/containers/policy.json - - - - ../../usr/share/containers/policy.json' \
            >> /usr/lib/tmpfiles.d/openshift.conf; \
    fi; \
    if [ "$REPLACE_KERNEL" = true ]; then \
        baseos="https://mirror.stream.centos.org/${STREAM_MAJOR}-stream/BaseOS/x86_64/os/Packages"; \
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
