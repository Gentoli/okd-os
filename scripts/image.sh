#!/usr/bin/env bash
set -euo pipefail
kind=$1
tag="candidate-$TARGET-$kind-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
repository="$REGISTRY/stream-coreos"
labels=(
    --label "org.opencontainers.image.version=$OKD_VERSION"
    --label "org.opencontainers.image.revision=$GITHUB_SHA"
    --label "org.opencontainers.image.source=https://github.com/$GITHUB_REPOSITORY"
    --label "io.okd.source.release.payload=$PAYLOAD"
    --label "io.okd.source.release.tag=$RELEASE_TAG"
    --label "io.okd.source.release.revision=$RELEASE_SHA"
    --label "io.okd.source.base.stream=$STREAM"
)
if [[ $STRATEGY == compose ]]; then
    labels+=(--label "io.okd.source.openshift-os.revision=$OS_SHA"
             --label "io.okd.source.scos-base.digest=${BASE##*@}"
             --label "io.okd.source.rpm-build.run=$GITHUB_RUN_ID")
fi
printf '%s' "$GH_TOKEN" | podman login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
if [[ $kind == compose ]]; then
    mkdir evidence
    (cd repo && sha256sum --check checksums)
    cp repo/{expected,checksums,okd.repo} evidence/
    # Apply the same node-image compatibility fixes as the reuse Dockerfile:
    # upstream images can carry a dangling /opt/cni link and no /etc policy.
    containerfile="$RUNNER_TEMP/os.Containerfile"
    python3 - "$PWD/os/Containerfile" "$containerfile" <<'PY'
import sys
from pathlib import Path

source, target = map(Path, sys.argv[1:])
needle = "/run/src/build-node-image.sh"
fix = r'''RUN set -eux; \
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
    fi
'''
lines = source.read_text().splitlines(keepends=True)
for index, line in enumerate(lines):
    if needle in line:
        lines.insert(index + 1, fix)
        break
else:
    raise SystemExit("Containerfile build-node-image.sh line not found")
target.write_text("".join(lines))
PY
    podman build --from "$BASE" "${labels[@]}" -f "$containerfile" \
        --secret id=yumrepos,src="$PWD/repo/okd.repo" \
        --volume "$PWD/repo:/run/okd-rpms:ro" --security-opt label=disable \
        --tag "$repository:$tag" os 2>&1 | tee evidence/compose.log
    mapfile -t packages < <(cut -d' ' -f1 repo/expected)
    podman run --rm --entrypoint rpm "$repository:$tag" -q --qf "$(cat repo/query)" \
        "${packages[@]}" > evidence/installed
    diff -u repo/expected evidence/installed
    container=$(podman create --entrypoint /bin/true "$repository:$tag")
    trap 'podman rm -f "$container" >/dev/null' EXIT
    podman cp "$container:/usr/share/okd-provenance/." evidence/
    cmp repo/okd.repo evidence/secret.repo
    python3 scripts/provenance.py evidence
    kernel=$(podman run --rm --entrypoint rpm "$repository:$tag" -q --qf '%{VERSION}-%{RELEASE}' kernel-core)
else
    kernel=${KERNEL:-${COMPOSED_KERNEL:?missing kernel}}
    replace=false
    if [[ -n ${KERNEL:-} && ${KERNEL:-} != "${COMPOSED_KERNEL:-}" ]]; then
        # Reuse builds replace the upstream kernel; compose builds only
        # override it when the pinned kernel differs from the composed one.
        replace=true
    fi
    file=Dockerfile
    if [[ $kind == toolkit ]]; then
        repository="$REGISTRY/driver-toolkit"
        SOURCE=${TOOLKIT:-$SOURCE}
        file=Dockerfile.dtk
    fi
    podman build -f "$file" --build-arg "BASE_IMAGE=$SOURCE" --build-arg "VERSION=$kernel" \
        --build-arg "STREAM_MAJOR=$EL" --build-arg "REPLACE_KERNEL=$replace" \
        "${labels[@]}" --label "io.okd.source.kernel.version=$kernel" \
        --label "org.opencontainers.image.base.digest=${SOURCE##*@}" \
        --label "org.opencontainers.image.base.name=$SOURCE" --tag "$repository:$tag" .
fi
[[ $kernel =~ ^[[:digit:]][[:alnum:].+-]*\.el[0-9]+$ ]]
podman push --digestfile "$RUNNER_TEMP/digest" "$repository:$tag"
echo "image=$repository@$(cat "$RUNNER_TEMP/digest")" >> "$GITHUB_OUTPUT"
echo "kernel=$kernel" >> "$GITHUB_OUTPUT"
