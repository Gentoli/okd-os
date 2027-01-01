set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

runner_temp := env("RUNNER_TEMP", "/tmp")
build_dir := runner_temp / "kola-workdir"
results_dir := build_dir / "tmp" / ("kola-" + env("GITHUB_RUN_ID", "local"))
qemu_dir := runner_temp / "scos-qemu"
qemu_image := qemu_dir / "scos-qemu.qcow2"
ignition := runner_temp / "disable-zincati.ign"

setup: setup-host setup-workdir

setup-host:
    [[ -e /dev/kvm ]] ||
        { echo "::error::Kola QEMU testing requires /dev/kvm."; exit 1; }

    dnf install -y nodejs jq

    kvm_gid=$(stat -c '%g' /dev/kvm)
    if kvm_group=$(getent group "$kvm_gid"); then
        kvm_group=${kvm_group%%:*}
    else
        kvm_group="runner-kvm-${kvm_gid}"
        groupadd --gid "$kvm_gid" "$kvm_group"
    fi
    usermod --append --groups "$kvm_group" builder

setup-workdir:
    cat > "{{ ignition }}" <<'EOF'
    {"ignition":{"version":"3.4.0"},"systemd":{"units":[{"name":"zincati.service","mask":true}]}}
    EOF
    mkdir -p "{{ build_dir }}/tmp"
    [[ ! -e "{{ results_dir }}" ]] ||
        { echo "Kola output directory already exists: {{ results_dir }}" >&2; exit 1; }
    mkdir "{{ results_dir }}"
    chown -R builder:builder "{{ build_dir }}"

login:
    printf '%s' "$GH_TOKEN" | skopeo login ghcr.io --username "$GITHUB_ACTOR" --password-stdin

fetch-oci $label:
    archive="{{ runner_temp }}/${label}-image/${label}.ociarchive"
    mkdir -p "{{ runner_temp }}/${label}-image"
    case "$label" in
      okd) ref=${NODE:-} ;;
      upstream) ref=${UPSTREAM:-} ;;
      *)
        echo "Unknown kola image label: $label" >&2
        exit 1
        ;;
    esac
    [[ -n "$ref" ]] || exit 0
    [[ "$ref" != *" "* && "$ref" != docker://* ]] ||
        { echo "Provide a full image pullspec without the docker:// prefix." >&2; exit 1; }
    skopeo copy --override-arch amd64 \
      "docker://${ref}" "oci-archive:${archive}"
    image_info=$(skopeo inspect "oci-archive:${archive}")
    image_arch=$(jq -r '.Architecture' <<< "$image_info")
    image_digest=$(jq -r '.Digest' <<< "$image_info")
    image_version=$(jq -r '.Labels["org.opencontainers.image.version"] // "unknown"' <<< "$image_info")
    [[ "$image_arch" == "amd64" ]] ||
        { echo "Expected an amd64 $label image, got: $image_arch" >&2; exit 1; }
    echo "$label image: $ref ($image_digest, version $image_version)"
    sha256sum "$archive"

fetch-vm:
    mkdir -p "{{ qemu_dir }}"
    podman pull "$VM"
    cid=$(podman create "$VM")
    trap 'podman rm -f "$cid" >/dev/null 2>&1 || true' EXIT
    podman cp "$cid:/scos-qemu.qcow2" "{{ qemu_image }}"
    podman rm "$cid"
    trap - EXIT
    mapfile -t images < <(
      find "{{ qemu_dir }}" -maxdepth 1 -type f \
        -name "*.qcow2" -print
    )
    (( ${#images[@]} == 1 )) ||
        { echo "Expected one x86_64 SCOS QEMU artifact," "found ${#images[@]}." >&2; exit 1; }
    chown builder:builder "${images[0]}"

run $label:
    runuser -u builder -- env \
      GITHUB_WORKSPACE="$GITHUB_WORKSPACE" \
      RUNNER_TEMP="{{ runner_temp }}" \
      kola \
        --qemu-image "{{ qemu_image }}" \
        run \
        --output-dir "{{ results_dir }}/$label" \
        --platform qemu --distro scos --tag openshift \
        --denylist-stream "$STREAM" \
        --denylist-test ext.openshift-os.version.rhaos-pkgs-match-openshift \
        --oscontainer "{{ runner_temp }}/${label}-image/${label}.ociarchive" \
        --append-ignition "{{ ignition }}" \
        --exttest "$GITHUB_WORKSPACE/openshift-os"
