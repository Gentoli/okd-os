# CentOS Stream CoreOS base

Keep the c9s variant buildable by COSA. Review the CentOS Stream 9 manifest,
its EL9 includes, repository configuration and build arguments. Keep the
workaround for the unavailable fwupd-plugin-flashrom only where needed.
Preserve other architectures, streams, image metadata and kernel selection.
Limit changes to manifest-el9-shared.yaml, manifest-c9s.yaml, c9s.repo and
build-args-c9s.conf. Do not update submodule pointers.
