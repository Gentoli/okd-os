set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

containerfile := env("RUNNER_TEMP", "/tmp") / "os.Containerfile"
digest_file := env("RUNNER_TEMP", "/tmp") / "digest"

# Kind-specific build state is passed between section recipes in runner temp.
build $kind: (setup kind) login (compose-prepare kind) (compose-containerfile kind) (compose-build kind) (reuse-build kind) (compose-provenance kind) (verify-push kind)

setup $kind:
    state="$RUNNER_TEMP/image-${kind}.state"
    tag="candidate-$TARGET-$kind-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
    repository="$REGISTRY/stream-coreos"
    labels=(
        --label "org.opencontainers.image.version=$OKD_VERSION"
        --label "org.opencontainers.image.revision=$GITHUB_SHA"
        --label "pw.dos.okd.pair=$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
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
    {
        printf 'tag=%q\n' "$tag"
        printf 'repository=%q\n' "$repository"
        declare -p labels
    } > "$state"

login:
    printf '%s' "$GH_TOKEN" | podman login ghcr.io -u "$GITHUB_ACTOR" --password-stdin

compose-prepare $kind:
    if [[ $kind != compose ]]; then
        exit 0
    fi
    mkdir evidence
    cp repo/{expected,okd.repo} evidence/

compose-containerfile $kind:
    if [[ $kind != compose ]]; then
        exit 0
    fi
    # Apply the same node-image compatibility fixes as the reuse Dockerfile:
    # upstream images can carry a dangling /opt/cni link and no /etc policy.
    python3 - "$PWD/os/Containerfile" "{{ containerfile }}" <<'PY'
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

compose-build $kind:
    if [[ $kind != compose ]]; then
        exit 0
    fi
    state="$RUNNER_TEMP/image-${kind}.state"
    source "$state"
    podman build --from "$BASE" "${labels[@]}" -f "{{ containerfile }}" \
        --secret id=yumrepos,src="$PWD/repo/okd.repo" \
        --volume "$PWD/repo:/run/okd-rpms:ro" --security-opt label=disable \
        --tag "$repository:$tag" os 2>&1 | tee evidence/compose.log
    mapfile -t packages < <(cut -d' ' -f1 repo/expected)
    podman run --rm --entrypoint rpm "$repository:$tag" -q --qf "$(cat repo/query)" \
        "${packages[@]}" > evidence/installed
    diff -u repo/expected evidence/installed

reuse-build $kind:
    if [[ $kind == compose ]]; then
        exit 0
    fi
    state="$RUNNER_TEMP/image-${kind}.state"
    source "$state"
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
    printf 'kernel=%q\nrepository=%q\n' "$kernel" "$repository" >> "$state"

compose-provenance $kind:
    if [[ $kind != compose ]]; then
        exit 0
    fi
    state="$RUNNER_TEMP/image-${kind}.state"
    source "$state"
    container=$(podman create --entrypoint /bin/true "$repository:$tag")
    keep_container=false
    cleanup() {
        if [[ $keep_container != true ]]; then
            podman rm -f "$container" >/dev/null
        fi
    }
    trap cleanup EXIT
    mkdir -p evidence/image
    podman cp "$container:/usr/share/okd-provenance/." evidence/image/
    cmp repo/okd.repo evidence/image/secret.repo
    python3 scripts/runtime/provenance.py repo/expected evidence/image
    kernel=$(podman run --rm --entrypoint rpm "$repository:$tag" -q --qf '%{VERSION}-%{RELEASE}' kernel-core)
    printf 'kernel=%q\ncontainer=%q\n' "$kernel" "$container" >> "$state"
    echo "kernel=$kernel" >> "$GITHUB_OUTPUT"
    keep_container=true

verify-push $kind:
    state="$RUNNER_TEMP/image-${kind}.state"
    source "$state"
    if [[ -n ${container:-} ]]; then
        trap 'podman rm -f "$container" >/dev/null' EXIT
    fi
    [[ $kernel =~ ^[[:digit:]][[:alnum:].+-]*\.el[0-9]+$ ]]
    podman push --digestfile "{{ digest_file }}" "$repository:$tag"
    echo "image=$repository@$(cat "{{ digest_file }}")" >> "$GITHUB_OUTPUT"
