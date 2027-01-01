#!/usr/bin/env bash
set -euo pipefail
if [[ ! -e /dev/kvm ]]; then
  echo "::error::Kola QEMU testing requires /dev/kvm."
  exit 1
fi

dnf install -y nodejs jq

kvm_gid=$(stat -c '%g' /dev/kvm)
if kvm_group=$(getent group "$kvm_gid"); then
  kvm_group=${kvm_group%%:*}
else
  kvm_group="runner-kvm-${kvm_gid}"
  groupadd --gid "$kvm_gid" "$kvm_group"
fi
usermod --append --groups "$kvm_group" builder

printf '%s' "$GH_TOKEN" | skopeo login ghcr.io --username "$GITHUB_ACTOR" --password-stdin
export KOLA_STREAM=$STREAM
OKD_IMAGE_REF=$NODE
UPSTREAM_IMAGE_REF=${UPSTREAM:-}
mkdir -p "$RUNNER_TEMP/okd-image" "$RUNNER_TEMP/upstream-image"
for image in \
  "okd|$OKD_IMAGE_REF|$RUNNER_TEMP/okd-image/okd.ociarchive" \
  "upstream|$UPSTREAM_IMAGE_REF|$RUNNER_TEMP/upstream-image/upstream.ociarchive"; do
  IFS='|' read -r label image_ref archive <<< "$image"
  [[ -n $image_ref ]] || continue
  if [[ "$image_ref" == *" "* || "$image_ref" == docker://* ]]; then
    echo "Provide a full image pullspec without the docker:// prefix." >&2
    exit 1
  fi
  skopeo copy --override-arch amd64 \
    "docker://${image_ref}" "oci-archive:${archive}"
  image_info=$(skopeo inspect "oci-archive:${archive}")
  image_arch=$(jq -r '.Architecture' <<< "$image_info")
  image_digest=$(jq -r '.Digest' <<< "$image_info")
  image_version=$(jq -r '.Labels["org.opencontainers.image.version"] // "unknown"' <<< "$image_info")
  if [[ "$image_arch" != "amd64" ]]; then
    echo "Expected an amd64 $label image, got: $image_arch" >&2
    exit 1
  fi
  echo "$label image: $image_ref ($image_digest, version $image_version)"
  sha256sum "$archive"
done
mkdir -p "$RUNNER_TEMP/scos-qemu"
image_ref="$VM"
podman pull "$image_ref"
container_id=$(podman create "$image_ref")
trap 'podman rm -f "$container_id" >/dev/null 2>&1 || true' EXIT
podman cp \
  "$container_id:/scos-qemu.qcow2" \
  "$RUNNER_TEMP/scos-qemu/scos-qemu.qcow2"
podman rm "$container_id"
trap - EXIT
mapfile -t images < <(
  find "$RUNNER_TEMP/scos-qemu" -maxdepth 1 -type f \
    -name "*.qcow2" -print
)
if (( ${#images[@]} != 1 )); then
  echo "Expected one x86_64 SCOS QEMU artifact," \
    "found ${#images[@]}." >&2
  exit 1
fi
chown builder:builder "${images[0]}"
QEMU_IMAGE=${images[0]}
cat > "$RUNNER_TEMP/disable-zincati.ign" <<'EOF'
{"ignition":{"version":"3.4.0"},"systemd":{"units":[{"name":"zincati.service","mask":true}]}}
EOF
build_dir="$RUNNER_TEMP/kola-workdir"
mkdir -p "$build_dir/tmp"
results_dir="$build_dir/tmp/kola-${GITHUB_RUN_ID}"
if [[ -e "$results_dir" ]]; then
  echo "Kola output directory already exists: $results_dir" >&2
  exit 1
fi
mkdir "$results_dir"
chown -R builder:builder "$build_dir"
test_status=0
for image in \
  "okd|$RUNNER_TEMP/okd-image/okd.ociarchive" \
  "upstream|$RUNNER_TEMP/upstream-image/upstream.ociarchive"; do
  IFS='|' read -r label archive <<< "$image"
  if [[ $label == upstream && -z $UPSTREAM_IMAGE_REF ]]; then continue; fi
  image_results_dir="$results_dir/$label"
  # shellcheck disable=SC2016
  if ! runuser -u builder -- env \
    GITHUB_WORKSPACE="$GITHUB_WORKSPACE" \
    RUNNER_TEMP="$RUNNER_TEMP" \
    QEMU_IMAGE="$QEMU_IMAGE" \
    KOLA_OUTPUT_DIR="$image_results_dir" \
    OCI_ARCHIVE="$archive" \
    /bin/bash -euo pipefail -c '
      kola \
        --qemu-image "$QEMU_IMAGE" \
        run \
        --output-dir "$KOLA_OUTPUT_DIR" \
        --platform qemu --distro scos --tag openshift \
        --denylist-stream "$KOLA_STREAM" \
        --denylist-test ext.openshift-os.version.rhaos-pkgs-match-openshift \
        --oscontainer "$OCI_ARCHIVE" \
        --append-ignition "$RUNNER_TEMP/disable-zincati.ign" \
        --exttest "$GITHUB_WORKSPACE/openshift-os"
    '; then
    if [[ $label == okd ]]; then
      echo "::error::Kola tests failed for the $label image."
      test_status=1
    else
      echo "::warning::Kola tests failed for the upstream comparison image."
    fi
  fi
done
exit "$test_status"
