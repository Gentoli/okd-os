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
    podman build --from "$BASE" "${labels[@]}" \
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
