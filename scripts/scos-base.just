set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

workspace := env("GITHUB_WORKSPACE", invocation_directory())
build_dir := workspace / "os/base/c9s/build"

inspect:
    key=$(printf '%s' "$REVISION/$RECIPE/$COSA" | sha256sum | cut -d' ' -f1)
    echo "key=$key" >> "$GITHUB_OUTPUT"
    if [[ $REBUILD == true ]]; then exit 0; fi
    sudo apt-get update && sudo apt-get install -y skopeo
    printf '%s' "$GH_TOKEN" | skopeo login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
    repo="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/scos-base"
    base=$(skopeo inspect --no-tags --retry-times 3 "docker://$repo:c9s") || exit 0
    vm=$(skopeo inspect --no-tags --retry-times 3 "docker://$repo:c9s-vm") || exit 0
    pair=$(jq -r '.Labels["io.okd.pair"]' <<< "$base")
    built_ok=true
    now=$(date -u +%s)
    max_age=$((7 * 24 * 60 * 60))
    for image in "$base" "$vm"; do
      built_at=$(jq -r --arg label "$BUILT_AT_LABEL" '.Labels[$label] // empty' <<< "$image")
      if [[ -z $built_at ]] || ! built_epoch=$(date -u -d "$built_at" +%s 2>/dev/null); then
        built_ok=false
        break
      fi
      if (( built_epoch > now || now - built_epoch > max_age )); then
        built_ok=false
        break
      fi
    done
    if [[ $pair == "$key"-* && $pair == "$(jq -r '.Labels["io.okd.pair"]' <<< "$vm")" && $built_ok == true ]]; then
      echo "base=$repo@$(jq -er .Digest <<< "$base")" >> "$GITHUB_OUTPUT"
      echo "vm=$repo@$(jq -er .Digest <<< "$vm")" >> "$GITHUB_OUTPUT"
    fi

prepare:
    [[ -e /dev/kvm ]] ||
        { echo "::error::COSA requires /dev/kvm for this build."; exit 1; }
    dnf install -y nodejs docker-cli podman
    kvm_gid=$(stat -c '%g' /dev/kvm)
    if kvm_group=$(getent group "$kvm_gid"); then
      kvm_group=${kvm_group%%:*}
    else
      kvm_group="runner-kvm-${kvm_gid}"
      groupadd --gid "$kvm_gid" "$kvm_group"
    fi
    usermod --append --groups "$kvm_group" builder

timestamp:
    echo "BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$GITHUB_ENV"

build:
    mkdir -p "{{ build_dir }}"
    chown builder:builder "{{ build_dir }}"
    runuser -u builder -- env GITHUB_WORKSPACE="{{ workspace }}" \
      COREOS_CONFIG_PATH="os/base/c9s/source" \
      COREOS_STREAM="c9s" \
      /bin/bash -euo pipefail -c '
        cd "$GITHUB_WORKSPACE/os/base/$COREOS_STREAM/build"
        coreos-assembler init --variant "$COREOS_STREAM" \
          "$GITHUB_WORKSPACE/$COREOS_CONFIG_PATH"
        coreos-assembler build
      '

[working-directory(build_dir)]
artifacts:
    runuser -u builder -- coreos-assembler osbuild qemu
    for kind in qemu ostree; do
      file=$(runuser -u builder -- coreos-assembler meta --image-path "$kind")
      test -s "$file"
      echo "$kind=$(realpath "$file")" >> "$GITHUB_OUTPUT"
    done

publish-vm:
    image_ref="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/scos-base"
    qemu_dir="$RUNNER_TEMP/scos-qemu"
    mkdir -p "$qemu_dir"
    cp "$QEMU_IMAGE" "$qemu_dir/scos-qemu.qcow2"
    cat > "$RUNNER_TEMP/QEMU.Containerfile" <<'EOF'
    FROM scratch
    COPY scos-qemu.qcow2 /scos-qemu.qcow2
    CMD ["/scos-qemu.qcow2"]
    EOF
    qemu_tag="${STREAM}-vm"
    podman build --label "io.okd.pair=$PAIR" \
      --label "${BUILT_AT_LABEL}=${BUILT_AT}" \
      --file "$RUNNER_TEMP/QEMU.Containerfile" \
      --tag "${image_ref}:${qemu_tag}" \
      "$qemu_dir"
    podman push --digestfile "$RUNNER_TEMP/vm.digest" "${image_ref}:${qemu_tag}"

publish-base:
    image_ref="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/scos-base"
    revision_label=org.opencontainers.image.revision
    skopeo copy \
      "oci-archive:$OSTREE_IMAGE" \
      "containers-storage:localhost/scos-base-source:${STREAM}"
    config_source="https://github.com/$GITHUB_REPOSITORY"
    container_id=$(podman create \
      "localhost/scos-base-source:${STREAM}")
    trap 'podman rm -f "$container_id" >/dev/null 2>&1 || true' EXIT
    podman commit --change "LABEL io.okd.pair=$PAIR" \
      --change "LABEL ${BUILT_AT_LABEL}=${BUILT_AT}" \
      --change "LABEL org.opencontainers.image.source=${config_source}" \
      --change "LABEL org.opencontainers.image.version=${STREAM}" \
      --change "LABEL ${revision_label}=${COREOS_CONFIG_REVISION}" \
      --change "LABEL io.okd.source.workflow.revision=${GITHUB_SHA}" \
      "$container_id" "${image_ref}:${STREAM}"
    podman rm "$container_id"
    trap - EXIT
    podman push --digestfile "$RUNNER_TEMP/base.digest" --format oci \
      "${image_ref}:${STREAM}" \
      "docker://${image_ref}:${STREAM}"

pair:
    repo="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/scos-base"
    echo "base=$repo@$(cat "$RUNNER_TEMP/base.digest")" >> "$GITHUB_OUTPUT"
    echo "vm=$repo@$(cat "$RUNNER_TEMP/vm.digest")" >> "$GITHUB_OUTPUT"
