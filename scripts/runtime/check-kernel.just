set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

check:
    printf '%s' "$GH_TOKEN" | podman login ghcr.io -u "$GITHUB_ACTOR" --password-stdin
    query() {
        podman run --rm --entrypoint rpm "$1" -q --qf '%{VERSION}-%{RELEASE}\n' "$2"
    }
    node_version=$(query "$NODE" kernel-core)
    toolkit=$(query "$DTK" kernel-devel)
    expected=${EXPECTED_KERNEL:-}
    [[ -n $expected && $node_version == "$expected" && $toolkit == "$expected" ]] ||
        {
            echo "Kernel mismatch: expected=${expected:-<missing>} node_version=$node_version toolkit=$toolkit" >&2
            exit 1
        }
